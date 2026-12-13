# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked COPC point clouds streamed for what each view sees (#1920, PR
4b): georef/copc_loader.py, views/viewport/streamed_clouds.py.

* Each view picks the nodes its camera needs (``CopcReader.select_nodes``)
  only when its key changes — camera and placement, framebuffer, cut
  planes, point size, the cloud's file, the budget — and that pick is its
  request to the loader, replacing its last one.
* The loader decodes what any view wants, highest priority across views
  first, drops what no view wants any more before decoding it, and sets a
  damaged node aside for good without stalling the rest.
* One memory cache (320 MB) and the GPU (160 MB) each keep a budget; what
  the shown views select is pinned; the nodes of a cloud in no open
  document go first.
* A frame sends at most 1 M points to the GPU and asks for another while
  more waits; a colour change writes colour blocks only, within the same
  budget. While a node waits, its parents show its place.
* Colours are stretched over the whole file's ramps, taken from the root.

The logic runs on FAKES (a reader of small text files naming a data set,
with a ``select_nodes`` of its own; stand-in GL buffers) so it runs in CI,
which has no Rust build. The tests at the end read real COPC files written
by the module's test writer and skip without it; the last draws in a real
GL view and skips where Qt has none (offscreen on Windows)."""
from __future__ import annotations

import math
import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D, QVector4D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import _native  # noqa: E402
from core.history import (AddPointCloudCommand, History,  # noqa: E402
                          RemovePointCloudsCommand)
from core.scene import Scene  # noqa: E402
from georef import copc_cloud as cc  # noqa: E402
from georef import copc_loader as cl  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests import test_copc_linked as lk  # noqa: E402
from views.viewport import streamed_clouds as vsc  # noqa: E402

_app = QApplication.instance() or QApplication([])

ORIGIN = lk.ORIGIN
#: The fake site: local 0..SIDE in x and y.
SIDE = 64.0


# ---- A fake engine that selects ----------------------------------------------------

class _SelReader(lk._FakeReader):
    """The 4a fake reader with a ``select_nodes``: the nodes of the levels
    up to ``depth`` in key order (parents first), spacing halving each
    level, cut at ``point_budget`` (the root always) — or ``answer`` when a
    test sets one. Every call is kept in ``calls``."""

    depth = 9

    def __init__(self, path):
        super().__init__(path)
        self.calls = []
        self.answer = None

    def select_nodes(self, mvp, width, height, *, survey_offset=None,
                     planes=None, point_budget=3_000_000,
                     min_spacing_px=2.0):
        self.calls.append({
            "mvp": np.asarray(mvp, dtype=np.float64).reshape(4, 4).copy(),
            "width": width, "height": height,
            "survey_offset": survey_offset,
            "planes": None if planes is None else np.asarray(planes).copy(),
            "point_budget": point_budget, "min_spacing_px": min_spacing_px})
        if width == 0 and height == 0:
            return (np.array([0], np.int64),
                    np.array([np.inf], np.float32))
        if self.answer is not None:
            nodes, spacing = self.answer
            return (np.asarray(nodes, np.int64),
                    np.asarray(spacing, np.float32))
        out, sp, total = [], [], 0
        for i, (key, xyz) in enumerate(self.data.nodes):
            if key[0] > self.depth or not len(xyz):
                continue
            if out and total + len(xyz) > point_budget:
                break
            out.append(i)
            sp.append(SIDE / 2 ** key[0])
            total += len(xyz)
        return np.array(out, np.int64), np.array(sp, np.float32)


class _SelMod:
    CopcReader = _SelReader


def _quadtree(levels=4, n=3, z=None):
    """A data set of ``levels`` levels, 1, 4, 16… nodes of ``n × n``
    points each inside its own cell of local (0..SIDE)², at height ``z(level,
    x, y)`` (default 0.1 · level)."""
    nodes = []
    for level in range(levels):
        cells = 2 ** level
        edge = SIDE / cells
        for x in range(cells):
            for y in range(cells):
                t = (np.arange(n) + 0.5) / n * edge
                xs, ys = np.meshgrid(t + x * edge, t + y * edge)
                height = 0.1 * level if z is None else z(level, x, y)
                xyz = np.stack([xs.ravel(), ys.ravel(),
                                np.full(n * n, float(height))], axis=1)
                nodes.append(((level, x, y, 0), xyz + ORIGIN))
    return nodes


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(cc, "engine", lambda: _SelMod)
    _SelReader.decoded = []
    _SelReader.opened = []
    return _SelMod


@pytest.fixture
def loader(monkeypatch):
    """A loader of the test's own, the one the views reach."""
    own = cl.CopcLoader()
    monkeypatch.setattr(cl, "copc_loader", lambda: own)
    yield own
    _settle(own)
    own.close(wait=2)
    own.deleteLater()


