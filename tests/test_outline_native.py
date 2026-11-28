# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Rust kernels of the "outline" family (rust/ingetrazo_core/src/
outline.rs) against their Python twins in core/cap_rebuild.py.

Parity is exact: the same loops in the same order, holding the very point
tuples that went in; floats compared by ``float.hex()``. Never a tolerance."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core import _native, cap_rebuild, topo_native
from core.cap_rebuild import (
    _on_seg2,
    _pairs_on_segs,
    _pairs_on_segs_py,
    _region_test_point_py,
    _region_test_points,
    _union_outline,
    _union_outline_py,
)

UNION = ("outline", "outline_union")


def _module():
    mod = _native.available()
    if mod is None or not hasattr(mod, "outline_union"):
        pytest.skip("native module with the outline kernels not built")
    return mod


@pytest.fixture
def door(monkeypatch):
    """The module behind the door, strict: a kernel that raises fails the
    test instead of quietly handing the job to Python."""
    mod = _module()
    monkeypatch.setattr(_native, "native", mod, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    monkeypatch.setattr(topo_native, "stats", {})
    monkeypatch.setattr(topo_native, "_logged_errors", set())
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    assert topo_native.failure() is None
    return mod


def _row(name):
    return list(topo_native.stats.get(name, [0, 0, 0]))


# ---- Inputs ------------------------------------------------------------------

def _frame(rng):
    """A map from grid coordinates to the plane: clean, far from the origin
    (1000 m), turned (no coordinate is a round number), or tiny."""
    kind = rng.randrange(6)
    step = rng.choice([0.5, 1.0, 0.25, 0.1, 1e-3 * 3, 7.3])
    ox, oy = 0.0, 0.0
    ang = 0.0
    if kind == 1:
        ox, oy = rng.uniform(900, 1100), rng.uniform(-1100, -900)
    elif kind == 2:
        ang = rng.uniform(0, math.pi)
    elif kind == 3:
        ang = rng.choice([math.pi / 4, math.pi / 6, math.pi / 2])
        ox, oy = rng.uniform(-5, 5), rng.uniform(-5, 5)
    elif kind == 4:
        ox, oy = rng.randint(-9, 9) * step, rng.randint(-9, 9) * step
    c, s = math.cos(ang), math.sin(ang)

    def at(i, j):
        x, y = i * step, j * step
        return (ox + x * c - y * s, oy + x * s + y * c)
    return at, step


def _jitter(rng, p, amount):
    return (p[0] + rng.choice([0.0, amount, -amount]),
            p[1] + rng.choice([0.0, amount, -amount]))


def _cell(at, i, j, w=1, h=1):
    return [at(i, j), at(i + w, j), at(i + w, j + h), at(i, j + h)]


def _rot(rng, loop):
    k = rng.randrange(len(loop))
    return loop[k:] + loop[:k]


def _grid_case(rng):
    """Cells of a grid (a subset: holes, islands, cells touching at a
    corner), with creases along some grid lines — whole, partial (they
    dead-end inside the union: spurs) or beside the grid."""
    at, step = _frame(rng)
    nx, ny = rng.randint(1, 7), rng.randint(1, 7)
    fill = rng.choice([1.0, 0.9, 0.7, 0.5])
    amount = rng.choice([0.0, 0.0, 1e-5, 4e-5, 5e-5, 1e-4, 2e-4])
    regions = []
    for i in range(nx):
        for j in range(ny):
            if rng.random() < fill:
                loop = _rot(rng, _cell(at, i, j))
                if amount:
                    loop = [_jitter(rng, p, amount) for p in loop]
                regions.append((loop, []))
    if rng.random() < 0.15 and regions:
        regions.append(rng.choice(regions))            # the same region twice
    rng.shuffle(regions)
    keep = []
    for _ in range(rng.choice([0, 0, 1, 2, 4, 9])):
        t = rng.random()
        if t < 0.4:                                    # a whole grid line
            k = rng.randint(0, max(nx, ny))
            a, b = ((at(k, 0), at(k, ny)) if rng.random() < 0.5
                    else (at(0, k), at(nx, k)))
        elif t < 0.8:                                  # a piece of one
            k, lo = rng.randint(0, max(nx, ny)), rng.randint(0, 5)
            hi = lo + rng.randint(1, 4)
            a, b = ((at(k, lo), at(k, hi)) if rng.random() < 0.5
                    else (at(lo, k), at(hi, k)))
        elif t < 0.9:                                  # a point
            a = b = at(rng.randint(0, nx), rng.randint(0, ny))
        else:                                          # anything
            a = at(rng.uniform(0, nx), rng.uniform(0, ny))
            b = at(rng.uniform(0, nx), rng.uniform(0, ny))
        if rng.random() < 0.5:
            a, b = b, a
        keep.append((a, b))
    return regions, keep


def _ring_case(rng):
    """Frames (an outer with a hole), their panels, frames inside frames:
    the nesting of holes, the hole that is an outer's own outline."""
    at, _step = _frame(rng)
    regions, keep = [], []
    x = 0
    size = rng.randint(3, 7)        # one size: touching frames share whole sides
    for _ in range(rng.randint(1, 3)):
        outer = _cell(at, x, 0, size, size)
        lo, hi = 1, size - 1
        hole = list(reversed(_cell(at, x + lo, lo, hi - lo, hi - lo)))
        regions.append((_rot(rng, outer), [_rot(rng, hole)]))
        if rng.random() < 0.6:                         # the panel in the hole
            panel = _cell(at, x + lo, lo, hi - lo, hi - lo)
            regions.append((_rot(rng, panel), []))
            if rng.random() < 0.6:                     # kept as its own face
                keep += [(panel[i], panel[(i + 1) % 4]) for i in range(4)]
        elif hi - lo >= 3 and rng.random() < 0.6:      # an island in the hole
            regions.append((_cell(at, x + lo + 1, lo + 1, 1, 1), []))
        x += size + rng.choice([0, 0, 1])              # touching, or apart
    rng.shuffle(regions)
    return regions, keep


def _messy_case(rng):
    """Not an arrangement: loops that overlap, repeat points, run back along
    themselves, wind either way — whatever comes out, the two must agree
    (or the kernel must abstain)."""
    at, _step = _frame(rng)
    regions = []
    for _ in range(rng.randint(1, 5)):
        t = rng.random()
        if t < 0.4:
            loop = _cell(at, rng.randint(0, 4), rng.randint(0, 4),
                         rng.randint(1, 3), rng.randint(1, 3))
        elif t < 0.7:
            loop = [at(rng.randint(0, 5), rng.randint(0, 5))
                    for _ in range(rng.randint(0, 9))]
        else:                                          # a cell cut on a side
            i, j = rng.randint(0, 4), rng.randint(0, 4)
            loop = [at(i, j), at(i + 1, j), at(i + 2, j), at(i + 2, j + 1),
                    at(i, j + 1)]
        if rng.random() < 0.3:
            loop = list(reversed(loop))
        holes = []
        if rng.random() < 0.2:
            holes.append([at(rng.randint(0, 5), rng.randint(0, 5))
                          for _ in range(rng.randint(1, 5))])
        regions.append((loop, holes))
    keep = [(at(rng.randint(0, 5), rng.randint(0, 5)),
             at(rng.randint(0, 5), rng.randint(0, 5)))
            for _ in range(rng.choice([0, 1, 3]))]
    return regions, keep


def _star(rng, n=None, r=None):
    cx, cy = rng.uniform(-50, 50), rng.uniform(-50, 50)
    n = n or rng.randint(3, 30)
    return [(cx + rad * math.cos(a), cy + rad * math.sin(a))
            for a, rad in ((2 * math.pi * i / n, r or rng.uniform(0.05, 9))
                           for i in range(n))]


def _region(rng):
    """One ``(outer, holes)`` for the test-point kernel: stars, C shapes
    (the vertex average falls in the notch), frames (it falls in the hole),
    slivers, tiny and degenerate loops."""
    t = rng.randrange(8)
    cx, cy = rng.uniform(-50, 50), rng.uniform(-50, 50)
    if t == 0:
        return _star(rng), []
    if t == 1:
        w, h, d = (rng.uniform(1, 9), rng.uniform(1, 9),
                   rng.uniform(0.01, 0.3))
        return [(cx, cy), (cx + w, cy), (cx + w, cy + d), (cx + d, cy + d),
                (cx + d, cy + h - d), (cx + w, cy + h - d), (cx + w, cy + h),
                (cx, cy + h)], []
    if t == 2:                                         # a frame
        w, d = rng.uniform(1, 9), rng.uniform(0.001, 0.4)
        outer = [(cx, cy), (cx + w, cy), (cx + w, cy + w), (cx, cy + w)]
        hole = [(cx + d, cy + d), (cx + d, cy + w - d),
                (cx + w - d, cy + w - d), (cx + w - d, cy + d)]
        return outer, [hole]
    if t == 3:                                         # holes everywhere
        w = rng.uniform(4, 9)
        outer = [(cx, cy), (cx + w, cy), (cx + w, cy + w), (cx, cy + w)]
        holes = []
        for _ in range(rng.randint(1, 4)):
            hx, hy = cx + rng.uniform(0, w - 1), cy + rng.uniform(0, w - 1)
            s = rng.uniform(0.1, 1)
            holes.append([(hx, hy), (hx, hy + s), (hx + s, hy + s),
                          (hx + s, hy)])
        return outer, holes
    if t == 4:                                         # a sliver
        w = rng.uniform(1, 9)
        return [(cx, cy), (cx + w, cy), (cx + w, cy + 1e-5), (cx, cy + 2e-5)], []
    if t == 5:                                         # on a grid: ties
        return [(rng.randint(-6, 6) * 0.5, rng.randint(-6, 6) * 0.5)
                for _ in range(rng.randint(2, 12))], []
    if t == 6:                                         # the hole covers it all
        w = rng.uniform(1, 9)
        outer = [(cx, cy), (cx + w, cy), (cx + w, cy + w), (cx, cy + w)]
        return outer, [list(reversed(outer))]
    return _star(rng, r=rng.uniform(1e-5, 1e-3)), []


# ---- _on_seg2 ----------------------------------------------------------------

def test_on_seg2_matches_python():
    mod = _module()
    rng = random.Random(7)
    rows = []
    for _ in range(20000):
        a = (rng.uniform(-9, 9), rng.uniform(-9, 9))
        b = rng.choice([a, (rng.uniform(-9, 9), rng.uniform(-9, 9)),
                        (a[0] + rng.uniform(-1e-4, 1e-4), a[1]),
                        (a[0], a[1] + rng.choice([1.0, 1000.0, 1e-9]))])
        t = rng.choice([0.0, 1.0, 0.5, rng.uniform(-0.2, 1.2),
                        -1e-5, 1 + 1e-5])
        off = rng.choice([0.0, 0.0, 5e-5, -5e-5, 4.999e-5, 5.001e-5, 1e-4,
                          1e-7, rng.uniform(-1e-4, 1e-4)])
        p = (a[0] + (b[0] - a[0]) * t + off,
             a[1] + (b[1] - a[1]) * t - off * rng.choice([0, 1, -1]))
        rows.append((*p, *a, *b))
    got = mod.outline_on_seg2(np.array(rows, dtype=np.float64))
    want = [_on_seg2((r[0], r[1]), (r[2], r[3]), (r[4], r[5])) for r in rows]
    assert got == want
    assert 2000 < sum(want) < 18000


def test_pairs_on_segs_matches_python(door):
    rng = random.Random(11)
    for _ in range(300):
        regions, keep = _grid_case(rng)
        pairs = [(lp[i], lp[(i + 1) % len(lp)])
                 for lp, _h in regions for i in range(len(lp))]
        assert _pairs_on_segs(pairs, keep) == _pairs_on_segs_py(pairs, keep)
    assert _pairs_on_segs([], [((0, 0), (1, 1))]) == []
    assert _pairs_on_segs([((0.0, 0.0), (1.0, 0.0))], []) == [False]
    plans, abstained, errors = _row(("outline", "outline_pairs_on_segs"))
    assert plans > 250 and errors == 0
    # Not numbers / not finite: the twin answers (or raises) as it always did.
    nan = [((math.nan, 0.0), (1.0, 0.0))]
    assert _pairs_on_segs(nan, nan) == _pairs_on_segs_py(nan, nan)


# ---- _union_outline ----------------------------------------------------------

def _outcome(fn, regions, keep):
    """What ``fn`` returns, with every point named by its place in the
    input (so equal coordinates are not enough: it must be the same tuple),
    or the exception it raises."""
    place = {}
    for outer, holes in regions:
        for loop in (outer, *holes):
            for p in loop:
                place.setdefault(id(p), len(place))
    try:
        got = fn(regions, keep)
    except Exception as exc:  # noqa: BLE001 — the twin's own, compared
        return type(exc).__name__
    return [([place[id(p)] for p in outer],
             [[place[id(p)] for p in h] for h in holes])
            for outer, holes in got]


@pytest.mark.parametrize("maker,seed,count,least", [
    (_grid_case, 1, 2500, 0.80),
    (_ring_case, 2, 800, 0.90),
    (_messy_case, 3, 2500, 0.10),
])
def test_union_outline_matches_python(door, maker, seed, count, least):
    rng = random.Random(seed)
    faces = holes = 0
    for k in range(count):
        regions, keep = maker(rng)
        keep = rng.choice([keep, keep, None, []]) if not keep else keep
        want = _outcome(_union_outline_py, regions, keep)
        got = _outcome(_union_outline, regions, keep)
        assert got == want, (maker.__name__, seed, k)
        if isinstance(want, list):
            faces += len(want)
            holes += sum(len(h) for _o, h in want)
    plans, abstained, errors = _row(UNION)
    assert errors == 0
    assert plans >= least * (plans + abstained), (plans, abstained)
    assert faces > count / 2
    if maker is _ring_case:
        assert holes > count / 2


def test_union_outline_hands_back_the_callers_points(door):
    a = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    b = [(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0)]
    (outer, holes), = _union_outline([(a, []), (b, [])])
    assert _row(UNION) == [1, 0, 0]
    # The 2×1 rectangle, through the seam's two ends as well.
    assert holes == [] and len(outer) == 6
    assert outer == _union_outline_py([(a, []), (b, [])])[0][0]
    ids = {id(p) for p in a} | {id(p) for p in b}
    assert all(id(p) in ids for p in outer)
    # A crease on the seam keeps the two faces.
    seam = [((1.0, -5.0), (1.0, 5.0))]
    assert len(_union_outline([(a, []), (b, [])], seam)) == 2
    assert (_union_outline([(a, []), (b, [])], seam)
            == _union_outline_py([(a, []), (b, [])], seam))


def test_union_outline_abstains_and_python_answers(door):
    sq = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    # Nothing to union, not numbers, not 2D, not finite, a generator.
    assert _union_outline([]) == []
    assert _union_outline([([], [])]) == []
    three = [tuple((*p, 0.0)) for p in sq]
    for fn in (_union_outline_py, _union_outline):
        with pytest.raises(ValueError):         # the twin's own: not (x, y)
            fn([(three, [])])
    assert _row(UNION) == [0, 0, 0]
    nan = [(math.nan, 0.0), (1.0, 0.0), (1.0, 1.0)]
    with pytest.raises(ValueError):
        _union_outline_py([(nan, [])])
    with pytest.raises(ValueError):
        _union_outline([(nan, [])])
    assert _row(UNION) == [0, 1, 0]
    assert (_union_outline((r for r in [(sq, [])]))
            == _union_outline_py([(sq, [])]))
    # A zero-length edge (two points under one key) abstains.
    dup = [sq[0], (0.0, 1e-6), *sq[1:]]
    before = _row(UNION)[1]
    assert _union_outline([(dup, [])]) == _union_outline_py([(dup, [])])
    assert _row(UNION)[1] == before + 1
    # Integers are numbers: Python's own conversion.
    ints = [(0, 0), (2, 0), (2, 2), (0, 2)]
    got = _union_outline([(ints, [])])
    assert got == _union_outline_py([(ints, [])])
    assert all(type(c) is int for p in got[0][0] for c in p)


def test_union_outline_tie_of_angles_abstains(door):
    # Two neighbours in exactly the same direction from a junction: the twin
    # orders them as its set happens to; the kernel does not guess.
    a = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)]
    b = [(0.0, 0.0), (0.0, -1.0), (1.0, -1.0), (1.0, 0.0)]
    regions = [(a, []), (b, [])]
    assert _union_outline(regions) == _union_outline_py(regions)
    assert _row(UNION) == [0, 1, 0]


