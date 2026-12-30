# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A touch screen that comes after the start (plugged in, woken up, or a
remote desktop that passes fingers on) gives the views touch with its
first tap. At the start Qt lists no touch screen, so the views asked for
no touch events and every finger reached them as a mouse made up from it
— two fingers could never pan nor three orbit until IngeTrazo restarted.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])
_SCREEN = QTest.createTouchDevice(QInputDevice.DeviceType.TouchScreen)


@pytest.fixture
def no_screen_at_start(monkeypatch):
    """Qt lists only the mouse when the views are shown."""
    from views.viewport import touch
    monkeypatch.delenv("INGETRAZO_TOUCH", raising=False)
    monkeypatch.setattr(touch.QInputDevice, "devices", staticmethod(
        lambda: [QPointingDevice.primaryPointingDevice()]))
    monkeypatch.setattr(touch, "_TOUCH_SEEN", [False])
    return touch


def _view():
    from views.viewport import Viewport
    view = Viewport(None)
    view.resize(200, 150)
    view.set_active_tool(None)
    view.show()
    QTest.qWaitForWindowExposed(view)
    return view


def _press(view, device, source=None):
    pos = QPointF(50, 50)
    ev = QMouseEvent(QEvent.MouseButtonPress, pos, pos,
                     QPointF(view.mapToGlobal(pos.toPoint())),
                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier, device)
    QApplication.sendEvent(view, ev)
    rel = QMouseEvent(QEvent.MouseButtonRelease, pos, pos,
                      QPointF(view.mapToGlobal(pos.toPoint())),
                      Qt.LeftButton, Qt.NoButton, Qt.NoModifier, device)
    QApplication.sendEvent(view, rel)


def test_a_first_finger_gives_every_view_touch(no_screen_at_start):
    a, b = _view(), _view()
    try:
        assert not a.testAttribute(Qt.WA_AcceptTouchEvents)
        assert not b.testAttribute(Qt.WA_AcceptTouchEvents)
        _press(a, QPointingDevice.primaryPointingDevice())   # a real mouse
        assert not a.testAttribute(Qt.WA_AcceptTouchEvents)
        _press(a, _SCREEN)                  # a finger Qt made a mouse of
        assert a.testAttribute(Qt.WA_AcceptTouchEvents)
        assert b.testAttribute(Qt.WA_AcceptTouchEvents)
        c = _view()                         # a view opened afterwards
        try:
            assert c.testAttribute(Qt.WA_AcceptTouchEvents)
        finally:
            c.close()
    finally:
        a.close()
        b.close()


def test_touch_turned_off_stays_off(no_screen_at_start, monkeypatch):
    monkeypatch.setenv("INGETRAZO_TOUCH", "0")
    a = _view()
    try:
        _press(a, _SCREEN)
        assert not a.testAttribute(Qt.WA_AcceptTouchEvents)
    finally:
        a.close()
