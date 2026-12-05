"""Menus over the views: one rule for every entry and every popup.

- An entry that is a row of widgets (a :class:`QWidgetAction`, such as the
  «Composition Guides» row with its tick box) is lit as the menu's own
  entries are: while the pointer is over it OR while the list it opens is
  shown, with the colours the theme gives a menu's selected entry
  (views/theme.py: menu_selected_colours: no colour repeated). Qt paints no
  entry behind a widget, and does not know the row's list is a submenu: see
  :class:`MenuRowHighlight`.
- A popup opened from a view (its label's menu, «Style», «Perspective»,
  the list of guides) stays inside the area of the views: it never covers
  the command and help bar at the window's foot. It opens downwards and to
  the right, upwards or to the left when there is no room there, and
  scrolls when it is taller than the views: see :func:`place_popup` and
  :func:`keep_in_views`.

Extensions can use both for their own rows and menus.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QLabel, QMenu, QWidget


# ---- where the views are -----------------------------------------------------
def views_bounds(widget) -> QRect | None:
    """The area of the views ``widget`` belongs to, in screen coordinates:
    the grid of views holding it (every view shown) or the window of its
    own a view was taken to, or the widget itself
    (a view alone) — within its screen. None while it is not shown."""
    if widget is None or not widget.isVisible():
        return None
    from views.multi_view import ViewGrid
    area = widget
    w = widget
    while w is not None:
        # A view in a window of its own: that window is its area.
        if isinstance(w, ViewGrid) or getattr(
                type(w), "is_detached_view_window", False):
            area = w
            break
        w = w.parentWidget()
    if area.width() <= 0 or area.height() <= 0:
        return None
    rect = QRect(area.mapToGlobal(QPoint(0, 0)), area.size())
    screen = area.screen()
    if screen is not None:
        rect = rect.intersected(screen.availableGeometry())
    return rect if not rect.isEmpty() else None


# ---- where a popup goes ------------------------------------------------------
def popup_spot(beside: QRect, size: QSize, bounds: QRect | None,
               below: bool = False) -> tuple[QPoint, int]:
    """Where a popup of ``size`` opens next to ``beside`` (screen
    coordinates), kept in ``bounds``, and the height it may take.

    ``below`` False: a submenu, on ``beside``'s right with their tops level
    — on its left when the right has no room — and raised so that its foot
    stays in. ``below`` True: a menu under ``beside``, left edges level, or
    over it when there is no room underneath. A popup taller than
    ``bounds`` gets their height (it scrolls)."""
    if below:
        at = QPoint(beside.left(), beside.bottom() + 1)
    else:
        at = QPoint(beside.right() + 1, beside.top())
    if bounds is None:
        return at, size.height()
    height = min(size.height(), bounds.height())
    if below:
        if at.y() + height > bounds.bottom() + 1 \
                and beside.top() - height >= bounds.top():
            at.setY(beside.top() - height)
    elif at.x() + size.width() > bounds.right() + 1 \
            and beside.left() - size.width() >= bounds.left():
        at.setX(beside.left() - size.width())
    x = min(at.x(), bounds.right() + 1 - size.width())
    y = min(at.y(), bounds.bottom() + 1 - height)
    return QPoint(max(x, bounds.left()), max(y, bounds.top())), height


def _stop_scrolling(menu: QMenu) -> None:
    """``menu`` back to any height, and to not scrolling."""
    from views.theme import ChromeStyle
    if menu.property(ChromeStyle.SCROLLS):
        menu.setProperty(ChromeStyle.SCROLLS, False)
    menu.setMaximumHeight(16777215)


def fit_height(menu: QMenu, height: int) -> None:
    """``menu`` at most ``height`` tall: scrolling, until it closes, when
    its entries need more (the program's style lets it: views/theme.py,
    ChromeStyle.SCROLLS); as it was when they fit."""
    from views.theme import ChromeStyle
    if height >= menu.sizeHint().height():
        _stop_scrolling(menu)
        return
    menu.setProperty(ChromeStyle.SCROLLS, True)
    if not getattr(menu, "_stops_scrolling", False):
        menu._stops_scrolling = True
        menu.aboutToHide.connect(lambda m=menu: _stop_scrolling(m))
    menu.setMaximumHeight(height)


def place_popup(menu: QMenu, beside: QRect, bounds: QRect | None,
                below: bool = False) -> QPoint:
    """Make ``menu`` fit ``bounds`` (it scrolls when taller) and return
    where it opens next to ``beside`` (see :func:`popup_spot`)."""
    menu.setMaximumHeight(16777215)
    menu.ensurePolished()
    at, height = popup_spot(beside, menu.sizeHint(), bounds, below)
    fit_height(menu, height)
    return at


class _KeepInViews(QObject):
    """Moves a menu, as it shows, into the area of the views (see
    :func:`keep_in_views`)."""

    def __init__(self, menu: QMenu, bounds, anchor) -> None:
        super().__init__(menu)
        self._bounds = bounds
        self._anchor = anchor

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802 — Qt override
        if ev.type() == QEvent.Type.Show and isinstance(obj, QMenu):
            bounds = self._bounds()
            if bounds is None:
                return False
            beside, below = self._anchor(obj)
            at = place_popup(obj, beside, bounds, below)
            obj.resize(obj.width(), min(obj.sizeHint().height(),
                                        obj.maximumHeight()))
            obj.move(at)
        return False


def _menu_anchor(menu: QMenu):
    """What ``menu`` opens beside: the entry of its parent menu that opens
    it (a submenu), or the button or entry it drops from (below it)."""
    parent = menu.parentWidget()
    if isinstance(parent, QMenu):
        act = menu.menuAction()
        geo = parent.actionGeometry(act) if act in parent.actions() \
            else QRect()
        if geo.isValid():
            top_left = parent.mapToGlobal(geo.topLeft())
            # Beside the whole parent menu, not just its entry: a submenu
            # on the left must not cover the menu it comes from.
            frame = parent.frameGeometry()
            return QRect(QPoint(frame.left(), top_left.y()),
                         QSize(frame.width(), geo.height())), False
    if isinstance(parent, QWidget) and parent.isVisible():
        return QRect(parent.mapToGlobal(QPoint(0, 0)), parent.size()), True
    return QRect(menu.pos(), QSize(0, 0)), True


def keep_in_views(menu: QMenu, area) -> QMenu:
    """``menu`` and its submenus open inside the area of the views ``area``
    belongs to (``area``: a widget, or a callable giving one), never over
    the command and help bar; a submenu added later is kept in too.
    Returns ``menu``."""
    where = area if callable(area) else (lambda: area)

    def bounds():
        return views_bounds(where())

    def watch(m: QMenu) -> None:
        if getattr(m, "_kept_in_views", False):
            return
        m._kept_in_views = True
        m.installEventFilter(_KeepInViews(m, bounds, _menu_anchor))
        m.aboutToShow.connect(lambda m=m: [
            watch(a.menu()) for a in m.actions()
            if isinstance(a.menu(), QMenu)])

    watch(menu)
    return menu


# ---- a row lit as the menu's entries -----------------------------------------
class MenuRowHighlight:
    """For a row of widgets that is an entry of ``self.menu`` and opens
    ``self.list_menu`` beside it: lit while the pointer is over it or while
    that list is shown — as a submenu's entry stays lit while its submenu
    is open — in the colours the theme gives a menu's selected entry.

    Call :meth:`watch_list` once ``list_menu`` exists, and
    :meth:`open_beside` to open it."""

    menu: QMenu
    list_menu: QMenu
    _list_open = False
    _lit_shown = None

    def watch_list(self) -> None:
        self.setAttribute(  # type: ignore[attr-defined]
            Qt.WidgetAttribute.WA_Hover, True)
        self.list_menu.aboutToShow.connect(lambda: self._set_list_open(True))
        self.list_menu.aboutToHide.connect(
            lambda: self._set_list_open(False))

    def _set_list_open(self, on: bool) -> None:
        self._list_open = on
        self.relight()

    def is_lit(self) -> bool:
        """Lit: hovered, or its list open."""
        return bool(self.isEnabled()  # type: ignore[attr-defined]
                    and (self._list_open
                         or self.underMouse()))  # type: ignore[attr-defined]

    def relight(self) -> None:
        """Its names in the selected entry's text colour while lit, the
        menu's own otherwise; and painted again."""
        lit = self.is_lit()
        if lit != self._lit_shown:
            self._lit_shown = lit
            from views.theme import menu_selected_colours
            text = menu_selected_colours()[1]
            for label in self.findChildren(QLabel):  # type: ignore
                pal = QPalette()
                if lit:
                    pal = QPalette(label.palette())
                    pal.setColor(QPalette.ColorRole.WindowText, text)
                label.setPalette(pal)
        self.update()  # type: ignore[attr-defined]

    def open_beside(self, bounds: QRect | None) -> None:
        """Its list beside the row, inside ``bounds``."""
        if self.list_menu.isVisible():
            return
        row = QRect(self.mapToGlobal(QPoint(0, 0)),  # type: ignore
                    self.size())  # type: ignore[attr-defined]
        # Beside the whole menu (see _menu_anchor), level with the row.
        frame = self.menu.frameGeometry()
        beside = QRect(QPoint(frame.left(), row.top()),
                       QSize(frame.width(), row.height()))
        self.list_menu.popup(place_popup(self.list_menu, beside, bounds))

    def paint_highlight(self) -> None:
        """The selected entry's background under the row's widgets
        (views/theme.py: menu_selected_colours). Filled, not drawn by the
        menu's style: a menu entry drawn with it from here crashed Qt as
        the program ended."""
        if not self.is_lit():
            return
        from views.theme import menu_selected_colours
        painter = QPainter(self)  # type: ignore[arg-type]
        painter.fillRect(self.rect(),  # type: ignore[attr-defined]
                         menu_selected_colours()[0])
        painter.end()

    def enterEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().enterEvent(ev)  # type: ignore[misc]
        self.relight()

    def leaveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().leaveEvent(ev)  # type: ignore[misc]
        self.relight()

    def paintEvent(self, ev) -> None:  # noqa: N802 — Qt override
        self.paint_highlight()
        super().paintEvent(ev)  # type: ignore[misc]
