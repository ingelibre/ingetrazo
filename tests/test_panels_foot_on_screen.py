# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The panels' bottom buttons stay on the screen after the layout changes.

Panels stacked one over another add their minimum heights up, and Qt grew
the window to hold them, past the screen. The scroll bars given to the tall
panels afterwards lowered the minimum, but the window stayed as tall: every
panel's foot was below the screen. The floating panels' window, sized from
that one, ended below the screen too.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QApplication, QDockWidget, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    """A throwaway INI for every QSettings() the windows open (as in
    tests/test_sidebar_trays.py)."""
    path = tmp_path / "prefs.ini"
    factory = lambda *a: QSettings(str(path), QSettings.IniFormat)  # noqa: E731
    import PySide6.QtCore as qc
    import views.main_window as mw
    monkeypatch.setattr(qc, "QSettings", factory)
    monkeypatch.setattr(mw, "QSettings", factory)
    return path


def _settle(n: int = 12) -> None:
    for _ in range(n):
        _app.processEvents()


@pytest.fixture
def window(settings_file):
    from views.main_window import MainWindow
    win = MainWindow()
    win.resize(1200, 600)
    win.show()
    _settle()
    yield win
    win._saved_version = win.viewport.scene.version
    win.close()
    _settle()


def _panel_with_foot(win, name: str, height: int) -> QDockWidget:
    """A panel that asks for ``height`` px, its button at the bottom."""
    body = QWidget()
    box = QVBoxLayout(body)
    box.addStretch(1)
    box.addWidget(QPushButton("Apply"))
    body.setMinimumHeight(height)
    dock = QDockWidget(name, win)
    dock.setObjectName(name)
    dock.setWidget(body)
    return dock


def _screen_height(win) -> int:
    return win.screen().availableGeometry().height()


def test_stacked_panels_do_not_leave_the_window_taller_than_the_screen(window):
    win = window
    tall = _screen_height(win) // 2
    docks = [_panel_with_foot(win, f"stacked_{i}", tall) for i in range(3)]
    for dock in docks:
        win.addDockWidget(Qt.RightDockWidgetArea, dock)      # one under another
        dock.show()
    _settle()

    assert win.height() <= _screen_height(win)
    # What a panel no longer has room for scrolls: its foot is still there.
    assert any(isinstance(d.widget(), QScrollArea) for d in docks)


def test_a_window_sized_by_hand_is_left_alone(window):
    win = window
    height = _screen_height(win) + 100
    win.resize(1200, height)
    _settle()
    assert win.height() == height


def test_the_floating_panels_end_on_the_screen(window):
    win = window
    win.resize(1200, _screen_height(win) + 300)      # the window they copy
    _settle()
    win.set_panels_floating(True, win.tray)
    _settle()
    float_win = win._float_window()
    assert (float_win.frameGeometry().bottom()
            <= float_win.screen().availableGeometry().bottom())
