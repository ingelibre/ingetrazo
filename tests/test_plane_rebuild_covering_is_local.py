# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Drawing on a plane with many faces must not test every region against
every triangle of the plane.

RebuildPlaneFacesCommand decides which regions keep a face by probing each
one against the old faces' triangles. It did that for all pairs: a line or
a circle on a 30×30 grid took 5.6 s, 44 s on 50×50 (profile 28-11, and the
circle path started going through it with #1702). Each probe now only tests
the faces whose box can hold it.
"""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D as V

import core.history as history
from core.edits import build_add_edges
from core.history import History
from core.scene import Scene


def _grid(scene, hist, n):
    segs = []
    for i in range(n + 1):
        segs.append((V(i, 0, 0), V(i, n, 0)))
        segs.append((V(0, i, 0), V(n, i, 0)))
    hist.execute(build_add_edges(scene, segs))


def _count_probes(monkeypatch):
    calls = [0]
    real = history._point_in_tri

    def counting(*a):
        calls[0] += 1
        return real(*a)
    monkeypatch.setattr(history, "_point_in_tri", counting)
    return calls


def test_a_line_across_one_cell_tests_few_triangles(monkeypatch):
    scene = Scene()
    hist = History(scene)
    _grid(scene, hist, 12)
    assert len(scene.mesh.faces) == 144
    calls = _count_probes(monkeypatch)
    hist.execute(build_add_edges(scene, [(V(3, 3.2, 0), V(4, 3.7, 0))]))
    assert len(scene.mesh.faces) == 145
    # 145 regions, each against the few cells around it (~4 triangles
    # each); before it was up to 145 × 288 triangle tests.
    assert calls[0] < 145 * 12, calls[0]


def test_a_circle_in_a_cell_still_splits_it(monkeypatch):
    from tools.circle import CircleTool
    scene = Scene()
    hist = History(scene)
    _grid(scene, hist, 12)
    calls = _count_probes(monkeypatch)
    pts = [V(5.5 + 0.3 * math.cos(2 * math.pi * k / 24),
             5.5 + 0.3 * math.sin(2 * math.pi * k / 24), 0) for k in range(24)]
    vp = type("VP", (), {"update": lambda self, *a: None,
                         "__getattr__": lambda self, n: (lambda *a, **k: None)})()
    vp.scene, vp.history = scene, hist
    CircleTool()._commit(vp, list(pts), axes=(V(1, 0, 0), V(0, 1, 0)),
                         center=V(5.5, 5.5, 0))
    assert len(scene.mesh.faces) == 145
    area = sum(f.net_area() for f in scene.mesh.faces)
    assert abs(area - 144.0) < 1e-3
    assert calls[0] < 145 * 12, calls[0]
