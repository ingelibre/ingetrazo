# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The style's shadow look (Styles ▸ Faces): cast shadows filled plain or
hatched as in a sketch, and an outline along their edge — live and in an
export with defined shadows."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtGui import QImage, QVector3D
from PySide6.QtWidgets import QApplication

from core.style import Style

_app = QApplication.instance() or QApplication([])
V = QVector3D
WIDTH = 640


# ---- The style ---------------------------------------------------------------

def test_the_shadow_look_is_kept_and_old_styles_stay_as_they_were():
    style = Style(name="Sketch", shadow_fill="hatch", shadow_hatch_spacing=9,
                  shadow_outline=True, shadow_outline_width=3, shadow_hatch_angle=135,
                  shadow_hatch_width=2, shadow_linetype="dashed")
    assert Style.from_dict(style.to_dict()).to_dict() == style.to_dict()
    plain = Style()
    assert plain.shadow_fill == "plain" and not plain.shadow_outline
    assert not {"shadow_fill", "shadow_hatch_spacing", "shadow_outline",
                "shadow_outline_width", "shadow_hatch_angle", "shadow_hatch_width",
                "shadow_linetype"} & set(plain.to_dict())
    assert plain.shadow_hatch_angle == 58 and plain.shadow_linetype == "continuous"
    assert Style.from_dict({"shadow_fill": "hand"}).shadow_fill == "hand"
    odd = Style.from_dict({"shadow_fill": "watercolour?", "shadow_hatch_spacing": 999,
                           "shadow_outline_width": -4})
    assert odd.shadow_fill == "plain"
    assert odd.shadow_hatch_spacing == 30 and odd.shadow_outline_width == 1
    wild = Style.from_dict({"shadow_hatch_angle": 500, "shadow_hatch_width": 0,
                            "shadow_linetype": 7})
    assert wild.shadow_hatch_angle == 179 and wild.shadow_hatch_width == 1
    assert wild.shadow_linetype == "continuous"


def test_mixing_faces_brings_the_shadow_look_along():
    from core.style_mix import mix_style_category
    source = Style(shadow_fill="hatch", shadow_outline=True, shadow_outline_width=4)
    mixed = mix_style_category(Style(), source, "faces")
    assert mixed.shadow_fill == "hatch" and mixed.shadow_outline
    assert mixed.shadow_outline_width == 4


def test_the_panel_rows_apply_live_and_follow_their_switches(tmp_path, monkeypatch):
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
    assert not panel._shadow_spacing.isEnabled()
    assert not panel._shadow_outline_width.isEnabled()
    assert not panel._shadow_angle.isEnabled() and not panel._shadow_linetype.isEnabled()
    panel._shadow_fill.setCurrentIndex(panel._shadow_fill.findData("hatch"))
    panel._shadow_angle.setValue(120)
    panel._shadow_line_width.setValue(3)
    panel._shadow_linetype.setCurrentIndex(panel._shadow_linetype.findData("dotted"))
    assert style.shadow_hatch_angle == 120 and style.shadow_hatch_width == 3
    assert style.shadow_linetype == "dotted"
    panel._shadow_spacing.setValue(11)
    panel._shadow_outline.setChecked(True)
    panel._shadow_outline_width.setValue(3)
    assert style.shadow_fill == "hatch" and style.shadow_hatch_spacing == 11
    assert style.shadow_outline and style.shadow_outline_width == 3
    assert panel._shadow_spacing.isEnabled() and panel._shadow_outline_width.isEnabled()
    panel._shadow_fill.setCurrentIndex(panel._shadow_fill.findData("plain"))
    panel.refresh()
    assert style.shadow_hatch_spacing == 11 and not panel._shadow_spacing.isEnabled()
    assert not panel._shadow_angle.isEnabled()
    # The outline still draws with the line type.
    assert panel._shadow_linetype.isEnabled()
    panel.close()


def test_only_faces_turned_from_the_sun_are_marked_as_their_own_shade():
    from core.camera import OrbitCamera
    from core.scene import Scene
    from core.vista_caras import view_faces
    scene = Scene()
    _box(scene.mesh, -1, 1, -1, 1, 0, 3)
    scene.shadows.enabled = True
    cam = OrbitCamera()
    cam.perspective = False
    cam.target = V(0, 0, 1.0)
    cam.distance, cam.yaw, cam.pitch = 18.0, -1.2, 0.6
    faces = view_faces(scene, cam, as_view=True, textures=False, materials=True,
                       shadows=True)
    own = [f for f in faces if f.extra.get("turned_from_sun")]
    lit = [f for f in faces if f.extra.get("world") is not None
           and not f.extra.get("turned_from_sun")]
    assert own and lit


