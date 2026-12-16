# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Gamepad navigation — the device-free half.

A gamepad has two sticks and two analog triggers; this module turns one
reading of them into a camera move, exactly as :mod:`core.ndof` does for a
SpaceMouse. The drivers that deliver the readings live in
``views/gamepad_input.py`` (XInput on Windows, SDL2 through pygame
elsewhere or for DirectInput mode).

The default mapping follows the same «you hold the model» convention as the
3D mouse, so both devices feel alike:

* left stick right/left   → the model swings right/left (orbit);
* left stick up/down      → the eye rises/falls over the model (orbit);
* right stick right/left  → the model slides right/left (pan);
* right stick up/down     → the model slides up/down (pan);
* RT                      → zoom in; LT → zoom out;
* D-pad                   → pan steps (move the model), repeated while
  it is held — a fine nudge beside the sticks.

Every axis and every button is configurable (Preferences ▸ Gamepad), and the
whole map is stored in QSettings by :mod:`views.gamepad_input`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from core.ndof import shape

#: Which driver reads the pad (Preferences ▸ Gamepad):
#: ``auto`` prefers the platform's native path (XInput on Windows), ``xinput``
#: and ``sdl`` force one.
BACKENDS = ("auto", "xinput", "sdl", "linux")

#: The physical analog axes, in the order the settings table shows them.
AXES = ("left_x", "left_y", "right_x", "right_y",
        "left_trigger", "right_trigger")

#: What an axis may drive. The same vocabulary as the 3D mouse, plus the
#: two triggers sharing ``zoom`` (one pushes, the other pulls).
AXIS_ACTIONS = ("orbit_x", "orbit_y", "pan_x", "pan_y", "zoom", "orbit_z",
                "disabled")

#: The default: sticks move the view, triggers zoom.
DEFAULT_MAPPING = {
    "left_x": "orbit_x",
    "left_y": "orbit_y",
    "right_x": "pan_x",
    "right_y": "pan_y",
    # LT pulls out of the screen, RT pushes into it; the inversion below
    # turns the left trigger's 0…1 into 0…-1 so the two add up as one axis.
    "left_trigger": "zoom",
    "right_trigger": "zoom",
}
DEFAULT_INVERSION = {axis: axis in ("right_trigger", "left_x", "left_y")
                     for axis in AXES}

#: The buttons every pad in the settings table can be mapped from, in the
#: canonical order the backends normalise to (SDL's game-controller order).
BUTTONS = ("dpad_up", "dpad_down", "dpad_left", "dpad_right",
           "a", "b", "x", "y", "lb", "rb", "back", "start",
           "left_stick", "right_stick")

#: What a button may do. The camera actions are carried out by the window
#: (``views/main_window.py``), which knows the standard views and Zoom
#: Extents; this module only says which name means what.
BUTTON_ACTIONS = ("none", "fit", "top", "bottom", "front", "back", "left",
                  "right", "iso", "projection", "two_point", "zoom_in",
                  "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down",
                  "turn_left", "turn_right", "tilt_up", "tilt_down",
                  "roll_left", "roll_right")

#: A useful default: A frames the model, B swaps perspective, X and Y give
#: the two views a modeller reaches for, LB and RB the other two. The D-pad
#: nudges the model in steps (held, it repeats in the window), so it does
#: what the sticks do NOT: it is the fine placement beside them.
DEFAULT_BUTTON_ACTIONS = {
    "a": "fit",
    "b": "projection",
    "x": "top",
    "y": "iso",
    "lb": "front",
    "rb": "right",
    "dpad_left": "roll_right",
    "dpad_right": "roll_left",
    "dpad_up": "zoom_out",
    "dpad_down": "zoom_in",
}

#: Full-deflection speeds, at sensitivity 1 — the 3D mouse's own, so a stick
#: and a cap move the camera at the same pace.
ORBIT_RAD_PER_S = 2.0          # about 115°/s
PAN_VIEWS_PER_S = 1.0          # one viewport height per second
ZOOM_STEPS_PER_S = 8.0         # eight wheel notches per second

#: Readings older than this (a pad that stopped reporting, a machine that
#: stalled) move the camera as if only this much time had passed.
MAX_DT = 0.1


def default_axis_mapping():
    return DEFAULT_MAPPING.copy()


def default_axis_inversion():
    return DEFAULT_INVERSION.copy()


def default_axis_sensitivity():
    return {axis: 1.0 for axis in AXES}


def default_button_actions():
    return DEFAULT_BUTTON_ACTIONS.copy()


@dataclass
class GamepadSample:
    """One reading of the pad, in the user's frame.

    ``left_x``, ``left_y``, ``right_x`` and ``right_y`` run in
    [−1, 1] with right and up positive; both triggers run 0…1 at rest…full.
    """

    left_x: float = 0.0
    left_y: float = 0.0
    right_x: float = 0.0
    right_y: float = 0.0
    left_trigger: float = 0.0
    right_trigger: float = 0.0

    def is_idle(self) -> bool:
        return not any((self.left_x, self.left_y, self.right_x,
                        self.right_y, self.left_trigger, self.right_trigger))


