# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A terrain's outline in the window: with the terrain selected, Select
draws its corners, a press on one takes it, and the release reshapes the
terrain in one undo step."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

from core import terrain_outline as to
from core.terrain_mesh import grid_terrain, terrain_group
from tools import terrain_outline as ho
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
    w._saved_version = w.viewport.scene.version
    w.close()


def _ctx(vp, x, y):
    return ToolContext(viewport=vp, world=QVector3D(), screen=QPointF(x, y),
                       modifiers=Qt.NoModifier,
                       snap=SimpleNamespace(kind="none"))


def test_select_drags_a_corner_of_the_selected_terrain(win):
    vp = win.viewport
    sc = vp.scene
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(10, 10, 0), 1.0))
    sc.groups.append(t)
    sc.version += 1
    sc.select([t])
    win._on_zoom_selection()
    win._activate_tool("select")
    sc.select([t])
    vp.repaint()                                  # draws the handles
    tool = vp.active_tool
    poly = to.outline(t)
    k = poly.index((10.0, 10.0))
    x, y = next(p for kind, i, p in ho.handles(vp, t, poly)
                if kind == "corner" and i == k)
    assert tool.on_press_grab(_ctx(vp, x, y))
    far = vp._world_to_pixel(QVector3D(13, 10, 0))
    tool.on_hover(_ctx(vp, far[0], far[1]))
    vp.repaint()                                  # draws the drag
    steps = len(vp.history.undo_stack)
    tool.on_release(vp)
    assert len(vp.history.undo_stack) == steps + 1
    corners = [(round(a, 3), round(b, 3)) for a, b in to.outline(t)]
    assert (13.0, 10.0) in corners
    assert next(iter(sc.selection)) is t
    vp.history.undo()
    assert (10.0, 10.0) in [(round(a, 3), round(b, 3))
                            for a, b in to.outline(t)]
