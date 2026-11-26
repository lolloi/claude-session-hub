"""Tiny local web server: the page plus one JSON endpoint. Listens on 127.0.0.1 only."""

from __future__ import annotations

import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import sessions
from .usage import Scanner, UsageIndex

STATIC = Path(__file__).parent / "static"


class Handler(SimpleHTTPRequestHandler):
    include_archived = False
    usage_index = None

    def do_GET(self):  # noqa: N802 (http.server naming)
        path = self.path.split("?", 1)[0]
        if path == "/api/snapshot":
            body = json.dumps(sessions.snapshot(self.include_archived, self.usage_index)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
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
        super().end_headers()

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass


def serve(port: int, include_archived: bool = False) -> ThreadingHTTPServer:
    handler = partial(Handler, directory=str(STATIC))
    Handler.include_archived = include_archived
    Handler.usage_index = UsageIndex()
    Scanner(Handler.usage_index).start()
    return ThreadingHTTPServer(("127.0.0.1", port), handler)
