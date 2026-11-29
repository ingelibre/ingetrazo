# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A slab was its largest face: divided by a line it lost the rest. It is one
face, whole, with its openings taken off as always; a shape that has none has
no number, and a plain slab reads exactly what it did."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import math  # noqa: E402
import random  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core import bim  # noqa: E402
from core.edits import build_add_edges  # noqa: E402
from core.group import Group  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.orient import orient_outward  # noqa: E402
from core.scene import Scene  # noqa: E402
from tests.test_bim_measures import _box, _far, _measure, _prism, _rot  # noqa: E402

_PLAN = [(0, 0), (6, 0), (6, 4), (0, 4)]
_HOLE = [(2, 1), (3.5, 1), (3.5, 2.2), (2, 2.2)]


def _faces(cls, mesh, *xforms):
    scene = Scene()
    g = Group(mesh, name="G")
    m = QMatrix4x4()
    for x in xforms:
        m = x * m
    if xforms:
        g.xform = m
    bim.tag_group(g, cls, "G")
    scene.groups.append(g)
    return bim.object_faces(bim.collect_objects(scene)[0])


def _as_before(faces):
    """The formulas of 0.6.3 for an IfcSlab."""
    big = max(faces, key=lambda f: f.area())
    net = bim.face_net_area(big)
    q = {"Perimeter": sum(
        (big.loop[i].position
         - big.loop[(i + 1) % len(big.loop)].position).length()
        for i in range(len(big.loop))),
        "GrossArea": big.area(), "NetArea": net}
    volume = bim.face_set_volume(faces)
    if volume is not None:
        q.update(Width=volume / net, GrossVolume=volume)
    return q, net


def _lines(mesh, z, *lines):
    scene = Scene()
    scene.mesh = mesh
    for a, b in lines:
        build_add_edges(scene, [(V(*a, z), V(*b, z))],
                        detect_faces=True).do(scene)
    assert bim.face_set_volume(mesh.faces) is not None
    return mesh


def _divided(where, hole=False, lines=(((0, 3), (6, 3)),)):
    mesh = _prism(_PLAN, .2, _HOLE if hole else None)
    orient_outward(mesh)
    if where in ("top", "both"):
        _lines(mesh, .2, *lines)
    if where in ("bottom", "both"):
        _lines(mesh, 0, *lines)
    return mesh


PLACES = {"as drawn": (), "turned": (_rot(37, 0, 0, 1),),
          "sloping": (_rot(25, 1, 0, 0),),
          "sloping, turned and far": (_rot(33, 1, 2, 0), _far())}


@pytest.mark.parametrize("xf", list(PLACES))
@pytest.mark.parametrize("hole", [False, True])
@pytest.mark.parametrize("where", ["top", "bottom", "both"])
def test_a_divided_slab_is_whole_once(where, hole, xf):
    got, q = _measure("IfcSlab", _divided(where, hole), *PLACES[xf])
    net = 24.0 - (1.8 if hole else 0.0)
    assert got == pytest.approx(net, rel=3e-4)
    assert q["NetArea"] == got
    assert q["GrossArea"] == pytest.approx(24.0, rel=3e-4)
    assert q["Perimeter"] == pytest.approx(20.0, rel=3e-4)
    assert q["Width"] == pytest.approx(.2, rel=3e-3)


def test_lines_in_both_directions_and_not_the_same_above_and_below():
    cross = (((0, 3), (6, 3)), ((2, 0), (2, 3)), ((4, 3), (4, 4)))
    mesh = _divided("top", lines=cross)
    _lines(mesh, 0, ((0, 1), (6, 1)), ((3, 1), (3, 4)))
    got, q = _measure("IfcSlab", mesh)
    assert got == pytest.approx(24.0, abs=1e-4)
    assert q["Perimeter"] == pytest.approx(20.0, abs=1e-4)


def _divided_across_its_hole():
    """The top in four, the lines running into the hole's sides."""
    m = Mesh()
    xs, ys = (0, 2, 3.5, 6), (0, 1, 2.2, 4)
    cells = [(i, j) for i in range(3) for j in range(3) if (i, j) != (1, 1)]

    def rect(i, j, z, up):
        p = [V(xs[i], ys[j], z), V(xs[i + 1], ys[j], z),
             V(xs[i + 1], ys[j + 1], z), V(xs[i], ys[j + 1], z)]
        m.add_face(p if up else p[::-1])

    for i, j in cells:
        rect(i, j, .2, True)
        rect(i, j, 0, False)
        for di, dj, (ax, ay), (bx, by) in (
                (0, -1, (0, 0), (1, 0)), (1, 0, (1, 0), (1, 1)),
                (0, 1, (1, 1), (0, 1)), (-1, 0, (0, 1), (0, 0))):
            if (i + di, j + dj) in cells:
                continue
            a = (xs[i + ax], ys[j + ay])
            b = (xs[i + bx], ys[j + by])
            m.add_face([V(*a, 0), V(*b, 0), V(*b, .2), V(*a, .2)])
    assert bim.face_set_volume(m.faces) is not None
    return m