#: One press of a step button (Preferences ▸ Gamepad): a pan press slides the
#: model by this much of the viewport height, an orbit press turns or tilts
#: 15° (a comfortable mouse drag) and a zoom press is three wheel notches.
#: They are the defaults the page starts from; every user can change them.
DEFAULT_PAN_STEP = 0.05
DEFAULT_ORBIT_STEP_DEG = 15.0
DEFAULT_ZOOM_STEP = 3.0


@dataclass
class GamepadSettings:
    """What the Gamepad page of the preferences holds."""

    enabled: bool = True
    backend: str = "auto"          # auto / xinput / sdl
    sensitivity: float = 1.0       # 0.25 … 4
    deadzone: float = 0.12         # sticks do not rest at zero
    pan_step: float = DEFAULT_PAN_STEP          # share of the view height
    orbit_step_deg: float = DEFAULT_ORBIT_STEP_DEG   # degrees per press
    zoom_step: float = DEFAULT_ZOOM_STEP        # wheel notches per press
    axis_mapping: dict = field(default_factory=default_axis_mapping)
    axis_inversion: dict = field(default_factory=default_axis_inversion)
    axis_sensitivity: dict = field(default_factory=default_axis_sensitivity)
    button_actions: dict = field(default_factory=default_button_actions)


#: Button actions that move the camera one step per press — the window
#: repeats them while the button is held.
STEP_ACTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up",
                "pan_down", "turn_left", "turn_right", "tilt_up",
                "tilt_down", "roll_left", "roll_right")


def _pivot_ok(pivot) -> bool:
    """Whether *pivot* is a world point a camera move can be anchored on."""
    if pivot is None:
        return False
    try:
        return all(math.isfinite(c) for c in (pivot.x(), pivot.y(), pivot.z()))
    except (AttributeError, TypeError, ValueError):
        return False


def _pan_with_pivot(camera, dx: float, dy: float, viewport_h: int, pivot):
    """Pan at the pivot's depth, so one pixel moves the model by what it
    measures there -- the same point the orbit turns about."""
    depth = None
    depth_of = getattr(camera, "depth_of", None)
    if _pivot_ok(pivot) and callable(depth_of):
        depth = depth_of(pivot)
    camera.pan(dx, dy, viewport_h, depth=depth)


def _zoom_with_pivot(camera, steps: float, pivot) -> None:
    """Zoom keeping the pivot fixed on screen (as a wheel over it would)."""
    zoom_to = getattr(camera, "zoom_to", None)
    if _pivot_ok(pivot) and callable(zoom_to):
        zoom_to(steps, pivot)
    else:
        camera.zoom(steps)


def _orbit_with_pivot(camera, dx: float, dy: float, viewport_h: int,
                      pivot) -> None:
    """Turn the whole camera about the pivot, keeping it on screen."""
    orbit_about = getattr(camera, "orbit_about", None)
    if _pivot_ok(pivot) and callable(orbit_about):
        orbit_about(pivot, dx, dy, viewport_h)
    else:
        camera.orbit(dx, dy, viewport_h)

def _roll_with_pivot(camera, angle_rad: float, viewport_h: int, pivot) -> None:
    """Roll the picture about the pivot, keeping it on screen."""
    roll_with_ref = getattr(camera, "roll_with_ref", None)
    if _pivot_ok(pivot) and callable(roll_with_ref):
        roll_with_ref(angle_rad, pivot)
    else:
        roll = getattr(camera, "roll", None)
        if roll is not None:
            roll(angle_rad)

def apply_button_step(camera, action: str, viewport_h: int,
                      pivot=None, settings: GamepadSettings | None = None) -> bool:
    """Carry out one step action on *camera*; True when it moved.

    The window calls this for a button press (and again on every repeat
    while it is held), so the step sizes have one home and can be checked
    without a window. *settings* carries them (Preferences ▸ Gamepad);
    without it the defaults apply. *pivot*, when given, is the world point
    the navigation is anchored on (last selection or the cursor, see
    Viewport.navigation_pivot): orbit and roll steps turn about it, pan
    steps take their scale from its depth and zoom steps keep it under the
    same pixel, so the buttons and the sticks share one point of reference.
    """
    if action not in STEP_ACTIONS:
        return False
    st = settings or GamepadSettings()
    h = max(int(viewport_h), 1)
    if action == "zoom_in":
        _zoom_with_pivot(camera, st.zoom_step, pivot)
        return True
    if action == "zoom_out":
        _zoom_with_pivot(camera, -st.zoom_step, pivot)
        return True
    if action in ("pan_left", "pan_right", "pan_up", "pan_down"):
        step = h * st.pan_step
        dx = -step if action == "pan_left" else step if action == "pan_right" \
            else 0.0
        # camera.pan grabs the model: +dy carries it DOWN, so "up" is −dy.
        dy = -step if action == "pan_up" else step if action == "pan_down" \
            else 0.0
        _pan_with_pivot(camera, dx, dy, h, pivot)
        return True
    # Orbit steps: camera.orbit takes pixels at π radians per view height.
    step = h * math.radians(st.orbit_step_deg) / math.pi
    if action == "turn_left":
        _orbit_with_pivot(camera, -step, 0.0, h, pivot)
    elif action == "turn_right":
        _orbit_with_pivot(camera, step, 0.0, h, pivot)
    elif action == "tilt_up":
        _orbit_with_pivot(camera, 0.0, step, h, pivot)
    elif action == "tilt_down":
        _orbit_with_pivot(camera, 0.0, -step, h, pivot)
    elif action in ("roll_left", "roll_right"):
        sign = 1.0 if action == "roll_right" else -1.0
        _roll_with_pivot(camera, sign * math.radians(st.orbit_step_deg), h,
                         pivot)
    return True


