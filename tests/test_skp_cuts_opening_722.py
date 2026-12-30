# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#722: the windows of an imported .skp open their hole in the wall. The
file keeps the wall whole and a mark on the window; the mark is read, the
hole is cut in the face the window lies on, and it follows the window."""
from __future__ import annotations

import os
import struct
import uuid
import zipfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core import openings
from core.group import Group, copy_group
from core.history import DeleteGroupCommand, History, MoveGroupCommand
from core.scene import Scene
from formats.skp_cuts import cutting_definitions
from tests.test_cut_opening_1272 import _wall, _window


def _house(sill=False):
    """A wall (the file's loose faces) and a window on its front."""
    wall = Group(name="file")
    _wall(wall.mesh)
    win = _window(mark=False)
    if sill:                    # sticks out past the hole, off the plane
        win.mesh.add_face([V(-.2, -.1, .1), V(1.2, -.1, .1),
                           V(1.2, 0, .1), V(-.2, 0, .1)])
    openings.mark_imported(win)
    return wall, win


def _front(mesh):
    return [f for f in mesh.faces
            if all(abs(p.y()) < 1e-6 for p in f.vertices)]


def _area(faces):
    """Less the holes: ``Face.area`` is the outline's."""
    return sum(f.area() - sum(abs(openings._area2d(
        [(p.x(), p.z()) for p in h])) for h in f.holes) for f in faces)


def test_the_face_it_lies_on_is_cut_and_no_other():
    wall, win = _house()
    before = len(wall.mesh.faces)
    assert openings.cut_imported([wall, win], wall) == 1
    assert len(wall.mesh.faces) == before       # no reveals: as in the file
    assert _area(_front(wall.mesh)) == pytest.approx(7.5 - 1.2)
    scene = Scene()
    scene.groups += [wall, win]
    assert not openings.pending(scene, openings.records(scene))


def test_moved_afterwards_the_hole_follows_and_one_undo_puts_it_back():
    wall, win = _house()
    openings.cut_imported([wall, win], wall)
    scene = Scene()
    scene.groups += [wall, win]
    history = History(scene)
    assert history.execute(MoveGroupCommand(win, V(.5, 0, 0)))
    front, = _front(wall.mesh)
    assert len(front.holes) == 1
    assert min(p.x() for p in front.holes[0]) == pytest.approx(1.5)
    history.undo()
    front, = _front(wall.mesh)
    assert min(p.x() for p in front.holes[0]) == pytest.approx(1.0)
    assert history.execute(DeleteGroupCommand(win))
    assert _area(_front(wall.mesh)) == pytest.approx(7.5)


def test_a_sill_does_not_widen_the_hole():
    wall, win = _house(sill=True)
    openings.cut_imported([wall, win], wall)
    assert _area(_front(wall.mesh)) == pytest.approx(7.5 - 1.2)
    xs = [p.x() for p in openings.footprint(win)]
    assert (min(xs), max(xs)) == (pytest.approx(1.0), pytest.approx(2.0))


def test_one_that_lies_on_no_face_is_left_alone():
    wall, win = _house()
    win.xform.translate(0, 0, .5)               # off the wall
    assert openings.cut_imported([wall, win], wall) == 0
    assert openings.wants_opening(win)
    scene = Scene()
    scene.groups += [wall, win]
    assert not openings.pending(scene, openings.records(scene))


def test_lines_that_go_round_nothing_cut_nothing():
    win = Group(name="w")
    win.mesh.add_edge(V(0, 0, 0), V(1, 0, 0))
    win.mesh.add_edge(V(1, 0, 0), V(1, 1, 0))
    openings.mark_imported(win)
    assert openings._lines_outline(win) is None


def test_the_outline_is_the_outside_of_the_lines_with_loose_ends_left_out():
    win = Group(name="w")
    win.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    win.mesh.add_face([V(1, 0, 0), V(2, 0, 0), V(2, 1, 0), V(1, 1, 0)])
    win.mesh.add_edge(V(2, 1, 0), V(3, 2, 0))
    got = {(round(p.x(), 4), round(p.y(), 4))
           for p in openings._lines_outline(win)}
    assert got == {(0, 0), (2, 0), (2, 1), (0, 1)}


def _building():
    """A building (wall and window inside), and a copy of it."""
    wall, win = _house()
    house = Group(wall.mesh, name="House")
    house.xform = QMatrix4x4()
    house.component = True
    house.children = [win]
    other = copy_group(house)
    other.xform = QMatrix4x4()
    other.xform.translate(10, 0, 0)
    return house, other


def test_inside_a_component_every_copy_shows_the_hole():
    house, other = _building()
    assert other.mesh is house.mesh
    assert openings.cut_imported([house, other]) == 1
    assert _area(_front(house.mesh)) == pytest.approx(7.5 - 1.2)
    for g in (house, other):
        assert openings.made(g.children[0])["a"]


def test_inside_a_container_moved_since_the_hole_still_follows():
    house, _other = _building()
    openings.cut_imported([house])
    scene = Scene()
    scene.groups.append(house)
    turn = QMatrix4x4()
    turn.translate(4, 5, 0)
    turn.rotate(90, 0, 0, 1)
    house.xform = turn
    scene.begin_group_edit(house)
    win = house.children[0]
    assert not openings.pending(scene, openings.records(scene))
    history = History(scene)
    assert history.execute(MoveGroupCommand(win, V(0, .5, 0)))
    inv = turn.inverted()[0]
    cut = [f for f in house.mesh.faces if f.holes
           and all(abs(inv.map(p).y()) < 1e-4 for p in f.vertices)]
    assert len(cut) == 1 and len(cut[0].holes) == 1
    xs = [inv.map(p).x() for p in cut[0].holes[0]]
    assert min(xs) == pytest.approx(1.5, abs=1e-4)


# ---- Reading the mark --------------------------------------------------------
_ONE, _TWO = uuid.UUID(int=0x1234 << 64), uuid.UUID(int=0x5678 << 64)


def _model():
    return SimpleNamespace(definitions={
        i: SimpleNamespace(id=i, guid=u.hex.upper())
        for i, u in ((7, _ONE), (9, _TWO))})


def _rec(tag, body):
    return tag + struct.pack("<I", len(body)) + body


def test_the_mark_of_a_2021_file(tmp_path):
    def definition(u, cuts):
        return (_rec(b"\x7d\x15", u.bytes_le) + _rec(b"\x7e\x15", b"Window")
                + _rec(b"\x58\x1b", _rec(b"\x59\x1b", struct.pack("<I", 1))
                       + _rec(b"\x5b\x1b", bytes([cuts]))))
    path = tmp_path / "new.skp"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("model.dat", definition(_ONE, 1) + definition(_TWO, 0))
    assert cutting_definitions(_model(), path) == {7}


@pytest.mark.parametrize("version, block", [("17.0.1", 43), ("8.0.1", 42),
                                            ("6.0.1", 38), ("3.0.1", 35)])
def test_the_mark_of_a_classic_file(tmp_path, version, block):
    def text(s):
        return b"\xff\xfe\xff" + bytes([len(s)]) + s.encode("utf-16-le")

    def definition(u, cuts, thumb):
        fixed = bytearray(block)
        fixed[-14] = cuts
        return (u.bytes_le + text("Window") + text("") + text("")
                + b"\0\0\0\0" + bytes(fixed) + thumb)
    new = b"\xff\xff\x01\x00\x0a\x00CThumbnail"
    path = tmp_path / "old.skp"
    data = (text("Model") + text("{%s}" % version)
            + definition(_TWO, 0, new) + definition(_ONE, 1, b"\x09\x80"))
    path.write_bytes(data)
    assert cutting_definitions(_model(), path) == {7}


def test_a_file_that_cannot_be_read_cuts_nothing(tmp_path):
    path = tmp_path / "other.skp"
    path.write_bytes(b"nothing to see")
    assert cutting_definitions(_model(), path) == set()
    assert cutting_definitions(_model(), tmp_path / "missing.skp") == set()
