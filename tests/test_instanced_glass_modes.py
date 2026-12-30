# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The glass of a component's copies draws instanced (06-12): its
translucent runs, in colour and textured, from the prototype's own buffers
and each copy's matrix, not as a copy per placement in world coordinates
(~1 GB of VIVIENDA MULTIFAMILIAR.skp). In every style that draws glass —
textures, shaded, X-ray, monochrome, hidden line, transparency off, with
sun shadows (the 70 % rule and translucent shadows) — the picture must be
the one the placed glass drew, turned and mirrored copies included. (Where
the glass of one copy is seen through another's, the blending order — not
depth-sorted under «Faster» either way — can differ; the copies here stand
apart.) Needs a GL context; skipped where none.

INGETRAZO_GLASS_SHOTS=<folder> saves each pair of pictures there."""
from __future__ import annotations

import dataclasses
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

import views.viewport.instancing as inst_mod

_app = QApplication.instance() or QApplication([])

_W, _H = 480, 360


def _rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    buf = np.frombuffer(img.constBits(), np.uint8)
    px = buf.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return px.reshape(img.height(), img.width(), 4)[..., :3].astype(np.int32)


def _proto(png):
    """A booth: an opaque frame, a blue translucent roof (70 %: it casts),
    a front pane of light glass (30 %: it does not) shown from the front
    only behind a white back copy, and a textured translucent sign."""
    from core.mesh import Mesh
    m = Mesh()
    p = [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0),
         V(0, 0, 0.2), V(1, 0, 0.2), V(1, 1, 0.2), V(0, 1, 0.2)]
    for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                (2, 3, 7, 6), (3, 0, 4, 7)):
        f = m.add_face([p[i] for i in idx])
        f.attrs["color"] = [0.8, 0.7, 0.5]
    roof = m.add_face([V(-0.3, -0.3, 1.6), V(1.3, -0.3, 1.6),
                       V(1.3, 1.3, 1.6), V(-0.3, 1.3, 1.6)])
    roof.attrs["color"] = [0.1, 0.2, 0.9]
    roof.attrs["opacity"] = 0.75
    pane = m.add_face([V(0, -0.2, 0.2), V(1, -0.2, 0.2), V(1, -0.2, 1.4),
                       V(0, -0.2, 1.4)])
    pane.attrs["color"] = [0.2, 0.8, 0.7]
    pane.attrs["opacity"] = 0.3
    # A translucent back of its own: the front glass draws from the front
    # only (a «front only» run, culled by winding — a mirrored copy winds
    # the other way) and the back in a run of its own.
    pane.attrs["back"] = {"color": [0.95, 0.95, 0.95], "opacity": 0.5}
    sign = m.add_face([V(1.2, 0, 0.3), V(1.2, 1, 0.3), V(1.2, 1, 1.2),
                       V(1.2, 0, 1.2)])
    sign.attrs["texture"] = {"path": str(png), "sw": 0.5, "sh": 0.5}
    sign.attrs["opacity"] = 0.6
    return m


def _open(png, style):
    from core.group import Group
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    _app.processEvents()
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        win._saved_version = vp.scene.version
        win.close()
        pytest.skip("no OpenGL context on this platform")
    vp.scene.guides.clear()
    vp.scene.display_style = style
    proto = _proto(png)
    for i in range(4):
        for j in range(3):
            g = Group(proto, name=f"B{i}{j}")
            m = QMatrix4x4()
            m.translate(5.0 * i, 5.0 * j, 0.0)
            if (i + j) % 2:
                m.rotate(90.0, 0.0, 0.0, 1.0)
            if (i, j) in ((3, 2), (0, 2)):
                m.scale(-1.0, 1.0, 1.0)            # mirrored
            if i == 1 and j == 0:
                m.rotate(-20.0, 1.0, 0.0, 0.0)    # tilted
            g.xform = m
            vp.scene.groups.append(g)
    vp.scene.version += 1
    vp.resize(_W, _H)
    _app.processEvents()
    vp.camera.set_view("iso")
    vp.camera.fit_to(V(-1, -1, 0), V(17, 12, 2))
    return win, vp


def _render(vp):
    vp.scene.bump_view()
    vp._edges_version = -1
    return vp.render_image(_W, _H, overlays=False)


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


@pytest.fixture
def png(tmp_path):
    img = QImage(16, 16, QImage.Format_ARGB32)
    img.fill(QColor(230, 120, 20))
    for x in range(0, 16, 4):
        for y in range(16):
            img.setPixelColor(x, y, QColor(30, 30, 30))
    path = tmp_path / "sign.png"
    img.save(str(path))
    return path


def _style(case):
    from core.style import Style
    base = Style(sky=False, ground=True)
    return {
        "textures": base,
        "shaded": dataclasses.replace(base, face_mode="shaded"),
        "xray": dataclasses.replace(base, face_mode="xray"),
        "monochrome": dataclasses.replace(base, face_mode="monochrome"),
        "hidden_line": dataclasses.replace(base, face_mode="hidden_line"),
        "no_transparency": dataclasses.replace(base,
                                               material_transparency=False),
        "shadows": base,
        "translucent_shadows": base,
    }[case]


CASES = ["textures", "shaded", "xray", "monochrome", "hidden_line",
         "no_transparency", "shadows", "translucent_shadows"]


def _picture(png, case, glass_instanced, monkeypatch):
    monkeypatch.setattr(inst_mod, "INSTANCED_GLASS", glass_instanced)
    win, vp = _open(png, _style(case))
    try:
        if case in ("shadows", "translucent_shadows"):
            sh = vp.scene.shadows
            sh.enabled, sh.month, sh.day, sh.hour = True, 3, 21, 15
            sh.translucent = case == "translucent_shadows"
        img = _render(vp)
        # The front glass placed copy by copy, in bytes (a translucent
        # back stays placed: it is small and needs the global order).
        placed = sum(sum(map(len, vp._overlay_chunk(g)[k].values()))
                     for g in vp._overlay_placements(vp._placements())
                     for k in ("tcol", "ttex"))
        state = (vp._glass_inst_sync, placed)
    finally:
        _close(win)
    return img, state


@pytest.mark.parametrize("case", CASES)
def test_instanced_glass_draws_what_the_placed_glass_drew(png, case,
                                                          monkeypatch):
    new_img, (inst, placed) = _picture(png, case, True, monkeypatch)
    # Instanced: no front glass of theirs is placed one by one.
    assert inst is True and placed == 0
    old_img, (inst0, placed0) = _picture(png, case, False, monkeypatch)
    assert inst0 is False and placed0 > 0
    shots = os.environ.get("INGETRAZO_GLASS_SHOTS")
    if shots:
        new_img.save(os.path.join(shots, f"{case}-instanciado.png"))
        old_img.save(os.path.join(shots, f"{case}-antes.png"))
    new, old = _rgb(new_img), _rgb(old_img)
    diff = np.abs(new - old).sum(axis=2)
    # The copies stand apart, no glass seen through another copy's: the
    # blending order is the same and so is the picture, up to a rounding
    # (0 pixels over 24 on the machines tried; a mirrored copy culled the
    # wrong way is ~100).
    assert (diff > 24).sum() < 20, ((diff > 24).sum(), diff.max())
