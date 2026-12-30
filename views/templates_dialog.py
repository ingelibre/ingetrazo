# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""File ▸ New from Template… and File ▸ Save as Template… (#221).

:class:`TemplatesDialog` shows the ready-made templates and the user's own
as cards: a double click (or Create) starts a new project from one,
«Use as the default template» makes File ▸ New start from it, «Load a
Template…» adds one from any ``.igz`` (brought from another computer, say),
and a right click on one of the user's pins it first in the list, renames
it, saves a copy of it elsewhere, removes it or shows its folder. When
IngeTrazo starts, the documents opened last come too, as cards or listed
by name, and any of them can be taken off. The wheel at the top right
chooses which of the three groups are shown; the ones left take the room
of the ones hidden. A template of the user's shows its saved view, one of sixteen drawings or an
image of the user's (:class:`PicturePicker`, when it is saved and from its
right-click menu).
:class:`SaveTemplateDialog` asks the name and description of a new one.
The templates themselves are in :mod:`core.templates`.
"""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import (QDateTime, QLocale, QPointF, QRectF, QSize, Qt,
                            QUrl)
from PySide6.QtGui import (QActionGroup, QColor, QDesktopServices, QFont, QFontMetrics,
                           QGuiApplication, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog,
                               QDialogButtonBox, QFormLayout, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QStyle, QStyledItemDelegate, QToolButton,
                               QVBoxLayout, QWidget)

from core import recent_files, templates
from core.i18n import tr
from views.icons import tool_icon
from views.side_tree import StayOpenMenu

#: Qt's own «no limit» for a widget's size (PySide does not export it).
QWIDGETSIZE_MAX = 16777215

#: The size of a template's picture in the dialog (logical pixels).
PICTURE = QSize(140, 92)
#: The size the drawings are made at (they are scaled to the picture).
_ART_BASE = QSize(152, 100)
#: The room each card takes: picture, name on up to two lines, a subtitle.
CARD = QSize(PICTURE.width() + 26, PICTURE.height() + 70)
#: The recent files: smaller cards (the templates are the main pick).
SMALL_PICTURE = QSize(112, 74)
SMALL_CARD = QSize(SMALL_PICTURE.width() + 24, SMALL_PICTURE.height() + 62)
#: The recent files listed by name: the height of a line, and the lines
#: always in sight.
LINE_HEIGHT = 30
LINES_SHOWN = 4
#: The least a scrolling row of cards keeps: one whole row, names and all;
#: more rows are a scroll away.
SHORT_ROW = CARD.height() + 4

#: What each ready-made template's picture says: the unit it works in.
_UNIT_MARK = {"metric": "m", "centimetric": "cm", "millimetric": "mm",
              "imperial": "ft-in"}

#: Each ready-made template's colours: the two ends of its background.
_HUES = {
    "architecture": ("#35609f", "#6f9ad3"),
    "construction": ("#b8681f", "#e2a35a"),
    "urban": ("#25786a", "#5db29a"),
    "small_parts": ("#5c4aa6", "#9a86da"),
    "imperial": ("#984444", "#cf7d70"),
    "interior": ("#7d4a73", "#c48ab3"),
    "landscape": ("#46752b", "#8cba58"),
    "furniture": ("#76552f", "#ba9060"),
    "terrain": ("#5f6d26", "#a8b45c"),
    "plan": ("#2d4656", "#61879a"),
    "structure": ("#3d4f63", "#7890a8"),
    "services": ("#0f7381", "#4bb8c2"),
    "mechanical": ("#86681c", "#cfab48"),
    "civil": ("#1f4e68", "#4b93b8"),
    "lighting": ("#262a45", "#575d8c"),
    "stairs": ("#4c6847", "#8fae86"),
}

#: The name of each drawing a user template can show (English source).
ART_NAMES = {
    "architecture": "Architecture", "construction": "Construction",
    "urban": "Urban planning", "small_parts": "Small parts and 3D printing",
    "imperial": "Imperial", "interior": "Interior design",
    "landscape": "Landscaping", "furniture": "Furniture",
    "terrain": "Terrain", "plan": "Floor plan",
    "structure": "Structure", "services": "Services",
    "mechanical": "Mechanical design", "civil": "Civil works",
    "lighting": "Lighting", "stairs": "Stairs",
}

#: Item data: the card's subtitle, its picture, a default / pinned mark.
_SUB = Qt.UserRole + 1
_PIX = Qt.UserRole + 2
_DEFAULT = Qt.UserRole + 3
_PINNED = Qt.UserRole + 4


def _pixmap(size: QSize) -> tuple[QPixmap, QPainter]:
    """A transparent pixmap sharp on the screen it is shown on (at least
    twice the logical size), and a painter on it in logical pixels."""
    screen = QGuiApplication.primaryScreen()
    dpr = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    pix = QPixmap(round(size.width() * dpr), round(size.height() * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    return pix, p


def _rounded(size: QSize, radius: float = 8.0) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size.width(), size.height()),
                        radius, radius)
    return path


# ---- The ready-made templates' pictures ----------------------------------------

def _iso(cx: float, cy: float, s: float):
    """A projection seen from above at 30°: model (x, y, z) to the picture."""
    c, k = math.cos(math.radians(30)) * s, 0.5 * s

    def at(x, y, z=0.0):
        return QPointF(cx + (x - y) * c, cy + (x + y) * k - z * s)
    return at


def _box(p: QPainter, at, x, y, z, dx, dy, dz) -> None:
    """A white prism, its three visible faces in three shades."""
    faces = (
        ([(x, y + dy, z), (x + dx, y + dy, z), (x + dx, y + dy, z + dz),
          (x, y + dy, z + dz)], 70),
        ([(x + dx, y, z), (x + dx, y + dy, z), (x + dx, y + dy, z + dz),
          (x + dx, y, z + dz)], 40),
        ([(x, y, z + dz), (x + dx, y, z + dz), (x + dx, y + dy, z + dz),
          (x, y + dy, z + dz)], 120),
    )
    p.setPen(QPen(QColor(255, 255, 255, 235), 1.3, Qt.SolidLine,
                  Qt.RoundCap, Qt.RoundJoin))
    for corners, alpha in faces:
        p.setBrush(QColor(255, 255, 255, alpha))
        p.drawPolygon(QPolygonF([at(*c) for c in corners]))


def _person(p: QPainter, cx: float, base: float, h: float = 46.0) -> None:
    """The scale figure: a person standing, in white."""
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 240))
    u = h / 46.0
    p.drawEllipse(QRectF(cx - 4 * u, base - h, 8 * u, 8 * u))
    body = QPainterPath()
    body.addRoundedRect(QRectF(cx - 6 * u, base - h + 10 * u, 12 * u, 19 * u),
                        4 * u, 4 * u)
    p.drawPath(body)
    p.drawRoundedRect(QRectF(cx - 5 * u, base - 18 * u, 4 * u, 18 * u),
                      1.5 * u, 1.5 * u)
    p.drawRoundedRect(QRectF(cx + 1 * u, base - 18 * u, 4 * u, 18 * u),
                      1.5 * u, 1.5 * u)


def _art(p: QPainter, name: str, w: float, h: float) -> None:
    """What each ready-made template is about, drawn in white lines."""
    if name == "architecture":
        at = _iso(w * 0.50, h * 0.50, 1.0)
        _box(p, at, -22, -14, 0, 44, 28, 22)
        # A pitched roof over the block.
        p.setBrush(QColor(255, 255, 255, 150))
        p.drawPolygon(QPolygonF([at(-22, 14, 22), at(22, 14, 22),
                                 at(22, 0, 36), at(-22, 0, 36)]))
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawPolygon(QPolygonF([at(22, -14, 22), at(22, 14, 22),
                                 at(22, 0, 36)]))
        _person(p, w - 22, h - 14, 40)
    elif name == "construction":
        at = _iso(w * 0.46, h * 0.52, 1.0)
        for i in range(3):
            _box(p, at, -20, -20, i * 11, 40, 40, 4)
        _person(p, w - 22, h - 14, 40)
    elif name == "urban":
        at = _iso(w * 0.50, h * 0.56, 0.62)
        p.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
        p.setBrush(QColor(255, 255, 255, 30))
        p.drawPolygon(QPolygonF([at(-40, -40), at(40, -40), at(40, 40),
                                 at(-40, 40)]))
        for x, y, hgt in ((-34, -34, 30), (-4, -34, 16), (-34, -4, 14),
                          (2, 4, 40), (-32, 22, 20), (20, -32, 12)):
            _box(p, at, x, y, 0, 18, 18, hgt)
    elif name == "small_parts":
        at = _iso(w * 0.52, h * 0.60, 1.0)
        p.setPen(QPen(QColor(255, 255, 255, 140), 1.0))
        p.setBrush(QColor(255, 255, 255, 35))
        p.drawPolygon(QPolygonF([at(-30, -30), at(30, -30), at(30, 30),
                                 at(-30, 30)]))
        _box(p, at, -10, -10, 0, 20, 20, 16)
        # The nozzle above the part.
        tip = at(0, 0, 34)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawPolygon(QPolygonF([tip + QPointF(-7, -12),
                                 tip + QPointF(7, -12), tip]))
        p.drawRect(QRectF(tip.x() - 9, tip.y() - 22, 18, 10))
    elif name == "imperial":
        p.save()
        p.translate(w * 0.46, h * 0.50)
        p.rotate(-14)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.3))
        p.setBrush(QColor(255, 255, 255, 55))
        p.drawRoundedRect(QRectF(-46, -10, 92, 20), 3, 3)
        for i in range(13):
            x = -42 + i * 7
            tall = 9 if i % 4 == 0 else (6 if i % 2 == 0 else 4)
            p.drawLine(QPointF(x, -10), QPointF(x, -10 + tall))
        p.restore()
        _person(p, w - 22, h - 14, 40)
    elif name == "interior":
        at = _iso(w * 0.48, h * 0.50, 0.95)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.3, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor(255, 255, 255, 35))
        p.drawPolygon(QPolygonF([at(-34, -34), at(34, -34), at(34, 34),
                                 at(-34, 34)]))
        p.setBrush(QColor(255, 255, 255, 80))
        p.drawPolygon(QPolygonF([at(-34, -34), at(34, -34), at(34, -34, 40),
                                 at(-34, -34, 40)]))
        p.setBrush(QColor(255, 255, 255, 55))
        p.drawPolygon(QPolygonF([at(-34, -34), at(-34, 34), at(-34, 34, 40),
                                 at(-34, -34, 40)]))
        # A sofa against the wall and a low table in front of it.
        _box(p, at, -30, -8, 0, 12, 30, 12)
        _box(p, at, -4, -2, 0, 18, 16, 7)
        _person(p, w - 20, h - 12, 36)
    elif name == "landscape":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 45))
        ground = QPainterPath()
        ground.moveTo(0, h * 0.78)
        ground.cubicTo(w * 0.3, h * 0.66, w * 0.6, h * 0.86, w, h * 0.72)
        ground.lineTo(w, h)
        ground.lineTo(0, h)
        p.drawPath(ground)
        for cx, r in ((w * 0.30, 17), (w * 0.52, 23), (w * 0.72, 14)):
            base = h * 0.76
            p.setBrush(QColor(255, 255, 255, 235))
            p.drawRoundedRect(QRectF(cx - 2, base - r - 4, 4, r + 6), 2, 2)
            p.setBrush(QColor(255, 255, 255, 120))
            p.setPen(QPen(QColor(255, 255, 255, 235), 1.3))
            p.drawEllipse(QPointF(cx, base - r - 10), r * 0.8, r)
            p.setPen(Qt.NoPen)
        _person(p, w - 18, h - 12, 30)
    elif name == "furniture":
        at = _iso(w * 0.45, h * 0.70, 1.0)
        _box(p, at, -18, -12, 0, 36, 24, 44)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.2))
        for z in (12, 24, 36):
            p.drawLine(at(-18, 12, z), at(18, 12, z))
        for z in (6, 18, 30):
            p.drawLine(at(-4, 12, z), at(4, 12, z))
    elif name == "terrain":
        p.setPen(QPen(QColor(255, 255, 255, 220), 1.3))
        p.setBrush(QColor(255, 255, 255, 30))
        cx, cy = w * 0.47, h * 0.52
        for i, (rx, ry) in enumerate(((58, 34), (44, 25), (31, 17),
                                      (18, 10), (7, 4))):
            path = QPainterPath()
            path.addEllipse(QPointF(cx + i * 3, cy - i * 2), rx, ry)
            p.drawPath(path)
        p.setBrush(QColor(255, 255, 255, 235))
        p.setPen(Qt.NoPen)
        tip = QPointF(cx + 12, cy - 8)
        p.drawPolygon(QPolygonF([tip, tip + QPointF(0, -22),
                                 tip + QPointF(14, -17), tip + QPointF(0, -12)]))
    elif name == "plan":
        p.setPen(QPen(QColor(255, 255, 255, 240), 3.2, Qt.SolidLine,
                      Qt.SquareCap, Qt.MiterJoin))
        p.setBrush(QColor(255, 255, 255, 30))
        x0, y0, x1, y1 = w * 0.18, h * 0.18, w * 0.82, h * 0.82
        p.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        xm = x0 + (x1 - x0) * 0.55
        p.drawLine(QPointF(xm, y0), QPointF(xm, y1 - 22))
        p.drawLine(QPointF(xm, (y0 + y1) / 2), QPointF(x1, (y0 + y1) / 2))
        # A door: its leaf and the arc it swings.
        p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(xm - 20, y1 - 42, 40, 40), 270 * 16, 90 * 16)
        p.drawLine(QPointF(xm, y1 - 22), QPointF(xm + 20, y1 - 22))
    elif name == "structure":
        at = _iso(w * 0.47, h * 0.80, 0.68)
        for x, y in ((-26, -20), (22, -20), (-26, 16), (22, 16)):
            _box(p, at, x, y, 0, 4, 4, 34)
        _box(p, at, -28, -22, 34, 56, 44, 4)
        for x, y in ((-26, -20), (22, -20), (-26, 16), (22, 16)):
            _box(p, at, x, y, 38, 4, 4, 22)
        _box(p, at, -28, -22, 60, 56, 44, 4)
    elif name == "services":
        white = QColor(255, 255, 255, 235)
        pipe = QPen(white, 7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pipe)
        p.setBrush(Qt.NoBrush)
        path = QPainterPath(QPointF(w * 0.10, h * 0.30))
        path.lineTo(w * 0.55, h * 0.30)
        path.lineTo(w * 0.55, h * 0.72)
        path.lineTo(w * 0.90, h * 0.72)
        p.drawPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 150), 5, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(w * 0.10, h * 0.55), QPointF(w * 0.40, h * 0.55))
        p.drawLine(QPointF(w * 0.40, h * 0.55), QPointF(w * 0.40, h * 0.86))
        # A valve on the main pipe and its wheel.
        p.setPen(Qt.NoPen)
        p.setBrush(white)
        p.drawRoundedRect(QRectF(w * 0.30 - 7, h * 0.30 - 8, 14, 16), 3, 3)
        p.drawRect(QRectF(w * 0.30 - 1.5, h * 0.30 - 18, 3, 10))
        p.drawRoundedRect(QRectF(w * 0.30 - 10, h * 0.30 - 22, 20, 5),
                          2.5, 2.5)
        p.drawEllipse(QPointF(w * 0.75, h * 0.72), 6.5, 6.5)
    elif name == "mechanical":
        def gear(cx, cy, r, teeth, alpha):
            poly = []
            for i in range(teeth * 4):
                a = 2 * math.pi * i / (teeth * 4)
                rr = r if (i % 4) in (0, 1) else r * 0.80
                poly.append(QPointF(cx + rr * math.cos(a),
                                    cy + rr * math.sin(a)))
            path = QPainterPath()
            path.addPolygon(QPolygonF(poly))
            path.closeSubpath()
            path.addEllipse(QPointF(cx, cy), r * 0.32, r * 0.32)
            p.setPen(QPen(QColor(255, 255, 255, 235), 1.3))
            p.setBrush(QColor(255, 255, 255, alpha))
            p.drawPath(path)
        gear(w * 0.42, h * 0.50, 30, 10, 150)
        gear(w * 0.42 + 44, h * 0.50 - 16, 18, 7, 90)
    elif name == "civil":
        white = QColor(255, 255, 255, 235)
        deck = h * 0.40
        p.setPen(QPen(white, 1.4))
        p.setBrush(QColor(255, 255, 255, 140))
        p.drawRect(QRectF(w * 0.06, deck - 5, w * 0.88, 6))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(white, 2.4))
        arch = QPainterPath(QPointF(w * 0.20, h * 0.78))
        arch.quadTo(w * 0.50, deck - 14, w * 0.80, h * 0.78)
        p.drawPath(arch)
        p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
        for f in (0.30, 0.40, 0.50, 0.60, 0.70):
            x = w * f
            t = (x - w * 0.20) / (w * 0.60)
            y = ((1 - t) ** 2 * h * 0.78 + 2 * (1 - t) * t * (deck - 14)
                 + t ** 2 * h * 0.78)
            p.drawLine(QPointF(x, deck + 1), QPointF(x, y))
        p.setPen(QPen(QColor(255, 255, 255, 150), 1.3))
        for k in range(3):
            y = h * 0.84 + k * 5
            wave = QPainterPath(QPointF(w * 0.08, y))
            for i in range(8):
                x = w * 0.08 + (i + 0.5) * w * 0.105
                wave.quadTo(x, y + (3 if i % 2 else -3),
                            w * 0.08 + (i + 1) * w * 0.105, y)
            p.drawPath(wave)
    elif name == "lighting":
        cx = w * 0.46
        glow = QLinearGradient(0, h * 0.30, 0, h * 0.90)
        glow.setColorAt(0, QColor(255, 240, 190, 170))
        glow.setColorAt(1, QColor(255, 240, 190, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawPolygon(QPolygonF([QPointF(cx - 10, h * 0.36),
                                 QPointF(cx + 10, h * 0.36),
                                 QPointF(cx + 40, h * 0.90),
                                 QPointF(cx - 40, h * 0.90)]))
        p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
        p.drawLine(QPointF(cx, 0), QPointF(cx, h * 0.18))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 240))
        shade = QPainterPath(QPointF(cx - 6, h * 0.18))
        shade.lineTo(cx + 6, h * 0.18)
        shade.lineTo(cx + 16, h * 0.36)
        shade.lineTo(cx - 16, h * 0.36)
        shade.closeSubpath()
        p.drawPath(shade)
        p.setBrush(QColor(255, 236, 170))
        p.drawEllipse(QPointF(cx, h * 0.37), 5, 3)
        p.setBrush(QColor(255, 255, 255, 200))
        p.drawRoundedRect(QRectF(cx - 30, h * 0.80, 60, 4), 2, 2)
        _person(p, w - 20, h - 10, 34)
    elif name == "stairs":
        # Rising away from the eye: the farthest (tallest) step first, so
        # each nearer one covers the foot of the one behind it.
        at = _iso(w * 0.46, h * 0.80, 0.85)
        for i in range(6):
            _box(p, at, -30 + i * 10, -14, 0, 10, 28, 7 * (6 - i))
        _person(p, w - 18, h - 10, 32)


def art_picture(name: str, size: QSize = PICTURE) -> QPixmap:
    """One of the drawings (:data:`core.templates.ART`) on its colour,
    without a unit: what a user template can show instead of its view."""
    w, h = size.width(), size.height()
    pix, p = _pixmap(size)
    a, b = (QColor(c) for c in _HUES.get(name, ("#4b5563", "#8a94a3")))
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0, a)
    grad.setColorAt(1, b)
    p.setClipPath(_rounded(size, 8 * w / PICTURE.width()))
    p.fillRect(QRectF(0, 0, w, h), grad)
    p.scale(w / _ART_BASE.width(), h / _ART_BASE.height())
    _art(p, name, _ART_BASE.width(), _ART_BASE.height())
    p.end()
    return pix


def _unit_pill(p: QPainter, text: str, ink: QColor, h: float) -> None:
    font = QFont()
    font.setPixelSize(12)
    font.setBold(True)
    p.setFont(font)
    fm = QFontMetrics(font)
    pill = QRectF(9, h - 9 - 20, fm.horizontalAdvance(text) + 16, 20)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 235))
    p.drawRoundedRect(pill, 10, 10)
    p.setPen(ink)
    p.drawText(pill, Qt.AlignCenter, text)


def builtin_picture(template, size: QSize = PICTURE) -> QPixmap:
    """A ready-made template's picture, drawn here: a colour of its own,
    what it is for in white lines (with the scale figure when it brings
    one) and the unit it works in."""
    w, h = size.width(), size.height()
    pix, p = _pixmap(size)
    name = template.key.split(":", 1)[-1]
    a, b = (QColor(c) for c in _HUES.get(name, ("#4b5563", "#8a94a3")))
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0, a)
    grad.setColorAt(1, b)
    p.setClipPath(_rounded(size))
    p.fillRect(QRectF(0, 0, w, h), grad)
    p.scale(w / _ART_BASE.width(), h / _ART_BASE.height())
    _art(p, name, _ART_BASE.width(), _ART_BASE.height())
    mark = _UNIT_MARK.get(template.units or "", "")
    if mark:
        _unit_pill(p, mark, a.darker(130), _ART_BASE.height())
    p.end()
    return pix


# ---- The user's templates and the recent documents ---------------------------

def user_picture(template, size: QSize = PICTURE, pinned: bool = False
                 ) -> QPixmap:
    """The user's template as chosen: one of the drawings, an image of
    the user's or the view saved in it — or its initial on a plain card
    when it has none. (A pin is drawn on the card itself.)"""
    pic = getattr(template, "picture", "") or ""
    if pic.startswith(templates.ART_PREFIX):
        return art_picture(pic[len(templates.ART_PREFIX):], size)
    if pic == templates.PICTURE_IMAGE and template.path is not None:
        try:
            data = templates.image_path(template.path).read_bytes()
        except OSError:
            data = None
        if data:
            return _sheet_picture(data, size, template.name)
    return _sheet_picture(templates.thumbnail_of(template), size,
                          template.name)


def file_picture(path, size: QSize = PICTURE) -> QPixmap:
    """The picture saved in the document at ``path``, or its initial."""
    from formats import igz
    try:
        data = igz.read_thumbnail(path)
    except Exception:  # noqa: BLE001 - a damaged file just shows no picture
        data = None
    return _sheet_picture(data, size, Path(path).stem)


def _sheet_picture(data, size: QSize = PICTURE, name: str = "") -> QPixmap:
    src = QPixmap()
    if isinstance(data, QPixmap):
        src = data
    elif data:
        src.loadFromData(data)
    w, h = size.width(), size.height()
    pix, p = _pixmap(size)
    p.setClipPath(_rounded(size, 8 * w / PICTURE.width()))
    if not src.isNull():
        # The saved view fills the card (cut to fit, never squeezed).
        p.fillRect(QRectF(0, 0, w, h), QColor(244, 243, 239))
        scale = max(w / src.width(), h / src.height())
        sw, sh = src.width() * scale, src.height() * scale
        p.drawPixmap(QRectF((w - sw) / 2, (h - sh) / 2, sw, sh), src,
                     QRectF(src.rect()))
    else:
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0, QColor("#55606e"))
        grad.setColorAt(1, QColor("#828d9b"))
        p.fillRect(QRectF(0, 0, w, h), grad)
        font = QFont()
        font.setPixelSize(int(h * 0.42))
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255, 225))
        p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter,
                   (name.strip()[:1] or "?").upper())
    p.end()
    return pix


def _draw_pin(p: QPainter, cx: float, cy: float, color: QColor) -> None:
    """A round badge with a drawing pin in it, centred at ``cx, cy``."""
    p.setPen(QPen(QColor(255, 255, 255), 1.5))
    p.setBrush(color)
    p.drawEllipse(QRectF(cx - 10, cy - 10, 20, 20))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255))
    # The head, the plate under it and the point.
    p.drawRoundedRect(QRectF(cx - 3, cy - 6, 6, 5), 1.5, 1.5)
    p.drawRect(QRectF(cx - 5, cy - 1.5, 10, 2))
    p.drawRect(QRectF(cx - 0.75, cy, 1.5, 6))


def shown_name(template) -> str:
    return tr(template.name) if template.builtin else template.name


def shown_description(template) -> str:
    return (tr(template.description) if template.builtin
            else template.description)


def _accent() -> QColor:
    try:
        from views.theme import accent_color
        return QColor(accent_color())
    except Exception:  # noqa: BLE001 - no theme yet (tests): the palette's
        return QGuiApplication.palette().highlight().color()


# ---- The cards -------------------------------------------------------------------

class _CardDelegate(QStyledItemDelegate):
    """A card: the picture with rounded corners, the name under it (two
    lines at most), a quiet subtitle; a tinted frame in the accent colour
    when picked, a soft one under the mouse; «Default» and the pin as
    badges on the picture."""

    def __init__(self, parent=None, picture: QSize = PICTURE,
                 card: QSize = CARD) -> None:
        super().__init__(parent)
        self._picture, self._card = picture, card

    def sizeHint(self, option, index):  # noqa: N802 - Qt override
        return self._card

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        pal = option.palette
        text = pal.text().color()
        accent = _accent()
        card = QRectF(option.rect).adjusted(4, 3, -4, -3)
        picked = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        if picked:
            fill = QColor(accent)
            fill.setAlpha(46)
            p.setPen(QPen(accent, 2))
            p.setBrush(fill)
            p.drawRoundedRect(card.adjusted(1, 1, -1, -1), 10, 10)
        elif hover:
            fill = QColor(text)
            fill.setAlpha(20)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(card, 10, 10)

        size = self._picture
        pic = QRectF(card.center().x() - size.width() / 2, card.top() + 8,
                     size.width(), size.height())
        pix = index.data(_PIX)
        if isinstance(pix, QPixmap) and not pix.isNull():
            p.drawPixmap(pic.topLeft(), pix)
        edge = QColor(text)
        edge.setAlpha(45)
        p.setPen(QPen(edge, 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(pic.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

        if index.data(_DEFAULT):
            self._badge(p, tr("Default one"), pic, accent)
        if index.data(_PINNED):
            _draw_pin(p, pic.right() - 14, pic.top() + 14, accent)

        font = QFont(option.font)
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        p.setPen(text)
        fm = QFontMetrics(font)
        name_box = QRectF(card.left() + 6, pic.bottom() + 7,
                          card.width() - 12, fm.lineSpacing() * 2 + 1)
        name = index.data(Qt.DisplayRole) or ""
        # Not clipped to the box: a script drawn by a fallback font (Arabic,
        # Lao) stands taller than this font's line and came out chopped.
        drawn = p.drawText(name_box, Qt.AlignHCenter | Qt.AlignTop
                           | Qt.TextWordWrap | Qt.TextDontClip,
                           self._two_lines(name, fm, int(name_box.width())))
        sub = index.data(_SUB) or ""
        if sub:
            small = QFont(option.font)
            small.setPointSizeF(max(7.0, option.font.pointSizeF() - 1))
            p.setFont(small)
            quiet = QColor(text)
            quiet.setAlpha(150)
            p.setPen(quiet)
            sfm = QFontMetrics(small)
            lines = 2 if fm.horizontalAdvance(name) > name_box.width() else 1
            top = name_box.top() + fm.lineSpacing() * lines + 2
            if isinstance(drawn, QRectF) and drawn.isValid():
                top = max(top, drawn.bottom() + 2)   # the taller script's lines
            p.drawText(QRectF(name_box.left(), top, name_box.width(),
                              sfm.lineSpacing()),
                       Qt.AlignHCenter | Qt.AlignTop | Qt.TextDontClip,
                       sfm.elidedText(sub, Qt.ElideRight,
                                      int(name_box.width())))
        p.restore()

    @staticmethod
    def _two_lines(name: str, fm: QFontMetrics, width: int) -> str:
        """``name`` as it fits in two lines, cut with «…» past them."""
        if fm.horizontalAdvance(name) <= width:
            return name
        words, first = name.split(), ""
        while words and fm.horizontalAdvance(
                (first + " " + words[0]).strip()) <= width:
            first = (first + " " + words.pop(0)).strip()
        if not first:                       # one long word
            return fm.elidedText(name, Qt.ElideRight, width * 2)
        rest = " ".join(words)
        return first + "\n" + fm.elidedText(rest, Qt.ElideRight, width)

    @staticmethod
    def _badge(p: QPainter, text: str, pic: QRectF, accent: QColor) -> None:
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        fm = QFontMetrics(font)
        box = QRectF(pic.left() + 7, pic.top() + 7,
                     fm.horizontalAdvance(text) + 14, 19)
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        p.drawRoundedRect(box, 9.5, 9.5)
        p.setPen(QColor(255, 255, 255))
        p.drawText(box, Qt.AlignCenter, text)


class _LineDelegate(QStyledItemDelegate):
    """A recent file as one line: its name, the folder it is in and when
    it was last saved."""

    def sizeHint(self, option, index):  # noqa: N802 - Qt override
        return QSize(0, LINE_HEIGHT)

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        text = option.palette.text().color()
        line = QRectF(option.rect).adjusted(4, 1, -4, -1)
        if option.state & QStyle.State_Selected:
            accent = _accent()
            fill = QColor(accent)
            fill.setAlpha(46)
            p.setPen(QPen(accent, 1.5))
            p.setBrush(fill)
            p.drawRoundedRect(line.adjusted(1, 1, -1, -1), 6, 6)
        elif option.state & QStyle.State_MouseOver:
            fill = QColor(text)
            fill.setAlpha(20)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(line, 6, 6)
        line.adjust(10, 0, -10, 0)

        def put(left, width, words, font, color, side=Qt.AlignLeft,
                cut=Qt.ElideRight):
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(left, line.top(), width, line.height()),
                       side | Qt.AlignVCenter | Qt.TextSingleLine,
                       QFontMetrics(font).elidedText(words, cut, int(width)))

        quiet = QColor(text)
        quiet.setAlpha(150)
        bold = QFont(option.font)
        bold.setWeight(QFont.DemiBold)
        when = index.data(_SUB) or ""
        date = QFontMetrics(option.font).horizontalAdvance(when) + 4
        names = (line.width() - date) * 0.42
        put(line.left(), names, index.data(Qt.DisplayRole) or "", bold, text)
        put(line.left() + names + 14, line.width() - date - names - 28,
            str(Path(index.data(Qt.UserRole)).parent), option.font, quiet,
            cut=Qt.ElideMiddle)
        put(line.right() - date, date, when, option.font, quiet,
            Qt.AlignRight)
        p.restore()


#: The rows of cards: no background of their own, and a thin, quiet
#: scroll bar (just a rounded handle) when the cards need more room.
_LIST_STYLE = (
    "QListWidget { background: transparent; }"
    "QScrollBar:vertical { background: transparent; width: 10px;"
    " margin: 2px 1px; }"
    "QScrollBar::handle:vertical { background: rgba(128, 128, 128, 110);"
    " border-radius: 4px; min-height: 32px; }"
    "QScrollBar::handle:vertical:hover {"
    " background: rgba(128, 128, 128, 180); }"
    "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {"
    " height: 0; border: none; background: none; }"
    "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {"
    " background: transparent; }")


def _taller_script(font: QFont) -> int:
    """How much taller than ``font``'s own line a line of the interface's
    language is drawn: 0 for a script the font holds, more for one that
    comes from a fallback font (Arabic, Lao)."""
    sample = tr("Small parts and 3D printing")
    img = QPixmap(10, 10)
    p = QPainter(img)
    p.setFont(font)
    drawn = p.drawText(QRectF(0, 0, 2000, 400), Qt.AlignLeft | Qt.AlignTop,
                       sample)
    p.end()
    return max(0, int(drawn.height()) - QFontMetrics(font).lineSpacing())


class _Pictures(QListWidget):
    """A row of template cards on the window's own background."""

    def __init__(self, parent=None, picture: QSize = PICTURE,
                 card: QSize = CARD) -> None:
        super().__init__(parent)
        # Room for a name of two lines and the subtitle in a taller script.
        bold, small = QFont(self.font()), QFont(self.font())
        bold.setWeight(QFont.DemiBold)
        small.setPointSizeF(max(7.0, self.font().pointSizeF() - 1))
        card = QSize(card.width(), card.height()
                     + 2 * _taller_script(bold) + _taller_script(small))
        self._card = card
        self._cards = _CardDelegate(self, picture, card)
        self._lines = _LineDelegate(self)
        self.setIconSize(picture)
        self.setResizeMode(QListWidget.Adjust)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.show_lines(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet(_LIST_STYLE)
        self.viewport().setAutoFillBackground(False)
        # Up and down, never sideways.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)

    def show_lines(self, on: bool) -> None:
        """One line for each, by name, instead of cards."""
        # The view mode comes first: it resets the flow and the wrapping.
        self.setViewMode(QListWidget.ListMode if on else QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        # Cards that do not fit go on the rows below.
        self.setFlow(QListWidget.TopToBottom if on
                     else QListWidget.LeftToRight)
        self.setWrapping(not on)
        self.setGridSize(QSize() if on else self._card)
        self.setItemDelegate(self._lines if on else self._cards)
        self.setMinimumHeight((LINE_HEIGHT * LINES_SHOWN if on
                               else self._card.height()) + 4)

    def keep_one_row(self, on: bool) -> None:
        """As tall as one row of cards and no more (the ready-made ones
        are few, and the room left goes to the others), or free to grow."""
        self.setMaximumHeight(self._card.height() + 4 if on
                              else QWIDGETSIZE_MAX)


def _link(text: str, tip: str = "") -> QPushButton:
    """A quiet button in the accent colour, for a section's own actions."""
    b = QPushButton(text)
    b.setFlat(True)
    b.setCursor(Qt.PointingHandCursor)
    b.setToolTip(tip)
    a = _accent()
    b.setStyleSheet(
        "QPushButton { border: none; padding: 3px 8px; border-radius: 4px;"
        f" color: {a.name()}; background: transparent; }}"
        "QPushButton:hover { background: rgba(%d, %d, %d, 40); }"
        % (a.red(), a.green(), a.blue()))
    return b


def _primary(button: QPushButton) -> None:
    """The window's main action, in the accent colour."""
    a = _accent()
    button.setDefault(True)
    button.setMinimumWidth(110)
    button.setStyleSheet(
        f"QPushButton {{ background: {a.name()}; color: white;"
        " border: none; border-radius: 5px; padding: 6px 20px;"
        " font-weight: 600; }"
        f"QPushButton:hover {{ background: {a.lighter(112).name()}; }}"
        f"QPushButton:pressed {{ background: {a.darker(112).name()}; }}")


def _title_font(widget) -> QFont:
    font = QFont(widget.font())
    font.setPointSizeF(font.pointSizeF() + 1.5)
    font.setWeight(QFont.DemiBold)
    return font


class TemplatesDialog(QDialog):
    """Pick a template; :meth:`chosen` is the result once accepted."""

    def __init__(self, parent=None, folder=None, at_start: bool = False
                 ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Start a Project") if at_start
                            else tr("New from Template"))
        self._at_start = at_start
        self._current = None            # a template, or a recent document
        self._folder = folder
        cols = len(templates.BUILTIN)
        # Compact by default; the rows of your templates and the recent
        # files scroll, and the window grows when dragged from its edge.
        self.setMinimumWidth(cols * CARD.width() + 64)
        self.setSizeGripEnabled(True)
        avail = (self.screen().availableGeometry().height()
                 if self.screen() is not None else 900)
        self._avail = avail
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(4)

        # What the window shows: the wheel sits at the right of whichever
        # heading comes first (see _update_groups).
        self.options_button = QToolButton(self)
        self.options_button.setIcon(tool_icon("panel_options"))
        self.options_button.setIconSize(QSize(20, 20))
        self.options_button.setAutoRaise(True)
        self.options_button.setCursor(Qt.PointingHandCursor)
        self.options_button.setToolTip(tr("Options"))
        self.options_button.setAccessibleName(tr("Options"))
        self.options_button.clicked.connect(self._open_options)

        self.builtin_heading = self._header(self._title(tr("Ready-made")))
        root.addWidget(self.builtin_heading)
        self.builtin_list = _Pictures(self)
        root.addWidget(self.builtin_list)

        self.load_button = _link(tr("Load a Template…"), tr(
            "Add a template from a .igz file: one brought from another "
            "computer, or any document of yours."))
        self.load_button.clicked.connect(lambda: self.load_template())
        self.folder_button = _link(tr("Open folder"),
                                   tr("Open the templates folder"))
        self.folder_button.clicked.connect(self._open_folder)
        self.user_count = QLabel()
        self.user_count.setStyleSheet("color: palette(placeholder-text);")
        self.user_heading = self._header(self._title(tr("Your templates")),
                                         self.load_button, self.folder_button,
                                         count=self.user_count)
        root.addWidget(self.user_heading)
        self.user_list = _Pictures(self)
        self.user_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.user_list.customContextMenuRequested.connect(self._user_menu)
        root.addWidget(self.user_list, 1)
        self.empty_note = QLabel(tr(
            "None yet. Draw what every project of yours starts with (units, "
            "layers, styles, a title block…) and keep it with File ▸ Save as "
            "Template…"))
        self.empty_note.setWordWrap(True)
        self.empty_note.setAlignment(Qt.AlignCenter)
        self.empty_note.setMinimumHeight(SHORT_ROW - 30)
        self.empty_note.setStyleSheet(
            "QLabel { color: palette(placeholder-text);"
            " border: 1px dashed palette(mid); border-radius: 10px;"
            " padding: 18px 40px; margin: 4px; }")
        root.addWidget(self.empty_note, 1)

        # The documents opened last: only when IngeTrazo starts, under the
        # templates (going back to yesterday's work is also a usual pick).
        self.recent_clear = _link(tr("Clear list"))
        self.recent_clear.clicked.connect(self.clear_recent)
        self.recent_heading = self._header(self._title(tr("Recent files")),
                                           self.recent_clear)
        root.addWidget(self.recent_heading)
        self.recent_list = _Pictures(self, SMALL_PICTURE, SMALL_CARD)
        self.recent_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.recent_list.customContextMenuRequested.connect(
            self._recent_menu)
        # Shares the room left with Your templates; more cards than fit
        # go on rows below, reached by scrolling down.
        root.addWidget(self.recent_list, 1)
        # Only when the recent files are the one group shown.
        self.recent_note = QLabel(tr("(no recent documents)"))
        self.recent_note.setAlignment(Qt.AlignCenter)
        self.recent_note.setStyleSheet("color: palette(placeholder-text);")
        root.addWidget(self.recent_note, 1)

        # What is picked, and whether File ▸ New starts from it.
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color: palette(mid);")
        root.addSpacing(6)
        root.addWidget(line)
        root.addSpacing(4)
        details = QHBoxLayout()
        details.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.picked_name = QLabel()
        self.picked_name.setFont(_title_font(self))
        words.addWidget(self.picked_name)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setStyleSheet("color: palette(placeholder-text);")
        words.addWidget(self.description)
        details.addLayout(words, 1)
        self.default_box = QCheckBox(tr(
            "Use as the default template (File ▸ New and the start of "
            "IngeTrazo)"))
        details.addWidget(self.default_box, 0, Qt.AlignTop)
        root.addLayout(details)
        root.addSpacing(6)

        row = QHBoxLayout()
        # Whether this window comes up when IngeTrazo starts: shown there
        # and from the File menu alike, so it can be turned back on too.
        self.start_box = QCheckBox(tr(
            "Show this window when IngeTrazo starts"))
        self.start_box.setChecked(templates.show_at_start())
        self.start_box.setToolTip(tr(
            "Untick it and IngeTrazo starts on a plain document. It can be "
            "turned back on here or in {where}.",
            where=f"{tr('Preferences')} ▸ {tr('General')}"))
        row.addWidget(self.start_box)
        row.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.create_button = self.buttons.addButton(
            tr("Create"), QDialogButtonBox.AcceptRole)
        self.create_button.setDefault(True)
        self.create_button.setMinimumWidth(110)
        # The main action in the accent colour, Cancel as it is.
        _primary(self.create_button)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row.addWidget(self.buttons)
        root.addLayout(row)

        for lst in self._lists():
            lst.currentItemChanged.connect(
                lambda cur, _prev, lst=lst: self._picked(lst, cur))
            lst.itemDoubleClicked.connect(lambda _i: self.accept())
        self.resize(cols * CARD.width() + 96, 0)
        self.refresh()

    def _lists(self):
        return (self.builtin_list, self.user_list, self.recent_list)

    def _title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(_title_font(self))
        return label

    @staticmethod
    def _header(title, *actions, count=None) -> QWidget:
        """A section's heading: its title, how many, its own actions at
        the right."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 2)
        row.setSpacing(8)
        row.addWidget(title)
        if count is not None:
            row.addWidget(count)
        row.addStretch(1)
        for a in actions:
            row.addWidget(a)
        return box

    # ---- What is shown: the wheel -----------------------------------------

    def _groups(self) -> list[str]:
        """The groups this window can show: the recent files only when
        IngeTrazo starts."""
        return [g for g in templates.GROUP_KEYS
                if g != "recent" or self._at_start]

    def shown_groups(self) -> list[str]:
        """The groups shown: never none (File ▸ New from Template… with
        only the recent files on shows the templates all the same)."""
        groups = self._groups()
        return [g for g in groups if templates.show_group(g)] or groups

    def show_group(self, group: str, on: bool) -> None:
        """Show ``group`` or hide it, now and the next times; the last one
        left stays."""
        shown = set(self.shown_groups())
        (shown.add if on else shown.discard)(group)
        if not shown:
            return
        for g in self._groups():
            templates.set_show_group(g, g in shown)
        self._update_groups()
        # What was picked stays as it is, unless it went out of sight.
        if not any(lst.currentItem() is not None and not lst.isHidden()
                   for lst in self._lists()):
            self._pick()

    def show_recent_as_list(self, on: bool) -> None:
        templates.set_recent_as_list(on)
        self.refresh(self._current)

    def options_menu(self) -> StayOpenMenu:
        """The wheel's menu: a tick for each group, and how the recent
        files look. It stays open while they are ticked."""
        menu = StayOpenMenu(self)
        names = {"builtin": tr("Ready-made"), "user": tr("Your templates"),
                 "recent": tr("Recent files")}
        ticks = {}
        menu.addSection(tr("Show"))
        for g in self._groups():
            ticks[g] = menu.addAction(names[g])
            ticks[g].setCheckable(True)
        looks = []
        if self._at_start:
            menu.addSection(names["recent"])
            group = QActionGroup(menu)
            for text, as_list in ((tr("Thumbnails"), False),
                                  (tr("List"), True)):
                act = menu.addAction(text)
                act.setCheckable(True)
                act.setChecked(templates.recent_as_list() == as_list)
                group.addAction(act)
                act.triggered.connect(
                    lambda _on, v=as_list: self.show_recent_as_list(v))
                looks.append(act)

        def update() -> None:
            shown = self.shown_groups()
            for g, act in ticks.items():
                act.setChecked(g in shown)
                act.setEnabled(shown != [g])        # the last one stays
            for act in looks:
                act.setEnabled("recent" in shown)

        def ticked(g: str, on: bool) -> None:
            self.show_group(g, on)
            update()

        for g, act in ticks.items():
            act.triggered.connect(lambda on, g=g: ticked(g, on))
        update()
        return menu

    def _open_options(self) -> None:
        menu = self.options_menu()
        button = self.options_button
        corner = button.mapToGlobal(button.rect().bottomRight())
        corner.setX(corner.x() - menu.sizeHint().width())
        menu.exec(corner)
        menu.deleteLater()

    def _update_groups(self) -> None:
        """Show the groups that are on, the wheel on the first heading,
        and give the ones left the room of the others."""
        shown = self.shown_groups()
        mine = self.user_list.count() > 0
        recent = self.recent_list.count() > 0
        only_recent = shown == ["recent"]
        headings = (
            (self.builtin_heading, "builtin" in shown),
            (self.user_heading, "user" in shown),
            (self.recent_heading, "recent" in shown
             and (recent or only_recent)))
        self.builtin_list.setVisible("builtin" in shown)
        self.user_list.setVisible("user" in shown and mine)
        self.empty_note.setVisible("user" in shown and not mine)
        self.recent_list.setVisible("recent" in shown and recent)
        self.recent_note.setVisible(only_recent and not recent)
        self.recent_clear.setVisible(recent)
        first = True
        for heading, on in headings:
            heading.setVisible(on)
            if on:
                heading.layout().setContentsMargins(0, 0 if first else 6,
                                                    0, 2)
                if first and self.options_button.parent() is not heading:
                    heading.layout().addWidget(self.options_button)
                    self.options_button.show()
                first = False

        # The ready-made ones keep to one row unless nothing else is there.
        alone = not any(on for _h, on in headings[1:])
        self.builtin_list.keep_one_row(not alone)
        self.layout().setStretchFactor(self.builtin_list, int(alone))
        # Just as tall as one whole row of each group needs: no empty room
        # by default (it grows when dragged from its edge, and stays so).
        self.layout().activate()
        need = min(int(self._avail * 0.9),
                   self.layout().minimumSize().height())
        if not alone:
            need = max(need, 500)
        self.setMinimumHeight(min(need, 500))
        if alone or self.height() < need:
            self.resize(self.width(), need)

    # ---- Filling --------------------------------------------------------

    def refresh(self, select=None) -> None:
        """Fill the rows again; pick ``select`` (a template or its key, or
        a recent document), else what :meth:`_pick` falls back to."""
        default = templates.default_key()
        for lst in self._lists():
            lst.blockSignals(True)
            lst.clear()
        locale = QLocale()
        as_list = templates.recent_as_list()
        self.recent_list.show_lines(as_list)
        for path in self._recent_files():
            item = QListWidgetItem(path.stem)
            item.setData(Qt.UserRole, path)
            if not as_list:
                item.setData(_PIX, file_picture(path, SMALL_PICTURE))
            try:
                when = QDateTime.fromSecsSinceEpoch(int(path.stat().st_mtime))
                item.setData(_SUB, locale.toString(when, QLocale.ShortFormat))
            except OSError:
                pass
            item.setToolTip(str(path))
            self.recent_list.addItem(item)
        from core.units import PROFILE_LABELS
        for t in templates.BUILTIN:
            self._add(self.builtin_list, t, builtin_picture(t), default,
                      tr(PROFILE_LABELS.get(t.units or "", "")))
        mine = templates.user_templates(self._folder)
        pinned = set(templates.pinned_keys())
        for t in mine:
            item = self._add(self.user_list, t, user_picture(t), default,
                             t.description.splitlines()[0]
                             if t.description else "")
            item.setData(_PINNED, t.key in pinned)
        self.user_count.setText(str(len(mine)) if mine else "")
        for lst in self._lists():
            lst.blockSignals(False)
        self._update_groups()
        self._pick(select)

    def _add(self, lst, template, picture, default: str, sub: str = ""):
        item = QListWidgetItem(shown_name(template))
        item.setData(Qt.UserRole, template)
        item.setData(_PIX, picture)
        item.setData(_SUB, sub)
        item.setData(_DEFAULT, template.key == default)
        item.setToolTip(shown_description(template))
        lst.addItem(item)
        return item

    def _recent_files(self) -> list:
        return recent_files.existing() if self._at_start else []

    def _pick(self, what=None) -> None:
        """Pick ``what`` if it is in sight, else the default template, else
        the first one of the first group shown."""
        if isinstance(what, Path):
            for i in range(self.recent_list.count()):
                item = self.recent_list.item(i)
                if (item.data(Qt.UserRole) == what
                        and not self.recent_list.isHidden()):
                    self._go_to(self.recent_list, item)
                    return
        elif what is not None and self.select_key(
                what if isinstance(what, str) else what.key):
            return
        if self.select_key(templates.default_key()):
            return
        for lst in self._lists():
            if not lst.isHidden() and lst.count():
                self._go_to(lst, lst.item(0))
                return
        # Nothing in sight to start from.
        for lst in self._lists():
            lst.setCurrentItem(None)
        self._current = None
        self.picked_name.clear()
        self.description.clear()
        self.default_box.setChecked(False)
        self.default_box.setEnabled(False)
        self.create_button.setEnabled(False)

    def _go_to(self, lst, item) -> None:
        lst.setCurrentItem(item)
        self._picked(lst, item)
        # The keyboard starts there too: a row taking the focus on show
        # would pick its first picture instead.
        lst.setFocus()

    def select_key(self, key: str) -> bool:
        """Pick the template ``key``, if its group is shown."""
        for lst in (self.builtin_list, self.user_list):
            for i in range(lst.count()):
                item = lst.item(i)
                if (item.data(Qt.UserRole).key == key
                        and not lst.isHidden()):
                    self._go_to(lst, item)
                    return True
        return False

    def _picked(self, lst, item) -> None:
        if item is None:
            return
        for other in self._lists():
            if other is lst:
                continue
            other.blockSignals(True)
            other.clearSelection()
            other.setCurrentItem(None)
            other.blockSignals(False)
        self._current = item.data(Qt.UserRole)
        self.create_button.setEnabled(True)
        self.picked_name.setText(item.text())
        if isinstance(self._current, Path):
            # A recent document: it opens as it is, no template about it.
            self.description.setText(str(self._current))
            self.default_box.setChecked(False)
            self.default_box.setEnabled(False)
            self.create_button.setText(tr("Open"))
            return
        self.default_box.setEnabled(True)
        self.create_button.setText(tr("Create"))
        self.description.setText(shown_description(self._current))
        self.default_box.setChecked(
            self._current.key == templates.default_key())

    # ---- The result -------------------------------------------------------

    def chosen(self):
        """The template picked, or ``None`` (none, or a recent document:
        see :meth:`chosen_file`)."""
        current = self._current
        return None if isinstance(current, Path) else current

    def chosen_file(self):
        """The recent document picked instead of a template, or ``None``."""
        current = self._current
        return current if isinstance(current, Path) else None

    def done(self, result: int) -> None:
        # Create or Cancel alike: the tick about the start is kept.
        templates.set_show_at_start(self.start_box.isChecked())
        super().done(result)

    def accept(self) -> None:
        if self.chosen_file() is not None:
            super().accept()
            return
        t = self.chosen()
        if t is None:
            return
        if self.default_box.isChecked():
            templates.set_default(t.key)
        elif templates.default_key() == t.key:
            templates.set_default(None)
        super().accept()

    # ---- The user's own: right click ----------------------------------------

    def _user_menu(self, pos) -> None:
        item = self.user_list.itemAt(pos)
        if item is None:
            return
        t = item.data(Qt.UserRole)
        menu = QMenu(self)
        if templates.is_pinned(t):
            menu.addAction(tr("Unpin"), lambda: self.pin(t, False))
        else:
            menu.addAction(tr("Pin to the top"), lambda: self.pin(t, True))
        menu.addSeparator()
        menu.addAction(tr("Change Picture…"), lambda: self.change_picture(t))
        menu.addAction(tr("Rename…"), lambda: self.rename(t))
        menu.addAction(tr("Save a Copy…"), lambda: self.export(t))
        menu.addAction(tr("Delete"), lambda: self.delete(t))
        menu.addSeparator()
        menu.addAction(tr("Open the templates folder"), self._open_folder)
        menu.exec(self.user_list.viewport().mapToGlobal(pos))

    # ---- The recent files: right click ---------------------------------------

    def _recent_menu(self, pos) -> None:
        item = self.recent_list.itemAt(pos)
        if item is None:
            return
        path = item.data(Qt.UserRole)
        menu = QMenu(self)
        menu.addAction(tr("Remove from the list"),
                       lambda: self.forget_recent(path))
        menu.addAction(tr("Clear list"), self.clear_recent)
        menu.addSeparator()
        hide = menu.addAction(tr("Hide recent files"),
                              lambda: self.show_group("recent", False))
        hide.setEnabled(self.shown_groups() != ["recent"])
        menu.exec(self.recent_list.viewport().mapToGlobal(pos))

    def forget_recent(self, path) -> None:
        """Take ``path`` off the recent files (the document stays where
        it is)."""
        recent_files.forget(path)
        self.refresh(self._current)

    def clear_recent(self) -> None:
        recent_files.clear()
        self.refresh(self._current)

    def pin(self, template, pinned: bool = True) -> None:
        """Pin ``template`` first among the user's, or unpin it."""
        templates.set_pinned(template, pinned)
        self.refresh(template.key)

    def load_template(self, path: str | None = None) -> bool:
        """Add a template from a ``.igz`` the user picks (or ``path``)."""
        title = tr("Load a Template")
        if path is None:
            from views.filedialogs import file_dialogs
            path, _f = file_dialogs.getOpenFileName(
                self, title, str(Path.home()),
                tr("IngeTrazo document (*.igz)"))
            if not path:
                return False
        try:
            t = templates.import_user_template(Path(path),
                                               folder=self._folder)
        except FileExistsError as exc:
            if QMessageBox.question(
                    self, title,
                    tr("There is already a template called «{name}». "
                       "Replace it?", name=str(exc)),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No) != QMessageBox.Yes:
                return False
            t = templates.import_user_template(Path(path), folder=self._folder,
                                               replace=True)
        except (ValueError, OSError):
            QMessageBox.warning(self, title, tr(
                "«{name}» is not an IngeTrazo document.",
                name=Path(path).name))
            return False
        self.refresh(t.key)
        return True

    def export(self, template, target: str | None = None) -> bool:
        """Save a copy of ``template`` where the user says, to load it on
        another computer."""
        title = tr("Save a Copy of the Template")
        if target is None:
            from views.filedialogs import file_dialogs
            safe = "".join(c for c in template.name
                           if c not in '<>:"/\\|?*').strip() or "template"
            target, _f = file_dialogs.getSaveFileName(
                self, title, str(Path.home() / f"{safe}.igz"),
                tr("IngeTrazo document (*.igz)"))
            if not target:
                return False
        try:
            templates.export_user_template(template, Path(target))
        except OSError as exc:
            QMessageBox.warning(self, title, str(exc))
            return False
        return True

    def change_picture(self, template, picture: str | None = None,
                       image=None) -> bool:
        """Give ``template`` another picture: asked in a window, or the
        ``picture`` (and ``image``) given."""
        if picture is None:
            dlg = PictureDialog(template, self)
            ok = dlg.exec()
            picture, image = dlg.picker.value()
            dlg.deleteLater()
            if not ok:
                return False
        try:
            done = templates.set_picture(template, picture, image)
        except (ValueError, OSError):
            QMessageBox.warning(self, tr("Template picture"), tr(
                "«{name}» is not an image IngeTrazo can read.",
                name=Path(str(image)).name))
            return False
        self.refresh(done.key)
        return True

    def rename(self, template, name: str | None = None) -> bool:
        if name is None:
            name, ok = QInputDialog.getText(
                self, tr("Rename template"), tr("Name:"),
                text=template.name)
            if not ok:
                return False
        try:
            done = templates.rename_user_template(template, name)
        except FileExistsError:
            QMessageBox.warning(self, tr("Rename template"), tr(
                "There is already a template called «{name}».",
                name=name.strip()))
            return False
        except ValueError:
            return False
        self.refresh(done.key)
        return True

    def delete(self, template, ask: bool = True) -> bool:
        if ask and QMessageBox.question(
                self, tr("Delete template"),
                tr("Delete the template «{name}»? Documents made from it "
                   "keep everything they have.", name=template.name),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return False
        templates.delete_user_template(template)
        self.refresh()
        return True

    def _open_folder(self) -> None:
        folder = self._folder or templates.templates_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


#: The size of a choice in :class:`PicturePicker`.
TILE = QSize(96, 63)

#: The image files offered for a template's picture.
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp *.webp)"


class _TileDelegate(QStyledItemDelegate):
    """A choice of picture: the picture, framed in the accent colour when
    picked."""

    def sizeHint(self, option, index):  # noqa: N802 - Qt override
        return TILE + QSize(12, 12)

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(option.rect).adjusted(6, 6, -6, -6)
        pix = index.data(_PIX)
        if isinstance(pix, QPixmap):
            p.drawPixmap(box.topLeft(), pix)
        if option.state & QStyle.State_Selected:
            p.setPen(QPen(_accent(), 3))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(-2.5, -2.5, 2.5, 2.5), 8, 8)
        elif option.state & QStyle.State_MouseOver:
            edge = QColor(option.palette.text().color())
            edge.setAlpha(90)
            p.setPen(QPen(edge, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(-2, -2, 2, 2), 8, 8)
        p.restore()


def _caption_picture(text: str, glyph: str, size: QSize = TILE,
                     image: QPixmap | None = None) -> QPixmap:
    """A choice that is not a drawing: its picture (if any) or a quiet
    sheet with a sign, and a word on it."""
    w, h = size.width(), size.height()
    if image is not None and not image.isNull():
        pix = _sheet_picture(image, size)
    else:
        pix, p = _pixmap(size)
        p.setClipPath(_rounded(size, 6))
        p.fillRect(QRectF(0, 0, w, h), QColor(120, 128, 140, 70))
        font = QFont()
        font.setPixelSize(22)
        p.setFont(font)
        p.setPen(QColor(120, 128, 140))
        p.drawText(QRectF(0, 0, w, h - 12), Qt.AlignCenter, glyph)
        p.end()
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    font = QFont()
    font.setPixelSize(10)
    font.setBold(True)
    p.setFont(font)
    fm = QFontMetrics(font)
    label = fm.elidedText(text, Qt.ElideRight, w - 16)
    band = QRectF((w - fm.horizontalAdvance(label) - 12) / 2, h - 19,
                  fm.horizontalAdvance(label) + 12, 15)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 140))
    p.drawRoundedRect(band, 7.5, 7.5)
    p.setPen(QColor(255, 255, 255))
    p.drawText(band, Qt.AlignCenter, label)
    p.end()
    return pix


