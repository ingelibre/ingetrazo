# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The painted backs of a component's copies draw instanced (06-12): the
opaque back of a face painted differently per side, in colour or with a
texture, from the prototype's own buffers and each copy's matrix — not as
a copy per placement in the consolidated buffers (~600 MB of VIVIENDA
MULTIFAMILIAR.skp). Seen from behind, turned and mirrored copies included,
the picture must be the one the old path drew, in every style that draws
painted backs. Needs a GL context; skipped where there is none."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

import views.viewport.instancing as inst_mod

_app = QApplication.instance() or QApplication([])


def _rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    buf = np.frombuffer(img.constBits(), np.uint8)
    px = buf.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return px.reshape(img.height(), img.width(), 4)[..., :3].astype(np.int32)


def _proto(png):
    """An opaque post, and two roof panels seen from below in the picture
    (their backs face up): one with a red back, one with a green
    textured back."""
    from core.mesh import Mesh
    m = Mesh()
    p = [V(0, 0, 0), V(0.3, 0, 0), V(0.3, 0.3, 0), V(0, 0.3, 0),
         V(0, 0, 1), V(0.3, 0, 1), V(0.3, 0.3, 1), V(0, 0.3, 1)]
    for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                (2, 3, 7, 6), (3, 0, 4, 7)):
        f = m.add_face([p[i] for i in idx])
        f.attrs["color"] = [0.8, 0.7, 0.5]
    # Clockwise seen from above: the front looks down, the back up.
    red = m.add_face([V(-1, -1, 1.2), V(-1, 0, 1.2), V(0, 0, 1.2),
                      V(0, -1, 1.2)])
    red.attrs["color"] = [0.9, 0.9, 0.9]
    red.attrs["back"] = {"color": [0.9, 0.1, 0.1]}
    tex = m.add_face([V(0.5, 0.5, 1.4), V(0.5, 1.5, 1.4), V(1.5, 1.5, 1.4),
                      V(1.5, 0.5, 1.4)])
    tex.attrs["color"] = [0.9, 0.9, 0.9]
    tex.attrs["back"] = {"texture": {"path": str(png), "sw": 1.0, "sh": 1.0}}
    return m


def _open(png, face_mode):
    from core.group import Group
    from core.style import Style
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
    vp.scene.display_style = Style(face_mode=face_mode, sky=False,
                                   ground=False)
    proto = _proto(png)
    for i in range(3):
        for j in range(2):
            g = Group(proto, name=f"P{i}{j}")
            m = QMatrix4x4()
            m.translate(4.0 * i, 4.0 * j, 0.0)
            if (i + j) % 2:
                m.rotate(90.0, 0.0, 0.0, 1.0)     # turned: re-shaded
            if i == 1 and j == 0:
                m.rotate(-35.0, 1.0, 0.0, 0.0)    # tilted: the backs' light
            if i == 2 and j == 1:
                m.scale(-1.0, 1.0, 1.0)            # mirrored: CW batch
            g.xform = m
            vp.scene.groups.append(g)
    vp.scene.version += 1
    vp.resize(480, 360)
    _app.processEvents()
    vp.camera.set_view("iso")
    vp.camera.fit_to(V(-2, -2, 0), V(12, 8, 2))
    return win, vp


def _render(vp):
    vp.scene.bump_view()
    vp._edges_version = -1
    return _rgb(vp.render_image(480, 360, overlays=False))


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


@pytest.fixture
def png(tmp_path):
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(20, 200, 40))
    path = tmp_path / "green.png"
    img.save(str(path))
    return path


@pytest.mark.parametrize("face_mode", ["textures", "shaded", "xray"])
def test_painted_backs_draw_instanced_as_the_old_path_drew(png, face_mode,
                                                           monkeypatch):
    if not inst_mod.INSTANCED_BACKS:
        pytest.skip("INGETRAZO_INSTANCED_BACKS=0")
    win, vp = _open(png, face_mode)
    try:
        new = _render(vp)
        groups = [g for g in vp.scene.groups if g.name.startswith("P")]
        assert all(vp._instanced_eligible(g) for g in groups)
        # Nothing of theirs is placed copy by copy: only backs, no glass.
        assert vp._overlay_placements(vp._placements()) == []
        entry = vp._ensure_proto_draw(groups[0].mesh)
        assert entry["bvcol_count"] and entry["btex_runs"]
    finally:
        _close(win)
    monkeypatch.setattr(inst_mod, "_NO_INSTANCING", True)
    win, vp = _open(png, face_mode)
    try:
        old = _render(vp)
    finally:
        _close(win)
    diff = np.abs(new - old).sum(axis=2) > 24
    # Opaque and depth-tested: the same pixels (0 on the machines tried;
    # one mirrored copy culled the wrong way is ~300).
    assert diff.sum() < 40, diff.sum()
    # And there are backs to see: the red one and the green texture.
    red = ((new[..., 0] > new[..., 1] + 60) & (new[..., 0] > new[..., 2] + 60)).sum()
    green = ((new[..., 1] > new[..., 0] + 60) & (new[..., 1] > new[..., 2] + 60)).sum()
    assert red > 200, red
    assert green > 200, green
