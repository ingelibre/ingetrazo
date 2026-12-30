# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The radial menu of tools (#299: idea of @Felipe-Breia, design of
@vicc3d): off by default and then nothing changes; on, a held key over the
3D view opens eight fixed sectors, the direction picks one, the release
takes it, Esc closes it, and Preferences remembers the choice."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])

from views import radial_menu as rm  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_settings():
    st = QSettings()
    for key in (rm.ENABLED_KEY, rm.TOOLS_KEY, "shortcuts/" + rm.ACTION_NAME):
        st.remove(key)
    st.sync()
    yield
    for key in (rm.ENABLED_KEY, rm.TOOLS_KEY, "shortcuts/" + rm.ACTION_NAME):
        st.remove(key)
    st.sync()


@pytest.fixture
def win(monkeypatch):
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    _app.processEvents()
    vp = w.viewport
    # The pointer in the middle of the 3D view.
    monkeypatch.setattr(rm, "_global_cursor", lambda: vp.mapToGlobal(
        QPoint(vp.width() // 2, vp.height() // 2)))
    yield w
    ctl = w.__dict__.get("_radial_menu")
    if ctl is not None:
        ctl.shutdown()
    w._saved_version = w.viewport.scene.version
    w.close()
    _app.processEvents()


def _turn_on(w, tools=None):
    rm.save(True, tools or rm.DEFAULT_TOOLS)
    rm.sync(w)
    return w._radial_menu


def _key(w, kind, key=Qt.Key_V, text="v", auto=False):
    """A key event as the window system brings it: the ShortcutOverride
    first, then the press, to the 3D view."""
    vp = w.viewport
    if kind == QEvent.KeyPress:
        over = QKeyEvent(QEvent.ShortcutOverride, key, Qt.NoModifier, text,
                         auto)
        QApplication.sendEvent(vp, over)
    ev = QKeyEvent(kind, key, Qt.NoModifier, text, auto)
    QApplication.sendEvent(vp, ev)
    return ev


def _move(menu, dx, dy):
    pos = menu.center + QPointF(dx, dy)
    QApplication.sendEvent(menu, QMouseEvent(
        QEvent.MouseMove, pos, menu.mapToGlobal(pos), Qt.NoButton,
        Qt.NoButton, Qt.NoModifier))


def _active_key(w):
    tool = w.viewport.active_tool
    return next(k for k, t in w._tools.items() if t is tool)


def _menus(w):
    return w.viewport.findChildren(rm.RadialMenu)


# ---- geometry ------------------------------------------------------------------

@pytest.mark.parametrize("dx,dy,want", [
    (0, -50, 0),        # up
    (40, -40, 1),       # up-right
    (50, 0, 2),         # right
    (40, 40, 3),
    (0, 50, 4),         # down
    (-40, 40, 5),
    (-50, 0, 6),        # left
    (-40, -40, 7),
    (3, 4, None),       # the dead zone in the middle
])
def test_the_direction_picks_the_sector(dx, dy, want):
    assert rm.sector_at(dx, dy, dead=10) == want


def test_sector_borders_sit_half_a_sector_either_side():
    import math
    for deg, want in ((22.0, 0), (23.0, 1), (337.0, 7), (338.0, 0)):
        a = math.radians(deg)
        assert rm.sector_at(100 * math.sin(a), -100 * math.cos(a),
                            dead=10) == want


# ---- off ------------------------------------------------------------------------

def test_off_by_default_nothing_changes(win):
    from views.shortcuts import collect_actions
    assert not rm.is_enabled()
    assert win.__dict__.get("_radial_menu") is None
    assert not [a for a in collect_actions(win)
                if a.objectName() == rm.ACTION_NAME]
    over = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_V, Qt.NoModifier, "v")
    QApplication.sendEvent(win.viewport, over)
    assert not over.isAccepted()             # the key is not taken
    _key(win, QEvent.KeyPress)
    _key(win, QEvent.KeyRelease)
    assert not _menus(win)
    assert _active_key(win) == "select"


# ---- on ---------------------------------------------------------------------------

def test_held_key_opens_and_release_takes_the_sector(win):
    ctl = _turn_on(win)
    _key(win, QEvent.KeyPress)
    assert ctl.is_open() and ctl.menu.isVisible()
    _key(win, QEvent.KeyPress, auto=True)            # held: auto-repeat
    _key(win, QEvent.KeyRelease, auto=True)
    assert ctl.is_open()
    _move(ctl.menu, 90, 0)                           # east: Rectangle
    assert ctl.menu.highlight == 2
    _move(ctl.menu, 0, 90)                           # south: Push/Pull
    assert ctl.menu.highlighted_key() == "pushpull"
    ctl._held.invalidate()                           # held long, not tapped
    _key(win, QEvent.KeyRelease)
    assert not ctl.is_open()
    assert _active_key(win) == "pushpull"
    assert win._tool_actions["pushpull"].isChecked()


def test_menu_is_drawn_in_both_themes(win):
    from views.theme import DARK, LIGHT, apply_theme
    ctl = _turn_on(win)
    _key(win, QEvent.KeyPress)
    _move(ctl.menu, -60, -60)
    try:
        for mode in (LIGHT, DARK):
            apply_theme(_app, mode)
            image = ctl.menu.grab().toImage()
            c = ctl.menu.center.toPoint()
            # The disc is painted, the corners stay see-through.
            assert image.pixelColor(c + QPoint(0, ctl.menu.outer - 6)).alpha() > 0
            assert image.pixelColor(QPoint(1, 1)).alpha() == 0
    finally:
        apply_theme(_app, DARK)
        ctl.cancel()


def test_release_in_the_middle_after_a_hold_does_nothing(win):
    ctl = _turn_on(win)
    _key(win, QEvent.KeyPress)
    _move(ctl.menu, 2, 1)
    ctl._held.invalidate()
    _key(win, QEvent.KeyRelease)
    assert not ctl.is_open()
    assert _active_key(win) == "select"


def test_a_tap_leaves_it_open_and_a_click_takes_the_sector(win):
    ctl = _turn_on(win)
    _key(win, QEvent.KeyPress)
    _key(win, QEvent.KeyRelease)                     # at once: a tap
    assert ctl.is_open()
    pos = ctl.menu.center + QPointF(-80, 0)          # west: Rotate
    QApplication.sendEvent(ctl.menu, QMouseEvent(
        QEvent.MouseButtonPress, pos, ctl.menu.mapToGlobal(pos),
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    assert not ctl.is_open()
    assert _active_key(win) == "rotate"


def test_escape_closes_it_without_a_tool(win):
    ctl = _turn_on(win)
    _key(win, QEvent.KeyPress)
    _move(ctl.menu, 0, -80)
    over = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_Escape, Qt.NoModifier)
    QApplication.sendEvent(win.viewport, over)
    assert over.isAccepted()              # not the window's Esc action
    _key(win, QEvent.KeyPress, Qt.Key_Escape, "")
    assert not ctl.is_open()
    _key(win, QEvent.KeyRelease)                     # the late release
    assert _active_key(win) == "select"
    assert not _menus(win) or not any(m.isVisible() for m in _menus(win))


def test_not_while_a_measure_is_typed(win):
    ctl = _turn_on(win)
    win.viewport._value_buffer = "2"
    try:
        _key(win, QEvent.KeyPress)
        assert not ctl.is_open()
    finally:
        win.viewport._value_buffer = ""


def test_not_with_the_pointer_outside_the_view(win, monkeypatch):
    ctl = _turn_on(win)
    vp = win.viewport
    monkeypatch.setattr(rm, "_global_cursor", lambda: vp.mapToGlobal(
        QPoint(-40, -40)))
    _key(win, QEvent.KeyPress)
    assert not ctl.is_open()


def test_the_key_is_changed_in_keyboard_shortcuts(win):
    from views.shortcuts import ShortcutsPanel, collect_actions
    ctl = _turn_on(win)
    act = next(a for a in collect_actions(win)
               if a.objectName() == rm.ACTION_NAME)
    assert [s.toString() for s in act.shortcuts()] == ["V"]
    assert not act.isEnabled()          # it never fires as a shortcut
    ShortcutsPanel(win).assign(act, [QKeySequence("N")], ask=False)
    _key(win, QEvent.KeyPress)
    assert not ctl.is_open()
    _key(win, QEvent.KeyPress, Qt.Key_N, "n")
    assert ctl.is_open()
    ctl.cancel()
    # Remembered: turned off and on again, it comes back on N.
    rm.save(False, rm.DEFAULT_TOOLS)
    rm.sync(win)
    _turn_on(win)
    act = win._radial_menu.action
    assert [s.toString() for s in act.shortcuts()] == ["N"]


def test_preferences_turn_it_on_with_its_tools_and_off(win):
    from views.preferences_dialog import PreferencesDialog
    dlg = PreferencesDialog(win)
    try:
        assert not dlg._radial_on.isChecked()
        assert not dlg._radial_box.isEnabled()
        assert [c.currentData() for c in dlg._radial_tools] == list(
            rm.DEFAULT_TOOLS)
        dlg._radial_on.setChecked(True)
        north = dlg._radial_tools[0]
        north.setCurrentIndex(north.findData("tape"))
        dlg.apply()
        st = QSettings()
        assert rm.is_enabled(st)
        assert rm.saved_tools(st)[0] == "tape"
        ctl = win._radial_menu
        assert ctl is not None and ctl.tools[0] == "tape"
        _key(win, QEvent.KeyPress)
        _move(ctl.menu, 0, -90)
        ctl._held.invalidate()
        _key(win, QEvent.KeyRelease)
        assert _active_key(win) == "tape"

        dlg._radial_on.setChecked(False)
        dlg.apply()
        assert not rm.is_enabled(QSettings())
        assert win.__dict__.get("_radial_menu") is None
        _app.processEvents()
        assert win.findChild(type(win._tool_actions["line"]),
                             rm.ACTION_NAME) is None
    finally:
        dlg.close()


def test_restore_defaults_turns_it_off(win):
    from views.preferences_dialog import PreferencesDialog
    rm.save(True, ["move"] * 8)
    dlg = PreferencesDialog(win)
    try:
        assert dlg._radial_on.isChecked()
        dlg.restore_defaults()
        assert not dlg._radial_on.isChecked()
        assert [c.currentData() for c in dlg._radial_tools] == list(
            rm.DEFAULT_TOOLS)
    finally:
        dlg.close()
