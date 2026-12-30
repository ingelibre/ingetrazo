# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The handles of a live platform (:mod:`core.terrain_platform`), shown by
Select on the selected platform:

- a white **corner** — drag it to move that corner;
- a green square in the middle of a side — **add** a corner there (the
  press inserts it, the drag places it);
- a blue arrow out of each side — push that **side** out or in;
- a blue arrow up from the middle, with the height — raise or lower the
  whole **platform**, the cursor's up and down as Push/Pull reads it;
- an orange diamond where each side's slope meets the ground, with its
  percentage — drag it out for a gentler **slope**, in for a steeper one.

A drag ends in one :class:`core.terrain_platform.EditPlatformCommand` on
release; the terrain is made again by the history's follow-up. A number
typed while dragging sets the value: the rise, how far the side moves,
the slope in percent.
"""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D

from core import terrain_platform as tp
from core.i18n import tr

#: How close (pixels) the cursor must come to a handle to take it.
HANDLE_PX = 11.0
#: How far (pixels) a side's arrow stands out from the side.
SIDE_ARROW_PX = 26.0
#: Length (pixels) of the height arrow.
HEIGHT_ARROW_PX = 34.0
#: The closest (pixels) a slope's diamond stands to its side.
SLOPE_MIN_PX = 52.0

CORNER, ADD, SIDE, HEIGHT, SLOPE = "corner", "add", "side", "height", "slope"


def selected_platform(viewport):
    """``(platform, terrain)`` when the selection is one live platform in
    the open terrain, else ``None``."""
    scene = viewport.scene
    sel = list(getattr(scene, "selection", ()) or ())
    if len(sel) != 1 or not tp.is_platform(sel[0]):
        return None
    terrain = tp.terrain_of(scene, sel[0])
    if terrain is None or not tp.has_base(terrain):
        return None
    return sel[0], terrain


def _world(terrain, x, y, z) -> QVector3D:
    p = QVector3D(x, y, z)
    xf = getattr(terrain, "xform", None)
    return xf.map(p) if xf is not None else p


def _local(terrain, p: QVector3D) -> QVector3D:
    xf = getattr(terrain, "xform", None)
    if xf is None:
        return QVector3D(p)
    inv, _ok = xf.inverted()
    return inv.map(p)


def _outward(poly, k):
    """The outward unit normal (plan) of side ``k`` of a counter-clockwise
    outline, and the side's middle."""
    x0, y0 = poly[k]
    x1, y1 = poly[(k + 1) % len(poly)]
    nx, ny = y1 - y0, -(x1 - x0)
    ln = math.hypot(nx, ny) or 1.0
    return (nx / ln, ny / ln), ((x0 + x1) * 0.5, (y0 + y1) * 0.5)


class State:
    """A platform's outline, level and slopes — what the handles show and
    a drag changes."""

    def __init__(self, poly, height, slopes) -> None:
        self.poly = [tuple(p) for p in poly]
        self.height = float(height)
        self.slopes = [float(s) for s in slopes]

    def copy(self) -> "State":
        return State(self.poly, self.height, self.slopes)

    def centroid(self):
        n = len(self.poly)
        return (sum(p[0] for p in self.poly) / n,
                sum(p[1] for p in self.poly) / n)


def handles(viewport, terrain, state: State) -> list:
    """``[(kind, index, (sx, sy), label), ...]`` on screen. The slope
    diamonds stand where each side's slope meets the ground."""
    px = viewport._world_to_pixel
    out = []
    poly, h = state.poly, state.height
    for k, (x, y) in enumerate(poly):
        p = px(_world(terrain, x, y, h))
        if p is not None:
            out.append((CORNER, k, p, None))
    for k in range(len(poly)):
        (nx, ny), (mx, my) = _outward(poly, k)
        mid = px(_world(terrain, mx, my, h))
        if mid is None:
            continue
        out.append((ADD, k, mid, None))
        probe = px(_world(terrain, mx + nx, my + ny, h))
        out_dir = None
        if probe is not None:
            dx, dy = probe[0] - mid[0], probe[1] - mid[1]
            ln = math.hypot(dx, dy)
            if ln > 1e-6:
                out_dir = (dx / ln, dy / ln)
                out.append((SIDE, k, (mid[0] + out_dir[0] * SIDE_ARROW_PX,
                                      mid[1] + out_dir[1] * SIDE_ARROW_PX),
                            None))
        reach = tp.toe_distance(terrain, poly, h, k, state.slopes[k])
        gz = tp.ground_z(terrain, mx + nx * reach, my + ny * reach)
        toe = px(_world(terrain, mx + nx * reach, my + ny * reach,
                        h if gz is None else gz))
        if toe is not None:
            # On nearly level ground the toe is at the side itself: the
            # diamond keeps clear of the side's own handles.
            if (out_dir is not None and math.hypot(toe[0] - mid[0],
                                                   toe[1] - mid[1])
                    < SLOPE_MIN_PX):
                toe = (mid[0] + out_dir[0] * SLOPE_MIN_PX,
                       mid[1] + out_dir[1] * SLOPE_MIN_PX)
            out.append((SLOPE, k, toe, _pct(state.slopes[k]) + " %"))
    cx, cy = state.centroid()
    c = px(_world(terrain, cx, cy, h))
    if c is not None:
        out.append((HEIGHT, 0, (c[0], c[1] - HEIGHT_ARROW_PX),
                    _len(h)))
    return out


