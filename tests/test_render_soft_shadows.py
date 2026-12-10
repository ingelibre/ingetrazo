# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender follows the soft sun shadows of the view (#1587):
Slight, Moderate and Strong in the Shadows panel soften the render's
shadows as much, through the size of the sun's disc; off keeps the real
sun's crisp shadows, as before."""
from __future__ import annotations

import json
import math
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.sun import ShadowSettings  # noqa: E402
from views.viewport import SOFT_SHADOW_SPREAD  # noqa: E402

SCRIPT = (Path(__file__).resolve().parents[1]
          / "resources" / "blender" / "render_scene.py")


def _scene():
    scene = Scene()
    scene.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0)])
    return scene


def _cam(scene):
    cam = OrbitCamera()
    cam.set_aspect(320, 180)
    lo, hi = scene.bounds()
    cam.fit_to(lo, hi)
    return cam


def test_the_sun_grows_with_each_level():
    assert rb.sun_angle(0) == rb.SUN_DISC == 0.53
    assert rb.sun_angle(None) == 0.53
    assert rb.sun_angle("nonsense") == 0.53
    angles = [rb.sun_angle(SOFT_SHADOW_SPREAD[k]) for k in (1, 2, 3)]
    assert angles == sorted(angles) and angles[0] > 0.53
    # The view's penumbra opens by the spread to each side per metre; a
    # sun of angle θ opens it by θ: θ = 2 × spread.
    for level, angle in zip((1, 2, 3), angles):
        assert math.radians(angle) == pytest.approx(
            2 * SOFT_SHADOW_SPREAD[level], abs=1e-4)


def test_the_job_carries_the_sun_angle(tmp_path):
    scene = _scene()
    plain = json.loads(rb.write_job(scene, _cam(scene), tmp_path / "a")
                       .read_text(encoding="utf-8"))
    assert plain["sun_angle"] == 0.53
    soft = json.loads(rb.write_job(
        scene, _cam(scene), tmp_path / "b",
        soft_spread=SOFT_SHADOW_SPREAD[3]).read_text(encoding="utf-8"))
    assert soft["sun_angle"] == rb.sun_angle(SOFT_SHADOW_SPREAD[3])


# ---- inside Blender ----------------------------------------------------------------
class _Vector:
    def __init__(self, v):
        self.v = tuple(v)

    def normalized(self):
        return self

    def to_track_quat(self, *_a):
        return types.SimpleNamespace(to_euler=lambda: (0.0, 0.0, 0.0))


@pytest.fixture
def script(monkeypatch):
    """render_scene.py with a stand-in for Blender's own modules."""
    made = []

    def new_light(name, type):                  # noqa: A002 - Blender's name
        light = types.SimpleNamespace(name=name, type=type,
                                      use_shadow_jitter=False)
        made.append(light)
        return light

    bpy = types.ModuleType("bpy")
    bpy.data = types.SimpleNamespace(
        lights=types.SimpleNamespace(new=new_light),
        objects=types.SimpleNamespace(
            new=lambda name, data: types.SimpleNamespace(data=data)))
    mathutils = types.ModuleType("mathutils")
    mathutils.Vector = _Vector
    mathutils.Matrix = object
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setitem(sys.modules, "mathutils", mathutils)
    source = SCRIPT.read_text(encoding="utf-8").rstrip()
    assert source.endswith("main()")
    source = source[:-len("main()")]          # its functions, not a render
    mod = types.ModuleType("render_scene_under_test")
    exec(compile(source, str(SCRIPT), "exec"), mod.__dict__)
    scene = types.SimpleNamespace(collection=types.SimpleNamespace(
        objects=types.SimpleNamespace(link=lambda obj: None)))
    return mod, scene, made


def test_blender_gives_the_sun_that_disc(script):
    mod, scene, made = script
    mod.add_sun(scene, (0, 0, 1), 3.0, rb.sun_angle(SOFT_SHADOW_SPREAD[2]))
    assert math.degrees(made[-1].angle) == pytest.approx(
        rb.sun_angle(SOFT_SHADOW_SPREAD[2]))
    assert made[-1].use_shadow_jitter           # or EEVEE keeps it crisp
    mod.add_sun(scene, (0, 0, 1), 3.0)          # an older job: the real sun
    assert not made[-1].use_shadow_jitter
    assert math.degrees(made[-1].angle) == pytest.approx(0.53)


