# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A terrain of any shape (Draw ▸ Terrain ▸ Terrain from Scratch with a
face selected) and its outline, editable with handles: the grid laid
again inside the new outline, keeping the relief — and the platforms,
live."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core import terrain_outline as to
from core import terrain_platform as tp
from core.history import History
from core.scene import Scene
from core.terrain_mesh import (DeformTerrainCommand, grid_shown,
                               grid_terrain, terrain_group)
from tools.base import ToolContext

L_SHAPE = [(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)]


def _area(mesh) -> float:
    total = 0.0
    for f in mesh.faces:
        p = [v.position for v in f.loop]
        for k in range(1, len(p) - 1):
            a, b, c = p[0], p[k], p[k + 1]
            total += abs((b.x() - a.x()) * (c.y() - a.y())
                         - (c.x() - a.x()) * (b.y() - a.y())) * 0.5
    return total


def _z(mesh, x, y):
    for v in mesh.vertices:
        p = v.position
        if abs(p.x() - x) < 1e-4 and abs(p.y() - y) < 1e-4:
            return p.z()
    return None


# ---- Filling a shape ---------------------------------------------------------

def test_tidy_drops_repeats_and_straight_runs_and_turns_ccw():
    pts = to.tidy([(0, 0), (0, 5), (0, 10), (10, 10), (10, 10), (10, 0)])
    assert len(pts) == 4 and to._ccw(pts)


def test_an_l_shape_is_filled_exactly_at_its_level():
    mesh = to.fill_outline(L_SHAPE, 2.0, 1.0)
    assert _area(mesh) == pytest.approx(64.0)
    assert {round(v.position.z(), 6) for v in mesh.vertices} == {2.0}
    assert sorted(to.rim(mesh)) == sorted(to.tidy(L_SHAPE))
    assert all(len(f.loop) == 3 for f in mesh.faces)


def test_a_slanted_outline_and_relief():
    tri = [(0, 0), (12, 1), (5, 9)]
    mesh = to.fill_outline(tri, 0.0, 1.0, relief=0.5, seed=3)
    assert _area(mesh) == pytest.approx(0.5 * abs(12 * 9 - 1 * 5), rel=1e-6)
    zs = [v.position.z() for v in mesh.vertices]
    assert max(zs) - min(zs) > 0.1


def test_a_shape_with_no_area_gives_nothing():
    assert to.fill_outline([(0, 0), (5, 0), (10, 0)], 0.0, 1.0) is None


# ---- The outline of a terrain ------------------------------------------------

def test_an_older_grid_reads_its_rim_as_the_outline():
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(10, 6, 0), 1.0))
    assert sorted(to.outline(t)) == [(0, 0), (0, 6), (10, 0), (10, 6)]
    assert to.cell_of(t) == pytest.approx(1.0)


def test_a_ragged_rim_offers_no_outline():
    import math
    ring = [(10 * math.cos(2 * math.pi * k / 90) + 0.3 * (k % 2),
             10 * math.sin(2 * math.pi * k / 90)) for k in range(90)]
    from core.group import Group
    t = Group(to.fill_outline(ring, 0.0, 1.0), "Contours")
    assert to.outline(t) is None


# ---- Reshaping, keeping the relief -------------------------------------------

def _hill():
    scene = Scene()
    history = History(scene)
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(10, 10, 0), 1.0))
    scene.groups.append(t)
    history.execute(DeformTerrainCommand(t.mesh, QVector3D(5, 5, 0), 3.0,
                                         2.0))
    return scene, history, t


def test_a_bigger_outline_keeps_the_relief_and_starts_new_ground_level():
    scene, history, t = _hill()
    assert history.execute(to.ReshapeTerrainCommand(
        t, [(0, 0), (14, 0), (14, 10), (0, 10)]))
    assert _z(t.mesh, 5, 5) == pytest.approx(2.0)        # the hill stays
    assert _z(t.mesh, 13, 5) == pytest.approx(0.0)       # nearest ground
    assert sorted(to.outline(t)) == [(0, 0), (0, 10), (14, 0), (14, 10)]
    assert _area(t.mesh) == pytest.approx(140.0)
    history.undo()
    assert sorted(to.outline(t)) == [(0, 0), (0, 10), (10, 0), (10, 10)]
    assert _z(t.mesh, 5, 5) == pytest.approx(2.0)
    history.redo()
    assert _area(t.mesh) == pytest.approx(140.0)


