# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#1547: Push/Pull softened the sides of a 12-sided prism.

The softening rule hides the new edges between faces meeting under ~32°,
so a swept circle reads as a cylinder. A regular polygon of 12 sides meets
at 30° and came out round too — a geometry teacher's prisms looked like
cylinders. The Polygon tool now marks its edges as a polygon (they still
select whole, like a circle), the mark is saved, copied and carried to the
moved cap, and Push/Pull keeps a polygon's sides hard. A circle is as before.
"""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D as V

from core.history import AddFaceCommand, History, TagCurveCommand
from core.edits import build_add_edges
from core.scene import Scene
from tests.test_fuzz_engine import _push


def _ring(n, r=1.0, z=0.0):
    return [V(r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n), z)
            for k in range(n)]


def _draw(scene, hist, pts, polygon):
    segs = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
    hist.execute(build_add_edges(scene, segs, detect_faces=False, extra=[
        AddFaceCommand(list(pts)), TagCurveCommand(list(pts), closed=True,
                                                   polygon=polygon)]))


def _verticals(mesh):
    return [e for e in mesh.edges
            if abs(e.a.x() - e.b.x()) < 1e-6 and abs(e.a.y() - e.b.y()) < 1e-6
            and abs(e.a.z() - e.b.z()) > 1e-6]


@pytest.mark.parametrize("sides", [12, 16, 24])
def test_a_pushed_polygon_keeps_hard_sides(sides):
    scene = Scene()
    hist = History(scene)
    _draw(scene, hist, _ring(sides), polygon=True)
    assert all(e.polygon for e in scene.mesh.edges)
    assert _push(scene, hist, scene.mesh.faces[0], 1.0)
    vert = _verticals(scene.mesh)
    assert len(vert) == sides
    assert not any(e.soft for e in vert)
    # The moved cap is a polygon curve again.
    top = [e for e in scene.mesh.edges
           if abs(e.a.z() - 1.0) < 1e-6 and abs(e.b.z() - 1.0) < 1e-6]
    assert top and all(e.curve is not None and e.polygon for e in top)


def test_a_pushed_circle_still_reads_as_a_cylinder():
    scene = Scene()
    hist = History(scene)
    _draw(scene, hist, _ring(24), polygon=False)
    assert _push(scene, hist, scene.mesh.faces[0], 1.0)
    vert = _verticals(scene.mesh)
    assert len(vert) == 24 and all(e.soft for e in vert)
    assert not any(e.polygon for e in scene.mesh.edges)


def test_undo_and_redo_keep_the_polygon_mark():
    scene = Scene()
    hist = History(scene)
    _draw(scene, hist, _ring(12), polygon=True)
    _push(scene, hist, scene.mesh.faces[0], 1.0)
    hist.undo()
    assert scene.mesh.edges and all(e.polygon for e in scene.mesh.edges)
    hist.redo()
    assert not any(e.soft for e in _verticals(scene.mesh))


def test_the_polygon_mark_survives_save_and_reopen(tmp_path):
    from formats.igz import load_into, save_scene as save
    scene = Scene()
    hist = History(scene)
    _draw(scene, hist, _ring(12), polygon=True)
    path = tmp_path / "poly.igz"
    save(scene, path)
    again = Scene()
    load_into(again, path)
    assert again.mesh.edges and all(e.polygon for e in again.mesh.edges)
    h2 = History(again)
    assert _push(again, h2, again.mesh.faces[0], 1.0)
    assert not any(e.soft for e in _verticals(again.mesh))


def test_the_polygon_tool_marks_and_the_circle_tool_does_not():
    from tools.circle import CircleTool, PolygonTool
    assert PolygonTool._polygon is True
    assert CircleTool._polygon is False


def test_grouping_and_exploding_keep_the_polygon_mark():
    from core.history import ExplodeGroupCommand, MakeGroupCommand
    scene = Scene()
    hist = History(scene)
    _draw(scene, hist, _ring(12), polygon=True)
    hist.execute(MakeGroupCommand(list(scene.mesh.faces),
                                  list(scene.mesh.edges)))
    group = scene.groups[-1]
    assert group.mesh.edges and all(e.polygon for e in group.mesh.edges)
    hist.execute(ExplodeGroupCommand(group))
    assert scene.mesh.edges and all(e.polygon for e in scene.mesh.edges)
