"""Persistent job queue in SQLite, so a restart mid-download simply resumes."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id       TEXT PRIMARY KEY,
    created  REAL NOT NULL,
    updated  REAL NOT NULL,
    state    TEXT NOT NULL,          -- queued | running | done | failed
    request  TEXT NOT NULL,          -- JSON body as received
    message  TEXT NOT NULL DEFAULT '',
    files    TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, created);
"""

KEEP_FINISHED_DAYS = 30


class JobStore:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        with self._lock:
            self._db.executescript(SCHEMA)
            # Anything left running when we last stopped gets another go.
            self._db.execute("UPDATE jobs SET state='queued', updated=? WHERE state='running'", (time.time(),))
            self._db.execute(
                "DELETE FROM jobs WHERE state IN ('done','failed') AND updated < ?",
                (time.time() - KEEP_FINISHED_DAYS * 86400,),
            )

    def add(self, request: dict) -> str:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO jobs (id, created, updated, state, request) VALUES (?,?,?,?,?)",
                (job_id, now, now, "queued", json.dumps(request)),
            )
            self._wake.notify()
        return job_id

    def take(self, timeout: float) -> dict | None:
        """Block until a queued job exists, mark it running and return it."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while True:
                row = self._db.execute(
                    "SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1"
                ).fetchone()
                if row:
                    self._db.execute(
                        "UPDATE jobs SET state='running', updated=? WHERE id=?", (time.time(), row["id"])
                    )
                    return self._to_dict(row) | {"state": "running"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._wake.wait(remaining)

    def update(self, job_id: str, *, state: str | None = None, message: str | None = None,
               files: list[str] | None = None) -> None:
        sets, args = ["updated=?"], [time.time()]
        if state is not None:
            sets.append("state=?"); args.append(state)
        if message is not None:
            sets.append("message=?"); args.append(message)
        if files is not None:
            sets.append("files=?"); args.append(json.dumps(files))
        with self._lock:
            self._db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", (*args, job_id))

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._to_dict(row) if row else None

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [self._to_dict(r) for r in rows]

    def busy(self) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1"
            ).fetchone() is not None

    @staticmethod
    def _to_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "created": row["created"],
            "updated": row["updated"],
            "state": row["state"],
            "request": json.loads(row["request"]),
            "message": row["message"],
            "files": json.loads(row["files"]),
        }
