# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The whole library downloaded for working offline, and a model fetched
off the interface thread so a slow connection never freezes the window."""
from __future__ import annotations

import json
import time
import zipfile

import pytest

from core import library


def _wait(job, seconds=10.0):
    end = time.monotonic() + seconds
    while not job.finished and time.monotonic() < end:
        time.sleep(0.01)
    assert job.finished, "the background download never finished"


@pytest.fixture
def served(tmp_path, monkeypatch):
    src = tmp_path / "sitio"
    (src / "miniaturas").mkdir(parents=True)
    (src / "modelos").mkdir(parents=True)
    models = []
    for i in range(12):
        ident = "m%02d" % i
        models.append({"id": ident, "nombre": ident, "categoria": "Varios",
                       "obj": "a.obj", "cm": ["10", "10", "10"]})
        (src / "miniaturas" / (ident + ".png")).write_bytes(b"\x89PNG")
        with zipfile.ZipFile(src / "modelos" / (ident + ".zip"), "w") as z:
            z.writestr("a.obj", "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    (src / "index.json").write_text(json.dumps(
        {"version": 1, "modelos": models}), encoding="utf-8")
    monkeypatch.setenv("INGETRAZO_LIBRARY", str(src))
    monkeypatch.setenv("INGETRAZO_TEXTURE_CACHE",
                       str(tmp_path / "cache" / "tex"))
    monkeypatch.setattr(library, "active_bulk", None)
    return src


def test_the_whole_library_lands_and_then_works_with_no_server(served,
                                                              monkeypatch):
    entries = library.index()
    assert len(library.missing(entries)) == 12
    job = library.start_bulk(entries)
    _wait(job)
    assert (job.done, job.failed) == (12, 0)
    assert library.missing(entries) == []
    monkeypatch.setenv("INGETRAZO_LIBRARY", str(served) + "-no-existe")
    for e in entries:
        assert library.model_file(e) is not None
        assert library.cached_thumbnail(e["id"]) is not None


def test_a_second_run_only_fetches_what_is_missing(served):
    entries = library.index()
    assert library.model_dir("m00") and library.thumbnail("m00")
    job = library.BulkDownload(entries)
    assert job.total == 11            # resumes: what is on disk is skipped


def test_nothing_missing_means_nothing_to_do(served):
    entries = library.index()
    _wait(library.start_bulk(entries))
    again = library.BulkDownload(entries)
    assert again.total == 0 and again.finished


def test_a_model_the_server_lost_is_counted_not_fatal(served):
    (served / "modelos" / "m05.zip").unlink()
    job = library.start_bulk(library.index())
    _wait(job)
    assert job.failed == 1 and job.done == 12
    assert library.missing(library.index()) == ["m05"]


def test_a_cancelled_download_stops_and_keeps_what_arrived(served):
    job = library.BulkDownload(library.index())
    job.cancel()
    job.start()
    _wait(job)
    assert job.cancelled and job.done < job.total


def test_models_stay_zipped_until_one_is_used(served):
    _wait(library.start_bulk(library.index()))
    root = library.library_cache() / "modelos"
    assert len(list(root.glob("*.zip"))) == 12
    assert not any(p.is_dir() for p in root.iterdir())
    assert library.model_file(library.index()[0]) is not None


def test_a_half_unpacked_model_never_counts_as_downloaded(served):
    # A folder left behind by a program closed mid-unpack has a .part name;
    # the model itself is only there once it is complete.
    part = library.library_cache() / "modelos" / "m01.part-1"
    part.mkdir(parents=True)
    (part / "a.obj").write_text("v 0 0 0\n")
    assert not library.model_cached("m01")
    assert library.model_dir("m01") is not None
    assert library.model_cached("m01")


def test_inserting_downloads_off_the_interface_thread(served):
    entry = library.index()[3]
    assert not library.model_cached("m03")
    job = library.fetch_model_async(entry)
    _wait(job)
    assert job.path is not None and job.path.name == "a.obj"


def _until(cond, seconds=10.0):
    from PySide6.QtWidgets import QApplication
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert cond()


def test_the_dialog_offers_the_download_and_inserts_after_fetching(
        served, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
    from views.library_dialog import LibraryDialog
    app = QApplication.instance() or QApplication([])  # noqa: F841

    class Win(QWidget):
        inserted = []

        def insert_library_component(self, entry):
            self.inserted.append(entry["id"])
    win = Win()
    dlg = LibraryDialog(win)
    assert dlg._bulk_btn.isEnabled()

    # A model not on disk: the click starts a background fetch and the
    # piece is handed over when it lands.
    dlg._list.setCurrentRow(2)
    dlg._insert()
    assert not dlg._insert_btn.isEnabled()
    _until(lambda: win.inserted == ["m02"])

    dlg2 = LibraryDialog(win)
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    dlg2._toggle_bulk()
    _until(lambda: not dlg2._bulk_btn.isEnabled() and dlg2._bulk is None)
    assert library.missing(library.index()) == []


def test_the_search_reads_the_index_on_disk_only(served, monkeypatch):
    # Before the index was ever fetched, a search returns nothing at once
    # and fetches it in the background; it never waits on the network.
    monkeypatch.setattr(library, "_index_fetch_started", False)
    assert library.cached_index() is None
    assert library.search("m0") == []
    end = time.monotonic() + 5
    while library.cached_index() is None and time.monotonic() < end:
        time.sleep(0.01)
    assert [e["id"] for e in library.search("M0")][:2] == ["m00", "m01"]
    assert library.search("   ") == []
    assert len(library.search("m", limit=5)) == 5


def test_the_tray_search_lists_library_models_and_inserts_them(served):
    from PySide6.QtWidgets import QApplication, QWidget
    from core import component_categories
    from views.component_tree import ComponentEntry, ComponentTree
    from views.tray import ComponentsPanel
    app = QApplication.instance() or QApplication([])  # noqa: F841
    library.index()                       # the index on disk

    class Win(QWidget):
        inserted = []

        def insert_library_component(self, entry):
            self.inserted.append(entry["id"])
    win = Win()
    tree = ComponentTree(component_categories.Taxonomy(
        library.library_cache() / "tax.json"),
        [ComponentEntry(key="component:x", label="Mesa m07 propia",
                        tip="", insert=lambda: None)])
    holder = type("H", (), {})()
    holder._window = win
    tree.extra_title = "Biblioteca"
    tree.extra_search = lambda q: ComponentsPanel._library_matches(holder, q)
    tree.extra_icon = library.cached_thumbnail
    tree.search.setText("m07")
    heads = [tree.tree.topLevelItem(i)
             for i in range(tree.tree.topLevelItemCount())]
    lib = [h for h in heads if h.text(0).startswith("Biblioteca")]
    assert len(lib) == 1 and lib[0].childCount() == 1
    leaf = lib[0].child(0)
    assert "m07" in leaf.text(0)
    tree._on_activated(leaf)
    assert win.inserted == ["m07"]
    from views.component_tree import _REF
    assert tree._starter_for(leaf.data(0, _REF)) is not None
    tree.search.setText("")
    assert not [tree.tree.topLevelItem(i) for i in
                range(tree.tree.topLevelItemCount())
                if tree.tree.topLevelItem(i).text(0).startswith("Biblioteca")]


def test_the_window_downloads_in_the_background_then_places(served,
                                                           monkeypatch):
    from PySide6.QtWidgets import QApplication
    from views.main_window import MainWindow
    app = QApplication.instance() or QApplication([])  # noqa: F841
    win = MainWindow()
    placed = []
    monkeypatch.setattr(win, "_start_place_shared",
                        lambda source, build: placed.append(source))
    try:
        entry = library.index()[4]
        assert not library.model_cached("m04")
        win.insert_library_component(entry)
        assert placed == []                  # returned at once, not placed yet
        win.insert_library_component(entry)  # a second click is not a twin
        _until(lambda: placed == ["library:m04"])
        assert library.model_cached("m04")
        win.insert_library_component(entry)  # on disk now: straight away
        assert placed == ["library:m04", "library:m04"]
    finally:
        win.close()