def test_the_environment_turns_the_family_off(door, monkeypatch):
    sq = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    monkeypatch.setenv("INGETRAZO_TOPO", "-outline")
    assert _union_outline([(sq, [])]) == [(sq, [])]
    assert _region_test_points([(sq, [])]) is None
    assert _pairs_on_segs([(sq[0], sq[1])], [(sq[0], sq[1])]) == [True]
    assert topo_native.stats == {}
    monkeypatch.setenv("INGETRAZO_TOPO", "outline")
    assert _union_outline([(sq, [])]) == [(sq, [])]
    assert _row(UNION) == [1, 0, 0]


# ---- _region_test_point and the donors ---------------------------------------

def _hex(p):
    return (float(p[0]).hex(), float(p[1]).hex())


def _py_point(region):
    try:
        return _hex(_region_test_point_py(*region))
    except (IndexError, ZeroDivisionError) as exc:
        return type(exc).__name__


def test_region_test_points_match_python(door):
    rng = random.Random(5)
    regions = [_region(rng) for _ in range(6000)]
    one_by_one = 0
    for r in regions:
        got = _region_test_points([r])
        want = _py_point(r)
        if got is None:                 # abstained: Python raises, or may
            continue
        one_by_one += 1
        assert [_hex(p) for p in got] == [want]
        assert type(got[0]) is tuple and type(got[0][0]) is float
    assert one_by_one > 5500
    sound = [r for r in regions if _region_test_points([r]) is not None]
    for k in range(0, len(sound), 250):
        chunk = sound[k:k + 250]
        got = _region_test_points(chunk)
        assert [_hex(p) for p in got] == [_py_point(r) for r in chunk]
    # One region the kernel will not answer sends the whole lot to Python.
    assert _region_test_points(sound[:3] + [([(0.0, 0.0)], [])]) is None
    assert _region_test_points([]) is None
    assert _row(("outline", "outline_region_points"))[2] == 0


