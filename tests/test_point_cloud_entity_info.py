# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Entity Info says what a selected point cloud is (#1920).

Once the import's message is gone, nothing told a LINKED cloud (a COPC
file the document points to, georef/copc_cloud.py) from one EMBEDDED in the
document (georef/pointcloud.py), nor which file a linked one depends on.

* One linked cloud: its kind and name, the points in its file, its link in
  words (loaded, still looked for, or why not), the file's path, and «Show
  in folder» (only while the file is open: a path not found, or on another
  computer of the network, is never touched) and «Relocate…» (while it is
  not).
* One embedded cloud: the points kept of the file's, and the name of the
  file it was imported from — its NAME only, as the document stores it;
  an older document knows none.
* Several clouds, maybe among other things: how many, and how many linked.
* The panel follows the link: the loader finding the file after a document
  opened, Relocate… and its undo.

The fake engine of tests/test_copc_linked.py stands in for the Rust module,
so this runs where it is not built, as in CI."""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.history import AddPointCloudCommand  # noqa: E402
from core.layers import Layer, is_taggable  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz  # noqa: E402
from georef import copc_cloud as cc  # noqa: E402
from georef import copc_loader as cl  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests.test_copc_linked import (_doc_with, _linked, _octree,  # noqa: E402,F401
                                    _resolve, _settle, _write, fake)

_app = QApplication.instance() or QApplication([])

#: The layer the tests put their clouds on: unlocked, so they can be
#: selected (the import's own layer is made locked).
LAYER = "Scans"

POS = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0.5]], np.float64)


def _close(w) -> None:
    """Close a window with no «save?» box over its changes."""
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture
def window(fake):  # noqa: F811 — the fake engine, from test_copc_linked
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    yield w
    _close(w)


@pytest.fixture
def revealed(monkeypatch):
    """The folders «Show in folder» was asked to open (none really is)."""
    import core.desktop_open as desktop_open
    calls = []
    monkeypatch.setattr(desktop_open, "reveal_in_folder",
                        lambda path: calls.append(str(path)) or True)
    return calls


def _panel(window):
    return window.tray.entity_info


def _add(window, *clouds, select=True):
    """``clouds`` in the window's document, on an unlocked layer, selected
    (with whatever else is selected already) and the panel refreshed."""
    scene = window.viewport.scene
    if scene.layer(LAYER) is None:
        scene.layers.append(Layer(LAYER))
    for cloud in clouds:
        cloud.layer = LAYER
        window.viewport.history.execute(AddPointCloudCommand(cloud))
    if select:
        scene.select(clouds, additive=True)
    _panel(window).refresh()
    return _panel(window)


def _text(panel) -> str:
    """The panel's description as read: its markup out."""
    import re
    return re.sub(r"<[^>]+>", "", panel._label.text().replace("<br>", "\n"))


def _wait_for(check, timeout=10.0):
    end = time.time() + timeout
    while not check():
        assert time.time() < end, "never happened"
        _app.processEvents()
        time.sleep(0.005)
    for _ in range(3):
        _app.processEvents()


def _pending(tmp_path, name="scan"):
    """A linked cloud as an opened document has it: not looked for yet."""
    cloud = _linked(tmp_path, name=name)
    entry = cloud.link_entry(tmp_path)
    (got,) = pc.unpack_clouds([entry], lambda _m: b"", tmp_path)
    assert got.status == cc.PENDING
    return got


# ---- One linked cloud ---------------------------------------------------------------

def test_a_linked_cloud_says_it_is_linked_and_where_its_file_is(
        window, tmp_path, revealed):
    cloud = _linked(tmp_path)
    assert cloud.status == cc.READY
    cloud.header["point_count"] = 12_345_678         # grouped, not 12345678
    panel = _add(window, cloud)
    text = _text(panel)
    assert "Linked point cloud" in text
    assert "Name: scan" in text
    assert "Points in the file: 12,345,678" in text
    assert "Status: Loaded" in text
    assert "embedded" not in text
    # The file, whole in the field's tooltip and when it has the focus.
    assert panel._cloud_row.isVisibleTo(panel)
    assert panel._cloud_path.path() == cloud.path
    assert panel._cloud_path.toolTip() == cloud.path
    assert panel._cloud_path.isReadOnly()
    assert panel._cloud_reveal.isEnabled()
    assert not panel._cloud_relocate.isEnabled()
    panel._cloud_reveal.click()
    assert revealed == [cloud.path]
    # Its layer is the generic row's; a cloud has no lock of its own.
    assert panel._layer_box.isVisibleTo(panel)
    assert panel._layer_box.currentData() == LAYER
    assert panel._hidden_check.isHidden() and panel._locked_check.isHidden()


