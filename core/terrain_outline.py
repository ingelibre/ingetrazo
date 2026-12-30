# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A terrain's outline (Draw ▸ Terrain ▸ Terrain from Scratch).

A terrain from scratch can take any shape: with a face selected (or a
closed run of edges), the tool fills that outline with the grid of
triangles — :func:`fill_outline`: the grid laid over its box, the outline
cut into it, what falls outside taken away.

The outline stays editable: with the terrain selected, its corners can be
dragged and new ones added (``tools/terrain_outline.py``). The grid is
then laid again inside the new outline and **keeps the relief**: where
there was ground, each new point takes its height; what is added outside
starts at the height of the nearest ground (:func:`reshaped`). A terrain
with live platforms (:mod:`core.terrain_platform`) has its base reshaped
and its platforms stamped in again, so they stay live.

The outline (plan points, counter-clockwise, in the terrain's own
coordinates) is read off the rim of its mesh, straight runs merged — so it
follows the terrain wherever it is moved, and an older grid or one built
from contours has one too; too many corners to drag (a contour terrain's
ragged rim) give no outline at all. The cell size is kept in the
terrain's ``ext``.
"""
from __future__ import annotations

import math
from typing import Optional

from PySide6.QtGui import QVector3D

from core.history import Command

#: The most corners an outline offers handles for.
MAX_CORNERS = 64
#: The ``ext`` key shared with the grid switch and the platforms.
TERRAIN_KEY = "terrain"
#: Plan tolerance (model units).
SNAP = 1e-3
#: A point this close (model units) to the line through its neighbours is
#: on a straight run of the outline: cutting the outline in snaps points
#: by up to :data:`SNAP`, and the mesh keeps them in single precision.
STRAIGHT = 2.0 * SNAP


def _ccw(pts) -> bool:
    area = 0.0
    for i, (x0, y0) in enumerate(pts):
        x1, y1 = pts[(i + 1) % len(pts)]
        area += x0 * y1 - x1 * y0
    return area >= 0.0


def tidy(poly) -> list:
    """``poly`` counter-clockwise, without repeated points or corners on a
    straight run."""
    pts = [(float(x), float(y)) for x, y in poly]
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > SNAP:
            out.append(p)
    if len(out) > 1 and math.hypot(out[0][0] - out[-1][0],
                                   out[0][1] - out[-1][1]) <= SNAP:
        out.pop()
    changed = True
    while changed and len(out) > 3:
        changed = False
        for i in range(len(out)):
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            ux, uy = b[0] - a[0], b[1] - a[1]
            vx, vy = c[0] - b[0], c[1] - b[1]
            lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
            # How far b stands off the line a-c: the mesh keeps its points
            # in single precision, so a point on a slanted side is off by a
            # few millionths of a metre — still on it.
            wx, wy = c[0] - a[0], c[1] - a[1]
            lw = math.hypot(wx, wy)
            off = abs(wx * (b[1] - a[1]) - wy * (b[0] - a[0])) / lw                 if lw > SNAP else 0.0
            if lu < SNAP or lv < SNAP or off <= STRAIGHT:
                if ux * vx + uy * vy >= 0.0 or lu < SNAP or lv < SNAP:
                    out.pop(i)
                    changed = True
                    break
    if len(out) >= 3 and not _ccw(out):
        out.reverse()
    return out


# ---- Filling an outline ------------------------------------------------------

def _inside(xs, ys, poly):
    import numpy as np
    from core.terrain_platform import _distances
    d, _s = _distances(xs, ys, poly)
    return np.asarray(d) < -SNAP


def fill_outline(poly, z: float, cell: float, relief: float = 0.0,
                 seed=None):
    """A terrain mesh filling the plan outline ``poly`` at level ``z``: the
    grid of :func:`core.terrain_mesh.grid_terrain` over its box, the
    outline cut in and shown, what lies outside taken away. ``None`` for
    an outline with no area."""
    from core.terrain_mesh import (MIN_SIZE, grid_terrain, imprint_segments,
                                   terrain_mesh)
    poly = tidy(poly)
    if len(poly) < 3:
        return None
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    if max(xs) - min(xs) < MIN_SIZE or max(ys) - min(ys) < MIN_SIZE:
        return None
    vertices, triangles = grid_terrain(QVector3D(min(xs), min(ys), z),
                                       QVector3D(max(xs), max(ys), z),
                                       cell, relief, seed)
    if not triangles:
        return None
    mesh = terrain_mesh(vertices, triangles)
    _cut_to(mesh, poly)
    return mesh if mesh.faces else None


def _cut_to(mesh, poly) -> None:
    """Cut the outline into ``mesh`` and drop what lies outside it."""
    from core.terrain_mesh import imprint_segments
    import numpy as np
    level = 0.0
    if mesh.vertices:
        level = sum(v.position.z() for v in mesh.vertices) / len(mesh.vertices)
    ring = [QVector3D(x, y, level) for x, y in poly]
    imprint_segments(mesh, list(zip(ring, ring[1:] + ring[:1])))
    cx = np.array([sum(v.position.x() for v in f.loop) / len(f.loop)
                   for f in mesh.faces])
    cy = np.array([sum(v.position.y() for v in f.loop) / len(f.loop)
                   for f in mesh.faces])
    keep = _inside(cx, cy, poly) if len(cx) else np.zeros(0, dtype=bool)
    for f, k in zip(list(mesh.faces), keep):
        if not k:
            mesh.remove_face(f)
    for e in [e for e in mesh.edges if not e.faces]:
        mesh.remove_edge(e)
    mesh.prune_orphan_vertices()


def outline_group(poly, z: float, cell: float, relief: float = 0.0):
    """A new terrain group filling ``poly`` (world plan points) at level
    ``z``, its grid shown and its outline recorded; ``None`` for a shape
    with no area."""
    from core.group import Group
    from core.i18n import tr
    from core.terrain_mesh import set_grid_shown
    mesh = fill_outline(poly, z, cell, relief)
    if mesh is None:
        return None
    group = Group(mesh, tr("Terrain"))
    set_grid_shown(group, True)
    set_outline(group, poly, cell)
    return group


# ---- Reading a terrain's outline ---------------------------------------------

def _entry(terrain) -> dict:
    ext = getattr(terrain, "ext", None)
    e = ext.get(TERRAIN_KEY) if isinstance(ext, dict) else None
    return e if isinstance(e, dict) else {}


def set_outline(terrain, poly, cell: Optional[float] = None) -> None:
    """Record the cell size ``terrain`` was laid with. The outline itself
    is not kept: it is always read off the mesh's rim (:func:`outline`),
    so it goes wherever Move, Rotate or Scale take the terrain."""
    if cell is None:
        return
    ext = dict(terrain.ext) if isinstance(getattr(terrain, "ext", None),
                                          dict) else {}
    entry = dict(ext.get(TERRAIN_KEY) or {})
    entry["cell"] = float(cell)
    ext[TERRAIN_KEY] = entry
    terrain.ext = ext


def rim(mesh) -> list:
    """The plan outline of ``mesh``'s longest boundary loop, tidied; ``[]``
    when it has none."""
    nxt = {}
    for e in mesh.edges:
        if len(e.faces) != 1:
            continue
        f = e.faces[0]
        loop = f.loop
        n = len(loop)
        for i in range(n):
            a, b = loop[i], loop[(i + 1) % n]
            if {id(a), id(b)} == {id(e.v0), id(e.v1)}:
                nxt[id(a)] = b
                break
    best = []
    seen = set()
    for start_id, v in list(nxt.items()):
        if start_id in seen:
            continue
        loop = []
        cur_id = start_id
        guard = 0
        cur = None
        while cur_id in nxt and cur_id not in seen and guard < 1_000_000:
            seen.add(cur_id)
            cur = nxt[cur_id]
            loop.append(cur)
            cur_id = id(cur)
            guard += 1
        if len(loop) > len(best):
            best = loop
    return tidy([(v.position.x(), v.position.y()) for v in best])


def outline(terrain) -> Optional[list]:
    """``terrain``'s outline (plan points, its own coordinates), or
    ``None`` when it has no draggable one."""
    # Read off the rim, which takes a walk round the whole mesh: kept while
    # the mesh stands still (Select asks on every hover).
    mesh = terrain.mesh
    key = (id(terrain), id(mesh), getattr(mesh, "_mut_serial", None),
           len(mesh.vertices), id((terrain.ext or {}).get(TERRAIN_KEY)))
    hit = _RIM_CACHE.get(key)
    if hit is not None:
        return list(hit) if hit else None
    from core.terrain_platform import base_mesh, has_base
    pts = rim(base_mesh(terrain) if has_base(terrain) else mesh)
    if len(pts) < 3 or len(pts) > MAX_CORNERS:
        pts = []
    if len(_RIM_CACHE) > 32:
        _RIM_CACHE.clear()
    _RIM_CACHE[key] = pts
    return list(pts) if pts else None


_RIM_CACHE: dict = {}


def cell_of(terrain) -> float:
    """The cell size the terrain was laid with, or the median length of its
    sides along X and Y."""
    stored = _entry(terrain).get("cell")
    if stored:
        return float(stored)
    lengths = []
    for e in terrain.mesh.edges:
        dx = abs(e.a.x() - e.b.x())
        dy = abs(e.a.y() - e.b.y())
        if dx < SNAP < dy or dy < SNAP < dx:
            lengths.append(max(dx, dy))
    if not lengths:
        return 1.0
    lengths.sort()
    return lengths[len(lengths) // 2]


# ---- Keeping the relief ------------------------------------------------------

class _Surface:
    """Heights of an old ground at plan points: on it, from the triangle
    the point falls in; off it, the nearest old point's."""

    def __init__(self, mesh) -> None:
        import numpy as np
        rows = []
        for f in mesh.faces:
            loop = [v.position for v in f.loop]
            for k in range(1, len(loop) - 1):
                a, b, c = loop[0], loop[k], loop[k + 1]
                rows.append((a.x(), a.y(), a.z(), b.x(), b.y(), b.z(),
                             c.x(), c.y(), c.z()))
        self.tris = np.array(rows, dtype=np.float64).reshape(-1, 9)
        self.points = np.array([(v.position.x(), v.position.y(),
                                 v.position.z()) for v in mesh.vertices],
                               dtype=np.float64).reshape(-1, 3)
        self.attrs = _common_attrs(mesh)
        t = self.tris
        lo_x = np.minimum(np.minimum(t[:, 0], t[:, 3]), t[:, 6])
        hi_x = np.maximum(np.maximum(t[:, 0], t[:, 3]), t[:, 6])
        lo_y = np.minimum(np.minimum(t[:, 1], t[:, 4]), t[:, 7])
        hi_y = np.maximum(np.maximum(t[:, 1], t[:, 4]), t[:, 7])
        # Triangles in buckets of about their own size: a point looks only
        # at the few in its bucket (a fine terrain has tens of thousands).
        size = float(np.median(np.maximum(hi_x - lo_x, hi_y - lo_y))) \
            if len(t) else 1.0
        self._size = max(size, 1e-6)
        self._buckets = {}
        for k in range(len(t)):
            for bx in range(int(math.floor(lo_x[k] / self._size)),
                            int(math.floor(hi_x[k] / self._size)) + 1):
                for by in range(int(math.floor(lo_y[k] / self._size)),
                                int(math.floor(hi_y[k] / self._size)) + 1):
                    self._buckets.setdefault((bx, by), []).append(k)

    def heights(self, xs, ys):
        import numpy as np
        xs = np.asarray(xs, dtype=np.float64)
        ys = np.asarray(ys, dtype=np.float64)
        out = np.full(xs.shape, np.nan)
        t = self.tris
        for i, (x, y) in enumerate(zip(xs, ys)):
            cand = self._buckets.get((int(math.floor(x / self._size)),
                                      int(math.floor(y / self._size))), ())
            for k in cand:
                ax, ay, az, bx, by, bz, cx, cy, cz = t[k]
                det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
                if abs(det) < 1e-18:
                    continue
                l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / det
                l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / det
                l3 = 1.0 - l1 - l2
                if l1 >= -1e-9 and l2 >= -1e-9 and l3 >= -1e-9:
                    out[i] = l1 * az + l2 * bz + l3 * cz
                    break
        miss = np.nonzero(np.isnan(out))[0]
        if len(miss) and len(self.points):
            p = self.points
            for i in miss:
                d2 = (p[:, 0] - xs[i]) ** 2 + (p[:, 1] - ys[i]) ** 2
                out[i] = p[int(np.argmin(d2)), 2]
        return np.nan_to_num(out)


