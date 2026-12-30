# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 IngeTrazo contributors.
"""Stdlib-only discovery shared by application windows and the MCP process.

Records identify endpoints, not documents: document metadata and identities
are always obtained from the live window before routing a request.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import tempfile

PROTOCOL = 2


def registry_directory() -> Path:
    """A private per-user directory, overridable for sandboxes and tunnels."""
    override = os.environ.get("INGETRAZO_AI_REGISTRY")
    if override:
        return Path(override).expanduser()
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "IngeTrazo" / "ai-bridges"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "IngeTrazo" / "ai-bridges"
    # Flatpak rewrites XDG_STATE_HOME per app. Discovery must instead be
    # shared with native windows and a host-side MCP process (home is
    # exposed by our Flatpak manifest). Use the explicit registry override
    # when a container needs a different shared mount.
    return Path.home() / ".local" / "state" / "ingetrazo" / "ai-bridges"


#: How long a probe waits for a recorded port before taking the window as
#: alive: only a REFUSED connection proves nobody listens there.
_PROBE_TIMEOUT = 0.3


def _pid_namespace():
    """This process's PID namespace on Linux (``"pid:[4026531836]"``), else
    None. A Flatpak window lives in its own namespace: its PID means nothing
    on the host, so a PID is only checked between equal namespaces."""
    try:
        return os.readlink("/proc/self/ns/pid")
    except (OSError, AttributeError):
        return None


def _node() -> str:
    """The machine a record was written on: a registry shared through the
    override (a tunnel, a synced folder) holds other machines' windows, whose
    ports and PIDs cannot be checked from here."""
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _pid_gone(pid) -> bool:
    """True only when ``pid`` certainly does not exist. Never on Windows:
    there ``os.kill(pid, 0)`` would END the process instead of probing it."""
    if os.name != "posix" or type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False             # exists, owned by someone else
    return False


def _port_refused(port) -> bool:
    """True only when loopback REFUSES ``port``: no window listens there. A
    busy window still accepts (the kernel does), and a timeout is no proof."""
    if type(port) is not int or not 0 < port < 65536:
        return False
    if sys.platform == "win32":
        return _port_free(port)
    try:
        with socket.create_connection(("127.0.0.1", port),
                                      timeout=_PROBE_TIMEOUT):
            return False
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


def _port_free(port) -> bool:
    """:func:`_port_refused` for Windows, where a refused connection takes
    two seconds to say so (it knocks again) and the probe above gave up
    first, taking every dead window for a live one. A port only we can take
    has no listener; any doubt counts as a live window."""
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if exclusive is not None:
                s.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            s.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


def _is_dead(record: dict) -> bool:
    """Whether a record names a window that is surely gone: its process no
    longer exists, or nothing listens on its port. Records from another
    machine are never judged."""
    node = record.get("node")
    if node is not None and node != _node():
        return False
    # A record from before 0.6.5 says nothing of its namespace: its PID may
    # be a Flatpak one, meaningless here, so only its port is checked.
    if ("pid_ns" in record and record["pid_ns"] == _pid_namespace()
            and _pid_gone(record.get("pid"))):
        return True
    return _port_refused(record.get("port"))


def prune_dead(directory: Path | None = None, *, keep: str = "") -> list[Path]:
    """Delete the records of windows that are gone. The bridge removes its
    record when the app closes; a crash or a kill left it behind for good —
    ten of them had piled up in eleven days (29-11). Only well-formed records
    of this protocol are judged; anything else, and the record of ``keep``,
    is left alone. Returns the paths deleted; never raises."""
    removed = []
    try:
        directory = Path(directory) if directory else registry_directory()
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return removed
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(record, dict)
                    or record.get("protocol") != PROTOCOL
                    or record.get("instance_id") == keep
                    or path.name != f"{record.get('instance_id')}.json"
                    or record.get("host") != "127.0.0.1"):
                continue
            if _is_dead(record):
                path.unlink(missing_ok=True)
                removed.append(path)
        except (OSError, ValueError):
            continue
    return removed


def register(instance_id: str, port: int) -> Path:
    """Publish one complete endpoint atomically; never replace another window.
    The records of windows that crashed or were killed are swept first."""
    directory = registry_directory().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    prune_dead(directory, keep=instance_id)
    record = {"protocol": PROTOCOL, "instance_id": instance_id,
              "pid": os.getpid(), "host": "127.0.0.1", "port": port,
              "pid_ns": _pid_namespace(), "node": _node()}
    path = directory / f"{instance_id}.json"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=directory, prefix=".", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(record, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def read_endpoints() -> list[dict]:
    """Ignore incomplete/foreign records; liveness is checked by the client."""
    records = []
    for path in sorted(registry_directory().glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("protocol") != PROTOCOL
                    or not isinstance(record.get("instance_id"), str)
                    or path.name != record["instance_id"] + ".json"
                    or record.get("host") != "127.0.0.1"
                    or type(record.get("port")) is not int
                    or not 0 < record["port"] < 65536):
                continue
        except (OSError, ValueError):
            continue
        records.append(record)
    return records
