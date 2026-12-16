# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A face whose outline repeats a corner (two points closer than the weld
tolerance, as a dense traced outline brings): Push/Pull started and went
back to the flat face (#1946)."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core.history import History
from core.mesh import Mesh
from core.orient import is_closed
from core.scene import Scene
from tools.pushpull import PushPullTool

RING = [(0, 0), (1, 0), (1, 1), (0.99998, 1.00002), (0, 1), (0.00001, 1)]


class _Vp:
    def __init__(self, scene):
        self.scene, self.history, self.msgs = scene, History(scene), []

    def update(self):
        pass

    def set_hover(self, *_):
        pass

    def set_suppressed_faces(self, *_):
        pass

    def flash_status(self, text, *a, **k):
        self.msgs.append(text)


def _one_by_one(mesh):
    return mesh.add_face([QVector3D(x, y, 0.0) for x, y in RING])


def _bulk(mesh):
    pos = np.array([(x, y, 0.0) for x, y in RING])
    return mesh.add_faces_bulk(pos, [len(RING)], [1])[0]


@pytest.mark.parametrize("make", [_one_by_one, _bulk])
@pytest.mark.parametrize("distance", [0.5, -0.5])
def test_a_repeated_corner_is_left_out_and_the_face_pushes(make, distance):
    scene = Scene()
    face = make(scene.mesh)
    assert len(face.loop) == 4
    assert all(e.v0 is not e.v1 for e in scene.mesh.edges)
    assert face.area() == pytest.approx(1.0, abs=1e-3)
    vp = _Vp(scene)
    t = PushPullTool()
    t.base_face, t.dragging, t._group = face, True, None
    target = t._target_scene(scene)
    t._anchor, t._normal = face.centroid(), face.normal()
    t._attached, t._prism_cap = t._classify_base(target)
    t._cap_positions = t._cap_loop_positions(face)
    t._keep_base = False
    t._compute_inward_limit(target)
    t.extrusion = distance
    t._clamp_extrusion()
    t._commit(vp)
    assert len(scene.mesh.faces) == 6 and is_closed(scene.mesh)
    vp.history.undo()
    assert len(scene.mesh.faces) == 1


def test_an_outline_too_small_to_keep_three_corners_is_left_as_it_came():
    mesh = Mesh()
    face = mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                          QVector3D(1, 0.00001, 0)])
    assert len(face.loop) == 3
