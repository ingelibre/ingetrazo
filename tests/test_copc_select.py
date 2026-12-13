# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Which COPC nodes a view needs (``CopcReader.select_nodes``, rust/
ingetrazo_core/src/copc.rs, #1920), seen from Python: the conventions the
caller must keep (a ROW-major ``mvp`` of the cloud's LOCAL frame, local =
file coordinates − survey offset; cut planes kept where ``n·p + d >= 0``, the
section cut's convention), every point in view in a picked node,
the root first and parents before their children, the point budget and the
minimum spacing, the nodes around the eye first, NaN refused; and
``decode_many(errors="return")``, a damaged node's error in its own slot.

Each test writes the COPC file it reads with the module's test writer
(``_copc_write_fixture``). Skipped when the module is not built."""
from __future__ import annotations

import math

import numpy as np
import pytest

from core import _native

SCALE = (0.001, 0.001, 0.001)
SIZE = (800.0, 600.0)
ASPECT = SIZE[0] / SIZE[1]


# ---- The section cut's convention, as the app keeps it (#1925) ---------------
# Here, not imported from georef.pointcloud: the module and these tests stand
# without the cut (this PR is independent of #1925).

def _local_planes(planes, xform):
    """World cut planes ``(k, 4)`` in the cloud's own frame: the row ``P @ M``
    tested against a stored point gives ``P`` tested against the placed one."""
    return (np.asarray(planes, dtype=np.float64).reshape(-1, 4)
            @ np.asarray(xform, dtype=np.float64))


def _kept_by_planes(points, planes, tol=1e-6):
    """The points on the kept side (``n·p + d >= -tol``) of every plane."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    rows = np.asarray(planes, dtype=np.float64).reshape(-1, 4)
    return (pts @ rows[:, :3].T + rows[:, 3] >= -tol).all(axis=1)


@pytest.fixture
def mod():
    m = _native.available()
    if m is None or not hasattr(getattr(m, "CopcReader", None), "select_nodes"):
        pytest.skip("native module with the COPC node selection not built")
    return m


# ---- Matrices, row-major as Viewport._np_mvp ---------------------------------

def _perspective(fovy, aspect, near, far):
    """``QMatrix4x4.perspective``."""
    f = 1.0 / math.tan(math.radians(fovy) / 2.0)
    return np.array([[f / aspect, 0, 0, 0], [0, f, 0, 0],
                     [0, 0, (far + near) / (near - far),
                      2 * far * near / (near - far)],
                     [0, 0, -1, 0]], dtype=np.float64)


def _ortho(left, right, bottom, top, near, far):
    """``QMatrix4x4.ortho``."""
    return np.array([[2 / (right - left), 0, 0, -(right + left) / (right - left)],
                     [0, 2 / (top - bottom), 0, -(top + bottom) / (top - bottom)],
                     [0, 0, -2 / (far - near), -(far + near) / (far - near)],
                     [0, 0, 0, 1]], dtype=np.float64)


def _look_at(eye, at, up=(0.0, 0.0, 1.0)):
    """``QMatrix4x4.lookAt``."""
    eye = np.asarray(eye, np.float64)
    f = np.asarray(at, np.float64) - eye
    f /= np.linalg.norm(f)
    s = np.cross(f, up)
    s /= np.linalg.norm(s)
    u = np.cross(s, f)
    return np.array([[*s, -s @ eye], [*u, -u @ eye], [*-f, f @ eye],
                     [0, 0, 0, 1]], dtype=np.float64)


def _placement(angle_deg, scale, move):
    """A cloud's ``xform``: turned about z, scaled, moved."""
    c, s = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    m = np.diag([scale, scale, scale, 1.0])
    m[:2, :2] = np.array([[c, -s], [s, c]]) * scale
    m[:3, 3] = move
    return m


def _slanted():
    """Looking down at one corner of the test scan."""
    return _perspective(45.0, ASPECT, 0.5, 1000.0) @ _look_at(
        (10.0, 10.0, 40.0), (25.0, 25.0, 5.0))


def _top(width=120.0, centre=(50.0, 50.0), height=500.0):
    """From straight above, ``width`` metres across the 800 pixels."""
    h = width / 2.0
    return _ortho(-h, h, -h / ASPECT, h / ASPECT, 1.0, 2000.0) @ _look_at(
        (*centre, height), (*centre, 0.0), up=(0.0, 1.0, 0.0))


def _cube_corners(info, key, survey=(0.0, 0.0, 0.0)):
    """Node ``key``'s cube from the COPC info alone, its 8 corners (8, 3)
    in the local frame."""
    level, *cell = key
    edge = 2 * info["halfsize"] / 2.0 ** level
    lo = np.asarray(info["center"]) - info["halfsize"] - np.asarray(survey)
    bits = np.array([[(b >> a) & 1 for a in range(3)] for b in range(8)])
    return lo + (np.asarray(cell) + bits) * edge


# ---- The test scan -----------------------------------------------------------

def _cloud(n=20_000, seed=43, origin=(0.0, 0.0, 0.0), size=100.0, levels=4):
    rng = np.random.default_rng(seed)
    return {"xyz": np.asarray(origin) + rng.random((n, 3)) * (size, size, size / 4),
            "levels": rng.integers(0, levels + 1, n).astype(np.int32)}


def _scan(mod, path, cloud=None, offset=(0.0, 0.0, 0.0), **kw):
    """Write and open it: ``(reader, cloud, point indices of each node row)``."""
    cloud = _cloud() if cloud is None else cloud
    nodes = mod._copc_write_fixture(str(path), cloud["xyz"], cloud["levels"],
                                    offset=offset, **kw)
    rows = [np.asarray(idx, dtype=np.int64) for _, idx in nodes]
    return mod.CopcReader(path), cloud, rows


def _local(cloud, offset, survey):
    """Where ``decode`` puts the points (float64): ``raw * scale + offset -
    survey``, Rust's round (half away from zero) for the writer's raw."""
    v = (cloud["xyz"] - np.asarray(offset)) / np.asarray(SCALE)
    raw = np.sign(v) * np.floor(np.abs(v) + 0.5)
    return raw * np.asarray(SCALE) + np.asarray(offset) - np.asarray(survey)


def _shown(mvp, local, planes=None):
    """The points well inside the clip volume, and kept by the planes."""
    clip = local @ mvp[:, :3].T + mvp[:, 3]
    w = clip[:, 3]
    ok = (w > 0) & (np.abs(clip[:, :3]) <= 0.999 * w[:, None]).all(axis=1)
    if planes is not None:
        ok &= _kept_by_planes(local, planes, tol=-1e-6)
    return ok


def _every_shown_point_picked(rows, picked, shown):
    """Every node with a point ``shown`` is picked; how many points that is."""
    got = set(picked.tolist())
    for i, idx in enumerate(rows):
        if shown[idx].any():
            assert i in got, f"node {i} shows {int(shown[idx].sum())} points"
    return int(shown.sum())


def _well_formed(r, picked, spacing, budget=None, min_px=0.0):
    """Rows of hierarchy(), int64 and float32; the root first when it holds
    points; no empty node, none twice; every ancestor with points before
    its child; spacings never growing, and not under the minimum past the
    root; the budget kept (the root counted)."""
    keys, _, _, counts = r.hierarchy()
    assert picked.dtype == np.int64 and spacing.dtype == np.float32
    assert picked.shape == spacing.shape and picked.ndim == 1
    assert len(set(picked.tolist())) == len(picked)
    assert (counts[picked] > 0).all()
    row = {tuple(k): i for i, k in enumerate(keys.tolist())}
    at = {int(i): k for k, i in enumerate(picked)}
    root = int(counts[0]) if tuple(keys[0]) == (0, 0, 0, 0) else 0
    if root:
        assert picked[0] == 0
    for k, i in enumerate(picked.tolist()):
        level, x, y, z = keys[i].tolist()
        while level > 0:
            level, x, y, z = level - 1, x >> 1, y >> 1, z >> 1
            j = row.get((level, x, y, z))
            if j is not None and counts[j] > 0:
                assert at.get(j, len(picked)) < k, (keys[i], (level, x, y, z))
    assert not np.isnan(spacing).any()
    assert (spacing[1:] <= spacing[:-1]).all()        # inf, inf: no NaN
    assert (spacing[1:] >= np.float32(min_px) * (1 - 1e-6)).all()
    if budget is not None:
        assert counts[picked].sum() <= max(budget, root)


# ---- select_nodes --------------------------------------------------------------

def test_every_point_in_view_is_in_a_picked_node(mod, tmp_path):
    r, cloud, rows = _scan(mod, tmp_path / "view.copc.laz")
    local = _local(cloud, (0, 0, 0), (0, 0, 0))
    m = _slanted()
    picked, spacing = r.select_nodes(m, *SIZE, min_spacing_px=0.0,
                                     point_budget=10**12)
    _well_formed(r, picked, spacing)
    assert _every_shown_point_picked(rows, picked, _shown(m, local)) > 1000
    with_points = int((r.hierarchy()[3] > 0).sum())
    assert len(picked) < with_points / 2      # the rest is out of view
    # Looking away: the root alone, always there.
    away = _perspective(45.0, ASPECT, 0.5, 1000.0) @ _look_at(
        (10.0, 10.0, 40.0), (-50.0, -50.0, 60.0))
    assert r.select_nodes(away, *SIZE)[0].tolist() == [0]


def test_root_first_parents_before_children_in_any_view(mod, tmp_path):
    r, cloud, rows = _scan(mod, tmp_path / "order.copc.laz")
    local = _local(cloud, (0, 0, 0), (0, 0, 0))
    rng = np.random.default_rng(5)
    for _ in range(25):
        eye = rng.random(3) * (160.0, 160.0, 80.0) - (30.0, 30.0, -1.0)
        at = rng.random(3) * (100.0, 100.0, 25.0)
        fov = 30 + 60 * rng.random()
        m = _perspective(fov, ASPECT, 0.2, 800.0) @ _look_at(eye, at)
        budget = int(rng.choice([10**12, 2000, 6000]))
        min_px = float(rng.choice([0.0, 1.0, 2.0, 5.0]))
        picked, spacing = r.select_nodes(m, *SIZE, point_budget=budget,
                                         min_spacing_px=min_px)
        _well_formed(r, picked, spacing, budget, min_px)
        if budget == 10**12 and min_px == 0.0:
            _every_shown_point_picked(rows, picked, _shown(m, local))


def test_mvp_is_row_major_a_4x4_array_or_16_numbers(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "rows.copc.laz")
    m = _slanted()
    want = r.select_nodes(m, *SIZE, min_spacing_px=1.0)
    for same in (m.ravel().tolist(), tuple(m.ravel()), np.asfortranarray(m),
                 m.ravel(), [list(row) for row in m]):
        got = r.select_nodes(same, *SIZE, min_spacing_px=1.0)
        assert np.array_equal(got[0], want[0]) and np.array_equal(got[1], want[1])
    # QMatrix4x4.data() order (column-major) is another matrix: wrong nodes.
    wrong = r.select_nodes(m.ravel(order="F").tolist(), *SIZE, min_spacing_px=1.0)
    assert not np.array_equal(wrong[0], want[0])


def test_ortho_spacing_ignores_depth_perspective_falls_off(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "ortho.copc.laz")
    keys, _, _, counts = r.hierarchy()
    spacing0 = r.info["spacing"]
    picked, spacing = r.select_nodes(_top(), *SIZE, min_spacing_px=0.0)
    _well_formed(r, picked, spacing)
    assert len(picked) == int((counts > 0).sum())
    # (spacing / 2**level) · 0.5·max(width·|row 0|, height·|row 1|) / w, w = 1
    m = _top()
    k = 0.5 * max(SIZE[0] * np.linalg.norm(m[0, :3]),
                  SIZE[1] * np.linalg.norm(m[1, :3]))
    want = spacing0 / 2.0 ** keys[picked, 0] * k
    assert np.allclose(spacing, want, rtol=1e-6)
    # The orthographic camera twice as high: the same.
    again = r.select_nodes(_top(height=1000.0), *SIZE, min_spacing_px=0.0)
    assert np.array_equal(again[0], picked) and np.array_equal(again[1], spacing)

    def from_(d):
        return _perspective(60.0, ASPECT, 1.0, 2000.0) @ _look_at(
            (50.0, 50.0 - d, d / 2), (50.0, 50.0, 0.0))

    near = r.select_nodes(from_(60.0), *SIZE)
    far = r.select_nodes(from_(400.0), *SIZE)
    _well_formed(r, *near, min_px=2.0)
    assert len(far[0]) < len(near[0])
    assert far[1][0] < near[1][0]           # the root: smaller from afar


def test_point_budget_keeps_the_first_nodes_and_always_the_root(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "budget.copc.laz")
    counts = r.hierarchy()[3]
    m = _slanted()
    every, _ = r.select_nodes(m, *SIZE, point_budget=10**12, min_spacing_px=0.0)
    root, total = int(counts[0]), int(counts[every].sum())
    assert root > 0 and total > root + 5000
    for budget in (root, root + 700, root + 3000, total // 2, total):
        picked, spacing = r.select_nodes(m, *SIZE, point_budget=budget,
                                         min_spacing_px=0.0)
        _well_formed(r, picked, spacing, budget)
        assert np.array_equal(picked, every[:len(picked)])
        if len(picked) < len(every):            # the next would not fit
            assert counts[picked].sum() + counts[every[len(picked)]] > budget
    for budget in (0, 1, root - 1):
        assert r.select_nodes(m, *SIZE, point_budget=budget)[0].tolist() == [0]
    # The default: three million.
    assert np.array_equal(r.select_nodes(m, *SIZE)[0],
                          r.select_nodes(m, *SIZE, point_budget=3_000_000,
                                         min_spacing_px=2.0)[0])


def test_min_spacing_stops_refining(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "spacing.copc.laz")
    m = _slanted()
    every, all_px = r.select_nodes(m, *SIZE, min_spacing_px=0.0)
    last = len(every)
    for min_px in (0.5, 1.0, 2.0, 4.0, 8.0, 30.0):
        picked, spacing = r.select_nodes(m, *SIZE, min_spacing_px=min_px)
        _well_formed(r, picked, spacing, min_px=min_px)
        assert np.array_equal(picked, every[:len(picked)])
        if len(picked) < len(every):
            assert all_px[len(picked)] < min_px * (1 + 1e-6)
        assert len(picked) <= last
        last = len(picked)
    assert last < len(every) / 4
    assert r.select_nodes(m, *SIZE, min_spacing_px=1e9)[0].tolist() == [0]


def test_placement_survey_offset_and_cut_planes(mod, tmp_path):
    # A UTM scan taken to local metres by the survey offset, then placed
    # by its xform; cut by a world plane taken into the local frame by
    # _local_planes, the points it keeps those _kept_by_planes keeps.
    origin = (512_345.0, 4_512_345.0, 812.0)
    header_offset = (500_000.0, 4_500_000.0, 0.0)
    r, cloud, rows = _scan(mod, tmp_path / "utm.copc.laz",
                           _cloud(seed=47, origin=origin), offset=header_offset)
    local = _local(cloud, header_offset, origin)
    xform = _placement(30.0, 2.0, (1000.0, 0.0, 0.0))
    target = (xform @ [50.0, 50.0, 10.0, 1.0])[:3]
    pv = _perspective(50.0, ASPECT, 1.0, 5000.0) @ _look_at(
        target - (120.0, 160.0, 0.0) + (0.0, 0.0, 80.0), target)
    m = pv @ xform
    kw = dict(survey_offset=origin, min_spacing_px=0.0, point_budget=10**12)
    picked, spacing = r.select_nodes(m, *SIZE, **kw)
    _well_formed(r, picked, spacing)
    assert _every_shown_point_picked(rows, picked, _shown(m, local)) > 2000
    # Without the placement the camera sees empty ground; without the
    # survey offset the points are 4 500 km away.
    assert r.select_nodes(pv, *SIZE, **kw)[0].tolist() == [0]
    assert r.select_nodes(m, *SIZE, min_spacing_px=0.0)[0].tolist() == [0]

    world = np.array([[0.0, -1.0, 0.0, target[1]]])     # kept: world y <= target's
    planes = _local_planes(world, xform)
    cut, cut_px = r.select_nodes(m, *SIZE, planes=planes, **kw)
    _well_formed(r, cut, cut_px)
    shown = _shown(m, local, planes)
    assert _every_shown_point_picked(rows, cut, shown) > 500
    assert len(cut) < len(picked)
    # No picked node (the root aside) lies wholly on the hidden side: some
    # corner of its cube is kept.
    keys = r.hierarchy()[0]
    for i in cut[1:]:
        corners = _cube_corners(r.info, keys[i].tolist(), origin)
        assert _kept_by_planes(corners, planes).any(), keys[i]
    # One plane as a flat 4-list, none as an empty array.
    one = r.select_nodes(m, *SIZE, planes=planes[0].tolist(), **kw)
    assert np.array_equal(one[0], cut)
    none = r.select_nodes(m, *SIZE, planes=np.zeros((0, 4)), **kw)
    assert np.array_equal(none[0], picked)


def test_the_nodes_around_the_eye_come_first(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "eye.copc.laz")
    keys, _, _, counts = r.hierarchy()
    info = r.info
    lo = np.asarray(info["center"]) - info["halfsize"]
    # The eye in the middle of a deepest node with points, looking east.
    deep = np.flatnonzero((keys[:, 0] == 4) & (counts > 0))
    edge = 2 * info["halfsize"] / 16
    mids = lo + (keys[deep, 1:] + 0.5) * edge
    mids[:, 2] = np.clip(mids[:, 2], 1.0, 24.0)      # inside the scan's 25 m
    eye = mids[np.argmin(np.linalg.norm(mids - (37.0, 52.0, 9.0), axis=1))]
    m = _perspective(60.0, ASPECT, 0.1, 500.0) @ _look_at(
        eye, eye + (100.0, 0.0, 0.0))
    picked, spacing = r.select_nodes(m, *SIZE)
    _well_formed(r, picked, spacing, min_px=2.0)
    cells = np.floor((eye - lo) / (2 * info["halfsize"])
                     * 2.0 ** keys[:, :1]).astype(int)
    around = np.flatnonzero((cells == keys[:, 1:]).all(axis=1) & (counts > 0))
    assert keys[around, 0].tolist() == [0, 1, 2, 3, 4]
    assert np.isfinite(spacing).any()
    finite = int(np.argmax(np.isfinite(spacing)))
    assert finite >= len(around) and np.isinf(spacing[:finite]).all()
    assert set(around.tolist()) <= set(picked[:finite].tolist())


def test_nan_infinity_and_wrong_shapes_are_value_errors(mod, tmp_path):
    r, _, _ = _scan(mod, tmp_path / "nan.copc.laz", _cloud(3000))
    m = _slanted()
    nan = m.copy()
    nan[1, 1] = np.nan
    inf = m.copy()
    inf[3, 3] = np.inf
    for args, kw in [((nan, *SIZE), {}), ((inf, *SIZE), {}),
                     ((m, np.nan, 600.0), {}), ((m, 800.0, np.inf), {}),
                     ((m, -1.0, 600.0), {}),
                     ((m, *SIZE), {"survey_offset": (0.0, np.nan, 0.0)}),
                     ((m, *SIZE), {"planes": [[0.0, 0.0, np.inf, 0.0]]}),
                     ((m, *SIZE), {"min_spacing_px": np.nan}),
                     ((m, *SIZE), {"min_spacing_px": -1.0}),
                     ((m, *SIZE), {"point_budget": -1}),
                     ((m[:3], *SIZE), {}), ((m.ravel()[:15], *SIZE), {}),
                     ((m, *SIZE), {"planes": np.zeros((2, 3))}),
                     ((m, *SIZE), {"planes": [1.0, 2.0, 3.0]})]:
        with pytest.raises(ValueError):
            r.select_nodes(*args, **kw)
    with pytest.raises(TypeError):
        r.select_nodes(m, *SIZE, (0.0, 0.0, 0.0))   # survey_offset: keyword only
    # A view of no pixels is no error: the root alone.
    assert r.select_nodes(m, 0, 0)[0].tolist() == [0]


def test_empty_nodes_are_walked_through_not_returned(mod, tmp_path):
    cloud = _cloud(4000, seed=59, size=10.0, levels=2)
    cloud["levels"][:] = 2           # the root and level 1 hold no points
    r, _, _ = _scan(mod, tmp_path / "empty.copc.laz", cloud,
                    empty_nodes=[(3, 7, 7, 7)], page_levels=[1])
    keys, _, _, counts = r.hierarchy()
    assert counts[0] == 0
    m = _top(16.0, centre=(5.0, 5.0))
    picked, spacing = r.select_nodes(m, *SIZE, min_spacing_px=0.0)
    _well_formed(r, picked, spacing)
    level2 = np.flatnonzero((keys[:, 0] == 2) & (counts > 0))
    assert set(picked.tolist()) == set(level2.tolist())
    # No root with points, so none that always comes.
    assert len(r.select_nodes(m, *SIZE, point_budget=0)[0]) == 0


def test_index_pages_inside_pages_pick_the_same(mod, tmp_path):
    cloud = _cloud(seed=53)
    m = _slanted()
    picks = []
    for k, levels in enumerate(([], [1], [1, 2, 3])):
        r, _, _ = _scan(mod, tmp_path / f"pages{k}.copc.laz", cloud,
                        page_levels=levels)
        picks.append((r.info["hierarchy_pages"],
                      r.select_nodes(m, *SIZE, min_spacing_px=1.0)))
    assert picks[0][0] == 1 < picks[1][0] < picks[2][0]
    for _, (nodes, px) in picks[1:]:
        assert np.array_equal(nodes, picks[0][1][0])
        assert np.array_equal(px, picks[0][1][1])


# ---- decode_many(errors=...) -------------------------------------------------

def test_decode_many_can_return_a_damaged_nodes_error_in_its_slot(mod, tmp_path):
    rng = np.random.default_rng(17)
    cloud = {"xyz": rng.random((4000, 3)) * (30.0, 30.0, 7.5),
             "levels": rng.integers(0, 3, 4000).astype(np.int32)}
    path = tmp_path / "good.copc.laz"
    _, _, rows = _scan(mod, path, cloud, point_format=7,
                       rgb=rng.integers(0, 65536, (4000, 3)).astype(np.uint16))
    r = mod.CopcReader(path)
    i = int(np.flatnonzero(r.hierarchy()[3] > 50)[0])
    data = bytearray(path.read_bytes())
    data[int(r.hierarchy()[1][i]) + 36] ^= 1    # the chunk's own point count
    bad = tmp_path / "bad.copc.laz"
    bad.write_bytes(bytes(data))
    r = mod.CopcReader(bad)
    others = [j for j in range(len(r)) if j != i][:3]
    ask = [others[0], i, others[1], i, others[2]]
    got = r.decode_many(ask, errors="return")
    assert len(got) == len(ask)
    for j, slot in zip(ask, got):
        if j == i:
            assert isinstance(slot, mod.CopcError) and isinstance(slot, BaseException)
            assert slot.kind == "corrupt_chunk" and slot.node == i
            assert "bad.copc.laz is damaged" in str(slot)
        else:
            assert isinstance(slot, tuple)
            pos, rgb, _, _ = slot
            assert pos.shape == (len(rows[j]), 3) and rgb.dtype == np.uint8
            assert all(np.array_equal(a, b) for a, b in zip(slot, r.decode(j)))
    # The default and "raise": the first damaged node raises, as before.
    for kw in ({}, {"errors": "raise"}):
        with pytest.raises(mod.CopcError) as caught:
            r.decode_many(ask, **kw)
        assert caught.value.node == i
    assert len(r.decode_many(others, errors="return")) == 3
    with pytest.raises(ValueError):
        r.decode_many(others, errors="ignore")
    with pytest.raises(TypeError):
        r.decode_many(others, None, "return")       # errors: keyword only
    with pytest.raises(IndexError):                  # not one node's: raises
        r.decode_many([0, len(r)], errors="return")
