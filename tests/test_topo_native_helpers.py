# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The helpers the Rust topological kernels share give Python's bits, and
the door (core/topo_native.py) shuts every kernel when they would not.

Parity is exact: float.hex() / .tobytes(), never a tolerance."""
from __future__ import annotations

import math
import random
import types

import numpy as np
import pytest

from core import _native, arrangement, topo_native


def _module():
    mod = _native.available()
    if mod is None or not hasattr(mod, "TOPO_API"):
        pytest.skip("native module with the topological helpers not built")
    return mod


def _arr(points):
    return np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 2)


def _bits(values) -> bytes:
    return np.array(values, dtype=np.float64).tobytes()


def _hexes(values):
    return [float(v).hex() for v in values]


# ---- Inputs ------------------------------------------------------------------

def _polygons(seed: int, count: int):
    """Random and degenerate loops: stars, grid-snapped walks (equal heights,
    collinear runs, repeated points), C and L shapes, slivers, tiny ones."""
    rng = random.Random(seed)
    out = []
    for k in range(count):
        kind = k % 8
        cx, cy = rng.uniform(-50, 50), rng.uniform(-50, 50)
        if kind == 0:       # a star: not convex, centroid usually inside
            n = rng.randint(3, 40)
            out.append([(cx + r * math.cos(a), cy + r * math.sin(a))
                        for a, r in ((2 * math.pi * i / n,
                                      rng.uniform(0.05, 9)) for i in range(n))])
        elif kind == 1:     # grid-snapped random walk: self-crossing, ties
            n = rng.randint(1, 14)
            out.append([(rng.randint(-6, 6) * 0.5, rng.randint(-6, 6) * 0.5)
                        for _ in range(n)])
        elif kind == 2:     # a C: the vertex average falls in the notch
            w, h, t = (rng.uniform(1, 9), rng.uniform(1, 9),
                       rng.uniform(0.01, 0.3))
            out.append([(cx, cy), (cx + w, cy), (cx + w, cy + t),
                        (cx + t, cy + t), (cx + t, cy + h - t),
                        (cx + w, cy + h - t), (cx + w, cy + h), (cx, cy + h)])
        elif kind == 3:     # an L, any start vertex, either winding
            w, h, t = rng.uniform(1, 9), rng.uniform(1, 9), rng.uniform(.01, .4)
            lp = [(cx, cy), (cx + w, cy), (cx + w, cy + t), (cx + t, cy + t),
                  (cx + t, cy + h), (cx, cy + h)]
            s = rng.randrange(len(lp))
            lp = lp[s:] + lp[:s]
            out.append(lp[::-1] if rng.random() < 0.5 else lp)
        elif kind == 4:     # a sliver thinner than the weld tolerance
            ln, th = rng.uniform(0.001, 30), rng.choice([0, 1e-9, 1e-5, 9e-5])
            a = rng.uniform(0, math.pi)
            ux, uy = math.cos(a), math.sin(a)
            out.append([(cx, cy), (cx + ln * ux, cy + ln * uy),
                        (cx + ln * ux - th * uy, cy + ln * uy + th * ux)])
        elif kind == 5:     # a circle's polygon at a rounded centre
            n = rng.choice([6, 12, 24, 96])
            r = rng.choice([0.0025, 0.3, 1.2, 250.0])
            out.append([(round(cx + r * math.cos(2 * math.pi * i / n), 6),
                         round(cy + r * math.sin(2 * math.pi * i / n), 6))
                        for i in range(n)])
        elif kind == 6:     # wild magnitudes
            n = rng.randint(2, 9)
            out.append([(rng.gauss(0, 1) * 10 ** rng.randint(-12, 12),
                         rng.gauss(0, 1) * 10 ** rng.randint(-12, 12))
                        for _ in range(n)])
        else:               # signed zeros and repeated points
            n = rng.randint(2, 8)
            vals = [0.0, -0.0, 1.0, -1.0, 0.5, 1e-9, -1e-9]
            out.append([(rng.choice(vals), rng.choice(vals)) for _ in range(n)])
    return out


def _probes_for(rng, poly, count):
    """Points to test against ``poly``: random, at vertex heights, on edges."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-9)
    pts = []
    for _ in range(count):
        t = rng.random()
        if t < 0.5:
            pts.append((rng.uniform(min(xs) - span * .2, max(xs) + span * .2),
                        rng.uniform(min(ys) - span * .2, max(ys) + span * .2)))
        elif t < 0.75:      # exactly at a vertex's height
            pts.append((rng.uniform(min(xs) - span, max(xs) + span),
                        rng.choice(ys)))
        elif t < 0.9:       # on an edge
            i = rng.randrange(len(poly))
            a, b = poly[i], poly[(i + 1) % len(poly)]
            s = rng.random()
            pts.append((a[0] + s * (b[0] - a[0]), a[1] + s * (b[1] - a[1])))
        else:
            pts.append(rng.choice(poly))
    return pts


