# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Touch screen: one finger draws, two fingers pan and zoom, three orbit.

The gestures (stage 1 of touch, 0.6.5):

* **one finger** is the mouse's left button, as before: a tap is a click,
  two quick taps a double click, a drag a drag. Every drawing tool keeps
  working as it did with the mouse events Qt made up from a finger;
* **two fingers** slide the view (their middle point drags the model)
  and their pinch zooms toward the point between them, both at once, as
  a map or a photo is handled;
* **three fingers** dragged orbit the view about the model point under
  them when they landed, as the wheel-drag does.

A view whose orbit, pan or zoom is locked (#1772) keeps it: the camera
refuses the locked part, and three fingers on a view that cannot turn
slide it instead, as the wheel-drag does there.

Only a touch SCREEN is read. A touchpad keeps its mouse, its wheel and
its native pinch (#248) untouched, and a computer with no touch screen
never even asks for touch events — until a finger shows one up: a
screen plugged in after the start gives the views touch with its first
tap (that tap is still a click).

Why the view takes the touch events itself instead of letting Qt turn
the first finger into a mouse: once Qt has done that, a second finger
arrives too late — the first one's press has already reached the tool
(a line started, a box opened). So the press of a lone finger is held
back a moment (:data:`TOUCH_HOLD_MS`) in case a second finger lands; a
finger that lifts or moves away before then is sent at once, and the
mouse events the tools hear are the same press / moves / release /
double click as before.
"""
from __future__ import annotations

import math
import os
import time as _time_mod
import weakref

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEventPoint, QInputDevice, QMouseEvent

from views.viewport._support import LAST_HAND

_TOUCH_TYPES = frozenset((QEvent.TouchBegin, QEvent.TouchUpdate,
                          QEvent.TouchEnd, QEvent.TouchCancel))

#: How long the press of a lone finger waits for a second one (ms): two
#: fingers put down together land within some 30–80 ms of each other.
TOUCH_HOLD_MS = 100

#: A lone finger that moves this far (px) before the wait is over is a
#: drag: its press goes out at once.
TOUCH_SLOP_PX = 10.0


#: Set once a finger has touched any view: a touch screen plugged in (or
#: woken up) after IngeTrazo started, which Qt did not list at start.
_TOUCH_SEEN = [False]

#: The views shown so far, to give all of them touch at once.
_VIEWS: "weakref.WeakSet" = weakref.WeakSet()


def touch_screen_present() -> bool:
    """Whether the computer has a touch screen Qt knows of.

    ``INGETRAZO_TOUCH=0`` turns touch off, ``=1`` on whatever is found
    (to try a screen Qt reports late)."""
    forced = os.environ.get("INGETRAZO_TOUCH", "").strip()
    if forced in ("0", "1"):
        return forced == "1"
    if _TOUCH_SEEN[0]:
        return True
    try:
        return any(d.type() == QInputDevice.DeviceType.TouchScreen
                   for d in QInputDevice.devices())
    except Exception:  # noqa: BLE001 — no input devices at all
        return False


class _Gesture:
    """A gesture of two or more fingers, from the first one down to the
    last one up. ``mode``: ``None`` (fewer than two fingers left on the
    glass: nothing moves until a second one is back), ``"pan_zoom"`` or
    ``"orbit"``."""
    __slots__ = ("mode", "ids", "centre", "spread", "anchor", "pivot")

    def __init__(self) -> None:
        self.mode = None
        self.ids = ()
        self.centre = None
        self.spread = 0.0
        self.anchor = None          # the model point the two fingers hold
        self.pivot = None           # where three fingers turn the view


class TouchMixin:
    """Touch screen gestures for the 3D view (see the module)."""

    # ---- set-up -------------------------------------------------------------
    def _touch_enable(self) -> None:
        """Ask for touch events when there is a touch screen (and only
        then: nothing changes for anyone without one)."""
        if not self.testAttribute(Qt.WA_AcceptTouchEvents) \
                and touch_screen_present():
            self.setAttribute(Qt.WA_AcceptTouchEvents, True)

    def showEvent(self, ev) -> None:
        _VIEWS.add(self)
        self._touch_enable()
        super().showEvent(ev)

    def _touch_arrived(self, ev) -> bool:
        """A mouse press Qt or the system made up from a finger, while the
        view takes no touch: a touch screen that came after the start.
        From then on every view takes touch; this press stays a click."""
        if os.environ.get("INGETRAZO_TOUCH", "").strip() == "0":
            return False
        dev = ev.device()
        from_screen = (dev is not None and dev.type()
                       == QInputDevice.DeviceType.TouchScreen)
        if not from_screen and \
                ev.source() != Qt.MouseEventSource.MouseEventSynthesizedBySystem:
            return False
        _TOUCH_SEEN[0] = True
        for view in list(_VIEWS) + [self]:
            try:
                view._touch_enable()
            except RuntimeError:            # a view Qt already deleted
                pass
        return True

    def touch_gesture_active(self) -> bool:
        """Whether two or more fingers are working the camera."""
        return getattr(self, "_touch_gesture", None) is not None

    # ---- events -------------------------------------------------------------
    def event(self, ev) -> bool:
        if ev.type() == QEvent.MouseButtonPress and not _TOUCH_SEEN[0] \
                and not self.testAttribute(Qt.WA_AcceptTouchEvents):
            self._touch_arrived(ev)
        if ev.type() in _TOUCH_TYPES:
            dev = ev.device()
            if dev is None or dev.type() != QInputDevice.DeviceType.TouchScreen:
                return super().event(ev)      # a touchpad: left to Qt
            LAST_HAND[0] = _time_mod.monotonic()
            self._touch_event(ev)
            ev.accept()
            return True
        return super().event(ev)

    def _touch_event(self, ev) -> None:
        kind = ev.type()
        if kind == QEvent.TouchCancel:
            # The system took the touch (an edge swipe, a gesture of its
            # own): no click comes of it.
            self._touch_cancel_mouse()
            self._touch_gesture = None
            self.update()
            return
        if kind == QEvent.TouchBegin:
            self._touch_reset_sequence()
        live = [p for p in ev.points()
                if p.state() != QEventPoint.State.Released]
        if getattr(self, "_touch_gesture", None) is not None:
            if not live or kind == QEvent.TouchEnd:
                self._touch_gesture = None    # the last finger is up
                self._touch_last_tap = None
                self.update()
                return
            self._touch_gesture_step(live)
            return
        if len(live) >= 2:
            # A second finger: the camera's from here on. A press held
            # back never goes out; one already sent is taken back.
            self._touch_cancel_mouse()
            self._touch_gesture = _Gesture()
            self._touch_gesture_step(live)
            return
        if not live:                          # the lone finger is up
            pts = ev.points()
            if not pts:
                return
            p = pts[0]
            if self._touch_pending is not None:
                self._touch_flush_press()
            if self._touch_down:
                self._touch_mouse(QEvent.MouseButtonRelease, p.position(),
                                  p.globalPosition(), ev.timestamp())
                self._touch_down = False
            return
        p = live[0]
        if kind == QEvent.TouchBegin or (
                self._touch_pending is None and not self._touch_down):
            self._touch_pending = (QPointF(p.position()),
                                   QPointF(p.globalPosition()),
                                   ev.timestamp())
            self._touch_timer().start(TOUCH_HOLD_MS)
            return
        if self._touch_pending is not None:
            moved = p.position() - self._touch_pending[0]
            if moved.manhattanLength() <= TOUCH_SLOP_PX:
                return
            self._touch_flush_press()
        if self._touch_down:
            self._touch_mouse(QEvent.MouseMove, p.position(),
                              p.globalPosition(), ev.timestamp())

    def _touch_reset_sequence(self) -> None:
        self._touch_gesture = None
        self._touch_pending = None
        self._touch_down = False
        timer = getattr(self, "_touch_hold_timer", None)
        if timer is not None:
            timer.stop()

    def _touch_timer(self):
        timer = getattr(self, "_touch_hold_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._touch_hold_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._touch_flush_press)
        return timer

    # ---- one finger: the left button ----------------------------------------
    def _touch_flush_press(self) -> None:
        """Send the press held back: a lone finger it is."""
        pending = getattr(self, "_touch_pending", None)
        if pending is None or getattr(self, "_touch_gesture", None) is not None:
            return
        self._touch_pending = None
        self._touch_timer().stop()
        pos, gpos, ts = pending
        from PySide6.QtGui import QGuiApplication
        hints = QGuiApplication.styleHints()
        last = getattr(self, "_touch_last_tap", None)
        double = (last is not None
                  and 0 <= ts - last[0] <= hints.mouseDoubleClickInterval()
                  and (pos - last[1]).manhattanLength()
                  <= max(hints.touchDoubleTapDistance(), 10))
        # A double tap is Qt's double click: the second press is replaced
        # by it, and a third tap starts over.
        self._touch_last_tap = None if double else (ts, pos)
        self._touch_down = True
        self._touch_mouse(QEvent.MouseButtonDblClick if double
                          else QEvent.MouseButtonPress, pos, gpos, ts)

    def _touch_mouse(self, kind, pos, gpos, ts) -> None:
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication
        if kind == QEvent.MouseButtonRelease:
            button, buttons = Qt.LeftButton, Qt.NoButton
        elif kind == QEvent.MouseMove:
            button, buttons = Qt.NoButton, Qt.LeftButton
        else:
            button, buttons = Qt.LeftButton, Qt.LeftButton
            # The focus a click gives the view (typed lengths go to it).
            if self.focusPolicy() & Qt.ClickFocus:
                self.setFocus(Qt.MouseFocusReason)
        self._touch_last_pos = (QPointF(pos), QPointF(gpos), ts)
        mev = QMouseEvent(kind, QPointF(pos), QPointF(gpos), button, buttons,
                          QGuiApplication.keyboardModifiers())
        mev.setTimestamp(ts)
        QApplication.sendEvent(self, mev)

    def _touch_cancel_mouse(self) -> None:
        """A second finger landed: the lone finger's press is not a click.

        Held back, it never goes out. Already sent (the finger moved or
        waited first), what it began ends without effect: a selection box
        or a zoom box closes catching nothing, a camera drag stops; a tool
        in the middle of a drag of its own hears the finger let go where
        it was (its stroke ends there, as it would on lifting it)."""
        self._touch_pending = None
        timer = getattr(self, "_touch_hold_timer", None)
        if timer is not None:
            timer.stop()
        self._touch_last_tap = None
        if not getattr(self, "_touch_down", False):
            return
        self._touch_down = False
        if self._box_active:
            self._box_active = False
            self._box_start = self._box_cur = None
        elif self._zoom_box_active:
            self._zoom_box_active = False
            self._zoom_box_start = self._zoom_box_cur = None
        elif self._look_drag is not None:
            self._end_look()
        elif self._last_pos is not None:
            self._end_camera_drag()
        else:
            last = getattr(self, "_touch_last_pos", None)
            if last is not None:
                self._touch_mouse(QEvent.MouseButtonRelease, *last)
        self.update()

    # ---- two and three fingers: the camera ----------------------------------
    def _touch_gesture_step(self, live) -> None:
        g = self._touch_gesture
        live = sorted(live, key=lambda p: p.id())
        n = len(live)
        mode = None if n < 2 else ("pan_zoom" if n == 2 else "orbit")
        pts = [QPointF(p.position()) for p in live]
        centre = QPointF(sum(p.x() for p in pts) / n,
                         sum(p.y() for p in pts) / n)
        spread = (math.hypot(pts[0].x() - pts[1].x(), pts[0].y() - pts[1].y())
                  if n >= 2 else 0.0)
        ids = tuple(p.id() for p in live)
        now = _time_mod.monotonic()
        self._input_t = now               # P0: input→paint latency
        self._hand_t = now                # see view_busy
        self._input_serial = getattr(self, "_input_serial", 0) + 1
        if mode != g.mode or ids != g.ids:
            # A finger more or less: the gesture starts again from here,
            # with no jump.
            g.mode, g.ids, g.centre, g.spread = mode, ids, centre, spread
            if mode is not None:
                at = self._orbit_pivot_at(centre.x(), centre.y())
                g.anchor = g.pivot = at
            return
        if mode is None:
            return
        dx, dy = centre.x() - g.centre.x(), centre.y() - g.centre.y()
        h = self.height()
        cam = self.camera
        if mode == "orbit":
            if self._orbit_locked():
                # A view that cannot turn slides instead (#1772).
                cam.pan(dx, dy, h, depth=self._depth_of(g.pivot))
            else:
                ody = -dy if self._invert_orbit_y else dy
                cam.orbit_about(g.pivot, dx, ody, h)
        else:
            if dx or dy:
                cam.pan(dx, dy, h, depth=self._depth_of(g.anchor))
            if g.spread > 1.0 and spread > 1.0 and spread != g.spread:
                # The pinch as the trackpad's (#248): the change of scale
                # as a fraction of a wheel notch, toward the fingers.
                steps = math.log(spread / g.spread) / -math.log(0.9)
                self._zoom_at(steps, centre,
                              floor_share=min(1.0, abs(steps)))
        g.centre, g.spread = centre, spread
        self.update()
