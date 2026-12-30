# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Toolbar icons, drawn programmatically with QPainter (Track: UI).

IngeTrazo has its **own** icons — the goal is not to copy any one program but to
be understood at a glance, so the learning curve is near zero. Each icon is the
plainest picture of what the tool does: the drawing tools *are* their shapes (a
line is a line, a rectangle a rectangle), Paint is a brush laying a band of
colour, Move/Pan are the familiar crossed-arrows / open-hand, Push/Pull is a
face with an extrude arrow, Orbit is a pair of curved arrows. Drawing them
ourselves keeps the set consistent, theme-aware (ink follows the palette), tiny,
and free of any third-party icon licence. No SVG files, no QtSvg, no assets.

``tool_icon(key)`` returns a :class:`QIcon` for a tool/nav key, or a null icon
for an unknown key (the action keeps its text label).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QApplication

# ---- stroke weight ------------------------------------------------------------
#: How thick the toolbar and menu icons' lines are, against the widths the
#: drawings below are written with: at 65 % a 3.0 line shows as about 1 px at
#: the toolbar's 24 px — fine lines, as in a technical program (the user's
#: choice, 0.6.1; at 100 % they read heavy, 1.5–2 px). The cursors keep the
#: full weight: they must read over any model in the 3D view.
ICON_STROKE = 0.65
#: Icons drawn at full weight all the same: the toolbar's «more tools»
#: chevron is 16 px on a 12 px button, and thinned it faded to a blank.
FULL_WEIGHT = frozenset({"overflow_h", "overflow_v"})
_stroke = 1.0           # in force while a drawing runs (see _weighted)


class _Pen(QPen):
    """A :class:`QPen` whose width is scaled by the stroke in force, so the
    drawings keep their widths as written and one factor thins them all."""

    def __init__(self, *args):
        if (len(args) >= 2 and isinstance(args[1], (int, float))
                and not isinstance(args[1], bool)):
            args = (args[0], args[1] * _stroke, *args[2:])
        super().__init__(*args)

    def setWidthF(self, width):
        super().setWidthF(width * _stroke)


class _weighted:
    """``with _weighted(f):`` — draw with the lines at ``f`` of their
    written width."""

    def __init__(self, factor: float) -> None:
        self.factor = factor

    def __enter__(self):
        global _stroke
        self._was, _stroke = _stroke, self.factor

    def __exit__(self, *_exc):
        global _stroke
        _stroke = self._was
        return False


def screen_dpr() -> float:
    """The screen's device pixel ratio (1.0 without an application): what a
    mark drawn at a fixed logical size must be multiplied by to be crisp."""
    app = QApplication.instance()
    if app is None:
        return 1.0
    # The window's ratio first: on a fractional screen (Wayland at 125 %)
    # the screen says 2.0 while the windows paint at 1.25, and a mark drawn
    # at 2.0 is scaled down by a non-whole factor -- blurred.
    # Native windows, not widgets: walking the top-level widgets met ones
    # being torn down and crashed.
    from PySide6.QtGui import QGuiApplication
    win = QGuiApplication.focusWindow()
    if win is None:
        # The list can still hold a window whose C++ side is already gone.
        from shiboken6 import isValid
        win = next((w for w in QGuiApplication.topLevelWindows()
                    if isValid(w) and w.isVisible()), None)
    if win is not None:
        return max(1.0, win.devicePixelRatio())
    return max(1.0, app.devicePixelRatio())


def mark_pixmap(width: int = 18, height: int | None = None) -> QPixmap:
    """A transparent pixmap of ``width`` x ``height`` logical px at the
    screen's pixel ratio, for the small marks drawn in logical coordinates
    (the rows' eye, padlock, swatches). A bare ``QPixmap(18, 18)`` is 18
    device pixels, which Qt stretches -- blurry -- on a scaled screen."""
    if height is None:
        height = width
    dpr = screen_dpr()
    pm = QPixmap(round(width * dpr), round(height * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    return pm


_PX = 48          # render size (QIcon scales down; big = crisp on HiDPI)
#: Largest icon a bar can show, in logical px (TOOLBAR_ICON_SIZES).
_LARGEST_ICON = 40
#: Margin of the toolbar and menu icons, in render pixels: each drawing is
#: written by hand in about the middle two thirds of the canvas, and
#: :func:`tool_icon` scales it up and centres it until its ink stops this
#: far from the nearest edge, so the icons fill their buttons and the bars
#: can stay narrow. The line weight is kept as it was: only the drawing grows.
_M = 1.0
#: Optical size, in render pixels: the side of the square every drawing is
#: matched to by area (:func:`_target_side`). Squares, circles and other
#: compact shapes stop there; long ones reach the _M margin with their long
#: side. One number for all, so the bars read as one even row.
_OPTICAL = 42.0
#: How much ink a typical drawing lays in its box (alpha over box area,
#: the median of the toolbar set): an outline. Solid shapes — the select
#: arrow, the filled house views, Text 3D — carry more and look bigger at
#: the same size, outline-only ones less; :func:`_ink_factor` shrinks or
#: grows each by a little so they weigh the same. Clamped, so no icon
#: strays far from the common size.
_INK_REF = 0.28
_INK_RANGE = (0.80, 1.05)


def _ink() -> QColor:
    """Icon ink colour — the theme's icon grey: a very light grey on the
    dark themes and a very dark one on the light, never pure white or
    black, so the icons read without glare (views/theme.py)."""
    if QApplication.instance() is not None:
        from views.theme import icon_ink
        return icon_ink()
    return QColor(40, 44, 52)


def _text_ink() -> QColor:
    """The palette's text colour: the cursors keep it, at full contrast
    over whatever the 3D view shows behind them."""
    app = QApplication.instance()
    if app is not None:
        c = app.palette().windowText().color()
        return QColor(c.red(), c.green(), c.blue())
    return QColor(40, 44, 52)


def _canvas(res: int = 1):
    """A blank icon canvas of _PX × ``res`` pixels, its painter scaled so
    the drawings keep writing in the 48-space."""
    pm = QPixmap(_PX * res, _PX * res)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    if res != 1:
        p.scale(res, res)
    ink = _ink()
    pen = _Pen(ink, 3.0)
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundStyle if hasattr(Qt, "RoundStyle") else Qt.RoundCap)
    p.setPen(pen)
    return pm, p, ink


def _accent() -> QColor:
    """Endpoint dots / handles: IngeTrazo orange unless Preferences ▸
    General ▸ Accent colour says otherwise (views.theme)."""
    from views.theme import accent_color
    return accent_color()


# ---- Per-tool drawings ---------------------------------------------------------
# Each takes (painter, ink) and draws into the _M.._PX-_M box.

def _dot(p, x, y, r=3.2, color=None):
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(color or _accent())
    p.drawEllipse(QPointF(x, y), r, r)
    p.restore()


def _select(p, ink):
    # Arrow cursor.
    path = QPainterPath()
    path.moveTo(16, 12)
    path.lineTo(16, 36)
    path.lineTo(23, 29)
    path.lineTo(28, 39)
    path.lineTo(32, 37)
    path.lineTo(27, 27)
    path.lineTo(36, 27)
    path.closeSubpath()
    p.setBrush(QBrush(ink))
    p.drawPath(path)


def _lasso(p, ink):
    # Lasso: an uneven loop drawn round what to take, dashed like the
    # outline on the screen, and a small arrow at the corner where the
    # drag began (the accent dot) — selecting, by drawing.
    path = QPainterPath()
    path.moveTo(15, 27)
    path.cubicTo(9, 19, 15, 9, 26, 9)
    path.cubicTo(37, 9, 42, 16, 39, 23)
    path.cubicTo(37, 29, 31, 28, 27, 31)
    path.cubicTo(23, 34, 18, 31, 15, 27)
    pen = QPen(p.pen())
    pen.setStyle(Qt.DashLine)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.restore()
    arrow = QPainterPath()
    arrow.moveTo(15, 27)
    arrow.lineTo(15, 41)
    arrow.lineTo(19, 37)
    arrow.lineTo(22, 43)
    arrow.lineTo(24.5, 42)
    arrow.lineTo(21.5, 36)
    arrow.lineTo(26, 36)
    arrow.closeSubpath()
    p.setBrush(QBrush(ink))
    p.drawPath(arrow)
    _dot(p, 15, 27)


def _line(p, ink):
    # A plain line with its two endpoints — the tool's own shape.
    p.drawLine(QPointF(12, 36), QPointF(36, 12))
    _dot(p, 12, 36)
    _dot(p, 36, 12)


def _freehand(p, ink):
    # Freehand: a cursive stroke with a loop in the middle, the start of the
    # stroke marked by the accent dot (where the drag began).
    path = QPainterPath()
    path.moveTo(9, 33)
    path.cubicTo(15, 33, 19, 16, 26, 17)
    path.cubicTo(33, 18, 30, 30, 24, 28)
    path.cubicTo(19, 26, 24, 14, 31, 16)
    path.cubicTo(36, 17, 37, 26, 40, 29)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _dot(p, 9, 33)


def _guide(p, ink, a, b, dashed: bool = True) -> None:
    """A thin construction line — the diagonal, radius or chord the tool
    is built on — in the ink at 55 %, dashed."""
    pen = _Pen(QColor(ink.red(), ink.green(), ink.blue(), 140), 1.8,
               Qt.DashLine if dashed else Qt.SolidLine)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(*a), QPointF(*b))
    p.restore()


# Drawing tools: the shape in ink, its DEFINING POINTS (the clicks) as accent
# dots and the construction line it is built on as a thin dashed guide
# (Marco, 2026-09-14).

def _rectangle(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(11, 14, 26, 20))
    _guide(p, ink, (11, 34), (37, 14))                 # the diagonal
    _dot(p, 11, 34, 2.9)
    _dot(p, 37, 14, 2.9)


def _rectangle_center(p, ink):
    # The same rectangle drawn the other way (issue #39): the first click
    # is the CENTRE, the second a corner — centre dot + half diagonal.
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(11, 14, 26, 20))
    _guide(p, ink, (24, 24), (37, 14))
    _dot(p, 24, 24, 2.9)
    _dot(p, 37, 14, 2.9)


def _rotated_rect(p, ink):
    # Rotated rectangle: the rectangle standing at an angle, its first corner
    # (the pivot) as the accent dot, and a curved accent arrow above its far
    # corner telling that it turns.
    P = (10.0, 38.0)
    ang = math.radians(28)
    L, W = 23.0, 13.0
    B = (P[0] + L * math.cos(ang), P[1] - L * math.sin(ang))
    C = (B[0] - W * math.sin(ang), B[1] - W * math.cos(ang))
    D = (P[0] - W * math.sin(ang), P[1] - W * math.cos(ang))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(*P), QPointF(*B), QPointF(*C), QPointF(*D)]))
    # the turning arrow: a quarter circle round the pivot, outside the shape
    cx, cy, r = P[0], P[1], 30.0
    p.save()
    p.setPen(_rpen(_accent(), 2.8))
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 12 * 16, 58 * 16)
    a = math.radians(70)
    tip = QPointF(cx + r * math.cos(a), cy - r * math.sin(a))
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    # arrowhead pointing along the turn (counter-clockwise, towards the left)
    tx, ty = -math.sin(a), -math.cos(a)          # tangent, screen y down
    nx, ny = -ty, tx
    p.drawPolygon(QPolygonF([
        QPointF(tip.x() + tx * 6.5, tip.y() + ty * 6.5),
        QPointF(tip.x() + nx * 4.5, tip.y() + ny * 4.5),
        QPointF(tip.x() - nx * 4.5, tip.y() - ny * 4.5)]))
    p.restore()
    _dot(p, P[0], P[1], 3.3)


def _circle(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(24, 24), 13, 13)
    _guide(p, ink, (24, 24), (37, 24))                 # the radius
    _dot(p, 24, 24, 2.9)
    _dot(p, 37, 24, 2.9)


def _polygon(p, ink):
    pts = []
    for i in range(6):
        a = math.radians(60 * i - 30)
        pts.append(QPointF(24 + 13 * math.cos(a), 24 + 13 * math.sin(a)))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF(pts))
    _guide(p, ink, (24, 24), (pts[0].x(), pts[0].y()))  # the radius
    _dot(p, 24, 24, 2.9)
    _dot(p, pts[0].x(), pts[0].y(), 2.9)


def _arc(p, ink):
    # Two-point arc: the ends, the chord and the bulge.
    path = QPainterPath()
    path.moveTo(11, 34)
    path.quadTo(24, 4, 37, 34)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _guide(p, ink, (11, 34), (37, 34))                 # the chord
    _guide(p, ink, (24, 34), (24, 19))                 # the bulge
    _dot(p, 11, 34, 2.9)
    _dot(p, 37, 34, 2.9)
    _dot(p, 24, 19, 2.4)


def _arc3(p, ink):
    # Three-point arc: the three points, nothing else to construct.
    path = QPainterPath()
    path.moveTo(11, 34)
    path.quadTo(24, 4, 37, 34)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _dot(p, 11, 34, 2.9)
    _dot(p, 37, 34, 2.9)
    _dot(p, 24, 19, 2.9)


def _pie(p, ink):
    # Pie: a closed wedge — the arc and its two radii — with the slice
    # itself filled in the accent, so it reads as a shape and not a stroke.
    rect = QRectF(9, 11, 30, 30)
    wedge = QPainterPath()
    wedge.moveTo(24, 26)
    wedge.arcTo(rect, 20, 110)
    wedge.closeSubpath()
    acc = _accent()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 110))
    p.drawPath(wedge)
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.drawPath(wedge)
    _dot(p, 24, 26, 2.9)


def _rotate(p, ink):
    # Two curved arrows chasing each other around a pivot — the universal
    # "rotate" symbol. The small centre dot is the pivot the geometry turns about.
    p.setBrush(Qt.NoBrush)
    cx, cy, r = 24, 24, 11.0
    rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
    p.drawArc(rect, 158 * 16, -138 * 16)      # top arrow: over the top to the right
    p.drawArc(rect, 338 * 16, -138 * 16)      # bottom arrow: under to the left

    def _head(a_deg):
        a = math.radians(a_deg)
        px, py = cx + r * math.cos(a), cy - r * math.sin(a)
        # Clockwise tangent at the arc's end; barbs point back along it.
        bx, by = -math.sin(a), -math.cos(a)
        for rot in (math.radians(32), math.radians(-32)):
            dx = bx * math.cos(rot) - by * math.sin(rot)
            dy = bx * math.sin(rot) + by * math.cos(rot)
            p.drawLine(QPointF(px, py), QPointF(px + 6.5 * dx, py + 6.5 * dy))

    _head(20)      # end of the top arrow (right, pointing down)
    _head(200)     # end of the bottom arrow (left, pointing up)
    _dot(p, cx, cy, 2.4)


def _center_arc(p, ink):
    # Compass arc: centre, the two radius arms as guides, the swept arc.
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(10, 10, 28, 28), 0, 105 * 16)
    ex = 24 + 14 * math.cos(math.radians(105))
    ey = 24 - 14 * math.sin(math.radians(105))
    _guide(p, ink, (24, 24), (38, 24))
    _guide(p, ink, (24, 24), (ex, ey))
    _dot(p, 24, 24, 2.9)
    _dot(p, 38, 24, 2.9)
    _dot(p, ex, ey, 2.9)


def _flip(p, ink):
    # Flip/mirror: two triangles reflected across a dashed axis.
    p.setBrush(Qt.NoBrush)
    dash = _Pen(ink, 2.0, Qt.DashLine)
    p.save()
    p.setPen(dash)
    p.drawLine(QPointF(24, 8), QPointF(24, 40))
    p.restore()
    p.setBrush(QBrush(ink))
    p.drawPolygon(QPolygonF([QPointF(20, 14), QPointF(20, 34),
                             QPointF(10, 30)]))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(28, 14), QPointF(28, 34),
                             QPointF(38, 30)]))


def _scale(p, ink):
    # A small square growing to a large one along a diagonal arrow.
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(11, 27, 10, 10))
    p.drawRect(QRectF(17, 11, 20, 20))
    p.drawLine(QPointF(14, 34), QPointF(33, 15))
    p.drawLine(QPointF(33, 15), QPointF(27, 15))
    p.drawLine(QPointF(33, 15), QPointF(33, 21))



def _followme(p, ink):
    # A small profile square swept along a curved path.
    p.setBrush(Qt.NoBrush)
    path = QPainterPath()
    path.moveTo(12, 36)
    path.quadTo(14, 16, 36, 14)
    p.drawPath(path)
    p.save()
    p.translate(12, 36)
    p.rotate(-75)
    p.drawRect(QRectF(-4.5, -4.5, 9, 9))
    p.restore()
    _dot(p, 36, 14)



# ---- Sections: a square, the plane as a dashed accent line, the cut edge ----
# Marco's pick (2026-09-14, the minimal family): the tool shows the plane
# through a box with the arrow of the side that goes away; "planes" is the
# bare frame with its corner brackets; "cuts" keeps the half that stays
# with the cut edge thick in the accent; "fill" paints that cut face.

def _solid_arrow(p, color, x0, y0, x1, y1, w=2.8, head=6.0):
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    bx, by = x1 - ux * head, y1 - uy * head
    pen = _Pen(color, w)
    pen.setCapStyle(Qt.FlatCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(x0, y0), QPointF(bx + ux, by + uy))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(color))
    hw = head * 0.7
    p.drawPolygon(QPolygonF([QPointF(x1, y1),
                             QPointF(bx - uy * hw, by + ux * hw),
                             QPointF(bx + uy * hw, by - ux * hw)]))
    p.restore()


_SECTION_FRAME = [QPointF(9, 30), QPointF(26, 39), QPointF(39, 21), QPointF(22, 12)]


def _section(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(9, 13, 30, 22))
    pen = _Pen(_accent(), 3.0, Qt.DashLine)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(24, 6), QPointF(24, 42))            # the plane
    p.restore()
    _solid_arrow(p, _accent(), 28, 9, 38, 9)                # the side cut away


def _section_box(p, ink):
    # What the box keeps: a block, inside a dashed box in the accent.
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 150))
    p.drawRect(QRectF(15, 24, 12, 10))
    p.restore()
    pen = QPen(_accent(), 2.4, Qt.DashLine)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    front = QRectF(8, 18, 22, 22)
    p.drawRect(front)
    p.drawRect(front.translated(9, -9))
    for x, y in ((8, 18), (30, 18), (30, 40), (8, 40)):
        p.drawLine(QPointF(x, y), QPointF(x + 9, y - 9))
    p.restore()


def _section_box_cut(p, ink):
    # The box's cut as a switch: a solid block sliced by the box's corner.
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 170))
    p.drawRect(QRectF(9, 19, 20, 20))
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([QPointF(29, 19), QPointF(39, 9),
                             QPointF(39, 29), QPointF(29, 39)]))
    p.restore()
    pen = QPen(ink, 2.4)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(9, 19), QPointF(19, 9))
    p.drawLine(QPointF(19, 9), QPointF(39, 9))
    p.restore()


def _section_box_frame(p, ink):
    # The box's frame as a switch: the frame itself solid, in the ink (it
    # follows the icon line colour), with the grip of its front face as the
    # one accent dot — apart from the Section Box tool, all in the accent.
    pen = _Pen(ink, 2.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    front = QRectF(8, 18, 22, 22)
    back = front.translated(10, -10)
    p.drawLine(back.topLeft(), back.topRight())
    p.drawLine(back.topRight(), back.bottomRight())
    p.drawLine(back.bottomRight(), front.bottomRight())
    for x, y in ((8, 18), (30, 18)):
        p.drawLine(QPointF(x, y), QPointF(x + 10, y - 10))
    p.drawRect(front)
    p.restore()
    p.save()
    p.setPen(_Pen(QColor(255, 255, 255), 1.4))
    p.setBrush(_accent())
    p.drawEllipse(QPointF(19, 29), 3.6, 3.6)
    p.restore()


def _section_boxes_all(p, ink):
    # Every box at a glance: two in grey behind, the one that cuts in the
    # accent in front.
    def _box(x, y, s, pen):
        p.save()
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        front = QRectF(x, y, s, s)
        d = s * 0.4
        p.drawRect(front)
        p.drawLine(QPointF(x, y), QPointF(x + d, y - d))
        p.drawLine(QPointF(x + s, y), QPointF(x + s + d, y - d))
        p.drawLine(QPointF(x + s, y + s), QPointF(x + s + d, y + s - d))
        p.drawLine(QPointF(x + d, y - d), QPointF(x + s + d, y - d))
        p.drawLine(QPointF(x + s + d, y - d), QPointF(x + s + d, y + s - d))
        p.restore()

    grey = _Pen(QColor(ink.red(), ink.green(), ink.blue(), 170), 2.2,
                Qt.DashLine)
    _box(21, 11, 17, grey)
    accent = _Pen(_accent(), 2.6)
    accent.setJoinStyle(Qt.RoundJoin)
    _box(6, 23, 17, accent)


def _section_planes(p, ink):
    quad = QPolygonF(_SECTION_FRAME)
    dash = _Pen(QColor(ink.red(), ink.green(), ink.blue(), 110), 1.8,
                Qt.DashLine)
    p.save()
    p.setPen(dash)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(quad)
    p.restore()
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    pts = _SECTION_FRAME
    for i, c in enumerate(pts):                            # corner brackets
        for j in (1, -1):
            n = pts[(i + j) % 4]
            dx, dy = n.x() - c.x(), n.y() - c.y()
            L = math.hypot(dx, dy) or 1.0
            p.drawLine(c, QPointF(c.x() + dx * 7.0 / L, c.y() + dy * 7.0 / L))
    p.restore()


def _section_cuts(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(24, 13), QPointF(39, 13))
    p.drawLine(QPointF(39, 13), QPointF(39, 35))
    p.drawLine(QPointF(39, 35), QPointF(24, 35))
    pen = _Pen(_accent(), 4.0)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(24, 13), QPointF(24, 35))            # the cut edge
    p.restore()