@pytest.mark.parametrize("xf", list(PLACES))
def test_a_hole_the_lines_run_into_is_taken_off(xf):
    got, q = _measure("IfcSlab", _divided_across_its_hole(), *PLACES[xf])
    assert got == pytest.approx(24.0 - 1.8, rel=3e-4)
    assert q["GrossArea"] == pytest.approx(24.0, rel=3e-4)
    assert q["Perimeter"] == pytest.approx(20.0, rel=3e-4)


def _along_y(profile, length):
    m = Mesh()
    a = [V(x, 0, z) for x, z in profile]
    b = [V(x, length, z) for x, z in profile]
    m.add_face(a)
    m.add_face(b[::-1])
    for i in range(len(a)):
        j = (i + 1) % len(a)
        m.add_face([a[j], a[i], b[i], b[j]])
    return m


def test_a_sloping_slab_cut_plumb_and_divided():
    rise = 4 * math.tan(math.radians(30))
    # The top in two along the slope's middle.
    m = _along_y([(0, 0), (4, rise), (4, rise + .25), (2, rise / 2 + .25),
                  (0, .25)], 5)
    got, q = _measure("IfcSlab", m)
    assert got == pytest.approx(5 * 4 / math.cos(math.radians(30)), abs=1e-3)
    assert q["Width"] == pytest.approx(.25 * math.cos(math.radians(30)), rel=1e-3)


def test_drop_beams_a_sunken_part_and_hollow_cores():
    # A beam hanging under it: the top is whole, the bottom is not.
    beam = _along_y([(0, 0), (3, 0), (3, -.4), (3.3, -.4), (3.3, 0), (6, 0),
                     (6, .2), (0, .2)], 4)
    assert _measure("IfcSlab", beam)[0] == pytest.approx(24.0, abs=1e-4)
    # An upstand: the bottom is.
    up = _along_y([(0, 0), (6, 0), (6, .6), (5.5, .6), (5.5, .2), (0, .2)], 4)
    assert _measure("IfcSlab", up)[0] == pytest.approx(24.0, abs=1e-4)
    # Sunken in the middle: whole on the bottom, whichever is read first.
    m = _prism(_PLAN, .2)
    top = next(f for f in m.faces if all(abs(p.z() - .2) < 1e-6
                                         for p in f.vertices))
    m.remove_face(top)
    m.add_face([V(x, y, .2) for x, y in _PLAN],
               [[V(x, y, .2) for x, y in _HOLE]])
    m.add_face([V(x, y, .1) for x, y in _HOLE])
    for k in range(4):
        (ax, ay), (bx, by) = _HOLE[k], _HOLE[(k + 1) % 4]
        m.add_face([V(bx, by, .1), V(ax, ay, .1), V(ax, ay, .2), V(bx, by, .2)])
    assert bim.face_set_volume(m.faces) is not None
    assert _measure("IfcSlab", m)[0] == pytest.approx(24.0, abs=1e-4)
    # A core along it: its floor looks up too, under the top.
    core = _along_y([(0, 0), (6, 0), (6, .3), (0, .3)], 4)
    for f in [f for f in core.faces if len(f.loop) == 4
              and len({round(p.y(), 4) for p in f.vertices}) == 1]:
        y = f.vertices[0].y()
        core.remove_face(f)
        core.add_face(f.vertices, [[V(1, y, .1), V(5, y, .1), V(5, y, .2),
                                    V(1, y, .2)]])
    ring = [(1, .1), (5, .1), (5, .2), (1, .2)]
    for k in range(4):
        (ax, az), (bx, bz) = ring[k], ring[(k + 1) % 4]
        core.add_face([V(ax, 0, az), V(bx, 0, bz), V(bx, 4, bz), V(ax, 4, az)])
    assert bim.face_set_volume(core.faces) is not None
    got, q = _measure("IfcSlab", core)
    assert got == pytest.approx(24.0, abs=1e-4)


def test_what_has_no_whole_face_has_no_number():
    stepped = _along_y([(0, 0), (3, 0), (3, .5), (6, .5), (6, .7), (2.8, .7),
                        (2.8, .2), (0, .2)], 4)
    folded = _along_y([(0, 0), (3, 1.7), (6, 0), (6, .2), (3, 1.9), (0, .2)], 4)
    two = Mesh()
    for z in (0.0, 3.0):
        for f in _box(6, 4, .2).faces:
            two.add_face([p + V(0, 0, z) for p in f.vertices])
    for mesh in (stepped, folded, two):
        assert bim.face_set_volume(mesh.faces) is not None
        got, q = _measure("IfcSlab", mesh)
        assert got is None
        assert set(q) == {"GrossVolume"}
    sheets = Mesh()                                # open: two levels, adjoining
    sheets.add_face([V(0, 0, 0), V(3, 0, 0), V(3, 4, 0), V(0, 4, 0)])
    sheets.add_face([V(3, 0, .5), V(6, 0, .5), V(6, 4, .5), V(3, 4, .5)])
    assert _measure("IfcSlab", sheets)[0] is None
    twice = Mesh()                                 # open: one face on another
    twice.add_face([V(0, 0, 0), V(6, 0, 0), V(6, 4, 0), V(0, 4, 0)])
    twice.add_face([V(1, 1, 0), V(3, 1, 0), V(3, 3, 0), V(1, 3, 0)])
    assert _measure("IfcSlab", twice)[0] is None
    row = None
    scene = Scene()
    g = Group(stepped, name="Stepped")
    bim.tag_group(g, "IfcSlab", "Stepped")
    scene.groups.append(g)
    row = bim.quantities_csv(scene).splitlines()[1].split(",")
    assert row[2:4] == ["", "m2"]