def _settle(loader, timeout=10.0):
    lk._settle(loader, timeout)


def _cloud(tmp_path, name="scan", nodes=None, **kw):
    path = lk._write(tmp_path / f"{name}.copc.laz", name,
                     nodes or _quadtree(), **kw)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    cloud.reader.calls.clear()          # the one made at opening
    return cloud


def _scene_with(*clouds):
    scene = Scene()
    history = History(scene)
    for cloud in clouds:
        history.execute(AddPointCloudCommand(cloud))
    return scene, history


def _top(span=SIDE, centre=(SIDE / 2, SIDE / 2), aspect=4 / 3):
    """A camera from above, ``span`` metres across, as a ``QMatrix4x4``."""
    m = QMatrix4x4()
    h = span / 2
    m.ortho(-h, h, -h / aspect, h / aspect, 1.0, 1000.0)
    v = QMatrix4x4()
    v.lookAt(QVector3D(centre[0], centre[1], 200.0),
             QVector3D(centre[0], centre[1], 0.0), QVector3D(0, 1, 0))
    return m * v


# ---- Stand-ins: views and buffers with no GL --------------------------------------

@pytest.fixture
def stand_ins(monkeypatch):
    made = []

    def new_buffer():
        buf = lk._Buffer()
        made.append(buf)
        return buf

    monkeypatch.setattr(vsc, "_new_buffer", new_buffer)
    monkeypatch.setattr(vsc, "QOpenGLVertexArrayObject", lk._VAO)
    return made


def _view(scene, store, size=(800, 600)):
    """``StreamedCloudMixin`` + ``PointCloudMixin`` drawing from ``store``
    with no GL behind it: it counts the frames asked of it."""
    from views.viewport.pointclouds import PointCloudMixin

    class _VP(vsc.StreamedCloudMixin, PointCloudMixin):
        _gl = lk._Any()
        _program = lk._Any()

        def __init__(self):
            self.scene = scene
            self.updates = 0
            self.shown = True
            self.fb = size
            self.dpr = 1.0

        def _node_buffers(self):
            self._stream_store = store
            return store

        def _ensure_cloud_program(self):
            self._cloud_locs = {"mvp": 0, "size": 0, "round": 0,
                                "count": 0, "planes": [0] * 7}
            return lk._Any()

        def update(self):
            self.updates += 1

        def isVisible(self):
            return self.shown

        def devicePixelRatioF(self):
            return self.dpr

        def _fb_size(self):
            return self.fb

    return _VP()


def _frame(view, mvp=None):
    view._render_point_clouds(_top() if mvp is None else mvp)


def _drawn(view, cloud):
    sel = view._stream_sel[cloud.uid]
    return list(sel.drawn)


# ---- Pure helpers ---------------------------------------------------------------------

def test_min_spacing_is_half_the_point_size_never_under_a_pixel():
    assert vsc.min_spacing_px(2.0) == 1.0
    assert vsc.min_spacing_px(6.0) == 3.0
    assert vsc.min_spacing_px(1.0) == 1.0           # not under a pixel
    assert vsc.min_spacing_px(0.5) == 1.0


def test_priorities_put_the_root_first_on_one_scale_for_every_view():
    prio = vsc.node_priorities([3.0, 40.0, 8.0, 7.9, np.inf])
    assert prio[0] == np.inf                        # the root: the ramps
    assert prio[1] > prio[2] >= prio[3]
    assert prio[2] == prio[3]                       # a creeping camera…
    assert prio[4] == np.inf                        # the eye inside it


def test_clouds_of_one_view_share_its_budget_coarsest_first():
    a = (np.array([50.0, 20.0, 10.0, 5.0]), np.array([10, 10, 10, 10]))
    b = (np.array([30.0, 25.0, 1.0]), np.array([10, 10, 10]))
    # Roots first (both), then 25 (b), 20 (a), 10 (a), 5 (a), 1 (b).
    assert vsc.share_budget([a, b], 40) == [2, 2]
    assert vsc.share_budget([a, b], 60) == [4, 2]
    assert vsc.share_budget([a, b], 1000) == [4, 3]
    # Even past the budget each cloud keeps its root.
    assert vsc.share_budget([a, b], 5) == [1, 1]
    # A growing spacing further down never jumps ahead of its parents.
    c = (np.array([10.0, 2.0, 9.0]), np.array([1, 1, 1]))
    assert vsc.share_budget([c], 2) == [2]


