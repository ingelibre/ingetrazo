# SPDX-License-Identifier: GPL-3.0-or-later
"""#2033: persistent, opt-in face identity through editing and IGZ storage."""
import json
import zipfile

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core.edits import build_add_edges
from core.group import Group, copy_group, transformed_mesh
from core.history import (DeleteFaceCommand, ExplodeGroupCommand, History,
                          MakeGroupCommand, MoveVerticesCommand)
from core.mesh import DeferredMesh, Mesh
from core.scene import Scene
from formats import igz
from tests.test_face_attrs import _cube_scene, _top
from tests.test_fuzz_engine import _draw_rect, _push


def rectangle(mesh, x=0, width=4):
    return mesh.add_face([V(x, 0, 0), V(x + width, 0, 0),
                          V(x + width, 4, 0), V(x, 4, 0)])


def assert_unique(scene):
    uids = [f.uid for m in scene._identity_meshes() for f in m.faces if f.uid]
    assert len(uids) == len(set(uids))


def test_identity_is_opt_in_and_lookup_rejects_foreign_or_deleted_faces():
    scene = Scene()
    face = rectangle(scene.mesh)
    assert face.uid is None
    assert 'face_uids' not in igz._mesh_json(scene.mesh)
    before = scene.version
    uid = scene.ensure_uid(face)
    assert len(uid) == 32
    assert scene.version == before + 1
    assert scene.ensure_uid(face) == uid
    assert scene.version == before + 1
    assert scene.find_by_uid(uid) is face
    assert scene.find_by_uid('missing') is None
    with pytest.raises(ValueError):
        scene.ensure_uid(rectangle(Mesh()))
    with pytest.raises(TypeError):
        scene.ensure_uid(scene.mesh.edges[0])
    hist = History(scene)
    hist.execute(DeleteFaceCommand(face))
    assert scene.find_by_uid(uid) is None
    with pytest.raises(ValueError):
        scene.ensure_uid(face)
    hist.undo()
    assert scene.find_by_uid(uid) is face
    hist.redo()
    assert scene.find_by_uid(uid) is None


def test_snapshot_and_identity_assignment_are_undoable():
    scene = Scene()
    face = rectangle(scene.mesh)
    before = scene.mesh.capture_state()
    assert "fuids" not in before
    uid = scene.ensure_uid(face)
    assert not scene.mesh.matches_state(before)
    after = scene.mesh.capture_state()
    assert after["fuids"] == {face: uid}
    scene.mesh.restore_state(before)
    assert face.uid is None
    assert scene.find_by_uid(uid) is None
    scene.mesh.restore_state(after)
    assert scene.find_by_uid(uid) is face


def test_move_and_pushpull_keep_identity():
    scene, hist, _ = _cube_scene()
    cap = _top(scene, 3)
    uid = scene.ensure_uid(cap)
    assert _push(scene, hist, cap, 1)
    assert scene.find_by_uid(uid) is _top(scene, 4)
    hist.undo()
    assert scene.find_by_uid(uid) is not None
    hist.redo()
    assert scene.find_by_uid(uid) is _top(scene, 4)
    assert_unique(scene)


def test_extruded_subface_continues_on_cap_only():
    scene, hist, user = _cube_scene()
    _draw_rect(scene, hist, [V(1, 1, 3), V(2, 1, 3), V(2, 2, 3), V(1, 2, 3)], user)
    face = next(f for f in scene.mesh.faces if not f.holes and
                all(p.z() == 3 for p in f.vertices) and f.area() < 2)
    uid = scene.ensure_uid(face)
    assert _push(scene, hist, face, 1 if face.normal().z() > 0 else -1)
    assert scene.find_by_uid(uid) is _top(scene, 4)
    assert_unique(scene)


@pytest.mark.parametrize('x', [1, 3])
def test_drawn_line_split_keeps_largest_piece_and_undo(x):
    scene = Scene()
    original = rectangle(scene.mesh)
    uid = scene.ensure_uid(original)
    hist = History(scene)
    hist.execute(build_add_edges(scene, [(V(x, 0, 0), V(x, 4, 0))]))
    assert not hist.last_error
    assert len(scene.mesh.faces) == 2
    survivor = scene.find_by_uid(uid)
    assert survivor is not None
    assert survivor.net_area() == 12
    assert_unique(scene)
    hist.undo()
    assert scene.find_by_uid(uid) is original
    hist.redo()
    assert scene.find_by_uid(uid).net_area() == 12
    assert_unique(scene)


