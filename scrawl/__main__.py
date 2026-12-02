"""Entry point.

    python -m scrawl            run the service
    python -m scrawl token      print the token the userscripts need
    python -m scrawl update     update yt-dlp now
"""

from __future__ import annotations

import argparse
import logging
import shutil
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__, downloader, updater
from .config import REPO_ROOT, ConfigStore, data_dir, load_token
from .jobs import JobStore
from .library import Library
from .server import make_server

log = logging.getLogger("scrawl")


def setup_logging(verbose: bool) -> None:
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    file_handler = RotatingFileHandler(data_dir() / "scrawl.log", maxBytes=1_000_000, backupCount=3,
                                       encoding="utf-8")
    file_handler.setFormatter(fmt)
    log.addHandler(file_handler)
    if sys.stderr is not None:  # None under pythonw.exe
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        log.addHandler(console)


def worker(store: JobStore, config: ConfigStore, library: Library, gate: downloader.Gate,
           stop: threading.Event) -> None:
    while not stop.is_set():
        job = store.take(timeout=5)
        if job is None:
            continue
        log.info("Starting %s: %s", job["id"], job["request"].get("url"))
        try:
            with gate:
                files, message = downloader.run(job["request"], config.get(), library)
            store.update(job["id"], state="done", message=message, files=files)
            log.info("Finished %s: %s", job["id"], message)
        except downloader.JobError as e:
            store.update(job["id"], state="failed", message=str(e))
            log.warning("Failed %s: %s", job["id"], e)
        except Exception as e:
            store.update(job["id"], state="failed", message=f"Internal error: {e}")
            log.exception("Crashed on %s", job["id"])


def serve(config: ConfigStore) -> int:
    settings = config.get()
    token = load_token()
    store = JobStore(data_dir() / "scrawl.db")
    library = Library(data_dir() / "library.db", config)
    gate = downloader.Gate()
    stop = threading.Event()

    if not settings.ffmpeg_location and not shutil.which("ffmpeg"):
        log.error("ffmpeg not found on PATH; mp3 conversion will fail. Install it (winget install Gyan.FFmpeg) "
                  "or set ytdlp.ffmpeg_location in config.toml")

    try:
        httpd = make_server(settings.host, settings.port, store, library, token)
    except OSError as e:
        log.error("Cannot listen on %s:%s (%s). Is scrawl already running?", settings.host, settings.port, e)
        return 1

    library.start(stop)
    for i in range(settings.workers):
        threading.Thread(target=worker, args=(store, config, library, gate, stop), name=f"worker-{i + 1}",
                         daemon=True).start()
    updater.start(config, gate, stop)

    def shutdown(*_):
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    log.info("scrawl %s listening on http://%s:%s, saving to %s", __version__, settings.host, settings.port,
             settings.root)
    httpd.serve_forever(poll_interval=1)
    log.info("Stopped")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="scrawl")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "token", "update"])
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "config.toml")
    parser.add_argument("--sites", type=Path, default=REPO_ROOT / "sites.toml")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    if args.command == "token":
        print(load_token())
        return 0

    setup_logging(args.verbose)
    config = ConfigStore(args.config, args.sites)
    if args.command == "update":
        updater.update_once(config, downloader.Gate())
        return 0
    return serve(config)


if __name__ == "__main__":
    sys.exit(main())
