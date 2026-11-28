# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``refine_loop_with_points`` through the Rust kernel gives what its Python
twin gives: the same loop, the same objects where the twin keeps them, the
same float32 bits where it copies — never a tolerance."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core import _native, topo_native, topology
from core.topology import (LoopPoints, refine_loop_with_points,
                           refine_loop_with_points_py)

KERNEL = ("facesplit", "facesplit_refine_loop")
TOL = topology._SPLIT_TOLERANCE


def V(x, y, z=0.0):
    return QVector3D(x, y, z)


def _kernel_on():
    return (topo_native.kernel(*KERNEL) is not None
            and topology._refine_hypot(_native.native) is not None)


@pytest.fixture
def native(monkeypatch):
    """The kernel on, and its errors raised instead of hidden."""
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    if not _kernel_on():
        pytest.skip("Rust engine with facesplit_refine_loop not in use")


def _plans():
    return list(topo_native.stats.get(KERNEL, [0, 0, 0]))


def _sig(loop, out):
    """``out`` as comparable data: the place in ``loop`` of an object taken
    from it, the float32 bits of a copy."""
    place = {id(v): i for i, v in enumerate(loop)}
    return [place[id(v)] if id(v) in place
            else np.array(v.toTuple(), dtype=np.float32).tobytes()
            for v in out]


def _same(loop, points, tol=TOL):
    """Both give the same loop; returns it (the native one)."""
    got = refine_loop_with_points(loop, points, tol)
    want = refine_loop_with_points_py(loop, points, tol)
    assert _sig(loop, got) == _sig(loop, want)
    return got


# ---- Inputs ------------------------------------------------------------------

def _case(rng: random.Random, kind: int):
    """A loop and points: on its edges, a hair inside and outside every
    tolerance, welded to its corners, far away; small, huge and skew."""
    scale = rng.choice([1e-3, 0.05, 1.0, 1.0, 7.0, 300.0, 1000.0, 1e5])
    cx, cy, cz = (rng.uniform(-1, 1) * scale * rng.choice([0, 1, 10])
                  for _ in range(3))
    n = rng.choice([1, 2, 3, 4, 4, 4, 5, 8, 24])
    if kind % 4 == 0:           # axis-aligned rectangle on a round grid
        w, h = rng.randint(1, 9) * scale / 4, rng.randint(1, 9) * scale / 4
        cx, cy, cz = (round(c, 2) for c in (cx, cy, cz))
        raw = [(cx, cy, cz), (cx + w, cy, cz), (cx + w, cy + h, cz),
               (cx, cy + h, cz)]
    elif kind % 4 == 1:         # a polygon on a tilted plane
        u = [rng.gauss(0, 1) for _ in range(3)]
        w = [rng.gauss(0, 1) for _ in range(3)]
        raw = []
        for i in range(n):
            ang = 2 * math.pi * i / n
            r = scale * rng.uniform(0.3, 1)
            raw.append(tuple(c + r * (math.cos(ang) * a + math.sin(ang) * b)
                             for c, a, b in zip((cx, cy, cz), u, w)))
    elif kind % 4 == 2:         # a loop with collinear runs and repeats
        raw = [(cx + rng.randint(-3, 3) * scale / 2,
                cy + rng.randint(-3, 3) * scale / 2, cz) for _ in range(n)]
    else:                       # tiny edges around the tolerance
        raw = [(cx + rng.choice([0, TOL * 0.5, TOL, TOL * 2, TOL * 30, 1.0]),
                cy + rng.choice([0, TOL * 0.9, TOL * 1.1, 0.5]),
                cz + rng.choice([0, 0, TOL])) for _ in range(n)]
    loop = [V(*p) for p in raw]

    pts = []
    m = len(loop)
    for i in range(m):
        a, b = loop[i], loop[(i + 1) % m]
        ab = b - a
        length = ab.length() or 1.0
        # a direction across the edge, of unit size
        side = QVector3D.crossProduct(ab, V(0.3, -0.7, 1.1))
        side = side / (side.length() or 1.0)
        for _ in range(rng.randint(0, 5)):
            t = rng.choice([
                rng.random(), rng.random(), 0.5, 0.25, 1 / 3,
                0.0, 1.0, TOL / length, 1 - TOL / length,
                TOL / length * rng.choice([0.5, 0.999, 1.001, 2]),
                1 - TOL / length * rng.choice([0.5, 0.999, 1.001, 2]),
                -0.1, 1.2])
            off = rng.choice([0.0, 0.0, 0.0, TOL * 0.3, TOL * 0.999, TOL,
                              TOL * 1.001, TOL * 1.9, TOL * 2.1, 0.01])
            pts.append(a + ab * t + side * off)
        if rng.random() < 0.3:      # the same foot twice, and nearly
            p = a + ab * 0.5
            pts += [p, QVector3D(p), p + ab * (1e-7 / length)]
        if rng.random() < 0.3:      # welded to a corner, not the corner
            pts.append(a + V(rng.choice([4e-5, 6e-5, -4e-5]), 0, 0))
    pts += [QVector3D(v) for v in loop if rng.random() < 0.5]
    pts += [V(cx + rng.gauss(0, scale), cy + rng.gauss(0, scale), cz)
            for _ in range(rng.randint(0, 6))]
    if rng.random() < 0.05:
        pts += [V(math.nan, 0, 0), V(math.inf, cy, cz), V(cx, -math.inf, cz)]
    rng.shuffle(pts)
    return loop, pts