def test_autofold_keeps_one_continuation():
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = History(scene)
    hist.execute(MoveVerticesCommand([V(4, 4, 0)], V(0, 0, 1)))
    assert not hist.last_error
    assert len(scene.mesh.faces) == 2
    assert scene.find_by_uid(uid) is not None
    assert_unique(scene)


def test_merge_keeps_dominant_identity_even_without_paint():
    scene = Scene()
    big = rectangle(scene.mesh, width=3)
    small = rectangle(scene.mesh, x=3, width=1)
    big_uid, small_uid = scene.ensure_uid(big), scene.ensure_uid(small)
    merged = scene.mesh.dissolve_coplanar_region([small, big])
    assert scene.find_by_uid(big_uid) is merged
    assert scene.find_by_uid(small_uid) is None
    assert_unique(scene)


@pytest.mark.parametrize('component', [False, True])
def test_group_explode_and_open_context_keep_identity(component):
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = History(scene)
    make = MakeGroupCommand([face], list(scene.mesh.edges), component=component)
    hist.execute(make)
    assert not hist.last_error
    assert scene.find_by_uid(uid) in make.group.mesh.faces
    scene.begin_group_edit(make.group)
    assert scene.find_by_uid(uid) in scene.mesh.faces
    scene.end_group_edit()
    assert scene.find_by_uid(uid) in make.group.mesh.faces
    hist.execute(ExplodeGroupCommand(make.group))
    assert not hist.last_error
    assert scene.find_by_uid(uid) in scene.mesh.faces
    assert_unique(scene)
    hist.undo()
    assert scene.find_by_uid(uid) in make.group.mesh.faces


def test_group_copy_is_anonymous_but_shared_component_retains_definition_ids():
    scene = Scene()
    group = Group()
    face = rectangle(group.mesh)
    scene.groups.append(group)
    uid = scene.ensure_uid(face)
    duplicate = copy_group(group, V(10, 0, 0))
    assert duplicate.mesh.faces[0].uid is None
    group.xform = QMatrix4x4()
    duplicate = copy_group(group, V(10, 0, 0))
    assert duplicate.uid != group.uid
    assert duplicate.mesh is group.mesh
    assert duplicate.mesh.faces[0].uid == uid
    scene.groups.append(duplicate)
    hist = History(scene)
    hist.execute(ExplodeGroupCommand(group))
    assert not hist.last_error
    assert all(f.uid is None for f in scene.mesh.faces)
    assert scene.find_by_uid(uid) is face


@pytest.mark.parametrize('bulk', [False, True])
def test_transformed_mesh_preserves_identity_only_when_requested(bulk):
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    if bulk:
        for i in range(130):
            rectangle(scene.mesh, x=10 + i * 5)
    transform = QMatrix4x4()
    transform.translate(3, 5, 7)
    assert transformed_mesh(scene.mesh, transform).faces[0].uid == uid
    assert all(f.uid is None for f in transformed_mesh(
        scene.mesh, transform, preserve_uids=False).faces)


@pytest.mark.parametrize('binary', [False, True])
@pytest.mark.parametrize('deferred', [False, True])
def test_igz_roundtrip_and_lazy_resave(tmp_path, monkeypatch, binary, deferred):
    from core import _native
    monkeypatch.setattr(_native, 'wanted', lambda: deferred)
    if binary:
        monkeypatch.setattr(igz, '_LARGE_DOCUMENT', 0)
        monkeypatch.setattr(igz, '_BULK_MIN', 1)
    scene = Scene()
    faces = [rectangle(scene.mesh, x=i * 5) for i in range(3)]
    for face in faces:
        face.attrs = {'color': [1, 0, 0]}
    ids = [scene.ensure_uid(f) for f in faces[:2]]
    path = tmp_path / 'identity.igz'
    igz.save_scene(scene, path)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            block = json.loads(archive.read('document.json'))['scene']
    else:
        block = json.loads(path.read_text(encoding='utf-8'))['scene']
    assert block['face_uids'] == [[0, ids[0]], [1, ids[1]]]
    if binary:
        assert len(block['geom']['face_attrs']) == 1
    loaded = Scene()
    igz.load_into(loaded, path)
    if deferred:
        assert isinstance(loaded.mesh, DeferredMesh)
        assert loaded.find_by_uid('missing') is None
        assert isinstance(loaded.mesh, DeferredMesh)
    # Save again before lookup materializes the deferred geometry.
    second = tmp_path / 'second.igz'
    igz.save_scene(loaded, second)
    reopened = Scene()
    igz.load_into(reopened, second)
    for uid in ids:
        assert loaded.find_by_uid(uid) is not None
        assert reopened.find_by_uid(uid) is not None
    assert loaded.mesh.faces[2].uid is None
    assert_unique(loaded)