def _section_fill(p, ink):
    _section_cuts(p, ink)
    acc = _accent()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 150))
    p.drawRect(QRectF(24, 13, 15, 22))                     # the cut face
    p.restore()


def _protractor(p, ink):
    # A half-circle protractor with tick marks and an angled guide arm.
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(10, 10, 28, 28), 0, 180 * 16)
    p.drawLine(QPointF(10, 24), QPointF(38, 24))       # the base
    import math as _m
    for adeg in (30, 60, 90, 120, 150):
        a = _m.radians(adeg)
        x1, y1 = 24 + 11 * _m.cos(a), 24 - 11 * _m.sin(a)
        x2, y2 = 24 + 14 * _m.cos(a), 24 - 14 * _m.sin(a)
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    pen = p.pen()
    pen.setStyle(Qt.DashLine)
    p.setPen(pen)
    p.drawLine(QPointF(24, 24), QPointF(40, 11))       # the angled guide
    pen.setStyle(Qt.SolidLine)
    p.setPen(pen)
    _dot(p, 24, 24)


def _pushpull(p, ink):
    """Push/Pull in the program's line style: a flat SLAB seen from above
    — top face tinted with the accent, a 5 px edge band — and a solid
    arrow (thick shaft, filled head) rising off its centre. Marco chose it
    among cubes, ghosts and thinner slabs (2026-09-14: «me encanta la
    losa, solo la flecha no tan larga»)."""
    cx, y_top, half_w, half_h, thick = 24.0, 33.0, 15.0, 7.0, 5.0
    top = QPolygonF([QPointF(cx - half_w, y_top), QPointF(cx, y_top - half_h),
                     QPointF(cx + half_w, y_top), QPointF(cx, y_top + half_h)])
    acc = _accent()
    p.setBrush(Qt.NoBrush)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 130))
    p.drawPolygon(top)
    p.restore()
    p.drawPolygon(top)
    for x, y in ((cx - half_w, y_top), (cx, y_top + half_h), (cx + half_w, y_top)):
        p.drawLine(QPointF(x, y), QPointF(x, y + thick))
    p.drawLine(QPointF(cx - half_w, y_top + thick), QPointF(cx, y_top + half_h + thick))
    p.drawLine(QPointF(cx, y_top + half_h + thick), QPointF(cx + half_w, y_top + thick))
    # The arrow: shorter than the first draft, its head still clear of the slab.
    shaft = _Pen(ink, 5.0)
    shaft.setCapStyle(Qt.FlatCap)
    p.save()
    p.setPen(shaft)
    p.drawLine(QPointF(cx, 32.0), QPointF(cx, 21.0))
    p.restore()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawPolygon(QPolygonF([QPointF(cx, 11.0), QPointF(cx - 8.5, 22.0),
                             QPointF(cx + 8.5, 22.0)]))
    p.restore()


def _bridge(p, ink):
    """Bridge: two loose faces and, in the accent, the sides that join
    them corner to corner."""
    a = [QPointF(6, 25), QPointF(16, 21), QPointF(16, 38), QPointF(6, 42)]
    b = [QPointF(32, 10), QPointF(42, 6), QPointF(42, 23), QPointF(32, 27)]
    p.save()
    p.setPen(_Pen(_accent(), 2.2))
    for pa, pb in zip(a, b):
        p.drawLine(pa, pb)
    p.restore()
    pen = p.pen()
    pen.setWidthF(2.4 * _stroke)
    p.setPen(pen)
    p.setBrush(QBrush(QColor(ink.red(), ink.green(), ink.blue(), 50)))
    p.drawPolygon(QPolygonF(a))
    p.drawPolygon(QPolygonF(b))


def _make_faces(p, ink):
    """Make Faces: the edges of a loop, their corners in the accent, and
    the face they close filled in between; a small + for the new face.
    The loop fills the box and the + sits in its free corner, so the
    face reads as large as the shapes of its neighbours (a flat rhombus
    with the + out in the corner came out the smallest of its bar)."""
    pts = [QPointF(4, 21), QPointF(26, 10), QPointF(37, 32), QPointF(15, 43)]
    acc = _accent()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 130))
    p.drawPolygon(QPolygonF(pts))
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF(pts))
    p.save()
    p.setPen(QPen(ink, 1.4))
    p.setBrush(QBrush(acc))
    for q in pts:
        p.drawEllipse(q, 3.2, 3.2)
    p.restore()
    p.save()
    plus = QPen(ink, 3.0)
    plus.setCapStyle(Qt.RoundCap)
    p.setPen(plus)
    p.drawLine(QPointF(37, 8), QPointF(45, 8))
    p.drawLine(QPointF(41, 4), QPointF(41, 12))
    p.restore()


def _make_faces_extrude(p, ink):
    """Make Faces and Extrude: Make Faces' loop with its corners in the
    accent, at the bottom, and the solid it rises into: the same outline
    lifted, joined by its upright edges, and an arrow going up out of
    its lid. The block takes the whole box (it was a small cube beside
    a tall arrow, the smallest of its bar)."""
    lift = 18.0
    base = [QPointF(4, 35), QPointF(22, 27), QPointF(40, 35), QPointF(22, 43)]
    top = [QPointF(q.x(), q.y() - lift) for q in base]
    acc = _accent()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 130))
    p.drawPolygon(QPolygonF(base))
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF(base))
    p.drawPolygon(QPolygonF(top))
    for a, b in zip(base, top):
        if a.y() > 30:                       # the hidden back edge stays off
            p.drawLine(a, b)
    p.save()
    p.setPen(QPen(ink, 1.4))
    p.setBrush(QBrush(acc))
    for q in base:
        p.drawEllipse(q, 3.0, 3.0)
    p.restore()
    p.save()
    arrow = QPen(ink, 3.0)
    arrow.setCapStyle(Qt.RoundCap)
    arrow.setJoinStyle(Qt.RoundJoin)
    p.setPen(arrow)
    p.drawLine(QPointF(22, 17), QPointF(22, 3))
    p.drawPolyline(QPolygonF([QPointF(17, 8), QPointF(22, 3),
                              QPointF(27, 8)]))
    p.restore()


def _offset(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(10, 12, 28, 24))
    p.drawRect(QRectF(16, 18, 16, 12))


def _fillet(p, ink):
    """Fillet: a square corner and the rounded one that replaces it — the
    sharp corner ghosted, the arc in the accent."""
    p.setBrush(Qt.NoBrush)
    ghost = _Pen(ink, 1.6, Qt.DashLine)
    p.save()
    p.setPen(ghost)
    p.drawLine(QPointF(12, 24), QPointF(12, 12))
    p.drawLine(QPointF(12, 12), QPointF(24, 12))
    p.restore()
    path = QPainterPath()
    path.moveTo(12, 38)
    path.lineTo(12, 24)
    path.quadTo(12, 12, 24, 12)
    path.lineTo(38, 12)
    p.drawPath(path)
    p.save()
    p.setPen(_Pen(_accent(), 3.0))
    arc = QPainterPath()
    arc.moveTo(12, 24)
    arc.quadTo(12, 12, 24, 12)
    p.drawPath(arc)
    p.restore()


def _move(p, ink):
    p.drawLine(QPointF(24, 10), QPointF(24, 38))
    p.drawLine(QPointF(10, 24), QPointF(38, 24))
    for (x, y, dx1, dy1, dx2, dy2) in (
        (24, 10, -4, 5, 4, 5), (24, 38, -4, -5, 4, -5),
        (10, 24, 5, -4, 5, 4), (38, 24, -5, -4, -5, 4)):
        p.drawLine(QPointF(x, y), QPointF(x + dx1, y + dy1))
        p.drawLine(QPointF(x, y), QPointF(x + dx2, y + dy2))


def _eyedropper(p, ink):
    """The Paint tool while Alt is held: the bucket becomes an eyedropper,
    which is how you know the next click SAMPLES instead of paints. Drawn
    like Inkscape's dropper (Marco, 2026-09-14): a slanted
    outlined tube from the tip at the hotspot up to a collar, a solid
    rubber bulb top-right, a drop of the sampled colour at the tip."""
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.translate(24.0, 24.0)             # 85 %: it read too big beside the
    p.scale(0.85, 0.85)                 # other tools (Marco, 2026-09-14)
    p.translate(-24.0, -24.0)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    # Tube: two parallel edges, converging at the tip.
    p.drawLine(QPointF(26.5, 17.0), QPointF(11.0, 32.5))
    p.drawLine(QPointF(31.0, 21.5), QPointF(15.5, 37.0))
    p.drawLine(QPointF(11.0, 32.5), QPointF(8.0, 40.0))
    p.drawLine(QPointF(15.5, 37.0), QPointF(8.0, 40.0))
    # Collar across the tube.
    p.drawLine(QPointF(23.5, 14.5), QPointF(33.5, 24.5))
    # Bulb up-right of the collar, with a glint so it reads as rubber.
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawRoundedRect(QRectF(26.5, 5.0, 16.0, 16.0), 6.5, 6.5)
    p.restore()
    p.drawLine(QPointF(29.5, 12.0), QPointF(35.5, 18.0))
    # The drop leaving the tip: what the tool picks up.
    _dot(p, 5.5, 43.5, 2.6)
    p.restore()


def _paint(p, ink):
    # IngeTrazo's Paint tool (apply a colour/material to a face), replicating
    # Inkscape's symbolic "color-fill": a tilted square bucket (a diamond) half
    # full of paint, a handle stub at the top-right, a spout at the lower-left,
    # and a fat drop falling from it. Coordinates ported from the 16 px SVG
    # (scaled ×2.5 onto the 48 px canvas).
    s, ox, oy = 2.5, 1.0, 0.0

    def P(u, v):
        return QPointF(u * s + ox, v * s + oy)

    top, right, bottom, left = P(10.29, 2.4), P(14.89, 7), P(10.29, 11.6), P(5.69, 7)
    # Paint inside the bucket (the lower half of the diamond).
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([left, right, bottom]))
    # Diamond frame (the tilted can).
    frame = _Pen(ink, 3.4)
    frame.setJoinStyle(Qt.RoundJoin)
    p.setPen(frame)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([top, right, bottom, left]))
    # Handle stub at the top-right.
    handle = _Pen(ink, 4.0)
    handle.setCapStyle(Qt.RoundCap)
    p.setPen(handle)
    p.drawLine(P(10.9, 2.5), P(12.3, 1.3))
    # Spout at the lower-left (a small ink notch toward the drop).
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawPolygon(QPolygonF([P(5.88, 5.74), P(4.0, 7.4), P(7.0, 9.0)]))
    # Falling paint drop (accent).
    p.setBrush(_accent())
    drop = QPainterPath()
    drop.moveTo(P(3.5, 9.0))
    drop.quadTo(P(6.0, 11.6), P(6.0, 13.4))
    drop.quadTo(P(6.0, 16.0), P(3.5, 16.0))
    drop.quadTo(P(1.0, 16.0), P(1.0, 13.4))
    drop.quadTo(P(1.0, 11.6), P(3.5, 9.0))
    p.drawPath(drop)


def _dim_tick(p, ink, x: float, y: float, s: float = 3.5) -> None:
    """A dimension line's end: a solid round terminator (a dot), which
    reads at any size and needs no direction."""
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawEllipse(QPointF(x, y), s * 0.8, s * 0.8)
    p.restore()


def _dimension(p, ink):
    # A dimension as it is drawn: the measured edge with its two points in
    # the accent (the clicks), extension lines up to the dimension line,
    # round terminators and a plain «3» as the value («1.20» read as noise
    # at toolbar size).
    A, B = (10.0, 39.0), (38.0, 39.0)
    p.drawLine(QPointF(*A), QPointF(*B))                     # the measured edge
    _guide(p, ink, (A[0], 37.0), (A[0], 17.0))               # extension lines
    _guide(p, ink, (B[0], 37.0), (B[0], 17.0))
    p.drawLine(QPointF(A[0], 21.0), QPointF(B[0], 21.0))     # dimension line
    _dim_tick(p, ink, A[0], 21.0)
    _dim_tick(p, ink, B[0], 21.0)
    f = p.font()
    f.setPixelSize(13)
    f.setBold(True)
    p.save()
    p.setFont(f)
    p.setPen(ink)
    p.drawText(QRectF(14.0, 5.0, 20.0, 14.0), Qt.AlignCenter, "3")
    p.restore()
    _dot(p, A[0], A[1], 2.9)
    _dot(p, B[0], B[1], 2.9)


def _dimension_style(p, ink):
    # The Dimension-style panel: a dimension with a brush over it (the
    # look of the cotas), so it no longer reads as the Dimension tool
    # (Marco's pick, 2026-09-14).
    p.drawLine(QPointF(9, 36), QPointF(39, 36))
    p.drawLine(QPointF(9, 30), QPointF(9, 42))
    p.drawLine(QPointF(39, 30), QPointF(39, 42))
    p.save()
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(40, 8), QPointF(28, 20))            # handle
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_accent()))
    p.drawPolygon(QPolygonF([QPointF(29, 18), QPointF(31, 22),
                             QPointF(25, 26), QPointF(22, 23)]))   # bristles
    p.restore()


def _dimension_chain(p, ink):
    # Two dimension segments sharing one line, the total stacked above —
    # with the slash ticks and the measured points, to match Dimension.
    p.drawLine(QPointF(8, 32), QPointF(40, 32))
    for x in (8, 24, 40):
        p.drawLine(QPointF(x, 27), QPointF(x, 37))
        _dim_tick(p, ink, x, 32, 3.0)
    p.drawLine(QPointF(8, 18), QPointF(40, 18))
    p.drawLine(QPointF(8, 14), QPointF(8, 22))
    p.drawLine(QPointF(40, 14), QPointF(40, 22))
    _dim_tick(p, ink, 8, 18, 3.0)
    _dim_tick(p, ink, 40, 18, 3.0)
    for x in (8, 24, 40):
        _dot(p, x, 37, 2.6)


def _dimension_radius(p, ink):
    """Radius dimension, in IngeCAD's key for its DIM icons (Marco's pick,
    2026-09-19): the SUBJECT in the accent, heavier — the circle — and the
    DIMENSION over it in ink, a leader out of the centre with its arrow on
    the arc. No letter: at 24 px an «R» was noise."""
    import math as _m
    cx, cy, R = 21.0, 26.0, 14.0
    p.save()
    p.setPen(_Pen(_accent(), 3.2))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(cx, cy), R, R)
    p.restore()
    a = _m.radians(-40.0)
    ex, ey = cx + R * _m.cos(a), cy + R * _m.sin(a)
    _solid_arrow(p, ink, cx, cy, ex, ey, w=2.2, head=6.5)
    _dot(p, cx, cy, 2.6, ink)                       # the centre it measures from


def _dimension_diameter(p, ink):
    """Its twin: the line crosses the centre and has an arrow at each end."""
    import math as _m
    cx, cy, R = 24.0, 24.0, 14.0
    p.save()
    p.setPen(_Pen(_accent(), 3.2))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(cx, cy), R, R)
    p.restore()
    a = _m.radians(-40.0)
    dx, dy = R * _m.cos(a), R * _m.sin(a)
    _solid_arrow(p, ink, cx, cy, cx + dx, cy + dy, w=2.2, head=6.5)
    _solid_arrow(p, ink, cx, cy, cx - dx, cy - dy, w=2.2, head=6.5)


def _dimension_angular(p, ink):
    """Angular dimension, same key: the two LEGS in the accent, and the
    dimension arc between them in ink with an arrow at each end. It used
    to borrow the Protractor's icon, which is a different tool."""
    import math as _m
    vx, vy = 11.0, 35.0
    a0, a1 = _m.radians(0.0), _m.radians(-58.0)      # the two legs, page y down
    L = 28.0
    p.save()
    p.setPen(_Pen(_accent(), 3.2))
    for a in (a0, a1):
        p.drawLine(QPointF(vx, vy),
                   QPointF(vx + L * _m.cos(a), vy + L * _m.sin(a)))
    p.restore()
    R = 17.0
    rect = QRectF(vx - R, vy - R, 2 * R, 2 * R)
    p.save()
    p.setPen(_Pen(ink, 2.0))
    p.setBrush(Qt.NoBrush)
    p.drawArc(rect, 0, 58 * 16)                      # QPainter angles: y up
    p.restore()
    for a, side in ((a0, 1.0), (a1, -1.0)):
        ax, ay = vx + R * _m.cos(a), vy + R * _m.sin(a)
        t = a - side * _m.radians(90.0)              # along the arc
        _solid_arrow(p, ink, ax - 7.0 * _m.cos(t), ay - 7.0 * _m.sin(t),
                     ax, ay, w=1.8, head=5.5)


def _dimension_baseline(p, ink):
    """Baseline dimensions: three lines that all start at the SAME left
    edge and stack upward, each one longer than the last — AutoCAD's
    DIMBASELINE. Its twin, Chain, puts them end to end on one line."""
    x0 = 9.0
    _guide(p, ink, (x0, 40.0), (x0, 8.0))                 # the base extension
    for i, (x1, y) in enumerate(((22.0, 34.0), (31.0, 25.0), (40.0, 16.0))):
        _guide(p, ink, (x1, 40.0), (x1, y - 3.0))
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        _dim_tick(p, ink, x0, y, 3.0)
        _dim_tick(p, ink, x1, y, 3.0)
    _dot(p, x0, 40.0, 2.6)                                # the base point
    for x in (22.0, 31.0, 40.0):
        _dot(p, x, 40.0, 2.2)


def _geopath(p, ink):
    pen = p.pen()
    pen.setStyle(Qt.DashLine)
    p.setPen(pen)
    p.drawPolyline(QPolygonF([QPointF(11, 34), QPointF(20, 16),
                              QPointF(30, 30), QPointF(38, 14)]))
    pen.setStyle(Qt.SolidLine)
    p.setPen(pen)
    for x, y in ((11, 34), (20, 16), (30, 30), (38, 14)):
        _dot(p, x, y, 2.8)


def _undo(p, ink):
    # A bold curved arrow turning back to the left (Marco's pick, 23-09):
    # the head at the upper left, the body sweeping round and down to a
    # tapered tail. Ink outline and a soft accent fill, like the solid tools;
    # drawn at 80 % so it keeps the proportion of its neighbours.
    path = QPainterPath(QPointF(4, 17))          # the tip
    path.lineTo(QPointF(21, 4))                  # head, upper corner
    path.lineTo(QPointF(20, 11))                 # where the body leaves the head
    path.cubicTo(QPointF(37, 10), QPointF(47, 24), QPointF(33, 44))
    path.cubicTo(QPointF(32, 45.5), QPointF(29.5, 45), QPointF(30, 43))
    path.cubicTo(QPointF(36, 31), QPointF(31, 23), QPointF(19, 24))
    path.lineTo(QPointF(18, 31))                 # head, lower corner
    path.closeSubpath()
    p.save()
    p.translate(_PX / 2, _PX / 2)
    p.scale(0.8, 0.8)
    p.translate(-_PX / 2 - 1.5, -_PX / 2)
    pen = _Pen(ink, 2.6 / 0.8)
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    acc = _accent()
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 150))
    p.drawPath(path)
    p.restore()


def _redo(p, ink):
    # Undo seen in a mirror.
    p.save()
    p.translate(_PX, 0)
    p.scale(-1, 1)
    _undo(p, ink)
    p.restore()


