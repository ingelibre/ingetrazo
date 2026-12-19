# SPDX-License-Identifier: GPL-3.0-or-later
"""A window or a door that stands upright (blue axis up, like every dynamic
component) says which of its sides is flush with the wall: its «cut plane».
The hole is cut from that side, into the wall; the arrow over it shows the
way, and flipping reverses it. Choosing the plane is one undo step."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core import openings  # noqa: E402
from core.group import Group  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.orient import orient_outward  # noqa: E402
from core.scene import Scene  # noqa: E402


def _wall(mesh, length=3.0, thick=0.2, height=2.5):
    p = [V(0, 0, 0), V(length, 0, 0), V(length, thick, 0), V(0, thick, 0)]
    q = [V(0, 0, height), V(length, 0, height), V(length, thick, height),
         V(0, thick, height)]
    mesh.add_face(p)
    mesh.add_face(q)
    for i in range(4):
        j = (i + 1) % 4
        mesh.add_face([p[i], p[j], q[j], q[i]])
    orient_outward(mesh)


def _upright_window(x=1.0, z=0.9, w=1.0, h=1.2, depth=0.05, bars=False):
    """Standing as drawn in the front view: x across, z up, y into the wall;
    its front is at y = 0. ``bars`` builds it of four bars (no single face
    is the outline) instead of one pane."""
    g = Group(name="Window")
    m = g.mesh
    if bars:
        t = 0.05
        for lo, hi in (((x, z), (x + t, z + h)),
                       ((x + w - t, z), (x + w, z + h)),
                       ((x, z), (x + w, z + t)),
                       ((x, z + h - t), (x + w, z + h))):
            m.add_face([V(lo[0], 0, lo[1]), V(hi[0], 0, lo[1]),
                        V(hi[0], 0, hi[1]), V(lo[0], 0, hi[1])])
    else:
        m.add_face([V(x, 0, z), V(x + w, 0, z), V(x + w, 0, z + h), V(x, 0, z + h)])
        m.add_face([V(x, depth, z), V(x, depth, z + h),
                    V(x + w, depth, z + h), V(x + w, depth, z)])
    return g


def _closed(mesh) -> bool:
    return all(len(e.faces) == 2 for e in mesh.edges)


@pytest.fixture
def model():
    scene = Scene()
    _wall(scene.mesh)
    return scene, History(scene)


def _choose(history, scene, g, side):
    history.execute(openings.SetCutPlaneCommand([g], side))


def test_an_upright_window_has_nothing_to_cut_on_its_base_plane():
    g = _upright_window()
    fp = openings.footprint(g)
    n = openings._normal(fp)
    assert abs(n.z()) > 0.99                      # horizontal: not the wall


def test_the_front_plane_takes_the_outline_on_the_wall(model):
    scene, history = model
    g = _upright_window()
    history.execute(InsertGroupCommand(g))
    before = len(scene.mesh.faces)
    _choose(history, scene, g, "front")
    assert openings.side_of(g) == "front"
    fp = openings.footprint(g)
    assert all(abs(p.y()) < 1e-6 for p in fp)
    assert {round(p.x(), 4) for p in fp} == {1.0, 2.0}
    assert {round(p.z(), 4) for p in fp} == {0.9, 2.1}
    assert len(scene.mesh.faces) == 10 and before == 6   # opened through
    assert _closed(scene.mesh)


def test_choosing_the_plane_is_one_undo_step(model):
    scene, history = model
    g = _upright_window()
    history.execute(InsertGroupCommand(g))
    _choose(history, scene, g, "front")
    history.undo()
    assert len(scene.mesh.faces) == 6
    assert openings.side_of(g) is None
    history.redo()
    assert len(scene.mesh.faces) == 10


def test_the_arrow_points_into_the_wall_and_flipping_reverses_the_cut(model):
    scene, history = model
    g = _upright_window()
    history.execute(InsertGroupCommand(g))
    _choose(history, scene, g, "front")
    centre, n = openings.direction(g)
    assert n.y() > 0.99 and abs(centre.y()) < 1e-6        # from y = 0 into the wall
    assert openings.flipped_side(g) == "back"
    _choose(history, scene, g, openings.flipped_side(g))
    assert len(scene.mesh.faces) == 6                      # air behind: wall whole
    assert openings.direction(g)[1].y() < -0.99
    _choose(history, scene, g, openings.flipped_side(g))   # and back again
    assert len(scene.mesh.faces) == 10


def test_a_component_of_bars_takes_the_rectangle_the_bars_cover(model):
    scene, history = model
    g = _upright_window(bars=True)
    openings.set_ext_entry(g, {"on": True})
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    fp = openings.footprint(g)
    assert {round(p.x(), 4) for p in fp} == {1.0, 2.0}      # not one bar
    assert {round(p.z(), 4) for p in fp} == {0.9, 2.1}


def test_the_largest_face_still_is_the_outline_when_it_holds_the_rest(model):
    scene, history = model
    g = _upright_window()
    g.mesh.add_face([V(1.2, 0, 1.0), V(1.4, 0, 1.0), V(1.4, 0, 1.2),
                     V(1.2, 0, 1.2)])                       # a small pane in it
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    fp = openings.footprint(g)
    assert {round(p.x(), 4) for p in fp} == {1.0, 2.0}


def test_an_arch_keeps_its_shape_as_the_automatic_outline(model):
    scene, history = model
    g = Group(name="Arch")
    g.mesh.add_face([V(1, 0, 0.9), V(2, 0, 0.9), V(2, 0, 1.8), V(1.5, 0, 2.2),
                     V(1, 0, 1.8)])
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    assert len(openings.footprint(g)) == 5


def test_the_box_outline_is_a_choice_that_survives_a_new_plane(model):
    scene, history = model
    g = _upright_window(bars=True)
    history.execute(openings.SetCutOutlineCommand([g], "box"))
    assert openings.outline_mode(g) == "box"
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    assert openings.outline_mode(g) == "box"
    box = openings.footprint(g)
    assert {round(p.x(), 4) for p in box} == {1.0, 2.0}
    history.undo()
    history.undo()
    assert openings.outline_mode(g) == "auto"


def test_both_outlines_cover_a_part_off_the_plane(model):
    scene, history = model
    g = _upright_window(w=1.0, h=1.2, depth=0.05)
    g.mesh.add_face([V(0.5, 0.03, 0.9), V(1.0, 0.03, 0.9), V(1.0, 0.03, 1.0),
                     V(0.5, 0.03, 1.0)])                    # a part off the plane
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    history.execute(openings.SetCutOutlineCommand([g], "box"))
    xs = {round(p.x(), 4) for p in openings.footprint(g)}
    assert xs == {0.5, 2.0}
    history.execute(openings.SetCutOutlineCommand([g], "auto"))
    # Automatic reads the part off the plane as part of the component too.
    assert {round(p.x(), 4) for p in openings.footprint(g)} == {0.5, 2.0}


def test_a_plane_that_says_box_is_still_read_as_box():
    g = _upright_window(bars=True)
    openings.set_ext_entry(g, {"on": True, "plane": {
        "n": [0.0, -1.0, 0.0], "d": 0.0, "outline": "box"}})
    assert openings.outline_mode(g) == "box"


def test_the_base_plane_is_unchanged_when_none_is_chosen():
    g = _upright_window()
    assert openings.side_of(g) is None
    assert openings.flipped_side(g) == "bottom"


def test_a_sill_sticking_out_does_not_keep_it_from_cutting(model):
    scene, history = model
    g = _upright_window()
    # A sill 5 mm in front of the wall's face: the component's outermost
    # point is not where the wall is.
    g.mesh.add_face([V(1.0, -0.005, 0.9), V(2.0, -0.005, 0.9),
                     V(2.0, -0.005, 0.95), V(1.0, -0.005, 0.95)])
    history.execute(InsertGroupCommand(g))
    _choose(history, scene, g, "front")
    assert len(scene.mesh.faces) == 10 and _closed(scene.mesh)
    assert all(abs(p[1]) < 1e-5 for p in openings.made(g)["a"])   # on the face
    centre, n = openings.direction(g)
    assert abs(centre.y()) < 1e-5 and n.y() > 0.99
    # Flipped, only the wall's skin could be met from inside: nothing is cut.
    _choose(history, scene, g, "back")
    assert len(scene.mesh.faces) == 6
    assert not any(f.hole_loops for f in scene.mesh.faces)
    _choose(history, scene, g, "front")
    assert len(scene.mesh.faces) == 10


# ---- the window: the menu's command and the arrow ------------------------------
@pytest.fixture
def win(tmp_path, monkeypatch):
    # Same isolation as tests/test_extension_api_v2.py's window.
    import sys
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    store = tmp_path / "settings"
    store.mkdir()
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(store))
    shared = next(m._settings_dir for n, m in list(sys.modules.items())
                  if n.endswith("conftest") and hasattr(m, "_settings_dir"))
    import core.extensions as extensions
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1000, 700)
    w.show()
    QApplication.processEvents()
    yield w
    w._workspace = None
    w._saved_version = w.viewport.scene.version
    w.close()
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, shared)


def test_the_menu_command_and_the_arrow(win):
    from PySide6.QtGui import QColor, QImage, QPainter
    vp = win.viewport
    _wall(vp.scene.mesh)
    g = _upright_window()
    vp.history.execute(InsertGroupCommand(g))
    vp.scene.selection.clear()
    vp.scene.selection.add(g)
    win.set_cut_plane("front")                      # chooses the side, marks it
    assert openings.side_of(g) == "front" and openings.wants_opening(g)
    assert len(vp.scene.mesh.faces) == 10
    win.set_cut_plane("flip")                       # air behind: it closes
    assert openings.side_of(g) == "back" and len(vp.scene.mesh.faces) == 6
    win.set_cut_plane("flip")
    assert len(vp.scene.mesh.faces) == 10
    img = QImage(vp.width(), vp.height(), QImage.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    vp._draw_cut_arrows(p)                          # the arrow, over the selection
    p.end()
    orange = QColor(232, 116, 42).rgb()
    assert any(img.pixel(x, y) == orange
               for x in range(0, img.width(), 2) for y in range(0, img.height(), 2))


def test_the_cut_outline_is_chosen_in_the_right_click_menu(win, monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu
    import views.main_window as mw

    class _Menu(QMenu):
        opened: list = []

        def exec(self, *a, **k):
            _Menu.opened.append(self)
            return None

    monkeypatch.setattr(mw, "QMenu", _Menu)
    vp = win.viewport
    _wall(vp.scene.mesh)
    g = _upright_window(bars=True)
    vp.history.execute(InsertGroupCommand(g))
    win.set_cut_plane("front")

    def submenu():
        _Menu.opened.clear()
        vp.scene.select([g])
        win.show_viewport_context_menu(QPoint(0, 0))
        options = next(a for a in _Menu.opened[0].actions()
                       if a.text() == "Opening Options")
        top = next(a for a in options.menu().actions()
                   if a.text() == "Cut Outline")
        return {a.text(): a for a in top.menu().actions()}

    items = submenu()
    assert items["Automatic (what lies on the plane)"].isChecked()
    items["Box (the rectangle it covers)"].trigger()
    assert openings.outline_mode(g) == "box"
    assert submenu()["Box (the rectangle it covers)"].isChecked()
    vp.history.undo()
    assert openings.outline_mode(g) == "auto"


def test_a_group_of_windows_cuts_all_of_them_even_when_one_is_behind_the_plane(model):
    scene, history = model
    kids = []
    for x, dy in ((0.3, 0.0), (1.9, 0.03)):
        c = _upright_window(x=x, w=0.8)
        for v in list(c.mesh.vertices):
            c.mesh.move_vertex(v, V(0, dy, 0))
        kids.append(c)
    parent = Group(name="Windows")
    parent.adopt(kids)
    history.execute(InsertGroupCommand(parent))
    history.execute(openings.SetCutPlaneCommand([parent], "front"))
    xs = {round(p.x(), 4) for p in openings.footprint(parent)}
    assert xs == {0.3, 2.7}


def test_the_cut_plane_is_chosen_by_axis_and_flipped(win, monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu
    import views.main_window as mw

    class _Menu(QMenu):
        opened: list = []

        def exec(self, *a, **k):
            _Menu.opened.append(self)
            return None

    monkeypatch.setattr(mw, "QMenu", _Menu)
    vp = win.viewport
    _wall(vp.scene.mesh)
    g = _upright_window()
    vp.history.execute(InsertGroupCommand(g))
    win.set_cut_plane("front")

    def plane_menu():
        _Menu.opened.clear()
        vp.scene.select([g])
        win.show_viewport_context_menu(QPoint(0, 0))
        menu = {a.text(): a for a in _Menu.opened[0].actions()}
        # The odd window's settings, in one submenu: the menu stays short.
        assert "Cut Opening" in menu and "Cut Plane" not in menu
        top = {a.text(): a for a in menu["Opening Options"].menu().actions()}
        assert "Cut Depth…" in top
        return {a.text(): a for a in top["Cut Plane"].menu().actions()}

    items = plane_menu()
    assert [t for t in items if t] == ["X (red axis)", "Y (green axis)",
                                       "Z (blue axis)", "Flip Cut Direction"]
    assert items["Y (green axis)"].isChecked()
    items["X (red axis)"].trigger()
    assert openings.side_of(g) == "left"
    assert plane_menu()["X (red axis)"].isChecked()
    plane_menu()["Flip Cut Direction"].trigger()
    assert openings.side_of(g) == "right"



def test_the_components_toolbar_follows_the_selection(win):
    from core.history import InsertGroupCommand
    bar = win.components_toolbar
    vp = win.viewport
    assert win.toolbars["components"].isHidden()      # off until turned on
    _wall(vp.scene.mesh)
    g = _upright_window()
    vp.history.execute(InsertGroupCommand(g))
    vp.scene.select([])
    bar.refresh()
    assert not bar.cut.isEnabled() and not bar.make_group.isEnabled()
    vp.scene.select([g])
    bar.refresh()
    assert bar.cut.isEnabled() and bar.flip.isEnabled() and bar.explode.isEnabled()
    assert not bar.cut.isChecked()
    bar.cut.trigger()                              # Cut Opening on
    assert openings.wants_opening(g)
    bar.refresh()
    assert bar.cut.isChecked()
    win.set_cut_plane("front")
    bar.flip.trigger()
    assert openings.side_of(g) == "back"
    bar.cut_menu.aboutToShow.emit()
    texts = [a.text() for a in bar.cut_menu.actions()]
    assert texts == ["Cut Plane", "Cut Depth…", "Cut Outline"]
    bar.make_group.trigger()
    assert any(isinstance(x, Group) and x is not g for x in vp.scene.groups)


def test_the_toolbar_buttons_open_the_tray_sections(win):
    bar = win.components_toolbar
    vp = win.viewport
    g = _upright_window()
    vp.history.execute(InsertGroupCommand(g))
    vp.scene.select([g])
    bar.refresh()
    bar.library.trigger()
    assert win.tray.isVisible() or not win.tray.isHidden()
    assert win.tray.components.parentWidget()._btn.isChecked()
    bar.options.trigger()
    assert win.tray.component_options.parentWidget()._btn.isChecked()