def test_budgets_can_be_set_in_the_settings(monkeypatch):
    from PySide6.QtCore import QSettings
    settings = QSettings()
    try:
        settings.setValue("pointcloud/stream_ram_mb", 64)
        settings.setValue("pointcloud/stream_view_points", "1500000")
        settings.setValue("pointcloud/stream_gpu_mb", "lots")
        cl.reload_budgets()
        assert cl.budget("RAM_BYTES") == 64_000_000
        assert cl.budget("DRAW_POINTS") == 1_500_000
        assert cl.budget("GPU_BYTES") == cl.GPU_BYTES     # not a number
        assert cl.budget("UPLOAD_POINTS") == cl.UPLOAD_POINTS
    finally:
        for key, _unit in cl.BUDGET_KEYS.values():
            settings.remove(key)
        cl.reload_budgets()
    monkeypatch.setattr(cl, "RAM_BYTES", 123)
    assert cl.budget("RAM_BYTES") == 123


def test_opening_a_file_builds_its_node_map_there(fake, tmp_path):
    path = lk._write(tmp_path / "a.copc.laz", "a", _quadtree())
    opened = cc.open_file(path)
    (call,) = opened.reader.calls
    assert call["width"] == 0 and call["height"] == 0    # just the map


# ---- The loader: requests across views ---------------------------------------------

class _Owner:
    """A view as the loader sees it."""

    def __init__(self, scene=None):
        self.scene = scene
        self.updates = 0
        self.shown = True

    def update(self):
        self.updates += 1

    def isVisible(self):
        return self.shown


def _held(loader):
    """A loader that takes nothing: its thread never starts."""
    with loader._cv:
        loader._closed = True
    return loader


def test_a_views_request_replaces_its_last_and_views_share_nodes(fake,
                                                                tmp_path):
    cloud = _cloud(tmp_path)
    loader = _held(cl.CopcLoader())
    a, b = _Owner(), _Owner()
    try:
        loader.want(a, cloud, [0, 1, 2], [9, 5, 4])
        loader.want(b, cloud, [2, 3], [7, 6])
        assert loader.requested(cloud) == {0: 9, 1: 5, 2: 7, 3: 6}
        # a moves on: 1 is no longer wanted by anyone, 2 still by b (at
        # b's priority now), 0 at a's new one.
        loader.want(a, cloud, [0, 4], [8, 3])
        assert loader.requested(cloud) == {0: 8, 2: 7, 3: 6, 4: 3}
        # The same node from both: one entry, the higher priority.
        loader.want(a, cloud, [0, 3], [8, 10])
        assert loader.requested(cloud) == {0: 8, 2: 7, 3: 10}
        loader.release(b, cloud)
        assert loader.requested(cloud) == {0: 8, 3: 10}
        # A view that goes takes its requests along.
        del a
        import gc
        gc.collect()
        assert loader.requested(cloud) == {}
    finally:
        loader.close()
        loader.deleteLater()


def test_the_highest_priority_across_views_is_decoded_first(fake, tmp_path,
                                                            monkeypatch):
    cloud = _cloud(tmp_path)
    loader = _held(cl.CopcLoader())
    monkeypatch.setattr(cl, "MAX_BATCH_NODES", 2)
    a, b = _Owner(), _Owner()
    try:
        loader.want(a, cloud, [5, 6, 7], [1, 2, 3])
        loader.want(b, cloud, [5, 8], [9, 4])
        with loader._cv:
            _job, first = loader._next_batch_locked()
            _job, second = loader._next_batch_locked()
        assert first == [5, 8] and second == [7, 6]
        # What nobody wants any more is never taken: a drops 6 and 7
        # before they are decoded (in flight already: left to come).
        loader.want(a, cloud, [9], [1])
        with loader._cv:
            loader._inflight.clear()
            _job, third = loader._next_batch_locked()
        assert third == [9]
    finally:
        loader.close()
        loader.deleteLater()


def test_stale_requests_are_dropped_with_a_real_thread(fake, tmp_path,
                                                       loader):
    cloud = _cloud(tmp_path)
    a, b = _Owner(), _Owner()
    with loader._cv:                    # nothing taken while asking
        loader.want(a, cloud, list(range(20)))
        loader.want(a, cloud, [0, 1])   # moved on before any was decoded
        loader.want(b, cloud, [1, 2])
    _settle(loader)
    assert set(cloud.resident) == {0, 1, 2}
    assert sorted(n for _t, n in _SelReader.decoded) == [0, 1, 2]


def test_a_bad_node_is_never_asked_again_and_does_not_stall(fake, tmp_path,
                                                            loader, caplog):
    cloud = _cloud(tmp_path, bad={1})
    view = _Owner()
    loader.want(view, cloud, [0, 1, 2, 3, 4])
    _settle(loader)
    assert cloud.bad_nodes == {1}
    assert set(cloud.resident) == {0, 2, 3, 4}       # its batch came
    assert [n for _t, n in _SelReader.decoded].count(1) == 0
    assert loader.stats["bad"] == 1
    loader.want(view, cloud, [1, 5])
    assert loader.requested(cloud) == {5: 1.0}       # 1: never again
    _settle(loader)
    assert 5 in cloud.resident and loader.stats["bad"] == 1


