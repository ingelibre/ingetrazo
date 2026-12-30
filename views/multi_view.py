# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Several views of the model at once: one, two (side by side, or one
wider), three, or four — Top, Perspective, Front and Right.

The views button offers the layouts as small drawings of their panes
(:class:`LayoutPicker`), as a desktop offers to tile its windows.

Each project tab has its own grid (``MainWindow._view_grid_of``), made
the first time that project asks for more than one view: the project's
viewport moves into it once — into the slot of the tab, the way an
extension puts its own widget there (``Document.stand_in``) — and stays;
going back to one view only hides the other cells. The window's viewport
is the Perspective view; the three others are made with the grid and
only hidden afterwards. A project opens in its one 3D view, and each tab
keeps its layout, the view filling the area and the extra views' cameras.

The extra views draw the same document with the same undo history: what
is drawn, selected or undone in one shows in the four. Each picks up the
window's tool when the mouse comes in, and its readouts (typed value,
measurement, coordinates) and document changes reach the window through
the main viewport's signals, as if it had happened there. Each cell has a
small title that opens a menu: first the entry that fills the work area with
that view and, then, brings the others back (Ctrl+Space does the same), under
it the view's own Style and Perspective (parallel, perspective, two-point),
then the standard views, and last Lock: its orbit, pan or zoom, one or more
(#1772: a Top view that never turns but still pans and zooms), or the whole
view, which keeps its camera where it is. The label then says so: «Top (orbit
locked)», «Right (locked)».

Under the first entry, «Open in a separate window» takes an extra view to a
window of its own — for a second monitor — and the others share the grid;
there its label offers «Return to the main window», as closing the window does.
It keeps working as in the grid (:class:`DetachedViewWindow`); the window
hides and shows with its project's tab, and where it was is remembered by
project file (:func:`remember_detached`). The window's own view stays: see
:class:`ViewGrid`.

A line between the views drags alone (with four views the two halves of the
cross part ways); near a crossing a square with arrows drags the lines meeting
there as one block. A guide shows where they will land, they stick to the middle
of the views (a line also to its other half), and Esc leaves them as they were.
"""
from __future__ import annotations

from PySide6.QtCore import (QEvent, QLine, QObject, QPoint, QPointF, QRectF,
                            QSettings, QSize, Qt, Signal)
from PySide6.QtGui import QColor, QCursor, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QMenu,
                               QSizePolicy, QSplitter, QSplitterHandle,
                               QToolButton, QVBoxLayout, QWidget)

from core.camera import LOCK_PARTS
from core.i18n import tr

#: (key, label) of the standard views a cell can show.
VIEWS = (
    ("top", "Top"), ("front", "Front"), ("right", "Right"),
    ("back", "Back"), ("left", "Left"), ("bottom", "Bottom"),
    ("iso", "Isometric"), ("perspective", "Perspective"),
)

#: (mode, label) of the projections a view's label offers, as the window's
#: projection buttons name them.
PROJECTIONS = (
    ("parallel", "Parallel Projection"), ("perspective", "Perspective"),
    ("two_point", "Two-Point Perspective"),
    ("oblique", "Oblique Projection"),
)

#: The view each cell starts in, by cell (row-major).
DEFAULTS = ("top", "perspective", "front", "right")

#: The parts of a view its label's Lock menu holds one by one (#1772),
#: with their entries; the whole view locked holds the three.
LOCK_PART_ENTRIES = (("orbit", "Orbiting"), ("pan", "Panning"),
                     ("zoom", "Zooming"))

#: The label of a view with some parts locked, by the parts (in
#: :data:`LOCK_PARTS` order): «Top (orbit locked)».
PART_LABELS = {
    ("orbit",): "{name} (orbit locked)",
    ("pan",): "{name} (pan locked)",
    ("zoom",): "{name} (zoom locked)",
    ("orbit", "pan"): "{name} (orbit and pan locked)",
    ("orbit", "zoom"): "{name} (orbit and zoom locked)",
    ("pan", "zoom"): "{name} (pan and zoom locked)",
}


_CAMERA_FIELDS = ("distance", "yaw", "pitch", "fov_deg", "perspective",
                  "two_point")


def _camera_state(cam) -> dict:
    t = cam.target
    out = {"target": (t.x(), t.y(), t.z())}
    for k in _CAMERA_FIELDS:
        out[k] = getattr(cam, k)
    if hasattr(cam, "lens_dict"):
        out["lens"] = cam.lens_dict()
    return out


def _apply_camera_state(cam, state: dict) -> None:
    from PySide6.QtGui import QVector3D
    cam.target = QVector3D(*state["target"])
    for k in _CAMERA_FIELDS:
        if k in state:
            setattr(cam, k, state[k])
    if hasattr(cam, "apply_lens") and "lens" in state:
        cam.apply_lens(state["lens"])


#: The view's name as a small label over its top-left corner (not a strip
#: above it), covering as little of the view as it can: small, no arrow, dark
#: and faint until hovered, in the accent colour for the view being worked in
#: — with black text when the accent is a light one (White, Light grey), and
#: a thin mid-grey edge (not black), so that a white or grey label still
#: reads as one on a white sky. Every view's label is drawn by this one
#: sheet, the window's view as the others: only the colours tell the active
#: one.
_CHIP = """
QToolButton#viewChip {{
    background: rgba(32, 36, 42, 0.45); color: white;
    border: 1px solid transparent; border-radius: 2px; padding: 0px 3px;
    font-size: 8pt;
}}
QToolButton#viewChip::menu-indicator {{ image: none; width: 0px; }}
QToolButton#viewChip:hover {{ background: rgba(32, 36, 42, 0.82); }}
QToolButton#viewChip[active="true"] {{
    background: rgb({accent_rgb}); color: {accent_text};
    border-color: rgb(150, 154, 160);
}}
"""


class _CellHeader(QToolButton):
    """The cell's title, a small label over the view's corner: a click opens
    its menu, to fill the work area with the cell (and back), change its
    view or its style, or lock it."""

    #: Distance (px) from the view's top-left corner.
    MARGIN = 2

    def __init__(self, cell) -> None:
        super().__init__(cell)
        self._cell = cell
        self.setObjectName("viewChip")
        self.setProperty("active", False)
        self.setPopupMode(QToolButton.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.setCursor(Qt.PointingHandCursor)
        from views.theme import style
        style(self, _CHIP)
        self.setToolTip(tr("Maximize this view, change it or its style, "
                           "or lock it"))
        # Filled as it opens: the window's own view actions (Camera menu,
        # Views bar) stay the only ones with those names, for the shortcut
        # editor and the command search.
        menu = QMenu(self)
        menu.aboutToShow.connect(self._fill)
        # It and its submenus («Style», «Perspective») open inside the
        # views, never over the command and help bar (views/menu_rows.py).
        from views.menu_rows import keep_in_views
        keep_in_views(menu, self)
        self.setMenu(menu)

    def sizeHint(self):  # noqa: N802 — Qt override
        """As wide as its name: Qt keeps room for the arrow it no longer has;
        as tall as a line of it and its thin edge, no more."""
        self.ensurePolished()
        hint = super().sizeHint()
        fm = self.fontMetrics()
        hint.setWidth(fm.horizontalAdvance(self.text()) + 10)
        hint.setHeight(min(hint.height(), fm.height() + 4))
        return hint

    def _made_whole(self) -> bool:
        """What the menu made the first time is all still there. Should Qt
        ever take a submenu or the guides' row away (it did, once, when a
        view came back from its own window), the menu is made again rather
        than raise on dead objects at every opening."""
        from shiboken6 import isValid
        held = [getattr(self, n, None) for n in (
            "_maximize_action", "_style_menu", "_projection_menu",
            "_lock_menu", "_lock_action")]
        row = getattr(getattr(self, "_composition_action", None), "row", None)
        if row is not None:
            held += [row, *row.guide_actions.values()]
        return all(o is not None and isValid(o) for o in held)

    def _fill(self) -> None:
        menu = self.menu()
        if menu.actions() and not self._made_whole():
            menu.clear()
            self.__dict__.pop("_composition_action", None)
        if not menu.actions():
            self._maximize_action = menu.addAction("")
            self._maximize_action.triggered.connect(
                lambda _c=False: self._cell.grid.toggle_maximized(self._cell))
            # Under it, this view to the window's own, the one with all the
            # controls (and back)…
            self._main_action = menu.addAction(tr("Make this the main view"))
            self._main_action.triggered.connect(
                lambda _c=False: self._cell.grid.make_main(self._cell))
            # The same from the main view: which of the others comes here,
            # in the grid or out in a window.
            self._swap_menu = menu.addMenu(tr("Swap with"))
            self._swap_menu.aboutToShow.connect(self._fill_swap)
            # …the view in a window of its own (a second monitor) and back…
            self._detach_action = menu.addAction("")
            self._detach_action.triggered.connect(
                lambda _c=False: self._cell.grid.toggle_detached(self._cell))
            # …and all the other views together in one.
            self._others_action = menu.addAction("")
            self._others_action.triggered.connect(
                lambda _c=False: self._cell.grid.toggle_others())
            # Right under it, how the view is drawn: its style and its
            # projection, each this view's alone.
            self._style_menu = menu.addMenu(tr("Style"))
            self._style_menu.aboutToShow.connect(self._fill_styles)
            self._projection_menu = menu.addMenu(tr("Perspective"))
            self._projection_menu.aboutToShow.connect(self._fill_projections)
            menu.addSeparator()
            self._view_actions = []
            for key, label in VIEWS:
                act = menu.addAction(tr(label))
                act.triggered.connect(
                    lambda _c=False, k=key: self._cell.pick_view(k))
                self._view_actions.append(act)
            menu.addSeparator()
            # Lock ▸ Orbit, Pan, Zoom, each on its own, and the whole view
            # (#1772): a Top view that never turns but still pans and zooms.
            self._lock_menu = menu.addMenu(tr("Lock"))
            self._part_actions = {}
            for part, label in LOCK_PART_ENTRIES:
                act = self._lock_menu.addAction(tr(label))
                act.setCheckable(True)
                act.triggered.connect(
                    lambda on, p=part: self._cell.set_part_locked(p, on))
                self._part_actions[part] = act
            self._lock_menu.addSeparator()
            self._lock_action = self._lock_menu.addAction(tr("Whole view"))
            self._lock_action.setCheckable(True)
            self._lock_action.triggered.connect(self._cell.set_locked)
            # The composition guides of THIS view (its tick box) and the
            # list, as in the scene row's menus (views/scene_tabs.py).
            if self._cell.viewport is not None:
                from views.scene_tabs import CompositionGuidesAction
                menu.addSeparator()
                views = getattr(self.window(), "shown_viewports", None)
                self._composition_action = CompositionGuidesAction(
                    self._cell.viewport, menu, views)
                menu.addAction(self._composition_action)
        row = getattr(getattr(self, "_composition_action", None), "row", None)
        if row is not None:
            row.sync()
        # The key only shown, after a tab, so that people learn it: the
        # window's action is the one that holds it.
        text = self._cell.maximize_label()
        act = getattr(self.window(), "_act_maximize_view", None)
        if act is not None and not act.shortcut().isEmpty():
            text += "\t" + act.shortcut().toString(QKeySequence.NativeText)
        self._maximize_action.setText(text)
        grid = self._cell.grid
        out = grid.is_detached(self._cell)
        # A view in a window of its own fills that window: the window's own
        # maximize and F11 do that there.
        self._maximize_action.setEnabled(not out)
        self._detach_action.setText(tr("Return to the main window") if out
                                    else tr("Open in a separate window"))
        self._detach_action.setVisible(out or grid.can_detach(self._cell))
        own = self._cell.viewport is grid.main
        self._main_action.setVisible(not own and self._cell.viewport is not None
                                     and grid.is_enabled())
        self._swap_menu.menuAction().setVisible(
            own and bool(grid.swap_candidates()))
        together = grid.group_window() is not None
        self._others_action.setText(
            tr("Return the other views to the main window") if together
            else tr("Open the other views in a separate window"))
        # Out there, «Return to the main window» brings them all back.
        self._others_action.setVisible(
            (together and own) or (not together and grid.can_detach_others()))
        # A view whose orbit is locked keeps looking the same way: no other
        # view or projection to pick.
        turns = not self._cell.part_locked("orbit")
        for act in self._view_actions:
            act.setEnabled(turns)
        self._projection_menu.menuAction().setEnabled(turns)
        parts = self._cell.locked_parts()
        for part, act in self._part_actions.items():
            act.setChecked(part in parts)
        self._lock_action.setChecked(self._cell.is_locked())
        self._style_menu.menuAction().setEnabled(
            hasattr(self.window(), "_apply_display_style"))

    def _fill_swap(self) -> None:
        """The other views by name: the one picked trades places with the
        main view, as «Make this the main view» does from it."""
        menu = self._swap_menu
        menu.clear()
        grid = self._cell.grid
        cells = grid.swap_candidates()
        # Two views by the same name (Perspective picked in a view, then
        # the main Perspective traded into another) were two entries
        # alike: each gets its number, in the views' order.
        names = [c.header.text() for c in cells]
        nth = {}
        for cell, name in zip(cells, names):
            if names.count(name) > 1:
                nth[name] = nth.get(name, 0) + 1
                name = f"{name} {nth[name]}"
            if cell.detached_window is not None:
                name = tr("{name} (separate window)", name=name)
            act = menu.addAction(name)
            act.triggered.connect(
                lambda _c=False, c=cell: grid.make_main(c))

    def _fill_projections(self) -> None:
        """Parallel, perspective or two-point, the view's own one checked:
        as the projection buttons with this view active."""
        menu = self._projection_menu
        menu.clear()
        current = self._cell.projection_mode()
        for mode, label in PROJECTIONS:
            act = menu.addAction(tr(label))
            act.setCheckable(True)
            act.setChecked(mode == current)
            act.triggered.connect(
                lambda _c=False, m=mode: self._cell.pick_projection(m))

    def _fill_styles(self) -> None:
        """The built-in styles, the view's own one checked: picked here, it
        is this view's alone, as from Camera ▸ Style with the view active."""
        from core.style import BUILTIN_STYLES
        menu = self._style_menu
        menu.clear()
        current = self._cell.style_name()
        for preset in BUILTIN_STYLES:
            act = menu.addAction(tr(preset.name))
            act.setCheckable(True)
            act.setChecked(preset.name == current)
            act.triggered.connect(
                lambda _c=False, p=preset: self._cell.pick_style(p))

    def set_active(self, on: bool) -> None:
        if bool(self.property("active")) == bool(on):
            return
        self.setProperty("active", bool(on))
        self.style().unpolish(self)
        self.style().polish(self)


