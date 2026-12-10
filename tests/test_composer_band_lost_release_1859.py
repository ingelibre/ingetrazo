# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#1859: after a box selection on the sheet, a green rubber band stayed
painted over the canvas and the sheet stopped answering the mouse. When
the button's release never reaches the view (a dialog, a window switch or
a screenshot takes the pointer mid-drag), the band must not live on: the
next move with no button down drops it, as the pan already did. And the
end of a band repaints the whole view, so no trace of it is left."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.composition import TextoItem

_app = QApplication.instance() or QApplication([])


def _composer(monkeypatch):
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    win = MainWindow()
    comp = ComposerWindow(win)
    f = comp.comp.frames[0]
    f.x_mm, f.y_mm, f.w_mm, f.h_mm = 20.0, 20.0, 100.0, 80.0
    comp.comp.texts.append(TextoItem(x_mm=150.0, y_mm=30.0, w_mm=30.0, text="A"))
    comp._rebuild_canvas()
    comp.resize(900, 700)
    comp.show()
    _app.processEvents()
    comp.set_tool_mode("select") if hasattr(comp, "set_tool_mode") else None
    return comp, win


def _close(comp, win):
    comp.close()
    win._saved_version = win.viewport.scene.version
    win.close()


def _move_without_button(view, vp_pos):
    ev = QMouseEvent(QEvent.MouseMove, QPointF(vp_pos),
                     QPointF(view.viewport().mapToGlobal(vp_pos)),
                     Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    view.mouseMoveEvent(ev)


def test_a_band_whose_release_never_came_is_dropped(monkeypatch):
    comp, win = _composer(monkeypatch)
    try:
        view = comp._view
        view.fitInView(QRectF(0, 0, 210, 297), Qt.KeepAspectRatio)
        vp = view.viewport()
        a = view.mapFromScene(QPointF(140.0, 10.0))
        b = view.mapFromScene(QPointF(200.0, 100.0))
        QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, a)
        QTest.mouseMove(vp, a + QPoint(6, 6))
        QTest.mouseMove(vp, b)
        assert view._band_item is not None          # the band is drawn
        band = view._band_item
        # The release went somewhere else; the mouse comes back with no
        # button down.
        _move_without_button(view, b + QPoint(30, 30))
        assert view._band_item is None
        assert view._band_start is None
        assert band.scene() is None                 # gone from the sheet
        # and the canvas answers the mouse again: a move is not eaten by a
        # band that no longer exists
        _move_without_button(view, b + QPoint(60, 60))
        assert view._band_item is None
    finally:
        QTest.mouseRelease(comp._view.viewport(), Qt.LeftButton)
        _close(comp, win)


def test_the_end_of_a_band_repaints_the_whole_view(monkeypatch):
    comp, win = _composer(monkeypatch)
    try:
        view = comp._view
        view.fitInView(QRectF(0, 0, 210, 297), Qt.KeepAspectRatio)
        view._band_start = QPointF(10.0, 10.0)
        view._update_band(QPointF(80.0, 80.0))
        calls = []
        vp = view.viewport()
        real = vp.update
        monkeypatch.setattr(vp, "update",
                            lambda *a: (calls.append(a), real(*a)))
        view._drop_band()
        assert () in calls
    finally:
        _close(comp, win)
