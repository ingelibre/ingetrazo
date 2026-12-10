# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Angular dimensions in the model: the angle between two edges, left as a
dimension (the Protractor only leaves a guide or a passing reading). The
entity's geometry, the tool's clicks, the holds on the vertices, the
Move/axes/undo paths, .igz round trip and the sheet projection."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core.dimension import AngleDimension, Dimension
from core.history import (AddDimensionCommand, DeleteDimensionsCommand,
                          History, MoveDimensionsCommand, MoveVerticesCommand)
from core.scene import Scene
from formats import igz
from tools.angle_dimension import AngleDimensionTool
from tools.base import ToolContext


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _close(p, q, tol=1e-4):
    return (p - q).length() < tol


# ---- 1. the entity -------------------------------------------------------------

def test_the_sector_the_offset_falls_in_picks_the_angle():
    # x axis and the 45° diagonal, both from the origin
    d = AngleDimension(V(0, 0), V(2, 0), V(0, 0), V(1, 1), V(1, 0.3))
    assert d.value() == pytest.approx(45.0, abs=1e-4)
    d.offset = V(-1, -0.3)                 # the opposite sector: also 45°
    assert d.value() == pytest.approx(45.0, abs=1e-4)
    d.offset = V(-1, 0.3)                  # the supplement
    assert d.value() == pytest.approx(135.0, abs=1e-4)


def test_the_arc_passes_through_the_offset_and_its_ends_lie_on_the_arms():
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(2, 2))
    assert d.value() == pytest.approx(90.0)
    r = (2 ** 0.5) * 2
    pts = d.arc_points()
    assert _close(pts[0], V(r, 0)) and _close(pts[-1], V(0, r))
    assert all(abs(p.length() - r) < 1e-4 for p in pts)
    assert _close(d.midpoint(), V(2, 2))
    assert d.label() == "90.0°"


def test_edges_that_do_not_touch_meet_where_their_lines_cross():
    d = AngleDimension(V(1, 0), V(2, 0), V(0, 1), V(0, 2), V(3, 3))
    assert _close(d.vertex(), V(0, 0))
    assert d.value() == pytest.approx(90.0)
    # the arc (radius 4.24) runs past both edges: an extension line from
    # each edge's far end out to it
    ext = d.extension_lines()
    assert len(ext) == 2
    assert _close(ext[0][0], V(2, 0)) and _close(ext[1][0], V(0, 2))
    # an arc closer in than the edges begin: the line runs from it in to them
    d.offset = V(0.2, 0.2)
    ext = d.extension_lines()
    assert _close(ext[0][1], V(1, 0)) and _close(ext[1][1], V(0, 1))


def test_parallel_edges_make_no_angle():
    assert not AngleDimension.lines_angle_ok(V(0, 0), V(1, 0),
                                             V(0, 1), V(3, 1))
    d = AngleDimension(V(0, 0), V(1, 0), V(0, 1), V(3, 1), V(1, 1))
    assert d.frame() is None and d.value() == 0.0
    assert d.segments() == [] and d.arc_points() == []


def test_it_is_a_dimension_for_the_selection_layers_and_eraser():
    d = AngleDimension(V(0, 0), V(2, 0), V(0, 0), V(0, 2), V(1, 1))
    assert isinstance(d, Dimension)
    assert d.display_text(d.formatted_value({})) == "90.0°"
    d.text = "α = <>"
    assert d.display_text(d.formatted_value({})) == "α = 90.0°"


# ---- 2. holds on the vertices ------------------------------------------------

def _corner(scene):
    """An L of two edges from the origin: along x and along y."""
    scene.mesh.add_edge(V(0, 0), V(4, 0))
    scene.mesh.add_edge(V(0, 0), V(0, 4))


