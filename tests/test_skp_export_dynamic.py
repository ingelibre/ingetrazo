# SPDX-License-Identifier: GPL-3.0-or-later
"""SKP export keeps Dynamic Components data: attributes and formulas on the
definitions and the placements, hidden parts written hidden, copies named as
.skp files tell them apart."""
from __future__ import annotations

from PySide6.QtGui import QMatrix4x4, QVector3D

from core.group import Group
from core.mesh import Mesh
from core.scene import Scene
from formats import skp_out as skp_out_format

_DA = "dynamic_attributes"


def _part(name, x, attrs, definition_attrs=None):
    mesh = Mesh()
    mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                   QVector3D(1, 1, 0), QVector3D(0, 1, 0)])
    g = Group(mesh, name)
    g.xform = QMatrix4x4()
    g.xform.translate(x, 0, 0)
    g.ext = {"skp_dc_import": {
        "definition": name, "definition_attributes": dict(definition_attrs or {}),
        "instance_attributes": {"_name": name, **attrs}}}
    return g


def _cabinet():
    root = Group(Mesh(), "cabinet")
    root.xform = QMatrix4x4()
    root.ext = {"skp_dc_import": {
        "definition": "cabinet", "definition_attributes": {},
        "instance_attributes": {
            "_name": "cabinet", "width": "31.5", "_width_units": "CENTIMETERS",
            "title": "oak", "_lenx_nominal": 39.0}}}
    shelf = _part("shelf", 0, {"_x_formula": "cabinet!width"})
    post = _part("post", 2, {"copies": 1.0})
    copy = _part("post", 4, {"copies": 1.0, "copy": 1.0})
    back = _part("back", 6, {"_hidden_formula": "1"})
    back.hidden = True
    root.children = [shelf, post, copy, back]
    return root


def _read(path):
    from openskp import SkpFile
    return SkpFile.open(str(path)).parse()


def _export(tmp_path, group):
    scene = Scene()
    scene.groups.append(group)
    path = tmp_path / "dc.skp"
    skp_out_format.save_skp(scene, path)
    model = _read(path)
    definitions = list(getattr(model.definitions, "values", lambda: model.definitions)())
    placements = [i for d in definitions for i in d.instances]
    placements += list(getattr(model.root, "instances", None) or ())
    return {d.name: d for d in definitions}, {i.name: i for i in placements}


def _da(entity):
    return (entity.attribute_dictionaries or {}).get(_DA) or {}


def test_attributes_and_formulas_leave_with_the_component(tmp_path):
    definitions, placed = _export(tmp_path, _cabinet())

    assert _da(placed["shelf"])["_x_formula"] == "cabinet!width"
    assert _da(placed["cabinet"])["title"] == "oak"
    # The nominal size is read off the definition.
    assert _da(definitions["cabinet"])["_lenx_nominal"] == 39.0
    assert "_lenx_nominal" not in _da(placed["cabinet"])


def test_a_length_attribute_says_its_formula_units(tmp_path):
    _definitions, placed = _export(tmp_path, _cabinet())

    assert _da(placed["cabinet"])["_width_formulaunits"] == "CENTIMETERS"


def test_hidden_parts_and_copies(tmp_path):
    _definitions, placed = _export(tmp_path, _cabinet())

    assert placed["back"].hidden
    assert not placed["shelf"].hidden
    assert "post copy 001" in placed