def test_a_long_path_is_cut_in_the_middle_and_whole_while_focused(
        window, tmp_path):
    deep = tmp_path / ("carpeta muy larga " * 6).strip() / "más adentro"
    path = _write(deep / "fachada norte.copc.laz", "deep", _octree())
    cloud = cc.load_or_link(path, 1000)
    panel = _add(window, cloud)
    field = panel._cloud_path
    field.resize(160, field.sizeHint().height())
    field._show()
    shown = field.text()
    assert "…" in shown and len(shown) < len(cloud.path)
    assert shown.startswith(cloud.path[:2])         # the drive stays…
    assert shown.endswith(".copc.laz")              # …and the file's name
    # Clicked into, it holds the whole path: what is selected and copied.
    # (Offscreen nothing gets the focus for real: asked as if it had it.)
    field.hasFocus = lambda: True
    field._show()
    assert field.text() == cloud.path
    field.hasFocus = lambda: False
    field._show()
    assert field.text() == shown


def test_the_path_field_never_widens_the_tray(window, tmp_path):
    deep = tmp_path / ("x" * 120) / ("y" * 120)
    path = _write(deep / "scan.copc.laz", "wide", _octree())
    panel = _add(window, cc.load_or_link(path, 1000))
    _app.processEvents()
    assert panel._cloud_row.isVisibleTo(panel)
    assert panel.minimumSizeHint().width() <= 245


@pytest.mark.parametrize("status,words", [
    (cc.MISSING, "scan: file not found"),
    (cc.UNREADABLE, "scan: the file cannot be read"),
    (cc.NO_ENGINE, "scan: this build cannot read COPC point clouds"),
    (cc.NETWORK, "scan: on another computer of the network"),
])
def test_a_link_that_is_not_open_says_why_and_offers_relocate(
        window, tmp_path, revealed, status, words):
    cloud = _linked(tmp_path)
    cloud.detach(status, status)
    panel = _add(window, cloud)
    text = _text(panel)
    assert "Linked point cloud" in text
    assert f"Status: {words}" in text
    assert not panel._cloud_reveal.isEnabled()
    assert panel._cloud_relocate.isEnabled()
    # Not even asked directly: the file is not open.
    panel._on_cloud_reveal()
    panel._cloud_reveal.click()
    assert revealed == []


def test_a_cloud_still_looked_for_says_so(window, tmp_path, revealed):
    cloud = _pending(tmp_path)
    panel = _add(window, cloud)
    assert "Status: Looking for the file…" in _text(panel)
    assert not panel._cloud_reveal.isEnabled()
    assert panel._cloud_relocate.isEnabled()
    panel._on_cloud_reveal()
    assert revealed == []


def test_a_path_on_another_computer_is_shown_and_never_touched(
        window, tmp_path, revealed, monkeypatch):
    far = r"\\server\share\scans\far.copc.laz"
    entry = {"kind": "copc", "name": "far", "link": {"abs": far},
             "header": {"min": [0, 0, 0], "max": [1, 1, 1],
                        "point_count": 1_000_000}}
    (cloud,) = pc.unpack_clouds([entry], lambda _m: b"", tmp_path)
    tried = []

    def open_fn(path):
        tried.append(path)
        raise FileNotFoundError(path)

    loader = cl.CopcLoader(open_fn=open_fn)
    try:
        _resolve([cloud], loader)
    finally:
        loader.close(wait=2)
    assert cloud.status == cc.NETWORK and tried == []
    # Whatever Python asks of a path from here on is recorded.
    touched = []
    real_stat = os.stat

    def stat(path, *a, **k):
        if "server" in str(path):
            touched.append(str(path))
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", stat)
    panel = _add(window, cloud)
    text = _text(panel)
    assert "Points in the file: 1,000,000" in text
    assert "another computer of the network" in text
    assert panel._cloud_path.path() == far
    assert not panel._cloud_reveal.isEnabled()
    assert panel._cloud_relocate.isEnabled()
    panel._on_cloud_reveal()
    assert revealed == [] and touched == []


def test_relocate_in_the_panel_is_the_windows_for_this_cloud(
        window, tmp_path, monkeypatch):
    other = _linked(tmp_path, name="other")
    other.detach(cc.MISSING, "not_found")
    cloud = _linked(tmp_path)
    cloud.detach(cc.MISSING, "not_found")
    _add(window, other, select=False)
    panel = _add(window, cloud)
    asked = []
    monkeypatch.setattr(window, "relocate_point_cloud",
                        lambda c, path=None: asked.append(c) or False)
    panel._cloud_relocate.click()
    assert asked == [cloud]                 # this one, not the tray's first


# ---- One embedded cloud ---------------------------------------------------------------

