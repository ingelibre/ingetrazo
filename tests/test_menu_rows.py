# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Menus over the views (views/menu_rows.py): the «Composition Guides»
row lit as «Style» is while its list is open, and every popup of a view's
label — its menu, «Style», «Perspective», the list of guides — inside the
views, never over the command and help bar."""
from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtWidgets import QApplication, QMenu

if QApplication.instance() is None:
    QApplication(sys.argv[:1])


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()


def _four_views(win):
    # Smaller than the screen, with room under it: Qt alone would let a
    # popup run over the command bar and out of the window.
    win.setGeometry(20, 20, 700, 460)
    win.show()
    win.set_view_layout("four")
    QApplication.processEvents()
    assert len(win.shown_viewports()) == 4
    return win._doc.view_grid


def _grid_rect(grid):
    return QRect(grid.mapToGlobal(QPoint(0, 0)), grid.size())


def _bar_rect(win):
    bar = win.statusBar()
    return QRect(bar.mapToGlobal(QPoint(0, 0)), bar.size())


def _label_menu(cell):
    menu = cell.header.menu()
    menu.aboutToShow.emit()
    return menu


def _close(*menus):
    for m in menus:
        m.close()
    QApplication.processEvents()


# ---- where a popup goes (no window) ------------------------------------------
BOUNDS = QRect(0, 0, 1000, 700)


def test_a_submenu_opens_on_the_right_with_tops_level():
    from views.menu_rows import popup_spot
    at, h = popup_spot(QRect(100, 100, 200, 24), QSize(150, 200), BOUNDS)
    assert (at, h) == (QPoint(300, 100), 200)


def test_a_submenu_flips_left_when_the_right_has_no_room():
    from views.menu_rows import popup_spot
    at, _h = popup_spot(QRect(700, 100, 200, 24), QSize(150, 200), BOUNDS)
    assert at == QPoint(550, 100)


def test_a_submenu_rises_so_that_its_foot_stays_in():
    from views.menu_rows import popup_spot
    at, _h = popup_spot(QRect(100, 600, 200, 24), QSize(150, 300), BOUNDS)
    assert at == QPoint(300, 400)


def test_a_menu_opens_over_its_button_when_there_is_no_room_below():
    from views.menu_rows import popup_spot
    at, _h = popup_spot(QRect(10, 600, 60, 20), QSize(150, 300), BOUNDS,
                        below=True)
    assert at == QPoint(10, 300)
    at, _h = popup_spot(QRect(10, 100, 60, 20), QSize(150, 300), BOUNDS,
                        below=True)
    assert at == QPoint(10, 120)


def test_a_popup_taller_than_the_views_gets_their_height():
    from views.menu_rows import popup_spot
    at, h = popup_spot(QRect(100, 300, 200, 24), QSize(150, 900), BOUNDS)
    assert h == 700 and at.y() == 0


def test_with_no_bounds_the_popup_goes_where_asked():
    from views.menu_rows import popup_spot
    at, h = popup_spot(QRect(100, 100, 200, 24), QSize(150, 900), None)
    assert (at, h) == (QPoint(300, 100), 900)


# ---- the row lit as «Style» --------------------------------------------------
def _colour(menu, x, y):
    QApplication.processEvents()
    return menu.grab().toImage().pixelColor(x, y).name()


def test_the_guides_row_stays_lit_while_its_list_is_open(win):
    """As «Style» while its submenu is open: the theme's selected colour,
    behind the row's name."""
    _lit_as_style(win)


def test_on_slate_the_row_wears_the_sheets_selected_colour(monkeypatch):
    """Slate paints a menu's selected entry with its sheet; the row takes
    the very same accent and strength from views/theme.py (switching the
    theme in a test is left out: it crashes Qt on exit, on main too)."""
    from views import theme
    monkeypatch.setattr(theme, "_applied", theme.SLATE)
    back, text = theme.menu_selected_colours()
    accent = theme.accent_color()
    rule = (f"QMenu::item:selected {{ background: rgba({accent.red()}, "
            f"{accent.green()}, {accent.blue()}, {back.alpha()}); "
            f"color: {text.name()}; }}")
    assert rule in theme.sheet_for(theme.SLATE)
    assert back.alpha() == theme.MENU_SELECTED_ALPHA


def test_on_dark_and_light_the_row_wears_the_highlight(monkeypatch):
    from PySide6.QtGui import QPalette
    from views import theme
    monkeypatch.setattr(theme, "_applied", theme.DARK)
    back, text = theme.menu_selected_colours()
    pal = QApplication.instance().palette()
    assert back == pal.color(QPalette.ColorRole.Highlight)
    assert text == pal.color(QPalette.ColorRole.HighlightedText)