def _common_attrs(mesh) -> dict:
    """The paint most of the ground wears (its face attributes)."""
    counts = {}
    for f in mesh.faces:
        key = repr(sorted(f.attrs.items()))
        n, _a = counts.get(key, (0, None))
        counts[key] = (n + 1, f.attrs)
    if not counts:
        return {}
    return dict(max(counts.values(), key=lambda c: c[0])[1])


def reshaped(mesh, poly, cell: float):
    """A new ground filling ``poly``, keeping the relief of ``mesh``: each
    point of the new grid at the old ground's height there, or the nearest
    old point's off it; painted as most of the old ground was."""
    surf = _Surface(mesh)
    new = fill_outline(poly, 0.0, cell)
    if new is None:
        return None
    verts = list(new.vertices)
    xs = [v.position.x() for v in verts]
    ys = [v.position.y() for v in verts]
    zs = surf.heights(xs, ys)
    for v, x, y, z in zip(verts, xs, ys, zs):
        new.place_vertex(v, QVector3D(x, y, float(z)))
    if surf.attrs:
        for f in new.faces:
            f.attrs.update(surf.attrs)
    return new


class ReshapeTerrainCommand(Command):
    """Give ``terrain`` the outline ``poly`` (plan points, its own
    coordinates): the grid laid again inside it, keeping the relief. With
    live platforms, the base is reshaped and the platforms stamped in
    again. One undo step."""

    keeps_paint = True

    def __init__(self, terrain, poly) -> None:
        self.terrain = terrain
        self.poly = tidy(poly)
        self.ok = False
        self._before = None
        self._after = None

    def do(self, scene) -> None:
        import copy
        from core import terrain_platform as tp
        t = self.terrain
        if self._after is not None:
            t.mesh.restore_state(self._after[0])
            t.ext = copy.deepcopy(self._after[1])
            tp._dirty(scene)
            return
        self._before = (t.mesh.capture_state(), copy.deepcopy(t.ext))
        cell = cell_of(t)
        if tp.has_base(t):
            base = reshaped(tp.base_mesh(t), self.poly, cell)
            if base is not None:
                tp._set_entry(t, base=tp._pack(base))
                made = tp.rebuilt(t)
                t.mesh.restore_state(made.capture_state())
                tp._set_entry(t, sig=tp.signature(t),
                              fp=tp.mesh_print(t.mesh))
                self.ok = True
        else:
            new = reshaped(t.mesh, self.poly, cell)
            if new is not None:
                t.mesh.restore_state(new.capture_state())
                self.ok = True
        if self.ok:
            set_outline(t, self.poly, cell)
        self._after = (t.mesh.capture_state(), copy.deepcopy(t.ext))
        tp._dirty(scene)

    def undo(self, scene) -> None:
        import copy
        from core import terrain_platform as tp
        mesh_state, ext = self._before
        self.terrain.mesh.restore_state(mesh_state)
        self.terrain.ext = copy.deepcopy(ext)
        tp._dirty(scene)