def test_the_angle_follows_the_geometry_and_undo():
    scene = Scene()
    _corner(scene)
    hist = History(scene)
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(1, 1))
    hist.execute(AddDimensionCommand(d))
    assert d.anchored
    assert d.value() == pytest.approx(90.0)
    # the y arm's far end goes out to x=4: the angle closes to 45°
    hist.execute(MoveVerticesCommand([V(0, 4)], V(4, 0)))
    assert d.value() == pytest.approx(45.0, abs=1e-3)
    hist.undo()
    assert d.value() == pytest.approx(90.0)
    hist.undo()
    assert scene.dimensions == []
    hist.redo()
    hist.execute(DeleteDimensionsCommand([d]))
    assert scene.dimensions == []
    hist.undo()
    assert scene.dimensions == [d]


def test_move_slides_the_arc_and_moves_free_ends_rigidly():
    scene = Scene()
    hist = History(scene)
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(1, 1))
    hist.execute(AddDimensionCommand(d))      # nothing under it: all free
    assert not d.anchored
    hist.execute(MoveDimensionsCommand({d: "rigid"}, V(10, 0)))
    assert [p.x() for p in d.end_points()] == [10, 14, 10, 10]
    assert d.value() == pytest.approx(90.0)
    hist.undo()
    hist.execute(MoveDimensionsCommand({d: "line"}, V(1, 1)))
    assert d.offset == V(2, 2)                # the arc went out with the hand
    assert d.end_points()[1] == V(4, 0)


def test_the_groups_preview_carries_all_four_ends():
    from PySide6.QtGui import QMatrix4x4
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(1, 1))
    m = QMatrix4x4()
    m.translate(5, 0, 0)
    c = d.carried(m, ("a", "b", "c", "d"))
    assert isinstance(c, AngleDimension)
    assert _close(c.vertex(), V(5, 0))
    assert d.vertex() == V(0, 0)              # the original stays


# ---- 3. the tool ---------------------------------------------------------------

class _Vp:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self._hover_edge = None
        self.said = []

    def update(self):
        pass

    def flash_status(self, text, *a):
        self.said.append(text)


def _edge(a, b):
    return SimpleNamespace(a=a, b=b)


def _ctx(vp, world, kind="none", edge=None):
    vp._hover_edge = edge
    snap = SimpleNamespace(kind=kind, edge=edge if kind == "on_edge" else None)
    return ToolContext(viewport=vp, world=world, screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=snap)


def test_two_edges_then_the_arc_place_the_dimension():
    scene = Scene()
    vp = _Vp(scene)
    tool = AngleDimensionTool()
    e1, e2 = _edge(V(1, 0), V(5, 0)), _edge(V(0, 1), V(4, 5))
    tool.on_hover(_ctx(vp, V(3, 0), "on_edge", e1))
    assert tool.rubber_band_lines() == [(V(1, 0), V(5, 0))]   # edge lit
    tool.on_click(_ctx(vp, V(3, 0), "on_edge", e1))
    tool.on_click(_ctx(vp, V(2, 3), "on_edge", e2))
    assert not scene.dimensions                 # still placing the arc
    tool.on_hover(_ctx(vp, V(3, 1)))
    label = tool.value_label()
    assert label is not None and label[0] == "45.0°"
    tool.on_click(_ctx(vp, V(3, 1)))
    assert len(scene.dimensions) == 1
    d = scene.dimensions[0]
    assert isinstance(d, AngleDimension)
    assert d.value() == pytest.approx(45.0, abs=1e-3)
    assert _close(d.vertex(), V(-1, 0))         # the lines extended
    assert tool.edge1 is None and tool.edge2 is None     # ready again


def test_a_corner_click_is_the_vertex_then_two_arms():
    scene = Scene()
    vp = _Vp(scene)
    tool = AngleDimensionTool()
    on = _edge(V(0, 0), V(4, 0))
    tool.on_click(_ctx(vp, V(0, 0), "endpoint", on))   # a corner: the vertex
    assert tool.vertex == V(0, 0) and tool.edge1 is None
    tool.on_click(_ctx(vp, V(4, 0), "endpoint"))
    tool.on_click(_ctx(vp, V(0, 3), "endpoint"))
    tool.on_click(_ctx(vp, V(1, 1)))
    d = scene.dimensions[0]
    assert d.value() == pytest.approx(90.0)
    assert d.vertex() == V(0, 0)


