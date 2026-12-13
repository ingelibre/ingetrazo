# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Snapping to linked COPC point clouds (#1920): views/viewport/
streamed_clouds.py, views/viewport/pointclouds.py, georef/pointcloud.py.

* The hover's snap searches a linked cloud through the nodes the view drew
  — with the embedded clouds' rules: the Point clouds switch, visibility
  only (a locked layer still snaps), the clouds a tool moves left out, the
  section cut, the layer nearest the eye across ALL the nodes, the world
  point placed in double precision. Only nodes whose box comes near the
  cursor are searched (``boxes_near``, all boxes at once), and the click
  goes the same way.
* Once the cursor rests over a linked cloud, its view asks for the finest
  nodes under it (``select_nodes`` through a pick matrix of the cursor's
  window) under an owner of its own, above every view's priority; a new
  spot replaces the request, leaving the view or turning the snap off lets
  it go. Those nodes are snapped to, never drawn, and their coming re-runs
  the snap of that view without a mouse move.
* Nothing is decoded, selected or asked of the loader in the mouse move.

The logic runs on FAKES (tests/test_copc_linked.py's reader of small text
files, with a ``select_nodes`` that answers what a test sets; stand-in GL
buffers), so it runs in CI without the Rust module. The tests at the end
use the module — its kernel against the Python reference, a real COPC
file — and skip without it."""
from __future__ import annotations

import gc
import math
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import _native  # noqa: E402
from core.history import AddPointCloudCommand, History  # noqa: E402
from core.layers import POINT_CLOUD_LAYER  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.snap import set_snap_toggle_enabled  # noqa: E402
from georef import copc_cloud as cc  # noqa: E402
from georef import copc_loader as cl  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests import test_copc_linked as lk  # noqa: E402
from tests import test_copc_stream as ts  # noqa: E402
from views.viewport import streamed_clouds as vsc  # noqa: E402

_app = QApplication.instance() or QApplication([])

ORIGIN = lk.ORIGIN
#: The double's view, in widget pixels.
SIZE = 200


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


# ---- A fake engine whose selection a test sets ---------------------------------

class _Reader(ts._SelReader):
    """The stream tests' fake reader; ``answer`` answers the views,
    ``cursor_answer`` the cursor's requests (told apart by their minimum
    spacing, under a pixel)."""

    cursor_answer = None

    def select_nodes(self, mvp, width, height, *, survey_offset=None,
                     planes=None, point_budget=3_000_000,
                     min_spacing_px=2.0):
        got = super().select_nodes(
            mvp, width, height, survey_offset=survey_offset, planes=planes,
            point_budget=point_budget, min_spacing_px=min_spacing_px)
        if min_spacing_px < 1.0 and self.cursor_answer is not None:
            nodes = list(self.cursor_answer)
            return (np.asarray(nodes, np.int64),
                    np.asarray([64.0 / 2 ** i for i in range(len(nodes))],
                               np.float32))
        return got


class _Mod:
    CopcReader = _Reader


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(cc, "engine", lambda: _Mod)
    _Reader.decoded = []
    _Reader.opened = []
    return _Mod


#: The views a test made, their cursor's timers stopped after it.
_VIEWS: list = []


@pytest.fixture(autouse=True)
def _snap_back_on():
    yield
    set_snap_toggle_enabled("point_cloud", True)
    while _VIEWS:
        cursor = _VIEWS.pop()._stream_cursor
        if cursor is not None:
            cursor.pending = None
            vsc._stop(cursor.timer)
            vsc._stop(cursor.resnap)


@pytest.fixture
def loader(monkeypatch):
    own = cl.CopcLoader()
    monkeypatch.setattr(cl, "copc_loader", lambda: own)
    yield own
    lk._settle(own)
    own.close(wait=2)
    own.deleteLater()


@pytest.fixture
def held(monkeypatch):
    """A loader whose thread never starts: what is asked stays asked."""
    own = ts._held(cl.CopcLoader())
    monkeypatch.setattr(cl, "copc_loader", lambda: own)
    yield own
    own.deleteLater()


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


#: Keys of the test sites' nodes, coarse to fine.
ROOT, B, C, D, E = (0, 0, 0, 0), (1, 0, 0, 0), (1, 1, 0, 0), (2, 0, 0, 0), \
    (2, 1, 0, 0)


def _site(tmp_path, nodes, name="scan"):
    """A linked cloud of ``nodes`` (``{key: [local (x, y, z)…]}``), its
    survey offset ``ORIGIN`` (local = file − ORIGIN): ``(cloud, index of
    each key)``."""
    data = [(key, np.asarray(pts, np.float64).reshape(-1, 3) + ORIGIN)
            for key, pts in nodes.items()]
    path = lk._write(tmp_path / f"{name}.copc.laz", name, data)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    cloud.reader.calls.clear()
    keys = [tuple(int(v) for v in k) for k in np.asarray(cloud.keys)]
    return cloud, {key: keys.index(key) for key in nodes}


def _grid_root():
    """The root: a 2 m grid over local (0..10)², none of it nearer local
    (5, 5) than 0.7 m."""
    return [[0.5 + 2 * i, 0.5 + 2 * j, 0.0] for i in range(5)
            for j in range(5)]


def _persp(eye=(5.0, 5.0, 20.0)):
    """Looking straight down on local (5, 5) from 20 m up, 60° high: the
    cursor at the middle of the view is on that line."""
    m = QMatrix4x4()
    m.perspective(60.0, 1.0, 0.1, 1000.0)
    v = QMatrix4x4()
    v.lookAt(QVector3D(*eye), QVector3D(eye[0], eye[1], 0.0),
             QVector3D(0, 1, 0))
    return m * v


def _scene_with(cloud, layer=None, locked=False):
    scene = Scene()
    history = History(scene)
    if layer is not None:
        cloud.layer = layer
    history.execute(AddPointCloudCommand(cloud))
    if layer is not None:
        scene.layer(layer).locked = locked
    return scene, history


def _view(scene, mvp=None, store=None):
    """``StreamedCloudMixin`` + ``PointCloudMixin`` on a 200 px square with
    no GL behind it: its frames draw into stand-in buffers, and it keeps
    the snaps the cursor's nodes re-ran (``resnapped``) — its
    ``_refresh_snap`` asks the snap again where the cursor last was, as
    ``SnappingMixin``'s does through the snap engine."""
    from views.viewport.pointclouds import PointCloudMixin

    class _VP(vsc.StreamedCloudMixin, PointCloudMixin):
        _gl = lk._Any()
        _program = lk._Any()
        active_tool = None

        def __init__(self):
            self.scene = scene
            self.history = History(scene)
            self.qmvp = _persp() if mvp is None else mvp
            self.store = store if store is not None else vsc.NodeBuffers()
            self.shown = True
            self.dpr = 1.0
            self.updates = 0
            self.resnapped = []
            self.cursor = None
            self._last_pos = None
            self._box_active = False
            self.inside = True

        def width(self):
            return SIZE

        def height(self):
            return SIZE

        def isVisible(self):
            return self.shown

        def underMouse(self):
            return self.inside

        def devicePixelRatioF(self):
            return self.dpr

        def _fb_size(self):
            return SIZE, SIZE

        def update(self):
            self.updates += 1

        def _np_mvp(self):
            return vsc._row_major(self.qmvp)

        def _world_to_pixel(self, w, mvp_=None):
            v = self._np_mvp() @ np.array([w.x(), w.y(), w.z(), 1.0])
            if v[3] <= 1e-9:
                return None
            return ((v[0] / v[3] * 0.5 + 0.5) * SIZE,
                    (1 - (v[1] / v[3] * 0.5 + 0.5)) * SIZE)

        def _clip_segment_front(self, a, b):
            return a, b

        def _node_buffers(self):
            self._stream_store = self.store
            return self.store

        def _ensure_cloud_program(self):
            self._cloud_locs = {"mvp": 0, "size": 0, "round": 0,
                                "count": 0, "planes": [0] * 7}
            return lk._Any()

        def hover(self, px, py):
            self.cursor = (px, py)
            return self._point_cloud_snap(px, py)

        def _refresh_snap(self):
            self.resnapped.append(self._point_cloud_snap(*self.cursor))

        def frame(self):
            self._render_point_clouds(self.qmvp)

    view = _VP()
    _VIEWS.append(view)
    return view


