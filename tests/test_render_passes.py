# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender ▸ Passes: the pictures to retouch the image with
(material and object colours, depth, light…), each asked for by itself and
none unless asked. Where this machine has Blender, both engines make them."""
from __future__ import annotations

import importlib.util
import json
import struct
import subprocess
import zlib

import numpy as np
import pytest
from PySide6.QtCore import QRect, QSettings
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QResizeEvent, QVector3D as V
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

if QApplication.instance() is None:
    QApplication([])

from core import i18n, render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.group import Group  # noqa: E402
from core.i18n import available_languages  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "render_passes", rb.render_script().with_name("render_passes.py"))
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)
_spec = importlib.util.spec_from_file_location(
    "_render_plugin", rb.render_script().parents[2] / "plugins"
    / "render_blender.py")
plugin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugin)


def _box(mesh, at=(0, 0, 0), size=2.0, **attrs):
    x, y, z = at
    p = [V(x + i * size, y + j * size, z + k * size)
         for k in (0, 1) for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
    for loop in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        mesh.add_face([p[i] for i in loop]).attrs.update(attrs)


def _group(name, at=(0, 0, 0), children=(), **attrs):
    mesh = Mesh()
    if attrs:
        _box(mesh, at, **attrs)
    g = Group(mesh)
    g.name = name
    g.children = list(children)
    return g


RED = {"color": (0.8, 0.1, 0.1), "mat": "Brick"}
BLUE = {"color": (0.1, 0.1, 0.8), "mat": "Tile"}
GLASS = {"color": (0.6, 0.8, 0.9), "mat": "Pane", "opacity": 0.3}


def _scene():
    """A red box and a blue one side by side, and a pane in front of a red
    one: three materials, four objects."""
    scene = Scene()
    scene.groups += [_group("Left", (0, 0, 0), **RED),
                     _group("Middle", (4, 0, 0), **BLUE),
                     _group("Right", (8, 0, 0), **RED),
                     _group("Window", (8.5, -1.5, 0.5), size=1.0, **GLASS)]
    return scene


def _camera(scene):
    """Level, looking north (+Y) at the boxes' south faces."""
    cam = OrbitCamera()
    cam.set_aspect(240, 120)
    cam.fit_to(*scene.bounds())
    cam.target = V(5, 0, 1)
    cam.yaw, cam.pitch, cam.distance = -np.pi / 2, 0.0, 12.0
    d = cam.target - cam.eye()
    assert d.y() > 11.9
    return cam


def _glb(path):
    data = path.read_bytes()
    n = int.from_bytes(data[12:16], "little")
    return json.loads(data[20:20 + n])


def _job(tmp_path, scene=None, **kw):
    scene = scene or _scene()
    return json.loads(rb.write_job(scene, _camera(scene), tmp_path, **kw)
                      .read_text(encoding="utf-8"))


# ---- The job -----------------------------------------------------------------

def test_without_passes_the_job_and_the_model_are_as_always(tmp_path):
    job = _job(tmp_path)
    assert "passes" not in job
    gltf = _glb(tmp_path / "model.glb")
    assert [n["name"] for n in gltf["nodes"]] == ["IngeTrazo"]
    assert "ingetrazo_material" not in json.dumps(gltf["materials"])


def test_the_job_names_each_pass_and_its_file(tmp_path):
    job = _job(tmp_path, engine="cycles",
               passes=["indirect", "depth", "nonsense"])
    assert job["passes"]["wanted"] == ["depth", "indirect"]
    assert job["passes"]["png"]["depth"] == str(tmp_path / "render-depth.png")
    # Depth needs no objects: the model goes in one piece.
    assert len(_glb(tmp_path / "model.glb")["nodes"]) == 1


def test_eevee_does_not_split_direct_from_indirect(tmp_path):
    job = _job(tmp_path, engine="eevee", passes=rb.PASSES)
    assert set(rb.PASSES) - set(job["passes"]["wanted"]) == {"direct",
                                                             "indirect"}


def test_sync_with_the_view_makes_no_passes(tmp_path):
    assert "passes" not in _job(tmp_path, serve=True, passes=rb.PASSES)


