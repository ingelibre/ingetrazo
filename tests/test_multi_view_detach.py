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
    assert [a.text() for a in acts[1:5]] == [
        "Make this the main view", "Swap with", "Open in a separate window",
        "Open the other views in a separate window"]
    assert [a.isVisible() for a in acts[1:5]] == [True, False, True, True]
    # The rest as before: Style and Perspective right after.
    assert acts[5].text() == "Style" and acts[6].text() == "Perspective"


def test_the_windows_own_view_does_not_go_out(win):
    win.set_view_layout("four")
    grid = _grid(win)
    main_cell = grid.cells[1]
    assert main_cell.viewport is win.viewport
    acts = _menu_actions(main_cell)
    assert not acts[1].isVisible() and not acts[3].isVisible()
    assert acts[2].isVisible()          # Swap with: the others come here
    assert acts[4].isVisible()          # the others, from the main view too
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
    assert acts[3].text() == "Return to the main window"
    assert not acts[0].isEnabled()          # the window maximizes itself
    acts[3].trigger()
    _wait()
    assert cell.detached_window is None
    assert cell.window() is win
    assert _in_grid(grid) == [0, 1, 2, 3]
    assert grid.shows_two(grid.col_a)


def test_the_entry_takes_it_out(win):
    win.set_view_layout("four")
    cell = _grid(win).cells[3]
    _menu_actions(cell)[3].trigger()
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


def test_reopening_with_a_view_out_leaves_no_old_gl_object(win, tmp_path,
                                                            monkeypatch):
    """The Plaza saved with a view in a separate window did not reopen on
    Windows (08-12): the view went out again (restore_detached), its GL
    context was made again, and the face-camera figures' VAOs of the old
    one were bound. The view that comes back out goes through
    ``_before_viewport_moves``, and a new context then forgets every lazy
    GL object (what ``initializeGL`` does; offscreen there is no GL)."""
    from views.main_window import MainWindow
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
    moved = []
    real = MainWindow._before_viewport_moves
    monkeypatch.setattr(MainWindow, "_before_viewport_moves",
                        staticmethod(lambda vp: (moved.append(vp), real(vp))))
    win.open_path(path)
    _wait()
    cell = _grid(win).cells[3]
    assert cell.detached_window is not None
    vp = cell.viewport
    assert vp in moved
    sentinel = object()
    for name in vp._LAZY_GL:
        setattr(vp, name, sentinel)
    vp._forget_context_objects()
    for name in ("_turn_vcol_vao", "_turn_tex_vao", "_turn_edges_vao",
                 "_turn_dback_vao", "_turn_vcol_vbo", "_turn_tex_vbo",
                 "_turn_edges_vbo", "_turn_dback_vbo", "_turn_pack",
                 "_turning_draws_memo"):
        assert getattr(vp, name) is None, name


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


# ---- which view is the main one ------------------------------------------------
def _cam(vp):
    c = vp.camera
    return (round(c.yaw, 6), round(c.pitch, 6), bool(c.perspective),
            round(c.distance, 6))


def test_make_this_the_main_view_trades_the_views(win):
    win.set_view_layout("four")
    grid = _grid(win)
    top, main_cell = grid.cells[0], grid.cells[1]
    top.set_part_locked("orbit", True)
    was_top, was_main = _cam(top.viewport), _cam(win.viewport)
    viewports = [c.viewport for c in grid.cells]
    acts = _menu_actions(top)
    assert acts[1].text() == "Make this the main view"
    acts[1].trigger()
    assert [c.viewport for c in grid.cells] == viewports   # nothing moved
    assert _cam(win.viewport) == was_top and _cam(top.viewport) == was_main
    assert main_cell.view == "top" and top.view == "perspective"
    assert main_cell.header.text() == "Top (orbit locked)"
    assert main_cell.part_locked("orbit") and not top.part_locked("orbit")
    assert grid.swapped_index() == 0
    assert grid.active_cell() is main_cell
    assert not win._is_dirty(), "not an edit of the document"
    # Again on the same view: as it was.
    _menu_actions(top)[1].trigger()
    assert _cam(win.viewport) == was_main and _cam(top.viewport) == was_top
    assert main_cell.view == "perspective" and top.view == "top"
    assert top.part_locked("orbit") and grid.swapped_index() == 0


