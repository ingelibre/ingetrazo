# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The walls a push raises go on the layer of the face it pushed (#1971).

The cap keeps the base face's attributes, layer included, but the walls came
out on Layer 0 (or on the active layer), so hiding the face's layer left them
standing.
"""
from __future__ import annotations

import pytest
from PySide6.QtGui import QVector3D as V

import core.layers as L
from core.edits import build_add_edges
from core.history import AddFaceCommand, History
from core.layers import DEFAULT_LAYER, Layer, assign_layer, layer_of
from core.scene import Scene
from tests.test_pushpull_staged_preview import _frame, _start
from tests.test_pushpull_ux import _cube, _push

WALLS = "Walls"


def _rect(scene, hist, x0, y0, x1, y1, z=0.0):
    loop = [V(x0, y0, z), V(x1, y0, z), V(x1, y1, z), V(x0, y1, z)]
    hist.execute(build_add_edges(
        scene, [(loop[i], loop[(i + 1) % 4]) for i in range(4)],
        detect_faces=False, extra=[AddFaceCommand(loop)]))


def _face_at(scene, x, y, z):
    return next(f for f in scene.mesh.faces
                if (f.centroid() - V(x, y, z)).length() < 1e-4)


def _sheet():
    scene = Scene()
    hist = History(scene)
    _rect(scene, hist, 0, 0, 4, 4)
    scene.layers.append(Layer(WALLS))
    face = scene.mesh.faces[0]
    assign_layer(face, WALLS)
    return scene, face


def _panel_at_the_edge_of_a_box():
    """A panel on a box top that shares one side with it: pushed, its wall on
    that side runs on from the box's own."""
    scene = Scene()
    hist = History(scene)
    _cube(scene, hist, size=10.0, height=3.0)
    _rect(scene, hist, 0, 3, 4, 7, 3.0)
    scene.layers.append(Layer(WALLS))
    face = _face_at(scene, 2, 5, 3)
    assign_layer(face, WALLS)
    return scene, face


def test_the_walls_take_the_layer_of_the_pushed_face():
    scene, face = _sheet()
    _push(scene, face, 3.0)
    assert len(scene.mesh.faces) == 6
    assert [layer_of(f) for f in scene.mesh.faces
            if f.centroid().z() > 1e-6] == [WALLS] * 5
    assert all(layer_of(e) == WALLS for e in scene.mesh.edges
               if e.a.z() > 1e-6 or e.b.z() > 1e-6)


def test_the_layer_of_the_pushed_face_wins_over_the_active_one():
    scene, face = _sheet()
    scene.layers.append(Layer("Other"))
    L.set_active(scene, "Other")
    _push(scene, face, 3.0)
    assert [layer_of(f) for f in scene.mesh.faces
            if f.centroid().z() > 1e-6] == [WALLS] * 5


@pytest.mark.parametrize("distance", [2.0, -2.0])
def test_a_dragged_push_leaves_the_solid_around_it_on_its_layer(distance):
    scene, vp, tool = _start(_panel_at_the_edge_of_a_box)
    box = {id(f) for f in scene.mesh.faces if layer_of(f) == DEFAULT_LAYER}
    _frame(tool, vp, distance)
    tool.extrusion = distance
    tool._commit(vp)

    def layers():
        return sorted((tuple(round(c, 3) for c in f.centroid().toTuple()),
                       layer_of(f)) for f in scene.mesh.faces)

    done = layers()
    assert _face_at(scene, 2, 5, 3 + distance).attrs["layer"] == WALLS
    for x, y in ((2, 3), (2, 7), (4, 5)):       # the walls it raised
        assert layer_of(_face_at(scene, x, y, 3 + distance / 2)) == WALLS
    assert all(layer_of(f) == DEFAULT_LAYER for f in scene.mesh.faces
               if id(f) in box)
    for x, y, z in ((5, 0, 1.5), (5, 10, 1.5), (10, 5, 1.5)):
        assert layer_of(_face_at(scene, x, y, z)) == DEFAULT_LAYER

    vp.history.undo()
    vp.history.redo()
    assert layers() == done


def test_both_rims_of_a_frame_raise_walls_on_its_layer():
    scene = Scene()
    hist = History(scene)
    _rect(scene, hist, 0, 0, 10, 10)
    _rect(scene, hist, 3, 3, 7, 7)
    scene.layers.append(Layer(WALLS))
    frame = next(f for f in scene.mesh.faces if f.holes)
    assign_layer(frame, WALLS)
    _push(scene, frame, 2.0)
    walls = [f for f in scene.mesh.faces
             if abs(f.centroid().z() - 1.0) < 1e-6]
    assert len(walls) == 8
    assert all(layer_of(f) == WALLS for f in walls)
