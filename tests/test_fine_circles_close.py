# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A circle of many sides drawn beside something gets its faces, as one of
24 does: no loop of more than 32 corners was looked for (16-12)."""
from __future__ import annotations

import math
import types

import pytest
from PySide6.QtGui import QVector3D as V

from core.edits import build_add_edges
from core.history import DeleteFaceCommand, History
from core.scene import Scene
from tools.arc import commit_arc
from tools.circle import CircleTool


def _board():
    s = Scene()
    return types.SimpleNamespace(scene=s, history=History(s),
                                 update=lambda *a: None)


def _ring(x, y, r, n, start=0.013, turn=2 * math.pi):
    return [V(x + r * math.cos(start + turn * k / n),
              y + r * math.sin(start + turn * k / n), 0) for k in range(n)]


def _circle(b, x, y, r, n):
    t = CircleTool()
    t.sides = n
    t._commit(b, _ring(x, y, r, n), (V(1, 0, 0), V(0, 1, 0)), V(x, y, 0))


def _square(b):
    p = [V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0)]
    b.history.execute(build_add_edges(
        b.scene, [(p[i], p[(i + 1) % 4]) for i in range(4)]))


def _area(loop):
    n = len(loop)
    return abs(sum(loop[i].x() * loop[(i + 1) % n].y()
                   - loop[(i + 1) % n].x() * loop[i].y()
                   for i in range(n))) / 2


def _areas(b):
    return sorted(_area(f.vertices) - sum(_area(h) for h in f.holes)
                  for f in b.scene.mesh.faces)


@pytest.mark.parametrize("sides", [24, 33, 96, 200])
@pytest.mark.parametrize("radii", [(2, 3, 4), (4, 3, 2), (3, 2, 4)])
def test_each_concentric_circle_has_its_face(sides, radii):
    b = _board()
    for k, r in enumerate(radii, 1):
        _circle(b, 0, 0, r, sides)
        assert len(b.scene.mesh.faces) == k
    got = _areas(b)
    disc = _area(_ring(0, 0, 1, sides))
    assert got == pytest.approx(sorted([4 * disc, 5 * disc, 7 * disc]), rel=1e-3)
    b.history.undo()
    assert len(b.scene.mesh.faces) == 2
    b.history.redo()
    assert _areas(b) == pytest.approx(got)


@pytest.mark.parametrize("sides", [24, 96, 200])
def test_crossings_and_open_holes_are_as_with_few_sides(sides):
    b = _board()                                # over the corner of a square
    _square(b)
    _circle(b, 4, 4, 1.5, sides)
    assert len(b.scene.mesh.faces) == 3
    b = _board()                                # three that cross
    for x, y in ((0, 0), (1.7, .1), (.8, 1.5)):
        _circle(b, x, y, 2, sides)
    assert len(b.scene.mesh.faces) == 7
    b = _board()                                # a hole left open stays open
    _square(b)
    _circle(b, 2, 2, 1, sides)
    hole = min(b.scene.mesh.faces, key=lambda f: _area(f.vertices))
    b.history.execute(DeleteFaceCommand(hole))
    _circle(b, 2, 2, 3.5, sides)
    assert len(b.scene.mesh.faces) == 2


@pytest.mark.parametrize("sides", [12, 48, 100])
def test_two_fine_arcs_close_round_a_circle(sides):
    b = _board()
    _circle(b, 0, 0, 1, 24)
    for start in (0.0, math.pi):
        pts = _ring(0, 0, 3, sides, start, math.pi)
        commit_arc(b, pts + [V(3 * math.cos(start + math.pi),
                               3 * math.sin(start + math.pi), 0)])
    assert len(b.scene.mesh.faces) == 2
