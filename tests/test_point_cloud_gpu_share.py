# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Point clouds made lighter (#1920, the second part).

* ONE copy of a cloud on the GPU for every view: the application's GL
  contexts share (``Qt.AA_ShareOpenGLContexts``), the points and the colours
  are sent once into ``CloudBuffers`` and each view keeps only its own VAO.
  Four views of a five-million-point scan held four copies, 320 MB.
* The colours in a buffer of their own: another colour mode sends 4 bytes a
  point, never the 12 of the positions.
* A cloud's buffers are freed when no open document holds it — and never
  while another view still draws it.
* «Point size» is a slider: live in every view while dragged, one undo step
  when let go.
* After opening a document, the snap index is made on a thread; the snap
  leaves the cloud out until it is ready instead of holding the cursor.
* The import says the cloud is on the locked layer, and how to move it.

The store's bookkeeping is tested with stand-in buffers (no GL); what only a
real GL context can show — four views drawing one copy — skips where Qt has
none (the offscreen platform on Windows: run with QT_QPA_PLATFORM=windows)."""
from __future__ import annotations

import gc
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.history import (AddPointCloudCommand,  # noqa: E402
                          RemovePointCloudsCommand,
                          SetPointCloudDisplayCommand)
from core.i18n import tr  # noqa: E402
from core.layers import POINT_CLOUD_LAYER  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests.test_point_cloud_transform import _viewport_double  # noqa: E402
from tests.test_point_clouds import _grid  # noqa: E402
from views.viewport import pointclouds as vpc  # noqa: E402

_app = QApplication.instance() or QApplication([])


# ---- Stand-ins: buffers and VAOs that only count ----------------------------

class _Buffer:
    """A ``QOpenGLBuffer`` that keeps what it was sent."""

    def __init__(self):
        self.sent = []
        self.alive = True

    def bind(self):
        pass

    def release(self):
        pass

    def allocate(self, data, count):
        assert self.alive
        self.sent.append(bytes(np.ascontiguousarray(data).view(np.uint8)
                               .reshape(-1)[:count]))

    def destroy(self):
        self.alive = False


class _VAO:
    made = 0

    def __init__(self, _parent=None):
        type(self).made += 1
        self.alive = True

    def create(self):
        return True

    def bind(self):
        pass

    def release(self):
        pass

    def destroy(self):
        self.alive = False


class _Any:
    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.fixture
def stand_ins(monkeypatch):
    monkeypatch.setattr(vpc, "_new_buffer", _Buffer)
    monkeypatch.setattr(vpc, "QOpenGLVertexArrayObject", _VAO)
    _VAO.made = 0


class _View:
    """What the store asks of a view: its scene."""

    def __init__(self, scene):
        self.scene = scene


def _view_double(scene, store):
    """``PointCloudMixin`` drawing from ``store``, with no GL behind it."""

    class _VP(vpc.PointCloudMixin):
        _gl = _Any()
        _program = _Any()

        def __init__(self):
            self.scene = scene

        def _cloud_buffers(self):
            self._cloud_store = store
            return store

        def _ensure_cloud_program(self):
            self._cloud_locs = {"mvp": 0, "size": 0, "round": 0,
                                "count": 0, "planes": []}
            return _Any()

    return _VP()


def _cloud(n=40, rgb=True):
    xyz = _grid(int(np.sqrt(n)))
    colours = (np.tile(np.array([[255, 0, 255]], np.uint8), (len(xyz), 1))
               if rgb else None)
    return pc.PointCloud(xyz, colours)


# ---- The store: one copy for every view ---------------------------------------

def test_a_cloud_is_sent_once_for_every_view(stand_ins):
    store = vpc.CloudBuffers()
    scene = Scene()
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    views = [_view_double(scene, store) for _ in range(4)]
    for _ in range(3):                               # three frames each
        for vp in views:
            vp._render_point_clouds(None)
    n = cloud.point_count
    assert store.sent == {"positions": 1, "colours": 1, "bytes": 16 * n}
    entries = {id(vp._cloud_vaos[id(cloud)]["shared"]) for vp in views}
    assert len(entries) == 1                         # one copy…
    assert _VAO.made == 4                            # …a VAO per view
    shared = views[0]._cloud_vaos[id(cloud)]["shared"]
    assert shared["positions"].sent == [cloud.positions.tobytes()]
    rgba = np.frombuffer(shared["colours"].sent[0], np.uint8).reshape(-1, 4)
    assert (rgba == (255, 0, 255, 255)).all()


def test_a_colour_mode_sends_the_colours_and_never_the_points(stand_ins):
    store = vpc.CloudBuffers()
    scene = Scene()
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    views = [_view_double(scene, store) for _ in range(4)]
    for vp in views:
        vp._render_point_clouds(None)
    n = cloud.point_count
    SetPointCloudDisplayCommand([cloud], color_mode="elevation").do(scene)
    for vp in views:
        vp._render_point_clouds(None)
    assert store.sent == {"positions": 1, "colours": 2, "bytes": 20 * n}
    # Nor does a move, or a new point size: the GPU holds neither.
    cloud.xform = np.diag([1.0, 1.0, 1.0, 1.0])
    cloud.xform[:3, 3] = (5.0, 0.0, 0.0)
    cloud.point_size = 7.0
    for vp in views:
        vp._render_point_clouds(None)
    assert store.sent["positions"] == 1 and store.sent["colours"] == 2
    # The VAOs still point at the very buffers: none was made again.
    assert _VAO.made == 4
    # New points: both again, once.
    cloud.revision += 1
    for vp in views:
        vp._render_point_clouds(None)
    assert store.sent == {"positions": 2, "colours": 3, "bytes": 36 * n}


def test_freed_when_no_open_document_holds_it(stand_ins):
    """Removed from its document, its import undone, its document closed:
    the buffers go once no view's scene holds the cloud — never while one
    still does."""
    store = vpc.CloudBuffers()
    doc_a, doc_b = Scene(), Scene()
    cloud = _cloud()
    doc_a.point_clouds.append(cloud)
    a1, a2 = _View(doc_a), _View(doc_a)
    b = _View(doc_b)
    entry = None
    for view in (a1, a2, b):
        entry = store.entry(cloud, view)
    store.sweep()
    assert store.holds(cloud)
    # One of the document's two views lets go (its context goes): the
    # other still draws it.
    store.leave(a1)
    assert store.holds(cloud) and entry["positions"].alive
    # Removed from its document: gone, though views remain.
    RemovePointCloudsCommand([cloud]).do(doc_a)
    store.sweep()
    assert not store.holds(cloud)
    assert not entry["positions"].alive and not entry["colours"].alive
    # Back (undo): sent again. Then its document closes: its views go.
    doc_a.point_clouds.append(cloud)
    store.entry(cloud, a2)
    assert store.sent["positions"] == 2
    del a1, a2
    gc.collect()
    store.sweep()
    assert not store.holds(cloud) and len(store) == 0


def test_a_new_cloud_where_a_gone_one_was_gets_buffers_of_its_own(stand_ins):
    store = vpc.CloudBuffers()
    scene = Scene()
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    view = _View(scene)
    old = store.entry(cloud, view)
    store._entries[id(cloud)]["cloud"] = object()    # as if id() were reused
    new = store.entry(cloud, view)
    assert new is not old and not old["positions"].alive


def test_a_cloud_that_cannot_be_sent_is_reported_once_and_not_kept(
        stand_ins, monkeypatch, caplog):
    """The failure handling stays: reported once, left out of the frames
    after; and nothing half sent stays in the store for another view."""
    store = vpc.CloudBuffers()
    scene = Scene()
    bad, good = _cloud(), _cloud()
    bad.name = "bad"

    def broken():
        raise MemoryError("no room")

    monkeypatch.setattr(bad, "display_colors", broken)
    scene.point_clouds[:] = [bad, good]
    vp = _view_double(scene, store)
    for _ in range(3):
        vp._render_point_clouds(None)
    assert len([r for r in caplog.records if "bad" in r.getMessage()]) == 1
    assert not store.holds(bad) and store.holds(good)
    assert id(bad) not in vp._cloud_vaos


# ---- Real GL: four views, one copy ------------------------------------------------

def _gl_window():
    if QApplication.platformName() == "offscreen":
        pytest.skip("no native OpenGL widget on this platform")
    from views.main_window import MainWindow
    w = MainWindow()
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.resize(1400, 900)
    w.show()
    for _ in range(3):
        _app.processEvents()
    if not w.viewport.isValid() or getattr(w.viewport, "_gl", None) is None:
        w._saved_version = w.viewport.scene.version
        w.close()
        pytest.skip("no native OpenGL viewport")
    return w


@pytest.fixture
def four_views():
    """A window in four views, each looking down on a magenta cloud 2 m
    square, away from the origin (and the scale figure standing there)."""
    from PySide6.QtGui import QVector3D
    w = _gl_window()
    store = vpc.cloud_buffers(w.viewport.context())
    sent_before = dict(store.sent)
    scene = w.viewport.scene
    scene.show_axes = False
    xyz = _grid(30) / 29.0 * 2.0 + np.array([19.0, 19.0, 0.0])
    xyz[:, 2] = 0.05
    cloud = pc.PointCloud(xyz, np.tile(np.array([[255, 0, 255]], np.uint8),
                                       (len(xyz), 1)))
    cloud.point_size = 6.0
    w.viewport.history.execute(AddPointCloudCommand(cloud))
    w.set_view_layout("four")
    for _ in range(5):
        _app.processEvents()
    views = [c.viewport for c in w._doc.view_grid.cells
             if c.viewport is not None and not c.isHidden()]
    assert len(views) == 4
    if not all(getattr(vp, "_gl", None) is not None for vp in views):
        pytest.skip("the extra views got no OpenGL context")
    for vp in views:
        vp.camera.set_view("top")
        vp.camera.fit_to(QVector3D(18.8, 18.8, -0.1),
                         QVector3D(21.2, 21.2, 0.2))
    w.sent_before = sent_before
    yield w, cloud, views
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _magenta(vp) -> bool:
    """The cloud's colour in the middle of what ``vp`` draws."""
    from PySide6.QtGui import QImage
    image = vp.render_image(300, 250, overlays=False).convertToFormat(
        QImage.Format_RGBA8888)
    px = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
        (image.height(), image.bytesPerLine() // 4, 4))[:, :image.width(), :3]
    h, w = px.shape[:2]
    block = px[h // 2 - 20:h // 2 + 20, w // 2 - 20:w // 2 + 20]
    block = block.reshape(-1, 3).astype(int)
    return bool((np.abs(block - (255, 0, 255)).sum(axis=1) < 40).any())


def test_four_views_draw_one_copy_sent_once(four_views):
    w, cloud, views = four_views
    store = vpc.cloud_buffers(views[0].context())
    assert store is not None
    assert all(_magenta(vp) for vp in views)        # every view draws it…
    before = w.sent_before
    sent = {k: store.sent[k] - before[k] for k in before}
    n = cloud.point_count
    # …from one copy, sent once: 12 + 4 bytes a point, not 4 × 16.
    assert sent == {"positions": 1, "colours": 1, "bytes": 16 * n}
    assert store.holds(cloud)
    shared = {id(vp._cloud_vaos[id(cloud)]["shared"]) for vp in views}
    assert len(shared) == 1
    assert len({id(vp._cloud_vaos[id(cloud)]["vao"]) for vp in views}) == 4
    # Every context draws from the same share group.
    assert all(vpc.cloud_buffers(vp.context()) is store for vp in views)
    # Another colour: the colours once, the points not at all — and every
    # view shows the new colours.
    before = dict(store.sent)
    w.viewport.history.execute(
        SetPointCloudDisplayCommand([cloud], color_mode="single"))
    assert not any(_magenta(vp) for vp in views)
    assert store.sent["positions"] == before["positions"]
    assert store.sent["colours"] == before["colours"] + 1
    assert store.sent["bytes"] == before["bytes"] + 4 * n


def test_a_view_letting_go_leaves_the_others_drawing(four_views):
    w, cloud, views = four_views
    assert all(_magenta(vp) for vp in views)
    store = vpc.cloud_buffers(views[0].context())
    shared = views[0]._cloud_vaos[id(cloud)]["shared"]
    views[1].release_gl_textures()          # its context going, say
    assert store.holds(cloud) and shared["positions"].isCreated()
    assert all(_magenta(vp) for vp in (views[0], views[2], views[3]))


def test_removing_the_cloud_frees_its_buffers(four_views):
    w, cloud, views = four_views
    assert all(_magenta(vp) for vp in views)
    store = vpc.cloud_buffers(views[0].context())
    shared = views[0]._cloud_vaos[id(cloud)]["shared"]
    w.viewport.history.execute(RemovePointCloudsCommand([cloud]))
    assert not _magenta(views[0])                   # a frame sweeps
    assert not store.holds(cloud)
    assert not shared["positions"].isCreated()
    assert not shared["colours"].isCreated()
    w.viewport.history.undo()                       # back: sent again
    assert all(_magenta(vp) for vp in views)
    assert store.holds(cloud)


def test_freed_with_no_context_current(four_views, monkeypatch):
    """Asked from outside a frame, the store makes the application's share
    context current to free the buffers, and leaves nothing current."""
    from PySide6.QtGui import QOpenGLContext
    w, cloud, views = four_views
    assert all(_magenta(vp) for vp in views)
    store = vpc.cloud_buffers(views[0].context())
    shared = views[0]._cloud_vaos[id(cloud)]["shared"]
    current = []
    real = vpc._destroy_buffers

    def destroying(buffers):
        current.append(QOpenGLContext.currentContext())
        real(buffers)

    monkeypatch.setattr(vpc, "_destroy_buffers", destroying)
    RemovePointCloudsCommand([cloud]).do(w.viewport.scene)
    views[0].doneCurrent()
    assert QOpenGLContext.currentContext() is None
    store.sweep()
    assert not store.holds(cloud)
    assert not shared["positions"].isCreated()
    (ctx,) = current
    share = QOpenGLContext.globalShareContext()
    assert ctx is not None and QOpenGLContext.areSharing(ctx, share)
    assert QOpenGLContext.areSharing(ctx, views[0].context())
    assert QOpenGLContext.currentContext() is None


def test_closing_the_document_frees_its_clouds(four_views):
    w, cloud, views = four_views
    assert all(_magenta(vp) for vp in views)
    store = vpc.cloud_buffers(views[0].context())
    shared = views[0]._cloud_vaos[id(cloud)]["shared"]
    doc = w._doc
    w._new_document()                               # another tab in front
    doc.saved_content = doc.viewport.scene.content_version
    assert w.close_document(doc, ask=False)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not store.holds(cloud)
    assert not shared["positions"].isCreated()


# ---- «Point size»: a slider, one step a drag -----------------------------------

@pytest.fixture
def window():
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    yield w
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()


def _window_with_a_cloud(window):
    cloud = _cloud()
    window.viewport.history.execute(AddPointCloudCommand(cloud))
    window.georef_tray.base_map.sync_point_clouds()
    window.georef_tray.site.sync()
    return cloud


def _count_repaints(monkeypatch, window):
    painted = []
    for vp in window.shown_viewports():
        monkeypatch.setattr(vp, "update",
                            lambda *_a, v=vp: painted.append(v))
    return painted


def test_a_drag_of_the_slider_is_live_and_one_undo_step(window, monkeypatch):
    from PySide6.QtWidgets import QSlider
    cloud = _window_with_a_cloud(window)
    bm = window.georef_tray.base_map
    slider = bm._cloud_size
    assert isinstance(slider, QSlider) and slider.isEnabled()
    assert (slider.minimum(), slider.maximum()) == (1, 10)
    history = window.viewport.history
    steps = len(history.undo_stack)
    painted = _count_repaints(monkeypatch, window)
    slider.setSliderDown(True)                      # the press
    for value in (3, 5, 8):
        slider.setValue(value)
        assert cloud.point_size == value            # live…
        assert bm._cloud_size_value.text() == f"{value} px"
    assert len(painted) >= 3                        # …in the views
    assert len(history.undo_stack) == steps         # no step yet
    slider.setSliderDown(False)                     # the release
    assert len(history.undo_stack) == steps + 1
    assert cloud.point_size == 8.0
    history.undo()                                  # the whole drag
    assert cloud.point_size == 2.0
    bm.sync_point_clouds()                          # as an undo does
    assert slider.value() == 2 and bm._cloud_size_value.text() == "2 px"


def test_a_drag_back_to_where_it_was_makes_no_step(window):
    cloud = _window_with_a_cloud(window)
    slider = window.georef_tray.base_map._cloud_size
    history = window.viewport.history
    steps = len(history.undo_stack)
    slider.setSliderDown(True)
    slider.setValue(6)
    slider.setValue(2)
    slider.setSliderDown(False)
    assert len(history.undo_stack) == steps and cloud.point_size == 2.0


def test_the_keys_change_the_size_a_step_each(window):
    from PySide6.QtTest import QTest
    cloud = _window_with_a_cloud(window)
    slider = window.georef_tray.base_map._cloud_size
    history = window.viewport.history
    steps = len(history.undo_stack)
    QTest.keyClick(slider, Qt.Key_Right)
    QTest.keyClick(slider, Qt.Key_Right)
    assert cloud.point_size == 4.0
    assert len(history.undo_stack) == steps + 2
    history.undo()
    assert cloud.point_size == 3.0


def test_the_site_tab_slider_drags_as_one_step_too(window, monkeypatch):
    from PySide6.QtWidgets import QSlider
    cloud = _window_with_a_cloud(window)
    site = window.georef_tray.site
    bm = window.georef_tray.base_map
    slider = site.cloud_size
    assert isinstance(slider, QSlider) and slider.isEnabled()
    history = window.viewport.history
    steps = len(history.undo_stack)
    painted = _count_repaints(monkeypatch, window)
    slider.setSliderDown(True)
    slider.setValue(4)
    slider.setValue(7)
    assert cloud.point_size == 7.0 and painted
    assert site.cloud_size_value.text() == "7 px"
    assert bm._cloud_size.value() == 7
    assert len(history.undo_stack) == steps
    slider.setSliderDown(False)
    assert len(history.undo_stack) == steps + 1
    history.undo()
    assert cloud.point_size == 2.0
    bm.sync_point_clouds()                          # as an undo does
    site.sync()
    assert slider.value() == 2 and site.cloud_size_value.text() == "2 px"


# ---- The snap index, off the UI thread ----------------------------------------

@pytest.fixture
def held_index(monkeypatch):
    """Every cloud gets an index, and its making waits for ``go``; who made
    it is recorded."""
    monkeypatch.setattr(pc, "SNAP_INDEX_FROM", 1)
    go = threading.Event()
    makers = []
    real = pc.SnapIndex

    class _Held(real):
        def __init__(self, positions):
            makers.append(threading.current_thread())
            assert go.wait(10)
            super().__init__(positions)

    monkeypatch.setattr(pc, "SnapIndex", _Held)
    yield go, makers
    go.set()


def _wait_until(ready, timeout=10.0):
    end = time.time() + timeout
    while not ready():
        assert time.time() < end, "it never came"
        time.sleep(0.01)


def test_the_snap_skips_a_cloud_until_its_index_is_made(held_index):
    go, makers = held_index
    scene = Scene()
    cloud = pc.PointCloud(np.array([[5.0, 5.0, 0.0]], np.float32))
    scene.point_clouds.append(cloud)
    vp = _viewport_double(scene)
    assert vp._point_cloud_snap(102, 99) is None     # not waited for…
    _wait_until(lambda: makers)
    assert vp._point_cloud_snap(102, 99) is None
    assert len(makers) == 1                          # …made once, apart
    assert makers[0] is not threading.main_thread()
    # A click, asked once, looks at every point instead of waiting.
    assert vp.pick_point_cloud(102, 99) is cloud
    go.set()
    _wait_until(lambda: cloud.ready_snap_index()[0])
    hit = vp._point_cloud_snap(102, 99)
    assert hit is not None and (hit.x(), hit.y()) == (5.0, 5.0)
    assert len(makers) == 1


def test_points_changed_while_indexing_get_no_stale_index(held_index):
    go, makers = held_index
    cloud = pc.PointCloud(_grid(4))
    thread = pc.index_in_background([cloud])
    assert pc.index_in_background([cloud]) is None   # under way already
    cloud.positions = cloud.positions + 1.0          # new points…
    cloud.revision += 1
    go.set()
    thread.join(10)
    assert cloud.ready_snap_index() == (False, None)  # …the old index not
    assert cloud._snap_index is None
    thread = pc.index_in_background([cloud])         # these points' own
    thread.join(10)
    ready, index = cloud.ready_snap_index()
    assert ready and index is not None and len(makers) == 2


def test_an_index_that_cannot_be_made_is_not_tried_again(monkeypatch):
    monkeypatch.setattr(pc, "SNAP_INDEX_FROM", 1)
    tries = []

    def broken(_positions):
        tries.append(1)
        raise MemoryError

    monkeypatch.setattr(pc, "SnapIndex", broken)
    cloud = pc.PointCloud(_grid(4))
    pc.index_in_background([cloud]).join(10)
    assert pc.index_in_background([cloud]) is None
    assert tries == [1] and cloud.ready_snap_index() == (False, None)


def test_opening_a_document_makes_the_index_in_the_background(
        window, tmp_path, held_index):
    go, makers = held_index
    scene = Scene()
    scene.point_clouds.append(pc.PointCloud(_grid(6)))
    path = tmp_path / "scan.igz"
    igz.save_scene(scene, path)
    assert window.open_path(path)
    (cloud,) = window.viewport.scene.point_clouds
    thread = window._cloud_indexing
    assert thread is not None and thread.is_alive()  # opened, not waited
    assert cloud.ready_snap_index() == (False, None)
    go.set()
    thread.join(10)
    assert makers and all(t is not threading.main_thread() for t in makers)
    assert cloud.ready_snap_index()[0]


# ---- The import says where the cloud is ---------------------------------------

def _scan_file(tmp_path, name="scan.xyz"):
    path = tmp_path / name
    path.write_text("0 0 0\n1 0 0\n0 1 0\n1 1 0.5\n", encoding="utf-8")
    return path


def test_the_import_says_the_layer_is_locked_only_when_it_is(window,
                                                             tmp_path):
    hint = tr("On the locked «{layer}» layer: unlock it to move the cloud",
              layer=POINT_CLOUD_LAYER)
    assert window.import_point_cloud(_scan_file(tmp_path, "a.xyz"))
    message = window.statusBar().currentMessage()
    assert message.startswith(tr("Imported {name}", name="a.xyz"))
    assert hint in message
    window.layers_dock.panel.set_locked([POINT_CLOUD_LAYER], False)
    assert window.import_point_cloud(_scan_file(tmp_path, "b.xyz"))
    message = window.statusBar().currentMessage()
    assert message.startswith(tr("Imported {name}", name="b.xyz"))
    assert hint not in message
