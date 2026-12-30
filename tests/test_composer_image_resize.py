# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Dragging an image's corner on a sheet keeps its proportion; Shift
stretches it (#448). Driven through the canvas view, so the mouse and the
keyboard take the route they take in the app."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from core.composition import FormaItem, ImagenItem
from tests.test_composer_canvas import _FakeViewport
from views.composer import ComposerWindow, _SheetItem


class _Sheet:
    """A composer with one item at (40, 40), selected, and its mouse."""

    def __init__(self, model, guides_v=(), guides_h=()):
        self.host = QWidget()
        self.host.viewport = _FakeViewport()
        self.composer = c = ComposerWindow(self.host)
        c.comp.frames.clear()
        (c.comp.images if isinstance(model, ImagenItem)
         else c.comp.shapes).append(model)
        c.comp.guides_v[:] = guides_v
        c.comp.guides_h[:] = guides_h
        c.resize(1300, 850)
        c.show()
        c._rebuild_canvas()
        QApplication.processEvents()
        self.model = model
        self.item = next(i for i in c.canvas.items()
                         if isinstance(i, _SheetItem) and i.model is model)
        self.item.setSelected(True)
        self.view = c.canvas.views()[0]
        # Ten pixels to the millimetre: rounding to a pixel stays small.
        self.view.resetTransform()
        self.view.scale(10.0, 10.0)
        self.view.centerOn(80.0, 70.0)
        QApplication.processEvents()

    def _mouse(self, kind, x, y, button, buttons, mods):
        at = QPointF(self.view.mapFromScene(QPointF(x, y)))
        glob = QPointF(self.view.viewport().mapToGlobal(at.toPoint()))
        QApplication.sendEvent(
            self.view.viewport(),
            QMouseEvent(kind, at, glob, button, buttons, mods))

    def press(self, mods=Qt.NoModifier):
        m = self.model
        self._mouse(QEvent.MouseButtonPress, m.x_mm + m.w_mm, m.y_mm + m.h_mm,
                    Qt.LeftButton, Qt.LeftButton, mods)
        assert self.item._resizing

    def move(self, x, y, mods=Qt.NoModifier):
        self._mouse(QEvent.MouseMove, x, y, Qt.NoButton, Qt.LeftButton, mods)

    def release(self, x, y, mods=Qt.NoModifier):
        self._mouse(QEvent.MouseButtonRelease, x, y,
                    Qt.LeftButton, Qt.NoButton, mods)

    def shift(self, down):
        QApplication.sendEvent(self.view, QKeyEvent(
            QEvent.KeyPress if down else QEvent.KeyRelease, Qt.Key_Shift,
            Qt.ShiftModifier if down else Qt.NoModifier))

    def drag(self, x, y, mods=Qt.NoModifier):
        self.press(mods)
        self.move(x, y, mods)
        self.release(x, y, mods)

    @property
    def size(self):
        return self.model.w_mm, self.model.h_mm

    @property
    def ratio(self):
        return self.model.w_mm / self.model.h_mm


def _image(w=60.0, h=40.0, **kw):
    return ImagenItem(x_mm=40.0, y_mm=40.0, w_mm=w, h_mm=h, **kw)


def test_a_corner_drag_keeps_the_proportion():
    s = _Sheet(_image())
    s.drag(163.0, 87.0)                  # mostly sideways: it used to flatten
    assert s.model.w_mm > 80.0
    assert s.ratio == pytest.approx(1.5)


def test_it_shrinks_in_proportion():
    s = _Sheet(_image())
    s.drag(72.0, 63.0)
    assert s.model.w_mm < 40.0
    assert s.ratio == pytest.approx(1.5)


@pytest.mark.parametrize("fit", ["stretch", "cover", "contain"])
def test_the_proportion_kept_is_that_of_the_box(fit):
    s = _Sheet(_image(50.0, 50.0, fit=fit))
    s.drag(123.0, 101.0)
    assert s.model.w_mm > 60.0
    assert s.ratio == pytest.approx(1.0)


def test_shift_stretches_each_axis_as_before():
    s = _Sheet(_image())
    s.drag(163.0, 87.0, Qt.ShiftModifier)
    assert s.size == pytest.approx((123.0, 47.0), abs=0.15)


def test_a_stretched_image_keeps_its_stretch_on_the_next_drag():
    s = _Sheet(_image())
    s.drag(163.0, 87.0, Qt.ShiftModifier)
    ratio = s.ratio
    s.drag(135.0, 83.0)
    assert s.model.w_mm < 110.0
    assert s.ratio == pytest.approx(ratio)


def test_shift_pressed_and_let_go_without_moving():
    s = _Sheet(_image())
    s.press()
    s.move(163.0, 87.0)
    kept = s.size
    s.shift(True)
    assert s.size == pytest.approx((123.0, 47.0), abs=0.15)
    s.shift(False)
    assert s.size == pytest.approx(kept)
    assert s.ratio == pytest.approx(1.5)
    s.release(163.0, 87.0)


def test_shift_with_nothing_dragged_changes_nothing():
    s = _Sheet(_image())
    s.press()
    s.shift(True)
    s.shift(False)
    s.release(100.0, 80.0)
    assert s.size == (60.0, 40.0)


def test_the_right_edge_snaps_and_the_height_follows():
    s = _Sheet(_image(), guides_v=[131.0])
    s.drag(130.0, 100.0)                 # 90 x 60, one mm short of the guide
    assert s.model.x_mm + s.model.w_mm == pytest.approx(131.0)
    assert s.ratio == pytest.approx(1.5)


def test_the_bottom_edge_snaps_and_the_width_follows():
    s = _Sheet(_image(), guides_h=[101.0])
    s.drag(130.0, 100.0)
    assert s.model.y_mm + s.model.h_mm == pytest.approx(101.0)
    assert s.ratio == pytest.approx(1.5)


def test_with_both_edges_in_reach_the_nearer_one_snaps():
    s = _Sheet(_image(), guides_v=[131.6], guides_h=[100.5])
    s.drag(130.0, 100.0)
    assert s.model.y_mm + s.model.h_mm == pytest.approx(100.5)
    assert s.ratio == pytest.approx(1.5)


@pytest.mark.parametrize("w, h, least", [
    (60.0, 40.0, (10.0, 10.0 / 1.5)),    # the width reaches its minimum first
    (100.0, 20.0, (30.0, 6.0)),          # the height does
    (20.0, 80.0, (10.0, 40.0)),
])
def test_the_minimum_size_does_not_distort(w, h, least):
    s = _Sheet(_image(w, h))
    s.drag(36.0, 36.0)
    assert s.size == pytest.approx(least)


def test_a_snap_never_goes_under_the_minimum():
    # The least width puts the right edge at 50; the guide pulls inwards.
    s = _Sheet(_image(), guides_v=[49.0])
    s.drag(41.0, 41.0)
    assert s.size == pytest.approx((10.0, 10.0 / 1.5))


def test_a_box_already_under_the_minimum_does_not_jump():
    s = _Sheet(_image(8.0, 4.0))
    s.drag(44.0, 42.0)
    assert s.size == pytest.approx((8.0, 4.0))


def test_one_drag_is_one_undo_step_even_with_shift_midway():
    s = _Sheet(_image())
    s.press()
    s.move(120.0, 90.0)
    s.shift(True)
    s.move(163.0, 87.0, Qt.ShiftModifier)
    s.shift(False)
    s.move(150.0, 99.0)
    s.release(150.0, 99.0)
    after = s.size
    assert after != (60.0, 40.0)
    s.composer.history.undo()
    img = s.composer.comp.images[0]
    assert (img.w_mm, img.h_mm) == (60.0, 40.0)
    s.composer.history.redo()
    img = s.composer.comp.images[0]
    assert (img.w_mm, img.h_mm) == pytest.approx(after)


def test_escape_puts_the_size_back():
    s = _Sheet(_image())
    s.press()
    s.move(163.0, 87.0)
    assert s.size != (60.0, 40.0)
    QApplication.sendEvent(s.view, QKeyEvent(
        QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert s.size == (60.0, 40.0)
    s.shift(True)                        # the drag is over: nothing to free
    assert s.size == (60.0, 40.0)
    s.shift(False)
    s.release(163.0, 87.0)
    assert s.size == (60.0, 40.0)


def test_a_resize_says_what_shift_does_until_it_ends():
    s = _Sheet(_image())
    bar = s.composer.statusBar()
    assert bar.currentMessage() == ""
    s.press()
    assert "Shift" in bar.currentMessage()
    s.move(150.0, 99.0)
    assert "Shift" in bar.currentMessage()
    s.release(150.0, 99.0)
    assert bar.currentMessage() == ""


def test_the_hint_goes_when_escape_ends_the_resize():
    s = _Sheet(_image())
    s.press()
    s.move(163.0, 87.0)
    assert "Shift" in s.composer.statusBar().currentMessage()
    QApplication.sendEvent(s.view, QKeyEvent(
        QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert s.composer.statusBar().currentMessage() == ""


def test_the_end_of_a_resize_leaves_another_message_alone():
    s = _Sheet(_image())
    s.press()
    s.composer.statusBar().showMessage("Saved.")
    s.move(150.0, 99.0)
    s.release(150.0, 99.0)
    assert s.composer.statusBar().currentMessage() == "Saved."


def test_the_standing_message_comes_back_after_the_hint():
    s = _Sheet(_image())
    bar = s.composer.statusBar()
    bar.showMessage("standing hint")
    s.press()
    assert "Shift" in bar.currentMessage()
    s.move(150.0, 99.0)
    s.release(150.0, 99.0)
    assert bar.currentMessage() == "standing hint"


def test_moving_an_image_shows_no_resize_hint():
    s = _Sheet(_image())
    s._mouse(QEvent.MouseButtonPress, 60.0, 60.0,
             Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    s.move(70.0, 65.0)
    assert "Shift" not in s.composer.statusBar().currentMessage()
    s.release(70.0, 65.0)


def test_resizing_a_rectangle_shows_no_hint():
    s = _Sheet(FormaItem(kind="rect", x_mm=40.0, y_mm=40.0,
                         w_mm=60.0, h_mm=40.0))
    s.press()
    s.move(150.0, 99.0)
    assert "Shift" not in s.composer.statusBar().currentMessage()
    s.release(150.0, 99.0)


def test_a_rectangle_still_resizes_freely():
    s = _Sheet(FormaItem(kind="rect", x_mm=40.0, y_mm=40.0,
                         w_mm=60.0, h_mm=40.0))
    s.drag(163.0, 87.0)
    assert s.size == pytest.approx((123.0, 47.0), abs=0.15)


def test_away_from_its_corner_an_image_is_moved():
    s = _Sheet(_image())
    s._mouse(QEvent.MouseButtonPress, 60.0, 60.0,
             Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    for x in (62.0, 68.0, 75.0):
        s.move(x, 65.0)
    s.release(75.0, 65.0)
    assert s.size == (60.0, 40.0)
    assert s.model.x_mm > 40.0
