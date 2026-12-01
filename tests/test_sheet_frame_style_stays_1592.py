# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A sheet frame drawn in a style of its own leaves the model view in its
style (#1592). What objects are painted with followed the frame's style,
the key of the buffers that hold it did not: a frame that rebuilt them
under a style with «Colour by layer» or a Front color left the model view
in that look, and the next frame could come out in the model's.

The rendering case needs a GL context; skipped where there is none."""
from __future__ import annotations

import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtGui import QImage, QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

from core.group import Group
from core.layers import Layer
from core.mesh import Mesh
from core.saved_views import SavedView
from core.style import Style

_app = QApplication.instance() or QApplication([])


def _rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    buf = np.frombuffer(img.constBits(), np.uint8)
    px = buf.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return px.reshape(img.height(), img.width(), 4)[..., :3].astype(np.int32)


def _moved(a, b) -> int:
    return int((np.abs(a - b).sum(axis=2) > 30).sum())


def _wall(scene, layer, x):
    group = Group(Mesh(), name=layer)
    group.layer = layer
    group.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 0, 2), V(0, 0, 2)])
    group.xform = QMatrix4x4()            # a placement: it draws instanced
    group.xform.translate(x, 0, 0)
    scene.groups.append(group)


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    scene = w.viewport.scene
    scene.layers.append(Layer("Red", color=(0.9, 0.1, 0.1)))
    scene.layers.append(Layer("Off", color=(0.1, 0.1, 0.9)))
    _wall(scene, "Red", -1.5)
    _wall(scene, "Off", 0.5)
    scene.version += 1
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


LOOKS = [{"color_by_layer": True}, {"front_color": (1.0, 1.0, 0.2)}]


@pytest.mark.parametrize("look", LOOKS, ids=["by-layer", "front"])
def test_the_buffers_key_follows_the_frame_style(win, look):
    vp = win.viewport

    def epoch():
        vp._tick = getattr(vp, "_tick", 0) + 1
        return vp._placements_epoch()

    live = epoch()
    vp.style_override = Style(name="Own", **look)
    own = epoch()
    vp.style_override = None
    assert own != live
    assert epoch() == live
    # The technical looks wear no layer colour and no tint.
    vp.scene.display_style = Style(name="Own", **look)
    worn = epoch()
    vp.plano_style = "tecnico"
    technical = epoch()
    vp.plano_style = None
    assert technical != worn
    assert epoch() == worn


@pytest.mark.parametrize("look", LOOKS, ids=["by-layer", "front"])
def test_the_model_view_keeps_its_style_after_a_frame(win, look, monkeypatch):
    import core.style
    from views.composer import ComposerWindow
    win.show()
    _app.processEvents()
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        pytest.skip("no OpenGL context on this platform")
    by_name = core.style.style_by_name
    monkeypatch.setattr(
        core.style, "style_by_name",
        lambda n: (replace(by_name("Architectural"), name="Own", **look)
                   if n == "Own" else by_name(n)))
    cam = dict(target=(0.0, 0.0, 1.0), distance=8.0, yaw=-np.pi / 2,
               pitch=0.0, perspective=False)
    scene = vp.scene
    scene.saved_views += [SavedView("All", **cam),
                          SavedView("Part", hidden_layers=["Off"], **cam)]
    scene.saved_views[0].apply_camera(vp.camera)
    comp = ComposerWindow(win)
    try:
        comp._auto_render = False
        frame = comp.comp.frames[0]

        def live():
            return _rgb(vp.render_image(320, 240, overlays=False))

        def sheet(view, style):
            frame.view_key, frame.style = f"scene:{view}", f"style:{style}"
            return _rgb(comp.render_frame(frame))

        plain = live()
        part, own_part = sheet("Part", "Architectural"), sheet("Part", "Own")
        own_all = sheet("All", "Own")
        assert _moved(live(), plain) == 0, "the frame's look stayed on"
        whole = sheet("All", "Architectural")
        assert _moved(own_part, part) > 0
        assert _moved(own_all, whole) > 0
        # Whatever was drawn before, each comes out the same.
        assert _moved(sheet("All", "Own"), own_all) == 0
        assert _moved(sheet("Part", "Architectural"), part) == 0
        assert _moved(live(), plain) == 0
    finally:
        comp.close()
