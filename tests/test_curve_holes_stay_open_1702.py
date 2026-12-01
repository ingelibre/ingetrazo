# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#1702: drawing anything on a flat drawing refilled the holes cut with
Circle or Polygon.

Once a curve was anywhere on a flat drawing, every draw ran the FULL planar
rebuild, which gives every minimal region a face — so a loose line drawn on
the face, or a circle drawn beside it, brought back every hole the user had
cut. Holes cut with Rectangle or Line survived: without curves the drawing
took the scoped rebuild, which fills only what a face covers. A flat drawing
now takes that path with curves too, and Circle/Polygon find the cycles they
close as Line does. The fuzzer in pruebas-motor-0064/fuzz1702 checks that a
polygon from the tool and the same polygon drawn with Line give the same
faces after every step.
"""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D as V

from core.edits import build_add_edges
from core.history import DeleteFaceCommand, History
from core.scene import Scene
from tools.circle import CircleTool, PolygonTool


class _Viewport:
    def __init__(self, scene, history):
        self.scene = scene
        self.history = history

    def update(self, *a):
        pass


def _ring(cx, cy, r, n):
    return [V(cx + r * math.cos(2 * math.pi * k / n + math.pi / n),
              cy + r * math.sin(2 * math.pi * k / n + math.pi / n), 0)
            for k in range(n)]


def _tool_loop(scene, hist, pts):
    tool = CircleTool() if len(pts) == 24 else PolygonTool()
    c = sum(pts, V()) / len(pts)
    tool._commit(_Viewport(scene, hist), list(pts), axes=(V(1, 0, 0), V(0, 1, 0)),
                 center=c)


def _line_loop(scene, hist, pts):
    n = len(pts)
    hist.execute(build_add_edges(scene, [(pts[i], pts[(i + 1) % n])
                                         for i in range(n)]))


def _plate(how="line"):
    scene = Scene()
    hist = History(scene)
    plate = [V(0, 0, 0), V(4, 0, 0), V(4, 3, 0), V(0, 3, 0)]
    if how == "line":
        _line_loop(scene, hist, plate)
    else:                                     # a plate drawn as a polygon
        _tool_loop(scene, hist, _ring(2, 1.5, 1.4, 6 if how == "polygon" else 24))
    return scene, hist


def _cut(scene, hist, pts, tool=True):
    (_tool_loop if tool else _line_loop)(scene, hist, pts)
    disc = next(f for f in scene.mesh.faces
                if not f.hole_loops and len(f.loop) == len(pts)
                and all(any((v.position - p).length() < 1e-5 for p in pts)
                        for v in f.loop))
    hist.execute(DeleteFaceCommand(disc))


def _holes(scene):
    return sum(len(f.hole_loops) for f in scene.mesh.faces)


@pytest.mark.parametrize("sides", [24, 6, 4, 3])
@pytest.mark.parametrize("plate", ["line", "polygon", "circle"])
def test_a_loose_line_on_the_face_keeps_the_hole(sides, plate):
    scene, hist = _plate(plate)
    _cut(scene, hist, _ring(1.6, 1.5, 0.4, sides))
    faces = len(scene.mesh.faces)
    assert _holes(scene) == 1
    hist.execute(build_add_edges(scene, [(V(2.4, 1.2, 0), V(2.9, 1.6, 0))]))
    assert _holes(scene) == 1
    assert len(scene.mesh.faces) == faces


def test_a_circle_drawn_beside_the_face_keeps_every_hole():
    scene, hist = _plate()
    _cut(scene, hist, _ring(1.0, 1.0, 0.3, 24))
    _cut(scene, hist, _ring(3.0, 2.0, 0.3, 4), tool=False)
    assert _holes(scene) == 2
    _tool_loop(scene, hist, _ring(6.0, 1.5, 0.5, 24))     # off the plate
    assert _holes(scene) == 2
    # And its own disc is there.
    assert any(len(f.loop) == 24 and not f.hole_loops and
               f.centroid().x() > 5 for f in scene.mesh.faces)


def test_a_new_circle_on_the_face_still_cuts_its_disc():
    scene, hist = _plate()
    _cut(scene, hist, _ring(1.0, 1.0, 0.3, 24))
    _tool_loop(scene, hist, _ring(3.0, 1.5, 0.4, 24))
    assert _holes(scene) == 2                 # the old hole and the new disc's
    assert any(len(f.loop) == 24 and not f.hole_loops
               for f in scene.mesh.faces)


def test_a_line_across_the_hole_does_as_with_a_rectangular_hole():
    out = []
    for sides in (24, 4):
        scene, hist = _plate()
        _cut(scene, hist, _ring(1.6, 1.5, 0.5, sides), tool=(sides == 24))
        hist.execute(build_add_edges(scene, [(V(1.6, 0, 0), V(1.6, 3, 0))]))
        out.append(sorted(len(f.hole_loops) for f in scene.mesh.faces))
        # the hole's halves stay empty: the faces cover the plate minus it
        ring = _ring(1.6, 1.5, 0.5, sides)
        hole = abs(sum(ring[i].x() * ring[(i + 1) % sides].y()
                       - ring[(i + 1) % sides].x() * ring[i].y()
                       for i in range(sides))) / 2
        assert sum(f.net_area() for f in scene.mesh.faces) == \
            pytest.approx(12.0 - hole, abs=1e-4)
    assert out[0] == out[1]


def test_a_circle_crossing_a_square_splits_both():
    scene, hist = _plate()
    _tool_loop(scene, hist, _ring(4.0, 3.0, 0.5, 24))      # on the corner
    # the plate minus a quarter, the quarter, the three quarters outside
    assert len(scene.mesh.faces) == 3


def test_undo_brings_back_the_state_before_the_draw():
    scene, hist = _plate()
    _cut(scene, hist, _ring(1.6, 1.5, 0.4, 24))
    before = len(scene.mesh.faces), len(scene.mesh.edges)
    hist.execute(build_add_edges(scene, [(V(2.4, 1.2, 0), V(2.9, 1.6, 0))]))
    hist.undo()
    assert (len(scene.mesh.faces), len(scene.mesh.edges)) == before
    assert _holes(scene) == 1