def _orbit(p, ink):
    # A sphere with an arrow orbiting around it — Orbit (spin the view around
    # the model). The orbit ring passes behind the sphere at the top and in
    # front along the bottom, so it reads as a true orbit, not a flat rotation.
    cx, cy = 24.0, 25.0
    rx, ry = 15.0, 7.6
    rect = QRectF(cx - rx, cy - ry, 2 * rx, 2 * ry)
    ring = _Pen(ink, 3.0)
    ring.setJoinStyle(Qt.RoundJoin)
    ring.setCapStyle(Qt.RoundCap)
    # Far side of the ring (top) — drawn first so the sphere hides its middle.
    p.setPen(ring)
    p.setBrush(Qt.NoBrush)
    p.drawArc(rect, 150 * 16, -132 * 16)
    # The sphere (accent colour, so it pops as the thing being orbited).
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawEllipse(QPointF(cx, 19.5), 7.6, 7.6)
    # Near side of the ring (bottom, in front) with an arrowhead.
    p.setPen(ring)
    p.setBrush(Qt.NoBrush)
    start_a, end_a = 214, 338
    p.drawArc(rect, start_a * 16, (end_a - start_a) * 16)   # through the bottom
    a = math.radians(end_a)
    px, py = cx + rx * math.cos(a), cy - ry * math.sin(a)
    tx, ty = -rx * math.sin(a), -ry * math.cos(a)           # tangent (direction)
    tl = math.hypot(tx, ty)
    tx, ty = tx / tl, ty / tl
    for rot in (math.radians(38), math.radians(-38)):
        dx = -tx * math.cos(rot) + ty * math.sin(rot)
        dy = -tx * math.sin(rot) - ty * math.cos(rot)
        p.drawLine(QPointF(px, py), QPointF(px + 7.0 * dx, py + 7.0 * dy))


def _pan(p, ink):
    # Pan as a drag gesture, drawn in LINE like the reference Marco sent
    # (2026-09-14): an outlined pointing hand — index up with a rounded
    # tip, three folded fingers as bumps, the thumb tucked at the left, a
    # tapered wrist — a touch arc over the fingertip and a horizontal
    # double arrow at that level.
    from PySide6.QtGui import QPainterPath
    P = QPainterPath()
    P.moveTo(17.5, 33.0)
    P.lineTo(17.5, 14.5)                          # index, left edge
    P.cubicTo(17.5, 9.5, 24.5, 9.5, 24.5, 14.5)   # rounded tip
    P.lineTo(24.5, 26.0)
    P.cubicTo(25.0, 22.5, 30.5, 22.5, 31.0, 26.0)  # folded fingers
    P.cubicTo(31.5, 23.5, 36.5, 23.5, 37.0, 27.0)
    P.cubicTo(37.5, 25.0, 42.0, 25.5, 42.0, 29.0)
    P.lineTo(42.0, 34.0)
    P.cubicTo(42.0, 41.0, 37.0, 45.0, 31.0, 45.0)  # into the wrist
    P.lineTo(23.0, 45.0)
    P.cubicTo(17.0, 45.0, 13.0, 41.0, 12.0, 37.0)
    P.cubicTo(11.0, 34.0, 8.0, 32.5, 8.5, 29.0)    # thumb
    P.cubicTo(9.0, 26.5, 12.5, 26.0, 14.5, 28.0)
    P.cubicTo(15.5, 29.5, 16.5, 31.5, 17.5, 33.0)
    P.closeSubpath()
    pen = _Pen(ink, 2.8)
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.translate(24.0, 25.0)             # 88 %: a touch smaller than the
    p.scale(0.88, 0.88)                 # other tools (Marco, 2026-09-14)
    p.translate(-24.0, -25.0)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(P)
    # The gesture — touch arc and double arrow — in the accent (Marco: «la C»).
    r = 7.0
    p.setPen(_Pen(_accent(), 2.4, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(QRectF(21.0 - r, 13.5 - r, 2 * r, 2 * r), 20 * 16, 140 * 16)
    pen = _Pen(_accent(), 2.5)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    y = 13.5
    p.drawLine(QPointF(3.5, y), QPointF(11.5, y))
    p.drawLine(QPointF(3.5, y), QPointF(7.0, y - 3.5))
    p.drawLine(QPointF(3.5, y), QPointF(7.0, y + 3.5))
    p.drawLine(QPointF(30.5, y), QPointF(38.5, y))
    p.drawLine(QPointF(38.5, y), QPointF(35.0, y - 3.5))
    p.drawLine(QPointF(38.5, y), QPointF(35.0, y + 3.5))
    p.restore()


def _eraser(p, ink):
    # Eraser: a rubber block tilted as it is held, its working end in the
    # accent, and a few crumbs it has rubbed off.
    w, h, tip = 30.0, 15.0, 0.38
    p.save()
    p.translate(26, 21)
    p.rotate(-40)
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawRoundedRect(QRectF(-w / 2, -h / 2, w * tip, h), 3, 3)
    p.drawRect(QRectF(-w / 2 + 3, -h / 2, w * tip - 3, h))
    p.setPen(_rpen(ink, 2.8))
    p.setBrush(Qt.NoBrush)
    body = QPainterPath()
    body.addRoundedRect(QRectF(-w / 2, -h / 2, w, h), 3, 3)
    p.drawPath(body)
    p.drawLine(QPointF(-w / 2 + w * tip, -h / 2),
               QPointF(-w / 2 + w * tip, h / 2))
    p.restore()
    crumbs = QColor(ink.red(), ink.green(), ink.blue(), 170)
    for x, y in ((9, 40), (15, 42), (12, 36)):
        _dot(p, x, y, 1.6, crumbs)


def _tape(p, ink):
    # A tape-measure body (right) with the tape pulled out to the left and
    # a hook — mirrored at Marco's request (2026-09-14: «el circulito al
    # lado derecho»).
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(30, 20), 8.5, 8.5)
    p.drawEllipse(QPointF(30, 20), 2.6, 2.6)
    p.drawLine(QPointF(30, 28.5), QPointF(10, 28.5))   # the tape
    p.drawLine(QPointF(10, 25.5), QPointF(10, 31.5))   # end hook
    for x in (24, 19, 14):                              # tick marks
        p.drawLine(QPointF(x, 28.5), QPointF(x, 25.8))


def _magnifier(p, ink, cx, cy, r, handle=True):
    """A magnifying glass: a lens circle centred at ``(cx, cy)`` with an
    optional handle to the lower-right. Shared by the zoom icons."""
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(cx, cy), r, r)
    if handle:
        d = r / math.sqrt(2)
        grip = _Pen(ink, 4.0)
        grip.setCapStyle(Qt.RoundCap)
        p.save()
        p.setPen(grip)
        p.drawLine(QPointF(cx + d, cy + d), QPointF(cx + d + 8, cy + d + 8))
        p.restore()


def _zoom(p, ink):
    # A plain magnifying glass — the Zoom tool (drag up/down to zoom in/out).
    _magnifier(p, ink, 21, 21, 9)


def _zoom_window(p, ink):
    # A magnifier inside a rectangle — Zoom Window (drag a box to zoom to it).
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(9, 11, 30, 26))            # the window rectangle
    _magnifier(p, ink, 21, 22, 6.5)              # magnifier inside it


def _four_views(p, ink):
    # Views at once: four panes of a window, the one where the model is
    # seen in perspective filled with the accent.
    p.save()
    p.setPen(_rpen(ink, 3.0))
    a, gap, side = 8.0, 4.0, 14.0
    for row in range(2):
        for col in range(2):
            r = QRectF(a + col * (side + gap), a + row * (side + gap), side, side)
            if (row, col) == (0, 1):
                c = QColor(_accent())
                c.setAlpha(150)
                p.setBrush(c)
            else:
                p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 2.0, 2.0)
    p.restore()


def _grid(p, ink):
    """The status bar's grid switch (#780): three lines each way on the
    ground, seen from above, with no frame around them (the four views are
    panes), and the crossing a point snaps to as the accent dot."""
    p.save()
    p.setBrush(Qt.NoBrush)
    p.setPen(_rpen(ink, 2.4))
    for v in (12.0, 24.0, 36.0):
        p.drawLine(QPointF(6, v), QPointF(42, v))
        p.drawLine(QPointF(v, 6), QPointF(v, 42))
    p.restore()
    _dot(p, 24, 24, 4.6)


def _inferences(p, ink):
    """The status bar's inferences switch (#780): an edge with the two
    markers the cursor meets on it -- the endpoint's square, in the
    accent, and the midpoint's diamond."""
    p.drawLine(QPointF(9, 39), QPointF(36, 12))
    p.save()
    p.setBrush(Qt.NoBrush)
    p.setPen(_rpen(_accent(), 3.0))
    p.drawRect(QRectF(31, 7, 10, 10))
    p.setPen(_rpen(ink, 2.6))
    p.drawPolygon(QPolygonF([QPointF(22.5, 18.5), QPointF(29, 25.5),
                             QPointF(22.5, 32.5), QPointF(16, 25.5)]))
    p.restore()


def _close(p, ink):
    # The cross of a project tab's close button: round, centred, filling
    # most of its square (a small one read as a speck at tab size).
    p.save()
    p.setPen(_rpen(ink, 4.6))
    p.drawLine(QPointF(10, 10), QPointF(38, 38))
    p.drawLine(QPointF(38, 10), QPointF(10, 38))
    p.restore()


def _zoom_extents(p, ink):
    # Zoom Extents (#112): the four corners of the view as accent brackets
    # and a magnifier in the middle — everything brought inside the frame.
    p.save()
    p.setPen(_rpen(_accent(), 3.4))
    p.setBrush(Qt.NoBrush)
    a, b, arm = 7.0, 41.0, 8.0
    for x, y, dx, dy in ((a, a, 1, 1), (b, a, -1, 1), (a, b, 1, -1), (b, b, -1, -1)):
        p.drawLine(QPointF(x, y), QPointF(x + dx * arm, y))
        p.drawLine(QPointF(x, y), QPointF(x, y + dy * arm))
    p.restore()
    _magnifier(p, ink, 22.0, 22.0, 7.5)


def _zoom_selection(p, ink):
    # Zoom Selection: Zoom Extents' four corner brackets, closing on a
    # solid square in place of the magnifier — the selection alone fills
    # the view.
    p.save()
    p.setPen(_rpen(_accent(), 3.4))
    p.setBrush(Qt.NoBrush)
    a, b, arm = 7.0, 41.0, 8.0
    for x, y, dx, dy in ((a, a, 1, 1), (b, a, -1, 1), (a, b, 1, -1), (b, b, -1, -1)):
        p.drawLine(QPointF(x, y), QPointF(x + dx * arm, y))
        p.drawLine(QPointF(x, y), QPointF(x, y + dy * arm))
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(_accent())
    p.drawRect(QRectF(17.0, 17.0, 14.0, 14.0))
    p.restore()


# ---- Standard-view icons: a little house drawn from each viewpoint ----------
# Each orthographic view shows IngeTrazo's own little house from that
# direction — ONE gable house, consistently, no windows: the door on the
# front gable, the chimney on the right slope toward the back (right of
# the apex from the front, left of it from behind, at the far end from
# each side, a square at the back-right of the roof from above). The wall
# you look at is filled with the accent, which is what tells the views
# apart at a glance (Marco, 2026-09-14, chosen among a dozen candidates).

def _accent_fill(p, poly, alpha: int = 150) -> None:
    acc = _accent()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), alpha))
    if isinstance(poly, QRectF):
        p.drawRect(poly)
    else:
        p.drawPolygon(poly)
    p.restore()


def _solid(p, ink, poly) -> None:
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    if isinstance(poly, QRectF):
        p.drawRect(poly)
    else:
        p.drawPolygon(poly)
    p.restore()


def _chimney(p, ink, x: float, roof_y: float, h: float = 6.0, w: float = 4.0):
    """A chimney stack rising ``h`` above the roof line at ``x``."""
    _solid(p, ink, QRectF(x - w / 2, roof_y - h, w, h))


_GABLE = QPolygonF([QPointF(9, 22), QPointF(23, 9), QPointF(37, 22)])
_GABLE_WALL = QRectF(12, 22, 22, 15)


def _view_front(p, ink):
    # Gable end seen head-on: the wall in accent, ONE wide door, chimney
    # RIGHT of the apex. (Front)
    _accent_fill(p, _GABLE_WALL)
    p.setBrush(Qt.NoBrush)
    p.drawRect(_GABLE_WALL)
    p.drawPolygon(_GABLE)
    _chimney(p, ink, 31.0, 15.0, h=6.5)
    _solid(p, ink, QRectF(18, 28, 10, 9))                  # wide door


def _view_back(p, ink):
    # Same gable end from behind: blank wall in accent, chimney LEFT. (Back)
    _accent_fill(p, _GABLE_WALL)
    p.setBrush(Qt.NoBrush)
    p.drawRect(_GABLE_WALL)
    p.drawPolygon(_GABLE)
    _chimney(p, ink, 15.0, 15.0, h=6.5)


def _house_side(mirror: bool):
    # Long wall seen side-on, in accent, under a low roof; the chimney at
    # the BACK end — the right end seen from the right, the left end seen
    # from the left (mirror images).
    def draw(p, ink):
        p.save()
        if mirror:
            p.translate(48, 0)
            p.scale(-1, 1)
        # A touch wider than the front — the house is square in plan, but a
        # hair of length tells the side from the gable at a glance (Marco,
        # 2026-09-14).
        wall = QRectF(11, 23, 27, 14)
        _accent_fill(p, wall)
        p.setBrush(Qt.NoBrush)
        p.drawRect(wall)
        p.drawPolygon(QPolygonF([QPointF(9, 23), QPointF(14, 15),
                                 QPointF(35, 15), QPointF(40, 23)]))  # roof
        _chimney(p, ink, 33.0, 15.0, h=6.0)
        p.restore()
    return draw


def _view_top(p, ink):
    # The gable roof from directly above: the footprint in accent, ONE
    # ridge line down the middle (two slopes, not four), the chimney as a
    # square at the back-right.
    roof = QRectF(9, 11, 24, 24)
    _accent_fill(p, roof)
    p.setBrush(Qt.NoBrush)
    p.drawRect(roof)
    p.drawLine(QPointF(21, 11), QPointF(21, 35))           # ridge
    _solid(p, ink, QRectF(25.5, 13.5, 4.5, 4.5))           # chimney
    # a hint of the front: the door's end is the bottom edge — a short
    # tick there keeps top and bottom apart from the other symbols
    p.drawLine(QPointF(17, 35), QPointF(25, 35))


def _view_bottom(p, ink):
    # The slab from below, in accent, with the walls starting off it: a
    # short diagonal stub at each corner (Marco's pick, 2026-09-14).
    slab = QRectF(9, 11, 24, 24)
    _accent_fill(p, slab)
    p.setBrush(Qt.NoBrush)
    p.drawRect(slab)
    for x in (9.0, 33.0):
        for y in (11.0, 35.0):
            p.drawLine(QPointF(x, y),
                       QPointF(x + (4.0 if x == 9.0 else -4.0),
                               y + (4.0 if y == 11.0 else -4.0)))


def _view_iso(p, ink):
    # The same house in isometric with its EAVES: gable end (door) at the
    # left, long side at the right, the roof slope overhanging both wall
    # and gable, chimney at the back of the slope.
    wl, wf, wr = QPointF(11, 23), QPointF(23, 29), QPointF(37, 22)
    bl, bf, br = QPointF(11, 35), QPointF(23, 41), QPointF(37, 34)
    apex = QPointF(17, 15.5)
    back_apex = apex + (wr - wf)
    gable = QPolygonF([bl, bf, wf, apex, wl])
    side = QPolygonF([wf, wr, br, bf])
    out = QPointF(-2.4, -1.2)          # forward, through the gable plane
    eave = QPointF(2.6, 1.6)           # outward past the side wall
    r_front_top, r_back_top = apex + out, back_apex - out * 0.4
    r_front_low = wf + out + eave + QPointF(0, -1.0)
    r_back_low = wr - out * 0.4 + eave + QPointF(0, -1.0)
    slope = QPolygonF([r_front_top, r_back_top, r_back_low, r_front_low])
    _accent_fill(p, gable, 150)
    _accent_fill(p, side, 90)
    _accent_fill(p, slope, 60)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(gable)
    p.drawPolygon(side)
    p.drawPolygon(slope)
    p.drawLine(r_front_top, wl + out)                      # left rake edge
    cx, cy = 30.5, 13.5
    _solid(p, ink, QRectF(cx - 1.8, cy - 1, 3.6, 7))       # chimney
    _solid(p, ink, QPolygonF([QPointF(15, 30.5), QPointF(19, 32.5),
                              QPointF(19, 39.5), QPointF(15, 37.5)]))   # door


# ---- Projection quick buttons: the same box three ways --------------------
# Parallel keeps every edge parallel; perspective leans the verticals in
# toward the ground; two-point keeps them upright and runs the horizontals
# to two vanishing points on the horizon. The faces in the accent, as in
# the standard views.

def _box(p, ink, left, front, right, top=None) -> None:
    """A box seen corner-on: ``left`` / ``front`` / ``right`` are the
    (top, bottom) points of its three visible vertical edges; ``top`` the
    far corner of its lid, when the lid shows."""
    lt, lb = left
    ft, fb = front
    rt, rb = right
    lface = QPolygonF([lt, ft, fb, lb])
    rface = QPolygonF([ft, rt, rb, fb])
    _accent_fill(p, lface, 150)
    _accent_fill(p, rface, 90)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(lface)
    p.drawPolygon(rface)
    if top is not None:
        lid = QPolygonF([lt, top, rt, ft])
        _accent_fill(p, lid, 50)
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(lid)


def _proj_parallel(p, ink):
    _box(p, ink,
         (QPointF(10, 15), QPointF(10, 33)),
         (QPointF(24, 22), QPointF(24, 40)),
         (QPointF(38, 15), QPointF(38, 33)),
         top=QPointF(24, 8))


def _proj_perspective(p, ink):
    _box(p, ink,
         (QPointF(9, 15), QPointF(13, 30)),
         (QPointF(24, 21), QPointF(24, 41)),
         (QPointF(39, 15), QPointF(35, 30)),
         top=QPointF(24, 10))


def _proj_two_point(p, ink):
    # the horizon and its two vanishing points, close to the box: a box
    # as tall as the other two projections' and a short horizon, or the
    # long line set the icon's size and the box came out the smallest.
    p.save()
    p.setPen(_rpen(ink, 1.6))
    p.drawLine(QPointF(3, 24), QPointF(45, 24))
    p.restore()
    _dot(p, 3.5, 24, r=2.6)
    _dot(p, 44.5, 24, r=2.6)
    _box(p, ink,
         (QPointF(9, 16), QPointF(9, 32)),
         (QPointF(24, 7), QPointF(24, 41)),
         (QPointF(39, 16), QPointF(39, 32)))


def _text(p, ink):
    # Text: a capital T inside a text frame (dashed), with the insertion
    # point as the accent dot at the frame's corner.
    faint = QColor(ink)
    faint.setAlpha(150)
    p.save()
    p.setPen(_Pen(faint, 1.8, Qt.DashLine))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(9, 10, 30, 28))
    p.restore()
    p.save()
    p.setPen(_rpen(ink, 3.6))
    p.drawLine(QPointF(16, 17), QPointF(32, 17))
    p.drawLine(QPointF(24, 17), QPointF(24, 32))
    p.restore()
    _dot(p, 9, 38, 3.0)


def _text3d(p, ink):
    # A solid 3D-extruded "A": an accent-coloured extrusion stacked toward the
    # upper-right, with the ink front face on top — so it reads as a block of 3D
    # text (the 3D sibling of the 2D Text "A").
    f = p.font()
    f.setPixelSize(30)
    f.setBold(True)
    p.setFont(f)
    base = QPointF(12, 35)
    # Extrusion depth: many closely-spaced accent copies form a solid side.
    p.setPen(_accent())
    d = 6.0
    n = 12
    for i in range(n, 0, -1):
        off = d * i / n
        p.drawText(QPointF(base.x() + off, base.y() - off), "A")
    # Front face on top.
    p.setPen(_Pen(ink))
    p.drawText(base, "A")


# ── Composer (sheet layout) icons ──────────────────────────────────────────

def _image_icon(p, ink):
    # a photo: frame, sun and mountain
    p.drawRect(8, 12, 32, 24)
    p.drawEllipse(QPointF(17, 20), 3, 3)
    p.drawPolyline(QPolygonF([QPointF(12, 32), QPointF(22, 24),
                              QPointF(28, 29), QPointF(36, 21)]))


def _comp_vista(p, ink):
    # a paper frame holding a tiny iso cube — the model-view item
    p.drawRect(8, 8, 32, 32)
    p.drawLine(QPointF(24, 16), QPointF(33, 21))
    p.drawLine(QPointF(24, 16), QPointF(15, 21))
    p.drawLine(QPointF(15, 21), QPointF(15, 30))
    p.drawLine(QPointF(33, 21), QPointF(33, 30))
    p.drawLine(QPointF(15, 30), QPointF(24, 35))
    p.drawLine(QPointF(33, 30), QPointF(24, 35))
    p.drawLine(QPointF(24, 16), QPointF(24, 26))


def _comp_norte(p, ink):
    p.drawEllipse(QPointF(24, 24), 16, 16)
    p.setBrush(ink)
    poly = QPolygonF([QPointF(24, 10), QPointF(29, 28), QPointF(24, 24),
                      QPointF(19, 28)])
    p.drawPolygon(poly)


