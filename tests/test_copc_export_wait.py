# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Exported pictures wait for the linked point clouds' detail (#1920):
views/viewport/export_detail.py, ``render_image``'s ``linked``.

* A picture for a file selects for its own size, camera and cut, within
  ``CopcLoader.export_budget``; with an ``ExportDetail`` it waits for what
  it selected and draws again — the picture is that full selection.
* Its frame sends everything it draws to the GPU at once; its request is
  pinned above every view while the export lasts and let go of after,
  also on Cancel and on an error.
* No wait and no bar without a linked cloud or with all of it loaded; the
  bar only after a moment; Cancel stops the export; the time limit draws
  what came and says so; a cloud with no file, a closed loader or nodes
  known bad never make it wait.
* The composer's frames on screen never wait: they ask, and the frame is
  drawn again when its nodes come. A video waits frame by frame under its
  own bar; a document thumbnail never waits.
* Each picture has its own selection and request, also one drawn inside
  another's wait; what views, previews and an export pin together stays
  within the GPU's and memory's budgets — an export never less than a
  view's share, and incomplete when held well below what its pixels want;
  a preview is pinned before memory is trimmed and goes at a view's upload
  pace.
* A picture waits with the scene as it is on screen (its state applied
  only to draw it) and is drawn again with the same selection; the wait
  runs the events, but no user input without the export's bar up over
  every window (the video's is up before its first frame). A video frame
  after a wait shows all it showed before; the composer is on the sheet on
  show while another's frame waits.
* An export that can show a linked cloud is busy from its start: the AI
  bridge's calls and the composer's frames on screen wait for its end, in
  the order asked — auto-save and timers do not — and the scenes playing
  stop; one of a model without any is as it always was. An export dropped
  without being closed holds nothing; what fails after it is logged. The
  composer asks for the file first and paints the pictures its export
  drew. An AI bridge call's pictures share one deadline; a Cancel is no
  error that an ``except Exception`` takes.

The logic runs on FAKES (tests/test_copc_stream.py's reader that selects,
a stand-in view running the real ``render_image``); the tests at the end
read real COPC files and skip without the Rust module, the last draws in
a real GL view and skips where Qt has none."""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402
from PySide6.QtGui import QImage, QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from core.history import AddPointCloudCommand  # noqa: E402
from core.i18n import tr  # noqa: E402
from core.scene import Scene  # noqa: E402
from georef import copc_cloud as cc  # noqa: E402
from georef import copc_loader as cl  # noqa: E402
from tests import test_copc_linked as lk  # noqa: E402
from tests import test_copc_stream as st  # noqa: E402
from tests.test_copc_stream import (fake, loader, mod,  # noqa: E402,F401
                                    stand_ins)
from views.viewport import export_detail as ed  # noqa: E402
from views.viewport import streamed_clouds as vsc  # noqa: E402
from views.viewport.export_detail import (ExportCancelled,  # noqa: E402
                                          ExportDetail, PreviewDetail,
                                          linked_kw)
from views.viewport.gl_setup import GLSetupMixin  # noqa: E402

_app = QApplication.instance() or QApplication([])


# ---- A view running the real render_image, with no GL behind it -------------------

class _Context:
    """A current context, as far as ``_export_pass`` asks."""

    @staticmethod
    def currentContext():  # noqa: N802 — Qt's
        return object()


class _Fbo:
    def __init__(self, image):
        self.image = image

    def toImage(self):  # noqa: N802 — Qt's
        return QImage(self.image)


@pytest.fixture
def gl(monkeypatch, stand_ins):
    from PySide6 import QtGui
    monkeypatch.setattr(QtGui, "QOpenGLContext", _Context)
    return stand_ins


def _picture_view(scene, store, size=(800, 600), mvp=None):
    """``StreamedCloudMixin`` + ``PointCloudMixin`` with
    ``GLSetupMixin.render_image`` and ``_export_pass`` as they are: its
    ``paintGL`` draws the point clouds alone, and notes each picture."""
    from core.camera import OrbitCamera
    from views.viewport.pointclouds import PointCloudMixin

    class _VP(vsc.StreamedCloudMixin, PointCloudMixin):
        _gl = lk._Any()
        _program = lk._Any()
        render_image = GLSetupMixin.render_image
        _export_pass = GLSetupMixin._export_pass

        def __init__(self):
            self.scene = scene
            self.camera = OrbitCamera()
            self.updates = 0
            self.shown = True
            self.fb = size
            self.dpr = 1.0
            self.mvp = st._top() if mvp is None else mvp
            self.passes = []        # (export size, policy) of each paintGL
            self.explode = None     # paintGL raises from this pass on
            self.enabled = True
            self.held = []
            self._scene_fbo = None
            self._fbo_size = None

        # As tests/test_copc_stream.py's stand-in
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

        # What render_image asks of a QOpenGLWidget
        def width(self):
            return self.fb[0]

        def height(self):
            return self.fb[1]

        def window(self):
            return None

        def makeCurrent(self):
            pass

        def doneCurrent(self):
            pass

        def updatesEnabled(self):
            return self.enabled

        def setUpdatesEnabled(self, on):
            self.enabled = bool(on)
            self.held.append(self.enabled)

        def paintGL(self):
            if self.explode is not None and len(self.passes) >= self.explode:
                raise RuntimeError("the driver fell over")
            self.passes.append((self._export_size, self._stream_export))
            self._render_point_clouds(self.mvp)
            w, h = self._export_size or self.fb
            image = QImage(w, h, QImage.Format_RGB32)
            image.fill(0)
            self._scene_fbo = _Fbo(image)

    return _VP()


def _site(tmp_path, monkeypatch, name="scan", **kw):
    """A cloud of 341 nodes of 100 points (5 levels) linked into a scene,
    and a view of it 800 × 600 whose share is 2 000 points: on screen it
    selects 20 nodes, a picture 1600 × 1200 — four times the pixels —
    80."""
    monkeypatch.setattr(cl, "DRAW_POINTS", 2000)
    cloud = st._cloud(tmp_path, name=name,
                      nodes=st._quadtree(levels=5, n=10), **kw)
    scene, history = st._scene_with(cloud)
    vp = _picture_view(scene, vsc.NodeBuffers())
    vp._keep = history
    return cloud, vp


def _slow(monkeypatch, seconds):
    """The fake reader takes ``seconds`` a batch."""
    real = lk._FakeReader.decode_many

    def slow(self, nodes, survey_offset=None, *, errors="raise"):
        time.sleep(seconds)
        return real(self, nodes, survey_offset, errors=errors)

    monkeypatch.setattr(st._SelReader, "decode_many", slow)


def _budget(detail, view) -> tuple:
    """``(points, wanted)`` the last picture of ``view`` selected within."""
    picture = detail._last[view]
    return picture.budget, picture.wanted


def _done(cloud) -> int:
    """The points of ``cloud`` in memory, of the picture's 80 nodes."""
    return sum(n.count for i, n in cloud.resident.items() if i < 80)


def _own_held_loader(monkeypatch):
    """A loader that brings nothing (closed: its thread never starts)."""
    own = st._held(cl.CopcLoader())
    monkeypatch.setattr(cl, "copc_loader", lambda: own)
    return own


# ---- One picture --------------------------------------------------------------------

def test_an_export_waits_and_draws_all_it_selects_at_its_size(
        fake, tmp_path, loader, gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    # With no policy: what memory holds (nothing) and nothing asked for.
    vp.render_image(1600, 1200, overlays=False)
    plain = vp._stream_export_sel[cloud.uid]
    assert len(plain.order) == 80 and plain.drawn == []
    assert loader.requested(cloud) == {}
    vp.passes.clear()
    calls = len(cloud.reader.calls)
    with ExportDetail(dialog=False) as detail:
        image = vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert image is not None and image.size().toTuple() == (1600, 1200)
    # Selected once: the second draw is of the same selection.
    assert len(cloud.reader.calls) == calls + 1 and detail.reselected == 0
    sel = detail.selections(vp)[cloud.uid]
    # The picture selected for its own size, within the export's budget…
    call = cloud.reader.calls[-1]
    assert (call["width"], call["height"]) == (1600, 1200)
    assert call["point_budget"] == 8000
    expected, _sp = cloud.reader.select_nodes(
        call["mvp"], 1600, 1200, point_budget=8000)
    # …and drew all of it, in the second of its two pictures.
    assert sel.order == expected.tolist()
    assert sel.drawn == sel.order and len(sel.drawn) == 80
    assert vp.stream_stats["drawn_points"] == 8000
    assert [p for p, _d in vp.passes] == [(1600, 1200)] * 2
    picture = vp.passes[0][1]
    assert picture.sels is detail.selections(vp)    # both passes: one picture
    assert all(d is picture for _p, d in vp.passes)
    assert detail.waited == 1 and detail.pictures == 1
    assert not detail.incomplete and not detail.cancelled
    # The view on screen keeps its own: 20 nodes, its share.
    st._frame(vp)
    assert len(vp._stream_sel[cloud.uid].order) == 20
    assert vp._stream_export is None and vp._export_size is None
    # It waited with the view as it is on screen: nothing to hide.
    assert vp.enabled and vp.held == []


def test_the_export_budget_scales_with_the_pixels_within_its_caps(
        fake, tmp_path, loader, monkeypatch):
    view = st._Owner()
    view._fb_size = lambda: (1600, 1000)
    gpu = cl.GPU_BYTES // cl.GPU_POINT_BYTES                 # 10 M points
    assert cl.EXPORT_POINTS == 8_000_000
    # No view drawing: the share (3 M), times the pixels, at most 8 M.
    assert loader.export_budget(view, 1600, 1000) == 3_000_000
    assert loader.export_budget(view, 800, 500) == 3_000_000  # never less
    assert loader.export_budget(view, 2000, 1250) == round(3e6 * 1.5625)
    assert loader.export_points(view, 4000, 3000) == (8_000_000, 8_000_000)
    # Other owners pin points: the picture gets what they leave (the
    # counts stand for big nodes: 3 M points a view's selection).
    cloud = st._cloud(tmp_path)
    counts = np.zeros(len(cloud.keys), np.int64)
    counts[0], counts[1], counts[2] = 3_000_000, 2_000_000, 100
    cloud.counts = counts
    others = [st._Owner() for _ in range(3)]
    st._held(loader)
    loader.want(others[0], cloud, [0])
    assert loader.room(None) == gpu - 3_000_000
    assert loader.export_budget(view, 4000, 3000) == gpu - 3_000_000
    loader.want(others[1], cloud, [0])
    assert loader.export_budget(view, 4000, 3000) == gpu - 6_000_000
    loader.want(others[2], cloud, [1])
    # 2 M left beside the three — but never less than a view's share:
    # 2.5 M, four sharing (the three and this one), more than is left.
    assert loader.room(None) == gpu - 8_000_000
    assert loader.export_points(view, 4000, 3000) == (2_500_000, 8_000_000)
    # Its own request is no other's; a hidden owner pins nothing.
    mine = st._Owner()
    mine.draws = False                  # an export's picture: no view
    loader.want(mine, cloud, [1])
    assert loader.room(None) == 0
    assert loader.room(mine) == gpu - 8_000_000
    # Nothing left at all: still the share (review: four views drawing
    # their 2.5 M each left a picture nothing but the root).
    assert loader.export_budget(view, 4000, 3000) == 2_500_000
    mine.shown = False
    assert loader.room(None) == gpu - 8_000_000
    loader.release(mine)
    # Its own view drawing on screen keeps its selection beside the
    # picture — but not under the view's own camera (``same``): then the
    # picture's nodes are the view's and finer ones.
    for o in others:
        loader.release(o)
    loader.want(view, cloud, [0])
    assert loader.export_budget(view, 4000, 3000) == gpu - 3_000_000
    assert loader.export_budget(view, 4000, 3000, same=True) == 8_000_000
    loader.release(view)
    # Memory's budget counts too: what is pinned must fit both.
    monkeypatch.setattr(cl, "RAM_BYTES", 92_000_000)        # 4 M points
    assert loader.pin_points() == 4_000_000
    assert loader.export_budget(view, 4000, 3000) == 4_000_000
    monkeypatch.setattr(cl, "RAM_BYTES", 320_000_000)
    assert loader.export_budget(view, 4000, 3000) == 8_000_000
    # The cap is a setting, as the other budgets.
    from PySide6.QtCore import QSettings
    settings = QSettings()
    try:
        settings.setValue("pointcloud/stream_export_points", "2500000")
        cl.reload_budgets()
        assert cl.budget("EXPORT_POINTS") == 2_500_000
        assert loader.export_budget(view, 4000, 3000) == 3_000_000
        settings.setValue("pointcloud/stream_export_points", "6000000")
        cl.reload_budgets()
        assert loader.export_budget(view, 4000, 3000) == 6_000_000
    finally:
        settings.remove("pointcloud/stream_export_points")
        cl.reload_budgets()
        with loader._cv:
            loader._wanted.clear()


def test_beside_views_that_fill_the_budgets_an_export_keeps_a_share(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) four views drawing their 2.5 M each left an export nothing
    but the root, and the export said nothing of it. Now it keeps a
    view's share, says it is incomplete when that left out what its pixels
    want, and under the view's own camera takes the view's points too.
    (Decided) held at 75 % of what it wants or more it is not said: no
    coarser to see."""
    cloud, vp = _site(tmp_path, monkeypatch)        # 341 nodes of 100
    gpu = 8_000
    monkeypatch.setattr(cl, "GPU_BYTES", gpu * cl.GPU_POINT_BYTES)
    others = [st._Owner() for _ in range(4)]
    for k, other in enumerate(others):              # 2 000 each: all of it
        loader.want(other, cloud, range(85 + 20 * k, 105 + 20 * k))
    assert loader.room(None) == 0
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    # Five sharing (the four and this view): 1 600, of the 6 400 wanted.
    assert _budget(detail, vp) == (1600, 6400)
    sel = detail.selections(vp)[cloud.uid]
    assert len(sel.order) == 16 and sel.drawn == sel.order
    assert detail.incomplete                        # and it says so
    # Room for all it wants: complete.
    for other in others:
        loader.release(other)
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert _budget(detail, vp) == (8000, 8000)
    assert not detail.incomplete
    # The view drawing on screen beside one other: under another camera
    # the picture leaves the view its 2 000; under the view's own, those
    # are the picture's coarsest nodes, pinned once. Half the 8 000 its
    # pixels want is said; three quarters is not.
    loader.want(others[0], cloud, range(85, 105))
    st._frame(vp)
    assert _owner_points(loader, vp) == 2000
    for mvp, budget, short in ((st._top(span=st.SIDE / 2), 4000, True),
                               (st._top(), 6000, False)):
        vp.mvp = mvp
        with ExportDetail(dialog=False) as detail:
            vp.render_image(1600, 1200, overlays=False, linked=detail)
        assert _budget(detail, vp) == (budget, 8000)
        assert detail.incomplete is short
    st._settle(loader)


def test_a_picture_sends_all_it_draws_in_its_one_frame(
        fake, tmp_path, loader, gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    keeper = st._Owner()
    loader.want(keeper, cloud, range(len(cloud.keys)))
    st._settle(loader)                              # all in memory
    loader.release(keeper)
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 150)   # a node and a half
    st._frame(vp)
    assert vp.stream_stats["waiting"]               # on screen: capped
    assert vp._node_buffers().sent["positions"] == 1
    vp.updates = 0
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    sel = detail.selections(vp)[cloud.uid]
    assert sel.drawn == sel.order and len(sel.order) == 80
    assert len(vp.passes) == 1 and detail.waited == 0     # nothing to wait for
    assert not vp.stream_stats["waiting"]
    assert vp.stream_stats["uploaded_points"] == 7900     # the 79 not sent yet
    assert vp.updates == 1                          # render_image's own, alone


def test_the_exports_request_is_pinned_above_the_views_and_let_go_of_after(
        fake, tmp_path, loader, gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    st._frame(vp)                                   # the view asks too
    seen = {}
    real = ExportDetail._pump

    def pump(self, *a):
        if not seen:
            seen["pinned"] = loader.pinned()
            seen["asked"] = loader.requested(cloud)
            seen["drawing"] = loader.drawing_views()
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump)
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
        order = detail.selections(vp)[cloud.uid].order
        mine = {(cloud.uid, n) for n in order}
        # The picture is drawn: its request let go of at once.
        view = set(vp._stream_sel[cloud.uid].order)
        assert loader.pinned() == {(cloud.uid, n) for n in view}
    assert mine <= seen["pinned"]                   # while it waited
    above = [p for n, p in seen["asked"].items() if n not in view]
    assert above and min(above) >= ed.EXPORT_PRIORITY
    assert seen["drawing"] == [vp]                  # the picture draws nothing on screen
    # Only the view's own selection is pinned now.
    assert loader.pinned() == {(cloud.uid, n) for n in view}


def test_cancel_and_errors_let_the_request_go_too(fake, tmp_path, loader, gl,
                                                 monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.05)
    with pytest.raises(ExportCancelled):
        with ExportDetail(dialog=False, cancelled=lambda: True) as detail:
            vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert detail.cancelled and detail.waited == 1
    assert loader.pinned() == set() and loader.requested(cloud) == {}
    assert vp.enabled and vp._stream_export is None
    # The driver fails on the picture drawn after the wait.
    vp.passes.clear()
    vp.explode = 1
    with pytest.raises(RuntimeError):
        with ExportDetail(dialog=False) as detail:
            vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert loader.pinned() == set() and loader.requested(cloud) == {}
    assert vp.enabled and vp._stream_export is None
    assert vp._export_size is None


def test_no_wait_and_no_bar_without_linked_clouds_or_with_all_loaded(
        fake, tmp_path, loader, gl, monkeypatch):
    monkeypatch.setattr(ed, "DIALOG_DELAY_MS", 0)
    # No linked cloud: render_image is asked as it always was.
    empty = _picture_view(Scene(), vsc.NodeBuffers())
    with ExportDetail() as detail:
        assert linked_kw(empty, detail) == {}
        empty.render_image(640, 480, overlays=False,
                           **linked_kw(empty, detail))
    assert detail.pictures == 0 and detail._dlg is None
    assert linked_kw(empty, None) == {}
    # All of it in memory: one picture, no wait, no bar.
    cloud, vp = _site(tmp_path, monkeypatch)
    keeper = st._Owner()
    loader.want(keeper, cloud, range(len(cloud.keys)))
    st._settle(loader)
    loader.release(keeper)
    assert linked_kw(vp, detail) == {"linked": detail}
    t0 = time.monotonic()
    with ExportDetail() as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
        assert detail._dlg is None
    assert time.monotonic() - t0 < 1.0
    assert len(vp.passes) == 1 and detail.waited == 0
    assert detail.waited_s == 0.0 and not detail.incomplete
    assert QApplication.overrideCursor() is None


def test_the_bar_shows_only_after_a_moment_and_its_cancel_stops_it(
        fake, tmp_path, loader, gl, monkeypatch):
    _slow(monkeypatch, 0.04)
    # A short wait: no bar.
    monkeypatch.setattr(ed, "DIALOG_DELAY_MS", 60_000)
    cloud, vp = _site(tmp_path, monkeypatch)
    with ExportDetail(title="Export Image") as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
        assert detail.waited == 1 and detail._dlg is None
    # A longer one: the bar, modal over everything, with Cancel.
    _slow(monkeypatch, 0.1)
    monkeypatch.setattr(ed, "DIALOG_DELAY_MS", 150)
    cloud2, vp2 = _site(tmp_path, monkeypatch, name="other")
    seen = []
    real = ExportDetail._pump

    def pump(self, *a):
        dlg = self._dlg
        seen.append((dlg is not None and dlg.isVisible(), self._input_ok()))
        if dlg is not None and dlg.isVisible():
            assert dlg.windowModality() == Qt.ApplicationModal
            assert dlg.windowTitle() == "Export Image"
            assert dlg.labelText() == tr(
                "Loading point cloud detail for the picture: {done:,} of "
                "{total:,} points", done=_done(cloud2), total=8000)
            assert QApplication.overrideCursor().shape() == Qt.ArrowCursor
            dlg.cancel()
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump)
    t0 = time.monotonic()
    with pytest.raises(ExportCancelled):
        with ExportDetail(title="Export Image") as detail:
            vp2.render_image(1600, 1200, overlays=False, linked=detail)
    shown = [s for s, _i in seen]
    assert not shown[0] and shown[-1]               # after a moment
    first = shown.index(True)
    assert first == len(shown) - 1 and detail.waited_s >= 0.15
    # No event runs until the bar is up to answer it.
    assert all(not i for s, i in seen[:first]) and seen[first][1]
    assert detail.cancelled and detail._dlg is None
    assert QApplication.overrideCursor() is None
    assert time.monotonic() - t0 < 5
    assert loader.requested(cloud2) == {}


def test_a_cancel_in_the_tick_that_brings_the_rest_still_cancels(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) the wait asked whether anything was still lacking before
    whether its bar was cancelled: a Cancel taken in the very tick that
    brought the rest of the detail was not seen, and the picture was made
    and written all the same. A slow tick on a busy machine (the native GL
    run) failed the test above so."""
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.01)
    monkeypatch.setattr(ed, "DIALOG_DELAY_MS", 0)
    real = ExportDetail._pump

    def pump(self, ldr, timeout):
        dlg = self._dlg
        if dlg is not None and dlg.isVisible() and not dlg.wasCanceled():
            dlg.cancel()                    # the click, and in the same
            end = time.monotonic() + 10     # tick the rest of the detail
            while ldr.stats["nodes"] < 80:
                assert time.monotonic() < end
                time.sleep(0.005)
        real(self, ldr, timeout)

    monkeypatch.setattr(ExportDetail, "_pump", pump)
    with pytest.raises(ExportCancelled):
        with ExportDetail(title="Export Image") as detail:
            vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert _done(cloud) == 8000                     # all of it had come
    assert detail.cancelled and detail._dlg is None
    assert len(vp.passes) == 1                      # none drawn after
    assert loader.requested(cloud) == {}


def test_the_time_limit_draws_what_came_and_says_so(fake, tmp_path, loader,
                                                    gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.1)                         # 8 nodes a tenth
    with ExportDetail(dialog=False, limit_s=0.45) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    sel = detail.selections(vp)[cloud.uid]
    assert detail.incomplete and detail.waited == 1
    assert 0.4 <= detail.waited_s < 3
    assert 0 < len(sel.drawn) < len(sel.order)      # what came, drawn
    assert set(sel.drawn) <= set(cloud.resident)
    assert len(vp.passes) == 2


def test_nothing_is_waited_for_that_will_not_come(fake, tmp_path, gl,
                                                  monkeypatch):
    own = _own_held_loader(monkeypatch)
    try:
        # A loader that brings nothing: drawn at once with what there is.
        cloud, vp = _site(tmp_path, monkeypatch)
        t0 = time.monotonic()
        with ExportDetail(dialog=False) as detail:
            vp.render_image(1600, 1200, overlays=False, linked=detail)
        assert time.monotonic() - t0 < 0.5
        assert detail.incomplete and len(vp.passes) == 1
        assert detail.selections(vp)[cloud.uid].drawn == []
        # No file (missing, no engine, unreadable): no linked cloud the
        # picture selects — nothing waited for, nothing incomplete.
        for status in (cc.MISSING, cc.NO_ENGINE, cc.UNREADABLE):
            cloud.detach(status, "test")
            vp.passes.clear()
            t0 = time.monotonic()
            with ExportDetail(dialog=False) as detail:
                vp.render_image(1600, 1200, overlays=False, linked=detail)
            assert time.monotonic() - t0 < 0.5
            assert len(vp.passes) == 1 and detail.waited == 0
            assert not detail.incomplete and detail.selections(vp) == {}
            assert ed.missing(vp, {cloud.uid: vsc._Selection()}) == []
    finally:
        own.close()
        own.deleteLater()


def test_nodes_known_bad_are_not_waited_for(fake, tmp_path, loader, gl,
                                            monkeypatch):
    # The view's 20 nodes read; every other node of the file damaged.
    bad = set(range(20, 341))
    cloud, vp = _site(tmp_path, monkeypatch, bad=bad)
    st._frame(vp)
    st._settle(loader)
    assert set(cloud.resident) == set(range(20)) and not cloud.bad_nodes
    # Not known yet: the picture waits for the loader to say so, and is
    # then complete — what it lacks cannot be had — with no second draw.
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    sels = detail.selections(vp)
    assert detail.waited == 1 and not detail.incomplete
    assert len(vp.passes) == 1 and len(sels[cloud.uid].drawn) == 20
    assert set(sels[cloud.uid].order) - set(range(20)) <= cloud.bad_nodes
    # Known: no wait at all.
    vp.passes.clear()
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert detail.waited == 0 and len(vp.passes) == 1


def test_a_document_thumbnail_never_waits_nor_asks(fake, tmp_path, loader,
                                                   gl, monkeypatch):
    from views import document_thumbnail
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.5)
    t0 = time.monotonic()
    image = document_thumbnail._render(vp, 256)
    assert image is not None and time.monotonic() - t0 < 0.4
    assert vp.passes == [((256, 256), None)]
    assert loader.requested(cloud) == {}


