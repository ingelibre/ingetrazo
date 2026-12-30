# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Pieces that work when clicked, at any depth: hinges inside groups and
the onClick of dynamic components (core.interact, core.dynamic.onclick)."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core import interact as I
from core.dynamic import KEY, onclick as C
from core.group import Group, copy_group
from core.hinges import guess_hinge, hinge_of, set_hinge_command
from core.history import History
from core.scene import Scene
from tests.test_hinges import slab

IN = 0.0254


def moved(x=0.0, y=0.0, z=0.0, turn=0.0):
    m = QMatrix4x4()
    m.translate(x, y, z)
    m.rotate(turn, 0, 0, 1)
    return m


def dyn(g, name, **attrs):
    g.ext = {KEY: {"definition": name, "definition_attributes": {},
                   "instance_attributes": {"_name": name, **attrs}}}
    g.component = True
    if g.xform is None:
        g.xform = QMatrix4x4()
    return g


def door(action='ANIMATE("Leaf!RotZ",0,90)', **more):
    """A dynamic door: the root has the action, its leaf turns."""
    root = dyn(Group(name="Door"), "Door", onclick=action, **more)
    root.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, .1, 0), V(0, .1, 0)])
    root.children = [dyn(slab(instance=True), "Leaf")]
    return root


def doc(*groups):
    s = Scene()
    s.groups.extend(groups)
    return s, History(s)


def box(path):
    p = I.points_of(path)
    return np.round(np.concatenate([p.min(axis=0), p.max(axis=0)]), 4)


def click(s, h, path):
    path = I.path_again(s, path)
    c = C.Click(s, path)
    cmd = c.command()
    assert cmd is None or h.execute(cmd)
    return c


def leaf(s, i=0):
    return [s.groups[i], s.groups[i].children[0]]


# ---- hinges inside other groups ------------------------------------------------
@pytest.mark.parametrize("instance", [False, True])
def test_a_door_two_groups_down_opens_and_undo_shuts_it(instance):
    g = slab(instance=instance)
    s, h = doc(g)
    h.execute(set_hinge_command([(g, guess_hinge(g, "door_left", (0.45, -5, 1.6)))]))
    flat = box([g])
    h.execute(I.toggle_command([[g]]))
    opened = box([g])
    h.undo()
    s.groups.clear()
    room, house = Group(name="Room"), Group(name="House")
    room.xform, house.xform = moved(x=3.0), moved(y=2.0, turn=90)
    room.children, house.children = [g], [room]
    s.groups.append(house)
    path = I.path_to(s, g)
    assert path == [house, room, g] and I.acting_paths(s) == [path]
    was, own = box(path), g.xform
    assert h.execute(I.toggle_command([path]))
    # The same opening as outside, seen through the two placements.
    m = np.array(I.above(path).data()).reshape(4, 4).T
    size = np.abs(m[:3, :3]) @ (opened[3:] - opened[:3])
    now = box(path)
    assert now[3:] - now[:3] == pytest.approx(size, abs=1e-3)
    assert hinge_of(g)["open"] and not np.allclose(now, was)
    h.undo()
    assert box(path) == pytest.approx(was) and g.xform is own
    h.redo()
    h.execute(I.toggle_command([path]))
    assert box(path) == pytest.approx(was, abs=1e-3)
    assert flat is not None


def test_one_house_opens_its_door_not_its_twin():
    g = slab(instance=True)
    s, h = doc(g)
    h.execute(set_hinge_command([(g, guess_hinge(g, "door_left", (0.45, -5, 1.6)))]))
    s.groups.clear()
    house = Group(name="House")
    house.xform, house.children = QMatrix4x4(), [g]
    twin = copy_group(house)
    s.groups += [house, twin]
    assert twin.mesh is house.mesh
    was = box(leaf(s, 1))
    h.execute(I.toggle_command([leaf(s, 0)]))
    assert house.mesh is not twin.mesh             # no longer the same one
    assert box(leaf(s, 1)) == pytest.approx(was)
    h.undo()
    assert house.mesh is twin.mesh


def test_a_locked_or_hidden_container_keeps_its_pieces_still():
    g = slab(instance=True)
    house = Group(name="House")
    house.xform, house.children = QMatrix4x4(), [g]
    s, h = doc(house)
    g.ext = {"hinge": guess_hinge(g, "drawer", (0.4, -5, 1))}
    assert len(I.acting_paths(s)) == 1 and I.acting_path([house, g])
    house.locked = True
    assert not I.acting_paths(s) and I.acting_path([house, g]) is None
    house.locked, house.hidden = False, True
    assert not I.acting_paths(s)


def test_the_innermost_piece_with_something_to_do_answers():
    handle = slab((0.1, 0.02, 0.02))
    root = door()
    root.children[0].children = [handle]
    s, _h = doc(root)
    assert I.acting_path([root, root.children[0], handle]) == [root]
    root.children[0].ext["hinge"] = guess_hinge(root.children[0], "lid", (0, -5, 1))
    assert I.acting_path([root, root.children[0], handle]) == leaf(s)
    assert I.acting_path([handle]) is None


