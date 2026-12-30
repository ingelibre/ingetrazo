# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Restore the picture's proportions»: an image stretched out of shape gets
its picture's own proportions back, fitted inside the box it has now, from
its right-click menu or the Item properties panel. Driven through the
canvas view, as the app does."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from core.composition import FormaItem, ImagenItem
from tests.test_composer_canvas import _FakeViewport
from views.composer import ComposerWindow, _SheetItem

RESTORE = "Restore the picture's proportions"


@pytest.fixture
def picture(tmp_path):
    """A 300 x 200 px picture: its proportion is 3:2."""
    path = tmp_path / "photo.png"
    img = QImage(300, 200, QImage.Format_RGB32)
    img.fill(QColor("#4080c0"))
    assert img.save(str(path))
    return str(path)


def _image(path, x=40.0, y=40.0, w=90.0, h=40.0, **kw):
    return ImagenItem(x_mm=x, y_mm=y, w_mm=w, h_mm=h, path=path, **kw)


class _Sheet:
    def __init__(self, *models):
        self.host = QWidget()
        self.host.viewport = _FakeViewport()
        self.composer = c = ComposerWindow(self.host)
        c.comp.frames.clear()
        for m in models:
            (c.comp.images if isinstance(m, ImagenItem)
             else c.comp.shapes).append(m)
        c.resize(1300, 850)
        c.show()
        c._rebuild_canvas()
        QApplication.processEvents()
        self.view = c.canvas.views()[0]
        self.view.resetTransform()
        self.view.scale(5.0, 5.0)
        self.view.centerOn(100.0, 80.0)
        QApplication.processEvents()

    def item(self, model):
        return next(i for i in self.composer.canvas.items()
                    if isinstance(i, _SheetItem) and i.model is model)

    def select(self, *models):
        self.composer.canvas.clearSelection()
        for m in models:
            self.item(m).setSelected(True)
        QApplication.processEvents()

    def selected_models(self):
        return {id(i.model) for i in self.composer.canvas.selectedItems()
                if isinstance(i, _SheetItem)}

    def right_click(self, model, monkeypatch, choose=None):
        """Right-click the middle of ``model``; the menu answers ``choose``
        (or nothing). Returns {text: enabled} of the menu's entries."""
        seen = {}

        class _Menu(QMenu):
            # The item builds its menu from ``PySide6.QtWidgets.QMenu`` when
            # it opens; this one answers at once instead of waiting.
            def exec(self, *_a):
                pick = None
                for act in self.actions():
                    if act.text():
                        seen[act.text()] = act.isEnabled()
                    if act.text() == choose and act.isEnabled():
                        pick = act
                return pick

        monkeypatch.setattr("PySide6.QtWidgets.QMenu", _Menu)
        at = self.view.mapFromScene(QPointF(model.x_mm + model.w_mm / 2,
                                            model.y_mm + model.h_mm / 2))
        QApplication.sendEvent(self.view.viewport(), QContextMenuEvent(
            QContextMenuEvent.Mouse, at, self.view.viewport().mapToGlobal(at)))
        QApplication.processEvents()
        return seen

    def shift_drag_corner(self, model, x, y):
        """Stretch ``model`` by its corner with Shift held."""
        def send(kind, px, py, button, buttons):
            at = QPointF(self.view.mapFromScene(QPointF(px, py)))
            glob = QPointF(self.view.viewport().mapToGlobal(at.toPoint()))
            QApplication.sendEvent(self.view.viewport(), QMouseEvent(
                kind, at, glob, button, buttons, Qt.ShiftModifier))
        cx, cy = model.x_mm + model.w_mm, model.y_mm + model.h_mm
        send(QEvent.MouseButtonPress, cx, cy, Qt.LeftButton, Qt.LeftButton)
        send(QEvent.MouseMove, x, y, Qt.NoButton, Qt.LeftButton)
        send(QEvent.MouseButtonRelease, x, y, Qt.LeftButton, Qt.NoButton)
        QApplication.processEvents()


def _box(m):
    return (m.x_mm, m.y_mm, m.w_mm, m.h_mm)


# ---- what the restore gives ---------------------------------------------------

@pytest.mark.parametrize("w, h, size", [
    (90.0, 40.0, (60.0, 40.0)),          # stretched wide: the width shrinks
    (60.0, 80.0, (60.0, 40.0)),          # stretched tall: the height shrinks
    (15.0, 40.0, (15.0, 10.0)),          # small boxes too
])
def test_the_box_fits_the_picture_inside_itself(picture, w, h, size):
    m = _image(picture, w=w, h=h)
    s = _Sheet(m)
    s.composer.restore_picture_proportions([m])
    assert _box(m) == pytest.approx((40.0, 40.0) + size)   # corner stays


