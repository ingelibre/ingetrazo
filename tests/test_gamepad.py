# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Gamepad navigation — without a pad.

The mapping is the 3D mouse's, «you hold the model», checked against where
the model lands on screen; the XInput report is a pure function so its signs
and button bits can be pinned too. What only the hardware can tell — which
axis a given pad really reports — is one line per backend in
``views/gamepad_input.py`` and is configurable in Preferences ▸ Gamepad.
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QVector3D

from core.camera import OrbitCamera
from core.gamepad import (AXES, AXIS_ACTIONS, BUTTON_ACTIONS, BUTTONS,
                          DEFAULT_BUTTON_ACTIONS, DEFAULT_INVERSION,
                          DEFAULT_MAPPING, STEP_ACTIONS, GamepadSample,
                          GamepadSettings, apply_button_step, apply_gamepad,
                          mapped_movements)
from views.gamepad_input import read_xinput


def _cam():
    c = OrbitCamera()
    c.set_aspect(800, 600)
    return c


def _on_screen(cam, p=QVector3D(0, 0, 0)):
    """Where world point *p* lands in normalised device coordinates."""
    m = cam.projection_matrix() * cam.view_matrix()
    v = m.map(p)
    return v.x(), v.y()


def _push(sample, cam=None, dt=0.05, pivot=None, **kw):
    cam = cam or _cam()
    moved = apply_gamepad(cam, sample, dt, 600, GamepadSettings(**kw),
                          pivot=pivot)
    return cam, moved


def test_the_default_mapping_is_the_3d_mouse_one():
    assert DEFAULT_MAPPING["left_x"] == "orbit_x"
    assert DEFAULT_MAPPING["left_y"] == "orbit_y"
    assert DEFAULT_MAPPING["right_x"] == "pan_x"
    assert DEFAULT_MAPPING["right_y"] == "pan_y"
    assert DEFAULT_MAPPING["left_trigger"] == "zoom"
    assert DEFAULT_MAPPING["right_trigger"] == "zoom"
    assert DEFAULT_BUTTON_ACTIONS["a"] == "fit"
    assert DEFAULT_BUTTON_ACTIONS["b"] == "projection"
    assert DEFAULT_BUTTON_ACTIONS["dpad_left"] == "roll_right"
    assert DEFAULT_BUTTON_ACTIONS["dpad_right"] == "roll_left"
    assert DEFAULT_BUTTON_ACTIONS["dpad_up"] == "zoom_out"
    assert DEFAULT_BUTTON_ACTIONS["dpad_down"] == "zoom_in"
    assert set(DEFAULT_BUTTON_ACTIONS).issubset(set(BUTTONS))


def test_the_default_inversion_is_the_f710_setup():
    """The defaults 16ccc2b6 tuned on a Logitech F710: the left stick and
    the right trigger read inverted, the left trigger not."""
    assert set(DEFAULT_INVERSION) == set(AXES)
    inverted = {axis for axis, value in DEFAULT_INVERSION.items() if value}
    assert inverted == {"left_x", "left_y", "right_trigger"}


def test_a_stick_at_rest_moves_nothing():
    cam, moved = _push(GamepadSample(left_x=0.05, right_y=-0.08))
    assert not moved
    assert cam.distance == pytest.approx(20.0)


def test_disabled_moves_nothing():
    cam, moved = _push(GamepadSample(left_x=1.0), enabled=False)
    assert not moved


def test_a_zero_dt_moves_nothing():
    cam, moved = _push(GamepadSample(left_x=1.0), dt=0.0)
    assert not moved


def test_left_stick_right_swings_the_model_right():
    base = _cam()
    near = QVector3D(base.eye().x(), base.eye().y(), 0.0).normalized() * 3
    x0, _ = _on_screen(base, near)
    cam, moved = _push(GamepadSample(left_x=1.0), axis_inversion={})
    x1, _ = _on_screen(cam, near)
    assert moved and x1 > x0 + 0.01