class ViewCell(QWidget):
    """A view of the four: the viewport filling it and its name as a small
    label over the corner."""

    def __init__(self, grid, index: int, viewport=None) -> None:
        super().__init__()
        self.grid = grid
        self.index = index
        self.view = DEFAULTS[index]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # Not in the layout: it floats over the viewport's corner.
        self.header = _CellHeader(self)
        self.header.setVisible(False)
        self.viewport = None
        #: The window of its own it is in (:class:`DetachedViewWindow`), or
        #: None while it is in the grid.
        self.detached_window = None
        #: Its place in the column meanwhile (a hidden widget).
        self.placeholder = None
        if viewport is not None:
            self.set_viewport(viewport)

    def set_viewport(self, vp) -> None:
        self.viewport = vp
        vp.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.layout().addWidget(vp, 1)
        # Taken out of the window's stack of projects it comes in hidden
        # (the stack hides what it lets go): shown with its cell.
        vp.show()
        vp.installEventFilter(self)
        self._label()
        self.header.raise_()

    def _label(self) -> None:
        name = tr(dict(VIEWS).get(self.view, self.view))
        if self.is_locked():
            name = tr("{name} (locked)", name=name)
        else:
            parts = self.locked_parts()
            if parts:
                key = PART_LABELS[tuple(p for p in LOCK_PARTS if p in parts)]
                name = tr(key, name=name)
        self.header.setText(name)
        self._place_header()
        if self.detached_window is not None:
            self.detached_window.sync_title()

    # ---- lock and style ------------------------------------------------------
    def is_locked(self) -> bool:
        """Whether the whole view is locked (Lock ▸ Whole view)."""
        vp = self.viewport
        return vp is not None and bool(getattr(vp.camera, "locked", False))

    def part_locked(self, part: str) -> bool:
        """Whether ``part`` (orbit, pan or zoom) is held, on its own or
        with the whole view."""
        vp = self.viewport
        return vp is not None and part in self.locked_parts()

    def locked_parts(self) -> frozenset:
        """The parts held: all three when the whole view is locked."""
        vp = self.viewport
        if vp is None:
            return frozenset()
        if self.is_locked():
            return frozenset(LOCK_PARTS)
        return frozenset(getattr(vp.camera, "lock_parts", ()))

    def set_locked(self, on: bool) -> None:
        """Lock the view's camera where it is (or free it): see
        :attr:`core.camera.OrbitCamera.locked`. Either way the parts
        locked on their own go: the whole view holds them all."""
        vp = self.viewport
        if vp is None:
            return
        cam = vp.camera
        if self.is_locked() == bool(on) and not cam.lock_parts:
            return
        cam.locked = bool(on)
        cam.set_lock_parts(())
        self._label()

    def set_part_locked(self, part: str, on: bool) -> None:
        """Lock (or free) one part of the view (#1772): orbit, pan or
        zoom. The three together are the whole view locked; freeing one
        of a whole locked view keeps the other two."""
        vp = self.viewport
        if vp is None or part not in LOCK_PARTS:
            return
        parts = set(self.locked_parts())
        if on:
            parts.add(part)
        else:
            parts.discard(part)
        cam = vp.camera
        if parts == set(LOCK_PARTS):
            cam.set_lock_parts(())
            cam.locked = True
        else:
            cam.locked = False
            cam.set_lock_parts(parts)
        self._label()

    def style_name(self):
        """The name of the style this view shows (None: not known yet)."""
        vp = self.viewport
        if vp is None:
            return None
        style = (vp._view_style() if hasattr(vp, "_view_style")
                 else getattr(vp, "view_style", None))
        return getattr(style, "name", None)

    def projection_mode(self):
        vp = self.viewport
        return None if vp is None else vp.camera.projection_mode()

    def pick_projection(self, mode: str) -> None:
        """Draw this view in ``mode`` (:data:`PROJECTIONS`): it becomes the
        view worked in, and the window's projection buttons follow it."""
        vp = self.viewport
        if vp is None or self.part_locked("orbit"):
            return
        self.grid.set_active_cell(self)
        setter = getattr(self.window(), "_set_projection", None)
        if setter is not None:
            setter(mode)
        else:
            vp.set_projection(mode)
        vp.update()

    def pick_style(self, preset) -> None:
        """Show ``preset`` in this view only: it becomes the view worked in,
        and the window gives it the style as Camera ▸ Style would."""
        self.grid.set_active_cell(self)
        win = self.window()
        apply = getattr(win, "_apply_display_style", None)
        if apply is not None:
            apply(preset)

    def _place_header(self) -> None:
        h = self.header
        h.adjustSize()
        h.move(h.MARGIN, h.MARGIN)
        h.raise_()

    def maximize_label(self) -> str:
        return (tr("Restore") if self.grid.maximized_index() == self.index
                else tr("Maximize"))

    def resizeEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(ev)
        self._place_header()

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802 — Qt override
        if obj is not self.viewport:
            return False
        kind = ev.type()
        if kind in (QEvent.Enter, QEvent.MouseMove, QEvent.MouseButtonPress):
            self.grid.set_tool_view(obj)
        # The view clicked or given the keyboard is the one worked in.
        if kind in (QEvent.MouseButtonPress, QEvent.FocusIn):
            self.grid.set_active_cell(self)
        if self.detached_window is not None:
            return False        # no lines nor crossings out there
        if kind == QEvent.MouseMove and ev.buttons() == Qt.NoButton:
            self.grid.pointer_moved(ev.globalPosition().toPoint())
        elif kind == QEvent.Leave:
            self.grid.pointer_moved(QCursor.pos())
        return False

    def pick_view(self, key: str) -> None:
        """The user's own pick for this cell: layouts leave it alone."""
        self.picked = True
        self.show_view(key)

    def show_view(self, key: str) -> None:
        if self.part_locked("orbit"):
            return                  # orbit locked: it keeps its view and name
        self.view = key
        self._label()
        vp = self.viewport
        if vp is None:
            return
        cam = vp.camera
        if key == "perspective":
            cam.perspective = True
            cam.set_view("iso")
        else:
            cam.perspective = key == "iso"
            cam.set_view(key)
        vp.update()


