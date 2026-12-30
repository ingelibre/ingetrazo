# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A terrain's grid in the window: right-click ▸ Show Grid on a terrain
(checked while it shows, one undo step), not on a plain group; the view
draws the soft edges of the groups whose grid is on, and inside such a
group a click takes its soft edges."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication, QMenu

from core.group import Group
from core.mesh import Mesh
from core.terrain_mesh import grid_shown, grid_terrain, terrain_group

_app = QApplication.instance() or QApplication([])


def _terrain(name="Terrain"):
    return terrain_group(*grid_terrain(QVector3D(0, 0, 0),
                                       QVector3D(4, 4, 0), 1.0), name)


def _box():
    m = Mesh()
    m.add_face([QVector3D(*c) for c in
                ((10, 0, 0), (11, 0, 0), (11, 1, 0), (10, 1, 0))])
    return Group(m, "Box")


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.viewport.scene.groups.clear()
    w.viewport.scene.version += 1
    w.show()
    _app.processEvents()
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def _menu_entries(win, monkeypatch, sel):
    import views.main_window as mw

    class _Menu(QMenu):
        opened: list = []

        def exec(self, *a, **k):
            _Menu.opened.append(self)
            return None

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win.viewport.scene.select(sel)
    win.show_viewport_context_menu(QPoint(0, 0))
    return {a.text(): a for a in _Menu.opened[0].actions()}


def test_show_grid_is_offered_on_a_terrain_and_toggles_it(win, monkeypatch):
    from core.i18n import tr
    sc = win.viewport.scene
    g = _terrain()
    sc.groups.append(g)
    sc.version += 1
    acts = _menu_entries(win, monkeypatch, [g])
    act = acts[tr("Show Grid")]
    assert act.isCheckable() and act.isChecked()
    act.trigger()
    assert not grid_shown(g)
    win.viewport.history.undo()
    assert grid_shown(g)


def test_show_grid_is_not_offered_on_a_plain_group(win, monkeypatch):
    from core.i18n import tr
    sc = win.viewport.scene
    b = _box()
    sc.groups.append(b)
    sc.version += 1
    assert tr("Show Grid") not in _menu_entries(win, monkeypatch, [b])


def test_the_grid_shows_only_while_the_terrain_is_open(win):
    """Closed, a terrain reads smooth; opened to be shaped, its cells show
    (Marco, 2026-11-29: «que la malla se vea solo cuando la edito»)."""
    sc = win.viewport.scene
    vp = win.viewport
    g, other, b = _terrain(), _terrain("Other"), _box()
    sc.groups.extend([g, other, b])
    sc.version += 1
    assert vp._terrain_grid_points() is None       # nothing open
    vp.repaint()
    sc.begin_group_edit(g)
    try:
        pts = vp._terrain_grid_points()
        soft = sum(1 for e in g.mesh.edges if e.soft)
        assert pts is not None and len(pts) == soft   # this one, not Other
        vp.repaint()                                   # draws the grid
        from core.terrain_mesh import set_grid_shown
        set_grid_shown(g, False)
        sc.version += 1
        assert vp._terrain_grid_points() is None
        vp.repaint()
    finally:
        while sc.edit_group is not None:
            sc.end_group_edit()
    _app.processEvents()


def test_inside_a_terrain_that_shows_its_grid_soft_edges_are_clickable(win):
    from views.viewport.picking import _open_grid_shown
    sc = win.viewport.scene
    g = _terrain()
    sc.groups.append(g)
    sc.version += 1
    assert not _open_grid_shown(sc)
    sc.edit_group = g
    try:
        assert _open_grid_shown(sc)
        from core.terrain_mesh import set_grid_shown
        set_grid_shown(g, False)
        assert not _open_grid_shown(sc)
    finally:
        sc.edit_group = None


def _dark_pixels(image) -> int:
    n = 0
    for y in range(0, image.height(), 3):
        for x in range(0, image.width(), 3):
            c = image.pixelColor(x, y)
            if c.red() < 80 and c.green() < 80 and c.blue() < 80:
                n += 1
    return n


def test_opening_a_terrain_keeps_the_rest_of_the_frame(win):
    """The grid's buffer is made in the middle of a frame, and making a
    buffer releases the shader program: everything drawn after it — the
    edges, the open group's rim — went missing on the first frame."""
    import time
    sc = win.viewport.scene
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        pytest.skip("no OpenGL context on this platform")
    g = _terrain()
    sc.groups.append(g)
    sc.version += 1
    win._on_zoom_extents()

    def frame():
        end = time.time() + 1.0
        while time.time() < end:
            vp.update()
            _app.processEvents()
            time.sleep(0.02)
        return vp.grabFramebuffer()

    closed = _dark_pixels(frame())
    assert closed > 0                       # the rim, drawn dark
    vp.begin_group_edit(g)
    try:
        assert vp._terrain_grid_points() is not None
        assert _dark_pixels(frame()) > 0    # still there, with the grid
    finally:
        while sc.edit_group is not None:
            sc.end_group_edit()
