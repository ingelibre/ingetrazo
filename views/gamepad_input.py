# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Gamepad input — the drivers that feed :mod:`core.gamepad`.

On Linux the kernel's joystick device (``/dev/input/js*``) is read
directly, with nothing to install. SDL2 through pygame is the default path
elsewhere (and the only one on macOS): it also reads the F710's **D** (DirectInput) mode.
On Windows, XInput — the driver the system already ships — is the fallback
that needs no dependency at all:

* **Windows / Linux / macOS — SDL2 (pygame).** Imported only if it is
  installed. The window is not shown (SDL's dummy video driver) because
  only the joystick subsystem is used. It is tried first, so the pad reads
  the same on every platform.
* **Windows — XInput.** ``xinput1_4.dll`` (or the 1.3 / 9.1.0 that older
  systems carry) is called with ctypes, one poll every 16 ms. Zero-cost and
  hot-pluggable: the state call reports «not connected» until the pad is
  there, so it is the fallback when pygame is missing.

Both backends normalise their readings into one :class:`GamepadSample` and
one set of canonical button names (:data:`core.gamepad.BUTTONS`), so the
mapping never cares which driver spoke.

:class:`GamepadInput` emits ``motion(sample, dt)`` and
``button(name, down)``; the mapping itself lives in :mod:`core.gamepad`.
"""
from __future__ import annotations

import atexit
import math
import os
import sys
import time

from PySide6.QtCore import QObject, QTimer, Signal

from core.gamepad import (AXES, AXIS_ACTIONS, BACKENDS, BUTTONS,
                          BUTTON_ACTIONS, DEFAULT_BUTTON_ACTIONS,
                          DEFAULT_INVERSION, DEFAULT_MAPPING,
                          DEFAULT_ORBIT_STEP_DEG, DEFAULT_PAN_STEP,
                          DEFAULT_ZOOM_STEP, GamepadSample, GamepadSettings)


# ---- Windows: XInput ---------------------------------------------------------

#: The buttons XInput reports, in the canonical order of
#: :data:`core.gamepad.BUTTONS`.
_XINPUT_BUTTONS = (
    ("a", 0x1000), ("b", 0x2000), ("x", 0x4000), ("y", 0x8000),
    ("lb", 0x0100), ("rb", 0x0200), ("back", 0x0020), ("start", 0x0010),
    ("left_stick", 0x0040), ("right_stick", 0x0080),
    ("dpad_up", 0x0001), ("dpad_down", 0x0002),
    ("dpad_left", 0x0004), ("dpad_right", 0x0008),
)


def _stick(value: float) -> float:
    return max(-1.0, min(1.0, float(value) / 32767.0))


def _trigger(value: float) -> float:
    return max(0.0, min(1.0, float(value) / 255.0))


def read_xinput(buttons: int, left_trigger: int, right_trigger: int,
                left_x: int, left_y: int, right_x: int,
                right_y: int) -> tuple[GamepadSample, dict]:
    """One XInput report as a sample and the canonical buttons held.

    Pure, so the signs and the button bits can be pinned without a pad
    (``tests/test_gamepad.py``). XInput's Y is already «up positive».
    """
    sample = GamepadSample(
        left_x=_stick(left_x),
        left_y=_stick(left_y),
        right_x=_stick(right_x),
        right_y=_stick(right_y),
        left_trigger=_trigger(left_trigger),
        right_trigger=_trigger(right_trigger),
    )
    held = {name: bool(int(buttons) & bit) for name, bit in _XINPUT_BUTTONS}
    return sample, held


class XInputBackend:
    name = "xinput"

    #: Tried in order; xinput1_4 is the one Windows 8 and later carry.
    _DLLS = ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll")

    def __init__(self, owner) -> None:
        self.owner = owner
        self._get_state = None
        self.slot = None
        self._buttons: dict = {}
        self._last = None

    def open(self) -> bool:
        if sys.platform != "win32":
            return False
        import ctypes

        class GAMEPAD(ctypes.Structure):
            _fields_ = [
                ("wButtons", ctypes.c_uint16),
                ("bLeftTrigger", ctypes.c_uint8),
                ("bRightTrigger", ctypes.c_uint8),
                ("sThumbLX", ctypes.c_int16),
                ("sThumbLY", ctypes.c_int16),
                ("sThumbRX", ctypes.c_int16),
                ("sThumbRY", ctypes.c_int16),
            ]

        class STATE(ctypes.Structure):
            _fields_ = [("dwPacketNumber", ctypes.c_uint32),
                        ("Gamepad", GAMEPAD)]

        self._state_type = STATE
        for dll in self._DLLS:
            try:
                lib = ctypes.WinDLL(dll)
                get_state = lib.XInputGetState
            except (OSError, AttributeError):
                continue
            get_state.argtypes = [ctypes.c_uint32,
                                  ctypes.POINTER(STATE)]
            get_state.restype = ctypes.c_uint32
            for slot in range(4):
                state = STATE()
                if get_state(slot, ctypes.byref(state)) == 0:
                    self._get_state = get_state
                    self.slot = slot
                    return True
        return False

    def _read(self, slot: int):
        import ctypes
        state = self._state_type()
        if self._get_state(slot, ctypes.byref(state)) != 0:
            return None
        return state

    def poll(self) -> None:
        state = self._read(self.slot) if self.slot is not None else None
        if state is None:                   # the pad went away
            self.owner.disconnected()
            return
        g = state.Gamepad
        sample, held = read_xinput(g.wButtons, g.bLeftTrigger,
                                   g.bRightTrigger, g.sThumbLX, g.sThumbLY,
                                   g.sThumbRX, g.sThumbRY)
        # XInput only bumps dwPacketNumber when something changes, but a
        # held stick must keep moving the camera: the sample goes out every
        # poll and the buttons only on their edges.
        for name in BUTTONS:
            was = self._buttons.get(name, False)
            now = held.get(name, False)
            if now != was:
                self.owner._emit_button(name, now)
        self._buttons = held
        self._last = sample
        self.owner._emit_raw((sample.left_x, sample.left_y,
                              sample.right_x, sample.right_y,
                              sample.left_trigger, sample.right_trigger))
        self.owner._emit_motion(sample)

    def close(self) -> None:
        self._get_state = None
        self.slot = None


# ---- Linux: the kernel's joystick device -------------------------------------

#: evdev codes (linux/input-event-codes.h) the joystick device reports
#: each axis and button by.
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05
ABS_GAS, ABS_BRAKE, ABS_HAT0X, ABS_HAT0Y = 0x09, 0x0a, 0x10, 0x11
BTN_TL2, BTN_TR2 = 0x138, 0x139
_JS_BUTTONS = {
    0x130: "a", 0x131: "b", 0x133: "x", 0x134: "y",
    0x136: "lb", 0x137: "rb", 0x13a: "back", 0x13b: "start",
    0x13d: "left_stick", 0x13e: "right_stick",
    0x220: "dpad_up", 0x221: "dpad_down", 0x222: "dpad_left",
    0x223: "dpad_right",
}
#: A pad the kernel does not know as a gamepad reports plain joystick
#: buttons (0x120…): read in the usual order of such pads.
_JS_PLAIN = ("a", "b", "x", "y", "lb", "rb", "lt", "rt", "back", "start",
             "left_stick", "right_stick")

# ioctl numbers of linux/joystick.h (_IOR('j', nr, size)).
_JSIOCGAXES = 0x80016a11
_JSIOCGBUTTONS = 0x80016a12
_JSIOCGAXMAP = 0x80406a32               # __u8[ABS_CNT = 64]
_JSIOCGBTNMAP = 0x84006a34              # __u16[KEY_MAX - BTN_MISC + 1 = 512]


def is_pad(axmap, btnmap) -> bool:
    """Whether a joystick device is a pad, by its evdev codes: a stick and
    four buttons of a gamepad or a joystick, none of a mouse or a stylus.
    The kernel makes one of a virtual machine's mouse too (two absolute axes,
    left, right, middle…): taken for a pad, its pointer turned the view."""
    ours = sum(0x120 <= b <= 0x13f for b in btnmap)
    pointer = any(0x110 <= b <= 0x11f or 0x140 <= b <= 0x14f for b in btnmap)
    return len(axmap) >= 2 and ours >= 4 and not pointer


def _jsioc_name(length: int) -> int:
    return 0x80006a13 | (length << 16)


def read_joydev(axmap, btnmap, axes, buttons) -> tuple[GamepadSample, dict]:
    """The joystick device's state as a sample and the buttons held.

    ``axmap`` / ``btnmap`` name each axis and button by its evdev code
    (what the kernel says it is), ``axes`` / ``buttons`` hold the values
    (−32767…32767, 0/1). Pure, so every layout can be pinned without a
    pad (``tests/test_gamepad_linux.py``). Two layouts are told apart:

    * a pad driven as an XInput pad has its right stick on RX/RY and the
      triggers on Z/RZ (resting at −32767);
    * a DirectInput / HID pad has its right stick on Z/RZ, and its
      triggers on GAS/BRAKE or as buttons.
    """
    val = {}
    for i, code in enumerate(axmap):
        if i < len(axes):
            val.setdefault(code, axes[i])

    def stick(code) -> float:
        return max(-1.0, min(1.0, val.get(code, 0) / 32767.0))

    def pedal(code) -> float:
        return max(0.0, min(1.0, (val[code] + 32767) / 65534.0))

    held: dict = {}
    for i, code in enumerate(btnmap):
        if i >= len(buttons):
            break
        name = _JS_BUTTONS.get(code)
        if name is None and 0x120 <= code < 0x130:
            k = code - 0x120
            name = _JS_PLAIN[k] if k < len(_JS_PLAIN) else None
        elif code == BTN_TL2:
            name = "lt"
        elif code == BTN_TR2:
            name = "rt"
        if name is not None:
            held[name] = held.get(name, False) or bool(buttons[i])

    if ABS_RX in val and ABS_RY in val:
        right_x, right_y = stick(ABS_RX), -stick(ABS_RY)
        lt = pedal(ABS_Z) if ABS_Z in val else None
        rt = pedal(ABS_RZ) if ABS_RZ in val else None
    else:
        right_x, right_y = stick(ABS_Z), -stick(ABS_RZ)
        lt = rt = None
    if lt is None:
        lt = pedal(ABS_BRAKE) if ABS_BRAKE in val else \
            (1.0 if held.get("lt") else 0.0)
    if rt is None:
        rt = pedal(ABS_GAS) if ABS_GAS in val else \
            (1.0 if held.get("rt") else 0.0)
    held.pop("lt", None)
    held.pop("rt", None)
    if ABS_HAT0X in val:
        hx, hy = val[ABS_HAT0X], val.get(ABS_HAT0Y, 0)
        held["dpad_left"] = held.get("dpad_left", False) or hx < 0
        held["dpad_right"] = held.get("dpad_right", False) or hx > 0
        held["dpad_up"] = held.get("dpad_up", False) or hy < 0
        held["dpad_down"] = held.get("dpad_down", False) or hy > 0
    sample = GamepadSample(left_x=stick(ABS_X), left_y=-stick(ABS_Y),
                           right_x=right_x, right_y=right_y,
                           left_trigger=lt, right_trigger=rt)
    return sample, held


class LinuxJoystickBackend:
    """``/dev/input/js*``, read straight from the kernel — no pygame, which
    no IngeTrazo package carries, so on Linux the pad was simply never
    seen (Marco's test, 13-12). The device is readable by the user at the
    seat; each event is 8 bytes (time, value, type, number), and the
    first ones after opening (type | 0x80) give the state as it stands."""

    name = "linux"
    PATTERN = "/dev/input/js*"

    def __init__(self, owner) -> None:
        self.owner = owner
        self.fd = None
        self.axmap: list = []
        self.btnmap: list = []
        self.axes: list = []
        self.buttons: list = []
        self._held: dict = {}

    @staticmethod
    def _ioctl_bytes(fd, request: int, size: int):
        import fcntl
        try:
            return fcntl.ioctl(fd, request, bytes(size))
        except OSError:
            return None

    def _describe(self, fd):
        """(name, axis codes, button codes) of an open device."""
        import struct
        raw = self._ioctl_bytes(fd, _JSIOCGAXES, 1)
        n_axes = raw[0] if raw else 0
        raw = self._ioctl_bytes(fd, _JSIOCGBUTTONS, 1)
        n_buttons = raw[0] if raw else 0
        raw = self._ioctl_bytes(fd, _jsioc_name(128), 128)
        name = raw.split(b"\0", 1)[0].decode("utf-8", "replace") if raw else ""
        raw = self._ioctl_bytes(fd, _JSIOCGAXMAP, 64)
        axmap = list(raw[:n_axes]) if raw else list(range(n_axes))
        raw = self._ioctl_bytes(fd, _JSIOCGBTNMAP, 1024)
        if raw:
            btnmap = list(struct.unpack(f"<{512}H", raw))[:n_buttons]
        else:
            btnmap = [0x130 + i for i in range(n_buttons)]
        return name, axmap, btnmap

    def open(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        import glob
        best = None
        for path in sorted(glob.glob(self.PATTERN)):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            name, axmap, btnmap = self._describe(fd)
            # A name that says so wins over a wheel or an accelerometer.
            score = (is_pad(axmap, btnmap),
                     any(w in name.lower() for w in
                         ("pad", "xbox", "controller", "joystick", "f710")))
            if best is None or score > best[0]:
                if best is not None:
                    os.close(best[1])
                best = (score, fd, axmap, btnmap)
            else:
                os.close(fd)
        if best is None or not best[0][0]:
            if best is not None:
                os.close(best[1])
            return False
        _score, self.fd, self.axmap, self.btnmap = best
        self.axes = [0] * len(self.axmap)
        self.buttons = [0] * len(self.btnmap)
        # Neutral triggers until the device's first events say otherwise.
        for i, code in enumerate(self.axmap):
            if code in (ABS_GAS, ABS_BRAKE) or (
                    code in (ABS_Z, ABS_RZ) and ABS_RX in self.axmap):
                self.axes[i] = -32767
        self._drain()
        return True

    def _drain(self) -> bool:
        """Every waiting event into the state; False once the device is
        gone (unplugged)."""
        import struct
        while True:
            try:
                data = os.read(self.fd, 8 * 64)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if not data:
                return True
            for off in range(0, len(data) - 7, 8):
                _t, value, kind, number = struct.unpack_from("<IhBB", data, off)
                kind &= ~0x80
                if kind == 0x01 and number < len(self.buttons):
                    self.buttons[number] = value
                elif kind == 0x02 and number < len(self.axes):
                    self.axes[number] = value

    def poll(self) -> None:
        if self.fd is None or not self._drain():
            self.owner.disconnected()
            return
        sample, held = read_joydev(self.axmap, self.btnmap, self.axes,
                                   self.buttons)
        self.owner._emit_raw((sample.left_x, sample.left_y,
                              sample.right_x, sample.right_y,
                              sample.left_trigger, sample.right_trigger))
        self.owner._emit_motion(sample)
        for name in BUTTONS:
            now = held.get(name, False)
            if now != self._held.get(name, False):
                self.owner._emit_button(name, now)
        self._held = held

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd = None
        self._held = {}


# ---- SDL2 (pygame) -----------------------------------------------------------

class SdlBackend:
    name = "sdl"

    def __init__(self, owner) -> None:
        self.owner = owner
        self.pygame = None
        self._controller = None
        self._controller_module = None
        self._joy = None
        self._buttons: dict = {}

    def open(self) -> bool:
        # The dummy video driver keeps SDL from opening a window next to
        # Qt's; only its joystick half is wanted. Set before the import so
        # SDL picks it up the first time.
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        try:
            import pygame
        except Exception:                   # not installed — optional
            return False
        self.pygame = pygame
        try:
            if not pygame.display.get_init():
                pygame.display.init()
        except Exception:                   # a display-less session
            pass
        try:
            if not pygame.joystick.get_init():
                pygame.joystick.init()
        except Exception:
            return False
        try:
            count = pygame.joystick.get_count()
        except Exception:
            return False
        if count <= 0:
            return False
        index = self._pick_index(pygame, count)
        if self._open_controller(pygame, index):
            return True
        return self._open_joystick(pygame, index)

    @staticmethod
    def _pick_index(pygame, count: int) -> int:
        """The first pad whose name reads like one, else the first pad."""
        try:
            for i in range(count):
                name = pygame.joystick.Joystick(i).get_name().lower()
                if any(word in name for word in
                       ("f710", "gamepad", "xbox", "controller", "joystick")):
                    return i
        except Exception:
            pass
        return 0

    def _open_controller(self, pygame, index: int) -> bool:
        """SDL's game-controller API: triggers 0…1 and the button layout
        every pad is mapped to, which is what a gamepad should be read
        with."""
        try:
            from pygame._sdl2 import controller
            # SDL's game-controller subsystem is not the joystick one:
            # Controller() refuses to open until this is called.
            controller.init()
            self._controller_module = controller
            c = controller.Controller(index)
        except Exception:
            if self._controller_module is not None:
                try:
                    self._controller_module.quit()
                except Exception:
                    pass
                self._controller_module = None
            return False
        required = ("CONTROLLER_AXIS_LEFTX", "CONTROLLER_AXIS_LEFTY",
                    "CONTROLLER_AXIS_RIGHTX", "CONTROLLER_AXIS_RIGHTY",
                    "CONTROLLER_AXIS_TRIGGERLEFT",
                    "CONTROLLER_AXIS_TRIGGERRIGHT",
                    "CONTROLLER_BUTTON_A", "CONTROLLER_BUTTON_B",
                    "CONTROLLER_BUTTON_X", "CONTROLLER_BUTTON_Y",
                    "CONTROLLER_BUTTON_LEFTSHOULDER",
                    "CONTROLLER_BUTTON_RIGHTSHOULDER",
                    "CONTROLLER_BUTTON_BACK", "CONTROLLER_BUTTON_START",
                    "CONTROLLER_BUTTON_LEFTSTICK",
                    "CONTROLLER_BUTTON_RIGHTSTICK",
                    "CONTROLLER_BUTTON_DPAD_UP",
                    "CONTROLLER_BUTTON_DPAD_DOWN",
                    "CONTROLLER_BUTTON_DPAD_LEFT",
                    "CONTROLLER_BUTTON_DPAD_RIGHT")
        if any(not hasattr(pygame, name) for name in required):
            return False
        self._controller = c
        self._button_codes = {
            "a": pygame.CONTROLLER_BUTTON_A,
            "b": pygame.CONTROLLER_BUTTON_B,
            "x": pygame.CONTROLLER_BUTTON_X,
            "y": pygame.CONTROLLER_BUTTON_Y,
            "lb": pygame.CONTROLLER_BUTTON_LEFTSHOULDER,
            "rb": pygame.CONTROLLER_BUTTON_RIGHTSHOULDER,
            "back": pygame.CONTROLLER_BUTTON_BACK,
            "start": pygame.CONTROLLER_BUTTON_START,
            "left_stick": pygame.CONTROLLER_BUTTON_LEFTSTICK,
            "right_stick": pygame.CONTROLLER_BUTTON_RIGHTSTICK,
            "dpad_up": pygame.CONTROLLER_BUTTON_DPAD_UP,
            "dpad_down": pygame.CONTROLLER_BUTTON_DPAD_DOWN,
            "dpad_left": pygame.CONTROLLER_BUTTON_DPAD_LEFT,
            "dpad_right": pygame.CONTROLLER_BUTTON_DPAD_RIGHT,
        }
        self._axis_codes = {
            "left_x": pygame.CONTROLLER_AXIS_LEFTX,
            "left_y": pygame.CONTROLLER_AXIS_LEFTY,
            "right_x": pygame.CONTROLLER_AXIS_RIGHTX,
            "right_y": pygame.CONTROLLER_AXIS_RIGHTY,
            "left_trigger": pygame.CONTROLLER_AXIS_TRIGGERLEFT,
            "right_trigger": pygame.CONTROLLER_AXIS_TRIGGERRIGHT,
        }
        return True

    def _open_joystick(self, pygame, index: int) -> bool:
        """Raw joystick axes/buttons — the fallback for a pad SDL has no
        game-controller mapping for."""
        try:
            joy = pygame.joystick.Joystick(index)
            joy.init()
        except Exception:
            return False
        self._joy = joy
        self._button_codes = None
        return True

    def _pump(self) -> None:
        try:
            self.pygame.event.pump()
        except Exception:
            pass

    def poll(self) -> None:
        self._pump()
        if self._controller is not None:
            sample, held = self._read_controller()
        elif self._joy is not None:
            sample, held = self._read_joystick()
        else:
            return
        if sample is None:
            self.owner.disconnected()
            return
        self.owner._emit_raw((sample.left_x, sample.left_y,
                              sample.right_x, sample.right_y,
                              sample.left_trigger, sample.right_trigger))
        self.owner._emit_motion(sample)
        for name in BUTTONS:
            now = held.get(name, False)
            if now != self._buttons.get(name, False):
                self.owner._emit_button(name, now)
        self._buttons = held

    def _read_controller(self):
        c = self._controller
        p = self.pygame
        ax = self._axis_codes
        try:
            sample = GamepadSample(
                left_x=float(c.get_axis(ax["left_x"])),
                left_y=-float(c.get_axis(ax["left_y"])),
                right_x=float(c.get_axis(ax["right_x"])),
                right_y=-float(c.get_axis(ax["right_y"])),
                left_trigger=max(0.0, min(1.0,
                                          float(c.get_axis(ax["left_trigger"])))),
                right_trigger=max(0.0, min(1.0,
                                           float(c.get_axis(ax["right_trigger"])))),
            )
            held = {name: bool(c.get_button(code))
                    for name, code in self._button_codes.items()}
        except Exception:
            return None, {}
        return sample, held

    def _read_joystick(self):
        joy = self._joy
        try:
            n = joy.get_numaxes()
            axes = [joy.get_axis(i) for i in range(n)]

            def axis(i: int) -> float:
                return float(axes[i]) if i < n else 0.0

            left_x, left_y = axis(0), -axis(1)
            right_x, right_y = axis(2), -axis(3)
            if n >= 6:                      # SDL's XInput layout
                left_trigger = max(0.0, min(1.0, (axis(4) + 1.0) / 2.0))
                right_trigger = max(0.0, min(1.0, (axis(5) + 1.0) / 2.0))
            elif n >= 5:                    # one combined trigger axis
                combined = axis(4)
                left_trigger = max(0.0, min(1.0, -combined))
                right_trigger = max(0.0, min(1.0, combined))
            else:
                left_trigger = right_trigger = 0.0
            # SDL's XInput joystick reports the game-controller order;
            # 10 is the guide button on some pads and has no action.
            # The pad's own button order (the F710's XInput layout: A, B,
            # X, Y, LB, RB, Back, Start, LS, RS, Guide). The D-pad is a
            # HAT on this path, read below.
            names = ("a", "b", "x", "y", "lb", "rb", "back", "start",
                     "left_stick", "right_stick", None)
            held = {}
            for i, name in enumerate(names):
                if name is None:
                    continue
                try:
                    held[name] = bool(joy.get_button(i))
                except Exception:
                    held[name] = False
            try:
                hats = joy.get_numhats()
            except Exception:
                hats = 0
            if hats:
                hx, hy = joy.get_hat(0)
                held["dpad_left"] = hx < 0
                held["dpad_right"] = hx > 0
                held["dpad_down"] = hy < 0
                held["dpad_up"] = hy > 0
            sample = GamepadSample(left_x, left_y, right_x, right_y,
                                   left_trigger, right_trigger)
        except Exception:
            return None, {}
        return sample, held

    def close(self) -> None:
        if self._controller_module is not None:
            try:
                self._controller_module.quit()
            except Exception:
                pass
            self._controller_module = None
        self._controller = None
        self._joy = None
        self._buttons = {}


def _backends_for(platform: str, choice: str = "auto") -> list:
    """The backends to try, in order, for the user's choice.

    ``auto`` prefers SDL2/pygame and only falls back to XInput when it finds
    no pad or pygame is missing; an explicit choice tries that one alone,
    so a user who knows which driver they want is not moved to the other
    silently.
    """
    if choice == "xinput":
        return [XInputBackend]
    if choice == "sdl":
        return [SdlBackend]
    if choice == "linux":
        return [LinuxJoystickBackend]
    if platform == "win32":
        # pygame first (the standard path), XInput when it is absent.
        return [SdlBackend, XInputBackend]
    if platform.startswith("linux"):
        # The kernel's own device first: nothing to install.
        return [LinuxJoystickBackend, SdlBackend]
    return [SdlBackend]


# ---- The connection ----------------------------------------------------------

class GamepadInput(QObject):
    """One gamepad, whichever the platform. ``motion`` carries a
    :class:`core.gamepad.GamepadSample` and the seconds since the previous
    one; ``button`` the canonical button name (``"a"``, ``"lb"``…) and
    whether it went down."""

    motion = Signal(object, float)
    button = Signal(str, bool)
    #: The six values exactly as they are applied (left x/y, right x/y,
    #: left trigger, right trigger) — Preferences ▸ Gamepad shows them live.
    raw = Signal(object)
    status_changed = Signal()

    POLL_MS = 16

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._backend = None
        self._last_t: float | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._retry = QTimer(self)
        self._retry.setInterval(2000)
        self._retry.timeout.connect(self.start)

    @property
    def backend_name(self) -> str | None:
        return getattr(self._backend, "name", None)

    def start(self) -> bool:
        """Open the pad. False when there is none — the normal case on a
        machine without a gamepad, and silent."""
        if self._backend is not None:
            return True
        self._retry.start()
        choice = current_settings().backend
        if choice not in BACKENDS:
            choice = "auto"
        for cls in _backends_for(sys.platform, choice):
            b = None
            try:
                b = cls(self)
                if b.open():
                    self._backend = b
                    self._retry.stop()
                    self._timer.start()
                    self.status_changed.emit()
                    return True
            except Exception:  # noqa: BLE001 — a driver quirk never stops the app
                pass
            if b is not None:
                try:
                    b.close()
                except Exception:
                    pass
        return False

    def stop(self) -> None:
        self._timer.stop()
        self._retry.stop()
        if self._backend is not None:
            try:
                self._backend.close()
            finally:
                self._backend = None
        self._last_t = None
        self.status_changed.emit()

    def disconnected(self) -> None:
        """Retry a lost connection without restarting the application."""
        self.stop()
        self._retry.start()

    def restart(self) -> bool:
        """Reopen with the backend the settings now name (Preferences)."""
        self.stop()
        return self.start()

    # ---- called by the backends ------------------------------------------
    def _poll(self) -> None:
        backend = self._backend
        if backend is None:
            return
        try:
            backend.poll()
        except Exception:  # noqa: BLE001 — never break the event loop
            pass

    def _emit_motion(self, sample: GamepadSample, dt: float | None = None) -> None:
        now = time.monotonic()
        if dt is None:
            dt = (now - self._last_t) if self._last_t is not None \
                else self.POLL_MS / 1000.0
        # A stall must not become one huge camera jump: apply_gamepad
        # clamps too, but keeping dt honest here matches the 3D mouse.
        self._last_t = now
        self.motion.emit(sample, float(dt))

    def _emit_raw(self, values) -> None:
        self.raw.emit(tuple(float(v) for v in values))

    def _emit_button(self, name: str, down: bool) -> None:
        self.button.emit(str(name), bool(down))


# ---- Settings ----------------------------------------------------------------

_KEYS = (("enabled", True), ("sensitivity", 1.0), ("deadzone", 0.12))

#: How far a step button may move the camera per press, as the Gamepad page
#: offers them: pan is a share of the viewport height, orbit in degrees, zoom
#: in wheel notches.
_STEP_RANGES = (("pan_step", DEFAULT_PAN_STEP, 0.01, 0.5),
                ("orbit_step_deg", DEFAULT_ORBIT_STEP_DEG, 1.0, 90.0),
                ("zoom_step", DEFAULT_ZOOM_STEP, 0.5, 20.0))


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _read_step(st, key: str, default: float, low: float,
               high: float) -> float:
    """One step size out of QSettings, kept inside the page's range."""
    try:
        value = float(st.value(f"gamepad/{key}", default))
    except (TypeError, ValueError):
        return default
    return _clamp(value, low, high) if math.isfinite(value) else default


def _read_backend(value) -> str:
    value = str(value or "auto").lower()
    return value if value in BACKENDS else "auto"


def load_settings() -> GamepadSettings:
    """The user's gamepad settings (Preferences ▸ Gamepad)."""
    from PySide6.QtCore import QSettings
    st = QSettings()
    out = GamepadSettings()
    out.backend = _read_backend(st.value("gamepad/backend", "auto"))
    for key, default in _KEYS:
        raw = st.value(f"gamepad/{key}", None)
        if raw is None:
            continue
        if isinstance(default, bool):
            out.enabled = str(raw).lower() in ("1", "true")
        elif key == "deadzone":
            try:
                out.deadzone = max(0.0, min(0.5, float(raw)))
            except (TypeError, ValueError):
                pass
        else:
            try:
                out.sensitivity = max(0.25, min(4.0, float(raw)))
            except (TypeError, ValueError):
                pass
    for key, default, low, high in _STEP_RANGES:
        setattr(out, key, _read_step(st, key, default, low, high))
    for axis in AXES:
        action = str(st.value(f"gamepad/map/{axis}", DEFAULT_MAPPING[axis]))
        out.axis_mapping[axis] = (action if action in AXIS_ACTIONS
                                  else DEFAULT_MAPPING[axis])
        out.axis_inversion[axis] = str(st.value(
            f"gamepad/map_invert/{axis}",
            "1" if DEFAULT_INVERSION[axis] else "0")).lower() in ("1", "true")
        try:
            speed = float(st.value(f"gamepad/map_speed/{axis}", 1.0))
            if math.isfinite(speed):
                out.axis_sensitivity[axis] = max(0.25, min(4.0, speed))
        except (TypeError, ValueError):
            pass
    for name in BUTTONS:
        action = str(st.value(f"gamepad/button/{name}",
                              DEFAULT_BUTTON_ACTIONS.get(name, "none")))
        out.button_actions[name] = (action if action in BUTTON_ACTIONS
                                    else "none")
    return out


_settings_cache = None


def current_settings() -> GamepadSettings:
    """The settings every window moves the camera with — read once, then
    kept current by :func:`save_settings`."""
    global _settings_cache
    if _settings_cache is None:
        _settings_cache = load_settings()
    return _settings_cache


def save_settings(settings: GamepadSettings) -> None:
    global _settings_cache
    old_backend = (_read_backend(_settings_cache.backend)
                   if _settings_cache is not None else None)
    _settings_cache = settings
    from PySide6.QtCore import QSettings
    st = QSettings()
    st.setValue("gamepad/enabled", "1" if settings.enabled else "0")
    st.setValue("gamepad/backend", _read_backend(settings.backend))
    st.setValue("gamepad/sensitivity", float(settings.sensitivity))
    st.setValue("gamepad/deadzone", float(settings.deadzone))
    for key, default, low, high in _STEP_RANGES:
        value = getattr(settings, key, default)
        st.setValue(f"gamepad/{key}", _clamp(value, low, high))
    for axis in AXES:
        action = settings.axis_mapping.get(axis, DEFAULT_MAPPING[axis])
        st.setValue(f"gamepad/map/{axis}",
                    action if action in AXIS_ACTIONS else DEFAULT_MAPPING[axis])
        st.setValue(f"gamepad/map_invert/{axis}",
                    "1" if settings.axis_inversion.get(axis, False) else "0")
        st.setValue(f"gamepad/map_speed/{axis}",
                    max(0.25, min(4.0, float(
                        settings.axis_sensitivity.get(axis, 1.0)))))
    for name in BUTTONS:
        action = settings.button_actions.get(name, "none")
        st.setValue(f"gamepad/button/{name}",
                    action if action in BUTTON_ACTIONS else "none")
    st.sync()
    if _shared is not None and old_backend != _read_backend(settings.backend):
        _shared.restart()


_shared: GamepadInput | None = None


def shared_input() -> GamepadInput:
    """The application's one gamepad connection — several model windows
    share it and the active one moves (a pad has one driver)."""
    global _shared
    if _shared is None:
        from PySide6.QtCore import QCoreApplication
        _shared = GamepadInput(QCoreApplication.instance())
        _shared.start()
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_shared.stop)
        # Also clean up in scripts/tests which never enter app.exec().
        atexit.register(_shared.stop)
    return _shared