def _drawn(view, cloud):
    return list(view._stream_sel[cloud.uid].drawn)


def _rest(view, timeout=3.0):
    """Wait, the cursor still, until the view's cursor timer has fired."""
    timer = view._stream_cursor.timer
    end = time.time() + timeout
    while timer.isActive():
        assert time.time() < end, "the cursor's timer never fired"
        _app.processEvents()
        time.sleep(0.002)
    _app.processEvents()


def _cursor_calls(cloud):
    return [c for c in cloud.reader.calls if c["min_spacing_px"] < 1.0]


def _cursor_selected(loader, view, cloud):
    okey = id(view._stream_cursor.owner)
    with loader._cv:
        return set(loader._selected.get((okey, cloud.uid), ()))


def _shown_near(view, point, px, py):
    pix = view._world_to_pixel(point)
    return math.hypot(pix[0] - px, pix[1] - py)


def _ready(view, cloud, loader):
    """Frame, wait for the nodes, frame: the view draws its selection."""
    view.frame()
    lk._settle(loader)
    view.frame()


# ---- The pieces --------------------------------------------------------------------

def test_the_pick_matrix_stretches_the_cursors_window_over_the_clip_square():
    m = vsc._row_major(_persp())
    w, h, px, py, half = 200.0, 150.0, 37.0, 101.0, 16.0
    pick = vsc.pick_matrix(px, py, w, h, half) @ m
    rng = np.random.default_rng(3)
    for _ in range(50):
        p = np.append(rng.uniform(0, 10, 3) * [1, 1, 0.3], 1.0)
        clip = m @ p
        sx = (clip[0] / clip[3] * 0.5 + 0.5) * w
        sy = (1.0 - (clip[1] / clip[3] * 0.5 + 0.5)) * h
        q = pick @ p
        assert q[3] == pytest.approx(clip[3])
        assert q[0] / q[3] == pytest.approx((sx - px) / half, abs=1e-9)
        assert q[1] / q[3] == pytest.approx((py - sy) / half, abs=1e-9)


