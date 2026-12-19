# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Live booleans (core/live_cut.py): a hidden piece that unites with,
subtracts from or intersects an object, and the result follows it."""
from __future__ import annotations
from tests.menu_flat import flat

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import live_cut, solids
from core.group import Group, world_mesh
from core.history import Command, History
from core.mesh import Mesh
from core.scene import Scene

pytest.importorskip("manifold3d")

RED, BLUE = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]
WALL = 4.0 * 0.2 * 3.0          # the wall: 2.4 m³
SHARED = 1.0 * 0.2 * 1.0        # what the box and the wall share
BOX = 1.0 * 2.0 * 1.0           # the box alone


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
    """A wall 4 × 0.2 × 3 and a box 1 × 2 × 1 that goes through it."""
    scene = Scene()
    wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
    box = _box(1, -1, 1, 2, 1, 2, BLUE, "box")
    scene.groups.extend([wall, box])
    return scene, History(scene), wall, box


def _live(history, piece, target, op):
    cmd = live_cut.LiveCutCommand(piece, target, op=op)
    cmd.prepare()
    history.execute(cmd)
    assert history.last_error is None


def _volume(group):
    return solids.solid_volume(group)


def _colors(group):
    return {tuple(f.attrs.get("color") or ()) for f in group.mesh.faces}


class _Moved(Command):
    """Any tool's move: a matrix changes, and undo puts it back."""

    def __init__(self, group, **delta) -> None:
        self.group, self.delta, self.before = group, delta, None

    def do(self, scene) -> None:
        self.before = QMatrix4x4(self.group.xform)
        m = QMatrix4x4()
        m.translate(self.delta.get("x", 0.0), self.delta.get("y", 0.0),
                    self.delta.get("z", 0.0))
        self.group.xform = m * self.group.xform
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.xform = self.before
        scene.version += 1


# ---- The three operations --------------------------------------------------

def test_a_live_union_adds_the_piece_and_keeps_its_paint(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)
    assert box.hidden and box in scene.groups
    # What the union adds is the piece itself: blue, as it was painted.
    assert tuple(BLUE) in _colors(wall) and tuple(RED) in _colors(wall)


def test_a_live_intersection_keeps_only_what_both_share(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.INTERSECT)
    assert _volume(wall) == pytest.approx(SHARED)
    # The piece is not seen: its trimmed sides wear the object's material.
    assert _colors(wall) == {tuple(RED)}


def test_subtract_is_still_the_default(model):
    scene, history, wall, box = model
    cmd = live_cut.LiveCutCommand(box, wall)
    cmd.prepare()
    history.execute(cmd)
    assert _volume(wall) == pytest.approx(WALL - SHARED)
    assert live_cut.op_of(live_cut.cut_of(wall), box.uid) == solids.SUBTRACT


def test_moving_a_union_piece_moves_what_it_adds(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    history.execute(_Moved(box, z=5))           # clear of the wall now
    assert _volume(wall) == pytest.approx(WALL + BOX)
    history.undo()
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)


def test_moving_an_intersection_piece_changes_what_is_kept(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.INTERSECT)
    history.execute(_Moved(box, z=0.5))        # 1.5–2.5: still all inside
    assert _volume(wall) == pytest.approx(SHARED)
    history.execute(_Moved(box, z=1.0))        # now 2.5–3.5: half inside
    assert _volume(wall) == pytest.approx(SHARED / 2)


def test_pieces_act_in_the_order_they_were_added(model):
    """A union then a subtract: the hole goes through what the union
    added too."""
    scene, history, wall, box = model
    drill = _box(1.25, -2, 1.25, 1.75, 2, 1.75, BLUE, "drill")
    scene.groups.append(drill)
    _live(history, box, wall, solids.UNION)
    _live(history, drill, wall, solids.SUBTRACT)
    hole = 0.5 * 0.5 * 2.0                      # through the box, 2 deep
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED - hole)
    assert live_cut.cutters_of(scene, wall) == [box, drill]


# ---- Changing what a piece does ---------------------------------------------

def test_changing_the_operation_remakes_the_result_and_undo_puts_it_back(
        model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.SUBTRACT)
    history.execute(live_cut.SetPieceOpCommand(box, solids.UNION))
    assert history.last_error is None
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)
    history.execute(live_cut.SetPieceOpCommand(box, solids.INTERSECT))
    assert _volume(wall) == pytest.approx(SHARED)
    history.undo()
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)
    history.undo()
    assert _volume(wall) == pytest.approx(WALL - SHARED)
    assert live_cut.op_of(live_cut.cut_of(wall), box.uid) == solids.SUBTRACT
    history.redo()
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)


