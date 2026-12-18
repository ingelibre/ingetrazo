# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The room: who is walking where, passed round the local network.

One IngeTrazo opens the room (the host) and the others join it with the
invitation it shows: ``address:port/CODE``. Everything goes by UDP, small
packets a few times a second, no server elsewhere and no account:

- each guest sends its own packets to the host only;
- the host sends its own to every guest and passes each guest's on to the
  others, so everybody sees everybody;
- a packet whose code is not the room's is dropped, unread.

A packet: ``ITZG`` · kind (1 byte) · the room code (6 ASCII) · the sender's
id (uint32) · the body.

- ``H`` hello, once a second: JSON ``{"name": …, "color": [r, g, b],
  "mark": [x, y, z] or null}`` — the point the person is pointing at — and,
  from a host sharing its model, ``"model": {"v": n, "name": …, "port": p}``;
- ``S`` state, ~15 a second while walking: where the engineer stands, his
  heading, and his pose (22 bones: rotations and positions, float32);
- ``B`` bye.

The model itself goes by HTTP (:class:`ModelServer`, the same port number
as the room, TCP): the guest asks for ``/modelo?c=CODE`` and gets the
host's last copy of it as an ``.igz``; without the code, nothing.

Nothing here touches Qt or the model: :class:`Room` is polled by a timer.
Only standard modules a frozen IngeTrazo already carries are imported.
"""
from __future__ import annotations

import json
import math
import os
import socket
import threading
import struct
import time

import numpy as np

MAGIC = b"ITZG"
HEAD = struct.Struct("<4sc6sI")
STATE = struct.Struct("<I4f")            # seq, x, y, z, heading
BONES = 22
POSE_BYTES = BONES * 12 * 4              # rotations (9) + positions (3)
PORT = 47650
MAX_GUESTS = 8
GONE_AFTER = 6.0                         # seconds without a packet
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I


def new_code() -> str:
    # os.urandom, not secrets: only standard modules a frozen IngeTrazo
    # surely carries (32 letters, so each byte picks one evenly).
    return "".join(CODE_LETTERS[b % 32] for b in os.urandom(6))


def new_id() -> int:
    return int.from_bytes(os.urandom(4), "little") or 1


def lan_address() -> str:
    """This computer's address on the local network (no packet is sent:
    a UDP socket only picks the way out)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def parse_invitation(text: str):
    """``"192.168.1.5:47650/K7P2QX"`` → ``("192.168.1.5", 47650, "K7P2QX")``,
    or None. Spaces and a missing port are forgiven."""
    text = "".join(str(text).split())
    if "/" not in text:
        return None
    where, code = text.rsplit("/", 1)
    code = code.upper()
    if len(code) != 6 or any(c not in CODE_LETTERS for c in code):
        return None
    host, _, port = where.partition(":")
    if not host:
        return None
    try:
        port = int(port) if port else PORT
    except ValueError:
        return None
    if not 0 < port < 65536:
        return None
    return host, port, code


class Peer:
    """Someone else in the room, as their last packets told."""

    def __init__(self, pid: int) -> None:
        self.id = pid
        self.name = "?"
        self.color = (0.2, 0.6, 1.0)
        self.seen = time.monotonic()
        self.state = None        # (seq, position (3,), heading, rots, pos)
        self.addr = None         # the host keeps where each guest is
        self.mark = None         # the point they point at, (x, y, z)
        self.model = None        # a host's {"v", "name", "port"}


def pack_state(seq, position, heading, rots, pos) -> bytes:
    body = STATE.pack(seq & 0xFFFFFFFF, float(position[0]),
                      float(position[1]), float(position[2]), float(heading))
    pose = np.concatenate([np.asarray(rots, np.float32).reshape(BONES, 9),
                           np.asarray(pos, np.float32).reshape(BONES, 3)],
                          axis=1)
    return body + pose.astype("<f4").tobytes()