def test_region_test_point_paths_are_all_walked():
    # The fuzz above must reach the nudge and the scan, not only the
    # centroid: count them on the twin.
    rng = random.Random(5)
    from core.arrangement import _interior_point, _point_in_polygon
    plain = other = 0
    for _ in range(2000):
        outer, holes = _region(rng)
        if len(outer) < 3:
            continue
        p = _interior_point(outer)
        if _point_in_polygon(p, outer) and not any(
                _point_in_polygon(p, h) for h in holes):
            plain += 1
        else:
            other += 1
    assert plain > 300 and other > 300


def test_donors_match_python(door):
    from core.arrangement import _point_in_polygon
    rng = random.Random(9)
    asked = found = 0
    for _ in range(300):
        at, _step = _frame(rng)
        donors = []
        for _d in range(rng.randint(1, 8)):
            w, h = rng.randint(1, 4), rng.randint(1, 4)
            i, j = rng.randint(0, 6), rng.randint(0, 6)
            holes = ([list(reversed(_cell(at, i + 1, j + 1, w - 2, h - 2)))]
                     if w > 2 and h > 2 and rng.random() < 0.7 else [])
            donors.append((_cell(at, i, j, w, h), holes, {"n": _d}))
        faces = [(_cell(at, rng.randint(0, 8), rng.randint(0, 8),
                        rng.randint(1, 3), rng.randint(1, 3)), [])
                 for _f in range(rng.randint(1, 12))]
        got = cap_rebuild._donor_indices(faces, donors)
        assert got is not None
        want = []
        for outer, holes in faces:
            ip = _region_test_point_py(outer, holes)
            want.append(next(
                (k for k, (o, hs, _a) in enumerate(donors)
                 if _point_in_polygon(ip, o)
                 and not any(_point_in_polygon(ip, hh) for hh in hs)), -1))
        assert got == want
        asked += len(want)
        found += sum(1 for k in want if k >= 0)
    assert asked / 5 < found < asked


