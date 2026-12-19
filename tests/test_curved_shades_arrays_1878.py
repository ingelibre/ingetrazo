# SPDX-License-Identifier: GPL-3.0-or-later
"""#1878: the smooth shading of curved faces, worked out over arrays, gives
what the per-face walk through SmoothNormals gives — corner for corner —
on the surfaces where it is easy to get wrong: a sphere, a cylinder whose
caps keep their crease, a face wound the other way, a face with a hole, a
seam where three faces meet one soft edge, and a big smooth grid."""
import math

import numpy as np
import pytest
from PySide6.QtGui import QVector3D as V

from core.mesh import Mesh
from views import array_bake


class _VP:
    _LIGHT = V(0.35, 0.25, 1.0).normalized()


def _tris(mesh):
    faces = list(mesh.faces)
    tpa, tfa = [], []
    for i, f in enumerate(faces):
        for a, b, c in f.triangulate():
            tpa.append([a.toTuple(), b.toTuple(), c.toTuple()])
            tfa.append(i)
    return faces, np.asarray(tfa, np.int64), np.asarray(tpa, np.float32)


def _both(mesh, monkeypatch):
    faces, tfa, tpa = _tris(mesh)
    from views.viewport import _curved_faces
    curved = {id(f) for f in _curved_faces(mesh)}
    ix = [i for i, f in enumerate(faces) if id(f) in curved]
    # Straight to the array pass: a failure there must fail the test, not
    # fall back to the walk it is compared with.
    new = (array_bake._curved_shades_np(mesh, faces, ix, tfa, tpa,
                                        _VP._LIGHT) if ix else None)
    # And from the bake's plan (the arrays the bake already has).
    plan = array_bake.built_plan(mesh)[0]
    planned = (array_bake._curved_shades_np(mesh, faces, ix, tfa, tpa,
                                            _VP._LIGHT, plan) if ix else None)
    _same(planned, new)

    def refuse(*a, **k):
        raise RuntimeError("walk")
    with monkeypatch.context() as m:
        m.setattr(array_bake, "_curved_shades_np", refuse)
        old = array_bake._curved_shades(_VP(), mesh, faces, tfa, tpa)
    mesh.__dict__.pop("_curved_shades", None)
    return new, old


def _same(new, old):
    if old is None:
        assert new is None
        return
    rows, flat, shade, face = new
    orow, oflat, oshade, oface = old
    assert np.array_equal(rows, orow) and np.array_equal(face, oface)
    assert np.array_equal(flat, oflat)
    assert np.array_equal(shade, oshade)          # byte for byte, as the bake


def _soft_all(m):
    for e in m.edges:
        e.soft = True


def _sphere(rings=8, sides=12):
    m = Mesh()
    P = lambda i, k: V(math.sin(math.pi * i / rings) * math.cos(2 * math.pi * k / sides),
                       math.sin(math.pi * i / rings) * math.sin(2 * math.pi * k / sides),
                       math.cos(math.pi * i / rings))
    for i in range(rings):
        for k in range(sides):
            a, b = P(i, k), P(i, (k + 1) % sides)
            c, d = P(i + 1, (k + 1) % sides), P(i + 1, k)
            if i == 0:
                m.add_face([a, d, c])
            elif i == rings - 1:
                m.add_face([a, d, b])
            else:
                m.add_face([a, d, c, b])
    return m


def test_sphere(monkeypatch):
    m = _sphere()
    _soft_all(m)
    new, old = _both(m, monkeypatch)
    assert new is not None and (~new[1]).any()
    _same(new, old)


def test_cylinder_keeps_the_crease_at_its_caps(monkeypatch):
    m = Mesh()
    n = 16
    ring = lambda z: [V(math.cos(2 * math.pi * k / n), math.sin(2 * math.pi * k / n), z)
                      for k in range(n)]
    lo, hi = ring(0), ring(2)
    for k in range(n):
        m.add_face([lo[k], lo[(k + 1) % n], hi[(k + 1) % n], hi[k]])
    m.add_face(list(reversed(lo)))
    m.add_face(hi)
    for e in m.edges:
        if abs(e.v0.position.z() - e.v1.position.z()) > 1:   # the sides' seams
            e.soft = True
    _same(*_both(m, monkeypatch))


