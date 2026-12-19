# SPDX-License-Identifier: GPL-3.0-or-later
"""#1878: a group's geometry replaced from arrays in one call and one undo
step, soft between faces, fast enough for a live smooth surface."""
import time

import numpy as np
import pytest

from core.group import Group
from core.history import (History, ReplaceGroupMeshCommand,
                          mesh_from_arrays)
from core.mesh import Mesh
from core.scene import Scene


def _grid(n):
    xs = np.linspace(0, 1, n + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    verts = np.stack([X, Y, 0.1 * np.sin(4 * X)], -1).reshape(-1, 3)
    idx = np.arange((n + 1) ** 2).reshape(n + 1, n + 1)
    quads = np.stack([idx[:-1, :-1], idx[1:, :-1], idx[1:, 1:],
                      idx[:-1, 1:]], -1).reshape(-1, 4)
    return verts, quads


def test_mesh_from_arrays_counts_and_soft_seams():
    verts, quads = _grid(10)
    m = mesh_from_arrays(verts, quads)
    assert len(m.faces) == 100 and len(m.vertices) == 121
    inner = [e for e in m.edges if len(e.faces) == 2]
    border = [e for e in m.edges if len(e.faces) == 1]
    assert inner and all(e.soft for e in inner)
    assert border and not any(e.soft for e in border)
    hard = mesh_from_arrays(verts, quads, smooth=False)
    assert not any(e.soft for e in hard.edges)
    mixed = mesh_from_arrays(verts, [[0, 1, 12], [0, 12, 11, 22]])
    assert len(mixed.faces) == 2


def test_bad_faces_are_refused():
    verts, _ = _grid(2)
    for bad in ([[0, 1]], [[0, 1, 99]], [[-1, 0, 1]]):
        with pytest.raises(ValueError):
            mesh_from_arrays(verts, bad)


def test_one_undo_step_and_the_old_mesh_comes_back():
    s = Scene()
    old = Mesh()
    g = Group(mesh=old)
    s.groups.append(g)
    h = History(s)
    verts, quads = _grid(5)
    new = mesh_from_arrays(verts, quads)
    assert h.execute(ReplaceGroupMeshCommand(g, new))
    assert g.mesh is new and len(h.undo_stack) == 1
    assert h.undo() and g.mesh is old
    assert h.redo() and g.mesh is new


def test_fast_for_a_few_thousand_faces():
    verts, quads = _grid(70)                 # 4 900 faces
    t = time.perf_counter()
    m = mesh_from_arrays(verts, quads)
    took = time.perf_counter() - t
    assert len(m.faces) == 4900
    assert took < 0.5


def test_extension_app_replaces_and_can_amend():
    from views.extension_api import ExtensionApp

    class _VP:
        def __init__(self):
            self.scene = Scene()
            self.history = History(self.scene)

        def notify_scene_changed(self):
            pass

        def update(self):
            pass

    class _Holder:
        viewport = _VP()

    holder = _Holder()
    vp = holder.viewport
    g = Group(mesh=Mesh())
    vp.scene.groups.append(g)
    app = ExtensionApp.replace_group_mesh.__get__(holder)
    verts, quads = _grid(3)
    cmd = app(g, verts, quads)
    assert cmd is not None and len(g.mesh.faces) == 9
    fine = mesh_from_arrays(*_grid(6))
    amend = ExtensionApp.amend_last.__get__(holder)
    assert amend(cmd, ReplaceGroupMeshCommand(g, fine))
    assert g.mesh is fine and len(vp.history.undo_stack) == 1
    vp.history.undo()
    assert len(g.mesh.faces) == 0
