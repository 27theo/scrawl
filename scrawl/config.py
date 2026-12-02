"""Loads config.toml and sites.toml. Both are re-read whenever they change on disk."""

from __future__ import annotations

import os
import secrets
import sys
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AUDIO_EXTS = ["mp3", "flac", "m4a", "mp4", "aac", "alac", "ogg", "oga", "opus", "wav", "aif", "aiff",
                      "wma", "ape", "wv", "dsf", "mpc"]


def data_dir() -> Path:
    """Machine-local state: database, logs, token. Never inside the repo."""
    if os.environ.get("SCRAWL_DATA_DIR"):  # for running a second, throwaway instance
        base_path = Path(os.environ["SCRAWL_DATA_DIR"])
        base_path.mkdir(parents=True, exist_ok=True)
        return base_path
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    path = base / "scrawl"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_token() -> str:
    """Shared secret the userscripts must send. Generated on first run."""
    path = data_dir() / "token.txt"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


@dataclass
class Site:
    name: str
    domains: list[str]
    mode: str = "direct"            # "direct": give yt-dlp the page URL; "search": search YouTube with hints
    hints_override: bool = False    # True: hints replace yt-dlp's tags; False: hints only fill gaps
    args: list[str] = field(default_factory=list)

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == d or host.endswith("." + d) for d in self.domains)


@dataclass
class Settings:
    host: str
    port: int
    root: Path
    subdir: str
    template: str
    archive: Path | None
    workers: int
    art_size: int
    art_quality: int
    ytdlp_command: list[str]
    ytdlp_args: list[str]
    ffmpeg_location: str | None
    auto_update_hours: float
    update_packages: list[str]
    library_roots: list[Path]
    library_extensions: set[str]
    rescan_minutes: float
    sites: dict[str, Site]

    def site_for(self, url: str, requested: str | None) -> Site | None:
        for site in self.sites.values():
            if site.matches(url):
                return site
        # Allows custom domains (e.g. Bandcamp artists on their own domain) when the script names the site.
        if requested and requested in self.sites:
            return self.sites[requested]
        return None


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


def _parse(config_path: Path, sites_path: Path) -> Settings:
    with open(config_path, "rb") as f:
        cfg = tomllib.load(f)
    with open(sites_path, "rb") as f:
        raw_sites = tomllib.load(f)

    server = cfg.get("server", {})
    dl = cfg.get("downloads", {})
    art = cfg.get("art", {})
    yt = cfg.get("ytdlp", {})

    sites = {
        name: Site(
            name=name,
            domains=[d.lower() for d in s.get("domains", [])],
            mode=s.get("mode", "direct"),
            hints_override=bool(s.get("hints_override", False)),
            args=list(s.get("args", [])),
        )
        for name, s in raw_sites.items()
    }

    command = yt.get("command") or [sys.executable, "-m", "yt_dlp"]
    if isinstance(command, str):
        command = [command]
    # pythonw.exe has no console; use python.exe alongside it for child processes.
    command = [_console_python(c) for c in command]

    lib = cfg.get("library", {})
    root = _expand(dl.get("root", "~/Music/_Collection"))
    archive = dl.get("archive")
    return Settings(
        host=server.get("host", "127.0.0.1"),
        port=int(server.get("port", 8765)),
        root=root,
        subdir=dl.get("subdir", "%Y-%m"),
        template=dl.get("template", "%(artist)s - %(title)s.%(ext)s"),
        archive=_expand(archive) if archive else None,
        workers=max(1, int(dl.get("workers", 1))),
        art_size=int(art.get("size", 700)),
        art_quality=int(art.get("quality", 90)),
        ytdlp_command=command,
        ytdlp_args=list(yt.get("args", [])),
        ffmpeg_location=yt.get("ffmpeg_location") or None,
        auto_update_hours=float(yt.get("auto_update_hours", 24)),
        update_packages=list(yt.get("update_packages", ["yt-dlp[default,curl-cffi]"])),
        library_roots=[_expand(r) for r in lib.get("roots", [])] or [root],
        library_extensions={"." + e.lower().lstrip(".") for e in lib.get("extensions", DEFAULT_AUDIO_EXTS)},
        rescan_minutes=float(lib.get("rescan_minutes", 5)),
        sites=sites,
    )


def _console_python(exe: str) -> str:
    p = Path(exe)
    if p.name.lower() == "pythonw.exe":
        candidate = p.with_name("python.exe")
        if candidate.exists():
            return str(candidate)
    return exe


class ConfigStore:
    """Hands out the current Settings, reloading when either file's mtime changes."""

    def __init__(self, config_path: Path, sites_path: Path):
        self.config_path = config_path
        self.sites_path = sites_path
        self._lock = threading.Lock()
        self._stamp: tuple[float, float] | None = None
        self._settings: Settings | None = None

    def get(self) -> Settings:
        with self._lock:
            stamp = (self.config_path.stat().st_mtime, self.sites_path.stat().st_mtime)
            if stamp != self._stamp:
                try:
                    self._settings = _parse(self.config_path, self.sites_path)
                    self._stamp = stamp
                except Exception:
                    if self._settings is None:
                        raise
                    # Keep the last good config if an edit is mid-save or invalid.
                    import logging
                    logging.getLogger("scrawl").exception("Config reload failed; keeping previous config")
            return self._settings