def test_an_intersection_that_leaves_nothing_keeps_the_last_result(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    history.execute(_Moved(box, z=5))
    history.execute(live_cut.SetPieceOpCommand(box, solids.INTERSECT))
    data = live_cut.cut_of(wall)
    assert data.get("error") == "empty"
    assert _volume(wall) == pytest.approx(WALL + BOX)   # the last good one
    history.execute(_Moved(box, z=-5))                   # back in: fixed
    assert "error" not in data
    assert _volume(wall) == pytest.approx(SHARED)


def test_only_a_piece_can_change_its_operation(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    assert live_cut.target_of(scene, box) is wall
    assert live_cut.target_of(scene, wall) is None
    history.execute(live_cut.SetPieceOpCommand(wall, solids.SUBTRACT))
    assert history.last_rejected == "Not a live piece"
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)
    with pytest.raises(ValueError):
        live_cut.SetPieceOpCommand(box, "trim")


def test_an_intersection_with_nothing_in_common_is_refused(model):
    scene, history, wall, box = model
    far = _box(10, 10, 10, 11, 11, 11, BLUE, "far")
    scene.groups.append(far)
    with pytest.raises(solids.SolidError):
        live_cut.LiveCutCommand(far, wall, op=solids.INTERSECT).prepare()
    # A union of two apart is a fine union.
    live_cut.LiveCutCommand(far, wall, op=solids.UNION).prepare()


def test_a_cut_saved_before_operations_existed_still_subtracts(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.SUBTRACT)
    data = live_cut.cut_of(wall)
    del data["ops"]                                  # as Live Cut saved it
    assert live_cut.op_of(data, box.uid) == solids.SUBTRACT
    history.execute(_Moved(box, x=1))
    assert _volume(wall) == pytest.approx(WALL - SHARED)


def test_the_operation_travels_in_the_file(model, tmp_path):
    from formats.igz import load_into, save_scene
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    path = tmp_path / "union.igz"
    save_scene(scene, path)
    back = Scene()
    load_into(back, path)
    wall2 = next(g for g in back.groups if g.name == "wall")
    box2 = next(g for g in back.groups if g.name == "box")
    assert live_cut.op_of(live_cut.cut_of(wall2), box2.uid) == solids.UNION
    assert not live_cut.sync(back)              # loaded as it was saved
    hist2 = History(back)
    hist2.execute(_Moved(box2, z=5))
    assert _volume(wall2) == pytest.approx(WALL + BOX)


def test_remove_brings_a_union_piece_back_as_it_was(model):
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    history.execute(live_cut.RemoveCutCommand(wall))
    assert not box.hidden and _volume(wall) == pytest.approx(WALL)
    assert live_cut.cut_of(wall) is None and live_cut.cutter_info(box) is None


# ---- The tool --------------------------------------------------------------

def _window():
    from PySide6.QtWidgets import QApplication

    import views.main_window as mw
    if QApplication.instance() is None:
        QApplication([])
    win = mw.MainWindow()
    scene = win.viewport.scene
    wall = _box(0, 0, 0, 4, 0.2, 3, RED, "wall")
    box = _box(1, -1, 1, 2, 1, 2, BLUE, "box")
    scene.groups.extend([wall, box])
    return win, win.viewport, wall, box


def _ctx(vp, p):
    from PySide6.QtCore import QPointF, Qt
    from tools.base import ToolContext
    return ToolContext(viewport=vp, world=p, screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=None)


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_the_pointer_shows_the_operation():
    from views.icons import solid_cursor
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:
        QApplication([])
    images = {op: solid_cursor("1", op).pixmap().toImage()
              for op in (None, *live_cut.OPS)}
    assert len({img.bits().tobytes() if hasattr(img.bits(), "tobytes")
                else bytes(img.constBits()) for img in images.values()}) == 4


def test_right_click_on_a_piece_changes_what_it_does(monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    import views.main_window as mw
    opened = []

    class _Menu(QMenu):
        def exec(self, *a, **k):        # noqa: A003
            opened.append(self)

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        vp.scene.selection = {wall}
        win.show_viewport_context_menu(QPoint(0, 0))
        texts = [a.text() for a in flat(opened[-1])]
        assert "Live Pieces" in texts and "Live Operation" not in texts

        vp.scene.selection = {box}
        win.show_viewport_context_menu(QPoint(0, 0))
        sub = next(a.menu() for a in flat(opened[-1])
                   if a.text() == "Live Operation")
        acts = {a.text(): a for a in sub.actions()}
        assert set(acts) == {"Union", "Subtract", "Intersect"}
        assert acts["Subtract"].isChecked()
        assert not acts["Union"].isChecked()
        acts["Union"].trigger()
        assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)
        assert box.hidden
    finally:
        _close(win)


def test_world_mesh_of_a_union_result_is_where_the_wall_is(model):
    """The result lives in the object's frame: moving the object moves the
    union, piece included."""
    scene, history, wall, box = model
    _live(history, box, wall, solids.UNION)
    history.execute(_Moved(wall, x=10))
    xs = [p.x() for f in world_mesh(wall).faces for p in f.vertices]
    assert min(xs) == pytest.approx(10) and max(xs) == pytest.approx(14)
    assert _volume(wall) == pytest.approx(WALL + BOX - SHARED)


# ---- A double click on what a piece made opens the piece -----------------------

def _cylinder(cx, cz, r, y0, y1, n=24, name="post"):
    """A cylinder lying along y, through the wall."""
    import math as _m
    m = Mesh()
    ring = [(cx + r * _m.cos(2 * _m.pi * i / n),
             cz + r * _m.sin(2 * _m.pi * i / n)) for i in range(n)]
    m.add_face([V(x, y0, z) for x, z in ring])
    m.add_face([V(x, y1, z) for x, z in reversed(ring)])
    for i in range(n):
        (ax, az), (bx, bz) = ring[i], ring[(i + 1) % n]
        m.add_face([V(ax, y0, az), V(ax, y1, az), V(bx, y1, bz),
                    V(bx, y0, bz)])
    for f in m.faces:
        f.attrs["color"] = list(BLUE)
    return Group(m, name=name)


def test_piece_at_finds_the_piece_behind_a_hole_side_or_an_addition(model):
    scene, history, wall, box = model
    post = _cylinder(3.0, 1.5, 0.3, -1, 1)
    scene.groups.append(post)
    _live(history, box, wall, solids.SUBTRACT)
    _live(history, post, wall, solids.UNION)
    # The side of the square hole, inside the wall's thickness.
    assert live_cut.piece_at(scene, wall, V(1.0, 0.1, 1.5)) is box
    # The round surface the union added, out in front of the wall.
    assert live_cut.piece_at(scene, wall, V(3.3, -0.5, 1.5)) is post
    # The wall's own face: no piece.
    assert live_cut.piece_at(scene, wall, V(0.5, 0.0, 0.5)) is None


def test_double_click_on_a_cylinders_hole_opens_the_cylinder_and_edits_live(
        monkeypatch):
    from core.history import MoveVerticesCommand
    win, vp, wall, box = _window()
    try:
        post = _cylinder(3.0, 1.5, 0.3, -1, 1)
        vp.scene.groups.append(post)
        _live(vp.history, post, wall, solids.SUBTRACT)
        before = _volume(wall)
        win._activate_tool("select")
        tool = vp.active_tool
        monkeypatch.setattr(tool, "_pick", lambda *a: wall)
        tool.on_double_click(_ctx(vp, V(3.3, 0.1, 1.5)))   # the round side
        assert vp.scene.edit_group is post and not post.hidden
        # Make it fatter: every vertex out from its axis, as Scale would.
        verts = {v for f in vp.scene.mesh.faces for v in f.loop}
        olds = [QVector3D(v.position) for v in verts]
        for v in verts:
            p = v.position
            v.position = QVector3D(3.0 + (p.x() - 3.0) * 2, p.y(),
                                   1.5 + (p.z() - 1.5) * 2)
        # (Any command reaches the sync; a no-op move stands in for one.)
        vp.history.execute(MoveVerticesCommand([olds[0]], QVector3D(0, 0, 0)))
        assert _volume(wall) < before - 0.1        # a bigger hole, already
        vp.end_group_edit()
        assert post.hidden
    finally:
        _close(win)


def test_double_click_on_the_walls_own_face_still_opens_the_wall(monkeypatch):
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        win._activate_tool("select")
        tool = vp.active_tool
        monkeypatch.setattr(tool, "_pick", lambda *a: wall)
        tool.on_double_click(_ctx(vp, V(3.5, 0.0, 0.5)))
        assert vp.scene.edit_group is wall
        vp.end_group_edit()
    finally:
        _close(win)


# ---- The Opening tool opens what makes a hole -------------------------------

@pytest.mark.parametrize("shape", ["box", "cylinder"])
def test_opening_tool_outlines_and_opens_the_object_that_makes_a_hole(
        monkeypatch, shape):
    from views.status_hints import hint_for
    win, vp, wall, box = _window()
    try:
        if shape == "cylinder":
            piece = _cylinder(3.0, 1.5, 0.3, -1, 1)
            vp.scene.groups.append(piece)
            side = V(3.3, 0.1, 1.5)           # inside the round hole
        else:
            piece = box
            side = V(1.0, 0.1, 1.5)           # the left jamb
        _live(vp.history, piece, wall, solids.SUBTRACT)
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        win._activate_tool("live_opening")
        tool = vp.active_tool
        tool.on_hover(_ctx(vp, side))
        assert tool.hover_piece is piece
        assert hint_for("live_opening", tool) == (
            "Click to edit the object that makes this.")
        assert len(tool.rubber_band_lines()) >= 12      # its outline
        tool.on_hover(_ctx(vp, V(0.5, 0.0, 0.5)))       # the plain wall
        assert tool.hover_piece is None
        tool.on_click(_ctx(vp, side))
        assert vp.scene.edit_group is piece and not piece.hidden
        assert vp.active_tool is win._tools["select"]
        vp.end_group_edit()
        assert piece.hidden
    finally:
        _close(win)


# ---- X-ray while a piece is open ----------------------------------------------

def test_an_open_piece_is_seen_in_xray_and_the_style_is_left_alone():
    from core.style import xray_enabled
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        own = vp._view_style()
        assert not xray_enabled(vp._effective_style())
        vp.begin_group_edit(box)
        assert xray_enabled(vp._effective_style())
        assert own is None or not xray_enabled(own)      # not saved
        vp.end_group_edit()
        assert not xray_enabled(vp._effective_style())
        # An ordinary group opens as it always did.
        vp.begin_group_edit(wall)
        assert not xray_enabled(vp._effective_style())
        vp.end_group_edit()
    finally:
        _close(win)


# ---- Any drawn shape becomes an opening -------------------------------------

def _shape_on_front(vp, points):
    """A loose shape drawn on the wall's front face (y = 0), as a drawing
    tool leaves it at the top level."""
    return vp.scene.mesh.add_face([V(x, 0.0, z) for x, z in points])


@pytest.mark.parametrize("kind", ["polygon", "lshape"])
def test_a_drawn_shape_on_a_wall_becomes_an_opening(monkeypatch, kind):
    import math as _m
    from views.status_hints import hint_for
    win, vp, wall, box = _window()
    try:
        vp.scene.groups.remove(box)
        if kind == "polygon":
            pts = [(2 + 0.5 * _m.cos(2 * _m.pi * i / 8),
                    1.5 + 0.5 * _m.sin(2 * _m.pi * i / 8)) for i in range(8)]
            area = 0.5 * 8 * 0.25 * _m.sin(2 * _m.pi / 8)
        else:
            pts = [(1, 1), (2, 1), (2, 1.5), (1.5, 1.5), (1.5, 2), (1, 2)]
            area = 0.75
        face = _shape_on_front(vp, pts)
        win._activate_tool("live_opening")
        tool = vp.active_tool
        monkeypatch.setattr(vp, "pick_face", lambda x, y: face)
        monkeypatch.setattr(vp, "pick_group", lambda x, y: None)
        tool.on_hover(_ctx(vp, V(1.2, 0, 1.2)))
        assert tool.hover_shape == (face, wall)
        assert hint_for("live_opening", tool) == (
            "Click to turn this shape into an opening.")
        assert len(tool.rubber_band_lines()) == len(pts)
        tool.on_click(_ctx(vp, V(1.2, 0, 1.2)))
        assert vp.history.last_error is None
        (cutter,) = live_cut.cutters_of(vp.scene, wall)
        assert cutter.hidden
        assert _volume(wall) == pytest.approx(WALL - area * 0.2, rel=1e-6)
        assert face not in vp.scene.mesh.faces          # the outline went
        assert not vp.scene.mesh.faces
        vp.history.undo()                               # one undo: all back
        assert _volume(wall) == pytest.approx(WALL)
        assert len(vp.scene.mesh.faces) == 1
        assert cutter not in vp.scene.groups
    finally:
        _close(win)


def test_a_shape_not_on_a_solid_is_left_alone(monkeypatch):
    win, vp, wall, box = _window()
    try:
        face = vp.scene.mesh.add_face([V(10, 10), V(11, 10), V(11, 11),
                                       V(10, 11)])
        win._activate_tool("live_opening")
        tool = vp.active_tool
        monkeypatch.setattr(vp, "pick_face", lambda x, y: face)
        monkeypatch.setattr(vp, "pick_group", lambda x, y: None)
        tool.on_hover(_ctx(vp, V(10.5, 10.5)))
        assert tool.hover_shape is None
    finally:
        _close(win)


# ---- Taking one piece out, and finding it -----------------------------------

def test_taking_a_piece_out_brings_it_back_and_remakes_the_rest(model):
    scene, history, wall, box = model
    drill = _box(3.0, -1, 1.0, 3.5, 1, 1.5, BLUE, "drill")
    scene.groups.append(drill)
    _live(history, box, wall, solids.UNION)
    _live(history, drill, wall, solids.SUBTRACT)
    both = _volume(wall)
    history.execute(live_cut.TakeOutPieceCommand(box))
    assert history.last_error is None
    assert not box.hidden and live_cut.cutter_info(box) is None
    assert live_cut.cutters_of(scene, wall) == [drill]
    assert _volume(wall) == pytest.approx(WALL - 0.5 * 0.5 * 0.2)
    assert scene.selection == {box}
    history.execute(live_cut.TakeOutPieceCommand(drill))   # the last one
    assert live_cut.cut_of(wall) is None
    assert _volume(wall) == pytest.approx(WALL)
    history.undo()
    history.undo()
    assert _volume(wall) == pytest.approx(both)
    assert box.hidden and drill.hidden


def test_live_boolean_outlines_a_made_piece_and_a_click_opens_it(monkeypatch):
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.UNION)
        win._activate_tool("solid_live_cut")
        tool = vp.active_tool
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        tool.on_hover(_ctx(vp, V(1.5, -1.0, 1.5)))    # the added front face
        assert tool.hover_piece is box
        assert tool.value_label()[0] == "Click: edit «box»"
        assert len(tool.rubber_band_lines()) == 12
        tool.on_click(_ctx(vp, V(1.5, -1.0, 1.5)))
        assert vp.scene.edit_group is box
        vp.end_group_edit()
    finally:
        _close(win)