# ---- The whole way: a push beside a subdivided face ---------------------------

def _V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _print_of(mesh):
    def bits(p):
        return (float(p.x()).hex(), float(p.y()).hex(), float(p.z()).hex())
    return ([bits(v.position) for v in mesh.vertices],
            [(bits(e.a), bits(e.b)) for e in mesh.edges],
            [([bits(p) for p in f.vertices],
              [[bits(p) for p in h] for h in f.holes], f.interior,
              dict(f.attrs or {})) for f in mesh.faces])


def _subdivided_box(n, paint):
    from core.edits import build_add_edge, build_add_edges
    from core.history import AddFaceCommand, History
    from core.scene import Scene
    from tests.test_fuzz_engine import _push
    scene = Scene()
    hist = History(scene)
    p = [_V(0, 0), _V(6, 0), _V(6, 6), _V(0, 6)]
    hist.execute(build_add_edges(
        scene, [(p[i], p[(i + 1) % 4]) for i in range(4)],
        detect_faces=False, extra=[AddFaceCommand(list(p))]))
    base = scene.mesh.faces[0]
    assert _push(scene, hist, base, 3.0 if base.normal().z() > 0 else -3.0)
    step = 6.0 / n
    for k in range(1, n):
        hist.execute(build_add_edge(scene, _V(k * step, 0, 3),
                                    _V(k * step, 6, 3), detect_faces=True))
        hist.execute(build_add_edge(scene, _V(0, k * step, 3),
                                    _V(6, k * step, 3), detect_faces=True))
    tops = [f for f in scene.mesh.faces if f.normal().normalized().z() > 0.99]
    assert len(tops) == n * n
    if paint:
        for i, f in enumerate(tops):
            if i % 3:
                f.attrs = {"material": "m%d" % (i % 4)}
    side = max((f for f in scene.mesh.faces
                if f.normal().normalized().x() > 0.99), key=lambda f: f.area())
    return scene, hist, side


