# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Draw ▸ Terrain: a new terrain shows its grid — its soft inner edges
drawn as fine lines while the ground stays smooth (right-click ▸ Show Grid
turns it off and on) — and Deform Terrain raises the selected vertices by
the whole height, the ground round them easing off to the radius."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMatrix4x4, QVector3D

from core.group import Group, copy_group
from core.history import History
from core.mesh import Mesh
from core.scene import Scene
from core.terrain_mesh import (DeformTerrainCommand, SetTerrainGridCommand,
                               deform_offsets, deform_preview, grid_applies,
                               grid_shown, grid_terrain, selection_anchors,
                               set_grid_shown, terrain_group, terrain_mesh)
from tools.base import ToolContext
from tools.terrain import TerrainDeformTool


def _z_at(mesh, x, y):
    for v in mesh.vertices:
        p = v.position
        if abs(p.x() - x) < 1e-4 and abs(p.y() - y) < 1e-4:
            return p.z()
    raise AssertionError(f"no vertex at ({x}, {y})")


def _terrain(w=10.0, d=10.0, cell=1.0):
    return terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                       QVector3D(w, d, 0), cell))


def _edge_at(mesh, a, b):
    """The edge of ``mesh`` from plan point ``a`` to ``b``."""
    for e in mesh.edges:
        ends = {(round(e.a.x(), 4), round(e.a.y(), 4)),
                (round(e.b.x(), 4), round(e.b.y(), 4))}
        if ends == {a, b}:
            return e
    raise AssertionError(f"no edge {a}–{b}")


def _box_group():
    m = Mesh()
    p = [QVector3D(*c) for c in ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0))]
    m.add_face(p)
    return Group(m, "Box")


# ---- The grid switch ---------------------------------------------------------

def test_a_new_terrain_shows_its_grid_and_stays_smooth():
    g = _terrain()
    assert grid_shown(g) and grid_applies(g)
    inner = [e for e in g.mesh.edges if len(e.faces) == 2]
    assert inner and all(e.soft for e in inner)          # still smooth


def test_hidden_grid_still_offers_the_switch():
    g = _terrain()
    set_grid_shown(g, False)
    assert not grid_shown(g)
    assert grid_applies(g)            # known for a terrain: the menu keeps it


def test_the_switch_applies_to_soft_triangles_and_not_to_a_plain_face():
    loose = Group(terrain_mesh(*grid_terrain(QVector3D(0, 0, 0),
                                             QVector3D(4, 4, 0), 1.0)))
    assert loose.ext is None and not grid_shown(loose)
    assert grid_applies(loose)        # a terrain someone else built
    assert not grid_applies(_box_group())


def test_set_grid_keeps_the_other_ext_entries():
    g = _terrain()
    g.ext = dict(g.ext, windowizer={"w": 1})
    set_grid_shown(g, False)
    assert g.ext["windowizer"] == {"w": 1}


def test_show_grid_is_one_undo_step():
    scene = Scene()
    g, h = _terrain(), _terrain()
    scene.groups.extend([g, h])
    history = History(scene)
    history.execute(SetTerrainGridCommand([g, h], False))
    assert not grid_shown(g) and not grid_shown(h)
    history.undo()
    assert grid_shown(g) and grid_shown(h)
    history.redo()
    assert not grid_shown(g)


def test_a_copy_carries_the_grid():
    g = _terrain()
    assert grid_shown(copy_group(g))
    set_grid_shown(g, False)
    assert not grid_shown(copy_group(g))


def test_the_grid_survives_a_save(tmp_path):
    from formats.igz import load_into, save_scene
    scene = Scene()
    on, off = _terrain(), _terrain()
    on.name, off.name = "On", "Off"
    set_grid_shown(off, False)
    scene.groups.extend([on, off])
    path = tmp_path / "terrain.igz"
    save_scene(scene, path)
    again = Scene()
    load_into(again, path)
    by = {g.name: g for g in again.groups}
    assert grid_shown(by["On"])
    assert not grid_shown(by["Off"]) and grid_applies(by["Off"])
    from core import autosave
    autosave.clear(path)