def test_the_script_s_second_file_travels_with_the_job(tmp_path):
    rb.command(rb.BlenderFound(["blender"], "x"), tmp_path / "job.json")
    assert ((tmp_path / "render_passes.py").read_bytes()
            == rb.render_script().with_name("render_passes.py").read_bytes())


def test_the_model_goes_object_by_object(tmp_path):
    scene = _scene()
    _box(scene.mesh, (0, 8, 0), color=(0.5, 0.5, 0.5))
    _job(tmp_path, scene, passes=["object_id"])
    gltf = _glb(tmp_path / "model.glb")
    names = [n["name"] for n in gltf["nodes"]]
    assert names[1:] == ["Left", "Middle", "Right", "Window"]
    order = [n["extras"]["ingetrazo_object"] for n in gltf["nodes"]]
    assert order == sorted(set(order))
    assert {m["extras"]["ingetrazo_material"]
            for m in gltf["materials"]} >= {"Brick", "Tile", "Pane"}


def test_what_is_inside_a_group_belongs_to_it(tmp_path):
    scene = Scene()
    drawers = [_group(f"Drawer {i}", (0, 0, 3 * i), **BLUE) for i in range(3)]
    scene.groups += [_group("Chest", (4, 0, 0), drawers, **RED),
                     _group("Lamp", (8, 0, 0), **BLUE)]
    _job(tmp_path, scene, passes=["cryptomatte"])
    assert [n["name"] for n in _glb(tmp_path / "model.glb")["nodes"]] == [
        "Chest", "Lamp"]


def test_a_single_group_around_everything_is_opened(tmp_path):
    """Its pieces are the objects, where the group and their own transforms
    put them and in the paint they show."""
    a, b = _group("A", **RED), _group("B", color=(0.96, 0.95, 0.925))
    for mesh_face in b.mesh.faces:
        mesh_face.attrs.clear()                       # unpainted
    for g, x in ((a, 1.0), (b, 5.0)):
        g.xform = QMatrix4x4()
        g.xform.translate(x, 0, 0)
    house = _group("House", children=[a, b])
    house.material = dict(BLUE)
    house.xform = QMatrix4x4()
    house.xform.translate(0, 0, 10)
    scene = Scene()
    scene.groups.append(_group("Import", children=[house]))
    _job(tmp_path, scene, passes=["object_id"])
    gltf = _glb(tmp_path / "model.glb")
    assert [n["name"] for n in gltf["nodes"]] == ["A", "B"]
    lows, mats = [], []
    for mesh in gltf["meshes"]:
        prim, = mesh["primitives"]
        lows.append(gltf["accessors"][prim["attributes"]["POSITION"]]["min"])
        mats.append(gltf["materials"][prim["material"]]["name"])
    assert [(round(x), round(y)) for x, y, _z in lows] == [(1, 10), (5, 10)]
    assert mats == ["Brick", "Tile"]


# ---- The numbers -------------------------------------------------------------

def _exr(parts, code, several):
    """A scanline EXR. ``parts``: ``[{channel: (dtype, array)}]``."""
    def attr(name, kind, body):
        return (name.encode() + b"\0" + kind.encode() + b"\0"
                + struct.pack("<i", len(body)) + body)

    def packed(raw):
        a = np.frombuffer(raw, np.uint8)
        a = np.concatenate([a[0::2], a[1::2]]).astype(int)
        d = a.copy()
        d[1:] = (a[1:] - a[:-1] + 128) & 255
        z = zlib.compress(d.astype(np.uint8).tobytes())
        return z if len(z) < len(raw) else raw

    h, w = next(iter(parts[0].values()))[1].shape
    lines = 16 if code == 3 else 1
    heads, bodies = b"", []
    for n, part in enumerate(parts):
        chans = sorted(part.items())
        kinds = {"<u4": 0, "<f2": 1, "<f4": 2}
        chlist = b"".join(c.encode() + b"\0" + struct.pack(
            "<iiii", kinds[t], 0, 1, 1) for c, (t, _a) in chans) + b"\0"
        heads += (attr("channels", "chlist", chlist)
                  + attr("compression", "compression", bytes([code]))
                  + attr("dataWindow", "box2i",
                         struct.pack("<4i", 0, 0, w - 1, h - 1)) + b"\0")
        for y in range(0, h, lines):
            raw = b"".join(a[r].astype(t).tobytes()
                           for r in range(y, min(y + lines, h))
                           for _c, (t, a) in chans)
            body = packed(raw) if code else raw
            bodies.append((struct.pack("<i", n) if several else b"")
                          + struct.pack("<ii", y, len(body)) + body)
    if several:
        heads += b"\0"
    start = 8 + len(heads) + 8 * len(bodies)
    table = b""
    for b in bodies:
        table += struct.pack("<Q", start)
        start += len(b)
    return (b"\x76\x2f\x31\x01" + struct.pack("<I", 2 | 0x1000 * several)
            + heads + table + b"".join(bodies))


