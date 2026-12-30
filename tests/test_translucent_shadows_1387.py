# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Translucent shadows (#1387, Shadows ▸ Translucent materials let light
through): glass, a see-through image or a transparent layer casts a shadow
as light as it is transparent, and a cut-out image its outline. Off, the
classic rule stays: under 70 % opacity no shadow, from it a full one."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtGui import QColor, QImage, QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.style import Style  # noqa: E402
from core.sun import ShadowSettings  # noqa: E402

_app = QApplication.instance() or QApplication([])


def test_the_setting_is_kept_and_off_is_not_written():
    assert not ShadowSettings().translucent
    assert "translucent" not in ShadowSettings().to_dict()
    on = ShadowSettings(translucent=True)
    assert on.to_dict()["translucent"] is True
    assert ShadowSettings.from_dict(on.to_dict()).translucent
    assert not ShadowSettings.from_dict({"translucent": "yes"}).translucent
    assert not ShadowSettings.from_dict({}).translucent


def test_the_panel_switches_it(monkeypatch):
    from core.scene import Scene
    from views.tray import ShadowsPanel

    class Viewport:
        scene = Scene()

        def update(self):
            pass

    class Window:
        viewport = Viewport()

    panel = ShadowsPanel(Window())
    sh = Window.viewport.scene.shadows
    version = Window.viewport.scene.version
    assert not panel._translucent.isChecked()
    panel._translucent.setChecked(True)
    assert sh.translucent and Window.viewport.scene.version > version
    sh.translucent = False
    panel.refresh()
    assert not panel._translucent.isChecked()
    panel.close()


# ---- The picture -------------------------------------------------------------

def _pixels(img: QImage):
    a = img.convertToFormat(QImage.Format_RGB32)
    buf = np.frombuffer(a.constBits(), np.uint8).reshape(
        a.height(), a.bytesPerLine())[:, :a.width() * 4]
    return buf.reshape(a.height(), a.width(), 4)[..., :3].astype(float).mean(axis=2)


@pytest.fixture
def view():
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    _app.processEvents()
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        win._saved_version = vp.scene.version
        win.close()
        pytest.skip("no OpenGL context on this platform")
    vp.scene.groups[:] = []
    floor = vp.scene.mesh.add_face([V(4, -10, 0), V(30, -10, 0),
                                    V(30, 10, 0), V(4, 10, 0)])
    floor.attrs["color"] = (1.0, 1.0, 1.0)
    sh = vp.scene.shadows
    sh.enabled, sh.month, sh.day, sh.hour = True, 3, 21, 15
    cam = vp.camera
    cam.set_view("top")
    cam.perspective = False
    cam.target, cam.distance = V(17, 0, 0), 28.0
    vp.scene.display_style = Style(face_mode="textures", sky=False,
                                   edges=False, profiles=False)
    yield vp
    sh.enabled = False
    win._saved_version = vp.scene.version
    win.close()


def _panel(vp, x0, x1, z=3.0, **attrs):
    """A roof panel 3 m up, y -1.5..1.5."""
    f = vp.scene.mesh.add_face([V(x0, -1.5, z), V(x1, -1.5, z),
                                V(x1, 1.5, z), V(x0, 1.5, z)])
    f.attrs.update(attrs)
    return f


def _shadow_of(vp, img, x0, x1, z=3.0):
    """Mean brightness of the middle of the panel's shadow on the floor
    (where no panel hides it), and of the lit floor beside it."""
    sun = vp._sun_dir_now()
    k = z / sun[2]
    cam = vp.camera
    mvp = cam.projection_matrix() * cam.view_matrix()
    h, w = img.shape

    def px(p):
        q = mvp.map(p)
        return int((0.5 - q.y() * 0.5) * h), int((q.x() * 0.5 + 0.5) * w)

    def patch(cx, cy):
        r, c = px(V(cx, cy, 0))
        return img[r - 3:r + 4, c - 3:c + 4]

    cx, cy = (x0 + x1) / 2 - sun[0] * k, -sun[1] * k
    return patch(cx, cy), patch(cx, cy + 6.0)