def test_right_click_on_a_piece_offers_edit_and_take_out(monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    import views.main_window as mw
    opened = []

    class _Menu(QMenu):
        def exec(self, *a, **k):        # noqa: A003
            opened.append(self)

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        vp.scene.selection = {box}
        win.show_viewport_context_menu(QPoint(0, 0))
        acts = {a.text(): a for a in flat(opened[-1])}
        assert {"Edit Piece", "Live Operation",
                "Take Out of the Live Boolean"} <= set(acts)
        acts["Take Out of the Live Boolean"].trigger()
        assert not box.hidden and live_cut.cut_of(wall) is None
    finally:
        _close(win)


# ---- The Live Booleans toolbar ----------------------------------------------

@pytest.mark.parametrize("key, op, volume", [
    ("solid_live_union", solids.UNION, WALL + BOX - SHARED),
    ("solid_live_cut", solids.SUBTRACT, WALL - SHARED),
    ("solid_live_intersect", solids.INTERSECT, SHARED),
])
def test_one_button_per_operation_with_two_clicks(monkeypatch, key, op,
                                                  volume):
    win, vp, wall, box = _window()
    try:
        win._activate_tool(key)
        tool = vp.active_tool
        assert tool.live_op == op
        tool.on_hover(_ctx(vp, V(0.5, 0, 0.5)))
        from tools.solid_tools import _LIVE_SAYS
        assert tool.value_label()[0] == _LIVE_SAYS[op]   # by the pointer
        monkeypatch.setattr(vp, "pick_group", lambda x, y: box)
        tool.on_click(_ctx(vp, V(1.5, -1, 1.5)))
        monkeypatch.setattr(vp, "pick_group", lambda x, y: wall)
        tool.on_click(_ctx(vp, V(0.5, 0, 0.5)))
        assert box.hidden
        assert _volume(wall) == pytest.approx(volume)
        assert live_cut.op_of(live_cut.cut_of(wall), box.uid) == op
    finally:
        _close(win)


def test_the_toolbar_holds_the_tools_and_the_buttons():
    win, vp, wall, box = _window()
    try:
        acts = win.toolbars["live"].actions()
        for key in ("solid_live_union", "solid_live_cut",
                    "solid_live_intersect", "live_opening"):
            assert win._tool_actions[key] in acts
            assert win._tool_actions[key] not in \
                win.toolbars["modify"].actions()
        for act in win._live_actions.values():
            assert act in acts
    finally:
        _close(win)


def test_the_toolbar_starts_hidden_and_the_tools_stay_in_the_menu():
    # A new bar must not show up on everyone's screen (the known interface):
    # it is off until turned on from the right-click over the toolbars,
    # like Terrain; Tools ▸ Solid Tools reaches the same tools.
    from views.main_window import TOOLBARS_HIDDEN_BY_DEFAULT
    win, vp, wall, box = _window()
    try:
        assert "live" in TOOLBARS_HIDDEN_BY_DEFAULT
        bar = win.toolbars["live"]
        assert not bar.isVisibleTo(win)
        assert bar.toggleViewAction() in win.createPopupMenu().actions()
        menu = win._solids_menu.actions()
        for key in ("solid_live_union", "solid_live_cut",
                    "solid_live_intersect", "live_opening"):
            assert win._tool_actions[key] in menu
    finally:
        _close(win)


def test_the_buttons_follow_what_is_selected_or_open():
    win, vp, wall, box = _window()
    try:
        drill = _box(3.0, -1, 1.0, 3.5, 1, 1.5, BLUE, "drill")
        vp.scene.groups.append(drill)
        a = win._live_actions
        win._sync_live_actions()
        assert not any(x.isEnabled() for x in a.values())   # nothing live
        _live(vp.history, box, wall, solids.UNION)
        vp.scene.selection = {wall}
        win._sync_live_actions()
        # One piece: the object is enough to reach it.
        assert all(x.isEnabled() for x in a.values())
        _live(vp.history, drill, wall, solids.SUBTRACT)
        vp.scene.selection = {wall}
        win._sync_live_actions()
        assert not a["live_edit_piece"].isEnabled()          # which one?
        assert not a["live_take_out"].isEnabled()
        assert a["live_apply"].isEnabled() and a["live_remove"].isEnabled()
        vp.begin_group_edit(drill)                           # one open
        win._sync_live_actions()
        assert a["live_take_out"].isEnabled()
    finally:
        _close(win)


def test_take_out_from_inside_the_open_piece_leaves_and_takes_it_out():
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        vp.begin_group_edit(box)
        win._on_live_take_out()
        assert vp.scene.edit_group is None
        assert not box.hidden and live_cut.cut_of(wall) is None
        assert _volume(wall) == pytest.approx(WALL)
        vp.history.undo()
        assert box.hidden and _volume(wall) == pytest.approx(WALL - SHARED)
    finally:
        _close(win)


@pytest.mark.parametrize("button, after", [
    ("live_apply", "applied"), ("live_remove", "removed")])
def test_apply_and_remove_buttons(button, after):
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.SUBTRACT)
        vp.scene.selection = {wall}
        win._sync_live_actions()
        win._live_actions[button].trigger()
        assert live_cut.cut_of(wall) is None
        if after == "applied":
            assert box not in vp.scene.groups
            assert _volume(wall) == pytest.approx(WALL - SHARED)
        else:
            assert not box.hidden and _volume(wall) == pytest.approx(WALL)
    finally:
        _close(win)


def test_edit_piece_button_opens_it():
    win, vp, wall, box = _window()
    try:
        _live(vp.history, box, wall, solids.INTERSECT)
        vp.scene.selection = {wall}
        win._sync_live_actions()
        win._live_actions["live_edit_piece"].trigger()
        assert vp.scene.edit_group is box
        vp.end_group_edit()
    finally:
        _close(win)