@pytest.mark.parametrize("fit", ["stretch", "cover", "contain"])
def test_every_fit_gets_the_box_of_its_picture(picture, fit):
    m = _image(picture, fit=fit)
    s = _Sheet(m)
    s.composer.restore_picture_proportions([m])
    assert (m.w_mm, m.h_mm) == pytest.approx((60.0, 40.0))
    assert m.fit == fit                    # the fit itself is left alone


def test_one_undo_step_puts_the_stretch_back(picture):
    m = _image(picture)
    s = _Sheet(m)
    s.composer.restore_picture_proportions([m])
    s.composer.history.undo()
    assert _box(m) == pytest.approx((40.0, 40.0, 90.0, 40.0))
    s.composer.history.redo()
    assert _box(m) == pytest.approx((40.0, 40.0, 60.0, 40.0))


# ---- the right-click menu -----------------------------------------------------

def test_the_right_click_menu_restores_it(picture, monkeypatch):
    m = _image(picture)
    s = _Sheet(m)
    seen = s.right_click(m, monkeypatch, choose=RESTORE)
    assert seen[RESTORE] is True
    assert (m.w_mm, m.h_mm) == pytest.approx((60.0, 40.0))


@pytest.mark.parametrize("case", ["in proportion", "missing file", "locked"])
def test_greyed_out_with_nothing_to_restore(picture, tmp_path, monkeypatch,
                                            case):
    m = {"in proportion": lambda: _image(picture, w=60.0, h=40.0),
         "missing file": lambda: _image(str(tmp_path / "gone.png")),
         "locked": lambda: _image(picture, locked=True)}[case]()
    s = _Sheet(m)
    if case == "locked":                      # picked from the list, as in the app
        s.item(m).setFlag(s.item(m).GraphicsItemFlag.ItemIsSelectable, True)
    seen = s.right_click(m, monkeypatch, choose=RESTORE)
    assert seen.get(RESTORE) is False
    assert (m.w_mm, m.h_mm) == pytest.approx(
        (60.0, 40.0) if case == "in proportion" else (90.0, 40.0))


def test_other_items_do_not_offer_it(picture, monkeypatch):
    r = FormaItem(kind="rect", x_mm=40.0, y_mm=40.0, w_mm=90.0, h_mm=40.0)
    s = _Sheet(r)
    seen = s.right_click(r, monkeypatch)
    assert seen                                  # the menu did open
    assert RESTORE not in seen


def test_several_selected_images_are_restored_together(picture, monkeypatch):
    a = _image(picture, x=20.0, y=20.0, w=90.0, h=40.0)
    b = _image(picture, x=20.0, y=90.0, w=30.0, h=60.0)
    r = FormaItem(kind="rect", x_mm=140.0, y_mm=20.0, w_mm=50.0, h_mm=20.0)
    s = _Sheet(a, b, r)
    s.select(a, b, r)
    s.right_click(a, monkeypatch, choose=RESTORE)
    assert (a.w_mm, a.h_mm) == pytest.approx((60.0, 40.0))
    assert (b.w_mm, b.h_mm) == pytest.approx((30.0, 20.0))
    assert (r.w_mm, r.h_mm) == pytest.approx((50.0, 20.0))   # not an image
    assert s.selected_models() == {id(a), id(b), id(r)}      # still selected
    s.composer.history.undo()                                # one step
    assert (a.w_mm, a.h_mm, b.w_mm, b.h_mm) == pytest.approx(
        (90.0, 40.0, 30.0, 60.0))


def test_an_unselected_image_is_restored_on_its_own(picture, monkeypatch):
    a = _image(picture, x=20.0, y=20.0)
    b = _image(picture, x=20.0, y=90.0)
    s = _Sheet(a, b)
    s.select(b)
    s.right_click(a, monkeypatch, choose=RESTORE)
    assert (a.w_mm, a.h_mm) == pytest.approx((60.0, 40.0))
    assert (b.w_mm, b.h_mm) == pytest.approx((90.0, 40.0))


# ---- the Item properties button -----------------------------------------------

def test_the_panel_button_restores_the_selected_images(picture):
    a = _image(picture, x=20.0, y=20.0)
    b = _image(picture, x=20.0, y=90.0, w=60.0, h=80.0)
    s = _Sheet(a, b)
    s.select(a, b)
    btn = s.composer.img_restore
    assert btn.isEnabled()
    btn.click()
    QApplication.processEvents()
    assert (a.w_mm, a.h_mm, b.w_mm, b.h_mm) == pytest.approx(
        (60.0, 40.0, 60.0, 40.0))
    assert not btn.isEnabled()                 # nothing left to restore


def test_the_panel_button_follows_a_stretch(picture):
    m = _image(picture, w=60.0, h=40.0)
    s = _Sheet(m)
    s.select(m)
    btn = s.composer.img_restore
    assert not btn.isEnabled()                 # already in proportion
    s.shift_drag_corner(m, 140.0, 85.0)        # Shift stretches it
    assert m.w_mm / m.h_mm != pytest.approx(1.5)
    assert btn.isEnabled()
