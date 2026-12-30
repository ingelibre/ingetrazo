# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Live platforms (Draw ▸ Terrain ▸ Stamp Platform): a «Platform» group
nested in the terrain, slopes in percent per side, a hole under it, and
the terrain made again from its base whenever a platform changes — in
the same undo step; settled when something else edits the ground."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import terrain_platform as tp
from core.history import History
from core.scene import Scene
from core.terrain_mesh import (DeformTerrainCommand, grid_terrain,
                               terrain_group)
from tools.base import ToolContext

SQUARE = [(8.0, 8.0), (12.0, 8.0), (12.0, 12.0), (8.0, 12.0)]


def _z(mesh, x, y):
    for v in mesh.vertices:
        p = v.position
        if abs(p.x() - x) < 1e-4 and abs(p.y() - y) < 1e-4:
            return p.z()
    return None


def _setup(h=1.0, slope=50.0):
    scene = Scene()
    history = History(scene)
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(20, 20, 0), 1.0))
    scene.groups.append(t)
    assert history.execute(tp.AddPlatformCommand(t, SQUARE, h, slope))
    return scene, history, t, t.children[0]


# ---- Heights -----------------------------------------------------------------

def test_slope_heights_fill_down_and_cut_up_at_the_percent():
    import numpy as np
    poly = [(0, 0), (2, 0), (2, 2), (0, 2)]
    xs, ys = np.array([-1.0, -3.0, 1.0, 5.0]), np.array([1.0, 1.0, 1.0, 1.0])
    low = tp.slope_heights(xs, ys, [0, 0, 0, 0], poly, 1.0, [50] * 4)
    assert list(low) == pytest.approx([0.5, 0.0, 1.0, 0.0])
    high = tp.slope_heights(xs, ys, [3, 3, 3, 3], poly, 1.0, [50] * 4)
    assert list(high) == pytest.approx([1.5, 2.5, 1.0, 2.5])


def test_each_side_takes_its_own_slope():
    import numpy as np
    poly = [(0, 0), (2, 0), (2, 2), (0, 2)]       # side 3 is x = 0
    out = tp.slope_heights(np.array([-1.0, 3.0]), np.array([1.0, 1.0]),
                           [0, 0], poly, 1.0, [100, 25, 100, 50])
    assert list(out) == pytest.approx([0.5, 0.75])


# ---- Stamping a live platform ------------------------------------------------

def test_a_platform_is_a_group_in_the_terrain_and_cuts_a_hole():
    scene, history, t, p = _setup()
    assert tp.is_platform(p) and p.name
    assert not t.is_component() and not p.is_component()
    assert tp.has_base(t)
    assert _z(t.mesh, 10, 10) is None                    # the hole
    assert _z(t.mesh, 8, 8) == pytest.approx(1.0)        # the outline
    assert _z(t.mesh, 7, 10) == pytest.approx(0.5)       # 50 % slope
    assert _z(t.mesh, 5, 10) == pytest.approx(0.0)       # the ground
    pts, h, sl = tp.describe(p)
    assert h == pytest.approx(1.0) and sl == [50.0] * 4
    assert any(not e.soft for e in t.mesh.edges
               if _z(t.mesh, e.a.x(), e.a.y()) == pytest.approx(1.0)
               and _z(t.mesh, e.b.x(), e.b.y()) == pytest.approx(1.0))


def test_editing_the_platform_makes_the_terrain_again_in_one_step():
    scene, history, t, p = _setup()
    history.execute(tp.EditPlatformCommand(p, SQUARE, 2.0, [50, 50, 50, 25]))
    assert _z(t.mesh, 8, 8) == pytest.approx(2.0)
    assert _z(t.mesh, 6, 10) == pytest.approx(1.5)       # left side, 25 %
    assert _z(t.mesh, 10, 14) == pytest.approx(1.0)      # top side, 50 %
    history.undo()
    assert _z(t.mesh, 8, 8) == pytest.approx(1.0)
    assert tp.describe(p)[1] == pytest.approx(1.0)
    history.redo()
    assert _z(t.mesh, 8, 8) == pytest.approx(2.0)


