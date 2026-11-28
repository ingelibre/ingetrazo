# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Rust planar arrangement (arrange.rs) is core/arrangement.py bit for
bit: the same vertices, the same sets iterating in the same order, the same
loops starting at the same vertex, the same faces and holes.

Parity is exact — float.hex() and the order of every dict, set and list —
never a tolerance. The kernel may abstain (it then IS the Python twin); the
tests count how often, so an always-abstaining kernel fails."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core import _native, arrangement, topo_native

_TOL = arrangement._TOL


@pytest.fixture
def door(monkeypatch):
    """The Rust kernels on (whatever engine the session runs), strict."""
    mod = _native.available()
    if mod is None or not hasattr(mod, "arrange_split"):
        pytest.skip("native module with the arrangement kernels not built")
    monkeypatch.setattr(_native, "native", mod, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    monkeypatch.setattr(topo_native, "stats", {})
    monkeypatch.setattr(topo_native, "_logged_errors", set())
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    assert topo_native.failure() is None
    return mod


def _stat(name):
    return list(topo_native.stats.get(("arrange", name), [0, 0, 0]))


# ---- Inputs ------------------------------------------------------------------

def _f32(x: float) -> float:
    """What a coordinate is after a trip through QVector3D."""
    return float(np.float32(x))


def _rect(x0, y0, x1, y1):
    c = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return [(c[i], c[(i + 1) % 4]) for i in range(4)]


def _ngon(cx, cy, r, n, a0=0.0):
    c = [(cx + r * math.cos(a0 + 2 * math.pi * i / n),
          cy + r * math.sin(a0 + 2 * math.pi * i / n)) for i in range(n)]
    return [(c[i], c[(i + 1) % n]) for i in range(n)]


def _segments(seed: int):
    """One tangle of 2D segments; the kind turns with the seed."""
    rng = random.Random(seed)
    kind = seed % 12
    segs = []
    if kind == 0:       # anything, anywhere
        for _ in range(rng.randint(1, 40)):
            segs.append(((rng.uniform(-5, 5), rng.uniform(-5, 5)),
                         (rng.uniform(-5, 5), rng.uniform(-5, 5))))
    elif kind == 1:     # half-metre grid: crossings, T's, overlaps, doubles
        for _ in range(rng.randint(2, 45)):
            a = (rng.randint(-6, 6) * 0.5, rng.randint(-6, 6) * 0.5)
            b = ((a[0], rng.randint(-6, 6) * 0.5) if rng.random() < 0.4 else
                 (rng.randint(-6, 6) * 0.5, a[1]) if rng.random() < 0.6 else
                 (rng.randint(-6, 6) * 0.5, rng.randint(-6, 6) * 0.5))
            segs.append((a, b))
            if rng.random() < 0.15:
                segs.append((b, a) if rng.random() < 0.5 else (a, b))
    elif kind == 2:     # rectangles, nested and side by side: faces + holes
        for _ in range(rng.randint(1, 9)):
            x0, y0 = rng.randint(-8, 8) * 0.5, rng.randint(-8, 8) * 0.5
            w, h = rng.randint(1, 10) * 0.5, rng.randint(1, 10) * 0.5
            segs += _rect(x0, y0, x0 + w, y0 + h)
    elif kind == 3:     # separate islands inside a frame, and islands in them
        segs += _rect(-20, -20, 20, 20)
        for i in range(rng.randint(1, 12)):
            cx, cy = rng.uniform(-17, 17), rng.uniform(-17, 17)
            r = rng.uniform(0.2, 2.5)
            segs += _ngon(cx, cy, r, rng.choice([3, 4, 6, 12, 24]),
                          rng.uniform(0, 1))
            if rng.random() < 0.5:
                segs += _ngon(cx, cy, r * 0.4, rng.choice([3, 4, 8]))
    elif kind == 4:     # at a grid cell's edge: the key's round() on a tie
        for _ in range(rng.randint(2, 30)):
            def c():
                return (rng.randint(-30000, 30000) * _TOL + 0.5 * _TOL
                        + rng.choice([0.0, 1e-12, -1e-12, 1e-9, -1e-9, 2e-5]))
            segs.append(((c(), c()), (c(), c())))
    elif kind == 5:     # far from the origin (1000 m), float32 like a model
        ox, oy = rng.choice([1000.0, -1000.0, 2500.0]), rng.choice([1000.0, 0])
        for _ in range(rng.randint(2, 30)):
            a = (_f32(ox + rng.randint(-8, 8) * 0.25),
                 _f32(oy + rng.randint(-8, 8) * 0.25))
            b = (_f32(ox + rng.randint(-8, 8) * 0.25),
                 _f32(oy + rng.randint(-8, 8) * 0.25))
            segs.append((a, b))
    elif kind == 6:     # points about ON_SEG off a line, ends about EPS past
        for _ in range(rng.randint(1, 8)):
            a = (rng.uniform(-3, 3), rng.uniform(-3, 3))
            ang = rng.uniform(0, math.pi)
            ln = rng.uniform(0.5, 6)
            ux, uy = math.cos(ang), math.sin(ang)
            b = (a[0] + ln * ux, a[1] + ln * uy)
            segs.append((a, b))
            for _ in range(rng.randint(1, 5)):
                t = rng.choice([rng.random(), 0.0, 1.0, -1e-7, 1 + 1e-7,
                                -2e-7, 1 + 2e-7, 0.5])
                off = rng.choice([0.0, 1e-4, 1e-4 * (1 + 1e-12), 9.99e-5,
                                  1.01e-4, 5e-5, -1e-4, 1e-7])
                p = (a[0] + t * ln * ux - off * uy,
                     a[1] + t * ln * uy + off * ux)
                q = (p[0] - rng.uniform(.1, 2) * uy,
                     p[1] + rng.uniform(.1, 2) * ux)
                segs.append((p, q) if rng.random() < 0.7 else (q, p))
    elif kind == 7:     # collinear runs: overlaps, containment, shared ends
        for _ in range(rng.randint(1, 5)):
            a = (rng.randint(-4, 4) * 1.0, rng.randint(-4, 4) * 1.0)
            ang = rng.choice([0.0, math.pi / 2, math.pi / 4,
                              rng.uniform(0, math.pi)])
            ux, uy = math.cos(ang), math.sin(ang)
            for _ in range(rng.randint(2, 7)):
                t0 = rng.randint(-6, 6) * 0.5
                t1 = rng.randint(-6, 6) * 0.5 + rng.choice([0, 0, 1e-5, 3e-8])
                segs.append(((a[0] + t0 * ux, a[1] + t0 * uy),
                             (a[0] + t1 * ux, a[1] + t1 * uy)))
    elif kind == 8:     # degenerate: tiny, zero-length, slivers, fans
        c = (rng.uniform(-1, 1), rng.uniform(-1, 1))
        for _ in range(rng.randint(2, 25)):
            r = rng.choice([0.0, 1e-7, 5e-5, 1e-4, 2e-4, 1e-3, 1.0])
            ang = rng.uniform(0, 2 * math.pi)
            p = (c[0] + r * math.cos(ang), c[1] + r * math.sin(ang))
            segs.append((c, p) if rng.random() < 0.6 else
                        (p, (p[0] + rng.choice([0, 1e-6, 1.0]), p[1])))
    elif kind == 9:     # a grid of lines: many 4-way vertices, equal faces
        n, m = rng.randint(1, 9), rng.randint(1, 9)
        s = rng.choice([0.5, 0.1, 1 / 3, 0.3048])
        for i in range(n + 1):
            segs.append(((i * s, 0.0), (i * s, m * s)))
        for j in range(m + 1):
            segs.append(((0.0, j * s), (n * s, j * s)))
        rng.shuffle(segs)
    elif kind == 10:    # circles crossing (the polygons a model has)
        for _ in range(rng.randint(2, 5)):
            cx, cy = rng.randint(0, 8) * 0.5, rng.randint(0, 6) * 0.5
            n = rng.choice([6, 12, 24, 48])
            r = rng.choice([0.0025, 0.3, 0.5, 0.8, 1.2])
            a0 = rng.choice([0.0, math.pi / n])
            c = [(_f32(round(cx + r * math.cos(a0 + 2 * math.pi * i / n), 6)),
                  _f32(round(cy + r * math.sin(a0 + 2 * math.pi * i / n), 6)))
                 for i in range(n)]
            segs += [(c[i], c[(i + 1) % n]) for i in range(n)]
    else:               # a C, an L and a ring: centroid outside the loop
        x, y = rng.uniform(-5, 5), rng.uniform(-5, 5)
        w, h, t = rng.uniform(2, 9), rng.uniform(2, 9), rng.uniform(.05, .4)
        lp = [(x, y), (x + w, y), (x + w, y + t), (x + t, y + t),
              (x + t, y + h - t), (x + w, y + h - t), (x + w, y + h),
              (x, y + h)]
        segs += [(lp[i], lp[(i + 1) % 8]) for i in range(8)]
        segs += _rect(x - 3, y - 3, x + w + 3, y + h + 3)
        if rng.random() < 0.7:      # something in the C's notch
            segs += _rect(x + 2 * t, y + 2 * t, x + w - t, y + h - 2 * t)
    # Floats, as the projection of a model gives them.
    return [((float(a[0]), float(a[1])), (float(b[0]), float(b[1])))
            for a, b in segs]


# ---- Exact views ---------------------------------------------------------------

def _graph_view(graph):
    """Everything about ``(coords, adj)`` that later steps can see: the
    order of the dicts, of each set, and the bits of each coordinate."""
    coords, adj = graph
    return ([(k, x.hex(), y.hex()) for k, (x, y) in coords.items()],
            [(k, list(ns)) for k, ns in adj.items()])


def _faces_view(faces_xy):
    def ring(lp):
        return [(float(x).hex(), float(y).hex()) for x, y in lp]
    return [(ring(outer), [ring(h) for h in holes])
            for outer, holes in faces_xy]


def _pruned(adj):
    out = {k: set(ns) for k, ns in adj.items()}
    arrangement._prune_dangling(out)
    return out


# ---- The split -----------------------------------------------------------------

def test_split_is_the_python_graph_bit_for_bit(door):
    ran = vertices = 0
    for seed in range(6000):
        segs = _segments(seed)
        want = arrangement._build_graph_py(segs)
        got = arrangement._build_graph(segs)
        assert _graph_view(got) == _graph_view(want), seed
        assert all(type(k[0]) is int and type(v[0]) is float
                   for k, v in got[0].items())
        ran += 1
        vertices += len(want[0])
    plans, abstained, errors = _stat("arrange_split")
    assert errors == 0
    assert plans + abstained == ran
    # Abstaining is for the odd doubt (a point ON_SEG off a line to the
    # last bit), not the rule.
    assert abstained < ran * 0.02, (plans, abstained)
    assert vertices > 50000


def test_split_abstains_rather_than_guess(door):
    mod = door

    def split(segs):
        return mod.arrange_split(np.array(segs, dtype=np.float64).reshape(-1, 4))

    assert split([((0, 0), (1, 0))]) is not None
    assert split([((0, 0), (math.nan, 0))]) is None
    assert split([((0, 0), (math.inf, 0))]) is None
    assert split([((0, 0), (1e101, 0))]) is None        # round() past i64
    # A point exactly ON_SEG off a (tiny) parallel segment: Python's
    # ``** 2`` is libm's pow, one bit either way of a product.
    def pair(off):
        return [((0, 0), (5e-6, 0)), ((1e-6, off), (3, off))]

    assert split(pair(1e-4)) is None
    assert split(pair(1.001e-4)) is not None
    assert split(pair(0.999e-4)) is not None
    with pytest.raises(ValueError):
        mod.arrange_split(np.zeros((3, 3)))


def test_split_through_the_door_falls_back_when_it_abstains(door):
    segs = [((0.0, 0.0), (5e-6, 0.0)), ((1e-6, 1e-4), (3.0, 1e-4))]
    got = arrangement._build_graph(segs)
    assert _stat("arrange_split") == [0, 1, 0]
    assert _graph_view(got) == _graph_view(arrangement._build_graph_py(segs))
    assert arrangement._build_graph([]) == ({}, {})
    assert _stat("arrange_split") == [0, 1, 0]          # nothing to ask


def test_a_crossing_just_past_the_end_of_a_long_segment(door):
    """On a 5 km segment the ``_EPS`` slack of the parameter is half a
    millimetre: a line crossing 0.25 mm past the end still splits it, and
    lands on another grid key than the end."""
    count = 0
    for past in (2.5e-4, 4e-4, 6e-4, -2.5e-4):
        for end, sign in ((5000.0, 1.0), (0.0, -1.0)):
            x = end + sign * past
            for segs in ([((0.0, 0.0), (5000.0, 0.0)), ((x, -1.0), (x, 1.0))],
                         [((x, 1.0), (x, -1.0)), ((5000.0, 0.0), (0.0, 0.0))],
                         [((0.0, 0.0), (5000.0, 0.0)), ((x, 0.0), (x, 1.0))]):
                want = arrangement._build_graph_py(segs)
                got = arrangement._build_graph(segs)
                assert _graph_view(got) == _graph_view(want), segs
                count += len(want[0])
    assert _stat("arrange_split") == [24, 0, 0]
    assert count > 24 * 4       # some of them did split


def test_big_plan_same_graph(door):
    """An exploded plan's worth of edges: the box sweep at scale."""
    rng = random.Random(491)
    segs = []
    for _ in range(1500):
        x, y = rng.uniform(0, 200), rng.uniform(0, 120)
        segs += _rect(_f32(x), _f32(y), _f32(x + rng.uniform(.2, 6)),
                      _f32(y + rng.uniform(.2, 6)))
    want = arrangement._build_graph_py(segs)
    got = arrangement._build_graph(segs)
    assert _graph_view(got) == _graph_view(want)
    adj = _pruned(got[1])
    assert (_faces_view(arrangement._trace_classify(got[0], adj))
            == _faces_view(arrangement._trace_classify_py(want[0], adj)))
    assert _stat("arrange_split")[0] == 1 and _stat("arrange_trace")[0] == 1


# ---- Tracing and nesting -------------------------------------------------------

def _half_edges(coords, adj):
    index = {k: i for i, k in enumerate(adj)}
    xy = np.array([coords[k] for k in adj], dtype=np.float64).reshape(-1, 2)
    deg = np.array([len(ns) for ns in adj.values()], dtype=np.int64)
    he_v = np.array([index[m] for ns in adj.values() for m in ns],
                    dtype=np.int64)
    return list(adj), xy, deg, he_v


def test_trace_gives_the_python_loops_from_the_same_start(door):
    mod = door
    loops_seen = 0
    for seed in range(3000):
        coords, full = arrangement._build_graph_py(_segments(seed))
        adj = _pruned(full)
        if not adj:
            continue
        keys, xy, deg, he_v = _half_edges(coords, adj)
        got = mod.arrange_loops(xy, deg, he_v)
        assert got is not None, seed
        want = arrangement._trace_faces(coords, adj)
        assert [[keys[i] for i in lp] for lp in got] == want, seed
        loops_seen += len(want)
    assert loops_seen > 20000


def test_faces_and_holes_are_the_python_ones_bit_for_bit(door):
    ran = faces = holes = 0
    for seed in range(6000):
        coords, full = arrangement._build_graph_py(_segments(seed))
        adj = _pruned(full)
        want = arrangement._trace_classify_py(coords, adj)
        got = arrangement._trace_classify(coords, adj)
        assert _faces_view(got) == _faces_view(want), seed
        assert got == want, seed            # tuples of floats, lists of them
        ran += bool(adj)
        faces += len(want)
        holes += sum(len(h) for _o, h in want)
    plans, abstained, errors = _stat("arrange_trace")
    assert errors == 0 and abstained == 0
    assert plans == ran
    assert faces > 20000 and holes > 1500


def test_many_separate_outlines_nest_the_same(door):
    """Hundreds of equal squares (equal areas: the sort's ties) in a frame,
    some with a square inside, some sharing nothing."""
    rng = random.Random(8000)
    segs = _rect(-5.0, -5.0, 245.0, 85.0)
    for i in range(40):
        for j in range(12):
            x, y = i * 6.0, j * 6.0
            segs += _rect(x, y, x + 4.0, y + 4.0)
            if rng.random() < 0.4:
                segs += _rect(x + 1.0, y + 1.0, x + 3.0, y + 3.0)
    rng.shuffle(segs)
    coords, full = arrangement._build_graph(segs)
    adj = _pruned(full)
    want = arrangement._trace_classify_py(coords, adj)
    assert arrangement._trace_classify(coords, adj) == want
    assert len(want[-1][1]) == 480          # the frame holds every square
    assert _stat("arrange_trace") == [1, 0, 0]


def _ring_graph(loops):
    """Separate closed loops as a graph (keys are just numbers: the tracing
    never looks at them)."""
    coords, adj = {}, {}
    for lp in loops:
        base = len(coords)
        n = len(lp)
        for i, p in enumerate(lp):
            coords[(base + i, 0)] = p
            adj[(base + i, 0)] = {(base + (i - 1) % n, 0),
                                  (base + (i + 1) % n, 0)}
    return coords, adj


def test_a_face_exactly_the_floor_larger_does_not_take_the_hole(door):
    """The host of an opening is larger than it by MORE than the floor
    (``searchsorted(..., side="right")``): at exactly the floor, not."""
    square = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    ties = 0
    w = 1.0001
    for _ in range(40):
        wide = [(0.0, 0.0), (w, 0.0), (w, 1.0), (0.0, 1.0)]
        tie = (arrangement._signed_area(wide)
               == 1.0 + arrangement._area_floor(square))
        coords, adj = _ring_graph([square, wide])
        want = arrangement._trace_classify_py(coords, adj)
        assert arrangement._trace_classify(coords, adj) == want
        if tie:
            ties += 1
            assert [len(h) for _o, h in want] == [0, 0]
        w = math.nextafter(w, 0.0 if _ % 2 else 2.0) if tie else \
            math.nextafter(w, 2.0 if arrangement._signed_area(wide)
                           < 1.0 + arrangement._area_floor(square) else 0.0)
    assert ties >= 1
    wide = [(0.0, 0.0), (1.001, 0.0), (1.001, 1.0), (0.0, 1.0)]
    coords, adj = _ring_graph([square, wide])
    want = arrangement._trace_classify_py(coords, adj)
    assert [len(h) for _o, h in want] == [0, 1]
    assert arrangement._trace_classify(coords, adj) == want


def test_trace_abstains_on_a_graph_python_would_reject(door):
    mod = door
    xy = np.array([(0, 0), (1, 0), (0, 1)], dtype=np.float64)
    tri_deg = np.array([2, 2, 2], dtype=np.int64)
    tri = np.array([1, 2, 0, 2, 0, 1], dtype=np.int64)
    assert mod.arrange_trace(xy, tri_deg, tri) == [
        ([(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)], [])]
    twice = np.array([1, 2, 2, 2, 0, 1], dtype=np.int64)    # 1 -> 2 twice
    assert mod.arrange_trace(xy, tri_deg, twice) is None
    assert mod.arrange_trace(xy, tri_deg, tri[:5]) is None
    assert mod.arrange_trace(xy, tri_deg, np.array([1, 2, 0, 2, 0, 7])) is None
    assert mod.arrange_trace(xy, tri_deg, np.array([0, 2, 0, 2, 0, 1])) is None
    bad = xy.copy()
    bad[1, 0] = math.nan
    assert mod.arrange_trace(bad, tri_deg, tri) is None
    # 0 -> 1 with no 1 -> 0.
    assert mod.arrange_trace(xy, np.array([1, 1, 2], dtype=np.int64),
                             np.array([1, 2, 0, 1], dtype=np.int64)) is None


def test_a_loop_longer_than_the_guard_is_cut_the_same(door):
    """A ring of 100 003 vertices: the twin's guard stops the walk and the
    rest of the ring comes out as a second loop; so does the kernel's."""
    n = 100003
    coords = {(i, 0): (math.cos(2 * math.pi * i / n) * 1e4,
                       math.sin(2 * math.pi * i / n) * 1e4) for i in range(n)}
    adj = {(i, 0): {((i - 1) % n, 0), ((i + 1) % n, 0)} for i in range(n)}
    keys, xy, deg, he_v = _half_edges(coords, adj)
    got = door.arrange_loops(xy, deg, he_v)
    want = arrangement._trace_faces(coords, adj)
    assert [[keys[i] for i in lp] for lp in got] == want
    assert sorted(len(lp) for lp in want)[-1] == 100001


# ---- The whole rebuild ---------------------------------------------------------

def _v3(v):
    return (v.x(), v.y(), v.z())


def _rebuild_view(result):
    edges, faces = result
    return ([(_v3(a), _v3(b)) for a, b in edges],
            [([_v3(p) for p in outer], [[_v3(p) for p in h] for h in holes])
             for outer, holes in faces])


def test_planar_rebuild_is_the_same_with_the_kernels_on_and_off(door,
                                                                monkeypatch):
    planes = [(QVector3D(0, 0, 0), QVector3D(0, 0, 1)),
              (QVector3D(3, -2, 1.5), QVector3D(0, 1, 0)),
              (QVector3D(1000, 500, 20), QVector3D(1, 2, 3)),
              (QVector3D(-4, 0.25, 7), QVector3D(-1, 0, 0.001))]
    faces = 0
    for seed in range(1500):
        origin, normal = planes[seed % len(planes)]
        u, v = arrangement.plane_basis(normal)
        segs3 = [(origin + u * a[0] + v * a[1], origin + u * b[0] + v * b[1])
                 for a, b in _segments(seed)]
        monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
        got = arrangement.planar_rebuild(segs3, origin, normal)
        got_faces = arrangement.planar_arrangement(segs3, origin, normal)
        monkeypatch.setenv("INGETRAZO_TOPO", "-arrange")
        want = arrangement.planar_rebuild(segs3, origin, normal)
        assert _rebuild_view(got) == _rebuild_view(want), seed
        assert _rebuild_view(([], got_faces))[1] == _rebuild_view(want)[1]
        faces += len(want[1])
    assert faces > 3000
    split, trace = _stat("arrange_split"), _stat("arrange_trace")
    assert split[2] == 0 and trace[2] == 0
    assert split[0] > 2800 and trace[0] > 2000
    assert split[1] < 60 and trace[1] == 0


def test_the_engine_off_leaves_python_alone(monkeypatch):
    monkeypatch.setattr(_native, "native", None, raising=False)
    monkeypatch.setattr(topo_native, "stats", {})
    segs = _segments(13)
    graph = arrangement._build_graph(segs)
    assert _graph_view(graph) == _graph_view(arrangement._build_graph_py(segs))
    adj = _pruned(graph[1])
    assert (arrangement._trace_classify(graph[0], adj)
            == arrangement._trace_classify_py(graph[0], adj))
    assert topo_native.stats == {}