# ---- A preview: asks, never waits ------------------------------------------------

def test_a_preview_asks_never_waits_and_hears_when_its_nodes_come(
        fake, tmp_path, loader, gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.02)
    came = []
    preview = PreviewDetail(lambda: came.append(1))
    t0 = time.monotonic()
    vp.render_image(1600, 1200, overlays=False, linked=preview)
    assert time.monotonic() - t0 < 0.3 and len(vp.passes) == 1
    sel = preview.selections(vp)[cloud.uid]
    assert preview.outstanding and sel.drawn == []
    assert set(loader.requested(cloud)) == set(sel.order)
    finite = [p for p in loader.requested(cloud).values() if np.isfinite(p)]
    assert finite and max(finite) < ed.EXPORT_PRIORITY   # the views' scale
    assert {(cloud.uid, n) for n in sel.order} <= loader.pinned()
    st._settle(loader)
    assert came                                     # told: draw it again
    vp.render_image(1600, 1200, overlays=False, linked=preview)
    assert sel.drawn == sel.order
    # All drawn: its request let go of, nothing pinned for it any more.
    assert not preview.outstanding and loader.pinned() == set()
    preview.close()


def _pinned_points(loader, cloud) -> int:
    return sum(int(cloud.counts[n]) for _u, n in loader.pinned())


