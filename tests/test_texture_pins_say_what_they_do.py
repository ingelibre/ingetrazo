# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Position Texture: the pins show what each one does, and the green one can
turn the texture without scaling it — with Shift, or along the arc it starts
on — and to an angle typed in the Measurements box."""
from __future__ import annotations

import json
import math

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QVector3D
from PySide6.QtWidgets import QApplication

from core.edits import build_add_edges
from core.i18n import _I18N_DIR
from tools.base import ToolContext
from tools.texture_position import (PIN_COLORS, PIN_DISTORT, PIN_NAMES,
                                    PIN_SCALE_ROTATE, TURN_HINT,
                                    TexturePositionTool)

TILE = 0.5


@pytest.fixture(scope="module")
def viewport():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    from views.viewport import Viewport
    vp = Viewport(None)
    vp.resize(1000, 700)
    vp.camera.set_aspect(1000, 700)
    vp.flash_status = lambda *a, **k: None
    return vp


@pytest.fixture
def tool(viewport):
    """The pins on a 2 m square: red at (0.5, 0), green at (1, 0)."""
    vp = viewport
    vp.scene.mesh.clear()
    vp.history.undo_stack.clear()
    vp.history.redo_stack.clear()
    sq = [QVector3D(0, 0, 0), QVector3D(2, 0, 0),
          QVector3D(2, 2, 0), QVector3D(0, 2, 0)]
    vp.history.execute(build_add_edges(
        vp.scene, [(sq[i], sq[(i + 1) % 4]) for i in range(4)]))
    face = vp.scene.mesh.faces[0]
    if face.normal().z() < 0:
        face.loop.reverse()
    face.attrs["texture"] = {"path": "brick.png", "sw": TILE, "sh": TILE}
    vp.camera.target = QVector3D(1, 1, 0)
    vp.camera.distance = 6.0
    vp.camera.pitch = math.radians(-80.0)
    t = TexturePositionTool()
    vp.set_active_tool(t)
    assert t.begin(vp, face, QVector3D(0.7, 0.3, 0))
    return t


def _ctx(vp, world, modifiers=Qt.NoModifier):
    px = vp._world_to_pixel(QVector3D(*world))
    return ToolContext(viewport=vp, world=QVector3D(*world),
                       screen=QPointF(*px), modifiers=modifiers, snap=None)


def _green(vp, tool, degrees, radius, modifiers=Qt.NoModifier):
    a = math.radians(degrees)
    tool.on_click(_ctx(vp, (1.0, 0.0, 0.0)))
    tool.on_hover(_ctx(vp, (0.5 + radius * math.cos(a), radius * math.sin(a), 0.0),
                       modifiers))


def _turn(tool):
    e = tool.map.e_u
    return math.degrees(math.atan2(e.y(), e.x()))


def _metres(vp, px):
    a = vp._world_to_pixel(QVector3D(1, 1, 0))
    b = vp._world_to_pixel(QVector3D(2, 1, 0))
    return px / math.hypot(b[0] - a[0], b[1] - a[1])


# ---- Rotating without scaling ------------------------------------------------

@pytest.mark.parametrize("radius", [0.2, 0.9, 1.4])
def test_shift_only_turns_wherever_the_cursor_is(viewport, tool, radius):
    _green(viewport, tool, 47.0, radius, Qt.ShiftModifier)
    assert tool._on_arc
    assert _turn(tool) == pytest.approx(47.0, abs=0.11)
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)
    assert tool.map.e_v.length() == pytest.approx(TILE, abs=1e-5)
    tool.on_release(viewport)
    assert not tool._on_arc


def test_shift_and_ctrl_turn_in_steps_without_scaling(viewport, tool):
    _green(viewport, tool, 47.0, 0.9, Qt.ShiftModifier | Qt.ControlModifier)
    assert _turn(tool) == pytest.approx(45.0, abs=1e-3)
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)


def test_shift_does_not_hold_to_a_corner(viewport, tool):
    # (0, 2) is a corner of the face, two metres off: it would ask for a scale.
    tool.on_click(_ctx(viewport, (1.0, 0.0, 0.0)))
    tool.on_hover(_ctx(viewport, (0.0, 2.0, 0.0), Qt.ShiftModifier))
    assert tool._held is None
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)


def test_by_the_arc_the_tile_keeps_its_size_and_away_it_scales(viewport, tool):
    near = TILE + _metres(viewport, 5)
    _green(viewport, tool, 61.0, near)
    assert tool._on_arc
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)
    tool.on_release(viewport)
    tool.reset()
    far = TILE + _metres(viewport, 25)
    _green(viewport, tool, 61.0, far)
    assert not tool._on_arc
    assert tool.map.e_u.length() == pytest.approx(far, abs=1e-3)


def test_the_arc_passes_through_the_turned_pin(viewport, tool):
    _green(viewport, tool, 60.0, TILE)
    arc = tool._protractor_segments(viewport)["arc"]
    green = tool.pins()[PIN_SCALE_ROTATE]
    assert min((p - green).length() for p in arc) < 1e-5
    red = tool.pins()[0]
    assert all((p - red).length() == pytest.approx(TILE, abs=1e-5) for p in arc)


# ---- A typed angle ------------------------------------------------------------

def _type(vp, text):
    """The keys through the viewport, as the keyboard sends them."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    for ch in text:
        vp.keyPressEvent(QKeyEvent(QEvent.KeyPress, ord(ch), Qt.NoModifier, ch))
    vp.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r"))


