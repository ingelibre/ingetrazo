# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An edge softened or hardened shows at once (#1835).

The soften flag bypasses the mesh primitives, so every cache of what the
model draws has to hear about it from the command. Loose, in a closed group,
in a component with copies (drawn by instances) and inside an open group:
real frames are read back in the offscreen platform's GL context."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

from core.group import Group
from core.history import SetEdgeSoftCommand
from core.mesh import Mesh

_app = QApplication.instance() or QApplication([])


def _panel(dx=0.0):
    """Two quads standing in the XZ plane, their shared seam at x = dx."""
    m = Mesh()
    a, b, c = V(dx - 1, 0, 0), V(dx, 0, 0), V(dx + 1, 0, 0)
    a2, b2, c2 = V(dx - 1, 0, 2), V(dx, 0, 2), V(dx + 1, 0, 2)
    m.add_face([a, b, b2, a2])
    m.add_face([b, c, c2, b2])
    return m


def _seam(mesh, dx=0.0):
    for e in mesh.edges:
        if abs(e.a.x() - dx) < 1e-6 and abs(e.b.x() - dx) < 1e-6:
            return e
    raise AssertionError("no seam")


def _at(x, y, z):
    m = QMatrix4x4()
    m.translate(x, y, z)
    return m


#: Where the seam stands on screen: off the axes and the figure.
X0 = 5.0


def loose(vp):
    for f in _panel(X0).faces:
        vp.scene.mesh.add_face(list(f.vertices))
    return lambda: vp.scene.mesh, X0, []


def group(vp):
    g = Group(_panel(X0))
    vp.scene.groups.append(g)
    return lambda: g.mesh, X0, []


def component(vp):
    """Two copies of one definition: they draw by instances."""
    proto = _panel(1.0)
    gs = []
    for x in (X0 - 1.0, X0 + 9.0):
        g = Group(proto, name="Panel")
        g.xform = _at(x, 0, 0)
        g.component = "panel"
        vp.scene.groups.append(g)
        gs.append(g)
    return lambda: gs[0].mesh, 1.0, []


def component_many(vp):
    """Enough copies for the instanced batch of the release."""
    proto = _panel(1.0)
    gs = []
    for i in range(12):
        g = Group(proto, name="Panel")
        g.xform = _at(X0 - 1.0 + (0 if i == 0 else 10.0 + 3 * i), 0, 0)
        g.component = "panel"
        vp.scene.groups.append(g)
        gs.append(g)
    return lambda: gs[0].mesh, 1.0, []


def open_group(vp):
    g = Group(_panel(X0))
    vp.scene.groups.append(g)
    return lambda: vp.scene.mesh, X0, [g]


LAYOUTS = [loose, group, component, component_many, open_group]


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    for _ in range(10):
        _app.processEvents()
    vp = w.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        w.close()
        pytest.skip("no OpenGL context")
    vp.scene.guides.clear()
    yield w
    w._saved_version = vp.scene.version
    w.close()


def _seam_darkness(vp):
    """The darkest pixel across the middle column band (the seam)."""
    img = vp.grabFramebuffer()
    cy = img.height() // 2
    cx = img.width() // 2
    best = 255
    for y in (cy - 10, cy, cy + 10):
        for x in range(cx - 3, cx + 4):
            c = img.pixelColor(x, y)
            best = min(best, (c.red() + c.green() + c.blue()) // 3)
    return best


def _setup(vp, layout):
    mesh_of, seam_x, path = layout(vp)
    vp.scene.version += 1
    vp.camera.set_view("front")
    vp.camera.perspective = False
    vp.camera.fit_to(V(X0 - 1.5, -1, -0.5), V(X0 + 1.5, 1, 2.5))
    _seam_darkness(vp)
    for g in path:
        vp.begin_group_edit(g)
        _seam_darkness(vp)
    return lambda: _seam(mesh_of(), seam_x)


@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda l: l.__name__)
def test_softening_a_seam_hides_its_line_at_once(win, layout):
    vp = win.viewport
    seam = _setup(vp, layout)
    drawn = _seam_darkness(vp)
    vp.history.execute(SetEdgeSoftCommand([seam()], True))
    gone = _seam_darkness(vp)
    assert gone > drawn + 60, (drawn, gone)
    vp.history.undo()
    assert _seam_darkness(vp) < gone - 60, "undo left the seam undrawn"
    vp.history.redo()
    assert _seam_darkness(vp) > drawn + 60, "redo drew the seam again"


def _bent(dx):
    """Two quads meeting at x = dx with a crease: the right one turns back."""
    m = Mesh()
    a, b, c = V(dx - 1, 0, 0), V(dx, 0, 0), V(dx + 1, 0.8, 0)
    a2, b2, c2 = V(dx - 1, 0, 2), V(dx, 0, 2), V(dx + 1, 0.8, 2)
    m.add_face([a, b, b2, a2])
    m.add_face([b, c, c2, b2])
    return m


def _step_across_seam(vp):
    """How far apart the shades either side of the seam are."""
    img = vp.grabFramebuffer()
    cy, cx = img.height() // 2, img.width() // 2
    lft, rgt = img.pixelColor(cx - 5, cy), img.pixelColor(cx + 5, cy)
    return sum(abs(p - q) for p, q in zip(
        (lft.red(), lft.green(), lft.blue()),
        (rgt.red(), rgt.green(), rgt.blue())))


def test_softening_a_crease_in_a_closed_group_shades_it_smooth(win):
    """The shading half of #1835: the faces on both sides of a softened
    crease share their normals at once, not after reopening the file."""
    vp = win.viewport
    g = Group(_bent(X0))
    vp.scene.groups.append(g)
    vp.scene.version += 1
    vp.camera.set_view("front")
    vp.camera.perspective = False
    vp.camera.fit_to(V(X0 - 1.5, -1, -0.5), V(X0 + 1.5, 1, 2.5))
    creased = _step_across_seam(vp)
    vp.history.execute(SetEdgeSoftCommand([_seam(g.mesh, X0)], True))
    smooth = _step_across_seam(vp)
    assert smooth < creased / 2, (creased, smooth)
