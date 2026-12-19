# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The games engine's objects kept on the graphics card
(``app.add_moving_object``): drawn, moved, textured, shared and removed."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QVector3D as V

from core import game
from core.group import Group
from views.extension_api import ExtensionApp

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


class _Window:
    def __init__(self, vp):
        self.viewport = vp


@pytest.fixture
def app(vp):
    return ExtensionApp(_Window(vp), "test")


def picture(vp):
    image = vp.render_image(W, H, overlays=False).convertToFormat(
        QImage.Format_RGBA8888)
    return np.frombuffer(image.constBits(), dtype=np.uint8).copy().reshape(
        H, image.bytesPerLine() // 4, 4)[:, :W, :3].astype(int)


def red(a):
    return (a[:, :, 0] > 150) & (a[:, :, 1] < 60) & (a[:, :, 2] < 60)


def test_it_is_drawn_and_moves_without_sending_the_shape_again(vp, app):
    obj = app.add_moving_object(game.box(1, 1, 1), color=(1, 0, 0))
    first = red(picture(vp))
    assert first[H // 2, W // 2]
    buffer = vp._moving_shapes[id(obj.shape)][2]
    obj.place((1.5, 0, 0))
    second = red(picture(vp))
    assert not second[H // 2, W // 2] and second.sum() > 50
    assert vp._moving_shapes[id(obj.shape)][2] is buffer
    obj.visible = False
    assert not red(picture(vp)).any()
    obj.visible = True
    obj.remove()
    assert not red(picture(vp)).any() and not vp._moving_shapes


def test_copies_share_the_shape(vp, app):
    a = app.add_moving_object(game.sphere(0.3), color=(1, 0, 0))
    for x in (-1, 1):
        a.copy().place((x, 0, 0))
    many = red(picture(vp))
    assert many.any(axis=0).sum() > 30 and len(vp._moving_shapes) == 1
    a.remove()
    assert red(picture(vp)).any() and len(vp._ext_moving) == 2


def test_a_picture(vp, app, tmp_path):
    image = QImage(8, 8, QImage.Format_RGB32)
    image.fill(QColor(0, 0, 255))
    path = tmp_path / "blue.png"
    image.save(str(path))
    app.add_moving_object(game.box(1, 1, 1), texture=path)
    r, g, b = picture(vp)[H // 2, W // 2]
    assert b > 150 and r < 60 and g < 60
    app.viewport._ext_moving[:] = []
    app.add_moving_object(game.box(1, 1, 1), texture=tmp_path / "none.png",
                          color=(1, 0, 0))
    assert red(picture(vp))[H // 2, W // 2]        # no picture: its colour


def test_depth_and_see_through(vp, app):
    app.add_moving_object(game.box(1, 1, 1), color=(1, 0, 0))
    app.add_moving_object(game.box(2, 2, 0.1), color=(0, 1, 0),
                          position=(0, 0, -2))
    assert red(picture(vp))[H // 2, W // 2]
    over = app.add_moving_object(game.box(2, 2, 0.1), color=(0, 0, 1),
                                 opacity=0.5, position=(0, 0, 2))
    r, _g, b = picture(vp)[H // 2, W // 2]
    assert 60 < r < 220 and b > 60
    over.opacity = 1.0
    assert not red(picture(vp))[H // 2, W // 2]


def test_a_group_of_the_model_as_an_object(vp, app):
    scene = vp.scene
    group = Group()
    f = group.mesh.add_face([V(-1, -1, 1), V(1, -1, 1), V(1, 1, 1), V(-1, 1, 1)])
    f.attrs["color"] = (1.0, 0.0, 0.0)
    scene.groups.append(group)
    scene.version += 1
    version = scene.content_version
    obj = app.add_moving_object(group)
    group.hidden = True
    scene.bump_shown()
    assert red(picture(vp))[H // 2, W // 2]
    obj.place((50, 0, 0))
    assert not red(picture(vp)).any()
    obj.remove()
    group.hidden = False
    scene.bump_shown()
    world = app.collision_world()
    assert len(world.touching((0, 0, 1.2), 0.3)) == 1
    assert not app.collision_world(without=[group]).touching((0, 0, 1.2), 0.3)
    assert not group.hidden and scene.content_version == version


def test_the_object_goes_in_the_collision_world_where_it_moves(vp, app):
    world = app.collision_world(model=False)
    obj = app.add_moving_object(game.box(1, 1, 1))
    solid = obj.collide_in(world)
    assert world.touching((0.7, 0, 0), 0.3) == [solid]
    obj.place((5, 0, 0))
    assert not world.touching((0.7, 0, 0), 0.3)
    assert world.touching((5.7, 0, 0), 0.3) == [solid]


def test_a_bad_placement_is_refused(app):
    obj = app.add_moving_object(game.box(1, 1, 1))
    with pytest.raises(ValueError):
        obj.place((float("nan"), 0, 0))
    assert obj.position == (0.0, 0.0, 0.0)


def test_sounds_never_break_a_game(app, tmp_path):
    app._window = None
    s = app.tone([(440, 0.05), (0, 0.05), (660, 0.05)], kind="square")
    s.volume = 3
    assert s.volume == 1.0
    s.play()
    s.stop()
    with pytest.raises(FileNotFoundError):
        app.sound(tmp_path / "none.wav")
    with pytest.raises(ValueError):
        app.tone(440, kind="trumpet")