def test_boxes_near_tells_all_the_boxes_at_once():
    m = vsc._row_major(_persp())
    lo = np.array([[4.0, 4.0, 0.0],      # under the cursor
                   [8.0, 8.0, 0.0],      # off to the side
                   [4.5, 4.5, 30.0],     # behind the eye
                   [4.0, 4.0, 0.5],      # reaching up through the eye
                   [4.9, 4.9, 2.0]])     # under it, all above z = 1
    hi = lo + [[2, 2, 1], [1, 1, 1], [1, 1, 1], [2, 2, 29.5],
               [0.2, 0.2, 1]]
    corners = np.where(pc._CORNER_BITS[None], hi[:, None], lo[:, None])
    assert vsc.boxes_near(corners, m, 200, 200, 100, 100, 8.0).tolist() == \
        [0, 3, 4]
    # Keep z <= 1: the box wholly above is left out, the others are not.
    cut = np.array([[0.0, 0.0, -1.0, 1.0]])
    assert vsc.boxes_near(corners, m, 200, 200, 100, 100, 8.0,
                          cut).tolist() == [0, 3]
    assert vsc.boxes_near(corners[:0], m, 200, 200, 100, 100, 8.0).size == 0


def test_the_nearest_point_of_several_arrays_follows_the_clouds_rule(
        monkeypatch):
    monkeypatch.setattr(pc, "_cloud_kernel", lambda: None)
    m = vsc._row_major(_persp())
    deep = np.array([[5.0, 5.0, 0.0]], np.float32)       # right under it
    high = np.array([[5.4, 5.0, 3.0]], np.float32)       # off, nearer
    far = np.array([[9.0, 9.0, 0.0]], np.float32)
    got = pc.nearest_screen_point_in([far, deep, high], m, 200, 200, 100,
                                     100, 8.0)
    assert got == (2, 0)                    # the layer nearest the eye
    cut = np.array([[0.0, 0.0, -1.0, 1.0]])               # keep z <= 1
    assert pc.nearest_screen_point_in([far, deep, high], m, 200, 200, 100,
                                      100, 8.0, cut) == (1, 0)
    assert pc.nearest_screen_point_in([deep, deep], m, 200, 200, 100, 100,
                                      8.0) == (0, 0)      # equals: in order
    assert pc.nearest_screen_point_in([far, np.empty((0, 3), np.float32)],
                                      m, 200, 200, 100, 100, 8.0) is None
    # One array: what nearest_screen_point says.
    rng = np.random.default_rng(5)
    pts = (rng.random((3000, 3)) * [10, 10, 4]).astype(np.float32)
    want = pc.nearest_screen_point(pts, m, 200, 200, 100, 100, 8.0)
    assert pc.nearest_screen_point_in([pts], m, 200, 200, 100, 100,
                                      8.0) == (0, want)


# ---- The hover snaps to what is drawn ----------------------------------------------