@pytest.mark.parametrize("several", [False, True])
@pytest.mark.parametrize("code", [0, 2, 3])
def test_the_exr_is_read_back_exactly(tmp_path, code, several):
    rng = np.random.default_rng(1)
    noise = rng.random((37, 23)).astype(np.float32)
    ramp = np.arange(37 * 23).reshape(37, 23) / 64.0
    parts = [{"ViewLayer.Depth.Z": ("<f4", noise * 1e10),
              "ViewLayer.Combined.R": ("<f2", ramp)},
             {"ViewLayer.DiffDir.G": ("<f4", noise),
              "ViewLayer.IndexOB.X": ("<u4", np.full((37, 23), 7))}]
    if not several:
        parts = [{**parts[0], **parts[1]}]
    path = tmp_path / "x.exr"
    path.write_bytes(_exr(parts, code, several))
    got = rp.read_exr(path)
    assert np.array_equal(got["Depth"]["Z"], (noise * 1e10).astype("f4"))
    assert np.array_equal(got["Combined"]["R"], ramp.astype("f2"))
    assert np.array_equal(got["Diffuse Direct"]["G"], noise)   # Blender 4's
    assert (got["IndexOB"]["X"] == 7).all()


@pytest.mark.parametrize("bits", [8, 16])
def test_the_png_holds_the_numbers_given(tmp_path, bits):
    img = np.zeros((3, 5, 3))
    img[0, 0], img[2, 4] = (1, 0.5, 0), (0.25, 2.0, np.nan)
    rp.write_png(tmp_path / "x.png", img, bits)
    got = QImage(str(tmp_path / "x.png"))
    assert (got.width(), got.height()) == (5, 3)
    assert got.pixelColor(0, 0).getRgb()[:3] == (255, 128, 0)
    assert got.pixelColor(4, 2).getRgb()[:3] == (64, 255, 0)
    assert got.pixelColor(1, 1) == QColor(0, 0, 0)


def test_flat_colours_are_all_different_and_none_is_grey():
    colors = [rp.flat_color(i) for i in range(300)]
    as_bytes = {tuple(round(c * 255) for c in rgb) for rgb in colors}
    assert len(as_bytes) == 300
    assert all(max(c) - min(c) > 0.2 for c in colors)


def test_shadows_are_the_share_of_the_light_that_arrives():
    one = np.ones((1, 4, 3))
    full = one * [[[0.8], [0.8], [0.0], [0.0]]]
    lit = one * [[[0.8], [0.2], [0.0], [0.0]]]
    alpha = np.array([[1.0, 1.0, 1.0, 0.0]])     # the last one is the sky
    got = rp.shadow_picture(lit, full, alpha)[0, :, 0]
    assert got == pytest.approx([1.0, 0.25, 0.0, 1.0])


# ---- The Render tab ----------------------------------------------------------

