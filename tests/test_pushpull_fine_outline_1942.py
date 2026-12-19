# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Push/Pull on an outline of many short segments (a contour from a DWG):
neighbouring sides under 2.5° apart merged into flat facets, 1500 segments
ending in 110 sides (#1942). Sides that are on one plane still merge."""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D

from core.history import History
from core.scene import Scene
from tools.pushpull import PushPullTool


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


def _pushed(points, d):
    scene = Scene()
    face = scene.mesh.add_face([QVector3D(x, y, 0.0) for x, y in points])
    vp = _Vp(scene)
    t = PushPullTool()
    t.base_face, t.dragging, t._group = face, True, None
    target = t._target_scene(scene)
    t._anchor, t._normal = face.centroid(), face.normal()
    t._attached, t._prism_cap = t._classify_base(target)
    t._cap_positions = t._cap_loop_positions(face)
    t._keep_base = False
    t._compute_inward_limit(target)
    t.extrusion = d
    t._clamp_extrusion()
    t._commit(vp)
    return scene, vp


def _sides(scene):
    return [f for f in scene.mesh.faces if abs(f.normal().z()) < 0.5]


@pytest.mark.parametrize("n, radius", [(120, 20.0), (400, 20.0), (200, 0.05)])
@pytest.mark.parametrize("sign", [1, -1])
def test_every_segment_of_a_fine_outline_keeps_its_side(n, radius, sign):
    ring = [(radius * math.cos(2 * math.pi * i / n),
             0.7 * radius * math.sin(2 * math.pi * i / n)) for i in range(n)]
    scene, vp = _pushed(ring, sign * radius / 4)
    assert len(_sides(scene)) >= 0.98 * n
    vp.history.undo()
    assert len(scene.mesh.faces) == 1


def test_sides_on_one_plane_still_merge():
    """A straight side drawn in three pieces rises as one face."""
    scene, _vp = _pushed([(0, 0), (1.1, 0), (2.3, 0), (4, 0), (4, 3), (0, 3)], 2)
    assert len(_sides(scene)) == 4
