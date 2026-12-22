# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""plugins/hinges in a window: its right-click entries and clicks."""
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QMenu

from core.hinges import hinge_of
from tests.test_hinges import bounds, slab
from tests.test_walkthrough_extension import _changed, win  # noqa: F401


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@pytest.fixture
def ext(win):                                                # noqa: F811
    from views.extension_api import ExtensionApp
    import hinges
    app = ExtensionApp(win, "hinges")
    hinges.setup(app)
    win.viewport.scene.groups.append(slab())
    _changed(win)
    return app._hinges


def entries(ext, selection):
    menu = QMenu()
    ext.context_menu(menu, selection)
    acts = menu.actions()
    if not acts:
        return {}
    assert len(acts) == 1
    return {a.text(): a for a in acts[0].menu().actions() if a.text()}, menu


def test_give_open_flip_and_remove(win, ext):                # noqa: F811
    g = win.viewport.scene.groups[-1]
    history = win.viewport.history
    start = len(history.undo_stack)
    t = ext.t
    acts, _m = entries(ext, [g])
    assert t["open"] not in acts and t["remove"] not in acts
    acts[t["door_left"]].trigger()
    wait(900)                                   # it opens by itself, to show
    assert hinge_of(g)["open"] and len(history.undo_stack) == start + 2
    was = bounds(g)
    acts, _m = entries(ext, [g])
    assert t["close"] in acts and t["door_left"] not in acts
    acts[t["flip"]].trigger()
    wait(50)
    assert hinge_of(g)["open"] and bounds(g)[1][1] > was[1][1] + 0.5
    assert len(history.undo_stack) == start + 3
    history.undo()
    assert bounds(g)[0] == pytest.approx(was[0], abs=1e-4)
    ext.set_all(False)
    assert not hinge_of(g)["open"]
    ext.remove([g])
    assert hinge_of(g) is None and not ext.all()


def test_a_change_meanwhile_stops_the_swing(win, ext):        # noqa: F811
    if getattr(win.viewport, "_gl", None) is None:
        pytest.skip("no 3D view here (offscreen on Windows): nothing swings")
    g = win.viewport.scene.groups[-1]
    ext.give([g], "drawer")
    assert ext.swing is not None and not ext.swing.over
    _changed(win)
    for _ in range(20):         # a real window's first frame can take a while
        wait(20)
        if ext.swing.over:
            break
    assert ext.swing.over and not hinge_of(g)["open"]
    assert not getattr(win.viewport, "_preview_groups", None)


def test_a_locked_piece_has_no_entries(win, ext):              # noqa: F811
    g = win.viewport.scene.groups[-1]
    g.locked = True
    menu = QMenu()
    ext.context_menu(menu, [g])
    assert not menu.actions()


def test_an_axis_of_two_clicks_and_opening_with_a_click(win, ext):  # noqa: F811
    from PySide6.QtCore import Qt
    from views.extension_api import ExtensionApp
    g = win.viewport.scene.groups[-1]
    vp = win.viewport
    ExtensionApp(win, "t").place_camera((0.45, -4, 1.2), (0.45, 0, 1.0))
    wait(50)
    from PySide6.QtGui import QVector3D as V
    ext.two_clicks(g)
    handler = ext.session.handler
    for p in (V(0, 0, 0), V(0, 0, 2.1)):
        x, y = vp._world_to_pixel(p)[:2]
        handler.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
    wait(900)
    h = hinge_of(g)
    assert h and h["open"] and abs(h["axis"][2]) > 0.99
    ext.click_mode()
    x, y = vp._world_to_pixel(V(0.02, float(bounds(g)[0][1] + bounds(g)[1][1]) / 2, 1.0))[:2]
    ext.session.handler.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
    wait(900)
    assert not hinge_of(g)["open"]
    ext.session.end()


def test_the_components_toolbar_has_the_same_command(win, ext):  # noqa: F811
    """One action for the menu and the button, in while the clicks are on."""
    bar = win.components_toolbar
    act = ext.click_action
    acts = bar.tb.actions()
    assert acts.index(act) == acts.index(bar.options) + 1
    assert acts[acts.index(act) + 1].isSeparator()
    assert not act.icon().isNull() and act.text() == ext.t["click_mode"]
    act.trigger()                               # nothing opens in this model
    assert not act.isChecked() and not ext.clicking()
    ext.give([win.viewport.scene.groups[-1]], "door_left")
    act.trigger()
    assert act.isChecked() and ext.clicking()
    act.trigger()                               # pressed again: off
    assert not act.isChecked() and not ext.clicking()
    act.trigger()
    ext.session.end("escape")                   # Esc in the view
    assert not act.isChecked()
    act.trigger()
    ext.two_clicks(win.viewport.scene.groups[-1])   # another session instead
    assert not act.isChecked() and not ext.clicking()
    ext.session.end()


# ---- dynamic components and pieces inside other groups ------------------------
def _house(win, action='ANIMATEFAST("Leaf!RotZ",0,90)'):     # noqa: F811
    """A dynamic door two groups down, alone in the model."""
    from core.group import Group
    from tests.test_interact import door, moved
    scene = win.viewport.scene
    house, room = Group(name="House"), Group(name="Room")
    house.xform, room.xform = moved(x=5), moved(y=3)
    house.children, room.children = [room], [door(action)]
    scene.groups[:] = [house]
    _changed(win)
    return house, room


def _leaf_box(win, room):                                    # noqa: F811
    from core import interact as I
    house = win.viewport.scene.groups[0]
    p = I.points_of([house, room, room.children[0],
                     room.children[0].children[0]])
    return p.min(axis=0), p.max(axis=0)