@pytest.fixture
def panel(monkeypatch):
    from core import extensions
    from core.paths import app_root
    monkeypatch.setattr(extensions, "plugin_dirs",
                        lambda: [app_root() / "plugins"])
    monkeypatch.setattr(rb, "find_blender",
                        lambda saved=None: rb.BlenderFound(["/x/blender"],
                                                           "/x/blender"))
    for key in ("passes", "engine", "open_passes", "save_passes"):
        QSettings().remove("render/" + key)
    from views.main_window import MainWindow
    win = MainWindow()
    yield next(d.widget() for d in win._extension_docks
               if type(d.widget()).__name__ == "RenderPanel")
    win._saved_version = win.viewport.scene.version
    win.close()
    for key in ("passes", "engine", "open_passes", "save_passes"):
        QSettings().remove("render/" + key)


def _engine(panel, key):
    panel._engine.setCurrentIndex(panel._engine.findData(key))


def test_no_pass_is_on_until_it_is_chosen(panel):
    sec = panel._passes
    assert tuple(sec.boxes) and set(sec.boxes) == set(rb.PASSES)
    assert not any(b.isChecked() for b in sec.boxes.values())
    assert sec.wanted() == [] and not sec.header.isChecked()
    assert "(" not in sec.header.text()


def test_the_choice_is_counted_and_remembered(panel):
    sec = panel._passes
    sec.boxes["depth"].setChecked(True)
    sec.boxes["material_id"].setChecked(True)
    assert sec.wanted() == ["material_id", "depth"]
    assert sec.header.text().endswith("(2)")
    again = type(sec)()
    assert again.wanted() == ["material_id", "depth"]
    sec.none_btn.click()
    assert sec.wanted() == [] and type(sec)().wanted() == []


def test_what_eevee_cannot_make_is_greyed_and_not_forgotten(panel):
    sec = panel._passes
    _engine(panel, "cycles")
    sec.all_btn.click()
    assert sec.wanted() == list(rb.PASSES)
    _engine(panel, "eevee")
    assert not sec.boxes["indirect"].isEnabled()
    assert "indirect" not in sec.wanted() and len(sec.wanted()) == 10
    assert sec.header.text().endswith("(10)")
    _engine(panel, "cycles")
    assert sec.wanted() == list(rb.PASSES)


def _finish(panel, tmp_path, made, asked):
    for p in (tmp_path / "render.png",
              *(rb.pass_path(tmp_path, k) for k in made)):
        rp.write_png(p, np.full((4, 4, 3), 0.5))
    panel._work, panel._asked = tmp_path, asked
    panel._finished(0, None)
    return panel._viewer


def test_the_image_window_lists_the_passes_and_saves_the_one_shown(
        panel, tmp_path, monkeypatch):
    viewer = _finish(panel, tmp_path, ["depth", "cryptomatte"],
                     ["cryptomatte", "depth", "ao"])
    rb.passes_exr(tmp_path).write_bytes(b"exact")
    assert viewer.pass_box.count() == 3 and not viewer.pass_box.isHidden()
    assert "Ambient occlusion" in panel._status.text()     # the one missing
    asked = []

    def ask(_parent, _title, start, kind):
        asked.append(start)
        return str(tmp_path / f"saved-{len(asked)}"), kind
    monkeypatch.setattr(QFileDialog, "getSaveFileName", ask)
    panel._save_image()
    viewer.pass_box.setCurrentIndex(2)
    assert viewer.shown() == rb.pass_path(tmp_path, "depth")
    panel._save_image()
    viewer.pass_box.setCurrentIndex(1)
    panel._save_image()
    assert asked == ["render.png", "render-depth.png",
                     "render-cryptomatte.exr"]
    assert ((tmp_path / "saved-2").read_bytes()
            == rb.pass_path(tmp_path, "depth").read_bytes())
    assert (tmp_path / "saved-3").read_bytes() == b"exact"


def _save_as(monkeypatch, path):
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_a: (str(path), ""))


