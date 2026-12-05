# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 moominot and IngeTrazo contributors.
"""The .skp import keeps SketchUp's Dynamic Components data.

``tests/data/test_export.skp`` nests «geometries» ▸ «closed» ▸ circle and
rectangle. The file has no dynamic attributes of its own, so they are put on
its parsed definitions and instances here, as OpenSKP reads them from a
file that has them (``attribute_dictionaries["dynamic_attributes"]``). The
importer must then keep every part a nested placement and carry its
attributes on ``group.ext["skp_dc_import"]``, where ``core.dynamic`` reads
them — as the *skp_dc_import* extension does."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

openskp = pytest.importorskip("openskp")

from core.scene import Scene  # noqa: E402
from formats import skp, skp_openskp  # noqa: E402

_FILE = Path(__file__).parent / "data" / "test_export.skp"
KEY = "skp_dc_import"


def _model():
    from formats import openskp_compat
    openskp_compat.apply()
    openskp_compat.reset_group_definitions()
    return openskp.SkpFile.open(str(_FILE)).parse()


def _named(model, name):
    return next(d for d in model.definitions.values() if d.name == name
                or any(getattr(i, "name", "") == name
                       for i in d.instances))


def _top(model):
    root = model.root
    return root.instances[0], model.definitions[root.instances[0].ref_idx]


def _walk(groups):
    for g in groups:
        yield g
        yield from _walk(g.children)


def _import(model):
    payload = skp_openskp._adapt(model, "test_export", skp_path=_FILE)
    scene = Scene()
    skp.apply_payload(scene, payload, consume=False)
    return scene


def test_a_file_without_dynamic_components_has_none():
    scene = _import(_model())
    assert not any((g.ext or {}).get(KEY) for g in _walk(scene.groups))


def test_dynamic_parts_stay_nested_and_carry_their_attributes():
    model = _model()
    ins, top = _top(model)
    top.attribute_dictionaries = {"dynamic_attributes": {
        "_name": "Shelf", "lenx": 12.0, "_lenx_formula": "Width*2"}}
    ins.attribute_dictionaries = {"dynamic_attributes": {"lenx": 30.0}}
    scene = _import(model)
    shelf = [g for g in _walk(scene.groups) if (g.ext or {}).get(KEY)]
    assert len(shelf) == 1
    data = shelf[0].ext[KEY]
    assert data["definition_attributes"]["_lenx_formula"] == "Width*2"
    assert data["instance_attributes"] == {"lenx": 30.0}
    assert data["definition"] == top.name
    # everything below the dynamic part stays nested, not flattened into it
    assert {"closed", "circle", "rectangle", "lines"} <= {
        c.name for c in _walk(shelf[0].children)}


def test_a_part_inside_keeps_its_own_values():
    model = _model()
    ins, top = _top(model)
    inner = next(i for i in top.instances)
    inner.attribute_dictionaries = {"dynamic_attributes": {"leny": 7.0}}
    scene = _import(model)
    carrying = [g for g in _walk(scene.groups) if (g.ext or {}).get(KEY)]
    assert [g.ext[KEY]["instance_attributes"] for g in carrying] == [
        {"leny": 7.0}]


def test_a_component_saved_as_a_file_is_one_component():
    model = _model()
    model.attribute_dictionaries = {"dynamic_attributes": {
        "_name": "Door", "lenx": 90.0}}
    scene = _import(model)
    assert len(scene.groups) == 1
    door = scene.groups[0]
    assert door.name == "Door" and door.component
    assert door.ext[KEY]["definition_attributes"]["lenx"] == 90.0
    assert {"circle", "rectangle"} <= {g.name for g in _walk(door.children)}


def test_the_attributes_survive_the_igz(tmp_path):
    model = _model()
    _ins, top = _top(model)
    top.attribute_dictionaries = {"dynamic_attributes": {"_name": "Shelf"}}
    scene = _import(model)
    from formats import igz
    path = tmp_path / "dc.igz"
    igz.save_scene(scene, path)
    back = Scene()
    igz.load_into(back, path)
    saved = [g for g in _walk(back.groups) if (g.ext or {}).get(KEY)]
    assert [g.ext[KEY]["definition_attributes"] for g in saved] == [
        {"_name": "Shelf"}]
