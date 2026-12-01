# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The takeoff gave false numbers without a word: a wall was its largest
face (one line across it and 12 m² became 7.20) and a linear piece its box
in the world's axes (6 m at 45° became 4.31). What can be measured is, what
cannot has no number; a plain prism reads exactly what it always did."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import math  # noqa: E402
import random  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core import bim  # noqa: E402
from core.group import Group  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402


def _prism(poly, h, hole=None, cuts=()):
    """``poly`` raised to ``h``, its sides divided at the heights ``cuts``."""
    m = Mesh()
    levels = [0.0, *cuts, h]

    def ring(p, z):
        return [V(x, y, z) for x, y in p]

    m.add_face(ring(poly[::-1], 0), [ring(hole, 0)] if hole else None)
    m.add_face(ring(poly, h), [ring(hole[::-1], h)] if hole else None)
    for p in [poly] + ([hole[::-1]] if hole else []):
        for i in range(len(p)):
            a, b = p[i], p[(i + 1) % len(p)]
            for z0, z1 in zip(levels, levels[1:]):
                m.add_face([V(*a, z0), V(*b, z0), V(*b, z1), V(*a, z1)])
    return m


def _box(x, y, z):
    return _prism([(0, 0), (x, 0), (x, y), (0, y)], z)


def _measure(cls, mesh, *xforms):
    scene = Scene()
    g = Group(mesh, name="G")
    m = QMatrix4x4()
    for x in xforms:
        m = x * m
    if xforms:
        g.xform = m
    bim.tag_group(g, cls, "G")
    scene.groups.append(g)
    obj = bim.collect_objects(scene)[0]
    entries = {n: v for _k, n, v in
               bim.class_quantities(cls, bim.object_faces(obj))[1]}
    return bim.object_metrado(obj)[0], entries


def _rot(deg, *axis):
    m = QMatrix4x4()
    m.rotate(deg, *axis)
    return m


def _far():
    m = QMatrix4x4()
    m.translate(800, 500, 30)
    return m


# ---- Walls -------------------------------------------------------------------
_W = [(0, 0), (4, 0), (4, .15), (0, .15)]
_L = [(0, 0), (4, 0), (4, 3), (3.85, 3), (3.85, .15), (0, .15)]
_RING = [(0, 0), (4, 0), (4, 3), (0, 3)]
_INNER = [(.15, .15), (3.85, .15), (3.85, 2.85), (.15, 2.85)]


def _arc(n=24, r=5.0, t=.15):
    out = [(r * math.cos(math.pi * i / n), r * math.sin(math.pi * i / n))
           for i in range(n + 1)]
    return out + [((r - t) * math.cos(math.pi * i / n),
                   (r - t) * math.sin(math.pi * i / n))
                  for i in range(n, -1, -1)]


@pytest.mark.parametrize("cuts", [(), (1.2,), (.5, 1.2, 2.0)])
def test_a_wall_divided_by_lines_is_whole(cuts):
    got, q = _measure("IfcWall", _prism(_W, 3, cuts=cuts))
    assert got == pytest.approx(12.0, abs=1e-5)
    assert q["Length"] == pytest.approx(4.0, abs=1e-5)
    assert q["Width"] == pytest.approx(.15, abs=1e-5)
    assert q["GrossSideArea"] == pytest.approx(12.0, abs=1e-5)


#: Turning walls are measured on their axis: the mean of their two sides.
TURNING = {
    "L": (_prism(_L, 2.5), 2.5 * (3.925 + 2.925)),
    "L with lines": (_prism(_L, 2.5, cuts=(.5, 1.2)), 2.5 * (3.925 + 2.925)),
    "U": (_prism([(0, 0), (4, 0), (4, 3), (3.85, 3), (3.85, .15), (.15, .15),
                  (.15, 3), (0, 3)], 2.5), 2.5 * (3.85 + 2 * 2.925)),
    "ring": (_prism(_RING, 2.5, _INNER), 33.5),
    "curved": (_prism(_arc(), 3), 3 * 24 * 2 * 4.925 * math.sin(math.pi / 48)),
}


