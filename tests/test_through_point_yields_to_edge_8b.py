# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Case 8b of the 26-11 Windows round: a line across a plate stopped short.

A plate 1.19 × 1.53 with a round hole; a line from its left edge to its
right edge passed near a corner of the hole's facets. That corner was
acquired, and 'Through point' locked the line on the ray through it — and
won over the right edge under the cursor. The end stayed 0.3 mm inside the
plate, so the line did not split it. Same rule as the perpendicular lock
(#544): an edge under the cursor is a target, and a lock may not leave the
line short of it. Where the locked ray crosses that edge it lands there,
both things at once; where it does not, the edge wins.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtGui import QVector3D

from core.snap import compute_snap


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _w2p(p):
    return (p.x() * 1000.0, -p.y() * 1000.0)       # 1 px = 1 mm


START = V(0.0, 0.7191)
CORNER = V(0.8131, 0.7787)                          # a facet corner of the hole
LEFT = SimpleNamespace(a=V(0, 0), b=V(0, 1.53), center=False)
RIGHT = SimpleNamespace(a=V(1.19, 0), b=V(1.19, 1.53), center=False)


def _snap(cand, edges):
    def project(s, d):
        return s + d * QVector3D.dotProduct(cand - s, d)
    return compute_snap(
        candidate_world=cand, candidate_pixel=_w2p(cand),
        scene=SimpleNamespace(edges=edges), world_to_pixel=_w2p,
        threshold_px=9.0, edge_threshold_px=14.0, start_point=START,
        project_onto_line=project, acquired_point=CORNER)


def _ray_y(x):
    u = CORNER - START
    return START.y() + u.y() / u.x() * x


def test_the_line_reaches_the_edge_under_the_cursor():
    cand = V(1.1897, _ray_y(1.1897))                # 0.3 mm inside
    r = _snap(cand, [LEFT, RIGHT])
    assert r.point.x() == pytest.approx(1.19, abs=1e-6)
    # And still through the corner: where the ray meets the edge.
    assert r.point.y() == pytest.approx(_ray_y(1.19), abs=1e-6)
    assert r.kind == "intersection"


def test_off_the_ray_the_edge_wins():
    cand = V(1.1897, _ray_y(1.1897) + 0.030)        # 30 px off the ray
    r = _snap(cand, [LEFT, RIGHT])
    assert r.point.x() == pytest.approx(1.19, abs=1e-6)
    assert r.kind == "on_edge"


def test_in_the_open_the_ray_still_locks():
    # (Without the left edge: from it, the perpendicular lock answers.)
    cand = V(1.05, _ray_y(1.05) + 0.004)
    r = _snap(cand, [RIGHT])
    assert r.kind == "through_point"
    assert r.point.y() == pytest.approx(_ray_y(r.point.x()), abs=1e-6)
