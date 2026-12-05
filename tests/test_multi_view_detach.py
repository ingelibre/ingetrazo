# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A view of several taken to a window of its own, for a second monitor
(views/multi_view.py, DetachedViewWindow): its label's menu offers it under
Maximize, the other views share the grid, the view keeps working as in the
grid (the tool, the keys, the readouts, the undo history), and it comes
back from its menu or by closing the window. The window goes to the back
with its project's tab, goes with the project and with the app, and where
it was is remembered by project file."""
from __future__ import annotations

import gc
import sys

import pytest
from PySide6.QtCore import (QCoreApplication, QEvent, QEventLoop, QPointF,
                            QSettings, Qt, QTimer)
from PySide6.QtGui import QEnterEvent, QMouseEvent, QVector3D as V
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication(sys.argv[:1])


def _wait(ms: int = 30) -> None:
    """Let queued calls and deferred deletes run (processEvents alone
    does not run deleteLater)."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture(autouse=True)
def _no_detached_left():
    yield
    QSettings().remove("views/detached")


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1400, 800)
    w.show()
    _wait()
    yield w
    for doc in list(w._documents):
        if doc.viewport is not None:
            doc.saved_content = doc.viewport.scene.content_version
    if w.viewport is not None:
        w._saved_version = w.viewport.scene.version
    w.close()
    _wait()


def _grid(win):
    return win._doc.view_grid


def _in_grid(grid):
    return sorted(c.index for c in grid.cells
                  if not c.isHidden() and c.detached_window is None)


def _menu_actions(cell):
    menu = cell.header.menu()
    menu.aboutToShow.emit()
    return [a for a in menu.actions() if not a.isSeparator()]