@pytest.mark.parametrize("xf", [(), (_rot(37, 0, 0, 1),),
                                (_rot(20, 0, 0, 1), _far())])
@pytest.mark.parametrize("name", list(TURNING))
def test_a_wall_that_turns_is_measured_on_its_axis(name, xf):
    mesh, area = TURNING[name]
    got, q = _measure("IfcWall", mesh, *xf)
    assert got == pytest.approx(area, rel=1e-3)
    assert q["Width"] == pytest.approx(.15, rel=5e-3)
    assert q["GrossVolume"] == pytest.approx(got * q["Width"], rel=1e-4)


def test_a_battered_wall_pilasters_and_a_gable_keep_their_side():
    def along_y(profile, length):
        m = Mesh()
        a = [V(x, 0, z) for x, z in profile]
        b = [V(x, length, z) for x, z in profile]
        m.add_face(a)
        m.add_face(b[::-1])
        for i in range(len(a)):
            j = (i + 1) % len(a)
            m.add_face([a[j], a[i], b[i], b[j]])
        return m
    got, _ = _measure("IfcWall", along_y([(0, 0), (.6, 0), (.2, 3), (0, 3)], 5))
    assert got == pytest.approx(5 * math.hypot(.4, 3), abs=1e-4)
    got, _ = _measure("IfcWall", along_y(
        [(0, 0), (4, 0), (4, 3), (2, 4), (0, 3)], .15))
    assert got == pytest.approx(14.0, abs=1e-4)
    got, _ = _measure("IfcWall", _prism(
        [(0, 0), (4, 0), (4, .15), (3, .15), (3, .3), (2.7, .3), (2.7, .15),
         (0, .15)], 3))
    assert got == pytest.approx(12.0, abs=1e-4)


def test_a_low_thick_wall_is_its_side_and_not_its_top():
    got, q = _measure("IfcWall", _box(4, .4, .3))
    assert got == pytest.approx(1.2, abs=1e-5)
    assert q["Length"] == pytest.approx(4.0, abs=1e-5)


def test_what_is_no_wall_has_no_number():
    circle = [(math.cos(math.pi * i / 12), math.sin(math.pi * i / 12))
              for i in range(24)]
    for mesh in (_prism(circle, 3), _prism([(0, 0), (3, 0), (1, 2)], 3)):
        got, q = _measure("IfcWall", mesh)
        assert got is None
        assert not {"Length", "Width", "GrossSideArea", "NetSideArea"} & set(q)
        assert q["GrossVolume"] > 0              # what is known stays
    # Open sheets round a corner: which side is which, nothing says.
    m = Mesh()
    m.add_face([V(0, 0, 0), V(4, 0, 0), V(4, 0, 3), V(0, 0, 3)])
    m.add_face([V(4, 0, 0), V(4, 3, 0), V(4, 3, 3), V(4, 0, 3)])
    assert _measure("IfcWall", m)[0] is None


def test_an_open_sheet_divided_is_whole():
    m = Mesh()
    m.add_face([V(0, 0, 0), V(4, 0, 0), V(4, 0, 1.2), V(0, 0, 1.2)])
    m.add_face([V(0, 0, 1.2), V(4, 0, 1.2), V(4, 0, 3), V(0, 0, 3)])
    assert _measure("IfcWall", m)[0] == pytest.approx(12.0, abs=1e-5)
    box = _box(4, .15, 3)                         # its bottom missing
    box.remove_face(box.faces[0])
    assert _measure("IfcWall", box)[0] == pytest.approx(12.0, abs=1e-5)


# ---- Openings ----------------------------------------------------------------
def _pierced(openings, length=4.0, thick=.15, height=3.0, line=None):
    """A wall with ``(x, z, w, h)`` openings through it, its sides divided at
    the height ``line``: between openings, or across them."""
    from core import openings as op
    from core.history import History, InsertGroupCommand
    from tests.test_cut_opening_1272 import _window
    from core.edits import build_add_edges
    scene = Scene()
    scene.mesh = _prism([(0, 0), (length, 0), (length, thick), (0, thick)],
                        height)
    from core.orient import orient_outward
    orient_outward(scene.mesh)
    if line is not None:
        for y in (0.0, thick):
            build_add_edges(scene, [(V(0, y, line), V(length, y, line))],
                            detect_faces=True).do(scene)
    history = History(scene)
    for x, z, w, h in openings:
        g = _window(x=x, z=z, w=w, h=h)
        history.execute(InsertGroupCommand(g))
        assert op.made(g)["a"]
    return scene.mesh