def _terrain_grid(p, ink):
    """Draw ▸ Terrain ▸ Terrain from Scratch: a patch of ground seen at an
    angle, two cells a side split into triangles, and its two clicks — the
    corners — as accent dots, like the Rectangle."""
    a, b, c, d = (8.0, 33.0), (28.0, 39.0), (40.0, 17.0), (20.0, 11.0)

    def at(u, v):
        return (a[0] + (b[0] - a[0]) * u + (d[0] - a[0]) * v,
                a[1] + (b[1] - a[1]) * u + (d[1] - a[1]) * v)

    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(*a), QPointF(*b), QPointF(*c),
                             QPointF(*d)]))
    p.drawLine(QPointF(*at(0.5, 0)), QPointF(*at(0.5, 1)))
    p.drawLine(QPointF(*at(0, 0.5)), QPointF(*at(1, 0.5)))
    for u, v in ((0, 0), (0.5, 0), (0, 0.5), (0.5, 0.5)):
        _guide(p, ink, at(u, v), at(u + 0.5, v + 0.5), dashed=False)
    _dot(p, *a, 2.9)
    _dot(p, *c, 2.9)


def _terrain_deform(p, ink):
    """Draw ▸ Terrain ▸ Deform Terrain, in section: the level ground
    (dashed) pushed up into a smooth mound, its top — the click — as an
    accent dot."""
    _guide(p, ink, (13, 34), (35, 34))
    path = QPainterPath(QPointF(5, 34))
    path.lineTo(QPointF(11, 34))
    for i in range(1, 25):
        t = i / 24.0
        x = 11 + 26 * t
        path.lineTo(QPointF(x, 34 - 20 * (0.5 - 0.5 * math.cos(2 * math.pi * t))))
    path.lineTo(QPointF(43, 34))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _dot(p, 24, 14, 2.9)


def _terrain_stamp(p, ink):
    """Draw ▸ Terrain ▸ Stamp Platform, in section: a hillside with a level
    platform cut into it — the slope filled below it, cut back above — and
    the house it is for standing on it in the accent colour."""
    path = QPainterPath(QPointF(4, 39))
    path.cubicTo(QPointF(8, 37), QPointF(11, 34), QPointF(14, 31))
    path.lineTo(QPointF(31, 31))
    path.lineTo(QPointF(35, 22))
    path.cubicTo(QPointF(38, 19), QPointF(41, 17), QPointF(44, 16))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.save()
    pen = QPen(p.pen())
    pen.setColor(_accent())
    p.setPen(pen)
    p.drawPolyline(QPolygonF([QPointF(18.5, 31), QPointF(18.5, 21),
                              QPointF(23, 16), QPointF(27.5, 21),
                              QPointF(27.5, 31)]))
    p.restore()


def _terrain_drape(p, ink):
    """Draw ▸ Terrain ▸ Drape, in section: an edge drawn above, dashed
    guides dropping from its ends, and where they land on the rolling
    ground — the edge now on it — as accent dots."""
    p.drawLine(QPointF(10, 10), QPointF(38, 10))
    _guide(p, ink, (10, 10), (10, 33))
    _guide(p, ink, (38, 10), (38, 29))
    path = QPainterPath(QPointF(4, 36))
    path.cubicTo(QPointF(12, 30), QPointF(18, 40), QPointF(26, 36))
    path.cubicTo(QPointF(32, 33), QPointF(36, 27), QPointF(44, 30))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _dot(p, 10, 33, 2.9)
    _dot(p, 38, 29, 2.9)


def _terrain_flip(p, ink):
    """Draw ▸ Terrain ▸ Flip Edge, seen from above: two triangles making a
    quad, the diagonal they shared dashed and the one they take instead
    in the accent colour, its ends as accent dots."""
    quad = [(24, 7), (41, 24), (24, 41), (7, 24)]
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in quad]))
    _guide(p, ink, quad[0], quad[2])
    p.save()
    pen = QPen(p.pen())
    pen.setColor(_accent())
    p.setPen(pen)
    p.drawLine(QPointF(*quad[3]), QPointF(*quad[1]))
    p.restore()
    _dot(p, *quad[3], 2.9)
    _dot(p, *quad[1], 2.9)


def _terrain_detail(p, ink):
    """Draw ▸ Terrain ▸ Add Detail, seen from above: a ground triangle
    split in four — the middle one, joining the midpoints of its sides,
    in the accent colour, the midpoints as accent dots."""
    a, b, c = (6.0, 39.0), (42.0, 39.0), (24.0, 8.0)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(*a), QPointF(*b), QPointF(*c)]))
    mids = [((u[0] + w[0]) / 2, (u[1] + w[1]) / 2)
            for u, w in ((a, b), (b, c), (c, a))]
    p.save()
    pen = QPen(p.pen())
    pen.setColor(_accent())
    p.setPen(pen)
    p.drawPolygon(QPolygonF([QPointF(*m) for m in mids]))
    p.restore()
    for m in mids:
        _dot(p, *m, 2.9)


def _terrain_contours(p, ink):
    """Draw ▸ Terrain ▸ Terrain from Contours, in section: three contour
    levels as dashed guides, the ground running smoothly through them, and
    the points it takes from each level as accent dots."""
    for y in (34.0, 24.0, 14.0):
        _guide(p, ink, (6, y), (42, y))
    path = QPainterPath(QPointF(6, 39))
    path.cubicTo(QPointF(14, 38), QPointF(16, 30), QPointF(22, 24))
    path.cubicTo(QPointF(27, 19), QPointF(31, 14), QPointF(42, 12))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    _dot(p, 14.5, 34, 2.9)
    _dot(p, 22, 24, 2.9)
    _dot(p, 32.5, 14, 2.9)


def _terrain_points(p, ink):
    """Draw ▸ Terrain ▸ Terrain from Points, in section: survey points at
    their heights (accent), each on its dashed stake down to the datum, and
    the ground joining them straight from one to the next."""
    pts = ((8.0, 28.0), (19.0, 16.0), (30.0, 24.0), (40.0, 12.0))
    p.drawLine(QPointF(5, 40), QPointF(43, 40))
    for x, y in pts:
        _guide(p, ink, (x, y), (x, 40))
    p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in pts]))
    for x, y in pts:
        _dot(p, x, y, 2.9)


def _terrain_height(p, ink):
    """Draw ▸ Terrain ▸ Set Height: a flat contour where it was drawn
    (dashed), the same line at its height, the arrow between them, and
    the click on the line as an accent dot."""
    _guide(p, ink, (6, 38), (42, 38))
    p.drawLine(QPointF(6, 14), QPointF(42, 14))
    p.drawLine(QPointF(24, 34), QPointF(24, 21))
    p.drawPolyline(QPolygonF([QPointF(19.5, 25.5), QPointF(24, 21),
                              QPointF(28.5, 25.5)]))
    _dot(p, 24, 14, 2.9)


def _north(p, ink):
    """Tools ▸ North: a compass circle, its arrow in the accent colour
    pointing up, and the N above it."""
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(24, 28), 12, 12)
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([QPointF(24, 15), QPointF(28.5, 30),
                             QPointF(24, 27), QPointF(19.5, 30)]))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(20, 11), QPointF(20, 3),
                              QPointF(28, 11), QPointF(28, 3)]))


def _guide_point(p, ink):
    """Tools ▸ Guide Point: the dashed cross a guide point is drawn with,
    its centre dot in the accent colour."""
    pen = QPen(p.pen())
    pen.setStyle(Qt.DashLine)
    pen.setDashPattern([2.0, 1.5])
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(8, 24), QPointF(40, 24))
    p.drawLine(QPointF(24, 8), QPointF(24, 40))
    p.restore()
    p.setBrush(_accent())
    p.drawEllipse(QPointF(24, 24), 4.5, 4.5)
    p.setBrush(Qt.NoBrush)


def _comp_leyenda(p, ink):
    for i, y in enumerate((12, 24, 36)):
        p.drawRect(8, y - 3, 6, 6)
        p.drawLine(QPointF(20, y), QPointF(40, y))


def _comp_indice(p, ink):
    """Sheet index: a heading, then rows of name · · · number."""
    p.drawLine(QPointF(8, 9), QPointF(28, 9))
    for y in (19, 28, 37):
        p.drawLine(QPointF(8, y), QPointF(20, y))
        for x in (24, 29, 34):
            p.drawPoint(QPointF(x, y))
        p.drawLine(QPointF(38, y), QPointF(41, y))


def _comp_tabla_bim(p, ink):
    """BIM table: a ruled table with a heading row, a cube in its corner."""
    p.drawRect(6, 12, 36, 28)
    p.drawLine(QPointF(6, 19), QPointF(42, 19))
    p.drawLine(QPointF(6, 26), QPointF(42, 26))
    p.drawLine(QPointF(6, 33), QPointF(42, 33))
    p.drawLine(QPointF(24, 12), QPointF(24, 40))
    # a small isometric cube above the table: the model the rows come from
    p.drawPolygon(QPolygonF([QPointF(30, 4), QPointF(36, 1), QPointF(42, 4),
                             QPointF(36, 7)]))
    p.drawLine(QPointF(30, 4), QPointF(30, 9))
    p.drawLine(QPointF(42, 4), QPointF(42, 9))
    p.drawLine(QPointF(36, 7), QPointF(36, 12))


def _comp_escala(p, ink):
    p.setBrush(ink)
    p.drawRect(6, 20, 9, 7)
    p.setBrush(Qt.NoBrush)
    p.drawRect(15, 20, 9, 7)
    p.setBrush(ink)
    p.drawRect(24, 20, 9, 7)
    p.setBrush(Qt.NoBrush)
    p.drawRect(33, 20, 9, 7)


def _comp_perfil(p, ink):
    # axes + a ground line: the longitudinal profile
    p.drawLine(QPointF(8, 8), QPointF(8, 38))
    p.drawLine(QPointF(8, 38), QPointF(42, 38))
    poly = QPolygonF([QPointF(10, 30), QPointF(18, 22), QPointF(24, 26),
                      QPointF(32, 14), QPointF(40, 20)])
    p.drawPolyline(poly)


def _comp_cajetin(p, ink):
    p.drawRect(6, 14, 36, 20)
    p.drawLine(QPointF(6, 24), QPointF(42, 24))
    p.drawLine(QPointF(18, 14), QPointF(18, 34))


def _comp_flecha(p, ink):
    p.drawLine(QPointF(10, 38), QPointF(38, 10))
    p.drawLine(QPointF(38, 10), QPointF(26, 13))
    p.drawLine(QPointF(38, 10), QPointF(35, 22))


def _comp_terreno(p, ink):
    # A ground line with the earth ticks hanging under it.
    p.drawLine(QPointF(6, 24), QPointF(42, 24))
    for x in (10, 17, 24, 31, 38):
        p.drawLine(QPointF(x, 24), QPointF(x - 5, 31))


def _save(p, ink):
    # The floppy that never dies: a square with a label slot and a shutter.
    p.drawRect(QRectF(9, 9, 30, 30))
    p.drawRect(QRectF(16, 9, 16, 9))              # the shutter, top
    p.drawRect(QRectF(15, 25, 18, 14))            # the label, bottom
    p.drawLine(QPointF(27, 11), QPointF(27, 16))


def _refresh(p, ink):
    # Two arrows chasing each other round a circle — update the views.
    p.setBrush(Qt.NoBrush)
    r = QRectF(11, 11, 26, 26)
    p.drawArc(r, 30 * 16, 120 * 16)
    p.drawArc(r, 210 * 16, 120 * 16)
    p.setBrush(ink)
    p.drawPolygon(QPolygonF([QPointF(36, 8), QPointF(39, 18), QPointF(29, 16)]))
    p.drawPolygon(QPolygonF([QPointF(12, 40), QPointF(9, 30), QPointF(19, 32)]))


def _tray(p):
    # An open tray: what a file brings in or takes out.
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(9, 28), QPointF(9, 39), QPointF(39, 39),
                              QPointF(39, 28)]))


def _file_import(p, ink):
    # An arrow coming down into the tray — bring a file in.
    _tray(p)
    p.drawLine(QPointF(24, 8), QPointF(24, 29))
    p.setBrush(ink)
    p.drawPolygon(QPolygonF([QPointF(16, 22), QPointF(32, 22),
                             QPointF(24, 32)]))


def _file_export(p, ink):
    # An arrow leaving the tray upwards — write a file out.
    _tray(p)
    p.drawLine(QPointF(24, 32), QPointF(24, 14))
    p.setBrush(ink)
    p.drawPolygon(QPolygonF([QPointF(16, 18), QPointF(32, 18),
                             QPointF(24, 8)]))


def _export_pdf(p, ink):
    # A page with a folded corner and an arrow leaving it — export.
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(28, 8), QPointF(10, 8), QPointF(10, 40),
                              QPointF(34, 40), QPointF(34, 14), QPointF(28, 8),
                              QPointF(28, 14), QPointF(34, 14)]))
    p.drawLine(QPointF(17, 22), QPointF(27, 22))
    p.drawLine(QPointF(17, 28), QPointF(27, 28))
    p.drawLine(QPointF(30, 33), QPointF(42, 33))   # the arrow out
    p.drawLine(QPointF(38, 29), QPointF(42, 33))
    p.drawLine(QPointF(38, 37), QPointF(42, 33))


def _print_preview(p, ink):
    # A page under a magnifier — see it as it prints.
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(9, 7, 22, 30))
    p.drawLine(QPointF(14, 15), QPointF(26, 15))
    p.drawLine(QPointF(14, 21), QPointF(26, 21))
    _magnifier(p, ink, 30, 30, 7)


def _comp_etiqueta(p, ink):
    # A label: two text lines in a box, with a leader arrow to a point.
    p.drawRect(QRectF(20, 8, 22, 16))
    p.drawLine(QPointF(24, 14), QPointF(38, 14))
    p.drawLine(QPointF(24, 19), QPointF(34, 19))
    p.drawLine(QPointF(20, 24), QPointF(9, 38))
    p.drawLine(QPointF(9, 38), QPointF(12, 30))
    p.drawLine(QPointF(9, 38), QPointF(17, 35))


def _comp_nivel(p, ink):
    # A level mark: open triangle on its apex, the level line, «+0.00».
    p.drawPolygon(QPolygonF([QPointF(14, 30), QPointF(8, 20), QPointF(20, 20)]))
    p.drawLine(QPointF(14, 20), QPointF(42, 20))
    p.drawLine(QPointF(24, 13), QPointF(30, 13))
    p.drawLine(QPointF(27, 10), QPointF(27, 16))
    p.drawLine(QPointF(33, 10), QPointF(40, 10))
    p.drawLine(QPointF(33, 16), QPointF(40, 16))


def _comp_llamada(p, ink):
    # A detail callout: dashed box, leader, bubble with a divider.
    pen = p.pen()
    pen.setStyle(Qt.DashLine)
    p.setPen(pen)
    p.drawRoundedRect(QRectF(8, 18, 20, 16), 2, 2)
    pen.setStyle(Qt.SolidLine)
    p.setPen(pen)
    p.drawLine(QPointF(28, 20), QPointF(34, 15))
    p.drawEllipse(QRectF(33, 6, 12, 12))
    p.drawLine(QPointF(33, 12), QPointF(45, 12))


def _styles_icon(p, ink):
    # Three fanned swatch cards — the material/style deck.
    p.save()
    for i, (dx, dy, fill) in enumerate(((0, 6, None), (5, 3, None),
                                        (10, 0, _accent()))):
        r = QRectF(10 + dx, 12 + dy, 18, 24)
        p.setBrush(fill if fill is not None else Qt.NoBrush)
        p.drawRoundedRect(r, 3, 3)
    p.restore()


def _fog_icon(p, ink):
    # A distant ridge dissolving behind three soft banks of mist.
    p.save()
    distant = QColor(ink)
    distant.setAlpha(95)
    pen = QPen(distant, 2.0)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(10, 31), QPointF(20, 20),
                              QPointF(28, 28), QPointF(35, 17),
                              QPointF(42, 25)]))
    for y, left, right, alpha, bend in (
            (19, 11, 30, 110, -2),
            (28, 7, 41, 175, 3),
            (37, 12, 38, 235, -3)):
        color = QColor(ink)
        color.setAlpha(alpha)
        mist_pen = QPen(color, 2.7)
        mist_pen.setCapStyle(Qt.RoundCap)
        p.setPen(mist_pen)
        path = QPainterPath(QPointF(left, y))
        mid = (left + right) / 2.0
        path.cubicTo(mid - 5, y + bend, mid + 4, y - bend,
                     right, y)
        p.drawPath(path)
    p.restore()


def _shadows_icon(p, ink):
    # A block with its cast shadow, sun rays at the corner.
    p.save()
    p.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 90))
    p.setPen(Qt.NoPen)
    p.drawPolygon(QPolygonF([QPointF(16, 36), QPointF(34, 36),
                             QPointF(42, 42), QPointF(24, 42)]))
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(16, 20, 16, 16))
    _dot(p, 12, 12, 4.0)
    p.save()
    pen = _Pen(_accent(), 2.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    for ang in (200, 245, 290, 335):
        a = math.radians(ang)
        p.drawLine(QPointF(12 + 6.5 * math.cos(a), 12 + 6.5 * math.sin(a)),
                   QPointF(12 + 10.5 * math.cos(a), 12 + 10.5 * math.sin(a)))
    p.restore()


def _receive_shadows_icon(p, ink):
    p.drawRoundedRect(QRectF(9, 12, 30, 25), 3, 3)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 115))
    p.drawPolygon(QPolygonF([QPointF(11, 35), QPointF(37, 14),
                             QPointF(37, 35)]))
    p.restore()


# ---- Layers (the Layers toolbar and tab) -------------------------------------
# A layer is drawn as wide sheets stacked down to the left, the front one in
# the accent — the same rounded cards as Styles, turned on their side, so
# the two read as one family and are still told apart. A small badge at the
# bottom-right says what the button does (pencil, eye, padlock…).

def _layer_sheets(p, ink, x: float = 8.0, y: float = 6.0, s: float = 1.0,
                  fill: bool = True, count: int = 3) -> None:
    """``count`` wide rounded sheets stacked down-left from (x, y); the
    front one filled with the accent when ``fill``."""
    p.save()
    steps = [(10, 0), (5, 5), (0, 10)][-count:]
    for i, (dx, dy) in enumerate(steps):
        front = i == len(steps) - 1
        p.setBrush(_accent() if (front and fill) else
                   QApplication.palette().base().color())
        p.drawRoundedRect(QRectF(x + dx * s, y + dy * s, 24 * s, 15 * s),
                          3 * s, 3 * s)
    p.restore()


# Every toolbar button shares one layout: the sheets at the top-left, the
# symbol in the same bottom-right corner (like the eye and the padlock), so
# the row reads as one set and only the symbol changes.

def _toolbar_sheets(p, ink, fill: bool) -> None:
    _layer_sheets(p, ink, 4, 4, 0.85, fill=fill)


def _badge_plate(p) -> None:
    """A base-coloured disc behind the symbol so it reads over the sheets."""
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QApplication.palette().base().color())
    p.drawEllipse(QPointF(34, 34), 12, 12)
    p.restore()


def pencil_glyph(p) -> None:
    """The layers' pencil in the 48 canvas (x 27–43.5, y 25.5–42), with
    the painter's pen and brush. Also the Layers tab's active-layer mark."""
    p.drawPolygon(QPolygonF([QPointF(27, 42), QPointF(28.5, 36),
                             QPointF(39, 25.5), QPointF(43.5, 30),
                             QPointF(33, 40.5)]))
    p.drawLine(QPointF(36.5, 28), QPointF(41, 32.5))


def _badge_pencil(p, ink) -> None:
    _badge_plate(p)
    p.save()
    p.setBrush(QApplication.palette().base().color())
    pencil_glyph(p)
    p.restore()


def _badge_eye(p, ink, off: bool = False) -> None:
    _badge_plate(p)
    p.save()
    p.setBrush(QApplication.palette().base().color())
    p.drawEllipse(QRectF(24, 29, 20, 11))
    p.setBrush(QBrush(ink))
    p.drawEllipse(QPointF(34, 34.5), 2.6, 2.6)
    if off:
        p.drawLine(QPointF(25, 42), QPointF(43, 27))
    p.restore()


def _badge_lock(p, ink) -> None:
    _badge_plate(p)
    p.save()
    p.setBrush(QApplication.palette().base().color())
    p.drawRoundedRect(QRectF(26, 32, 16, 12), 2, 2)
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(29, 24, 10, 14), 0, 180 * 16)
    p.restore()


def _badge_target(p, ink) -> None:
    # The same target as the isolate mark in the drop-down's rows.
    _badge_plate(p)
    p.save()
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(34, 34), 9, 9)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawEllipse(QPointF(34, 34), 4.2, 4.2)
    p.restore()


def _badge_arrow_in(p, ink) -> None:
    # An arrow coming down into the sheets: onto the active layer.
    _badge_plate(p)
    p.save()
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(QPointF(34, 25), QPointF(34, 42))
    p.drawPolyline(QPolygonF([QPointF(28, 36), QPointF(34, 42),
                              QPointF(40, 36)]))
    p.restore()


