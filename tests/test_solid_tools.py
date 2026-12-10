# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Solid Tools (core/solids.py, tools/solid_tools.py): what the classic
documentation says each one does, on two overlapping boxes."""
from __future__ import annotations

import math

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMatrix4x4, QVector3D

from core import solids
from core.group import Group, world_mesh
from core.history import History
from core.mesh import Mesh
from core.scene import Scene
from tools.base import ToolContext

pytest.importorskip("manifold3d")

RED, BLUE = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _box(x0, y0, z0, x1, y1, z1, color, name="box"):
    m = Mesh()
    P = V
    faces = [
        [P(x0, y0, z0), P(x0, y1, z0), P(x1, y1, z0), P(x1, y0, z0)],
        [P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)],
        [P(x0, y0, z0), P(x1, y0, z0), P(x1, y0, z1), P(x0, y0, z1)],
        [P(x1, y0, z0), P(x1, y1, z0), P(x1, y1, z1), P(x1, y0, z1)],
        [P(x1, y1, z0), P(x0, y1, z0), P(x0, y1, z1), P(x1, y1, z1)],
        [P(x0, y1, z0), P(x0, y0, z0), P(x0, y0, z1), P(x0, y1, z1)],
    ]
    for pts in faces:
        m.add_face(pts).attrs["color"] = list(color)
    return Group(m, name=name)


def _pair():
    return (_box(0, 0, 0, 2, 2, 2, RED, "A"),
            _box(1, 1, 1, 3, 3, 3, BLUE, "B"))


def _colours(g):
    return {tuple(f.attrs.get("color", ())) for f in g.mesh.faces}


# ---- What is a solid -------------------------------------------------------

def test_a_closed_box_is_a_solid_with_its_volume():
    a, _b = _pair()
    assert math.isclose(solids.solid_volume(a), 8.0, rel_tol=1e-9)


def test_an_open_box_is_not_a_solid():
    a, _b = _pair()
    a.mesh.remove_face(a.mesh.faces[0])
    assert solids.solid_volume(a) is None


def test_nested_groups_disqualify():
    a, b = _pair()
    a.adopt([b])
    assert solids.solid_volume(a) is None


# ---- The six operations ------------------------------------------------------

@pytest.mark.parametrize("op, volumes, removed", [
    (solids.OUTER_SHELL, [15.0], 2),
    (solids.UNION, [15.0], 2),
    (solids.SUBTRACT, [7.0], 2),        # A cuts B: B − A, A goes
    (solids.TRIM, [7.0], 1),            # the same, A stays
    (solids.INTERSECT, [1.0], 2),
    (solids.SPLIT, [7.0, 7.0, 1.0], 2),
])
def test_each_operation(op, volumes, removed):
    a, b = _pair()
    gone, made = solids.run(op, [a, b])
    assert len(gone) == removed
    assert [round(solids.solid_volume(g), 6) for g in made] == volumes
    assert all(g.xform is None for g in made)          # plain groups


def test_subtract_and_trim_cut_the_second_with_the_first():
    a, b = _pair()
    gone, (res,) = solids.run(solids.SUBTRACT, [a, b])
    assert gone == [a, b]
    # the result is B with a corner bitten out: every point of it lies in B
    for v in res.mesh.vertices:
        p = v.position
        assert all(1.0 - 1e-6 <= c <= 3.0 + 1e-6 for c in (p.x(), p.y(), p.z()))
    gone, (res,) = solids.run(solids.TRIM, [a, b])
    assert gone == [b]                                 # the cutter stays


def test_the_faces_of_a_cut_take_the_cutters_material():
    a, b = _pair()
    _gone, (res,) = solids.run(solids.SUBTRACT, [a, b])
    assert _colours(res) == {tuple(RED), tuple(BLUE)}
    red = [f for f in res.mesh.faces if f.attrs.get("color") == RED]
    assert len(red) == 3                               # the notch's walls


def test_the_result_has_clean_polygon_faces():
    a, b = _pair()
    _gone, (res,) = solids.run(solids.SUBTRACT, [a, b])
    m = res.mesh
    assert len(m.faces) == 9                           # 6 + the notch's 3
    assert len(m.vertices) - len(m.edges) + len(m.faces) == 2   # Euler
    assert len(m.vertices) == 14                       # no stray corners


def test_outer_shell_drops_an_inner_void_union_keeps_it():
    outer = _box(0, 0, 0, 4, 4, 4, RED, "cube")
    hollow = _box(1, 1, 1, 3, 3, 3, RED, "void")
    # a closed box with a box-shaped hole inside: flip the inner shell
    for f in list(hollow.mesh.faces):
        pts = list(reversed(f.vertices))
        outer.mesh.add_face(pts).attrs["color"] = RED
    other = _box(3, 3, 3, 5, 5, 5, BLUE)
    _g, (u,) = solids.run(solids.UNION, [outer, other])
    _g, (s,) = solids.run(solids.OUTER_SHELL, [outer, other])
    assert math.isclose(solids.solid_volume(u), 64 - 8 + 8 - 1, rel_tol=1e-6)
    assert math.isclose(solids.solid_volume(s), 64 + 8 - 1, rel_tol=1e-6)


def test_disjoint_solids_are_refused():
    a = _box(0, 0, 0, 1, 1, 1, RED)
    b = _box(5, 5, 5, 6, 6, 6, BLUE)
    with pytest.raises(solids.SolidError):
        solids.run(solids.SUBTRACT, [a, b])


def test_a_component_is_read_through_its_placement_and_left_alone():
    proto = _box(0, 0, 0, 2, 2, 2, RED).mesh
    inst = Group(proto, name="comp")
    xf = QMatrix4x4()
    xf.translate(10, 0, 0)
    inst.xform = xf
    twin = Group(proto, name="twin")
    twin.xform = QMatrix4x4()
    cutter = _box(11, 1, 1, 13, 3, 3, BLUE)
    faces_before = len(proto.faces)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, inst])
    assert res.xform is None and res.mesh is not proto   # a group comes out
    assert len(proto.faces) == faces_before              # definition intact
    xs = [v.position.x() for v in res.mesh.vertices]
    assert min(xs) >= 10.0 - 1e-6                        # in world space


def test_a_smooth_side_stays_smooth():
    """A cylinder with a bite out of it keeps soft seams on its side."""
    import core.edits  # noqa: F401  (Mesh helpers)
    m = Mesh()
    n, r, h = 24, 1.0, 2.0
    ring = [V(r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n))
            for k in range(n)]
    top = [p + V(0, 0, h) for p in ring]
    m.add_face(list(reversed(ring)))
    m.add_face(top)
    for k in range(n):
        m.add_face([ring[k], ring[(k + 1) % n], top[(k + 1) % n], top[k]])
    for k in range(n):
        e = m.find_edge(m.vertex_at(ring[k]), m.vertex_at(top[k]))
        e.soft = True
    cyl = Group(m, name="cyl")
    cutter = _box(0.5, -0.3, -1, 3, 0.3, 3, BLUE)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, cyl])
    assert sum(1 for e in res.mesh.edges if e.soft) >= n - 4


def _curved_cylinder(n=24, r=1.0, h=2.0):
    """A cylinder as Push/Pull leaves it: soft side seams, and each rim one
    curve (one click selects the whole circle)."""
    import core.edits  # noqa: F401  (Mesh helpers)
    m = Mesh()
    ring = [V(r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n))
            for k in range(n)]
    top = [p + V(0, 0, h) for p in ring]
    m.add_face(list(reversed(ring)))
    m.add_face(top)
    for k in range(n):
        m.add_face([ring[k], ring[(k + 1) % n], top[(k + 1) % n], top[k]])
    for k in range(n):
        m.find_edge(m.vertex_at(ring[k]), m.vertex_at(top[k])).soft = True
    m.tag_curve(ring)
    m.tag_curve(top)
    return Group(m, name="cyl")


def _curves_at(mesh, z):
    """Sizes of the curves whose edges all lie at height ``z``."""
    sizes: dict = {}
    for e in mesh.edges:
        if (e.curve is not None and abs(e.a.z() - z) < 1e-6
                and abs(e.b.z() - z) < 1e-6):
            sizes[e.curve] = sizes.get(e.curve, 0) + 1
    return sorted(sizes.values())


def test_a_circle_the_cut_does_not_touch_stays_one_curve():
    """A bite out of the side: both rims come out whole, as one curve each
    (they used to come out as 24 loose segments)."""
    cyl = _curved_cylinder()
    cutter = _box(0.5, -0.3, 0.5, 3, 0.3, 1.5, BLUE)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, cyl])
    assert _curves_at(res.mesh, 0.0) == [24]
    assert _curves_at(res.mesh, 2.0) == [24]


def test_a_circle_the_cut_breaks_is_one_curve_per_arc():
    cyl = _curved_cylinder()
    cutter = _box(0.5, -0.3, 1.0, 3, 0.3, 3, BLUE)      # notch through the top
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, cyl])
    assert _curves_at(res.mesh, 0.0) == [24]
    arcs = _curves_at(res.mesh, 2.0)
    assert len(arcs) == 1 and 20 <= arcs[0] < 24       # the rest of the rim


def test_a_cylinder_touching_a_side_leaves_the_cap_one_face():
    """#1863: one corner of the cylinder's circle lies on the box's side, so
    the hole meets the cap's outline there. The cap came out as a fan of
    triangles; it is one face with the circle as its hole."""
    box = _box(-1, -2, 0.5, 3, 2, 1.5, BLUE)
    _gone, (res,) = solids.run(solids.SUBTRACT, [_curved_cylinder(), box])
    for z in (0.5, 1.5):
        cap = [f for f in res.mesh.faces
               if all(abs(v.z() - z) < 1e-9 for v in f.vertices)]
        assert [len(f.holes) for f in cap] == [1]
        assert len(cap[0].holes[0]) == 24


def test_a_hidden_or_tagged_edge_keeps_its_flags():
    a, b = _pair()
    e = next(e for e in b.mesh.edges
             if e.a.z() == 3 and e.b.z() == 3 and e.a.x() == e.b.x() == 3)
    e.hidden = True
    e.layer = "Layer 2"
    _gone, (res,) = solids.run(solids.SUBTRACT, [a, b])
    kept = [e for e in res.mesh.edges
            if e.a.z() == 3 and e.b.z() == 3 and e.a.x() == e.b.x() == 3]
    assert kept and all(e.hidden and e.layer == "Layer 2" for e in kept)


# ---- The command ---------------------------------------------------------------

def test_one_undo_step_puts_everything_back():
    a, b = _pair()
    scene = Scene()
    hist = History(scene)
    scene.groups += [a, b]
    hist.execute(solids.SolidOperationCommand(solids.SUBTRACT, [a, b]))
    assert len(scene.groups) == 1 and scene.selection == set(scene.groups)
    hist.undo()
    assert scene.groups == [a, b]
    hist.redo()
    assert len(scene.groups) == 1


# ---- The tool ------------------------------------------------------------------

class _VP:
    def __init__(self, scene, picks):
        self.scene = scene
        self.history = History(scene)
        self._picks = list(picks)
        self.said = []

    def pick_group(self, x, y):
        return self._picks.pop(0) if self._picks else None

    def flash_status(self, text, msec=0):
        self.said.append(text)

    def update(self):
        pass


def _click(tool, vp):
    tool.on_click(ToolContext(viewport=vp, world=V(0, 0), screen=QPointF(0, 0),
                              modifiers=Qt.NoModifier, snap=None))


def test_the_tool_picks_one_then_two_and_the_first_cuts():
    from tools.solid_tools import SubtractTool
    a, b = _pair()
    scene = Scene()
    scene.groups += [a, b]
    vp = _VP(scene, [a, b])
    tool = SubtractTool()
    tool.on_activate(vp)
    _click(tool, vp)
    assert tool.first is a and tool.dragging
    _click(tool, vp)
    assert tool.first is None
    assert len(scene.groups) == 1
    assert math.isclose(solids.solid_volume(scene.groups[0]), 7.0, rel_tol=1e-6)


def test_the_tool_refuses_what_is_not_a_solid():
    from tools.solid_tools import UnionTool
    a, _b = _pair()
    open_box = _box(5, 5, 5, 6, 6, 6, BLUE)
    open_box.mesh.remove_face(open_box.mesh.faces[0])
    scene = Scene()
    scene.groups += [a, open_box]
    vp = _VP(scene, [open_box])
    tool = UnionTool()
    tool.on_activate(vp)
    _click(tool, vp)
    assert tool.first is None and vp.said


def test_union_runs_at_once_on_a_preselection():
    from tools.solid_tools import UnionTool
    a, b = _pair()
    scene = Scene()
    scene.groups += [a, b]
    scene.selection = {a, b}
    vp = _VP(scene, [])
    UnionTool().on_activate(vp)
    assert len(scene.groups) == 1
    assert math.isclose(solids.solid_volume(scene.groups[0]), 15.0, rel_tol=1e-6)


def test_a_wall_with_two_doors_in_a_row_takes_a_third_cut():
    """#227 (@fafecm): two door openings cut into a wall with their tops at
    one height, then a third Subtract refused «a flaw the operation cannot
    read». The wall face with two holes triangulates with a long edge
    running past both holes' top corners — fine to draw, not a closed
    triangle surface for the boolean. The conversion now splits those
    triangles when, and only when, the boolean refuses the plain one."""
    wall = _box(0, 0, 0, 10, 0.2, 3, RED, "wall")
    for x0, x1 in ((2, 3), (5, 6)):           # tops and bottoms aligned
        door = _box(x0, -1, 0.1, x1, 1, 2.1, BLUE, "door")
        removed, created = solids.run(solids.SUBTRACT, [door, wall])
        assert len(created) == 1
        wall = created[0]
    window = _box(7, -1, 1, 8, 1, 2, BLUE, "window")
    removed, created = solids.run(solids.SUBTRACT, [window, wall])
    assert len(created) == 1
    expected = 10 * 0.2 * 3 - 2 * (1 * 0.2 * 2) - 1 * 0.2 * 1
    assert abs(solids.solid_volume(created[0]) - expected) < 1e-6


def test_the_t_junction_split_keeps_the_surface():
    """The split adds a point inside each triangle it fans, never moves a
    corner and never drops area."""
    import numpy as np
    v = np.array([[0, 0, 0], [2, 0, 0], [1, 1, 0], [1, 0, 0]], dtype=float)
    t = np.array([[0, 1, 2]], dtype=np.uint32)      # (1,0,0) lies on 0-1
    f = np.array([7], dtype=np.uint32)
    v2, t2, f2 = solids._conform_t_junctions(v, t, f)
    assert np.allclose(v2[:4], v)
    assert set(f2.tolist()) == {7}
    area = sum(np.linalg.norm(np.cross(v2[b] - v2[a], v2[c] - v2[a])) / 2
               for a, b, c in t2.tolist())
    assert abs(area - 1.0) < 1e-12
    edges = {frozenset(e) for a, b, c in t2.tolist()
             for e in ((a, b), (b, c), (c, a))}
    assert frozenset((0, 1)) not in edges            # split at vertex 3


def _cylinder(n, r, h, cx=0.0, cy=0.0, z0=0.0, phase=0.0, color=BLUE,
              name="Cylinder Body"):
    m = Mesh()
    ring = [V(cx + r * math.cos(phase + 2 * math.pi * k / n),
              cy + r * math.sin(phase + 2 * math.pi * k / n), z0)
            for k in range(n)]
    top = [V(p.x(), p.y(), z0 + h) for p in ring]
    for pts in [list(reversed(ring)), top] + [
        [ring[k], ring[(k + 1) % n], top[(k + 1) % n], top[k]]
        for k in range(n)
    ]:
        m.add_face(pts).attrs["color"] = list(color)
    return Group(m, name=name)


def _cylinder_x(n, r, length, x0=-1.5, cy=0.0, cz=1.0, phase=0.0, color=RED,
                name="Round Cutter"):
    m = Mesh()
    ring = [V(x0,
              cy + r * math.cos(phase + 2 * math.pi * k / n),
              cz + r * math.sin(phase + 2 * math.pi * k / n))
            for k in range(n)]
    far = [V(x0 + length, p.y(), p.z()) for p in ring]
    for pts in [list(reversed(ring)), far] + [
        [ring[k], ring[(k + 1) % n], far[(k + 1) % n], far[k]]
        for k in range(n)
    ]:
        m.add_face(pts).attrs["color"] = list(color)
    return Group(m, name=name)


def _assert_watertight_edges(mesh):
    assert mesh.edges
    for e in mesh.edges:
        assert e.v0 is not e.v1
        assert len(e.faces) == 2
        assert len(set(e.faces)) == 2


def _assert_prefusion_loops_manifold(cutter, body):
    from collections import Counter
    sources = solids._Sources()
    ma = solids._to_manifold(cutter, sources, 0)
    mb = solids._to_manifold(body, sources, 1)
    loops = solids._loops_from(mb - ma, sources)
    assert loops
    edge_counts = Counter()
    for pts, _attrs, _fid in loops:
        keys = [p.toTuple() for p in pts]
        assert len(set(keys)) == 3
        for k in range(3):
            a, b = keys[k], keys[(k + 1) % 3]
            edge_counts[(a, b) if a <= b else (b, a)] += 1
    assert set(edge_counts.values()) == {2}


@pytest.mark.parametrize("angle_deg", [0.0, 3.75])
def test_subtracting_aligned_cylinders_preserves_watertight_topology(angle_deg):
    """#1845: subtracting an aligned cylinder with a sub-weld coordinate
    offset produced collapsed triangles during Mesh.add_face insertion
    (a self-loop edge and edges traversed four times). Normalizing kernel
    triangles to Mesh's welded vertices before fusion keeps both the
    unrotated cut and the 3.75-degree rotated control watertight."""
    from core.group import transformed_mesh

    body = _cylinder(48, 1.0, 2.0, 0.0, 0.0, 0.0, color=BLUE,
                     name="Cylinder Body")
    if angle_deg:
        xf = QMatrix4x4()
        xf.rotate(angle_deg, 0.0, 0.0, 1.0)
        body = Group(transformed_mesh(body.mesh, xf), name=body.name)
    cutter = _cylinder(48, 0.5, 3.0, 0.5, 1e-5, -0.5, color=RED,
                       name="Round Cutter")

    assert solids.is_solid(cutter)
    assert solids.is_solid(body)
    _assert_watertight_edges(cutter.mesh)
    _assert_watertight_edges(body.mesh)
    _assert_prefusion_loops_manifold(cutter, body)

    body_vol = solids.solid_volume(body)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, body])

    assert solids.is_solid(res)
    _assert_watertight_edges(res.mesh)
    vol = solids.solid_volume(res)
    assert vol is not None and 0.0 < vol < body_vol
    assert _colours(res) == {tuple(RED), tuple(BLUE)}


@pytest.mark.parametrize("angle_deg", [0.0, 3.75])
def test_subtracting_perpendicular_aligned_cylinders_stays_watertight(angle_deg):
    """A perpendicular round cutter with aligned ring phase and a small
    coordinate offset stays watertight with and without a 3.75-degree
    control rotation."""
    from core.group import transformed_mesh

    body = _cylinder(48, 1.0, 2.0, 0.0, 0.0, 0.0, color=BLUE,
                     name="Cylinder Body")
    if angle_deg:
        xf = QMatrix4x4()
        xf.rotate(angle_deg, 0.0, 0.0, 1.0)
        body = Group(transformed_mesh(body.mesh, xf), name=body.name)
    cutter = _cylinder_x(48, 0.5, 3.0, -1.5, 1e-5, 1.0, color=RED,
                         name="Round Cutter")

    assert solids.is_solid(cutter)
    assert solids.is_solid(body)
    _assert_watertight_edges(cutter.mesh)
    _assert_watertight_edges(body.mesh)
    _assert_prefusion_loops_manifold(cutter, body)

    body_vol = solids.solid_volume(body)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, body])

    assert solids.is_solid(res)
    _assert_watertight_edges(res.mesh)
    vol = solids.solid_volume(res)
    assert vol is not None and 0.0 < vol < body_vol
    assert _colours(res) == {tuple(RED), tuple(BLUE)}


def test_weld_normalization_aligns_attrs_and_unfused_fallback(monkeypatch):
    """Boundary-straddling vertices that Mesh welds together share one
    representative position, collapsed triangles drop while surviving
    face IDs stay aligned, and the unfused fallback path reuses the same
    normalized triangles."""
    import numpy as np

    # Vertices 0 and 1 straddle the 0.00005 cell boundary (distance 2e-5 < 1e-4)
    v = np.array([
        [0.00004, 0.0, 0.0],
        [0.00006, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
    ], dtype=np.float64)
    t = np.array([
        [0, 1, 2],      # collapses once 0 and 1 weld
        [1, 2, 3],      # survives with vertex 0's representative position
    ], dtype=np.int64)
    fid = np.array([11, 22], dtype=np.int64)

    reps, wt, out_fid = solids._weld_triangles(v, t, fid)
    assert len(wt) == 1
    assert out_fid.tolist() == [22]
    assert len(set(wt[0].tolist())) == 3
    assert len(reps) == 3

    # Exercise the unfused fallback path in _group_from_loops: force add_face
    # to fail on multi-vertex fused polygons (>3 corners) so every fused face
    # falls back to its normalized source triangles.
    body = _cylinder(48, 1.0, 2.0, 0.0, 0.0, 0.0, color=BLUE,
                     name="Cylinder Body")
    cutter = _cylinder(48, 0.5, 3.0, 0.5, 1e-5, -0.5, color=RED,
                       name="Round Cutter")
    real_add_face = Mesh.add_face
    fallback_hits = 0

    def fail_fused(self, outer, holes=None):
        nonlocal fallback_hits
        if len(list(outer)) > 3 or holes:
            fallback_hits += 1
            raise ValueError("force unfused fallback")
        return real_add_face(self, outer, holes)

    monkeypatch.setattr(Mesh, "add_face", fail_fused)
    body_vol = solids.solid_volume(body)
    _gone, (res,) = solids.run(solids.SUBTRACT, [cutter, body])

    assert fallback_hits > 0
    assert solids.is_solid(res)
    _assert_watertight_edges(res.mesh)
    vol = solids.solid_volume(res)
    assert vol is not None and 0.0 < vol < body_vol
    assert _colours(res) == {tuple(RED), tuple(BLUE)}