def _owner_points(loader, owner) -> int:
    with loader._cv:
        key = loader._owner_key(owner, make=False)
        return sum(p for (k, _u), p in loader._selected_points.items()
                   if k == key)


def test_a_preview_keeps_what_it_draws_and_goes_at_a_views_pace(
        fake, tmp_path, loader, gl, monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    keeper = st._Owner()
    loader.want(keeper, cloud, range(len(cloud.keys)))
    st._settle(loader)                              # all 341 in memory
    loader.release(keeper)
    nbytes = cloud.resident[0].nbytes
    # Memory for 50 nodes: the preview asks for 20 it has (its share), and
    # memory is trimmed as it asks — never of those.
    monkeypatch.setattr(cl, "RAM_BYTES", 50 * nbytes)
    came = []
    preview = PreviewDetail(lambda: came.append(1))
    vp.render_image(1600, 1200, overlays=False, linked=preview)
    sel = preview.selections(vp)[cloud.uid]
    assert len(sel.order) == 20 and set(sel.order) <= set(cloud.resident)
    assert sel.drawn == sel.order and came == []
    assert loader.cache.bytes <= 50 * nbytes
    assert not preview.outstanding and loader.pinned() == set()   # let go of
    preview.close()
    # Sent at a view's pace: a node a picture, drawn again until all is.
    monkeypatch.setattr(cl, "RAM_BYTES", 320_000_000)
    cloud, vp = _site(tmp_path, monkeypatch, name="other")
    loader.want(keeper, cloud, range(len(cloud.keys)))
    st._settle(loader)
    loader.release(keeper)
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 150)   # a node and a half
    came.clear()
    preview = PreviewDetail(lambda: came.append(1))
    renders = 0
    while True:
        vp.render_image(1600, 1200, overlays=False, linked=preview)
        renders += 1
        assert vp.stream_stats["uploaded_points"] <= 150
        sel = preview.selections(vp)[cloud.uid]
        if not preview.outstanding:
            break
        assert {(cloud.uid, n) for n in sel.order} <= loader.pinned()
        assert renders < 100
    assert renders == 20 and sel.drawn == sel.order
    assert len(came) == renders - 1                 # told each time: again
    preview.close()