class PicturePicker(QListWidget):
    """How a template of the user's looks in the list: the view saved in
    it, one of sixteen drawings, or an image of the user's (asked for when
    that choice is clicked). :meth:`value` is ``(picture, image)`` as
    :func:`core.templates.set_picture` takes them."""

    def __init__(self, view: bytes | QPixmap | None = None,
                 current: str = "", image=None, parent=None) -> None:
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setWrapping(True)
        self.setGridSize(TILE + QSize(12, 12))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setItemDelegate(_TileDelegate(self))
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover)
        self.setStyleSheet("QListWidget { background: transparent; }")
        self._image = Path(image) if image else None
        view_pix = QPixmap()
        if isinstance(view, QPixmap):
            view_pix = view
        elif view:
            view_pix.loadFromData(view)
        self._add(templates.PICTURE_VIEW,
                  _caption_picture(tr("Saved view"), "◳", image=view_pix),
                  tr("The view saved in it"))
        for name in templates.ART:
            self._add(templates.ART_PREFIX + name, art_picture(name, TILE),
                      tr(ART_NAMES[name]))
        self._image_item = self._add(templates.PICTURE_IMAGE, QPixmap(),
                                     tr("An image of yours…"))
        self._show_image()
        rows = (self.count() + 5) // 6
        self.setFixedHeight(rows * self.gridSize().height() + 6)
        self.setMinimumWidth(6 * self.gridSize().width() + 12)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._settled = current or templates.PICTURE_VIEW
        self.select(self._settled)
        self.itemClicked.connect(self._clicked)

    def _add(self, key: str, pix: QPixmap, tip: str):
        item = QListWidgetItem(tip)
        item.setData(Qt.UserRole, key)
        item.setData(_PIX, pix)
        item.setToolTip(tip)
        self.addItem(item)
        return item

    def _show_image(self) -> None:
        shown = QPixmap(str(self._image)) if self._image else QPixmap()
        self._image_item.setData(_PIX, _caption_picture(
            tr("Your image") if not shown.isNull() else tr("Load…"), "+",
            image=shown if not shown.isNull() else None))

    def select(self, key: str) -> None:
        for i in range(self.count()):
            if self.item(i).data(Qt.UserRole) == key:
                self.setCurrentRow(i)
                return

    def _clicked(self, item) -> None:
        key = item.data(Qt.UserRole)
        if key == templates.PICTURE_IMAGE:
            self.choose_image()
            return
        self._settled = key

    def choose_image(self, path=None) -> bool:
        """Ask for the image (or take ``path``); a cancelled choice goes
        back to the one before."""
        if path is None:
            from views.filedialogs import file_dialogs
            path, _f = file_dialogs.getOpenFileName(
                self, tr("Template picture"), str(Path.home()),
                tr(IMAGE_FILTER))
        if not path or QPixmap(str(path)).isNull():
            if path:
                QMessageBox.warning(self, tr("Template picture"), tr(
                    "«{name}» is not an image IngeTrazo can read.",
                    name=Path(str(path)).name))
            self.select(self._settled)
            return False
        self._image = Path(path)
        self._show_image()
        self._settled = templates.PICTURE_IMAGE
        self.select(self._settled)
        return True

    def value(self) -> tuple[str, Path | None]:
        item = self.currentItem()
        key = item.data(Qt.UserRole) if item is not None else ""
        if key == templates.PICTURE_IMAGE and self._image is None:
            key = templates.PICTURE_VIEW
        return key, (self._image if key == templates.PICTURE_IMAGE
                     else None)