def test_left_stick_up_lifts_the_eye_over_the_model():
    p0 = _cam().pitch
    cam, _ = _push(GamepadSample(left_y=1.0), axis_inversion={})
    assert cam.pitch > p0


def test_orbit_with_a_pivot_keeps_the_pivot_on_screen():
    cam = _cam()
    pivot = QVector3D(2.0, -1.0, 0.5)
    x0, y0 = _on_screen(cam, pivot)
    cam, moved = _push(GamepadSample(left_x=1.0, left_y=0.5), cam=cam,
                       pivot=pivot)
    x1, y1 = _on_screen(cam, pivot)
    assert moved
    assert x1 == pytest.approx(x0, abs=1e-4)
    assert y1 == pytest.approx(y0, abs=1e-4)


def test_zoom_with_a_pivot_keeps_the_pivot_on_screen():
    cam = _cam()
    pivot = QVector3D(2.0, -1.0, 0.5)
    x0, y0 = _on_screen(cam, pivot)
    d0 = cam.distance
    cam, moved = _push(GamepadSample(right_trigger=1.0), cam=cam,
                       pivot=pivot, axis_inversion={})
    x1, y1 = _on_screen(cam, pivot)
    assert moved and cam.distance < d0
    assert x1 == pytest.approx(x0, abs=1e-4)
    assert y1 == pytest.approx(y0, abs=1e-4)


def test_pan_with_a_pivot_uses_its_depth():
    # One pixel is worth less at a near pivot than at the orbit target, so
    # the same stick moves the model less -- the drag is anchored there.
    near = _cam()
    pivot = near.eye() + near.forward() * 2.0
    target0 = QVector3D(near.target)
    _push(GamepadSample(right_x=1.0), cam=near, pivot=pivot)
    moved_near = (near.target - target0).length()

    far = _cam()
    target0 = QVector3D(far.target)
    _push(GamepadSample(right_x=1.0), cam=far)
    moved_far = (far.target - target0).length()
    assert 0.0 < moved_near < moved_far


def test_button_orbit_and_zoom_steps_use_the_pivot_too():
    cam = _cam()
    pivot = QVector3D(2.0, -1.0, 0.5)
    x0, y0 = _on_screen(cam, pivot)
    assert apply_button_step(cam, "turn_right", 600, pivot=pivot)
    x1, y1 = _on_screen(cam, pivot)
    assert x1 == pytest.approx(x0, abs=1e-4)
    assert y1 == pytest.approx(y0, abs=1e-4)
    assert apply_button_step(cam, "zoom_in", 600, pivot=pivot)
    x2, y2 = _on_screen(cam, pivot)
    assert x2 == pytest.approx(x0, abs=1e-4)
    assert y2 == pytest.approx(y0, abs=1e-4)


def test_the_pivot_is_the_last_object_the_user_selected():
    from core.scene import Scene

    scene = Scene()
    first = scene.add_edge(QVector3D(0.0, 0.0, 0.0),
                           QVector3D(2.0, 0.0, 0.0))
    second = scene.add_edge(QVector3D(10.0, 4.0, 2.0),
                            QVector3D(12.0, 6.0, 4.0))
    scene.select([first])
    assert scene.last_selected is first
    scene.select([second], mode="add")
    assert scene.last_selected is second
    lo, hi = scene.entity_bounds(second)
    assert (lo + hi) * 0.5 == QVector3D(11.0, 5.0, 3.0)
    # Taking it out leaves the one still selected as the reference.
    scene.select([second], mode="remove")
    assert scene.last_selected is first
    scene.clear_selection()
    assert scene.last_selected is None