def test_an_angle_typed_with_no_drag_turns_by_exactly_that(viewport, tool):
    red = tool.pins()[0]
    _type(viewport, "37.5")
    assert tool.active                     # the Enter took the value only
    assert _turn(tool) == pytest.approx(37.5, abs=1e-3)
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)
    assert (tool.pins()[0] - red).length() < 1e-6
    _type(viewport, "45")                  # typed again: redone, not added
    assert _turn(tool) == pytest.approx(45.0, abs=1e-3)
    _type(viewport, "-30")
    assert _turn(tool) == pytest.approx(-30.0, abs=1e-3)
    assert tool.undo_step()
    assert not tool.changed()              # one step for all of it


def test_the_document_unit_stays_out_of_the_angle(viewport, tool, monkeypatch):
    from core import units
    monkeypatch.setattr(units, "model_unit", lambda: "mm")
    assert units.parse_length_field("90") == pytest.approx(0.09)
    _type(viewport, "90")
    assert _turn(tool) == pytest.approx(90.0, abs=1e-3)


def test_typed_while_dragging_it_ends_the_drag_the_way_it_turned(viewport, tool):
    _green(viewport, tool, -20.0, 0.9)
    _type(viewport, "45")
    assert _turn(tool) == pytest.approx(-45.0, abs=1e-3)
    assert tool.map.e_u.length() == pytest.approx(0.9, abs=1e-3)   # as it showed
    # The button is still down: moving on does not undo what was typed.
    tool.on_hover(_ctx(viewport, (1.2, 0.8, 0.0)))
    tool.on_release(viewport)
    assert _turn(tool) == pytest.approx(-45.0, abs=1e-3)
    assert tool.undo_step()
    assert not tool.changed()


def test_typed_after_a_drag_it_corrects_that_turn(viewport, tool):
    _green(viewport, tool, 43.0, 0.9, Qt.ShiftModifier)
    tool.on_release(viewport)
    _type(viewport, "45")
    assert _turn(tool) == pytest.approx(45.0, abs=1e-3)
    assert tool.map.e_u.length() == pytest.approx(TILE, abs=1e-5)


def test_after_another_edit_it_turns_from_there(viewport, tool):
    _type(viewport, "30")
    tool.rotate(90)
    _type(viewport, "10")
    assert _turn(tool) == pytest.approx(130.0, abs=1e-3)


def test_a_lifted_pin_takes_no_angle(viewport, tool):
    tool.on_click(_ctx(viewport, (1.0, 0.0, 0.0)))
    tool.on_release(viewport)
    assert tool._lifted == PIN_SCALE_ROTATE
    assert not tool.on_value(viewport, 45.0)
    assert not tool.changed()


# ---- What the pins show ------------------------------------------------------

def _painted(vp, tool):
    img = QImage(vp.width(), vp.height(), QImage.Format_ARGB32)
    img.fill(QColor(0, 0, 0))
    p = QPainter(img)
    tool.draw_overlay(vp, p)
    p.end()
    return img


def test_each_pin_carries_its_own_white_symbol(viewport, tool):
    img = _painted(viewport, tool)
    shapes = []
    for pin in range(PIN_DISTORT):
        x, y = viewport._world_to_pixel(tool.pins()[pin])
        shape = frozenset(
            (i, j) for i in range(-8, 9) for j in range(-8, 9)
            if img.pixelColor(round(x) + i, round(y) + j).lightness() > 200)
        assert len(shape) > 15, pin
        shapes.append(shape)
        body = img.pixelColor(round(x), round(y) + 10)
        want = QColor.fromRgbF(*PIN_COLORS[pin])
        assert abs(body.hue() - want.hue()) < 12, pin
    assert len(set(shapes)) == 3


def test_the_fourth_corner_has_no_pin(viewport, tool):
    x, y = viewport._world_to_pixel(tool.pins()[PIN_DISTORT])
    assert tool._pin_at(viewport, QPointF(x, y)) is None
    yellow = QColor.fromRgbF(*PIN_COLORS[PIN_DISTORT])
    img = _painted(viewport, tool)
    assert all(img.pixelColor(round(x) + i, round(y) + j).rgb() != yellow.rgb()
               for i in range(-6, 7) for j in range(-6, 7))


def test_the_name_shows_under_the_cursor_and_not_while_dragging(viewport, tool, monkeypatch):
    said = []
    monkeypatch.setattr(tool, "_draw_label",
                        lambda _vp, _p, _c, text: said.append(text))
    _painted(viewport, tool)
    assert said == []
    tool.on_hover(_ctx(viewport, (1.0, 0.0, 0.0)))
    _painted(viewport, tool)
    assert len(said) == 1
    _green(viewport, tool, 30.0, 0.9)
    _painted(viewport, tool)
    assert len(said) == 1


def test_the_names_are_in_every_catalogue():
    # They reach tr() from a tuple, where the check of the literals in the
    # code does not see them.
    for path in _I18N_DIR.glob("*.json"):
        if path.stem != "en":
            data = json.loads(path.read_text(encoding="utf-8"))
            assert all(data.get(name) for name in (*PIN_NAMES, TURN_HINT)), path.stem
