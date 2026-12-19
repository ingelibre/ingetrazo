# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Registering a bridge sweeps the records of windows that are gone.

The bridge deletes its discovery record when the app closes normally; a
crash or a kill left it behind for good — ten dead records had piled up in
eleven days (29-11), and every MCP client had to try each of them. A record
is dead when nothing listens on its port, or when its process no longer
exists (judged only between equal PID namespaces: a Flatpak PID means
nothing on the host). Live windows, other machines' records and anything
that is not a well-formed record are left alone."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

import pytest

from core import ai_discovery


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "registry"
    path.mkdir()
    monkeypatch.setenv("INGETRAZO_AI_REGISTRY", str(path))
    return path


@pytest.fixture
def listening():
    """A port something listens on, as a live window's bridge does."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    yield srv.getsockname()[1]
    srv.close()


def _closed_port() -> int:
    """A loopback port nobody listens on (bound, then released)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _gone_pid() -> int:
    """The PID of a process that has ended."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _write(registry, instance_id, **fields):
    record = {"protocol": ai_discovery.PROTOCOL, "instance_id": instance_id,
              "pid": os.getpid(), "host": "127.0.0.1",
              "pid_ns": ai_discovery._pid_namespace(),
              "node": ai_discovery._node()}
    record.update(fields)
    path = registry / f"{instance_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_a_record_whose_port_is_closed_is_swept(registry, listening):
    dead = _write(registry, "crashed", port=_closed_port())
    live = _write(registry, "alive", port=listening)
    mine = ai_discovery.register("new-window", listening)
    assert not dead.exists()
    assert live.exists() and mine.exists()
    ids = {r["instance_id"] for r in ai_discovery.read_endpoints()}
    assert ids == {"alive", "new-window"}


@pytest.mark.skipif(os.name != "posix", reason="PIDs are not probed on Windows")
def test_a_record_whose_process_is_gone_is_swept(registry, listening):
    # Its port answers — reused by some other program — but its process
    # has ended: the window is gone all the same.
    dead = _write(registry, "killed", port=listening, pid=_gone_pid())
    ai_discovery.register("new-window", listening)
    assert not dead.exists()


def test_a_pid_from_another_namespace_is_not_judged(registry, listening):
    # A Flatpak window's PID, seen from the host, or a record from before
    # the namespace was written: only the port decides.
    other_ns = _write(registry, "flatpak", port=listening, pid=_gone_pid(),
                      pid_ns="pid:[1]")
    legacy = registry / "old.json"
    legacy.write_text(json.dumps({
        "protocol": ai_discovery.PROTOCOL, "instance_id": "old",
        "pid": _gone_pid(), "host": "127.0.0.1", "port": listening}))
    ai_discovery.register("new-window", listening)
    assert other_ns.exists() and legacy.exists()


def test_a_legacy_record_with_a_closed_port_is_swept(registry, listening):
    legacy = registry / "old.json"
    legacy.write_text(json.dumps({
        "protocol": ai_discovery.PROTOCOL, "instance_id": "old",
        "pid": os.getpid(), "host": "127.0.0.1", "port": _closed_port()}))
    ai_discovery.register("new-window", listening)
    assert not legacy.exists()


def test_other_machines_and_foreign_files_are_left_alone(registry, listening):
    remote = _write(registry, "remote", port=_closed_port(),
                    node=ai_discovery._node() + "-elsewhere")
    newer = _write(registry, "newer", port=_closed_port(),
                   protocol=ai_discovery.PROTOCOL + 1)
    broken = registry / "broken.json"
    broken.write_text("{not json")
    renamed = registry / "renamed.json"
    renamed.write_text(json.dumps({
        "protocol": ai_discovery.PROTOCOL, "instance_id": "other-name",
        "pid": os.getpid(), "host": "127.0.0.1", "port": _closed_port()}))
    ai_discovery.register("new-window", listening)
    assert remote.exists() and newer.exists()
    assert broken.exists() and renamed.exists()


def test_the_window_registering_is_never_swept(registry):
    # Its own earlier record (a restart of the bridge) is replaced, not
    # probed: register writes it afresh.
    port = _closed_port()
    _write(registry, "me", port=port)
    path = ai_discovery.register("me", port)
    assert path.exists()
    assert json.loads(path.read_text())["port"] == port


def test_new_records_carry_their_namespace_and_machine(registry, listening):
    path = ai_discovery.register("new-window", listening)
    record = json.loads(path.read_text())
    assert record["pid_ns"] == ai_discovery._pid_namespace()
    assert record["node"] == ai_discovery._node()
    assert record["pid"] == os.getpid() and record["port"] == listening


def test_windows_never_probes_a_pid(monkeypatch):
    # os.kill(pid, 0) TERMINATES the process on Windows.
    monkeypatch.setattr(ai_discovery.os, "name", "nt")
    called = []
    monkeypatch.setattr(ai_discovery.os, "kill",
                        lambda *a: called.append(a))
    assert ai_discovery._pid_gone(12345) is False
    assert called == []


def test_a_sweep_that_cannot_read_the_folder_does_not_raise(tmp_path):
    assert ai_discovery.prune_dead(tmp_path / "missing") == []


def test_the_probe_of_windows_tells_a_free_port_from_a_taken_one():
    """There a refused connection outlasts the probe: the port is tried
    instead (the 0.6.6 round on Windows)."""
    import socket
    from core import ai_discovery
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert not ai_discovery._port_free(port)
    assert ai_discovery._port_free(port)