def test_previews_an_export_and_views_never_pin_past_the_budgets(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) each frame on screen took an export's budget: three at
    300 dpi pinned several times the GPU's."""
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.02)
    gpu = 10_000                                    # points: 5 views' shares
    monkeypatch.setattr(cl, "GPU_BYTES", gpu * cl.GPU_POINT_BYTES)
    monkeypatch.setattr(cl, "RAM_BYTES", gpu * cl.RAM_POINT_BYTES)
    monkeypatch.setattr(cl, "UPLOAD_POINTS", 500)

    def check():
        assert _pinned_points(loader, cloud) <= gpu
        assert loader.cache.bytes <= cl.RAM_BYTES

    st._frame(vp)                                   # the view: its 2 000
    assert _owner_points(loader, vp) == 2000
    check()
    cams = [st._top(span=st.SIDE / 2, centre=c)
            for c in ((st.SIDE / 4, st.SIDE / 4),
                      (st.SIDE * 0.75, st.SIDE / 4),
                      (st.SIDE / 4, st.SIDE * 0.75))]
    previews = [PreviewDetail() for _ in cams]
    pictures = []
    for preview, mvp in zip(previews, cams):
        vp.mvp = mvp
        vp.render_image(1600, 1200, overlays=False, linked=preview)
        pictures.append(vp.passes[-1][1])
        check()
    # One view's part, shared as they ask: 2 000, then 1 000, then 666.
    assert [_owner_points(loader, p) for p in pictures] == [2000, 1000, 600]
    for preview, mvp in zip(previews, cams):        # drawn again: even
        vp.mvp = mvp
        vp.render_image(1600, 1200, overlays=False, linked=preview)
        check()
    assert all(p.outstanding for p in previews)
    together = sum(_owner_points(loader, p) for p in pictures)
    assert together <= 2000
    # An export beside them: what the others leave, its uploads uncapped.
    seen = []
    real = ExportDetail._pump

    def pump(self, *a):
        seen.append(_pinned_points(loader, cloud))
        check()
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump)
    vp.mvp = st._top()
    with ExportDetail(dialog=False) as detail:
        vp.render_image(4000, 3000, overlays=False, linked=detail)
    # Under the view's own camera: the view's 2 000 are the picture's too.
    room = gpu - together
    assert _budget(detail, vp) == (room, 50_000)
    sel = detail.selections(vp)[cloud.uid]
    assert sum(int(cloud.counts[n]) for n in sel.order) <= room
    assert seen and max(seen) <= gpu
    assert detail.incomplete            # 8 200 of the 50 000 its pixels want
    assert vp.stream_stats["uploaded_points"] > 500
    check()
    st._settle(loader)
    check()


def test_a_picture_drawn_inside_anothers_wait_is_its_own(fake, tmp_path,
                                                         loader, gl,
                                                         monkeypatch):
    """(Review) a page's picture drawn in the wait's event loop under the
    same export took over its request and its selection: the export came
    out with 20 of its 80 nodes."""
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.05)
    seen = {}
    real = ExportDetail._pump

    def pump(self, *a):
        if not seen:
            seen["outer"] = vp.passes[-1][1]
            keep = vp.mvp
            vp.mvp = st._top(span=st.SIDE / 3,
                             centre=(st.SIDE * 0.8, st.SIDE * 0.8))
            try:
                vp.render_image(200, 150, overlays=False, linked=self)
                seen["inner"] = vp.passes[-1][1]
                vp.render_image(200, 150, overlays=False)   # one that asks nothing
            finally:
                vp.mvp = keep
            seen["asked"] = set(loader.requested(cloud))
            seen["resident"] = set(cloud.resident)
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump)
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    outer, inner = seen["outer"], seen["inner"]
    sel = outer.sels[cloud.uid]
    assert len(sel.order) == 80 and sel.drawn == sel.order
    assert not detail.incomplete and detail.pictures == 2
    assert inner is not outer and inner.sels[cloud.uid] is not sel
    # The outer picture's request outlived the inner one's.
    lacking = {n for n in sel.order if n not in seen["resident"]}
    assert lacking and lacking <= seen["asked"]
    assert loader.pinned() == set() and vp.enabled


class _Forward(type):
    def __getattr__(cls, name):
        return getattr(QCoreApplication, name)


class _Flags(metaclass=_Forward):
    """``QCoreApplication`` as the wait sees it: ``processEvents``' flags
    noted, the events run."""

    asked: list = []

    @staticmethod
    def processEvents(*args):  # noqa: N802 — Qt's
        _Flags.asked.append(args[0] if args else None)
        QCoreApplication.processEvents(*args)


def test_a_wait_runs_the_events_but_no_input_without_a_modal_bar(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) the wait ran no event loop — the window went "not
    responding" — or, under the video's bar, ran input before the bar
    showed. Now it runs the events, and input only with a bar over every
    window on screen."""
    from PySide6 import QtCore
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QProgressDialog
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.05)
    monkeypatch.setattr(QtCore, "QCoreApplication", _Flags)
    _Flags.asked = []
    ran = []
    QTimer.singleShot(0, lambda: ran.append(("posted", ed.busy())))
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: ran.append(("timer", ed.busy())))
    timer.start(1)
    with ExportDetail(dialog=False) as detail:
        vp.render_image(1600, 1200, overlays=False, linked=detail)
    assert detail.waited == 1 and not detail.incomplete
    # The window's events ran inside the wait — its user input did not.
    assert sorted(ran) == [("posted", True), ("timer", True)]
    assert _Flags.asked and set(_Flags.asked) == {
        QEventLoop.ExcludeUserInputEvents}
    # A caller's bar (the video's, given): input only while it is up over
    # every window — not hidden, not modal to its window alone. A wait with
    # no bar given (the AI bridge's) takes none, whatever modal is up; one
    # with its own bar only while that is up.
    win = QWidget()
    win.show()
    try:
        for modality, shown, ok in ((Qt.ApplicationModal, False, False),
                                    (Qt.WindowModal, True, False),
                                    (Qt.ApplicationModal, True, True)):
            bar = QProgressDialog("", "Cancel", 0, 100, win)
            bar.setWindowModality(modality)
            if shown:
                bar.show()
            video = ExportDetail(dialog=False, cancelled=bar.wasCanceled,
                                 bar=bar)
            assert video._input_ok() is ok
            assert ExportDetail(dialog=False)._input_ok() is False
            assert ExportDetail(dialog=False, cancelled=bar.wasCanceled
                                )._input_ok() is False
            assert ExportDetail(win)._input_ok() is False
            bar.close()
            bar.deleteLater()
        # Another window's modal up, the video's bar not (yet): none.
        other = QProgressDialog("", "Cancel", 0, 100, win)
        other.setWindowModality(Qt.ApplicationModal)
        other.show()
        hidden = QProgressDialog("", "Cancel", 0, 100, win)
        hidden.setWindowModality(Qt.ApplicationModal)
        assert not ExportDetail(dialog=False, cancelled=hidden.wasCanceled,
                                bar=hidden)._input_ok()
        for dlg in (other, hidden):
            dlg.close()
            dlg.deleteLater()
        cloud2, vp2 = _site(tmp_path, monkeypatch, name="other")
        bar = QProgressDialog("", "Cancel", 0, 100, win)
        bar.setWindowModality(Qt.ApplicationModal)
        bar.show()
        _Flags.asked = []
        with ExportDetail(dialog=False, cancelled=bar.wasCanceled,
                          bar=bar) as detail:
            vp2.render_image(1600, 1200, overlays=False, linked=detail)
        assert detail.waited == 1
        assert set(_Flags.asked) == {QEventLoop.AllEvents}
        cloud3, vp3 = _site(tmp_path, monkeypatch, name="third")
        _Flags.asked = []
        with ExportDetail(dialog=False) as detail:     # the AI bridge's
            vp3.render_image(1600, 1200, overlays=False, linked=detail)
        assert detail.waited == 1
        assert set(_Flags.asked) == {QEventLoop.ExcludeUserInputEvents}
        bar.close()
        bar.deleteLater()
    finally:
        win.close()
        win.deleteLater()


def test_a_picture_waits_with_the_scene_as_on_screen_and_its_selection(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) the waits ran with the live scene in a picture's state (a
    sheet's camera, a 360° face): whatever ran then saw it so. Now the
    state is applied only to draw: the picture waits with the scene as on
    screen and is drawn again — the same selection — in its state."""
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.02)
    screen = vp.mvp
    sheets = [st._top(span=st.SIDE / 2, centre=c)
              for c in ((st.SIDE / 4, st.SIDE / 4),
                        (st.SIDE * 0.75, st.SIDE * 0.75),
                        (st.SIDE / 4, st.SIDE * 0.75))]
    log = []
    real = ExportDetail._pump

    def pump(self, *a):
        log.append("wait" if vp.mvp is screen else "WAITED IN ITS STATE")
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump)

    def shot(cameras):
        cams = iter(cameras)

        def render():
            vp.mvp = next(cams)             # the picture's state…
            # (The fake reader does not look at the camera: each one
            # answers nodes of its own.)
            i = next(i for i, m in enumerate(sheets) if m is vp.mvp)
            vp.scene.point_clouds[0].reader.answer = (
                None if i == 0 else (list(range(80 * i, 80 * i + 80)),
                                     [st.SIDE / 16] * 80))
            log.append("draw")
            try:
                return vp.render_image(1600, 1200, overlays=False,
                                       linked=detail)
            finally:
                vp.mvp = screen             # …put back after it
        return render

    calls = len(cloud.reader.calls)
    with ExportDetail(dialog=False) as detail:
        image = ed.shoot(detail, vp, shot([sheets[0]] * 2))
    assert image is not None and "WAITED IN ITS STATE" not in log
    assert log[0] == log[-1] == "draw" and log.count("draw") == 2
    assert "wait" in log and detail.waited == 1
    # Drawn again with the selection it waited for: selected once.
    assert len(cloud.reader.calls) == calls + 1
    assert detail.reselected == 0 and not detail.incomplete
    sel = detail.selections(vp)[cloud.uid]
    assert sel.drawn == sel.order and len(sel.order) == 80
    # Drawn otherwise after its wait (its state came back another): its
    # new selection is checked and waited for in turn, at most
    # MAX_PASSES draws — then said incomplete.
    for cameras, reselected in (([sheets[0], sheets[1], sheets[1]], 1),
                                ([sheets[0], sheets[1], sheets[2]], 2)):
        log.clear()
        _other, vp = _site(tmp_path, monkeypatch, name=f"r{reselected}")
        screen = vp.mvp
        with ExportDetail(dialog=False) as detail:
            ed.shoot(detail, vp, shot(cameras))
        assert log.count("draw") == ed.MAX_PASSES
        assert "WAITED IN ITS STATE" not in log
        assert detail.reselected == reselected
        assert detail.incomplete is (reselected == 2)
    # A state its caller holds: given back around the wait, and again
    # after (``leave``/``enter``).
    other, vp3 = _site(tmp_path, monkeypatch, name="held")
    state = {"in": False}
    seen = []

    def enter():
        state["in"] = True

    def leave():
        state["in"] = False

    def pump3(self, *a):
        seen.append(state["in"])
        real(self, *a)

    monkeypatch.setattr(ExportDetail, "_pump", pump3)
    enter()
    with ExportDetail(dialog=False) as detail:
        ed.shoot(detail, vp3, lambda: vp3.render_image(
            1600, 1200, overlays=False, linked=detail),
            leave=leave, enter=enter)
    assert seen and not any(seen) and state["in"]
    assert detail.waited == 1 and not detail.incomplete


