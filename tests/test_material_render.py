# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Material for the render…» (#194, #1063; Marco: «¿qué hay de los
materiales si el usuario quiere personalizarlos para que unos reflejen,
otros tengan un grado de transparencia…?»). The finish stays the starting
point; a material keeps only the channels it changes — reflection,
metallic, transparency and refraction, relief, its own light — saved with
the document, undoable, sent in the GLB and the USD as standard values
and set on top of the finish by the Render with Blender script."""
from __future__ import annotations

import ast
import json
import struct
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import finish as fin  # noqa: E402
from core.history import History, SetMaterialRenderCommand  # noqa: E402
from core.materials import Material, register  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igmat, igz, usd  # noqa: E402
from formats.gltf import save_glb  # noqa: E402

SCRIPT = (Path(__file__).resolve().parents[1]
          / "resources" / "blender" / "render_scene.py")


# ---- the values -----------------------------------------------------------------
def test_only_known_channels_inside_their_range_are_kept():
    assert fin.clean(None) is None
    assert fin.clean({}) is None
    assert fin.clean({"colour": 3, "roughness": "x", "metallic": True}) is None
    assert fin.clean({"roughness": 1.7, "ior": 0.2, "emission": -4,
                      "bump": float("nan")}) == {
        "roughness": 1.0, "ior": 1.0, "emission": 0.0}


def test_the_adjustments_go_on_top_of_the_finish():
    assert fin.effective("gloss")["roughness"] == 0.1
    values = fin.effective("gloss", {"roughness": 0.23})
    assert values["roughness"] == 0.23
    assert values["metallic"] == 0.0 and values["ior"] == 1.5
    # The old glTF table is the same one.
    assert fin.PBR["metal"] == (0.28, 1.0, 0.0, 1.5)
    assert fin.effective("nonsense")["roughness"] == 0.9


def test_light_colour_runs_from_warm_to_cold():
    warm, white, cold = (fin.kelvin_rgb(k) for k in (2000, 6500, 11000))
    assert warm[0] == 1.0 and warm[2] < 0.3
    assert all(c > 0.9 for c in white)
    assert cold[2] == 1.0 and cold[0] < 0.85
    own = fin.blender_values({"emission": 8, "emission_k": 2700})
    assert own["emission"] == 8.0
    assert own["emission_rgb"] == list(fin.kelvin_rgb(2700))
    assert fin.blender_values({"roughness": 0.5}) == {"roughness": 0.5}
    assert fin.blender_values(None) is None


def test_the_blender_script_has_the_same_finishes():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    table = next(ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign)
                 and getattr(node.targets[0], "id", "") == "FINISH_VALUES")
    for finish, values in table.items():
        assert values == {k: fin.BASE[finish][k] for k in values}, finish
    assert set(table) == set(fin.GUESSED)


# ---- the document ----------------------------------------------------------------
def test_adjustments_are_undoable_and_saved(tmp_path):
    scene = Scene()
    scene.materials["Bombilla"] = Material("Bombilla", color=(1, 1, 0.9))
    hist = History(scene)
    hist.execute(SetMaterialRenderCommand(
        "Bombilla", "gloss", {"emission": 12, "emission_k": 2700,
                              "nonsense": 1}))
    mat = scene.materials["Bombilla"]
    assert mat.finish == "gloss"
    assert mat.render == {"emission": 12.0, "emission_k": 2700.0}
    path = tmp_path / "doc.igz"
    igz.save_scene(scene, path)
    again = Scene()
    igz.load_into(again, path)
    assert again.materials["Bombilla"].render == mat.render
    assert again.materials["Bombilla"].finish == "gloss"
    hist.undo()
    assert mat.finish is None and mat.render is None


def test_a_material_file_carries_them(tmp_path):
    mat = Material("Acero cepillado", color=(0.6, 0.6, 0.62),
                   finish="metal", render={"roughness": 0.55})
    path = tmp_path / "acero.igmat"
    igmat.save_materials(path, [mat])
    back = igmat.load_materials(path)[0]
    assert back.render == {"roughness": 0.55}
    assert back.finish == "metal"


def test_registering_does_not_merge_two_different_adjustments():
    reg: dict = {}
    plain = Material("Vidrio", color=(0.8, 0.9, 1.0))
    frosted = Material("Vidrio", color=(0.8, 0.9, 1.0),
                       render={"roughness": 0.4})
    assert register(reg, plain) == "Vidrio"
    assert register(reg, frosted) == "Vidrio (2)"
    assert reg["Vidrio (2)"].render == {"roughness": 0.4}
    assert register(reg, Material("Vidrio", color=(0.8, 0.9, 1.0))) \
        == "Vidrio"


def _scene_with(named):
    scene = Scene()
    for i, (name, attrs, extra) in enumerate(named):
        f = scene.mesh.add_face([V(i * 2, 0, 0), V(i * 2 + 1, 0, 0),
                                 V(i * 2 + 1, 1, 0), V(i * 2, 1, 0)])
        f.attrs.update(attrs)
        f.attrs["mat"] = name
        scene.materials[name] = Material(name, color=attrs.get("color"),
                                         opacity=attrs.get("opacity"),
                                         **extra)
    return scene


def test_editing_a_textured_material_keeps_the_adjustments(tmp_path):
    from PySide6.QtGui import QColor, QImage
    from core.history import EditTexturedMaterialCommand
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(150, 90, 60))
    path = str(tmp_path / "parquet.png")
    assert img.save(path)
    scene = Scene()
    tex = {"path": path, "sw": 1.0, "sh": 1.0}
    scene.materials["Parquet"] = Material(
        "Parquet", texture=tex, render={"roughness": 0.2})
    History(scene).execute(EditTexturedMaterialCommand(
        "Parquet", None, size=(2.0, 2.0, 0.0)))
    mat = scene.materials["Parquet"]
    assert mat.texture["sw"] == 2.0
    assert mat.render == {"roughness": 0.2}


def test_renaming_and_recolouring_in_the_panel_keep_them(monkeypatch,
                                                         tmp_path):
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from tools.paint import PaintTool
    from views.main_window import MainWindow
    from views.tray import MaterialsPanel
    for name in ("current_material", "current_color", "current_texture",
                 "current_opacity", "current_is_default", "recent"):
        monkeypatch.setattr(PaintTool, name, getattr(PaintTool, name))
    win = MainWindow()
    try:
        scene = win.viewport.scene
        scene.materials["Laca"] = Material(
            "Laca", color=(0.8, 0.1, 0.1), render={"roughness": 0.05})
        panel = win.findChild(MaterialsPanel)
        assert panel._renamed("Laca", "Laca roja")
        assert scene.materials["Laca roja"].render == {"roughness": 0.05}
        PaintTool.current_is_default = False
        PaintTool.current_texture = None
        PaintTool.current_material = scene.materials["Laca roja"]
        assert panel._recolour_active((0.1, 0.2, 0.8))
        mat = scene.materials["Laca roja"]
        assert mat.color == (0.1, 0.2, 0.8)
        assert mat.render == {"roughness": 0.05}
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


# ---- the files -------------------------------------------------------------------
def _glb_json(path):
    data = path.read_bytes()
    n = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + n])


def test_the_glb_carries_the_adjusted_values(tmp_path):
    scene = _scene_with([
        ("Mármol", {"color": (0.9, 0.9, 0.88)}, {"render": {"roughness": 0.23}}),
        ("Pantalla", {"color": (1, 1, 1)},
         {"finish": "matte", "render": {"emission": 8, "emission_k": 2700}}),
        ("Vidrio arenado", {"color": (0.9, 0.95, 1)},
         {"finish": "glass", "render": {"roughness": 0.35, "ior": 1.52}}),
        ("Tarrajeo", {"color": (0.9, 0.9, 0.85)}, {}),
    ])
    out = tmp_path / "m.glb"
    save_glb(scene, out)
    js = _glb_json(out)
    mats = {m["name"]: m for m in js["materials"]}
    marble = mats["Mármol"]
    assert marble["extras"] == {"ingetrazo_finish": "gloss",
                                "ingetrazo_render": {"roughness": 0.23}}
    assert marble["pbrMetallicRoughness"]["roughnessFactor"] == 0.23
    lamp = mats["Pantalla"]
    assert lamp["emissiveFactor"] == list(fin.kelvin_rgb(2700))
    assert lamp["extensions"]["KHR_materials_emissive_strength"] == {
        "emissiveStrength": 8.0}
    assert lamp["extras"]["ingetrazo_render"]["emission_rgb"] == \
        list(fin.kelvin_rgb(2700))
    glass = mats["Vidrio_arenado"]
    assert glass["pbrMetallicRoughness"]["roughnessFactor"] == 0.35
    assert glass["extensions"]["KHR_materials_ior"]["ior"] == 1.52
    assert glass["extensions"]["KHR_materials_transmission"][
        "transmissionFactor"] == 1.0
    # A material nobody adjusted goes out exactly as before.
    plain = mats["Tarrajeo"]
    assert plain["extras"] == {"ingetrazo_finish": "matte"}
    assert "emissiveFactor" not in plain
    assert "KHR_materials_emissive_strength" in js["extensionsUsed"]


def test_the_files_carry_the_varnish_and_the_specular(tmp_path):
    scene = _scene_with([
        ("Roble", {"color": (0.6, 0.4, 0.2)},
         {"finish": "satin", "render": {"coat": 0.8, "specular": 0.25}}),
        ("Laca", {"color": (0.1, 0.1, 0.1)},
         {"finish": "satin", "render": {"specular": 0.9}}),
        ("Azulejo", {"color": (0.9, 0.9, 0.9)}, {"finish": "gloss"}),
    ])
    out = tmp_path / "m.glb"
    save_glb(scene, out)
    js = _glb_json(out)
    mats = {m["name"]: m for m in js["materials"]}
    oak = mats["Roble"]["extensions"]
    assert oak["KHR_materials_clearcoat"] == {
        "clearcoatFactor": 0.8, "clearcoatRoughnessFactor": 0.03}
    # glTF's 1 is our 0.5; more than that goes in the colour factor.
    assert oak["KHR_materials_specular"] == {"specularFactor": 0.5}
    assert mats["Laca"]["extensions"]["KHR_materials_specular"] == {
        "specularFactor": 1.0, "specularColorFactor": [1.8] * 3}
    # Nobody adjusted the gloss: no new extension for it.
    assert "extensions" not in mats["Azulejo"]
    assert {"KHR_materials_clearcoat", "KHR_materials_specular"} \
        <= set(js["extensionsUsed"])
    text, _images = usd.build_layer(scene, "textures")
    assert text.count("float inputs:clearcoat = 0.8") == 1
    assert text.count("float inputs:clearcoatRoughness = 0.03") == 1


def test_the_usd_carries_them_too():
    scene = _scene_with([
        ("Pantalla", {"color": (1, 1, 1)},
         {"finish": "matte", "render": {"emission": 4, "roughness": 0.3}}),
    ])
    text, _images = usd.build_layer(scene, "textures")
    assert "float inputs:roughness = 0.3" in text
    assert "inputs:emissiveColor" in text


# ---- inside Blender ----------------------------------------------------------------
class _Socket:
    def __init__(self, value=0.0):
        self.default_value = value
        self.links = []
        self.id_data = types.SimpleNamespace(
            links=types.SimpleNamespace(remove=lambda link: None))


class _Node:
    def __init__(self, kind, names):
        self.type = kind
        self.inputs = {n: _Socket() for n in names}
        self.outputs = {n: _Socket() for n in ("Fac", "Normal", "Object")}
        if kind == "VECT_MATH":
            self.inputs = [_Socket(), _Socket()]
            self.outputs = [_Socket()]


class _Tree:
    def __init__(self, bsdf):
        self.nodes = _Nodes(self, [bsdf])
        self.links = types.SimpleNamespace(new=self._link)

    def _link(self, out, inp):
        owner = next(n for n in self.nodes if out in (
            n.outputs if isinstance(n.outputs, list) else n.outputs.values()))
        inp.links[:] = [types.SimpleNamespace(from_node=owner,
                                              from_socket=out)]


class _Nodes(list):
    def __init__(self, tree, items):
        super().__init__(items)

    def new(self, kind):
        node = _Node({"ShaderNodeBump": "BUMP",
                      "ShaderNodeTexCoord": "TEX_COORD",
                      "ShaderNodeBevel": "BEVEL",
                      "ShaderNodeNewGeometry": "NEW_GEOMETRY",
                      "ShaderNodeVectorMath": "VECT_MATH"}.get(kind,
                                                               "TEX_NOISE"),
                     ("Strength", "Distance", "Height", "Scale", "Detail",
                      "Vector", "Radius", "Normal"))
        self.append(node)
        return node


class _Mat(dict):
    def __init__(self, extras):
        super().__init__(extras)
        self.bsdf = _Node("BSDF_PRINCIPLED", (
            "Roughness", "Metallic", "IOR", "Transmission Weight", "Alpha",
            "Specular IOR Level", "Coat Weight", "Coat Roughness",
            "Emission Color", "Emission Strength", "Normal",
            "Specular Tint", "Coat Normal"))
        self.use_backface_culling = False
        self.node_tree = _Tree(self.bsdf)
        self.blend_method = "BLEND"


@pytest.fixture
def script(monkeypatch):
    """render_scene.py with a stand-in for Blender's own modules."""
    bpy = types.ModuleType("bpy")
    bpy.data = types.SimpleNamespace(materials=[])
    mathutils = types.ModuleType("mathutils")
    mathutils.Matrix = mathutils.Vector = object
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setitem(sys.modules, "mathutils", mathutils)
    mod = types.ModuleType("render_scene_under_test")
    mod.__file__ = str(SCRIPT)
    source = SCRIPT.read_text(encoding="utf-8").rstrip()
    assert source.endswith("main()")
    source = source[:-len("main()")]          # its functions, not a render
    exec(compile(source, str(SCRIPT), "exec"), mod.__dict__)
    mod.say = lambda *a: None
    return mod, bpy


