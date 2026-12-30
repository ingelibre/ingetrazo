# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Edit ▸ Intersect Faces (core/intersect.py): edges where faces
cross, added to the context being edited."""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D

from core import intersect as X
from core.edits import build_add_edges
from core.group import Group
from core.history import History
from core.mesh import Mesh
from core.scene import Scene
from core.solids import solid_report

RED, BLUE = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _box(x0, y0, z0, x1, y1, z1, color):
    m = Mesh()
    P = V
    for pts in (
        [P(x0, y0, z0), P(x0, y1, z0), P(x1, y1, z0), P(x1, y0, z0)],
        [P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)],
        [P(x0, y0, z0), P(x1, y0, z0), P(x1, y0, z1), P(x0, y0, z1)],
        [P(x1, y0, z0), P(x1, y1, z0), P(x1, y1, z1), P(x1, y0, z1)],
        [P(x1, y1, z0), P(x0, y1, z0), P(x0, y1, z1), P(x1, y1, z1)],
        [P(x0, y1, z0), P(x0, y0, z0), P(x0, y0, z1), P(x0, y1, z1)],
    ):
        m.add_face(pts).attrs["color"] = list(color)
    return Group(m, name="box")


def _length(segs):
    return sum((q - p).length() for p, q in segs)


def test_two_crossing_squares_meet_on_one_segment():
    m = Mesh()
    a = m.add_face([V(0, 0), V(2, 0), V(2, 2), V(0, 2)])                 # z = 0
    b = m.add_face([V(1, -1, -1), V(1, 3, -1), V(1, 3, 1), V(1, -1, 1)])  # x = 1
    segs = X.cross(X.world_polys(a), X.world_polys(b))
    assert len(segs) == 1 and math.isclose(_length(segs), 2.0, abs_tol=1e-6)


def test_a_hole_interrupts_the_crossing():
    m = Mesh()
    a = m.add_face([V(0, 0), V(4, 0), V(4, 4), V(0, 4)],
                   [[V(1, 1), V(1, 3), V(3, 3), V(3, 1)]])
    b = m.add_face([V(2, -1, -1), V(2, 5, -1), V(2, 5, 1), V(2, -1, 1)])
    segs = X.cross(X.world_polys(a), X.world_polys(b))
    assert len(segs) == 2 and math.isclose(_length(segs), 2.0, abs_tol=1e-6)


def test_coplanar_faces_do_not_cross():
    m = Mesh()
    a = m.add_face([V(0, 0), V(2, 0), V(2, 2), V(0, 2)])
    b = m.add_face([V(1, 1), V(3, 1), V(3, 3), V(1, 3)])
    assert X.cross(X.world_polys(a), X.world_polys(b)) == []


def test_with_model_two_groups_leave_the_edges_outside_them():
    scene = Scene()
    hist = History(scene)
    a, b = _box(0, 0, 0, 2, 2, 2, RED), _box(1, 1, 1, 3, 3, 3, BLUE)
    scene.groups += [a, b]
    scene.selection = {a}
    segs = X.segments_for(scene, X.WITH_MODEL)
    assert len(segs) == 6 and math.isclose(_length(segs), 6.0, abs_tol=1e-6)
    faces_a = len(a.mesh.faces)
    hist.execute(build_add_edges(scene, segs, detect_faces=True))
    assert len(scene.mesh.edges) == 6                 # loose, the usual result
    assert len(a.mesh.faces) == faces_a               # the groups untouched
    hist.undo()
    assert not scene.mesh.edges


def test_with_model_splits_the_loose_faces_a_group_runs_through():
    scene = Scene()
    hist = History(scene)
    for f in _box(0, 0, 0, 2, 2, 2, RED).mesh.faces:
        scene.mesh.add_face(f.vertices)
    scene.groups.append(_box(1, -1, 1, 1.5, 3, 3, BLUE))   # a bar through
    scene.selection = set(scene.mesh.faces)
    segs = X.segments_for(scene, X.WITH_MODEL)
    hist.execute(build_add_edges(scene, segs, detect_faces=True))
    assert len(scene.mesh.faces) == 10                # 2 sides + top split
    assert solid_report(scene.mesh)[0]                # still closed


def test_with_selection_ignores_what_is_not_selected():
    scene = Scene()
    a, b = _box(0, 0, 0, 2, 2, 2, RED), _box(1, 1, 1, 3, 3, 3, BLUE)
    c = _box(1, -1, 1, 1.5, 3, 3, BLUE)
    scene.groups += [a, b, c]
    scene.selection = {a, b}
    only_ab = X.segments_for(scene, X.WITH_SELECTION)
    scene.selection = {a}
    with_model = X.segments_for(scene, X.WITH_MODEL)
    assert len(only_ab) == 6
    assert len(with_model) > len(only_ab)             # the bar counts too



def test_nearly_parallel_faces_do_not_divide_by_zero():
    """Two planes a hair apart in angle: QVector3D works in float32, so
    their normals' dot rounded to exactly 1 and the crossing line divided
    by zero — Intersect Faces died on a real model (found testing #541)."""
    a = X.world_polys(_box(0, 0, 0, 1, 1, 1, RED).mesh.faces[0])
    tilt = 2e-5
    m = Mesh()
    f = m.add_face([V(-1, -1, 0), V(2, -1, 0), V(2, 2, 2 * tilt),
                    V(-1, 2, 2 * tilt)])
    b = X.world_polys(f)
    assert X.cross(a, b) == []                        # no crossing, no crash


def test_the_numpy_box_test_finds_the_same_pairs():
    """The box test runs in NumPy blocks now; it must pick exactly the
    pairs the one-by-one ``_boxes_touch`` picked."""
    import random
    rnd = random.Random(3)
    polys = []
    for _ in range(120):
        x, y, z = rnd.uniform(0, 10), rnd.uniform(0, 10), rnd.uniform(0, 3)
        polys += [p for p in (X.world_polys(f) for f in _box(
            x, y, z, x + rnd.uniform(0.2, 2), y + rnd.uniform(0.2, 2),
            z + rnd.uniform(0.2, 2), RED).mesh.faces) if p is not None]
    lo, hi = X._boxes(polys)
    same = {(i, j) for i in range(len(polys)) for j in range(i + 1, len(polys))
            if X._boxes_touch(polys[i], polys[j])}
    assert set(X._touching(lo, hi, lo, hi, same=True)) == same
    half = len(polys) // 2
    a, b = polys[:half], polys[half:]
    la, ha = X._boxes(a)
    lb, hb = X._boxes(b)
    cross_pairs = {(i, j) for i in range(len(a)) for j in range(len(b))
                   if X._boxes_touch(a[i], b[j])}
    assert set(X._touching(la, ha, lb, hb, same=False)) == cross_pairs


def test_with_model_and_everything_selected_still_cuts():
    """Select All + With Model: the selection is cut against the whole
    model, itself included — taking it out of «the rest» left nothing
    (#541)."""
    scene = Scene()
    hist = History(scene)
    for f in _box(0, 0, 0, 2, 2, 2, RED).mesh.faces:
        scene.mesh.add_face(f.vertices)
    bar = _box(1, -1, 1, 1.5, 3, 3, BLUE)
    scene.groups.append(bar)
    scene.selection = set(scene.mesh.faces) | {bar}
    segs = X.segments_for(scene, X.WITH_MODEL)
    scene.selection = set(scene.mesh.faces)
    assert len(segs) == len(X.segments_for(scene, X.WITH_MODEL)) > 0
    scene.selection = set(scene.mesh.faces) | {bar}
    hist.execute(build_add_edges(scene, segs, detect_faces=True))
    assert len(scene.mesh.faces) == 10                # 2 sides + top split
    assert solid_report(scene.mesh)[0]


def _crossing_boxes(seed):
    """#1732's model: a 3 × 3 × 3 box and one from (2, 2, 1) to (5, 5, 2),
    loose, their faces added in a shuffled order."""
    import random
    loops = [list(f.vertices) for b in (_box(0, 0, 0, 3, 3, 3, RED),
                                        _box(2, 2, 1, 5, 5, 2, BLUE))
             for f in b.mesh.faces]
    random.Random(seed).shuffle(loops)
    scene = Scene()
    for loop in loops:
        scene.mesh.add_face(loop)
    return scene


def test_with_model_splits_every_wall_whatever_the_order():
    """#1732: Select All + With Model on two crossing boxes cut 16, 17 or
    18 faces, by the order the six segments and the faces came in. An
    edge Intersect adds lies on two faces at once; when it chord-split the
    first one, the cut it closed on the other was never looked for, and
    one or two walls kept the notch's edges without being split by them."""
    import itertools
    from collections import Counter
    for seed in range(3):
        scene = _crossing_boxes(seed)
        scene.selection = set(scene.mesh.faces)
        segs = X.segments_for(scene, X.WITH_MODEL)
        assert len(segs) == 6
        for perm in list(itertools.permutations(range(6)))[::12]:
            scene = _crossing_boxes(seed)
            History(scene).execute(build_add_edges(
                scene, [segs[i] for i in perm], detect_faces=True))
            planes = Counter()
            for f in scene.mesh.faces:
                n, c = f.normal(), f.vertices[0]
                axis = max(range(3), key=lambda i: abs((n.x(), n.y(),
                                                        n.z())[i]))
                planes[("xyz"[axis], round((c.x(), c.y(), c.z())[axis], 6))] += 1
            assert len(scene.mesh.faces) == 18, (seed, perm)
            # Each wall the other box runs through is cut in two.
            for wall in (("x", 3), ("y", 3), ("x", 2), ("y", 2),
                         ("z", 1), ("z", 2)):
                assert planes[wall] == 2, (seed, perm, wall)


def _xyz(v):
    return v.x(), v.y(), v.z()


def test_with_model_pieces_face_the_way_their_wall_did():
    """#1867: the six pieces inside the two boxes' overlap came out facing
    inwards: the heal's parity read the overlap as a void and turned them."""
    import itertools
    for seed in range(3):
        scene = _crossing_boxes(seed)
        wall_normal = {}
        for f in scene.mesh.faces:
            n = f.normal()
            axis = max(range(3), key=lambda i: abs(_xyz(n)[i]))
            wall_normal[("xyz"[axis], round(_xyz(f.vertices[0])[axis], 6))] = n
        scene.selection = set(scene.mesh.faces)
        segs = X.segments_for(scene, X.WITH_MODEL)
        for perm in list(itertools.permutations(range(6)))[::12]:
            scene = _crossing_boxes(seed)
            History(scene).execute(build_add_edges(
                scene, [segs[i] for i in perm], detect_faces=True))
            for f in scene.mesh.faces:
                n = f.normal()
                axis = max(range(3), key=lambda i: abs(_xyz(n)[i]))
                wall = ("xyz"[axis], round(_xyz(f.vertices[0])[axis], 6))
                assert QVector3D.dotProduct(n, wall_normal[wall]) > 0, (
                    seed, perm, wall)


def test_the_end_sunk_in_the_other_box_keeps_its_side_too():
    """The second box enters through the first one's top: its bottom is whole
    inside the overlap, no edge cuts it, and it was turned inwards."""
    scene = Scene()
    for box in (_box(0, 0, 0, 3, 3, 3, RED), _box(1, 1, 2, 2, 2, 4, BLUE)):
        for f in box.mesh.faces:
            scene.mesh.add_face([V(*_xyz(p)) for p in f.vertices])
    scene.selection = set(scene.mesh.faces)
    segs = X.segments_for(scene, X.WITH_MODEL)
    History(scene).execute(build_add_edges(scene, segs, detect_faces=True))
    assert len(scene.mesh.faces) == 17
    inside = [f for f in scene.mesh.faces
              if all(1 - 1e-4 <= p.x() <= 2 + 1e-4
                     and 1 - 1e-4 <= p.y() <= 2 + 1e-4
                     and 2 - 1e-4 <= p.z() <= 3 + 1e-4 for p in f.vertices)]
    assert len(inside) == 6
    for f in inside:
        assert QVector3D.dotProduct(
            f.centroid() - V(1.5, 1.5, 2.5), f.normal()) > 0