#: Which handle wins when two are under the cursor.
_PRIORITY = {CORNER: 0, HEIGHT: 1, SLOPE: 2, SIDE: 3, ADD: 4}


def _to_segment(px, py, a, b) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((px - ax) * dx
                                                 + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def pick(viewport, terrain, state: State, sx: float, sy: float):
    """``(kind, index)`` of the handle under the cursor, or ``None``. The
    height arrow takes the press anywhere along it, from the platform's
    middle to its tip: its tip alone could sit on a side's handles."""
    best = None
    for kind, k, (hx, hy), _label in handles(viewport, terrain, state):
        if kind == HEIGHT:
            d = _to_segment(sx, sy, (hx, hy + HEIGHT_ARROW_PX), (hx, hy))
        else:
            d = math.hypot(hx - sx, hy - sy)
        if d > HANDLE_PX:
            continue
        # The nearest wins; the priority only breaks near ties (2 px a
        # step), so a small platform's handles each stay reachable.
        rank = (d + 2.0 * _PRIORITY[kind], d)
        if best is None or rank < best[0]:
            best = (rank, kind, k)
    return None if best is None else (best[1], best[2])


def _pct(value: float) -> str:
    text = f"{float(value):.1f}".rstrip("0").rstrip(".")
    return text or "0"


def _len(value: float) -> str:
    from core.units import fmt_len
    return fmt_len(value)


class Drag:
    """A handle being dragged: the platform's state before and now, and
    how the cursor maps onto it."""

    def __init__(self, viewport, platform, terrain, kind, index,
                 sx, sy) -> None:
        got = tp.describe(platform)
        self.platform, self.terrain = platform, terrain
        self.kind, self.index = kind, index
        self.start = State(*got)
        self.state = self.start.copy()
        self.press = (sx, sy)
        self.moved = False
        if kind == ADD:
            # The press puts the new corner in the middle of the side; the
            # drag then places it like any corner.
            k = index
            x0, y0 = self.state.poly[k]
            x1, y1 = self.state.poly[(k + 1) % len(self.state.poly)]
            self.state.poly.insert(k + 1, ((x0 + x1) * 0.5, (y0 + y1) * 0.5))
            self.state.slopes.insert(k + 1, self.state.slopes[k])
            self.start = self.state.copy()
            self.kind, self.index = CORNER, k + 1
            self.moved = True             # adding is already a change
        cx, cy = self.start.centroid()
        self._anchor = _world(terrain, cx, cy, self.start.height)
        self._grab = self._plane_hit(viewport, sx, sy)

    # ---- Reading the cursor --------------------------------------------------
    def _plane_hit(self, viewport, sx, sy, z=None):
        """Where the cursor's ray meets the level plane of the platform (or
        ``z``), in the terrain's plan coordinates; ``None`` when it misses."""
        o, d = viewport._pixel_to_ray(sx, sy)
        if o is None or d is None:
            return None
        z = self.start.height if z is None else z
        lo = _local(self.terrain, o)
        ld = _local(self.terrain, o + d) - lo
        if abs(ld.z()) < 1e-9:
            return None
        t = (z - lo.z()) / ld.z()
        if t <= 0.0:
            return None
        p = lo + ld * t
        return p.x(), p.y()

    def hover(self, viewport, sx, sy, world) -> None:
        if math.hypot(sx - self.press[0], sy - self.press[1]) >= 3.0:
            self.moved = True
        st = self.start.copy()
        k = self.index
        if self.kind == HEIGHT:
            from tools.terrain import _lifted
            from PySide6.QtCore import QPointF
            lifted = _lifted(viewport, self._anchor, QPointF(*self.press),
                             QPointF(sx, sy), world)
            rise = lifted.z() - self._anchor.z()
            st.height = self.start.height + rise
        else:
            hit = self._plane_hit(viewport, sx, sy)
            if hit is None or self._grab is None:
                return
            dx, dy = hit[0] - self._grab[0], hit[1] - self._grab[1]
            if self.kind == CORNER:
                x, y = self.start.poly[k]
                st.poly[k] = (x + dx, y + dy)
            elif self.kind == SIDE:
                (nx, ny), _m = _outward(self.start.poly, k)
                self._move_side(st, k, dx * nx + dy * ny)
            elif self.kind == SLOPE:
                (nx, ny), _m = _outward(self.start.poly, k)
                reach0 = tp.toe_distance(self.terrain, self.start.poly,
                                         self.start.height, k,
                                         self.start.slopes[k])
                reach = max(reach0 + dx * nx + dy * ny, 0.05)
                st.slopes[k] = self._slope_for(k, reach)
        self.state = st

    def _move_side(self, st, k, offset) -> None:
        (nx, ny), _m = _outward(self.start.poly, k)
        n = len(st.poly)
        for j in (k, (k + 1) % n):
            x, y = self.start.poly[j]
            st.poly[j] = (x + nx * offset, y + ny * offset)

    def _slope_for(self, k, reach) -> float:
        """The slope of side ``k`` whose toe stands ``reach`` out."""
        (nx, ny), (mx, my) = _outward(self.start.poly, k)
        drop = None
        for step in (0.5, 1.0, 2.0, 4.0, 8.0, 16.0):
            z = tp.ground_z(self.terrain, mx + nx * step, my + ny * step)
            if z is not None:
                drop = abs(self.start.height - z)
                break
        if not drop or drop < 0.05:
            return self.start.slopes[k]
        return min(max(drop / reach * 100.0, tp.MIN_SLOPE), tp.MAX_SLOPE)

    def type_value(self, value: float) -> bool:
        """A number typed while dragging: the rise (height), how far the
        side moves out, the slope in percent. Corners take none."""
        st = self.start.copy()
        if self.kind == HEIGHT:
            st.height = self.start.height + value
        elif self.kind == SIDE:
            self._move_side(st, self.index, value)
        elif self.kind == SLOPE:
            if not tp.MIN_SLOPE <= value <= tp.MAX_SLOPE:
                return False
            st.slopes[self.index] = value
        else:
            return False
        self.state = st
        self.moved = True
        return True

    def command(self):
        """The edit the drag ends in, or ``None`` for a press that never
        moved anything."""
        if not self.moved:
            return None
        s = self.state
        return tp.EditPlatformCommand(self.platform, s.poly, s.height,
                                      s.slopes)

    def label(self) -> str:
        s, k = self.state, self.index
        if self.kind == HEIGHT:
            rise = s.height - self.start.height
            return ("+" if rise >= 0 else "−") + _len(abs(rise))
        if self.kind == SLOPE:
            return _pct(s.slopes[k]) + " %"
        if self.kind == SIDE:
            (nx, ny), _m = _outward(self.start.poly, k)
            x0, y0 = self.start.poly[k]
            x1, y1 = s.poly[k]
            moved = (x1 - x0) * nx + (y1 - y0) * ny
            return ("+" if moved >= 0 else "−") + _len(abs(moved))
        return ""


# ---- Drawing -----------------------------------------------------------------

def draw(viewport, painter, terrain, state: State, drag=None,
         hover=None) -> None:
    """The outline, the slopes' toes and the handles, over the view."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QBrush, QColor, QFont, QPen, QPolygonF

    px = viewport._world_to_pixel
    poly, h = state.poly, state.height
    painter.save()
    painter.setRenderHint(painter.RenderHint.Antialiasing, True)
    ring = [px(_world(terrain, x, y, h)) for x, y in poly]
    if all(p is not None for p in ring):
        painter.setPen(QPen(QColor(205, 120, 40), 2.0))
        painter.setBrush(QColor(243, 155, 70, 40))
        painter.drawPolygon(QPolygonF([QPointF(*p) for p in ring]))
    items = handles(viewport, terrain, state)
    # The slopes: a dashed line from each side's middle to its toe.
    mids = {k: p for kind, k, p, _l in items if kind == ADD}
    painter.setPen(QPen(QColor(120, 120, 120), 1.0, Qt.DashLine))
    for kind, k, p, _l in items:
        if kind == SLOPE and k in mids:
            painter.drawLine(QPointF(*mids[k]), QPointF(*p))
    font = QFont(painter.font())
    font.setPointSizeF(max(font.pointSizeF(), 8.5))
    painter.setFont(font)
    centre = None
    for kind, k, (x, y), label in items:
        lit = hover == (kind, k) or (drag is not None and drag.kind == kind
                                     and drag.index == k)
        if kind == CORNER:
            painter.setPen(QPen(QColor(60, 60, 60), 1.5))
            painter.setBrush(QColor(255, 210, 120) if lit else Qt.white)
            painter.drawEllipse(QPointF(x, y), 6.0, 6.0)
        elif kind == ADD:
            painter.setPen(QPen(QColor(59, 109, 17), 1.0))
            painter.setBrush(QColor(151, 196, 89))
            painter.drawRect(QRectF(x - 4.5, y - 4.5, 9.0, 9.0))
        elif kind == SIDE and k in mids:
            _arrow(painter, mids[k], (x, y), QColor(55, 138, 221), lit)
        elif kind == SLOPE:
            painter.setPen(QPen(QColor(133, 79, 11), 1.0))
            painter.setBrush(QColor(255, 190, 90) if lit
                             else QColor(239, 159, 39))
            painter.drawPolygon(QPolygonF([QPointF(x, y - 7), QPointF(x + 7, y),
                                           QPointF(x, y + 7),
                                           QPointF(x - 7, y)]))
            _tag(painter, x + 10, y - 10, label)
        elif kind == HEIGHT:
            centre = (x, y + HEIGHT_ARROW_PX)
            _arrow(painter, centre, (x, y), QColor(24, 95, 165), lit,
                   width=3.5)
            _tag(painter, x + 10, y - 4, label, dark=True)
    if drag is not None and drag.label():
        tip = centre if drag.kind == HEIGHT else None
        if tip is None:
            for kind, k, p, _l in items:
                if kind == drag.kind and k == drag.index:
                    tip = p
        if tip is not None:
            _tag(painter, tip[0] + 12, tip[1] + 16, drag.label(), dark=True)
    painter.restore()


def _arrow(painter, a, b, color, lit, width=2.5) -> None:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPen, QPolygonF
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    ln = math.hypot(dx, dy) or 1.0
    ux, uy = dx / ln, dy / ln
    c = color.lighter(135) if lit else color
    painter.setPen(QPen(c, width))
    painter.drawLine(QPointF(ax, ay), QPointF(bx - ux * 6, by - uy * 6))
    painter.setPen(QPen(c, 1.0))
    painter.setBrush(c)
    painter.drawPolygon(QPolygonF([
        QPointF(bx, by),
        QPointF(bx - ux * 10 - uy * 6, by - uy * 10 + ux * 6),
        QPointF(bx - ux * 10 + uy * 6, by - uy * 10 - ux * 6)]))


def _tag(painter, x, y, text, dark=False) -> None:
    if not text:
        return
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor
    fm = painter.fontMetrics()
    w = fm.horizontalAdvance(text) + 10
    hgt = fm.height() + 4
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(4, 44, 83) if dark else QColor(255, 255, 255, 225))
    painter.drawRoundedRect(QRectF(x, y - hgt, w, hgt), 4, 4)
    painter.setPen(QColor(255, 255, 255) if dark else QColor(60, 60, 60))
    painter.drawText(QRectF(x, y - hgt, w, hgt), Qt.AlignCenter, text)


def hint(kind) -> str:
    """The status line while hovering a handle."""
    return {
        CORNER: tr("Drag to move this corner of the platform; Delete takes it away"),
        ADD: tr("Drag to add a corner here"),
        SIDE: tr("Drag to push this side out or in, or type the distance"),
        HEIGHT: tr("Drag up or down to raise the platform, or type the rise"),
        SLOPE: tr("Drag to change this side's slope, or type the percent"),
    }.get(kind, "")
