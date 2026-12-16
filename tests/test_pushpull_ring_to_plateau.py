"""A ground ring pulled up to the height of the plateau it surrounds.

The ring is a sheet whose outer rim is free and whose hole's rim carries the
plateau's walls (a plateau with no floor, raised from the same ground). Pulled
up exactly to the plateau, it used to raise a second wall on the first, tear
its cap into three holes and leave the old wall inside. Now the walls between
the two go, the cap meets the plateau's rim, and the top is flat and clean."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core.history import History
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


H = 2.0


def _ring_and_plateau():
    scene = Scene()
    m = scene.mesh
    out = [V(0, 0), V(10, 0), V(10, 10), V(0, 10)]
    inner = [V(4, 4), V(6, 4), V(6, 6), V(4, 6)]
    m.add_face(list(out), hole_loops=[list(reversed(inner))])      # the ground ring
    up = [V(p.x(), p.y(), H) for p in inner]
    for i in range(4):                                          # plateau walls
        j = (i + 1) % 4
        m.add_face([inner[i], inner[j], up[j], up[i]])
    m.add_face(list(up))                                        # plateau top
    ring = next(f for f in m.faces if f.hole_loops)
    return scene, _Vp(scene), ring


def _push(vp, face, d):
    pp = PushPullTool()
    pp.hovered_face = face
    pp._hover_group = None
    pp.on_click(ToolContext(viewport=vp, world=face.centroid(),
                            screen=QPointF(0, 0), modifiers=Qt.NoModifier,
                            snap=None))
    pp.extrusion = d
    pp._commit(vp)


def _faces(m):
    return sorted((round(f.centroid().z(), 3), round(abs(f.normal().z())),
                   round(f.area(), 3), len(f.hole_loops)) for f in m.faces)


def test_the_ring_meets_the_plateau_clean():
    scene, vp, ring = _ring_and_plateau()
    m = scene.mesh
    if ring.normal().z() < 0:
        pytest.skip("the ring was wound downward")
    before = _faces(m)
    _push(vp, ring, H)
    assert not vp.msgs
    flat = [f for f in m.faces if abs(f.normal().z()) > 0.99]
    floor = [f for f in flat if f.centroid().z() == pytest.approx(0.0)]
    assert len(floor) == 1                       # the ring stays as the base
    assert floor[0].normal().z() < 0
    assert len(floor[0].hole_loops) == 1
    tops = [f for f in flat if f is not floor[0]]
    assert all(f.centroid().z() == pytest.approx(H) for f in tops)  # flat
    assert all(f.normal().z() > 0 for f in tops)
    cap = next(f for f in tops if f.hole_loops)
    assert len(cap.hole_loops) == 1 and cap.area() == pytest.approx(100.0)
    plateau = next(f for f in tops if not f.hole_loops)
    assert plateau.area() == pytest.approx(4.0)
    rim = {(round(v.position.x(), 4), round(v.position.y(), 4))
           for v in cap.hole_loops[0]}
    assert rim == {(4, 4), (6, 4), (6, 6), (4, 6)}
    walls = [f for f in m.faces if abs(f.normal().z()) < 0.01]
    assert len(walls) == 4                       # only the outer ones
    assert all(abs(f.centroid().x() - 5) > 4.9
               or abs(f.centroid().y() - 5) > 4.9 for f in walls)
    assert all(len(e.faces) <= 2 for e in m.edges)
    vp.history.undo()
    assert _faces(m) == before


def test_a_ring_pulled_short_of_the_plateau_is_left_as_before():
    """Only a ring landing exactly on the plateau's rim takes the walls."""
    scene, vp, ring = _ring_and_plateau()
    m = scene.mesh
    _push(vp, ring, H / 2)
    walls = [f for f in m.faces if abs(f.normal().z()) < 0.01
             and 3.9 < f.centroid().x() < 6.1 and 3.9 < f.centroid().y() < 6.1]
    assert walls                                  # the plateau keeps its walls