def test_the_passes_are_saved_with_the_image_when_asked(
        panel, tmp_path, monkeypatch):
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out.mkdir()
    viewer = _finish(panel, work, ["cryptomatte", "depth", "shadow"],
                     ["cryptomatte", "depth", "shadow"])
    rb.passes_exr(work).write_bytes(b"exact")
    rp.write_png(work / "render.png", np.zeros((4, 4, 3)))
    _save_as(monkeypatch, out / "house.v2.png")
    assert not viewer.with_passes.isHidden()
    assert not viewer.with_passes.isChecked()             # only when asked
    panel._save_image()
    assert [p.name for p in out.iterdir()] == ["house.v2.png"]
    viewer.with_passes.setChecked(True)
    viewer.pass_box.setCurrentIndex(2)       # whatever is on screen
    panel._save_image()
    assert sorted(p.name for p in out.iterdir()) == [
        "house.v2-depth.png", "house.v2-passes.exr", "house.v2-shadow.png",
        "house.v2.png"]
    assert ((out / "house.v2.png").read_bytes()
            == (work / "render.png").read_bytes())
    assert (out / "house.v2-passes.exr").read_bytes() == b"exact"
    assert viewer.info.text() == "4 files saved"      # whole, not cut off
    panel._open_viewer()                                  # remembered
    assert panel._viewer.with_passes.isChecked()


def test_passes_saved_before_are_not_replaced_without_asking(
        panel, tmp_path, monkeypatch):
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out.mkdir()
    viewer = _finish(panel, work, ["depth"], ["depth"])
    viewer.with_passes.setChecked(True)
    _save_as(monkeypatch, out / "house.png")
    (out / "house-depth.png").write_bytes(b"mine")
    asked = []

    def answer(button):
        def question(_parent, _title, text, *_a):
            asked.append(text)
            return button
        monkeypatch.setattr(QMessageBox, "question", question)
    answer(QMessageBox.No)
    panel._save_image()
    assert "house-depth.png" in asked[0]
    assert (out / "house-depth.png").read_bytes() == b"mine"
    assert not (out / "house.png").exists()
    answer(QMessageBox.Yes)
    panel._save_image()
    assert (out / "house-depth.png").read_bytes() != b"mine"
    assert (out / "house.png").exists()


def test_a_folder_that_takes_no_files_is_said(panel, tmp_path, monkeypatch):
    viewer = _finish(panel, tmp_path, ["depth"], ["depth"])
    viewer.with_passes.setChecked(True)
    _save_as(monkeypatch, tmp_path / "gone" / "house.png")
    said = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: said.append(a))
    panel._save_image()
    assert len(said) == 1


def test_a_synced_draft_drops_the_passes_of_the_last_image(panel, tmp_path):
    viewer = _finish(panel, tmp_path, ["depth"], ["depth"])
    viewer.pass_box.setCurrentIndex(1)
    draft = tmp_path / "sync-0001.png"
    rp.write_png(draft, np.zeros((4, 4, 3)))
    viewer.set_image(draft, "note")
    assert viewer.shown() == draft
    assert viewer.pass_box.count() == 1 and viewer.pass_box.isHidden()
    assert viewer.with_passes.isHidden()


def test_without_passes_the_window_is_as_always(panel, tmp_path):
    viewer = _finish(panel, tmp_path, [], [])
    assert viewer.pass_box.isHidden() and viewer.with_passes.isHidden()


@pytest.mark.parametrize("image", [(1920, 1551), (1920, 1080), (1080, 1920),
                                   (7680, 2000), (320, 200)])
@pytest.mark.parametrize("screen", [
    QRect(0, 0, 1536, 816), QRect(0, 0, 1280, 680), QRect(0, 0, 1024, 728),
    QRect(-1920, 40, 1920, 1040), QRect(0, 0, 3840, 2100)])
def test_the_image_window_is_all_on_the_screen_in_the_image_s_shape(
        image, screen):
    """It was always 1200 × 800: on a 1536 × 816 screen, title bar included,
    its buttons fell behind the taskbar."""
    rect = plugin.viewer_rect(image, screen, screen, 700,
                                           (20, 90))
    assert screen.contains(rect.adjusted(-8, -36, 8, 8))
    assert rect.width() <= max(0.72 * screen.width() + 1, 700)
    assert rect.height() <= 0.80 * screen.height() + 1
    if rect.width() > 700 and rect.height() > 360:       # nothing forced it
        shape = (rect.width() - 20) / (rect.height() - 90)
        assert shape == pytest.approx(image[0] / image[1], rel=0.02)


