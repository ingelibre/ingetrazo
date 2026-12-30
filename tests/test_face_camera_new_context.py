# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A component that always faces the camera (#1648) keeps drawing when the
view gets a new GL context: going to 4 views or opening a view in a window
of its own moves the viewport, Qt makes its context again, and the turning
figures' buffers — made lazily on the first frame — were kept from the old
one. The next frame bound a dead VAO: IngeTrazo closed (segfault) as soon
as a model with a turning tree went to 4 views (flujo 0.6.5, plaza.igz)."""
from __future__ import annotations

import math
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QImage, QMatrix4x4, QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.group import Group  # noqa: E402
from core.history import FaceCameraCommand  # noqa: E402
from core.mesh import Mesh  # noqa: E402

_TURN = ("_turn_vcol_vao", "_turn_vcol_vbo", "_turn_tex_vao",
         "_turn_tex_vbo", "_turn_edges_vao", "_turn_edges_vbo",
         "_turn_dback_vao", "_turn_dback_vbo", "_turn_pack")


def _wait(ms=30):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _tree():
    g = Group(Mesh(), name="Tree")
    trunk = g.mesh.add_face([V(-0.1, 0, 0), V(0.1, 0, 0),
                             V(0.1, 0, 1), V(-0.1, 0, 1)])
    crown = g.mesh.add_face([V(-1, 0, 1), V(1, 0, 1), V(1, 0, 3),
                             V(-1, 0, 3)])
    trunk.attrs["color"] = (0.4, 0.3, 0.2)
    crown.attrs["color"] = (0.2, 0.6, 0.2)
    g.component = True
    g.xform = QMatrix4x4()
    return g


def _green(vp) -> int:
    import numpy as np
    vp.update()
    end = time.time() + 0.3
    while time.time() < end:
        QApplication.processEvents()
    img = vp.grabFramebuffer().convertToFormat(QImage.Format_RGBA8888)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(
        img.height(), img.bytesPerLine())[:, :img.width() * 4] \
        .reshape(img.height(), img.width(), 4)[..., :3].astype(int)
    return int((a[..., 1] > a[..., 0] + 30).sum())


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1200, 800)
    w.show()
    _wait()
    yield w
    for doc in list(w._documents):
        if doc.viewport is not None:
            doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    _wait()


def test_a_new_context_forgets_the_turning_figures_buffers(win):
    vp = win.viewport
    for name in _TURN:
        setattr(vp, name, object())
    vp._forget_context_objects()        # what initializeGL does first
    assert all(getattr(vp, name, None) is None for name in _TURN)


def test_a_turning_tree_draws_after_going_to_four_views_and_out(win):
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        pytest.skip("no OpenGL context on this platform")
    vp.grabFramebuffer()
    vp.scene.groups[:] = []
    tree = _tree()
    vp.scene.groups.append(tree)
    vp.scene.version += 1
    vp.history.execute(FaceCameraCommand([tree], True))
    cam = vp.camera
    cam.perspective = True
    cam.target = V(0, 0, 1.6)
    cam.yaw = math.radians(55.0)
    cam.pitch = math.radians(12.0)
    cam.distance = 9.0
    assert _green(vp) > 1000                    # turning, on screen
    assert getattr(vp, "_turn_vcol_vao", None) is not None
    win.set_view_layout("four")                 # the viewport moves: new context
    _wait(60)
    end = time.time() + 0.2
    while time.time() < end:
        QApplication.processEvents()
    assert _green(vp) > 1000                    # drawn again, no dead buffers
    assert vp._turn_vcol_vao.isCreated()
    grid = win._doc.view_grid
    grid.cells[3].pick_view("perspective")
    other = grid.cells[3].viewport
    other.camera.target = V(0, 0, 1.6)
    other.camera.distance = 9.0
    other.grabFramebuffer()
    assert grid.detach(grid.cells[3]) is not None     # its own window
    _wait(60)
    other.grabFramebuffer()
    assert other._turn_vcol_vao.isCreated()
    grid.attach(grid.cells[3])
    _wait(60)
    other.grabFramebuffer()
    vp.grabFramebuffer()