def test_blender_sets_the_adjustments_after_the_finish(script):
    mod, bpy = script
    marble = _Mat({"ingetrazo_finish": "gloss",
                   "ingetrazo_render": {"roughness": 0.23}})
    lamp = _Mat({"ingetrazo_finish": "matte",
                 "ingetrazo_render": {"emission": 8.0,
                                      "emission_rgb": [1.0, 0.65, 0.3]}})
    frosted = _Mat({"ingetrazo_finish": "matte",
                    "ingetrazo_render": {"transmission": 0.8, "bump": 0.4}})
    water = _Mat({"ingetrazo_finish": "water",
                  "ingetrazo_render": {"bump": 0.0}})
    plain = _Mat({"ingetrazo_finish": "metal"})
    bpy.data.materials = [marble, lamp, frosted, water, plain]
    mod.apply_finishes()
    inp = marble.bsdf.inputs
    assert inp["Roughness"].default_value == 0.23
    assert inp["Coat Weight"].default_value == 0.5        # the gloss stays
    inp = lamp.bsdf.inputs
    assert inp["Emission Strength"].default_value == 8.0
    assert inp["Emission Color"].default_value == (1.0, 0.65, 0.3, 1.0)
    assert inp["Roughness"].default_value == 0.9
    inp = frosted.bsdf.inputs
    assert inp["Transmission Weight"].default_value == 0.8
    assert frosted.blend_method == "OPAQUE"               # real refraction
    bump = mod._bump_node(frosted, frosted.bsdf)
    assert bump.inputs["Strength"].default_value == pytest.approx(0.4)
    # The grain is laid out in metres, not stretched over the object.
    noise = bump.inputs["Height"].links[0].from_node
    assert noise.inputs["Vector"].links[0].from_node.type == "TEX_COORD"
    # The water keeps its ripples, flattened to nothing.
    assert mod._bump_node(water, water.bsdf).inputs[
        "Strength"].default_value == 0.0
    inp = plain.bsdf.inputs
    assert (inp["Metallic"].default_value, inp["Roughness"].default_value) \
        == (1.0, 0.28)


