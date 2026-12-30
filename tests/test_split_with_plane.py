# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Split with Plane (#888): a cut plane is put through the selected solids,
placed like any geometry, and splits every solid it goes through in two
(core/cut_plane.py, core/solids.split_by_plane, tools/solid_tools.py)."""
from __future__ import annotations

import math

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import cut_plane, solids
from core.group import Group
from core.history import History
from core.mesh import Mesh
from core.scene import Scene

pytest.importorskip("manifold3d")

RED, BLUE = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _prism(outline, z0, z1, color, name="solid"):
    """A closed prism over a counter-clockwise ``outline`` (x, y pairs)."""
    m = Mesh()
    n = len(outline)
    m.add_face([V(x, y, z0) for x, y in reversed(outline)])
    m.add_face([V(x, y, z1) for x, y in outline])
    for i in range(n):
        (xa, ya), (xb, yb) = outline[i], outline[(i + 1) % n]
        m.add_face([V(xa, ya, z0), V(xb, yb, z0), V(xb, yb, z1),
                    V(xa, ya, z1)])
    for f in m.faces:
        f.attrs["color"] = list(color)
    return Group(m, name=name)


def _box(x0, y0, z0, x1, y1, z1, color=RED, name="box"):
    return _prism([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], z0, z1, color,
                  name)


def _flat(pts, name="drawn"):
    m = Mesh()
    m.add_face([V(*p) for p in pts])
    return Group(m, name=name)


def _vol(g):
    return round(solids.solid_volume(g), 6)


def _colours(g):
    return {tuple(f.attrs.get("color", ())) for f in g.mesh.faces}


# ---- The cut itself -------------------------------------------------------------

def test_a_level_plane_cuts_a_box_in_two_solids():
    box = _box(0, 0, 0, 2, 2, 2, name="Pillar")
    up, down = solids.split_by_plane(box, V(0, 0, 0.5), V(0, 0, 1))
    assert (_vol(up), _vol(down)) == (6.0, 2.0)        # normal side first
    assert up.name == down.name == "Pillar"
    for piece in (up, down):
        m = piece.mesh
        assert len(m.faces) == 6                        # a box each, no seams
        assert len(m.vertices) - len(m.edges) + len(m.faces) == 2


def test_a_slanted_plane_cuts_through_the_middle():
    box = _box(0, 0, 0, 2, 2, 2)
    a, b = solids.split_by_plane(box, V(1, 1, 1), V(1, 1, 1))
    assert (_vol(a), _vol(b)) == (4.0, 4.0)
    assert len(a.mesh.faces) == len(b.mesh.faces) == 7  # + the hexagon


def test_the_cut_face_wears_the_material_that_covers_most_of_it():
    box = _box(0, 0, 0, 2, 2, 2, RED)
    box.mesh.faces[0].attrs["color"] = list(BLUE)       # one face of six
    up, down = solids.split_by_plane(box, V(0, 0, 1), V(0, 0, 1))
    caps = [f for f in up.mesh.faces
            if abs(f.normal().normalized().z() + 1) < 1e-9]
    assert len(caps) == 1 and caps[0].attrs["color"] == RED


def test_the_cut_face_takes_the_groups_paint_when_it_has_one():
    box = _box(0, 0, 0, 2, 2, 2, RED)
    for f in box.mesh.faces:
        f.attrs.pop("color")
    box.material = {"color": list(BLUE)}
    up, _down = solids.split_by_plane(box, V(0, 0, 1), V(0, 0, 1))
    assert tuple(BLUE) in _colours(up)


def test_a_plane_on_one_of_its_faces_does_not_cut_it():
    box = _box(0, 0, 0, 2, 2, 2)
    with pytest.raises(solids.SolidError, match="no cut"):
        solids.split_by_plane(box, V(0, 0, 2), V(0, 0, 1))
    with pytest.raises(solids.SolidError, match="no cut"):
        solids.split_by_plane(box, V(0, 0, 5), V(0, 0, 1))


def test_a_plane_lying_on_an_inner_step_still_cuts():
    """The extension attached to the issue failed when the plane met an
    existing face (#888): an L whose step lies on the plane."""
    ell = _prism([(0, 0), (4, 0), (4, 1), (1, 1), (1, 3), (0, 3)], 0, 1, RED)
    # The plane x = 1 holds the face of the step from (1,1) to (1,3).
    a, b = solids.split_by_plane(ell, V(1, 0, 0), V(1, 0, 0))
    assert (_vol(a), _vol(b)) == (3.0, 3.0)
    assert solids.is_solid(a) and solids.is_solid(b)


def test_a_component_instance_comes_out_as_two_groups_in_place():
    box = _box(0, 0, 0, 2, 2, 2)
    m = QMatrix4x4()
    m.translate(10, 0, 0)
    box.xform = m
    a, b = solids.split_by_plane(box, V(11, 0, 0), V(1, 0, 0))
    assert a.xform is None and b.xform is None
    xs = sorted({round(v.position.x(), 6) for v in a.mesh.vertices})
    assert xs == [11.0, 12.0]


def test_an_open_group_is_no_solid_to_cut():
    box = _box(0, 0, 0, 2, 2, 2)
    box.mesh.remove_face(box.mesh.faces[0])
    with pytest.raises(solids.SolidError, match="not a solid"):
        solids.split_by_plane(box, V(0, 0, 1), V(0, 0, 1))


# ---- The plane -------------------------------------------------------------------

def test_the_generated_plane_is_level_marked_and_wider_than_the_solids():
    a = _box(0, 0, 0, 2, 2, 2)
    b = _box(4, 0, 0, 6, 2, 4)
    plane = cut_plane.make_cut_plane([a, b])
    assert cut_plane.is_cut_plane(plane)
    origin, normal, outline = cut_plane.plane_of(plane)
    assert abs(abs(normal.z()) - 1.0) < 1e-9
    assert math.isclose(origin.z(), 2.0)                # the middle height
    xs = [p.x() for p in outline]
    ys = [p.y() for p in outline]
    assert min(xs) < 0 and max(xs) > 6 and min(ys) < 0 and max(ys) > 2
    face = plane.mesh.faces[0]
    assert face.attrs["opacity"] < 1.0


def test_a_drawn_flat_face_serves_as_a_plane_and_a_box_does_not():
    drawn = _flat([(0, -1, -1), (0, 3, -1), (0, 3, 3), (0, -1, 3)])
    assert cut_plane.plane_of(drawn) is not None
    assert not cut_plane.is_cut_plane(drawn)
    assert cut_plane.plane_of(_box(0, 0, 0, 1, 1, 1)) is None


def test_the_mark_survives_a_copy_and_the_igz(tmp_path):
    from core.group import copy_group
    plane = cut_plane.make_cut_plane([_box(0, 0, 0, 2, 2, 2)])
    assert cut_plane.is_cut_plane(copy_group(plane))
    from formats import igz
    from core import autosave
    scene = Scene()
    scene.groups.append(plane)
    path = tmp_path / "plano.igz"
    try:
        igz.save_scene(scene, path)
        back = Scene()
        igz.load_into(back, path)
    finally:
        autosave.clear(path)
    assert any(cut_plane.is_cut_plane(g) for g in back.groups)


def test_only_the_solids_the_rectangle_goes_through_are_cut():
    near = _box(0, 0, 0, 2, 2, 2, name="near")
    far = _box(20, 0, 0, 22, 2, 2, name="far")          # same height
    above = _box(0, 0, 5, 2, 2, 7, name="above")
    plane = cut_plane.make_cut_plane([near])
    assert cut_plane.crossed_solids(plane, [near, far, above, plane]) == [
        near]
    near.hidden = True
    assert cut_plane.crossed_solids(plane, [near, far, plane]) == []


# ---- One undo step -------------------------------------------------------------

def test_split_replaces_each_solid_in_place_and_undo_brings_all_back():
    scene = Scene()
    first = _box(0, 0, 0, 2, 2, 2, name="first")
    other = _box(10, 0, 0, 12, 2, 2, name="other")
    second = _box(3, 0, 0, 5, 2, 2, name="second")
    plane = cut_plane.make_cut_plane([first, second])
    scene.groups[:] = [first, other, second, plane]
    history = History(scene)
    targets = cut_plane.crossed_solids(plane, scene.groups)
    assert targets == [first, second]
    cmd = cut_plane.SplitWithPlaneCommand(plane, targets)
    cmd.prepare()
    history.execute(cmd)
    names = [g.name for g in scene.groups]
    assert names == ["first", "first", "other", "second", "second"]
    assert plane not in scene.groups
    assert scene.selection == set(cmd.created) and len(cmd.created) == 4
    history.undo()
    assert scene.groups == [first, other, second, plane]
    history.redo()
    assert [g.name for g in scene.groups] == names


# ---- The tool ---------------------------------------------------------------------

class _VP:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.said = []
        self.went = []

    def flash_status(self, text, msec=0):
        self.said.append(text)

    def update(self):
        pass

    def window(self):
        return self

    def _activate_tool(self, key):
        self.went.append(key)

    def split_with_plane(self, plane):
        from tools.solid_tools import split_with_plane
        return split_with_plane(self, plane)


def test_the_tool_puts_a_plane_through_the_selection_then_splits_with_it():
    from tools.solid_tools import SplitPlaneTool
    scene = Scene()
    box = _box(0, 0, 0, 2, 2, 2)
    scene.groups.append(box)
    scene.selection = {box}
    vp = _VP(scene)
    SplitPlaneTool().on_activate(vp)
    plane = next(g for g in scene.groups if cut_plane.is_cut_plane(g))
    assert scene.selection == {plane} and vp.went == ["move"]
    # Picked again with the plane selected: the split.
    SplitPlaneTool().on_activate(vp)
    assert plane not in scene.groups
    assert sorted(_vol(g) for g in scene.groups) == [4.0, 4.0]
    assert vp.went == ["move", "select"]
    vp.history.undo()
    assert scene.groups == [box, plane]
    vp.history.undo()
    assert scene.groups == [box]


def test_the_tool_says_what_to_select_when_no_solid_is():
    from tools.solid_tools import SplitPlaneTool
    scene = Scene()
    vp = _VP(scene)
    SplitPlaneTool().on_activate(vp)
    assert not scene.groups and vp.went == ["select"]
    assert vp.said == ["Select the solids to cut, then pick Split with Plane"]
    # An open box selected: it is told it is no solid.
    box = _box(0, 0, 0, 2, 2, 2)
    box.mesh.remove_face(box.mesh.faces[0])
    scene.groups.append(box)
    scene.selection = {box}
    SplitPlaneTool().on_activate(vp)
    assert scene.groups == [box]
    assert vp.said[-1].startswith("That is not a solid")


def test_a_plane_that_misses_says_so_and_changes_nothing():
    from tools.solid_tools import split_with_plane
    scene = Scene()
    box = _box(0, 0, 0, 2, 2, 2)
    plane = cut_plane.make_cut_plane([box])
    plane.mesh = cut_plane.make_cut_plane([_box(0, 0, 10, 2, 2, 12)]).mesh
    scene.groups[:] = [box, plane]
    vp = _VP(scene)
    assert split_with_plane(vp, plane) == []
    assert scene.groups == [box, plane] and vp.said


def test_enter_with_the_plane_selected_splits():
    from tools.select import SelectTool
    scene = Scene()
    box = _box(0, 0, 0, 2, 2, 2)
    plane = cut_plane.make_cut_plane([box])
    scene.groups[:] = [box, plane]
    scene.selection = {plane}
    vp = _VP(scene)
    assert SelectTool().on_key(vp, Qt.Key_Return, Qt.NoModifier)
    assert len(scene.groups) == 2 and plane not in scene.groups
