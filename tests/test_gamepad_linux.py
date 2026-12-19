# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Linux joystick reader (/dev/input/js*): no pygame, which no package
carries, so on Linux the pad was never seen (Marco's test, 13-12). The
layouts are pinned by evdev code, and a pipe stands in for the device."""
from __future__ import annotations

import os
import struct
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from views import gamepad_input as gi  # noqa: E402
from views.gamepad_input import (ABS_BRAKE, ABS_GAS, ABS_HAT0X,  # noqa: E402
                                 ABS_HAT0Y, ABS_RX, ABS_RY, ABS_RZ, ABS_X,
                                 ABS_Y, ABS_Z, read_joydev)

XPAD_AXES = [ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_HAT0X, ABS_HAT0Y]
XPAD_BTNS = [0x130, 0x131, 0x133, 0x134, 0x136, 0x137, 0x13a, 0x13b,
             0x13c, 0x13d, 0x13e]


def test_an_xinput_style_pad():
    axes = [32767, -32767, 32767, 0, 32767, -32767, -1, 1]
    buttons = [1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 1]
    s, held = read_joydev(XPAD_AXES, XPAD_BTNS, axes, buttons)
    assert (s.left_x, s.left_y) == (1.0, 1.0)          # up is positive
    assert (s.right_x, s.right_y) == (0.0, -1.0)
    assert (s.left_trigger, s.right_trigger) == (1.0, 0.0)
    assert held["a"] and held["y"] and held["rb"] and held["right_stick"]
    assert not held["b"]
    assert held["dpad_left"] and held["dpad_down"]
    assert not held["dpad_up"] and not held["dpad_right"]


def test_a_directinput_pad_has_its_right_stick_on_z():
    axmap = [ABS_X, ABS_Y, ABS_Z, ABS_RZ, ABS_GAS, ABS_BRAKE]
    axes = [0, 0, 16384, -32767, 32767, -32767]
    s, _held = read_joydev(axmap, [], axes, [])
    assert s.right_x == pytest.approx(0.5, abs=1e-3)
    assert s.right_y == 1.0
    assert (s.left_trigger, s.right_trigger) == (0.0, 1.0)


def test_plain_joystick_buttons_and_triggers_as_buttons():
    axmap = [ABS_X, ABS_Y, ABS_Z, ABS_RZ]
    btnmap = [0x120 + i for i in range(12)]
    buttons = [0] * 12
    buttons[2] = buttons[7] = buttons[9] = 1
    s, held = read_joydev(axmap, btnmap, [0] * 4, buttons)
    assert held["x"] and held["start"] and not held["a"]
    assert (s.left_trigger, s.right_trigger) == (0.0, 1.0)
    assert "lt" not in held and "rt" not in held


class _Owner:
    def __init__(self):
        self.samples, self.buttons, self.lost = [], [], 0

    def _emit_raw(self, v):
        pass

    def _emit_motion(self, s, dt=None):
        self.samples.append(s)

    def _emit_button(self, name, down):
        self.buttons.append((name, down))

    def disconnected(self):
        self.lost += 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux")
def test_the_events_of_a_device_move_the_view(tmp_path, monkeypatch):
    fifo = tmp_path / "js0"
    os.mkfifo(fifo)
    writer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    monkeypatch.setattr(gi.LinuxJoystickBackend, "PATTERN", str(fifo))
    monkeypatch.setattr(gi.LinuxJoystickBackend, "_describe",
                        lambda self, fd: ("Gamepad", XPAD_AXES, XPAD_BTNS))
    owner = _Owner()
    b = gi.LinuxJoystickBackend(owner)
    # The state as the device first reports it (JS_EVENT_INIT).
    os.write(writer, struct.pack("<IhBB", 0, -32767, 0x82, 2))
    assert b.open()
    os.write(writer, struct.pack("<IhBB", 1, 32767, 0x02, 0)
             + struct.pack("<IhBB", 1, 1, 0x01, 0))
    b.poll()
    assert owner.samples[-1].left_x == 1.0
    assert owner.samples[-1].left_trigger == 0.0
    assert owner.buttons == [("a", True)]
    os.write(writer, struct.pack("<IhBB", 2, 0, 0x01, 0))
    b.poll()
    assert owner.buttons[-1] == ("a", False)
    b.close()
    os.close(writer)


def test_a_virtual_machines_mouse_is_not_a_pad():
    """Its js device has two axes and five buttons, a mouse's: it turned the
    view on its own."""
    assert not gi.is_pad([ABS_X, ABS_Y], [0x110, 0x111, 0x112, 0x113, 0x114])
    assert not gi.is_pad([ABS_X, ABS_Y, ABS_Z], [0x140, 0x14a, 0x14b, 0x14c])
    assert not gi.is_pad([ABS_X, ABS_Y, ABS_Z], [])          # an accelerometer
    assert gi.is_pad(XPAD_AXES, XPAD_BTNS)
    assert gi.is_pad([ABS_X, ABS_Y, ABS_Z, ABS_RZ], [0x120 + i for i in range(12)])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux")
def test_the_mouse_is_left_alone_and_the_pad_beside_it_read(tmp_path, monkeypatch):
    what = {"js0": ("Virtual Mouse", [ABS_X, ABS_Y], [0x110 + i for i in range(5)]),
            "js1": ("F710", XPAD_AXES, XPAD_BTNS)}
    for name in what:
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(gi.LinuxJoystickBackend, "PATTERN", str(tmp_path / "js*"))
    monkeypatch.setattr(
        gi.LinuxJoystickBackend, "_describe",
        lambda self, fd: what[os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))])
    b = gi.LinuxJoystickBackend(_Owner())
    assert b.open() and b.btnmap == XPAD_BTNS
    b.close()
    (tmp_path / "js1").unlink()
    assert not gi.LinuxJoystickBackend(_Owner()).open()


def test_linux_reads_the_kernel_device_first():
    assert gi._backends_for("linux", "auto")[0] is gi.LinuxJoystickBackend
    assert gi._backends_for("linux", "linux") == [gi.LinuxJoystickBackend]
    assert gi.LinuxJoystickBackend not in gi._backends_for("win32", "auto")
