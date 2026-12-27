# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""BIM tagging layer: tag → live quantities → CSV takeoff → persistence."""
from __future__ import annotations

import re

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D

from core.bim import (
    class_quantities,
    collect_objects,
    face_set_volume,
    next_object_id,
    quantities_csv,
    tag_faces,
    tag_group,
)
from core.edits import build_add_edges
from core.group import Group
from core.history import AddFaceCommand, History, MakeGroupCommand
from core.mesh import Mesh
from core.scene import Scene
from formats import igz
from formats.ifc import save_ifc
from tools.base import ToolContext
from tools.pushpull import PushPullTool


class _Vp:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)

    def update(self):
        pass

    def set_hover(self, *_):
        pass

    def set_suppressed_faces(self, *_):
        pass

    def flash_status(self, *a, **k):
        pass


def V(x, y, z=0.0):
    return QVector3D(x, y, z)


def _wall(scene, vp, x0=0.0, length=4.0, thick=0.25, height=2.6):
    pts = [V(x0, 0), V(x0 + length, 0), V(x0 + length, thick), V(x0, thick)]
    vp.history.execute(build_add_edges(
        scene, [(pts[i], pts[(i + 1) % 4]) for i in range(4)],
        detect_faces=False, extra=[AddFaceCommand(list(pts))]))
    pp = PushPullTool()
    pp.hovered_face = scene.mesh.faces[-1]
    pp._hover_group = None
    pp.on_click(ToolContext(viewport=vp, world=V(0, 0), screen=QPointF(0, 0),
                            modifiers=Qt.NoModifier, snap=None))
    pp.extrusion = height
    pp._commit(vp)


def test_tag_solid_reports_area_and_exact_volume():
    scene = Scene()
    vp = _Vp(scene)
    _wall(scene, vp)                                # 4.0 × 0.25 × 2.6 wall
    tag_faces(scene.mesh.faces, "IfcWall", "Muro eje A", next_object_id(scene))
    objs = collect_objects(scene)
    assert len(objs) == 1
    obj = objs[0]
    assert obj["class"] == "IfcWall" and obj["name"] == "Muro eje A"
    assert abs(obj["volume"] - 4.0 * 0.25 * 2.6) < 1e-6   # exact takeoff
    assert obj["area"] > 2 * 4.0 * 2.6                     # shell area


def test_open_face_set_has_area_but_no_volume():
    scene = Scene()
    f = scene.mesh.add_face([V(0, 0), V(3, 0), V(3, 2), V(0, 2)])
    tag_faces([f], "IfcSlab", "Losa", 1)
    obj = collect_objects(scene)[0]
    assert abs(obj["area"] - 6.0) < 1e-9
    assert obj["volume"] is None                    # honest: not watertight
    assert face_set_volume([f]) is None


def test_volume_holds_far_from_the_origin():
    # #1221: the tetrahedron sum ran from the world origin in single
    # precision, so a solid's volume degraded with its distance from the
    # origin (+0.5 % at 300 m, -73 % at 3 km for a column in the report).
    # The same wall must read the same volume wherever it stands; the
    # tolerance only grows with the float32 spacing of the positions
    # themselves at that magnitude.
    expected = 4.0 * 0.25 * 2.6
    for x0, tol in [(300.0, 1e-6), (3000.0, 1e-4), (30000.0, 1e-3)]:
        scene = Scene()
        vp = _Vp(scene)
        _wall(scene, vp, x0=x0)                     # 4.0 × 0.25 × 2.6 wall
        vol = face_set_volume(scene.mesh.faces)
        assert vol is not None
        assert abs(vol - expected) < tol, (x0, vol)


