"""Index of the music collection, kept in memory so lookups never touch the disk.

The index is persisted to SQLite so a restart has answers immediately; a background
thread rescans every few minutes, re-reading tags only for new or changed files.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, fields
from pathlib import Path

import mutagen
from mutagen.easyid3 import EasyID3

from . import matching
from .config import ConfigStore
from .tagging import URL_TAG

log = logging.getLogger("scrawl")

EasyID3.RegisterTXXXKey(URL_TAG, URL_TAG)

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path        TEXT PRIMARY KEY,
    size        INTEGER NOT NULL,
    mtime       REAL NOT NULL,
    artist      TEXT,
    albumartist TEXT,
    title       TEXT,
    album       TEXT,
    duration    REAL,
    url         TEXT
);
"""

# Tag names across formats (easy ID3/MP4, Vorbis comments, ASF, raw ID3 in WAV/AIFF).
TAG_NAMES = {
    "artist": ("artist", "author", "tpe1"),
    "albumartist": ("albumartist", "album artist", "album_artist", "wm/albumartist", "tpe2"),
    "title": ("title", "tit2"),
    "album": ("album", "wm/albumtitle", "talb"),
    "url": (URL_TAG, "txxx:" + URL_TAG),
}

STRICT_LENGTH_TOLERANCE = 10  # seconds: same name but a different length is probably another version
LOOSE_LENGTH_TOLERANCE = 3    # seconds: a looser name match needs the length to agree closely


@dataclass
class Entry:
    path: str
    size: int
    mtime: float
    artist: str | None = None
    albumartist: str | None = None
    title: str | None = None
    album: str | None = None
    duration: float | None = None
    url: str | None = None

    def row(self):
        return (self.path, self.size, self.mtime, self.artist, self.albumartist, self.title, self.album,
                self.duration, self.url)


def read_entry(path: str, size: int, mtime: float, roots: list[str]) -> Entry:
    entry = Entry(path, size, mtime)
    try:
        audio = mutagen.File(path, easy=True)
    except Exception as e:
        log.debug("Unreadable %s: %s", path, e)
        audio = None
    if audio is not None:
        if audio.info is not None and getattr(audio.info, "length", None):
            entry.duration = float(audio.info.length)
        tags = {}
        if audio.tags:
            try:
                for key, value in audio.tags.items():
                    text = _tag_text(value)
                    if text:
                        tags[str(key).casefold()] = text
            except Exception as e:
                log.debug("Odd tags in %s: %s", path, e)
        for field, names in TAG_NAMES.items():
            for name in names:
                if tags.get(name):
                    setattr(entry, field, tags[name])
                    break
    if not entry.title or not (entry.artist or entry.albumartist):
        guess = matching.guess_from_path(path, roots)
        entry.title = entry.title or guess.get("title")
        entry.artist = entry.artist or guess.get("artist")
        entry.album = entry.album or guess.get("album")
    return entry


