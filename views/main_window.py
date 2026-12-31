# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""IngeTrazo main window: toolbar, viewport, side panels, status bar.

Owns the open document path and dispatches File menu actions (New, Open,
Save, Save As) onto :mod:`formats.igz`.
"""
from __future__ import annotations

from views import prompts as _prompts

import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import (Qt, QSettings, QEvent, QCoreApplication, QPoint,
                            QByteArray, QRect, QSize, QTimer, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QCursor, QIcon,
                           QKeySequence, QVector3D)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStatusBar,
    QSlider,
    QProxyStyle,
    QStyle,
    QStyleOptionTab,
    QTabBar,
    QToolBar,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from core import general_settings as _gs
from core.i18n import (LANGUAGE_NAMES, SYSTEM, available_languages,
                       current_language, resolve_language, set_language, tr)
from views.theme import style as theme_style
from core.units import fmt_pair
from views.filedialogs import file_dialogs
from core.version import __version__
from core.group import Group
from core.history import (
    ExplodeGroupCommand,
    ExplodeGroupsCommand,
    HealOverlapsCommand,
    MakeGroupCommand,
    MakeImageGroupCommand,
    RebuildPlanarFacesCommand,
    SnapshotImport,
    SnapshotMutation,
)
from core.mesh import Edge, Face
from formats import igz as igz_format
from formats import dae as dae_format
from formats import obj as obj_format
from formats import ifc as ifc_format
from formats import stl as stl_format
from formats import gltf as gltf_format
from formats import usd as usd_format
from tools.arc import CenterArcTool, ArcTool, ThreePointArcTool
from tools.circle import CircleTool, PolygonTool
from tools.dimension import DimensionTool
from tools.angle_dimension import AngleDimensionTool
from tools.eraser import EraserTool
from tools.geopath import GeoPathTool
from tools.line import LineTool
from tools.protractor import ProtractorTool
from tools.north import NorthTool
from tools.guide_point import GuidePointTool
from tools.terrain import (TerrainDeformTool, TerrainDetailTool,
                           TerrainDrapeTool, TerrainFlipTool,
                           TerrainFromContoursTool,
                           TerrainFromPointsTool, TerrainGridTool,
                           TerrainHeightTool, TerrainStampTool)
from tools.tape import TapeMeasureTool
from tools.text import TextTool
from tools.move import MoveTool
from tools.rotate import RotateTool
from tools.scale import ScaleTool
from tools.fillet import FilletTool
from tools.followme import FollowMeTool
from tools.rotated_rectangle import RotatedRectangleTool
from tools.offset import OffsetTool
from tools.texture_position import TexturePositionTool
from tools.walkthrough import (FirstPersonTool, LookAroundTool,
                               PositionCameraTool, WalkTool)
from tools.paint import PaintTool
from tools.paste import PasteTool
from tools.arc import PieTool
from tools.flip import FlipTool
from tools.freehand import FreehandTool
from tools.section import SectionPlaneTool
from tools.section_box import SectionBoxTool
from tools.pushpull import PushPullTool
from tools.rectangle import RectangleTool
from tools.select import SelectTool, LassoSelectTool
from views.tray import BimTray, GeorefTray, Tray, style_slider
from views.icons import tool_icon
from views.viewport import Viewport


IGZ_FILE_FILTER = "IngeTrazo document (*.igz);;All files (*)"

# What each command does, for the status bar, the button tooltips and F3
# (Blender's descriptions): a sentence, in English — ``tr`` translates it
# where it is set — never repeating the command's name or its keys.
_VIEW_TIPS = {
    "top": "Look straight down on the model, in plan.",
    "bottom": "Look straight up at the model from below.",
    "front": "Look at the model from the front.",
    "back": "Look at the model from the back.",
    "left": "Look at the model from the left.",
    "right": "Look at the model from the right.",
    "iso": "Look at the model from a corner above, at the same angle to "
           "the three axes.",
}
_STYLE_TIPS = {
    "Default": "Faces with their materials and textures, under the sky.",
    "Architectural": "Faces with their materials on a plain white "
                     "background, without the sky.",
    "Shaded": "Faces in their colours, without textures.",
    "Hidden line": "White faces that hide what lies behind them — a clean "
                   "line drawing.",
    "Monochrome": "Every face in the front or back colour, without "
                  "materials.",
    "Wireframe": "Only the edges: the faces are not drawn.",
    "X-ray": "See-through faces, so the edges behind them show.",
}
_SAVE_TIP = ("Save the document — the model and every sheet — to its .igz "
             "file.")
_OPEN_LOCATION_TIP = ("Open the folder that holds the project's file, with "
                      "the file picked out in it.")
_RESET_TOOLBARS_TIP = ("Every toolbar back in its factory place and order, "
                       "the hidden ones shown again. The panels stay as "
                       "they are.")
# The mesh welds points closer than this (core/mesh.py, 4 decimals).
_WELD_LENGTH = 1e-4
_TEXT3D_TIP = ("Build a text as an extruded solid, in the font and height "
               "you choose.")

def _repeatable(label: str):
    """Mark a one-shot command as the one Repeat (Shift+R) replays.

    Blender's Shift+R: after Reverse Faces on one face, select the next and
    repeat. Recorded on the SLOT, not on a
    QAction, because the right-click menu builds its actions afresh each
    time — a remembered context-menu QAction would be a dead object by the
    next repeat. Arguments the command takes (Intersect's mode) are kept;
    the ``checked`` flag Qt may append to a menu's ``triggered`` is not."""
    import functools
    import inspect

    def deco(fn):
        takes = len(inspect.signature(fn).parameters) - 1    # minus self

        @functools.wraps(fn)
        def wrapper(self, *args):
            args = args[:takes]
            self._remember_command(label, lambda: fn(self, *args))
            return fn(self, *args)
        return wrapper
    return deco


def _obj_parts(temp):
    """The container a multi-part OBJ imported as, its pieces' facet seams
    softened like any library model's, or ``None`` for a single-piece file
    (which the callers keep handling as one mesh)."""
    if not temp.groups or not temp.groups[0].children:
        return None
    from formats.fuse import soften_smooth_edges
    group = temp.groups[0]
    for kid in group.children:
        soften_smooth_edges(kid.mesh, cos_threshold=0.55)
    return group

#: How many unreadable textures the save warning names before it cuts the
#: list short with «+N more» (#1742).
_MISSING_TEXTURES_SHOWN = 8


def _missing_textures_message(stats: dict) -> str:
    """The text of the «Saved with missing textures» warning: how many
    images stayed out of the document and, from the writer's
    ``missing_files``, WHICH ones — file name, material, why, and the path
    where it was expected — so the user can bring them back (#1742).
    Long lists are cut after :data:`_MISSING_TEXTURES_SHOWN`."""
    from core.texture import texture_file_name
    missing = int(stats.get("missing", 0))
    text = tr("{n} texture image(s) could not be read, so they were not "
              "packed into the document — those faces will lose their "
              "texture on another computer.", n=missing)
    files = [f for f in stats.get("missing_files") or []
             if isinstance(f, dict) and f.get("path")]
    if not files:
        return text
    reasons = {
        "not_found": tr("file not found"),
        "no_permission": tr("no permission to read it"),
        "not_image": tr("not an image it can read"),
    }
    lines = [tr("Images it looked for:")]
    for f in files[:_MISSING_TEXTURES_SHOWN]:
        path = str(f["path"])
        name = texture_file_name(Path(path).name) or Path(path).name
        why = reasons.get(f.get("reason"), tr("could not be read"))
        material = f.get("material") or ""
        head = f"{name} ({material})" if material else name
        lines.append(f"• {head} — {why}\n    {path}")
    rest = len(files) - _MISSING_TEXTURES_SHOWN
    if rest > 0:
        lines.append(tr("+{n} more", n=rest))
    return text + "\n\n" + "\n".join(lines)


#: The shapes of a tab bar that runs top to bottom.
_VERTICAL_TABS = (QTabBar.RoundedEast, QTabBar.RoundedWest,
                  QTabBar.TriangularEast, QTabBar.TriangularWest)


def _tab_end_room(bar) -> int:
    """What a tray tab bar keeps after its last tab: the «+» and the gear."""
    return 0 if bar is None else int(bar.property("ingetrazo_end_room") or 0)


def _cut_to_own_size(rect, own: int, shape, rtl: bool) -> QRect:
    """``rect``, a tab's, in its own size: without the room the last tab
    keeps at its end. Any tab, for Qt carries a tab along a drag with the
    size it had, the room included."""
    if shape in _VERTICAL_TABS:
        return rect.adjusted(0, 0, 0, min(0, own - rect.height()))
    cut = max(0, rect.width() - own)
    return rect.adjusted(cut, 0, 0, 0) if rtl else rect.adjusted(0, 0, -cut, 0)


def _keep_on_top(bar, *ours) -> None:
    """``ours`` (the gear and the «+») above the rest of ``bar``'s
    children — the tabs' scroll arrows — raising them only when something
    else is above them. This runs at every paint of the bar, and a raise
    restacks and repaints it: raising the two in turn swapped them at
    every paint, a repaint that never ended, and with the window covered
    (the sheet composer in front of it) each paint waited up to a second
    for the screen."""
    ours = [w for w in ours if w is not None]
    if not ours:
        return
    from PySide6.QtWidgets import QWidget
    kids = [c for c in bar.children() if isinstance(c, QWidget)]
    if {id(w) for w in kids[-len(ours):]} == {id(w) for w in ours}:
        return
    for w in ours:
        w.raise_()



#: Show or hide the scenes as tabs: Ctrl+E (shown in the menus), and Alt+E
#: as it always was.
SCENE_TABS_KEYS = (QKeySequence("Ctrl+E"), QKeySequence("Alt+E"))

class _IconTabStyle(QProxyStyle):
    """The side trays' tabs show only their icon, so many fit on the bar
    without scrolling. The name stays the tab's text — Qt writes it there
    again at every change, and the tabs are found by it — but it is not
    drawn nor given room: it is the tab's tooltip and heads the panel
    (_DockHeader)."""

    def _without_end_room(self, option, widget):
        """A tab of a tray bar is drawn in its own size, without the room
        the last one takes (sizeFromContents)."""
        if not _tab_end_room(widget):
            return option
        vertical = option.shape in _VERTICAL_TABS
        own = (option.iconSize.height() if vertical
               else option.iconSize.width()) + 2 * self.PAD
        option = QStyleOptionTab(option)
        option.rect = _cut_to_own_size(option.rect, own, option.shape,
                                       option.direction == Qt.RightToLeft)
        return option

    def drawControl(self, element, option, painter, widget=None):
        if (element in (QStyle.CE_TabBarTabShape, QStyle.CE_TabBarTabLabel)
                and isinstance(option, QStyleOptionTab)):
            option = self._without_end_room(option, widget)
        if (element == QStyle.CE_TabBarTabLabel
                and isinstance(option, QStyleOptionTab)):
            # The icon alone, centred and upright, whichever way the bar
            # runs: the style would set it where the text began, turned
            # with a vertical bar.
            rect = QRect(QPoint(0, 0), option.iconSize)
            rect.moveCenter(option.rect.center())
            if option.shape not in _VERTICAL_TABS \
                    and not option.state & QStyle.State_Selected:
                rect.translate(0, self.pixelMetric(
                    QStyle.PM_TabBarTabShiftVertical, option, widget))
            mode = (QIcon.Normal if option.state & QStyle.State_Enabled
                    else QIcon.Disabled)
            option.icon.paint(painter, rect, Qt.AlignCenter, mode)
            return
        super().drawControl(element, option, painter, widget)

    #: The room a tab keeps on each side of its icon.
    PAD = 8

    def sizeFromContents(self, kind, option, size, widget=None):
        size = super().sizeFromContents(kind, option, size, widget)
        if kind == QStyle.CT_TabBarTab and isinstance(option, QStyleOptionTab):
            # The last tab also takes the room of what follows it on the
            # bar: Qt brings out the scroll arrows only when the tabs pass
            # its end, and until then they would run under the buttons.
            room = 0
            if option.position in (QStyleOptionTab.End,
                                   QStyleOptionTab.OnlyOneTab):
                room = _tab_end_room(widget)
            if option.shape in _VERTICAL_TABS:
                size = QSize(size.width(),
                             option.iconSize.height() + 2 * self.PAD + room)
            else:
                size = QSize(option.iconSize.width() + 2 * self.PAD + room,
                             size.height())
        return size


#: The icon of a side tray's tab: the toolbars' Small size, a touch above
#: the menus' 16 px — and a dozen tabs still fit across the tray.
DOCK_TAB_ICON_PX = 20


def _temporary_tab_icon(icon):
    """The tab icon of a tray open for a while: its own, a little smaller,
    inside a dashed frame in the accent colour."""
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
    from PySide6.QtCore import QRectF
    from views.theme import accent_color
    out = QIcon()
    for scale in (1, 2):
        px = DOCK_TAB_ICON_PX * scale
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        inset = round(px * 0.2)
        icon.paint(p, inset, inset, px - 2 * inset, px - 2 * inset)
        pen = QPen(QColor(accent_color()), 1.2 * scale)
        pen.setStyle(Qt.CustomDashLine)
        pen.setDashPattern([2.0, 1.6])
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        half = pen.widthF() / 2
        p.drawRoundedRect(QRectF(half, half, px - 2 * half, px - 2 * half),
                          3 * scale, 3 * scale)
        p.end()
        out.addPixmap(pm)
    return out


class _DockTitleTab(QTabBar):
    """The tab of a side tray alone on its side, as the tabs Qt draws when
    trays share a side — so it still has a tab to drag to the other side,
    to right-click and to drop on. Its icon only, as those; the name is
    its tooltip and is written beside it (_DockHeader). Qt hides it while
    the tray is tabbed with others (their tab bar shows)."""

    def __init__(self, window, dock) -> None:
        super().__init__(dock)
        self.addTab(dock.windowIcon(), dock.windowTitle())
        self.setTabToolTip(0, dock.windowTitle())
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setElideMode(Qt.ElideNone)
        self.setIconSize(QSize(DOCK_TAB_ICON_PX, DOCK_TAB_ICON_PX))
        self.setStyle(window.icon_tab_style())
        dock.windowTitleChanged.connect(self._retitle)
        dock.windowIconChanged.connect(self._reicon)
        self.setProperty("ingetrazo_watched", True)
        self.setAcceptDrops(True)
        self.installEventFilter(window)

    def _reicon(self, icon) -> None:
        # A method, not a lambda: Qt drops the connection along with the tab.
        self.setTabIcon(0, icon)

    def _retitle(self, title: str) -> None:
        self.setTabText(0, title)
        self.setTabToolTip(0, title)

    def sizeHint(self) -> QSize:
        # The tab and, after it, the «+» (MainWindow._add_panels_button).
        hint = super().sizeHint()
        extra = MainWindow._PLUS_PX + 2 * MainWindow._PLUS_GAP
        return QSize(hint.width() + extra, hint.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class _DockHeader(QWidget):
    """The top of a side tray, where its title bar was: its name, since
    its tab shows only an icon. A tray alone on its side keeps its own
    tab here too, left of the name, and at the right the gear that a tabbed
    one finds on the tab bar (``tab`` and ``options``; None while tabbed)."""

    def __init__(self, window, dock, alone: bool) -> None:
        super().__init__(dock)
        self.tab = _DockTitleTab(window, dock) if alone else None
        row = QHBoxLayout(self)
        if alone:
            row.setContentsMargins(0, 0, 0, 0)
        else:
            row.setContentsMargins(8, 4, 8, 3)
        row.setSpacing(6)
        if self.tab is not None:
            row.addWidget(self.tab)
        self.label = QLabel(dock.windowTitle(), self)
        self.label.setObjectName("dock_header_name")
        font = self.label.font()
        font.setBold(True)
        self.label.setFont(font)
        row.addWidget(self.label)
        # Open for a while (MainWindow.show_tray_temporarily): «Pin» keeps
        # it, ✕ closes it — and it closes by itself when left.
        self.temporary = window.tray_is_temporary(dock)
        self.pin = self.close_button = None
        row.addStretch(1)
        if self.temporary:
            from PySide6.QtWidgets import QToolButton
            self.pin = QToolButton(self)
            self.pin.setObjectName("dock_header_pin")
            self.pin.setText(tr("Pin"))
            self.pin.setToolTip(tr("Keep this panel: it stays in the "
                                   "sidebar from now on."))
            self.pin.setAutoRaise(True)
            self.pin.clicked.connect(
                lambda: window.pin_temporary_tray(dock))
            row.addWidget(self.pin)
            self.close_button = QToolButton(self)
            self.close_button.setObjectName("dock_header_close")
            self.close_button.setText("✕")
            self.close_button.setToolTip(tr("Close this panel"))
            self.close_button.setAutoRaise(True)
            self.close_button.clicked.connect(
                lambda: window.end_temporary_tray(dock))
            row.addWidget(self.close_button)
        self.options = None
        if alone:
            self.options = window._panel_options_button(self, dock)
            self.options.setFixedSize(MainWindow._OPTIONS_PX,
                                      MainWindow._OPTIONS_PX)
            row.addWidget(self.options)
        dock.windowTitleChanged.connect(self.label.setText)


class _StayOpenMenu(QMenu):
    """A menu whose check entries toggle without closing it, so several
    panels can be shown or hidden in one go (as the Layers tab lets
    several layers be switched); the other entries close it as usual."""

    def _toggle_active(self) -> bool:
        act = self.activeAction()
        if act is None or not act.isCheckable() or not act.isEnabled():
            return False
        act.trigger()
        return True

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 — Qt override
        at = self.actionAt(event.position().toPoint())
        if at is not None and at is self.activeAction() \
                and self._toggle_active():
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt override
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) \
                and self._toggle_active():
            event.accept()
            return
        super().keyPressEvent(event)


class _DockDropZone(QWidget):
    """Where a dragged tray tab can go, shown while it is dragged: a
    translucent panel at one edge of the viewport, lit while the pointer is
    over it; dropping there docks the tray (or the whole side) there."""

    def __init__(self, window, area, label: str) -> None:
        super().__init__(window)
        self.window_ = window
        self.area = area
        self.label = label
        self._hot = False
        self.setAcceptDrops(True)
        self.hide()

    def set_hot(self, on: bool) -> None:
        self._hot = on
        self.update()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(self.window_.DOCK_MIME):
            event.acceptProposedAction()
            self.set_hot(True)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(self.window_.DOCK_MIME):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self.set_hot(False)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasFormat(self.window_.DOCK_MIME):
            self.window_.drop_on_side(event.mimeData(), self.area)
            event.acceptProposedAction()
        self.set_hot(False)

    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QColor, QPainter, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        from views.theme import accent_color
        accent = accent_color()
        fill = QColor(accent)
        fill.setAlpha(110 if self._hot else 45)
        p.setBrush(fill)
        pen = QPen(accent, 2 if self._hot else 1)
        pen.setStyle(Qt.SolidLine if self._hot else Qt.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(self.rect().adjusted(4, 4, -4, -4), 8, 8)
        p.setPen(QColor(255, 255, 255) if self._hot else accent)
        p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self.label)
        p.end()


class _OpenAborted(Exception):
    """Raised by an open's progress callback when the user closed the
    window while the file was still coming in (#1269): the load unwinds
    at its next milestone instead of finishing behind the close."""


class _SceneSwitch:
    """Show the model's scenes for a while — the scene chosen in the SVG
    export dialog — and put the view back as it was afterwards: camera,
    layers, style, shadows, the scene tab marked; and a document that had
    no changes still has none."""

    def __init__(self, window) -> None:
        from core.saved_views import SavedView
        self._window = window
        vp = window.viewport
        self._before = SavedView.capture("", vp.scene, vp.camera)
        self._clean = vp.scene.version == window._saved_version
        row = getattr(window, "_scene_tabs", None)
        self._tab = row.tabs.currentIndex() if row is not None else -1
        self._shown = window.tray.scenes.shown
        self._moved = False

    def show(self, view) -> None:
        """Show ``view`` (a scene), or ``None``: the view as it was."""
        if view is None:
            if not self._moved:
                return
            view = self._before
        self._window.tray.scenes.show_view(view)
        self._moved = view is not self._before
        if view is self._before:
            self._put_back()

    def restore(self) -> None:
        if self._moved:
            self.show(None)

    def _put_back(self) -> None:
        w = self._window
        w.statusBar().clearMessage()          # not «Scene ''»
        w.tray.scenes.shown = self._shown
        row = getattr(w, "_scene_tabs", None)
        if row is not None and self._tab >= 0:
            row.tabs.blockSignals(True)
            row.tabs.setCurrentIndex(self._tab)
            row.tabs.blockSignals(False)
        if self._clean:
            w._saved_version = w.viewport.scene.version
            w._update_title()


#: Where a tray stands while the panels float (gear ▸ Floating panels):
#: never a real side for them — the trays only go left or right — so it
#: can travel as an «area» through the code that moves them about.
FLOAT_AREA = Qt.DockWidgetArea.TopDockWidgetArea


class _FloatingPanels(QMainWindow):
    """The side trays' own window while they float: the same panels, tabs,
    «+» and gear, in a tool window over IngeTrazo that can go to another
    screen. Its docks sit in its right area; MainWindow treats that as the
    side :data:`FLOAT_AREA`. Closing it docks the panels back."""

    def __init__(self, window) -> None:
        super().__init__(window, Qt.Tool)
        self.setObjectName("floating_panels")
        self.setWindowTitle(tr("Panels"))
        self.setDockNestingEnabled(False)
        self._window = window
        self.installEventFilter(window)          # new tab bars, as Qt makes them

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt override
        event.ignore()
        QTimer.singleShot(0, self._window,
                          lambda: self._window.set_panels_floating(False))

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(event)
        self._window._note_grown_past_screen(self, event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 — Qt override
        # Its tab bars answer as the window's do (the gear's menu).
        self._window.panels_context_menu(self, event)

    # Dragged by its title bar near a side of IngeTrazo, it docks there
    # (the side lights up as a dragged tab's does). The title bar is the
    # system's: Windows says when its drag starts and ends; elsewhere the
    # drag ends when the moves stop with no button down.
    _WM_ENTERSIZEMOVE = 0x0231
    _WM_EXITSIZEMOVE = 0x0232
    _native_drag = False
    _placing = False

    def nativeEvent(self, event_type, message):  # noqa: N802 — Qt override
        if bytes(event_type) == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == self._WM_ENTERSIZEMOVE:
                    self._native_drag = True
                    self._window._float_drag_start()
                elif msg.message == self._WM_EXITSIZEMOVE:
                    self._native_drag = False
                    self._window._float_drag_end(QCursor.pos())
            except (ValueError, TypeError, OSError):
                pass
        return super().nativeEvent(event_type, message)

    def moveEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().moveEvent(event)
        if self._placing or not self.isVisible():
            return
        import sys
        if sys.platform == "win32":
            if self._native_drag:
                self._window._float_drag_move(QCursor.pos())
            return
        self._window._float_drag_move(QCursor.pos())
        timer = self.__dict__.get("_still")
        if timer is None:
            timer = self._still = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(350)
            timer.timeout.connect(self._moves_stopped)
        timer.start()

    def _moves_stopped(self) -> None:
        if QApplication.mouseButtons() != Qt.NoButton:
            self._still.start()                    # still held: wait on
            return
        self._window._float_drag_end(QCursor.pos())
#: Draw ▸ Terrain, in menu order (tools/terrain.py) — also the Terrain
#: toolbar's buttons.
TERRAIN_TOOLS = ("terrain_grid", "terrain_contours", "terrain_points",
                 "terrain_height", "terrain_deform", "terrain_stamp",
                 "terrain_drape", "terrain_detail", "terrain_flip")
#: The window's own toolbars that start hidden — a new window, and Restore
#: default toolbars, leave them off; turned on, the saved layout keeps them.
TOOLBARS_HIDDEN_BY_DEFAULT = ("terrain", "live", "components")


#: The right-click menu's kinds of entry (Marco, 17-12: «el menú se hace
#: largo»): two or more of one kind go into a submenu of their own, the way
#: Blender's object menu is laid out. What is used every day stays at the
#: top: edit, explode, hide, lock, cut, copy, paste, delete, zoom, undo.
CONTEXT_GROUPS = (
    ("Component", ("Make Unique", "Replace Component…", "Reload",
                   "Reload · ", "Reload From…", "Keep in File",
                   "Save to My Library…")),
    ("Modify", ("Flip Along", "Scale…", "Change Axes", "Align View")),
    ("Solid Tools", ("Outer Shell", "Solid Tools", "Split with Plane",
                     "Split with This Plane", "Intersect Faces",
                     "Split into Pieces", "Merge Groups", "Live Pieces",
                     "Apply Live Boolean", "Remove Live Boolean")),
    ("Faces", ("Reverse Faces", "Orient Faces", "Texture", "Area",
               "Make Faces", "Make Faces and Extrude…", "Bridge")),
    ("Edges", ("Divide…", "Explode Curve", "Join Segments", "Weld Edges",
               "Make Visible", "Soften", "Soften Edges…")),
)


#: A right-click menu longer than this is folded (one screen, at a glance).
CONTEXT_LONG = 22


def compact_context_menu(menu) -> None:
    """Folds ``menu``'s entries of one kind (:data:`CONTEXT_GROUPS`) into a
    submenu where the first of them was, when there are more than
    :data:`CONTEXT_LONG` of them in all; a kind with one entry stays put.
    A face's or an edge's menu is short: what it offers stays in sight."""
    entries = [a for a in menu.actions() if not a.isSeparator()]
    for title, keys in (CONTEXT_GROUPS if len(entries) > CONTEXT_LONG else ()):
        names = {tr(k) for k in keys if not k.endswith(" ")}
        starts = tuple(tr(k + "{name}", name="") for k in keys if k.endswith(" "))
        members = [a for a in menu.actions() if not a.isSeparator() and (
            a.text() in names or (starts and a.text().startswith(starts)))]
        if len(members) < 2:
            continue
        sub = QMenu(tr(title), menu)
        menu.insertMenu(members[0], sub)
        for a in members:
            menu.removeAction(a)
            inner = a.menu()
            if inner is not None and inner.title() == sub.title():
                for b in inner.actions():   # Solid Tools inside Solid Tools
                    sub.addAction(b)
            else:
                sub.addAction(a)
    last = None                             # no two separators in a row
    for a in list(menu.actions()):
        if a.isSeparator() and (last is None or last.isSeparator()):
            menu.removeAction(a)
        else:
            last = a
    if last is not None and last.isSeparator():
        menu.removeAction(last)


class MainWindow(QMainWindow):
    """Top-level IngeTrazo window."""

    def __init__(self, defer_extensions: bool = False) -> None:
        super().__init__()
        # main.py passes True: the plugins' setup runs once the window is up
        # (see load_extensions). Set first — the menu bar is built below.
        self._defer_extensions = bool(defer_extensions)
        self._extension_manager_dialog = None
        self.resize(1280, 800)
        # Every toolbar — ours, a later one, a plugin's — floats as a
        # small window with its name and a × to close it.
        from views.floating_toolbar import watch_toolbars
        watch_toolbars(self)

        self._tools = {
            "select": SelectTool(),
            # Tools ▸ Lasso Select: an outline drawn round what to take.
            "lasso": LassoSelectTool(),
            "line": LineTool(),
            "freehand": FreehandTool(),
            "rectangle": RectangleTool(),
            "rotated_rect": RotatedRectangleTool(),
            "circle": CircleTool(),
            "polygon": PolygonTool(),
            "arc": ArcTool(),
            "arc3": ThreePointArcTool(),
            "center_arc": CenterArcTool(),
            "pie": PieTool(),
            "pushpull": PushPullTool(),
            "offset": OffsetTool(),
            "move": MoveTool(),
            "rotate": RotateTool(),
            "scale": ScaleTool(),
            "flip": FlipTool(),
            "followme": FollowMeTool(),
            "fillet": FilletTool(),
            # Entered from a textured face's right-click menu, never from
            # the toolbar (Texture ▸ Position).
            "texture_position": TexturePositionTool(),
            "paint": PaintTool(),
            "dimension": DimensionTool(),
            # Tools ▸ Angular Dimension: the angle between two edges.
            "dimension_angular": AngleDimensionTool(),
            "eraser": EraserTool(),
            "tape": TapeMeasureTool(),
            "protractor": ProtractorTool(),
            # Tools ▸ Guide Point: one click, one guide point (#616).
            "guide_point": GuidePointTool(),
            # Tools ▸ North: aim true north on screen, the sun turns with it.
            "north": NorthTool(),
            # Draw ▸ Terrain: ground out of triangles, and pushing it
            # up and down (tools/terrain.py, core/terrain_mesh.py).
            "terrain_grid": TerrainGridTool(),
            "terrain_contours": TerrainFromContoursTool(),
            "terrain_points": TerrainFromPointsTool(),
            "terrain_height": TerrainHeightTool(),
            "terrain_deform": TerrainDeformTool(),
            "terrain_stamp": TerrainStampTool(),
            "terrain_drape": TerrainDrapeTool(),
            "terrain_detail": TerrainDetailTool(),
            "terrain_flip": TerrainFlipTool(),
            "text": TextTool(),
            # Georef trace (Track G) — draws a GeoPath, never mesh geometry.
            "geopath": GeoPathTool(),
            # Tools ▸ Section Plane (core/section.py).
            "section": SectionPlaneTool(),
            # Tools ▸ Section Box: six cuts at once (core.section.SectionBox).
            "section_box": SectionBoxTool(),
            # Camera ▸ Position Camera / Walk / Look Around
            # (tools/walkthrough.py) — Rafael's «pasitos» for interiors.
            "position_camera": PositionCameraTool(),
            "walk": WalkTool(),
            "look_around": LookAroundTool(),
            # Walking as a game plays it (W/A/S/D + mouse look), beside
            # the classic Walk rather than instead of it.
            "first_person": FirstPersonTool(),
        }
        # The Solid Tools (tools/solid_tools.py, core/solids.py).
        from tools.solid_tools import SOLID_TOOLS
        for key, cls in SOLID_TOOLS:
            self._tools[key] = cls()
        from tools.live_cut_tool import OpeningTool
        self._tools["live_opening"] = OpeningTool()
        # Right-click ▸ Change Axes (issue #44) — no toolbar button, the
        # usual convention.
        from tools.change_axes import ChangeAxesTool
        self._tools["change_axes"] = ChangeAxesTool()
        from tools.scale_manager import ScaleManagerTool
        self._tools["scale_manager"] = ScaleManagerTool()
        from tools.interact import InteractTool
        self._tools["interact"] = InteractTool()
        # Tag each tool with its icon key so the viewport can turn the mouse
        # pointer into the tool's icon (tool-shaped cursors).
        for key, tool in self._tools.items():
            if not getattr(tool, "icon", None):
                tool.icon = key
        self._tool_actions: dict[str, QAction] = {}

        # The open projects, one per tab (#1066; views/documents.py). What
        # the window used to keep for its one document — the viewport, the
        # file, the saved state — now lives on the ACTIVE one, behind the
        # properties of the same names (see «Documents» below).
        from views.documents import Document
        self._doc = Document()
        self._documents: list = [self._doc]
        self._current_path: Optional[Path] = None
        # Name of an IMPORTED file (.skp/.dae) shown in the title until the
        # model is saved as .igz — opening a .skp file natively should
        # read as opening THAT file (user request).
        self._import_name: Optional[str] = None
        #: An extension's workspace shown instead of the model, and the model
        #: parked meanwhile; see :meth:`enter_workspace`.
        self._workspace = None
        self._parked: Optional[dict] = None
        #: Tool keys a workspace allows (None = every tool).
        self._tool_filter: Optional[set] = None
        #: Suffix (".xyz") → callable(path) -> bool: documents an extension
        #: opens itself (``ExtensionApp.add_file_opener``), from Open Recent,
        #: the command line or a double-click.
        self.file_openers: dict = {}

        # Extension-owned resource types (presets, profiles, libraries, ...).
        # The core only owns the registry; each extension owns its provider
        # and the meaning of the resource payload.
        from core.resource_library import ResourceRegistry
        self.resource_registry = ResourceRegistry()

        self._saved_version: int = 0

        self._setup_ui()
        # The user's own keyboard shortcuts over the factory ones (#138).
        from views import shortcuts as _shortcuts
        _shortcuts.remember_defaults(self)
        _shortcuts.apply_user_shortcuts(self)
        # An extension's panel that takes one of the window's keys (#1334).
        _shortcuts.resolve_shortcut_clashes()
        # The radial menu of tools (#299), when Preferences turns it on.
        from views import radial_menu as _radial
        _radial.sync(self)
        self._activate_tool("select")
        self._apply_new_document_units()
        self._insert_scale_figure()
        self._update_title()

    # ---- Layout -------------------------------------------------------------
    def _setup_ui(self) -> None:
        # The modelling area: the project tabs over a stack of viewports,
        # one per open project (#1066). Only the tab in front is shown.
        from PySide6.QtWidgets import QStackedWidget, QVBoxLayout
        from views.documents import ProjectTabBar
        area = self._doc_area = QWidget(self)
        area.setObjectName("document_area")
        box = QVBoxLayout(area)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        bar = self._project_tabs = ProjectTabBar(area)
        bar.activated.connect(self.activate_document)
        bar.closeRequested.connect(self.close_document)
        bar.newRequested.connect(self._on_new_tab)
        bar.picture_of = self._tab_picture
        bar.setVisible(self._project_tabs_wanted())
        box.addWidget(bar)
        self._doc_stack = QStackedWidget(area)
        box.addWidget(self._doc_stack, 1)
        # The active project's scenes as tabs, under the viewport
        # (views/scene_tabs.py); each project keeps its own on/off.
        from views.scene_tabs import SceneTabRow
        scenes = self._scene_tabs = SceneTabRow(area)
        scenes.sceneClicked.connect(self._on_scene_tab)
        scenes.addRequested.connect(self._add_scene_from_tabs)
        scenes.menuRequested.connect(self._scene_tab_menu)
        scenes.barMenuRequested.connect(self._scene_bar_menu)
        scenes.renameRequested.connect(self._rename_scene_tab)
        scenes.moveRequested.connect(self._move_scene_tab)
        scenes.setVisible(False)
        from views.scene_player import ScenePlayer
        self.scene_player = ScenePlayer(self)
        self.scene_player.activeChanged.connect(self._on_player_active)
        # Previous View: the camera is read a few times a second and a
        # view it rests on goes into the active viewport's history.
        self._view_rest = None
        from PySide6.QtCore import QTimer
        self._view_rest_timer = QTimer(self)
        self._view_rest_timer.setInterval(self.VIEW_REST_MS)
        self._view_rest_timer.timeout.connect(self._note_view_at_rest)
        self._view_rest_timer.start()
        box.addWidget(scenes)
        # Every project closed: an empty, hatched area with only «+» above
        # (views/empty_area.py), in the stack's place — beside it, not in
        # it: the stack holds one widget per project. A blank project
        # waits behind it.
        from views.empty_area import EmptyArea
        empty = self._empty_area = EmptyArea(self._openable_suffixes, area)
        empty.filesDropped.connect(
            lambda files: [self.open_path(f) for f in files])
        empty.setVisible(False)
        box.insertWidget(box.indexOf(self._doc_stack) + 1, empty, 1)
        self._empty_on = False
        bar.menuRequested.connect(self._project_tab_menu)
        # The views button: the layouts of the project in front.
        from views.multi_view import LayoutPicker
        self._layout_picker = LayoutPicker(self)
        self._layout_picker.chosen.connect(self.set_view_layout)
        bar.viewsRequested.connect(self._pick_view_layout)
        self._doc.viewport = self._make_viewport()
        self._doc_stack.addWidget(self._doc.viewport)
        bar.add(self._doc)
        # Qt's own call: this class's setCentralWidget is the one extensions
        # see (one project's place in the stack), see centralWidget below.
        QMainWindow.setCentralWidget(self, area)
        # The window's child that tray drags restack is now this area,
        # not the viewport (eventFilter: ZOrderChange).
        area.installEventFilter(self)

        self._extension_docks: list = []   # side panels added by plugins
        self._build_toolbar()
        self._build_tray()
        self._build_menubar()
        self._build_statusbar()
        self._describe_buttons()

        self._saved_version = self.viewport.scene.version
        self._wire_viewport(self.viewport)

        # An .igz open in flight, a close that lands during it, and a
        # close that has been accepted for good (#1269).
        self._open_in_progress = False
        self._bringing_in = False       # open_path is reading, any format
        self._open_aborted = False
        self._closed = False

        # Toolbar/dock layout: the user's own arrangement survives sessions
        # (saved on close); a fresh profile starts from the factory layout
        # blob when one is shipped. Restored AFTER every toolbar and dock
        # exists — saveState matches them by objectName.
        st = QSettings()
        state = st.value("ui/window_state")
        # A first run: the side tray takes the factory width once the
        # window is up (see showEvent), not the one the blob was saved at.
        self._tray_width_pending = state is None
        # The factory toolbars are laid out whole on this screen (#1177).
        self._factory_toolbars = state is None
        if state is None:
            from core.paths import app_root
            factory = app_root() / "resources" / "ui" / "default_layout.state"
            if factory.is_file():
                state = factory.read_bytes()
        if state:
            self.restoreState(state)
        self._show_default_trays(st)
        self._place_new_toolbars(st)
        # Packed on the first show (see showEvent): the toolbars have no
        # geometry to read their order from until the window is laid out.
        self._toolbars_packed = False
        geo = st.value("ui/window_geometry")
        if geo:
            self.restoreGeometry(geo)
        # The very first start (nothing saved yet) fills the screen: a
        # small window in a corner looks broken. From then on it comes back
        # as it was closed, maximized or not.
        self.starts_maximized = not geo

        self._setup_autosave()
        self.workspace_profiles.restore_controls()
        # An untitled recovery slot on disk means the last session died with
        # unsaved work (a clean exit clears it) — offer it back, once the
        # window is up (QTimer 0: not during __init__, the viewport isn't
        # ready to paint a restored scene yet).
        from core import autosave
        if autosave.pending_untitled():
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, self._offer_untitled_recovery)

    def showEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().showEvent(event)
        if not getattr(self, "_toolbars_packed", True):
            from PySide6.QtCore import QTimer
            self._toolbars_packed = True
            QTimer.singleShot(0, self, self._pack_toolbars)
        if getattr(self, "_tray_width_pending", False):
            self._tray_width_pending = False
            self._give_tray_factory_width()
        if not getattr(self, "_ndof_connected", False):
            self._connect_ndof()
        # ---- Gamepad connection START ---------------------------------------
        if not getattr(self, "_gamepad_connected", False):
            self._connect_gamepad()
        # ---- Gamepad connection END -----------------------------------------
        if not self.__dict__.get("_float_restored"):
            # Floating panels come back once the window is up, over it.
            self._float_restored = True
            QTimer.singleShot(0, self, self._restore_floating_panels)

    # ---- 3D mouse (issue #108) ----------------------------------------------
    def _route_window_toggle(self, name: str, own):
        """A slot for a Window-menu toggle (clean screen, sidebar) that acts
        on the window being worked in. On macOS the menu bar is global: its
        Cmd+0 answered for the MODEL window even with the sheet composer in
        front — «al pulsarlo me lleva a la ventana del Modelador y le oculta
        todo» (#114). When the composer is the active window, the press goes
        to its own action and this one keeps its state."""
        def slot(on: bool) -> None:
            from PySide6.QtWidgets import QApplication
            comp = getattr(self, "_composer", None)
            if comp is not None and QApplication.activeWindow() is comp:
                mine = getattr(self, name)
                mine.blockSignals(True)
                mine.setChecked(not on)
                mine.blockSignals(False)
                getattr(comp, name).toggle()
                return
            own(on)
        return slot

    def _connect_ndof(self) -> None:
        """Listen to the 3D mouse (spacenavd on Linux, Raw Input on Windows,
        3DconnexionClient on macOS). Silent when there is no driver."""
        self._ndof_connected = True
        try:
            from views.ndof_input import shared_input
            dev = shared_input()
            dev.motion.connect(self._on_ndof_motion)
            dev.button.connect(self._on_ndof_button)
        except Exception as exc:  # noqa: BLE001 — never block the window
            import sys as _sys
            print(f"IngeTrazo: 3D mouse unavailable ({exc!r})",
                  file=_sys.stderr)

    def _on_ndof_motion(self, sample, dt: float) -> None:
        # Only the window being worked in moves (New Window makes several).
        if not self.isActiveWindow():
            return
        from core.ndof import apply_ndof
        from views.ndof_input import current_settings
        vp = self.viewport
        if apply_ndof(vp.camera, sample, dt, vp.height(), current_settings()):
            vp.update()

    def _on_ndof_button(self, number: int, down: bool) -> None:
        # The two buttons every model has: both fit the model, the usual
        # default for the right one and the most useful single command.
        from views.ndof_input import current_settings
        if (down and number in (0, 1) and self.isActiveWindow()
                and current_settings().enabled):
            self._on_zoom_extents()

    # ---- Gamepad utilities START -----------------------------------------
    def _connect_gamepad(self) -> None:
        """Listen to the gamepad (XInput on Windows, SDL2 through pygame
        elsewhere or for DirectInput mode). Silent when there is none."""
        self._gamepad_connected = True
        try:
            from views.gamepad_input import shared_input
            dev = shared_input()
            dev.motion.connect(self._on_gamepad_motion)
            dev.button.connect(self._on_gamepad_button)
        except Exception as exc:  # noqa: BLE001 — never block the window
            import sys as _sys
            print(f"IngeTrazo: gamepad unavailable ({exc!r})",
                  file=_sys.stderr)

    def _on_gamepad_motion(self, sample, dt: float) -> None:
        # Only the window being worked in moves, as with the 3D mouse.
        if not self.isActiveWindow():
            return
        from core.gamepad import apply_gamepad
        from views.gamepad_input import current_settings
        settings = current_settings()
        vp = self.viewport
        if settings.enabled and self._gamepad_to_walk(vp, sample, dt, settings):
            return
        # The point the eye turns about: the object selected last, or the
        # world point under the mouse when nothing is selected.
        pivot = vp.navigation_pivot() if settings.enabled else None
        if apply_gamepad(vp.camera, sample, dt, vp.height(), settings,
                         pivot=pivot):
            vp.update()

    def _gamepad_walkers(self, vp):
        """Who walks with the pad instead of the camera navigation: an
        extension's interactive session that asks for it (the
        Walkthrough's engineer), else the active tool when it walks (Walk,
        First Person)."""
        session = getattr(vp, "_interactive_session", None)
        tool = getattr(vp, "active_tool", None)
        return session, (tool if hasattr(tool, "on_gamepad") else None)

    def _gamepad_to_walk(self, vp, sample, dt, settings) -> bool:
        """A walk takes the sticks as a game does: True when one did."""
        session, tool = self._gamepad_walkers(vp)
        if session is None and tool is None:
            return False
        from core.gamepad import shaped
        walk = shaped(sample, settings)
        if session is not None and session.gamepad(walk, dt):
            return True
        if tool is not None and tool.on_gamepad(vp, walk, dt):
            vp.update()
            return True
        return False

    def _on_gamepad_button(self, name: str, down: bool) -> None:
        from views.gamepad_input import current_settings
        vp = self.viewport
        session, tool = self._gamepad_walkers(vp)
        if (session is not None or tool is not None) and (
                not down or (self.isActiveWindow() and current_settings().enabled)):
            if session is not None and session.gamepad_button(name, down):
                return
            fn = getattr(tool, "on_gamepad_button", None)
            if fn is not None and fn(vp, name, down):
                vp.update()
                return
        action = current_settings().button_actions.get(name, "none")
        if not down:
            # A release still stops a repeat, even when the window lost the
            # focus while the button was held.
            self._stop_gamepad_repeat(action)
            return
        if not (self.isActiveWindow() and current_settings().enabled):
            return
        self._run_gamepad_action(action)
        from core.gamepad import STEP_ACTIONS
        if action in STEP_ACTIONS:
            self._start_gamepad_repeat(action)

    #: While a step button is held it walks, one step every this long.
    _GAMEPAD_REPEAT_MS = 90

    def _gamepad_repeat_timer(self):
        timer = getattr(self, "_gamepad_repeat", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = QTimer(self)
            timer.setInterval(self._GAMEPAD_REPEAT_MS)
            timer.timeout.connect(self._repeat_gamepad_action)
            self._gamepad_repeat = timer
        return timer

    def _start_gamepad_repeat(self, action: str) -> None:
        self._gamepad_repeat_action = action
        self._gamepad_repeat_timer().start()

    def _stop_gamepad_repeat(self, action: str) -> None:
        timer = getattr(self, "_gamepad_repeat", None)
        if (timer is not None
                and getattr(self, "_gamepad_repeat_action", None) == action):
            timer.stop()
            self._gamepad_repeat_action = None

    def _repeat_gamepad_action(self) -> None:
        action = getattr(self, "_gamepad_repeat_action", None)
        if action is not None and self.isActiveWindow():
            self._run_gamepad_action(action)
        else:
            self._stop_gamepad_repeat(action)

    def _run_gamepad_action(self, action: str) -> None:
        """Carry out one button action from Preferences ▸ Gamepad."""
        if action in (None, "", "none"):
            return
        if action in ("top", "bottom", "front", "back", "left", "right",
                      "iso"):
            self._on_standard_view(action)
            return
        if action == "fit":
            self._on_zoom_extents()
            return
        if action == "projection":
            self._toggle_projection()
            return
        if action == "two_point":
            vp = self._active_view()
            vp.camera.toggle_two_point()
            vp.update()
            self._sync_projection_buttons(vp.camera.projection_mode())
            return
        from core.gamepad import STEP_ACTIONS, apply_button_step
        from views.gamepad_input import current_settings
        if action not in STEP_ACTIONS:
            return
        vp = self._active_view()
        pivot = vp.navigation_pivot()
        if apply_button_step(vp.camera, action, vp.height(), pivot=pivot,
                             settings=current_settings()):
            vp.update()
    # ---- Gamepad utilities END -------------------------------------------
    def _pack_toolbars(self) -> None:
        """Re-seat every docked toolbar so each takes exactly the length of
        what it holds, in the area, order and rows it already has.

        A saved layout (the factory blob or the user's own) stores each
        toolbar's LENGTH along its line, and ``restoreState`` applies it
        whatever the toolbar holds today: the Annotate bar came back 100 px
        longer than its six buttons (saved with bigger icons) and left a
        hole before Walkthrough — the youtuber's fresh install showed the
        walk icons stranded at the bottom of the column, and Marco's too
        (2026-09-20). Removing and adding a toolbar back drops the stored
        length for its size hint, which is all we ever want; nothing here
        lets a toolbar be stretched on purpose."""
        from PySide6.QtCore import Qt, QTimer
        was_maximized = bool(self.windowState() & Qt.WindowMaximized)
        areas = (Qt.LeftToolBarArea, Qt.RightToolBarArea,
                 Qt.TopToolBarArea, Qt.BottomToolBarArea)
        for area in areas:
            vertical = area in (Qt.LeftToolBarArea, Qt.RightToolBarArea)
            bars = [tb for tb in self.findChildren(QToolBar)
                    if not tb.isFloating() and self.toolBarArea(tb) == area]
            if len(bars) < 2:
                continue
            # rows first, then along the row — so breaks come back in place
            bars.sort(key=self._toolbar_seat_key(vertical))
            seats = [(tb, self.toolBarBreak(tb), tb.isVisibleTo(self))
                     for tb in bars]
            for tb, brk, shown in seats:
                self.removeToolBar(tb)
                if brk:
                    self.addToolBarBreak(area)
                self.addToolBar(area, tb)
                tb.setVisible(shown)
        self._wrap_toolbar_rows()
        if was_maximized and sys.platform == "win32":
            # Re-seating the bars can raise the window's minimum height above
            # the normal size Qt still holds when Windows has just maximized
            # it from Explorer; Qt then resizes to that minimum, drops the
            # maximized state, and Windows puts the flag back on a window
            # left 1296 × 901 in the corner (#800). Put it back, once the
            # repack has settled and again after the platform has answered.
            QTimer.singleShot(0, self, self._keep_maximized)
            QTimer.singleShot(500, self, self._keep_maximized)
            # Windows only: on Wayland a maximize lands asynchronously, so a
            # window can be flagged maximized at its normal size for a moment
            # at start-up and this would toggle it for nothing.

    def _toolbar_seat_key(self, vertical: bool):
        """Sort key of a docked toolbar: its row (its column, in a side
        area) first, then its place along it — in reading order. Right to
        left (#1067) the first bar of a row is the rightmost one; ordered
        by x they came back reversed and the overflow ate the first bars
        (Select, Undo…)."""
        rtl = self.isRightToLeft()

        def key(tb):
            g = tb.geometry()
            x = -(g.x() + g.width()) if rtl else g.x()
            return (x, g.y()) if vertical else (g.y(), x)
        return key

    def _keep_maximized(self) -> None:
        """Re-maximize a window that a toolbar repack left smaller than its
        screen. A window that really fills the screen is left alone."""
        from PySide6.QtCore import Qt
        if not self.isVisible() or self.isFullScreen():
            return
        screen = self.screen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        state = self.windowState()
        if (state & Qt.WindowMaximized
                and frame.width() >= 0.9 * avail.width()
                and frame.height() >= 0.9 * avail.height()):
            return
        self.setWindowState(state & ~Qt.WindowMaximized)
        self.setWindowState(state | Qt.WindowMaximized)

    def addToolBar(self, *args):  # noqa: N802 — Qt override
        """Every toolbar, the window's own and an extension's — at start-up
        or later from its menu — goes through here; a row that no longer
        fits on the screen is wrapped once the layout has settled."""
        result = super().addToolBar(*args)
        timer = self.__dict__.get("_toolbar_wrap_timer")
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._toolbar_wrap_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(0)
            timer.timeout.connect(self._wrap_toolbar_rows)
        timer.start()
        return result

    def _wrap_toolbar_rows(self) -> None:
        """Start a new row of toolbars where a row stops fitting on the
        screen. Qt never wraps a row by itself, and every toolbar keeps at
        least its handle and its overflow arrow: with the 52 extensions of
        the catalog installed, 34 toolbars shared the top row and the window
        could not be narrower than 2205 px on a 1477 px screen — Marco
        could not resize it (18-10). A row that fits is left as it is, so
        the user's own layout never moves.

        The factory layout is the exception (a fresh profile, or Restore
        default toolbars): there the window's own bars count whole, so one
        that does not fit starts the next row instead of shrinking to its
        first button. At 1366 × 768 the top row held them all squeezed —
        Panels showed only Styles and Layers its first button, with the
        layer list behind the overflow arrow (#1177). An extension's bar
        still counts by its minimum, or the catalog would fill the window
        with rows."""
        from PySide6.QtCore import Qt
        whole = (self._own_toolbars()
                 if getattr(self, "_factory_toolbars", False) else set())
        screen = self.screen()
        if screen is None or not self.isVisible():
            return
        self.layout().activate()
        avail = screen.availableGeometry()
        frame_w = self.frameGeometry().width() - self.width()
        # Whether a row does not fit even squeezed, which is what keeps the
        # window wider than the screen. A factory bar moved to the next row
        # only to be seen whole is no reason to resize the window: the side
        # tray paid for it with its width.
        held_wide = False
        wrapped = False
        for area in (Qt.TopToolBarArea, Qt.BottomToolBarArea,
                     Qt.LeftToolBarArea, Qt.RightToolBarArea):
            vertical = area in (Qt.LeftToolBarArea, Qt.RightToolBarArea)
            limit = self._toolbar_row_limit(vertical)
            bars = [tb for tb in self.findChildren(QToolBar)
                    if not tb.isFloating() and tb.isVisibleTo(self)
                    and self.toolBarArea(tb) == area]
            bars.sort(key=self._toolbar_seat_key(vertical))

            def length(tb, vertical=vertical):
                hint = (tb.sizeHint() if tb in whole
                        else tb.minimumSizeHint())
                return hint.height() if vertical else hint.width()
            rows = []
            for tb in bars:
                g = tb.geometry()
                line = g.x() if vertical else g.y()
                if not rows or rows[-1][0] != line:
                    rows.append((line, []))
                rows[-1][1].append(tb)
            rows = [r for _line, r in rows]
            if not vertical:
                held_wide = held_wide or any(
                    sum(tb.minimumSizeHint().width() for tb in row) > limit
                    for row in rows)
            for i, row in enumerate(rows):
                used = 0
                for j, tb in enumerate(row):
                    size = length(tb)
                    if j == 0 or used + size <= limit:
                        used += size
                        continue
                    self.insertToolBarBreak(tb)
                    wrapped = True
                    used = size
                    # In the factory layout the bars pushed out open the
                    # next row only when it has no room for them: Panels
                    # alone on a row of its own, above Solids and Layers,
                    # at 1536 px (#1177).
                    rest = row[j:]
                    nxt = rows[i + 1] if i + 1 < len(rows) else None
                    if (whole and nxt and self.toolBarBreak(nxt[0])
                            and sum(map(length, rest + nxt)) <= limit):
                        self.removeToolBarBreak(nxt[0])
                        rows[i + 1] = rest + nxt
                        break
        if wrapped:
            self.layout().activate()
            if held_wide and not self.isMaximized() \
                    and not self.isFullScreen() \
                    and self.frameGeometry().width() > avail.width():
                self.resize(avail.width() - frame_w, self.height())

    def _toolbar_row_limit(self, vertical: bool) -> int:
        """How long a row (a column, on a side) of toolbars may be on the
        window's screen."""
        screen = self.screen()
        if screen is None:
            return 1 << 30
        avail = screen.availableGeometry()
        if vertical:
            frame_h = self.frameGeometry().height() - self.height()
            return avail.height() - frame_h - self.menuBar().height() - 8
        return avail.width() - (self.frameGeometry().width() - self.width()) - 8

    def _own_toolbars(self) -> set:
        """The window's own toolbars — the ones the factory layout places —
        not an extension's."""
        own = set(getattr(self, "toolbars", {}).values())
        for name in ("panels_toolbar", "photo_match_toolbar"):
            tb = self.findChild(QToolBar, name)
            if tb is not None:
                own.add(tb)
        return own

    def restore_default_toolbars(self) -> None:
        """Window ▸ Restore default toolbars (and the right-click menu over
        a toolbar): every toolbar back where the factory layout has it —
        area, row, order — and shown. The panels are not touched:
        ``restoreState`` lays out every dock the blob names, so the docks
        go by another name meanwhile and the blob finds none of them.

        First the window's own bars go back to where a new window builds
        them, along the top in build order: a bar younger than the blob
        (Solid Tools) is not in it, and that is its factory place. A
        plugin's toolbar stays where it is."""
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDockWidget
        from core.paths import app_root
        factory = app_root() / "resources" / "ui" / "default_layout.state"
        if not factory.is_file():
            return
        # Laid out whole again on this screen (see _wrap_toolbar_rows).
        self._factory_toolbars = True
        own = list(self.toolbars.values())
        panels_tb = self.findChild(QToolBar, "panels_toolbar")
        if panels_tb is not None:
            own.append(panels_tb)
        hidden = {self.toolbars.get(k) for k in TOOLBARS_HIDDEN_BY_DEFAULT}
        for tb in own:
            self.removeToolBar(tb)
            self.addToolBar(Qt.TopToolBarArea, tb)
            tb.setVisible(tb not in hidden)
        docks = {d: d.objectName() for d in self.findChildren(QDockWidget)}
        rows = self._dock_tab_rows(docks)
        size = self.size()
        # The factory toolbars with the panels as they are now: restored
        # under other names instead, the factory layout left Qt a place kept
        # for each panel it names, saved on closing beside the real one —
        # Properties came back alone at the top (views/window_state.py).
        from views.window_state import with_toolbars_of
        mixed = with_toolbars_of(self.saveState(), factory.read_bytes())
        if mixed is not None:
            self.restoreState(QByteArray(mixed))
        else:
            for d, name in docks.items():
                d.setObjectName(f"_keep_{name}")
            try:
                self.restoreState(factory.read_bytes())
            finally:
                for d, name in docks.items():
                    d.setObjectName(name)
        # Laid out again, the docks may come back with their tabs
        # reordered, another in front. Put each row of tabs back as it was.
        for row, front in rows:
            for d in row[1:]:
                self.tabifyDockWidget(row[0], d)
            front.raise_()
        # Meanwhile they were docked one under the other: their heights
        # added up past the window, which grew to hold them and slid the
        # sidebar's handle down with the view. Back in their tabs, the
        # window goes back to its size.
        if self.size() != size:
            self.layout().activate()
            self.resize(size)
        # Not in the factory layout: hidden, as it starts; shown again, it
        # goes back to its first place beside the camera buttons.
        photo_tb = getattr(self, "_photo_toolbar", None)
        if photo_tb is not None:
            QSettings().remove(self._PHOTO_TOOLBAR_PLACED)
            photo_tb.hide()
        QTimer.singleShot(0, self, self._pack_toolbars)

    def _dock_tab_rows(self, docks) -> list:
        """Each row of tabbed docks on screen, in tab order, and the dock
        in front."""
        from PySide6.QtWidgets import QTabBar
        by_title = {d.windowTitle(): d for d in docks if d.isVisible()}
        rows = []
        for bar in self.findChildren(QTabBar):
            if bar.parent() is not self or not bar.isVisible():
                continue
            row = [by_title.get(bar.tabText(i)) for i in range(bar.count())]
            front = by_title.get(bar.tabText(bar.currentIndex()))
            if len(row) > 1 and None not in row and front is not None:
                rows.append((row, front))
        return rows

    def createPopupMenu(self):  # noqa: N802 — Qt override
        """Right-click over a toolbar: Qt's list of toolbars and panels,
        and under it the way back to the factory toolbars."""
        menu = super().createPopupMenu()
        if menu is None:
            menu = QMenu(self)
        menu.addSeparator()
        self._add_icon_size_menu(menu)
        act = getattr(self, "_act_reset_toolbars", None)
        if act is not None:
            menu.addSeparator()
            menu.addAction(act)
        return menu

    def _add_icon_size_menu(self, menu: QMenu) -> QMenu:
        """«Icon size ▸ Small · Normal · Large · Extra large» on the
        toolbars' right-click menu: the size of Preferences ▸ General ▸
        Toolbar icons, one click away. Small is the size the bars have
        by default."""
        from PySide6.QtGui import QActionGroup as _Group
        from views.icons import TOOLBAR_ICON_SIZES, toolbar_icon_px
        sub = QMenu(tr("Icon size"), menu)
        group = _Group(sub)
        group.setExclusive(True)
        current = toolbar_icon_px()
        for px, label in TOOLBAR_ICON_SIZES:
            act = sub.addAction(f"{tr(label)} ({px} px)")
            act.setCheckable(True)
            act.setChecked(px == current)
            act.setData(px)
            group.addAction(act)
            act.triggered.connect(
                lambda _c=False, v=px: self.set_toolbar_icon_size(v))
        menu.addAction(sub.menuAction())
        return sub

    def _place_new_toolbars(self, st) -> None:
        """A toolbar born after a profile saved its layout is unknown to
        that saved state, so Qt leaves it wherever it was created (the
        top). Put it where the factory layout has it, ONCE, and remember
        that: Marco's own arrangement keeps it from then on.

        Walkthrough (2026-09-19) goes at the left, under Annotate — below
        the 3D Text button, where Marco asked for it."""
        from PySide6.QtCore import Qt
        self._hide_photo_toolbar_once(st)
        key = "ui/placed/walkthrough"
        tb = self.toolbars.get("walkthrough")
        if tb is None or st.value(key) is not None:
            return
        if self.toolBarArea(tb) != Qt.LeftToolBarArea:
            self.removeToolBar(tb)
            self.addToolBar(Qt.LeftToolBarArea, tb)
            tb.show()
        st.setValue(key, 1)

    #: Set once the Camera from Photo toolbar has been hidden for a layout
    #: saved while it started shown (0.6.2 to 0.6.4).
    _PHOTO_TOOLBAR_HIDDEN = "ui/hidden_by_default/photo_match_toolbar"

    def _hide_photo_toolbar_once(self, st) -> None:
        """The Camera from Photo toolbar used to start shown, and a layout
        saved since keeps it shown though nobody asked for it. Hidden once,
        like a fresh start; shown again by the user, it stays."""
        tb = getattr(self, "_photo_toolbar", None)
        if tb is None or st.value(self._PHOTO_TOOLBAR_HIDDEN) is not None:
            return
        st.setValue(self._PHOTO_TOOLBAR_HIDDEN, 1)
        tb.hide()

    # ---- Auto-save (Preferences ▸ General) ----------------------------------
    def _setup_autosave(self) -> None:
        """(Re)arm the auto-save timer from settings — called at startup and
        by the Preferences dialog after a change."""
        from PySide6.QtCore import QTimer
        timer = getattr(self, "_autosave_timer", None)
        if timer is None:
            timer = self._autosave_timer = QTimer(self)
            timer.timeout.connect(self._on_autosave_tick)
        st = QSettings()
        enabled = str(_gs.value("autosave", "1", st)) != "0"
        minutes = max(1, min(60, int(_gs.value("autosave_min", 5, st))))
        timer.stop()
        if enabled:
            timer.start(minutes * 60 * 1000)

    def _on_autosave_tick(self) -> None:
        """Write the recovery slot — only when there is something new to
        keep, and never under the user's hands (a 283k-face save takes real
        time; mid-drag it would read as a freeze)."""
        from PySide6.QtWidgets import QApplication
        # Housekeeping that rides the same slow tick: a clean collection
        # now and then — never mid-gesture (over a big model it is ~0.3 s).
        import sys
        if sys.getallocatedblocks() > 40_000_000:
            self._gc_too_slow = True       # tens of millions of objects: ~5 s
        if getattr(self.viewport, "_last_pos", None) is None \
                and getattr(self.viewport, "_touch_gesture", None) is None \
                and not getattr(self, "_gc_too_slow", False):
            import gc
            import time
            t0 = time.perf_counter()
            gc.collect()
            # On a model of 14 million faces a full collection froze the
            # app for 4.5 s every five minutes (live profile, #158): once
            # one takes that long, the housekeeping stops for the session.
            if time.perf_counter() - t0 > 0.5:
                self._gc_too_slow = True
        if QApplication.mouseButtons() != Qt.NoButton:
            return                      # try again next tick
        # Every open project, the tabs behind too: each into its own slot.
        from core import autosave
        wrote = False
        for doc in list(self._documents):
            vp = doc.viewport
            if vp is None:
                continue
            if doc is self._doc and self._workspace is not None:
                continue                # parked; the workspace saves its own
            if not self._doc_is_dirty(doc):
                continue
            version = vp.scene.version
            if version == doc.autosaved_version:
                continue
            try:
                vp.scene.camera_home = self._camera_dict(vp)
                vp.scene.views_home = self._views_dict(doc)
                autosave.write(vp.scene, doc.path, untitled=doc.untitled_no)
            except Exception:  # noqa: BLE001 — recovery must never break modeling
                continue
            doc.autosaved_version = version
            wrote = True
        if wrote:
            self.statusBar().showMessage(tr("Auto-saved."), 2000)

    def _offer_untitled_recovery(self) -> None:
        """Offer back every untitled drawing the last session left in its
        auto-save slot — one per project tab it had — each into a tab."""
        from core import autosave
        for n, slot in autosave.pending_untitled():
            if any(d.untitled_no == n and not self._doc_is_blank(d)
                   for d in self._documents):
                continue                # this session already writes it
            self._recover_untitled(n, slot)

    def _recover_untitled(self, n: int, slot) -> None:
        from core import autosave
        answer = QMessageBox.question(
            self, tr("Recovered drawing"),
            tr("The last session ended without saving an untitled drawing "
               "(auto-saved copy found). Recover it?"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer != QMessageBox.Yes:
            autosave.clear(None, untitled=n)
            return
        if not self._doc_is_blank():
            self._new_document()
        # The slot stays this project's until a clean save names it.
        for d in self._documents:
            if d is not self._doc and d.untitled_no == n:
                d.untitled_no = self._free_untitled_no()
        self._doc.untitled_no = n
        try:
            # Never saved: its linked clouds have no folder to be relative
            # to, only their absolute paths.
            igz_format.load_into(self.viewport.scene, slot, link_dir=None)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("Open failed"), str(exc))
            return
        self.viewport.history.clear()
        self.viewport.reset_texture_cache()
        self._index_point_clouds()
        self._find_linked_clouds()
        self._current_path = None
        self._import_name = None
        self._saved_version = -1        # recovered ≠ saved: title shows *
        self.viewport.notify_scene_changed()
        self._sync_style_menu()
        self._sync_section_menu()
        self._update_title()

    def _build_tray(self) -> None:
        # Two role-based right-side docks (tabbed): Properties (what you're
        # working with) and Georef (the location workspace).
        self.tray = Tray(self)
        self.bim_tray = BimTray(self)
        self.georef_tray = GeorefTray(self)
        from views.outliner import ProjectBrowser
        self.project_browser = ProjectBrowser(self)
        from views.layers_panel import LayersDock
        self.layers_dock = LayersDock(self)
        # The Browser ordering by layer lists them as the Layers tab does.
        self.layers_dock.panel.orderChanged.connect(
            self.project_browser.outliner.on_layer_order_changed)
        # Scenes: a tab of its own beside Layers (#1158), no longer a
        # section of Properties.
        from views.tray import ScenesDock
        self.scenes_dock = ScenesDock(self)
        self.tray.scenes = self.scenes_dock.panel
        # Variables: the model's named measurements, read by «=ancho/2».
        # A tab few need open all the time: it starts closed, for a first
        # run and for a window that saved its tabs before it existed.
        from views.variables_panel import VariablesDock
        self.variables_dock = VariablesDock(self)
        if not hasattr(self, "_start_hidden"):
            self._start_hidden = set()
        self._start_hidden.add("tray_variables")
        # Styles: a tab too, closed until enabled in the panels list; the
        # Styles button opens it for a while (_on_styles). It was a window
        # of its own.
        from views.tray import StylesDock, StylesPanel
        self.styles_panel = StylesPanel(self)
        self.styles_dock = StylesDock(self, self.styles_panel)
        self._lay_out_trays()
        # The tabs show only an icon each (the name is their tooltip): the
        # name heads the panel instead, in place of the dock's own title
        # bar — _style_dock_tabs puts the header there. Scenes (#1158) has
        # no panel icon of its own yet: its thumbnails view's.
        for dock, key in ((self.tray, "panel_properties"),
                          (self.bim_tray, "panel_bim"),
                          (self.georef_tray, "panel_terrain"),
                          (self.project_browser, "panel_browser"),
                          (self.layers_dock, "layers_panel"),
                          (self.scenes_dock, "scenes_thumbs"),
                          (self.variables_dock, "panel_variables"),
                          (self.styles_dock, "styles")):
            self.set_dock_icon(dock, key)
            dock.setTitleBarWidget(QWidget(dock))
        self.tray.raise_()
        self._build_sidebar_handle()
        self._setup_side_docks()
        # (The panels follow the viewport's changes: see _wire_viewport.)
        # The Layers toolbar: the layer drop-down and the quick layer
        # actions, working through the Layers tab's panel.
        from views.layers_toolbar import LayersToolbar
        layers_tb = self._new_toolbar(tr("Layers"), "layers")
        self.toolbars["layers"] = layers_tb
        self.layers_toolbar = LayersToolbar(self, layers_tb)
        from views.components_toolbar import ComponentsToolbar
        components_tb = self._new_toolbar(tr("Components"), "components")
        self.toolbars["components"] = components_tb
        self.components_toolbar = ComponentsToolbar(self, components_tb)
        components_tb.hide()                # on from the toolbars menu

        # Styles opens its sidebar tab (for a while, when it is closed); the
        # fog (#1139) is part of the style and sits in its Background page.
        # Shadows and Dimension style remain toolbar dropdowns.
        from PySide6.QtWidgets import QToolButton, QWidgetAction
        from views.tray import DimensionStylePanel, ShadowsPanel
        self.fog_panel = self.styles_panel.fog
        self.shadows_panel = ShadowsPanel(self)
        self.dimstyle_panel = DimensionStylePanel(self)
        panels_tb = self._new_toolbar(tr("Panels"), "panels_toolbar")
        for panel, key, title, tip in (
                (self.styles_panel, "styles", tr("Styles"),
                 tr("How the model looks: faces, edges, background and "
                    "sky.")),
                (self.shadows_panel, "shadows", tr("Shadows"),
                 tr("The sun's shadows: on or off, the date, the time and "
                    "how dark they are.")),
                (self.dimstyle_panel, "dimension_style", tr("Dimension style"),
                 tr("How dimensions look: text, arrows, units and "
                    "precision."))):
            btn = QToolButton(panels_tb)
            btn.setIcon(tool_icon(key))
            btn.setToolTip(f"{title}\n{tip}")
            if key == "styles":
                btn.setObjectName("styles_button")
                btn.clicked.connect(self._on_styles)
            else:
                btn.setPopupMode(QToolButton.InstantPopup)
                btn.setStyleSheet(
                    "QToolButton::menu-indicator { image: none; }")
                menu = QMenu(btn)
                wa = QWidgetAction(menu)
                wa.setDefaultWidget(panel)
                menu.addAction(wa)
                btn.setMenu(menu)
            panels_tb.addWidget(btn)
            self._icon_actions.append((btn, key))

        # Terrain profile dock (Track G, G4) — hidden until requested.
        from views.profile_panel import ProfileDock
        self.profile_dock = ProfileDock(self)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.profile_dock)
        self.profile_dock.hide()

    def _on_styles(self) -> None:
        """The Styles button: the Styles tab in front. Enabled in the
        panels list, it is simply brought forward; closed, it opens for a
        while (show_tray_temporarily) — and a second click, with it in
        front, closes it again."""
        dock = self.styles_dock
        self.styles_panel.refresh()
        if self.tray_is_temporary(dock) and self._tray_in_front(dock):
            self.end_temporary_tray(dock)
        elif dock.isHidden():
            self.show_tray_temporarily(dock)
        else:
            self._show_tray(dock)

    def _new_toolbar(self, title: str, object_name: str) -> QToolBar:
        """A separate, independently draggable/floatable icons-only toolbar
        (Draw, Modify, View… each move on their own)."""
        from PySide6.QtCore import QSize
        tb = QToolBar(title, self)
        tb.setObjectName(object_name)
        tb.setMovable(True)
        tb.setFloatable(True)
        tb.setAllowedAreas(Qt.AllToolBarAreas)
        from views.icons import toolbar_icon_px
        px = toolbar_icon_px()
        tb.setIconSize(QSize(px, px))
        tb.setToolButtonStyle(Qt.ToolButtonIconOnly)
        tb.toggleViewAction().setStatusTip(tr("Show or hide this toolbar."))
        self.addToolBar(Qt.TopToolBarArea, tb)
        from views.icons import style_overflow_button
        style_overflow_button(tb)
        return tb

    def set_toolbar_icon_size(self, px: int) -> None:
        """Icon size for every toolbar — this window's and the composer's
        (open now or later: it reads the setting when it builds). From
        Preferences ▸ General; persisted."""
        from PySide6.QtCore import QSize
        from views.icons import save_toolbar_icon_px
        px = int(px)
        save_toolbar_icon_px(px)
        for tb in self.findChildren(QToolBar):
            tb.setIconSize(QSize(px, px))
        comp = getattr(self, "_composer", None)
        if comp is not None and hasattr(comp, "set_toolbar_icon_size"):
            comp.set_toolbar_icon_size(px)

    def _add_tool_button(self, tb: QToolBar, key: str) -> QAction:
        tool = self._tools[key]
        name = tr(tool.name)
        action = QAction(tool_icon(key), name, self)
        # The English name keys its shortcut (views/shortcuts.action_key):
        # read back from the translation, «Guide Point» came back as the
        # «Guide point» snap label that most languages translate the same.
        action.setProperty("source_text", tool.name)
        self._icon_actions.append((action, key))
        action.setCheckable(True)
        if tool.shortcut:
            seqs = [QKeySequence(tool.shortcut)]
            alt = getattr(tool, "shortcut_alt", None)
            if alt:
                seqs.append(QKeySequence(alt))
            action.setShortcuts(seqs)
        if tool.description:
            action.setStatusTip(tr(tool.description))
        from views.shortcuts import set_tooltip
        set_tooltip(action, name)
        action.triggered.connect(lambda _c, k=key: self._activate_tool(k))
        self._tool_group.addAction(action)
        tb.addAction(action)
        self._tool_actions[key] = action
        return action

    def _show_dynamic_options(self):
        from PySide6.QtWidgets import QDialog, QVBoxLayout
        from views.dynamic_panel import ComponentOptionsPanel, DynamicDialog
        dialog = getattr(self, "_dynamic_options_dialog", None)
        if dialog is None:
            dialog = self._dynamic_options_dialog = DynamicDialog(self)
            dialog.minimized_slot = 1
            dialog.setWindowFlag(Qt.WindowMinMaxButtonsHint, True)
            dialog.setWindowTitle(tr("Component options"))
            dialog.resize(520, 600)
            panel = ComponentOptionsPanel(self)
            QVBoxLayout(dialog).addWidget(panel)
            dialog.panel = panel
            dialog.timer = QTimer(dialog)
            dialog.timer.setInterval(150)
            dialog.timer.timeout.connect(panel.refresh)
            dialog.finished.connect(lambda _result: dialog.timer.stop())
        dialog.panel.refresh()
        dialog.timer.start()
        dialog.show()
        dialog.raise_()

    def _build_toolbar(self) -> None:
        self._tool_group = QActionGroup(self)
        self._tool_group.setExclusive(True)
        self.toolbars: dict[str, QToolBar] = {}
        # Icon size: Preferences ▸ General (views.icons.toolbar_icon_px).
        # (action, icon_key) pairs so programmatic icons can be re-drawn when
        # the palette flips (dark ↔ light) at runtime — see changeEvent below.
        self._icon_actions: list[tuple[QAction, str]] = []

        # One toolbar per task, each independently movable.
        layout = [
            ("main", tr("Main"), ["select", "lasso", "eraser", "paint"]),
            ("dynamic_components", tr("Dynamic components"), ["interact"]),
            ("draw", tr("Draw"),
             ["line", "freehand", "rectangle", "rotated_rect", "circle",
              "polygon", "arc", "arc3", "center_arc", "pie"]),
            # Push/Pull first (Marco, 2026-09-14), then move, rotate, scale, flip…
            ("modify", tr("Modify"), ["pushpull", "move", "rotate", "scale", "flip", "followme", "offset", "fillet"]),
            ("annotate", tr("Annotate"), ["tape", "protractor", "guide_point", "north", "dimension", "dimension_angular", "text", "geopath"]),
            ("sections", tr("Sections"), ["section", "section_box"]),
            # The Solid Tools toolbar, in the usual order.
            ("solids", tr("Solid Tools"),
             ["outer_shell", "solid_union", "solid_subtract", "solid_trim",
              "solid_intersect", "solid_split", "solid_split_plane"]),
            # Live Booleans (core/live_cut.py): one button per operation and
            # Opening to make them; the buttons after it act on what is
            # selected or open (_build_live_actions).
            ("live", tr("Live Booleans"),
             ["solid_live_union", "solid_live_cut", "solid_live_intersect",
              "live_opening"]),
            # The Walkthrough toolbar, in the usual order.
            ("walkthrough", tr("Walkthrough"),
             ["position_camera", "walk", "look_around", "first_person"]),
            # Draw ▸ Terrain's tools (TOOLBARS_HIDDEN_BY_DEFAULT).
            ("terrain", tr("Terrain"), list(TERRAIN_TOOLS)),
        ]
        for oname, title, keys in layout:
            tb = self._new_toolbar(title, oname)
            self.toolbars[oname] = tb
            for key in keys:
                self._add_tool_button(tb, key)
        dynamic = self.toolbars["dynamic_components"]
        options_action = dynamic.addAction(tool_icon("panel_properties"), tr("Component options…"),
                                           self._show_dynamic_options)
        attributes_action = dynamic.addAction(tool_icon("panel_options"), tr("Component attributes…"),
                                              lambda: self.tray.component_options.open_attributes())
        options_action.setStatusTip(tr("Redraw the component with these options (one undo step)"))
        attributes_action.setStatusTip(tr(
            "Make the selected component dynamic and edit its attributes and formulas"))
        self._icon_actions.extend(((options_action, "panel_properties"),
                                   (attributes_action, "panel_options")))
        # Off until the user turns it on (right-click over a toolbar, or
        # F3 ▸ Toolbars): most models never touch a terrain, nor a live
        # boolean (whose tools are in Tools ▸ Solid Tools as well).
        for oname in TOOLBARS_HIDDEN_BY_DEFAULT:
            if oname in self.toolbars:          # the later bars hide as built
                self.toolbars[oname].hide()

        self._build_live_actions(self.toolbars["live"])
        # Bridge (issue #614): a one-shot command, not a tool, so a plain
        # button after Fillet; Tools ▸ Bridge is this same action. No key
        # of its own: Repeat (Shift+R) does the next one, and Preferences
        # can give it one.
        from views.shortcuts import set_tooltip
        self._act_bridge = QAction(tool_icon("bridge"), tr("Bridge"), self)
        self._act_bridge.setStatusTip(tr(
            "Join two faces, a face and a line, or two lines with the faces "
            "between them."))
        set_tooltip(self._act_bridge, tr("Bridge"))
        self._act_bridge.triggered.connect(self._on_bridge)
        self.toolbars["modify"].addAction(self._act_bridge)
        self._icon_actions.append((self._act_bridge, "bridge"))
        # Make Faces: the faces the selected edges close, in place (lines
        # imported from a drawing file come in without them). A one-shot
        # command beside Bridge, the other one that builds faces.
        self._act_make_faces = QAction(tool_icon("make_faces"),
                                       tr("Make Faces"), self)
        self._act_make_faces.setStatusTip(tr(
            "Make the faces that the selected edges close, on those same "
            "edges."))
        set_tooltip(self._act_make_faces, tr("Make Faces"))
        self._act_make_faces.triggered.connect(self._on_make_faces)
        self.toolbars["modify"].addAction(self._act_make_faces)
        self._icon_actions.append((self._act_make_faces, "make_faces"))
        # Make Faces and Extrude: the same faces, each one straight into its
        # own solid of the height asked for — the step that nearly always
        # follows on an imported plan (walls, a slab, kerbs).
        self._act_make_faces_extrude = QAction(
            tool_icon("make_faces_extrude"), tr("Make Faces and Extrude…"),
            self)
        self._act_make_faces_extrude.setStatusTip(tr(
            "Make the faces that the selected edges close and extrude each "
            "one into its own solid group."))
        set_tooltip(self._act_make_faces_extrude,
                    tr("Make Faces and Extrude…"))
        self._act_make_faces_extrude.triggered.connect(
            lambda: self._on_make_faces_extrude())
        self.toolbars["modify"].addAction(self._act_make_faces_extrude)
        self._icon_actions.append((self._act_make_faces_extrude,
                                   "make_faces_extrude"))

        # Save, first on the Main bar (the composer's Sheet bar has had it
        # since the start; Marco, 2026-09-14: «el icono de guardar también en
        # modelo, antes de la flechita»). The shortcut stays on the menu
        # action, so Ctrl+S never becomes ambiguous.
        main_tb = self.toolbars["main"]
        act_save = QAction(tool_icon("save"), tr("Save"), self)
        act_save.setToolTip(f"{tr('Save')}  (Ctrl+S)")
        act_save.setStatusTip(tr(_SAVE_TIP))
        act_save.triggered.connect(self._on_save)
        first = main_tb.actions()[0] if main_tb.actions() else None
        main_tb.insertAction(first, act_save)
        main_tb.insertSeparator(first)
        self._icon_actions.append((act_save, "save"))
        self._act_save_tb = act_save

        # A pipette sits beside the material you paint with: it is
        # how you FIND the eyedropper. Alt+click does the same for people who
        # know the modifier — Marco asked for the button because that is what
        # he reaches for ("hay un icono al costado de pintura").
        self._act_eyedropper = QAction(
            tool_icon("eyedropper"), tr("Sample material"), self)
        self._act_eyedropper.setCheckable(True)
        from views.shortcuts import set_tooltip
        self._act_eyedropper.setStatusTip(tr(
            "Click a face to pick up its paint or texture "
            "(or hold Alt with the Paint tool)."))
        set_tooltip(self._act_eyedropper, tr("Sample material"))
        self._act_eyedropper.toggled.connect(self._on_toggle_eyedropper)
        main_tb.addAction(self._act_eyedropper)
        self._icon_actions.append((self._act_eyedropper, "eyedropper"))

        # The Sections toolbar carries the three usual display toggles next
        # to the tools: Section Cuts / Fill / Planes, then the section box's
        # own. Created here (the menubar builds later and reuses the same
        # actions).
        sec_tb = self.toolbars["sections"]
        sec_tb.addSeparator()

        def _sec_toggle(key: str, text: str, tip: str, slot):
            act = QAction(tool_icon(key), text, self)
            act.setCheckable(True)
            act.setChecked(True)
            act.setToolTip(text)
            act.setStatusTip(tip)
            act.toggled.connect(slot)
            self._icon_actions.append((act, key))
            sec_tb.addAction(act)
            return act

        # Three groups (#1552): the tools; what every cut shares — cut or
        # not, its fill, the frames — most used first; then the section
        # box's own three, after a separator of their own.
        self._act_show_scuts = _sec_toggle(
            "section_cuts", tr("Section Cuts"),
            tr("Cut the model open at its active section planes; off, the "
               "model shows whole."),
            lambda on: self._set_section_visibility("show_section_cuts", on))
        self._act_section_fill = _sec_toggle(
            "section_fill", tr("Section Fill"),
            tr("Fill the cut faces of a section with a solid colour."),
            lambda on: self._set_style_field("section_fill", on))
        self._act_show_splanes = _sec_toggle(
            "section_planes", tr("Section Planes"),
            tr("Show the section planes themselves; the cut they make "
               "stays either way."),
            lambda on: self._set_section_visibility("show_section_planes", on))
        sec_tb.addSeparator()
        # The section box's cut on and off: a button beside the tool (which
        # makes and edits boxes) and Camera ▸ Section Box — the same action.
        # Away: Tools ▸ Remove Section Box.
        self._act_section_box = QAction(tool_icon("section_box_cut"),
                                        tr("Section Box"), self)
        self._act_section_box.setCheckable(True)
        self._act_section_box.setText(tr("Cut with a section box"))
        self._act_section_box.setToolTip(tr("Cut with a section box"))
        self._icon_actions.append((self._act_section_box, "section_box_cut"))
        sec_tb.addAction(self._act_section_box)
        self._act_section_box.setStatusTip(tr(
            "Keep only what lies inside the section box; off, the box stays "
            "and the model shows whole."))
        self._act_section_box.toggled.connect(self._on_toggle_section_box)
        # Its frame on and off, beside it: the box that cuts keeps cutting
        # either way (the same as «Show the frame» on its right-click).
        self._act_section_box_frame = QAction(
            tool_icon("section_box_frame"), tr("Show the section box frame"),
            self)
        self._act_section_box_frame.setCheckable(True)
        self._act_section_box_frame.setToolTip(
            tr("Show the section box frame"))
        self._act_section_box_frame.setStatusTip(tr(
            "Show or hide the frame of the section box that cuts; the cut "
            "stays either way."))
        self._icon_actions.append((self._act_section_box_frame,
                                   "section_box_frame"))
        sec_tb.addAction(self._act_section_box_frame)
        self._act_section_box_frame.toggled.connect(
            self._on_toggle_section_box_frame)
        self._act_remove_section_box = QAction(
            tr("Remove Section Box"), self)
        self._act_remove_section_box.setStatusTip(tr(
            "Take the section box away; the model shows whole again."))
        self._act_remove_section_box.triggered.connect(
            self._on_remove_section_box)
        # Every box of the model at a glance: the ones that do not cut, in
        # grey, to see what there is and click one — without the Browser.
        self._act_show_all_section_boxes = QAction(
            tool_icon("section_boxes_all"), tr("Show all section boxes"),
            self)
        self._act_show_all_section_boxes.setCheckable(True)
        self._act_show_all_section_boxes.setToolTip(
            tr("Show all section boxes"))
        self._act_show_all_section_boxes.setStatusTip(tr(
            "Draw every section box of the model, the ones that do not cut "
            "in grey: click one to pick it."))
        self._icon_actions.append((self._act_show_all_section_boxes,
                                   "section_boxes_all"))
        sec_tb.addAction(self._act_show_all_section_boxes)
        self._act_show_all_section_boxes.toggled.connect(
            self._on_toggle_show_all_section_boxes)

        # 3D Text opens a dialog (it's a one-shot action, not a checkable tool),
        # so it gets its own button on the Annotate bar next to the 2D Text tool.
        self._act_3dtext = QAction(tool_icon("text3d"), tr("3D Text"), self)
        self._act_3dtext.setStatusTip(tr(_TEXT3D_TIP))
        self._act_3dtext.triggered.connect(self._on_insert_3d_text)
        self.toolbars["annotate"].addAction(self._act_3dtext)
        self._icon_actions.append((self._act_3dtext, "text3d"))

        # Spacebar returns to Select, the usual convention ("S" now
        # belongs to Scale, as users of push/pull modellers expect).
        select_action = self._tool_actions["select"]
        select_action.setShortcuts([QKeySequence(Qt.Key_Space)])

        # View toolbar: camera nav (Orbit / Pan / Zoom / Zoom Window) + Zoom
        # Extents + iso view.
        view_tb = self._new_toolbar(tr("View"), "view")
        self.toolbars["view"] = view_tb
        self._nav_actions: dict[str, QAction] = {}
        for key, label, short, tip in [
            ("orbit", "Orbit", "O", "Left-drag to rotate the view."),
            ("pan", "Pan", "H", "Left-drag to slide the view."),
            ("zoom", "Zoom", "Z", "Drag up or down to zoom in or out."),
            ("zoom_window", "Zoom Window", "",
             "Drag a box to zoom to that region."),
        ]:
            action = QAction(tool_icon(key), tr(label), self)
            action.setCheckable(True)
            if short:
                action.setShortcut(QKeySequence(short))
            action.setStatusTip(tr(tip))
            set_tooltip(action, tr(label))  # names the keys, as tools do
            action.triggered.connect(lambda _c, k=key: self._activate_nav(k))
            self._tool_group.addAction(action)
            view_tb.addAction(action)
            self._nav_actions[key] = action
            self._icon_actions.append((action, key))
        view_tb.addSeparator()
        # ONE action for Zoom Extents, shared with the Camera menu below.
        # It used to be built twice — same key on two QActions is a Qt
        # ambiguity, and an ambiguous shortcut fires NEITHER, so F2 did
        # nothing at all. Shift+Z is the usual key for it; F2 stays as
        # an alternate because it is the one that was documented here.
        act_ze = QAction(tool_icon("zoom_extents"), tr("Zoom Extents"), self)
        self._icon_actions.append((act_ze, "zoom_extents"))
        act_ze.setShortcuts([QKeySequence("Shift+Z"), QKeySequence("F2")])
        act_ze.setStatusTip(tr("Frame the whole model in the view."))
        from views.shortcuts import set_tooltip
        set_tooltip(act_ze, tr("Zoom Extents"))
        act_ze.triggered.connect(self._on_zoom_extents)
        view_tb.addAction(act_ze)
        self._act_zoom_extents = act_ze

        # Zoom Selection: the same framing over the selection alone. With
        # nothing selected it does nothing (Zoom Extents is one key away).
        act_zs = QAction(tool_icon("zoom_selection"), tr("Zoom Selection"), self)
        self._icon_actions.append((act_zs, "zoom_selection"))
        act_zs.setShortcut(QKeySequence("Ctrl+Alt+Z"))
        act_zs.setStatusTip(tr("Frame the selection in the view."))
        set_tooltip(act_zs, tr("Zoom Selection"))
        act_zs.triggered.connect(self._on_zoom_selection)
        view_tb.addAction(act_zs)
        self._act_zoom_selection = act_zs

        # Previous / Next View: the views the camera rested on, back and
        # forth (core/view_history.py). Menu only — the toolbars stay as
        # they were; Alt+Left / Alt+Right are back and forward everywhere.
        act_vp = QAction(tr("Previous View"), self)
        act_vp.setObjectName("view_previous")
        act_vp.setShortcut(QKeySequence("Alt+Left"))
        act_vp.setStatusTip(tr("Back to the view before the last camera move."))
        act_vp.triggered.connect(self._on_view_previous)
        self.addAction(act_vp)
        self._act_view_previous = act_vp
        act_vn = QAction(tr("Next View"), self)
        act_vn.setObjectName("view_next")
        act_vn.setShortcut(QKeySequence("Alt+Right"))
        act_vn.setStatusTip(tr("Forward again, after Previous View."))
        act_vn.triggered.connect(self._on_view_next)
        self.addAction(act_vn)
        self._act_view_next = act_vn

        # Standard-views toolbar: one-shot camera orientations, icon-only.
        views_tb = self._new_toolbar(tr("Standard Views"), "views")
        self.toolbars["views"] = views_tb
        # Order as Marco reads them (2026-09-14): iso, top, front, right,
        # left, back, bottom — the two you use most right after the iso.
        # The keys go by comfort, not by this order: the left hand holds
        # Ctrl with the little finger and reaches 1-4 without leaving the
        # keys, so the four daily views (plan, elevation, side, 3D) take
        # them and the rare ones sit further away. The digits alone type a
        # measure in the value box (views/shortcuts.py, reserved_reason).
        self._view_actions = {}
        for key, label, icon, keys in [
            ("iso", "Isometric", "view_iso", "Ctrl+4"),
            ("top", "Top", "view_top", "Ctrl+1"),
            ("front", "Front", "view_front", "Ctrl+2"),
            ("right", "Right", "view_right", "Ctrl+3"),
            ("left", "Left", "view_left", "Ctrl+6"),
            ("back", "Back", "view_back", "Ctrl+5"),
            ("bottom", "Bottom", "view_bottom", "Ctrl+7"),
        ]:
            act = QAction(tool_icon(icon), tr(label), self)
            act.setShortcut(QKeySequence(keys))
            act.setStatusTip(tr(_VIEW_TIPS[key]))
            set_tooltip(act, tr(label))
            act.triggered.connect(lambda _c, k=key: self._on_standard_view(k))
            views_tb.addAction(act)
            self._icon_actions.append((act, icon))
            self._view_actions[key] = act

        # Projection quick buttons, one click each instead of Camera ▸:
        # parallel, perspective, two-point (verticals kept vertical, the
        # usual view for an architectural presentation). One of the three
        # is always down; the viewport says when anything else (Shift+P, a
        # scene, a saved view) changed the projection.
        views_tb.addSeparator()
        self._projection_group = QActionGroup(self)
        self._projection_group.setExclusive(True)
        self._projection_actions: dict[str, QAction] = {}
        for mode, label, tip in [
            ("parallel", "Parallel Projection",
             "No vanishing points: measured elevations, plans and "
             "isometrics."),
            ("perspective", "Perspective",
             "The view as the eye sees it."),
            ("two_point", "Two-Point Perspective",
             "Vertical lines stay vertical, the usual view for "
             "architectural presentations."),
        ]:
            icon = "proj_" + mode
            act = QAction(tool_icon(icon), tr(label), self)
            act.setObjectName("projection_" + mode)
            act.setCheckable(True)
            act.setStatusTip(tr(tip))
            set_tooltip(act, tr(label))     # names the keys, if given any
            act.triggered.connect(
                lambda _c, m=mode: self._set_projection(m))
            self._projection_group.addAction(act)
            views_tb.addAction(act)
            self._icon_actions.append((act, icon))
            self._projection_actions[mode] = act
        self._sync_projection_buttons(self.viewport.camera.projection_mode())

    def _describe_buttons(self) -> None:
        """A toolbar button's tooltip says what it does under its name and
        keys, as Blender's do: the action's status tip, the sentence the
        status bar shows for its menu entry. Run once the menus — which
        give some of the toolbar actions their tip — are built."""
        for tb in self.findChildren(QToolBar):
            for act in tb.actions():
                tip = act.statusTip()
                if tip and tip not in act.toolTip():
                    act.setToolTip(f"{act.toolTip()}\n{tip}")

    #: Camera ▸ Oblique Projection (#1257): (object name, label, kind,
    #: angle). The usual set squares; Camera Settings takes any other.
    OBLIQUE_PRESETS = (
        ("oblique_cavalier_45", "Cavalier 45°", "cavalier", 45.0),
        ("oblique_cabinet_30", "Cabinet 30°", "cabinet", 30.0),
        ("oblique_cabinet_45", "Cabinet 45°", "cabinet", 45.0),
        ("oblique_cabinet_60", "Cabinet 60°", "cabinet", 60.0),
        ("oblique_military_45", "Military 45°", "military", 45.0),
        ("oblique_military_30", "Military 30°/60°", "military", 30.0),
    )

    def _build_oblique_menu(self, camera_menu) -> None:
        """Camera ▸ Oblique Projection: the classic oblique views a click
        away (#1257); the angle, side and reduction of any of them are in
        Camera Settings."""
        from core.camera import Oblique
        menu = camera_menu.addMenu(tr("Oblique Projection"))
        menu.menuAction().setObjectName("oblique_projection_menu")
        menu.menuAction().setStatusTip(tr(
            "Cavalier, cabinet and military views: parallel, with the depth "
            "drawn slanted, as by hand with a set square."))
        self._oblique_menu = menu
        self._oblique_actions: list[tuple[QAction, object]] = []
        tips = {
            "cavalier": "The face turned to you true; the depth slanted and "
                        "drawn whole.",
            "cabinet": "The face turned to you true; the depth slanted and "
                       "drawn at half.",
            "military": "The plan true and turned; the heights drawn "
                        "straight up.",
        }
        for name, label, kind, angle in self.OBLIQUE_PRESETS:
            act = QAction(tr(label), self)
            act.setObjectName(name)
            act.setCheckable(True)
            act.setStatusTip(tr(tips[kind]))
            preset = Oblique(kind, angle)
            act.triggered.connect(
                lambda _c=False, o=preset: self._set_oblique(o))
            menu.addAction(act)
            self._oblique_actions.append((act, preset))
        menu.aboutToShow.connect(self._sync_oblique_menu)

    def _sync_oblique_menu(self) -> None:
        """Tick the preset the active view shows, if it shows one."""
        cam = self._active_view().camera
        shown = cam.oblique if cam.is_oblique() else None
        for act, preset in getattr(self, "_oblique_actions", ()):
            act.setChecked(shown == preset)

    def _set_oblique(self, oblique) -> None:
        """An oblique projection in the active view only."""
        vp = self._active_view()
        vp.set_oblique(oblique)
        self._sync_projection_buttons(vp.camera.projection_mode())
        self._sync_oblique_menu()

    def _sync_projection_buttons(self, mode: str) -> None:
        # An oblique view is a parallel one, drawn slanted: that button
        # stays down, and a click on it gives the plain parallel view.
        act = self._projection_actions.get(
            "parallel" if mode == "oblique" else mode)
        if act is not None and not act.isChecked():
            act.setChecked(True)

    def _set_projection(self, mode: str) -> None:
        """Parallel, perspective or two-point, in the active view only."""
        vp = self._active_view()
        vp.set_projection(mode)
        self._sync_projection_buttons(vp.camera.projection_mode())

    def _toggle_projection(self) -> None:
        """Shift+P, in the active view only."""
        vp = self._active_view()
        vp.toggle_projection()
        self._sync_projection_buttons(vp.camera.projection_mode())

    def on_active_view_changed(self) -> None:
        """Another of several views is worked in (or back to one view): the
        Styles and the projection buttons show what that view shows."""
        self._sync_style_menu()
        if self.__dict__.get("_projection_actions"):
            self._sync_projection_buttons(
                self._active_view().camera.projection_mode())

    def _refresh_toolbar_icons(self) -> None:
        """Re-draw the programmatic toolbar icons for the current palette so a
        dark ↔ light theme switch (while the app is open) doesn't leave the
        icons in the previous theme's ink — they were baked at build time."""
        for action, key in getattr(self, "_icon_actions", []):
            action.setIcon(tool_icon(key))
        for dock in self._sidebar_docks():
            key = dock.property("icon_key")
            if key:
                self.set_dock_icon(dock, str(key))
        from PySide6.QtWidgets import QDockWidget, QToolButton
        from views.icons import letter_icon
        for dock in self.findChildren(QDockWidget):
            letter = dock.property("icon_letter")
            if letter and dock.parent() is self:
                dock.setWindowIcon(letter_icon(str(letter)))
        for btn in self.findChildren(QToolButton, "panel_options_button"):
            btn.setIcon(tool_icon("panel_options"))
        self._sync_tab_icons()
        layers = getattr(getattr(self, "layers_dock", None), "panel", None)
        if layers is not None:
            layers.refresh_icons()
        browser = getattr(getattr(self, "project_browser", None),
                          "outliner", None)
        if browser is not None:
            browser.refresh_icons()
        bar = getattr(self, "layers_toolbar", None)
        if bar is not None:
            bar.refresh_icons()

    def changeEvent(self, event) -> None:
        # Qt posts these when the OS/Qt theme (palette) flips at runtime.
        if event.type() in (
            QEvent.ApplicationPaletteChange,
            QEvent.PaletteChange,
            QEvent.ThemeChange,
        ):
            self._refresh_toolbar_icons()
        if event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange):
            self.sync_covered_paint()
            # What waited while the composer covered this window (each
            # waits again while it still does).
            if self.__dict__.get("_sheet_strip_pending"):
                self._refresh_sheet_tabs()
            if self.__dict__.get("_viewport_pending"):
                self.update_viewport_when_seen()
        super().changeEvent(event)

    def _build_menubar(self) -> None:
        menubar = self.menuBar()

        # File menu
        # Each menu keeps its English name as its shortcut key: some
        # languages say one word for two names (Japanese 面 for Faces
        # and faces, 投影 for Projection and Project).
        file_menu = menubar.addMenu(tr("File"))
        file_menu.menuAction().setProperty("source_text", "File")
        for action in self._file_actions():
            if isinstance(action, QMenu):
                file_menu.addMenu(action)
            else:
                file_menu.addAction(action)
        # Greyed out for a project never saved: it has no folder yet.
        file_menu.aboutToShow.connect(self._sync_open_location)

        # Edit menu
        edit_menu = menubar.addMenu(tr("Edit"))
        edit_menu.menuAction().setProperty("source_text", "Edit")
        self._act_simplify_mesh = QAction(tr("Simplify Mesh…"), self)
        self._act_simplify_mesh.setToolTip(tr(
            "Simplify Mesh — merge coplanar and near-coplanar faces"))
        self._act_simplify_mesh.triggered.connect(self._on_simplify_mesh)

        self._undo_action = QAction(tr("Undo"), self)
        self._undo_action.setStatusTip(tr(
            "Take back the last change to the model."))
        self._undo_action.setShortcut(QKeySequence.Undo)
        self._undo_action.triggered.connect(self._on_undo)
        edit_menu.addAction(self._undo_action)

        self._redo_action = QAction(tr("Redo"), self)
        self._redo_action.setStatusTip(tr(
            "Bring back the change that was just undone."))
        # Both keys, spelled out: Ctrl+Y (Windows' habit) and Ctrl+Shift+Z
        # (Linux and macOS). The platform's «Redo» key is Ctrl+Shift+Z on
        # KDE and GNOME, so it came out twice and Ctrl+Y not at all — and a
        # key listed twice on one action did not fire (#313, @RaphaelNunes10).
        self._redo_action.setShortcuts(
            [QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")]
        )
        self._redo_action.triggered.connect(self._on_redo)
        edit_menu.addAction(self._redo_action)

        # Blender's Shift+R (R alone is the Rectangle), and the first entry
        # of the right-click menu. Not Enter, not Space: Space is the usual
        # Select, and a habit-pressed key that repeats could bring back the
        # Eraser or run Explode on whatever happens to be selected.
        self._repeat_action = QAction(tr("Repeat last command"), self)
        self._repeat_action.setStatusTip(tr(
            "Run the last command again, on what is selected now."))
        # Its text names what it would repeat, so the shortcut editor (#138)
        # needs a key that does not change with it.
        self._repeat_action.setObjectName("repeat_last_command")
        self._repeat_action.setShortcut(QKeySequence("Shift+R"))
        self._repeat_action.setEnabled(False)
        self._repeat_action.triggered.connect(self.repeat_last_command)
        edit_menu.addAction(self._repeat_action)
        # On the Main toolbar right after the pointer, the usual place
        # (Marco, 23-09). The SAME actions as the Edit menu: a second QAction
        # with Ctrl+Z would make the shortcut ambiguous, and an ambiguous
        # shortcut fires neither (the F2 lesson on Zoom Extents).
        main_tb = getattr(self, "toolbars", {}).get("main")
        if main_tb is not None:
            from views.icons import tool_icon
            for act, key, tip in ((self._undo_action, "undo", tr("Undo")),
                                  (self._redo_action, "redo", tr("Redo"))):
                act.setIcon(tool_icon(key))
                from views.shortcuts import set_tooltip
                set_tooltip(act, tip)
                self._icon_actions.append((act, key))
            # After the selection tools: Select, then the Lasso.
            after = (self._tool_actions.get("lasso")
                     or self._tool_actions.get("select"))
            acts = main_tb.actions()
            nxt = (acts[acts.index(after) + 1]
                   if after in acts and acts.index(after) + 1 < len(acts)
                   else None)
            for act in (self._undo_action, self._redo_action):
                if nxt is None:
                    main_tb.addAction(act)
                else:
                    main_tb.insertAction(nxt, act)

        edit_menu.addSeparator()

        cut_action = QAction(tr("Cut"), self)
        cut_action.setStatusTip(tr(
            "Take the selection out of the model and keep it to paste "
            "elsewhere."))
        cut_action.setShortcut(QKeySequence.Cut)
        cut_action.triggered.connect(lambda: self.viewport.cut_selection())
        edit_menu.addAction(cut_action)

        copy_action = QAction(tr("Copy"), self)
        copy_action.setStatusTip(tr(
            "Keep a copy of the selection to paste here or in another "
            "IngeTrazo window."))
        copy_action.setShortcut(QKeySequence.Copy)
        copy_action.triggered.connect(lambda: self.viewport.copy_selection())
        edit_menu.addAction(copy_action)

        paste_action = QAction(tr("Paste"), self)
        paste_action.setStatusTip(tr(
            "Place what was cut or copied, with a click where it goes."))
        paste_action.setShortcut(QKeySequence.Paste)
        paste_action.triggered.connect(self._on_paste)
        edit_menu.addAction(paste_action)

        paste_in_place_action = QAction(tr("Paste in Place"), self)
        paste_in_place_action.setStatusTip(tr(
            "Paste the copy exactly where the original was, in the group "
            "that is open — to move things into or out of groups without "
            "shifting them."))
        paste_in_place_action.setShortcut(QKeySequence("Ctrl+Alt+V"))
        paste_in_place_action.triggered.connect(self._on_paste_in_place)
        edit_menu.addAction(paste_in_place_action)

        edit_menu.addSeparator()

        select_all_action = QAction(tr("Select All"), self)
        select_all_action.setStatusTip(tr(
            "Select everything: edges, faces, groups and dimensions."))
        select_all_action.setShortcut(QKeySequence.SelectAll)
        select_all_action.triggered.connect(self._on_select_all)
        edit_menu.addAction(select_all_action)

        # Edit ▸ Invert Selection, the usual shortcut.
        invert_action = QAction(tr("Invert Selection"), self)
        invert_action.setStatusTip(tr(
            "Select what is not selected, and drop what is."))
        invert_action.setShortcut(QKeySequence("Ctrl+Shift+I"))
        invert_action.triggered.connect(self._on_invert_selection)
        edit_menu.addAction(invert_action)

        # Edit ▸ Select none, the usual shortcut.
        select_none_action = QAction(tr("Select None"), self)
        select_none_action.setStatusTip(tr(
            "Deselect everything: edges, faces, groups and dimensions."))
        select_none_action.setShortcut(QKeySequence("Ctrl+T"))
        select_none_action.triggered.connect(self._on_select_none)
        edit_menu.addAction(select_none_action)

        edit_menu.addSeparator()

        group_action = QAction(tr("Make Group"), self)
        group_action.setStatusTip(tr(
            "Wrap the selection in a group that moves as one and keeps "
            "apart from the geometry around it."))
        group_action.setShortcut(QKeySequence("Ctrl+G"))
        group_action.triggered.connect(self._on_make_group)
        edit_menu.addAction(group_action)

        component_action = QAction(tr("Make Component…"), self)
        component_action.setStatusTip(tr(
            "Turn the selection into a component: every copy shares it, "
            "so changing one changes them all."))
        component_action.setShortcut(QKeySequence("G"))   # the usual G
        component_action.triggered.connect(self._on_make_component)
        edit_menu.addAction(component_action)

        explode_action = QAction(tr("Explode Group"), self)
        explode_action.setStatusTip(tr(
            "Break the selected groups apart, back into the geometry "
            "around them."))
        explode_action.setShortcut(QKeySequence("Ctrl+Shift+G"))
        explode_action.triggered.connect(self._on_explode_group)
        edit_menu.addAction(explode_action)

        # Edit ▸ Intersect Faces (core/intersect.py).
        self._intersect_menu = QMenu(tr("Intersect Faces"), edit_menu)
        self._fill_intersect_menu(self._intersect_menu)
        edit_menu.addMenu(self._intersect_menu)

        split_action = QAction(tr("Split into Pieces"), self)
        split_action.setStatusTip(tr(
            "Regroup the selected group by the pieces that do not touch; "
            "explode it afterwards for each piece on its own."))
        split_action.triggered.connect(self._on_split_into_pieces)
        # Edit ▸ Geometry: the clean-up commands (Marco, 17-12: the menu
        # had grown too long).
        geometry_menu = edit_menu.addMenu(tr("Geometry"))
        geometry_menu.menuAction().setProperty("source_text", "Geometry")
        geometry_menu.addAction(split_action)

        geometry_menu.addAction(self._act_simplify_mesh)

        convert_path_action = QAction(tr("Convert Path to Geometry"), self)
        convert_path_action.setStatusTip(tr(
            "Turn the selected paths into edges of the model; a closed "
            "path becomes a face, ready to push up."))
        convert_path_action.triggered.connect(self._on_convert_geopath)
        geometry_menu.addAction(convert_path_action)

        delete_guides_action = QAction(tr("Delete Guides"), self)
        delete_guides_action.setStatusTip(tr(
            "Remove every guide line and guide point from the model."))
        delete_guides_action.triggered.connect(self._on_delete_guides)
        geometry_menu.addAction(delete_guides_action)

        edit_menu.addSeparator()

        # Edit ▸ Hide and Edit ▸ Unhide ▸ Last / All. Hide takes
        # the selected OBJECTS (groups, components) and edges; there was
        # only «Ocultar aristas» and Rafael looked for the object one and
        # did not find it (2026-09-16, 38:40). The keys sit on Ctrl+H
        # because H alone is Pan and Shift+H the Protractor; Shift adds
        # the way back for everything.
        hide_action = QAction(tr("Hide"), self)
        hide_action.setShortcut(QKeySequence("Ctrl+H"))
        hide_action.setStatusTip(tr(
            "Stop showing the selected objects, faces and edges; they "
            "stay in the document until unhidden."))
        hide_action.triggered.connect(self._on_hide)
        edit_menu.addAction(hide_action)

        unhide_menu = edit_menu.addMenu(tr("Unhide"))
        unhide_menu.menuAction().setProperty("source_text", "Unhide")
        unhide_selected_action = QAction(tr("Selected"), self)
        unhide_selected_action.setStatusTip(tr(
            "Show again the hidden things that are selected — Hidden "
            "Objects or Hidden Geometry lets you select them."))
        unhide_selected_action.triggered.connect(self._on_unhide_selected)
        unhide_menu.addAction(unhide_selected_action)
        unhide_last_action = QAction(tr("Last"), self)
        unhide_last_action.setStatusTip(tr(
            "Show again what the last hiding put away."))
        unhide_last_action.triggered.connect(self._on_unhide_last)
        unhide_menu.addAction(unhide_last_action)
        unhide_all_action = QAction(tr("All"), self)
        unhide_all_action.setShortcut(QKeySequence("Ctrl+Shift+H"))
        unhide_all_action.setStatusTip(tr(
            "Show again everything that is hidden."))
        unhide_all_action.triggered.connect(self._on_unhide_all)
        unhide_menu.addAction(unhide_all_action)

        # Soften Edges (#831): the selection's edges soft or hard by the
        # angle their faces fold — all at once, where Soften goes by hand.
        soften_action = QAction(tr("Soften Edges…"), self)
        soften_action.setStatusTip(tr(
            "Soften the selected edges whose faces fold up to an angle, "
            "and harden the others."))
        soften_action.triggered.connect(self.show_soften_dialog)
        edit_menu.addSeparator()
        edges_menu = edit_menu.addMenu(tr("Edges"))
        edges_menu.menuAction().setProperty("source_text", "Edges")
        faces_menu = edit_menu.addMenu(tr("Faces"))
        faces_menu.menuAction().setProperty("source_text", "Faces")
        edges_menu.addAction(soften_action)

        reverse_action = QAction(tr("Reverse Faces"), self)
        reverse_action.setStatusTip(tr(
            "Swap the front and back sides of the selected faces."))
        reverse_action.triggered.connect(self._on_reverse_faces)
        faces_menu.addAction(reverse_action)

        orient_action = QAction(tr("Orient Faces"), self)
        orient_action.setStatusTip(tr(
            "Turn every face connected to the selected one so its front "
            "side matches."))
        orient_action.triggered.connect(self._on_orient_faces)
        faces_menu.addAction(orient_action)

        heal_action = QAction(tr("Heal Overlapping Faces"), self)
        heal_action.setStatusTip(tr(
            "Remove the faces left lying over their own subdivisions "
            "after drawing or erasing."))
        heal_action.triggered.connect(self._on_heal_overlaps)
        faces_menu.addAction(heal_action)

        join_action = QAction(tr("Join Segments"), self)
        join_action.setStatusTip(tr(
            "Join collinear segments into single lines: the selected ones, "
            "or all of them when nothing is selected."))
        join_action.triggered.connect(self._on_join_segments)
        edges_menu.addAction(join_action)

        rebuild_action = QAction(tr("Rebuild Faces (Planar)"), self)
        rebuild_action.setStatusTip(tr(
            "Work the faces out again from the edges: on the plane of the "
            "selected faces, or over the whole drawing when it is flat."))
        rebuild_action.triggered.connect(self._on_rebuild_planar)
        faces_menu.addAction(rebuild_action)

        # Camera menu (navigation + projection + canned views)
        camera_menu = menubar.addMenu(tr("Camera"))
        camera_menu.menuAction().setProperty("source_text", "Camera")

        standard_menu = camera_menu.addMenu(tr("Standard Views"))
        standard_menu.menuAction().setProperty("source_text", "Standard Views")
        # The SAME actions as the toolbar buttons: two actions holding one
        # key leave it dead (tests/test_shortcuts.py).
        for key in ("top", "bottom", "front", "back", "left", "right", "iso"):
            standard_menu.addAction(self._view_actions[key])

        camera_menu.addAction(self._act_zoom_extents)   # la MISMA del botón
        camera_menu.addAction(self._act_zoom_selection)
        camera_menu.addAction(self._act_view_previous)
        camera_menu.addAction(self._act_view_next)

        # Scenes as window actions, so they can take keys of one's own in
        # Preferences ▸ Shortcuts (#695, discussions #639 and #640): the
        # Scenes panel's buttons were the only way in. No factory keys —
        # the known interface stays as it was. Each runs what its button
        # runs; the others act on the scene selected in the panel. Show,
        # Rename and Duplicate are here too, so the panel, the scene tabs
        # and the Browser can all run the same actions (#1158, point 7).
        scenes_menu = camera_menu.addMenu(tr("Scenes"))
        scenes_menu.menuAction().setProperty("source_text", "Scenes")
        self._scene_actions = {}
        for key, text, tip, slot in (
                ("scene_show", "Show Scene",
                 "Show the selected scene", self._on_scene_show),
                ("scene_add", "Add Scene",
                 "Save the current view and layer visibility",
                 self._on_scene_add),
                ("scene_update", "Update Scene",
                 "Update the selected scene from the current view",
                 self._on_scene_update),
                ("scene_rename", "Rename Scene…",
                 "Rename the selected scene", self._on_scene_rename),
                ("scene_duplicate", "Duplicate Scene",
                 "Make a copy of the selected scene",
                 self._on_scene_duplicate),
                ("scene_delete", "Delete Scene",
                 "Delete the selected scenes", self._on_scene_delete)):
            act = QAction(tr(text), self)
            act.setObjectName(key)            # the same key in every language
            act.setStatusTip(tr(tip))
            act.triggered.connect(slot)
            scenes_menu.addAction(act)
            self._scene_actions[key] = act

        camera_menu.addSeparator()

        action_proj = QAction(tr("Toggle Perspective / Parallel"), self)
        action_proj.setStatusTip(tr(
            "Switch between perspective and a parallel projection, where "
            "sizes do not shrink with distance."))
        # P went back to Push/Pull, the usual convention; the
        # projection toggle usually has no key at all, so it takes Shift+P —
        # the same "the tool that yields keeps Shift+key" rule as the
        # Protractor and the centre arc.
        action_proj.setShortcut(QKeySequence("Shift+P"))
        action_proj.triggered.connect(
            lambda _c=False: self._toggle_projection())
        camera_menu.addAction(action_proj)
        # The rest of the lens in one submenu (Marco, 17-12: the Camera menu
        # no longer fitted the screen and split into two columns).
        proj_menu = camera_menu.addMenu(tr("Projection"))
        proj_menu.menuAction().setProperty("source_text", "Projection")

        # The Camera menu: Parallel Projection / Perspective /
        # Two-Point Perspective (verticals stay vertical, as an
        # architectural drawing wants them — José Castro Basso,
        # FADU–UDELAR). The SAME actions as the quick buttons on the
        # Standard Views bar, so a shortcut given to one is the other's.
        for mode in ("parallel", "perspective", "two_point"):
            proj_menu.addAction(self._projection_actions[mode])
        self._build_oblique_menu(proj_menu)

        # The lens of the 3D view (#826, Alvaro Celis: «lo pongo en 70 para
        # perspectivas más fugadas»). The document's camera and its scenes
        # already keep the angle; the range is the composer's.
        self._act_field_of_view = QAction(tr("Field of View…"), self)
        self._act_field_of_view.setStatusTip(tr(
            "Change the camera's angle of view, like a lens: wider takes "
            "more in, narrower keeps the lines calm."))
        self._act_field_of_view.triggered.connect(self._ask_field_of_view)
        proj_menu.addAction(self._act_field_of_view)
        # Camera Settings: the camera by the numbers — eye and target,
        # focal length, roll, frame shift, clipping and the picture's frame
        # (views/camera_panel.py). A tool window that stays open.
        self._act_camera_settings = QAction(
            tool_icon("camera_settings"), tr("Camera Settings…"), self)
        self._icon_actions.append((self._act_camera_settings,
                                   "camera_settings"))
        self._act_camera_settings.setStatusTip(tr(
            "Set the camera exactly: where the eye is and what it looks at, "
            "the lens in millimetres, roll, shift, clipping and frame."))
        self._act_camera_settings.triggered.connect(
            lambda _c=False: self._show_camera_settings())
        proj_menu.addAction(self._act_camera_settings)
        # Camera from Photo (core/photo_match.py): the camera that took a
        # photo, from lines laid over its edges; the photo becomes a scene
        # that shows it behind the model. Its own submenu: a new photo,
        # its lines again, and those lines back where they start.
        photo_menu = proj_menu.addMenu(tr("Camera from Photo"))
        photo_menu.menuAction().setProperty("source_text", "Camera from Photo")
        self._photo_menu = photo_menu
        self._act_camera_from_photo = QAction(tr("New Photo…"), self)
        self._act_camera_from_photo.setObjectName("camera_from_photo")
        self._act_camera_from_photo.setStatusTip(tr(
            "Open a photo and find the camera that took it, so the model "
            "lines up with it: a new scene with the photo behind."))
        self._act_camera_from_photo.triggered.connect(
            lambda _c=False: self._on_camera_from_photo())
        photo_menu.addAction(self._act_camera_from_photo)
        self._act_edit_photo_lines = QAction(tr("Edit Photo Lines"), self)
        self._act_edit_photo_lines.setObjectName("edit_photo_lines")
        self._act_edit_photo_lines.setStatusTip(tr(
            "Move the lines of the photo scene shown, or of the one "
            "selected in Scenes."))
        self._act_edit_photo_lines.triggered.connect(
            lambda _c=False: self.edit_photo_lines())
        photo_menu.addAction(self._act_edit_photo_lines)
        self._act_reset_photo_lines = QAction(tr("Reset Photo Lines"), self)
        self._act_reset_photo_lines.setObjectName("reset_photo_lines")
        self._act_reset_photo_lines.setStatusTip(tr(
            "Put the lines of the photo scene back where they start, to "
            "lay them again."))
        self._act_reset_photo_lines.triggered.connect(
            lambda _c=False: self.reset_photo_lines())
        photo_menu.addAction(self._act_reset_photo_lines)
        photo_menu.aboutToShow.connect(self._sync_photo_menu)
        for act, icon in ((self._act_camera_from_photo, "photo_new"),
                          (self._act_edit_photo_lines, "photo_lines"),
                          (self._act_reset_photo_lines, "photo_reset")):
            act.setIcon(tool_icon(icon))
            self._icon_actions.append((act, icon))
        # The same three as a toolbar of their own, hidden from the start:
        # shown from the toolbars' right-click list, the saved layout
        # keeps it shown. Its first place is beside the camera buttons
        # (_on_photo_toolbar_shown), not where Qt leaves a new bar.
        tb = self._new_toolbar(tr("Camera from Photo"), "photo_match_toolbar")
        tb.addAction(self._act_camera_from_photo)
        tb.addAction(self._act_edit_photo_lines)
        tb.addAction(self._act_reset_photo_lines)
        tb.hide()
        self._photo_toolbar = tb
        tb.visibilityChanged.connect(self._on_photo_toolbar_shown)

        # Scene transitions (views/scene_player.py): the camera glides from
        # scene to scene, and Play runs through them all, for a presentation.
        proj_menu.addMenu(self._build_animation_menu())

        # Styles: the model's display look — face mode, edges,
        # background. Scenes remember the style; the composer's live-look
        # frames inherit it.
        from core.style import BUILTIN_STYLES
        camera_menu.addSeparator()
        style_menu = camera_menu.addMenu(tr("Style"))
        style_menu.menuAction().setProperty("source_text", "Style")
        self._style_group = QActionGroup(self)
        self._style_actions: dict[str, QAction] = {}
        for preset in BUILTIN_STYLES:
            act = QAction(tr(preset.name), self)
            act.setStatusTip(tr(_STYLE_TIPS.get(preset.name, "")))
            act.setCheckable(True)
            self._style_group.addAction(act)
            act.triggered.connect(
                lambda _c=False, p=preset: self._apply_display_style(p))
            style_menu.addAction(act)
            self._style_actions[preset.name] = act
        # X-ray on and off with one key: a glance at what hides behind a
        # face, then back to the style you were in.
        self._act_xray_toggle = QAction(tr("Toggle X-ray"), self)
        self._act_xray_toggle.setCheckable(True)
        self._act_xray_toggle.setShortcut(QKeySequence("Alt+X"))
        self._act_xray_toggle.setStatusTip(tr(
            "Switch to X-ray, or back to the style you were in."))
        self._act_xray_toggle.triggered.connect(self._toggle_xray)
        style_menu.addSeparator()
        style_menu.addAction(self._act_xray_toggle)
        style_menu.addSeparator()
        self._act_style_edges = QAction(tr("Edges"), self)
        self._act_style_edges.setStatusTip(tr("Draw the edges of the model."))
        self._act_style_edges.setCheckable(True)
        self._act_style_edges.toggled.connect(
            lambda on: self._set_style_field("edges", on))
        style_menu.addAction(self._act_style_edges)
        self._act_style_profiles = QAction(tr("Profiles"), self)
        self._act_style_profiles.setStatusTip(tr(
            "Draw the outline of each shape with a thicker line."))
        self._act_style_profiles.setCheckable(True)
        self._act_style_profiles.toggled.connect(
            lambda on: self._set_style_field("profiles", on))
        style_menu.addAction(self._act_style_profiles)
        self._act_style_back_edges = QAction(tr("Back edges"), self)
        self._act_style_back_edges.setShortcut(QKeySequence("K"))
        self._act_style_back_edges.setStatusTip(tr(
            "Draw the edges hidden behind faces as dashed lines."))
        self._act_style_back_edges.setCheckable(True)
        self._act_style_back_edges.toggled.connect(
            lambda on: self._set_style_field("back_edges", on))
        style_menu.addAction(self._act_style_back_edges)
        self._sync_style_menu()

        # How the model outside a group reads while you edit it (the usual
        # Model Info ▸ Components setting). Hiding it is also the fastest on a heavy
        # import: what is not in the frame never reaches the GPU.
        show_menu = camera_menu.addMenu(tr("Display"))
        show_menu.menuAction().setProperty("source_text", "Display")
        rest_menu = show_menu.addMenu(tr("Rest of model while editing"))
        rest_menu.menuAction().setProperty("source_text", "Rest of model while editing")
        self._rest_group = QActionGroup(self)
        self._rest_actions: dict[str, QAction] = {}
        for key, label, tip in (
                ("normal", tr("Show normally"),
                 tr("While a group is edited, the rest of the model shows "
                    "as usual.")),
                ("fade", tr("Fade"),
                 tr("While a group is edited, the rest of the model shows "
                    "pale, so the group stands out.")),
                ("hide", tr("Hide (fastest)"),
                 tr("While a group is edited, the rest of the model is not "
                    "drawn — the quickest on a heavy model."))):
            act = QAction(label, self)
            act.setStatusTip(tip)
            act.setCheckable(True)
            act.setChecked(self.viewport.edit_rest_mode == key)
            self._rest_group.addAction(act)
            act.triggered.connect(
                lambda _c=False, k=key: self.viewport.set_edit_rest_mode(k))
            rest_menu.addAction(act)
            self._rest_actions[key] = act

        # A live control next to the three coarse modes. It changes the grey
        # wash only; Hide remains a separate, truly omitted render path.
        rest_menu.addSeparator()
        self._rest_fade_widget = QWidget(rest_menu)
        fade_layout = QHBoxLayout(self._rest_fade_widget)
        fade_layout.setContentsMargins(12, 4, 12, 6)
        fade_layout.addWidget(QLabel(tr("Fade intensity:")))
        self._rest_fade_slider = QSlider(Qt.Horizontal)
        self._rest_fade_slider.setRange(0, 100)
        self._rest_fade_slider.setFixedWidth(140)
        style_slider(self._rest_fade_slider)
        self._rest_fade_slider.setToolTip(tr(
            "How strongly the rest of the model is washed toward grey while "
            "a group or component is open."))
        self._rest_fade_value = QLabel()
        self._rest_fade_value.setMinimumWidth(42)
        fade_layout.addWidget(self._rest_fade_slider)
        fade_layout.addWidget(self._rest_fade_value)
        self._rest_fade_slider.valueChanged.connect(
            self._on_edit_rest_fade_changed)
        fade_action = QWidgetAction(rest_menu)
        fade_action.setDefaultWidget(self._rest_fade_widget)
        rest_menu.addAction(fade_action)

        # Camera ▸ Component Edit, with keys of their own: Alt+Q
        # toggles the rest of the model between hidden and the mode it had
        # (fade or normal), Alt+W hides the other copies of the component
        # being edited.
        comp_menu = show_menu.addMenu(tr("Component Edit"))
        comp_menu.menuAction().setProperty("source_text", "Component Edit")
        self._act_hide_rest = QAction(tr("Hide Rest of Model"), self)
        self._act_hide_rest.setStatusTip(tr(
            "While a group is edited, the rest of the model is not drawn — "
            "the quickest on a heavy model."))
        self._act_hide_rest.setCheckable(True)
        self._act_hide_rest.setShortcut(QKeySequence("Alt+Q"))
        self._act_hide_rest.triggered.connect(self._on_toggle_hide_rest)
        comp_menu.addAction(self._act_hide_rest)
        self._act_hide_similar = QAction(tr("Hide Similar Components"), self)
        self._act_hide_similar.setStatusTip(tr(
            "While a component is edited, its other copies are not drawn."))
        self._act_hide_similar.setCheckable(True)
        self._act_hide_similar.setShortcut(QKeySequence("Alt+W"))
        self._act_hide_similar.triggered.connect(self._on_toggle_hide_similar)
        comp_menu.addAction(self._act_hide_similar)
        self._rest_shown_mode = (self.viewport.edit_rest_mode
                                 if self.viewport.edit_rest_mode != "hide"
                                 else "fade")
        self._sync_component_edit_menu()
        camera_menu.aboutToShow.connect(self._sync_component_edit_menu)

        # Sun shadows (core/sun.py) — the checkbox mirrors the tray panel.
        self._act_shadows = QAction(tr("Shadows"), self)
        self._act_shadows.setStatusTip(tr(
            "Cast the sun's shadows; the Shadows panel sets the date, the "
            "time and how dark they are."))
        self._act_shadows.setCheckable(True)
        self._act_shadows.toggled.connect(self._on_toggle_shadows)
        camera_menu.addAction(self._act_shadows)

        # View ▸ Section Planes / Cuts / Fill — the same actions
        # as the Sections toolbar buttons (created in _build_toolbar).
        camera_menu.addSeparator()
        sections_menu = camera_menu.addMenu(tr("Sections"))
        sections_menu.menuAction().setProperty("source_text", "Sections")
        sections_menu.addAction(self._act_show_splanes)
        sections_menu.addAction(self._act_show_scuts)
        sections_menu.addAction(self._act_section_fill)
        sections_menu.addAction(self._act_section_box)
        sections_menu.addAction(self._act_section_box_frame)
        camera_menu.aboutToShow.connect(self._sync_section_box_actions)

        # View ▸ Hidden Objects / Hidden Geometry: what Hide put
        # away comes back as a see-through grid and can be selected again
        # (Marco, 2026-09-18, with two reference captures).
        camera_menu.addSeparator()
        self._act_hidden_objects = QAction(tr("Hidden Objects"), self)
        self._act_hidden_objects.setStatusTip(tr(
            "Show hidden groups and components as a see-through grid, so "
            "they can be selected again."))
        self._act_hidden_objects.setCheckable(True)
        self._act_hidden_objects.toggled.connect(
            lambda on: self._set_hidden_view("show_hidden_objects", on))
        show_menu.addAction(self._act_hidden_objects)
        self._act_hidden_geometry = QAction(tr("Hidden Geometry"), self)
        self._act_hidden_geometry.setStatusTip(tr(
            "Show hidden faces and edges as a see-through grid, so they "
            "can be selected again."))
        self._act_hidden_geometry.setCheckable(True)
        self._act_hidden_geometry.toggled.connect(
            lambda on: self._set_hidden_view("show_hidden_geometry", on))
        show_menu.addAction(self._act_hidden_geometry)
        # Camera ▸ Axes (Alt+A): the world's drawing axes on or off.
        self._act_show_axes = QAction(tr("Axes"), self)
        self._act_show_axes.setShortcut(QKeySequence("Alt+A"))
        self._act_show_axes.setStatusTip(tr(
            "Show the model's red, green and blue drawing axes. Inference "
            "along them keeps working while they are hidden."))
        self._act_show_axes.setCheckable(True)
        self._act_show_axes.setChecked(True)
        self._act_show_axes.toggled.connect(self._set_show_axes)
        camera_menu.addAction(self._act_show_axes)
        # Camera ▸ Grid / Snap to Grid / Grid Settings… (#780): the drawing
        # grid on the ground, off until the user asks for it; the settings
        # travel with the document. The same actions are the Grid and Snap
        # switches of the status bar.
        # In a submenu: three more rows made the Camera menu taller than a
        # 1200 px screen, and on Wayland Qt cannot tell where the window
        # sits, so it neither scrolls nor splits the menu — the last rows
        # simply fell off the bottom of the screen.
        grid_menu = show_menu.addMenu(tr("Drawing Grid"))
        grid_menu.menuAction().setProperty("source_text", "Drawing Grid")
        self._act_grid_show = QAction(tr("Grid"), self)
        self._act_grid_show.setShortcut(QKeySequence("F7"))
        self._act_grid_show.setStatusTip(tr(
            "Show a grid of lines on the ground. Its spacing is set in "
            "Grid Settings."))
        self._act_grid_show.setCheckable(True)
        self._act_grid_show.toggled.connect(
            lambda on: self._set_grid(visible=on))
        grid_menu.addAction(self._act_grid_show)
        self._act_grid_snap = QAction(tr("Snap to Grid"), self)
        self._act_grid_snap.setShortcut(QKeySequence("F9"))
        self._act_grid_snap.setStatusTip(tr(
            "Free points on the ground jump to the nearest grid crossing. "
            "Points of the model still win."))
        self._act_grid_snap.setCheckable(True)
        self._act_grid_snap.toggled.connect(self._set_grid_snap)
        grid_menu.addAction(self._act_grid_snap)
        self._act_grid_settings = QAction(tr("Grid Settings…"), self)
        self._act_grid_settings.setStatusTip(tr(
            "Choose the grid spacing, the major lines and their color."))
        self._act_grid_settings.triggered.connect(self._edit_grid_settings)
        grid_menu.addAction(self._act_grid_settings)

        camera_menu.addSeparator()
        nav_menu = camera_menu.addMenu(tr("Navigation"))
        nav_menu.menuAction().setProperty("source_text", "Navigation")
        for action in self._nav_actions.values():   # Orbit / Pan / Zoom / Zoom Window
            nav_menu.addAction(action)
        # Camera ▸ Navigation ▸ Position Camera / Walk / Look Around (and the
        # walkthrough's entries, which go where First Person is).
        nav_menu.addSeparator()
        for key in ("position_camera", "walk", "look_around", "first_person"):
            nav_menu.addAction(self._tool_actions[key])

        # Draw menu (the drawing tools, grouped by family)
        draw_menu = menubar.addMenu(tr("Draw"))
        draw_menu.menuAction().setProperty("source_text", "Draw")
        draw_menu.addAction(self._tool_actions["line"])
        draw_menu.addAction(self._tool_actions["freehand"])
        arcs_menu = draw_menu.addMenu(tr("Arcs"))
        arcs_menu.menuAction().setProperty("source_text", "Arcs")
        for key in ("arc", "arc3", "center_arc", "pie"):
            arcs_menu.addAction(self._tool_actions[key])
        shapes_menu = draw_menu.addMenu(tr("Shapes"))
        shapes_menu.menuAction().setProperty("source_text", "Shapes")
        for key in ("rectangle", "rotated_rect", "circle", "polygon"):
            shapes_menu.addAction(self._tool_actions[key])
        terrain_menu = draw_menu.addMenu(tr("Terrain"))
        terrain_menu.menuAction().setProperty("source_text", "Terrain")
        for key in TERRAIN_TOOLS:
            terrain_menu.addAction(self._tool_actions[key])
        draw_menu.addSeparator()
        draw_menu.addAction(self._tool_actions["geopath"])

        # Tools menu (select/modify/measure — drawing lives in Draw)
        tools_menu = menubar.addMenu(tr("Tools"))
        tools_menu.menuAction().setProperty("source_text", "Tools")
        # The everyday tools at the top, the rest by kind in submenus (Marco,
        # 17-12: the menu had grown too long).
        act = self._tool_actions
        for key in ("select", "lasso", "eraser", "paint"):
            tools_menu.addAction(act[key])
        tools_menu.addSeparator()
        for key in ("move", "rotate", "scale", "pushpull", "followme", "offset"):
            tools_menu.addAction(act[key])
        modify_menu = tools_menu.addMenu(tr("Modify"))
        modify_menu.menuAction().setProperty("source_text", "Modify")
        modify_menu.addAction(act["flip"])
        modify_menu.addAction(act["fillet"])
        # Bridge (issue #614), with the tools that build faces out of
        # others: the Modify toolbar's own action.
        modify_menu.addAction(self._act_bridge)
        modify_menu.addAction(self._act_make_faces)
        modify_menu.addAction(self._act_make_faces_extrude)
        tools_menu.addSeparator()
        for key in ("tape", "dimension", "text"):
            tools_menu.addAction(act[key])
        guides_menu = tools_menu.addMenu(tr("Guides"))
        guides_menu.menuAction().setProperty("source_text", "Guides")
        for key in ("protractor", "guide_point", "north"):
            guides_menu.addAction(act[key])
        notes_menu = tools_menu.addMenu(tr("Annotations"))
        notes_menu.menuAction().setProperty("source_text", "Annotations")
        notes_menu.addAction(act["dimension_angular"])
        tools_menu.addSeparator()
        sections_menu = tools_menu.addMenu(tr("Sections"))
        sections_menu.menuAction().setProperty("source_text", "Sections")
        sections_menu.addAction(act["section"])
        sections_menu.addAction(act["section_box"])
        sections_menu.addAction(self._act_remove_section_box)
        tools_menu.aboutToShow.connect(self._sync_section_box_actions)
        # Tools ▸ Solid Tools: Outer Shell first, then the rest.
        solids_menu = QMenu(tr("Solid Tools"), tools_menu)
        solids_menu.addAction(act["outer_shell"])
        for key in ("solid_intersect", "solid_union", "solid_subtract",
                    "solid_trim", "solid_split", "solid_split_plane"):
            solids_menu.addAction(self._tool_actions[key])
        solids_menu.addSeparator()
        for key in ("solid_live_union", "solid_live_cut",
                    "solid_live_intersect", "live_opening"):
            solids_menu.addAction(self._tool_actions[key])
        for act in self._live_actions.values():
            solids_menu.addAction(act)
        tools_menu.addMenu(solids_menu)
        self._solids_menu = solids_menu        # a QMenu dies with its locals
        action_3dtext = QAction(tool_icon("text3d"), tr("3D Text…"), self)
        action_3dtext.setStatusTip(tr(_TEXT3D_TIP))
        action_3dtext.triggered.connect(self._on_insert_3d_text)
        notes_menu.addAction(action_3dtext)
        self._icon_actions.append((action_3dtext, "text3d"))
        action_profile = QAction(tr("Terrain profile of selection"), self)
        action_profile.setStatusTip(tr(
            "Draw the terrain profile along the selected path in the "
            "profile panel."))
        action_profile.triggered.connect(self._on_terrain_profile)
        tools_menu.addAction(action_profile)
        # Tools ▸ Inferences: one switch per point inference (#1410).
        tools_menu.addMenu(self._build_inference_menu(tools_menu))
        tools_menu.addSeparator()
        action_cancel = QAction(tr("Cancel current tool"), self)
        action_cancel.setStatusTip(tr(
            "Stop what the tool is doing; with nothing in progress, clear "
            "the selection."))
        action_cancel.setShortcut(QKeySequence("Esc"))
        action_cancel.triggered.connect(self._cancel_tool)
        tools_menu.addAction(action_cancel)

        # Window menu (panels + app preferences)
        window_menu = menubar.addMenu(tr("Window"))
        window_menu.menuAction().setProperty("source_text", "Window")
        # Language first (Marco, 18-12): its 27 entries opened from the
        # bottom of the menu ran off the screen, and Wayland does not move a
        # submenu back up the way X11 and Windows do.
        self._build_language_menu(window_menu)
        window_menu.addSeparator()
        from views.workspace_profiles import WorkspaceProfiles
        self.workspace_profiles = WorkspaceProfiles(
            self, window_menu.addMenu(tr("Workspace")))

        # Every tray, extension tabs included, has its entry here — and the
        # same list opens on a right-click over the tabs. Only this list
        # says a tray is unwanted: that choice is remembered and every other
        # tray opens at start-up (see _show_default_trays). Built when it
        # opens: extension tabs are added after the menus.
        panels_menu = QMenu(tr("Panels"), window_menu)
        panels_menu.aboutToShow.connect(
            lambda m=panels_menu: self._fill_panels_menu(m))
        window_menu.addMenu(panels_menu)
        self._panels_menu = panels_menu
        # The same entry closes the right-click menu over a toolbar.
        self._act_reset_toolbars = window_menu.addAction(
            tr("Restore default toolbars"))
        self._act_reset_toolbars.setStatusTip(tr(_RESET_TOOLBARS_TIP))
        self._act_reset_toolbars.triggered.connect(
            self.restore_default_toolbars)

        toggle_profile = self.profile_dock.toggleViewAction()
        toggle_profile.setText(tr("Terrain profile"))
        toggle_profile.setStatusTip(tr(
            "Show or hide the panel with the terrain profile along a path."))
        window_menu.addAction(toggle_profile)


        # Ctrl+0 clean screen: the model and the status bar (hint and
        # value box), nothing else. Added to the WINDOW too, so the
        # shortcut keeps working while the menu bar itself is hidden.
        window_menu.addSeparator()
        clean_action = QAction(tr("Clean screen"), self)
        clean_action.setStatusTip(tr(
            "Fold away every toolbar and panel so only the model and the "
            "status bar show; once more brings them all back."))
        clean_action.setShortcut(QKeySequence("Ctrl+0"))
        clean_action.setCheckable(True)
        clean_action.toggled.connect(self._route_window_toggle(
            "_act_clean_screen", self._toggle_clean_screen))
        self.addAction(clean_action)
        window_menu.addAction(clean_action)
        self._act_clean_screen = clean_action
        # LibreOffice's Ctrl+F5: the whole sidebar (the three trays) folds
        # away and comes back; the strip at the right edge stays. Ctrl+F6
        # does the same on the left, next to it so the key can be found.
        window_menu.addAction(self._act_sidebar)
        window_menu.addAction(self._act_left_sidebar)
        # The scenes as tabs under the viewport, for the project in front
        # (Ctrl+E, and Alt+E as before: E for «escenas»; each project keeps
        # its own choice).
        scenes_action = QAction(tr("Show scenes as tabs"), self)
        scenes_action.setCheckable(True)
        scenes_action.setChecked(bool(self._doc.scene_tabs))
        scenes_action.setShortcuts(list(SCENE_TABS_KEYS))
        scenes_action.setStatusTip(tr(
            "This project's scenes as tabs under the view; a click shows one."))
        scenes_action.toggled.connect(lambda on: self.set_scene_tabs(on))
        self.addAction(scenes_action)
        window_menu.addAction(scenes_action)
        self._act_scene_tabs = scenes_action
        # The project tabs above the viewport, for the whole window.
        tabs_action = QAction(tr("Show project tabs"), self)
        tabs_action.setCheckable(True)
        tabs_action.setChecked(self._project_tabs_wanted())
        tabs_action.setShortcut(QKeySequence("Alt+T"))
        tabs_action.setStatusTip(tr(
            "The tabs of the open projects above the view; hidden, the "
            "projects stay open: Ctrl+PgDown goes through them."))
        tabs_action.toggled.connect(self.set_project_tabs_shown)
        self.addAction(tabs_action)
        window_menu.addAction(tabs_action)
        self._act_project_tabs = tabs_action
        # With several views, the one under the pointer alone and back.
        maximize_action = QAction(tr("Maximize view"), self)
        maximize_action.setShortcut(QKeySequence("Ctrl+Space"))
        maximize_action.setEnabled(False)
        maximize_action.triggered.connect(self._toggle_maximized_view)
        self.addAction(maximize_action)
        window_menu.addAction(maximize_action)
        self._act_maximize_view = maximize_action

        window_menu.addSeparator()
        # Ctrl+U: the units panel straight away (the Preferences page).
        units_action = QAction(tr("Units…"), self)
        units_action.setShortcut(QKeySequence("Ctrl+U"))
        units_action.setStatusTip(tr(
            "Choose the units lengths, areas, volumes and angles are shown "
            "and typed in."))
        units_action.triggered.connect(self._on_units)
        window_menu.addAction(units_action)
        self._act_units = units_action
        # Ctrl+, (Control + comma): the usual key for Preferences elsewhere.
        prefs_action = QAction(tr("Preferences…"), self)
        prefs_action.setShortcut(QKeySequence("Ctrl+,"))
        prefs_action.setStatusTip(tr(
            "Change the units, auto-save, icons and the rest of the "
            "settings."))
        prefs_action.triggered.connect(self._on_preferences)
        window_menu.addAction(prefs_action)
        self._act_preferences = prefs_action

        # Blender's F3 / a command Search: one box that runs any command
        # by name (views/command_search.py). Made BEFORE the plugins load,
        # so a plugin asking for F3 finds it taken; on the window too, so
        # it answers with the menu bar hidden (clean screen).
        search_action = QAction(tr("Search commands…"), self)
        search_action.setStatusTip(tr(
            "Find any command by typing part of its name, and run it."))
        search_action.setObjectName("command_search")
        search_action.setShortcut(QKeySequence("F3"))
        search_action.triggered.connect(self._on_command_search)
        self.addAction(search_action)

        # Extensions — third-party plugin tools (core.extensions engine).
        self._build_extensions_menu(menubar)

        help_menu = menubar.addMenu(tr("Help"))
        help_menu.addAction(search_action)
        docs_action = QAction(tr("Documentation"), self)
        docs_action.setStatusTip(tr(
            "Open the IngeTrazo documentation in the web browser."))
        docs_action.triggered.connect(self._on_documentation)
        help_menu.addAction(docs_action)
        news_action = QAction(tr("What's New"), self)
        news_action.setStatusTip(tr(
            "See what changed in each version of IngeTrazo."))
        news_action.setObjectName("whats_new")
        news_action.triggered.connect(self._on_whats_new)
        help_menu.addAction(news_action)
        help_menu.addSeparator()
        get_models_action = QAction(tr("Get more models and textures…"), self)
        get_models_action.setStatusTip(tr(
            "Free websites with models and textures that open in "
            "IngeTrazo."))
        get_models_action.triggered.connect(self._on_get_models)
        help_menu.addAction(get_models_action)
        # Only as an AppImage: put a launcher in the menu, or take it away.
        from core.appimage import appimage_path
        if appimage_path() is not None:
            add_act = QAction(tr("Add to the applications menu"), self)
            add_act.setStatusTip(tr(
                "Put a launcher for this AppImage in the system's "
                "applications menu."))
            add_act.triggered.connect(self.add_appimage_to_menu)
            help_menu.addAction(add_act)
            rm_act = QAction(tr("Remove from the applications menu"), self)
            rm_act.setStatusTip(tr(
                "Take this AppImage's launcher out of the system's "
                "applications menu."))
            rm_act.triggered.connect(self.remove_appimage_from_menu)
            help_menu.addAction(rm_act)
            help_menu.addSeparator()
        from core.update_check import store_managed
        if not store_managed():
            updates_action = QAction(tr("Check for Updates…"), self)
            updates_action.setStatusTip(tr(
                "See whether a newer version of IngeTrazo is out."))
            updates_action.triggered.connect(self._on_check_updates)
            help_menu.addAction(updates_action)
        about_action = QAction(tr("About IngeTrazo"), self)
        about_action.setStatusTip(tr(
            "The version, the authors and the licence of IngeTrazo."))
        about_action.triggered.connect(self._on_about)
        help_menu.addAction(about_action)
        # A letter typed in an open menu searches that menu (Blender 4).
        from views.command_search import install_menu_typing
        install_menu_typing(self)

    # ---- Language -----------------------------------------------------------
    _LANGUAGE_NAMES = LANGUAGE_NAMES

    def _build_language_menu(self, parent_menu) -> None:
        lang_menu = parent_menu.addMenu(tr("Language"))
        group = QActionGroup(self)
        group.setExclusive(True)
        chosen = str(QSettings().value("language") or SYSTEM)
        for code in [SYSTEM] + available_languages():
            if code == SYSTEM:
                action = QAction(tr("Same as the system"), self)
            else:
                action = QAction(self._LANGUAGE_NAMES.get(code, code), self)
            action.setStatusTip(tr(
                "Show the menus and messages in this language, from the "
                "next start."))
            action.setCheckable(True)
            action.setChecked(code == chosen)
            action.triggered.connect(lambda _checked, c=code: self._on_set_language(c))
            group.addAction(action)
            lang_menu.addAction(action)
            if code == SYSTEM:
                lang_menu.addSeparator()

    # ---- Sidebar strip (LibreOffice-style) ---------------------------------
    #: Trays that start closed until the user opens them (Window ▸
    #: Panels): the specialised workspaces. Properties, the Browser and
    #: the bundled AI and Render tabs open. An extension may
    #: ask the same for a panel of its own (``add_panel(start_hidden=True)``).
    DEFAULT_HIDDEN_TRAYS = frozenset({"tray_bim", "tray_georef", "tray_styles"})
    #: Built-in trays younger than some saved choices that start closed
    #: there too, the first time they are seen — as an extension's panel
    #: that asks to start hidden: Styles, opened for a while by its button.
    _NEW_HIDDEN_TRAYS = frozenset({"tray_styles"})
    #: A tray that takes an older one's place starts, the first time it
    #: is seen, as the user had left that one: Render Studio (the main
    #: render since 0.6.5) open for whoever had the quick render's open.
    _TRAY_SUCCESSORS = {"extension_render_studio": "extension_render_blender"}

    def _show_default_trays(self, st) -> None:
        """The trays open at start-up as the user left them in Window ▸
        Panels — a tray stays closed only when it was closed there (Marco,
        24-09: «que siempre se muestren por defecto con opción de ocultarlas
        desde el menú Ventana»). A saved layout alone (a folded sidebar, a
        tray lost by the old fold) does not keep one away. Before any
        choice, the ones most work needs open and the rest wait there
        (``DEFAULT_HIDDEN_TRAYS``)."""
        hidden = self._hidden_tray_names(st)
        self._seat_new_trays()
        docks = self._sidebar_docks()
        for d in docks:
            self._keep_docked(d)
            d.setVisible(d.objectName() not in hidden)
            # Qt's own dock list (right-click on a toolbar) hides one too.
            d.toggleViewAction().triggered.connect(
                lambda on, dock=d: self._remember_tray_choice(dock, on))
        if st.contains("ui/hidden_trays"):
            # Seen now: a panel that asked to start hidden has had its
            # first start; from here on the user's choice rules it.
            st.setValue("ui/hidden_trays", sorted(hidden))
        self._mark_trays_known(st, [d.objectName() for d in docks])
        if not self.tray.isHidden():
            self.tray.raise_()
        # Filled now too, not only when it opens: F3 finds each tab there.
        menu = getattr(self, "_panels_menu", None)
        if menu is not None:
            self._fill_panels_menu(menu)

    #: The tabs younger than some saved layouts, each with the tabs it
    #: follows on a first run, nearest first: Layers after the Browser,
    #: Scenes after Layers (#1158).
    _NEW_TRAYS = (("layers_dock", ("project_browser",)),
                  ("scenes_dock", ("layers_dock", "project_browser")),
                  ("variables_dock", ("scenes_dock", "layers_dock",
                                      "project_browser")),
                  ("styles_dock", ("georef_tray", "bim_tray", "variables_dock",
                                   "scenes_dock", "layers_dock",
                                   "project_browser")))

    def _seat_new_trays(self) -> None:
        """A tab younger than the saved layout (Layers, Scenes) goes in its
        place of a first run when that layout does not know it (saved
        before it existed) or left it in a block of its own on the same
        side as the other tabs — ``restoreState`` puts a dock it does not
        know apart from the tabs, and closing the window then saved it
        there. Moved to the other side on purpose (Window tabs ▸ Move to
        the left side), it stays.

        A tab seated goes to the end of the row, so the ones that follow
        it go again after it: on a first run Layers went behind Scenes."""
        moved = set()
        for name, after in self._NEW_TRAYS:
            dock = getattr(self, name, None)
            if dock is None:
                continue
            after = [d for d in (getattr(self, a, None) for a in after)
                     if d is not None]
            follow = any(d in moved and self.dockWidgetArea(d)
                         == self.dockWidgetArea(dock) for d in after)
            if self._seat_new_tray(dock, after, follow):
                moved.add(dock)

    def _seat_new_tray(self, dock, after, follow: bool = False) -> bool:
        """Seat one tab; ``follow``: a tab it follows was just seated.
        Whether it was moved."""
        if not follow and self.restoreDockWidget(dock):
            area = self.dockWidgetArea(dock)
            mates = [d for d in (self.tray, *after)
                     if self.dockWidgetArea(d) == area]
            tabbed = self.tabifiedDockWidgets(dock)
            if not mates or any(d in tabbed for d in mates):
                return False
        anchor = next((d for d in after
                       if self.dockWidgetArea(d) != Qt.NoDockWidgetArea),
                      self.tray)
        area = self.dockWidgetArea(anchor)
        if area == Qt.NoDockWidgetArea:
            area = Qt.RightDockWidgetArea
        # Qt adds a tab at the end of the row; the ones the saved layout
        # had after the anchor (an extension's panels…) go again after it,
        # so it lands right behind the anchor, not behind them.
        tail = self._tabs_after(anchor, dock)
        self.addDockWidget(area, dock)
        self.tabifyDockWidget(anchor, dock)
        last = dock
        for d in tail:
            self.tabifyDockWidget(last, d)
            last = d
        return True

    def _tabs_after(self, anchor, dock) -> list:
        """The tabs in ``anchor``'s row that come after it, ``dock`` aside,
        in their order. ``tabifiedDockWidgets`` gives the row in tab order
        without ``anchor`` itself (and without the closed tabs, which stay
        where they are): what follows the built-in tabs that go before
        ``anchor`` follows ``anchor``."""
        built = self._default_tray_order()
        before = built[:built.index(anchor)] if anchor in built else []
        others = [d for d in self.tabifiedDockWidgets(anchor)
                  if d is not dock]
        cut = max((i for i, d in enumerate(others) if d in before),
                  default=-1)
        return others[cut + 1:]

    def _keep_docked(self, dock) -> None:
        """The trays stay in the sidebar, as Blender's side panel does
        (Marco, 29-09 — floating tabs were tried and dropped): no floating,
        and one a saved layout left floating goes back among the tabs."""
        from PySide6.QtWidgets import QDockWidget
        dock.setFeatures(dock.features() & ~QDockWidget.DockWidgetFloatable)
        if dock.isFloating():
            dock.setFloating(False)
            if dock.titleBarWidget() is None:
                dock.setTitleBarWidget(QWidget(dock))
            if self.dockWidgetArea(dock) != Qt.RightDockWidgetArea:
                self.addDockWidget(Qt.RightDockWidgetArea, dock)
            if dock is not self.tray:
                self.tabifyDockWidget(self.tray, dock)

    def _hidden_tray_names(self, st) -> set:
        """The trays kept closed. A first run (nothing chosen yet) opens
        the ones most work needs and leaves the rest in Window ▸ Panels;
        once any is opened or closed there, the whole choice is saved and
        kept. An extension panel that asks to start hidden starts hidden
        the first time it is seen, whenever it is installed."""
        asked = set(getattr(self, "_start_hidden", ())) | self._NEW_HIDDEN_TRAYS
        if not st.contains("ui/hidden_trays"):
            return set(self.DEFAULT_HIDDEN_TRAYS) | asked
        raw = st.value("ui/hidden_trays", []) or []
        if isinstance(raw, str):
            raw = [raw]
        known = st.value("ui/known_trays", []) or []
        if isinstance(known, str):
            known = [known]
        hidden = {str(x) for x in raw}
        known = {str(k) for k in known}
        new = asked - known
        for tray, before in self._TRAY_SUCCESSORS.items():
            if tray in new and before in known and before not in hidden:
                new.discard(tray)
        return hidden | new

    def _remember_tray_choice(self, dock, shown: bool) -> None:
        # Chosen in the panels list: no longer open just for a while.
        self._set_temporary(dock, False)
        st = QSettings()
        hidden = self._hidden_tray_names(st)
        if shown:
            hidden.discard(dock.objectName())
        else:
            hidden.add(dock.objectName())
        st.setValue("ui/hidden_trays", sorted(hidden))
        self._mark_trays_known(st, [dock.objectName()])

    @staticmethod
    def _mark_trays_known(st, names) -> None:
        """Seen: a panel that asked to start hidden has had its first
        start, and the user's choice (``ui/hidden_trays``) rules it now."""
        known = st.value("ui/known_trays", []) or []
        if isinstance(known, str):
            known = [known]
        st.setValue("ui/known_trays",
                    sorted({str(k) for k in known} | set(names)))

    #: The factory order of the side tray's tabs, all on the right:
    #: Properties first, the model's tree next, then the workspaces.
    def _default_tray_order(self) -> list:
        return [self.tray, self.project_browser, self.layers_dock,
                self.scenes_dock, self.variables_dock, self.bim_tray,
                self.georef_tray, self.styles_dock]

    def _lay_out_trays(self) -> None:
        """The trays in their factory place: every one on the right, tabbed
        in the default order, extension panels after them."""
        order = self._default_tray_order()
        order += [d for d in getattr(self, "_extension_docks", ())
                  if d not in order]
        # Each one straight into the tabs: docked one under the other first,
        # their heights added up past the window, which grew to hold them.
        self.addDockWidget(Qt.RightDockWidgetArea, order[0])
        for first, nxt in zip(order, order[1:]):
            self.tabifyDockWidget(first, nxt)

    #: The side tray's width on a first run and after Restore default
    #: panels. The tabs are icons now, so the tray no longer has to be as
    #: wide as their names: 400 px still holds the Browser's Name, Type
    #: and Layer uncut (tests/test_browser_columns_fit.py; at 370 the Layer
    #: column was cut with the fonts of a Linux desktop) and Properties
    #: whole. The factory layout blob was saved wider; a first run sets
    #: this one over it (``_give_tray_factory_width``).
    FACTORY_TRAY_WIDTH = 400

    def _give_tray_factory_width(self) -> None:
        """The side tray at :attr:`FACTORY_TRAY_WIDTH` — now and once more
        after the pending layout settles (a dock resized before it has
        laid out keeps the old width)."""
        from PySide6.QtCore import QTimer
        width = self.FACTORY_TRAY_WIDTH
        self.resizeDocks([self.tray], [width], Qt.Horizontal)
        QTimer.singleShot(0, self, lambda: self.resizeDocks(
            [self.tray], [width], Qt.Horizontal))

    def restore_default_trays(self) -> None:
        """Window ▸ Panels ▸ Restore default panels: the factory layout of
        the side tray back — Properties and the Browser open, the
        rest closed and listed here, the tray as wide as on a first run,
        the Browser's columns in their factory order, fitted to it — and
        the choice
        forgotten, so it stands as a first run's would."""
        from PySide6.QtCore import QTimer
        # Floating, they come back to their side first: the factory
        # layout has them there.
        self.set_panels_floating(False)
        st = QSettings()
        st.remove("ui/panels_float_geometry")
        st.remove("ui/hidden_trays")
        st.remove("ui/known_trays")
        st.remove("ui/dock_tabs_vertical")
        self._apply_dock_tabs_position()
        # Laid out hidden, shown below: on their way into the tabs Qt
        # stacks a tray under the others for a moment, and their heights —
        # a header each — added up past a short window, which grew.
        for d in self._sidebar_docks():
            self._set_temporary(d, False)
            d.hide()
        self._lay_out_trays()
        hidden = self._hidden_tray_names(st)
        for d in self._sidebar_docks():
            d.setVisible(d.objectName() not in hidden)
        for act in (getattr(self, "_act_sidebar", None),
                    getattr(self, "_act_left_sidebar", None)):
            if act is not None and not act.isChecked():
                act.blockSignals(True)
                act.setChecked(True)
                act.blockSignals(False)
        self._left_was = []
        # Inside the Browser too: its columns in the factory order.
        self.project_browser.outliner.reset_columns()
        self.tray.raise_()
        # And the side tray's width: the factory one. Not the width the
        # window opened with — the layout is saved on closing, so a tray
        # left wide opened wide, and «restoring» to that changed nothing.
        self._give_tray_factory_width()
        self._style_dock_tabs_soon()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _fill_panels_menu(self, menu, area=None) -> None:
        """One checkable entry per side-tray tab (Marco, 29-09: «cuando
        tenga demasiadas pestañas… configurar para no mostrar»). Opened from
        a side's own tabs (``area``), a closed panel opens on that side."""
        menu.clear()
        for dock in self._listed_trays():
            dock.toggleViewAction().setStatusTip(
                tr("Show or hide this tab of the side tray."))
            act = menu.addAction(dock.windowTitle())
            act.setStatusTip(tr("Show or hide this tab of the side tray."))
            act.setCheckable(True)
            # Open just for a while is not enabled: ticking it keeps it.
            act.setChecked(not dock.isHidden()
                           and not self.tray_is_temporary(dock))
            act.triggered.connect(
                lambda on, d=dock: self.set_tray_shown(d, on, area))
        menu.addSeparator()
        every = menu.addAction(tr("Show all panels"))
        every.setStatusTip(tr("Bring back every tab of the side tray."))
        every.triggered.connect(self._show_all_trays)
        reset = menu.addAction(tr("Restore default panels"))
        reset.setStatusTip(tr(
            "Properties and the Browser open, the other panels closed, "
            "all on the right in the factory order."))
        reset.triggered.connect(self.restore_default_trays)

    def show_tray_section(self, panel) -> None:
        """Bring the main tray forward with ``panel``'s section open and in
        view (the Components buttons of the toolbar)."""
        self._show_tray(self.tray)
        section = panel.parentWidget()
        if section is not None and hasattr(section, "unfold"):
            section.unfold()
        area = self.tray.widget()
        if area is not None and hasattr(area, "ensureWidgetVisible") \
                and section is not None:
            QTimer.singleShot(0, lambda: area.ensureWidgetVisible(section))

    def set_tray_shown(self, dock, shown: bool, area=None) -> None:
        """Show (in front) or hide one side-tray tab and remember it. A
        folded sidebar unfolds first: asking for a tab means seeing it.
        With ``area``, a closed tab opens on that side."""
        if shown and area is not None and dock.isHidden() \
                and self.dockWidgetArea(dock) != area:
            self.move_dock(dock, area)
        elif shown:
            self._show_tray(dock)
        else:
            dock.hide()
        self._remember_tray_choice(dock, shown)

    def _show_tray(self, dock) -> None:
        """One tray tab on screen and in front, unfolding the sidebar (or
        bringing back the floating panels) it is in. Nothing remembered."""
        act = getattr(self, "_act_sidebar", None)
        if act is not None and not act.isChecked():
            act.setChecked(True)
        if self._floats(dock):
            self._float_window().show()
        dock.show()
        dock.raise_()

    # ---- Trays open for a while -------------------------------------------
    # A closed tray its button opens (Styles): on screen while it is
    # worked in, never kept in the panels list nor at the next start. Its
    # tab has a dashed frame and its header says so, with «Pin» to keep it
    # (enabled in the panels list) and ✕ to close it. Any tray can be
    # opened this way — an extension's too.

    def tray_is_temporary(self, dock) -> bool:
        return bool(dock.property("ingetrazo_temporary"))

    def _tray_in_front(self, dock) -> bool:
        return dock.isVisible() and not dock.visibleRegion().isEmpty()

    def show_tray_temporarily(self, dock) -> None:
        """Open a closed tray tab for a while, in front; the tab that was in
        front comes back when it closes. One that is enabled (open in the
        panels list) is only brought forward."""
        if not dock.isHidden() and not self.tray_is_temporary(dock):
            self._show_tray(dock)
            return
        if not self.tray_is_temporary(dock):
            area = self.dockWidgetArea(dock)
            self._temporary_prev = next(
                (d for d in self._sidebar_docks()
                 if d is not dock and self.dockWidgetArea(d) == area
                 and self._tray_in_front(d)), None)
        self._set_temporary(dock, True)
        if not dock.property("ingetrazo_temporary_watched"):
            dock.setProperty("ingetrazo_temporary_watched", True)
            dock.visibilityChanged.connect(
                lambda on, d=dock: on or QTimer.singleShot(
                    0, self, lambda: self._left_temporary_tray(d)))
        self._show_tray(dock)

    def _left_temporary_tray(self, dock) -> None:
        """A tray open for a while closes as soon as it is left: another
        tab of its group comes in front (Marco, 25-11: «se oculta en el
        momento de que dejo de usarlo»). Folded away, or the window
        minimised, it is not left: it comes back with them."""
        from shiboken6 import isValid
        if not isValid(dock) or not self.tray_is_temporary(dock) \
                or dock.isHidden() or self._tray_in_front(dock):
            return
        mates = [d for d in self._sidebar_docks()
                 if d is not dock and d in self.tabifiedDockWidgets(dock)]
        if any(self._tray_in_front(d) for d in mates):
            self.end_temporary_tray(dock, give_back=False)

    def end_temporary_tray(self, dock, give_back: bool = True) -> None:
        """Close a tray opened for a while; the tab that was in front
        before it comes back (``give_back``) — not when another one was
        chosen."""
        if not self.tray_is_temporary(dock):
            return
        self._set_temporary(dock, False)
        dock.hide()
        prev = getattr(self, "_temporary_prev", None)
        self._temporary_prev = None
        from shiboken6 import isValid
        if give_back and prev is not None and isValid(prev) \
                and not prev.isHidden():
            prev.raise_()

    def pin_temporary_tray(self, dock) -> None:
        """Keep a tray opened for a while: enabled in the panels list, it
        stays open from now on, the next start too."""
        self.set_tray_shown(dock, True)

    def _set_temporary(self, dock, on: bool) -> None:
        if self.tray_is_temporary(dock) == on:
            return
        dock.setProperty("ingetrazo_temporary", on)
        key = dock.property("icon_key")
        if key:
            self.set_dock_icon(dock, str(key))
        self._style_dock_tabs_soon()

    def _listed_trays(self) -> list:
        """The tabs Window ▸ Panels lists and «Show all panels» opens: all
        but one an extension keeps in reserve (property
        ``ingetrazo_standby``: the quick render while Render Studio is the
        render, Marco 05-12), which opens only when it is asked for."""
        return [d for d in self._sidebar_docks()
                if not d.property("ingetrazo_standby")]

    def _show_all_trays(self) -> None:
        for dock in self._listed_trays():
            self.set_tray_shown(dock, True)
        if not self.tray.isHidden():
            self.tray.raise_()

    def _tab_bar_at(self, pos):
        """The tab bar of the side trays under ``pos`` (window coordinates)
        — the tabs QMainWindow draws for tabified docks — or None."""
        from PySide6.QtWidgets import QTabBar
        child = self.childAt(pos)
        while child is not None and child is not self:
            if isinstance(child, QTabBar):
                return child
            child = child.parentWidget()
        return None

    def _tray_tab_bar_at(self, pos) -> bool:
        return self._tab_bar_at(pos) is not None

    def contextMenuEvent(self, event) -> None:
        """Right-click on a tray tab → the gear's menu, for that tab; on
        the bar off the tabs → the panels list. Instead of Qt's
        toolbar-and-dock menu."""
        bar = self._tab_bar_at(event.pos())
        if bar is not None:
            menu = _StayOpenMenu(self)
            dock = self._dock_tab_at(event.pos())
            if dock is not None:
                self._fill_panel_options_menu(menu, dock)
            else:
                self._fill_panels_menu(menu, self._area_of_bar(bar))
            self._popup_menu(menu, event.globalPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def _sidebar_docks(self) -> list:
        return [d for d in (getattr(self, "tray", None),
                            getattr(self, "bim_tray", None),
                            getattr(self, "georef_tray", None),
                            getattr(self, "project_browser", None),
                            getattr(self, "layers_dock", None),
                            getattr(self, "scenes_dock", None),
                            getattr(self, "variables_dock", None),
                            getattr(self, "styles_dock", None),
                            *getattr(self, "_extension_docks", ()),
                            # Camera from Photo's tab, only while it is
                            # there (show_photo_dock): never kept as one.
                            (getattr(self, "_photo_dock", None)
                             if getattr(self, "_photo_dock_live", False)
                             else None))
                if d is not None]

    def _build_sidebar_handle(self) -> None:
        """LibreOffice's sidebar handle: a slim button sitting ON the line
        where the sidebar is resized, half-way down, with a chevron — click
        folds the three trays away; the handle then rests at the window's
        right edge, chevron pointing back in, and click brings them back.
        Window ▸ Sidebar (Ctrl+F5) is the same toggle (Marco, 2026-09-14:
        «ponerlo justo en esa línea donde redimensiono la barra vertical,
        como lo hace LibreOffice»)."""
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QToolButton
        act = QAction(tr("Sidebar"), self)
        act.setCheckable(True)
        act.setChecked(True)
        act.setShortcut(QKeySequence("Ctrl+F5"))
        from views.shortcuts import set_tooltip
        set_tooltip(act, tr("Show or hide the sidebar"))
        act.toggled.connect(self._route_window_toggle(
            "_act_sidebar", self._set_sidebar_visible))
        self.addAction(act)
        self._act_sidebar = act

        btn = QToolButton(self)
        btn.setObjectName("sidebar_handle")
        btn.setFixedSize(14, 56)
        btn.setIconSize(QSize(12, 12))
        btn.setIcon(tool_icon("side_collapse"))
        btn.setToolTip(act.toolTip())
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        from views.theme import style as theme_style
        theme_style(btn,             # {accent_rgb}: Preferences ▸ Accent colour
            "QToolButton {{ background: palette(mid); border: none;"
            " border-radius: 4px; }}"
            "QToolButton:hover {{ background: rgb({accent_rgb}); }}")
        btn.clicked.connect(lambda: act.setChecked(not act.isChecked()))
        self._sidebar_handle = btn
        self._icon_actions.append((btn, "side_collapse"))
        self.viewport.installEventFilter(self)
        self._follow_sidebar_docks()
        self._place_sidebar_handle()

    def _follow_sidebar_docks(self) -> None:
        """Raising a tabbed tray (Terrain ↔ BIM) restacks the window's
        children above the handle, which then vanishes behind the dock
        (Marco, 2026-09-14) — every dock change re-places (and re-raises) it."""
        from PySide6.QtCore import QTimer
        bump = lambda *_: QTimer.singleShot(0, self, self._place_sidebar_handle)
        for d in self._sidebar_docks():
            d.visibilityChanged.connect(bump)
            d.dockLocationChanged.connect(bump)
            d.topLevelChanged.connect(bump)

    def _place_sidebar_handle(self) -> None:
        """On the resize line between the viewport and the trays, centred
        vertically; at the window's edge when the trays are folded."""
        btn = getattr(self, "_sidebar_handle", None)
        if btn is None:
            return
        from PySide6.QtCore import QPoint
        # The stack of projects, not the viewport: with several views the
        # viewport is one cell of them (views/multi_view.py).
        area = self.__dict__.get("_doc_stack") or self.viewport
        # Nothing open (the empty area): no panels, no handles.
        empty = bool(self.__dict__.get("_empty_on"))
        edge = area.mapTo(self, QPoint(area.width(), 0))
        x = edge.x() - btn.width() // 2
        x = max(0, min(x, self.width() - btn.width()))
        y = edge.y() + (area.height() - btn.height()) // 2
        btn.move(x, max(0, y))
        btn.raise_()
        btn.setVisible(not empty and (
            not self._act_clean_screen.isChecked()
            if hasattr(self, "_act_clean_screen") else True))
        left = getattr(self, "_left_handle", None)
        if left is not None:
            start = area.mapTo(self, QPoint(0, 0))
            left.move(max(0, start.x() - left.width() // 2), max(0, y))
            left.raise_()
            clean = (self._act_clean_screen.isChecked()
                     if hasattr(self, "_act_clean_screen") else False)
            # Only while something is (or was) on the left.
            left.setVisible(not clean and not empty and (
                bool(self._side_docks(Qt.LeftDockWidgetArea))
                or bool(getattr(self, "_left_was", None))))

    def _sidebar_visible(self) -> bool:
        return any(d.isVisible() for d in self._sidebar_docks())

    def _set_sidebar_visible(self, on: bool) -> None:
        """Fold the trays away (remembering which were open) or bring
        them back; the chevron turns to point the way. The RIGHT side's
        trays — the left side folds on its own (Ctrl+F6)."""
        win = self.__dict__.get("_panels_float")
        if self.panels_floating() and win is not None:
            win.setVisible(on)
        docks = [d for d in self._sidebar_docks()
                 if self.dockWidgetArea(d) not in (Qt.LeftDockWidgetArea,
                                                   FLOAT_AREA)]
        if on:
            shown = getattr(self, "_sidebar_was", None) or docks[:1]
            from shiboken6 import isValid
            for d in docks + [d for d in shown if d not in docks and isValid(d)]:
                d.setVisible(d in shown)
            top = getattr(self, "_sidebar_top", None)
            if top is not None and top in shown:
                top.raise_()
        else:
            # OPEN, not on screen: a tray tabbed behind another is not
            # visible, and unfolding left BIM and Terrain closed for good.
            docks += self._foreign_side_docks(Qt.RightDockWidgetArea)
            self._sidebar_was = [d for d in docks
                                 if d.toggleViewAction().isChecked()]
            self._sidebar_top = next((d for d in docks if d.isVisible()
                                      and not d.visibleRegion().isEmpty()), None)
            for d in docks:
                d.hide()
        btn = getattr(self, "_sidebar_handle", None)
        if btn is not None:
            key = "side_collapse" if on else "side_expand"
            btn.setIcon(tool_icon(key))
            self._icon_actions = [(a, (key if a is btn else k))
                                  for a, k in self._icon_actions]
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, self._place_sidebar_handle)   # after the relayout

    def _toggle_clean_screen(self, on: bool) -> None:
        """Ctrl+0: fold away every toolbar, dock and the menu bar so only
        the model remains; Ctrl+0 again restores the workspace exactly as
        it was. The status bar stays — the tool's hint and the value box
        are how a measure is typed — and so do the shortcuts of the
        hidden bars and menus (L for Line, F3…: views/clean_screen.py)."""
        from PySide6.QtWidgets import QDockWidget
        from views.clean_screen import keep_shortcuts_alive, release_shortcuts
        if on:
            self._clean_screen_state = self.saveState()
            # Before hiding: the bars still hold their actions either way,
            # but read them while the workspace is whole.
            release_shortcuts(self, getattr(self, "_clean_screen_actions", None))
            self._clean_screen_actions = keep_shortcuts_alive(self)
            for tb in self.findChildren(QToolBar):
                tb.hide()
            for dock in self.findChildren(QDockWidget):
                if not self._floats(dock):
                    dock.hide()
            win = self.__dict__.get("_panels_float")
            if win is not None:
                win.hide()
            self.menuBar().hide()
            self.statusBar().show()
            self._clean_screen_exit_button()
            self._clean_exit_fader.start()      # shows it, gone in 3 s
            self._place_clean_screen_exit()
            if getattr(self, "_sidebar_handle", None) is not None:
                self._sidebar_handle.hide()
            if getattr(self, "_left_handle", None) is not None:
                self._left_handle.hide()
        else:
            fader = getattr(self, "_clean_exit_fader", None)
            if fader is not None:
                fader.stop()                    # hides the button too
            release_shortcuts(self, getattr(self, "_clean_screen_actions", None))
            self._clean_screen_actions = []
            state = getattr(self, "_clean_screen_state", None)
            if state is not None:
                self.restoreState(state)
            win = self.__dict__.get("_panels_float")
            if win is not None and self.panels_floating():
                win.show()
            self.menuBar().show()
            self.statusBar().show()
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _clean_screen_exit_button(self):
        """A small «Exit clean screen» button floating at the viewport's
        top-right corner while everything else is hidden — the way out for
        whoever does not know Ctrl+0 (Marco, 2026-09-14). It goes after a
        few seconds and comes back with the mouse near that corner
        (views/clean_screen.py, ExitButtonFader)."""
        btn = getattr(self, "_clean_exit_btn", None)
        if btn is not None:
            return btn
        from PySide6.QtWidgets import QToolButton
        # Over the viewport stack, not one viewport: it stays put when the
        # project in front changes.
        btn = QToolButton(self._doc_stack)
        btn.setObjectName("clean_screen_exit")
        btn.setText("✕  " + tr("Exit clean screen"))
        btn.setToolTip(tr("Back to the workspace (Ctrl+0)"))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        from views.theme import style as theme_style
        theme_style(btn,
            "QToolButton {{ background: rgba(30, 36, 44, 170); color: white;"
            " border: 1px solid rgba(255, 255, 255, 90); border-radius: 6px;"
            " padding: 4px 10px; font-weight: bold; }}"
            "QToolButton:hover {{ background: rgba({accent_rgb}, 220); }}")
        btn.clicked.connect(lambda: self._act_clean_screen.setChecked(False))
        btn.hide()
        self._clean_exit_btn = btn
        from views.clean_screen import ExitButtonFader
        self._clean_exit_fader = ExitButtonFader(btn, self._doc_stack)
        self._clean_exit_fader.shown.connect(self._place_clean_screen_exit)
        self.viewport.installEventFilter(self)
        return btn

    def _place_clean_screen_exit(self) -> None:
        btn = getattr(self, "_clean_exit_btn", None)
        if btn is None or not btn.isVisible():
            return
        btn.adjustSize()
        btn.move(self.viewport.width() - btn.width() - 12, 12)
        btn.raise_()

    def eventFilter(self, obj, event):  # noqa: N802 — Qt override
        from PySide6.QtCore import QEvent
        # ZOrderChange: a tab dragged along a tray's bar restacks the
        # window's children, the view comes out above the handles and its
        # OpenGL hides the half of them that lies over it.
        if (obj is getattr(self, "viewport", None)
                or obj is getattr(self, "_doc_area", None)) and event.type() in (
                QEvent.Resize, QEvent.Move, QEvent.Show,
                QEvent.ZOrderChange):
            self._place_clean_screen_exit()
            self._place_sidebar_handle()
        if event.type() == QEvent.ToolTip and isinstance(obj, QTabBar) \
                and obj.parent() in (self, self.__dict__.get("_panels_float")):
            self._show_tab_tip(obj, event)
            return True
        if self._side_dock_event(obj, event):
            return True
        return super().eventFilter(obj, event)

    # ---- Side trays on either side, as in the sheet composer ----------------
    #: A tray tab dragged out of its bar: the dock's object name.
    DOCK_MIME = "application/x-ingetrazo-dock"
    _OUT_PX = 24

    def _setup_side_docks(self) -> None:
        """The trays as the composer's side panels: tabs on top, like the
        composer's (Marco, 11-10, after Gabriel and Pedro), with their
        whole names (scroll arrows when they do not fit), reordered by
        dragging along the bar (Qt's own), moved to the other side by
        dragging a tab out of it — onto the viewport's left or right half,
        or onto the other side's tabs — or from its right-click menu; each
        side folds with its handle (Ctrl+F5 right, Ctrl+F6 left). Where
        each tray is is part of the window layout, saved with it. The tabs
        can also run down the panels' right edge (dock_tabs_vertical)."""
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QToolButton
        self._apply_dock_tabs_position()
        self.viewport.setAcceptDrops(True)
        self.installEventFilter(self)           # new tab bars, as Qt makes them
        act = QAction(tr("Left sidebar"), self)
        act.setCheckable(True)
        act.setChecked(True)
        act.setShortcut(QKeySequence("Ctrl+F6"))
        from views.shortcuts import set_tooltip
        set_tooltip(act, tr("Show or hide the left sidebar"))
        act.toggled.connect(self._set_left_sidebar_visible)
        self.addAction(act)
        self._act_left_sidebar = act
        btn = QToolButton(self)
        btn.setObjectName("left_sidebar_handle")
        btn.setFixedSize(14, 56)
        btn.setIconSize(QSize(12, 12))
        btn.setIcon(tool_icon("side_expand"))       # mirrored: folds left
        btn.setToolTip(act.toolTip())
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        btn.setStyleSheet(self._sidebar_handle.styleSheet())
        btn.clicked.connect(lambda: act.setChecked(not act.isChecked()))
        self._left_handle = btn
        from PySide6.QtCore import QTimer
        self._style_dock_tabs_soon()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def dock_tabs_vertical(self) -> bool:
        """Whether the side trays' tabs run down the panels' right edge
        instead of along their top."""
        return str(QSettings().value("ui/dock_tabs_vertical", "0")) == "1"

    def set_dock_tabs_vertical(self, on: bool) -> None:
        QSettings().setValue("ui/dock_tabs_vertical", "1" if on else "0")
        self._apply_dock_tabs_position()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _apply_dock_tabs_position(self) -> None:
        from PySide6.QtWidgets import QTabWidget
        for host in (self, self.__dict__.get("_panels_float")):
            if host is not None:
                host.setTabPosition(
                    Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea,
                    QTabWidget.East if self.dock_tabs_vertical()
                    else QTabWidget.North)

    def restoreState(self, state, version=0) -> bool:  # noqa: N802 — Qt override
        # A layout saved with a panel twice (a place Qt kept for its name
        # beside its real one) put it in the first: Properties alone at
        # the top of the tray, start after start. Each panel once, in its
        # last place (views/window_state.py).
        from views.window_state import without_repeated_docks
        mended = without_repeated_docks(state)
        if mended is not None:
            state = QByteArray(mended)
        # A saved layout brings the shape its tab bars had when it was saved.
        restored = super().restoreState(state, version)
        self._apply_dock_tabs_position()
        return restored

    def _foreign_side_docks(self, area) -> list:
        """Panels docked on ``area`` that are not trays: an extension that
        builds its own QDockWidget instead of ``add_panel`` («Escenas» of
        igz_tb_scenes). Folding the side left it standing alone there
        (Marco, 18-10: «había otra barra… trate de mostrar y ya no
        funciona») — the folds take them along."""
        from PySide6.QtWidgets import QDockWidget
        trays = set(self._sidebar_docks())
        return [d for d in self.findChildren(QDockWidget)
                if d not in trays and d.parent() is self
                and not d.isFloating() and not d.isHidden()
                and self.dockWidgetArea(d) == area]

    def _side_docks(self, area) -> list:
        return [d for d in self._sidebar_docks()
                if not d.isHidden() and self.dockWidgetArea(d) == area]

    def icon_tab_style(self):
        """The style of the side trays' tab bars: the application's, with
        the tabs showing their icon only (_IconTabStyle). One for them all,
        kept by the window."""
        style = getattr(self, "_icon_tab_style", None)
        if style is None:
            # The application's style is a proxy since the themes' own
            # (views.theme.ChromeStyle) and a proxy has no name: Fusion
            # then, as views/floating_toolbar.py asks for it, not the
            # desktop's own style.
            style = self._icon_tab_style = _IconTabStyle(
                QApplication.style().name() or "Fusion")
            style.setParent(self)
        return style

    def set_dock_icon(self, dock, icon) -> None:
        """The icon of a side tray's tab: a ``tool_icon`` key — redrawn
        when the theme or the accent colour change — or a QIcon."""
        if isinstance(icon, str):
            dock.setProperty("icon_key", icon)
            icon = tool_icon(icon)
        if self.tray_is_temporary(dock):
            icon = _temporary_tab_icon(icon)
        dock.setWindowIcon(icon)

    def _settle_tab_icons(self) -> None:
        """A panel that brought no icon — an extension's, or one an
        extension built itself instead of add_panel — gets its initial, so
        its tab is never blank; then every tab takes its panel's icon."""
        from PySide6.QtWidgets import QDockWidget
        from views.icons import letter_icon
        self._tab_icons_due = False
        hosts = (self, self.__dict__.get("_panels_float"))
        for d in self.findChildren(QDockWidget):
            if d.parent() in hosts and not d.testAttribute(Qt.WA_SetWindowIcon):
                d.setWindowIcon(letter_icon(d.windowTitle()))
                # Noted, so a change of theme draws it again in the new ink.
                d.setProperty("icon_letter", d.windowTitle())
        self._sync_tab_icons()

    def _sync_tab_icons(self) -> None:
        """Qt copies a panel's icon into its tab only as the tab forms (a
        new title is copied, a new icon is not): one set later — a panel
        added after start-up, the theme or the accent redrawn — is copied
        in here."""
        from PySide6.QtWidgets import QDockWidget
        from shiboken6 import isValid
        hosts = (self, self.__dict__.get("_panels_float"))
        docks = [d for d in self.findChildren(QDockWidget)
                 if d.parent() in hosts]
        for tb in self._dock_tab_bars():
            if not isValid(tb):
                continue
            for i in range(tb.count()):
                d = self._tab_panel(tb, i, docks)
                if d is not None and \
                        tb.tabIcon(i).cacheKey() != d.windowIcon().cacheKey():
                    tb.setTabIcon(i, d.windowIcon())

    def _show_tab_tip(self, bar, event) -> None:
        """The name of the tray under the pointer. Qt's own tray tab bars
        show a tab's tooltip only when its name is cut short — and with
        the icon alone nothing is ever cut, so it never came."""
        from PySide6.QtWidgets import QToolTip
        i = self._tab_on_bar_at(bar, event.pos())
        tip = bar.tabToolTip(i) if i >= 0 else ""
        if tip:
            QToolTip.showText(event.globalPos(), tip, bar, bar.tabRect(i))
        else:
            QToolTip.hideText()

    def _dock_tab_bars(self) -> list:
        from PySide6.QtWidgets import QTabBar
        hosts = (self, self.__dict__.get("_panels_float"))
        return [tb for tb in self.findChildren(QTabBar)
                if tb.parent() in hosts]

    def _style_dock_tabs_soon(self) -> None:
        """One pass of :meth:`_style_dock_tabs` at the next turn of the
        event loop, however many ask before it comes: every dock's
        visibility, place and icon signals ask, and while the window is
        built they came 243 times, each pass a findChildren over the whole
        window (~1 s of the start, 05-12)."""
        if self.__dict__.get("_dock_tabs_due"):
            return
        self._dock_tabs_due = True

        def run():
            self._dock_tabs_due = False
            self._style_dock_tabs()
        QTimer.singleShot(0, self, run)

    def _style_dock_tabs(self) -> None:
        """Icons only (the name is the tooltip and heads the panel), scroll
        arrows when even so they do not fit. Qt makes a tab bar per tabbed
        group as they form, so this runs again as children come; each bar
        is watched once (drags out of it, drops on it)."""
        from shiboken6 import isValid
        # This runs hundreds of times while the window is built (for every
        # child that comes): the icons once, when it settles.
        if not getattr(self, "_tab_icons_due", False):
            self._tab_icons_due = True
            QTimer.singleShot(0, self, self._settle_tab_icons)
        for tb in self._dock_tab_bars():
            if not isValid(tb):
                continue
            self._retire_stale_tab_bar(tb)
            tb.setElideMode(Qt.ElideNone)
            tb.setUsesScrollButtons(True)
            if not tb.property("ingetrazo_watched"):
                tb.setProperty("ingetrazo_watched", True)
                tb.setProperty("ingetrazo_options_px", self._OPTIONS_CELL)
                tb.setProperty("ingetrazo_end_room", self._OPTIONS_CELL
                               + self._PLUS_PX + 2 * self._PLUS_GAP)
                tb.setAcceptDrops(True)
                tb.installEventFilter(self)
                tb.setIconSize(QSize(DOCK_TAB_ICON_PX, DOCK_TAB_ICON_PX))
                tb.setStyle(self.icon_tab_style())
                self._add_options_button(tb)
                tb.tabMoved.connect(lambda *_a, bar=tb: QTimer.singleShot(
                    0, bar, lambda: self._measure_tabs_again(bar)))
            self._add_panels_button(tb)
        # A tray alone on its side has no tab bar from Qt — only its title
        # bar, an empty strip: it gets a tab of its own there, so it can
        # still be dragged across, right-clicked and dropped on.
        for d in self._sidebar_docks():
            if d.property("ingetrazo_titles") is None:
                d.setProperty("ingetrazo_titles", True)
                bump = lambda *_a: self._style_dock_tabs_soon()
                d.visibilityChanged.connect(bump)
                d.dockLocationChanged.connect(bump)
                d.windowIconChanged.connect(bump)
            # Its name on top. Tabbed with others, Qt's tab bar holds its
            # tab; alone on its side, its own tab goes beside the name.
            alone = not any(not o.isHidden()
                            for o in self.tabifiedDockWidgets(d))
            current = d.titleBarWidget()
            if not isinstance(current, _DockHeader) \
                    or (current.tab is not None) != alone \
                    or current.temporary != self.tray_is_temporary(d):
                header = _DockHeader(self, d, alone)
                if header.tab is not None:
                    self._add_panels_button(header.tab)
                d.setTitleBarWidget(header)
                if current is not None:
                    current.deleteLater()

    def _retire_stale_tab_bar(self, bar) -> bool:
        """Hide a tray tab bar Qt left on screen from an earlier layout.

        The saved layout restored a second time while the window is shown
        (an extension's toolbar arriving late, ``restore_late_toolbars``)
        left old tab bars visible on top of the real one: Render opened
        Render Studio's tab and the bar the clicks landed on still listed
        the quick render, so Properties could not be brought to the front
        until «Restore default panels» (Windows round 0.6.5). Qt's own bar
        of a group lists only the group's shown panels; one that names a
        closed panel, or panels not tabbed together, is such a leftover.
        Whether it was hidden."""
        if bar.isHidden() or bar.count() == 0:
            return False
        docks = [self._dock_of_tab(bar, i) for i in range(bar.count())]
        if any(d is None for d in docks):
            return False                # not all ours: leave it alone
        first = docks[0]
        group = {first, *(d for d in self.tabifiedDockWidgets(first)
                          if not d.isHidden())}
        if all(not d.isHidden() for d in docks) and set(docks) == group:
            return False
        bar.hide()
        return True

    #: The «+» after the tray tabs, and the gap it keeps from the arrows.
    _PLUS_PX = 20
    _PLUS_GAP = 4
    #: The gear, and the cell it keeps fixed at the end of a tray tab bar.
    _OPTIONS_PX = 24
    _OPTIONS_CELL = 30

    def _panel_options_button(self, parent, dock=None):
        """The gear of the panels' options (_open_panel_options)."""
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QToolButton
        btn = QToolButton(parent)
        btn.setObjectName("panel_options_button")
        btn.setIcon(tool_icon("panel_options"))
        btn.setIconSize(QSize(18, 18))
        btn.setToolTip(tr("Panel options"))
        btn.setAutoRaise(True)
        btn.clicked.connect(lambda: self._open_panel_options(btn, dock))
        return btn

    def _add_options_button(self, bar) -> None:
        btn = self._panel_options_button(bar)
        btn.show()

    def _real_tab_rect(self, bar, index: int):
        """Tab ``index`` as it shows: a last tab without the room it keeps
        for the «+» and the gear."""
        rect = bar.tabRect(index)
        if not _tab_end_room(bar):
            return rect
        vertical = bar.shape() in _VERTICAL_TABS
        own = (bar.iconSize().height() if vertical
               else bar.iconSize().width()) + 2 * _IconTabStyle.PAD
        return _cut_to_own_size(rect, own, bar.shape(), bar.isRightToLeft())

    def _measure_tabs_again(self, bar) -> None:
        """Qt moves a tab with the size it had, and only the last one keeps
        room after it: each measured with its own, once no drag is on (Qt
        moves them all along a drag, reading their places as it goes)."""
        if bar.property("ingetrazo_press") in (None, -1):
            bar.setIconSize(bar.iconSize())

    def _tab_on_bar_at(self, bar, pos) -> int:
        """The tab whose drawing is under ``pos`` (bar coordinates), or -1."""
        i = bar.tabAt(pos)
        return i if i >= 0 and self._real_tab_rect(bar, i).contains(pos) else -1

    def _add_panels_button(self, bar) -> None:
        """A «+» right after the last tab of a tray tab bar: the Window ▸
        Panels list, so it shows at a glance that more panels can be
        added. Once per bar; the bar's own events keep it in place."""
        from PySide6.QtWidgets import QStyle, QToolButton
        if bar.findChild(QToolButton, "add_panels_button") is not None:
            return
        # With more tabs than fit, Qt ends them where its scroll arrows
        # begin: told the arrows are wider by a «+», it leaves that room
        # free of tabs, and _place_add_panels_button gives the arrows back
        # their own width at the bar's end with the «+» just before them.
        arrow = bar.style().pixelMetric(
            QStyle.PM_TabBarScrollButtonWidth, None, bar)
        bar.setProperty("ingetrazo_arrow_px", arrow)
        room = (2 * arrow + self._PLUS_PX + 2 * self._PLUS_GAP
                + int(bar.property("ingetrazo_options_px") or 0))
        bar.setStyleSheet(bar.styleSheet()
                          + f" QTabBar::scroller {{ width: {room}px; }}")
        btn = QToolButton(bar)
        btn.setObjectName("add_panels_button")
        btn.setText("+")
        btn.setToolTip(tr("Add panels…"))
        btn.setStatusTip(tr("Choose which panels the sidebar shows."))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        btn.setFixedSize(self._PLUS_PX, self._PLUS_PX)
        theme_style(btn,             # {accent_rgb}: Preferences ▸ Accent colour
            # Opaque: over the tabs cut by the arrows it ends them cleanly.
            "QToolButton {{ border: none; border-radius: 4px;"
            " background: palette(window); font-weight: bold; font-size: 14px; padding: 0 0 2px 0; }}"
            "QToolButton:hover {{ background: rgb({accent_rgb});"
            " color: white; }}")
        btn.clicked.connect(lambda: self._open_panels_menu(btn))
        btn.show()
        self._place_add_panels_button(bar)

    def _place_add_panels_button(self, bar) -> None:
        """After the last tab while they all fit; when they do not, in the
        room kept before the scroll arrows, which go back to their own
        width at the bar's end."""
        from PySide6.QtCore import QPoint, QRect
        from PySide6.QtWidgets import QToolButton
        btn = bar.findChild(QToolButton, "add_panels_button")
        if btn is None or bar.count() == 0:
            return
        gear = bar.findChild(QToolButton, "panel_options_button")
        cell = int(bar.property("ingetrazo_options_px") or 0)
        if bar.shape() in _VERTICAL_TABS:
            self._place_add_panels_button_down(bar, btn, gear, cell)
            return
        # Worked out left to right; a right-to-left bar (#1067) mirrors
        # every place, so the room and the arrows sit at its other end.
        from views.rtl import visual_rect
        whole = bar.rect()
        if gear is not None:             # fixed at the bar's end, whatever comes
            geo = visual_rect(bar, whole, QRect(
                bar.width() - cell, 0, cell, bar.height()))
            if gear.geometry() != geo:
                gear.setFixedSize(geo.size())
                gear.setGeometry(geo)
        last = visual_rect(bar, whole,
                           self._real_tab_rect(bar, bar.count() - 1))
        y = max(0, last.center().y() - btn.height() // 2 + 1)
        rtl = bar.isRightToLeft()
        arrows = sorted((b for b in bar.findChildren(QToolButton)
                         if b is not btn and b is not gear and b.isVisible()),
                        key=(lambda b: -b.x()) if rtl else (lambda b: b.x()))
        if arrows:
            w = int(bar.property("ingetrazo_arrow_px") or arrows[0].width())
            x = bar.width() - cell
            for b in reversed(arrows):
                x -= w
                geo = visual_rect(bar, whole, QRect(x, b.y(), w, b.height()))
                if b.geometry() != geo:
                    b.setGeometry(geo)
            # The whole room, top to bottom: the cut tab ends at its edge.
            plus = self._PLUS_PX + 2 * self._PLUS_GAP
            geo = QRect(max(0, x - plus), 0, plus, bar.height())
        else:
            geo = QRect(max(0, min(last.right() + 3,
                                   bar.width() - cell - self._PLUS_PX - 2)), y,
                        self._PLUS_PX, self._PLUS_PX)
        geo = visual_rect(bar, whole, geo)
        if btn.geometry() != geo:
            btn.setFixedSize(geo.size())
            btn.setGeometry(geo)
        _keep_on_top(bar, gear, btn)

    def _place_add_panels_button_down(self, bar, btn, gear, cell) -> None:
        """The same on a bar that runs top to bottom: under the last tab
        while they all fit; when they do not, above the arrows, with the
        gear fixed at its end."""
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QToolButton
        if gear is not None:
            geo = QRect(0, bar.height() - cell, bar.width(), cell)
            if gear.geometry() != geo:
                gear.setFixedSize(geo.size())
                gear.setGeometry(geo)
        arrows = sorted((b for b in bar.findChildren(QToolButton)
                         if b is not btn and b is not gear and b.isVisible()),
                        key=lambda b: b.y())
        if arrows:
            h = int(bar.property("ingetrazo_arrow_px") or arrows[0].height())
            y = bar.height() - cell
            for b in reversed(arrows):
                y -= h
                geo = QRect(b.x(), y, b.width(), h)
                if b.geometry() != geo:
                    b.setGeometry(geo)
            plus = self._PLUS_PX + 2 * self._PLUS_GAP
            geo = QRect(0, max(0, y - plus), bar.width(), plus)
        else:
            last = self._real_tab_rect(bar, bar.count() - 1)
            geo = QRect(max(0, (bar.width() - self._PLUS_PX) // 2),
                        max(0, min(last.bottom() + 3,
                                   bar.height() - cell - self._PLUS_PX - 2)),
                        self._PLUS_PX, self._PLUS_PX)
        if btn.geometry() != geo:
            btn.setFixedSize(geo.size())
            btn.setGeometry(geo)
        _keep_on_top(bar, gear, btn)

    def _area_of_bar(self, bar):
        """The side a tab bar is on, from the trays on its tabs."""
        for i in range(bar.count()):
            dock = self._dock_of_tab(bar, i)
            if dock is not None:
                return self.dockWidgetArea(dock)
        return None

    def _open_panels_menu(self, btn) -> None:
        menu = _StayOpenMenu(self)
        self._fill_panels_menu(menu, self._area_of_bar(btn.parentWidget()))
        self._popup_menu(menu, btn.mapToGlobal(btn.rect().bottomLeft()))

    def _open_panel_options(self, btn, dock=None) -> None:
        """The gear: of ``dock``, or of the tray in front on the tab bar
        that holds the button."""
        if dock is None:
            bar = btn.parentWidget()
            dock = self._dock_of_tab(bar, bar.currentIndex())
        if dock is None:
            return
        menu = _StayOpenMenu(self)
        self._fill_panel_options_menu(menu, dock)
        self._popup_menu(menu, btn.mapToGlobal(btn.rect().bottomLeft()))

    def _fill_panel_options_menu(self, menu, dock) -> None:
        """Where the tabs run, this panel to the other side, and the panels
        list, a closed one opening on this side."""
        from PySide6.QtGui import QActionGroup
        self._fill_panels_menu(menu, self.dockWidgetArea(dock))
        first = menu.actions()[0]
        group = QActionGroup(menu)
        for vertical, label in ((False, "Tabs on top"),
                                (True, "Tabs on the right, vertical")):
            act = QAction(tr(label), menu)
            act.setCheckable(True)
            act.setChecked(self.dock_tabs_vertical() == vertical)
            group.addAction(act)
            act.triggered.connect(
                lambda _c=False, v=vertical: self.set_dock_tabs_vertical(v))
            menu.insertAction(first, act)
        menu.insertSeparator(first)
        left = self.dockWidgetArea(dock) == Qt.LeftDockWidgetArea
        move = QAction(tr("Move to the right side") if left
                       else tr("Move to the left side"), menu)
        move.triggered.connect(lambda: self.move_dock(
            dock, Qt.RightDockWidgetArea if left else Qt.LeftDockWidgetArea))
        menu.insertAction(first, move)
        floating = QAction(tr("Floating panels"), menu)
        floating.setCheckable(True)
        floating.setChecked(self._floats(dock))
        floating.setStatusTip(tr(
            "The panels of this side in a window of their own, which can "
            "go anywhere, also to another screen."))
        floating.triggered.connect(
            lambda on: self.set_panels_floating(on, dock))
        menu.insertAction(first, floating)
        menu.insertSeparator(first)

    def _popup_menu(self, menu, pos) -> None:
        menu.exec(pos)

    @staticmethod
    def _tab_panel(bar, index, docks):
        """The panel of ``docks`` that tab ``index`` of ``bar`` stands for.

        By the panel itself, which Qt keeps in the tab's data (its address),
        and only failing that by its title: two panels may share one — an
        extension's «Scenes» beside the window's own — and by title the tab
        of one answered for the other."""
        from shiboken6 import getCppPointer
        try:
            address = int(bar.tabData(index) or 0)
        except (TypeError, ValueError):
            address = 0
        if address:
            for d in docks:
                if getCppPointer(d)[0] == address:
                    return d
        text = bar.tabText(index)
        return next((d for d in docks if d.windowTitle() == text), None)

    def _dock_of_tab(self, bar, index):
        if index < 0:
            return None
        return self._tab_panel(bar, index, self._sidebar_docks())

    def _dock_tab_at(self, pos):
        """The tray whose tab is under ``pos`` (window coordinates)."""
        from PySide6.QtWidgets import QTabBar
        child = self.childAt(pos)
        while child is not None and not isinstance(child, QTabBar):
            child = child.parentWidget()
        if child is None:
            return None
        return self._dock_of_tab(
            child, self._tab_on_bar_at(child, child.mapFrom(self, pos)))

    def move_dock(self, dock, area) -> None:
        """Put a tray on the ``area`` side (Qt.LeftDockWidgetArea /
        RightDockWidgetArea), tabbed with what is there, in front, and that
        side unfolded."""
        from PySide6.QtCore import QTimer
        if self.dockWidgetArea(dock) == area and not dock.isHidden():
            dock.raise_()
            return
        others = [d for d in self._side_docks(area) if d is not dock]
        self.addDockWidget(area, dock)
        if others:
            self.tabifyDockWidget(others[0], dock)
        dock.show()
        dock.raise_()
        act = (self._act_left_sidebar if area == Qt.LeftDockWidgetArea
               else self._act_sidebar)
        if not act.isChecked():
            act.blockSignals(True)
            act.setChecked(True)
            act.blockSignals(False)
        self._style_dock_tabs_soon()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _set_left_sidebar_visible(self, on: bool) -> None:
        """Ctrl+F6 / the left handle: the trays on the left fold away and
        come back, as Ctrl+F5 does on the right."""
        from PySide6.QtCore import QTimer
        if on:
            shown = getattr(self, "_left_was", None) or []
            for d in shown:
                d.show()
            if shown:
                shown[0].raise_()
            self._left_was = []
        else:
            self._left_was = (self._side_docks(Qt.LeftDockWidgetArea)
                              + self._foreign_side_docks(Qt.LeftDockWidgetArea))
            for d in self._left_was:
                d.hide()
        btn = getattr(self, "_left_handle", None)
        if btn is not None:
            btn.setIcon(tool_icon("side_expand" if on else "side_collapse"))
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _side_dock_event(self, obj, event) -> bool:
        """The drag-a-tab-to-the-other-side part of the event filter: True
        when the event was taken."""
        from PySide6.QtCore import QEvent, QTimer
        t = event.type()
        if obj is self or obj is self.__dict__.get("_panels_float"):
            if t == QEvent.ChildAdded:
                self._style_dock_tabs_soon()
            return False
        is_bar = bool(obj.property("ingetrazo_watched")) \
            if hasattr(obj, "property") else False
        if is_bar:
            # The «+» follows the last tab: tabs come, go, get renamed and
            # dragged along the bar with no signal of their own, but each
            # of those repaints the bar.
            if t in (QEvent.Paint, QEvent.Resize, QEvent.Show):
                self._place_add_panels_button(obj)
            if t == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                pos = event.position().toPoint()
                i = self._tab_on_bar_at(obj, pos)
                # Off the tabs, on the bar: the whole side goes (-2).
                obj.setProperty("ingetrazo_press", i if i >= 0 else -2)
                if i < 0 <= obj.tabAt(pos):     # the room the last tab keeps
                    return True
            elif t == QEvent.MouseButtonRelease:
                obj.setProperty("ingetrazo_press", -1)
                if _tab_end_room(obj):
                    QTimer.singleShot(0, obj,
                                      lambda: self._measure_tabs_again(obj))
            elif t == QEvent.MouseMove and event.buttons() & Qt.LeftButton:
                i = obj.property("ingetrazo_press")
                if i is not None and (i >= 0 or i == -2):
                    r = obj.rect().adjusted(-self._OUT_PX, -self._OUT_PX,
                                            self._OUT_PX, self._OUT_PX)
                    if not r.contains(event.position().toPoint()):
                        obj.setProperty("ingetrazo_press", -1)
                        self._drag_dock_tab(obj, i, event)
                        return True
            elif t in (QEvent.DragEnter, QEvent.DragMove) and \
                    event.mimeData().hasFormat(self.DOCK_MIME):
                event.acceptProposedAction()
                return True
            elif t == QEvent.Drop and \
                    event.mimeData().hasFormat(self.DOCK_MIME):
                here = self._dock_of_tab(obj, 0)
                if here is not None:
                    self.drop_on_side(event.mimeData(),
                                      self.dockWidgetArea(here))
                event.acceptProposedAction()
                return True
            return False
        return False

    def drop_dock_on_viewport(self, event) -> None:
        """A tray tab dropped on the viewport (its own drop handler calls
        this): to the left side on the left half, to the right on the
        right half."""
        x = event.position().x()
        self.drop_on_side(event.mimeData(), Qt.LeftDockWidgetArea
                          if x < self.viewport.width() / 2
                          else Qt.RightDockWidgetArea)
        event.acceptProposedAction()

    def _dock_named(self, mime):
        name = bytes(mime.data(self.DOCK_MIME)).decode("utf-8")
        return next((d for d in self._sidebar_docks()
                     if d.objectName() == name), None)

    def drop_on_side(self, mime, area) -> None:
        """What a dragged tab carries goes to the ``area`` side: one tray
        (its object name), or a whole side (``group:<area>``)."""
        text = bytes(mime.data(self.DOCK_MIME)).decode("utf-8")
        if text.startswith("group:"):
            self.move_side(Qt.DockWidgetArea(int(text[6:])), area)
            return
        dock = self._dock_named(mime)
        if dock is not None:
            self.move_dock(dock, area)

    def move_side(self, from_area, to_area) -> None:
        """Every tray of one side to the other, in their order, the one in
        front staying in front: the whole sidebar dragged across."""
        if from_area == to_area:
            return
        docks = self._side_docks(from_area)
        if not docks:
            return
        front = next((d for d in docks
                      if not d.visibleRegion().isEmpty()), docks[0])
        for d in docks:
            self.move_dock(d, to_area)
        front.raise_()

    # ---- Floating panels: the side's trays in a window of their own --------
    def _float_window(self, make: bool = False):
        """The floating panels' window, made the first time it is needed."""
        win = self.__dict__.get("_panels_float")
        if win is None and make:
            win = self._panels_float = _FloatingPanels(self)
            win.setTabPosition(
                Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea,
                self.tabPosition(Qt.RightDockWidgetArea))
        return win

    def _floats(self, dock) -> bool:
        win = self.__dict__.get("_panels_float")
        return win is not None and dock is not None and dock.parent() is win

    def panels_floating(self) -> bool:
        """Whether the side trays are in their own window now."""
        return bool(self.__dict__.get("_floating_on"))

    # The window's dock calls, taught the floating window: a tray in it is
    # on the side FLOAT_AREA, and putting one there moves it in. The code
    # that moves trays between the sides works for it as it is.
    def dockWidgetArea(self, dock):  # noqa: N802 — Qt override
        if self._floats(dock):
            return FLOAT_AREA
        return super().dockWidgetArea(dock)

    def addDockWidget(self, area, dock, *args):  # noqa: N802 — Qt override
        win = self.__dict__.get("_panels_float")
        if area == FLOAT_AREA:
            if not self._floats(dock):
                super().removeDockWidget(dock)
            self._float_window(make=True).addDockWidget(
                Qt.RightDockWidgetArea, dock)
            return
        if win is not None and dock.parent() is win:
            win.removeDockWidget(dock)
            QTimer.singleShot(0, self, self._end_float_if_empty)
        super().addDockWidget(area, dock, *args)

    def tabifyDockWidget(self, first, second):  # noqa: N802 — Qt override
        if self._floats(first):
            if not self._floats(second):
                self.addDockWidget(FLOAT_AREA, second)
            self.__dict__["_panels_float"].tabifyDockWidget(first, second)
            return
        if self._floats(second):
            self.addDockWidget(super().dockWidgetArea(first), second)
        super().tabifyDockWidget(first, second)

    def tabifiedDockWidgets(self, dock):  # noqa: N802 — Qt override
        if self._floats(dock):
            return self.__dict__["_panels_float"].tabifiedDockWidgets(dock)
        return super().tabifiedDockWidgets(dock)

    def _tab_row(self, dock) -> list:
        """The trays tabbed with ``dock``, in their tab order, itself among
        them; ``[dock]`` when it stands alone."""
        for tb in self._dock_tab_bars():
            row = [self._dock_of_tab(tb, i) for i in range(tb.count())]
            if dock in row:
                return [d for d in row if d is not None]
        return [dock]

    def set_panels_floating(self, on: bool, dock=None) -> None:
        """Gear ▸ Floating panels: the trays of ``dock``'s side (the right
        one without it) out to a window of their own, in their order, the
        one in front still in front — or, off, back to the side they came
        from. Remembered for the next start."""
        st = QSettings()
        if on == self.panels_floating():
            if on:
                self._float_window().raise_()
            return
        if on:
            area = (super().dockWidgetArea(dock) if dock is not None
                    else Qt.RightDockWidgetArea)
            if area not in (Qt.LeftDockWidgetArea, Qt.RightDockWidgetArea):
                area = Qt.RightDockWidgetArea
            side = self._side_docks(area)
            if not side:
                return
            row = self._tab_row(dock if dock in side else side[0])
            docks = [d for d in row if d in side] + \
                [d for d in side if d not in row]
            front = next((d for d in docks
                          if not d.visibleRegion().isEmpty()), docks[0])
            self._float_docks(docks, front)
            st.setValue("ui/panels_floating", "1")
            st.setValue("ui/panels_float_from", int(area.value))
        else:
            win = self._float_window()
            area = Qt.DockWidgetArea(int(st.value(
                "ui/panels_float_from", int(Qt.RightDockWidgetArea.value))))
            self._remember_float_geometry()
            self._dock_floating_back(area)
            st.setValue("ui/panels_floating", "0")
            if win is not None:
                win.hide()
        self._style_dock_tabs_soon()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _float_docks(self, docks, front) -> None:
        """``docks`` into the floating window, tabbed in this order."""
        win = self._float_window(make=True)
        self._floating_on = True
        width = max(d.width() for d in docks) or 360
        for d in docks:
            self.addDockWidget(FLOAT_AREA, d)
        for a, b in zip(docks, docks[1:]):
            win.tabifyDockWidget(a, b)
        for d in docks:
            d.show()
        win._placing = True
        try:
            geo = QSettings().value("ui/panels_float_geometry")
            if not (geo and win.restoreGeometry(geo)):
                # Where the side was: as wide as it, most of the window's
                # height, clear of the window's right edge (that close, a
                # drag would dock it straight back).
                top = self.mapToGlobal(QPoint(0, 0))
                win.resize(width, max(400, int(self.height() * 0.8)))
                win.move(top.x() + max(0, self.width() - width
                                       - 3 * self.FLOAT_DOCK_PX),
                         top.y() + 60)
            win.show()
            QApplication.processEvents()
            self._keep_foot_on_screen(win)
        finally:
            win._placing = False
        front.raise_()
        act = getattr(self, "_act_sidebar", None)
        if act is not None and not act.isChecked():
            act.blockSignals(True)
            act.setChecked(True)
            act.blockSignals(False)

    def _keep_foot_on_screen(self, win) -> None:
        """The floating panels' window, as placed: moved up, and shortened
        if that is not enough, so that it does not end below its screen."""
        screen = win.screen()
        if screen is None:
            return
        area, frame = screen.availableGeometry(), win.frameGeometry()
        over = frame.bottom() - area.bottom()
        if over <= 0:
            return
        up = min(over, max(frame.top() - area.top(), 0))
        win.move(win.x(), win.y() - up)
        if over > up:
            win.resize(win.width(), win.height() - (over - up))

    def _floating_docks(self) -> list:
        """The trays in the floating window, in tab order (closed ones,
        which have no tab, at the end)."""
        win = self.__dict__.get("_panels_float")
        if win is None:
            return []
        mine = [d for d in self._sidebar_docks() if d.parent() is win]
        shown = [d for d in mine if not d.isHidden()]
        row = self._tab_row(shown[0]) if shown else []
        return [d for d in row if d in mine] + [d for d in mine
                                                if d not in row]

    def _dock_floating_back(self, area) -> None:
        """Every tray of the floating window back to ``area``, tabbed after
        what is there, in their order; the closed ones stay closed."""
        docks = self._floating_docks()
        self._floating_on = False
        if not docks:
            return
        front = next((d for d in docks if not d.isHidden()
                      and not d.visibleRegion().isEmpty()), None)
        hidden = {d for d in docks if d.isHidden()}
        here = self._side_docks(area)
        last = here[-1] if here else None
        for d in docks:
            self.addDockWidget(area, d)
            if last is not None:
                self.tabifyDockWidget(last, d)
            last = d
        for d in docks:
            d.setVisible(d not in hidden)
        if front is not None:
            front.raise_()
        act = (getattr(self, "_act_left_sidebar", None)
               if area == Qt.LeftDockWidgetArea
               else getattr(self, "_act_sidebar", None))
        if act is not None and not act.isChecked():
            act.blockSignals(True)
            act.setChecked(True)
            act.blockSignals(False)

    def _end_float_if_empty(self) -> None:
        """Every tray dragged out of the floating window: it goes too."""
        if self.panels_floating() and not self._floating_docks():
            self.set_panels_floating(False)

    def _remember_float_geometry(self) -> None:
        win = self.__dict__.get("_panels_float")
        if win is None or not self.panels_floating():
            return
        st = QSettings()
        st.setValue("ui/panels_float_geometry", win.saveGeometry())
        docks = self._floating_docks()
        st.setValue("ui/panels_float_order",
                    ",".join(d.objectName() for d in docks))
        front = next((d for d in docks if not d.isHidden()
                      and not d.visibleRegion().isEmpty()), None)
        st.setValue("ui/panels_float_front",
                    front.objectName() if front is not None else "")

    def _restore_floating_panels(self) -> None:
        """At start-up: the panels float again if they floated when the
        window closed, the same ones in the same order. (The window saves
        its layout with them docked back, so a start without this — an
        older version — finds them on their side.)"""
        st = QSettings()
        if str(st.value("ui/panels_floating", "0")) != "1":
            return
        names = [n for n in str(st.value("ui/panels_float_order", "")
                                ).split(",") if n]
        trays = {d.objectName(): d for d in self._sidebar_docks()}
        docks = [trays[n] for n in names
                 if n in trays and not trays[n].isHidden()]
        if not docks:
            area = Qt.DockWidgetArea(int(st.value(
                "ui/panels_float_from", int(Qt.RightDockWidgetArea.value))))
            docks = self._side_docks(area)
        if not docks:
            st.setValue("ui/panels_floating", "0")
            return
        front = trays.get(str(st.value("ui/panels_float_front", "")))
        self._float_docks(docks, front if front in docks else docks[0])
        self._style_dock_tabs_soon()
        QTimer.singleShot(0, self, self._place_sidebar_handle)

    def _dock_panels_for_saving(self) -> None:
        """On closing: the floating panels remembered, then docked back,
        so the window's saved layout has every tray in it."""
        if not self.panels_floating():
            return
        st = QSettings()
        self._remember_float_geometry()
        area = Qt.DockWidgetArea(int(st.value(
            "ui/panels_float_from", int(Qt.RightDockWidgetArea.value))))
        self._dock_floating_back(area)
        win = self.__dict__.get("_panels_float")
        if win is not None:
            win.hide()

    #: How near a side of the window (px) the floating panels dragged by
    #: their title bar light it up and, let go there, dock on it.
    FLOAT_DOCK_PX = 40

    def _float_drop_side(self, pointer):
        """The side the floating panels would dock on if let go now: the
        pointer over that side's drop zone, or the floating window's edge
        within FLOAT_DOCK_PX of the window's side. None: not near one."""
        win = self.__dict__.get("_panels_float")
        if win is None or not self.panels_floating():
            return None
        vp = self.viewport
        top_left = vp.mapToGlobal(vp.rect().topLeft())
        inner = QRect(top_left, vp.size())
        w = max(120, min(220, vp.width() // 4))
        frame = win.frameGeometry()
        if not (frame.bottom() > inner.top() and frame.top() < inner.bottom()):
            return None
        near = self.FLOAT_DOCK_PX
        left = QRect(inner.left(), inner.top(), w, inner.height())
        right = QRect(inner.right() - w + 1, inner.top(), w, inner.height())
        if left.contains(pointer) or abs(frame.left() - inner.left()) <= near:
            return Qt.LeftDockWidgetArea
        if right.contains(pointer) \
                or abs(frame.right() - inner.right()) <= near:
            return Qt.RightDockWidgetArea
        return None

    def _float_drag_start(self) -> None:
        """A drag of the floating panels begins (Windows says so; elsewhere
        the first move does): where they were is kept — if they dock,
        that is where they float again next time, not at the edge they
        were dropped on."""
        win = self.__dict__.get("_panels_float")
        if win is None or not self.panels_floating()                 or self.__dict__.get("_float_dragging"):
            return
        self._float_dragging = True
        self._float_drag_geo = win.saveGeometry()
        self.show_drop_zones(True)

    def _float_drag_move(self, pointer) -> None:
        """The floating panels moved by a drag: the side they would dock
        on lights up."""
        if not self.panels_floating():
            return
        self._float_drag_start()
        side = self._float_drop_side(pointer)
        for zone in self._drop_zones():
            zone.set_hot(zone.area == side)

    def _float_drag_end(self, pointer) -> None:
        """The drag let go: near a side, the panels dock on it."""
        if not self.__dict__.get("_float_dragging"):
            return
        self._float_dragging = False
        self.show_drop_zones(False)
        side = self._float_drop_side(pointer)
        if side is None:
            return
        before = self.__dict__.get("_float_drag_geo")
        st = QSettings()
        st.setValue("ui/panels_float_from", int(side.value))
        self.set_panels_floating(False)
        if before is not None:
            st.setValue("ui/panels_float_geometry", before)

    def panels_context_menu(self, host, event) -> None:
        """Right-click on a tray tab bar of the floating panels: the gear's
        menu for the tab under it, or the panels list off the tabs."""
        bar = None
        child = host.childAt(event.pos())
        while child is not None and child is not host:
            if isinstance(child, QTabBar):
                bar = child
                break
            child = child.parentWidget()
        if bar is None:
            event.ignore()
            return
        menu = _StayOpenMenu(self)
        dock = self._dock_of_tab(bar, self._tab_on_bar_at(
            bar, bar.mapFrom(host, event.pos())))
        if dock is not None:
            self._fill_panel_options_menu(menu, dock)
        else:
            self._fill_panels_menu(menu, self._area_of_bar(bar))
        self._popup_menu(menu, event.globalPos())
        event.accept()

    # ---- Drop zones: where a dragged tab can go -------------------------------
    def _drop_zones(self) -> list:
        zones = getattr(self, "_zones", None)
        if zones is None:
            zones = self._zones = [
                _DockDropZone(self, Qt.LeftDockWidgetArea,
                              tr("Left side")),
                _DockDropZone(self, Qt.RightDockWidgetArea,
                              tr("Right side"))]
        return zones

    def show_drop_zones(self, on: bool) -> None:
        """While a tab is dragged, a panel at each edge of the viewport
        says where it can be docked; the one under the pointer lights up,
        and dropping there docks it on that side."""
        from PySide6.QtCore import QRect
        vp = self.viewport
        top_left = vp.mapTo(self, vp.rect().topLeft())
        w = max(120, min(220, vp.width() // 4))
        h = vp.height()
        for zone in self._drop_zones():
            if not on:
                zone.hide()
                continue
            x = top_left.x() + (0 if zone.area == Qt.LeftDockWidgetArea
                                else vp.width() - w)
            zone.setGeometry(QRect(x, top_left.y(), w, h))
            zone.set_hot(False)
            zone.show()
            zone.raise_()

    def _drag_dock_tab(self, bar, index, event) -> None:
        from PySide6.QtCore import QEvent, QMimeData
        from PySide6.QtGui import QDrag, QMouseEvent
        group = index == -2
        dock = self._dock_of_tab(bar, 0 if group else index)
        # End Qt's own move of the tab first, where it stands.
        from PySide6.QtWidgets import QApplication
        QApplication.sendEvent(bar, QMouseEvent(
            QEvent.MouseButtonRelease, event.position(),
            event.globalPosition(), Qt.LeftButton, Qt.NoButton,
            event.modifiers()))
        if dock is None:
            return
        data = QMimeData()
        payload = (f"group:{int(self.dockWidgetArea(dock).value)}" if group
                   else dock.objectName())
        data.setData(self.DOCK_MIME, payload.encode("utf-8"))
        drag = QDrag(bar)
        drag.setMimeData(data)
        drag.setPixmap(bar.grab() if group else bar.grab(bar.tabRect(index)))
        self.show_drop_zones(True)
        try:
            drag.exec(Qt.MoveAction)
        finally:
            self.show_drop_zones(False)

    def _on_preferences(self) -> None:
        """Window ▸ Preferences: the scattered QSettings in one dialog."""
        self.open_preferences()

    def _on_units(self) -> None:
        """Window ▸ Units… (Ctrl+U): Preferences on its Units page."""
        self.open_preferences(page="units")

    def offer_units_at_start(self) -> None:
        """The units question at startup, while the document is still the
        new, untouched one (a file opened from the command line has its
        own units and is never asked about)."""
        if self._bringing_in:
            # A .skp named on the command line: its import lets events
            # through, and the question came up in the middle of it, under
            # its bar — neither could be answered.
            QTimer.singleShot(200, self.offer_units_at_start)
            return
        if getattr(self, "_closed", False):
            return
        if (self._current_path is not None
                or self.viewport.scene.version != self._saved_version):
            return
        from core import templates
        if templates.default_template() is not None:
            return                  # the template says which units (#221)
        from views.units_start_dialog import offer_at_start
        offer_at_start(self)

    def open_preferences(self, shortcut_of=None, page=None) -> None:
        """Preferences; on the Keyboard shortcuts page with that action
        picked when ``shortcut_of`` is given (right click in F3), or on
        ``page`` (``"units"``)."""
        from views.preferences_dialog import PreferencesDialog
        dlg = PreferencesDialog(self)
        if shortcut_of is not None:
            dlg.show_shortcut_of(shortcut_of)
        elif page == "units":
            dlg.show_units_page()
        dlg.exec()
        # Freed now, not when the window goes: each opening used to leave
        # a hidden dialog hanging from the window until the app closed.
        dlg.deleteLater()

    def _on_set_language(self, code: str) -> None:
        """Persist the chosen UI language (applied on next start).

        ``code`` may be :data:`SYSTEM`; switching between it and the
        language it resolves to is saved without a restart note."""
        st = QSettings()
        if code == str(st.value("language") or SYSTEM):
            return
        st.setValue("language", code)
        lang = resolve_language(code)
        if lang == current_language():
            return
        set_language(lang)
        QMessageBox.information(
            self,
            tr("Language changed"),
            tr("Restart IngeTrazo to apply the new language."),
        )

    # ---- Tools ▸ Inferences (#1410) -----------------------------------------

    #: QSettings key: the keys of the switches that are off, comma-separated.
    _INFERENCES_OFF_KEY = "inference/disabled"

    def _build_inference_menu(self, parent) -> QMenu:
        """Tools ▸ Inferences: a check per point inference of
        :data:`core.snap.SNAP_TOGGLES` (an extension's, added with
        ``register_snap_toggle``, shows up the next time the menu opens),
        and «Turn all inferences on». The choice is remembered and holds in
        every view."""
        from core.snap import set_disabled_snap_toggles
        raw = str(QSettings().value(self._INFERENCES_OFF_KEY, "") or "")
        set_disabled_snap_toggles(k.strip() for k in raw.split(","))
        menu = QMenu(tr("Inferences"), parent)
        self._inference_menu = menu         # a QMenu dies with its locals
        self._inference_actions = {}
        # A check for all of them at once (#780): ticked while every one is
        # on; untick it to switch them all off, tick it for all on again.
        act_all = QAction(tr("Turn all inferences on"), self)
        act_all.setCheckable(True)
        act_all.setStatusTip(tr(
            "Tick to switch every point inference of this menu on, untick "
            "to switch them all off."))
        act_all.toggled.connect(self._on_all_inferences)
        menu.addAction(act_all)
        menu.addSeparator()
        self._act_inferences_all = act_all
        # The status bar's Inferences button (#780): a click opens this
        # menu. Not a switch itself, so it is never highlighted.
        self._act_inferences_switch = QAction(tr("Inferences"), self)
        self._act_inferences_switch.setStatusTip(tr(
            "Choose which point inferences are on."))
        self._sync_inference_menu()
        menu.aboutToShow.connect(self._sync_inference_menu)
        return menu

    def _sync_inference_menu(self) -> None:
        """One checkable action per switch, checked while it is on."""
        from core.snap import (SNAP_TOGGLES, disabled_snap_toggles,
                               snap_toggle_enabled)
        for toggle in SNAP_TOGGLES:
            act = self._inference_actions.get(toggle.key)
            if act is None:
                act = QAction(tr(toggle.label), self)
                act.setCheckable(True)
                if toggle.tip:
                    act.setStatusTip(tr(toggle.tip))
                act.toggled.connect(
                    lambda on, k=toggle.key: self._on_inference_toggled(k, on))
                self._inference_menu.addAction(act)
                self._inference_actions[toggle.key] = act
            act.blockSignals(True)
            act.setChecked(snap_toggle_enabled(toggle.key))
            act.blockSignals(False)
        self._act_inferences_all.blockSignals(True)
        self._act_inferences_all.setChecked(not disabled_snap_toggles())
        self._act_inferences_all.blockSignals(False)

    def _on_inference_toggled(self, key: str, on: bool) -> None:
        from core.snap import set_snap_toggle_enabled
        set_snap_toggle_enabled(key, on)
        self._inferences_changed()

    def _on_all_inferences(self, on: bool) -> None:
        """«Turn all inferences on» ticked: every one on; unticked: every
        one off (an extension's switches too)."""
        from core.snap import SNAP_TOGGLES, set_disabled_snap_toggles
        set_disabled_snap_toggles(
            () if on else [t.key for t in SNAP_TOGGLES])
        self._inferences_changed()

    def _inferences_changed(self) -> None:
        """Remember the switches and redraw: the dots at the centre of the
        selected faces come and go with «Face center»."""
        from core.snap import disabled_snap_toggles
        QSettings().setValue(self._INFERENCES_OFF_KEY,
                             ",".join(sorted(disabled_snap_toggles())))
        self._sync_inference_menu()
        # «Point clouds» has a second switch in the Georef tray («Snap to
        # points», #1920): the two must always read alike.
        tray = getattr(self, "georef_tray", None)
        base_map = getattr(tray, "base_map", None)
        if base_map is not None:
            base_map.sync_point_clouds()
        for vp in self.all_viewports():
            vp.update()

    def _build_extensions_menu(self, menubar) -> None:
        """The Extensions menu: one entry per plugin tool discovered by
        :mod:`core.extensions`. The engine guarantees a broken plugin cannot
        break startup — it arrives here as an error entry, shown disabled
        with the exception in its tooltip so the author can fix it."""
        import logging
        from core.extensions import discover_plugins

        ext_menu = menubar.addMenu(tr("Extensions"))
        self._ext_menu = ext_menu           # ExtensionApp.add_menu_action
        # Plugin entries go above this mark; the static entries (examples,
        # plugins folder, guide) sit below it from the start.
        self._ext_anchor = ext_menu.addSeparator()
        # The example extensions (Levels, Polygon properties, Windowizer)
        # install from Manage extensions…, not from a submenu of their own.

        ext_menu.addSeparator()
        manage_action = ext_menu.addAction(tr("Manage extensions…"))
        manage_action.setStatusTip(tr(
            "Browse, install and update community extensions."))
        manage_action.triggered.connect(self._on_manage_extensions)

        # The on-ramp for plugin authors: their folder and the dev guide.
        ext_menu.addSeparator()
        act = ext_menu.addAction(tr("Open extensions folder"))
        act.setStatusTip(tr(
            "Open the folder of your extensions; one put there loads at the "
            "next start."))
        act.triggered.connect(self._on_open_plugins_folder)
        act = ext_menu.addAction(tr("Develop an extension…"))
        act.setStatusTip(tr(
            "Open the guide to writing extensions for IngeTrazo."))
        act.triggered.connect(self._on_develop_plugin)

        # The app itself (main.py) defers the plugins' setup until the window
        # is on screen (#440, @cdblue999: 26 third-party extensions held the
        # first frame for 2.5 s). Anything else — tests, scripts — gets them
        # loaded right here, as before.
        if not self._defer_extensions:
            self.load_extensions()

    def load_extensions(self) -> None:
        """Run every discovered plugin's ``setup(app)`` and add its entries
        to the Extensions menu. Once; later calls do nothing.

        Deferred (the app's own start-up), it runs after ``restoreState``:
        a plugin panel finds its saved place by itself
        (:meth:`_register_extension_dock`), but a plugin TOOLBAR is only
        placed by ``restoreState`` — so if one appears, the saved layout is
        applied again, followed by the same steps that follow it at
        start-up."""
        if getattr(self, "_extensions_loaded", False):
            return
        self._extensions_loaded = True
        import logging
        from core.extensions import discover_plugins

        log = logging.getLogger("ingetrazo.plugins")
        ext_menu = self._ext_menu
        anchor = self._ext_anchor
        bars_before = set(self.findChildren(QToolBar))
        plugins, errors = discover_plugins()
        from core.extension_manager import extension_startup_state
        self._extension_startup_state = extension_startup_state()

        # Shortcuts the app already claimed (toolbar tools, menus — all built
        # before this menu): first come, first served. A plugin asking for a
        # taken key gets its entry without the shortcut, instead of a Qt
        # ambiguity that silently disables the built-in key for both.
        taken = {a.shortcut().toString() for a in self.findChildren(QAction)
                 if not a.shortcut().isEmpty()}
        # The tools that ship with IngeTrazo (Python Console, Model Info…)
        # keep their keys whatever an extension's setup() asks for first:
        # with Point Cloud Splat installed, the console lost Ctrl+Shift+P
        # (extension bench, 10-10). Reserved here, granted to them below.
        from pathlib import Path
        from core.paths import app_root
        bundled = (app_root() / "plugins").resolve()
        reserved: dict = {}
        for plug in plugins:
            try:
                ships = bundled in Path(plug.path).resolve().parents
            except (OSError, TypeError):
                ships = False
            if not ships:
                continue
            for tool in plug.tools:
                seq = (QKeySequence(tool.shortcut).toString()
                       if tool.shortcut else "")
                if seq and seq not in taken and seq not in reserved:
                    reserved[seq] = f"plugin_{plug.stem}_{type(tool).__name__}"
        taken |= set(reserved)
        self._ext_taken_keys = taken

        count = 0
        from views.extension_api import ExtensionApp
        for plug in list(plugins):
            if plug.setup is None:
                continue
            try:
                plug.setup(ExtensionApp(self, plug.stem))
            # SystemExit too: sys.exit() in a setup closed the whole app.
            except (Exception, SystemExit) as exc:  # noqa: BLE001 — never break startup
                log.exception("plugin %r setup failed", plug.stem)
                from core.extensions import PluginError, note_failure
                note_failure(f"plugin {plug.stem!r} setup failed")
                errors.append(PluginError(
                    plug.stem, plug.path, f"{type(exc).__name__}: {exc}"))
                plugins.remove(plug)
                continue
            if not plug.tools:
                count += 1                  # a panel-only extension counts
        self._extension_load_errors = {
            err.stem: {"error": err.error, "path": str(err.path)}
            for err in errors
        }
        entries = sorted(((plug, tool) for plug in plugins
                          for tool in plug.tools),
                         key=lambda pt: getattr(pt[1], "menu_order", 0))
        for plug, tool in entries:
            try:
                self._add_plugin_tool_entry(plug, tool, taken, reserved)
                count += 1
            except Exception:  # noqa: BLE001 — the others still get theirs
                log.exception("plugin %r: bad menu entry", plug.stem)
                from core.extensions import note_failure
                note_failure(f"plugin {plug.stem!r}: bad menu entry")
        try:
            self._group_extension_menu()
        except Exception:  # noqa: BLE001 — a flat menu still works
            log.exception("could not group the Extensions menu")

        for err in errors:
            action = QAction(tr("\u26a0 {name} (load error)", name=err.stem), self)
            action.setEnabled(False)
            action.setToolTip(err.error)
            ext_menu.insertAction(anchor, action)

        if count == 0 and not errors:
            action = QAction(tr("(no plugins found)"), self)
            action.setEnabled(False)
            ext_menu.insertAction(anchor, action)

        # The user's keys for the extensions' entries (#595). The window put
        # the remembered keys on its actions while it was being built, and
        # since #440 the extensions come after it shows: their entries did
        # not exist yet, so a key given to one lasted until the restart.
        # Their own keys are noted first as their factory keys («Reset»).
        from views import shortcuts as _shortcuts
        _shortcuts.remember_defaults(self)
        _shortcuts.apply_user_shortcuts(self)

        if self._defer_extensions and set(self.findChildren(QToolBar)) - bars_before:
            if not self.restore_late_toolbars():
                self._wrap_toolbar_rows()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self, self._fit_docks_to_screen)

    def _add_plugin_tool_entry(self, plug, tool, taken, reserved) -> None:
        """One tool's entry in the Extensions menu. Apart so that a tool
        with an unusable name or shortcut costs only its own entry."""
        import logging
        log = logging.getLogger("ingetrazo.plugins")
        key = f"plugin_{plug.stem}_{type(tool).__name__}"
        action = QAction(tr(tool.name), self)
        if tool.description:
            action.setStatusTip(tr(tool.description))
        if tool.shortcut:
            seq = QKeySequence(tool.shortcut).toString()
            if seq and (seq not in taken or reserved.get(seq) == key):
                action.setShortcut(QKeySequence(tool.shortcut))
                from views.shortcuts import set_tooltip
                set_tooltip(action, tr(tool.name))
                taken.add(seq)
            else:
                log.warning("plugin %r wants shortcut %r, already "
                            "taken; entry added without it",
                            plug.stem, tool.shortcut)
        self._tools[key] = tool
        action.triggered.connect(
            lambda _c, k=key: self._activate_plugin_tool(k))
        self._ext_menu.insertAction(self._ext_anchor, action)
        self.__dict__.setdefault("_ext_action_owner", {})[action] = plug.stem

    def restore_late_toolbars(self) -> bool:
        """Put toolbars that arrived after the window was laid out where the
        saved layout had them: the saved state again, the trays that start
        shown, new bars placed, then every bar re-seated to its own length
        (a raw restoreState brings back the stored lengths and the gaps
        they leave). False, and nothing touched, without a saved layout.
        The extensions' setup takes this path, and so does an extension
        whose worker adds its bars later (ExtensionApp.restore_toolbar_layout)."""
        st = QSettings()
        state = st.value("ui/window_state")
        if not state:
            return False
        restored = bool(self.restoreState(state))
        self._show_default_trays(st)
        self._place_new_toolbars(st)
        self._pack_toolbars()
        return restored

    def _fit_docks_to_screen(self) -> None:
        """Keep the panels' foot on the screen: the window, and the floating
        panels' one, no taller than it."""
        self._fit_window_to_screen(self)
        if self.panels_floating():
            self._fit_window_to_screen(self._float_window())

    def _fit_window_to_screen(self, host) -> None:
        """Give the tallest side panels of ``host`` a scroll bar while it
        cannot be as short as the screen. A panel's minimum height is its
        contents', and the tabbed panels of one side all count: with the
        whole catalog installed one extension's panel asked for 652 px and
        the window needed 902 px on a screen with 890 to give — GNOME
        would not maximize it (Marco, 18-10). A window that fits is left
        as it is, and one Qt had already made taller than the screen (see
        :meth:`_note_grown_past_screen`) comes back to it."""
        from PySide6.QtWidgets import QDockWidget, QFrame, QScrollArea
        screen = host.screen()
        if screen is None:
            return
        grown = host.__dict__.pop("_grown_past_screen", False)
        area = screen.availableGeometry()
        frame_h = max(host.frameGeometry().height() - host.height(), 0)
        limit = area.height() - frame_h
        # QDockWidget.widget(d): an extension's tab answers its panel to
        # Python, but already holds it in a scroll area.
        docks = [d for d in self.findChildren(QDockWidget)
                 if not d.isFloating() and QDockWidget.widget(d) is not None
                 and not isinstance(QDockWidget.widget(d), QScrollArea)
                 and (self.dockWidgetArea(d) in (Qt.LeftDockWidgetArea,
                                                 Qt.RightDockWidgetArea)
                      if host is self else d.parent() is host)]
        docks.sort(key=lambda d: -d.widget().minimumSizeHint().height())
        for dock in docks:
            if host.minimumSizeHint().height() <= limit:
                break
            inner = dock.widget()
            scroll = QScrollArea(dock)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidget(inner)
            dock.setWidget(scroll)
            host.layout().activate()
        if (not grown or host.height() <= area.height()
                or host.minimumSizeHint().height() > area.height()):
            return
        if host.isMaximized():
            host.showNormal()           # resize() would leave it unmaximized
            host.showMaximized()
            return
        host.resize(host.width(), limit)
        host.move(host.x(), area.top())

    def _note_grown_past_screen(self, host, event) -> None:
        """Qt makes a window as tall as its panels need — stacked one over
        another their heights add up — past the screen too, and does not
        take it back when they need less: every panel's bottom buttons were
        left below the screen. Seen as it happens, from a resize."""
        screen = host.screen()
        height = event.size().height()
        if (screen is None or host.isFullScreen()
                or height <= screen.availableGeometry().height()
                or height > host.minimumSizeHint().height()):
            return                      # on screen, or sized by hand
        host._grown_past_screen = True
        QTimer.singleShot(0, self, self._fit_docks_to_screen)

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(event)
        self._note_grown_past_screen(self, event)

    def _on_manage_extensions(self, *_a, search: str = "") -> None:
        """The Extension manager; with ``search``, already looking for it in
        its pages (Quick render ▸ «More options: Render…»)."""
        dialog = self._extension_manager_dialog
        if dialog is None:
            # An exception in a menu slot goes to stderr, and a windowed
            # build has none: the click did nothing at all (#1152).
            try:
                from views.extension_manager_dialog import (
                    ExtensionManagerDialog)
                dialog = ExtensionManagerDialog(self)
            except Exception as exc:  # noqa: BLE001 — say so, whatever it was
                import logging
                from core.extensions import note_failure
                logging.getLogger("ingetrazo.plugins").exception(
                    "the extension manager could not open")
                note_failure("the extension manager could not open")
                QMessageBox.warning(
                    self, tr("Extension manager"),
                    tr("Could not load extensions: {error}",
                       error=f"{type(exc).__name__}: {exc}"))
                return
            self._extension_manager_dialog = dialog
        if search:
            for page in dialog._pages.values():
                page["search"].setText(search)
        dialog.exec()
        if dialog._restart_requested:
            dialog._restart_requested = False
            if self._prepare_extension_restart():
                self._launch_extension_restart()

    def _prepare_extension_restart(self) -> bool:
        if self._workspace is not None:
            QMessageBox.information(
                self, tr("Restart IngeTrazo"),
                tr("Leave the extension workspace before restarting."))
            return False
        if self._current_path is None and self._import_name is not None:
            # Imported files have no native path to reopen. Preserve the
            # converted document through the normal Save As flow first.
            self._on_save()
            return self._current_path is not None and not self._is_dirty()
        return self._confirm_discard(
            tr("Restart IngeTrazo to apply extension changes?"))

    def _launch_extension_restart(self) -> bool:
        from PySide6.QtCore import QProcess

        command = self._new_window_command()
        arguments = command[1:]
        if self._current_path is not None:
            arguments.append(str(self._current_path))
        # The new process reads the arrangement right away: save it as the
        # close below will (floating panels docked first, as on main).
        self._dock_panels_for_saving()
        self._save_window_settings()
        if not QProcess.startDetached(command[0], arguments):
            QMessageBox.warning(
                self, tr("Restart IngeTrazo"),
                tr("Could not restart IngeTrazo."))
            return False
        self._restart_confirmed = True
        self.close()
        return True

    PLUGIN_GUIDE_URL = ("https://github.com/ingelibre/ingetrazo"
                        "/blob/main/docs/plugins.md")

    @staticmethod
    def example_extensions() -> list:
        """``(path, title, blurb)`` of each extension shipped with the app
        (``examples/extensions``); the extension manager installs them."""
        from core.extension_manager import example_extension_files
        return example_extension_files()

    def _on_open_plugins_folder(self) -> None:
        """Open (creating if needed) the per-user plugins directory — drop
        a .py here and its tools appear in Extensions on next start."""
        from core.desktop_open import open_url
        from core.extensions import user_plugins_dir
        folder = user_plugins_dir()
        folder.mkdir(parents=True, exist_ok=True)
        open_url(folder)

    def _on_develop_plugin(self) -> None:
        from core.desktop_open import open_url
        open_url(self.PLUGIN_GUIDE_URL)

    # ---- Extension panels (views.extension_api.ExtensionApp.add_panel) -------
    def _register_extension_dock(self, dock) -> None:
        """Give an extension's panel what the built-in trays get for free.

        ``setup(app)`` may add a panel after ``restoreState`` laid the window
        out, and an extension may add one later still (the first time its
        tool runs), so here a panel gets:

        - **its saved place.** ``restoreDockWidget`` puts it back where the
          user left it last session (area, size, floating, tabbed) when the
          window state knows its ``objectName`` — which is why that name
          must be stable across versions;
        - **a first place** when there is none: tabbed with the trays;
        - **a way back** when closed: Window ▸ Panels lists every tab."""
        if not self.restoreDockWidget(dock):
            # Tabbed with Properties, on whichever side it is: the last
            # tray of the list may have been moved to the other side, and
            # tabbing with it put the extensions in a group of their own.
            area = self.dockWidgetArea(self.tray)
            if area == Qt.NoDockWidgetArea:
                area = Qt.RightDockWidgetArea
            self.addDockWidget(area, dock)
            self.tabifyDockWidget(self.tray, dock)
        self._extension_docks.append(dock)
        self._keep_docked(dock)
        # A panel added after start-up (the first time its tool runs) gets
        # the same rule as the others: closed if the user closed it, or if
        # it asks to start hidden and has not been seen yet.
        st = QSettings()
        hidden = self._hidden_tray_names(st)
        if dock.objectName() in hidden:
            dock.hide()
        elif self.isVisible():
            # Made after the window showed, a widget starts hidden until
            # shown: the tab the extension asked for would not appear.
            dock.show()
        if st.contains("ui/hidden_trays"):
            st.setValue("ui/hidden_trays", sorted(hidden))
        self._mark_trays_known(st, [dock.objectName()])
        menu = getattr(self, "_panels_menu", None)
        if menu is not None:
            self._fill_panels_menu(menu)
        if self.isVisible():                # one added later, from its tool
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, self._fit_docks_to_screen)

    def extension_panels(self) -> dict:
        """``objectName`` → dock for every panel an extension added."""
        return {d.objectName(): d for d in self._extension_docks}

    def _activate_plugin_tool(self, key: str) -> None:
        """Run a plugin tool from the Extensions menu.

        Plugin tools are one-shot (they open a dialog and return): the
        viewport's active tool is left untouched, so the status bar keeps
        telling the truth about which drawing tool is current."""
        tool = self._tools[key]
        self._remember_command(tool.name, lambda: tool.on_activate(self.viewport))
        tool.on_activate(self.viewport)

    def _on_gl_ready(self, info: dict) -> None:
        """A viewport drawn on the CPU is the usual reason a Windows machine
        reports IngeTrazo as unusably slow; say so where the user looks."""
        if not info.get("supported", True):
            # Queued: initializeGL is still on the stack, and a modal loop
            # would run with that context current.
            QTimer.singleShot(0, self, lambda: self._warn_gl_unsupported(info))
            return
        if info.get("software"):
            self.statusBar().showMessage(tr(
                "IngeTrazo is drawing with the software renderer ({renderer}): "
                "the viewport will be slow. Update the graphics driver, or "
                "assign IngeTrazo to the high-performance GPU in Windows "
                "graphics settings.", renderer=info.get("renderer", "")), 30000)
        elif QCoreApplication.instance().property("gpu_pref") == "set":
            # First run on Windows: the preference was just written, and
            # Windows applies it to the next process, not this one.
            self.statusBar().showMessage(tr(
                "IngeTrazo asked Windows for the high-performance GPU; it "
                "applies the next time you open the program."), 20000)

    def _warn_gl_unsupported(self, info: dict) -> None:
        """The context is below OpenGL 3.3, so the viewport draws nothing
        (issue #751): name what Qt got and what fixes it. Once: a
        viewport moved into MultiView gets a new context and asks again."""
        if getattr(self, "_gl_unsupported_shown", False):
            return
        self._gl_unsupported_shown = True
        QMessageBox.critical(self, tr("OpenGL 3.3 not available"), tr(
            "IngeTrazo needs OpenGL 3.3, but this computer only offers "
            "OpenGL {version} ({renderer}). The viewport stays empty.\n\n"
            "Update the graphics driver from the NVIDIA, AMD or Intel "
            "website. On a laptop with two graphics chips, assign IngeTrazo "
            "to the high-performance GPU (Windows: Settings ▸ System ▸ "
            "Display ▸ Graphics) and start it again.",
            version=info.get("version", ""), renderer=info.get("renderer", "")))

    def _on_command_search(self) -> None:
        from views.command_search import open_search
        open_search(self)

    def _on_check_updates(self) -> None:
        from views.update_dialog import start_check
        start_check(self, quiet=False)

    def check_updates_quietly(self) -> None:
        """Once a day at start: see views/update_dialog.py."""
        from views.update_dialog import start_check
        start_check(self, quiet=True)

    def _on_about(self) -> None:
        from core.glinfo import describe
        from views.about_dialog import AboutDialog
        gl_line = describe(getattr(self.viewport, "gl_info", {}))
        # The people outside the project whose work is IN it turn in a
        # carousel there; AUTHORS says what each one gave.
        AboutDialog(self, __version__, gl_line or "").exec()

    def _file_actions(self) -> list[QAction]:
        actions = []

        new_action = QAction(tr("New"), self)
        new_action.setStatusTip(tr(
            "Start a new, empty project in a tab of its own."))
        new_action.setShortcut(QKeySequence.New)
        new_action.triggered.connect(self._on_new)
        actions.append(new_action)

        # Templates (#221): ready-made ones and the user's own.
        template_action = QAction(tr("New from Template…"), self)
        template_action.setStatusTip(tr(
            "Start a new project from a ready-made template or one of "
            "yours."))
        template_action.triggered.connect(self._on_new_from_template)
        actions.append(template_action)

        # A second IngeTrazo beside this one: each window is its own
        # document, and Copy/Paste now crosses between them (issue #76).
        window_action = QAction(tr("New Window"), self)
        window_action.setStatusTip(tr(
            "Open another IngeTrazo window with its own document; copy "
            "and paste work between them."))
        window_action.setShortcut(QKeySequence("Ctrl+Shift+N"))
        window_action.triggered.connect(self._on_new_window)
        actions.append(window_action)

        open_action = QAction(tr("Open…"), self)
        open_action.setStatusTip(tr(
            "Open an IngeTrazo document (.igz) in a tab of its own."))
        open_action.setShortcut(QKeySequence.Open)
        open_action.triggered.connect(self._on_open)
        actions.append(open_action)

        # The last documents, one click away (asked for since the 0.4.x
        # triage; the usual File ▸ Open Recent). Filled when shown, so a
        # file deleted meanwhile just drops off the list.
        self._recent_menu = QMenu(tr("Open Recent"), self)
        self._recent_menu.aboutToShow.connect(self._fill_recent_menu)
        actions.append(self._recent_menu.menuAction())

        recover_action = QAction(tr("Recover a discarded auto-save…"), self)
        recover_action.setStatusTip(tr(
            "Auto-saved copies retired when a session was closed without "
            "saving — the last ones are kept here for a second chance."))
        recover_action.triggered.connect(self._on_recover_discarded)
        actions.append(recover_action)

        save_action = QAction(tr("Save"), self)
        save_action.setStatusTip(tr(_SAVE_TIP))
        save_action.setShortcut(QKeySequence.Save)
        save_action.triggered.connect(self._on_save)
        actions.append(save_action)

        save_as_action = QAction(tr("Save As…"), self)
        save_as_action.setStatusTip(tr(
            "Save the document under another name or in another folder."))
        save_as_action.setShortcut(QKeySequence.SaveAs)
        save_as_action.triggered.connect(self._on_save_as)
        actions.append(save_as_action)

        # The folder of the project in front, with its file picked out;
        # also on the project tab's right-click menu.
        self._act_open_location = QAction(tr("Open File Location"), self)
        self._act_open_location.setStatusTip(tr(_OPEN_LOCATION_TIP))
        self._act_open_location.triggered.connect(
            lambda _c=False: self.open_file_location())
        actions.append(self._act_open_location)

        save_template_action = QAction(tr("Save as Template…"), self)
        save_template_action.setStatusTip(tr(
            "Keep the drawing in front as one of your templates: its units, "
            "layers, materials, styles, scenes and anything drawn in it."))
        save_template_action.triggered.connect(self._on_save_as_template)
        actions.append(save_template_action)

        actions.append(self._separator())

        # One home for everything that comes in, one for everything that
        # goes out — the flat list had import/export items scattered.
        import_menu = QMenu(tr("Import"), self)
        for label, tip, handler in (
            (tr("IngeTrazo document as component (.igz)…"),
             tr("Bring another IngeTrazo document in as one component, "
                "placed with a click."),
             self._on_import_igz),
            (tr("SKP (.skp)…"),
             tr("Bring in a .skp model with its groups, materials and "
                "textures."),
             self._on_import_skp),
            (tr("COLLADA (.dae)…"),
             tr("Bring in a COLLADA model with its materials and "
                "textures."),
             self._on_import_dae),
            (tr("glTF/GLB (.glb)…"),
             tr("Bring in a glTF binary model with its materials and "
                "textures."),
             self._on_import_glb),
            (tr("Wavefront OBJ (.obj)…"),
             tr("Bring in a Wavefront OBJ model with its materials."),
             self._on_import_obj),
            (tr("STL mesh (*.stl)…"),
             tr("Bring in an STL mesh — a 3D print or a scan — at the "
                "scale you choose."),
             self._on_import_stl),
            (tr("Image (PNG / JPG)…"),
             tr("Place a picture in the model to trace over."),
             self._on_import_image),
            (tr("Orthomosaic (GeoTIFF)…"),
             tr("Lay a GeoTIFF orthomosaic under the model at its true "
                "place and size, to trace over."),
             self._on_import_orthophoto),
            (tr("AutoCAD DWG (.dwg)…"),
             tr("Bring in the linework of an AutoCAD drawing, one group per "
                "layer."),
             self._on_import_dwg),
            (tr("AutoCAD DXF (.dxf)…"),
             tr("Bring in the linework of an AutoCAD drawing, one group per "
                "layer."),
             self._on_import_dxf),
            (tr("Georeference (KML / GeoJSON)…"),
             tr("Bring in a KML, KMZ or GeoJSON alignment as paths in their "
                "true place, ready to profile or measure."),
             self._on_import_georef),
            (tr("Survey points CSV (UTM)…"),
             tr("Bring in surveyed points from a CSV file with UTM "
                "coordinates."),
             self._on_import_survey_points),
            (tr("Photogrammetric mesh (WebODM)…"),
             tr("Bring in a WebODM drone survey in its true place, as a "
                "mesh to trace over."),
             self._on_import_photomesh),
            (tr("Point cloud (LAS / PLY / XYZ)…"),
             tr("Bring in a laser scan or a photogrammetric point cloud to "
                "model over, snapping to its points."),
             self._on_import_point_cloud),
        ):
            act = QAction(label, self)
            act.setStatusTip(tip)
            act.triggered.connect(handler)
            import_menu.addAction(act)
        import_menu.addSeparator()
        clear_tex = QAction(tr("Clear imported texture cache…"), self)
        clear_tex.setStatusTip(tr(
            "Delete the images extracted from imported .skp files."))
        clear_tex.triggered.connect(self._on_clear_texture_cache)
        import_menu.addAction(clear_tex)
        actions.append(import_menu)

        export_menu = QMenu(tr("Export"), self)
        for label, tip, handler in (
            (tr("IFC (BIM)…"),
             tr("Save the model as IFC for BIM software, with what the BIM "
                "panel tagged."),
             self._on_export_ifc),
            (tr("glTF / GLB (3D, single file)…"),
             tr("Save the model as one .glb file with its materials and "
                "textures, for Blender and web viewers."),
             self._on_export_glb),
            (tr("USD (.usdz / .usda)…"),
             tr("Save the model as Universal Scene Description, with its "
                "groups, components and materials, for Blender, renderers "
                "and visualisation programs."),
             self._on_export_usd),
            (tr("COLLADA (.dae)…"),
             tr("Save the model as COLLADA, which most 3D programs open; "
                "the texture images go beside the file."),
             self._on_export_dae),
            (tr("STL (3D printing)…"),
             tr("Save the model as an STL mesh for 3D printing."),
             self._on_export_stl),
            (tr("Wavefront OBJ (.obj)…"),
             tr("Save the model as Wavefront OBJ with its materials."),
             self._on_export_obj),
            (tr("SKP 2017 (.skp)…"),
             tr("Save the model as a .skp file in the 2017 format, which "
                "the 2017 version and every later one opens, with its "
                "groups, components, materials, textures and tags."),
             self._on_export_skp),
            (tr("Current view as DXF…"),
             tr("Save the view on screen as a 2D line drawing for CAD, with "
                "the hidden lines removed."),
             self._on_export_view_dxf),
            (tr("Current view as SVG…"),
             tr("Save the view on screen as a vector drawing at 1:100: the "
                "faces in their colours and textures under the lines, one "
                "layer per model layer, to edit in an illustration "
                "program."),
             self._on_export_view_svg),
            (tr("Image (PNG / JPG)…"),
             tr("Save the view on screen as a PNG or JPG picture at the "
                "width you choose."),
             self._on_export_image),
            (tr("360° Image (JPG / PNG)…"),
             tr("Save everything around the camera as one panorama picture, "
                "to look around in a 360° viewer, a phone or a headset."),
             self._on_export_panorama),
            (tr("Scenes as Video…"),
             tr("Save the scenes as a video: the camera glides from one to "
                "the next, with the times of Camera ▸ Animation."),
             self.export_video),
        ):
            act = QAction(label, self)
            act.setStatusTip(tip)
            act.triggered.connect(handler)
            export_menu.addAction(act)
        # The selection as a document of its own (#483): to take a piece of
        # furniture to another project, or keep it for later. Greyed with
        # nothing selected.
        export_menu.addSeparator()
        self._export_selection_action = QAction(
            tr("IngeTrazo (.igz), selection only…"), self)
        self._export_selection_action.setStatusTip(tr(
            "Save what is selected to a separate .igz file, to open it or "
            "import it into another model."))
        self._export_selection_action.triggered.connect(
            self._on_save_selection)
        export_menu.addAction(self._export_selection_action)
        export_menu.aboutToShow.connect(
            lambda: self._export_selection_action.setEnabled(
                bool(self.viewport.scene.selection)))
        actions.append(export_menu)

        # Components moved to the Properties tray (a panel with
        # static thumbnails) — see views/tray.py::ComponentsPanel.

        actions.append(self._separator())

        composer_action = QAction(tr("Sheet composer…"), self)
        composer_action.setStatusTip(tr(
            "Lay out the model on paper at exact scale and export a PDF plan."))
        composer_action.triggered.connect(self._on_open_composer)
        actions.append(composer_action)

        actions.append(self._separator())

        # Projects in tabs (#1066): close the one in front, walk the tabs.
        close_doc = QAction(tr("Close Project"), self)
        close_doc.setStatusTip(tr(
            "Close the project in front, offering to save it; the others "
            "stay open."))
        close_doc.setShortcut(QKeySequence("Ctrl+W"))
        close_doc.triggered.connect(lambda _c=False: self.close_document())
        actions.append(close_doc)
        self._act_close_project = close_doc
        for label, tip, keys, step in (
                (tr("Next Project"), tr("Bring the next project tab to the "
                                        "front."), "Ctrl+PgDown", 1),
                (tr("Previous Project"), tr("Bring the previous project tab "
                                            "to the front."), "Ctrl+PgUp", -1)):
            act = QAction(label, self)
            act.setStatusTip(tip)
            act.setShortcut(QKeySequence(keys))
            act.triggered.connect(lambda _c=False, k=step: self._step_document(k))
            actions.append(act)

        actions.append(self._separator())

        quit_action = QAction(tr("Quit"), self)
        quit_action.setStatusTip(tr(
            "Close IngeTrazo, offering to save what has not been saved."))
        quit_action.setShortcut(QKeySequence.Quit)
        quit_action.triggered.connect(self.close)
        actions.append(quit_action)

        return actions

    def _separator(self) -> QAction:
        sep = QAction(self)
        sep.setSeparator(True)
        return sep

    def _build_statusbar(self) -> None:
        # The status bar carries the Model | Sheet 1 | … strip at its left,
        # on the same row as the measurements box (AutoCAD's Model / Layout
        # tabs): one click from the model to any sheet.
        from views.sheet_tabs import SheetStatusBar
        bar = SheetStatusBar(self, on_model=self._show_model,
                             on_sheet=self._show_strip_sheet,
                             on_new=self._show_new_sheet,
                             on_menu=self._strip_sheet_menu)
        self.setStatusBar(bar)
        self._sheet_tabs = bar.tabs
        # Ctrl+Tab: to the sheets and back (#91, @pacaeiro) — the last sheet
        # shown, as the strip's own tab; Ctrl+Shift+Tab too, with only two
        # places to go. A document without sheets gets its first one.
        # With several projects open (#1066) the same keys walk the project
        # tabs instead, as in a browser; Ctrl+PgDown / Ctrl+PgUp always do.
        from PySide6.QtGui import QShortcut
        for seq, step in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)):
            QShortcut(QKeySequence(seq), self,
                      activated=lambda k=step: self._ctrl_tab(k))
        # ONE hint for the tool and its step (the usual status bar) goes in
        # as the bar's BASE message — SheetStatusBar keeps the Model | Sheet
        # strip glued to the left and restores the base after a timed
        # message (flash_status). A widget of our own here landed LEFT of
        # the strip (Marco, 2026-09-15: «la ubicación de modelo y
        # composiciones siempre debe ser primero»). It replaced a strip of
        # every shortcut at once.
        self._tool_label = QLabel(tr("Tool: none"))
        bar.addPermanentWidget(self._tool_label)
        # Not shown any more: the tool's name leads the hint instead, and the
        # 250 px it held go to the hint (Marco, 23-09 — the icon of the
        # tool is highlighted anyway). Kept as the record other code reads.
        self._tool_label.hide()
        self._refresh_sheet_tabs()

        # Live UTM readout, the way a CAD shows coordinates. Local scene metres
        # are meaningless to anyone outside the file; easting/northing is what
        # goes on a plan, into a GPS, and into a report. Only shown once the
        # scene has a datum — there is no coordinate without one.
        self._coord_label = QLabel("")
        theme_style(self._coord_label, "color:{muted}; padding:0 8px;")
        bar.addPermanentWidget(self._coord_label)

        # What Repeat would run, on the right while Select is up — the VCB
        # box is hidden then, so the corner is free. It cannot ride on the
        # Select hint: in Spanish that line would pass the 112-character
        # cap and lose its end (test_status_hints_fit).
        self._repeat_label = QLabel("")
        theme_style(self._repeat_label, "color:{muted}; padding:0 8px;")
        self._repeat_label.hide()
        bar.addPermanentWidget(self._repeat_label)

        # The status bar's switches (#780): the drawing grid and the point
        # inferences, as icons with their tooltips. A click (or a
        # right-click) on either opens its list of checks: Grid, Snap to
        # Grid and Grid Settings…; the inferences one by one.
        from views.status_toggles import StatusToggles
        self._status_toggles = StatusToggles(bar)
        theme_style(self._status_toggles,
                    # The accent while the pointer is on it or its list is
                    # open, as the toolbars' buttons; plain again after.
                    "QToolButton {{ padding: 1px 6px; border-radius: 3px;"
                    " background: transparent;"
                    " border: 1px solid transparent; }}"
                    "QToolButton:hover {{"
                    " background: rgba({accent_rgb}, 38);"
                    " border-color: rgba({accent_rgb}, 110); }}"
                    "QToolButton:pressed, QToolButton:open {{"
                    " background: rgba({accent_rgb}, 70);"
                    " border-color: rgba({accent_rgb}, 180); }}"
                    "QToolButton::menu-indicator {{ image: none; width: 0; }}")
        # The grid's button opens its list, as the inferences' does: it is
        # no switch itself, so it is never highlighted.
        from views.shortcuts import set_tooltip
        self._act_grid_switch = QAction(tool_icon("grid"), tr("Grid"), self)
        self._act_grid_switch.setStatusTip(tr(
            "Show the grid on the ground, snap to it (F7, F9) and choose "
            "its spacing."))
        set_tooltip(self._act_grid_switch, tr("Grid"))
        grid_menu = QMenu(self)
        grid_menu.addAction(self._act_grid_show)
        grid_menu.addAction(self._act_grid_snap)
        grid_menu.addSeparator()
        grid_menu.addAction(self._act_grid_settings)
        self._grid_menu = grid_menu              # a QMenu dies with its locals
        self._act_inferences_switch.setIcon(tool_icon("inferences"))
        set_tooltip(self._act_inferences_switch, tr("Inferences"))
        icon_actions = self.__dict__.setdefault("_icon_actions", [])
        icon_actions += [(self._act_grid_switch, "grid"),
                         (self._act_inferences_switch, "inferences")]
        self._status_toggles.add("grid", self._act_grid_switch,
                                 menu=grid_menu, popup=True,
                                 context=grid_menu)
        self._status_toggles.add("inferences", self._act_inferences_switch,
                                 menu=self._inference_menu, popup=True,
                                 context=self._inference_menu)
        self._sync_grid_actions()

        # Measurements box (VCB), pinned bottom-right: a caption
        # ("Length" / "Dimensions" / "Distance") plus a boxed field showing the
        # live measurement, or what you're typing (highlighted while typing).
        self._vcb_buffer = ""
        self._vcb_live = ""
        self._vcb_name = QLabel("")
        theme_style(self._vcb_name, "color:{muted}; padding:0 4px;")
        self._vcb_value = QLabel("")
        self._vcb_value.setMinimumWidth(130)
        self._vcb_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._vcb_value.setStyleSheet(self._VCB_IDLE_STYLE)
        bar.addPermanentWidget(self._vcb_name)
        bar.addPermanentWidget(self._vcb_value)
        # The grid and inference icons last: always the far right of the
        # bar, the measurements box right beside them on their left.
        bar.addPermanentWidget(self._status_toggles)
        # Numbers and coordinates read left to right in a mirrored (right-to-
        # left, #1067) interface too: what is typed here goes to the tools.
        from views.rtl import keep_ltr
        keep_ltr(self._vcb_value, self._coord_label)

        # (valueBufferChanged → _on_value_buffer: see _wire_viewport.)
        # The coordinate and measurement texts change on EVERY mouse move;
        # each setText dirties the status bar and Qt flushes the top-level
        # window's backing store (3072×1920 px at scale 2 on Marco's
        # laptop) — measured 2026-09-14 on the plaza: frames p90 190 ms with
        # the labels live, 57 ms with them frozen. They now settle at most
        # ~12 times a second, and only when the text actually changed.
        self._status_pending: dict = {}
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(self.STATUS_TEXT_MS)
        self._status_timer.timeout.connect(self._flush_status_texts)
        # (measurementChanged / coordinateChanged: see _wire_viewport.)

    _VCB_IDLE_STYLE = (
        "color:#0F141B; background:#FFFFFF; border:1px solid #9aa3ad;"
        "border-radius:3px; padding:2px 8px;"
    )
    _VCB_ACTIVE_STYLE = (
        "color:#0F141B; background:#FFF3C4; border:1px solid #E0A800;"
        "border-radius:3px; padding:2px 8px;"
    )

    def _on_value_buffer(self, text: str) -> None:
        self._vcb_buffer = text
        self._refresh_vcb()

    #: How often the per-hover status texts may repaint (ms).
    STATUS_TEXT_MS = 80

    def _queue_status_text(self, which: str, text: str) -> None:
        self._status_pending[which] = text
        if not self._status_timer.isActive():
            self._status_timer.start()

    def _tool_key(self, tool) -> str | None:
        for key, t in self._tools.items():
            if t is tool:
                return key
        return None

    def _update_status_hint(self) -> None:
        """Refresh the one-line hint for the active tool and its step: the
        status bar's base message, under any timed one."""
        bar = self.statusBar()
        if bar is None:
            return
        from views.status_hints import hint_for
        vp = self.viewport
        tool = vp.active_tool
        nav = getattr(vp, "nav_mode", None)
        text = hint_for(self._tool_key(tool), tool, nav,
                        getattr(vp, "linear_inference_mode", None))
        # The tool's name leads its hint (it used to sit apart, on the right).
        if nav is not None:
            name = tr(nav.replace("_", " ").capitalize())
        elif tool is not None:
            name = tr(tool.name)
        else:
            name = ""
        self._refresh_repeat_hint()
        if name and text:
            text = f"{name} — {text}"
        elif name:
            text = name
        if text != getattr(bar, "_base", None):
            if hasattr(bar, "_base"):
                # Keep a running timed message; only the base changes.
                bar._base = text
                if not bar._timer.isActive():
                    bar._msg.setText(text)
            else:
                bar.showMessage(text)

    @property
    def status_hint(self) -> str:
        bar = self.statusBar()
        return getattr(bar, "_base", None) or (bar.currentMessage() if bar else "")

    def _flush_status_texts(self) -> None:
        self._update_status_hint()
        pending, self._status_pending = self._status_pending, {}
        coord = pending.get("coordinate")
        if coord is not None and coord != self._coord_label.text():
            from views.status_hold import set_text_held
            set_text_held(self._coord_label, coord)
            # The compact readout above; the full one, zone included, on hover.
            self._coord_label.setToolTip(
                getattr(self.viewport, "_last_coordinate_full", "") or "")
        meas = pending.get("measurement")
        if meas is not None and meas != getattr(self, "_vcb_live", None):
            self._on_measurement(meas)

    def _forget_coordinate(self) -> None:
        """A new or opened document: the UTM readout of the one before
        goes. The viewport only clears it on the next hover, so after File ▸
        New the bar kept the previous model's easting/northing (#759)."""
        self.viewport._last_coordinate = ""
        self.viewport._last_coordinate_full = ""
        self._status_pending.pop("coordinate", None)
        from views.status_hold import set_text_held
        set_text_held(self._coord_label, "")        # and lets its width go
        self._coord_label.setToolTip("")

    def _on_measurement(self, text: str) -> None:
        self._vcb_live = text
        self._refresh_vcb()

    def _refresh_vcb(self) -> None:
        tool = self.viewport.active_tool
        # A tool may vary its caption with state (Circle: "Lados" before the
        # centre, "Radio" after); fall back to the static label.
        dynamic = getattr(tool, "vcb_caption", None) if tool is not None else None
        caption = (dynamic() if callable(dynamic)
                   else getattr(tool, "vcb_label", None)) if tool is not None \
            else None
        live = self._vcb_live
        if tool is None and getattr(self.viewport, "nav_mode", None) == "zoom":
            # Zoom takes the lens typed in the box (35mm, 60deg): the box
            # shows, reading the focal length the view has now.
            caption = "Field of view"
            cam = self.viewport.camera
            live = (f"{cam.focal_mm:.0f} mm" if cam.perspective else "—")
        from views.status_hold import release, set_text_held
        if tool is not getattr(self, "_vcb_tool", None):
            # Another tool: the box sizes to its text again.
            self._vcb_tool = tool
            release(self._vcb_value, 130)
        self._vcb_name.setVisible(caption is not None)
        self._vcb_value.setVisible(caption is not None)
        if caption is None:
            release(self._vcb_value, 130)
            return
        # Each call came with every measurement (~12 a second while drawing)
        # and set the box's style sheet again, the same one: Qt repolishes,
        # the status bar lays itself out again and the whole window under it
        # repaints — ~5 ms in one frame of six of a Line in the Plaza
        # (19-11). Only what changed is set now.
        if self._vcb_name.text() != tr(caption):
            self._vcb_name.setText(tr(caption))
        text, style = ((f"{self._vcb_buffer}", self._VCB_ACTIVE_STYLE)
                       if self._vcb_buffer else (live, self._VCB_IDLE_STYLE))
        # Held at its widest while the number runs (views/status_hold.py).
        set_text_held(self._vcb_value, text, 130)
        if self._vcb_value.styleSheet() != style:
            self._vcb_value.setStyleSheet(style)

    # ---- Tool routing -------------------------------------------------------
    def _tool_allowed(self, key: str, name: str) -> bool:
        """False (with a status message) when the workspace's tool filter
        refuses ``key``."""
        if self._tool_filter is None or key in self._tool_filter:
            return True
        self.statusBar().showMessage(
            tr("{name} is not available here.", name=tr(name)), 3000)
        return False

    def split_with_plane(self, plane) -> list:
        """Right-click ▸ Split with This Plane (#888): cut the solids the
        plane goes through — only the selected ones when solids are
        selected with it — and take the plane away."""
        from core.group import Group
        from core.solids import is_solid
        from tools.solid_tools import split_with_plane
        others = [g for g in self.viewport.scene.selection
                  if isinstance(g, Group) and g is not plane and is_solid(g)]
        return split_with_plane(self.viewport, plane, others or None)

    def _activate_tool(self, key: str) -> None:
        if not self._tool_allowed(key, self._tools[key].name):
            return
        tool = self._tools[key]
        self.viewport.set_active_tool(tool)
        grid = self._doc.view_grid if self.__dict__.get("_doc") else None
        if grid is not None and key != "select":
            grid.cross.hide()
        if key == "tape":
            tool.start_from_hover(self.viewport)
        action = self._tool_actions.get(key)
        if action is not None:
            action.setChecked(True)
        self._tool_label.setText(tr("Tool: {name}", name=tr(tool.name)))
        self._refresh_vcb()
        self._update_status_hint()
        # Select is where Repeat is pressed FROM, and the two tools entered
        # from a right-click need the face or group that click was on.
        if key not in ("select", "texture_position", "change_axes",
                       "scale_manager"):
            self._remember_command(tool.name,
                                   lambda k=key: self._activate_tool(k))

    # ---- Repeat last command (Blender Shift+R, right-click ▸ Repeat) -------
    def _remember_command(self, label: str, run) -> None:
        self._last_command = (label, run)
        act = getattr(self, "_repeat_action", None)
        if act is not None:
            act.setText(tr("Repeat {name}", name=tr(label)))
            act.setEnabled(True)
        self._refresh_repeat_hint()

    def _refresh_repeat_hint(self) -> None:
        """Say what Repeat would run, before it runs — with the keys it has
        NOW: the shortcut editor (#138) may have moved or cleared them."""
        lab = getattr(self, "_repeat_label", None)
        if lab is None:
            return
        last = getattr(self, "_last_command", None)
        show = (last is not None
                and self.viewport.active_tool is self._tools["select"])
        if show:
            keys = self._repeat_action.shortcut().toString(
                QKeySequence.NativeText)
            text = (tr("{keys}: repeat {name}", keys=keys, name=tr(last[0]))
                    if keys else tr("Repeat {name}", name=tr(last[0])))
            if lab.text() != text:
                lab.setText(text)
        lab.setVisible(show)

    def repeat_last_command(self) -> bool:
        """Run again the last tool picked or one-shot command applied.

        A tool comes back as if its key were pressed; a command runs on the
        CURRENT selection — the point of it: reverse this face, select the
        next, repeat."""
        last = getattr(self, "_last_command", None)
        if last is None:
            self.viewport.flash_status(tr("Nothing to repeat yet"), 3000)
            return False
        label, run = last
        run()
        self.viewport.flash_status(tr("Repeat: {name}", name=tr(label)), 2000)
        self.viewport.update()
        return True

    def _activate_nav(self, key: str) -> None:
        self.viewport.set_nav_mode(key)
        # The keys typed next are the view's (Zoom takes «35mm»), wherever
        # the keyboard was — a panel's list, a field.
        self.viewport.setFocus(Qt.OtherFocusReason)
        action = self._nav_actions.get(key)
        if action is not None:
            action.setChecked(True)
        self._tool_label.setText(
            tr("Nav: {name}", name=tr(key.capitalize())))
        self._refresh_vcb()
        self._update_status_hint()

    def _can_make_here(self) -> bool:
        """Make Group, Make Component and Explode work inside an open
        group or component — what they make goes into it (#490, #561) and
        leaving shares it back to every copy of a component."""
        return True

    def _execute_make(self, cmd) -> None:
        """Run a Make Group / Make Component / Explode command where the
        user is: at the model, or into the open group."""
        ctx = self.viewport.scene.edit_group
        if ctx is not None:
            from core.history import GroupInContextCommand
            cmd = GroupInContextCommand(cmd, ctx)
        self.viewport.history.execute(cmd)

    @_repeatable("Make Group")
    def _on_make_group(self) -> None:
        """Make Group (G) over the selection.

        Every path here ANSWERS. A refusal whispered into the status bar for
        five seconds, or an empty selection that returns in silence, reads to
        the user as "I pressed Create group and it does not create" — which
        is exactly how this was reported."""
        if not self._can_make_here():
            return
        sel = self.viewport.scene.selection
        from core.image_plane import ImagePlane
        images = [image for image in sel if isinstance(image, ImagePlane)]
        faces = [f for f in sel if isinstance(f, Face)]
        edges = [e for e in sel if isinstance(e, Edge)]
        groups = [g for g in sel if isinstance(g, Group)]
        if images:
            if faces or edges or groups:
                self.viewport.flash_status(tr(
                    "Group photos separately from model geometry"), 4000)
                return
            self._execute_make(MakeImageGroupCommand(images))
            self.viewport.update()
            return
        if len(groups) == 1 and not (faces or edges):
            # One group (or component) alone: wrapping it in a container of
            # itself is a Russian doll with nothing inside (@pacaeiro,
            # issue #35: «a group inside of a group that is equal to
            # itself… shouldn't be possible»). Grouping needs a second
            # thing — another group, or loose geometry.
            self.viewport.flash_status(tr(
                "That is already a group — select something else with it "
                "to group them together"), 4000)
            return
        if groups:
            # A group can hold groups now (2026-09-11): the container adopts
            # them and the loose part of the selection becomes its own mesh,
            # the classic behaviour. What used to happen here was a dialog offering
            # to merge or explode, because opening a container baked it.
            from core.history import MakeNestedGroupCommand
            self._execute_make(
                MakeNestedGroupCommand(faces, edges, groups))
            self.viewport.flash_status(tr(
                "Grouped {n} group(s){extra} — double-click to go inside",
                n=len(groups),
                extra=(tr(" and the loose geometry") if (faces or edges)
                       else "")), 4000)
            self.viewport.update()
            return
        if not (faces or edges):
            self.viewport.flash_status(tr(
                "Select the geometry to group first"), 4000)
            return
        self._execute_make(MakeGroupCommand(faces, edges))
        self.viewport.update()

    @_repeatable("Make Component")
    def _on_make_component(self) -> None:
        """Make Component (G): the selection becomes a shared
        DEFINITION placed as an instance — every copy shares it."""
        if not self._can_make_here():
            return
        sel = self.viewport.scene.selection
        from core.image_plane import ImagePlane
        images = [image for image in sel if isinstance(image, ImagePlane)]
        faces = [f for f in sel if isinstance(f, Face)]
        edges = [e for e in sel if isinstance(e, Edge)]
        groups = [g for g in sel if isinstance(g, Group)
                  and not getattr(g, "billboard", False)]
        # The first «Component #n» no object wears yet: counting the copies
        # at the top skipped numbers and could hand out a name in use
        # (#620, @ibsgroupdubai-netizen).
        from core.kept_components import names_in_use
        taken = names_in_use(self.viewport.scene)
        count = 1
        while tr("Component #{n}", n=count) in taken:
            count += 1
        if images:
            if faces or edges or groups:
                self.viewport.flash_status(tr(
                    "Make a component from photos separately from model "
                    "geometry"), 4000)
                return
            suggested = (images[0].name or Path(images[0].path).stem
                         if len(images) == 1 else
                         tr("Component #{n}", n=count))
            name, ok = _prompts.get_text(
                self, tr("Make Component"), tr("Component name:"),
                text=suggested or tr("Component #{n}", n=count))
            if not ok:
                return
            self._execute_make(MakeImageGroupCommand(
                images, component=True,
                name=name.strip() or tr("Component #{n}", n=count)))
            self.viewport.update()
            self.statusBar().showMessage(tr(
                "Component created — copies will share its definition"), 4000)
            return
        if len(groups) > 1 or (groups and (faces or edges)):
            # Several groups, or groups and loose geometry: ONE component
            # holding them, each still a group inside (Marco, 24-09, with
            # issue #90) — it used to make one component per group, or
            # refuse outright when loose geometry came along.
            from core.history import MakeComponentOfCommand
            name, ok = _prompts.get_text(
                self, tr("Make Component"), tr("Component name:"),
                text=tr("Component #{n}", n=count))
            if not ok:
                return
            self._execute_make(MakeComponentOfCommand(
                faces, edges, groups,
                name=name.strip() or tr("Component #{n}", n=count)))
            self.viewport.update()
            self.statusBar().showMessage(tr(
                "Component created — copies will share its definition"), 4000)
            return
        if groups:
            # One group converts in place — its mesh becomes the shared
            # definition, free (no geometry copied); a group of groups just
            # becomes what it holds a matrix for. The old answer was
            # "explode it first", which fed 230k faces through the loose
            # mesh for minutes (piscina report).
            g = groups[0]
            if g.is_component():
                self.viewport.flash_status(tr("It is a component already"))
                return
            from core.history import GroupToComponentCommand
            name, ok = _prompts.get_text(
                self, tr("Make Component"), tr("Component name:"),
                text=g.name or tr("Component"))
            if not ok:
                return
            self._execute_make(
                GroupToComponentCommand(g, name.strip() or None))
            self.viewport.update()
            self.statusBar().showMessage(tr(
                "Component created — copies will share its definition"), 4000)
            return
        if not faces and not edges:
            self.viewport.flash_status(
                tr("Select the geometry for the component first"))
            return
        name, ok = _prompts.get_text(
            self, tr("Make Component"), tr("Component name:"),
            text=tr("Component #{n}", n=count))
        if not ok:
            return
        self._execute_make(MakeGroupCommand(
            faces, edges, component=True,
            name=name.strip() or tr("Component #{n}", n=count)))
        self.viewport.update()
        self.statusBar().showMessage(tr(
            "Component created — copies will share its definition"), 4000)

    @_repeatable("Make Unique")
    def _on_make_unique(self) -> None:
        from core.history import MakeUniqueCommand
        for g in [g for g in self.viewport.scene.selection
                  if isinstance(g, Group) and g.is_component()]:
            self.viewport.history.execute(MakeUniqueCommand(g, rename=True))
        self.viewport.update()

    def set_cut_opening(self, on: bool) -> None:
        """Mark (or unmark) the selected groups and components, and every
        copy of each component, «Cut Opening» (#1272) — the holes open or
        close in the same undo step."""
        from core.openings import SetCutOpeningCommand, cutting_targets, made
        scene = self.viewport.scene
        targets = cutting_targets(scene, scene.selection)
        if not targets:
            return
        history = self.viewport.history
        history.execute(SetCutOpeningCommand(targets, on))
        if history.last_error:
            self.viewport.flash_status(
                tr("Operation failed and was undone: {err}",
                   err=history.last_error), 8000)
        elif on:
            cut = sum(1 for g in targets
                      if (made(g) or {}).get("a"))
            if cut:
                self.viewport.flash_status(
                    tr("Opening cut: it moves with the component"), 4000)
            else:
                self.viewport.flash_status(tr(
                    "No face under it to cut: place it on a wall, with its "
                    "blue axis coming out of the face"), 6000)
        self.viewport.update()

    def set_cut_plane(self, side) -> None:
        """Choose which side of the selected windows and doors (and of every
        copy) is flush with the wall: the hole is cut from that side, into
        the wall. ``side`` None goes back to the base plane; "flip" reverses
        the one each has."""
        from core.openings import (SetCutPlaneCommand, cutting_targets,
                                   flipped_side, made)
        scene = self.viewport.scene
        targets = cutting_targets(scene, scene.selection)
        if not targets:
            return
        history = self.viewport.history
        if side == "flip":
            side = flipped_side(targets[0])
        self._apply_cut_side(targets, side)

    def _apply_cut_side(self, targets, side) -> None:
        from core.openings import SetCutPlaneCommand, made
        history = self.viewport.history
        history.execute(SetCutPlaneCommand(targets, side))
        if history.last_error:
            self.viewport.flash_status(
                tr("Operation failed and was undone: {err}",
                   err=history.last_error), 8000)
        elif not any((made(g) or {}).get("a") for g in targets):
            self.viewport.flash_status(tr(
                "No face under it to cut: that side has to be flush with "
                "the wall's face"), 6000)
        self.viewport.update()

    def _fill_cut_menu(self, menu, targets) -> None:
        """The way a window or a door cuts, in ``menu``: the axis it cuts
        along and its direction, how deep, and how the hole is outlined.
        The right-click menu and the Components toolbar share it."""
        from core.openings import axis_of
        plane_menu = menu.addMenu(tr("Cut Plane"))
        chosen = {axis_of(g) for g in targets}
        for key, label in (("x", tr("X (red axis)")),
                           ("y", tr("Y (green axis)")),
                           ("z", tr("Z (blue axis)"))):
            item = plane_menu.addAction(label)
            item.setCheckable(True)
            item.setChecked(chosen == {key})
            item.triggered.connect(
                lambda _c=False, k=key: self.set_cut_axis(k))
        plane_menu.addSeparator()
        plane_menu.addAction(
            tr("Flip Cut Direction"),
            lambda: self.set_cut_plane("flip"))
        depth_act = menu.addAction(tr("Cut Depth…"))
        depth_act.setToolTip(tr(
            "How deep the hole goes; empty cuts through the wall"))
        depth_act.triggered.connect(
            lambda _c=False: self.set_cut_depth())
        from core.openings import outline_mode
        outline_menu = menu.addMenu(tr("Cut Outline"))
        modes = {outline_mode(g) for g in targets}
        for key, label in (
                ("auto", tr("Automatic (what lies on the plane)")),
                ("box", tr("Box (the rectangle it covers)"))):
            item = outline_menu.addAction(label)
            item.setCheckable(True)
            item.setChecked(modes == {key})
            item.triggered.connect(
                lambda _c=False, k=key: self.set_cut_outline(k))

    def set_cut_axis(self, axis: str) -> None:
        """Cut the selected windows and doors (and every copy) along the X,
        Y or Z axis of the component, keeping the way it runs."""
        from core.openings import cutting_targets, side_for_axis
        targets = cutting_targets(self.viewport.scene,
                                  self.viewport.scene.selection)
        if targets:
            self._apply_cut_side(targets, side_for_axis(targets[0], axis))

    def set_cut_depth(self) -> None:
        """Ask how deep the hole of the selected windows and doors (and of
        every copy) goes; an empty answer goes back to cutting through the
        wall."""
        from PySide6.QtWidgets import QInputDialog
        from core import units
        from core.openings import (SetCutDepthCommand, cutting_targets,
                                   depth_of, made)
        scene = self.viewport.scene
        targets = cutting_targets(scene, scene.selection)
        if not targets:
            return
        now = depth_of(targets[0])
        text, ok = QInputDialog.getText(
            self, tr("Cut Depth"),
            tr("Depth of the hole (empty / 0 = through the wall):"),
            text=("" if now is None else units.format_length(
                now, units.model_unit(), units.model_precision())))
        if not ok:
            return
        depth = None
        if text.strip():
            depth = units.parse_length_field(text.strip())
            if depth is None or depth < 0:
                self.viewport.flash_status(tr("Not a length"), 4000)
                return
            depth = depth or None            # 0 is the same as empty: all the wall
        history = self.viewport.history
        history.execute(SetCutDepthCommand(targets, depth))
        if history.last_error:
            self.viewport.flash_status(
                tr("Operation failed and was undone: {err}",
                   err=history.last_error), 8000)
        self.viewport.update()

    def set_cut_outline(self, mode: str) -> None:
        """Choose how the hole of the selected windows and doors (and of
        every copy) is outlined: what lies on the cut plane ("auto") or the
        rectangle the component covers ("box")."""
        from core.openings import SetCutOutlineCommand, cutting_targets, made
        scene = self.viewport.scene
        targets = cutting_targets(scene, scene.selection)
        if not targets:
            return
        history = self.viewport.history
        history.execute(SetCutOutlineCommand(targets, mode))
        if history.last_error:
            self.viewport.flash_status(
                tr("Operation failed and was undone: {err}",
                   err=history.last_error), 8000)
        elif not any((made(g) or {}).get("a") for g in targets):
            self.viewport.flash_status(tr(
                "No face under it to cut: place it on a wall, with the cut "
                "plane flush with the wall's face"), 6000)
        self.viewport.update()

    def set_terrain_grid(self, groups, on: bool) -> None:
        """Show (or hide) the grid of the terrains ``groups``, one undo
        step (right-click ▸ Show Grid)."""
        from core.terrain_mesh import SetTerrainGridCommand
        groups = list(groups)
        if not groups:
            return
        self.viewport.history.execute(SetTerrainGridCommand(groups, on))
        self.viewport.update()

    def set_face_camera(self, on: bool) -> None:
        """«Always Face Camera» (#1648) on or off for the selected
        components and every copy of each, in one undoable step. An open
        edit of one of them is left first: inside it the geometry is
        edited where it stands, not turned."""
        from core.history import FaceCameraCommand, face_camera_targets
        from core import outliner
        scene = self.viewport.scene
        targets, possible = face_camera_targets(scene, scene.selection)
        if not targets or not possible:
            return
        if any(g is scene.edit_group or g in outliner.open_path(scene)
               for g in targets):
            self.viewport.end_group_edit()
        self.viewport.history.execute(FaceCameraCommand(targets, on))
        self.viewport.update()

    def _on_scale_dialog(self, group) -> None:
        tool = self._tools["scale_manager"]
        tool.target = group
        self._activate_tool("scale_manager")

    def _replacement_choices(self, sel) -> list:
        """``[(label, instance)]``: one row per component definition in the
        model that the selection could be swapped for — one instance stands
        for its definition. The selected components' own definitions are
        left out, and so are the face-me cutouts, as the tray does."""
        own = {id(g.mesh) for g in sel
               if isinstance(g, Group) and g.is_component()}
        scene = self.viewport.scene
        pool = list(scene.groups)
        ctx = scene.edit_group
        if ctx is not None:
            pool += [c for c in (ctx.children or ()) if c not in pool]
        by_proto: dict = {}
        for g in pool:
            if (not isinstance(g, Group) or not g.is_component()
                    or getattr(g, "billboard", False) or id(g.mesh) in own):
                continue
            by_proto.setdefault(id(g.mesh), []).append(g)
        # Definitions kept in the file count even with no copy placed:
        # (definition, copies) per prototype.
        rows = [(gs[0], len(gs)) for gs in by_proto.values()]
        rows += [(t, 0) for t in scene.kept_components
                 if id(t.mesh) not in by_proto and id(t.mesh) not in own]
        rows.sort(key=lambda r: ((r[0].name or "").lower(), -r[1]))
        out = []
        seen: set = set()
        for definition, n in rows:
            name = definition.name or tr("Component")
            label = f"{name}  ({n}×)"
            k = 2
            while label in seen:                # two definitions, one name
                label = f"{name} [{k}]  ({n}×)"
                k += 1
            seen.add(label)
            out.append((label, definition))
        return out

    def _on_replace_component(self) -> None:
        """Replace Component…: the selected component instances take
        another definition from the model, each keeping its place, turn and
        scale. Select ▸ All Instances first to swap every copy."""
        from PySide6.QtWidgets import QInputDialog
        sel = list(self.viewport.scene.selection)
        targets = [g for g in sel if isinstance(g, Group) and g.is_component()]
        if not targets:
            self.viewport.flash_status(tr("Select a component first"))
            return
        choices = self._replacement_choices(sel)
        if not choices:
            self.viewport.flash_status(tr(
                "There is no other component in the model to replace it with"))
            return
        labels = [lb for lb, _g in choices]
        label, ok = QInputDialog.getItem(
            self, tr("Replace Component"),
            tr("Replace {n} selected instances with:", n=len(targets)),
            labels, 0, False)
        if not ok or label not in labels:
            return
        self.replace_selection_with(choices[labels.index(label)][1])

    # ---- Reload a component from its file -----------------------------
    def reload_source(self, definition):
        """The .igz ``definition``'s component would be reloaded from, or
        ``None`` (see :func:`core.insert.source_file`)."""
        from core.insert import source_file
        return source_file(definition, self._current_path)

    def reload_component(self, definition, path=None) -> int:
        """Reload: read ``definition``'s file again and give every copy
        of the component the new definition, each staying where it is, as
        one undo step. ``path`` reads that file instead, and the copies
        remember it (Reload From…). With no file found, the file dialog
        opens. Returns how many copies changed."""
        from core.history import ReloadComponentCommand
        from core.insert import (load_definition, placements_of,
                                 source_name, source_path)
        title = tr("Reload Component")
        if path is None:
            path = self.reload_source(definition)
            if path is None:
                name = source_name(definition)
                if name:
                    self.statusBar().showMessage(tr(
                        "{name} was not found — choose its file",
                        name=name), 6000)
                return self.reload_component_from(definition)
        path = Path(path)
        if (self._current_path is not None and path.exists()
                and path.resolve() == Path(self._current_path).resolve()):
            QMessageBox.warning(self, title,
                                tr("That is the document you are editing."))
            return 0
        scene = self.viewport.scene
        try:
            source = load_definition(scene, path)
        except Exception as exc:  # noqa: BLE001 - any unreadable file
            QMessageBox.warning(self, title,
                                tr("Could not read {p}: {e}", p=path, e=exc))
            return 0
        if source is None:
            QMessageBox.warning(self, title, tr(
                "“{name}” has no geometry.", name=path.name))
            return 0
        self.viewport.end_group_edit()
        cmd = ReloadComponentCommand(placements_of(scene, definition.mesh),
                                     source, source_path(path))
        if not cmd.targets:
            return 0
        self.viewport.history.execute(cmd)
        self.viewport.notify_scene_changed()
        self.viewport.update()
        from core.group import definition_name
        self.statusBar().showMessage(tr(
            "{name} reloaded from {file} ({n} copies)",
            name=definition_name(cmd.targets[0]) or path.stem,
            file=path.name, n=len(cmd.targets)), 6000)
        return len(cmd.targets)

    def reload_component_from(self, definition) -> int:
        """Reload From…: choose the .igz to read ``definition``'s
        component from; it becomes the file every copy reloads from."""
        from core import user_library as lib
        found = self.reload_source(definition)
        if found is not None:
            start = found
        else:
            start = lib.last_folder()
            if start is None or not start.is_dir():
                start = lib.folders()[0]
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Reload From"), str(start), IGZ_FILE_FILTER)
        if not path_str:
            return 0
        lib.remember_folder(Path(path_str).parent)
        return self.reload_component(definition, Path(path_str))

    def keep_component(self, definition, keep: bool = True) -> None:
        """Keep in File on or off for ``definition``'s component (an
        instance or a kept template), undoable."""
        from core.history import KeepComponentCommand
        self.viewport.history.execute(KeepComponentCommand(definition, keep))
        self.viewport.notify_scene_changed()
        if keep:
            text = tr("{name} is kept in the file, even with no copy placed",
                      name=definition.name)
        else:
            text = tr("{name} is no longer kept in the file",
                      name=definition.name)
        self.statusBar().showMessage(text, 4000)

    def replace_selection_with(self, source) -> int:
        """Swap the selected component instances for ``source``'s
        definition, as one undo step; how many changed. The menu's dialog
        and the tray's «In model» list both land here."""
        from core.history import (CompoundCommand, KeepComponentCommand,
                                  ReplaceComponentCommand)
        from core.kept_components import orphaned_by
        cmd = ReplaceComponentCommand(
            [g for g in self.viewport.scene.selection
             if isinstance(g, Group)], source)
        if not cmd.targets:
            return 0
        # Swapping every copy away would drop a definition from the file
        # for good: say which, and offer to keep it — in the same undo step.
        orphans = orphaned_by(self.viewport.scene, cmd.targets)
        steps = [cmd]
        if orphans:
            keep = self._ask_keep_orphans(orphans)
            if keep is None:
                return 0
            if keep:
                steps = [KeepComponentCommand(g) for g in orphans] + [cmd]
        self.viewport.history.execute(
            steps[0] if len(steps) == 1 else CompoundCommand(steps))
        self.viewport.notify_scene_changed()
        self.viewport.update()
        self.statusBar().showMessage(tr(
            "{n} instances replaced with {name}", n=len(cmd.targets),
            name=source.name), 4000)
        return len(cmd.targets)

    def _ask_keep_orphans(self, orphans):
        """True = keep them in the file, False = let them go, None =
        cancel the replacement."""
        names = ", ".join(sorted({g.name or tr("Component") for g in orphans}))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("Replace Component"))
        box.setText(tr("No copy of {names} will be left in the model.",
                       names=names))
        box.setInformativeText(tr(
            "Keep it in the file, to place it or swap back to it later?"))
        keep = box.addButton(tr("Keep in File"), QMessageBox.AcceptRole)
        drop = box.addButton(tr("Let It Go"), QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() is keep:
            return True
        if box.clickedButton() is drop:
            return False
        return None

    def keep_selected_components(self, keep: bool = True) -> None:
        """Keep in File, on or off, for every component definition the
        selection uses — one undo step."""
        from core.history import CompoundCommand, KeepComponentCommand
        seen: set = set()
        cmds = []
        for g in self.viewport.scene.selection:
            if (isinstance(g, Group) and g.is_component()
                    and id(g.mesh) not in seen):
                seen.add(id(g.mesh))
                cmds.append(KeepComponentCommand(g, keep))
        if not cmds:
            return
        self.viewport.history.execute(
            cmds[0] if len(cmds) == 1 else CompoundCommand(cmds))
        self.viewport.notify_scene_changed()
        if keep:
            text = tr("{n} components kept in the file", n=len(cmds))
        else:
            text = tr("{n} components no longer kept in the file",
                      n=len(cmds))
        self.statusBar().showMessage(text, 4000)

    def rename_component(self, definition) -> None:
        """Rename a component definition: every copy, placed or nested,
        and the kept template take the new name, as one undo step — but a
        copy named on its own keeps its name (#199)."""
        from core.group import definition_name
        current = definition_name(definition)
        name, ok = _prompts.get_text(
            self, tr("Rename Component"), tr("Component name:"),
            text=current)
        if ok:
            self.rename_definition(definition, name)

    def rename_definition(self, definition, name: str) -> bool:
        """Give ``definition``'s component the name ``name`` (the Rename
        prompt and Entity Info's Definition field); False when nothing
        changed."""
        from core.group import definition_name
        from core.history import RenameDefinitionCommand
        from core.kept_components import copies_of, kept_template
        name = (name or "").strip()
        if not name or name == definition_name(definition):
            return False
        scene = self.viewport.scene
        targets = copies_of(scene, definition.mesh)
        kept = kept_template(scene, definition.mesh)
        if kept is not None and kept not in targets:
            targets.append(kept)
        if definition not in targets:
            targets.append(definition)
        self.viewport.history.execute(RenameDefinitionCommand(targets, name))
        self.viewport.notify_scene_changed()
        return True

    def _on_components_from_file(self) -> None:
        start = (str(self._current_path.parent)
                 if getattr(self, "_current_path", None) else "")
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Components from File"), start,
            tr("IngeTrazo document (*.igz)"))
        if not path:
            return
        try:
            n = self.import_kept_components(path)
        except Exception as exc:  # noqa: BLE001 - any unreadable file
            QMessageBox.warning(self, tr("Components from File"),
                                tr("Could not read {p}: {e}", p=path, e=exc))
            return
        if n:
            text = tr("{n} components added to the list, ready to place",
                      n=n)
        else:
            text = tr("That file holds no components")
        self.statusBar().showMessage(text, 5000)

    def import_kept_components(self, path) -> int:
        """Bring every component definition of another document into this
        one as KEPT components — in the list, none placed: a library to
        draw from. Its materials and layers come along by name, as Insert
        does. Returns how many; nothing changes for a file without one."""
        from core.history import AddKeptComponentsCommand
        from core.insert import ensure_layers, merge_materials, source_path
        from core.kept_components import definitions_of
        from core.scene import Scene as _Scene
        from formats import igz as _igz
        temp = _Scene()
        _igz.load_into(temp, Path(path))       # raises before anything moves
        templates = definitions_of(temp)
        if not templates:
            return 0
        scene = self.viewport.scene
        for t in templates:
            merge_materials(getattr(temp, "materials", {}) or {},
                            scene.materials, t)
            ensure_layers(scene, t)
            # Loaded from an external file: a model resize keeps its size,
            # and Reload reads it again.
            t.source = source_path(path)
        self.viewport.history.execute(AddKeptComponentsCommand(templates))
        self.viewport.notify_scene_changed()
        return len(templates)

    @_repeatable("Merge Groups")
    def _on_merge_groups(self) -> None:
        from core.history import MergeGroupsCommand
        groups = [e for e in self.viewport.scene.selection
                  if isinstance(e, Group)]
        if len(groups) < 2:
            return
        self.viewport.end_group_edit()
        self.viewport.history.execute(MergeGroupsCommand(groups))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("{n} groups merged into one", n=len(groups)), 3000)

    def _on_change_axes(self, group) -> None:
        """Right-click ▸ Change Axes: three clicks give the group or
        component new local axes (tools/change_axes.py)."""
        tool = self._tools["change_axes"]
        tool.target = group
        self._activate_tool("change_axes")
        self.viewport.flash_status(tr("Click the new origin"), 4000)

    def _fill_intersect_menu(self, menu) -> None:
        from core.intersect import WITH_CONTEXT, WITH_MODEL, WITH_SELECTION
        for mode, label, tip in (
                (WITH_MODEL, tr("With Model"),
                 tr("Add edges wherever the selected faces cross the rest "
                    "of the model, groups included.")),
                (WITH_SELECTION, tr("With Selection"),
                 tr("Add edges where the selected faces cross one "
                    "another.")),
                (WITH_CONTEXT, tr("With Context"),
                 tr("Add edges where the selected faces cross the rest of "
                    "the group being edited, or of the model."))):
            act = menu.addAction(
                label, lambda m=mode: self._on_intersect_faces(m))
            act.setStatusTip(tip)

    @_repeatable("Intersect Faces")
    def _on_intersect_faces(self, mode: str) -> None:
        """Intersect Faces: edges wherever the selection's faces
        cross the others (core/intersect.py), added to the context being
        edited — they split its faces there — in one undo step."""
        from core.edits import build_add_edges
        from core.intersect import segments_for
        scene = self.viewport.scene
        if not scene.selection:
            self.viewport.flash_status(tr("Select faces or groups first"))
            return
        # A crossing shorter than the weld tolerance is a point: its two
        # ends weld into one vertex, and that degenerate edge refused the
        # whole step -- a sphere through a cube left nothing while the
        # status said «178 intersection edges added» (tutorial hunt 2, A12).
        segs = [(a, b) for a, b in segments_for(scene, mode)
                if (b - a).length() >= _WELD_LENGTH]
        if not segs:
            self.viewport.flash_status(tr("No faces cross the selection"))
            return
        history = self.viewport.history
        history.execute(build_add_edges(scene, segs, detect_faces=True))
        if history.last_error:
            QMessageBox.warning(self, tr("Intersect Faces failed"),
                                history.last_error)
            return
        self.viewport.flash_status(
            tr("{n} intersection edges added", n=len(segs)), 3000)

    @_repeatable("Split into Pieces")
    def _on_split_into_pieces(self) -> None:
        """Regroup the selected group's contents by physical piece — the
        solids that do not touch (see :mod:`core.pieces`). The group stays
        one object; Explode afterwards gives each piece on its own."""
        from PySide6.QtWidgets import QApplication
        from core.history import SplitIntoPiecesCommand
        from core.pieces import split_into_pieces
        scene = self.viewport.scene
        if scene.edit_group is not None:
            self.viewport.flash_status(tr(
                "Leave the group first (Esc) to split it into pieces"))
            return
        groups = [g for g in scene.selection if isinstance(g, Group)
                  and not getattr(g, "billboard", False)]
        if len(groups) != 1:
            self.viewport.flash_status(tr(
                "Select one group or component to split into pieces"))
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            pieces = split_into_pieces(groups[0])
        finally:
            QApplication.restoreOverrideCursor()
        if not pieces:
            self.viewport.flash_status(tr(
                "Nothing to split: it is already in its pieces"))
            return
        self.viewport.history.execute(
            SplitIntoPiecesCommand(groups[0], pieces))
        self.viewport.flash_status(tr(
            "Split into {n} pieces — Explode Group sets them free",
            n=len(pieces)), 5000)
        self.viewport.update()

    @_repeatable("Explode Group")
    def _on_explode_group(self) -> None:
        # Inside an open group what comes out stays in it, one level up
        # from where it was — not out at the model (as Make Group).
        if not self._can_make_here():
            return
        groups = [g for g in self.viewport.scene.selection if isinstance(g, Group)]
        if len(groups) == 1:
            self._execute_make(ExplodeGroupCommand(groups[0]))
        elif groups:
            # Several at once: one step, one snapshot (400 boxes went from
            # 5 s to a fraction), each group exploded as on its own.
            self._execute_make(ExplodeGroupsCommand(groups))
        if groups:
            self.viewport.update()
        elif any(type(e).__name__ == "ImagePlane"
                 for e in self.viewport.scene.selection):
            # The same command on a selected image explodes the image (#687).
            self._on_explode_image()

    def _on_simplify_mesh(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        from core.history import SimplifyMeshCommand

        scene = self.viewport.scene
        if not scene.mesh.faces:
            if scene.groups:
                self.viewport.flash_status(tr(
                    "Explode the imported group first, then simplify the mesh"))
            else:
                self.viewport.flash_status(tr("There is no mesh to simplify"))
            return

        angle, ok = QInputDialog.getDouble(
            self, tr("Simplify Mesh"),
            tr("Maximum facet angle in degrees "
               "(0 = coplanar only; higher values may change rounded geometry):"),
            1.0, 0.0, 5.0, 2)
        if not ok:
            return

        history = self.viewport.history
        command = SimplifyMeshCommand(angle)
        if not history.execute(command):
            if history.last_error:
                QMessageBox.warning(self, tr("Simplify Mesh failed"),
                                    history.last_error)
            elif history.last_rejected:
                self.viewport.flash_status(history.last_rejected)
            return
        removed = getattr(command, "faces_removed", 0)
        if removed:
            self.viewport.flash_status(
                tr("Simplified mesh: removed {count} faces", count=removed),
                5000)
        else:
            self.viewport.flash_status(tr("No faces could be simplified"))
        self.viewport.update()

    @_repeatable("Convert Path to Geometry")
    def _on_convert_geopath(self) -> None:
        """Bake selected georef paths into real mesh geometry (Track G bridge).

        The trace crosses from the georef subsystem into the modelling engine
        *on demand*: each segment becomes a welded edge (a closed path auto-faces,
        so a traced footprint is ready to push/pull into a building), and the
        GeoPath is consumed. One undoable step.
        """
        from georef.geopath import GeoPath
        from core.edits import build_add_edges
        from core.history import CompoundCommand, DeleteGeoPathsCommand

        scene = self.viewport.scene
        paths = [p for p in scene.selection if isinstance(p, GeoPath)]
        if not paths:
            self.statusBar().showMessage(
                tr("Select a path to convert to geometry."), 3000)
            return
        cmds = []
        for path in paths:
            segs = [(a, b) for a, b in path.segments()]
            if segs:
                cmds.append(build_add_edges(scene, segs, detect_faces=True))
        cmds.append(DeleteGeoPathsCommand(paths))
        cmd = cmds[0] if len(cmds) == 1 else CompoundCommand(cmds)
        self.viewport.history.execute(cmd)
        self.viewport.update()

    # ---- Sections (section planes) -----------------------------------------
    def _set_section_visibility(self, attr: str, on: bool) -> None:
        from core.modeling_style import set_modeling_visibility
        set_modeling_visibility(self.viewport.scene, attr, on)
        self.viewport.update()
        panel = getattr(self, "styles_panel", None)
        if panel is not None:
            panel.refresh()
        browser = getattr(self, "project_browser", None)
        if browser is not None:
            browser.outliner.on_scene_changed()

    def _picked_box(self):
        """The section box the menus act on: the one selected, else the one
        that cuts, else the last made — or ``None``."""
        from core.section import SectionBox
        scene = self.viewport.scene
        picked = [e for e in scene.selection if isinstance(e, SectionBox)]
        if picked:
            return picked[-1]
        return scene.active_section_box() or (
            scene.section_boxes[-1] if scene.section_boxes else None)

    def _on_toggle_section_box(self, on: bool) -> None:
        """Camera ▸ Section Box: a box cuts or none does, one undo step.
        On, the box selected (or the last one) cuts. It is a switch, as its
        label says, and makes no box: with none, it springs back off and the
        status bar points to the Section Box tool. A box made here, round the
        whole model and named as the one just removed, read as the removed
        box coming back (#1552)."""
        scene = self.viewport.scene
        if not on:
            self._show_whole_model()
            return
        box = self._picked_box()
        if box is None:
            self._sync_section_box_actions()       # back off, no signal
            self.viewport.flash_status(
                tr("No section box: place one with the Section Box tool"),
                4000)
            return
        if not box.active:
            self._set_section_box(box, active=True)
        if not getattr(scene, "show_section_cuts", True):
            self._set_section_visibility("show_section_cuts", True)
            self._sync_section_menu()
        self._sync_section_box_actions()
        self.viewport.update()

    def _show_whole_model(self) -> None:
        """No section box cuts: the model whole, as if there were none. The
        boxes stay, to turn on again. One undo step; the Section Box tool
        puts itself away, with nothing left to drag."""
        active = self.viewport.scene.active_section_box()
        if self.viewport.active_tool is self._tools.get("section_box"):
            self._activate_tool("select")
        if active is not None:
            self._set_section_box(active, active=False)
        self._sync_section_box_actions()
        self.viewport.update()

    def _on_toggle_section_box_frame(self, on: bool) -> None:
        """Show or hide the frame of the box that cuts, one undo step; the
        cut stays. Hidden while the Section Box tool is out, the tool puts
        itself away: there would be nothing to see to drag. Shown while
        View ▸ Section Planes hides every frame, that comes back on too."""
        scene = self.viewport.scene
        box = scene.active_section_box()
        if box is None:
            self._sync_section_box_actions()       # back off, no signal
            return
        if not on and self.viewport.active_tool is self._tools.get(
                "section_box"):
            self._activate_tool("select")
        self._set_section_box(box, hidden=not on)
        if on and not getattr(scene, "show_section_planes", True):
            self._set_section_visibility("show_section_planes", True)
            self._sync_section_menu()
        self._sync_section_box_actions()
        self.viewport.update()

    def _on_toggle_show_all_section_boxes(self, on: bool) -> None:
        """Every section box drawn — the ones that do not cut in grey, to
        pick one — or only the one that cuts. A way of looking, not a change
        to the model: no undo step, nothing saved."""
        self.viewport.show_all_section_boxes = bool(on)
        if on and not getattr(self.viewport.scene, "show_section_planes",
                              True):
            self._set_section_visibility("show_section_planes", True)
            self._sync_section_menu()
        self.viewport.update()

    def _on_remove_section_box(self, box=None) -> None:
        """Take a section box away: ``box``, else the one the menus act on
        (selected, cutting, last)."""
        from core.history import section_boxes_removed
        box = box or self._picked_box()
        if box is None:
            return
        tool = self.viewport.active_tool
        if tool is self._tools.get("section_box") and box.active:
            self._activate_tool("select")      # nothing left to drag
        self.viewport.history.execute(
            section_boxes_removed(self.viewport.scene, [box]))
        self._sync_section_box_actions()
        self.viewport.update()

    def _section_box_menu(self, menu, box) -> None:
        """The section box's right-click entries in the model: the same
        list as its row in the Browser."""
        browser = getattr(self, "project_browser", None)
        panel = getattr(browser, "outliner", None)
        if panel is not None:
            panel.section_box_menu(menu, box)

    def _set_section_box(self, box, **changes) -> None:
        """Change ``box``'s ``active`` / ``hidden`` — one undo step (a box
        set to cut takes the cut off the others)."""
        from core.history import section_box_changed
        changed = box.copy()
        for key, value in changes.items():
            setattr(changed, key, bool(value))
        if changed.same_as(box):
            return
        if changed.hidden:
            self.viewport.scene.selection.discard(box)
        self.viewport.history.execute(
            section_box_changed(self.viewport.scene, box, changed))
        self._sync_section_box_actions()
        self.viewport.update()

    def _sync_section_box_actions(self) -> None:
        """Camera ▸ Section Box ticked while a box cuts; Remove only with
        a box to remove. Read when the menus open: undo, scenes and files
        change the boxes behind them."""
        scene = self.viewport.scene
        act = getattr(self, "_act_section_box", None)
        if act is not None:
            act.blockSignals(True)
            act.setChecked(scene.active_section_box() is not None)
            act.blockSignals(False)
        every = getattr(self, "_act_show_all_section_boxes", None)
        if every is not None:
            every.blockSignals(True)
            every.setChecked(bool(getattr(self.viewport,
                                          "show_all_section_boxes", False)))
            every.blockSignals(False)
        frame = getattr(self, "_act_section_box_frame", None)
        if frame is not None:
            cutting = scene.active_section_box()
            frame.setEnabled(cutting is not None)
            frame.blockSignals(True)
            frame.setChecked(
                cutting is not None and not cutting.hidden
                and getattr(scene, "show_section_planes", True))
            frame.blockSignals(False)
        rem = getattr(self, "_act_remove_section_box", None)
        if rem is not None:
            rem.setEnabled(bool(scene.section_boxes))

    def _sync_section_menu(self) -> None:
        self._sync_section_box_actions()
        scene = self.viewport.scene
        for act, value in (
                (self._act_show_splanes,
                 getattr(scene, "show_section_planes", True)),
                (self._act_show_scuts,
                 getattr(scene, "show_section_cuts", True)),
                (getattr(self, "_act_hidden_objects", None),
                 getattr(scene, "show_hidden_objects", False)),
                (getattr(self, "_act_hidden_geometry", None),
                 getattr(scene, "show_hidden_geometry", False)),
                (getattr(self, "_act_show_axes", None),
                 getattr(scene, "show_axes", True))):
            if act is None:
                continue
            act.blockSignals(True)
            act.setChecked(value)
            act.blockSignals(False)
        self._sync_grid_actions()
        self._sync_styles_hidden_geometry()

    # ---- The drawing grid (#780) --------------------------------------------
    def _sync_grid_actions(self) -> None:
        """Grid and Snap to Grid show the active document's grid; Snap reads
        on only while the grid is shown, as it only acts then."""
        from core.grid import grid_of
        grid = grid_of(self.viewport.scene)
        for act, value in ((getattr(self, "_act_grid_show", None),
                            grid["visible"]),
                           (getattr(self, "_act_grid_snap", None),
                            grid["visible"] and grid["snap"])):
            if act is None:
                continue
            act.blockSignals(True)
            act.setChecked(value)
            act.blockSignals(False)

    def _set_grid(self, **changes) -> None:
        from core.grid import set_grid
        set_grid(self.viewport.scene, **changes)
        self._sync_grid_actions()
        for vp in self.all_viewports():
            vp.update()

    def _set_grid_snap(self, on: bool) -> None:
        """Snap to Grid on shows the grid too: a snap to lines nobody can
        see would only move points for no visible reason."""
        if on:
            self._set_grid(snap=True, visible=True)
        else:
            self._set_grid(snap=False)

    def _edit_grid_settings(self) -> None:
        """Camera ▸ Grid Settings…: a change of spacing, major lines or
        colour is the document's (it asks to be saved); showing the grid
        and its snap are view switches, like the axes."""
        from PySide6.QtWidgets import QDialog
        from core.grid import grid_of
        from views.grid_dialog import GridDialog
        scene = self.viewport.scene
        before = grid_of(scene)
        dlg = GridDialog(before, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        after = dlg.settings()
        if after["snap"]:
            after["visible"] = True
        self._set_grid(**after)
        now = grid_of(scene)
        if (any(now[k] != before[k] for k in ("spacing", "major", "color"))
                and scene.version == self._saved_version):
            self._saved_version = -1
            self._update_title()

    def _sync_styles_hidden_geometry(self) -> None:
        """The Styles panel's Hidden Geometry box follows the scene flag
        (#831); guarded, the menu builds before the docks."""
        panel = getattr(self, "styles_panel", None)
        sync = getattr(panel, "sync_hidden_geometry", None)
        if sync is not None:
            sync()

    def _sync_component_edit_menu(self) -> None:
        """The Component Edit checkmarks and the rest-mode radios follow
        the viewport: Preferences changes the same mode."""
        mode = self.viewport.edit_rest_mode
        if mode != "hide":
            self._rest_shown_mode = mode
        self._act_hide_rest.setChecked(mode == "hide")
        act = self._rest_actions.get(mode)
        if act is not None:
            act.setChecked(True)
        fade = round(self.viewport.edit_rest_fade * 100)
        self._rest_fade_slider.blockSignals(True)
        self._rest_fade_slider.setValue(fade)
        self._rest_fade_slider.setEnabled(mode == "fade")
        self._rest_fade_slider.blockSignals(False)
        self._rest_fade_value.setText(f"{fade} %")
        self._act_hide_similar.setChecked(bool(getattr(
            self.viewport.scene, "hide_similar_components", False)))

    def _on_edit_rest_fade_changed(self, value: int) -> None:
        """Apply the Camera-menu fade slider immediately and persist it."""
        self._rest_fade_value.setText(f"{value} %")
        self.viewport.set_edit_rest_fade(value / 100.0)

    def _on_toggle_hide_rest(self, _checked: bool = False) -> None:
        """Hide Rest of Model (Alt+Q). Reads the viewport, not
        the checkmark, which Preferences may have left stale."""
        mode = self.viewport.edit_rest_mode
        if mode == "hide":
            self.viewport.set_edit_rest_mode(self._rest_shown_mode)
        else:
            self._rest_shown_mode = mode
            self.viewport.set_edit_rest_mode("hide")
        self._sync_component_edit_menu()

    def _on_toggle_hide_similar(self, _checked: bool = False) -> None:
        """Hide Similar Components (Alt+W)."""
        on = not bool(getattr(self.viewport.scene,
                              "hide_similar_components", False))
        self.viewport.set_hide_similar_components(on)
        self._sync_component_edit_menu()

    # ---- Live Booleans toolbar: what acts on a piece or a result ---------
    #: key → (label, status tip): the buttons after the tools.
    _LIVE_ACTIONS = (
        ("live_edit_piece", "Edit Piece",
         "Open the selected live piece, or the one being edited, in X-ray"),
        ("live_take_out", "Take Out of the Live Boolean",
         "The piece comes back as an ordinary object; the rest stays live"),
        ("live_apply", "Apply Live Boolean",
         "Keep the result as plain geometry; its pieces are deleted"),
        ("live_remove", "Remove Live Boolean",
         "The object whole again and every piece back as an ordinary object"),
    )

    def _build_live_actions(self, toolbar) -> None:
        from views.shortcuts import set_tooltip
        toolbar.addSeparator()
        self._live_actions = {}
        handlers = {"live_edit_piece": self._on_live_edit_piece,
                    "live_take_out": self._on_live_take_out,
                    "live_apply": self._on_live_apply,
                    "live_remove": self._on_live_remove}
        for key, label, tip in self._LIVE_ACTIONS:
            act = QAction(tool_icon(key), tr(label), self)
            act.setStatusTip(tr(tip))
            set_tooltip(act, tr(label))
            act.triggered.connect(lambda _=False, fn=handlers[key]: fn())
            act.setEnabled(False)
            toolbar.addAction(act)
            self._icon_actions.append((act, key))
            self._live_actions[key] = act

    def _live_context(self):
        """``(piece, target)`` the Live Booleans buttons act on: a piece
        selected or open for editing (and its object), or an object with
        live pieces selected (piece ``None``, unless it has only one)."""
        from core import live_cut
        from core.group import Group
        scene = self.viewport.scene
        for node in reversed(getattr(scene, "_edit_stack", ())):
            t = live_cut.target_of(scene, node["group"])
            if t is not None:
                return node["group"], t
        sel = [g for g in scene.selection if isinstance(g, Group)]
        if len(sel) != 1:
            return None, None
        one = sel[0]
        t = live_cut.target_of(scene, one)
        if t is not None:
            return one, t
        if live_cut.cut_of(one) is not None:
            pieces = live_cut.cutters_of(scene, one)
            return (pieces[0] if len(pieces) == 1 else None), one
        return None, None

    def _sync_live_actions(self) -> None:
        acts = getattr(self, "_live_actions", None)
        if not acts:
            return
        piece, target = self._live_context()
        acts["live_edit_piece"].setEnabled(piece is not None)
        acts["live_take_out"].setEnabled(piece is not None)
        acts["live_apply"].setEnabled(target is not None)
        acts["live_remove"].setEnabled(target is not None)

    def _leave_live_piece(self) -> None:
        """Out of a piece open for editing, before acting on it."""
        from core import live_cut
        vp = self.viewport
        while any(live_cut.cutter_info(n["group"]) is not None
                  for n in getattr(vp.scene, "_edit_stack", ())):
            vp.end_group_edit()

    def _on_live_edit_piece(self) -> None:
        from tools.live_cut_tool import open_piece
        piece, _target = self._live_context()
        if piece is not None and self.viewport.scene.edit_group is not piece:
            open_piece(self.viewport, piece)

    def _on_live_take_out(self) -> None:
        from core import live_cut
        piece, _target = self._live_context()
        if piece is None:
            return
        self._leave_live_piece()
        self._run_live_cut(live_cut.TakeOutPieceCommand(piece))

    def _on_live_apply(self) -> None:
        from core import live_cut
        _piece, target = self._live_context()
        if target is None:
            return
        self._leave_live_piece()
        self._run_live_cut(live_cut.ApplyCutCommand(target))

    def _on_live_remove(self) -> None:
        from core import live_cut
        _piece, target = self._live_context()
        if target is None:
            return
        self._leave_live_piece()
        self._run_live_cut(live_cut.RemoveCutCommand(target))

    def _add_live_cut_entries(self, menu, group) -> None:
        """What a live boolean adds to the right-click (core/live_cut.py):
        on its object, Live Pieces ▸ one entry per piece (edit it, change
        what it does, take it out), Apply and Remove; on a piece, the same
        for that piece. A result that could not follow its pieces says so
        here."""
        from core import live_cut
        scene = self.viewport.scene
        if live_cut.target_of(scene, group) is not None:
            self._add_piece_entries(menu, group)
            return
        data = live_cut.cut_of(group)
        if data is None:
            return
        names = self._live_op_names()
        pieces = menu.addMenu(tr("Live Pieces"))
        for piece in live_cut.cutters_of(scene, group):
            op = live_cut.op_of(data, piece.uid)
            sub = pieces.addMenu(f"{piece.name} — {tr(names[op])}")
            self._add_piece_entries(sub, piece)
        menu.addAction(
            tr("Apply Live Boolean"),
            lambda: self._run_live_cut(live_cut.ApplyCutCommand(group)))
        menu.addAction(
            tr("Remove Live Boolean"),
            lambda: self._run_live_cut(live_cut.RemoveCutCommand(group)))
        if data.get("error"):
            off = menu.addAction(tr("The live result could not be updated"))
            off.setEnabled(False)

    @staticmethod
    def _live_op_names() -> dict:
        from core import solids
        return {solids.UNION: "Union", solids.SUBTRACT: "Subtract",
                solids.INTERSECT: "Intersect"}

    def _add_piece_entries(self, menu, piece) -> None:
        """One live piece: Edit Piece (opens it, in X-ray), Live Operation ▸
        and Take Out of the Live Boolean — the way back from one piece,
        the rest staying."""
        from core import live_cut
        from tools.live_cut_tool import open_piece
        menu.addAction(tr("Edit Piece"),
                       lambda: open_piece(self.viewport, piece))
        self._add_piece_op_menu(menu, piece)
        menu.addAction(
            tr("Take Out of the Live Boolean"),
            lambda: self._run_live_cut(live_cut.TakeOutPieceCommand(piece)))

    def _add_piece_op_menu(self, menu, piece) -> None:
        """Live Operation ▸ Union / Subtract / Intersect, the one the piece
        does now checked: changing it remakes the result."""
        from core import live_cut
        target = live_cut.target_of(self.viewport.scene, piece)
        now = live_cut.op_of(live_cut.cut_of(target), piece.uid)
        sub = menu.addMenu(tr("Live Operation"))
        names = self._live_op_names()
        for op in live_cut.OPS:
            act = sub.addAction(tr(names[op]))
            act.setCheckable(True)
            act.setChecked(op == now)
            act.triggered.connect(
                lambda _=False, op=op: self._run_live_cut(
                    live_cut.SetPieceOpCommand(piece, op)))

    def _run_live_cut(self, cmd) -> None:
        self.viewport.history.execute(cmd)
        self.viewport.update()

    def _set_hidden_view(self, attr: str, on: bool) -> None:
        """View ▸ Hidden Objects / Geometry: a scene flag (it travels in the
        document and in scenes), a version bump so the pick index learns
        what became selectable, and a repaint."""
        scene = self.viewport.scene
        if bool(getattr(scene, attr, False)) == bool(on):
            return
        setattr(scene, attr, bool(on))
        if attr == "show_hidden_geometry":
            scene.display_style.modeling_visibility[attr] = bool(on)
        if not on:
            # What the view no longer shows cannot stay selected: the ghost
            # group's orange outline outlived the switch (Marco,
            # 2026-09-21, issue #53).
            for ent in list(scene.selection):
                if scene.entity_hidden(ent) or getattr(ent, "hidden", False):
                    scene.selection.discard(ent)
        scene.version += 1
        if attr == "show_hidden_geometry":
            self._sync_styles_hidden_geometry()
        self.viewport.update()

        panel = getattr(self, "styles_panel", None)
        if panel is not None:
            panel.refresh()

    def _set_show_axes(self, on: bool) -> None:
        """Camera ▸ Axes: a scene flag (it travels in the document) and a
        repaint; nothing else depends on the axes being drawn."""
        from core.modeling_style import set_modeling_visibility
        set_modeling_visibility(self.viewport.scene, "show_axes", on)
        self.viewport.update()
        panel = getattr(self, "styles_panel", None)
        if panel is not None:
            panel.refresh()

    def prompt_section_name(self, plane) -> None:
        """The post-placement prompt: name + symbol (cancel keeps
        the defaults; the placement itself is already committed). «Don't
        ask again» keeps the defaults from then on — many users never name
        a section (issue #62, @pacaeiro); Preferences ▸ General turns the
        prompt back on."""
        if str(QSettings().value("section/ask_name", "1")) == "0":
            return
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                                       QFormLayout, QLineEdit)
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Name Section Plane"))
        form = QFormLayout(dlg)
        name_edit = QLineEdit(plane.name)
        sym_edit = QLineEdit(plane.symbol)
        sym_edit.setMaxLength(3)
        form.addRow(tr("Name"), name_edit)
        form.addRow(tr("Symbol"), sym_edit)
        no_more = QCheckBox(tr("Don't ask again — keep the default name "
                               "and symbol (Preferences ▸ General turns "
                               "this back on)"))
        form.addRow("", no_more)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() == QDialog.Accepted:
            plane.name = name_edit.text().strip() or plane.name
            plane.symbol = sym_edit.text().strip() or plane.symbol
            if no_more.isChecked():
                QSettings().setValue("section/ask_name", "0")
            self.viewport.update()

    def _selected_section_planes(self) -> list:
        from core.section import SectionPlane
        return [p for p in self.viewport.scene.selection
                if isinstance(p, SectionPlane)]

    def _on_reverse_section(self) -> None:
        from core.history import ReverseSectionPlaneCommand
        for plane in self._selected_section_planes():
            self.viewport.history.execute(ReverseSectionPlaneCommand(plane))
        self.viewport.update()

    def _on_toggle_active_section(self) -> None:
        from core.history import SetActiveSectionCommand
        planes = self._selected_section_planes()
        if not planes:
            return
        plane = planes[0]
        self.viewport.history.execute(
            SetActiveSectionCommand(None if plane.active else plane,
                                    owner=getattr(plane, "owner", None)))
        self.viewport.update()

    def _on_align_view_to_section(self) -> None:
        """Align View: look straight at the cut face."""
        import math as _math
        planes = self._selected_section_planes()
        plane = planes[0] if planes else self.viewport.scene.active_section()
        if plane is None:
            return
        cam = self.viewport.camera
        n = plane.normal
        cam.target = QVector3D(plane.point)
        cam.pitch = _math.asin(max(-1.0, min(1.0, n.z())))
        if abs(n.x()) > 1e-9 or abs(n.y()) > 1e-9:
            cam.yaw = _math.atan2(n.y(), n.x())
        self.viewport.update()

    # ---- Display styles ----------------------------------------------------
    def _active_view(self):
        """The view the Styles and the projection act on: with several views,
        the one worked in (its label in the accent colour); else the
        window's own."""
        doc = self.__dict__.get("_doc")
        grid = getattr(doc, "view_grid", None) if doc is not None else None
        if grid is not None and grid.is_enabled():
            cell = grid.active_cell()
            vp = cell.viewport if cell is not None else None
            if vp is not None and not cell.isHidden():
                return vp
        return self.viewport

    def active_style(self):
        """The style the active view shows (to read: menu, Styles panel)."""
        vp = self._active_view()
        if vp is self.viewport:
            return getattr(vp.scene, "display_style", None)
        return vp._view_style()

    def own_style(self):
        """The style to change in place, the active view's own: a view of
        several that still showed the window's style gets a copy first, so
        what is changed there stays there."""
        vp = self._active_view()
        style = getattr(vp.scene, "display_style", None)
        if vp is self.viewport:
            self.keep_other_views_style()
            return style
        if vp.view_style is None and style is not None:
            vp.view_style = style.copy()
        return vp.view_style

    def set_active_style(self, style) -> None:
        """Give the active view ``style``: the window's view keeps it in the
        scene (saved with the file); another of several views, its own."""
        vp = self._active_view()
        if vp is self.viewport:
            self.keep_other_views_style()
            vp.scene.display_style = style
        else:
            vp.view_style = style
        self.repaint_styled()

    def keep_other_views_style(self) -> None:
        """The window's view is about to change its style (a style, a
        switch, a scene): the other views shown keep the one they show, so
        a change in one view never reaches the others."""
        doc = self.__dict__.get("_doc")
        grid = getattr(doc, "view_grid", None) if doc is not None else None
        if grid is None or not grid.is_enabled():
            return
        style = getattr(self.viewport.scene, "display_style", None)
        if style is None:
            return
        for vp in grid.extras():
            if vp.view_style is None:
                vp.view_style = style.copy()

    def repaint_styled(self) -> None:
        """Redraw every view shown after a style change: the others keep
        their own style, and none waits for the mouse to show it."""
        self.viewport.update()
        doc = self.__dict__.get("_doc")
        grid = getattr(doc, "view_grid", None) if doc is not None else None
        if grid is not None and grid.is_enabled():
            for vp in grid.visible_extras():
                vp.update()

    def _apply_display_style(self, preset) -> None:
        """Activate a built-in style (a COPY — presets stay pristine) in the
        active view."""
        self.set_active_style(preset.copy())
        if self._active_view() is self.viewport:
            # The scene's own toggles a style remembers (#1218); a view of
            # several keeps its style to itself and leaves the scene alone.
            from core.modeling_style import apply_modeling_visibility
            apply_modeling_visibility(self.viewport.scene)
        self._sync_style_menu()
        self.statusBar().showMessage(
            tr("Style: {name}", name=tr(preset.name)), 2000)

    def _toggle_xray(self) -> None:
        """Alt+X: X-ray on or off over the active view's style, keeping
        everything else of it (#1218: X-ray is a flag of the style now, not
        a face mode, so leaving it is simply turning it off)."""
        from core.style import Style, base_face_mode, xray_enabled
        style = self.active_style() or Style()
        updated = style.copy()
        updated.face_mode = base_face_mode(style)
        updated.xray = not xray_enabled(style)
        self._apply_display_style(updated)

    def _set_style_field(self, name: str, value: bool) -> None:
        style = self.active_style()
        if style is None or getattr(style, name) == bool(value):
            return
        setattr(self.own_style(), name, bool(value))
        self._sync_style_menu()
        self.repaint_styled()
        browser = getattr(self, "project_browser", None)
        if browser is not None and name == "section_fill":
            browser.outliner.on_scene_changed()

    def _sync_style_menu(self) -> None:
        """Reflect the active view's style in the menu (loads, scene recall,
        another of several views clicked)."""
        if getattr(self, "_act_show_splanes", None) is not None:
            self._sync_section_menu()
        from core.style import xray_enabled
        style = self.active_style()
        if getattr(self, "_act_xray_toggle", None) is not None:
            self._act_xray_toggle.setChecked(xray_enabled(style))
        if style is None:
            return
        for name, act in self._style_actions.items():
            act.setChecked(name == style.name)
        for act, value in ((self._act_style_edges, style.edges),
                           (self._act_style_profiles, style.profiles),
                           (getattr(self, "_act_style_back_edges", None),
                            getattr(style, "back_edges", False)),
                           (getattr(self, "_act_section_fill", None),
                            getattr(style, "section_fill", True))):
            if act is None:      # menu still under construction
                continue
            act.blockSignals(True)
            act.setChecked(value)
            act.blockSignals(False)
        # The Styles/Shadows docks mirror the same state (guarded: the menu
        # builds before the docks on startup). Loads and scene recalls land
        # here too.
        sh = getattr(self.viewport.scene, "shadows", None)
        act = getattr(self, "_act_shadows", None)
        if act is not None and sh is not None:
            act.blockSignals(True)
            act.setChecked(sh.enabled)
            act.blockSignals(False)
        panel = getattr(self, "styles_panel", None)
        if panel is not None:
            panel.refresh()
        panel = getattr(self, "fog_panel", None)
        if panel is not None:
            panel.refresh()
        panel = getattr(self, "shadows_panel", None)
        if panel is not None:
            panel.refresh()
        for fn in self.__dict__.get("_style_change_hooks", ()):
            fn()

    @_repeatable("Delete Guides")
    def _on_delete_guides(self) -> None:
        """Remove every construction guide (Edit ▸ Delete Guides)."""
        from core.history import DeleteGuidesCommand
        guides = list(self.viewport.scene.guides)
        if guides:
            self.viewport.history.execute(DeleteGuidesCommand(guides))
            self.viewport.update()

    def _on_toggle_path_closed(self) -> None:
        from georef.geopath import GeoPath
        from core.history import ToggleGeoPathClosedCommand
        paths = [p for p in self.viewport.scene.selection if isinstance(p, GeoPath)]
        if paths:
            self.viewport.history.execute(ToggleGeoPathClosedCommand(paths))
            self.viewport.update()

    def _on_delete_selection(self) -> None:
        """Delete the current selection (any entity type), as one undoable step —
        the same logic the Select tool's Delete key runs, reachable from the
        context menu regardless of the active tool."""
        from core.mesh import Edge, Face
        from core.dimension import Dimension
        from core.guide import is_guide
        from core.textlabel import TextLabel
        from georef.geopath import GeoPath
        from core.history import (
            CompoundCommand, DeleteDimensionsCommand, DeleteGeoPathsCommand,
            DeleteGroupCommand, DeleteGuidesCommand,
            DeleteImagePlanesCommand, DeleteTextLabelsCommand,
            EraseSelectionCommand,
        )
        from core.image_plane import ImagePlane
        sel = self.viewport.scene.selection
        if not sel:
            return
        edges = [e for e in sel if isinstance(e, Edge)]
        faces = [f for f in sel if isinstance(f, Face)]
        groups = [g for g in sel if isinstance(g, Group)]
        dims = [d for d in sel if isinstance(d, Dimension)]
        labels = [t for t in sel if isinstance(t, TextLabel)]
        paths = [p for p in sel if isinstance(p, GeoPath)]
        guides = [g for g in sel if is_guide(g)]
        from core.section import SectionPlane
        splanes = [p for p in sel if isinstance(p, SectionPlane)]
        cmds = []
        if edges or faces:
            cmds.append(EraseSelectionCommand(edges, faces))
        cmds.extend(DeleteGroupCommand(g) for g in groups)
        if guides:
            cmds.append(DeleteGuidesCommand(guides))
        images = [im for im in sel if isinstance(im, ImagePlane)]
        if images:
            cmds.append(DeleteImagePlanesCommand(images))
        if splanes:
            from core.history import DeleteSectionPlanesCommand
            cmds.append(DeleteSectionPlanesCommand(splanes))
        from core.section import SectionBox
        boxes = [e for e in sel if isinstance(e, SectionBox)]
        if boxes:
            from core.history import section_boxes_removed
            cmds.append(section_boxes_removed(self.viewport.scene, boxes))
        if dims:
            cmds.append(DeleteDimensionsCommand(dims))
        if labels:
            cmds.append(DeleteTextLabelsCommand(labels))
        if paths:
            cmds.append(DeleteGeoPathsCommand(paths))
        from georef.pointcloud import CloudBase
        clouds = [c for c in sel if isinstance(c, CloudBase)]
        if clouds:
            from core.history import RemovePointCloudsCommand
            cmds.append(RemovePointCloudsCommand(clouds))
        if cmds:
            self.viewport.history.execute(
                cmds[0] if len(cmds) == 1 else CompoundCommand(cmds))
            self.viewport.update()

    def _on_toggle_eyedropper(self, on: bool) -> None:
        """Arm (or cancel) a one-shot material sample. Arming picks the Paint
        tool too, so the click that follows the sample paints with what was
        just picked up — the classic round trip in two clicks."""
        PaintTool.sample_armed = bool(on)
        if on:
            self._activate_tool("paint")
            self.viewport.flash_status(
                tr("Click a face to sample its material"))
        self.viewport._apply_tool_cursor()

    def release_eyedropper(self) -> None:
        """Called back by the tool once it has sampled: the button pops out
        on its own, so the state you see is the state you are in."""
        PaintTool.sample_armed = False      # the sample is done either way
        act = getattr(self, "_act_eyedropper", None)
        if act is not None and act.isChecked():
            act.blockSignals(True)
            act.setChecked(False)
            act.blockSignals(False)
        self.viewport._apply_tool_cursor()

    def reveal_active_material(self) -> None:
        """The eyedropper took a material: Properties comes to the front
        with Materials unfolded at its swatch. A closed Properties opens for
        a while (show_tray_temporarily); on a clean screen nothing opens."""
        act = getattr(self, "_act_clean_screen", None)
        if act is not None and act.isChecked():
            return
        dock = self.tray
        if dock.isHidden():
            # Folded away with its side, it is not closed: unfold it first.
            side = (getattr(self, "_act_left_sidebar", None)
                    if self.dockWidgetArea(dock) == Qt.LeftDockWidgetArea
                    else getattr(self, "_act_sidebar", None))
            if side is not None and not side.isChecked():
                side.setChecked(True)
        if dock.isHidden():
            self.show_tray_temporarily(dock)
        else:
            if self._floats(dock):
                self._float_window().show()
            dock.raise_()
        dock.materials.reveal_active()

    #: More extension entries than this at the top of the right-click menu
    #: and they all go under «Extensions ▸» (Preferences ▸ General ▸
    #: Extension menus: «Group them when there are many»).
    EXT_CONTEXT_INLINE = 8

    @staticmethod
    def extension_menu_mode() -> str:
        """Preferences ▸ General ▸ Extension menus: ``"auto"`` (group them
        when there are many — the default), ``"always"`` (the right-click
        entries always under «Extensions ▸») or ``"flat"`` (each entry as
        the extension adds it, as before 0.5.9)."""
        mode = str(_gs.value("ext_menus", "auto") or "auto")
        return mode if mode in ("auto", "always", "flat") else "auto"

    #: More extensions than this at the top of the Extensions menu and
    #: each goes into the submenu of its catalog category.
    EXT_MENU_INLINE = 15

    def _group_extension_menu(self) -> None:
        """Tidy the Extensions menu (Marco, 18-10: with the whole catalog it
        had 62 lines and did not fit on the screen):

        - one extension's several loose entries go into a submenu with its
          name, where its first entry was; a submenu an extension made
          itself is left untouched (it may rebuild it);
        - with more than :attr:`EXT_MENU_INLINE` extensions (or always, if
          the user asked for it), each one goes into the submenu of its
          catalog category — Architecture ▸, Drawing ▸… The tools built
          into IngeTrazo, and any extension the catalog does not know,
          stay at the top."""
        mode = self.extension_menu_mode()
        if mode == "flat":
            return
        menu = getattr(self, "_ext_menu", None)
        owners = self.__dict__.get("_ext_action_owner", {})
        if menu is None or not owners:
            return
        loose: dict = {}
        for a in menu.actions():
            key = owners.get(a)
            if key is not None and a.menu() is None:
                loose.setdefault(key, []).append(a)
        for key, acts in loose.items():
            if len(acts) < 2:
                continue
            sub = QMenu(self._extension_name(key), menu)
            menu.insertMenu(acts[0], sub)
            for a in acts:
                menu.removeAction(a)
                sub.addAction(a)
            owners[sub.menuAction()] = key

        catalog = self._extension_catalog()
        mine = [a for a in menu.actions() if owners.get(a) in catalog
                and catalog[owners[a]][1]]
        if not mine or (mode != "always"
                        and len({owners[a] for a in mine}) <= self.EXT_MENU_INLINE):
            return
        from views.extension_manager_dialog import _TAG_LABELS, _tag_label
        order = list(_TAG_LABELS)
        by_tag: dict = {}
        for a in mine:
            tag = catalog[owners[a]][1][0]
            by_tag.setdefault(tag, []).append(a)
        # Every category goes in where the first extension was, BEFORE any
        # entry moves: an anchor taken out of the menu sends the next
        # insertion to the bottom, under the menu's own entries.
        subs = []
        for tag in sorted(by_tag, key=lambda t: (order.index(t)
                                                 if t in order else len(order), t)):
            sub = QMenu(_tag_label(tag), menu)
            menu.insertMenu(mine[0], sub)
            subs.append((sub, by_tag[tag]))
        for sub, acts in subs:
            for a in acts:
                menu.removeAction(a)
                sub.addAction(a)

    def _add_extension_context_entries(self, menu, sel) -> None:
        """The extensions' right-click entries, grouped: one extension's
        several entries in a submenu with its name, a single entry as it
        is; and when that is still more than :attr:`EXT_CONTEXT_INLINE`
        lines (or always, if the user asked for it), all of them under
        «Extensions ▸». With the whole catalog installed the menu was
        taller than the screen and Qt split it in two columns (Marco,
        18-10). An extension that raises, or takes longer than
        :attr:`EXT_CONTEXT_BUDGET_S` to add its entries, is logged, left out
        of the right-click menu for the rest of the session and named once
        in the status bar: an extension broken by an update froze every
        right-click for five seconds and nothing said which (#588)."""
        mode = self.extension_menu_mode()
        bad = self.__dict__.setdefault("_ext_context_off", set())
        fns = [fn for fn in getattr(self, "_ext_context_menus", ())
               if fn not in bad]
        owners = self.__dict__.get("_ext_context_owner", {})
        if mode == "flat":
            for fn in fns:
                self._run_extension_context_entry(fn, menu, sel, owners)
            return
        items = []                          # (holder, [its entries])
        for fn in fns:
            holder = QMenu(self._extension_name(owners.get(fn, "")), menu)
            self._run_extension_context_entry(fn, holder, sel, owners)
            acts = list(holder.actions())
            while acts and acts[0].isSeparator():
                acts.pop(0)
            while acts and acts[-1].isSeparator():
                acts.pop()
            if acts:
                items.append((holder, acts))
        if not items:
            return
        target = menu
        if mode == "always" or len(items) > self.EXT_CONTEXT_INLINE:
            target = QMenu(tr("Extensions"), menu)
            menu.addMenu(target)
        for holder, acts in items:
            if len(acts) == 1:
                # The holder stays alive as the menu's child: the entry
                # (and a submenu it opens) belongs to it.
                target.addAction(acts[0])
            else:
                for a in holder.actions():
                    if a not in acts:
                        holder.removeAction(a)
                target.addMenu(holder)
        menu.addSeparator()

    def _extension_catalog(self) -> dict:
        """``{id: (name in the app's language, tags)}`` of the catalog the
        extension manager last saw, and of the extensions that ship with
        IngeTrazo (read once)."""
        cat = self.__dict__.get("_ext_catalog_info")
        if cat is None:
            cat = {}
            try:
                from core.extension_manager import (bundled_extensions,
                                                    display_name,
                                                    load_cached_catalog)
                lang = current_language()
                snap = load_cached_catalog()
                for ext in (list(snap.extensions) if snap else []) \
                        + bundled_extensions():
                    cat.setdefault(ext.id, (display_name(ext, lang),
                                            tuple(ext.tags)))
            except Exception:  # noqa: BLE001 — a name is not worth a failure
                pass
            self._ext_catalog_info = cat
        return cat

    #: How long one extension may take to add its right-click entries.
    EXT_CONTEXT_BUDGET_S = 1.0

    def _run_extension_context_entry(self, fn, menu, sel, owners) -> None:
        """Let one extension add its entries to ``menu``; a failure or a
        slow one is switched off for the session (see
        :meth:`_add_extension_context_entries`)."""
        import logging
        import time
        t0 = time.monotonic()
        failed = False
        try:
            fn(menu, sel)
        except Exception:  # noqa: BLE001 — an extension's bug
            logging.getLogger(__name__).exception(
                "extension context menu failed")
            failed = True
        slow = time.monotonic() - t0 > self.EXT_CONTEXT_BUDGET_S
        if not (failed or slow):
            return
        self.__dict__.setdefault("_ext_context_off", set()).add(fn)
        name = self._extension_name(owners.get(fn, ""))
        logging.getLogger(__name__).warning(
            "extension %s %s its right-click entries; left out until "
            "restart", name, "failed adding" if failed else "was slow adding")
        self.statusBar().showMessage(tr(
            "The extension «{name}» failed in the right-click menu and is "
            "left out of it until IngeTrazo restarts. Update it or turn it "
            "off in the Extension manager.", name=name), 15000)

    def _extension_name(self, key: str) -> str:
        """An extension's name for a submenu of its entries: the catalog's,
        in the app's language; else the title of its own Extensions
        submenu; else its id, readable. An extension IngeTrazo includes
        under a name of its own (Render Studio: «Render») goes by that."""
        from core.extensions import shown_name
        name = shown_name(key) or self._extension_catalog().get(key, ("", ()))[0]
        if name:
            return name
        title = self.__dict__.get("_ext_menu_titles", {}).get(key)
        if title:
            return title
        return key.replace("_", " ").strip().capitalize() or tr("Extension")

    def show_viewport_context_menu(self, global_pos, locked_image=None,
                                   locked_group=None) -> None:
        """Right-click menu, tailored to what's selected.
        ``locked_image``: a locked reference image under the cursor that the
        click did not select (geometry sat on top of it) — it gets its own
        Unlock / Delete entries, or it could never be reached again.
        ``locked_group``: a locked group or component under the cursor,
        offered with its Unlock entry (#782)."""
        from core.mesh import Edge, Face
        from core.dimension import Dimension
        from georef.geopath import GeoPath

        sel = ((locked_group,) if locked_group is not None
               else self.viewport.scene.selection)
        unlock = clear = None
        from core.section import SectionPlane
        has_geopath = any(isinstance(e, GeoPath) for e in sel)
        has_group = any(isinstance(e, Group) for e in sel)
        has_mesh = any(isinstance(e, (Edge, Face)) for e in sel)
        # a single group alone has nothing to be grouped WITH (issue #35)
        lone_group = (len(sel) == 1 and has_group)
        sec_planes = [e for e in sel if isinstance(e, SectionPlane)]
        menu = QMenu(self)

        # AutoCAD's first right-click entry: where a mouse-only hand looks.
        last = getattr(self, "_last_command", None)
        if last is not None:
            menu.addAction(tr("Repeat {name}", name=tr(last[0])),
                           self.repeat_last_command)
            menu.addSeparator()

        if len(sel) == 1:
            entity = next(iter(sel))
            if isinstance(entity, Dimension) and entity.kind is not None:
                from core.history import ChangeCircularDimensionCommand

                def change_dimension(kind, label_outside):
                    if (kind, label_outside) != (entity.kind, entity.label_outside):
                        self.viewport.history.execute(
                            ChangeCircularDimensionCommand(entity, kind, label_outside))
                        self.viewport.update()

                types = menu.addMenu(tr("Dimension type"))
                for kind, title in (("diameter", tr("Diameter")), ("radius", tr("Radius"))):
                    action = types.addAction(title)
                    action.setCheckable(True)
                    action.setChecked(entity.kind == kind)
                    action.triggered.connect(
                        lambda checked=False, k=kind: change_dimension(k, entity.label_outside))

                positions = menu.addMenu(tr("Text position"))
                for outside, title in ((False, tr("Centered")), (True, tr("Outside"))):
                    action = positions.addAction(title)
                    action.setCheckable(True)
                    action.setChecked(entity.label_outside == outside)
                    action.triggered.connect(
                        lambda checked=False, o=outside: change_dimension(entity.kind, o))
                menu.addSeparator()

        if locked_image is not None and locked_image not in sel:
            name = getattr(locked_image, "name", "") or tr("image")
            menu.addAction(tr("Unlock image “{name}”", name=name),
                           lambda im=locked_image: self._unlock_image(im))
            menu.addAction(tr("Delete image “{name}”", name=name),
                           lambda im=locked_image: self._delete_image(im))
            menu.addSeparator()

        from core.section import SectionBox
        boxes = [e for e in sel if isinstance(e, SectionBox)]
        if boxes:
            self._section_box_menu(menu, boxes[0])
            menu.addSeparator()

        if sec_planes:
            # The section-plane context menu.
            menu.addAction(tr("Reverse"), self._on_reverse_section)
            act_active = menu.addAction(tr("Active Cut"),
                                        self._on_toggle_active_section)
            act_active.setCheckable(True)
            act_active.setChecked(sec_planes[0].active)
            menu.addAction(tr("Align View"), self._on_align_view_to_section)
            # Rafael, 50:45: «no sé cómo cambiarle el 1 por AA o BB». The
            # prompt only ever appeared the moment a plane was placed.
            menu.addAction(tr("Name and symbol…"),
                           lambda p=sec_planes[0]: self.prompt_section_name(p))
            menu.addSeparator()

        from core.image_plane import ImagePlane
        images = [e for e in sel if isinstance(e, ImagePlane)]
        if images:
            menu.addAction(tr("Image size…"), self._on_image_size)
            menu.addAction(tr("Image opacity…"), self._on_image_opacity)
            # #687: «no encontré la opción para explotarla y así poderla usar»
            menu.addAction(tr("Explode Image"), self._on_explode_image)
            act_lock = menu.addAction(tr("Lock"), self._on_toggle_image_lock)
            act_lock.setCheckable(True)
            act_lock.setChecked(bool(images[0].locked))
            menu.addSeparator()
            if not (has_mesh or has_group):
                menu.addAction(tr("Make Group"), self._on_make_group)
                menu.addAction(tr("Make Component…"),
                               self._on_make_component)
                menu.addSeparator()

        if has_geopath:
            menu.addAction(tr("Terrain profile"), self._on_terrain_profile)
            closed_paths = [e for e in sel
                            if isinstance(e, GeoPath) and len(e.points) >= 3]
            if closed_paths:
                surf = menu.addMenu(tr("Terrain surface"))
                surf.addAction(tr("Flat (single slope)"),
                               lambda: self._on_set_surface("flat"))
                surf.addAction(tr("Draped (follow relief)"),
                               lambda: self._on_set_surface("draped"))
                surf.addAction(tr("None (line only)"),
                               lambda: self._on_set_surface(None))
            menu.addAction(tr("Convert Path to Geometry"), self._on_convert_geopath)
            menu.addAction(tr("Open / Close path"), self._on_toggle_path_closed)
            menu.addSeparator()
        if (has_mesh or has_group) and not lone_group:
            # Groups too, since 2026-09-11: a group can hold groups, so the
            # entry has to be there when the selection is nothing but groups
            # — which is exactly when you want it («seleccioné cuatro grupos
            # y solo me sale crear componente y unir grupos», Marco). Not
            # for ONE group on its own (issue #35).
            menu.addAction(tr("Make Group"), self._on_make_group)
        if has_mesh:
            menu.addAction(tr("Make Component…"), self._on_make_component)
        faces = [e for e in sel if isinstance(e, Face)]
        if faces:
            if len(faces) == 1:
                menu.addAction(tr("Align View"),
                               lambda: self._on_align_view_to_face(faces[0]))
            # Reverse Faces goes in the face's own right-click menu,
            # which is where anyone looks for it. It lived only in the Edit
            # menu and Marco could not find it (2026-09-10).
            menu.addAction(tr("Reverse Faces"), self._on_reverse_faces)
            menu.addAction(tr("Orient Faces"), self._on_orient_faces)
            single = self._single_textured_face()
            if single is not None or (len(faces) > 1 and any(
                    self._textured_side(f, "front") for f in faces)):
                # The Texture submenu, on faces with an image. The pins work
                # on one face; the turn and the reset on all the selected.
                texm = menu.addMenu(tr("Texture"))
                if single is not None:
                    texm.addAction(tr("Position"), self._on_texture_position)
                texm.addAction(tr("Rotate 90°"), self._on_texture_rotate)
                texm.addAction(tr("Reset Position"), self._on_texture_reset)
            # Area ▸ Selection: the selected faces' total area, the classic
            # way to read a floor or a facade made of several faces.
            area = menu.addMenu(tr("Area"))
            area.addAction(tr("Selection"), self._on_area_selection)
        if self._bridgeable(sel):
            menu.addAction(tr("Bridge"), self._on_bridge)
        if self._makes_faces(sel):
            menu.addAction(tr("Make Faces"), self._on_make_faces)
            menu.addAction(tr("Make Faces and Extrude…"),
                           lambda: self._on_make_faces_extrude())
        if has_mesh or has_group:
            # Flip Along ▸ Red / Green / Blue: a mirror in place about the
            # selection's centre in one click, the way modelling tutorials
            # do it (issue #178, Esteban Penzo). The same mirror as the
            # Flip tool's.
            flip = menu.addMenu(tr("Flip Along"))
            for label, axis in ((tr("Red axis"), "x"),
                                (tr("Green axis"), "y"),
                                (tr("Blue axis"), "z")):
                flip.addAction(label, lambda a=axis: self._on_flip_along(a))
        loose_edges = [e for e in sel if isinstance(e, Edge)]
        if loose_edges and all(e in self.viewport.scene.mesh.edges
                               for e in loose_edges):
            # Divide: a line or an arc into N equal pieces
            # (issue #63, @pacaeiro: «It's a needed command»).
            menu.addAction(tr("Divide…"), self._on_divide)
            if any(getattr(e, "curve", None) is not None
                   for e in loose_edges):
                # Explode Curve: a circle or an arc back to plain
                # segments, each picked on its own.
                menu.addAction(tr("Explode Curve"), self._on_explode_curve)
            if len(loose_edges) > 1:
                # Join Segments, its inverse: a line drawn in pieces
                # back to one line.
                menu.addAction(tr("Join Segments"), self._on_join_segments)
                ids = {getattr(e, "curve", None) for e in loose_edges}
                if len(ids) > 1 or None in ids:
                    # Weld Edges, Explode Curve's inverse: segments in a
                    # row become one curve, every point kept.
                    menu.addAction(tr("Weld Edges"), self._on_weld_edges)
        # Lines (#831): an invisible one — a curved surface's soft seam or
        # a hidden line, picked while Camera ▸ Hidden Geometry shows it
        # dotted — is made visible again; a visible one hides (it joins
        # the hidden geometry) or softens (the faces either side read as
        # one curved surface, shaded round).
        from core.history import edge_is_invisible
        line_edges = self._soften_targets(sel)
        if any(edge_is_invisible(e) for e in line_edges):
            menu.addAction(tr("Make Visible"), self._on_make_visible)
        if self._hideable(sel):
            menu.addAction(tr("Hide"), self._on_hide)
        if any(not e.soft for e in line_edges):
            menu.addAction(tr("Soften"), lambda: self._on_soften(True))
        if any(len(getattr(e, "faces", ())) == 2 for e in line_edges):
            menu.addAction(tr("Soften Edges…"), self.show_soften_dialog)
        if any(self.viewport.scene.entity_hidden(e)
               for e in sel if not isinstance(e, Edge)):
            # Hidden lines come back with Make Visible above.
            menu.addAction(tr("Unhide"), self._on_unhide_selected)
        self._add_layer_submenu(menu, sel)
        self._add_select_submenu(menu, sel)
        if has_group:
            groups = [e for e in sel if isinstance(e, Group)]
            if len(groups) == 1:
                # Edit Group / Edit Component: the double-click
                # by another road. (No parameters on the slot:
                # ``triggered`` would hand its bool to one.)
                one = groups[0]
                from core.group import edit_label
                menu.addAction(tr(edit_label(one)),
                               lambda: self.viewport.begin_group_edit(one))
                self._add_live_cut_entries(menu, one)
            text = self._selected_text3d(sel)
            if text is not None:
                from core.text3d import text_is_pristine
                if text_is_pristine(text):
                    menu.addAction(tr("Edit 3D Text…"),
                                   lambda: self._on_edit_3d_text(text))
                else:
                    # A letter touched by hand would be thrown away by a
                    # regeneration, so the text is plain geometry now:
                    # the entry stays, greyed, saying why.
                    off = menu.addAction(
                        tr("Edit 3D Text… (letters edited by hand)"))
                    off.setEnabled(False)
            if not has_mesh and (
                    any(isinstance(e, Group) and not e.is_component()
                        and not getattr(e, "billboard", False) for e in sel)
                    or sum(1 for e in sel if isinstance(e, Group)) >= 2):
                # (With loose geometry selected too, the entry is already
                # up with Make Group — it came out twice, 18-10.)
                # Convert a classic group into a component IN PLACE (free —
                # no explode detour): the door the piscina hedge needed.
                menu.addAction(tr("Make Component…"), self._on_make_component)
            from core.group import explode_label
            menu.addAction(tr(explode_label(e for e in sel
                                            if isinstance(e, Group))),
                           self._on_explode_group)
            if sum(1 for e in sel if isinstance(e, Group)
                   and not getattr(e, "billboard", False)) == 1:
                menu.addAction(tr("Split into Pieces"),
                               self._on_split_into_pieces)
            if sum(1 for e in sel if isinstance(e, Group)) >= 2:
                # The fix-my-grouping path: fuse the selected groups into
                # one WITHOUT routing their geometry through the loose mesh
                # (explode + regroup chokes on leafy imports).
                menu.addAction(tr("Merge Groups"), self._on_merge_groups)
            if any(isinstance(e, Group) and e.is_component() for e in sel):
                menu.addAction(tr("Make Unique"), self._on_make_unique)
                if self._replacement_choices(sel):
                    menu.addAction(tr("Replace Component…"),
                                   self._on_replace_component)
                one_def = self.selected_component_definition(sel)
                if one_def is not None:
                    # Reload: read its file again; every copy stays put.
                    found = self.reload_source(one_def)
                    menu.addAction(
                        tr("Reload · {name}", name=found.name)
                        if found is not None else tr("Reload"),
                        lambda d=one_def: self.reload_component(d))
                    menu.addAction(
                        tr("Reload From…"),
                        lambda d=one_def: self.reload_component_from(d))
                    menu.addSeparator()
                from core.kept_components import kept_template
                comps = [e for e in sel
                         if isinstance(e, Group) and e.is_component()]
                kept = all(kept_template(self.viewport.scene, g.mesh)
                           is not None for g in comps)
                act = menu.addAction(tr("Keep in File"))
                act.setCheckable(True)
                act.setChecked(kept)
                act.triggered.connect(
                    lambda on: self.keep_selected_components(bool(on)))
                definition = self.selected_component_definition(sel)
                if definition is not None:
                    menu.addAction(
                        tr("Save to My Library…"),
                        lambda d=definition:
                            self.save_component_to_library(d))
            # Cut Opening (#1272): a window or a door opens its own hole in
            # the wall it sits on, and the hole follows it.
            from core.openings import cutting_targets, wants_opening
            targets = cutting_targets(self.viewport.scene, sel)
            if targets:
                act = menu.addAction(tr("Cut Opening"))
                act.setCheckable(True)
                act.setChecked(all(wants_opening(g) for g in targets))
                act.setToolTip(tr(
                    "Opens the hole in the face it sits on, through the "
                    "wall when there is one behind, and moves it with it"))
                act.triggered.connect(
                    lambda on: self.set_cut_opening(bool(on)))
                # The plane, depth and outline are for the odd window: one
                # submenu, so the right-click menu stays short (Marco, 13-12).
                self._fill_cut_menu(
                    menu.addMenu(tr("Opening Options")), targets)
            # Always Face Camera (#1648): trees and people drawn flat turn
            # toward the camera, every copy of the component with them.
            from core.history import face_camera_targets
            facing, possible = face_camera_targets(self.viewport.scene, sel)
            if facing and possible:
                act = menu.addAction(tr("Always Face Camera"))
                act.setCheckable(True)
                act.setChecked(all(getattr(g, "billboard", False) == "mesh"
                                   for g in facing))
                act.triggered.connect(
                    lambda on: self.set_face_camera(bool(on)))
            elif facing:
                # The face-me pass turns the component's own geometry only:
                # the entry stays, greyed, saying why (menus show no tips).
                off = menu.addAction(
                    tr("Always Face Camera (has groups inside)"))
                off.setEnabled(False)
            scale_one = groups[0] if len(groups) == 1 and len(sel) == 1 else None
            scale_act = menu.addAction(
                tr("Scale…"), lambda: self._on_scale_dialog(scale_one))
            scale_act.setEnabled(scale_one is not None)
            if len(groups) == 1 and len(sel) == 1:
                menu.addAction(tr("Change Axes"),
                               lambda g=groups[0]: self._on_change_axes(g))
            # A terrain's soft inner edges drawn as a grid (the Terrain
            # tools turn it on), on the selected terrains in one step.
            from core.terrain_mesh import grid_applies, grid_shown
            grids = [g for g in groups if grid_applies(g)]
            if grids:
                act = menu.addAction(tr("Show Grid"))
                act.setCheckable(True)
                act.setChecked(all(grid_shown(g) for g in grids))
                act.setToolTip(tr(
                    "Draws the terrain's cells as fine lines while you edit "
                    "it; the ground stays smooth"))
                act.triggered.connect(
                    lambda on, gs=grids: self.set_terrain_grid(gs, bool(on)))
            # The Solid Tools are offered on a selection of solids.
            from core.solids import is_solid
            solid = ([g for g in groups if is_solid(g)]
                     if len(groups) >= 2 else [])
            if len(solid) >= 2 and len(solid) == len(groups):
                menu.addAction(tool_icon("outer_shell"), tr("Outer Shell"),
                               lambda: self._activate_tool("outer_shell"))
                sm = menu.addMenu(tr("Solid Tools"))
                keys = ["solid_intersect", "solid_union"]
                if len(solid) == 2:
                    keys.append("solid_split")
                keys.append("solid_split_plane")
                for key in keys:
                    sm.addAction(tool_icon(key), tr(self._tools[key].name),
                                 lambda k=key: self._activate_tool(k))
            # Split with Plane (#888): on a cut plane, the split itself;
            # on anything else, the tool that puts one through it (it says
            # so when nothing selected is a solid).
            from tools.solid_tools import selected_cut_plane
            plane = selected_cut_plane(self.viewport.scene, sel)
            if plane is not None:
                menu.addAction(tool_icon("solid_split_plane"),
                               tr("Split with This Plane"),
                               lambda p=plane: self.split_with_plane(p))
            elif not (len(solid) >= 2 and len(solid) == len(groups)):
                menu.addAction(tool_icon("solid_split_plane"),
                               tr("Split with Plane"),
                               lambda: self._activate_tool(
                                   "solid_split_plane"))
        if has_group:
            lockable = [entity for entity in sel if isinstance(entity, Group)]
            lock = menu.addAction(tr("Lock"),
                                  lambda: self._lock_groups(lockable))
            unlock = menu.addAction(tr("Unlock"),
                                    lambda: self._unlock_group(locked_group))
            lock.setEnabled(locked_group is None)
            unlock.setEnabled(locked_group is not None)
        if any(isinstance(e, Face) for e in sel) or has_group:
            self._fill_intersect_menu(menu.addMenu(tr("Intersect Faces")))
        if has_mesh or has_group:
            menu.addAction(tr("Cut"), lambda: self.viewport.cut_selection())
            menu.addAction(tr("Copy"), lambda: self.viewport.copy_selection())
            menu.addAction(tr("Save Selection as .igz…"), self._on_save_selection)
        if sel:
            menu.addAction(tr("Zoom Selection"), self._on_zoom_selection)
            menu.addAction(tr("Delete"), self._on_delete_selection)
            clear = menu.addAction(tr("Clear selection"))
            if locked_group is None:
                clear.triggered.connect(self.viewport.scene.clear_selection)
                clear.triggered.connect(self.viewport.update)
            else:
                clear.triggered.connect(
                    lambda: self.viewport.select_locked_group(None))
            menu.addSeparator()

        # Extensions' own entries (app.add_context_menu): after the
        # selection's, before Paste and Undo. One that raises is logged and
        # skipped — the menu always opens.
        self._add_extension_context_entries(menu, list(sel))
        if locked_group is not None:
            # Build the normal object menu, but keep the locked object out
            # of the editable selection and disable its editing commands.
            for action in menu.actions():
                if action not in (unlock, clear) and not action.isSeparator():
                    action.setEnabled(False)

        from formats import clip as clip_transfer
        if getattr(self.viewport, "clipboard", None) or clip_transfer.available():
            menu.addAction(tr("Paste"), self._on_paste)
            menu.addAction(tr("Paste in Place"), self._on_paste_in_place)
        menu.addAction(tr("Zoom Extents"), self._on_zoom_extents)
        menu.addSeparator()
        undo = menu.addAction(tr("Undo"), self._on_undo)
        undo.setEnabled(bool(self.viewport.history.undo_stack))
        redo = menu.addAction(tr("Redo"), self._on_redo)
        redo.setEnabled(bool(self.viewport.history.redo_stack))

        compact_context_menu(menu)
        menu.exec(global_pos)

    def _on_align_view_to_face(self, face) -> None:
        """Look along the selected face's world-space normal."""
        import math

        cam = self.viewport.camera
        normal = face.normal()
        cam.target = face.centroid()
        cam.pitch = math.asin(max(-1.0, min(1.0, normal.z())))
        if abs(normal.x()) > 1e-9 or abs(normal.y()) > 1e-9:
            cam.yaw = math.atan2(normal.y(), normal.x())
        if cam.projection_mode() == "two_point":
            self.viewport.set_projection("perspective")
        else:
            self.viewport.update()

    def _single_textured_face(self):
        """``(face, side)``: the one selected face with an image texture on
        the side the right-click saw — the Texture menu acts on the
        side you click; when only the other side carries an image, that
        one (Marco painted the underside of a slab from above, 2026-09-15).
        ``None`` otherwise."""
        from core.mesh import Face
        faces = [e for e in self.viewport.scene.selection if isinstance(e, Face)]
        if len(faces) != 1:
            return None
        face = faces[0]
        side = self._textured_side(
            face, self._seen_side(face, getattr(self.viewport, "_context_pixel", None)))
        return None if side is None else (face, side)

    def _seen_side(self, face, px) -> str:
        """The side of ``face`` in view at pixel ``px`` ("front" without one)."""
        from tools.paint import clicked_back_side
        if px is not None and clicked_back_side(self.viewport, face, None, px[0], px[1]):
            return "back"
        return "front"

    @staticmethod
    def _textured_side(face, seen: str):
        """The side of ``face`` that carries an image: the one ``seen``, else
        the other, else ``None``."""
        from tools.texture_position import TexturePositionTool
        for side in (seen, "back" if seen == "front" else "front"):
            if TexturePositionTool.side_texture(face, side) is not None:
                return side
        return None

    def _textured_faces(self) -> list:
        """``(face, side, seen)`` for every selected face with an image: the
        side that wears it and the side to turn it from. All the faces go by
        ONE side, the one the right-clicked face shows: taken one by one, the
        far facets of a cylinder show their back and would turn against the
        near ones."""
        from core.mesh import Face
        faces = [e for e in self.viewport.scene.selection if isinstance(e, Face)]
        px = getattr(self.viewport, "_context_pixel", None)
        clicked = faces[0] if len(faces) == 1 else None
        if clicked is None and px is not None:
            hit = self.viewport.pick_face(px[0], px[1])
            clicked = next((f for f in faces if f is hit), None)
        seen = "front" if clicked is None else self._seen_side(clicked, px)
        out = []
        for face in faces:
            side = self._textured_side(face, seen)
            if side is None:
                continue
            # Among several, an image worn only by the other side (a face
            # left reversed in a floor) turns as that side shows it. A
            # two-sided face shows its front's image from both.
            two_sided = (face.attrs or {}).get("back") is True
            own = len(faces) > 1 and not two_sided
            out.append((face, side, side if own else seen))
        return out

    def _set_side_textures(self, changes) -> None:
        """Write ``(face, side, tex)`` for several faces as one undo step."""
        from core.history import (CompoundCommand, SetFaceBackCommand,
                                  SetFaceTextureCommand)
        front = [(f, tex) for f, side, tex in changes if side == "front"]
        back = [(f, tex) for f, side, tex in changes if side == "back"]
        cmds = []
        if front:
            cmds.append(SetFaceTextureCommand([f for f, _t in front],
                                              [t for _f, t in front]))
        if back:
            cmds.append(SetFaceBackCommand(
                [f for f, _t in back],
                [{**f.attrs["back"], "texture": t} for f, t in back]))
        if cmds:
            self.viewport.history.execute(
                cmds[0] if len(cmds) == 1 else CompoundCommand(cmds))
            self.viewport.update()

    def _on_texture_rotate(self) -> None:
        """Texture ▸ Rotate 90°: a quarter turn, counterclockwise as seen, of
        the image on the selected faces alone — the grain of a board turned
        without touching the material or the other faces that wear it."""
        from core.texture import turned_maps
        from tools.texture_position import TexturePositionTool
        hits = self._textured_faces()
        items = [(f, TexturePositionTool.side_texture(f, side),
                  -f.normal() if seen == "back" else f.normal())
                 for f, side, seen in hits]
        turned = turned_maps(self.viewport.scene.mesh, items, 90.0)
        self._set_side_textures([(f, side, turned[id(f)])
                                 for f, side, _seen in hits if id(f) in turned])

    def _on_texture_position(self) -> None:
        """Texture ▸ Position: the pins on the tile under the right-click."""
        hit = self._single_textured_face()
        if hit is None:
            return
        face, side = hit
        tool = self._tools["texture_position"]
        at = None
        px = getattr(self.viewport, "_context_pixel", None)
        if px is not None:
            from core.snap import face_plane_world
            origin, direction = self.viewport._pixel_to_ray(px[0], px[1])
            if origin is not None:
                p0, n = face_plane_world(face, None)
                at = self.viewport._ray_plane(origin, direction, p0, n)
        self._activate_tool("texture_position")
        if not tool.begin(self.viewport, face, at, side=side):
            self._activate_tool("select")

    def _on_texture_reset(self) -> None:
        """Texture ▸ Reset Position: back to the default planar projection
        (no per-face map, no rotation) on the clicked side. Several faces go
        back together, and a curved surface gets its image wrapped around it
        again, as the Paint tool lays it, not cut facet by facet."""
        from core.texture import continuous_maps
        from tools.texture_position import TexturePositionTool
        looks = {}
        for face, side, _seen in self._textured_faces():
            tex = TexturePositionTool.side_texture(face, side)
            flat = {k: v for k, v in tex.items() if k not in ("uvw", "rot")}
            look = (side, tex.get("path"), tex.get("sw"), tex.get("sh"))
            looks.setdefault(look, []).append((face, tex, flat))
        changes = []
        mesh = self.viewport.scene.mesh
        for (side, *_look), hits in looks.items():
            done = set()
            mine = {id(f): (tex, flat) for f, tex, flat in hits}
            for face, _tex, flat in hits:
                if id(face) in done:
                    continue
                surface = [f for f in mesh.surface_of(face)
                           if id(f) in mine and id(f) not in done]
                wrapped = continuous_maps(mesh, surface, face, flat)
                done.update(wrapped)
                for f in surface:
                    if id(f) not in wrapped:
                        continue
                    tex, own = mine[id(f)]
                    new = ({**own, "uvw": wrapped[id(f)]["uvw"]}
                           if len(wrapped) > 1 else own)
                    if new != tex:
                        changes.append((f, side, new))
        self._set_side_textures(changes)

    def _add_select_submenu(self, menu, sel) -> None:
        """Right-click ▸ Select: grow the selection by what it
        touches or what it shares (issue #106, @pacaeiro). Each entry acts
        in the current editing context only, like Select All."""
        from core.select_ops import (all_connected, bounding_edges,
                                     same_definition, same_layer,
                                     same_material)
        has_mesh = any(isinstance(e, (Edge, Face)) for e in sel)
        has_face = any(isinstance(e, Face) for e in sel)
        has_group = any(isinstance(e, Group) for e in sel)
        if not (has_mesh or has_group):
            return
        scene = self.viewport.scene
        from PySide6.QtWidgets import QMenu
        sub = QMenu(tr("Select"), menu)
        menu.addMenu(sub)

        def grow(fn):
            def run(_checked=False):
                found = fn(list(scene.selection))
                scene.select(found)
                self.viewport.notify_scene_changed()
                self.viewport.update()
                self.statusBar().showMessage(
                    tr("{n} entities selected", n=len(scene.selection)), 2500)
            return run

        if has_mesh:
            sub.addAction(tr("All Connected")).triggered.connect(
                grow(all_connected))
        if has_face:
            sub.addAction(tr("Bounding Edges")).triggered.connect(
                grow(bounding_edges))
        if has_face or any(getattr(e, "material", None) for e in sel
                           if isinstance(e, Group)):
            sub.addAction(tr("All with Same Material")).triggered.connect(
                grow(lambda s: same_material(scene, s)))
        sub.addAction(tr("All on Same Layer")).triggered.connect(
            grow(lambda s: same_layer(scene, s)))
        if any(isinstance(e, Group) and e.is_component() for e in sel):
            # Every copy of the selected components — the first half of
            # swapping them all for another (Replace Component…).
            sub.addAction(tr("All Instances")).triggered.connect(
                grow(lambda s: same_definition(scene, s)))

    def _add_layer_submenu(self, menu, sel) -> None:
        """Right-click ▸ Layer ▸ the document's layers, the selection's own
        one ticked, plus «New layer…». Not the usual place (that road is
        Entity Info), but it is where Rafael looked — «botón derecho… no lo veo
        tampoco» (2026-09-16, 39:30) — and it costs nothing to be there."""
        from core.layers import layer_of, taggable
        targets = taggable(sel)
        if not targets:
            return
        current = {layer_of(e) for e in targets}
        # Parented explicitly: built in a helper, a submenu returned by
        # ``addMenu(str)`` can be collected with this frame's locals before
        # the menu ever opens.
        from PySide6.QtWidgets import QMenu
        sub = QMenu(tr("Layer"), menu)
        menu.addMenu(sub)
        for ly in self.viewport.scene.layers:
            act = sub.addAction(ly.name)
            act.setCheckable(True)
            act.setChecked(len(current) == 1 and ly.name in current)
            act.triggered.connect(
                lambda _c=False, name=ly.name: self._assign_layer(name))
        sub.addSeparator()
        sub.addAction(tr("New layer…"), self._assign_new_layer)
        # The layer of what was clicked, without looking for it in the
        # Layers panel: hide it, show it alone, or draw on it next.
        panel = getattr(getattr(self, "layers_dock", None), "panel", None)
        if panel is not None:
            names = sorted(current)
            sub.addSeparator()
            sub.addAction(tr("Hide this layer") if len(names) == 1
                          else tr("Hide these layers"),
                          lambda: panel.set_visible(names, False))
            sub.addAction(tr("Isolate this layer") if len(names) == 1
                          else tr("Isolate these layers"),
                          lambda: panel.isolate(names))
            if len(names) == 1:
                sub.addAction(tr("Make this layer active"),
                              lambda: panel.set_active(names[0]))

    def _assign_layer(self, name: str) -> None:
        """Move the selection's taggable entities onto ``name`` (created if
        new), undoable."""
        from core.history import AssignLayerCommand
        from core.layers import layer_of, taggable
        targets = [e for e in taggable(self.viewport.scene.selection)
                   if layer_of(e) != name]
        if not targets:
            return
        self.viewport.history.execute(AssignLayerCommand(targets, name))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("{n} entities moved to '{layer}'", n=len(targets), layer=name),
            2500)

    def _assign_new_layer(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        scene = self.viewport.scene
        base = tr("Layer")
        n = 1
        while scene.layer(f"{base} {n}") is not None:
            n += 1
        name, ok = _prompts.get_text(
            self, tr("New layer"), tr("Layer name:"), text=f"{base} {n}")
        name = (name or "").strip()
        if ok and name:
            self._assign_layer(name)

    def _soften_targets(self, entities) -> list:
        """The edges Soften / Harden act on (#831): the selected edges, and
        the inner edges of the selected faces — an edge whose faces are all
        selected — so a cylinder's side, selected whole, hardens into its
        facets. A border edge of the selection is left alone."""
        out: list = []
        seen: set = set()
        faces = {id(f) for f in entities if isinstance(f, Face)}
        for e in entities:
            if isinstance(e, Edge) and id(e) not in seen:
                seen.add(id(e))
                out.append(e)
        if faces:
            mesh = self.viewport.scene.mesh
            for f in entities:
                if not isinstance(f, Face):
                    continue
                for lp in (f.loop, *f.hole_loops):
                    n = len(lp)
                    for i in range(n):
                        e = mesh.find_edge(lp[i], lp[(i + 1) % n])
                        if e is None or id(e) in seen:
                            continue
                        efs = list(getattr(e, "faces", ()))
                        if len(efs) >= 2 and all(id(g) in faces
                                                 for g in efs):
                            seen.add(id(e))
                            out.append(e)
        return out

    def _on_soften(self, soft: bool) -> None:
        """Right-click ▸ Soften / Harden (#831): the selection's edges turn
        soft (one curved surface, shaded round, undrawn — Camera ▸ Hidden
        Geometry shows them) or hard again, as one undo step."""
        from core.history import SoftenEdgesCommand
        edges = [e for e in self._soften_targets(self.viewport.scene.selection)
                 if bool(e.soft) != soft]
        if not edges:
            self.statusBar().showMessage(
                tr("Select edges or faces first."), 3000)
            return
        self.viewport.history.execute(SoftenEdgesCommand(edges, soft=soft))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Softened {n} edge(s)", n=len(edges)), 3000)

    def show_soften_dialog(self) -> None:
        """Edit ▸ Soften Edges… (#347): the window that softens the
        selection by angle — the same controls as the Properties palette's
        section. One at a time, kept beside the model."""
        from views.soften_dialog import SoftenEdgesDialog
        dlg = getattr(self, "_soften_dialog", None)
        if dlg is None:
            dlg = SoftenEdgesDialog(self)
            self._soften_dialog = dlg
        else:
            dlg.refresh()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_soften_scene_changed(self) -> None:
        """The Soften Edges window, when open, says what it now acts on."""
        dlg = getattr(self, "_soften_dialog", None)
        if dlg is not None and dlg.isVisible():
            dlg.refresh()

    def _on_make_visible(self) -> None:
        """Right-click ▸ Make Visible (#831): the selection's invisible
        lines — soft seams of a curved surface, hidden lines — draw again,
        hardened and unhidden, as one undo step. A curved surface selected
        whole shows its facets."""
        from core.history import edge_is_invisible, make_edges_visible_command
        edges = [e for e in self._soften_targets(self.viewport.scene.selection)
                 if edge_is_invisible(e)]
        cmd = make_edges_visible_command(edges)
        if cmd is None:
            self.statusBar().showMessage(
                tr("No invisible lines in the selection — turn on Camera ▸ "
                   "Hidden Geometry to see and select them."), 4000)
            return
        self.viewport.history.execute(cmd)
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Made {n} line(s) visible", n=len(edges)), 3000)

    def _hideable(self, entities) -> list:
        """The objects, faces and edges in ``entities`` that Hide acts on
        (the ones not hidden already): a group picked inside an open
        container is the child itself; one picked at the top level is the
        top-level object."""
        from core.history import _is_hidden
        return [e for e in entities
                if isinstance(e, (Edge, Face, Group)) and not _is_hidden(e)]

    @_repeatable("Hide")
    def _on_hide(self) -> None:
        """Edit ▸ Hide: the selected objects (groups,
        components), faces and edges stop drawing, picking and exporting —
        they are still in the document and come back with Unhide, with
        View ▸ Hidden Objects / Geometry, or with a scene that remembers
        them visible."""
        from core.history import HideCommand
        targets = self._hideable(self.viewport.scene.selection)
        if not targets:
            self.statusBar().showMessage(
                tr("Select an object, faces or edges first."), 3000)
            return
        self.viewport.history.execute(HideCommand(targets, hidden=True))
        self.viewport.update()
        n_obj = sum(1 for e in targets if isinstance(e, Group))
        n_face = sum(1 for e in targets if isinstance(e, Face))
        n_edge = len(targets) - n_obj - n_face
        self.statusBar().showMessage(
            tr("Hid {objects} object(s), {faces} face(s) and {edges} "
               "edge(s) — Edit ▸ Unhide brings them back",
               objects=n_obj, faces=n_face, edges=n_edge), 4000)

    def _on_unhide_selected(self) -> None:
        """Edit ▸ Unhide ▸ Selected — reachable once View ▸
        Hidden Objects / Geometry lets hidden things be selected."""
        from core.history import HideCommand, _is_hidden
        targets = [e for e in self.viewport.scene.selection
                   if isinstance(e, (Edge, Face, Group)) and _is_hidden(e)]
        if not targets:
            self.statusBar().showMessage(
                tr("Nothing hidden in the selection — turn on Camera ▸ "
                   "Hidden Objects / Geometry to select hidden things."), 4000)
            return
        self.viewport.history.execute(HideCommand(targets, hidden=False))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Unhid {n} entities.", n=len(targets)), 3000)

    def _on_unhide_last(self) -> None:
        """Edit ▸ Unhide ▸ Last: the most recent Hide whose
        entities are still hidden comes back, as its own undoable step."""
        from core.history import HideCommand
        for cmd in reversed(self.viewport.history.undo_stack):
            if isinstance(cmd, HideCommand) and cmd.hides:
                still = [e for e in cmd.entities if getattr(e, "hidden", False)]
                if still:
                    self.viewport.history.execute(HideCommand(still, hidden=False))
                    self.viewport.update()
                    self.statusBar().showMessage(
                        tr("Unhid {n} entities.", n=len(still)), 3000)
                    return
        self.statusBar().showMessage(tr("Nothing to unhide."), 3000)

    def _hidden_everywhere(self) -> list:
        """Every hidden object in the document (nested ones too) plus the
        hidden faces and edges of the mesh being edited — what Unhide ▸ All
        restores.
        Objects everywhere, because a hidden child inside a closed container
        can only be reached by opening it, and the point of Unhide All is
        not to have to hunt."""
        from core.purge import iter_groups
        scene = self.viewport.scene
        out = [g for g in iter_groups(scene.groups) if g.hidden]
        out += [f for f in scene.mesh.faces if f.attrs.get("hidden")]
        out += [e for e in scene.mesh.edges if getattr(e, "hidden", False)]
        return out

    def _on_unhide_all(self) -> None:
        """Edit ▸ Unhide ▸ All."""
        from core.history import HideCommand
        targets = self._hidden_everywhere()
        if not targets:
            self.statusBar().showMessage(tr("Nothing is hidden."), 3000)
            return
        self.viewport.history.execute(HideCommand(targets, hidden=False))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Unhid {n} entities.", n=len(targets)), 3000)

    # Older spellings, kept for callers that grew up with them.
    _on_hide_edges = _on_hide
    _on_unhide_all_edges = _on_unhide_all

    def _on_toggle_shadows(self, on: bool) -> None:
        """Camera ▸ Shadows: flip the scene's sun on/off (the tray panel
        holds the date/time/darkness detail)."""
        sh = getattr(self.viewport.scene, "shadows", None)
        if sh is None or sh.enabled == bool(on):
            return
        sh.enabled = bool(on)
        self.viewport.scene.version += 1
        panel = getattr(self, "shadows_panel", None)
        if panel is not None:
            panel.refresh()
        self.viewport.update()

    @_repeatable("Divide")
    def _on_divide(self) -> None:
        """Divide the selected edges / curves into N equal pieces (#63)."""
        from PySide6.QtWidgets import QInputDialog
        from core.edits import divide_edges
        from core.history import SnapshotMutation
        scene = self.viewport.scene
        edges = [e for e in scene.selection if isinstance(e, Edge)
                 and e in scene.mesh.edges]
        if not edges:
            return
        n, ok = QInputDialog.getInt(
            self, tr("Divide"), tr("Number of segments:"), 2, 2, 500, 1)
        if not ok:
            return
        made = []
        self.viewport.history.execute(SnapshotMutation(
            lambda sc: made.append(divide_edges(sc.mesh, edges, n))))
        scene.selection.clear()
        scene.version += 1
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Divided into {n} segments", n=n), 3000)

    @_repeatable("Explode Curve")
    def _on_explode_curve(self) -> None:
        """Explode Curve: the selected curves become plain segments, in one
        undo step; the geometry does not move."""
        from core.history import ExplodeCurvesCommand
        scene = self.viewport.scene
        edges = [e for e in scene.selection if isinstance(e, Edge)
                 and e in scene.mesh.edges]
        if not any(getattr(e, "curve", None) is not None for e in edges):
            self.statusBar().showMessage(tr("No curve selected."), 3000)
            return
        cmd = ExplodeCurvesCommand(edges)
        self.viewport.history.execute(cmd)
        self.statusBar().showMessage(
            tr("{n} curves exploded into segments", n=cmd.curves), 3000)
        self.viewport.update()

    @_repeatable("Weld Edges")
    def _on_weld_edges(self) -> None:
        """Weld Edges: the selected segments, chain by chain, become one
        curve each, in one undo step; the geometry does not move."""
        from core.history import WeldEdgesCommand
        scene = self.viewport.scene
        alive = set(scene.mesh.edges)
        edges = [e for e in scene.selection if isinstance(e, Edge)
                 and e in alive]
        cmd = WeldEdgesCommand(edges)
        if not self.viewport.history.execute(cmd):
            self.statusBar().showMessage(
                tr("No connected edges to weld."), 3000)
            return
        self.statusBar().showMessage(
            tr("{n} curves welded", n=cmd.curves), 3000)
        self.viewport.update()

    def _on_join_segments(self) -> None:
        """Join the selected collinear segments into single lines; with
        no edge selected, every one of the model being edited. First a
        preview: a dot on each point that goes, and on each point of a
        straight line that stays, in the colour of its reason; Enter
        joins, Esc leaves the model alone."""
        from core.edits import join_preview
        from views.join_preview import JoinPreview
        scene = self.viewport.scene
        edges = [e for e in scene.selection if isinstance(e, Edge)
                 and e in scene.mesh.edges]
        whole = not edges
        if whole:
            edges = list(scene.mesh.edges)
        verdicts = join_preview(scene.mesh, edges)
        if not verdicts:
            self.statusBar().showMessage(
                tr("No collinear segments to join."), 3000)
            return
        old = getattr(self, "_join_preview", None)
        if old is not None:
            old.reject()
        panel = JoinPreview(self.viewport, verdicts,
                            self._edit_group_matrix())
        panel.accepted.connect(lambda: self._apply_join_segments(edges, whole))
        panel.finished.connect(lambda _ok: setattr(self, "_join_preview", None))
        self._join_preview = panel

    def _edit_group_matrix(self):
        """The world placement of the group being edited (``None`` at
        the top level), wherever it is nested."""
        scene = self.viewport.scene
        group = getattr(scene, "edit_group", None)
        if group is None:
            return None
        from core.group import iter_placements
        for top in scene.groups:
            for g, m in iter_placements(top):
                if g is group:
                    return m
        return getattr(group, "xform", None)

    def _apply_join_segments(self, edges, whole: bool) -> None:
        """Join Segments itself, once its preview is accepted: one undo
        step, the joined lines selected in place of their pieces."""
        from core.edits import join_edges
        from core.history import SnapshotMutation
        scene = self.viewport.scene
        edges = [e for e in edges if e in scene.mesh.edges]
        before = len(edges)
        result: list = []
        self.viewport.history.execute(SnapshotMutation(
            lambda sc: result.extend(join_edges(sc.mesh, edges))))
        joined = before - len(result)
        if not whole:
            scene.selection.clear()
            scene.selection.update(result)
        scene.version += 1
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Removed {n} intermediate points", n=joined) if joined
            else tr("No collinear segments to join."), 3000)

    def _bridgeable(self, sel) -> bool:
        """Whether the selection holds the two profiles Bridge needs (the
        right-click menu offers it only then)."""
        from core.bridge import BridgeError, profiles_from_selection
        # Every right-click asks, so a big selection (Ctrl+A) must not be
        # walked: a third face already rules Bridge out.
        faces = 0
        for e in sel:
            if isinstance(e, Face):
                faces += 1
                if faces > 2:
                    return False
        try:
            profiles_from_selection(self.viewport.scene.mesh, sel)
        except BridgeError:
            return False
        return True

    @_repeatable("Bridge")
    def _on_bridge(self) -> None:
        """Bridge (issue #614): side faces between two selected faces, a
        face and a line, or two lines (core/bridge.py), in one undo step.
        The faces bridged stay, as caps; the new ones end up selected."""
        from core.bridge import (BridgeError, bridge, plan,
                                 profiles_from_selection)
        from core.history import SnapshotMutation
        scene = self.viewport.scene
        try:
            profiles = profiles_from_selection(scene.mesh, scene.selection)
            plan(profiles)
        except BridgeError as err:
            self.viewport.flash_status(tr(str(err)), 4000)
            return
        result: list = []
        self.viewport.history.execute(SnapshotMutation(
            lambda sc: result.extend(bridge(sc.mesh, profiles))))
        scene.selection.clear()
        scene.selection.update(f for f in result if f in scene.mesh.faces)
        scene.version += 1
        self.viewport.update()
        self.viewport.flash_status(
            tr("Bridge: {n} faces added", n=len(result)), 3000)

    @staticmethod
    def _makes_faces(sel) -> bool:
        """Whether the right-click menu offers Make Faces: three selected
        edges at least, the fewest that close a loop. Counted, not
        walked: every right-click asks, and Ctrl+A may hold the model."""
        edges = 0
        for e in sel:
            if isinstance(e, Edge):
                edges += 1
                if edges >= 3:
                    return True
        return False

    @_repeatable("Make Faces")
    def _on_make_faces(self) -> None:
        """Make Faces (core/make_faces.py): the faces the selected edges
        close, on those edges, in one undo step. The faces end up
        selected, ready for Push/Pull."""
        from core.history import SnapshotMutation
        from core.make_faces import (MakeFacesError, make_faces, plan,
                                     selected_edges)
        scene = self.viewport.scene
        edges = selected_edges(scene.mesh, scene.selection)
        try:
            plan(edges)
        except MakeFacesError as err:
            self.viewport.flash_status(tr(str(err)), 4000)
            return
        cam = getattr(self.viewport, "camera", None)
        eye = cam.eye() if cam is not None and hasattr(cam, "eye") else None
        result: dict = {}
        self.viewport.history.execute(SnapshotMutation(
            lambda sc: result.update(make_faces(sc.mesh, edges, eye))))
        faces = [f for f in result.get("faces", ()) if f in scene.mesh.faces]
        scene.selection.clear()
        scene.selection.update(faces)
        scene.version += 1
        self.viewport.update()
        if result.get("new"):
            msg = tr("Make Faces: {n} faces made", n=result["new"])
        elif faces:
            msg = tr("Make Faces: those loops already had their faces")
        else:
            msg = tr("Make Faces: an existing face already covers those "
                     "loops")
        self.viewport.flash_status(msg, 3000)

    #: Where the last height of Make Faces and Extrude is remembered, and
    #: whether it extrudes the inner loops too.
    _MFE_HEIGHT_KEY = "tools/make_faces_extrude_height"
    _MFE_FILL_KEY = "tools/make_faces_extrude_fill_holes"

    def _make_faces_extrude_dialog(self):
        """``(height, fill_holes)`` for Make Faces and Extrude — the height
        in the document's units (negative = the other way) and whether a
        loop inside another becomes a solid too — or ``None`` if cancelled.
        Opens with what was used last."""
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                                       QFormLayout)
        from views.length_field import LengthSpinBox
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Make Faces and Extrude"))
        form = QFormLayout(dlg)
        spin = LengthSpinBox(minimum=-1000.0, maximum=1000.0)
        try:
            last = float(QSettings().value(self._MFE_HEIGHT_KEY, 3.0))
        except (TypeError, ValueError):
            last = 3.0
        spin.setValue(last)
        spin.setToolTip(tr("A negative height extrudes the other way."))
        form.addRow(tr("Height:"), spin)
        fill = QCheckBox(tr("Extrude inner loops too"))
        fill.setToolTip(tr(
            "Off: a loop inside another is left as a hole (the room inside "
            "the walls, the bore of a tube).\nOn: it becomes a solid of its "
            "own too (a column inside a slab)."))
        fill.setChecked(QSettings().value(self._MFE_FILL_KEY, False,
                                          type=bool))
        form.addRow(fill)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        spin.setFocus()
        spin.selectAll()
        if dlg.exec() != QDialog.Accepted:
            return None
        QSettings().setValue(self._MFE_HEIGHT_KEY, float(spin.value()))
        QSettings().setValue(self._MFE_FILL_KEY, fill.isChecked())
        return float(spin.value()), fill.isChecked()

    def _on_make_faces_extrude(self, height: float | None = None,
                               fill_holes: bool = False) -> None:
        """Make Faces and Extrude (core/make_faces_extrude.py): the faces
        the selected edges close, each one turned into its own solid group
        of the height asked for, in one undo step. The solids end up
        selected; the lines stay. ``height`` skips the dialog (tests)."""
        from core.make_faces import MakeFacesError, plan, selected_edges
        from core.make_faces_extrude import MakeFacesExtrudeCommand, check
        scene = self.viewport.scene
        edges = selected_edges(scene.mesh, scene.selection)
        try:
            plan(edges)
        except MakeFacesError as err:
            self.viewport.flash_status(tr(str(err)), 4000)
            return
        if height is None:
            asked = self._make_faces_extrude_dialog()
            if asked is None:
                return
            height, fill_holes = asked
        try:
            check(edges, height)
        except MakeFacesError as err:
            self.viewport.flash_status(tr(str(err)), 4000)
            return
        cam = getattr(self.viewport, "camera", None)
        eye = cam.eye() if cam is not None and hasattr(cam, "eye") else None
        cmd = MakeFacesExtrudeCommand(edges, height, eye,
                                      fill_holes=fill_holes)
        self.viewport.history.execute(cmd)
        self.viewport.notify_scene_changed()
        self.viewport.update()
        n = len(cmd.groups)
        if n:
            from core.units import fmt_len
            msg = tr("Make Faces and Extrude: {n} solids, {h} high",
                     n=n, h=fmt_len(abs(height)))
        else:
            msg = tr("Make Faces: an existing face already covers those "
                     "loops")
        self.viewport.flash_status(msg, 3000)

    def _on_flip_along(self, axis: str) -> None:
        """Right-click ▸ Flip Along ▸ Red / Green / Blue (issue #178)."""
        from tools.flip import FlipTool
        FlipTool().flip(self.viewport, axis)

    def _on_area_selection(self) -> None:
        """Right-click ▸ Area ▸ Selection: the total area of the selected
        faces, in a modal box closed with OK. Only the faces count —
        edges, groups or anything else selected beside them do not, nor
        the faces inside a selected group (that is its volume)."""
        from core.units import fmt_area
        area = sum(entity.area() for entity in self.viewport.scene.selection
                   if isinstance(entity, Face))
        box = QMessageBox(QMessageBox.NoIcon, tr("Area"),
                          fmt_area(area),
                          QMessageBox.Ok, self)
        if sys.platform == "darwin":
            # macOS draws no title on a message box (its guidelines; Qt
            # drops it), so the box read a bare «5.00 m²». There «Area» is
            # the text and the value its informative text.
            box.setText(tr("Area"))
            box.setInformativeText(fmt_area(area))
        box.exec()

    @_repeatable("Reverse Faces")
    def _on_reverse_faces(self) -> None:
        """Reverse Faces: flip the winding (and thus the front/back
        sides) of the selected faces."""
        from core.history import FlipFacesCommand
        from core.mesh import Face as MeshFace
        faces = [e for e in self.viewport.scene.selection
                 if isinstance(e, MeshFace)]
        if not faces:
            self.statusBar().showMessage(
                tr("Select one or more faces first."), 3000)
            return
        self.viewport.history.execute(FlipFacesCommand(faces))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Reversed {n} face(s).", n=len(faces)), 3000)

    @_repeatable("Orient Faces")
    def _on_orient_faces(self) -> None:
        """Orient Faces (issue #77): every face connected to the
        chosen one turns to wind like it — its front side is the one the
        rest take."""
        from core.history import FlipFacesCommand
        from core.mesh import Face as MeshFace
        from core.orient_faces import faces_to_flip
        faces = [e for e in self.viewport.scene.selection
                 if isinstance(e, MeshFace)]
        if len(faces) != 1:
            self.statusBar().showMessage(
                tr("Select the one face the others should match."), 3000)
            return
        flip = faces_to_flip(faces[0])
        if flip:
            self.viewport.history.execute(FlipFacesCommand(flip))
            self.viewport.update()
        self.statusBar().showMessage(
            tr("Oriented {n} face(s) like the selected one.", n=len(flip))
            if flip else tr("The connected faces already match."), 3000)

    @_repeatable("Heal Overlapping Faces")
    def _on_heal_overlaps(self) -> None:
        cmd = HealOverlapsCommand()
        self.viewport.history.execute(cmd)
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Healed {n} overlapping face(s).", n=cmd.healed) if cmd.healed
            else tr("No overlapping faces found."), 3000)

    @_repeatable("Rebuild Faces (Planar)")
    def _on_rebuild_planar(self) -> None:
        # With faces selected, rebuild just THEIR plane — the per-plane
        # rebuild every stroke already runs — so a 3D model keeps the tool
        # (issue #73, @pacaeiro). Nothing selected: the whole flat drawing,
        # as before.
        from core.mesh import Face as MeshFace
        picked = [e for e in self.viewport.scene.selection
                  if isinstance(e, MeshFace)]
        if picked:
            plane = self._common_plane(picked)
            if plane is None:
                self.statusBar().showMessage(tr(
                    "The selected faces must lie on one plane."), 3000)
                return
            from core.history import RebuildPlaneFacesCommand
            cmd = RebuildPlaneFacesCommand(*plane)
            self.viewport.history.execute(cmd)
            self.viewport.update()
            self.statusBar().showMessage(tr(
                "Rebuilt {n} face(s) on the selected plane.", n=cmd.rebuilt),
                3000)
            return
        cmd = RebuildPlanarFacesCommand()
        self.viewport.history.execute(cmd)
        self.viewport.update()
        if not cmd.flat:
            msg = tr("Rebuild Faces only works on a flat (single-plane) drawing.")
        else:
            msg = tr("Rebuilt {n} face(s) from the edge graph.", n=cmd.rebuilt)
        self.statusBar().showMessage(msg, 3000)

    @staticmethod
    def _common_plane(faces):
        """(origin, unit normal) of the plane every face lies on, or None."""
        from PySide6.QtGui import QVector3D
        n = faces[0].normal()
        length = n.length()
        if length < 1e-9:
            return None
        n = n / length
        o = QVector3D(faces[0].loop[0].position)
        tol = 1e-4                  # RebuildPlaneFacesCommand's own
        for f in faces:
            for loop in [f.loop, *f.hole_loops]:
                for v in loop:
                    if abs(QVector3D.dotProduct(v.position - o, n)) > tol:
                        return None
        return o, n

    def _sync_foreign_clipboard(self) -> None:
        # A copy made in ANOTHER IngeTrazo window wins over this window's
        # older one, as a system clipboard does (issue #76).
        from formats import clip as clip_transfer
        try:
            other = clip_transfer.foreign()
        except Exception:  # noqa: BLE001 - a bad clipboard must not break Paste
            other = None
        source = None
        if other is None:
            # A copy made in another project tab of this window (#1066).
            vp = self.viewport
            try:
                from PySide6.QtWidgets import QApplication
                md = QApplication.clipboard().mimeData()
                source = getattr(md, "clip", None)
                # Only a copy that one of the OTHER tabs still holds: a
                # stale offer (a closed window's, a clipboard set by code)
                # must not replace this project's own.
                if source is not None and any(
                        d.viewport.clipboard is source
                        for d in self._documents if d is not self._doc):
                    other = clip_transfer.own(
                        vp.clipboard,
                        getattr(vp, "_clip_adopted_from", None))
            except Exception:  # noqa: BLE001 - a bad clipboard must not break Paste
                other = None
        if other is not None:
            old = self.viewport.clipboard
            drop = getattr(self.viewport, "_drop_clip_protos", None)
            if old and callable(drop):
                drop(old)
            self.viewport.clipboard = other
            self.viewport._clip_adopted_from = source

    def _on_paste_in_place(self) -> None:
        """Edit ▸ Paste in Place: the copy lands where the
        original was, in whatever context is open — the way to move things
        into and out of groups without shifting them."""
        self._sync_foreign_clipboard()
        if PasteTool.in_place(self.viewport):
            self.statusBar().showMessage(tr("Pasted in place."), 3000)

    def _on_paste(self) -> None:
        self._sync_foreign_clipboard()
        if self.viewport.clipboard is None:
            return
        glued = PasteTool.glued(self.viewport.clipboard)
        if glued is not None:
            from core.group import copy_group
            self._start_place(copy_group(glued))
            self._tool_label.setText(tr("Tool: {name}", name=tr("Paste")))
            return
        self.viewport.set_active_tool(PasteTool())
        for action in self._tool_actions.values():
            action.setChecked(False)
        self._tool_label.setText(tr("Tool: {name}", name=tr("Paste")))
        self._refresh_vcb()

    def _cancel_tool(self) -> None:
        """Esc, escalating like the viewport: release a sticky constraint
        (axis lock / reference) first, then cancel an in-progress action;
        with nothing in progress, clear the selection."""
        # A scene glide or a run is stopped first, and alone: the player's
        # filter sits on the viewport, but this window shortcut takes Esc
        # before the viewport ever sees it, so the camera went on to the
        # scene (Windows round 0.6.2, #1342).
        if self.scene_player.is_active():
            self.scene_player.stop()
            return
        # One cascade, the viewport's — this action's shortcut fires before
        # the viewport ever sees the key, and its own copy lacked the
        # «step out of the group» stop.
        self.viewport.escape()

    # ---- View navigation ----------------------------------------------------
    def _on_zoom_extents(self) -> None:
        bounds = self._extents_bounds()
        if bounds is None:
            return
        self.viewport.camera.fit_box(bounds[0], bounds[1])
        self.viewport.update()
        grid = self._doc.view_grid
        if grid is not None:                 # every view shown frames it
            grid.fit_box(bounds[0], bounds[1])

    def _extents_bounds(self):
        """The box Zoom Extents frames: the model, its face-me figures, its
        visible reference images — or the survey alone — as ``(lo, hi)``;
        ``None`` when there is nothing to frame."""
        from PySide6.QtGui import QVector3D
        bounds = self.viewport.scene.bounds()
        # Face-me figures count too, as a Zoom Extents should:
        # ``Scene.bounds()`` leaves them out (they draw per frame), so a new
        # document — the scale figure alone — framed nothing, and Zoom
        # Extents did nothing after zooming far away (Marco, 23-09).
        # Visible reference images too: a plan imported to trace on stayed
        # off screen while Zoom Selection over it did frame it.
        for extra in (self._figure_bounds(), self._image_bounds(),
                      self._point_cloud_bounds()):
            if extra is None:
                continue
            lo, hi = extra
            if bounds[0] is not None:
                lo = QVector3D(min(lo.x(), bounds[0].x()), min(lo.y(), bounds[0].y()),
                               min(lo.z(), bounds[0].z()))
                hi = QVector3D(max(hi.x(), bounds[1].x()), max(hi.y(), bounds[1].y()),
                               max(hi.z(), bounds[1].z()))
            bounds = (lo, hi)
        if bounds[0] is None:
            # ``Scene.bounds()`` covers editable geometry only. A document
            # holding just a survey (the normal state right after importing
            # one) would otherwise make Zoom Extents do nothing at all.
            survey = getattr(self.viewport.scene, "photo_mesh", None)
            if survey is None or not getattr(survey, "visible", False):
                return None
            bounds = survey.bounds()
            if bounds[0] is None:
                return None
        return bounds

    def _camera_pose(self) -> tuple:
        cam = self.viewport.camera
        t = cam.target
        return (t.x(), t.y(), t.z(), cam.distance, cam.yaw, cam.pitch)

    def _on_smart_zoom(self) -> None:
        """A trackpad's smart zoom (two-finger double tap): Zoom Extents;
        another one with the view untouched since goes back to where it
        was, the way a double tap zooms in and back out on macOS (#248)."""
        back = getattr(self, "_smart_zoom_back", None)
        if back is not None and back[1] == self._camera_pose():
            cam = self.viewport.camera
            x, y, z, cam.distance, cam.yaw, cam.pitch = back[0]
            cam.target = QVector3D(x, y, z)
            self._smart_zoom_back = None
            self.viewport.update()
            return
        before = self._camera_pose()
        self._on_zoom_extents()
        after = self._camera_pose()
        self._smart_zoom_back = (before, after) if after != before else None

    # ---- Previous / Next View ----------------------------------------------
    #: How often the camera is read for Previous View: a view counts once
    #: two readings this far apart find it still.
    VIEW_REST_MS = 350
    #: The glide back to a previous view, in seconds.
    VIEW_GLIDE_S = 0.35

    def _view_entry(self, vp):
        """The active camera as a history entry: (pose, lens)."""
        from core.scene_animation import Pose
        cam = vp.camera
        lens = cam.lens_dict() if hasattr(cam, "lens_dict") else {}
        return Pose.of_camera(cam), dict(lens)

    @staticmethod
    def _same_view(a, b) -> bool:
        return a[0].close_to(b[0]) and a[1] == b[1]

    def _view_history(self, vp):
        hist = getattr(vp, "_view_history", None)
        if hist is None:
            from core.view_history import ViewHistory
            hist = vp._view_history = ViewHistory(self._same_view)
        return hist

    def _note_view_at_rest(self) -> None:
        """Timer tick: record the camera when it is still, nothing held
        down and no glide running (a glide's frames are not views)."""
        vp = getattr(self, "viewport", None)
        if vp is None or getattr(vp, "camera", None) is None:
            return
        from PySide6.QtWidgets import QApplication
        if (self.scene_player.is_active()
                or QApplication.mouseButtons() != Qt.NoButton):
            self._view_rest = None
            return
        try:
            entry = self._view_entry(vp)
        except (AttributeError, RuntimeError):
            return
        last = self._view_rest
        self._view_rest = (vp, entry)
        if last is not None and last[0] is vp \
                and self._same_view(last[1], entry):
            self._view_history(vp).record(entry)

    def _on_view_previous(self) -> None:
        vp = self.viewport
        hist = self._view_history(vp)
        entry = hist.back(live=self._view_entry(vp))
        if entry is None:
            self.statusBar().showMessage(tr("No previous view."), 2000)
            return
        self._go_to_view(vp, entry)

    def _on_view_next(self) -> None:
        vp = self.viewport
        entry = self._view_history(vp).forward()
        if entry is None:
            self.statusBar().showMessage(tr("No next view."), 2000)
            return
        self._go_to_view(vp, entry)

    def _go_to_view(self, vp, entry) -> None:
        pose, lens = entry
        cam = vp.camera

        def arrive(_pose=None):
            # The glide put the pose on in its last frame; one cut short by
            # the user stays where they took it, and only gets the lens.
            if hasattr(cam, "apply_lens"):
                cam.apply_lens(lens)
            vp.update()

        if not self.scene_player.glide_to(pose, self.VIEW_GLIDE_S, arrive):
            pose.put_on(cam)
            arrive()

    def _on_zoom_selection(self) -> None:
        """Zoom Extents over the selection. Nothing selected: nothing."""
        lo, hi = self.viewport.scene.selection_bounds()
        if lo is None:
            self.statusBar().showMessage(tr("Nothing selected"), 2500)
            return
        self.viewport.camera.fit_box(lo, hi)
        self.viewport.update()
        grid = self._doc.view_grid
        if grid is not None:                 # every view shown frames it,
            grid.fit_box(lo, hi)             # as Zoom Extents does

    def _figure_bounds(self):
        """World box of the visible face-me figures, or None."""
        from PySide6.QtGui import QVector3D
        from core.group import placement_points
        scene = self.viewport.scene
        lo = hi = None
        for g in scene.groups:
            if not getattr(g, "billboard", False) or not scene.entity_visible(g):
                continue
            pts = placement_points(g)
            if not len(pts):
                continue
            a, b = pts.min(axis=0), pts.max(axis=0)
            lo = a if lo is None else [min(x, y) for x, y in zip(lo, a)]
            hi = b if hi is None else [max(x, y) for x, y in zip(hi, b)]
        if lo is None:
            return None
        return QVector3D(*map(float, lo)), QVector3D(*map(float, hi))

    def _point_cloud_bounds(self):
        """World box of the visible point clouds, where they are placed
        (#1920), or None."""
        from PySide6.QtGui import QVector3D
        boxes = [c.world_bounds()
                 for c in self.viewport._visible_point_clouds()]
        boxes = [b for b in boxes if b[0] is not None]
        if not boxes:
            return None
        lo = [min(float(b[0][i]) for b in boxes) for i in range(3)]
        hi = [max(float(b[1][i]) for b in boxes) for i in range(3)]
        return QVector3D(*lo), QVector3D(*hi)

    def _image_bounds(self):
        """World box of the visible reference images, or None."""
        from PySide6.QtGui import QVector3D
        scene = self.viewport.scene
        pts = [c for im in getattr(scene, "image_planes", None) or []
               if scene.entity_visible(im) for c in im.corners()]
        if not pts:
            return None
        return (QVector3D(min(p.x() for p in pts), min(p.y() for p in pts),
                          min(p.z() for p in pts)),
                QVector3D(max(p.x() for p in pts), max(p.y() for p in pts),
                          max(p.z() for p in pts)))

    def _ensure_composer(self):
        """The composer window, created but not shown — the sheet strip's
        menu manages sheets through it without opening it."""
        if getattr(self, "_composer", None) is None:
            from views.composer import ComposerWindow
            from views.documents import DocumentHost
            comp = ComposerWindow(self)
            # One per project: it keeps reading ITS project's model while
            # another tab is in front (#1066).
            host = DocumentHost(self, self._doc)
            comp._window = host
            panel = getattr(comp, "views_panel", None)
            if panel is not None and hasattr(panel, "_window"):
                panel._window = host
            self._composer = comp
            self._update_title()
        return self._composer

    def _sheet_tab_menu(self, index: int, global_pos) -> None:
        self._ensure_composer().sheet_tab_menu(index, global_pos, self)
        self._refresh_sheet_tabs()

    # ---- Scenes (Camera ▸ Scenes, #695) -------------------------------------
    def _on_scene_add(self) -> None:
        """«+ Scene», from a menu or a key. The new scene becomes the
        panel's current one, so Update Scene right after updates it."""
        view = self.tray.scenes._on_add()
        self.statusBar().showMessage(
            tr("Scene '{name}' added", name=view.name), 2000)

    def _selected_scene(self):
        """The scene of the panel's current row, or None after saying why."""
        view = self.tray.scenes.current_view()
        if view is None:
            self._no_scene_selected()
        return view

    def _on_scene_show(self) -> None:
        view = self._selected_scene()
        if view is not None:
            self.tray.scenes.show_view(view)

    def _on_scene_update(self) -> None:
        view = self._selected_scene()
        if view is not None:
            self.tray.scenes.update_view(view)

    def _on_scene_rename(self) -> None:
        """In its row when the Scenes tab is in sight, else in the name
        prompt — the panel's ``ask_rename``, as from a scene tab. The
        Browser's rule: the sheet views that show the scene follow the new
        name, and a name another scene has is refused."""
        view = self._selected_scene()
        if view is not None:
            self.tray.scenes.ask_rename(view, in_row=True)

    def _on_scene_duplicate(self) -> None:
        """A copy right after the scene, made current, so Update or Rename
        right after acts on the copy."""
        view = self._selected_scene()
        if view is None:
            return
        from core.saved_views import SavedView
        views = self.viewport.scene.saved_views
        taken = {v.name for v in views}
        base = view.name + tr(" (copy)")
        name, n = base, 2
        while name in taken:
            name, n = f"{base} {n}", n + 1
        copy = SavedView.from_dict(view.to_dict())
        copy.name = name
        from core.history import AddSceneCommand          # undoable (#1158)
        self.tray.scenes._begin_own()        # the other pictures stay
        self.viewport.history.execute(
            AddSceneCommand(copy, views.index(view) + 1))
        self._scene_changed_in_list(copy)
        self.statusBar().showMessage(
            tr("Scene '{name}' added", name=name), 2000)

    def _scene_changed_in_list(self, current) -> None:
        """Refresh the panel keeping ``current`` the current row."""
        panel = self.tray.scenes
        panel.select_view(current)
        panel._touch()

    def _on_scene_delete(self) -> None:
        panel = self.tray.scenes
        if not panel.selected_views() and panel.current_view() is None:
            self._no_scene_selected()
            return
        panel._on_delete()

    def _no_scene_selected(self) -> None:
        # From a key the panel may be closed: say why nothing happened.
        self.statusBar().showMessage(
            tr("Select a scene in the Scenes panel first"), 3000)

    def _on_open_composer(self) -> None:
        """Open (or raise) the sheet composer — see docs/composer-plan.md.
        Minimised, it comes back out of the taskbar."""
        from views.composer import bring_to_front
        bring_to_front(self._ensure_composer())

    # ---- Model / sheet tabs (the strip at the bottom) -----------------------
    def _refresh_sheet_tabs(self) -> None:
        """This window shows the model, so its strip always marks «Model».
        Beside it, ONE sheet: the last one opened — the model window only
        goes model ↔ sheet, and all the sheets are tabs in the composer
        (Marco, 23-09: «en el modelo solo alternar entre el modelo y la
        lámina… cuando regrese a lámina, que regrese a la lámina 2»). A
        document without sheets offers «+» instead."""
        composer = getattr(self, "_composer", None)
        if composer is not None and hasattr(composer, "views_panel"):
            composer.views_panel.on_scene_changed()
        tabs = getattr(self, "_sheet_tabs", None)
        if tabs is None:
            return
        if self._covered_by_composer():
            # Repainting this window while the composer covers it waits on
            # the compositor (~1 s a time under XWayland, twice per sheet
            # change: 2 s against 0.1 s for every tab click in the final
            # plaza, 19-11). Nobody sees the strip now: it catches up when
            # the window comes back (``changeEvent``).
            self._sheet_strip_pending = True
            return
        self._sheet_strip_pending = False
        comps = getattr(self.viewport.scene, "compositions", None) or []
        if not comps:
            self._strip_sheets = []
            tabs.set_show_new(True)
            tabs.refresh([], None)
            return
        comp = getattr(getattr(self, "_composer", None), "comp", None)
        if comp is not None and comp in comps:
            last = comps.index(comp)
        else:
            last = min(max(getattr(self, "_last_sheet", 0), 0), len(comps) - 1)
        self._last_sheet = last
        self._strip_sheets = [last]
        tabs.set_show_new(False)
        tabs.refresh([comps[last].name], None)

    def sync_covered_paint(self) -> None:
        """No painting at all while the composer covers this window, one
        whole repaint when it comes back. A covered window's repaints wait
        on the compositor (~1 s each under XWayland), and a sheet's first
        render repainted the toolbars and panels here six times: 6 s to
        open a sheet of the final plaza, 0.7 s of it work (19-11)."""
        covered = self._covered_by_composer()
        if covered == self.__dict__.get("_paint_held", False):
            return
        self._paint_held = covered
        self.setUpdatesEnabled(not covered)

    def update_viewport_when_seen(self) -> None:
        """Repaint the model's viewport now — or, while the composer covers
        this window, when it comes back: nobody sees it, and its repaint
        waits on the compositor (~1 s a time under XWayland, 19-11)."""
        if self._covered_by_composer():
            self._viewport_pending = True
            return
        self._viewport_pending = False
        self.viewport.update()

    def _covered_by_composer(self) -> bool:
        """The composer is the window in use and lies over (nearly) all of
        this one; side by side, on two monitors, it is not."""
        composer = getattr(self, "_composer", None)
        if (composer is None or not composer.isVisible()
                or composer.isMinimized() or not composer.isActiveWindow()
                or self.isActiveWindow()):
            return False
        if self.isMinimized() or not self.isVisible():
            return True
        mine = self.frameGeometry()
        over = mine.intersected(composer.frameGeometry())
        area = mine.width() * mine.height()
        return area > 0 and over.width() * over.height() >= 0.9 * area

    def _to_sheets(self) -> None:
        comps = getattr(self.viewport.scene, "compositions", None) or []
        if not comps:
            self._show_new_sheet()
            return
        last = min(max(getattr(self, "_last_sheet", 0), 0), len(comps) - 1)
        self._show_sheet(last)

    def _show_strip_sheet(self, k: int) -> None:
        """A sheet tab of THIS strip (it shows only the last sheet)."""
        sheets = getattr(self, "_strip_sheets", None) or []
        self._show_sheet(sheets[k] if 0 <= k < len(sheets) else k)

    def _strip_sheet_menu(self, k: int, pos) -> None:
        sheets = getattr(self, "_strip_sheets", None) or []
        self._sheet_tab_menu(sheets[k] if 0 <= k < len(sheets) else k, pos)

    def _show_model(self) -> None:
        from views.composer import bring_to_front
        bring_to_front(self)
        self._refresh_sheet_tabs()

    def _show_sheet(self, index: int) -> None:
        """A sheet tab: the composer opens on that sheet. This window keeps
        showing the model, so its own strip snaps back to «Model»."""
        self._last_sheet = index
        self._on_open_composer()
        self._composer.show_sheet(index)
        self._refresh_sheet_tabs()

    def _show_new_sheet(self) -> None:
        """The «+» tab: the composer on a NEW sheet. A document without
        sheets gets its first one just by opening the composer."""
        comps = getattr(self.viewport.scene, "compositions", None) or []
        had = len(comps)
        self._on_open_composer()
        if len(self.viewport.scene.compositions) == had:
            self._composer._on_comp_add()
        self._composer.show_sheet(len(self.viewport.scene.compositions) - 1)
        self._refresh_sheet_tabs()

    def _on_standard_view(self, key: str) -> None:
        """A standard view (Views bar, Ctrl+1…7) in the view being worked
        in; one of several extra views takes it as its cell's view."""
        vp = self._active_view()
        if vp is not self.viewport:
            grid = self._doc.view_grid
            cell = next(c for c in grid.cells if c.viewport is vp)
            cell.pick_view(key)
            self._sync_projection_buttons(vp.camera.projection_mode())
            return
        if key == "iso":
            self.viewport.camera.snap_iso()
            # The turn is about the camera's own target: after Walk or Look
            # Around that sits half a metre before the eyes, and the model
            # swung out of sight (#1181). Framed then — only then, so a
            # zoom on a detail survives the Iso.
            bounds = self._extents_bounds()
            if bounds is not None and not self._box_in_view(*bounds):
                self.viewport.camera.fit_box(bounds[0], bounds[1])
        else:
            self.viewport.camera.set_view(key)
        self.viewport.update()

    def _box_in_view(self, lo, hi) -> bool:
        """Whether the main view still shows the model's box ``lo``–``hi``
        well enough to keep the zoom: the camera turns about a point in
        it (a zoom on a detail), or the box's middle is on the picture.
        A corner peeping in at the edge does not count — after Walk the
        Iso showed one, half a metre from the eyes."""
        vp = self.viewport
        t = vp.camera.target
        if (lo.x() <= t.x() <= hi.x() and lo.y() <= t.y() <= hi.y()
                and lo.z() <= t.z() <= hi.z()):
            return True
        px = vp._world_to_pixel((lo + hi) * 0.5)
        return (px is not None and 0 <= px[0] <= vp.width()
                and 0 <= px[1] <= vp.height())

    def _on_terrain_profile(self) -> None:
        """Show the profile dock and profile the current selection (Track G)."""
        self.profile_dock.show()
        self.profile_dock.raise_()
        self.profile_dock.compute_from_selection()

    def on_viewport_hover(self, screen_x: float, screen_y: float) -> None:
        """Plan→profile link: mark the station of the route point under the
        cursor in the open profile (Track G)."""
        if self.profile_dock.isVisible():
            self.profile_dock.indicate_at_screen(screen_x, screen_y)

    # ---- Terrain-surface fill (Track G) -------------------------------------
    def _surface_dem(self, datum):
        """Shared DEM sampler for surface fills, rebuilt when the datum changes."""
        if getattr(self, "_surf_sampler", None) is not None \
                and self._surf_datum is datum:
            return self._surf_sampler
        from georef.dem import DEMSampler
        self._surf_sampler = DEMSampler(datum, parent=self)
        self._surf_datum = datum
        self._surf_sampler.changed.connect(self._rebuild_surfaces)
        self._surf_sampler.changed.connect(self._build_terrain)
        return self._surf_sampler

    def _on_set_surface(self, mode) -> None:
        from georef.geopath import GeoPath
        from core.history import SetGeoPathSurfaceCommand
        paths = [p for p in self.viewport.scene.selection
                 if isinstance(p, GeoPath) and len(p.points) >= 3]
        if not paths:
            return
        self.viewport.history.execute(SetGeoPathSurfaceCommand(paths, mode))
        self._rebuild_surfaces()

    def _rebuild_surfaces(self) -> None:
        """(Re)compute the 3D triangles of every surfaced path from the DEM."""
        from georef.surface import build_surface
        scene = self.viewport.scene
        datum = getattr(scene, "georef", None)
        surfaced = [p for p in scene.geo_paths if getattr(p, "surface", None)]
        if datum is None:
            for p in surfaced:
                p._surface_tris = None
            self.viewport.update()
            return
        sampler = self._surface_dem(datum)
        area = None
        for p in surfaced:
            xs = [pt.x() for pt in p.points]
            ys = [pt.y() for pt in p.points]
            lo = self._local_to_ll(datum, min(xs), min(ys))
            hi = self._local_to_ll(datum, max(xs), max(ys))
            sampler.ensure_area(min(lo[0], hi[0]), min(lo[1], hi[1]),
                                max(lo[0], hi[0]), max(lo[1], hi[1]))
            p._surface_tris = build_surface(p, sampler, datum)
        self.viewport.update()

    @staticmethod
    def _local_to_ll(datum, x, y):
        from PySide6.QtGui import QVector3D
        lat, lon, _ = datum.local_to_geodetic(QVector3D(x, y, 0.0))
        return lat, lon

    def _on_surfaces_scene_changed(self) -> None:
        """Re-drape surfaced paths when their nodes move (version bump)."""
        if any(getattr(p, "surface", None) for p in self.viewport.scene.geo_paths):
            self._rebuild_surfaces()

    # ---- 3D terrain (Track G, G2 full) --------------------------------------
    @property
    def _terrain_on(self) -> bool:
        """Whether the 3D terrain is on — the document's say, kept with its
        base map (``TileLayer.terrain3d``) and saved with it, so a project
        reopens as it was left and each tab keeps its own. Without a base
        map yet, the window remembers the wish for the one to come."""
        layer = self._terrain_layer()
        if layer is not None:
            return bool(getattr(layer, "terrain3d", False))
        return bool(self.__dict__.get("_terrain_wish", False))

    @_terrain_on.setter
    def _terrain_on(self, on: bool) -> None:
        self.__dict__["_terrain_wish"] = bool(on)
        layer = self._terrain_layer()
        if layer is not None:
            layer.terrain3d = bool(on)

    def _terrain_layer(self):
        vp = self.__dict__.get("viewport") or getattr(self, "viewport", None)
        scene = getattr(vp, "scene", None)
        return getattr(scene, "tile_layer", None)

    def set_terrain_enabled(self, on: bool) -> None:
        self._terrain_on = on
        if on:
            terrain = getattr(self.viewport.scene, "terrain", None)
            if terrain is not None and not getattr(terrain, "visible", True):
                terrain.visible = True      # hidden by a scene: just show it
                self.viewport.update()
                return
            self._build_terrain()
        else:
            self.viewport.scene.terrain = None
            self.viewport.upload_terrain(None)
            self.viewport.update()

    @staticmethod
    def _capture_bbox(layer):
        """Local-metre bounding box ``(minx, miny, maxx, maxy)`` of the capture
        patches — the area the 3D terrain should cover."""
        patches = getattr(layer, "patches", None) or [(0, 0, layer.radius_m,
                                                        layer.radius_m)]
        minx = min(cx - hw for cx, cy, hw, hh in patches)
        maxx = max(cx + hw for cx, cy, hw, hh in patches)
        miny = min(cy - hh for cx, cy, hw, hh in patches)
        maxy = max(cy + hh for cx, cy, hw, hh in patches)
        return minx, miny, maxx, maxy

    def _build_terrain(self) -> None:
        """(Re)build the 3D terrain from the DEM + base-map tiles (async-ready)."""
        if not getattr(self, "_terrain_on", False):
            return
        from georef.terrain import build_mosaic, build_terrain
        from georef.surface import ground_reference
        scene = self.viewport.scene
        datum = getattr(scene, "georef", None)
        layer = getattr(scene, "tile_layer", None)
        if datum is None or layer is None:
            return
        sampler = self._surface_dem(datum)
        zoom = layer.zoom
        # The terrain covers the captured area (the drawn patches' bounding box),
        # not a fixed square — so the 3D matches what you captured.
        bbox = self._capture_bbox(layer)
        minx, miny, maxx, maxy = bbox
        lo = self._local_to_ll(datum, minx, miny)
        hi = self._local_to_ll(datum, maxx, maxy)
        sampler.ensure_area(min(lo[0], hi[0]), min(lo[1], hi[1]),
                            max(lo[0], hi[0]), max(lo[1], hi[1]))
        self.viewport.prefetch_tiles(layer.source, layer.flat_tiles(datum), zoom)
        # When a survey has already fixed the scene's vertical zero, the DEM
        # terrain must use the SAME zero or the two grounds render tens of
        # metres apart. (They still differ by the geoid/ellipsoid separation —
        # that gap is real, not a bug, and is why elevations are labelled with
        # where they came from.)
        ground = float(datum.alt) if datum.alt else ground_reference(sampler, datum)
        if ground is None:
            return                         # DEM not ready — retry on changed
        terrain = build_terrain(datum, sampler, ground, bbox, zoom=zoom)
        if terrain is None:
            return                         # DEM grid not fully loaded yet
        first = scene.terrain is None
        terrain.texture_image = build_mosaic(terrain, layer.images)
        # An async rebuild keeps the visibility a scene may have set.
        terrain.visible = True if first else bool(
            getattr(scene.terrain, "visible", True))
        scene.terrain = terrain
        self.viewport.upload_terrain(terrain)
        # Frame the terrain only the first time it appears (not on async rebuilds).
        if first:
            mn, mx = terrain.bounds()
            if mn is not None:
                self.viewport.camera.set_view("iso")
                self.viewport.camera.fit_to(mn, mx)
        self.viewport.update()

    def _on_select_all(self) -> None:
        """Select every entity (Ctrl+A) — edges (soft included), faces, groups,
        dimensions and, in the model, the construction guides. The safe way to rotate/move/scale a WHOLE model: a
        window box-select that misses one protruding piece leaves it behind
        and the transform warps the boundary (the sigue.igz report)."""
        sel = self.viewport.scene.selection
        sel.clear()
        sel.update(self.viewport.scene.edges)
        sel.update(self.viewport.scene.faces)
        ctx = self.viewport.scene.edit_group
        # Inside a group, "everything" is what the group holds: its loose
        # geometry (above) and its children — never the model around it.
        sel.update(self.viewport.scene.groups if ctx is None
                   else (getattr(ctx, "children", None) or []))
        sel.update(getattr(self.viewport.scene, "dimensions", []))
        if ctx is None:
            # Guides belong to the model, not to a group (#627); the ones a
            # click could not pick stay out.
            scene = self.viewport.scene
            sel.update(g for g in getattr(scene, "guides", [])
                       if scene.entity_selectable(g))
        # Bump the version and say so: the GL colour caches are keyed on it
        # and Entity Info listens for it, so a selection made behind
        # Scene.select()'s back left the status bar counting entities the
        # viewport drew unselected and the tray called "nothing selected"
        # (issue #38). Everything else goes through Scene.select(); this
        # one builds the set by hand because "all" is four sources.
        self.viewport.scene.version += 1
        self.viewport.notify_scene_changed()
        self.statusBar().showMessage(
            tr("Selected everything ({n} entities)", n=len(sel)), 2500)

    def _on_invert_selection(self) -> None:
        """Select what is not selected, drop what is (Ctrl+Shift+I) — see
        ``Scene.invert_selection`` for what counts."""
        n = self.viewport.scene.invert_selection()
        self.viewport.notify_scene_changed()
        self.statusBar().showMessage(
            tr("Selection inverted ({n} entities)", n=n), 2500)

    def _on_select_none(self) -> None:
        """Deselect everything (Ctrl+T), the counterpart of Select All
        (Ctrl+A). Emptying the selection is a change of what is shown, not
        of the document, so the drawing is not marked unsaved (issue #38)."""
        n = len(self.viewport.scene.selection)
        self.viewport.scene.clear_selection()
        self.viewport.notify_scene_changed()
        self.statusBar().showMessage(
            tr("Selection cleared ({n} entities)", n=n), 2500)

    # ---- Undo / redo --------------------------------------------------------
    def _on_undo(self) -> None:
        # A tool in the middle of something answers Ctrl+Z first: the Line
        # steps its chain back one vertex instead of staying anchored to
        # the end of the segment just undone (#175).
        tool = self.viewport.active_tool
        handler = getattr(tool, "on_undo", None)
        if callable(handler) and handler(self.viewport):
            inference = getattr(self.viewport, "inference", None)
            if inference is not None:
                inference.clear_references()
            self.viewport.notify_scene_changed()
            return
        if self.viewport.history.undo():
            inference = getattr(self.viewport, "inference", None)
            if inference is not None:
                inference.clear_references()
            self.viewport.notify_scene_changed()

    def _on_redo(self) -> None:
        # The same first refusal as undo: Push/Pull ends a drag whose staged
        # preview sits in the model, so the redo lands on the clean one.
        tool = self.viewport.active_tool
        handler = getattr(tool, "on_redo", None)
        if callable(handler) and handler(self.viewport):
            inference = getattr(self.viewport, "inference", None)
            if inference is not None:
                inference.clear_references()
            self.viewport.notify_scene_changed()
            return
        if self.viewport.history.redo():
            inference = getattr(self.viewport, "inference", None)
            if inference is not None:
                inference.clear_references()
            self.viewport.notify_scene_changed()

    # ---- File handling ------------------------------------------------------
    # ---- The document's camera (issue #60) ---------------------------------
    _CAMERA_FIELDS = ("distance", "yaw", "pitch", "fov_deg", "perspective",
                      "two_point")

    def _camera_dict(self, vp=None) -> dict:
        """The live camera as the document keeps it (the .skp format
        saves the camera in the file too; @pacaeiro, issue #60).

        A camera that is not a real pose (NaN or inf) is not written: the
        save refused the whole document over it and the user's work could
        not be saved (#383). The document keeps the view it had."""
        vp = vp or self.viewport
        cam = vp.camera
        if not cam.is_finite():
            return getattr(vp.scene, "camera_home", None)
        t = cam.target
        out = {"target": [float(t.x()), float(t.y()), float(t.z())]}
        for k in self._CAMERA_FIELDS:
            out[k] = getattr(cam, k)
        lens = cam.lens_dict()
        if lens:
            out["lens"] = lens
        return out

    def _apply_camera_home(self) -> None:
        """Look at what the document's author was looking at; a document
        from before the camera was saved keeps the view as it is."""
        self._apply_camera_dict(getattr(self.viewport.scene, "camera_home", None))

    def _apply_camera_dict(self, home) -> None:
        """Put the camera where :meth:`_camera_dict` found it."""
        if not isinstance(home, dict):
            return
        cam = self.viewport.camera
        t = home.get("target")
        if isinstance(t, (list, tuple)) and len(t) == 3:
            from PySide6.QtGui import QVector3D
            cam.target = QVector3D(*[float(v) for v in t])
        for k in self._CAMERA_FIELDS:
            if k in home:
                try:
                    setattr(cam, k, type(getattr(cam, k))(home[k]))
                except (TypeError, ValueError):
                    pass
        cam.apply_lens(home.get("lens"))
        self.viewport.update()

    #: The angles the field of view may take — the camera's own range
    #: (``core.camera.FOV_RANGE``), down to 1° for a long lens.
    from core.camera import FOV_RANGE

    def set_field_of_view(self, degrees: float) -> bool:
        """Give the perspective camera a new angle of view. The eye stays
        where it is, so a wider angle takes more in around the same point.
        A parallel view has no angle — there it would only zoom — so it is
        refused with a word in the status bar."""
        vp = self._active_view()         # with several views, the active one
        cam = vp.camera
        if not cam.perspective:
            self.statusBar().showMessage(tr(
                "Field of view applies to perspective; switch to "
                "Perspective first."), 5000)
            return False
        lo, hi = self.FOV_RANGE
        cam.fov_deg = float(min(hi, max(lo, degrees)))
        vp.update()
        return True

    def _ask_field_of_view(self) -> None:
        cam = self._active_view().camera
        if not cam.perspective:
            self.set_field_of_view(cam.fov_deg)     # says why, changes nothing
            return
        from PySide6.QtWidgets import QInputDialog
        lo, hi = self.FOV_RANGE
        value, ok = QInputDialog.getDouble(
            self, tr("Field of view"),
            tr("Field of view in degrees (1–120):"),
            float(cam.fov_deg), lo, hi, 1)
        if ok:
            self.set_field_of_view(value)

    # ---- Camera ▸ Camera from Photo (core/photo_match.py) ---------------------
    def _on_camera_from_photo(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, tr("Camera from Photo"), "",
            tr("Photos") + " (*.jpg *.jpeg *.png *.tif *.tiff *.bmp *.webp)")
        if path:
            self.start_camera_from_photo(path)

    def start_camera_from_photo(self, path: str):
        """A new scene for the photo at ``path``, shown with the photo
        behind the model, and its lines ready to drag. The scene, or
        ``None`` when the photo could not be read."""
        from pathlib import Path
        from core.history import AddSceneCommand
        from core.photo_match import load_photo
        from core.saved_views import SavedView
        try:
            pm = load_photo(path)
        except OSError:
            QMessageBox.warning(self, tr("Camera from Photo"), tr(
                "Could not open {name} as a photo.", name=Path(path).name))
            return None
        vp = self.viewport
        scene = vp.scene
        taken = {v.name for v in scene.saved_views}
        base = Path(path).stem or tr("Photo")
        name, n = base, 2
        while name in taken:
            name, n = f"{base} {n}", n + 1
        view = SavedView.capture(name, scene, vp.camera)
        view.photo = pm
        panel = self.tray.scenes
        panel._begin_own()
        vp.history.execute(AddSceneCommand(view))
        panel.select_view(view)
        panel._touch()
        vp.enter_photo(view)
        view.take_camera(vp.camera)
        row = getattr(self, "_scene_tabs", None)
        if row is not None:
            row.mark_view(view)
        self.edit_photo_lines(view)
        return view

    #: Set once the Camera from Photo toolbar has had its first place.
    _PHOTO_TOOLBAR_PLACED = "ui/placed/photo_match_toolbar"

    def _on_photo_toolbar_shown(self, shown: bool) -> None:
        """The first time the Camera from Photo toolbar is shown it goes
        beside the other camera buttons — right after Standard Views, in
        its row — not at the head of the top row where Qt left it. From
        then on it stays where the user puts it."""
        # Seating it shows it again: that show must not seat it again,
        # whether or not the settings could keep the mark.
        if not shown or getattr(self, "_seating_photo_toolbar", False):
            return
        st = QSettings()
        if st.value(self._PHOTO_TOOLBAR_PLACED) is not None:
            return
        st.setValue(self._PHOTO_TOOLBAR_PLACED, 1)
        # Once the window has laid its bars out: shown with the window,
        # the bars have no places yet to put it beside.
        QTimer.singleShot(0, self, self._seat_photo_toolbar_now)

    def _seat_photo_toolbar_now(self) -> None:
        if self._photo_toolbar.isHidden():
            return
        self.layout().activate()
        self._seating_photo_toolbar = True
        try:
            self.seat_photo_toolbar()
        finally:
            self._seating_photo_toolbar = False

    def seat_photo_toolbar(self) -> None:
        """Put the Camera from Photo toolbar right after Standard Views,
        in the same row (or at the end of the top area without it)."""
        tb = self._photo_toolbar
        anchor = self.toolbars.get("views")
        area = (self.toolBarArea(anchor) if anchor is not None
                and not anchor.isHidden() else Qt.TopToolBarArea)
        self.removeToolBar(tb)
        if anchor is None or anchor.isHidden():
            self.addToolBar(area, tb)
            tb.show()
            return
        vertical = area in (Qt.LeftToolBarArea, Qt.RightToolBarArea)
        key = self._toolbar_seat_key(vertical)
        bars = sorted((b for b in self.findChildren(QToolBar)
                       if b.parent() is self and b is not tb
                       and not b.isHidden() and not b.isFloating()
                       and self.toolBarArea(b) == area), key=key)
        after = bars[bars.index(anchor) + 1:] if anchor in bars else []
        nxt = after[0] if after else None
        if nxt is None:
            self.addToolBar(area, tb)
        elif self.toolBarBreak(nxt):
            # The anchor ends its row: ours ends it too, and the next row
            # keeps its break.
            self.insertToolBar(nxt, tb)
            self.removeToolBarBreak(tb)
            self.insertToolBarBreak(nxt)
        else:
            self.insertToolBar(nxt, tb)
        tb.show()
        QTimer.singleShot(0, self, self._pack_toolbars)
        # After the repack: a full row leaves only its first button and
        # the rest behind the overflow arrow.
        QTimer.singleShot(0, self, lambda: self._give_photo_toolbar_room(0))

    def _photo_toolbar_cramped(self) -> bool:
        tb = self._photo_toolbar
        if tb.isHidden() or tb.isFloating():
            return False
        vertical = self.toolBarArea(tb) in (Qt.LeftToolBarArea,
                                            Qt.RightToolBarArea)
        hint = tb.sizeHint()
        have = tb.height() if vertical else tb.width()
        need = hint.height() if vertical else hint.width()
        return have + 2 < need

    def _give_photo_toolbar_room(self, step: int) -> None:
        """The Camera from Photo toolbar squeezed into a full row: to the
        end of the last row of its area (step 0), then to a row of its own
        (step 1) — its three buttons always in sight."""
        if step > 1 or not self._photo_toolbar_cramped():
            return
        tb = self._photo_toolbar
        area = self.toolBarArea(tb)
        self._seating_photo_toolbar = True
        try:
            self.removeToolBar(tb)
            if step == 1:
                self.addToolBarBreak(area)
            self.addToolBar(area, tb)
            tb.show()
        finally:
            self._seating_photo_toolbar = False
        QTimer.singleShot(0, self,
                          lambda: self._give_photo_toolbar_room(step + 1))

    def _photo_scene_in_reach(self):
        """The photo scene Edit and Reset act on: the one shown with its
        photo, else the one selected in Scenes; ``None`` without one."""
        vp = self.viewport
        view = vp.photo_view
        if view is None:
            cur = self.tray.scenes.current_view()
            if cur is not None and getattr(cur, "photo", None) is not None:
                view = cur
        if (view is None or getattr(view, "photo", None) is None
                or view not in vp.scene.saved_views):
            return None
        return view

    def _sync_photo_menu(self) -> None:
        on = self._photo_scene_in_reach() is not None
        self._act_edit_photo_lines.setEnabled(on)
        self._act_reset_photo_lines.setEnabled(on)

    def reset_photo_lines(self):
        """Camera ▸ Camera from Photo ▸ Reset Photo Lines: the lines being
        laid — or those of the photo scene in reach, opened for it — back
        where they start. The tool, or ``None``."""
        from tools.photo_match import PhotoMatchTool
        tool = self.viewport.active_tool
        if not isinstance(tool, PhotoMatchTool) or tool.done:
            tool = self.edit_photo_lines()
        if tool is not None:
            tool.reset_lines(self.viewport, "outside")
        return tool

    def photo_panel(self):
        panel = getattr(self, "_photo_panel", None)
        if panel is None:
            from views.photo_match_panel import PhotoMatchPanel
            panel = self._photo_panel = PhotoMatchPanel(self)
            self.photo_dock()
        return panel

    def photo_dock(self):
        """The side-tray tab that holds the Camera from Photo panel. Made
        once; shown only while a photo's lines are being laid."""
        dock = getattr(self, "_photo_dock", None)
        if dock is None:
            from PySide6.QtWidgets import QDockWidget, QScrollArea
            panel = self.photo_panel()
            dock = QDockWidget(tr("Camera from Photo"), self)
            dock.setObjectName("tray_photo_match")
            dock.setWindowIcon(tool_icon("photo_match"))
            # Not closed nor floated by hand: it goes when the editing ends.
            dock.setFeatures(QDockWidget.DockWidgetMovable)
            # Nor listed among Qt's own panels (right-click on a toolbar).
            dock.toggleViewAction().setVisible(False)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(panel)
            dock.setWidget(scroll)
            dock.hide()
            self._photo_dock = dock
            self._photo_dock_live = False
            self._photo_dock_prev = None
        return dock

    def show_photo_dock(self) -> None:
        """The panel's tab among the side tray's, in front — tabbed with
        Properties (or with whatever tray is open on that side)."""
        from PySide6.QtWidgets import QDockWidget
        dock = self.photo_dock()
        if getattr(self, "_photo_dock_live", False) and not dock.isHidden():
            dock.raise_()
            return
        area = self.dockWidgetArea(self.tray)
        if area == Qt.NoDockWidgetArea:
            area = Qt.RightDockWidgetArea
        mates = [d for d in self._sidebar_docks()
                 if d is not dock and not d.isHidden()
                 and self.dockWidgetArea(d) == area]
        # The tab in front now, to give it back at the end.
        self._photo_dock_prev = next(
            (d for d in mates if d.isVisible() and not d.visibleRegion()
             .isEmpty()), None)
        if self.dockWidgetArea(dock) != area:
            self.addDockWidget(area, dock)
        if mates:
            anchor = self.tray if self.tray in mates else mates[0]
            if dock not in self.tabifiedDockWidgets(anchor):
                self.tabifyDockWidget(anchor, dock)
        self._photo_dock_live = True
        self._keep_docked(dock)
        dock.setFeatures(QDockWidget.DockWidgetMovable)
        dock.show()
        dock.raise_()
        self._style_dock_tabs_soon()

    def hide_photo_dock(self) -> None:
        """The editing ended: the tab goes, and the one that was in front
        before comes back."""
        dock = getattr(self, "_photo_dock", None)
        if dock is None or not getattr(self, "_photo_dock_live", False):
            return
        self._photo_dock_live = False
        dock.hide()
        prev = getattr(self, "_photo_dock_prev", None)
        self._photo_dock_prev = None
        if prev is not None and not prev.isHidden():
            prev.raise_()
        self._style_dock_tabs_soon()

    def edit_photo_lines(self, view=None):
        """Lay the lines of the photo scene ``view`` — by default the one
        shown with its photo, else the one selected in Scenes. The tool,
        or ``None`` when there is no photo scene to edit."""
        vp = self.viewport
        if view is None:
            view = self._photo_scene_in_reach()
        if (view is None or getattr(view, "photo", None) is None
                or view not in vp.scene.saved_views):
            self.statusBar().showMessage(tr(
                "Show or select a scene made from a photo first."), 3500)
            return None
        if vp.photo_view is not view:
            self.tray.scenes.show_view(view, animate=False)
        from tools.photo_match import PhotoMatchTool
        tool = PhotoMatchTool(view, on_done=lambda: self._activate_tool(
            "select"))
        vp.set_active_tool(tool)
        self.photo_panel().bind(tool, vp)
        for action in self._tool_actions.values():
            if action.isChecked():
                action.setChecked(False)
        self._tool_label.setText(tr("Tool: {name}", name=tr(tool.name)))
        self._refresh_vcb()
        self._update_status_hint()
        vp.setFocus(Qt.OtherFocusReason)
        return tool

    def _show_camera_settings(self):
        """Camera ▸ Camera Settings…: one window, kept, raised if open —
        on the live view (it stops editing a scene, if it was)."""
        dlg = getattr(self, "_camera_settings", None)
        if dlg is None:
            from views.camera_panel import CameraSettingsDialog
            dlg = self._camera_settings = CameraSettingsDialog(self)
        dlg.stop_editing_scene()
        dlg.present()               # whole, in the middle of the screen
        return dlg

    def edit_scene_camera(self, view) -> None:
        """A scene's right-click ▸ Camera Settings…: show the scene and
        open the camera settings on it — what is changed there is kept in
        the scene."""
        if view is None:
            return
        # At once, with no glide: the camera still moving would read as the
        # view moved by other means, which ends the editing of the scene.
        self.tray.scenes.show_view(view, animate=False)
        row = getattr(self, "_scene_tabs", None)
        if row is not None:
            row.mark_view(view)
        dlg = self._show_camera_settings()
        dlg.refresh()
        dlg.edit_scene(view)

    def _reset_camera_home(self) -> None:
        """A new drawing opens on the default view (iso, 20 m out), not on
        wherever the previous one was left (issue #60)."""
        from core.camera import OrbitCamera
        fresh = OrbitCamera()
        cam = self.viewport.camera
        cam.target = fresh.target
        for k in self._CAMERA_FIELDS:
            setattr(cam, k, getattr(fresh, k))
        cam.reset_lens()
        cam.composition_guide = None        # nor the last one's guides
        cam.composition_turn = 0
        self.viewport.update()

    @staticmethod
    def _new_window_command() -> list[str]:
        """How to start another IngeTrazo from this one. Each package needs
        its own way: the AppImage's mount and the Flatpak sandbox both go
        away with the process that owns them, so the new window must get
        its own rather than run from ours."""
        import os
        import sys
        from core.paths import app_root, is_frozen
        flag = "--new-window"        # skip the single-instance handover
        if os.environ.get("APPIMAGE"):
            return [os.environ["APPIMAGE"], flag]
        if os.environ.get("FLATPAK_ID"):
            return ["flatpak-spawn", "ingetrazo", flag]
        if is_frozen():
            return [sys.executable, flag]
        return [sys.executable, str(app_root() / "main.py"), flag]

    # ---- Documents: one project per tab (#1066, views/documents.py) ---------
    # What the window kept for its single document now lives on the active
    # Document; these properties keep the old names reading and writing it,
    # so the code that predates tabs — and the extensions — act on the
    # project in front without knowing tabs exist.
    def _doc_attr(name):  # noqa: N805 — a helper run in the class body
        def get(self):
            doc = self.__dict__.get("_doc")
            return getattr(doc, name) if doc is not None else None

        def put(self, value):
            setattr(self._doc, name, value)
        return property(get, put)

    _current_path = _doc_attr("path")
    _import_name = _doc_attr("import_name")
    _saved_content = _doc_attr("saved_content")
    _autosaved_version = _doc_attr("autosaved_version")
    _composer = _doc_attr("composer")
    _last_sheet = _doc_attr("last_sheet")
    del _doc_attr

    # What the code and the extensions call the viewport is the view in front
    # of the active project, which an extension may have assigned (a split
    # pane, perhaps on a scene of its own). ``Document.viewport`` never moves:
    # saving, the unsaved-changes state and closing go by that one (#1106).
    @property
    def viewport(self):
        doc = self.__dict__.get("_doc")
        if doc is None:
            return None
        return doc.front_view if doc.front_view is not None else doc.viewport

    @viewport.setter
    def viewport(self, view) -> None:
        # A project's own viewport ends the replacement in ITS project,
        # whichever tab is in front: it never becomes another project's.
        for doc in self._documents:
            if doc.viewport is view:
                doc.front_view = None
                return
        self._doc.front_view = view

    #: The active project changed (another tab, or the one in front was
    #: closed); panels that keep something of the document refresh.
    documentChanged = Signal()

    def documents(self) -> list:
        """The open projects, in tab order."""
        bar = self.__dict__.get("_project_tabs")
        if bar is None:
            return list(self._documents)
        return bar.documents()

    def active_document(self):
        return self._doc

    def all_viewports(self) -> list:
        return [d.viewport for d in self._documents if d.viewport is not None]

    def shown_viewports(self) -> list:
        """The views the project in front shows now: its own, and the
        others of a layout of several views (views/multi_view.py)."""
        doc = self.__dict__.get("_doc")
        if doc is None or doc.viewport is None:
            return []
        out = [doc.viewport]
        grid = getattr(doc, "view_grid", None)
        if grid is not None and grid.is_enabled():
            out += [v for v in grid.visible_extras() if v not in out]
        front = self.viewport
        if front is not None and front not in out:
            out.append(front)
        return out

    def _make_viewport(self):
        """A viewport for a project, set up the way the window's first one
        always was."""
        vp = Viewport(self._doc_stack)
        try:                                        # issue #56
            vp.history.max_steps = int(_gs.value("undo_steps", 200))
        except (TypeError, ValueError):
            vp.history.max_steps = 200
        # The extensions' overlays, snap providers and pickables are the
        # same lists in every viewport: what an extension registered once
        # works in every tab, the ones opened later included.
        shared = self.__dict__.get("_ext_shared")
        if shared is None:
            shared = self._ext_shared = {
                "_ext_overlays": vp._ext_overlays,
                "_ext_snap_providers": vp._ext_snap_providers,
                "_ext_pickables": getattr(vp, "_ext_pickables", []),
                "_ext_mesh_overlays": getattr(vp, "_ext_mesh_overlays", []),
                "_ext_moving": getattr(vp, "_ext_moving", [])}
        for name, value in shared.items():
            setattr(vp, name, value)
        if not self._documents or self._documents[0].viewport is None:
            vp.glReady.connect(self._on_gl_ready)   # once: the first one
        return vp

    def _wire_viewport(self, vp) -> None:
        """Connect a project's viewport to the window's panels and status
        bar. Every viewport gets the same connections; each answers only
        while its project is the one in front."""
        def live(fn):
            return lambda *a: fn(*a) if vp is self.viewport else None
        vp.projectionChanged.connect(live(self._sync_projection_buttons))
        # A trackpad's smart zoom (PR #788), on every project's view.
        vp.smartZoomRequested.connect(live(lambda: self._on_smart_zoom()))
        for name in ("tray", "bim_tray", "georef_tray", "project_browser",
                     "layers_dock", "scenes_dock", "variables_dock",
                     "layers_toolbar", "components_toolbar",
                     "profile_dock"):
            panel = getattr(self, name, None)
            if panel is not None:
                vp.sceneVersionChanged.connect(
                    live(lambda _v, p=panel: p.on_scene_changed()))
        vp.sceneVersionChanged.connect(
            live(lambda _v: self._on_surfaces_scene_changed()))
        vp.sceneVersionChanged.connect(
            live(lambda _v: self._on_soften_scene_changed()))
        # The button of the section box says what undo, a scene or a file
        # just did to it.
        vp.sceneVersionChanged.connect(
            live(lambda _v: self._sync_section_box_actions()))
        vp.sceneVersionChanged.connect(
            live(lambda _v: self.styles_panel.sync_section_fills()))
        vp.tilesChanged.connect(live(lambda: self._build_terrain()))
        vp.valueBufferChanged.connect(live(self._on_value_buffer))
        vp.measurementChanged.connect(
            live(lambda text: self._queue_status_text("measurement", text)))
        vp.coordinateChanged.connect(
            live(lambda text: self._queue_status_text("coordinate", text)))
        vp.sceneVersionChanged.connect(live(self._on_scene_version_changed))
        # The extensions' «the document changed» calls (ExtensionApp).
        for fn in self.__dict__.get("_doc_change_hooks", ()):
            vp.sceneVersionChanged.connect(live(lambda _v, f=fn: f()))
        # The view's edges place the sidebar handles; a tray tab is dropped
        # on it.
        vp.installEventFilter(self)
        vp.setAcceptDrops(True)

    def _doc_is_blank(self, doc=None) -> bool:
        """An untitled project nobody has touched — no file, no import, no
        change, nothing to undo or redo. Opening a file there takes its
        place instead of a new tab, so with one tab everything goes as it
        did before tabs."""
        doc = doc or self._doc
        vp = doc.viewport
        if doc.path is not None or doc.import_name or vp is None:
            return False
        if doc.front_view is not None:
            return False    # what would replace it would land on that view
        hist = vp.history
        if hist.undo_stack or hist.redo_stack:
            return False
        scene = vp.scene
        return scene.content_version == doc.saved_content

    def _free_untitled_no(self) -> int:
        """The lowest untitled auto-save slot no open project writes and
        no earlier session left behind."""
        from core import autosave
        used = {d.untitled_no for d in self._documents}
        n = 1
        while n in used or (n > 1 and autosave.pending(None, untitled=n)):
            n += 1
        return n

    def _new_document(self, activate: bool = True):
        """A new, empty project in a tab of its own, right of the active
        one; shown at once unless ``activate`` is False."""
        from views.documents import Document
        doc = Document()
        doc.untitled_no = self._free_untitled_no()
        doc.viewport = self._make_viewport()
        self._wire_viewport(doc.viewport)
        self._doc_stack.addWidget(doc.viewport)
        self._documents.append(doc)
        bar = self._project_tabs
        bar.add(doc, bar.index_of(self._doc) + 1)
        doc.saved_content = doc.viewport.scene.content_version
        # A new viewport binds the units to its own scene: the one in front
        # keeps them until the switch.
        from core import units as _units
        _units.bind_scene(self.viewport.scene)
        self._update_tab(doc)
        if activate:
            self.activate_document(doc)
        return doc

    def _start_blank_document(self, template=None) -> None:
        """What a new drawing starts with: the units for new documents,
        the scale figure, the default view, a clean title — or what the
        ready-made ``template`` says instead (#221)."""
        from core import templates
        self.viewport.inference.reset()
        self._forget_coordinate()
        self._reset_camera_home()
        if template is None:
            self._apply_new_document_units()
        else:
            from core import units as _units
            scene = self.viewport.scene
            _units.apply_units(scene, templates.units_of(template))
            templates.apply_builtin(scene, template)
            cam = self.viewport.camera
            for k, v in templates.camera_of(template).items():
                setattr(cam, k, v)
        self._insert_scale_figure(templates.wants_figure(template))
        # Still untouched: opening a file there takes its place.
        self._doc.saved_content = self.viewport.scene.content_version
        self.viewport.notify_scene_changed()
        self._sync_style_menu()
        self._sync_section_menu()
        self._update_title()

    def _step_document(self, step: int) -> None:
        nxt = self._project_tabs.neighbour(self._doc, step)
        if nxt is not None:
            self.activate_document(nxt)

    def _ctrl_tab(self, step: int) -> None:
        if len(self._documents) > 1:
            self._step_document(step)
        else:
            self._to_sheets()

    def command_search_area(self):
        """Where the command search box fits (views/command_search.py):
        the viewport in front, not the project tabs above it."""
        return self.viewport

    def _on_new_tab(self) -> None:
        """The «+» of the project tabs, double-clicking their empty strip,
        New in a tab's menu: always a tab of its own — clicking «+» on an
        untouched Untitled made nothing appear (File ▸ New starts that one
        over instead)."""
        if self._workspace is not None and hasattr(self._workspace, "new"):
            self._workspace.new()
            return
        self.viewport.end_group_edit()
        if self._empty_on:                  # the blank one behind: it
            self._leave_empty_area()
            self._start_document()
            return
        self._new_document()
        self._start_document()

    def activate_document(self, doc, closing: bool = False) -> None:
        """Bring ``doc``'s tab to the front. The tool in hand is dropped and
        an open group is left in the project left behind; the panels, the
        menus and the title follow the one in front. ``closing``: the one
        left behind is about to go, so no hover picture is taken of it."""
        if doc is None or doc not in self._documents:
            return
        bar = self._project_tabs
        if doc is self._doc:
            bar.set_current(doc)
            return
        if self._workspace is not None:
            # An extension's workspace holds the window: stay on it.
            bar.set_current(self._doc)
            return
        self._leave_document(self._doc, picture=not closing)
        self._doc = doc
        self._doc_stack.setCurrentWidget(doc.slot_widget())
        bar.set_current(doc)
        self._enter_document(doc)

    def _leave_document(self, doc, picture: bool = True) -> None:
        vp = doc.viewport
        if vp is None:
            return
        # A walk or a game ends here, while its project is still the one in
        # front: what it draws is on lists every tab shares, and the engineer
        # went on walking in the next one (16-12).
        for view in self.shown_viewports():
            session = getattr(view, "_interactive_session", None)
            if session is not None:
                session.end("left")
        try:
            if doc.front_view is not None:
                doc.front_view.set_active_tool(None)
            vp.set_active_tool(None)
            vp.end_group_edit()
        except RuntimeError:            # its widget is already gone
            return
        vp._last_pos = None
        # The picture draws a whole frame again — seconds and ~650 MB of
        # draw caches on the SPR the first time: never on the way out of a
        # tab, only when its tab is hovered (_tab_picture). None for a
        # closing tab.
        doc.thumbnail = None
        doc.picture_due = picture
        comp = doc.composer
        doc.composer_shown = bool(comp is not None and comp.isVisible())
        if doc.composer_shown:
            comp.hide()
        # Its views in windows of their own go to the back with it.
        grid = doc.view_grid
        if grid is not None:
            grid.hide_windows()

    #: Width of the picture a tab in the back shows on hover (px).
    TAB_PREVIEW_PX = 280

    def _tab_picture(self, doc):
        """The picture of a tab in the back, drawn the first time its tab is
        hovered since it was left: nothing in it can have moved since. The
        units and axes are global, so they are its own for that one frame.
        None with the picture off in Preferences: the plain tooltip shows."""
        if str(QSettings().value("tabs/hover_picture", "1")) == "0":
            return None
        if doc.picture_due and doc.thumbnail is None \
                and doc.viewport is not None:
            doc.picture_due = False
            from core import axes as _axes
            from core import units as _units
            front = self.viewport.scene
            _units.bind_scene(doc.viewport.scene)
            _axes.sync(getattr(doc.viewport.scene, "drawing_frame", None))
            try:
                doc.thumbnail = self._tab_thumbnail(doc.viewport)
            finally:
                _units.bind_scene(front)
                _axes.sync(getattr(front, "drawing_frame", None))
        return doc.thumbnail

    def _tab_thumbnail(self, vp):
        """The frame the viewport shows, small: the picture of the project
        on hover over its tab (one frame drawn again, as the view stands)."""
        try:
            if not vp.isValid():
                return None
            img = vp.grabFramebuffer()
        except Exception:  # noqa: BLE001 — a missing picture only
            return None
        if img.isNull():
            return None
        from PySide6.QtCore import Qt as _Qt
        return img.scaledToWidth(self.TAB_PREVIEW_PX,
                                 _Qt.SmoothTransformation)

    #: Panel caches keyed by the scene's content version: two projects can
    #: be at the same number, so a switch forgets them all.
    _VERSION_CACHES = ("_in_model_cv", "_counted_version", "_drawn_signature",
                       "_swatch_sig",
                       # …and what Materials remembers of each mesh: it held
                       # a closed project's 2 722 meshes (the SPR, ~2.5 GB).
                       "_worn_by_mesh")

    def _forget_panel_caches(self) -> None:
        from PySide6.QtCore import QObject
        for obj in self.findChildren(QObject):
            d = getattr(obj, "__dict__", None)
            if not d:
                continue
            for name in self._VERSION_CACHES:
                if name in d:
                    d[name] = None

    def _enter_document(self, doc) -> None:
        vp = doc.viewport
        from core import axes as _axes
        from core import units as _units
        _units.bind_scene(vp.scene)
        _axes.sync(getattr(vp.scene, "drawing_frame", None))
        self._forget_panel_caches()
        # View preferences changed while this tab was in the back.
        from views.viewport import _load_edit_rest_mode
        vp.set_edit_rest_mode(_load_edit_rest_mode())
        self._activate_tool("select")
        self._forget_coordinate()
        self._sync_projection_buttons(vp.camera.projection_mode())
        self._sync_style_menu()
        self._sync_section_menu()
        georef = getattr(self, "georef_tray", None)
        if georef is not None:
            try:
                georef.base_map._sync_from_scene()
                georef.base_map.sync_photo_mesh()
                georef.base_map.sync_point_clouds()
            except Exception:  # noqa: BLE001 — a panel never blocks the switch
                pass
        self.viewport.notify_scene_changed()    # panels, title, extensions
        if doc.composer is not None and doc.composer_shown:
            doc.composer.show()
        if doc.view_grid is not None:
            doc.view_grid.show_windows()
        self.documentChanged.emit()
        self._refresh_scene_tabs()
        self._light_views_button()
        self.viewport.setFocus()

    # ---- every project closed: the empty area (views/empty_area.py) --------
    #: What a file dropped on the empty area may be, besides an extension's
    #: own types (``open_path``).
    OPENABLE = (".igz", ".dae", ".skp", ".dxf", ".dwg")

    def _openable_suffixes(self) -> tuple:
        extra = tuple(s for s in getattr(self, "file_openers", {})
                      if s not in self.OPENABLE)
        return self.OPENABLE + extra

    def is_empty(self) -> bool:
        """No project open: the empty area is shown."""
        return bool(self.__dict__.get("_empty_on"))

    @staticmethod
    def _project_tabs_wanted() -> bool:
        return str(QSettings().value("tabs/show_project_tabs", "1")) != "0"

    def set_project_tabs_shown(self, on: bool) -> None:
        """Window ▸ Show project tabs (Alt+T), kept for the next start. With
        them hidden the projects stay open, each key still goes through them;
        the empty area keeps its «+», the only way back from it."""
        QSettings().setValue("tabs/show_project_tabs", "1" if on else "0")
        self._sync_project_tabs_bar()

    def _sync_project_tabs_bar(self) -> None:
        self._project_tabs.setVisible(self._project_tabs_wanted()
                                      or self.is_empty())
        self._place_sidebar_handle()

    def _show_empty_area(self) -> None:
        """Every project closed: the hatched area with only «+» above —
        the tabs, the views button, the scene row, the panels and their
        handles and the sheets strip go (the panels as the user had them,
        to come back the same). The blank project waits behind."""
        if self._empty_on:
            return
        self._empty_on = True
        self._activate_tool("select")
        bar = self._project_tabs
        bar.tabs.setVisible(False)
        bar.views_button.setVisible(False)
        self._sync_project_tabs_bar()
        self._layout_picker.hide()
        self._hide_panels()
        strip = getattr(self, "_sheet_tabs", None)
        if strip is not None:
            strip.setVisible(False)
        self._doc_stack.setVisible(False)
        self._empty_area.setVisible(True)
        self.set_tool_filter(set())
        self._refresh_scene_tabs()
        self._place_sidebar_handle()
        bar.plus.setFocus()
        self._update_title()

    def _leave_empty_area(self) -> None:
        """A project comes in (+, New, Open, a dropped file): everything
        the empty area hid comes back."""
        if not self.__dict__.get("_empty_on"):
            return
        self._empty_on = False
        bar = self._project_tabs
        bar.tabs.setVisible(True)
        bar.views_button.setVisible(True)
        self._sync_project_tabs_bar()
        self.set_tool_filter(None)
        self._empty_area.setVisible(False)
        self._doc_stack.setVisible(True)
        self._show_panels_again()
        strip = getattr(self, "_sheet_tabs", None)
        if strip is not None and self._workspace is None:
            strip.setVisible(True)
        self._refresh_scene_tabs()
        self._light_views_button()
        self._place_sidebar_handle()
        self.viewport.setFocus()
        self._update_title()

    def _hide_panels(self) -> None:
        """The docks open now (either side, not floating) go, remembered
        with the tab that was in front."""
        from PySide6.QtWidgets import QDockWidget
        docks = [d for d in self.findChildren(QDockWidget)
                 if d.parent() is self and not d.isFloating()
                 and d.toggleViewAction().isChecked()]
        self._panels_hidden = (
            docks, [d for d in docks if d.isVisible()
                    and not d.visibleRegion().isEmpty()])
        for d in docks:
            d.hide()
        win = self.__dict__.get("_panels_float")
        self._float_hidden = bool(win is not None and win.isVisible())
        if self._float_hidden:
            win.hide()

    def _show_panels_again(self) -> None:
        win = self.__dict__.get("_panels_float")
        if self.__dict__.get("_float_hidden") and win is not None:
            self._float_hidden = False
            win.show()
        saved = self.__dict__.get("_panels_hidden")
        if not saved:
            return
        self._panels_hidden = None
        from shiboken6 import isValid
        docks, on_top = saved
        for d in docks:
            if isValid(d):
                d.show()
        for d in on_top:
            if isValid(d):
                d.raise_()

    # ---- one, two, three or four views of a project (views/multi_view.py) ---
    def view_layout(self) -> str:
        """The project in front's layout: ``single``, ``two``,
        ``two_wide``, ``three`` or ``four``."""
        return self._doc.view_layout

    def set_view_layout(self, key: str) -> None:
        """Show the project in front as ``key`` says; the other projects
        keep theirs. Not an edit of the document."""
        from views.multi_view import LAYOUT_KEYS
        doc = self._doc
        if key not in LAYOUT_KEYS or key == doc.view_layout:
            self._light_views_button()
            return
        grid = self._view_grid_of(doc, make=key != "single")
        if grid is None and key != "single":
            self.statusBar().showMessage(tr(
                "An extension shows its own views here: close it first."),
                5000)
            self._light_views_button()
            return
        clean = not self._is_dirty()
        doc.view_layout = key
        if grid is not None:
            grid.set_layout(key)
        if clean:
            self._saved_version = self.viewport.scene.version
        self._light_views_button()
        self._update_title()

    def _views_dict(self, doc):
        """How many views ``doc`` shows and where their lines are, for its
        file; None for one view."""
        grid = doc.view_grid
        if grid is None or doc.view_layout == "single":
            return None
        return {"layout": doc.view_layout, **grid.lines_state()}

    def _apply_views_home(self) -> None:
        """Open in the views the file was saved in; a file without them
        leaves the tab's as they are."""
        home = getattr(self.viewport.scene, "views_home", None)
        if not isinstance(home, dict) or not isinstance(home.get("layout"), str):
            return
        self.set_view_layout(home["layout"])
        grid = self._doc.view_grid
        if grid is not None and self._doc.view_layout == home["layout"]:
            grid.apply_lines_state(home)

    def _view_grid_of(self, doc, make: bool = False):
        """``doc``'s grid of views; with ``make``, made now if it has none
        — its viewport moves into it once, into the tab's slot, the way an
        extension puts its own widget there. None while an extension's
        widget holds the slot."""
        grid = doc.view_grid
        if grid is not None or not make:
            return grid
        if doc.stand_in is not None:
            return None
        from views.multi_view import ViewGrid
        self._before_viewport_moves(doc.viewport)
        grid = ViewGrid(doc.viewport)
        grid.setObjectName("view_grid")
        # A view taken to a window of its own: titled after the project,
        # and remembered with its file.
        grid.project_name = doc.display_name
        grid.detachedChanged.connect(
            lambda d=doc: self._remember_detached(d))
        doc.view_grid = grid
        self._put_in_slot(doc, None, grid)
        return grid

    def _remember_detached(self, doc) -> None:
        """Keep, by ``doc``'s file, which of its views are in windows of
        their own and where, and which view was made the main one
        (views/multi_view.py): reopening it brings them back so. A project
        never saved has nothing kept."""
        grid = getattr(doc, "view_grid", None)
        if doc.path is None:
            return
        from views.multi_view import remember_detached
        remember_detached(
            doc.path, grid.detached_state() if grid is not None else [],
            grid.main_swap_state() if grid is not None else None)

    def _restore_detached(self, doc) -> None:
        """The view of ``doc``'s file made the main one, and its views that
        were in windows of their own, out again where they were — on a
        screen still there; the others stay in the window."""
        grid = getattr(doc, "view_grid", None)
        if grid is None or doc.path is None or not grid.is_enabled():
            return
        from views.multi_view import detached_for, main_view_for
        main = main_view_for(doc.path)
        swapped = main is not None and grid.restore_main_swap(main)
        if swapped:
            self.on_active_view_changed()
        entries = detached_for(doc.path)
        if entries:
            grid.restore_detached(entries)
        if entries or main is not None:
            self._remember_detached(doc)    # what could not come back: gone

    @staticmethod
    def _before_viewport_moves(vp) -> None:
        """A viewport that changes parent gets a new GL context: its
        buffers are made again there, but it still remembers having
        uploaded the geometry and would skip it — the view came out blank.
        Forget the uploads (while the old context is still valid); the
        geometry and the undo history are not touched — nor the document's
        bakes and the pick index: redoing them cost seconds, and the extra
        views that come next share a lazy mesh's bake only while this one
        still holds it (#1092). With the contexts shared (main.py's
        ``_share_gl_contexts``) Qt keeps the context and this costs one
        upload; a QApplication made without it still gets a new one."""
        vp.forget_uploads()
        vp._vbo_parts.clear()
        vp._edges_version = -1
        if vp.isValid():
            vp.makeCurrent()
            try:
                vp._scene_fbo = None
            finally:
                vp.doneCurrent()
        vp.update()

    def _pick_view_layout(self) -> None:
        self._light_views_button()          # the click toggled it
        self._layout_picker.show_for(self.view_layout(),
                                     self._project_tabs.views_button)

    def _light_views_button(self) -> None:
        button = self.__dict__.get("_project_tabs")
        doc = self.__dict__.get("_doc")
        if button is None or doc is None:
            return
        button = button.views_button
        on = doc.view_layout != "single"
        if button.isChecked() != on:
            button.setChecked(on)
        self._sync_maximize_action()

    def _toggle_maximized_view(self) -> None:
        grid = self._doc.view_grid
        if grid is not None:
            grid.toggle_maximized_here()

    def _sync_maximize_action(self) -> None:
        """Window ▸ Maximize view (Ctrl+Space): only with several views, and
        Restore views while one fills the area."""
        act = self.__dict__.get("_act_maximize_view")
        doc = self.__dict__.get("_doc")
        if act is None or doc is None:
            return
        grid = doc.view_grid
        act.setEnabled(grid is not None and grid.is_enabled()
                       and not self.is_empty())
        full = grid is not None and grid.maximized_index() is not None
        act.setText(tr("Restore views") if full else tr("Maximize view"))

    # ---- the active project's scenes as tabs (views/scene_tabs.py) --------
    def _refresh_scene_tabs(self) -> None:
        """Show the active project's scenes under the viewport: while it
        has some and asks for them, and no extension's workspace holds the
        window. A project without scenes has no row, and its first scene
        brings it (Scenes panel, «+ Scene»)."""
        row = self.__dict__.get("_scene_tabs")
        doc = self.__dict__.get("_doc")
        if row is None or doc is None or doc.viewport is None:
            return
        if Viewport.painting:
            # Reached from inside paintGL (the Scenes panel follows
            # sceneVersionChanged): the row coming or going resizes the
            # view in the middle of its frame, and macOS crashed on the
            # flush after an import that brought scenes (#1316). Once the
            # frame is out, then; a burst asks once.
            if not self.__dict__.get("_scene_tabs_queued"):
                self._scene_tabs_queued = True
                QTimer.singleShot(0, self, self._refresh_scene_tabs_queued)
            return
        act = self.__dict__.get("_act_scene_tabs")
        if act is not None and act.isChecked() != bool(doc.scene_tabs):
            act.blockSignals(True)            # the project in front's choice
            act.setChecked(bool(doc.scene_tabs))
            act.blockSignals(False)
        self._sync_animation_menu()          # the project in front's choice
        views = list(getattr(self.viewport.scene, "saved_views", []) or [])
        on = (bool(views) and bool(doc.scene_tabs) and self._workspace is None
               and not self.__dict__.get("_empty_on"))
        if on:
            row.show_views(views)
        if row.isHidden() == on:
            row.setVisible(on)

    def _refresh_scene_tabs_queued(self) -> None:
        self._scene_tabs_queued = False
        self._refresh_scene_tabs()

    def set_scene_tabs(self, on: bool, doc=None) -> None:
        """Show ``doc``'s (default: the active project's) scenes as tabs."""
        doc = doc or self._doc
        doc.scene_tabs = bool(on)
        self._refresh_scene_tabs()
        # Turned on with nothing to show: say why no row came up.
        if on and doc is self._doc and not self.viewport.scene.saved_views:
            self.statusBar().showMessage(tr(
                "This project has no scenes yet: its tabs appear with the "
                "first one (Scenes panel, «+ Scene»)."), 4000)

    def _on_scene_tab(self, index: int) -> None:
        views = self._scene_tabs.tabs.views
        if 0 <= index < len(views):
            self.tray.scenes.show_view(views[index])

    def _rename_scene_tab(self, index: int) -> None:
        # From the event loop: this can come from a double-click on the
        # bar, still in the middle of its mouse events.
        views = self._scene_tabs.tabs.views
        if 0 <= index < len(views):
            QTimer.singleShot(
                0, lambda v=views[index]: self.tray.scenes.ask_rename(v))

    def _move_scene_tab(self, index: int, to: int) -> None:
        views = self.viewport.scene.saved_views
        if 0 <= index < len(views):
            self.tray.scenes.move_view(views[index], to)

    def _scene_tab_menu(self, index: int, global_pos) -> None:
        from views.scene_tabs import menu_upwards
        menu = self._build_scene_tab_menu(index)
        menu.exec(menu_upwards(menu, global_pos))

    def _scene_bar_menu(self, global_pos) -> None:
        from views.scene_tabs import menu_upwards
        menu = self._build_scene_bar_menu()
        menu.exec(menu_upwards(menu, global_pos))

    # ---- scene transitions (views/scene_player.py) -------------------------
    def _build_animation_menu(self):
        """Camera ▸ Animation: play the scenes, step through them, and the
        document's transition times."""
        from PySide6.QtGui import QKeySequence
        from PySide6.QtWidgets import QMenu
        menu = QMenu(tr("Animation"), self)
        menu.aboutToShow.connect(self._sync_animation_menu)
        glide = self._act_scene_transitions = QAction(
            tr("Scene Transitions"), self)
        glide.setCheckable(True)
        glide.setChecked(True)
        glide.setStatusTip(tr(
            "On: showing a scene glides the camera there. Off: it jumps "
            "straight to it. Saved with the project."))
        glide.toggled.connect(self.set_scene_transitions)
        menu.addAction(glide)
        menu.addSeparator()
        play = self._act_play_scenes = QAction(tr("Play"), self)
        play.setCheckable(True)
        play.setStatusTip(tr(
            "Go through every scene in turn, gliding from one to the next; "
            "Esc or a click in the view stops it."))
        play.triggered.connect(lambda on: self.play_scenes(bool(on)))
        menu.addAction(play)
        for label, tip, keys, step in (
                (tr("Next Scene"), tr("Glide to the next scene."),
                 "PgDown", 1),
                (tr("Previous Scene"), tr("Glide to the previous scene."),
                 "PgUp", -1)):
            act = QAction(label, self)
            act.setStatusTip(tip)
            act.setShortcut(QKeySequence(keys))
            act.triggered.connect(lambda _c=False, k=step: self.step_scene(k))
            self.addAction(act)
            menu.addAction(act)
        menu.addSeparator()
        video = QAction(tr("Export Video…"), self)
        video.setStatusTip(tr(
            "Save the scenes as a video: the camera glides from one to "
            "the next, with the times of Camera ▸ Animation."))
        video.triggered.connect(lambda _c=False: self.export_video())
        menu.addAction(video)
        settings = QAction(tr("Animation Settings…"), self)
        settings.setStatusTip(tr(
            "How long the camera takes from one scene to the next, and how "
            "long Play stays on each."))
        settings.triggered.connect(lambda _c=False: self.ask_animation())
        menu.addAction(settings)
        self._act_animation_settings = settings
        return menu

    def _sync_animation_menu(self) -> None:
        """The menu shows the project in front's choice."""
        act = self.__dict__.get("_act_scene_transitions")
        anim = getattr(self.viewport.scene, "animation", None)
        if act is not None and anim is not None                 and act.isChecked() != anim.enabled:
            act.blockSignals(True)
            act.setChecked(anim.enabled)
            act.blockSignals(False)

    def set_scene_transitions(self, on: bool) -> None:
        """Turn the active project's scene transitions on or off."""
        scene = self.viewport.scene
        anim = scene.animation
        if anim.enabled == bool(on):
            return
        from core.scene_animation import SceneAnimation
        scene.animation = SceneAnimation(enabled=bool(on),
                                         transition=anim.transition,
                                         pause=anim.pause)
        if not on:
            self.scene_player.stop()
        scene.version += 1                 # the document changed: title «*»
        self._sync_animation_menu()

    def _on_player_active(self, on: bool) -> None:
        act = self.__dict__.get("_act_play_scenes")
        if act is not None and act.isChecked() != (
                on and self.scene_player.is_playing()):
            act.blockSignals(True)
            act.setChecked(on and self.scene_player.is_playing())
            act.blockSignals(False)

    def _shown_scene_index(self) -> int:
        """The place of the scene marked in the tabs (−1: none)."""
        views = list(getattr(self.viewport.scene, "saved_views", []) or [])
        marked = self._scene_tabs.tabs.marked_view()
        for i, v in enumerate(views):
            if v is marked:
                return i
        return -1

    def play_scenes(self, on: bool = True) -> None:
        """Run through the active project's scenes (on), or stop (off)."""
        player = self.scene_player
        if not on:
            player.stop()
            return
        scene = self.viewport.scene
        views = list(getattr(scene, "saved_views", []) or [])
        if not views:
            self._on_player_active(False)
            self.statusBar().showMessage(tr(
                "This project has no scenes to play: keep a view as a scene "
                "first (Scenes panel, «+ Scene»)."), 4000)
            return
        anim = scene.animation
        start = self._shown_scene_index() + 1
        tray = self.tray.scenes
        player.play(views, start, anim.transition, anim.pause,
                    lambda v: tray.finish_view(v, False))
        self._on_player_active(True)
        self.statusBar().showMessage(tr(
            "Playing the scenes: Esc or a click in the view stops."), 3000)

    def step_scene(self, step: int) -> None:
        """Glide to the next (1) or previous (−1) scene, round the ends."""
        views = list(getattr(self.viewport.scene, "saved_views", []) or [])
        if not views:
            return
        at = self._shown_scene_index()
        if at < 0:
            at = -1 if step > 0 else 0
        self.tray.scenes.show_view(views[(at + step) % len(views)])

    def export_video(self) -> None:
        """The scenes as a .mkv video or a PNG sequence (views/video_export.py)."""
        from views.video_export import run_export
        run_export(self)

    def ask_animation(self) -> None:
        """The document's transition settings, in a small dialog."""
        from views.scene_player import ask_animation_settings
        scene = self.viewport.scene
        fresh = ask_animation_settings(self, scene.animation)
        if fresh is None or fresh == scene.animation:
            return
        scene.animation = fresh
        scene.version += 1                 # the document changed: title «*»
        self._sync_animation_menu()

    def _build_scene_bar_menu(self):
        """The scene row's own right-click menu (off the tabs): play the
        scenes, the composition guides, or hide the row. Ctrl+E, Window ▸
        and the project tab's menu bring it back."""
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        self._add_play_entry(menu)
        menu.addSeparator()
        self._add_view_entries(menu)
        return menu

    def _add_view_entries(self, menu) -> None:
        """What both of the scene row's menus end with: «Composition
        Guides» with its switch and list, and «Hide scenes» (Ctrl+E)."""
        self._add_composition_entry(menu)
        menu.addSeparator()
        act = menu.addAction(tr("Hide scenes"))
        act.setShortcut(SCENE_TABS_KEYS[0])
        act.setShortcutVisibleInContextMenu(True)
        act.setStatusTip(tr(
            "Hide this project's scene tabs; Ctrl+E shows them again."))
        act.triggered.connect(lambda _c=False: self.set_scene_tabs(False))

    def _add_composition_entry(self, menu) -> None:
        """«Composition Guides»: a row with a switch beside it that turns
        the guides of the active view on or off, and the list of guides to
        choose from as its submenu (views/composition_guides.py)."""
        from views.scene_tabs import CompositionGuidesAction
        act = CompositionGuidesAction(self.viewport, menu,
                                      self.shown_viewports)
        menu.addAction(act)
        menu._composition_action = act         # kept for the tests

    def _build_scene_tab_menu(self, index: int):
        """A scene tab's right-click menu: keep the current view in that
        scene, rename it, or delete it."""
        from PySide6.QtGui import QKeySequence
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        views = self._scene_tabs.tabs.views
        view = views[index] if 0 <= index < len(views) else None
        self._add_play_entry(menu)
        menu.addSeparator()
        update = menu.addAction(tr("Update"))
        update.setStatusTip(tr("Update the selected scene from the current view"))
        update.setEnabled(view is not None)
        update.triggered.connect(
            lambda _c=False, v=view: self.tray.scenes.update_view(v))
        camera = menu.addAction(tool_icon("camera_settings"),
                                tr("Camera Settings…"))
        camera.setStatusTip(tr(
            "Show this scene and set its camera: lens, shift, frame and "
            "more. The changes are kept in the scene."))
        camera.setEnabled(view is not None)
        camera.triggered.connect(
            lambda _c=False, v=view: self.edit_scene_camera(v))
        if view is not None and getattr(view, "photo", None) is not None:
            lines = menu.addAction(tr("Edit Photo Lines"))
            lines.setStatusTip(tr(
                "Show this scene's photo and move the lines laid over it."))
            lines.triggered.connect(
                lambda _c=False, v=view: self.edit_photo_lines(v))
        rename = menu.addAction(tr("Rename…"))
        rename.setEnabled(view is not None)
        rename.triggered.connect(
            lambda _c=False, i=index: self._rename_scene_tab(i))
        menu.addSeparator()
        self._add_view_entries(menu)
        menu.addSeparator()
        act = menu.addAction(tr("Delete"))
        act.setShortcut(QKeySequence.Delete)
        act.setShortcutVisibleInContextMenu(True)
        act.setStatusTip(tr("Delete the selected scenes"))
        act.setEnabled(view is not None)
        act.triggered.connect(
            lambda _c=False, v=view: self.tray.scenes.delete_views([v]))
        return menu

    def _add_play_entry(self, menu) -> None:
        """«Play» or, while the scenes play, «Stop» — the scene row's menus."""
        if self.scene_player.is_playing():
            act = menu.addAction(tr("Stop"))
            act.setStatusTip(tr("Stop going through the scenes."))
            act.triggered.connect(lambda _c=False: self.play_scenes(False))
        else:
            act = menu.addAction(tr("Play"))
            act.setStatusTip(tr(
                "Go through every scene in turn, gliding from one to the "
                "next; Esc or a click in the view stops it."))
            act.triggered.connect(lambda _c=False: self.play_scenes(True))

    def _add_scene_from_tabs(self) -> None:
        # The panel marks its tab: in a folder it is not the last one.
        self.tray.scenes.add_scene()

    def _project_tab_menu(self, doc, global_pos) -> None:
        # The project right-clicked comes to the front: Save and Save As
        # act on it, as they do on the project in front.
        if doc is not self._doc:
            self.activate_document(doc)
            if doc is not self._doc:        # an extension's workspace holds it
                return
        self._build_project_tab_menu(doc).exec(global_pos)

    def open_file_location(self, doc=None) -> bool:
        """Open the folder that holds ``doc``'s file (the project in front
        by default) with the file picked out. False for a project never
        saved."""
        doc = doc or self.__dict__.get("_doc")
        path = getattr(doc, "path", None)
        if path is None:
            return False
        from core.desktop_open import reveal_in_folder
        return reveal_in_folder(path)

    def _sync_open_location(self) -> None:
        act = self.__dict__.get("_act_open_location")
        if act is not None:
            doc = self.__dict__.get("_doc")
            act.setEnabled(getattr(doc, "path", None) is not None)

    def _build_project_tab_menu(self, doc):
        """A project tab's right-click menu: New, Open…, Save, Save As…, Open
        File Location;
        closing it, the ones to its right or left, or all; and its scenes
        as tabs; the picture on hover over the tabs, as in Preferences."""
        from PySide6.QtGui import QKeySequence
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)

        def add(text, slot, keys=None, enabled=True):
            act = menu.addAction(text)
            if keys is not None:
                act.setShortcut(QKeySequence(keys))
                act.setShortcutVisibleInContextMenu(True)
            act.setEnabled(enabled)
            act.triggered.connect(lambda _c=False: slot())
            return act

        docs = self._project_tabs.documents()
        i = docs.index(doc) if doc in docs else -1
        add(tr("New"), self._on_new_tab, QKeySequence.New)
        add(tr("Open…"), self._on_open, QKeySequence.Open)
        add(tr("Save"), self._on_save, QKeySequence.Save)
        add(tr("Save As…"), self._on_save_as, QKeySequence.SaveAs)
        add(tr("Open File Location"), lambda: self.open_file_location(doc),
            enabled=doc.path is not None).setStatusTip(tr(_OPEN_LOCATION_TIP))
        menu.addSeparator()
        add(tr("Close Project"), lambda: self.close_document(doc), "Ctrl+W")
        add(tr("Close Projects to the Right"),
            lambda: self.close_documents(docs[i + 1:]),
            enabled=0 <= i < len(docs) - 1)
        add(tr("Close Projects to the Left"),
            lambda: self.close_documents(docs[:i]), enabled=i > 0)
        add(tr("Close All Projects"), lambda: self.close_documents(docs))
        menu.addSeparator()
        act = menu.addAction(tr("Show scenes as tabs"))
        act.setShortcut(SCENE_TABS_KEYS[0])
        act.setShortcutVisibleInContextMenu(True)
        act.setCheckable(True)
        act.setChecked(bool(doc.scene_tabs))
        act.setStatusTip(tr(
            "This project's scenes as tabs under the view; a click shows one."))
        act.toggled.connect(lambda on, d=doc: self.set_scene_tabs(on, d))
        act = menu.addAction(tr(
            "Show a picture of the project on hover over its tab"))
        act.setCheckable(True)
        act.setChecked(str(QSettings().value("tabs/hover_picture", "1")) != "0")
        act.toggled.connect(lambda on: QSettings().setValue(
            "tabs/hover_picture", "1" if on else "0"))
        return menu

    def _update_tab(self, doc=None) -> None:
        """The tab's name, its unsaved-changes dot and its tooltip."""
        bar = self.__dict__.get("_project_tabs")
        doc = doc or self.__dict__.get("_doc")
        if bar is None or doc is None or doc.viewport is None:
            return
        if doc is self._doc:
            dirty = self._is_dirty() if self._workspace is None else False
        else:
            dirty = doc.viewport.scene.content_version != doc.saved_content
        tip = str(doc.path) if doc.path is not None else doc.display_name()
        bar.set_label(doc, doc.display_name(), dirty, tip)

    def _doc_is_dirty(self, doc) -> bool:
        if doc is self._doc:
            return self._is_dirty()
        return doc.viewport.scene.content_version != doc.saved_content

    def close_document(self, doc=None, ask: bool = True) -> bool:
        """Close a project's tab (the active one by default), asking about
        ITS unsaved changes first. The last tab closed leaves an empty
        project, never an empty window. False when the user cancelled."""
        doc = doc or self._doc
        if doc not in self._documents:
            return True
        if self._workspace is not None and doc is self._doc \
                and not self.leave_workspace():
            return False
        if ask and self._doc_is_dirty(doc):
            if doc is not self._doc:
                self.activate_document(doc)     # show what is being asked about
                if doc is not self._doc:
                    return False    # a workspace holds the window: the
                                    # question would be about its document
            self.viewport.end_group_edit()
            if not self._confirm_discard(tr(
                    "Close “{name}”?", name=doc.display_name())):
                return False
        last = len(self._documents) == 1
        if last:
            # The last one: an empty project takes its place first (shown
            # as the empty area below, behind which it waits).
            self._new_document(activate=False)
        if doc is self._doc:
            bar = self._project_tabs
            i = bar.index_of(doc)
            docs = bar.documents()
            nxt = docs[i + 1] if i + 1 < len(docs) else docs[i - 1]
            self.activate_document(nxt, closing=True)
        self._retire_document(doc)
        if last:
            self._show_empty_area()
        return True

    def close_documents(self, docs) -> bool:
        """Close these projects one by one, each asking about its own
        unsaved changes; a Cancel stops there. Closing them all leaves an
        empty project, as closing the last tab does."""
        for doc in list(docs):
            if doc in self._documents and not self.close_document(doc):
                return False
        return True

    def _retire_document(self, doc) -> None:
        """Let a closed project go: its auto-save slot retired, its GL
        textures handed back while its context still exists, its
        composer and viewport deleted."""
        from core import autosave
        try:
            autosave.clear(doc.path, untitled=doc.untitled_no)
        except OSError:
            pass
        self._documents.remove(doc)
        self._project_tabs.remove(doc)
        doc.front_view = None
        # The view read last for Previous View may be one of its own: kept
        # here it held the whole project past the moment its memory is
        # handed back (the 0.6.6 round on Windows).
        self._view_rest = None
        for fn in list(self.__dict__.get("_doc_close_hooks", ())):
            try:
                fn(doc.viewport.scene)
            except Exception:  # noqa: BLE001 — an extension cannot block it
                import logging
                logging.getLogger("ingetrazo.plugins").exception(
                    "on_document_closed hook failed")
        comp, doc.composer = doc.composer, None
        if comp is not None:
            comp.hide()
            comp.deleteLater()
        vp, doc.viewport = doc.viewport, None
        if vp is not None:
            try:
                vp.set_active_tool(None)
                vp.release_gl_textures()
            except Exception:  # noqa: BLE001 — never block closing on cleanup
                pass
            vp.clipboard = None
            self._doc_stack.removeWidget(vp)
            vp.hide()
            # Once it is really gone, give its memory back to the system.
            vp.destroyed.connect(self._schedule_reclaim)
            vp.deleteLater()
        stand_in, doc.stand_in = doc.stand_in, None
        if stand_in is not None:
            self._doc_stack.removeWidget(stand_in)
            stand_in.hide()
        # Its grid of views goes with it, extra viewports and all — and the
        # windows of its views, where they were kept for the next time.
        if doc.view_grid is not None:
            self._remember_detached(doc)
            doc.view_grid.close_windows()
        grid, doc.view_grid = doc.view_grid, None
        if grid is not None:
            for extra in grid.extras():
                try:
                    extra.set_active_tool(None)
                    extra.release_gl_textures()
                except Exception:  # noqa: BLE001 — never block closing
                    pass
            grid.deleteLater()
        self._update_title()

    # ---- The central widget as extensions see it (#1066) ---------------------
    # Extensions written before the project tabs take it for granted that
    # the window's central widget IS the viewport: MultiView checks
    # ``centralWidget() is app.viewport``, takes it with
    # ``takeCentralWidget()`` and puts its grid of views, holding that
    # viewport, in its place with ``setCentralWidget()`` — then the reverse.
    # With the tab bar over a stack of viewports the real central widget is
    # that area, and handing it over would drop the tabs and every other
    # project. So, for Python callers (Qt itself never goes through these),
    # the three calls work on ONE project's place in the stack: the project
    # an extension has replaced, else the one in front. The tabs keep
    # working meanwhile; each project shows whatever stands in its place.
    def _central_document(self):
        for doc in self._documents:
            # An extension's widget; not the project's own grid of views.
            if doc.stand_in is not None and doc.stand_in is not doc.view_grid:
                return doc
        return self._doc

    def _tabs_in_place(self) -> bool:
        area = self.__dict__.get("_doc_area")
        return area is not None and QMainWindow.centralWidget(self) is area

    def centralWidget(self):  # noqa: N802 — Qt API
        if not self._tabs_in_place():
            return super().centralWidget()
        return self._central_document().slot_widget()

    def takeCentralWidget(self):  # noqa: N802 — Qt API
        """Hand the project's widget over, like Qt does (no parent, not
        deleted); a blank placeholder keeps its place in the stack until
        :meth:`setCentralWidget` fills it."""
        if not self._tabs_in_place():
            return super().takeCentralWidget()
        doc = self._central_document()
        old = doc.slot_widget()
        if old is None or getattr(old, "_central_placeholder", False):
            return None
        hold = QWidget()
        hold._central_placeholder = True
        self._put_in_slot(doc, old, hold)
        old.setParent(None)
        return old

    def setCentralWidget(self, widget):  # noqa: N802 — Qt API
        if not self._tabs_in_place():
            return super().setCentralWidget(widget)
        # A project's own viewport goes back to ITS place, whichever tab is
        # in front; anything else fills the place that was taken.
        doc = next((d for d in self._documents if d.viewport is widget),
                   None) or self._central_document()
        old = doc.slot_widget()
        if widget is old:
            return
        self._put_in_slot(doc, old, widget)
        # Qt deletes a central widget that was not taken first; never a
        # viewport, though: that one lives as long as its project.
        if old is not None and not any(d.viewport is old for d in self._documents):
            old.hide()
            old.deleteLater()

    def _put_in_slot(self, doc, old, new) -> None:
        stack = self._doc_stack
        index = stack.indexOf(old) if old is not None else -1
        if index < 0:
            index = stack.count()
        stack.insertWidget(index, new)
        if old is not None and stack.indexOf(old) >= 0:
            stack.removeWidget(old)
        doc.stand_in = None if new is doc.viewport else new
        if doc is self._doc:
            stack.setCurrentWidget(new)

    #: How long after a closed project's viewport is deleted its memory is
    #: reclaimed: the panels showing it let go on their own deferred
    #: refresh (the Browser's comes 300 ms after the switch and holds every
    #: group until then).
    RECLAIM_DELAY_MS = 1000

    def _schedule_reclaim(self, *_args) -> None:
        # The window as context: closing it within the delay drops the call.
        QTimer.singleShot(self.RECLAIM_DELAY_MS, self, self._reclaim_memory)

    def _reclaim_memory(self) -> None:
        """After a project's tab is closed: collect its reference cycles
        (the scene, its meshes and caches are freed only by the collector)
        and hand the freed heap back to the system. Without the trim glibc
        keeps it: closing the SPR beside plaza went 5.8 → 4.8 GB in the
        system monitor; with it, ~0.8 GB. The collection is what freeing
        costs anyway (1.2 s for the SPR on the Rust engine, ~25 s on the
        Python one, whose millions of objects the collector would
        otherwise free at some random later moment): the busy cursor says
        so.

        Until a pass frees nothing, not once: the first pass freed the
        scene but left its meshes for a second one, whenever Python got to
        it — plaza.igz kept ~140 MB on the Python engine after its tab was
        closed, and the trim had nothing to give back (memory check of
        0.6.5). A few passes at most."""
        import gc
        from PySide6.QtWidgets import QApplication
        from core import malloc_arenas
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for _ in range(4):
                if not gc.collect():
                    break
            malloc_arenas.trim()
        finally:
            QApplication.restoreOverrideCursor()

    # ---- Extension workspaces (ExtensionApp.enter_workspace) ----------------
    def enter_workspace(self, workspace) -> bool:
        """Show an extension's own document instead of the model — a CAM
        job's drawing on its stock, say (docs/plugins.md, «Workspaces»).

        The model is PARKED, not closed: its scene, undo history, camera,
        file and saved state wait untouched until :meth:`leave_workspace`.
        Meanwhile File ▸ New / Open / Save / Save As, the title, the
        unsaved-changes prompts and quitting go to ``workspace``, the
        model's autosave pauses, and only the tools in
        ``workspace.allowed_tools`` (None = all) can be picked.

        ``workspace`` provides ``scene``, ``history``, ``title()``,
        ``is_dirty()``, ``save()``, ``save_as()`` and ``confirm_leave()``
        (True when it may go: saved, discarded, or nothing to lose);
        optionally ``new()``, ``open()``, ``allowed_tools``, ``camera``
        (a :meth:`_camera_dict`) and ``left()``, called once it is gone.
        Returns False when a workspace is already shown."""
        if self._workspace is not None:
            return False
        self._leave_empty_area()
        self._activate_tool("select")
        vp = self.viewport
        vp.end_group_edit()
        self._parked = {
            "clean": not self._is_dirty(),
            "path": self._current_path,
            "import_name": self._import_name,
            "camera": self._camera_dict(),
        }
        self._parked["scene"], self._parked["history"] = vp.set_document(
            workspace.scene, workspace.history)
        self._follow_in_extra_views()
        self._workspace = workspace
        self._project_tabs.setEnabled(False)   # the workspace holds the window
        self.set_tool_filter(getattr(workspace, "allowed_tools", None))
        self._apply_camera_dict(getattr(workspace, "camera", None))
        if getattr(self, "_sheet_tabs", None) is not None:
            self._sheet_tabs.setVisible(False)   # sheets belong to the model
        self._refresh_scene_tabs()               # and so do the scenes
        self._update_title()
        return True

    def leave_workspace(self) -> bool:
        """Back to the parked model; False when the workspace would not go
        (its user cancelled the unsaved-changes prompt)."""
        ws = self._workspace
        if ws is None:
            return True
        if not ws.confirm_leave():
            return False
        self._activate_tool("select")
        p = self._parked
        if hasattr(ws, "camera"):
            ws.camera = self._camera_dict()
        self.viewport.set_document(p["scene"], p["history"])
        self._follow_in_extra_views()
        self._workspace, self._parked = None, None
        self._project_tabs.setEnabled(True)
        self.set_tool_filter(None)
        self._current_path = p["path"]
        self._import_name = p["import_name"]
        # set_document moved the version on: a model that was saved stays so.
        self._saved_version = (self._doc.viewport.scene.version
                               if p["clean"] else -1)
        self._apply_camera_dict(p["camera"])
        if getattr(self, "_sheet_tabs", None) is not None:
            self._sheet_tabs.setVisible(True)
        self._refresh_scene_tabs()
        self._update_title()
        if hasattr(ws, "left"):
            ws.left()
        return True

    def _follow_in_extra_views(self) -> None:
        """The window's viewport has another document: the project's other
        views go with it, or a tool in one would edit the one left behind."""
        grid = self._doc.view_grid
        if grid is not None:
            grid.follow_document()

    def workspace(self):
        """The extension workspace shown instead of the model, or None."""
        return self._workspace

    def set_tool_filter(self, allowed) -> None:
        """Only the tools keyed in ``allowed`` can be picked (toolbar,
        menus, shortcuts); None allows every tool again."""
        self._tool_filter = set(allowed) if allowed is not None else None
        for key, action in self._tool_actions.items():
            action.setEnabled(self._tool_filter is None or key in self._tool_filter)

    def _on_new_window(self) -> None:
        from PySide6.QtCore import QProcess
        cmd = self._new_window_command()
        if not QProcess.startDetached(cmd[0], cmd[1:]):
            QMessageBox.warning(self, tr("New Window"),
                                tr("Could not start another IngeTrazo window."))

    def _on_new(self) -> None:
        """File ▸ New: a new project in a tab of its own (#1066). An
        untouched untitled tab in front is simply started over instead."""
        if self._workspace is not None and hasattr(self._workspace, "new"):
            self._workspace.new()
            return
        self._leave_empty_area()
        self.viewport.end_group_edit()
        self._new_in_front()
        self._start_document()
        self.settle_heap()

    def _new_in_front(self) -> None:
        """A blank project in front: a tab of its own, or the untouched
        untitled one in front started over."""
        if not self._doc_is_blank():
            self._new_document()
            return
        self.viewport.inference.reset()
        # Nothing was drawn there, but an untitled slot may still hold an
        # earlier copy: it dies with the drawing it was for.
        from core import autosave
        autosave.clear(self._current_path, untitled=self._doc.untitled_no)
        self._autosaved_version = None
        scene = self.viewport.scene
        scene.clear()
        scene.version += 1
        self.viewport.history.clear()
        # Document boundary: the old drawing's textures go back to the driver.
        self.viewport.reset_texture_cache()
        self._current_path = None
        self._import_name = None
        self._saved_version = scene.version

    # ---- Templates (#221) ---------------------------------------------------

    def _start_document(self, template=None, *, use_default: bool = True
                        ) -> None:
        """Fill the blank project in front from ``template`` — the default
        one of Preferences when none is given (``use_default``), a plain
        new document when there is none. A template of the user's that
        cannot be read gives a plain one."""
        from core import templates
        if template is None and use_default:
            template = templates.default_template()
        if template is not None and template.path is not None:
            if self._open_path_here(template.path, ".igz", as_template=True):
                return
            template = None
        self._start_blank_document(template)

    def new_from_template(self, template) -> None:
        """A new project from ``template`` (``None``: a plain one)."""
        if self._workspace is not None and not self.leave_workspace():
            return
        self._leave_empty_area()
        self.viewport.end_group_edit()
        self._new_in_front()
        self._start_document(template, use_default=False)
        self.settle_heap()

    def start_from_default_template(self) -> bool:
        """At startup: the untouched first document starts from the default
        template, when there is one. True when it did."""
        from core import templates
        template = templates.default_template()
        if template is None or not self._doc_is_blank():
            return False
        self._new_in_front()
        self._start_document(template, use_default=False)
        return True

    def offer_start_choice(self) -> None:
        """What IngeTrazo asks when it starts with no file: the templates
        window (#221), each template bringing its units — or, with that
        window turned off, the units question as before."""
        from core import templates
        if templates.show_at_start() and self._current_path is None \
                and not self._is_dirty():
            self.offer_templates_at_start()
            return
        self.offer_units_at_start()

    def offer_templates_at_start(self) -> bool:
        """The templates window at startup, with the recent documents over
        the templates; the one picked replaces the untouched first
        document. True when one was picked."""
        from views.templates_dialog import TemplatesDialog
        dlg = TemplatesDialog(self, at_start=True)
        accepted = bool(dlg.exec())
        chosen, recent = dlg.chosen(), dlg.chosen_file()
        dlg.deleteLater()
        if not accepted:
            return False
        if recent is not None:
            # A recent document instead of a template: it takes the place
            # of the untouched first document.
            self._open_recent(recent)
            return True
        if chosen is None:
            return False
        self.new_from_template(chosen)
        return True

    def _on_new_from_template(self) -> None:
        """File ▸ New from Template…: the templates, with pictures."""
        from views.templates_dialog import TemplatesDialog
        dlg = TemplatesDialog(self)
        chosen = dlg.chosen() if dlg.exec() else None
        dlg.deleteLater()
        if chosen is not None:
            self.new_from_template(chosen)

    def _on_save_as_template(self) -> None:
        """File ▸ Save as Template…: the drawing in front, as one of the
        user's templates. The document itself stays as it was (its name,
        its unsaved changes)."""
        if self._workspace is not None:
            return
        from views.templates_dialog import SaveTemplateDialog
        try:
            from views import document_thumbnail
            view = document_thumbnail.for_save(self._doc.viewport)
        except Exception:  # noqa: BLE001 - the choice shows no view then
            view = None
        dlg = SaveTemplateDialog(self, view=view)
        ok = dlg.exec()
        name, desc, default = dlg.values()
        picture, image = dlg.picture()
        dlg.deleteLater()
        if ok:
            self.save_as_template(name, desc, default, picture, image)

    def save_as_template(self, name: str, description: str = "",
                         default: bool = False, picture: str = "",
                         image=None):
        """Save the project in front as the user's template ``name``, shown
        with ``picture`` (see ``core.templates.set_picture``); returns the
        template, or ``None`` when it could not be written."""
        from core import templates
        vp = self._doc.viewport
        vp.scene.camera_home = self._camera_dict(vp)
        vp.scene.views_home = self._views_dict(self._doc)
        try:
            from views import document_thumbnail
            view = document_thumbnail.for_save(vp)
        except Exception:  # noqa: BLE001 - saved without a picture
            view = None
        try:
            saved = templates.save_user_template(vp.scene, name, description,
                                                 thumbnail=view)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, tr("Save as Template"), str(exc))
            return None
        if picture:
            try:
                saved = templates.set_picture(saved, picture, image)
            except (OSError, ValueError):
                pass                    # kept with its view
        if default:
            templates.set_default(saved.key)
        self.statusBar().showMessage(
            tr("Template «{name}» saved.", name=saved.name), 4000)
        return saved

    def _apply_new_document_units(self) -> None:
        """A new, empty document starts in the units chosen for new documents
        in Preferences (#121). Not a change to the document: no version bump,
        so it does not ask to be saved."""
        from core import units as _units
        _units.apply_units(self.viewport.scene, _units.new_document_units())

    def _on_recover_discarded(self) -> None:
        """Open one of the retired auto-save copies as a NEW, unsaved
        document: Save then asks where to put it, never over the file the
        copy came from."""
        from core import autosave
        folder = autosave.discarded_dir()
        if not any(folder.glob("*.igz")):
            QMessageBox.information(
                self, tr("Recover a discarded auto-save…"),
                tr("No discarded auto-saved copies yet."))
            return
        chosen, _ = file_dialogs.getOpenFileName(
            self, tr("Recover a discarded auto-save…"), str(folder),
            tr("IngeTrazo auto-saves (*.igz)"))
        if not chosen:
            return
        if not self.open_path(Path(chosen)):
            return
        self._current_path = None                 # a recovered, unsaved copy
        self._saved_version = -1
        self._update_title()
        self.statusBar().showMessage(tr(
            "Recovered copy loaded — use Save As to keep it."), 6000)

    # ---- Recent files -------------------------------------------------------
    _RECENT_MAX = 10

    @staticmethod
    def _recent_paths() -> list:
        from core import recent_files
        return recent_files.paths()

    def _remember_recent(self, path) -> None:
        """Put ``path`` at the top of File ▸ Open Recent (native documents
        only: an import is not a document you reopen)."""
        if path is None or Path(path).suffix.lower() != ".igz":
            return
        key = str(Path(path).resolve())
        recent = [x for x in self._recent_paths() if x != key]
        recent.insert(0, key)
        QSettings().setValue("recent_files", recent[: self._RECENT_MAX])
        from core.windows_recent import add_recent_document
        add_recent_document(path)

    def _fill_recent_menu(self) -> None:
        menu = self._recent_menu
        menu.clear()
        alive = [x for x in self._recent_paths() if Path(x).exists()]
        if not alive:
            none = menu.addAction(tr("(no recent documents)"))
            none.setEnabled(False)
            return
        for i, entry in enumerate(alive, 1):
            p = Path(entry)
            act = menu.addAction(f"&{i}  {p.name}  —  {p.parent}")
            act.setToolTip(str(p))
            act.triggered.connect(lambda _c=False, q=p: self._open_recent(q))
        menu.addSeparator()
        clear = menu.addAction(tr("Clear list"))
        clear.triggered.connect(
            lambda: QSettings().setValue("recent_files", []))

    def _open_recent(self, path: Path) -> None:
        if not path.exists():
            QMessageBox.warning(self, tr("Open Recent"),
                                tr("{name} is no longer there.", name=path.name))
            return
        self.viewport.end_group_edit()
        self.open_path(path)            # its own tab: nothing is discarded

    def _on_open(self) -> None:
        if self._workspace is not None and hasattr(self._workspace, "open"):
            self._workspace.open()
            return
        self.viewport.end_group_edit()
        path_str, _ = file_dialogs.getOpenFileName(
            self,
            tr("Open IngeTrazo document"),
            "",
            tr(IGZ_FILE_FILTER),
        )
        if not path_str:
            return
        self.open_path(Path(path_str))

    def open_path(self, path: Path) -> bool:
        """Open a document at ``path`` (File dialog, CLI argument, or the OS
        file association's double-click all land here).

        ``.igz`` is our native format; ``.dae``/``.skp`` are the interchange
        formats we also register in the desktop entry, so double-clicking one
        imports it rather than failing to parse it as an IngeTrazo document.
        An extension may claim a suffix of its own
        (``ExtensionApp.add_file_opener``); anything else needs the model,
        so a workspace in front of it is left first."""
        if getattr(self, "_closed", False):
            # The window's close was already accepted while this open was
            # still queued (the deferred command-line open, #1269):
            # loading into a closed window would bring back a session
            # the user has already ended.
            return False
        if self.__dict__.get("_empty_on"):
            # The blank project behind the empty area takes it; the area
            # comes back if nothing could be opened.
            self._leave_empty_area()
            done = self.open_path(path)
            if not done and len(self._documents) == 1 \
                    and self._doc_is_blank():
                self._show_empty_area()
            return done
        suffix = path.suffix.lower()
        opener = self.file_openers.get(suffix)
        if opener is not None:
            return bool(opener(path))
        if self._workspace is not None and not self.leave_workspace():
            return False
        # Projects in tabs (#1066): a file already open is shown, not read
        # twice; anything else gets a tab of its own — unless the one in
        # front is an untouched untitled drawing, which it simply replaces.
        for doc in self._documents:
            if doc.same_file(path):
                self.activate_document(doc)
                return True
        previous, created = self._doc, None
        if not self._doc_is_blank():
            created = self._new_document()
        self._bringing_in = True
        try:
            ok = self._open_path_here(path, suffix)
        finally:
            self._bringing_in = False
        if not ok and created is not None and created in self._documents \
                and self._doc_is_blank(created):
            # Nothing came in: the tab goes, the user is back where he was.
            self.activate_document(previous, closing=True)
            self._retire_document(created)
        return ok

    def _open_path_here(self, path: Path, suffix: str,
                        as_template: bool = False) -> bool:
        """Read ``path`` into the project in front (see :meth:`open_path`).
        ``as_template``: an .igz template — a new, untitled document from
        it, never the file itself (#221)."""
        from core import autosave
        from views.file_wait import file_arrived
        problem: list = []
        if not file_arrived(self, path, problem=problem):
            return False        # a drive that does not answer; the user left
        if problem and not (suffix == ".igz" and not as_template
                            and autosave.pending(path) is not None):
            # Said here, the same for every format, and the drive is not
            # asked again: that wait would be on the window's own thread.
            exc = problem[0]
            QMessageBox.critical(
                self, tr("Open failed"),
                tr("{name}: file not found", name=str(path))
                if isinstance(exc, FileNotFoundError) else str(exc))
            return False
        if suffix == ".dae":
            return self._import_dae_path(path)
        if suffix == ".skp":
            return self.import_skp_path(path)
        if suffix == ".dxf":
            return self._import_dxf_path(path)
        if suffix == ".dwg":
            return self._import_dwg_path(path)
        # An existing recovery slot for this document means a session that
        # never got to save it (the invariant in core/autosave.py) — offer
        # the auto-saved copy before loading the file itself.
        recovered = False
        slot = None if as_template else autosave.pending(path)
        if slot is not None:
            answer = QMessageBox.question(
                self, tr("Recovered drawing"),
                tr("A session with '{name}' ended without saving (auto-saved "
                   "copy found). Recover it instead of the file on disk?",
                   name=path.name),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            recovered = answer == QMessageBox.Yes
            if not recovered:
                autosave.clear(path)
        # A bar while it loads (issue #59, @pacaeiro): a big document took
        # seconds with nothing on screen, «feeling of freeze». Small ones
        # never show it (the dialog waits 400 ms before appearing).
        dlg, cb = self._import_progress(tr("Opening {name}…", name=path.name))
        # The bar is window-modal: while it shows, Qt drops a close of the
        # main window before closeEvent ever hears it (a blocked window
        # takes no close), so the X there did nothing (Windows round
        # 0.6.2). Closing the bar itself is the user's close, then.
        dlg.canceled.connect(self._on_open_bar_closed)

        def guarded_cb(frac, text):
            # A close that landed while the file was still coming in
            # (#1269) unwinds the load at its next milestone, instead of
            # letting it finish behind the closing window.
            if self._open_aborted:
                raise _OpenAborted()
            cb(frac, text)

        # The viewport stays still while the document comes in: each
        # progress tick lets the window repaint, and a paint over a model
        # half loaded built every drawing chunk in one go — 61 s without
        # answering the desktop on the model of #158.
        # Fresh for this open: a failed one closes its bar while the load
        # still counts as running, which would leave the flag up.
        self._open_aborted = False
        self._open_in_progress = True
        self.viewport.setUpdatesEnabled(False)
        try:
            try:
                # The links of linked point clouds are relative to the
                # DOCUMENT's folder, its auto-saved copy's too.
                igz_format.load_into(self.viewport.scene,
                                     slot if recovered else path,
                                     progress=guarded_cb,
                                     link_dir=Path(path).absolute().parent)
            except _OpenAborted:
                dlg.close()
                self._finish_aborted_open()
                return False
            except Exception as exc:  # noqa: BLE001 - surface any IO/parse error to the user
                dlg.close()
                QMessageBox.critical(self, tr("Open failed"), str(exc))
                return False
            self.viewport.history.clear()
            self.viewport.reset_texture_cache()
            self._forget_coordinate()
            # The first paint of a huge model built its drawing data in one
            # go, long enough for the desktop to call the app «not
            # responding»: it is built here, under the same dialog (#158).
            try:
                self.viewport.prepare_drawing(cb)
            except Exception:  # noqa: BLE001 - the first paint builds it anyway
                pass
        finally:
            self.viewport.setUpdatesEnabled(True)
            self._open_in_progress = False
        if self._open_aborted:
            # The close landed during prepare_drawing, too late to
            # unwind the load itself — the document is in, but the
            # user's close still wins over keeping it (#1269).
            dlg.close()
            self._finish_aborted_open()
            return False
        dlg.close()
        # Painting was off while it loaded: turning it back on does not ask
        # for a frame, and the view stayed black until the first click.
        self.viewport.update()
        self.viewport.inference.reset()
        self._apply_camera_home()
        self._apply_views_home()
        self._current_path = None if as_template else path
        if not as_template:
            self._restore_detached(self._doc)
            self._remember_recent(path)
        self._import_name = None
        self._autosaved_version = None
        # A recovered drawing is NOT the file on disk yet: keep it dirty so
        # the title shows * and Ctrl+S makes it real (the slot stays until
        # that clean save).
        self._saved_version = (-1 if recovered
                               else self.viewport.scene.version)
        self._sync_style_menu()      # the document may carry its own style
        self._sync_section_menu()
        # A stored survey (Track G, G6) arrives as plain arrays + images; the
        # GL upload only happens here, where there's a context.
        survey = getattr(self.viewport.scene, "photo_mesh", None)
        if survey is not None:
            self.viewport.upload_photo_mesh(survey, getattr(survey, "images", None))
            # Frame it. The default camera sits ~20 m out (sized for the scale
            # figure) and a survey is hundreds of metres across, so without this
            # the whole thing falls outside the far plane and the document opens
            # looking empty — with the mesh loaded and invisible.
            mn, mx = survey.bounds()
            if mn is not None:
                self.viewport.camera.set_view("iso")
                self.viewport.camera.fit_to(mn, mx)
        else:
            self.viewport.release_photo_textures()
        # Mirror the document's base map and survey into the tray, and refetch
        # the tiles for the capture the document carries — otherwise the panel
        # shows stale defaults over a scene that has its own.
        self.georef_tray.base_map.sync_from_document()
        self.georef_tray.base_map.sync_photo_mesh()
        self.georef_tray.base_map.sync_point_clouds()
        self._index_point_clouds()
        self._find_linked_clouds()
        repaired = getattr(self.viewport.scene, "load_repairs", 0)
        if repaired:
            # Pieces with a coordinate that is not a number (NaN / inf) were
            # left out rather than refuse the whole document (#185). Keep it
            # unsaved, so Ctrl+S writes the cleaned file, and say so.
            self._saved_version = -1
            box = QMessageBox(
                QMessageBox.Warning, tr("Document repaired"),
                tr("{n} damaged pieces (a coordinate that is not a number) "
                   "were left out so the rest of “{name}” could open. Save "
                   "it to keep the repaired document.",
                   n=repaired, name=path.name), QMessageBox.Ok, self)
            box.setAttribute(Qt.WA_DeleteOnClose)
            box.open()                       # not modal to the event loop
        # The project's other views show what came in, not what was there.
        grid = self._doc.view_grid
        if grid is not None:
            clean = not self._is_dirty()
            grid.follow_document()
            if clean:
                self._saved_version = self.viewport.scene.version
        if as_template:
            # Untouched: a file opened now takes its place, and closing it
            # asks nothing.
            self._doc.saved_content = self.viewport.scene.content_version
        self.viewport.notify_scene_changed()
        self._update_title()
        self.settle_heap()
        # The heavy parts of the pick index, once the document is on screen.
        self.viewport._pick_warm_due = True
        return True

    def _on_open_bar_closed(self) -> None:
        """The progress bar of an .igz open was closed (its X, Esc) while
        the file was coming in: the same as closing the window then (#1269)
        — the load unwinds and the window closes. Once the load is over,
        the bar closing on its own means nothing."""
        if getattr(self, "_open_in_progress", False):
            self._open_aborted = True

    def _finish_aborted_open(self) -> None:
        """The user closed the window while a file was loading (#1269)
        and the load has now unwound. What is on screen is the loader's
        half-finished work, not the user's: adopt it as the saved
        baseline so the close below does not stop to ask about
        discarding it, then close for real — deferred, so the open's
        own call stack has fully left the window first."""
        self._open_aborted = False
        self._saved_version = self.viewport.scene.version
        QTimer.singleShot(0, self.close)

    #: Young-generation threshold: how many net allocations between
    #: collector passes. Python's default (2000) made the incremental
    #: collector (3.14) walk slices of the plaza's 1.3 M objects on almost
    #: every hover — 203 passes and an 80 ms pause per 120 mouse moves;
    #: at 50 000 the same run did 6 passes of ~0 ms. Measured 2026-09-14
    #: against ``gc.freeze`` too, which cut the pauses but made every
    #: allocation-heavy path slower (the cold pick index 23 → 41 ms).
    GC_THRESHOLD0 = 50_000

    def settle_heap(self) -> None:
        """After a document loads: one clean collection over its static
        object graph, and the young-generation threshold that keeps the
        collector out of the way while drawing (see ``GC_THRESHOLD0``)."""
        import gc
        import sys
        gc.unfreeze()                 # (in case an older session froze it)
        gc.set_threshold(self.GC_THRESHOLD0, 10, 0)
        # Past 40 M blocks (the plaza is 3 M; the model of #158, 58.6 M) a
        # full collection is seconds of a window that does not answer, and
        # the desktop says so: skipped, as the autosave housekeeping is.
        if sys.getallocatedblocks() <= 40_000_000:
            gc.collect()

    def _on_save(self) -> None:
        if self._workspace is not None:
            self._workspace.save()
            self._update_title()
            return
        self._end_group_edits()
        if self._current_path is None:
            self._on_save_as()
            return
        self._do_save(self._current_path)

    def _on_save_as(self) -> None:
        if self._workspace is not None:
            self._workspace.save_as()
            self._update_title()
            return
        self._end_group_edits()
        default_name = (
            self._current_path.name if self._current_path is not None
            else f"{self._untitled_base()}.igz"
        )
        path_str, _ = file_dialogs.getSaveFileName(
            self,
            tr("Save IngeTrazo document"),
            default_name,
            tr(IGZ_FILE_FILTER),
        )
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() != ".igz":
            path = path.with_suffix(".igz")
        self._do_save(path)

    def _untitled_base(self) -> str:
        """The file name, without suffix, that Save As and the exports
        propose for a document never saved: what its tab says, in the
        interface's language («Sin título»; it was «untitled» in every
        language, Windows round 0.6.5), without the characters a file name
        cannot hold."""
        import re
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", tr("Untitled"))
        return " ".join(name.split()).strip(" .") or "untitled"

    def _end_group_edits(self) -> None:
        """The view in front and the project's own, when they differ."""
        self.viewport.end_group_edit()
        self._doc.viewport.end_group_edit()

    #: Overrides Preferences ▸ General ▸ Save format for this window's
    #: saves when set (``--save-format`` without a window); None follows it.
    save_format_override: str | None = None
    #: Overrides Preferences ▸ General ▸ backup when set: a window-less run
    #: saving into a Git checkout must not leave ``.igz.bak`` files there.
    backup_override: bool | None = None

    def save_format(self) -> str:
        """How Save writes the document: one of ``igz.SAVE_FORMATS``. Under
        Automatic, a document opened from the plain-JSON layout keeps it —
        a file kept in Git must not turn into a ZIP on the next save."""
        fmt = self.save_format_override or str(
            _gs.value("save_format", "auto"))
        if fmt not in igz_format.SAVE_FORMATS:
            fmt = "auto"
        if fmt == "auto" and getattr(self._doc.viewport.scene,
                                     "saved_layout", None) == "json":
            fmt = "json"
        return fmt

    def _do_save(self, path: Path, fmt: str | None = None) -> None:
        """Write the active project to ``path``: its OWN scene and camera,
        whatever view an extension has put in front (#1106)."""
        # A large document takes seconds: say it is being saved (#666). A
        # passing message (with a timeout), not the bar's standing text: as
        # that, the bar went back to «Saving…» once «Saved» timed out, and
        # kept it after a save that failed.
        self.statusBar().showMessage(tr("Saving {name}…", name=path.name),
                                     600_000)
        self.statusBar().repaint()
        try:
            stats = self.write_document(path, fmt)
        except Exception as exc:  # noqa: BLE001
            self.statusBar().clearMessage()
            QMessageBox.critical(self, tr("Save failed"), str(exc))
            return
        # Textures travel inside the document — say so, and say it loudly when
        # an image could not be read (that face's texture will NOT travel).
        embedded = int(stats.get("embedded", 0))
        missing = int(stats.get("missing", 0))
        if embedded:
            self.statusBar().showMessage(
                tr("Saved {name} — {n} texture(s) packed into the document.",
                   name=path.name, n=embedded), 4000)
        else:
            self.statusBar().showMessage(
                tr("Saved {name}.", name=path.name), 4000)
        if missing:
            QMessageBox.warning(
                self, tr("Saved with missing textures"),
                _missing_textures_message(stats))

    def write_document(self, path: Path, fmt: str | None = None) -> dict:
        """Save the active project to ``path`` with no dialog: the work of
        File ▸ Save, for the window and for the AI bridge alike. ``fmt`` is
        one of ``igz.SAVE_FORMATS`` (None: :meth:`save_format`). Raises when
        the document could not be written — the file on disk is then left as
        it was. Returns the writer's statistics plus ``path`` and
        ``format``."""
        fmt = fmt or self.save_format()
        if fmt not in igz_format.SAVE_FORMATS:
            raise ValueError(f"unknown save format {fmt!r}")
        path = Path(path)
        doc = self._doc
        vp = doc.viewport
        if self.viewport.scene is not vp.scene:
            import logging
            logging.getLogger("ingetrazo.plugins").warning(
                "Saving the project's own scene: the view in front (%s) holds "
                "another one.", type(self.viewport).__name__)
        # Backup BEFORE writing (Preferences ▸ General): the previous good
        # version survives even a save that dies mid-write — which a syncing
        # drive has actually produced (pCloud truncation).
        backup = (self.backup_override if self.backup_override is not None
                  else str(_gs.value("backup", "1")) != "0")
        if backup and path.is_file():
            import os
            import shutil
            # Copied aside, then put in place: a copy cut short (a full
            # disk) left a truncated .bak where the good one had been.
            bak = path.with_name(path.name + ".bak")
            part = bak.with_name(bak.name + ".part")
            try:
                shutil.copy2(path, part)
                os.replace(part, bak)
            except OSError:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
                self.statusBar().showMessage(
                    tr("Could not write the backup copy."), 4000)
        vp.scene.camera_home = self._camera_dict(vp)
        vp.scene.views_home = self._views_dict(doc)
        # The picture the file manager shows (None when it is off or cannot
        # be drawn: the document is saved all the same). The plain-JSON
        # layout leaves it out (see igz.save_scene).
        picture = None
        if fmt == "auto":
            from views import document_thumbnail
            picture = document_thumbnail.for_save(vp)
        stats = igz_format.save_scene(vp.scene, path, thumbnail=picture,
                                      fmt=fmt) or {}
        # What it is on disk now, for the next Automatic save.
        vp.scene.saved_layout = "json" if fmt == "json" else None
        # A clean save ends the recovery window for this document — and for
        # the slot of what it was called until now (untitled, or the old
        # name of a Save As).
        from core import autosave
        autosave.clear(path)
        autosave.clear(doc.path, untitled=doc.untitled_no)
        doc.path = path
        self._remember_recent(path)
        self._saved_version = vp.scene.version
        self._update_title()
        return dict(stats, path=str(path), format=fmt)

    def _insert_scale_figure(self, want: bool | None = None) -> None:
        """Place the scale figure in a fresh document, the classic way: OFF
        to the left of the origin, so the origin stays visible as the
        drawing reference (user request). 1.70 m
        tall. A plain group — select and Delete removes it. Added outside
        the undo history and without dirtying the document. Left out when
        Preferences say so (#221: parts for a 3D printer start on an empty
        sheet). ``want``: what a template says instead (``None``: follow
        Preferences)."""
        from core import scale_figure
        figure = (None if want is False
                  else scale_figure.chosen(force=bool(want)))
        if figure is None:
            # Still a clean new document: nothing to ask about on close.
            self._saved_version = self.viewport.scene.version
            return
        # The classic placement, measured by the user: 60-70 cm to the left
        # and 60 cm forward (toward the viewer) of the origin.
        from PySide6.QtGui import QVector3D
        at = QVector3D(-0.65, -0.60, 0.0)
        # The Engineer by default since 26-09 (Marco: «el personaje Sumari no
        # me gusta mucho, ¿ponemos el del ingeniero?»); Preferences choose
        # another person or the user's own picture (#655).
        group = self._make_billboard_person(figure.image, figure.height,
                                            figure.name, position=at)
        if group is None:
            group = self._make_billboard_person(position=at)
        if group is None:
            return
        scale_figure.mark(group)
        scene = self.viewport.scene
        scene.groups.append(group)
        scene.version += 1
        self._saved_version = scene.version

    def _make_billboard_person(self, image: str = "person_billboard.png",
                               height: float = 1.75,
                               name: str | None = None, position=None):
        """A face-me scale figure (arch-viz cutout). ``image``: a file of
        resources/components, or a full path (the user's own picture)."""
        from pathlib import Path
        from PySide6.QtGui import QImageReader
        from core.group import make_billboard_group
        from core.paths import app_root
        path = Path(image)
        if not path.is_absolute():
            path = app_root() / "resources" / "components" / image
        if not path.exists():
            return None
        size = QImageReader(str(path)).size()   # the file's header: no decoding
        if not size.isValid() or size.height() == 0:
            return None
        return make_billboard_group(str(path), height, name or tr("Person"),
                                    size.width() / size.height(),
                                    position=position)

    def _on_insert_person_2d(self, image: str = "person_billboard.png",
                             height: float = 1.75,
                             name: str | None = None) -> None:
        self.viewport.end_group_edit()
        group = self._make_billboard_person(image, height, name)
        if group is None:
            QMessageBox.warning(self, tr("Insert component"),
                                tr("Component file missing: {p}", p=image))
            return
        self._start_place(group)

    def _on_insert_faceme_image(self) -> None:
        """Insert the user's own transparent PNG as a face-me billboard —
        a cutout person, a tree photo — scaled to a chosen real height."""
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QInputDialog
        from core.group import make_billboard_group
        self.viewport.end_group_edit()
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Face-me image"), "",
            tr("Images (*.png *.webp);;All files (*)"))
        if not path_str:
            return
        img = QImage(path_str)
        if img.isNull() or img.height() == 0:
            QMessageBox.warning(self, tr("Face-me image"),
                                tr("Could not read the image."))
            return
        if not img.hasAlphaChannel():
            QMessageBox.information(
                self, tr("Face-me image"),
                tr("The image has no transparency — it will show as a "
                   "solid rectangle. A PNG with transparent background "
                   "works best."))
        height, ok = QInputDialog.getDouble(
            self, tr("Face-me image"), tr("Real height (m):"),
            1.75, 0.05, 500.0, 2)
        if not ok:
            return
        group = make_billboard_group(
            path_str, height, Path(path_str).stem,
            img.width() / img.height())
        self._start_place(group)

    def _on_insert_component(self, key: str, name: str | None = None) -> None:
        """Insert a bundled starter component as a Group at the origin,
        selected and ready to Move into place. Components are ``.igz``
        (models kept for offline use, textures packed in), ``.glb`` (the
        Sketchfab CC-BY set) or ``.obj``."""
        self.viewport.end_group_edit()
        self._start_place_shared(
            "bundled:" + key, lambda: self._build_bundled_component(key, name))

    def _build_bundled_component(self, key: str, name: str | None):
        """The bundled starter ``key`` read from its file, as a group ready
        to place — ``None`` (the user told why) when it cannot be read."""
        from core.group import Group
        from core.scene import Scene as _Scene
        from core.paths import app_root
        base = app_root() / "resources" / "components"
        temp = _Scene()
        igz_path = base / f"{key}.igz"
        glb_path = base / f"{key}.glb"
        obj_path = base / f"{key}.obj"
        if igz_path.exists():
            # Our own format: one group, its images inside the file — so a
            # bundled component needs no network and no sidecar textures.
            from formats import igz as _igz
            _igz.load_into(temp, igz_path)
            if not temp.groups:
                QMessageBox.warning(
                    self, tr("Insert component"),
                    tr("Component file missing: {p}", p=str(igz_path)))
                return None
            mesh = temp.groups[0].mesh
        elif glb_path.exists():
            from formats.glb import load_glb
            load_glb(temp, glb_path)
            mesh = temp.groups[0].mesh
            name = name or temp.groups[0].name
        elif obj_path.exists():
            from formats import obj as _obj
            _obj.load_obj(temp, obj_path)
            parts = _obj_parts(temp)
            if parts is not None:
                parts.name = name or tr(key.capitalize())
                return parts
            mesh = temp.mesh
            if not mesh.faces and temp.groups:
                # Big OBJs land as a reference group (formats/obj.py), not
                # in the loose mesh — take that mesh or we'd insert nothing.
                mesh = temp.groups[0].mesh
            # Low-poly components read as REAL models when facet seams are
            # soft (the usual import smoothing).
            from formats.fuse import soften_smooth_edges
            soften_smooth_edges(mesh, cos_threshold=0.55)
        else:
            QMessageBox.warning(
                self, tr("Insert component"),
                tr("Component file missing: {p}", p=str(glb_path)))
            return None
        return Group(mesh, name=name or tr(key.capitalize()))

    def _start_place_shared(self, source: str, build) -> None:
        """Place a library or bundled component, sharing its definition with
        the copies of it already in the model.

        Each pick read the file again and added a new, independent piece:
        four of the same 12 600-face cabinet were 50 400 faces in the model,
        and its 2 s read came back every time (Marco, 18-10). A copy now
        shares the definition — an edit inside one reaches
        them all, Make Unique parts one off — so the next pick is instant
        and the model does not swell. ``build`` reads the file; it is called
        only when no copy of ``source`` is left in the model."""
        from PySide6.QtGui import QMatrix4x4
        from core.group import copy_group
        shared = self.__dict__.setdefault("_shared_components", {})
        known = shared.get(source)
        if known is not None:
            mesh, base = known
            live = next((g for g in self.viewport.scene.groups
                         if g.mesh is mesh and g.is_component()), None)
            if live is not None:
                group = copy_group(live)
                # A fresh pick, not a copy of how that one was left: back
                # to the definition's own pose, unpainted, on no tag.
                group.xform = QMatrix4x4(base)
                group.hidden = group.locked = False
                group.material = group.layer = group.ifc = None
                group.exploded = group.explode_offset = None
                group.axes = None
                self._start_place(group)
                return
            del shared[source]
        group = build()
        if group is None:
            return
        if group.xform is None:
            group.xform = QMatrix4x4()       # its mesh becomes the definition
        group.component = True
        shared[source] = (group.mesh, QMatrix4x4(group.xform))
        self._start_place(group)

    def insert_library_component(self, entry: dict) -> None:
        """Download a model from the online library and hand it to the
        placement tool, at its real size.

        Nothing is guessed — not the unit, not the vertical, not even the
        model's own turn: the catalogue declares all three, and
        :func:`core.library.model_matrix` reproduces them. That is the
        difference with the generic importer, which has only the file and
        so has to ask (see ``_obj_unit``). The facet seams are softened
        like the bundled starters, so a low-poly piece reads as a real one.
        """
        from core import library
        if not library.model_cached(str(entry.get("id", ""))):
            # Not on disk yet: fetch it off the interface thread and place
            # it when it lands, so a slow connection never freezes the
            # window (a search result in the tray can be any model).
            pending = self.__dict__.setdefault("_library_fetches", {})
            ident = str(entry.get("id", ""))
            if ident in pending:
                return
            name = entry.get("nombre", ident)
            self.statusBar().showMessage(
                tr("Downloading “{name}”…", name=name))
            job = library.fetch_model_async(entry)
            timer = QTimer(self)
            pending[ident] = (job, timer)

            def tick():
                if not job.finished:
                    return
                timer.stop()
                timer.deleteLater()
                pending.pop(ident, None)
                self.statusBar().clearMessage()
                if job.path is None:
                    QMessageBox.warning(
                        self, tr("Component library"),
                        tr("Could not download “{name}”. Check your "
                           "connection.", name=name))
                    return
                self.insert_library_component(entry)
            timer.timeout.connect(tick)
            timer.start(100)
            return
        self.viewport.end_group_edit()
        self._start_place_shared(
            "library:" + str(entry.get("id", "")),
            lambda: self._build_library_component(entry))

    def _build_library_component(self, entry: dict):
        """The online-library model ``entry``, downloaded the first time and
        read from its OBJ, as a group ready to place — ``None`` (the user
        told why) when it cannot be had."""
        from core import library
        from core.group import Group
        from core.scene import Scene as _Scene
        from formats import obj as _obj
        from formats.fuse import soften_smooth_edges

        obj = library.model_file(entry)
        if obj is None:
            QMessageBox.warning(
                self, tr("Component library"),
                tr("Could not download “{name}”. Check your connection.",
                   name=entry.get("nombre", "")))
            return None
        temp = _Scene()
        try:
            _obj.load_obj(temp, obj,
                           matrix=library.model_matrix(entry, obj))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("Component library"), str(exc))
            return None
        parts = _obj_parts(temp)
        if parts is not None:
            # A model written as parts keeps them: one component to place,
            # its pieces inside (see formats.obj._pieces_group).
            parts.name = entry.get("nombre", "") or parts.name
            parts.source = obj.name        # a model resize keeps its size
            return parts
        mesh = temp.mesh
        if not mesh.faces and temp.groups:
            mesh = temp.groups[0].mesh       # a big OBJ lands as a group
        if not mesh.faces:
            QMessageBox.warning(
                self, tr("Component library"),
                tr("“{name}” has no geometry.", name=entry.get("nombre", "")))
            return None
        soften_smooth_edges(mesh, cos_threshold=0.55)
        piece = Group(mesh, name=entry.get("nombre", ""))
        piece.source = obj.name            # a model resize keeps its size
        return piece

    def _on_open_library(self) -> None:
        from views.library_dialog import LibraryDialog
        dialog = LibraryDialog(self)
        try:
            dialog.exec()
        finally:
            # Parented to the window, a closed dialog lived on with its
            # timer: six of them after an afternoon of inserting (29-11).
            dialog.deleteLater()

    def _text3d_dialog(self, params=None):
        """The 3D Text dialog (text, font, bold, italic, height,
        thickness) → the parameters dict, or ``None`` when cancelled or
        blank. ``params`` pre-fills it (editing an existing text).

        Height and thickness are kept in METRES, the model's unit (Marco,
        2026-09-20), and shown and typed in the DOCUMENT's units like every
        other readout (#287: a millimetre model showed them in metres) — a
        bare «20» is 20 mm there, «2cm» is 2 cm anywhere. No low ceiling:
        Rafael typed «20» for the extrusion and a 10 m cap refused it
        (2026-09-16, f000845) — the cap was the fault, not the unit."""
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                                       QFontComboBox, QFormLayout, QLineEdit)
        from PySide6.QtGui import QFont
        from core.text3d import text_params
        from views.length_field import LengthSpinBox
        params = params or {}
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("3D Text"))
        form = QFormLayout(dlg)
        text_edit = QLineEdit(params.get("text") or tr("IngeTrazo"))
        text_edit.selectAll()
        form.addRow(tr("Text:"), text_edit)
        font_box = QFontComboBox()
        if params.get("font"):
            font_box.setCurrentFont(QFont(params["font"]))
        form.addRow(tr("Font:"), font_box)
        bold_check = QCheckBox()
        bold_check.setChecked(bool(params.get("bold", True)))
        form.addRow(tr("Bold:"), bold_check)
        italic_check = QCheckBox()
        italic_check.setChecked(bool(params.get("italic", False)))
        form.addRow(tr("Italic:"), italic_check)
        # The Text box previews the letters (#1017): the chosen font, bold
        # and italic, a little larger than the dialog's own text so the
        # font's details read. Not the model height — that is in metres.
        base_size = text_edit.font().pointSizeF()

        def preview_font(*_):
            f = QFont(font_box.currentFont())
            f.setBold(bold_check.isChecked())
            f.setItalic(italic_check.isChecked())
            if base_size > 0:
                f.setPointSizeF(base_size * 1.5)
            text_edit.setFont(f)

        font_box.currentFontChanged.connect(preview_font)
        bold_check.toggled.connect(preview_font)
        italic_check.toggled.connect(preview_font)
        preview_font()
        height_spin = LengthSpinBox(minimum=0.001, maximum=1000.0)
        height_spin.setValue(float(params.get("height", 0.25)))
        form.addRow(tr("Height:"), height_spin)
        depth_spin = LengthSpinBox(minimum=0.0, maximum=1000.0)
        depth_spin.setValue(float(params.get("thickness", 0.05)))
        depth_spin.setToolTip(tr("0 leaves flat faces (no extrusion)"))
        form.addRow(tr("Extruded:"), depth_spin)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.Accepted:
            return None
        text = text_edit.text().strip()
        if not text:
            return None
        return text_params(
            text, font_box.currentFont().family(), bold_check.isChecked(),
            italic_check.isChecked(), height_spin.value(),
            depth_spin.value())

    @_repeatable("3D Text")
    def _on_insert_3d_text(self) -> None:
        """3D Text: the dialog generates REAL extruded geometry —
        a container group with ONE GROUP PER LETTER, editable later from
        the right-click menu — handed to the placement tool so it settles
        on the ground (or onto a wall) like any component."""
        from core.text3d import make_text_group
        params = self._text3d_dialog()
        if params is None:
            return
        self.viewport.end_group_edit()
        group = make_text_group(params)
        if group is None:
            QMessageBox.warning(self, tr("3D Text"),
                                tr("Could not build geometry for that text."))
            return
        self._start_place(group, align_to_face=True)

    def _selected_text3d(self, selection=None):
        """The one selected 3D-text container (a letter picked inside the
        open container counts, through its owner), else ``None``."""
        from core.group import Group
        if selection is None:
            selection = self.viewport.scene.selection
        sel = [e for e in selection if isinstance(e, Group)]
        if len(sel) != 1:
            return None
        g = sel[0]
        if getattr(g, "text3d", None):
            return g
        ctx = self.viewport.scene.edit_group
        if ctx is not None and getattr(ctx, "text3d", None):
            kids = ctx.children or ()
            if g in kids or getattr(g, "owner", None) in kids:
                return ctx
        return None

    def _on_edit_3d_text(self, group=None) -> None:
        """Reopen the 3D Text dialog on an existing text and lay the letters
        out again in place — the right-click's «Edit 3D Text…» (Rafael,
        2026-09-16: «... tampoco»; double-click keeps its usual
        meaning and enters the group). Letters reshaped by hand refuse;
        painted ones keep their paint (#731)."""
        from core.text3d import text_is_pristine
        group = group if group is not None else self._selected_text3d()
        if group is None or not getattr(group, "text3d", None):
            return
        if not text_is_pristine(group):
            self.viewport.flash_status(tr(
                "This text's letters were edited by hand, so it can no "
                "longer be regenerated as text."), 5000)
            return
        from core.text3d import TEXT_KEYS
        params = self._text3d_dialog(group.text3d)
        if params is None or params == {k: group.text3d.get(k) for k in TEXT_KEYS}:
            return
        self.apply_text3d(group, params)

    def apply_text3d(self, group, params: dict) -> bool:
        """Lay ``group``'s letters out again from ``params`` in one undo
        step — what the dialog and the Properties fields both end in
        (#731). ``False`` (with a warning) when the text would have no
        geometry, or when its letters were reshaped by hand."""
        from core.history import EditText3DCommand
        from core.text3d import make_text_group, text_is_pristine
        if not getattr(group, "text3d", None) or not text_is_pristine(group):
            return False
        if make_text_group(params) is None:
            QMessageBox.warning(self, tr("3D Text"),
                                tr("Could not build geometry for that text."))
            return False
        if self.viewport.scene.edit_group is group:
            self.viewport.end_group_edit()
        self.viewport.history.execute(EditText3DCommand(group, params))
        self.viewport.scene.select([group])
        self.viewport.update()
        return True

    def _start_place(self, group, align_to_face: bool = False,
                     anchor=None) -> None:
        """Hand a freshly built component to the placement tool: it follows
        the cursor (settling on the ground plane by default) and a click
        drops it — instead of dumping it at the origin. ``align_to_face``
        (3D text) re-orients the group onto the face under the cursor;
        ``anchor`` is the point the cursor holds (default: base centre)."""
        from tools.place_group import PlaceGroupTool
        if self.__dict__.get("_empty_on"):
            # Inserting from the empty area (its filter refuses every tool)
            # goes into the blank project behind it, like an import does:
            # bring it on show instead of refusing, or placing in a hidden
            # viewport.
            self._leave_empty_area()
        if not self._tool_allowed("place_group", PlaceGroupTool.name):
            return
        self.viewport.set_active_tool(PlaceGroupTool(
            group, align_to_face=align_to_face, anchor=anchor))
        for action in self._tool_actions.values():
            action.setChecked(False)
        self._tool_label.setText(
            tr("Tool: {name}", name=tr("Place component")))
        self._refresh_vcb()
        self.viewport.flash_status(
            tr("Click to place the component (Esc cancels)"), 4000)
        self.viewport.update()

    DOCUMENTATION_URL = "https://ingetrazo-docs.pages.dev/"

    def _on_documentation(self) -> None:
        from core.desktop_open import open_url
        open_url(self.DOCUMENTATION_URL)

    def _on_whats_new(self) -> None:
        """Help ▸ What's New: the release notes of every version."""
        from core.desktop_open import open_url
        from core.update_check import RELEASES_PAGE
        open_url(RELEASES_PAGE)

    def _on_get_models(self) -> None:
        QMessageBox.information(
            self, tr("Get more models and textures"),
            tr("Free sources that open directly in IngeTrazo:") + "<br><br>"
            "<b>Poly Haven</b> — <a href='https://polyhaven.com'>"
            "polyhaven.com</a> " + tr("(CC0: models OBJ and PBR textures)")
            + "<br><b>ambientCG</b> — <a href='https://ambientcg.com'>"
            "ambientcg.com</a> " + tr("(CC0 textures — drop the PNG into "
                                      "resources/textures)")
            + "<br><b>Sketchfab</b> — <a href='https://sketchfab.com'>"
            "sketchfab.com</a> " + tr("(filter by CC licence, download OBJ)"))


    def _import_progress(self, title):
        """A modal progress dialog + the callback the loaders call at
        milestones (big imports take ~20 s; a bar is the usual answer)."""
        from PySide6.QtWidgets import QApplication, QProgressDialog
        # Closed is not deleted: each open or import left its dialog behind
        # as a child of the window for the whole session (the release check,
        # 25-09). The previous one is surely done by the time a new one is
        # asked for, so it goes now — never more than one alive.
        old = getattr(self, "_progress_dlg", None)
        if old is not None:
            try:
                old.deleteLater()
            except RuntimeError:
                pass
        dlg = QProgressDialog(title, "", 0, 100, self)
        self._progress_dlg = dlg
        dlg.setCancelButton(None)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(400)
        dlg.setAutoClose(False)

        def cb(frac, text):
            dlg.setValue(int(frac * 100))
            dlg.setLabelText(tr(text))
            QApplication.processEvents()

        return dlg, cb

    def _parse_skp_threaded(self, skp, cb):
        """Parse ``skp`` off the UI thread, keeping the event loop responsive.

        Returns ``(payload, exc)`` — ``payload`` is the parsed geometry (or
        ``None``), ``exc`` is a ``NeedsConverter`` (the reader cannot read it), any
        other exception (real failure), or ``None``. The parse touches no
        ``Scene`` so it is safe off-thread; ``apply_payload`` runs on the UI
        thread in the caller. A local ``QEventLoop`` blocks here until the
        worker finishes, so the method stays synchronous while the window and
        its progress dialog keep painting."""
        from PySide6.QtCore import QThread, QObject, QEventLoop, Signal, Qt

        from formats import skp as skp_format

        class _Worker(QObject):
            progressed = Signal(float, str)
            finished = Signal(object, object)   # (payload, exc)

            def run(self):
                try:
                    payload = skp_format.parse_skp(
                        skp, progress=lambda f, t: self.progressed.emit(f, t))
                    self.finished.emit(payload, None)
                except Exception as exc:  # noqa: BLE001 — reported to caller
                    self.finished.emit(None, exc)

        thread = QThread(self)
        worker = _Worker()
        worker.moveToThread(thread)
        result = {}
        loop = QEventLoop()

        # The receivers MUST be bound methods of a QObject living in the UI
        # thread: a queued connection to a bare lambda/function has no
        # receiver object, so Qt runs it in the EMITTER (worker) thread —
        # the progress callback then touches the dialog and pumps events
        # off-thread, which deadlocks before the window ever paints (the
        # ".skp double-click never opens the app" freeze).
        class _Relay(QObject):
            def on_progress(self, f, t):
                cb(f, t)

            def on_finished(self, payload, exc):
                result["payload"] = payload
                result["exc"] = exc
                loop.quit()

        relay = _Relay(self)
        worker.progressed.connect(relay.on_progress, Qt.QueuedConnection)
        worker.finished.connect(relay.on_finished, Qt.QueuedConnection)
        thread.started.connect(worker.run)
        thread.start()
        loop.exec()
        thread.quit()
        thread.wait()
        worker.deleteLater()
        relay.deleteLater()
        return result.get("payload"), result.get("exc")

    def _parse_stl_threaded(self, path, scale, simplify_mode, cb,
                            report=None):
        """Parse an STL on a worker while delivering progress on the UI thread.
        ``report`` receives the survey offset (``stl.parse_stl``)."""
        from PySide6.QtCore import QEventLoop, QObject, QThread, Qt, Signal
        from formats import stl as stl_format

        class _Worker(QObject):
            progressed = Signal(float, str)
            finished = Signal(object, object)

            def run(self):
                try:
                    mesh = stl_format.parse_stl(
                        path, progress=lambda f, t: self.progressed.emit(f, t),
                        scale=scale, simplify_mode=simplify_mode,
                        report=report)
                    self.finished.emit(mesh, None)
                except Exception as exc:  # noqa: BLE001 — reported to caller
                    self.finished.emit(None, exc)

        thread = QThread(self)
        worker = _Worker()
        worker.moveToThread(thread)
        result = {}
        loop = QEventLoop()

        class _Relay(QObject):
            def on_progress(self, fraction, text):
                cb(fraction, text)

            def on_finished(self, mesh, exc):
                result["mesh"] = mesh
                result["exc"] = exc
                loop.quit()

        relay = _Relay(self)
        worker.progressed.connect(relay.on_progress, Qt.QueuedConnection)
        worker.finished.connect(relay.on_finished, Qt.QueuedConnection)
        thread.started.connect(worker.run)
        thread.start()
        loop.exec()
        thread.quit()
        thread.wait()
        worker.deleteLater()
        relay.deleteLater()
        return result.get("mesh"), result.get("exc")

    def _prepare_import_display(self, cmd, cb) -> None:
        """Pre-build the render/pick caches of freshly imported groups while
        the progress dialog is still up — otherwise the first orbit after a
        big import freezes ~5 s building them."""
        vp = self.viewport
        cb(0.97, "Preparing display…")
        for g in getattr(cmd, "added_groups", []):
            try:
                # A copy the GPU draws from its prototype needs only the
                # prototype baked, once: the copy's own bake (for picks,
                # which manage without it) cost one transformed copy of
                # the prototype per placement — 223 trees of 2 600 leaf
                # images came to 580 000 faces again (06-12).
                if vp._instanced_eligible(g):
                    from views.viewport._support import _paint_of
                    vp._proto_base_chunk(g.mesh, _paint_of(vp, g))
                else:
                    vp._group_chunk(g)
            except Exception:  # noqa: BLE001 — display cache only; never fatal
                pass
        cb(1.0, "Done")

    def _run_import(self, load, dlg, title: str, describe=str):
        """``load(scene)`` as one undo step. Returns the command, or ``None``
        when it failed: the failure has been shown (``describe`` makes its
        text) and the project is as it was.

        ``history.execute`` rolls a failed command back and does not raise,
        so the failure is caught where it happens. The rollback moves the
        version on, and nothing changed: an untouched project stays so, and
        a tab opened for this goes."""
        failure: list = []

        def guarded(scene):
            try:
                load(scene)
            except Exception as exc:  # noqa: BLE001 — surface parse errors
                failure.append(exc)
                raise               # history.execute rolls back and keeps it

        cmd = SnapshotImport(guarded)
        was_clean = not self._is_dirty()
        try:
            self.viewport.history.execute(cmd)
        except Exception as exc:  # noqa: BLE001
            failure.append(exc)
        if not failure:
            return cmd
        dlg.close()
        if was_clean:
            self._saved_version = self.viewport.scene.version
        self._update_title()
        QMessageBox.critical(self, title, describe(failure[0]))
        return None

    def _on_import_dae(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import DAE"), "",
            tr("COLLADA (*.dae);;All files (*)"))
        if not path_str:
            return
        self._import_dae_path(Path(path_str))

    def _on_import_glb(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import glTF/GLB"), "",
            tr("glTF binary (*.glb *.gltf);;All files (*)"))
        if not path_str:
            return
        self._import_glb_path(Path(path_str))

    def _import_glb_path(self, path: Path) -> bool:
        from formats import glb as glb_format
        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        moved: dict = {}

        def load(scene):
            moved["offset"] = glb_format.load_glb(scene, path, progress=cb)

        cmd = self._run_import(load, dlg, tr("Import glTF/GLB failed"))
        if cmd is None:
            return False
        self._prepare_import_display(cmd, cb)
        dlg.close()
        self.viewport.update()
        self._import_name = path.name
        self._update_title()
        self._report_import(path.name, moved.get("offset"))
        return True

    def _import_dae_path(self, path: Path) -> bool:
        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        moved: dict = {}

        def load(scene):
            moved["offset"] = dae_format.load_dae(scene, path, progress=cb)

        cmd = self._run_import(load, dlg, tr("Import DAE failed"))
        if cmd is None:
            return False
        self._prepare_import_display(cmd, cb)
        dlg.close()
        self.viewport.update()
        self._import_name = path.name
        self._update_title()
        self._report_import(path.name, moved.get("offset"))
        return True

    # ---- SKP import: IngeTrazo's own reader (formats/skp.py) -----------------
    def import_skp_path(self, skp: Path) -> bool:
        """Import ``skp`` with IngeTrazo's own pure-Python reader (offline,
        no Wine, no external converter -- see ``formats/skp.py``). A file it
        cannot read is reported, with the way around it (export COLLADA or
        OBJ from the original program)."""
        from formats import skp as skp_format
        if skp_format.can_handle(skp):
            # Heavy parse OUTSIDE the undo history, so a failed/empty parse
            # never leaves a half-applied edit.
            dlg, cb = self._import_progress(
                tr("Importing {name}…", name=skp.name))
            # The parse is heavy (seconds on a big model) and pure-Python, so
            # running it on the UI thread starves the event loop and the OS
            # paints a "not responding" ghost window. It touches no Scene, so
            # run it in a worker thread while a LOCAL event loop keeps the UI
            # (and the progress bar) alive; only apply_payload stays on the UI
            # thread below.
            payload, exc = self._parse_skp_threaded(skp, cb)
            if isinstance(exc, skp_format.NeedsConverter):
                payload = None             # unreadable: said below
            elif exc is not None:
                dlg.close()
                QMessageBox.critical(self, tr("Import SKP failed"), str(exc))
                return False
            if payload is not None:
                cmd = self._run_import(
                    lambda scene: skp_format.apply_payload(scene, payload,
                                                           progress=cb),
                    dlg, tr("Import SKP failed"))
                if cmd is None:
                    return False
                self._prepare_import_display(cmd, cb)
                dlg.close()
                self.viewport.update()
                self._import_name = skp.name
                self._update_title()
                from core.windows_recent import add_recent_document
                add_recent_document(skp)
                if payload.get("empty"):
                    # A template or blank file (#103): say so, or an empty
                    # viewport reads as a failed import.
                    self.statusBar().showMessage(tr(
                        "{name} has no geometry — nothing to import.",
                        name=skp.name), 8000)
                else:
                    # Keep the viewing direction, but frame the scene after
                    # import: the old camera may be far from the new geometry.
                    self._on_zoom_extents()
                    self.statusBar().showMessage(
                        tr("Imported {name}", name=skp.name), 3000)
                return True
            dlg.close()   # the reader could not read it: said below

        # No converter behind this: IngeTrazo reads .skp with its own
        # reader only.
        QMessageBox.warning(
            self, tr("Import SKP"),
            tr("IngeTrazo could not read {name} with its built-in .skp "
               "reader.\n\nOpen it in the program it came from and export "
               "it as COLLADA (.dae) or OBJ, then import that file here.",
               name=skp.name))
        return False

    def _on_import_skp(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import SKP"), "",
            tr("SKP (*.skp);;All files (*)"))
        if not path_str:
            return
        self.import_skp_path(Path(path_str))

    def _on_clear_texture_cache(self) -> None:
        """Empty the app's texture cache (images extracted from .skp imports
        and unpacked from .igz containers). Saved .igz documents carry their
        own copy and re-extract on open; .skp-imported faces lose their texture
        until the file is imported again — hence the confirmation."""
        from core.texture import (clear_texture_cache, texture_cache_root,
                                  texture_cache_stats)
        count, size = texture_cache_stats()
        if not count:
            QMessageBox.information(
                self, tr("Texture cache"),
                tr("The texture cache is already empty.\n\n{path}",
                   path=str(texture_cache_root())))
            return
        answer = QMessageBox.question(
            self, tr("Clear texture cache"),
            tr("Delete {count} image(s) ({mb:.1f} MB) from:\n{path}\n\n"
               "Saved .igz documents carry their own copy and rebuild it when "
               "opened. Faces textured by a .skp import that was never saved "
               "lose their texture until you import the .skp again.",
               count=count, mb=size / (1024 * 1024),
               path=str(texture_cache_root())),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        removed = clear_texture_cache()
        self.statusBar().showMessage(
            tr("Texture cache cleared ({count} files).", count=removed), 4000)

    def _obj_unit(self, path) -> "float | None":
        """The metres-per-unit factor for an OBJ, asked once per import.

        The format records no unit at all, so the file cannot say and the
        importer must not guess in silence: Sweet Home 3D's furniture is in
        centimetres and comes in a hundred times too big, while our own
        exports are metres and must round-trip untouched.

        Asked, but with the answer already filled in. Where the model's own
        size rules metres out — 200 units across is not a 200 m chair — that
        reading is preselected; where it is genuinely ambiguous the last
        choice is, so importing a folder of one library is one confirmation
        and then muscle memory. Cancel means cancel the import.
        """
        from PySide6.QtWidgets import QInputDialog
        from formats.obj import OBJ_UNITS, suggest_unit

        keys = ["m", "cm", "mm", "in", "ft"]
        labels = [tr("Metres"), tr("Centimetres"), tr("Millimetres"),
                  tr("Inches"), tr("Feet")]
        guess = suggest_unit(path)
        if guess == "m":
            guess = str(QSettings().value("import/obj_unit", "m") or "m")
        idx = keys.index(guess) if guess in keys else 0
        label, ok = QInputDialog.getItem(
            self, tr("Import OBJ"),
            tr("An OBJ file does not record its unit. What is this model in?"),
            labels, idx, False)
        if not ok:
            return None
        key = keys[labels.index(label)]
        QSettings().setValue("import/obj_unit", key)
        return OBJ_UNITS[key]

    def _on_import_igz(self) -> None:
        """Bring another IngeTrazo document in as ONE component, placed
        with a click — the classic import of a .skp. Furniture drawn in its
        own file (a pergola, an arch, a lamp post) lands in the plaza with
        its groups, materials and layers intact (see :mod:`core.insert`)."""
        start = (str(self._current_path.parent)
                 if self._current_path is not None else "")
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import IngeTrazo document"), start, IGZ_FILE_FILTER)
        if not path_str:
            return
        path = Path(path_str)
        if (self._current_path is not None
                and path.resolve() == self._current_path.resolve()):
            QMessageBox.warning(
                self, tr("Import IngeTrazo document"),
                tr("That is the document you are editing."))
            return
        try:
            comp = self.import_igz_path(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(
                self, tr("Import IngeTrazo document failed"), str(exc))
            return
        if comp is None:
            QMessageBox.warning(
                self, tr("Import IngeTrazo document"),
                tr("“{name}” has no geometry.", name=path.name))

    def import_igz_path(self, path, at=None):
        """Insert the IngeTrazo document at ``path`` as ONE component,
        without a file dialog — for extensions and scripts (issue #179,
        a palette that inserts components as the mouse moves).

        ``at=None`` hands it to the placement tool: it follows the cursor
        and a click drops it, as File ▸ Import does. ``at`` a point
        (``QVector3D`` or ``(x, y, z)`` in metres) inserts it with its
        origin there at once, in one undo step. Returns the component, or
        ``None`` when the file has no geometry; a file that cannot be read
        raises (``OSError``, ``ValueError``…), and nothing is changed."""
        from PySide6.QtGui import QVector3D
        from core.insert import import_document_as_component
        from core.scene import Scene as _Scene
        from formats import igz as _igz
        path = Path(path)
        temp = _Scene()
        _igz.load_into(temp, path)            # raises before anything moves
        self.viewport.end_group_edit()
        comp = import_document_as_component(self.viewport.scene, temp,
                                            path.stem)
        if comp is None:
            return None
        if comp.xform is None:
            # A file of loose geometry arrives as a component too, at the
            # file's axes, so its copies share it and Reload can renew it.
            from PySide6.QtGui import QMatrix4x4
            comp.xform = QMatrix4x4()
            comp.component = True
        # Loaded from an external file: a model resize keeps its size, and
        # Reload reads it again (the whole path, see core.insert).
        from core.insert import source_path
        comp.source = source_path(path)
        # The file's origin is the handle (the component axes): the
        # arch's footings, drawn below z=0, go below grade in the plaza too.
        origin = QVector3D(0.0, 0.0, 0.0)
        if at is None:
            self._start_place(comp, anchor=origin)
        else:
            from tools.place_group import PlaceGroupTool
            point = at if isinstance(at, QVector3D) else QVector3D(*at)
            PlaceGroupTool(comp, anchor=origin).place_at(self.viewport, point)
        return comp

    # ---- My Library (#1088, #354): your own folders of components -------
    def insert_library_file(self, path) -> None:
        """A double click in «My Library»: the file's component follows the
        cursor and a click drops it, as File ▸ Import ▸ IngeTrazo does."""
        path = Path(path)
        title = tr("My Library")
        if (self._current_path is not None
                and path.resolve() == self._current_path.resolve()):
            QMessageBox.warning(self, title,
                                tr("That is the document you are editing."))
            return
        try:
            comp = self.import_igz_path(path)
        except Exception as exc:  # noqa: BLE001 - any unreadable file
            QMessageBox.warning(self, title,
                                tr("Could not read {p}: {e}", p=path, e=exc))
            return
        if comp is None:
            QMessageBox.warning(self, title, tr(
                "“{name}” has no geometry.", name=path.name))

    def selected_component_definition(self, selection=None):
        """The one component the selection is made of (several copies of
        the same one count as one), or ``None``."""
        if selection is None:
            selection = self.viewport.scene.selection
        comps = [e for e in selection
                 if isinstance(e, Group) and e.is_component()]
        if not comps or len({id(g.mesh) for g in comps}) != 1:
            return None
        return comps[0]

    def _on_save_selection(self) -> None:
        """File ▸ Export ▸ IngeTrazo (.igz), selection only and
        the right click's Save Selection as .igz (#483)."""
        sel = list(self.viewport.scene.selection)
        if not sel:
            self.statusBar().showMessage(tr("Select something to save"), 4000)
            return
        from core import user_library as lib
        one = lib.selection_component(sel)
        if one is None and len(sel) == 1 and isinstance(sel[0], Group):
            one = sel[0]
        name = (one.name if one is not None and one.name
                else tr("Selection"))
        # Beside the open document (a new one: the dialog's own folder).
        suggested = lib.safe_name(name) + lib.SUFFIX
        if self._current_path is not None:
            suggested = str(self._current_path.parent / suggested)
        path_str, _ = file_dialogs.getSaveFileName(
            self, tr("Save Selection As"), suggested, IGZ_FILE_FILTER)
        if path_str:
            self.save_selection_to(Path(path_str))

    def save_selection_to(self, path):
        """Write the selection to ``path`` as a document of its own; the
        path written, or ``None`` when it failed (said in a message)."""
        from core import user_library as lib
        from views import document_thumbnail
        # The picture the file manager shows, of the selection alone. Hiding
        # the rest for it bumps the version: a saved model stays saved.
        clean = self.viewport.scene.version == self._saved_version
        picture = document_thumbnail.for_selection(self.viewport)
        if clean:
            self._saved_version = self.viewport.scene.version
        try:
            path = lib.save_selection(self.viewport.scene.selection,
                                      self.viewport.scene, path,
                                      thumbnail=picture)
        except Exception as exc:  # noqa: BLE001 - disk full, no permission…
            QMessageBox.warning(self, tr("Save Selection As"),
                                tr("Could not save {p}: {e}", p=path, e=exc))
            return None
        self.statusBar().showMessage(
            tr("Selection saved as {name}", name=path.name), 6000)
        return path

    def save_component_to_library(self, definition, folder=None):
        """Write ``definition``'s component to a file of its own in «My
        Library». With ``folder`` (a right click on a folder of the tree)
        it goes there under its own name; without, a save dialog opens in
        the folder used last. Returns the path written, or ``None``."""
        from core import user_library as lib
        name = definition.name or tr("Component")
        if folder is None:
            start = lib.last_folder()
            if start is None or not start.is_dir():
                start = lib.folders()[0]
            try:
                start.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            suggested = lib.unique_path(start, name)
            path_str, _ = file_dialogs.getSaveFileName(
                self, tr("Save to My Library"), str(suggested),
                IGZ_FILE_FILTER)
            if not path_str:
                return None
            path = Path(path_str)
        else:
            path = lib.unique_path(Path(folder), name)
        try:
            path = lib.save_component(definition, self.viewport.scene, path)
        except Exception as exc:  # noqa: BLE001 - disk full, no permission…
            QMessageBox.warning(self, tr("Save to My Library"),
                                tr("Could not save {p}: {e}", p=path, e=exc))
            return None
        lib.remember_folder(path.parent)
        if lib.is_inside(path):
            text = tr("“{name}” saved to My Library", name=path.stem)
        else:
            text = tr("“{name}” saved — that folder is not in My Library; "
                      "add it with + to see it there", name=path.stem)
        self.statusBar().showMessage(text, 6000)
        widget = getattr(getattr(getattr(self, "tray", None), "components",
                                 None), "user_library", None)
        if widget is not None:
            widget.refresh()
        return path

    @staticmethod
    def _survey_note(offset) -> str:
        """The status-bar note for a file moved near the origin on import
        (formats/recenter.py), or ``""`` when it was read where it is."""
        if not offset:
            return ""
        return "  ·  " + tr(
            "moved near the origin (survey coordinates); offset "
            "{x:,.0f}, {y:,.0f} m", x=offset[0], y=offset[1])

    def _report_import(self, name: str, offset=None) -> None:
        """«Imported name», plus the offset when the file was moved near the
        origin — then the model is framed, since it now sits elsewhere than
        its coordinates say."""
        if offset:
            self._on_zoom_extents()
        self.statusBar().showMessage(
            tr("Imported {name}", name=name) + self._survey_note(offset),
            8000 if offset else 3000)

    def _on_import_obj(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import OBJ"), "", tr("Wavefront OBJ (*.obj);;All files (*)"))
        if not path_str:
            return
        path = Path(path_str)
        scale = self._obj_unit(path)
        if scale is None:
            return
        self._import_obj_path(path, scale)

    def _import_obj_path(self, path: Path, scale: float) -> bool:
        """Import an OBJ at ``scale`` metres per unit, one undo step — the
        menu after asking the unit, and the AI bridge's ``import_file``
        (Marco, 19-11: named tools that reuse what the menus do)."""
        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        moved: dict = {}

        def load(scene):
            moved["offset"] = obj_format.load_obj(scene, path, progress=cb,
                                                  scale=scale,
                                                  require_geometry=True)

        cmd = self._run_import(load, dlg, tr("Import OBJ failed"))
        if cmd is None:
            return False
        self._prepare_import_display(cmd, cb)
        dlg.close()
        self.viewport.update()
        self._import_name = path.name
        self._update_title()
        self._report_import(path.name, moved.get("offset"))
        return True

    def _on_import_stl(self) -> None:
        from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                                       QFormLayout)

        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import STL"), "",
            tr("STL mesh (*.stl);;All files (*)"))
        if not path_str:
            return
        path = Path(path_str)
        keys = ["m", "cm", "mm", "in", "ft"]
        labels = [tr("Metres"), tr("Centimetres"), tr("Millimetres"),
                  tr("Inches"), tr("Feet")]
        settings = QSettings()
        guess = str(settings.value("import/stl_unit", "mm") or "mm")
        idx = keys.index(guess) if guess in keys else keys.index("mm")

        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Import STL"))
        form = QFormLayout(dialog)
        units = QComboBox(dialog)
        units.addItems(labels)
        units.setCurrentIndex(idx)
        form.addRow(
            tr("An STL file does not record its unit. What is this model in?"),
            units)
        simplify = QComboBox(dialog)
        simplify.addItem(tr("No mesh simplification"), "none")
        simplify.addItem(
            tr("Merge coplanar triangles on XY, XZ and YZ planes"),
            "principal")
        simplify.addItem(
            tr("Advanced: merge all coplanar surfaces"), "all")
        simplify_mode = str(
            settings.value("import/stl_simplify_mode", "principal"))
        simplify_index = simplify.findData(simplify_mode)
        simplify.setCurrentIndex(simplify_index if simplify_index >= 0 else 1)
        form.addRow(tr("Mesh simplification"), simplify)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        unit = keys[units.currentIndex()]
        scale = stl_format.STL_UNITS[unit]
        simplify_mode = simplify.currentData()
        settings.setValue("import/stl_unit", unit)
        settings.setValue("import/stl_simplify_mode", simplify_mode)
        self._import_stl_path(path, scale, simplify_mode)

    def _import_stl_path(self, path: Path, scale: float,
                         simplify_mode: str = "principal") -> bool:
        """Import an STL at ``scale`` metres per unit, one undo step — the
        menu after its dialog, and the AI bridge's ``import_file``."""
        dlg, cb = self._import_progress(
            tr("Importing {name}…", name=path.name))
        moved: dict = {}
        target, exc = self._parse_stl_threaded(
            path, scale, simplify_mode, cb, report=moved)
        if exc is not None:
            dlg.close()
            QMessageBox.critical(self, tr("Import STL failed"), str(exc))
            return False
        cmd = self._run_import(
            lambda scene: stl_format.add_stl_mesh(scene, path, target),
            dlg, tr("Import STL failed"))
        if cmd is None:
            return False
        self._prepare_import_display(cmd, cb)
        dlg.close()
        self.viewport.update()
        self._import_name = path.name
        self._update_title()
        self._report_import(path.name, moved.get("offset"))
        return True

    def _on_import_image(self) -> None:
        """Import a picture to trace over (``Import ▸ image``).

        The file is copied into the texture cache straight away, so the model
        never depends on where the user happened to leave the original — the
        same content-addressed store the .skp importer fills, which also means
        importing the same scan twice costs one copy.
        """
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import image"), "",
            tr("Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp);;"
               "All files (*)"))
        if not path_str:
            return
        self._start_image_import(Path(path_str))

    @staticmethod
    def image_path_from_mime(mime) -> Path | None:
        """The first supported local image carried by a desktop drag.

        Only actual local files are accepted.  Other URLs and model files
        keep following their normal drag/drop route instead of being consumed
        by the viewport.
        """
        if mime is None or not mime.hasUrls():
            return None
        suffixes = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
                    ".webp"}
        for url in mime.urls():
            local = url.toLocalFile()
            if not local:
                continue
            path = Path(local)
            if path.suffix.lower() in suffixes and path.is_file():
                return path
        return None

    def _start_image_import(self, path: Path,
                            drop_pixel: tuple[float, float] | None = None) -> bool:
        """Load ``path`` into the Image tool, optionally from a drop point.

        A File-menu import waits for the first placement click.  A desktop
        drop places the photo immediately at its native display size; if the
        projection cannot provide a scale, the drop still becomes the first
        corner of the ordinary interactive placement.
        """
        path = Path(path)
        from core.image_plane import image_aspect
        aspect, pw, ph = image_aspect(path)
        if pw <= 0 or ph <= 0:
            QMessageBox.critical(
                self, tr("Import image failed"),
                tr("{name} is not an image this build can read.",
                   name=path.name))
            return False
        from core.texture import cache_image
        try:
            cached = cache_image(path.read_bytes(), path.name, "imported")
        except OSError as exc:
            QMessageBox.critical(self, tr("Import image failed"), str(exc))
            return False

        from tools.image import ImageTool
        tool = ImageTool()
        tool.load(str(cached), aspect, label=path.stem)
        self.viewport.set_active_tool(tool)
        for action in self._tool_actions.values():
            action.setChecked(False)
        self._tool_label.setText(tr("Tool: {name}", name=tr("Image")))
        self._refresh_vcb()
        dropped = False
        if drop_pixel is not None:
            x, y = drop_pixel
            world = self.viewport._world_from_pixel(round(x), round(y))
            if world is not None:
                tool.work_plane = getattr(
                    self.viewport, "_last_work_plane", None)
                frame = tool.frame_for_native_size(
                    self.viewport, world, pw, ph)
                if frame is not None:
                    tool._commit(self.viewport, world, *frame)
                    self.viewport.flash_status(tr(
                        "Image placed at its natural display size — use "
                        "Image size… for an exact model width"), 5000)
                    return True
                tool.start_point = QVector3D(world)
                tool.hover_point = QVector3D(world)
                dropped = True
        if dropped:
            self.viewport.flash_status(
                tr("Image corner placed — move the pointer and click to set "
                   "its size, or type a width and press Enter (Esc cancels)"),
                7000)
        else:
            self.viewport.flash_status(
                tr("Click a corner and drag to size the image, or type a width "
                   "and press Enter (Esc cancels)"), 6000)
        self.viewport.update()
        return True

    def _on_image_size(self) -> None:
        """Resize a placed reference image to a real-world width.

        This is the step that makes a scan usable: you place it roughly, then
        measure one thing on it you already know — a wall, a scale bar — and
        type that. Proportions are kept by default, and the image grows from
        its origin corner so what you already traced stays put relative to it.
        """
        from PySide6.QtWidgets import QInputDialog
        from core.image_plane import ImagePlane
        from core.history import TransformImagePlaneCommand
        sel = [e for e in self.viewport.scene.selection
               if isinstance(e, ImagePlane)]
        if not sel:
            return
        image = sel[0]
        width, ok = QInputDialog.getDouble(
            self, tr("Image size"), tr("Width (m):"),
            image.width(), 0.0001, 1_000_000.0, 4)
        if not ok or width <= 0.0:
            return
        u, v = image.scaled(width, keep_aspect=True)
        self.viewport.history.execute(
            TransformImagePlaneCommand(image, u=u, v=v))
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Image resized to {size}", size=fmt_pair(u.length(), v.length())), 4000)

    def _on_image_opacity(self) -> None:
        """Fade a reference image so the model and its lines read over it
        (the same control the base map has)."""
        from PySide6.QtWidgets import QInputDialog
        from core.image_plane import ImagePlane
        from core.history import SetImagePlaneOpacityCommand
        sel = [e for e in self.viewport.scene.selection
               if isinstance(e, ImagePlane)]
        if not sel:
            return
        image = sel[0]
        pct, ok = QInputDialog.getInt(
            self, tr("Image opacity"), tr("Opacity (%):"),
            int(round(100 * float(getattr(image, "opacity", 1.0)))), 5, 100, 5)
        if not ok:
            return
        self.viewport.history.execute(
            SetImagePlaneOpacityCommand(image, pct / 100.0))
        self.viewport.update()

    def _on_import_orthophoto(self) -> None:
        """Import a GeoTIFF orthomosaic (a WebODM ``odm_orthophoto.tif``, a
        QGIS export) as a georeferenced reference image: the file's own
        pixel → UTM transform places it on the scene's datum at its true
        size and orientation, so the model is traced over the real ground.
        Display-only, like every reference image (invariant #4); locked on
        arrival so a stray drag never moves the survey."""
        from georef.datum import SceneDatum
        from georef.geotiff import (GeoTiffError, describe, read_info,
                                    read_rgba, rgba_to_qimage,
                                    unsupported_reason)

        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import orthomosaic"), "",
            tr("GeoTIFF (*.tif *.tiff);;All files (*)"))
        if not path_str:
            return
        path = Path(path_str)
        try:
            info = read_info(path)
        except (GeoTiffError, OSError) as exc:
            QMessageBox.critical(self, tr("Import orthomosaic"), str(exc))
            return
        if not info.georeferenced:
            QMessageBox.warning(
                self, tr("Import orthomosaic"),
                tr("{name} carries no georeference (no map transform or an "
                   "unknown coordinate system). Import it with "
                   "File ▸ Import ▸ Image and size it by hand.",
                   name=path.name))
            return
        reason = unsupported_reason(info)
        if reason:
            QMessageBox.critical(
                self, tr("Import orthomosaic"),
                tr("{name}: {reason} is not supported by this reader.",
                   name=path.name, reason=reason))
            return

        scene = self.viewport.scene
        corners = info.corners_geodetic()
        datum = getattr(scene, "georef", None)
        datum_existed = datum is not None
        if datum is None:
            # The picture knows where it is — anchor the scene on its centre
            # rather than asking for coordinates the user would look up.
            lat = sum(c[0] for c in corners) / 4.0
            lon = sum(c[1] for c in corners) / 4.0
            datum = SceneDatum(lat, lon)
            scene.georef = datum

        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        max_px = 8192
        try:
            max_px = max(1024, min(8192, int(self.viewport.max_texture_size())))
        except Exception:  # noqa: BLE001 — no GL context yet: keep the default
            pass
        try:
            rgba, factor = read_rgba(
                info, max_px=max_px,
                progress=lambda fr: (cb(fr * 0.9, "Decoding the orthomosaic…")
                                     or True))
        except (GeoTiffError, OSError, MemoryError) as exc:
            dlg.close()
            QMessageBox.critical(self, tr("Import orthomosaic"), str(exc))
            return
        cb(0.92, "Storing the picture…")
        image = rgba_to_qimage(rgba)
        del rgba
        from PySide6.QtCore import QBuffer, QByteArray
        from core.texture import cache_image
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QBuffer.WriteOnly)
        ext = "webp"
        if not image.save(buf, "WEBP", 92):        # no WebP plugin: PNG
            buf.close()
            data = QByteArray()
            buf = QBuffer(data)
            buf.open(QBuffer.WriteOnly)
            image.save(buf, "PNG")
            ext = "png"
        buf.close()
        try:
            cached = cache_image(bytes(data), f"{path.stem}.{ext}", "imported")
        except OSError as exc:
            dlg.close()
            QMessageBox.critical(self, tr("Import orthomosaic"), str(exc))
            return
        dlg.close()

        # Place it: the plane's origin is the picture's bottom-left, u its
        # width, v its height — the corners come in that order, already
        # turned by the datum's north angle. On the datum plane (Z = 0),
        # like the base map.
        from core.image_plane import ImagePlane
        from core.history import AddImagePlaneCommand
        bl, br, _tr, tl = [datum.geodetic_to_local(lat, lon)
                           for lat, lon in corners]
        u, v = br - bl, tl - bl
        aspect = v.length() / u.length() if u.length() > 1e-9 else 1.0
        plane = ImagePlane(str(cached), bl, u, v, aspect=aspect,
                           name=path.stem, locked=True)
        self.viewport.history.execute(AddImagePlaneCommand(plane))
        if not datum_existed:
            lo, hi = QVector3D(bl), QVector3D(bl)
            for c in plane.corners():
                lo = QVector3D(min(lo.x(), c.x()), min(lo.y(), c.y()), 0.0)
                hi = QVector3D(max(hi.x(), c.x()), max(hi.y(), c.y()), 0.0)
            self.georef_tray.base_map.setup_for_bounds(datum, lo, hi)
            self.viewport.camera.set_view("top")
            self.viewport.camera.fit_to(lo, hi)
        self.georef_tray.on_scene_changed()
        self.viewport.update()
        w_m, h_m = u.length(), v.length()
        self.statusBar().showMessage(
            tr("Imported {name} — {w:.0f} × {h:.0f} m, {info}{reduced}",
               name=path.name, w=w_m, h=h_m, info=describe(info),
               reduced=(tr(", reduced {k}×", k=factor) if factor > 1 else "")),
            8000)

    def _unlock_image(self, image) -> None:
        """Unlock one reference image (from the right-click over it) and
        select it, so the next click can move, resize or delete it."""
        image.locked = False
        scene = self.viewport.scene
        scene.select([image])
        scene.version += 1
        self.viewport.update()
        self.statusBar().showMessage(
            tr("Image unlocked: {name}", name=image.name), 3000)

    def _lock_groups(self, groups) -> None:
        """Lock the groups (the right-click's Lock): one undoable step,
        leaving first the edit of any of them that is open — as the
        Browser's padlock does."""
        from core.history import LockCommand
        from core import outliner
        scene = self.viewport.scene
        groups = [g for g in groups if not getattr(g, "locked", False)]
        if not groups:
            return
        if any(g is scene.edit_group or g in outliner.open_path(scene)
               for g in groups):
            self.viewport.end_group_edit()
        self.viewport.history.execute(LockCommand(groups, True))
        self.viewport.update()

    def _unlock_group(self, group) -> None:
        """Unlock one group (from the right-click over it), one undoable
        step, and select it, so the next click can move or open it."""
        from core.history import LockCommand
        scene = self.viewport.scene
        self.viewport.history.execute(LockCommand([group], False))
        self.viewport.select_locked_group(None)
        if scene.entity_selectable(group):
            scene.select([group])
        self.viewport.update()

    def _delete_image(self, image) -> None:
        """Delete one reference image (from the right-click over it)."""
        from core.history import DeleteImagePlanesCommand
        self.viewport.history.execute(DeleteImagePlanesCommand([image]))
        self.viewport.scene.selection.discard(image)
        self.viewport.update()

    def add_appimage_to_menu(self) -> None:
        """Write the launcher + icon for the running AppImage."""
        from core.appimage import appimage_path, integrate
        img = appimage_path()
        if img is None:
            return
        try:
            f = integrate(img)
        except OSError as exc:
            QMessageBox.warning(self, tr("Add to the applications menu"),
                                str(exc))
            return
        self.statusBar().showMessage(
            tr("Launcher added: {path}", path=str(f)), 6000)

    def remove_appimage_from_menu(self) -> None:
        from core.appimage import remove
        remove()
        self.statusBar().showMessage(
            tr("Launcher removed from the applications menu"), 5000)

    def _on_explode_image(self) -> None:
        """Explode the selected reference images into real geometry: each
        becomes a group holding one face textured with its picture, where the
        image was (#687: an imported image could not be painted with, sampled
        or exploded — it is a tracing underlay until you say otherwise). One
        undo step puts the images back."""
        from core.history import (CompoundCommand, DeleteImagePlanesCommand,
                                  InsertGroupCommand)
        from core.image_plane import ImagePlane
        scene = self.viewport.scene
        images = [e for e in scene.selection if isinstance(e, ImagePlane)]
        pairs = [(im, im.as_group()) for im in images]
        pairs = [(im, g) for im, g in pairs if g is not None]
        if not pairs:
            return
        cmds = [DeleteImagePlanesCommand([im for im, _g in pairs])]
        cmds += [InsertGroupCommand(g) for _im, g in pairs]
        self.viewport.history.execute(CompoundCommand(cmds))
        scene.selection.update(g for _im, g in pairs)
        scene.version += 1
        self.viewport.update()

    def _on_toggle_image_lock(self) -> None:
        """Lock an image so clicks fall through to what you are drawing on top
        of it — the usual state once a scan is aligned."""
        from core.image_plane import ImagePlane
        for image in [e for e in self.viewport.scene.selection
                      if isinstance(e, ImagePlane)]:
            image.locked = not image.locked
        self.viewport.scene.version += 1
        self.viewport.update()

    def activate_select_tool(self) -> None:
        """Back to Select — what the Image tool calls once a picture is
        placed, so the next click doesn't stamp a second copy."""
        self._activate_tool("select")

    def _on_import_dwg(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import DWG"), "",
            tr("AutoCAD DWG (*.dwg);;All files (*)"))
        if path_str:
            self._import_dwg_path(Path(path_str))

    def _import_dwg_path(self, path: Path, options=None) -> bool:
        """Import a DWG through the LibreDWG satellite (D3): convert to a
        temporary DXF, feed the DXF pipeline, discard the temp. The user
        never sees the intermediate — IngeCAD's dwg_bridge pattern."""
        from formats.dwg_bridge import (DwgBridgeError, DwgConverter,
                                        discard_temp_dxf, have_dwg_support)

        if not have_dwg_support():
            QMessageBox.critical(
                self, tr("Import DWG failed"),
                tr("The LibreDWG converter (dwg2dxf) is not available in "
                   "this installation.") + "\n\n" +
                tr("To work on the drawing anyway: save it as DXF from your "
                   "CAD program (or convert it with a free DWG → DXF "
                   "converter such as ODA File Converter), then File ▸ "
                   "Import ▸ AutoCAD DXF."))
            return False
        dlg, _cb = self._import_progress(tr("Importing {name}…",
                                            name=path.name))
        # The converter runs in a QProcess under a local event loop: the
        # window stays alive and Cancel kills the process (#401).
        dlg.setRange(0, 0)
        dlg.setLabelText(tr("Converting DWG…"))
        dlg.setCancelButtonText(tr("Cancel"))
        converter = DwgConverter(self)
        dlg.canceled.connect(converter.cancel)
        try:
            dxf = converter.convert(path)
        except DwgBridgeError as exc:
            dlg.close()
            if exc.kind == "cancelled":
                self.statusBar().showMessage(tr("DWG import cancelled."), 5000)
            else:
                QMessageBox.critical(self, tr("Import DWG failed"),
                                     self._dwg_failure_text(exc))
            return False
        finally:
            converter.deleteLater()
        dlg.close()
        try:
            ok = self._import_dxf_path(dxf, label=path, options=options)
        finally:
            discard_temp_dxf(dxf)
        return ok

    @staticmethod
    def _dwg_failure_text(exc) -> str:
        """The translated message for a failed or timed-out conversion."""
        if exc.kind == "timeout":
            head = tr("The DWG conversion took too long and was stopped.")
        else:
            head = (tr("The DWG converter could not convert this drawing.")
                    + "\n" + tr("Details: {details}", details=str(exc)))
        return head + "\n\n" + tr(
            "To work on the drawing anyway: save it as DXF from your "
            "CAD program (or convert it with a free DWG → DXF "
            "converter such as ODA File Converter), then File ▸ "
            "Import ▸ AutoCAD DXF.")

    def _on_import_dxf(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import DXF"), "",
            tr("AutoCAD DXF (*.dxf);;All files (*)"))
        if path_str:
            self._import_dxf_path(Path(path_str))

    def _import_dxf_path(self, path: Path, label: "Path | None" = None,
                         options=None) -> bool:
        """Import a DXF: 2D CAD linework as tagged layer groups (D1). The
        unit comes from the header; a unitless file is asked about, the OBJ
        importer's rule — never guess in silence. ``label`` is the file the
        USER opened when ``path`` is an intermediate (the DWG bridge).

        ``options`` answers the question in advance, for the AI bridge
        where nobody is at the screen (Marco, 19-11): ``(scale,
        make_faces)``, the scale ``None`` for the drawing's own
        suggestion."""
        shown = label or path
        from formats.dxf_in import (load_dxf, open_document,
                                    suggest_unit_scale)

        # ALWAYS confirmed, suggestion preselected (the OBJ importer's
        # doctrine: asked, but with the answer already filled in). The
        # suggestion measures the drawing itself, because CAD headers lie —
        # this session's test plan declares millimetres while drawn in
        # metres. Parsed once; the same document feeds the load.
        try:
            doc = open_document(path)
        except Exception as exc:  # noqa: BLE001 — unreadable file
            QMessageBox.critical(self, tr("Import DXF failed"), str(exc))
            return False
        suggested, _code = suggest_unit_scale(doc)
        if options is None:
            options = self._dxf_options(shown, suggested)
            if options is None:
                return False
        scale, make_faces = options
        if scale is None:
            scale = suggested or 1.0
        dlg, cb = self._import_progress(tr("Importing {name}…",
                                           name=shown.name))
        stats: dict = {}

        def load(scene):
            stats.update(load_dxf(scene, path, progress=cb, scale=scale,
                                  doc=doc, name=shown.stem,
                                  make_faces=make_faces))

        cmd = self._run_import(
            load, dlg, (tr("Import DWG failed") if label is not None
                        else tr("Import DXF failed")),
            describe=lambda exc: self._dxf_failure_text(exc, shown))
        if cmd is None:
            return False
        self._prepare_import_display(cmd, cb)
        dlg.close()
        # A plan drawn kilometres from the origin (or huge next to the 20 m
        # default camera) reads as "nothing imported" without this.
        self._on_zoom_extents()
        self.viewport.update()
        self._import_name = shown.name
        self._update_title()
        msg = tr("Imported {name}: {edges} edges in {groups} tagged groups",
                 name=shown.name, edges=stats.get("edges", 0),
                 groups=stats.get("groups", 0))
        if make_faces:
            msg += "  ·  " + tr("{n} faces made from closed outlines",
                                n=stats.get("outline_faces", 0))
        if stats.get("points"):
            msg += "  ·  " + tr("{n} points as guide points",
                                n=stats["points"])
        msg += self._survey_note(stats.get("offset"))
        self.statusBar().showMessage(msg, 8000)
        return True

    @staticmethod
    def _dxf_failure_text(exc, shown) -> str:
        from formats.dxf_in import NothingToImport
        if not isinstance(exc, NothingToImport):
            return str(exc)
        text = tr("“{name}” was read, but it has nothing that can be imported: "
                  "no lines, polylines, arcs, circles, ellipses, splines or "
                  "faces in the model space.", name=shown.name)
        if exc.skipped:
            kinds = ", ".join(f"{kind} ×{n}"
                              for kind, n in sorted(exc.skipped.items()))
            text += "\n\n" + tr("Left out: {kinds}", kinds=kinds)
        return text

    def _dxf_options(self, path, header_scale=None
                     ) -> "tuple[float, bool] | None":
        """``(scale, make_faces)`` for a drawing, or ``None`` if cancelled.
        The header's declaration of the unit (when there is one) arrives
        preselected; without one, the last answer does, and the last answer
        about faces too — importing a batch from one office is Enter, Enter,
        Enter. Faces start off (#1109): the classic CAD linework, and the
        speed on big drawings, unless asked for."""
        from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog,
                                       QDialogButtonBox, QVBoxLayout)

        keys = ["mm", "cm", "m", "in", "ft"]
        factors = {"mm": 0.001, "cm": 0.01, "m": 1.0,
                   "in": 0.0254, "ft": 0.3048}
        labels = [tr("Millimetres"), tr("Centimetres"), tr("Metres"),
                  tr("Inches"), tr("Feet")]
        by_scale = {v: k for k, v in factors.items()}
        last = (by_scale.get(header_scale)
                or str(QSettings().value("import/dxf_unit", "mm") or "mm"))
        idx = keys.index(last) if last in keys else 0
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Import DXF"))
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(
            tr("What unit is this drawing in? (CAD headers often lie)")))
        combo = QComboBox(dlg)
        combo.addItems(labels)
        combo.setCurrentIndex(idx)
        lay.addWidget(combo)
        faces = QCheckBox(tr("Create faces from closed planar outlines"), dlg)
        faces.setToolTip(tr("Slower on big drawings. You can also do it "
                            "later, with the lines selected: Tools ▸ Make "
                            "Faces."))
        faces.setChecked(QSettings().value("import/dxf_make_faces", False,
                                           type=bool))
        lay.addWidget(faces)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dlg)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() != QDialog.Accepted:
            return None
        key = keys[combo.currentIndex()]
        QSettings().setValue("import/dxf_unit", key)
        QSettings().setValue("import/dxf_make_faces", faces.isChecked())
        return factors[key], faces.isChecked()

    def _on_import_photomesh(self) -> None:
        """Import a WebODM/ODM photogrammetric survey as georeferenced reference
        geometry (Track G, G6) — the drone flight you then trace on top of.

        Display-only: it goes to ``scene.photo_mesh``, never through the
        topology engine (invariant #4).
        """
        from georef.datum import SceneDatum, utm_inverse
        from georef.photomesh import find_anchor, load_odm_obj

        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import photogrammetric mesh"), "",
            tr("ODM textured model (*.obj);;All files (*)"))
        if not path_str:
            return
        path = Path(path_str)

        scene = self.viewport.scene
        anchor = find_anchor(path)
        datum = getattr(scene, "georef", None)
        datum_existed = datum is not None
        if datum is None:
            # The survey knows where it is — anchor the scene on it rather than
            # making the user type coordinates they'd have to look up.
            if anchor is None:
                QMessageBox.warning(
                    self, tr("Import photogrammetric mesh"),
                    tr("This model is not georeferenced and the scene has no "
                       "datum yet. Set a location in the Terrain tray first, or "
                       "pick an ODM export that includes "
                       "odm_georeferencing_model_geo.txt."))
                return
            lat, lon = utm_inverse(anchor.east, anchor.north,
                                   anchor.zone, anchor.northern)
            datum = SceneDatum(lat, lon)
            scene.georef = datum

        # Load with ODM's own heights untouched (ground_ref=0). The scene's
        # vertical zero is decided below, from the survey alone — never from the
        # DEM, which is a different vertical datum and would also make the
        # result depend on whether tiles had downloaded yet.
        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        mesh, images, exc = self._load_photomesh_threaded(path, datum, 0.0, cb)
        if exc is not None:
            dlg.close()
            QMessageBox.critical(self, tr("Import failed"), str(exc))
            return
        if mesh is None or mesh.triangle_count == 0:
            dlg.close()
            self.statusBar().showMessage(
                tr("No triangles found in the model."), 4000)
            return

        # ---- The vertical zero ------------------------------------------
        # The scene works in local metres, so the survey's ~1750 m of altitude
        # has to come off. What matters is that the amount taken off is
        # RECORDED: datum.alt is the absolute elevation of local Z=0, so every
        # elevation can be reported as a real altitude instead of a number
        # floating above an unknown reference.
        from georef.photomesh import vertical_origin
        if datum_existed and datum.alt:
            # An established scene already has a vertical zero; a second survey
            # joins it rather than redefining it, or the two would not line up.
            origin = float(datum.alt)
        else:
            origin = vertical_origin(mesh)
            if origin is None:
                origin = 0.0
            datum.alt = origin

        if origin:
            mesh.vertices[:, 2] -= origin
            mesh.invalidate_index()     # the geometry moved under the index

        mesh.visible = True
        # Its own layer, so switching the survey off to look at what you drew
        # doesn't take your model with it.
        from core.layers import SURVEY_LAYER, Layer
        if scene.layer(SURVEY_LAYER) is None:
            scene.layers.append(Layer(SURVEY_LAYER))
        mesh.layer = SURVEY_LAYER
        # Keep the downscaled atlases on the mesh so saving the document does
        # not depend on the ODM export still being where it was imported from.
        mesh.images = images or {}
        scene.photo_mesh = mesh
        self.viewport.upload_photo_mesh(mesh, mesh.images)
        self.georef_tray.base_map.sync_photo_mesh()
        self.georef_tray.base_map.sync_point_clouds()

        # Point the base map at the flown ground. Survey and imagery already
        # share the datum, so they line up by construction — but the tile layer
        # only fetches the area it was told to capture, and by default that's a
        # square at the origin. Without this the imagery is simply absent under
        # the survey, which looks exactly like "it doesn't line up".
        mn, mx = mesh.bounds()
        if mn is not None:
            self.georef_tray.base_map.setup_for_bounds(datum, mn, mx)
        self.georef_tray.raise_()
        dlg.close()
        if mn is not None:
            self.viewport.camera.set_view("iso")
            self.viewport.camera.fit_to(mn, mx)
        self.viewport.update()
        missing = mesh.missing_textures
        if missing:
            self.statusBar().showMessage(
                tr("Imported {name} — {n} texture(s) not found").format(
                    name=path.name, n=len(missing)), 6000)
        else:
            self.statusBar().showMessage(
                tr("Imported {name} — {t} triangles").format(
                    name=path.name, t=f"{mesh.triangle_count:,}"), 4000)

    def _on_photo_progress(self, fraction: float, text: str) -> None:
        """Progress from the import worker, delivered on the UI thread."""
        callback = getattr(self, "_photo_progress", None)
        if callback is not None:
            callback(fraction, text)

    def _load_photomesh_threaded(self, path, datum, ground, cb):
        """Parse the OBJ and decode its atlases off the UI thread.

        Both halves are slow enough to freeze the window — the real survey this
        was built against is 40 MB of OBJ plus 455 MB of PNG, and one atlas
        alone takes ~9 s to decode the first time. Neither touches ``Scene``,
        so both are safe off-thread; the GL upload stays with the caller.
        """
        from PySide6.QtCore import QEventLoop, QObject, QThread, Qt, Signal

        from georef.photomesh import load_atlas, load_odm_obj, plan_texture_sizes

        gl_max = self.viewport.max_texture_size()

        class _Worker(QObject):
            progressed = Signal(float, str)
            finished = Signal(object, object, object)   # (mesh, images, exc)

            def run(self):
                try:
                    self.progressed.emit(0.05, "Reading mesh…")
                    mesh = load_odm_obj(path, datum, ground_ref=ground)

                    from PySide6.QtGui import QImageReader
                    sizes, index_of = [], []
                    for i, material in enumerate(mesh.materials):
                        if material.texture is None or not material.texture.is_file():
                            continue
                        reader = QImageReader(str(material.texture))
                        size = reader.size()
                        if not size.isValid():
                            continue
                        sizes.append((size.width(), size.height()))
                        index_of.append(i)

                    targets = plan_texture_sizes(sizes, gl_max)
                    images = {}
                    for n, (i, target) in enumerate(zip(index_of, targets)):
                        self.progressed.emit(
                            0.15 + 0.85 * n / max(1, len(index_of)),
                            "Loading textures…")
                        image = load_atlas(mesh.materials[i].texture, target)
                        if not image.isNull():
                            images[i] = image
                    self.finished.emit(mesh, images, None)
                except Exception as exc:  # noqa: BLE001 — reported to caller
                    self.finished.emit(None, None, exc)

        thread = QThread(self)
        worker = _Worker()
        worker.moveToThread(thread)
        result = {}

        # A BOUND METHOD, not a lambda. A queued connection to a bare lambda has
        # no receiver QObject to marshal into, so Qt ends up running it on the
        # *worker* thread and the progress dialog's timer gets stopped
        # cross-thread ("Timers cannot be stopped from another thread"). Bound
        # to ``self``, delivery lands on the UI thread where the dialog lives.
        self._photo_progress = cb
        worker.progressed.connect(self._on_photo_progress, Qt.QueuedConnection)

        loop = QEventLoop()

        def _done(mesh, images, exc):
            result.update(mesh=mesh, images=images, exc=exc)
            loop.quit()

        worker.finished.connect(_done, Qt.QueuedConnection)
        thread.started.connect(worker.run)
        thread.start()
        loop.exec()
        thread.quit()
        thread.wait()
        worker.deleteLater()
        return result.get("mesh"), result.get("images"), result.get("exc")

    def _on_import_point_cloud(self) -> None:
        """Import a point cloud (``georef.pointcloud``) as reference to model
        over: one undo step, on the point-cloud layer (locked as it comes
        in, so the scan is not knocked out of place)."""
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import point cloud"), "",
            tr("Point clouds (*.las *.laz *.ply *.xyz *.txt *.csv *.pts);;"
               "All files (*)"))
        if path_str:
            self.import_point_cloud(Path(path_str))

    def import_point_cloud(self, path: Path) -> bool:
        """Read ``path`` off the UI thread and add it to the document. A
        second cloud reuses the first one's offset so the scans line up.
        A COPC file is LINKED, not read whole (``georef.copc_cloud``):
        here only its header and index are read; its points come in the
        background as the views draw it."""
        from PySide6.QtGui import QVector3D

        from core.history import AddPointCloudCommand
        from core.layers import POINT_CLOUD_LAYER
        from georef.pointcloud import DEFAULT_MAX_POINTS

        scene = self.viewport.scene
        offset = next((c.offset for c in scene.point_clouds
                       if c.offset is not None), None)
        try:
            cap = int(QSettings().value("import/pointcloud_max_points",
                                        DEFAULT_MAX_POINTS))
        except (TypeError, ValueError):
            cap = DEFAULT_MAX_POINTS
        dlg, cb = self._import_progress(tr("Importing {name}…", name=path.name))
        cloud, exc = self._load_point_cloud_threaded(path, cap, offset, cb)
        dlg.close()
        if exc is not None or cloud is None:
            template = getattr(exc, "template", None)
            text = (tr(template, **exc.fields) if template is not None
                    else str(exc))
            QMessageBox.critical(self, tr("Import failed"), text)
            return False
        # Its own layer, made LOCKED when the import creates it, as a scan
        # is meant to stay where its survey put it: a click on it reaches
        # the model drawn over it, and no tool takes it until the layer is
        # unlocked (#1920). One the user already unlocked stays unlocked.
        cloud.layer = POINT_CLOUD_LAYER
        # A linked cloud's nodes are asked for by the views at their next
        # frame, those their cameras need (views/viewport/streamed_clouds).
        self.viewport.history.execute(AddPointCloudCommand(cloud))
        self.georef_tray.base_map.sync_point_clouds()
        lo, hi = cloud.world_bounds()
        if lo is not None:
            self.viewport.camera.fit_box(QVector3D(*map(float, lo)),
                                         QVector3D(*map(float, hi)))
        self.viewport.update()
        note = self._survey_note(cloud.offset)
        if cloud.streamed:
            note += "  ·  " + tr("Linked, not copied into the document: "
                                 "keep the file where it is")
        elif cloud.thinned:
            note += "  ·  " + tr(
                "{kept:,} of {total:,} points kept",
                kept=cloud.point_count, total=cloud.total_points)
        # Why a click on the scan selects nothing and no tool moves it: say
        # so while the layer is locked, not after the user unlocked it.
        layer = scene.layer(POINT_CLOUD_LAYER)
        if layer is not None and layer.locked:
            note += "  ·  " + tr(
                "On the locked «{layer}» layer: unlock it to move the cloud",
                layer=POINT_CLOUD_LAYER)
        self.statusBar().showMessage(
            tr("Imported {name}", name=path.name) + note, 8000)
        return True

    def _index_point_clouds(self) -> None:
        """Make the snap index of the document's clouds on a thread
        (``georef.pointcloud.index_in_background``). An opened scan has
        none — the import makes it in its reading thread, a document does
        not store it — and the first hover made it on the UI thread: the
        cursor stood still for a second or more over five million points.
        The snap leaves a cloud out until its index is there.
        ``_cloud_indexing`` is the thread, or ``None``. A linked cloud has
        no points to index (the snap leaves it out for now)."""
        from georef.pointcloud import index_in_background
        clouds = [c for c in getattr(self.viewport.scene, "point_clouds",
                                     None) or () if not c.streamed]
        self._cloud_indexing = index_in_background(clouds) if clouds else None

    def _find_linked_clouds(self) -> None:
        """Look for the files of the document's linked point clouds — off
        the UI thread (``georef.copc_loader``): a scan on a drive that does
        not answer must not hold the window — and say once which could not
        be opened (:meth:`_on_linked_clouds_found`)."""
        clouds = [c for c in getattr(self.viewport.scene, "point_clouds",
                                     None) or () if c.streamed]
        if not clouds:
            return
        from georef.copc_loader import copc_loader
        copc_loader().resolve(clouds, done=self._on_linked_clouds_found)

    def _on_linked_clouds_found(self, clouds) -> None:
        """The linked clouds of an opened document have their answers: the
        trays and views show them, and the status bar names those that
        could not be opened (their boxes stay drawn)."""
        lost = [c for c in clouds if c.status != "ready"]
        tray = getattr(self, "georef_tray", None)
        if tray is not None:
            tray.base_map.sync_point_clouds()
        for vp in self.all_viewports():
            vp.update()
        if lost:
            self.statusBar().showMessage(tr(
                "Linked point clouds not opened: {names}. Find them with "
                "«Relocate…» in Site and terrain.",
                names=", ".join(c.name for c in lost)), 12000)

    def relocate_point_cloud(self, cloud, path=None) -> bool:
        """Point the linked ``cloud`` at its file again — asked for with a
        file dialog unless ``path`` is given — as one undo step
        (``RelinkPointCloudCommand``). The file is opened off the UI
        thread; picking it is the user's say-so to open a file on another
        computer, which the document alone never gets."""
        import os
        from core.history import RelinkPointCloudCommand
        from georef.copc_cloud import NoEngine, network_host, open_file
        if path is None:
            start = ""
            if network_host(cloud.path) is None:
                start = os.path.dirname(cloud.path)
            path_str, _ = file_dialogs.getOpenFileName(
                self, tr("Relocate «{name}»", name=cloud.name), start,
                tr("COPC point clouds (*.copc.laz);;All files (*)"))
            if not path_str:
                return False
            path = Path(path_str)
        path = Path(path)
        dlg, cb = self._import_progress(tr("Opening {name}…", name=path.name))
        opened, exc = self._read_off_ui(lambda: open_file(path), cb)
        dlg.close()
        if exc is not None or opened is None:
            if isinstance(exc, NoEngine):
                text = tr(exc.template, **exc.fields)
            else:
                text = (tr("{name}: the file cannot be read", name=path.name)
                        + "\n\n" + (str(exc) or type(exc).__name__))
            QMessageBox.warning(self, tr("Open failed"), text)
            return False
        self.viewport.history.execute(RelinkPointCloudCommand(cloud, opened))
        self.georef_tray.base_map.sync_point_clouds()
        for vp in self.all_viewports():
            vp.update()
        return True

    def _load_point_cloud_threaded(self, path, cap, offset, cb):
        """``(cloud, exc)``: the file read off the UI thread — a scanner
        station is hundreds of megabytes; a COPC file is linked, its
        header and index read (``georef.copc_cloud.load_or_link``).
        Nothing here touches ``Scene``."""
        from georef.copc_cloud import load_or_link
        return self._read_off_ui(lambda: load_or_link(path, cap, offset),
                                 cb)

    def _read_off_ui(self, work, cb):
        """``(result, exc)`` of ``work()`` run on a thread of its own while
        the window waits in an event loop (the import's progress bar
        stays alive). ``work`` must not touch ``Scene``."""
        from PySide6.QtCore import QEventLoop, QObject, QThread, Qt, Signal

        class _Worker(QObject):
            progressed = Signal(float, str)
            finished = Signal(object, object)       # (result, exc)

            def run(self):
                try:
                    self.progressed.emit(0.1, "Reading points…")
                    self.finished.emit(work(), None)
                except Exception as exc:  # noqa: BLE001 — reported to caller
                    self.finished.emit(None, exc)

        thread = QThread(self)
        worker = _Worker()
        worker.moveToThread(thread)
        result = {}
        loop = QEventLoop()

        # Both answers through a QObject of the UI thread, as in
        # _parse_skp_threaded, so they come in the order they were sent. The
        # end went to a bare function, which a queued connection runs on
        # the worker: its loop.quit() returned here before the progress was
        # delivered, and that progress came after the caller had closed the
        # bar and showed it again, window-modal with no Cancel, over the
        # window until closed by hand. A COPC link reads only a header, so
        # its import nearly always did.
        class _Relay(QObject):
            def on_progress(self, fraction, text):
                cb(fraction, text)

            def on_finished(self, value, exc):
                result.update(value=value, exc=exc)
                loop.quit()

        relay = _Relay(self)
        worker.progressed.connect(relay.on_progress, Qt.QueuedConnection)
        worker.finished.connect(relay.on_finished, Qt.QueuedConnection)
        thread.started.connect(worker.run)
        thread.start()
        loop.exec()
        thread.quit()
        thread.wait()
        worker.deleteLater()
        relay.deleteLater()
        return result.get("value"), result.get("exc")

    def _on_import_georef(self) -> None:
        """Import a KML/KMZ/GeoJSON alignment as georeferenced GeoPath traces —
        located via the datum, ready to profile / measure (Track G)."""
        from georef.geoimport import load_features
        from georef.datum import SceneDatum
        from georef.geopath import GeoPath
        from core.history import AddGeoPathCommand, CompoundCommand

        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Import georef"), "",
            tr("Georef (*.kml *.kmz *.geojson *.json);;All files (*)"))
        if not path_str:
            return
        try:
            feats = load_features(Path(path_str))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("Import failed"), str(exc))
            return
        feats = [f for f in feats if len(f.points) >= 2]
        if not feats:
            self.statusBar().showMessage(
                tr("No lines or polygons found in the file."), 4000)
            return

        scene = self.viewport.scene
        datum = getattr(scene, "georef", None)
        if datum is None:      # anchor the scene at the imported data's centre
            pts = [p for f in feats for p in f.points]
            datum = SceneDatum(sum(p[0] for p in pts) / len(pts),
                               sum(p[1] for p in pts) / len(pts))
            scene.georef = datum

        cmds = []
        for f in feats:
            local = [datum.geodetic_to_local(la, lo) for la, lo in f.points]
            cmds.append(AddGeoPathCommand(GeoPath(local, closed=f.closed,
                                                  name=f.name)))
        self.viewport.history.execute(
            cmds[0] if len(cmds) == 1 else CompoundCommand(cmds))

        # Sync the base-map panel + set a reference capture around the import.
        self.georef_tray.base_map.setup_for_import(datum, scene.geo_paths)
        self.georef_tray.raise_()
        # Frame the imported traces (top view).
        self._frame_geo_paths(scene.geo_paths)
        self.statusBar().showMessage(
            tr("Imported {n} feature(s) from {name}").format(
                n=len(feats), name=Path(path_str).name), 4000)

    def _frame_geo_paths(self, paths) -> None:
        from PySide6.QtGui import QVector3D
        pts = [p for gp in paths for p in gp.points]
        if not pts:
            return
        mn = QVector3D(min(p.x() for p in pts), min(p.y() for p in pts), 0.0)
        mx = QVector3D(max(p.x() for p in pts), max(p.y() for p in pts), 0.0)
        self.viewport.camera.set_view("top")
        self.viewport.camera.fit_to(mn, mx)
        self.viewport.update()

    def _on_export_ifc(self) -> None:
        self.viewport.end_group_edit()
        from core.bim import collect_objects
        if not collect_objects(self.viewport.scene):
            QMessageBox.information(
                self, tr("Export IFC"),
                tr("Nothing to export: tag geometry in the BIM panel first "
                   "(only tagged objects go to IFC)."))
            return
        # Schema identifiers are technical names in every language. Retain
        # the existing translated IFC4/All files filters and default.
        ifc43_filter = "IFC4.3 ADD2 (*.ifc)"
        filters = tr("IFC4 (*.ifc);;All files (*)").split(";;")
        filters.insert(1, ifc43_filter)
        from core.turkiye_delivery import PROFILE, ui as delivery_ui
        delivery_filter = delivery_ui("Türkiye IFC4.3 profile") + " (*.ifc)"
        filters.insert(2, delivery_filter)
        path_str, selected_filter = file_dialogs.getSaveFileName(
            self, tr("Export IFC"), "model.ifc", ";;".join(filters))
        if not path_str:
            return
        path = Path(path_str)
        # A passing message, not the bar's standing text (it came back
        # once «Exported» timed out, and stayed after a failed export).
        self.statusBar().showMessage(tr("Exporting {name}…", name=path.name),
                                     600_000)
        self.statusBar().repaint()
        try:
            profile = PROFILE if selected_filter == delivery_filter else None
            schema = "IFC4X3_ADD2" if selected_filter == ifc43_filter or profile else "IFC4"
            count = ifc_format.save_ifc(self.viewport.scene, path_str,
                                       schema=schema, delivery_profile=profile)
        except Exception as exc:  # noqa: BLE001
            self.statusBar().clearMessage()
            QMessageBox.critical(self, tr("Export IFC failed"), str(exc))
            return
        self.statusBar().showMessage(
            tr("1 IFC element exported to {path}", path=path_str)
            if count == 1 else
            tr("{n} IFC elements exported to {path}",
               n=count, path=path_str), 5000)

    def _on_export_stl(self) -> None:
            # An STL records no unit and slicers read it as millimetres, so the
            # model's own metres came out 1000x too small (#513): ask, the way
            # the import does, with millimetres first and the last choice kept.
            from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog,
                                        QDialogButtonBox, QFormLayout)

            keys = ["mm", "cm", "m", "in", "ft"]
            labels = [tr("Millimetres"), tr("Centimetres"), tr("Metres"),
                    tr("Inches"), tr("Feet")]
            settings = QSettings()
            guess = str(settings.value("export/stl_unit", "mm") or "mm")

            # Something to write when only the selection goes: faces, or
            # groups and components (hidden ones and face-me cut-outs
            # left out, as from the whole model).
            has_exportable_sel = stl_format.has_selection(self.viewport.scene)

            dialog = QDialog(self)
            dialog.setWindowTitle(tr("Export STL"))
            form = QFormLayout(dialog)

            units = QComboBox(dialog)
            units.addItems(labels)
            units.setCurrentIndex(keys.index(guess) if guess in keys else 0)
            form.addRow(tr("Unit of the STL file (3D printing programs expect "
                        "millimetres)"), units)

            selection_only_cb = QCheckBox(tr("Export selected objects only"), dialog)
            selection_only_cb.setEnabled(has_exportable_sel)
            if has_exportable_sel:
                selection_only_cb.setChecked(
                    settings.value("export/stl_selection_only", False, type=bool))
            else:
                # Greyed with no word why, it read as broken (Marco, 13-12).
                selection_only_cb.setChecked(False)
                selection_only_cb.setText(tr(
                    "Export selected objects only (select them before "
                    "exporting)"))
            form.addRow("", selection_only_cb)

            buttons = QDialogButtonBox(
                QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dialog)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            form.addRow(buttons)

            if dialog.exec() != QDialog.Accepted:
                return

            unit = keys[units.currentIndex()]
            selection_only = selection_only_cb.isChecked()
            settings.setValue("export/stl_unit", unit)
            if has_exportable_sel:
                settings.setValue("export/stl_selection_only", selection_only)

            self._export(
                "STL", "stl", tr("STL mesh (*.stl)"),
                lambda scene, path: stl_format.save_stl(
                    scene, path, unit, selection_only=selection_only
                )
            )

    def _on_export_obj(self) -> None:
        self._export("OBJ", "obj", tr("Wavefront OBJ (*.obj)"), obj_format.save_obj)

    def _on_export_skp(self) -> None:
        """.skp in the classic 2017 format, written by openskp (1.8 and
        later build the whole document in code, with no template file)."""
        from formats import skp_out as skp_out_format
        self._export("SKP", "skp", tr("SKP (*.skp)"), skp_out_format.save_skp)

    def _on_export_glb(self) -> None:
        """Single-file 3D export (geometry + materials + textures embedded).
        Best format for 'send it so a colleague can view it' — no texture folder
        to lose, opens in Blender / web viewers / Windows 3D Viewer.

        With something selected, it asks first whether the file takes the
        whole model or just the selection (#353)."""
        only = self._ask_export_scope()
        if only is False:
            return                          # cancelled
        if only:
            def writer(scene, path):
                gltf_format.save_glb(scene, path, only=only)
        else:
            writer = gltf_format.save_glb
        self._export("GLB", "glb", tr("glTF binary (*.glb)"), writer)

    def _on_export_usd(self) -> None:
        """USD export: ``.usdz``, one file with the pictures inside, or
        ``.usda``, the text layer with its pictures in a folder beside it —
        by the type chosen in the dialog (or the name typed). Asks first,
        as the GLB does, for the whole model or the selection."""
        only = self._ask_export_scope()
        if only is False:
            return                          # cancelled
        package = tr("USD package, one file (*.usdz)")
        text = tr("USD text, pictures in a folder (*.usda)")
        base = (self._current_path.stem if self._current_path is not None
                else self._untitled_base())
        path_str, chosen = file_dialogs.getSaveFileName(
            self, tr("Export {label}", label="USD"), f"{base}.usdz",
            f"{package};;{text}")
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() not in (".usdz", ".usda"):
            path = path.with_suffix(".usda" if chosen == text else ".usdz")
        save = (usd_format.save_usda if path.suffix.lower() == ".usda"
                else usd_format.save_usdz)
        self._write_export("USD", path,
                           lambda scene, p: save(scene, p, only=only))

    def _ask_export_scope(self):
        """With a selection: ``set`` of the selected entities to export
        only them, ``None`` for the whole model, ``False`` if cancelled.
        Without one: ``None`` at once."""
        sel = set(self.viewport.scene.selection)
        if not sel:
            return None
        box = QMessageBox(
            QMessageBox.Question, tr("Export"),
            tr("Export the whole model, or only what is selected?"),
            QMessageBox.NoButton, self)
        box.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        whole = box.addButton(tr("Whole model"), QMessageBox.AcceptRole)
        part = box.addButton(tr("Only the selection"), QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel).setText(tr("Cancel"))
        box.setDefaultButton(part)
        box.exec()
        clicked = box.clickedButton()
        if clicked is part:
            return sel
        if clicked is whole:
            return None
        return False

    def _on_export_dae(self) -> None:
        """COLLADA export — the 'open it back in the original program' bridge. Copies the
        texture images beside the .dae (send both, or use GLB)."""
        self._export("COLLADA", "dae", tr("COLLADA (*.dae)"), dae_format.save_dae)

    def _on_import_survey_points(self) -> None:
        """File-menu twin of the Terrain panel's survey-CSV import, so every
        way into the model lives under File ▸ Import."""
        self.georef_tray.survey._on_import()
        self.georef_tray.raise_()

    def _view_line_groups(self, fast: bool = True) -> list:
        """The view on screen as the line groups the DXF and SVG exports
        write (see formats.dxf_out.save_dxf_layers), hidden lines removed.
        Parallel: true size in metres, edges / profiles / section cut on
        their own layers — or one layer per model layer, with its colour
        and line type. Perspective (two-point included): what the window
        shows, true size at the depth of the orbit target. ``fast`` off
        walks the model instead of the viewport's caches — what sees a
        visibility of the moment, as the export of the selection alone."""
        from core.hlr import (KIND_CUT, KIND_PROFILE, hlr_drawing,
                              hlr_perspective)
        vp = self._active_view()        # with several views, the active one
        geometry = vp.hlr_geometry() if fast else None
        if vp.camera.perspective:
            return [("VISTA", hlr_perspective(vp.scene, vp.camera,
                                              geometry=geometry))]
        if len(vp.scene.layers) > 1:
            # With layers, each one as a layer of its own, with its
            # colour and line type — as the composer's export.
            from core.layers import line_styles
            from views.composer import dxf_groups_by_layer
            d = hlr_drawing(vp.scene, vp.camera, layers=True,
                            geometry=vp.hlr_geometry(tags=True) if fast
                            else None)
            d.styles = line_styles(vp.scene, True)
            return dxf_groups_by_layer(d, "VISTA", hidden_lines=False)
        d = hlr_drawing(vp.scene, vp.camera, geometry=geometry)
        k = d.kinds
        return [("VISTA", d.segs[(k != KIND_CUT) & (k != KIND_PROFILE)]),
                ("VISTA-PERFIL", d.segs[k == KIND_PROFILE]),
                ("VISTA-CORTE", d.segs[k == KIND_CUT])]

    def _on_export_view_dxf(self) -> None:
        """The view on screen as a 2D line drawing for CAD, hidden lines
        removed (José Castro Basso, FADU–UDELAR) — see _view_line_groups."""
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export current view as DXF"), "vista.dxf",
            "DXF (*.dxf)")
        if not path:
            return
        from formats.dxf_out import save_dxf_layers
        self._export_view_lines(path, save_dxf_layers, tr("Export DXF failed"))

    def _on_export_view_svg(self) -> None:
        """The view on screen as an SVG vector drawing at 1:100, or fitted
        on a sheet, one layer per group of _view_line_groups and the faces
        under them, to finish in an illustration program — the dialog
        previews it."""
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export current view as SVG"), "vista.svg",
            "SVG (*.svg)")
        if not path:
            return
        if not path.lower().endswith(".svg"):
            path += ".svg"
        from core.sun import scene_sun_direction
        from views.export_svg_dialog import (SvgCancelled, ask_svg_options,
                                             faces_progress)
        scene = self.viewport.scene
        builder = [self.view_svg_builder()]
        views = list(getattr(scene, "saved_views", []) or [])
        switch = _SceneSwitch(self) if views else None

        def on_scene(index):
            # The scene chosen in the dialog, shown in the view, and a
            # builder that reads it.
            switch.show(None if index is None else views[index])
            builder[0] = self.view_svg_builder()
            return builder[0].build

        try:
            ok, opts, paper = ask_svg_options(
                self, builder[0].build, None,
                scene_sun_direction(scene) is not None,
                tr("On screen"),
                bool(getattr(scene, "show_axes", True)),
                builder[0].screen_mm, None, bool(scene.selection),
                builder[0].can_frame(),
                scenes=[v.name for v in views] or None,
                on_scene=on_scene if switch is not None else None,
                hold=self.viewport)
            if not ok:
                return
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                with faces_progress(self, self.viewport):
                    text, n = builder[0].build(opts, paper)
                Path(path).write_text(text, encoding="utf-8")
            except SvgCancelled:
                QApplication.restoreOverrideCursor()
                self.statusBar().showMessage(tr("SVG export cancelled"), 5000)
                return
            except Exception as exc:  # noqa: BLE001
                QApplication.restoreOverrideCursor()
                QMessageBox.critical(self, tr("Export SVG failed"), str(exc))
                return
            QApplication.restoreOverrideCursor()
        finally:
            if switch is not None:
                switch.restore()
        self.statusBar().showMessage(
            tr("Exported {n} lines to {name}", n=n, name=path), 5000)

    def view_svg_builder(self):
        """The SVG builder (views.svg_export) of the view on screen: its
        lines, its faces and its picture — of the selection alone, and in
        a window of another shape, when the sheet asks."""
        from core.vista_caras import view_faces, view_rect
        from contextlib import contextmanager

        from views.svg_export import (SvgBuilder, fitted, framed,
                                      pictured_alone, selection_only,
                                      widened)
        vp = self._active_view()        # with several views, the active one

        def image(width_px, axes=True, aspect=None):
            # «Hide the axes»: the picture without them, the view as it was.
            shown = getattr(vp.scene, "show_axes", True)
            vp.scene.show_axes = shown and axes
            try:
                if aspect is None:
                    picture = vp.render_image(width_px, overlays=False,
                                              sharp_shadows=True)
                else:
                    # A window of the sheet's shape (the camera is already
                    # widened to it): the picture has that shape too.
                    picture = vp.render_image(
                        width_px, max(64, round(width_px / aspect)),
                        overlays=False, sharp_shadows=True)
            finally:
                vp.scene.show_axes = shown
            return picture, view_rect(vp.camera)

        @contextmanager
        def picture_alone():
            # The picture of the selection alone; a document with nothing to
            # save keeps nothing to save.
            clean = vp.scene.version == self._saved_version
            try:
                with pictured_alone(vp.scene):
                    yield
            finally:
                if clean:
                    self._saved_version = vp.scene.version
                vp.update()

        # «On screen»: the window as it is, a pixel being 1/96 inch.
        mm = 25.4 / 96.0
        return SvgBuilder(self._view_line_groups,
                          lambda **o: view_faces(vp.scene, vp.camera, **o),
                          image, window=lambda: view_rect(vp.camera),
                          screen_mm=(max(vp.width(), 1) * mm,
                                     max(vp.height(), 1) * mm),
                          isolate=lambda: selection_only(vp.scene),
                          widen=lambda aspect: widened(vp.camera, aspect),
                          frame=lambda frame: framed(vp.camera, frame),
                          fit=lambda selection: fitted(
                              vp.camera, vp.scene.selection_bounds()
                              if selection else
                              (self._extents_bounds() or (None, None))),
                          isolate_picture=picture_alone)

    def _export_view_lines(self, path: str, save, failed: str) -> None:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            from core.hlr import (KIND_CUT, KIND_PROFILE, hlr_drawing,
                                  hlr_perspective)
            vp = self._active_view()    # with several views, the active one
            geometry = vp.hlr_geometry()
            solids, texts = [], []
            if vp.camera.perspective:
                groups = [("VISTA", hlr_perspective(vp.scene, vp.camera,
                                                    geometry=geometry))]
            elif len(vp.scene.layers) > 1:
                # With layers, each one as a DXF layer of its own, with its
                # colour and line type — as the composer's export.
                from core.layers import line_styles
                from views.composer import dxf_groups_by_layer
                tagged = vp.hlr_geometry(tags=True)
                d = hlr_drawing(vp.scene, vp.camera, layers=True,
                                geometry=tagged)
                d.styles = line_styles(vp.scene, True)
                groups = dxf_groups_by_layer(d, "VISTA", hidden_lines=False,
                                             texts=texts)
            else:
                d = hlr_drawing(vp.scene, vp.camera, geometry=geometry)
                k = d.kinds
                groups = [("VISTA", d.segs[(k != KIND_CUT)
                                           & (k != KIND_PROFILE)]),
                          ("VISTA-PERFIL", d.segs[k == KIND_PROFILE]),
                          ("VISTA-CORTE", d.segs[k == KIND_CUT])]
            if not vp.camera.perspective:
                # The cut hatches and fills too, as a sheet at 1:50 draws
                # them — as the composer's export does at its frame's scale.
                from views.composer import dxf_cut_layers
                lines, solids = dxf_cut_layers(
                    vp.scene, vp.camera,
                    geometry=tagged if len(vp.scene.layers) > 1
                    else vp.hlr_geometry(tags=True))
                groups += lines
            n = save(path, groups, solids, texts)
        except Exception as exc:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, failed, str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(
            tr("Exported {n} lines to {name}", n=n, name=path), 5000)

    def _on_export_image(self) -> None:
        """Hi-res 2D export of the current view ('Export 2D
        Graphic'): pick a file and a pixel width; height follows the
        viewport's aspect so the image matches exactly what you framed."""
        from views.export_image_dialog import ExportImageDialog
        base = (self._current_path.stem if self._current_path is not None
                else self._untitled_base())
        path_str, _ = file_dialogs.getSaveFileName(
            self, tr("Export Image"), f"{base}.png",
            tr("PNG image (*.png);;JPEG image (*.jpg)"))
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            path = path.with_suffix(".png")
        options = ExportImageDialog(self, path.suffix)
        accepted = options.exec()
        width = options.width_box.value()
        transparent = options.transparent()
        defined_shadows = options.defined_shadows()
        options.deleteLater()
        if not accepted:
            return
        # With a camera frame (Camera Settings ▸ Frame) the picture is
        # the framed shot, ``width`` wide, not the whole view.
        # With several views, the one worked in, as Styles and Shift+P.
        image = self._active_view().render_image(
            width, sharp_shadows=True, transparent=transparent,
            crop_to_frame=True, defined_shadows=defined_shadows)
        if image is None or image.isNull() or not image.save(str(path)):
            QMessageBox.critical(self, tr("Export Image failed"),
                                 tr("Could not render or save the image."))
            return
        self.statusBar().showMessage(
            tr("Exported image {w}×{h} → {name}",
               w=image.width(), h=image.height(), name=path.name), 4000)

    def _on_export_panorama(self) -> None:
        """A 360° panorama from the eye of the view worked in
        (views/panorama_export.py)."""
        from views.panorama_export import export_panorama_from_menu
        export_panorama_from_menu(self)

    def _export(self, label: str, suffix: str, file_filter, writer) -> None:
        base = (self._current_path.stem if self._current_path is not None
                else self._untitled_base())
        path_str, _ = file_dialogs.getSaveFileName(
            self, tr("Export {label}", label=label), f"{base}.{suffix}", file_filter)
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() != f".{suffix}":
            path = path.with_suffix(f".{suffix}")
        self._write_export(label, path, writer)

    def _write_export(self, label: str, path: Path, writer) -> bool:
        """``writer(scene, path)`` with the failure shown — the menus'
        exports once the file is chosen, and the AI bridge's
        ``export_file``. False when it failed."""
        # A passing message, not the bar's standing text (it came back
        # once «Exported» timed out, and stayed after a failed export).
        self.statusBar().showMessage(tr("Exporting {name}…", name=path.name),
                                     600_000)
        self.statusBar().repaint()
        try:
            writer(self.viewport.scene, path)
        except Exception as exc:  # noqa: BLE001
            self.statusBar().clearMessage()
            QMessageBox.critical(
                self, tr("Export {label} failed", label=label), str(exc))
            return False
        self.statusBar().showMessage(
            tr("Exported {label} → {name}", label=label, name=path.name), 4000)
        return True

    def _confirm_discard(self, prompt: str) -> bool:
        """Return True if it's safe to discard the current drawing."""
        if not self._is_dirty():
            return True
        # Built by hand rather than with QMessageBox.question: on macOS
        # that is a NATIVE alert, which draws «Don't Save» as a red
        # destructive button — and under the dark scheme main.py forces,
        # red text on a black button, barely readable. Qt's own dialog
        # wears the app's palette, like every other window here.
        box = QMessageBox(
            QMessageBox.Question, tr("Unsaved changes"),
            tr("{prompt}\n\nUnsaved changes will be lost.", prompt=prompt),
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            self)
        box.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        # main.py installs a Qt translator that already names the standard
        # buttons in the app language, but only when the qtbase_<lang>.qm
        # file is found, and «Don't Save» is worded differently per
        # platform: name all three through our own catalog so they read
        # the same everywhere.
        for button, text in ((QMessageBox.Save, "Save"),
                             (QMessageBox.Discard, "Don't Save"),
                             (QMessageBox.Cancel, "Cancel")):
            box.button(button).setText(tr(text))
        box.setDefaultButton(QMessageBox.Save)
        answer = box.exec()
        if answer == QMessageBox.Save:
            self._on_save()
            return not self._is_dirty()
        return answer == QMessageBox.Discard

    # "Saved" is recorded as the scene version at that moment (as every
    # caller and test has always written it) and kept as the CONTENT version:
    # a later selection bumps ``scene.version`` for the GL caches but not
    # ``content_version``, so a click after Ctrl+S no longer asks to save
    # again (issue #159). -1 stays "never saved".
    @property
    def _saved_version(self) -> int:
        return self._saved_content

    @_saved_version.setter
    def _saved_version(self, version: int) -> None:
        doc = self.__dict__.get("_doc")
        scene = getattr(getattr(doc, "viewport", None), "scene", None)
        # What content_version leaves out: the view-only bumps and the
        # objects a sheet frame showed for a moment (Scene.bump_shown).
        view = ((getattr(scene, "view_version", 0)
                 + getattr(scene, "shown_version", 0)) if version >= 0 else 0)
        self._saved_content = version - view

    def _is_dirty(self) -> bool:
        if self._workspace is not None:
            return bool(self._workspace.is_dirty())
        return self._doc.viewport.scene.content_version != self._saved_content

    def _on_scene_version_changed(self, _version: int) -> None:
        # The live-cut ghosts go off by themselves once nothing needs them.
        from tools.live_cut_tool import release_ghosts
        release_ghosts(self.viewport)
        self._sync_live_actions()
        # Something came into the blank project behind the empty area (an
        # import, a paste, an extension, the AI bridge): it is on show.
        if self.__dict__.get("_empty_on") and not self._doc_is_blank():
            self._leave_empty_area()
        self._update_title()

    def _update_title(self) -> None:
        if self.__dict__.get("_empty_on"):
            self.setWindowTitle("IngeTrazo")
            return
        marker = " *" if self._is_dirty() else ""
        if self._workspace is not None:
            self.setWindowTitle(f"IngeTrazo — {self._workspace.title()}{marker}")
            return
        if self._current_path is not None:
            name = self._current_path.name
        elif self._import_name:
            name = self._import_name
        else:
            name = tr("Untitled")
        self.setWindowTitle(f"IngeTrazo — {name}{marker}")
        self._update_tab()
        # The composer has a taskbar button of its own: it names the model.
        composer = getattr(self, "_composer", None)
        if composer is not None:
            composer.set_document_title(f"{name}{marker}")
        self._refresh_sheet_tabs()      # a new / opened document: its sheets
        for doc in self.__dict__.get("_documents", ()):
            if doc.view_grid is not None:     # its views' own windows
                doc.view_grid.sync_titles()

    # ---- Window lifecycle ---------------------------------------------------
    def closeEvent(self, event) -> None:
        if getattr(self, "_open_in_progress", False):
            # A file is still loading into this window (#1269). What is
            # on screen is the loader's half-finished work, not the
            # user's, so there is nothing to ask about discarding — but
            # accepting the close here would tear the window down under
            # the loader. Refuse it for the moment and flag the load to
            # unwind at its next progress milestone; the abort path
            # then closes the window for real.
            self._open_aborted = True
            event.ignore()
            return
        # A workspace first (its own unsaved job), then the model it parked.
        if self._workspace is not None and not self.leave_workspace():
            event.ignore()
            return
        if (not getattr(self, "_restart_confirmed", False)
                and not self._confirm_quit()):
            event.ignore()
            return
        # A game or a walk ends with its window, also when the program goes on
        # in another one.
        for view in {id(v): v for v in (
                *self.shown_viewports(),
                *(d.viewport for d in self._documents))}.values():
            session = getattr(view, "_interactive_session", None)
            if session is not None:
                session.end("closed")
        bridge = getattr(self, "_ai_bridge", None)
        if bridge is not None:
            bridge.stop()
        # A clean goodbye: whatever the user decided (save or discard), this
        # session's recovery slots no longer speak for anyone.
        from core import autosave
        for doc in self._documents:
            autosave.clear(doc.path, untitled=doc.untitled_no)
        # Quitting from the empty area: the panels it hid are the user's
        # arrangement, kept for the next session.
        self._show_panels_again()
        self._dock_panels_for_saving()
        self._save_window_settings()
        # Free every GL texture while a GL context still exists — the survey
        # atlases (hundreds of MB), the tile and terrain textures, and the
        # general texture cache (faces, reference images). Letting Qt tear
        # them down leaks each with a "Texture has not been destroyed"
        # warning; the context's aboutToBeDestroyed hook alone fires too late
        # on app exit, when the Python side is already coming apart.
        # The views in windows of their own: where, kept with their file;
        # the windows go with this one, none left behind.
        for doc in self._documents:
            if doc.view_grid is not None:
                self._remember_detached(doc)
                doc.view_grid.close_windows()
        extras = [vp for doc in self._documents if doc.view_grid is not None
                  for vp in doc.view_grid.extras()]
        for vp in self.all_viewports() + extras:
            try:
                vp.release_gl_textures()
            except Exception:  # noqa: BLE001 — never block quitting on cleanup
                pass
        for doc in self._documents:
            if doc.composer is not None:
                doc.composer.close()
        # The close is really happening: an open still queued behind
        # this window (the deferred command-line open) must not load
        # into it afterwards (#1269).
        self._closed = True
        super().closeEvent(event)

    def _save_window_settings(self) -> None:
        # The window arrangement (toolbars, docks, size) IS a preference.
        # Closing mid-presentation must remember the WORKSPACE, not the
        # clean screen's everything-hidden state.
        act = getattr(self, "_act_clean_screen", None)
        clean_state = getattr(self, "_clean_screen_state", None)
        st = QSettings()
        st.setValue("ui/window_state",
                    clean_state if (act is not None and act.isChecked()
                                    and clean_state is not None)
                    else self.saveState())
        # A clean screen is temporary; preserve the underlying profile.
        if act is None or not act.isChecked():
            self.workspace_profiles.save()
        st.setValue("ui/window_geometry", self.saveGeometry())

    def _confirm_quit(self) -> bool:
        """Quitting: one project with unsaved changes gets the usual
        question; several get ONE question that names them all — save
        them all, lose them all, or stay."""
        dirty = [d for d in self.documents() if self._doc_is_dirty(d)]
        if not dirty:
            return True
        if len(dirty) == 1:
            if dirty[0] is not self._doc:
                self.activate_document(dirty[0])
            return self._confirm_discard(tr("Quit IngeTrazo?"))
        names = "\n".join("• " + d.display_name() for d in dirty)
        box = QMessageBox(
            QMessageBox.Question, tr("Unsaved changes"),
            tr("{n} projects have unsaved changes:\n\n{names}\n\n"
               "Save them before quitting?", n=len(dirty), names=names),
            QMessageBox.SaveAll | QMessageBox.Discard | QMessageBox.Cancel,
            self)
        box.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        for button, text in ((QMessageBox.SaveAll, "Save All"),
                             (QMessageBox.Discard, "Don't Save"),
                             (QMessageBox.Cancel, "Cancel")):
            box.button(button).setText(tr(text))
        box.setDefaultButton(QMessageBox.SaveAll)
        answer = box.exec()
        if answer == QMessageBox.Discard:
            return True
        if answer != QMessageBox.SaveAll:
            return False
        for doc in dirty:
            self.activate_document(doc)
            self._on_save()             # Save As for an untitled one
            if self._is_dirty():
                return False            # its dialog was cancelled: stay
        return True
