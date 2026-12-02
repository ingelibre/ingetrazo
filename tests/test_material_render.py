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
    assert set(table) == set(fin.FINISHES)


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


class _Tree:
    def __init__(self, bsdf):
        self.nodes = _Nodes(self, [bsdf])
        self.links = types.SimpleNamespace(new=self._link)

    def _link(self, out, inp):
        owner = next(n for n in self.nodes if out in n.outputs.values())
        inp.links.append(types.SimpleNamespace(from_node=owner))


class _Nodes(list):
    def __init__(self, tree, items):
        super().__init__(items)

    def new(self, kind):
        node = _Node({"ShaderNodeBump": "BUMP",
                      "ShaderNodeTexCoord": "TEX_COORD"}.get(kind,
                                                             "TEX_NOISE"),
                     ("Strength", "Distance", "Height", "Scale", "Detail",
                      "Vector"))
        self.append(node)
        return node


class _Mat(dict):
    def __init__(self, extras):
        super().__init__(extras)
        self.bsdf = _Node("BSDF_PRINCIPLED", (
            "Roughness", "Metallic", "IOR", "Transmission Weight", "Alpha",
            "Specular IOR Level", "Coat Weight", "Coat Roughness",
            "Emission Color", "Emission Strength", "Normal"))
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


# ---- the dialog and the menu -------------------------------------------------------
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
    assert not dlg._rows["ior"][1].isEnabled()
    dlg.set_value("transmission", 0.5)
    assert dlg._rows["ior"][1].isEnabled()
    # Another finish keeps what was adjusted; the rest follows the finish.
    dlg.finish_box.setCurrentIndex(dlg.finish_box.findData("metal"))
    assert dlg.finish() == "metal"
    assert dlg._values["metallic"] == 1.0
    assert dlg.render() == {"roughness": pytest.approx(0.23),
                            "transmission": 0.5}
    dlg.reset()
    assert dlg.render() is None
    assert dlg._values["roughness"] == 0.28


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
