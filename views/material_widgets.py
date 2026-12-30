# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The pieces «Material for the render…» is made of: a slider that shows how
far its value is from a reference, a row of shapes to preview it on, the
gallery of finishes, a card per map, the folding «Advanced» bar and a scroll
area as tall as what it holds. Every colour comes from the palette, so they
follow each theme."""
from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import (QEvent, QPointF, QRect, QRectF, QSize, Qt,
                            Signal)
from PySide6.QtGui import (QColor, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPalette, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QComboBox,
                               QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QStyle, QStyleOptionSlider, QToolButton,
                               QVBoxLayout, QWidget)

from core import finish as fin
from core import material_maps
from core.i18n import tr
from views.fold_section import FoldSection
from views.icons import tool_icon
from views.material_preview import thumbnail


def _ink(widget: QWidget, alpha: int) -> QColor:
    """The text's colour, fainter: it shows on a light and a dark theme."""
    color = QColor(widget.palette().windowText().color())
    color.setAlpha(alpha)
    return color


def _accent(widget: QWidget) -> QColor:
    """The selection's colour, lighter over a dark window."""
    color = QColor(widget.palette().highlight().color())
    dark = widget.palette().window().color().lightness() < 128
    return color.lighter(150) if dark else color


class MarkedSlider(QSlider):
    """A horizontal slider with a mark at a reference value: the stretch
    between the mark and the handle is coloured, so what was changed is seen
    at a glance. A double click asks to go back to the mark."""

    reverted = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(Qt.Horizontal, parent)
        self._mark = None
        self._colors = None
        self.setMinimumWidth(110)
        self.setAttribute(Qt.WA_Hover)

    def set_mark(self, value) -> None:
        self._mark = None if value is None else int(round(value))
        self.update()

    def mark(self):
        return self._mark

    def set_colors(self, colors) -> None:
        """Paint the groove with these RGB (0–1) colours, start to end."""
        self._colors = [QColor.fromRgbF(*c) for c in colors]
        self.update()

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return QSize(180, max(22, super().sizeHint().height()))

    def mouseDoubleClickEvent(self, ev) -> None:   # noqa: N802 — Qt override
        if ev.button() == Qt.LeftButton and self._mark is not None:
            ev.accept()
            self.setSliderDown(False)
            self.reverted.emit()
        else:
            super().mouseDoubleClickEvent(ev)

    def paintEvent(self, _ev) -> None:             # noqa: N802 — Qt override
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        # Where the style has them: that is what the mouse takes hold of.
        groove = self.style().subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        span = max(1, groove.width() - handle.width())
        start = groove.x() + handle.width() / 2.0

        def at(value: int) -> float:
            return start + QStyle.sliderPositionFromValue(
                self.minimum(), self.maximum(), value, span, opt.upsideDown)
        y = self.height() / 2.0
        x = at(self.sliderPosition())
        on = self.isEnabled()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        line = QRectF(start, y - 2, span, 4)
        if self._colors:
            ends = (line.topRight(), line.topLeft()) if opt.upsideDown \
                else (line.topLeft(), line.topRight())
            fill = QLinearGradient(*ends)
            for i, color in enumerate(self._colors):
                fill.setColorAt(i / max(1, len(self._colors) - 1), color)
            p.setBrush(fill)
        else:
            p.setBrush(_ink(self, 50 if on else 25))
        p.drawRoundedRect(line, 2, 2)
        if self._mark is not None:
            m = at(self._mark)
            if on and not self._colors and abs(m - x) >= 1:
                p.setBrush(_accent(self))
                p.drawRect(QRectF(min(m, x), y - 2, abs(m - x), 4))
            p.setBrush(_ink(self, 170 if on else 70))
            p.drawRoundedRect(QRectF(m - 1, y - 7, 2, 14), 1, 1)
        # The knob: a disc over the window's colour, so it covers the mark.
        hot = on and (self.isSliderDown() or self.underMouse())
        radius = 7.0 if hot else 6.0
        if on and self.hasFocus():
            halo = _accent(self)
            halo.setAlpha(90)
            p.setBrush(halo)
            p.drawEllipse(QPointF(x, y), radius + 3, radius + 3)
        p.setBrush(self.palette().window())
        p.drawEllipse(QPointF(x, y), radius + 1.5, radius + 1.5)
        p.setBrush(_ink(self, (255 if hot else 215) if on else 80))
        p.drawEllipse(QPointF(x, y), radius, radius)
        p.end()


