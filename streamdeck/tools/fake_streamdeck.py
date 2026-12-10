"""Runs the plugin against a fake Stream Deck and a fake hub, and checks what it does.

    python3 tools/fake_streamdeck.py /path/to/node

No Stream Deck needed. Pressing keys only prints the link (SESSIONHUB_DRYRUN=1).
"""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "io.github.lolloi.sessionhub.sdPlugin"
NOW = time.time()
SNAPSHOT = {"sessions": [
    {"id": "local_done", "title": "Docs rewrite", "state": "idle", "source": "desktop", "last_activity": NOW - 50},
    {"id": "local_wait_new", "title": "API refactor with a very long title indeed", "state": "waiting",
     "source": "desktop", "waiting_since": NOW - 10, "last_activity": NOW - 10},
    {"id": "local_work", "title": "Tests", "state": "working", "source": "terminal", "last_activity": NOW - 5},
    {"id": "local_wait_old", "title": "Release <0.2>", "state": "waiting", "source": "desktop",
     "waiting_since": NOW - 300, "last_activity": NOW - 300},
    {"id": "local_archived", "title": "Old", "state": "waiting", "source": "desktop", "archived": True},
]}
hub_on = True
hub_path = "/api/sessions"  # an older hub has only /api/snapshot
asked = []


class Hub(BaseHTTPRequestHandler):
    def do_GET(self):
        asked.append(self.path)
        if not hub_on:
            self.send_error(503)
            return
        if self.path != hub_path:
            self.send_error(404)
            return
        body = json.dumps(SNAPSHOT).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def recv_frame(conn):
    head = conn.recv(2)
    if len(head) < 2:
        return None
    n = head[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", conn.recv(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", conn.recv(8))[0]
    mask = conn.recv(4) if head[1] & 0x80 else b"\0\0\0\0"
    data = b""
    while len(data) < n:
        data += conn.recv(n - len(data))
    return bytes(b ^ mask[i % 4] for i, b in enumerate(data)).decode()


def send_frame(conn, text):
    data = text.encode()
    head = bytes([0x81, len(data)]) if len(data) < 126 else bytes([0x81, 126]) + struct.pack(">H", len(data))
    conn.sendall(head + data)


def key(context, action, row, col):
    return json.dumps({"event": "willAppear", "action": f"io.github.lolloi.sessionhub.{action}",
                       "context": context, "device": "DEV1",
                       "payload": {"coordinates": {"row": row, "column": col}, "settings": {}}})


def main(node, old_hub=False):
    global hub_on, hub_path
    hub_on, hub_path = True, "/api/snapshot" if old_hub else "/api/sessions"
    asked.clear()
    hub = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    env = dict(os.environ, SESSIONHUB_DRYRUN="1", SESSIONHUB_PORT=str(hub.server_address[1]))
    proc = subprocess.Popen([node, str(PLUGIN / "bin" / "plugin.js"), "-port", str(srv.getsockname()[1]),
                             "-pluginUUID", "PLUG", "-registerEvent", "registerPlugin", "-info", "{}"],
                            env=env, stdout=subprocess.PIPE, text=True)
    conn, _ = srv.accept()
    req = conn.recv(4096).decode()
    wskey = [l.split(":", 1)[1].strip() for l in req.split("\r\n") if l.lower().startswith("sec-websocket-key")][0]
    accept = base64.b64encode(hashlib.sha1((wskey + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
    conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode())
    reg = json.loads(recv_frame(conn))
    assert reg == {"event": "registerPlugin", "uuid": "PLUG"}, reg

    images = {}
    conn.settimeout(0.3)

    def drain(seconds):
        end = time.time() + seconds
        while time.time() < end:
            try:
                msg = recv_frame(conn)
            except socket.timeout:
                continue
            if msg is None:
                return
            m = json.loads(msg)
            if m["event"] == "setImage":
                svg = urllib.parse.unquote(m["payload"]["image"].split(",", 1)[1])
                texts = [t.split(">", 1)[1] for t in svg.split("</text>")[:-1]]
                images[m["context"]] = [t.split(">")[-1] for t in texts]

    # Keys placed out of order on purpose: slots follow rows, then columns.
    for ctx, act, r, c in [("K3", "session", 1, 0), ("K1", "session", 0, 0), ("K2", "session", 0, 1),
                           ("K4", "session", 1, 1), ("K5", "session", 1, 2), ("W", "waiting", 0, 2)]:
        send_frame(conn, key(ctx, act, r, c))
    drain(2)
    for ctx in ["K1", "K2", "K3", "K4", "K5", "W"]:
        print(ctx, images.get(ctx))
    assert images["K1"][-1] == "WAITING" and images["K1"][0].startswith("Release"), images["K1"]
    assert "&lt;0.2&gt;" in images["K1"][0] + images["K1"][1], "title must be escaped"
    assert images["K2"][-1] == "WAITING" and images["K2"][0] == "API", images["K2"]
    assert images["K2"][2].endswith("…"), images["K2"]
    assert images["K3"][-1] == "WORKING", images["K3"]
    assert images["K4"][-1] == "DONE", images["K4"]
    assert images["K5"] == ["—"], images["K5"]
    assert images["W"] == ["2", "WAITING"], images["W"]

    for ctx in ["K1", "K3", "W"]:
        send_frame(conn, json.dumps({"event": "keyDown", "context": ctx, "action": "x", "payload": {}}))
    drain(1)

    hub_on = False
    drain(6.5)
    print("hub off:", images["K1"], images["W"])
    assert images["K1"] == ["Session", "Hub off", "HUB OFF"], images["K1"]
    send_frame(conn, json.dumps({"event": "keyDown", "context": "K1", "action": "x", "payload": {}}))
    conn.settimeout(2)
    alert = json.loads(recv_frame(conn))
    assert alert == {"event": "showAlert", "context": "K1"}, alert

    conn.close()
    proc.wait(timeout=5)
    opened = [l for l in proc.stdout.read().splitlines() if l.startswith("OPEN ")]
    print("\n".join(opened))
    hub_port = hub.server_address[1]
    assert opened == ["OPEN claude://claude.ai/epitaxy/local_wait_old",
                      f"OPEN http://127.0.0.1:{hub_port}/",
                      "OPEN claude://code/needs-input"], opened
    if old_hub:
        assert asked[:2] == ["/api/sessions", "/api/snapshot"] and set(asked[2:]) == {"/api/snapshot"}, asked
    else:
        assert set(asked) == {"/api/sessions"}, asked
    print("ALL GOOD" + (" (older hub)" if old_hub else ""))


if __name__ == "__main__":
    node = sys.argv[1] if len(sys.argv) > 1 else "node"
    main(node)
    main(node, old_hub=True)