@pytest.mark.parametrize("paint", [False, True])
@pytest.mark.parametrize("dist", [1.0, -1.5])
def test_side_push_beside_a_subdivided_top(door, monkeypatch, paint, dist):
    from tests.test_fuzz_engine import _push
    prints = {}
    for mode in ("-outline", ""):
        monkeypatch.setenv("INGETRAZO_TOPO", mode)
        monkeypatch.setattr(topo_native, "stats", {})
        scene, hist, side = _subdivided_box(4, paint)
        topo_native.stats.clear()
        assert _push(scene, hist, side, dist)
        prints[mode] = _print_of(scene.mesh)
        ran = {k[1]: v for k, v in topo_native.stats.items()
               if k[0] == "outline"}
        if mode:
            assert ran == {}
        else:
            assert ran["outline_union"][0] > 0
            assert ran["outline_region_points"][0] > 0
            assert ran["outline_pairs_on_segs"][0] > 0
            assert all(v[2] == 0 for v in ran.values())
            if paint and dist < 0:      # the top's faces are replaced
                assert ran["outline_donors"][0] > 0
    assert prints["-outline"] == prints[""]
    tops = [f for f in scene.mesh.faces if f.normal().normalized().z() > 0.99]
    assert len(tops) == (16 if dist > 0 else 12)
    if paint:
        assert 0 < sum(1 for f in tops if f.attrs) < len(tops)