def _badge_back(p, ink) -> None:
    # A turning arrow, as Undo: back to the previous state.
    _badge_plate(p)
    p.save()
    pen = _Pen(_accent(), 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawArc(QRectF(26, 26, 16, 16), 160 * 16, -250 * 16)
    p.drawPolyline(QPolygonF([QPointF(24, 27), QPointF(26.5, 33.5),
                              QPointF(32.5, 31)]))
    p.restore()


def _badge_plus(p, ink) -> None:
    # In the free corner under the sheets: nothing cut out of them.
    p.save()
    pen = _Pen(ink, 3.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(37, 29), QPointF(37, 45))
    p.drawLine(QPointF(29, 37), QPointF(45, 37))
    p.restore()


def _layers_panel(p, ink):
    # Only the sheets, full size: it opens the tab, it needs no symbol.
    _layer_sheets(p, ink, 8, 10, fill=True)


def _layers_make_active(p, ink):
    _toolbar_sheets(p, ink, fill=True)
    _badge_pencil(p, ink)


def _layers_isolate(p, ink):
    _toolbar_sheets(p, ink, fill=True)
    _badge_target(p, ink)


def _layers_hide(p, ink):
    _toolbar_sheets(p, ink, fill=False)
    _badge_eye(p, ink, off=True)


def _layers_lock(p, ink):
    _toolbar_sheets(p, ink, fill=False)
    _badge_lock(p, ink)


def _layers_show_all(p, ink):
    _toolbar_sheets(p, ink, fill=False)
    _badge_eye(p, ink)


def _layers_to_active(p, ink):
    _toolbar_sheets(p, ink, fill=True)
    _badge_arrow_in(p, ink)


def _layers_previous(p, ink):
    _toolbar_sheets(p, ink, fill=False)
    _badge_back(p, ink)


def _layers_colour(p, ink):
    # Colour by layer: the layer sheets, each in a colour of its own.
    p.save()
    for (dx, dy), rgb in zip(((14, 6), (9, 13), (4, 20)),
                             ((90, 160, 90), (70, 130, 200), None)):
        p.setBrush(_accent() if rgb is None else QColor(*rgb))
        p.drawRoundedRect(QRectF(dx, dy, 26, 16), 3, 3)
    p.restore()


def _fold_arrows(p, ink, outward: bool) -> None:
    """A line across the middle and an arrow above and below it: pointing
    away (unfold every folder) or toward it (fold them)."""
    p.save()
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(QPointF(24, 6), QPointF(24, 18))
    p.drawLine(QPointF(24, 30), QPointF(24, 42))
    if outward:
        heads = ((6, 12, 1), (42, 36, -1))     # tip y, base y
    else:
        heads = ((18, 12, 1), (30, 36, -1))
    for tip, base, _s in heads:
        p.drawPolyline(QPolygonF([QPointF(17, base), QPointF(24, tip),
                                  QPointF(31, base)]))
    accent = _Pen(_accent(), 3.4)
    accent.setCapStyle(Qt.RoundCap)
    p.setPen(accent)
    p.drawLine(QPointF(8, 24), QPointF(40, 24))
    p.restore()


def _layers_expand(p, ink):
    _fold_arrows(p, ink, outward=True)


def _layers_collapse(p, ink):
    _fold_arrows(p, ink, outward=False)


def _layers_rename(p, ink):
    """The layers' own pencil, alone and centred: rename. Drawn from the
    same glyph as the Layers list's active mark, so one pencil means one
    thing across the tray."""
    p.save()
    p.translate(24, 24)
    p.scale(1.55, 1.55)
    p.translate(-35.25, -33.75)          # the glyph's own centre
    pencil_glyph(p)
    p.restore()


def _layers_templates(p, ink):
    # A sheet with a folded corner holding a list of coloured layers: a
    # layer set kept to be used again.
    p.save()
    p.setBrush(QApplication.palette().base().color())
    p.drawPolygon(QPolygonF([QPointF(9, 5), QPointF(30, 5), QPointF(39, 14),
                             QPointF(39, 43), QPointF(9, 43)]))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(30, 5), QPointF(30, 14),
                              QPointF(39, 14)]))
    p.setPen(Qt.NoPen)
    for y, colour in ((19, None), (27, QColor(70, 130, 200)),
                      (35, QColor(90, 160, 90))):
        p.setBrush(_accent() if colour is None else colour)
        p.drawRoundedRect(QRectF(14, y, 20, 5), 1.5, 1.5)
    p.restore()


def _layers_order(p, ink):
    """The sheets, as every layer button draws them, beside a down arrow:
    the rows put in the layers' order."""
    p.save()
    _layer_sheets(p, ink, x=4, y=8, s=0.68, fill=True, count=3)
    pen = _Pen(ink, 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(QPointF(36, 8), QPointF(36, 34))
    p.drawPolyline(QPolygonF([QPointF(30, 28), QPointF(36, 35),
                              QPointF(42, 28)]))
    p.restore()


def _layers_filter(p, ink):
    # A funnel: what goes in at the top, fewer come out at the bottom.
    p.save()
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(8, 10), QPointF(40, 10),
                             QPointF(27, 25), QPointF(27, 38),
                             QPointF(21, 41), QPointF(21, 25)]))
    p.restore()


def _layers_filter_on(p, ink):
    # The funnel filled with the accent: a filter is narrowing the list.
    p.save()
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([QPointF(8, 10), QPointF(40, 10),
                             QPointF(27, 25), QPointF(27, 38),
                             QPointF(21, 41), QPointF(21, 25)]))
    p.restore()


# The Layers tab's add buttons: the sheets (or a folder) where every layer
# button has them, whole, and the «+» in the free corner below.

def _layer_add(p, ink):
    _toolbar_sheets(p, ink, fill=True)
    _badge_plus(p, ink)


def _scene_add(p, ink):
    # The Scenes tab's add button: the camera of the Browser's scene rows,
    # up-left, and the same «+» below (#1158).
    p.save()
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(5, 9, 22, 16))
    p.drawPolygon(QPolygonF([QPointF(27, 15), QPointF(37, 9),
                             QPointF(37, 25), QPointF(27, 19)]))
    p.restore()
    _badge_plus(p, ink)


def _scenes_list(p, ink):
    # The Scenes tab's view as a list: a small camera and a line, three rows.
    p.save()
    p.setBrush(Qt.NoBrush)
    for y in (9, 21, 33):
        p.drawRect(QRectF(6, y, 8, 6))
        p.drawLine(QPointF(19, y + 3), QPointF(42, y + 3))
    p.restore()


def _scenes_thumbs(p, ink):
    # The Scenes tab's view with pictures: a big picture and a line, twice.
    p.save()
    p.setBrush(Qt.NoBrush)
    for y in (7, 27):
        p.drawRect(QRectF(5, y, 20, 14))
        p.drawPolyline(QPolygonF([QPointF(7, y + 12), QPointF(13, y + 6),
                                  QPointF(17, y + 10), QPointF(23, y + 4)]))
        p.drawLine(QPointF(29, y + 7), QPointF(43, y + 7))
    p.restore()


def _folder_add(p, ink):
    # The folder of the panel's rows, its tab up-left, in the accent.
    p.save()
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([QPointF(4, 5), QPointF(14, 5), QPointF(18, 9),
                             QPointF(34, 9), QPointF(34, 27), QPointF(4, 27)]))
    p.setBrush(QApplication.palette().base().color())
    p.drawRect(QRectF(4, 13, 30, 14))
    p.restore()
    _badge_plus(p, ink)


def _folder_open(p, ink):
    # An open folder: the back in ink, its front leaning out in the accent.
    front = QPolygonF([QPointF(13, 20), QPointF(44, 20), QPointF(37, 38),
                       QPointF(5, 38)])
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(5, 38), QPointF(5, 10), QPointF(16, 10),
                              QPointF(20, 14), QPointF(37, 14),
                              QPointF(37, 20)]))
    _accent_fill(p, front, 170)
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(front)


# ---- Composer: Arrange (align / distribute / group / lock) -------------------
# Two boxes and a reference line, in the same ink and accent as every other
# tool. They replaced Unicode glyphs (⇤ ⤒ ⊞ 🔒…) that drew in the text
# font, thin and off-theme (Marco, 2026-09-14).

def _arr_boxes(p, ink, a: QRectF, b: QRectF, accent_line=None) -> None:
    p.setBrush(Qt.NoBrush)
    p.drawRect(a)
    p.drawRect(b)
    if accent_line is not None:
        pen = _Pen(_accent(), 3.0)
        pen.setCapStyle(Qt.RoundCap)
        p.save()
        p.setPen(pen)
        p.drawLine(*accent_line)
        p.restore()


def _arr_left(p, ink):
    _arr_boxes(p, ink, QRectF(14, 13, 20, 6), QRectF(14, 29, 12, 6),
               (QPointF(10, 8), QPointF(10, 40)))


def _arr_right(p, ink):
    _arr_boxes(p, ink, QRectF(14, 13, 20, 6), QRectF(22, 29, 12, 6),
               (QPointF(38, 8), QPointF(38, 40)))


def _arr_top(p, ink):
    _arr_boxes(p, ink, QRectF(13, 14, 6, 20), QRectF(29, 14, 6, 12),
               (QPointF(8, 10), QPointF(40, 10)))


def _arr_bottom(p, ink):
    _arr_boxes(p, ink, QRectF(13, 14, 6, 20), QRectF(29, 22, 6, 12),
               (QPointF(8, 38), QPointF(40, 38)))


def _arr_hcenter(p, ink):
    _arr_boxes(p, ink, QRectF(12, 13, 24, 6), QRectF(17, 29, 14, 6),
               (QPointF(24, 7), QPointF(24, 41)))


def _arr_vcenter(p, ink):
    _arr_boxes(p, ink, QRectF(13, 12, 6, 24), QRectF(29, 17, 6, 14),
               (QPointF(7, 24), QPointF(41, 24)))


def _arr_dist_h(p, ink):
    # three boxes, equal gaps; the accent marks the gaps
    p.setBrush(Qt.NoBrush)
    for x in (8, 20, 32):
        p.drawRect(QRectF(x, 16, 8, 16))
    pen = _Pen(_accent(), 2.6)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(17, 24), QPointF(19, 24))
    p.drawLine(QPointF(29, 24), QPointF(31, 24))
    p.restore()


def _arr_dist_v(p, ink):
    p.setBrush(Qt.NoBrush)
    for y in (8, 20, 32):
        p.drawRect(QRectF(16, y, 16, 8))
    pen = _Pen(_accent(), 2.6)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(24, 17), QPointF(24, 19))
    p.drawLine(QPointF(24, 29), QPointF(24, 31))
    p.restore()


def _arr_duplicate(p, ink):
    # a box and its copy, offset; the copy's corner marked with the accent
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(10, 10, 20, 20))
    p.drawRect(QRectF(18, 18, 20, 20))
    _dot(p, 38, 38, 2.8)


def _arr_group(p, ink):
    # two boxes inside a dashed frame
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(12, 15, 9, 9))
    p.drawRect(QRectF(27, 24, 9, 9))
    pen = _Pen(_accent(), 2.4, Qt.DashLine)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawRect(QRectF(7, 10, 34, 28))
    p.restore()


def _arr_ungroup(p, ink):
    # the same two boxes, the frame broken open (two corner brackets)
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(12, 15, 9, 9))
    p.drawRect(QRectF(27, 24, 9, 9))
    pen = _Pen(_accent(), 2.4)
    pen.setCapStyle(Qt.RoundCap)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(7, 18), QPointF(7, 10))
    p.drawLine(QPointF(7, 10), QPointF(15, 10))
    p.drawLine(QPointF(41, 30), QPointF(41, 38))
    p.drawLine(QPointF(41, 38), QPointF(33, 38))
    p.restore()


def _arr_lock(p, ink):
    # a padlock: body in ink, shackle in line
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(16, 9, 16, 16), 0, 180 * 16)
    p.drawLine(QPointF(16, 17), QPointF(16, 22))
    p.drawLine(QPointF(32, 17), QPointF(32, 22))
    _solid(p, ink, QRectF(12, 22, 24, 16))
    _dot(p, 24, 30, 2.6)


# ---- Sidebar handle (LibreOffice-style): the fold / unfold chevron ----------

def _side_collapse(p, ink):
    # A chevron pointing right: fold the sidebar away (points left to open).
    pen = _Pen(ink, 3.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(19, 13), QPointF(30, 24))
    p.drawLine(QPointF(30, 24), QPointF(19, 35))
    p.restore()


def _plus(p, ink):
    # «+» to add: drawn, not a font's glyph (which sits off centre by the
    # font's own metrics), so it is centred to the pixel.
    p.save()
    p.setPen(_rpen(ink, 3.6))
    p.drawLine(QPointF(24, 13), QPointF(24, 35))
    p.drawLine(QPointF(13, 24), QPointF(35, 24))
    p.restore()


def _overflow_h(p, ink):
    # Double chevron «»»: the toolbar's hidden tools, on a horizontal bar.
    pen = _Pen(_accent(), 3.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    for x in (10, 24):
        p.drawLine(QPointF(x, 14), QPointF(x + 10, 24))
        p.drawLine(QPointF(x + 10, 24), QPointF(x, 34))
    p.restore()


def _overflow_v(p, ink):
    # The same, pointing down, for a vertical bar.
    pen = _Pen(_accent(), 3.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    for y in (10, 24):
        p.drawLine(QPointF(14, y), QPointF(24, y + 10))
        p.drawLine(QPointF(24, y + 10), QPointF(34, y))
    p.restore()


def _side_expand(p, ink):
    pen = _Pen(ink, 3.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    p.drawLine(QPointF(29, 13), QPointF(18, 24))
    p.drawLine(QPointF(18, 24), QPointF(29, 35))
    p.restore()


def _rpen(color, width: float) -> QPen:
    q = _Pen(color, width)
    q.setCapStyle(Qt.RoundCap)
    q.setJoinStyle(Qt.RoundJoin)
    return q


def _disc(cx: float, cy: float, r: float) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(QPointF(cx, cy), r, r)
    return path


def _position_camera(p, ink):
    # Position Camera: a small camera, its lens in the accent, and under it
    # an accent marker pointing down -- the camera goes where you click.
    top = QPainterPath()
    top.moveTo(15, 12)
    top.lineTo(18, 7)
    top.lineTo(28, 7)
    top.lineTo(31, 12)
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawPath(top)
    body = QPainterPath()
    body.addRoundedRect(QRectF(7, 12, 32, 21), 3.5, 3.5)
    p.setPen(_rpen(ink, 2.8))
    p.drawPath(body)
    acc = _accent()
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 210))
    p.drawEllipse(QPointF(23, 22.5), 6.2, 6.2)
    p.setPen(Qt.NoPen)
    p.setBrush(acc)
    p.drawPolygon(QPolygonF([QPointF(18, 37), QPointF(28, 37),
                             QPointF(23, 44)]))


def _camera_settings(p, ink):
    # Camera Settings: the camera body with its lens in the accent, and
    # under it two slider lines with their knobs — the camera by numbers.
    top = QPainterPath()
    top.moveTo(15, 9)
    top.lineTo(18, 4)
    top.lineTo(28, 4)
    top.lineTo(31, 9)
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawPath(top)
    body = QPainterPath()
    body.addRoundedRect(QRectF(7, 9, 32, 19), 3.5, 3.5)
    p.setPen(_rpen(ink, 2.8))
    p.drawPath(body)
    acc = _accent()
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 210))
    p.drawEllipse(QPointF(23, 18.5), 5.6, 5.6)
    p.setPen(_rpen(ink, 2.4))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(7, 35), QPointF(39, 35))
    p.drawLine(QPointF(7, 42), QPointF(39, 42))
    p.setPen(Qt.NoPen)
    p.setBrush(acc)
    p.drawEllipse(QPointF(15, 35), 3.4, 3.4)
    p.drawEllipse(QPointF(30, 42), 3.4, 3.4)


def _photo_frame(p, ink) -> None:
    """Camera from Photo's photo: the frame of Image's icon, a little
    larger, in the tools' ink."""
    p.save()
    p.setPen(_rpen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(5, 8, 38, 32), 3.0, 3.0)
    p.restore()


#: The building in the photo: a box seen corner-on, as in Two-Point
#: Perspective — (top, bottom) of its left, front and right edges.
_PHOTO_BOX = ((QPointF(12, 19), QPointF(12, 31)),
              (QPointF(24, 14), QPointF(24, 35)),
              (QPointF(36, 19), QPointF(36, 31)))


def _photo_match(p, ink):
    # Camera from Photo: a photo of a building corner, drawn as Two-Point
    # Perspective draws its box — the picture the camera is found from.
    _photo_frame(p, ink)
    p.save()
    p.setPen(_rpen(ink, 2.4))
    _box(p, ink, *_PHOTO_BOX)
    p.restore()


def _photo_lines(p, ink):
    # Edit the lines: the corner's edges only, each run on (thin) toward
    # where it vanishes, with the accent handles the user drags.
    _photo_frame(p, ink)
    (lt, lb), (ft, fb), (rt, rb) = _PHOTO_BOX
    p.save()
    faint = QColor(ink)
    faint.setAlpha(140)
    p.setPen(_rpen(faint, 1.4))
    for a, b in ((ft, lt), (fb, lb), (ft, rt), (fb, rb)):
        far = QPointF(b.x() + (b.x() - a.x()) * 0.45,
                      b.y() + (b.y() - a.y()) * 0.45)
        p.drawLine(b, far)
    p.setPen(_rpen(ink, 2.4))
    for a, b in ((ft, lt), (fb, lb), (ft, rt), (fb, rb), (ft, fb)):
        p.drawLine(a, b)
    p.restore()
    for pt in (lt, lb, rt, rb):
        _dot(p, pt.x(), pt.y(), r=2.8)


def _photo_new(p, ink):
    # A new photo: the sign at its full size, as its three siblings, and
    # the «+» on its plate over the frame's corner.
    _photo_match(p, ink)
    _badge_plate(p)
    _badge_plus(p, ink)


def _photo_reset(p, ink):
    # Reset the lines: the lines at their full size, and Undo's arrow on
    # its plate over the frame's corner.
    _photo_lines(p, ink)
    _badge_back(p, ink)


def _walk(p, ink):
    # Walk: two footprints stepping forward up the icon, the leading one in
    # the accent — the camera advances as you walk.
    def foot(cx, cy, angle, colour):
        p.save()
        p.translate(cx, cy)
        p.rotate(angle)
        p.setPen(Qt.NoPen)
        p.setBrush(colour)
        p.drawEllipse(QRectF(-5.5, -10.0, 11.0, 15.0))     # sole
        p.drawEllipse(QRectF(-4.2, 7.0, 8.4, 7.0))         # heel
        p.restore()
    foot(15.5, 30.0, -14, QBrush(ink))
    foot(32.0, 17.0, -14, _accent())


def _look_around(p, ink):
    # Look Around: a head seen from above with its view cone, and a curved
    # arrow sweeping round it — the view turns, the eye stays put.
    acc = _accent()
    cx, cy = 24.0, 30.0
    cone = QPolygonF([QPointF(cx, cy), QPointF(cx - 12, 9), QPointF(cx + 12, 9)])
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 120))
    p.drawPolygon(cone)
    p.restore()
    p.setPen(_rpen(ink, 2.8))
    p.setBrush(Qt.NoBrush)
    p.drawPath(_disc(cx, cy, 6.0))                       # the head
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawPath(_disc(cx, cy - 6.5, 2.2))                 # the nose: facing up
    p.restore()
    arc = QRectF(cx - 14, cy - 14, 28, 28)
    p.save()
    p.setPen(_rpen(acc, 2.8))
    p.drawArc(arc, 200 * 16, 140 * 16)                    # the sweep below
    end = math.radians(340)
    tip = QPointF(cx + 14 * math.cos(end), cy - 14 * math.sin(end))
    p.setPen(Qt.NoPen)
    p.setBrush(acc)
    p.drawPolygon(QPolygonF([tip + QPointF(-1.5, -5.5), tip + QPointF(4.5, 1.5),
                             tip + QPointF(-4.5, 2.5)]))
    p.restore()


# ---- Solid Tools: two overlapping discs ------------------------------------
# Each boolean is the Venn picture of its result: two discs, the part the
# result KEEPS filled in the accent with an ink outline, what goes away as a
# faint dashed outline.
_DA = (18.0, 20.0, 12.5)          # first solid: centre x, y, radius
_DB = (30.0, 28.0, 12.5)          # second solid


def _solid_path(*discs):
    path = QPainterPath()
    for cx, cy, r in discs:
        path.addEllipse(QPointF(cx, cy), r, r)
    return path


def _solid_keep(p, ink, path, alpha: int = 150):
    acc = _accent()
    p.save()
    pen = _Pen(ink, 2.6)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), alpha))
    p.drawPath(path)
    p.restore()


def _dotted(ink, width: float) -> QPen:
    """A faint dashed outline: the part of a solid the result drops."""
    faint = QColor(ink)
    faint.setAlpha(140)
    pen = _Pen(faint, width, Qt.DashLine)
    pen.setCapStyle(Qt.FlatCap)
    return pen


def _solid_gone(p, ink, path):
    p.save()
    p.setPen(_dotted(ink, 1.8))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.restore()


