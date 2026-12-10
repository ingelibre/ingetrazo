# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The maps of a material (core.material_maps): told apart by their
file names, saved inside the documents, sent in the GLB and the USD, kept by
the Render with Blender script; and the opacity map, which cuts the colour
picture out everywhere the material is worn."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import finish as fin  # noqa: E402
from core import material_maps as mm  # noqa: E402
from core.history import (EditTexturedMaterialCommand, History,  # noqa: E402
                          SetMaterialMapsCommand, SetMaterialRenderCommand)
from core.materials import Material, register  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igmat, igz, usd  # noqa: E402
from formats.gltf import save_glb  # noqa: E402
from tests.test_material_render import _Mat, script  # noqa: E402,F401


def _picture(path, left, right, size=16):
    """A picture with one colour on each half."""
    img = QImage(size, size, QImage.Format_RGB32)
    for y in range(size):
        for x in range(size):
            img.setPixelColor(x, y, QColor(*(left if x < size // 2
                                             else right)))
    assert img.save(str(path))
    return str(path)


@pytest.fixture
def leaf(tmp_path):
    """A leaf's set: a colour picture with no transparency, its opacity
    (the left half stays), a DirectX normal map and a packed one."""
    return {
        "color": _picture(tmp_path / "leaf_color_1k.png",
                          (30, 140, 40), (30, 140, 40)),
        "opacity": _picture(tmp_path / "leaf_opacity_1k.png",
                            (255, 255, 255), (0, 0, 0), size=32),
        "normal": _picture(tmp_path / "leaf_nor_dx_1k.png",
                           (128, 200, 220), (128, 60, 220)),
        "arm": _picture(tmp_path / "leaf_arm_1k.png",
                        (255, 40, 0), (255, 200, 255)),
    }


