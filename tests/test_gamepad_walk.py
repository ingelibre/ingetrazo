# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A game pad walks as in a game (Marco, 14-12): in the Walkthrough the
engineer, in Walk and First Person the eye. The left stick walks, the right
one turns, L3 runs, A jumps, B sits, X goes through, Start leaves; outside
them the pad keeps navigating the camera."""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D as V

from core.gamepad import GamepadSample, GamepadSettings, shaped
from tests.test_walkthrough_extension import (  # noqa: F401 — the fixture
    _box, _changed, _ext, _frames, _play_on, win)


def test_shaped_applies_the_dead_zone_and_keeps_the_signs():
    st = GamepadSettings(deadzone=0.12)
    s = shaped(GamepadSample(left_x=0.05, left_y=1.0, right_x=-0.6), st)
    assert s.left_x == 0.0 and s.left_y == pytest.approx(1.0)
    assert -0.6 < s.right_x < 0.0


def _floor(win):
    _box(win.viewport.scene.mesh, (-20, -20, -0.2), (20, 20, 0.0))
    _changed(win)


def _active(win, monkeypatch):
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    from views import gamepad_input
    monkeypatch.setattr(gamepad_input, "current_settings",
                        lambda: GamepadSettings())


def test_the_left_stick_walks_him_and_the_camera_navigation_leaves_it(win, monkeypatch):
    _active(win, monkeypatch)
    _floor(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    y0 = walk.pos[1]
    for _ in range(45):
        win._on_gamepad_motion(GamepadSample(left_y=1.0), 1 / 30)
        _frames(walk, 1)
    assert walk.pos[1] - y0 > 1.0                      # forward, along +y
    assert walk.speed == pytest.approx(1.3, abs=0.05)  # walking
    # Pushed half way: slower.
    for _ in range(30):
        win._on_gamepad_motion(GamepadSample(left_y=0.6), 1 / 30)
        _frames(walk, 1)
    assert 0.3 < walk.speed < 1.1
    # L3: running, until the stick rests.
    win._on_gamepad_button("left_stick", True)
    win._on_gamepad_button("left_stick", False)
    for _ in range(30):
        win._on_gamepad_motion(GamepadSample(left_y=1.0), 1 / 30)
        _frames(walk, 1)
    assert walk.speed > 3.0
    win._on_gamepad_motion(GamepadSample(), 1 / 30)
    assert not walk.pad_run


def test_the_right_stick_turns_the_camera_round_him(win, monkeypatch):
    _active(win, monkeypatch)
    _floor(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    yaw, pitch = walk.cam_yaw, walk.cam_pitch
    win._on_gamepad_motion(GamepadSample(right_x=1.0), 0.1)
    assert walk.cam_yaw < yaw                           # to the right
    win._on_gamepad_motion(GamepadSample(right_y=1.0), 0.1)
    assert walk.cam_pitch < pitch                       # looks up


def test_a_jumps_b_sits_and_start_leaves(win, monkeypatch):
    _active(win, monkeypatch)
    _floor(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _frames(walk, 3)
    win._on_gamepad_button("a", True)
    win._on_gamepad_button("a", False)
    _frames(walk, 6)
    assert walk.pos[2] > 0.1
    _frames(walk, 60)
    win._on_gamepad_button("b", True)
    win._on_gamepad_button("b", False)
    assert walk.seated
    win._on_gamepad_button("b", True)
    assert not walk.seated
    win._on_gamepad_button("x", True)
    from walkthrough.walker import K_E
    assert K_E in walk.keys
    win._on_gamepad_button("x", False)
    assert K_E not in walk.keys
    walk.help_until = walk.clock                       # the keys faded
    win._on_gamepad_button("back", True)               # Back: the keys again
    assert walk._help_alpha() == 1.0 and walk.playing
    win._on_gamepad_button("start", True)
    assert not walk.playing


def test_outside_a_walk_the_pad_still_navigates_the_camera(win, monkeypatch):
    _active(win, monkeypatch)
    _floor(win)
    cam = win.viewport.camera
    yaw = cam.yaw
    for _ in range(10):
        win._on_gamepad_motion(GamepadSample(left_x=1.0), 1 / 30)
    assert cam.yaw != yaw                               # the left stick orbits


@pytest.mark.parametrize("key", ["walk", "first_person"])
def test_walk_and_first_person_walk_with_the_sticks(win, monkeypatch, key):
    _active(win, monkeypatch)
    _floor(win)
    vp = win.viewport
    win._activate_tool(key)
    tool = vp.active_tool
    from tools.walkthrough import eye_height
    vp.camera.look_from(V(0, 0, eye_height()), V(0, 1, 0))
    e0 = vp.camera.eye()
    for _ in range(30):
        win._on_gamepad_motion(GamepadSample(left_y=1.0), 1 / 30)
    e1 = vp.camera.eye()
    assert (e1 - e0).length() > 0.8                     # ~1.5 m/s for 1 s
    assert e1.z() == pytest.approx(e0.z(), abs=0.05)     # on the floor
    f0 = vp.camera.forward()
    win._on_gamepad_motion(GamepadSample(right_x=1.0), 0.2)
    f1 = vp.camera.forward()
    turned = math.degrees(math.atan2(f1.y(), f1.x()) - math.atan2(f0.y(), f0.x()))
    assert -40 < turned < -10                            # 28° to the right
    win._on_gamepad_button("left_stick", True)
    assert tool._pad_state()["run"]
    if key == "first_person":
        win._on_gamepad_button("rb", True)
        z = vp.camera.eye().z()
        win._on_gamepad_motion(GamepadSample(), 0.5)
        assert vp.camera.eye().z() > z + 0.3
        win._on_gamepad_button("rb", False)
    win._activate_tool("select")
