# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Tagging a drawn circle as a curve must not test every edge of the model.

``Mesh.tag_curve`` checked each edge of the mesh against each segment of the
loop: 0.86 s for one circle on a 10k-face model (profile 28-11). Only edges
inside the loop's padded box are tested now; the tagging is the same.
"""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D as V

import core.topology as topology
from core.mesh import Mesh


def _ring(cx, cy, r, n=24):
    return [V(cx + r * math.cos(2 * math.pi * k / n),
              cy + r * math.sin(2 * math.pi * k / n), 0) for k in range(n)]


def test_far_edges_are_not_tested_and_the_circle_is_tagged(monkeypatch):
    mesh = Mesh()
    for i in range(300):                       # far geometry
        mesh.add_edge(V(100 + i, 0, 0), V(100 + i, 1, 0))
    ring = _ring(0, 0, 1)
    for i in range(24):
        mesh.add_edge(ring[i], ring[(i + 1) % 24])
    # A segment of the circle split in two still gets both pieces.
    mesh.split_edge(mesh.edges[-1], (ring[23] + ring[0]) / 2)
    calls = [0]
    real = topology._point_on_seg_incl

    def counting(*a, **k):
        calls[0] += 1
        return real(*a, **k)
    monkeypatch.setattr(topology, "_point_on_seg_incl", counting)
    cid = mesh.tag_curve(ring, closed=True)
    assert cid is not None
    on = [e for e in mesh.edges if e.curve == cid]
    assert len(on) == 25
    assert not any(e.curve is not None for e in mesh.edges[:300])
    assert calls[0] < 25 * 30, calls[0]       # was > 300 * 24


def test_an_edge_just_past_the_loop_end_is_still_tagged():
    mesh = Mesh()
    # The test's reach goes a little past the loop's end; the box must too.
    mesh.add_edge(V(2.00015, 0, 0), V(0, 0, 0))
    cid = mesh.tag_curve([V(0, 0, 0), V(2, 0, 0)], closed=False)
    assert cid is not None and mesh.edges[0].curve == cid
