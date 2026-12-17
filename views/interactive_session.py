# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An extension's interactive session over the 3D view (0.6.6).

Games, mechanisms and live previews need what a drawing tool does not: a
call every frame with the time elapsed, every key pressed AND released, the
mouse as deltas with the pointer held («mouse look»), and keys that reach
them before the window's shortcuts. Until now extensions put a Qt event
filter on the viewport and called private methods; this is the supported
way (#1880).

``ExtensionApp.start_session(handler)`` opens one over the view in front.
Every method of ``handler`` is optional:

- ``on_frame(dt)`` — about 60 times a second, ``dt`` in seconds (at most
  0.1: a pause or a slow frame never makes a body jump through a wall).
  The view is repainted after it.
- ``on_key(key, pressed, modifiers, text)`` — ``key`` a ``Qt.Key``,
  ``pressed`` False on release (auto-repeat is left out). While the session
  is open the window's shortcuts do not take the keys.
- ``on_mouse(kind, x, y, button, modifiers)`` — ``kind`` is ``"press"``,
  ``"release"``, ``"double"`` or ``"move"``; ``x, y`` in the view's logical
  pixels. Return True to keep the event from the active tool and the
  navigation; anything else lets it through.
- ``on_look(dx, dy)`` — with ``capture_mouse=True``: how far the mouse moved,
  in pixels, while the pointer is hidden and held in the middle of the view.
- ``on_wheel(steps, x, y)`` — notches (positive away from the user). Return
  True to keep it from the zoom.
- ``on_gamepad(sample, dt)`` — a game pad's sticks and triggers
  (:class:`core.gamepad.GamepadSample`, the dead zone and the curve of
  Preferences ▸ Navigation ▸ Gamepad already applied), about 60 times a
  second while one is connected; ``on_gamepad_button(name, down)`` — its
  buttons by their canonical names (``"a"``, ``"b"``, ``"x"``, ``"y"``,
  ``"lb"``, ``"rb"``, ``"start"``, ``"back"``, ``"left_stick"``…). With
  either, the pad is the session's and no longer moves the camera; return
  False to let one through.
- ``on_end(reason)`` — once, when the session ends: ``"escape"``,
  ``"ended"`` (``session.end()``), ``"replaced"`` (another session started),
  ``"left"`` (another project tab comes to the front) or ``"closed"`` (the
  view went away).

**Esc always ends the session**, whatever the handler does with it: a game
can never lock the user in. A handler that raises is logged and the session
ends, so a broken extension cannot leave the view captured.

The frame pulse pauses while the application is not active (another window
in front) unless ``pause_when_inactive=False``; ``dt`` restarts from zero
when it comes back.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication

log = logging.getLogger("ingetrazo.plugins")

#: The frame pulse, in milliseconds (about 60 frames a second).
FRAME_MS = 16
#: The longest ``dt`` handed to ``on_frame``.
MAX_DT = 0.1

_MODIFIER_KEYS = {
    Qt.Key_Shift: Qt.ShiftModifier,
    Qt.Key_Control: Qt.ControlModifier,
    Qt.Key_Alt: Qt.AltModifier,
}

_MOUSE_KINDS = {
    QEvent.MouseButtonPress: "press",
    QEvent.MouseButtonRelease: "release",
    QEvent.MouseButtonDblClick: "double",
    QEvent.MouseMove: "move",
}


class InteractiveSession(QObject):
    """See the module docstring. Made by ``ExtensionApp.start_session``."""

    def __init__(self, viewport, handler, *, capture_mouse: bool = False,
                 pause_when_inactive: bool = True) -> None:
        super().__init__(viewport)
        self.viewport = viewport
        self.handler = handler
        self.capture_mouse = bool(capture_mouse)
        self.pause_when_inactive = bool(pause_when_inactive)
        self.active = True
        self._last = None
        self._down: dict = {}       # the keys held: key -> its text
        self._at = None             # the pointer, at its last event
        self._warping = False
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        viewport.installEventFilter(self)
        viewport.destroyed.connect(self._view_gone)
        self._had_tracking = viewport.hasMouseTracking()
        viewport.setMouseTracking(True)
        if self.capture_mouse:
            viewport.setCursor(Qt.BlankCursor)
            self._centre_pointer()
        viewport.setFocus(Qt.OtherFocusReason)
        self._timer.start()

    # ---- life ------------------------------------------------------------
    def end(self, reason: str = "ended") -> None:
        """Close the session: the view gets its events, cursor and tracking
        back, and the handler's ``on_end(reason)`` is called once."""
        if not self.active:
            return
        self.active = False
        self._timer.stop()
        vp = self.viewport
        try:
            vp.removeEventFilter(self)
            vp.setMouseTracking(self._had_tracking)
            if self.capture_mouse:
                vp.unsetCursor()
        except RuntimeError:            # the view is already gone
            pass
        owner = getattr(vp, "_interactive_session", None)
        if owner is self:
            vp._interactive_session = None
        self._call("on_end", reason, end_on_error=False)
        # The view lives on: let go of the game and all it holds.
        self.handler = None
        try:
            vp.update()
            self.deleteLater()
        except RuntimeError:
            pass

    def _view_gone(self, *_args) -> None:
        self.end("closed")

    def _call(self, name, *args, end_on_error=True):
        fn = getattr(self.handler, name, None)
        if fn is None:
            return None
        try:
            return fn(*args)
        except Exception:  # noqa: BLE001 — never leave the view captured
            log.exception("interactive session: %s failed; session ended",
                          name)
            if end_on_error:
                self.end("error")
            return None

    # ---- the gamepad ----------------------------------------------------------
    def gamepad(self, sample, dt) -> bool:
        """The window hands a pad reading over: True when the handler took
        it (the camera navigation then leaves it alone)."""
        if not self.active or not hasattr(self.handler, "on_gamepad"):
            return False
        return self._call("on_gamepad", sample, dt) is not False

    def gamepad_button(self, name, down) -> bool:
        if not self.active or not hasattr(self.handler, "on_gamepad_button"):
            return False
        return self._call("on_gamepad_button", name, down) is not False

    # ---- frames ------------------------------------------------------------
    def _app_active(self) -> bool:
        app = QGuiApplication.instance()
        if app is None or not self.pause_when_inactive:
            return True
        return app.applicationState() == Qt.ApplicationActive

    def _tick(self) -> None:
        if not self.active:
            return
        if not self._app_active():
            self._last = None           # restart dt when it comes back
            return
        now = time.perf_counter()
        dt = 0.0 if self._last is None else min(now - self._last, MAX_DT)
        self._last = now
        self._call("on_frame", dt)
        if self.active:
            self.viewport.update()

    def step(self, dt: float) -> None:
        """Run one frame now with this ``dt`` (tests, a paused replay)."""
        if self.active:
            self._call("on_frame", min(max(float(dt), 0.0), MAX_DT))
            if self.active:
                self.viewport.update()

    # ---- the pointer held in the middle -----------------------------------
    def _centre(self) -> QPoint:
        vp = self.viewport
        return QPoint(vp.width() // 2, vp.height() // 2)

    def _centre_pointer(self) -> None:
        self._warping = False
        try:
            if not self.viewport._can_warp_pointer():
                return
            to = self.viewport.mapToGlobal(self._centre())
            QCursor.setPos(to)
            # A desktop may refuse: then there is no arrival to wait for.
            self._warping = (QCursor.pos() - to).manhattanLength() < 8
        except RuntimeError:
            pass

    def _look(self, x, y) -> None:
        """A move of the held pointer, told from where it was: never from
        the middle of the view. The moves already on their way when it is put
        back there still come from its old place, and where a window may not
        move the pointer (Wayland) all of them do; taken from the middle,
        each would count the whole way again and the view would fly off."""
        vp, centre = self.viewport, self._centre()
        cx, cy = centre.x(), centre.y()
        was, self._at = self._at, (x, y)
        if was is None:
            return                  # the first one only says where it is
        if self._warping and (abs(x - cx) + abs(y - cy)
                              < abs(x - was[0]) + abs(y - was[1])):
            was, self._warping = (cx, cy), False        # it has arrived
        dx, dy = x - was[0], y - was[1]
        if dx or dy:
            self._call("on_look", dx, dy)
        if (self.active and not self._warping
                and (abs(x - cx) > vp.width() / 4
                     or abs(y - cy) > vp.height() / 4)):
            self._centre_pointer()

    # ---- the keys held ------------------------------------------------------
    def _key(self, key, pressed, modifiers, text) -> None:
        key = Qt.Key(key)
        if pressed:
            self._down[key] = text
        else:
            self._down.pop(key, None)
        self._call("on_key", key, pressed, modifiers, text)

    def _let_go(self, keys) -> None:
        """Tell the handler that ``keys`` are up: their release went
        elsewhere."""
        for key in [k for k in keys if k in self._down]:
            self._key(key, False, Qt.NoModifier, self._down[key])

    def _check_modifiers(self, key, modifiers) -> None:
        """Let go of the Shift, Ctrl or Alt that ``modifiers``, of another
        key's event, no longer has. A shortcut of the desktop (the screen
        recorder's Ctrl+Shift+Alt+R) keeps their release for itself: the
        walker ran without Shift until it was pressed again."""
        self._let_go([k for k, flag in _MODIFIER_KEYS.items()
                      if k != key and not modifiers & flag])

    # ---- events -------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 — Qt API
        if not self.active or obj is not self.viewport:
            return False
        kind = event.type()
        if kind == QEvent.ShortcutOverride:
            # The keys come to the session, not to the window's shortcuts.
            event.accept()
            return True
        if kind in (QEvent.KeyPress, QEvent.KeyRelease):
            key = event.key()
            pressed = kind == QEvent.KeyPress
            if key == Qt.Key_Escape:
                if pressed:
                    self.end("escape")
                return True
            if key not in _MODIFIER_KEYS:
                self._check_modifiers(key, event.modifiers())
            if event.isAutoRepeat() or not self.active:
                return True
            self._key(key, pressed, event.modifiers(), event.text())
            return True
        if kind == QEvent.FocusOut:
            self._let_go(list(self._down))      # they are let go elsewhere
            return False
        if kind in _MOUSE_KINDS:
            pos = event.position()
            x, y = pos.x(), pos.y()
            if self.capture_mouse and kind == QEvent.MouseMove:
                self._look(x, y)
                return True
            got = self._call("on_mouse", _MOUSE_KINDS[kind], x, y,
                             event.button(), event.modifiers())
            return bool(got) or self.capture_mouse
        if kind == QEvent.Wheel:
            pos = event.position()
            steps = event.angleDelta().y() / 120.0
            got = self._call("on_wheel", steps, pos.x(), pos.y())
            return bool(got)
        if kind == QEvent.Leave:
            self._at, self._warping = None, False   # where it comes back is no move
        if kind == QEvent.ContextMenu and self.capture_mouse:
            return True
        return False


def start_session(viewport, handler, **options) -> InteractiveSession:
    """Open a session over ``viewport``, ending the one it had."""
    old = getattr(viewport, "_interactive_session", None)
    if old is not None and old.active:
        old.end("replaced")
    session = InteractiveSession(viewport, handler, **options)
    viewport._interactive_session = session
    return session