def test_a_face_wound_the_other_way(monkeypatch):
    m = _sphere(6, 10)
    f = m.faces[17]
    f.loop.reverse()
    _soft_all(m)
    _same(*_both(m, monkeypatch))


def test_a_face_with_a_hole_and_a_seam_of_three(monkeypatch):
    m = Mesh()
    m.add_face([V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0)],
               [[V(1, 1, 0), V(2, 1, 0), V(2, 2, 0), V(1, 2, 0)]])
    m.add_face([V(0, 0, 0), V(0, 4, 0), V(0, 4, 3), V(0, 0, 2)])
    m.add_face([V(0, 0, 0), V(0, 0, 2), V(-2, 1, 1)])
    m.add_face([V(4, 0, 0), V(4, 4, 0), V(5, 4, 1), V(5, 0, 1)])
    _soft_all(m)
    _same(*_both(m, monkeypatch))


def test_nothing_soft_is_nothing_curved(monkeypatch):
    m = _sphere(4, 6)
    new, old = _both(m, monkeypatch)
    assert new is None and old is None


def test_a_big_smooth_grid_matches_and_is_faster(monkeypatch):
    import time
    n = 60
    xs = np.linspace(0, 10, n + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    P = np.stack([X, Y, 0.4 * np.sin(X) * np.cos(Y)], -1)
    quads = np.array([[P[i, j], P[i + 1, j], P[i + 1, j + 1], P[i, j + 1]]
                      for i in range(n) for j in range(n)]).reshape(-1, 3)
    m = Mesh()
    m.add_faces_bulk(quads, np.full(n * n, 4), np.ones(n * n, int))
    _soft_all(m)
    faces, tfa, tpa = _tris(m)
    t0 = time.perf_counter()
    new = array_bake._curved_shades_np(m, faces, sorted(range(len(faces))),
                                       tfa, tpa, _VP._LIGHT)
    t1 = time.perf_counter()
    _, old = _both(m, monkeypatch)
    _same(new, old)
    assert (t1 - t0) < 0.25          # the walk takes ~0.25 s on its own


def test_a_flat_patch_with_a_reversed_half_stays_flat(monkeypatch):
    # Two coplanar triangles joined by a soft diagonal, one wound the
    # other way: each corner's smooth normal is its own face's, turned
    # toward it, so both halves keep the flat colour — no seam.
    m = Mesh()
    m.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0)])
    m.add_face([V(0, 0, 0), V(0, 2, 0), V(2, 2, 0)])      # the other way
    m.add_face([V(2, 0, 0), V(3, 0, 1), V(3, 2, 1), V(2, 2, 0)])
    _soft_all(m)
    new, old = _both(m, monkeypatch)
    _same(new, old)
    rows, flat, _shade, face = new
    assert flat[face < 2].any()


def test_a_seam_of_three_shades_the_same_wherever_the_mesh_lands(monkeypatch):
    """The reference the faces of a seam turn to agree with was the first
    face a vertex's edges (a set) gave: where three faces meet, it changed
    the sum, and the walk came out one shade or another from run to run —
    the full suite failed the test above in one order in three. Now both
    passes take the group's largest normal."""
    shades = set()
    for pad in range(24):
        junk = [object() for _ in range(pad * 37)]  # noqa: F841 — moves ids
        m = Mesh()
        m.add_face([V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0)],
                   [[V(1, 1, 0), V(2, 1, 0), V(2, 2, 0), V(1, 2, 0)]])
        m.add_face([V(0, 0, 0), V(0, 4, 0), V(0, 4, 3), V(0, 0, 2)])
        m.add_face([V(0, 0, 0), V(0, 0, 2), V(-2, 1, 1)])
        m.add_face([V(4, 0, 0), V(4, 4, 0), V(5, 4, 1), V(5, 0, 1)])
        _soft_all(m)
        new, old = _both(m, monkeypatch)
        _same(new, old)
        shades.add(new[2].tobytes())
    assert len(shades) == 1