@pytest.mark.parametrize("line", [None, 2.6, 1.5, .5])
def test_openings_are_taken_off_lines_or_not(line):
    openings = [(.4, .9, 1.0, 1.2), (2.0, 1.0, .8, .9), (3.0, 0.0, .8, 2.1)]
    got, q = _measure("IfcWall", _pierced(openings, line=line))
    off = sum(w * h for _x, _z, w, h in openings)
    assert got == pytest.approx(12.0 - off, abs=1e-4)
    # A door is a notch in the side, as it always was; windows are gross.
    assert q["GrossSideArea"] == pytest.approx(12.0 - .8 * 2.1, abs=1e-4)
    assert q["Width"] == pytest.approx(.15, abs=1e-4)


# ---- Linear pieces -----------------------------------------------------------
@pytest.mark.parametrize("cls", ["IfcMember", "IfcBeam", "IfcReinforcingBar"])
@pytest.mark.parametrize("xf", [
    (_rot(45, 0, 1, 0),), (_rot(45, 0, 0, 1),), (_rot(33, 1, 2, 3),),
    (_rot(33, 1, 2, 3), _far())])
def test_a_piece_is_as_long_as_its_axis(cls, xf):
    for poly in ([(0, 0), (.1, 0), (.1, .1), (0, .1)],
                 [(.05 * math.cos(k / 6 * math.pi),
                   .05 * math.sin(k / 6 * math.pi)) for k in range(12)]):
        _m, q = _measure(cls, _prism(poly, 6), *xf)
        assert q["Length"] == pytest.approx(6.0, abs=2e-3)
    assert bim.METRADO_UNIT[cls] != "m" or _m == pytest.approx(6.0, abs=2e-3)


def test_a_raked_pile_and_a_turned_railing():
    circle = [(.3 * math.cos(k / 12 * math.pi), .3 * math.sin(k / 12 * math.pi))
              for k in range(24)]
    assert _measure("IfcPile", _prism(circle, 8), _rot(15, 0, 1, 0))[0] \
        == pytest.approx(8.0, abs=1e-4)
    assert _measure("IfcRailing", _box(4, .05, 1), _rot(45, 0, 0, 1))[0] \
        == pytest.approx(4.0, abs=1e-4)


@pytest.mark.parametrize("slope", [0.0, 30.0])
def test_a_railing_of_posts_is_measured_along_its_rail(slope):
    t = math.tan(math.radians(slope))

    def part(x0, x1, z0, z1):
        m = Mesh()
        p = [(x0, z0 + x0 * t), (x1, z0 + x1 * t), (x1, z1 + x1 * t),
             (x0, z1 + x0 * t)]
        a = [V(x, 0, z) for x, z in p]
        b = [V(x, .05, z) for x, z in p]
        m.add_face(a)
        m.add_face(b[::-1])
        for i in range(4):
            j = (i + 1) % 4
            m.add_face([a[j], a[i], b[i], b[j]])
        return Group(m, name="part")

    scene = Scene()
    g = Group(Mesh(), name="Railing")
    g.children = [part(0, 4, .95, 1.0)] + [
        part(i * .1, i * .1 + .02, 0, .95) for i in range(40)]
    bim.tag_group(g, "IfcRailing", "R")
    scene.groups.append(g)
    got = bim.object_metrado(bim.collect_objects(scene)[0])[0]
    assert got == pytest.approx(4.0 / math.cos(math.radians(slope)), abs=1e-4)