# ---- the entry ------------------------------------------------------------------
def test_the_entry_sits_under_maximize(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    acts = _menu_actions(cell)
    assert acts[0].text().startswith("Maximize")
    assert acts[1].text() == "Open in a separate window"
    assert acts[1].isVisible()
    # The rest as before: Style and Perspective right after.
    assert acts[2].text() == "Style" and acts[3].text() == "Perspective"


def test_the_windows_own_view_does_not_go_out(win):
    win.set_view_layout("four")
    grid = _grid(win)
    main_cell = grid.cells[1]
    assert main_cell.viewport is win.viewport
    acts = _menu_actions(main_cell)
    assert not acts[1].isVisible()
    assert not grid.can_detach(main_cell)
    assert grid.detach(main_cell) is None


def test_one_view_offers_nothing_to_take_out(win):
    win.set_view_layout("four")
    win.set_view_layout("single")
    grid = _grid(win)
    assert not any(grid.can_detach(c) for c in grid.cells)
    assert not any(c.header.isVisible() for c in grid.cells)


def test_a_cell_the_layout_hides_cannot_go_out(win):
    win.set_view_layout("two")              # cells 0 and 1
    grid = _grid(win)
    assert grid.can_detach(grid.cells[0])
    assert not grid.can_detach(grid.cells[3])


# ---- out and back ---------------------------------------------------------------
def test_out_to_a_window_and_the_others_share_the_grid(win):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[0]
    out = grid.detach(cell)
    _wait()
    assert out is not None and cell.detached_window is out
    assert cell.window() is out and out.isWindow()
    assert out.isVisible() and not out.isModal()
    assert out.windowTitle() == "Untitled — Top"
    assert cell.header.isVisible()          # its label and menu go along
    assert _in_grid(grid) == [1, 2, 3]
    # Column A keeps only Front: no line across it.
    assert not grid.shows_two(grid.col_a) and grid.shows_two(grid.col_b)
    assert win.view_layout() == "four"
    acts = _menu_actions(cell)
    assert acts[1].text() == "Return to the main window"
    assert not acts[0].isEnabled()          # the window maximizes itself
    acts[1].trigger()
    _wait()
    assert cell.detached_window is None
    assert cell.window() is win
    assert _in_grid(grid) == [0, 1, 2, 3]
    assert grid.shows_two(grid.col_a)


def test_the_entry_takes_it_out(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[3]
    _menu_actions(cell)[1].trigger()
    _wait()
    assert cell.detached_window is not None
    assert cell.detached_window.windowTitle() == "Untitled — Right"


def test_closing_the_window_brings_the_view_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[2]
    out = grid.detach(cell)
    _wait()
    import weakref
    ref = weakref.ref(out)
    out.close()
    _wait(60)
    gc.collect()
    assert cell.detached_window is None
    assert cell.window() is win and not cell.isHidden()
    assert _in_grid(grid) == [0, 1, 2, 3]
    from shiboken6 import isValid
    assert ref() is None or not isValid(ref())   # the window went


def test_a_layout_without_the_view_brings_it_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    top, right = grid.cells[0], grid.cells[3]
    grid.detach(top)
    grid.detach(right)
    _wait()
    win.set_view_layout("two")              # keeps Top, not Right
    _wait()
    assert top.detached_window is not None
    assert right.detached_window is None and right.window() is win
    win.set_view_layout("single")
    _wait()
    assert top.detached_window is None and top.window() is win
    assert _in_grid(grid) == [1]


def test_a_maximized_view_going_out_gives_the_others_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[0]
    grid.toggle_maximized(cell)
    assert grid.maximized_index() == 0
    grid.detach(cell)
    _wait()
    assert grid.maximized_index() is None
    assert _in_grid(grid) == [1, 2, 3]
    # Ctrl+Space leaves it alone: it fills its own window.
    grid.toggle_maximized(cell)
    assert grid.maximized_index() is None


def test_the_title_follows_the_view_and_the_project(win, tmp_path):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[0]
    out = grid.detach(cell)
    cell.pick_view("left")
    assert out.windowTitle() == "Untitled — Left"
    win._doc.path = tmp_path / "casa.igz"
    win._update_title()
    assert out.windowTitle() == "casa.igz — Left"


def test_f11_puts_the_window_in_full_screen(win):
    win.set_view_layout("four")
    out = _grid(win).detach(_grid(win).cells[0])
    _wait()
    out._full_action.trigger()
    _wait()
    assert out.isFullScreen()
    out._full_action.trigger()
    _wait()
    assert not out.isFullScreen()


# ---- working there as in the grid ---------------------------------------------
def test_the_view_asks_the_main_window(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    out = _grid(win).detach(cell)
    vp = cell.viewport
    assert vp.window() is out
    assert out.statusBar() is win.statusBar()
    assert out._activate_tool == win._activate_tool
    assert out.main_window is win
    assert vp in win.shown_viewports()


def test_the_window_has_the_main_windows_shortcuts(win):
    win.set_view_layout("four")
    out = _grid(win).detach(_grid(win).cells[0])
    _wait()
    shared = set(map(id, out.actions()))
    assert id(win._undo_action) in shared
    assert id(win._tool_actions["line"]) in shared
    keys = [k.toString() for a in out.actions() for k in a.shortcuts()]
    assert len(keys) == len(set(keys)), "two actions on one key fire neither"


def test_tool_keys_work_in_the_window(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    out = _grid(win).detach(cell)
    _wait()
    out.activateWindow()
    cell.viewport.setFocus()
    _wait()
    if QApplication.activeWindow() is not out:
        pytest.skip("this platform does not activate windows")
    QTest.keyClick(cell.viewport, Qt.Key_L)
    _wait()
    assert win._tool_key(win.viewport.active_tool) == "line"
    QTest.keyClick(cell.viewport, Qt.Key_R)
    _wait()
    assert win._tool_key(win.viewport.active_tool) == "rectangle"


def test_the_view_out_picks_up_the_windows_tool(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    _grid(win).detach(cell)
    win._activate_tool("line")
    vp = cell.viewport
    QApplication.sendEvent(vp, QEnterEvent(QPointF(5, 5), QPointF(5, 5),
                                           QPointF(5, 5)))
    assert vp.active_tool is win.viewport.active_tool


def _click(vp, x, y):
    vp._dispatch_tool_click(QMouseEvent(
        QMouseEvent.MouseButtonPress, QPointF(x, y), Qt.LeftButton,
        Qt.LeftButton, Qt.NoModifier))


def test_drawn_out_there_shows_in_the_others_and_undoes_from_the_main(win):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[0]                    # Top
    grid.detach(cell)
    _wait()
    vp = cell.viewport
    scene = win.viewport.scene
    assert vp.scene is scene and vp.history is win.viewport.history
    changes = []
    win.viewport.sceneVersionChanged.connect(lambda v: changes.append(v))
    repainted = []
    other = grid.cells[2].viewport
    other.update = lambda *a: repainted.append(True)
    win._activate_tool("line")
    QApplication.sendEvent(vp, QEnterEvent(QPointF(5, 5), QPointF(5, 5),
                                           QPointF(5, 5)))
    before = len(scene.mesh.edges)
    _click(vp, 40, 40)
    _click(vp, 120, 60)
    assert len(scene.mesh.edges) > before, "the line is drawn"
    # The view says so once its frame is drawn (no GL offscreen: by hand).
    vp.sceneVersionChanged.emit(scene.version)
    assert changes, "the window hears of it"
    assert repainted, "the other views draw it"
    win._activate_tool("select")
    win._undo_action.trigger()
    _wait()
    assert len(scene.mesh.edges) == before


def test_readouts_out_there_reach_the_window(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    _grid(win).detach(cell)
    heard = []
    win.viewport.measurementChanged.connect(heard.append)
    cell.viewport.measurementChanged.emit("2,00 m")
    assert heard == ["2,00 m"]


def test_the_view_out_can_be_the_active_one(win):
    win.set_view_layout("four")
    grid = _grid(win)
    cell = grid.cells[0]
    grid.detach(cell)
    grid.set_active_cell(cell)
    assert win._active_view() is cell.viewport


# ---- with its project's tab ------------------------------------------------------
def test_the_window_goes_to_the_back_with_its_tab(win):
    first = win._doc
    win.set_view_layout("four")
    out = _grid(win).detach(_grid(win).cells[0])
    _wait()
    win.viewport.scene.version += 1         # not a blank tab to reuse
    second = win._new_document()
    _wait()
    assert win._doc is second
    assert not out.isVisible()
    win.activate_document(first)
    _wait()
    assert out.isVisible()


def test_closing_the_project_takes_the_window_along(win):
    import weakref
    win.viewport.scene.version += 1
    doc = win._new_document()
    win.set_view_layout("four")
    grid = doc.view_grid
    out = grid.detach(grid.cells[3])
    _wait()
    ref = weakref.ref(out)
    win.close_document(doc, ask=False)
    _wait(60)
    gc.collect()
    from shiboken6 import isValid
    assert ref() is None or not isValid(ref()) or not ref().isVisible()
    assert not any(w.objectName() == "detached_view" and w.isVisible()
                   for w in QApplication.topLevelWidgets())


def test_quitting_leaves_no_window_behind(win):
    win.set_view_layout("four")
    grid = _grid(win)
    grid.detach(grid.cells[0])
    grid.detach(grid.cells[2])
    _wait()
    win._doc.saved_content = win.viewport.scene.content_version
    win._saved_version = win.viewport.scene.version
    assert win.close()
    _wait()
    assert not any(w.objectName() == "detached_view" and w.isVisible()
                   for w in QApplication.topLevelWidgets())
    # Where they were stays for the next time (the cells are still out, as
    # the user left them: nothing came back to the grid on the way out).
    assert grid.cells[0].detached_window is not None


# ---- remembered by project file -----------------------------------------------
def test_where_it_was_is_kept_and_comes_back(win, tmp_path):
    from views.multi_view import detached_for, remember_detached
    path = tmp_path / "plaza.igz"
    win._doc.path = path
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach(grid.cells[0])
    _wait()
    out.setGeometry(120, 90, 400, 300)  # in the offscreen 800x600 screen
    _wait(500)                              # it settles: remembered
    where = out.pos()
    entries = detached_for(path)
    assert [e["cell"] for e in entries] == [0]
    assert entries[0]["geometry"]
    # Brought back by hand: forgotten.
    grid.attach(grid.cells[0])
    assert detached_for(path) == []
    # Restored from what was kept.
    remember_detached(path, entries)
    grid.restore_detached(detached_for(path))
    _wait()
    again = grid.cells[0].detached_window
    assert again is not None
    assert again.size().width() == 400 and again.size().height() == 300
    assert again.pos() == where


def test_a_screen_no_longer_there_keeps_the_view_in(win):
    win.set_view_layout("four")
    grid = _grid(win)
    made = grid.restore_detached([{"cell": 0, "geometry": "",
                                   "screen": "HDMI-9-not-here"}])
    assert made == []
    assert grid.cells[0].detached_window is None
    assert _in_grid(grid) == [0, 1, 2, 3]


def test_odd_entries_are_left_alone(win):
    win.set_view_layout("four")
    grid = _grid(win)
    made = grid.restore_detached([{"cell": 1}, {"cell": 9}, {"cell": True},
                                  "x", {"cell": "0"}, {"cell": 2,
                                                       "geometry": "@@@"}])
    assert [w.cell.index for w in made] == [2]   # a bad geometry: placed anew


def test_a_bad_store_reads_as_nothing(win):
    from views.multi_view import DETACHED_KEY, detached_for
    QSettings().setValue(DETACHED_KEY, "{not json")
    assert detached_for("/x.igz") == []
    QSettings().setValue(DETACHED_KEY, '{"/x.igz": 3}')
    assert detached_for("/x.igz") == []


def test_reopening_the_file_brings_the_window_back(win, tmp_path):
    path = tmp_path / "casa.igz"
    win.viewport.scene.mesh.add_face(
        [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    win.viewport.scene.version += 1
    win.set_view_layout("four")
    win._do_save(path)
    win._doc.path = path
    grid = _grid(win)
    grid.detach(grid.cells[3])
    _wait()
    doc = win._doc
    win._new_document()
    win.close_document(doc, ask=False)
    _wait(60)
    win.open_path(path)
    _wait()
    grid = _grid(win)
    assert win.view_layout() == "four"
    assert grid.cells[3].detached_window is not None
    assert grid.cells[3].detached_window.windowTitle() == "casa.igz — Right"


# ---- menus and the radial menu out there ---------------------------------------
def test_the_views_menus_stay_in_the_window_out_there(win):
    from views.menu_rows import views_bounds
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    out = _grid(win).detach(cell)
    _wait()
    from PySide6.QtCore import QPoint, QRect
    out.setGeometry(40, 30, 500, 400)
    _wait()
    bounds = views_bounds(cell.header)
    want = QRect(out.mapToGlobal(QPoint(0, 0)), out.size()).intersected(
        out.screen().availableGeometry())
    # Its own window: not the grid it came from (the window's parent),
    # in the main window, perhaps on another screen.
    assert bounds == want


def test_the_radial_menu_opens_over_the_view_out_there(win, monkeypatch):
    from PySide6.QtCore import QPoint
    from views import radial_menu as rm
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    _grid(win).detach(cell)
    _wait()
    vp = cell.viewport
    monkeypatch.setattr(rm, "_global_cursor", lambda: vp.mapToGlobal(
        QPoint(vp.width() // 2, vp.height() // 2)))
    rm.save(True, rm.DEFAULT_TOOLS)
    try:
        rm.sync(win)
        ctl = win._radial_menu
        assert ctl._can_open(vp) is vp
    finally:
        QSettings().remove(rm.ENABLED_KEY)
        QSettings().remove(rm.TOOLS_KEY)
        ctl = win.__dict__.get("_radial_menu")
        if ctl is not None:
            ctl.shutdown()