class ShapePicker(QWidget):
    """A row with an icon per shape, one of them chosen."""

    picked = Signal(str)

    #: Each shape of the preview (views.preview_shapes) and its name.
    SHAPES = (("ball", "Ball"), ("cube", "Cube"), ("corner", "Corner"),
              ("cloth", "Cloth"), ("floor", "Floor"), ("room", "Room"))

    def __init__(self, width: int, parent=None) -> None:
        super().__init__(parent)
        self.setFixedWidth(width)
        self._buttons: dict = {}
        self._group = QButtonGroup(self)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)
        for key, name in self.SHAPES:
            b = QToolButton(self)
            b.setIcon(tool_icon(f"shape_{key}"))
            b.setIconSize(QSize(20, 20))
            b.setCheckable(True)
            b.setFocusPolicy(Qt.StrongFocus)
            b.setAccessibleName(tr(name))
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.setFixedHeight(28)
            b.setStyleSheet(
                "QToolButton { border: 1px solid transparent; "
                "border-radius: 6px; background: transparent; }"
                "QToolButton:hover { background: palette(button); }"
                "QToolButton:focus { border-color: palette(mid); }"
                "QToolButton:checked { background: palette(button); "
                "border-color: palette(highlight); }")
            b.clicked.connect(lambda _c=False, k=key: self.picked.emit(k))
            self._group.addButton(b)
            self._buttons[key] = b
            row.addWidget(b)
        self.allow(True)

    def choose(self, key: str) -> None:
        """Show ``key`` as the chosen one, without telling."""
        self._buttons[key].setChecked(True)

    def allow(self, on: bool, why: str = "") -> None:
        """Whether a shape can be chosen; if not, every button says why."""
        self.setEnabled(on)
        for key, name in self.SHAPES:
            self._buttons[key].setToolTip(tr(name) if on else why)


