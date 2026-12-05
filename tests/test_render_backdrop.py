# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender, from Marco's plaza over a drone photo (05-12):

- the drone survey and the reference images the view shows (an orthophoto
  under the plaza) were missing from the render: a flat grey ground
  instead. They now go along, in their place and in the colours of their
  photo, and the model's shadows still fall on them;
- a black slab the shape of a street that the view does not show: paving
  laid at 45 % over the photo, guessed as glass because it is
  translucent, refracted the ground into black. A translucent picture is
  a faded picture, as the view draws it;
- a face hidden with Hide, and a nested piece the view leaves out, went
  into the render all the same;
- «+ Punto de luz» came out cut in Spanish next to «+ Foco»."""
from __future__ import annotations

import json
import shutil
import subprocess

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import finish as fin  # noqa: E402
from core import render_blender as rb  # noqa: E402
from core.group import Group  # noqa: E402
from core.image_plane import ImagePlane  # noqa: E402
from core.layers import Layer  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.paths import app_root  # noqa: E402
from core.scene import Scene  # noqa: E402

needs_blender = pytest.mark.skipif(shutil.which("blender") is None,
                                   reason="no Blender on this machine")


class _Eye:
    """A camera at ``eye`` looking at ``target``, ``up`` up."""

    def __init__(self, eye, target, fov=45.0, up=(0, 1, 0)):
        self._eye, self.target, self.fov_deg = V(*eye), V(*target), fov
        self._up = V(*up)
        self.perspective = True
        self.distance = (self.target - self._eye).length()

    def eye(self):
        return self._eye

    def up_vector(self):
        return self._up


def _above(height=12.0):
    return _Eye((0, 0, height), (0, 0, 0))


def _glb(path):
    data = path.read_bytes()
    n = int.from_bytes(data[12:16], "little")
    return json.loads(data[20:20 + n])


def _triangles(path) -> int:
    doc = _glb(path)
    return sum(doc["accessors"][p["indices"]]["count"] // 3
               for m in doc["meshes"] for p in m["primitives"])


def _square(x, y, size=1.0, z=0.0):
    return [V(x, y, z), V(x + size, y, z), V(x + size, y + size, z),
            V(x, y + size, z)]


def _picture(path, top=(220, 40, 40), bottom=(40, 60, 220), w=64, h=64,
             alpha=False):
    img = QImage(w, h, QImage.Format_ARGB32 if alpha else QImage.Format_RGB32)
    for y in range(h):
        for x in range(w):
            img.setPixelColor(x, y, QColor(*(top if y < h // 2 else bottom)))
    img.save(str(path))
    return img


def _render(job):
    run = subprocess.run(rb.command(rb.find_blender(), job),
                         capture_output=True, text=True, env=rb.clean_env(),
                         timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    assert "INGETRAZO done" in run.stdout, run.stdout[-2000:]
    return run.stdout, QImage(str(job.parent / "render.png"))


# ---- What the view does not draw stays out of the render ----------------------

def test_a_hidden_face_stays_out_of_the_render_and_of_the_file(tmp_path):
    from formats.gltf import save_glb
    scene = Scene()
    mesh = Mesh()
    mesh.add_face(_square(0, 0))
    gone = mesh.add_face(_square(5, 0, 20.0))
    gone.attrs["hidden"] = True
    scene.groups.append(Group(mesh, "Group 333"))
    job = rb.write_job(scene, _above(), tmp_path)
    assert _triangles(tmp_path / "model.glb") == 2
    assert json.loads(job.read_text())["ground"] is not None
    save_glb(scene, tmp_path / "file.glb")
    assert _triangles(tmp_path / "file.glb") == 2


def test_a_nested_piece_the_view_leaves_out_stays_out(tmp_path):
    scene = Scene()
    scene.layers.append(Layer("Off", visible=False))
    outer = Group(Mesh(), "outer")
    outer.mesh.add_face(_square(0, 0))
    for name, layer, hidden in (("hidden", None, True), ("off", "Off", False),
                                ("shown", None, False)):
        kid = Group(Mesh(), name)
        kid.mesh.add_face(_square(3, 0))
        kid.layer, kid.hidden = layer, hidden
        outer.children.append(kid)
    scene.groups.append(outer)
    rb.write_job(scene, _above(), tmp_path)
    # outer + "shown": two squares, four triangles.
    assert _triangles(tmp_path / "model.glb") == 4
    rb.write_job(scene, _above(), tmp_path / "objects",
                 passes=("object_id",))
    assert _triangles(tmp_path / "objects" / "model.glb") == 4


# ---- A faded picture is not glass ----------------------------------------------

def test_a_translucent_picture_is_matte_and_translucent_paint_glass():
    assert fin.guess("floor_pavers", "floor_pavers.png", 0.45) == "matte"
    assert fin.guess("mat7", None, opacity=0.35) == "glass"
    # A picture of glass still says so.
    assert fin.guess("mat3", "frosted_glass.jpg", 0.5) == "glass"


def test_faded_paving_goes_to_blender_without_refraction(tmp_path):
    scene = Scene()
    pic = tmp_path / "floor_pavers.png"
    _picture(pic)
    f = scene.mesh.add_face(_square(0, 0, 10.0))
    f.attrs.update({"texture": {"path": str(pic), "sw": 0.8, "sh": 0.8},
                    "opacity": 0.45})
    rb.write_job(scene, _above(), tmp_path / "w")
    (mat,) = _glb(tmp_path / "w" / "model.glb")["materials"]
    assert mat["alphaMode"] == "BLEND"
    assert mat["extras"]["ingetrazo_finish"] == "matte"
    assert "KHR_materials_transmission" not in mat.get("extensions", {})


# ---- The survey and the reference images go along -----------------------------

def _survey(tmp_path, visible=True):
    from georef.photomesh import PhotoMaterial, PhotoMesh
    verts = np.array([[-2, -2, 0.0], [2, -2, 0.0], [2, 2, 0.0],
                      [-2, 2, 0.0]], dtype=np.float32)
    # Stored top-down, as the view uploads the atlas: v = 0 is its top row,
    # here the north edge.
    uvs = np.array([[0, 1], [1, 1], [1, 0], [0, 0]], dtype=np.float32)
    tris = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.uint32)
    mesh = PhotoMesh(verts, uvs, tris,
                     [PhotoMaterial("m0", None, 0, 2)])
    mesh.images = {0: _picture(tmp_path / "atlas.png")}
    mesh.visible = visible
    return mesh


def test_the_survey_and_the_images_go_to_the_job(tmp_path):
    scene = Scene()
    scene.mesh.add_face(_square(0, 0))
    _picture(tmp_path / "plan.png", w=5000, h=100)
    scene.image_planes.append(ImagePlane(str(tmp_path / "plan.png"),
                                         V(-50, -1, 0), V(100, 0, 0),
                                         V(0, 2, 0), aspect=0.02))
    scene.photo_mesh = _survey(tmp_path)
    work = tmp_path / "work"
    job = json.loads(rb.write_job(scene, _above(), work).read_text())
    around = job["backdrop"]
    (image,) = around["images"]
    assert image["flat"] is True
    # Dropped as the view's polygon offset: what lies ON it shows.
    assert image["corners"][0] == pytest.approx([-50, -1, -rb.BACKDROP_DROP])
    picture = QImage(image["texture"])
    assert max(picture.width(), picture.height()) == 5000   # kept whole
    survey = around["survey"]
    assert (survey["vertices"], survey["triangles"]) == (4, 2)
    pos = np.fromfile(survey["pos"], dtype="<f4").reshape(-1, 3)
    assert pos[:, 2] == pytest.approx(-rb.BACKDROP_DROP)
    uv = np.fromfile(survey["uv"], dtype="<f4").reshape(-1, 2)
    assert uv[2].tolist() == [1.0, 1.0]           # Blender's v runs up
    assert survey["materials"][0]["texture"].endswith(".jpg")
    assert survey["decimate"] == 1.0
    # The ground goes under it all.
    assert job["ground"]["z"] < around["low"]


def test_what_the_view_hides_stays_out_of_the_backdrop(tmp_path):
    scene = Scene()
    scene.mesh.add_face(_square(0, 0))
    _picture(tmp_path / "p.png")
    plane = ImagePlane(str(tmp_path / "p.png"), V(0, 0, 0), V(4, 0, 0),
                       V(0, 4, 0))
    scene.image_planes.append(plane)
    scene.photo_mesh = _survey(tmp_path, visible=False)
    scene.layers.append(Layer(plane.layer, visible=False))
    job = json.loads(rb.write_job(scene, _above(), tmp_path / "w")
                     .read_text())
    assert "backdrop" not in job
    assert not rb.has_backdrop(scene)
    scene.layer(plane.layer).visible = True
    assert rb.has_backdrop(scene)
    # The dialog's switch leaves it out on purpose.
    job = json.loads(rb.write_job(scene, _above(), tmp_path / "w2",
                                  backdrop=False).read_text())
    assert "backdrop" not in job


def test_a_large_survey_is_simplified_in_blender(tmp_path, monkeypatch):
    scene = Scene()
    scene.photo_mesh = _survey(tmp_path)
    monkeypatch.setattr(rb, "SURVEY_MAX_TRIANGLES", 1)
    job = json.loads(rb.write_job(scene, _above(), tmp_path / "w")
                     .read_text())
    assert job["backdrop"]["survey"]["decimate"] == 0.5


def test_an_image_held_by_a_group_goes_where_the_group_puts_it(tmp_path):
    from PySide6.QtGui import QMatrix4x4
    scene = Scene()
    _picture(tmp_path / "p.png")
    g = Group(Mesh(), "holder")
    g.mesh.add_face(_square(0, 0))
    g.images = [ImagePlane(str(tmp_path / "p.png"), V(0, 0, 0), V(1, 0, 0),
                           V(0, 0, 1))]
    m = QMatrix4x4()
    m.translate(10, 0, 0)
    g.xform = m
    scene.groups.append(g)
    planes = rb.shown_image_planes(scene)
    assert [c.x() for c in planes[0][1]] == [10, 11, 11, 10]
    around = rb.backdrop_dict(scene, tmp_path)
    assert around["images"][0]["flat"] is False
    assert around["images"][0]["corners"][2] == pytest.approx([11, 0, 1])


def test_an_orthophoto_goes_to_the_render_sharper_than_a_survey_sheet(tmp_path):
    """A reference image is one picture under the whole site (Marco's plaza,
    05-12: a 4630 px orthophoto came out blurred at 4096): it keeps up to
    IMAGE_MAX_TEXTURE pixels; only a bigger one is cut down, to that."""
    assert rb.IMAGE_MAX_TEXTURE > rb.BACKDROP_MAX_TEXTURE
    work = tmp_path / "work"
    work.mkdir()
    for name, w, want in (("odm.png", rb.BACKDROP_MAX_TEXTURE + 534,
                           rb.BACKDROP_MAX_TEXTURE + 534),
                          ("huge.png", rb.IMAGE_MAX_TEXTURE + 808,
                           rb.IMAGE_MAX_TEXTURE)):
        img = QImage(w, 8, QImage.Format_RGB32)
        img.fill(QColor(120, 90, 60))
        img.save(str(tmp_path / name))
        scene = Scene()
        scene.image_planes.append(ImagePlane(str(tmp_path / name),
                                             V(0, 0, 0), V(100, 0, 0),
                                             V(0, 1, 0), aspect=0.01))
        (image,) = rb.backdrop_dict(scene, work)["images"]
        assert QImage(image["texture"]).width() == want, name


# ---- In Blender: the photo's own colours, the model's shadows on it ---------------

def _stripes_scene(tmp_path):
    """An orthophoto of four stripes under a bar that shades part of it."""
    shades = [(40, 40, 40), (128, 128, 128), (200, 200, 200), (180, 120, 60)]
    img = QImage(400, 100, QImage.Format_RGB32)
    for i, c in enumerate(shades):
        for x in range(i * 100, i * 100 + 100):
            for y in range(100):
                img.setPixelColor(x, y, QColor(*c))
    img.save(str(tmp_path / "stripes.png"))
    scene = Scene()
    scene.image_planes.append(ImagePlane(
        str(tmp_path / "stripes.png"), V(-4, -1, 0), V(8, 0, 0), V(0, 2, 0),
        aspect=0.25))
    scene.mesh.add_face([V(-3.5, 0.7, 1.5), V(3.5, 0.7, 1.5),
                         V(3.5, 1.0, 1.5), V(-3.5, 1.0, 1.5)])
    return scene, shades


def _column(img, x):
    """The green channel down the stripe at plan ``x`` (from -1 to 1 m)."""
    half = 12.0 * 0.41421356           # 45° at 12 m
    u = int((x / half + 1) / 2 * img.width())
    out = []
    for i in range(-19, 20):
        v = int((1 - (i / 20 / half + 1) / 2) * img.height())
        out.append(img.pixelColor(u, v).green())
    return out


@pytest.mark.slow
@needs_blender
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_the_photo_shows_in_its_colours_with_the_models_shadow(tmp_path,
                                                               engine):
    scene, shades = _stripes_scene(tmp_path)
    job = rb.write_job(scene, _above(), tmp_path / "w", engine=engine,
                       quality=0, width=200, height=200)
    out, img = _render(job)
    assert "INGETRAZO backdrop 1" in out
    for i, shade in enumerate(shades):
        col = _column(img, -3 + 2 * i)
        lit, dark = max(col[3:20]), min(col[3:-6])
        # Its own colour in the sun (a grey of 128 is 128), not dimmed by
        # the sun a second time…
        assert abs(lit - shade[1]) <= 8, (shade, col)
        # …and the bar's shadow on it.
        assert dark < lit - 12, (shade, col)


@pytest.mark.slow
@needs_blender
def test_the_survey_and_an_image_stand_the_right_way_up(tmp_path):
    scene = Scene()
    scene.photo_mesh = _survey(tmp_path)
    _picture(tmp_path / "p.png")
    # An image east of the survey, red on top (north) as in the view.
    scene.image_planes.append(ImagePlane(str(tmp_path / "p.png"),
                                         V(2.5, -2, 0), V(2, 0, 0),
                                         V(0, 4, 0)))
    job = rb.write_job(scene, _Eye((1.25, 0, 14), (1.25, 0, 0)),
                       tmp_path / "w", quality=0, width=160, height=160,
                       ambience="overcast", ground=False)
    _out, img = _render(job)
    w, h = img.width(), img.height()

    def red(x_frac, y_frac):
        c = img.pixelColor(int(x_frac * w), int(y_frac * h))
        return c.red() > c.blue()

    # Survey: left; image: right. North (top of the picture) red.
    assert red(0.3, 0.35) and not red(0.3, 0.65)
    assert red(0.78, 0.35) and not red(0.78, 0.65)


# ---- The panel ----------------------------------------------------------------------

@pytest.fixture
def spanish_window(monkeypatch):
    from core import extensions, i18n
    monkeypatch.setattr(extensions, "plugin_dirs",
                        lambda: [app_root() / "plugins"])
    monkeypatch.setattr(rb, "find_blender",
                        lambda saved=None: rb.BlenderFound(["/x/blender"],
                                                           "/x/blender"))
    i18n.set_language("es")
    from views.main_window import MainWindow
    win = MainWindow()
    try:
        yield win
    finally:
        i18n.set_language("en")
        _panel(win)._sync.stop()
        win._saved_version = win.viewport.scene.version
        win.close()


def _panel(win):
    return next(d.widget() for d in win._extension_docks
                if type(d.widget()).__name__ == "RenderPanel")


def test_the_add_light_buttons_fit_their_words_in_spanish(spanish_window):
    from PySide6.QtCore import QRect
    panel = _panel(spanish_window)
    buttons = panel._add_buttons
    assert buttons[0].text() == "+ Punto de luz"
    row = next(lay for lay in _layouts(buttons[0].parentWidget().layout())
               if buttons[0] in _widgets(lay))
    # Just the room the three need, as in Marco's tray: shared evenly,
    # the longest one lost its last letters.
    needs = [b.sizeHint().width() for b in buttons]
    row.setGeometry(QRect(0, 0, sum(needs) + 2 * row.spacing() + 3, 30))
    for b, need in zip(buttons, needs):
        assert b.width() >= need - 2, (b.text(), b.width(), need)
    # Same row, same order: nothing moved.
    xs = [b.x() for b in buttons]
    assert xs == sorted(xs)


def _layouts(layout):
    yield layout
    for i in range(layout.count()):
        child = layout.itemAt(i).layout()
        if child is not None:
            yield from _layouts(child)


def _widgets(layout):
    return [layout.itemAt(i).widget() for i in range(layout.count())]


def test_the_panel_sends_its_backdrop_switch(spanish_window, monkeypatch):
    panel = _panel(spanish_window)
    assert panel._backdrop.isChecked()
    seen = {}

    def fake(*_a, **kw):
        seen.update(kw)
        raise RuntimeError("stop here")

    monkeypatch.setattr(rb, "write_job", fake)
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    panel._backdrop.setChecked(False)
    assert panel._run(spanish_window.viewport.camera, "x") is False
    assert seen["backdrop"] is False


# ---- Under another program's look (Render Studio) -----------------------------------

_TUNE_SCRIPT = r'''
import bpy, json, os, sys
args = sys.argv[sys.argv.index("--") + 1:]
cfg_path, out, tune = args[0], args[1], args[2] == "1"
path = os.path.join(os.environ["INGETRAZO_RS"])
src = open(path, encoding="utf-8").read().rstrip().rsplit("\nmain()", 1)[0]
core = {"__name__": "x", "__file__": path}
exec(compile(src + "\n", path, "exec"), core)
scene = bpy.context.scene
for o in list(scene.objects):
    bpy.data.objects.remove(o)
scene.render.engine = "BLENDER_EEVEE" if "BLENDER_EEVEE" in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items] else "BLENDER_EEVEE_NEXT"
scene.render.filepath = out
core["add_backdrop"](scene, json.load(open(cfg_path)), "day")
cam = bpy.data.objects.new("c", bpy.data.cameras.new("c"))
cam.data.type, cam.data.ortho_scale = "ORTHO", 1.0
cam.location = (0.0, 0.0, 5.0)
scene.collection.objects.link(cam)
scene.camera = cam
view = scene.view_settings
view.view_transform = "AgX"
for look in ("AgX - Medium High Contrast", "Medium High Contrast"):
    try:
        view.look = look
        break
    except TypeError:
        pass
view.exposure = -3.3                 # Render Studio's automatic exposure under a bright sky
if hasattr(view, "use_white_balance"):
    view.use_white_balance, view.white_balance_temperature = True, 7000.0
if tune:
    core["tune_backdrop"](scene)
r = scene.render
r.resolution_x = r.resolution_y = 16
r.image_settings.file_format = "PNG"
bpy.ops.render.render(write_still=True)
'''


@pytest.mark.slow
@needs_blender
def test_the_photo_keeps_its_colours_under_render_studios_look(tmp_path):
    """Render Studio builds the photo with IngeTrazo's add_backdrop but
    renders under a look, a white balance and an automatic exposure of its
    own (-3.3 EV under the plaza's sky): the photo came out much darker and
    browner than in the quick render. tune_backdrop makes its day curves
    again for the colour management in force: a grey photo shows grey."""
    import os
    shade = (150, 120, 90)
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(*shade))
    img.save(str(tmp_path / "photo.png"))
    scene = Scene()
    scene.image_planes.append(ImagePlane(str(tmp_path / "photo.png"),
                                         V(-2, -2, 0), V(4, 0, 0),
                                         V(0, 4, 0), aspect=1.0))
    work = tmp_path / "work"
    work.mkdir()
    cfg = rb.backdrop_dict(scene, work)
    (tmp_path / "cfg.json").write_text(json.dumps(cfg))
    script = tmp_path / "tune.py"
    script.write_text(_TUNE_SCRIPT)
    env = dict(rb.clean_env(), INGETRAZO_RS=str(app_root() / "resources" / "blender" / "render_scene.py"))
    out = tmp_path / "out.png"
    run = subprocess.run([shutil.which("blender"), "-b", "--factory-startup", "--python", str(script), "--",
                          str(tmp_path / "cfg.json"), str(out), "1"],
                         capture_output=True, text=True, env=env, timeout=600)
    assert run.returncode == 0 and out.is_file(), run.stdout[-2000:] + run.stderr[-2000:]
    got = QImage(str(out)).pixelColor(8, 8)
    for g, want in zip((got.red(), got.green(), got.blue()), shade):
        assert abs(g - want) <= 14, (got.name(), shade)