@pytest.mark.parametrize("cls", ["IfcMember", "IfcRailing"])
def test_a_piece_that_bends_has_no_number(cls):
    bent = _prism([(0, 0), (6, 0), (6, 2), (5.9, 2), (5.9, .1), (0, .1)], .1)
    for mesh in (bent, _prism(_arc(), .15)):
        got, q = _measure(cls, mesh)
        assert got is None and "Length" not in q


def test_a_bent_beam_keeps_its_concrete_and_a_bent_bar_its_weight():
    bent = _prism([(0, 0), (6, 0), (6, 2), (5.9, 2), (5.9, .1), (0, .1)], .1)
    got, q = _measure("IfcBeam", bent)
    assert got == pytest.approx(.079, abs=1e-5)
    assert not {"Length", "CrossSectionArea"} & set(q)
    got, q = _measure("IfcReinforcingBar", bent)
    assert got == pytest.approx(.079 * bim.STEEL_DENSITY, rel=1e-4)
    assert not {"Length", "NominalDiameter"} & set(q)


def test_a_haunched_beam_is_straight():
    m = Mesh()
    p = [(0, 0), (.6, .3), (4.4, .3), (5, 0), (5, .6), (0, .6)]
    a, b = [V(x, 0, z) for x, z in p], [V(x, .3, z) for x, z in p]
    m.add_face(a)
    m.add_face(b[::-1])
    for i in range(len(p)):
        j = (i + 1) % len(p)
        m.add_face([a[j], a[i], b[i], b[j]])
    assert _measure("IfcBeam", m)[1]["Length"] == pytest.approx(5.0, abs=1e-5)


# ---- Nothing else moves ------------------------------------------------------
def _as_before(cls, faces):
    """The formulas of 0.6.3 for the quantities this changed."""
    volume = bim.face_set_volume(faces)
    dx, dy, dz = bim._extents(faces)
    big = max(faces, key=lambda f: f.area())
    q = {}
    if cls == "IfcWall":
        q = {"Height": dz, "Length": big.area() / dz,
             "Width": volume / bim.face_net_area(big),
             "GrossSideArea": big.area(), "NetSideArea": bim.face_net_area(big)}
        return q, bim.face_net_area(big)
    if cls == "IfcPile":
        return {"Length": dz}, dz
    length = max(dx, dy) if cls == "IfcRailing" else max(dx, dy, dz)
    q = {"Length": length}
    if cls == "IfcBeam":
        q["CrossSectionArea"] = volume / length
        return q, volume
    return q, length


SIZES = {"IfcWall": ((1, 8), (.1, .4), (2, 4)),
         "IfcBeam": ((2, 8), (.15, .4), (.2, .7)),
         "IfcMember": ((2, 8), (.05, .2), (.05, .2)),
         "IfcRailing": ((1, 8), (.03, .1), (.8, 1.2)),
         "IfcPile": ((.2, .8), (.2, .8), (3, 12))}


@pytest.mark.parametrize("cls", list(SIZES))
def test_a_plain_prism_reads_exactly_what_it_did(cls):
    r = random.Random(7)
    for k in range(40):
        size = [r.uniform(*s) for s in SIZES[cls]]
        xfs = [()]
        place = QMatrix4x4()
        place.translate(r.uniform(-50, 50), r.uniform(-50, 50), r.uniform(0, 9))
        if k % 2:
            place.rotate(90 * r.randrange(4), 0, 0, 1)
        scale = QMatrix4x4()
        scale.scale(r.choice((-1, 1)) * r.uniform(.9, 1.1), r.uniform(.9, 1.1),
                    r.uniform(.9, 1.1))
        xfs += [(place,), (scale,), (scale, place)]
        for xf in xfs:
            mesh = _box(*size)
            got, q = _measure(cls, mesh, *xf)
            scene = Scene()
            g = Group(mesh, name="G")
            if xf:
                m = QMatrix4x4()
                for x in xf:
                    m = x * m
                g.xform = m
            bim.tag_group(g, cls, "G")
            scene.groups.append(g)
            faces = bim.object_faces(bim.collect_objects(scene)[0])
            want, metrado = _as_before(cls, faces)
            # To the digit (a quarter turn leaves the piece 1e-7 off the axis).
            assert got == pytest.approx(metrado, rel=3e-6 if k % 2 else 1e-12)
            for name, value in want.items():
                assert q[name] == pytest.approx(
                    value, rel=3e-6 if k % 2 else 1e-12)


