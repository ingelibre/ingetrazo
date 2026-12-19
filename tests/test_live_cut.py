# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Live cuts (core/live_cut.py): a hidden solid carves a hole that follows it."""
from __future__ import annotations
from tests.menu_flat import flat

import math

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import live_cut, solids
from core.group import Group, copy_group, world_mesh
from core.history import Command, History
from core.mesh import Mesh
from core.scene import Scene

pytest.importorskip("manifold3d")

RED, BLUE = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]
WALL = 4.0 * 0.2 * 3.0          # 2.4 m³
HOLE = 1.0 * 0.2 * 1.0          # what the door takes out of it


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _box(x0, y0, z0, x1, y1, z1, color, name):
    m = Mesh()
    P = V
    for pts in (
        [P(x0, y0, z0), P(x0, y1, z0), P(x1, y1, z0), P(x1, y0, z0)],
        [P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)],
        [P(x0, y0, z0), P(x1, y0, z0), P(x1, y0, z1), P(x0, y0, z1)],
        [P(x1, y0, z0), P(x1, y1, z0), P(x1, y1, z1), P(x1, y0, z1)],
        [P(x1, y1, z0), P(x0, y1, z0), P(x0, y1, z1), P(x1, y1, z1)],
        [P(x0, y1, z0), P(x0, y0, z0), P(x0, y0, z1), P(x0, y1, z1)],
    ):
        m.add_face(pts).attrs["color"] = list(color)
    return Group(m, name=name)


@pytest.fixture
def model():
    """A wall 4 × 0.2 × 3 and a box 1 wide and 1 tall that goes through it."""
    scene = Scene()
    wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
    door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
    scene.groups.extend([wall, door])
    return scene, History(scene), wall, door


def _cut(scene, history, door, wall):
    cmd = live_cut.LiveCutCommand(door, wall)
    cmd.prepare()
    history.execute(cmd)
    assert history.last_error is None


def _move(group, x=0.0, y=0.0, z=0.0):
    m = QMatrix4x4()
    m.translate(x, y, z)
    group.xform = m * group.xform


class _Moved(Command):
    """Any tool's move: a matrix changes, and undo puts it back."""

    def __init__(self, group, **delta) -> None:
        self.group, self.delta, self.before = group, delta, None

    def do(self, scene) -> None:
        self.before = QMatrix4x4(self.group.xform)
        _move(self.group, **self.delta)
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.xform = self.before
        scene.version += 1


def _volume(group):
    return solids.solid_volume(group)


def _center(group):
    pts = [p for f in world_mesh(group).faces for p in f.vertices]
    return sum(p.x() for p in pts) / len(pts)