def test_two_objects_and_csv_takeoff():
    scene = Scene()
    vp = _Vp(scene)
    _wall(scene, vp, x0=0.0)
    tag_faces(scene.mesh.faces, "IfcWall", "Muro 1", next_object_id(scene))
    slab = scene.mesh.add_face([V(10, 0), V(12, 0), V(12, 2), V(10, 2)])
    tag_faces([slab], "IfcSlab", "Losa 1", next_object_id(scene))
    objs = collect_objects(scene)
    assert {o["class"] for o in objs} == {"IfcWall", "IfcSlab"}
    csv = quantities_csv(scene)
    lines = csv.strip().splitlines()
    assert lines[0] == "class,name,metrado,unit,area_m2,volume_m3,net_area_m2"
    assert len(lines) == 3
    # wall metrado = net side area (4.0 × 2.6), volume = 2.6 m³
    wall = next(ln for ln in lines if "IfcWall" in ln)
    assert ",10.4000,m2," in wall and ",2.6000," in wall
    slab = next(ln for ln in lines if "IfcSlab" in ln)
    assert ",4.0000,m2," in slab                    # 2×2 sheet, net area


def test_csv_gives_the_gross_and_the_net_area_like_the_report():
    """#1736: ``area_m2`` is the gross shell, openings included; the
    last column, ``net_area_m2``, leaves them out — the model report's
    area, so the two exports agree on the same object."""
    from core import model_report
    scene = Scene()
    wall = scene.mesh.add_face(
        [V(0, 0), V(4, 0), V(4, 3), V(0, 3)],
        [[V(1, 1), V(2, 1), V(2, 2), V(1, 2)]])     # a 1 × 1 opening
    tag_faces([wall], "IfcWall", "Muro", next_object_id(scene))
    head, row = quantities_csv(scene).strip().splitlines()
    cells = dict(zip(head.split(","), row.split(",")))
    assert float(cells["area_m2"]) == 12.0          # gross: 4 × 3
    assert float(cells["net_area_m2"]) == 11.0      # the opening left out
    report = model_report.collect_report(scene)[model_report.LAYER]
    assert sum(r["area"] for r in report) == float(cells["net_area_m2"])


def test_group_tag_and_igz_round_trip(tmp_path):
    scene = Scene()
    vp = _Vp(scene)
    _wall(scene, vp)
    vp.history.execute(MakeGroupCommand(list(scene.mesh.faces),
                                        list(scene.mesh.edges)))
    tag_group(scene.groups[0], "IfcColumn", "C-1")
    # loose tagged slab too
    slab = scene.mesh.add_face([V(10, 0), V(12, 0), V(12, 2), V(10, 2)])
    tag_faces([slab], "IfcSlab", "Losa", next_object_id(scene))

    p = tmp_path / "bim.igz"
    igz.save_scene(scene, p)
    scene2 = Scene()
    igz.load_into(scene2, p)
    objs = collect_objects(scene2)
    classes = {o["class"]: o for o in objs}
    assert classes["IfcColumn"]["name"] == "C-1"
    assert classes["IfcColumn"]["volume"] is not None      # group still solid
    assert classes["IfcSlab"]["volume"] is None


def test_wall_class_quantities_are_the_budget_measures():
    scene = Scene()
    vp = _Vp(scene)
    _wall(scene, vp)                                # 4.0 × 0.25 × 2.6
    qset, entries, (metrado, unit) = class_quantities(
        "IfcWall", scene.mesh.faces)
    assert qset == "Qto_WallBaseQuantities"
    q = {(kind, name): val for kind, name, val in entries}
    assert abs(q[("length", "Height")] - 2.6) < 1e-6
    assert abs(q[("length", "Length")] - 4.0) < 1e-6
    assert abs(q[("length", "Width")] - 0.25) < 1e-6
    assert abs(q[("area", "NetSideArea")] - 10.4) < 1e-6   # 4.0 × 2.6
    assert abs(q[("volume", "GrossVolume")] - 2.6) < 1e-6
    assert unit == "m2" and abs(metrado - 10.4) < 1e-6     # NOT the 24 m²
                                                           # shell area


def test_column_and_pile_quantities():
    scene = Scene()
    vp = _Vp(scene)
    _wall(scene, vp, length=0.3, thick=0.3, height=3.0)    # 0.3×0.3×3.0
    qset, entries, (metrado, unit) = class_quantities(
        "IfcColumn", scene.mesh.faces)
    q = {name: val for _, name, val in entries}
    assert abs(q["Length"] - 3.0) < 1e-6
    assert abs(q["CrossSectionArea"] - 0.09) < 1e-6
    assert unit == "m3" and abs(metrado - 0.27) < 1e-6
    # same solid tagged as pile bills by the metre
    _, _, (metrado, unit) = class_quantities("IfcPile", scene.mesh.faces)
    assert unit == "m" and abs(metrado - 3.0) < 1e-6