def test_blender_sets_the_varnish_and_the_specular(script):
    mod, bpy = script
    oak = _Mat({"ingetrazo_finish": "satin",
                "ingetrazo_render": {"coat": 0.8, "coat_roughness": 0.2}})
    lacquer = _Mat({"ingetrazo_finish": "gloss",
                    "ingetrazo_render": {"coat": 0.0, "specular": 0.9}})
    plaster = _Mat({"ingetrazo_finish": "matte"})
    bpy.data.materials = [oak, lacquer, plaster]
    # What the importer reads from the GLB's colour factor above 0.5.
    lacquer.bsdf.inputs["Specular Tint"].default_value = (1.8, 1.8, 1.8, 1.0)
    mod.apply_finishes()
    inp = oak.bsdf.inputs
    assert (inp["Coat Weight"].default_value,
            inp["Coat Roughness"].default_value) == (0.8, 0.2)
    inp = lacquer.bsdf.inputs
    assert inp["Coat Weight"].default_value == 0.0      # the gloss's, gone
    assert inp["Specular IOR Level"].default_value == 0.9
    assert inp["Specular Tint"].default_value == (1.0, 1.0, 1.0, 1.0)
    assert plaster.bsdf.inputs["Specular IOR Level"].default_value == 0.3


def test_cycles_rounds_the_edges_with_a_node(script):
    mod, bpy = script
    oak, stone, tile, plain, sides = mats = [_Mat(
        {"ingetrazo_finish": "satin", "ingetrazo_render": own}) for own in (
        {"edge_radius": 0.01}, {"edge_radius": 0.02, "bump": 0.5},
        {"edge_radius": 0.005}, {"coat": 0.5}, {"edge_radius": 0.01})]
    relief = _Node("NORMAL_MAP", ())
    tile.node_tree.nodes.append(relief)
    tile.node_tree.links.new(relief.outputs["Normal"],
                             tile.bsdf.inputs["Normal"])
    sides.use_backface_culling = True         # beveled for real instead
    bpy.data.materials = mats

    def feeds(sock):
        return sock.links[0].from_node if sock.links else None
    mod.apply_finishes("cycles")
    bevel = feeds(oak.bsdf.inputs["Normal"])
    assert bevel.type == "BEVEL"
    assert bevel.inputs["Radius"].default_value == 0.01
    assert feeds(oak.bsdf.inputs["Coat Normal"]) is bevel
    # Under the grain, and added to what a map turns.
    grain = feeds(stone.bsdf.inputs["Normal"])
    assert grain.type == "BUMP"
    assert feeds(grain.inputs["Normal"]).type == "BEVEL"
    steps, node = [], feeds(tile.bsdf.inputs["Normal"])
    while node.type == "VECT_MATH":
        steps.append(node)
        node = feeds(node.inputs[0])
    assert [s.operation for s in steps] == ["NORMALIZE", "ADD", "SUBTRACT"]
    assert node is relief
    assert feeds(steps[1].inputs[1]).type == "BEVEL"
    assert feeds(steps[2].inputs[1]).type == "NEW_GEOMETRY"
    for mat in (plain, sides):
        assert feeds(mat.bsdf.inputs["Normal"]) is None
    # The other engine has no such node: its edges are beveled.
    bpy.data.materials = [_Mat(dict(oak))]
    mod.apply_finishes("eevee")
    assert feeds(bpy.data.materials[0].bsdf.inputs["Normal"]) is None