def test_a_batch_that_fails_whole_is_set_aside(fake, tmp_path, loader,
                                               monkeypatch):
    cloud = _cloud(tmp_path)

    def gone(*_a, **_k):
        raise OSError("the drive went away")

    monkeypatch.setattr(cloud.reader, "decode_many", gone)
    loader.want(_Owner(), cloud, [0, 1])
    _settle(loader)
    assert cloud.bad_nodes == {0, 1} and cloud.resident == {}


def test_a_relocate_during_a_decode_never_mixes_the_files(fake, tmp_path,
                                                          loader):
    cloud = _cloud(tmp_path)
    entered, gate = threading.Event(), threading.Event()
    real = cloud.reader.decode_many

    def slow(*a, **k):
        entered.set()
        gate.wait(5)
        return real(*a, **k)

    cloud.reader.decode_many = slow
    view = _Owner()
    loader.want(view, cloud, [0, 1, 2])
    assert entered.wait(5)              # the first file's batch under way
    other = cc.open_file(lk._write(tmp_path / "b.copc.laz", "b",
                                   _quadtree(levels=2,
                                             z=lambda *_a: 77.0)))
    cloud.attach(other)                 # relocated meanwhile
    loader.want(view, cloud, [0, 1])
    gate.set()
    _settle(loader)
    assert set(cloud.resident) == {0, 1}
    for node in cloud.resident.values():       # the second file's points
        assert np.allclose(node.positions[:, 2], 77.0)
    assert cloud.bad_nodes == set()


def test_a_delivery_repaints_only_the_views_that_selected_it(fake, tmp_path,
                                                             loader):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    a, b, c = _Owner(scene), _Owner(scene), _Owner(scene)
    for view in (a, b, c):
        loader.watch(view)
    loader.want(a, cloud, [0, 1])
    loader.want(b, cloud, [7, 8])
    _settle(loader)
    assert a.updates >= 1 and b.updates >= 1 and c.updates == 0
    threads = {t for t, _n in _SelReader.decoded}
    assert threads and threading.main_thread() not in threads
    assert set(loader.threads) and threading.main_thread() not in \
        loader.threads


# ---- Memory: one cache, budgets, pins ------------------------------------------------

def _bytes(cloud, nodes):
    return sum(cloud.resident[n].nbytes for n in nodes)


def test_the_cache_keeps_pins_and_lets_the_least_recent_go(fake, tmp_path,
                                                           loader):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    view = _Owner(scene)
    loader.watch(view)
    loader.want(view, cloud, list(range(10)))
    _settle(loader)
    assert loader.cache.bytes == _bytes(cloud, range(10))
    for i in range(10):
        cloud.resident[i].used = float(i)       # 0 the least recent
    # The view now selects 6..9 only: 0..5 unpinned, 0 the oldest.
    with loader._cv:
        loader._selected[(id(view), cloud.uid)] = frozenset({6, 7, 8, 9})
    limit = _bytes(cloud, range(3, 10))
    assert loader.trim(limit) == 3
    assert set(cloud.resident) == set(range(3, 10))
    assert cloud.evictions == 3
    # Never a pinned one, whatever the budget.
    loader.trim(0)
    assert set(cloud.resident) == {6, 7, 8, 9}
    # A hidden view pins nothing.
    view.shown = False
    loader.trim(0)
    assert cloud.resident == {} and loader.cache.bytes == 0


def test_a_removed_clouds_nodes_go_first_even_from_the_undo_stack(
        fake, tmp_path, loader):
    kept, removed = _cloud(tmp_path, "kept"), _cloud(tmp_path, "gone")
    scene, history = _scene_with(kept, removed)
    view = _Owner(scene)
    loader.watch(view)
    loader.want("x", kept, [0, 1, 2])
    loader.want("x", removed, [0, 1, 2])
    _settle(loader)
    loader.release("x")                         # pinned by nobody now
    for node in kept.resident.values():
        node.used = 1.0                         # older than the others
    for node in removed.resident.values():
        node.used = 5.0
    history.execute(RemovePointCloudsCommand([removed]))  # in the undo stack
    assert loader.trim(loader.cache.bytes - 1) == 1
    assert len(removed.resident) == 2 and len(kept.resident) == 3
    assert loader.trim(_bytes(kept, range(3))) == 2
    assert removed.resident == {} and len(kept.resident) == 3
    # Back on undo: what it lost is asked for again.
    history.undo()
    loader.want(view, removed, [0, 1, 2])
    _settle(loader)
    assert set(removed.resident) == {0, 1, 2}