def test_door_dimensions_in_rotated_wall_plane():
    import math
    scene = Scene()
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    f = scene.mesh.add_face([V(0, 0, 0), V(0.9 * c, 0.9 * s, 0),
                             V(0.9 * c, 0.9 * s, 2.1), V(0, 0, 2.1)])
    qset, entries, (metrado, unit) = class_quantities("IfcDoor", [f])
    q = {name: val for _, name, val in entries}
    assert abs(q["Width"] - 0.9) < 1e-6            # true leaf width, not bbox
    assert abs(q["Height"] - 2.1) < 1e-6
    assert unit == "und" and metrado == 1.0


def test_slab_net_area_discounts_holes():
    scene = Scene()
    f = scene.mesh.add_face(
        [V(0, 0), V(4, 0), V(4, 3), V(0, 3)],
        hole_loops=[[V(1, 1), V(2, 1), V(2, 2), V(1, 2)]])
    _, entries, (metrado, unit) = class_quantities("IfcSlab", [f])
    q = {name: val for _, name, val in entries}
    assert abs(q["GrossArea"] - 12.0) < 1e-6
    assert abs(q["NetArea"] - 11.0) < 1e-6
    assert abs(metrado - 11.0) < 1e-6 and unit == "m2"


def test_face_net_area_method_agrees_with_bim_helper():
    """#742: the face itself knows its net area, and ``area()`` stays
    gross — the engine (heal thresholds, dominant normal) reads it."""
    from core.bim import face_net_area
    scene = Scene()
    f = scene.mesh.add_face(
        [V(0, 0), V(4, 0), V(4, 3), V(0, 3)],
        hole_loops=[[V(1, 1), V(2, 1), V(2, 2), V(1, 2)]])
    assert abs(f.area() - 12.0) < 1e-6
    assert abs(f.net_area() - 11.0) < 1e-6
    assert abs(face_net_area(f) - f.net_area()) < 1e-9
    plain = scene.mesh.add_face([V(5, 0), V(6, 0), V(6, 1), V(5, 1)])
    assert plain.net_area() == plain.area()


def test_tag_survives_pushpull_churn():
    # The reason tags live in attrs: the engine's rebuilds replace face
    # objects, and the tag must ride the identity-inheritance machinery.
    scene = Scene()
    vp = _Vp(scene)
    f = scene.mesh.add_face([V(0, 0), V(4, 0), V(4, 4), V(0, 4)])
    tag_faces([f], "IfcSlab", "Piso", 1)
    pp = PushPullTool()
    pp.hovered_face = f
    pp._hover_group = None
    pp.on_click(ToolContext(viewport=vp, world=V(0, 0), screen=QPointF(0, 0),
                            modifiers=Qt.NoModifier, snap=None))
    pp.extrusion = 0.3
    pp._commit(vp)
    tagged = [g for g in scene.mesh.faces if g.attrs.get("ifc")]
    assert tagged                                   # the tag survived the push


def _add_box(mesh, x0, x1, y0, y1, z0, z1, *, flip: bool = False):
    pts = [
        V(x, y, z)
        for z in (z0, z1)
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    ]
    quads = (
        (3, 2, 1, 0),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    )
    for quad in quads:
        loop = [pts[i] for i in (reversed(quad) if flip else quad)]
        mesh.add_face(loop)


def _layered_wall_mesh(layers: int) -> Mesh:
    mesh = Mesh()
    thickness = 0.3 / layers
    for i in range(layers):
        _add_box(mesh, 0.0, 6.0, i * thickness, (i + 1) * thickness, 0.0, 2.7)
    return mesh


