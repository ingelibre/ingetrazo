# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Switching from an A3 sheet to an A4 one repaints the whole canvas (#1741).

The view repaints only what the scene marks dirty; the items of the bigger
sheet die with ``canvas.clear()`` while the scene rect shrinks to the new
paper, so their old area was never invalidated and the right half of the A3
sheet stayed painted beside the A4 one until a scroll or a resize. After a
rebuild the paint events must cover the whole viewport."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


class _PaintSpy(QObject):
    """Union of the regions painted on the watched widget."""

    def __init__(self):
        super().__init__()
        self.region = QRegion()

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Paint:
            self.region = self.region.united(ev.region())
        return False


def _no_render(self, frame):
    return None


def _spin(n: int = 5) -> None:
    for _ in range(n):
        _app.processEvents()


def test_switching_a3_to_a4_repaints_the_whole_viewport(monkeypatch):
    from core.composition import Composicion
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", _no_render)
    monkeypatch.setattr(ComposerWindow, "compute_hlr", _no_render)
    monkeypatch.setattr(ComposerWindow, "_auto_render_stale",
                        lambda self: None)
    win = MainWindow()
    scene = win.viewport.scene
    scene.compositions.append(Composicion(name="A3", paper="A3"))
    scene.compositions.append(Composicion(name="A4", paper="A4"))
    win._update_title()
    win._sheet_tabs.click(1)
    comp = win._composer
    try:
        comp.resize(1400, 900)
        _spin()
        comp.zoom_fit_page()
        _spin()
        assert comp.comp.paper == "A3"
        vp = comp._view.viewport()
        spy = _PaintSpy()
        vp.installEventFilter(spy)
        _spin()
        spy.region = QRegion()                 # only what the switch paints
        comp._sheet_tabs.click(2)              # the A4 tab, from the composer
        _spin()
        assert comp.comp.paper == "A4"
        full = QRegion(vp.rect())
        missing = full.subtracted(spy.region)
        assert missing.isEmpty(), (
            f"areas of the old sheet left unpainted: {missing.boundingRect()}")
        vp.removeEventFilter(spy)
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()