def test_a_main_window_at_the_edge_does_not_push_the_image_out():
    screen = QRect(0, 0, 1536, 816)
    rect = plugin.viewer_rect(
        (1920, 1080), screen, QRect(1300, 600, 900, 700), 700, (20, 90))
    assert screen.contains(rect.adjusted(-8, -36, 8, 8))


@pytest.mark.parametrize("lang", available_languages())
def test_its_buttons_fit_a_small_screen_in_every_language(tmp_path, lang):
    rp.write_png(tmp_path / "x.png", np.zeros((90, 160, 3)))
    i18n.set_language(lang)
    try:
        viewer = plugin.ImageViewer(
            tmp_path / "x.png", lambda: None, folder=lambda: None,
            sync=lambda _on: None, passes=[("x", tmp_path / "x.png")])
        assert viewer.minimumSizeHint().width() <= 1000
        viewer.deleteLater()
    finally:
        i18n.set_language("en")


def test_the_next_image_opens_where_the_user_left_the_last(panel, tmp_path):
    first = _finish(panel, tmp_path, ["depth"], ["depth"])
    assert first.geometry().size() == first._placed.size()
    first.setGeometry(60, 70, 820, 500)
    panel._open_viewer()
    assert panel._viewer is not first
    assert panel._viewer.geometry() == QRect(60, 70, 820, 500)


def test_the_image_stays_fitted_until_it_is_zoomed(panel, tmp_path):
    viewer = _finish(panel, tmp_path, [], [])
    rp.write_png(tmp_path / "big.png", np.zeros((300, 600, 3)))
    viewer.set_image(tmp_path / "big.png")
    QApplication.processEvents()
    scales = []
    for size in ((700, 400), (1000, 700)):
        viewer.resize(*size)
        QApplication.processEvents()
        scales.append(viewer.view.transform().m11())
    assert scales[1] > scales[0] * 1.2
    viewer.view.actual_size()
    viewer.resize(700, 400)
    QApplication.processEvents()
    assert viewer.view.transform().m11() == 1.0


def test_the_save_dialog_belongs_to_the_image_window(panel, tmp_path,
                                                     monkeypatch):
    viewer = _finish(panel, tmp_path, [], [])
    parents = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda parent, *_a: (parents.append(parent), ("", ""))[1])
    viewer.save_btn.click()
    assert parents == [viewer]


def test_the_section_fits_a_narrow_tray(panel):
    sec = panel._passes
    sec.set_open(True)
    grid = sec.boxes["ao"].parentWidget()
    for width, cols in ((150, 1), (900, 2), (150, 1)):
        grid.resize(width, 100)
        grid.resizeEvent(QResizeEvent(grid.size(), grid.size()))
        assert grid._cols == cols
    assert sec.body.minimumSizeHint().width() <= 220


# ---- A real Blender ----------------------------------------------------------

BLENDER = rb.find_blender()


def _pixels(path):
    img = QImage(str(path)).convertToFormat(QImage.Format_RGB888)
    h, w, step = img.height(), img.width(), img.bytesPerLine()
    return np.frombuffer(img.constBits(), np.uint8).reshape(h, step)[
        :, :w * 3].reshape(h, w, 3).astype(int)


def _colors(img):
    return {tuple(c) for c in img.reshape(-1, 3)}


@pytest.fixture(scope="module", params=["eevee", "cycles"])
def rendered(request, tmp_path_factory):
    if BLENDER is None:
        pytest.skip("no Blender on this machine")
    work = tmp_path_factory.mktemp(request.param)
    scene = _scene()
    real, rb.sun_toward = rb.sun_toward, lambda _s: (0.5, -0.6, 0.62)
    try:
        job = rb.write_job(scene, _camera(scene), work, engine=request.param,
                           quality=0, width=240, height=120,
                           passes=rb.PASSES)
    finally:
        rb.sun_toward = real
    run = subprocess.run(rb.command(BLENDER, job), capture_output=True,
                         text=True, encoding="utf-8", errors="replace",
                         env=rb.clean_env(), timeout=900)
    assert run.returncode == 0, run.stdout[-2000:]
    assert "INGETRAZO no pass" not in run.stdout, run.stdout[-2000:]
    return request.param, work


