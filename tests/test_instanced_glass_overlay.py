# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A component with glass draws instanced: its opaque part from the shared
prototype, its glass placement by placement in the consolidated
translucent runs (06-12). Before, any translucent or back-side face made
the whole component bake one copy per placement — a window placed a
hundred times was a hundred copies of its frame for its pane, and
VIVIENDA MULTIFAMILIAR.skp baked 13 million faces so.

The picture must be the one the old path drew: rendered with the
placements instanced and with instancing off, the pixels agree. Needs a
GL context; skipped where there is none."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtGui import QImage, QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

import views.viewport.instancing as inst_mod

_app = QApplication.instance() or QApplication([])


def _rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    buf = np.frombuffer(img.constBits(), np.uint8)
    px = buf.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return px.reshape(img.height(), img.width(), 4)[..., :3].astype(np.int32)


def _window_proto():
    """A window: an opaque frame (a box) and a translucent blue pane in
    front of it, a back-painted red face beside it."""
    from core.mesh import Mesh
    m = Mesh()
    p = [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0),
         V(0, 0, 1), V(1, 0, 1), V(1, 1, 1), V(0, 1, 1)]
    for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                (2, 3, 7, 6), (3, 0, 4, 7)):
        f = m.add_face([p[i] for i in idx])
        f.attrs["color"] = [0.8, 0.7, 0.5]
    pane = m.add_face([V(-0.5, -0.5, 1.5), V(1.5, -0.5, 1.5),
                       V(1.5, 1.5, 1.5), V(-0.5, 1.5, 1.5)])
    pane.attrs["color"] = [0.1, 0.2, 0.9]
    pane.attrs["opacity"] = 0.5
    side = m.add_face([V(2, 0, 0), V(2, 1, 0), V(2, 1, 1), V(2, 0, 1)])
    side.attrs["color"] = [0.9, 0.9, 0.9]
    side.attrs["back"] = {"color": [0.9, 0.1, 0.1]}
    return m


def _open_window():
    from core.group import Group
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    _app.processEvents()
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        _close(win)
        pytest.skip("no OpenGL context on this platform")
    vp.scene.guides.clear()
    proto = _window_proto()
    for i in range(4):
        for j in range(3):
            g = Group(proto, name=f"W{i}{j}")
            m = QMatrix4x4()
            m.translate(4.0 * i, 4.0 * j, 0.0)
            if (i + j) % 2:
                m.rotate(90.0, 0.0, 0.0, 1.0)     # a turned copy re-shades
            g.xform = m
            vp.scene.groups.append(g)
    vp.scene.version += 1
    vp.resize(480, 360)            # the same framing in every window
    _app.processEvents()
    vp.camera.set_view("iso")
    vp.camera.fit_to(V(-2, -2, 0), V(16, 12, 2))
    return win, vp


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


@pytest.fixture
def scene_window():
    win, vp = _open_window()
    try:
        yield win, vp
    finally:
        _close(win)


def _render(vp):
    vp.scene.bump_view()
    vp._edges_version = -1
    return _rgb(vp.render_image(480, 360, overlays=False))


def test_glass_components_draw_instanced(scene_window):
    _win, vp = scene_window
    groups = [g for g in vp.scene.groups if g.name.startswith("W")]
    assert all(vp._instanced_eligible(g) for g in groups)
    _render(vp)
    # No whole bake of any placement.
    inst = getattr(vp, "_inst_chunks", None) or {}
    assert not any(id(g) in inst for g in groups)
    if vp._glass_inst_sync:
        # The glass draws instanced too (06-12): nothing of theirs is
        # placed one by one; the prototype holds the glass runs.
        assert vp._overlay_placements(vp._placements()) == []
        assert vp._ensure_proto_draw(groups[0].mesh)["gcol_runs"]
    else:
        assert vp._proto_has_overlay(groups[0].mesh)
        assert all(id(g) in vp._overlay_chunks for g in groups)


def test_nicer_places_the_glass_copy_by_copy_and_back(scene_window):
    """«Nicer» orders every translucent triangle of the model: there the
    glass of each copy is placed in world coordinates, as before; back to
    «Faster», instanced again."""
    import dataclasses
    from core.style import Style
    _win, vp = scene_window
    if not inst_mod.INSTANCED_GLASS:
        pytest.skip("INGETRAZO_INSTANCED_GLASS=0")
    groups = [g for g in vp.scene.groups if g.name.startswith("W")]
    sc = vp.scene
    base = sc.display_style or Style()
    sc.display_style = dataclasses.replace(base, transparency_quality="nicer")
    _render(vp)
    assert vp._glass_inst_sync is False
    assert all(id(g) in vp._overlay_chunks for g in groups)
    assert {id(g) for g in vp._overlay_placements(vp._placements())} \
        == {id(g) for g in groups}
    sc.display_style = dataclasses.replace(base,
                                           transparency_quality="faster")
    _render(vp)
    assert vp._glass_inst_sync is True
    assert vp._overlay_placements(vp._placements()) == []


def test_the_picture_is_the_one_the_old_path_drew(monkeypatch):
    win, vp = _open_window()
    try:
        new = _render(vp)
    finally:
        _close(win)
    # The old path: instancing off, in a window of its own (a window that
    # drew instanced keeps caches keyed on it).
    import views.viewport.instancing as inst_mod
    monkeypatch.setattr(inst_mod, "_NO_INSTANCING", True)
    win, vp = _open_window()
    try:
        assert not vp._instanced_eligible(vp.scene.groups[-1])
        old = _render(vp)
    finally:
        _close(win)
    diff = np.abs(new - old).sum(axis=2) > 24
    # The glass blended in another order may differ by a rounding or a
    # rasterised edge pixel; whole areas must not.
    assert diff.sum() < 0.002 * diff.size, diff.sum()
    # And there is glass to see: the blue pane over the frame.
    blue = (new[..., 2] > new[..., 0] + 40).sum()
    assert blue > 200
