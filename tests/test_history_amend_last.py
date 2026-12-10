# SPDX-License-Identifier: GPL-3.0-or-later
"""Amending the last undo step (#1881): a light result at once, the full
one a moment later, in ONE undo step."""
from PySide6.QtGui import QVector3D as V

from core.history import History, SnapshotImport
from core.scene import Scene


def _square(z):
    def mutate(scene):
        scene.mesh.add_face([V(0, 0, z), V(1, 0, z), V(1, 1, z), V(0, 1, z)])
    return mutate


def _faces(scene):
    return sorted(round(f.vertices[0].z(), 6) for f in scene.loose_mesh.faces)


def test_one_undo_takes_both_and_redo_brings_both():
    s = Scene()
    h = History(s)
    light = SnapshotImport(_square(0.0))
    assert h.execute(light)
    assert h.amend_last(light, SnapshotImport(_square(1.0)))
    assert _faces(s) == [0.0, 1.0]
    assert len(h.undo_stack) == 1
    assert h.undo() and _faces(s) == []
    assert h.redo() and _faces(s) == [0.0, 1.0]
    assert h.undo() and _faces(s) == []


def test_refused_when_another_step_came_in_between_or_undone():
    s = Scene()
    h = History(s)
    first = SnapshotImport(_square(0.0))
    h.execute(first)
    h.execute(SnapshotImport(_square(2.0)))
    assert not h.amend_last(first, SnapshotImport(_square(1.0)))
    assert _faces(s) == [0.0, 2.0]
    h.undo()
    h.undo()
    assert not h.amend_last(first, SnapshotImport(_square(1.0)))
    assert _faces(s) == []


def test_a_failing_amendment_is_rolled_back_and_the_step_stays(tmp_path):
    s = Scene()
    h = History(s)
    light = SnapshotImport(_square(0.0))
    h.execute(light)

    def bad(scene):
        scene.mesh.add_face([V(0, 0, 5), V(1, 0, 5), V(1, 1, 5)])
        raise ValueError("boom")
    h.error_log = str(tmp_path / "errors.log")
    assert not h.amend_last(light, SnapshotImport(bad))
    assert _faces(s) == [0.0]
    assert h.undo_stack == [light]
    assert h.undo() and _faces(s) == []


def test_extension_app_amend_last_wraps_a_function():
    from views.extension_api import ExtensionApp

    class _VP:
        def __init__(self):
            self.scene = Scene()
            self.history = History(self.scene)
            self.notified = 0

        def notify_scene_changed(self):
            self.notified += 1

    class _Holder:
        viewport = _VP()

    holder = _Holder()
    vp = holder.viewport
    cmd = SnapshotImport(_square(0.0))
    vp.history.execute(cmd)
    assert ExtensionApp.amend_last.__get__(holder)(cmd, _square(3.0))
    assert _faces(vp.scene) == [0.0, 3.0] and vp.notified == 1
    vp.history.undo()
    assert _faces(vp.scene) == []