def test_a_pierced_wall_reads_exactly_what_it_did():
    mesh = _pierced([(.4, .9, 1.0, 1.2), (2.0, 1.0, .8, .9), (3.0, 0.0, .8, 2.1)])
    for xf in ((), (_rot(30, 0, 0, 1),)):
        got, q = _measure("IfcWall", mesh, *xf)
        scene = Scene()
        g = Group(mesh, name="G")
        if xf:
            g.xform = xf[0]
        bim.tag_group(g, "IfcWall", "G")
        scene.groups.append(g)
        want, metrado = _as_before(
            "IfcWall", bim.object_faces(bim.collect_objects(scene)[0]))
        assert got == metrado
        assert {k: q[k] for k in want} == want


@pytest.mark.parametrize("cls", ["IfcSlab", "IfcColumn", "IfcFooting"])
def test_slabs_columns_and_footings_are_untouched(cls):
    got, q = _measure(cls, _box(.3, .5, 2.8))
    assert q["GrossVolume"] == pytest.approx(.42, abs=1e-5)
    if cls != "IfcSlab":
        assert got == pytest.approx(.42, abs=1e-5)
    if cls == "IfcColumn":
        assert q["Length"] == pytest.approx(2.8, abs=1e-6)
    slab, q = _measure("IfcSlab", _prism(_RING, .2, _INNER))
    assert slab == pytest.approx(2.01, abs=1e-4)
    assert q["GrossArea"] == pytest.approx(12.0, abs=1e-5)


# ---- Who reads them ----------------------------------------------------------
def test_no_number_reaches_the_csv_the_ifc_or_the_panel(tmp_path):
    from formats.ifc import save_ifc
    from views.tray import _fmt_metrado
    scene = Scene()
    g = Group(_prism([(0, 0), (6, 0), (6, 2), (5.9, 2), (5.9, .1), (0, .1)], .1),
              name="Bent")
    bim.tag_group(g, "IfcMember", "Bent")
    scene.groups.append(g)
    row = bim.quantities_csv(scene).splitlines()[1].split(",")
    assert row[2] == "" and row[3] == "m"
    out = tmp_path / "m.ifc"
    save_ifc(scene, out)
    text = out.read_text()
    assert "Qto_MemberBaseQuantities" in text and "'Length'" not in text
    assert _fmt_metrado(*bim.object_metrado(
        bim.collect_objects(scene)[0])) == "—"


def _mirror():
    m = QMatrix4x4()
    m.scale(-1, 1, 1)
    return m


def _measure_tagged_faces(cls, mesh, xform):
    """Faces tagged inside a placed group: they reach the measure in world
    space as the mesh winds them, a mirror's inside out included (a whole
    tagged group is wound back on the way)."""
    scene = Scene()
    g = Group(mesh, name="G")
    g.xform = xform
    bim.tag_faces(list(mesh.faces), cls, "G", 1)
    scene.groups.append(g)
    obj = bim.collect_objects(scene)[0]
    return bim.object_metrado(obj)[0]


@pytest.mark.parametrize("name", list(TURNING))
def test_a_mirrored_copy_measures_like_the_original(name):
    """A mirror turns the faces inside out: every depth behind a side read
    negative and the mirrored copy of a wall had no metrado (28-11)."""
    mesh, area = TURNING[name]
    assert _measure_tagged_faces("IfcWall", mesh, _mirror()) == \
        pytest.approx(area, rel=1e-3)
    assert _measure_tagged_faces(
        "IfcWall", _prism(_W, 3, cuts=(1.2,)), _mirror()) == \
        pytest.approx(12.0, abs=1e-5)
    assert _measure_tagged_faces(
        "IfcSlab", _box(4, 3, .2), _rot(30, 0, 0, 1) * _mirror()) == \
        pytest.approx(12.0, abs=1e-5)
