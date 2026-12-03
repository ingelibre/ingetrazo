# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The ready-made finishes: a velvet, a window glass, a curtain… chosen by
what they look like in a gallery, each with the few sliders that make it. The
first six, and what «Automatic» guesses, render as they always did."""
from __future__ import annotations

import ast
import json
import struct
import subprocess
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QImage, QVector3D as V
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu

if QApplication.instance() is None:
    QApplication([])

from core import finish as fin  # noqa: E402
from core import render_blender as rb  # noqa: E402
from core.materials import Material  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz, usd  # noqa: E402
from formats.gltf import save_glb  # noqa: E402
from views.material_preview import SAMPLES, ball, thumbnail  # noqa: E402
from views.material_render_dialog import (_NEEDS, _ROWS,  # noqa: E402
                                          MaterialRenderDialog)
from views.popup_room import keep_inside  # noqa: E402

SCRIPT = (Path(__file__).resolve().parents[1]
          / "resources" / "blender" / "render_scene.py")
NEW = [f for f in fin.FINISHES if f not in fin.GUESSED]


# ---- the table ------------------------------------------------------------------
def test_every_finish_is_complete():
    assert len(fin.FINISHES) == len(set(fin.FINISHES)) == 18
    for table in (fin.LABELS, fin.HINTS, fin.BASE, fin.MAIN, SAMPLES):
        assert set(fin.FINISHES) <= set(table)
    for finish, values in fin.BASE.items():
        assert set(values) == set(fin.CHANNELS), finish
        assert fin.clean(values) == values, finish        # inside its range
        assert all(k in fin.CHANNELS and k not in _NEEDS
                   for k in fin.MAIN[finish]), finish


def test_automatic_guesses_only_what_it_always_did():
    for name in ("Terciopelo rojo", "Velvet", "Espejo", "Cortina", "Cuero",
                 "Window glass", "Leaves", "Neon", "Acero cepillado", "x"):
        assert fin.guess(name) in fin.GUESSED
    assert fin.resolve("velvet", "Vidrio") == "velvet"
    assert fin.told("gloss") == fin.told("glass") == set()
    assert fin.told("gloss", {"coat": 1.0}) == {"coat"}
    assert "sheen" in fin.told("velvet")


def test_the_blender_script_has_the_same_new_finishes():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    tables = {getattr(node.targets[0], "id", ""): node.value
              for node in tree.body if isinstance(node, ast.Assign)}
    more = ast.literal_eval(tables["MORE_FINISHES"])
    assert set(more) == set(NEW)
    for finish, values in more.items():
        assert values == {k: fin.BASE[finish][k] for k in values}, finish
        assert set(fin._MORE[finish]) - {"specular"} <= set(values), finish
    assert ast.literal_eval(tables["FINE_GRAIN"]) == fin.FINE_GRAIN
    assert ast.literal_eval(tables["GRAIN_SCALE"]) == fin.GRAIN
    assert ast.literal_eval(tables["MAPPED"]) == fin.MAPPED


# ---- the document and the files ----------------------------------------------------
def _scene(**looks):
    """One square per material: ``name=(finish, colour or path, render)``."""
    scene = Scene()
    for i, (name, (finish, look, render)) in enumerate(looks.items()):
        mat = (Material(name, texture={"path": look, "sw": 1.0, "sh": 1.0})
               if isinstance(look, str) else Material(name, color=look))
        mat.finish, mat.render = finish, render
        scene.materials[name] = mat
        f = scene.mesh.add_face([V(i * 2, 0, 0), V(i * 2 + 1, 0, 0),
                                 V(i * 2 + 1, 0, 1), V(i * 2, 0, 1)])
        f.attrs.update(mat.face_attrs())
    return scene


def _glb(scene, path):
    save_glb(scene, path)
    data = path.read_bytes()
    n = struct.unpack_from("<I", data, 12)[0]
    js = json.loads(data[20:20 + n])
    return js, {m["name"]: m for m in js["materials"]}


@pytest.fixture
def picture(tmp_path):
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(40, 120, 200))
    path = str(tmp_path / "pantalla.png")
    assert img.save(path)
    return path


def test_they_are_saved_with_the_document(tmp_path):
    scene = _scene(Sofa=("velvet", (0.5, 0.1, 0.2), {"sheen": 0.4}),
                   Vidrio=("window", (0.9, 1, 1), {"thin": 0.0}))
    igz.save_scene(scene, tmp_path / "doc.igz")
    again = Scene()
    igz.load_into(again, tmp_path / "doc.igz")
    assert again.materials["Sofa"].finish == "velvet"
    assert again.materials["Sofa"].render == {"sheen": 0.4}
    assert again.materials["Vidrio"].render == {"thin": 0.0}


def test_the_glb_says_them_to_every_program(tmp_path, picture):
    js, mats = _glb(_scene(
        Sofa=("velvet", (0.5, 0.1, 0.2), None),
        Roble=("varnished", (0.6, 0.4, 0.2), None),
        Ventana=("window", (0.9, 1.0, 1.0), None),
        Neon=("glow", (1.0, 0.1, 0.4), None),
        Tele=("glow", picture, None),
        Bombilla=("glow", (1.0, 1.0, 1.0),
                  {"own_light": 0.0, "emission_k": 2700.0}),
        Azulejo=("gloss", (0.9, 0.9, 0.9), None)), tmp_path / "m.glb")
    assert mats["Sofa"]["extras"] == {"ingetrazo_finish": "velvet"}
    assert mats["Sofa"]["extensions"]["KHR_materials_sheen"] == {
        "sheenColorFactor": [1.0] * 3, "sheenRoughnessFactor": 0.3}
    assert mats["Roble"]["extensions"]["KHR_materials_clearcoat"] == {
        "clearcoatFactor": 0.9, "clearcoatRoughnessFactor": 0.04}
    # Without a volume, glTF's transmission IS a thin sheet.
    assert mats["Ventana"]["extensions"]["KHR_materials_transmission"] == {
        "transmissionFactor": 1.0}
    assert mats["Neon"]["emissiveFactor"] == [1.0, 0.1, 0.4]
    assert mats["Tele"]["emissiveFactor"] == [1.0, 1.0, 1.0]
    assert mats["Tele"]["emissiveTexture"] == \
        mats["Tele"]["pbrMetallicRoughness"]["baseColorTexture"]
    lamp = mats["Bombilla"]
    assert lamp["emissiveFactor"] == list(fin.kelvin_rgb(2700))
    assert lamp["extras"]["ingetrazo_render"]["emission_rgb"] == \
        list(fin.kelvin_rgb(2700))
    assert "extensions" not in mats["Azulejo"]
    assert "KHR_materials_sheen" in js["extensionsUsed"]


def test_the_usd_says_what_it_can(picture):
    text, _images = usd.build_layer(_scene(
        Roble=("varnished", (0.6, 0.4, 0.2), None),
        Neon=("glow", (1.0, 0.25, 0.5), None),
        Tele=("glow", picture, None)), "textures")
    assert "float inputs:clearcoat = 0.9" in text
    assert "color3f inputs:emissiveColor = (2, 0.5, 1)" in text
    assert text.count("inputs:emissiveColor.connect = ") == 1


# ---- the preview ---------------------------------------------------------------------
def _ball(finish, render=None):
    return ball(64, fin.effective(finish, render), (0.7, 0.5, 0.3)).astype(int)


@pytest.mark.parametrize("finish, render", [
    ("satin", {"sheen": 1.0}), ("velvet", {"sheen_roughness": 1.0}),
    ("satin", {"translucency": 1.0}), ("metal", {"brushed": 1.0}),
    ("glass", {"thin": 1.0}), ("glow", {"own_light": 0.0})])
def test_every_new_channel_shows_on_the_ball(finish, render):
    assert abs(_ball(finish) - _ball(finish, render)).max() > 10


def test_no_two_finishes_look_the_same_in_the_gallery():
    import numpy as np
    seen = {f: ball(48, fin.effective(f), (0.7, 0.5, 0.3),
                    ripples=f == "water").astype(int) for f in fin.FINISHES}
    for i, one in enumerate(fin.FINISHES):
        for two in fin.FINISHES[i + 1:]:
            assert np.abs(seen[one] - seen[two]).max() > 8, (one, two)
    image = thumbnail("velvet", 40)
    assert (image.width(), image.height()) == (40, 40)
    assert thumbnail("velvet", 40) is image                  # drawn once


# ---- the dialog --------------------------------------------------------------------------
@pytest.fixture
def folded():
    QSettings().remove("material_render/advanced")
    yield
    QSettings().remove("material_render/advanced")


def _in_sight(dlg):
    return {k for k, (slider, *_rest) in dlg._rows.items()
            if not slider.isHidden()
            and not dlg.advanced.body.isAncestorOf(slider)}


def test_each_finish_shows_its_own_sliders(folded):
    dlg = MaterialRenderDialog("Sofá", "velvet", None, "matte")
    assert _in_sight(dlg) == {"roughness", "bump", "sheen", "sheen_roughness"}
    assert not dlg.advanced.header.isChecked()
    for finish in fin.FINISHES:
        dlg.finish_box.setCurrentIndex(dlg.finish_box.findData(finish))
        assert set(fin.MAIN[finish]) <= _in_sight(dlg), finish
        # Nothing is lost: what is not in sight is under «Advanced».
        for key, *_ in _ROWS:
            slider = dlg._rows[key][0]
            main = _NEEDS.get(key, key) in fin.MAIN[finish]
            assert dlg.advanced.body.isAncestorOf(slider) is not main, key
        assert dlg.render() is None and dlg.finish() == finish


def test_a_switch_shows_under_its_slider_and_is_kept(folded):
    dlg = MaterialRenderDialog("Vidrio", "window", None, "glass")
    thin, own = dlg._switches["thin"], dlg._switches["own_light"]
    assert thin.isChecked() and not thin.isHidden()
    assert own.isHidden()                                     # it has no light
    thin.click()
    assert dlg.render() == {"thin": 0.0}
    dlg.reset()
    assert thin.isChecked() and dlg.render() is None
    dlg.set_value("transmission", 0.0)
    assert thin.isHidden()
    # Its own colour leaves no other to choose.
    dlg = MaterialRenderDialog("Neón", "glow", None, "matte")
    assert dlg._rows["emission_k"][0].isHidden()
    dlg._switches["own_light"].click()
    assert not dlg._rows["emission_k"][0].isHidden()
    assert dlg.render() == {"own_light": 0.0}


def test_what_was_adjusted_is_said_by_the_folded_bar(folded):
    from core.i18n import tr
    dlg = MaterialRenderDialog("Sofá", "velvet", {"coat": 0.5}, "matte")
    assert dlg.advanced.header.isChecked()             # it is in there
    assert dlg.advanced.summary.whole() == tr("Varnish")
    # A varnished one has it in sight.
    dlg.finish_box.setCurrentIndex(dlg.finish_box.findData("varnished"))
    assert dlg.advanced.summary.whole() == ""
    assert dlg.render() == {"coat": 0.5}


def test_the_gallery_takes_the_place_of_the_sliders(folded):
    dlg = MaterialRenderDialog("Sofá", None, None, "satin")
    dlg.show()
    try:
        box, gallery = dlg.finish_box, dlg.gallery
        size = dlg.size()
        assert gallery.isHidden() and dlg._scroll.isVisible()
        QTest.mouseClick(box, Qt.LeftButton)
        assert gallery.isVisible() and not dlg._scroll.isVisible()
        assert gallery.window() is dlg and dlg.width() == size.width()
        assert dlg.preview.isVisible() and gallery.auto.isChecked()
        assert set(gallery.samples) == set(fin.FINISHES)
        assert all(s.toolTip() for s in gallery.samples.values())
        # It stays, to try several on the ball.
        ball = dlg.preview.image().copy()
        for _twice in range(2):
            QTest.mouseClick(gallery.samples["leather"], Qt.LeftButton)
            assert gallery.isVisible() and dlg.finish() == "leather"
            assert gallery.samples["leather"].isChecked()
            assert not gallery.auto.isChecked()
        assert dlg.preview.image() != ball
        gallery.auto.click()
        assert dlg.finish() is None
        # The same button puts it away, and so does the cross.
        QTest.mouseClick(box, Qt.LeftButton)
        assert gallery.isHidden() and dlg._scroll.isVisible()
        assert dlg.size() == size
        QTest.mouseClick(box, Qt.LeftButton)
        QTest.mouseClick(gallery.cross, Qt.LeftButton)
        assert gallery.isHidden() and dlg._scroll.isVisible()
        assert dlg.isVisible() and dlg.size() == size
    finally:
        dlg.close()


def test_the_gallery_goes_with_the_keyboard(folded):
    dlg = MaterialRenderDialog("Sofá", "metal", None, "satin")
    dlg.show()
    try:
        gallery = dlg.gallery
        dlg.finish_box.showPopup()
        spot = gallery.samples["metal"]
        assert dlg.focusWidget() is spot
        for key, then in ((Qt.Key_Right, "brushed"), (Qt.Key_Up, "satin"),
                          (Qt.Key_Left, "matte"), (Qt.Key_Left, "matte")):
            QTest.keyClick(spot, key)
            spot = dlg.focusWidget()
            assert spot is gallery.samples[then]
        QTest.keyClick(spot, Qt.Key_Return)
        assert gallery.isHidden() and dlg.finish() == "matte"
        assert dlg.focusWidget() is dlg.finish_box
        # Escape puts the gallery away, not the window.
        dlg.finish_box.showPopup()
        QTest.keyClick(dlg.focusWidget(), Qt.Key_Escape)
        assert gallery.isHidden() and dlg.isVisible()
        assert dlg.finish() == "matte"
        QTest.keyClick(dlg.focusWidget(), Qt.Key_Escape)
        assert not dlg.isVisible()
    finally:
        dlg.close()


def test_a_name_is_not_broken_in_the_middle_of_a_word():
    from views.material_widgets import _Sample
    for text, whole in (("Pintura metalizada", True), ("W" * 30, False)):
        one = _Sample(text, "metal")
        flags, high = one._flow(one.WIDE)
        assert bool(flags & int(Qt.TextWordWrap)) is whole
        assert high > 1.5 * one.fontMetrics().height()       # two lines


# ---- where they open ------------------------------------------------------------------
@pytest.fixture
def program():
    """A window with its bottom bar, not filling the screen."""
    win = QMainWindow()
    win.statusBar().showMessage("Type the length")
    area = win.screen().availableGeometry()
    win.setGeometry(area.left() + 40, area.top() + 30,
                    area.width() - 80, area.height() - 90)
    win.show()
    QTest.qWait(50)
    yield win
    win.close()


def _free(win):
    """The window above its bottom bar, in global coordinates."""
    top = win.mapToGlobal(QPoint(0, 0))
    bar = win.statusBar().mapToGlobal(QPoint(0, 0))
    return QRect(top, QSize(win.width(), bar.y() - top.y()))


def test_the_window_grows_away_from_the_bottom_bar(folded, program):
    dlg = MaterialRenderDialog("Sofá", None, None, "satin", program)
    dlg.show()
    try:
        free = _free(program)
        dlg.move(free.left(), free.bottom() - dlg.height() - 10)
        low = dlg.height()
        dlg.finish_box.showPopup()
        QTest.qWait(50)
        assert dlg.height() > low
        assert not dlg.gallery._scroll.verticalScrollBar().isVisible()
        assert dlg.frameGeometry().bottom() <= free.bottom() + 2
    finally:
        dlg.close()


def test_in_a_small_program_window_the_finishes_scroll(folded, program):
    program.resize(program.width(), 540)
    QTest.qWait(50)
    dlg = MaterialRenderDialog("Sofá", None, None, "satin", program)
    dlg.show()
    try:
        free = _free(program)
        dlg.move(free.left(), free.top() + 60)
        low = dlg.height()
        dlg.finish_box.showPopup()
        QTest.qWait(50)
        assert low < dlg.height()
        assert free.top() - 2 <= dlg.frameGeometry().top()
        assert dlg.frameGeometry().bottom() <= free.bottom() + 2
        assert dlg.gallery._scroll.verticalScrollBar().isVisible()
        QTest.mouseClick(dlg.gallery.cross, Qt.LeftButton)
        assert dlg.height() == low
    finally:
        dlg.close()


def test_a_menu_and_its_submenu_stay_in_the_program(program):
    free = _free(program)
    menu = QMenu(program)
    keep_inside(menu, program)
    for i in range(3):
        menu.addAction(f"Action {i}")
    sub = menu.addMenu("Finish for the render")
    keep_inside(sub, program, menu)
    for i in range(12):
        sub.addAction(f"Finish {i}")
    try:
        menu.popup(free.bottomRight() - QPoint(5, 5))
        assert free.contains(QRect(menu.pos(), menu.size()))
        # Over the pointer, so that no action is under it.
        assert menu.y() + menu.height() <= free.bottom() - 5 + 2
        menu.setActiveAction(sub.menuAction())       # it opens, as by hand
        assert sub.isVisible()
        assert free.contains(QRect(sub.pos(), sub.size()))
        assert not sub.geometry().intersects(menu.geometry())
    finally:
        sub.close()
        menu.close()


# ---- in Blender itself ------------------------------------------------------------------
_PROBE = '''
import json, sys
src = open(sys.argv[-2], encoding="utf-8").read().rstrip()[:-len("main()")]
exec(compile(src, "render_scene", "exec"))
bpy.ops.wm.read_factory_settings(use_empty=True)
engine = sys.argv[-1]
out = {}
for job in json.loads(%r):
    mat = bpy.data.materials.new(job["finish"])
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    for k, v in job["extras"].items():
        mat[k] = v
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (1.0, 0.1, 0.4, 1.0)
    bsdf.inputs["Alpha"].default_value = job.get("alpha", 1.0)
apply_finishes(engine)
for mat in bpy.data.materials:
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    def value(name):
        v = bsdf.inputs[name].default_value
        return list(v) if hasattr(v, "__len__") else v
    end = next(n for n in mat.node_tree.nodes if n.type == "OUTPUT_MATERIAL")
    out[mat.name] = {
        "kinds": sorted({n.type for n in mat.node_tree.nodes}),
        "surface": end.inputs["Surface"].links[0].from_node.type,
        **{k: value(k) for k in (
            "Roughness", "Metallic", "Transmission Weight", "Sheen Weight",
            "Sheen Roughness", "Coat Weight", "Emission Strength",
            "Emission Color", "Anisotropic")}}
print("PROBE " + json.dumps(out), flush=True)
'''


@pytest.mark.parametrize("engine", ["cycles", "eevee"])
def test_blender_builds_them(tmp_path, engine):
    blender = rb.find_blender()
    if not blender:
        pytest.skip("Blender is not installed")
    jobs = [{"finish": f, "extras": {"ingetrazo_finish": f}} for f in NEW]
    jobs += [
        {"finish": "lamp", "extras": {
            "ingetrazo_finish": "glow", "ingetrazo_render": {
                "own_light": 0.0, "emission_rgb": [1.0, 0.5, 0.2]}}},
        {"finish": "block", "extras": {
            "ingetrazo_finish": "window",
            "ingetrazo_render": {"thin": 0.0}}},
        {"finish": "cut", "alpha": 0.5,
         "extras": {"ingetrazo_finish": "leaves"}},
        {"finish": "pane", "extras": {
            "ingetrazo_finish": "glass",
            "ingetrazo_render": {"thin": 1.0}}}]
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE % json.dumps(jobs), encoding="utf-8")
    run = subprocess.run(
        [*blender.command, "-b", "--factory-startup", "--python-exit-code", "3",
         "--python", str(probe), "--", str(SCRIPT), engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=rb.clean_env(), timeout=180)
    line = next((ln for ln in run.stdout.splitlines()
                 if ln.startswith("PROBE ")), None)
    assert line, run.stdout[-2000:] + run.stderr[-2000:]
    got = json.loads(line[6:])
    near = pytest.approx
    assert got["velvet"]["Sheen Weight"] == near(1.0)
    assert got["velvet"]["Sheen Roughness"] == near(0.3)
    assert got["varnished"]["Coat Weight"] == near(0.9)
    assert got["mirror"]["Metallic"] == 1.0
    assert got["mirror"]["Roughness"] == 0.0
    assert got["frosted"]["Transmission Weight"] == 1.0
    assert "BUMP" in got["leather"]["kinds"]
    assert got["brushed"]["Anisotropic"] == near(0.8)
    assert "BUMP" in got["brushed"]["kinds"]
    # A neon shines in its own colour, a lamp in the light's.
    assert got["glow"]["Emission Color"] == near([1.0, 0.1, 0.4, 1.0])
    assert got["glow"]["Emission Strength"] == near(2.0)
    assert got["lamp"]["Emission Color"] == near([1.0, 0.5, 0.2, 1.0])
    assert got["lamp"]["Emission Strength"] == near(2.0)
    # A window lets the light straight through; a block bends it.
    for name in ("window", "pane"):
        assert got[name]["surface"] == "MIX_SHADER"
        assert {"BSDF_TRANSPARENT", "LIGHT_PATH"} <= set(got[name]["kinds"])
        assert got[name]["Transmission Weight"] == 0.0
    assert got["block"]["surface"] == "BSDF_PRINCIPLED"
    assert got["block"]["Transmission Weight"] == 1.0
    assert "BSDF_TRANSLUCENT" in got["curtain"]["kinds"]
    assert "BSDF_TRANSPARENT" not in got["leaves"]["kinds"]
    assert "BSDF_TRANSPARENT" in got["cut"]["kinds"]        # its holes