def test_another_view_made_main_takes_the_main_ones_place(win):
    """The two trade places: the view in the main one goes where the one
    picked was (Marco: Front to the main view, Perspective to its place)."""
    win.set_view_layout("four")
    grid = _grid(win)
    top, front = grid.cells[0], grid.cells[2]
    grid.make_main(front)
    assert [c.view for c in grid.cells] == ["top", "front", "perspective",
                                            "right"]
    grid.make_main(top)                     # Top in, Front to Top's place
    assert [c.view for c in grid.cells] == ["front", "top", "perspective",
                                            "right"]
    assert grid.swapped_index() == 0
    grid.make_main(top)                     # again: undone
    assert [c.view for c in grid.cells] == ["top", "front", "perspective",
                                            "right"]

def test_the_main_view_is_not_offered_to_itself(win):
    win.set_view_layout("four")
    grid = _grid(win)
    assert not _menu_actions(grid.cells[1])[1].isVisible()
    grid.make_main(grid.cells[1])
    assert grid.swapped_index() is None


def test_the_styles_trade_places_too(win):
    from core.style import BUILTIN_STYLES
    win.set_view_layout("four")
    grid = _grid(win)
    top = grid.cells[0]
    doc_style = win.viewport.scene.display_style
    other = next(p for p in BUILTIN_STYLES if p.name != doc_style.name).copy()
    top.viewport.view_style = other
    grid.make_main(top)
    assert win.viewport.scene.display_style is other
    assert top.viewport._view_style().name == doc_style.name
    # The other views keep the style they showed.
    assert grid.cells[2].viewport._view_style().name == doc_style.name
    assert win.active_style() is other
    grid.make_main(top)
    assert win.viewport.scene.display_style.name == doc_style.name
    assert top.viewport.view_style.name == other.name
    assert not win._is_dirty()


def test_the_projection_trades_places(win):
    win.set_view_layout("four")
    grid = _grid(win)
    front = grid.cells[2]
    front.viewport.camera.set_projection("two_point") \
        if hasattr(front.viewport.camera, "set_projection") else None
    mode = front.projection_mode()
    main_mode = grid.cells[1].projection_mode()
    grid.make_main(front)
    assert grid.cells[1].projection_mode() == mode
    assert front.projection_mode() == main_mode


def test_the_view_made_main_stays_through_layouts(win):
    win.set_view_layout("four")
    grid = _grid(win)
    grid.make_main(grid.cells[0])
    win.set_view_layout("three")
    win.set_view_layout("four")
    assert grid.cells[1].view == "top" and grid.cells[0].view == "perspective"


# ---- the other views together in one window -----------------------------------
def test_the_other_views_go_out_together(win):
    from PySide6.QtWidgets import QSplitter
    win.set_view_layout("four")
    grid = _grid(win)
    acts = _menu_actions(grid.cells[1])
    assert acts[4].text() == "Open the other views in a separate window"
    acts[4].trigger()
    _wait()
    out = grid.group_window()
    assert out is not None and out.group and out.isVisible()
    assert [c.index for c in out.cells] == [0, 2, 3]
    assert all(c.window() is out for c in out.cells)
    assert out.windowTitle() == "Untitled — Top, Front, Right"
    # Laid out as in the grid: Top over Front, Right beside them.
    outer = out.findChildren(QSplitter)
    assert any(s.orientation() == Qt.Horizontal and s.count() == 2
               for s in outer)
    assert any(s.orientation() == Qt.Vertical and s.count() == 2
               for s in outer)
    # The window keeps its own view alone, the whole area.
    assert _in_grid(grid) == [1]
    QApplication.processEvents()
    assert grid.cells[1].width() >= grid.width() - 2
    # From the main view's label: back; from one out there too.
    acts = _menu_actions(grid.cells[1])
    assert acts[4].text() == "Return the other views to the main window"
    assert not _menu_actions(grid.cells[0])[4].isVisible()
    _menu_actions(grid.cells[2])[3].trigger()       # Return to the main…
    _wait()
    assert grid.group_window() is None
    assert all(c.detached_window is None for c in grid.cells)
    assert _in_grid(grid) == [0, 1, 2, 3]
    assert all(c.window() is win for c in grid.cells)


@pytest.mark.parametrize("layout, cells", [
    ("three", [0, 2]), ("two", [0]), ("two_stacked", [3]),
    ("three_mirror", [0, 2]), ("two_wide", [0])])
