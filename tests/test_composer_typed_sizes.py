# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Typing a size while drawing a shape on a sheet, as the 3D view takes a
typed length: a rectangle, an ellipse or a polygon takes ``width;height``
(or one value for both), a line or an arrow its length along the cursor.
Bare numbers are paper millimetres; a unit may be typed. Right after a
shape is drawn, a typed size still changes it. Driven through the canvas
view, as the app does."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from tests.test_composer_canvas import _FakeViewport
from views.composer import ComposerWindow


class _Sheet:
    def __init__(self):
        self.host = QWidget()
        self.host.viewport = _FakeViewport()
        self.composer = c = ComposerWindow(self.host)
        c.comp.frames.clear()
        c.resize(1300, 850)
        c.show()
        c._rebuild_canvas()
        QApplication.processEvents()
        self.view = c.canvas.views()[0]
        self.view.resetTransform()
        self.view.scale(10.0, 10.0)
        self.view.centerOn(70.0, 70.0)
        QApplication.processEvents()

    def tool(self, mode):
        self.composer._set_tool_mode(mode)

    def _mouse(self, kind, x, y, button, buttons, mods=Qt.NoModifier):
        at = QPointF(self.view.mapFromScene(QPointF(x, y)))
        glob = QPointF(self.view.viewport().mapToGlobal(at.toPoint()))
        QApplication.sendEvent(self.view.viewport(),
                               QMouseEvent(kind, at, glob, button, buttons, mods))

    def click(self, x, y, mods=Qt.NoModifier):
        self._mouse(QEvent.MouseButtonPress, x, y, Qt.LeftButton,
                    Qt.LeftButton, mods)
        self._mouse(QEvent.MouseButtonRelease, x, y, Qt.LeftButton,
                    Qt.NoButton, mods)
        QApplication.processEvents()     # a new item is selected from the loop

    def hover(self, x, y, mods=Qt.NoModifier):
        self._mouse(QEvent.MouseMove, x, y, Qt.NoButton, Qt.NoButton, mods)

    def key(self, key, text="", mods=Qt.NoModifier):
        QApplication.sendEvent(self.view, QKeyEvent(
            QEvent.KeyPress, key, mods, text))

    def type(self, text):
        for ch in text:
            if ch == " ":
                self.key(Qt.Key_Space, " ")
            elif ch.isdigit():
                self.key(Qt.Key_0 + int(ch), ch)
            else:
                self.key(Qt.Key_unknown, ch)

    def enter(self):
        self.key(Qt.Key_Return, "\r")

    def start(self, mode, x=50.0, y=50.0, towards=(90.0, 70.0)):
        """Arm ``mode``, click the first point and point the cursor."""
        self.tool(mode)
        self.click(x, y)
        self.hover(*towards)

    @property
    def shapes(self):
        return self.composer.comp.shapes

    def box(self, i=-1):
        s = self.shapes[i]
        return (s.x_mm, s.y_mm, s.w_mm, s.h_mm)

    @property
    def field(self):
        return self.composer._vcb_value

    @property
    def message(self):
        return self.composer.statusBar().currentMessage()


@pytest.fixture
def sheet():
    return _Sheet()


# ---- boxes: width;height ----------------------------------------------------

@pytest.mark.parametrize("mode", ["rect", "elipse", "poligono"])
def test_a_box_takes_width_and_height(sheet, mode):
    sheet.start(mode)
    sheet.type("60;40")
    sheet.enter()
    assert len(sheet.shapes) == 1 and sheet.shapes[0].kind == mode
    assert sheet.box() == pytest.approx((50.0, 50.0, 60.0, 40.0))


def test_the_box_grows_towards_the_cursor(sheet):
    sheet.start("rect", towards=(20.0, 30.0))       # up and to the left
    sheet.type("60;40")
    sheet.enter()
    assert sheet.box() == pytest.approx((-10.0, 10.0, 60.0, 40.0))


def test_one_value_makes_a_square(sheet):
    sheet.start("rect")
    sheet.type("30")
    sheet.enter()
    assert sheet.box() == pytest.approx((50.0, 50.0, 30.0, 30.0))


@pytest.mark.parametrize("typed, size", [
    ("60,40", (60.0, 40.0)),             # a comma separates, as in 3D
    ("12,5;7,5", (12.5, 7.5)),           # ...unless ; does: decimal commas
    ("5cm;2cm", (50.0, 20.0)),           # a unit is still a unit
    ("60 40", (60.0, 40.0)),             # a space separates too
    ("=20*3;40", (60.0, 40.0)),          # a calculation
])
def test_how_a_size_can_be_typed(sheet, typed, size):
    sheet.start("rect")
    sheet.type(typed)
    sheet.enter()
    assert sheet.box()[2:] == pytest.approx(size)


# ---- lines: a length along the cursor ---------------------------------------

@pytest.mark.parametrize("mode", ["linea", "flecha"])
def test_a_line_takes_its_length_along_the_cursor(sheet, mode):
    sheet.start(mode, towards=(56.0, 58.0))         # 3-4-5 direction
    sheet.type("50")
    sheet.enter()
    s = sheet.shapes[0]
    assert s.kind == mode
    assert sheet.box() == pytest.approx((50.0, 50.0, 30.0, 40.0))
    assert not s.invert


def test_a_line_upwards_to_the_right(sheet):
    sheet.start("linea", towards=(56.0, 42.0))
    sheet.type("50")
    sheet.enter()
    assert sheet.box() == pytest.approx((50.0, 10.0, 30.0, 40.0))
    assert sheet.shapes[0].invert             # the other diagonal