# ---- Python's own arithmetic ---------------------------------------------------

def test_hypot_is_this_pythons_bit_for_bit():
    mod = _module()
    pairs, _sums, _rounds = topo_native.hard_values()
    rng = np.random.default_rng(1)
    more = rng.normal(size=(20000, 2)) * 10.0 ** rng.integers(-320, 308,
                                                              size=(20000, 2))
    small = rng.normal(size=(20000, 2)) * rng.choice([1e-4, 1.0, 50.0],
                                                     size=(20000, 1))
    rows = np.ascontiguousarray(np.concatenate([pairs, more, small]))
    assert len(rows) > 40000
    want = [math.hypot(x, y) for x, y in rows.tolist()]
    assert mod.topo_hypot(rows).tobytes() == _bits(want)


def test_hypot_of_three_is_this_pythons_bit_for_bit():
    mod = _module()
    rng = np.random.default_rng(2)
    rows = rng.normal(size=(20000, 3)) * 10.0 ** rng.integers(-320, 308,
                                                              size=(20000, 3))
    rows[::7, 1] = 0.0
    rows[::11] = np.abs(rows[::11, :1])
    rows = np.ascontiguousarray(rows)
    want = [math.hypot(*r) for r in rows.tolist()]
    assert mod.topo_hypot3(rows).tobytes() == _bits(want)


def test_atan2_is_this_pythons_bit_for_bit():
    mod = _module()
    pairs, _sums, _rounds = topo_native.hard_values()
    rng = np.random.default_rng(3)
    more = rng.normal(size=(30000, 2)) * rng.choice(
        [1e-300, 1e-9, 1e-4, 1.0, 1e3, 1e300], size=(30000, 2))
    # Directions a drawing is full of: axes, diagonals, 15° steps.
    ang = np.deg2rad(rng.integers(0, 24, size=10000) * 15.0)
    r = rng.choice([0.3, 0.5, 1.0, 2.5], size=10000)
    steps = np.stack([r * np.sin(ang), r * np.cos(ang)], axis=1)
    rows = np.ascontiguousarray(np.concatenate([pairs, more, steps]))
    want = [math.atan2(y, x) for y, x in rows.tolist()]
    assert mod.topo_atan2(rows).tobytes() == _bits(want)


def test_sum_is_this_pythons_bit_for_bit():
    mod = _module()
    _pairs, sums, _rounds = topo_native.hard_values()
    rng = np.random.default_rng(4)
    for _ in range(3000):
        n = int(rng.integers(0, 60))
        v = rng.normal(size=n) * 10.0 ** rng.integers(-20, 20, size=n)
        if n and rng.random() < 0.5:        # heavy cancellation
            v = np.concatenate([v, -v[rng.permutation(n)]])
        sums.append(v)
    assert len(sums) > 3000
    got = [mod.topo_sum(np.ascontiguousarray(v)) for v in sums]
    want = [float(sum(v.tolist())) for v in sums]
    assert _hexes(got) == _hexes(want)


def test_round_is_this_pythons():
    mod = _module()
    _pairs, _sums, rounds = topo_native.hard_values()
    rng = np.random.default_rng(5)
    keys = rng.normal(size=20000) * rng.choice([1.0, 30.0], size=20000) / 1e-4
    values = np.ascontiguousarray(np.concatenate([rounds, keys]))
    assert mod.topo_round(values) == [round(x) for x in values.tolist()]
    # Past 64 bits (or not a number) the helper abstains.
    assert mod.topo_round(np.array([1e19, -1e19, math.inf, math.nan])) \
        == [None] * 4


def test_tolerances_are_arrangements():
    mod = _module()
    assert tuple(mod.TOPO_CONSTANTS) == (arrangement._TOL, arrangement._EPS,
                                         arrangement._ON_SEG)


# ---- core/arrangement.py helpers ---------------------------------------------

def test_point_in_polygon_matches():
    mod = _module()
    rng = random.Random(6)
    total = 0
    for poly in _polygons(60, 1200):
        pts = _probes_for(rng, poly, 12)
        got = mod.topo_point_in_polygon(_arr(pts), _arr(poly))
        want = [arrangement._point_in_polygon(p, poly) for p in pts]
        assert got == want, poly
        total += len(pts)
    assert total > 10000
    assert mod.topo_point_in_polygon(_arr([(0, 0)]), _arr([])) == [False]
    # Heights so close that the 1e-30 in the divisor decides the answer.
    decided = 0
    for poly in _polygons(61, 400):
        flat = [(x, y * 1e-31) for x, y in poly]
        pts = _probes_for(rng, flat, 12)
        got = mod.topo_point_in_polygon(_arr(pts), _arr(flat))
        assert got == [arrangement._point_in_polygon(p, flat) for p in pts]
        decided += got != [arrangement._point_in_polygon(
            (x, y * 1e31), poly) for x, y in pts]
    assert decided > 20


