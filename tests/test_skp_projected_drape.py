# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Only a picture cast from above is read as a terrain drape (#1329).

``_mark_projected_faces`` re-maps a group of faces sharing one texture
matrix in plan (x, y) when that removes the seams. Plan UVs depend on the
point alone, so they remove the seams of ANY shared matrix: a TV whose photo
was projected onto its front was taken for a terrain, and its bezel came out
as vertical stripes. A group mostly on steep faces now stays face-local."""
from types import SimpleNamespace

import pytest

from formats import skp_openskp as skp

IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
ATTRS = {1: {"texture": {"path": "x.png", "sw": 1.0, "sh": 1.0}}}


@pytest.fixture(autouse=True)
def _rings_are_the_loops(monkeypatch):
    # Each fake face carries its ring (inches) as its outer loop.
    monkeypatch.setattr(skp, "_ring_raw", lambda _defn, loop: list(loop))


def _normal(ring):
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = ring[:3]
    ux, uy, uz = bx - ax, by - ay, bz - az
    vx, vy, vz = cx - ax, cy - ay, cz - az
    n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
    k = sum(c * c for c in n) ** 0.5
    return tuple(c / k for c in n)


def _face(ring):
    return SimpleNamespace(material_id=1, uv_transform=list(IDENTITY),
                           loops=[ring], normal=_normal(ring))


def _terrain():
    """A bumpy grid of triangles, all facing up, one shared matrix."""
    def z(i, j):
        return ((i * 7 + j * 3) % 5) * 4.0
    faces = []
    for i in range(4):
        for j in range(4):
            a = (i * 40.0, j * 40.0, z(i, j))
            b = ((i + 1) * 40.0, j * 40.0, z(i + 1, j))
            c = ((i + 1) * 40.0, (j + 1) * 40.0, z(i + 1, j + 1))
            d = (i * 40.0, (j + 1) * 40.0, z(i, j + 1))
            faces += [_face([a, b, c]), _face([a, c, d])]
    return SimpleNamespace(faces={n: f for n, f in enumerate(faces)})


def _tv():
    """A TV-like box: a big front (normal +X) and thin top, bottom, sides
    and strips, all sharing the matrix of a photo projected onto the front."""
    x0, x1, w, h = 0.0, 1.2, 48.0, 31.0
    rings = [
        [(x1, 0, 0), (x1, w, 0), (x1, w, h), (x1, 0, h)],          # front
        [(x0, 0, h), (x1, 0, h), (x1, w, h), (x0, w, h)],          # top
        [(x0, w, 0), (x1, w, 0), (x1, 0, 0), (x0, 0, 0)],          # bottom
        [(x0, 0, 0), (x1, 0, 0), (x1, 0, h), (x0, 0, h)],          # side
        [(x1, w, 0), (x0, w, 0), (x0, w, h), (x1, w, h)],          # side
        [(x1, 2, 1), (x1, 46, 1), (x1, 46, 2), (x1, 2, 2)],        # strip
        [(x0, 2, -2), (x1, 2, -2), (x1, 46, -2), (x0, 46, -2)],    # stand
        [(x1, 0, -2), (x1, 4, -2), (x1, 4, 0), (x1, 0, 0)],        # foot
    ]
    return SimpleNamespace(faces={n: _face(r) for n, r in enumerate(rings)})


def _marked(defn):
    return [bool(getattr(f, "_projected", False)) for f in defn.faces.values()]


def test_a_bumpy_terrain_is_still_a_drape():
    terrain = _terrain()
    assert skp._steep_share(terrain, list(terrain.faces.values())) == 0.0
    skp._mark_projected_faces(terrain, ATTRS)
    assert all(_marked(terrain))


def test_a_photo_projected_onto_a_tv_front_is_not_a_drape():
    tv = _tv()
    assert skp._steep_share(tv, list(tv.faces.values())) > 0.5
    skp._mark_projected_faces(tv, ATTRS)
    assert not any(_marked(tv))


def test_without_the_steep_check_the_tv_was_taken_for_a_drape(monkeypatch):
    """The case is real: with the check off, the old plan test does mark
    the TV, which is what turned its bezel into stripes."""
    monkeypatch.setattr(skp, "_DRAPE_STEEP_MAX", 1.0)
    tv = _tv()
    skp._mark_projected_faces(tv, ATTRS)
    assert all(_marked(tv))
