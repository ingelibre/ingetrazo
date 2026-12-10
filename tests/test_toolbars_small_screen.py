# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The factory toolbars on a small screen (#1177).

At 1366 × 768 a fresh profile put every bar of the factory layout on the
top row, each squeezed to its first button: Panels showed only Styles and
Layers its first button, the layer list behind the overflow arrow. Even at
1920 the Layers bar was cut. The factory layout now wraps a bar that does
not fit whole to the next row; a layout the user saved is left as it is."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "prefs.ini"
    factory = lambda *a: QSettings(str(path), QSettings.IniFormat)  # noqa: E731
    import PySide6.QtCore as qc
    import views.main_window as mw
    monkeypatch.setattr(qc, "QSettings", factory)
    monkeypatch.setattr(mw, "QSettings", factory)
    return path


@pytest.fixture
def screen(monkeypatch):
    """Fake the screen's free area: ``screen(1366, 768)``."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QScreen

    def size(width, height):
        monkeypatch.setattr(QScreen, "availableGeometry",
                            lambda self: QRect(0, 0, width, height))
    return size


def _window(width: int, height: int, factory: bool = True):
    """A window filling a screen ``width`` × ``height``."""
    from views.main_window import MainWindow
    win = MainWindow()
    if not factory:
        win._factory_toolbars = False        # the wrapping before #1177
    win.resize(width, height - 30)
    win.show()
    _settle()
    return win


def _settle(n: int = 8):
    for _ in range(n):
        _app.processEvents()


def _close(win):
    win._saved_version = win.viewport.scene.version   # no "save?" modal
    win.close()


def _top_bars(win):
    return [tb for tb in win._own_toolbars()
            if not tb.isHidden() and not tb.isFloating()
            and win.toolBarArea(tb) == Qt.TopToolBarArea]


def _cut(win):
    """The top bars that hide some of their buttons."""
    return sorted(tb.objectName() for tb in _top_bars(win)
                  if tb.width() + 2 < tb.sizeHint().width())


def _rows(win):
    return len({tb.geometry().y() for tb in _top_bars(win)})


@pytest.mark.parametrize("width,height", [(1366, 768), (1536, 864),
                                          (1920, 1080)])
def test_a_fresh_profile_shows_every_button_of_the_factory_bars(
        settings_file, screen, width, height):
    screen(width, height)
    win = _window(width, height)
    try:
        assert _cut(win) == []
        assert win.layers_toolbar.combo.isVisible()
        assert _rows(win) == 2          # the bars pushed out share one row
    finally:
        _close(win)


def test_before_the_fix_the_bars_were_squeezed_at_1366(settings_file, screen):
    """The same window with the old wrapping: what #1177 saw."""
    screen(1366, 768)
    win = _window(1366, 768, factory=False)
    try:
        assert "layers" in _cut(win) and "panels_toolbar" in _cut(win)
        assert not win.layers_toolbar.combo.isVisible()
    finally:
        _close(win)


def test_a_saved_layout_is_left_as_the_user_has_it(settings_file, screen):
    """A layout saved squeezed comes back squeezed: only the factory
    layout is wrapped, the user's own never moves."""
    screen(1366, 768)
    old = _window(1366, 768, factory=False)
    try:
        squeezed = _cut(old)
        QSettings().setValue("ui/window_state", old.saveState())
    finally:
        _close(old)
    assert squeezed
    win = _window(1366, 768)
    try:
        assert not win._factory_toolbars
        assert _cut(win) == squeezed
    finally:
        _close(win)


def test_restore_default_toolbars_lays_them_out_whole(settings_file, screen):
    screen(1366, 768)
    old = _window(1366, 768, factory=False)
    try:
        QSettings().setValue("ui/window_state", old.saveState())
    finally:
        _close(old)
    win = _window(1366, 768)
    try:
        assert _cut(win)
        win.restore_default_toolbars()
        _settle(12)
        assert _cut(win) == []
        assert win.layers_toolbar.combo.isVisible()
    finally:
        _close(win)


def test_esc_closes_the_layer_list(settings_file, screen):
    """#1177 also said Esc did not close the layer list. It does once the
    list is in sight (it was behind the overflow arrow); kept covered."""
    from PySide6.QtTest import QTest
    screen(1366, 768)
    win = _window(1366, 768)
    combo = win.layers_toolbar.combo
    try:
        combo.showPopup()
        _settle(3)
        assert combo.view().isVisible()
        QTest.keyClick(QApplication.focusWidget() or combo.view(),
                       Qt.Key_Escape)
        _settle(3)
        assert not combo.view().isVisible()
    finally:
        combo.hidePopup()
        _close(win)