def test_an_embedded_cloud_says_what_was_kept_and_where_it_came_from(
        window):
    cloud = pc.PointCloud(POS, name="fachada",
                          source=r"C:\Users\ana\Levantamiento\fachada.las",
                          total_points=1_234_567)
    panel = _add(window, cloud)
    text = _text(panel)
    assert "Point cloud embedded in the document" in text
    assert "Name: fachada" in text
    assert "4 of 1,234,567 points kept" in text
    assert "Imported from: fachada.las" in text
    # Where the file stood on the author's disk is nobody's business.
    assert "ana" not in text and "Levantamiento" not in text
    assert "Linked" not in text
    assert panel._cloud_row.isHidden()
    assert panel._layer_box.isVisibleTo(panel)


def test_an_embedded_cloud_of_an_older_document_shows_no_source(window):
    cloud = pc.PointCloud(POS, name="vieja")
    panel = _add(window, cloud)
    text = _text(panel)
    assert "Point cloud embedded in the document" in text
    assert "Points: 4" in text                      # nothing thinned
    assert "points kept" not in text
    assert "Imported from" not in text


def test_a_name_with_markup_is_shown_as_it_is(window):
    cloud = pc.PointCloud(POS, name="<b>a & b</b>", source="x<y>.las")
    panel = _add(window, cloud)
    text = panel._label.text()
    assert "&lt;b&gt;a &amp; b&lt;/b&gt;" in text
    assert "x&lt;y&gt;.las" in text


# ---- The source's name in the document ------------------------------------------------

@pytest.mark.parametrize("source", ["/home/ana/scans/f.las",
                                    r"C:\Users\ana\f.las", "f.las"])
def test_the_source_name_goes_and_comes_back_without_its_folder(source):
    meta, blobs = pc.pack_clouds([pc.PointCloud(POS, source=source)])
    assert meta[0]["source"] == "f.las"
    (back,) = pc.unpack_clouds(meta, blobs.get)
    assert back.source == "f.las"


def test_a_document_from_before_1588_comes_back_with_the_name_only():
    meta, blobs = pc.pack_clouds([pc.PointCloud(POS)])
    meta[0]["source"] = r"C:\Users\ana\scans\f.las"   # as it was written then
    (back,) = pc.unpack_clouds(meta, blobs.get)
    assert back.source == "f.las"


@pytest.mark.parametrize("stored", [None, "", 3, ["f.las"], "C:/scans/"])
def test_an_older_or_damaged_entry_has_no_source(stored):
    meta, blobs = pc.pack_clouds([pc.PointCloud(POS)])
    assert "source" not in meta[0]                  # none was known
    if stored is not None:
        meta[0]["source"] = stored
    (back,) = pc.unpack_clouds(meta, blobs.get)
    assert back.source is None


def test_the_source_name_survives_a_document(tmp_path):
    import json
    import zipfile
    scene = Scene()
    scene.point_clouds.append(pc.PointCloud(
        POS, name="f", source=str(tmp_path / "private" / "f.las")))
    doc = tmp_path / "doc.igz"
    igz.save_scene(scene, doc)
    with zipfile.ZipFile(doc) as z:
        raw = z.read("document.json").decode("utf-8")
    (entry,) = json.loads(raw)["scene"]["point_clouds"]
    assert entry["source"] == "f.las" and "private" not in raw
    back = Scene()
    igz.load_into(back, doc)
    assert back.point_clouds[0].source == "f.las"


# ---- Several -----------------------------------------------------------------------

def test_several_clouds_are_counted_with_the_linked_ones(window, tmp_path,
                                                         revealed):
    from PySide6.QtGui import QVector3D as V
    linked = _linked(tmp_path)
    embedded = pc.PointCloud(POS)
    scene = window.viewport.scene
    face = scene.mesh.add_face([V(20, 0, 0), V(21, 0, 0), V(21, 1, 0),
                                V(20, 1, 0)])
    scene.select([face])
    panel = _add(window, linked, embedded)
    text = _text(panel)
    assert "Selection" in text
    assert "2 point clouds (1 linked)" in text
    assert "1 faces" in text
    assert panel._cloud_row.isHidden()             # no buttons
    describe = panel._describe
    assert "2 point clouds" in describe([embedded, pc.PointCloud(POS)])
    assert "linked" not in describe([embedded, pc.PointCloud(POS)])
    assert "1 point cloud (linked)" in describe([linked, face])
    assert "1 point cloud" in describe([embedded, face])
    assert "3 point clouds (2 linked)" in describe(
        [linked, _linked(tmp_path, name="b"), embedded])
    assert revealed == []


# ---- The layer row --------------------------------------------------------------------