def test_the_other_views_of_each_layout(win, layout, cells):
    win.set_view_layout(layout)
    grid = _grid(win)
    out = grid.detach_others()
    _wait()
    assert [c.index for c in out.cells] == cells
    assert _in_grid(grid) == [1]
    grid.attach(out.cell)
    _wait()
    assert sorted(i for i in _in_grid(grid)) == sorted(cells + [1])


def test_closing_the_window_of_the_others_brings_them_all_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach_others()
    _wait()
    out.close()
    _wait(60)
    assert grid.group_window() is None
    assert _in_grid(grid) == [0, 1, 2, 3]


def test_views_out_one_by_one_join_the_others(win):
    win.set_view_layout("four")
    grid = _grid(win)
    grid.detach(grid.cells[3])
    _wait()
    out = grid.detach_others()
    _wait()
    assert [c.index for c in out.cells] == [0, 2, 3]
    assert len(grid.windows()) == 1


def test_the_main_view_can_be_picked_from_the_other_window(win):
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach_others()
    _wait()
    _menu_actions(grid.cells[3])[1].trigger()        # Right as the main
    assert grid.cells[1].view == "right"
    assert grid.cells[3].view == "perspective"
    assert grid.cells[3].window() is out             # nothing moved


def test_the_others_window_follows_its_tab_and_quitting(win):
    first = win._doc
    win.set_view_layout("four")
    out = _grid(win).detach_others()
    _wait()
    win.viewport.scene.version += 1
    win._new_document()
    _wait()
    assert not out.isVisible()
    win.activate_document(first)
    _wait()
    assert out.isVisible()
    win._doc.saved_content = win.viewport.scene.content_version
    win._saved_version = win.viewport.scene.version
    for doc in win._documents:
        doc.saved_content = doc.viewport.scene.content_version
    assert win.close()
    _wait()
    assert not any(w.objectName() == "detached_view" and w.isVisible()
                   for w in QApplication.topLevelWidgets())


def test_a_layout_change_brings_the_others_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    grid.detach_others()
    _wait()
    win.set_view_layout("two")
    _wait()
    assert grid.group_window() is None
    win.set_view_layout("single")
    assert _in_grid(grid) == [1]


def test_the_others_window_and_the_main_view_are_remembered(win, tmp_path):
    from views.multi_view import detached_for, main_view_for
    path = tmp_path / "plaza.igz"
    win._doc.path = path
    win.set_view_layout("four")
    grid = _grid(win)
    grid.make_main(grid.cells[0])
    out = grid.detach_others()
    _wait()
    out.setGeometry(100, 80, 420, 320)
    _wait(500)
    where = out.pos()
    entries = detached_for(path)
    assert [e.get("cells") for e in entries] == [[0, 2, 3]]
    main = main_view_for(path)
    assert main["last"] == 0
    assert main["cells"]["1"]["view"] == "top"
    assert main["cells"]["0"]["view"] == "perspective"
    # As if the file were opened again: views as they come, then put back.
    from views.multi_view import DETACHED_KEY
    kept = QSettings().value(DETACHED_KEY)
    grid.attach(out.cell)
    grid.make_main(grid.cells[0])
    assert grid.cells[1].view == "perspective"
    QSettings().setValue(DETACHED_KEY, kept)
    win._restore_detached(win._doc)
    _wait()
    assert grid.swapped_index() == 0
    assert grid.cells[1].view == "top" and grid.cells[0].view == "perspective"
    again = grid.group_window()
    assert again is not None and again.pos() == where


def test_odd_main_entries_are_left_alone(win):
    win.set_view_layout("four")
    grid = _grid(win)
    for entry in ({"cell": 1, "main": {}, "other": {}}, {"cell": 7},
                  {"cell": 0, "main": {"view": 3}, "other": {}},
                  {"cell": True}, {}, {"cells": {}},
                  {"cells": {"x": {"view": "top", "camera": {}}}},
                  {"cells": {"9": {"view": "top", "camera": {}}}},
                  {"cells": {"0": {"view": 1, "camera": {}}}},
                  {"cells": {"0": {"view": "top", "camera": {}}},
                   "last": 1}):
        assert not grid.restore_main_swap(entry)
    assert grid.swapped_index() is None


