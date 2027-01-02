# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Right-side dockable tray, built from QDockWidget.

Holds collapsible sections:
- **Materiales** — a palette of colour + texture swatches ("En el modelo" and a
  bundled "Biblioteca"). Clicking a swatch makes it the active Paint material
  and switches to the Paint tool. ``+ Textura…`` adds an image with a tile size.
- **Estilo de cota** — precision, unit, font size and colour of dimensions,
  applied live to ``scene.dimension_style``.
- **Info de entidad** — facts and editable properties of the current selection.

A ``QDockWidget`` gives docking/floating/closing for free; the sections are a
vertical stack of lightweight collapsibles inside a scroll area.
"""
from __future__ import annotations

from views import prompts as _prompts

import math
import os
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSettings, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QIcon, QImage, QPainter, QPen, QPixmap,
                           QVector3D)
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDateEdit,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyledItemDelegate,
    QStackedWidget,
    QStyle,
    QTabWidget,
    QStyleOptionSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from views.color_dialog import get_color
from views.side_tree import SideTree
from core.i18n import tr
from views.theme import style as theme_style
from views.rtl import set_arrow
from views.filedialogs import file_dialogs
from views.side_tree import SideTree, StayOpenMenu, _HeaderButton
from core.mesh import Edge, Face
from core.bim import face_net_area
from core.group import Group
from core.dimension import AngleDimension, Dimension
from core.section import SectionPlane
from georef.datum import SceneDatum
from georef.geopath import GeoPath
from georef.tiles import DEFAULT_SOURCE_ID, PRESETS, TileLayer, custom_source
from tools.paint import RECENT_MAX, PaintTool

from core.paths import app_root
from core.units import fmt_area, fmt_len, fmt_volume

_TEX_DIR = app_root() / "resources" / "textures"
#: RAL Classic — the paint standard a drawing can be specified in. Its names
#: are the standard's own, in the standard's own languages, so they live in
#: the data file beside the colour instead of in the UI translations, where
#: "Beige" or "Cream" would collide with strings that mean something else.
_RAL_FILE = app_root() / "resources" / "colors" / "ral.json"
_SWATCH = 44  # swatch pixel size
#: ``_recolour_active``'s marker for "keep the material's present opacity";
#: ``None`` is meaningful there — it means make the picked colour opaque.
_KEEP_OPACITY = object()


def _ral_rgb(name: str):
    """The library colour of a material named after a RAL colour
    («RAL 7035 Gris claro», in either language), or None."""
    if not name or not name.startswith("RAL "):
        return None
    global _RAL_BY_CODE
    if _RAL_BY_CODE is None:
        import json
        _RAL_BY_CODE = {}
        if _RAL_FILE.exists():
            data = json.loads(_RAL_FILE.read_text(encoding="utf-8"))
            for fam in data.get("families", []):
                for c in fam.get("colors", []):
                    _RAL_BY_CODE[c["code"]] = c
    entry = _RAL_BY_CODE.get(" ".join(name.split()[:2]))
    if entry is None:
        return None
    if name not in ("%s %s" % (entry["code"], entry.get("name", "")),
                    "%s %s" % (entry["code"], entry.get("name_es", ""))):
        return None
    return tuple(entry["rgb"][:3])


_RAL_BY_CODE = None


def _ral_name(entry: dict) -> str:
    """The RAL name in the language the app is running in."""
    from core.i18n import current_language
    if current_language().startswith("es") and entry.get("name_es"):
        return entry["name_es"]
    return entry["name"]


class _Section(QWidget):
    """A collapsible section: a header button that toggles its content."""

    def __init__(self, title: str, content: QWidget) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._btn = QToolButton()
        self._btn.setText(f"  {title}")
        self._btn.setCheckable(True)
        self._btn.setChecked(True)
        self._btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        set_arrow(self._btn, Qt.DownArrow)
        # Clean, light header (QGIS-style): plain bold title on the panel
        # background with a subtle underline — no dark bar. Uses palette() roles
        # so it adapts to light and dark themes.
        self._btn.setStyleSheet(
            "QToolButton { font-weight: bold; padding: 6px 4px; border: none;"
            " border-bottom: 1px solid palette(mid); text-align: left; }"
            "QToolButton:hover { background: palette(midlight); }")
        self._btn.toggled.connect(self._on_toggle)
        self._content = content
        lay.addWidget(self._btn)
        lay.addWidget(content)
        # Open or folded, as the user left it last time (a user in Brazil,
        # 25-09: «sempre que eu abro o software ele vem aberta… deve vir como
        # eu deixei»). Keyed by the panel's class, not its title: the title
        # changes with the language.
        self._key = f"tray/collapsed/{type(content).__name__}"
        from PySide6.QtCore import QSettings
        if str(QSettings().value(self._key, "0")) == "1":
            self._btn.setChecked(False)

    def unfold(self) -> None:
        """Open it because something in it is being shown, not because the
        user opened it: the next start finds it as they left it."""
        key, self._key = self._key, None
        try:
            self._btn.setChecked(True)
        finally:
            self._key = key

    def _on_toggle(self, on: bool) -> None:
        self._content.setVisible(on)
        set_arrow(self._btn, Qt.DownArrow if on else Qt.RightArrow)
        key = getattr(self, "_key", None)
        if key is not None:
            from PySide6.QtCore import QSettings
            QSettings().setValue(key, "0" if on else "1")


def _older_section_order(names) -> list:
    """The order the user left for a smaller set of these sections. The
    order is saved under the names of the sections a stack holds, so a
    section added in a new version starts a new key: without this, the
    order the user had dragged was lost on updating."""
    current = set(names)
    settings = QSettings()
    settings.beginGroup("tray/section_order")
    try:
        best, best_n = [], 0
        for key in settings.childKeys():
            older = set(key.split("|"))
            if older < current and len(older) > best_n:
                value = settings.value(key, [], type=list)
                if value:
                    best, best_n = list(value), len(older)
        return best
    finally:
        settings.endGroup()


def _merge_section_order(saved, default) -> list:
    """``saved`` with the sections it does not know put where ``default``
    has them: right after the one before them (first, if they lead)."""
    order = [n for n in saved if n in default]
    for i, name in enumerate(default):
        if name in order:
            continue
        before = next((default[j] for j in range(i - 1, -1, -1)
                       if default[j] in order), None)
        order.insert(order.index(before) + 1 if before else 0, name)
    return order


class _SectionStack(QWidget):
    """Vertical section stack whose headers can be dragged to reorder."""

    def __init__(self, sections) -> None:
        super().__init__()
        from PySide6.QtWidgets import QApplication
        self._app = QApplication.instance()
        self._layout = QVBoxLayout(self)
        self._layout.setAlignment(Qt.AlignTop)
        self._layout.setContentsMargins(0, 0, 0, 0)
        # The same 2 px between sections as the stack this replaces.
        self._layout.setSpacing(2)
        self._drag_start = None
        self._sections = list(sections)
        self._order_key = "tray/section_order/" + "|".join(sorted(
            type(content).__name__ for _, content in sections))
        default = [type(content).__name__ for _, content in sections]
        saved = QSettings().value(self._order_key, [], type=list)
        if not saved:
            saved = _older_section_order(default)
        if saved:
            order = _merge_section_order(saved, default)
            rank = {name: i for i, name in enumerate(order)}
            self._sections.sort(key=lambda pair: rank.get(
                type(pair[1]).__name__, len(rank)))
        for title, content in self._sections:
            section = _Section(title, content)
            self._layout.addWidget(section, 0, Qt.AlignTop)
            section._btn.installEventFilter(self)
        self.setAcceptDrops(True)

    def eventFilter(self, watched, event):
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QDrag
        if event.type() == event.Type.MouseButtonPress \
                and event.button() == Qt.LeftButton:
            self._drag_start = (watched, event.globalPosition().toPoint())
        elif event.type() == event.Type.MouseButtonRelease:
            self._drag_start = None
        elif event.type() == event.Type.MouseMove and self._drag_start \
                and self._drag_start[0] is watched \
                and event.buttons() & Qt.LeftButton:
            start = self._drag_start[1]
            if (event.globalPosition().toPoint() - start).manhattanLength() \
                    >= self._app.startDragDistance():
                drag = QDrag(watched)
                mime = QMimeData()
                mime.setText("tray-section")
                drag.setMimeData(mime)
                drag.setProperty("section", watched.parentWidget())
                self._drag_start = None
                drag.exec(Qt.MoveAction)
                return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().text() == "tray-section":
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().text() != "tray-section":
            event.ignore()
            return
        drag = event.source()
        # QDrag's source is the header button; its parent is the section.
        source = drag if isinstance(drag, _Section) else drag.parentWidget()
        if not isinstance(source, _Section):
            event.ignore()
            return
        y = event.position().toPoint().y()
        target_index = self._layout.count()
        for i in range(self._layout.count()):
            item = self._layout.itemAt(i).widget()
            if item is not None and y < item.geometry().center().y():
                target_index = i
                break
        old_index = self._layout.indexOf(source)
        if old_index < 0:
            event.ignore()
            return
        self._layout.removeWidget(source)
        if target_index > old_index:
            target_index -= 1
        self._layout.insertWidget(target_index, source)
        self._sections = [(section._btn.text().strip(), section._content)
                          for section in (self._layout.itemAt(i).widget()
                                          for i in range(self._layout.count()))]
        QSettings().setValue(self._order_key, [
            type(content).__name__ for _, content in self._sections])
        event.acceptProposedAction()


def style_slider(slider) -> None:
    """A slider whose track reads on any theme. The platform style draws
    the groove in a shade of the window colour, which on macOS's dark
    appearance is black on near-black — the slider looked like a bare
    knob floating in the tray. The track is lifted off the background, the
    part up to the knob wears the highlight colour, and the knob is light
    with a highlight rim, on light and dark themes alike."""
    pal = slider.palette()
    dark = pal.window().color().lightness() < 128
    groove = "#9aa1ad" if dark else "#b9bec7"
    knob = "#e8eaee" if dark else "#ffffff"
    hi = pal.highlight().color().name()
    slider.setStyleSheet(
        "QSlider::groove:horizontal {"
        f" height: 6px; background: {groove}; border-radius: 3px; }}"
        "QSlider::sub-page:horizontal {"
        f" height: 6px; background: {hi}; border-radius: 3px; }}"
        "QSlider::handle:horizontal {"
        f" background: {knob}; border: 1px solid {hi};"
        " width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }")
    slider.setMinimumHeight(20)


class _FogRangeSlider(QWidget):
    """One horizontal track with independently draggable start/end handles.

    Positions are deliberately integers: :class:`FogPanel` owns the
    logarithmic conversion to metres.  Crossing the upper handle with the
    lower one pushes it along; the upper handle cannot travel below the
    lower.  Space switches the keyboard-active handle.
    """

    positionsChanged = Signal(int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._minimum = 0
        self._maximum = 400
        self._start = 0
        self._end = 400
        self._active = "start"
        self._pressed = False
        self._drag_offset = 0.0
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(tr("Distance:").rstrip(":").strip())
        self.setMinimumHeight(24)

    def startPosition(self) -> int:
        return self._start

    def endPosition(self) -> int:
        return self._end

    def setRange(self, minimum: int, maximum: int) -> None:
        minimum, maximum = int(minimum), int(maximum)
        if maximum < minimum:
            minimum, maximum = maximum, minimum
        if (minimum, maximum) == (self._minimum, self._maximum):
            return
        self._minimum, self._maximum = minimum, maximum
        self.setPositions(self._start, self._end)
        self.updateGeometry()
        self.update()

    def setPositions(self, start: int, end: int) -> None:
        start = min(max(int(start), self._minimum), self._maximum)
        end = min(max(int(end), self._minimum), self._maximum)
        end = max(start, end)
        if (start, end) == (self._start, self._end):
            return
        self._start, self._end = start, end
        self.update()
        self.positionsChanged.emit(start, end)

    def sizeHint(self) -> QSize:
        thickness = self.style().pixelMetric(
            QStyle.PM_SliderThickness, self._option(), self)
        return QSize(190, max(24, thickness + 8))

    def minimumSizeHint(self) -> QSize:
        return QSize(90, 24)

    def _option(self, position: int | None = None) -> QStyleOptionSlider:
        option = QStyleOptionSlider()
        option.initFrom(self)
        option.orientation = Qt.Horizontal
        option.minimum = self._minimum
        option.maximum = self._maximum
        option.singleStep = 1
        option.pageStep = 10
        option.sliderPosition = (self._start if position is None
                                 else int(position))
        option.sliderValue = option.sliderPosition
        option.upsideDown = self.layoutDirection() == Qt.RightToLeft
        return option

    def _handle_rect(self, position: int) -> QRect:
        return self.style().subControlRect(
            QStyle.CC_Slider, self._option(position),
            QStyle.SC_SliderHandle, self)

    def _value_from_x(self, x: float) -> int:
        first = self._handle_rect(self._minimum).center().x()
        last = self._handle_rect(self._maximum).center().x()
        left, right = min(first, last), max(first, last)
        span = max(1, right - left)
        pixel = min(max(round(x - left), 0), span)
        return QStyle.sliderValueFromPosition(
            self._minimum, self._maximum, pixel, span,
            self._option().upsideDown)

    def _move_active(self, position: int) -> None:
        position = min(max(int(position), self._minimum), self._maximum)
        if self._active == "start":
            # Once start catches end, both handles travel together.  The user
            # can switch to end (click it or press Space) to open the range.
            self.setPositions(position, max(self._end, position))
        else:
            self.setPositions(self._start, max(self._start, position))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        groove_option = self._option()
        groove_option.subControls = QStyle.SC_SliderGroove
        self.style().drawComplexControl(
            QStyle.CC_Slider, groove_option, painter, self)

        a = self._handle_rect(self._start).center()
        b = self._handle_rect(self._end).center()
        left, right = sorted((a.x(), b.x()))
        selected = QRect(left, a.y() - 2, max(1, right - left), 5)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.palette().highlight())
        painter.drawRoundedRect(selected, 2, 2)

        order = ["end", "start"] if self._active == "start" \
            else ["start", "end"]
        for name in order:
            position = self._start if name == "start" else self._end
            option = self._option(position)
            option.subControls = QStyle.SC_SliderHandle
            if name == self._active:
                option.activeSubControls = QStyle.SC_SliderHandle
                if self._pressed:
                    option.state |= QStyle.State_Sunken
            self.style().drawComplexControl(
                QStyle.CC_Slider, option, painter, self)

        if self.hasFocus():
            focus = self._handle_rect(
                self._start if self._active == "start" else self._end)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(self.palette().highlight().color(), 1.5))
            painter.drawRoundedRect(focus.adjusted(-2, -2, 2, 2), 4, 4)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            event.ignore()
            return
        self.setFocus(Qt.MouseFocusReason)
        x = event.position().x()
        start_rect = self._handle_rect(self._start)
        end_rect = self._handle_rect(self._end)
        in_start = start_rect.contains(event.position().toPoint())
        in_end = end_rect.contains(event.position().toPoint())
        if in_start and in_end:
            self._active = "end" if self._active == "start" else "start"
        elif in_start:
            self._active = "start"
        elif in_end:
            self._active = "end"
        else:
            ds = abs(x - start_rect.center().x())
            de = abs(x - end_rect.center().x())
            self._active = "start" if ds <= de else "end"
            self._move_active(self._value_from_x(x))
        active_rect = (self._handle_rect(self._start)
                       if self._active == "start"
                       else self._handle_rect(self._end))
        self._drag_offset = x - active_rect.center().x()
        self._pressed = True
        self.update()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if not self._pressed:
            event.ignore()
            return
        self._move_active(self._value_from_x(
            event.position().x() - self._drag_offset))
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            event.accept()
            return
        event.ignore()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Space:
            self._active = "end" if self._active == "start" else "start"
            self.update()
            event.accept()
            return
        current = self._start if self._active == "start" else self._end
        if key == Qt.Key_Home:
            target = self._minimum
        elif key == Qt.Key_End:
            target = self._maximum
        elif key in (Qt.Key_PageUp, Qt.Key_PageDown):
            target = current + (10 if key == Qt.Key_PageUp else -10)
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            positive = key in (Qt.Key_Right, Qt.Key_Up)
            if self.layoutDirection() == Qt.RightToLeft \
                    and key in (Qt.Key_Left, Qt.Key_Right):
                positive = not positive
            target = current + (1 if positive else -1)
        else:
            super().keyPressEvent(event)
            return
        self._move_active(target)
        event.accept()


def fit_rows(view, min_rows: int = 3, max_rows: int | None = None,
             rows: int | None = None) -> None:
    """Grow a list / tree to show ALL its rows — no scroll bar of its own,
    so the only scrolling in a tray is the tray's (Marco, 2026-09-14: «no
    me gusta hacer scroll dentro del scroll»). Call after every refill;
    ``min_rows`` keeps an empty list from collapsing to a sliver.

    ``max_rows`` caps that: past it the view stops growing and scrolls on
    its own — for the lists that get long, Layers and Components in the
    model (issue #55, @pacaeiro: «should have their own vertical scroll
    bar»). Short lists keep the no-nested-scroll rule. ``rows`` overrides
    the count — a tree passes the rows its open branches show."""
    from PySide6.QtWidgets import QAbstractItemView, QTreeView
    if rows is None:
        model = view.model()
        rows = model.rowCount() if model is not None else 0
    capped = max_rows is not None and rows > max_rows
    view.setVerticalScrollBarPolicy(
        Qt.ScrollBarAsNeeded if capped else Qt.ScrollBarAlwaysOff)
    view.setSizePolicy(view.sizePolicy().horizontalPolicy(), QSizePolicy.Fixed)
    if capped:
        rows = max_rows
    if isinstance(view, QTreeView):
        row_h = view.sizeHintForRow(0) if rows else 0
        header = view.header().height() if not view.header().isHidden() else 0
    else:
        row_h = view.sizeHintForRow(0) if rows else 0
        header = 0
    if row_h <= 0:
        row_h = view.fontMetrics().height() + 8
    h = header + max(rows, min_rows) * row_h + 2 * view.frameWidth() + 2
    view.setFixedHeight(h)


def _normal_opacity(value):
    """Material opacity in the attrs convention: ``None`` means opaque."""
    if value is None:
        return None
    opacity = min(1.0, max(0.0, float(value)))
    return None if opacity >= 0.99995 else opacity


def _picker_color(rgb, opacity=None) -> QColor:
    """An RGB material colour as QColor, carrying its separate opacity."""
    opacity = _normal_opacity(opacity)
    return QColor.fromRgbF(*rgb[:3], 1.0 if opacity is None else opacity)


def _picked_opacity(color: QColor):
    """The alpha picked in QColorDialog, in the material attrs convention."""
    return _normal_opacity(color.alphaF())


def _color_pixmap(rgb, size=_SWATCH, opacity=None) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(QColor.fromRgbF(*rgb[:3]))
    opacity = _normal_opacity(opacity)
    if opacity is None:
        return pm
    return _translucent_paint_pixmap(pm, opacity)


def _default_pixmap(size=_SWATCH) -> QPixmap:
    """The «Default» material swatch: the front's cream and the
    back's blue-grey split on the diagonal."""
    from PySide6.QtGui import QPainter, QPolygonF
    from PySide6.QtCore import QPointF
    pm = QPixmap(size, size)
    pm.fill(QColor.fromRgbF(0.96, 0.95, 0.925))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(164, 176, 196))
    p.drawPolygon(QPolygonF([QPointF(size, 0), QPointF(size, size),
                             QPointF(0, size)]))
    p.end()
    return pm


_texture_swatches: dict = {}


def _file_stamp(path):
    """What tells a picture file changed on disk (``None``: unreadable)."""
    import os
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _texture_pixmap(path, size=_SWATCH, opacity=None) -> QPixmap | None:
    """A swatch of the image at *path*. Read with the allocation limit off:
    ``QImage(path)`` refuses anything over Qt's 256 MB default, so a big
    texture (a packaging artwork, #460) painted fine — the viewport lifts
    the limit — but had no swatch at all.

    Kept per file (path, size, modification time): «In model» is rebuilt
    after every edit, and it read each texture image from disk again —
    ~0.9 s an undo on the plant of #158."""
    import os
    try:
        st = os.stat(path)
        key = (str(path), size, st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None and key in _texture_swatches:
        pm = _texture_swatches[key]
    else:
        pm = _read_texture_pixmap(path, size)
        if key is not None:
            if len(_texture_swatches) > 512:
                _texture_swatches.clear()
            _texture_swatches[key] = pm
    if pm is None:
        return None
    opacity = _normal_opacity(opacity)
    if opacity is None:
        return pm
    return _translucent_paint_pixmap(pm, opacity)


def _translucent_paint_pixmap(paint: QPixmap, opacity: float) -> QPixmap:
    """Split a colour or texture between opaque and translucent previews."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QApplication

    result = QPixmap(paint.size())
    result.fill(Qt.transparent)
    p = QPainter(result)
    p.drawPixmap(0, 0, paint)                   # opaque lower-right half

    width, height = result.width(), result.height()
    translucent = QPainterPath()
    translucent.moveTo(QPointF(0, 0))
    translucent.lineTo(QPointF(width, 0))
    translucent.lineTo(QPointF(0, height))
    translucent.closeSubpath()
    p.setClipPath(translucent)
    p.fillRect(result.rect(), QColor(255, 255, 255))
    cell = max(3, min(width, height) // 7)
    dark = QColor(190, 190, 190)
    for y in range(0, height, cell):
        for x in range(0, width, cell):
            if (x // cell + y // cell) % 2:
                p.fillRect(x, y, min(cell, width - x),
                           min(cell, height - y), dark)
    p.setOpacity(opacity)
    p.drawPixmap(0, 0, paint)
    p.setOpacity(1.0)
    p.setClipping(False)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(QPen(QApplication.palette().text().color(), 1.0))
    p.drawLine(QPointF(0, height), QPointF(width, 0))
    p.end()
    return result


def _read_texture_pixmap(path, size) -> QPixmap | None:
    from PySide6.QtGui import QImageReader
    limit = QImageReader.allocationLimit()
    QImageReader.setAllocationLimit(0)
    try:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        img = reader.read()
    finally:
        QImageReader.setAllocationLimit(limit)
    if img.isNull():
        return None
    return QPixmap.fromImage(img.scaled(size, size, Qt.IgnoreAspectRatio,
                                        Qt.SmoothTransformation))


class _SwatchButton(QToolButton):
    """A material's swatch. The one of the active paint wears a frame: the
    accent outside and white inside, so it reads on any colour."""

    #: Set by MaterialsPanel: is this what the next click paints?
    active = False
    #: What it paints: ``("c", (rgb, opacity), name)`` or
    #: ``("t", path, name)``; ``None`` outside «In model».
    paint_key: tuple | None = None

    def set_active(self, on: bool) -> None:
        if on != self.active:
            self.active = on
            self.update()

    def paintEvent(self, ev) -> None:           # noqa: N802 — Qt override
        super().paintEvent(ev)
        if not self.active:
            return
        from views.theme import accent_color
        p = QPainter(self)
        for color, width, inset in ((QColor("white"), 2, 4),
                                    (accent_color(), 3, 1)):
            pen = QPen(color, width)
            pen.setJoinStyle(Qt.MiterJoin)
            p.setPen(pen)
            p.drawRect(self.rect().adjusted(inset, inset,
                                            -inset - 1, -inset - 1))
        p.end()


def _adjusted_pixmap(pm: QPixmap) -> QPixmap:
    """A swatch with a dot in its top corner: its material was adjusted
    in «Material for the render…» (#194)."""
    out = QPixmap(pm)
    size = max(4, out.width() // 4)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(QPen(QColor(255, 255, 255), 1.2))
    p.setBrush(QColor(37, 110, 214))
    p.drawEllipse(out.width() - size - 1, 1, size, size)
    p.end()
    return out


def _swatch_button(pm: QPixmap, tip: str) -> QToolButton:
    b = _SwatchButton()
    b.setIcon(QIcon(pm))
    b.setIconSize(QSize(_SWATCH, _SWATCH))
    b.setToolTip(tip)
    b.setAutoRaise(True)
    return b


class FlowLayout(QLayout):
    """A grid that REFLOWS with the width: swatches and component buttons
    fill as many columns as fit and wrap, so a widened tray shows more per
    row instead of a blank right half (Marco, 2026-09-15: «cuando
    redimensiono la barra debería ocupar ese espacio con más columnas»).
    Qt's classic flow layout; ``addWidget`` also accepts and ignores the
    ``row, col`` the grid callers used to pass."""

    def __init__(self, parent=None, spacing: int = 2) -> None:
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    # ---- QLayout interface ---------------------------------------------------
    def addItem(self, item) -> None:            # noqa: N802 — Qt override
        self._items.append(item)
        self._hfw = None

    def addWidget(self, w, *_grid_pos) -> None:  # noqa: N802 — Qt override
        super().addWidget(w)

    def setColumnStretch(self, *_a) -> None:     # noqa: N802 — grid compat
        pass

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):               # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):               # noqa: N802
        self._hfw = None
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def invalidate(self) -> None:               # noqa: N802 — Qt override
        self._hfw = None
        super().invalidate()

    def expandingDirections(self):              # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:        # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        # Asked again and again for the same width while the tray lays
        # itself out (4 000 times after one edit on the plant of #158,
        # ~0.2 s): kept until an item comes, goes or changes size.
        hit = getattr(self, "_hfw", None)
        if hit is not None and hit[0] == width:
            return hit[1]
        h = self._do_layout(QRect(0, 0, width, 0), test_only=True)
        self._hfw = (width, h)
        return h

    def setGeometry(self, rect) -> None:        # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):                         # noqa: N802
        return self.minimumSize()

    def minimumSize(self):                      # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def columns_at(self, width: int) -> int:
        """How many items the first row holds at ``width`` (for tests)."""
        m = self.contentsMargins()
        x = m.left()
        cols = 0
        for item in self._items:
            w = item.sizeHint().width()
            if cols and x + w > width - m.right():
                break
            x += w + self._spacing
            cols += 1
        return cols

    def _do_layout(self, rect, test_only: bool) -> int:
        m = self.contentsMargins()
        x = rect.x() + m.left()
        y = rect.y() + m.top()
        right = rect.right() - m.right()
        row_h = 0
        # Right to left (#1067) the rows fill from the right: Qt mirrors
        # its own layouts, a custom one mirrors itself.
        owner = self.parentWidget()
        mirror = (not test_only and owner is not None
                  and owner.isRightToLeft())
        for item in self._items:
            hint = item.sizeHint()
            if row_h and x + hint.width() - 1 > right:
                x = rect.x() + m.left()
                y += row_h + self._spacing
                row_h = 0
            if not test_only:
                geo = QRect(QPoint(x, y), hint)
                if mirror:
                    geo = QStyle.visualRect(Qt.RightToLeft, rect, geo)
                item.setGeometry(geo)
            x += hint.width() + self._spacing
            row_h = max(row_h, hint.height())
        return y + row_h + m.bottom() - rect.y()


class BaseMapPanel(QWidget):
    """Satellite/street base map (Track G): pick a source, go to a place.

    Setting a location anchors the scene datum (if unset) at that lat/lon and
    shows the tile layer around the origin. The tiles are display-only — they
    never enter the modelling mesh.
    """

    _ADD = "__add__"
    #: What it shows changed (a document opened, an import, the locator, a
    #: source added or removed): the «Site and terrain» tab mirrors it.
    changed = Signal()

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        grid = QGridLayout(self)
        grid.setContentsMargins(8, 6, 8, 8)

        grid.addWidget(QLabel(tr("Source:")), 0, 0)
        self._source = QComboBox()
        # Saved custom XYZ sources live in the combo alongside the presets
        # (QGIS-style: add once with a name, it is always there).
        self._custom_entries: dict[str, dict] = {}
        self._last_sid: str | None = None
        self._source.currentIndexChanged.connect(self._on_source_changed)
        grid.addWidget(self._source, 0, 1)

        self._remove_btn = QPushButton(tr("Remove this source"))
        self._remove_btn.setStyleSheet("font-size:11px; padding:2px 8px;")
        self._remove_btn.clicked.connect(self._remove_current_custom)
        self._remove_btn.setVisible(False)
        grid.addWidget(self._remove_btn, 1, 1)
        self._populate_sources(select=DEFAULT_SOURCE_ID)

        # One coordinate frame at a time — lat/lon OR UTM WGS84 — chosen
        # here and remembered across sessions (drone users live in UTM).
        grid.addWidget(QLabel(tr("Coordinates:")), 2, 0)
        self._coord_mode = QComboBox()
        self._coord_mode.addItem(tr("Geographic (lat/lon)"), "geo")
        self._coord_mode.addItem(tr("UTM WGS84"), "utm")
        self._coord_mode.currentIndexChanged.connect(self._on_coord_mode)
        grid.addWidget(self._coord_mode, 2, 1)

        self._lat_label = QLabel(tr("Latitude:"))
        grid.addWidget(self._lat_label, 3, 0)
        self._lat = QDoubleSpinBox()
        self._lat.setRange(-85.0, 85.0)
        self._lat.setDecimals(6)
        self._lat.setValue(-12.046400)
        grid.addWidget(self._lat, 3, 1)

        self._lon_label = QLabel(tr("Longitude:"))
        grid.addWidget(self._lon_label, 4, 0)
        self._lon = QDoubleSpinBox()
        self._lon.setRange(-180.0, 180.0)
        self._lon.setDecimals(6)
        self._lon.setValue(-77.042800)
        grid.addWidget(self._lon, 4, 1)

        # The same anchor in UTM WGS84 — the frame a drone survey or a
        # total station reports. Both entries stay in sync: type E/N from
        # the survey OR lat/lon, whichever the paper in hand shows.
        zrow = QWidget()
        zbox = QHBoxLayout(zrow)
        zbox.setContentsMargins(0, 0, 0, 0)
        self._utm_zone = QSpinBox()
        self._utm_zone.setRange(1, 60)
        self._utm_zone.editingFinished.connect(self._sync_ll_from_utm)
        zbox.addWidget(self._utm_zone)
        self._utm_hemi = QComboBox()
        self._utm_hemi.addItem(tr("North"), True)
        self._utm_hemi.addItem(tr("South"), False)
        self._utm_hemi.activated.connect(self._sync_ll_from_utm)
        zbox.addWidget(self._utm_hemi, 1)
        self._utm_zone_label = QLabel(tr("UTM zone:"))
        grid.addWidget(self._utm_zone_label, 5, 0)
        grid.addWidget(zrow, 5, 1)
        self._utm_zone_row = zrow

        self._utm_e_label = QLabel(tr("UTM E:"))
        grid.addWidget(self._utm_e_label, 6, 0)
        self._utm_e = QDoubleSpinBox()
        self._utm_e.setRange(100000.0, 900000.0)
        self._utm_e.setDecimals(2)
        self._utm_e.setGroupSeparatorShown(True)
        self._utm_e.editingFinished.connect(self._sync_ll_from_utm)
        grid.addWidget(self._utm_e, 6, 1)

        self._utm_n_label = QLabel(tr("UTM N:"))
        grid.addWidget(self._utm_n_label, 7, 0)
        self._utm_n = QDoubleSpinBox()
        self._utm_n.setRange(0.0, 10000000.0)
        self._utm_n.setDecimals(2)
        self._utm_n.setGroupSeparatorShown(True)
        self._utm_n.editingFinished.connect(self._sync_ll_from_utm)
        grid.addWidget(self._utm_n, 7, 1)

        self._lat.editingFinished.connect(self._sync_utm_from_ll)
        self._lon.editingFinished.connect(self._sync_utm_from_ll)
        self._sync_utm_from_ll()
        saved_mode = str(QSettings().value("georef/coord_mode", "geo"))
        idx = self._coord_mode.findData(saved_mode)
        self._coord_mode.setCurrentIndex(max(idx, 0))
        self._apply_coord_mode()

        # North angle: turns the map, terrain and
        # every geographic import UNDER the model — the model, its standard
        # views and axis locks stay square. 0 = the green axis points north.
        self._north_label = QLabel(tr("North:"))
        grid.addWidget(self._north_label, 8, 0)
        self._north = QDoubleSpinBox()
        self._north.setRange(-180.0, 180.0)
        self._north.setDecimals(2)
        self._north.setSingleStep(1.0)
        self._north.setWrapping(True)
        self._north.setSuffix("°")
        self._north.setToolTip(tr(
            "Where true north lies, in degrees clockwise from the green (Y) "
            "axis. Turns the base map, the terrain and every geographic "
            "import under the model; the model itself does not move, so its "
            "front/right/top views and axis locks stay square."))
        self._north.editingFinished.connect(self._on_north_edited)
        grid.addWidget(self._north, 8, 1)

        self._straighten = QPushButton(tr("Straighten model on the map"))
        self._straighten.setToolTip(tr(
            "Select the model you turned and dragged onto the site (one "
            "top-level component): it goes back to its own axes and the map "
            "turns under it instead — the north angle and the origin are "
            "set for you, nothing moves on the map."))
        self._straighten.clicked.connect(self._on_straighten)
        grid.addWidget(self._straighten, 9, 0, 1, 2)

        grid.addWidget(QLabel(tr("Zoom:")), 10, 0)
        self._zoom = QSpinBox()
        self._zoom.setRange(1, 21)
        self._zoom.setValue(16)
        self._zoom.valueChanged.connect(self._on_zoom_changed)
        grid.addWidget(self._zoom, 10, 1)

        # Capture area (metres): set by drawing a rectangle in the locator
        # dialog. A square for a site, a long strip for a road. Kept as state,
        # not tray fields (the locator is where you define it).
        self._capture_w = 2400.0
        self._capture_l = 2400.0

        self._find = QPushButton(tr("Search location…"))
        self._find.clicked.connect(self._open_locator)
        grid.addWidget(self._find, 11, 0, 1, 2)

        self._go = QPushButton(tr("Go to location"))
        self._go.clicked.connect(self._go_to)
        grid.addWidget(self._go, 12, 0, 1, 2)

        self._show = QCheckBox(tr("Show base map"))
        self._show.setChecked(True)
        self._show.toggled.connect(self._on_toggle_visible)
        grid.addWidget(self._show, 13, 0, 1, 2)

        # Map opacity: fade the imagery so the model and its lines read on
        # top of it (a plan sheet over the satellite). Document state, lives
        # on the tile layer and travels in the .igz.
        self._opacity = QSlider(Qt.Horizontal)
        style_slider(self._opacity)
        self._opacity.setRange(10, 100)
        self._opacity.setValue(100)
        self._opacity.setToolTip(tr(
            "Map opacity: fade the imagery so the model and its lines read "
            "on top of it"))
        self._opacity.valueChanged.connect(self._on_opacity_changed)
        self._opacity_label = QLabel(tr("Opacity") + " 100 %")
        grid.addWidget(self._opacity_label, 14, 0)
        grid.addWidget(self._opacity, 14, 1)

        self._terrain3d = QCheckBox(tr("3D terrain"))
        self._terrain3d.toggled.connect(self._on_toggle_terrain)
        grid.addWidget(self._terrain3d, 15, 0, 1, 2)

        # The drone survey (Track G, G6). Disabled until one is imported —
        # a checkbox you can tick with nothing behind it just looks broken.
        self._photo_mesh = QCheckBox(tr("Photogrammetric survey"))
        self._photo_mesh.setEnabled(False)
        self._photo_mesh.toggled.connect(self._on_toggle_photo_mesh)
        grid.addWidget(self._photo_mesh, 16, 0, 1, 2)

        # Which layer the survey carries. The import puts it on its own so it
        # can be switched off without taking the model with it; this is for
        # moving it somewhere else (onto an existing "reference" layer, say).
        self._photo_layer = QComboBox()
        self._photo_layer.setEnabled(False)
        self._photo_layer.setToolTip(tr(
            "Layer the survey is on. Hiding that layer hides the survey."))
        self._photo_layer.currentTextChanged.connect(self._on_photo_layer_changed)
        grid.addWidget(QLabel(tr("Layer")), 17, 0)
        grid.addWidget(self._photo_layer, 17, 1)

        # Point clouds (georef/pointcloud.py): shown or not, how they are
        # coloured and how big a point is. Disabled until one is imported.
        self._clouds = QCheckBox(tr("Point clouds"))
        self._clouds.setEnabled(False)
        self._clouds.toggled.connect(self._on_toggle_clouds)
        grid.addWidget(self._clouds, 18, 0, 1, 2)
        self._cloud_color = QComboBox()
        for key, label in (("rgb", tr("True colour")),
                           ("elevation", tr("Elevation")),
                           ("intensity", tr("Intensity")),
                           ("single", tr("Single colour"))):
            self._cloud_color.addItem(label, key)
        self._cloud_color.setEnabled(False)
        self._cloud_color.setToolTip(tr(
            "How the points are coloured. A cloud without that data is "
            "coloured by elevation."))
        self._cloud_color.currentIndexChanged.connect(
            self._on_cloud_color_changed)
        grid.addWidget(QLabel(tr("Colour")), 19, 0)
        grid.addWidget(self._cloud_color, 19, 1)
        # A slider, the size shown live in every view while it is dragged
        # and ONE undo step when it is let go (the Explode slider's way);
        # a click on the track or an arrow key is a step of its own.
        self._cloud_size = QSlider(Qt.Horizontal)
        style_slider(self._cloud_size)
        self._cloud_size.setRange(1, 10)
        self._cloud_size.setPageStep(2)
        self._cloud_size.setValue(2)
        self._cloud_size.setEnabled(False)
        self._cloud_size_value = QLabel("2 px")
        self._cloud_size_value.setMinimumWidth(36)
        self._cloud_size_drag = None    # [(cloud, size before)] mid-drag
        self._cloud_size.sliderPressed.connect(self._on_cloud_size_press)
        self._cloud_size.valueChanged.connect(self._on_cloud_size_changed)
        self._cloud_size.sliderReleased.connect(self._on_cloud_size_release)
        size_row = QHBoxLayout()
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.addWidget(self._cloud_size, 1)
        size_row.addWidget(self._cloud_size_value)
        grid.addWidget(QLabel(tr("Point size")), 20, 0)
        grid.addLayout(size_row, 20, 1)
        # The same switch as Tools ▸ Inferences ▸ Point clouds, where the
        # cloud is: the cursor stops catching on a dense scan to reach the
        # model behind it. Remembered with the other inferences.
        self._cloud_snap = QCheckBox(tr("Snap to points"))
        self._cloud_snap.setEnabled(False)
        self._cloud_snap.setChecked(True)
        self._cloud_snap.setToolTip(tr("Snap to the points of point clouds."))
        self._cloud_snap.toggled.connect(self._on_toggle_cloud_snap)
        grid.addWidget(self._cloud_snap, 21, 0, 1, 2)
        self._cloud_remove = QPushButton(tr("Remove point clouds"))
        self._cloud_remove.setEnabled(False)
        self._cloud_remove.clicked.connect(self._on_remove_clouds)
        grid.addWidget(self._cloud_remove, 22, 0, 1, 2)
        # A linked cloud (georef/copc_cloud.py) whose file could not be
        # opened: what is wrong, and the way to point it at its file again.
        # Enabled only while there is one.
        self._cloud_links = QLabel("")
        self._cloud_links.setWordWrap(True)
        theme_style(self._cloud_links, "color:{muted}; font-size:11px;")
        grid.addWidget(self._cloud_links, 23, 0, 1, 2)
        self._cloud_relocate = QPushButton(tr("Relocate…"))
        self._cloud_relocate.setEnabled(False)
        self._cloud_relocate.setToolTip(tr(
            "Find the file of a linked point cloud that was moved or "
            "renamed, or is on another computer."))
        self._cloud_relocate.clicked.connect(self._on_relocate_cloud)
        grid.addWidget(self._cloud_relocate, 24, 0, 1, 2)

        self._attribution = QLabel("")
        self._attribution.setWordWrap(True)
        theme_style(self._attribution, "color:{muted}; font-size:10px; margin-top:4px;")
        grid.addWidget(self._attribution, 25, 0, 1, 2)

        self._restore_saved_source()
        self._sync_from_scene()

    # ---- Source -------------------------------------------------------------
    def _current_source(self):
        sid = self._source.currentData()
        if sid in self._custom_entries:
            entry = self._custom_entries[sid]
            return custom_source(entry["url"], max_zoom=self._zoom.maximum(),
                                 name=entry["name"])
        if sid == self._ADD or sid is None:
            return None
        return PRESETS[sid]

    # -- Saved custom sources (QGIS-style: named, permanent, in the menu) -----
    def _load_custom_sources(self) -> list[dict]:
        """``[{"name", "url"}]`` from QSettings. Migrates the short-lived
        single-URL preference (``basemap/custom_url``) into a named entry."""
        import json
        from PySide6.QtCore import QSettings
        settings = QSettings()
        raw = settings.value("basemap/custom_sources", "", type=str)
        entries: list[dict] = []
        if raw:
            try:
                entries = [e for e in json.loads(raw)
                           if isinstance(e, dict)
                           and e.get("name") and e.get("url")]
            except ValueError:
                entries = []
        legacy = settings.value("basemap/custom_url", "", type=str)
        if legacy:
            if not any(e["url"] == legacy for e in entries):
                entries.append({"name": "XYZ personalizado", "url": legacy})
                self._store_custom_sources(entries)
            settings.remove("basemap/custom_url")
        return entries

    @staticmethod
    def _store_custom_sources(entries: list[dict]) -> None:
        import json
        from PySide6.QtCore import QSettings
        settings = QSettings()
        settings.setValue("basemap/custom_sources", json.dumps(entries))
        # Flush NOW: a hand-added source must survive even a crash right
        # after saving (QSettings otherwise buffers until a clean exit).
        settings.sync()

    def _populate_sources(self, select: str | None = None) -> None:
        """Rebuild the combo: presets + every saved custom source (by name)
        + the "Add…" action item. Passive — never kicks a tile reset."""
        from PySide6.QtCore import QSignalBlocker
        from georef.tiles import source_slug
        blocker = QSignalBlocker(self._source)
        wanted = select or self._source.currentData()
        self._source.clear()
        for sid, src in PRESETS.items():
            self._source.addItem(tr(src.name), sid)
        self._custom_entries = {}
        for entry in self._load_custom_sources():
            sid = "custom-" + source_slug(entry["name"])
            self._custom_entries[sid] = entry
            self._source.addItem(entry["name"], sid)
        self._source.addItem(tr("Add XYZ source…"), self._ADD)
        idx = self._source.findData(wanted)
        if idx < 0 or wanted == self._ADD:
            idx = self._source.findData(DEFAULT_SOURCE_ID)
        self._source.setCurrentIndex(idx)
        del blocker
        self._last_sid = self._source.currentData()
        self._refresh_remove_btn()

    def _refresh_remove_btn(self) -> None:
        self._remove_btn.setVisible(
            self._source.currentData() in self._custom_entries)
        self.changed.emit()

    def add_custom_source(self, name: str, url: str) -> bool:
        """Save a named XYZ source (upsert by name) and select it. Headless —
        the dialog flow and tests both land here. Returns ``False`` when the
        URL lacks the {z}/{x}/{y} placeholders."""
        from georef.tiles import source_slug
        name = name.strip()
        url = url.strip()
        if not name or not all(k in url for k in ("{z}", "{x}", "{y}")):
            return False
        entries = self._load_custom_sources()
        entries = [e for e in entries
                   if source_slug(e["name"]) != source_slug(name)]
        entries.append({"name": name, "url": url})
        self._store_custom_sources(entries)
        self._populate_sources(select="custom-" + source_slug(name))
        self._save_source_pref()
        self._apply_source()
        return True

    def _on_add_source(self) -> None:
        name, ok = _prompts.get_text(
            self, tr("New XYZ source"), tr("Source name:"))
        if not ok or not name.strip():
            return
        url, ok = _prompts.get_text(
            self, tr("New XYZ source"),
            tr("Tile URL (with {z}/{x}/{y}):"),
            text="https://…/{z}/{x}/{y}.png")
        if not ok:
            return
        if not self.add_custom_source(name, url):
            self._window.statusBar().showMessage(tr(
                "The URL must contain the {z}, {x} and {y} placeholders"),
                5000)
            return
        self._window.statusBar().showMessage(tr(
            "Source '{name}' saved — it will always be in the menu",
            name=name.strip()), 4000)

    def _remove_current_custom(self) -> None:
        from georef.tiles import source_slug
        sid = self._source.currentData()
        entry = self._custom_entries.get(sid)
        if entry is None:
            return
        entries = [e for e in self._load_custom_sources()
                   if source_slug(e["name"]) != source_slug(entry["name"])]
        self._store_custom_sources(entries)
        self._populate_sources(select=DEFAULT_SOURCE_ID)
        self._save_source_pref()
        self._apply_source()

    def _restore_saved_source(self) -> None:
        """Select the source used in the last session (QSettings)."""
        from PySide6.QtCore import QSettings, QSignalBlocker
        sid = QSettings().value("basemap/source", "", type=str)
        if sid and sid != self._ADD:
            idx = self._source.findData(sid)
            if idx >= 0:
                blocker = QSignalBlocker(self._source)
                self._source.setCurrentIndex(idx)
                del blocker
        self._last_sid = self._source.currentData()
        self._refresh_remove_btn()
        src = self._current_source()
        if src is not None:
            self._attribution.setText(src.attribution)

    def _save_source_pref(self) -> None:
        from PySide6.QtCore import QSettings
        sid = self._source.currentData()
        if sid and sid != self._ADD:
            settings = QSettings()
            settings.setValue("basemap/source", sid)
            settings.sync()

    def _on_source_changed(self) -> None:
        if self._source.currentData() == self._ADD:
            # The "Add…" row is an action, not a source: bounce back to the
            # previous selection and open the dialog.
            self._populate_sources(select=self._last_sid)
            self._on_add_source()
            return
        self._last_sid = self._source.currentData()
        self._refresh_remove_btn()
        self._apply_source()

    def _apply_source(self) -> None:
        self._save_source_pref()
        src = self._current_source()
        if src is None:
            return
        self._attribution.setText(src.attribution)
        layer = getattr(self._window.viewport.scene, "tile_layer", None)
        if layer is not None:
            layer.source = src
            self._window.viewport.reset_tiles()

    def _on_zoom_changed(self, z: int) -> None:
        layer = getattr(self._window.viewport.scene, "tile_layer", None)
        if layer is not None:
            layer.zoom = z
            self._window.viewport.reset_tiles()

    # ---- Location -----------------------------------------------------------
    def _on_coord_mode(self, *_a) -> None:
        QSettings().setValue("georef/coord_mode",
                             self._coord_mode.currentData())
        self._apply_coord_mode()

    def _apply_coord_mode(self) -> None:
        utm = self._coord_mode.currentData() == "utm"
        for w in (self._lat_label, self._lat, self._lon_label, self._lon):
            w.setVisible(not utm)
        for w in (self._utm_zone_label, self._utm_zone_row,
                  self._utm_e_label, self._utm_e,
                  self._utm_n_label, self._utm_n):
            w.setVisible(utm)

    def _sync_utm_from_ll(self, *_a) -> None:
        from georef.datum import utm_forward, zone_for_lon
        from PySide6.QtCore import QSignalBlocker
        lat, lon = self._lat.value(), self._lon.value()
        zone = zone_for_lon(lon)
        east, north = utm_forward(lat, lon, zone)
        blockers = [QSignalBlocker(w) for w in
                    (self._utm_zone, self._utm_hemi,
                     self._utm_e, self._utm_n)]
        self._utm_zone.setValue(zone)
        self._utm_hemi.setCurrentIndex(0 if lat >= 0 else 1)
        self._utm_e.setValue(east)
        self._utm_n.setValue(north)
        del blockers
        self.changed.emit()

    def _sync_ll_from_utm(self, *_a) -> None:
        from georef.datum import utm_inverse
        from PySide6.QtCore import QSignalBlocker
        lat, lon = utm_inverse(self._utm_e.value(), self._utm_n.value(),
                               int(self._utm_zone.value()),
                               bool(self._utm_hemi.currentData()))
        if not (-85.0 <= lat <= 85.0 and -180.0 <= lon <= 180.0):
            return
        blockers = [QSignalBlocker(w) for w in (self._lat, self._lon)]
        self._lat.setValue(lat)
        self._lon.setValue(lon)
        del blockers
        self.changed.emit()

    def _open_locator(self) -> None:
        """Open the map locator; on accept, drop the chosen lat/lon and go."""
        from views.location_dialog import pick_location
        src = self._current_source() or PRESETS[DEFAULT_SOURCE_ID]
        result = pick_location(src, self._lat.value(), self._lon.value(), self)
        if result is not None:
            lat, lon, width_m, length_m = result
            self._lat.setValue(lat)
            self._lon.setValue(lon)
            self._sync_utm_from_ll()
            if width_m and length_m:      # a capture rectangle was drawn
                self._capture_w = width_m
                self._capture_l = length_m
            self._go_to()

    def _go_to(self) -> None:
        src = self._current_source()
        if src is None:
            return
        scene = self._window.viewport.scene
        old_datum = getattr(scene, "georef", None)
        moved = (old_datum is not None
                 and (abs(old_datum.lat - self._lat.value()) > 1e-9
                      or abs(old_datum.lon - self._lon.value()) > 1e-9))
        if moved:
            # Moving the anchor relocates everything drawn (the model keeps
            # its LOCAL coordinates) — never do that silently.
            answer = QMessageBox.question(
                self, tr("Move the project origin?"),
                tr("This project already has a location. Moving it makes "
                   "the new point the model's origin (0,0): everything "
                   "drawn keeps its local coordinates and shows up at the "
                   "new spot on the map.\n\nMove the origin?"))
            if answer != QMessageBox.Yes:
                return
        if old_datum is not None and not moved:
            datum = old_datum          # keep the datum (and its altitude)
        else:
            # The altitude reference (e.g. a drone survey's foot elevation)
            # only survives a NEARBY adjustment; carrying it to a distant
            # site would misplace tiles/terrain by the sites' elevation
            # difference — the classic invisible-in-top-view Z error.
            keep_alt = 0.0
            if old_datum is not None:
                import math as _math
                dlat = (self._lat.value() - old_datum.lat) * 111320.0
                dlon = ((self._lon.value() - old_datum.lon) * 111320.0
                        * _math.cos(_math.radians(self._lat.value())))
                if _math.hypot(dlat, dlon) < 1000.0:
                    keep_alt = old_datum.alt
            # The north set with Tools ▸ North before there was a location
            # (or the old datum's) is how the model is drawn on its site:
            # it carries over, the sun does not jump.
            from core.sun import scene_north_deg
            datum = SceneDatum(self._lat.value(), self._lon.value(),
                               alt=keep_alt, north=scene_north_deg(scene))
        scene.georef = datum
        layer = TileLayer(src, zoom=self._zoom.value())
        layer.set_rectangle(self._capture_w, self._capture_l)
        # Guard: a very large capture is capped in detail so it stays bounded.
        if layer.cap_detail(datum, max_tiles=500):
            self._window.viewport.flash_status(tr(
                "Large capture — detail reduced to zoom {z} to stay fast.")
                .format(z=layer.zoom))
        layer.visible = self._show.isChecked()
        # A new capture keeps the terrain as it was (3D or flat).
        layer.terrain3d = bool(getattr(self._window, "_terrain_on", False))
        scene.tile_layer = layer
        self._attribution.setText(src.attribution)
        self._window.viewport.reset_tiles()
        self._frame_camera(max(self._capture_w, self._capture_l) / 2.0)
        self.changed.emit()

    def setup_for_import(self, datum, geo_paths) -> None:
        """After a georef import: anchor the base map at the imported data with a
        reference capture covering it, so 'Show base map' verifies the location."""
        from PySide6.QtCore import QSignalBlocker
        src = self._current_source() or PRESETS[DEFAULT_SOURCE_ID]
        scene = self._window.viewport.scene
        pts = [p for gp in geo_paths for p in gp.points]
        if not pts:
            return
        minx = min(p.x() for p in pts)
        maxx = max(p.x() for p in pts)
        miny = min(p.y() for p in pts)
        maxy = max(p.y() for p in pts)
        self._capture_around(src, scene, datum, minx, miny, maxx, maxy)

    def setup_for_bounds(self, datum, lo, hi) -> None:
        """Same, from a plain local-metre bounding box.

        A photogrammetric survey has no ``geo_paths`` to measure — its extent is
        the mesh itself. Without this the base map keeps whatever capture it had
        (a 1200 m square at the origin, by default), which for a flight a few
        hundred metres away reads as "the imagery doesn't line up" when in fact
        it was simply never fetched for that ground.
        """
        src = self._current_source() or PRESETS[DEFAULT_SOURCE_ID]
        scene = self._window.viewport.scene
        self._capture_around(src, scene, datum,
                             lo.x(), lo.y(), hi.x(), hi.y())

    def _capture_around(self, src, scene, datum, minx, miny, maxx, maxy) -> None:
        from PySide6.QtCore import QSignalBlocker
        margin = 0.15 * max(maxx - minx, maxy - miny, 200.0)
        cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
        self._capture_w = (maxx - minx) + 2 * margin
        self._capture_l = (maxy - miny) + 2 * margin
        layer = TileLayer(src, zoom=self._zoom.value())
        layer.set_rectangle(self._capture_w, self._capture_l, cx=cx, cy=cy)
        layer.cap_detail(datum, max_tiles=500)
        layer.visible = self._show.isChecked()
        layer.terrain3d = bool(getattr(self._window, "_terrain_on", False))
        scene.tile_layer = layer
        self._attribution.setText(src.attribution)
        blockers = [QSignalBlocker(w) for w in (self._lat, self._lon)]
        self._lat.setValue(datum.lat)
        self._lon.setValue(datum.lon)
        del blockers
        self._sync_utm_from_ll()
        self._window.viewport.reset_tiles()
        self.changed.emit()

    def _frame_camera(self, radius: float) -> None:
        from PySide6.QtGui import QVector3D
        vp = self._window.viewport
        vp.camera.set_view("top")
        vp.camera.fit_to(QVector3D(-radius, -radius, 0.0),
                         QVector3D(radius, radius, 0.0))
        vp.update()

    # ---- North angle ----------------------------------------------------------
    def _on_north_edited(self) -> None:
        """Retarget the datum's north angle: a NEW datum object (the tile
        geometry is cached by datum identity), tiles and terrain rebuilt."""
        vp = self._window.viewport
        scene = vp.scene
        datum = getattr(scene, "georef", None)
        if datum is None:
            return
        value = self._north.value()
        if abs(value - getattr(datum, "north", 0.0)) < 1e-9:
            return
        scene.georef = SceneDatum(datum.lat, datum.lon, alt=datum.alt,
                                  north=value)
        scene.version += 1
        self._refresh_map()

    def _refresh_map(self) -> None:
        """The datum changed under the map: drop tile geometry, redo the
        terrain if it is on, repaint."""
        vp = self._window.viewport
        vp.reset_tiles()
        if getattr(self._window, "_terrain_on", False):
            self._window._build_terrain()
        vp.notify_scene_changed()

    def _on_straighten(self) -> None:
        """Undo the turn+drag placement of the selected model by turning the
        map instead (StraightenModelCommand); one undo step."""
        from core.history import StraightenModelCommand, placement_is_identity
        vp = self._window.viewport
        scene = vp.scene
        groups = [g for g in scene.selection
                  if isinstance(g, Group) and g in scene.groups]
        if not groups and len(scene.groups) == 1 and not scene.mesh.faces:
            groups = list(scene.groups)      # the whole model is one component
        if len(groups) != 1 or groups[0].xform is None:
            QMessageBox.information(
                self, tr("Straighten model on the map"),
                tr("Select the placed model: one top-level component (the "
                   "group you turned and dragged onto the site)."))
            return
        if getattr(scene, "georef", None) is None:
            QMessageBox.information(
                self, tr("Straighten model on the map"),
                tr("Set a location first (Go to location)."))
            return
        if placement_is_identity(groups[0].xform):
            # Nothing to take out of this placement — the user picked the
            # wrong group (the DWG instead of the plaza he turned: eleven
            # silent no-ops, Marco 2026-09-14).
            QMessageBox.information(
                self, tr("Straighten model on the map"),
                tr("“{name}” is not turned or moved. Select the model you "
                   "turned and dragged onto the site.",
                   name=groups[0].name))
            return
        cmd = StraightenModelCommand(groups[0])
        vp.history.execute(cmd)
        if vp.history.last_error:
            QMessageBox.warning(self, tr("Straighten model on the map"),
                                tr("Could not straighten: {error}",
                                   error=vp.history.last_error))
            return
        # Keep looking at the same thing: the camera rides the same transform.
        import math
        w, ok = cmd._placement.inverted()
        if ok:
            cam = vp.camera
            cam.target = w.map(cam.target)
            cam.yaw = cam.yaw - math.radians(cmd.degrees)
        self._sync_from_scene()
        self._refresh_map()
        vp.flash_status(tr("Model straightened: north angle {deg}°",
                           deg=f"{scene.georef.north:.2f}"))

    def _on_toggle_visible(self, on: bool) -> None:
        layer = getattr(self._window.viewport.scene, "tile_layer", None)
        if layer is not None:
            layer.visible = on
            self._window.viewport.update()

    def _on_opacity_changed(self, value: int) -> None:
        self._opacity_label.setText(tr("Opacity") + f" {value} %")
        layer = getattr(self._window.viewport.scene, "tile_layer", None)
        if layer is not None:
            layer.opacity = value / 100.0
            self._window.viewport.update()

    def _on_toggle_terrain(self, on: bool) -> None:
        self._window.set_terrain_enabled(on)
        self.changed.emit()

    def _on_toggle_photo_mesh(self, on: bool) -> None:
        mesh = getattr(self._window.viewport.scene, "photo_mesh", None)
        if mesh is None:
            return
        mesh.visible = on
        self._window.viewport.update()

    def _on_photo_layer_changed(self, name: str) -> None:
        mesh = getattr(self._window.viewport.scene, "photo_mesh", None)
        if mesh is None or not name:
            return
        from core.layers import DEFAULT_LAYER
        mesh.layer = None if name == DEFAULT_LAYER else name
        self._window.viewport.update()

    # ---- Point clouds -------------------------------------------------------
    def _point_clouds(self) -> list:
        return list(getattr(self._window.viewport.scene, "point_clouds",
                            None) or ())

    def _set_clouds(self, **changes) -> None:
        clouds = self._point_clouds()
        if not clouds:
            return
        from core.history import SetPointCloudDisplayCommand
        vp = self._window.viewport
        vp.history.execute(SetPointCloudDisplayCommand(clouds, **changes))
        vp.update()

    def _on_toggle_clouds(self, on: bool) -> None:
        self._set_clouds(visible=bool(on))

    def _on_cloud_color_changed(self, _index: int) -> None:
        mode = self._cloud_color.currentData()
        if mode:
            self._set_clouds(color_mode=mode)

    def _on_cloud_size_press(self) -> None:
        """A drag of «Point size» begins (here or on the Site and terrain
        tab's slider, which hands its drag to this one): what each cloud
        has, to put back before the release makes its one step."""
        self._cloud_size_drag = [(c, c.point_size)
                                 for c in self._point_clouds()]

    def _on_cloud_size_changed(self, value: int) -> None:
        self._cloud_size_value.setText(f"{value} px")
        drag = self._cloud_size_drag
        if drag is None:
            # A click on the track, an arrow key, the wheel: one step each.
            self._set_clouds(point_size=float(value))
            return
        # Mid-drag: every view shows the new size, nothing is a step yet.
        for cloud, _before in drag:
            cloud.point_size = float(value)
        self._repaint_views()

    def _on_cloud_size_release(self) -> None:
        drag, self._cloud_size_drag = self._cloud_size_drag, None
        if drag is None:
            return
        value = float(self._cloud_size.value())
        for cloud, before in drag:
            cloud.point_size = before       # the preview was not a step…
        if any(before != value for _cloud, before in drag):
            self._set_clouds(point_size=value)      # …this is
        else:
            self._repaint_views()

    def _repaint_views(self) -> None:
        """Draw again every view of the project in front (its four of a
        split layout too), not only the window's own."""
        win = self._window
        shown = getattr(win, "shown_viewports", None)
        for vp in shown() if callable(shown) else [win.viewport]:
            vp.update()

    def _on_toggle_cloud_snap(self, on: bool) -> None:
        """Tools ▸ Inferences ▸ Point clouds, from here: the window's own
        handler remembers it and ticks the menu (it calls back
        :meth:`sync_point_clouds`, which finds this box as it is)."""
        handler = getattr(self._window, "_on_inference_toggled", None)
        if callable(handler):
            handler("point_cloud", bool(on))
            return
        from core.snap import set_snap_toggle_enabled
        set_snap_toggle_enabled("point_cloud", bool(on))

    def _on_remove_clouds(self) -> None:
        clouds = self._point_clouds()
        if not clouds:
            return
        from core.history import RemovePointCloudsCommand
        vp = self._window.viewport
        vp.history.execute(RemovePointCloudsCommand(clouds))
        vp.update()
        self.sync_point_clouds()

    def _relocate_target(self):
        """The linked cloud «Relocate…» acts on: of those whose file could
        not be opened, a selected one first, else the first; ``None``."""
        scene = self._window.viewport.scene
        lost = [c for c in self._point_clouds() if c.streamed
                and c.status not in ("ready", "pending")]
        chosen = [c for c in lost if c in scene.selection]
        return (chosen or lost or [None])[0]

    def _on_relocate_cloud(self) -> None:
        cloud = self._relocate_target()
        relocate = getattr(self._window, "relocate_point_cloud", None)
        if cloud is not None and callable(relocate):
            relocate(cloud)
        self.sync_point_clouds()

    def sync_point_clouds(self) -> None:
        """Mirror the document's point clouds into the controls (after an
        import, an undo, opening a document), signals blocked."""
        from PySide6.QtCore import QSignalBlocker
        from core.snap import snap_toggle_enabled
        clouds = self._point_clouds()
        have = bool(clouds)
        widgets = (self._clouds, self._cloud_color, self._cloud_size,
                   self._cloud_snap, self._cloud_remove)
        blockers = [QSignalBlocker(w) for w in widgets]
        for w in widgets:
            w.setEnabled(have)
        self._cloud_snap.setChecked(snap_toggle_enabled("point_cloud"))
        if have:
            first = clouds[0]
            self._clouds.setChecked(any(c.visible for c in clouds))
            index = self._cloud_color.findData(first.color_mode)
            if index >= 0:
                self._cloud_color.setCurrentIndex(index)
            self._cloud_size.setValue(int(round(first.point_size)))
            self._cloud_size_value.setText(f"{self._cloud_size.value()} px")
        else:
            self._clouds.setChecked(False)
        del blockers
        # The linked clouds whose file could not be opened, said one a line.
        lost = [c.status_text() for c in clouds if c.streamed
                and c.status not in ("ready", "pending")]
        self._cloud_links.setText("\n".join(t for t in lost if t))
        self._cloud_links.setVisible(bool(lost))
        self._cloud_relocate.setEnabled(self._relocate_target() is not None)
        # Entity Info says what a selected cloud's link is: it follows the
        # link as this tab does — the loader found the file, Relocate…,
        # an undo (each of them calls this).
        info = getattr(getattr(self._window, "tray", None), "entity_info",
                       None)
        if info is not None:
            info.follow_cloud_links()
        self.changed.emit()

    def sync_photo_mesh(self) -> None:
        """Enable the survey controls after an import (or on load)."""
        try:
            self._sync_photo_mesh()
        finally:
            self.changed.emit()

    def _sync_photo_mesh(self) -> None:
        from PySide6.QtCore import QSignalBlocker
        from core.layers import DEFAULT_LAYER
        scene = self._window.viewport.scene
        mesh = getattr(scene, "photo_mesh", None)
        with QSignalBlocker(self._photo_mesh):
            self._photo_mesh.setEnabled(mesh is not None)
            self._photo_mesh.setChecked(mesh is not None
                                        and getattr(mesh, "visible", False))
        with QSignalBlocker(self._photo_layer):
            self._photo_layer.clear()
            self._photo_layer.setEnabled(mesh is not None)
            if mesh is None:
                return
            self._photo_layer.addItems([ly.name for ly in scene.layers])
            current = getattr(mesh, "layer", None) or DEFAULT_LAYER
            index = self._photo_layer.findText(current)
            if index >= 0:
                self._photo_layer.setCurrentIndex(index)

    def sync_from_document(self) -> None:
        """After opening a document: mirror its base map into the panel AND
        fetch the tiles for the capture it carries.

        The passive sync alone is not enough on open — the layer is restored
        with an empty image cache, so without kicking the fetcher the panel
        claims a visible base map over an empty scene.
        """
        self._sync_from_scene()
        layer = getattr(self._window.viewport.scene, "tile_layer", None)
        if layer is not None:
            self._window.viewport.reset_tiles()
            # Saved with the 3D terrain on: build it again (it is display
            # only, never in the file; it fills in as the elevation arrives).
            if getattr(layer, "terrain3d", False):
                self._window._build_terrain()
            self._window.viewport.update()

    def _sync_from_scene(self) -> None:
        """Reflect a datum/layer already on the scene (e.g. loaded from .igz).

        Widgets are updated with signals blocked so this passive sync never
        kicks off a tile reset or a camera move — it only mirrors state.
        """
        from PySide6.QtCore import QSignalBlocker
        scene = self._window.viewport.scene
        datum = getattr(scene, "georef", None)
        layer = getattr(scene, "tile_layer", None)
        blockers = [QSignalBlocker(w) for w in
                    (self._source, self._lat, self._lon, self._zoom, self._show,
                     self._north, self._terrain3d, self._photo_mesh,
                     self._opacity)]
        # A scene recalls the terrain / survey visibility too: keep the
        # boxes honest (an unchecked box over a hidden terrain re-shows it).
        terrain = getattr(scene, "terrain", None)
        hidden = terrain is not None and not getattr(terrain, "visible", True)
        self._terrain3d.setChecked(
            bool(getattr(self._window, "_terrain_on", False)) and not hidden)
        mesh = getattr(scene, "photo_mesh", None)
        if mesh is not None:
            self._photo_mesh.setChecked(getattr(mesh, "visible", False))
        if datum is not None:
            self._lat.setValue(datum.lat)
            self._lon.setValue(datum.lon)
            self._north.setValue(getattr(datum, "north", 0.0))
            self._sync_utm_from_ll()
        if layer is not None:
            idx = self._source.findData(layer.source.id)
            if idx >= 0:
                self._source.setCurrentIndex(idx)
            self._zoom.setValue(layer.zoom)
            self._show.setChecked(layer.visible)
            pct = int(round(100 * float(getattr(layer, "opacity", 1.0))))
            self._opacity.setValue(pct)
            self._opacity_label.setText(tr("Opacity") + f" {pct} %")
            self._attribution.setText(layer.source.attribution)
        else:
            self._attribution.setText(self._current_source().attribution
                                      if self._current_source() else "")
        del blockers  # release the signal blockers
        self._refresh_remove_btn()               # says «changed» too

    def on_scene_changed(self) -> None:
        self._sync_from_scene()
        # An undo or redo can bring a cloud in or take it out.
        self.sync_point_clouds()


class _InModelList(QListWidget):
    """The «In model» list: a row dragged into the view places a copy of
    its component there (``views/place_drag.py``), as «Place a Copy»."""

    #: ``item → starter`` (or ``None``), set by the panel.
    starter_for = None

    def startDrag(self, actions) -> None:          # noqa: N802 — Qt override
        item = self.currentItem()
        starter = (self.starter_for(item) if item is not None
                   and self.starter_for is not None else None)
        if starter is None:
            return
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QDrag
        from views import place_drag
        drag = QDrag(self)
        drag.setMimeData(place_drag.offer(QMimeData(), starter))
        icon = item.icon()
        if not icon.isNull():
            drag.setPixmap(icon.pixmap(self.iconSize()))
        place_drag.run(drag, Qt.CopyAction)


class ComponentsPanel(QWidget):
    """Components tray: thumbnails grouped in a tree of user-owned
    categories (views/component_tree.py).

    The thumbnails are STATIC images — the 2D people are their own PNGs and
    the 3D starters ship pre-rendered PNGs in ``resources/components/thumbs``
    (regenerate with the dev script if the models change) — so showing the
    panel costs a handful of pixmap loads and never touches the GL renderer."""

    COLS = 3
    #: Rows from which the «In model» list offers its name filter.
    FILTER_FROM = 8

    def __init__(self, window, taxonomy=None) -> None:
        super().__init__()
        self._window = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        res = app_root() / "resources" / "components"
        import json as _json
        from core import component_categories
        from views.component_tree import ComponentEntry, ComponentTree
        entries: list = []
        # The 2D people are data too: resources/components/people.json lists
        # key/name/tip and the REAL height each one stands, which is the whole
        # point of a scale figure — <key>.png is the cutout, cropped tight so
        # the height it is given is the height it reads.
        people = res / "people.json"
        if people.exists():
            for entry in _json.loads(people.read_text(encoding="utf-8")):
                entries.append(ComponentEntry(
                    key=f"person:{entry['key']}", label=tr(entry["name"]),
                    tip=tr(entry.get("tip", entry["name"])),
                    icon=res / f"{entry['key']}.png",
                    default_path=("People",),
                    insert=lambda k=entry["key"], h=entry["height"],
                    n=entry["name"]:
                        window._on_insert_person_2d(f"{k}.png", h, n)))
        # The 3D starters are data: resources/components/components.json
        # lists key/name/tip; the model is <key>.glb (Sketchfab CC-BY set,
        # see SOURCES.md) with a pre-rendered thumbs/<key>.png.
        manifest = res / "components.json"
        if manifest.exists():
            for entry in _json.loads(manifest.read_text(encoding="utf-8")):
                key = f"component:{entry['key']}"
                entries.append(ComponentEntry(
                    key=key, label=tr(entry["name"]),
                    tip=tr(entry.get("tip", entry["name"])),
                    icon=res / "thumbs" / f"{entry['key']}.png",
                    default_path=component_categories.DEFAULT_PATHS.get(
                        key, ()),
                    insert=lambda k=entry["key"], n=entry["name"]:
                        window._on_insert_component(k, tr(n))))
        # Components live in categories the user owns: a grid of every
        # component is an endless scroll once the library grows.
        if taxonomy is None:
            taxonomy = component_categories.Taxonomy(
                component_categories.default_path())
        self.tree = ComponentTree(taxonomy, entries)
        lay.addWidget(self.tree)
        # The search box also finds models of the online library (from its
        # index on disk, never waiting on the network): what is downloaded
        # inserts at once, the rest downloads on the click.
        self.tree.extra_title = tr("Component library")
        self.tree.extra_search = self._library_matches
        from core import library as _library
        self.tree.extra_icon = _library.cached_thumbnail
        from PySide6.QtCore import QTimer
        self._lib_icon_timer = QTimer(self)
        self._lib_icon_ticks = 0
        self._lib_icon_timer.timeout.connect(self._lib_icon_tick)
        self.tree.search.textChanged.connect(self._lib_search_changed)
        # The bundled grid is a handful; the rest of the catalogue lives
        # online and is browsed from here (see core/library.py).
        more = QPushButton(tr("More components…"))
        more.setToolTip(tr(
            "Browse the online library and download a model as a component"))
        more.clicked.connect(window._on_open_library)
        lay.addWidget(more)
        custom = QPushButton(tr("Face-me image (PNG)…"))
        custom.setToolTip(tr(
            "Insert your own cutout PNG at real height, always facing "
            "the camera"))
        custom.clicked.connect(window._on_insert_faceme_image)
        lay.addWidget(custom)

        # «My Library»: your own folders of .igz components, as a tree
        # (#1088, #354) — the library you keep, beside the one online.
        from views.user_library import UserLibraryWidget
        self.user_library = UserLibraryWidget(window)
        lay.addWidget(self.user_library)

        # "In model": what THIS drawing contains, the way a components
        # tray usually lists it. The grid above is a library to insert
        # from; it says nothing about what you already have, which is what
        # you actually look for when you want to find or re-place a piece.
        lay.addWidget(QLabel(f"<b>{tr('In model')}</b>"))
        # A long list is searched by name rather than scrolled (the list
        # «can get quite big», PR #4 review). Only shown once it is long.
        self._in_model_filter = QLineEdit()
        self._in_model_filter.setPlaceholderText(tr("Filter by name…"))
        self._in_model_filter.setClearButtonEnabled(True)
        self._in_model_filter.textChanged.connect(self._apply_in_model_filter)
        lay.addWidget(self._in_model_filter)
        self._in_model = _InModelList()
        self._in_model.setToolTip(tr(
            "Components placed in this drawing — click one to select its "
            "copies, or drag it into the view to place another"))
        self._in_model.setDragEnabled(True)
        self._in_model.setDragDropMode(QListWidget.DragOnly)
        self._in_model.starter_for = self._place_copy_starter
        self._in_model.itemClicked.connect(self._select_component)
        # Each row shows what the component looks like
        # (views/component_thumbs.py), not only its name.
        from views.component_thumbs import SIZE as _THUMB
        self._in_model.setIconSize(QSize(_THUMB, _THUMB))
        # Right-click a row: the same two moves the viewport's menu offers,
        # from the list — which is where a long one is searched anyway.
        self._in_model.setContextMenuPolicy(Qt.CustomContextMenu)
        self._in_model.customContextMenuRequested.connect(
            self._in_model_menu)
        # Pictures are drawn for the rows on screen only: a plant of 1 815
        # components drew all of them at every refresh (#158).
        self._in_model.verticalScrollBar().valueChanged.connect(
            self._schedule_thumbs)
        lay.addWidget(self._in_model)
        # The definitions of another document, kept here unplaced: a
        # library drawn from a file of one's own.
        from_file = QPushButton(tr("Components from File…"))
        from_file.setToolTip(tr(
            "Add the components of another IngeTrazo document to this "
            "list, kept in the file and ready to place or swap in"))
        from_file.clicked.connect(window._on_components_from_file)
        lay.addWidget(from_file)
        self.refresh_in_model()


    def _library_matches(self, query: str) -> list:
        from core import library
        from views.component_tree import ComponentEntry
        from views.library_dialog import LibraryDialog
        out = []
        for e in library.search(query):
            ident = e["id"]
            name = LibraryDialog._name_of(e)
            tip = LibraryDialog._cat_label(e.get("categoria", ""))
            if not library.model_on_disk(ident):
                tip += " · " + tr("downloads on insert")
            out.append(ComponentEntry(
                key="library:" + ident, label=name, tip=tip,
                icon=library.cached_thumbnail(ident),
                insert=lambda e=e: self._window.insert_library_component(e)))
        missing = [e.key.split(":", 1)[1] for e in out if e.icon is None]
        if missing:
            library.prefetch_thumbnails(missing)
        return out

    def _lib_search_changed(self, _text) -> None:
        self._lib_icon_ticks = 0
        self._lib_icon_timer.start(300)

    def _lib_icon_tick(self) -> None:
        """Previews of the online matches, as they arrive. The first search
        of a run may find no index on disk yet (it is then fetched in the
        background): once it lands, the search runs again by itself."""
        from core import library
        self._lib_icon_ticks += 1
        if self._lib_icon_ticks > 100:              # 30 s: give up quietly
            self._lib_icon_timer.stop()
            return
        query = self.tree.search.text().strip()
        if not query:
            self._lib_icon_timer.stop()
            return
        if not self.tree._lib_by_key:
            if library.cached_index() is not None:
                self._lib_icon_timer.stop()
                if library.search(query):
                    self.tree.refresh()
            return
        if self.tree.refresh_extra_icons() == 0:
            self._lib_icon_timer.stop()

    def _components_in_model(self) -> list:
        """``[(name, faces, [groups], template)]`` per distinct prototype,
        most copies first. Instances share their prototype mesh, so identity
        groups them — no geometry is walked. Copies nested inside groups
        count too: one put into a group from the Browser used to drop off
        the list (#599, @chakkreetiya). ``template`` is the definition
        kept in the file (``None`` when it is not kept); a kept one with no
        copy placed is a row too, with an empty list."""
        from core.kept_components import kept_template
        from core.purge import iter_groups
        scene = self._window.viewport.scene
        by_proto: dict = {}
        for g in iter_groups(scene.groups):
            if not g.is_component() or getattr(g, "billboard", False):
                continue
            by_proto.setdefault(id(g.mesh), []).append(g)
        from core.mesh import face_count
        from core.group import definition_name
        # The definition's name, not the first copy's own (#199): copies
        # named «Puerta izquierda», «Puerta derecha» list as «Puerta».
        rows = [(definition_name(gs[0]), face_count(gs[0].mesh), gs,
                 kept_template(scene, gs[0].mesh))
                for gs in by_proto.values()]
        rows += [(definition_name(t), face_count(t.mesh), [], t)
                 for t in getattr(scene, "kept_components", None) or ()
                 if id(t.mesh) not in by_proto]
        rows.sort(key=lambda r: (-len(r[2]), (r[0] or "").lower()))
        return rows

    def on_scene_changed(self) -> None:
        """The tray's per-change call. The «In model» list reads every
        definition's signature (its faces and paint) to know whether its
        thumbnail changed: on the Plaza that was +20 ms on every edit, its
        section folded or its tab hidden (release_check, 09-10). Refreshed
        now when on screen, on showing otherwise — like the Browser. A
        window not shown yet (scripts, tests) refreshes at once, as before.

        A change of the view alone (a selection, a group opened) leaves the
        list as it is and only marks the selected row: on the plant of #158
        every click rebuilt it — 0.1 s of ~1 s per click."""
        cv = self._window.viewport.scene.content_version
        if (cv == getattr(self, "_in_model_cv", None)
                and not getattr(self, "_in_model_stale", False)
                and self._in_model.count()):
            self._mark_selected_row()
            return
        if not self._window.isVisible():
            self.refresh_in_model()
            return
        if not self.isVisible():
            if not getattr(self, "_in_model_stale", False):
                # Its rows hold the groups they list: kept while it waits,
                # they held a whole previous document in memory after
                # Open (+130 MB on the Plaza, release_check 10-10).
                self._in_model.clear()
            self._in_model_stale = True
            return
        # On screen: one refresh 300 ms after the last edit, as Materials
        # does — a burst of edits (arrows, repeated pushes) pays it once.
        timer = getattr(self, "_in_model_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._in_model_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._in_model_when_still)
        timer.start(300)

    def _in_model_when_still(self) -> None:
        from views.viewport import wait_for_still_view
        if wait_for_still_view(self._window.viewport, self._in_model_timer):
            self.refresh_in_model()

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        if getattr(self, "_in_model_stale", False):
            self._in_model_stale = False
            self.refresh_in_model()

    def refresh_in_model(self) -> None:
        from views.component_thumbs import thumbnail
        self._in_model_cv = self._window.viewport.scene.content_version
        rows = self._components_in_model()

        def label_of(name, faces, gs, kept):
            label = (f"{name}  ({len(gs)}×, {faces} " + tr("Faces").lower()
                     + ")")
            if kept is not None:
                label += "  · " + tr("kept")
            return label

        def ident(gs, kept):
            d = gs[0] if gs else kept
            return id(d.mesh) if d is not None else None
        # The same definitions in the same order (a copy deleted or pasted:
        # one count changes): the rows are brought up to date where they
        # are. Emptied and filled again, the list of 1 815 laid the whole
        # tray out again, ~0.3 s after each edit on the plant of #158.
        lst = self._in_model
        if (rows and lst.count() == len(rows)
                and all(ident(lst.item(i).data(Qt.UserRole) or [],
                              lst.item(i).data(Qt.UserRole + 1))
                        == ident(r[2], r[3]) for i, r in enumerate(rows))):
            # Only what differs is set: each change of a row makes the
            # list lay all of them out again.
            for i, (name, faces, gs, kept) in enumerate(rows):
                item = lst.item(i)
                label = label_of(name, faces, gs, kept)
                if item.text() != label:
                    item.setText(label)
                old = item.data(Qt.UserRole) or []
                if len(old) != len(gs) or any(a is not b
                                              for a, b in zip(old, gs)):
                    item.setData(Qt.UserRole, gs)
                if item.data(Qt.UserRole + 1) is not kept:
                    item.setData(Qt.UserRole + 1, kept)
            self._mark_selected_row()
            self._apply_in_model_filter()
            return
        self._in_model.clear()
        for name, faces, gs, kept in rows:
            item = QListWidgetItem(label_of(name, faces, gs, kept))
            item.setIcon(self._blank_thumb())
            item.setData(Qt.UserRole, gs)
            item.setData(Qt.UserRole + 1, kept)
            self._in_model.addItem(item)
        if self._in_model.count() == 0:
            self._in_model.addItem(QListWidgetItem(tr("No components yet")))
        self._mark_selected_row()
        self._in_model_filter.setVisible(
            self._in_model.count() >= self.FILTER_FROM
            or bool(self._in_model_filter.text()))
        self._apply_in_model_filter()
        self._schedule_thumbs()

    def _blank_thumb(self) -> QIcon:
        icon = getattr(self, "_blank_icon", None)
        if icon is None:
            from views.component_thumbs import SIZE as _THUMB
            pm = QPixmap(_THUMB, _THUMB)
            pm.fill(Qt.transparent)
            icon = self._blank_icon = QIcon(pm)
        return icon

    def _schedule_thumbs(self, _value=None) -> None:
        """Draw the pictures of the rows now on screen, once the list has
        laid itself out (a scroll, a refresh, a filter, a resize)."""
        timer = getattr(self, "_thumbs_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._thumbs_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._thumbs_when_still)
        timer.start(0)

    def _thumbs_when_still(self) -> None:
        from views.viewport import wait_for_still_view
        # A key too: the Ctrl+Z that follows a Rotate comes without a
        # mouse move, and the pictures landed inside it (20-11).
        if wait_for_still_view(self._window.viewport, self._thumbs_timer,
                               keys=True):
            self._draw_visible_thumbs()

    #: Pictures drawn per turn of the event loop. Each is ~25 ms of
    #: QPainter work on the plaza; the twelve rows a selection scrolled
    #: into view were drawn in one go, and that 0.3 s landed inside the
    #: next thing the hand did — the first Ctrl+Z after a Rotate went from
    #: ~0.25 to ~0.55 s (20-11). Two per turn at most, and no second one
    #: once the turn has spent ``THUMBS_BUDGET_S``; the rest on the next
    #: turns, each one waiting again for the view to be still.
    THUMBS_PER_TURN = 2
    THUMBS_BUDGET_S = 0.012

    def _draw_visible_thumbs(self) -> None:
        import time
        from views.component_thumbs import cached_thumbnail, draw_thumbnail
        t0 = time.perf_counter()
        drawn = 0
        lst = self._in_model
        area = lst.viewport().rect()
        # From the first row on screen down to the last: asking every row
        # of 1 815 for its place took ~0.15 s after each edit (#158).
        first = lst.indexAt(area.topLeft()).row()
        for i in range(max(first, 0), lst.count()):
            item = lst.item(i)
            if item.isHidden():
                continue
            rect = lst.visualItemRect(item)
            if rect.top() > area.bottom():
                break
            if not rect.intersects(area):
                continue
            groups = item.data(Qt.UserRole) or []
            definition = groups[0] if groups else item.data(Qt.UserRole + 1)
            if definition is None:
                continue
            # The picture (from the cache while the definition is as it
            # was) is set when it is not the one the row shows already.
            sig, pm = cached_thumbnail(definition)
            if pm is None:
                if drawn and (drawn >= self.THUMBS_PER_TURN
                              or time.perf_counter() - t0
                              >= self.THUMBS_BUDGET_S):
                    self._schedule_thumbs()     # the rest, next turn
                    return
                pm = draw_thumbnail(definition, sig)
                drawn += 1
            if item.data(Qt.UserRole + 2) != pm.cacheKey():
                item.setIcon(QIcon(pm))
                item.setData(Qt.UserRole + 2, pm.cacheKey())

    def _mark_selected_row(self) -> None:
        """Light the row whose instances are what the model has selected.

        A click on a row selects its instances, the selection bumps the
        scene, and the refresh that follows rebuilt the list -- the row lit
        for a fraction of a second and went dark (#636). Read from the
        selection, the highlight also goes when the selection does."""
        selected = {id(e) for e in self._window.viewport.scene.selection}
        for i in range(self._in_model.count()):
            item = self._in_model.item(i)
            groups = item.data(Qt.UserRole) or []
            if selected and {id(g) for g in groups} == selected:
                self._in_model.setCurrentItem(item)
                return
        self._in_model.setCurrentItem(None)

    def _apply_in_model_filter(self, _text=None) -> None:
        """Hide the rows whose name does not hold the filter text (any
        case, accents as typed). The list keeps its rows; only their
        visibility changes, so a refresh does not lose the filter."""
        needle = self._in_model_filter.text().strip().casefold()
        for i in range(self._in_model.count()):
            item = self._in_model.item(i)
            groups = item.data(Qt.UserRole) or []
            kept = item.data(Qt.UserRole + 1)
            definition = groups[0] if groups else kept
            from core.group import definition_name
            name = (definition_name(definition)
                    if definition is not None else "")
            item.setHidden(bool(needle) and definition is not None
                           and needle not in name.casefold())
        fit_rows(self._in_model, max_rows=12)
        self._schedule_thumbs()

    def _select_component(self, item) -> None:
        groups = item.data(Qt.UserRole)
        if groups:
            self._select_groups(groups)

    def _place_copy_starter(self, item):
        """What «Place a Copy» runs for the row ``item`` — what dragging it
        into the view runs too. ``None`` for «No components yet»."""
        groups = item.data(Qt.UserRole) or []
        kept = item.data(Qt.UserRole + 1)
        if not groups and kept is None:
            return None
        from core.kept_components import make_template, place_copy
        definition = kept if kept is not None else groups[0]
        return lambda: self._window._start_place(place_copy(
            kept if kept is not None else make_template(definition)))

    def _in_model_actions(self, groups, kept=None) -> list:
        """``[(text, callback, checked, tip)]`` for a row of the «In model»
        list — its right-click menu, kept apart so it can be read without
        opening one. ``callback`` None = shown greyed; ``checked`` None =
        not a check entry; ``tip`` None = no tooltip."""
        from core.kept_components import make_template, place_copy
        definition = kept if kept is not None else groups[0]
        swap = [g for g in self._window.viewport.scene.selection
                if isinstance(g, Group) and g.is_component()
                and g.mesh is not definition.mesh]
        out = [(tr("Select Instances ({n})", n=len(groups)),
                (lambda: self._select_groups(groups)) if groups else None,
                None, None)]
        if swap:
            out.append((tr("Replace {n} Selected with This", n=len(swap)),
                        lambda: self._window.replace_selection_with(
                            definition), None, None))
        else:
            out.append((tr("Replace Selection with This"), None, None,
                        tr("Select the instances of another component in "
                           "the model first")))
        out.append((tr("Place a Copy"),
                    lambda: self._window._start_place(place_copy(
                        kept if kept is not None
                        else make_template(definition))), None, None))
        out.append((tr("Keep in File"),
                    lambda: self._window.keep_component(
                        definition, kept is None), kept is not None,
                    tr("Keep this definition in the file even with no copy "
                       "placed, to place it or swap copies for it later")))
        found = self._window.reload_source(definition)
        out.append((tr("Reload · {name}", name=found.name)
                    if found is not None else tr("Reload"),
                    lambda: self._window.reload_component(definition), None,
                    tr("Read its file again: every copy takes the new "
                       "definition and stays where it is")))
        out.append((tr("Reload From…"),
                    lambda: self._window.reload_component_from(definition),
                    None, tr("Choose the file to read this component from")))
        out.append((tr("Rename…"),
                    lambda: self._window.rename_component(definition),
                    None, tr("Renames every copy of this component")))
        out.append((tr("Save to My Library…"),
                    lambda: self._window.save_component_to_library(
                        definition), None,
                    tr("Save this component as a file of its own in your "
                       "library, to use it in other drawings")))
        return out

    def _in_model_menu(self, pos) -> None:
        item = self._in_model.itemAt(pos)
        if item is None:
            return
        groups = item.data(Qt.UserRole) or []
        kept = item.data(Qt.UserRole + 1)
        if not groups and kept is None:
            return                          # «No components yet»
        menu = QMenu(self._in_model)
        menu.setToolTipsVisible(True)
        for text, callback, checked, tip in self._in_model_actions(
                groups, kept):
            act = menu.addAction(text)
            if checked is not None:
                act.setCheckable(True)
                act.setChecked(checked)
            if tip:
                act.setToolTip(tip)
            if callback is None:
                act.setEnabled(False)
            else:
                act.triggered.connect(lambda _c=False, cb=callback: cb())
        menu.exec(self._in_model.viewport().mapToGlobal(pos))

    def _select_groups(self, groups) -> None:
        """Select the copies. The view selects inside ONE open group, so
        when they sit in several, the group holding most of them opens (the
        one already open wins a tie, then the first in the model) and those
        are selected; the status bar says how many are left elsewhere."""
        from core import outliner
        from views.outliner import open_to
        vp = self._window.viewport
        scene = vp.scene
        by_path: dict = {}
        for g in groups:
            path = outliner.path_to(scene.groups, g)
            if path is not None:
                by_path.setdefault(tuple(id(p) for p in path),
                                   (path, []))[1].append(g)
        if not by_path:
            return
        here = tuple(id(p) for p in outliner.open_path(scene))
        path, picks = max(by_path.values(), key=lambda pg: (
            len(pg[1]), tuple(id(p) for p in pg[0]) == here))
        if not open_to(vp, path):
            vp.flash_status(tr(
                "A group around it is hidden or locked: show or unlock "
                "it to select inside"), 3500)
            return
        others = len(groups) - len(picks)
        picks = [g for g in picks if scene.entity_selectable(g)]
        scene.selection.clear()
        scene.selection.update(picks)
        scene.bump_view()
        vp.update()
        self._window.statusBar().showMessage(
            tr("{n} entities selected", n=len(picks)) if not others
            else tr("{n} copies selected; {m} more are inside other groups",
                    n=len(picks), m=others), 4000)


class PartsPanel(QWidget):
    """The parts of the selected component — an outliner, one level
    deep, measured like a cut list.

    Select a component made of parts (an imported model, or one regrouped
    with Split into Pieces) and every part is a row: its name, the material
    most of it wears and its size as length × width × thickness. Clicking a
    row opens the component and selects that part, as double-clicking into
    it would; the check shows or hides it; the name edits in place. Copy
    cut list puts the parts on the clipboard as a table, identical parts
    counted once with their quantity."""

    def __init__(self, window) -> None:
        super().__init__()
        from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QPushButton,
                                       QTreeWidget, QVBoxLayout)
        self._window = window
        self._updating = False
        self._container = None
        self._rows: list = []
        self._cache: dict = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        self._title = QLabel()
        self._title.setWordWrap(True)
        lay.addWidget(self._title)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([tr("Name"), tr("Size"), tr("Material")])
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 110)
        self.tree.setColumnWidth(1, 130)
        self.tree.setToolTip(tr(
            "Click a part to select it inside the component; the check "
            "shows or hides it. To rename: double-click the name, press F2, "
            "or right-click ▸ Rename"))
        from PySide6.QtWidgets import QAbstractItemView
        self.tree.setEditTriggers(QAbstractItemView.DoubleClicked
                                  | QAbstractItemView.EditKeyPressed
                                  | QAbstractItemView.SelectedClicked)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.itemClicked.connect(self._on_clicked)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self._items: list = []          # one per part, in the tree's order
        self._shown_selection: tuple = ()
        # «All parts visible»: checked when none is hidden, partial when
        # some are — a click shows every part (or hides them all when all
        # already show).
        self._all_visible = QCheckBox(tr("All parts visible"))
        self._all_visible.setTristate(True)
        self._all_visible.clicked.connect(self._on_all_visible)
        lay.addWidget(self._all_visible)
        lay.addWidget(self.tree)
        row = QHBoxLayout()
        self._split_btn = QPushButton(tr("Split into Pieces"))
        self._split_btn.setToolTip(tr(
            "Regroup the component by the solids that do not touch"))
        self._split_btn.clicked.connect(self._on_split)
        self._copy_btn = QPushButton(tr("Copy cut list"))
        self._copy_btn.setToolTip(tr(
            "Copy the parts as a table (quantity, parts, material, length, "
            "width, thickness) — pastes into a spreadsheet"))
        self._copy_btn.clicked.connect(self._on_copy)
        row.addWidget(self._split_btn)
        row.addStretch(1)
        row.addWidget(self._copy_btn)
        lay.addLayout(row)
        self._by_material, by_material_row = _wrapping_check(
            tr("Count identical parts only when the material matches too"))
        self._by_material.setChecked(True)
        lay.addWidget(by_material_row)

        # Exploded view (core/explode.py): the parts pulled apart from the
        # assembly's centre. Dragging previews live and lands as ONE undo
        # step on release.
        from PySide6.QtWidgets import QComboBox, QSlider, QWidget as _W
        self._explode_box = _W()
        ex = QVBoxLayout(self._explode_box)
        ex.setContentsMargins(0, 6, 0, 0)
        ex.addWidget(QLabel(f"<b>{tr('Exploded view')}</b>"))
        top = QHBoxLayout()
        self._explode_mode = QComboBox()
        for key, label in (("outward", tr("Outward")),
                           ("z", tr("Along blue (up)")),
                           ("x", tr("Along red")),
                           ("y", tr("Along green"))):
            self._explode_mode.addItem(label, key)
        self._explode_mode.setToolTip(tr(
            "Which way the parts move away from the assembly's centre"))
        self._explode_mode.currentIndexChanged.connect(self._on_explode_mode)
        self._reassemble_btn = QPushButton(tr("Reassemble"))
        self._reassemble_btn.setToolTip(tr(
            "Put every part back where it sits assembled (a part you moved "
            "by hand keeps that move)"))
        self._reassemble_btn.clicked.connect(self._on_reassemble)
        top.addWidget(self._explode_mode, 1)
        top.addWidget(self._reassemble_btn)
        ex.addLayout(top)
        slide = QHBoxLayout()
        self._explode_slider = QSlider(Qt.Horizontal)
        style_slider(self._explode_slider)
        self._explode_slider.setRange(0, 300)
        self._explode_slider.setSingleStep(5)
        self._explode_slider.setPageStep(25)
        self._explode_slider.setToolTip(tr(
            "How far apart: 100% puts every part twice as far from the "
            "centre as it sits assembled"))
        self._explode_value = QLabel("0%")
        self._explode_value.setMinimumWidth(36)
        self._explode_slider.sliderPressed.connect(self._on_explode_press)
        self._explode_slider.valueChanged.connect(self._on_explode_value)
        self._explode_slider.sliderReleased.connect(self._on_explode_release)
        slide.addWidget(self._explode_slider, 1)
        slide.addWidget(self._explode_value)
        ex.addLayout(slide)
        lay.addWidget(self._explode_box)
        self._drag = None           # (container, snapshot, centres) mid-drag
        self.refresh()

    # ---- Refreshing only what is seen -----------------------------------------
    def refresh_when_seen(self) -> None:
        """The tray's refresh after an edit or a selection. Measuring the
        parts reads every face of the component (a 43 000-face truck of the
        library: ~0.7 s on the click that selected it, 28-11), so while the
        list is not on screen — its tab not shown, its section folded or
        scrolled out of view — it is only marked stale and measured the
        first time it is painted again."""
        win = self.window()
        if (win is not None and win.isVisible()
                and (not self.isVisible() or self.visibleRegion().isEmpty())):
            self._stale = True
            return
        self._stale = False
        self.refresh()

    def paintEvent(self, event) -> None:            # noqa: N802 — Qt override
        if getattr(self, "_stale", False):
            self._stale = False
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self, self.refresh)
        super().paintEvent(event)

    # ---- Model → view --------------------------------------------------------
    def _scene(self):
        return self._window.viewport.scene

    def container(self):
        """The component whose parts are listed: the one selected, or the
        one open for editing while you work among its parts."""
        from core.group import Group
        scene = self._scene()
        groups = [g for g in scene.selection if isinstance(g, Group)]
        if len(groups) == 1 and groups[0].children:
            return groups[0]
        edit = scene.edit_group
        if edit is not None and getattr(edit, "children", None):
            return edit
        if len(groups) == 1:
            return groups[0]            # a plain group: offer Split
        return None

    def _row(self, part, shared=None) -> dict:
        """``part``'s row, measured once per version of its geometry — a
        tray refresh follows every edit, and a part is only re-measured
        when it itself changed. ``shared`` is one refresh's cache: the
        parts that are copies of one definition read it once."""
        from core.group import iter_placements
        from core.parts import part_row
        sig = tuple(
            (id(g.mesh), getattr(g.mesh, "_mut_serial", 0),
             tuple(m.data()) if m is not None else None,
             id(getattr(g, "material", None)))
            for g, m in iter_placements(part))
        hit = self._cache.get(id(part))
        if hit is not None and hit[0] == sig:
            row = hit[1]
        else:
            row = part_row(part, shared)
            self._cache[id(part)] = (sig, row)
        row = dict(row)
        row["name"] = part.name
        row["hidden"] = bool(getattr(part, "hidden", False))
        return row

    def refresh(self) -> None:
        """Bring the list up to date — IN PLACE when the component and its
        parts are the ones already listed. Rebuilding on every change threw
        the list back to its top after each click (a part below the
        fourteenth row scrolled out from under the pointer) and killed a
        rename half-typed; only a different component, or a different set
        of parts, rebuilds."""
        from PySide6.QtWidgets import QAbstractItemView, QTreeWidgetItem
        from core.parts import is_surface
        from core.units import fmt_len_fine, fmt_triple
        if self.tree.state() == QAbstractItemView.EditingState:
            return                      # a rename in progress: leave it be
        self._updating = True
        cont = self._container = self.container()
        kids = list(getattr(cont, "children", None) or ())
        alive = {id(k) for k in kids}
        for key in [k for k in self._cache if k not in alive]:
            del self._cache[key]
        shared: dict = {}
        self._rows = [self._row(k, shared) for k in kids]
        listed = [it.data(0, Qt.UserRole) for it in self._items]
        if len(listed) != len(kids) or any(a is not b
                                           for a, b in zip(listed, kids)):
            self.tree.clear()
            self._items = []
            self._shown_selection = ()
            for row in self._rows:
                item = QTreeWidgetItem(["", "", ""])
                item.setData(0, Qt.UserRole, row["part"])
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable
                              | Qt.ItemIsEditable)
                self.tree.addTopLevelItem(item)
                self._items.append(item)
        for item, row in zip(self._items, self._rows):
            if is_surface(row["size"]):
                # No thickness: a skin, a decal, a pane drawn as one plane.
                # Kept — it is what the model shows — but not read as a
                # board with a thickness of 0.
                length, width = row["size"][:2]
                size = tr("{area} — surface", area=(
                    f"{fmt_len_fine(length)} × {fmt_len_fine(width)}"))
                item.setToolTip(1, tr(
                    "No thickness: a surface drawn as a single plane (a "
                    "skin, a decal, a glass pane). It stays in the model; "
                    "the cut list marks it as a surface."))
            else:
                size = fmt_triple(*row["size"], fine=True)
                item.setToolTip(1, "")
            for col, text in enumerate((row["name"], size, row["material"])):
                if item.text(col) != text:
                    item.setText(col, text)
            state = Qt.Unchecked if row["hidden"] else Qt.Checked
            if item.checkState(0) != state:
                item.setCheckState(0, state)
            item.setToolTip(0, tr("{n} faces", n=row["faces"]))
        self._sync_selection()
        hidden = sum(1 for r in self._rows if r["hidden"])
        self._all_visible.setCheckState(
            Qt.Checked if hidden == 0 else
            Qt.Unchecked if hidden == len(self._rows) else Qt.PartiallyChecked)
        self._all_visible.setVisible(bool(kids))
        if cont is None:
            self._title.setText(tr(
                "Select a component to see its parts."))
        elif not kids:
            self._title.setText(tr(
                "«{name}» is one piece. Split into Pieces finds the solids "
                "inside it that do not touch.", name=cont.name))
        else:
            self._title.setText(tr("<b>{name}</b> — {n} parts",
                                   name=cont.name, n=len(kids)))
        self.tree.setVisible(bool(kids))
        self._explode_box.setVisible(len(kids) > 1)
        state = getattr(cont, "exploded", None) or {}
        if self._drag is None:
            self._explode_slider.blockSignals(True)
            self._explode_slider.setValue(
                int(round(100 * float(state.get("factor", 0.0)))))
            self._explode_slider.blockSignals(False)
            self._explode_value.setText(f"{self._explode_slider.value()}%")
            i = self._explode_mode.findData(state.get("mode", "outward"))
            self._explode_mode.blockSignals(True)
            self._explode_mode.setCurrentIndex(max(i, 0))
            self._explode_mode.blockSignals(False)
        self._reassemble_btn.setEnabled(bool(state))
        self._copy_btn.setEnabled(bool(kids))
        self._by_material.parentWidget().setVisible(bool(kids))
        self._split_btn.setEnabled(cont is not None
                                   and not getattr(cont, "billboard", False))
        fit_rows(self.tree, max_rows=14)
        self._updating = False

    def _sync_selection(self) -> None:
        """Highlight the parts selected in the model, and — when that
        selection changed — scroll the first of them into view, so a part
        clicked in the canvas is found in the list without hunting."""
        scene = self._scene()
        chosen = tuple(id(it.data(0, Qt.UserRole)) for it in self._items
                       if it.data(0, Qt.UserRole) in scene.selection)
        self.tree.blockSignals(True)
        for it in self._items:
            want = it.data(0, Qt.UserRole) in scene.selection
            if it.isSelected() != want:
                it.setSelected(want)
        self.tree.blockSignals(False)
        if chosen and chosen != self._shown_selection:
            first = next(it for it in self._items
                         if id(it.data(0, Qt.UserRole)) == chosen[0])
            from PySide6.QtCore import QItemSelectionModel
            self.tree.setCurrentItem(first, 0, QItemSelectionModel.NoUpdate)
            self.tree.scrollToItem(first)
        self._shown_selection = chosen

    # ---- View → model --------------------------------------------------------
    def _on_all_visible(self) -> None:
        """Show every part — or, when every part already shows, hide them
        all — as one undoable step."""
        from core.history import HideCommand
        parts = [r["part"] for r in self._rows]
        hidden = [p for p in parts if p.hidden]
        if hidden:
            cmd = HideCommand(hidden, hidden=False)
        elif parts:
            cmd = HideCommand(parts, hidden=True)
        else:
            return
        self._window.viewport.history.execute(cmd)
        self._window.viewport.update()
        self.refresh()

    def _on_context_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        if item is not None:
            part = item.data(0, Qt.UserRole)
            menu.addAction(tr("Rename…"), lambda: self.tree.editItem(item, 0))
            menu.addAction(tr("Show") if part.hidden else tr("Hide"),
                           lambda: item.setCheckState(
                               0, Qt.Checked if part.hidden else Qt.Unchecked))
            menu.addSeparator()
        menu.addAction(tr("Show all parts"), self._show_all)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _show_all(self) -> None:
        from core.history import HideCommand
        hidden = [r["part"] for r in self._rows if r["part"].hidden]
        if hidden:
            self._window.viewport.history.execute(
                HideCommand(hidden, hidden=False))
            self._window.viewport.update()
            self.refresh()

    def _on_clicked(self, item, column) -> None:
        """Open the component and select the part — the Outliner's click."""
        part = item.data(0, Qt.UserRole)
        cont = self._container
        if part is None or cont is None or part.hidden:
            return
        vp = self._window.viewport
        scene = self._scene()
        # Ctrl/Shift-click picks several rows: select every one of them.
        parts = [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]
        parts = [p for p in parts if p is not None and not p.hidden] or [part]
        if scene.edit_group is not cont:
            vp.begin_group_edit(cont)
            if scene.edit_group is not cont:
                return                      # locked: it did not open
        scene.selection.clear()
        scene.selection.update(parts)
        # Clicked here, so already in view: the refresh this triggers must
        # not scroll the list under the pointer.
        self._shown_selection = tuple(
            id(it.data(0, Qt.UserRole)) for it in self._items
            if it.data(0, Qt.UserRole) in scene.selection)
        scene.bump_view()
        vp.update()

    def _on_item_changed(self, item, column) -> None:
        if self._updating:
            return
        from core.history import HideCommand, RenameGroupCommand
        part = item.data(0, Qt.UserRole)
        if part is None:
            return
        history = self._window.viewport.history
        name = item.text(0).strip()
        if name and name != part.name:
            history.execute(RenameGroupCommand(part, name))
        hide = item.checkState(0) != Qt.Checked
        if hide != bool(part.hidden):
            history.execute(HideCommand([part], hidden=hide))
        self._window.viewport.update()
        self.refresh()

    def _on_split(self) -> None:
        cont = self._container
        if cont is None:
            return
        scene = self._scene()
        if scene.edit_group is cont:
            # Split works on a closed component: step out of it, keep it
            # selected, and split that.
            self._window.viewport.end_group_edit()
        scene.selection.clear()
        scene.selection.add(cont)
        self._window._on_split_into_pieces()
        self.refresh()

    # ---- Exploded view -----------------------------------------------------
    def _explode_target(self):
        """The container the slider drives, ready for its matrix to move:
        leaving an open container first, so the parts are pulled apart in
        the component's own frame rather than a baked world copy."""
        cont = self._container
        if cont is None or len(getattr(cont, "children", None) or ()) < 2:
            return None
        scene = self._scene()
        if scene.edit_group is cont:
            self._window.viewport.end_group_edit()
            scene.selection.clear()
            scene.selection.add(cont)
        return cont

    def _mode(self) -> str:
        return self._explode_mode.currentData() or "outward"

    def _run_explode(self, factor: float) -> None:
        from core.history import ExplodeViewCommand
        cont = self._explode_target()
        if cont is None:
            return
        self._window.viewport.history.execute(
            ExplodeViewCommand(cont, factor, self._mode()))
        self._window.viewport.update()

    def _on_explode_press(self) -> None:
        from core import explode
        cont = self._explode_target()
        if cont is None:
            return
        self._drag = (cont, explode.snapshot(cont),
                      explode.assembled_centres(cont))

    def _on_explode_value(self, value: int) -> None:
        self._explode_value.setText(f"{value}%")
        if self._drag is None:
            # A click on the track or an arrow key: one step, one command.
            self._run_explode(value / 100.0)
            return
        from core import explode
        cont, _snap, centres = self._drag
        explode.apply_explode(cont, value / 100.0, self._mode(), centres)
        scene = self._scene()
        scene.version += 1
        self._window.viewport.update()

    def _on_explode_release(self) -> None:
        if self._drag is None:
            return
        from core import explode
        cont, snap, _centres = self._drag
        self._drag = None
        explode.restore(cont, snap)      # the preview was not a step…
        self._run_explode(self._explode_slider.value() / 100.0)  # …this is

    def _on_explode_mode(self, _index: int) -> None:
        cont = self._container
        if cont is not None and getattr(cont, "exploded", None):
            self._run_explode(self._explode_slider.value() / 100.0)

    def _on_reassemble(self) -> None:
        self._run_explode(0.0)

    def _on_copy(self) -> None:
        from PySide6.QtGui import QGuiApplication
        from core.parts import cut_list, cut_list_text
        from core.units import fmt_len_fine
        lines = cut_list(self._rows,
                         by_material=self._by_material.isChecked())
        text = cut_list_text(lines, fmt_len_fine, [
            tr("Qty"), tr("Parts"), tr("Material"), tr("Length"),
            tr("Width"), tr("Thickness")], surface=tr("surface"))
        QGuiApplication.clipboard().setText(text)
        self._window.viewport.flash_status(tr(
            "Cut list copied: {n} lines, {parts} parts", n=len(lines),
            parts=sum(ln["qty"] for ln in lines)), 4000)


class MaterialsPanel(QWidget):
    """Swatch palette: pick a colour/texture to paint with."""

    COLS = 5

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        if getattr(self, "_in_model_stale", False):
            self._in_model_stale = False
            self.refresh_in_model()

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        self._tile_size = 1.0
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)

        # Active material preview. A flow, so the Default swatch drops to a
        # second line in a narrow tray instead of widening it.
        row = FlowLayout(spacing=6)
        row.addWidget(QLabel(tr("Active:")))
        self._preview = QLabel()
        self._preview.setFixedSize(_SWATCH, _SWATCH)
        self._preview.setFrameShape(QFrame.Box)
        row.addWidget(self._preview)
        # The «Default» swatch: paints the material OFF a side.
        default_btn = _swatch_button(
            _default_pixmap(),
            tr("Default material (no material) — paint with it to remove "
               "a face's or an object's material"))
        default_btn.clicked.connect(self._apply_default)
        self._default_btn = default_btn
        root.addLayout(row)

        # The active material's NAME and colour, on a line of their own
        # under the swatch: in the «Active:» flow they pushed the Default
        # swatch onto a second line and sat lower than the 44 px swatches.
        # A material already in the model is renamed/recoloured on every
        # face that wears it (one undo); the library itself never changes —
        # a library colour edited here becomes a new material of the model.
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(4)
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText(tr("Material name"))
        self._name_edit.setToolTip(tr(
            "Rename the active material — on every face that wears it. "
            "The library keeps its own name."))
        self._name_edit.editingFinished.connect(self._on_name_edited)
        name_row.addWidget(self._name_edit, 1)
        self._color_btn = QPushButton()
        side = self._name_edit.sizeHint().height()
        self._color_btn.setFixedSize(side, side)
        self._color_btn.setToolTip(tr(
            "Change the active colour — on every face that wears it"))
        self._color_btn.clicked.connect(self._on_pick_active_color)
        name_row.addWidget(self._color_btn)
        # As long as the «Recent» row is when full, field and button
        # together: a bar the width of the tray read as out of place.
        cell = _swatch_button(_color_pixmap((1, 1, 1)),
                              "").sizeHint().width()
        recent_w = RECENT_MAX * cell + (RECENT_MAX - 1) * 2
        self._name_edit.setMaximumWidth(max(recent_w - side - 4, 80))
        name_row.addStretch(0)   # only what the field cannot take
        root.addLayout(name_row)

        # The usual "edit material": tile width/height + rotation, tucked
        # behind an Edit toggle so the panel stays clean. Edits the active
        # texture for future paints, and Apply re-stamps the selected
        # textured faces (undoable).
        from PySide6.QtWidgets import QDoubleSpinBox, QToolButton
        self._edit_toggle = QToolButton()
        self._edit_toggle.setText(tr("Edit texture"))
        self._edit_toggle.setCheckable(True)
        set_arrow(self._edit_toggle, Qt.RightArrow)
        self._edit_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._edit_toggle.setStyleSheet(
            "QToolButton { border: none; padding: 2px; }"
            "QToolButton:hover { background: palette(midlight); }")
        row.addWidget(self._edit_toggle)
        row.addWidget(default_btn)
        self._edit_body = QWidget()
        # Two rows, not one: tile size + rotation above, colour below. A
        # single row with W/H/Rot/Colour/mode/Apply runs past the panel's
        # 480 px and the labels start eliding.
        edit_col = QVBoxLayout(self._edit_body)
        edit_col.setContentsMargins(0, 0, 0, 0)
        edit_col.setSpacing(3)
        # The image itself (#1771): a material of the model takes another
        # picture under the SAME name — what attributes, formulas and
        # dynamic components look it up by. Only for a textured material
        # already in the model; a library swatch has no faces to change.
        self._image_row = QWidget()
        image_row = QHBoxLayout(self._image_row)
        image_row.setContentsMargins(0, 0, 0, 0)
        image_row.setSpacing(4)
        image_row.addWidget(QLabel(tr("Image")))
        self._image_thumb = QLabel()
        self._image_thumb.setFixedSize(24, 18)
        image_row.addWidget(self._image_thumb)
        self._image_name = QLabel()
        self._image_name.setMinimumWidth(20)
        self._image_name.setSizePolicy(QSizePolicy.Ignored,
                                       QSizePolicy.Preferred)
        image_row.addWidget(self._image_name, 1)
        change_btn = QPushButton(tr("Change…"))
        change_btn.setToolTip(tr(
            "Use another image for this material — same name, on every "
            "face that wears it"))
        change_btn.clicked.connect(self._on_change_active_image)
        image_row.addWidget(change_btn)
        self._image_row.setVisible(False)
        edit_col.addWidget(self._image_row)
        edit_row = QHBoxLayout()
        edit_col.addLayout(edit_row)
        edit_row.setContentsMargins(0, 0, 0, 0)
        edit_row.addWidget(QLabel(tr("W")))
        self._sw_box = QDoubleSpinBox()
        self._sw_box.setRange(0.01, 1000.0)
        self._sw_box.setDecimals(2)
        self._sw_box.setSingleStep(0.1)
        self._sw_box.setSuffix(" m")
        edit_row.addWidget(self._sw_box)
        edit_row.addWidget(QLabel(tr("H")))
        self._sh_box = QDoubleSpinBox()
        self._sh_box.setRange(0.01, 1000.0)
        self._sh_box.setDecimals(2)
        self._sh_box.setSingleStep(0.1)
        self._sh_box.setSuffix(" m")
        edit_row.addWidget(self._sh_box)
        edit_row.addWidget(QLabel(tr("Rot")))
        self._rot_box = QDoubleSpinBox()
        self._rot_box.setRange(-360.0, 360.0)
        self._rot_box.setDecimals(0)
        self._rot_box.setSingleStep(15.0)
        self._rot_box.setSuffix("°")
        edit_row.addWidget(self._rot_box)
        edit_row.addStretch(1)

        # Colourized material (.skp format): a textured material also carries a
        # COLOUR, and the image is re-tinted toward it. Two genuinely
        # different pictures — Shift keeps the stone's veining and moves it
        # in tone, Tint greyscales first and keeps only the lightness.
        from PySide6.QtWidgets import QComboBox
        tint_row = QHBoxLayout()
        edit_col.addLayout(tint_row)
        tint_row.setContentsMargins(0, 0, 0, 0)
        #: The tint currently in the fields: RGB floats 0-1, or None.
        self._tint = None
        tint_row.addWidget(QLabel(tr("Color")))
        self._tint_btn = QPushButton()
        self._tint_btn.setFixedWidth(44)
        self._tint_btn.setToolTip(tr("Tint the texture toward a colour"))
        self._tint_btn.clicked.connect(self._on_pick_tint)
        tint_row.addWidget(self._tint_btn)
        self._tint_clear = QToolButton()
        self._tint_clear.setText("×")
        self._tint_clear.setToolTip(tr("Remove the colour (back to the "
                                       "original image)"))
        self._tint_clear.clicked.connect(self._on_clear_tint)
        tint_row.addWidget(self._tint_clear)
        self._tint_mode = QComboBox()
        self._tint_mode.addItem(tr("Shift"), 0)
        self._tint_mode.addItem(tr("Tint"), 1)
        self._tint_mode.setToolTip(tr(
            "Shift: move every pixel's hue toward the colour, keeping the "
            "texture's variation. Tint: give every pixel the colour's hue, "
            "keeping the texture's variation in lightness and saturation."))
        tint_row.addWidget(self._tint_mode)
        tint_row.addStretch(1)
        apply_btn = QPushButton(tr("Apply"))
        apply_btn.setToolTip(tr(
            "Resize/rotate/tint the active texture; with textured faces "
            "selected, re-stamps them (undoable)"))
        apply_btn.clicked.connect(self._on_apply_texture_edit)
        tint_row.addWidget(apply_btn)
        # How see-through the material is (#1326), a colour or a texture:
        # the view, the exports and the render show it. A material of the
        # model changes on every face that wears it, as the slider is let
        # go (one undo step); any other, for what is painted next.
        op_row = QHBoxLayout()
        edit_col.addLayout(op_row)
        op_row.setContentsMargins(0, 0, 0, 0)
        op_row.addWidget(QLabel(tr("Opacity")))
        self._opacity_slider = QSlider(Qt.Horizontal)
        self._opacity_slider.setObjectName("material_opacity_slider")
        style_slider(self._opacity_slider)
        self._opacity_slider.setRange(5, 100)
        self._opacity_slider.setSingleStep(5)
        self._opacity_slider.setPageStep(10)
        self._opacity_slider.setValue(100)
        self._opacity_slider.setToolTip(tr(
            "How see-through the material is: 100 % is opaque. It changes "
            "on every face that wears it."))
        self._opacity_label = QLabel("100 %")
        self._opacity_label.setMinimumWidth(40)
        self._opacity_slider.valueChanged.connect(self._on_opacity_moved)
        self._opacity_slider.sliderReleased.connect(self._on_opacity_set)
        op_row.addWidget(self._opacity_slider, 1)
        op_row.addWidget(self._opacity_label)
        self._edit_body.setVisible(False)

        def _toggle_edit(on):
            self._edit_body.setVisible(on)
            set_arrow(self._edit_toggle, Qt.DownArrow if on
                      else Qt.RightArrow)
            if on:
                self._load_texture_fields()

        self._edit_toggle.toggled.connect(_toggle_edit)
        root.addWidget(self._edit_body)
        self._load_texture_fields()

        # The last materials painted with, so texturing a model does not
        # mean hunting for the same brick in the library every time.
        self._recent_heading = self._heading(tr("Recent"))
        root.addWidget(self._recent_heading)
        self._recent_grid = FlowLayout(spacing=2)
        root.addLayout(self._recent_grid)
        if not PaintTool.recent:
            PaintTool.recent = load_recent_materials()
        self._refresh_recent()

        root.addWidget(self._heading(tr("In model")))
        self._in_model_grid = FlowLayout(spacing=2)
        root.addLayout(self._in_model_grid)

        root.addWidget(self._heading(tr("Library")))
        self._build_my_materials(root)
        self._fill_library_categories(root)

        btns = FlowLayout(spacing=4)         # wraps in a narrow tray
        add_color = QPushButton(tr("+ Color…"))
        add_color.clicked.connect(self._add_color)
        add_tex = QPushButton(tr("+ Texture…"))
        add_tex.clicked.connect(self._add_texture)
        purge = QPushButton(tr("Purge"))
        purge.setToolTip(tr("Delete every material no face wears"))
        purge.clicked.connect(self._on_purge)
        import_btn = QPushButton(tr("Import…"))
        import_btn.setToolTip(tr("Paint with a material saved in a file: "
                                 ".igmat or .skm"))
        import_btn.clicked.connect(self._on_import_material)
        btns.addWidget(add_color)
        btns.addWidget(add_tex)
        btns.addWidget(import_btn)
        btns.addWidget(purge)
        root.addLayout(btns)
        root.addStretch(1)

        self._refresh_preview()
        self.refresh_in_model()

    def _heading(self, text: str) -> QLabel:
        lbl = QLabel(text)
        theme_style(lbl, "color:{muted}; margin-top:6px; font-size:11px;")
        return lbl

    # ---- Library (categorised) ------------------------------------------------
    #: Category ids from the manifest → display names (translated).
    CATEGORY_NAMES = {
        "brick": "Brick", "concrete": "Concrete", "stone": "Stone",
        "wood": "Wood", "roof": "Roofing", "floor": "Flooring",
        "metal": "Metal", "ground": "Ground", "glass": "Glass",
        "water": "Water",
        # From the Sweet Home 3D texture libraries (see SOURCES.md): what a
        # wall is finished with, and what goes inside the room.
        "wall": "Wall", "wallpaper": "Wallpaper", "fabric": "Fabric",
        "rug": "Rug", "sky": "Sky", "misc": "Miscellaneous",
    }

    def _fill_library_categories(self, root) -> None:
        """Collapsible category sections fed by the bundled library manifest
        (our own procedural set from scripts/gen_textures.py plus the Sweet
        Home 3D libraries — see SOURCES.md), a Colours section, and any loose
        PNGs the user dropped in resources/textures.

        A section's swatches are built the first time it is OPENED. They all
        start closed, and reading four hundred images to fill panels nobody
        has looked at cost most of the program's start-up: 0.21 s to 0.95 s
        when the libraries arrived. Now the cost falls on the category you
        actually expand, once.
        """
        import json as _json
        from PySide6.QtWidgets import QToolButton

        def section(title, fill=None):
            btn = QToolButton()
            btn.setText(f"  {title}")
            btn.setCheckable(True)
            btn.setChecked(False)
            set_arrow(btn, Qt.RightArrow)
            btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            btn.setStyleSheet(
                "QToolButton { border: none; padding: 4px 2px;"
                " text-align: left; }"
                "QToolButton:hover { background: palette(midlight); }")
            body = QWidget()
            grid = FlowLayout(body, spacing=2)
            grid.setContentsMargins(4, 2, 0, 4)
            body.setVisible(False)

            pending = [fill]

            def toggle(on, b=btn, w=body, g=grid):
                if on and pending[0] is not None:
                    fn, pending[0] = pending[0], None
                    fn(g)
                w.setVisible(on)
                set_arrow(b, Qt.DownArrow if on else Qt.RightArrow)

            btn.toggled.connect(toggle)
            root.addWidget(btn)
            root.addWidget(body)
            return grid

        # ONE Colours section (the usual Colors category): RAL
        # Classic in code order — which is family order, yellows through
        # blacks, without carving the tray up into nine more headings to
        # click through. The eight unnamed swatches that used to sit at the
        # top are gone at Marco's request: beside 213 colours that each
        # carry a reference, a nameless square is only confusing.
        #
        # RAL is the paint you can actually specify, so a colour picked here
        # paints as a NAMED material ("RAL 7035 Gris claro"): what the
        # drawing carries is a reference a painter can buy, not an RGB
        # triple nobody can match.
        ral_colors = []
        if _RAL_FILE.exists():
            data = _json.loads(_RAL_FILE.read_text(encoding="utf-8"))
            for fam in data.get("families", []):
                ral_colors.extend(fam.get("colors", []))

        def fill_colors(grid):
            row = 0
            for c in ral_colors:
                label = "%s · %s" % (c["code"], _ral_name(c))
                b = _swatch_button(_color_pixmap(c["rgb"]), label)
                b.clicked.connect(
                    lambda _=False, col=c: self._apply_color(
                        col["rgb"], "%s %s" % (col["code"], _ral_name(col))))
                grid.addWidget(b, row // self.COLS, row % self.COLS)
                row += 1

        section("%s  (%d)" % (tr("Colors"), len(ral_colors)), fill_colors)

        def fill_items(grid, items):
            row = 0
            for item in items:
                path = _TEX_DIR / "library" / item["file"]
                pm = _texture_pixmap(path, opacity=item.get("opacity"))
                if pm is None:
                    continue
                b = _swatch_button(pm, tr(item["name"]))
                b.clicked.connect(
                    lambda _=False, p=str(path), it=item:
                    self._apply_texture(p, sw=it.get("sw"),
                                        sh=it.get("sh"),
                                        name=tr(it["name"]),
                                        opacity=it.get("opacity")))
                grid.addWidget(b, row // self.COLS, row % self.COLS)
                row += 1

        manifest = _TEX_DIR / "library.json"
        if manifest.exists():
            data = _json.loads(manifest.read_text(encoding="utf-8"))
            for cat in data.get("categories", []):
                items = cat.get("items", [])
                if not items:
                    continue
                title = tr(self.CATEGORY_NAMES.get(cat["id"], cat["id"]))
                section("%s  (%d)" % (title, len(items)),
                        lambda g, it=items: fill_items(g, it))

        def fill_loose(grid, paths):
            for i, path in enumerate(paths):
                pm = _texture_pixmap(path)
                if pm is None:
                    continue
                b = _swatch_button(pm, path.stem)
                b.clicked.connect(
                    lambda _=False, p=str(path), n=path.stem:
                    self._apply_texture(p, name=n))
                grid.addWidget(b, i // self.COLS, i % self.COLS)

        loose = sorted(_TEX_DIR.glob("*.png"))
        if loose:
            section(tr("Other"), lambda g, ps=loose: fill_loose(g, ps))

    # ---- Material files (.igmat, #1427) -----------------------------------
    def _build_my_materials(self, root) -> None:
        """«My materials»: the user's own .igmat files (formats.igmat's
        user folder), the same in every project. Like the other library
        sections it starts closed and reads its files when first opened;
        unlike them it is filled again whenever a material is added."""
        from PySide6.QtWidgets import QToolButton
        btn = self._my_toggle = QToolButton()
        btn.setCheckable(True)
        set_arrow(btn, Qt.RightArrow)
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setStyleSheet(
            "QToolButton { border: none; padding: 4px 2px;"
            " text-align: left; }"
            "QToolButton:hover { background: palette(midlight); }")
        body = self._my_body = QWidget()
        self._my_grid = FlowLayout(body, spacing=2)
        self._my_grid.setContentsMargins(4, 2, 0, 4)
        body.setVisible(False)
        #: Each file's materials, keyed by (path, mtime): re-opening the
        #: section does not unpack the same files again.
        self._my_cache: dict = {}
        self._my_stale = True

        def toggle(on):
            if on and self._my_stale:
                self._refresh_my_materials()
            body.setVisible(on)
            set_arrow(btn, Qt.DownArrow if on else Qt.RightArrow)

        btn.toggled.connect(toggle)
        root.addWidget(btn)
        root.addWidget(body)
        self._my_title()

    def _my_title(self, count: int | None = None) -> None:
        from formats.igmat import user_material_files
        if count is None:
            count = len(user_material_files())
        self._my_toggle.setText("  %s  (%d)" % (tr("My materials"), count))

    def _my_materials(self) -> list:
        """``(file, Material)`` for every material in «My materials»; a
        file that cannot be read is skipped."""
        from formats.igmat import (MaterialFileError, load_materials,
                                   user_material_files)
        out, cache = [], {}
        for path in user_material_files():
            try:
                key = (str(path), path.stat().st_mtime_ns)
            except OSError:
                continue
            mats = self._my_cache.get(key)
            if mats is None:
                try:
                    mats = load_materials(path)
                except (OSError, MaterialFileError):
                    mats = []
            cache[key] = mats
            out.extend((path, m) for m in mats)
        self._my_cache = cache
        return out

    def _refresh_my_materials(self) -> None:
        """Lay the «My materials» swatches out again — now when the section
        is open, else the next time it is opened."""
        if not self._my_body.isVisible() and not self._my_toggle.isChecked():
            self._my_stale = True
            self._my_title()
            return
        self._my_stale = False
        grid = self._my_grid
        while grid.count():
            w = grid.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        files = set()
        for path, mat in self._my_materials():
            files.add(path)
            tex = mat.texture
            pm = (_texture_pixmap(tex["path"]) if tex
                  else _color_pixmap(tuple(mat.color)))
            if pm is None:
                continue
            b = _swatch_button(pm, mat.name)
            b.clicked.connect(lambda _=False, m=mat: self._use_material(m))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda _pos, p=path, w=b: self._my_swatch_menu(w, p))
            grid.addWidget(b)
        self._my_title(len(files))

    def _my_swatch_menu(self, button, path) -> None:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QCursor
        menu = QMenu(button)
        menu.addAction(tr("Remove from My materials"),
                       lambda: QTimer.singleShot(
                           0, lambda: self._remove_my_material(path)))
        menu.exec(QCursor.pos())

    def _remove_my_material(self, path) -> None:
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(
                self, tr("My materials"),
                tr("Remove '{name}' from My materials?",
                   name=Path(path).stem)) != QMessageBox.Yes:
            return
        try:
            Path(path).unlink()
        except OSError as exc:
            QMessageBox.warning(self, tr("My materials"), str(exc))
            return
        self._refresh_my_materials()

    def _add_to_my_materials(self, name: str) -> None:
        """Right-click ▸ Add to My materials on a swatch of «In model»."""
        from formats.igmat import add_user_material
        mat = self._window.viewport.scene.materials.get(name)
        if mat is None:
            return
        try:
            add_user_material(mat)
        except OSError as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, tr("My materials"), str(exc))
            return
        self._refresh_my_materials()
        self._window.statusBar().showMessage(
            tr("'{name}' added to My materials", name=name), 3000)

    def _export_material(self, name: str) -> None:
        """Right-click ▸ Export material… on a swatch of «In model»."""
        from PySide6.QtWidgets import QMessageBox
        from formats.igmat import EXTENSION, file_stem, save_materials
        mat = self._window.viewport.scene.materials.get(name)
        if mat is None:
            return
        start = str(Path.home() / f"{file_stem(name)}{EXTENSION}")
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export material"), start,
            tr("IngeTrazo material (*.igmat)"))
        if not path:
            return
        if not path.lower().endswith(EXTENSION):
            path += EXTENSION
        try:
            save_materials(path, [mat])
        except OSError as exc:
            QMessageBox.warning(self, tr("Export material"), str(exc))
            return
        self._window.statusBar().showMessage(
            tr("Material '{name}' exported", name=name), 3000)

    def _on_import_material(self) -> None:
        """Import…: the file's first material becomes the active paint; all
        of them go into «Recent». An IngeTrazo ``.igmat`` or an
        ``.skm`` (#1482)."""
        from PySide6.QtWidgets import QMessageBox
        from formats.igmat import MaterialFileError, load_materials
        from formats.skm import EXTENSION as SKM, load_skm
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Import material"), str(Path.home()),
            ";;".join((tr("Material files (*.igmat *.skm)"),
                       tr("IngeTrazo material (*.igmat)"),
                       tr("SKM material (*.skm)"))))
        if not path:
            return
        try:
            if Path(path).suffix.lower() == SKM:
                mats = load_skm(path)
            else:
                mats = load_materials(path)
        except (OSError, MaterialFileError) as exc:
            QMessageBox.warning(
                self, tr("Import material"),
                tr("Could not read {file}: {error}",
                   file=Path(path).name, error=str(exc)))
            return
        if not mats:
            QMessageBox.information(
                self, tr("Import material"),
                tr("{file} has no material to paint with.",
                   file=Path(path).name))
            return
        for mat in reversed(mats[1:]):
            self._use_material(mat, activate=False)
        self._use_material(mats[0])
        self._window.statusBar().showMessage(
            tr("Material '{name}' ready — click faces to paint it",
               name=PaintTool.current_material.name)
            if len(mats) == 1 else
            tr("{count} materials imported into Recent", count=len(mats)),
            4000)

    def _use_material(self, mat, activate: bool = True) -> None:
        """Make a material from a file the active paint (``activate``) and
        put it in «Recent». It enters the model's registry on first paint,
        as a library swatch does. When the model already has a DIFFERENT
        material of that name, this one paints as «name (2)», so it never
        repaints the faces of the other."""
        from copy import deepcopy
        from dataclasses import replace
        from core.materials import free_name
        from tools.paint import push_recent
        scene = self._window.viewport.scene
        existing = scene.materials.get(mat.name)
        if existing is not None:
            if existing.same_recipe(mat):
                mat = existing
            else:
                mat = replace(mat, name=free_name(mat.name, scene.materials))
        entry = {k: (list(v) if isinstance(v, tuple) else v)
                 for k, v in mat.face_attrs().items()}
        if mat.texture is not None:
            entry.pop("color", None)
        if mat.finish:
            entry["finish"] = mat.finish     # kept until it is painted
        if mat.render:
            entry["render"] = dict(mat.render)
        if mat.maps:
            entry["maps"] = deepcopy(mat.maps)
        PaintTool.recent = push_recent(PaintTool.recent, entry)
        save_recent_materials(PaintTool.recent)
        self._refresh_recent()
        if not activate:
            return
        PaintTool.current_is_default = False
        PaintTool.current_texture_plane = None
        if mat.texture is not None:
            PaintTool.current_texture = dict(mat.texture)
        else:
            PaintTool.current_texture = None
            PaintTool.current_color = tuple(mat.color)
        PaintTool.current_opacity = mat.opacity
        PaintTool.current_material = mat
        self._window._activate_tool("paint")
        self._load_texture_fields()
        self._refresh_preview()

    def _on_purge(self) -> None:
        """Sweep the registry materials no face wears.

        These are invisible here — the swatches above are built from painted
        faces, not from the registry — so an import's leftovers only ever
        show up as weight in the saved ``.igz``."""
        from PySide6.QtWidgets import QMessageBox
        from core.history import PurgeUnusedCommand
        scene = self._window.viewport.scene
        cmd = PurgeUnusedCommand(layers=False, materials=True)
        _, n_mats = cmd.counts(scene)
        if not n_mats:
            QMessageBox.information(
                self, tr("Purge"), tr("Every material is in use."))
            return
        names = [n for n, _m in (cmd._materials or [])]
        preview = ", ".join(names[:12]) + ("…" if len(names) > 12 else "")
        if QMessageBox.question(
                self, tr("Purge"),
                tr("Delete {n} materials no face wears?", n=n_mats)
                + f"\n\n{preview}") != QMessageBox.Yes:
            return
        self._window.viewport.history.execute(cmd)
        self.refresh_in_model()
        self._window.statusBar().showMessage(
            tr("{n} unused materials purged", n=n_mats), 3000)

    def refresh_in_model(self) -> None:
        """Rebuild the 'En el modelo' swatches from the materials in use."""
        vp = self._window.viewport
        self._in_model_cv = vp.scene.content_version
        hist = getattr(vp, "history", None)
        # What each mesh wears, from the last scan, holds while nothing but
        # commands that keep groups (or paint) changed the model since: a
        # Delete or a Paste beside 2 722 meshes reads only the new ones
        # (~0.4 s on the plant of #158).
        worn = getattr(self, "_worn_by_mesh", None)
        if (worn is None or hist is None
                or hist.groups_cv.get("paint") != self._in_model_cv):
            worn = self._worn_by_mesh = {}
        if hist is not None:
            hist.paint_cv = self._in_model_cv
            hist.groups_cv["paint"] = self._in_model_cv
        # Keep the tray where the user left it. The old swatches only went
        # away at the next event-loop turn (deleteLater), so for a moment
        # the grid held both sets, grew, and the scroll area jumped — the
        # library list slid by itself each time a component was made
        # (Rafael, revision 4, 02:14 and 06:20).
        from PySide6.QtWidgets import QScrollArea
        area = self.parent()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parent()
        bar = area.verticalScrollBar() if area is not None else None
        keep = bar.value() if bar is not None else None
        # One swatch per material: the key holds its name (the registry
        # identity) beside its look, so two materials of the same colour
        # or picture can each be picked and edited (#194).
        colors: dict = {}      # ((rgb, opacity), name) → rgb
        textures: dict = {}    # (path, name) → texture
        opacities: dict = {}   # (path, name) → translucency (glass)
        scene = self._window.viewport.scene

        live: dict = {}

        def mesh_wears(mesh, face_attrs):
            # Each mesh's first face of every distinct paint, in face order:
            # what the tally below keeps of it (a later face with the same
            # name, picture, opacity and colour adds nothing).
            m = mesh.__dict__.get("_mut_serial") if hasattr(
                mesh, "__dict__") else None
            hit = worn.get(id(mesh))
            if hit is not None and hit[0] is mesh and hit[1] == m:
                live[id(mesh)] = hit
                return hit[2]
            out, keys = [], set()
            for attrs in face_attrs(mesh):
                tex = attrs.get("texture")
                path = tex.get("path") if tex else None
                col = attrs.get("color")
                k = (attrs.get("mat"), path,
                     attrs.get("opacity"),
                     None if path or col is None else tuple(col))
                if k not in keys:
                    keys.add(k)
                    out.append(attrs)
            live[id(mesh)] = (mesh, m, out)
            return out

        def in_use():
            # The first wear of each paint is all the tally keeps, so each
            # mesh is read once, not once per copy (21 406 copies of 2 722
            # meshes in #158), and a lazy one stays unbuilt.
            from core.mesh import edge_materials, face_attrs
            def paint_attrs(mesh):
                yield from face_attrs(mesh)
                yield from edge_materials(mesh)
            for f in scene.loose_mesh.faces:
                if scene.entity_visible(f):
                    yield f.attrs
            for edge in scene.loose_mesh.edges:
                if edge.material and scene.entity_visible(edge):
                    yield edge.material
            seen: set = set()
            for g, _m in scene.placements():
                if id(g.mesh) not in seen:
                    seen.add(id(g.mesh))
                    yield from mesh_wears(g.mesh, paint_attrs)
            # A group's paint lives on the group, not on its faces (#133,
            # @fafecm: it only showed up here once the group was exploded).
            from core.group import iter_placements
            for top in scene.groups:
                for g, _m in iter_placements(top):
                    paint = getattr(g, "material", None)
                    if paint:
                        yield paint

        tally = list(in_use())
        self._worn_by_mesh = live        # the meshes the model still has
        for attrs in tally:
            mat = attrs.get("mat") or None
            tex = attrs.get("texture")
            if tex and tex.get("path"):
                key = (tex["path"], mat or None)
                textures.setdefault(key, tex)
                if attrs.get("opacity") is not None:
                    opacities.setdefault(key, attrs.get("opacity"))
            else:
                col = attrs.get("color")
                if col is not None:
                    opacity = _normal_opacity(attrs.get("opacity"))
                    colors[((tuple(col), opacity), mat or None)] = col
        # A paint with no name goes with a material that looks the same.
        for found in (colors, textures):
            named = {look for look, name in found if name}
            for key in [k for k in found if k[1] is None and k[0] in named]:
                del found[key]
        # The same swatches as on screen (a Delete, a Paste that brought no
        # new paint): they stay — laying out a hundred buttons again took
        # ~0.2 s on the plant of #158.
        registry = vp.scene.materials
        adjusted = {n for n, m in registry.items() if m.render or m.maps}
        sig = (tuple((look, tuple(c), name)
                     for (look, name), c in colors.items()),
               tuple((p, repr(sorted(t.items())), name,
                      opacities.get((p, name)), _file_stamp(p))
                     for (p, name), t in textures.items()),
               tuple(sorted(adjusted)))
        if (sig == getattr(self, "_swatch_sig", None)
                and self._in_model_grid.count() == self._swatch_count):
            return
        while self._in_model_grid.count():
            item = self._in_model_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        i = 0
        for ((_rgb, opacity), name), col in colors.items():
            # A named material shows its NAME (the registry identity the
            # .skp import now preserves); an anonymous paint stays "Color".
            label = name or tr("Color")
            pm = _color_pixmap(tuple(col), opacity=opacity)
            if name in adjusted:
                pm = _adjusted_pixmap(pm)
            b = _swatch_button(pm, label)
            b.paint_key = ("c", (_rgb, opacity), name)
            b.clicked.connect(lambda _=False, c=tuple(col), n=name,
                              o=opacity:
                              self._apply_color(c, name=n, opacity=o))
            if name:
                # Slice (b): edit the material once, restamp every face
                # that wears it — right-click the swatch; and its finish
                # for the render (#181).
                b.setContextMenuPolicy(Qt.CustomContextMenu)
                b.customContextMenuRequested.connect(
                    lambda _pos, n=name, c=tuple(col), w=b:
                    self._swatch_menu(w, n, color=c))
            self._in_model_grid.addWidget(b, i // self.COLS, i % self.COLS)
            i += 1
        for (path, t_name), tex in textures.items():
            t_opacity = opacities.get((path, t_name))
            pm = _texture_pixmap(path, opacity=t_opacity)
            if pm is None:
                continue
            if t_name in adjusted:
                pm = _adjusted_pixmap(pm)
            b = _swatch_button(pm, t_name or Path(path).stem)
            b.paint_key = ("t", path, t_name)
            b.clicked.connect(
                lambda _=False, t=dict(tex), n=t_name,
                o=t_opacity: self._apply_texture(
                    t["path"], t.get("sw", 1.0), name=n, opacity=o))
            if t_name:
                b.setContextMenuPolicy(Qt.CustomContextMenu)
                b.customContextMenuRequested.connect(
                    lambda _pos, n=t_name, w=b: self._swatch_menu(
                        w, n, color=self._plain_color(n)))
            self._in_model_grid.addWidget(b, i // self.COLS, i % self.COLS)
            i += 1
        self._swatch_sig = sig
        self._swatch_count = self._in_model_grid.count()
        self._mark_active()
        if bar is not None and keep is not None:
            from PySide6.QtCore import QTimer
            bar.setValue(keep)
            # …and once more after the layout settles its new height.
            QTimer.singleShot(0, lambda b=bar, v=keep: b.setValue(v))

    # ---- The active paint's swatch ------------------------------------------
    def _active_swatch(self):
        """The swatch of what the next click paints: «Default», one of «In
        model», or ``None`` when the model does not wear it."""
        if PaintTool.current_is_default:
            return self._default_btn
        mat = PaintTool.current_material
        name = mat.name if mat is not None else None
        tex = PaintTool.current_texture
        if tex is not None:
            paint = ("t", tex.get("path"))
        else:
            paint = ("c", (tuple(PaintTool.current_color),
                           _normal_opacity(PaintTool.current_opacity)))
        grid = self._in_model_grid
        swatches = [grid.itemAt(i).widget() for i in range(grid.count())]
        same = [b for b in swatches if b.paint_key[:2] == paint]
        if name is None:
            return same[0] if same else None
        # A material can be worn in more than one paint (a face recoloured
        # on its own): the very one first, else any of that name.
        return next((b for b in same + swatches if b.paint_key[2] == name),
                    None)

    def _mark_active(self) -> None:
        """Frame the active paint's swatch, and no other."""
        active = self._active_swatch()
        grid = self._in_model_grid
        for b in [self._default_btn] + [grid.itemAt(i).widget()
                                        for i in range(grid.count())]:
            b.set_active(b is active)

    def reveal_active(self) -> None:
        """Unfold this section and scroll to the active paint's swatch (or
        to «Active:» when the model does not wear it)."""
        vp = self._window.viewport
        cv = vp.scene.content_version
        if (cv != getattr(self, "_in_model_cv", None)
                and cv != getattr(getattr(vp, "history", None),
                                  "paint_cv", None)):
            # An edit whose refresh is still waiting (Tray.on_scene_changed).
            self._in_model_stale = False
            self.refresh_in_model()
        section = self.parentWidget()
        while section is not None and not isinstance(section, _Section):
            section = section.parentWidget()
        if section is not None:
            section.unfold()
        # Once the tray and the section have their new size.
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self, lambda: QTimer.singleShot(
            0, self, self._scroll_to_active))

    def _scroll_to_active(self) -> None:
        from PySide6.QtWidgets import QScrollArea
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        target = self._active_swatch() or self._preview
        if area is None or not target.isVisible():
            return
        if target.visibleRegion().boundingRect() == target.rect():
            return                      # all of it on screen: nothing moves
        area.ensureWidgetVisible(self._preview, 0, 8)
        area.ensureWidgetVisible(target, 0, 8)

    # ---- Apply / add --------------------------------------------------------
    def _apply_color(self, rgb, name: str | None = None,
                     opacity=None) -> None:
        opacity = _normal_opacity(opacity)
        PaintTool.current_is_default = False
        PaintTool.current_color = tuple(rgb)
        PaintTool.current_texture = None
        PaintTool.current_material = self._material_for(
            name, color=tuple(rgb), opacity=opacity)
        PaintTool.current_opacity = _normal_opacity(
            PaintTool.current_material.opacity
            if PaintTool.current_material is not None else opacity)
        self._window._activate_tool("paint")
        self._refresh_preview()

    def _swatch_menu(self, button, name: str, color=None) -> None:
        """Right-click on a named material: edit its colour, and choose its
        finish for Render with Blender (#181) — «Automatic» names the finish
        it would be guessed as, so the user sees what the name already says."""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu
        from core import finish as fin
        from views.popup_room import keep_inside
        scene = self._window.viewport.scene
        mat = scene.materials.get(name)
        menu = QMenu(button)
        keep_inside(menu, self)
        if mat is not None:
            from PySide6.QtCore import QTimer
            menu.addAction(tr("Rename…"),
                           lambda: QTimer.singleShot(
                               0, lambda: self._ask_rename(name)))
            if mat.texture:
                menu.addAction(tr("Change image…"),
                               lambda: QTimer.singleShot(
                                   0, lambda: self._change_image(name)))
        if color is not None:
            # The dialog opens once the menu has closed: a modal opened
            # inside the menu's own event loop came back without a colour.
            from PySide6.QtCore import QTimer
            menu.addAction(tr("Edit colour…"),
                           lambda: QTimer.singleShot(
                               0, lambda: self._edit_named_color(name, color)))
        if mat is not None:
            # Material files (#1427): take it to another project.
            from PySide6.QtCore import QTimer
            menu.addAction(tr("Export material…"),
                           lambda: QTimer.singleShot(
                               0, lambda: self._export_material(name)))
            menu.addAction(tr("Add to My materials"),
                           lambda: self._add_to_my_materials(name))
            sub = menu.addMenu(tr("Finish for the render"))
            keep_inside(sub, self, menu)
            pic = (mat.texture or {}).get("path")
            guessed = fin.guess(name, pic and Path(pic).name, mat.opacity)

            def shown(text, chosen):
                # The finish this material wears, adjusted (#194).
                return (tr("{finish} (custom)", finish=text)
                        if chosen and (mat.render or mat.maps) else text)
            auto = sub.addAction(shown(
                tr("Automatic: {finish}", finish=tr(fin.LABELS[guessed])),
                mat.finish not in fin.FINISHES))
            auto.setCheckable(True)
            auto.setChecked(mat.finish not in fin.FINISHES)
            auto.triggered.connect(lambda: self._set_finish(name, None))
            sub.addSeparator()
            sub.setToolTipsVisible(True)
            for i, (_title, group) in enumerate(fin.GROUPS):
                if i:
                    sub.addSeparator()
                for key in group:
                    act = sub.addAction(shown(tr(fin.LABELS[key]),
                                              mat.finish == key))
                    act.setToolTip(tr(fin.HINTS[key]))
                    act.setCheckable(True)
                    act.setChecked(mat.finish == key)
                    act.triggered.connect(
                        lambda _c=False, k=key: self._set_finish(name, k))
            # Beyond the six finishes: reflection, metallic, transparency,
            # relief and its own light, slider by slider (#194).
            menu.addAction(tr("Material for the render…"),
                           lambda: QTimer.singleShot(
                               0, lambda: self._edit_render(name)))
        if not menu.isEmpty():
            menu.exec(QCursor.pos())

    def _edit_render(self, name: str) -> bool:
        """Right-click ▸ «Material for the render…» (#194): the finish and
        its adjustments in a dialog, one undoable step. False when nothing
        changed (cancelled, or accepted as it was)."""
        from core import finish as fin
        from core.history import (SetMaterialMapsCommand,
                                  SetMaterialRenderCommand)
        from views.material_render_dialog import MaterialRenderDialog
        mat = self._window.viewport.scene.materials.get(name)
        if mat is None:
            return False
        pic = (mat.texture or {}).get("path")
        guessed = fin.guess(name, pic and Path(pic).name, mat.opacity)
        dlg = MaterialRenderDialog(name, mat.finish, mat.render, guessed,
                                   self, color=mat.color, texture=mat.texture,
                                   opacity=mat.opacity, maps=mat.maps)
        # Freed once read, cancelled or not: a parented dialog kept its
        # previews (megabytes of pictures and maps) until the app closed.
        try:
            if not self._run_render_dialog(dlg):
                return False
            finish, render, maps = dlg.finish(), dlg.render(), dlg.maps()
            if (finish == mat.finish and render == (mat.render or None)
                    and maps == (mat.maps or None)):
                return False
            picture, plain = dlg.picture(), dlg.plain()
        finally:
            dlg.deleteLater()
        history = self._window.viewport.history
        if plain is not None or (picture is not None and not mat.texture):
            # A plain colour that got its first map, or lost the last.
            from dataclasses import replace
            new = replace(mat, color=plain, finish=finish, render=render,
                          maps=maps, texture=None if plain is not None
                          else {"path": picture, "sw": 1.0, "sh": 1.0})
            if not self._restamp(name, new):
                return False
            self._follow_edited(name)
        elif picture is not None:        # cut out, or whole again
            if not self._executed(SetMaterialMapsCommand(
                    name, picture, finish, render, maps)):
                return False
            self._follow_edited(name)
        elif not self._executed(SetMaterialRenderCommand(name, finish, render,
                                                         maps)):
            return False
        self.refresh_in_model()
        self._window.statusBar().showMessage(
            tr("Material for the render of '{name}' updated", name=name),
            3000)
        return True

    def _executed(self, command) -> bool:
        """Run *command* in the model's history; refused (a tool in the
        middle of a gesture, say), the status bar says why and False."""
        history = self._window.viewport.history
        if history.execute(command):
            return True
        reason = history.last_rejected or history.last_error
        if reason:
            self._window.statusBar().showMessage(reason, 4000)
        return False

    def _follow_edited(self, name: str, now: str | None = None) -> None:
        """The model's material *name* wears another picture now (under the
        name *now*, when it got another one): paint with it when it is the
        active one, and draw the model again."""
        mat = PaintTool.current_material
        if mat is not None and mat.name == name:
            new = self._window.viewport.scene.materials[now or name]
            PaintTool.current_material = new
            PaintTool.current_texture = dict(new.texture or {}) or None
            if new.color is not None:
                PaintTool.current_color = tuple(new.color)
            self._refresh_preview()
        self._window.viewport.notify_scene_changed()
        self._window.viewport.update()

    def _run_render_dialog(self, dlg) -> bool:
        """Show the dialog modally (tests replace this)."""
        return bool(dlg.exec())

    def _set_finish(self, name: str, finish) -> None:
        from core.finish import LABELS
        from core.history import SetMaterialFinishCommand
        self._window.viewport.history.execute(
            SetMaterialFinishCommand(name, finish))
        label = tr("Automatic") if finish is None else tr(LABELS[finish])
        self._window.statusBar().showMessage(
            tr("Finish of '{name}' for the render: {finish}", name=name,
               finish=label), 3000)

    def _plain_color(self, name: str):
        """The colour of a material that wears a picture only to lay its
        maps (core.material_maps); ``None`` for a real picture."""
        from core.material_maps import path_of, plain_color
        mat = self._window.viewport.scene.materials.get(name)
        if mat is None or not mat.texture or not mat.maps:
            return None
        if path_of(mat.maps, "opacity"):       # cut out: as it was before
            return plain_color(mat.maps["opacity"]["texture"].get("base"))
        return plain_color(mat.texture.get("path"))

    def _recolour_mapped(self, name: str, rgb) -> None:
        """Another colour for a plain one with maps."""
        from core.history import (CompoundCommand, RenameMaterialCommand,
                                  SetMaterialMapsCommand)
        from core.material_maps import recoloured
        scene = self._window.viewport.scene
        mat = scene.materials[name]
        picture, maps = recoloured(mat.maps, rgb)
        if picture is None:
            return
        command = SetMaterialMapsCommand(
            name, picture, mat.finish, mat.render, maps, tinted=False)
        new = self._recoloured_name(name, rgb)
        if new != name:
            # A library colour in another colour gets a name of its own, in
            # the same step: one Ctrl+Z gives back the colour AND the name.
            command = CompoundCommand(
                [command, RenameMaterialCommand(name, new)])
        if not self._executed(command):
            return
        self._follow_edited(name, new)
        if new != name:
            self._restamped(name, scene.materials[new])
        self.refresh_in_model()

    def _edit_named_color(self, name: str, current_rgb) -> None:
        """Slice (b) of the registry track: edit a named colour material
        and restamp every face wearing it, one undoable step."""
        from core.history import RestampMaterialCommand
        from core.materials import Material
        scene = self._window.viewport.scene
        existing = scene.materials.get(name)
        if existing is not None and existing.texture:
            chosen = get_color(QColor.fromRgbF(*current_rgb[:3]), self,
                               tr("Edit material: {name}", name=name))
            if chosen.isValid():
                self._recolour_mapped(name, (chosen.redF(), chosen.greenF(),
                                             chosen.blueF()))
            return
        base = (existing.color if existing and existing.color
                else tuple(current_rgb))
        chosen = get_color(
            _picker_color(base, existing.opacity if existing else None), self,
            tr("Edit material: {name}", name=name),
            options=QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if not chosen.isValid():
            return
        rgb = (chosen.redF(), chosen.greenF(), chosen.blueF())
        new_mat = Material(
            self._recoloured_name(name, rgb), color=rgb,
            opacity=_picked_opacity(chosen),
            finish=existing.finish if existing else None,
            render=existing.render if existing else None)
        self._restamp(name, new_mat)

    # ---- Rename / recolour in the model ----------------------------------
    def _recoloured_name(self, name: str, rgb) -> str:
        """The name a material keeps when it takes colour *rgb*: its own —
        unless it is a library colour, whose name is a reference a painter
        buys by («RAL 7035»). That one would be a lie in another colour, so
        the edit becomes a new material, «RAL 7035 … (modified)», and the
        library keeps its colour under its name."""
        ref = _ral_rgb(name)
        if ref is None or all(abs(a - b) < 0.002
                              for a, b in zip(ref, rgb[:3])):
            return name
        from core.materials import free_name
        return free_name("%s %s" % (name, tr("(modified)")),
                         self._window.viewport.scene.materials)

    def _restamp(self, old_name: str, new_mat) -> bool:
        """Put *new_mat* on every face and group wearing *old_name* — a new
        recipe, a new name, or both — in one undoable step. A name another
        material of the model already has is refused: that would merge
        two materials, not rename one."""
        from core.history import RestampMaterialCommand
        scene = self._window.viewport.scene
        if new_mat.name != old_name and new_mat.name in scene.materials:
            self._window.statusBar().showMessage(tr(
                "There is already a material called '{name}'",
                name=new_mat.name), 4000)
            return False
        if not self._executed(RestampMaterialCommand(old_name, new_mat)):
            return False
        self._restamped(old_name, new_mat)
        return True

    def _restamped(self, old_name: str, new_mat) -> None:
        """What follows a restamp of *old_name* as *new_mat*: the active
        material, the recent ones, the panel and the status bar."""
        from tools.paint import rename_recent
        self._window.viewport.notify_scene_changed()
        active = PaintTool.current_material
        if active is not None and active.name == old_name:
            PaintTool.current_material = new_mat
            PaintTool.current_opacity = _normal_opacity(new_mat.opacity)
            if new_mat.color is not None and not PaintTool.current_texture:
                PaintTool.current_color = tuple(new_mat.color)
        recent = rename_recent(PaintTool.recent, old_name,
                               new_mat.face_attrs())
        if recent != PaintTool.recent:
            PaintTool.recent = recent
            self.recent_materials_changed()
        self.refresh_in_model()
        self._refresh_preview()
        if new_mat.name != old_name:
            msg = tr("Material '{old}' is now '{name}' on every face that "
                     "wears it", old=old_name, name=new_mat.name)
        else:
            msg = tr("Material '{name}' updated on every face that wears it",
                     name=old_name)
        self._window.statusBar().showMessage(msg, 3000)

    def _renamed(self, old_name: str, new_name: str) -> bool:
        """Rename the model's material *old_name* to *new_name*."""
        from dataclasses import replace
        old = self._window.viewport.scene.materials.get(old_name)
        if old is None:
            return False
        return self._restamp(old_name, replace(old, name=new_name))

    def _ask_rename(self, name: str) -> None:
        """Right-click ▸ Rename… on a swatch of «In model»."""
        new, ok = QInputDialog.getText(
            self, tr("Rename material"), tr("New name:"), text=name)
        new = new.strip() if ok else ""
        if new and new != name:
            self._renamed(name, new)

    def _on_name_edited(self) -> None:
        """The name field of «Active:» was confirmed. In the model: rename
        it everywhere. Not yet in the model (a library swatch, a fresh
        colour): only what is painted from now on takes the new name."""
        new = self._name_edit.text().strip()
        if PaintTool.current_is_default:
            self._refresh_preview()
            return
        mat = PaintTool.current_material
        old = mat.name if mat is not None else ""
        if not new or new == old:
            self._refresh_preview()
            return
        scene = self._window.viewport.scene
        if mat is not None and old in scene.materials:
            if not self._renamed(old, new):
                self._refresh_preview()
            return
        from core.materials import Material
        if new in scene.materials:
            # The model's own material of that name: paint with it.
            PaintTool.current_material = scene.materials[new]
        elif PaintTool.current_texture:
            PaintTool.current_material = Material(
                new, texture=dict(PaintTool.current_texture),
                opacity=PaintTool.current_opacity)
        else:
            PaintTool.current_material = Material(
                new, color=tuple(PaintTool.current_color),
                opacity=PaintTool.current_opacity)
        self._refresh_preview()
        self._window.statusBar().showMessage(tr(
            "Active material named '{name}' — click faces to paint it",
            name=new), 3000)

    def _on_opacity_moved(self, value: int) -> None:
        self._opacity_label.setText(f"{value} %")
        if not self._opacity_slider.isSliderDown():
            self._on_opacity_set()           # the keyboard, the wheel

    def _on_opacity_set(self) -> None:
        """The Opacity slider of «Edit texture» was let go (#1326)."""
        if PaintTool.current_is_default:
            return
        value = _normal_opacity(self._opacity_slider.value() / 100.0)
        if value == _normal_opacity(PaintTool.current_opacity):
            return
        mat = PaintTool.current_material
        scene = self._window.viewport.scene
        if mat is not None and mat.name in scene.materials:
            from core.history import SetMaterialOpacityCommand
            if self._executed(SetMaterialOpacityCommand(mat.name, value)):
                self._restamped(mat.name, scene.materials[mat.name])
            return
        PaintTool.current_opacity = value
        if mat is not None:
            from dataclasses import replace
            PaintTool.current_material = replace(mat, opacity=value)
        self._refresh_preview()
        self._window.statusBar().showMessage(
            tr("Active material changed — click faces to paint it"), 3000)

    def _sync_opacity_slider(self) -> None:
        slider = self._opacity_slider
        if slider.isSliderDown():
            return
        slider.setEnabled(not PaintTool.current_is_default)
        value = _normal_opacity(PaintTool.current_opacity)
        pct = 100 if value is None else int(round(value * 100))
        slider.blockSignals(True)
        slider.setValue(pct)
        slider.blockSignals(False)
        self._opacity_label.setText(f"{slider.value()} %")

    def _on_pick_active_color(self) -> None:
        """The colour button of «Active:»."""
        if PaintTool.current_is_default or PaintTool.current_texture:
            return
        chosen = get_color(
            _picker_color(PaintTool.current_color,
                          PaintTool.current_opacity),
            self, tr("Colour"),
            options=QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if chosen.isValid():
            self._recolour_active(
                (chosen.redF(), chosen.greenF(), chosen.blueF()),
                opacity=_picked_opacity(chosen))
            self._refresh_preview()

    def _material_for(self, name, color=None, texture=None, opacity=None):
        """The Material identity for the active swatch: the registry's
        entry when the name already exists (keeps its full recipe), a fresh
        one otherwise — registered lazily by the paint command itself, so
        merely CLICKING a library swatch never pollutes the registry."""
        if not name:
            return None
        from core.materials import Material
        existing = self._window.viewport.scene.materials.get(name)
        return existing or Material(name, color=color, texture=texture,
                                    opacity=opacity)

    def _load_texture_fields(self) -> None:
        tex = PaintTool.current_texture
        mat = PaintTool.current_material
        vp = getattr(self._window, "viewport", None)
        reg = (vp.scene.materials.get(mat.name)
               if mat is not None and vp is not None else None)
        if (tex and not tex.get("tint") and reg is not None and reg.texture
                and reg.texture.get("tint")
                and reg.texture.get("path") == tex.get("path")):
            # A tinted swatch of «In model» hands over the image it shows,
            # not its colour: the fields read the colour off the material,
            # or an Apply to change the size would strip it everywhere.
            tex = {**reg.texture, **{k: tex[k] for k in ("sw", "sh", "rot")
                                     if k in tex}}
        if tex:
            self._sw_box.setValue(float(tex.get("sw", 1.0)))
            self._sh_box.setValue(float(tex.get("sh", 1.0)))
            self._rot_box.setValue(float(tex.get("rot", 0.0)))
            # The tint has to load too: otherwise opening the panel and
            # pressing Apply to nudge the tile size would silently strip a
            # colour the user set earlier.
            tint = tex.get("tint")
            self._tint = tuple(tint) if tint else None
            mode = int(tex.get("tint_mode", 0) or 0)
            self._tint_mode.setCurrentIndex(1 if mode == 1 else 0)
        else:
            self._sw_box.setValue(self._tile_size)
            self._sh_box.setValue(self._tile_size)
            self._rot_box.setValue(0.0)
            self._tint = None
        self._refresh_tint_swatch()

    def _refresh_image_row(self, reg) -> None:
        """The «Image» row shows the picture of a textured material of the
        model (untinted, the file the user chose), or hides."""
        row = getattr(self, "_image_row", None)
        if row is None:
            return
        tex = reg.texture if reg is not None else None
        if not tex:
            row.setVisible(False)
            return
        source = tex.get("base") or tex.get("path") or ""
        pm = _texture_pixmap(source, size=24) if source else None
        self._image_thumb.setPixmap(pm.scaled(
            24, 18, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            if pm is not None else QPixmap())
        # An image unpacked from an .igz carries its content hash in front
        # («1f51…-brick.png»): the user knows it by the file's own name.
        import re
        self._image_name.setText(
            re.sub(r"^[0-9a-f]{16}-", "", Path(source).name))
        self._image_name.setToolTip(source)
        row.setVisible(True)

    def _on_change_active_image(self) -> None:
        mat = PaintTool.current_material
        if mat is not None:
            self._change_image(mat.name)

    def _change_image(self, name: str) -> bool:
        """Change the image of the model's textured material *name*, keeping
        its name, on everything that wears it — one undo step (#1771)."""
        from core.history import ReplaceMaterialImageCommand
        from core.texture import is_image_file
        from tools.paint import rename_recent
        scene = self._window.viewport.scene
        reg = scene.materials.get(name)
        if reg is None or not reg.texture:
            return False
        # Under an opacity map the face wears a cut-out copy in the cache;
        # the folder to start in is the one of the image it was cut from.
        cut_from = (((reg.maps or {}).get("opacity") or {})
                    .get("texture") or {}).get("base")
        source = (cut_from or reg.texture.get("base")
                  or reg.texture.get("path") or "")
        start = (str(Path(source).parent) if source and Path(source).parent
                 .is_dir() else str(_TEX_DIR))
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Change image: {name}", name=name), start,
            tr("Images (*.png *.jpg *.jpeg *.bmp);;All (*)"))
        if not path_str:
            return False
        if not is_image_file(path_str):
            self._window.statusBar().showMessage(tr(
                "{file} is not an image", file=Path(path_str).name), 4000)
            return False
        history = self._window.viewport.history
        if not history.execute(ReplaceMaterialImageCommand(name, path_str)):
            reason = history.last_rejected or history.last_error
            if reason:
                self._window.statusBar().showMessage(reason, 4000)
            return False
        new = scene.materials.get(name) or reg
        active = PaintTool.current_material
        if active is not None and active.name == name:
            PaintTool.current_material = new
            PaintTool.current_texture = dict(new.texture or {}) or None
        recent = rename_recent(PaintTool.recent, name, new.face_attrs())
        if recent != PaintTool.recent:
            PaintTool.recent = recent
            self.recent_materials_changed()
        self._window.viewport.notify_scene_changed()
        self._window.viewport.update()
        self.refresh_in_model()
        self._load_texture_fields()
        self._refresh_preview()
        self._window.statusBar().showMessage(
            tr("Material '{name}' updated on every face that wears it",
               name=name), 3000)
        return True

    def _refresh_tint_swatch(self) -> None:
        """The colour button wears the tint (or reads "—" when there is
        none), so the panel says at a glance whether this texture carries
        one."""
        if getattr(self, "_tint_btn", None) is None:
            return
        if self._tint is None:
            self._tint_btn.setText("—")
            self._tint_btn.setStyleSheet("")
            self._tint_clear.setEnabled(False)
            self._tint_mode.setEnabled(False)
            return
        r, g, b = (int(round(c * 255)) for c in self._tint[:3])
        self._tint_btn.setText("")
        self._tint_btn.setStyleSheet(
            f"background: rgb({r},{g},{b}); border: 1px solid #555;")
        self._tint_clear.setEnabled(True)
        self._tint_mode.setEnabled(True)

    def _on_pick_tint(self) -> None:
        base = self._tint or (0.7, 0.7, 0.7)
        colour_only = not PaintTool.current_texture
        if colour_only and self._tint is None and \
                not PaintTool.current_is_default:
            base = PaintTool.current_color
        if colour_only:
            chosen = get_color(
                _picker_color(base, PaintTool.current_opacity), self,
                tr("Colour"),
                options=QColorDialog.ColorDialogOption.ShowAlphaChannel)
        else:
            chosen = get_color(QColor.fromRgbF(*base[:3]), self,
                               tr("Tint the texture"))
        if not chosen.isValid():
            return
        rgb = (chosen.redF(), chosen.greenF(), chosen.blueF())
        if colour_only and self._recolour_active(
                rgb, opacity=_picked_opacity(chosen)):
            # A plain colour changes at once: nothing to tint, no Apply.
            self._refresh_preview()
            return
        self._tint = rgb
        if not self._tint_mode.isEnabled():
            self._tint_mode.setEnabled(True)
        self._refresh_tint_swatch()

    def _on_clear_tint(self) -> None:
        self._tint = None
        self._refresh_tint_swatch()

    def _retinted(self, tex: dict) -> dict:
        """*tex* with the panel's colour applied (or removed).

        Always re-tints from the entry's untinted ``base``, never from the
        last result, so sliding through colours cannot degrade the image."""
        from core.texture import tinted_texture, untinted_texture
        if self._tint is None:
            return untinted_texture(tex)
        mode = self._tint_mode.currentData()
        return tinted_texture(tex, self._tint,
                              int(mode if mode is not None else 0))

    def _on_apply_texture_edit(self) -> None:
        """Push the W/H/Rot fields onto the active texture and onto any
        selected textured faces (one undoable step)."""
        # Tinting bakes the colour into the image: one colourize per image
        # (#1840), still seconds on a 4096 px picture — say it is working.
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._apply_texture_edit()
        finally:
            QApplication.restoreOverrideCursor()

    def _apply_texture_edit(self) -> None:
        from core.history import SetFaceTextureCommand
        sw = self._sw_box.value()
        sh = self._sh_box.value()
        rot = self._rot_box.value() % 360.0
        scene = self._window.viewport.scene
        targets = [f for f in scene.selection
                   if isinstance(f, Face) and f.attrs.get("texture")]
        if self._edit_model_material(sw, sh, rot, targets):
            return
        if PaintTool.current_texture:
            PaintTool.current_texture = self._retinted({
                **PaintTool.current_texture, "sw": sw, "sh": sh, "rot": rot})
        if targets:
            # Each face keeps its own image; size/rotation and the tint change.
            from core.history import CompoundCommand
            cmds = []
            for f in targets:
                tex = self._retinted({**f.attrs["texture"], "sw": sw,
                                      "sh": sh, "rot": rot})
                cmds.append(SetFaceTextureCommand([f], tex))
            cmd = cmds[0] if len(cmds) == 1 else CompoundCommand(cmds)
            self._window.viewport.history.execute(cmd)
            self._window.viewport.update()
            self._window.statusBar().showMessage(
                tr("Texture updated on {n} faces", n=len(targets)), 2500)
        elif not PaintTool.current_texture:
            # A plain colour is active: the Color row changes IT — the
            # place everyone looks for (Marco, testing 0.5.7, tinted a
            # colour material here and nothing happened: tinting needs a
            # texture, and the right-click edit was out of sight).
            if not self._recolour_active(self._tint):
                self._window.statusBar().showMessage(
                    tr("Pick a texture (or select textured faces) first"),
                    2500)
        self._refresh_preview()

    def _edit_model_material(self, sw, sh, rot, selected=()) -> bool:
        """Apply on a textured material of the model: the material itself
        changes, on every face and object that wears it, one undo step —
        not only the faces selected, which left one name in two looks
        (#1308). The tile size and turn reach those faces only when they
        were changed here; otherwise each face keeps its own (a texture
        placed by hand stays where it was). Selected textured faces of
        other materials take the fields, as before, in the same step.
        False when the active texture is no model material: then Apply
        works on the selection alone."""
        mat = PaintTool.current_material
        scene = self._window.viewport.scene
        reg = scene.materials.get(mat.name) if mat is not None else None
        if not PaintTool.current_texture or reg is None or not reg.texture:
            return False
        from core.history import (CompoundCommand,
                                  EditTexturedMaterialCommand,
                                  SetFaceTextureCommand)
        old = reg.texture
        was = (float(old.get("sw", 1.0)), float(old.get("sh", 1.0)),
               float(old.get("rot", 0.0)) % 360.0)
        size = (sw, sh, rot)
        if all(abs(a - b) < 1e-9 for a, b in zip(size, was)):
            size = None
        mode = self._tint_mode.currentData()
        cmds = [EditTexturedMaterialCommand(
            reg.name, self._tint, int(mode if mode is not None else 0),
            size)]
        for f in selected:
            if f.attrs.get("mat") != reg.name:
                cmds.append(SetFaceTextureCommand([f], self._retinted({
                    **f.attrs["texture"], "sw": sw, "sh": sh, "rot": rot})))
        self._window.viewport.history.execute(
            cmds[0] if len(cmds) == 1 else CompoundCommand(cmds))
        new = scene.materials.get(reg.name) or reg
        PaintTool.current_material = new
        PaintTool.current_texture = dict(new.texture or {}) or None
        self._window.viewport.notify_scene_changed()
        self._window.viewport.update()
        self.refresh_in_model()
        self._refresh_preview()
        self._window.statusBar().showMessage(
            tr("Material '{name}' updated on every face that wears it",
               name=reg.name), 3000)
        return True

    def _recolour_active(self, rgb, opacity=_KEEP_OPACITY) -> bool:
        """Give the active plain colour ``rgb``: a named material is edited
        and restamped on every face and group that wears it (one undo
        step); an anonymous colour becomes the colour to paint next.
        ``opacity`` changes its translucency when supplied; omitted keeps
        the current value. False when there is no colour to change."""
        if rgb is None or PaintTool.current_is_default:
            return False
        rgb = tuple(float(c) for c in rgb[:3])
        mat = PaintTool.current_material
        scene = self._window.viewport.scene
        if mat is not None and mat.name in scene.materials:
            from core.materials import Material
            old = scene.materials[mat.name]
            new_opacity = (old.opacity if opacity is _KEEP_OPACITY
                           else _normal_opacity(opacity))
            new_mat = Material(self._recoloured_name(mat.name, rgb),
                               color=rgb, opacity=new_opacity,
                               finish=old.finish, render=old.render)
            if self._restamp(mat.name, new_mat):
                PaintTool.current_material = new_mat
                PaintTool.current_color = rgb
            return True
        PaintTool.current_color = rgb
        if opacity is not _KEEP_OPACITY:
            PaintTool.current_opacity = _normal_opacity(opacity)
        if mat is not None:
            from core.materials import Material
            PaintTool.current_material = Material(
                self._recoloured_name(mat.name, rgb), color=rgb,
                opacity=PaintTool.current_opacity, finish=mat.finish,
                render=mat.render)
        self._window.statusBar().showMessage(
            tr("Active colour changed — click faces to paint it"), 3000)
        return True

    def _apply_texture(self, path: str, size: float | None = None,
                       sw: float | None = None,
                       sh: float | None = None,
                       name: str | None = None,
                       opacity: float | None = None) -> None:
        w = sw if sw is not None else (size or self._tile_size)
        h = sh if sh is not None else (size or self._tile_size)
        PaintTool.current_is_default = False
        PaintTool.current_texture = {"path": path, "sw": w, "sh": h,
                                     "rot": 0.0}
        PaintTool.current_opacity = opacity
        PaintTool.current_material = self._material_for(
            name, texture=dict(PaintTool.current_texture), opacity=opacity)
        self._window._activate_tool("paint")
        self._load_texture_fields()
        self._refresh_preview()

    def _add_color(self) -> None:
        r, g, b = PaintTool.current_color
        chosen = get_color(
            _picker_color((r, g, b), PaintTool.current_opacity), self,
            tr("Color"),
            options=QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if chosen.isValid():
            # Optional identity: a named colour becomes a registry material
            # (registered on first paint) and shows in per-material takeoffs.
            name, ok = _prompts.get_text(
                self, tr("Color"), tr("Material name (optional):"))
            self._apply_color(
                (chosen.redF(), chosen.greenF(), chosen.blueF()),
                name=name.strip() if ok and name.strip() else None,
                opacity=_picked_opacity(chosen))

    def _add_texture(self) -> None:
        path_str, _ = file_dialogs.getOpenFileName(
            self, tr("Choose texture"), str(_TEX_DIR),
            tr("Images (*.png *.jpg *.jpeg *.bmp);;All (*)"))
        if not path_str:
            return
        size, ok = QInputDialog.getDouble(
            self, tr("Texture size"), tr("Real tile size (meters):"),
            self._tile_size, 0.001, 1000.0, 3)
        if not ok:
            return
        self._tile_size = size
        # A texture picked from disk is a material named after its file.
        self._apply_texture(path_str, size, name=Path(path_str).stem)

    # ---- Recent ----------------------------------------------------------
    def recent_materials_changed(self) -> None:
        """The Paint tool painted with a material: keep it and show it."""
        save_recent_materials(PaintTool.recent)
        self._refresh_recent()
        self._sync_image_row()

    def _refresh_recent(self) -> None:
        while self._recent_grid.count():
            w = self._recent_grid.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for entry in PaintTool.recent:
            tex = entry.get("texture")
            pm = (_texture_pixmap(tex["path"], opacity=entry.get("opacity"))
                  if tex
                  else _color_pixmap(
                      tuple(entry.get("color") or (1, 1, 1)),
                      opacity=entry.get("opacity")))
            if pm is None:
                continue
            label = entry.get("mat") or (
                Path(tex["path"]).stem if tex else tr("Color"))
            b = _swatch_button(pm, label)
            b.clicked.connect(lambda _=False, e=entry: self._apply_recent(e))
            self._recent_grid.addWidget(b)
        shown = self._recent_grid.count() > 0
        self._recent_heading.setVisible(shown)

    def _apply_recent(self, entry: dict) -> None:
        """Make a recent material the active paint, exactly as it was
        painted: image with its size, turn and tint, or the colour; its
        translucency and its name."""
        tex = entry.get("texture")
        PaintTool.current_is_default = False
        PaintTool.current_texture_plane = None
        if tex:
            PaintTool.current_texture = dict(tex)
        else:
            PaintTool.current_texture = None
            PaintTool.current_color = tuple(entry.get("color") or (1, 1, 1))
        PaintTool.current_opacity = entry.get("opacity")
        PaintTool.current_material = self._material_for(
            entry.get("mat"),
            color=None if tex else PaintTool.current_color,
            texture=dict(tex) if tex else None,
            opacity=entry.get("opacity"))
        mat = PaintTool.current_material
        if (mat is not None and entry.get("finish") and not mat.finish
                and mat.name not in self._window.viewport.scene.materials):
            # A material from an .igmat file not painted yet (#1427).
            mat.finish = entry["finish"]
        if (mat is not None and entry.get("render") and not mat.render
                and mat.name not in self._window.viewport.scene.materials):
            from core.finish import clean
            mat.render = clean(entry["render"])
        if (mat is not None and entry.get("maps") and not mat.maps
                and mat.name not in self._window.viewport.scene.materials):
            from core.material_maps import clean as clean_maps
            mat.maps = clean_maps(entry["maps"])
        self._window._activate_tool("paint")
        self._load_texture_fields()
        self._refresh_preview()

    def sync_from_paint(self) -> None:
        """Mirror what the Paint tool holds NOW — called after the
        eyedropper sampled a face, so the «Activo» swatch and the size
        fields say what the next click will paint (issue #47)."""
        if PaintTool.current_texture is not None:
            self._load_texture_fields()
        self._refresh_preview()

    def _apply_default(self) -> None:
        """The «Default» material: paint with it to take a side's
        material off (@pacaeiro, #47)."""
        PaintTool.current_is_default = True
        PaintTool.current_texture = None
        PaintTool.current_texture_plane = None
        PaintTool.current_opacity = None
        PaintTool.current_material = None
        self._window._activate_tool("paint")
        self._refresh_preview()

    def _refresh_name_bar(self) -> None:
        """The name field and colour button say what «Active:» holds."""
        if getattr(self, "_name_edit", None) is None:
            return
        default = PaintTool.current_is_default
        mat = PaintTool.current_material
        self._name_edit.blockSignals(True)
        self._name_edit.setText("" if default or mat is None else mat.name)
        self._name_edit.blockSignals(False)
        self._name_edit.setEnabled(not default)
        plain = not default and not PaintTool.current_texture
        self._color_btn.setVisible(plain)
        if plain:
            size = max(8, self._color_btn.width() - 6)
            pm = _color_pixmap(PaintTool.current_color, size,
                               PaintTool.current_opacity)
            self._color_btn.setIcon(QIcon(pm))
            self._color_btn.setIconSize(pm.size())
            self._color_btn.setStyleSheet(
                "QPushButton { padding:0; border:1px solid #555; }")

    def _sync_image_row(self) -> None:
        """«Image» follows the active material: shown once it is a textured
        material of the model — after its first paint too."""
        mat = PaintTool.current_material
        vp = getattr(self._window, "viewport", None)
        self._refresh_image_row(
            vp.scene.materials.get(mat.name)
            if (mat is not None and vp is not None
                and not PaintTool.current_is_default
                and PaintTool.current_texture is not None) else None)

    def _refresh_preview(self) -> None:
        self._sync_opacity_slider()
        self._refresh_name_bar()
        self._sync_image_row()
        self._mark_active()
        if PaintTool.current_is_default:
            self._preview.setPixmap(_default_pixmap())
            self._preview.setToolTip(tr("Default material (no material)"))
            return
        self._preview.setToolTip("")
        if PaintTool.current_texture is not None:
            pm = _texture_pixmap(PaintTool.current_texture["path"],
                                 opacity=PaintTool.current_opacity)
            if pm is not None:
                self._preview.setPixmap(pm)
                return
        self._preview.setPixmap(_color_pixmap(
            PaintTool.current_color, opacity=PaintTool.current_opacity))


_RECENT_KEY = "paint/recent_materials"


def load_recent_materials() -> list[dict]:
    """The «Recent» materials saved by the last session. An image that is
    gone from disk (an import's temporary folder) is dropped."""
    import json
    raw = QSettings().value(_RECENT_KEY) or ""
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else []
    except ValueError:
        return []
    out = []
    for e in data if isinstance(data, list) else []:
        if not isinstance(e, dict) or not (e.get("texture") or e.get("color")):
            continue
        tex = e.get("texture")
        if tex and not (isinstance(tex, dict) and tex.get("path")
                        and Path(tex["path"]).exists()):
            continue
        out.append(e)
    return out[:RECENT_MAX]


def save_recent_materials(entries: list[dict]) -> None:
    import json
    try:
        QSettings().setValue(_RECENT_KEY, json.dumps(entries[:RECENT_MAX]))
    except (TypeError, ValueError):
        pass                       # a value JSON cannot hold: keep the old


def _dialog_parent(panel) -> QWidget:
    """Where a dialog opened from a toolbar-dropdown panel must hang: the
    main window, with the dropdown closed first. Parented to the panel, the
    modal dialog's transient parent is the menu POPUP — Wayland never maps
    it, and exec() waits forever for a window no one sees («Añadir
    localización se queda cargando», Marco on the 0.5.1 Flatpak)."""
    w = panel.parentWidget()
    while w is not None:
        if isinstance(w, QMenu):
            w.close()
            break
        w = w.parentWidget()
    return panel._window


class DimensionStylePanel(QWidget):
    """Live editor for ``scene.dimension_style``."""

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        grid = QGridLayout(self)
        grid.setContentsMargins(8, 6, 8, 8)
        style = self._style()

        grid.addWidget(QLabel(tr("Decimals:")), 0, 0)
        self._decimals = QSpinBox()
        self._decimals.setRange(0, 4)
        self._decimals.setValue(int(style.get("decimals", 2)))
        self._decimals.valueChanged.connect(self._apply)
        grid.addWidget(self._decimals, 0, 1)

        grid.addWidget(QLabel(tr("Unit:")), 1, 0)
        self._units = QComboBox()
        from core.units import UNIT_CHOICES
        self._units.addItems(list(UNIT_CHOICES))
        self._units.setCurrentText(style.get("units", "m"))
        self._units.currentTextChanged.connect(self._apply)
        grid.addWidget(self._units, 1, 1)

        # «1.30» instead of «1.30 m»: many drawings state the unit once, in
        # the title block or a note (#374).
        self._show_unit = QCheckBox(tr("Show unit"))
        self._show_unit.setChecked(bool(style.get("show_unit", True)))
        self._show_unit.toggled.connect(self._apply)
        grid.addWidget(self._show_unit, 2, 1)

        grid.addWidget(QLabel(tr("Font:")), 3, 0)
        self._font = QSpinBox()
        self._font.setRange(6, 28)
        self._font.setValue(int(style.get("font_size", 9)))
        self._font.valueChanged.connect(self._apply)
        grid.addWidget(self._font, 3, 1)

        grid.addWidget(QLabel(tr("Color:")), 4, 0)
        self._color_btn = QPushButton()
        self._color_btn.clicked.connect(self._pick_color)
        grid.addWidget(self._color_btn, 4, 1)
        self._refresh_color_btn()

        # The drafting standard (``dimension_style["norma"]``) stays in the
        # document, but ISO is the only one offered for now: the
        # German/Japanese switch is off the panel until a future release
        # (Marco, 2026-09-20: «hagamos las ISO por ahora, la alemana o
        # japonesa quítalo»).

        # What closes the dimension line — a document-wide choice, like
        # the units (a user of DriveMeca's video, 2026-09-20: «los
        # extremos no tiene para cambiarla»).
        grid.addWidget(QLabel(tr("Ends:")), 5, 0)
        self._ends = QComboBox()
        for label, key in ((tr("Arrows"), "arrow"),
                           (tr("Oblique ticks"), "tick"),
                           (tr("None"), "none")):
            self._ends.addItem(label, key)
        i = self._ends.findData(str(style.get("ends", "arrow") or "arrow"))
        self._ends.setCurrentIndex(max(i, 0))
        self._ends.currentIndexChanged.connect(self._apply)
        grid.addWidget(self._ends, 5, 1)

        # AutoCAD's DIMDLI: how far apart the rows of a baseline run sit.
        grid.addWidget(QLabel(tr("Baseline step:")), 6, 0)
        self._base_step = QDoubleSpinBox()
        self._base_step.setRange(1.0, 60.0)
        self._base_step.setSingleStep(0.5)
        self._base_step.setDecimals(1)
        self._base_step.setSuffix(" mm")
        self._base_step.setValue(float(style.get("base_step_mm", 8.0)))
        self._base_step.setToolTip(tr(
            "How far apart the rows of a baseline dimension run sit on "
            "paper. It travels with the document."))
        self._base_step.valueChanged.connect(self._apply)
        grid.addWidget(self._base_step, 6, 1)

    def _style(self) -> dict:
        return self._window.viewport.scene.dimension_style

    def _apply(self) -> None:
        style = self._style()
        style["decimals"] = self._decimals.value()
        style["units"] = self._units.currentText()
        style["show_unit"] = self._show_unit.isChecked()
        style["font_size"] = self._font.value()
        style["ends"] = self._ends.currentData() or "arrow"
        style["base_step_mm"] = float(self._base_step.value())
        self._window.viewport.scene.version += 1
        self._window.viewport.update()

    def _pick_color(self) -> None:
        c = self._style().get("color", [45, 55, 75])
        chosen = get_color(QColor(c[0], c[1], c[2]), _dialog_parent(self),
                                       tr("Dimension color"))
        if chosen.isValid():
            self._style()["color"] = [chosen.red(), chosen.green(), chosen.blue()]
            self._refresh_color_btn()
            self._apply()

    def _refresh_color_btn(self) -> None:
        c = self._style().get("color", [45, 55, 75])
        self._color_btn.setStyleSheet(
            f"background: rgb({c[0]},{c[1]},{c[2]}); min-height: 18px;")


class StylesPanel(QWidget):
    """Live editor for ``scene.display_style`` — the Styles panel.

    Select browses the built-in and saved collections; Edit groups the
    existing controls by category. Mix reserves a place for future work.
    Edits change the ACTIVE style live — there is nothing to "apply".
    «Save style…» snapshots the current look under a name into the user
    library (QSettings), where
    ``style_by_name`` — and with it the composer's per-frame style combo —
    resolves it like any preset. Edits are not undoable, same as the
    dimension-style panel: they change how the model draws, not what it is.
    """

    #: (mode key, translatable label) — labels, not the builtin style names:
    #: "Shaded" the style is a preset bundle, "Shaded" the mode is one field.
    _MODES = (("textures", "Textures"), ("shaded", "Shaded"),
              ("hidden_line", "Hidden line"), ("monochrome", "Monochrome"),
              ("wireframe", "Wireframe"))

    #: (core.style.SECTION_FILL_PATTERNS key, label) — the Browser's names.
    _FILL_PATTERNS = (("solid", "Solid"), ("hatch", "Hatched 45°"),
                      ("cross", "Cross-hatched"),
                      ("layers", "Layers' hatches"))

    _CATEGORIES = (("Edge settings", "line"),
                   ("Face settings", "view_iso"),
                   ("Background settings", "comp_terreno"),
                   ("Watermark settings", "image"),
                   ("Modeling settings", "section"))

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        self._updating = False
        self._library_key = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        self._preview = QLabel()
        self._preview.setFixedSize(76, 66)
        self._preview.setToolTip(tr("Current style"))
        header.addWidget(self._preview)
        identity = QVBoxLayout()
        identity.setSpacing(4)
        self._combo = QComboBox()
        self._combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._combo.setToolTip(tr("Current style"))
        self._combo.activated.connect(self._on_pick)
        identity.addWidget(self._combo)
        self._style_hint = QLabel()
        self._style_hint.setWordWrap(True)
        theme_style(self._style_hint, "color:{muted}; font-size:11px;")
        identity.addWidget(self._style_hint)
        header.addLayout(identity, 1)
        layout.addLayout(header)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_library(), tr("Select"))
        self._tabs.addTab(self._build_editor(), tr("Edit"))
        self._tabs.addTab(self._build_mix(), tr("Mix"))
        layout.addWidget(self._tabs, 1)

        row = QHBoxLayout()
        save_btn = QPushButton(tr("Save style…"))
        save_btn.setAutoDefault(False)
        save_btn.clicked.connect(self._on_save)
        row.addWidget(save_btn, 1)
        self._del_btn = QPushButton(tr("Delete"))
        self._del_btn.setAutoDefault(False)
        self._del_btn.setToolTip(tr("Delete the current style from My styles"))
        self._del_btn.clicked.connect(self._on_delete)
        row.addWidget(self._del_btn)
        layout.addLayout(row)

        self.refresh()

    def _build_library(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 10, 8, 8)
        nav = QHBoxLayout()
        self._home = QToolButton()
        self._home.setIcon(self.style().standardIcon(QStyle.SP_DirHomeIcon))
        self._home.setToolTip(tr("Style collections"))
        self._home.setAccessibleName(tr("Style collections"))
        self._home.clicked.connect(self._go_home)
        nav.addWidget(self._home)
        self._collection = QComboBox()
        self._collection.addItem(tr("Style collections"), "")
        self._collection.addItem(tr("Built-in styles"), "builtin")
        self._collection.addItem(tr("My styles"), "user")
        # Open on the built-in styles: their thumbnails are what most people
        # come here for. Home still lists both collections.
        self._collection.setCurrentIndex(self._collection.findData("builtin"))
        self._collection.currentIndexChanged.connect(self._refresh_library)
        nav.addWidget(self._collection, 1)
        layout.addLayout(nav)

        self._library = QListWidget()
        self._library.setViewMode(QListWidget.IconMode)
        self._library.setResizeMode(QListWidget.Adjust)
        self._library.setMovement(QListWidget.Static)
        self._library.setIconSize(QSize(80, 64))
        self._library.setGridSize(QSize(108, 100))
        self._library.setWordWrap(True)
        self._library.setSpacing(4)
        self._library.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._library.setAccessibleName(tr("Styles"))
        self._library.itemClicked.connect(self._open_library_item)
        self._library.itemActivated.connect(self._open_library_item)
        layout.addWidget(self._library, 1)
        self._library_hint = QLabel()
        self._library_hint.setWordWrap(True)
        theme_style(self._library_hint, "color:{muted}; font-size:11px;")
        layout.addWidget(self._library_hint)
        return page

    def _build_editor(self) -> QWidget:
        from views.icons import tool_icon

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 10, 8, 8)
        tools = QHBoxLayout()
        tools.setSpacing(4)
        self._edit_buttons = []
        self._edit_group = QButtonGroup(self)
        self._edit_group.setExclusive(True)
        for index, (title, key) in enumerate(self._CATEGORIES):
            button = QToolButton()
            button.setIcon(tool_icon(key))
            button.setProperty("icon_key", key)
            button.setIconSize(QSize(24, 24))
            button.setFixedSize(36, 34)
            button.setCheckable(True)
            button.setToolTip(tr(title))
            button.setAccessibleName(tr(title))
            self._edit_group.addButton(button, index)
            self._edit_buttons.append(button)
            tools.addWidget(button)
        tools.addStretch(1)
        layout.addLayout(tools)
        self._category_title = QLabel()
        theme_style(self._category_title, "font-weight:bold;")
        layout.addWidget(self._category_title)

        self._edit_stack = QStackedWidget()
        grids = []
        for _title, _key in self._CATEGORIES:
            content = QWidget()
            grid = QGridLayout(content)
            # Room on the right keeps the scroll bar off the swatches and
            # fields, as on the Preferences pages.
            grid.setContentsMargins(2, 4, 12, 8)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(10)
            grid.setColumnStretch(1, 1)
            grids.append(grid)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidgetResizable(True)
            # Only up and down, like every scrolling page of the app: the
            # controls shrink with the window instead (see _panorama_btn).
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(content)
            # The page's own colour, not a darker box inside the tab.
            scroll.viewport().setAutoFillBackground(False)
            content.setAutoFillBackground(False)
            self._edit_stack.addWidget(scroll)
        layout.addWidget(self._edit_stack, 1)
        edges, faces, background, watermark, modeling = grids

        faces.addWidget(QLabel(tr("Face mode:")), 0, 0)
        self._mode = QComboBox()
        for key, label in self._MODES:
            self._mode.addItem(tr(label), key)
        self._mode.currentIndexChanged.connect(self._apply_edits)
        # Keep one mode model for menus/tests; the visible controls are icons.
        self._mode.setParent(faces.parentWidget())
        self._mode.hide()
        face_modes = QHBoxLayout()
        face_modes.setSpacing(3)
        self._face_modes = QButtonGroup(self)
        from views.icons import tool_icon
        for index, (key, label) in enumerate(self._MODES):
            button = QToolButton()
            button.setCheckable(True)
            button.setIcon(tool_icon("face_" + key))
            button.setProperty("icon_key", "face_" + key)
            button.setToolTip(tr(label))
            button.setAccessibleName(tr(label))
            button.setFixedSize(28, 28)
            button.setIconSize(QSize(22, 22))
            self._face_modes.addButton(button, index)
            face_modes.addWidget(button)
        face_modes.addSpacing(8)
        self._xray = QToolButton()
        self._xray.setCheckable(True)
        self._xray.setIcon(tool_icon("face_xray"))
        self._xray.setProperty("icon_key", "face_xray")
        self._xray.setToolTip(tr("Keep the current face style transparent and snap through faces."))
        self._xray.setAccessibleName(tr("X-ray"))
        self._xray.setFixedSize(28, 28)
        self._xray.setIconSize(QSize(22, 22))
        self._xray.toggled.connect(self._apply_edits)
        face_modes.addWidget(self._xray)
        face_modes.addStretch(1)
        self._face_modes.idClicked.connect(self._mode.setCurrentIndex)
        faces.addLayout(face_modes, 0, 1)

        self._edges = QCheckBox(tr("Edges"))
        self._edges.toggled.connect(self._apply_edits)
        edges.addWidget(self._edges, 0, 0, 1, 2)
        self._profiles = QCheckBox(tr("Profiles"))
        self._profiles.toggled.connect(self._apply_edits)
        edges.addWidget(self._profiles, 2, 0)
        self._profile_width = self._edge_pixels(self._profiles, "profile_width", (1, 20))
        profile_row = QHBoxLayout()
        profile_row.setSpacing(3)
        profile_row.addWidget(self._profile_width)
        self._profile_caps = self._edge_shapes(profile_row, (
            ("butt", "cap_butt", "Square, flush"),
            ("round", "cap_round", "Round, flush"),
            ("square", "cap_square", "Square, overhang: half the width minus 2 px (minimum 0)"),
            ("round_extended", "cap_round_extended", "Round, extended by half the width")))
        edges.addLayout(profile_row, 2, 1)
        self._back_edges = QCheckBox(tr("Back edges"))
        self._back_edges.setToolTip(tr(
            "Draw the edges hidden behind faces as dashed lines."))
        self._back_edges.toggled.connect(self._apply_edits)
        edges.addWidget(self._back_edges, 1, 0, 1, 2)

        self._depth_cue = QCheckBox(tr("Depth cue"))
        self._depth_cue.setToolTip(tr(
            "Set the foreground width in pixels. Distant edges become thinner."))
        self._depth_cue.toggled.connect(self._apply_edits)
        edges.addWidget(self._depth_cue, 3, 0)
        self._depth_cue_width = self._edge_pixels(
            self._depth_cue, "depth_cue_width", (1, 20))
        edges.addWidget(self._depth_cue_width, 3, 1, alignment=Qt.AlignLeft)

        self._extensions = QCheckBox(tr("Edge extensions"))
        self._extensions.setToolTip(tr(
            "Positive values extend edges; negative values shorten them. Geometry stays unchanged."))
        self._extensions.toggled.connect(self._apply_edits)
        edges.addWidget(self._extensions, 4, 0)
        self._extension_length = self._edge_pixels(
            self._extensions, "extension_length", (-50, 50))
        edges.addWidget(self._extension_length, 4, 1, alignment=Qt.AlignLeft)

        self._endpoints = QCheckBox(tr("Endpoints"))
        self._endpoints.setToolTip(tr("Emphasize edge ends with a stroke or a marker."))
        self._endpoints.toggled.connect(self._apply_edits)
        edges.addWidget(self._endpoints, 5, 0)
        self._endpoint_length = self._edge_pixels(
            self._endpoints, "endpoint_length", (1, 50))
        endpoint_row = QHBoxLayout()
        endpoint_row.setSpacing(3)
        self._endpoint_size = self._edge_pixels(self._endpoints, "endpoint_size", (1, 50))
        self._endpoint_size.setToolTip(tr("Marker size in screen pixels, independent of zoom."))
        self._endpoint_values = QStackedWidget()
        self._endpoint_values.addWidget(self._endpoint_length)
        self._endpoint_values.addWidget(self._endpoint_size)
        endpoint_row.addWidget(self._endpoint_values)
        self._endpoint_types = self._edge_shapes(endpoint_row, (
            ("default", "endpoint_default", "Default stroke"),
            ("round", "endpoint_round", "Round dot"),
            ("square", "endpoint_square", "Square dot"),
            ("triangle", "endpoint_triangle", "Triangle")))
        edges.addLayout(endpoint_row, 5, 1)

        # Hand-drawn edges: an architect's freehand sketch (each edge bows a
        # little and runs past its ends) or a technical drawing inked by
        # hand; the last button goes over the sketch's edges twice.
        self._hand_drawn = QCheckBox(tr("Hand-drawn"))
        self._hand_drawn.setToolTip(tr(
            "Draw the edges as a freehand sketch. Geometry stays unchanged."))
        self._hand_drawn.toggled.connect(self._apply_edits)
        edges.addWidget(self._hand_drawn, 6, 0)
        self._hand_amount = self._edge_pixels(self._hand_drawn, "hand_amount", (1, 10))
        self._hand_amount.setToolTip(tr(
            "How far a stroke strays from its edge, in screen pixels."))
        hand_row = QHBoxLayout()
        hand_row.setSpacing(3)
        hand_row.addWidget(self._hand_amount)
        self._hand_styles = self._edge_shapes(hand_row, (
            ("sketch", "hand_sketch",
             "Sketch: loose strokes that bow and run past the corners"),
            ("technical", "hand_technical",
             "Technical: straight inked lines with a hand-drawn finish"),
            ("loose", "hand_loose",
             "Loose: quick strokes of varied weight with long, faint construction lines")))
        # _edge_shapes ends its row with a stretch: the double stroke
        # button goes before it, beside the two hands.
        hand_row.takeAt(hand_row.count() - 1)
        from views.icons import tool_icon
        self._hand_double = QToolButton()
        self._hand_double.setCheckable(True)
        self._hand_double.setIcon(tool_icon("hand_double"))
        self._hand_double.setProperty("icon_key", "hand_double")
        self._hand_double.setToolTip(tr("Double stroke: go over some edges a second time"))
        self._hand_double.setAccessibleName(tr("Double stroke"))
        self._hand_double.setFixedSize(26, 26)
        self._hand_double.setIconSize(QSize(20, 20))
        self._hand_double.toggled.connect(self._apply_edits)
        hand_row.addWidget(self._hand_double)
        hand_row.addStretch(1)
        edges.addLayout(hand_row, 6, 1)

        self._dashes = QCheckBox(tr("Layer line"))
        self._dashes.setToolTip(tr(
            "Show the line patterns assigned in Layers. Continuous layers stay solid. "
            "Turn off to draw all layer lines solid; back edges keep their own dashes."))
        self._dashes.toggled.connect(self._apply_edits)
        edges.addWidget(self._dashes, 7, 0, 1, 2)

        edges.addWidget(QLabel(tr("Color:")), 8, 0)
        color_row = QHBoxLayout()
        self._edge_color_mode = QComboBox()
        self._edge_color_mode.setToolTip(tr(
            "Unpainted edges use adjacent face materials (their average color when different). "
            "Paint an edge to override; open a group to paint its edges."))
        for key, title in (("same", "All same"), ("material", "By material"),
                           ("axis", "By axis"), ("layer", "By layer")):
            self._edge_color_mode.addItem(tr(title), key)
        self._edge_color_mode.currentIndexChanged.connect(self._apply_edits)
        color_row.addWidget(self._edge_color_mode, 1)
        self._edge_c = self._swatch(tr("Edge color"), "edge_color")
        self._edge_c.setFixedWidth(28)
        color_row.addWidget(self._edge_c)
        edges.addLayout(color_row, 8, 1)
        self._edge_material_help = self._notice(self._edge_color_mode.toolTip())
        edges.addWidget(self._edge_material_help, 9, 0, 1, 2)
        # Hidden Geometry (#831): the same switch as Camera ▸ Hidden
        # Geometry — the hidden edges and faces, and the soft edges of a
        # curved surface (a cylinder's facets), drawn dotted. A scene flag,
        # not a style field: the panel is where one looks while modelling.
        # (Kept in the Edges category when #1218 rebuilt this panel.)
        self._hidden_geo = QCheckBox(tr("Hidden Geometry"))
        self._hidden_geo.setToolTip(tr(
            "Show hidden edges and faces, and the soft edges of curved "
            "surfaces (a cylinder's facets), dotted — the same as Camera ▸ "
            "Hidden Geometry."))
        self._hidden_geo.toggled.connect(self._on_hidden_geometry)
        edges.addWidget(self._hidden_geo, 10, 0, 1, 2)

        faces.addWidget(QLabel(tr("Front color:")), 1, 0)
        self._front_c = self._swatch(
            tr("Front color — paints the faces with no material (every "
               "face in Hidden line and Monochrome)"),
            "front_color")
        faces.addWidget(self._front_c, 1, 1)

        # Back color: the tint of faces seen from behind (the
        # inside of a solid, or a reversed face).
        faces.addWidget(QLabel(tr("Back color:")), 2, 0)
        self._back_c = self._swatch(
            tr("Back color — paints faces seen from behind"), "back_color")
        faces.addWidget(self._back_c, 2, 1)

        self._material_transparency = QCheckBox(tr("Material transparency"))
        self._material_transparency.setToolTip(tr(
            "Display material opacity and transparent textures without changing their paint."))
        self._material_transparency.toggled.connect(self._apply_edits)
        faces.addWidget(self._material_transparency, 3, 0, 1, 2)
        faces.addWidget(QLabel(tr("Transparency quality:")), 4, 0)
        self._transparency_quality = QComboBox()
        self._transparency_quality.addItem(tr("Faster"), "faster")
        self._transparency_quality.addItem(tr("Nicer"), "nicer")
        self._transparency_quality.setToolTip(tr(
            "Nicer sorts transparent triangles from back to front. Faster keeps material batches."))
        self._transparency_quality.currentIndexChanged.connect(self._apply_edits)
        faces.addWidget(self._transparency_quality, 4, 1)
        self._xray_label = QLabel(tr("X-ray opacity:"))
        faces.addWidget(self._xray_label, 5, 0)
        xray_row = QHBoxLayout()
        self._xray_slider = QSlider(Qt.Horizontal)
        self._xray_slider.setRange(20, 80)
        self._xray_opacity = QSpinBox()
        self._xray_opacity.setRange(20, 80)
        self._xray_opacity.setSuffix(" %")
        self._xray_opacity.setAccessibleName(tr("X-ray opacity:"))
        self._xray_slider.setAccessibleName(tr("X-ray opacity:"))
        self._xray_slider.setToolTip(tr("Lower opacity makes X-ray faces more transparent."))
        self._xray_opacity.setToolTip(self._xray_slider.toolTip())
        self._xray_slider.valueChanged.connect(self._xray_opacity.setValue)
        self._xray_opacity.valueChanged.connect(self._xray_slider.setValue)
        self._xray_opacity.valueChanged.connect(self._apply_edits)
        xray_row.addWidget(self._xray_slider, 1)
        xray_row.addWidget(self._xray_opacity)
        faces.addLayout(xray_row, 5, 1)

        # Three parts, folding like the Camera Settings' and the side
        # panels' sections; their label columns line up (FitRows, below).
        from views.fold_section import FoldSection
        page_grid = background

        def section(title: str, key: str, row: int) -> QGridLayout:
            sec = FoldSection(title, f"styles/open/{key}")
            body = QGridLayout(sec.body)
            body.setContentsMargins(10, 8, 10, 10)
            body.setHorizontalSpacing(12)
            body.setVerticalSpacing(10)
            body.setColumnStretch(1, 1)
            page_grid.addWidget(sec, row, 0, 1, 2)
            self._background_sections.append(sec)
            return body

        self._background_sections = []
        background = section(tr("Sky and ground"), "sky", 0)
        background.addWidget(QLabel(tr("Background:")), 0, 0)
        self._bg_c = self._swatch(
            tr("Background — visible with the sky off"), "background")
        background.addWidget(self._bg_c, 0, 1)
        self._sky = QCheckBox(tr("Sky"))
        self._sky.toggled.connect(self._apply_edits)
        background.addWidget(self._sky, 1, 0)
        self._sky_c = self._swatch(tr("Sky color"), "sky_color")
        background.addWidget(self._sky_c, 1, 1)

        self._ground = QCheckBox(tr("Ground"))
        self._ground.toggled.connect(self._apply_edits)
        background.addWidget(self._ground, 2, 0)
        self._ground_c = self._swatch(tr("Ground color"), "ground_color")
        background.addWidget(self._ground_c, 2, 1)
        self._ground_transparency_label = QLabel(tr("Ground transparency:"))
        background.addWidget(self._ground_transparency_label, 3, 0)
        ground_row = QHBoxLayout()
        self._ground_slider = QSlider(Qt.Horizontal)
        self._ground_slider.setRange(0, 100)
        self._ground_transparency = QSpinBox()
        self._ground_transparency.setRange(0, 100)
        self._ground_transparency.setSuffix(" %")
        self._ground_slider.setAccessibleName(tr("Ground transparency:"))
        self._ground_transparency.setAccessibleName(tr("Ground transparency:"))
        self._ground_slider.valueChanged.connect(self._ground_transparency.setValue)
        self._ground_transparency.valueChanged.connect(self._ground_slider.setValue)
        self._ground_transparency.valueChanged.connect(self._apply_edits)
        ground_row.addWidget(self._ground_slider, 1)
        ground_row.addWidget(self._ground_transparency)
        background.addLayout(ground_row, 3, 1)
        self._ground_from_below = QCheckBox(tr("Show ground from below"))
        self._ground_from_below.toggled.connect(self._apply_edits)
        background.addWidget(self._ground_from_below, 4, 0, 1, 2)
        # The sky's horizon band (#1120, via #1139), with the sky's colours.
        background.addWidget(QLabel(tr("Horizon:")), 5, 0)
        self._horizon_c = self._swatch(tr("Horizon color"), "horizon_color")
        background.addWidget(self._horizon_c, 5, 1)
        # A 360° panorama in place of the sky (core/panorama_backdrop.py).
        background = section(tr("Panorama"), "panorama", 1)
        self._panorama_label = QLabel(tr("Image:"))
        background.addWidget(self._panorama_label, 0, 0)
        pano_row = QHBoxLayout()
        self._panorama_btn = QPushButton(tr("Choose…"))
        self._panorama_btn.setAutoDefault(False)
        # A long file name must not widen the panel (in the Styles window
        # it pushed the colour swatches and «×» out of sight).
        self._panorama_btn.setSizePolicy(QSizePolicy.Ignored,
                                         QSizePolicy.Fixed)
        self._panorama_btn.setMinimumWidth(60)
        self._panorama_btn.setProperty("help", tr(
            "A 360° picture (equirectangular, 2:1) — JPG, PNG or HDR — "
            "shown instead of the sky. Visible with the sky on, in "
            "perspective."))
        self._panorama_btn.setToolTip(self._panorama_btn.property("help"))
        self._panorama_btn.setAccessibleName(tr("Panorama"))
        self._panorama_btn.clicked.connect(self._pick_panorama)
        pano_row.addWidget(self._panorama_btn, 1)
        self._panorama_clear = QPushButton("×")
        self._panorama_clear.setAutoDefault(False)
        self._panorama_clear.setFixedWidth(28)
        self._panorama_clear.setToolTip(tr("Remove the panorama"))
        self._panorama_clear.setAccessibleName(tr("Remove the panorama"))
        self._panorama_clear.clicked.connect(self._clear_panorama)
        pano_row.addWidget(self._panorama_clear)
        background.addLayout(pano_row, 0, 1)
        self._panorama_rot_label = QLabel(tr("Rotation:"))
        background.addWidget(self._panorama_rot_label, 1, 0)
        from views.panorama_pick import RotationControl
        self._panorama_rotation = RotationControl()
        self._panorama_rotation.valueChanged.connect(self._apply_edits)
        background.addWidget(self._panorama_rotation, 1, 1)
        self._panorama_exp_label = QLabel(tr("Exposure:"))
        background.addWidget(self._panorama_exp_label, 2, 0)
        self._panorama_exposure = QDoubleSpinBox()
        self._panorama_exposure.setRange(-10.0, 10.0)
        self._panorama_exposure.setDecimals(1)
        self._panorama_exposure.setSingleStep(0.5)
        self._panorama_exposure.setSuffix(" EV")
        self._panorama_exposure.setToolTip(tr(
            "Brighter or darker, in stops — for HDR pictures"))
        self._panorama_exposure.setAccessibleName(tr("Exposure:"))
        self._panorama_exposure.valueChanged.connect(self._apply_edits)
        background.addWidget(self._panorama_exposure, 2, 1)
        # Fog lives here, with the rest of the backdrop: it is part of the
        # style (core.style), and a separate toolbar button hid that.
        background = section(tr("Fog"), "fog", 2)
        self.fog = FogPanel(self._window, changed=self._fog_changed,
                            grid=background, row=0)
        background = page_grid

        self._fill = QCheckBox(tr("Section Fill"))
        self._fill.toggled.connect(self._apply_edits)
        from views.modeling_panel import ModelingPanel
        self._modeling = ModelingPanel(lambda: self._window.viewport.scene,
                                       self._modeling_changed, self)
        modeling.addWidget(self._modeling, 0, 0, 1, 2)
        modeling.addWidget(self._fill, 1, 0)
        self._fill_c = self._swatch(tr("Section fill color"),
                                    "section_fill_color")
        modeling.addWidget(self._fill_c, 1, 1)
        # What the cuts that follow the style are filled with; a cut's own
        # pattern (the Browser's «Fill of this cut») wins over it, so the
        # row below says how many have one and takes them all back.
        self._fill_pattern_label = QLabel(tr("Fill"))
        modeling.addWidget(self._fill_pattern_label, 2, 0)
        self._fill_pattern = QComboBox()
        for key, label in self._FILL_PATTERNS:
            self._fill_pattern.addItem(tr(label), key)
        self._fill_pattern.setItemData(
            self._fill_pattern.findData("layers"),
            tr("Each layer's cut with the hatch the Layers panel gives "
               "it, as a sheet at 1:50 draws it"), Qt.ToolTipRole)
        self._fill_pattern.setAccessibleName(tr("Section Fill"))
        # A long name («Tramas de las capas») must not widen the page.
        self._fill_pattern.setSizePolicy(QSizePolicy.Ignored,
                                         QSizePolicy.Fixed)
        self._fill_pattern.setMinimumWidth(60)
        self._fill_pattern.currentIndexChanged.connect(self._apply_edits)
        modeling.addWidget(self._fill_pattern, 2, 1)
        self._own_fills = QLabel()
        self._own_fills.setWordWrap(True)
        theme_style(self._own_fills, "color:{muted};")
        modeling.addWidget(self._own_fills, 3, 0, 1, 2)
        self._own_fills_reset = QPushButton(tr("Use this one on all"))
        self._own_fills_reset.setAutoDefault(False)
        self._own_fills_reset.setToolTip(tr(
            "Every cut takes the fill chosen here; a color of its own stays"))
        self._own_fills_reset.clicked.connect(self._fill_all_as_the_style)
        modeling.addWidget(self._own_fills_reset, 4, 0, 1, 2)
        # «Layers' hatches» with no layer hatched looks like «Solid».
        self._no_hatches = QLabel(tr(
            "No layer has a hatch yet: right-click a layer in {panel} ▸ "
            "{hatch}", panel=tr("Layers"), hatch=tr("Cut hatch")))
        self._no_hatches.setWordWrap(True)
        theme_style(self._no_hatches, "color:{muted};")
        modeling.addWidget(self._no_hatches, 5, 0, 1, 2)

        # Ambient occlusion (#954): off in every preset. The
        # two values only take edits while the switch is on.
        self._ao = QCheckBox(tr("Ambient occlusion"))
        self._ao.setToolTip(tr(
            "Softly darkens where surfaces meet — corners, the foot of a "
            "wall, under a bench."))
        self._ao.toggled.connect(self._apply_edits)
        faces.addWidget(self._ao, 6, 0, 1, 2)
        self._ao_dist_lbl = QLabel()             # its unit: _sync_ao_controls
        faces.addWidget(self._ao_dist_lbl, 7, 0)
        # A slider and its value, like the intensity below, on a log scale:
        # a centimetre matters at the foot of a skirting board, ten metres
        # between two buildings.
        dist_row = QHBoxLayout()
        self._ao_dist = QSlider(Qt.Horizontal)
        self._ao_dist.setRange(0, self._AO_DIST_STEPS)
        self._ao_dist.setToolTip(tr(
            "How far a surface still darkens its neighbour"))
        self._ao_dist.valueChanged.connect(self._on_ao_dist_slider)
        dist_row.addWidget(self._ao_dist, 1)
        self._ao_dist_val = QLabel()
        self._ao_dist_val.setMinimumWidth(28)
        dist_row.addWidget(self._ao_dist_val)
        faces.addLayout(dist_row, 7, 1)
        self._ao_int_lbl = QLabel(tr("Intensity:"))
        faces.addWidget(self._ao_int_lbl, 8, 0)
        int_row = QHBoxLayout()
        self._ao_int = QSlider(Qt.Horizontal)
        self._ao_int.setRange(0, 20)             # tenths: 0.0 – 2.0
        self._ao_int.valueChanged.connect(self._apply_edits)
        int_row.addWidget(self._ao_int, 1)
        self._ao_int_val = QLabel()
        self._ao_int_val.setMinimumWidth(28)
        int_row.addWidget(self._ao_int_val)
        faces.addLayout(int_row, 8, 1)

        # The cast shadows' look, as in a sketch: their fill (plain, or in
        # slanted lines), their colour and an outline along their edge.
        # The sun and the darkness stay the scene's (Shadows).
        faces.addWidget(QLabel(tr("Shadow fill:")), 9, 0)
        fill_row = QHBoxLayout()
        fill_row.setSpacing(3)
        self._shadow_fill = QComboBox()
        self._shadow_fill.setToolTip(tr(
            "How cast shadows are drawn: plain, or in slanted lines as in a sketch."))
        for key, title in (("plain", "Plain"), ("hatch", "Hatched"),
                           ("hand", "Hatched by hand"), ("scribble", "Scribble")):
            self._shadow_fill.addItem(tr(title), key)
        self._shadow_fill.currentIndexChanged.connect(self._apply_edits)
        fill_row.addWidget(self._shadow_fill, 1)
        self._shadow_spacing = QSpinBox()
        self._shadow_spacing.setRange(3, 30)
        self._shadow_spacing.setSuffix(tr(" px"))
        self._shadow_spacing.setAccessibleName(tr("Shadow fill:"))
        self._shadow_spacing.setToolTip(tr(
            "Distance between hatching lines, in screen pixels."))
        self._shadow_spacing.valueChanged.connect(self._apply_edits)
        fill_row.addWidget(self._shadow_spacing)
        faces.addLayout(fill_row, 9, 1)
        # The shadows' colour, and back to the default one (black, with
        # the lines in the edge colour).
        faces.addWidget(QLabel(tr("Shadow color:")), 10, 0)
        shadow_row = QHBoxLayout()
        shadow_row.setSpacing(3)
        self._shadow_c = self._swatch(
            tr("Shadow color — tints the shadows and their lines"), "shadow_color")
        shadow_row.addWidget(self._shadow_c, 1)
        self._shadow_c_default = QPushButton(tr("Default"))
        self._shadow_c_default.setAutoDefault(False)
        default_tip = tr("Back to the default shadow color: black, with the lines in the edge color")
        self._shadow_c_default.setToolTip(default_tip)
        self._shadow_c_default.setAccessibleName(default_tip)
        self._shadow_c_default.clicked.connect(self._clear_shadow_color)
        shadow_row.addWidget(self._shadow_c_default)
        faces.addLayout(shadow_row, 10, 1)
        # The hatching's lines: their direction and width.
        faces.addWidget(QLabel(tr("Hatch lines:")), 11, 0)
        lines_row = QHBoxLayout()
        lines_row.setSpacing(3)
        self._shadow_angle = QSpinBox()
        self._shadow_angle.setRange(0, 179)
        self._shadow_angle.setWrapping(True)
        self._shadow_angle.setSuffix("°")
        self._shadow_angle.setAccessibleName(tr("Hatch lines:"))
        self._shadow_angle.setToolTip(tr(
            "Direction of the hatching lines, in degrees from the horizontal."))
        self._shadow_angle.valueChanged.connect(self._apply_edits)
        lines_row.addWidget(self._shadow_angle)
        self._shadow_line_width = QSpinBox()
        self._shadow_line_width.setRange(1, 5)
        self._shadow_line_width.setSuffix(tr(" px"))
        self._shadow_line_width.setAccessibleName(tr("Hatch lines:"))
        self._shadow_line_width.setToolTip(tr(
            "Width of the hatching lines, in screen pixels."))
        self._shadow_line_width.valueChanged.connect(self._apply_edits)
        lines_row.addWidget(self._shadow_line_width)
        lines_row.addStretch(1)
        faces.addLayout(lines_row, 11, 1)
        # The line type the hatching and the outline are drawn with.
        faces.addWidget(QLabel(tr("Shadow line type:")), 12, 0)
        self._shadow_linetype = QComboBox()
        self._shadow_linetype.setToolTip(tr(
            "The line type of the shadow lines: the hatching and the outline."))
        self._fill_shadow_linetypes()
        self._shadow_linetype.currentIndexChanged.connect(self._apply_edits)
        faces.addWidget(self._shadow_linetype, 12, 1)
        self._shadow_outline = QCheckBox(tr("Shadow outline"))
        self._shadow_outline.setToolTip(tr(
            "Draw the edge of cast shadows as a line."))
        self._shadow_outline.toggled.connect(self._apply_edits)
        faces.addWidget(self._shadow_outline, 13, 0)
        self._shadow_outline_width = QSpinBox()
        self._shadow_outline_width.setRange(1, 10)
        self._shadow_outline_width.setSuffix(tr(" px"))
        self._shadow_outline_width.setAccessibleName(tr("Shadow outline"))
        self._shadow_outline_width.setToolTip(tr("Size in screen pixels, independent of zoom."))
        self._shadow_outline_width.valueChanged.connect(self._apply_edits)
        faces.addWidget(self._shadow_outline_width, 13, 1, alignment=Qt.AlignLeft)
        # How the faces are lit (#606, #1273): the fixed light from above,
        # a light from the camera, or none — white faces stay white. The
        # cast shadows keep drawing over any of them.
        faces.addWidget(QLabel(tr("Lighting:")), 14, 0)
        self._face_lighting = QComboBox()
        self._face_lighting.setToolTip(tr(
            "How the faces are lit: from above, as always; from the camera, "
            "so a face seen head-on shows its true color; or not at all, "
            "every face in its true color. Cast shadows still draw when "
            "they are on."))
        for key, title in (("default", "From above"),
                           ("camera", "From the camera"),
                           ("none", "None (true colors)")):
            self._face_lighting.addItem(tr(title), key)
        self._face_lighting.setAccessibleName(tr("Lighting:"))
        self._face_lighting.currentIndexChanged.connect(self._apply_edits)
        faces.addWidget(self._face_lighting, 14, 1)

        from views.watermarks_panel import WatermarksPanel
        self._watermarks = WatermarksPanel(self._style, self._watermark_changed, self)
        watermark.addWidget(self._watermarks, 0, 0, 1, 2)
        # Nothing cut on the right in a narrow tray: a control that does not
        # fit beside its name goes below it.
        from views.fit_rows import FitRows
        sections = [sec.body.layout() for sec in self._background_sections]
        for index, (groups, panels) in enumerate((
                ([[edges]], ()), ([[faces]], ()), ([sections], ()),
                ([[self._watermarks.form]], (self._watermarks,)),
                ([[modeling]], (self._modeling,)))):
            FitRows(self._edit_stack.widget(index), groups, panels)
        for grid in grids:
            # Past the line the last row's control may go down to.
            grid.setRowStretch(grid.rowCount() + 1, 1)
        self._edit_group.idClicked.connect(self._select_category)
        self._select_category(0)
        return page

    def _build_mix(self) -> QWidget:
        from views.style_mix_panel import StyleMixPanel

        self._mix = StyleMixPanel(self._CATEGORIES, self._mix_category, self)
        return self._mix

    @staticmethod
    def _notice(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        theme_style(label, "color:{muted};")
        return label

    def _select_category(self, index: int) -> None:
        self._edit_buttons[index].setChecked(True)
        self._edit_stack.setCurrentIndex(index)
        self._category_title.setText(tr(self._CATEGORIES[index][0]))

    def _go_home(self) -> None:
        self._collection.setCurrentIndex(0)

    def _refresh_library(self, *_args) -> None:
        from core.style import BUILTIN_STYLES, user_styles
        from views.style_preview import style_preview

        users = user_styles()
        collection = self._collection.currentData()
        # Edits refresh the header frequently. Keep the browser's scroll
        # position and keyboard focus unless its collection actually changed.
        key = (collection, tuple(s.to_dict() for s in users))
        if key != self._library_key:
            self._library_key = key
            self._library.clear()
            if not collection:
                folder_icon = self.style().standardIcon(QStyle.SP_DirIcon)
                for folder, title in (("builtin", "Built-in styles"),
                                      ("user", "My styles")):
                    item = QListWidgetItem(folder_icon, tr(title))
                    item.setData(Qt.UserRole, ("folder", folder))
                    self._library.addItem(item)
            else:
                presets = BUILTIN_STYLES if collection == "builtin" else users
                for preset in presets:
                    label = tr(preset.name) if collection == "builtin" else preset.name
                    item = QListWidgetItem(
                        QIcon(style_preview(preset, QSize(80, 64))), label)
                    item.setData(Qt.UserRole, ("style", preset.name))
                    item.setToolTip(label)
                    self._library.addItem(item)

        self._home.setEnabled(bool(collection))
        if not collection:
            hint = tr("Open a collection to browse its styles.")
        elif collection == "user" and not users:
            hint = tr("No saved styles yet. Use Save style… to add the current style here.")
        else:
            hint = tr("Choose a style to apply it to the model.")
        self._library_hint.setText(hint)
        active = self._style()
        for index in range(self._library.count()):
            item = self._library.item(index)
            selected = active is not None and item.data(Qt.UserRole) == ("style", active.name)
            item.setSelected(selected)

    def _open_library_item(self, item: QListWidgetItem) -> None:
        kind, value = item.data(Qt.UserRole)
        if kind == "folder":
            self._collection.setCurrentIndex(self._collection.findData(value))
        else:
            self._on_pick(self._combo.findData(value))

    # ---- Plumbing -----------------------------------------------------------
    def _style(self):
        """The active view's style, to show (with several views, the one
        worked in)."""
        active = getattr(self._window, "active_style", None)
        if active is not None:
            return active()
        return getattr(self._window.viewport.scene, "display_style", None)

    def _own_style(self):
        """The active view's style, to change: its own copy first when it is
        one of several views still showing the window's."""
        own = getattr(self._window, "own_style", None)
        return own() if own is not None else self._style()

    def _repaint(self) -> None:
        again = getattr(self._window, "repaint_styled", None)
        if again is not None:
            again()
        else:
            self._window.viewport.update()

    def _edge_pixels(self, toggle: QCheckBox, attr: str, bounds: tuple) -> QSpinBox:
        field = QSpinBox()
        field.setRange(*bounds)
        field.setSuffix(tr(" px"))
        field.setAccessibleName(toggle.text())
        field.setToolTip(tr("Size in screen pixels, independent of zoom."))
        field.valueChanged.connect(self._apply_edits)
        return field

    def _edge_shapes(self, layout, choices) -> QButtonGroup:
        from views.icons import tool_icon

        group = QButtonGroup(self)
        for index, (value, icon, title) in enumerate(choices):
            button = QToolButton()
            button.setCheckable(True)
            button.setIcon(tool_icon(icon))
            button.setProperty("icon_key", icon)
            button.setProperty("shape", value)
            button.setToolTip(tr(title))
            button.setAccessibleName(tr(title))
            button.setFixedSize(26, 26)
            button.setIconSize(QSize(20, 20))
            group.addButton(button, index)
            layout.addWidget(button)
        group.button(0).setChecked(True)
        group.buttonClicked.connect(self._apply_edits)
        layout.addStretch(1)
        return group

    def _sync_edge_controls(self) -> None:
        for toggle, field in ((self._profiles, self._profile_width),
                              (self._depth_cue, self._depth_cue_width),
                              (self._extensions, self._extension_length),
                              (self._endpoints, self._endpoint_length),
                              (self._hand_drawn, self._hand_amount)):
            field.setEnabled(toggle.isChecked())
        for button in self._hand_styles.buttons():
            button.setEnabled(self._hand_drawn.isChecked())
        # A technical drawing is inked once.
        self._hand_double.setEnabled(
            self._hand_drawn.isChecked()
            and self._hand_styles.checkedButton().property("shape") in ("sketch", "loose"))
        for button in self._profile_caps.buttons():
            button.setEnabled(self._profiles.isChecked())
        for button in self._endpoint_types.buttons():
            button.setEnabled(self._endpoints.isChecked())
        self._endpoint_size.setEnabled(self._endpoints.isChecked())
        self._endpoint_values.setCurrentIndex(
            0 if self._endpoint_types.checkedButton().property("shape") == "default" else 1)
        self._edge_material_help.setVisible(self._edge_color_mode.currentData() == "material")

    def _sync_face_controls(self) -> None:
        button = self._face_modes.button(self._mode.currentIndex())
        if button is not None:
            button.setChecked(True)
        self._transparency_quality.setEnabled(self._material_transparency.isChecked())
        xray = self._xray.isChecked()
        for widget in (self._xray_label, self._xray_slider, self._xray_opacity):
            widget.setEnabled(xray)
        # Hidden line and Monochrome draw every face flat: no light to pick.
        lighting = getattr(self, "_face_lighting", None)
        if lighting is not None:
            lighting.setEnabled(self._mode.currentData() in ("textures", "shaded"))

    def _shown_color(self, attr: str):
        """The colour a swatch shows for ``attr``. Optional colours use a
        useful picker seed without changing their underlying unset state."""
        style = self._style()
        if attr == "back_color":
            from core.style import effective_back_color
            return effective_back_color(style, self._window.viewport.scene)
        if attr == "shadow_color":
            # Automatic: what the look draws most of, lines or shade.
            from core.style import shadow_ink, shadow_tint
            lines = getattr(style, "shadow_fill", "plain") != "plain"
            return shadow_ink(style) if lines else shadow_tint(style)
        if attr == "horizon_color" and style.horizon_color is None:
            # The legacy gradient hazes toward white. Merely showing that
            # target must not opt the document into the new gradient.
            return (1.0, 1.0, 1.0)
        return getattr(style, attr)

    def _swatch(self, title: str, attr: str) -> QPushButton:
        btn = QPushButton()
        btn.setAutoDefault(False)
        btn.setAccessibleName(title)
        btn.setToolTip(title)
        btn.clicked.connect(lambda: self._pick_color(title, attr))
        return btn

    @staticmethod
    def _css(color) -> str:
        r, g, b = (max(0, min(255, round(c * 255))) for c in color[:3])
        return (f"QAbstractButton {{ background: rgb({r},{g},{b}); "
                "min-height: 18px; }")

    def refresh(self) -> None:
        """Mirror the active style and the user library (called on loads,
        preset applies and saves via ``_sync_style_menu``)."""
        from core.style import BUILTIN_STYLES, user_styles, base_face_mode, xray_enabled, ground_enabled
        from views.style_preview import style_preview
        style = self._style()
        users = user_styles()
        self._updating = True
        try:
            self._combo.clear()
            for p in BUILTIN_STYLES:
                self._combo.addItem(tr(p.name), p.name)
            if users:
                self._combo.insertSeparator(self._combo.count())
                for s in users:
                    self._combo.addItem(s.name, s.name)
            if style is None:
                return
            # An imported or deleted style still has a name in the model,
            # even when it is absent from both library collections.
            if self._combo.findData(style.name) < 0:
                self._combo.addItem(style.name, style.name)
            self._combo.setCurrentIndex(self._combo.findData(style.name))
            self._preview.setPixmap(style_preview(style, self._preview.size()))
            saved = next((s for s in [*BUILTIN_STYLES, *users]
                          if s.name == style.name), None)
            mode_label = next(label for key, label in self._MODES
                              if key == base_face_mode(style))
            mode_label = tr(mode_label)
            if xray_enabled(style):
                mode_label += " · " + tr("X-ray")
            if saved is None:
                self._style_hint.setText(tr("Custom style") + " · " + mode_label)
            elif saved.to_dict() != style.to_dict():
                self._style_hint.setText(tr("Modified") + " · " + mode_label)
            else:
                self._style_hint.setText(mode_label)
            self._mode.setCurrentIndex(
                self._mode.findData(base_face_mode(style)))
            self._xray.setChecked(xray_enabled(style))
            self._material_transparency.setChecked(style.material_transparency)
            self._transparency_quality.setCurrentIndex(
                self._transparency_quality.findData(style.transparency_quality))
            self._xray_opacity.setValue(style.xray_opacity)
            self._sync_face_controls()
            self._edges.setChecked(style.edges)
            self._profiles.setChecked(style.profiles)
            self._profile_width.setValue(style.profile_width)
            for button in self._profile_caps.buttons():
                button.setChecked(button.property("shape") == style.profile_cap)
            self._depth_cue.setChecked(style.depth_cue)
            self._depth_cue_width.setValue(style.depth_cue_width)
            self._extensions.setChecked(style.extensions)
            self._extension_length.setValue(style.extension_length)
            self._endpoints.setChecked(style.endpoints)
            self._endpoint_length.setValue(style.endpoint_length)
            self._endpoint_size.setValue(style.endpoint_size)
            for button in self._endpoint_types.buttons():
                button.setChecked(button.property("shape") == style.endpoint_type)
            self._hand_drawn.setChecked(style.hand_drawn)
            self._hand_amount.setValue(style.hand_amount)
            for button in self._hand_styles.buttons():
                button.setChecked(button.property("shape") == style.hand_style)
            self._hand_double.setChecked(style.hand_double)
            self._dashes.setChecked(style.dashes)
            self._edge_color_mode.setCurrentIndex(
                self._edge_color_mode.findData(style.edge_color_mode))
            self._sync_edge_controls()
            self._back_edges.setChecked(getattr(style, "back_edges", False))
            self.sync_hidden_geometry()
            self._sky.setChecked(style.sky)
            self._ground.setChecked(ground_enabled(style))
            self._ground_transparency.setValue(style.ground_transparency)
            self._ground_from_below.setChecked(style.ground_from_below)
            self._panorama_rotation.setValue(
                getattr(style, "panorama_rotation", 0.0))
            self._panorama_exposure.setValue(
                getattr(style, "panorama_exposure", 0.0))
            self._sync_background_controls()
            self.fog.refresh()
            self._watermarks.refresh()
            self._modeling.refresh()
            self._fill.setChecked(style.section_fill)
            self._fill_pattern.setCurrentIndex(
                self._fill_pattern.findData(style.section_fill_pattern))
            self.sync_section_fills()
            self._edge_c.setStyleSheet(self._css(style.edge_color))
            self._front_c.setStyleSheet(self._css(style.front_color))
            self._back_c.setStyleSheet(
                self._css(self._shown_color("back_color")))
            self._sky_c.setStyleSheet(self._css(style.sky_color))
            self._horizon_c.setStyleSheet(
                self._css(self._shown_color("horizon_color")))
            self._ground_c.setStyleSheet(self._css(style.ground_color))
            self._bg_c.setStyleSheet(self._css(style.background))
            self._fill_c.setStyleSheet(self._css(style.section_fill_color))
            self._ao.setChecked(getattr(style, "ambient_occlusion", False))
            self._shadow_fill.setCurrentIndex(max(0, self._shadow_fill.findData(
                getattr(style, "shadow_fill", "plain"))))
            self._shadow_spacing.setValue(getattr(style, "shadow_hatch_spacing", 6))
            self._shadow_outline.setChecked(getattr(style, "shadow_outline", False))
            self._shadow_outline_width.setValue(getattr(style, "shadow_outline_width", 1))
            self._shadow_angle.setValue(getattr(style, "shadow_hatch_angle", 58))
            self._shadow_line_width.setValue(getattr(style, "shadow_hatch_width", 1))
            self._fill_shadow_linetypes(getattr(style, "shadow_linetype", "continuous"))
            self._sync_shadow_look_controls()
            self._face_lighting.setCurrentIndex(max(0, self._face_lighting.findData(
                getattr(style, "face_lighting", "default"))))
            self._ao_dist.setValue(
                self._ao_dist_pos(getattr(style, "ao_distance", 0.5)))
            self._ao_int.setValue(round(getattr(style, "ao_intensity", 1.0)
                                        * 10))
            self._sync_ao_controls()
            self._del_btn.setEnabled(
                any(s.name == self._combo.currentData() for s in users))
            self._refresh_library()
            self._mix.refresh()
        finally:
            self._updating = False

    # ---- Actions ------------------------------------------------------------
    def sync_hidden_geometry(self) -> None:
        """Mirror the scene's Hidden Geometry switch (the Camera menu, a
        load or a scene recall changed it)."""
        on = bool(getattr(self._window.viewport.scene,
                          "show_hidden_geometry", False))
        self._hidden_geo.blockSignals(True)
        self._hidden_geo.setChecked(on)
        self._hidden_geo.blockSignals(False)

    def _on_hidden_geometry(self, on: bool) -> None:
        act = getattr(self._window, "_act_hidden_geometry", None)
        if act is not None:
            act.setChecked(bool(on))      # the menu's toggled does the rest
        else:
            self._window._set_hidden_view("show_hidden_geometry", bool(on))

    def _on_pick(self, index: int) -> None:
        from core.style import style_by_name
        picked = style_by_name(self._combo.itemData(index))
        if picked is None:
            return
        put = getattr(self._window, "set_active_style", None)
        if put is not None:
            put(picked)
        else:
            self._window.viewport.scene.display_style = picked
        active = getattr(self._window, "_active_view", None)
        if active is None or active() is self._window.viewport:
            from core.modeling_style import apply_modeling_visibility
            apply_modeling_visibility(self._window.viewport.scene)
        self._window._sync_style_menu()          # menu + this panel
        self._repaint()

    def _apply_edits(self, *_a) -> None:
        if self._style() is None or self._updating:
            return
        style = self._own_style()
        style.face_mode = self._mode.currentData()
        style.xray = self._xray.isChecked()
        style.material_transparency = self._material_transparency.isChecked()
        style.transparency_quality = self._transparency_quality.currentData()
        style.xray_opacity = self._xray_opacity.value()
        self._sync_face_controls()
        style.edges = self._edges.isChecked()
        style.profiles = self._profiles.isChecked()
        style.profile_width = self._profile_width.value()
        style.profile_cap = self._profile_caps.checkedButton().property("shape")
        style.depth_cue = self._depth_cue.isChecked()
        style.depth_cue_width = self._depth_cue_width.value()
        style.extensions = self._extensions.isChecked()
        style.extension_length = self._extension_length.value()
        style.endpoints = self._endpoints.isChecked()
        style.endpoint_length = self._endpoint_length.value()
        style.endpoint_type = self._endpoint_types.checkedButton().property("shape")
        style.endpoint_size = self._endpoint_size.value()
        style.hand_drawn = self._hand_drawn.isChecked()
        style.hand_amount = self._hand_amount.value()
        style.hand_style = self._hand_styles.checkedButton().property("shape")
        style.hand_double = self._hand_double.isChecked()
        style.dashes = self._dashes.isChecked()
        style.edge_color_mode = self._edge_color_mode.currentData()
        self._sync_edge_controls()
        style.back_edges = self._back_edges.isChecked()
        from core.style import ground_enabled
        # Preserve the legacy backdrop until its ground/sky controls change.
        if (style.ground is not None
                or self._ground.isChecked() != ground_enabled(style)
                or self._sky.isChecked() != style.sky
                or self._ground_transparency.value() != style.ground_transparency
                or self._ground_from_below.isChecked() != style.ground_from_below):
            style.ground = self._ground.isChecked()
        style.sky = self._sky.isChecked()
        style.ground_transparency = self._ground_transparency.value()
        style.ground_from_below = self._ground_from_below.isChecked()
        if style.panorama:
            style.panorama_rotation = self._panorama_rotation.value()
            style.panorama_exposure = self._panorama_exposure.value()
        self._sync_background_controls()
        fill = (self._fill.isChecked(), self._fill_pattern.currentData())
        refill = fill != (style.section_fill, style.section_fill_pattern)
        style.section_fill, style.section_fill_pattern = fill
        style.ambient_occlusion = self._ao.isChecked()
        style.shadow_fill = self._shadow_fill.currentData() or "plain"
        style.shadow_hatch_spacing = self._shadow_spacing.value()
        style.shadow_outline = self._shadow_outline.isChecked()
        style.shadow_outline_width = self._shadow_outline_width.value()
        style.shadow_hatch_angle = self._shadow_angle.value()
        style.shadow_hatch_width = self._shadow_line_width.value()
        style.shadow_linetype = self._shadow_linetype.currentData() or "continuous"
        style.face_lighting = self._face_lighting.currentData() or "default"
        self._sync_shadow_look_controls()
        style.ao_intensity = self._ao_int.value() / 10.0
        self._sync_ao_controls()
        self._window._sync_style_menu()
        self._repaint()
        if refill:
            self._sync_browser_fills()

    def _mix_category(self, category, source) -> None:
        from core.style import builtin_names
        from core.style_mix import STYLE_CATEGORIES, mix_style_category
        from core.modeling_style import apply_modeling_visibility

        style = self._style()
        if style is None:
            return
        scene = self._window.viewport.scene
        mixed = mix_style_category(style, source, category)
        put = getattr(self._window, "set_active_style", None)
        if put is not None:
            put(mixed)                  # the active view of several (main)
        else:
            scene.display_style = mixed
        active = getattr(self._window, "_active_view", None)
        if category == "modeling" and (active is None
                                       or active() is self._window.viewport):
            apply_modeling_visibility(scene)
        self._window._sync_style_menu()
        self._repaint()
        status_bar = getattr(self._window, "statusBar", None)
        if callable(status_bar):
            title = self._CATEGORIES[list(STYLE_CATEGORIES).index(category)][0]
            name = tr(source.name) if source.name in builtin_names() else source.name
            status_bar().showMessage(tr("Applied {category} from {name}.",
                                       category=tr(title), name=name), 4000)

    def sync_section_fills(self) -> None:
        """The cuts with a pattern of their own, told under the style's: on
        every change of the model (the Browser gives them one, undo takes
        it away), and the controls on only while the cuts are filled."""
        from core.section import cuts_with_own_pattern
        style = self._style()
        on = bool(getattr(style, "section_fill", True))
        self._fill_pattern_label.setEnabled(on)
        self._fill_pattern.setEnabled(on)
        own = len(cuts_with_own_pattern(self._window.viewport.scene))
        self._own_fills.setText(
            tr("Cuts with a fill of their own: {count}", count=own))
        for widget in (self._own_fills, self._own_fills_reset):
            widget.setVisible(own > 0)
            widget.setEnabled(on)
        from core.layers import cut_hatches
        self._no_hatches.setVisible(
            on and getattr(style, "section_fill_pattern", "solid") == "layers"
            and not cut_hatches(self._window.viewport.scene))

    def section_fill_choice(self) -> tuple:
        """``(on, pattern)`` of the style's section fill."""
        style = self._style()
        return style.section_fill, style.section_fill_pattern

    def set_section_fill_choice(self, on: bool, pattern: str) -> None:
        """The style's section fill chosen from elsewhere (the hatch picker
        of the Layers panel); this panel, the menu and the Browser follow."""
        if self.section_fill_choice() == (on, pattern):
            return
        style = self._own_style()
        style.section_fill, style.section_fill_pattern = on, pattern
        self._window._sync_style_menu()
        self._repaint()
        self._sync_browser_fills()

    def _fill_all_as_the_style(self) -> None:
        """«Use this one on all»: no cut keeps a pattern of its own."""
        from core.history import section_fills_as_the_style
        from core.section import cuts_with_own_pattern
        viewport = self._window.viewport
        cuts = cuts_with_own_pattern(viewport.scene)
        if not cuts:
            return
        viewport.history.execute(section_fills_as_the_style(cuts))
        self.sync_section_fills()
        self._repaint()
        self._sync_browser_fills()

    def _sync_browser_fills(self) -> None:
        """The Browser's Fill cells say what each cut is filled with."""
        browser = getattr(self._window, "project_browser", None)
        if browser is not None:
            browser.outliner.on_scene_changed()

    def _modeling_changed(self) -> None:
        self._window._sync_style_menu()
        self._repaint()

    def _fog_changed(self) -> None:
        self._window._sync_style_menu()

    def _watermark_changed(self) -> None:
        self._window._sync_style_menu()
        self._repaint()

    def _sync_background_controls(self) -> None:
        on = self._ground.isChecked()
        for widget in (self._ground_transparency_label, self._ground_slider,
                       self._ground_transparency, self._ground_from_below):
            widget.setEnabled(on)
        style = self._style()
        path = getattr(style, "panorama", "") if style is not None else ""
        from core.panorama_backdrop import is_hdr_file, panorama_label
        self._panorama_btn.setText(panorama_label(path) if path
                                   else tr("Choose…"))
        self._panorama_btn.setToolTip(
            path if path else self._panorama_btn.property("help"))
        self._panorama_clear.setEnabled(bool(path))
        for widget in (self._panorama_rot_label, self._panorama_rotation):
            widget.setEnabled(bool(path))
        hdr = bool(path) and is_hdr_file(path)
        for widget in (self._panorama_exp_label, self._panorama_exposure):
            widget.setEnabled(hdr)

    def _pick_panorama(self) -> None:
        """Choose…: an equirectangular picture becomes the style's sky."""
        from views.panorama_pick import choose_panorama, put_panorama
        style = self._style()
        if style is None:
            return
        path = choose_panorama(self, self._window, style.panorama)
        if not path:
            return
        own = self._own_style()
        put_panorama(own, path)
        if not self._sky.isChecked():
            self._updating = True
            try:
                self._sky.setChecked(True)
            finally:
                self._updating = False
        self._sync_background_controls()
        self._window._sync_style_menu()
        self._repaint()

    def _clear_panorama(self) -> None:
        style = self._style()
        if style is None or not style.panorama:
            return
        from views.panorama_pick import remove_panorama
        remove_panorama(self._own_style())
        self._updating = True
        try:
            self._panorama_rotation.setValue(0.0)
            self._panorama_exposure.setValue(0.0)
        finally:
            self._updating = False
        self._sync_background_controls()
        self._window._sync_style_menu()
        self._repaint()

    _AO_DIST_STEPS = 200

    @classmethod
    def _ao_dist_at(cls, pos: int) -> float:
        """The distance a slider position stands for, rounded to what reads
        well in the field: centimetres under a metre, tenths to ten metres,
        whole metres beyond."""
        from core.style import AO_DISTANCE_RANGE
        lo, hi = AO_DISTANCE_RANGE
        v = lo * (hi / lo) ** (pos / cls._AO_DIST_STEPS)
        v = round(v, 2) if v < 1.0 else round(v, 1) if v < 10.0 else round(v)
        return min(max(v, lo), hi)

    @classmethod
    def _ao_dist_pos(cls, value: float) -> int:
        from core.style import AO_DISTANCE_RANGE
        lo, hi = AO_DISTANCE_RANGE
        value = min(max(value, lo), hi)
        return round(math.log(value / lo) / math.log(hi / lo)
                     * cls._AO_DIST_STEPS)

    def _on_ao_dist_slider(self, pos: int) -> None:
        # Only a drag writes the distance: a value from a file that sits
        # between two slider steps is kept as it is until then.
        if self._style() is None or self._updating:
            return
        style = self._own_style()
        style.ao_distance = self._ao_dist_at(pos)
        self._apply_edits()

    def _clear_shadow_color(self) -> None:
        if getattr(self._style(), "shadow_color", None) is None:
            return
        self._own_style().shadow_color = None
        self.refresh()
        self._repaint()

    def _sync_shadow_look_controls(self) -> None:
        """The spacing, direction and width serve the hatching, the width
        on its row the outline; the line type both."""
        fill = self._shadow_fill.currentData()
        hatch = fill in ("hatch", "hand", "scribble")
        outline = self._shadow_outline.isChecked()
        for field in (self._shadow_spacing, self._shadow_angle, self._shadow_line_width):
            field.setEnabled(hatch)
        self._shadow_outline_width.setEnabled(outline)
        self._shadow_c.setStyleSheet(self._css(self._shown_color("shadow_color")))
        self._shadow_c_default.setEnabled(
            getattr(self._style(), "shadow_color", None) is not None)
        # Hatching by hand draws its own strokes: the line type is the
        # outline's then.
        self._shadow_linetype.setEnabled(fill == "hatch" or outline)

    def _fill_shadow_linetypes(self, current: str = "continuous") -> None:
        """The line types for the shadow lines: the built-in ones as the
        Layers panel names them, then the document's own; ``current``
        chosen (one the document no longer has is still listed)."""
        from core.layers import CUSTOM_LINETYPE
        from views.layers_panel import LayersPanel
        combo = self._shadow_linetype
        combo.blockSignals(True)
        combo.clear()
        for key, title in LayersPanel.LINETYPE_LABELS:
            combo.addItem(tr(title), key)
        scene = getattr(getattr(self._window, "viewport", None), "scene", None)
        for name in sorted((getattr(scene, "line_types", None) or {})):
            combo.addItem(name, CUSTOM_LINETYPE + name)
        if combo.findData(current) < 0:
            combo.addItem(str(current).removeprefix(CUSTOM_LINETYPE), current)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)

    def _sync_ao_controls(self) -> None:
        """The distance and intensity follow the switch; a graphics driver
        that refused the pass this session greys the switch with the
        reason, instead of a box that does nothing."""
        on = self._ao.isChecked()
        for w in (self._ao_dist_lbl, self._ao_dist, self._ao_dist_val,
                  self._ao_int_lbl, self._ao_int, self._ao_int_val):
            w.setEnabled(on)
        # Both values read alike: a bare number, two decimals, the model's
        # decimal mark; the distance's unit goes once, in its label.
        from core import units
        u = units.model_unit()
        if u in ("in", "in-frac"):
            symbol = "in"
        elif u in ("ft", "ft-in", "ft-in-frac"):
            symbol = "ft"
        else:
            row = units.UNITS.get(u)
            symbol = row.symbol if row is not None else "m"
        self._ao_dist_lbl.setText(tr("Distance ({unit}):", unit=symbol))
        style = self._style()
        dist = units.length_number(getattr(style, "ao_distance", 0.5), u)
        self._ao_dist_val.setText(units.localized(f"{dist:.2f}"))
        self._ao_int_val.setText(
            units.localized(f"{self._ao_int.value() / 10.0:.2f}"))
        ao = getattr(self._window.viewport, "_ao", None)
        broken = getattr(ao, "broken", None)
        if broken:
            self._ao.setEnabled(False)
            self._ao.setToolTip(tr(
                "Your graphics driver cannot draw ambient occlusion "
                "({reason}).", reason=broken))

    def _pick_color(self, title: str, attr: str) -> None:
        style = self._style()
        if style is None:
            return
        c = self._shown_color(attr)
        chosen = get_color(
            QColor.fromRgbF(*(float(v) for v in c[:3])), _dialog_parent(self), title)
        if not chosen.isValid():
            return
        style = self._own_style()
        setattr(style, attr, (chosen.redF(), chosen.greenF(), chosen.blueF()))
        self.refresh()
        # Fog may use this flat background as its effective colour (#1139).
        # Its disabled swatch must still mirror what the viewport will draw.
        if attr == "background":
            fog_panel = getattr(self._window, "fog_panel", None)
            if fog_panel is not None:
                fog_panel.refresh()
        self._repaint()
        # Every colour is editable in every mode (build the look, save it) —
        # but an edit that can't show RIGHT NOW says so, or it reads as
        # "styles don't work" (it did, live, 2026-08-31).
        hint = self._color_hint(attr)
        if hint:
            bar = getattr(self._window, "statusBar", None)
            if callable(bar):
                bar().showMessage(hint, 4000)

    def _color_hint(self, attr: str) -> str | None:
        """Why the colour just edited may not be visible right now (``None``
        when it should be showing)."""
        style = self._style()
        if style is None:
            return None
        mode = style.face_mode
        if attr == "front_color" and mode == "wireframe":
            return tr("Front color saved — Wireframe draws no faces.")
        if attr == "back_color" and mode in ("hidden_line", "wireframe"):
            return tr("Back color saved — it paints back faces in Textures, "
                      "Shaded, Monochrome and X-ray modes.")
        from core.style import ground_enabled
        if (attr == "background" and style.sky and ground_enabled(style)
                and style.ground_transparency == 0):
            return tr("Background saved — it shows with the sky off.")
        if attr in ("sky_color", "horizon_color") and not style.sky:
            return tr(
                "Sky, horizon and ground colors show with the sky on.")
        if attr == "ground_color":
            if not ground_enabled(style):
                return tr("Ground color is saved; turn on Ground to display it.")
        if attr == "edge_color" and not style.edges and mode != "wireframe":
            return tr("Edge color saved — this style has edges off.")
        if attr == "shadow_color" and not getattr(
                getattr(self._window.viewport.scene, "shadows", None), "enabled", False):
            return tr("Shadow color saved — it shows with the shadows on.")
        if attr == "section_fill_color" and not style.section_fill:
            return tr("Section fill color saved — section fill is off in "
                      "this style.")
        return None

    def _on_save(self) -> None:
        style = self._style()
        if style is None:
            return
        from core.style import builtin_names, save_user_style
        suggested = "" if style.name in builtin_names() else style.name
        parent = _dialog_parent(self)
        name, ok = _prompts.get_text(
            parent, tr("Save style"), tr("Style name:"), text=suggested)
        name = name.strip()
        if not ok or not name:
            return
        if name in builtin_names():
            QMessageBox.warning(
                parent, tr("Save style"),
                tr("'{name}' is a built-in style — pick another name.",
                   name=name))
            return
        style = self._own_style()
        style.name = name        # the active style takes the saved identity
        save_user_style(style)
        self._window._sync_style_menu()
        self._collection.setCurrentIndex(self._collection.findData("user"))
        self._window.statusBar().showMessage(
            tr("Style '{name}' saved.", name=name), 3000)

    def _on_delete(self) -> None:
        from core.style import delete_user_style
        name = self._combo.currentData()
        if not name:
            return
        if QMessageBox.question(
                _dialog_parent(self), tr("Delete style"),
                tr("Delete style '{name}'?", name=name)) != QMessageBox.Yes:
            return
        delete_user_style(name)
        self._window._sync_style_menu()


class FogPanel(QWidget):
    """Live fog controls for the active display style.

    Fog is a view treatment, so it travels with ``scene.display_style`` just
    like the backdrop and ambient occlusion.  The viewport reads these values
    directly; every edit only needs a repaint.
    """

    def __init__(self, window, changed=None, grid=None, row: int = 0) -> None:
        """``grid``/``row``: lay the controls into a host's grid from that
        row on (the Fog section of the Styles panel's Background page), so
        they line up with the host's own. Without it the panel lays out on
        its own."""
        super().__init__()
        self._window = window
        self._changed = changed      # the Styles panel it sits in, if any
        self._updating = False
        embedded = grid is not None
        if not embedded:
            grid = QGridLayout(self)
            grid.setContentsMargins(8, 6, 8, 8)
        r = row

        self._enable = QCheckBox(tr("Show fog"))
        self._enable.toggled.connect(self._apply)
        grid.addWidget(self._enable, r, 0, 1, 2)
        r += 1

        # The usual slider pattern: name on the left and its value on the
        # right of one line, the track under them across the full width —
        # the two distances no longer squeeze the track (or the panel).
        self._distance_lbl = QLabel(tr("Distance:"))
        grid.addWidget(self._distance_lbl, r, 0)
        self._range_val = QLabel()
        self._range_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        grid.addWidget(self._range_val, r, 1)
        r += 1
        self._range = _FogRangeSlider()
        self._range.setRange(0, self._FOG_SLIDER_STEPS)
        self._range.positionsChanged.connect(self._on_range_slider)
        self._distance_lbl.setBuddy(self._range)
        grid.addWidget(self._range, r, 0, 1, 2)
        r += 1

        self._color_lbl = QLabel(tr("Fog color:"))
        grid.addWidget(self._color_lbl, r, 0)
        self._color = QPushButton()
        self._color.setAutoDefault(False)
        self._color.setToolTip(tr("Fog color"))
        self._color.setAccessibleName(tr("Fog color"))
        self._color.clicked.connect(self._pick_color)
        grid.addWidget(self._color, r, 1)
        r += 1

        self._use_background = QCheckBox(tr("Use background color"))
        self._use_background.toggled.connect(self._apply)
        grid.addWidget(self._use_background, r, 0, 1, 2)
        if embedded:
            # The controls live in the host's grid; this widget only keeps
            # the logic, a hidden child of the host page.
            host = grid.parentWidget()
            if host is not None:
                self.setParent(host)
            self.hide()

        self.refresh()

    # Six orders of magnitude do not fit a useful linear track: one end would
    # be all centimetres and the other all kilometres.  Four hundred positions
    # keep keyboard nudges useful while remaining smooth to drag.
    _FOG_SLIDER_STEPS = 400
    _DISTANCE_LOG_SCALE = 0.01

    def _style(self):
        """The active view's style (main's per-view styles), to show."""
        active = getattr(self._window, "active_style", None)
        if active is not None:
            return active()
        return getattr(self._window.viewport.scene, "display_style", None)

    def _own(self):
        """The active view's own style, to change (a view of several gets
        its own copy first, as the Styles panel does)."""
        own = getattr(self._window, "own_style", None)
        return own() if own is not None else self._style()

    def _repaint(self) -> None:
        again = getattr(self._window, "repaint_styled", None)
        if again is not None:
            again()
        else:
            self._window.viewport.update()
        if self._changed is not None:
            self._changed()

    @staticmethod
    def _safe_fog_value(value, bounds: tuple, default: float) -> float:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(value):
            return default
        return min(max(value, bounds[0]), bounds[1])

    @classmethod
    def _distance_at(cls, pos: int) -> float:
        """Metres at a distance-slider position; zero stays an exact stop."""
        from core.style import FOG_DISTANCE_RANGE
        lo, hi = FOG_DISTANCE_RANGE
        pos = min(max(int(pos), 0), cls._FOG_SLIDER_STEPS)
        if pos == 0 or hi <= lo:
            return float(lo)
        scale = cls._DISTANCE_LOG_SCALE
        value = scale * math.expm1(
            math.log1p((hi - lo) / scale)
            * pos / cls._FOG_SLIDER_STEPS)
        return min(float(hi), float(lo) + value)

    @classmethod
    def _distance_pos(cls, value: float) -> int:
        from core.style import FOG_DISTANCE_RANGE
        lo, hi = FOG_DISTANCE_RANGE
        value = cls._safe_fog_value(value, FOG_DISTANCE_RANGE, 10.0)
        if value <= lo or hi <= lo:
            return 0
        scale = cls._DISTANCE_LOG_SCALE
        return round(math.log1p((value - lo) / scale)
                     / math.log1p((hi - lo) / scale)
                     * cls._FOG_SLIDER_STEPS)

    def refresh(self) -> None:
        """Mirror the active style after a preset, scene or file change."""
        style = self._style()
        if style is None:
            return
        self._updating = True
        try:
            self._enable.setChecked(getattr(style, "fog_enabled", False))
            start = getattr(style, "fog_distance", 10.0)
            end = start + getattr(style, "fog_thickness", 10.0)
            self._range.setPositions(
                self._distance_pos(start), self._distance_pos(end))
            self._use_background.setChecked(
                getattr(style, "fog_use_background", False))
            self._sync_controls()
        finally:
            self._updating = False

    def _apply(self, *_a) -> None:
        if self._style() is None or self._updating:
            return
        style = self._own()
        style.fog_enabled = self._enable.isChecked()
        style.fog_use_background = self._use_background.isChecked()
        self._sync_controls()
        self._repaint()

    def _on_range_slider(self, start_pos: int, end_pos: int) -> None:
        if self._style() is None or self._updating:
            return
        style = self._own()
        from core.style import FOG_THICKNESS_RANGE
        start = self._distance_at(start_pos)
        end = self._distance_at(end_pos)
        style.fog_distance = start
        style.fog_thickness = min(
            FOG_THICKNESS_RANGE[1],
            max(FOG_THICKNESS_RANGE[0], end - start))
        self._apply()

    def _sync_controls(self) -> None:
        on = self._enable.isChecked()
        for widget in (self._distance_lbl, self._range, self._range_val,
                       self._use_background):
            widget.setEnabled(on)
        custom = not self._use_background.isChecked()
        self._color_lbl.setEnabled(on and custom)
        self._color.setEnabled(on and custom)
        style = self._style()
        if style is not None:
            color = (getattr(style, "fog_color", (0.74, 0.76, 0.78))
                     if custom else getattr(style, "background",
                                            (0.90, 0.91, 0.92)))
            self._color.setStyleSheet(StylesPanel._css(color))
            from core import units
            u = units.model_unit()
            if u in ("in", "in-frac"):
                symbol = "in"
            elif u in ("ft", "ft-in", "ft-in-frac"):
                symbol = "ft"
            else:
                row = units.UNITS.get(u)
                symbol = row.symbol if row is not None else "m"
            distance = units.length_number(
                getattr(style, "fog_distance", 10.0), u)
            end = units.length_number(
                getattr(style, "fog_distance", 10.0)
                + getattr(style, "fog_thickness", 10.0), u)
            self._range_val.setText(
                f"{units.localized(f'{distance:.2f}')} → "
                f"{units.localized(f'{end:.2f}')} {symbol}")

    def _pick_color(self) -> None:
        if self._style() is None:
            return
        style = self._own()
        color = getattr(style, "fog_color", (0.74, 0.76, 0.78))
        chosen = get_color(
            QColor.fromRgbF(*(float(v) for v in color[:3])),
            _dialog_parent(self), tr("Fog color"))
        if not chosen.isValid():
            return
        style.fog_color = (chosen.redF(), chosen.greenF(), chosen.blueF())
        self._sync_controls()
        self._repaint()


class ShadowsPanel(QWidget):
    """Shadow settings, driven by the REAL sun (core/sun.py):
    on/off, the local date and hour the sun stands at, and how dark the
    shade goes. Edits write ``scene.shadows`` (document data, saved in the
    ``.igz``) and repaint — the viewport re-derives the sun position and
    rebuilds its shadow map from the changed key, so dragging the time
    slider sweeps the shadows live: the asoleamiento study. The site is
    the model's geolocation; without one, Arequipa. When the sun stands
    below the horizon for the stored hour the panel says so in words
    (#1312), instead of letting the shadows vanish without a reason."""

    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        self._updating = False
        grid = QGridLayout(self)
        grid.setContentsMargins(8, 6, 8, 8)

        self._enable = QCheckBox(tr("Show shadows"))
        self._enable.toggled.connect(self._apply)
        grid.addWidget(self._enable, 0, 0, 1, 2)

        # Soft sun shadows (#1587), the same switch as Preferences ▸
        # General's: a setting of this computer (they cost the graphics
        # card more), not of the document, so it never marks it changed.
        soft_row = QHBoxLayout()
        self._soft = QCheckBox(tr("Soft sun shadows"))
        self._soft.setToolTip(tr(
            "Shadow edges that soften away from what casts them, as in "
            "daylight. They cost the graphics card more while the sun casts "
            "shadows."))
        self._soft.toggled.connect(self._apply_soft)
        soft_row.addWidget(self._soft)
        self._soft_level = QComboBox()
        for level, label in ((1, "Slight"), (2, "Moderate"), (3, "Strong")):
            self._soft_level.addItem(tr(label), level)
        self._soft_level.currentIndexChanged.connect(self._apply_soft)
        soft_row.addWidget(self._soft_level)
        soft_row.addStretch(1)
        grid.addLayout(soft_row, 1, 0, 1, 2)

        grid.addWidget(QLabel(tr("Date:")), 2, 0)
        self._date = QDateEdit()
        self._date.setDisplayFormat("dd/MM")
        self._date.dateChanged.connect(self._on_date_edited)
        grid.addWidget(self._date, 2, 1)

        # The month bar: a day-of-year slider with the month initials
        # underneath — drag it and the asoleamiento sweeps the year.
        self._doy = QSlider(Qt.Horizontal)
        style_slider(self._doy)
        self._doy.setRange(1, 365)
        self._doy.valueChanged.connect(self._on_doy_slid)
        grid.addWidget(self._doy, 3, 0, 1, 2)
        months = QHBoxLayout()
        months.setSpacing(0)
        for initial in tr("J F M A M J J A S O N D").split():
            lbl = QLabel(initial)
            lbl.setAlignment(Qt.AlignCenter)
            theme_style(lbl, "color:{muted}; font-size: 10px;")
            months.addWidget(lbl, 1)
        grid.addLayout(months, 4, 0, 1, 2)

        grid.addWidget(QLabel(tr("Time:")), 5, 0)
        row = QHBoxLayout()
        self._time = QSlider(Qt.Horizontal)
        style_slider(self._time)
        # Range follows DAYLIGHT for the date/zone/site (the
        # slider runs sunrise → sunset, so the sun can hardly be dragged
        # below the horizon). A stored hour can still sit at night — a
        # loaded document, a polar night, the sampled minutes past
        # sunset — and the note under the slider says so when it does
        # (#1312: shadows that vanish with no reason given read as a bug).
        self._time.setRange(0, 24 * 60 - 1)
        self._time.setSingleStep(5)
        self._time.valueChanged.connect(self._apply)
        row.addWidget(self._time, 1)
        self._time_lbl = QLabel("12:00")
        row.addWidget(self._time_lbl)
        grid.addLayout(row, 5, 1)

        span = QHBoxLayout()
        self._sunrise_lbl = QLabel("")
        theme_style(self._sunrise_lbl, "color:{muted}; font-size: 10px;")
        span.addWidget(self._sunrise_lbl)
        span.addStretch(1)
        self._sunset_lbl = QLabel("")
        theme_style(self._sunset_lbl, "color:{muted}; font-size: 10px;")
        span.addWidget(self._sunset_lbl)
        grid.addLayout(span, 6, 1)

        # Why there are no shadows, when there are none to draw: the sun
        # under the horizon casts nothing, and without this line the
        # panel just looks broken (#1312). Hidden while the sun is up.
        self._below_horizon_note = QLabel(
            tr("The sun is below the horizon: no shadows."))
        self._below_horizon_note.setWordWrap(True)
        theme_style(self._below_horizon_note,
                    "color:{muted}; font-size: 11px;")
        self._below_horizon_note.setVisible(False)
        grid.addWidget(self._below_horizon_note, 7, 0, 1, 2)

        grid.addWidget(QLabel(tr("Darkness:")), 8, 0)
        self._dark = QSlider(Qt.Horizontal)
        style_slider(self._dark)
        self._dark.setRange(0, 80)              # 100 % black is never useful
        self._dark.valueChanged.connect(self._apply)
        grid.addWidget(self._dark, 8, 1)

        grid.addWidget(QLabel(tr("Time zone:")), 9, 0)
        self._tz = QComboBox()
        self._tz.addItem(tr("Automatic (by longitude)"), None)
        for off in range(-12, 15):
            self._tz.addItem(f"UTC{off:+03d}:00", off)
        self._tz.currentIndexChanged.connect(self._apply)
        grid.addWidget(self._tz, 9, 1)

        # Where true north lies (core.sun.scene_north_deg): typed here, or
        # aimed on screen with Tools ▸ North — the button picks it up.
        grid.addWidget(QLabel(tr("North:")), 10, 0)
        north_row = QHBoxLayout()
        self._north = QDoubleSpinBox()
        self._north.setRange(-180.0, 180.0)
        self._north.setDecimals(1)
        self._north.setSingleStep(1.0)
        self._north.setWrapping(True)
        self._north.setSuffix("°")
        self._north.setToolTip(tr(
            "Where true north lies, in degrees clockwise from the green (Y) "
            "axis. The shadows turn with it; the model does not move."))
        self._north.editingFinished.connect(self._on_north_edited)
        north_row.addWidget(self._north, 1)
        self._north_btn = QPushButton(tr("On screen"))
        self._north_btn.setToolTip(tr(
            "Tools ▸ North: click a centre, then click toward north."))
        self._north_btn.clicked.connect(self._on_north_tool)
        north_row.addWidget(self._north_btn)
        grid.addLayout(north_row, 10, 1)

        self._site = QLabel("")
        self._site.setWordWrap(True)
        theme_style(self._site, "color:{muted}; font-size: 11px;")
        grid.addWidget(self._site, 11, 0, 1, 2)

        self._locate_btn = QPushButton(tr("Add location…"))
        self._locate_btn.clicked.connect(self._on_add_location)
        grid.addWidget(self._locate_btn, 12, 0, 1, 2)

        # Translucent shadows (#1387): document data, like the date.
        self._translucent = QCheckBox(tr("Translucent materials let light through"))
        self._translucent.setToolTip(tr(
            "Glass and see-through images cast a lighter shadow, the more "
            "transparent the lighter; a cut-out image casts its outline. "
            "Off: below 70 % opacity no shadow, from it a full one."))
        self._translucent.toggled.connect(self._apply)
        grid.addWidget(self._translucent, 13, 0, 1, 2)

        self.refresh()

    def _shadows(self):
        return getattr(self._window.viewport.scene, "shadows", None)

    @staticmethod
    def _doy_of(month: int, day: int) -> int:
        import datetime
        try:
            return datetime.date(2026, month, day).timetuple().tm_yday
        except ValueError:
            return 80                       # Mar 21, the default

    @staticmethod
    def _month_day_of(doy: int) -> tuple[int, int]:
        import datetime
        d = (datetime.date(2026, 1, 1)
             + datetime.timedelta(days=max(1, min(365, doy)) - 1))
        return d.month, d.day

    def _site_latlon(self) -> tuple[float, float]:
        from core.sun import DEFAULT_LAT, DEFAULT_LON
        datum = getattr(self._window.viewport.scene, "georef", None)
        if datum is not None:
            return datum.lat, datum.lon
        return DEFAULT_LAT, DEFAULT_LON

    def _sync_daylight(self, sh, write_back: bool) -> None:
        """Fit the time slider to the day's sunlight for the current date,
        zone and site. With ``write_back`` the clamped slider value flows
        into ``sh`` (an edit moved the window from under the hour);
        without it only the range and labels move (a refresh must never
        mutate the document). Caller holds ``_updating``."""
        from core.sun import daylight_minutes
        lat, lon = self._site_latlon()
        try:
            rng = daylight_minutes(lat, lon, sh.month, sh.day, sh.utc_offset)
        except ValueError:
            rng = None
        if rng is None:                     # polar night: leave the full day
            self._time.setRange(0, 24 * 60 - 1)
            self._sunrise_lbl.setText(tr("Sunrise: {time}", time="—"))
            self._sunset_lbl.setText(tr("Sunset: {time}", time="—"))
            return
        lo, hi = rng
        self._time.setRange(lo, hi)         # Qt clamps the value for us
        self._sunrise_lbl.setText(tr(
            "Sunrise: {time}", time=f"{lo // 60:02d}:{lo % 60:02d}"))
        self._sunset_lbl.setText(tr(
            "Sunset: {time}", time=f"{hi // 60:02d}:{hi % 60:02d}"))
        if write_back:
            v = self._time.value()
            if (sh.hour, sh.minute) != (v // 60, v % 60):
                sh.hour, sh.minute = v // 60, v % 60
            self._time_lbl.setText(f"{sh.hour:02d}:{sh.minute:02d}")

    def _sun_elevation(self, sh) -> float | None:
        """Elevation in degrees of the sun at the panel's date, time,
        zone and site — the same NOAA position the viewport casts with —
        or ``None`` when the stored date does not exist."""
        from core.sun import solar_position
        lat, lon = self._site_latlon()
        try:
            when = sh.when_utc(lon)
        except ValueError:
            return None
        elevation, _azimuth = solar_position(lat, lon, when)
        return elevation

    def _sync_sun_note(self, sh) -> None:
        """The below-horizon note follows the sun: shown while shadows
        are on and the sun cannot cast any (#1312), hidden otherwise.
        Reads ``sh`` itself, not the slider — a refresh must not clamp a
        loaded night hour away before the note can explain it."""
        elevation = self._sun_elevation(sh)
        self._below_horizon_note.setVisible(
            bool(sh.enabled) and elevation is not None and elevation <= 0.0)

    def _sync_tz_label(self) -> None:
        """The Automatic zone entry names the UTC offset it ends up
        using for this site (#1312): the by-longitude approximation of
        ``core.sun``, recomputed whenever the panel refreshes, so a new
        location rewrites it."""
        from core.sun import default_utc_offset
        _lat, lon = self._site_latlon()
        self._tz.setItemText(0, tr(
            "Automatic (by longitude) — UTC{off:+03d}:00",
            off=default_utc_offset(lon)))

    def refresh_soft_shadows(self) -> None:
        """The soft-shadow switch as saved: Preferences may have changed
        it since the dropdown last opened."""
        from views.viewport._support import (_load_soft_shadows,
                                             soft_shadow_level)
        on = _load_soft_shadows() != 0
        level = soft_shadow_level()
        was = self._updating
        self._updating = True
        try:
            self._soft.setChecked(on)
            self._soft_level.setCurrentIndex(
                max(0, self._soft_level.findData(level)))
            self._soft_level.setEnabled(on)
        finally:
            self._updating = was

    def _apply_soft(self, *_a) -> None:
        self._soft_level.setEnabled(self._soft.isChecked())
        if self._updating:
            return
        from views.viewport._support import set_soft_shadows
        every = getattr(self._window, "all_viewports", None)
        viewports = every() if callable(every) else [self._window.viewport]
        set_soft_shadows(viewports, self._soft.isChecked(),
                         int(self._soft_level.currentData()))

    def refresh(self) -> None:
        self.refresh_soft_shadows()
        sh = self._shadows()
        if sh is None:
            return
        from PySide6.QtCore import QDate
        self._updating = True
        try:
            self._enable.setChecked(sh.enabled)
            self._date.setDate(QDate(2026, sh.month, sh.day))
            self._doy.setValue(self._doy_of(sh.month, sh.day))
            self._sync_daylight(sh, write_back=False)
            self._time.setValue(sh.hour * 60 + sh.minute)
            self._time_lbl.setText(f"{sh.hour:02d}:{sh.minute:02d}")
            self._dark.setValue(round((1.0 - sh.darkness) * 100))
            self._translucent.setChecked(bool(getattr(sh, "translucent", False)))
            idx = self._tz.findData(sh.utc_offset)
            self._tz.setCurrentIndex(idx if idx >= 0 else 0)
            from core.sun import scene_north_deg
            self._north.setValue(scene_north_deg(self._window.viewport.scene))
            datum = getattr(self._window.viewport.scene, "georef", None)
            if datum is not None:
                self._site.setText(tr(
                    "Sun at the model's geolocation ({lat:.3f}, {lon:.3f}).",
                    lat=datum.lat, lon=datum.lon))
            else:
                self._site.setText(tr(
                    "No geolocation — using Arequipa. Add the real site for "
                    "a true sun study."))
            self._sync_tz_label()
            self._sync_sun_note(sh)
        finally:
            self._updating = False

    def showEvent(self, event) -> None:
        # The north may have been aimed on screen (or undone) since the
        # panel last dropped down.
        self.refresh()
        super().showEvent(event)

    def _on_north_edited(self) -> None:
        if self._updating:
            return
        from core.history import SetNorthCommand
        from core.sun import scene_north_deg
        from tools.north import refresh_north_display
        vp = self._window.viewport
        value = self._north.value()
        if abs(value - scene_north_deg(vp.scene)) < 1e-9:
            return
        vp.history.execute(SetNorthCommand(value))
        refresh_north_display(vp)

    def _on_north_tool(self) -> None:
        activate = getattr(self._window, "_activate_tool", None)
        if callable(activate):
            activate("north")

    def _on_date_edited(self, *_a) -> None:
        if self._updating:
            return
        d = self._date.date()
        self._updating = True
        self._doy.setValue(self._doy_of(d.month(), d.day()))
        self._updating = False
        self._apply()

    def _on_doy_slid(self, value: int) -> None:
        if self._updating:
            return
        from PySide6.QtCore import QDate
        month, day = self._month_day_of(value)
        self._updating = True
        self._date.setDate(QDate(2026, month, day))
        self._updating = False
        self._apply()

    def _on_add_location(self) -> None:
        """Add Location, scoped to the sun: pick the site on the
        map and it becomes the model's geographic datum (which is also what
        the Terrain workspace reads — one location, one truth)."""
        from georef.tiles import DEFAULT_SOURCE_ID, PRESETS
        from views.location_dialog import pick_location
        datum = getattr(self._window.viewport.scene, "georef", None)
        from core.sun import DEFAULT_LAT, DEFAULT_LON
        lat0 = datum.lat if datum is not None else DEFAULT_LAT
        lon0 = datum.lon if datum is not None else DEFAULT_LON
        result = pick_location(PRESETS[DEFAULT_SOURCE_ID], lat0, lon0,
                               _dialog_parent(self))
        if result is None:
            return
        lat, lon, _w, _l = result
        from core.sun import scene_north_deg
        from georef.datum import SceneDatum
        scene = self._window.viewport.scene
        # Tools ▸ North set before the location carries over.
        scene.georef = SceneDatum(lat, lon, north=scene_north_deg(scene))
        self._window.viewport.scene.version += 1
        self.refresh()
        self._window.viewport.update()

    def _apply(self, *_a) -> None:
        sh = self._shadows()
        if sh is None or self._updating:
            return
        sh.enabled = self._enable.isChecked()
        d = self._date.date()
        sh.month, sh.day = d.month(), d.day()
        v = self._time.value()
        sh.hour, sh.minute = v // 60, v % 60
        sh.darkness = 1.0 - self._dark.value() / 100.0
        sh.translucent = self._translucent.isChecked()
        sh.utc_offset = self._tz.currentData()
        self._time_lbl.setText(f"{sh.hour:02d}:{sh.minute:02d}")
        # A date/zone/site change moves the daylight window; the slider
        # follows it (and clamps the hour back into the sun).
        self._updating = True
        try:
            self._sync_daylight(sh, write_back=True)
        finally:
            self._updating = False
        self._sync_sun_note(sh)
        act = getattr(self._window, "_act_shadows", None)
        if act is not None:
            act.blockSignals(True)
            act.setChecked(sh.enabled)
            act.blockSignals(False)
        # Version bump: marks the document dirty (the sun stance is DATA)
        # and the shadow-map key follows the settings on the next paint.
        self._window.viewport.scene.version += 1
        self._window.viewport.update()


class _PathField(QLineEdit):
    """A file's path on one line, read only: cut in the middle to fit the
    tray (the drive and the file's name stay in sight), whole in its
    tooltip, and whole while it has the focus — a click there selects and
    copies the path itself, not the cut one. Never wider than the tray
    lets it be: a path has no spaces to wrap at."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._whole = ""
        self.setReadOnly(True)
        self.setFrame(False)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        # Read as text beside its caption, not as a box to type into.
        self.setStyleSheet(
            "QLineEdit { background: transparent; border: none; padding: 0; }")

    def set_path(self, path: str) -> None:
        self._whole = str(path or "")
        self.setToolTip(self._whole)
        self._show()

    def path(self) -> str:
        return self._whole

    def _show(self) -> None:
        if self.hasFocus():
            text = self._whole
        else:
            room = self.contentsRect().width() - 6     # the text's margins
            text = self.fontMetrics().elidedText(self._whole, Qt.ElideMiddle,
                                                 max(0, room))
        if text != self.text():
            self.setText(text)
            self.setCursorPosition(0)

    def focusInEvent(self, event) -> None:        # noqa: N802 — Qt override
        self._show()                    # whole first: Tab then selects it all
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:       # noqa: N802 — Qt override
        super().focusOutEvent(event)
        self._show()

    def resizeEvent(self, event) -> None:         # noqa: N802 — Qt override
        super().resizeEvent(event)
        self._show()


class EntityInfoPanel(QWidget):
    """Facts and editable properties of the current selection."""

    #: The volume of a big group, not worked out yet (``_solid_volume``).
    PENDING = object()

    def __init__(self, window) -> None:
        super().__init__()
        from PySide6.QtWidgets import QComboBox, QHBoxLayout
        from views.length_field import LengthSpinBox
        self._window = window
        self._updating = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        self._label = QLabel(tr("Nothing selected"))
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.RichText)
        self._label.setStyleSheet("font-size: 12px;")
        self._label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self._label)
        # The name of ONE group or component, edited here — where everyone
        # looks for it (issue #214: «there seems to be no way to name this
        # group»). The Parts panel could already rename, out of sight.
        from PySide6.QtWidgets import QLineEdit
        from PySide6.QtWidgets import QSpinBox, QStackedWidget
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        self._name_caption = QLabel(tr("Name:"))
        self._name_edit = QLineEdit()
        self._name_edit.setToolTip(
            tr("The name of the selected group or component — Enter keeps it"))
        self._name_edit.editingFinished.connect(self._on_name_edited)
        name_row.addWidget(self._name_caption)
        name_row.addWidget(self._name_edit, 1)
        self._symbol_caption = QLabel(f"{tr('Symbol')}:")
        self._symbol_edit = QLineEdit()
        self._symbol_edit.setMaxLength(3)
        self._symbol_edit.setFixedWidth(
            self._symbol_edit.fontMetrics().horizontalAdvance("MMM") + 20)
        self._symbol_edit.editingFinished.connect(self._on_symbol_edited)
        name_row.addWidget(self._symbol_caption)
        name_row.addWidget(self._symbol_edit)
        self._symbol_caption.hide()
        self._symbol_edit.hide()
        self._named = None               # the group or section plane shown
        # A component's DEFINITION, under its copy's name (#199): ten
        # copies of «Puerta» share it, each copy may be «Puerta izquierda»,
        # «Puerta derecha»… as a cut list labels every piece.
        def_row = QHBoxLayout()
        def_row.setContentsMargins(0, 0, 0, 0)
        self._def_caption = QLabel(tr("Definition:"))
        self._def_edit = QLineEdit()
        self._def_edit.setToolTip(tr(
            "The name every copy of this component shares — Enter renames "
            "it for all of them; a copy named on its own keeps its name"))
        self._def_edit.editingFinished.connect(self._on_definition_edited)
        def_row.addWidget(self._def_caption)
        def_row.addWidget(self._def_edit, 1)
        self._def_page = QWidget()
        self._def_page.setLayout(def_row)
        self._def_page.hide()
        # The segment count of ONE circle, arc or polygon, changed after
        # it is drawn — the «24s» of the tools only reaches the shape just
        # drawn. It shares the name's line: a curve is never a group.
        seg_row = QHBoxLayout()
        seg_row.setContentsMargins(0, 0, 0, 0)
        self._seg_caption = QLabel(tr("Sides:"))
        self._seg_box = QSpinBox()
        self._seg_box.setKeyboardTracking(False)      # one rebuild per entry
        self._seg_box.valueChanged.connect(self._on_segments_picked)
        seg_row.addWidget(self._seg_caption)
        seg_row.addWidget(self._seg_box)
        seg_row.addStretch(1)
        self._curve = None               # (edge, shape) the field is showing
        self._guide_circle = None
        self._first_row = QStackedWidget()
        for row_lay in (name_row, seg_row):
            page = QWidget()
            page.setLayout(row_lay)
            self._first_row.addWidget(page)
        self._first_row.setSizePolicy(QSizePolicy.Preferred,
                                      QSizePolicy.Fixed)
        lay.addWidget(self._first_row)
        lay.addWidget(self._def_page)
        # Radius of one curve or analytic guide circle.
        radius_row = QHBoxLayout()
        radius_row.setContentsMargins(0, 0, 0, 0)
        self._radius_caption = QLabel(tr("Radius:"))
        self._radius_box = LengthSpinBox(minimum=0.001, maximum=100000.0)
        self._radius_box.setKeyboardTracking(False)   # one rebuild per entry
        self._radius_box.valueChanged.connect(self._on_radius_picked)
        radius_row.addWidget(self._radius_caption)
        radius_row.addWidget(self._radius_box)
        radius_row.addStretch(1)
        lay.addLayout(radius_row)
        # The front and back paint of one face, as colour swatches — the same
        # idiom the Styles panel uses. A click opens the colour dialog.
        paint_row = QHBoxLayout()
        paint_row.setContentsMargins(0, 0, 0, 0)
        self._front_caption = QLabel(tr("Front:"))
        self._front_btn = QPushButton()
        self._front_btn.setToolTip(tr("Paint the front of this face"))
        self._front_btn.clicked.connect(self._on_pick_front)
        self._back_caption = QLabel(tr("Back:"))
        self._back_btn = QPushButton()
        self._back_btn.setToolTip(tr("Paint the back of this face"))
        self._back_btn.clicked.connect(self._on_pick_back)
        self._paint_faces = []
        paint_row.addWidget(self._front_caption)
        paint_row.addWidget(self._front_btn)
        paint_row.addWidget(self._back_caption)
        paint_row.addWidget(self._back_btn)
        paint_row.addStretch(1)
        lay.addLayout(paint_row)
        # The material of one group or component, picked from the document's
        # named materials — the same list the Materials tab offers.
        mat_row = QHBoxLayout()
        mat_row.setContentsMargins(0, 0, 0, 0)
        self._mat_caption = QLabel(tr("Material:"))
        self._mat_btn = QPushButton()
        self._mat_btn.setToolTip(tr("The material of this group or component"))
        self._mat_btn.clicked.connect(self._on_pick_group_material)
        self._material_group = None    # the group the material swatch shows
        mat_row.addWidget(self._mat_caption)
        mat_row.addWidget(self._mat_btn)
        mat_row.addStretch(1)
        lay.addLayout(mat_row)
        # A LINKED point cloud (georef/copc_cloud.py): the file it reads its
        # points from, and what to do when the file is not where the link
        # says (#1920) — after the import's message is gone, nothing else
        # tells a linked cloud from an embedded one.
        self._cloud = None               # the linked cloud the rows show
        self._links_shown = ()           # its links, as last shown
        self._cloud_row = self._build_cloud_row()
        lay.addWidget(self._cloud_row)
        row = QHBoxLayout()
        self._layer_caption = QLabel(tr("Layer:"))
        self._layer_box = QComboBox()
        self._layer_box.setToolTip(
            tr("The layer the selection is on — pick another to move it"))
        self._layer_box.currentIndexChanged.connect(self._on_layer_picked)
        row.addWidget(self._layer_caption)
        row.addWidget(self._layer_box, 1)
        lay.addLayout(row)
        # Cut Opening (#1272), the right-click entry's twin: a window or a
        # door opens its own hole in the wall it sits on.
        self._opening_box = QCheckBox(tr("Cut opening"))
        self._opening_box.setToolTip(tr(
            "Opens the hole in the face it sits on, through the wall when "
            "there is one behind, and moves it with it"))
        self._opening_box.toggled.connect(self._on_opening_toggled)
        lay.addWidget(self._opening_box)
        # A live array (core/array.py): its count, step and mode, changed
        # after it was made — «3x» only reaches the copy just made.
        self._array = None               # the array the fields are showing
        self._array_row = self._build_array_row()
        lay.addWidget(self._array_row)
        # A 3D text (core/text3d.py): its letters, font and sizes, changed
        # here — the dialog's fields without the dialog (#731).
        self._text3d = None              # the text the fields are showing
        self._text3d_row = self._build_text3d_row()
        # Right under the name, where the boceto of #731 put it: the
        # letters are what a text is about, before its paint or layer.
        lay.insertWidget(lay.indexOf(self._def_page) + 1, self._text3d_row)
        # Object flags (a group or component): hide and lock as checkboxes,
        # the way Entity Info shows them. Checking one runs the undo command;
        # as hide/lock deselect their object, the panel empties afterwards.
        flags_row = QHBoxLayout()
        flags_row.setContentsMargins(0, 0, 0, 0)
        self._hidden_check = QCheckBox(tr("Hidden"))
        self._hidden_check.setToolTip(
            tr("Hide this object — it stops drawing and picking until unhidden"))
        self._hidden_check.toggled.connect(self._on_hidden_toggled)
        self._locked_check = QCheckBox(tr("Locked"))
        self._locked_check.setToolTip(
            tr("Lock this object — it stays drawn but cannot be picked or edited"))
        self._locked_check.toggled.connect(self._on_locked_toggled)
        self._soft_check = QCheckBox(tr("Soft"))
        self._soft_check.clicked.connect(self._on_soft_clicked)
        self._flagged = None          # the group/component the flags are showing
        flags_row.addWidget(self._hidden_check)
        flags_row.addWidget(self._locked_check)
        flags_row.addWidget(self._soft_check)
        flags_row.addStretch(1)
        lay.addLayout(flags_row)
        self._selection_actions = QWidget()
        actions = QHBoxLayout(self._selection_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self._visibility_button = QToolButton()
        self._visibility_button.clicked.connect(self._toggle_selection_visibility)
        actions.addWidget(self._visibility_button)
        self._lock_button = QToolButton()
        self._lock_button.clicked.connect(self._toggle_selection_lock)
        actions.addWidget(self._lock_button)
        self._cast_shadows_button = QToolButton()
        self._receive_shadows_button = QToolButton()
        for button, casting in ((self._cast_shadows_button, True),
                                (self._receive_shadows_button, False)):
            button.setCheckable(True)
            button.clicked.connect(
                lambda _checked=False, cast=casting: self._toggle_shadows(cast))
            actions.addWidget(button)
        actions.addStretch()
        lay.addWidget(self._selection_actions)
        self._selection_actions.hide()
        # One caption column, so the name, count and layer fields start
        # at the same x (they sat at three different ones).
        fm = self._layer_caption.fontMetrics()
        cap_w = max(fm.horizontalAdvance(t) for t in (
            tr("Name:"), tr("Instance:"), tr("Definition:"), tr("Sides:"),
            tr("Segments:"), tr("Radius:"), tr("Front:"), tr("Back:"),
            tr("Material:"), tr("Layer:"), tr("Copies:"), tr("Distance:"),
            tr("Total:"), tr("Angle:"), tr("Text:"), tr("Font:"),
            tr("Height:"), tr("Thickness:"), f"{tr('File')}:")) + 4
        for cap in (self._name_caption, self._def_caption,
                    self._seg_caption, self._radius_caption,
                    self._front_caption, self._back_caption,
                    self._mat_caption, self._layer_caption,
                    self._copies_caption, self._step_caption,
                    self._cloud_file_caption, *self._t3d_captions):
            cap.setFixedWidth(cap_w)
        # A steady height. Selecting something used to resize this panel —
        # one line for nothing, two for an edge, four and a layer row for a
        # face — and everything below it (layers, scenes, the materials
        # library) slid up and down with every click (Marco, 23-09, four
        # screenshots). The text keeps room for the four lines a face or a
        # solid shows, and the rows pack together with no gaps (#1521), but
        # the panel never shrinks back on the next click: it keeps the
        # tallest set of rows seen, with the spare room at the bottom (see
        # _update_minimum_height).
        from PySide6.QtGui import QFont, QFontMetrics
        font = QFont(self._label.font())
        font.setPixelSize(12)
        self._label.setMinimumHeight(QFontMetrics(font).lineSpacing() * 4 + 4)
        self._steady = (None, 0)         # (width, tallest height at it)
        lay.addStretch(1)
        self._layer_caption.hide()
        self._layer_box.hide()
        self._first_row.hide()
        self._opening_box.hide()
        self._array_row.hide()
        self._text3d_row.hide()
        self._radius_caption.hide()
        self._radius_box.hide()
        self._front_caption.hide()
        self._front_btn.hide()
        self._back_caption.hide()
        self._back_btn.hide()
        self._mat_caption.hide()
        self._mat_btn.hide()
        self._cloud_row.hide()
        self._hidden_check.hide()
        self._locked_check.hide()
        self._soft_check.hide()
        self._update_minimum_height()

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(max(self.minimumHeight(),
                           self.layout().heightForWidth(self.width())))
        return hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._update_minimum_height()

    def _update_minimum_height(self):
        layout = self.layout()
        # Hidden controls can leave nested row size hints cached until later.
        for i in range(layout.count()):
            child = layout.itemAt(i).layout()
            if child is not None:
                child.invalidate()
        layout.invalidate()
        need = max(0, layout.heightForWidth(self.width()))
        # The rows are remembered, a long text is not: a label of sixty
        # words grows the panel while it is selected, then it comes back to
        # the tallest set of ROWS seen at this width.
        label = self._label
        # Measure the label at the width used by heightForWidth above.
        # Its current geometry may still belong to the previous selection.
        margins = layout.contentsMargins()
        label_width = max(1, self.width() - margins.left() - margins.right())
        extra = max(0, label.heightForWidth(label_width)
                    - label.minimumHeight())
        rows = need - extra
        width, tallest = self._steady
        if width == self.width():
            rows = max(rows, tallest)    # never shrink: nothing below slides
        self._steady = (self.width(), rows)
        self.setMinimumHeight(max(need, rows))

    def refresh(self) -> None:
        sel = list(self._window.viewport.scene.selection)
        self._label.setText(self._styled(self._describe(sel)))
        self._refresh_name(sel)
        self._refresh_segments(sel)
        self._refresh_radius(sel)
        self._refresh_paint(sel)
        self._refresh_material(sel)
        self._first_row.setVisible(self._named is not None
                                   or self._curve is not None)
        self._refresh_cloud(sel)
        self._refresh_layer(sel)
        self._refresh_opening(sel)
        self._refresh_array(sel)
        self._refresh_text3d(sel)
        self._refresh_flags(sel)
        self._refresh_soft(sel)
        self._refresh_selection_actions(sel)
        self._update_minimum_height()

    # ---- Point cloud ----------------------------------------------------------
    def _build_cloud_row(self) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        file_row = QHBoxLayout()
        file_row.setContentsMargins(0, 0, 0, 0)
        self._cloud_file_caption = QLabel(f"{tr('File')}:")
        self._cloud_path = _PathField()
        file_row.addWidget(self._cloud_file_caption)
        file_row.addWidget(self._cloud_path, 1)
        col.addLayout(file_row)
        buttons = FlowLayout(spacing=4)          # wraps in a narrow tray
        self._cloud_reveal = QPushButton(tr("Show in folder"))
        self._cloud_reveal.setToolTip(tr(
            "Open the folder that holds this file, with the file picked out"))
        self._cloud_reveal.clicked.connect(self._on_cloud_reveal)
        # The Site and terrain tab's button, for this very cloud.
        self._cloud_relocate = QPushButton(tr("Relocate…"))
        self._cloud_relocate.setToolTip(tr(
            "Find the file of a linked point cloud that was moved or "
            "renamed, or is on another computer."))
        self._cloud_relocate.clicked.connect(self._on_cloud_relocate)
        buttons.addWidget(self._cloud_reveal)
        buttons.addWidget(self._cloud_relocate)
        col.addLayout(buttons)
        return box

    def _refresh_cloud(self, sel: list) -> None:
        """One LINKED point cloud: its file, «Show in folder» while the
        link has the file open, «Relocate…» while it has not."""
        from georef.copc_cloud import READY
        from georef.pointcloud import CloudBase
        one = (sel[0] if len(sel) == 1 and isinstance(sel[0], CloudBase)
               and sel[0].streamed else None)
        self._cloud = one
        self._links_shown = self._cloud_links()
        self._cloud_row.setVisible(one is not None)
        if one is None:
            return
        self._cloud_path.set_path(one.path)
        ready = one.status == READY
        self._cloud_reveal.setEnabled(ready)
        self._cloud_relocate.setEnabled(not ready)

    def _cloud_links(self) -> tuple:
        """The links of the point clouds selected now, as far as the panel
        shows them — to tell when it no longer does
        (:meth:`follow_cloud_links`). A walk over the document's clouds,
        not over the selection: a few clouds, maybe thousands of faces."""
        scene = getattr(getattr(self._window, "viewport", None), "scene",
                        None)
        if scene is None:
            return ()
        sel = scene.selection
        return tuple((c.uid, getattr(c, "status", None),
                      getattr(c, "path", None), c.point_count)
                     for c in getattr(scene, "point_clouds", None) or ()
                     if c in sel)

    def follow_cloud_links(self) -> None:
        """Say again what a selected point cloud's link is when it changed
        since the panel last said it. The loader finding the file after a
        document opened changes neither the selection nor the document, so
        nothing else refreshes the panel then; Relocate… and its undo do
        change the document, but only at the views' next frame. The Site
        and terrain tab calls this where it mirrors the clouds itself
        (``BaseMapPanel.sync_point_clouds``)."""
        if self._cloud_links() != self._links_shown:
            self.refresh()

    def _on_cloud_reveal(self) -> None:
        """«Show in folder»: Explorer, Finder or the file manager with the
        file picked out — File ▸ Open File Location's own
        (``core.desktop_open.reveal_in_folder``). Only for a file the link
        has OPEN: a path where no file was found, or on another computer of
        the network that the user never pointed at, is never touched —
        asking whether such a path exists logs in to that computer
        (``georef.copc_cloud``, «Network paths»)."""
        from georef.copc_cloud import READY
        cloud = self._cloud
        if cloud is None or cloud.status != READY:
            return
        from core import desktop_open
        desktop_open.reveal_in_folder(cloud.path)

    def _on_cloud_relocate(self) -> None:
        """«Relocate…» for this cloud: the window's own (a file dialog, one
        undo step), as the Site and terrain tab runs it."""
        from georef.copc_cloud import READY
        cloud = self._cloud
        relocate = getattr(self._window, "relocate_point_cloud", None)
        if cloud is None or cloud.status == READY or not callable(relocate):
            return
        relocate(cloud)
        self.follow_cloud_links()

    # ---- 3D text --------------------------------------------------------------
    def _build_text3d_row(self) -> QWidget:
        from PySide6.QtWidgets import (QComboBox, QFontComboBox, QGridLayout,
                                       QHBoxLayout, QLineEdit)
        from views.length_field import LengthSpinBox
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        captions = [QLabel(tr(t)) for t in ("Text:", "Font:", "Height:",
                                            "Thickness:")]
        self._t3d_captions = captions
        self._t3d_text = QLineEdit()
        self._t3d_text.setToolTip(tr(
            "The letters of this 3D text — Enter lays them out again"))
        self._t3d_text.editingFinished.connect(self._on_text3d_text)
        self._t3d_font = QFontComboBox()
        # The font list's widest name must not widen the panel (245 px).
        self._t3d_font.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._t3d_font.setMinimumContentsLength(6)
        self._t3d_font.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        # ``activated``, not ``currentFontChanged``: arrowing through the
        # closed list must not lay the letters out at every step.
        self._t3d_font.activated.connect(self._on_text3d_font)
        style_row = QHBoxLayout()
        style_row.setContentsMargins(0, 0, 0, 0)
        self._t3d_bold = QCheckBox(tr("Bold"))
        self._t3d_bold.toggled.connect(
            lambda on: self._edit_text3d({"bold": bool(on)}))
        self._t3d_italic = QCheckBox(tr("Italic"))
        self._t3d_italic.toggled.connect(
            lambda on: self._edit_text3d({"italic": bool(on)}))
        style_row.addWidget(self._t3d_bold)
        style_row.addWidget(self._t3d_italic)
        style_row.addStretch(1)
        self._t3d_height = LengthSpinBox(minimum=0.001, maximum=1000.0)
        self._t3d_height.setKeyboardTracking(False)   # one layout per entry
        self._t3d_height.valueChanged.connect(
            lambda v: self._edit_text3d({"height": float(v)}))
        self._t3d_depth = LengthSpinBox(minimum=0.0, maximum=1000.0)
        self._t3d_depth.setKeyboardTracking(False)
        self._t3d_depth.setToolTip(tr("0 leaves flat faces (no extrusion)"))
        self._t3d_depth.valueChanged.connect(
            lambda v: self._edit_text3d({"thickness": float(v)}))
        grid.addWidget(captions[0], 0, 0)
        grid.addWidget(self._t3d_text, 0, 1)
        grid.addWidget(captions[1], 1, 0)
        grid.addWidget(self._t3d_font, 1, 1)
        # Under the captions too: beside them, two long words (Russian) made
        # the panel wider than its 245 px.
        grid.addLayout(style_row, 2, 0, 1, 2)
        grid.addWidget(captions[2], 3, 0)
        grid.addWidget(self._t3d_height, 3, 1)
        grid.addWidget(captions[3], 4, 0)
        grid.addWidget(self._t3d_depth, 4, 1)
        grid.setColumnStretch(1, 1)
        return box

    def _text3d_of(self, sel: list):
        """The one 3D text the selection is — the text itself, or a letter
        picked inside it while it is open — else ``None``."""
        if not (len(sel) == 1 and isinstance(sel[0], Group)):
            return None
        if getattr(sel[0], "text3d", None):
            return sel[0]
        finder = getattr(self._window, "_selected_text3d", None)
        return finder() if callable(finder) else None

    def _refresh_text3d(self, sel: list) -> None:
        from PySide6.QtGui import QFont
        from core.text3d import text_is_pristine
        text = self._text3d_of(sel)
        changed = text is not self._text3d
        self._text3d = text
        self._text3d_row.setVisible(text is not None)
        if text is None:
            return
        rec = text.text3d
        editable = text_is_pristine(text)
        self._text3d_row.setEnabled(editable)
        self._text3d_row.setToolTip("" if editable else tr(
            "This text's letters were edited by hand, so it can no "
            "longer be regenerated as text."))
        self._updating = True
        try:
            if changed or not self._t3d_text.hasFocus():
                self._t3d_text.setText(rec.get("text", ""))
            if rec.get("font"):
                self._t3d_font.setCurrentFont(QFont(rec["font"]))
            self._t3d_bold.setChecked(bool(rec.get("bold", True)))
            self._t3d_italic.setChecked(bool(rec.get("italic", False)))
            self._t3d_height.setValue(float(rec.get("height", 0.25)))
            self._t3d_depth.setValue(float(rec.get("thickness", 0.05)))
        finally:
            self._updating = False

    def _edit_text3d(self, changes: dict) -> None:
        """Lay the text out again with ``changes`` over its parameters —
        one undo step, the same command as the dialog's."""
        if self._updating or self._text3d is None:
            return
        from core.text3d import TEXT_KEYS, text_params
        rec = self._text3d.text3d or {}
        old = {k: rec.get(k) for k in TEXT_KEYS}
        params = text_params(**{**{k: v for k, v in old.items()
                                   if v is not None}, **changes})
        if params != old:
            apply = getattr(self._window, "apply_text3d", None)
            if callable(apply):
                apply(self._text3d, params)
        self.refresh()

    def _on_text3d_text(self) -> None:
        text = self._t3d_text.text().strip()
        if not text:                     # blank: keep the letters there are
            self.refresh()
            return
        self._edit_text3d({"text": text})

    def _on_text3d_font(self, _index: int) -> None:
        self._edit_text3d({"font": self._t3d_font.currentFont().family()})

    # ---- Live array ---------------------------------------------------------
    def _build_array_row(self) -> QWidget:
        from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox,
                                       QGridLayout, QSpinBox, QStackedWidget)
        from core.array import MAX_COPIES
        from views.length_field import LengthSpinBox
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        self._copies_caption = QLabel(tr("Copies:"))
        self._copies_box = QSpinBox()
        self._copies_box.setRange(1, MAX_COPIES)
        self._copies_box.setKeyboardTracking(False)   # one layout per entry
        self._copies_box.setToolTip(tr(
            "How many copies the array has, the original not counted — "
            "they are laid out again from the original"))
        self._copies_box.valueChanged.connect(self._on_array_copies)
        self._mode_box = QComboBox()
        self._mode_box.addItem(tr("Repeat"), "x")
        self._mode_box.addItem(tr("Divide"), "/")
        self._mode_box.setToolTip(tr(
            "Repeat: every copy one step further (3x). Divide: the copies "
            "share the step out (/3)"))
        self._mode_box.currentIndexChanged.connect(self._on_array_mode)
        self._step_caption = QLabel(tr("Distance:"))
        self._distance_box = LengthSpinBox(minimum=0.0001, maximum=100000.0)
        self._distance_box.setKeyboardTracking(False)
        self._distance_box.valueChanged.connect(self._on_array_distance)
        self._angle_box = QDoubleSpinBox()
        self._angle_box.setRange(-360.0, 360.0)
        self._angle_box.setDecimals(2)
        self._angle_box.setSuffix("°")
        self._angle_box.setKeyboardTracking(False)
        self._angle_box.valueChanged.connect(self._on_array_angle)
        self._step_stack = QStackedWidget()
        self._step_stack.addWidget(self._distance_box)
        self._step_stack.addWidget(self._angle_box)
        self._step_stack.setSizePolicy(QSizePolicy.Preferred,
                                       QSizePolicy.Fixed)
        grid.addWidget(self._copies_caption, 0, 0)
        grid.addWidget(self._copies_box, 0, 1)
        grid.addWidget(self._mode_box, 0, 2)
        grid.addWidget(self._step_caption, 1, 0)
        grid.addWidget(self._step_stack, 1, 1, 1, 2)
        # A polar array all the way round: «8 posts around» without doing
        # 360 ÷ 8 by hand (2026-11-25: «no entendí cómo hacerlo»).
        self._full_turn_box = QCheckBox(tr("Full turn"))
        self._full_turn_box.setToolTip(tr(
            "Spreads the original and its copies evenly all the way round "
            "(360°)"))
        self._full_turn_box.toggled.connect(self._on_array_full_turn)
        # The count above leaves the original out; this says the total.
        self._array_total = QLabel()
        grid.addWidget(self._full_turn_box, 2, 1)
        grid.addWidget(self._array_total, 2, 2)
        grid.setColumnStretch(2, 1)
        return box

    def _refresh_array(self, sel: list) -> None:
        from core.array import (can_edit, copies_of, is_full_turn,
                                removed_copies, sources_of)
        one = sel[0] if len(sel) == 1 and isinstance(sel[0], Group) else None
        self._array = one if one is not None and can_edit(one) else None
        self._array_row.setVisible(self._array is not None)
        if self._array is None:
            return
        rec = self._array.array
        rotate = rec.get("kind") == "rotate"
        divide = rec.get("mode") == "/"
        full = rotate and is_full_turn(rec)
        self._updating = True
        try:
            count = int(rec.get("count", 1))
            self._copies_box.setValue(count)
            # What is there, not what the recipe says: copies deleted by
            # hand inside the array are counted out.
            there = len(sources_of(self._array)) + len(copies_of(self._array))
            removed = removed_copies(self._array)
            if removed:
                self._array_total.setText(
                    tr("{n} in all, {m} removed").format(n=there, m=removed))
                self._array_total.setToolTip(tr(
                    "Changing a field lays every copy out again, the removed "
                    "ones too"))
            else:
                self._array_total.setText(tr("{n} in all").format(n=there))
                self._array_total.setToolTip("")
            self._mode_box.setCurrentIndex(1 if divide else 0)
            self._mode_box.setEnabled(not full)
            self._step_stack.setCurrentIndex(1 if rotate else 0)
            self._full_turn_box.setVisible(rotate)
            self._full_turn_box.setChecked(full)
            if rotate:
                self._step_caption.setText(tr("Angle:"))
                self._angle_box.setValue(float(rec.get("angle") or 0.0))
                self._angle_box.setEnabled(not full)
                self._angle_box.setToolTip(
                    tr("The whole angle the copies share")
                    if divide else tr("The angle from one copy to the next"))
            else:
                self._step_caption.setText(tr("Total:") if divide
                                           else tr("Distance:"))
                step = QVector3D(*[float(v) for v in rec.get("step")
                                   or (0, 0, 0)])
                self._distance_box.setValue(step.length())
                self._distance_box.setToolTip(
                    tr("The whole distance the copies share")
                    if divide else
                    tr("The distance from one copy to the next"))
        finally:
            self._updating = False

    def _edit_array(self, changes: dict) -> None:
        if self._updating or self._array is None:
            return
        from core.array import EditArrayCommand
        vp = self._window.viewport
        vp.history.execute(EditArrayCommand(self._array, changes))
        vp.update()
        self.refresh()

    def _on_array_copies(self, n: int) -> None:
        if self._array is not None and n != self._array.array.get("count"):
            self._edit_array({"count": int(n)})

    def _on_array_mode(self, _index: int) -> None:
        mode = self._mode_box.currentData()
        if self._array is not None and mode != self._array.array.get("mode"):
            self._edit_array({"mode": mode})

    def _on_array_distance(self, value: float) -> None:
        if self._array is None:
            return
        step = QVector3D(*[float(v) for v in self._array.array.get("step")
                           or (0, 0, 0)])
        if step.length() < 1e-12 or abs(step.length() - value) < 1e-9:
            return
        new = step.normalized() * float(value)
        self._edit_array({"step": [new.x(), new.y(), new.z()]})

    def _on_array_angle(self, value: float) -> None:
        if self._array is None:
            return
        if abs(float(self._array.array.get("angle") or 0.0) - value) < 1e-9:
            return
        self._edit_array({"angle": float(value)})

    def _on_array_full_turn(self, on: bool) -> None:
        """On: the copies share the whole circle, the way they turned.
        Off: they stay where they are, as a repeat of the angle between
        two of them — nothing jumps."""
        if self._updating or self._array is None:
            return
        rec = self._array.array
        sign = -1.0 if float(rec.get("angle") or 0.0) < 0 else 1.0
        if on:
            self._edit_array({"mode": "/", "angle": 360.0 * sign})
        else:
            count = max(1, int(rec.get("count", 1)))
            self._edit_array({"mode": "x",
                              "angle": 360.0 * sign / (count + 1)})

    def _refresh_selection_actions(self, selection) -> None:
        from core.history import _is_hidden
        from views.outliner import mark_icon

        hideable = [e for e in selection if isinstance(e, (Edge, Face, Group))]
        groups = [e for e in selection if isinstance(e, Group)]
        self._selection_actions.setVisible(bool(hideable))
        single_group = len(selection) == 1 and bool(groups)
        self._visibility_button.setVisible(bool(hideable) and not single_group)
        hidden = bool(hideable) and all(_is_hidden(e) for e in hideable)
        self._visibility_button.setIcon(mark_icon("eye_off" if hidden else "eye"))
        tip = tr("Show selection") if hidden else tr("Hide selection")
        self._visibility_button.setToolTip(tip)
        self._visibility_button.setAccessibleName(tip)
        self._lock_button.setVisible(bool(groups) and not single_group)
        locked = any(g.locked for g in groups)
        self._lock_button.setIcon(mark_icon("lock" if locked else "lock_open"))
        tip = tr("Unlock selected objects") if locked else tr("Lock selected objects")
        self._lock_button.setToolTip(tip)
        self._lock_button.setAccessibleName(tip)

        from views.icons import _ink, icon_resolutions, tool_icon
        # The two shadow icons are drawn once per theme ink and screen
        # scale, not on every refresh: an Undo refreshes the panel twice,
        # and drawing them each time cost ~3 ms per Undo (18-12).
        icon_key = (_ink().rgba(), icon_resolutions())
        redraw = getattr(self, "_shadow_icon_key", None) != icon_key
        self._shadow_icon_key = icon_key
        for button, field, icon, enable, disable in (
            (self._cast_shadows_button, "casts_shadows", "shadows",
             tr("Cast shadows"), tr("Don't cast shadows")),
            (self._receive_shadows_button, "receives_shadows", "receive_shadows",
             tr("Receive shadows"), tr("Don't receive shadows")),
        ):
            enabled = bool(groups) and all(getattr(g, field) for g in groups)
            button.setVisible(bool(groups))
            button.setChecked(enabled)
            if redraw:
                button.setIcon(tool_icon(icon))
            button.setToolTip(disable if enabled else enable)
            button.setAccessibleName(disable if enabled else enable)

    def _toggle_shadows(self, casting: bool) -> None:
        from core.history import GroupShadowCommand

        viewport = self._window.viewport
        groups = [g for g in viewport.scene.selection if isinstance(g, Group)]
        if not groups:
            return
        field = "casts_shadows" if casting else "receives_shadows"
        enabled = not all(getattr(g, field) for g in groups)
        viewport.history.execute(GroupShadowCommand(
            groups, casting=casting, enabled=enabled))
        self._refresh_selection_actions(viewport.scene.selection)
        viewport.update()

    def _toggle_selection_visibility(self) -> None:
        from core.history import _is_hidden

        selection = self._window.viewport.scene.selection
        targets = [e for e in selection if isinstance(e, (Edge, Face, Group))]
        if targets and all(_is_hidden(e) for e in targets):
            self._window._on_unhide_selected()
        elif targets:
            self._window._on_hide()

    def _toggle_selection_lock(self) -> None:
        from core.history import LockCommand

        viewport = self._window.viewport
        groups = [g for g in viewport.scene.selection if isinstance(g, Group)]
        if any(g.locked for g in groups):
            viewport.history.execute(LockCommand(groups, False))
            viewport.update()
        elif groups:
            self._window._lock_groups(groups)

    # ---- Cut opening --------------------------------------------------------
    def _refresh_opening(self, sel: list) -> None:
        from core.openings import cutting_targets, wants_opening
        targets = cutting_targets(self._window.viewport.scene, sel)
        self._opening_box.setVisible(bool(targets))
        if not targets:
            return
        self._updating = True
        try:
            self._opening_box.setChecked(
                all(wants_opening(g) for g in targets))
        finally:
            self._updating = False

    def _on_opening_toggled(self, on: bool) -> None:
        if self._updating:
            return
        setter = getattr(self._window, "set_cut_opening", None)
        if callable(setter):
            setter(bool(on))

    # ---- Name field ---------------------------------------------------------
    def _refresh_name(self, sel: list) -> None:
        one = (sel[0] if len(sel) == 1
               and isinstance(sel[0], (Group, SectionPlane)) else None)
        changed = one is not self._named
        self._named = one
        component = isinstance(one, Group) and one.is_component()
        self._def_page.setVisible(component)
        section = isinstance(one, SectionPlane)
        self._symbol_caption.setVisible(section)
        self._symbol_edit.setVisible(section)
        if one is None:
            return
        self._first_row.setCurrentIndex(0)
        # A component's copy has a name of its own and its definition's.
        self._name_caption.setText(tr("Instance:") if component
                                   else tr("Name:"))
        self._name_edit.setToolTip(
            tr("Name") if section else
            tr("The name of this copy alone — Enter keeps it")
            if component else
            tr("The name of the selected group or component — Enter keeps it"))
        # Not while typing into it — unless the selection moved on.
        if (changed or not self._name_edit.hasFocus()
                or (section and not self._name_edit.isModified())):
            self._name_edit.setText(one.name or "")
        if section and (changed or not self._symbol_edit.hasFocus()
                        or not self._symbol_edit.isModified()):
            self._symbol_edit.setText(one.symbol or "")
        if component and (changed or not self._def_edit.hasFocus()):
            from core.group import definition_name
            self._def_edit.setText(definition_name(one))

    def _on_definition_edited(self) -> None:
        group = self._named
        if group is None or not group.is_component():
            return
        from core.group import definition_name
        renamer = getattr(self._window, "rename_definition", None)
        if not callable(renamer) or not renamer(group, self._def_edit.text()):
            self._def_edit.setText(definition_name(group))   # empty: keep it
            return
        self._window.viewport.update()
        self.refresh()

    def _on_name_edited(self) -> None:
        group = self._named
        if group is None:
            return
        if isinstance(group, SectionPlane):
            self._on_section_field_edited("name", self._name_edit)
            return
        name = self._name_edit.text().strip()
        if not name or name == (group.name or ""):
            self._name_edit.setText(group.name or "")    # empty: keep it
            return
        from core.history import RenameGroupCommand
        self._window.viewport.history.execute(RenameGroupCommand(group, name))
        self._window.viewport.update()

    def _on_symbol_edited(self) -> None:
        self._on_section_field_edited("symbol", self._symbol_edit)

    def _on_section_field_edited(self, field: str, edit: QLineEdit) -> None:
        plane = self._named
        vp = self._window.viewport
        if (not isinstance(plane, SectionPlane)
                or vp.scene.selection != {plane}):
            return
        value = edit.text().strip()
        old = getattr(plane, field) or ""
        edit.setModified(False)
        if not value or value == old:
            edit.setText(old)
            return
        from core.history import RenameSectionPlaneCommand
        name = value if field == "name" else plane.name
        symbol = value if field == "symbol" else plane.symbol
        vp.history.execute(RenameSectionPlaneCommand(plane, name, symbol))
        if vp.history.last_error:
            self._window.statusBar().showMessage(vp.history.last_error, 5000)
        vp.notify_scene_changed()
        self.refresh()

    # ---- Segments field -----------------------------------------------------
    def _refresh_segments(self, sel: list) -> None:
        """One curve selected (its edges, all sharing one curve id) that
        reads back as a regular circle, arc or polygon."""
        from core.curve_segments import MAX_SEGMENTS, read_curve
        self._curve = None
        ids = {getattr(e, "curve", None) if isinstance(e, Edge) else None
               for e in sel}
        if len(ids) != 1 or None in ids:
            return
        mesh = self._window.viewport.scene.mesh
        shape = read_curve(mesh, sel[0])
        if shape is None or len(sel) != shape.segments:
            return
        self._curve = (sel[0], shape)
        self._first_row.setCurrentIndex(1)
        # «Sides» for a closed shape, as the Circle and Polygon tools
        # count them; «Segments» for an arc, as the Arc tool does.
        self._seg_caption.setText(tr("Sides:") if shape.closed
                                  else tr("Segments:"))
        self._seg_box.setEnabled(shape.flat)
        self._seg_box.setToolTip(
            tr("How many straight pieces the curve is made of — "
               "it is rebuilt in place")
            if shape.flat else
            tr("Only for a flat curve: this one also bounds faces out of "
               "its plane, such as the side of a pushed cylinder"))
        self._updating = True
        try:
            self._seg_box.setRange(shape.minimum, MAX_SEGMENTS)
            self._seg_box.setValue(shape.segments)
        finally:
            self._updating = False

    def _on_segments_picked(self, n: int) -> None:
        if self._updating or self._curve is None:
            return
        edge, shape = self._curve
        if n == shape.segments:
            return
        from core.curve_segments import ResegmentCurveCommand
        vp = self._window.viewport
        vp.history.execute(ResegmentCurveCommand(edge, n))
        vp.update()
        if getattr(vp.history, "last_rejected", None):
            self._window.statusBar().showMessage(
                tr("This curve cannot be rebuilt"), 2500)
        self.refresh()

    # ---- Radius field -------------------------------------------------------
    def _refresh_radius(self, sel: list) -> None:
        from core.guide import GuideCircle

        self._guide_circle = (sel[0] if len(sel) == 1
                              and isinstance(sel[0], GuideCircle) else None)
        curve = self._curve
        show = curve is not None or self._guide_circle is not None
        self._radius_caption.setVisible(show)
        self._radius_box.setVisible(show)
        if not show:
            return
        self._updating = True
        try:
            if self._guide_circle is not None:
                self._radius_box.setRange(1e-9, max(100000.0, self._guide_circle.radius))
                self._radius_box.setEnabled(True)
                self._radius_box.setToolTip(tr("The radius of this guide circle"))
                self._radius_box.setValue(self._guide_circle.radius)
            else:
                _edge, shape = curve
                self._radius_box.setRange(0.001, 100000.0)
                self._radius_box.setEnabled(shape.flat or shape.closed)
                self._radius_box.setToolTip(
                    tr("The radius of this curve — its connected geometry follows")
                    if shape.flat or shape.closed else
                    tr("Only for a flat arc"))
                self._radius_box.setValue(shape.radius)
        finally:
            self._updating = False

    def _on_radius_picked(self, radius: float) -> None:
        if self._updating:
            return
        if self._guide_circle is not None:
            if radius != self._guide_circle.radius:
                from core.history import SetGuideCircleRadiusCommand
                vp = self._window.viewport
                vp.history.execute(SetGuideCircleRadiusCommand(
                    self._guide_circle, radius))
                vp.notify_scene_changed()
                vp.update()
                self.refresh()
            return
        if self._curve is None:
            return
        edge, shape = self._curve
        if abs(radius - shape.radius) < 1e-9:
            return
        from core.curve_segments import RescaleCurveRadiusCommand
        vp = self._window.viewport
        vp.history.execute(RescaleCurveRadiusCommand(edge, radius))
        vp.notify_scene_changed()
        vp.update()
        if getattr(vp.history, "last_rejected", None):
            self._window.statusBar().showMessage(
                tr("This curve cannot be rescaled"), 2500)
        elif vp.history.last_error:
            self._window.statusBar().showMessage(vp.history.last_error, 5000)
        self.refresh()

    # ---- Materials (face front/back, and a group's container paint) ---------
    @staticmethod
    def _set_swatch(btn, color=None, texture=None) -> None:
        path = (texture or {}).get("path")
        pm = _texture_pixmap(path) if path else None
        if pm is None:
            pm = _default_pixmap() if color is None else _color_pixmap(color)
        btn.setIcon(QIcon(pm))
        btn.setIconSize(QSize(_SWATCH, _SWATCH))

    def _named_materials(self):
        """The document's named materials — the Materials tab's list."""
        scene = self._window.viewport.scene
        return [mat for _name, mat in sorted(scene.materials.items())]

    @staticmethod
    def _texture_paint(attrs):
        texture = (attrs or {}).get("texture") or {}
        if not texture.get("path"):
            return None
        paint = {key: attrs[key] for key in ("mat", "color", "opacity")
                 if attrs.get(key) is not None}
        paint["texture"] = {key: value for key, value in texture.items()
                            if key != "uvw"}
        if "color" in paint:
            paint["color"] = tuple(paint["color"])
        return paint

    def _model_texture_paints(self):
        from core.group import iter_placements
        from core.mesh import face_attrs

        scene = self._window.viewport.scene
        meshes = [scene.loose_mesh, scene.mesh]
        seen_meshes = set()
        for top in scene.groups:
            for group, _matrix in iter_placements(top):
                paint = self._texture_paint(group.material)
                if paint:
                    yield paint
                meshes.append(group.mesh)
        for mesh in meshes:
            if id(mesh) in seen_meshes:
                continue
            seen_meshes.add(id(mesh))
            for attrs in face_attrs(mesh):
                for side in (attrs, attrs.get("back")):
                    if not isinstance(side, dict):
                        continue
                    paint = self._texture_paint(side)
                    if paint:
                        yield paint

    def _add_material_actions(self, menu, current_name, on_mat, on_default,
                              same_as_front=False, is_default=False,
                              current_paint=None) -> None:
        texture_paints = []
        labels = set()
        selected_texture = self._texture_paint(current_paint)
        for mat in self._named_materials():
            path = (mat.texture or {}).get("path")
            pm = _texture_pixmap(path) if path else None
            if pm is None and mat.color is not None:
                pm = _color_pixmap(mat.color)
            icon = QIcon(pm) if pm is not None else QIcon()
            act = menu.addAction(icon, mat.name)
            act.setCheckable(True)
            paint = self._texture_paint(mat.face_attrs())
            act.setChecked(mat.name == current_name
                           and (selected_texture is None
                                or paint == selected_texture))
            act.triggered.connect(lambda _c=False, m=mat: on_mat(m))
            labels.add(mat.name)
            if paint:
                texture_paints.append(paint)
        for paint in self._model_texture_paints():
            if paint in texture_paints:
                continue
            texture_paints.append(paint)
            path = paint["texture"]["path"]
            label = paint.get("mat") or Path(path).stem
            base, suffix = label, 2
            while label in labels:
                label = f"{base} ({suffix})"
                suffix += 1
            labels.add(label)
            pm = _texture_pixmap(path)
            act = menu.addAction(QIcon(pm) if pm is not None else QIcon(), label)
            act.setCheckable(True)
            act.setChecked(paint == selected_texture)
            act.triggered.connect(lambda _c=False, p=paint: on_mat(p))
        if menu.actions():
            menu.addSeparator()
        if same_as_front:
            act = menu.addAction(tr("Same as front"))
            act.setCheckable(True)
            act.setChecked(current_name == "__same__")
            act.triggered.connect(lambda _c=False: on_mat(None, same=True))
        act = menu.addAction(tr("Default material"))
        act.setCheckable(True)
        act.setChecked(is_default)
        act.triggered.connect(lambda _c=False: on_default())

    def _refresh_material(self, sel: list) -> None:
        one = sel[0] if len(sel) == 1 and isinstance(sel[0], Group) else None
        self._material_group = one
        show = one is not None
        self._mat_caption.setVisible(show)
        self._mat_btn.setVisible(show)
        if one is None:
            return
        material = one.material or {}
        name = material.get("mat")
        color = material.get("color")
        texture = material.get("texture") or {}
        if color is None and name:
            mat = self._window.viewport.scene.materials.get(name)
            if mat is not None:
                color = mat.color
                if not texture:
                    texture = mat.texture or {}
        self._set_swatch(self._mat_btn, color, texture)
        path = texture.get("path")
        self._mat_btn.setToolTip(
            name or (Path(path).stem if path else tr("Color") if color is not None
                     else tr("Default material — click to paint")))

    def _refresh_paint(self, sel: list) -> None:
        from core.style import DEFAULT_BACK_COLOR
        self._paint_faces = [e for e in sel if isinstance(e, Face)]
        show = bool(self._paint_faces)
        self._front_caption.setVisible(show)
        self._front_btn.setVisible(show)
        self._back_caption.setVisible(show)
        self._back_btn.setVisible(show)
        if not show:
            return
        for side, btn in (("front", self._front_btn), ("back", self._back_btn)):
            keys = [self._face_material_identity(face, side)
                    for face in self._paint_faces]
            if any(key != keys[0] for key in keys[1:]):
                btn.setIcon(QIcon())
                btn.setText("?")
                btn.setToolTip(tr("Several materials"))
                continue
            attrs = self._paint_faces[0].attrs
            back = attrs.get("back")
            paint = self._face_side_paint(self._paint_faces[0], side) or {}
            color = paint.get("color")
            if side == "back" and isinstance(back, dict) and back and color is None:
                color = DEFAULT_BACK_COLOR
            btn.setText("")
            self._set_swatch(btn, color, paint.get("texture"))
            if side == "back" and all(
                    self._face_side_paint(face, side) is face.attrs
                    for face in self._paint_faces):
                btn.setToolTip(tr("Same as front"))
            else:
                hint = (tr("Paint the front of this face") if side == "front"
                        else tr("Back painted — click to change")
                        if isinstance(back, dict)
                        else tr("Paint the back of this face"))
                btn.setToolTip(paint.get("mat") or hint)

    @staticmethod
    def _face_side_paint(face, side):
        from core.materials import back_is_default

        attrs = face.attrs
        if side == "front":
            return attrs
        back = attrs.get("back")
        if isinstance(back, dict) and back:
            return back
        return None if back_is_default(attrs) else attrs

    @classmethod
    def _face_material_identity(cls, face, side):
        attrs = cls._face_side_paint(face, side)
        if attrs is None:
            return ("default back",)
        name = attrs.get("mat")
        if name:
            return ("named", name)
        color = attrs.get("color")
        texture = attrs.get("texture")
        if color is None and not texture and attrs.get("opacity") is None:
            return ("default front",)
        texture = ({k: v for k, v in texture.items() if k != "uvw"}
                   if texture else None)
        return ("paint", tuple(color) if color is not None else None,
                texture, attrs.get("opacity"))

    def _apply_face_material(self, faces, side, mat, *, same=False) -> None:
        from core.history import (
            CompoundCommand, SetFaceBackCommand, SetFaceColorCommand,
            SetFaceMaterialTagCommand, SetFaceOpacityCommand,
            SetFaceTextureCommand)
        vp = self._window.viewport
        paint = (mat if isinstance(mat, dict)
                 else mat.face_attrs() if mat is not None else None)
        if side == "back":
            if same:
                vp.history.execute(SetFaceBackCommand(faces, True))
            elif mat is None:
                vp.history.execute(SetFaceBackCommand(faces, None))
            else:
                vp.history.execute(SetFaceBackCommand(faces, paint))
        else:
            if mat is None:
                vp.history.execute(CompoundCommand([
                    SetFaceColorCommand(faces, None),
                    SetFaceTextureCommand(faces, None),
                    SetFaceOpacityCommand(faces, None),
                    SetFaceMaterialTagCommand(faces, None),
                ]))
            else:
                vp.history.execute(CompoundCommand([
                    SetFaceColorCommand(faces, paint.get("color")),
                    SetFaceTextureCommand(faces, paint.get("texture")),
                    SetFaceOpacityCommand(faces, paint.get("opacity")),
                    SetFaceMaterialTagCommand(
                        faces, paint.get("mat"),
                        None if isinstance(mat, dict) else mat),
                ]))
        vp.notify_scene_changed()
        vp.update()
        if vp.history.last_error:
            self._window.statusBar().showMessage(vp.history.last_error, 5000)
        self.refresh()

    def _on_pick_front(self) -> None:
        faces = self._paint_faces
        if not faces:
            return
        from PySide6.QtGui import QCursor
        identities = [self._face_material_identity(face, "front") for face in faces]
        same = all(key == identities[0] for key in identities[1:])
        current = faces[0].attrs.get("mat") if same else None
        is_default = same and identities[0] == ("default front",)
        menu = QMenu(self)
        self._add_material_actions(
            menu, current,
            lambda m, same=False: self._apply_face_material(faces, "front", m,
                                                            same=same),
            lambda: self._apply_face_material(faces, "front", None),
            is_default=is_default, current_paint=faces[0].attrs if same else None)
        menu.exec(QCursor.pos())

    def _on_pick_back(self) -> None:
        faces = self._paint_faces
        if not faces:
            return
        from PySide6.QtGui import QCursor
        backs = [face.attrs.get("back") for face in faces]
        identities = [self._face_material_identity(face, "back") for face in faces]
        same = all(key == identities[0] for key in identities[1:])
        if all(back is True for back in backs):
            current = "__same__"
        elif same and all(isinstance(back, dict) for back in backs):
            current = backs[0].get("mat")
        else:
            current = None
        is_default = all(back is not True and not isinstance(back, dict)
                         for back in backs)
        menu = QMenu(self)
        self._add_material_actions(
            menu, current,
            lambda m, same=False: self._apply_face_material(faces, "back", m,
                                                            same=same),
            lambda: self._apply_face_material(faces, "back", None),
            same_as_front=True, is_default=is_default,
            current_paint=backs[0] if same and isinstance(backs[0], dict) else None)
        menu.exec(QCursor.pos())

    def _apply_group_material(self, group, mat) -> None:
        from core.history import SetGroupMaterialCommand
        vp = self._window.viewport
        paint = (mat if isinstance(mat, dict)
                 else mat.face_attrs() if mat is not None else None)
        vp.history.execute(SetGroupMaterialCommand(
            group, paint))
        vp.update()
        self.refresh()

    def _on_pick_group_material(self) -> None:
        group = self._material_group
        if group is None:
            return
        from PySide6.QtGui import QCursor
        material = group.material or {}
        current = material.get("mat")
        is_default = (current is None and material.get("color") is None
                      and not material.get("texture"))
        menu = QMenu(self)
        self._add_material_actions(
            menu, current,
            lambda m, same=False: self._apply_group_material(group, m),
            lambda: self._apply_group_material(group, None),
            is_default=is_default, current_paint=material)
        menu.exec(QCursor.pos())

    # ---- Layer field --------------------------------------------------------
    def _refresh_layer(self, sel: list) -> None:
        from core.layers import layer_of, taggable
        tagged = taggable(sel)
        show = bool(tagged)
        self._layer_caption.setVisible(show)
        self._layer_box.setVisible(show)
        if not show:
            return
        scene = self._window.viewport.scene
        names = [ly.name for ly in scene.layers]
        current = {layer_of(e) for e in tagged}
        self._updating = True
        try:
            self._layer_box.clear()
            if len(current) > 1:
                # A mixed selection reads as such; picking a layer moves
                # everything onto it.
                self._layer_box.addItem(tr("(several)"), None)
            for name in names:
                self._layer_box.addItem(name, name)
            if len(current) == 1:
                idx = self._layer_box.findData(next(iter(current)))
                self._layer_box.setCurrentIndex(max(idx, 0))
            else:
                self._layer_box.setCurrentIndex(0)
        finally:
            self._updating = False

    def _on_layer_picked(self, _index: int) -> None:
        if self._updating:
            return
        name = self._layer_box.currentData()
        if not name:
            return
        from core.history import AssignLayerCommand
        from core.layers import layer_of, taggable
        scene = self._window.viewport.scene
        targets = [e for e in taggable(scene.selection)
                   if layer_of(e) != name]
        if not targets:
            return
        self._window.viewport.history.execute(AssignLayerCommand(targets, name))
        self._window.viewport.update()
        self._window.statusBar().showMessage(
            tr("{n} entities moved to '{layer}'", n=len(targets), layer=name),
            2500)

    # ---- Object flags (Hidden / Locked) -------------------------------------
    def _refresh_flags(self, sel: list) -> None:
        one = sel[0] if len(sel) == 1 and isinstance(sel[0], Group) else None
        self._flagged = one
        show = one is not None
        self._hidden_check.setVisible(show)
        self._locked_check.setVisible(show)
        if one is None:
            return
        self._updating = True
        try:
            self._hidden_check.setChecked(bool(one.hidden))
            self._locked_check.setChecked(bool(one.locked))
        finally:
            self._updating = False

    def _on_hidden_toggled(self, hidden: bool) -> None:
        if self._updating or self._flagged is None:
            return
        from core.history import HideCommand
        vp = self._window.viewport
        vp.history.execute(HideCommand([self._flagged], hidden=hidden))
        vp.update()
        self.refresh()

    def _on_locked_toggled(self, locked: bool) -> None:
        if self._updating or self._flagged is None:
            return
        from core.history import LockCommand
        vp = self._window.viewport
        vp.history.execute(LockCommand([self._flagged], locked=locked))
        vp.update()
        self.refresh()

    def _refresh_soft(self, sel: list) -> None:
        edges = [edge for edge in sel if isinstance(edge, Edge)]
        self._soft_check.setVisible(bool(edges))
        if not edges:
            return
        states = {bool(edge.soft) for edge in edges}
        mixed = len(states) > 1
        self._soft_check.setTristate(mixed)
        self._soft_check.setCheckState(
            Qt.PartiallyChecked if mixed
            else Qt.Checked if True in states else Qt.Unchecked)

    def _on_soft_clicked(self, soft: bool) -> None:
        from core.history import SetEdgeSoftCommand

        vp = self._window.viewport
        targets = [edge for edge in vp.scene.selection
                   if isinstance(edge, Edge) and bool(edge.soft) != soft]
        if targets:
            vp.history.execute(SetEdgeSoftCommand(targets, soft=soft))
            vp.notify_scene_changed()
            if vp.history.last_error:
                self._window.statusBar().showMessage(vp.history.last_error, 5000)
        self.refresh()

    #: Past this many selected entities the totals are left out (#274).
    TOTALS_UP_TO = 20000

    def _describe(self, sel: list) -> str:
        from core.guide import Guide, GuideCircle
        from core.image_plane import ImagePlane
        from core.section import SectionPlane
        from core.textlabel import TextLabel
        from georef.pointcloud import CloudBase
        if not sel:
            return tr("Nothing selected")
        if len(sel) == 1:
            e = sel[0]
            if isinstance(e, Face):
                return self._describe_face(e)
            if isinstance(e, Edge):
                return (f"<b>{tr('Edge')}</b><br>"
                        f"{tr('Length')}: {fmt_len((e.b - e.a).length())}")
            if isinstance(e, GuideCircle):
                return (f"<b>{tr('Guide Circle')}</b><br>"
                        f"{tr('Diameter')}: {fmt_len(2.0 * e.radius)}")
            if isinstance(e, AngleDimension):
                return (f"<b>{tr('Angular dimension')}</b><br>"
                        f"{tr('Angle')}: {e.label()}")
            if isinstance(e, Dimension):
                return f"<b>{tr('Dimension')}</b><br>{tr('Measure')}: {fmt_len(e.value())}"
            if isinstance(e, GeoPath):
                return self._describe_geopath(e)
            if isinstance(e, Group):
                if getattr(e, "text3d", None) is not None:
                    return self._describe_text3d(e)
                # The usual «Solid Group» / «Solid Component» with its
                # volume, the Solid Tools' own test (core.solids).
                from core.mesh import face_count
                vol = self._solid_volume(e)
                if vol is self.PENDING:
                    vol, solid = None, f"<br>{tr('Volume')}: …"
                else:
                    solid = (f"<br>{tr('Volume')}: {fmt_volume(vol)}"
                             if vol is not None else "")
                if e.is_component():
                    # Entity Info usually tells a component from a group and
                    # says how many copies share the definition. Without it the
                    # two are indistinguishable here, which also made an import
                    # that flattened components impossible to spot.
                    kin = sum(1 for g in self._window.viewport.scene.groups
                              if g.mesh is e.mesh)
                    title = (tr("Solid Component") if vol is not None
                             else tr("Component"))
                    return (f"<b>{title}</b><br>"
                            f"{tr('Faces')}: {face_count(e.mesh)}<br>"
                            f"{tr('In model')}: {kin}{solid}")
                title = tr("Solid Group") if vol is not None else tr("Group")
                return (f"<b>{title}</b><br>"
                        f"{tr('Faces')}: {face_count(e.mesh)}{solid}")
            if isinstance(e, SectionPlane):
                return self._describe_section(e)
            if isinstance(e, ImagePlane):
                return self._describe_image(e)
            if isinstance(e, CloudBase):
                return self._describe_point_cloud(e)
            if isinstance(e, Guide):
                return self._describe_guide(e)
            if isinstance(e, TextLabel):
                return self._describe_textlabel(e)
            return f"<b>{tr('1 entity')}</b>"
        curve = self._describe_curve(sel)
        if curve is not None:
            return curve
        freehand = self._describe_freehand(sel)
        if freehand is not None:
            return freehand
        counts = {"faces": 0, "edges": 0, "dimensions": 0, "groups": 0}
        clouds = linked = 0
        for e in sel:
            if isinstance(e, Face):
                counts["faces"] += 1
            elif isinstance(e, Edge):
                counts["edges"] += 1
            elif isinstance(e, Dimension):
                counts["dimensions"] += 1
            elif isinstance(e, Group):
                counts["groups"] += 1
            elif isinstance(e, CloudBase):
                clouds += 1
                linked += bool(e.streamed)
        parts = [f"{n} {tr(k)}" for k, n in counts.items() if n]
        if clouds:
            parts.append(self._count_clouds(clouds, linked))
        text = f"<b>{tr('Selection')}</b><br>" + ", ".join(parts)
        # The usual totals of a multiple selection: the faces' area and the
        # edges' length (#274) -- skipped past a size where summing them on
        # every selection change would slow the panel down.
        if len(sel) <= self.TOTALS_UP_TO:
            if counts["faces"]:
                area = sum(face_net_area(e) for e in sel
                           if isinstance(e, Face))
                text += f"<br>{tr('Area')}: {fmt_area(area)}"
            if counts["edges"]:
                length = sum((e.b - e.a).length() for e in sel
                             if isinstance(e, Edge))
                text += f"<br>{tr('Length')}: {fmt_len(length)}"
        return text

    @staticmethod
    def _styled(text: str) -> str:
        """The description as a data sheet: each «Label: value» line with
        its label in the muted colour, so the values stand out — the plain
        run of text read as one block."""
        import html
        import re
        from views.theme import tokens
        muted = tokens()["muted"]
        lines = text.split("<br>")
        for i, line in enumerate(lines):
            m = re.match(r"^([^<>:]+:)(\s.*)$", line)
            if m:
                lines[i] = (f'<span style="color:{muted}">'
                            f'{html.escape(m.group(1), quote=False)}</span>'
                            f'{m.group(2)}')
        return "<br>".join(lines)

    def _describe_curve(self, sel: list) -> str | None:
        """One whole circle, polygon or arc: named as such, with the
        measures one draws it by, rather than «Selection · 24 edges»."""
        from core.curve_segments import read_curve
        ids = {getattr(e, "curve", None) if isinstance(e, Edge) else None
               for e in sel}
        if len(ids) != 1 or None in ids:
            return None
        shape = read_curve(self._window.viewport.scene.mesh, sel[0])
        if shape is None or len(sel) != shape.segments:
            return None
        n = shape.segments
        side = (shape.verts[1].position - shape.verts[0].position).length()
        length = side * n
        if not shape.closed:
            import math
            return "<br>".join([
                f"<b>{tr('Arc')}</b>",
                f"{tr('Angle')}: {math.degrees(shape.sweep):.1f}°",
                f"{tr('Length')}: {fmt_len(length)}"])
        # The Circle and Polygon tools draw the same thing, a regular
        # N-gon; from a dozen sides on it reads as a circle (the tools
        # default to 24 and 6). The radius is the editable field below, so
        # the read-only text keeps only what has no field of its own.
        if n >= 12:
            return "<br>".join([
                f"<b>{tr('Circle')}</b>",
                f"{tr('Diameter')}: {fmt_len(2.0 * shape.radius)}",
                f"{tr('Perimeter')}: {fmt_len(length)}"])
        return "<br>".join([
            f"<b>{tr('Polygon')}</b>",
            f"{tr('Side')}: {fmt_len(side)}",
            f"{tr('Perimeter')}: {fmt_len(length)}"])

    def _solid_volume(self, group):
        """The group's volume, ``None`` when it is no solid or ``PENDING``
        while a big one is worked out in the background. Kept for as long as
        its mesh and its scale stay as they were (``volume_key``): the panel
        refreshes on every change and the check walks the whole mesh."""
        from core.mesh import face_count
        from core.solids import (SLICED_FROM, solid_volume, volume_key,
                                 volume_steps)
        scene = self._window.viewport.scene
        if getattr(self, "_solid_scene", None) is not scene:
            self._solid_scene, self._solid_cache = scene, {}
            self._solid_job = self._solid_asked = None
        # The refreshes of one change ask once: the key walks the faces.
        ask = (group, group.mesh, getattr(group.mesh, "_mut_serial", None),
               scene.version)
        asked = self._solid_asked
        if asked is not None and asked[0] == ask:
            key = asked[1]
        else:
            key = volume_key(group)
            self._solid_asked = (ask, key)
        # The mesh by identity: the entry keeps it alive, its id is its own.
        at = (id(key[0]), *key[1:])
        hit = self._solid_cache.get(at)
        if hit is not None:
            return hit[1]
        if key[2] or face_count(group.mesh) < SLICED_FROM:
            volume = solid_volume(group)
            self._keep_solid(at, group.mesh, volume)
            return volume
        job = self._solid_job
        if job is None or job[0] != at or job[1] is not group:
            self._solid_job = (at, group, volume_steps(group))
            timer = getattr(self, "_solid_timer", None)
            if timer is None:
                from PySide6.QtCore import QTimer
                timer = self._solid_timer = QTimer(self)
                timer.setInterval(0)
                timer.timeout.connect(self._solid_step)
            timer.start()
        return self.PENDING

    def _keep_solid(self, at, mesh, volume) -> None:
        if len(self._solid_cache) >= 64:
            self._solid_cache.clear()
        self._solid_cache[at] = (mesh, volume)

    def _solid_step(self) -> None:
        """A few milliseconds of the big volume being worked out; dropped as
        soon as what it measures, or the selection, is not what it was."""
        import time
        from core.solids import volume_key
        job, scene = self._solid_job, self._window.viewport.scene
        sel = list(scene.selection)
        current = (job is not None and scene is self._solid_scene
                   and len(sel) == 1 and sel[0] is job[1])
        if current:
            at = job[0]
            mesh = job[1].mesh
            # Every change refreshes the panel, which asks again; a serial
            # that moved without one is caught here.
            current = (id(mesh), getattr(mesh, "_mut_serial", None)) == at[:2]
            if current and self._solid_asked[0][3] != scene.version:
                key = volume_key(job[1])
                current = (id(key[0]), *key[1:]) == at
                self._solid_asked = ((job[1], mesh, at[1], scene.version), key)
        if not current:
            self._solid_timer.stop()
            self._solid_job = None
            if len(sel) == 1 and job is not None and sel[0] is job[1]:
                self.refresh()
            return
        end = time.perf_counter() + 0.008
        try:
            while time.perf_counter() < end:
                next(job[2])
        except StopIteration as done:
            self._solid_timer.stop()
            self._solid_job = None
            self._keep_solid(at, mesh, done.value)
            self.refresh()

    @staticmethod
    def _describe_geopath(path) -> str:
        kind = tr("Polygon") if path.closed else tr("Route")
        rows = [f"<b>{kind}</b>",
                f"{tr('Vertices')}: {len(path.points)}",
                f"{tr('Perimeter')}: {fmt_len(path.perimeter())}"]
        if path.closed:
            area = path.area()
            rows.append(f"{tr('Area (plan)')}: {fmt_area(area)} "
                        f"({area / 10000:.4f} ha)")
            sa = path.surface_area()
            if sa is not None:
                rows.append(f"{tr('Area (3D terrain)')}: {fmt_area(sa)}")
        return "<br>".join(rows)

    @staticmethod
    def _material_of(attrs) -> str:
        """A paint dict (face front, face back or a group's material) as a
        swatch: a texture's file stem, a named material, or a colour's hex.
        Accepts the dict itself, or an entity that carries one in ``attrs``."""
        if hasattr(attrs, "attrs"):
            attrs = attrs.attrs
        attrs = attrs or {}
        tex = attrs.get("texture")
        if tex and tex.get("path"):
            return Path(tex["path"]).stem
        mat = attrs.get("mat")
        if mat:
            return str(mat)
        col = attrs.get("color")
        if col is not None:
            hexa = "#" + "".join(f"{max(0, min(255, round(c * 255))):02X}"
                                 for c in col[:3])
            return f'<span style="color:{hexa}">■</span> {hexa}'
        return "—"

    def _describe_face(self, e) -> str:
        # Front/back paint is the editable swatch row below, not read-only text.
        return "<br>".join([
            f"<b>{tr('Face')}</b>",
            f"{tr('Area')}: {fmt_area(face_net_area(e))}",
            f"{tr('Vertices')}: {len(e.vertices)}",
        ])

    def _describe_text3d(self, e) -> str:
        """The heading of a 3D text; its letters, font and sizes are the
        editable fields below (#731). A text whose letters were reshaped
        by hand says why those fields are greyed."""
        from core.text3d import text_is_pristine
        rows = [f"<b>{tr('3D Text')}</b>"]
        if not text_is_pristine(e):
            rows.append(tr("This text's letters were edited by hand, so it "
                           "can no longer be regenerated as text."))
        return "<br>".join(rows)

    @staticmethod
    def _describe_section(e) -> str:
        rows = [f"<b>{tr('Section Plane')}</b>"]
        rows.append(f"{tr('Active')}: {'✓' if e.active else '—'}")
        fill = e.fill or {}
        pattern = fill.get("pattern", "solid")
        if pattern and pattern != "none":
            spacing = fill.get("spacing")
            rows.append(f"{tr('Fill')}: {pattern}"
                        + (f" · {fmt_len(spacing)}" if spacing else ""))
        return "<br>".join(rows)

    @staticmethod
    def _describe_image(e) -> str:
        rows = [f"<b>{tr('Image')}</b>"]
        if e.name:
            rows.append(f"{tr('Name')}: {e.name}")
        rows.append(f"{tr('Size')}: {fmt_len(e.width())} × {fmt_len(e.height())}")
        rows.append(f"{tr('Opacity')}: {e.opacity:.0%}")
        if e.locked:
            rows.append(f"{tr('Locked')}: ✓")
        return "<br>".join(rows)

    @classmethod
    def _describe_point_cloud(cls, cloud) -> str:
        """One point cloud: linked to its file or embedded in the document —
        what the import's message said once and nothing said after (#1920)
        — and what it holds. A linked cloud's file, and what can be done
        about it, are the rows below (:meth:`_refresh_cloud`)."""
        import html
        from georef.pointcloud import source_name
        name = html.escape(cloud.name or "", quote=False)
        if cloud.streamed:
            rows = [f"<b>{tr('Linked point cloud')}</b>"]
            if name:
                rows.append(f"{tr('Name')}: {name}")
            rows.append(f"{tr('Points in the file')}: {cloud.point_count:,}")
            rows.append(f"{tr('Status')}: "
                        + html.escape(cls._link_status(cloud), quote=False))
            return "<br>".join(rows)
        rows = [f"<b>{tr('Point cloud embedded in the document')}</b>"]
        if name:
            rows.append(f"{tr('Name')}: {name}")
        if cloud.thinned:
            rows.append(tr("{kept:,} of {total:,} points kept",
                           kept=cloud.point_count, total=cloud.total_points))
        else:
            rows.append(f"{tr('Points')}: {cloud.point_count:,}")
        # The file's name only, as the document keeps it; a document from
        # before it was kept knows none.
        source = source_name(cloud.source)
        if source:
            rows.append(f"{tr('Imported from')}: "
                        + html.escape(source, quote=False))
        return "<br>".join(rows)

    @staticmethod
    def _link_status(cloud) -> str:
        """A linked cloud's link in words: the file open, still being
        looked for, or why it could not be (``status_text``)."""
        from georef.copc_cloud import PENDING, READY
        if cloud.status == READY:
            return tr("Loaded")
        if cloud.status == PENDING:
            return tr("Looking for the file…")
        return cloud.status_text() or str(cloud.status)

    @staticmethod
    def _count_clouds(n: int, linked: int) -> str:
        """Point clouds in a selection of several things, and how many of
        them are linked: «2 point clouds (1 linked)». One linked has words
        of its own: in most languages «linked» agrees with how many."""
        if n == 1:
            return tr("1 point cloud (linked)") if linked else tr(
                "1 point cloud")
        if linked == 1:
            return tr("{n} point clouds (1 linked)", n=n)
        if linked:
            return tr("{n} point clouds ({linked} linked)", n=n,
                      linked=linked)
        return tr("{n} point clouds", n=n)

    @staticmethod
    def _describe_guide(e) -> str:
        kind = tr("Guide Line") if e.direction is not None else tr("Guide Point")
        return f"<b>{tr('Guide')}</b><br>{tr('Type')}: {kind}"

    @staticmethod
    def _describe_textlabel(e) -> str:
        return "<br>".join([
            f"<b>{tr('Text Label')}</b>",
            f"{tr('Text')}: {e.text}",
            f"{tr('Offset')}: ({fmt_len(e.offset.x())}, "
            f"{fmt_len(e.offset.y())}, {fmt_len(e.offset.z())})",
        ])

    def _describe_freehand(self, sel: list) -> str | None:
        """A freehand stroke — one contour that is not a regular circle/arc."""
        if not sel or not all(isinstance(e, Edge) for e in sel):
            return None
        ids = {e.curve for e in sel}
        if len(ids) != 1 or None in ids:
            return None
        contour = self._window.viewport.scene.mesh.curve_edges(sel[0])
        if len(sel) != len(contour) or len(contour) < 2:
            return None
        return f"<b>{tr('Freehand')}</b><br>{tr('Edges')}: {len(contour)}"


class _ScrollAnchor(QObject):
    """Keeps what you are looking at still when a section ABOVE it changes
    height. Entity Info fills up when you select something, and everything
    below it — the materials library you had scrolled to — slid down by
    that much (Marco, 23-09: «la lista sigue saltando… cuando selecciono un
    componente se llena Info de entidad»). Browsers call it scroll
    anchoring: move the scroll bar by the displacement of the section at
    the top of the view."""

    def __init__(self, scroll: QScrollArea) -> None:
        super().__init__(scroll)
        self._scroll = scroll
        self._target = None
        self._section = None

    def _apply_target(self) -> None:
        target, self._target = self._target, None
        self._section = None
        if target is not None:
            self._scroll.verticalScrollBar().setValue(target)

    def eventFilter(self, obj, event) -> bool:
        from PySide6.QtCore import QEvent, QTimer

        if event.type() != QEvent.Move:
            return False
        old_y, new_y = event.oldPos().y(), event.pos().y()
        delta = new_y - old_y
        if not delta:
            return False
        bar = self._scroll.verticalScrollBar()
        value = bar.value()
        if self._section is obj:
            target = self._target + delta
        elif self._section is None and value > 0 and old_y <= value < old_y + obj.height():
            # The section's displacement includes layout gaps and reflows.
            target = value + delta
        else:
            return False
        if bar.minimum() <= target <= bar.maximum():
            # Avoid a frame at the wrong scroll position. Qt may dispatch
            # this Move while draining other queued layout events.
            self._target = target
            self._apply_target()
        else:
            if self._target is None:
                QTimer.singleShot(0, self._apply_target)
            self._section, self._target = obj, target
        return False


def _wrapping_check(text: str):
    """A check box whose text wraps: ``(checkbox, row widget)``. A long
    QCheckBox label is one line and sets the tray's minimum width; here the
    label is a word-wrapping QLabel beside a text-less box, and clicking the
    label toggles the box like a check box's own text would."""
    row = QWidget()
    box = QHBoxLayout(row)
    box.setContentsMargins(0, 0, 0, 0)
    check = QCheckBox()
    label = QLabel(text)
    label.setWordWrap(True)
    label.mousePressEvent = lambda _e: check.isEnabled() and check.toggle()
    box.addWidget(check, 0, Qt.AlignTop)
    box.addWidget(label, 1)
    return check, row


#: Combo boxes in a tray ask for this many characters, not their longest
#: item: «Esri World Imagery (satellite)» would otherwise set the width.
_COMBO_MIN_CHARS = 8


def _let_narrow(widget: QWidget) -> None:
    """Keep a tray's combo boxes from sizing the dock area to their longest
    item; the popup still shows every item in full."""
    for combo in widget.findChildren(QComboBox):
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(_COMBO_MIN_CHARS)


def _scrolled(sections) -> QScrollArea:
    """A scroll area wrapping a vertical stack of collapsible sections."""
    inner = _SectionStack(sections)
    scroll = QScrollArea()
    anchor = _ScrollAnchor(scroll)
    for i in range(inner._layout.count()):
        section = inner._layout.itemAt(i).widget()
        section.installEventFilter(anchor)
    _let_narrow(inner)
    scroll.setWidgetResizable(True)
    scroll.setWidget(inner)
    scroll.setMinimumWidth(240)
    return scroll




#: Kill-switch: set INGETRAZO_SCENE_ALWAYS_BUMP=1 to bump ``scene.version``
#: on every scene recall, as before — also one that only moves the camera.
_SCENE_ALWAYS_BUMP = os.environ.get("INGETRAZO_SCENE_ALWAYS_BUMP", "") == "1"


#: The picture of a scene in the Scenes tab's thumbnails view — the size
#: the sheets' «Views and sheets» list draws them at.
_SCENE_THUMB = QSize(96, 64)


class _SceneNameDelegate(QStyledItemDelegate):
    """The name being typed in a box one line high, centred beside the
    picture, as in Layers' rows — not a box as tall as a thumbnail."""

    def updateEditorGeometry(self, editor, option, index) -> None:  # noqa: N802
        super().updateEditorGeometry(editor, option, index)
        rect = editor.geometry()
        h = min(rect.height(), editor.sizeHint().height())
        rect.setTop(option.rect.center().y() - h // 2)
        rect.setHeight(h)
        editor.setGeometry(rect)


class _SceneTree(SideTree):
    """The Scenes tab's tree, taking drops of its own rows: dropped on a
    folder they go into it; dropped on a scene they go right before it, in
    its folder; on the empty space, out of any folder. Qt never moves a row
    by itself here: the document changes and the tree is rebuilt from it."""

    #: Delete belongs to the list while it has the focus.
    DELETE_KEY = True

    def drop_target(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return ("folder", None)
        kind, obj = item.data(0, Qt.UserRole)
        return ("folder", obj) if kind == "folder" else ("before", obj)

    def drop_items(self, token):
        kind, obj = token
        if kind == "before":
            row = self._panel.row_for(obj)
            return [row] if row is not None else []
        row = self._panel.folder_row(obj) if obj is not None else None
        if row is None:
            return []
        items, stack = [row], [row]
        while stack:
            node = stack.pop()
            if not node.isExpanded():
                continue
            for i in range(node.childCount()):
                child = node.child(i)
                if not child.isHidden():
                    items.append(child)
                    stack.append(child)
        return items

    def drop_text(self, token) -> str:
        kind, obj = token
        if kind == "before":
            return tr("Before «{name}»", name=obj.name)
        return (tr("Into «{folder}»", folder=obj) if obj is not None
                else tr("Out of any folder"))

    def apply_drop(self, token, rows) -> None:
        self._panel.drop_rows(token, rows)


class ScenesPanel(QWidget):
    """Saved views — "Scenes": named camera + layer-visibility
    snapshots. Double-click recalls one; the bar adds a scene from the
    current view or a folder, updates the selected scene, filters the
    list and switches between the list and the thumbnails; the
    right-click menu has every scene action. Together with
    layers this is the '2D that emerges' workflow bottled: "Planta" = top
    camera + parallel + plan layers, one click away.

    Its own tab of the side tray since #1158, with the bar of Layers and
    the Browser and their kind of tree: scenes filed in folders (inside
    folders, as deep as wanted) and dragged into them or to another place.
    Everything it changes goes through the undo history, and the menu runs
    the window's scene actions (Camera ▸ Scenes), the same ones the sheets'
    list runs."""

    def __init__(self, window) -> None:
        super().__init__()
        from PySide6.QtGui import QActionGroup
        from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout,
                                       QVBoxLayout)
        from views.icons import tool_icon
        self._window = window
        self._updating = False
        self._shape = None
        #: The scene shown last from here, the sheets' list or a key: its
        #: row carries the mark (#1158, point 6).
        self.shown = None
        #: Scene pictures, by name and contents: a scene updated or renamed
        #: is drawn again; one that changed nothing is not.
        self._thumbs: dict = {}
        self._thumb_queue: list = []
        self._drawing = None              # the key of the picture in hand
        self._names = None                # the names the composer last got
        #: Pictures drawn before the model last changed: still shown, drawn
        #: again one by one while the tab is in sight.
        self._old: set = set()
        #: The model's content version the pictures show.
        self._model_seen = self._scene().content_version
        # A model edited: once it has been still for a moment (not at each
        # stroke of a drag), the pictures go old.
        from PySide6.QtCore import QTimer
        self._old_timer = QTimer(self)
        self._old_timer.setSingleShot(True)
        self._old_timer.setInterval(self.OLD_AFTER_MS)
        self._old_timer.timeout.connect(self._mark_old)
        # A picture that could not be drawn is asked for again a little
        # later, a few times: at start-up the view may not be ready to
        # draw yet, and the scene kept the camera for good.
        self._misses: dict = {}
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.setInterval(self.RETRY_AFTER_MS)
        self._retry_timer.timeout.connect(self._queue_thumbnails)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        # The add buttons, then the filter — the bar of Layers and the
        # Browser: flat tool buttons that raise on hover.
        bar = QHBoxLayout()
        self.add_btn = self._tool_button(
            "scene_add",
            tr("Save the current view and layer visibility"), self._on_add)
        self.add_folder_btn = self._tool_button(
            "folder_add", tr("Add folder"), self._on_add_folder)
        self.update_btn = self._tool_button(
            "refresh",
            tr("Update the selected scene from the current view"),
            self._on_update)
        bar.addWidget(self.add_btn)
        bar.addWidget(self.add_folder_btn)
        bar.addWidget(self.update_btn)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Filter scenes… (* and ? work)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        bar.addWidget(self.search, 1)
        # The list or the thumbnails: a picture of each scene, as the
        # sheets' list draws them — the thumbnails unless chosen otherwise.
        self.view_btn = QToolButton()
        self.view_btn.setAutoRaise(True)
        self.view_btn.setPopupMode(QToolButton.InstantPopup)
        self.view_btn.setToolTip(tr(
            "Show the scenes as a list or with a picture of each"))
        menu = QMenu(self.view_btn)
        group = QActionGroup(self)
        self.list_action = menu.addAction(tool_icon("scenes_list"), tr("List"))
        self.thumbs_action = menu.addAction(tool_icon("scenes_thumbs"),
                                            tr("Thumbnails"))
        self.list_action.setProperty("icon_key", "scenes_list")
        self.thumbs_action.setProperty("icon_key", "scenes_thumbs")
        for act in (self.list_action, self.thumbs_action):
            act.setCheckable(True)
            act.setStatusTip(self.view_btn.toolTip())
            group.addAction(act)
        self.list_action.triggered.connect(
            lambda: self.set_thumbnails(False))
        self.thumbs_action.triggered.connect(
            lambda: self.set_thumbnails(True))
        self.view_btn.setMenu(menu)
        # Expand all / Collapse all, as in the Browser and Layers (#1694).
        from views.side_tree import fold_button
        self.expand_btn = fold_button(self._expand_or_collapse)
        bar.addWidget(self.expand_btn)
        bar.addWidget(self.view_btn)
        lay.addLayout(bar)
        self.tree = _SceneTree(self)
        self.tree.setItemDelegate(_SceneNameDelegate(self.tree))
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(1)
        self.tree.setToolTip(tr("Double-click a scene to show it"))
        # Ctrl/Shift+click picks several rows; Delete removes them all in
        # one undo step (#280).
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.SelectedClicked
                                  | QAbstractItemView.EditKeyPressed)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemExpanded.connect(lambda it: self._on_folded(it, True))
        self.tree.itemCollapsed.connect(lambda it: self._on_folded(it, False))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        # One place up or down within its folder, from the keyboard.
        from PySide6.QtGui import QAction, QKeySequence
        for keys, step in (("Alt+Up", -1), ("Alt+Down", 1)):
            move = QAction(self.tree)
            move.setShortcut(QKeySequence(keys))
            move.setShortcutContext(Qt.WidgetShortcut)
            move.triggered.connect(
                lambda _c=False, s=step: self._on_move(s))
            self.tree.addAction(move)
        lay.addWidget(self.tree, 1)
        self.thumbnails = self._saved_thumbnails()
        self._show_view_mode()
        self.refresh()

    @staticmethod
    def _tool_button(key: str, tip: str, slot) -> QToolButton:
        from views.icons import tool_icon
        btn = QToolButton()
        btn.setIcon(tool_icon(key))
        # Drawn in the theme's ink when made: named, so a change of theme
        # draws it again (views.theme._redraw_icons).
        btn.setProperty("icon_key", key)
        btn.setToolTip(tip)
        btn.setAutoRaise(True)
        btn.clicked.connect(lambda _c=False: slot())
        return btn

    def _scene(self):
        return self._window.viewport.scene

    @property
    def _collapsed(self) -> set:
        """Folders folded shut by the user, by name — the document's own
        set, saved with it (#1694)."""
        from core.tree_folds import SCENES, folds
        return folds(self._scene(), SCENES)

    # ---- ⊞ expand / ⊟ collapse ------------------------------------------------
    def _folder_rows(self) -> list:
        from views.side_tree import foldable_rows
        return [it for it in foldable_rows(self.tree)
                if it.data(0, Qt.UserRole)[0] == "folder"]

    def _update_expand_button(self) -> None:
        from views.side_tree import show_folds
        show_folds(getattr(self, "expand_btn", None), self._folder_rows())

    def _expand_or_collapse(self) -> None:
        from views.side_tree import all_open, fold_all
        rows = self._folder_rows()
        fold_all(rows, not all_open(rows))
        self._update_expand_button()

    def _history(self):
        return self._window.viewport.history

    # ---- The list or the thumbnails -----------------------------------------
    @staticmethod
    def _saved_thumbnails() -> bool:
        from PySide6.QtCore import QSettings
        raw = QSettings().value("scenes/thumbnails", True)
        return raw not in (False, "false", "0", 0)

    def set_thumbnails(self, on: bool) -> None:
        """Show each scene with its picture (``True``) or as a plain list,
        and remember the choice."""
        from PySide6.QtCore import QSettings
        self.thumbnails = bool(on)
        QSettings().setValue("scenes/thumbnails", self.thumbnails)
        self._show_view_mode()
        self._shape = None
        self.refresh()

    def _show_view_mode(self) -> None:
        from views.icons import tool_icon
        self.thumbs_action.setChecked(self.thumbnails)
        self.list_action.setChecked(not self.thumbnails)
        key = "scenes_thumbs" if self.thumbnails else "scenes_list"
        self.view_btn.setIcon(tool_icon(key))
        self.view_btn.setProperty("icon_key", key)
        self.tree.setIconSize(_SCENE_THUMB if self.thumbnails
                              else QSize(16, 16))

    @staticmethod
    def _thumb_key(view) -> tuple:
        """What the picture shows: the name and the scene's contents, its
        folder aside (filing a scene changes no picture)."""
        import json
        data = {k: v for k, v in view.to_dict().items() if k != "folder"}
        return (view.name, json.dumps(data, sort_keys=True, default=str))

    def _folder_icon(self):
        """The folder of the rows. Among the pictures it keeps its own
        size, in the middle of a picture's room, instead of growing to it."""
        from views.outliner import node_icon
        icon = node_icon("folder")
        if not self.thumbnails:
            return icon
        from PySide6.QtGui import QPainter
        size = _SCENE_THUMB
        pm = QPixmap(size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.drawPixmap((size.width() - 32) // 2, (size.height() - 32) // 2,
                     icon.pixmap(32, 32))
        p.end()
        return QIcon(pm)

    def _scene_icon(self, view):
        from views.outliner import node_icon
        if self.thumbnails:
            icon = self._thumbs.get(self._thumb_key(view))
            if icon is not None:
                return icon
        return node_icon("scene")

    def _queue_thumbnails(self) -> None:
        """Pictures of the scenes that have none yet, one at a time from the
        event loop — a render each, so the tab shows at once and fills in.
        Only while the tab is on screen: a hidden one draws them when it
        shows."""
        if not self.thumbnails or not self.isVisible():
            return
        from PySide6.QtCore import QTimer
        queued = bool(self._thumb_queue)
        # The one being drawn is not asked for again: a refresh while
        # it renders would queue it a second time.
        self._thumb_queue = [v for v in self._scene().saved_views
                             if (self._thumb_key(v) not in self._thumbs
                                 or self._thumb_key(v) in self._old)
                             and self._thumb_key(v) != self._drawing]
        if self._thumb_queue and not queued:
            QTimer.singleShot(0, self._next_thumbnail)

    #: The hand must have rested this long over the view before a scene's
    #: picture is drawn: each is a whole render (0.1–0.4 s on the Plaza),
    #: and one drawn between two moves of a drag is a stall in the drag.
    HAND_REST_S = 2.0

    def _next_thumbnail(self) -> None:
        from shiboken6 import isValid
        if not isValid(self) or not self._thumb_queue or not self.thumbnails:
            self._thumb_queue = []
            return
        from views.viewport import hand_rested
        if not hand_rested(self.HAND_REST_S):
            from PySide6.QtCore import QTimer
            QTimer.singleShot(int(self.HAND_REST_S * 1000), self._next_thumbnail)
            return
        view = self._thumb_queue.pop(0)
        if any(v is view for v in self._scene().saved_views):
            key = self._thumb_key(view)
            self._drawing = key
            try:
                icon = self._render_thumbnail(view)
            finally:
                self._drawing = None
            # Nothing drawn (no picture to be had): the camera stays, and
            # the scene is not asked for again until it changes. An old
            # picture that could not be drawn again is kept.
            if icon is None and key in self._old:
                icon = self._thumbs.get(key)
            if (icon is None
                    and self._misses.get(key, 0) < self.RETRIES):
                # Not noted as "has none": asked for again in a moment.
                self._misses[key] = self._misses.get(key, 0) + 1
                self._retry_timer.start()
                if self._thumb_queue:
                    from PySide6.QtCore import QTimer
                    QTimer.singleShot(20, self._next_thumbnail)
                return
            if icon is not None:
                self._misses.pop(key, None)
            self._old.discard(key)
            self._thumbs[key] = icon
            if not self._old_timer.isActive() and not self._old:
                # Drawn from the model as it is now (an edit since would
                # have started the timer).
                self._model_seen = self._scene().content_version
            row = self.row_for(view)
            if icon is not None and row is not None:
                self._updating = True
                try:
                    row.setIcon(0, icon)
                finally:
                    self._updating = False
        if self._thumb_queue:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(20, self._next_thumbnail)

    def _render_thumbnail(self, view):
        """A picture of ``view`` — the render a sheet frame gets — or
        ``None``. Through the composer when it is already built, else
        through a :class:`views.composer.SceneThumbnailer`: asking for the
        composer built it, hidden, on every document with scenes (+2.2 s
        and ~140 MB on the plaza, 14-11)."""
        window = self._window
        if getattr(window, "viewport", None) is None:
            return None
        try:
            painter = getattr(window, "_composer", None)
            if painter is None:
                painter = window.__dict__.get("_scene_thumbnailer")
                if painter is None:
                    from views.composer import SceneThumbnailer
                    painter = SceneThumbnailer(window)
                    window.__dict__["_scene_thumbnailer"] = painter
            # Its own pictures are kept by name: this one may have changed.
            painter.__dict__.get("_thumbs", {}).pop(view.name, None)
            return painter.scene_thumbnail(view.name)
        except Exception:                          # noqa: BLE001
            return None

    def refresh_thumbnails(self) -> None:
        """Draw every picture again (the model changed since)."""
        self._thumbs.clear()
        self._old.clear()
        self._misses.clear()
        self._model_seen = self._scene().content_version
        self._shape = None
        self.refresh()

    #: How long the model must stay still before the pictures go old.
    OLD_AFTER_MS = 1500
    #: A picture that could not be drawn: how many times it is asked for
    #: again, and how long after.
    RETRIES = 3
    RETRY_AFTER_MS = 400

    def _watch_model(self) -> None:
        """Called on every refresh: the model changed since the pictures
        were drawn → they go old once it has been still a moment."""
        version = self._scene().content_version
        if not any(icon is not None for icon in self._thumbs.values()):
            self._model_seen = version       # no picture yet: none is old
        elif version != self._model_seen:
            self._old_timer.start()          # (re)started: waits for calm

    def _mark_old(self) -> None:
        """Every picture old: each is shown until its new one is drawn —
        now if the tab is in sight, else when it shows."""
        from shiboken6 import isValid
        if not isValid(self):
            return
        self._model_seen = self._scene().content_version
        self._old = set(self._thumbs)
        self._queue_thumbnails()

    def showEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().showEvent(event)
        self._queue_thumbnails()

    # ---- Model → view --------------------------------------------------------
    def refresh(self) -> None:
        from PySide6.QtWidgets import QTreeWidgetItem
        from core import scene_folders as SF
        from views.outliner import node_icon
        scene = self._scene()
        views = list(scene.saved_views)
        if self.shown is not None and not any(v is self.shown for v in views):
            self.shown = None
        folders = SF.folders_of(scene)
        # Rebuilt only when what the rows show changed: every edit of the
        # model calls here, and a rebuild drops the selection.
        shape = (id(scene),
                 tuple((id(v), v.name, SF.folder_of(scene, v))
                       for v in views),
                 tuple((f, SF.folder_parent(scene, f)) for f in folders),
                 id(self.shown), self.thumbnails)
        self._watch_model()
        if shape == self._shape:
            self._queue_thumbnails()
            self._follow(views)
            return
        self._shape = shape
        keep = {self._row_key(it) for it in self.tree.selectedItems()}
        current = self.tree.currentItem()
        current = self._row_key(current) if current is not None else None
        self._updating = True
        try:
            self.tree.clear()
            folder_icon = self._folder_icon()

            def level(parent, name) -> None:
                for f in SF.subfolders(scene, name):
                    item = QTreeWidgetItem([f])
                    item.setData(0, Qt.UserRole, ("folder", f))
                    item.setIcon(0, folder_icon)
                    item.setFlags(item.flags() | Qt.ItemIsEditable)
                    self._add_row(parent, item)
                    level(item, f)
                    item.setExpanded(f not in self._collapsed)
                for view in SF.scenes_in(scene, name):
                    item = QTreeWidgetItem([view.name])
                    item.setData(0, Qt.UserRole, ("scene", view))
                    item.setIcon(0, self._scene_icon(view))
                    item.setFlags(item.flags() | Qt.ItemIsEditable)
                    if view is self.shown:
                        font = item.font(0)
                        font.setBold(True)
                        item.setFont(0, font)
                        item.setToolTip(0, tr("The scene shown last"))
                    self._add_row(parent, item)
            level(None, None)
            for item in self._rows():
                key = self._row_key(item)
                if key == current:
                    self.tree.setCurrentItem(item)
                item.setSelected(key in keep)
        finally:
            self._updating = False
        self._apply_filter()
        self._queue_thumbnails()
        self._follow(views)

    def _follow(self, views) -> None:
        """The scene tabs under the viewport list the same scenes, in the
        same order; so do the view sources of the sheet composer — those
        only when the names changed, since every edit passes through here."""
        follow = getattr(self._window, "_refresh_scene_tabs", None)
        if callable(follow):
            follow()
        names = [v.name for v in views]
        if names != self._names:
            self._names = names
            composer = getattr(self._window, "_composer", None)
            reload = getattr(composer, "_reload_view_sources", None)
            if reload is not None:
                reload()

    def _add_row(self, parent, item) -> None:
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)

    @staticmethod
    def _row_key(item):
        kind, obj = item.data(0, Qt.UserRole)
        return (kind, id(obj) if kind == "scene" else obj)

    def _rows(self) -> list:
        """Every row, folders and scenes, from top to bottom."""
        from views.side_tree import tree_rows
        return tree_rows(self.tree)

    def scene_rows(self) -> list:
        """The scenes' rows, from top to bottom."""
        return [it for it in self._rows()
                if it.data(0, Qt.UserRole)[0] == "scene"]

    def row_for(self, view):
        """The row of scene ``view``, or None."""
        return next((it for it in self.scene_rows()
                     if it.data(0, Qt.UserRole)[1] is view), None)

    def folder_row(self, name):
        """The row of folder ``name``, or None."""
        return next((it for it in self._rows()
                     if it.data(0, Qt.UserRole) == ("folder", name)), None)

    def current_view(self):
        """The scene of the current row, or None (a folder or nothing)."""
        item = self.tree.currentItem()
        if item is None:
            return None
        kind, obj = item.data(0, Qt.UserRole)
        return obj if kind == "scene" else None

    def selected_views(self) -> list:
        return [it.data(0, Qt.UserRole)[1] for it in self.tree.selectedItems()
                if it.data(0, Qt.UserRole)[0] == "scene"]

    def _context_folder(self):
        """The folder a new scene or folder goes into: the current folder
        row, the folder of the current scene, or none."""
        item = self.tree.currentItem()
        if item is None or not item.isSelected():
            return None
        kind, obj = item.data(0, Qt.UserRole)
        if kind == "folder":
            return obj
        from core.scene_folders import folder_of
        return folder_of(self._scene(), obj)

    def _apply_filter(self) -> None:
        """Rows whose name passes the filter stay (``*`` and ``?`` as in
        Layers), with the folders on the way to them; a folder whose name
        passes shows all it holds. Filtered, the rows do not drag: a row
        dropped among hidden ones would land in a place nobody sees."""
        from PySide6.QtWidgets import QAbstractItemView
        from core.outliner import text_matches
        text = self.search.text().strip().casefold()

        def show(item, inherited: bool) -> bool:
            here = inherited or text_matches(item.text(0), text)
            kind = item.data(0, Qt.UserRole)[0]
            below = False
            for i in range(item.childCount()):
                below = show(item.child(i), here and kind == "folder") \
                    or below
            visible = here or below
            item.setHidden(not visible)
            if text and below and kind == "folder":
                item.setExpanded(True)
            return visible

        self._updating = True
        try:
            for i in range(self.tree.topLevelItemCount()):
                show(self.tree.topLevelItem(i), False)
            if not text:
                for item in self._rows():
                    kind, obj = item.data(0, Qt.UserRole)
                    if kind == "folder":
                        item.setExpanded(obj not in self._collapsed)
        finally:
            self._updating = False
        self.tree.setDragDropMode(QAbstractItemView.NoDragDrop if text
                                  else QAbstractItemView.InternalMove)
        self._update_expand_button()

    def select_view(self, view) -> None:
        """Make ``view``'s row the current one (and the only one picked),
        its folders open."""
        self.refresh()
        row = self.row_for(view)
        self._select_row(row)

    def _select_row(self, row) -> None:
        self.tree.clearSelection()
        if row is None:
            return
        parent = row.parent()
        while parent is not None:
            self._collapsed.discard(parent.data(0, Qt.UserRole)[1])
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.setCurrentItem(row)
        row.setSelected(True)
        self.tree.scrollToItem(row)

    # ---- View → model --------------------------------------------------------
    def _on_folded(self, item, opened: bool) -> None:
        if self._updating:
            return
        kind, name = item.data(0, Qt.UserRole)
        if kind != "folder":
            return
        if opened:
            self._collapsed.discard(name)
        else:
            self._collapsed.add(name)
        self._update_expand_button()

    def _on_double_click(self, item, _column=0) -> None:
        if item.data(0, Qt.UserRole)[0] == "scene":
            self._on_activate(item)

    def _on_context_menu(self, pos) -> None:
        menu = self.context_menu(self.tree.itemAt(pos))
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def context_menu(self, item) -> QMenu:
        """The right-click menu over ``item`` (``None``: the empty space
        under the rows). Over a scene, the window's scene actions (Camera ▸
        Scenes): the panel, the scene tabs and the sheets' list run the same
        ones (#1158, point 7). The row clicked becomes the one they act on."""
        if item is not None and not item.isSelected():
            self._select_row(item)
        acts = getattr(self._window, "_scene_actions", None) or {}
        menu = QMenu(self)
        kind = item.data(0, Qt.UserRole)[0] if item is not None else None
        if kind == "scene":
            keys = ("scene_show", "scene_update", None, "scene_rename",
                    "scene_duplicate", None, "scene_delete")
        else:
            keys = ("scene_add",)
        for key in keys:
            if key is None:
                menu.addSeparator()
            elif key in acts:
                menu.addAction(acts[key])
        if kind == "scene":
            from core import scene_folders as SF
            view = item.data(0, Qt.UserRole)[1]
            scene = self._scene()
            edit = getattr(self._window, "edit_scene_camera", None)
            if edit is not None:
                from views.icons import tool_icon
                act = menu.addAction(tool_icon("camera_settings"),
                                     tr("Camera Settings…"))
                act.setStatusTip(tr(
                    "Show this scene and set its camera: lens, shift, frame "
                    "and more. The changes are kept in the scene."))
                act.triggered.connect(lambda _c=False, v=view: edit(v))
            lines = getattr(self._window, "edit_photo_lines", None)
            if lines is not None and getattr(view, "photo", None) is not None:
                act = menu.addAction(tr("Edit Photo Lines"))
                act.setStatusTip(tr(
                    "Show this scene's photo and move the lines laid over "
                    "it."))
                act.triggered.connect(lambda _c=False, v=view: lines(v))
            mates = list(SF.scenes_in(scene, SF.folder_of(scene, view)))
            at = next(i for i, v in enumerate(mates) if v is view)
            menu.addSeparator()
            up = menu.addAction(tr("Move up (Alt+↑)"),
                                lambda: self._on_move(-1))
            up.setEnabled(at > 0)
            down = menu.addAction(tr("Move down (Alt+↓)"),
                                  lambda: self._on_move(1))
            down.setEnabled(at < len(mates) - 1)
        if kind == "folder":
            menu.addAction(tr("Add folder"), self._on_add_folder)
            menu.addSeparator()
            menu.addAction(tr("Rename folder…"),
                           lambda: self.tree.editItem(item, 0))
            menu.addAction(tr("Delete folder"), self.delete_row)
        elif kind is None:
            menu.addAction(tr("Add folder"), self._on_add_folder)
        if self.thumbnails:
            menu.addSeparator()
            menu.addAction(tr("Refresh previews"), self.refresh_thumbnails)
        return menu

    def activate_view(self, view) -> None:
        """Show ``view`` at once, without a glide (the Outliner, the view
        put back after an export, the end of ``show_view``). It may be no
        scene of the list: the view as it was before an export."""
        if self.row_for(view) is None:
            self._shape = None
            self.refresh()
        self._show(view)

    def _on_activate(self, item, _column=0) -> None:
        kind, view = item.data(0, Qt.UserRole)
        if kind != "scene" or view is None:
            return
        self.show_view(view)

    def _show(self, view, camera: bool = True) -> None:
        scene = self._scene()
        self._begin_own()
        from core.saved_views import shown_state
        before = shown_state(scene)
        # With several views, the scene goes to the one worked in: its
        # camera, and its style as that view's own.
        w = self._window
        pick = getattr(w, "_active_view", None)
        vp = pick() if pick is not None else w.viewport
        if vp is w.viewport:
            keep = getattr(w, "keep_other_views_style", None)
            if keep is not None:          # the others keep their style
                keep()
            if camera:
                view.apply(scene, vp.camera)
            else:                         # a glide took the camera there
                # The glide moves the pose, not the lens (shift, roll,
                # clipping, frame): it comes with the scene's arrival, or a
                # scene saved with a shifted lens showed without it — and
                # unlike its picture in the Scenes tab.
                if hasattr(vp.camera, "apply_lens"):
                    vp.camera.apply_lens(view.lens)
                view.apply_state(scene)
        else:
            def own(style, vp=vp):
                vp.view_style = style
            view.apply(scene, vp.camera, own)
            vp.update()
        # Camera from Photo: a photo scene shows its photo behind the model
        # (the camera put back on it); any other takes the photo away.
        enter = getattr(vp, "enter_photo", None)
        if callable(enter):
            enter(view if getattr(view, "photo", None) is not None
                  else None)
        # What extensions keep per scene (Render Studio's look...) comes back
        # now that the camera and the photo are in place.
        from core import scene_extras
        scene_extras.recall(view, scene)
        # A scene that only moves the camera changes nothing the caches
        # keyed on ``scene.version`` hold: bumping it re-synced every edge
        # and profile of the model (120 ms on a 1 M-face building) and
        # marked the document modified for a look around.
        changed = _SCENE_ALWAYS_BUMP or shown_state(scene) != before
        # The view may carry a style snapshot and a projection — keep the
        # menu and the projection buttons in step.
        sync = (getattr(self._window, "on_active_view_changed", None)
                or getattr(self._window, "_sync_style_menu", None))
        if sync is not None:
            sync()
        # Entities that just went invisible/unpickable leave the selection,
        # same as toggling their layer by hand.
        dead = [s for s in scene.selection
                if isinstance(s, (Face, Edge, Group))
                and not scene.entity_selectable(s)]
        for s in dead:
            scene.selection.discard(s)
        self.shown = view
        if changed:
            self._touch()
        else:
            self._window.viewport.update()
        self.refresh()
        dock = getattr(self._window, "layers_dock", None)
        if dock is not None:
            dock.panel.refresh()
        row = getattr(self._window, "_scene_tabs", None)
        if row is not None:
            row.mark_view(view)
        self._window.statusBar().showMessage(
            tr("Scene '{name}'", name=view.name), 2000)
        # The keyboard goes back to the model, as after a click on it: the
        # list kept the letters for its own search, so Z (Zoom), L (Line)…
        # pressed next did nothing, and «35mm» typed for Zoom was lost.
        self._window.viewport.setFocus(Qt.OtherFocusReason)

    def _on_item_changed(self, item, _column=0) -> None:
        if self._updating:
            return
        kind, obj = item.data(0, Qt.UserRole)
        new_name = item.text(0).strip()
        if kind == "scene":
            if obj is not None and new_name and new_name != obj.name:
                # Through the browser's rule: the sheet views that show
                # this scene follow the new name instead of losing it.
                self.rename(obj, new_name)
        elif new_name and new_name != obj:
            self.rename_folder(obj, new_name)
        self._shape = None
        self.refresh()

    def rename_view(self, view, name: str) -> bool:
        """Rename the scene ``view``, as one undo step (its row, the scene
        tabs, the composer's panel, Camera ▸ Scenes). False when nothing
        changed: an empty name, the same one, or another scene's."""
        name = (name or "").strip()
        if view is None or not name or name == view.name:
            return False
        return self.rename(view, name)

    def ask_rename(self, view, in_row: bool = False) -> None:
        """Ask for a new name of ``view`` in the program's name prompt (a
        scene tab: the name is asked where the user is). ``in_row`` (the
        panel's menu, Camera ▸ Scenes): in its row when the Scenes tab is
        in sight, as Layers and the Browser rename."""
        if view is None:
            return
        self.select_view(view)
        row = self.row_for(view)
        if (in_row and row is not None and self.tree.isVisible()
                and not row.isHidden()):
            self.tree.scrollToItem(row)
            self.tree.setCurrentItem(row)
            self.tree.editItem(row, 0)      # _on_item_changed renames
            return
        from views import prompts as _prompts
        name, ok = _prompts.get_text(
            self._window, tr("Rename Scene"), tr("Name:"), text=view.name)
        if ok:
            self.rename_view(view, name)

    def show_view(self, view, animate: bool = True) -> None:
        """Show the saved ``view`` (a double-click on its row, a click on a
        scene tab, Camera ▸ Scenes ▸ Show). With the document's transitions
        on (``scene.animation``) the camera glides there first, and the
        rest of the scene comes in when it arrives (views/scene_player.py).
        The glide moves the main viewport; with another view the one worked
        in, the scene comes in at once there."""
        if view is None:
            return
        w = self._window
        player = getattr(w, "scene_player", None)
        if player is not None:
            player.cancel()
        anim = getattr(self._scene(), "animation", None)
        seconds = anim.glide_seconds() if (animate and anim) else 0.0
        pick = getattr(w, "_active_view", None)
        main = pick is None or pick() is w.viewport
        if (player is not None and seconds > 0.0 and main
                and w.viewport.isVisible()
                and player.glide_to(view, seconds,
                                    lambda v: self.finish_view(v, False))):
            row = getattr(w, "_scene_tabs", None)
            if row is not None:
                row.mark_view(view)
            # The keyboard goes back to the model now, not on arrival (see
            # the end of ``_show``): a key pressed mid-glide stops it there.
            w.viewport.setFocus(Qt.OtherFocusReason)
            return
        self.finish_view(view)

    def finish_view(self, view, camera: bool = True) -> None:
        """Recall ``view``: its camera (unless a glide already took the
        camera there, ``camera=False``), layers, style, section…"""
        if view is None:
            return
        if not camera:
            self._show(view, camera=False)
            return
        self.activate_view(view)

    def rename(self, view, name: str) -> bool:
        """Rename ``view`` undoably; a name another scene has is refused
        with the Browser's message."""
        from core.saved_views import RenameSceneCommand
        history = self._history()
        self._begin_own()
        history.execute(RenameSceneCommand(view, name))
        if history.last_rejected is not None:
            self._window.statusBar().showMessage(tr(
                "Another scene is already called «{name}»",
                name=name.strip()), 3500)
            return False
        self.refresh()
        self._touch()
        return True

    def _tree_change(self, change) -> bool:
        """Run ``change(scene)`` (helpers of core.scene_folders) as one undo
        step; whether it changed anything."""
        from core import scene_folders as SF
        from core.history import SceneTreeCommand

        def run(scene) -> bool:
            before = SF.signature(scene)
            change(scene)
            return SF.signature(scene) != before
        history = self._history()
        self._begin_own()
        history.execute(SceneTreeCommand(run))
        if history.last_rejected is not None:
            return False
        self._shape = None
        self.refresh()
        self._touch()
        return True

    def rename_folder(self, old: str, new: str) -> bool:
        from core import scene_folders as SF
        new = new.strip()
        if not self._tree_change(lambda s: SF.rename_folder(s, old, new)):
            if new and new != old:
                self._window.statusBar().showMessage(tr(
                    "Another folder is already called «{name}»", name=new),
                    3500)
            return False
        if old in self._collapsed:
            self._collapsed.discard(old)
            self._collapsed.add(new)
        return True

    def _on_add_folder(self) -> None:
        """A new folder in the folder picked (or at the top), its name open
        to type over."""
        from core import scene_folders as SF
        parent = self._context_folder()
        made = []
        if not self._tree_change(lambda s: made.append(
                SF.add_folder(s, tr("Folder"), parent))):
            return
        row = self.folder_row(made[0]) if made else None
        self._select_row(row)
        if row is not None:
            self.tree.editItem(row, 0)

    def add_scene(self):
        """Keep the current view as a new scene («+» of the scene tabs):
        filed with the scene shown, since the panel may be out of sight;
        its tab is marked. The new scene."""
        from core import scene_folders as SF
        shown = self.shown
        folder = (SF.folder_of(self._scene(), shown)
                  if shown is not None else None)
        view = self._on_add(folder=folder)
        row = getattr(self._window, "_scene_tabs", None)
        if row is not None:
            row.mark_view(view)
        return view

    _CONTEXT = object()          # _on_add: the folder picked in the tree

    def _live_view(self):
        """The camera and style a new or updated scene takes: with several
        views, the active one's (its own camera, projection and style)."""
        w = self._window
        pick = getattr(w, "_active_view", None)
        vp = pick() if pick is not None else w.viewport
        active = getattr(w, "active_style", None)
        return vp.camera, (active() if active is not None else None)

    def _on_add(self, folder=_CONTEXT):
        """A scene from the current view, in the folder picked (or
        ``folder``); it becomes the current row. The new scene."""
        from core.history import AddSceneCommand
        from core.saved_views import SavedView
        scene = self._scene()
        if folder is ScenesPanel._CONTEXT:
            folder = self._context_folder()
        base = tr("Scene")
        n = 1
        taken = {v.name for v in scene.saved_views}
        while f"{base} {n}" in taken:
            n += 1
        camera, style = self._live_view()
        view = SavedView.capture(f"{base} {n}", scene, camera, style)
        view.folder = folder
        self._begin_own()
        self._history().execute(AddSceneCommand(view))
        self.select_view(view)
        self._touch()
        return view

    def _on_update(self) -> None:
        self.update_view(self.current_view())

    def update_view(self, view) -> None:
        """Keep the current view in the scene ``view``, as one undo step
        (the bar, the right-click menus, Camera ▸ Scenes)."""
        if view is None:
            return
        from core.history import UpdateSceneCommand
        self._begin_own()
        self._history().execute(
            UpdateSceneCommand(view, *self._live_view()))
        self._touch()
        self.refresh()                     # its picture is drawn again
        self._window.statusBar().showMessage(
            tr("Scene '{name}' updated", name=view.name), 2000)

    def drop_rows(self, token, rows) -> None:
        """Rows dropped: into a folder, or right before a scene in its
        folder — one undo step. The scene tabs and the sheets' list follow
        the new order."""
        from shiboken6 import isValid
        from core import scene_folders as SF
        rows = [r for r in rows if isValid(r)]
        views = [r.data(0, Qt.UserRole)[1] for r in rows
                 if r.data(0, Qt.UserRole)[0] == "scene"]
        folders = [r.data(0, Qt.UserRole)[1] for r in rows
                   if r.data(0, Qt.UserRole)[0] == "folder"]
        kind, obj = token
        scene = self._scene()
        if kind == "before":
            folder = SF.folder_of(scene, obj)
            before = None if any(obj is v for v in views) else obj
        else:
            folder, before = obj, None
        if folder is not None:
            self._collapsed.discard(folder)
        self._tree_change(lambda s: SF.move_rows(s, views, folders, folder,
                                                 before))

    def move_view(self, view, index: int) -> None:
        """Move ``view`` to ``index`` of the list (a scene tab dragged),
        as one undo step. Folders keep together: it lands right before the
        scene that comes after it there, in that scene's folder — what a
        drop on that row does; at the end, after the scene before it."""
        from core import scene_folders as SF
        scene = self._scene()
        if view is None or not any(v is view for v in scene.saved_views):
            return
        order = [v for v in scene.saved_views if v is not view]
        index = max(0, min(int(index), len(order)))
        if index < len(order):
            nxt = order[index]
            folder, before = SF.folder_of(scene, nxt), nxt
        else:
            prev = order[-1] if order else None
            folder = SF.folder_of(scene, prev) if prev is not None else None
            before = None
        self._tree_change(
            lambda s: SF.move_rows(s, [view], [], folder, before))

    def _on_move(self, step: int) -> None:
        """One place up or down for the current scene, among the scenes of
        its folder (Alt+↑/↓, the right-click menu)."""
        from core import scene_folders as SF
        view = self.current_view()
        if view is None:
            return
        scene = self._scene()
        folder = SF.folder_of(scene, view)
        mates = list(SF.scenes_in(scene, folder))
        at = next(i for i, v in enumerate(mates) if v is view)
        to = at + step
        if not 0 <= to < len(mates):
            return
        rest = [v for v in mates if v is not view]
        before = rest[to] if to < len(rest) else None
        self._tree_change(
            lambda s: SF.move_rows(s, [view], [], folder, before))
        self.select_view(view)

    def delete_row(self) -> None:
        """Delete (the key or the menu): the scenes picked go, one undo
        step; a folder goes and what it held stays, one level up."""
        folders = [it.data(0, Qt.UserRole)[1]
                   for it in self.tree.selectedItems()
                   if it.data(0, Qt.UserRole)[0] == "folder"]
        if not folders:
            self._on_delete()
            return
        from core import scene_folders as SF
        views = self.selected_views()

        def change(scene) -> None:
            for f in folders:
                SF.delete_folder(scene, f)
            scene.saved_views[:] = [v for v in scene.saved_views
                                    if not any(v is d for d in views)]
        self._tree_change(change)

    def _on_delete(self) -> None:
        views = self.selected_views()
        if not views:
            view = self.current_view()
            views = [view] if view is not None else []
        self.delete_views(views)

    def delete_views(self, views) -> None:
        """Delete these scenes, as one undo step (Delete, the menus)."""
        views = [v for v in views if v is not None]
        if not views:
            return
        from core.history import DeleteScenesCommand
        self._begin_own()
        self._history().execute(DeleteScenesCommand(views))
        self.refresh()
        self._touch()

    def _begin_own(self) -> None:
        """An edit of the scenes from here begins: it changes no picture
        but the ones it names (keyed by contents), so pictures up to date
        before it stay so after it — :meth:`_touch` closes it."""
        self._own_fresh = (
            self._scene().content_version == self._model_seen
            and not self._old_timer.isActive())

    def _touch(self) -> None:
        scene = self._scene()
        scene.version += 1
        if getattr(self, "_own_fresh", False):
            self._model_seen = scene.content_version
            self._old_timer.stop()
        self._own_fresh = False
        self._window.viewport.update()


class ScenesDock(QDockWidget):
    """Sidebar tab **Scenes**, beside Layers (#1158) — it was a section of
    Properties."""

    def __init__(self, window) -> None:
        super().__init__(tr("Scenes"), window)
        self.setObjectName("tray_scenes")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        self.setFeatures(QDockWidget.DockWidgetMovable
                         | QDockWidget.DockWidgetClosable)
        self.panel = ScenesPanel(window)
        self.setWidget(self.panel)
        self.setMinimumWidth(240)

    def on_scene_changed(self) -> None:
        self.panel.refresh()


class StylesDock(QDockWidget):
    """Sidebar tab **Styles**: the style editor (StylesPanel) among the
    other panels, closed until the user enables it in the panels list.
    The Styles toolbar button opens it for a while when it is closed
    (MainWindow.show_tray_temporarily) — it used to be a window of its
    own."""

    def __init__(self, window, panel) -> None:
        from PySide6.QtWidgets import QScrollArea
        super().__init__(tr("Styles"), window)
        self.setObjectName("tray_styles")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        self.setFeatures(QDockWidget.DockWidgetMovable
                         | QDockWidget.DockWidgetClosable)
        self.panel = panel
        # Scrolls in a short window instead of squeezing the editor.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel.setMinimumHeight(420)
        scroll.setWidget(panel)
        self.setWidget(scroll)
        self.setMinimumWidth(240)
#: The BIM panel's buttons: less padding than a dialog's, for a narrow tray.
_SLIM_BUTTON = "padding:2px 8px;"


def _fmt_metrado(metrado, unit: str) -> str:
    """A budget measure as the BIM panel shows it: «12.40 m²», «3 und»."""
    if metrado is None:
        return "—"
    pretty = {"m2": "m²", "m3": "m³"}.get(unit, unit)
    if unit == "und":
        return f"{metrado:.0f} {pretty}"
    return f"{metrado:.2f} {pretty}"


#: The BIM takeoff's columns. Class and Name always show; the others are
#: switched by the header's columns button, as in the Browser.
BIM_COL_CLASS, BIM_COL_NAME, BIM_COL_TAKEOFF, BIM_COL_VOL, BIM_COL_OUTLINE = \
    range(5)
#: A foldable takeoff row's key (its group or heading), kept over a rebuild.
_BIM_FOLD_KEY = Qt.UserRole + 2


def _bim_fold_key(g) -> str:
    """A group's row key in the BIM tree: its ``uid``, kept in the file,
    so a branch folded there is folded again after reopening (#1694)."""
    return f"group:{getattr(g, 'uid', None) or id(g)}"
#: (column, header label, starts shown).
BIM_OPTIONAL_COLUMNS = ((BIM_COL_TAKEOFF, "Takeoff", True),
                        (BIM_COL_VOL, "Vol m³", True),
                        (BIM_COL_OUTLINE, "Outline path", True))


class _BimTree(SideTree):
    """The takeoff's tree: the Browser's strip for the columns button and
    its row tones, without the drag and drop — nothing is filed here."""

    def __init__(self, panel) -> None:
        super().__init__(panel)
        from PySide6.QtWidgets import QAbstractItemView
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self.setDragDropMode(QAbstractItemView.NoDragDrop)


def _group_label(g) -> str:
    """A group's name as the takeoff shows it — the Browser's word for an
    unnamed one."""
    from core import outliner
    return g.name or (tr("Component") if outliner.kind(g) == "component"
                      else tr("Group"))


class BimPanel(QWidget):
    """BIM tagging (the thesis layer): mark the selected geometry as an IFC
    object — class + name — and read its LIVE quantities. Freeform stays
    freeform; a tag is metadata the takeoff (and the future IFC export)
    consumes. Untagged geometry is just drawing."""

    #: The ways to structure the rows, in combo order: (key, label).
    GROUPINGS = (("group", "Group by group"),
                 ("class", "Group by IFC class"),
                 ("name", "Group by name"),
                 ("none", "No grouping"))
    #: QSettings keys of the grouping, of the classes the funnel hides and
    #: of the columns switched off.
    GROUP_KEY = "bim/group_by"
    HIDDEN_KEY = "bim/hidden_classes"
    COLUMNS_KEY = "bim/hidden_columns"

    def hidden_columns(self) -> set:
        """The optional columns switched off; none saved yet: the ones that
        start hidden (as the Browser reads its own)."""
        raw = QSettings().value(self.COLUMNS_KEY)
        if raw is None:
            return {c for c, _l, shown in BIM_OPTIONAL_COLUMNS if not shown}
        if isinstance(raw, str):
            raw = [x for x in raw.split(",") if x]
        out = set()
        for x in raw or ():
            try:
                out.add(int(x))
            except (TypeError, ValueError):
                pass
        return out

    def set_column_shown(self, col: int, shown: bool) -> None:
        hidden = self.hidden_columns()
        (hidden.discard if shown else hidden.add)(col)
        # «,» for none: an empty value would read as «nothing saved».
        QSettings().setValue(self.COLUMNS_KEY, ",".join(
            str(c) for c in sorted(hidden)) or ",")
        self._apply_column_choice()

    def _apply_column_choice(self) -> None:
        hidden = self.hidden_columns()
        for col, _label, _shown in BIM_OPTIONAL_COLUMNS:
            self.tree.setColumnHidden(col, col in hidden)
        self._place_columns_button()

    def _columns_menu(self):
        """Which columns show — the Browser's menu: it stays open while
        columns are switched; «Show all columns» turns every one on and
        «Default columns» puts back the ones that start shown."""
        menu = StayOpenMenu(self)
        hidden = self.hidden_columns()
        show_all = menu.addAction(tr("Show all columns"))
        show_all.setProperty("keep_open", True)
        menu.addSeparator()
        switches = []
        for col, label, _shown in BIM_OPTIONAL_COLUMNS:
            act = menu.addAction(tr(label))
            act.setCheckable(True)
            act.setChecked(col not in hidden)
            act.toggled.connect(lambda on, c=col: self.set_column_shown(c, on))
            switches.append(act)
        menu.addSeparator()
        defaults = menu.addAction(tr("Default columns"))
        defaults.setProperty("keep_open", True)

        def all_on() -> None:
            for act in switches:
                act.setChecked(True)             # each switch applies itself

        def back_to_defaults() -> None:
            for (_c, _l, shown), act in zip(BIM_OPTIONAL_COLUMNS, switches):
                act.setChecked(shown)
        show_all.triggered.connect(all_on)
        defaults.triggered.connect(back_to_defaults)
        return menu

    def _on_header_menu(self, pos) -> None:
        self._columns_menu().exec(self.tree.header().mapToGlobal(pos))

    def _on_columns_button(self) -> None:
        b = self._columns_button
        self._columns_menu().exec(b.mapToGlobal(b.rect().bottomLeft()))

    def _place_columns_button(self) -> None:
        """At the header's right end, as tall as the header; «+2» says how
        many columns are left to turn on, «⋮» none — the Browser's button."""
        b = getattr(self, "_columns_button", None)
        if b is None:
            return
        head = self.tree.header()
        n = len(self.hidden_columns())
        b.setText(f"+{n}" if n else "⋮")
        font = b.font()
        font.setBold(bool(n))
        b.setFont(font)
        width = max(max(head.height(), 18), b.sizeHint().width())
        if self.tree.button_strip != width:
            self.tree.button_strip = width
            self.tree.updateGeometries()
        g = head.geometry()
        b.setGeometry(g.right() + 1, g.top(), width, g.height())
        b.raise_()

    def eventFilter(self, obj, ev) -> bool:
        from PySide6.QtCore import QEvent
        if obj is self.tree.header() and ev.type() in (QEvent.Resize,
                                                       QEvent.Show):
            self._place_columns_button()
        return super().eventFilter(obj, ev)

    @property
    def group_by(self) -> str:
        v = str(QSettings().value(self.GROUP_KEY, "group") or "group")
        return v if v in dict(self.GROUPINGS) else "group"

    def set_group_by(self, how: str) -> None:
        """Structure the rows by the groups that hold them, by IFC class,
        by name or not at all — a way of reading the takeoff, remembered
        between sessions; nothing is measured again."""
        how = how if how in dict(self.GROUPINGS) else "group"
        QSettings().setValue(self.GROUP_KEY, how)
        i = [k for k, _l in self.GROUPINGS].index(how)
        if self.group_box.currentIndex() != i:
            self.group_box.blockSignals(True)
            self.group_box.setCurrentIndex(i)
            self.group_box.blockSignals(False)
        self._build_tree()

    @property
    def hidden_classes(self) -> set:
        """The IFC classes the funnel leaves out — stored as the hidden
        ones, so a class tagged for the first time shows."""
        v = QSettings().value(self.HIDDEN_KEY, []) or []
        return {v} if isinstance(v, str) else set(v)

    def set_hidden_classes(self, classes) -> None:
        QSettings().setValue(self.HIDDEN_KEY, sorted(classes))
        self._show_filter_state()
        self._apply_filter()

    def __init__(self, window) -> None:
        super().__init__()
        from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLineEdit,
                                       QPushButton, QVBoxLayout)
        self._window = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)

        row = QHBoxLayout()
        self.class_box = QComboBox()
        from core.bim import IFC_CLASSES
        from views.bim_labels import class_label
        for code in IFC_CLASSES:
            self.class_box.addItem(class_label(code), code)
        self.class_box.setAccessibleName(tr("IFC Class"))
        self.class_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.class_box.setMinimumContentsLength(16)
        self.class_box.view().setMinimumWidth(300)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("Name (e.g. Wall axis A)"))
        self.name_edit.setAccessibleName(tr("Name"))
        lay.addWidget(self.class_box)
        row.addWidget(self.name_edit, 1)
        lay.addLayout(row)

        # Tag, Untag and Tag as you draw on one row, the buttons slim: the
        # takeoff below gets the height. Wraps in a narrow tray.
        btns = FlowLayout(spacing=4)
        tag_btn = QPushButton(tr("Tag selection"))
        tag_btn.setToolTip(tr(
            "Mark the selected faces / group as this IFC object"))
        tag_btn.clicked.connect(self._on_tag)
        untag_btn = QPushButton(tr("Untag"))
        untag_btn.clicked.connect(self._on_untag)
        for b in (tag_btn, untag_btn):
            b.setStyleSheet(_SLIM_BUTTON)
        btns.addWidget(tag_btn)
        btns.addWidget(untag_btn)

        # Active class (tag-as-you-draw): while checked, every face you draw
        # is stamped with the class/name above, and pushing it extends the
        # tag to the whole solid. One BIM object per activation.
        self.active_check = QCheckBox(tr("Tag as you draw"))
        self.active_check.setToolTip(tr(
            "New geometry assumes this class while active — each trace "
            "becomes its own BIM object with this name"))
        self.active_check.toggled.connect(self._on_active_toggle)
        self.class_box.currentIndexChanged.connect(self._rearm_active)
        self.name_edit.editingFinished.connect(self._rearm_active)
        btns.addWidget(self.active_check)
        lay.addLayout(btns)

        # Search, class filter and grouping: ways of reading the takeoff —
        # the funnel and the grouping are remembered between sessions.
        from views.outliner import _tool_button
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr(
            "Search name, class or outline… (* and ? work)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        bar.addWidget(self.search, 1)
        self.filter_btn = _tool_button("", tr("Filter by IFC class"),
                                       self._open_class_menu)
        bar.addWidget(self.filter_btn)
        self.group_box = QComboBox()
        for key, label in self.GROUPINGS:
            self.group_box.addItem(tr(label), key)
        self.group_box.setCurrentIndex(
            [k for k, _l in self.GROUPINGS].index(self.group_by))
        self.group_box.setToolTip(tr("How the rows are structured"))
        self.group_box.currentIndexChanged.connect(
            lambda _i: self.set_group_by(self.group_box.currentData()))
        bar.addWidget(self.group_box)
        # Expand all / Collapse all, as in the Browser and Layers (#1694).
        from views.side_tree import fold_button
        self.expand_btn = fold_button(self._expand_or_collapse)
        bar.addWidget(self.expand_btn)
        lay.addLayout(bar)
        self._query = ""
        self._show_filter_state()

        self.tree = _BimTree(self)
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels([tr("Class"), tr("Name"), tr("Takeoff"),
                                   tr("Vol m³"), tr("Outline path")])
        # Rows sit in the groups that hold them, as the Browser shows them:
        # a tagged group is the parent of what is tagged inside it.
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(12)
        self.tree.setColumnWidth(BIM_COL_CLASS, 110)
        self.tree.setColumnWidth(BIM_COL_NAME, 90)
        self.tree.setColumnWidth(BIM_COL_TAKEOFF, 64)
        self.tree.setColumnWidth(BIM_COL_VOL, 56)
        # Which columns show: right-click on the header, or the button at
        # its right end — the Browser's way, remembered.
        head = self.tree.header()
        head.setContextMenuPolicy(Qt.CustomContextMenu)
        head.customContextMenuRequested.connect(self._on_header_menu)
        self._columns_button = _HeaderButton(self.tree)
        self._columns_button.setToolTip(tr(
            "Columns: show or hide Takeoff, Vol m³ and Outline path"))
        self._columns_button.clicked.connect(self._on_columns_button)
        head.installEventFilter(self)
        self.tree.horizontalScrollBar().valueChanged.connect(
            lambda _v: self._place_columns_button())
        head.sectionResized.connect(
            lambda *_a: self._place_columns_button())
        self._apply_column_choice()
        self.tree.itemClicked.connect(self._on_pick_object)
        self.tree.itemExpanded.connect(self._fit_tree)
        self.tree.itemCollapsed.connect(self._fit_tree)
        self._building = False
        self.tree.itemExpanded.connect(lambda it: self._on_folded(it, True))
        self.tree.itemCollapsed.connect(lambda it: self._on_folded(it, False))
        lay.addWidget(self.tree)

        from core.turkiye_delivery import ui as delivery_ui
        delivery = QPushButton(delivery_ui("Türkiye delivery information"))
        delivery.clicked.connect(self._on_delivery_information)
        lay.addWidget(delivery)
        exp_row = FlowLayout(spacing=4)      # wraps in a narrow tray
        exp = QPushButton(tr("Export all CSV…"))
        exp.setToolTip(tr(
            "The whole takeoff table — the bridge to IngePresupuestos"))
        exp.clicked.connect(self._on_export_csv)
        exp_shown = QPushButton(tr("Export shown CSV…"))
        exp_shown.setToolTip(tr(
            "Only the objects the search and the class filter show"))
        exp_shown.clicked.connect(lambda: self._on_export_csv(shown=True))
        for b in (exp, exp_shown):
            b.setStyleSheet(_SLIM_BUTTON)
        exp_row.addWidget(exp)
        exp_row.addWidget(exp_shown)
        lay.addLayout(exp_row)
        self._objects: list = []
        self._containers: list = []
        self._head_rows: list = []
        self._up: dict = {}
        self.refresh()

    def _scene(self):
        return self._window.viewport.scene

    def _on_delivery_information(self):
        self._window.viewport.end_group_edit()
        from views.turkiye_delivery import DeliveryDialog
        DeliveryDialog(self._window).exec()

    @property
    def _folded(self) -> set:
        """The branches folded shut, by row key (``class:…``, ``name:…``,
        ``group:<uid>``) — the document's own set, saved with it
        (#1694)."""
        from core.tree_folds import BIM, folds
        return folds(self._scene(), BIM)

    def _on_folded(self, item, opened: bool) -> None:
        if self._building:
            return
        key = item.data(0, _BIM_FOLD_KEY)
        if isinstance(key, str):
            if opened:
                self._folded.discard(key)
            else:
                self._folded.add(key)
        self._update_expand_button()

    # ---- ⊞ expand / ⊟ collapse ------------------------------------------------
    def _update_expand_button(self) -> None:
        from views.side_tree import foldable_rows, show_folds
        show_folds(getattr(self, "expand_btn", None),
                   foldable_rows(self.tree))

    def _expand_or_collapse(self) -> None:
        from views.side_tree import all_open, fold_all, foldable_rows
        rows = foldable_rows(self.tree)
        # One height fit for the lot: one per row walked the whole list
        # each time (a 500-object takeoff, 09-12).
        self._bulk_fold = True
        try:
            fold_all(rows, not all_open(rows))
        finally:
            self._bulk_fold = False
        self._fit_tree()
        self._update_expand_button()

    def _fit_tree(self, *_a) -> None:
        """``fit_rows`` for the rows an open branch shows, not only the top."""
        if getattr(self, "_bulk_fold", False):
            return
        from views.side_tree import tree_rows
        rows = 0
        for item in tree_rows(self.tree, shown_only=True):
            p = item.parent()
            while p is not None and p.isExpanded():
                p = p.parent()
            rows += p is None
        fit_rows(self.tree, rows=rows)

    # ---- Actions -------------------------------------------------------------
    def _on_tag(self) -> None:
        from core.bim import next_object_id, tag_faces, tag_group
        scene = self._scene()
        faces = [s for s in scene.selection if isinstance(s, Face)]
        groups = [s for s in scene.selection if isinstance(s, Group)]
        cls = self.class_box.currentData()
        name = self.name_edit.text().strip()
        tagged = 0
        for g in groups:
            tag_group(g, cls, name or g.name)
            tagged += 1
        if faces:
            selected = set(faces)
            ids = {f.attrs.get("ifc", {}).get("id") for f in faces}
            # Editing the complete object's metadata keeps its identity.
            # A partial selection is a new object split from the old one.
            existing = next(iter(ids)) if len(ids) == 1 else None
            complete = existing is not None and all(
                f in selected for f in scene.mesh.faces
                if f.attrs.get("ifc", {}).get("id") == existing)
            obj_id = existing if complete else next_object_id(scene)
            tag_faces(faces, cls, name, obj_id)
            tagged += 1
        if not tagged:
            self._window.statusBar().showMessage(
                tr("Select faces (or a group) to tag first"), 2500)
            return
        scene.version += 1
        self._window.viewport.update()
        self.refresh()

    def _on_active_toggle(self, checked: bool) -> None:
        scene = self._scene()
        if checked:
            cls = self.class_box.currentData()
            name = (self.name_edit.text().strip()
                    or cls.removeprefix("Ifc"))
            # Class + name only: each draw commit allocates its own object id
            # (one wall per trace = one BIM object, honest per-object metrado).
            scene.active_ifc = {"class": cls, "name": name}
            self._window.statusBar().showMessage(tr(
                "Drawing as {name} ({cls}) — new geometry assumes this tag",
                name=name, cls=cls), 4000)
        else:
            scene.active_ifc = None

    def _rearm_active(self, *_) -> None:
        """Changing class/name while active updates what new traces assume."""
        if self.active_check.isChecked():
            self._on_active_toggle(True)

    def _on_untag(self) -> None:
        from core.bim import untag_faces, untag_group
        scene = self._scene()
        untag_faces(s for s in scene.selection if isinstance(s, Face))
        for g in scene.selection:
            if isinstance(g, Group):
                untag_group(g)
        scene.version += 1
        self._window.viewport.update()
        self.refresh()

    def _on_pick_object(self, item, _col) -> None:
        """Clicking a row selects the object's geometry in the viewport; a
        group row selects that group."""
        idx = item.data(0, Qt.UserRole)
        if not isinstance(idx, int):
            return
        vp = self._window.viewport
        scene = self._scene()
        if idx < 0:
            self._pick_container(self._containers[-idx - 1])
            return
        if idx >= len(self._objects):
            return
        obj = self._objects[idx]
        # A grouped object is selected where it sits: the groups around it
        # open, as the Browser opens them to pick a nested row.
        target = obj.get("group") or obj.get("owner")
        if target is not None:
            from core import outliner
            from views.outliner import open_to
            path = outliner.path_to(scene.groups, target)
            if "owner" in obj and path is not None:
                path = path + [target]
            if path is None or not open_to(vp, path):
                vp.flash_status(tr(
                    "A group around it is hidden or locked: show or unlock "
                    "it to select inside"), 3500)
                return
        scene.selection.clear()
        if "group" in obj:
            scene.selection.add(obj["group"])
        elif "owner" in obj:
            # Opening a copy edits a world copy of its mesh: the faces are
            # found again by their tag.
            scene.selection.update(
                f for f in scene.mesh.faces
                if (f.attrs.get("ifc") or {}).get("id") == obj["tag_id"])
        else:
            scene.selection.update(obj["faces"])
        scene.bump_view()
        vp.update()

    def _pick_container(self, g) -> None:
        """Select an untagged group that holds tagged objects."""
        from core import outliner
        from views.outliner import open_to
        vp = self._window.viewport
        scene = self._scene()
        path = outliner.path_to(scene.groups, g)
        if path is None or not open_to(vp, path):
            vp.flash_status(tr(
                "A group around it is hidden or locked: show or unlock "
                "it to select inside"), 3500)
            return
        scene.selection.clear()
        scene.selection.add(g)
        scene.bump_view()
        vp.update()

    def _on_export_csv(self, shown: bool = False) -> None:
        from core.bim import quantities_csv
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export quantities CSV"), "metrado.csv",
            tr("CSV (*.csv);;All files (*)"))
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(quantities_csv(
                self._scene(), self.shown_objects() if shown else None))
        self._window.statusBar().showMessage(
            tr("Quantities exported to {path}", path=path), 4000)

    # ---- Model → view ----------------------------------------------------------
    def refresh(self) -> None:
        from core.bim import collect_objects
        # File ▸ New (scene.clear) drops the active class — mirror it in the UI.
        if self.active_check.isChecked() and not self._scene().active_ifc:
            self.active_check.blockSignals(True)
            self.active_check.setChecked(False)
            self.active_check.blockSignals(False)
        # The takeoff reads geometry and tags, never the selection: a
        # view-only change (a click, a box selection) keeps the last one.
        # Re-measuring 238 rebar bars on every selection took 25 s (#857).
        scene = self._scene()
        key = (id(scene), scene.content_version)
        if key == getattr(self, "_takeoff_key", None):
            return
        self._takeoff_key = key
        # Nothing tagged at the last takeoff, and only commands that keep
        # every tag since (a Move, a Rotate): still nothing — without the
        # walk of every group (26 ms per edit on the 21 406 of #158).
        hist = getattr(self._window.viewport, "history", None)
        if (hist is not None and not self._objects
                and getattr(self, "_untagged_scene", None) == id(scene)
                and hist.tags_cv == scene.content_version):
            return
        # The rows are rebuilt below, and opening a group is a change of
        # content: what the user folded survives it (#1117) — _build_tree
        # reads each folded row's key before it clears the table.
        # A memo per panel: an edit re-measures only the objects it touched.
        memo = self.__dict__.setdefault("_takeoff_memo", {})
        self._objects = collect_objects(scene, memo)
        self._untagged_scene = None if self._objects else id(scene)
        if hist is not None:
            hist.tags_cv = scene.content_version
        # Nothing to hang from the groups: no map of the tree to build
        # (6.5 ms on the 21 406 groups of #158).
        self._up = {}
        if self._objects:
            from core import outliner
            self._up = outliner.parents(scene.groups)
            self._set_outlines()
        self._build_tree()

    def holds_a_closed_document(self) -> bool:
        """Whether the model has none of the groups the last takeoff holds:
        New or Open (both load into the same scene). After a delete the
        rest is still there, and what was measured of it is worth keeping."""
        held = {id(g) for o in self._objects
                for g in (o.get("group"), o.get("owner")) if g is not None}
        if not held:
            return False
        from core import outliner
        return held.isdisjoint(
            id(g) for g, _p, _d in outliner.walk(self._scene().groups))

    def forget_takeoff(self) -> None:
        """Drop the last takeoff: its objects hold their groups and world
        faces, and a hidden panel waiting to be shown would keep a closed
        document in memory. The next refresh measures the model anew."""
        self._building = True
        try:
            self.tree.clear()
        finally:
            self._building = False
        self._objects = []
        self._containers = []
        self._head_rows = []
        self._up = {}
        self._untagged_scene = None
        self._takeoff_key = None
        self._takeoff_memo = {}

    def _set_outlines(self) -> None:
        """Each object's place in the model's outline, «Group 1/Group 2»:
        the groups around a tagged group, or the group whose mesh holds the
        tagged faces and the ones around it; loose faces sit at the top
        («»). One walk per group, shared by everything inside it."""
        up = self._up
        paths: dict = {}

        def path_of(g) -> str:
            if g is None:
                return ""
            p = paths.get(id(g))
            if p is None:
                above = path_of(up.get(id(g)))
                p = paths[id(g)] = (above + "/" if above else "") + \
                    _group_label(g)
            return p
        for obj in self._objects:
            if "group" in obj:
                obj["outline"] = path_of(up.get(id(obj["group"])))
            else:
                obj["outline"] = path_of(obj.get("owner"))

    def _object_item(self, idx: int, obj: dict):
        """The row of one takeoff object. The takeoff column shows the
        class's budget measure (wall face m², column m³, pile m, door und)
        — the number the IFC/CSV export carries to IngePresupuestos, not
        the shell area."""
        from PySide6.QtWidgets import QTreeWidgetItem
        from core.bim import object_metrado
        from core.units import localized, model_units_of
        from views.bim_labels import class_label, short_class_label
        vol = "—" if obj["volume"] is None else f"{obj['volume']:.2f}"
        # The model's decimal separator (#1207: Turkish documents use «,»).
        settings = model_units_of(self._scene())
        measure = object_metrado(obj)
        met = localized(_fmt_metrado(*measure), settings)
        vol = localized(vol, settings)
        outline = obj.get("outline", "")
        item = QTreeWidgetItem([
            short_class_label(obj["class"]), obj["name"], met, vol, outline])
        item.setToolTip(BIM_COL_CLASS, class_label(obj["class"]))
        item.setData(0, Qt.UserRole, idx)
        if obj["volume"] is None:
            item.setToolTip(BIM_COL_VOL, tr(
                "Not watertight on its own — no volume"))
        if measure[0] is None:
            # Never a made-up number: the CSV and the IFC leave it out too.
            item.setToolTip(BIM_COL_TAKEOFF, tr(
                "Its shape gives no reliable measure — no takeoff"))
        if outline:
            item.setToolTip(BIM_COL_OUTLINE, outline)
        return item

    def _build_tree(self) -> None:
        """The rows of the last takeoff, structured as the Group box says;
        then the search and the funnel hide what they leave out. A branch
        the user folded stays folded: picking a nested row opens the groups
        around it, which rebuilds the list. What is folded is the
        document's (:attr:`_folded`): it opens folded as it was saved."""
        folded = set(self._folded)
        self._building = True
        try:
            self._fill_tree(folded)
        finally:
            self._building = False
        self._apply_filter()

    def _fill_tree(self, folded: set) -> None:
        from views.side_tree import tree_rows
        self.tree.clear()
        self._containers = []
        self._head_rows = []
        if self._objects:
            how = self.group_by
            if how in ("class", "name"):
                self._build_headed(how)
            elif how == "none":
                self._build_flat()
            else:
                self._build_by_group()
            folded.discard(None)
            # Silent: the filter after this fits the height once. A fit per
            # opened row walked the whole list each time — 4 s to pick a
            # nested object in a 500-object takeoff (09-12).
            self.tree.blockSignals(True)
            try:
                self.tree.expandAll()
                if folded:
                    for item in tree_rows(self.tree):
                        if item.data(0, _BIM_FOLD_KEY) in folded:
                            item.setExpanded(False)
            finally:
                self.tree.blockSignals(False)

    def _build_flat(self) -> None:
        """No grouping: one row per object, by class and name."""
        objs = self._objects
        order = sorted(range(len(objs)), key=lambda i: (
            objs[i]["class"], (objs[i]["name"] or "").casefold()))
        self.tree.addTopLevelItems(
            [self._object_item(i, objs[i]) for i in order])

    def _build_headed(self, how: str) -> None:
        """One heading per IFC class (``how`` = ``class``) or per name
        (``name``), the objects under it — a tagged group is one row among
        them; the groups that only hold tagged objects are not shown. The
        heading's count and totals are set by the filter, for the rows it
        shows."""
        from PySide6.QtWidgets import QTreeWidgetItem
        objs = self._objects
        by_key: dict = {}
        for i, obj in enumerate(objs):
            key = obj["class"] if how == "class" else (obj["name"] or "")
            by_key.setdefault(key, []).append(i)
        if how == "class":
            keys = sorted(by_key)
            order = lambda i: (objs[i]["name"] or "").casefold()  # noqa: E731
        else:
            keys = sorted(by_key, key=str.casefold)
            order = lambda i: (objs[i]["class"],  # noqa: E731
                               objs[i].get("outline", "").casefold())
        for key in keys:
            if how == "class":
                from views.bim_labels import short_class_label
                label = short_class_label(key)
            else:
                label = key or tr("(no name)")
            head = QTreeWidgetItem([label])
            head.setData(0, Qt.UserRole, f"{how}:{key}")
            head.setData(0, Qt.UserRole + 1, label)
            head.setData(0, _BIM_FOLD_KEY, f"{how}:{key}")
            font = head.font(0)
            font.setBold(True)
            for col in range(self.tree.columnCount()):
                head.setFont(col, font)
            head.setToolTip(0, key)
            head.addChildren([self._object_item(i, objs[i])
                              for i in sorted(by_key[key], key=order)])
            self._head_rows.append(head)
            self.tree.addTopLevelItem(head)

    def _build_by_group(self) -> None:
        """Rows sit in the groups that hold them, as the Browser shows
        them: a tagged group is the parent of what is tagged inside it."""
        from PySide6.QtWidgets import QTreeWidgetItem
        up = self._up
        tagged_rows: dict = {}
        group_rows: dict = {}

        def row_for(g):
            """The row a group's tagged contents hang from (made on demand,
            with the rows of the groups around it)."""
            if g is None:
                return None
            row = tagged_rows.get(id(g)) or group_rows.get(id(g))
            if row is not None:
                return row
            row = QTreeWidgetItem([_group_label(g)])
            row.setData(0, Qt.UserRole, -len(self._containers) - 1)
            row.setData(0, _BIM_FOLD_KEY, _bim_fold_key(g))
            self._containers.append(g)
            font = row.font(0)
            font.setItalic(True)
            row.setFont(0, font)
            row.setToolTip(0, tr("Group — click to select it"))
            group_rows[id(g)] = row
            parent = row_for(up.get(id(g)))
            if parent is None:
                self.tree.addTopLevelItem(row)
            else:
                parent.addChild(row)
            row.setFirstColumnSpanned(True)
            return row

        for idx, obj in enumerate(self._objects):
            item = self._object_item(idx, obj)
            if "group" in obj:
                g = obj["group"]
                stale = group_rows.pop(id(g), None)
                tagged_rows[id(g)] = item
                item.setData(0, _BIM_FOLD_KEY, _bim_fold_key(g))
                if stale is not None:
                    # Its contents came first: move them under the object row.
                    item.addChildren(stale.takeChildren())
                    (stale.parent() or self.tree.invisibleRootItem()
                     ).removeChild(stale)
                parent = row_for(up.get(id(g)))
            else:
                parent = row_for(obj.get("owner"))
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)

    # ---- Search and class filter -------------------------------------------
    def _on_search(self, text: str) -> None:
        self._query = text.strip().casefold()
        self._apply_filter()

    def _passes(self, obj: dict, hidden: set | None = None) -> bool:
        """Whether an object passes the search and the funnel."""
        from core.bim import object_matches
        hidden = self.hidden_classes if hidden is None else hidden
        return obj["class"] not in hidden and object_matches(obj, self._query)

    def _apply_filter(self) -> None:
        """Hide the rows the search and the funnel leave out — no rebuild,
        only each row's flag. A group, class or name heading shows while a
        row under it does; a tagged group's row also while it passes."""
        hidden = self.hidden_classes
        objs = self._objects
        active = bool(self._query) or bool(hidden)

        def visit(item) -> bool:
            kids = [visit(item.child(i)) for i in range(item.childCount())]
            idx = item.data(0, Qt.UserRole)
            shown = any(kids)
            if isinstance(idx, int) and 0 <= idx < len(objs):
                shown = shown or not active or self._passes(objs[idx], hidden)
            if item.isHidden() == shown:
                item.setHidden(not shown)
            return shown

        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            visit(root.child(i))
        for head in self._head_rows:
            self._set_head_totals(head)
        self._fit_tree()
        self._update_expand_button()

    def _set_head_totals(self, head) -> None:
        """A heading's count and totals over the rows it shows: the takeoff
        when they share a unit, the volume when every one has one."""
        from core.bim import object_metrado
        objs = [self._objects[head.child(i).data(0, Qt.UserRole)]
                for i in range(head.childCount())
                if not head.child(i).isHidden()]
        head.setText(0, "%s (%d)" % (head.data(0, Qt.UserRole + 1),
                                     len(objs)))
        mets = [object_metrado(o) for o in objs]
        units = {u for _m, u in mets}
        if mets and len(units) == 1 and None not in [m for m, _u in mets]:
            head.setText(BIM_COL_TAKEOFF, _fmt_metrado(
                sum(m for m, _u in mets), units.pop()))
        else:
            head.setText(BIM_COL_TAKEOFF, "—")
        vols = [o["volume"] for o in objs]
        head.setText(BIM_COL_VOL, f"{sum(vols):.2f}"
                     if vols and None not in vols else "—")

    def shown_objects(self) -> list:
        """The objects the search and the funnel pass, in the order of the
        rows — what «Export shown CSV» writes. A tagged group shown only
        for a match inside it is not one of them."""
        from views.side_tree import tree_rows
        hidden = self.hidden_classes
        out = []
        for row in tree_rows(self.tree, shown_only=True):
            idx = row.data(0, Qt.UserRole)
            if (isinstance(idx, int) and 0 <= idx < len(self._objects)
                    and self._passes(self._objects[idx], hidden)):
                out.append(self._objects[idx])
        return out

    def _show_filter_state(self) -> None:
        """The funnel fills while it hides a class, and its tooltip says
        how many — the Browser's own mark."""
        from views.outliner import node_icon
        n = len(self.hidden_classes)
        self.filter_btn.setIcon(node_icon(
            "layers_filter_on" if n else "layers_filter"))
        self.filter_btn.setToolTip(
            tr("Filter by IFC class: {n} hidden", n=n) if n
            else tr("Filter by IFC class"))

    def _open_class_menu(self) -> None:
        """The classes in the model, each a switch: the menu stays open
        while several are flipped."""
        from views.side_tree import StayOpenMenu
        menu = StayOpenMenu(self.filter_btn)
        counts: dict = {}
        for obj in self._objects:
            counts[obj["class"]] = counts.get(obj["class"], 0) + 1
        hidden = self.hidden_classes
        show_all = menu.addAction(tr("Show all classes"))
        show_all.setEnabled(bool(hidden))
        show_all.triggered.connect(lambda: self.set_hidden_classes(set()))
        menu.addSeparator()
        if not counts:
            menu.addAction(tr("(no BIM objects)")).setEnabled(False)
        for cls in sorted(counts):
            act = menu.addAction("%s (%d)" % (cls, counts[cls]))
            act.setCheckable(True)
            act.setChecked(cls not in hidden)
            act.toggled.connect(lambda on, c=cls: self.set_hidden_classes(
                self.hidden_classes - {c} if on
                else self.hidden_classes | {c}))
        menu.exec(self.filter_btn.mapToGlobal(
            self.filter_btn.rect().bottomLeft()))


class Tray(QDockWidget):
    """Right-side **Properties** dock: what you're working with — the selection's
    info, materials, and annotation styles (context, not geo workspace)."""

    def __init__(self, window) -> None:
        super().__init__(tr("Properties"), window)
        self.setObjectName("tray_properties")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        # Closable: without it Qt greys out the Window-menu entry, and a
        # tray the sidebar fold left hidden had no way back (Marco, 0.5.1).
        # The empty title bar shows no close button either way.
        self.setFeatures(QDockWidget.DockWidgetMovable
                         | QDockWidget.DockWidgetFloatable
                         | QDockWidget.DockWidgetClosable)

        self.entity_info = EntityInfoPanel(window)
        from views.dynamic_panel import ComponentOptionsPanel
        #: Dynamic components: the selected one's options (core/dynamic).
        self.component_options = ComponentOptionsPanel(window)
        self.materials = MaterialsPanel(window)
        self.components = ComponentsPanel(window)
        self.parts = PartsPanel(window)
        # Soften Edges (#347): under Entity info, always there; it says
        # what it acts on, or that edges or faces are to be selected.
        from views.soften_dialog import SoftenEdgesPanel
        self.soften = SoftenEdgesPanel(window)
        #: The Scenes panel: its own tab since #1158 (ScenesDock). The
        #: window sets it here once that tab is built, so
        #: ``tray.scenes`` keeps working for the Browser, the scene
        #: actions and extensions.
        self.scenes = None
        # Styles, Shadows and Dimension style are NOT here: they live in
        # their own on-demand docks (toolbar toggles) — the always-open tray
        # was drowning.
        self.setWidget(_scrolled([
            (tr("Entity info"), self.entity_info),
            (tr("Soften Edges"), self.soften),
            (tr("Materials"), self.materials),
            (tr("Components"), self.components),
            # Beside the components, where they are looked for — above
            # Materials it went unseen (Marco, 28-11).
            (tr("Component options"), self.component_options),
            (tr("Parts"), self.parts),
        ]))

    #: From this many selected entities on, Entity info refreshes once a
    #: burst of changes is over: its totals walk every face (~0.16 s for
    #: the 15 800 faces of a flag, four times a Move, night of 18-11).
    INFO_DEFER_FROM = 2000
    INFO_DEFER_MS = 250

    def on_scene_changed(self) -> None:
        timer = getattr(self, "_info_timer", None)
        if (len(self.entity_info._window.viewport.scene.selection)
                > self.INFO_DEFER_FROM):
            if timer is None:
                from PySide6.QtCore import QTimer
                timer = self._info_timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(self.INFO_DEFER_MS)
                timer.timeout.connect(self._refresh_info)
            timer.start()
        else:
            if timer is not None:
                timer.stop()
            self._refresh_info()
        self.component_options.refresh()
        # The materials panel scans every render face for its swatches —
        # ~0.5 s on an exploded 28k-face mesh, paid per EDIT when run
        # inline. Debounced: one refresh 300 ms after the last edit.
        # Only when the document changed: a selection (a view-only bump)
        # leaves every material where it was, and on the plant of #158 the
        # scan of 32 million face paints after each click froze the window
        # for over a second.
        # Nor after a Move: a command that keeps paint (History.paint_cv)
        # leaves the swatches as they were (~0.4 s a drop on the plant).
        vp = self.materials._window.viewport
        cv = vp.scene.content_version
        if (cv != getattr(self.materials, "_in_model_cv", None)
                and cv != getattr(getattr(vp, "history", None),
                                  "paint_cv", None)):
            if (self.materials._window.isVisible()
                    and not self.materials.isVisible()):
                # Its tab not shown: refreshed on showing, as the
                # Components and Layers lists are (~0.15 s of every edit
                # on the plant of #158, for swatches nobody sees).
                self.materials._in_model_stale = True
                return self._after_materials()
            timer = getattr(self, "_mat_refresh_timer", None)
            if timer is None:
                from PySide6.QtCore import QTimer
                timer = self._mat_refresh_timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self._materials_when_still)
            timer.start(300)
        self._after_materials()

    def _refresh_info(self) -> None:
        self.entity_info.refresh()
        self.soften.refresh()

    def _materials_when_still(self) -> None:
        from views.viewport import wait_for_still_view
        vp = getattr(self.materials._window, "viewport", None)
        if wait_for_still_view(vp, self._mat_refresh_timer):
            self.materials.refresh_in_model()

    def _after_materials(self) -> None:
        self.components.on_scene_changed()
        self.parts.refresh_when_seen()


class BimTray(QDockWidget):
    """Right-side **BIM** dock: the semantic workspace — tag geometry as IFC
    objects and read the live takeoff (kept apart from drawing properties,
    like the Georef workspace)."""

    def __init__(self, window) -> None:
        super().__init__(tr("BIM"), window)
        self.setObjectName("tray_bim")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        # Closable: without it Qt greys out the Window-menu entry, and a
        # tray the sidebar fold left hidden had no way back (Marco, 0.5.1).
        # The empty title bar shows no close button either way.
        self.setFeatures(QDockWidget.DockWidgetMovable
                         | QDockWidget.DockWidgetFloatable
                         | QDockWidget.DockWidgetClosable)
        self._window = window
        self._stale = False
        self.bim = BimPanel(window)
        self.setWidget(_scrolled([(tr("BIM tagging"), self.bim)]))
        # A dock behind another tab stays isVisible() and gets no showEvent
        # when its tab is picked; this signal covers both.
        self.visibilityChanged.connect(self._on_shown)

    def _on_screen(self) -> bool:
        return self.isVisible() and not self.visibleRegion().isEmpty()

    def on_scene_changed(self) -> None:
        """The dock's per-change call: refreshed when on screen, on showing
        otherwise — like the Browser. A Push/Pull preview changes the scene
        on every mouse move, and each one rebuilt the takeoff's rows, the
        dock closed or behind another tab: ~100 ms a move instead of ~28 on
        a house of 125 tagged groups. On screen, one refresh 300 ms after
        the last edit. A window not shown yet (scripts, tests) refreshes at
        once, as before."""
        if not self._window.isVisible():
            self.bim.refresh()
            return
        if not self._on_screen():
            if not self._stale and self.bim.holds_a_closed_document():
                self.bim.forget_takeoff()   # New / Open: let the old one go
            self._stale = True
            return
        timer = getattr(self, "_refresh_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._refresh_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._refresh_when_still)
        timer.start(300)

    def _refresh_when_still(self) -> None:
        from views.viewport import wait_for_still_view
        if not self._on_screen():           # hidden while it waited
            self._stale = True
            return
        if wait_for_still_view(self._window.viewport, self._refresh_timer):
            self.bim.refresh()

    def _on_shown(self, shown: bool) -> None:
        if shown and self._stale:
            self._stale = False
            self.bim.refresh()


class SurveyPointsPanel(QWidget):
    """Import GPS / total-station points (the municipal flow's field data):
    a UTM CSV in the classic P,N,E,Z,desc layout becomes snappable reference
    markers. When the scene has no datum yet, the first point anchors it
    (the user supplies the UTM zone + hemisphere the CSV was surveyed in)."""

    #: The count changed: the «Site and terrain» tab mirrors it.
    changed = Signal()

    def __init__(self, window) -> None:
        super().__init__()
        from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout
        self._window = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        self._count = QLabel()
        lay.addWidget(self._count)
        row = QHBoxLayout()
        imp = QPushButton(tr("Import CSV…"))
        imp.setToolTip(tr(
            "Survey CSV in UTM: point, north, east, elevation, description"))
        imp.clicked.connect(self._on_import)
        clear = QPushButton(tr("Clear"))
        clear.clicked.connect(self._on_clear)
        row.addWidget(imp)
        row.addWidget(clear)
        row.addStretch(1)
        lay.addLayout(row)
        self.refresh()

    def _scene(self):
        return self._window.viewport.scene

    def _on_import(self) -> None:
        from PySide6.QtWidgets import QFileDialog, QInputDialog
        from core.history import AddGeoPointsCommand
        from georef.points import (datum_for_rows, parse_points_csv,
                                   points_from_rows)
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Import survey points CSV"), "",
            tr("CSV (*.csv *.txt);;All files (*)"))
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                rows = parse_points_csv(fh.read())
        except (OSError, ValueError):
            self._window.statusBar().showMessage(tr(
                "Could not read survey points (expected P,N,E,Z,desc in UTM)"),
                5000)
            return
        scene = self._scene()
        datum = scene.georef
        new_datum = None
        if datum is None:
            # A bare CSV doesn't carry its UTM zone — ask, then anchor the
            # scene datum at the first point.
            zone, ok = QInputDialog.getInt(
                self, tr("UTM zone"),
                tr("UTM zone of the survey (Peru: 17-19):"), 18, 1, 60)
            if not ok:
                return
            hemi, ok = QInputDialog.getItem(
                self, tr("Hemisphere"), tr("Hemisphere:"),
                [tr("South"), tr("North")], 0, False)
            if not ok:
                return
            new_datum = datum_for_rows(rows, zone, hemi == tr("North"))
            datum = new_datum
        points = points_from_rows(rows, datum)
        self._window.viewport.history.execute(
            AddGeoPointsCommand(points, datum=new_datum))
        self._fit_to(points)
        self._window.statusBar().showMessage(
            tr("{n} survey points imported", n=len(points)), 4000)
        self._window.viewport.update()
        self.refresh()

    def _fit_to(self, points) -> None:
        if not points:
            return
        xs = [p.position.x() for p in points]
        ys = [p.position.y() for p in points]
        zs = [p.position.z() for p in points]
        from PySide6.QtGui import QVector3D
        pad = 5.0
        self._window.viewport.camera.fit_to(
            QVector3D(min(xs) - pad, min(ys) - pad, min(zs) - pad),
            QVector3D(max(xs) + pad, max(ys) + pad, max(zs) + pad))

    def _on_clear(self) -> None:
        from core.history import DeleteGeoPointsCommand
        scene = self._scene()
        if not scene.geo_points:
            return
        self._window.viewport.history.execute(
            DeleteGeoPointsCommand(list(scene.geo_points)))
        self._window.viewport.update()
        self.refresh()

    def refresh(self) -> None:
        n = len(getattr(self._scene(), "geo_points", []) or [])
        self._count.setText(tr("{n} points loaded", n=n))
        self.changed.emit()


class GeorefTray(QDockWidget):
    """Right-side **Site and terrain** dock: the location, the base map, the
    terrain tools and the survey, as cards (views.site_terrain_panel).
    Renamed from "Georef" 2026-07-14 and from "Terrain" in 0.6.5, when the
    terrain tools joined it.

    ``base_map`` and ``survey`` are the panels this tab showed until 0.6.5:
    they live on, hidden inside the new one, as the code behind it — and
    for extensions and scripts that reach them (one or two releases)."""

    def __init__(self, window) -> None:
        super().__init__(tr("Site and terrain"), window)
        self.setObjectName("tray_georef")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        # Closable: without it Qt greys out the Window-menu entry, and a
        # tray the sidebar fold left hidden had no way back (Marco, 0.5.1).
        # The empty title bar shows no close button either way.
        self.setFeatures(QDockWidget.DockWidgetMovable
                         | QDockWidget.DockWidgetFloatable
                         | QDockWidget.DockWidgetClosable)
        self.base_map = BaseMapPanel(window)
        self.survey = SurveyPointsPanel(window)
        from views.site_terrain_panel import SiteTerrainPanel
        self.site = SiteTerrainPanel(window, base_map=self.base_map,
                                     survey=self.survey)
        for old in (self.base_map, self.survey):
            old.setParent(self.site)       # their dialogs open on the window
            old.hide()
        self.setWidget(self.site)

    def on_scene_changed(self) -> None:
        self.base_map.on_scene_changed()
        self.survey.refresh()
        self.site.on_scene_changed()