def test_the_faces_to_bevel(script):
    mod, _bpy = script
    oak, plain, red, blue = (_Mat({"ingetrazo_render": own}) for own in (
        {"edge_radius": 0.01}, {}, {"edge_radius": 0.02}, {}))
    red.use_backface_culling = blue.use_backface_culling = True
    corners = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 2), (1, 0, 2),
               (1, 1, 2)]
    mesh = types.SimpleNamespace(
        materials=[oak, plain, red, blue],
        vertices=[types.SimpleNamespace(co=c) for c in corners],
        polygons=[types.SimpleNamespace(index=i, material_index=m, vertices=v)
                  for i, (m, v) in enumerate((
                      (0, (0, 1, 2)), (1, (0, 1, 2)), (2, (0, 1, 2)),
                      (3, (2, 1, 0)), (3, (3, 4, 5))))])
    # A face painted on both sides: the one behind goes with the front's.
    assert mod._face_radii(mesh, "eevee") == [0.01, 0.0, 0.02, 0.02, 0.0]
    assert mod._face_radii(mesh, "cycles") == [0.0, 0.0, 0.02, 0.02, 0.0]
    mesh.materials = [plain, plain, blue, None]
    assert mod._face_radii(mesh, "eevee") == []


def test_the_edge_rounding_is_kept_and_travels(tmp_path):
    scene = _scene_with([
        ("Encimera", {"color": (0.8, 0.8, 0.8)},
         {"finish": "gloss", "render": {"edge_radius": 0.02}})])
    path = tmp_path / "doc.igz"
    igz.save_scene(scene, path)
    again = Scene()
    igz.load_into(again, path)
    assert again.materials["Encimera"].render == {"edge_radius": 0.02}
    out = tmp_path / "m.glb"
    save_glb(scene, out)
    mat = _glb_json(out)["materials"][0]
    assert mat["extras"]["ingetrazo_render"] == {"edge_radius": 0.02}
    assert "extensions" not in mat            # nothing for other programs
    assert all(v["edge_radius"] == 0.0 for v in fin.BASE.values())