def test_signed_area_and_area_floor_match():
    mod = _module()
    polys = _polygons(7, 4000) + [[]]
    got_area = [mod.topo_signed_area(_arr(p)) for p in polys]
    got_floor = [mod.topo_area_floor(_arr(p)) for p in polys]
    assert _hexes(got_area) == _hexes(arrangement._signed_area(p)
                                      for p in polys)
    assert _hexes(got_floor) == _hexes(arrangement._area_floor(p)
                                       for p in polys)
    # Not every loop sits on the cap: the perimeter does reach the result.
    assert sum(1 for f in got_floor if f < arrangement._TOL) > 300


def test_interior_point_matches():
    mod = _module()
    polys = [p for p in _polygons(8, 4000) if len(p) >= 2]
    got = [mod.topo_interior_point(_arr(p)) for p in polys]
    want = [arrangement._interior_point(p) for p in polys]
    assert [_hexes(g) for g in got] == [_hexes(w) for w in want]
    # The three ways out of _interior_point were all taken.
    inside = sum(1 for p in polys if arrangement._point_in_polygon(
        (sum(q[0] for q in p) / len(p), sum(q[1] for q in p) / len(p)), p))
    assert 0 < inside < len(polys)
    with pytest.raises(ValueError):
        mod.topo_interior_point(_arr([(0.0, 0.0)]))
    with pytest.raises(ValueError):
        mod.topo_interior_point(_arr([(0.0, 0.0), (1.0, math.nan), (1., 1.)]))


def test_scan_interior_point_matches_with_holes():
    mod = _module()
    rng = random.Random(9)
    polys = _polygons(9, 3000)
    found = 0
    for k, outer in enumerate(polys):
        holes = []
        if k % 3 == 0:      # holes: scaled copies and strangers
            cx = sum(p[0] for p in outer) / len(outer)
            cy = sum(p[1] for p in outer) / len(outer)
            s = rng.uniform(0.1, 0.8)
            holes.append([(cx + (x - cx) * s, cy + (y - cy) * s)
                          for x, y in outer])
            if k % 6 == 0:
                holes.append(polys[(k + 1) % len(polys)])
        got = mod.topo_scan_interior_point(_arr(outer),
                                           [_arr(h) for h in holes])
        want = arrangement.scan_interior_point(outer, holes)
        assert (got is None) == (want is None), outer
        if want is not None:
            found += 1
            assert _hexes(got) == _hexes(want), (outer, holes)
    assert found > 1500
    assert mod.topo_scan_interior_point(_arr([])) is None


# ---- The door ------------------------------------------------------------------

class _Fake(types.SimpleNamespace):
    """A stand-in for the compiled module: the real helpers, one swapped."""


def _fake(mod, **swap):
    names = ("TOPO_API", "TOPO_CONSTANTS", "topo_hypot", "topo_atan2",
             "topo_sum", "topo_round")
    fake = _Fake(**{n: getattr(mod, n) for n in names})
    fake.arrange_demo = lambda x: None if x is None else ("plan", x)
    for name, value in swap.items():
        setattr(fake, name, value)
    return fake


@pytest.fixture
def door(monkeypatch):
    """Put a module behind the door (``native`` is fixed per session)."""
    def put(mod):
        monkeypatch.setattr(_native, "native", mod, raising=False)
        monkeypatch.setattr(topo_native, "_probed", None)
        monkeypatch.setattr(topo_native, "stats", {})
        monkeypatch.setattr(topo_native, "_logged_errors", set())
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.delenv("INGETRAZO_TOPO_STRICT", raising=False)
    return put


def test_the_real_module_passes_the_probes(door):
    mod = _module()
    door(mod)
    assert topo_native.failure() is None
    assert all(topo_native.enabled(f) for f in topo_native.FAMILIES)
    assert topo_native.kernel("arrange", "topo_hypot") is mod.topo_hypot
    assert topo_native.kernel("arrange", "not_written_yet") is None


def test_without_the_engine_everything_is_python(door):
    door(None)
    assert topo_native.failure() is None
    assert not topo_native.enabled("arrange")
    assert topo_native.kernel("arrange", "topo_hypot") is None
    assert topo_native.call("arrange", "arrange_demo", 1) is None
    assert topo_native.stats == {}