def _alphas(path):
    img = QImage(path)
    return [img.pixelColor(x, img.height() // 2).alpha()
            for x in (1, img.width() - 2)]


# ---- the names ---------------------------------------------------------------------
@pytest.mark.parametrize("name,kind,flip", [
    ("Wood066_1K-PNG_NormalGL.png", "normal", False),
    ("Wood066_1K-PNG_NormalDX.png", "normal", True),
    ("Wood066_1K-PNG_Roughness.png", "roughness", False),
    ("Metal032_2K-JPG_Metalness.jpg", "metallic", False),
    ("Metal032_2K-JPG_Color.jpg", "color", False),
    ("Wood066_1K-PNG_AmbientOcclusion.png", "ao", False),
    ("wood_planks_nor_gl_2k.jpg", "normal", False),
    ("wood_planks_rough_2k.jpg", "roughness", False),
    ("wood_planks_arm_2k.jpg", "orm", False),
    ("wood_planks_diff_4k.jpg", "color", False),
    ("Oak-BaseColor.png", "color", False),
    ("oak_OcclusionRoughnessMetallic.png", "orm", False),
    ("hoja opacity.jpg", "opacity", False),
    ("Leaf_Alpha_2048x2048.png", "opacity", False),
    ("fern-mask.png", "opacity", False),
    ("rock_height.png", "height", False),
    ("rough_wood.jpg", None, False),
    ("metal plate.jpg", None, False),
    ("animal.png", None, False),
])
def test_the_name_says_which_map_it_is(name, kind, flip):
    assert mm.recognise(name)[:2] == (kind, flip)


def test_one_picture_brings_its_set(leaf, tmp_path):
    _picture(tmp_path / "fern_opacity_1k.png", (9, 9, 9), (9, 9, 9))
    (tmp_path / "leaf_normal_notes.txt").write_text("x", encoding="utf-8")
    found = {Path(p).name for p in mm.siblings(leaf["opacity"])}
    assert found == {Path(p).name for p in leaf.values()}
    maps = mm.from_files(mm.siblings(leaf["opacity"]))
    assert list(maps) == ["normal", "roughness", "metallic", "opacity"]
    assert maps["normal"]["flip"] is True
    # The packed picture gives its green and its blue.
    assert (maps["roughness"]["channel"], maps["metallic"]["channel"]) \
        == ("g", "b")
    # A name that says nothing brings only itself.
    odd = _picture(tmp_path / "foto.png", (1, 1, 1), (1, 1, 1))
    assert mm.siblings(odd) == [Path(odd)]
    assert mm.from_files([odd]) == {}


def test_a_picture_of_its_own_wins_over_the_packed_one(leaf, tmp_path):
    rough = _picture(tmp_path / "leaf_rough_1k.png", (9, 9, 9), (9, 9, 9))
    gl = _picture(tmp_path / "leaf_nor_gl_1k.png", (9, 9, 9), (9, 9, 9))
    maps = mm.from_files([leaf["arm"], leaf["normal"], rough, gl])
    assert mm.path_of(maps, "roughness") == rough
    assert "channel" not in maps["roughness"]
    assert mm.path_of(maps, "metallic") == leaf["arm"]
    assert mm.path_of(maps, "normal") == gl and "flip" not in maps["normal"]


def test_only_known_maps_with_a_picture_are_kept():
    assert mm.clean(None) is None and mm.clean({"normal": 3}) is None
    assert mm.clean({"normal": {"texture": {}}, "glow": {
        "texture": {"path": "x.png"}}}) is None
    assert mm.clean({"roughness": {"texture": {"path": "x.png", "n": 1},
                                   "channel": "z", "flip": True}}) == {
        "roughness": {"texture": {"path": "x.png"}}}


# ---- the document ------------------------------------------------------------------
def _leafy(leaf, **extra):
    """A face, a group painted whole and a face with its own place, all
    wearing «Hoja»."""
    from core.group import Group
    from core.mesh import Mesh
    scene = Scene()
    tex = {"path": leaf["color"], "sw": 1.0, "sh": 1.0}
    scene.materials["Hoja"] = Material("Hoja", texture=dict(tex), **extra)
    faces = []
    for x, own in ((0, {}), (2, {"sw": 3.0, "rot": 30.0})):
        f = scene.mesh.add_face([V(x, 0, 0), V(x + 1, 0, 0), V(x + 1, 1, 0),
                                 V(x, 1, 0)])
        f.attrs.update({"texture": {**tex, **own}, "mat": "Hoja"})
        faces.append(f)
    mesh = Mesh()
    mesh.add_face([V(5, 0, 0), V(6, 0, 0), V(6, 1, 0), V(5, 1, 0)])
    group = Group(mesh, name="Rama")
    group.material = {"texture": dict(tex), "mat": "Hoja"}
    scene.groups.append(group)
    return scene, faces, group


def test_the_opacity_map_cuts_the_picture_out_everywhere(leaf):
    from core.materials import is_translucent
    scene, faces, group = _leafy(leaf)
    cut = mm.cut_out(leaf["color"], leaf["opacity"])
    assert QImage(cut).size() == QImage(leaf["color"]).size()
    assert _alphas(cut) == [255, 0]
    assert QImage(cut).pixelColor(1, 1).green() == 140
    maps = {"opacity": {"texture": {"path": leaf["opacity"],
                                    "base": leaf["color"]}}}
    hist = History(scene)
    assert not is_translucent(faces[0].attrs)
    hist.execute(SetMaterialMapsCommand("Hoja", cut, "satin", None, maps))
    mat = scene.materials["Hoja"]
    assert mat.texture["path"] == cut and mat.maps == maps
    assert mat.finish == "satin"
    assert is_translucent(faces[0].attrs)
    assert group.material["texture"]["path"] == cut
    # Each face keeps its own size and turn.
    assert faces[1].attrs["texture"] == {"path": cut, "sw": 3.0, "sh": 1.0,
                                         "rot": 30.0}
    hist.undo()
    mat = scene.materials["Hoja"]
    assert mat.texture["path"] == leaf["color"] and mat.maps is None
    assert mat.finish is None
    assert faces[1].attrs["texture"]["path"] == leaf["color"]
    assert group.material["texture"]["path"] == leaf["color"]
    hist.redo()
    assert faces[0].attrs["texture"]["path"] == cut


def test_a_coloured_picture_keeps_its_colour_when_it_is_cut_out(leaf):
    scene, faces, _group = _leafy(leaf)
    hist = History(scene)
    hist.execute(EditTexturedMaterialCommand("Hoja", (0.8, 0.2, 0.1)))
    cut = mm.cut_out(leaf["color"], leaf["opacity"])
    hist.execute(SetMaterialMapsCommand("Hoja", cut, None, None, None))
    tex = faces[0].attrs["texture"]
    assert tex["base"] == cut and tex["tint"] == [0.8, 0.2, 0.1]
    shown = QImage(tex["path"])
    assert shown.pixelColor(1, 1).red() > shown.pixelColor(1, 1).green()
    assert _alphas(tex["path"]) == [255, 0]


def test_a_mask_in_its_own_transparency_works_too(leaf, tmp_path):
    img = QImage(8, 8, QImage.Format_RGBA8888)
    img.fill(QColor(255, 255, 255, 255))
    for y in range(8):
        for x in range(4, 8):
            img.setPixelColor(x, y, QColor(255, 255, 255, 0))
    assert img.save(str(tmp_path / "m.png"))
    assert _alphas(mm.cut_out(leaf["color"], tmp_path / "m.png")) == [255, 0]
    assert mm.cut_out(leaf["color"], tmp_path / "no.png") is None
    assert mm.cut_out(tmp_path / "no.png", leaf["opacity"]) is None


def test_an_inverted_opacity_map_keeps_the_black(leaf, monkeypatch,
                                                 tmp_path):
    assert _alphas(mm.cut_out(leaf["color"], leaf["opacity"],
                              flip=True)) == [0, 255]
    dlg = _dialog(leaf)
    assert dlg.invert_box.isHidden()
    dlg.set_maps({"opacity": mm.entry("opacity", leaf["opacity"])})
    assert not dlg.invert_box.isHidden() and dlg.flip_box.isHidden()
    plain, ball = dlg.picture(), dlg.preview.image().copy()

    def shown():
        img = dlg._cards["opacity"].image()
        return [img.pixelColor(x, 5).red() for x in (2, img.width() - 3)]
    assert _alphas(plain) == [255, 0] and shown() == [255, 0]
    dlg.invert_box.click()
    assert _alphas(dlg.picture()) == [0, 255] and shown() == [0, 255]
    assert dlg.preview.image() != ball
    maps = dlg.maps()
    assert maps["opacity"]["flip"] is True
    assert maps["opacity"]["texture"]["base"] == leaf["color"]
    # Saved and opened again it is still ticked, and can be put back.
    scene, _faces, _group = _leafy(leaf)
    scene.materials["Hoja"].texture["path"] = dlg.picture()
    scene.materials["Hoja"].maps = maps
    igz.save_scene(scene, tmp_path / "hoja.igz")
    back = Scene()
    igz.load_into(back, tmp_path / "hoja.igz")
    mat = back.materials["Hoja"]
    dlg = _dialog(leaf, texture=mat.texture, maps=mat.maps)
    assert dlg.invert_box.isChecked()
    dlg.invert_box.click()
    assert _alphas(dlg.picture()) == [255, 0]
    assert "flip" not in dlg.maps()["opacity"]


def test_the_maps_travel_inside_the_files(leaf, tmp_path):
    maps = mm.from_files(leaf.values())
    maps["opacity"]["texture"]["base"] = leaf["color"]
    scene, _faces, _group = _leafy(leaf)
    History(scene).execute(SetMaterialRenderCommand("Hoja", None, None, maps))
    doc = tmp_path / "doc.igz"
    igz.save_scene(scene, doc)
    live = scene.materials["Hoja"].maps
    assert mm.path_of(live, "normal") == leaf["normal"]    # not rewritten
    one = tmp_path / "hoja.igmat"
    igmat.save_materials(one, [scene.materials["Hoja"]])
    for path in leaf.values():
        Path(path).unlink()                     # another computer
    again = Scene()
    igz.load_into(again, doc)
    for mat in (again.materials["Hoja"], igmat.load_materials(one)[0]):
        assert list(mat.maps) == list(mm.KINDS)
        assert mat.maps["normal"]["flip"] is True
        assert mat.maps["metallic"]["channel"] == "b"
        for kind in mm.KINDS:
            assert not QImage(mm.path_of(mat.maps, kind)).isNull(), kind
        whole = mat.maps["opacity"]["texture"]["base"]
        assert not QImage(whole).isNull() and whole != leaf["color"]


def test_other_edits_keep_the_maps(leaf):
    maps = mm.from_files([leaf["normal"]])
    scene, _faces, _group = _leafy(leaf, maps=maps)
    hist = History(scene)
    hist.execute(EditTexturedMaterialCommand("Hoja", None,
                                             size=(2.0, 2.0, 0.0)))
    assert scene.materials["Hoja"].maps == maps
    hist.execute(SetMaterialRenderCommand("Hoja", "gloss", None))
    assert scene.materials["Hoja"].maps == maps          # not given: kept
    hist.execute(SetMaterialRenderCommand("Hoja", "gloss", None, None))
    assert scene.materials["Hoja"].maps is None
    hist.undo()
    assert scene.materials["Hoja"].maps == maps
    reg = {"Hoja": Material("Hoja", texture={"path": "a.png"})}
    assert register(reg, Material("Hoja", texture={"path": "a.png"},
                                  maps=maps)) == "Hoja (2)"


# ---- the files ---------------------------------------------------------------------
def _glb(path):
    data = path.read_bytes()
    n = struct.unpack_from("<I", data, 12)[0]
    js = json.loads(data[20:20 + n])
    return js, data[20 + n + 8:]


def _glb_image(js, blob, info):
    view = js["bufferViews"][js["images"][js["textures"][info["index"]][
        "source"]]["bufferView"]]
    return QImage.fromData(blob[view["byteOffset"]:
                                view["byteOffset"] + view["byteLength"]])


def test_the_glb_brings_the_maps(leaf, tmp_path):
    maps = mm.from_files([leaf["normal"], leaf["arm"]])
    scene, _faces, _group = _leafy(leaf, finish="satin", maps=maps,
                                   render={"bump": 0.5, "roughness": 0.2,
                                           "coat": 0.4})
    scene.materials["Lisa"] = Material("Lisa", color=(1, 0, 0), maps=maps)
    f = scene.mesh.add_face([V(9, 0, 0), V(10, 0, 0), V(10, 1, 0),
                             V(9, 1, 0)])
    f.attrs.update({"color": (1, 0, 0), "mat": "Lisa"})
    save_glb(scene, tmp_path / "m.glb")
    js, blob = _glb(tmp_path / "m.glb")
    mats = {m["name"]: m for m in js["materials"]}
    mat = mats["Hoja"]
    pbr = mat["pbrMetallicRoughness"]
    # The map decides: the factors leave it as it is.
    assert (pbr["roughnessFactor"], pbr["metallicFactor"]) == (1.0, 1.0)
    packed = _glb_image(js, blob, pbr["metallicRoughnessTexture"])
    left, right = packed.pixelColor(1, 1), packed.pixelColor(14, 1)
    assert (left.green(), left.blue()) == (40, 0)
    assert (right.green(), right.blue()) == (200, 255)
    # A DirectX relief is turned the way glTF wants it.
    relief = _glb_image(js, blob, mat["normalTexture"])
    assert relief.pixelColor(1, 1).green() == 55
    assert mat["normalTexture"]["scale"] == 0.5
    assert sorted(mat["extras"]["ingetrazo_maps"]) == [
        "metallic", "normal", "roughness"]
    assert mat["extras"]["ingetrazo_render"] == {"coat": 0.4}
    # With no picture there is no place to lay them.
    assert "normalTexture" not in mats["Lisa"]
    assert "ingetrazo_maps" not in mats["Lisa"]["extras"]


def test_one_map_leaves_the_other_channel_to_its_slider(leaf, tmp_path):
    maps = {"roughness": mm.entry("roughness", leaf["arm"], channel="g"),
            "normal": mm.entry("normal", tmp_path / "perdido.png")}
    scene, _faces, _group = _leafy(leaf, finish="metal", maps=maps)
    save_glb(scene, tmp_path / "m.glb")
    js, blob = _glb(tmp_path / "m.glb")
    mat = js["materials"][0]
    pbr = mat["pbrMetallicRoughness"]
    assert (pbr["roughnessFactor"], pbr["metallicFactor"]) == (1.0, 1.0)
    packed = _glb_image(js, blob, pbr["metallicRoughnessTexture"])
    assert packed.pixelColor(1, 1).blue() == 255       # white: the factor
    # A map whose picture is gone does not count.
    assert mat["extras"]["ingetrazo_maps"] == ["roughness"]
    assert "normalTexture" not in mat


def test_the_usd_brings_the_maps(leaf):
    maps = mm.from_files([leaf["normal"], leaf["arm"]])
    scene, _faces, _group = _leafy(leaf, finish="satin", maps=maps,
                                   render={"bump": 0.5})
    text, images = usd.build_layer(scene, "textures")
    assert "inputs:roughness.connect = " in text
    assert "RoughMetal.outputs:g>" in text and "RoughMetal.outputs:b>" in text
    assert "normal3f inputs:normal.connect = " in text
    assert "inputs:scale = (1, 1, 2, 1)" in text
    assert "inputs:bias = (-0.5, -0.5, -1, 0)" in text
    assert text.count('sourceColorSpace = "raw"') == 2
    assert len(images) == 3
    for name in images:
        assert f"@textures/{name}@" in text


def test_blender_keeps_what_the_maps_say(script):         # noqa: F811
    mod, bpy = script
    worn = _Mat({"ingetrazo_finish": "metal",
                 "ingetrazo_maps": ["roughness", "metallic"],
                 "ingetrazo_render": {"coat": 0.5}})
    pond = _Mat({"ingetrazo_finish": "water", "ingetrazo_maps": ["normal"]})
    for mat, name in ((worn, "Roughness"), (worn, "Metallic"),
                      (pond, "Normal")):
        mat.bsdf.inputs[name].links.append("the map")
        mat.bsdf.inputs[name].default_value = 0.777
    bpy.data.materials = [worn, pond]
    mod.apply_finishes()
    inp = worn.bsdf.inputs
    assert inp["Roughness"].default_value == 0.777
    assert inp["Metallic"].default_value == 0.777
    assert inp["Coat Weight"].default_value == 0.5
    assert pond.bsdf.inputs["Normal"].links == ["the map"]     # no ripples
    assert pond.bsdf.inputs["Roughness"].default_value == 0.02


# ---- the dialog --------------------------------------------------------------------
def _dialog(leaf, **extra):
    from views.material_render_dialog import MaterialRenderDialog
    extra.setdefault("texture", {"path": leaf["color"], "sw": 1.0, "sh": 1.0})
    return MaterialRenderDialog("Hoja", "satin", extra.pop("render", None),
                                "matte", **extra)


def test_load_maps_takes_the_whole_set_from_one_picture(leaf, monkeypatch):
    from views import material_render_dialog as mod
    dlg = _dialog(leaf)
    assert dlg.maps() is None and dlg.picture() is None
    ball = dlg.preview.image().copy()
    monkeypatch.setattr(mod.file_dialogs, "getOpenFileNames",
                        lambda *a, **k: ([leaf["normal"]], ""))
    dlg._load_maps()
    assert list(dlg.maps()) == list(mm.KINDS)
    assert dlg.advanced.header.isChecked()          # to see what was loaded
    assert dlg.flip_box.isChecked()
    assert _alphas(dlg.picture()) == [255, 0]
    assert dlg.maps()["opacity"]["texture"]["base"] == leaf["color"]
    assert dlg.preview.image() != ball
    # The mapped sliders rest; the relief is the normal map's strength.
    assert not dlg._rows["roughness"][1].isEnabled()
    assert not dlg._rows["metallic"][1].isEnabled()
    assert dlg._values["bump"] == 1.0 and dlg.render() is None
    dlg.set_value("bump", 0.4)
    assert dlg.render() == {"bump": 0.4}
    # One by one they go, and everything is as it was.
    dlg.reset()
    for kind in mm.KINDS:
        dlg._cards[kind].remove.click()
    assert dlg.maps() is None and dlg.picture() is None
    assert dlg.render() is None
    assert dlg._rows["roughness"][1].isEnabled()
    assert dlg.preview.image() == ball


def test_each_map_shows_its_small_picture(leaf):
    dlg = _dialog(leaf)
    assert all(t.image() is None for t in dlg._cards.values())
    dlg.set_maps(mm.from_files(leaf.values()))

    def halves(kind):
        img = dlg._cards[kind].image()
        return [img.pixelColor(x, img.height() // 2).getRgb()[:3]
                for x in (2, img.width() - 3)]
    # Its own picture, and of a packed one only the channel it uses.
    assert halves("opacity") == [(255, 255, 255), (0, 0, 0)]
    assert halves("normal") == [(128, 200, 220), (128, 60, 220)]
    assert halves("roughness") == [(40, 40, 40), (200, 200, 200)]
    assert halves("metallic") == [(0, 0, 0), (255, 255, 255)]
    dlg.set_maps({"normal": None})
    assert dlg._cards["normal"].image() is None
    assert mm.thumbnail(mm.entry("normal", "no-esta.png"), 30) is None


def test_a_card_chooses_and_replaces_its_map(leaf, monkeypatch):
    from views import material_render_dialog as mod
    dlg = _dialog(leaf)
    card = dlg._cards["roughness"]
    assert card.remove.isHidden() and dlg.flip_box.isHidden()
    for path in (leaf["normal"], leaf["opacity"]):
        monkeypatch.setattr(mod.file_dialogs, "getOpenFileName",
                            lambda *a, _p=path, **k: (str(_p), ""))
        card.click()                   # with one already there, it replaces it
        assert mm.path_of(dlg.maps(), "roughness") == str(path)
        assert card.file() == Path(path).name
    assert not card.remove.isHidden() and list(dlg.maps()) == ["roughness"]


def test_removing_a_saved_opacity_map_brings_the_picture_back(leaf):
    cut = mm.cut_out(leaf["color"], leaf["opacity"])
    dlg = _dialog(leaf, texture={"path": cut, "sw": 1.0, "sh": 1.0},
                  maps={"opacity": {"texture": {"path": leaf["opacity"],
                                                "base": leaf["color"]}}})
    assert dlg.picture() is None
    dlg.set_maps({"opacity": None})
    assert dlg.picture() == leaf["color"] and dlg.maps() is None


def test_pictures_it_cannot_tell_or_read_are_said(leaf, tmp_path,
                                                  monkeypatch):
    from views import material_render_dialog as mod
    said = []
    for kind in ("information", "warning"):
        monkeypatch.setattr(mod.QMessageBox, kind,
                            lambda *a, k=kind: said.append((k, a[-1])))
    dlg = _dialog(leaf)
    odd = _picture(tmp_path / "foto.png", (1, 1, 1), (1, 1, 1))
    monkeypatch.setattr(mod.file_dialogs, "getOpenFileNames",
                        lambda *a, **k: ([odd], ""))
    dlg._load_maps()
    assert said.pop()[0] == "information" and dlg.maps() is None
    broken = tmp_path / "leaf_rough.png"
    broken.write_bytes(b"not a picture")
    monkeypatch.setattr(mod.file_dialogs, "getOpenFileNames",
                        lambda *a, **k: ([str(broken), leaf["normal"]], ""))
    dlg._load_maps()
    kind, text = said.pop()
    assert kind == "warning" and "leaf_rough.png" in text
    assert list(dlg.maps()) == ["normal"]


def test_the_dialog_grows_with_advanced_and_back(leaf, monkeypatch):
    import types
    from PySide6.QtCore import QRect, QSettings
    dlg = _dialog(leaf)
    monkeypatch.setattr(dlg, "screen", lambda: types.SimpleNamespace(
        availableGeometry=lambda: QRect(0, 0, 1920, 1400)))
    try:
        dlg.show()
        QApplication.processEvents()
        low = dlg.height()
        for opened in (True, False):
            dlg.advanced.set_open(opened)
            dlg.maps_bar.set_open(opened)
            for _ in range(5):
                QApplication.processEvents()
            assert (dlg.height() > low + 60) is opened
            assert not dlg._scroll.verticalScrollBar().isVisible()
        assert dlg.height() == low
    finally:
        dlg.close()
        QSettings().remove("material_render/advanced")
        QSettings().remove("material_render/maps")


def test_the_dialog_fits_a_small_screen(leaf, monkeypatch):
    """A laptop at 150 %: the rows scroll, the buttons stay in sight."""
    import types
    from PySide6.QtCore import QRect
    dlg = _dialog(leaf, maps=mm.from_files([leaf["normal"]]))
    room = [2000]
    monkeypatch.setattr(dlg, "screen", lambda: types.SimpleNamespace(
        availableGeometry=lambda: QRect(0, 0, 1280, room[0])))
    dlg._fit_height()
    tall = dlg.sizeHint().height()
    assert dlg.height() == tall
    room[0] = tall - 60
    dlg._fit_height()
    assert dlg.height() == tall - 60 - 48


def test_every_material_has_the_maps_folded_at_the_end(leaf):
    from PySide6.QtCore import QSettings
    from core.i18n import tr
    for dlg in (_dialog(leaf), _plain_dialog()):
        assert list(dlg._cards) == list(mm.KINDS)
        assert dlg.load_button.isEnabled()
        assert dlg.maps_bar.header.text() == tr("Maps")
        # The button says what it does not load: the base colour.
        assert "albedo" in dlg.load_button.toolTip()
        body = dlg.advanced.body.layout()
        assert body.itemAt(body.count() - 1).widget() is dlg.maps_bar
        assert dlg.maps_bar.body.isHidden()
        dlg.set_maps(mm.from_files([leaf["normal"]]))
        assert dlg.maps_bar.summary.whole() == tr("Normal map")
        # One that has some opens on them, and the next is folded again.
        again = _dialog(leaf, maps=dlg.maps())
        assert not again.maps_bar.body.isHidden()
        assert not again.advanced.body.isHidden()
        assert QSettings().value("material_render/maps") is None


def _plain_dialog(color=(0.8, 0.2, 0.1), **extra):
    from views.material_render_dialog import MaterialRenderDialog
    return MaterialRenderDialog("Laca", "satin", None, "matte", color=color,
                                **extra)


def test_a_plain_colour_takes_maps_and_is_a_colour_again(leaf, tmp_path):
    dlg = _plain_dialog()
    ball = dlg.preview.image().copy()
    broken = tmp_path / "x_rough.png"
    broken.write_bytes(b"not a picture")
    assert dlg.set_maps(mm.from_files([broken]))
    assert dlg.picture() is None and dlg.plain() is None
    dlg.set_maps(mm.from_files([leaf["normal"], leaf["arm"]]))
    assert mm.plain_color(dlg.picture()) == pytest.approx(
        (0.8, 0.2, 0.1), abs=0.003)
    assert dlg.preview.image() != ball
    # The cut-out is as fine as its mask, not as the colour's picture.
    dlg.set_maps(mm.from_files([leaf["opacity"]]))
    cut = dlg.picture()
    assert QImage(cut).width() == 32 and _alphas(cut) == [255, 0]
    maps = dlg.maps()
    for kind in mm.KINDS:
        dlg._cards[kind].remove.click()
    assert dlg.maps() is None and dlg.picture() is None
    assert dlg.plain() is None and dlg.preview.image() == ball
    # Opened again with its maps, and then without.
    dlg = _plain_dialog(None, texture={"path": cut, "sw": 1.0, "sh": 1.0},
                        maps=maps)
    assert dlg.plain() is None
    for kind in mm.KINDS:
        dlg._cards[kind].remove.click()
    assert dlg.plain() == pytest.approx((0.8, 0.2, 0.1), abs=0.003)
    # A real picture stays.
    dlg = _dialog(leaf, maps=mm.from_files([leaf["normal"]]))
    dlg._cards["normal"].remove.click()
    assert dlg.plain() is None and dlg.picture() is None


@pytest.mark.parametrize("kind", ["normal", "roughness", "metallic"])
def test_each_map_shows_on_the_ball(leaf, kind):
    from views.material_preview import ball, load_maps, load_picture
    look = {"picture": load_picture(leaf["color"]), "tile": (0.5, 0.5, 0.0)}
    maps = {k: v for k, v in mm.from_files(leaf.values()).items()
            if k == kind}
    values = fin.effective("satin", None, maps)
    plain = ball(64, values | {"bump": 0.0}, **look).astype(int)
    worn = ball(64, values, maps=load_maps(maps), **look).astype(int)
    assert np.abs(plain - worn).max() > 15


def test_the_relief_stands_out_toward_the_light():
    """A normal map leaning up (OpenGL: more green) is lit from above."""
    from views.material_preview import ball
    up = np.zeros((4, 4, 3))
    up[..., 1], up[..., 2] = 0.6, 0.8
    down = up * np.array((1.0, -1.0, 1.0))
    values = fin.effective("matte", None, ("normal",))
    lit = ball(64, values, maps={"normal": up})[32, 32].astype(int)
    dark = ball(64, values, maps={"normal": down})[32, 32].astype(int)
    assert lit.sum() > dark.sum() + 60


def test_the_panel_cuts_the_model_out(leaf, monkeypatch, tmp_path):
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from views.main_window import MainWindow
    from views.tray import MaterialsPanel
    win = MainWindow()
    try:
        scene = win.viewport.scene
        tex = {"path": leaf["color"], "sw": 1.0, "sh": 1.0}
        f = scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0),
                                 V(0, 1, 0)])
        f.attrs.update({"texture": dict(tex), "mat": "Hoja"})
        scene.materials["Hoja"] = Material("Hoja", texture=dict(tex))
        panel = win.findChild(MaterialsPanel)
        monkeypatch.setattr(
            panel, "_run_render_dialog", lambda dlg: not dlg.set_maps(
                mm.from_files(leaf.values())))
        assert panel._edit_render("Hoja")
        assert _alphas(f.attrs["texture"]["path"]) == [255, 0]
        assert list(scene.materials["Hoja"].maps) == list(mm.KINDS)
        assert panel._renamed("Hoja", "Hoja verde")
        assert scene.materials["Hoja verde"].maps
        win.viewport.history.undo()
        win.viewport.history.undo()          # one step for all of it
        assert f.attrs["texture"] == tex
        assert scene.materials["Hoja"].maps is None
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_a_plain_colour_goes_out_the_same_with_maps(leaf, tmp_path):
    """A picture is darkened by whoever opens the file, and a colour is not:
    with its first map, the same red came out much darker in the render."""
    red = (0.6, 0.2, 0.0)
    picture = mm.plain_picture(red)

    def out(maps):
        sc = Scene()
        f = sc.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
        path = picture
        if "opacity" in maps:
            maps["opacity"]["texture"]["base"] = picture
            path = mm.cut_out(picture, maps["opacity"]["texture"]["path"])
        tex = {"path": path, "sw": 1.0, "sh": 1.0}
        f.attrs.update({"texture": dict(tex), "mat": "Laca"})
        sc.materials["Laca"] = Material("Laca", texture=tex, maps=maps)
        save_glb(sc, tmp_path / "m.glb")
        return (*_glb(tmp_path / "m.glb"), usd.build_layer(sc, "img")[0])

    js, _blob, text = out(mm.from_files([leaf["normal"]]))
    pbr = js["materials"][0]["pbrMetallicRoughness"]
    assert pbr["baseColorFactor"] == pytest.approx([*red, 1.0])
    assert "baseColorTexture" not in pbr
    assert "normalTexture" in js["materials"][0]
    assert "inputs:diffuseColor = (0.6, 0.2, 0" in text
    # Cut out, it is a picture that comes out as that colour once opened.
    js, blob, text = out(mm.from_files([leaf["opacity"]]))
    pbr = js["materials"][0]["pbrMetallicRoughness"]
    img = _glb_image(js, blob, pbr["baseColorTexture"])
    got = np.array(img.pixelColor(1, 1).getRgbF()[:3])
    linear = np.where(got <= 0.04045, got / 12.92,
                      ((got + 0.055) / 1.055) ** 2.4)
    assert linear == pytest.approx(red, abs=0.005)
    assert js["materials"][0]["alphaMode"] == "MASK"
    assert "inputs:diffuseColor.connect" in text