# ---- Deform from the selection -----------------------------------------------

def _ridge_scene():
    """A 10 × 10 terrain in the loose geometry (as inside its open group),
    the soft edges along y = 5 from x = 3 to 7 selected."""
    scene = Scene()
    verts, tris = grid_terrain(QVector3D(0, 0, 0), QVector3D(10, 10, 0), 1.0)
    for a, b, c in tris:
        scene.mesh.add_face([verts[a], verts[b], verts[c]])
    edges = [_edge_at(scene.mesh, (x, 5.0), (x + 1, 5.0))
             for x in (3.0, 4.0, 5.0, 6.0)]
    scene.select(edges)
    return scene


def test_selection_anchors_are_the_ends_of_the_selected_edges():
    scene = _ridge_scene()
    pts = selection_anchors(scene, scene.mesh)
    assert sorted((round(p.x(), 4), round(p.y(), 4)) for p in pts) == [
        (x, 5.0) for x in (3.0, 4.0, 5.0, 6.0, 7.0)]
    # Another mesh's selection is not this one's.
    assert selection_anchors(scene, _terrain().mesh) == []


def test_selection_anchors_take_the_corners_of_a_selected_face():
    scene = Scene()
    g = _terrain(4, 4)
    scene.mesh = g.mesh
    face = g.mesh.faces[0]
    scene.select([face])
    assert len(selection_anchors(scene, g.mesh)) == 3


def test_the_selected_vertices_rise_whole_and_the_ground_eases_off():
    scene = _ridge_scene()
    anchors = selection_anchors(scene, scene.mesh)
    off = deform_offsets(scene.mesh, QVector3D(0, 0, 0), 2.0, 1.5,
                         anchors=anchors)
    rise = {(round(v.position.x(), 4), round(v.position.y(), 4)): o.z()
            for v, o in off.items()}
    for x in (3.0, 4.0, 5.0, 6.0, 7.0):
        assert rise[(x, 5.0)] == pytest.approx(1.5)      # the whole ridge
    assert 0.0 < rise[(5.0, 6.0)] < 1.5                  # its slope
    assert rise[(5.0, 6.0)] == pytest.approx(rise[(5.0, 4.0)])
    assert (5.0, 7.0) not in rise and (5.0, 3.0) not in rise   # the radius
    assert (0.0, 0.0) not in rise    # the click is not the centre any more


def test_radius_zero_moves_the_selected_vertices_alone():
    scene = _ridge_scene()
    anchors = selection_anchors(scene, scene.mesh)
    off = deform_offsets(scene.mesh, QVector3D(5, 5, 0), 0.0, -1.0,
                         anchors=anchors)
    assert len(off) == 5 and all(o.z() == pytest.approx(-1.0)
                                 for o in off.values())
    # Without a selection a radius of 0 is still nothing.
    assert deform_offsets(scene.mesh, QVector3D(5, 5, 0), 0.0, 1.0) == {}


def test_the_preview_follows_the_selection():
    scene = _ridge_scene()
    anchors = selection_anchors(scene, scene.mesh)
    lines = deform_preview(scene.mesh, QVector3D(0, 0, 0), 1.0, 2.0,
                           anchors=anchors)
    tops = [p for a, b in lines for p in (a, b)
            if abs(p.y() - 5.0) < 1e-6 and 3.0 <= p.x() <= 7.0]
    assert tops and all(p.z() == pytest.approx(2.0) for p in tops)
    assert _z_at(scene.mesh, 5, 5) == 0.0                # nothing moved