def test_a_smaller_odd_outline_cuts_the_ground_and_keeps_its_paint():
    scene, history, t = _hill()
    for f in t.mesh.faces:
        f.attrs["color"] = [0.2, 0.6, 0.3]
    history.execute(to.ReshapeTerrainCommand(t, L_SHAPE))
    assert _area(t.mesh) == pytest.approx(64.0)
    assert all(f.attrs.get("color") == [0.2, 0.6, 0.3]
               for f in t.mesh.faces)


def test_reshaping_a_terrain_keeps_its_platforms_live():
    scene, history, t = _hill()
    history.execute(tp.AddPlatformCommand(t, [(2, 2), (4, 2), (4, 4),
                                              (2, 4)], 3.0, 50.0))
    history.execute(to.ReshapeTerrainCommand(
        t, [(0, 0), (14, 0), (14, 14), (0, 14)]))
    assert tp.has_base(t)                                # not settled
    assert _z(t.mesh, 2, 2) == pytest.approx(3.0)        # the platform
    assert _z(t.mesh, 3, 3) is None                      # its hole
    assert _area(t.mesh) == pytest.approx(196.0 - 4.0)
    p = tp.platforms_of(t)[0]
    history.execute(tp.EditPlatformCommand(p, [(2, 2), (4, 2), (4, 4),
                                               (2, 4)], 1.0, [50] * 4))
    assert tp.has_base(t) and _z(t.mesh, 2, 2) == pytest.approx(1.0)


# ---- Terrain from Scratch with a face selected -------------------------------

class _Vp:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.flashes = []
        self.camera = None

    def update(self):
        pass

    def flash_status(self, text, *_a):
        self.flashes.append(text)

    def refresh_status_hint(self):
        pass


def test_the_tool_fills_the_selected_face_and_lays_it_again():
    from tools.terrain import TerrainGridTool
    scene = Scene()
    face = scene.mesh.add_face([QVector3D(x, y, 1.5) for x, y in L_SHAPE])
    scene.select([face])
    vp = _Vp(scene)
    tool = TerrainGridTool()
    tool.cell, tool.relief = 1.0, 0.0
    tool.on_activate(vp)
    assert len(scene.groups) == 1 and vp.flashes
    g = scene.groups[0]
    assert grid_shown(g) and sorted(to.outline(g)) == sorted(to.tidy(L_SHAPE))
    assert _area(g.mesh) == pytest.approx(64.0)
    assert {round(v.position.z(), 6) for v in g.mesh.vertices} == {1.5}
    assert face in scene.mesh.faces               # the shape stays
    n = len(g.mesh.faces)
    assert tool.on_value(vp, 2.0)                        # coarser
    assert len(scene.groups) == 1
    g2 = scene.groups[0]
    assert len(g2.mesh.faces) < n and to.cell_of(g2) == pytest.approx(2.0)
    vp.history.undo()
    assert scene.groups == [] and scene.mesh.faces == [face]


def test_a_closed_run_of_edges_is_a_shape_too():
    scene = Scene()
    pts = [QVector3D(0, 0, 0), QVector3D(6, 0, 0), QVector3D(3, 5, 0)]
    edges = [scene.mesh.add_edge(pts[k], pts[(k + 1) % 3])
             for k in range(3)]
    scene.select(edges)
    got = to.selected_outline(scene)
    assert got is not None and len(got[0]) == 3
    scene.select(edges[:2])
    assert to.selected_outline(scene) is None


def test_the_rectangle_records_its_outline():
    from tools.terrain import TerrainGridTool
    scene = Scene()
    vp = _Vp(scene)
    tool = TerrainGridTool()
    tool.cell, tool.relief = 1.0, 0.0
    tool.on_activate(vp)
    for x, y in ((0, 0), (8, 5)):
        tool.on_click(ToolContext(viewport=vp, world=QVector3D(x, y, 0),
                                  screen=QPointF(x, y),
                                  modifiers=Qt.NoModifier,
                                  snap=SimpleNamespace(kind="none")))
    g = scene.groups[0]
    assert sorted(to.outline(g)) == [(0, 0), (0, 5), (8, 0), (8, 5)]


