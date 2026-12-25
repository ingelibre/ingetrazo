# SPDX-License-Identifier: GPL-3.0-or-later
"""The Move tool's live preview leaves no drift behind (#1777).

The preview added up the steps of the drag in single precision and took their
sum away at the end, which is not where the vertices started. The commit finds
them by position, so some stayed behind and their faces were torn; Esc left the
geometry off its place with nothing to undo."""
from __future__ import annotations

import random

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D as V

from core.group import Group
from core.history import History
from core.scene import Scene
from tools.base import ToolContext
from tools.move import MoveTool


class _Vp:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)

    def update(self):
        pass

    def flash_status(self, *_args):
        pass


def _rect(mesh, x0, y0, x1, y1):
    mesh.add_face([V(x0, y0, 0), V(x1, y0, 0), V(x1, y1, 0), V(x0, y1, 0)])


def _model():
    """Three nested rectangles, tens of metres from the origin, selected."""
    scene = Scene()
    _rect(scene.mesh, 17.0, 34.5, 55.1, 68.5)
    _rect(scene.mesh, 20.3, 37.7, 50.2, 63.9)
    _rect(scene.mesh, 25.6, 42.1, 44.4, 58.3)
    scene.selection.update([*scene.mesh.faces, *scene.mesh.edges])
    return scene, _Vp(scene)


def _ctx(vp, world):
    return ToolContext(viewport=vp, world=V(world), screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=None)


def _positions(mesh):
    return [V(v.position) for v in mesh.vertices]


def _drag(tool, vp, grab, rng):
    """Grab at ``grab`` and wander about, as a hand does."""
    tool.on_click(_ctx(vp, grab))
    for _ in range(18):
        tool.on_hover(_ctx(vp, grab + V(rng.uniform(-20, 20),
                                        rng.uniform(-20, 20), 0)))


def test_every_move_takes_the_whole_selection():
    scene, vp = _model()
    tool = MoveTool()
    rng = random.Random(0)
    for n in range(30):
        before = _positions(scene.mesh)
        delta = V(rng.uniform(-5, 5), rng.uniform(-5, 5), 0)
        _drag(tool, vp, before[0], rng)
        tool.on_click(_ctx(vp, before[0] + delta))
        off = [(q - p - delta).length()
               for p, q in zip(before, _positions(scene.mesh))]
        assert max(off) < 1e-3, f"move {n + 1} left vertices behind"


@pytest.mark.parametrize("back_on_the_grab", [False, True])
def test_esc_puts_every_vertex_back_exactly(back_on_the_grab):
    scene, vp = _model()
    group = Group(name="G")
    _rect(group.mesh, 60.1, 40.3, 63.7, 44.9)
    scene.groups.append(group)
    scene.selection.add(group)
    loose, grouped = _positions(scene.mesh), _positions(group.mesh)
    tool = MoveTool()
    _drag(tool, vp, loose[0], random.Random(1))
    if back_on_the_grab:
        tool.on_hover(_ctx(vp, loose[0]))     # the offset is zero again
    tool.on_cancel(vp)
    assert _positions(scene.mesh) == loose
    assert _positions(group.mesh) == grouped
