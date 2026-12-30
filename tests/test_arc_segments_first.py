# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Every arc takes its segment count BEFORE it is drawn, like the circle
takes its sides: before the first click a plain number is the count (the
VCB reads «Segments»), and «Ns» sets it at any moment."""
from __future__ import annotations

import pytest

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core.history import History
from core.scene import Scene
from tools.arc import ArcTool, CenterArcTool, PieTool, ThreePointArcTool
from tools.base import ToolContext


class _Vp:
    def __init__(self):
        self.scene = Scene()
        self.history = History(self.scene)
        self.messages = []

    def update(self):
        pass

    def set_hover(self, *_):
        pass

    def flash_status(self, text, msec=2500):
        self.messages.append(text)

    def pick_group(self, x, y):
        return None

    def pick_edge(self, x, y):
        return None

    def pick_face(self, x, y):
        return None


def _ctx(vp, x, y):
    return ToolContext(viewport=vp, world=QVector3D(x, y, 0.0),
                       screen=QPointF(0, 0), modifiers=Qt.NoModifier,
                       snap=None)


def _arc_edges(vp):
    return len(vp.scene.mesh.edges)


def test_a_number_before_the_first_click_is_the_segment_count():
    for cls in (ArcTool, ThreePointArcTool, CenterArcTool):
        tool = cls()
        vp = _Vp()
        caption = getattr(tool, "vcb_caption", None)
        assert (caption() if caption else tool.vcb_label) == "Segments"
        assert tool.value_is_unitless()
        assert tool.on_value(vp, 40)
        assert tool.segments == 40
        assert tool.on_value(vp, 1) is False        # too few to be an arc
        assert tool.segments == 40


def test_ns_sets_the_count_while_the_arc_is_drawn():
    tool = ThreePointArcTool()
    vp = _Vp()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 1, 1))
    assert tool.on_segments_value(vp, 7)
    tool.on_hover(_ctx(vp, 2, 0))
    assert len(tool.rubber_band_lines()) == 7


def test_the_2point_arc_is_drawn_with_the_count_typed_first():
    tool = ArcTool()
    vp = _Vp()
    tool.on_activate(vp)
    assert tool.on_value(vp, 32)
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 2, 0))
    tool.on_hover(_ctx(vp, 1, 0.5))
    assert len(tool.rubber_band_lines()) == 32
    assert tool.vcb_caption() == "Bulge"
    assert not tool.value_is_unitless()


def test_the_3point_arc_commits_that_many_edges():
    tool = ThreePointArcTool()
    vp = _Vp()
    assert tool.on_value(vp, 24)
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 1, 1))
    tool.on_click(_ctx(vp, 2, 0))
    assert _arc_edges(vp) == 24


def test_the_centre_arc_keeps_its_pitch_until_a_count_is_typed():
    tool = CenterArcTool()
    vp = _Vp()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 1, 0))
    tool.on_hover(_ctx(vp, 0, 1))                 # 90° → six 15° spans
    assert len(tool.rubber_band_lines()) == 2 + 6
    assert tool.on_segments_value(vp, 20)
    assert len(tool.rubber_band_lines()) == 2 + 20


def test_the_pie_takes_the_count_too():
    tool = PieTool()
    vp = _Vp()
    assert tool.on_value(vp, 10)
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 1, 0))
    assert tool.on_value(vp, 90)
    assert _arc_edges(vp) == 10 + 2               # the arc + two radii


def test_the_centre_arc_angle_is_never_a_length():
    tool = CenterArcTool()
    assert tool.value_is_unitless()               # the segment count
    tool.start_point = QVector3D(0, 0, 0)
    assert not tool.value_is_unitless()           # the radius is a length
    tool.arm_point = QVector3D(1, 0, 0)
    assert tool.value_is_unitless()               # «90» is 90°, in mm too


# ---- #1857: a radius typed after the centre sets the arm -------------------

def _arc_radii(vp, centre=QVector3D(0, 0, 0)):
    """Distances from the centre of every vertex but the centre itself."""
    return sorted(round((v.position - centre).length(), 6)
                  for v in vp.scene.mesh.vertices
                  if (v.position - centre).length() > 1e-9)


def test_a_radius_typed_after_the_centre_sets_the_arm():
    for cls in (CenterArcTool, PieTool):
        tool = cls()
        vp = _Vp()
        tool.on_click(_ctx(vp, 0, 0))
        tool.on_hover(_ctx(vp, 0, 3))                 # cursor up the green
        assert tool.vcb_caption() == "Radius"
        assert tool.on_value(vp, 2.0) is True
        assert tool.arm_point is not None
        assert tool.arm_point.x() == pytest.approx(0.0, abs=1e-9)
        assert tool.arm_point.y() == pytest.approx(2.0)
        assert tool.arm_point.z() == pytest.approx(0.0, abs=1e-9)
        # The tool now asks for the angle, as after the arm's click.
        assert tool.vcb_caption() == "Angle"
        assert tool.value_is_unitless()
        tool.on_hover(_ctx(vp, -1, 0))                # sweep towards -x: +90°
        assert tool.on_value(vp, 90)
        assert tool.start_point is None               # committed
        radii = set(_arc_radii(vp))
        assert radii == {2.0}, cls.__name__
        ends = {(round(v.position.x(), 6), round(v.position.y(), 6))
                for v in vp.scene.mesh.vertices}
        assert (0.0, 2.0) in ends and (-2.0, 0.0) in ends


def test_the_typed_radius_uses_the_first_axis_with_the_cursor_on_the_centre():
    tool = CenterArcTool()
    vp = _Vp()
    tool.on_click(_ctx(vp, 1, 1))
    tool.on_hover(_ctx(vp, 1, 1))                     # right on the centre
    assert tool.on_value(vp, 0.5)
    assert (tool.arm_point - QVector3D(1.5, 1, 0)).length() < 1e-9
    tool = CenterArcTool()
    tool.on_click(_ctx(vp, 1, 1))                     # no hover at all
    tool.hover_point = None
    assert tool.on_value(vp, 0.5)
    assert (tool.arm_point - QVector3D(1.5, 1, 0)).length() < 1e-9


def test_a_radius_that_is_not_positive_is_refused():
    tool = CenterArcTool()
    vp = _Vp()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_hover(_ctx(vp, 1, 0))
    assert tool.on_value(vp, 0.0) is False
    assert tool.on_value(vp, -1.0) is False
    assert tool.arm_point is None
    assert tool.vcb_caption() == "Radius"


@pytest.mark.parametrize("unit, typed, radius", [
    ("cm", "150", 1.5),       # a bare number takes the document's unit
    ("mm", "1.5m", 1.5),      # a unit typed on purpose
    ("m", "75cm", 0.75),
])
def test_the_typed_radius_takes_the_documents_unit(unit, typed, radius):
    """Through the real value box: the radius is a length (#1857), the
    angle after it is not (#176)."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:
        QApplication([])
    from core import units
    from views.viewport import Viewport

    class _Ev:
        def __init__(self, key):
            self._k = key

        def text(self):
            return ""

        def key(self):
            return self._k

    scene = Scene()
    units.bind_scene(scene)
    try:
        scene.units = {"length": unit, "precision": 2}
        tool = PieTool()
        vp = Viewport.__new__(Viewport)
        vp.active_tool = tool
        vp.scene = scene
        vp.history = History(scene)
        vp.valueBufferChanged = type("S", (), {"emit": lambda s, t: None})()
        vp.measurementChanged = type("S", (), {"emit": lambda s, t: None})()
        vp.update = lambda: None
        vp._release_axis_lock_after_operation = lambda *a, **k: None
        vp.flash_status = lambda *a, **k: None

        def enter(text):
            vp._value_buffer = text
            assert vp._handle_value_key(_Ev(Qt.Key_Return)) is True

        tool.on_click(_ctx(vp, 0, 0))
        tool.on_hover(_ctx(vp, 5, 0))
        enter(typed)
        assert tool.arm_point is not None
        assert (tool.arm_point - QVector3D(radius, 0, 0)).length() < 1e-9
        tool.on_hover(_ctx(vp, 0, 5))
        enter("90")                                   # 90°, in every unit
        assert tool.start_point is None
        ends = {(round(v.position.x(), 6), round(v.position.y(), 6))
                for v in scene.mesh.vertices}
        assert (radius, 0.0) in ends and (0.0, radius) in ends
        assert len(scene.mesh.edges) == 6 + 2         # 90° at 15° + 2 radii
    finally:
        units.bind_scene(None)