def _solid_outer_shell(p, ink):
    # Outer shell: only the outside skin survives — the union's outline,
    # drawn heavy, over a light fill.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_keep(p, ink, a.united(b), 70)
    p.save()
    p.setPen(_Pen(ink, 3.6))
    p.setBrush(Qt.NoBrush)
    p.drawPath(a.united(b))
    p.restore()


def _solid_union(p, ink):
    # Union: one solid from both, the overlap included.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_keep(p, ink, a.united(b), 150)
    _solid_gone(p, ink, a.intersected(b))


def _solid_subtract(p, ink):
    # Subtract: the first solid carves itself out of the second and goes.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_gone(p, ink, a)
    _solid_keep(p, ink, b.subtracted(a))


def _solid_trim(p, ink):
    # Trim: like Subtract, but the first solid stays.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_keep(p, ink, a, 90)
    _solid_keep(p, ink, b.subtracted(a))


def _solid_intersect(p, ink):
    # Intersect: only the lens both share remains.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_gone(p, ink, a)
    _solid_gone(p, ink, b)
    _solid_keep(p, ink, a.intersected(b))


def _solid_split(p, ink):
    # Split: three separate solids — each side and the shared lens.
    a, b = _solid_path(_DA), _solid_path(_DB)
    _solid_keep(p, ink, a.subtracted(b), 60)
    _solid_keep(p, ink, b.subtracted(a), 60)
    _solid_keep(p, ink, a.intersected(b), 200)


def _solid_split_plane(p, ink):
    # Split with Plane: one solid in two halves, drawn a little apart
    # either side of the cutting plane, seen edge-on as a dashed line.
    disc = _solid_path((24.0, 24.0, 15.0))
    gap = 2.2                       # each half moves this far off the line
    for side, corner, alpha in ((1, QPointF(52, 52), 150),
                                (-1, QPointF(-4, -4), 70)):
        half = QPainterPath()
        half.addPolygon(QPolygonF([QPointF(-4, 52), QPointF(52, -4),
                                   corner]))
        half.closeSubpath()
        piece = disc.intersected(half).translated(gap * side, gap * side)
        _solid_keep(p, ink, piece, alpha)
    p.save()
    p.setPen(_dotted(ink, 2.0))
    p.drawLine(QPointF(5, 43), QPointF(43, 5))
    p.restore()


def _solid_live_ghost(p, path):
    # The live piece, on every Live Booleans icon: still there, hidden,
    # acting — a dashed outline in the accent, not the faint ink of what a
    # plain boolean throws away.
    pen = _Pen(_accent(), 2.2, Qt.DashLine)
    pen.setCapStyle(Qt.FlatCap)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.restore()


#: The Live Booleans draw another picture than the plain ones (two discs
#: in a Venn): an OBJECT, a block like a wall, and the round PIECE that
#: keeps acting on it, dashed in the accent. The block and the piece read
#: as «this thing, and what works on it», not as two equal solids.
def _live_body():
    from PySide6.QtCore import QRectF
    body = QPainterPath()
    body.addRect(QRectF(5.0, 17.0, 30.0, 26.0))
    return body


def _live_piece():
    return _solid_path((33.0, 16.0, 11.5))


def _solid_live_union(p, ink):
    # Live Union: the piece grows out of the block, one with it.
    body, piece = _live_body(), _live_piece()
    _solid_keep(p, ink, body.united(piece), 150)
    _solid_live_ghost(p, piece)


def _solid_live_cut(p, ink):
    # Live Subtract: the piece takes a round bite out of the block's edge.
    body, piece = _live_body(), _live_piece()
    _solid_keep(p, ink, body.subtracted(piece), 150)
    _solid_live_ghost(p, piece)


def _solid_live_intersect(p, ink):
    # Live Intersect: of the block, only what the piece covers stays.
    body, piece = _live_body(), _live_piece()
    _solid_gone(p, ink, body)
    _solid_keep(p, ink, body.intersected(piece), 170)
    _solid_live_ghost(p, piece)


def _live_opening(p, ink):
    # Opening: a wall with an opening drawn in it, and the box that keeps
    # cutting it as a live ghost (the accent dashes of the Live Booleans)
    # standing a little proud of the hole.
    from PySide6.QtCore import QRectF
    wall = QPainterPath()
    wall.addRect(QRectF(6.0, 10.0, 36.0, 28.0))
    hole = QPainterPath()
    hole.addRect(QRectF(17.0, 17.0, 14.0, 14.0))
    _solid_keep(p, ink, wall.subtracted(hole))
    ghost = QPainterPath()
    ghost.addRect(QRectF(14.0, 14.0, 20.0, 20.0))
    _solid_live_ghost(p, ghost)


def _live_edit_piece(p, ink):
    # Edit Piece: the live ghost, and a pencil going into it.
    a = _solid_path((20.0, 22.0, 13.0))
    _solid_live_ghost(p, a)
    p.save()
    p.setPen(_Pen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    pencil = QPainterPath()
    pencil.moveTo(41.0, 9.0)
    pencil.lineTo(45.0, 13.0)
    pencil.lineTo(28.0, 30.0)
    pencil.lineTo(23.0, 31.0)
    pencil.lineTo(24.0, 26.0)
    pencil.closeSubpath()
    p.drawPath(pencil)
    p.restore()


def _live_take_out(p, ink):
    # Take Out: the object whole again, and the piece out of it, solid
    # now, with the way it went.
    body = _live_body()
    _solid_keep(p, ink, body, 150)
    piece = QPainterPath()
    piece.addEllipse(QPointF(37.0, 10.0), 8.0, 8.0)
    p.save()
    p.setPen(_Pen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawPath(piece)
    p.setPen(_Pen(_accent(), 2.4))
    p.drawLine(QPointF(17.0, 30.0), QPointF(28.0, 19.5))
    p.drawLine(QPointF(28.0, 19.5), QPointF(21.5, 20.0))
    p.drawLine(QPointF(28.0, 19.5), QPointF(27.5, 26.0))
    p.restore()


def _live_apply(p, ink):
    # Apply: the bite stays in the block for good — no piece any more —
    # and a tick.
    body, piece = _live_body(), _live_piece()
    _solid_keep(p, ink, body.subtracted(piece), 150)
    p.save()
    pen = _Pen(_accent(), 3.0)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QPointF(26.0, 13.0), QPointF(32.0, 19.0),
                    QPointF(44.0, 5.0)])
    p.restore()


def _live_remove(p, ink):
    # Remove: everything as it was before — the block whole and the piece
    # where it stood, a plain solid outline: nothing live left. (Take Out
    # shows ONE piece leaving, with its arrow.)
    _solid_keep(p, ink, _live_body(), 150)
    p.save()
    p.setPen(_Pen(ink, 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawPath(_live_piece())
    p.restore()


_SOLID_ICONS = {
    "outer_shell": _solid_outer_shell, "solid_union": _solid_union,
    "solid_subtract": _solid_subtract, "solid_trim": _solid_trim,
    "solid_intersect": _solid_intersect, "solid_split": _solid_split,
    "solid_split_plane": _solid_split_plane,
    "solid_live_union": _solid_live_union,
    "solid_live_cut": _solid_live_cut,
    "solid_live_intersect": _solid_live_intersect,
}


def solid_cursor(state: str, op: str | None = None):
    """The Solid Tools pointer: an arrow with a grey «×» badge over anything
    that is not a solid, and a «1» or «2» on an accent disc over a solid,
    for the pick it will be. Live Boolean adds its operation (``op``) as a
    small + − ∩ mark at the top right."""
    from PySide6.QtGui import QCursor, QPainterPath, QPixmap
    key = ("solid", state, op)
    cached = _cursor_cache.get(key)
    if cached is not None:
        return cached
    size = 32
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    arrow = QPainterPath()
    arrow.moveTo(1, 1)
    arrow.lineTo(1, 17)
    arrow.lineTo(5, 13)
    arrow.lineTo(8, 20)
    arrow.lineTo(10.5, 19)
    arrow.lineTo(7.5, 12)
    arrow.lineTo(13, 12)
    arrow.closeSubpath()
    p.setPen(_Pen(Qt.white, 1.2))
    p.setBrush(Qt.black)
    p.drawPath(arrow)
    c = QPointF(22, 22)
    if state == "no":
        p.setPen(_Pen(Qt.white, 1.2))
        p.setBrush(QColor(90, 94, 102))
        p.drawRoundedRect(QRectF(15, 15, 14, 14), 3, 3)
        p.setPen(_Pen(Qt.white, 2.2))
        p.drawLine(QPointF(18.5, 18.5), QPointF(25.5, 25.5))
        p.drawLine(QPointF(25.5, 18.5), QPointF(18.5, 25.5))
    else:
        p.setPen(_Pen(Qt.white, 1.2))
        p.setBrush(_accent())
        p.drawEllipse(c, 7.5, 7.5)
        p.setPen(Qt.white)
        font = p.font()
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(14.5, 14.5, 15, 15), Qt.AlignCenter, state)
    if op is not None:
        _op_mark(p, op)
    p.end()
    cur = QCursor(pm, 1, 1)
    _cursor_cache[key] = cur
    return cur


def _op_mark(p, op: str) -> None:
    """The + − ∩ of a live boolean on a dark tile, drawn as strokes (a font
    glyph blurs at this size): top right of a 32 px pointer."""
    p.save()
    p.setPen(_Pen(Qt.white, 1.0))
    p.setBrush(QColor(40, 44, 52))
    p.drawRoundedRect(QRectF(17, 1, 12, 12), 3, 3)
    pen = _Pen(Qt.white, 1.8)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if op == "intersect":
        arch = QPainterPath()
        arch.moveTo(19.8, 10.5)
        arch.lineTo(19.8, 7.0)
        arch.arcTo(QRectF(19.8, 3.8, 6.4, 6.4), 180.0, -180.0)
        arch.lineTo(26.2, 10.5)
        p.drawPath(arch)
    else:
        p.drawLine(QPointF(19.5, 7.0), QPointF(26.5, 7.0))
        if op == "union":
            p.drawLine(QPointF(23.0, 3.5), QPointF(23.0, 10.5))
    p.restore()


def _first_person(p, ink):
    # First Person: the W/A/S/D keycaps as a game shows them, an inverted
    # T, with W — walk forward — in the accent. Big caps and no legends:
    # letters and anything smaller blur away at 24 px.
    size, gap = 13.5, 2.5
    x0 = 24.0 - size * 1.5 - gap
    top = 24.0 - size - gap / 2.0
    bottom = top + size + gap
    caps = [(x0 + size + gap, top, True),
            (x0, bottom, False), (x0 + size + gap, bottom, False),
            (x0 + 2 * (size + gap), bottom, False)]
    for x, y, lead in caps:
        cap = QPainterPath()
        cap.addRoundedRect(QRectF(x, y, size, size), 3.0, 3.0)
        p.setPen(_rpen(ink, 2.4))
        p.setBrush(_accent() if lead else Qt.NoBrush)
        p.drawPath(cap)


# ---- Side panels (the tabs of the trays) ---------------------------------------
# A tray tab shows only its icon (the name is its tooltip and heads the
# panel): one plain picture per panel, in the tools' ink and accent.

def _panel_variables(p, ink):
    # A named measurement: an «x» over a dimension line, whose two ends
    # are the accent dots — the name stands for that length.
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(18, 10), QPointF(30, 24))
    p.drawLine(QPointF(30, 10), QPointF(18, 24))
    p.drawLine(QPointF(9, 34), QPointF(39, 34))
    p.drawLine(QPointF(9, 29), QPointF(9, 39))
    p.drawLine(QPointF(39, 29), QPointF(39, 39))
    _dot(p, 9, 34, 3.4)
    _dot(p, 39, 34, 3.4)


def _panel_properties(p, ink):
    # A sheet of settings: three sliders, their knobs in the accent.
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(9, 8, 30, 32), 4, 4)
    for y, knob in ((17, 28), (24, 19), (31, 31)):
        p.drawLine(QPointF(15, y), QPointF(33, y))
        _dot(p, knob, y, 3.4)


def _panel_bim(p, ink):
    # A building: walls under a pitched roof, a window in the accent and
    # the door — the model as building elements.
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(10, 39), QPointF(10, 19),
                             QPointF(24, 9), QPointF(38, 19),
                             QPointF(38, 39)]))
    _accent_fill(p, QRectF(15, 22, 8, 7), 200)
    p.drawRect(QRectF(15, 22, 8, 7))
    p.drawRect(QRectF(27, 27, 7, 12))


def _panel_terrain(p, ink):
    # Two peaks on the ground line, the far one in the accent.
    far = QPolygonF([QPointF(20, 38), QPointF(31, 15), QPointF(41, 38)])
    _accent_fill(p, far, 150)
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(far)
    near = QPolygonF([QPointF(7, 38), QPointF(18, 20), QPointF(29, 38)])
    p.setBrush(QApplication.palette().base().color())
    p.drawPolygon(near)
    p.drawLine(QPointF(6, 38.5), QPointF(42, 38.5))


def _panel_browser(p, ink):
    # A tree: the root, its branches and two children, one in the accent
    # (the selected row).
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(14, 17), QPointF(14, 34))
    p.drawLine(QPointF(14, 23), QPointF(22, 23))
    p.drawLine(QPointF(14, 34), QPointF(22, 34))
    p.drawRoundedRect(QRectF(9, 8, 10, 9), 2, 2)
    p.drawRoundedRect(QRectF(22, 19, 17, 8), 2, 2)
    p.setBrush(_accent())
    p.drawRoundedRect(QRectF(22, 30, 17, 8), 2, 2)


def _sparkle(p, cx, cy, r, inner):
    path = QPainterPath()
    for i in range(8):
        a = math.pi / 4 * i - math.pi / 2
        d = r if i % 2 == 0 else inner
        pt = QPointF(cx + d * math.cos(a), cy + d * math.sin(a))
        path.moveTo(pt) if i == 0 else path.lineTo(pt)
    path.closeSubpath()
    p.drawPath(path)


def _panel_ai(p, ink):
    # Two sparkles: the big one in ink, the small one in the accent.
    p.setBrush(Qt.NoBrush)
    _sparkle(p, 20, 27, 13, 4)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    _sparkle(p, 35, 13, 7, 2.4)
    p.restore()


def _panel_render(p, ink):
    # A lit sphere: its shade in the accent, the light shining from the
    # upper right.
    shade = QPainterPath()
    shade.addEllipse(QPointF(20, 28), 12, 12)
    lit = QPainterPath()
    lit.addEllipse(QPointF(16, 24), 11, 11)
    _accent_fill(p, shade.subtracted(lit).toFillPolygon(), 170)
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(20, 28), 12, 12)
    p.drawEllipse(QPointF(37, 11), 3, 3)
    for deg in (-135, -90, -45, 0, 45):
        a = math.radians(deg)
        dx, dy = math.cos(a), math.sin(a)
        p.drawLine(QPointF(37 + 6 * dx, 11 + 6 * dy),
                   QPointF(37 + 8.5 * dx, 11 + 8.5 * dy))


def _panel_live(p, ink):
    # Sharing live: a dot in the accent sending waves to both sides.
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawEllipse(QPointF(24, 24), 4.5, 4.5)
    p.restore()
    p.setBrush(Qt.NoBrush)
    for r in (10.5, 18.0):
        box = QRectF(24 - r, 24 - r, 2 * r, 2 * r)
        p.drawArc(box, -40 * 16, 80 * 16)            # to the right
        p.drawArc(box, 140 * 16, 80 * 16)            # to the left


def _hard_hat_head(p, ink, cx, cy):
    """A head with a hard hat on it, for the walkthrough's figures: the
    head a disc, the hat a dome with a brim over it."""
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(ink))
    p.drawPath(_disc(cx, cy, 3.4))
    dome = QPainterPath()
    dome.moveTo(cx - 5.0, cy - 2.2)
    dome.arcTo(QRectF(cx - 5.0, cy - 7.6, 10.0, 10.8), 180.0, -180.0)
    dome.closeSubpath()
    p.drawPath(dome)
    p.restore()
    p.setPen(_rpen(ink, 2.2))
    p.drawLine(QPointF(cx - 6.8, cy - 2.2), QPointF(cx + 6.8, cy - 2.2))


def _walkthrough_play(p, ink):
    # Walkthrough ▸ Play: our engineer in his hard hat, striding, and a play
    # triangle in the accent — start walking through the model.
    _hard_hat_head(p, ink, 18.0, 11.0)
    p.setPen(_rpen(ink, 3.0))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(18.0, 17.0), QPointF(16.5, 28.0))        # body
    p.drawPolyline([QPointF(11.0, 26.0), QPointF(14.0, 20.0),
                    QPointF(18.0, 18.5)])                       # arm back
    p.drawPolyline([QPointF(18.0, 18.5), QPointF(22.0, 22.0),
                    QPointF(25.0, 25.5)])                       # arm forward
    p.drawPolyline([QPointF(16.5, 28.0), QPointF(12.0, 34.0),
                    QPointF(9.5, 41.0)])                        # leg back
    p.drawPolyline([QPointF(16.5, 28.0), QPointF(21.0, 34.0),
                    QPointF(21.5, 41.0)])                       # leg forward
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawPolygon(QPolygonF([QPointF(29.0, 26.0), QPointF(29.0, 42.0),
                             QPointF(42.0, 34.0)]))
    p.restore()


def _walkthrough_sit(p, ink):
    # Walkthrough ▸ Sit / stand: the engineer seated on a chair drawn in the
    # accent.
    _hard_hat_head(p, ink, 20.0, 10.0)
    p.setPen(_rpen(ink, 3.0))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(19.0, 16.0), QPointF(18.0, 28.0))        # back
    p.drawPolyline([QPointF(19.0, 18.0), QPointF(24.0, 23.0),
                    QPointF(29.0, 23.0)])                       # arm
    p.drawPolyline([QPointF(18.0, 28.0), QPointF(29.0, 28.0),
                    QPointF(30.0, 39.0), QPointF(33.5, 39.0)])  # leg
    p.setPen(_rpen(_accent(), 3.0))
    p.drawLine(QPointF(12.5, 32.0), QPointF(31.0, 32.0))        # seat
    p.drawLine(QPointF(13.5, 32.0), QPointF(13.5, 42.0))
    p.drawLine(QPointF(29.0, 32.0), QPointF(29.0, 42.0))
    p.drawLine(QPointF(12.5, 32.0), QPointF(12.5, 17.0))        # chair back


def _walkthrough_exit(p, ink):
    # Walkthrough ▸ Leave: an open door and an accent arrow going out of it.
    p.setPen(_rpen(ink, 3.0))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline([QPointF(27.0, 15.0), QPointF(27.0, 8.0),
                    QPointF(9.0, 8.0), QPointF(9.0, 40.0),
                    QPointF(27.0, 40.0), QPointF(27.0, 33.0)])  # the frame
    leaf = QPolygonF([QPointF(9.0, 8.0), QPointF(19.0, 12.0),
                      QPointF(19.0, 44.0), QPointF(9.0, 40.0)])
    p.drawPolygon(leaf)                                         # the door
    p.setPen(_rpen(_accent(), 3.2))
    p.drawLine(QPointF(23.0, 24.0), QPointF(40.0, 24.0))
    p.drawPolyline([QPointF(34.0, 18.0), QPointF(40.5, 24.0),
                    QPointF(34.0, 30.0)])


def _accent_line(p, width: float = 3.0) -> None:
    pen = _Pen(_accent(), width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)


# What «Material for the render» previews a material on: the shape in ink,
# what tells it apart in the accent.

def _shape_ball(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(24, 24), 16, 16)
    _accent_line(p)
    p.drawArc(QRectF(14.5, 14.5, 19, 19), 100 * 16, 70 * 16)


def _shape_cube(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(24, 7), QPointF(39, 15), QPointF(39, 32),
                             QPointF(24, 41), QPointF(9, 32),
                             QPointF(9, 15)]))
    _accent_line(p)
    p.drawPolyline([QPointF(9, 15), QPointF(24, 23), QPointF(39, 15)])
    p.drawLine(QPointF(24, 23), QPointF(24, 41))


def _shape_corner(p, ink):
    # The cube from so close that only a corner of it fits.
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(8, 8, 32, 32), 5, 5)
    _accent_line(p)
    p.drawPolyline([QPointF(8, 15), QPointF(24, 24), QPointF(40, 15)])
    p.drawLine(QPointF(24, 24), QPointF(24, 40))


def _shape_cloth(p, ink):
    # A square cloth on a ball: two of its corners hang, and the ball shows
    # between them.
    cloth = QPainterPath(QPointF(9, 40))
    cloth.cubicTo(8, 30, 9, 9, 24, 9)
    cloth.cubicTo(39, 9, 40, 30, 39, 40)
    cloth.quadTo(35, 33, 31, 28)
    cloth.quadTo(24, 24, 17, 28)
    cloth.quadTo(13, 33, 9, 40)
    p.setBrush(Qt.NoBrush)
    p.drawPath(cloth)
    _accent_line(p)
    p.drawArc(QRectF(15, 18, 18, 18), -10 * 16, -160 * 16)


