# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Issue #1693 (@moominot): a new group gets no origin of its own.

A 1x1 m face whose lowest corner is (10, 20, 0), grouped at the top level,
kept the drawing's origin (0, 0, 0) — and moving it 2 m along X moved that
borrowed origin to (2, 0, 0). Make Component already put its origin at the
lowest corner (10, 20, 0), moving to (12, 20, 0). A top-level group now
gets the same origin: the selection's lowest corner, as a pure translation
frame. The mesh stays in world coordinates; only the frame moves. Groups
already in a document keep the origin they were saved with.
"""
from __future__ import annotations

from PySide6.QtGui import QVector3D

from core.group import frame_axes, group_frame
from core.history import History, MakeGroupCommand, MoveGroupCommand
from core.scene import Scene


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _close(a, b, tol=1e-5):
    return (a - b).length() < tol


def _scene_with_face(x0=10.0, y0=20.0):
    scene = Scene()
    scene.mesh.add_face([V(x0, y0), V(x0 + 1, y0),
                         V(x0 + 1, y0 + 1), V(x0, y0 + 1)])
    return scene


def _origin(g):
    return frame_axes(group_frame(g))[0]


def test_top_level_group_origin_is_the_lowest_corner():
    scene = _scene_with_face()
    hist = History(scene)
    hist.execute(MakeGroupCommand(list(scene.mesh.faces),
                                  list(scene.mesh.edges)))
    g = scene.groups[-1]
    assert g.xform is None  # a plain group, not an instance
    assert _close(_origin(g), V(10, 20, 0))
    # The mesh itself stays in world coordinates.
    assert min(v.position.x() for v in g.mesh.vertices) == 10.0
    assert min(v.position.y() for v in g.mesh.vertices) == 20.0


def test_moving_the_group_moves_its_origin_with_it():
    scene = _scene_with_face()
    hist = History(scene)
    hist.execute(MakeGroupCommand(list(scene.mesh.faces),
                                  list(scene.mesh.edges)))
    g = scene.groups[-1]
    hist.execute(MoveGroupCommand(g, V(2, 0, 0)))
    assert _close(_origin(g), V(12, 20, 0))
    hist.undo()
    assert _close(_origin(g), V(10, 20, 0))
    hist.redo()
    assert _close(_origin(g), V(12, 20, 0))


def test_make_component_origin_is_unchanged():
    scene = _scene_with_face()
    hist = History(scene)
    hist.execute(MakeGroupCommand(list(scene.mesh.faces),
                                  list(scene.mesh.edges), component=True))
    c = scene.groups[-1]
    assert _close(_origin(c), V(10, 20, 0))


# ---- Groups of groups (minipc 27-11, step 5) -------------------------------
# The container's origin is the lowest corner of everything it holds. It
# used to take only its loose part — grouping (AB group + loose C) put it at
# C's corner — and a container of groups alone stayed at the drawing origin.

def _square(scene, x0, y0, z0=0.0):
    scene.mesh.add_face([V(x0, y0, z0), V(x0 + 1, y0, z0),
                         V(x0 + 1, y0 + 1, z0), V(x0, y0 + 1, z0)])
    return [f for f in scene.mesh.faces
            if min(v.x() for v in f.vertices) == x0
            and min(v.y() for v in f.vertices) == y0]


def _group_faces(hist, scene, faces, component=False):
    edges = [e for e in scene.mesh.edges
             if any(e.a in [v for v in f.vertices] for f in faces)]
    hist.execute(MakeGroupCommand(faces, edges, component=component))
    return scene.groups[-1]


def _nest(hist, scene, groups, faces=()):
    from core.history import MakeNestedGroupCommand
    faces = list(faces)
    edges = [e for e in scene.mesh.edges
             if any(e.a in [v for v in f.vertices] for f in faces)]
    hist.execute(MakeNestedGroupCommand(faces, edges, groups))
    return scene.groups[-1]


def test_container_of_group_and_loose_face_takes_the_lowest_corner_of_all():
    scene = Scene()
    hist = History(scene)
    a = _square(scene, 0, 10)
    b = _square(scene, 2, 10)
    ab = _group_faces(hist, scene, a + b)
    assert _close(_origin(ab), V(0, 10, 0))
    c = _square(scene, 6, 12)
    outer = _nest(hist, scene, [ab], c)
    assert outer.children == [ab]
    assert _close(_origin(outer), V(0, 10, 0))
    assert _close(_origin(ab), V(0, 10, 0))      # the child keeps its own
    hist.undo()
    assert ab in scene.groups and outer not in scene.groups
    hist.redo()
    assert _close(_origin(outer), V(0, 10, 0))
    hist.execute(MoveGroupCommand(outer, V(2, 0, 0)))
    assert _close(_origin(outer), V(2, 10, 0))


def test_container_of_groups_only_gets_an_origin_too():
    scene = Scene()
    hist = History(scene)
    g1 = _group_faces(hist, scene, _square(scene, 10, 20))
    comp = _group_faces(hist, scene, _square(scene, 13, 25, 1.0),
                        component=True)
    outer = _nest(hist, scene, [g1, comp])
    assert _close(_origin(outer), V(10, 20, 0))
    hist.undo()
    hist.redo()
    assert _close(_origin(outer), V(10, 20, 0))
