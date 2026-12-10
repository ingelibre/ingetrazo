# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#955: a copy push (Ctrl) to a wall left a 1 cm strip.

The reporter's box already had an inner face in the wall's plane. A Ctrl
push of its front face to the wall's endpoint lands the copy exactly on
that face, so the model comes out as it was — and the guard took "nothing
changed" for a broken push: refused it, then retried shorter and committed
the furthest distance that did change something, 1.04 cm short of the wall.
Now the copy lands on the plane and cancels the inner face there, as the
reference does (checked on the minipc, 27-11): no retry, no strip.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QVector3D as V

from core.history import History
from core.scene import Scene
from formats.igz import load_into
from tests.test_fuzz_engine import _push

_FILE = Path(__file__).parent / "data" / "push_copy_to_wall_955.igz"


def _setup():
    scene = Scene()
    load_into(scene, _FILE)
    mesh = scene.mesh
    front = next(f for f in mesh.faces
                 if abs(f.normal().x() - 0.822) < 1e-3
                 and any(abs(v.x() - 5.224) < 1e-3 for v in f.vertices))
    n = front.normal().normalized()
    corner = next(v.position for v in mesh.vertices
                  if abs(v.position.x() - 4.676) < 1e-3
                  and abs(v.position.y() - 1.173) < 1e-3
                  and abs(v.position.z() - 0.371) < 1e-3)
    dist = V.dotProduct(corner - front.vertices[0], n)
    return scene, History(scene), front, n, dist


def _planes(mesh, n):
    return sorted({round(V.dotProduct(f.vertices[0], n), 4) for f in mesh.faces
                   if abs(abs(V.dotProduct(f.normal().normalized(), n)) - 1) < 1e-6})


def test_a_copy_pushed_to_the_wall_leaves_no_strip():
    scene, hist, front, n, dist = _setup()
    before = _planes(scene.mesh, n)
    faces = len(scene.mesh.faces)
    _push(scene, hist, front, dist, keep_base=True)
    # No face stopped short of the wall: the planes are the ones there were.
    assert _planes(scene.mesh, n) == before
    # The copy cancelled the inner face it landed on, as the reference does:
    # the box joins the wall. The kept front stays.
    assert len(scene.mesh.faces) == faces - 1
    hist.undo()
    assert len(scene.mesh.faces) == faces


def test_a_shorter_copy_push_still_stacks_a_slab():
    scene, hist, front, n, dist = _setup()
    wall = V.dotProduct(front.vertices[0], n) + dist * 0.5
    _push(scene, hist, front, dist * 0.5, keep_base=True)
    assert round(wall, 4) in _planes(scene.mesh, n)


def test_a_plain_push_to_the_wall_takes_the_box_in():
    scene, hist, front, n, dist = _setup()
    front_plane = round(V.dotProduct(front.vertices[0], n), 4)
    _push(scene, hist, front, dist)
    # The box is gone into the wall: no face left at its front.
    assert front_plane not in _planes(scene.mesh, n)