class Library:
    def __init__(self, db_path: Path, config: ConfigStore):
        self._config = config
        self._db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        columns = [r[1] for r in self._db.execute("PRAGMA table_info(files)")]
        if columns and columns != [f.name for f in fields(Entry)]:
            # Written by another version of scrawl: start again so every file's tags are re-read.
            log.info("Library index format changed; rebuilding it")
            self._db.execute("DROP TABLE files")
        self._db.executescript(SCHEMA)
        self._lock = threading.RLock()
        self._entries: dict[str, Entry] = {}
        self._by_url: dict[str, str] = {}
        self._by_strict: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._by_loose: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._wake = threading.Event()
        self._scan_done = threading.Condition()
        self._scan_count = 0
        self.ready = False
        self.scanning = False
        self.last_scan: float | None = None

        rows = self._db.execute("SELECT * FROM files").fetchall()
        for row in rows:
            self._add_to_index(Entry(*row))
        if rows:
            self.ready = True
        log.info("Library index loaded: %d files", len(rows))

    # ---------- background scanning ----------

    def start(self, stop: threading.Event) -> None:
        def loop():
            while not stop.is_set():
                try:
                    self.scan()
                except Exception:
                    log.exception("Library scan failed")
                minutes = self._config.get().rescan_minutes
                self._wake.wait(max(1.0, minutes * 60))
                self._wake.clear()

        threading.Thread(target=loop, name="library", daemon=True).start()

    def request_rescan(self, wait: float = 0) -> bool:
        """Trigger a scan now. With wait > 0, block until it finishes (or the timeout passes)."""
        with self._scan_done:
            target = self._scan_count + (2 if self.scanning else 1)
        self._wake.set()
        if wait <= 0:
            return False
        with self._scan_done:
            return self._scan_done.wait_for(lambda: self._scan_count >= target, timeout=wait)

    def scan(self) -> None:
        settings = self._config.get()
        roots = [str(r) for r in settings.library_roots]
        exts = settings.library_extensions
        started = time.monotonic()
        self.scanning = True
        try:
            seen: dict[str, tuple[int, float]] = {}
            for root in roots:
                if os.path.isdir(root):
                    self._walk(root, exts, seen)

            with self._lock:
                known = {p: (e.size, e.mtime) for p, e in self._entries.items()}
            changed = [p for p, stat in seen.items() if known.get(p) != stat]
            removed = [p for p in known if p not in seen]

            fresh = [read_entry(p, *seen[p], roots) for p in changed]

            self._db.execute("BEGIN")
            self._db.executemany("DELETE FROM files WHERE path=?", [(p,) for p in removed])
            self._db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?)", [e.row() for e in fresh])
            self._db.execute("COMMIT")

            if changed or removed:
                with self._lock:
                    for p in removed:
                        self._entries.pop(p, None)
                    for e in fresh:
                        self._entries[e.path] = e
                    self._rebuild_index()
            self.ready = True
            self.last_scan = time.time()
            elapsed = time.monotonic() - started
            if changed or removed or elapsed > 5:
                log.info("Library scan: %d files, %d new/changed, %d removed, %.1fs",
                         len(seen), len(changed), len(removed), elapsed)
        finally:
            self.scanning = False
            with self._scan_done:
                self._scan_count += 1
                self._scan_done.notify_all()

    @staticmethod
    def _walk(root: str, exts: set[str], seen: dict) -> None:
        stack = [root]
        while stack:
            folder = stack.pop()
            try:
                with os.scandir(folder) as it:
                    for item in it:
                        if item.name.startswith("."):
                            continue
                        try:
                            if item.is_dir(follow_symlinks=False):
                                stack.append(item.path)
                            elif os.path.splitext(item.name)[1].lower() in exts:
                                st = item.stat(follow_symlinks=False)
                                seen[item.path] = (st.st_size, st.st_mtime)
                        except OSError:
                            continue
            except OSError as e:
                log.debug("Cannot read %s: %s", folder, e)

    def add_files(self, paths: list[str]) -> None:
        """Index files scrawl just wrote, so they show as owned straight away."""
        roots = [str(r) for r in self._config.get().library_roots]
        fresh = []
        for p in paths:
            try:
                st = os.stat(p)
            except OSError:
                continue
            fresh.append(read_entry(p, st.st_size, st.st_mtime, roots))
        if not fresh:
            return
        self._db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?)", [e.row() for e in fresh])
        with self._lock:
            for e in fresh:
                self._entries[e.path] = e
            self._rebuild_index()

    # ---------- index ----------

    def _rebuild_index(self) -> None:
        self._by_url = {}
        self._by_strict = defaultdict(set)
        self._by_loose = defaultdict(set)
        for e in self._entries.values():
            self._index_entry(e)

    def _add_to_index(self, e: Entry) -> None:
        self._entries[e.path] = e
        self._index_entry(e)

    def _index_entry(self, e: Entry) -> None:
        url = matching.norm_url(e.url)
        if url:
            self._by_url[url] = e.path
        if not e.title:
            return
        strict, loose = matching.strict_title(e.title), matching.loose_title(e.title)
        for a in matching.artist_keys(e.artist, e.albumartist):
            if strict:
                self._by_strict[(a, strict)].add(e.path)
            if loose:
                self._by_loose[(a, loose)].add(e.path)

    # ---------- lookups ----------

    def status(self) -> dict:
        with self._lock:
            count = len(self._entries)
        return {"ready": self.ready, "scanning": self.scanning, "files": count, "lastScan": self.last_scan}

    def lookup(self, url: str | None, hints: dict) -> dict:
        if not self.ready:
            return {"status": "indexing"}
        with self._lock:
            path = self._by_url.get(matching.norm_url(url))
            if path and path in self._entries:
                return {"status": "found", "match": "url", "path": path}

            duration = _float(hints.get("duration"))
            for artists, title in _queries(hints):
                strict = self._candidates(self._by_strict, artists, matching.strict_title(title))
                if strict:
                    best, diff = self._closest(strict, duration)
                    if diff is not None and diff > STRICT_LENGTH_TOLERANCE:
                        return {"status": "maybe", "match": "tags", "path": best,
                                "reason": f"same name, but length differs by {diff:.0f}s"}
                    return {"status": "found", "match": "tags", "path": best}

            for artists, title in _queries(hints):
                loose = self._candidates(self._by_loose, artists, matching.loose_title(title))
                if loose:
                    best, diff = self._closest(loose, duration)
                    if diff is not None and diff <= LOOSE_LENGTH_TOLERANCE:
                        return {"status": "found", "match": "loose", "path": best}
                    reason = "similar name" + (f", length differs by {diff:.0f}s" if diff is not None else "")
                    return {"status": "maybe", "match": "loose", "path": best, "reason": reason}

        return {"status": "missing"}

    @staticmethod
    def _candidates(index, artists: set[str], title: str) -> set[str]:
        if not title:
            return set()
        found = set()
        for a in artists:
            found |= index.get((a, title), set())
        return found

    def _closest(self, paths: set[str], duration: float | None) -> tuple[str, float | None]:
        entries = [self._entries[p] for p in paths if p in self._entries]
        if duration is None or not any(e.duration for e in entries):
            return sorted(paths)[0], None
        timed = [e for e in entries if e.duration]
        best = min(timed, key=lambda e: abs(e.duration - duration))
        return best.path, abs(best.duration - duration)


def _queries(hints: dict):
    """(artist keys, title) pairs to try. Compilations often put 'Artist - Title' in the title."""
    title = hints.get("title")
    if not title:
        return
    artists = matching.artist_keys(hints.get("artist"), hints.get("albumArtist"))
    if artists:
        yield artists, title
    if " - " in title:
        artist, rest = title.split(" - ", 1)
        yield matching.artist_keys(artist), rest


def _tag_text(value) -> str:
    """First text value of a tag, whatever shape the format's library hands back."""
    if isinstance(value, list):
        value = value[0] if value else ""
    if hasattr(value, "text"):        # raw ID3 frame
        text = value.text
        value = text[0] if isinstance(text, list) and text else text
    elif hasattr(value, "value"):     # ASF attribute
        value = value.value
    return str(value).strip()


def _float(value) -> float | None:
    try:
        f = float(value)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None