def test_the_ground_never_wears_out():
    """Up, down and back: the terrain comes back to the same shape."""
    scene, history, t, p = _setup()
    first = tp.mesh_print(t.mesh)
    for h in (3.0, -2.0, 1.0):
        history.execute(tp.EditPlatformCommand(p, SQUARE, h, [50] * 4))
    assert tp.mesh_print(t.mesh) == first


def test_a_bigger_outline_and_an_added_corner():
    scene, history, t, p = _setup()
    five = [(8, 8), (12, 8), (13, 10), (12, 12), (8, 12)]
    history.execute(tp.EditPlatformCommand(p, five, 1.0, [50] * 5))
    assert len(tp.describe(p)[0]) == 5
    assert _z(t.mesh, 13, 10) == pytest.approx(1.0)


def test_erasing_the_platform_gives_the_ground_back():
    scene, history, t, p = _setup()
    from core.history import Command

    class _Erase(Command):
        def do(self, sc):
            t.children.remove(p)
            sc.version += 1

        def undo(self, sc):
            t.children.append(p)
            sc.version += 1
    history.execute(_Erase())
    assert _z(t.mesh, 10, 10) == pytest.approx(0.0)      # no hole any more
    history.undo()
    assert _z(t.mesh, 10, 10) is None


def test_deforming_the_terrain_settles_its_platforms():
    scene, history, t, p = _setup()
    notes = []
    history.on_notice = notes.append
    history.execute(DeformTerrainCommand(t.mesh, QVector3D(2, 2, 0), 1.5,
                                         1.0, t.xform))
    assert not tp.has_base(t) and notes
    assert _z(t.mesh, 2, 2) == pytest.approx(1.0)        # the push stays
    history.undo()
    assert tp.has_base(t)


def test_a_live_terrain_survives_a_save(tmp_path):
    from formats.igz import load_into, save_scene
    scene, history, t, p = _setup()
    t.name = "T"
    path = tmp_path / "plataforma.igz"
    save_scene(scene, path)
    again = Scene()
    load_into(again, path)
    t2 = next(g for g in again.groups if g.name == "T")
    assert tp.has_base(t2) and len(tp.platforms_of(t2)) == 1
    h2 = History(again)
    p2 = tp.platforms_of(t2)[0]
    h2.execute(tp.EditPlatformCommand(p2, SQUARE, 2.5, [50] * 4))
    assert tp.has_base(t2)                     # edited, not settled
    assert _z(t2.mesh, 8, 8) == pytest.approx(2.5)
    from core import autosave
    autosave.clear(path)


def test_opening_a_moved_terrain_keeps_it_live():
    """Opening a container brings its matrix down into its mesh: the base
    goes along, so the next command does not take it for a hand edit."""
    scene, history, t, p = _setup()
    m = QMatrix4x4()
    m.translate(100.0, 0.0, 0.0)
    t.xform = m
    scene.version += 1
    scene.begin_group_edit(t)
    try:
        history.execute(tp.EditPlatformCommand(
            p, [(x + 100.0, y) for x, y in SQUARE], 1.5, [50] * 4))
        assert tp.has_base(t)
        assert _z(t.mesh, 108, 8) == pytest.approx(1.5)
    finally:
        scene.end_group_edit()


