# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#1725: Rotate and the Protractor lay their disc on the face under the
cursor. A face of a closed group or component keeps its normal in the
group's own coordinates, and that local normal was taken as the world's:
on a turned or tilted group the disc lay on the wrong plane, so a
reference point picked along the true axis made the turn impossible."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from tools.base import SnapResult, ToolContext
from tools.protractor import ProtractorTool
from tools.rotate import RotateTool


class _Face:
    def __init__(self, n):
        self._n = n

    def normal(self):
        return V(self._n)


class _Group:
    def __init__(self, xform):
        self.xform = xform


class _Place:
    def __init__(self, xform):
        self.xform = xform


class _VP:
    """The two picks the plane inference reads: the face and its owner,
    and (for nested placements) the composed matrix of the placement hit."""

    def __init__(self, face, group, place=None):
        self.face, self.group, self.place = face, group, place

    def pick_face_any(self, x, y):
        return self.face, self.group

    def _face_any(self, x, y, which):
        return self.face, self.group, self.place, None


def _tilt(deg, axis):
    m = QMatrix4x4()
    m.rotate(deg, *axis)
    return m


def _ctx(vp):
    return ToolContext(vp, V(1, 2, 3), QPointF(10, 10), Qt.NoModifier,
                       SnapResult(V(1, 2, 3), "none"))


def _close(a, b):
    return (a - b).length() < 1e-5


@pytest.mark.parametrize("tool_cls", [RotateTool, ProtractorTool])
def test_the_disc_lies_on_a_tilted_group_face_in_world_coordinates(tool_cls):
    m = _tilt(45, (0, 1, 0))
    vp = _VP(_Face(V(0, 0, 1)), _Group(m), _Place(m))
    t = tool_cls()
    t._infer_plane(_ctx(vp))
    assert _close(t.work_plane[1], m.mapVector(V(0, 0, 1)).normalized())


@pytest.mark.parametrize("tool_cls", [RotateTool, ProtractorTool])
def test_a_nested_placement_uses_its_composed_matrix(tool_cls):
    outer = _tilt(90, (1, 0, 0))
    composed = outer * _tilt(90, (0, 0, 1))
    vp = _VP(_Face(V(1, 0, 0)), _Group(outer), _Place(composed))
    t = tool_cls()
    t._infer_plane(_ctx(vp))
    assert _close(t.work_plane[1], composed.mapVector(V(1, 0, 0)).normalized())


def test_a_loose_face_keeps_its_own_normal():
    vp = _VP(_Face(V(0, -1, 0)), None)
    t = RotateTool()
    t._infer_plane(_ctx(vp))
    assert _close(t.work_plane[1], V(0, -1, 0))


def test_a_viewport_without_placements_falls_back_to_the_group_matrix():
    m = _tilt(90, (1, 0, 0))

    class _Bare:
        def pick_face_any(self, x, y):
            return _Face(V(0, 0, 1)), _Group(m)

    t = RotateTool()
    t._infer_plane(_ctx(_Bare()))
    assert _close(t.work_plane[1], m.mapVector(V(0, 0, 1)))


def test_a_reference_point_on_the_axis_is_refused_with_a_reason():
    """Picked along the axis, the reference gave no angle: the tool took
    it and then ignored every click without a word."""
    said = []

    class _V:
        def flash_status(self, text, *a, **k):
            said.append(text)

    t = RotateTool()
    t.start_point = V(0, 0, 0)
    t.work_plane = (V(0, 0, 0), V(0, 0, 1))
    ctx = ToolContext(_V(), V(0, 0, 2), QPointF(10, 10), Qt.NoModifier,
                      SnapResult(V(0, 0, 2), "none"))
    t.on_click(ctx)
    assert t.ref_point is None and said
    ctx = ToolContext(_V(), V(1, 0, 2), QPointF(10, 10), Qt.NoModifier,
                      SnapResult(V(1, 0, 2), "none"))
    t.on_click(ctx)
    assert t.ref_point is not None
