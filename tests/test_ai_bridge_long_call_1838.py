# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 IngeTrazo contributors.
"""#1838 (@YannFR81): a ``run_python`` that keeps IngeTrazo busy for a while
must not make its document look gone.

On Windows a call that built a group of a few hundred faces in a document
of ~110 groups held the window long enough that the MCP client's discovery
(``list_documents`` with a 0.5 s reply limit) gave up on it: the call came
back «Document … is no longer available», ``list_documents`` said ``[]``,
and the user restarted the bridge by hand (a new port) believing it dead.
The bridge was alive, only busy. Here the busy window is a ``time.sleep``
on the Qt main thread: the timing of the other machine, not its geometry.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import threading
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

from core.group import Group
from core.mesh import Mesh
from core.scene import Scene
from formats import igz

#: The issue's own recipe: 300 random triangles, some very thin, in a group.
TRIANGLES = '''
import random, time
random.seed(5)
m = Mesh()
for i in range(300):
    x, y = random.uniform(0, 6), random.uniform(0, 1)
    pts = [(x, y), (x + random.uniform(.02, .12), y + random.uniform(-.01, .01)), (x + .05, y + random.uniform(.02, .1))]
    f = m.add_face([QVector3D(px, py, 0.002) for px, py in pts])
    f.attrs["color"] = (0.8, 0.7, 0.6, 1.0)
g = Group(m, name="test"); groups.append(g)
time.sleep(%s)
print("ok")
'''


@pytest.fixture
def document(tmp_path, monkeypatch):
    from views.main_window import MainWindow

    monkeypatch.setenv("INGETRAZO_AI_REGISTRY", str(tmp_path / "bridges"))
    monkeypatch.delenv("INGETRAZO_AI_PORT", raising=False)
    monkeypatch.delenv("INGETRAZO_AI_HOST", raising=False)
    monkeypatch.delenv("INGETRAZO_AI_TIMEOUT", raising=False)
    mesh = Mesh()
    mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(0, 1, 0)])
    path = tmp_path / "model.igz"
    igz.save_scene(Scene(groups=[Group(mesh, "Base")]), path)
    window = MainWindow()
    try:
        assert window.open_path(path)
        assert window._ai_bridge_section.start()
        yield window, _client("_mcp_client_1838")
    finally:
        window._saved_version = window.viewport.scene.version
        window._ai_bridge.stop()
        window.close()
        QApplication.processEvents()


def _client(name):
    """A fresh copy of the real MCP process module (its timeouts are read at
    import, from the environment of the moment)."""
    script = Path(__file__).resolve().parents[1] / "scripts/ingetrazo_mcp.py"
    spec = importlib.util.spec_from_file_location(name, script)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def _start(client, name, **arguments):
    """The real TCP client on a thread of its own, as a second MCP client
    (or the same agent's next call) would be."""
    result = {}

    def worker():
        try:
            result["reply"] = client.handle({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            })["result"]
        except Exception as exc:  # noqa: BLE001 — re-raised by _finish
            result["exception"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread, result


def _finish(thread, result, limit=30.0):
    deadline = time.monotonic() + limit
    while thread.is_alive() and time.monotonic() < deadline:
        QApplication.processEvents()
        thread.join(0.005)
    assert not thread.is_alive(), "MCP request did not finish"
    if "exception" in result:
        raise result["exception"]
    return result["reply"]


def _text(reply):
    assert not reply.get("isError"), reply
    return reply["content"][0]["text"]


def _documents(client):
    return json.loads(_text(_finish(*_start(client, "list_documents"))))[
        "documents"]


def test_a_document_stays_available_while_a_long_run_python_runs(document):
    """The issue's path: one agent's run_python holds the window; the next
    call (the agent's own, or a second MCP client's) comes meanwhile. It
    waits for the window instead of hearing that the document is gone."""
    window, client = document
    other = _client("_mcp_client_1838_other")
    doc_id, = [d["document_id"] for d in _documents(client)]
    groups = len(window.viewport.scene.groups)
    undo = len(window.viewport.history.undo_stack)

    queued = threading.Event()
    bridge = window._ai_bridge

    def on_dispatch(job):
        if job["req"].get("tool") == "run_python":
            queued.set()

    asked = {}

    def ask_meanwhile():
        # Once the main thread is inside the long run_python (busy), the
        # other client asks: its window cannot answer for ~2 s.
        if not queued.wait(10):
            return
        deadline = time.monotonic() + 10
        while not bridge._busy and time.monotonic() < deadline:
            time.sleep(0.005)
        asked["query"] = _start(other, "query_model", document_id=doc_id)
        asked["list"] = _start(other, "list_documents")

    bridge._dispatch.connect(on_dispatch, Qt.DirectConnection)
    try:
        watcher = threading.Thread(target=ask_meanwhile, daemon=True)
        watcher.start()
        long_call = _start(client, "run_python", document_id=doc_id,
                           code=TRIANGLES % "2.0")
        reply = _finish(*long_call)
        watcher.join(5)
    finally:
        bridge._dispatch.disconnect(on_dispatch)
    assert "ok" in _text(reply)
    meanwhile, listing = asked["query"], asked["list"]
    model = json.loads(_text(_finish(*meanwhile)))
    assert model["groups"] == groups + 1
    listed = json.loads(_text(_finish(*listing)))["documents"]
    assert [d["document_id"] for d in listed] == [doc_id]
    # The bridge is the same one, on the same port, and the step is kept.
    assert window._ai_bridge.running
    assert len(window.viewport.history.undo_stack) == undo + 1
    assert [d["document_id"] for d in _documents(client)] == [doc_id]


def test_the_next_call_waits_for_a_window_still_busy_after_the_reply(document):
    """What #1838 saw: the reply of the big run_python got out, then the
    window stayed busy (drawing the new group on that machine) and the
    agent's very next call found «no longer available»."""
    window, client = document
    doc_id, = [d["document_id"] for d in _documents(client)]
    code = (TRIANGLES % "0") + (
        "from PySide6.QtCore import QTimer\n"
        "QTimer.singleShot(0, lambda: time.sleep(2.0))\n")
    assert "ok" in _text(_finish(*_start(client, "run_python",
                                         document_id=doc_id, code=code)))
    # Straight away, before the queued 2 s of work has run.
    started = _start(client, "query_model", document_id=doc_id)
    model = json.loads(_text(_finish(*started)))
    assert model["groups"] == 2
    assert window._ai_bridge.running


def test_a_call_longer_than_the_bridge_timeout_says_its_work_is_kept(
        document, monkeypatch):
    """Past INGETRAZO_AI_TIMEOUT the agent hears it, but the code goes on to
    the end and its step stays: the message says so, so the agent neither
    resends it nor undoes something else; the document stays available."""
    window, _client_unused = document
    monkeypatch.setenv("INGETRAZO_AI_TIMEOUT", "0.5")
    client = _client("_mcp_client_1838_short")
    doc_id, = [d["document_id"] for d in _documents(client)]
    undo = len(window.viewport.history.undo_stack)
    reply = _finish(*_start(client, "run_python", document_id=doc_id,
                            code=TRIANGLES % "1.5"))
    assert reply["isError"]
    text = reply["content"][0]["text"]
    assert "still running" in text and "not undone" in text, text
    assert len(window.viewport.scene.groups) == 2
    assert len(window.viewport.history.undo_stack) == undo + 1
    assert window._ai_bridge.running
    assert [d["document_id"] for d in _documents(client)] == [doc_id]


def test_an_unexpected_failure_in_one_call_does_not_end_the_bridge(
        document, tmp_path, monkeypatch):
    """A failure the bridge did not foresee (here a reply that is no JSON)
    ended its server thread for good, silently: the window still showed the
    bridge on, every call found the document gone, and only Stop and Start
    (a new port) brought it back."""
    window, client = document
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    bridge = window._ai_bridge
    doc_id, = [d["document_id"] for d in _documents(client)]
    port = bridge.port
    original = type(bridge)._tool_query_model
    bridge._tool_query_model = lambda: {"bad": object()}
    try:
        reply = _finish(*_start(client, "query_model", document_id=doc_id))
    finally:
        bridge._tool_query_model = original.__get__(bridge)
    assert reply["isError"]
    model = json.loads(_text(_finish(*_start(client, "query_model",
                                             document_id=doc_id))))
    assert model["groups"] == 1
    assert bridge.running and bridge.port == port
    # And the user has something to send: the failure is in the log.
    from core.paths import user_log_dir
    log = (user_log_dir() / "ingetrazo-errors.log").read_text("utf-8")
    assert "AI bridge" in log and "query_model" in log