class _Sample(QToolButton):
    """One finish in the gallery: what it looks like and its name."""

    SIDE = 60
    WIDE = 82

    def __init__(self, text: str, finish: str, parent=None) -> None:
        super().__init__(parent)
        self.finish = finish
        self.setText(text)
        self.setToolTip(tr(fin.HINTS[finish]))
        self.setAccessibleName(text)
        self.setAccessibleDescription(tr(fin.HINTS[finish]))
        self.setCheckable(True)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def _flow(self, wide: int) -> tuple:
        """How its name is laid in ``wide`` and how tall it comes out. Only a
        word that does not fit by itself is broken."""
        for wrap in (Qt.TextWordWrap, Qt.TextWrapAnywhere):
            flags = int(Qt.AlignHCenter | Qt.AlignTop | wrap)
            size = self.fontMetrics().boundingRect(
                QRect(0, 0, wide, 1000), flags, self.text())
            if size.width() <= wide:
                break
        return flags, size.height()

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return QSize(self.WIDE, self.SIDE + 12 + self._flow(self.WIDE)[1])

    def minimumSizeHint(self) -> QSize:            # noqa: N802 — Qt override
        return self.sizeHint()

    def paintEvent(self, _ev) -> None:             # noqa: N802 — Qt override
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing
                         | QPainter.SmoothPixmapTransform)
        frame = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() or self.hasFocus():
            p.setPen(Qt.NoPen)
            p.setBrush(_ink(self, 22))
            p.drawRoundedRect(frame, 7, 7)
        if self.isChecked() or self.hasFocus():
            p.setPen(QPen(_accent(self), 2 if self.isChecked() else 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(frame, 7, 7)
        box = QRectF((self.width() - self.SIDE) / 2.0, 6, self.SIDE,
                     self.SIDE)
        path = QPainterPath()
        path.addRoundedRect(box, 6, 6)
        p.save()
        p.setClipPath(path)
        p.drawImage(box, thumbnail(
            self.finish, round(self.SIDE * self.devicePixelRatioF())))
        p.restore()
        p.setPen(self.palette().windowText().color())
        p.drawText(QRectF(0, box.bottom() + 2, self.width(),
                          self.height() - box.bottom() - 3),
                   self._flow(self.width())[0], self.text())
        p.end()


class FinishGallery(QWidget):
    """The finishes in groups, each as it looks. It takes the place of the
    sliders and stays while several are tried on the preview; the arrows go
    round them."""

    picked = Signal(object)
    closed = Signal()

    def __init__(self, guessed: str, parent=None) -> None:
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        top = QHBoxLayout()
        col.addLayout(top)
        self.auto = QPushButton(tr("Automatic: {finish}",
                                   finish=tr(fin.LABELS[guessed])))
        self.auto.setToolTip(tr("Automatic (from the name)"))
        self.auto.setCheckable(True)
        self.auto.setAutoDefault(False)
        self.auto.clicked.connect(lambda: self._pick(None))
        top.addWidget(self.auto, 1)
        self.cross = QToolButton()
        self.cross.setText("✕")
        self.cross.setAutoRaise(True)
        self.cross.setToolTip(tr("Close"))
        self.cross.setAccessibleName(tr("Close"))
        self.cross.clicked.connect(self.closed)
        top.addWidget(self.cross)
        inside = QWidget()
        grid = QGridLayout(inside)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(3)
        self.samples: dict = {}
        self._rows = [[self.auto]]
        wide = max(len(group) for _title, group in fin.GROUPS)
        for title, group in fin.GROUPS:
            lab = QLabel(tr(title))
            font = lab.font()
            font.setBold(True)
            lab.setFont(font)
            row = grid.rowCount()
            grid.addWidget(lab, row, 0, 1, wide)
            for i, key in enumerate(group):
                one = _Sample(tr(fin.LABELS[key]), key)
                one.clicked.connect(lambda _c=False, k=key: self._pick(k))
                grid.addWidget(one, row + 1, i)
                self.samples[key] = one
            self._rows.append([self.samples[k] for k in group])
        for i in range(wide):
            grid.setColumnStretch(i, 1)
        grid.setRowStretch(grid.rowCount(), 1)
        self._scroll = FitScroll(inside, self)
        col.addWidget(self._scroll, 1)
        for row in self._rows:
            for one in row:
                one.installEventFilter(self)

    def choose(self, finish) -> None:
        """Mark the finish the material wears; ``None``, the automatic."""
        for key, one in self.samples.items():
            one.setChecked(key == finish)
        self.auto.setChecked(finish is None)
        self._finish = finish

    def take_focus(self) -> None:
        one = self.samples.get(self._finish) or self.auto
        one.setFocus(Qt.PopupFocusReason)
        if one is not self.auto:
            self._scroll.ensureWidgetVisible(one)

    def _pick(self, finish) -> None:
        self.choose(finish)            # a second click does not unmark it
        self.picked.emit(finish)

    def eventFilter(self, here, ev) -> bool:       # noqa: N802 — Qt override
        """The arrows go round, Enter takes one and closes."""
        if ev.type() != QEvent.KeyPress:
            return False
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            here.click()
            self.closed.emit()
            return True
        step = {Qt.Key_Left: (0, -1), Qt.Key_Right: (0, 1),
                Qt.Key_Up: (-1, 0), Qt.Key_Down: (1, 0)}.get(ev.key())
        if step is None:
            return False
        if self.isRightToLeft():
            step = (step[0], -step[1])
        r, c = next((r, c) for r, row in enumerate(self._rows)
                    for c, w in enumerate(row) if w is here)
        r = max(0, min(len(self._rows) - 1, r + step[0]))
        c = max(0, min(len(self._rows[r]) - 1, c + step[1]))
        self._rows[r][c].setFocus(Qt.TabFocusReason)
        if r:
            self._scroll.ensureWidgetVisible(self._rows[r][c])
        return True


class FinishBox(QComboBox):
    """The finish of a material: instead of a list, it asks for the gallery,
    and asks again to put it away."""

    ICON = 18
    asked = Signal()

    def __init__(self, guessed: str, parent=None) -> None:
        super().__init__(parent)
        self.setIconSize(QSize(self.ICON, self.ICON))
        self._open = False
        self.addItem(self._icon(guessed),
                     tr("Automatic: {finish}",
                        finish=tr(fin.LABELS[guessed])), None)
        for key in fin.FINISHES:
            self.addItem(self._icon(key), tr(fin.LABELS[key]), key)

    def _icon(self, finish: str) -> QIcon:
        ratio = self.devicePixelRatioF()
        pix = QPixmap.fromImage(thumbnail(finish, round(self.ICON * ratio)))
        pix.setDevicePixelRatio(ratio)
        return QIcon(pix)

    def choose(self, finish) -> None:
        self.setCurrentIndex(0 if finish is None else self.findData(finish))

    def show_open(self, on: bool) -> None:
        """Outlined while its gallery is there."""
        self._open = on
        self.update()

    def showPopup(self) -> None:                   # noqa: N802 — Qt override
        self.asked.emit()

    def paintEvent(self, ev) -> None:              # noqa: N802 — Qt override
        super().paintEvent(ev)
        if self._open:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(_accent(self), 2))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1),
                              3, 3)
            p.end()


