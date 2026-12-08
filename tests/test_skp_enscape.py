# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 moominot and IngeTrazo contributors.
"""The .skp import converts Enscape's lights and library objects.

``tests/data/test_export.skp`` has none, so their attribute dictionaries are
put on its parsed definitions and instances here, as OpenSKP reads them from a
file that has them."""
from __future__ import annotations

import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

openskp = pytest.importorskip("openskp")

from core.mesh import PAINT_KEYS  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import skp, skp_enscape, skp_openskp  # noqa: E402

_FILE = Path(__file__).parent / "data" / "test_export.skp"


def _xml(kind, **values):
    body = "".join(f"<{k}>{v}</{k}>" for k, v in values.items())
    return (f'<SketchupLight xsi:type="Sketchup{kind}Light">{body}'
            "</SketchupLight>")


def _light(kind, **values):
    return {"Enscape.Light": {"LightData": _xml(kind, **values)}}


def _model():
    from formats import openskp_compat
    openskp_compat.apply()
    openskp_compat.reset_group_definitions()
    return openskp.SkpFile.open(str(_FILE)).parse()


def _import(model):
    payload = skp_openskp._adapt(model, "test_export", skp_path=_FILE)
    scene = Scene()
    skp.apply_payload(scene, payload, consume=False)
    return scene


def _walk(groups):
    for g in groups:
        yield g
        yield from _walk(g.children)


def _marked(scene):
    return [g for g in _walk(scene.groups) if (g.ext or {}).get("render_studio")]


def _circle(model):
    """The definition placed under the name «circle»."""
    owners = [model.root, *model.definitions.values()]
    ref = next(i.ref_idx for o in owners for i in o.instances
               if getattr(i, "name", "") == "circle"
               or model.definitions[i.ref_idx].name == "circle")
    return model.definitions[ref]


def test_spot_light_numbers():
    light = skp_enscape.parse_light(
        _xml("Spot", Luminosity=800, BeamAngle=math.pi / 3))
    assert light["type"] == "spot" and light["power"] == 800
    assert light["spot_angle"] == pytest.approx(60)


def test_lengths_are_inches_except_a_point_radius():
    point = skp_enscape.parse_light(_xml("Point", LightSourceRadius=0.2))
    assert point["radius"] == 0.2
    rect = skp_enscape.parse_light(_xml("Rectangular", Width=10, Length=20))
    assert (rect["size"], rect["size_y"]) == pytest.approx((0.254, 0.508))
    disk = skp_enscape.parse_light(_xml("Disk", LightSourceRadius=10))
    assert disk["size"] == pytest.approx(0.508)


def test_a_linear_light_is_four_lights_round_the_tube():
    light = skp_enscape.parse_light(_xml("Linear", Luminosity=400, Length=40))
    parts = skp_enscape.render_lights(light, "Area")
    assert [p["power"] for p in parts] == [100] * 4
    assert len({tuple(p["dir"]) for p in parts}) == 4
    assert len({p["id"] for p in parts}) == 4


@pytest.mark.parametrize("data", [None, 7, "", "<SketchupLight/>",
                                  _xml("Neon", Luminosity=1)])
def test_what_is_not_a_known_light_is_none(data):
    assert skp_enscape.parse_light(data) is None


def test_a_file_without_them_is_untouched():
    assert not _marked(_import(_model()))


def test_a_light_stays_a_placement_and_carries_its_light():
    model = _model()
    _circle(model).attribute_dictionaries = _light("Point", Luminosity=500)
    marked = _marked(_import(model))
    assert marked
    block = marked[0].ext["render_studio"]
    assert block["hide_in_render"] is True
    assert [(lt["type"], lt["power"]) for lt in block["lights"]] == [("point", 500)]


def test_a_library_object_is_a_translucent_stand_in():
    model = _model()
    _circle(model).attribute_dictionaries = {
        "Enscape.Asset": {"Id": "abc", "Source": "REMOTE"}}
    g = _marked(_import(model))[0]
    assert g.ext["enscape_asset"] == {"id": "abc", "source": "REMOTE"}
    assert g.ext["render_studio"]["hide_in_render"] is True
    assert g.material["opacity"] == 0.3
    assert not any(k in f.attrs for f in g.mesh.faces for k in PAINT_KEYS)


def test_the_marks_survive_the_igz(tmp_path):
    model = _model()
    _circle(model).attribute_dictionaries = _light("Spot", Luminosity=300)
    from formats import igz
    path = tmp_path / "lights.igz"
    igz.save_scene(_import(model), path)
    back = Scene()
    igz.load_into(back, path)
    assert _marked(back)[0].ext["render_studio"]["lights"][0]["power"] == 300


def _written_file(tmp_path):
    """A classic file written with the marks in it: a spot placed twice and
    a library object, both as the render plug-in leaves them."""
    b = openskp.create()
    green = b.add_material("Leaf", (40, 160, 40))
    with b.add_component_definition("Spot", attribute_dicts=[
            ("Enscape.Light", {"LightData": _xml(
                "Spot", Luminosity=900, BeamAngle=math.pi / 2)})]) as d:
        d.add_face([(0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0)])
    with b.add_component_definition("Tree", attribute_dicts=[
            ("Enscape.Asset", {"Id": "tree-7", "Source": "REMOTE"})]) as t:
        t.add_face([(0, 0, 0), (40, 0, 0), (40, 40, 0), (0, 40, 0)],
                   material=green)
    b.add_instance(d, translation=(0, 0, 100))
    b.add_instance(d, translation=(50, 0, 100))
    b.add_instance(t, translation=(200, 0, 0))
    path = tmp_path / "enscape.skp"
    b.save(str(path))
    return path


@pytest.mark.parametrize("reader", ["python", "rust"])
def test_a_written_file_imports_the_same_with_either_reader(tmp_path, reader):
    """The marks come from the attribute dictionaries both .skp readers
    give: the Rust one (on by default) must read them as the Python one."""
    from formats import openskp_compat, skp_rust
    path = _written_file(tmp_path)
    openskp_compat.apply()
    openskp_compat.reset_group_definitions()
    if reader == "rust":
        if skp_rust.reader() is None:
            pytest.skip("this build has no Rust .skp reader")
        model = skp_rust.parse_model(openskp_compat, path)
        assert model is not None and model._ingetrazo_reader == "rust"
    else:
        model = openskp.SkpFile.open(str(path)).parse()
    payload = skp_openskp._adapt(model, "enscape", skp_path=path)
    scene = Scene()
    skp.apply_payload(scene, payload, consume=False)
    marked = _marked(scene)
    spots = [g for g in marked if "enscape_asset" not in g.ext]
    trees = [g for g in marked if "enscape_asset" in g.ext]
    assert len(spots) == 2 and len(trees) == 1
    light = spots[0].ext["render_studio"]["lights"][0]
    assert (light["type"], light["power"]) == ("spot", 900)
    assert light["spot_angle"] == pytest.approx(90)
    assert trees[0].ext["enscape_asset"] == {"id": "tree-7",
                                             "source": "REMOTE"}
    assert trees[0].material["opacity"] == 0.3