class PictureDialog(QDialog):
    """Right click ▸ Change Picture…: the picture of a template of the
    user's."""

    def __init__(self, template, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Template picture"))
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        title = QLabel(template.name)
        title.setFont(_title_font(self))
        root.addWidget(title)
        hint = QLabel(tr("How it looks in Your templates."))
        hint.setStyleSheet("color: palette(placeholder-text);")
        root.addWidget(hint)
        image = (templates.image_path(template.path)
                 if template.picture == templates.PICTURE_IMAGE else None)
        self.picker = PicturePicker(templates.thumbnail_of(template),
                                    template.picture, image, self)
        root.addWidget(self.picker)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel)
        _primary(buttons.button(QDialogButtonBox.Ok))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)


class SaveTemplateDialog(QDialog):
    """The name and description of a new template of the user's, and
    whether File ▸ New starts from it."""

    def __init__(self, parent=None, folder=None,
                 view: bytes | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Save as Template"))
        self.setMinimumWidth(6 * (TILE.width() + 12) + 170)
        self._folder = folder
        root = QVBoxLayout(self)
        intro = QLabel(tr(
            "The drawing in front becomes a template: its units, layers, "
            "materials, styles, scenes, view and anything drawn in it. "
            "The document itself is not changed."))
        intro.setWordWrap(True)
        root.addWidget(intro)
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText(tr("Interiors in centimetres"))
        form.addRow(tr("Name:"), self.name)
        self.desc = QPlainTextEdit()
        self.desc.setFixedHeight(64)
        self.desc.setPlaceholderText(tr(
            "What it brings, shown when it is picked"))
        form.addRow(tr("Description:"), self.desc)
        # How it will look in Your templates: the view by default.
        self.picker = PicturePicker(view, parent=self)
        form.addRow(tr("Picture:"), self.picker)
        root.addLayout(form)
        self.default_box = QCheckBox(tr(
            "Use as the default template (File ▸ New and the start of "
            "IngeTrazo)"))
        root.addWidget(self.default_box)
        self.error = QLabel()
        self.error.setStyleSheet("color: #b3261e;")
        self.error.setVisible(False)
        root.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        _primary(buttons.addButton(tr("Save"), QDialogButtonBox.AcceptRole))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.name.textEdited.connect(lambda _t: self.error.setVisible(False))

    def picture(self) -> tuple[str, Path | None]:
        """The picture chosen, as :func:`core.templates.set_picture`
        takes it."""
        return self.picker.value()

    def values(self) -> tuple[str, str, bool]:
        return (self.name.text().strip(), self.desc.toPlainText().strip(),
                self.default_box.isChecked())

    def accept(self) -> None:
        name = self.name.text().strip()
        if not name:
            self.error.setText(tr("Give the template a name."))
            self.error.setVisible(True)
            self.name.setFocus()
            return
        if templates.find_by_name(name, self._folder) is not None and \
                QMessageBox.question(
                    self, tr("Save as Template"),
                    tr("There is already a template called «{name}». "
                       "Replace it?", name=name),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No) != QMessageBox.Yes:
            return
        super().accept()