def _lit_as_style(win):
    grid = _four_views(win)
    cell = grid.cells[0]
    menu = _label_menu(cell)
    menu.popup(cell.header.mapToGlobal(cell.header.rect().bottomLeft()))
    QApplication.processEvents()
    row = cell.header._composition_action.row
    style_act = cell.header._style_menu.menuAction()
    sg = menu.actionGeometry(style_act)
    rg = menu.actionGeometry(cell.header._composition_action)
    x = rg.left() + row.label.geometry().right() - 4
    plain = _colour(menu, x, rg.center().y())
    menu.setActiveAction(style_act)
    lit = _colour(menu, x, sg.center().y())
    cell.header._style_menu.close()
    menu.setActiveAction(None)
    assert lit != plain
    assert not row.is_lit()
    row.open_list()
    QApplication.processEvents()
    assert row.list_menu.isVisible()
    assert row.is_lit()
    assert _colour(menu, x, rg.center().y()) == lit
    row.list_menu.close()
    QApplication.processEvents()
    assert not row.is_lit()
    assert _colour(menu, x, rg.center().y()) == plain
    _close(menu)


def test_the_guides_list_entries_are_the_menus_own(win):
    """Their hover stays Qt's own, as in «Style»: plain menu entries."""
    from views.scene_tabs import CompositionGuidesRow
    grid = _four_views(win)
    menu = _label_menu(grid.cells[0])
    row = grid.cells[0].header._composition_action.row
    assert isinstance(row, CompositionGuidesRow)
    assert type(row.list_menu) is QMenu
    _close(menu)


# ---- inside the views --------------------------------------------------------
def test_a_lower_views_menu_and_its_style_stay_in_the_views(win):
    grid = _four_views(win)
    views = _grid_rect(grid)
    bar = _bar_rect(win)
    cell = grid.cells[2]                         # lower left
    menu = _label_menu(cell)
    menu.popup(QPoint(views.left() + 5, views.bottom() - 10))
    QApplication.processEvents()
    assert views.contains(menu.geometry()), (views, menu.geometry())
    style = cell.header._style_menu
    # Asked to open over the bar, as Qt would at the window's foot.
    style.popup(QPoint(menu.geometry().right(), bar.top()))
    QApplication.processEvents()
    assert style.isVisible()
    assert views.contains(style.geometry()), (views, style.geometry())
    assert not style.geometry().intersects(bar)
    assert style.geometry().left() >= menu.geometry().right() - 2 \
        or style.geometry().right() <= menu.geometry().left() + 2
    _close(style, menu)


def test_a_lower_views_list_of_guides_stays_in_the_views(win):
    grid = _four_views(win)
    views = _grid_rect(grid)
    bar = _bar_rect(win)
    cell = grid.cells[3]                         # lower right
    menu = _label_menu(cell)
    menu.popup(QPoint(views.right() - 5, views.bottom() - 10))
    QApplication.processEvents()
    row = cell.header._composition_action.row
    row.open_list()
    QApplication.processEvents()
    placed = row.list_menu.geometry()
    assert views.contains(placed), (views, placed)
    assert not placed.intersects(bar)
    # Beside the menu, not over it.
    assert placed.right() <= menu.geometry().left() + 2 \
        or placed.left() >= menu.geometry().right() - 2
    _close(row.list_menu, menu)


def test_a_menu_taller_than_the_views_scrolls_inside_them(win):
    from PySide6.QtWidgets import QStyle
    from views.menu_rows import keep_in_views
    from views.theme import ChromeStyle
    grid = _four_views(win)
    views = _grid_rect(grid)
    tall = QMenu(grid.cells[2].header)
    for i in range(120):
        tall.addAction(f"entry {i}")
    keep_in_views(tall, grid.cells[2].header)
    tall.popup(QPoint(views.left() + 5, views.top() + 5))
    QApplication.processEvents()
    assert views.contains(tall.geometry()), (views, tall.geometry())
    # The program's style lets it scroll (the tests keep Qt's own style:
    # asked directly, without setting it on the program).
    chrome = ChromeStyle("Fusion")
    hint = QStyle.StyleHint.SH_Menu_Scrollable
    assert chrome.styleHint(hint, None, tall)
    _close(tall)
    # Closed, it is an ordinary menu again.
    assert not chrome.styleHint(hint, None, tall)
    assert tall.maximumHeight() > 10000


def test_one_view_alone_bounds_its_menus_too(win):
    from views.menu_rows import views_bounds
    win.setGeometry(100, 80, 1000, 700)
    win.show()
    QApplication.processEvents()
    vp = win.viewport
    got = views_bounds(vp)
    assert got is not None
    assert not got.intersects(_bar_rect(win))