def test_layered_wall_and_slab_quantities_match_solid():
    """Touching layers match a single-layer wall or slab in class_quantities
    and collect_objects without relaxing face_set_volume's 2-manifold rule."""
    for n in (1, 2, 3):
        mesh = _layered_wall_mesh(n)
        faces = list(mesh.faces)
        if n == 1:
            assert face_set_volume(faces) == pytest.approx(4.86, abs=1e-4)
        else:
            assert face_set_volume(faces) is None
        _qset, entries, (metrado, unit) = class_quantities("IfcWall", faces)
        q = {name: val for _kind, name, val in entries}
        assert q["Height"] == pytest.approx(2.7, abs=1e-4)
        assert q["Length"] == pytest.approx(6.0, abs=1e-4)
        assert q["Width"] == pytest.approx(0.3, abs=1e-4)
        assert q["GrossSideArea"] == pytest.approx(16.2, abs=1e-4)
        assert q["NetSideArea"] == pytest.approx(16.2, abs=1e-4)
        assert q["GrossVolume"] == pytest.approx(4.86, abs=1e-4)
        assert (metrado, unit) == (pytest.approx(16.2, abs=1e-4), "m2")

        slab = Mesh()
        t = 0.3 / n
        for i in range(n):
            _add_box(slab, 0.0, 6.0, 0.0, 4.0, i * t, (i + 1) * t)
        sfaces = list(slab.faces)
        if n == 1:
            assert face_set_volume(sfaces) == pytest.approx(7.2, abs=1e-4)
        else:
            assert face_set_volume(sfaces) is None
        _qset, entries, (metrado, unit) = class_quantities("IfcSlab", sfaces)
        q = {name: val for _kind, name, val in entries}
        assert q["Perimeter"] == pytest.approx(20.0, abs=1e-4)
        assert q["Width"] == pytest.approx(0.3, abs=1e-4)
        assert q["GrossArea"] == pytest.approx(24.0, abs=1e-4)
        assert q["NetArea"] == pytest.approx(24.0, abs=1e-4)
        assert q["GrossVolume"] == pytest.approx(7.2, abs=1e-4)
        assert (metrado, unit) == (pytest.approx(24.0, abs=1e-4), "m2")

    # collect_objects exposes the volume for loose faces, tagged groups, and
    # nested layer sub-groups (used by the BIM panel and Model Info).
    scene = Scene()
    wall_loose = _layered_wall_mesh(3)
    scene.mesh = wall_loose
    tag_faces(scene.mesh.faces, "IfcWall", "Loose3", 1)

    g_mesh = _layered_wall_mesh(2)
    g = Group(g_mesh, name="Group2")
    tag_group(g, "IfcWall", "Group2")
    scene.groups.append(g)

    parent = Group(Mesh(), name="Nested2")
    c1, c2 = Mesh(), Mesh()
    _add_box(c1, 0.0, 6.0, 0.0, 0.15, 0.0, 2.7)
    _add_box(c2, 0.0, 6.0, 0.15, 0.30, 0.0, 2.7)
    parent.adopt([Group(c1, name="L1"), Group(c2, name="L2")])
    tag_group(parent, "IfcWall", "Nested2")
    scene.groups.append(parent)

    # Untagged group holding face-tagged layered geometry ("group-faces" path).
    untagged = Group(_layered_wall_mesh(2), name="Container")
    tag_faces(untagged.mesh.faces, "IfcWall", "GroupFaces2", 2)
    scene.groups.append(untagged)

    by_name = {o["name"]: o for o in collect_objects(scene)}
    for name in ("Loose3", "Group2", "Nested2", "GroupFaces2"):
        assert by_name[name]["volume"] == pytest.approx(4.86, abs=1e-4)
    # collect_objects keeps the raw faces and shell area intact for consumers
    # such as IFC export (2-layer box = 12 faces, including both interface faces).
    assert len(by_name["Group2"]["faces"]) == 12
    assert by_name["Group2"]["area"] > 2 * 16.2 + 2 * 16.2 - 1e-4


