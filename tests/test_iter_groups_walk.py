# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``core.purge.iter_groups`` walks the tree without composing matrices
(06-12: an edit in a model of 40 105 groups walked them five times, ~0.1 s
each, for matrices no caller read). The groups and their order must be the
ones the walk through ``iter_placements`` gave."""
from __future__ import annotations

import random

from PySide6.QtGui import QMatrix4x4

from core.group import Group, iter_placements
from core.mesh import Mesh
from core.purge import iter_groups


def _reference(groups):
    seen: set = set()
    for g in groups or ():
        for pg, _m in iter_placements(g):
            if id(pg) in seen:
                continue
            seen.add(id(pg))
            yield pg


def _tree(rng, depth, shared, name="g"):
    g = Group(Mesh(), name=name)
    if rng.random() < 0.6:
        m = QMatrix4x4()
        m.translate(rng.random(), rng.random(), 0.0)
        g.xform = m
    if depth:
        kids = [_tree(rng, depth - 1, shared, f"{name}.{i}")
                for i in range(rng.randint(0, 4))]
        # The same object placed twice, and one shared across branches.
        if kids and rng.random() < 0.3:
            kids.append(kids[0])
        if shared and rng.random() < 0.3:
            kids.append(rng.choice(shared))
        g.children = kids
        shared.extend(kids)
    return g


def test_same_groups_in_the_same_order_as_through_iter_placements():
    for seed in range(40):
        rng = random.Random(seed)
        shared: list = []
        tops = [_tree(rng, 4, shared, f"t{i}") for i in range(rng.randint(1, 5))]
        if shared:
            tops.append(rng.choice(shared))      # a nested one also on top
        got = [id(g) for g in iter_groups(tops)]
        want = [id(g) for g in _reference(tops)]
        assert got == want, seed
        assert len(got) == len(set(got))


def test_empty_and_none():
    assert list(iter_groups(None)) == []
    assert list(iter_groups([])) == []
    g = Group(Mesh(), name="solo")
    g.children = None
    assert list(iter_groups([g])) == [g]