class ElidedLabel(QLabel):
    """A quiet line cut to the room there is."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._whole = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def show_text(self, text: str) -> None:
        self._whole = text
        self._cut()

    def whole(self) -> str:
        return self._whole

    def _cut(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._whole, Qt.ElideRight, max(0, self.width())))

    def resizeEvent(self, ev) -> None:             # noqa: N802 — Qt override
        super().resizeEvent(ev)
        self._cut()


class FoldBar(FoldSection):
    """A folding section whose title is a bar the width of the window; while
    folded, the bar says what is set inside."""

    def __init__(self, title: str, settings_key: str, parent=None) -> None:
        super().__init__(title, settings_key, parent, default_open=False)
        self.layout().setSpacing(8)
        self.body.setFrameShape(QFrame.NoFrame)
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setStyleSheet(
            "QToolButton { border: 1px solid transparent; "
            "border-radius: 6px; font-weight: bold; text-align: left; "
            "padding: 6px 8px; background: palette(button); }"
            "QToolButton:hover, QToolButton:focus "
            "{ border-color: palette(highlight); }")
        self.summary = ElidedLabel(self.header)
        self.summary.setAttribute(Qt.WA_TransparentForMouseEvents)
        ink = self.summary.palette()
        ink.setColor(QPalette.WindowText, _ink(self, 170))
        self.summary.setPalette(ink)
        self.summary.setAlignment(Qt.AlignTrailing | Qt.AlignVCenter)
        self.summary.setStyleSheet("background: transparent;")
        row = QHBoxLayout(self.header)
        row.setContentsMargins(self.header.sizeHint().width() + 12, 0, 12, 0)
        row.addWidget(self.summary)
        self.summary.setVisible(not self.header.isChecked())

    def say(self, parts) -> None:
        """What is set inside, shown while it is folded."""
        text = " · ".join(parts)
        self.summary.show_text(text)
        self.header.setToolTip(text)

    def _show(self, on: bool) -> None:
        super()._show(on)
        if hasattr(self, "summary"):
            self.summary.setVisible(not on)


class MapCard(QAbstractButton):
    """One map: its small picture, what it is and its file's name. A click
    chooses it; the cross takes it away. Dashed while there is none."""

    SIDE = 42
    removed = Signal()

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setText(title)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._item = None
        self._image = None
        self._file = ""
        self.remove = QToolButton(self)
        self.remove.setText("✕")
        self.remove.setAutoRaise(True)
        self.remove.setCursor(Qt.ArrowCursor)
        self.remove.setFixedSize(22, 22)
        self.remove.setToolTip(tr("Remove"))
        self.remove.setAccessibleName(f"{tr('Remove')} {title}")
        self.remove.clicked.connect(self.removed)
        self.show_map(None, "")

    def show_map(self, item, file: str, negative: bool = False) -> None:
        """Show the map ``item``, whose picture is called ``file``, as its
        negative when it is used that way round."""
        self._negative = negative
        if item != self._item:
            self._item = deepcopy(item)
            self._image = None
        self._file = file if item else tr("Choose…")
        self.remove.setVisible(bool(item))
        self.setToolTip(f"{self.text()}\n{file}" if item else self.text())
        self.setAccessibleName(f"{self.text()}: {self._file}")
        self.update()

    def file(self) -> str:
        return self._file

    def image(self):
        """The picture at this screen's own pixels, or ``None``."""
        side = max(8, round(self.SIDE * self.devicePixelRatioF()))
        if self._item is not None and (self._image is None
                                       or self._image.width() != side):
            self._image = material_maps.thumbnail(
                self._item, side, negative=self._negative)
        return self._image if self._item is not None else None

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return QSize(200, max(self.SIDE,
                              2 * self.fontMetrics().height() + 2) + 14)

    def minimumSizeHint(self) -> QSize:            # noqa: N802 — Qt override
        return QSize(150, self.sizeHint().height())

    def _mirrored(self, rect: QRect) -> QRect:
        return QStyle.visualRect(self.layoutDirection(), self.rect(), rect)

    def resizeEvent(self, ev) -> None:             # noqa: N802 — Qt override
        super().resizeEvent(ev)
        self.remove.move(self._mirrored(QRect(
            self.width() - 26, (self.height() - 22) // 2, 22, 22)).topLeft())

    def paintEvent(self, _ev) -> None:             # noqa: N802 — Qt override
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing
                         | QPainter.SmoothPixmapTransform)
        hot = self.underMouse() or self.hasFocus()
        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pen = QPen(_accent(self) if hot else _ink(self, 60), 1)
        if self._item is None:
            pen.setStyle(Qt.DashLine)
            p.setBrush(Qt.NoBrush)
        else:
            p.setBrush(self.palette().button())
        p.setPen(pen)
        p.drawRoundedRect(frame, 6, 6)
        thumb = self._mirrored(QRect(
            7, (self.height() - self.SIDE) // 2, self.SIDE, self.SIDE))
        image = self.image()
        if image is not None:
            path = QPainterPath()
            path.addRoundedRect(QRectF(thumb), 4, 4)
            p.save()
            p.setClipPath(path)
            p.drawImage(thumb, image)
            p.restore()
        else:
            p.setPen(QPen(_accent(self) if hot else _ink(self, 130), 1.5))
            mid = QRectF(thumb).center()
            p.drawLine(QPointF(mid.x() - 6, mid.y()),
                       QPointF(mid.x() + 6, mid.y()))
            p.drawLine(QPointF(mid.x(), mid.y() - 6),
                       QPointF(mid.x(), mid.y() + 6))
        # The name over the file's, both cut to the room there is.
        left = 7 + self.SIDE + 9
        room = self.width() - left - (28 if self._item is not None else 8)
        high = self.fontMetrics().height()
        top = (self.height() - 2 * high - 2) // 2
        side = Qt.AlignVCenter | Qt.AlignAbsolute | (
            Qt.AlignRight if self.layoutDirection() == Qt.RightToLeft
            else Qt.AlignLeft)
        for i, (text, cut, alpha) in enumerate((
                (self.text(), Qt.ElideRight, 255),
                (self._file, Qt.ElideMiddle, 150))):
            font = self.font()
            font.setBold(i == 0 and self._item is not None)
            p.setFont(font)
            p.setPen(_ink(self, alpha))
            p.drawText(self._mirrored(QRect(left, top + i * (high + 2),
                                            room, high)), int(side),
                       p.fontMetrics().elidedText(text, cut, room))
        p.end()


class FitScroll(QScrollArea):
    """As tall as what it holds; it scrolls only on a screen with no room."""

    def __init__(self, inside: QWidget, parent=None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidget(inside)

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return self.widget().sizeHint()

    def minimumSizeHint(self) -> QSize:            # noqa: N802 — Qt override
        return QSize(self.widget().minimumSizeHint().width(), 120)