def _at(img, x, z):
    """The pixel of the point ``(x, 0, z)`` on the boxes' south faces."""
    scale = 60 / (12.0 * np.tan(np.radians(OrbitCamera().fov_deg) / 2))
    return img[int(60 - (z - 1) * scale), int(120 + (x - 5) * scale)]


@pytest.mark.slow
def test_real_every_pass_asked_for_is_there(rendered):
    engine, work = rendered
    for key in rb.clean_passes(rb.PASSES, engine):
        assert _pixels(rb.pass_path(work, key)).shape == (120, 240, 3), key
    assert _pixels(work / "render.png").shape == (120, 240, 3)
    assert not list(work.glob("*.tmp.exr"))


@pytest.mark.slow
def test_real_flat_colours_are_pure_and_glass_is_a_pane(rendered):
    _engine_name, work = rendered
    mats = _pixels(rb.pass_path(work, "material_id"))
    objs = _pixels(rb.pass_path(work, "object_id"))
    ground_sky = {(0, 0, 0), (128, 128, 128)}
    assert len(_colors(mats) - ground_sky) == 3        # brick, tile, pane
    assert len(_colors(objs) - ground_sky) == 4        # not one blended edge
    left, right = _at(mats, 1, 1.8), _at(mats, 8.2, 1.8)
    assert tuple(left) == tuple(right)
    assert tuple(_at(objs, 1, 1.8)) != tuple(_at(objs, 8.2, 1.8))
    assert tuple(_at(mats, 9, 1)) not in {tuple(left), (0, 0, 0)}


@pytest.mark.slow
def test_real_mask_depth_normals_and_occlusion(rendered):
    _engine_name, work = rendered
    mask = _pixels(rb.pass_path(work, "mask"))
    assert tuple(_at(mask, 1, 1)) == (255,) * 3
    assert tuple(mask[2, 2]) == tuple(mask[117, 2]) == (0,) * 3
    depth = _pixels(rb.pass_path(work, "depth"))
    assert depth[2, 2, 0] == 0                                 # the sky
    assert _at(depth, 9, 1)[0] > _at(depth, 5, 1)[0] > 60      # pane nearer
    normal = _pixels(rb.pass_path(work, "normal"))
    assert np.abs(_at(normal, 1, 1) - (128, 128, 255)).max() <= 2
    ao = _pixels(rb.pass_path(work, "ao"))
    assert ao[2, 2].min() >= 253                 # multiplied: the sky stays


@pytest.mark.slow
def test_real_shadows_fall_behind_what_casts_them(rendered):
    _engine_name, work = rendered
    shadow = _pixels(rb.pass_path(work, "shadow"))
    assert shadow[2, 2, 0] == 255                              # the sky
    assert _at(shadow, 1, 1.5)[0] > 240                        # sunlit face
    assert shadow.min() < 15
    # The pane lets the sun through to the box behind it.
    assert _at(shadow, 8.2, 1.2)[0] > 200


@pytest.mark.slow
def test_real_the_exr_has_the_names_and_the_light_adds_up(rendered):
    engine, work = rendered
    exr = rb.passes_exr(work)
    assert b'"Middle":' in exr.read_bytes()[:200000]     # the manifest
    layers = rp.read_exr(exr)
    assert {"CryptoObject00", "CryptoMaterial00"} <= set(layers)
    which = ("Direct", "Indirect")
    total = sum(rp._light(layers, k, which)
                for k in ("Diffuse", "Glossy", "Transmission"))
    total = total + rp._stack(layers["Environment"], "RGB")
    # «Noisy Image» is Cycles' image before the denoiser touched it.
    image = rp._stack(layers.get("Noisy Image", layers["Combined"]), "RGB")
    at = np.s_[50:60, 10:60]
    assert total[at].mean() == pytest.approx(image[at].mean(), rel=0.05)
