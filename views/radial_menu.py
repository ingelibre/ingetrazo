# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The radial menu: hold a key over the 3D view, eight tools around the
pointer, let go to take the one pointed at.

Out of the interface contest (#299): the idea, and the proposal the
community voted most, of @Felipe-Breia; the design of @vicc3d — a held key
for the tools and sectors that NEVER move, so the hand learns each
direction and stops looking.

Off by default (Preferences ▸ General). Off, nothing of it exists: no
action, no key taken, no event filter. On, the window gets an action
«Radial Menu (hold)» that is never added to a bar or a menu — so it never
fires as a shortcut — and only carries the key: the Keyboard shortcuts page
lists it and changes it like any other. An application event filter reads
that key while the pointer is over a 3D view.

The eight sectors go clockwise from the top: N, NE, E, SE, S, SW, W, NW.
The direction counts, not the distance: past a small dead zone in the
middle, a flick anywhere toward a sector picks it.
"""
from __future__ import annotations

import math

from PySide6.QtCore import (QElapsedTimer, QEvent, QKeyCombination, QObject,
                            QPoint, QPointF, QRect, QRectF, QSettings, Qt)
from PySide6.QtGui import (QAction, QColor, QCursor, QFont, QFontMetricsF,
                           QIcon, QKeySequence, QPainter, QPainterPath,
                           QPalette, QPen)
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QComboBox,
                               QLineEdit, QPlainTextEdit, QTextEdit, QWidget)

from core.i18n import tr

ENABLED_KEY = "radial/enabled"
TOOLS_KEY = "radial/tools"
SECTORS = 8
#: Clockwise from the top: the everyday drawing and editing tools.
DEFAULT_TOOLS = ("select", "line", "rectangle", "circle", "pushpull",
                 "move", "rotate", "eraser")
#: Free in the factory keys; the tools' menu of the contest's prototype.
DEFAULT_KEY = "V"
ACTION_NAME = "radial_menu"
ACTION_TEXT = "Radial Menu (hold)"
#: Released this soon in the middle, the key was tapped, not held: the
#: menu stays open for a click.
TAP_MS = 300


# ---- settings ----------------------------------------------------------------

def is_enabled(st: QSettings | None = None) -> bool:
    st = st if st is not None else QSettings()
    return str(st.value(ENABLED_KEY, "0")).lower() in ("1", "true")


def saved_tools(st: QSettings | None = None) -> list:
    """The eight tool keys, clockwise from the top; "" for an empty
    sector."""
    st = st if st is not None else QSettings()
    raw = st.value(TOOLS_KEY, None)
    if raw is None:
        return list(DEFAULT_TOOLS)
    if isinstance(raw, (list, tuple)):
        keys = [str(k) for k in raw]
    else:
        keys = str(raw).split(",")
    keys = [k.strip() for k in keys][:SECTORS]
    return keys + [""] * (SECTORS - len(keys))


def save(enabled: bool, tools, st: QSettings | None = None) -> None:
    st = st if st is not None else QSettings()
    st.setValue(ENABLED_KEY, "1" if enabled else "0")
    keys = [str(k or "") for k in list(tools)[:SECTORS]]
    keys += [""] * (SECTORS - len(keys))
    st.setValue(TOOLS_KEY, ",".join(keys))
    st.sync()


def tool_choices(window) -> list:
    """``(key, label, icon)`` of every tool the window has a button for,
    by name — what a sector can hold."""
    actions = getattr(window, "_tool_actions", None) or {}
    from views.shortcuts import _plain
    out = [(key, _plain(act.text()), act.icon())
           for key, act in actions.items()]
    if not out:
        from views.icons import tool_icon
        out = [(key, key, tool_icon(key)) for key in DEFAULT_TOOLS]
    return sorted(out, key=lambda c: c[1].lower())


# ---- geometry -----------------------------------------------------------------

def sector_angle(index: int, n: int = SECTORS) -> float:
    """Degrees clockwise from the top of sector ``index``'s middle."""
    return index * 360.0 / n


def sector_at(dx: float, dy: float, dead: float, n: int = SECTORS):
    """The sector a pointer ``(dx, dy)`` away from the centre points at
    (screen axes: y grows downward), or ``None`` inside the dead zone."""
    if math.hypot(dx, dy) < dead:
        return None
    angle = math.degrees(math.atan2(dx, -dy)) % 360.0
    step = 360.0 / n
    return int(((angle + step / 2.0) % 360.0) // step) % n


def _sizes() -> tuple:
    """(icon, inner radius, outer radius, dead zone) in logical pixels,
    after the toolbar icons' size: Qt scales them to the screen."""
    from views.icons import toolbar_icon_px
    icon = max(22, min(40, int(toolbar_icon_px())))
    inner = round(icon * 1.25)
    outer = round(inner + icon * 2.2)
    return icon, inner, outer, round(icon * 0.8)


# ---- the menu ----------------------------------------------------------------

class RadialMenu(QWidget):
    """Over one 3D view, the size of it, drawn with QPainter on a
    transparent background. ``entries``: per sector ``(key, label, icon,
    enabled)`` or ``None``."""

    def __init__(self, viewport: QWidget, entries: list, owner) -> None:
        super().__init__(viewport)
        self.setObjectName("radial_menu_overlay")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.ArrowCursor)
        self.entries = list(entries) + [None] * (SECTORS - len(entries))
        self.highlight = None
        self.center = QPointF()
        self._owner = owner
        self.icon_px, self.inner, self.outer, self.dead = _sizes()

    def open_at(self, local: QPoint) -> None:
        """Show it centred on ``local`` (viewport coordinates), pulled in
        just enough to fit whole when the view is big enough."""
        vp = self.parentWidget()
        self.setGeometry(vp.rect())
        r = self.outer + 4
        x, y = float(local.x()), float(local.y())
        w, h = vp.width(), vp.height()
        if w > 2 * r:
            x = min(max(x, r), w - r)
        if h > 2 * r:
            y = min(max(y, r), h - r)
        self.center = QPointF(x, y)
        self.highlight = None
        self.point_to(QPointF(local))
        self.show()
        self.raise_()

    def point_to(self, pos) -> None:
        d = QPointF(pos) - self.center
        hi = sector_at(d.x(), d.y(), self.dead)
        if hi is not None and self.entries[hi] is None:
            hi = None
        if hi != self.highlight:
            self.highlight = hi
            self.update()

    def highlighted_key(self):
        if self.highlight is None:
            return None
        entry = self.entries[self.highlight]
        return entry[0] if entry is not None else None

    # ---- mouse -----------------------------------------------------------------
    def mouseMoveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        self.point_to(ev.position())
        ev.accept()

    def mousePressEvent(self, ev) -> None:  # noqa: N802 — Qt override
        ev.accept()
        if ev.button() == Qt.LeftButton:
            self.point_to(ev.position())
            if self.highlight is not None:
                self._owner.finish()
                return
        self._owner.cancel()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802 — Qt override
        ev.accept()

    def wheelEvent(self, ev) -> None:  # noqa: N802 — Qt override
        ev.accept()

    # ---- drawing -----------------------------------------------------------------
    def _wedge(self, index: int, inner: float, outer: float) -> QPainterPath:
        step = 360.0 / SECTORS
        # QPainterPath angles: counter-clockwise from 3 o'clock.
        start = 90.0 - (sector_angle(index) + step / 2.0)
        c = self.center
        out_r = QRectF(c.x() - outer, c.y() - outer, 2 * outer, 2 * outer)
        in_r = QRectF(c.x() - inner, c.y() - inner, 2 * inner, 2 * inner)
        path = QPainterPath()
        path.arcMoveTo(out_r, start)
        path.arcTo(out_r, start, step)
        path.arcTo(in_r, start + step, -step)
        path.closeSubpath()
        return path

    def paintEvent(self, _ev) -> None:  # noqa: N802 — Qt override
        from views.theme import accent_color, text_on
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        base = QColor(pal.color(QPalette.Window))
        base.setAlpha(236)
        ink = pal.color(QPalette.WindowText)
        edge = QColor(ink)
        edge.setAlpha(70)
        accent = accent_color()
        c = self.center
        inner, outer = float(self.inner), float(self.outer)

        p.setPen(QPen(edge, 1.0))
        p.setBrush(base)
        p.drawEllipse(c, outer, outer)

        if self.highlight is not None:
            fill = QColor(accent)
            fill.setAlpha(170)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawPath(self._wedge(self.highlight, inner, outer))

        # The sectors' borders, so the fixed places read at a glance.
        p.setPen(QPen(edge, 1.0))
        step = 360.0 / SECTORS
        for i in range(SECTORS):
            a = math.radians(sector_angle(i) + step / 2.0)
            s, k = math.sin(a), -math.cos(a)
            p.drawLine(QPointF(c.x() + s * inner, c.y() + k * inner),
                       QPointF(c.x() + s * outer, c.y() + k * outer))
        hub = QColor(pal.color(QPalette.Base))
        hub.setAlpha(240)
        p.setBrush(hub)
        p.drawEllipse(c, inner, inner)

        mid = (inner + outer) / 2.0
        half = self.icon_px / 2.0
        for i, entry in enumerate(self.entries):
            a = math.radians(sector_angle(i))
            x, y = c.x() + math.sin(a) * mid, c.y() - math.cos(a) * mid
            if entry is None:
                p.setPen(Qt.NoPen)
                p.setBrush(edge)
                p.drawEllipse(QPointF(x, y), 2.5, 2.5)
                continue
            _key, _label, icon, enabled = entry
            rect = QRect(round(x - half), round(y - half), self.icon_px,
                         self.icon_px)
            if isinstance(icon, QIcon) and not icon.isNull():
                icon.paint(p, rect, Qt.AlignCenter,
                           QIcon.Normal if enabled else QIcon.Disabled)

        # Where the pointer aims: a notch on the hub's rim.
        if self.highlight is not None:
            a = sector_angle(self.highlight)
            p.setPen(QPen(accent, 3.0, Qt.SolidLine, Qt.RoundCap))
            hub_r = QRectF(c.x() - inner, c.y() - inner, 2 * inner, 2 * inner)
            p.setBrush(Qt.NoBrush)
            p.drawArc(hub_r, round((90.0 - a - step / 2.0) * 16),
                      round(step * 16))

        if self.highlight is not None:
            label = self.entries[self.highlight][1]
            font = QFont(self.font())
            font.setBold(True)
            p.setFont(font)
            fm = QFontMetricsF(font)
            tw = fm.horizontalAdvance(label)
            pad = 6.0
            box = QRectF(c.x() - tw / 2.0 - pad, c.y() - fm.height() / 2.0 - 3,
                         tw + 2 * pad, fm.height() + 6)
            p.setPen(Qt.NoPen)
            p.setBrush(accent)
            p.drawRoundedRect(box, box.height() / 2.0, box.height() / 2.0)
            p.setPen(text_on(accent))
            p.drawText(box, Qt.AlignCenter, label)
        p.end()


# ---- the key ------------------------------------------------------------------

_TEXT_INPUTS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def _global_cursor() -> QPoint:
    """The pointer, in screen coordinates (a seam for the tests)."""
    return QCursor.pos()


def _event_combo(ev) -> QKeySequence:
    mods = ev.modifiers() & ~Qt.KeypadModifier
    return QKeySequence(QKeyCombination(mods, Qt.Key(ev.key())))


class RadialController(QObject):
    """One per window while the radial menu is on."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self.tools = list(DEFAULT_TOOLS)
        self.menu: RadialMenu | None = None
        self._held = QElapsedTimer()
        self._sticky = False
        self.action = self._make_action()
        QApplication.instance().installEventFilter(self)

    # ---- the action that carries the key ----------------------------------------
    def _make_action(self) -> QAction:
        from views import shortcuts as sc
        win = self._window
        act = QAction(tr(ACTION_TEXT), win)
        act.setObjectName(ACTION_NAME)
        act.setProperty("source_text", ACTION_TEXT)
        act.setStatusTip(tr(
            "Hold this key with the pointer over the 3D view to open the "
            "radial menu of tools."))
        # Never in a bar or a menu, never enabled: it never fires, F3 does
        # not offer it; it only keeps the key, which this reads.
        act.setEnabled(False)
        act.setVisible(False)
        act.setProperty(sc._DEFAULTS, DEFAULT_KEY)
        saved = sc._saved_shortcuts().get(ACTION_NAME)
        seqs = sc._from_text(saved) if saved is not None \
            else [QKeySequence(DEFAULT_KEY)]
        seqs = [q for q in seqs if sc.reserved_reason(q) is None]
        # A key another command holds stays with it: two owners of a key
        # would leave one of them dead.
        taken = {s.toString(QKeySequence.PortableText)
                 for a in sc.collect_actions(win) if a is not act
                 for s in a.shortcuts()}
        act.setShortcuts([q for q in seqs if q.toString(
            QKeySequence.PortableText) not in taken])
        return act

    def shutdown(self) -> None:
        self.cancel()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        act = self.action
        self.action = None
        if act is not None:
            act.setParent(None)
            act.deleteLater()
        self.setParent(None)
        self.deleteLater()

    # ---- when it may open --------------------------------------------------------
    def _matches(self, ev) -> bool:
        if self.action is None:
            return False
        combo = _event_combo(ev)
        return any(s.count() == 1 and s.matches(combo)
                   == QKeySequence.SequenceMatch.ExactMatch
                   for s in self.action.shortcuts())

    def _is_our_key(self, ev) -> bool:
        """The release may come with the modifiers already let go."""
        return self.action is not None and any(
            s.count() == 1 and s[0].key() == ev.key()
            for s in self.action.shortcuts())

    def viewport_under_cursor(self):
        win = self._window
        shown = getattr(win, "shown_viewports", None)
        views = shown() if callable(shown) else []
        if not views and getattr(win, "viewport", None) is not None:
            views = [win.viewport]
        pos = _global_cursor()
        for vp in views:
            if vp is None or not vp.isVisible():
                continue
            if vp.rect().contains(vp.mapFromGlobal(pos)):
                return vp
        return None

    def _can_open(self, obj):
        if not isinstance(obj, QWidget):
            return None
        top = obj.window()
        # A view in a window of its own (views/multi_view.py) is the
        # window's as much as one in the grid.
        if top is not self._window and not (
                getattr(type(top), "is_detached_view_window", False)
                and top.main_window is self._window):
            return None
        if (QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            return None
        focus = QApplication.focusWidget()
        if isinstance(focus, _TEXT_INPUTS) or (
                isinstance(focus, QComboBox) and focus.isEditable()):
            return None
        if QApplication.mouseButtons() != Qt.NoButton:
            return None
        vp = self.viewport_under_cursor()
        if vp is None:
            return None
        # A measure being typed takes letters too («2m», «3x»).
        if getattr(vp, "_value_buffer", ""):
            return None
        return vp

    # ---- opening and closing -----------------------------------------------------
    def _entries(self) -> list:
        actions = getattr(self._window, "_tool_actions", {}) or {}
        from views.shortcuts import _plain
        out = []
        for key in self.tools:
            act = actions.get(key) if key else None
            out.append(None if act is None else
                       (key, _plain(act.text()), act.icon(), act.isEnabled()))
        return out

    def open(self, vp) -> RadialMenu:
        self.cancel()
        self.menu = RadialMenu(vp, self._entries(), self)
        self.menu.open_at(vp.mapFromGlobal(_global_cursor()))
        self._held.start()
        self._sticky = False
        return self.menu

    def is_open(self) -> bool:
        return self.menu is not None

    def _close(self) -> None:
        menu, self.menu = self.menu, None
        self._sticky = False
        if menu is not None:
            menu.hide()
            menu.setParent(None)
            menu.deleteLater()

    def cancel(self) -> None:
        self._close()

    def finish(self) -> None:
        """Take the tool of the sector pointed at, and close."""
        key = self.menu.highlighted_key() if self.menu is not None else None
        self._close()
        if not key:
            return
        act = (getattr(self._window, "_tool_actions", {}) or {}).get(key)
        if act is not None and act.isEnabled():
            act.trigger()

    # ---- the filter ----------------------------------------------------------------
    def eventFilter(self, obj, ev) -> bool:  # noqa: N802 — Qt override
        kind = ev.type()
        if kind not in (QEvent.KeyPress, QEvent.KeyRelease,
                        QEvent.ShortcutOverride, QEvent.WindowDeactivate):
            return False
        if self.menu is not None:
            return self._while_open(obj, ev, kind)
        if (kind in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and not ev.isAutoRepeat() and self._matches(ev)):
            vp = self._can_open(obj)
            if vp is None or self._tool_claims(vp, ev):
                return False
            if kind == QEvent.ShortcutOverride:
                ev.accept()              # a key press for us, not a shortcut
            else:
                self.open(vp)
            return True
        return False

    @staticmethod
    def _tool_claims(vp, ev) -> bool:
        """A tool may claim keys of its own (First Person's held keys)."""
        claims = getattr(getattr(vp, "active_tool", None), "claims_key", None)
        return callable(claims) and bool(claims(ev.key(), ev.modifiers()))

    def _while_open(self, obj, ev, kind) -> bool:
        if kind == QEvent.WindowDeactivate:
            if obj is self._window:
                self.cancel()
            return False
        if not isinstance(obj, QWidget):
            return False
        if ev.key() == Qt.Key_Escape:
            if kind == QEvent.ShortcutOverride:
                ev.accept()
            elif kind == QEvent.KeyPress:
                self.cancel()
            return True
        if self._is_our_key(ev):
            if kind == QEvent.ShortcutOverride:
                ev.accept()
                return True
            if ev.isAutoRepeat():
                return True
            if kind == QEvent.KeyPress:
                # Tapped open, a second tap closes it.
                if self._sticky:
                    self.cancel()
                return True
            # The release.
            if self._sticky:
                return True
            if self.menu.highlight is not None:
                self.finish()
            elif self._held.isValid() and self._held.elapsed() < TAP_MS:
                self._sticky = True          # a tap: open for a click
            else:
                self.cancel()
            return True
        if kind == QEvent.KeyPress and not ev.isAutoRepeat() and ev.key() not in (
                Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
            self.cancel()                    # another key: out of the way
        return False


# ---- on and off ------------------------------------------------------------------

def sync(window, st: QSettings | None = None) -> None:
    """Turn the window's radial menu on or off after the settings."""
    if window is None or not hasattr(window, "_tool_actions"):
        return
    ctl = window.__dict__.get("_radial_menu")
    if is_enabled(st):
        if ctl is None:
            ctl = RadialController(window)
            window._radial_menu = ctl
        ctl.tools = saved_tools(st)
    elif ctl is not None:
        ctl.shutdown()
        window._radial_menu = None
