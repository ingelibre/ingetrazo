# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A parallel view rendered by Blender frames what the 3D view frames (and
what the outlines drawn from IngeTrazo's own camera frame): the same height
whatever the picture's shape, and what lies behind the eye too, as the 3D
view shows it. Marco's plaza (05-12): with a wide picture the render came
out 1.5 times smaller than its outlines, and a band at the bottom showed the
underside of the ground where the camera stood below it."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.camera import OrbitCamera  # noqa: E402
from core.scene import Scene  # noqa: E402

W, H = 192, 96

_no_blender = pytest.mark.skipif(shutil.which("blender") is None,
                                 reason="no Blender on this machine")


def _red_box():
    scene = Scene()
    V = QVector3D
    pts = [V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0),
           V(0, 0, 2), V(2, 0, 2), V(2, 2, 2), V(0, 2, 2)]
    for loop in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        scene.mesh.add_face([pts[i] for i in loop])
    for f in scene.mesh.faces:
        f.attrs["color"] = (0.9, 0.05, 0.05)
    return scene, pts


def _parallel_camera(scene):
    cam = OrbitCamera()
    cam.set_aspect(W, H)
    cam.yaw, cam.pitch = -1.0, 0.4
    lo, hi = scene.bounds()
    cam.fit_to(lo, hi)
    cam.perspective = False
    return cam


def _render(scene, cam, tmp_path):
    job = rb.write_job(scene, cam, tmp_path, engine="cycles", quality=0,
                       width=W, height=H)
    run = subprocess.run(rb.command(rb.find_blender(), job),
                         capture_output=True, text=True, env=rb.clean_env(),
                         timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    from PySide6.QtGui import QImage
    return QImage(str(tmp_path / "render.png"))


def _red_box_pixels(image):
    """The bounding box (x0, y0, x1, y1) of the red pixels."""
    xs, ys = [], []
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.red() > 40 and c.red() > 1.6 * c.green() and c.red() > 1.6 * c.blue():
                xs.append(x)
                ys.append(y)
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def _projected(cam, pts):
    """Where the 3D view puts ``pts`` in a W×H picture."""
    m = cam.projection_matrix() * cam.view_matrix()
    xs, ys = [], []
    for p in pts:
        q = m.map(p)
        xs.append((q.x() * 0.5 + 0.5) * W)
        ys.append((0.5 - q.y() * 0.5) * H)
    return min(xs), min(ys), max(xs), max(ys)


def test_a_parallel_view_tells_blender_how_far_behind_the_eye_it_reaches():
    scene, _pts = _red_box()
    cam = _parallel_camera(scene)
    d = rb.camera_dict(cam)
    depth = cam.parallel_depth()
    assert d["near"] == pytest.approx(-depth)
    assert d["far"] == pytest.approx(depth)
    cam.clip_near, cam.clip_far = 1.5, 30.0            # Camera ▸ clipping
    d = rb.camera_dict(cam)
    assert (d["near"], d["far"]) == pytest.approx((1.5, 30.0))
    cam.perspective = True                              # unchanged
    assert rb.camera_dict(cam)["near"] > 0.0


@pytest.mark.slow
@_no_blender
def test_a_wide_parallel_render_frames_what_the_view_frames(tmp_path):
    """The camera is fitted to the picture's height: its parallel scale is
    the height the view shows, not that times the picture's shape."""
    scene, pts = _red_box()
    cam = _parallel_camera(scene)
    got = _red_box_pixels(_render(scene, cam, tmp_path))
    want = _projected(cam, pts)
    assert got is not None
    for g, w in zip(got, want):
        assert g == pytest.approx(w, abs=3.0), (got, want)


@pytest.mark.slow
@_no_blender
def test_a_parallel_render_shows_what_lies_behind_the_eye(tmp_path):
    """The 3D view's parallel projection shows what is behind the eye; so
    does the render (its camera stands back): here the whole box is."""
    scene, _pts = _red_box()
    cam = _parallel_camera(scene)
    centre = QVector3D(1.0, 1.0, 1.0)
    cam.fov_deg = 90.0
    cam.target = centre + cam.forward() * 3.0          # the eye 2 m past the box
    cam.distance = 1.0
    eye = cam.eye()
    assert QVector3D.dotProduct(centre - eye, cam.forward()) < -1.8
    job_cam = rb.camera_dict(cam)
    assert job_cam["near"] < -2.0
    image = _render(scene, cam, tmp_path)
    c = image.pixelColor(W // 2, H // 2)
    assert c.red() > 1.6 * c.green() and c.red() > 1.6 * c.blue(), c.name()
    assert json.loads((tmp_path / "job.json").read_text())["camera"]["near"] < -2.0
