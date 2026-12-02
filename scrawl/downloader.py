"""Runs one job: yt-dlp as a child process, then art + tag fixes on each resulting file."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import matching, tagging
from .config import Settings

if TYPE_CHECKING:
    from .library import Library

log = logging.getLogger("scrawl")

TIMEOUT_SECONDS = 60 * 60
THUMB_EXTS = (".jpg", ".jpeg", ".png", ".webp")
ALBUM_HINT_KEYS = ("artist", "album", "albumArtist")  # per-track keys make no sense for a whole album
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class JobError(Exception):
    pass


class Gate:
    """Lets any number of downloads run together, or the updater run alone."""

    def __init__(self):
        self._cond = threading.Condition()
        self._active = 0
        self._exclusive = False

    def __enter__(self):
        with self._cond:
            self._cond.wait_for(lambda: not self._exclusive)
            self._active += 1

    def __exit__(self, *exc):
        with self._cond:
            self._active -= 1
            self._cond.notify_all()

    def exclusive(self):
        gate = self

        class _Ctx:
            def __enter__(self):
                with gate._cond:
                    gate._cond.wait_for(lambda: not gate._exclusive and gate._active == 0)
                    gate._exclusive = True

            def __exit__(self, *exc):
                with gate._cond:
                    gate._exclusive = False
                    gate._cond.notify_all()

        return _Ctx()


def clean_hints(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in ("title", "artist", "album", "albumArtist", "trackNumber", "year", "artUrl", "duration"):
        value = raw.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
            out[key] = str(value).strip()[:500]
    return out


def run(request: dict, settings: Settings, library: Library | None = None) -> tuple[list[str], str]:
    """Returns (saved files, human-readable message). Raises JobError on failure.

    request["force"] = true downloads even if the archive or the library says it's already owned.
    """
    url = request["url"]
    kind = request.get("kind", "track")
    force = bool(request.get("force"))
    hints = clean_hints(request.get("hints"))
    site = settings.site_for(url, request.get("site"))
    if site is None:
        raise JobError(f"No site in sites.toml matches {url}")

    if site.mode == "search":
        if not hints.get("title"):
            raise JobError("Search mode needs at least a title hint")
        query = " - ".join(v for v in (hints.get("artist"), hints["title"]) if v)
        target, kind = f"ytsearch1:{query}", "track"
    else:
        target = url

    base = [*settings.ytdlp_command, "--ignore-config"]
    if settings.ffmpeg_location:
        base += ["--ffmpeg-location", settings.ffmpeg_location]
    base += site.args

    skipped = 0
    playlist_items = None
    if kind == "album":
        if not force and library is not None:
            playlist_items, skipped, total = _album_tracks_to_fetch(base, target, hints, library,
                                                                    request.get("tracks") or [])
            if playlist_items == "":
                return [], f"All {total} tracks are already in your collection"
        hints = {k: v for k, v in hints.items() if k in ALBUM_HINT_KEYS or k == "artUrl"}

    out_dir = settings.root / datetime.now().strftime(settings.subdir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        *base,
        "--no-progress",
        "--extract-audio", "--audio-format", "mp3",
        "--embed-metadata",
        "--write-thumbnail",
        "--print", "after_move:%(filepath)s\t%(webpage_url)s",
        "--paths", str(out_dir),
        "--output", _output_template(site, kind, hints, settings.template),
    ]
    if settings.archive and not force:
        settings.archive.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--download-archive", str(settings.archive)]
    cmd += settings.ytdlp_args
    cmd += ["--yes-playlist"] if kind == "album" else ["--no-playlist"]
    if playlist_items:
        cmd += ["--playlist-items", playlist_items]
    cmd += ["--", target]

    proc = _ytdlp(cmd)
    saved: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        path, _, page = line.strip().partition("\t")
        if path and Path(path).is_file():
            saved.append((path, page))
    errors = [line for line in proc.stderr.splitlines() if line.startswith("ERROR")]

    if not saved:
        if proc.returncode == 0:
            return [], "Already downloaded (in scrawl's archive)"
        raise JobError(errors[-1] if errors else f"yt-dlp exited with code {proc.returncode}")

    hint_art = None
    if hints.get("artUrl"):
        raw = tagging.fetch_art(hints["artUrl"])
        if raw:
            try:
                hint_art = tagging.square_jpeg(raw, settings.art_size, settings.art_quality)
            except Exception as e:
                log.warning("Hint art unusable: %s", e)

    for path, page in saved:
        art = hint_art
        for thumb in _thumbs_for(path):
            if art is None:
                try:
                    art = tagging.square_jpeg(thumb.read_bytes(), settings.art_size, settings.art_quality)
                except Exception as e:
                    log.warning("Thumbnail %s unusable: %s", thumb, e)
            thumb.unlink(missing_ok=True)
        source = url if site.mode == "search" else (page if page.startswith("http") else url)
        try:
            tagging.apply(path, hints, site.hints_override, art, source_url=source)
        except Exception as e:
            log.exception("Tagging failed for %s", path)
            errors.append(f"Tagging failed for {Path(path).name}: {e}")

    files = [p for p, _ in saved]
    if library is not None:
        library.add_files(files)

    message = f"Saved {len(files)} file{'s' if len(files) != 1 else ''} to {out_dir}"
    if skipped:
        message += f" (skipped {skipped} already in your collection)"
    if proc.returncode != 0 or errors:
        message += f"; some problems: {errors[-1] if errors else 'exit code ' + str(proc.returncode)}"
    return files, message


def _output_template(site, kind: str, hints: dict, default: str) -> str:
    """Sites whose hints override yt-dlp's tags (e.g. YouTube videos found on Discogs) also take
    the file name from them, since the video title is often 'Uploader - Something [CAT001]'."""
    if not site.hints_override or kind != "track" or not hints.get("title"):
        return default
    name = " - ".join(v for v in (hints.get("artist"), hints["title"]) if v)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:180].strip(" .") or "Untitled"
    return name.replace("%", "%%") + ".%(ext)s"


def _album_tracks_to_fetch(base: list[str], target: str, hints: dict, library: Library,
                           page_tracks: list) -> tuple[str | None, int, int]:
    """Lists the album and checks each track against the library, using the same details the
    page's track buttons used (page_tracks: [{url, title, artist, duration}]) so both agree.
    Returns (--playlist-items value, number skipped, total). "" means nothing to fetch;
    None means fetch everything (listing failed, or nothing is owned)."""
    by_url = {}
    for t in page_tracks:
        if isinstance(t, dict) and isinstance(t.get("url"), str):
            by_url[matching.norm_url(t["url"])] = t

    proc = _ytdlp([*base, "--flat-playlist", "--dump-single-json", "--", target], timeout=120)
    try:
        entries = json.loads(proc.stdout).get("entries") or []
    except (json.JSONDecodeError, AttributeError):
        log.warning("Could not list album tracks; downloading all of them")
        return None, 0, 0

    wanted = []
    for i, entry in enumerate(entries, start=1):
        page = by_url.get(matching.norm_url(entry.get("url")), {})
        result = library.lookup(entry.get("url"), {
            "title": page.get("title") or entry.get("title"),
            "artist": page.get("artist") or hints.get("artist"),
            "albumArtist": hints.get("albumArtist"),
            "duration": page.get("duration"),
        })
        if result["status"] != "found":
            wanted.append(i)
    skipped = len(entries) - len(wanted)
    if skipped == 0:
        return None, 0, len(entries)
    log.info("Album: %d of %d tracks already owned", skipped, len(entries))
    return ",".join(map(str, wanted)), skipped, len(entries)


def _ytdlp(cmd: list[str], timeout: int = TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    log.info("Running: %s", subprocess.list2cmdline(cmd))
    env = os.environ | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise JobError("yt-dlp timed out")
    except FileNotFoundError as e:
        raise JobError(f"Could not start yt-dlp: {e}")
    for line in proc.stderr.splitlines():
        log.debug("yt-dlp: %s", line)
    return proc


def _thumbs_for(media_file: str) -> list[Path]:
    stem = Path(media_file).with_suffix("")
    return [p for p in (stem.with_name(stem.name + ext) for ext in THUMB_EXTS) if p.exists()]