def test_loose_ground_gets_a_platform_for_good():
    scene = Scene()
    history = History(scene)
    verts, tris = grid_terrain(QVector3D(0, 0, 0), QVector3D(10, 10, 0), 1)
    for a, b, c in tris:
        scene.mesh.add_face([verts[a], verts[b], verts[c]])
    cmd = tp.StampPercentCommand(
        scene.mesh, [QVector3D(4, 4, 0), QVector3D(6, 4, 0),
                     QVector3D(6, 6, 0), QVector3D(4, 6, 0)], 1.0, 50.0)
    history.execute(cmd)
    assert cmd.result > 0
    assert _z(scene.mesh, 5, 5) == pytest.approx(1.0)    # level, no hole
    assert _z(scene.mesh, 2, 5) == pytest.approx(0.0)
    assert _z(scene.mesh, 3, 5) == pytest.approx(0.5)


# ---- The Stamp tool ----------------------------------------------------------

class _Vp:
    def __init__(self, scene, pick):
        self.scene = scene
        self.history = History(scene)
        self.flashes = []
        self._pick = pick
        self.camera = None

    def update(self):
        pass

    def flash_status(self, text, *_a):
        self.flashes.append(text)

    def refresh_status_hint(self):
        pass

    def pick_face_placement(self, x, y):
        return self._pick(x, y)


def _ctx(vp, x, y, z=0.0):
    return ToolContext(viewport=vp, world=QVector3D(x, y, z),
                       screen=QPointF(x, y), modifiers=Qt.NoModifier,
                       snap=SimpleNamespace(kind="none"))


def test_stamp_on_a_terrain_group_leaves_a_live_platform():
    from core.group import Group
    from core.mesh import Mesh
    from tools.terrain import TerrainStampTool
    scene = Scene()
    t = terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                    QVector3D(20, 20, 0), 1.0))
    shape = Mesh()
    face = shape.add_face([QVector3D(8, 8, 0), QVector3D(12, 8, 0),
                           QVector3D(12, 12, 0), QVector3D(8, 12, 0)])
    house = Group(shape, "House")
    scene.groups.extend([t, house])

    def pick(x, y):
        return (face, house) if x > 100 else (t.mesh.faces[0], t)
    vp = _Vp(scene, pick)
    tool = TerrainStampTool()
    tool.on_activate(vp)
    assert tool.on_value(vp, 50.0)                       # the slope, %
    assert "50" in tool.status_clause()
    assert not tool.on_value(vp, 0.0)
    tool.on_click(_ctx(vp, 200, 0))                      # the shape
    tool.on_click(_ctx(vp, 10, 10))                      # the ground
    assert tool.on_value(vp, 1.0)                        # the rise
    assert len(tp.platforms_of(t)) == 1
    p = tp.platforms_of(t)[0]
    assert tp.describe(p)[2] == [50.0] * 4
    assert _z(t.mesh, 7, 10) == pytest.approx(0.5)
    assert any("Platform" in f or f for f in vp.flashes)
    vp.history.undo()
    assert not tp.platforms_of(t) and not tp.has_base(t)
    assert _z(t.mesh, 10, 10) == pytest.approx(0.0)


# ---- Handles -----------------------------------------------------------------

class _PlanVp:
    """A viewport looking straight down: 10 px a metre, y down the screen."""

    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.camera = SimpleNamespace(target=QVector3D(0, 0, 0),
                                      eye=lambda: QVector3D(0, 0, 100),
                                      distance=100.0)

    def _world_to_pixel(self, p):
        return (p.x() * 10.0, -p.y() * 10.0)

    def _pixel_to_ray(self, sx, sy):
        return QVector3D(sx / 10.0, -sy / 10.0, 100.0), QVector3D(0, 0, -1)

    def _project_to_lock_line(self, start, d, x, y):
        return QVector3D(start)

    def update(self):
        pass


def test_handles_of_a_platform_and_picking_them():
    from tools import terrain_platform as hd
    scene, history, t, p = _setup()
    vp = _PlanVp(scene)
    st = hd.State(*tp.describe(p))
    kinds = [k for k, _i, _p, _l in hd.handles(vp, t, st)]
    assert kinds.count(hd.CORNER) == 4 and kinds.count(hd.ADD) == 4
    assert kinds.count(hd.SIDE) == 4 and kinds.count(hd.SLOPE) == 4
    assert kinds.count(hd.HEIGHT) == 1
    assert hd.pick(vp, t, st, 80, -80) == (hd.CORNER, 0)
    assert hd.pick(vp, t, st, 500, 500) is None


