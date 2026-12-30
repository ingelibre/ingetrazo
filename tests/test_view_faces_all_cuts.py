# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The faces of the vector exports (core.vista_caras.view_faces) are cut
as the viewport cuts them: by a group's own section plane (#1776) and by
the active section box, not only by the model's plane. They are what the
SVG exports draw under the line drawing — which these cuts already cut —
and what Export Image ▸ Defined shadows casts its shadows from: a 6 m
tower cut down to 1.5 m by its group's plane showed its cut on screen and
threw the shadow of the whole tower in the exported picture (n065-vis,
08-12). Every model here is generated."""
from __future__ import annotations

import math

import numpy as np
import pytest
from PySide6.QtGui import QVector3D as V

from core.camera import OrbitCamera
from core.group import Group
from core.mesh import Mesh
from core.scene import Scene
from core.section import SectionBox, SectionPlane
from core.vista_caras import GROUND_LAYER, view_faces

_QUADS = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
          (2, 3, 7, 6), (3, 0, 4, 7))


def _box(mesh, x0, y0, z0, x1, y1, z1):
    c = [V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0),
         V(x0, y0, z1), V(x1, y0, z1), V(x1, y1, z1), V(x0, y1, z1)]
    for q in _QUADS:
        mesh.add_face([c[i] for i in q])


def _scene():
    """A 6 m tower (a group) and a 1 m block (another), on a loose floor."""
    scene = Scene()
    scene.mesh.add_face([V(-20, -20, 0), V(20, -20, 0), V(20, 20, 0),
                         V(-20, 20, 0)])
    tower = Group(Mesh(), name="Torre")
    _box(tower.mesh, -0.75, -0.75, 0, 0.75, 0.75, 6.0)
    block = Group(Mesh(), name="Bloque")
    _box(block.mesh, 5, 5, 0, 6, 6, 1.0)
    scene.groups.extend([tower, block])
    scene.shadows.enabled = True
    scene.shadows.month, scene.shadows.day, scene.shadows.hour = 6, 21, 9
    scene.version += 1
    return scene, tower, block


def _camera():
    cam = OrbitCamera()
    cam.perspective = False
    cam.target = V(0, 0, 1)
    cam.distance, cam.yaw, cam.pitch = 40.0, math.radians(-35), math.radians(40)
    return cam


def _top(faces) -> float:
    """The highest point of the faces drawn (their world rings)."""
    return max(float(r[:, 2].max()) for f in faces
               for r in (f.extra.get("world") or []) if len(r))


def _ground_shadow_area(faces) -> float:
    """The area of the shadows on the floor (and on the bare ground), in
    the drawing's plane."""
    area = 0.0
    for f in faces:
        world = f.extra.get("world") or []
        on_floor = f.layer == GROUND_LAYER or (
            world and max(float(np.abs(r[:, 2]).max()) for r in world) < 1e-9)
        if not on_floor:
            continue
        for ring in (f.shadow or []):
            p = np.asarray(ring, dtype=np.float64)[:, :2]
            x, y = p[:, 0], p[:, 1]
            area += 0.5 * abs(float(np.dot(x, np.roll(y, -1))
                                    - np.dot(y, np.roll(x, -1))))
    return area


@pytest.fixture(params=[False, True], ids=["python", "rust"])
def engine(request, monkeypatch):
    from core import _native
    if request.param:
        if _native.native is None or not hasattr(_native.native, "faces_view"):
            pytest.skip("Rust engine not available")
    else:
        monkeypatch.setattr(_native, "native", None)
    return request.param


def test_a_groups_own_plane_cuts_its_faces_and_their_shadow(engine):
    scene, tower, _block = _scene()
    cam = _camera()
    whole = view_faces(scene, cam, shadows=True)
    assert _top(whole) == pytest.approx(6.0)
    # The same cut made by the model's plane: what the group's must give.
    sp = SectionPlane(V(0, 0, 1.5), V(0, 0, 1))
    scene.section_planes.append(sp)
    scene.set_active_section(sp)
    by_model = view_faces(scene, cam, shadows=True)
    scene.set_active_section(None)
    scene.section_planes.remove(sp)
    gp = SectionPlane(V(0, 0, 1.5), V(0, 0, 1))
    gp.owner = tower.uid
    gp.active = True
    scene.section_planes.append(gp)
    scene.bump_sections()
    by_group = view_faces(scene, cam, shadows=True)
    assert _top(by_group) == pytest.approx(1.5, abs=1e-6)
    # The tower's shadow is the short one of its 1.5 m stump.
    assert _ground_shadow_area(whole) > 2.5 * _ground_shadow_area(by_group)
    assert _ground_shadow_area(by_group) == pytest.approx(
        _ground_shadow_area(by_model), rel=0.02)


def test_a_groups_plane_leaves_the_other_groups_whole(engine):
    scene, tower, block = _scene()
    gp = SectionPlane(V(0, 0, 0.5), V(0, 0, 1))
    gp.owner = block.uid
    gp.active = True
    scene.section_planes.append(gp)
    scene.bump_sections()
    faces = view_faces(scene, _camera())
    assert _top(faces) == pytest.approx(6.0)        # the tower, uncut
    block_tops = [float(r[:, 2].max()) for f in faces
                  for r in f.extra.get("world") or []
                  if len(r) and float(r[:, 0].min()) >= 5.0 - 1e-6]
    assert block_tops and max(block_tops) == pytest.approx(0.5, abs=1e-6)


def test_the_section_box_cuts_the_faces(engine):
    scene, _tower, _block = _scene()
    box = SectionBox(V(-3, -3, -1), V(3, 3, 2.0), active=True)
    scene.section_boxes.append(box)
    scene.set_active_section_box(box)
    scene.bump_sections()
    faces = view_faces(scene, _camera())
    pts = np.concatenate([r for f in faces for r in f.extra.get("world") or []
                          if len(r)])
    assert pts[:, 2].max() == pytest.approx(2.0, abs=1e-6)
    assert np.abs(pts[:, :2]).max() <= 3.0 + 1e-6   # the floor and the block
    # Section Cuts off: nothing is cut.
    scene.show_section_cuts = False
    assert _top(view_faces(scene, _camera())) == pytest.approx(6.0)


def test_without_box_or_group_planes_nothing_changes(engine):
    """The common case takes the plain path: the model's plane alone."""
    import core.vista_caras as VC
    scene, _tower, _block = _scene()
    sp = SectionPlane(V(0, 0, 1.5), V(0, 0, 1))
    scene.section_planes.append(sp)
    scene.set_active_section(sp)
    calls = []
    real = VC._face_geometry

    def spy(items, camera, proj, plane):
        calls.append((len(items), plane))
        return real(items, camera, proj, plane)
    import unittest.mock
    with unittest.mock.patch.object(VC, "_face_geometry", spy):
        faces = view_faces(scene, _camera())
    assert calls == [(len(list(VC._faces_of(scene))), sp)]
    assert _top(faces) == pytest.approx(1.5, abs=1e-6)