def test_the_layer_row_moves_a_cloud_and_undo_puts_it_back(window, tmp_path):
    cloud = pc.PointCloud(POS)
    assert is_taggable(cloud) and is_taggable(_linked(tmp_path))
    scene = window.viewport.scene
    scene.layers.append(Layer("Otra"))
    panel = _add(window, cloud)
    index = panel._layer_box.findData("Otra")
    panel._layer_box.setCurrentIndex(index)
    assert cloud.layer == "Otra"
    window.viewport.history.undo()
    assert cloud.layer == LAYER


# ---- Following the link -----------------------------------------------------------------

def test_the_panel_follows_the_loader_finding_the_file(window, tmp_path):
    """A document just opened: its cloud is looked for off the UI thread;
    when the answer comes, the panel says so — the answer changes neither
    the selection nor the document, so nothing else would refresh it."""
    cloud = _pending(tmp_path)
    panel = _add(window, cloud)
    assert "Looking for the file…" in _text(panel)
    window._find_linked_clouds()
    _wait_for(lambda: cloud.status != cc.PENDING)
    assert cloud.status == cc.READY
    assert "Status: Loaded" in _text(panel)
    assert panel._cloud_reveal.isEnabled()
    assert not panel._cloud_relocate.isEnabled()


def test_the_panel_follows_the_loader_not_finding_it(window, tmp_path):
    cloud = _pending(tmp_path)
    (tmp_path / "scans" / "scan.copc.laz").unlink()
    panel = _add(window, cloud)
    window._find_linked_clouds()
    _wait_for(lambda: cloud.status != cc.PENDING)
    assert "Status: scan: file not found" in _text(panel)
    assert panel._cloud_relocate.isEnabled()


def test_the_tray_mirroring_the_clouds_refreshes_only_what_changed(
        window, tmp_path, monkeypatch):
    cloud = _linked(tmp_path)
    panel = _add(window, cloud)
    bm = window.georef_tray.base_map
    calls = []
    real = panel.refresh
    monkeypatch.setattr(panel, "refresh",
                        lambda: calls.append(1) or real())
    bm.sync_point_clouds()
    assert calls == []                      # the link is as shown
    cloud.detach(cc.MISSING, "not_found")
    bm.sync_point_clouds()
    assert calls == [1]
    assert "file not found" in _text(panel)
    window.viewport.scene.clear_selection()
    bm.sync_point_clouds()                  # a cloud no longer selected
    assert len(calls) == 2
    assert "Linked" not in _text(panel)
    bm.sync_point_clouds()
    assert len(calls) == 2


def test_the_panel_follows_relocate_and_its_undo(window, tmp_path, revealed,
                                                 monkeypatch):
    from views.filedialogs import file_dialogs
    cloud = _linked(tmp_path)
    cloud.detach(cc.MISSING, "not_found")
    panel = _add(window, cloud)
    assert "file not found" in _text(panel)
    found = _write(tmp_path / "found" / "scan.copc.laz", "scan", _octree())
    monkeypatch.setattr(file_dialogs, "getOpenFileName",
                        lambda *a, **k: (str(found), ""))
    panel._cloud_relocate.click()                  # the file dialog: found
    assert cloud.status == cc.READY
    assert "Status: Loaded" in _text(panel)
    assert panel._cloud_path.path() == cloud.path
    assert os.path.samefile(cloud.path, found)
    assert panel._cloud_reveal.isEnabled()
    assert not panel._cloud_relocate.isEnabled()
    panel._cloud_reveal.click()
    assert revealed == [cloud.path]
    window._on_undo()
    assert cloud.status == cc.MISSING
    assert "Status: scan: file not found" in _text(panel)
    assert not panel._cloud_reveal.isEnabled()
    assert panel._cloud_relocate.isEnabled()
    window._on_redo()
    assert "Status: Loaded" in _text(panel)
    _settle(cl.copc_loader())


# ---- Every language fits --------------------------------------------------------------

@pytest.mark.parametrize("lang", ["en", "es", "de", "ru"])
def test_a_linked_cloud_keeps_properties_narrow(fake, tmp_path, lang):  # noqa: F811
    from core.i18n import current_language, set_language
    from views.main_window import MainWindow
    before = current_language()
    set_language(lang)
    try:
        w = MainWindow()
        w.show()
        try:
            cloud = _linked(tmp_path)
            cloud.detach(cc.MISSING, "not_found")
            panel = _add(w, cloud)
            _app.processEvents()
            assert panel._cloud_row.isVisibleTo(panel)
            assert panel.minimumSizeHint().width() <= 245
            if lang != "en":
                assert "Relocate" not in panel._cloud_relocate.text()
                assert panel._cloud_reveal.text() != "Show in folder"
                assert "Linked point cloud" not in panel._label.text()
        finally:
            _close(w)
    finally:
        set_language(before)
