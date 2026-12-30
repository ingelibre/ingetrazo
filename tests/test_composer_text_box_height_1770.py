# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A text block on a sheet is as tall as its wrapped words, and its corner
drags it taller (#1770).

The block's height counted only the typed line breaks: a paragraph typed on
one line wrapped to five, but the box — and the cached picture of the item,
cut to it — stayed one line tall, so only the first two lines showed and
dragging the corner down did nothing."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from core.composition import PT_TO_MM, Composicion, TextoItem
from tests.test_composer_canvas import _FakeViewport
from views.composer import ComposerWindow, TextItem, _laid_out_height_mm

_PARA = ("Los muros de la plaza se levantan sobre cimientos corridos de "
         "concreto ciclópeo, con sobrecimiento armado y juntas cada tres "
         "metros, según el detalle de la lámina de estructuras.")


def _composer(model):
    host = QWidget()
    host.viewport = _FakeViewport()
    c = ComposerWindow(host)
    c.comp.frames.clear()
    c.comp.texts.append(model)
    c.resize(1300, 850)
    c.show()
    c._rebuild_canvas()
    QApplication.processEvents()
    item = next(i for i in c.canvas.items()
                if isinstance(i, TextItem) and i.model is model)
    return host, c, item


def test_a_wrapped_paragraph_gets_all_its_lines():
    model = TextoItem(x_mm=40, y_mm=40, w_mm=60, text=_PARA, size_pt=14)
    host, c, item = _composer(model)
    try:
        size_mm = model.size_pt * PT_TO_MM
        need = _laid_out_height_mm(_PARA, 60.0, size_mm)
        assert need > 3 * size_mm * 1.4         # it wraps to several lines
        _w, h = item.size_mm()
        assert h >= need
        assert item.boundingRect().height() >= need
    finally:
        c.close()


def test_the_corner_drags_the_box_taller_and_undo_brings_it_back():
    model = TextoItem(x_mm=40, y_mm=40, w_mm=80, text="Nota", size_pt=12)
    host, c, item = _composer(model)
    try:
        item.setSelected(True)
        view = c.canvas.views()[0]
        view.resetTransform()
        view.scale(10.0, 10.0)
        view.centerOn(80.0, 70.0)
        QApplication.processEvents()
        w0, h0 = item.size_mm()

        def mouse(kind, x, y, button, buttons):
            at = QPointF(view.mapFromScene(QPointF(x, y)))
            glob = QPointF(view.viewport().mapToGlobal(at.toPoint()))
            QApplication.sendEvent(view.viewport(), QMouseEvent(
                kind, at, glob, button, buttons, Qt.NoModifier))

        mouse(QEvent.MouseButtonPress, 40 + w0, 40 + h0,
              Qt.LeftButton, Qt.LeftButton)
        assert item._resizing
        mouse(QEvent.MouseMove, 40 + w0, 40 + 47.3, Qt.NoButton,
              Qt.LeftButton)
        mouse(QEvent.MouseButtonRelease, 40 + w0, 40 + 47.3,
              Qt.LeftButton, Qt.NoButton)
        assert abs(model.h_mm - 47.3) < 0.5
        assert abs(item.size_mm()[1] - 47.3) < 0.5
        # It travels with the sheet; a block from before has no height.
        back = Composicion.from_dict(c.comp.to_dict()).texts[0]
        assert back.h_mm == model.h_mm
        old = Composicion.from_dict({"texts": [{"text": "x"}]}).texts[0]
        assert old.h_mm == 0.0
        c.history.undo()
        assert model.h_mm == 0.0
    finally:
        c.close()