class _FollowWindow(QObject):
    """On an extra view: the window's tool and navigation mode come along
    as the mouse or a key arrives."""

    def __init__(self, grid) -> None:
        super().__init__(grid)
        self._grid = grid

    _EVENTS = frozenset((QEvent.Enter, QEvent.MouseButtonPress,
                         QEvent.MouseMove, QEvent.KeyPress, QEvent.Wheel))

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802 — Qt override
        if ev.type() in self._EVENTS:
            main = self._grid.main
            changed = False
            if obj.active_tool is not main.active_tool:
                obj.active_tool = main.active_tool
                changed = True
            if obj.nav_mode != main.nav_mode:
                obj.nav_mode = main.nav_mode
                changed = True
            # The pointer comes along too: the magnifier, the orbit or pan
            # hand, or the tool's icon — not the one the view had before.
            if changed:
                if obj.nav_mode is not None:
                    obj._apply_nav_cursor()
                else:
                    obj.unsetCursor()
                    obj._apply_tool_cursor()
        return False


#: The layouts the views button offers: key, label, and the cells shown,
#: column by column (cell 1 is the window's own viewport, Perspective).
#: The columns' widths are relative.
#: In the picker's order: one view always first, then the rest from the
#: most used to the least.
LAYOUTS = (
    ("single", "One view", ((1,),), (1,)),
    ("four", "Four views", ((0, 2), (1, 3)), (1, 1)),
    ("two", "Two views", ((0,), (1,)), (1, 1)),
    ("three", "Three views", ((1,), (0, 2)), (1, 1)),
    ("two_stacked", "Two views, one above the other", ((1, 3),), (1,)),
    ("three_mirror", "Three views, the large one on the right",
     ((0, 2), (1,)), (1, 1)),
    ("two_wide", "Two views, one wider", ((1,), (0,)), (2, 1)),
)

#: The view a cell takes in a layout, while the user has not picked one
#: for it: one above the other, the plan goes under the 3D view.
LAYOUT_VIEWS = {"two_stacked": {3: "top"}}
LAYOUT_KEYS = tuple(k for k, *_ in LAYOUTS)


def _layout_cells(key: str) -> set:
    """The cells layout ``key`` shows."""
    spec = next((l for l in LAYOUTS if l[0] == key), LAYOUTS[0])
    return {i for col in spec[2] for i in col}


class _LayoutButton(QToolButton):
    """One layout in the picker: its views drawn as panes."""

    #: Where each layout's panes sit, in a 0–1 square (x, y, w, h).
    PANES = {
        "single": ((0, 0, 1, 1),),
        "two": ((0, 0, .5, 1), (.5, 0, .5, 1)),
        "two_wide": ((0, 0, .64, 1), (.64, 0, .36, 1)),
        "two_stacked": ((0, 0, 1, .5), (0, .5, 1, .5)),
        "three": ((0, 0, .5, 1), (.5, 0, .5, .5), (.5, .5, .5, .5)),
        "three_mirror": ((0, 0, .5, .5), (0, .5, .5, .5), (.5, 0, .5, 1)),
        "four": ((0, 0, .5, .5), (.5, 0, .5, .5), (0, .5, .5, .5),
                 (.5, .5, .5, .5)),
    }

    def __init__(self, key: str, label: str, parent=None) -> None:
        super().__init__(parent)
        self.key = key
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setToolTip(tr(label))
        self.setAccessibleName(tr(label))
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(QSize(76, 56))

    def paintEvent(self, _ev) -> None:  # noqa: N802 — Qt override
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPen
        from views.theme import accent_color
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        ink = QColor(pal.color(pal.ColorRole.WindowText))
        accent = accent_color()
        hot = self.underMouse() or self.hasFocus()
        if self.isChecked() or hot:
            back = QColor(accent)
            back.setAlpha(60 if self.isChecked() else 30)
            p.setPen(Qt.NoPen)
            p.setBrush(back)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        box = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        gap = 3.0
        fill = QColor(ink)
        fill.setAlpha(40)
        edge = QColor(accent if self.isChecked() else ink)
        edge.setAlpha(255 if self.isChecked() else 140)
        p.setPen(QPen(edge, 1.2))
        p.setBrush(fill)
        for x, y, w, h in self.PANES[self.key]:
            r = QRectF(box.x() + x * box.width(), box.y() + y * box.height(),
                       w * box.width(), h * box.height())
            p.drawRoundedRect(r.adjusted(gap / 2, gap / 2, -gap / 2, -gap / 2),
                              3, 3)
        p.end()


class LayoutPicker(QFrame):
    """The views button's popup: one, two, three or four views, drawn as
    panes; a click picks one for the active document."""

    chosen = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.Popup)
        self.setObjectName("layoutPicker")
        self.setFrameShape(QFrame.StyledPanel)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.buttons = {}
        for key, label, _cols, _w in LAYOUTS:
            b = _LayoutButton(key, label, self)
            b.clicked.connect(lambda _c=False, k=key: self._pick(k))
            lay.addWidget(b)
            self.buttons[key] = b

    def show_for(self, current: str, anchor) -> None:
        """Pop up under ``anchor`` with ``current`` marked."""
        for key, b in self.buttons.items():
            b.setChecked(key == current)
        self.adjustSize()
        from PySide6.QtCore import QPoint
        self.move(anchor.mapToGlobal(QPoint(0, anchor.height() + 2)))
        self.show()
        self.buttons[current].setFocus()

    def _pick(self, key: str) -> None:
        self.hide()
        self.chosen.emit(key)


#: How near (px) a dragged line sticks to the middle of the views or to its
#: other half.
DIVIDER_SNAP_PX = 16


def _divider_snap_px() -> int:
    """``views/divider_snap_px`` in the settings, or :data:`DIVIDER_SNAP_PX`."""
    try:
        return max(0, int(QSettings().value("views/divider_snap_px",
                                            DIVIDER_SNAP_PX)))
    except (TypeError, ValueError):
        return DIVIDER_SNAP_PX


def _stick(wanted: int, low: int, high: int, targets) -> tuple:
    """(where a line lands, whether it stuck) for a wished place, kept inside
    ``low``..``high``; the nearest of ``targets`` within the tolerance wins."""
    wanted = min(max(wanted, low), max(low, high))
    near = [t for t in targets if low <= t <= high
            and abs(wanted - t) <= _divider_snap_px()]
    if near:
        return min(near, key=lambda t: abs(wanted - t)), True
    return wanted, False


class _EscCancelsDrag(QObject):
    """On the application during a drag: Esc is the drag's, ahead of the
    window's filters and shortcuts."""

    def __init__(self, grid) -> None:
        super().__init__(grid)
        self._grid = grid

    def eventFilter(self, _obj, ev) -> bool:  # noqa: N802 — Qt override
        kind = ev.type()
        if (kind not in (QEvent.KeyPress, QEvent.KeyRelease,
                         QEvent.ShortcutOverride)
                or ev.key() != Qt.Key_Escape):
            return False
        if kind == QEvent.ShortcutOverride:
            ev.accept()
        elif kind == QEvent.KeyPress:
            self._grid.cancel_drag()
        return True