# ---- The picture -------------------------------------------------------------

def _box(mesh, x0, x1, y0, y1, z0, z1):
    c = [V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0),
         V(x0, y0, z1), V(x1, y0, z1), V(x1, y1, z1), V(x0, y1, z1)]
    for q in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
              (2, 3, 7, 6), (3, 0, 4, 7)):
        mesh.add_face([c[i] for i in q])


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
    _box(vp.scene.mesh, -1, 1, -1, 1, 0, 3)
    vp.scene.version += 1
    vp.scene.shadows.enabled = True
    vp.scene.shadows.hour = 17          # a long shadow, late in the day
    cam = vp.camera
    cam.perspective = False
    cam.target = V(0, 0, 1.0)
    cam.distance, cam.yaw, cam.pitch = 18.0, -1.2, 0.6
    yield vp
    vp.scene.shadows.enabled = False
    win._saved_version = vp.scene.version
    win.close()


def _ink(img):
    """Pixels inked in the (black) edge colour."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    buf = np.frombuffer(img.constBits(), np.uint8).reshape(
        img.height(), img.bytesPerLine())[:, :img.width() * 4]
    rgb = buf.reshape(img.height(), img.width(), 4)[..., :3].astype(float)
    return int((rgb.max(axis=2) < 70).sum())


@pytest.mark.parametrize("defined", [False, True])
def test_hatching_and_outline_ink_the_cast_shadow(view, defined):
    vp = view

    def ink(**look):
        vp.scene.display_style = Style(face_mode="shaded", sky=False,
                                       edge_color=(0.0, 0.0, 0.0), **look)
        vp.scene.version += 1
        return _ink(vp.render_image(WIDTH, sharp_shadows=True, defined_shadows=defined))

    plain = ink()
    hatched = ink(shadow_fill="hatch", shadow_hatch_spacing=5)
    outlined = ink(shadow_outline=True, shadow_outline_width=2)
    assert hatched > plain + 250, (plain, hatched)
    assert outlined > plain + 100, (plain, outlined)
    # Wider hatching, less ink.
    assert ink(shadow_fill="hatch", shadow_hatch_spacing=20) < hatched


def test_a_face_turned_from_the_sun_is_hatched_too(view):
    """Its own shade: hatched as well (sparser than a cast shadow), seen
    straight on so no ground — and no cast shadow — is in the picture."""
    vp = view
    vp.render_image(WIDTH)                       # the sun for this scene
    sun = vp._sun_dir_now()
    assert sun is not None
    cam = vp.camera
    for name in ("front", "back", "left", "right"):
        cam.set_view(name)
        cam.perspective = False
        facing = -cam.forward()
        if facing.x() * sun[0] + facing.y() * sun[1] + facing.z() * sun[2] < -0.2:
            break
    else:
        pytest.skip("no side of the box is turned from this sun")
    cam.target = V(0, 0, 1.5)
    cam.distance = 2.5                           # the face fills the view

    def ink(**look):
        vp.scene.display_style = Style(face_mode="shaded", sky=False,
                                       edge_color=(0.0, 0.0, 0.0), **look)
        vp.scene.version += 1
        return _ink(vp.render_image(WIDTH, sharp_shadows=True))

    plain = ink()
    assert ink(shadow_fill="hatch", shadow_hatch_spacing=5) > plain + 1000


@pytest.mark.parametrize("defined", [False, True])
def test_the_shadow_lines_take_their_width_line_type_and_direction(view, defined):
    vp = view

    def picture(**look):
        vp.scene.display_style = Style(face_mode="shaded", sky=False,
                                       edge_color=(0.0, 0.0, 0.0), shadow_fill="hatch",
                                       shadow_hatch_spacing=6, **look)
        vp.scene.version += 1
        return vp.render_image(WIDTH, sharp_shadows=True, defined_shadows=defined)

    thin = _ink(picture())
    assert _ink(picture(shadow_hatch_width=3)) > thin + 150
    assert _ink(picture(shadow_linetype="dotted")) < thin - 100
    turned = picture(shadow_hatch_angle=150).convertToFormat(QImage.Format_ARGB32)
    usual = picture().convertToFormat(QImage.Format_ARGB32)
    assert turned != usual


@pytest.mark.parametrize("defined", [False, True])
def test_hatching_by_hand_draws_uneven_strokes_of_its_own(view, defined):
    """Short uneven strokes instead of whole lines: less ink than the ruled
    hatching, a picture of its own, and no line type (its strokes are its
    dashes)."""
    vp = view

    def picture(**look):
        vp.scene.display_style = Style(face_mode="shaded", sky=False,
                                       edge_color=(0.0, 0.0, 0.0),
                                       shadow_hatch_spacing=6, **look)
        vp.scene.version += 1
        return vp.render_image(WIDTH, sharp_shadows=True, defined_shadows=defined)

    plain = _ink(picture())
    ruled = picture(shadow_fill="hatch")
    hand = picture(shadow_fill="hand")
    assert plain < _ink(hand) < _ink(ruled)
    assert hand.convertToFormat(QImage.Format_ARGB32) != picture().convertToFormat(QImage.Format_ARGB32)
    assert hand.convertToFormat(QImage.Format_ARGB32) != ruled.convertToFormat(QImage.Format_ARGB32)
    dotted = picture(shadow_fill="hand", shadow_linetype="dotted")
    assert dotted.convertToFormat(QImage.Format_ARGB32) == hand.convertToFormat(QImage.Format_ARGB32)


@pytest.mark.parametrize("defined", [False, True])
def test_a_scribble_fills_the_shadow_with_a_dense_zigzag_of_its_own(view, defined):
    vp = view

    def picture(**look):
        vp.scene.display_style = Style(face_mode="shaded", sky=False,
                                       edge_color=(0.0, 0.0, 0.0),
                                       shadow_hatch_spacing=6, **look)
        vp.scene.version += 1
        return vp.render_image(WIDTH, sharp_shadows=True, defined_shadows=defined)

    plain = _ink(picture())
    scribble = picture(shadow_fill="scribble")
    assert _ink(scribble) > plain
    hand = picture(shadow_fill="hand").convertToFormat(QImage.Format_ARGB32)
    assert scribble.convertToFormat(QImage.Format_ARGB32) != hand
    assert Style.from_dict({"shadow_fill": "scribble"}).shadow_fill == "scribble"


# ---- The colour --------------------------------------------------------------

def test_the_shadow_colour_is_kept_and_automatic_follows_the_edges():
    from core.style import shadow_ink, shadow_tint
    from core.style_mix import mix_style_category
    auto = Style(edge_color=(0.1, 0.2, 0.3))
    assert "shadow_color" not in auto.to_dict()
    assert shadow_tint(auto) == (0.0, 0.0, 0.0) and shadow_ink(auto) == (0.1, 0.2, 0.3)
    blue = Style(shadow_color=(0.1, 0.2, 0.8))
    assert blue.copy().shadow_color == (0.1, 0.2, 0.8)
    assert shadow_tint(blue) == shadow_ink(blue) == (0.1, 0.2, 0.8)
    # Black picked is not automatic: the lines leave the edge colour.
    assert Style(shadow_color=(0.0, 0.0, 0.0)).copy().shadow_color == (0.0, 0.0, 0.0)
    assert mix_style_category(Style(), blue, "faces").shadow_color == (0.1, 0.2, 0.8)
    for bad in ("blue", [1], [float("nan"), 0, 0], 3):
        assert Style.from_dict({"shadow_color": bad}).shadow_color is None
    assert Style.from_dict({"shadow_color": [2, -1, 0.5]}).shadow_color == (1.0, 0.0, 0.5)


def test_the_panel_picks_the_shadow_colour_and_goes_back_to_default(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor
    from core import style as library
    from core.scene import Scene
    from views import tray

    monkeypatch.setattr(library, "_settings", lambda: QSettings(
        str(tmp_path / "styles.ini"), QSettings.IniFormat))
    monkeypatch.setattr(tray, "get_color", lambda *a, **k: QColor(0, 0, 255))

    class Viewport:
        scene = Scene()
        def update(self):
            pass

    class Window:
        viewport = Viewport()
        def _sync_style_menu(self):
            panel.refresh()

    window = Window()
    panel = tray.StylesPanel(window)
    style = window.viewport.scene.display_style
    assert style.shadow_color is None and not panel._shadow_c_default.isEnabled()
    assert panel._shadow_c_default.text() == "Default"
    assert "rgb(0,0,0)" in panel._shadow_c.styleSheet()
    panel._shadow_c.click()
    assert style.shadow_color == (0.0, 0.0, 1.0)
    assert "rgb(0,0,255)" in panel._shadow_c.styleSheet()
    # Another control's edit keeps it.
    panel._shadow_outline.setChecked(True)
    assert style.shadow_color == (0.0, 0.0, 1.0)
    panel._shadow_c_default.click()
    assert style.shadow_color is None and not panel._shadow_c_default.isEnabled()
    panel.close()


def test_the_svg_shadows_take_the_colour():
    from core.camera import OrbitCamera
    from core.scene import Scene
    from core.vista_caras import view_faces
    from formats.svg_out import svg_text
    scene = Scene()
    _box(scene.mesh, -1, 1, -1, 1, 0, 3)
    scene.shadows.enabled = True
    cam = OrbitCamera()
    cam.perspective = False
    cam.target = V(0, 0, 1.0)
    cam.distance, cam.yaw, cam.pitch = 18.0, -1.2, 0.6

    def veils():
        text, _n = svg_text([], faces=view_faces(scene, cam, shadows=True))
        return text.count('fill="#000000" fill-opacity'), text.count('fill="#0000ff" fill-opacity')

    black, blue = veils()
    assert black >= 2 and blue == 0
    scene.display_style.shadow_color = (0.0, 0.0, 1.0)
    assert veils() == (0, black)


@pytest.mark.parametrize("defined", [False, True])
@pytest.mark.parametrize("look", [
    {}, {"shadow_fill": "hatch"}, {"shadow_fill": "hand"}, {"shadow_fill": "scribble"},
    {"shadow_outline": True, "shadow_outline_width": 3}])
def test_the_picture_shows_the_shadow_colour(view, defined, look):
    """Red shadows: reddish pixels where the automatic ones have none, and
    picking black leaves the plain shadow exactly as automatic."""
    vp = view

    def picture(colour):
        vp.scene.display_style = Style(
            face_mode="hidden_line", sky=False, edge_color=(0.0, 0.0, 0.0),
            background=(1.0, 1.0, 1.0), shadow_color=colour, **look)
        vp.scene.version += 1
        return vp.render_image(WIDTH, sharp_shadows=True, defined_shadows=defined)

    def reddish(img):
        img = img.convertToFormat(QImage.Format_ARGB32)
        buf = np.frombuffer(img.constBits(), np.uint8).reshape(
            img.height(), img.bytesPerLine())[:, :img.width() * 4]
        bgr = buf.reshape(img.height(), img.width(), 4)[..., :3].astype(int)
        return int((bgr[..., 2] - bgr[..., :2].max(axis=2) > 60).sum())

    auto = picture(None)
    # (The red drawing axis is in neither picture's difference.)
    assert reddish(picture((1.0, 0.0, 0.0))) > reddish(auto) + 400
    assert (picture((0.0, 0.0, 0.0)).convertToFormat(QImage.Format_ARGB32)
            == auto.convertToFormat(QImage.Format_ARGB32))


# ---- Many shadows in an export with defined shadows -------------------------

def _shadow_faces(monkeypatch, faces):
    """``_build_hard_shadow_image`` over these faces, on a 10×10 window."""
    import core.vista_caras as vc
    monkeypatch.setattr(vc, "view_rect", lambda camera: (0.0, 0.0, 10.0, 10.0))
    monkeypatch.setattr(vc, "view_faces", lambda *a, **k: faces)


def _shadow(rings, own=False):
    from types import SimpleNamespace
    return SimpleNamespace(shadow=rings, shadow_alpha=0.5, rings=rings, opacity=1.0,
                           extra={"turned_from_sun": True} if own else {})


def test_thousands_of_shadows_hatch_and_outline_in_moments(monkeypatch):
    """A terrain's worth of shadow pieces, hatched and outlined: each face
    was united to all the others before (the time grew with the square of
    the faces, half a minute for these 3 000 and minutes for a terrain)."""
    import random
    import time
    from types import SimpleNamespace
    from views.viewport import _support
    rnd = random.Random(3)
    faces = []
    for _ in range(3000):
        x, y = rnd.uniform(0, 10), rnd.uniform(0, 10)
        faces.append(_shadow([[(x, y), (x + rnd.uniform(0.05, 0.4), y),
                               (x, y + rnd.uniform(0.05, 0.4))]]))
    _shadow_faces(monkeypatch, faces)
    style = Style(shadow_fill="hatch", shadow_outline=True, shadow_outline_width=3,
                  shadow_linetype="dashed")
    scene = SimpleNamespace(layers=[], linetypes={})
    start = time.perf_counter()
    image = _support._build_hard_shadow_image(scene, None, 1200, 800, style, 1.0)
    took = time.perf_counter() - start
    assert took < 2.0, took
    assert _ink(image) > 20000


def test_the_outline_follows_the_shadow_and_not_the_seams_between_its_faces(monkeypatch):
    """A square of shadow made of 32 triangles, with a hole: the outline is
    the square's edge and the hole's, none inside along the triangles."""
    from types import SimpleNamespace
    from views.viewport import _support
    faces = []
    for i in range(4):
        for j in range(4):
            x, y = 1 + 2 * i, 1 + 2 * j
            faces.append(_shadow([[(x, y), (x + 2, y), (x + 2, y + 2)]]))
            faces.append(_shadow([[(x, y), (x + 2, y + 2), (x, y + 2)]]))
    _shadow_faces(monkeypatch, faces)
    scene = SimpleNamespace(layers=[], linetypes={})
    image = _support._build_hard_shadow_image(
        scene, None, 200, 200, Style(edge_color=(0.0, 0.0, 0.0), shadow_outline=True,
                                     shadow_outline_width=2), 1.0)
    img = image.convertToFormat(QImage.Format_ARGB32)
    alpha = np.frombuffer(img.constBits(), np.uint8).reshape(200, 200, 4)[..., 3]
    # The edge (x = 20 px) inked, the seams inside (x = 60, the diagonals)
    # only the plain shadow's veil.
    veil = int(alpha[100, 100])
    assert alpha[100, 20] > 200 and alpha[20, 100] > 200
    assert abs(int(alpha[100, 60]) - veil) < 40, (alpha[100, 55:65], veil)
    assert abs(int(alpha[70, 70]) - veil) < 40
    path = _support._mask_outline(_mask_of(faces, 200))
    assert path.toSubpathPolygons() and len(path.toSubpathPolygons()) == 1
    box = path.boundingRect()
    assert abs(box.left() - 20) < 1 and abs(box.right() - 180) < 1
    # A hole is a second edge.
    holed = [_shadow([[(1, 1), (9, 1), (9, 9), (1, 9)], [(3, 3), (7, 3), (7, 7), (3, 7)]])]
    assert len(_support._mask_outline(_mask_of(holed, 200)).toSubpathPolygons()) == 2


def _mask_of(faces, size):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPainterPath
    mask = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    mask.fill(Qt.transparent)
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setCompositionMode(QPainter.CompositionMode_Plus)
    k = size / 10.0
    for face in faces:
        path = QPainterPath()
        path.setFillRule(Qt.OddEvenFill)
        for ring in face.shadow:
            path.moveTo(ring[0][0] * k, (10 - ring[0][1]) * k)
            for x, y in ring[1:]:
                path.lineTo(x * k, (10 - y) * k)
            path.closeSubpath()
        painter.fillPath(path, Qt.white)
    painter.end()
    return mask


def test_the_shadow_derivatives_are_taken_outside_branches_that_vary():
    """GLSL derivatives inside a branch that changes from pixel to pixel
    are undefined: some Intel and AMD drivers cut the dashed outline at
    random. The outline's gradient is taken before its ``cover`` branch,
    and the shadow map's before its early return."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "resources" / "shaders"
           / "basic.frag").read_text(encoding="utf-8")

    def body(name):
        start = src.index("float %s(" % name)
        return src[start:src.index("\n}\n", start)]

    outline = body("outline_cover")
    assert outline.index("dFdx(lit)") < outline.index("if (cover")
    light = body("map_light_at")
    assert light.index("dFdx(uvz)") < light.index("return 1.0;")
