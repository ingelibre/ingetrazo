# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Where a tall menu or window may open: inside the program's window and
above its bottom bar, where the help is read and the values are typed. Qt
only keeps them on the screen."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QMainWindow, QMenu, QStatusBar, QWidget


def _main_window(widget: QWidget):
    """The program's window ``widget`` hangs from, through any dialog."""
    while widget is not None and not isinstance(widget, QMainWindow):
        widget = widget.parentWidget()
    return widget


def room_for(widget: QWidget, anchor: QRect) -> tuple[QRect, QRect]:
    """The room for something opened from ``widget`` and the whole screen,
    both in global coordinates. When ``anchor``, where it opens or the dialog
    it belongs to, was taken out of the program, to another screen say, the
    room is that screen."""
    screen = widget.screen().availableGeometry()
    win = _main_window(widget)
    if win is None or not win.isVisible():
        return screen, screen
    room = QRect(win.mapToGlobal(QPoint(0, 0)), win.size())
    if not room.intersects(anchor):
        return screen, screen
    bar = win.findChild(QStatusBar, options=Qt.FindDirectChildrenOnly)
    if bar is not None and bar.isVisible():
        room.setBottom(bar.mapToGlobal(QPoint(0, 0)).y() - 1)
    room = room.intersected(screen)
    return (screen if room.isEmpty() else room), screen


def _into(pos: int, size: int, low: int, high: int, least: int) -> int:
    """``pos`` so that it ends by ``high``; with no room for it all it starts
    before ``low``, never before ``least``."""
    return max(least, min(max(pos, low), high - size))


def inside(at: QPoint, size: QSize, room: QRect, screen: QRect) -> QPoint:
    """The nearest place to ``at`` within the room."""
    return QPoint(
        _into(at.x(), size.width(), room.left(),
              room.left() + room.width(), screen.left()),
        _into(at.y(), size.height(), room.top(),
              room.top() + room.height(), screen.top()))


class _KeepInside(QObject):
    """Moves a menu as it shows, before it is seen."""

    def __init__(self, menu: QMenu, opener: QWidget, parent_menu) -> None:
        super().__init__(menu)
        self._opener = opener
        self._parent_menu = parent_menu
        menu.installEventFilter(self)

    def eventFilter(self, menu, ev) -> bool:       # noqa: N802 — Qt override
        if ev.type() == QEvent.Show:
            spot = menu.geometry()
            up = self._parent_menu
            anchor = up.geometry() if up is not None else QRect(
                spot.topLeft(), QSize(1, 1))
            room, screen = room_for(self._opener, anchor)
            at = inside(spot.topLeft(), spot.size(), room, screen)
            if up is None and at.y() < spot.y():
                # Over the pointer, as Qt does at the edge of the screen.
                at.setY(max(screen.top(),
                            min(at.y(), spot.y() - spot.height())))
            if up is not None and at.x() != spot.x():
                # On the menu's other side, not over it.
                wide = spot.width()
                for x in (anchor.left() - wide,
                          anchor.left() + anchor.width()):
                    if (room.left() <= x
                            and x + wide <= room.left() + room.width()):
                        at.setX(x)
                        break
            if at != spot.topLeft():
                menu.move(at)
        return False


def keep_inside(menu: QMenu, opener: QWidget, parent_menu=None) -> None:
    """Keep ``menu``, opened from ``opener``, in the program's window and off
    its bottom bar; ``parent_menu`` is the one it is a submenu of."""
    _KeepInside(menu, opener, parent_menu)