# ---- the preview ball ----------------------------------------------------------------
def _ball(finish, render=None, **look):
    from views.material_preview import ball
    look.setdefault("color", (0.75, 0.18, 0.14))
    return ball(64, fin.effective(finish, render), **look).astype(int)


@pytest.mark.parametrize("render", [
    {"roughness": 0.05}, {"metallic": 1.0}, {"transmission": 1.0},
    {"bump": 1.0}, {"emission": 5.0}, {"coat": 1.0}, {"specular": 1.0}])
def test_every_slider_shows_on_the_ball(render):
    plain, moved = _ball("satin"), _ball("satin", render)
    assert abs(plain - moved).max() > 10
    # Only the ball changes: the wall behind it stays.
    assert (plain[0] == moved[0]).all() and (plain[-1] == moved[-1]).all()


def test_the_channels_that_need_another_show_with_it():
    for other, key, value in (("transmission", "ior", 1.05),
                              ("emission", "emission_k", 2000.0),
                              ("coat", "coat_roughness", 0.6)):
        one = _ball("satin", {other: 1.0})
        two = _ball("satin", {other: 1.0, key: value})
        assert abs(one - two).max() > 10, key


def test_the_ball_wears_the_materials_own_look(tmp_path):
    from PySide6.QtGui import QColor, QImage
    from views.material_preview import load_picture
    red = _ball("matte")[32, 32]
    assert red[0] > red[1] + 60 and red[0] > red[2] + 60
    # A lamp keeps its colour however bright it is.
    lamp = _ball("matte", {"emission": 50.0, "emission_k": 2000.0})[32, 32]
    assert lamp[0] > lamp[2] + 60
    # A picture, with its see-through half and its real size.
    img = QImage(8, 8, QImage.Format_RGBA8888)
    img.fill(QColor(20, 160, 40))
    for y in range(8):
        for x in range(4):
            img.setPixelColor(x, y, QColor(0, 0, 0, 0))
    path = tmp_path / "hoja.png"
    assert img.save(str(path))
    picture = load_picture(path)
    # Cut out, it is drawn whole on a card: the solid half is the right one.
    card = _ball("matte", picture=picture, tile=(4.0, 4.0, 0.0))
    assert card[32, 48][1] > card[32, 48][0] + 40
    bare = _ball("matte", picture=picture, tile=(4.0, 4.0, 0.0), opacity=0.0)
    assert (card[32, 10:30] == bare[32, 10:30]).all()          # just the wall
    # A solid one goes round the ball at its real size.
    solid = picture.copy()
    solid[..., 3] = 1.0
    big = _ball("matte", picture=solid, tile=(4.0, 4.0, 0.0))
    small = _ball("matte", picture=solid, tile=(0.2, 0.2, 0.0))
    assert abs(big - small).max() > 60
    assert load_picture(tmp_path / "no-esta.png") is None
    assert load_picture(None) is None


