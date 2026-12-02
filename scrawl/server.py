"""Tiny localhost HTTP API used by the userscripts."""

from __future__ import annotations

import hmac
import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .config import REPO_ROOT
from .jobs import JobStore
from .library import Library

log = logging.getLogger("scrawl")

MAX_BODY = 256 * 1024
MAX_LOOKUPS = 500
JOB_PATH = re.compile(r"^/jobs/([0-9a-f]{1,32})$")
LIB_DIR = REPO_ROOT / "userscripts"


def make_server(host: str, port: int, store: JobStore, library: Library, token: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"scrawl/{__version__}"

        # Requests from web pages carrying our custom token header trigger a CORS preflight.
        # We never approve it, so ordinary sites cannot reach the API; Tampermonkey's
        # GM_xmlhttpRequest is not subject to CORS.
        def do_OPTIONS(self):
            self._send(403, {"error": "forbidden"})

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/health":
                return self._send(200, {"ok": True, "version": __version__})
            if path.startswith("/lib/"):
                return self._send_lib(path[len("/lib/"):])
            if not self._authorised():
                return
            if path == "/jobs":
                return self._send(200, {"jobs": store.recent()})
            if path == "/library":
                return self._send(200, library.status())
            m = JOB_PATH.match(path)
            if m:
                job = store.get(m.group(1))
                return self._send(200, job) if job else self._send(404, {"error": "no such job"})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path not in ("/jobs", "/lookup", "/library/rescan"):
                return self._send(404, {"error": "not found"})
            if not self._authorised():
                return
            body = self._read_json()
            if body is None:
                return

            if path == "/lookup":
                items = body.get("items") if isinstance(body, dict) else None
                if not isinstance(items, list) or len(items) > MAX_LOOKUPS:
                    return self._send(400, {"error": f"items must be a list of at most {MAX_LOOKUPS}"})
                results = {}
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("key"), str):
                        hints = item.get("hints") if isinstance(item.get("hints"), dict) else {}
                        url = item.get("url") if isinstance(item.get("url"), str) else None
                        results[item["key"]] = library.lookup(url, hints)
                return self._send(200, {"ready": library.ready, "results": results})

            if path == "/library/rescan":
                wait = body.get("wait", 0) if isinstance(body, dict) else 0
                wait = min(float(wait), 120) if isinstance(wait, (int, float)) else 0
                done = library.request_rescan(wait=wait)
                return self._send(200, {"done": done} | library.status())

            error = validate(body)
            if error:
                return self._send(400, {"error": error})
            job_id = store.add(body)
            log.info("Queued %s: %s (%s%s)", job_id, body["url"], body.get("kind", "track"),
                     ", forced" if body.get("force") else "")
            self._send(202, {"id": job_id})

        def _read_json(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY:
                self._send(400, {"error": "bad body length"})
                return None
            try:
                return json.loads(self.rfile.read(length))
            except json.JSONDecodeError:
                self._send(400, {"error": "invalid JSON"})
                return None

        def _authorised(self) -> bool:
            supplied = self.headers.get("X-Scrawl-Token", "")
            if hmac.compare_digest(supplied.encode(), token.encode()):
                return True
            self._send(401, {"error": "bad or missing X-Scrawl-Token"})
            return False

        def _send_lib(self, name: str):
            if not re.fullmatch(r"[a-z0-9_-]+\.js", name):
                return self._send(404, {"error": "not found"})
            file = LIB_DIR / name
            if not file.is_file():
                return self._send(404, {"error": "not found"})
            data = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _send(self, status: int, payload: dict):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

    return ThreadingHTTPServer((host, port), Handler)


def validate(body) -> str | None:
    if not isinstance(body, dict):
        return "body must be a JSON object"
    url = body.get("url")
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return "url must be an http(s) URL"
    if body.get("kind", "track") not in ("track", "album"):
        return "kind must be 'track' or 'album'"
    if "hints" in body and not isinstance(body["hints"], dict):
        return "hints must be an object"
    if "site" in body and not isinstance(body["site"], str):
        return "site must be a string"
    if "force" in body and not isinstance(body["force"], bool):
        return "force must be true or false"
    if "tracks" in body and not isinstance(body["tracks"], list):
        return "tracks must be a list"
    return None