class _DividerGuide(QWidget):
    """Over the grid during a drag: where the lines will land, dashed while
    one is sticking."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self.lines = []

    def show_lines(self, lines) -> None:
        """``lines``: (QLine in the grid's coordinates, sticking)."""
        self.lines = lines
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802 — Qt override
        from views.theme import accent_color
        p = QPainter(self)
        for line, snapped in self.lines:
            p.setPen(QPen(QColor(32, 36, 42, 150), 4))
            p.drawLine(line)
            pen = QPen(accent_color(), 2)
            if snapped:
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.drawLine(line)
        p.end()


class _ViewSplitterHandle(QSplitterHandle):
    """A line between views: it drags alone. A guide shows where it will land,
    it sticks to the middle of the views and to its other half, Esc leaves it
    where it was, and only releasing the mouse moves it."""

    def __init__(self, orientation, splitter) -> None:
        super().__init__(orientation, splitter)
        self.setCursor(Qt.SizeHorCursor if orientation == Qt.Horizontal
                       else Qt.SizeVerCursor)
        self.setMouseTracking(True)         # the crossing's square, nearby
        self._drag_offset = None
        self._landing = None

    def _grid(self):
        return self.splitter().view_grid

    def along(self, point: QPoint) -> int:
        return (point.x() if self.orientation() == Qt.Horizontal
                else point.y())

    def thickness(self) -> int:
        return (self.width() if self.orientation() == Qt.Horizontal
                else self.height())

    def limits(self) -> tuple:
        """How far the line may go, keeping the two views beside it their
        least room."""
        s = self.splitter()
        i = s.indexOf(self)
        before, after = s.widget(i - 1), s.widget(i)
        horizontal = self.orientation() == Qt.Horizontal
        least = ((lambda w: max(w.minimumWidth(), w.minimumSizeHint().width()))
                 if horizontal else
                 (lambda w: max(w.minimumHeight(),
                                w.minimumSizeHint().height())))
        end = self.along(after.pos()) + (after.width() if horizontal
                                         else after.height())
        return (self.along(before.pos()) + least(before),
                end - least(after) - self.thickness())

    def middle(self) -> int:
        s = self.splitter()
        extent = (s.width() if self.orientation() == Qt.Horizontal
                  else s.height())
        return (extent - self.thickness()) // 2

    def other_half(self):
        """The line that continues this one in the column beside, if both
        columns show two views."""
        grid = self._grid()
        s = self.splitter()
        if s not in (grid.col_a, grid.col_b):
            return None
        other = grid.col_b if s is grid.col_a else grid.col_a
        return other.handle(1) if grid.shows_two(other) else None

    def line_at(self, at: int) -> QLine:
        """The line landed at ``at``, in the grid's coordinates."""
        s = self.splitter()
        o = s.mapTo(self._grid(), QPoint(0, 0))
        c = at + self.thickness() // 2
        if self.orientation() == Qt.Horizontal:
            return QLine(o.x() + c, o.y(), o.x() + c, o.y() + s.height())
        return QLine(o.x(), o.y() + c, o.x() + s.width(), o.y() + c)

    def move_to(self, at: int) -> None:
        s = self.splitter()
        i = s.indexOf(self)
        sizes = s.sizes()
        total = sizes[i - 1] + sizes[i]
        first = at - self.along(s.widget(i - 1).pos())
        sizes[i - 1], sizes[i] = first, total - first
        s.setSizes(sizes)

    def _show_landing(self, global_pos: QPoint) -> None:
        s = self.splitter()
        low, high = self.limits()
        targets = [self.middle()]
        other = self.other_half()
        if other is not None:
            targets.append(other.y())
        self._landing, snapped = _stick(
            self.along(s.mapFromGlobal(global_pos)) - self._drag_offset,
            low, high, targets)
        self._grid().divider_guide.show_lines(
            [(self.line_at(self._landing), snapped)])

    def cancel(self) -> None:
        self._drag_offset = None
        self._landing = None

    def mousePressEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if ev.button() != Qt.LeftButton:
            ev.ignore()
            return
        self._drag_offset = self.along(ev.position().toPoint())
        self._grid().begin_drag(self)
        self._show_landing(ev.globalPosition().toPoint())
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._drag_offset is not None:
            self._show_landing(ev.globalPosition().toPoint())
        elif ev.buttons() == Qt.NoButton:
            self._grid().pointer_moved(ev.globalPosition().toPoint())
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._drag_offset is not None:
            at = self._landing
            self.cancel()
            self._grid().end_drag()
            self.move_to(at)
        ev.accept()

    def mouseDoubleClickEvent(self, ev) -> None:  # noqa: N802 — Qt override
        ev.accept()


class _CrossHandle(QWidget):
    """The square with four arrows on a crossing of the lines, there while the
    pointer is near it: it drags the lines that meet there as one block."""

    #: Its side, and how near (px) the pointer brings it.
    SIDE = 22
    NEAR = 18

    def __init__(self, grid) -> None:
        super().__init__(grid)
        self._grid = grid
        self.setFixedSize(self.SIDE, self.SIDE)
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip(tr("Drag: move these views' lines together"))
        self.hide()
        self._drag_offset = None
        self._landing = None

    def centre(self) -> QPoint:
        return self.pos() + QPoint(self.SIDE // 2, self.SIDE // 2)

    def place(self, centre: QPoint) -> None:
        self.move(centre - QPoint(self.SIDE // 2, self.SIDE // 2))
        self.show()
        self.raise_()

    def paintEvent(self, _ev) -> None:  # noqa: N802 — Qt override
        from views.theme import accent_color
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(accent_color() if self._drag_offset is not None
                   else QColor(32, 36, 42, 215))
        p.drawRoundedRect(self.rect(), 3, 3)
        p.translate(self.width() / 2, self.height() / 2)
        p.setBrush(QColor("white"))
        for _ in range(4):
            p.drawRect(QRectF(-1, -6, 2, 6))
            p.drawPolygon([QPointF(0, -9), QPointF(-3.5, -5), QPointF(3.5, -5)])
            p.rotate(90)
        p.end()

    def _show_landing(self, global_pos: QPoint) -> None:
        grid = self._grid
        at = grid.mapFromGlobal(global_pos) - self._drag_offset
        column = grid.columns.handle(1)
        low, high = column.limits()
        x = column.along(grid.columns.mapFrom(grid, at)) - column.thickness() // 2
        x, x_stuck = _stick(x, low, high, [column.middle()])
        rows = grid.row_lines()
        low = max(r.limits()[0] for r in rows)
        high = min(r.limits()[1] for r in rows)
        first = rows[0]
        y = first.along(first.splitter().mapFrom(grid, at)) - first.thickness() // 2
        y, y_stuck = _stick(y, low, high, [first.middle()])
        self._landing = (x, y)
        grid.divider_guide.show_lines(
            [(column.line_at(x), x_stuck)]
            + [(self._row_guide(r, x, y), y_stuck) for r in rows])
        self.place(QPoint(column.line_at(x).x1(), first.line_at(y).y1()))

    def _row_guide(self, row, x: int, y: int) -> QLine:
        """``row``'s guide at ``y``, reaching the column line at ``x`` (where
        it will be, not where it is): the guide draws the views as they will
        be, with no stub left over from the old crossing."""
        grid = self._grid
        line = row.line_at(y)
        left = grid.columns.mapTo(grid, QPoint(x, 0)).x()
        right = left + grid.columns.handle(1).thickness()
        if row.splitter() is grid.columns.widget(0):
            line.setP2(QPoint(left, line.y2()))
        else:
            line.setP1(QPoint(right, line.y1()))
        return line

    def cancel(self) -> None:
        self._drag_offset = None
        self._landing = None
        self.update()

    def mousePressEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if ev.button() != Qt.LeftButton:
            ev.ignore()
            return
        self._drag_offset = (self._grid.mapFromGlobal(
            ev.globalPosition().toPoint()) - self.centre())
        self._grid.begin_drag(self)
        self._show_landing(ev.globalPosition().toPoint())
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._drag_offset is not None:
            self._show_landing(ev.globalPosition().toPoint())
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._drag_offset is None:
            ev.accept()
            return
        x, y = self._landing
        self.cancel()
        self._grid.end_drag()
        self._grid.columns.handle(1).move_to(x)
        for row in self._grid.row_lines():
            row.move_to(y)
        ev.accept()

    def leaveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._drag_offset is None:
            self._grid.pointer_moved(QCursor.pos())
        super().leaveEvent(ev)


class _ViewSplitter(QSplitter):
    """A splitter of the views' grid, with lines of its own."""

    def __init__(self, orientation, grid) -> None:
        super().__init__(orientation)
        self.view_grid = grid

    def createHandle(self):  # noqa: N802 — Qt override
        return _ViewSplitterHandle(self.orientation(), self)


#: Where the views opened in windows of their own were, and which view was
#: made the main one, by project file (QSettings, JSON):
#: ``{path: {"windows": [{"cell" or "cells", "geometry", "screen"}, …],
#: "main": {"cell", "main", "other"}}}`` — a bare list of windows is read
#: too (the first form).
DETACHED_KEY = "views/detached"

#: How many projects' windows are remembered (the most recent ones).
DETACHED_KEEP = 40


def _detached_store() -> dict:
    import json
    try:
        data = json.loads(str(QSettings().value(DETACHED_KEY, "") or "{}"))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _kept_for(path) -> dict:
    if path is None:
        return {}
    kept = _detached_store().get(str(path))
    if isinstance(kept, list):
        return {"windows": kept}
    return kept if isinstance(kept, dict) else {}


def detached_for(path) -> list:
    """The views of the project ``path`` that were in windows of their own
    when it was last left (closed, or the app quit)."""
    entries = _kept_for(path).get("windows")
    return [e for e in entries if isinstance(e, dict)] \
        if isinstance(entries, list) else []


def main_view_for(path):
    """The view of ``path`` made the main one when it was last left
    (:meth:`ViewGrid.main_swap_state`), or None."""
    main = _kept_for(path).get("main")
    return main if isinstance(main, dict) else None


def remember_detached(path, entries, main=None) -> None:
    """Keep ``entries`` (:meth:`ViewGrid.detached_state`) and ``main``
    (:meth:`ViewGrid.main_swap_state`) for ``path``; neither forgets it.
    Projects never saved have no path and nothing kept."""
    if path is None:
        return
    import json
    data = _detached_store()
    key = str(path)
    data.pop(key, None)
    if entries or main:
        kept = {"windows": list(entries or [])}
        if main:
            kept["main"] = main
        data[key] = kept                # last in: the most recent
    while len(data) > DETACHED_KEEP:
        data.pop(next(iter(data)))
    st = QSettings()
    if data:
        st.setValue(DETACHED_KEY, json.dumps(data))
    else:
        st.remove(DETACHED_KEY)


def _before_viewport_moves(vp) -> None:
    """The viewport is about to change window: its GL context goes (see
    ``MainWindow._before_viewport_moves``)."""
    from views.main_window import MainWindow
    MainWindow._before_viewport_moves(vp)


class DetachedViewWindow(QWidget):
    """A view of the grid in a window of its own, for a second monitor:
    not modal, «project — view» in its title, maximized or full screen
    (F11) as any window. The view keeps its label and menu, which brings
    it back; closing the window does too.

    It belongs to the main window: what the view asks its window
    (``viewport.window()``: the tool, the status bar, the styles…) the
    main window answers, and the main window's shortcuts — the tools'
    keys, Esc, Ctrl+Z… — work here as well (their actions are added to
    this window too, as clean screen does to keep them alive)."""

    #: views/menu_rows.py: the menus of the view stay inside this window.
    is_detached_view_window = True

    def __init__(self, grid, cell, columns=None, widths=None) -> None:
        # The grid as parent: it goes with its project, never left behind;
        # a window of its own, owned by the main window.
        super().__init__(grid, Qt.Window)
        self.__dict__["_main"] = grid.window()
        self._grid = grid
        self._cell = cell
        #: The other views together (:meth:`ViewGrid.detach_others`): their
        #: columns as in the grid, the window's own view left out.
        self.group = columns is not None
        self._cells = ([c for col in columns for c in col]
                       if columns is not None else [cell])
        self._closing = False
        self._placing = False
        self._shared = []
        self._normal_maximized = False
        self.setObjectName("detached_view")
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        if columns is None:
            lay.addWidget(cell)
            cell.show()
        else:
            lay.addWidget(self._build(columns, widths))
        from PySide6.QtGui import QAction
        full = QAction(tr("Full Screen"), self)
        full.setShortcut(QKeySequence("F11"))
        full.setShortcutContext(Qt.WindowShortcut)
        full.triggered.connect(self.toggle_full_screen)
        self.addAction(full)
        self._full_action = full
        self.sync_title()

    def __getattr__(self, name):
        # Only what this widget has not: the main window's (its viewport,
        # status bar, tools, styles…), as for a view in the grid.
        main = self.__dict__.get("_main")
        if main is None or name.startswith("__"):
            raise AttributeError(name)
        return getattr(main, name)

    @property
    def main_window(self):
        return self.__dict__.get("_main")

    def _build(self, columns, widths=None):
        """The views as they stood in the grid: one column, or two side by
        side (as wide as the layout makes them), each with its views one
        above the other, in halves."""
        def column(cells):
            if len(cells) == 1:
                cells[0].show()
                return cells[0]
            split = QSplitter(Qt.Vertical)
            split.setChildrenCollapsible(False)
            for c in cells:
                split.addWidget(c)
                c.show()
            # Shares, not pixels: setSizes scales them to the room.
            split.setSizes([10000] * len(cells))
            return split
        parts = [column(cells) for cells in columns]
        if len(parts) == 1:
            return parts[0]
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        for part in parts:
            split.addWidget(part)
        widths = list(widths or ()) if len(widths or ()) == len(parts) \
            else [1] * len(parts)
        split.setSizes([10000 * w for w in widths])
        return split

    @property
    def cell(self):
        return self._cell

    @property
    def cells(self) -> list:
        return list(self._cells)

    def release(self) -> None:
        """Let go of its views (they go back to the grid)."""
        for c in self._cells:
            c.setParent(None)

    def sync_title(self) -> None:
        name = self._grid.project_name()
        views = ", ".join(c.header.text() for c in self._cells)
        self.setWindowTitle(f"{name} — {views}")

    # ---- shortcuts ------------------------------------------------------------
    def share_shortcuts(self) -> None:
        """Add the main window's actions with a key — its own, its bars'
        and its menus' — to this window, so that their keys work while it
        is the active one. The first one of a key wins, as in clean screen:
        two live actions on a key would cancel each other out."""
        self.unshare_shortcuts()
        main = self.main_window
        if main is None:
            return
        from PySide6.QtWidgets import QMenuBar, QToolBar
        from views.clean_screen import _keys
        holders = [main, *main.findChildren(QToolBar)]
        bar = main.findChild(QMenuBar)
        if bar is not None:
            holders += bar.findChildren(QMenu)
        taken = {k for a in self.actions() for k in _keys(a)}
        own = set(map(id, self.actions()))
        seen, added = set(), []
        for holder in holders:
            for act in holder.actions():
                if act.isSeparator() or id(act) in seen or id(act) in own:
                    continue
                seen.add(id(act))
                if act.shortcutContext() not in (Qt.WindowShortcut,
                                                 Qt.ApplicationShortcut):
                    continue
                keys = _keys(act)
                if not keys or any(k in taken for k in keys):
                    continue
                taken.update(keys)
                added.append(act)
        self.addActions(added)
        self._shared = added

    def unshare_shortcuts(self) -> None:
        for act in self._shared:
            try:
                self.removeAction(act)
            except RuntimeError:        # an extension's action, gone
                pass
        self._shared = []

    # ---- where it goes --------------------------------------------------------
    def place(self, geometry=None) -> None:
        """Put the window where ``geometry`` (``saveGeometry``) says; else
        as large as the view was, on another screen if there is one. On
        Wayland a window cannot place itself: it goes where the desktop
        puts it."""
        self._placing = True
        try:
            if geometry is not None and self.restoreGeometry(geometry):
                return
            from PySide6.QtGui import QGuiApplication
            if self.group:
                size = self._grid.size()
                size.setWidth(size.width() // 2)
            else:
                size = self._cell.size()
            self.resize(max(size.width(), 800), max(size.height(), 600))
            main = self.main_window
            here = main.screen() if main is not None else None
            others = [s for s in QGuiApplication.screens() if s is not here]
            if others:
                room = others[0].availableGeometry()
            elif main is not None:
                room = main.frameGeometry().translated(60, 60)
            else:
                return
            frame = self.frameGeometry()
            frame.moveCenter(room.center())
            self.move(frame.topLeft())
        finally:
            self._placing = False

    def state(self) -> dict:
        screen = self.screen()
        out = {"geometry": bytes(self.saveGeometry().toBase64()).decode(),
               "screen": screen.name() if screen is not None else ""}
        if self.group:
            out["cells"] = [c.index for c in self._cells]
        else:
            out["cell"] = self._cell.index
        return out

    def toggle_full_screen(self) -> None:
        if self.isFullScreen():
            if self._normal_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        else:
            self._normal_maximized = self.isMaximized()
            self.showFullScreen()

    # ---- Qt -------------------------------------------------------------------
    def showEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().showEvent(ev)
        # Again each time: an extension may have added bars or keys, or
        # the user changed a shortcut, since.
        self.share_shortcuts()

    def moveEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().moveEvent(ev)
        if not self._placing and self.isVisible():
            self._grid.detached_moved()

    def resizeEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(ev)
        if not self._placing and self.isVisible():
            self._grid.detached_moved()

    def changeEvent(self, ev) -> None:  # noqa: N802 — Qt override
        super().changeEvent(ev)
        if ev.type() == QEvent.WindowStateChange and self.isVisible():
            self._grid.detached_moved()

    def closeEvent(self, ev) -> None:  # noqa: N802 — Qt override
        if self._closing:
            ev.accept()
            return
        # Closed by the user: the view goes back to its place in the grid,
        # once this close is over (it leaves this window meanwhile).
        ev.ignore()
        from PySide6.QtCore import QTimer
        grid, cell = self._grid, self._cell
        QTimer.singleShot(0, grid, lambda: grid.attach(cell))


class ViewGrid(QWidget):
    """The work area's views: the window's viewport alone, or two, three or
    four views side by side (:data:`LAYOUTS`).

    Built as two columns — cells 0 and 2 in one, 1 and 3 in the other —
    that only change order and visibility: no cell changes parent after
    the grid is made, so no viewport loses its OpenGL context again — save
    one the user takes to a window of its own (:meth:`detach`), whose place
    in its column a hidden stand-in keeps until it comes back.

    Only an extra view goes out: the window's own (cell 1) is what the
    window, its panels and the extensions call the viewport, and stays.
    With one view there is nothing to take out (the window would be left
    empty)."""

    #: A view went out to a window of its own or came back, or its window
    #: moved: the main window remembers where (by project file).
    detachedChanged = Signal()

    def __init__(self, main_viewport, parent=None) -> None:
        super().__init__(parent)
        self.main = main_viewport
        self._main_min = main_viewport.minimumSize()
        self._layout = "single"
        self._maximized = None
        self._kept_sizes = None
        self._tool_view = None
        self._follow = _FollowWindow(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.columns = _ViewSplitter(Qt.Horizontal, self)
        self.columns.setChildrenCollapsible(False)
        lay.addWidget(self.columns)
        self.cells = [ViewCell(self, i, main_viewport if i == 1 else None)
                      for i in range(4)]
        # Column A holds cells 0 and 2, column B cells 1 and 3.
        self.col_a = _ViewSplitter(Qt.Vertical, self)
        self.col_b = _ViewSplitter(Qt.Vertical, self)
        for col, cells in ((self.col_a, (0, 2)), (self.col_b, (1, 3))):
            col.setChildrenCollapsible(False)
            for i in cells:
                col.addWidget(self.cells[i])
            self.columns.addWidget(col)
        self.divider_guide = _DividerGuide(self)
        self.cross = _CrossHandle(self)
        self._dragging = None
        self._esc_filter = _EscCancelsDrag(self)
        self._windows_hidden = False
        self._moved_timer = None
        self._swapped = None
        self._exchanged = False
        #: The project's name, for the title of a view's own window: the
        #: main window says it (MainWindow._view_grid_of).
        self.project_name = lambda: "IngeTrazo"
        main_viewport.sceneVersionChanged.connect(self._repaint_extras)
        self._apply()

    # ---- state ---------------------------------------------------------------
    def layout_key(self) -> str:
        return self._layout

    def is_enabled(self) -> bool:
        """More than the one view."""
        return self._layout != "single"

    def extras(self) -> list:
        """The three extra viewports made so far (none before the first
        time more than one view is shown)."""
        return [c.viewport for c in self.cells
                if c.viewport is not None and c.viewport is not self.main]

    def visible_extras(self) -> list:
        return [c.viewport for c in self.cells
                if c.viewport is not None and c.viewport is not self.main
                and not c.isHidden()]

    def set_layout(self, key: str) -> None:
        """Show the views as :data:`LAYOUTS` ``key`` says."""
        if key not in LAYOUT_KEYS:
            key = "single"
        if key == self._layout:
            return
        # A view out in its own window comes back if the layout has no
        # place for it (one view: all of them).
        wanted = _layout_cells(key)
        for cell in self.detached_cells():
            if cell.index not in wanted:
                self.attach(cell)
        self._layout = key
        self._maximized = None
        self._kept_sizes = None
        if key != "single" and not self.extras():
            self._make_extras()
        # Their caches stand: only another document makes them again (a
        # second or more of every layout change on a model of some size).
        if any(vp.scene is not self.main.scene for vp in self.extras()):
            self.follow_document()
        self._apply()
        sync = getattr(self.window(), "on_active_view_changed", None)
        if sync is not None:      # one view: the Styles are the window's
            sync()

    def set_enabled(self, on: bool) -> None:
        """Four views, or the one."""
        self.set_layout("four" if on else "single")

    def set_active_cell(self, cell) -> None:
        """The view being worked in: its label in the accent colour. The
        Styles (menu, panel) and the projection buttons show its own."""
        if cell is self.active_cell():
            return
        for c in self.cells:
            c.header.set_active(c is cell)
        sync = getattr(self.window(), "on_active_view_changed", None)
        if sync is not None:
            sync()

    def active_cell(self):
        return next((c for c in self.cells
                     if c.header.property("active")), None)

    def toggle_maximized(self, cell) -> None:
        if not self.is_enabled() or cell.detached_window is not None:
            return
        self._keep_sizes(None if self._maximized is cell else cell)
        self._maximized = None if self._maximized is cell else cell
        self.set_active_cell(cell)
        self._apply()

    def _keep_sizes(self, maximizing) -> None:
        """A view is about to fill the area: where the lines are now, for
        Restore to find them."""
        if maximizing is not None and self._maximized is None:
            self._kept_sizes = (self.columns.sizes(), self.col_a.sizes(),
                                self.col_b.sizes())

    def set_tool_view(self, viewport) -> None:
        """The pointer is in ``viewport``: the tool's preview shows there."""
        if viewport is not self._tool_view:
            self._tool_view = viewport
            self._sync_tool_preview()

    def _sync_tool_preview(self) -> None:
        """A tool's preview in one view only, not one of its own in each. A
        view gone from sight hands over to the one filling the area, or the
        window's."""
        views = [c for c in self.cells if c.viewport is not None]
        if not any(c.viewport is self._tool_view and not c.isHidden()
                   for c in views):
            self._tool_view = (self._maximized.viewport
                               if self._maximized is not None else self.main)
        on_all = not self.is_enabled()
        for cell in views:
            want = on_all or cell.viewport is self._tool_view
            if cell.viewport.tool_preview != want:
                cell.viewport.tool_preview = want
                cell.viewport.update()

    def toggle_maximized_here(self) -> None:
        """Ctrl+Space: back to the others if a view fills the area; else the view
        under the pointer fills it, or the one being worked in, or the
        window's own."""
        if not self.is_enabled():
            return
        cell = self._maximized
        if cell is None:
            shown = [c for c in self.cells if not c.isHidden()
                     and c.detached_window is None]
            at = QCursor.pos()
            cell = next((c for c in shown
                         if c.rect().contains(c.mapFromGlobal(at))), None)
        if cell is None:
            active = self.active_cell()
            cell = (active if active is not None and not active.isHidden()
                    and active.detached_window is None else self.cells[1])
        self.toggle_maximized(cell)

    # ---- dragging the lines ---------------------------------------------------
    def shows_two(self, column) -> bool:
        """``column`` is on show with its two views, so with a line."""
        return (not column.isHidden()
                and sum(not column.widget(i).isHidden()
                        for i in range(column.count())) == 2)

    def row_lines(self) -> list:
        """The lines across the columns, in the columns showing two views."""
        return [c.handle(1) for c in (self.col_a, self.col_b)
                if self.shows_two(c)]

    def crossings(self) -> list:
        """Where the line between the columns meets those across them, in
        this widget's coordinates: one with the two halves lined up, two when
        they are apart."""
        if not self.is_enabled() or self._maximized is not None:
            return []
        column = self.columns.handle(1)
        if column.isHidden():
            return []
        x = column.line_at(column.along(column.pos())).x1()
        ys = {r.line_at(r.along(r.pos())).y1() for r in self.row_lines()}
        return [QPoint(x, y) for y in sorted(ys)]

    def pointer_moved(self, global_pos: QPoint) -> None:
        """The square with arrows comes while the pointer is near a crossing."""
        if self._dragging is not None:
            return
        # Only with Select in hand: a drawing tool's click there is the tool's.
        if getattr(self.main.active_tool, "name", "Select") != "Select":
            self.cross.hide()
            return
        at = self.mapFromGlobal(global_pos)
        near = [c for c in self.crossings()
                if (c - at).manhattanLength() <= 2 * self.cross.NEAR
                and abs(c.x() - at.x()) <= self.cross.NEAR
                and abs(c.y() - at.y()) <= self.cross.NEAR]
        if near:
            self.cross.place(min(
                near, key=lambda c: (c - at).manhattanLength()))
        else:
            self.cross.hide()

    def lines_state(self) -> dict:
        """Where the lines are, as shares of the room they split, for the
        file: with a view maximized, where Restore would put them."""
        columns, col_a, col_b = self._kept_sizes or (
            self.columns.sizes(), self.col_a.sizes(), self.col_b.sizes())

        def share(sizes):
            total = sum(sizes)
            return sizes[0] / total if len(sizes) == 2 and total > 0 else 0.5
        return {"columns": share(columns), "rows": [share(col_a), share(col_b)]}

    def apply_lines_state(self, state) -> None:
        """Put back :meth:`lines_state`; anything odd in it is left alone."""
        def put(splitter, share):
            if (isinstance(share, (int, float))
                    and not isinstance(share, bool) and 0 < share < 1):
                # Shares, not pixels: setSizes scales them to the room.
                splitter.setSizes([round(share * 10000),
                                   round((1 - share) * 10000)])
        if not isinstance(state, dict):
            return
        put(self.columns, state.get("columns"))
        rows = state.get("rows")
        if isinstance(rows, (list, tuple)) and len(rows) == 2:
            put(self.col_a, rows[0])
            put(self.col_b, rows[1])

    def begin_drag(self, dragging) -> None:
        self._dragging = dragging
        if dragging is not self.cross:
            self.cross.hide()
        # Last in, first asked: ahead of every filter already there.
        QApplication.instance().installEventFilter(self._esc_filter)

    def end_drag(self) -> None:
        self._dragging = None
        QApplication.instance().removeEventFilter(self._esc_filter)
        self.divider_guide.hide()
        self.cross.hide()

    def cancel_drag(self) -> None:
        """Esc: everything stays as it was."""
        if self._dragging is not None:
            self._dragging.cancel()
            self.end_drag()

    def _apply(self) -> None:
        on = self.is_enabled()
        self.cross.hide()
        if on:
            self.main.setMinimumSize(80, 60)
        else:
            self.main.setMinimumSize(self._main_min)
        spec = next(l for l in LAYOUTS if l[0] == self._layout)
        columns, widths = spec[2], spec[3]
        # The views a layout suggests, in the cells the user left alone.
        suggested = LAYOUT_VIEWS.get(self._layout, {})
        for cell in self.cells:
            if (getattr(cell, "picked", False) or cell.viewport is None
                    or cell.part_locked("orbit")):
                continue
            want = suggested.get(cell.index, DEFAULTS[cell.index])
            if cell.view != want:
                cell.show_view(want)
        shown = {i for col in columns for i in col}
        if self._maximized is not None:
            shown = {self._maximized.index}
        for cell in self.cells:
            cell.header.setVisible(on)
            if cell.detached_window is not None:
                # In its own window: its place in the column stays empty.
                cell.placeholder.setVisible(False)
                shown.discard(cell.index)
                continue
            cell.setVisible(cell.index in shown)
        # Column order: the one holding the layout's first column first.
        first = self.col_b if 1 in columns[0] else self.col_a
        if self.columns.indexOf(first) != 0:
            self.columns.insertWidget(0, first)
        self.col_a.setVisible(bool(shown & {0, 2}))
        self.col_b.setVisible(bool(shown & {1, 3}))
        if on and self._maximized is None and self._kept_sizes is not None:
            for splitter, sizes in zip((self.columns, self.col_a, self.col_b),
                                       self._kept_sizes):
                splitter.setSizes(sizes)
            self._kept_sizes = None
        elif on and self._maximized is None:
            total = max(1, self.width())
            parts = [total * w // sum(widths) for w in widths]
            if len(parts) == 2:
                self.columns.setSizes(parts)
            half = max(1, self.height() // 2)
            for col in (self.col_a, self.col_b):
                col.setSizes([half, half])
        self._sync_tool_preview()
        sync = getattr(self.window(), "_sync_maximize_action", None)
        if sync is not None:
            sync()
        # The sidebar's handle sits on the views' edge: placed again once
        # the cells are laid out.
        place = getattr(self.window(), "_place_sidebar_handle", None)
        if place is not None:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, place)

    # ---- a view in a window of its own ---------------------------------------
    def detached_cells(self) -> list:
        return [c for c in self.cells if c.detached_window is not None]

    def is_detached(self, cell) -> bool:
        return cell.detached_window is not None

    def can_detach(self, cell) -> bool:
        """An extra view the layout shows, still in the grid."""
        return (self.is_enabled() and cell.viewport is not None
                and cell.viewport is not self.main
                and cell.detached_window is None
                and cell.index in _layout_cells(self._layout))

    def toggle_detached(self, cell) -> None:
        if cell.detached_window is not None:
            self.attach(cell)
        else:
            self.detach(cell)

    def windows(self) -> list:
        """The windows its views are in, once each."""
        out = []
        for cell in self.detached_cells():
            if cell.detached_window not in out:
                out.append(cell.detached_window)
        return out

    def group_window(self):
        """The window holding the other views together, or None."""
        return next((w for w in self.windows() if w.group), None)

    def _take_out(self, cell) -> None:
        """``cell`` leaves its column: a hidden stand-in keeps its place."""
        if self._maximized is cell:
            self.toggle_maximized(cell)
        column = cell.parentWidget()
        keep = QWidget()
        keep.setObjectName("detached_view_place")
        # While the old context still is: what the view uploaded goes.
        _before_viewport_moves(cell.viewport)
        column.replaceWidget(column.indexOf(cell), keep)
        cell.placeholder = keep

    def _show_window(self, win) -> None:
        if not self._windows_hidden:
            win.show()
            win.raise_()
            win.activateWindow()

    def detach(self, cell, geometry=None):
        """Take ``cell`` to a window of its own, placed as ``geometry``
        (``saveGeometry``) says or beside the main one; the other views
        share the grid. The window, or None if the cell cannot go."""
        if not self.can_detach(cell):
            return None
        self._take_out(cell)
        win = DetachedViewWindow(self, cell)
        cell.detached_window = win
        win.place(geometry)
        self._show_window(win)
        self._apply()
        self.detachedChanged.emit()
        return win

    def can_detach_others(self) -> bool:
        """Several views, the other views not already out together."""
        return (self.is_enabled() and self.group_window() is None
                and any(c.viewport is not None and c.viewport is not self.main
                        for c in self.cells
                        if c.index in _layout_cells(self._layout)))

    def toggle_others(self) -> None:
        win = self.group_window()
        if win is not None:
            self.attach(win.cell)
        else:
            self.detach_others()

    def detach_others(self, geometry=None):
        """Take every view but the window's own to ONE window, laid out as
        in the grid (their columns, their lines, their labels): the main
        window keeps its view alone, the whole area, with all its controls
        — one monitor to work in, the other to look. The window, or None."""
        if not self.can_detach_others():
            return None
        for cell in self.detached_cells():      # one by one out: back first
            self.attach(cell)
        if self._maximized is not None:
            self.toggle_maximized(self._maximized)
        spec = next(l for l in LAYOUTS if l[0] == self._layout)
        columns = [[self.cells[i] for i in col
                    if self.cells[i].viewport is not None
                    and self.cells[i].viewport is not self.main]
                   for col in spec[2]]
        widths = [w for col, w in zip(columns, spec[3]) if col]
        columns = [col for col in columns if col]
        cells = [c for col in columns for c in col]
        for cell in cells:
            self._take_out(cell)
        win = DetachedViewWindow(self, cells[0], columns, widths)
        for cell in cells:
            cell.detached_window = win
        win.place(geometry)
        self._show_window(win)
        self._apply()
        self.detachedChanged.emit()
        return win

    def attach(self, cell) -> None:
        """Bring ``cell`` back from its window to its place in the grid —
        with the other views of its window, if they went together; the
        window goes."""
        win = cell.detached_window
        if win is None:
            return
        from shiboken6 import isValid
        if not isValid(win) or not all(isValid(c) for c in win.cells):
            return
        win.unshare_shortcuts()
        for c in win.cells:
            _before_viewport_moves(c.viewport)
            keep = c.placeholder
            column = keep.parentWidget()
            c.detached_window = None
            c.placeholder = None
            if not win.group:
                win.layout().removeWidget(c)
            # insertWidget, not replaceWidget: the column must OWN the cell
            # again for Python too. With replaceWidget the binding still
            # took the window for its owner, and deleting the window let go
            # of the menus Qt made under the cell's label (its Style and
            # Perspective submenus, the composition guides' entries) —
            # «Internal C++ object already deleted» at the next opening.
            at = column.indexOf(keep)
            keep.hide()
            keep.setParent(None)
            column.insertWidget(at, c)
            keep.deleteLater()
        win._closing = True
        win.hide()
        win.deleteLater()
        self._apply()
        self.detachedChanged.emit()

    def attach_all(self) -> None:
        for win in self.windows():
            self.attach(win.cell)

    def hide_windows(self) -> None:
        """Its project goes to the back: its views' windows with it."""
        self._windows_hidden = True
        for win in self.windows():
            win.hide()

    def show_windows(self) -> None:
        """Its project comes to the front: its views' windows too."""
        self._windows_hidden = False
        for win in self.windows():
            win.show()

    def close_windows(self) -> None:
        """The project closes, or the app quits: the windows go with it,
        not back to the grid (where they were is remembered first)."""
        self._windows_hidden = True
        for win in self.windows():
            win._closing = True
            win.unshare_shortcuts()
            win.hide()

    def detached_state(self) -> list:
        """The views in windows of their own and where those are, for the
        settings (:func:`remember_detached`)."""
        return [win.state() for win in self.windows()]

    def restore_detached(self, entries) -> list:
        """Take the views ``entries`` names out again, each where its window
        was if that screen is still there; the others stay in the grid.
        The windows made."""
        from PySide6.QtCore import QByteArray
        from PySide6.QtGui import QGuiApplication
        screens = {s.name() for s in QGuiApplication.screens()}
        made = []
        for entry in entries or ():
            if not isinstance(entry, dict):
                continue
            index = entry.get("cell")
            group = isinstance(entry.get("cells"), list)
            if not group and (not isinstance(index, int)
                              or isinstance(index, bool)
                              or not 0 <= index < len(self.cells)):
                continue
            screen = entry.get("screen")
            if isinstance(screen, str) and screen and screen not in screens:
                continue                    # that monitor is gone: stays in
            geometry = entry.get("geometry")
            geometry = (QByteArray.fromBase64(geometry.encode())
                        if isinstance(geometry, str) and geometry else None)
            win = (self.detach_others(geometry) if group
                   else self.detach(self.cells[index], geometry))
            if win is not None:
                made.append(win)
        return made

    # ---- which view is the main one ------------------------------------------
    def swapped_index(self):
        """The cell that last traded places with the main view (None: none
        has since the views were made)."""
        return self._swapped

    def swap_candidates(self) -> list:
        """The views that may trade places with the main one: the others
        the layout shows, in the grid or out in a window."""
        if not self.is_enabled():
            return []
        shown = _layout_cells(self._layout)
        return [c for c in self.cells
                if c.viewport is not None and c.viewport is not self.main
                and c.index in shown]

    def make_main(self, cell) -> None:
        """Show ``cell``'s view — its camera, projection, style, locks and
        standard view — in the window's own view, the one with all the
        controls, and the window's in ``cell``: the two trade places, so
        picked again on the same cell it is undone, and on another the view
        in the window goes to that one's place. The viewports stay where
        they are (the panels and extensions hold the window's), and the
        document is not changed."""
        if cell.viewport is None or cell.viewport is self.main:
            return
        self._exchange(cell)
        self._swapped = cell.index
        self._exchanged = True
        self.set_active_cell(self.cells[1])
        sync = getattr(self.window(), "on_active_view_changed", None)
        if sync is not None:
            sync()
        self.detachedChanged.emit()

    @staticmethod
    def _view_state(cell) -> dict:
        cam = cell.viewport.camera
        return {"view": cell.view, "camera": _camera_state(cam),
                "locked": bool(getattr(cam, "locked", False)),
                "parts": sorted(getattr(cam, "lock_parts", ()))}

    @staticmethod
    def _put_view_state(cell, state) -> None:
        cam = cell.viewport.camera
        cam.locked = False
        cam.set_lock_parts(())
        _apply_camera_state(cam, state["camera"])
        cam.locked = bool(state.get("locked"))
        cam.set_lock_parts(state.get("parts") or ())
        cell.view = state["view"]
        # The user's pick: layouts leave it where it is.
        cell.picked = True
        cell._label()
        cell.viewport.update()

    def _exchange(self, cell) -> None:
        main_cell = self.cells[1]
        mine, theirs = self._view_state(main_cell), self._view_state(cell)
        self._put_view_state(main_cell, theirs)
        self._put_view_state(cell, mine)
        self._exchange_styles(cell.viewport)

    def _exchange_styles(self, other) -> None:
        """The window's view shows the document's style (saved with it);
        ``other`` its own, if it has one. The two trade places — the other
        views keep the one they show."""
        scene = self.main.scene
        theirs = other.view_style
        if theirs is None:
            return                          # both show the document's
        mine = getattr(scene, "display_style", None)
        for vp in self.extras():
            if vp is not other and vp.view_style is None and mine is not None:
                vp.view_style = mine.copy()
        other.view_style = mine.copy() if mine is not None else None
        scene.display_style = theirs
        sync = getattr(self.window(), "_sync_style_menu", None)
        if sync is not None:
            sync()
        self.main.update()
        for vp in self.extras():
            vp.update()

    def main_swap_state(self):
        """What :meth:`restore_main_swap` needs, for the settings: every
        view's view, camera and locks, once some view traded places with
        the main one (None before)."""
        if not self._exchanged:
            return None
        return {"last": self._swapped,
                "cells": {str(c.index): self._view_state(c)
                          for c in self.cells if c.viewport is not None}}

    def restore_main_swap(self, entry) -> bool:
        """Put back :meth:`main_swap_state` (not the styles: they come with
        the document) — or the first form, one view traded with the main
        one. Anything odd in it is left alone."""
        def index(k):
            if (isinstance(k, bool) or not isinstance(k, int)
                    or not 0 <= k < len(self.cells)
                    or self.cells[k].viewport is None):
                raise ValueError(k)
            return k
        try:
            if isinstance(entry.get("cells"), dict):
                states = [(self.cells[index(int(i))], st)
                          for i, st in entry["cells"].items()]
                last = entry.get("last")
                k = index(last) if last is not None else None
            else:
                k = index(entry["cell"])
                states = [(self.cells[1], entry["main"]),
                          (self.cells[k], entry["other"])]
            if k == 1 or not states:
                return False
            for _cell, st in states:
                if not isinstance(st.get("view"), str) \
                        or not isinstance(st.get("camera"), dict) \
                        or "target" not in st["camera"]:
                    return False
            for cell, st in states:
                self._put_view_state(cell, st)
        except (KeyError, TypeError, ValueError, AttributeError):
            return False
        self._swapped = k
        self._exchanged = True
        return True

    def detached_moved(self) -> None:
        """A view's window moved or changed size: remembered once it
        settles."""
        timer = self._moved_timer
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._moved_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(self.detachedChanged.emit)
        timer.start()

    def sync_titles(self) -> None:
        for cell in self.detached_cells():
            cell.detached_window.sync_title()

    # ---- the extra viewports -------------------------------------------------
    def _make_extras(self) -> None:
        from views.viewport import Viewport
        main = self.main
        for cell in self.cells:
            if cell.viewport is not None:
                continue
            vp = Viewport(cell)
            vp.setMinimumSize(80, 60)
            # What extensions registered: one list per window, as in
            # MainWindow._make_viewport.
            for name in ("_ext_overlays", "_ext_snap_providers",
                         "_ext_pickables", "_ext_mesh_overlays",
                         "_ext_moving"):
                if hasattr(main, name):
                    setattr(vp, name, getattr(main, name))
            # set_document hands this view's own to the incoming scene.
            vp.scene.hide_similar_components = bool(
                getattr(main.scene, "hide_similar_components", False))
            vp.set_document(main.scene, main.history)
            cam = vp.camera
            cam.target = type(main.camera.target)(main.camera.target)
            cam.distance = max(main.camera.distance, 15.0)
            cell.set_viewport(vp)
            cell.show_view(cell.view)
            vp.installEventFilter(self._follow)
            # Whatever happens in an extra view reaches the window as if
            # it had happened in the main one.
            vp.sceneVersionChanged.connect(main.sceneVersionChanged.emit)
            vp.sceneVersionChanged.connect(
                lambda _v, src=vp: self._repaint_others(src))
            vp.valueBufferChanged.connect(main.valueBufferChanged.emit)
            vp.measurementChanged.connect(main.measurementChanged.emit)
            vp.coordinateChanged.connect(main.coordinateChanged.emit)
        # Making a viewport binds the units to its own empty document.
        from core import units
        units.bind_scene(main.scene)

    def follow_document(self) -> None:
        """The window's viewport has another document (a tab, New, Open):
        the extra views show it too."""
        main = self.main
        if any(vp.scene is not main.scene for vp in self.extras()):
            self._swapped = None            # another document: as it comes
            self._exchanged = False
        for vp in self.extras():
            if vp.scene is not main.scene or vp.history is not main.history:
                vp.set_document(main.scene, main.history)
                vp.view_style = None    # another document: its own style
            else:
                vp.reset_document_caches()
                vp._edges_version = -1
                vp.last_snap = None
            vp.update()
        from core import units
        units.bind_scene(main.scene)

    # ---- per project -------------------------------------------------------
    def layout_of_project(self) -> dict:
        """The active project's views, kept with it while it waits in its
        tab: one view or four, the one filling the area, each extra view's
        view and camera."""
        return {"layout": self._layout, "multi": self.is_enabled(),
                "maximized": self.maximized_index(), "views": self.state()}

    def maximized_index(self):
        return None if self._maximized is None else self._maximized.index

    def set_maximized_index(self, index) -> None:
        cell = (self.cells[index]
                if index is not None and self.is_enabled() else None)
        if cell is not self._maximized:
            self._keep_sizes(cell)
            self._maximized = cell
            self._apply()

    def state(self):
        """What each extra view shows — its view key and camera — for the
        project going to the back (None before the views exist)."""
        if not self.extras():
            return None
        return [(c.view, _camera_state(c.viewport.camera),
                 c.viewport.view_style, c.is_locked(),
                 sorted(c.viewport.camera.lock_parts))
                for c in self.cells if c.viewport is not self.main]

    def restore(self, state) -> None:
        """Put back :meth:`state`; None: each view starts over from its
        default, looking where the main view looks."""
        cells = [c for c in self.cells if c.viewport is not self.main]
        if not self.extras():
            return
        if not state:
            main = self.main.camera
            for cell in cells:
                cell.view = DEFAULTS[cell.index]
                cam = cell.viewport.camera
                cam.locked = False
                cam.set_lock_parts(())
                cam.target = type(main.target)(main.target)
                cam.distance = max(main.distance, 15.0)
                cell.viewport.view_style = None
                cell.show_view(cell.view)
            return
        for cell, (view, cam, *rest) in zip(cells, state):
            # Each view's own style (None: the window's) — older states
            # carried only the view and the camera —
            # and whether it is locked (states before the lock: free), then
            # the parts locked on their own (states before #1772: none).
            cell.viewport.view_style = rest[0] if rest else None
            cell.view = view
            camera = cell.viewport.camera
            camera.locked = False
            camera.set_lock_parts(())
            _apply_camera_state(camera, cam)
            camera.locked = bool(rest[1]) if len(rest) > 1 else False
            camera.set_lock_parts(rest[2] if len(rest) > 2 else ())
            cell._label()
            cell.viewport.update()

    def fit_box(self, lo, hi) -> None:
        """Zoom Extents: every extra view shown frames the same box."""
        for vp in self.visible_extras():
            vp.camera.fit_box(lo, hi)
            vp.update()

    def _repaint_extras(self, *_a) -> None:
        for vp in self.visible_extras():
            vp.update()

    def _repaint_others(self, source) -> None:
        if self.main is not source:
            self.main.update()
        for vp in self.visible_extras():
            if vp is not source:
                vp.update()
