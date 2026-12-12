# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Make Group / Make Component inside a PLAIN group that has been moved (it
has a matrix, so it opens on a world copy like a component instance) did
nothing: the «inside a component» guard took any open copy for a shared
definition. Only real components refuse; everything else makes its group
into the open one, undo and redo included."""
from __future__ import annotations

from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core import outliner
from core.group import Group, world_mesh
from core.mesh import Mesh
from tests.test_make_group_inside import _window, _close, _quad


def _two_quads():
    m = _quad(size=2.0)
    m.add_face([V(5, 0, 0), V(6, 0, 0), V(6, 1, 0), V(5, 1, 0)])
    return m


def _moved(name, mesh, dx=3.0, component=False):
    g = Group(mesh, name=name)
    xf = QMatrix4x4()
    xf.translate(dx, 0.0, 0.0)
    g.xform = xf
    g.component = component
    return g


def _far_face(scene):
    return [f for f in scene.mesh.faces
            if min(v.position.x() for v in f.loop) >= 5][0]


def _xs(group):
    return sorted(round(v.position.x(), 6) for v in world_mesh(group).vertices)


def _make_component(win, name="Pieza"):
    from views import prompts
    orig = prompts.get_text
    prompts.get_text = lambda *a, text="", **k: (name, True)
    try:
        win._on_make_component()
    finally:
        prompts.get_text = orig


def test_moved_plain_group_is_not_a_component_context():
    win = _window()
    try:
        scene = win.viewport.scene
        g = _moved("G", _two_quads())
        scene.groups.append(g)
        win.viewport.begin_group_edit(g)
        assert scene.edit_group is g
    finally:
        _close(win)


def test_make_group_inside_a_moved_group_and_undo_redo():
    win = _window()
    try:
        scene = win.viewport.scene
        g = _moved("G", _two_quads())
        scene.groups.append(g)
        win.viewport.begin_group_edit(g)
        scene.selection.clear()
        scene.selection.add(_far_face(scene))
        win._on_make_group()
        assert len(g.children) == 1 and not g.children[0].is_component()
        assert len(scene.mesh.faces) == 1
        # leaving keeps it, where it was in the world
        win.viewport.end_group_edit()
        assert len(g.children) == 1
        wm = [(c, m) for c, m in scene.placements() if c is g.children[0]]
        assert wm, "the new group is placed in the model"
        c, m = wm[0]
        xs = sorted(round(m.map(v.position).x(), 6) if m is not None
                    else round(v.position.x(), 6) for v in c.mesh.vertices)
        assert xs == [8.0, 8.0, 9.0, 9.0]       # moved 3 + drawn at 5..6
        win.viewport.history.undo()
        win.viewport.history.redo()
        assert len(g.children) == 1
    finally:
        _close(win)


def test_make_component_inside_a_moved_group():
    win = _window()
    try:
        scene = win.viewport.scene
        g = _moved("G", _two_quads())
        scene.groups.append(g)
        win.viewport.begin_group_edit(g)
        scene.selection.clear()
        scene.selection.add(_far_face(scene))
        _make_component(win)
        comps = [c for c in g.children if c.is_component()]
        assert [c.name for c in comps] == ["Pieza"]
        assert scene.groups == [g]
    finally:
        _close(win)


def test_nested_moved_groups_make_group_in_the_inner_one():
    win = _window()
    try:
        scene = win.viewport.scene
        inner = _moved("Inner", _two_quads(), dx=1.0)
        outer = Group(_quad(x=20.0), name="Outer")
        outer.xform = QMatrix4x4()
        outer.component = False
        outer.children = [inner]
        scene.groups.append(outer)
        win.viewport.begin_group_edit(outer)
        win.viewport.begin_group_edit(inner)
        assert scene.edit_group is inner
        scene.selection.clear()
        scene.selection.add(_far_face(scene))
        win._on_make_group()
        assert len(inner.children) == 1
        assert outer.children == [inner]
        assert len(scene.mesh.faces) == 1
        win.viewport.history.undo()
        assert inner.children == [] and len(scene.mesh.faces) == 2
        win.viewport.history.redo()
        assert len(inner.children) == 1
    finally:
        _close(win)


def test_make_group_inside_an_open_component_reaches_every_copy():
    """The report: a component (a floor of a building) edited on its own
    takes new groups, and every copy gets them where it stands."""
    from core.group import copy_group
    win = _window()
    try:
        scene = win.viewport.scene
        a = _moved("Planta", _two_quads(), dx=0.0, component=True)
        b = copy_group(a, V(30, 0, 0))
        scene.groups.extend([a, b])
        win.viewport.begin_group_edit(a)
        scene.selection.clear()
        scene.selection.add(_far_face(scene))
        win._on_make_group()
        assert len(a.children) == 1
        win.viewport.end_group_edit()

        def kids_x(top):
            return sorted(round(m.map(v.position).x(), 6)
                          if m is not None else round(v.position.x(), 6)
                          for c, m in scene.placements()
                          if c.name.startswith("Group") for v in c.mesh.vertices)
        assert len(a.children) == 1 and len(b.children) == 1
        assert a.is_component() and b.is_component()
        xs = kids_x(a)
        assert xs == [5.0, 5.0, 6.0, 6.0, 35.0, 35.0, 36.0, 36.0]
        win.viewport.history.undo()
        assert not a.children and not b.children
        assert len(a.mesh.faces) == 2 and len(b.mesh.faces) == 2
        win.viewport.history.redo()
        assert len(a.children) == 1 and len(b.children) == 1
    finally:
        _close(win)


def test_make_component_inside_an_open_component():
    win = _window()
    try:
        scene = win.viewport.scene
        a = _moved("Planta", _two_quads(), dx=0.0, component=True)
        scene.groups.append(a)
        win.viewport.begin_group_edit(a)
        scene.selection.clear()
        scene.selection.add(_far_face(scene))
        _make_component(win, "Ventana")
        assert [c.name for c in a.children] == ["Ventana"]
        assert a.children[0].is_component()
        win.viewport.end_group_edit()
        assert [c.name for c in a.children] == ["Ventana"]
    finally:
        _close(win)