def test_the_dialog_redraws_the_ball():
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Laca", None, None, "satin",
                               color=(0.1, 0.2, 0.8))
    before = dlg.preview.image().copy()
    middle = before.pixelColor(before.width() // 2, before.height() // 2)
    assert middle.blue() > middle.red() + 40
    dlg.set_value("coat", 1.0)
    assert dlg.preview.image() != before
    dlg.reset()
    assert dlg.preview.image() == before


# ---- the dialog and the menu -------------------------------------------------------
def test_the_ball_is_quick_while_a_slider_moves_and_sharp_at_rest():
    from PySide6.QtTest import QTest
    from views.material_preview import MaterialPreview
    ball = MaterialPreview((0.6, 0.3, 0.2))
    ball.show()
    try:
        values = fin.effective("gloss")
        ball.show_values(values)
        assert ball._shown().width() == ball.QUICK
        QTest.qWait(ball.REST * 3)
        assert ball._shown().width() >= ball.SIDE
    finally:
        ball.close()


def test_the_dialog_keeps_only_what_differs_from_the_finish():
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Mármol", None, None, "gloss")
    assert dlg.finish() is None and dlg.render() is None
    assert not dlg.reset_button.isEnabled()
    slider, spin, *_ = dlg._rows["roughness"]
    # Reflection is the roughness turned round: 90 % reflection = 0.1.
    assert spin.value() == pytest.approx(90.0)
    assert slider.mark() == slider.value()
    spin.setValue(77.0)
    assert dlg.render() == {"roughness": pytest.approx(0.23)}
    assert slider.mark() != slider.value()
    assert dlg.reset_button.isEnabled()
    # The refraction index wakes up with some transparency.
    assert dlg._rows["ior"][1].isHidden()
    dlg.set_value("transmission", 0.5)
    assert not dlg._rows["ior"][1].isHidden()
    # Another finish keeps what was adjusted; the rest follows the finish.
    dlg.finish_box.setCurrentIndex(dlg.finish_box.findData("metal"))
    assert dlg.finish() == "metal"
    assert dlg._values["metallic"] == 1.0
    assert dlg.render() == {"roughness": pytest.approx(0.23),
                            "transmission": 0.5}
    dlg.reset()
    assert dlg.render() is None
    assert dlg._values["roughness"] == 0.28


def test_a_dependent_row_shows_only_when_it_means_something():
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Vidrio", None, None, "matte")
    for key, other, off in (("ior", "transmission", 0.0),
                            ("emission_k", "emission", 0.0),
                            ("coat_roughness", "coat", 0.0)):
        row = [dlg._rows[key][i] for i in (0, 1, 4)]
        assert all(w.isHidden() for w in row)
        dlg.set_value(other, 0.5)
        assert not any(w.isHidden() for w in row)
        dlg.set_value(other, off)
        assert all(w.isHidden() for w in row)


def test_a_double_click_goes_back_to_the_finish():
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Laca", "gloss", {"roughness": 0.6,
                                                 "metallic": 0.5}, "gloss")
    slider = dlg._rows["roughness"][0]
    assert slider.value() != slider.mark()
    QTest.mouseDClick(slider, Qt.LeftButton)
    # Qt leaves the button down, and Sync waits for it in the next file.
    QTest.mouseRelease(slider, Qt.LeftButton)
    assert slider.value() == slider.mark()
    assert dlg.render() == {"metallic": 0.5}              # only that one


