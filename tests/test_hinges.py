# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Doors, lids, drawers and sliding panels (core.hinges, plugins/hinges)."""
from __future__ import annotations

import copy
import math

import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core.group import Group, placement_points
from core.hinges import (KINDS, guess_hinge, hinge_of, set_hinge_command,
                         swing_matrix, toggle_command)
from core.history import (History, MoveGroupCommand, RotateGroupCommand)
from core.scene import Scene

EYE = (0.45, -5.0, 1.6)                      # looking north at the door


def slab(size=(0.9, 0.04, 2.1), at=(0, 0, 0), turn=0.0, instance=False):
    g = Group(name="Door")
    (a, b, c), (x, y, z) = size, at
    p = [V(x + i * a, y + j * b, z + k * c) for k in (0, 1)
         for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
    m = QMatrix4x4()
    m.rotate(turn, 0, 0, 1)
    if not instance:
        p = [m.map(q) for q in p]
    for f in ((0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
              (4, 5, 6, 7), (3, 2, 1, 0)):
        g.mesh.add_face([p[i] for i in f])
    if instance:
        g.xform = m
    return g


def bounds(g):
    pts = np.asarray(placement_points(g))
    return pts.min(axis=0), pts.max(axis=0)


def document(g):
    s = Scene()
    s.groups.append(g)
    return s, History(s)


def opened(g, what, eye=EYE):
    s, h = document(g)
    assert h.execute(set_hinge_command([(g, guess_hinge(g, what, eye))]))
    before = bounds(g)
    assert h.execute(toggle_command([g]))
    return s, h, before, bounds(g)


@pytest.mark.parametrize("instance", [False, True])
def test_a_door_opens_towards_you_and_one_undo_shuts_it(instance):
    g = slab(instance=instance)
    s, h, before, (lo, hi) = opened(g, "door_left")
    assert lo == pytest.approx((0, -0.9, 0), abs=1e-4)
    assert hi == pytest.approx((0.04, 0, 2.1), abs=1e-4)
    assert hinge_of(g)["open"]
    h.undo()
    assert not hinge_of(g)["open"]
    assert np.allclose(bounds(g), before, atol=1e-5)
    h.undo()
    assert hinge_of(g) is None and g.ext is None
    h.redo()
    h.redo()
    assert hinge_of(g)["open"] and bounds(g)[0][1] == pytest.approx(-0.9, abs=1e-4)


def test_every_kind_goes_where_it_says():
    _s, _h, _b, (lo, hi) = opened(slab(), "door_right")
    assert lo == pytest.approx((0.86, -0.9, 0), abs=1e-4)
    _s, _h, _b, (lo, hi) = opened(slab(), "slide_left")
    assert (lo[0], hi[0]) == pytest.approx((-0.855, 0.045), abs=1e-4)
    _s, _h, _b, (lo, hi) = opened(slab(), "slide_right")
    assert (lo[0], hi[0]) == pytest.approx((0.855, 1.755), abs=1e-4)
    _s, _h, _b, (lo, hi) = opened(slab((0.5, 0.5, 0.2)), "drawer")
    assert (lo[1], hi[1]) == pytest.approx((-0.4, 0.1), abs=1e-4)
    _s, _h, _b, (lo, hi) = opened(slab((1.0, 0.6, 0.05)), "lid")
    assert hi[2] > 0.55 and hi[1] < 0.7            # up, about its far edge
    # From behind, the same door's left is its other edge.
    _s, _h, _b, (lo, hi) = opened(slab(), "door_left", (0.45, 5.0, 1.6))
    assert hi[1] == pytest.approx(0.94, abs=1e-4) and lo[0] > 0.8


@pytest.mark.parametrize("instance", [False, True])
def test_a_turned_door_opens_square(instance):
    g = slab(turn=30.0, instance=instance)
    s, h, before, _ = opened(g, "door_left")
    toggle_command([g]).do(s)
    assert np.allclose(bounds(g), before, atol=1e-4)
    for _ in range(40):
        toggle_command([g]).do(s)
    assert np.allclose(bounds(g), before, atol=1e-3)        # no drift


@pytest.mark.parametrize("instance", [False, True])
def test_the_hinge_goes_with_the_piece(instance):
    g = slab(instance=instance)
    s, h = document(g)
    h.execute(set_hinge_command([(g, guess_hinge(g, "door_left", EYE))]))
    h.execute(MoveGroupCommand(g, V(10, 0, 0)))
    h.execute(RotateGroupCommand(g, V(10, 0, 0), V(0, 0, 1), 90.0))
    h.execute(toggle_command([g]))
    lo, hi = bounds(g)
    assert lo == pytest.approx((10, 0, 0), abs=1e-4)
    assert hi == pytest.approx((10.9, 0.04, 2.1), abs=1e-4)


def test_the_swing_ends_where_the_step_leaves_it():
    for what in KINDS:
        g = slab()
        s, h = document(g)
        h.execute(set_hinge_command([(g, guess_hinge(g, what, EYE))]))
        m = swing_matrix(g)
        pts = [m.map(V(*p)) for p in placement_points(g)]
        h.execute(toggle_command([g]))
        got = {tuple(np.round(p, 3) + 0.0) for p in placement_points(g)}
        assert {tuple(np.round((p.x(), p.y(), p.z()), 3) + 0.0)
                for p in pts} == got


def test_it_is_saved(tmp_path):
    from formats.igz import load_into, save_scene
    g = slab()
    s, h = document(g)
    h.execute(set_hinge_command([(g, guess_hinge(g, "door_left", EYE))]))
    save_scene(s, tmp_path / "a.igz")
    again = Scene()
    load_into(again, tmp_path / "a.igz")
    assert hinge_of(again.groups[0]) == pytest.approx(hinge_of(g)) or \
        hinge_of(again.groups[0]) == hinge_of(g)


def test_a_damaged_hinge_is_none():
    g = slab()
    good = guess_hinge(g, "lid", EYE)
    for bad in ("x", {}, {**good, "axis": [0, 0, 0]}, {**good, "amount": "a"},
                {**good, "point": [0, math.nan, 0]}, {**good, "kind": "no"}):
        g.ext = {"hinge": copy.deepcopy(bad)}
        assert hinge_of(g) is None and toggle_command([g]) is None
    with pytest.raises(ValueError):
        guess_hinge(Group(), "lid", EYE)


def test_a_wide_drawer_comes_out_of_its_front_seen_from_a_corner():
    """1.08 m wide and half a metre deep, seen from the right more than from
    the front (the 0.6.6 round on Windows): it went through the side."""
    g = slab((1.08, 0.5, 0.2))
    h = guess_hinge(g, "drawer", (0.54 + 0.78, 0.25 - 0.64, 1.6))
    assert tuple(round(v, 6) for v in h["axis"]) == (0, -1, 0)
    assert h["amount"] == pytest.approx(0.4)
    h = guess_hinge(g, "drawer", (6.0, 0.0, 1.6))       # plainly from a side
    assert tuple(round(v, 6) for v in h["axis"]) == (1, 0, 0)
