# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A window that cuts an opening, copied and pasted (Ctrl+C, Ctrl+V), is
placed like one from the Components tab: onto the face under the cursor,
its blue axis out of that face. It only slid before, so on a wall facing
another way it stood edge-on and opened nothing (a user's report, 11-12).
Anything else in the clipboard pastes as it always did."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core import openings  # noqa: E402
from core.group import Group, copy_group  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.orient import orient_outward  # noqa: E402
from core.scene import Scene  # noqa: E402
from tests.test_cut_opening_1272 import _closed, _wall, _window  # noqa: E402
from tools.base import ToolContext  # noqa: E402
from tools.paste import PasteTool  # noqa: E402
from tools.place_group import PlaceGroupTool  # noqa: E402
from views.viewport.clipboard import ClipboardMixin  # noqa: E402


class _VP(ClipboardMixin):
    def __init__(self, scene, history):
        self.scene, self.history, self.clipboard = scene, history, None

    def update(self):
        pass

    def flash_status(self, *_a, **_k):
        pass

    def window(self):
        return None


def _side_wall(mesh, x=4.0, thick=0.2, y0=1.0, y1=5.0, height=2.5):
    """A wall along y, its faces at x and x + thick."""
    p = [V(x, y0, 0), V(x + thick, y0, 0), V(x + thick, y1, 0), V(x, y1, 0)]
    q = [V(c.x(), c.y(), height) for c in p]
    mesh.add_face(p)
    mesh.add_face(q)
    for i in range(4):
        j = (i + 1) % 4
        mesh.add_face([p[i], p[j], q[j], q[i]])
    orient_outward(mesh)


def _holes(mesh) -> int:
    return sum(len(f.hole_loops) for f in mesh.faces)


def _copied(scene, history, g):
    vp = _VP(scene, history)
    scene.selection.clear()
    scene.selection.add(g)
    assert vp.copy_selection()
    return vp


def _model():
    scene = Scene()
    history = History(scene)
    _wall(scene.mesh, length=3.0)
    g = _window(x=0.5)
    history.execute(InsertGroupCommand(g))
    assert _holes(scene.mesh) == 2
    return scene, history, g


def test_only_a_lone_cutting_component_is_glued():
    scene, history, g = _model()
    vp = _copied(scene, history, g)
    assert PasteTool.glued(vp.clipboard) is vp.clipboard["groups"][0]
    plain = Group(name="Box")
    plain.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    assert PasteTool.glued({"faces": [], "edges": [], "groups": [plain]}) is None
    two = dict(vp.clipboard, groups=vp.clipboard["groups"] * 2)
    assert PasteTool.glued(two) is None
    with_face = dict(vp.clipboard, faces=[([V(0, 0, 0)], [], {})])
    assert PasteTool.glued(with_face) is None
    assert PasteTool.glued(None) is None


def test_a_pasted_window_opens_a_wall_facing_another_way():
    scene, history, g = _model()
    _side_wall(scene.mesh)
    before = _holes(scene.mesh)
    vp = _copied(scene, history, g)
    tool = PlaceGroupTool(copy_group(PasteTool.glued(vp.clipboard)))
    tool._face_normal = V(-1, 0, 0)          # the side wall's face at x = 4
    tool.place_at(vp, V(4.0, 2.5, 0.9))
    pasted = next(x for x in scene.groups if x is not g)
    assert openings.wants_opening(pasted)
    blue = pasted.xform.mapVector(V(0, 0, 1)).normalized()
    assert abs(blue.x() + 1) < 1e-6         # out of the side wall
    assert _holes(scene.mesh) == before + 2  # through both of its faces
    assert _closed(scene.mesh)
    history.undo()
    assert _holes(scene.mesh) == before


def test_a_plain_paste_still_slides():
    scene, history, g = _model()
    box = Group(name="Box")
    box.mesh.add_face([V(0, -2, 0), V(1, -2, 0), V(1, -1, 0), V(0, -1, 0)])
    history.execute(InsertGroupCommand(box))
    vp = _copied(scene, history, box)
    assert PasteTool.glued(vp.clipboard) is None
    tool = PasteTool()
    tool.on_activate(vp)
    tool.on_click(ToolContext(viewport=vp, world=V(5, -2, 0),
                              screen=QPointF(0, 0), modifiers=Qt.NoModifier,
                              snap=None))
    assert len(scene.groups) == 3
