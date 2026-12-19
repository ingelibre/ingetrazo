"""Pulling up a pit's floor that lies on the solid's bottom plane.

A pit pushed down to the bottom of a solid can be left as a flat floor lying
over a hole of the same shape in the bottom face: outside on both sides of
the floor. Pulling that floor up (to fill the pit again) was refused at any
distance, "would break the solid", because the hole in the bottom face was
left open. Now the hole is filled and the pit is shallower, or gone."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core.edits import build_add_edges
from core.history import AddFaceCommand, History
from core.orient import is_closed, signed_volume
from core.scene import Scene
from tools.base import ToolContext
from tools.pushpull import PushPullTool


class _Vp:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.msgs = []

    def update(self):
        pass

    def set_hover(self, *_):
        pass

    def set_suppressed_faces(self, *_):
        pass

    def flash_status(self, text, *a, **k):
        self.msgs.append(text)


def V(x, y, z=0.0):
    return QVector3D(x, y, z)


def _push(vp, face, d):
    pp = PushPullTool()
    pp.hovered_face = face
    pp._hover_group = None
    pp.on_click(ToolContext(viewport=vp, world=face.centroid(),
                            screen=QPointF(0, 0), modifiers=Qt.NoModifier,
                            snap=None))
    pp.extrusion = d
    pp._commit(vp)


def _ring(vp, pts, z):
    pts = [V(p.x(), p.y(), z) for p in pts]
    return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]


def _floor_over_a_hole():
    """A 10 x 10 x 3 box with a 2 x 2 hole through it, closed at the bottom
    by a floor facing up, as the 0.6.5 file left it."""
    scene = Scene()
    vp = _Vp(scene)
    out = [V(0, 0), V(10, 0), V(10, 10), V(0, 10)]
    vp.history.execute(build_add_edges(scene, _ring(vp, out, 0.0),
                                       detect_faces=False,
                                       extra=[AddFaceCommand(list(out))]))
    _push(vp, scene.mesh.faces[0], 3.0)
    sq = [V(4, 4), V(6, 4), V(6, 6), V(4, 6)]
    for z in (0.0, 3.0):
        vp.history.execute(build_add_edges(scene, _ring(vp, sq, z),
                                           detect_faces=True))
    m = scene.mesh
    top = next(f for f in m.faces
               if f.normal().z() > 0.99 and f.area() == pytest.approx(4.0))
    _push(vp, top, -3.0)                      # through: a hole, no floor
    bottom = next(f for f in m.faces if f.normal().z() < -0.99)
    assert len(bottom.hole_loops) == 1 and is_closed(m)
    m.add_face([V(p.x(), p.y(), 0.0) for p in sq])    # the floor, facing up
    floor = next(f for f in m.faces
                 if f.normal().z() > 0.99 and f.centroid().z() < 0.01)
    return scene, vp, floor


@pytest.mark.parametrize("height", [1.0, 3.0])
def test_the_floor_over_a_hole_pulls_up(height):
    scene, vp, floor = _floor_over_a_hole()
    m = scene.mesh
    before = signed_volume(m)
    faces_before = len(m.faces)
    _push(vp, floor, height)
    assert not vp.msgs                                   # not refused
    assert is_closed(m)
    assert signed_volume(m) == pytest.approx(before + 4.0 * height, abs=1e-3)
    bottom = [f for f in m.faces if f.normal().z() < -0.99]
    assert len(bottom) == 1 and not bottom[0].hole_loops   # filled
    pit = [f for f in m.faces if abs(f.normal().z()) < 0.01
           and 3.9 < f.centroid().x() < 6.1 and 3.9 < f.centroid().y() < 6.1]
    assert all(min(v.position.z() for v in f.loop) >= height - 1e-4
               for f in pit)                             # nothing below
    if height == 3.0:
        assert not pit                                   # the pit is gone
    vp.history.undo()
    assert len(m.faces) == faces_before
    assert signed_volume(m) == pytest.approx(before, abs=1e-4)
