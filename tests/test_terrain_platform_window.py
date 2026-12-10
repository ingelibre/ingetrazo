# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A live platform in the window: inside its terrain, Select draws the
platform's handles over the view, a press on one takes it (no rubber
band), and the release ends in one undo step that makes the terrain
again."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

from core import terrain_platform as tp
from core.terrain_mesh import grid_terrain, terrain_group
from tools import terrain_platform as hd
from tools.base import ToolContext

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.viewport.scene.groups.clear()
    w.viewport.scene.version += 1
    w.resize(1100, 800)
    w.show()
    _app.processEvents()
    yield w
    while w.viewport.scene.edit_group is not None:
        w.viewport.scene.end_group_edit()
    w._saved_version = w.viewport.scene.version
    w.close()


def _pump(vp, t=0.6):
    end = time.time() + t
    while time.time() < end:
        vp.update()
        _app.processEvents()
        time.sleep(0.02)


def _ctx(vp, x, y):
    return ToolContext(viewport=vp, world=QVector3D(), screen=QPointF(x, y),
                       modifiers=Qt.NoModifier,
                       snap=SimpleNamespace(kind="none"))


def test_select_drags_the_height_handle_of_the_open_terrains_platform(win):
    vp = win.viewport
    sc = vp.scene
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(20, 20, 0), 1.0))
    sc.groups.append(t)
    sc.version += 1
    vp.history.execute(tp.AddPlatformCommand(
        t, [(8, 8), (12, 8), (12, 12), (8, 12)], 1.0, 50.0))
    sc.select([t])
    win._on_zoom_selection()
    win._activate_tool("select")
    vp.begin_group_edit(t)
    p = t.children[0]
    sc.select([p])
    _pump(vp)                                     # draws the handles
    tool = vp.active_tool
    assert hd.selected_platform(vp) == (p, t)
    st = hd.State(*tp.describe(p))
    x, y = next(pos for k, _i, pos, _l in hd.handles(vp, t, st)
                if k == hd.HEIGHT)
    y += hd.HEIGHT_ARROW_PX * 0.5             # the arrow's middle
    assert hd.pick(vp, t, st, x, y) == (hd.HEIGHT, 0)
    assert tool.on_press_grab(_ctx(vp, x, y))
    tool.on_hover(_ctx(vp, x, y - 40))
    # Drawn mid-drag (no events pumped: the real cursor would hover too).
    vp.repaint()
    steps = len(vp.history.undo_stack)
    tool.on_release(vp)
    assert len(vp.history.undo_stack) == steps + 1
    h = tp.describe(p)[1]
    assert h > 1.0
    ring = [v.position.z() for v in t.mesh.vertices
            if abs(v.position.x() - 8) < 1e-6 and abs(v.position.y() - 8)
            < 1e-6]
    assert ring and ring[0] == pytest.approx(h)
    assert sc.selection and next(iter(sc.selection)) is p
    vp.history.undo()
    assert tp.describe(p)[1] == pytest.approx(1.0)


def test_a_press_away_from_the_handles_still_selects(win):
    vp = win.viewport
    sc = vp.scene
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(20, 20, 0), 1.0))
    sc.groups.append(t)
    sc.version += 1
    vp.history.execute(tp.AddPlatformCommand(
        t, [(8, 8), (12, 8), (12, 12), (8, 12)], 1.0, 50.0))
    win._activate_tool("select")
    vp.begin_group_edit(t)
    sc.select([t.children[0]])
    assert not vp.active_tool.on_press_grab(_ctx(vp, 2, 2))