def test_the_cut_makes_a_hole_and_hides_the_cutter(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    assert door.hidden and not scene.entity_visible(door)
    assert door in scene.groups
    assert scene.selection == {wall}


def test_moving_the_cutter_moves_the_hole(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    before = wall.mesh
    history.execute(_Moved(door, x=1.5))
    assert wall.mesh is not before
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    xs = {round(p.x(), 3) for f in wall.mesh.faces for p in f.vertices}
    assert 2.5 in xs and 3.5 in xs and 1.0 not in xs


def test_scaling_the_cutter_resizes_the_hole(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    m = QMatrix4x4()
    m.translate(1, 0, 1)
    m.scale(2.0, 1.0, 1.0)
    m.translate(-1, 0, -1)
    door.xform = m * door.xform
    live_cut.sync(scene)
    assert _volume(wall) == pytest.approx(WALL - 2 * HOLE)


def test_moving_the_cutter_off_the_object_closes_the_hole(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    history.execute(_Moved(door, x=50))
    assert _volume(wall) == pytest.approx(WALL)


def test_undo_and_redo_of_a_cutter_move(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    history.execute(_Moved(door, z=1.0))        # to the very top: a notch
    notch = _volume(wall)
    history.undo()
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    xs = {round(p.z(), 3) for f in wall.mesh.faces for p in f.vertices}
    assert 1.0 in xs and 2.0 in xs
    history.redo()
    assert _volume(wall) == pytest.approx(notch)


def test_undo_of_the_cut_gives_everything_back(model):
    scene, history, wall, door = model
    mesh = wall.mesh
    _cut(scene, history, door, wall)
    history.undo()
    assert wall.mesh is mesh
    assert live_cut.cut_of(wall) is None and live_cut.cutter_info(door) is None
    assert not door.hidden and _volume(wall) == pytest.approx(WALL)
    history.redo()
    assert _volume(wall) == pytest.approx(WALL - HOLE) and door.hidden


def test_moving_the_target_takes_the_cutter_along(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    x = _center(door)
    mesh = wall.mesh
    history.execute(_Moved(wall, x=10))
    assert _center(door) == pytest.approx(x + 10)
    assert wall.mesh is mesh                    # nothing had to be recomputed
    history.undo()
    assert _center(door) == pytest.approx(x)


def test_moving_both_together_does_not_move_the_cutter_twice(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    x = _center(door)
    _move(wall, x=10)
    _move(door, x=10)
    live_cut.sync(scene)
    assert _center(door) == pytest.approx(x + 10)
    assert _volume(wall) == pytest.approx(WALL - HOLE)


def test_a_hole_keeps_the_target_colour(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    assert {tuple(f.attrs.get("color", ())) for f in wall.mesh.faces} \
        == {tuple(RED)}


def test_two_cutters_make_two_holes(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    other = _box(2.5, -1, 1, 3.5, 1, 2, BLUE, "other")
    scene.groups.append(other)
    _cut(scene, history, other, wall)
    assert _volume(wall) == pytest.approx(WALL - 2 * HOLE)
    history.execute(_Moved(door, x=50))
    assert _volume(wall) == pytest.approx(WALL - HOLE)


def test_a_cutter_that_is_deleted_closes_its_hole_and_undo_reopens_it(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)

    class _Delete(Command):
        def do(self, sc):
            sc.groups.remove(door)
            sc.version += 1

        def undo(self, sc):
            sc.groups.append(door)
            sc.version += 1

    history.execute(_Delete())
    assert _volume(wall) == pytest.approx(WALL)
    history.undo()
    assert _volume(wall) == pytest.approx(WALL - HOLE)


def test_erasing_the_object_shows_its_piece_again_and_undo_hides_it(model):
    # #1773 review: the piece of a live boolean whose object was erased
    # stayed hidden for good, marked as acting on nothing.
    from core.history import DeleteGroupCommand
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    assert door.hidden
    assert history.execute(DeleteGroupCommand(wall))
    assert not door.hidden
    assert live_cut.cutter_info(door) is None
    # One undo step: the object comes back with its hidden piece and hole.
    history.undo()
    assert wall in scene.groups and door.hidden
    assert live_cut.target_of(scene, door) is wall
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    history.redo()
    assert wall not in scene.groups
    assert not door.hidden and live_cut.cutter_info(door) is None
    history.undo()
    assert door.hidden and _volume(wall) == pytest.approx(WALL - HOLE)


def test_exploding_the_object_shows_its_piece_again(model):
    from core.history import ExplodeGroupCommand
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    assert history.execute(ExplodeGroupCommand(wall))
    assert not door.hidden and live_cut.cutter_info(door) is None
    history.undo()
    assert door.hidden and live_cut.target_of(scene, door) is wall


def test_erasing_the_group_that_holds_the_object_shows_the_piece(model):
    from core.history import DeleteGroupCommand
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    scene.groups.remove(wall)
    holder = Group(Mesh(), name="holder")
    holder.children.append(wall)
    scene.groups.append(holder)
    assert history.execute(DeleteGroupCommand(holder))
    assert not door.hidden and live_cut.cutter_info(door) is None
    history.undo()
    assert door.hidden and live_cut.target_of(scene, door) is wall


def test_a_broken_cutter_leaves_the_last_good_hole_and_says_so(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    door.mesh.remove_face(door.mesh.faces[0])   # no longer closed
    _move(door, x=0.5)
    live_cut.sync(scene)
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    assert live_cut.cut_of(wall)["error"] == "not a solid"


def test_a_cutter_that_swallows_the_object_keeps_the_last_hole(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    m = QMatrix4x4()
    m.scale(100.0)
    m.translate(-1.5, 0, -1.5)
    door.xform = m * door.xform
    live_cut.sync(scene)
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    assert live_cut.cut_of(wall)["error"] == "empty"


# ---- Editing ---------------------------------------------------------------

def test_editing_the_target_opens_its_base_and_the_hole_comes_back(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    scene.begin_group_edit(wall)
    assert len(scene.mesh.faces) == 6           # the whole wall, no hole
    for v in {v for f in scene.mesh.faces for v in f.loop}:
        if v.position.x() > 3.9:                # 1 m longer
            v.position = QVector3D(5.0, v.position.y(), v.position.z())
    scene.end_group_edit()
    assert _volume(wall) == pytest.approx(5 * 0.2 * 3 - HOLE)


def test_opening_the_target_and_changing_nothing_keeps_the_hole(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    scene.begin_group_edit(wall)
    scene.end_group_edit()
    assert _volume(wall) == pytest.approx(WALL - HOLE)


def test_a_cutter_shows_only_while_it_is_open(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    scene.begin_group_edit(door)
    assert not door.hidden
    scene.end_group_edit()
    assert door.hidden


# ---- Apply, remove, copy ---------------------------------------------------

def test_apply_keeps_the_hole_and_drops_the_cutter(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    history.execute(live_cut.ApplyCutCommand(wall))
    assert door not in scene.groups and live_cut.cut_of(wall) is None
    assert _volume(wall) == pytest.approx(WALL - HOLE)
    history.undo()
    assert door in scene.groups and live_cut.cut_of(wall) is not None
    history.execute(_Moved(door, x=1.0))
    xs = {round(p.x(), 3) for f in wall.mesh.faces for p in f.vertices}
    assert 3.0 in xs and 1.0 not in xs


def test_remove_gives_back_both_objects_and_undo_the_cut(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    history.execute(live_cut.RemoveCutCommand(wall))
    assert _volume(wall) == pytest.approx(WALL)
    assert not door.hidden and live_cut.cutter_info(door) is None
    history.undo()
    assert door.hidden and _volume(wall) == pytest.approx(WALL - HOLE)


def test_a_copy_of_the_target_is_plain_geometry(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    copy = copy_group(wall, V(0, 5, 0))
    scene.groups.append(copy)
    live_cut.sync(scene)
    assert live_cut.cut_of(copy) is None
    assert _volume(copy) == pytest.approx(WALL - HOLE)
    x = _center(door)
    history.execute(_Moved(copy, x=7))
    assert _center(door) == pytest.approx(x)


def test_a_copy_of_a_cutter_is_an_ordinary_object(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    copy = copy_group(door, V(0, 0, 0))
    scene.groups.append(copy)
    live_cut.sync(scene)
    assert live_cut.cutter_info(copy) is None and not copy.hidden
    assert _volume(wall) == pytest.approx(WALL - HOLE)


def test_a_cutter_cannot_cut_nor_a_target_be_used_as_cutter(model):
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    other = _box(0, 0, 0, 1, 1, 1, BLUE, "other")
    scene.groups.append(other)
    with pytest.raises(solids.SolidError):
        live_cut.LiveCutCommand(wall, other).prepare()
    with pytest.raises(solids.SolidError):
        live_cut.LiveCutCommand(other, door).prepare()


# ---- The right-click -------------------------------------------------------

def test_the_right_click_offers_the_cut_and_edit_shows_the_cutter(monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QMenu

    import views.main_window as mw

    if QApplication.instance() is None:
        QApplication([])
    opened = []

    class _Menu(QMenu):
        def exec(self, *a, **k):        # noqa: A003
            opened.append(self)

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win = mw.MainWindow()
    try:
        vp = win.viewport
        scene = vp.scene
        wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        plain = _box(0, 5, 0, 1, 6, 1, RED, "plain")
        scene.groups.extend([wall, door, plain])
        _cut(scene, vp.history, door, wall)

        scene.selection = {plain}
        win.show_viewport_context_menu(QPoint(0, 0))
        assert "Apply Live Boolean" not in [a.text() for a in flat(opened[-1])]

        scene.selection = {wall}
        win.show_viewport_context_menu(QPoint(0, 0))
        actions = {a.text(): a for a in flat(opened[-1])}
        assert {"Live Pieces", "Apply Live Boolean",
                "Remove Live Boolean"} <= set(actions)
        (entry,) = actions["Live Pieces"].menu().actions()
        assert entry.text() == "door — Subtract"
        acts = {a.text(): a for a in entry.menu().actions()}
        assert {"Edit Piece", "Live Operation",
                "Take Out of the Live Boolean"} <= set(acts)
        acts["Edit Piece"].trigger()
        assert scene.edit_group is door and not door.hidden
        win.viewport.end_group_edit()
        assert door.hidden
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


# ---- The file --------------------------------------------------------------

def test_a_saved_cut_comes_back_alive(model, tmp_path):
    from formats.igz import load_into, save_scene
    scene, history, wall, door = model
    _cut(scene, history, door, wall)
    history.execute(_Moved(wall, x=3))
    path = tmp_path / "corte.igz"
    save_scene(scene, path)

    back = Scene()
    load_into(back, path)
    wall2 = next(g for g in back.groups if g.name == "wall")
    door2 = next(g for g in back.groups if g.name == "door")
    assert door2.hidden and _volume(wall2) == pytest.approx(WALL - HOLE)
    hist2 = History(back)
    sig = live_cut.cut_of(wall2)["result_sig"]
    assert not live_cut.sync(back)              # loaded as it was saved
    assert live_cut.cut_of(wall2)["result_sig"] == sig

    # …and the uncut wall travelled with it: moving off closes the hole.
    hist2.execute(_Moved(door2, x=50))
    assert _volume(wall2) == pytest.approx(WALL)
    hist2.undo()
    assert _volume(wall2) == pytest.approx(WALL - HOLE)


def test_a_texture_of_the_uncut_object_survives_the_file(model, tmp_path):
    """The base is in ``ext``, not in a mesh block: its images must go in the
    file too, or the hole recomputed after opening loses the wood."""
    from pathlib import Path

    from PySide6.QtGui import QImage

    from formats.igz import load_into, save_scene
    scene, history, wall, door = model
    png = tmp_path / "wood.png"
    img = QImage(4, 4, QImage.Format_RGB32)
    img.fill(0x8B5A2B)
    img.save(str(png))
    for f in wall.mesh.faces:
        f.attrs["texture"] = {"path": str(png), "sw": 1.0, "sh": 1.0,
                              "base": str(png)}
    _cut(scene, history, door, wall)
    save_scene(scene, tmp_path / "a.igz")
    assert "path" in cut_texture(wall)          # the live base is left alone
    png.unlink()

    back = Scene()
    load_into(back, tmp_path / "a.igz")
    wall2 = next(g for g in back.groups if g.name == "wall")
    door2 = next(g for g in back.groups if g.name == "door")
    History(back).execute(_Moved(door2, x=1.0))
    assert _volume(wall2) == pytest.approx(WALL - HOLE)
    paths = {f.attrs["texture"]["path"] for f in wall2.mesh.faces
             if "texture" in f.attrs}
    assert paths and all(Path(p).is_file() for p in paths)


def cut_texture(group):
    return live_cut.cut_of(group)["base"]["faces"][0]["texture"]


def test_a_group_with_no_cut_pays_nothing(model):
    scene, history, wall, door = model
    mesh = wall.mesh
    version = scene.version
    assert not live_cut.sync(scene)
    assert wall.mesh is mesh and scene.version == version
    assert math.isclose(_volume(wall), WALL, rel_tol=1e-6)


# ---- The tool --------------------------------------------------------------

def _tool_window():
    from PySide6.QtWidgets import QApplication

    import views.main_window as mw
    if QApplication.instance() is None:
        QApplication([])
    win = mw.MainWindow()
    scene = win.viewport.scene
    wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
    scene.groups.append(wall)
    return win, win.viewport, wall


def _ctx(vp, p):
    from PySide6.QtCore import QPointF, Qt
    from tools.base import ToolContext
    return ToolContext(viewport=vp, world=p, screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=None)


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_the_tool_sits_on_the_live_booleans_toolbar():
    win, _vp, _wall = _tool_window()
    try:
        acts = win.toolbars["live"].actions()
        assert win._tool_actions["solid_live_cut"] in acts
        assert win._tool_actions["solid_live_cut"] not in \
            win.toolbars["solids"].actions()
    finally:
        _close(win)


def test_a_rectangle_drawn_on_a_face_opens_a_hole_through(monkeypatch):
    win, vp, wall = _tool_window()
    try:
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        vp._last_work_plane = (V(0, 0, 0), V(0, -1, 0))   # the front face
        win._activate_tool("live_opening")
        tool = vp.active_tool
        assert vp.scene.show_hidden_objects                # ghosts on
        tool.on_click(_ctx(vp, V(1, 0, 1)))
        tool.on_hover(_ctx(vp, V(2.5, 0, 2)))
        tool.on_click(_ctx(vp, V(2.5, 0, 2)))
        assert vp.history.last_error is None
        cutters = live_cut.cutters_of(vp.scene, wall)
        assert len(cutters) == 1 and cutters[0].hidden
        assert _volume(wall) == pytest.approx(WALL - 1.5 * 1.0 * 0.2)
        # One undo takes the hole and its cutter away together.
        vp.history.undo()
        assert _volume(wall) == pytest.approx(WALL)
        assert cutters[0] not in vp.scene.groups
    finally:
        _close(win)


def test_typed_size_makes_the_opening(monkeypatch):
    win, vp, wall = _tool_window()
    try:
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        vp._last_work_plane = (V(0, 0.2, 0), V(0, 1, 0))  # the back face
        win._activate_tool("live_opening")
        tool = vp.active_tool
        tool.on_click(_ctx(vp, V(1, 0.2, 1)))
        tool.on_hover(_ctx(vp, V(1.5, 0.2, 1.5)))
        assert tool.on_value(vp, (0.8, 1.2))
        assert _volume(wall) == pytest.approx(WALL - 0.8 * 1.2 * 0.2)
    finally:
        _close(win)


@pytest.mark.parametrize("key", ["live_opening", "solid_live_cut"])
def test_clicking_a_ghost_opens_the_cutter_and_keeps_it_shown(monkeypatch,
                                                             key):
    win, vp, wall = _tool_window()
    try:
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        vp.scene.groups.append(door)
        _cut(vp.scene, vp.history, door, wall)
        vp.scene.selection.clear()
        monkeypatch.setattr(vp, "pick_group", lambda x, y: door)
        win._activate_tool(key)
        vp.active_tool.on_click(_ctx(vp, V(1.5, -1, 1.5)))
        assert vp.scene.edit_group is door and not door.hidden
        assert vp.active_tool is win._tools["select"]
        assert vp.scene.show_hidden_objects
        vp.end_group_edit()
        assert door.hidden
    finally:
        _close(win)


@pytest.mark.parametrize("key", ["live_opening", "solid_live_cut"])
def test_leaving_the_tool_hides_the_ghosts_again(key):
    win, vp, _wall = _tool_window()
    try:
        win._activate_tool(key)
        assert vp.scene.show_hidden_objects
        win._activate_tool("select")
        assert not vp.scene.show_hidden_objects
    finally:
        _close(win)


def test_a_click_on_nothing_or_a_non_solid_starts_nothing(monkeypatch):
    win, vp, _wall = _tool_window()
    try:
        monkeypatch.setattr(vp, "pick_group", lambda x, y: None)
        win._activate_tool("live_opening")
        vp.active_tool.on_click(_ctx(vp, V(9, 9, 0)))
        assert vp.active_tool.start_point is None
    finally:
        _close(win)


def test_live_cut_takes_any_solid_with_two_clicks_like_subtract(monkeypatch):
    """A piece of any shape: a cylinder through the wall cuts a round hole,
    and the cylinder stays, hidden and still cutting."""
    win, vp, wall = _tool_window()
    try:
        import math as _m
        m = Mesh()
        ring = [(2 + 0.5 * _m.cos(2 * _m.pi * i / 24),
                 1.5 + 0.5 * _m.sin(2 * _m.pi * i / 24)) for i in range(24)]
        m.add_face([V(x, -1, z) for x, z in ring])
        m.add_face([V(x, 1, z) for x, z in reversed(ring)])
        for i in range(24):
            (ax, az), (bx, bz) = ring[i], ring[(i + 1) % 24]
            m.add_face([V(ax, -1, az), V(ax, 1, az), V(bx, 1, bz),
                        V(bx, -1, bz)])
        post = Group(m, name="post")
        vp.scene.groups.append(post)
        assert solids.is_solid(post)
        win._activate_tool("solid_live_cut")
        tool = vp.active_tool
        monkeypatch.setattr(vp, "pick_group", lambda x, y: post)
        tool.on_click(_ctx(vp, V(2, -1, 1.5)))
        assert tool.first is post
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        tool.on_click(_ctx(vp, V(0.5, 0, 0.5)))
        assert post.hidden and post in vp.scene.groups
        assert live_cut.cutters_of(vp.scene, wall) == [post]
        area = 24 * 0.5 * 0.25 * _m.sin(2 * _m.pi / 24)
        assert _volume(wall) == pytest.approx(WALL - area * 0.2, rel=1e-4)
    finally:
        _close(win)


def test_the_opening_box_goes_through_whichever_way_the_face_looks():
    from tools.live_cut_tool import opening_box
    wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
    corners = [V(1, 0, 1), V(2, 0, 1), V(2, 0, 2), V(1, 0, 2)]
    for n in (V(0, -1, 0), V(0, 1, 0)):
        box = Group(opening_box(wall, corners, n), name="b")
        assert solids.is_solid(box)
        ys = [p.y() for f in box.mesh.faces for p in f.vertices]
        assert min(ys) < 0 and max(ys) > 0.2


# ---- The ghosts go off by themselves ----------------------------------------

def _changed(win):
    win.viewport.scene.version += 1
    win._on_scene_version_changed(win.viewport.scene.version)


def test_ghosts_go_off_once_the_cutter_is_let_go(monkeypatch):
    win, vp, wall = _tool_window()
    try:
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        vp.scene.groups.append(door)
        _cut(vp.scene, vp.history, door, wall)
        vp.scene.selection.clear()
        monkeypatch.setattr(vp, "pick_group", lambda x, y: door)
        win._activate_tool("live_opening")
        vp.active_tool.on_click(_ctx(vp, V(1.5, -1, 1.5)))   # the ghost
        _changed(win)
        assert vp.scene.show_hidden_objects                  # being worked on
        vp.end_group_edit()                                  # Esc
        _changed(win)
        assert not vp.scene.show_hidden_objects
        assert not win._act_hidden_objects.isChecked()
    finally:
        _close(win)


def test_ghosts_stay_while_the_cutter_is_open_and_go_after(monkeypatch):
    win, vp, wall = _tool_window()
    try:
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        vp.scene.groups.append(door)
        _cut(vp.scene, vp.history, door, wall)
        monkeypatch.setattr(vp, "pick_group", lambda x, y: door)
        win._activate_tool("solid_live_cut")
        vp.active_tool.on_click(_ctx(vp, V(1.5, -1, 1.5)))  # opens it
        assert vp.scene.edit_group is door
        _changed(win)
        assert vp.scene.show_hidden_objects
        vp.end_group_edit()
        _changed(win)
        assert not vp.scene.show_hidden_objects and door.hidden
    finally:
        _close(win)


def test_ghosts_the_user_turned_on_stay_on():
    win, vp, _wall = _tool_window()
    try:
        win._act_hidden_objects.setChecked(True)
        win._activate_tool("live_opening")
        win._activate_tool("select")
        _changed(win)
        assert vp.scene.show_hidden_objects
    finally:
        _close(win)


def test_passing_ghosts_go_off_once_let_go():
    from tools.live_cut_tool import show_ghosts
    win, vp, wall = _tool_window()
    try:
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        vp.scene.groups.append(door)
        _cut(vp.scene, vp.history, door, wall)
        show_ghosts(None, vp)
        vp.scene.selection = {door}              # a piece being worked on
        _changed(win)
        assert vp.scene.show_hidden_objects
        vp.scene.selection = {wall}              # a click on the wall
        _changed(win)
        assert not vp.scene.show_hidden_objects
    finally:
        _close(win)


def test_passing_ghosts_are_not_saved_in_the_file_nor_in_scenes(tmp_path):
    from core.saved_views import SavedView
    from formats.igz import load_into, save_scene
    win, vp, wall = _tool_window()
    try:
        door = _box(1, -1, 1, 2, 1, 2, BLUE, "door")
        vp.scene.groups.append(door)
        _cut(vp.scene, vp.history, door, wall)
        from tools.live_cut_tool import show_ghosts
        show_ghosts(None, vp)
        assert vp.scene.show_hidden_objects
        save_scene(vp.scene, tmp_path / "a.igz")
        back = Scene()
        load_into(back, tmp_path / "a.igz")
        assert not back.show_hidden_objects
        view = SavedView.capture("v", vp.scene, vp.camera)
        assert not view.hidden_shown["objects"]
        # Turned on by hand, it is the user's: it is saved.
        vp.scene._live_cut_ghosts = False
        save_scene(vp.scene, tmp_path / "b.igz")
        load_into(back, tmp_path / "b.igz")
        assert back.show_hidden_objects
    finally:
        _close(win)