# ---- The handles -------------------------------------------------------------

class _PlanVp(_Vp):
    """Straight down: 10 px a metre, y down the screen."""

    def __init__(self, scene):
        super().__init__(scene)

    def _world_to_pixel(self, p):
        return (p.x() * 10.0, -p.y() * 10.0)

    def _pixel_to_ray(self, sx, sy):
        return QVector3D(sx / 10.0, -sy / 10.0, 100.0), QVector3D(0, 0, -1)


def test_dragging_a_corner_and_adding_one_reshapes_the_terrain():
    from tools import terrain_outline as ho
    scene, history, t = _hill()
    scene.select([t])
    vp = _PlanVp(scene)
    vp.history = history
    assert ho.selected_terrain(vp) is t
    poly = to.outline(t)
    assert ho.pick(vp, t, poly, 100, -100) == ("corner", poly.index((10, 10)))
    d = ho.Drag(vp, t, "corner", poly.index((10, 10)), 100, -100)
    d.hover(vp, 140, -100)                               # 4 m to the right
    history.execute(d.command())
    assert (14.0, 10.0) in [(round(x, 6), round(y, 6))
                            for x, y in to.outline(t)]
    assert _z(t.mesh, 5, 5) == pytest.approx(2.0)
    poly = to.outline(t)
    side = next(k for k in range(len(poly))
                if poly[k][1] == 0 and poly[(k + 1) % len(poly)][1] == 0)
    d = ho.Drag(vp, t, "add", side, 50, 0)               # mid bottom side
    d.hover(vp, 50, 30)                                  # 3 m down
    history.execute(d.command())
    assert len(to.outline(t)) == 5


def test_no_outline_handles_on_a_plain_group_or_an_open_terrain():
    from core.group import Group
    from core.mesh import Mesh
    from tools import terrain_outline as ho
    scene, history, t = _hill()
    box = Mesh()
    box.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                  QVector3D(1, 1, 0), QVector3D(0, 1, 0)])
    g = Group(box, "Box")
    scene.groups.append(g)
    vp = _PlanVp(scene)
    scene.select([g])
    assert ho.selected_terrain(vp) is None
    scene.select([t])
    assert ho.selected_terrain(vp) is t
    scene.begin_group_edit(t)
    try:
        assert ho.selected_terrain(vp) is None
    finally:
        scene.end_group_edit()


def _imported_surface():
    """An open, triangulated surface with soft edges: what an import of a
    terrain-like surface looks like, with no terrain mark."""
    from core.group import Group
    from core.terrain_mesh import grid_applies
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(10, 6, 0), 1.0))
    g = Group(t.mesh, "Imported surface")
    assert grid_applies(g) and to.outline(g) is not None
    return g


def test_an_unmarked_open_surface_with_soft_edges_has_no_outline_handles():
    # #1754 review: dragging its rim laid an imported surface again as a
    # terrain grid. Only a group marked as a terrain offers the handles.
    from core.terrain_mesh import set_grid_shown
    from tools import terrain_outline as ho
    scene = Scene()
    g = _imported_surface()
    scene.groups.append(g)
    scene.select([g])
    vp = _PlanVp(scene)
    assert ho.selected_terrain(vp) is None
    set_grid_shown(g, False)            # «Show Grid» marks it a terrain
    scene.version += 1
    assert ho.selected_terrain(vp) is g


def test_the_hover_does_not_walk_the_mesh(monkeypatch):
    # #1754 review: Select asks on every hover and every paint; with a
    # large imported mesh selected that was a walk over every face.
    import core.terrain_mesh as tm
    from tools import terrain_outline as ho

    def walk(*_a, **_k):
        raise AssertionError("walked the mesh on a hover")
    g = _imported_surface()
    monkeypatch.setattr(tm, "grid_applies", walk)
    scene = Scene()
    scene.groups.append(g)
    scene.select([g])
    vp = _PlanVp(scene)
    assert ho.selected_terrain(vp) is None
    # A terrain: worked out once, then kept while nothing changes.
    scene2, _history, t = _hill()
    scene2.select([t])
    vp2 = _PlanVp(scene2)
    calls = []
    real = to.outline
    monkeypatch.setattr(to, "outline",
                        lambda g: calls.append(g) or real(g))
    for _ in range(20):
        assert ho.selected_terrain(vp2) is t
    assert len(calls) == 1
    scene2.version += 1                         # anything changed: again
    assert ho.selected_terrain(vp2) is t
    assert len(calls) == 2


