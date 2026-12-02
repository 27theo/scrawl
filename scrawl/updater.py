"""Keeps yt-dlp current. Sites break often and a fresh yt-dlp is usually the fix."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading

from .config import ConfigStore, _console_python
from .downloader import NO_WINDOW, Gate

log = logging.getLogger("scrawl")

FIRST_CHECK_DELAY = 30


def update_once(config: ConfigStore, gate: Gate) -> None:
    settings = config.get()
    default_cmd = [_console_python(sys.executable), "-m", "yt_dlp"]
    if settings.ytdlp_command == default_cmd:
        cmd = [default_cmd[0], "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
               *settings.update_packages]
    else:
        cmd = [*settings.ytdlp_command, "-U"]

    with gate.exclusive():  # never swap yt-dlp out from under a running download
        log.info("Updating: %s", subprocess.list2cmdline(cmd))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=600, creationflags=NO_WINDOW)
        except Exception as e:
            log.warning("Update failed to run: %s", e)
            return
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
    level = logging.INFO if proc.returncode == 0 else logging.WARNING
    log.log(level, "Update exited %s: %s", proc.returncode, " | ".join(tail))


def start(config: ConfigStore, gate: Gate, stop: threading.Event) -> None:
    def loop():
        if stop.wait(FIRST_CHECK_DELAY):
            return
        while True:
            hours = config.get().auto_update_hours
            if hours <= 0:
                return
            update_once(config, gate)
            if stop.wait(hours * 3600):
                return

    threading.Thread(target=loop, name="updater", daemon=True).start()
