# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""One copy of the mesh per state, not one per reader.

An edit used to copy the whole mesh three or four times: History for its
rollback, the command for its undo state (the same model), Push/Pull's
guard (the same model again), a plane rebuild inside a compound that never
asks for its undo, and the result. On a 10 000-face mesh those copies were
a fifth of a line or a push. Here: how many are taken now, and that every
one that went was a copy of a state somebody already held — undo, redo,
the rollback of a failed command and the guard's refusal give the exact
model they gave.
"""
from __future__ import annotations

import gc
import importlib.util
import json
from pathlib import Path

import pytest
from PySide6.QtGui import QVector3D

from core import history as H
from core.edits import build_add_edges
from core.group import Group
from core.history import History, SnapshotCompound, SnapshotMutation
from core.mesh import Mesh
from core.scene import Scene
from tests.test_pushpull_staged_preview import (_frame, _split_top, _start)
from tests.test_pushpull_ux import V, _cube, _push_group, _StubViewport
from tools.pushpull import PushPullTool

_spec = importlib.util.spec_from_file_location(
    "fuzz_motores_handoff",
    Path(__file__).parent.parent / "scripts" / "fuzz_motores.py")
fuzz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fuzz)


def _fp(scene) -> str:
    return json.dumps(fuzz.scene_fingerprint(scene), sort_keys=True)


def _mesh_fp(mesh) -> str:
    return json.dumps(fuzz.mesh_fingerprint(mesh), sort_keys=True)


@pytest.fixture
def copies(monkeypatch):
    """Every capture_state from here on, as the mesh it copied."""
    taken = []
    real = Mesh.capture_state

    def capture_state(self):
        taken.append(self)
        return real(self)

    monkeypatch.setattr(Mesh, "capture_state", capture_state)
    return taken


def _cube_scene():
    scene = Scene()
    hist = History(scene)
    _cube(scene, hist, size=4.0, height=3.0)
    return scene, hist


def _top(scene):
    return next(f for f in scene.faces
                if all(abs(p.z() - 3.0) < 1e-6 for p in f.vertices))


def _push(scene, hist, face, dist, keep_base=False):
    tool = PushPullTool()
    tool.base_face = face
    tool.extrusion = dist
    tool.dragging = True
    tool._anchor = face.centroid()
    tool._normal = face.normal()
    tool._attached, tool._prism_cap = tool._classify_base(scene)
    tool._cap_positions = tool._cap_loop_positions(face)
    tool._keep_base = keep_base
    vp = _StubViewport(scene)
    vp.history = hist
    tool._commit(vp)
    return tool


def _overlapping_rect():
    """A flat drawing with a rectangle, and the command of a second one
    that overlaps it: that one carries a plane rebuild."""
    scene = Scene()
    hist = History(scene)
    for x0 in (10.0, 12.0):
        pts = [V(x0, 0), V(x0 + 4, 0), V(x0 + 4, 4), V(x0, 4)]
        cmd = build_add_edges(
            scene, [(pts[i], pts[(i + 1) % 4]) for i in range(4)])
        if x0 == 10.0:
            assert hist.execute(cmd)
    assert type(cmd) is SnapshotCompound
    inner = [c for c in cmd.inner if type(c) is H.RebuildPlaneFacesCommand]
    assert len(inner) == 1
    return scene, hist, cmd, inner[0]


# ---- how many copies ---------------------------------------------------------

def test_a_draw_with_a_plane_rebuild_copies_the_mesh_twice(copies):
    scene, hist, cmd, _inner = _overlapping_rect()
    before = _fp(scene)
    del copies[:]
    assert hist.execute(cmd)
    # The state before (History's rollback IS the command's undo state)
    # and the result: no third one for the plane rebuild inside.
    assert len(copies) == 2 and all(m is scene.mesh for m in copies)
    after = _fp(scene)
    assert hist.undo() and _fp(scene) == before
    assert hist.redo() and _fp(scene) == after


def test_a_push_on_a_solid_copies_the_mesh_twice(copies):
    scene, hist = _cube_scene()
    del copies[:]
    _push(scene, hist, _top(scene), 1.0)
    # Rollback, undo state and the guard's copy are one; then the result.
    assert len(copies) == 2
    cmd = hist.undo_stack[-1]
    assert type(cmd) is SnapshotMutation
    assert cmd.before is not None and cmd.after is not None
    assert cmd.before is not cmd.after


def test_a_staged_release_copies_the_mesh_once(copies):
    scene, vp, tool = _start(_split_top)
    clean = _fp(scene)
    for d in (0.4, 0.9):
        _frame(tool, vp, d)
    tool.extrusion = 0.9
    shown = _fp(scene)
    del copies[:]
    tool._commit(vp)
    # The staged model is the result: its copy is the only one.
    assert len(copies) == 1
    assert _fp(scene) == shown
    assert vp.history.undo() and _fp(scene) == clean
    assert vp.history.redo() and _fp(scene) == shown


def test_a_staged_release_on_an_active_layer_still_tags_what_it_made():
    from core.layers import Layer, layer_of, set_active
    scene, vp, tool = _start(_split_top)
    scene.layers.append(Layer("Walls"))
    set_active(scene, "Walls")
    old = set(map(id, scene.mesh.faces))
    _frame(tool, vp, 0.7)
    tool.extrusion = 0.7
    tool._commit(vp)
    new = [f for f in scene.mesh.faces if id(f) not in old]
    assert new and any(layer_of(f) == "Walls" for f in new)


# ---- the handed-over copy is the right one -----------------------------------

@pytest.mark.parametrize("make", [
    lambda s: H.MoveVerticesCommand([V(0, 0, 3), V(4, 0, 3)], V(0, 0, 1)),
    lambda s: H.RotateVerticesCommand(
        [V(0, 0, 3), V(4, 0, 3), V(4, 4, 3), V(0, 4, 3)], V(2, 2, 3),
        V(0, 0, 1), 30.0),
    lambda s: H.ScaleVerticesCommand(
        [V(0, 0, 3), V(4, 0, 3), V(4, 4, 3), V(0, 4, 3)], V(2, 2, 3), 0.5),
    lambda s: H.FlipVerticesCommand(
        [QVector3D(v.position) for v in s.mesh.vertices], V(2, 2, 1.5),
        V(1, 0, 0), faces=list(s.mesh.faces)),
    lambda s: H.EraseSelectionCommand([s.mesh.edges[0]]),
    lambda s: H.HealOverlapsCommand(),
    lambda s: H.StitchSolidCommand([V(0, 0, 3)]),
    lambda s: H.SimplifyMeshCommand(1.0),
    lambda s: H.SnapshotMutation(
        lambda sc: sc.mesh.add_face([V(9, 9), V(10, 9), V(10, 10)])),
    lambda s: H.SnapshotImport(
        lambda sc: sc.mesh.add_face([V(9, 9), V(10, 9), V(10, 10)])),
], ids=["move", "rotate", "scale", "flip", "erase", "heal", "stitch",
        "simplify", "mutation", "import"])
def test_undo_and_redo_are_exact_with_one_copy_less(copies, make):
    scene, hist = _cube_scene()
    hist.execute(build_add_edges(scene, [(V(2, 0, 3), V(2, 4, 3))]))
    before = _fp(scene)
    cmd = make(scene)
    assert type(cmd) in H._ROLLBACK_AS_BEFORE
    del copies[:]
    assert hist.execute(cmd)
    after = _fp(scene)
    # One for the state before; one more only if the command keeps its
    # result for redo (the others run again).
    keeps = any(hasattr(cmd, n) for n in ("after", "_after"))
    assert len([m for m in copies if m is scene.mesh]) == (2 if keeps else 1)
    for _ in range(3):
        assert hist.undo() and _fp(scene) == before
        assert hist.redo() and _fp(scene) == after


def test_a_command_run_without_history_takes_its_own_copy(copies):
    scene, _hist = _cube_scene()
    before = _fp(scene)
    cmd = H.MoveVerticesCommand([V(0, 0, 3)], V(0, 0, 1))
    del copies[:]
    cmd.do(scene)
    assert len(copies) == 2
    cmd.undo(scene)
    assert _fp(scene) == before


def test_a_subclass_is_not_handed_the_rollback_copy(copies):
    class Mine(SnapshotMutation):
        def do(self, scene):            # the old signature: no keyword
            scene.mesh.add_edge(V(20, 20), V(21, 20))
            super().do(scene)

    scene, hist = _cube_scene()
    before = _fp(scene)
    cmd = Mine(lambda sc: sc.mesh.add_face([V(9, 9), V(10, 9), V(10, 10)]))
    assert hist.execute(cmd)
    # Its undo state is its own, taken AFTER the edge it drew first.
    assert any(abs(v.position.x() - 20) < 1e-6 for v in cmd.before["vertices"])
    assert hist.undo() and _fp(scene) != before


def test_a_failed_command_is_still_rolled_back(tmp_path):
    scene, hist = _cube_scene()
    hist.error_log = str(tmp_path / "errors.log")
    before = _fp(scene)
    depth = len(hist.undo_stack)

    def mutate(sc):
        sc.mesh.add_face([V(9, 9), V(10, 9), V(10, 10)])
        sc.mesh.move_vertex(sc.mesh.vertices[0], V(0, 0, 5))
        raise RuntimeError("half way")

    for cmd in (SnapshotMutation(mutate), H.SnapshotImport(mutate)):
        assert hist.execute(cmd) is False
        assert "half way" in hist.last_error
        assert _fp(scene) == before and len(hist.undo_stack) == depth


def test_a_mutation_aimed_at_another_mesh_keeps_that_meshs_state(copies):
    """History's rollback copy is of the scene's mesh: a push aimed at a
    closed group must not take it for the group's undo state."""
    scene = Scene()
    inner = Scene()
    _cube(inner, History(inner), size=2.0, height=1.0)
    group = Group(inner.mesh, name="box")
    scene.groups.append(group)
    scene.mesh.add_face([V(10, 10), V(12, 10), V(12, 12), V(10, 12)])
    loose, boxed = _mesh_fp(scene.mesh), _mesh_fp(group.mesh)
    top = next(f for f in group.mesh.faces
               if all(abs(p.z() - 1.0) < 1e-6 for p in f.vertices))
    del copies[:]
    vp = _push_group(scene, group, top, 1.0)
    cmd = vp.history.undo_stack[-1]
    assert cmd.before["faces"] and set(cmd.before["faces"]) <= set(
        group.mesh.faces) | set(cmd.before["faces"])
    assert not set(cmd.before["faces"]) & set(scene.mesh.faces)
    raised = _mesh_fp(group.mesh)
    assert raised != boxed
    assert vp.history.undo()
    assert _mesh_fp(group.mesh) == boxed and _mesh_fp(scene.mesh) == loose
    assert vp.history.redo()
    assert _mesh_fp(group.mesh) == raised and _mesh_fp(scene.mesh) == loose


