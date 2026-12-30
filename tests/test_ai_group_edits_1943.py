# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What a script changes INSIDE groups is part of its undo step (#1943).

``run_python`` moving a vertex of a group's mesh, or a group from one parent
to another, answered «changed: False», left no undo step — Ctrl+Z took the
step before it instead — and a script that raised kept those edits under
«the document is unchanged»."""
from __future__ import annotations

import copy

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import ai
from core.group import Group
from core.history import History, MoveGroupCommand
from core.mesh import DeferredMesh, Mesh, WatchedMesh
from core.scene import Scene


class _Viewport:
    def __init__(self):
        self.scene = Scene()
        self.history = History(self.scene)

    def notify_scene_changed(self):
        pass


@pytest.fixture
def vp(monkeypatch, tmp_path):
    monkeypatch.setattr(History, "error_log", str(tmp_path / "errors.log"))
    return _Viewport()


def _run(vp, code):
    result = ai.run_transactional(vp, code, {"__name__": "__ai__"})
    assert not any(type(g.mesh) is WatchedMesh for g in vp.scene.groups)
    return result


def _box(vp, name="Test", x=0):
    r = _run(vp, f"box(({x}, 0, 0), (1, 1, 1), name={name!r})")
    assert r["error"] is None and r["changed"]
    return next(g for g in vp.scene.groups if g.name == name)


def _points(mesh):
    return [v.position.toTuple() for v in mesh.vertices]


MOVE = ("g = [x for x in groups if x.name == 'Test'][0]\n"
        "v = next(iter(g.mesh.vertices))\n"
        "g.mesh.move_vertex(v, QVector3D(0, 0, 0.5))\n")


def test_the_three_calls_of_the_report(vp):
    g = _box(vp)
    before = _points(g.mesh)
    steps = len(vp.history.undo_stack)

    assert _run(vp, MOVE)["changed"] is True
    moved = _points(g.mesh)
    assert moved != before and len(vp.history.undo_stack) == steps + 1

    r = _run(vp, MOVE + "raise RuntimeError('fail after edit')")
    assert r["changed"] is False
    assert r["error"] == "RuntimeError: fail after edit"
    assert _points(g.mesh) == moved
    assert len(vp.history.undo_stack) == steps + 1

    vp.history.undo()
    assert vp.scene.groups == [g] and _points(g.mesh) == before
    vp.history.redo()
    assert _points(g.mesh) == moved


@pytest.mark.parametrize("edit", [
    "m.remove_face(m.faces[0])",
    "m.add_face([QVector3D(5,0,0), QVector3D(6,0,0), QVector3D(6,1,0)])",
    "m.faces[0].attrs['color'] = (1.0, 0.0, 0.0)",
    "m.edges[0].soft = True",
    "m.edges[0].material = {'color': (1.0, 0.0, 0.0)}",
])
def test_every_mesh_edit_is_a_step(vp, edit):
    g = _box(vp)

    def look():
        state = g.mesh.capture_state()
        return copy.copy(state), [e.material for e in g.mesh.edges]

    before, serial = look(), g.mesh._mut_serial
    r = _run(vp, f"m = groups[0].mesh\n{edit}")
    assert r["error"] is None and r["changed"]
    after = look()
    assert after != before and g.mesh._mut_serial > serial
    vp.history.undo()
    assert look() == before
    vp.history.redo()
    assert look() == after
    vp.history.undo()
    assert _run(vp, f"m = groups[0].mesh\n{edit}\n1/0")["error"].startswith(
        "ZeroDivisionError")
    assert look() == before


def test_a_vertex_held_from_an_earlier_run(vp):
    """``move_vertex`` writes the position before it reads the mesh."""
    g = _box(vp)
    scope = {"__name__": "__ai__"}
    ai.run_transactional(vp, "v = groups[0].mesh.vertices[0]\n"
                             "m = groups[0].mesh", scope)
    before = _points(g.mesh)
    r = ai.run_transactional(vp, "m.move_vertex(v, QVector3D(0,0,1))", scope)
    assert r["changed"]
    vp.history.undo()
    assert _points(g.mesh) == before


def test_looking_is_no_step_and_copies_only_what_it_looks_at(
        vp, monkeypatch):
    a, b = _box(vp, "A"), _box(vp, "B", x=3)
    taken = []
    real = Mesh.capture_state
    monkeypatch.setattr(Mesh, "capture_state",
                        lambda self: taken.append(self) or real(self))
    steps = len(vp.history.undo_stack)
    assert _run(vp, "print(len(groups[0].mesh.faces))")["changed"] is False
    assert len(vp.history.undo_stack) == steps
    assert any(m is a.mesh for m in taken)
    assert not any(m is b.mesh for m in taken)
    assert type(b.mesh) is Mesh


def test_a_deferred_mesh_is_only_built_when_the_script_edits_it(vp):
    def build(mesh):
        mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                       QVector3D(1, 1, 0)])

    g = Group(name="Lazy")
    assert DeferredMesh.defer(g.mesh, build, 1)
    vp.scene.groups.append(g)
    assert _run(vp, "print(groups[0].name)")["changed"] is False
    assert type(g.mesh) is DeferredMesh
    assert _run(vp, "m = groups[0].mesh\n"
                    "m.move_vertex(m.vertices[0], QVector3D(0,0,1))"
                )["changed"]
    vp.history.undo()
    assert g.mesh.vertices[0].position == QVector3D(0, 0, 0)
    assert len(g.mesh.faces) == 1


def _tree(vp):
    """Two containers, with one part each."""
    for name, x in (("P", 0), ("Q", 5)):
        part = _box(vp, f"part {name}", x)
        vp.scene.groups.remove(part)
        holder = Group(name=name)
        holder.adopt([part])
        vp.scene.groups.append(holder)
    return vp.scene.groups


def test_moving_a_group_between_parents(vp):
    p, q = _tree(vp)
    part, other = p.children[0], q.children[0]
    lists = p.children, q.children
    code = "p, q = groups\nq.children.insert(0, p.children.pop())\n"
    assert _run(vp, code)["changed"]
    assert p.children == [] and q.children == [part, other]
    vp.history.undo()
    assert p.children == [part] and q.children == [other]
    assert p.children is lists[0] and q.children is lists[1]
    vp.history.redo()
    assert p.children == [] and q.children == [part, other]
    vp.history.undo()
    assert _run(vp, code + "boom")["error"].startswith("NameError")
    assert p.children == [part] and q.children == [other]


def test_a_group_moved_into_a_new_container(vp):
    p, q = _tree(vp)
    part = p.children[0]
    assert _run(vp, "a = Group(name='Archive')\n"
                    "a.adopt([groups[0].children.pop()])\n"
                    "groups.append(a)")["changed"]
    vp.history.undo()
    assert vp.scene.groups == [p, q] and p.children == [part]
    vp.history.redo()
    assert p.children == [] and vp.scene.groups[2].children == [part]


def test_group_fields_nested_ones_too(vp):
    p, _q = _tree(vp)
    part = p.children[0]
    old = part.name
    code = ("c = groups[0].children[0]\n"
            "c.name = 'New'\nc.layer = 'Walls'\n"
            "c.material = {'color': (1.0, 0.0, 0.0)}\n"
            "groups[0].xform.translate(1, 2, 3)\n")     # turned in place
    for tail in ("", "1/0"):
        r = _run(vp, code + tail)
        assert r["changed"] is (tail == "")
        if not tail:
            assert part.name == "New" and p.xform != QMatrix4x4()
            vp.history.undo()
        assert (part.name, part.layer, part.material) == (old, None, None)
        assert p.xform == QMatrix4x4()


def test_undo_after_the_container_was_opened(vp):
    """Opening a container pushes its matrix into its parts: undo then
    moves it back from there, as undoing a Move does."""
    from core.group import world_mesh
    p, _q = _tree(vp)
    _run(vp, "groups[0].xform.translate(1, 2, 3)")
    start = _points(world_mesh(p))
    _run(vp, "groups[0].xform.translate(10, 0, 0)")
    vp.scene.begin_group_edit(p)
    vp.scene.end_group_edit()
    vp.history.undo()
    assert _points(world_mesh(p)) == start


def test_the_open_group_and_a_closed_one(vp):
    a, b = _box(vp, "A"), _box(vp, "B", x=3)
    before = _points(a.mesh), _points(b.mesh)
    vp.scene.begin_group_edit(a)
    assert _run(vp, "for g in groups:\n"
                    "    g.mesh.move_vertex(g.mesh.vertices[0],"
                    " QVector3D(0,0,1))")["changed"]
    vp.scene.end_group_edit()
    vp.history.undo()
    assert (_points(a.mesh), _points(b.mesh)) == before


def test_a_command_the_script_runs_is_not_undone_twice(vp):
    """It is a step of the history already."""
    g = _box(vp)
    before = _points(g.mesh)
    scope = {"__name__": "__ai__", "Move": MoveGroupCommand}
    ai.run_transactional(
        vp, "viewport.history.execute(Move(groups[0], QVector3D(2,0,0)))",
        scope)
    assert _points(g.mesh) != before
    vp.history.undo()
    assert _points(g.mesh) == before


def test_a_component_edited_through_one_copy(vp):
    g = _box(vp)
    g.xform = QMatrix4x4()
    twin = Group(g.mesh, name="Twin")
    twin.xform = QMatrix4x4()
    vp.scene.groups.append(twin)
    before = _points(g.mesh)
    assert _run(vp, MOVE)["changed"]
    vp.history.undo()
    assert twin.mesh is g.mesh and _points(g.mesh) == before