def test_malformed_identity_metadata_does_not_alias_faces():
    scene = Scene()
    rectangle(scene.mesh)
    rectangle(scene.mesh, x=5)
    payload = igz._mesh_json(scene.mesh)
    payload['face_uids'] = [[0, 'a'], [1, 'a'], [-1, 'b'], [999, 'c'],
                            [False, 'd'], [1, None], ['bad'], [1, 'e']]
    mesh = Mesh()
    igz._load_mesh(mesh, payload)
    assert [f.uid for f in mesh.faces] == ['a', 'e']


def test_move_rotate_scale_and_paint_keep_identity():
    from core.history import RotateVerticesCommand, ScaleVerticesCommand
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = History(scene)
    hist.execute(MoveVerticesCommand(face.vertices, V(2, 3, 5)))
    assert scene.find_by_uid(uid) is face
    hist.execute(RotateVerticesCommand(face.vertices, V(), V(0, 0, 1), 90))
    assert scene.find_by_uid(uid) is face
    hist.execute(ScaleVerticesCommand(face.vertices, V(), 2))
    assert scene.find_by_uid(uid) is face
    face.attrs['color'] = [0, 1, 0]
    assert scene.find_by_uid(uid) is face
    assert not hist.last_error
    assert_unique(scene)


def test_loose_face_copy_and_array_have_no_identity():
    from tests.test_move_copy_exact_mesh_1087 import _copy
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = _copy(scene, [V(10, 0, 0), V(20, 0, 0)])
    assert scene.find_by_uid(uid) is face
    assert sum(f.uid is None for f in scene.mesh.faces) == 2
    hist.undo()
    assert scene.find_by_uid(uid) is face
    hist.redo()
    assert_unique(scene)


def test_multiple_cuts_do_not_duplicate_or_drop_identity():
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = History(scene)
    hist.execute(build_add_edges(scene, [(V(1, 0, 0), V(1, 4, 0)),
                                        (V(0, 1, 0), V(4, 1, 0))]))
    assert not hist.last_error
    assert len(scene.mesh.faces) == 4
    assert scene.find_by_uid(uid).net_area() == 9
    assert_unique(scene)


def test_keep_base_push_leaves_identity_on_base():
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    hist = History(scene)
    assert _push(scene, hist, face, 2, keep_base=True)
    assert scene.find_by_uid(uid) is face
    assert_unique(scene)


def test_nested_hidden_groups_are_searchable():
    scene = Scene()
    child = Group()
    parent = Group()
    parent.children.append(child)
    parent.hidden = True
    scene.groups.append(parent)
    face = rectangle(child.mesh)
    uid = scene.ensure_uid(face)
    assert scene.find_by_uid(uid) is face


def test_identity_survives_group_igz_roundtrip(tmp_path):
    scene = Scene()
    group = Group()
    scene.groups.append(group)
    uid = scene.ensure_uid(rectangle(group.mesh))
    path = tmp_path / 'group.igz'
    igz.save_scene(scene, path)
    loaded = Scene()
    igz.load_into(loaded, path)
    assert loaded.find_by_uid(uid) in loaded.groups[0].mesh.faces


def test_full_planar_rebuild_keeps_identity():
    from core.history import RebuildPlanarFacesCommand
    scene = Scene()
    face = rectangle(scene.mesh)
    uid = scene.ensure_uid(face)
    scene.mesh.add_edge(V(1, 0, 0), V(1, 4, 0))
    hist = History(scene)
    hist.execute(RebuildPlanarFacesCommand())
    assert not hist.last_error
    assert scene.find_by_uid(uid).net_area() == 12
    assert_unique(scene)
    hist.undo()
    assert scene.find_by_uid(uid) is face


def test_make_unique_does_not_duplicate_definition_identity():
    scene = Scene()
    group = Group()
    group.xform = QMatrix4x4()
    scene.groups.append(group)
    uid = scene.ensure_uid(rectangle(group.mesh))
    duplicate = copy_group(group, V(10, 0, 0))
    scene.groups.append(duplicate)
    duplicate.make_unique()
    assert duplicate.mesh is not group.mesh
    assert duplicate.mesh.faces[0].uid is None
    assert scene.find_by_uid(uid) is group.mesh.faces[0]
    assert_unique(scene)
