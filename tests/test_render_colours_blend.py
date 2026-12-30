# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender, from a user report:

- the colours reached Blender as the screen shows them (sRGB), which
  Blender reads as linear light: a red of 200, 50, 50 rendered pink;
- «Also keep the .blend file» left it in the cache folder: «Save image…»
  now takes it along, without replacing one that is there unasked."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from PySide6.QtGui import QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.paths import app_root  # noqa: E402
from core.scene import Scene  # noqa: E402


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


# ---- Colours in linear light (a user report) -----------------------------------

def test_the_render_gets_its_colours_in_linear_light(tmp_path):
    scene = _wall()
    rb.write_job(scene, _cam(scene), tmp_path)
    (mat,) = [m for m in _glb_materials(tmp_path / "model.glb")]
    got = mat["pbrMetallicRoughness"]["baseColorFactor"][:3]
    assert got == pytest.approx([rb.srgb_to_linear(c) for c in
                                 (200 / 255, 50 / 255, 50 / 255)], abs=1e-5)


def test_a_glb_for_other_programs_keeps_its_colours(tmp_path):
    from formats.gltf import save_glb
    scene = _wall((0.1, 0.5, 0.9))
    save_glb(scene, tmp_path / "m.glb")
    (mat,) = _glb_materials(tmp_path / "m.glb")
    assert mat["pbrMetallicRoughness"]["baseColorFactor"][:3] == \
        pytest.approx([0.1, 0.5, 0.9])


def test_save_image_takes_the_blend_along(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    panel = _panel(window)
    work = tmp_path / "work"
    work.mkdir()
    (work / "render.png").write_bytes(b"png")
    (work / "render.blend").write_bytes(b"blend")
    panel._made = []
    panel._copy_out(work / "render.png", tmp_path / "house.png", False)
    assert (tmp_path / "house.blend").read_bytes() == b"blend"
    # Never over a .blend that is there without asking.
    (tmp_path / "house.blend").write_bytes(b"mine")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.No)
    panel._copy_out(work / "render.png", tmp_path / "house.png", False)
    assert (tmp_path / "house.blend").read_bytes() == b"mine"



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


needs_blender = pytest.mark.skipif(shutil.which("blender") is None,
                                   reason="no Blender on this machine")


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


def _render(job):
    run = subprocess.run(rb.command(rb.find_blender(), job),
                         capture_output=True, text=True, env=rb.clean_env(),
                         timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    assert "INGETRAZO done" in run.stdout, run.stdout[-2000:]
    return run.stdout, QImage(str(job.parent / "render.png"))


@pytest.mark.slow
@needs_blender
def test_a_red_renders_red_not_pink(tmp_path):
    scene = _wall()
    job = rb.write_job(scene, _Eye((0, -6, 1.5), (0, 0, 1.5), 40), tmp_path,
                       engine="eevee", quality=0, width=96, height=72,
                       ambience="overcast", ground=False)
    _out, img = _render(job)
    c = img.pixelColor(48, 36)
    # Sent as it shows on screen it came out pink: (171, 90, 89).
    assert c.red() > 4 * c.green(), c.getRgb()