def mapped_movements(sample: GamepadSample,
                     settings: GamepadSettings) -> dict:
    """Six camera actions from six physical axes; duplicates add up.

    Each axis goes through the dead zone and the fine-control curve
    (:func:`core.ndof.shape`), then its own inversion and speed, so a user
    can make one stick gentler without touching the other.
    """
    outputs = {action: 0.0 for action in AXIS_ACTIONS if action != "disabled"}
    for axis in AXES:
        action = settings.axis_mapping.get(axis,
                                           DEFAULT_MAPPING.get(axis, "disabled"))
        if action not in outputs:
            continue
        value = shape(getattr(sample, axis, 0.0), settings.deadzone)
        if settings.axis_inversion.get(axis, False):
            value = -value
        value *= settings.axis_sensitivity.get(axis, 1.0)
        outputs[action] += value
    return {key: max(-1.0, min(1.0, value))
            for key, value in outputs.items()}


def shaped(sample: GamepadSample, settings: GamepadSettings) -> GamepadSample:
    """``sample`` through the dead zone and the fine-control curve, each
    axis as it is (no mapping, no inversion): what a walk or a game reads.
    Stick up and right stay positive."""
    from core.ndof import shape
    dz = settings.deadzone
    k = settings.sensitivity
    return GamepadSample(**{axis: max(-1.0, min(1.0, shape(getattr(sample, axis, 0.0), dz) * k))
                            for axis in AXES})


def apply_gamepad(camera, sample: GamepadSample, dt: float, viewport_h: int,
                  settings: GamepadSettings | None = None, pivot=None) -> bool:
    """Move *camera* (an :class:`core.camera.OrbitCamera`) by one reading
    held for *dt* seconds. Returns True when the camera changed.

    Signs are the 3D mouse's, checked against the model's place on screen:
    a stick pushed right carries the model right, one pushed up lifts the
    eye over it, and the right trigger closes in.

    *pivot*, when given, is the world point every navigation move is
    anchored on -- the last selected object, or the point under the mouse
    (Viewport.navigation_pivot()). Orbit and roll turn the whole camera
    about it and zoom keeps it fixed on screen; pan keeps the model's scale
    at its depth. Without it the moves turn about the camera target, as
    before.
    """
    st = settings or GamepadSettings()
    if not st.enabled or not isinstance(sample, GamepadSample):
        return False
    dt = max(0.0, min(float(dt), MAX_DT))
    if dt <= 0.0:
        return False
    k = st.sensitivity * dt
    h = max(int(viewport_h), 1)
    movements = mapped_movements(sample, st)
    right, up = movements["pan_x"], movements["pan_y"]
    zoom = movements["zoom"]
    orbit_x, orbit_y = movements["orbit_x"], movements["orbit_y"]
    orbit_z = movements["orbit_z"]
    moved = False
    if right or up:
        # camera.pan GRABS the model: +dx carries it right and +dy (screen
        # down) carries it down — so a stick pushed up is −dy.
        px = PAN_VIEWS_PER_S * h * k
        _pan_with_pivot(camera, right * px, -up * px, h, pivot)
        moved = True
    if zoom:
        # Zoom: positive steps come closer, negative back away. With a
        # pivot, the point under it stays where it is on screen.
        _zoom_with_pivot(camera, zoom * ZOOM_STEPS_PER_S * k, pivot)
        moved = True
    if orbit_x or orbit_y:
        # camera.orbit takes pixels at π radians per viewport height and,
        # like a drag, grabs the model: +dx swings it right, +dy tips its
        # top toward you (the eye rises over it). With a pivot, the whole
        # camera turns rigidly about it.
        px = ORBIT_RAD_PER_S * k * h / math.pi
        _orbit_with_pivot(camera, orbit_x * px, orbit_y * px, h, pivot)
        moved = True
    if orbit_z:
        # Orbit Z rolls the picture about the sight line (the 3D mouse's
        # «Roll», Camera ▸ Camera Settings ▸ Roll), as an angle in radians.
        # With a pivot it rolls about that point, keeping it on screen.
        _roll_with_pivot(camera, orbit_z * ORBIT_RAD_PER_S * k, h, pivot)
        moved = True
    return moved