# ---- The selection as an outline ---------------------------------------------

def selected_outline(scene):
    """``(world points, level)`` of the outline the selection gives: one
    face's outer loop, or a closed run of selected edges; ``None``
    otherwise."""
    got = selected_shape(scene)
    return None if got is None else got[:2]


def selected_shape(scene):
    """``(world points, level, face)``: :func:`selected_outline` and the
    face it came from (``None`` for a run of edges)."""
    from core.mesh import Edge, Face
    sel = list(getattr(scene, "selection", ()) or ())
    faces = [s for s in sel if isinstance(s, Face)]
    face = None
    if len(faces) == 1:
        face = faces[0]
        pts = [QVector3D(v.position) for v in face.loop]
    else:
        edges = [s for s in sel if isinstance(s, Edge)]
        if len(edges) < 3 or len(edges) != len(sel):
            return None
        pts = _closed_run(edges)
        if pts is None:
            return None
    if len(pts) < 3:
        return None
    level = sum(p.z() for p in pts) / len(pts)
    return pts, level, face


def _closed_run(edges):
    """The points of ``edges`` chained into one closed loop, or ``None``."""
    by = {}
    for e in edges:
        by.setdefault(id(e.v0), []).append(e)
        by.setdefault(id(e.v1), []).append(e)
    if any(len(v) != 2 for v in by.values()):
        return None
    first = edges[0]
    pts = [QVector3D(first.v0.position)]
    cur_v, prev = first.v1, first
    used = {id(first)}
    while id(cur_v) != id(first.v0):
        pts.append(QVector3D(cur_v.position))
        nxt = [e for e in by[id(cur_v)] if e is not prev][0]
        if id(nxt) in used:
            return None
        used.add(id(nxt))
        cur_v = nxt.v1 if nxt.v0 is cur_v else nxt.v0
        prev = nxt
    return pts if len(used) == len(edges) else None