def test_a_closed_documents_nodes_leave_memory_at_once(fake, tmp_path,
                                                       loader):
    import gc
    cloud = _cloud(tmp_path)
    loader.want("x", cloud, [0, 1, 2])
    _settle(loader)
    assert loader.cache.bytes > 0
    del cloud
    gc.collect()
    assert loader.cache.bytes == 0 and len(loader.cache) == 0


def test_a_relocate_put_aside_is_let_go_of_first(fake, tmp_path, loader):
    from core.history import RelinkPointCloudCommand
    cloud = _cloud(tmp_path)
    scene, history = _scene_with(cloud)
    view = _Owner(scene)
    loader.watch(view)
    loader.want("x", cloud, [0, 1])
    _settle(loader)
    first = dict(cloud.resident)
    other = cc.open_file(lk._write(tmp_path / "b.copc.laz", "b",
                                   _quadtree(levels=2)))
    history.execute(RelinkPointCloudCommand(cloud, other))
    loader.want(view, cloud, [0])
    _settle(loader)
    assert set(cloud.resident) == {0}
    # The first file's nodes wait in the undo stack: they go first.
    loader.trim(_bytes(cloud, [0]))
    assert set(cloud.resident) == {0}
    history.undo()
    assert cloud.resident == {}                 # let go of meanwhile
    assert set(first) == {0, 1}


def test_the_gpu_keeps_its_budget_pins_first(fake, tmp_path, loader,
                                             stand_ins, monkeypatch):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    _frame(vp)
    _settle(loader)
    _frame(vp)
    selected = list(vp._stream_sel[cloud.uid].order)
    assert len(store) == len(selected)
    # A camera that wants the root only: the others are drawn no more.
    cloud.reader.answer = ([0], [64.0])
    _frame(vp, _top(span=10.0))
    held = store.bytes_held()
    monkeypatch.setattr(cl, "GPU_BYTES", 16 * cloud.resident[0].count)
    _frame(vp, _top(span=10.0))
    assert store.bytes_held() == 16 * cloud.resident[0].count < held
    assert store.holds(cloud, cloud.resident[0])     # pinned: kept
    assert store.evicted == len(selected) - 1
    gone = [b for b in stand_ins if not b.alive]
    assert len(gone) == len(selected) - 1
    # Still in memory: sent again, not decoded again, when wanted again.
    decoded = len(_SelReader.decoded)
    monkeypatch.setattr(cl, "GPU_BYTES", 10 ** 9)
    cloud.reader.answer = None
    _frame(vp)
    assert len(store) == len(selected)
    assert len(_SelReader.decoded) == decoded


def test_letting_go_in_memory_frees_the_gpu_too(fake, tmp_path, loader,
                                                stand_ins):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    _frame(vp)
    _settle(loader)
    _frame(vp)
    n = len(store)
    vp.shown = False                            # pins nothing
    loader.trim(0)
    assert cloud.resident == {}
    vp.shown = True
    _frame(vp)
    assert len(store) == 0 and not any(b.alive for b in stand_ins[:n])
    # Shown again with the same camera: what it lost is asked again.
    assert loader.pending(cloud) > 0
    _settle(loader)
    _frame(vp)
    assert len(store) == n


def test_views_drawing_together_share_the_gpu_budget(fake, tmp_path,
                                                     loader, monkeypatch):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    views = [_view(scene, store) for _ in range(4)]
    _frame(views[0])
    assert cloud.reader.calls[-1]["point_budget"] == 3_000_000
    for vp in views[1:]:
        _frame(vp)
    # Four views: 160 MB / 16 B / 4 = 2.5 M points each.
    assert cloud.reader.calls[-1]["point_budget"] == 2_500_000
    assert views[0].updates >= 1        # told to take its new share
    _frame(views[0])
    assert cloud.reader.calls[-1]["point_budget"] == 2_500_000
    # Two hidden: the others draw more.
    views[2].shown = views[3].shown = False
    _frame(views[0])
    assert cloud.reader.calls[-1]["point_budget"] == 3_000_000


# ---- The views: when to select, what to draw -----------------------------------------