def test_an_ai_bridge_calls_pictures_share_one_deadline(fake, tmp_path,
                                                        loader, gl,
                                                        monkeypatch):
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.1)                         # 80 nodes: a second
    details = []
    with ed.call_deadline(0.3):
        for centre in ((st.SIDE / 4, st.SIDE / 4),
                       (st.SIDE * 0.75, st.SIDE * 0.75)):
            vp.mvp = st._top(span=st.SIDE / 2, centre=centre)
            with ExportDetail(dialog=False) as detail:   # 60 s on its own
                vp.render_image(1600, 1200, overlays=False, linked=detail)
            details.append(detail)
    assert all(d.incomplete for d in details)
    assert 0.25 <= details[0].waited_s < 0.6
    assert details[1].waited_s < 0.1                # the call's time was up
    assert ed._DEADLINES == []


# ---- The composer ------------------------------------------------------------------

class _ComposerViewport:
    """The composer's model view, GL-free: its pictures noted."""

    def __init__(self, scene):
        from core.camera import OrbitCamera
        self.scene = scene
        self.camera = OrbitCamera()
        self.plano_style = None
        self.style_override = None
        self._export_edge_px = 1
        self._export_profile_px = 1
        self.asked = []
        self.cancel = False

    def _effective_style(self):
        from core.style import Style
        return self.style_override or Style()

    def update(self):
        pass

    def render_image(self, w, h, overlays=True, sharp_shadows=False,
                     linked=None):
        self.asked.append(linked)
        if self.cancel and isinstance(linked, ExportDetail):
            raise ExportCancelled()
        image = QImage(w, h, QImage.Format_RGB32)
        image.fill(0xFF808080)
        return image


@pytest.fixture
def composer(fake, tmp_path, loader):
    from core.composition import MarcoVista
    from views.composer import ComposerWindow
    cloud = st._cloud(tmp_path)
    scene, history = st._scene_with(cloud)
    host = QWidget()
    host.viewport = _ComposerViewport(scene)
    comp = ComposerWindow(host)
    comp._auto_render = False
    first = comp.comp.frames[0]
    first.w_mm, first.h_mm = 40.0, 30.0
    comp.comp.frames.append(MarcoVista(x_mm=80.0, w_mm=40.0, h_mm=30.0))
    comp._keep = (host, history)
    yield comp
    comp.close()
    comp.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _wait_for(condition, timeout=3.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "never happened"
        _app.processEvents()
        time.sleep(0.01)


def test_a_frame_on_screen_never_waits_and_is_drawn_again_alone(composer):
    vp = composer._window.viewport
    one, two = composer.comp.frames
    composer.render_frame(one)
    composer.render_frame(two)
    preview = vp.asked[0]
    assert isinstance(preview, PreviewDetail) and not preview.waits
    assert vp.asked[1] is not preview               # one a frame
    composer.render_frame(one)
    assert vp.asked[-1] is preview                  # the same, each time
    # Its nodes came: that frame, and only it, is drawn again shortly.
    composer.show()
    for _ in range(5):
        _app.processEvents()
    vp.asked.clear()
    preview._came(None)
    _wait_for(lambda: vp.asked)
    for _ in range(5):
        _app.processEvents()
    assert vp.asked == [preview]
    # Not while an export is under way: after it.
    vp.asked.clear()
    with ExportDetail(dialog=False):
        preview._came(None)
        time.sleep(0.4)
        for _ in range(5):
            _app.processEvents()
        assert vp.asked == []
    _wait_for(lambda: vp.asked)
    # Not on show: marked stale, its request let go of.
    composer.hide()
    vp.asked.clear()
    picture = preview.picture(vp)
    preview.done(vp, picture)
    picture.asked = True                # as a picture that asks
    assert preview.outstanding
    preview._came(picture)
    _wait_for(lambda: id(one) in composer._stale)
    assert vp.asked == [] and not preview.outstanding
    # A frame gone takes its request along.
    composer.comp.frames.remove(two)
    composer._evict_dead_frames()
    assert id(two) not in composer.__dict__["_linked_previews"]


def test_a_pages_small_picture_and_a_scenes_never_ask(composer):
    from core.composition import MarcoVista
    vp = composer._window.viewport
    frame = composer.comp.frames[0]
    composer.thumbnail_render(frame)
    assert vp.asked == [None]
    # Not even inside an export (review: a page's picture drawn in its
    # wait got its session): that wait is never theirs.
    with composer.linked_export(dialog=False) as session:
        composer.thumbnail_render(frame)
        assert composer._linked_for(frame) is session
        assert composer._linked_for(MarcoVista()) is None   # a scene's
    assert vp.asked == [None, None]


def test_a_frame_off_the_sheet_lets_go_of_its_request(composer):
    from core.composition import Composicion
    vp = composer._window.viewport
    one = composer.comp.frames[0]
    composer.render_frame(one)
    preview = vp.asked[-1]
    picture = preview.picture(vp)
    preview.done(vp, picture)
    picture.asked = True                # as a picture that asks
    scene = composer._scene()
    if composer.comp not in scene.compositions:
        scene.compositions.append(composer.comp)
    other = Composicion()
    scene.compositions.append(other)
    saved = composer.comp
    composer.comp = other
    try:
        composer._evict_dead_frames()
    finally:
        composer.comp = saved
    assert not preview.outstanding and preview.open
    assert composer.__dict__["_linked_previews"][id(one)][1] is preview


def test_a_cancel_is_no_error_an_except_exception_takes(composer):
    from types import SimpleNamespace

    from views.bridge_tools import BridgeTools
    assert issubclass(ExportCancelled, BaseException)
    assert not issubclass(ExportCancelled, Exception)
    vp = composer._window.viewport
    frame = composer.comp.frames[0]

    def cancelled(*_a, **_k):
        raise ExportCancelled()

    vp.render_image = cancelled
    # A page's small picture: its except Exception is for a frame's error.
    with pytest.raises(ExportCancelled):
        composer.thumbnail_render(frame)
    assert composer.__dict__.get("_render_dpi") is None
    # The AI bridge's sheet: one view failing is left blank, a Cancel stops.
    tools = SimpleNamespace(
        _window=lambda: SimpleNamespace(_ensure_composer=lambda: composer),
        _has_gl=lambda: True)
    with pytest.raises(ExportCancelled):
        BridgeTools._composer_on(tools, composer.comp, lambda c: "run")


def test_sheet_exports_wait_and_their_cancel_writes_nothing(composer,
                                                           tmp_path):
    vp = composer._window.viewport
    scene = composer._scene()
    if composer.comp not in scene.compositions:
        scene.compositions.append(composer.comp)
    with composer.linked_export("Export PDF…") as session:
        composer.refresh_all_frames()
        with composer.linked_export() as inner:
            assert inner is session
        assert vp.asked[-2:] == [session, session]
    assert "_linked_session" not in composer.__dict__ and not session.open
    path = tmp_path / "atlas.pdf"
    vp.asked.clear()
    assert composer.export_all_pdf(str(path)) == []
    assert path.exists() and vp.asked
    assert all(isinstance(d, ExportDetail) for d in vp.asked)
    assert len({id(d) for d in vp.asked}) == 1      # one wait, one bar
    # Cancelled: no file, the status says so.
    vp.cancel = True
    cancelled = tmp_path / "cancelled.pdf"
    with pytest.raises(ExportCancelled):
        composer.export_all_pdf(str(cancelled))
    assert not cancelled.exists()
    written = []
    assert composer._export_fresh("Export PDF…",
                                  lambda: written.append(1)) == (False, None)
    assert written == []
    assert composer.statusBar().currentMessage() == tr("Export cancelled")
    QtPrint = pytest.importorskip("PySide6.QtPrintSupport")
    printer = QtPrint.QPrinter(QtPrint.QPrinter.HighResolution)
    printer.setOutputFormat(QtPrint.QPrinter.PdfFormat)
    printed = tmp_path / "print.pdf"
    printer.setOutputFileName(str(printed))
    assert not composer.print_sheets([composer.comp], printer=printer)
    assert not printed.exists()
    assert composer.statusBar().currentMessage() == tr("Printing cancelled")


def test_a_sheets_frame_waits_with_the_live_view_as_it_was(
        fake, tmp_path, loader, gl, monkeypatch):
    """(Review) a sheet's frame waited with the live camera on the frame's
    view (its layers and sections too): whatever ran meanwhile saw the
    scene so. Now it is drawn under its camera, waits with the live view
    as it was, and is drawn under its camera again."""
    import math

    from core.style import Style
    from views.composer import ComposerWindow
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.02)
    vp.plano_style = vp.style_override = None
    vp._export_edge_px = vp._export_profile_px = 1
    vp._effective_style = lambda: Style()
    vp._sun_dir_now = lambda: None
    host = QWidget()
    host.viewport = vp
    composer = ComposerWindow(host)
    try:
        composer._auto_render = False
        scene = vp.scene
        if composer.comp not in scene.compositions:
            scene.compositions.append(composer.comp)
        frame = composer.comp.frames[0]
        frame.view_key = "std:top"
        cam = vp.camera
        cam.pitch = math.radians(30.0)
        live = cam.pitch
        drawn, waited = [], []
        paint = type(vp).paintGL

        def paint_gl(self):
            drawn.append(cam.pitch)
            paint(self)

        monkeypatch.setattr(type(vp), "paintGL", paint_gl)
        real = ExportDetail._pump

        def pump(self, *a):
            waited.append(cam.pitch)
            real(self, *a)

        monkeypatch.setattr(ExportDetail, "_pump", pump)
        with composer.linked_export(dialog=False) as detail:
            image = composer.render_frame(frame)
        assert image is not None
        assert detail.waited == 1 and not detail.incomplete
        assert drawn == [math.radians(90.0)] * 2    # under the frame's camera
        assert waited and set(waited) == {live}     # the live one meanwhile
        assert cam.pitch == live
        sel = detail.selections(vp)[cloud.uid]
        assert sel.drawn == sel.order
    finally:
        composer.close()
        composer.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_the_composers_export_paints_the_pictures_its_export_drew(
        composer, tmp_path, monkeypatch):
    """(Review) Export PDF / image drew the frames waiting, then asked for
    the file: its dialog's events drew them again as previews, and those
    were painted — the bar said nothing. Now the file comes first, and the
    frames are drawn and painted in one export, nothing drawing them on
    screen in between."""
    from PySide6.QtWidgets import QInputDialog

    from views import composer as cm
    vp = composer._window.viewport
    scene = composer._scene()
    if composer.comp not in scene.compositions:
        scene.compositions.append(composer.comp)
    composer._auto_render = True
    composer.show()
    one, two = composer.comp.frames
    composer.render_frame(one)                      # on screen: previews
    composer.render_frame(two)
    previews = [d for d in vp.asked if isinstance(d, PreviewDetail)]
    assert len(previews) == 2
    real = vp.render_image

    def render(w, h, overlays=True, sharp_shadows=False, linked=None):
        if isinstance(linked, ExportDetail):
            # The export's deliveries hold nodes the previews ask for too.
            for p in previews:
                p._came(None)
        return real(w, h, overlays, sharp_shadows, linked)

    vp.render_image = render
    order = []

    def kinds():
        return [type(d).__name__ for d in vp.asked]

    def dialog(*_a, **_k):
        order.append(("dialog", "ExportDetail" in kinds()))
        end = time.monotonic() + 0.4                # the user picks a name
        while time.monotonic() < end:
            _app.processEvents()
            time.sleep(0.01)
        return str(tmp_path / "s.png"), ""

    monkeypatch.setattr(cm.file_dialogs, "getSaveFileName", dialog)
    monkeypatch.setattr(QInputDialog, "getInt",
                        staticmethod(lambda *a, **k: (150, True)))
    painted = []

    def paint(*_a, **_k):
        asked = kinds()
        painted.append(asked[asked.index("ExportDetail"):])
        _app.processEvents()

    monkeypatch.setattr(composer, "export_pdf", paint)
    monkeypatch.setattr(composer, "export_image", paint)
    for export in (composer._on_export_pdf, composer._on_export_image):
        vp.asked.clear()
        order.clear()
        painted.clear()
        export()
        # The file first, before any picture of the export…
        assert order == [("dialog", False)]
        # …then what was painted is the export's own pictures.
        assert painted == [["ExportDetail", "ExportDetail"]]
        assert composer.statusBar().currentMessage() == tr(
            "Exported {name}", name=str(tmp_path / "s.png"))
        # The frames on show are drawn again after it, as previews.
        _wait_for(lambda: any(isinstance(d, PreviewDetail)
                              for d in vp.asked))