def test_shift_keeps_a_typed_line_straight(sheet):
    sheet.tool("linea")
    sheet.click(50.0, 50.0)
    sheet.hover(80.0, 53.0, Qt.ShiftModifier)
    sheet.type("40")
    sheet.key(Qt.Key_Return, "\r", Qt.ShiftModifier)
    assert sheet.box() == pytest.approx((50.0, 50.0, 40.0, 0.0))


def test_a_line_wants_one_value(sheet):
    sheet.start("linea")
    sheet.type("60;40")
    sheet.enter()
    assert sheet.shapes == []                  # nothing drawn...
    assert sheet.message                       # ...and the bar says why
    assert sheet.field.text() == "60;40"       # kept, to be corrected


# ---- the value box ----------------------------------------------------------

def test_the_box_shows_the_live_size_then_what_is_typed(sheet):
    sheet.start("rect", towards=(80.0, 70.0))
    assert sheet.field.isVisible()
    assert "30" in sheet.field.text() and "20" in sheet.field.text()
    sheet.type("45;2")
    assert sheet.field.text() == "45;2"
    sheet.key(Qt.Key_Backspace)
    assert sheet.field.text() == "45;"


def test_esc_clears_what_was_typed_and_keeps_drawing(sheet):
    sheet.start("rect")
    sheet.type("45")
    sheet.key(Qt.Key_Escape)
    assert sheet.view._typed == ""
    sheet.type("20;10")
    sheet.enter()
    assert sheet.box()[2:] == pytest.approx((20.0, 10.0))


def test_a_space_while_typing_does_not_end_the_tool(sheet):
    sheet.start("rect")
    sheet.type("60 40")
    assert sheet.composer.tool_mode == "rect"
    sheet.enter()
    assert sheet.box()[2:] == pytest.approx((60.0, 40.0))


@pytest.mark.parametrize("typed", ["0", "0;10", "abc"])
def test_a_size_that_cannot_be_drawn_draws_nothing(sheet, typed):
    sheet.start("rect")
    sheet.type(typed)
    sheet.enter()
    assert sheet.shapes == []


def test_the_box_is_hidden_with_nothing_to_size(sheet):
    sheet.tool("select")
    assert not sheet.field.isVisible()
    sheet.tool("texto")
    sheet.hover(60.0, 60.0)
    assert not sheet.field.isVisible()


# ---- right after drawing ----------------------------------------------------

def _drawn_by_hand(sheet, mode="rect"):
    sheet.tool(mode)
    sheet.click(50.0, 50.0)
    sheet.hover(83.0, 71.0)
    sheet.click(83.0, 71.0)
    assert sheet.composer.tool_mode == "select"
    assert sheet.box() == pytest.approx((50.0, 50.0, 33.0, 21.0))


def test_a_size_typed_right_after_drawing_changes_the_shape(sheet):
    _drawn_by_hand(sheet)
    sheet.type("60;40")
    sheet.enter()
    assert len(sheet.shapes) == 1
    assert sheet.box() == pytest.approx((50.0, 50.0, 60.0, 40.0))


def test_the_first_corner_stays_when_resized_after(sheet):
    sheet.tool("rect")
    sheet.click(83.0, 71.0)                 # drawn up and to the left
    sheet.hover(50.0, 50.0)
    sheet.click(50.0, 50.0)
    sheet.type("60;40")
    sheet.enter()
    assert sheet.box() == pytest.approx((23.0, 31.0, 60.0, 40.0))


def test_a_line_changed_right_after_keeps_its_direction(sheet):
    sheet.tool("linea")
    sheet.click(50.0, 50.0)
    sheet.hover(56.0, 58.0)
    sheet.click(56.0, 58.0)
    sheet.type("50")
    sheet.enter()
    assert sheet.box() == pytest.approx((50.0, 50.0, 30.0, 40.0))


def test_each_change_is_its_own_undo_step(sheet):
    _drawn_by_hand(sheet)
    sheet.type("60;40")
    sheet.enter()
    sheet.type("20;10")
    sheet.enter()
    assert sheet.box() == pytest.approx((50.0, 50.0, 20.0, 10.0))
    sheet.composer.history.undo()
    assert sheet.box() == pytest.approx((50.0, 50.0, 60.0, 40.0))
    sheet.composer.history.undo()
    assert sheet.box() == pytest.approx((50.0, 50.0, 33.0, 21.0))
    sheet.composer.history.undo()
    assert sheet.shapes == []


def test_a_typed_drawing_is_one_undo_step(sheet):
    sheet.start("rect")
    sheet.type("60;40")
    sheet.enter()
    sheet.composer.history.undo()
    assert sheet.shapes == []


def test_after_another_change_typing_no_longer_reaches_it(sheet):
    _drawn_by_hand(sheet)
    sheet.composer.nudge_selected(1.0, 0.0)     # the arrow keys
    sheet.type("60;40")
    sheet.enter()
    assert sheet.box()[2:] == pytest.approx((33.0, 21.0))


def test_once_deselected_typing_no_longer_reaches_it(sheet):
    _drawn_by_hand(sheet)
    sheet.composer.canvas.clearSelection()
    sheet.type("60;40")
    sheet.enter()
    assert sheet.box()[2:] == pytest.approx((33.0, 21.0))


def test_typing_with_nothing_drawn_does_nothing(sheet):
    sheet.tool("select")
    sheet.type("60;40")
    sheet.enter()
    assert sheet.shapes == []
    assert sheet.view._typed == ""