def test_a_click_works_a_dynamic_door_inside_a_house(win, ext):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QVector3D as V
    from views.extension_api import ExtensionApp
    from views.interact import ClickMotion
    _house_, room = _house(win)
    vp = win.viewport
    start = len(vp.history.undo_stack)
    ExtensionApp(win, "t").place_camera((5.45, -2, 1.2), (5.45, 3, 1.0))
    wait(50)
    ext.click_mode()
    x, y = vp._world_to_pixel(V(5.45, 3.0, 1.0))[:2]
    ext.session.handler.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
    if getattr(vp, "_gl", None) is not None:
        assert isinstance(ext.swing, ClickMotion)
        assert not ext.swing.objects          # one rigid way: as it is drawn
        wait(120)
        assert not ext.swing.over and vp._preview_groups
        assert len(vp.history.undo_stack) == start
    wait(900)
    assert len(vp.history.undo_stack) == start + 1
    assert not getattr(vp, "_preview_groups", None)
    assert _leaf_box(win, room)[1][1] == pytest.approx(3.9, abs=1e-3)
    # Twice in a hurry: the second waits for nothing and is not lost.
    path = [vp.scene.groups[0], room, room.children[0]]
    ext.act(path)
    ext.act(path)
    wait(900)
    assert len(vp.history.undo_stack) == start + 3
    assert _leaf_box(win, room)[1][1] == pytest.approx(3.9, abs=1e-3)
    ext.session.end()


def test_twice_in_a_hurry_counts_twice_with_nothing_shown_moving(win, ext):  # noqa: F811
    """The first click redraws the component as another object at once: the
    second, on the piece as it was, did nothing (Windows, no 3D view)."""
    _h, room = _house(win)
    path = [_h, room, room.children[0]]
    start = len(win.viewport.history.undo_stack)
    ext.act(path, animate=False)
    ext.act(path, animate=False)
    assert len(win.viewport.history.undo_stack) == start + 2
    assert _leaf_box(win, room)[1][1] < 3.5            # open, and shut again


def test_two_leaves_each_their_way(win, ext):                # noqa: F811
    from core.group import copy_group
    _h, room = _house(win, 'ANIMATEFAST("Leaf!RotZ",0,90);'
                           'ANIMATEFAST("Other!RotZ",0,-90)')
    root = room.children[0]
    other = copy_group(root.children[0])
    other.ext["skp_dc_import"]["instance_attributes"]["_name"] = "Other"
    from tests.test_interact import moved
    other.xform = moved(x=2)
    root.children.append(other)
    _changed(win)
    ext.act([_h, room, root])
    vp = win.viewport
    if getattr(vp, "_gl", None) is not None:
        assert len(ext.swing.objects) == 2
        wait(150)
        assert not ext.swing.over and len(vp._ext_moving) >= 2
    wait(900)
    assert not vp._ext_moving
    assert not getattr(vp, "_preview_groups", None)
    assert _leaf_box(win, room)[1][1] == pytest.approx(3.9, abs=1e-3)


def test_a_component_with_a_click_action_offers_it(win, ext):  # noqa: F811
    from tests.test_interact import door
    g = door('SET("Leaf!X", 10, 20); NOTHING("a")')
    win.viewport.scene.groups[:] = [g]
    _changed(win)
    menu = QMenu()
    ext.context_menu(menu, [g])
    act = menu.actions()[0]
    assert act.text() == ext.t["act"]
    act.trigger()
    wait(60)
    assert win.viewport.scene.groups[0] is not g
    assert "NOTHING" in win.statusBar().currentMessage()


def test_open_everything_reaches_inside(win, ext):           # noqa: F811
    from core.group import Group
    from tests.test_interact import moved
    scene = win.viewport.scene
    g = slab(instance=True)
    from core.hinges import guess_hinge
    g.ext = {"hinge": guess_hinge(g, "door_left", (0.45, -5, 1.6))}
    house = Group(name="House")
    house.xform, house.children = moved(x=4), [g]
    scene.groups[:] = [house]
    _changed(win)
    ext.set_all(True)
    assert hinge_of(g)["open"]
    ext.set_all(False)
    assert not hinge_of(g)["open"]


def test_a_scene_is_shown_by_name_or_number(win, ext, monkeypatch):  # noqa: F811
    from types import SimpleNamespace as NS
    seen = []
    monkeypatch.setattr(win.tray.scenes, "show_view", lambda v: seen.append(v.name))
    monkeypatch.setattr(win.viewport.scene, "saved_views",
                        [NS(name="Front"), NS(name="Roof")])
    for which in ("roof", 1.0, "9", "nothing"):
        ext._show_scene(which)
    assert seen == ["Roof", "Front"]


def test_a_second_click_while_it_moves_counts(win, ext):       # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QVector3D as V
    from views.extension_api import ExtensionApp
    if getattr(win.viewport, "_gl", None) is None:
        pytest.skip("no 3D view here (offscreen on Windows): nothing swings")
    vp = win.viewport
    g = vp.scene.groups[-1]
    ext.give([g], "door_left")
    wait(900)
    ext.toggle([g], animate=False)
    assert not hinge_of(g)["open"]
    ExtensionApp(win, "t").place_camera((0.45, -4, 1.2), (0.45, 0, 1.0))
    wait(50)
    ext.click_mode()
    steps = len(vp.history.undo_stack)
    x, y = vp._world_to_pixel(V(0.45, 0, 1.0))[:2]
    for _ in range(2):
        ext.session.handler.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
        wait(60)
    wait(900)
    assert len(vp.history.undo_stack) == steps + 2
    assert not hinge_of(g)["open"]
    ext.session.end()
