# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What «Material for the render» previews a material on: the ball, a cube,
its corner, a cloth, a floor and a room (views.preview_shapes)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import finish as fin  # noqa: E402

SIDE = 72
SHAPES = ("cube", "corner", "cloth", "floor", "room")
RED = (0.75, 0.18, 0.14)


@pytest.fixture(autouse=True)
def _no_shape_kept():
    from PySide6.QtCore import QSettings
    QSettings().remove("material_render/shape")
    yield
    QSettings().remove("material_render/shape")


def _on(shape, finish="satin", render=None, **look):
    from views.material_preview import ball, shade
    from views.preview_shapes import surface
    look.setdefault("color", RED)
    values = fin.effective(finish, render)
    if shape == "ball":
        return ball(SIDE, values, **look).astype(int)
    return shade(surface(shape, SIDE), values, **look).astype(int)


def _stripes(side=64):
    """A picture of two upright bands, black and white."""
    out = np.ones((side, side, 4))
    out[:, :side // 2, :3] = 0.0
    return out


def test_every_shape_has_its_button():
    from views.material_widgets import ShapePicker
    from views.preview_shapes import SHAPES as known
    assert [k for k, _name in ShapePicker.SHAPES] == ["ball", *known]
    assert tuple(known) == SHAPES


def test_the_ball_stays_as_it_is():
    """Some of its pixels: a change of the light is meant, not a slip."""
    got = _on("ball", "gloss", {"bump": 0.4})
    assert got.shape == (SIDE, SIDE, 3)
    for (row, col), want in GOLDEN.items():
        assert abs(got[row, col] - want).max() <= 2, (row, col)


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("render", [
    {"roughness": 0.05}, {"metallic": 1.0}, {"transmission": 1.0},
    {"bump": 1.0}, {"emission": 5.0}, {"coat": 1.0}, {"specular": 1.0}])
def test_every_slider_shows_on_every_shape(shape, render):
    plain, moved = _on(shape), _on(shape, render=render)
    assert abs(plain - moved).max() > 10
    if shape != "corner":                         # it fills the picture
        assert abs(plain - moved)[0].max() == 0   # what is around it stays


@pytest.mark.parametrize("shape", SHAPES)
def test_the_colour_and_the_opacity_show(shape):
    def reddish(a):
        return a[..., 0] - a[..., 2]
    solid, clear = _on(shape), _on(shape, opacity=0.3)
    assert (reddish(solid) > 60).sum() > SIDE * SIDE * 0.1
    assert reddish(clear).max() < reddish(solid).max() - 20


@pytest.mark.parametrize("shape", SHAPES)
def test_a_picture_shows_at_its_real_size_and_turned(shape):
    """A wide band reads as bands; a narrow one blurs to grey far away."""
    picture = _stripes()
    big = _on(shape, "matte", picture=picture, tile=(1.0, 1.0, 0.0))
    turned = _on(shape, "matte", picture=picture, tile=(1.0, 1.0, 90.0))
    tiny = _on(shape, "matte", picture=picture, tile=(0.004, 0.004, 0.0))
    assert abs(big - turned).max() > 40
    assert abs(big - tiny).max() > 40
    grey = _on(shape, "matte", color=(0.735, 0.735, 0.735))
    assert abs(tiny - grey).max() <= 6            # it does not sparkle


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("kind", ["normal", "roughness", "metallic"])
def test_each_map_shows_on_every_shape(shape, kind):
    picture = np.ones((32, 32, 4)) * 0.6
    picture[..., 3] = 1.0
    if kind == "normal":
        data = np.zeros((32, 32, 3))
        data[..., 2] = 0.7
        data[:, :16, 0], data[:, 16:, 0] = 0.7, -0.7
    else:
        data = np.zeros((32, 32))
        data[:, :16] = 1.0
    look = {"picture": picture, "tile": (1.0, 1.0, 0.0)}
    flat = _on(shape, "gloss", **look)
    with_map = _on(shape, "gloss", {"bump": 1.0} if kind == "normal" else None,
                   maps={kind: data}, **look)
    # From so close, flat faces have little to reflect.
    assert abs(flat - with_map).max() > (5 if shape == "corner" else 10)


def test_a_picture_stands_upright_on_the_front():
    """Its upright bands run down the cube's faces and the cloth's front."""
    for shape, rows, cols in (("cube", slice(34, 46), slice(40, 58)),
                              ("cloth", slice(26, 38), slice(26, 46))):
        a = _on(shape, "matte", picture=_stripes(),
                tile=(0.25, 0.25, 0.0))[rows, cols, 0]
        across = abs(np.diff(a, axis=1)).mean()
        down = abs(np.diff(a, axis=0)).mean()
        assert across > down * 1.5, shape


def test_the_cloth_comes_with_the_program():
    from core.paths import app_root
    from views.preview_shapes import CLOTH_BALL, CLOTH_SIDE, cloth_mesh
    x, sky, lit = cloth_mesh()
    assert x.shape == (*sky.shape, 3) and sky.shape == lit.shape
    r = np.sqrt((x * x).sum(-1))
    assert r.min() > CLOTH_BALL - 0.005            # it lies on the ball
    threads = np.sqrt((np.diff(x, axis=0) ** 2).sum(-1))
    assert abs(threads.mean() * (len(x) - 1) - CLOTH_SIDE) < 0.1
    spec = Path(app_root() / "ingetrazo.spec").read_text(encoding="utf-8")
    assert "resources/preview/*.npz" in spec


def test_the_edge_rounding_shows_on_the_cube_only():
    for shape in ("ball", *SHAPES):
        hard, round_ = (_on(shape, "gloss", {"edge_radius": r})
                        for r in (0.0, 0.02))
        moved = abs(hard - round_).max(-1) > 10
        assert moved.any() == (shape in ("cube", "corner")), shape
        assert moved.mean() < 0.25
    # From close by, each millimetre more is wider.
    plain = _on("corner", "metal")
    wide = [(abs(plain - _on("corner", "metal", {"edge_radius": r})).max(-1)
             > 10).sum() for r in (0.002, 0.01, 0.03, 0.05)]
    assert wide == sorted(wide) and wide[0] > 0 and wide[-1] > 2 * wide[1]


# ---- the light ------------------------------------------------------------------
def test_a_mirror_shows_the_room_and_a_rough_one_blurs_it():
    from views.preview_light import KEY, studio
    turn = np.linspace(-np.pi, np.pi, 400)
    round_ = np.stack([np.sin(turn), 0.15 + 0 * turn, np.cos(turn)], 1)
    round_ /= np.linalg.norm(round_, axis=1, keepdims=True)
    detail = [abs(np.diff(studio(round_, r), axis=0)).sum()
              for r in (0.0, 0.1, 0.3, 0.6, 1.0)]
    assert detail == sorted(detail, reverse=True)
    assert detail[0] > 5 * detail[-1]
    # The skylight and the window stand out; blurred, they dim.
    pane = np.array((3.0, 1.0, 1.7)) / np.sqrt(3.0 ** 2 + 1.0 + 1.7 ** 2)
    for lamp in (KEY, pane):
        sharp, dull = (studio(lamp[None], r).mean() for r in (0.0, 0.6))
        assert sharp > 3.0 and dull < sharp / 2
    # The copies neither make light nor lose it, and join at the back.
    way = np.random.default_rng(1).normal(size=(40000, 3))
    way /= np.linalg.norm(way, axis=1, keepdims=True)
    total = [studio(way, r).mean() for r in (0.0, 0.3, 1.0)]
    assert max(total) < 1.15 * min(total)
    seam = np.array([(-1e-4, 0.1, -1.0), (1e-4, 0.1, -1.0)])
    assert abs(np.diff(studio(seam, 0.2), axis=0)).max() < 0.02


def test_a_white_matt_ball_is_lit_from_above_and_stays_white():
    a = _on("ball", "matte", color=(0.8, 0.8, 0.8))
    lit, dark = a[20, 26], a[58, 46]
    assert lit.min() > dark.max() + 40
    assert np.ptp(lit) < 16 and np.ptp(dark) < 16


# ---- the window ----------------------------------------------------------------
def _dialog(**look):
    from views.material_render_dialog import MaterialRenderDialog
    look.setdefault("color", RED)
    return MaterialRenderDialog("Laca", None, {"coat": 0.6}, "satin", **look)


def test_choosing_a_shape_changes_the_preview_and_nothing_else():
    from PySide6.QtCore import QSettings
    dlg = _dialog()
    assert dlg.preview.shape() == "ball"
    was = (dlg.finish(), dlg.render(), dlg.maps(), dlg.picture())
    seen = [dlg.preview.image().copy()]
    for key in SHAPES:
        dlg.shapes._buttons[key].click()
        assert dlg.preview.shape() == key
        assert QSettings().value("material_render/shape") == key
        assert all(dlg.preview.image() != old for old in seen)
        seen.append(dlg.preview.image().copy())
    assert (dlg.finish(), dlg.render(), dlg.maps(), dlg.picture()) == was
    dlg.shapes._buttons["ball"].click()
    assert dlg.preview.image() == seen[0]


def test_the_next_material_opens_on_the_same_shape():
    from PySide6.QtCore import QSettings
    _dialog().shapes._buttons["floor"].click()
    dlg = _dialog()
    assert dlg.preview.shape() == "floor"
    assert dlg.shapes._buttons["floor"].isChecked()
    # One this version does not know: the ball.
    QSettings().setValue("material_render/shape", "teapot")
    dlg = _dialog()
    assert dlg.preview.shape() == "ball"
    assert dlg.shapes._buttons["ball"].isChecked()


def test_a_new_shape_is_quick_first_and_sharp_at_rest():
    from PySide6.QtTest import QTest
    from views.material_preview import MaterialPreview
    view = MaterialPreview(RED)
    view.show()
    try:
        view.image()
        view.set_shape("cloth")
        assert view._shown().width() == view.QUICK
        QTest.qWait(view.REST * 3)
        assert view._shown().width() >= view.SIDE
    finally:
        view.close()


def test_a_cut_out_picture_keeps_its_card(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor, QImage
    img = QImage(16, 16, QImage.Format_RGBA8888)
    img.fill(QColor(20, 160, 40))
    for y in range(16):
        for x in range(8):
            img.setPixelColor(x, y, QColor(0, 0, 0, 0))
    path = str(tmp_path / "hoja.png")
    assert img.save(path)
    texture = {"path": path, "sw": 0.5, "sh": 0.5}
    card = _dialog(texture=texture)
    assert not card.shapes.isEnabled()
    QSettings().setValue("material_render/shape", "room")
    room = _dialog(texture=texture)
    assert room.preview.image() == card.preview.image()
    # It says why, and the shape is still the user's for the next material.
    tip = room.shapes._buttons["cube"].toolTip()
    assert tip and tip != _dialog().shapes._buttons["cube"].toolTip()
    assert _dialog().preview.shape() == "room"
    assert _dialog().shapes.isEnabled()


def test_the_edge_rounding_is_seen_from_close_by_for_a_moment():
    from PySide6.QtTest import QTest
    dlg = _dialog()
    dlg.shapes._buttons["floor"].click()
    slider, spin, *_ = dlg._rows["edge_radius"]
    spin.setValue(12.5)
    assert dlg.render() == {"coat": 0.6, "edge_radius": 0.0125}
    assert (slider.value(), slider.maximum()) == (25, 100)
    assert spin.maximum() == 50.0 and spin.suffix() == " mm"
    assert dlg.preview.drawn_shape() == "corner"
    assert dlg.preview.shape() == "floor"
    near = dlg.preview.image().copy()
    slider.setValue(80)
    assert spin.value() == 40.0
    assert dlg.preview.image() != near
    # It goes back on its own, or when a shape is chosen: the same one too.
    dlg.preview._near.setInterval(20)
    slider.setValue(81)
    QTest.qWait(120)
    assert dlg.preview.drawn_shape() == "floor"
    slider.setSliderDown(True)
    slider.setValue(82)
    QTest.qWait(120)
    assert dlg.preview.drawn_shape() == "corner"      # still held
    slider.setSliderDown(False)
    QTest.qWait(120)
    assert dlg.preview.drawn_shape() == "floor"
    slider.setValue(83)
    dlg.shapes._buttons["floor"].click()
    assert dlg.preview.drawn_shape() == "floor"
    dlg.revert("edge_radius")
    assert dlg.render() == {"coat": 0.6}
    # Chosen, the corner stays.
    dlg.shapes._buttons["corner"].click()
    slider.setValue(30)
    QTest.qWait(120)
    assert dlg.preview.drawn_shape() == dlg.preview.shape() == "corner"


def test_the_window_did_not_grow_wider():
    dlg = _dialog()
    assert dlg.shapes.width() == dlg.preview.SIDE
    assert dlg.shapes.sizeHint().height() <= 32


#: Some pixels of the ball in its room (views.preview_light).
GOLDEN = {
    (2, 2): (114, 128, 147),
    (20, 24): (241, 193, 188),
    (26, 52): (218, 153, 158),
    (36, 36): (189, 49, 39),
    (50, 30): (169, 57, 50),
    (60, 44): (124, 57, 54),
    (36, 10): (197, 67, 60)}