# ---- the plane rebuild inside a compound -------------------------------------

def test_the_inner_plane_rebuild_keeps_its_snapshot_outside_a_compound():
    scene, hist, cmd, inner = _overlapping_rect()
    assert hist.execute(cmd)
    assert inner.snapshot is None           # never asked for in there
    assert inner.take_snapshot is True      # ...and only in there
    assert "take_snapshot" not in vars(inner)
    before = _fp(scene)
    inner.do(scene)                         # on its own: undoable again
    assert inner.snapshot is not None
    inner.undo(scene)
    assert _fp(scene) == before


def test_a_rebuild_told_not_to_snapshot_is_left_that_way():
    scene, hist, cmd, inner = _overlapping_rect()
    inner.take_snapshot = False             # as Explode sets it
    assert hist.execute(cmd)
    assert vars(inner).get("take_snapshot") is False


# ---- the guard's borrowed copy -----------------------------------------------

def test_the_guard_borrows_a_copy_once_and_only_of_the_model_as_it_stands():
    scene, _hist = _cube_scene()
    mesh = scene.mesh
    tool = PushPullTool()
    snap = mesh.capture_state()
    assert tool._take_guard_loan(mesh) is None          # nothing lent
    tool._lend_guard(mesh, snap)
    assert tool._take_guard_loan(mesh) is snap
    assert tool._take_guard_loan(mesh) is None          # once
    tool._lend_guard(mesh, snap)
    assert tool._take_guard_loan(Mesh()) is None        # another mesh
    assert tool._take_guard_loan(mesh) is None          # ...and it is spent
    tool._lend_guard(mesh, snap)
    mesh.move_vertex(mesh.vertices[0], V(0, 0, 0.5))    # the model moved on
    assert tool._take_guard_loan(mesh) is None
    tool._lend_guard(mesh, None)
    assert tool._guard_loan is None