def _shape_floor(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(16, 18), QPointF(32, 18),
                             QPointF(43, 38), QPointF(5, 38)]))
    p.drawLine(QPointF(24, 18), QPointF(24, 38))
    p.drawLine(QPointF(11.6, 26), QPointF(36.4, 26))
    _accent_line(p)
    p.drawLine(QPointF(5, 11), QPointF(43, 11))


def _shape_room(p, ink):
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(7, 9, 34, 30))
    p.drawLine(QPointF(7, 39), QPointF(18, 29))
    p.drawLine(QPointF(18, 9), QPointF(18, 29))
    p.drawLine(QPointF(18, 29), QPointF(41, 29))
    _accent_line(p)
    p.drawRect(QRectF(25, 15, 10, 8))


def _panel_solid_inspector(p, ink):
    # A box looked at closely: the magnifier over its corner.
    _box(p, ink,
         (QPointF(7, 16), QPointF(7, 31)),
         (QPointF(18, 21), QPointF(18, 36)),
         (QPointF(29, 16), QPointF(29, 31)),
         top=QPointF(18, 11))
    p.setBrush(QApplication.palette().base().color())
    p.drawEllipse(QPointF(31, 31), 7, 7)
    _magnifier(p, ink, 31, 31, 7)


def _panel_options(p, ink):
    # A gear of eight teeth, its hub in the accent: options, not a tab.
    import math
    teeth = 8
    points = []
    for i in range(teeth):
        mid = 2 * math.pi * i / teeth
        for off, radius in ((-0.30, 13.5), (-0.17, 19.0), (0.17, 19.0),
                            (0.30, 13.5)):
            points.append(QPointF(24 + radius * math.cos(mid + off),
                                  24 + radius * math.sin(mid + off)))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF(points))
    _dot(p, 24, 24, 5.0)


def _keyboard(p, ink):
    # A keyboard seen from above: three rows of keys, the space bar in the
    # accent (Preferences ▸ Keyboard, Marco 18-12: no letter «T»).
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(5, 13, 38, 23), 3.5, 3.5)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    for row, (y, x0, n) in enumerate(((17.5, 9.5, 6), (22.5, 11.5, 5))):
        for i in range(n):
            p.drawRoundedRect(QRectF(x0 + i * 5.2, y, 3.4, 3.0), 0.8, 0.8)
    p.setBrush(_accent())
    p.drawRoundedRect(QRectF(14, 28.5, 20, 3.4), 1.0, 1.0)
    p.restore()


def _gamepad(p, ink):
    # A game pad: the body with its two grips, the cross on the left and the
    # buttons on the right in the accent (Preferences ▸ Gamepad).
    from PySide6.QtGui import QPainterPath
    body = QPainterPath()
    body.moveTo(14, 14)
    body.lineTo(34, 14)
    body.cubicTo(41, 14, 45, 22, 45, 30)
    body.cubicTo(45, 36, 41, 38, 37, 35)
    body.lineTo(32, 30)
    body.lineTo(16, 30)
    body.lineTo(11, 35)
    body.cubicTo(7, 38, 3, 36, 3, 30)
    body.cubicTo(3, 22, 7, 14, 14, 14)
    body.closeSubpath()
    p.setBrush(Qt.NoBrush)
    p.drawPath(body)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawRect(QRectF(10.5, 20.5, 8, 2.6))      # the cross
    p.drawRect(QRectF(13.2, 17.8, 2.6, 8))
    p.setBrush(_accent())
    for x, y in ((34, 19.5), (34, 25.5), (31, 22.5), (37, 22.5)):
        p.drawEllipse(QPointF(x, y), 1.7, 1.7)
    p.restore()


def _panel_levels(p, ink):
    # A building cut through: floor slabs on columns, the level marker
    # pointing at the middle floor.
    p.setBrush(Qt.NoBrush)
    for y in (9, 21, 33):
        p.drawRect(QRectF(7, y, 26, 4))
    for x in (11, 29):
        p.drawLine(QPointF(x, 13), QPointF(x, 21))
        p.drawLine(QPointF(x, 25), QPointF(x, 33))
    mark = QPolygonF([QPointF(36, 23), QPointF(42, 19), QPointF(42, 27)])
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawPolygon(mark)
    p.restore()


def _sheet_layout(p, ink):
    # A sheet: its drawing frame, a view inside, the title block in the
    # accent at the bottom right (the composer's Layout tab).
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(6, 9, 36, 30))
    p.drawRect(QRectF(10, 13, 20, 16))
    p.drawPolyline(QPolygonF([QPointF(12, 26), QPointF(18, 19),
                              QPointF(22, 23), QPointF(28, 16)]))
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawRect(QRectF(31, 31, 9, 6))
    p.restore()


def _sheet_items(p, ink):
    # The sheet's elements as a list: a mark and a line per row, the
    # picked row in the accent (the composer's Items tab).
    p.setBrush(Qt.NoBrush)
    for y in (11, 24):
        p.drawRect(QRectF(8, y - 3, 7, 7))
        p.drawLine(QPointF(19, y + 0.5), QPointF(40, y + 0.5))
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawRect(QRectF(8, 34, 7, 7))
    p.restore()
    p.drawLine(QPointF(19, 37.5), QPointF(40, 37.5))


def _sheet_views(p, ink):
    # Two sheets, the front one showing a view (the composer's Views and
    # sheets tab); the view's sun in the accent.
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(12, 10), QPointF(12, 6),
                              QPointF(42, 6), QPointF(42, 32),
                              QPointF(38, 32)]))
    p.drawRect(QRectF(6, 12, 32, 30))
    p.drawPolyline(QPolygonF([QPointF(9, 37), QPointF(17, 27),
                              QPointF(23, 33), QPointF(35, 21)]))
    _dot(p, 15, 19, 3.0)


def _sheet_pages(p, ink):
    # A PDF reader's pages panel: a column of small pages, the open one in
    # the accent, beside the page itself (the composer's Sheets tab).
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(6, 6, 11, 9))
    p.drawRect(QRectF(6, 33, 11, 9))
    p.drawRect(QRectF(22, 6, 20, 36))
    p.drawLine(QPointF(26, 34.5), QPointF(38, 34.5))
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(_accent())
    p.drawRect(QRectF(6, 19.5, 11, 9))
    p.restore()


def _face_mode(p, ink, mode):
    top = [QPointF(24, 5), QPointF(43, 15), QPointF(24, 25), QPointF(5, 15)]
    left = [QPointF(5, 15), QPointF(24, 25), QPointF(24, 43), QPointF(5, 33)]
    right = [QPointF(24, 25), QPointF(43, 15), QPointF(43, 33), QPointF(24, 43)]
    p.setPen(_rpen(ink, 2))
    for index, points in enumerate((top, left, right)):
        fill = QColor(_accent() if mode in ("textures", "shaded") else ink)
        fill.setAlpha(35 if mode == "xray" else (55 + index * 35))
        p.setBrush(Qt.NoBrush if mode == "wireframe" else fill)
        p.drawPolygon(QPolygonF(points))
        if mode == "monochrome":
            # A neutral triangle and an accent triangle on each whole face.
            p.setPen(Qt.NoPen)
            p.setBrush(_accent())
            p.drawPolygon(QPolygonF([points[0], points[2], points[3]]))
            p.setPen(_rpen(ink, 2))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(QPolygonF(points))
    if mode in ("wireframe", "xray"):
        pen = _rpen(ink, 1.4)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        for point in (top[0], left[3], right[2]):
            p.drawLine(QPointF(24, 23), point)
    if mode == "textures":
        p.setPen(_rpen(ink, 1.4))
        for y in (23, 29, 35):
            p.drawLine(QPointF(27, y + 5), QPointF(40, y - 2))
    if mode == "monochrome":
        p.setPen(_rpen(ink, 1.5))
        for face in (top, left, right):
            p.drawLine(face[0], face[2])


def _edge_cap(p, ink, mode):
    p.setPen(_rpen(ink, 1.5))
    for x in (12, 36):
        p.drawLine(QPointF(x, 8), QPointF(x, 40))
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    overhang = (4 if mode == 2 else 6) if mode >= 2 else 0
    rect = QRectF(12 - overhang, 18, 24 + 2 * overhang, 12)
    if mode % 2:
        p.drawRoundedRect(rect, 6, 6)
    else:
        p.drawRect(rect)


def _edge_endpoint(p, ink, mode):
    p.setPen(_rpen(ink, 3))
    p.drawLine(QPointF(10, 24), QPointF(40, 24))
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    if mode == 0:
        p.drawRect(QRectF(10, 19, 14, 10))
    elif mode == 1:
        p.drawEllipse(QPointF(16, 24), 8, 8)
    elif mode == 2:
        p.drawRect(QRectF(8, 16, 16, 16))
    else:
        p.drawPolygon(QPolygonF([QPointF(16, 15), QPointF(7, 32), QPointF(25, 32)]))


def _interact(p, ink):
    # Pointing finger, with a small accent marking the click.
    path = QPainterPath()
    path.moveTo(17, 39)
    path.lineTo(10, 27)
    path.quadTo(8, 22, 12, 22)
    path.lineTo(18, 27)
    path.lineTo(18, 12)
    path.quadTo(18, 7, 23, 10)
    path.lineTo(23, 23)
    path.quadTo(27, 18, 29, 24)
    path.quadTo(34, 21, 35, 27)
    path.quadTo(40, 25, 39, 32)
    path.lineTo(35, 40)
    path.closeSubpath()
    p.drawPath(path)
    p.save()
    p.setPen(_Pen(_accent(), 2.5))
    p.drawLine(QPointF(21, 2), QPointF(21, 5))
    p.drawLine(QPointF(11, 7), QPointF(14, 10))
    p.drawLine(QPointF(29, 7), QPointF(27, 10))
    p.restore()


def _hand_double(p, ink):
    """Double stroke: a freehand line gone over again, a little off."""
    for width, alpha, shift, bow in ((2.2, 255, 0.0, -3.0), (1.4, 130, 4.0, 2.5)):
        color = QColor(ink)
        color.setAlpha(alpha)
        p.setPen(_rpen(color, width))
        p.setBrush(Qt.NoBrush)
        path = QPainterPath(QPointF(6, 30 + shift))
        path.quadTo(QPointF(24, 22 + shift + bow), QPointF(43, 18 + shift))
        p.drawPath(path)


def _hand_sketch(p, ink):
    """Sketch: two loose strokes meeting in a corner, each running past it."""
    p.setPen(_rpen(ink, 2.2))
    p.setBrush(Qt.NoBrush)
    across = QPainterPath(QPointF(4, 35))
    across.quadTo(QPointF(24, 31), QPointF(44, 35))
    up = QPainterPath(QPointF(13, 44))
    up.quadTo(QPointF(10, 24), QPointF(14, 5))
    p.drawPath(across)
    p.drawPath(up)


def _hand_loose(p, ink):
    """Loose: two quick strokes of different weight, each running on past
    the corner as a faint construction line."""
    faint = QColor(ink)
    faint.setAlpha(110)
    p.setBrush(Qt.NoBrush)
    p.setPen(_rpen(faint, 1.0))
    p.drawLine(QPointF(2, 36), QPointF(46, 34))
    p.drawLine(QPointF(14, 46), QPointF(12, 2))
    p.setPen(_rpen(ink, 2.6))
    across = QPainterPath(QPointF(10, 36))
    across.quadTo(QPointF(24, 33), QPointF(38, 35))
    p.drawPath(across)
    p.setPen(_rpen(ink, 1.5))
    up = QPainterPath(QPointF(13, 40))
    up.quadTo(QPointF(11, 24), QPointF(13, 10))
    p.drawPath(up)


def _hand_technical(p, ink):
    """Technical: two ruled lines in a square corner, crossing it a little."""
    p.setPen(_rpen(ink, 2.2))
    p.drawLine(QPointF(8, 36), QPointF(42, 36))
    p.drawLine(QPointF(13, 41), QPointF(13, 8))
    p.setPen(_rpen(ink, 1.4))
    p.drawLine(QPointF(13, 20), QPointF(36, 20))
    p.drawLine(QPointF(30, 41), QPointF(30, 16))


# ---- The Components toolbar ----------------------------------------------------
def _component_cube(p, ink, dot=True):
    # A cube seen from a corner: the component. The accent dot marks it as
    # the one object that every copy shares.
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(24, 7), QPointF(39, 15), QPointF(39, 32),
                             QPointF(24, 41), QPointF(9, 32), QPointF(9, 15)]))
    p.drawPolyline([QPointF(9, 15), QPointF(24, 23), QPointF(39, 15)])
    p.drawLine(QPointF(24, 23), QPointF(24, 41))
    if dot:
        _dot(p, 24, 23, 3.4)


def _make_group(p, ink):
    # Two pieces held together in one dashed frame.
    p.setBrush(Qt.NoBrush)
    pen = _Pen(_accent(), 2.6, Qt.DashLine)
    p.save()
    p.setPen(pen)
    p.drawRoundedRect(QRectF(7, 8, 34, 32), 4, 4)
    p.restore()
    p.drawRect(QRectF(13, 14, 12, 12))
    p.drawRect(QRectF(23, 24, 12, 11))


def _make_component(p, ink):
    _component_cube(p, ink)


def _explode_group(p, ink):
    # The pieces of a group moving out of its middle.
    p.setBrush(Qt.NoBrush)
    for x, y in ((7, 7), (29, 7), (7, 29), (29, 29)):
        p.drawRect(QRectF(x, y, 12, 12))
    _dot(p, 24, 24, 3.4)


def _panel_components(p, ink):
    # The library: a component beside the list it belongs to.
    p.save()
    p.translate(-6, 0)
    p.scale(0.62, 0.62)
    p.translate(8, 14)
    _component_cube(p, ink, dot=False)
    p.restore()
    for y in (13, 24, 35):
        p.drawLine(QPointF(30, y), QPointF(41, y))
        _dot(p, 27, y, 1.8)


def _panel_component_options(p, ink):
    # The same component with its sliders: the values it is driven by.
    p.save()
    p.scale(0.62, 0.62)
    p.translate(10, 4)
    _component_cube(p, ink, dot=False)
    p.restore()
    for y, knob in ((34, 17), (41, 29)):
        p.drawLine(QPointF(8, y), QPointF(40, y))
        _dot(p, knob, y, 3.2)


def _cut_opening(p, ink):
    # A wall with the hole a window makes in it.
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(6, 9, 36, 30))
    p.save()
    p.setPen(_Pen(_accent(), 3.0))
    p.drawRect(QRectF(17, 17, 14, 14))
    p.restore()


def _cut_flip(p, ink):
    # The direction of the cut, turned the other way.
    _solid_arrow(p, _accent(), 8, 17, 40, 17)
    _solid_arrow(p, ink, 40, 31, 8, 31)


def _cut_options(p, ink):
    # The three axes the cut can run along.
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(24, 26), QPointF(40, 26))
    p.drawLine(QPointF(24, 26), QPointF(24, 8))
    p.drawLine(QPointF(24, 26), QPointF(10, 38))
    _dot(p, 24, 26, 3.6)


_DRAW = {
    "interact": _interact,
    "hand_double": _hand_double,
    "hand_sketch": _hand_sketch,
    "hand_technical": _hand_technical,
    "hand_loose": _hand_loose,
    **{"face_" + mode: (lambda p, ink, mode=mode: _face_mode(p, ink, mode))
       for mode in ("wireframe", "hidden_line", "shaded", "textures", "monochrome", "xray")},
    **{key: (lambda p, ink, mode=mode: _edge_cap(p, ink, mode))
       for mode, key in enumerate(("cap_butt", "cap_round", "cap_square", "cap_round_extended"))},
    **{key: (lambda p, ink, mode=mode: _edge_endpoint(p, ink, mode))
       for mode, key in enumerate(("endpoint_default", "endpoint_round", "endpoint_square", "endpoint_triangle"))},
    **_SOLID_ICONS,
    "live_opening": _live_opening,
    "make_group": _make_group, "make_component": _make_component,
    "explode_group": _explode_group, "panel_components": _panel_components,
    "panel_component_options": _panel_component_options,
    "cut_opening": _cut_opening, "cut_flip": _cut_flip,
    "cut_options": _cut_options,
    "live_edit_piece": _live_edit_piece, "live_take_out": _live_take_out,
    "live_apply": _live_apply, "live_remove": _live_remove,
    "select": _select, "lasso": _lasso, "line": _line, "freehand": _freehand,
    "side_collapse": _side_collapse, "plus": _plus,
    "overflow_h": _overflow_h, "overflow_v": _overflow_v,
    "side_expand": _side_expand,
    "arr_left": _arr_left, "arr_right": _arr_right, "arr_top": _arr_top,
    "arr_bottom": _arr_bottom, "arr_hcenter": _arr_hcenter,
    "arr_vcenter": _arr_vcenter, "arr_dist_h": _arr_dist_h,
    "arr_dist_v": _arr_dist_v, "arr_duplicate": _arr_duplicate,
    "arr_group": _arr_group, "arr_ungroup": _arr_ungroup, "arr_lock": _arr_lock,
    "rectangle": _rectangle, "rectangle_center": _rectangle_center,
    "image": _image_icon,
    "comp_vista": _comp_vista, "comp_norte": _comp_norte,
    "comp_leyenda": _comp_leyenda, "comp_indice": _comp_indice,
    "comp_tabla_bim": _comp_tabla_bim,
    "comp_escala": _comp_escala,
    "comp_cajetin": _comp_cajetin, "comp_flecha": _comp_flecha,
    "comp_terreno": _comp_terreno,
    "save": _save, "refresh": _refresh, "export_pdf": _export_pdf,
    "file_import": _file_import, "file_export": _file_export,
    "print_preview": _print_preview,
    "comp_etiqueta": _comp_etiqueta, "comp_perfil": _comp_perfil,
    "comp_nivel": _comp_nivel, "comp_llamada": _comp_llamada,
    "rotated_rect": _rotated_rect, "circle": _circle, "polygon": _polygon,
    "arc": _arc, "arc3": _arc3, "center_arc": _center_arc, "pie": _pie,
    "rotate": _rotate, "scale": _scale, "flip": _flip, "followme": _followme, "pushpull": _pushpull, "offset": _offset, "fillet": _fillet,
    "bridge": _bridge, "make_faces": _make_faces,
    "make_faces_extrude": _make_faces_extrude,
    "move": _move, "paint": _paint, "eyedropper": _eyedropper,
    "dimension": _dimension, "dimension_chain": _dimension_chain,
    "dimension_radius": _dimension_radius,
    "dimension_baseline": _dimension_baseline,
    "dimension_diameter": _dimension_diameter,
    "dimension_angular": _dimension_angular,
    "dimension_style": _dimension_style,
    "geopath": _geopath, "orbit": _orbit, "pan": _pan,
    "undo": _undo, "redo": _redo,
    "text": _text, "text3d": _text3d,
    "eraser": _eraser, "tape": _tape, "protractor": _protractor,
    "north": _north,
    "guide_point": _guide_point,
    "section": _section, "section_box": _section_box,
    "section_box_cut": _section_box_cut,
    "section_box_frame": _section_box_frame,
    "section_boxes_all": _section_boxes_all,
    "terrain_grid": _terrain_grid, "terrain_deform": _terrain_deform,
    "terrain_stamp": _terrain_stamp, "terrain_drape": _terrain_drape,
    "terrain_contours": _terrain_contours, "terrain_points": _terrain_points,
    "terrain_height": _terrain_height,
    "terrain_detail": _terrain_detail, "terrain_flip": _terrain_flip,
    "styles": _styles_icon, "fog": _fog_icon, "shadows": _shadows_icon,
    "panel_variables": _panel_variables,
    "receive_shadows": _receive_shadows_icon,
    "panel_properties": _panel_properties, "panel_bim": _panel_bim,
    "panel_terrain": _panel_terrain, "panel_browser": _panel_browser,
    "panel_ai": _panel_ai, "panel_render": _panel_render,
    "panel_live": _panel_live,
    "walkthrough_play": _walkthrough_play,
    "walkthrough_sit": _walkthrough_sit,
    "walkthrough_exit": _walkthrough_exit,
    "shape_ball": _shape_ball, "shape_cube": _shape_cube,
    "shape_corner": _shape_corner, "shape_cloth": _shape_cloth,
    "shape_floor": _shape_floor, "shape_room": _shape_room,
    "panel_solid_inspector": _panel_solid_inspector,
    "panel_levels": _panel_levels, "panel_options": _panel_options,
    "keyboard": _keyboard,
    "gamepad": _gamepad,
    "layers_panel": _layers_panel, "layers_make_active": _layers_make_active,
    "layers_isolate": _layers_isolate, "layers_hide": _layers_hide,
    "layers_lock": _layers_lock, "layers_show_all": _layers_show_all,
    "layers_to_active": _layers_to_active,
    "layers_previous": _layers_previous, "layer_add": _layer_add, "folder_add": _folder_add,
    "folder_open": _folder_open,
    "scene_add": _scene_add, "scenes_list": _scenes_list,
    "scenes_thumbs": _scenes_thumbs,
    "sheet_layout": _sheet_layout, "sheet_items": _sheet_items,
    "sheet_views": _sheet_views, "sheet_pages": _sheet_pages,
    "layers_filter": _layers_filter, "layers_filter_on": _layers_filter_on,
    "layers_colour": _layers_colour,
    "layers_expand": _layers_expand, "layers_collapse": _layers_collapse,
    "layers_rename": _layers_rename,
    "layers_order": _layers_order,
    "layers_templates": _layers_templates,
    "section_planes": _section_planes, "section_cuts": _section_cuts,
    "section_fill": _section_fill,
    "zoom": _zoom, "zoom_window": _zoom_window,
    "position_camera": _position_camera, "walk": _walk,
    "camera_settings": _camera_settings,
    "photo_match": _photo_match, "photo_new": _photo_new,
    "photo_lines": _photo_lines, "photo_reset": _photo_reset,
    "look_around": _look_around, "first_person": _first_person,
    "four_views": _four_views, "close": _close,
    "grid": _grid, "inferences": _inferences,
    "zoom_extents": _zoom_extents, "zoom_selection": _zoom_selection,
    "view_iso": _view_iso,
    "proj_parallel": _proj_parallel, "proj_perspective": _proj_perspective,
    "proj_two_point": _proj_two_point,
    # Standard views — the cube with the viewed face highlighted.
    "view_top": _view_top,
    "view_bottom": _view_bottom,
    "view_front": _view_front,
    "view_back": _view_back,
    "view_right": _house_side(mirror=False),
    "view_left": _house_side(mirror=True),
}


