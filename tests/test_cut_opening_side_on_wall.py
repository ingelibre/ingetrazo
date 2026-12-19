# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A frame drawn on a wall, pulled out and made a component keeps the
world's axes: its blue axis runs up the wall, so its base plane cut into
nothing and «Cut Opening» opened no hole. Marked now, it cuts from the side
that rests on the wall. And copied onto a wall facing another way, it glues
by that side: it stands on the wall instead of lying across it, as a shelf
(Marco's manual test, 13-12)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core import openings  # noqa: E402
from core.group import Group, copy_group  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.scene import Scene  # noqa: E402
from tests.test_cut_opening_1272 import _closed, _wall_group  # noqa: E402
from tests.test_paste_glues_cut_opening import (_holes, _side_wall,  # noqa: E402
                                                _VP)
from tools.place_group import PlaceGroupTool  # noqa: E402


def _box(mesh, lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = [V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0)]
    q = [V(c.x(), c.y(), z1) for c in p]
    mesh.add_face(list(reversed(p)))
    mesh.add_face(q)
    for i in range(4):
        j = (i + 1) % 4
        mesh.add_face([p[i], p[j], q[j], q[i]])


def _frame_on_the_wall(x=1.0, z=0.7, w=1.0, h=1.2, out=0.05):
    """The component Make Component gives for a 1 x 1.2 m frame drawn on
    the wall's face at y = 0 and pulled 5 cm out: world axes, its origin at
    its lowest corner."""
    g = Group(name="ventana")
    _box(g.mesh, (0, 0, 0), (w, out, h))
    t = QMatrix4x4()
    t.translate(x, -out, z)
    g.xform = t
    g.component = True
    return g


def _model():
    scene = Scene()
    history = History(scene)
    wall = _wall_group()                       # 3 m along x, faces y = 0, 0.2
    history.execute(InsertGroupCommand(wall))
    g = _frame_on_the_wall()
    history.execute(InsertGroupCommand(g))
    assert history.last_error is None
    return scene, history, wall, g


def _mark(scene, history, g):
    scene.selection.clear()
    scene.selection.add(g)
    targets = openings.cutting_targets(scene, scene.selection)
    history.execute(openings.SetCutOpeningCommand(targets, True))
    assert history.last_error is None


def test_marking_it_cuts_from_the_side_on_the_wall():
    scene, history, wall, g = _model()
    _mark(scene, history, g)
    assert openings.wants_opening(g)
    assert openings.side_of(g) == "front"          # its -y side, on the wall
    rec = openings.made(g)
    assert rec and rec["a"] and rec["host"] == wall.uid
    assert _holes(wall.mesh) == 2 and _closed(wall.mesh)
    history.undo()
    assert not openings.wants_opening(g)
    assert openings.side_of(g) is None
    assert _holes(wall.mesh) == 0


def test_a_base_plane_on_the_wall_is_kept():
    """A window whose blue axis already comes out of the wall cuts by its
    base plane, as before."""
    scene = Scene()
    history = History(scene)
    wall = _wall_group()
    history.execute(InsertGroupCommand(wall))
    g = Group(name="ventana")
    _box(g.mesh, (0, 0, 0), (1.0, 1.2, 0.05))
    g.xform = QMatrix4x4(1, 0, 0, 1.0,
                         0, 0, -1, 0.0,
                         0, 1, 0, 0.7,
                         0, 0, 0, 1)               # blue out of the face y = 0
    g.component = True
    history.execute(InsertGroupCommand(g))
    _mark(scene, history, g)
    assert openings.side_of(g) is None
    assert openings.made(g)["host"] == wall.uid


def test_nothing_under_it_keeps_the_base_plane():
    scene = Scene()
    history = History(scene)
    g = _frame_on_the_wall()
    history.execute(InsertGroupCommand(g))
    _mark(scene, history, g)
    assert openings.wants_opening(g)
    assert openings.side_of(g) is None
    assert not (openings.made(g) or {}).get("a")


def test_pasted_on_a_side_wall_it_stands_and_opens_it():
    scene, history, wall, g = _model()
    _mark(scene, history, g)
    _side_wall(scene.mesh)                         # loose, its face at x = 4
    before = _holes(scene.mesh)
    vp = _VP(scene, history)
    tool = PlaceGroupTool(copy_group(g))
    tool._face_normal = V(-1, 0, 0)
    tool.place_at(vp, V(4.0, 2.5, 0.7))
    assert history.last_error is None
    pasted = next(x for x in scene.groups if x is not g and x is not wall)
    m = pasted.xform
    up = m.mapVector(V(0, 0, 1)).normalized()
    assert abs(up.z() - 1) < 1e-6                  # still upright
    out = m.mapVector(V(0, -1, 0)).normalized()    # its wall side's normal
    assert abs(out.x() + 1) < 1e-6                 # out of the side wall
    xs = sorted(round(m.map(v.position).x(), 4) for v in pasted.mesh.vertices)
    assert abs(xs[0] - 3.95) < 1e-4 and abs(xs[-1] - 4.0) < 1e-4  # 5 cm proud
    assert _holes(scene.mesh) == before + 2        # through the side wall
    assert _closed(scene.mesh)
    assert _holes(wall.mesh) == 2                  # the first one stays
    history.undo()
    assert _holes(scene.mesh) == before