def test_the_hover_snaps_to_a_drawn_nodes_point_not_to_others_in_memory(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    loader.want("x", cloud, [at[D]])        # in memory, never drawn here
    _ready(vp, cloud, loader)
    assert _drawn(vp, cloud) == [at[ROOT], at[B]]
    assert at[D] in cloud.resident
    hit = vp.hover(100, 100)
    assert hit is not None
    assert (hit - V(5.3, 5.0, 0.0)).length() < 1e-5
    # Off every drawn point by more than the reach: nothing.
    assert vp.hover(*vp._world_to_pixel(V(5.0, 9.6, 0.0))) is None
    # The click searches the same nodes.
    assert vp.pick_point_cloud(100, 100) is cloud


def test_the_layer_nearest_the_eye_wins_across_nodes(fake, tmp_path, loader,
                                                     stand_ins):
    cloud, at = _site(tmp_path, {ROOT: [[0.5, 0.5, 0.0]],
                                 C: [[5.4, 5.0, 3.0]], D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[C], at[D]], [64.0, 32.0, 16.0])
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    hit = vp.hover(100, 100)
    # The deeper point is right under the cursor, the higher one 4 px off:
    # the higher one, nearer the eye, in another node.
    assert (hit - V(5.4, 5.0, 3.0)).length() < 1e-5
    assert _shown_near(vp, hit, 100, 100) > 3.0


def test_a_section_cut_leaves_out_what_it_hides(fake, tmp_path, loader,
                                                stand_ins):
    from core.section import SectionPlane
    cloud, at = _site(tmp_path, {ROOT: [[0.5, 0.5, 0.0]],
                                 C: [[5.4, 5.0, 3.0]], D: [[5.2, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[C], at[D]], [64.0, 32.0, 16.0])
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    assert vp.hover(100, 100).z() == pytest.approx(3.0)
    # A cut at 1 m takes away what is above it.
    scene.section_planes.append(SectionPlane(V(0, 0, 1.0), V(0, 0, 1),
                                             active=True))
    assert (vp.hover(100, 100) - V(5.2, 5.0, 0.0)).length() < 1e-5


def test_switch_off_hidden_layer_and_a_moving_cloud_take_no_snap_a_lock_does(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    scene, _h = _scene_with(cloud, POINT_CLOUD_LAYER, locked=True)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    # Locked: never clicked, always snapped to.
    assert vp.pick_point_cloud(100, 100) is None
    assert vp.hover(100, 100) is not None
    set_snap_toggle_enabled("point_cloud", False)
    assert vp.hover(100, 100) is None
    set_snap_toggle_enabled("point_cloud", True)

    class _Moving:
        uses_snap = True

        def moving_cloud_ids(self):
            return {id(cloud)}

    vp.active_tool = _Moving()
    assert vp.hover(100, 100) is None
    vp.active_tool = None
    assert vp.hover(100, 100) is not None
    scene.layer(POINT_CLOUD_LAYER).visible = False
    assert vp.hover(100, 100) is None


def test_a_placed_cloud_snaps_at_its_world_point(fake, tmp_path, loader,
                                                 stand_ins):
    cloud, at = _site(tmp_path, {ROOT: [[0.5, 0.5, 0.0]],
                                 B: [[1.3, -0.7, 0.25]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    # Turned 90° about Z and shifted: local (1.3, -0.7) lands near (5, 5).
    xform = np.eye(4)
    xform[:2, :2] = ((0.0, -1.0), (1.0, 0.0))
    xform[:3, 3] = (5.7123456789, 3.7, 1.5)
    cloud.xform = xform
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    local = cloud.resident[at[B]].positions[0]
    world = cloud.to_world(local)[0]
    hit = vp.hover(*vp._world_to_pixel(V(*world)))
    assert hit is not None
    # Placed in double precision, then handed over as the QVector3D.
    assert (hit.x(), hit.y(), hit.z()) == tuple(
        float(np.float32(v)) for v in world)
    # Where the stored point would be, unplaced, there is nothing.
    assert vp.hover(*vp._world_to_pixel(V(*local))) is None


# ---- The nodes under the resting cursor ----------------------------------------------

def test_the_hover_asks_nothing_of_the_loader_or_the_file(fake, tmp_path,
                                                          held, stand_ins,
                                                          monkeypatch):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    asked = []
    for name in ("want", "release", "trim", "pinned"):
        real = getattr(held, name)
        monkeypatch.setattr(held, name, lambda *a, _n=name, _r=real, **k:
                            (asked.append(_n), _r(*a, **k))[1])
    calls = len(cloud.reader.calls)
    for x in [*range(20, 180, 7), 100]:  # over the cloud, off it, back
        vp.hover(x, 100)
    assert asked == [] and len(cloud.reader.calls) == calls
    assert vp._stream_cursor.timer.isActive()


def test_the_cursor_asks_for_the_finest_nodes_under_it_once_it_rests(
        fake, tmp_path, held, stand_ins, monkeypatch):
    monkeypatch.setattr(cl, "MAX_BATCH_NODES", 2)
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 C: [[9.0, 9.0, 0.0]], D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B], at[C]], [64.0, 32.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.dpr = 1.5
    vp.frame()
    view_prio = held.requested(cloud)
    vp.hover(100, 100)
    assert _cursor_calls(cloud) == []           # not while it moves
    _rest(vp)
    (call,) = _cursor_calls(cloud)
    m = vsc._row_major(_persp())
    want = vsc.pick_matrix(100.0, 100.0, SIZE, SIZE, vsc.CURSOR_WINDOW_PX) @ m
    assert np.allclose(call["mvp"], want)
    size = 2 * vsc.CURSOR_WINDOW_PX * 1.5       # the window's device pixels
    assert call["width"] == call["height"] == size
    assert call["point_budget"] == vsc.CURSOR_POINTS <= 1_000_000
    assert call["min_spacing_px"] == vsc.CURSOR_MIN_SPACING_PX < 1.0
    assert call["survey_offset"] == tuple(ORIGIN) and call["planes"] is None
    # Above every view's: decoded first.
    got = held.requested(cloud)
    assert got[at[D]] >= vsc.CURSOR_PRIORITY > max(
        p for n, p in view_prio.items() if n != at[ROOT])
    with held._cv:
        _job, first = held._next_batch_locked()
    assert first == [at[ROOT], at[D]]
    assert _cursor_selected(held, vp, cloud) == {at[ROOT], at[D]}


def test_a_small_drift_keeps_the_request_a_new_spot_replaces_it(
        fake, tmp_path, held, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]], E: [[8.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    cursor = vp._stream_cursor
    assert cursor.sent == (100.0, 100.0) and cursor.sends == 1
    # Within the window less the snap's reach: nothing new.
    vp.hover(106, 95)
    assert cursor.pending is None and not cursor.timer.isActive()
    # Out of it: a new request once it rests there, replacing the last.
    cloud.reader.cursor_answer = [at[ROOT], at[E]]
    vp.hover(125, 100)
    vp.hover(127, 102)                  # settling: the same spot
    assert cursor.timer.isActive() and cursor.sends == 1
    _rest(vp)
    assert cursor.sent == (127.0, 102.0) and cursor.sends == 2
    assert _cursor_selected(held, vp, cloud) == {at[ROOT], at[E]}
    assert at[D] not in held.requested(cloud)          # no one wants it
    call = _cursor_calls(cloud)[-1]
    m = vsc._row_major(_persp())
    assert np.allclose(call["mvp"], vsc.pick_matrix(
        127.0, 102.0, SIZE, SIZE, vsc.CURSOR_WINDOW_PX) @ m)
    # The camera moved: the same spot is another place, asked again.
    vp.qmvp = _persp(eye=(5.0, 5.0, 25.0))
    vp.hover(127, 102)
    assert cursor.timer.isActive()


def test_a_sweep_asks_for_nothing_until_the_cursor_rests(fake, tmp_path,
                                                         held, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    t0 = time.perf_counter()
    for x in range(64, 131, 11):         # 11 px a move: a new window each
        vp.hover(x, 100)
        _app.processEvents()
    assert time.perf_counter() - t0 < vsc.CURSOR_DELAY_MS / 1000.0
    assert vp._stream_cursor.sends == 0 and _cursor_calls(cloud) == []
    _rest(vp)
    assert vp._stream_cursor.sends == 1 and len(_cursor_calls(cloud)) == 1
    assert vp._stream_cursor.sent[0] == 130.0


def test_leaving_the_view_or_turning_the_snap_off_lets_the_request_go(
        fake, tmp_path, held, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    assert (cloud.uid, at[D]) in held.pinned()
    assert at[D] in held.requested(cloud)
    vp._forget_cursor(now=True)                 # the cursor left the view
    assert _cursor_selected(held, vp, cloud) == set()
    assert (cloud.uid, at[D]) not in held.pinned()
    assert at[D] not in held.requested(cloud)
    assert (cloud.uid, at[ROOT]) in held.pinned()     # the view's, kept
    # Again, then the snap turned off: let go of on the next turn.
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    set_snap_toggle_enabled("point_cloud", False)
    assert vp.hover(100, 100) is None
    assert at[D] in held.requested(cloud)       # not in the mouse move…
    _rest(vp)
    assert at[D] not in held.requested(cloud)   # …but right after
    assert vp._stream_cursor.sent is None
    # A hidden cloud: nothing to search, nothing kept asked for either.
    set_snap_toggle_enabled("point_cloud", True)
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    cloud.visible = False
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] not in held.requested(cloud)


def test_the_cursors_nodes_are_snapped_to_never_drawn_and_resnap_the_view(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    store = vsc.NodeBuffers()
    vp, other = _view(scene, store=store), _view(scene, store=store)
    _ready(vp, cloud, loader)
    other.frame()
    assert (vp.hover(100, 100) - V(5.3, 5.0, 0.0)).length() < 1e-5
    assert vp.resnapped == []
    _rest(vp)
    lk._settle(loader)
    # The finer point came with the hand still: the snap ran again, here
    # only, and found it.
    assert at[D] in cloud.resident
    assert len(vp.resnapped) == 1 and other.resnapped == []
    assert (vp.resnapped[0] - V(5.0, 5.0, 0.0)).length() < 1e-5
    assert vp._stream_cursor.resnaps == 1
    # Snapped to, never drawn: the picture is what the view selects.
    updates = vp.updates
    vp.frame()
    other.frame()
    assert _drawn(vp, cloud) == [at[ROOT], at[B]]
    assert not store.holds(cloud, cloud.resident[at[D]])
    assert vp.updates == updates                # nothing waits to be sent
    assert (vp.hover(100, 100) - V(5.0, 5.0, 0.0)).length() < 1e-5
    # The other view's snap knows nothing of this cursor's nodes.
    other.cursor = (100, 100)
    assert (other.hover(100, 100) - V(5.3, 5.0, 0.0)).length() < 1e-5


def test_cursor_nodes_already_in_memory_resnap_without_a_delivery(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    loader.want("x", cloud, [at[D]])        # another's: in memory, not drawn
    _ready(vp, cloud, loader)
    assert (vp.hover(100, 100) - V(5.3, 5.0, 0.0)).length() < 1e-5
    _rest(vp)
    _app.processEvents()
    assert len(vp.resnapped) == 1
    assert (vp.resnapped[0] - V(5.0, 5.0, 0.0)).length() < 1e-5
    assert [n for _t, n in _Reader.decoded].count(at[D]) == 1


def test_the_cursors_nodes_are_pinned_while_wanted_then_go_first(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    loader.watch(vp)
    _ready(vp, cloud, loader)
    vp.hover(100, 100)
    _rest(vp)
    lk._settle(loader)
    assert (cloud.uid, at[D]) in loader.pinned()
    loader.trim(0)
    assert at[D] in cloud.resident              # wanted: kept
    # The cursor takes no share of the GPU's budget: one view draws.
    assert loader.drawing_views() == [vp]
    assert loader.view_budget(vp) == min(cl.DRAW_POINTS,
                                         cl.GPU_BYTES // cl.GPU_POINT_BYTES)
    vp._forget_cursor(now=True)
    loader.trim(0)
    assert at[D] not in cloud.resident          # let go of
    assert {at[ROOT], at[B]} <= set(cloud.resident)
    assert vp.hover(100, 100) is not None       # the drawn ones still snap


def test_nothing_is_decoded_on_the_ui_thread(fake, tmp_path, loader,
                                            stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    vp.hover(100, 100)
    _rest(vp)
    lk._settle(loader)
    assert at[D] in cloud.resident
    threads = {t for t, _n in _Reader.decoded}
    assert threads and threading.main_thread() not in threads
    assert [n for _t, n in _Reader.decoded].count(at[D]) == 1


def test_a_view_that_goes_takes_its_cursor_request_along(fake, tmp_path,
                                                         held, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    vp._release_streamed_gpu()
    assert held.requested(cloud) == {}
    # A hidden view pins nothing under its cursor either.
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    vp.shown = False
    assert (cloud.uid, at[D]) not in held.pinned()
    vp.shown = True
    vp._forget_cursor(now=True)


def _nodes_held(roots):
    """The decoded nodes reachable from ``roots`` through containers and
    the view's own records (its selections, snap sets and cursor)."""
    kinds = (list, tuple, dict, set, frozenset, vsc._SnapNodes,
             vsc._Selection, vsc._Cursor)
    found, seen, todo = [], set(), list(roots)
    while todo:
        o = todo.pop()
        if o is None or id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, cc.CopcNode):
            found.append(o)
        elif isinstance(o, kinds):
            todo.extend(gc.get_referents(o))
    return found


def _view_records(view):
    return [view._stream_snap, view._stream_sel, view._stream_cursor]


def test_memory_lets_go_of_what_the_view_no_longer_shows(fake, tmp_path,
                                                         loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    vp.hover(100, 100)
    _rest(vp)
    lk._settle(loader)
    assert (vp.hover(100, 100) - V(5.0, 5.0, 0.0)).length() < 1e-5
    assert len(cloud.resident) == 3
    assert len(_nodes_held([dict(cloud.resident)])) == 3   # the walk sees
    # The view's records name nodes, they hold none: its snap sets, its
    # drawn lists, its cursor.
    assert _nodes_held(_view_records(vp)) == []
    # The view hidden: nothing of it pinned, memory lets go of it all.
    vp.shown = False
    loader.trim(0)
    assert cloud.resident == {} and loader.cache.bytes == 0
    vp.shown = True
    assert vp.hover(100, 100) is None           # nothing left to search
    vp._forget_cursor(now=True)
    # Back; then the snap off, the cloud hidden, a frame: the same.
    _ready(vp, cloud, loader)
    assert vp.hover(100, 100) is not None
    set_snap_toggle_enabled("point_cloud", False)
    vp.hover(100, 100)
    _rest(vp)
    cloud.visible = False
    vp.frame()
    assert cloud.uid not in vp._stream_sel
    assert cloud.uid not in (vp._stream_snap or {})
    loader.trim(0)
    assert cloud.resident == {} and loader.cache.bytes == 0
    assert _nodes_held(_view_records(vp)) == []


def test_a_rest_off_the_clouds_box_asks_for_nothing(fake, tmp_path, held,
                                                   stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    # The file's box spans local 0.5..8.5: x = 15 m is ~55 px past it.
    assert vp.hover(190, 100) is None
    cursor = vp._stream_cursor
    assert cursor is None or not cursor.timer.isActive()
    time.sleep(1.5 * vsc.CURSOR_DELAY_MS / 1000.0)
    _app.processEvents()
    assert _cursor_calls(cloud) == []
    # Over it: asked once it rests; off it again: let go of.
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    vp.hover(190, 100)
    _rest(vp)
    assert at[D] not in held.requested(cloud)
    assert vp._stream_cursor.sent is None
    assert len(_cursor_calls(cloud)) == 1


def test_a_window_with_nothing_finer_than_drawn_asks_for_nothing(
        fake, tmp_path, loader, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), B: [[5.3, 5.0, 0.0]],
                                 D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT], at[B]], [64.0, 32.0])
    cloud.reader.cursor_answer = [at[ROOT]]          # the root alone
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    _ready(vp, cloud, loader)
    vp.hover(100, 100)
    _rest(vp)
    cursor = vp._stream_cursor
    assert len(_cursor_calls(cloud)) == 1 and cursor.sent == (100.0, 100.0)
    assert cursor.nodes == {} and _cursor_selected(loader, vp, cloud) == set()
    vp.hover(103, 101)                          # resting there: not again
    assert not cursor.timer.isActive()
    # Elsewhere, all it would bring drawn already: nothing either.
    cloud.reader.cursor_answer = [at[ROOT], at[B]]
    vp.hover(125, 100)
    _rest(vp)
    assert len(_cursor_calls(cloud)) == 2 and cursor.sent == (125.0, 100.0)
    assert cursor.nodes == {} and _cursor_selected(loader, vp, cloud) == set()
    _app.processEvents()
    assert vp.resnapped == []


def test_a_snap_run_again_with_the_mouse_elsewhere_asks_for_nothing(
        fake, tmp_path, held, stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    # The mouse leaves (leaveEvent lets go of the request)…
    vp.inside = False
    vp._forget_cursor(now=True)
    # …and a key runs the snap again where the cursor last was.
    vp._refresh_snap()
    assert not vp._stream_cursor.timer.isActive()
    _app.processEvents()
    assert at[D] not in held.requested(cloud)
    assert vp._stream_cursor.sent is None and len(_cursor_calls(cloud)) == 1
    # A rest timed before the mouse left fires with it gone: nothing.
    vp.inside = True
    vp.hover(100, 100)
    assert vp._stream_cursor.timer.isActive()
    vp.inside = False
    _rest(vp)
    assert vp._stream_cursor.sent is None and len(_cursor_calls(cloud)) == 1
    assert at[D] not in held.requested(cloud)


def test_navigation_mode_lets_the_request_go(fake, tmp_path, held,
                                            stand_ins):
    from views.viewport.interaction import InteractionMixin
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)
    vp._apply_nav_cursor = lambda: None
    InteractionMixin.set_nav_mode(vp, "orbit")
    assert at[D] not in held.requested(cloud)
    assert at[ROOT] in held.requested(cloud)        # the view's, drawn


def test_a_late_teardown_still_lets_both_requests_go(fake, tmp_path, held,
                                                     stand_ins):
    cloud, at = _site(tmp_path, {ROOT: _grid_root(), D: [[5.0, 5.0, 0.0]]})
    cloud.reader.answer = ([at[ROOT]], [64.0])
    cloud.reader.cursor_answer = [at[ROOT], at[D]]
    scene, _h = _scene_with(cloud)
    vp = _view(scene)
    vp.frame()
    vp.hover(100, 100)
    _rest(vp)
    assert at[D] in held.requested(cloud)

    class _Gone:
        """A timer deleted with its view."""

        def stop(self):
            raise RuntimeError("Internal C++ object already deleted.")

        isActive = start = stop

    cursor = vp._stream_cursor
    timers = cursor.timer, cursor.resnap
    cursor.timer = cursor.resnap = _Gone()
    try:
        vp._release_streamed_gpu()
    finally:
        cursor.timer, cursor.resnap = timers
    assert held.requested(cloud) == {}
    assert not [k for k in held.pinned() if k[0] == cloud.uid]


def test_points_not_finite_are_left_out_without_a_warning(monkeypatch):
    import warnings
    m = vsc._row_major(_persp())
    pts = np.array([[np.nan, 5.0, 0.0], [np.inf, 5.0, 0.0],
                    [5.0, -np.inf, 0.0], [5.0, 5.0, np.inf],
                    [5.0, 5.0, 0.0]], np.float32)
    cut = np.array([[0.0, 0.0, -1.0, 1.0]])
    answers = []
    kernels = [None, getattr(_native.available(), "cloud_nearest_px", None)]
    for kernel in kernels:
        if kernel is None and answers:
            continue
        monkeypatch.setattr(pc, "_cloud_kernel", lambda k=kernel: k)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            answers.append(pc.nearest_screen_point_in(
                [pts, pts[::-1].copy()], m, 200, 200, 100, 100, 8.0, cut))
    assert set(answers) == {(0, 4)}


# ---- The Rust module ------------------------------------------------------------------

@pytest.fixture
def kernel():
    mod = _native.available()
    fn = getattr(mod, "cloud_nearest_px", None)
    if fn is None:
        pytest.skip("native module without the linked clouds' snap kernel")
    return fn


def test_the_kernel_gives_the_python_answer(kernel, monkeypatch):
    rng = np.random.default_rng(1920)
    found = 0
    for trial in range(60):
        eye = np.array([rng.uniform(0, 10), rng.uniform(0, 10),
                        rng.uniform(3, 30)])
        q = _persp(eye=tuple(eye)) if trial % 3 else _persp()
        m = vsc._row_major(q)
        if trial % 4 == 0:
            m = vsc._row_major(ts._top(span=12.0, centre=(5.0, 5.0)))
        arrays = []
        for _ in range(int(rng.integers(1, 9))):
            n = int(rng.choice([0, 1, 50, 4000, 40_000]))
            a = (rng.random((n, 3)) * [10, 10, 6]).astype(np.float32)
            if n > 10 and rng.random() < 0.5:
                a[n // 2] = a[n // 3]           # equal points: order counts
            arrays.append(a)
        if rng.random() < 0.3:
            arrays.append(np.asfortranarray(arrays[-1]))   # not contiguous
        planes = None
        if trial % 2:
            planes = rng.normal(size=(int(rng.integers(1, 4)), 4))
            planes[:, 3] = rng.uniform(-2, 8, len(planes))
        px, py = rng.uniform(40, 160, 2)
        monkeypatch.setattr(pc, "_cloud_kernel", lambda: None)
        want = pc.nearest_screen_point_in(arrays, m, 200, 200, px, py, 8.0,
                                          planes)
        monkeypatch.setattr(pc, "_cloud_kernel", lambda: kernel)
        got = pc.nearest_screen_point_in(arrays, m, 200, 200, px, py, 8.0,
                                         planes)
        assert got == want, trial
        found += want is not None
    assert found > 20
    with pytest.raises(ValueError):
        kernel([np.zeros((3, 2), np.float32)], [0.0] * 16, 1, 1, 0, 0, 1)
    with pytest.raises(ValueError):
        kernel([], [0.0] * 15, 1, 1, 0, 0, 1)


@pytest.fixture
def mod():
    m = _native.available()
    if m is None or not hasattr(getattr(m, "CopcReader", None),
                                "select_nodes"):
        pytest.skip("native module with the COPC node selection not built")
    return m


def test_a_real_file_snaps_finer_under_the_resting_cursor(mod, tmp_path,
                                                          loader, stand_ins):
    path = tmp_path / "site.copc.laz"
    ts._real_site(mod, path, n=120_000)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    scene, _h = _scene_with(cloud)
    vp = _view(scene, mvp=ts._top(span=220.0, centre=(100.0, 100.0),
                                  aspect=1.0))
    _ready(vp, cloud, loader)
    levels = np.asarray(cloud.keys)[:, 0]
    drawn = set(_drawn(vp, cloud))
    first = vp.hover(100, 100)
    assert first is not None
    _rest(vp)
    lk._settle(loader)
    asked = set(vp._stream_cursor.nodes[cloud.uid])
    assert levels[list(asked)].max() > levels[list(drawn)].max()
    assert asked <= set(cloud.resident)
    assert set(_drawn(vp, cloud)) == drawn       # never drawn
    assert vp.resnapped and vp.resnapped[-1] is not None
    # Finer: at least as near the cursor, and a point of the file.
    again = vp.hover(100, 100)
    assert _shown_near(vp, again, 100, 100) <= _shown_near(vp, first, 100,
                                                           100) + 1e-9
    local = np.array([again.x(), again.y(), again.z()], np.float32)
    assert any((n.positions == local).all(axis=1).any()
               for n in cloud.resident.values())


def test_a_real_file_asks_nothing_for_a_rest_off_the_cloud(mod, tmp_path,
                                                           loader, stand_ins):
    path = tmp_path / "site.copc.laz"
    ts._real_site(mod, path, n=120_000)
    cloud = cc.load_or_link(path, 1000, offset=tuple(ORIGIN))
    scene, _h = _scene_with(cloud)
    # 2.2 m a pixel: the 200 m site fills the left half of the view.
    vp = _view(scene, mvp=ts._top(span=440.0, centre=(200.0, 100.0),
                                  aspect=1.0))
    _ready(vp, cloud, loader)
    assert vp.hover(190, 100) is None           # x = 398 m: off the site
    cursor = vp._stream_cursor
    assert cursor is None or not cursor.timer.isActive()
    assert vp.hover(50, 100) is not None        # x = 90 m: on it
    _rest(vp)
    lk._settle(loader)
    levels = np.asarray(cloud.keys)[:, 0]
    asked = vp._stream_cursor.nodes[cloud.uid]
    drawn = set(_drawn(vp, cloud))
    assert asked and not drawn & set(asked)     # only what is not drawn
    assert levels[asked].max() > levels[list(drawn)].max()
