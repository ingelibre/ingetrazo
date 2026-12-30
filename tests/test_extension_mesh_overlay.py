# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``add_mesh_overlay``: an extension's triangles drawn in the 3D view every
frame, with depth and the faces' shade, without touching the model."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QVector3D as V

W, H = 200, 150


@pytest.fixture
def vp():
    from PySide6.QtWidgets import QApplication
    from views.viewport import Viewport
    view = Viewport()
    view.setAttribute(Qt.WA_DontShowOnScreen)
    view.resize(400, 300)
    view.show()
    for _ in range(3):
        QApplication.processEvents()
    if getattr(view, "_gl", None) is None:
        pytest.skip("no OpenGL")
    view.scene.show_axes = False
    view.camera.set_view("top")
    view.camera.fit_to(V(-2, -2, 0), V(2, 2, 0.1))
    yield view
    view.close()


def _pixel(view, x=W // 2, y=H // 2):
    image = view.render_image(W, H, overlays=False).convertToFormat(
        QImage.Format_RGBA8888)
    a = np.frombuffer(image.constBits(), dtype=np.uint8).copy().reshape(
        H, image.bytesPerLine() // 4, 4)[:, :W, :3]
    return a[y, x].astype(int)


TRI = np.array([[[-1, -1, 0.5], [1, -1, 0.5], [0, 1, 0.5]]], dtype=np.float32)


def test_the_triangles_are_drawn_in_their_colour_and_shaded(vp):
    before = _pixel(vp)
    vp._ext_mesh_overlays.append(lambda view: (TRI, (1.0, 0.0, 0.0)))
    r, g, b = _pixel(vp)
    assert r > 200 and g < 30 and b < 30
    assert (r, g, b) != tuple(before)
    # Leaning away from the light, the same red is darker: the faces' shade.
    steep = TRI.copy()
    steep[0, 2, 2] = 6.0
    vp._ext_mesh_overlays[:] = [lambda view: (steep, (1.0, 0.0, 0.0))]
    assert _pixel(vp)[0] < r


def test_the_model_in_front_hides_them(vp):
    vp._ext_mesh_overlays.append(lambda view: (TRI, (1.0, 0.0, 0.0)))
    # A face above the triangle, between it and the camera looking down.
    vp.scene.mesh.add_face([V(-2, -2, 1), V(2, -2, 1), V(2, 2, 1), V(-2, 2, 1)])
    vp.scene.version += 1
    r, g, b = _pixel(vp)
    assert not (r > 200 and g < 30)


def test_none_or_empty_draws_nothing_and_per_triangle_colours_work(vp):
    before = tuple(_pixel(vp))
    vp._ext_mesh_overlays.append(lambda view: None)
    vp._ext_mesh_overlays.append(lambda view: (np.zeros((0, 3, 3)), (1, 0, 0)))
    assert tuple(_pixel(vp)) == before
    two = np.concatenate([TRI, TRI + np.float32([0, 0, 0.1])])
    vp._ext_mesh_overlays[:] = [
        lambda view: (two, np.array([[1, 0, 0], [0, 0, 1]], np.float32))]
    r, g, b = _pixel(vp)
    assert b > 200 and r < 30           # the upper one, in its own colour


def test_per_corner_colours_and_smooth_normals(vp):
    """Since 0.6.6 a provider may give a colour per corner, (T, 3, 3), and
    a normal per corner, ``(triangles, colors, normals)``: the light then
    follows the normals (smooth shading) instead of the triangle's plane."""
    red = (1.0, 0.0, 0.0)
    vp._ext_mesh_overlays.append(lambda view: (TRI, red))
    flat = _pixel(vp)
    up = np.broadcast_to(np.float32([0, 0, 1]), (1, 3, 3))
    vp._ext_mesh_overlays[:] = [lambda view: (TRI, red, up)]
    assert abs(int(_pixel(vp)[0]) - int(flat[0])) <= 2     # the plane's own
    # Normals leaning away from the light: the same flat triangle darker.
    away = np.broadcast_to(np.float32([-0.9, -0.3, 0.3]), (1, 3, 3))
    vp._ext_mesh_overlays[:] = [lambda view: (TRI, red, away)]
    assert _pixel(vp)[0] < flat[0] - 20
    # A colour per corner: red at the bottom two, blue at the top one.
    corners = np.float32([[[1, 0, 0], [1, 0, 0], [0, 0, 1]]])
    vp._ext_mesh_overlays[:] = [lambda view: (TRI, corners, up)]
    low = _pixel(vp, y=int(H * 0.62))
    high = _pixel(vp, y=int(H * 0.38))
    assert low[0] > low[2] and high[2] > low[2]
    # Without normals per-corner colours still work (flat light).
    vp._ext_mesh_overlays[:] = [lambda view: (TRI, corners)]
    assert _pixel(vp, y=int(H * 0.62))[0] > 100


def test_a_provider_that_raises_is_removed_and_the_frame_survives(vp):
    def broken(view):
        raise RuntimeError("boom")
    vp._ext_mesh_overlays.append(broken)
    vp._ext_mesh_overlays.append(lambda view: (TRI, (1.0, 0.0, 0.0)))
    assert _pixel(vp)[0] > 200
    assert broken not in vp._ext_mesh_overlays


def test_extension_app_adds_and_removes(vp):
    from views.extension_api import ExtensionApp
    fn = (lambda view: (TRI, (1.0, 0.0, 0.0)))
    ExtensionApp.add_mesh_overlay.__get__(_Holder(vp))(fn)
    assert fn in vp._ext_mesh_overlays
    ExtensionApp.remove_mesh_overlay.__get__(_Holder(vp))(fn)
    assert fn not in vp._ext_mesh_overlays
    ExtensionApp.remove_mesh_overlay.__get__(_Holder(vp))(fn)   # twice: fine


class _Holder:
    def __init__(self, view):
        self.viewport = view


def test_extension_app_removes_a_2d_overlay(vp):
    from views.extension_api import ExtensionApp
    fn = (lambda view, painter: None)
    ExtensionApp.add_overlay.__get__(_Holder(vp))(fn)
    assert fn in vp._ext_overlays
    ExtensionApp.remove_overlay.__get__(_Holder(vp))(fn)
    assert fn not in vp._ext_overlays
    ExtensionApp.remove_overlay.__get__(_Holder(vp))(fn)        # twice: fine
