# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The BIM dock costs nothing per edit while nobody sees it.

Every scene change rebuilt the takeoff's rows, the dock closed or behind
another tab, and a Push/Pull preview is one change per mouse move: on a
house of 125 tagged groups a move took ~100 ms instead of ~28. Like the
Browser, the dock now waits until it is shown, and on screen a burst of
edits pays one refresh."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

from core.group import Group  # noqa: E402
from core.mesh import Mesh  # noqa: E402


def _wall(x):
    m = Mesh()
    p = [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0),
         V(0, 0, 1), V(1, 0, 1), V(1, 1, 1), V(0, 1, 1)]
    for q in ([0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5],
              [2, 3, 7, 6], [3, 0, 4, 7]):
        m.add_face([p[i] for i in q])
    g = Group(m, f"wall {x}")
    g.xform = QMatrix4x4()
    g.xform.translate(x * 2.0, 0, 0)
    g.ifc = {"class": "IfcWall", "name": f"wall {x}", "id": x + 1}
    return g


@pytest.fixture
def win(monkeypatch):
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    w.viewport.scene.groups += [_wall(i) for i in range(3)]
    w.viewport.scene.version += 1
    dock = w.bim_tray
    dock.show()
    dock.raise_()
    _app.processEvents()
    dock.bim.refresh()
    assert len(dock.bim._objects) == 3
    calls = []
    real = dock.bim._build_tree
    monkeypatch.setattr(dock.bim, "_build_tree",
                        lambda: calls.append(1) or real())
    w.rebuilds = calls
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def _edit(win, times=1):
    scene = win.viewport.scene
    for _ in range(times):
        scene.groups[-1].xform.scale(1.1)
        scene.version += 1
        win.bim_tray.on_scene_changed()


def _volume(win):
    return sum(o["volume"] for o in win.bim_tray.bim._objects)


def test_behind_another_tab_it_waits_until_its_tab_is_picked(win):
    dock = win.bim_tray
    win.tabifyDockWidget(dock, win.tray)
    win.tray.show()
    win.tray.raise_()
    _app.processEvents()
    assert dock.visibleRegion().isEmpty()
    before = _volume(win)
    _edit(win, 5)
    QTest.qWait(400)
    assert win.rebuilds == []
    dock.raise_()
    _app.processEvents()
    assert win.rebuilds == [1]              # once, for the five edits
    assert _volume(win) > before


def test_closed_it_waits_until_it_is_opened(win):
    dock = win.bim_tray
    dock.hide()
    _app.processEvents()
    _edit(win, 5)
    QTest.qWait(400)
    assert win.rebuilds == []
    dock.show()
    dock.raise_()
    _app.processEvents()
    assert win.rebuilds == [1]


def test_on_screen_a_burst_of_edits_pays_one_refresh(win):
    assert win.bim_tray._on_screen()
    before = _volume(win)
    _edit(win, 5)
    assert win.rebuilds == []
    QTest.qWait(900)
    assert win.rebuilds == [1]
    assert _volume(win) > before


def test_hidden_it_lets_a_closed_document_go(win):
    win.bim_tray.hide()
    _app.processEvents()
    panel = win.bim_tray.bim
    scene = win.viewport.scene
    scene.groups[:] = [_wall(9)]            # Open: the same scene, new groups
    scene.version += 1
    win.bim_tray.on_scene_changed()
    assert panel._objects == [] and panel._takeoff_memo == {}
    win.bim_tray.show()
    win.bim_tray.raise_()
    _app.processEvents()
    assert [o["name"] for o in panel._objects] == ["wall 9"]


def test_a_delete_while_hidden_keeps_what_was_measured(win):
    win.bim_tray.hide()
    _app.processEvents()
    panel = win.bim_tray.bim
    kept = panel._objects[0]
    win.viewport.scene.groups.pop()
    win.viewport.scene.version += 1
    win.bim_tray.on_scene_changed()
    win.bim_tray.show()
    win.bim_tray.raise_()
    _app.processEvents()
    assert len(panel._objects) == 2
    assert panel._objects[0] is kept        # not measured again
