# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A box pulled up inside a bigger box, through X-ray.

An architect models on an imported plan with boxes and booleans: a room
drawn on the plan INSIDE a bigger box (a group, to subtract later) could
not be pulled up without hiding the bigger box first (07-12). X-ray did
not help: the cursor landed on the bigger box's face, which Push/Pull
refuses from outside, and the push never started. And once started, its
height came off the bigger box's front wall, not off the cursor.

With faces seen through (X-ray, wireframe), Push/Pull now looks past a
closed group's face for a face it can push, and its height does not
level with the translucent face under the cursor. Without X-ray nothing
changes: what the eye cannot see is not grabbed."""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from core.orient import is_closed, signed_volume
from tests import test_pushpull_gestures as G
from tests.test_a_shape_on_the_face_under_the_cursor import V

_app = QApplication.instance() or QApplication([])


def _box_with_a_room(xray: bool):
    """A 4 m group box over a 1 m square drawn on the ground inside it."""
    from core.group import Group
    from core.mesh import Mesh
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    win.resize(1200, 800)
    _app.processEvents()
    vp = win.viewport
    mesh = Mesh()
    p = [V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0),
         V(0, 0, 4), V(4, 0, 4), V(4, 4, 4), V(0, 4, 4)]
    for loop in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        mesh.add_face([p[i] for i in loop])
    vp.scene.groups.append(Group(mesh, "caja"))
    room = vp.scene.mesh.add_face([V(1, 1, 0), V(2, 1, 0),
                                   V(2, 2, 0), V(1, 2, 0)])
    vp.camera.set_view("iso")
    if xray:
        win._toggle_xray()
    vp.scene.version += 1
    _app.processEvents()
    win._activate_tool("pushpull")
    _app.processEvents()
    return win, vp, room


def _hover_and_press(vp, world):
    cx, cy = vp._world_to_pixel(world)
    vp._last_mouse_pos = QPointF(cx, cy)
    vp._process_hover(QPointF(cx, cy), Qt.NoModifier)
    vp.mousePressEvent(G._press(cx, cy))
    _app.processEvents()
    return vp.active_tool


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_without_xray_the_bigger_box_still_hides_the_room():
    win, vp, room = _box_with_a_room(xray=False)
    try:
        tool = _hover_and_press(vp, V(1.5, 1.5, 0))
        assert not tool.dragging
        assert tool.base_face is None
    finally:
        _close(win)


def test_through_xray_the_room_is_pulled_up_where_the_cursor_is():
    win, vp, room = _box_with_a_room(xray=True)
    try:
        outer = [tuple(round(c, 9) for c in (v.position.x(), v.position.y(),
                                              v.position.z()))
                 for v in vp.scene.groups[0].mesh.vertices]
        tool = _hover_and_press(vp, V(1.5, 1.5, 0))
        assert tool.dragging and tool.base_face is room
        for z in (0.5, 1.0, 1.5, 2.0):
            x, y = vp._world_to_pixel(V(1.5, 1.5, z))
            time.sleep(G._HOVER_GATE_S)
            vp.mouseMoveEvent(G._move(x, y))
            _app.processEvents()
            # Level with the cursor, not with the bigger box's front wall.
            assert tool.extrusion == pytest.approx(z, abs=0.02), z
        vp.mouseReleaseEvent(G._release(x, y))
        _app.processEvents()
        m = vp.scene.mesh
        assert len(m.faces) == 6 and is_closed(m)
        assert abs(signed_volume(m)) == pytest.approx(2.0, abs=0.03)
        # The bigger box is not touched.
        assert [tuple(round(c, 9) for c in (v.position.x(), v.position.y(),
                                             v.position.z()))
                for v in vp.scene.groups[0].mesh.vertices] == outer
    finally:
        _close(win)
