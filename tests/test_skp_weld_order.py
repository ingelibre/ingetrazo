# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A .skp import builds the same mesh whatever order the reader lists the
faces in. The weld is greedy below 0.1 mm, so on geometry that fine the
order used to decide which corners merged: the Python and the Rust reader
(which lists a definition's faces by id, not in file order) gave the same
file different edge counts."""
import random

import pytest

# Four corners closer than the weld distance to one another, across cell
# boundaries: which of them merge depends on which comes first.
_TINY = [[4e-05, 0.000169, 0.0], [0.000229, 5.1e-05, 0.0],
         [0.000149, 9e-05, 0.0], [0.000195, 0.000158, 0.0]]
_FAN = [[_TINY[i], _TINY[(i + 1) % 4], [0.5, 0.3 * i, 1.0]] for i in range(4)]
# Far-away faces that push a group over the bulk-weld threshold.
_PAD = [[[10.0 + i, 0.0, 0.0], [10.0 + i, 1.0, 0.0], [10.0 + i, 0.0, 1.0]]
        for i in range(400)]


def _mesh(faces, loose=None):
    from core.scene import Scene
    from formats import skp
    scene = Scene()
    group = {"name": "g", "faces": [(f, [], {}) for f in faces],
             "soft_edges": []}
    if loose:
        group["loose_edges"] = loose
    skp.apply_payload(scene, {"groups": [group]}, consume=False)
    return scene.groups[0].mesh


def _shape(mesh):
    def p(v):
        return tuple(round(c, 7) for c in v.position.toTuple())
    return (sorted(p(v) for v in mesh.vertices),
            sorted(tuple(sorted((p(e.v0), p(e.v1)))) for e in mesh.edges),
            len(mesh.faces))


@pytest.mark.parametrize("pad", [False, True], ids=["per-face", "bulk"])
def test_face_order_does_not_change_the_mesh(pad):
    faces = _FAN + (_PAD if pad else [])
    first = _shape(_mesh(faces))
    assert _shape(_mesh(faces[::-1])) == first
    shuffled = list(faces)
    for seed in range(5):
        random.Random(seed).shuffle(shuffled)
        assert _shape(_mesh(shuffled)) == first


def test_loose_line_order_does_not_change_the_mesh():
    lines = [(_TINY[i], _TINY[(i + 1) % 4]) for i in range(4)]
    lines += [(_TINY[0], [0.0, 0.0, 1.0], "Etiqueta A"),
              (_TINY[0], [0.0, 0.0, 1.0], "Etiqueta B")]
    first = _mesh(_PAD[:1], lines)
    second = _mesh(_PAD[:1], lines[::-1])
    assert _shape(second) == _shape(first)
    layers = sorted(str(e.layer) for e in first.edges)
    assert sorted(str(e.layer) for e in second.edges) == layers


def test_the_weld_still_merges_what_it_merged():
    """The canonical order only decides between candidates: corners closer
    than the weld distance still become one vertex, and a clean shape keeps
    every corner and edge."""
    mesh = _mesh([[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                  [[1.00004, 0, 0], [1, 1, 0], [0, 1, 0]]])
    assert len(mesh.vertices) == 4
    assert len(mesh.edges) == 5
    assert len(mesh.faces) == 2