def test_selection_runs_only_when_the_views_key_changes(fake, tmp_path,
                                                        loader, stand_ins):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    vp = _view(scene, vsc.NodeBuffers())
    calls = cloud.reader.calls
    for _ in range(3):
        _frame(vp)
    assert len(calls) == 1 and vp.stream_stats["selections"] == 1
    call = calls[0]
    assert (call["width"], call["height"]) == (800, 600)
    assert call["survey_offset"] == tuple(ORIGIN)
    assert call["min_spacing_px"] == 1.0            # 2 px points
    assert np.allclose(call["mvp"], vsc._row_major(_top()))
    _settle(loader)
    _frame(vp)                                      # nodes came: no pick
    assert len(calls) == 1
    changes = [
        lambda: _frame(vp, _top(span=30.0)),                    # camera
        lambda: setattr(vp, "fb", (400, 300)),                  # size
        lambda: setattr(cloud, "point_size", 6.0),              # points
        lambda: setattr(vp, "dpr", 2.0),                        # screen
        lambda: setattr(cloud, "xform", np.diag([2.0, 2.0, 2.0, 1.0])),
        lambda: setattr(vp, "_clip_vecs", [QVector4D(1, 0, 0, -10)]),
        lambda: setattr(cloud, "revision", cloud.revision + 1),
    ]
    for i, change in enumerate(changes):
        change()
        _frame(vp, _top(span=30.0))
        _frame(vp, _top(span=30.0))
        assert len(calls) == 2 + i, i
    assert calls[3]["min_spacing_px"] == 3.0         # 6 px
    assert calls[4]["min_spacing_px"] == 6.0         # at 2 device px a px
    assert (calls[4]["width"], calls[4]["height"]) == (400, 300)
    assert np.allclose(calls[5]["mvp"],
                       vsc._row_major(_top(span=30.0)) @ cloud.xform)
    # The cut plane x >= 10 (world), in the cloud's own frame: x >= 5.
    assert np.allclose(calls[6]["planes"], [[2.0, 0.0, 0.0, -10.0]])


def test_while_children_load_their_parents_show_the_place(fake, tmp_path,
                                                          loader, stand_ins):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    vp = _view(scene, vsc.NodeBuffers())
    # The root, a level-1 node and two of its children.
    keys = [k for k, _x in cloud.reader.data.nodes]
    child = keys.index((1, 0, 0, 0))
    grand = [keys.index((2, 0, 0, 0)), keys.index((2, 1, 1, 0))]
    cloud.reader.answer = ([0, child, *grand], [64.0, 32.0, 16.0, 16.0])
    _frame(vp)
    assert _drawn(vp, cloud) == []                  # nothing read yet
    _settle(loader)
    came = dict(cloud.resident)
    assert set(came) == {0, child, *grand}
    # As if only the root had come: it is drawn, the place not empty.
    for i in (child, *grand):
        del cloud.resident[i]
    _frame(vp)
    assert _drawn(vp, cloud) == [0]
    cloud.resident[child] = came[child]
    _frame(vp)
    assert _drawn(vp, cloud) == [0, child]
    for i in grand:
        cloud.resident[i] = came[i]
    _frame(vp)
    assert _drawn(vp, cloud) == [0, child, *grand]
    # A grandchild lost: its parents still draw its place.
    del cloud.resident[grand[0]]
    _frame(vp)
    assert _drawn(vp, cloud) == [0, child, grand[1]]


def test_a_frame_sends_at_most_its_budget_and_asks_for_the_next(
        fake, tmp_path, loader, stand_ins, monkeypatch):
    cloud = _cloud(tmp_path, nodes=_quadtree(levels=3, n=10))   # 100 a node
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    _frame(vp)
    _settle(loader)
    want = len(vp._stream_sel[cloud.uid].order)
    assert want == 21
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 450)   # 4 nodes and a half
    vp.updates = 0
    sent = []
    order = vp._stream_sel[cloud.uid].order
    for _ in range(10):
        before = store.sent["positions"]
        _frame(vp)
        sent.append(store.sent["positions"] - before)
        # What is drawn is what was sent, parents first: the rest of the
        # place shows in their points meanwhile.
        assert _drawn(vp, cloud) == order[:sum(sent)]
        if not vp.stream_stats["waiting"]:
            break
    assert sent == [4, 4, 4, 4, 4, 1]
    assert vp.updates == 5                          # one per frame waiting
    assert len(store) == want
    # A node bigger than the whole budget still goes, alone.
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 10)
    store2 = vsc.NodeBuffers()
    vp2 = _view(scene, store2)
    _frame(vp2)
    assert store2.sent["positions"] == 1 and vp2.stream_stats["waiting"]


def test_one_flush_a_frame(fake, tmp_path, loader, stand_ins, monkeypatch):
    flushed = []

    class _Fns:
        def glFlush(self):
            flushed.append(1)

    class _Ctx:
        def functions(self):
            return _Fns()

    class _Context:
        @staticmethod
        def currentContext():
            return _Ctx()

    monkeypatch.setattr(vsc, "QOpenGLContext", _Context)
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    _frame(vp)
    _settle(loader)
    _frame(vp)
    assert store.sent["positions"] > 1 and flushed == [1]
    _frame(vp)                                      # nothing sent
    assert flushed == [1]