def test_open_sheets_and_shells():
    m = Mesh()
    m.add_face([V(0, 0, 0), V(6, 0, 0), V(6, 3, 0), V(0, 3, 0)])
    m.add_face([V(0, 3, 0), V(6, 3, 0), V(6, 4, 0), V(0, 4, 0)])
    got, q = _measure("IfcSlab", m)
    assert got == pytest.approx(24.0, abs=1e-5)
    assert q["Perimeter"] == pytest.approx(20.0, abs=1e-5)
    # A line of one panel ending on its neighbour's side.
    m = Mesh()
    m.add_face([V(0, 0, 0), V(6, 0, 0), V(6, 3, 0), V(0, 3, 0)])
    m.add_face([V(0, 3, 0), V(2, 3, 0), V(2, 4, 0), V(0, 4, 0)])
    m.add_face([V(2, 3, 0), V(6, 3, 0), V(6, 4, 0), V(2, 4, 0)])
    got, q = _measure("IfcSlab", m)
    assert got == pytest.approx(24.0, abs=1e-5)
    assert q["GrossArea"] == pytest.approx(24.0, abs=1e-5)
    assert q["Perimeter"] == pytest.approx(20.0, abs=1e-5)
    shell = _divided("both")
    shell.remove_face(next(f for f in shell.faces
                           if abs(f.normal().z()) < .1))
    assert _measure("IfcSlab", shell)[0] == pytest.approx(24.0, abs=1e-4)


# ---- Nothing else moves ------------------------------------------------------
def _ring(n, r, cx=0.0, cy=0.0):
    return [(cx + r * math.cos(2 * math.pi * k / n),
             cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def test_a_plain_slab_reads_exactly_what_it_did():
    r = random.Random(11)
    for k in range(60):
        x, y, t = r.uniform(1, 12), r.uniform(1, 12), r.uniform(.08, .6)
        hole = [(x * .3, y * .3), (x * .5, y * .3), (x * .5, y * .6),
                (x * .3, y * .6)]
        meshes = [lambda: _box(x, y, t),
                  lambda: _prism([(0, 0), (x, 0), (x, y), (0, y)], t, hole),
                  lambda: _prism([(0, 0), (x, 0), (x, y / 2), (x / 2, y / 2),
                                  (x / 2, y), (0, y)], t),
                  lambda: _prism(_ring(24, x / 2), t, _ring(12, x / 5))]
        place = QMatrix4x4()
        place.translate(r.uniform(-50, 50), r.uniform(-50, 50), r.uniform(0, 9))
        scale = QMatrix4x4()
        scale.scale(r.choice((-1, 1)) * r.uniform(.8, 1.2), r.uniform(.8, 1.2),
                    r.uniform(.8, 1.2))
        turn = _rot(r.uniform(0, 360), 0, 0, 1)
        slope = _rot(r.uniform(5, 50), r.random() + .1, r.random(), 0)
        mesh = meshes[k % 4]()
        for xf in ((), (place,), (scale,), (turn, place), (slope,),
                   (scale, slope, turn, place)):
            want, metrado = _as_before(_faces("IfcSlab", mesh, *xf))
            got, q = _measure("IfcSlab", mesh, *xf)
            assert got == metrado and q == want


def test_a_slab_wound_any_way_reads_what_it_did():
    for k in range(6):
        mesh = _box(6, 4, .2)
        mesh.faces[k].loop.reverse()
        faces = list(mesh.faces)
        want, metrado = _as_before(faces)
        _set, entries, (got, _unit) = bim.class_quantities("IfcSlab", faces)
        assert got == metrado and {n: v for _k, n, v in entries} == want


@pytest.mark.parametrize("cls", ["IfcColumn", "IfcFooting", "IfcCovering",
                                 "IfcRoof"])
def test_the_other_classes_do_not_see_it(cls, monkeypatch):
    from core import bim_shape
    monkeypatch.setattr(bim_shape, "slab_side",
                        lambda *_a: pytest.fail("not a slab"))
    assert _measure(cls, _divided("both"))[0] is not None