def test_the_folded_bar_says_what_is_set_inside():
    from core.i18n import tr
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Roble", "matte", {"coat": 0.8}, "matte")
    assert dlg.advanced.summary.whole() == tr("Varnish")
    assert dlg.advanced.summary.isHidden()                # it is in sight
    dlg.advanced._show(False)
    assert not dlg.advanced.summary.isHidden()
    dlg.reset()
    assert dlg.advanced.summary.whole() == ""


def test_advanced_is_folded_unless_the_material_uses_it():
    from PySide6.QtCore import QSettings
    from views.material_render_dialog import MaterialRenderDialog
    key = "material_render/advanced"
    QSettings().remove(key)
    try:
        dlg = MaterialRenderDialog("Roble", "matte", {"roughness": 0.2},
                                   "matte")
        assert not dlg.advanced.header.isChecked()
        assert dlg.advanced.body.isHidden()
        # The sliders of a bare finish rest on their marks, folded or not.
        assert all(s.mark() == s.value() for k, (s, *_) in dlg._rows.items()
                   if k != "roughness")
        dlg = MaterialRenderDialog("Roble", "matte", {"coat": 0.8}, "matte")
        assert dlg.advanced.header.isChecked()
        assert not dlg.advanced.body.isHidden()
        # Opened for this material only: the next one is folded again.
        assert QSettings().value(key) is None
        assert not dlg._rows["coat_roughness"][1].isHidden()
        dlg.set_value("coat", 0.0)
        assert dlg._rows["coat_roughness"][1].isHidden()
        # Opened by the user, it stays open.
        dlg = MaterialRenderDialog("Roble", "matte", None, "matte")
        dlg.advanced.set_open(True)
        dlg = MaterialRenderDialog("Cal", "matte", None, "matte")
        assert dlg.advanced.header.isChecked()
    finally:
        QSettings().remove(key)


def test_a_value_back_at_the_finish_is_not_kept():
    from views.material_render_dialog import MaterialRenderDialog
    dlg = MaterialRenderDialog("Acero", "metal", {"roughness": 0.5}, "metal")
    assert dlg.render() == {"roughness": 0.5}
    dlg.set_value("roughness", 0.28)
    assert dlg.render() is None