def _libm_hypot(xy):
    # What a naive port does: sqrt(x² + y²).
    a = np.asarray(xy)
    with np.errstate(over="ignore", invalid="ignore"):
        return np.sqrt(a[:, 0] ** 2 + a[:, 1] ** 2)


def _plain_sum(v):
    total = 0.0
    for x in np.asarray(v).tolist():
        total += x
    return total


@pytest.mark.parametrize("swap, word", [
    ({"topo_hypot": _libm_hypot}, "hypot"),
    ({"topo_atan2": lambda yx: np.arctan2(yx[:, 0], yx[:, 1]) + 1e-16},
     "atan2"),
    ({"topo_sum": _plain_sum}, "sum"),
    ({"topo_round": lambda v: [math.floor(x + 0.5) if math.isfinite(x)
                               and abs(x) < 9e18 else None
                               for x in np.asarray(v).tolist()]}, "round"),
    ({"TOPO_CONSTANTS": (1e-4, 1e-7, 1e-5)}, "tolerances"),
    ({"TOPO_API": 0}, "TOPO_API"),
    ({"topo_hypot": lambda xy: 1 / 0}, "probe failed"),
])
def test_a_failed_probe_turns_every_kernel_off(door, caplog, swap, word):
    mod = _module()
    door(_fake(mod, **swap))
    with caplog.at_level("WARNING", logger="core.topo_native"):
        reason = topo_native.failure()
    assert reason is not None and word in reason
    assert any("kernels off" in r.getMessage() for r in caplog.records)
    for family in topo_native.FAMILIES:
        assert not topo_native.enabled(family)
    assert topo_native.kernel("arrange", "arrange_demo") is None
    assert topo_native.call("arrange", "arrange_demo", 1) is None
    # Asked once per module, logged once.
    caplog.clear()
    assert topo_native.failure() == reason
    assert not caplog.records


def test_an_old_module_without_the_helpers_is_python(door):
    door(types.SimpleNamespace(earcut=lambda *a: None))
    assert "TOPO_API" in topo_native.failure()
    assert topo_native.kernel("arrange", "earcut") is None


def test_the_environment_turns_families_off(door, monkeypatch):
    door(_fake(_module()))
    on = lambda: [f for f in topo_native.FAMILIES if topo_native.enabled(f)]
    assert on() == list(topo_native.FAMILIES)
    monkeypatch.setenv("INGETRAZO_TOPO", "0")
    assert on() == []
    assert topo_native.call("arrange", "arrange_demo", 1) is None
    monkeypatch.setenv("INGETRAZO_TOPO", "arrange, cycles")
    assert on() == ["arrange", "cycles"]
    monkeypatch.setenv("INGETRAZO_TOPO", "-outline")
    assert on() == ["arrange", "cycles", "facesplit", "orient", "meshmirror"]
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")     # its short name
    assert on() == ["arrange", "outline", "cycles", "facesplit", "orient"]
    monkeypatch.setenv("INGETRAZO_TOPO", "mirror")
    assert on() == ["meshmirror"]
    monkeypatch.setenv("INGETRAZO_TOPO", "")
    assert on() == list(topo_native.FAMILIES)


def test_call_returns_the_plan_or_none_and_counts(door, caplog, monkeypatch):
    def boom(_x):
        raise RuntimeError("kernel bug")
    door(_fake(_module(), arrange_boom=boom))
    assert topo_native.call("arrange", "arrange_demo", 7) == ("plan", 7)
    assert topo_native.call("arrange", "arrange_demo", None) is None  # abstains
    assert topo_native.call("arrange", "arrange_missing", 7) is None
    with caplog.at_level("ERROR", logger="core.topo_native"):
        assert topo_native.call("arrange", "arrange_boom", 7) is None
        assert topo_native.call("arrange", "arrange_boom", 7) is None
    assert len(caplog.records) == 1          # logged once per kernel
    assert topo_native.stats == {("arrange", "arrange_demo"): [1, 1, 0],
                                 ("arrange", "arrange_boom"): [0, 0, 2]}
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    with pytest.raises(RuntimeError):
        topo_native.call("arrange", "arrange_boom", 7)


def test_the_families_are_registered_in_the_module():
    """lib.rs registers one file per family: their sources are there."""
    from pathlib import Path
    src = Path(__file__).parent.parent / "rust" / "ingetrazo_core" / "src"
    lib = (src / "lib.rs").read_text(encoding="utf-8")
    for family in ("plane2d", *topo_native.FAMILIES):
        assert (src / f"{family}.rs").exists()
        assert f"mod {family};" in lib and f"{family}::register(m)?;" in lib
