"""Runs one job: yt-dlp as a child process, then art + tag fixes on each resulting file."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import tagging
from .config import Settings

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
    for key in ("title", "artist", "album", "albumArtist", "trackNumber", "artUrl"):
        value = raw.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            out[key] = str(value).strip()[:500]
    return out


def run(request: dict, settings: Settings) -> tuple[list[str], str]:
    """Returns (saved files, human-readable message). Raises JobError on failure."""
    url = request["url"]
    kind = request.get("kind", "track")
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

    if kind == "album":
        hints = {k: v for k, v in hints.items() if k in ALBUM_HINT_KEYS or k == "artUrl"}

    out_dir = settings.root / datetime.now().strftime(settings.subdir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        *settings.ytdlp_command,
        "--ignore-config",
        "--no-progress",
        "--extract-audio", "--audio-format", "mp3",
        "--embed-metadata",
        "--write-thumbnail",
        "--print", "after_move:filepath",
        "--paths", str(out_dir),
        "--output", settings.template,
    ]
    if settings.archive:
        settings.archive.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--download-archive", str(settings.archive)]
    if settings.ffmpeg_location:
        cmd += ["--ffmpeg-location", settings.ffmpeg_location]
    cmd += settings.ytdlp_args
    cmd += site.args
    cmd += ["--yes-playlist"] if kind == "album" else ["--no-playlist"]
    cmd += ["--", target]

    log.info("Running: %s", subprocess.list2cmdline(cmd))
    env = os.environ | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, env=env, creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise JobError("yt-dlp timed out")
    except FileNotFoundError as e:
        raise JobError(f"Could not start yt-dlp: {e}")

    files = [line.strip() for line in proc.stdout.splitlines() if line.strip() and Path(line.strip()).is_file()]
    errors = [line for line in proc.stderr.splitlines() if line.startswith("ERROR")]
    for line in proc.stderr.splitlines():
        log.debug("yt-dlp: %s", line)

    if not files:
        if proc.returncode == 0:
            return [], "Already downloaded (in archive)"
        raise JobError(errors[-1] if errors else f"yt-dlp exited with code {proc.returncode}")

    hint_art = None
    if hints.get("artUrl"):
        raw = tagging.fetch_art(hints["artUrl"])
        if raw:
            try:
                hint_art = tagging.square_jpeg(raw, settings.art_size, settings.art_quality)
            except Exception as e:
                log.warning("Hint art unusable: %s", e)

    for f in files:
        art = hint_art
        for thumb in _thumbs_for(f):
            if art is None:
                try:
                    art = tagging.square_jpeg(thumb.read_bytes(), settings.art_size, settings.art_quality)
                except Exception as e:
                    log.warning("Thumbnail %s unusable: %s", thumb, e)
            thumb.unlink(missing_ok=True)
        try:
            tagging.apply(f, hints, site.hints_override, art)
        except Exception as e:
            log.exception("Tagging failed for %s", f)
            errors.append(f"Tagging failed for {Path(f).name}: {e}")

    message = f"Saved {len(files)} file{'s' if len(files) != 1 else ''} to {out_dir}"
    if proc.returncode != 0 or errors:
        message += f"; some problems: {errors[-1] if errors else 'exit code ' + str(proc.returncode)}"
    return files, message


def _thumbs_for(media_file: str) -> list[Path]:
    stem = Path(media_file).with_suffix("")
    return [p for p in (stem.with_name(stem.name + ext) for ext in THUMB_EXTS) if p.exists()]