def test_a_refused_push_gives_back_the_exact_solid(monkeypatch):
    """The guard restores the copy it borrowed from the command."""
    scene, hist = _cube_scene()
    before = _fp(scene)
    depth = len(hist.undo_stack)
    real = PushPullTool._mutate_inner

    def cracked(self, sc, preview=False):
        real(self, sc, preview)
        mesh = self._target_scene(sc).mesh
        mesh.remove_face(mesh.faces[0])                 # leave it open

    monkeypatch.setattr(PushPullTool, "_mutate_inner", cracked)
    tool = _push(scene, hist, _top(scene), 1.0)
    assert tool._guard_loan is None
    assert _fp(scene) == before
    monkeypatch.undo()
    for _ in range(len(hist.undo_stack) - depth):       # a refusal may stack
        hist.undo()
    assert _fp(scene) == before


def test_a_multi_face_push_undoes_and_redoes_exactly():
    scene, hist = _cube_scene()
    hist.execute(build_add_edges(scene, [(V(2, 0, 3), V(2, 4, 3))]))
    tops = [f for f in scene.faces
            if all(abs(p.z() - 3.0) < 1e-6 for p in f.vertices)]
    assert len(tops) == 2
    before = _fp(scene)
    tool = PushPullTool()
    face = tops[0]
    tool.base_face = face
    tool._extra_faces = [tops[1]]
    tool.extrusion = 1.0
    tool.dragging = True
    tool._anchor = face.centroid()
    tool._normal = face.normal()
    tool._attached, tool._prism_cap = tool._classify_base(scene)
    tool._cap_positions = tool._cap_loop_positions(face)
    vp = _StubViewport(scene)
    vp.history = hist
    tool._commit(vp)
    after = _fp(scene)
    assert after != before
    assert max(v.position.z() for v in scene.mesh.vertices) == pytest.approx(4)
    assert hist.undo() and _fp(scene) == before
    assert hist.redo() and _fp(scene) == after