# ---- The callers -------------------------------------------------------------------

@pytest.fixture
def win(fake, loader):
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    w.scene_player.cancel()
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _link(win, tmp_path):
    cloud = st._cloud(tmp_path)
    win.viewport.history.execute(AddPointCloudCommand(cloud))
    return cloud


def test_export_image_waits_and_says_when_detail_was_still_loading(
        win, tmp_path, monkeypatch):
    import views.export_image_dialog as eid
    from views.filedialogs import file_dialogs

    class _Options:
        def __init__(self, *a, **k):
            from PySide6.QtWidgets import QSpinBox
            self.width_box = QSpinBox()
            self.width_box.setRange(1, 10000)
            self.width_box.setValue(64)

        def exec(self):
            return 1

        def transparent(self):
            return False

        def defined_shadows(self):
            return False

        def deleteLater(self):
            pass

    out = tmp_path / "view.png"
    monkeypatch.setattr(file_dialogs, "getSaveFileName",
                        lambda *a, **k: (str(out), ""))
    monkeypatch.setattr(eid, "ExportImageDialog", _Options)
    vp = win._active_view()
    asked = []
    mode = {"late": True}

    def render(width, height=None, **kw):
        asked.append(kw.get("linked"))
        linked = kw.get("linked")
        if mode.get("cancel"):
            raise ExportCancelled()
        if linked is not None and mode.get("late"):
            linked.incomplete = True
        image = QImage(64, 40, QImage.Format_RGB32)
        image.fill(0)
        return image

    monkeypatch.setattr(vp, "render_image", render)
    win._on_export_image()                  # no linked cloud: not asked
    assert asked == [None] and out.exists()
    _link(win, tmp_path)
    win._on_export_image()
    detail = asked[-1]
    assert isinstance(detail, ExportDetail) and detail.dialog
    assert detail.parent is win and not detail.open      # closed after
    assert win.statusBar().currentMessage() == tr(
        "Exported {name}, but some point cloud detail was still loading: "
        "those parts are coarser", name=out.name)
    out.unlink()
    mode["cancel"] = True
    win._on_export_image()
    assert not out.exists()
    assert win.statusBar().currentMessage() == tr("Export cancelled")


def test_an_export_is_busy_from_its_start_auto_save_is_not_held(
        win, tmp_path, gl, monkeypatch):
    """(Review) an AI bridge call could run before an export's first wait
    (the SVG's faces bar runs the events) and take over its session. Now
    an export is busy from its start to its end: the bridge's calls run
    after it. Auto-save and the timers run inside its wait — the scene is
    as it is on screen then, not in a picture's state."""
    import threading

    from PySide6.QtCore import QTimer

    from core import autosave
    from plugins.ai_bridge import _Bridge
    monkeypatch.setenv("INGETRAZO_AI_PORT", "0")
    cloud, vp = _site(tmp_path, monkeypatch)
    _slow(monkeypatch, 0.05)
    scene = win.viewport.scene
    log = []
    monkeypatch.setattr(autosave, "write", lambda *a, **k: log.append(
        ("autosave", ed.busy(), scene.show_axes)))
    monkeypatch.setattr(win, "_doc_is_dirty", lambda doc: True)
    for doc in win._documents:
        doc.autosaved_version = -1
    if getattr(win, "_autosave_timer", None) is None:
        win._setup_autosave()
    bridge = _Bridge(win.viewport)
    bridge.start()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: log.append(("timer", ed.busy())))
    try:
        def query(**_k):
            log.append(("bridge", ed.busy(),
                        [d.seconds for d in ed._DEADLINES]))
            return {}

        bridge._tool_query_model = query
        job = {"req": {"id": 1, "tool": "query_model",
                       "instance_id": bridge.instance_id,
                       "document_id": bridge._document_id()},
               "done": threading.Event(), "reply": None,
               "stop": bridge._stop}
        shown = scene.show_axes

        def render():
            scene.show_axes = not shown     # the picture's state
            try:
                return vp.render_image(1600, 1200, overlays=False,
                                       linked=detail)
            finally:
                scene.show_axes = shown

        with ExportDetail(title="Export Image") as detail:
            assert ed.busy()                # from its start
            bridge._dispatch.emit(job)      # queued: the next events'
            _app.processEvents()            # (as the SVG's faces bar does)
            assert not job["done"].is_set()
            win._autosave_timer.start(1)    # due inside the wait
            timer.start(1)
            ed.shoot(detail, vp, render)
        assert detail.waited == 1
        assert ("autosave", True, shown) in log and ("timer", True) in log
        assert not job["done"].is_set()
        _wait_for(lambda: job["done"].is_set())
        assert log[-1] == ("bridge", False, [ed.BRIDGE_WAIT_S])
        assert job["reply"]["ok"], job["reply"]
    finally:
        win._autosave_timer.stop()
        bridge.stop()


def test_what_waits_for_an_export_runs_after_it_in_order_and_never_stays(
        fake, monkeypatch):
    """(Review) a call asked for after an export, while earlier ones still
    waited, ran before them; an export never closed kept everything
    waiting for good."""
    import gc
    ran = []

    def note(name, again=False):
        def fn():
            if again and ed.later(fn, key=name):
                ran.append(name + " held")  # its own key: never held
                return
            ran.append(name)
        return fn

    with ExportDetail(dialog=False):
        assert ed.later(note("a"), key="a")
        assert ed.later(note("b"), key="b")
        assert ed.later(note("a"), key="a")     # once, in its place
    assert ed.later(note("c", again=True), key="c")   # after a and b
    assert ran == []
    _wait_for(lambda: len(ran) == 3)
    assert ran == ["b", "a", "c"] and not ed.later(note("d"), key="d")
    # One dropped without ``with``'s end: busy no more, the rest runs.
    ran.clear()
    dropped = ExportDetail(dialog=False).__enter__()
    assert ed.busy() and ed.later(note("e"), key="e")
    del dropped
    gc.collect()
    assert not ed.busy()
    _wait_for(lambda: ran == ["e"])
    assert ed._LATER == {}


