# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""scripts/fuzz_motores.py: its fingerprint sees what it must (one float32
bit, one flag, list order) and its looser levels forgive only what they
say; a sequence is the seed's alone."""
from __future__ import annotations

import importlib.util
import json
import random
from pathlib import Path

import numpy as np
from PySide6.QtGui import QVector3D as V

from core.edits import build_add_edges
from core.history import History
from core.scene import Scene

_spec = importlib.util.spec_from_file_location(
    "fuzz_motores",
    Path(__file__).parent.parent / "scripts" / "fuzz_motores.py")
fuzz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fuzz)


def _scene():
    scene = Scene()
    hist = History(scene)
    for x0 in (0.0, 3.0):
        pts = [V(x0, 0, 0), V(x0 + 2, 0, 0), V(x0 + 2, 1, 0), V(x0, 1, 0)]
        hist.execute(build_add_edges(
            scene, [(pts[i], pts[(i + 1) % 4]) for i in range(4)]))
    assert len(scene.mesh.faces) == 2
    return scene


def _levels(scene):
    return [json.dumps(fuzz.scene_fingerprint(scene, c), sort_keys=True)
            for c in ("", "rot", "geom")]


def test_the_fingerprint_is_exact_and_ordered():
    scene = _scene()
    fp = fuzz.mesh_fingerprint(scene.mesh)
    assert len(fp["vertices"]) == 8 and len(fp["edges"]) == 8
    assert fp["vertices"][0] == np.array([0, 0, 0], np.float32).tobytes().hex()
    face = fp["faces"][0]
    assert set(face) == {"loop", "holes", "interior", "attrs"}
    assert fp["edges"][0][2] == [False, None, None, False, None, False]
    assert _levels(scene) == _levels(_scene())      # the same twice


def test_one_float32_bit_shows_at_every_level():
    scene, base = _scene(), _levels(_scene())
    v = scene.mesh.vertices[3]
    x = float(np.nextafter(np.float32(v.position.x()), np.float32(9)))
    v.position = V(x, v.position.y(), v.position.z())
    assert all(a != b for a, b in zip(_levels(scene), base))


def test_a_flag_an_attr_and_interior_show_at_every_level():
    base = _levels(_scene())
    for change in (lambda s: setattr(s.mesh.edges[2], "soft", True),
                   lambda s: setattr(s.mesh.edges[2], "curve", 5),
                   lambda s: s.mesh.faces[1].attrs.update(material="oak"),
                   lambda s: setattr(s.mesh.faces[1], "interior", True)):
        scene = _scene()
        change(scene)
        assert all(a != b for a, b in zip(_levels(scene), base))


def test_a_rotated_loop_shows_only_in_the_exact_level():
    scene, base = _scene(), _levels(_scene())
    face = scene.mesh.faces[1]
    face.loop = face.loop[1:] + face.loop[:1]
    exact, rot, geom = _levels(scene)
    assert exact != base[0] and rot == base[1] and geom == base[2]
    # ... but not a reversed one: direction is kept.
    face.loop = face.loop[::-1]
    assert all(a != b for a, b in zip(_levels(scene), base))


def test_list_order_shows_in_all_but_the_geometric_level():
    scene, base = _scene(), _levels(_scene())
    scene.mesh.faces.reverse()
    scene.mesh.edges.reverse()
    exact, rot, geom = _levels(scene)
    assert exact != base[0] and rot != base[1] and geom == base[2]
    scene.mesh.vertices.reverse()
    assert _levels(scene)[2] == base[2]


def test_a_sequence_is_the_seeds_alone():
    a = fuzz.gen_ops(random.Random(17), 12)
    assert a == fuzz.gen_ops(random.Random(17), 12)
    assert a != fuzz.gen_ops(random.Random(18), 12)
    kinds = {op for seed in range(40)
             for op, _ in fuzz.gen_ops(random.Random(seed), 12)}
    assert kinds == {"rect", "curve", "line", "push", "face_line",
                     "face_rect", "delete", "undo_redo",
                     "grid", "paint", "side_push",
                     "stack", "hole", "wall"}