def test_a_colour_of_the_model_gets_maps_from_the_panel(leaf, monkeypatch,
                                                        tmp_path):
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from tools.paint import PaintTool
    from views import tray
    from views.main_window import MainWindow
    for name in ("current_material", "current_color", "current_texture",
                 "current_opacity", "current_is_default", "recent"):
        monkeypatch.setattr(PaintTool, name, getattr(PaintTool, name))
    win = MainWindow()
    try:
        scene = win.viewport.scene
        red = (0.8, 0.2, 0.1)
        f = scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0),
                                 V(0, 1, 0)])
        f.attrs.update({"color": red, "mat": "Laca"})
        laca = scene.materials["Laca"] = Material(
            "Laca", color=red, opacity=0.9, render={"coat": 0.6})
        PaintTool.current_material, PaintTool.current_color = laca, red
        PaintTool.current_texture = None
        panel = win.findChild(tray.MaterialsPanel)
        maps = mm.from_files([leaf["normal"], leaf["arm"], leaf["opacity"]])
        monkeypatch.setattr(panel, "_run_render_dialog",
                            lambda dlg: not dlg.set_maps(maps))
        assert panel._edit_render("Laca")
        mat = scene.materials["Laca"]
        assert list(mat.maps) == list(mm.KINDS) and mat.color is None
        assert (mat.opacity, mat.render) == (0.9, {"coat": 0.6})
        assert f.attrs["texture"]["path"] == mat.texture["path"]
        assert (f.attrs["texture"]["sw"], "color" in f.attrs) == (1.0, False)
        assert PaintTool.current_texture["path"] == mat.texture["path"]
        # It reaches the render.
        save_glb(scene, tmp_path / "m.glb")
        js, _blob = _glb(tmp_path / "m.glb")
        assert sorted(js["materials"][0]["extras"]["ingetrazo_maps"]) == [
            "metallic", "normal", "roughness"]
        # Its colour is still edited as a colour's, and the cut-out stays.
        assert panel._plain_color("Laca") == pytest.approx(red, abs=0.003)
        monkeypatch.setattr(tray, "get_color",
                            lambda *a, **k: QColor.fromRgbF(0.0, 0.4, 1.0))
        panel._edit_named_color("Laca", red)
        shown = QImage(f.attrs["texture"]["path"])
        assert shown.pixelColor(1, 1).getRgb() == (0, 102, 255, 255)
        assert _alphas(f.attrs["texture"]["path"]) == [255, 0]
        assert list(scene.materials["Laca"].maps) == list(mm.KINDS)
        # Without maps it is a colour again.
        monkeypatch.setattr(panel, "_run_render_dialog", lambda dlg: not (
            dlg.set_maps(dict.fromkeys(mm.KINDS))))
        assert panel._edit_render("Laca")
        assert f.attrs["color"] == pytest.approx((0.0, 0.4, 1.0))
        assert "texture" not in f.attrs
        assert scene.materials["Laca"].maps is None
        for _ in range(3):                    # a step each
            win.viewport.history.undo()
        assert f.attrs["color"] == red and "texture" not in f.attrs
        assert scene.materials["Laca"] == laca
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_a_new_image_on_a_cut_out_material_stays_cut_out(leaf, tmp_path):
    """«Change image…» (#1771) on a material cut out by an opacity map: the
    new image takes the map's transparency, and removing the map later gives
    back the NEW image, not the one it replaced; one undo puts both back."""
    from core.history import ReplaceMaterialImageCommand
    scene, faces, group = _leafy(leaf)
    hist = History(scene)
    cut = mm.cut_out(leaf["color"], leaf["opacity"])
    maps = {"opacity": {"texture": {"path": leaf["opacity"],
                                    "base": leaf["color"]}}}
    hist.execute(SetMaterialMapsCommand("Hoja", cut, None, None, maps))
    brick = _picture(tmp_path / "brick.png", (180, 60, 40), (180, 60, 40))
    assert hist.execute(ReplaceMaterialImageCommand("Hoja", brick))
    mat = scene.materials["Hoja"]
    shown = mat.texture["path"]
    assert _alphas(shown) == [255, 0]                    # still cut out
    assert QImage(shown).pixelColor(1, 1).red() == 180   # in brick
    assert faces[0].attrs["texture"]["path"] == shown
    assert group.material["texture"]["path"] == shown
    assert mat.maps["opacity"]["texture"]["base"] == brick
    assert mat.maps["opacity"]["texture"]["path"] == leaf["opacity"]
    hist.undo()
    mat = scene.materials["Hoja"]
    assert mat.texture["path"] == cut and mat.maps == maps
    assert faces[0].attrs["texture"]["path"] == cut