def test_the_first_form_of_the_store_still_reads(win):
    import json
    from views.multi_view import DETACHED_KEY, detached_for, main_view_for
    QSettings().setValue(DETACHED_KEY, json.dumps(
        {"/x.igz": [{"cell": 0, "geometry": "", "screen": ""}]}))
    assert detached_for("/x.igz") == [{"cell": 0, "geometry": "",
                                       "screen": ""}]
    assert main_view_for("/x.igz") is None


def test_reopening_brings_the_main_view_and_the_others_back(win, tmp_path):
    path = tmp_path / "casa.igz"
    win.viewport.scene.mesh.add_face(
        [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    win.viewport.scene.version += 1
    win.set_view_layout("four")
    win._do_save(path)
    win._doc.path = path
    grid = _grid(win)
    grid.make_main(grid.cells[3])
    grid.detach_others()
    _wait()
    doc = win._doc
    win._new_document()
    win.close_document(doc, ask=False)
    _wait(60)
    win.open_path(path)
    _wait()
    grid = _grid(win)
    assert grid.swapped_index() == 3 and grid.cells[1].view == "right"
    out = grid.group_window()
    assert out is not None
    assert out.windowTitle() == "casa.igz — Top, Front, Perspective"
    assert not win._is_dirty()


def test_the_others_share_their_window_evenly(win):
    from PySide6.QtWidgets import QSplitter
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach_others()
    out.resize(900, 600)
    _wait(60)
    across = next(s for s in out.findChildren(QSplitter)
                  if s.orientation() == Qt.Horizontal)
    down = next(s for s in out.findChildren(QSplitter)
                if s.orientation() == Qt.Vertical)
    a, b = across.sizes()
    assert abs(a - b) <= 0.1 * (a + b), "two columns of the same width"
    a, b = down.sizes()
    assert abs(a - b) <= 0.1 * (a + b), "Top and Front in halves"


# ---- the label's menu after a trip out and back (Marco's log, 05-12) ----------
def _open_all(cell):
    """Open the label's menu and each submenu, as a click does."""
    menu = cell.header.menu()
    menu.popup(cell.header.mapToGlobal(cell.header.rect().bottomLeft()))
    _wait(20)
    for act in menu.actions():
        if act.menu() is not None:
            act.menu().popup(menu.pos())
            _wait(10)
            act.menu().hide()
    menu.hide()
    _wait(10)


@pytest.mark.parametrize("together", [False, True])
def test_the_labels_menu_still_opens_after_going_out_and_back(
        win, monkeypatch, together):
    """Back from its window, a view's label menu raised «Internal C++
    object (QMenu) already deleted» each time it opened: deleting the
    window let go of its Style and Perspective submenus and of the
    composition guides' entries."""
    from shiboken6 import isValid
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[1]))
    win.set_view_layout("four")
    grid = _grid(win)
    for cell in grid.cells:
        _open_all(cell)
    for _ in range(2):
        out = (grid.detach_others() if together
               else grid.detach(grid.cells[0]))
        _wait(60)
        for cell in out.cells:
            _open_all(cell)                 # out there too
        grid.attach(out.cell)
        _wait(60)
        gc.collect()
        for cell in grid.cells:
            _open_all(cell)
    win.set_view_layout("two")
    win.set_view_layout("four")
    for cell in grid.cells:
        _open_all(cell)
    assert errors == []
    for cell in grid.cells:
        h = cell.header
        assert isValid(h._style_menu) and isValid(h._projection_menu)
        row = getattr(h._composition_action, "row", None)
        assert row is None or all(isValid(a)
                                  for a in row.guide_actions.values())


def test_a_label_menu_missing_a_submenu_is_made_again(win, monkeypatch):
    """Whatever takes one of its submenus away, the menu is made again at
    its next opening instead of raising on the dead one."""
    import shiboken6
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[1]))
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    _open_all(cell)
    shiboken6.delete(cell.header._style_menu)
    _open_all(cell)
    _open_all(cell)
    assert errors == []
    assert shiboken6.isValid(cell.header._style_menu)
    subs = [a.text() for a in cell.header.menu().actions()
            if a.menu() is not None]
    assert subs.count("Style") == 1 and subs.count("Perspective") == 1
    assert len(cell.header.menu().actions()) == 20      # once, not twice


