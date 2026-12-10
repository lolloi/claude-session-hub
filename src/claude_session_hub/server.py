"""Tiny local web server: the page plus a few JSON endpoints. Listens on 127.0.0.1 only."""

from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, urlparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import sessions
from .usage import Scanner, UsageIndex

STATIC = Path(__file__).parent / "static"


class Handler(SimpleHTTPRequestHandler):
    include_archived = False
    usage_index = None
    note_paths: dict = {}

    def host_ok(self) -> bool:
        """Answer only requests addressed to this computer by name.

        Blocks DNS rebinding: a web page that makes its own domain point to
        127.0.0.1 still sends its own name in the Host header.
        """
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            name = host[1:].split("]", 1)[0]
        else:
            name = host.rsplit(":", 1)[0] if ":" in host else host
        if name in ("127.0.0.1", "localhost", "::1"):
            return True
        self.send_error(403, "Open the page at http://127.0.0.1")
        return False

    def do_HEAD(self):  # noqa: N802
        if self.host_ok():
            super().do_HEAD()

    def do_GET(self):  # noqa: N802 (http.server naming)
        if not self.host_ok():
            return
        path = self.path.split("?", 1)[0]
        if path == "/api/snapshot":
            snap = sessions.snapshot(self.include_archived, self.usage_index)
            Handler.note_paths = {s["id"]: s["note"]["path"] for s in snap["sessions"] if s.get("note")}
            body = json.dumps(snap).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/sessions":
            body = json.dumps(sessions.light_snapshot(self.include_archived)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/note":
            sid = parse_qs(urlparse(self.path).query).get("session", [""])[0]
            note = self.note_paths.get(sid)
            if not note:
                self.send_error(404)
                return
            from .notes import read_note

            try:
                body = read_note(Path(note)).encode("utf-8")
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path not in ("/", "/index.html", "/app.js", "/style.css"):
            self.send_error(404)
            return
        super().do_GET()

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        # Always the page that matches the running version (no stale app.js after an update).
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        super().end_headers()

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass


def lower_priority() -> None:
    """The hub is a background helper: let everything else on the computer go first.

    Matters most for the first scan, which reads every transcript once. The git
    commands it starts inherit the lower priority too.
    """
    try:
        if os.name == "nt":
            import ctypes

            below_normal = 0x4000  # BELOW_NORMAL_PRIORITY_CLASS
            kernel32 = ctypes.windll.kernel32
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), below_normal)
        else:
            os.nice(5)
    except Exception:  # never stop the hub over this
        pass


def serve(port: int, include_archived: bool = False, scan: bool = True) -> ThreadingHTTPServer:
    handler = partial(Handler, directory=str(STATIC))
    Handler.include_archived = include_archived
    from .usage import cache_file

    Handler.usage_index = UsageIndex(cache=cache_file())
    if scan:
        lower_priority()
        Scanner(Handler.usage_index).start()
    return ThreadingHTTPServer(("127.0.0.1", port), handler)