def test_a_video_waits_frame_by_frame_under_its_own_bar(win, tmp_path,
                                                        monkeypatch):
    from core.scene_animation import SceneAnimation
    from tests.test_scene_animation import _scenes
    from views.video_export import PNG, export_video
    _link(win, tmp_path)
    _scenes(win, ("A", "iso", set()), ("B", "top", set()))
    win.viewport.scene.animation = SceneAnimation(transition=1.0, pause=0.5)
    asked = []

    def render(width, height, overlays=True, annotations_only=False,
               transparent=False, linked=None):
        asked.append(linked)
        assert linked is not None and not linked.dialog
        if linked._cancel_asked():
            raise ExportCancelled()
        image = QImage(width, height, QImage.Format_RGB32)
        image.fill(0xFF808080)
        return image

    win.viewport.render_image = render
    # Its bar's Cancel, as run_export passes it: every frame waits under it.
    with ExportDetail(dialog=False, cancelled=lambda: False) as detail:
        frames = export_video(win, tmp_path / "v.png", 160, 90, 10,
                              fmt=PNG, detail=detail)
    assert frames == 21 and len(asked) == 21
    assert all(d is detail for d in asked) and detail._dlg is None
    # With only ``progress``: its bar cancelled while the third frame
    # waits (its fifth question) stops the video there, nothing kept.
    asked.clear()
    calls = []

    def progress(done, total):
        calls.append(done)
        return len(calls) < 5

    path = tmp_path / "w.png"
    assert export_video(win, path, 160, 90, 10, progress, fmt=PNG) == 0
    assert len(asked) == 3 and calls == [0, 1, 1, 2, 2]
    assert not asked[-1].open
    folder = tmp_path / "w"
    assert not folder.exists() or not any(folder.iterdir())


def test_the_videos_bar_is_up_over_every_window_before_its_first_frame(
        win, tmp_path, monkeypatch):
    """(Review) the video's bar showed only after its first frame, modal to
    its window: for up to a minute that frame's wait ran the window's
    input — orbiting, editing, a second export."""
    import views.video_export as ve
    from views.filedialogs import file_dialogs
    _link(win, tmp_path)
    from tests.test_scene_animation import _scenes
    _scenes(win, ("A", "iso", set()), ("B", "top", set()))

    class _Options:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return 1

        def choice(self):
            return (160, 90), 10

        def transparent(self):
            return False

    seen = {}

    def export_video(window, path, width, height, fps, progress, fmt,
                     transparent, detail):
        modal = QApplication.activeModalWidget()
        seen.update(visible=modal is not None and modal.isVisible(),
                    modality=modal.windowModality() if modal else None,
                    busy=ed.busy(), input=detail._input_ok())
        return 0

    monkeypatch.setattr(file_dialogs, "getSaveFileName",
                        lambda *a, **k: (str(tmp_path / "v.png"), ""))
    monkeypatch.setattr(ve, "VideoOptionsDialog", _Options)
    monkeypatch.setattr(ve, "export_video", export_video)
    ve.run_export(win)
    assert seen == {"visible": True, "modality": Qt.ApplicationModal,
                    "busy": True, "input": True}
    assert QApplication.activeModalWidget() is None and not ed.busy()


def test_a_video_frame_after_a_wait_shows_all_it_showed_before(
        win, tmp_path, monkeypatch):
    """(Review) a frame drawn after its wait was put back with its scene's
    state alone: what that scene does not record (an older file's scene,
    no style) came from the user's view, not from the scenes before it as
    in playback — the rest of the scene's frames came out in the user's
    style. Now the frame's whole state is kept and put back."""
    from dataclasses import replace

    from core.saved_views import shown_state
    from core.scene_animation import SceneAnimation
    from tests.test_scene_animation import _scenes
    from views.video_export import PNG, export_video
    scene = win.viewport.scene
    base = scene.display_style
    scene.display_style = replace(base, name="SCENE_A")
    _scenes(win, ("A", "iso", set()))
    scene.display_style = replace(base, name="SCENE_B")
    _scenes(win, ("B", "top", set()))
    scene.saved_views[1].style = None           # an older file's scene
    scene.display_style = replace(base, name="USER")
    scene.animation = SceneAnimation(transition=0.5, pause=0.3)
    seen = []

    def render(width, height=None, **kw):
        seen.append((scene.display_style.name, shown_state(scene)))
        assert not ed.busy() and "linked" not in kw     # no linked cloud
        image = QImage(width, height, QImage.Format_ARGB32)
        image.fill(0xFF808080)
        return image

    monkeypatch.setattr(win.viewport, "render_image", render)
    frames = export_video(win, tmp_path / "a.png", 160, 90, 10, fmt=PNG)
    drawn = list(seen)
    assert {name for name, _state in drawn} == {"SCENE_A"}
    seen.clear()
    waits = []

    def waiting(detail, view, draw, *, leave=None, enter=None):
        draw()                          # what memory holds; the wait ...
        leave()
        waits.append(scene.display_style.name)
        enter()
        return draw()                   # ... and the frame again

    monkeypatch.setattr(ed, "shoot", waiting)
    assert export_video(win, tmp_path / "b.png", 160, 90, 10,
                        fmt=PNG) == frames
    assert seen[1::2] == drawn and seen[0::2] == drawn
    assert set(waits) == {"USER"} and len(waits) == frames
    assert scene.display_style.name == "USER"


class _ImageOptions:
    """File ▸ Export image's options, answered."""

    def __init__(self, *a, **k):
        from PySide6.QtWidgets import QSpinBox
        self.width_box = QSpinBox()
        self.width_box.setRange(1, 10000)
        self.width_box.setValue(64)

    def exec(self):
        return 1

    def transparent(self):
        return False

    def defined_shadows(self):
        return False

    def deleteLater(self):
        pass


class _VideoOptions:
    """Export Video's options, answered: 160 × 90 at 10 frames a second."""

    def __init__(self, *a, **k):
        pass

    def exec(self):
        return 1

    def choice(self):
        return (160, 90), 10

    def transparent(self):
        return False


def test_an_export_without_linked_clouds_is_as_it_always_was(
        win, tmp_path, monkeypatch):
    """(Review) every export entered a session: one of a model without any
    linked cloud held the AI bridge's calls, the assistant's replies, the
    Sheets panel and the composer's frames for its length (a bridge call
    during a long video timed out) and stopped the scenes playing. Now
    only an export that can show a linked cloud does; the video's bar is
    up over every window either way."""
    import views.export_image_dialog as eid
    import views.panorama_export as pe
    import views.video_export as ve
    from tests.test_scene_animation import _scenes
    from views.bridge_tools import BridgeTools
    from views.filedialogs import file_dialogs
    vp = win._active_view()
    _scenes(win, ("A", "iso", set()), ("B", "top", set()))
    seen = []

    def render(width, height=None, **kw):
        seen.append((kw.get("linked"), ed.busy()))
        image = QImage(64, 40, QImage.Format_RGB32)
        image.fill(0)
        return image

    def video(window, path, width, height, fps, progress, fmt, transparent,
              detail):
        modal = QApplication.activeModalWidget()
        seen.append((detail, ed.busy(), modal is not None
                     and modal.isVisible()
                     and modal.windowModality() == Qt.ApplicationModal))
        return 0

    monkeypatch.setattr(vp, "render_image", render)
    out = tmp_path / "view.png"
    monkeypatch.setattr(file_dialogs, "getSaveFileName",
                        lambda *a, **k: (str(out), ""))
    monkeypatch.setattr(eid, "ExportImageDialog", _ImageOptions)
    monkeypatch.setattr(ve, "VideoOptionsDialog", _VideoOptions)
    monkeypatch.setattr(ve, "export_video", video)

    class _Panorama:
        def __init__(self, *a):
            self.dialog = QWidget()

        def exec(self):
            return 1

        def width(self):
            return 1024

    def panorama(viewport, path, width, detail):
        seen.append((detail, ed.busy()))
        return 8, 4

    monkeypatch.setattr(pe, "PanoramaOptionsDialog", _Panorama)
    monkeypatch.setattr(pe, "export_panorama", panorama)
    player = win.scene_player
    assert player.play(win.viewport.scene.saved_views, 0, 30.0, 30.0,
                       lambda view: None)
    with ed.export_session([vp]) as detail:
        assert detail is None and not ed.busy()
        assert not ed.later(lambda: None)       # runs now: nothing held
    win._on_export_image()
    BridgeTools._render_waiting(vp, 64, 40)
    composer = win._ensure_composer()
    with composer.linked_export("Export PDF…") as session:
        assert session is None and not ed.busy()
    ve.run_export(win)
    pe.export_panorama_from_menu(win)
    assert seen == [(None, False), (None, False), (None, False, True),
                    (None, False)]
    assert player.is_active()                   # played on
    # A linked cloud: the export's own wait, busy, the scenes stopped.
    _link(win, tmp_path)
    with ed.export_session([vp], dialog=False) as detail:
        assert isinstance(detail, ExportDetail) and ed.busy()
        assert not player.is_active()
    with composer.linked_export(dialog=False) as session:
        assert isinstance(session, ExportDetail)
    seen.clear()
    ve.run_export(win)
    pe.export_panorama_from_menu(win)
    assert isinstance(seen[0][0], ExportDetail) and seen[0][1:] == (True,
                                                                    True)
    assert isinstance(seen[1][0], ExportDetail) and seen[1][1]