# ---- «Swap with» from the main view (Marco, 05-12) -----------------------------
def _swap_menu(cell):
    acts = _menu_actions(cell)
    swap = next(a for a in acts if a.text() == "Swap with")
    sub = swap.menu()
    sub.aboutToShow.emit()
    return swap, sub


def test_swap_with_lists_the_other_views_in_the_grid_and_out(win):
    win.set_view_layout("four")
    grid = _grid(win)
    grid.detach_others()
    _wait()
    swap, sub = _swap_menu(grid.cells[1])
    assert swap.isVisible()
    assert [a.text() for a in sub.actions()] == [
        "Top (separate window)", "Front (separate window)",
        "Right (separate window)"]
    grid.attach(grid.cells[0])
    _wait()
    grid.detach(grid.cells[3])
    _wait()
    _swap, sub = _swap_menu(grid.cells[1])
    assert [a.text() for a in sub.actions()] == [
        "Top", "Front", "Right (separate window)"]


def test_swap_with_front_puts_perspective_in_its_place(win):
    """Marco's case: Perspective in the main window, Top, Front and Right
    in the other one; Front comes to the main window and Perspective takes
    its place out there — the labels say so."""
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach_others()
    _wait()
    front = grid.cells[2]
    was_front, was_main = _cam(front.viewport), _cam(win.viewport)
    _swap, sub = _swap_menu(grid.cells[1])
    next(a for a in sub.actions() if a.text().startswith("Front")).trigger()
    assert grid.cells[1].header.text() == "Front"
    assert front.header.text() == "Perspective"
    assert _cam(win.viewport) == was_front and _cam(front.viewport) == was_main
    assert front.window() is out                # nothing moved
    assert out.windowTitle() == "Untitled — Top, Perspective, Right"
    assert not win._is_dirty()
    # And back, from the same menu: Perspective is listed now.
    _swap, sub = _swap_menu(grid.cells[1])
    assert [a.text() for a in sub.actions()][1] == \
        "Perspective (separate window)"
    sub.actions()[1].trigger()
    assert grid.cells[1].header.text() == "Perspective"
    assert front.header.text() == "Front"


def test_swap_with_lists_each_view_once_by_name(win):
    """Windows round 0.6.5: Perspective picked in a view sent out, then
    the main Perspective traded into another, and «Swap with» listed
    «Perspective (separate window)» twice, alike. Each view is one entry,
    told apart by its number, and each trades its own view."""
    win.set_view_layout("four")
    grid = _grid(win)
    grid.cells[2].pick_view("perspective")
    grid.detach_others()
    _wait()
    grid.make_main(grid.cells[0])
    _swap, sub = _swap_menu(grid.cells[1])
    texts = [a.text() for a in sub.actions()]
    assert len(texts) == len(set(texts)) == 3
    assert texts == ["Perspective 1 (separate window)",
                     "Perspective 2 (separate window)",
                     "Right (separate window)"]
    sub.actions()[1].trigger()                 # the second one: cell 2
    assert grid.swapped_index() == 2
    assert grid.cells[1].view == "perspective" and grid.cells[2].view == "top"


def test_swap_with_is_not_offered_with_one_view_or_in_the_others(win):
    win.set_view_layout("four")
    grid = _grid(win)
    swap, _sub = _swap_menu(grid.cells[0])
    assert not swap.isVisible()               # only in the main view
    win.set_view_layout("single")
    assert grid.swap_candidates() == []


def test_make_main_from_the_separate_window_trades_labels(win):
    win.set_view_layout("four")
    grid = _grid(win)
    out = grid.detach_others()
    _wait()
    right = grid.cells[3]
    acts = _menu_actions(right)
    assert acts[1].text() == "Make this the main view" and acts[1].isVisible()
    acts[1].trigger()
    assert grid.cells[1].header.text() == "Right"
    assert right.header.text() == "Perspective"
    assert out.windowTitle() == "Untitled — Top, Front, Perspective"


def test_the_first_form_of_a_main_view_kept_still_comes_back(win):
    win.set_view_layout("four")
    grid = _grid(win)
    top_state = grid._view_state(grid.cells[0])
    main_state = grid._view_state(grid.cells[1])
    assert grid.restore_main_swap({"cell": 0, "main": top_state,
                                   "other": main_state})
    assert grid.cells[1].view == "top" and grid.cells[0].view == "perspective"
