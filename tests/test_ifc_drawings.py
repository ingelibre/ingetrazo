# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""IFC export of section planes and saved scenes as drawing cameras.

They are written the way Bonsai stores its drawings: an IfcAnnotation with
ObjectType DRAWING, placed as the camera (+Z toward the viewer), a box body
going away from the viewer and EPset_Drawing.TargetView.
"""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D

from core.saved_views import SavedView
from core.section import SectionPlane
from formats.ifc import save_ifc
from formats.ifc_drawings import camera_axes
from tests.test_ifc_export import _tagged_wall_scene


def _scene():
    scene = _tagged_wall_scene()                    # wall 4 x 0.25 x 2.6 m
    scene.section_planes.append(SectionPlane(
        QVector3D(2, 0.125, 1.2), QVector3D(0, 0, 1), name="Plan 1.20", uid=7))
    scene.section_planes.append(SectionPlane(
        QVector3D(1.5, 0, 0), QVector3D(1, 0, 0), name="Section A", symbol="A", uid=8))
    scene.saved_views.append(SavedView("Iso", yaw=-math.pi / 4, pitch=math.pi / 6,
                                       perspective=False))
    scene.saved_views.append(SavedView("South", yaw=-math.pi / 2, pitch=0.0))
    return scene


def test_camera_axes_are_right_handed_with_up_kept():
    x, y, z = camera_axes((0, 1, 0))                # looking south
    assert x == pytest.approx((-1, 0, 0))
    assert y == pytest.approx((0, 0, 1))
    x, y, z = camera_axes((0, 0, 1))                # plan: north up
    assert x == pytest.approx((1, 0, 0))
    assert y == pytest.approx((0, 1, 0))


def test_drawings_are_written_and_can_be_left_out(tmp_path):
    scene = _scene()
    p = tmp_path / "with.ifc"
    assert save_ifc(scene, p) == 1                  # the count is still elements
    text = p.read_text()
    assert text.count("'DRAWING'") == 4
    assert "'EPset_Drawing'" in text
    q = tmp_path / "without.ifc"
    save_ifc(scene, q, drawings=False)
    assert "'DRAWING'" not in q.read_text()


def test_drawing_ids_are_stable(tmp_path):
    scene = _scene()
    a, b = tmp_path / "a.ifc", tmp_path / "b.ifc"
    save_ifc(scene, a)
    save_ifc(scene, b)
    ids = lambda p: sorted(l.split("'")[1] for l in p.read_text().splitlines()
                           if "IFCANNOTATION(" in l)
    assert ids(a) == ids(b) and len(set(ids(a))) == 4


ifcopenshell = pytest.importorskip("ifcopenshell")
import ifcopenshell.geom  # noqa: E402
import ifcopenshell.util.element  # noqa: E402
import ifcopenshell.util.placement  # noqa: E402
import ifcopenshell.validate  # noqa: E402
import numpy as np  # noqa: E402


@pytest.fixture(params=["IFC4", "IFC4X3_ADD2"])
def exported(tmp_path, request):
    path = tmp_path / "drawings.ifc"
    save_ifc(_scene(), path, schema=request.param)
    return ifcopenshell.open(str(path)), path


def _drawings(f):
    return {a.Name: a for a in f.by_type("IfcAnnotation") if a.ObjectType == "DRAWING"}


def test_schema_validates_clean(exported):
    _f, path = exported
    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(str(path), logger)
    assert logger.statements == []


def test_target_views(exported):
    f, _ = exported
    target = {name: ifcopenshell.util.element.get_pset(a, "EPset_Drawing", "TargetView")
              for name, a in _drawings(f).items()}
    assert target == {"Plan 1.20": "PLAN_VIEW", "Section A": "SECTION_VIEW",
                      "Iso": "MODEL_VIEW", "South": "ELEVATION_VIEW"}


def _camera(ann):
    m = np.array(ifcopenshell.util.placement.get_local_placement(ann.ObjectPlacement))
    shape = ifcopenshell.geom.create_shape(ifcopenshell.geom.settings(), ann)
    v = np.array(shape.geometry.verts).reshape(-1, 3)     # local coordinates
    return m, v


def test_section_camera_looks_at_the_kept_side(exported):
    f, _ = exported
    m, v = _camera(_drawings(f)["Section A"])
    assert m[:3, 3] == pytest.approx((1.5, 0, 0))
    assert m[:3, 2] == pytest.approx((1, 0, 0))       # viewer on the hidden side
    assert v[:, 2].max() == pytest.approx(0, abs=1e-9)
    # the box reaches the far end of the wall (x = 0), seen from x = 1.5
    assert -v[:, 2].min() >= 1.5
    # and covers the wall's width and height on the sheet
    assert v[:, 0].min() <= -0.125 and v[:, 0].max() >= 0.125
    assert v[:, 1].min() <= 0 and v[:, 1].max() >= 2.6


def test_plan_camera_cuts_at_its_height(exported):
    f, _ = exported
    m, v = _camera(_drawings(f)["Plan 1.20"])
    assert m[2, 3] == pytest.approx(1.2)
    assert m[:3, 2] == pytest.approx((0, 0, 1))
    assert m[:3, 0] == pytest.approx((1, 0, 0))
    assert -v[:, 2].min() >= 1.2                      # down to the floor


def test_scene_camera_stands_outside_the_model(exported):
    f, _ = exported
    m, v = _camera(_drawings(f)["South"])
    assert m[:3, 2] == pytest.approx((0, -1, 0))      # eye to the south
    assert m[1, 3] < 0                                # outside the wall
    m, _v = _camera(_drawings(f)["Iso"])
    z = m[:3, 2]
    assert z[2] == pytest.approx(0.5)                 # 30 degrees up
    assert z[0] > 0 and z[1] < 0
