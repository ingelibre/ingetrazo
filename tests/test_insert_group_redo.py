# SPDX-License-Identifier: GPL-3.0-or-later
"""Redoing the insertion of a group goes back where it went the first time.

Entering the new group, undoing its creation from inside it and redoing it
put the group inside itself (a group that is its own child: endless loops,
a frozen window); and a group inserted in a moved container came back
moved a second time."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core.group import Group  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.scene import Scene  # noqa: E402


def _box(name="Box"):
    g = Group(name=name)
    g.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    return g


def _holds(group, target):
    stack = list(group.children or ())
    while stack:
        g = stack.pop()
        if g is target:
            return True
        stack.extend(g.children or ())
    return False


def test_redo_from_inside_the_undone_group_does_not_nest_it_in_itself():
    scene = Scene()
    history = History(scene)
    g = _box()
    history.execute(InsertGroupCommand(g))
    scene.edit_group = g            # double-click into it
    history.undo()                  # its creation undone, still «inside»
    history.redo()
    assert not _holds(g, g)
    assert g in scene.groups


def test_redo_inside_a_moved_container_keeps_the_place():
    scene = Scene()
    history = History(scene)
    box = _box("Container")
    t = QMatrix4x4()
    t.translate(5, 0, 0)
    box.xform = t
    box.children = []
    history.execute(InsertGroupCommand(box))
    scene.edit_group = box
    inner = _box("Inner")
    m = QMatrix4x4()
    m.translate(6, 0, 0)            # world position
    inner.xform = m
    history.execute(InsertGroupCommand(inner))
    first = inner.xform.map(V(0, 0, 0))
    assert abs(first.x() - 1.0) < 1e-9          # in the container's space
    history.undo()
    history.redo()
    again = inner.xform.map(V(0, 0, 0))
    assert abs(again.x() - first.x()) < 1e-9
    assert inner in box.children