def test_dragging_a_corner_and_adding_one():
    from tools import terrain_platform as hd
    scene, history, t, p = _setup()
    vp = _PlanVp(scene)
    d = hd.Drag(vp, p, t, hd.CORNER, 1, 120, -80)
    d.hover(vp, 140, -70, QVector3D())                   # 2 m right, 1 down
    history.execute(d.command())
    assert tp.describe(p)[0][1] == pytest.approx((14.0, 7.0))
    d = hd.Drag(vp, p, t, hd.ADD, 0, 110, -75)
    history.execute(d.command())                         # a press adds it
    assert len(tp.describe(p)[0]) == 5


def test_dragging_a_side_out_and_typing_the_slope_and_rise():
    from tools import terrain_platform as hd
    scene, history, t, p = _setup()
    vp = _PlanVp(scene)
    d = hd.Drag(vp, p, t, hd.SIDE, 0, 100, -80)          # bottom side y = 8
    d.hover(vp, 100, -60, QVector3D())                   # 2 m outwards
    history.execute(d.command())
    ys = sorted({round(y, 6) for _x, y in tp.describe(p)[0]})
    assert ys == [6.0, 12.0]
    d = hd.Drag(vp, p, t, hd.SLOPE, 1, 0, 0)
    assert d.type_value(25.0) and not hd.Drag(
        vp, p, t, hd.CORNER, 0, 0, 0).type_value(3.0)
    history.execute(d.command())
    assert tp.describe(p)[2][1] == pytest.approx(25.0)
    d = hd.Drag(vp, p, t, hd.HEIGHT, 0, 100, -100)
    assert d.type_value(0.5)
    history.execute(d.command())
    assert tp.describe(p)[1] == pytest.approx(1.5)


def test_a_press_that_never_moves_changes_nothing():
    from tools import terrain_platform as hd
    scene, history, t, p = _setup()
    vp = _PlanVp(scene)
    assert hd.Drag(vp, p, t, hd.CORNER, 0, 80, -80).command() is None


def test_round_a_corner_the_slope_turns_without_a_crease():
    """Two sides of different slopes: going round their corner, the slope
    passes from one to the other a little at a time (it used to jump
    where the nearest side changed), and in front of each side it is
    that side's own."""
    import math
    import numpy as np
    poly = [(0, 0), (4, 0), (4, 4), (0, 4)]          # corner (4, 0)
    slopes = [100.0, 25.0, 100.0, 100.0]             # bottom, right…
    angles = np.linspace(-math.pi / 2, 0.0, 41)      # under it → right of it
    xs = 4.0 + 3.0 * np.cos(angles)
    ys = 3.0 * np.sin(angles)
    d, _s = tp._distances(xs, ys, poly)
    s = tp._blended_slopes(xs, ys, poly, slopes, d)
    assert s[0] == pytest.approx(100.0) and s[-1] == pytest.approx(25.0)
    assert np.all(np.diff(s) <= 1e-9)                # steadily
    assert np.max(np.abs(np.diff(s))) < 5.0          # no jump
    # In front of each side, its own slope.
    d, _s = tp._distances([2.0, 7.0], [-3.0, 2.0], poly)
    front = tp._blended_slopes([2.0, 7.0], [-3.0, 2.0], poly, slopes, d)
    assert list(front) == pytest.approx([100.0, 25.0])
    # And the ground: continuous across the corner's fan.
    zs = tp.slope_heights(xs, ys, np.zeros_like(xs), poly, 3.0, slopes)
    assert np.max(np.abs(np.diff(zs))) < 0.1