def test_a_face_refused_in_a_multi_push_keeps_the_faces_before_it(
        monkeypatch):
    """Each face's guard restores the model as THAT face found it — not
    the command's undo state, which would take the first face's push
    away with the second's refusal."""
    scene, hist = _cube_scene()
    hist.execute(build_add_edges(scene, [(V(2, 0, 3), V(2, 4, 3))]))
    tops = [f for f in scene.faces
            if all(abs(p.z() - 3.0) < 1e-6 for p in f.vertices)]
    real = PushPullTool._mutate_inner
    runs = []

    def second_cracks(self, sc, preview=False):
        real(self, sc, preview)
        runs.append(1)
        if len(runs) == 2:
            mesh = self._target_scene(sc).mesh
            mesh.remove_face(mesh.faces[0])

    monkeypatch.setattr(PushPullTool, "_mutate_inner", second_cracks)
    tool = PushPullTool()
    face = tops[0]
    tool.base_face = face
    tool._extra_faces = [tops[1]]
    tool.extrusion = 1.0
    tool.dragging = True
    tool._anchor = face.centroid()
    tool._normal = face.normal()
    tool._attached, tool._prism_cap = tool._classify_base(scene)
    tool._cap_positions = tool._cap_loop_positions(face)
    vp = _StubViewport(scene)
    vp.history = hist
    tool._commit(vp)
    assert len(runs) >= 2
    zs = sorted({round(v.position.z(), 6) for v in scene.mesh.vertices})
    assert zs == [0.0, 3.0, 4.0]            # the first half went up, alone
    from core.orient import is_closed
    assert is_closed(scene.mesh)


