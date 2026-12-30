# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A small web server for live sharing — Python's standard library only.

Two secret links: one to **view**, one to **view and comment**. Without
one of them every address answers 404, as if nothing were there. Guests
learn of every change through Server-Sent Events and fetch only the
object blocks they do not have yet.

Thread safety: the Qt thread calls :meth:`LiveServer.publish`; the
server's threads only read what was published, under a lock. A comment
arriving from a guest goes to ``on_comment(dict)``, called on the server
thread: the extension hands it over to the Qt thread itself.
"""
from __future__ import annotations

import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

MAX_BODY = 4096
MAX_TEXT = 500
MAX_COMMENTS = 500
HEARTBEAT = 15.0


def lan_address() -> str:
    """This machine's address on the local network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class LiveServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 0,
                 on_comment=None) -> None:
        self.view_key = secrets.token_urlsafe(12)
        self.comment_key = secrets.token_urlsafe(12)
        self.on_comment = on_comment
        self._lock = threading.Condition()
        self.rev = 0
        self.order: list = []
        self.blocks: dict = {}
        self.look: dict = {}
        self.textures: dict = {}           # picture id → file, the shown ones
        self.camera = None
        self.comments: list = []
        self.guests: dict = {}            # address → last seen
        self._viewer = (Path(__file__).with_name("visor.html")
                        .read_text(encoding="utf-8"))
        handler = self._handler()
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread = None
        self._stopped = False

    # ---- life ------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        name="en-vivo", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._lock.notify_all()
        self.httpd.shutdown()
        self.httpd.server_close()

    def links(self, host: str | None = None) -> dict:
        host = host or lan_address()
        base = f"http://{host}:{self.port}/"
        return {"view": f"{base}?k={self.view_key}",
                "comment": f"{base}?k={self.comment_key}"}

    # ---- from the Qt thread ---------------------------------------------
    def publish(self, order=None, blocks=None, camera=None,
                comments=None, look=None, textures=None) -> None:
        with self._lock:
            if textures is not None:
                self.textures = dict(textures)
            if look is not None:
                self.look = dict(look)
            if order is not None:
                self.order = list(order)
                self.blocks = {b: blocks[b] for b in order if b in blocks}
            if camera is not None:
                self.camera = camera
            if comments is not None:
                self.comments = list(comments)[-MAX_COMMENTS:]
            self.rev += 1
            self._lock.notify_all()

    def guest_count(self, within: float = 40.0) -> int:
        now = time.monotonic()
        with self._lock:
            return sum(1 for t in self.guests.values() if now - t < within)

    # ---- HTTP ----------------------------------------------------------------
    def _role(self, query) -> str | None:
        key = (parse_qs(query).get("k") or [""])[0]
        if secrets.compare_digest(key, self.comment_key):
            return "comment"
        if secrets.compare_digest(key, self.view_key):
            return "view"
        return None

    def _state(self, role) -> dict:
        with self._lock:
            return {"rev": self.rev, "order": self.order,
                    "camera": self.camera, "comments": self.comments,
                    "look": self.look, "can_comment": role == "comment"}

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):        # quiet
                pass

            def _send(self, code, body: bytes, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj, code=200):
                self._send(code, json.dumps(obj).encode("utf-8"))

            def _seen(self):
                with server._lock:
                    server.guests[self.client_address[0]] = time.monotonic()

            def do_GET(self):  # noqa: N802
                url = urlparse(self.path)
                role = server._role(url.query)
                if role is None:
                    self._send(404, b"not found", "text/plain")
                    return
                self._seen()
                if url.path == "/":
                    self._send(200, server._viewer.encode("utf-8"),
                               "text/html; charset=utf-8")
                elif url.path == "/api/state":
                    self._json(server._state(role))
                elif url.path.startswith("/api/block/"):
                    bid = url.path.rsplit("/", 1)[-1]
                    with server._lock:
                        block = server.blocks.get(bid)
                    if block is None:
                        self._send(404, b"{}")
                    else:
                        self._json(block)
                elif url.path.startswith("/api/tex/"):
                    self._texture(url.path.rsplit("/", 1)[-1])
                elif url.path == "/api/events":
                    self._events()
                else:
                    self._send(404, b"not found", "text/plain")

            def _texture(self, tid):
                # Only a picture a block wears: the id maps to its file.
                path = (server.textures or {}).get(tid)
                if not path:
                    self._send(404, b"not found", "text/plain")
                    return
                try:
                    with open(path, "rb") as fh:
                        body = fh.read()
                except OSError:
                    self._send(404, b"not found", "text/plain")
                    return
                import mimetypes
                ctype = mimetypes.guess_type(path)[0] or \
                    "application/octet-stream"
                if not ctype.startswith("image/"):
                    self._send(404, b"not found", "text/plain")
                    return
                self._send(200, body, ctype)

            def _events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                seen = -1
                try:
                    while True:
                        with server._lock:
                            if server._stopped:
                                return
                            if server.rev == seen:
                                server._lock.wait(HEARTBEAT)
                            rev, stopped = server.rev, server._stopped
                        if stopped:
                            return
                        if rev != seen:
                            seen = rev
                            self.wfile.write(f"data: {rev}\n\n".encode())
                        else:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        self._seen()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

            def do_POST(self):  # noqa: N802
                url = urlparse(self.path)
                role = server._role(url.query)
                if role != "comment" or url.path != "/api/comment":
                    self._send(404, b"not found", "text/plain")
                    return
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    n = 0
                if n <= 0 or n > MAX_BODY:
                    self._send(413, b"{}")
                    return
                try:
                    raw = json.loads(self.rfile.read(n).decode("utf-8"))
                    text = str(raw.get("text", "")).strip()[:MAX_TEXT]
                    name = str(raw.get("name", "")).strip()[:40]
                    point = raw.get("point")
                    if point is not None:
                        point = [float(x) for x in point][:3]
                        if len(point) != 3 or any(x != x or abs(x) > 1e7
                                                  for x in point):
                            point = None
                except (ValueError, TypeError, AttributeError):
                    self._send(400, b"{}")
                    return
                if not text:
                    self._send(400, b"{}")
                    return
                comment = {"text": text, "name": name or "?",
                           "point": point, "time": time.time()}
                self._seen()
                if server.on_comment is not None:
                    server.on_comment(comment)
                self._json({"ok": True})

        return Handler
