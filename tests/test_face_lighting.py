# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Styles ▸ Faces ▸ Lighting (#606, #1273, #1248): the faces lit from
above as always, from the camera — a face seen head-on in its true colour,
an oblique one darker — or not at all, white faces white. The default
style keeps its look and its bytes; cast shadows draw over any of them."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.style import Style  # noqa: E402

_app = QApplication.instance() or QApplication([])


# ---- The style ---------------------------------------------------------------

def test_the_lighting_is_kept_and_the_default_is_not_written():
    assert Style().face_lighting == "default"
    assert "face_lighting" not in Style().to_dict()
    for light in ("camera", "none"):
        style = Style(face_lighting=light)
        assert style.to_dict()["face_lighting"] == light
        assert Style.from_dict(style.to_dict()).face_lighting == light
        assert style.copy().face_lighting == light
    assert Style.from_dict({"face_lighting": "disco"}).face_lighting == "default"
    assert Style.from_dict({"face_lighting": 3}).face_lighting == "default"


def test_mixing_faces_brings_the_lighting_along():
    from core.style_mix import mix_style_category
    mixed = mix_style_category(Style(), Style(face_lighting="none"), "faces")
    assert mixed.face_lighting == "none"
    edges = mix_style_category(Style(), Style(face_lighting="none"), "edges")
    assert edges.face_lighting == "default"


def test_unlit_faces_without_material_take_the_front_colour_itself():
    """The warm cardstock is the fixed light's look; unlit, a face wearing
    no material is the Front color as picked — white paper by default."""
    from views.viewport._support import _front_tint
    assert _front_tint(Style()) is None
    assert _front_tint(Style(face_lighting="none")) == (1.0, 1.0, 1.0)
    assert _front_tint(Style(face_lighting="camera",
                             front_color=(0.5, 0.25, 1.0))) == (0.5, 0.25, 1.0)
    # Hidden line and Monochrome paint the Front color flat anyway.
    assert _front_tint(Style(face_mode="hidden_line", face_lighting="none")) is None


def test_the_panel_sets_the_lighting(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from core import style as library
    from core.scene import Scene
    from views.tray import StylesPanel

    monkeypatch.setattr(library, "_settings", lambda: QSettings(
        str(tmp_path / "styles.ini"), QSettings.IniFormat))

    class Viewport:
        scene = Scene()

        def update(self):
            pass

    class Window:
        viewport = Viewport()

        def _sync_style_menu(self):
            panel.refresh()

    window = Window()
    panel = StylesPanel(window)
    style = window.viewport.scene.display_style
    assert panel._face_lighting.currentData() == "default"
    assert panel._face_lighting.isEnabled()
    panel._face_lighting.setCurrentIndex(panel._face_lighting.findData("none"))
    assert style.face_lighting == "none"
    # Another control's edit keeps it.
    panel._shadow_outline.setChecked(True)
    assert style.face_lighting == "none"
    panel._mode.setCurrentIndex(panel._mode.findData("hidden_line"))
    assert not panel._face_lighting.isEnabled()
    panel.close()


# ---- The picture -------------------------------------------------------------

def _box(mesh, x0, x1, y0, y1, z0, z1):
    c = [V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0),
         V(x0, y0, z1), V(x1, y0, z1), V(x1, y1, z1), V(x0, y1, z1)]
    return [mesh.add_face([c[i] for i in q])
            for q in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                      (2, 3, 7, 6), (3, 0, 4, 7))]


def _pixels(img: QImage):
    a = img.convertToFormat(QImage.Format_RGB32)
    buf = np.frombuffer(a.constBits(), np.uint8).reshape(
        a.height(), a.bytesPerLine())[:, :a.width() * 4]
    return buf.reshape(a.height(), a.width(), 4)[..., [2, 1, 0]].astype(int).copy()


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
    yield vp
    vp.scene.shadows.enabled = False
    win._saved_version = vp.scene.version
    win.close()


def _look(vp, size=300, **style):
    vp.scene.display_style = Style(face_mode=style.pop("face_mode", "textures"),
                                   sky=False, edges=False, profiles=False, **style)
    vp.scene.version += 1
    return _pixels(vp.render_image(size, size, overlays=False))


def _at(vp, img, p):
    """The pixel the world point ``p`` lands on."""
    cam = vp.camera
    q = (cam.projection_matrix() * cam.view_matrix()).map(p)
    h, w = img.shape[:2]
    return tuple(img[int((0.5 - q.y() * 0.5) * h), int((q.x() * 0.5 + 0.5) * w)])


def _front_scene(vp):
    """A box with no material at x -2..2 and one painted white at 3..5,
    their fronts (y = -1) facing a front camera head-on."""
    _box(vp.scene.mesh, -2, 2, -1, 1, 0, 3)
    white = _box(vp.scene.mesh, 3, 5, -1, 1, 0, 3)
    red = _box(vp.scene.mesh, 6, 7, -1, 1, 0, 3)
    for f in white:
        f.attrs["color"] = (1.0, 1.0, 1.0)
    for f in red:
        f.attrs["color"] = (1.0, 0.0, 0.0)
    vp.scene.version += 1
    cam = vp.camera
    cam.set_view("front")
    cam.perspective = False
    cam.target, cam.distance = V(2.5, 0, 1.5), 14.0


