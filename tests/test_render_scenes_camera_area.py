# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender, 0.6.5:

- area lights, and a glowing material that lights the room in EEVEE too;
- the camera: exposure, white balance and depth of field, off by default;
- several saved scenes rendered in a row, one image each.

The real renders run when there is a Blender on the machine (small, few
samples, one at a time)."""
from __future__ import annotations

import importlib
import json
import math
import shutil
import subprocess
import sys

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.paths import app_root  # noqa: E402
from core.scene import Scene  # noqa: E402

SCRIPT = app_root() / "resources" / "blender" / "render_scene.py"


def _wall(color=(200 / 255, 50 / 255, 50 / 255)):
    scene = Scene()
    f = scene.mesh.add_face([V(-2, 0, 0), V(2, 0, 0), V(2, 0, 3),
                             V(-2, 0, 3)])
    f.attrs["color"] = color
    return scene


def _cam(scene, w=160, h=120):
    cam = OrbitCamera()
    cam.set_aspect(w, h)
    lo, hi = scene.bounds()
    cam.fit_to(lo, hi)
    return cam


def _glb_materials(path):
    data = path.read_bytes()
    n = int.from_bytes(data[12:16], "little")
    return json.loads(data[20:20 + n])["materials"]


# ---- Area lights ----------------------------------------------------------------

def test_an_area_light_keeps_its_size_and_a_bad_one_is_mended():
    (a, b, c) = rb.clean_lights([
        {"kind": "area", "pos": [0, 0, 3], "size": [2.0, 0.5]},
        {"kind": "area", "pos": [0, 0, 3], "size": [999, "x"]},
        {"kind": "point", "pos": [0, 0, 3]}])
    assert a["size"] == [2.0, 0.5] and a["power"] == rb.DEFAULT_POWER["area"]
    assert b["size"] == list(rb.DEFAULT_AREA_SIZE)
    assert "size" not in c                  # the other kinds are as before


@pytest.mark.parametrize("d", [(0, 0, -1), (0, 0, 1), (1, 0, 0), (0, 1, 0),
                               (0.3, -0.5, -0.8)])
def test_the_rectangle_of_an_area_light_lies_across_its_beam(d):
    x, y = rb.area_axes(d)
    n = math.sqrt(sum(c * c for c in d))
    dot = lambda a, b: sum(p * q for p, q in zip(a, b))  # noqa: E731
    assert dot(x, x) == pytest.approx(1) and dot(y, y) == pytest.approx(1)
    assert dot(x, y) == pytest.approx(0, abs=1e-9)
    assert dot(x, d) / n == pytest.approx(0, abs=1e-9)
    assert dot(y, d) / n == pytest.approx(0, abs=1e-9)
    if d == (0, 0, -1):                     # a ceiling panel: width east
        assert x == pytest.approx((1, 0, 0)) and y == pytest.approx((0, 1, 0))


def test_the_area_lights_go_to_the_job(tmp_path):
    scene = _wall()
    job = json.loads(rb.write_job(scene, _cam(scene), tmp_path, lights=[
        {"kind": "area", "pos": [0, -1, 2.5], "dir": [0, 0, -1],
         "size": [1.0, 0.4], "power": 80}]).read_text())
    (lt,) = job["lights"]
    assert lt["kind"] == "area" and lt["size"] == [1.0, 0.4]


# ---- The camera -----------------------------------------------------------------

def test_by_default_the_camera_changes_nothing(tmp_path):
    scene = _wall()
    job = json.loads(rb.write_job(scene, _cam(scene), tmp_path).read_text())
    assert job["exposure"] == rb.EXPOSURE["day"]
    assert "white_balance" not in job and "dof" not in job
    assert rb.clean_camera(None) == {
        "exposure": 0.0, "white_balance": 6500, "dof": False,
        "focus": None, "fstop": rb.DEFAULT_FSTOP}


def test_exposure_white_balance_and_focus_reach_the_job(tmp_path):
    scene = _wall()
    job = json.loads(rb.write_job(
        scene, _cam(scene), tmp_path, ambience="night", camera_settings={
            "exposure": 1.5, "white_balance": 3200, "dof": True,
            "focus": [0, 0, 1], "fstop": 4.0}).read_text())
    assert job["exposure"] == pytest.approx(rb.EXPOSURE["night"] + 1.5)
    assert job["white_balance"] == 3200
    assert job["dof"] == {"focus": [0.0, 0.0, 1.0], "fstop": 4.0}
    # Depth of field without a point in focus: all sharp, as before.
    job = json.loads(rb.write_job(
        scene, _cam(scene), tmp_path / "b",
        camera_settings={"dof": True}).read_text())
    assert "dof" not in job


def test_bad_camera_settings_are_mended():
    cam = rb.clean_camera({"exposure": "x", "white_balance": 99999,
                           "dof": "yes", "focus": [1, 2], "fstop": 0.1})
    assert cam == {"exposure": 0.0, "white_balance": 12000, "dof": False,
                   "focus": None, "fstop": 1.4}


def test_the_focus_is_a_plane_ahead_of_the_camera():
    # A point beside the line of sight is as far as its foot on it.
    assert rb.focus_distance((0, 0, 0), (0, 10, 0), (3, 4, 0)) == \
        pytest.approx(4.0)
    assert rb.focus_distance((0, 0, 0), (0, 10, 0), (0, -4, 0)) == 0.01


# ---- Several scenes -------------------------------------------------------------

def test_a_scene_file_name_is_safe_and_never_taken_twice():
    assert rb.scene_file_stem("house", "Plan / 1:50") == "house-Plan _ 1_50"
    assert rb.scene_file_stem("", "Kitchen") == "Kitchen"
    assert rb.scene_file_stem("h", "A", ["h-a"]) == "h-A-2"


def _layered():
    from core.layers import Layer
    from core.saved_views import SavedView
    from core.style import Style
    scene = _wall()
    scene.layers.append(Layer("Furniture"))
    f = scene.mesh.add_face([V(0, -1, 0), V(1, -1, 0), V(1, -1, 1),
                             V(0, -1, 1)])
    f.attrs["layer"] = "Furniture"
    cam = OrbitCamera()
    cam.yaw, cam.distance = 1.0, 33.0
    scene.layers[-1].visible = False
    view = SavedView.capture("No furniture", scene, cam,
                             Style(background=(0.1, 0.2, 0.3)))
    scene.layers[-1].visible = True
    return scene, view, f


def test_a_scene_is_shown_while_its_job_is_written_then_put_back():
    scene, view, furniture = _layered()
    style, content = scene.display_style, scene.content_version
    with rb.SceneShown(scene, view) as cam:
        assert not scene.entity_visible(furniture)
        assert tuple(scene.display_style.background)[:3] == (0.1, 0.2, 0.3)
        assert cam.distance == 33.0 and cam.yaw == 1.0
    assert scene.entity_visible(furniture)
    assert scene.display_style is style
    assert scene.content_version == content        # not «modified»


def _fake_blender(tmp_path):
    """A «Blender» that writes a small picture where the job says."""
    script = tmp_path / "fake_blender.py"
    script.write_text(
        "import json, sys\n"
        "job = json.load(open(sys.argv[-1]))\n"
        "from PySide6.QtGui import QImage, QColor\n"
        "img = QImage(8, 6, QImage.Format_RGB32)\n"
        "img.fill(QColor(10, 20, 30))\n"
        "img.save(job['output'])\n"
        "print('Sample 1/1', flush=True)\n"
        "print('INGETRAZO done', job['output'], flush=True)\n")
    return lambda _found, job: [sys.executable, str(script), str(job)]


def _wait(until, seconds=60.0):
    loop = QEventLoop()
    timer = QTimer()
    timer.timeout.connect(lambda: until() and loop.quit())
    timer.start(50)
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
    timer.stop()


def test_the_ticked_scenes_are_rendered_in_a_row(window, tmp_path,
                                                  monkeypatch):
    from core.saved_views import SavedView
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    scene = window.viewport.scene
    for f in _wall().mesh.faces:
        scene.mesh.add_face(f.vertices)
    window.viewport.notify_scene_changed()
    for name, yaw in (("Front", 0.3), ("Back / garden", 2.5),
                      ("Skip me", 1.0)):
        cam = OrbitCamera()
        cam.yaw = yaw
        scene.saved_views.append(SavedView.capture(name, scene, cam))
    panel.refresh_scenes()
    panel._scene_list.item(2).setCheckState(
        panel._scene_list.item(2).checkState().__class__.Unchecked)
    assert [v.name for v in panel.ticked_scenes()] == ["Front",
                                                       "Back / garden"]
    out = tmp_path / "out"
    out.mkdir()
    panel._set_folder(out)
    monkeypatch.setattr(rb, "work_base", lambda: tmp_path / "work")
    monkeypatch.setattr(rb, "command", _fake_blender(tmp_path))
    jobs = []
    real = rb.write_job
    monkeypatch.setattr(rb, "write_job", lambda *a, **k: (
        jobs.append(a[1].yaw), real(*a, **k))[1])
    live = (window.viewport.camera.yaw, window.viewport.camera.distance)
    panel._start_scenes()
    _wait(lambda: panel._queue_view is None and panel._proc is None)
    assert sorted(p.name for p in out.iterdir()) == [
        "Back _ garden-001.png", "Front-001.png"]
    assert jobs == pytest.approx([0.3, 2.5])       # each scene's camera
    # The view never moved.
    assert (window.viewport.camera.yaw,
            window.viewport.camera.distance) == live
    assert "2 scene(s) rendered" in panel._status.text()
    assert mod is not None


def test_cancel_stops_the_row(window, tmp_path, monkeypatch):
    from core.saved_views import SavedView
    panel = _panel(window)
    scene = window.viewport.scene
    for name in ("A", "B", "C"):
        scene.saved_views.append(SavedView.capture(name, scene,
                                                   OrbitCamera()))
    panel.refresh_scenes()
    out = tmp_path / "out"
    out.mkdir()
    panel._set_folder(out)
    monkeypatch.setattr(rb, "work_base", lambda: tmp_path / "work")
    monkeypatch.setattr(rb, "command", _fake_blender(tmp_path))
    panel._start_scenes()
    panel._cancel()
    _wait(lambda: panel._queue_view is None and panel._proc is None)
    assert len(list(out.iterdir())) <= 1
    assert "Cancelled" in panel._status.text()


# ---- The panel --------------------------------------------------------------------

def test_the_camera_settings_are_kept_only_when_changed(window):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    app = panel.app
    st = mod._state(app)
    mod._store(app, st)
    assert "camera" not in app.document_data({})
    panel._exposure.setValue(1.2)
    panel._on_camera_edited()
    assert app.document_data({})["camera"] == {"exposure": 1.2}
    panel._dof.setChecked(True)
    panel._on_dof(True)                      # asks for the point
    panel._picked(V(1, 2, 3), True)
    cam = app.document_data({})["camera"]
    assert cam["dof"] is True and cam["focus"] == [1.0, 2.0, 3.0]
    assert panel._fstop.isEnabled()


def test_an_area_light_is_placed_off_the_face_and_shines_away(window):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    panel.add_light("area", V(1, 1, 3), True, V(0, 0, -1))   # a ceiling
    (lt,) = mod._state(panel.app)["lights"]
    assert lt["kind"] == "area" and lt["dir"] == [0, 0, -1]
    assert lt["pos"] == pytest.approx([1, 1, 2.98])
    panel._lights.setCurrentRow(0)
    panel._on_light_selected(0)
    assert not panel._size_box.isHidden() and panel._angle.isHidden()
    panel._size_w.setValue(2.0)
    panel._on_light_edited()
    assert mod._state(panel.app)["lights"][0]["size"] == [2.0, 0.6]


def test_more_options_opens_the_manager_on_render_studio(window,
                                                         monkeypatch):
    seen = {}
    monkeypatch.setattr(type(window), "_on_manage_extensions",
                        lambda self, *a, search="": seen.update(s=search))
    _panel(window)._open_studio()
    assert seen == {"s": "Render Studio"}


# ---- The window -----------------------------------------------------------------

@pytest.fixture
def window(monkeypatch):
    from core import extensions
    monkeypatch.setattr(extensions, "plugin_dirs",
                        lambda: [app_root() / "plugins"])
    monkeypatch.setattr(rb, "find_blender",
                        lambda saved=None: rb.BlenderFound(["/x/blender"],
                                                           "/x/blender"))
    from views.main_window import MainWindow
    win = MainWindow()
    yield win
    _panel(win)._sync.stop()
    win._saved_version = win.viewport.scene.version
    win.close()


def _panel(win):
    return next(d.widget() for d in win._extension_docks
                if type(d.widget()).__name__ == "RenderPanel")


# ---- With a real Blender --------------------------------------------------------

needs_blender = pytest.mark.skipif(shutil.which("blender") is None,
                                   reason="no Blender on this machine")


def _render(job):
    run = subprocess.run(rb.command(rb.find_blender(), job),
                         capture_output=True, text=True, env=rb.clean_env(),
                         timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    assert "INGETRAZO done" in run.stdout, run.stdout[-2000:]
    return run.stdout, QImage(str(job.parent / "render.png"))


class _Eye:
    """A camera at ``eye`` looking at ``target``."""

    def __init__(self, eye, target, fov=60.0):
        self._eye, self.target, self.fov_deg = V(*eye), V(*target), fov
        self.perspective = True
        self.distance = (self.target - self._eye).length()

    def eye(self):
        return self._eye

    def up_vector(self):
        return V(0, 0, 1)


def _room(glow=None):
    """A closed room 4 × 4 × 2.6 m, seen from inside; ``glow``: a panel of
    that strength on the ceiling, out of the frame."""
    from core.materials import Material
    s = Scene()
    W, D, H = 4.0, 4.0, 2.6

    def q(*pts, **attrs):
        f = s.mesh.add_face([V(*p) for p in pts])
        f.attrs["color"] = (0.85, 0.85, 0.85)
        f.attrs.update(attrs)
    q((0, 0, 0), (0, D, 0), (W, D, 0), (W, 0, 0))
    q((0, 0, H), (W, 0, H), (W, D, H), (0, D, H))
    q((0, D, 0), (0, D, H), (W, D, H), (W, D, 0))
    q((0, 0, 0), (0, 0, H), (0, D, H), (0, D, 0))
    q((W, 0, 0), (W, D, 0), (W, D, H), (W, 0, H))
    q((0, 0, 0), (W, 0, 0), (W, 0, H), (0, 0, H))
    if glow is not None:
        s.materials["Lamp"] = Material(name="Lamp", color=(1, 0.95, 0.85),
                                       finish="glow",
                                       render={"emission": float(glow)})
        q((1.6, 1.6, H - 0.01), (1.6, 2.4, H - 0.01), (2.4, 2.4, H - 0.01),
          (2.4, 1.6, H - 0.01), color=(1, 0.95, 0.85), mat="Lamp")
    return s


def _mean(img):
    tot = n = 0
    for y in range(0, img.height(), 3):
        for x in range(0, img.width(), 3):
            c = img.pixelColor(x, y)
            tot += (c.red() + c.green() + c.blue()) / 3
            n += 1
    return tot / n


def _room_render(tmp_path, name, engine="eevee", glow=None, **kw):
    scene = _room(glow)
    job = rb.write_job(scene, _Eye((2, 3.7, 1.5), (2, 0, 1.0)),
                       tmp_path / name, engine=engine, quality=0, width=96,
                       height=72, ambience="night", **kw)
    return _render(job)


@pytest.mark.slow
@needs_blender
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_an_area_light_lights_the_room(tmp_path, engine):
    _o, dark = _room_render(tmp_path, "dark", engine)
    out, lit = _room_render(tmp_path, "lit", engine, lights=[
        {"kind": "area", "pos": [2, 2, 2.55], "dir": [0, 0, -1],
         "power": 40, "size": [0.8, 0.8]}])
    assert "INGETRAZO lights 1" in out
    assert _mean(lit) > _mean(dark) + 50


@pytest.mark.slow
@needs_blender
def test_a_glowing_ceiling_panel_lights_the_room_in_eevee(tmp_path):
    _o, dark = _room_render(tmp_path, "dark")
    out, lit = _room_render(tmp_path, "glow", glow=10)
    assert "INGETRAZO glow lights 1" in out
    # EEVEE alone left it as dark as without it (the panel is out of view).
    assert _mean(lit) > _mean(dark) + 40


@pytest.mark.slow
@needs_blender
def test_a_low_white_balance_turns_the_picture_cool(tmp_path):
    scene = _wall((0.8, 0.8, 0.8))

    def blue_minus_red(name, **kw):
        job = rb.write_job(scene, _Eye((0, -6, 1.5), (0, 0, 1.5), 40),
                           tmp_path / name, engine="eevee", quality=0,
                           width=64, height=48, ambience="overcast",
                           ground=False, **kw)
        out, img = _render(job)
        c = img.pixelColor(32, 24)
        return out, c.blue() - c.red()
    _o, plain = blue_minus_red("plain")
    out, cool = blue_minus_red("cool", camera_settings={
        "white_balance": 3000})
    if "INGETRAZO no white balance" in out:
        pytest.skip("this Blender has no white balance")
    assert "INGETRAZO white balance 3000" in out
    assert cool > plain + 20


@pytest.mark.slow
@needs_blender
def test_the_depth_of_field_focuses_where_asked(tmp_path):
    scene = _wall()
    job = rb.write_job(scene, _Eye((0, -6, 1.5), (0, 0, 1.5), 40), tmp_path,
                       engine="eevee", quality=0, width=64, height=48,
                       camera_settings={"dof": True, "focus": [1, -2, 0],
                                        "fstop": 2.0})
    out, _img = _render(job)
    assert "INGETRAZO depth of field 4.0 m, f/ 2.0" in out


@pytest.mark.slow
@needs_blender
def test_blender_lays_an_area_light_as_the_panel_draws_it(tmp_path):
    probe = tmp_path / "probe.py"
    dirs = [(0, 0, -1), (1, 0, 0), (0.3, -0.5, -0.8), (0, 1, 0)]
    probe.write_text(
        "src = open(%r).read().replace('\\nmain()\\n', '\\n')\n"
        "exec(compile(src, 'render_scene', 'exec'))\n"
        "for d in %r:\n"
        "    x, y, z = area_axes(d)\n"
        "    print('AXES', [round(c, 6) for c in (*x, *y)])\n"
        % (str(SCRIPT), dirs))
    run = subprocess.run([shutil.which("blender"), "-b", "--factory-startup",
                          "--python", str(probe)], capture_output=True,
                         text=True, env=rb.clean_env(), timeout=300)
    got = [json.loads(line[5:]) for line in run.stdout.splitlines()
           if line.startswith("AXES ")]
    assert len(got) == len(dirs), run.stdout[-1500:]
    for d, axes in zip(dirs, got):
        x, y = rb.area_axes(d)
        assert axes == pytest.approx([*x, *y], abs=1e-5)


@pytest.mark.slow
@needs_blender
def test_a_weak_area_light_still_reaches_the_floor_in_eevee(tmp_path):
    """EEVEE left out a 6 W panel 2.5 m away: as dark as without it."""
    _o, dark = _room_render(tmp_path, "dark")
    _o, lit = _room_render(tmp_path, "weak", lights=[
        {"kind": "area", "pos": [2, 2, 2.5], "dir": [0, 0, -1],
         "power": 6.4, "size": [0.8, 0.8]}])
    assert _mean(lit) > _mean(dark) + 15