def test_layered_wall_with_window_opening_turning_corner_and_roof():
    """Three-layer wall with a through window opening (including same-wound
    hole loops), a layered L-corner wall, and a two-layer roof."""
    mesh = Mesh()
    ys = (0.0, 0.10, 0.20, 0.30)
    wx0, wx1, wz0, wz1 = 2.0, 3.2, 0.9, 2.1
    for i in range(3):
        y0, y1 = ys[i], ys[i + 1]
        front_outer = [V(0.0, y0, 0.0), V(6.0, y0, 0.0),
                       V(6.0, y0, 2.7), V(0.0, y0, 2.7)]
        front_hole = [V(wx0, y0, wz0), V(wx0, y0, wz1),
                      V(wx1, y0, wz1), V(wx1, y0, wz0)]
        back_outer = [V(6.0, y1, 0.0), V(0.0, y1, 0.0),
                      V(0.0, y1, 2.7), V(6.0, y1, 2.7)]
        # Store the back hole with the same winding as back_outer to verify
        # hole-loop orientation normalisation during interface pairing.
        back_hole = [V(wx1, y1, wz0), V(wx0, y1, wz0),
                     V(wx0, y1, wz1), V(wx1, y1, wz1)]
        mesh.add_face(front_outer, [front_hole])
        mesh.add_face(back_outer, [back_hole])
        mesh.add_face([V(0.0, y0, 0.0), V(0.0, y1, 0.0),
                       V(6.0, y1, 0.0), V(6.0, y0, 0.0)])
        mesh.add_face([V(0.0, y0, 2.7), V(6.0, y0, 2.7),
                       V(6.0, y1, 2.7), V(0.0, y1, 2.7)])
        mesh.add_face([V(0.0, y0, 0.0), V(0.0, y0, 2.7),
                       V(0.0, y1, 2.7), V(0.0, y1, 0.0)])
        mesh.add_face([V(6.0, y0, 0.0), V(6.0, y1, 0.0),
                       V(6.0, y1, 2.7), V(6.0, y0, 2.7)])
        mesh.add_face([V(wx0, y0, wz0), V(wx1, y0, wz0),
                       V(wx1, y1, wz0), V(wx0, y1, wz0)])
        mesh.add_face([V(wx0, y0, wz1), V(wx0, y1, wz1),
                       V(wx1, y1, wz1), V(wx1, y0, wz1)])
        mesh.add_face([V(wx0, y0, wz0), V(wx0, y1, wz0),
                       V(wx0, y1, wz1), V(wx0, y0, wz1)])
        mesh.add_face([V(wx1, y0, wz0), V(wx1, y0, wz1),
                       V(wx1, y1, wz1), V(wx1, y1, wz0)])

    net_area = 6.0 * 2.7 - 1.2 * 1.2
    expected_vol = net_area * 0.30
    assert face_set_volume(mesh.faces) is None
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", mesh.faces)
    q = {name: val for _kind, name, val in entries}
    assert q["GrossVolume"] == pytest.approx(expected_vol, abs=1e-4)
    assert q["GrossSideArea"] == pytest.approx(16.2, abs=1e-4)
    assert q["NetSideArea"] == pytest.approx(net_area, abs=1e-4)
    assert q["Length"] == pytest.approx(6.0, abs=1e-4)
    assert q["Width"] == pytest.approx(0.30, abs=1e-4)
    assert metrado == pytest.approx(net_area, abs=1e-4)

    # Mitered L-corner two-layer wall (identical face-to-face interfaces).
    def _add_prism(m, poly, z0, z1):
        bot = [V(x, y, z0) for x, y in poly]
        top = [V(x, y, z1) for x, y in poly]
        m.add_face(list(reversed(bot)))
        m.add_face(top)
        for k in range(len(poly)):
            j = (k + 1) % len(poly)
            m.add_face([bot[k], bot[j], top[j], top[k]])

    l_wall = Mesh()
    _add_prism(l_wall, [(0.0, 0.0), (4.0, 0.0), (4.0, 0.15), (0.15, 0.15)], 0.0, 2.7)
    _add_prism(l_wall, [(0.0, 0.0), (0.15, 0.15), (0.15, 3.0), (0.0, 3.0)], 0.0, 2.7)
    _add_prism(l_wall, [(0.15, 0.15), (4.0, 0.15), (4.0, 0.30), (0.30, 0.30)], 0.0, 2.7)
    _add_prism(l_wall, [(0.15, 0.15), (0.30, 0.30), (0.30, 3.0), (0.15, 3.0)], 0.0, 2.7)
    expected_l_vol = (4.0 * 0.30 + 2.7 * 0.30) * 2.7
    expected_l_side = ((4.0 + 3.0) + (3.7 + 2.7)) * 2.7 / 2.0
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", l_wall.faces)
    q = {name: val for _kind, name, val in entries}
    assert q["GrossVolume"] == pytest.approx(expected_l_vol, abs=1e-4)
    assert q["GrossSideArea"] == pytest.approx(expected_l_side, abs=1e-2)
    assert q["Width"] == pytest.approx(0.30, abs=1e-2)
    assert metrado == pytest.approx(expected_l_side, abs=1e-2)

    # Two-layer flat roof does not double-count the upward contact face.
    roof = Mesh()
    _add_box(roof, 0.0, 6.0, 0.0, 4.0, 0.0, 0.15)
    _add_box(roof, 0.0, 6.0, 0.0, 4.0, 0.15, 0.30)
    _qset, entries, (metrado, _u) = class_quantities("IfcRoof", roof.faces)
    q = {name: val for _kind, name, val in entries}
    assert q["GrossVolume"] == pytest.approx(7.2, abs=1e-4)
    assert q["GrossArea"] == pytest.approx(24.0, abs=1e-4)
    assert metrado == pytest.approx(24.0, abs=1e-4)