def test_the_bridges_scene_picture_waits_with_the_users_scene(
        win, tmp_path, monkeypatch):
    """The AI bridge's picture of a scene waits with the user's scene, the
    scene's put up again to draw it."""
    from plugins.ai_bridge import _Bridge
    from tests.test_scene_animation import _scenes, _with_layer
    monkeypatch.setenv("INGETRAZO_AI_PORT", "0")
    _link(win, tmp_path)
    scene = win.viewport.scene
    _with_layer(win, "Muebles")
    _scenes(win, ("Planta", "top", {"Muebles"}))
    layer = next(ly for ly in scene.layers if ly.name == "Muebles")
    layer.visible = True                        # the user's view shows it
    log = []

    def render(width, height=None, **kw):
        log.append(("draw", layer.visible))
        image = QImage(width, height, QImage.Format_RGB32)
        image.fill(0)
        return image

    def waiting(detail, view, draw, *, leave=None, enter=None):
        assert isinstance(detail, ExportDetail) and not detail.dialog
        draw()
        leave()
        log.append(("wait", layer.visible))
        enter()
        return draw()

    monkeypatch.setattr(win.viewport, "render_image", render)
    monkeypatch.setattr(ed, "shoot", waiting)
    bridge = _Bridge(win.viewport)
    bridge._has_gl = lambda: True
    reply = bridge._tool_export_view("Planta", str(tmp_path / "p.png"))
    assert reply["view"] == "Planta"
    assert log == [("draw", False), ("wait", True), ("draw", False)]
    assert layer.visible


def test_what_ran_after_an_export_and_failed_is_logged_the_rest_runs(
        fake, caplog):
    """(Review) what waited for an export and failed then with a
    RuntimeError — a fault of its own, a recursion — went unseen. Now only
    a Qt object deleted meanwhile is let be; anything else is logged, and
    the rest runs."""
    import logging

    import shiboken6
    from PySide6.QtCore import QObject
    ran = []

    class _Box(QObject):
        def poke(self):
            ran.append("poked")

    def fault():
        raise RuntimeError("a fault of its own")

    def deep():
        raise RecursionError("maximum recursion depth exceeded")

    def gone():
        raise RuntimeError("Internal C++ object (QLabel) already deleted.")

    box = _Box()
    with caplog.at_level(logging.ERROR, logger=ed.__name__):
        with ExportDetail(dialog=False):
            for key, fn in (("fault", fault), ("deep", deep), ("gone", gone),
                            ("box", box.poke),
                            ("last", lambda: ran.append("last"))):
                assert ed.later(fn, key=key)
            shiboken6.delete(box)               # its window closed meanwhile
        _wait_for(lambda: ran == ["last"])
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [str(r.exc_info[1]) for r in errors] == [
        "a fault of its own", "maximum recursion depth exceeded"]
    assert ed._LATER == {}


def test_a_sheet_rendered_for_the_atlas_waits_with_the_sheet_on_show(
        composer, tmp_path, monkeypatch):
    """(Review) the PDF atlas (and the AI bridge's sheets) rendered another
    sheet's frames with the composer on that sheet, their waits included:
    a canvas rebuild queued for the sheet on show, run in a wait, rebuilt
    the other. Now the composer is on the sheet on show while a frame
    waits, and on the frame's to draw it."""
    from core.composition import Composicion, MarcoVista
    scene = composer._scene()
    shown = composer.comp
    if shown not in scene.compositions:
        scene.compositions.append(shown)
    other = Composicion(name="B")
    other.frames.append(MarcoVista(x_mm=20.0, w_mm=40.0, h_mm=30.0))
    scene.compositions.append(other)
    log = []

    def waiting(detail, view, draw, *, leave=None, enter=None):
        on = composer.comp
        draw()
        if leave is not None:
            leave()
        log.append((on.name, composer.comp is shown))
        if enter is not None:
            enter()
        assert composer.comp is on
        return draw()

    monkeypatch.setattr(ed, "shoot", waiting)
    assert composer.export_all_pdf(str(tmp_path / "atlas.pdf"),
                                   [shown, other]) == []
    assert log == [(shown.name, True)] * len(shown.frames) + [("B", True)]
    assert composer.comp is shown and "_sheet_hold" not in composer.__dict__


def test_the_svgs_picture_is_one_shot_its_window_and_selection_in_it():
    """The SVG export's picture is drawn inside its window and selection
    (widened, framed, the selection alone), all of which its shot applies
    and puts back around each draw (``SvgBuilder``'s ``shoot``): its wait
    never runs with the view widened or the rest hidden."""
    import contextlib

    from views.svg_export import SvgBuilder
    state = {"widened": False, "alone": False}
    seen = []

    @contextlib.contextmanager
    def flag(name):
        state[name] = True
        try:
            yield
        finally:
            state[name] = False

    def image(width, axes=True, aspect=None):
        seen.append(("draw", dict(state)))
        return QImage(8, 8, QImage.Format_RGB32), (0.0, 0.0, 1.0, 1.0)

    def shoot(render):
        seen.append(("before", dict(state)))
        first = render()
        seen.append(("wait", dict(state)))      # where an export waits
        render()
        seen.append(("after", dict(state)))
        return first

    builder = SvgBuilder(lambda **k: [], lambda **o: [], image,
                         isolate=lambda: flag("alone"),
                         widen=lambda aspect: flag("widened"),
                         isolate_picture=lambda: contextlib.nullcontext(),
                         shoot=shoot)
    picture, _rect = builder.image(False, True, aspect=2.0, selection=True)
    assert picture is not None
    inside = {"widened": True, "alone": True}
    outside = {"widened": False, "alone": False}
    assert seen == [("before", outside), ("draw", inside),
                    ("wait", outside), ("draw", inside), ("after", outside)]
    # The lines and faces are no pictures: worked out once, no shot.
    seen.clear()
    builder.lines(True, 2.0)
    assert seen == []


def test_panorama_faces_and_bridge_pictures_wait(fake, tmp_path, loader):
    from types import SimpleNamespace

    from core.camera import OrbitCamera
    from views.bridge_tools import BridgeTools
    from views.panorama_export import render_faces
    cloud = st._cloud(tmp_path)
    scene, _history = st._scene_with(cloud)

    class _View:
        def __init__(self, scene):
            self.scene = scene
            self.camera = OrbitCamera()
            self.asked = []

        def render_image(self, w, h, **kw):
            self.asked.append(kw.get("linked"))
            image = QImage(w, h, QImage.Format_RGBA8888)
            image.fill(0xFF336699)
            return image

        def update(self):
            pass

    vp = _View(scene)
    with ExportDetail(dialog=False) as detail:
        render_faces(vp, 512, detail)
    assert vp.asked == [detail] * 6                 # each face waits
    plain = _View(SimpleNamespace(point_clouds=[]))
    with ExportDetail(dialog=False) as detail:
        render_faces(plain, 512, detail)
    assert plain.asked == [None] * 6                # asked as always
    # The AI bridge: a short wait and no bar — nobody to answer it.
    vp.asked.clear()
    BridgeTools._render_waiting(vp, 640, 480, overlays=False)
    bridge = vp.asked[-1]
    assert isinstance(bridge, ExportDetail) and not bridge.dialog
    assert bridge.limit_s == ed.BRIDGE_WAIT_S and not bridge.open
    plain.asked.clear()
    BridgeTools._render_waiting(plain, 640, 480)
    assert plain.asked == [None]


# ---- Real COPC files (the Rust module) ----------------------------------------------

def test_a_real_export_draws_the_selection_for_its_size(mod, tmp_path, loader,
                                                       gl):
    path = tmp_path / "site.copc.laz"
    st._real_site(mod, path)
    cloud = cc.load_or_link(path, 1000, offset=tuple(st.ORIGIN))
    scene, _h = st._scene_with(cloud)
    near = st._top(span=40.0, centre=(100.0, 100.0))
    vp = _picture_view(scene, vsc.NodeBuffers(), mvp=near)
    st._frame(vp, near)
    screen = list(vp._stream_sel[cloud.uid].order)
    with ExportDetail(dialog=False) as detail:
        vp.render_image(3200, 2400, overlays=False, linked=detail)
    sels = detail.selections(vp)
    sel = sels[cloud.uid]
    counts = np.asarray(cloud.counts)
    assert set(sel.drawn) == {n for n in sel.order if counts[n] > 0}
    assert len(sel.order) > len(screen)             # finer than on screen
    assert all(not left for _c, _n, left in ed.missing(vp, sels))
    assert not detail.incomplete and detail.waited == 1


def test_a_real_export_waits_in_a_real_view(mod, tmp_path):
    from tests.test_point_cloud_gpu_share import _gl_window
    w = _gl_window()
    try:
        vp = w.viewport
        vp.scene.show_axes = False
        path = tmp_path / "site.copc.laz"
        st._real_site(mod, path, n=60_000)
        cloud = cc.load_or_link(path, 1000)
        cloud.point_size = 4.0
        vp.history.execute(AddPointCloudCommand(cloud))
        lo, hi = cloud.world_bounds()
        mid = (np.asarray(lo, float) + np.asarray(hi, float)) / 2
        vp.camera.set_view("top")
        # 30 m of the 200: deeper levels than the root are wanted.
        vp.camera.fit_to(QVector3D(*map(float, mid - (15, 15, 5))),
                         QVector3D(*map(float, mid + (15, 15, 5))))

        def magenta(image):
            image = image.convertToFormat(QImage.Format_RGBA8888)
            px = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
                (image.height(), image.bytesPerLine() // 4, 4))[
                    :, :image.width(), :3].astype(int)
            return int((np.abs(px.reshape(-1, 3) - (255, 0, 255)).sum(axis=1)
                        < 40).sum())

        # Right after linking, nothing read yet: a picture that does not
        # wait shows none of it; the export's waits and shows it.
        assert magenta(vp.render_image(600, 500, overlays=False)) == 0
        with ExportDetail(dialog=False) as detail:
            image = vp.render_image(600, 500, overlays=False, linked=detail)
        sel = detail.selections(vp)[cloud.uid]
        assert detail.waited == 1 and not detail.incomplete
        counts = np.asarray(cloud.counts)
        assert set(sel.drawn) == {n for n in sel.order if counts[n] > 0}
        assert len(sel.drawn) > 1 and magenta(image) > 0
    finally:
        for doc in list(w._documents):
            doc.saved_content = doc.viewport.scene.content_version
        w._saved_version = w.viewport.scene.version
        w.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