# ---- The numbers -------------------------------------------------------------

def test_engine_reproduces_this_qt(native):
    """The start-up check passes here (else every test below would skip),
    and it is not vacuous: it reads a wrong length formula as wrong."""
    mod = _native.native
    assert topology._refine_hypot(mod) == _native.qt_hypot()
    a, b, p = topology._refine_terms_sample()
    good = np.array(mod.facesplit_refine_terms(a, b, p, _native.qt_hypot()))
    other = next(h for h in _native._HYPOTS if h != _native.qt_hypot())
    bad = np.array(mod.facesplit_refine_terms(a, b, p, other))
    assert good.tobytes() != bad.tobytes()
    # zero-length rows are in the sample, and say so
    assert np.isnan(good[:, 1]).any() and (good[:, 0] > 0).any()


def test_probe_failure_keeps_python(native, monkeypatch):
    """An engine whose numbers are not this Qt's is not asked."""
    mod = _native.native

    class Wrong:
        def __getattr__(self, name):
            return getattr(mod, name)

        def facesplit_refine_terms(self, a, b, p, hypot):
            rows = mod.facesplit_refine_terms(a, b, p, hypot)
            x = rows[7]
            rows[7] = (x[0], math.nextafter(x[1], math.inf), x[2])
            return rows

    wrong = Wrong()
    monkeypatch.setattr(topology, "_refine_probed", None)
    assert topology._refine_hypot(wrong) is None
    monkeypatch.setattr(_native, "native", wrong)
    before = _plans()
    loop = [V(0, 0), V(4, 0), V(4, 4), V(0, 4)]
    out = refine_loop_with_points(loop, [V(2, 0)])
    assert len(out) == 5 and _plans() == before


# ---- Parity ------------------------------------------------------------------

def test_inserts_in_order_and_keeps_objects(native):
    loop = [V(0, 0), V(4, 0), V(4, 4), V(0, 4)]
    pts = [V(3, 0), V(1, 0), V(4, 2), V(2, 2), V(0, 0), V(9, 9), V(2, 0)]
    before = _plans()
    out = _same(loop, pts)
    assert _plans()[0] == before[0] + 1
    assert [v.toTuple() for v in out] == [
        (0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0), (4, 2, 0),
        (4, 4, 0), (0, 4, 0)]
    assert [v for v in out if any(v is c for c in loop)] == loop
    assert not any(v is p for v in out for p in pts)       # copies


@pytest.mark.parametrize("seed", range(8))
def test_random_and_degenerate_match_twin(native, seed):
    rng = random.Random(1000 + seed)
    before = _plans()
    grown = 0
    for k in range(700):
        loop, pts = _case(rng, k)
        out = _same(loop, pts)
        grown += len(out) > len(loop)
        if k % 5 == 0:          # the points read once for several loops
            cloud = LoopPoints(pts)
            assert _sig(loop, refine_loop_with_points(loop, cloud)) \
                == _sig(loop, out)
            other = loop[::-1]
            assert _sig(other, refine_loop_with_points(other, cloud)) == _sig(
                other, refine_loop_with_points_py(other, pts))
        if k % 9 == 0:          # another tolerance
            _same(loop, pts, rng.choice([1e-6, 1e-3, 0.05]))
    after = _plans()
    assert after[2] == before[2]                    # no kernel error
    assert after[0] - before[0] > 600               # it was the kernel
    assert grown > 100                              # and it had work


def test_many_points_on_one_edge_sort_stably(native):
    """Equal parameters keep the order of the points (a stable sort)."""
    loop = [V(0, 0, 0), V(8, 0, 0), V(8, 8, 0)]
    rng = random.Random(5)
    pts = []
    for _ in range(400):
        x = rng.choice([1, 2, 2, 2, 3.5, 5, 7.25])
        pts.append(V(x, rng.choice([0, 0, 3e-5, -6e-5, 9.9e-5]),
                     rng.choice([0, 2e-5])))
    out = _same(loop, pts)
    assert len(out) > 300