# ---- onClick -------------------------------------------------------------------
def test_the_door_turns_to_each_value_and_undo_takes_one_step():
    s, h = doc(door())
    was = box(leaf(s))
    c = click(s, h, [s.groups[0]])
    assert c.seconds == 1.0 and not c.problems
    assert box(leaf(s)) == pytest.approx([-.04, 0, 0, 0, .9, 2.1], abs=1e-3)
    assert s.groups[0].name == "Door" and len(h.undo_stack) == 1
    click(s, h, [s.groups[0]])
    assert box(leaf(s)) == pytest.approx(was, abs=1e-3)
    h.undo()
    h.undo()
    assert box(leaf(s)) == pytest.approx(was)


def test_values_alike_go_round_in_order():
    s, h = doc(door('ANIMATE("Leaf!RotZ",0,90,0,-90)'))
    seen = []
    for _ in range(5):
        click(s, h, [s.groups[0]])
        data = s.groups[0].children[0].ext[KEY]["instance_attributes"]
        seen.append(data["rotz"])
    assert seen == [90, 0, -90, 0, 90]


def test_lengths_are_in_the_units_of_the_component():
    s, h = doc(door('SET("Leaf!X", 0, 50)', _lengthunits="CENTIMETERS"))
    c = click(s, h, [s.groups[0]])
    assert c.seconds == 0.0
    assert box(leaf(s))[0] == pytest.approx(0.5, abs=1e-4)


def test_what_depends_on_the_attribute_follows():
    root = door('ANIMATEFAST("open", 0, 1)', open=0.0)
    data = root.children[0].ext[KEY]["instance_attributes"]
    data["_rotz_formula"] = "IF(parent!open, 90, 0)"
    s, h = doc(root)
    click(s, h, [root])
    assert box(leaf(s))[4] == pytest.approx(0.9, abs=1e-3)


def test_several_actions_are_one_step_and_a_bad_one_does_not_stop_them():
    s, h = doc(door('ANIMATESLOW("Leaf!X",0,10); SET("Leaf!Hidden",TRUE,FALSE);'
                    'ALERT("a;b"); ANIMATE("Nobody!X",0,1); GOTOSCENE("Roof")'))
    c = click(s, h, [s.groups[0]])
    piece = s.groups[0].children[0]
    assert piece.hidden and c.seconds == 2.0 and c.scenes == ["Roof"]
    assert len(c.problems) == 2 and len(h.undo_stack) == 1


def test_a_piece_turned_by_hand_keeps_its_other_angles():
    root = door()
    up = QMatrix4x4()
    up.rotate(90, 1, 0, 0)
    root.children[0].xform = up
    s, h = doc(root)
    before = box(leaf(s))
    click(s, h, [root])
    click(s, h, [s.groups[0]])
    assert box(leaf(s)) == pytest.approx(before, abs=1e-3)


def test_the_way_there_is_even_and_ends_where_the_step_does():
    s, _h = doc(door('ANIMATECUSTOM("Leaf!RotZ", 3, 0.2, 0.2, 0, 90)'))
    c = C.Click(s, [s.groups[0]])
    turns = [c.changes[0].at(t) for t in np.linspace(0, 3, 61)]
    assert turns[0] == 0 and turns[-1] == 90 and turns[30] == pytest.approx(45)
    assert np.all(np.diff(turns) > 0)
    assert C.eased(0.5, 0, 0) == 0.5 and C.eased(1, 1, 1) == 1


@pytest.mark.parametrize("text", [
    "", "ANIMATE(", "ANIMATE()", 'ANIMATE("x")', "1+1", 'SET("_name", "a")',
    'ANIMATECUSTOM("x","a",0,0,1,2)', "__import__('os')", "ANIMATE(" * 300])
def test_nonsense_changes_nothing(text):
    s, h = doc(door(text))
    c = click(s, h, [s.groups[0]])
    assert not h.undo_stack
    assert bool(c.problems) == ("(" in text)


def test_an_action_typed_as_a_formula_works_and_is_no_error():
    root = door("", _onclick_formula='ANIMATE("Leaf!RotZ",0,90)')
    s, h = doc(root)
    assert I.action_of(root) == "click"
    from core.dynamic.apply import redraw_group
    _new, ev = redraw_group(root, None, s)
    assert not ev.errors
    click(s, h, [root])
    assert box(leaf(s))[4] == pytest.approx(0.9, abs=1e-3)


def test_a_dynamic_door_inside_a_plain_house_and_its_twin():
    house = Group(name="House")
    house.xform, house.children = moved(x=10), [door()]
    s, h = doc(house)
    twin = copy_group(house)
    twin.xform = moved(x=20)
    s.groups.append(twin)
    path = [house, house.children[0]]
    was = box([twin])
    click(s, h, path)
    inside = [house, house.children[0], house.children[0].children[0]]
    assert box(inside)[1:5] == pytest.approx([0, 0, 10, .9], abs=1e-3)
    assert box([twin]) == pytest.approx(was)
    h.undo()
    assert house.children[0] is path[1] and house.mesh is twin.mesh
