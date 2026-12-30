# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Camera ▸ Previous View / Next View (a user's request for «zoom
previous», 12-2026): back to the views the camera rested on."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

from core.view_history import ViewHistory

_app = QApplication.instance() or QApplication([])


# ---- The list ---------------------------------------------------------------

def _h(limit=50):
    return ViewHistory(lambda a, b: a == b, limit)


def test_back_and_forward_walk_the_views():
    h = _h()
    for v in "abc":
        assert h.record(v)
    assert not h.record("c")                     # the same view: kept once
    assert h.back() == "b" and h.back() == "a"
    assert h.back() is None                      # nothing before the first
    assert h.forward() == "b" and h.forward() == "c"
    assert h.forward() is None


def test_moving_after_going_back_drops_the_views_ahead():
    h = _h()
    for v in "abc":
        h.record(v)
    h.back()                                     # at b
    h.record("d")
    assert not h.can_go_forward()
    assert h.back() == "b" and h.back() == "a"


def test_back_from_a_view_not_recorded_yet_comes_back_to_the_last():
    h = _h()
    h.record("a")
    assert h.back(live="moved") == "a"           # the live view is kept…
    assert h.forward() == "moved"                # …to come forward to


def test_the_oldest_views_go_first():
    h = _h(limit=3)
    for v in "abcde":
        h.record(v)
    assert len(h) == 3
    assert h.back() == "d" and h.back() == "c" and h.back() is None


# ---- In the window ----------------------------------------------------------

@pytest.fixture
def win(monkeypatch):
    from views.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "VIEW_GLIDE_S", 0.0)   # no glide: jump
    w = MainWindow()
    w.show()
    _app.processEvents()
    w._view_rest_timer.stop()                    # the test ticks it itself
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def _rest(w):
    """Two readings of a still camera: the view is recorded."""
    w._note_view_at_rest()
    w._note_view_at_rest()


def _where(w):
    cam = w.viewport.camera
    return (round(cam.yaw, 6), round(cam.pitch, 6), round(cam.distance, 6),
            tuple(round(c, 6) for c in (cam.target.x(), cam.target.y(),
                                        cam.target.z())))


def test_previous_view_goes_back_and_next_view_returns(win):
    cam = win.viewport.camera
    cam.set_view("iso")
    _rest(win)
    iso = _where(win)
    cam.set_view("top")
    _rest(win)
    top = _where(win)
    cam.distance *= 3.0                          # a zoom out
    cam.target = QVector3D(5, 2, 0)              # and a pan
    _rest(win)
    far = _where(win)
    assert len({iso, top, far}) == 3

    win._act_view_previous.trigger()
    assert _where(win) == top
    win._act_view_previous.trigger()
    assert _where(win) == iso
    win._act_view_next.trigger()
    assert _where(win) == top
    win._act_view_next.trigger()
    assert _where(win) == far


def test_previous_view_right_after_a_move_comes_back_from_it(win):
    cam = win.viewport.camera
    cam.set_view("iso")
    _rest(win)
    iso = _where(win)
    cam.yaw += 0.7                               # moved, not at rest yet
    win._act_view_previous.trigger()
    assert _where(win) == iso


def test_the_entries_are_in_the_camera_menu_with_their_keys(win):
    from PySide6.QtGui import QKeySequence
    assert win._act_view_previous.shortcut() == QKeySequence("Alt+Left")
    assert win._act_view_next.shortcut() == QKeySequence("Alt+Right")
    camera = next(a.menu() for a in win.menuBar().actions()
                  if a.menu() is not None
                  and win._act_zoom_extents in a.menu().actions())
    assert win._act_view_previous in camera.actions()
    assert win._act_view_next in camera.actions()