def test_the_menu_opens_the_editor_and_marks_the_swatch(monkeypatch,
                                                        tmp_path):
    """Right-click a named swatch ▸ «Material for the render…»: the result
    lands through the undo history and the swatch wears a dot."""
    import PySide6.QtWidgets as qtw
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from views.main_window import MainWindow
    from views.tray import MaterialsPanel
    seen = []

    class NoExecMenu(qtw.QMenu):
        """A real menu whose ``exec`` does not wait for a mouse."""

        def exec(self, *args, **kwargs):     # noqa: A003 - Qt's name
            seen.append(self)

    # The panel imports QMenu where it builds the menu.
    monkeypatch.setattr(qtw, "QMenu", NoExecMenu)
    win = MainWindow()
    try:
        scene = win.viewport.scene
        f = scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0),
                                 V(0, 1, 0)])
        f.attrs.update({"color": (0.9, 0.85, 0.8), "mat": "Travertino"})
        scene.materials["Travertino"] = Material(
            "Travertino", color=(0.9, 0.85, 0.8))
        panel = win.findChild(MaterialsPanel)
        panel.refresh_in_model()
        plain_icon = panel._in_model_grid.itemAt(0).widget().icon() \
            .pixmap(16, 16).toImage()
        panel._swatch_menu(panel, "Travertino", color=(0.9, 0.85, 0.8))
        texts = [a.text() for a in seen[-1].actions()]
        assert "Material for the render…" in texts

        def accept(dlg):
            dlg.set_value("roughness", 0.3)
            dlg.set_value("emission", 5.0)
            return True
        monkeypatch.setattr(panel, "_run_render_dialog", accept)
        assert panel._edit_render("Travertino")
        mat = scene.materials["Travertino"]
        assert mat.render == {"roughness": 0.3, "emission": 5.0}
        dotted = panel._in_model_grid.itemAt(0).widget().icon() \
            .pixmap(16, 16).toImage()
        assert dotted != plain_icon
        # The finish's submenu says it is adjusted.
        panel._swatch_menu(panel, "Travertino", color=(0.9, 0.85, 0.8))
        sub = next(a.menu() for a in seen[-1].actions() if a.menu())
        checked = next(a.text() for a in sub.actions() if a.isChecked())
        assert checked.endswith("(custom)")
        win.viewport.history.undo()
        assert mat.render is None
        # Cancelled: nothing happens.
        monkeypatch.setattr(panel, "_run_render_dialog", lambda dlg: False)
        assert not panel._edit_render("Travertino")
        assert mat.render is None
        # Accepted or cancelled, the dialog (and its previews) goes away
        # once read: each one stayed under the panel until the app closed.
        from PySide6.QtCore import QCoreApplication, QEvent
        from views.material_render_dialog import MaterialRenderDialog
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not panel.findChildren(MaterialRenderDialog)
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_materials_that_look_the_same_have_a_swatch_each(monkeypatch,
                                                         tmp_path):
    """A white wall and a white lamp: each is picked and adjusted on its
    own. A paint with no name does not add a third white swatch."""
    from PySide6.QtGui import QColor, QImage
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: [tmp_path])
    from views.main_window import MainWindow
    from views.tray import MaterialsPanel
    picture = tmp_path / "tabla.png"
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(150, 110, 70))
    assert img.save(str(picture))
    tex = {"path": str(picture), "sw": 1.0, "sh": 1.0}
    white = (1.0, 1.0, 1.0)
    win = MainWindow()
    try:
        scene = win.viewport.scene
        looks = [{"color": white}, {"color": white, "mat": "Pared"},
                 {"color": white, "mat": "Lampara"},
                 {"texture": dict(tex), "mat": "Roble"},
                 {"texture": dict(tex), "mat": "Roble viejo"}]
        for i, attrs in enumerate(looks):
            x = 2.0 * i
            f = scene.mesh.add_face([V(x, 0, 0), V(x + 1, 0, 0),
                                     V(x + 1, 1, 0), V(x, 1, 0)])
            f.attrs.update(attrs)
        for name in ("Pared", "Lampara"):
            scene.materials[name] = Material(name, color=white)
        for name in ("Roble", "Roble viejo"):
            scene.materials[name] = Material(name, texture=dict(tex))
        panel = win.findChild(MaterialsPanel)

        def swatches():
            panel.refresh_in_model()
            grid = panel._in_model_grid
            return {b.toolTip(): b.icon().pixmap(16, 16).toImage()
                    for b in (grid.itemAt(i).widget()
                              for i in range(grid.count()))}
        before = swatches()
        assert panel._in_model_grid.count() == 4
        assert sorted(before) == ["Lampara", "Pared", "Roble", "Roble viejo"]
        # Only the adjusted one wears the dot; undoing takes it away.
        for name in ("Lampara", "Roble viejo"):
            win.viewport.history.execute(SetMaterialRenderCommand(
                name, scene.materials[name].finish, {"emission": 5.0}))
            after = swatches()
            assert [n for n in before if after[n] != before[n]] == [name]
            win.viewport.history.undo()
            assert swatches() == before
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()