def test_navigation_pivot_prefers_the_last_selection():
    from views.viewport import Viewport

    vp = Viewport(None)
    first = vp.scene.mesh.add_face([QVector3D(0, 0, 0), QVector3D(2, 0, 0),
                                    QVector3D(2, 2, 0), QVector3D(0, 2, 0)])
    second = vp.scene.mesh.add_face([QVector3D(10, 0, 0), QVector3D(14, 0, 0),
                                     QVector3D(14, 2, 0),
                                     QVector3D(10, 2, 0)])
    vp.scene.select([first])
    assert vp.navigation_pivot() == QVector3D(1, 1, 0)
    vp.scene.select([second], mode="add")
    assert vp.navigation_pivot() == QVector3D(12, 1, 0)


def test_navigation_pivot_falls_back_to_the_cursor_with_no_selection():
    from views.viewport import Viewport

    vp = Viewport(None)
    vp._cursor_in_viewport = lambda: QPointF(123.0, 45.0)
    vp._model_point_at = lambda x, y: QVector3D(3, 4, 5)
    assert vp.navigation_pivot() == QVector3D(3, 4, 5)


def test_right_stick_right_carries_the_model_right():
    x0, y0 = _on_screen(_cam())
    cam, moved = _push(GamepadSample(right_x=1.0))
    x1, y1 = _on_screen(cam)
    assert moved and x1 > x0 + 0.01 and y1 == pytest.approx(y0, abs=1e-6)


def test_right_stick_up_lifts_the_model():
    x0, y0 = _on_screen(_cam())
    cam, _ = _push(GamepadSample(right_y=1.0))
    x1, y1 = _on_screen(cam)
    assert y1 > y0 + 0.01


def test_right_trigger_zooms_in_and_left_trigger_zooms_out():
    # The sign convention, with the inversions the user can set: RT adds,
    # LT is turned negative to pull out.
    inverted = {"left_trigger": True}
    d0 = _cam().distance
    cam, _ = _push(GamepadSample(right_trigger=1.0),
                   axis_inversion=inverted)
    assert cam.distance < d0
    cam, _ = _push(GamepadSample(left_trigger=1.0),
                   axis_inversion=inverted)
    assert cam.distance > d0


def test_triggers_add_up_as_one_zoom_axis():
    mv = mapped_movements(GamepadSample(left_trigger=1.0,
                                        right_trigger=1.0),
                          GamepadSettings())
    assert mv["zoom"] == pytest.approx(0.0)


def test_a_stall_cannot_become_one_huge_jump():
    cam, moved = _push(GamepadSample(left_x=1.0), dt=30.0)
    assert moved
    assert cam.is_finite()
    assert 0.0 < cam.distance < 10000.0


def test_each_axis_has_its_own_speed():
    slow = GamepadSettings(axis_sensitivity={**{
        axis: 1.0 for axis in
        ("left_x", "left_y", "right_x", "right_y",
         "left_trigger", "right_trigger")}, "right_x": 0.25})
    base = _cam()
    fast = _cam()
    apply_gamepad(base, GamepadSample(right_x=1.0), 0.1, 600,
                  GamepadSettings())
    apply_gamepad(fast, GamepadSample(right_x=1.0), 0.1, 600, slow)
    assert (fast.target - base.target).length() <         (base.target - _cam().target).length()


def test_a_custom_mapping_can_turn_a_stick_into_zoom():
    st = GamepadSettings(axis_inversion={})
    st.axis_mapping["left_y"] = "zoom"
    cam = _cam()
    d0 = cam.distance
    assert apply_gamepad(cam, GamepadSample(left_y=1.0), 0.05, 600, st)
    assert cam.distance < d0


def test_xinput_report_normalises_axes_and_names_buttons():
    # A pressed, B released, left shoulder held, left trigger half, right
    # trigger full, both sticks at their extremes.
    sample, held = read_xinput(
        0x1000 | 0x0100, 128, 255, 32767, -32768, -32767, 16384)
    assert sample.left_x == pytest.approx(1.0)
    assert sample.left_y == pytest.approx(-1.0)
    assert sample.right_x == pytest.approx(-1.0)
    assert sample.right_y == pytest.approx(0.5, abs=1e-3)
    assert sample.left_trigger == pytest.approx(128 / 255.0)
    assert sample.right_trigger == pytest.approx(1.0)
    assert held["a"] and held["lb"]
    assert not held["b"] and not held["dpad_up"]