def test_a_run_reports_each_step_and_where_two_part():
    import copy
    a = fuzz.run_seed(3, 8, full="exact")["steps"]
    assert len(a) >= 8 and all(len(r["d"]) == 3 and "fp" in r for r in a)
    assert all(r["d"][0] == fuzz._digest(r["fp"], r) for r in a)
    assert a[-1]["size"] == [len(a[-1]["fp"]["mesh"][k])
                             for k in ("vertices", "edges", "faces")]
    b = copy.deepcopy(a)
    assert fuzz.first_split(a, b, 0) is None
    b[5]["d"][0] = "x"
    assert fuzz.first_split(a, b, 0) == 5 and fuzz.first_split(a, b, 1) is None
    assert fuzz.first_split(a, b[:4], 2) == 4
    # The note and the error of a step are part of what must match.
    assert fuzz._digest(a[0]["fp"], {"note": "n"}) != fuzz._digest(
        a[0]["fp"], {"note": "m"})
    assert fuzz._digest(a[0]["fp"], {"error": "e"}) != fuzz._digest(
        a[0]["fp"], {})
    assert "faces[0].loop[1]: 1 | 2" in fuzz._first_difference(
        {"mesh": {"faces": [{"loop": [0, 1]}]}},
        {"mesh": {"faces": [{"loop": [0, 2]}]}})


# ---- --undo-check: undo and redo give the exact scene back -------------------

def _lost(result):
    return [(i, r["op"], r["undo"]) for i, r in enumerate(result["steps"])
            if r.get("undo")]


def test_the_undo_check_finds_every_snapshot_undo_exact():
    checks = 0
    for seed in (0, 3, 4, 17, 21, 102):
        out = fuzz.run_seed(seed, 12, undo_check="snapshot")
        assert _lost(out) == [], seed
        assert all(len(r["d"]) == 3 for r in out["steps"])
        checks += out["undo_checks"]
    assert checks > 200         # single steps and the runs of several


def test_the_undo_check_sees_an_undo_that_is_one_bit_off(monkeypatch):
    from core.history import SnapshotMutation
    real = SnapshotMutation.undo

    def undo(self, scene):
        real(self, scene)
        v = scene.mesh.vertices[0]
        x = float(np.nextafter(np.float32(v.position.x()), np.float32(99)))
        v.position = V(x, v.position.y(), v.position.z())

    monkeypatch.setattr(SnapshotMutation, "undo", undo)
    lost = [x for seed in (0, 3, 4) for x in _lost(
        fuzz.run_seed(seed, 12, undo_check="snapshot"))]
    assert lost and all(op in ("push", "side_push", "face_rect", "rect",
                               "line", "face_line", "curve", "grid",
                               "undo_redo", "delete")
                        for _i, op, _t in lost)
    assert any("undo to depth" in t for _i, _op, texts in lost for t in texts)


def test_the_undo_check_sees_a_redo_that_loses_a_flag(monkeypatch):
    from core.history import SnapshotCompound
    real = SnapshotCompound.do

    def do(self, scene, **kw):
        again = self.after is not None
        real(self, scene, **kw)
        if again and scene.mesh.edges:
            scene.mesh.edges[-1].soft = not scene.mesh.edges[-1].soft

    monkeypatch.setattr(SnapshotCompound, "do", do)
    lost = [x for seed in (0, 3, 4) for x in _lost(
        fuzz.run_seed(seed, 12, undo_check="snapshot"))]
    assert any("redo to depth" in t or "did not end" in t
               for _i, _op, texts in lost for t in texts)


def test_only_snapshot_commands_are_held_to_exact():
    from core.history import DeleteFaceCommand
    scene = _scene()
    hist = History(scene)
    check = fuzz.UndoCheck(scene, hist, 1)
    cmd = build_add_edges(scene, [(V(1, 0, 0), V(1, 1, 0))])
    hist.execute(cmd)
    assert check.exact(cmd)
    assert check.after_step("line", 0) == [] and check.checks >= 2
    gone = DeleteFaceCommand(scene.mesh.faces[0])
    hist.execute(gone)
    assert not check.exact(gone)
    done = check.checks
    assert check.after_step("delete", 1) == []
    # Nothing was undone through it: the floor stands above.
    assert check.floor == 2 and check.checks == done
    assert fuzz.UndoCheck(scene, hist, 1, "all").every