def test_a_white_wall_seen_head_on_is_white_lit_from_the_camera_or_unlit(view):
    vp = view
    _front_scene(vp)
    bare, white, red = V(0, -1, 1.5), V(4, -1, 1.5), V(6.5, -1, 1.5)
    # As always: the fixed light from above greys a wall to 0.72.
    img = _look(vp)
    shade = vp._shade_factor(V(0, -1, 0))
    assert _at(vp, img, white) == (round(shade * 255),) * 3
    assert _at(vp, img, bare)[0] < 190
    for light in ("camera", "none"):
        img = _look(vp, face_lighting=light)
        assert _at(vp, img, white) == (255, 255, 255), light
        assert _at(vp, img, bare) == (255, 255, 255), light
        assert _at(vp, img, red) == (255, 0, 0), light


def test_the_default_style_draws_as_before(view):
    """``face_lighting`` left alone is not a uniform of the frame: the
    picture is the one an explicit "default" gives, pixel for pixel."""
    vp = view
    _front_scene(vp)
    vp.camera.set_view("iso")
    implicit = _look(vp)
    explicit = _look(vp, face_lighting="default")
    assert np.array_equal(implicit, explicit)
    lit = _look(vp, face_lighting="camera")
    assert not np.array_equal(implicit, lit)


def test_from_the_camera_an_oblique_face_is_darker_unlit_it_is_not(view):
    vp = view
    box = _box(vp.scene.mesh, -1, 1, -1, 1, 0, 2)
    for f in box:
        f.attrs["color"] = (1.0, 1.0, 1.0)
    vp.scene.version += 1
    cam = vp.camera
    cam.perspective = False
    cam.target, cam.distance = V(0, 0, 1), 9.0
    cam.yaw, cam.pitch = -1.25, 0.15   # the front almost head-on, the side oblique
    img = _look(vp, face_lighting="camera")
    front, side = _at(vp, img, V(0, -1, 1)), _at(vp, img, V(1, 0, 1))
    assert front[0] > 240 and side[0] < front[0] - 40, (front, side)
    assert side[0] >= 0.55 * 255 - 2                  # never under the floor
    img = _look(vp, face_lighting="none")
    assert _at(vp, img, V(0, -1, 1)) == _at(vp, img, V(1, 0, 1)) == (255, 255, 255)


def test_textured_faces_show_the_image_itself_unlit(view, tmp_path):
    vp = view
    path = tmp_path / "tile.png"
    img = QImage(8, 8, QImage.Format.Format_RGBA8888)
    img.fill(QColor(200, 120, 40))
    img.save(str(path))
    for f in _box(vp.scene.mesh, -1, 1, -1, 1, 0, 2):
        f.attrs["texture"] = {"path": str(path), "sw": 1.0, "sh": 1.0}
    vp.scene.version += 1
    cam = vp.camera
    cam.set_view("front")
    cam.perspective = False
    cam.target, cam.distance = V(0, 0, 1), 6.0
    before = _at(vp, _look(vp), V(0, -1, 1))
    assert before[0] < 160
    got = _at(vp, _look(vp, face_lighting="none"), V(0, -1, 1))
    assert all(abs(a - b) <= 2 for a, b in zip(got, (200, 120, 40))), got


def test_a_turned_component_copy_is_unlit_too(view):
    from core.group import Group
    from core.mesh import Mesh
    vp = view
    proto = Mesh()
    for f in _box(proto, 0, 1, 0, 1, 0, 1):
        f.attrs["color"] = (1.0, 1.0, 1.0)
    far = Group(proto, "lejos")
    far.xform = QMatrix4x4()
    far.xform.translate(0, 500, 0)
    inst = Group(proto, "copia")
    inst.xform = QMatrix4x4()
    inst.xform.rotate(40.0, 1, 0, 0)
    vp.scene.groups += [far, inst]
    vp.scene.version += 1
    assert vp._instanced_eligible(inst)
    cam = vp.camera
    cam.target, cam.distance = V(0.5, 0.3, 0.6), 6.0
    cam.set_view("iso")
    img = _look(vp, face_lighting="none")
    centre = _at(vp, img, inst.xform.map(V(0.5, 0.5, 1.0)))
    assert centre == (255, 255, 255), centre


def test_unlit_faces_keep_the_cast_shadows(view):
    """#1273: white faces, shadows kept — the sun side stays paper white,
    the ground under the shadow and the far side take the shade."""
    vp = view
    floor = vp.scene.mesh.add_face([V(-8, -8, 0), V(8, -8, 0),
                                    V(8, 8, 0), V(-8, 8, 0)])
    floor.attrs["color"] = (1.0, 1.0, 1.0)
    for f in _box(vp.scene.mesh, -1, 1, -1, 1, 0, 3):
        f.attrs["color"] = (1.0, 1.0, 1.0)
    vp.scene.shadows.enabled = True
    vp.scene.shadows.hour = 16
    vp.scene.version += 1
    cam = vp.camera
    cam.set_view("top")
    cam.perspective = False
    cam.target, cam.distance = V(0, 0, 0), 20.0
    img = _look(vp, face_lighting="none")
    sun = vp._sun_dir_now()
    assert sun is not None and sun[2] > 0.1
    roof = _at(vp, img, V(0, 0, 3))
    assert roof == (255, 255, 255), roof
    # Behind the box, away from the sun: in its shadow.
    away = V(-sun[0], -sun[1], 0)
    away = away.normalized() * 2.5
    shaded = _at(vp, img, away)
    lit = _at(vp, img, V(-away.x(), -away.y(), 0))
    assert lit == (255, 255, 255), lit
    assert shaded[0] < 200, shaded