def test_xinput_reads_the_dpad():
    # 0x0001/2/4/8 are up/down/left/right in XInput's wButtons.
    _, held = read_xinput(0x0001 | 0x0002 | 0x0004 | 0x0008, 0, 0,
                          0, 0, 0, 0)
    assert all(held[name] for name in
               ("dpad_up", "dpad_down", "dpad_left", "dpad_right"))


def test_xinput_report_is_idle_at_rest():
    sample, held = read_xinput(0, 0, 0, 0, 0, 0, 0)
    assert sample.is_idle()
    assert not any(held.values())

def test_the_preferences_label_tracks_connect_and_disconnect():
    from types import SimpleNamespace

    import shiboken6

    from views.gamepad_input import GamepadInput
    from views.preferences_dialog import _GamepadStatusLabel

    device = GamepadInput()
    label = _GamepadStatusLabel(device)
    disconnected = label.text()
    device._backend = SimpleNamespace(name="xinput")
    device.status_changed.emit()
    assert "XInput" in label.text()
    device._backend = None
    device.status_changed.emit()
    assert label.text() == disconnected
    shiboken6.delete(label)

def test_the_dpad_pans_instead_of_orbiting_like_the_left_stick():
    base = _cam()
    x0, y0 = _on_screen(base)
    cam = _cam()
    assert apply_button_step(cam, "pan_right", 600)
    x1, y1 = _on_screen(cam)
    assert x1 > x0 + 0.01 and y1 == pytest.approx(y0, abs=1e-6)
    # The pose angles are untouched: this is not the left stick's orbit.
    assert cam.yaw == pytest.approx(base.yaw)
    assert cam.pitch == pytest.approx(base.pitch)


def test_pan_up_moves_the_model_up():
    cam = _cam()
    _, y0 = _on_screen(cam)
    assert apply_button_step(cam, "pan_up", 600)
    _, y1 = _on_screen(cam)
    assert y1 > y0 + 0.01


def test_the_zoom_and_orbit_steps_still_work():
    cam = _cam()
    d0 = cam.distance
    assert apply_button_step(cam, "zoom_in", 600)
    assert cam.distance < d0
    assert apply_button_step(cam, "zoom_out", 600)
    assert cam.distance == pytest.approx(d0)

    pitch0 = cam.pitch
    assert apply_button_step(cam, "tilt_up", 600)
    assert cam.pitch > pitch0
    yaw0 = cam.yaw
    assert apply_button_step(cam, "turn_left", 600)
    assert cam.yaw > yaw0           # +yaw turns the eye anticlockwise


def test_an_unknown_step_does_nothing():
    cam = _cam()
    assert apply_button_step(cam, "top", 600) is False
    assert "pan_left" in STEP_ACTIONS


def test_the_backend_choice_is_validated_and_selects_its_driver():
    from views.gamepad_input import (LinuxJoystickBackend, SdlBackend,
                                     XInputBackend, _backends_for,
                                     _read_backend)

    assert GamepadSettings().backend == "auto"
    assert _read_backend("SDL") == "sdl"
    assert _read_backend("nonsense") == "auto"
    assert _backends_for("win32", "auto") == [SdlBackend, XInputBackend]
    assert _backends_for("win32", "xinput") == [XInputBackend]
    assert _backends_for("win32", "sdl") == [SdlBackend]
    # Linux reads the kernel's device first: pygame is in no package.
    assert _backends_for("linux", "auto") == [LinuxJoystickBackend,
                                              SdlBackend]
    assert _backends_for("darwin", "xinput") == [XInputBackend]

