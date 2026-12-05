# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The handles of a terrain's outline (:mod:`core.terrain_outline`), shown
by Select on the selected terrain — the same as a platform's corners:

- a white **corner** — drag it to move that corner of the terrain;
- a green square in the middle of a side — **add** a corner there.

A drag ends in one :class:`core.terrain_outline.ReshapeTerrainCommand` on
release: the grid is laid again inside the new outline, keeping the
relief.
"""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D

from core import terrain_outline as to
from core.i18n import tr
from tools.terrain_platform import ADD, CORNER, HANDLE_PX, _local, _world


#: The last answer of :func:`selected_terrain`, with what it was worked
#: out from: Select asks on every hover and every paint.
_SELECTED: dict = {}


def selected_terrain(viewport):
    """The terrain group the selection is — one closed terrain whose
    outline can be dragged — or ``None``.

    Only a group marked as a terrain (``ext["terrain"]``: the Terrain tools
    mark theirs, and «Show Grid» marks any other): an imported open surface
    with soft edges looks like one, but dragging its rim would lay it again
    as a terrain grid. And no walk over the mesh: the answer is kept while
    the scene, the selection and the mesh stand still."""
    from core.group import Group
    from core.terrain_mesh import is_terrain
    from core.terrain_platform import is_platform
    scene = viewport.scene
    sel = getattr(scene, "selection", ()) or ()
    if len(sel) != 1:
        return None
    g = next(iter(sel))
    if not isinstance(g, Group) or not is_terrain(g):
        return None
    mesh = g.mesh
    key = (id(scene), getattr(scene, "version", None), id(g), id(mesh),
           getattr(mesh, "_mut_serial", None), len(mesh.vertices),
           id(getattr(scene, "edit_group", None)), id(g.ext.get("terrain")))
    if _SELECTED.get("key") != key:
        _SELECTED["key"] = key
        _SELECTED["hit"] = not (
            is_platform(g) or g is getattr(scene, "edit_group", None)
            or g.is_component() or to.outline(g) is None)
    return g if _SELECTED["hit"] else None


_Z_CACHE: dict = {}


def corner_heights(terrain, poly) -> list:
    """The ground's height at each outline point: the nearest point of
    the terrain's mesh (cached while the mesh stands still)."""
    import numpy as np
    mesh = terrain.mesh
    key = (id(mesh), getattr(mesh, "_mut_serial", None), len(mesh.vertices))
    pts = _Z_CACHE.get(key)
    if pts is None:
        pts = np.array([(v.position.x(), v.position.y(), v.position.z())
                        for v in mesh.vertices], dtype=np.float64)
        _Z_CACHE.clear()
        _Z_CACHE[key] = pts
    if not len(pts):
        return [0.0] * len(poly)
    out = []
    for x, y in poly:
        d2 = (pts[:, 0] - x) ** 2 + (pts[:, 1] - y) ** 2
        out.append(float(pts[int(np.argmin(d2)), 2]))
    return out


def handles(viewport, terrain, poly) -> list:
    """``[(kind, index, (sx, sy)), ...]`` on screen."""
    px = viewport._world_to_pixel
    zs = corner_heights(terrain, poly)
    out = []
    n = len(poly)
    for k, (x, y) in enumerate(poly):
        p = px(_world(terrain, x, y, zs[k]))
        if p is not None:
            out.append((CORNER, k, p))
    for k in range(n):
        (x0, y0), (x1, y1) = poly[k], poly[(k + 1) % n]
        p = px(_world(terrain, (x0 + x1) * 0.5, (y0 + y1) * 0.5,
                      (zs[k] + zs[(k + 1) % n]) * 0.5))
        if p is not None:
            out.append((ADD, k, p))
    return out


def pick(viewport, terrain, poly, sx, sy):
    """``(kind, index)`` of the handle under the cursor, or ``None``:
    the nearest; a corner wins a near tie."""
    best = None
    for kind, k, (hx, hy) in handles(viewport, terrain, poly):
        d = math.hypot(hx - sx, hy - sy)
        if d > HANDLE_PX:
            continue
        rank = d + (0.0 if kind == CORNER else 2.0)
        if best is None or rank < best[0]:
            best = (rank, kind, k)
    return None if best is None else (best[1], best[2])


class Drag:
    """An outline handle being dragged."""

    def __init__(self, viewport, terrain, kind, index, sx, sy) -> None:
        self.terrain = terrain
        poly = list(to.outline(terrain))
        self.moved = False
        if kind == ADD:
            k = index
            x0, y0 = poly[k]
            x1, y1 = poly[(k + 1) % len(poly)]
            poly.insert(k + 1, ((x0 + x1) * 0.5, (y0 + y1) * 0.5))
            index = k + 1
            self.moved = True
        self.start = poly
        self.poly = list(poly)
        self.index = index
        self.kind = CORNER
        self.press = (sx, sy)
        self._z = corner_heights(terrain, [poly[index]])[0]
        self._grab = self._hit(viewport, sx, sy)

    def _hit(self, viewport, sx, sy):
        o, d = viewport._pixel_to_ray(sx, sy)
        if o is None or d is None:
            return None
        lo = _local(self.terrain, o)
        ld = _local(self.terrain, o + d) - lo
        if abs(ld.z()) < 1e-9:
            return None
        t = (self._z - lo.z()) / ld.z()
        if t <= 0.0:
            return None
        p = lo + ld * t
        return p.x(), p.y()

    def hover(self, viewport, sx, sy) -> None:
        if math.hypot(sx - self.press[0], sy - self.press[1]) >= 3.0:
            self.moved = True
        hit = self._hit(viewport, sx, sy)
        if hit is None or self._grab is None:
            return
        x, y = self.start[self.index]
        poly = list(self.start)
        poly[self.index] = (x + hit[0] - self._grab[0],
                            y + hit[1] - self._grab[1])
        self.poly = poly

    def command(self):
        if not self.moved:
            return None
        return to.ReshapeTerrainCommand(self.terrain, self.poly)


def draw(viewport, painter, terrain, poly, hover=None, drag=None) -> None:
    """The outline and its handles, over the view."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPen, QPolygonF
    px = viewport._world_to_pixel
    zs = corner_heights(terrain, poly)
    ring = [px(_world(terrain, x, y, z)) for (x, y), z in zip(poly, zs)]
    painter.save()
    painter.setRenderHint(painter.RenderHint.Antialiasing, True)
    if all(p is not None for p in ring):
        painter.setPen(QPen(QColor(205, 120, 40), 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF([QPointF(*p) for p in ring]))
    for kind, k, (x, y) in handles(viewport, terrain, poly):
        lit = hover == (kind, k) or (drag is not None and kind == CORNER
                                     and k == drag.index)
        if kind == CORNER:
            painter.setPen(QPen(QColor(60, 60, 60), 1.5))
            painter.setBrush(QColor(255, 210, 120) if lit else Qt.white)
            painter.drawEllipse(QPointF(x, y), 6.0, 6.0)
        else:
            painter.setPen(QPen(QColor(59, 109, 17), 1.0))
            painter.setBrush(QColor(151, 196, 89))
            painter.drawRect(QRectF(x - 4.5, y - 4.5, 9.0, 9.0))
    painter.restore()


def hint(kind) -> str:
    return {
        CORNER: tr("Drag to move this corner of the terrain; Delete takes it away"),
        ADD: tr("Drag to add a corner to the terrain here"),
    }.get(kind, "")