def test_a_tilt_recolours_the_colour_blocks_within_the_budget(
        fake, tmp_path, loader, stand_ins, monkeypatch):
    cloud = _cloud(tmp_path, nodes=_quadtree(levels=3, n=10))
    cloud.color_mode = "elevation"
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    _frame(vp)
    _settle(loader)
    _frame(vp)
    nodes = len(store)
    positions = store.sent["positions"]
    paint = cloud.paint()
    # Tilted and committed: world "up" leans in the cloud's frame.
    c, s = math.cos(0.3), math.sin(0.3)
    cloud.xform = np.array([[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0],
                            [0, 0, 0, 1]], dtype=np.float64)
    cloud.settle_colours()
    assert cloud.paint() != paint                   # a new ramp
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 100)   # 4 colour blocks
    rewrites = []
    for _ in range(10):
        before = store.sent["colours"]
        _frame(vp)
        rewrites.append(store.sent["colours"] - before)
        if not vp.stream_stats["waiting"]:
            break
    assert sum(rewrites) == nodes and max(rewrites) == 4
    assert store.sent["positions"] == positions     # never the points
    for buf in stand_ins:
        assert buf.written == [(12 * 100, 4 * 100)]
    # Over the root's heights along the new "up": the whole file's ramp.
    up = np.asarray(cloud.elevation_key(), dtype=np.float32)
    lo, hi = pc.ramp_range(cloud.ramp_sample[0] @ up)
    assert cloud.paint()[2:] == (lo, hi)


def test_picking_searches_the_nodes_the_view_drew(fake, tmp_path, loader,
                                                  stand_ins):
    cloud = _cloud(tmp_path)
    scene, _h = _scene_with(cloud)
    vp = _view(scene, vsc.NodeBuffers())
    cloud.reader.answer = ([0], [64.0])
    _frame(vp)
    loader.want("x", cloud, range(21))          # more in memory than drawn
    _settle(loader)
    _frame(vp)
    assert [n.index for n in vp._streamed_drawn(cloud)] == [0]
    assert len(cloud.resident) == 21


# ---- Colours: the whole file's ramps -------------------------------------------------

def test_every_node_is_coloured_over_the_roots_ramp(fake, tmp_path, loader):
    def z(level, x, y):
        return {0: 5.0, 1: 100.0}.get(level, -100.0)

    nodes = _quadtree(levels=3, n=4, z=z)
    # The root spread 0..10 m high, the rest far above or below it.
    nodes[0] = (nodes[0][0], nodes[0][1] + np.c_[np.zeros((16, 2)),
                                                 np.linspace(-5, 5, 16)])
    cloud = _cloud(tmp_path, nodes=nodes)
    cloud.color_mode = "elevation"
    loader.want("x", cloud, range(21))
    _settle(loader)
    top = pc.elevation_ramp(np.array([1.0]))[0]
    bottom = pc.elevation_ramp(np.array([0.0]))[0]
    for i, node in cloud.resident.items():
        assert node.paint == cloud.paint()
        if node.level == 1:
            assert (node.rgba[:, :3] == top).all()
        elif node.level == 2:
            assert (node.rgba[:, :3] == bottom).all()
    root = cloud.resident[0].rgba[:, :3]
    assert len({tuple(c) for c in root}) > 4        # stretched over itself


def test_a_second_batch_before_the_first_is_delivered_shares_its_ramp(
        fake, tmp_path):
    cloud = _cloud(tmp_path, nodes=_quadtree(levels=2, n=4,
                                             z=lambda lv, x, y: 50.0 * lv))
    cloud.color_mode = "elevation"
    job = cl._Job(cloud, None)
    first, _bad, sample, _e = cl.decode_batch(job, [0])
    assert sample is not None and job.ramp is sample
    second, _bad, again, _e = cl.decode_batch(job, [1, 2])
    assert again is None                    # not its own ramp
    assert second[0].paint == first[0].paint


# ---- Real COPC files (the Rust module) ----------------------------------------------

@pytest.fixture
def mod():
    m = _native.available()
    if m is None or not hasattr(getattr(m, "CopcReader", None),
                                "select_nodes"):
        pytest.skip("native module with the COPC node selection not built")
    return m


def _real_site(mod, path, n=120_000, levels=6, side=200.0, seed=7):
    """A terrain-like COPC file: ``side`` metres square, its points spread
    over ``levels`` levels four times as many each level down."""
    rng = np.random.default_rng(seed)
    weights = 4.0 ** np.arange(levels)
    lv = rng.choice(levels, n, p=weights / weights.sum()).astype(np.int32)
    xyz = np.empty((n, 3))
    xyz[:, :2] = rng.random((n, 2)) * side
    xyz[:, 2] = 3 * np.sin(xyz[:, 0] / 20) + rng.random(n)
    mod._copc_write_fixture(
        str(path), xyz + ORIGIN, lv, point_format=7,
        offset=tuple(float(v) for v in ORIGIN),
        rgb=np.tile(np.array([[65535, 0, 65535]], np.uint16), (n, 1)))