def unpack_state(body: bytes):
    if len(body) != STATE.size + POSE_BYTES:
        return None
    seq, x, y, z, heading = STATE.unpack_from(body)
    pose = np.frombuffer(body, "<f4", offset=STATE.size).reshape(BONES, 12)
    if not np.all(np.isfinite(pose)) or not all(
            np.isfinite(v) for v in (x, y, z, heading)):
        return None
    rots = pose[:, :9].reshape(BONES, 3, 3).astype(np.float64)
    pos = pose[:, 9:].astype(np.float64)
    return seq, np.array([x, y, z]), heading, rots, pos


class Room:
    """A room, hosted here (``host=True``) or joined at ``address``."""

    def __init__(self, *, host: bool, code: str | None = None,
                 address: tuple | None = None, port: int = PORT,
                 bind: str = "0.0.0.0") -> None:
        self.host = host
        self.code = (code or new_code()).upper()
        self.me = new_id()
        self.peers: dict[int, Peer] = {}
        self.server = address            # the host, for a guest
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if host:
            try:
                self.sock.bind((bind, port))
            except OSError:              # taken: any free one
                self.sock.bind((bind, 0))
        else:
            self.sock.bind((bind, 0))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]
        self.last_from_host = 0.0
        self.closed = False

    # ---- what the panel shows ---------------------------------------------
    def invitation(self, address: str | None = None) -> str:
        return f"{address or lan_address()}:{self.port}/{self.code}"

    @property
    def connected(self) -> bool:
        """A guest hears the host (a host is always «in»)."""
        return self.host or (time.monotonic() - self.last_from_host < GONE_AFTER)

    # ---- sending ----------------------------------------------------------
    def _packet(self, kind: bytes, body: bytes, sender: int | None = None):
        return HEAD.pack(MAGIC, kind, self.code.encode("ascii"),
                         sender if sender is not None else self.me) + body

    def _send(self, data: bytes, skip=None) -> None:
        if self.closed:
            return
        if self.host:
            targets = [p.addr for p in self.peers.values()
                       if p.addr is not None and p.addr != skip]
        else:
            targets = [self.server]
        for t in targets:
            try:
                self.sock.sendto(data, t)
            except OSError:              # a guest gone off the network
                pass

    def hello(self, name: str, color, mark=None, model=None) -> None:
        info = {"name": str(name)[:40],
                "color": [round(float(c), 3) for c in color],
                "mark": ([round(float(c), 4) for c in mark]
                         if mark is not None else None)}
        if model is not None and self.host:
            info["model"] = model
        body = json.dumps(info)
        self._send(self._packet(b"H", body.encode("utf-8")))

    def state(self, seq, position, heading, rots, pos) -> None:
        self._send(self._packet(b"S", pack_state(seq, position, heading,
                                                 rots, pos)))

    def still(self) -> None:
        """Not walking: an empty state, so the others take him away."""
        self._send(self._packet(b"S", b""))

    def close(self) -> None:
        if self.closed:
            return
        try:
            self._send(self._packet(b"B", b""))
        finally:
            self.closed = True
            self.sock.close()

    # ---- receiving --------------------------------------------------------
    def poll(self) -> bool:
        """Read what came; True when something about the others changed."""
        changed = False
        now = time.monotonic()
        while not self.closed:
            try:
                data, addr = self.sock.recvfrom(4096)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:              # Windows: a guest port closed
                continue
            changed |= self._take(data, addr, now)
        for pid in [p.id for p in self.peers.values()
                    if now - p.seen > GONE_AFTER]:
            del self.peers[pid]
            changed = True
        return changed

    def _take(self, data: bytes, addr, now: float) -> bool:
        if len(data) < HEAD.size:
            return False
        magic, kind, code, pid = HEAD.unpack_from(data)
        if magic != MAGIC or code != self.code.encode("ascii") or pid == self.me:
            return False
        if not self.host and addr[0] != self.server[0]:
            return False                 # a guest hears only its host
        body = data[HEAD.size:]
        if not self.host:
            self.last_from_host = now
        peer = self.peers.get(pid)
        if kind == b"B":
            if peer is not None:
                del self.peers[pid]
                if self.host:
                    self._send(data, skip=addr)
                return True
            return False
        if peer is None:
            if self.host and len(self.peers) >= MAX_GUESTS:
                return False
            peer = self.peers[pid] = Peer(pid)
        peer.seen = now
        if self.host:
            if peer.addr is None:
                peer.addr = addr
            elif peer.addr != addr:      # the same id from elsewhere
                return False
            self._send(data, skip=addr)  # pass it on to the others
        if kind == b"H":
            try:
                info = json.loads(body.decode("utf-8"))
                peer.name = str(info.get("name", "?"))[:40] or "?"
                color = [min(1.0, max(0.0, float(c)))
                         for c in info.get("color", [])][:3]
                if len(color) == 3:
                    peer.color = tuple(color)
                mark = info.get("mark")
                peer.mark = None
                if isinstance(mark, list) and len(mark) == 3:
                    mark = tuple(float(c) for c in mark)
                    if all(math.isfinite(c) and abs(c) < 1e6 for c in mark):
                        peer.mark = mark
                model = info.get("model")
                if (isinstance(model, dict) and not self.host
                        and addr == self.server):
                    peer.model = {"v": int(model.get("v", 0)),
                                  "name": _file_name(model.get("name")),
                                  "port": int(model.get("port", 0))}
            except (ValueError, TypeError, AttributeError):
                return False
            return True
        if kind == b"S":
            if not body:
                peer.state = None
                return True
            state = unpack_state(body)
            if state is None:
                return False
            if peer.state is not None and _older(state[0], peer.state[0]):
                return False             # arrived late, out of order
            peer.state = state
            return True
        return False


