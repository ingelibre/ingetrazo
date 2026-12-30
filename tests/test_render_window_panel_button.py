# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Windows round 0.6.5: the «Panel» button of the Render window (the
included Render Studio) left the window as a bare scrap of title bar.

With no room beside the panel the window minimised itself, and on Windows
a window that belongs to another one minimises to a tiny title bar on the
desktop — and opening the preview again did not bring it back. Now it
stays a normal window, as narrow as it goes, at the edge of the screen on
the roomier side, covering as little of the panel as it can."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import importlib  # noqa: E402

import pytest  # noqa: E402

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from core import extensions  # noqa: E402
from core.paths import app_root  # noqa: E402

_app = QApplication.instance() or QApplication([])

# The suite leaves the included packages out (conftest); here they are
# the subject.
pytestmark = pytest.mark.usefixtures("vendored_extensions")


def _preview_module():
    extensions.discover_plugins([app_root() / "plugins"])
    return importlib.import_module("ingetrazo_plugin_render_studio.preview")


def _settle(n=4):
    for _ in range(n):
        QApplication.processEvents()


def _panel_at(rect: QRect) -> QWidget:
    panel = QWidget(None)
    panel.setGeometry(rect)
    panel.show()
    _settle()
    return panel


def test_no_room_beside_the_panel_keeps_a_real_window():
    preview = _preview_module()
    win = preview.ImageWindow(None, panel=None)
    screen = win.screen().availableGeometry()
    # The panel takes the right side; the room on its left is narrower
    # than the window can go.
    room = preview.MIN_WINDOW_WIDTH - 100
    panel = _panel_at(QRect(screen.left() + room, screen.top(),
                            screen.width() - room, screen.height() // 2))
    try:
        win.setGeometry(screen.adjusted(0, 0, 0, -50))
        win.show()
        _settle()
        assert win.frameGeometry().intersects(
            QRect(panel.mapToGlobal(QPoint(0, 0)), panel.size()))
        win._uncover(panel)
        _settle()
        assert not win.isMinimized()
        assert win.isVisible()
        assert win.width() >= preview.MIN_WINDOW_WIDTH
        assert win.height() >= 300
        # At the screen's edge on the roomier side (the left).
        assert win.frameGeometry().left() == screen.left()
    finally:
        win.close()
        panel.close()
        win.deleteLater()
        panel.deleteLater()
        _settle()


def test_with_room_it_moves_beside_the_panel():
    preview = _preview_module()
    win = preview.ImageWindow(None, panel=None)
    screen = win.screen().availableGeometry()
    room = preview.MIN_WINDOW_WIDTH + 200
    panel = _panel_at(QRect(screen.left() + room, screen.top(),
                            screen.width() - room, screen.height() // 2))
    try:
        win.setGeometry(QRect(screen.left() + 100, screen.top() + 20,
                              preview.MIN_WINDOW_WIDTH + 150, 500))
        win.show()
        _settle()
        win._uncover(panel)
        _settle()
        assert not win.isMinimized()
        shown = QRect(panel.mapToGlobal(QPoint(0, 0)), panel.size())
        assert not win.frameGeometry().intersects(shown)
        assert win.width() >= preview.MIN_WINDOW_WIDTH
    finally:
        win.close()
        panel.close()
        win.deleteLater()
        panel.deleteLater()
        _settle()


def test_opening_the_preview_again_brings_a_minimised_window_back():
    """A window minimised by hand (or by an older version) comes back
    as a window when the panel opens the preview: show() alone left it
    minimised."""
    preview = _preview_module()
    win = preview.ImageWindow(None, panel=None)
    try:
        win.show()
        _settle()
        win.showMinimized()
        _settle()
        assert win.isMinimized()
        panel_mod = importlib.import_module(
            "ingetrazo_plugin_render_studio.panel")
        panel_mod.bring_back(win)
        _settle()
        assert not win.isMinimized()
        assert win.isVisible()
    finally:
        win.close()
        win.deleteLater()
        _settle()
