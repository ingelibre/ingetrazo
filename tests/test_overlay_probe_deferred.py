# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«May this prototype have glass?» is answered for a lazy mesh from the
document's table of face paints, without building the mesh (09-12: the
first frame of secador4.igz, 4.6 million faces in 590 objects, built
every prototype's faces here and went past 12 GB; the 0.6.4 frame stayed
under 7). The answer must be the eager mesh's."""
from __future__ import annotations

import random

import pytest

from core import mesh as M
from tests.test_deferred_mesh import _meshes, _open, _random_scene, binary  # noqa: F401
from formats import igz
import views.viewport.instancing as inst


def _scene_with(paint):
    """A random scene: the last group's faces painted ``paint`` every
    third face (None: plain), the rest as they come."""
    scene = _random_scene(random.Random(5))
    if paint is not None:
        for i, f in enumerate(scene.groups[-1].mesh.faces):
            if i % 3 == 1:
                f.attrs.update(paint)
    return scene


@pytest.mark.parametrize("paint", [None, {"opacity": 0.4},
                                   {"back": {"color": [0.2, 0.2, 0.9]}},
                                   {"opacity": 0.9995, "mat": "Casi"}])
def test_a_lazy_mesh_answers_as_the_eager_one_unbuilt(binary,  # noqa: F811
                                                       monkeypatch,
                                                       tmp_path, paint):
    path = tmp_path / "doc.igz"
    igz.save_scene(_scene_with(paint), path)
    eager = _open(monkeypatch, path, False)
    lazy = _open(monkeypatch, path, True)
    lazy_meshes = list(_meshes(lazy))
    assert any(type(m) is M.DeferredMesh for m in lazy_meshes)
    for me, ml in zip(_meshes(eager), lazy_meshes):
        was = type(ml)
        assert (inst._faces_may_overlay(ml, None)
                == inst._faces_may_overlay(me, None))
        # The memo keyed on the face count: asked twice, from the memo.
        assert (inst._faces_may_overlay_memo(ml, None)
                == inst._faces_may_overlay_memo(ml, None)
                == inst._faces_may_overlay(me, None))
        assert type(ml) is was, "asking built the lazy mesh"
    if paint is not None and paint.get("opacity", 0.0) < 0.999:
        last_e, last_l = eager.groups[-1].mesh, lazy.groups[-1].mesh
        assert inst._faces_may_overlay(last_l, None)
        assert inst._faces_may_overlay(last_e, None)


def test_the_memo_holds_once_the_lazy_mesh_is_built(binary,  # noqa: F811
                                                    monkeypatch, tmp_path):
    """Built later (an edit), the mesh keeps the answer it gave unbuilt:
    same serial, same face count."""
    path = tmp_path / "doc.igz"
    igz.save_scene(_scene_with({"opacity": 0.4}), path)
    lazy = _open(monkeypatch, path, True)
    ml = lazy.groups[-1].mesh
    assert type(ml) is M.DeferredMesh
    before = inst._faces_may_overlay_memo(ml, None)
    n = M.face_count(ml)
    assert len(ml.faces) == n          # builds it
    assert type(ml) is M.Mesh
    assert inst._faces_may_overlay_memo(ml, None) is before