def test_zooming_in_asks_for_deeper_nodes_and_out_lets_them_go(
        mod, tmp_path, loader, stand_ins, monkeypatch):
    path = tmp_path / "site.copc.laz"
    _real_site(mod, path)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp = _view(scene, store)
    levels = np.asarray(cloud.keys)[:, 0]
    far = _top(span=220.0, centre=(100.0, 100.0))
    near = _top(span=12.0, centre=(100.0, 100.0))
    _frame(vp, far)
    _settle(loader)
    _frame(vp, far)
    out = set(cloud.resident)
    deepest_out = levels[list(out)].max()
    assert 0 in out and deepest_out < 5
    assert vp.stream_stats["drawn_points"] == sum(
        cloud.resident[i].count for i in vp._stream_sel[cloud.uid].order)
    _frame(vp, near)
    _settle(loader)
    _frame(vp, near)
    zoomed = set(vp._stream_sel[cloud.uid].order)
    assert levels[list(zoomed)].max() > deepest_out     # deeper nodes
    assert zoomed <= set(cloud.resident)
    deep = {i for i in cloud.resident if levels[i] > deepest_out}
    assert deep
    # A small memory budget: zoomed out, the deep nodes are let go of.
    monkeypatch.setattr(cl, "RAM_BYTES",
                        sum(cloud.resident[i].nbytes for i in out) + 1)
    _frame(vp, far)
    assert not deep & set(cloud.resident)
    assert out <= set(cloud.resident)
    assert loader.cache.bytes <= cl.RAM_BYTES
    _frame(vp, far)                     # …and from the GPU
    assert all(i not in deep for (_u, i) in store._entries)


def test_a_real_cut_plane_leaves_out_the_nodes_behind_it(mod, tmp_path,
                                                         loader, stand_ins):
    path = tmp_path / "site.copc.laz"
    _real_site(mod, path, n=40_000)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    scene, _h = _scene_with(cloud)
    vp = _view(scene, vsc.NodeBuffers())
    near = _top(span=60.0, centre=(100.0, 100.0))
    _frame(vp, near)
    every = set(vp._stream_sel[cloud.uid].order)
    vp._clip_vecs = [QVector4D(-1, 0, 0, 100)]      # keep x <= 100
    _frame(vp, near)
    cut = set(vp._stream_sel[cloud.uid].order)
    assert cut < every
    lo = (np.asarray(cloud.keys)[list(cut - {0})][:, 1:]).astype(float)
    level = np.asarray(cloud.keys)[list(cut - {0})][:, 0]
    info = cloud.reader.info
    edge = 2 * info["halfsize"] / 2.0 ** level
    x0 = info["center"][0] - info["halfsize"] + lo[:, 0] * edge - ORIGIN[0]
    assert (x0 <= 100.0 + 1e-6).all()       # no node wholly past the cut


# ---- Real GL ------------------------------------------------------------------------

def test_a_streamed_cloud_draws_in_a_real_view(mod, tmp_path):
    from PySide6.QtGui import QImage
    from tests.test_point_cloud_gpu_share import _gl_window
    w = _gl_window()
    try:
        vp = w.viewport
        vp.scene.show_axes = False
        path = tmp_path / "site.copc.laz"
        _real_site(mod, path, n=60_000)
        cloud = cc.load_or_link(path, 1000)
        cloud.point_size = 4.0
        vp.history.execute(AddPointCloudCommand(cloud))
        lo, hi = cloud.world_bounds()
        vp.camera.set_view("top")
        vp.camera.fit_to(QVector3D(*map(float, lo)),
                         QVector3D(*map(float, hi)))

        # A picture asks for its nodes only with a policy that does
        # (views.viewport.export_detail): the composer's, which never waits.
        from views.viewport.export_detail import PreviewDetail
        preview = PreviewDetail()

        def magenta():
            image = vp.render_image(300, 250, overlays=False, linked=preview)
            image = image.convertToFormat(QImage.Format_RGBA8888)
            px = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
                (image.height(), image.bytesPerLine() // 4, 4))[
                    :, :image.width(), :3].astype(int)
            block = px[100:150, 125:175].reshape(-1, 3)
            return bool((np.abs(block - (255, 0, 255)).sum(axis=1)
                         < 40).any())

        magenta()                               # selects, asks
        _settle(cl.copc_loader())
        for _ in range(5):
            if magenta():
                break
            _app.processEvents()
        assert magenta()
        stats = vp.stream_stats
        assert stats["selections"] >= 1 and stats["drawn_points"] > 0
        store = vsc.node_buffers(vp.context())
        assert store is not None and store.holds(cloud)
    finally:
        for doc in list(w._documents):
            doc.saved_content = doc.viewport.scene.content_version
        w._saved_version = w.viewport.scene.version
        w.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
