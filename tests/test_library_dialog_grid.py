# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The component library grid: every model shown answers the click on it,
also after the list is refilled, and a hidden dialog stops working."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget

_app = QApplication.instance() or QApplication([])

_ENTRIES = [
    {"id": "m-%03d" % i, "categoria": ("Cocina", "Exterior", "Oficina")[i % 3],
     # Names of one, two and three lines, as in the real catalogue.
     "nombre": ("Silla", "Lámpara decorativa de pie",
                "Aparcamiento en batería de tres plazas con sombra")[i % 3]
     + " %d" % i}
    for i in range(120)
]


def _settle(ms=50):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _misses(lst):
    r = lst.viewport().rect()
    seen = bad = 0
    for i in range(lst.count()):
        it = lst.item(i)
        rect = lst.visualItemRect(it)
        if r.intersects(rect):
            seen += 1
            bad += lst.itemAt(rect.center()) is not it
    return seen, bad


@pytest.fixture
def dialog(monkeypatch, tmp_path):
    from PySide6.QtGui import QImage
    from core import library
    # Every preview already on disk, as after downloading the whole library:
    # the pictures land in the items after the grid is laid out.
    thumb = tmp_path / "thumb.png"
    image = QImage(96, 96, QImage.Format_RGB32)
    image.fill(0xff8080c0)
    assert image.save(str(thumb))
    monkeypatch.setattr(library, "index", lambda: list(_ENTRIES))
    monkeypatch.setattr(library, "cached_thumbnail", lambda ident: thumb)
    monkeypatch.setattr(library, "prefetch_thumbnails", lambda idents: None)
    from views.library_dialog import LibraryDialog
    parent = QWidget()
    dlg = LibraryDialog(parent)
    dlg.resize(760, 560)
    dlg.show()
    _settle()
    yield dlg
    dlg.hide()
    dlg.deleteLater()
    parent.deleteLater()


def test_every_visible_model_takes_the_click_after_refilling(dialog):
    lst = dialog._list
    for change in (lambda: dialog._cat.setCurrentIndex(2),
                   lambda: dialog._cat.setCurrentIndex(0),
                   lambda: dialog._search.setText("lámpara"),
                   lambda: dialog._search.setText("")):
        change()
        _settle(300)
        lst.verticalScrollBar().setValue(lst.verticalScrollBar().maximum() // 2)
        _settle()
        seen, bad = _misses(lst)
        assert seen and bad == 0


def test_a_hidden_dialog_stops_filling_thumbnails(dialog):
    assert dialog._timer.isActive()
    dialog.hide()
    assert not dialog._timer.isActive()
    dialog.show()
    assert dialog._timer.isActive()
