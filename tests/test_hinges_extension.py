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
    g = win.viewport.scene.groups[-1]
    ext.give([g], "drawer")
    assert ext.swing is not None and not ext.swing.over
    _changed(win)
    wait(60)
    assert ext.swing.over and not hinge_of(g)["open"]
    assert not win.viewport._preview_groups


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
