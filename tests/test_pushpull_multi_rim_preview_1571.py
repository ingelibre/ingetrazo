# SPDX-License-Identifier: GPL-3.0-or-later
"""Push/Pull on several faces, inward, reaching the solid's rim (#1571).

The overlay only adds geometry: a corner or a half pushed in left its piece
of the old side wall standing for the whole drag. The drag shows the result
now; the result itself is unchanged."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core.edits import build_add_edge  # noqa: E402
from tests.test_pushpull_multi_recess_preview_1478 import (  # noqa: E402
    PushPullTool, Scene, ToolContext, _Vp, _box)


def _ctx(vp):
    return ToolContext(viewport=vp, world=V(), screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=None)


def _shape(mesh):
    def k(p):
        return (round(p.x(), 4), round(p.y(), 4), round(p.z(), 4))
    return (sorted((tuple(sorted(k(p) for p in f.vertices)),
                    tuple(sorted(k(p) for h in f.holes for p in h)))
                   for f in mesh.faces),
            sorted(tuple(sorted((k(e.a), k(e.b)))) for e in mesh.edges))


def _start(sc=None):
    """A box whose top has a cut corner and a cut end, both selected."""
    scene = Scene()
    _box(scene.mesh, 0.0, size=2.0, h=3.0)
    vp = _Vp(scene, V(1, -8, 12))
    for a, b in ((V(0, 0.5, 3), V(0.5, 0, 3)), (V(1.5, 0, 3), V(1.5, 2, 3))):
        vp.history.execute(build_add_edge(scene, a, b))
    tops = [f for f in scene.mesh.faces
            if all(abs(p.z() - 3) < 1e-6 for p in f.vertices)]
    assert len(tops) == 3
    pick = [f for f in tops if len(f.vertices) == 3
            or min(p.x() for p in f.vertices) > 1.4]
    assert len(pick) == 2
    scene.select(pick)
    pp = PushPullTool()
    pp.on_activate(vp)
    pp.hovered_face, pp._hover_group = pick[0], None
    pp.on_click(_ctx(vp))
    assert pp._extra_faces == [pick[1]]
    return pp, vp, scene


def _drag(pp, vp, d):
    pp._infer_reference_distance = lambda ctx: d
    pp.on_hover(_ctx(vp))
    assert pp.extrusion == pytest.approx(d)


def _outer_wall_top(mesh):
    """Height the box's x = 2 wall reaches."""
    return max(p.z() for f in mesh.faces for p in f.vertices
               if all(abs(q.x() - 2.0) < 1e-6 for q in f.vertices))


def test_the_drag_takes_the_old_side_walls_away():
    pp, vp, scene = _start()
    clean = _shape(scene.mesh)
    for d in (-0.4, -1.0, -0.7):
        _drag(pp, vp, d)
        assert not list(pp.preview_faces())        # no overlay: the result
        assert _outer_wall_top(scene.mesh) == pytest.approx(3.0 + d)
    pp.on_cancel(vp)
    assert _shape(scene.mesh) == clean


def test_the_result_is_what_it_was_and_the_undo_exact():
    pp, vp, scene = _start()
    clean = _shape(scene.mesh)
    for d in (-0.3, 0.6, -1.2, -1.0):              # out and in again
        _drag(pp, vp, d)
    pp._commit(vp)
    dragged = _shape(scene.mesh)
    vp.history.undo()
    assert _shape(scene.mesh) == clean
    vp.history.redo()
    assert _shape(scene.mesh) == dragged

    pp, vp, scene = _start()                       # committed without a drag
    pp.extrusion = -1.0
    pp._commit(vp)
    assert _shape(scene.mesh) == dragged


def test_outward_the_model_is_clean_under_the_overlay():
    pp, vp, scene = _start()
    clean = _shape(scene.mesh)
    _drag(pp, vp, -0.5)
    _drag(pp, vp, 0.5)
    assert list(pp.preview_faces())
    assert _shape(scene.mesh) == clean


def test_a_slow_stage_falls_back_to_the_overlay(monkeypatch):
    monkeypatch.setattr(PushPullTool, "_SLOW_STAGE_S", 0.0)
    pp, vp, scene = _start()
    clean = _shape(scene.mesh)
    _drag(pp, vp, -0.5)
    _drag(pp, vp, -0.6)
    assert list(pp.preview_faces())
    assert _shape(scene.mesh) == clean