def test_the_script_reads_the_angle_from_the_job():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'job.get("sun_angle", 0.53)' in text


@pytest.mark.slow
@pytest.mark.skipif(rb.find_blender() is None,
                    reason="no Blender on this machine")
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_a_real_render_softens_the_shadow(tmp_path, engine):
    """A slab 2 m over the ground: with Strong, many more pixels lie between
    the light and the shade than with the soft shadows off. EEVEE drew both
    the same until its light jittered."""
    import subprocess
    from PySide6.QtGui import QImage
    scene = Scene()
    for z, r in ((0.0, 4.0), (2.0, 0.7)):
        scene.mesh.add_face([V(-r, -r, z), V(r, -r, z), V(r, r, z),
                             V(-r, r, z)])
    # Mid-morning: the shadow falls beside the slab, not hidden under it.
    scene.shadows = ShadowSettings(month=3, day=21, hour=9, minute=30)
    cam = _cam(scene)
    cam.yaw, cam.pitch = -1.2, 0.8
    cam.distance *= 0.6
    pictures = []
    for level in (0, 3):
        work = tmp_path / str(level)
        job = rb.write_job(scene, cam, work, engine=engine, quality=0,
                           width=320, height=180,
                           soft_spread=SOFT_SHADOW_SPREAD.get(level, 0.0))
        run = subprocess.run(rb.command(rb.find_blender(), job),
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             env=rb.clean_env(), timeout=600)
        assert run.returncode == 0, run.stdout[-2000:]
        pictures.append(QImage(str(work / "render.png")))
    crisp, soft = pictures
    changed = sum(
        abs(crisp.pixelColor(x, y).lightness()
            - soft.pixelColor(x, y).lightness()) > 8
        for x in range(crisp.width()) for y in range(crisp.height()))
    assert changed > 100


# ---- the Render tab -------------------------------------------------------------
@pytest.fixture
def window(monkeypatch, tmp_path):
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
    for dock in win._extension_docks:
        panel = dock.widget()
        if hasattr(panel, "_sync"):
            panel._sync.stop()
    win._saved_version = win.viewport.scene.version
    win.close()


def _panel(win):
    for dock in win._extension_docks:
        w = dock.widget()
        if type(w).__name__ == "RenderPanel":
            return w
    raise AssertionError("no Render tab in the side tray")


def test_the_tab_says_how_soft_and_sends_it(window, monkeypatch, tmp_path):
    panel = _panel(window)
    vp = window.viewport
    monkeypatch.setattr(rb, "sun_toward", lambda scene: (0.3, -0.4, 0.86))
    vp._soft_shadows = 0
    panel._update_sun()
    assert "Sharp shadows" in panel._sun.text()
    key = panel._sync_scene_key()
    vp._soft_shadows = 3
    panel._update_sun()
    assert "Soft shadows: Strong" in panel._sun.text()
    # «Sync with the view» loads the scene again with the new sun.
    assert panel._sync_scene_key() != key
    sent = {}
    real = rb.write_job

    class Stop(Exception):
        """Raised where Blender would be launched."""

    def spy(*args, **kw):
        sent.update(kw)
        return real(*args, **kw)

    def no_launch(*_a, **_k):
        raise Stop
    import importlib
    mod = importlib.import_module(type(panel).__module__)
    monkeypatch.setattr(mod, "_work_dir", lambda: tmp_path / "work")
    monkeypatch.setattr(rb, "write_job", spy)
    monkeypatch.setattr(rb, "command", no_launch)
    panel._found = rb.BlenderFound(["/x/blender"], "/x/blender")
    panel._proc = None
    with pytest.raises(Stop):
        panel._start()
    assert sent["soft_spread"] == SOFT_SHADOW_SPREAD[3]