def test_deform_command_from_the_selection_survives_undo_and_redo():
    scene = _ridge_scene()
    history = History(scene)
    anchors = selection_anchors(scene, scene.mesh)
    history.execute(DeformTerrainCommand(scene.mesh, QVector3D(9, 9, 0), 1.0,
                                         1.0, None, anchors))
    assert _z_at(scene.mesh, 3, 5) == pytest.approx(1.0)
    assert _z_at(scene.mesh, 9, 9) == pytest.approx(0.0)
    history.undo()
    assert _z_at(scene.mesh, 3, 5) == pytest.approx(0.0)
    history.redo()                    # positions, not the vertex objects
    assert _z_at(scene.mesh, 7, 5) == pytest.approx(1.0)


def test_selected_vertices_through_a_group_matrix():
    g = _terrain(4, 4)
    m = QMatrix4x4()
    m.translate(100.0, 0.0, 10.0)
    scene = Scene()
    scene.mesh = g.mesh
    scene.select([_edge_at(g.mesh, (1.0, 2.0), (2.0, 2.0))])
    anchors = selection_anchors(scene, g.mesh, m)
    assert {round(p.x(), 4) for p in anchors} == {101.0, 102.0}
    off = deform_offsets(g.mesh, QVector3D(), 0.5, 2.0, m, anchors)
    assert len(off) == 2 and all(o.z() == pytest.approx(2.0)
                                 for o in off.values())


# ---- The tool ----------------------------------------------------------------

class _Vp:
    def __init__(self, scene, pick=None):
        self.scene = scene
        self.history = History(scene)
        self.flashes = []
        self._pick = pick
        self.camera = None

    def update(self):
        pass

    def flash_status(self, text, *_a):
        self.flashes.append(text)

    def pick_face_placement(self, x, y):
        return self._pick(x, y) if self._pick else (None, None)


def _ctx(vp, x, y, z=0.0):
    return ToolContext(viewport=vp, world=QVector3D(x, y, z),
                       screen=QPointF(x, y), modifiers=Qt.NoModifier,
                       snap=SimpleNamespace(kind="none"))


def test_the_tool_raises_the_selected_ridge():
    scene = _ridge_scene()
    vp = _Vp(scene, pick=lambda x, y: (scene.mesh.faces[0], None))
    tool = TerrainDeformTool()
    tool.on_activate(vp)
    assert any("5" in f for f in vp.flashes)             # 5 vertices rise
    assert "5" in tool.status_clause()
    assert tool.on_value(vp, 2.0)                        # the radius
    tool.on_click(_ctx(vp, 1, 1))     # anywhere on the ground: the start
    tool.on_hover(_ctx(vp, 1, 1, 2.0))
    lines = tool.rubber_band_lines()
    assert lines and len(lines) < 200   # no ring round the click, a preview
    tool.on_click(_ctx(vp, 1, 1, 2.0))
    for x in (3, 4, 5, 6, 7):
        assert _z_at(scene.mesh, x, 5) == pytest.approx(2.0)
    assert _z_at(scene.mesh, 1, 1) == pytest.approx(0.0)
    assert 0.0 < _z_at(scene.mesh, 5, 6) < 2.0           # the slope
    vp.history.undo()
    assert _z_at(scene.mesh, 5, 5) == pytest.approx(0.0)


def test_the_tool_takes_radius_zero_only_with_a_selection():
    scene = _ridge_scene()
    vp = _Vp(scene, pick=lambda x, y: (scene.mesh.faces[0], None))
    tool = TerrainDeformTool()
    tool.on_activate(vp)
    assert tool.on_value(vp, 0.0)
    tool.on_click(_ctx(vp, 1, 1))
    assert tool.on_value(vp, 1.0)                        # the height
    assert _z_at(scene.mesh, 5, 5) == pytest.approx(1.0)
    assert _z_at(scene.mesh, 5, 6) == pytest.approx(0.0)  # no slope
    scene.clear_selection()
    tool.radius = 3.0
    assert not tool.on_value(vp, 0.0)                    # nothing selected