def test_layered_edge_cases_and_differently_split_layers():
    """Differently-split layers produce no wall/slab quantity rather than a
    doubled one; degenerate/inconsistent layered inputs never forge volumes."""
    # 1 long layer against 2 short layers: must not double length or area.
    split_wall = Mesh()
    _add_box(split_wall, 0.0, 6.0, 0.0, 0.15, 0.0, 2.7)
    _add_box(split_wall, 0.0, 3.0, 0.15, 0.30, 0.0, 2.7)
    _add_box(split_wall, 3.0, 6.0, 0.15, 0.30, 0.0, 2.7)
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", split_wall.faces)
    q = {name: val for _kind, name, val in entries}
    assert "GrossVolume" not in q
    assert "Length" not in q
    assert "GrossSideArea" not in q
    assert metrado is None

    split_slab = Mesh()
    _add_box(split_slab, 0.0, 6.0, 0.0, 4.0, 0.0, 0.15)
    _add_box(split_slab, 0.0, 3.0, 0.0, 4.0, 0.15, 0.30)
    _add_box(split_slab, 3.0, 6.0, 0.0, 4.0, 0.15, 0.30)
    _qset, entries, (metrado, _u) = class_quantities("IfcSlab", split_slab.faces)
    assert entries == [] and metrado is None

    # Opposing-winding touching layers (co-oriented contact faces): rejected.
    opposing = Mesh()
    _add_box(opposing, 0.0, 6.0, 0.0, 0.20, 0.0, 2.7, flip=False)
    _add_box(opposing, 0.0, 6.0, 0.20, 0.30, 0.0, 2.7, flip=True)
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", opposing.faces)
    q = {name: val for _kind, name, val in entries}
    assert "GrossVolume" not in q and "Length" not in q and metrado is None

    # Zero-thickness opposite pair cancels completely without crashing.
    sheet = Mesh()
    pts = [V(0.0, 0.0, 0.0), V(2.0, 0.0, 0.0), V(2.0, 2.0, 0.0), V(0.0, 2.0, 0.0)]
    sheet.add_face(pts)
    sheet.add_face(list(reversed(pts)))
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", sheet.faces)
    assert entries == [] and metrado is None

    # Three coincident faces (2 forward, 1 opposite): only one pair cancels,
    # leaving the extra face so no bogus volume is reported.
    triple = _layered_wall_mesh(2)
    extra = [V(0.0, 0.15, 0.0), V(6.0, 0.15, 0.0),
             V(6.0, 0.15, 2.7), V(0.0, 0.15, 2.7)]
    triple.add_face(extra)
    _qset, entries, _m = class_quantities("IfcWall", triple.faces)
    q = {name: val for _kind, name, val in entries}
    assert "GrossVolume" not in q

    # Opposite outer loops with mismatched hole loops must NOT cancel.
    from core.bim import _drop_shared_faces
    mismatch = Mesh()
    outer = [V(0.0, 0.0, 0.0), V(6.0, 0.0, 0.0),
             V(6.0, 0.0, 2.7), V(0.0, 0.0, 2.7)]
    hole = [V(2.0, 0.0, 0.9), V(2.0, 0.0, 2.1),
            V(3.2, 0.0, 2.1), V(3.2, 0.0, 0.9)]
    mismatch.add_face(outer, [hole])
    mismatch.add_face(list(reversed(outer)))
    assert len(_drop_shared_faces(mismatch.faces)) == 2

    # Open straight wall composed of two adjacent non-overlapping coplanar
    # panels keeps its length and side area under wall_side's doubled guard.
    open_split = Mesh()
    open_split.add_face([V(0.0, 0.0, 0.0), V(3.0, 0.0, 0.0),
                         V(3.0, 0.0, 2.7), V(0.0, 0.0, 2.7)])
    open_split.add_face([V(3.0, 0.0, 0.0), V(6.0, 0.0, 0.0),
                         V(6.0, 0.0, 2.7), V(3.0, 0.0, 2.7)])
    _qset, entries, (metrado, _u) = class_quantities("IfcWall", open_split.faces)
    q = {name: val for _kind, name, val in entries}
    assert "GrossVolume" not in q
    assert q["Length"] == pytest.approx(6.0, abs=1e-4)
    assert q["GrossSideArea"] == pytest.approx(16.2, abs=1e-4)
    assert metrado == pytest.approx(16.2, abs=1e-4)