def test_orbit_z_rolls_the_picture_without_moving_the_eye():
    # Roll is the third orbit: the picture turns about the line of sight.
    # The pose angles (where the eye sits) stay put, unlike orbit X and Y.
    base = _cam()
    sample = GamepadSample(right_x=1.0)
    cam, moved = _push(sample, axis_mapping={"right_x": "orbit_z"})
    assert moved
    assert cam.roll_deg != pytest.approx(base.roll_deg)
    assert cam.yaw == pytest.approx(base.yaw)
    assert cam.pitch == pytest.approx(base.pitch)
    assert cam.distance == pytest.approx(base.distance)


def test_orbit_z_follows_its_inversion_and_sign():
    a, _ = _push(GamepadSample(right_x=1.0),
                 axis_mapping={"right_x": "orbit_z"})
    b, _ = _push(GamepadSample(right_x=1.0),
                 axis_mapping={"right_x": "orbit_z"},
                 axis_inversion={"right_x": True})
    assert a.roll_deg == pytest.approx(-b.roll_deg)


def test_orbit_z_with_a_pivot_rolls_about_it_and_keeps_it_on_screen():
    # The third orbit uses the pivot like the other two: the picture turns
    # about the anchor point, which must keep the same pixel.
    cam = _cam()
    pivot = QVector3D(2.0, -1.0, 0.5)
    x0, y0 = _on_screen(cam, pivot)
    yaw, pitch, distance = cam.yaw, cam.pitch, cam.distance
    cam, moved = _push(GamepadSample(right_x=1.0), cam=cam, pivot=pivot,
                       axis_mapping={"right_x": "orbit_z"})
    x1, y1 = _on_screen(cam, pivot)
    assert moved and cam.roll_deg != pytest.approx(0.0)
    assert x1 == pytest.approx(x0, abs=1e-4)
    assert y1 == pytest.approx(y0, abs=1e-4)
    # A roll turns the picture, not the eye: the pose stays put.
    assert (cam.yaw, cam.pitch, cam.distance) == (
        pytest.approx(yaw), pytest.approx(pitch), pytest.approx(distance))


def test_the_roll_buttons_turn_the_view_in_steps():
    cam = _cam()
    yaw, pitch = cam.yaw, cam.pitch
    assert apply_button_step(cam, "roll_right", 600)
    assert cam.roll_deg == pytest.approx(15.0)
    assert apply_button_step(cam, "roll_left", 600)
    assert cam.roll_deg == pytest.approx(0.0)
    # A roll turns the picture, not the eye: the pose angles are untouched.
    assert (cam.yaw, cam.pitch) == (pytest.approx(yaw), pytest.approx(pitch))


def test_the_roll_button_steps_use_the_pivot_too():
    cam = _cam()
    pivot = QVector3D(2.0, -1.0, 0.5)
    x0, y0 = _on_screen(cam, pivot)
    assert apply_button_step(cam, "roll_right", 600, pivot=pivot)
    x1, y1 = _on_screen(cam, pivot)
    assert cam.roll_deg == pytest.approx(15.0)
    assert x1 == pytest.approx(x0, abs=1e-4)
    assert y1 == pytest.approx(y0, abs=1e-4)


def test_every_action_has_one_preferences_label():
    from views.preferences_dialog import (PAD_AXIS_LABELS,
                                          PAD_BUTTON_ACTION_LABELS)
    # The dialog zips the action tuples with these labels; a mismatch would
    # silently drop a choice, so keep the counts equal.
    assert "orbit_z" in AXIS_ACTIONS
    assert "roll_left" in BUTTON_ACTIONS and "roll_right" in BUTTON_ACTIONS
    assert len(PAD_AXIS_LABELS) == len(AXIS_ACTIONS)
    assert len(PAD_BUTTON_ACTION_LABELS) == len(BUTTON_ACTIONS)