def test_without_a_selection_the_tool_pushes_at_the_click_as_before():
    g = _terrain()
    scene = Scene()
    scene.groups.append(g)
    vp = _Vp(scene, pick=lambda x, y: (g.mesh.faces[0], g))
    tool = TerrainDeformTool()
    tool.on_activate(vp)
    assert not vp.flashes
    tool.radius = 2.0
    tool.on_click(_ctx(vp, 5, 5))
    assert tool.on_value(vp, 1.0)
    assert _z_at(g.mesh, 5, 5) == pytest.approx(1.0)
    assert _z_at(g.mesh, 8, 8) == pytest.approx(0.0)


# ---- The height, read like Push/Pull (any view) ------------------------------

class _Cam:
    def __init__(self, eye):
        self.target = QVector3D(0, 0, 0)
        self._eye = eye
        self.distance = 20.0

    def eye(self):
        return QVector3D(self._eye)


class _ProjVp(_Vp):
    """A viewport that projects: ``plan`` looks straight down (10 px per
    metre in X and Y, height invisible); otherwise it looks from the side
    (X across, Z up the screen)."""

    def __init__(self, scene, pick, plan):
        super().__init__(scene, pick)
        self.plan = plan
        self.camera = _Cam(QVector3D(0, 0, 50) if plan
                           else QVector3D(0, -50, 0))
        self.along_calls = 0

    def _world_to_pixel(self, p):
        if self.plan:
            return (p.x() * 10.0, -p.y() * 10.0)
        return (p.x() * 10.0, -p.z() * 10.0)

    def _project_to_lock_line(self, start, d, x, y):
        self.along_calls += 1
        return QVector3D(start.x(), start.y(), -y / 10.0)


def _sctx(vp, sx, sy, world):
    return ToolContext(viewport=vp, world=world, screen=QPointF(sx, sy),
                       modifiers=Qt.NoModifier,
                       snap=SimpleNamespace(kind="none"))


def test_seen_from_above_the_height_follows_the_cursor_up_the_screen():
    """In plan the vertical is a dot: the old reading (a vertical plane
    the ray hardly meets) gave nothing usable — now 20 px up the screen
    is 2 m up, the ground's own scale there."""
    scene = _ridge_scene()
    vp = _ProjVp(scene, lambda x, y: (scene.mesh.faces[0], None), plan=True)
    tool = TerrainDeformTool()
    tool.on_activate(vp)
    tool.radius = 2.0
    tool.on_click(_sctx(vp, 50, -10, QVector3D(5, 1, 0)))
    tool.on_hover(_sctx(vp, 80, -30, QVector3D(999, 999, -7)))  # any hit
    assert tool.height() == pytest.approx(2.0)
    assert vp.along_calls == 0
    tool.on_click(_sctx(vp, 80, -30, QVector3D(999, 999, -7)))
    assert _z_at(scene.mesh, 5, 5) == pytest.approx(2.0)


def test_seen_from_the_side_the_height_slides_along_the_vertical():
    scene = _ridge_scene()
    vp = _ProjVp(scene, lambda x, y: (scene.mesh.faces[0], None), plan=False)
    tool = TerrainDeformTool()
    tool.on_activate(vp)
    tool.on_click(_sctx(vp, 50, 0, QVector3D(5, 1, 0)))
    tool.on_hover(_sctx(vp, 300, -15, QVector3D(0, 0, 0)))  # sideways too
    assert vp.along_calls >= 1
    assert tool.height() == pytest.approx(1.5)
    assert tool.hover_point.x() == pytest.approx(5.0)   # above the click


def test_the_view_from_above_still_gives_a_drag_plane():
    from tools.terrain import _vertical_plane
    vp = _ProjVp(Scene(), None, plan=True)
    plane = _vertical_plane(vp, QVector3D(1, 2, 3))
    assert plane is not None and abs(plane[1].z()) > 0.99
