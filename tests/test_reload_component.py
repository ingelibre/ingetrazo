# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Reload a component from its file: a component inserted from a document
(My Library, File ▸ Import ▸ IngeTrazo) remembers the file, and a right
click reads it again — every copy takes the new definition and stays where
it is. The ground external references stand on."""
from __future__ import annotations
from tests.menu_flat import flat

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.group import Group, copy_group, world_mesh  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _box(path, height):
    """A 1 x 1 x ``height`` box of loose geometry from the origin, saved as
    ``path`` — the chair of a library file, before and after an edit."""
    scene = Scene()
    m = scene.mesh
    h = float(height)
    p = [QVector3D(0, 0, 0), QVector3D(1, 0, 0), QVector3D(1, 1, 0),
         QVector3D(0, 1, 0), QVector3D(0, 0, h), QVector3D(1, 0, h),
         QVector3D(1, 1, h), QVector3D(0, 1, h)]
    for loop in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        m.add_face([p[i] for i in loop])
    igz.save_scene(scene, path)
    return path


def _bounds(group):
    mesh = world_mesh(group)
    xs = [v.position.x() for v in mesh.vertices]
    ys = [v.position.y() for v in mesh.vertices]
    zs = [v.position.z() for v in mesh.vertices]
    return ((round(min(xs), 6), round(min(ys), 6), round(min(zs), 6)),
            (round(max(xs), 6), round(max(ys), 6), round(max(zs), 6)))


@pytest.fixture
def window():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    w._saved_version = w.viewport.scene.version   # no "save?" modal
    w.close()


def _chairs(window, tmp_path):
    """silla.igz inserted twice (the second turned a quarter), a third copy
    inside a group, and the definition kept in the file."""
    from core.history import KeepComponentCommand
    path = _box(tmp_path / "silla.igz", 0.5)
    scene = window.viewport.scene
    a = window.import_igz_path(path, at=(4.0, 0.0, 0.0))
    b = copy_group(a, QVector3D(0, 6, 0))
    turn = QMatrix4x4()
    turn.translate(0, 6, 0)
    turn.rotate(90, 0, 0, 1)
    b.xform = turn
    scene.groups.append(b)
    inner = copy_group(a, QVector3D(0, 0, 0))
    inner.xform = QMatrix4x4()
    inner.xform.translate(10, 0, 0)
    holder = Group(name="Conjunto")
    holder.adopt([inner])
    scene.groups.append(holder)
    window.viewport.history.execute(KeepComponentCommand(a))
    return path, a, b, inner


# --- the file it came from ---------------------------------------------------

def test_an_inserted_file_remembers_its_whole_path(window, tmp_path):
    path = _box(tmp_path / "silla.igz", 0.5)
    comp = window.import_igz_path(path, at=(0, 0, 0))
    assert comp.is_component(), "loose geometry arrives as a component"
    assert comp.source == str(path.resolve())
    assert window.reload_source(comp) == path.resolve()


def test_the_path_survives_the_igz(window, tmp_path):
    path = _box(tmp_path / "silla.igz", 0.5)
    window.import_igz_path(path, at=(0, 0, 0))
    doc = tmp_path / "plano.igz"
    igz.save_scene(window.viewport.scene, doc)
    back = Scene()
    igz.load_into(back, doc)
    assert [g.source for g in back.groups if g.source] == [
        str(path.resolve())]


def test_a_file_known_only_by_name_is_found_next_to_the_drawing(tmp_path):
    from core.insert import source_file
    _box(tmp_path / "silla.igz", 0.5)
    g = Group(name="Silla")
    g.xform = QMatrix4x4()
    g.source = "silla.igz"                      # a document from before
    assert source_file(g, tmp_path / "plano.igz", folders=[]) == (
        tmp_path / "silla.igz")
    assert source_file(g, None, folders=[]) is None


def test_a_moved_file_is_found_in_the_library_folders(tmp_path):
    from core.insert import source_file
    lib = tmp_path / "biblioteca"
    (lib / "sillas").mkdir(parents=True)
    moved = _box(lib / "sillas" / "Silla.igz", 0.5)
    g = Group(name="Silla")
    g.xform = QMatrix4x4()
    g.source = str(tmp_path / "antes" / "silla.igz")    # no longer there
    assert source_file(g, None, folders=[lib]) == moved


def test_no_file_for_a_component_modelled_here_or_from_an_obj(tmp_path):
    from core.insert import source_file
    g = Group(name="Mesa")
    g.xform = QMatrix4x4()
    assert source_file(g, None, folders=[tmp_path]) is None
    g.source = "mesa.obj"                       # the online library
    (tmp_path / "mesa.obj").write_text("")
    assert source_file(g, tmp_path / "x.igz", folders=[tmp_path]) is None


def test_placements_of_finds_every_copy(window, tmp_path):
    from core.insert import placements_of
    _path, a, b, inner = _chairs(window, tmp_path)
    scene = window.viewport.scene
    found = placements_of(scene, a.mesh)
    assert a in found and b in found and inner in found
    assert len(found) == 4, "and the template kept in the file"


# --- Reload ------------------------------------------------------------------

def test_reload_renews_every_copy_and_each_stays_put(window, tmp_path):
    path, a, b, inner = _chairs(window, tmp_path)
    scene = window.viewport.scene
    before = {id(g): _bounds(g) for g in (a, b)}
    a.name = "Silla del comedor"              # a copy named on its own
    _box(path, 2.0)                           # the file was edited
    assert window.reload_component(a) == 4
    for g in (a, b, inner):
        assert g.mesh is a.mesh
    for g in (a, b):
        lo, hi = _bounds(g)
        assert lo == before[id(g)][0], "each copy stays where it was"
        assert hi[2] == pytest.approx(2.0), "with the new height"
    holder = scene.groups[-1]
    assert _bounds(holder)[1][2] == pytest.approx(2.0)
    assert holder.name == "Conjunto"
    assert a.name == "Silla del comedor"
    window.viewport.history.undo()
    for g in (a, b):
        assert _bounds(g) == before[id(g)]
    window.viewport.history.redo()
    assert _bounds(a)[1][2] == pytest.approx(2.0)


def test_reload_keeps_the_copys_own_paint_layer_and_uid(window, tmp_path):
    path, a, _b, _inner = _chairs(window, tmp_path)
    a.material = {"color": (1.0, 0.0, 0.0)}
    a.layer = "Mobiliario"
    uid = a.uid
    _box(path, 1.0)
    window.reload_component(a)
    assert a.material == {"color": (1.0, 0.0, 0.0)}
    assert a.layer == "Mobiliario" and a.uid == uid


def test_reload_from_reads_another_file_and_remembers_it(window, tmp_path,
                                                         monkeypatch):
    from views.filedialogs import file_dialogs
    path, a, b, _inner = _chairs(window, tmp_path)
    other = _box(tmp_path / "taburete.igz", 0.8)
    monkeypatch.setattr(file_dialogs, "getOpenFileName",
                        lambda *_a, **_k: (str(other), ""))
    assert window.reload_component_from(a) == 4
    assert _bounds(b)[1][2] == pytest.approx(0.8)
    assert a.source == b.source == str(other.resolve())
    window.viewport.history.undo()
    assert a.source == b.source == str(path.resolve())


def test_a_missing_file_opens_the_dialog(window, tmp_path, monkeypatch):
    from views.filedialogs import file_dialogs
    path, a, _b, _inner = _chairs(window, tmp_path)
    path.unlink()
    monkeypatch.setattr("core.user_library.folders", lambda: [tmp_path])
    asked = []
    monkeypatch.setattr(file_dialogs, "getOpenFileName",
                        lambda *_a, **_k: asked.append(1) or ("", ""))
    version = window.viewport.scene.version
    assert window.reload_component(a) == 0
    assert asked, "Reload asks for the file it cannot find"
    assert window.viewport.scene.version == version


def test_an_unreadable_file_changes_nothing(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    path, a, _b, _inner = _chairs(window, tmp_path)
    mesh = a.mesh
    path.write_bytes(b"not a document")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a_, **_k: warned.append(a_))
    assert window.reload_component(a) == 0
    assert warned and a.mesh is mesh


def test_the_document_being_edited_is_refused(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    path, a, _b, _inner = _chairs(window, tmp_path)
    window._current_path = path
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a_, **_k: warned.append(a_))
    mesh = a.mesh
    assert window.reload_component(a, path) == 0
    assert warned and a.mesh is mesh


# --- where it is offered -----------------------------------------------------

def _menu_texts(win, monkeypatch):
    import views.main_window as mw
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu
    opened = []

    class _NoModal(QMenu):
        def exec(self, *_a, **_k):          # noqa: A003 - Qt's name
            opened.append(self)

    monkeypatch.setattr(mw, "QMenu", _NoModal)
    win.show_viewport_context_menu(QPoint(0, 0))
    return [act.text() for act in flat(opened[-1])]


def test_the_right_click_names_the_file(window, tmp_path, monkeypatch):
    from core.i18n import tr
    _path, a, b, _inner = _chairs(window, tmp_path)
    scene = window.viewport.scene
    scene.selection.clear()
    scene.selection.update([a, b])              # two copies of one
    texts = _menu_texts(window, monkeypatch)
    assert tr("Reload · {name}", name="silla.igz") in texts
    assert tr("Reload From…") in texts


def test_no_reload_for_two_different_components(window, tmp_path,
                                                monkeypatch):
    from core.i18n import tr
    _path, a, _b, _inner = _chairs(window, tmp_path)
    mesa = window.import_igz_path(_box(tmp_path / "mesa.igz", 0.7),
                                  at=(20, 0, 0))
    scene = window.viewport.scene
    scene.selection.clear()
    scene.selection.update([a, mesa])
    texts = _menu_texts(window, monkeypatch)
    assert tr("Reload From…") not in texts


def test_a_component_with_no_file_still_offers_reload(window, monkeypatch):
    from core.i18n import tr
    g = Group(name="Banco")
    g.mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                     QVector3D(1, 1, 0)])
    g.xform = QMatrix4x4()
    scene = window.viewport.scene
    scene.groups.append(g)
    scene.selection.clear()
    scene.selection.add(g)
    texts = _menu_texts(window, monkeypatch)
    assert tr("Reload") in texts and tr("Reload From…") in texts


def test_the_in_model_list_offers_reload(window, tmp_path):
    from core.i18n import tr
    _path, a, _b, _inner = _chairs(window, tmp_path)
    panel = window.tray.components
    texts = [t for t, *_ in panel._in_model_actions([a])]
    assert tr("Reload · {name}", name="silla.igz") in texts
    assert tr("Reload From…") in texts


def test_the_right_click_keeps_its_top_short(window, tmp_path, monkeypatch):
    """«El menú se hace largo» (Marco, 17-12): a component's entries of one
    kind go into a submenu; what is used every day stays at the top."""
    import views.main_window as mw
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu
    from core.i18n import tr
    _path, a, _b, _inner = _chairs(window, tmp_path)
    scene = window.viewport.scene
    scene.selection.clear()
    scene.selection.update([a])
    opened = []

    class _NoModal(QMenu):
        def exec(self, *_a, **_k):          # noqa: A003 - Qt's name
            opened.append(self)

    monkeypatch.setattr(mw, "QMenu", _NoModal)
    # The app's own entries: an extension loaded by an earlier test of the
    # same run (CI batches) adds its own, grouped apart, and something an
    # earlier test copied adds Paste and Paste in Place (18-12: 24 in CI).
    monkeypatch.setattr(window, "_ext_context_menus", [], raising=False)
    from formats import clip as clip_transfer
    monkeypatch.setattr(clip_transfer, "available", lambda: False)
    monkeypatch.setattr(window.viewport, "clipboard", None, raising=False)
    window.show_viewport_context_menu(QPoint(0, 0))
    top = [x for x in opened[-1].actions() if not x.isSeparator()]
    texts = [x.text() for x in top]
    assert len(top) <= 22, texts
    for daily in ("Lock", "Cut", "Copy", "Delete", "Undo"):
        assert tr(daily) in texts
    subs = {x.text(): x.menu() for x in top if x.menu() is not None}
    inside = [x.text() for x in subs[tr("Component")].actions()]
    assert tr("Make Unique") in inside and tr("Make Unique") not in texts
    assert tr("Flip Along") in [x.text() for x in subs[tr("Modify")].actions()]
    seps = [x.isSeparator() for x in opened[-1].actions()]
    assert not seps[0] and not seps[-1]
    assert not any(p and q for p, q in zip(seps, seps[1:]))