# ---- the copy itself ---------------------------------------------------------

_KEYS = ["vertices", "edges", "faces", "registry", "vpos", "vedges", "efaces",
         "esoft", "ehidden", "elayer", "ecurve", "epoly", "floop", "fholes",
         "fattrs", "finterior"]


def test_the_snapshot_is_the_dict_extensions_know():
    scene, _hist = _cube_scene()
    mesh = scene.mesh
    snap = mesh.capture_state()
    assert type(snap) is dict and list(snap) == _KEYS
    assert snap["vertices"] == mesh.vertices
    assert snap["vertices"] is not mesh.vertices
    v, e, f = mesh.vertices[0], mesh.edges[0], mesh.faces[0]
    assert snap["vpos"][v] == v.position and snap["vpos"][v] is not v.position
    assert snap["vedges"][v] == v.edges and snap["vedges"][v] is not v.edges
    assert snap["efaces"][e] == e.faces and snap["efaces"][e] is not e.faces
    assert snap["floop"][f] == f.loop and snap["floop"][f] is not f.loop
    assert snap["fattrs"][f] == f.attrs and snap["fattrs"][f] is not f.attrs
    assert snap == mesh.capture_state()         # compared by the group edit


@pytest.mark.parametrize("enabled", [True, False])
def test_copying_and_restoring_leave_the_collector_as_it_was(enabled):
    scene, _hist = _cube_scene()
    mesh = scene.mesh
    was = gc.isenabled()
    try:
        gc.enable() if enabled else gc.disable()
        snap = mesh.capture_state()
        assert gc.isenabled() is enabled
        mesh.restore_state(snap)
        assert gc.isenabled() is enabled
        with pytest.raises(KeyError):
            mesh.restore_state({})              # a broken snapshot
        assert gc.isenabled() is enabled
    finally:
        gc.enable() if was else gc.disable()


def test_a_do_put_on_the_class_by_someone_else_gets_the_plain_call(monkeypatch):
    """An extension or a test that replaces ``do`` on one of these classes
    wrote it as ``do(self, scene)``: execute must not hand it the rollback
    snapshot (a TypeError turned every such command into a failure)."""
    scene = Scene()
    scene.mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                         QVector3D(1, 1, 0), QVector3D(0, 1, 0)])
    hist = History(scene)
    seen = []
    monkeypatch.setattr(H.SimplifyMeshCommand, "do",
                        lambda self, scene: seen.append(scene))
    assert hist.execute(H.SimplifyMeshCommand(1.0)), hist.last_error
    assert seen == [scene]

    def refuse(self, scene):
        raise H.CommandRejected("no")
    monkeypatch.setattr(H.SimplifyMeshCommand, "do", refuse)
    assert not hist.execute(H.SimplifyMeshCommand(1.0))
    assert hist.last_rejected == "no" and hist.last_error is None