def test_a_library_colour_with_maps_recoloured_is_one_step(leaf, monkeypatch,
                                                           tmp_path):
    """«RAL 7035» with a relief map, Edit colour… ▸ blue: it becomes «RAL
    7035 … (modified)» in blue, and ONE Ctrl+Z gives back the colour and the
    name together (two steps before: the name first, the colour after)."""
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from tools.paint import PaintTool
    from views import tray
    from views.main_window import MainWindow
    for name in ("current_material", "current_color", "current_texture",
                 "current_opacity", "current_is_default", "recent"):
        monkeypatch.setattr(PaintTool, name, getattr(PaintTool, name))
    RAL = "RAL 7035 Light grey"
    ral = tray._ral_rgb(RAL)
    assert ral is not None
    win = MainWindow()
    try:
        scene = win.viewport.scene
        f = scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0),
                                 V(0, 1, 0)])
        f.attrs.update({"color": tuple(ral), "mat": RAL})
        scene.materials[RAL] = Material(RAL, color=tuple(ral))
        panel = win.findChild(tray.MaterialsPanel)
        monkeypatch.setattr(panel, "_run_render_dialog", lambda dlg: not (
            dlg.set_maps(mm.from_files([leaf["normal"]]))))
        assert panel._edit_render(RAL)
        PaintTool.current_material = scene.materials[RAL]
        PaintTool.current_texture = dict(scene.materials[RAL].texture)
        mapped = dict(f.attrs["texture"])
        history = win.viewport.history
        steps = len(history.undo_stack)
        monkeypatch.setattr(tray, "get_color",
                            lambda *a, **k: QColor.fromRgbF(0.0, 0.4, 1.0))
        panel._edit_named_color(RAL, ral)
        new = f.attrs["mat"]
        assert new != RAL and new.startswith(RAL + " ")
        assert RAL not in scene.materials and new in scene.materials
        assert QImage(f.attrs["texture"]["path"]).pixelColor(1, 1).getRgb() == (
            0, 102, 255, 255)
        assert scene.materials[new].maps
        assert PaintTool.current_material.name == new
        assert PaintTool.current_texture["path"] == f.attrs["texture"]["path"]
        assert len(history.undo_stack) == steps + 1
        history.undo()
        assert f.attrs["mat"] == RAL and f.attrs["texture"] == mapped
        assert new not in scene.materials and RAL in scene.materials
        history.redo()
        assert f.attrs["mat"] == new and new in scene.materials
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_a_refused_edit_does_not_say_it_was_made(leaf, monkeypatch, tmp_path):
    """The history refuses the command (a tool in the middle of a gesture):
    «Material for the render» says why, not «updated»."""
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from views.main_window import MainWindow
    from views.tray import MaterialsPanel
    win = MainWindow()
    try:
        scene = win.viewport.scene
        tex = {"path": leaf["color"], "sw": 1.0, "sh": 1.0}
        f = scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0),
                                 V(0, 1, 0)])
        f.attrs.update({"texture": dict(tex), "mat": "Hoja"})
        scene.materials["Hoja"] = Material("Hoja", texture=dict(tex))
        panel = win.findChild(MaterialsPanel)
        history = win.viewport.history

        def refuse(cmd):
            history.last_rejected = "Finish the move first"
            return False
        monkeypatch.setattr(history, "execute", refuse)
        followed = []
        monkeypatch.setattr(panel, "_follow_edited", followed.append)
        for change in (lambda dlg: not dlg.set_maps(mm.from_files([leaf["opacity"]])),
                       lambda dlg: dlg.set_value("roughness", 0.2) or True):
            monkeypatch.setattr(panel, "_run_render_dialog", change)
            assert not panel._edit_render("Hoja")
            assert win.statusBar().currentMessage() == "Finish the move first"
        assert not followed
        assert scene.materials["Hoja"].maps is None
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_the_maps_worked_out_for_exports_are_held_up_to_a_size(monkeypatch):
    """The encoded maps kept between exports stay under a budget in bytes,
    the least recently used going first: 32 4K maps held a gigabyte."""
    monkeypatch.setattr(mm, "_made", {})
    monkeypatch.setattr(mm, "_MADE_BYTES", 1000)
    made = []

    def picture(n):
        made.append(n)
        return bytes(n)

    for n in (400, 300, 200):
        mm._once(("m", n), lambda n=n: picture(n))
    assert mm._once(("m", 400), lambda: picture(-1)) == bytes(400)   # kept
    mm._once(("m", 500), lambda: picture(500))
    # 300 and 200 went (the least recently used), 400 was used again and
    # stays.
    assert set(mm._made) == {("m", 400), ("m", 500)}
    assert sum(len(v) for v in mm._made.values()) <= 1000
    # Too big for the budget: given, not kept.
    assert mm._once(("m", 2000), lambda: picture(2000)) == bytes(2000)
    assert ("m", 2000) not in mm._made
    assert made == [400, 300, 200, 500, 2000]


def test_the_tab_key_order_is_set_without_qt_warnings(leaf):
    """Its rows were ordered for the Tab key while their column was not
    yet in the dialog: Qt refused two links and said so on stderr
    («QWidget::setTabOrder: 'first' and 'second' must be in the same
    window», Windows round 0.6.5)."""
    from PySide6.QtCore import qInstallMessageHandler
    said = []
    old = qInstallMessageHandler(lambda mode, ctx, msg: said.append(msg))
    try:
        dlg = _dialog(leaf)
    finally:
        qInstallMessageHandler(old)
    assert not [m for m in said if "setTabOrder" in m]
    dlg.close()