def test_a_parallel_second_edge_is_refused():
    scene = Scene()
    vp = _Vp(scene)
    tool = AngleDimensionTool()
    tool.on_click(_ctx(vp, V(1, 0), "on_edge", _edge(V(0, 0), V(4, 0))))
    tool.on_click(_ctx(vp, V(1, 2), "on_edge", _edge(V(0, 2), V(4, 2))))
    assert tool.edge2 is None and vp.said
    tool.on_click(_ctx(vp, V(5, 5)))              # nothing under it
    assert tool.edge2 is None and len(vp.said) == 2
    assert not scene.dimensions


def test_escape_starts_over():
    scene = Scene()
    vp = _Vp(scene)
    tool = AngleDimensionTool()
    tool.on_click(_ctx(vp, V(1, 0), "on_edge", _edge(V(0, 0), V(4, 0))))
    tool.on_cancel(vp)
    assert tool.edge1 is None and tool.start_point is None


def test_the_tool_is_in_the_annotate_toolbar_and_the_tools_menu():
    import inspect
    import views.main_window as mw
    src = inspect.getsource(mw)
    assert '"dimension_angular": AngleDimensionTool()' in src
    assert '"dimension", "dimension_angular", "text"' in src
    from views.status_hints import HINTS
    assert "dimension_angular" in HINTS
    from views.icons import _CURSOR_HOTSPOTS
    assert "dimension_angular" in _CURSOR_HOTSPOTS


def test_its_texts_are_translated_in_every_language():
    from core.paths import app_root
    keys = [AngleDimensionTool.name, AngleDimensionTool.description,
            "The edges are parallel: there is no angle."]
    for p in (app_root() / "i18n").glob("*.json"):
        if p.stem == "en":
            continue
        cat = json.loads(p.read_text("utf-8"))
        assert all(k in cat for k in keys), p.stem


# ---- 4. the file ----------------------------------------------------------------

def test_it_survives_save_and_reopen_under_its_own_key(tmp_path):
    scene = Scene()
    _corner(scene)
    hist = History(scene)
    hist.execute(AddDimensionCommand(
        Dimension(V(0, 0), V(4, 0), V(0, -1))))
    hist.execute(AddDimensionCommand(AngleDimension(
        V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(1, 1), text="<> int.")))
    path = tmp_path / "angulo.igz"
    igz.save_scene(scene, path)
    data, archive = igz._read_document(path)
    if archive is not None:
        archive.close()
    payload = data["scene"]
    # an older reader only knows "dimensions": the angle is not in it
    assert len(payload["dimensions"]) == 1
    assert len(payload["angle_dimensions"]) == 1
    loaded = Scene()
    igz.load_into(loaded, path)
    kinds = sorted(type(d).__name__ for d in loaded.dimensions)
    assert kinds == ["AngleDimension", "Dimension"]
    ang = next(d for d in loaded.dimensions if isinstance(d, AngleDimension))
    assert ang.value() == pytest.approx(90.0)
    assert ang.text == "<> int."
    assert ang.anchored                          # holds the corner again


# ---- 5. drawn, picked, projected -------------------------------------------------

def test_box_selection_and_snaps_read_the_arc():
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(2, 2))
    segs = d.box_segments()
    assert len(segs) >= 2
    assert _close(segs[0][0], d.arc_points()[0])
    # a linear dimension still offers its dimension line only
    lin = Dimension(V(0, 0), V(4, 0), V(0, 1))
    assert lin.box_segments() == [lin.line_points()]


def test_the_sheet_projection_draws_the_arc_and_the_value():
    from views.composer import ComposerWindow
    d = AngleDimension(V(0, 0), V(4, 0), V(0, 0), V(0, 4), V(2, 2))
    marks = ComposerWindow._angle_dimension_marks(
        d, lambda p: (p.x() * 10, -p.y() * 10), {"ends": "arrow"}, 2.8)
    kinds = [m[0] for m in marks]
    assert kinds.count("arrow") == 2
    assert kinds[-1] == "text" and marks[-1][4] == "90.0°"
    assert kinds.count("line") == len(d.arc_points()) - 1
