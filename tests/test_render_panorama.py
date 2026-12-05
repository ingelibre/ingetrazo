# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender takes the 360° panorama of Styles: it is the sky of
the render and lights it, turned as in the view, and it is chosen and turned
from the Render tab as well. Every picture here is generated."""
from __future__ import annotations

import importlib
import json
import math
import subprocess

import numpy as np
import pytest
from PySide6.QtGui import QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import panorama_backdrop as pb  # noqa: E402
from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.style import Style  # noqa: E402

#: One colour per quarter of the horizon, as light values.
NORTH, EAST, SOUTH, WEST = (.8, .05, .05), (.05, .7, .1), (.7, .6, .05), (.05, .1, .8)


def _picture(path, scale=1.0):
    h, w = 64, 128
    img = np.zeros((h, w, 3), dtype=np.float32)
    u = (np.arange(w) + 0.5) / w
    img[:] = SOUTH
    for lo, hi, colour in ((0.375, 0.625, NORTH), (0.625, 0.875, EAST),
                           (0.125, 0.375, WEST)):
        img[:, (u >= lo) & (u < hi)] = colour
    if path.suffix == ".hdr":
        path.write_bytes(pb.write_hdr(img * scale))
    else:
        data = np.ascontiguousarray((img * 255).astype(np.uint8))
        assert QImage(data.data, w, h, w * 3,
                      QImage.Format_RGB888).save(str(path))
    return str(path)


def _scene(**style):
    scene = Scene()
    scene.mesh.add_face([V(-1, -1, 0), V(1, -1, 0), V(1, 1, 0), V(-1, 1, 0)])
    scene.display_style = Style(**style)
    return scene


def _cam(scene):
    cam = OrbitCamera()
    cam.set_aspect(160, 90)
    lo, hi = scene.bounds()
    cam.fit_to(lo, hi)
    return cam


def _job(scene, work, **kw):
    kw.setdefault("ambience", "panorama")
    return json.loads(rb.write_job(scene, _cam(scene), work, **kw)
                      .read_text(encoding="utf-8"))


# ---- The job -----------------------------------------------------------------

def test_the_job_carries_the_picture_turned_and_as_bright(tmp_path):
    hdr = _picture(tmp_path / "9b6af3b51466a02d-sky.hdr")
    scene = _scene(panorama=hdr, panorama_rotation=30.0,
                   panorama_exposure=-1.0)
    job = _job(scene, tmp_path / "work", panorama_light=1.5)
    pano = job["panorama"]
    assert pano["rotation"] == 30.0
    assert pano["strength"] == pytest.approx(0.75)        # 1.5 × 2⁻¹
    # Next to the job, where a Blender in a sandbox can read it.
    there = tmp_path / "work" / "panorama.hdr"
    assert pano["path"] == str(there)
    assert there.read_bytes() == (tmp_path / hdr).read_bytes()
    assert job["sun"] is None and job["exposure"] == 0.0


def test_the_exposure_is_for_hdr_pictures_only_as_in_the_view(tmp_path):
    scene = _scene(panorama=_picture(tmp_path / "sky.png"),
                   panorama_exposure=3.0)
    assert _job(scene, tmp_path / "w")["panorama"]["strength"] == 1.0


def test_a_disk_without_links_gets_a_copy(tmp_path, monkeypatch):
    def refuse(*_a):
        raise OSError("no links here")
    monkeypatch.setattr(rb.os, "link", refuse)
    scene = _scene(panorama=_picture(tmp_path / "sky.png"))
    for _twice in range(2):
        _job(scene, tmp_path / "w")
    assert ((tmp_path / "w" / "panorama.png").read_bytes()
            == (tmp_path / "sky.png").read_bytes())


def test_the_sun_of_shadows_comes_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "sun_toward", lambda scene: (0.0, 0.6, 0.8))
    scene = _scene(panorama=_picture(tmp_path / "sky.png"))
    assert _job(scene, tmp_path / "a")["sun"] is None
    assert _job(scene, tmp_path / "b", panorama_sun=True)["sun"] is not None
    assert _job(scene, tmp_path / "c", panorama_sun=True,
                ambience="overcast")["sun"] is None


def test_the_ground_only_shows_its_shadows_over_the_picture(tmp_path):
    # Both engines: Cycles catches the shadows, EEVEE paints them
    # see-through; neither hides the picture's ground behind a grey plane.
    scene = _scene(panorama=_picture(tmp_path / "sky.png"))
    assert _job(scene, tmp_path / "a", engine="cycles")["ground"]["shadows_only"]
    assert _job(scene, tmp_path / "b")["ground"]["shadows_only"]
    day = _job(scene, tmp_path / "c", engine="cycles", ambience="day")
    assert "shadows_only" not in day["ground"] and day["panorama"] is None
    assert _job(scene, tmp_path / "d", ground=False)["ground"] is None


def test_a_lost_picture_counts_as_none(tmp_path):
    scene = _scene(panorama=str(tmp_path / "gone.hdr"))
    assert rb.style_panorama(scene) == ""
    assert rb.panorama_dict(scene) is None
    assert _job(scene, tmp_path / "w")["panorama"] is None


def test_a_sync_request_turns_the_picture_already_loaded(tmp_path):
    scene = _scene(panorama=_picture(tmp_path / "sky.png"),
                   panorama_rotation=45.0)
    req = json.loads(rb.sync_request(_cam(scene), "x.png", 10, 10,
                                     panorama=rb.panorama_dict(scene)))
    assert req["panorama"] == {"rotation": 45.0, "strength": 1.0}
    assert "panorama" not in json.loads(
        rb.sync_request(_cam(scene), "x.png", 10, 10))


# ---- A real Blender ----------------------------------------------------------

BLENDER = rb.find_blender()


def _hue(image: QImage) -> tuple:
    """The colour at the middle of the top edge (sky, whatever the ground)."""
    c = image.pixelColor(image.width() // 2, 2)
    return c.red(), c.green(), c.blue()


def _facing(cam, azimuth_deg):
    """The camera at eye height, looking level toward ``azimuth_deg``."""
    cam.target = V(0, 0, 1.5)
    cam.pitch = 0.0
    cam.yaw = math.radians(azimuth_deg + 180.0)
    d = cam.target - cam.eye()
    a = math.radians(azimuth_deg)
    assert d.x() * math.cos(a) + d.y() * math.sin(a) == pytest.approx(
        d.length(), rel=1e-4)


@pytest.mark.slow
@pytest.mark.skipif(BLENDER is None, reason="no Blender on this machine")
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
@pytest.mark.parametrize("suffix", [".hdr", ".png"])
def test_a_real_render_shows_the_view_s_side_of_the_picture(tmp_path, engine,
                                                           suffix):
    """Served, so one Blender answers: facing north and east, then north with
    the picture turned a quarter — each the colour the viewport looks up."""
    scene = _scene(panorama=_picture(tmp_path / ("sky" + suffix)))
    cam = _cam(scene)
    job = rb.write_job(scene, cam, tmp_path / "w", engine=engine, width=64,
                       height=36, ambience="panorama", serve=True)
    lines, outs, want = [], [], []
    for i, (azimuth, rotation) in enumerate(((90, 0), (0, 0), (90, 90),
                                             (90, -90))):
        _facing(cam, azimuth)
        scene.display_style.panorama_rotation = float(rotation)
        outs.append(tmp_path / f"{i}.png")
        lines.append(rb.sync_request(cam, outs[-1], 64, 36, engine,
                                     rb.panorama_dict(scene)))
        u, _v = pb.direction_uv((math.cos(math.radians(azimuth)),
                                 math.sin(math.radians(azimuth)), 0), rotation)
        want.append({2: NORTH, 3: EAST, 1: WEST}.get(round(u * 4), SOUTH))
    assert want == [NORTH, EAST, EAST, WEST]
    run = subprocess.run(rb.command(BLENDER, job),
                         input="".join(lines) + '{"quit": true}\n',
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", env=rb.clean_env(), timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    for out, colour in zip(outs, want):
        got = _hue(QImage(str(out)))
        assert int(np.argmax(got)) == int(np.argmax(colour)), (out.name, got)


# ---- The Render tab ----------------------------------------------------------

@pytest.fixture
def window(monkeypatch):
    from core import extensions
    from core.paths import app_root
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


def _ambience(panel, key):
    panel._ambience.setCurrentIndex(panel._ambience.findData(key))
    panel._on_ambience(0)


def test_the_picture_is_chosen_turned_and_removed_from_render(
        window, tmp_path, monkeypatch):
    from views import panorama_pick
    panel, styles = _panel(window), window.styles_panel
    scene = window.viewport.scene
    scene.display_style = Style(sky=False)
    assert panel._pano_box.isHidden()
    _ambience(panel, "panorama")
    assert not panel._pano_box.isHidden() and panel._sun_box.isHidden()
    assert not panel._pano_rotation.isEnabled()
    path = _picture(tmp_path / "sky.hdr")
    monkeypatch.setattr(panorama_pick.file_dialogs, "getOpenFileName",
                        lambda *a, **k: (path, ""))
    panel._pano_btn.click()
    style = scene.display_style
    assert style.panorama == path and style.sky
    assert panel._pano_btn.text() == "sky.hdr"
    panel._pano_rotation.setValue(40.0)
    assert style.panorama_rotation == 40.0
    assert styles._panorama_rotation.value() == 40.0      # Styles follows
    assert styles._panorama_btn.text() == "sky.hdr"
    # … and the other way round, with no edit of the document.
    styles._panorama_rotation.setValue(-15.0)
    assert panel._pano_rotation.value() == -15.0
    panel._pano_clear.click()
    assert style.panorama == "" and style.panorama_rotation == 0.0
    assert not styles._panorama_clear.isEnabled()


def test_the_rotation_slider_and_its_number_are_one_value():
    from views.panorama_pick import RotationControl
    control = RotationControl()
    seen = []
    control.valueChanged.connect(seen.append)
    control.slider.setValue(-70)
    assert control.value() == -70.0 and seen == [-70.0]
    control.setValue(300.0)                # kept as typed, shown as −60
    assert control.value() == 300.0 and control.slider.value() == -60
    assert seen == [-70.0, 300.0]
    for end in (180, -180):                # an end never jumps to the other
        control.slider.setValue(end)
        assert control.slider.value() == end and control.value() == end
    control.blockSignals(True)             # refreshed by its panel: quiet
    control.setValue(10.0)
    assert control.slider.value() == 10 and seen[-1] == -180.0


def test_dragging_the_slider_turns_the_view_meanwhile(window, tmp_path):
    panel = _panel(window)
    style = window.viewport.scene.display_style = Style(
        panorama=_picture(tmp_path / "sky.hdr"))
    _ambience(panel, "panorama")
    slider = panel._pano_rotation.slider
    slider.setSliderDown(True)
    for degrees in (10, 25, 60):
        slider.setValue(degrees)
        assert style.panorama_rotation == degrees
        assert window.styles_panel._panorama_rotation.slider.value() == degrees
    slider.setSliderDown(False)


def test_turning_an_hdr_does_not_tone_it_again(tmp_path, monkeypatch):
    """The sample of the Styles window took the whole picture through the
    film curve at every degree: 0.2 s each, a slider that stuttered."""
    from PySide6.QtCore import QSize
    from views.style_preview import style_preview
    calls = []
    real = pb.tone_map
    monkeypatch.setattr(pb, "tone_map",
                        lambda *a: (calls.append(a[1]), real(*a))[1])
    style = Style(panorama=_picture(tmp_path / "sky.hdr"))
    pictures = []
    for degrees in (0.0, 90.0, 180.0, -90.0):
        style.panorama_rotation = degrees
        image = style_preview(style, QSize(100, 80)).toImage()
        c = image.pixelColor(2, 2)
        pictures.append(int(np.argmax((c.red(), c.green(), c.blue()))))
    assert calls == [0.0]
    assert pictures == [0, 1, 0, 2]        # north, east, south, west
    style.panorama_exposure = 1.0
    style_preview(style, QSize(100, 80))
    assert calls == [0.0, 1.0]


def test_a_refused_picture_changes_nothing(window, tmp_path, monkeypatch):
    from views import panorama_pick
    panel = _panel(window)
    bad = tmp_path / "bad.hdr"
    bad.write_bytes(b"#?RADIANCE\nnot really")
    said = []
    monkeypatch.setattr(panorama_pick.file_dialogs, "getOpenFileName",
                        lambda *a, **k: (str(bad), ""))
    monkeypatch.setattr(panorama_pick.QMessageBox, "warning",
                        lambda *a: said.append(a[-1]))
    panel._pick_panorama()
    assert len(said) == 1
    assert window.viewport.scene.display_style.panorama == ""


def test_light_and_sun_are_kept_in_the_document_and_undone(window):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    _ambience(panel, "panorama")
    data = panel.app.document_data({})
    assert "panorama_light" not in data and "panorama_sun" not in data
    panel._pano_light.setValue(150)
    panel._pano_sun.click()
    st = mod._state(panel.app)
    assert st["panorama_light"] == 1.5 and st["panorama_sun"]
    assert not panel._sun_box.isHidden()
    window.viewport.history.undo()
    window.viewport.history.undo()
    panel.refresh_lights()
    assert panel._pano_light.value() == 100
    assert not panel._pano_sun.isChecked() and panel._sun_box.isHidden()


def test_dragging_the_light_is_one_step(window):
    panel = _panel(window)
    _ambience(panel, "panorama")
    slider = panel._pano_light
    slider.setSliderDown(True)
    for v in (110, 120, 130):
        slider.setValue(v)
    assert "panorama_light" not in panel.app.document_data({})
    slider.setSliderDown(False)
    assert panel.app.document_data({})["panorama_light"] == 1.3
    window.viewport.history.undo()
    assert "panorama_light" not in panel.app.document_data({})


def test_odd_values_in_a_document_fall_back(window):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    panel.app.set_document_data({"ambience": "panorama",
                                 "panorama_light": "x", "panorama_sun": 3})
    st = mod._state(panel.app)
    assert st["panorama_light"] == 1.0 and st["panorama_sun"] is False


def test_without_a_picture_nothing_starts_and_it_says_so(window, monkeypatch):
    panel = _panel(window)
    _ambience(panel, "panorama")
    monkeypatch.setattr(rb, "write_job", lambda *a, **k: pytest.fail("started"))
    panel._start()
    assert "360°" in panel._status.text() and panel._proc is None
    said = []
    panel._sync.state.connect(said.append)
    panel._sync._load(panel._sync_scene_key())
    assert len(said) == 1 and "360°" in said[0]


def test_render_sends_light_and_sun(window, tmp_path, monkeypatch):
    panel = _panel(window)
    window.viewport.scene.display_style = Style(
        panorama=_picture(tmp_path / "sky.png"))
    _ambience(panel, "panorama")
    panel._pano_light.setValue(60)
    panel._pano_sun.click()
    sent = {}

    class Stop(Exception):
        """Raised where Blender would be launched."""

    def no_launch(*_a, **_k):
        raise Stop
    mod = importlib.import_module(type(panel).__module__)
    monkeypatch.setattr(mod, "_work_dir", lambda: tmp_path / "work")
    real = rb.write_job
    monkeypatch.setattr(rb, "write_job",
                        lambda *a, **k: (sent.update(k), real(*a, **k))[1])
    monkeypatch.setattr(rb, "command", no_launch)
    with pytest.raises(Stop):
        panel._start()
    assert sent["ambience"] == "panorama"
    assert sent["panorama_light"] == 0.6 and sent["panorama_sun"] is True


def test_turning_it_asks_for_a_draft_but_another_picture_reloads(
        window, tmp_path, monkeypatch):
    panel = _panel(window)
    style = window.viewport.scene.display_style = Style(
        panorama=_picture(tmp_path / "a.png"))
    _ambience(panel, "panorama")
    key, sync = panel._sync_scene_key(), panel._sync
    calls = []
    monkeypatch.setattr(sync, "_load", lambda k: calls.append("load"))
    monkeypatch.setattr(sync, "_render", lambda k: calls.append("render"))
    sync._scene_key, sync._ready = key, True

    def rest():
        sync._poll()                       # sees it, starts to wait
        sync._still_since -= 10
        sync._poll()
        sync._done_key = sync._seen_key
    rest()
    panel._pano_rotation.setValue(90.0)
    sync._poll()
    assert calls == ["render"]             # still turning: not yet
    rest()
    assert calls == ["render", "render"] and panel._sync_scene_key() == key
    style.panorama = _picture(tmp_path / "b.png")
    rest()
    assert calls[-1] == "load"


def test_no_grey_ground_of_eevee_to_explain_any_more(window):
    # EEVEE shows the picture's own ground now: no warning about it.
    panel = _panel(window)
    _ambience(panel, "panorama")
    panel._ground.setChecked(True)
    for engine in ("eevee", "cycles"):
        panel._engine.setCurrentIndex(panel._engine.findData(engine))
        assert "EEVEE" not in panel._sun.text()


@pytest.mark.slow
@pytest.mark.skipif(BLENDER is None, reason="no Blender on this machine")
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_the_ground_lets_the_picture_s_own_ground_show(tmp_path, engine):
    """Looking down past the model at the ground: the picture's lower half
    (green here) shows there, not a grey plane — in EEVEE as in Cycles."""
    h, w = 64, 128
    img = np.zeros((h, w, 3), dtype=np.float32)
    img[: h // 2] = (.05, .1, .8)                  # sky: blue
    img[h // 2:] = (.05, .7, .1)                   # its ground: green
    path = tmp_path / "ground.hdr"
    path.write_bytes(pb.write_hdr(img))
    scene = _scene(panorama=str(path))
    cam = _cam(scene)
    cam.pitch = math.radians(35.0)
    cam.distance *= 1.6
    job = rb.write_job(scene, cam, tmp_path / "w", engine=engine, width=64,
                       height=36, quality=0, ambience="panorama")
    run = subprocess.run(rb.command(BLENDER, job), capture_output=True,
                         text=True, encoding="utf-8", errors="replace",
                         env=rb.clean_env(), timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    out = QImage(str(job.parent / "render.png"))
    for x, y in ((2, out.height() - 3), (out.width() - 3, out.height() - 3)):
        c = out.pixelColor(x, y)
        assert c.green() > c.red() + 20 and c.green() > c.blue() + 20, (
            x, y, c.getRgb())