def _older(seq: int, last: int) -> bool:
    return 0 < ((last - seq) & 0xFFFFFFFF) < 0x80000000


def _file_name(name) -> str:
    """A model's name, safe as a file name on every system."""
    keep = "".join(c for c in str(name or "")[:60]
                   if c.isalnum() or c in " -_.()")
    return keep.strip(" .") or "modelo"


class ModelServer:
    """Hands the host's model to the guests who have the room's code.
    ``path_fn()`` gives the file of the last copy (or None, not ready)."""

    def __init__(self, code: str, path_fn, *, bind: str = "0.0.0.0",
                 port: int = 0) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlparse
        want = code.encode("ascii")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):        # quiet
                pass

            def do_GET(self):  # noqa: N802
                url = urlparse(self.path)
                got = (parse_qs(url.query).get("c") or [""])[0]
                path = path_fn() if url.path == "/modelo" else None
                if (url.path != "/modelo"
                        or got.upper().encode("ascii", "replace") != want):
                    self.send_error(403)
                    return
                if path is None:
                    self.send_error(503)
                    return
                try:
                    with open(path, "rb") as f:
                        data = f.read()
                except OSError:
                    self.send_error(503)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        try:
            self.http = ThreadingHTTPServer((bind, port), Handler)
        except OSError:                  # that number taken over TCP
            self.http = ThreadingHTTPServer((bind, 0), Handler)
        self.http.daemon_threads = True
        self.port = self.http.server_address[1]
        self._thread = threading.Thread(target=self.http.serve_forever,
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def fetch_model(host: str, port: int, code: str, dest, *,
                timeout: float = 120.0):
    """Download the host's model to ``dest`` (a path). Raises OSError."""
    from urllib.request import urlopen
    url = f"http://{host}:{int(port)}/modelo?c={code}"
    with urlopen(url, timeout=timeout) as r:   # noqa: S310 — our own LAN
        data = r.read()
    if not data.startswith(b"PK") and not data.lstrip().startswith(b"{"):
        raise OSError("not an IngeTrazo model")
    tmp = f"{dest}.part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dest)
    return dest