def ink_bounds(pm: QPixmap) -> QRectF | None:
    """The box of the pixels a drawing left on ``pm`` (alpha above a
    faint antialiasing fringe), in pixel units; None when it is blank."""
    img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    alpha = bytes(img.constBits())[3::4]          # BGRA in memory
    stride = img.bytesPerLine() // 4
    rows = [y for y in range(h)
            if max(alpha[y * stride:y * stride + w]) > 20]
    if not rows:
        return None
    cols = [x for x in range(w)
            if any(alpha[y * stride + x] > 20 for y in rows)]
    return QRectF(cols[0], rows[0], cols[-1] + 1 - cols[0],
                  rows[-1] + 1 - rows[0])


#: key -> (scale, dx, dy) that fits that drawing into the _M margin.
_fit_cache: dict = {}
#: key -> its _ink_factor, kept for the tests and for whoever tunes _INK_*.
_factor_cache: dict = {}


def _render(draw, weight: float, fit=None, res: int = 1) -> QPixmap:
    """One drawing on a fresh canvas; ``fit`` = (scale, dx, dy) to apply
    first, with the lines thinned by the scale so they keep their weight.
    ``res`` multiplies the canvas (see _RESOLUTIONS): the same drawing,
    more pixels."""
    scale = fit[0] if fit else 1.0
    with _weighted(weight / scale):
        pm, p, ink = _canvas(res)
        if fit:
            p.translate(fit[1], fit[2])
            p.scale(scale, scale)
        draw(p, ink)
        p.end()
    return pm


def ink_density(pm: QPixmap) -> float:
    """Share of its ink box a drawing covers (0 blank … 1 solid)."""
    box = ink_bounds(pm)
    if box is None:
        return 0.0
    img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
    ink = sum(bytes(img.constBits())[3::4]) / 255.0
    return ink / max(box.width() * box.height(), 1.0)


def _ink_factor(density: float) -> float:
    """Size factor that evens out how heavy a drawing looks: below 1 for
    solid shapes, a touch above for thin outlines (see _INK_REF)."""
    if density <= 0:
        return 1.0
    lo, hi = _INK_RANGE
    return max(lo, min(hi, (_INK_REF / density) ** 0.3))


def _target_side(w: float, h: float, factor: float = 1.0) -> float:
    """How long the longer side of a drawing whose ink box is ``w`` × ``h``
    should end up: as large as gives it the visual size of an _OPTICAL
    square (the same area), never past the _M margin. A square stops at
    _OPTICAL, a wide or tall one stretches its long side to the margin —
    so a level line and a filled square read as the same size instead of
    the square shouting, as when every drawing touched the margin.
    ``factor`` is the drawing's :func:`_ink_factor`."""
    room = _PX - 2 * _M
    side, other = max(w, h), max(min(w, h), 1.0)
    return min(room, _OPTICAL * factor * (side / other) ** 0.5)


def _fit_for(key: str, draw, weight: float):
    """The scale and shift that give ``draw`` its optical size
    (:func:`_target_side`), centred on the canvas. Measured on the drawing
    as it is, then checked scaled and nudged until it lands (dots grow
    with the drawing, lines keep their width, so one pass is not exact)."""
    if key in _fit_cache:
        return _fit_cache[key]
    fit = None
    raw = _render(draw, weight)
    box = ink_bounds(raw)
    factor = _ink_factor(ink_density(raw))
    _factor_cache[key] = factor
    if box is not None:
        fit = (1.0, 0.0, 0.0)
        for _ in range(6):
            side = max(box.width(), box.height())
            want = _target_side(box.width(), box.height(), factor)
            scale = fit[0] * want / side
            # The ink box of the current fit, back in the drawing's units.
            cx = (box.center().x() - fit[1]) / fit[0]
            cy = (box.center().y() - fit[2]) / fit[0]
            fit = (scale, _PX / 2 - cx * scale, _PX / 2 - cy * scale)
            box = ink_bounds(_render(draw, weight, fit))
            if box is None:
                break
            side = max(box.width(), box.height())
            if (abs(side - _target_side(box.width(), box.height(), factor)) <= 1
                    and box.left() >= _M - 0.5 and box.top() >= _M - 0.5
                    and box.right() <= _PX - _M + 0.5
                    and box.bottom() <= _PX - _M + 0.5):
                break
    _fit_cache[key] = fit
    return fit


def tool_icon(key: str) -> QIcon:
    """Programmatic :class:`QIcon` for a tool/nav ``key`` (null if unknown),
    scaled to fill its canvas but for the _M margin. The «more tools»
    chevrons keep their own size: they sit on a 12 px button."""
    draw = _DRAW.get(key)
    if draw is None:
        return QIcon()
    weight = 1.0 if key in FULL_WEIGHT else ICON_STROKE
    fit = None if key in FULL_WEIGHT else _fit_for(key, draw, weight)
    icon = QIcon()
    for res in icon_resolutions():
        icon.addPixmap(_render(draw, weight, fit, res))
    return icon


def icon_resolutions() -> tuple[int, ...]:
    """The canvas multiples a tool icon is drawn at: 48 px always, and
    96 / 144 / 192 px when a connected screen's scale would stretch the
    48 px drawing — a 40 px icon on a 4K screen at 300 % wants 120
    device pixels, and stretched to it the 48 px one came out blurred.
    QIcon picks the smallest that covers the size asked and scales it
    down; a plain screen pays for one drawing only, as before."""
    dpr = 1.0
    app = QApplication.instance()
    if app is not None:
        from PySide6.QtGui import QGuiApplication
        dpr = max([s.devicePixelRatio() for s in QGuiApplication.screens()]
                  or [1.0])
    need = min(4, max(1, math.ceil(_LARGEST_ICON * dpr / _PX - 1e-6)))
    return tuple(range(1, need + 1))


def letter_icon(name: str) -> QIcon:
    """A panel that brings no icon of its own: its initial in a rounded
    square, in the tools' ink — so its tab, which shows only an icon,
    is never blank. Drawn with the weight of the other icons (the frame
    thinned as theirs, the letter not bold), or it stood out among them."""
    with _weighted(ICON_STROKE):
        pm, p, ink = _canvas()
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(9, 9, 30, 30), 6, 6)
        font = p.font()
        font.setPixelSize(20)
        p.setFont(font)
        letter = next((c for c in name if c.isalnum()), "?").upper()
        p.drawText(QRectF(9, 9, 30, 30), Qt.AlignCenter, letter)
        p.end()
    return QIcon(pm)


# ---- Tool cursors --------------------------------------------------------------
# The mouse pointer BECOMES the active tool — no crosshair. Each cursor's
# hotspot is the tool's natural action point: the pencil TIP
# for the drawing tools (whose cursor is a pencil with the shape as a small
# badge), the eraser's working corner, the paint bucket's spout, the centre
# of the move cross / protractor. Haloed so it reads over any background.
# "select" keeps the standard arrow; Offset has an arrow with a small badge.

_CURSOR_SIZE = 32   # logical cursor canvas (48-space icons scale onto it)
_cursor_cache: dict = {}


def clear_cursor_cache() -> None:
    """Forget the drawn cursors (the accent colour changed)."""
    _cursor_cache.clear()

# Drawing tools: pencil cursor + a mini badge of the shape at bottom-right
# (None = bare pencil, for Line). Hotspot = the pencil tip.
_PENCIL_TOOLS = {
    "line": None, "freehand": "freehand",
    "rectangle": "rectangle", "rectangle_center": "rectangle_center",
    "rotated_rect": "rotated_rect",
    "circle": "circle", "polygon": "polygon", "arc": "arc", "arc3": "arc3",
    "center_arc": "center_arc", "pie": "pie", "geopath": "geopath",
}
_PENCIL_HOT = (6.0, 42.0)          # the tip, in 48-space

# Other tools: the icon itself is the cursor; hotspot = its action point,
# in the icon's 48-space (see each draw function's geometry).
_CURSOR_HOTSPOTS = {
    "move": (24, 24), "rotate": (24, 24), "scale": (24, 24),
    "flip": (24, 24),
    "pushpull": (24, 24), "offset": (3, 3), "followme": (24, 24),
    "fillet": (24, 24),
    "dimension": (12, 30),          # left end of the dimension line
    "dimension_angular": (11, 35),  # the vertex the two legs leave from
    "text": (24, 24), "text3d": (24, 24),
    "paint": (13, 35),              # the spout / falling drop
    "eyedropper": (9.5, 38.5),      # the pipette's tip (drawn at 85 %)
    "eraser": (15, 31),             # the middle of the rubber's accent end
    "tape": (10, 28),               # the tape's end hook (now at the left)
    "protractor": (24, 24),         # the protractor's vertex
    "north": (24, 28),              # the compass centre
    "guide_point": (24, 24),        # the cross: where the point goes
    "terrain_grid": (8, 33),        # the first corner
    "terrain_deform": (24, 14),      # the top of the mound
    "terrain_stamp": (23, 31),       # the platform, under the house
    "terrain_drape": (10, 33),       # where the edge lands on the ground
    "terrain_contours": (22, 24),    # a point on a contour level
    "terrain_points": (19, 16),      # a survey point
    "terrain_height": (24, 14),      # the clicked line
    "terrain_detail": (24, 28.7),    # inside the middle triangle
    "terrain_flip": (24, 24),        # where the two diagonals cross
    "orbit": (24, 24),              # camera navigation (wheel-drag / modes)
    "pan": (24, 24),
    "zoom": (21, 21),               # the magnifier's lens centre
    "zoom_window": (21, 22),
    "section": (24, 27),            # the plane's centre
    "section_box": (24, 24),
    "position_camera": (23, 44),    # the marker's tip: where the camera goes
    "walk": (24, 24),
    "look_around": (24, 26),        # the pupil
    "first_person": (24, 24),
}


def _pencil(p, ink) -> None:
    """Original slim drafting pencil, tip at (6, 42) in 48-space."""
    p.save()
    p.translate(6.0, 42.0)
    p.rotate(-45.0)                 # +x runs up-right along the shaft
    pen = _Pen(ink, 1.25)
    pen.setJoinStyle(Qt.RoundJoin)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    # A narrow faceted barrel, rather than a broad hollow marker outline.
    accent = _accent()
    p.setBrush(accent)
    p.drawPolygon(QPolygonF([QPointF(11, -3), QPointF(37, -3),
                             QPointF(40, -1.8), QPointF(40, 1.8),
                             QPointF(37, 3), QPointF(11, 3)]))
    p.setPen(_Pen(accent.lighter(155), 1.0, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(12, -0.8), QPointF(37.5, -0.8))
    # Exposed wood and a fine graphite point make the material unambiguous.
    p.setPen(pen)
    p.setBrush(QColor(218, 181, 140))
    p.drawPolygon(QPolygonF([QPointF(4.5, -1.15), QPointF(11, -3),
                             QPointF(11, 3), QPointF(4.5, 1.15)]))
    p.setBrush(ink)
    p.drawPolygon(QPolygonF([QPointF(0, 0), QPointF(4.5, -1.15),
                             QPointF(4.5, 1.15)]))
    p.restore()


def _offset_pointer(p, ink) -> None:
    """Keep the arrow tip clear, with the Offset symbol beside the pointer."""
    p.save()
    arrow = QPainterPath()
    arrow.moveTo(3, 3)
    for x, y in ((3, 27), (9, 21), (13.5, 31.5), (17.25, 30),
                 (12.75, 19.5), (21, 19.5)):
        arrow.lineTo(x, y)
    arrow.closeSubpath()
    p.setPen(_Pen(ink, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(ink)
    p.drawPath(arrow)
    p.translate(15, 15)
    p.scale(0.75, 0.75)
    p.setPen(_Pen(ink, 3.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    _offset(p, ink)
    p.restore()


def _silhouette(src: QPixmap, color: QColor) -> QPixmap:
    """The pixmap's alpha shape filled with ``color`` (for the halo)."""
    s = QPixmap(src.size())
    s.setDevicePixelRatio(src.devicePixelRatio())
    s.fill(Qt.transparent)
    p = QPainter(s)
    p.drawPixmap(0, 0, src)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(s.rect(), color)
    p.end()
    return s


def cursor_hotspot(hot48, scale: float, dpr: float,
                   platform: str | None = None) -> tuple[int, int]:
    """The hotspot to hand QCursor for a cursor drawn at ``dpr``.

    Windows and Wayland read a pixmap cursor's hotspot in logical pixels
    and scale it with the pixmap themselves. X11 (xcb, which is also any
    Qt app under XWayland) hands it to the server as it comes, in the
    pixels of the image: at a scale of 2 the point that drew sat halfway
    to the pencil's tip, up and to the left of it. There it goes in the
    image's own pixels."""
    if platform is None:
        app = QApplication.instance()
        platform = app.platformName() if app is not None else ""
    k = dpr if platform == "xcb" else 1.0
    top = int(round(_CURSOR_SIZE * k)) - 1
    return (max(0, min(top, round(hot48[0] * scale * k))),
            max(0, min(top, round(hot48[1] * scale * k))))


def tool_cursor(key: str | None, plus: bool = False) -> QCursor | None:
    """A tool cursor, or ``None`` to keep the standard arrow (unknown keys,
    and Select). Offset keeps an arrow tip with its icon as a small badge.

    ``plus`` adds a little ``+``: on the Tape and the Protractor it
    is the ENTIRE interface of the Ctrl toggle — a plus beside the cursor
    means this measurement will leave a guide, no plus means it only
    measures. Without it the mode is invisible and you find out after the
    click (issue #29, @pacaeiro)."""
    if not key or key in ("select", "lasso"):
        return None
    from core import general_settings as _gs
    style = str(_gs.value("cursor_style", "tool")).lower()
    if style == "crosshair":
        return QCursor(Qt.CrossCursor)
    if style == "arrow":
        return None
    pencil = key in _PENCIL_TOOLS
    hot48 = _PENCIL_HOT if pencil else _CURSOR_HOTSPOTS.get(key)
    draw = _DRAW.get(key)
    if hot48 is None or (draw is None and not pencil):
        return None
    ink = _text_ink()
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    cache_key = (key, bool(plus), ink.rgb(), _accent().rgb(), round(dpr, 2))
    cached = _cursor_cache.get(cache_key)
    if cached is not None:
        return cached

    scale = _CURSOR_SIZE / float(_PX)
    art = QPixmap(int(_CURSOR_SIZE * dpr), int(_CURSOR_SIZE * dpr))
    art.setDevicePixelRatio(dpr)
    art.fill(Qt.transparent)
    p = QPainter(art)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(scale, scale)
    ipen = _Pen(ink, 3.0)
    ipen.setJoinStyle(Qt.RoundJoin)
    ipen.setCapStyle(Qt.RoundCap)
    p.setPen(ipen)
    if pencil:
        _pencil(p, ink)
        badge = _DRAW.get(_PENCIL_TOOLS[key] or "")
        if badge is not None:
            # Mini badge of the shape at the bottom-right.
            p.save()
            p.translate(28.0, 28.0)
            p.scale(20.0 / _PX, 20.0 / _PX)
            bpen = _Pen(ink, 4.4)     # thicker: stays readable that small
            bpen.setJoinStyle(Qt.RoundJoin)
            bpen.setCapStyle(Qt.RoundCap)
            p.setPen(bpen)
            badge(p, ink)
            p.restore()
    elif key == "offset":
        _offset_pointer(p, ink)
    else:
        draw(p, ink)
    if plus:
        # The guide-mode plus, top-right so it never sits under the
        # hotspot. Drawn before the halo so it gets one too.
        ppen = _Pen(ink, 4.0)
        ppen.setCapStyle(Qt.RoundCap)
        p.setPen(ppen)
        p.drawLine(34, 6, 44, 6)
        p.drawLine(39, 1, 39, 11)
    p.end()

    # Halo: a 1 px light (or dark, on dark themes) outline all around, so the
    # cursor stays legible over faces, sky and ground alike.
    halo_col = (QColor(255, 255, 255, 225) if ink.lightness() < 128
                else QColor(28, 32, 38, 225))
    halo = _silhouette(art, halo_col)
    out = QPixmap(art.size())
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.transparent)
    p = QPainter(out)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if dx or dy:
                p.drawPixmap(QPointF(float(dx), float(dy)), halo)
    p.drawPixmap(QPointF(0.0, 0.0), art)
    p.end()

    hx, hy = cursor_hotspot(hot48, scale, dpr)
    cursor = QCursor(out, hx, hy)
    _cursor_cache[cache_key] = cursor
    return cursor


# ---- Toolbar icon size ----------------------------------------------------
#: Sizes offered in Preferences ▸ General (pixels). The first version had
#: only a «large» toggle (32) on the toolbar's right-click menu — moved
#: here so it lives with the other settings and reaches the composer's
#: toolbars too. 32 is the factory default: what Marco settled on after
#: the icon pass of 2026-09-14 («configúralo por defecto para cualquier
#: persona que instale el programa»).
TOOLBAR_ICON_SIZES = ((20, "Small"), (24, "Normal"), (32, "Large"),
                      (40, "Extra large"))
DEFAULT_TOOLBAR_ICON_PX = 20


def default_toolbar_icon_px() -> int:
    """The size a profile that never chose gets: small (20 px). Large was
    the default for one release (Marco liked it on his 27" monitor) and
    looked clumsy on his laptop; normal (24 px) followed. Since the icons
    fill their buttons (_M) a 20 px icon reads as a 24 px one did and the
    bars take less room; Preferences keeps 20/24/32/40 for whoever wants
    more."""
    return DEFAULT_TOOLBAR_ICON_PX


def toolbar_icon_px() -> int:
    """The toolbar icon size in pixels from the settings, migrating the
    old «large icons» toggle on first read; a profile that never chose
    gets the size that fits its screen."""
    from PySide6.QtCore import QSettings
    st = QSettings()
    raw = st.value("ui/toolbar_icon_px")
    if raw is None or str(raw) == "":
        px = (32 if str(st.value("ui/large_toolbar_icons", "0")) == "1"
              else default_toolbar_icon_px())
    else:
        try:
            px = int(raw)
        except (TypeError, ValueError):
            px = DEFAULT_TOOLBAR_ICON_PX
    return (px if px in {s for s, _ in TOOLBAR_ICON_SIZES}
            else DEFAULT_TOOLBAR_ICON_PX)


def save_toolbar_icon_px(px: int) -> None:
    from PySide6.QtCore import QSettings
    st = QSettings()
    st.setValue("ui/toolbar_icon_px", int(px))
    st.remove("ui/large_toolbar_icons")


def style_overflow_button(tb) -> None:
    """The «more tools» button a toolbar grows when its icons do not fit
    (Qt's extension button) drawn in the program's style — a double
    chevron in the accent with a tooltip — instead of the style's faint
    stub, which on a small screen read as a grey blank (Marco, 2026-09-14).
    Qt resets the button's icon on every orientation change, so it is
    reapplied then."""
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QToolButton
    from core.i18n import tr
    btn = tb.findChild(QToolButton, "qt_toolbar_ext_button")
    if btn is None:
        return

    def apply(*_a):
        vertical = tb.orientation() == Qt.Vertical
        btn.setIcon(tool_icon("overflow_v" if vertical else "overflow_h"))
        btn.setIconSize(QSize(16, 16))
        btn.setToolTip(tr("More tools of this bar"))
        btn.setCursor(Qt.PointingHandCursor)
    apply()
    tb.orientationChanged.connect(apply)
    tb.iconSizeChanged.connect(apply)
