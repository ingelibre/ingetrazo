# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender, three gaps the users asked about:

- #1698: the Day ambience came out blue. The sky lit the model about as
  much as the sun did, and EEVEE lost the sun's shadow on the 4 km ground,
  so the ground near the camera was lit by the blue sky alone. The sun now
  leads, the ground is made of squares, and the sky can be the style's.
- #289: the section plane and the section box cut the render as they cut
  the view, with the fill the view paints in the cut.
- #100: a transparent background, keeping the shadows on the ground.

The real renders run when there is a Blender on the machine (small, few
samples, one at a time)."""
from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess

import numpy as np
import pytest
from PySide6.QtGui import QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.paths import app_root  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.section import SectionBox, SectionPlane, cut_chords  # noqa: E402
from core.style import Style  # noqa: E402

SCRIPT = app_root() / "resources" / "blender" / "render_scene.py"


def _box():
    scene = Scene()
    p = [V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0),
         V(0, 0, 2), V(2, 0, 2), V(2, 2, 2), V(0, 2, 2)]
    for loop in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        scene.mesh.add_face([p[i] for i in loop]).attrs["color"] = (.8, .8, .8)
    return scene


def _cam(scene, yaw=-1.0, pitch=0.4, w=160, h=120):
    cam = OrbitCamera()
    cam.set_aspect(w, h)
    cam.yaw, cam.pitch = yaw, pitch
    lo, hi = scene.bounds()
    cam.fit_to(lo, hi)
    return cam


def _chords(scene):
    """The cut of a plane through the scene's loose faces, as the view
    gives it (views.viewport ``_section_cut_segments``)."""
    tris = []
    for f in scene.mesh.faces:
        q = [np.array([v.x(), v.y(), v.z()]) for v in f.vertices]
        tris += [(q[0], q[k], q[k + 1]) for k in range(1, len(q) - 1)]
    t = np.array(tris)
    v0, e1, e2 = t[:, 0], t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    return lambda sp: cut_chords(v0, e1, e2, sp.normal, sp.point)


def _job(scene, tmp_path, **kw):
    return json.loads(rb.write_job(scene, _cam(scene), tmp_path, **kw)
                      .read_text())


# ---- #1698: the day's sun and sky --------------------------------------------

def test_the_days_sun_leads_and_the_panoramas_keeps_its_balance(tmp_path):
    scene = _box()
    day = _job(scene, tmp_path / "d", sun_scale=0.5)
    assert day["sun_strength"] == pytest.approx(0.5 * rb.SUN_STRENGTH["day"])
    assert rb.SUN_STRENGTH["day"] > rb.SUN_STRENGTH["panorama"] == 3.0
    script = SCRIPT.read_text(encoding="utf-8")
    seen = float(re.search(r"^SKY_SEEN = ([\d.]+)", script, re.M).group(1))
    light = float(re.search(r"^SKY_LIGHT = ([\d.]+)", script, re.M).group(1))
    # The sky shows as before, but lights the model half as much.
    assert seen == 0.12 and light == pytest.approx(seen / 2)


def test_the_ground_is_made_of_squares_eevee_can_shadow():
    script = SCRIPT.read_text(encoding="utf-8")
    assert "primitive_plane_add" not in script
    assert "primitive_grid_add" in script
    assert float(re.search(r"^GROUND_CELL = ([\d.]+)", script,
                           re.M).group(1)) <= 1000.0


def test_the_styles_sky_goes_to_the_job_only_when_asked(tmp_path):
    scene = _box()
    scene.display_style = Style(sky_color=(0.5, 0.7, 0.9),
                                ground_color=(0.4, 0.35, 0.3))
    assert "style_sky" not in _job(scene, tmp_path / "a")
    # Only the day has the style's sky: a night is a night.
    assert "style_sky" not in _job(scene, tmp_path / "n", style_sky=True,
                                   ambience="night")
    job = _job(scene, tmp_path / "b", style_sky=True)
    sky = job["style_sky"]
    seen_sky, _horizon, seen_ground = sky["seen"]
    assert seen_sky[2] > seen_sky[0]               # a blue sky stays blue
    assert seen_ground[0] > seen_ground[2]         # …and a brown ground brown
    # The light is pale: the sun leads.
    assert max(max(t) for t in sky["light"]) < 0.5
    # The ground plane wears the style's ground.
    assert job["ground"]["color"] == pytest.approx(
        [rb.srgb_to_linear(c) for c in (0.4, 0.35, 0.3)], abs=1e-4)
    # No horizon colour: halfway between the sky and the ground.
    assert sky["seen"][1] == rb.backdrop_light(
        [(a + b) / 2 for a, b in zip((0.5, 0.7, 0.9), (0.4, 0.35, 0.3))])


def test_a_style_without_sky_shows_its_background_all_round():
    scene = _box()
    scene.display_style = Style(sky=False, background=(0.2, 0.3, 0.4))
    sky = rb.style_sky_dict(scene)
    assert sky["seen"][0] == sky["seen"][1] == sky["seen"][2]


def test_the_backdrop_light_reads_the_look_backwards():
    out = [rb.backdrop_light((c, c, c))[0] for c in (0.0, 0.3, 0.6, 0.925)]
    assert out[0] == 0.0 and out == sorted(out)
    # The pale default sky needs a few times the light of a mid grey.
    assert 3.0 < out[-1] < 6.0
    assert rb.backdrop_light((1.0, 1.0, 1.0)) == [12.0] * 3   # the top


def test_the_choice_is_kept_in_the_document_only_when_on(window):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    _ambience(panel, "day")
    data = panel.app.document_data({}) or {}
    assert "style_sky" not in data                 # as 0.6.4 wrote it
    assert panel._style_sky.isVisibleTo(panel)
    panel._style_sky.click()
    assert panel.app.document_data({})["style_sky"] is True
    assert mod._state(panel.app)["style_sky"] is True
    _ambience(panel, "night")
    assert not panel._style_sky.isVisibleTo(panel)
    _ambience(panel, "day")
    panel._style_sky.click()
    assert "style_sky" not in panel.app.document_data({})


# ---- #100: transparent background ----------------------------------------------

def test_a_transparent_render_keeps_only_the_grounds_shadows(tmp_path):
    scene = _box()
    assert "transparent" not in _job(scene, tmp_path / "a")
    job = _job(scene, tmp_path / "b", transparent=True)
    assert job["transparent"] is True
    assert job["ground"]["shadows_only"] is True
    # No ground asked for: nothing to catch the shadows, still transparent.
    job = _job(scene, tmp_path / "c", transparent=True, ground=False)
    assert job["transparent"] is True and job["ground"] is None


# ---- #289: the section ----------------------------------------------------------

def test_the_cut_of_the_view_and_its_fill_go_to_the_job(tmp_path):
    scene = _box()
    assert rb.section_cuts(scene, _chords(scene)) == []
    sp = SectionPlane(V(1, 1, 1), V(1, 0, 0), active=True)
    sp.fill = {"color": (1.0, 0.0, 0.0)}
    scene.section_planes.append(sp)
    cuts = rb.section_cuts(scene, _chords(scene))
    assert len(cuts) == 1
    cut = cuts[0]
    assert cut["normal"] == pytest.approx([1, 0, 0])
    assert cut["color"] == pytest.approx([1.0, 0.0, 0.0])
    tris = np.asarray(cut["tris"])
    assert tris.shape[1:] == (3, 3)
    assert np.allclose(tris[..., 0], 1.0)          # in the plane
    # The fill covers the box's 2 × 2 cut.
    a = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0],
                                      tris[:, 2] - tris[:, 0]), axis=1)
    assert a.sum() == pytest.approx(4.0)
    job = _job(scene, tmp_path, section=cuts)
    (entry,) = job["section"]
    data = np.fromfile(entry["fill"], dtype="<f4").reshape(-1, 3, 3)
    assert np.allclose(data, tris)
    # Without a cut the job is as before.
    assert "section" not in _job(scene, tmp_path / "none")


def test_an_unfilled_cut_still_cuts_and_section_cuts_off_cuts_nothing():
    scene = _box()
    sp = SectionPlane(V(1, 1, 1), V(1, 0, 0), active=True)
    sp.fill = {"pattern": "none"}
    scene.section_planes.append(sp)
    (cut,) = rb.section_cuts(scene, _chords(scene))
    assert cut["tris"] is None and cut["normal"] == pytest.approx([1, 0, 0])
    scene.show_section_cuts = False
    assert rb.section_cuts(scene, _chords(scene)) == []


def test_a_hatched_cut_shows_its_pale_ground():
    scene = _box()
    scene.display_style = Style(section_fill_pattern="hatch",
                                section_fill_color=(0.0, 0.0, 0.0))
    scene.section_planes.append(SectionPlane(V(1, 1, 1), V(1, 0, 0),
                                             active=True))
    (cut,) = rb.section_cuts(scene, _chords(scene))
    assert cut["color"] == pytest.approx([rb.srgb_to_linear(0.78)] * 3)


def test_a_section_box_gives_its_six_faces(tmp_path):
    scene = _box()
    box = SectionBox(V(0.5, 0.5, 0.5), V(1.5, 1.5, 3.0))
    box.active = True
    scene.section_boxes.append(box)
    cuts = rb.section_cuts(scene, _chords(scene))
    assert len(cuts) == 6
    # The four sides and the floor cut the box; the top lies above it.
    assert sum(c["tris"] is not None for c in cuts) == 5


def test_the_panel_sends_the_views_cut_transparency_and_sky(
        window, tmp_path, monkeypatch):
    panel = _panel(window)
    mod = importlib.import_module(type(panel).__module__)
    scene = window.viewport.scene
    for f in _box().mesh.faces:
        scene.mesh.add_face(f.vertices)
    window.viewport.notify_scene_changed()
    scene.section_planes.append(SectionPlane(V(1, 1, 1), V(1, 0, 0),
                                             active=True))
    _ambience(panel, "day")
    panel._style_sky.click()
    panel._transparent.setChecked(True)
    sent = {}

    class Stop(Exception):
        """Raised where Blender would be launched."""

    def no_launch(*_a, **_k):
        raise Stop
    monkeypatch.setattr(mod, "_work_dir", lambda: tmp_path / "work")
    real = rb.write_job
    monkeypatch.setattr(rb, "write_job",
                        lambda *a, **k: (sent.update(k), real(*a, **k))[1])
    monkeypatch.setattr(rb, "command", no_launch)
    with pytest.raises(Stop):
        panel._start()
    assert sent["transparent"] is True and sent["style_sky"] is True
    (cut,) = sent["section"]
    assert cut["tris"] is not None and len(cut["tris"])
    job = json.loads((tmp_path / "work" / "job.json").read_text())
    assert job["transparent"] and job["style_sky"] and job["section"]
    from PySide6.QtCore import QSettings
    assert QSettings().value("render/transparent") == "1"
    panel._transparent.setChecked(False)
    panel._remember_settings()


def test_moving_the_cut_or_its_fill_loads_the_synced_scene_again(window):
    panel = _panel(window)
    scene = window.viewport.scene
    sp = SectionPlane(V(1, 1, 1), V(1, 0, 0), active=True)
    scene.section_planes.append(sp)
    key = panel._sync_scene_key()
    sp.point = V(1.5, 1, 1)                        # moves no model version
    moved = panel._sync_scene_key()
    assert moved != key
    sp.fill = {"color": (0.1, 0.2, 0.3)}
    assert panel._sync_scene_key() != moved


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


def _ambience(panel, key):
    panel._ambience.setCurrentIndex(panel._ambience.findData(key))
    panel._on_ambience(0)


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


@pytest.mark.slow
@needs_blender
def test_a_midday_render_is_not_blue(tmp_path, monkeypatch):
    """Looking down at the ground in front of the box, sun high behind the
    camera: the ground is lit grey. It came out blue, false-shadowed."""
    monkeypatch.setattr(rb, "sun_toward", lambda scene: (0.0, 0.3, 0.95))
    scene = _box()
    job = rb.write_job(scene, _cam(scene, 0.9, 0.5), tmp_path,
                       engine="eevee", quality=0, width=160, height=120)
    _out, img = _render(job)
    for x, y in ((10, 110), (150, 110), (80, 115)):
        c = img.pixelColor(x, y)
        assert c.blue() - c.red() < 15, (x, y, c.getRgb())


@pytest.mark.slow
@needs_blender
def test_the_styles_sky_shows_in_its_colours(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "sun_toward", lambda scene: (0.0, 0.3, 0.95))
    scene = _box()
    scene.display_style = Style(sky_color=(0.9, 0.85, 0.6))
    job = rb.write_job(scene, _cam(scene, 1.57, 0.12), tmp_path,
                       engine="eevee", quality=0, width=160, height=120,
                       style_sky=True)
    out, img = _render(job)
    assert "INGETRAZO sky style" in out
    c = img.pixelColor(80, 3)                      # the sky above the box
    assert abs(c.red() - 0.9 * 255) < 25 and c.red() > c.blue() + 30, \
        c.getRgb()


@pytest.mark.slow
@needs_blender
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_a_transparent_render_keeps_the_shadow(tmp_path, monkeypatch, engine):
    monkeypatch.setattr(rb, "sun_toward", lambda scene: (0.6, 0.3, 0.74))
    scene = _box()
    job = rb.write_job(scene, _cam(scene), tmp_path, engine=engine,
                       quality=0, width=160, height=120, transparent=True)
    _out, img = _render(job)
    a = np.array([[img.pixelColor(x, y).alpha() for x in range(160)]
                  for y in range(120)])
    assert a[2, 2] == 0 and a[2, 157] == 0         # no sky
    assert a[60, 80] == 255                        # the box
    # The shadow: neither clear nor solid.
    assert ((a > 60) & (a < 250)).sum() > 100


@pytest.mark.slow
@needs_blender
def test_the_render_is_cut_and_the_cut_filled(tmp_path):
    scene = _box()
    sp = SectionPlane(V(1, 1, 1), V(0.6, -0.8, 0), active=True)
    sp.fill = {"color": (0.9, 0.1, 0.1)}
    scene.section_planes.append(sp)
    job = rb.write_job(scene, _cam(scene, -0.6, 0.5), tmp_path,
                       engine="eevee", quality=0, width=160, height=120,
                       section=rb.section_cuts(scene, _chords(scene)))
    out, img = _render(job)
    assert "INGETRAZO section 1 planes, 1 cut, 0 hidden, 1 filled" in out
    red = sum(1 for x in range(160) for y in range(120)
              if (c := img.pixelColor(x, y)).red() > c.green() + 40)
    assert red > 500