def test_the_outline_follows_a_moved_terrain():
    """Move walks a plain group's vertices: the outline goes with them
    (it used to stay behind, its handles apart from the ground)."""
    scene, history, t = _hill()
    for v in list(t.mesh.vertices):
        p = v.position
        t.mesh.place_vertex(v, QVector3D(p.x() + 30.0, p.y() - 5.0, p.z()))
    assert sorted(to.outline(t)) == [(30, -5), (30, 5), (40, -5), (40, 5)]


class _KeyVp(_PlanVp):
    def __init__(self, scene, history):
        super().__init__(scene)
        self.history = history

    def set_hover(self, *_a):
        pass


def _hover(tool, vp, x, y):
    tool.on_hover(ToolContext(viewport=vp, world=QVector3D(),
                              screen=QPointF(x, y), modifiers=Qt.NoModifier,
                              snap=SimpleNamespace(kind="none")))


def test_delete_over_a_corner_takes_it_away():
    from tools.select import SelectTool
    scene, history, t = _hill()
    history.execute(to.ReshapeTerrainCommand(
        t, [(0, 0), (10, 0), (12, 5), (10, 10), (0, 10)]))
    scene.select([t])
    vp = _KeyVp(scene, history)
    tool = SelectTool()
    _hover(tool, vp, 120, -50)                       # over (12, 5)
    assert tool.claims_key(Qt.Key_Delete, Qt.NoModifier)
    assert tool.on_key(vp, Qt.Key_Delete, Qt.NoModifier)
    assert sorted(to.outline(t)) == [(0, 0), (0, 10), (10, 0), (10, 10)]
    assert t in scene.groups and next(iter(scene.selection)) is t
    tool._outline_hover = None                      # over nothing
    assert not tool.claims_key(Qt.Key_Delete, Qt.NoModifier)


def test_delete_over_a_platform_corner_and_three_stay():
    from tools.select import SelectTool
    scene, history, t = _hill()
    history.execute(tp.AddPlatformCommand(
        t, [(2, 2), (6, 2), (7, 4), (6, 6), (2, 6)], 1.0, 50.0))
    p = tp.platforms_of(t)[0]
    scene.begin_group_edit(t)
    try:
        scene.select([p])
        vp = _KeyVp(scene, history)
        tool = SelectTool()
        _hover(tool, vp, 70, -40)                    # over (7, 4)
        assert tool.on_key(vp, Qt.Key_Backspace, Qt.NoModifier)
        pts, _h, sl = tp.describe(p)
        assert len(pts) == 4 and len(sl) == 4
        tri = [(2, 2), (6, 2), (2, 6)]
        history.execute(tp.EditPlatformCommand(p, tri, 1.0, [50] * 3))
        scene.select([p])
        _hover(tool, vp, 20, -20)                    # over (2, 2)
        assert tool.on_key(vp, Qt.Key_Delete, Qt.NoModifier)
        assert len(tp.describe(p)[0]) == 3           # three stay
    finally:
        scene.end_group_edit()


def test_right_click_on_a_corner_offers_delete_corner():
    from tools.select import SelectTool
    scene, history, t = _hill()
    history.execute(to.ReshapeTerrainCommand(
        t, [(0, 0), (10, 0), (12, 5), (10, 10), (0, 10)]))
    scene.select([t])
    vp = _KeyVp(scene, history)
    tool = SelectTool()
    assert not tool.context_menu(vp, None)           # no corner: usual menu
    _hover(tool, vp, 120, -50)                       # over (12, 5)
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    menu = tool._corner_menu(vp)
    [act] = menu.actions()
    from core.i18n import tr
    assert act.text() == tr("Delete Corner")
    act.trigger()
    assert sorted(to.outline(t)) == [(0, 0), (0, 10), (10, 0), (10, 10)]
