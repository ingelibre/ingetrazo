# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The little plan in the corner while walking: the model cut at chest
height around the engineer, as a floor plan reads — floors light, walls
as dark lines — with him as an arrow.

The plan is drawn ONCE into a small image from the view's picking index
(the triangles it already holds for clicks and rays) and drawn again only
when he goes far from its middle or to another storey. A frame paints
that image and the arrow: no geometry is walked per frame.
"""
from __future__ import annotations

import math

import numpy as np

SPAN = 30.0           # metres across the plan
PIXELS = 256          # the plan image's side
SHOWN = 180           # its side on screen, in logical pixels
MARGIN = 12
#: Drawn again when he goes this far from the middle, or this far up/down.
RECENTRE = SPAN * 0.3
STOREY = 1.8
#: The most floor triangles drawn one by one; smaller ones are a pixel.
MAX_POLYGONS = 6000
#: The most wall segments drawn (the longest).
MAX_LINES = 20000
# Colours as B, G, R, A (the image's bytes; the background's premultiplied).
_BACK_BGRA = (30, 25, 22, 200)
_FLOOR_BGRA = (216, 210, 205, 255)
_RAISED_BGRA = (168, 158, 150, 255)


class MiniMap:
    def __init__(self, app) -> None:
        self.app = app
        self.image = None
        self.centre = None        # (x, y, floor z) the plan was cut for
        self.builds = 0

    def reset(self) -> None:
        self.image = None
        self.centre = None

    def follow(self, pos) -> None:
        """Make the plan again when he has left the middle or the storey."""
        c = self.centre
        if (c is None or math.hypot(pos[0] - c[0], pos[1] - c[1]) > RECENTRE
                or abs(pos[2] - c[2]) > STOREY):
            self.build(pos)

    # ---- the plan ---------------------------------------------------------------
    def _triangles(self):
        """The model's visible triangles in the world, as three (N, 3)
        arrays of corners, from the view's picking index; None when the
        view has none."""
        vp = self.app.viewport
        try:
            idx = vp._pick_index()
            flat = type(vp)._pick_flat(idx) if hasattr(type(vp), "_pick_flat") else idx
            v0 = getattr(flat, "tri_v0", None)
            if v0 is None or not len(v0):
                return None
            e1, e2 = flat.tri_e1, flat.tri_e2
            ent_vis = getattr(flat, "ent_vis", None)
            tri_ent = getattr(flat, "tri_ent", None)
            if ent_vis is not None and tri_ent is not None:
                keep = np.asarray(ent_vis, dtype=bool)[np.asarray(tri_ent)]
                v0, e1, e2 = v0[keep], e1[keep], e2[keep]
            v0 = np.asarray(v0, dtype=np.float64)
            return v0, v0 + e1, v0 + e2
        except Exception:  # noqa: BLE001 — no plan rather than no walk
            return None

    def build(self, pos) -> None:
        """Cut the plan around ``pos`` (his feet) into :attr:`image`."""
        from PySide6.QtCore import QLineF, QPointF, Qt
        from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
        cx, cy, fz = float(pos[0]), float(pos[1]), float(pos[2])
        self.centre = (cx, cy, fz)
        self.builds += 1
        # The background and the small floor triangles go straight into the
        # pixels (B, G, R, A in memory, alpha premultiplied); the large ones
        # and the walls are painted over them.
        buf = np.empty((PIXELS, PIXELS, 4), dtype=np.uint8)
        buf[:] = _BACK_BGRA
        tris = self._triangles()
        if tris is not None:
            a, b, c = tris
            scale = PIXELS / SPAN
            half = SPAN / 2.0
            lo = np.minimum(np.minimum(a, b), c)
            hi = np.maximum(np.maximum(a, b), c)
            near = ((hi[:, 0] > cx - half) & (lo[:, 0] < cx + half)
                    & (hi[:, 1] > cy - half) & (lo[:, 1] < cy + half))
            n = np.cross(b - a, c - a)
            ln = np.linalg.norm(n, axis=1)
            nz = np.abs(n[:, 2]) / np.maximum(ln, 1e-12)
            # Floors: level faces from a little under his feet to his
            # waist (stairs, a step down); higher level faces are tables.
            mid = (a[:, 2] + b[:, 2] + c[:, 2]) / 3.0
            flat = near & (nz > 0.7) & (mid > fz - 0.6) & (mid < fz + 1.3) & (ln > 1e-12)
            # Walls: the upright faces the chest-high cut goes through.
            wall = near & (nz < 0.4) & (lo[:, 2] < fz + 1.3) & (hi[:, 2] > fz + 0.4)

            def px(p):
                return ((p[..., 0] - cx) * scale + PIXELS / 2.0,
                        PIXELS / 2.0 - (p[..., 1] - cy) * scale)
            # Floors, the large ones as polygons, the rest as their pixel.
            fi = np.flatnonzero(flat)
            pa, pb, pc = (np.stack(px(p[fi]), axis=1) for p in (a, b, c))
            area = 0.5 * np.abs((pb[:, 0] - pa[:, 0]) * (pc[:, 1] - pa[:, 1])
                                - (pb[:, 1] - pa[:, 1]) * (pc[:, 0] - pa[:, 0]))
            high = mid[fi] > fz + 0.3
            order = np.argsort(-area)
            big = order[:MAX_POLYGONS][area[order[:MAX_POLYGONS]] > 1.0]
            small = np.setdiff1d(order, big, assume_unique=True)
            if len(small):
                cen = (pa[small] + pb[small] + pc[small]) / 3.0
                ij = np.round(cen).astype(int)
                ok = ((ij[:, 0] >= 0) & (ij[:, 0] < PIXELS)
                      & (ij[:, 1] >= 0) & (ij[:, 1] < PIXELS))
                buf[ij[ok, 1], ij[ok, 0]] = np.where(
                    high[small][ok, None], np.array(_RAISED_BGRA, np.uint8),
                    np.array(_FLOOR_BGRA, np.uint8))
        img = QImage(buf.data, PIXELS, PIXELS, PIXELS * 4,
                     QImage.Format_ARGB32_Premultiplied).copy()
        if tris is not None:
            painter = QPainter(img)
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(Qt.NoPen)
            for raised, bgra in ((False, _FLOOR_BGRA), (True, _RAISED_BGRA)):
                painter.setBrush(QColor(bgra[2], bgra[1], bgra[0]))
                for i in big[high[big] == raised]:
                    painter.drawPolygon(QPolygonF([
                        QPointF(*pa[i]), QPointF(*pb[i]), QPointF(*pc[i])]))
            # Walls: each upright triangle seen from above is a segment —
            # its longest side on the plan.
            wi = np.flatnonzero(wall)
            if len(wi):
                pts = [np.stack(px(p[wi]), axis=1) for p in (a, b, c)]
                sides = [(pts[0], pts[1]), (pts[1], pts[2]), (pts[2], pts[0])]
                lens = np.stack([np.hypot(*(q - p).T) for p, q in sides], axis=1)
                pick = np.argmax(lens, axis=1)
                p0 = np.choose(pick[:, None], [s[0] for s in sides])
                p1 = np.choose(pick[:, None], [s[1] for s in sides])
                longest = lens[np.arange(len(pick)), pick]
                keep = np.flatnonzero(longest > 0.3)
                keep = keep[np.argsort(-longest[keep])[:MAX_LINES]]
                pen = QPen(QColor(36, 40, 46), 2.0)
                pen.setCapStyle(Qt.RoundCap)
                painter.setPen(pen)
                painter.drawLines([QLineF(*p, *q) for p, q in
                                   zip(p0[keep], p1[keep])])
            painter.end()
        self.image = img

    # ---- the frame ------------------------------------------------------------------
    def paint(self, viewport, painter, pos, heading, cam_yaw) -> None:
        """The plan in the upper right corner, his arrow on it, and the
        camera's view as a faint wedge."""
        from PySide6.QtCore import QPointF, QRectF, Qt
        from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF
        if self.image is None:
            self.build(pos)
        box = QRectF(viewport.width() - SHOWN - MARGIN, MARGIN, SHOWN, SHOWN)
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(box, 10, 10)
        painter.save()
        painter.setClipPath(clip)
        cx, cy, _fz = self.centre
        k = SHOWN / SPAN
        # The plan, moved so its centre sits where it belongs relative to
        # him: he stays in the middle and the plan slides under him.
        ox = box.center().x() - (pos[0] - cx) * k
        oy = box.center().y() + (pos[1] - cy) * k
        painter.fillRect(box, QColor(28, 32, 38, 200))
        painter.drawImage(QRectF(ox - SHOWN / 2.0, oy - SHOWN / 2.0, SHOWN, SHOWN),
                          self.image)
        c = box.center()
        # The camera's view: a light wedge the way it looks.
        wedge = QPainterPath(c)
        wedge.arcTo(QRectF(c.x() - 40, c.y() - 40, 80, 80),
                    math.degrees(cam_yaw) - 30.0, 60.0)
        wedge.closeSubpath()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(255, 255, 255, 45))
        painter.drawPath(wedge)
        # Him: an orange arrow the way he faces.
        fx, fy = math.cos(heading), -math.sin(heading)     # screen y is down
        rx, ry = -fy, fx
        tip = QPointF(c.x() + fx * 9, c.y() + fy * 9)
        left = QPointF(c.x() - fx * 6 + rx * 6, c.y() - fy * 6 + ry * 6)
        back = QPointF(c.x() - fx * 3, c.y() - fy * 3)
        right = QPointF(c.x() - fx * 6 - rx * 6, c.y() - fy * 6 - ry * 6)
        painter.setPen(QPen(QColor(255, 255, 255), 1.5))
        painter.setBrush(QColor(255, 115, 20))
        painter.drawPolygon(QPolygonF([tip, left, back, right]))
        painter.restore()
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box, 10, 10)