def test_layered_wall_ifc_export_stays_open_shell(tmp_path):
    """IFC export of a layered wall keeps IFCSHELLBASEDSURFACEMODEL /
    IFCOPENSHELL (never writing an invalid non-manifold IFCCLOSEDSHELL),
    while exporting the right wall quantities."""
    scene = Scene()
    g = Group(_layered_wall_mesh(2), name="LayeredWall")
    tag_group(g, "IfcWall", "LayeredWall")
    scene.groups.append(g)

    out = tmp_path / "layered_wall.ifc"
    assert save_ifc(scene, out) == 1
    text = out.read_text(encoding="utf-8")
    assert "IFCWALL(" in text
    assert "IFCOPENSHELL(" in text
    assert "IFCSHELLBASEDSURFACEMODEL(" in text
    assert "IFCCLOSEDSHELL(" not in text
    assert "IFCFACETEDBREP(" not in text
    m_vol = re.search(r"IFCQUANTITYVOLUME\('GrossVolume',\$,\$,([\d.]+),", text)
    m_len = re.search(r"IFCQUANTITYLENGTH\('Length',\$,\$,([\d.]+),", text)
    m_wid = re.search(r"IFCQUANTITYLENGTH\('Width',\$,\$,([\d.]+),", text)
    m_area = re.search(r"IFCQUANTITYAREA\('GrossSideArea',\$,\$,([\d.]+),", text)
    assert m_vol and abs(float(m_vol.group(1)) - 4.86) < 1e-3
    assert m_len and abs(float(m_len.group(1)) - 6.0) < 1e-3
    assert m_wid and abs(float(m_wid.group(1)) - 0.3) < 1e-3
    assert m_area and abs(float(m_area.group(1)) - 16.2) < 1e-3

    # A single-layer watertight wall still exports as IFCCLOSEDSHELL / Brep.
    solid_scene = Scene()
    sg = Group(_layered_wall_mesh(1), name="SolidWall")
    tag_group(sg, "IfcWall", "SolidWall")
    solid_scene.groups.append(sg)
    solid_out = tmp_path / "solid_wall.ifc"
    assert save_ifc(solid_scene, solid_out) == 1
    solid_text = solid_out.read_text(encoding="utf-8")
    assert "IFCCLOSEDSHELL(" in solid_text
    assert "IFCFACETEDBREP(" in solid_text