def test_exact_boundaries(native):
    """0.5 is a float32, so a distance, a length and a parameter can equal
    their limit exactly: each limit is out, as in the twin."""
    loop = [V(0, 0), V(8, 0), V(8, 1.5), V(0, 1.5)]
    pts = [V(4, 0.5),           # at the tolerance from the edge: out
           V(3, 0.25),          # inside it: in
           V(0.5, 0),           # parameter == tol / length: out
           V(7.5, 0),           # parameter == 1 - tol / length: out
           V(1, 0), V(7, 0),    # just inside both: in
           V(8, 0.75)]          # the middle of an edge three tolerances long
    out = _same(loop, pts, 0.5)
    assert [v.toTuple()[:2] for v in out] == [
        (0, 0), (1, 0), (3, 0.25), (7, 0), (8, 0), (8, 0.75), (8, 1.5),
        (0, 1.5)]


def test_plate_with_openings(native):
    """The case it was written for: a loop against every corner of a plate
    full of square openings, some of them flush with the loop."""
    pts = []
    for i in range(12):
        for j in range(12):
            x, y = i * 2.0, j * 2.0
            for z in (0.0, 1.0):
                pts += [V(x, y + .5, z), V(x + 1.5, y + .5, z),
                        V(x + 1.5, y + 1.5, z), V(x, y + 1.5, z)]
    cloud = LoopPoints(pts)
    outer = [V(0, 0, 1), V(24, 0, 1), V(24, 24, 1), V(0, 24, 1)]
    out = _same(outer, cloud)
    assert len(out) == 4 + 24                   # x = 0 carries 24 corners
    for k in range(0, len(pts), 4):
        _same(pts[k:k + 4], cloud)


# ---- Abstaining and the door ---------------------------------------------------

def _raises_or_value(fn):
    try:
        return ("ok", fn())
    except Exception as exc:  # noqa: BLE001
        return ("exc", type(exc))


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, 3e38])
def test_abstains_on_loops_that_are_not_finite(native, bad):
    loop = [V(0, 0), V(4, 0), V(bad, 4), V(-3e38 if bad == 3e38 else 0, 4)]
    pts = [V(2, 0), V(1, 1), V(4, 2)]
    before = _plans()
    got = _raises_or_value(lambda: refine_loop_with_points(loop, pts))
    want = _raises_or_value(lambda: refine_loop_with_points_py(loop, pts))
    assert got[0] == want[0]
    if got[0] == "ok":
        assert _sig(loop, got[1]) == _sig(loop, want[1])
    after = _plans()
    assert after[1] == before[1] + 1 and after[0] == before[0]


@pytest.mark.parametrize("tol", [0.0, -1e-4, math.nan, math.inf])
def test_abstains_on_tolerances_that_are_not_positive(native, tol):
    loop = [V(0, 0), V(4, 0), V(4, 4)]
    pts = [V(2, 0), V(9, 9)]
    before = _plans()
    got = _raises_or_value(lambda: refine_loop_with_points(loop, pts, tol))
    want = _raises_or_value(lambda: refine_loop_with_points_py(loop, pts, tol))
    assert got[0] == want[0]
    if got[0] == "ok":
        assert _sig(loop, got[1]) == _sig(loop, want[1])
    assert _plans()[0] == before[0]


def test_empty_inputs(native):
    assert refine_loop_with_points([], [V(1, 1)]) == []
    loop = [V(0, 0), V(4, 0), V(4, 4)]
    out = refine_loop_with_points(loop, [])
    assert len(out) == 3 and all(a is b for a, b in zip(out, loop))
    out = refine_loop_with_points(loop, iter([V(2, 0)]))        # a generator
    assert [v.toTuple() for v in out] == [(0, 0, 0), (2, 0, 0), (4, 0, 0),
                                          (4, 4, 0)]


def test_not_vectors_is_the_twins_business(native):
    """Points that are not QVector3D never reach the kernel."""
    loop = [V(0, 0), V(4, 0), V(4, 4)]
    before = _plans()
    with pytest.raises(Exception):
        refine_loop_with_points(loop, [(2.0, 0.0, 0.0)])
    assert _plans() == before


def test_family_off_runs_the_twin(native, monkeypatch):
    loop = [V(0, 0), V(4, 0), V(4, 4)]
    monkeypatch.setenv("INGETRAZO_TOPO", "-facesplit")
    before = _plans()
    out = refine_loop_with_points(loop, [V(2, 0)])
    assert len(out) == 4 and _plans() == before
    monkeypatch.delenv("INGETRAZO_TOPO")
    refine_loop_with_points(loop, [V(2, 0)])
    assert _plans()[0] == before[0] + 1


# ---- Without the engine too ----------------------------------------------------

def test_loop_points_is_the_same_as_a_list():
    """LoopPoints changes nothing in the twin (and so with any engine)."""
    rng = random.Random(77)
    for k in range(300):
        loop, pts = _case(rng, k)
        cloud = LoopPoints(pts)
        want = _sig(loop, refine_loop_with_points_py(loop, pts))
        assert _sig(loop, refine_loop_with_points_py(loop, cloud)) == want
        assert _sig(loop, refine_loop_with_points(loop, cloud)) == want
    assert len(LoopPoints([])) == 0 and LoopPoints([]).xyz().shape == (0, 3)