def _render(vp, translucent):
    vp.scene.shadows.translucent = translucent
    vp.scene.version += 1
    return _pixels(vp.render_image(400, 400, overlays=False))


def test_glass_casts_a_shadow_as_light_as_it_is_transparent(view):
    vp = view
    _panel(vp, 8, 11, color=(0.2, 0.6, 0.3), opacity=0.5)
    _panel(vp, 16, 19, color=(0.2, 0.6, 0.3))
    vp.scene.version += 1
    off, on = _render(vp, False), _render(vp, True)
    glass_off, lit = _shadow_of(vp, off, 8, 11)
    glass_on, lit_on = _shadow_of(vp, on, 8, 11)
    solid_off, _ = _shadow_of(vp, off, 16, 19)
    solid_on, _ = _shadow_of(vp, on, 16, 19)
    # Off: the classic rule — half-transparent glass casts nothing.
    assert abs(glass_off.mean() - lit.mean()) < 2
    # On: half way between the lit floor and a solid's shadow...
    full = lit_on.mean() - solid_on.mean()
    assert full > 40
    part = (lit_on.mean() - glass_on.mean()) / full
    assert 0.35 < part < 0.65, part
    # ...in an even tone (the dither is averaged away), and a solid casts
    # just as before.
    assert glass_on.std() < 8, glass_on.std()
    assert np.array_equal(solid_on, solid_off)


def test_a_solid_scene_casts_the_same_with_the_setting_on(view):
    """Nothing translucent: the switch changes no pixel."""
    vp = view
    _panel(vp, 10, 14, color=(0.2, 0.6, 0.3))
    vp.scene.version += 1
    assert np.array_equal(_render(vp, False), _render(vp, True))


@pytest.fixture
def images(tmp_path):
    half = QImage(8, 8, QImage.Format.Format_RGBA8888)
    half.fill(QColor(40, 160, 60, 128))           # see-through everywhere
    cut = QImage(64, 8, QImage.Format.Format_RGBA8888)
    cut.fill(QColor(40, 160, 60, 255))
    for x in range(32):                            # its left half cut away
        for y in range(8):
            cut.setPixelColor(x, y, QColor(0, 0, 0, 0))
    out = {}
    for name, img in (("half", half), ("cut", cut)):
        out[name] = str(tmp_path / f"{name}.png")
        img.save(out[name])
    return out


def test_a_see_through_image_casts_a_lighter_shadow(view, images):
    vp = view
    _panel(vp, 8, 11, texture={"path": images["half"], "sw": 3.0, "sh": 3.0})
    _panel(vp, 16, 19, color=(0.2, 0.6, 0.3))
    vp.scene.version += 1
    off, on = _render(vp, False), _render(vp, True)
    img_off, _lit = _shadow_of(vp, off, 8, 11)
    img_on, lit = _shadow_of(vp, on, 8, 11)
    solid, _ = _shadow_of(vp, on, 16, 19)
    full = lit.mean() - solid.mean()
    # Off: half alpha casts a full shadow; on, about half of one.
    assert abs(img_off.mean() - solid.mean()) < 3
    part = (lit.mean() - img_on.mean()) / full
    assert 0.3 < part < 0.7, part


def test_a_cut_out_image_casts_its_outline(view, images):
    vp = view
    # 6 m wide, from x = 12 (u = 2): the image once across, its left
    # 3 m cut away; 6 m up, so both halves' shadows fall clear of it.
    _panel(vp, 12, 18, z=6.0,
           texture={"path": images["cut"], "sw": 6.0, "sh": 3.0})
    vp.scene.version += 1
    on = _render(vp, True)
    holed, lit = _shadow_of(vp, on, 12.5, 14.5, z=6.0)
    solid, _ = _shadow_of(vp, on, 15.5, 17.5, z=6.0)
    assert abs(holed.mean() - lit.mean()) < 3
    assert lit.mean() - solid.mean() > 40
