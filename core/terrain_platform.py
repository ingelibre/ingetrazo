# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Platforms that stay editable after Stamp (Draw ▸ Terrain).

A platform is a group of its own, nested in the terrain's group: one
level face — the platform — whose outline is the footprint. Round it the
terrain falls (or rises) back to the ground at a slope given per side as
a percentage (33 % = one metre of height for three of plan distance), so
the slope reaches far where the drop is big and stays close where it is
small. Under the platform the terrain has a hole: the platform's face is
the only surface there.

The terrain keeps what it was before any platform — its **base**, in the
group's ``ext`` (saved in the .igz, carried by copies). Whenever a
platform changes — dragged by its handles, moved, copied, erased, or
edited inside its group with any tool — the terrain is made again from
the base with every platform stamped into it in turn: so a platform can
be reshaped any number of times and the ground never wears out.

That happens after each command, as a follow-up the history folds into
the same undo step (:func:`follow`, like :mod:`core.openings`). If the
terrain itself is edited by something else — Deform, Drape, a line drawn
on it — the base no longer describes it: the platforms are **settled**
(they stay where they are, but the terrain is not made again any more),
and the history says so.
"""
from __future__ import annotations

import copy
import math
from typing import Optional

from PySide6.QtGui import QVector3D

from core.history import Command

#: The slope a new platform's sides take, in percent (rise over run).
DEFAULT_SLOPE = 33.0
#: The gentlest and steepest slope a side accepts, in percent.
MIN_SLOPE = 1.0
MAX_SLOPE = 1000.0
#: The ``ext`` key of a platform group.
PLATFORM_KEY = "platform"
#: The ``ext`` key of the terrain (shared with the grid switch).
TERRAIN_KEY = "terrain"
#: Closer than this in plan (model units) is on the outline.
SNAP = 1e-3


# ---- Reading a platform ------------------------------------------------------

def is_platform(group) -> bool:
    ext = getattr(group, "ext", None)
    return isinstance(ext, dict) and isinstance(ext.get(PLATFORM_KEY), dict)


def platforms_of(terrain) -> list:
    """The platform groups nested in ``terrain``, in order."""
    return [c for c in getattr(terrain, "children", None) or ()
            if is_platform(c)]


def _face_area(face) -> float:
    pts = [v.position for v in face.loop]
    a = 0.0
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        a += p.x() * q.y() - q.x() * p.y()
    return abs(a) * 0.5


def footprint(platform):
    """``(points, height)`` of ``platform``: the outline of its largest face
    in its terrain's coordinates (counter-clockwise seen from above) and
    the level it stands at; ``None`` when it has no face."""
    faces = list(getattr(platform.mesh, "faces", ()) or ())
    if not faces:
        return None
    face = max(faces, key=_face_area)
    xf = getattr(platform, "xform", None)
    pts = [xf.map(v.position) if xf is not None else QVector3D(v.position)
           for v in face.loop]
    if len(pts) < 3:
        return None
    h = sum(p.z() for p in pts) / len(pts)
    return [(p.x(), p.y()) for p in pts], h


def _ccw(pts) -> bool:
    area = 0.0
    for i, (x0, y0) in enumerate(pts):
        x1, y1 = pts[(i + 1) % len(pts)]
        area += x0 * y1 - x1 * y0
    return area >= 0.0


def slopes(platform, n: int) -> list:
    """The ``n`` side slopes (percent) of ``platform``, one per side of its
    outline. A platform reshaped by hand to a different number of sides
    gives every side the slope its sides mostly had."""
    raw = (platform.ext.get(PLATFORM_KEY) or {}).get("slopes") or []
    vals = [min(max(float(s), MIN_SLOPE), MAX_SLOPE) for s in raw]
    if len(vals) == n:
        return vals
    common = (max(set(vals), key=vals.count) if vals else DEFAULT_SLOPE)
    return [common] * n


def describe(platform):
    """``(points, height, slopes)`` of ``platform`` or ``None``."""
    got = footprint(platform)
    if got is None:
        return None
    pts, h = got
    sl = slopes(platform, len(pts))
    if not _ccw(pts):
        # Reversed, side k is the old side n - 2 - k.
        n = len(pts)
        pts = pts[::-1]
        sl = [sl[(n - 2 - k) % n] for k in range(n)]
    return pts, h, sl


# ---- The terrain's base ------------------------------------------------------

def _entry(terrain) -> dict:
    ext = getattr(terrain, "ext", None)
    e = ext.get(TERRAIN_KEY) if isinstance(ext, dict) else None
    return e if isinstance(e, dict) else {}


def has_base(terrain) -> bool:
    return isinstance(_entry(terrain).get("base"), dict)


def _pack(mesh) -> dict:
    from formats.igz import _mesh_json
    return _mesh_json(mesh)


_BASE_CACHE: dict = {}


def base_mesh(terrain):
    """A fresh :class:`core.mesh.Mesh` of ``terrain``'s base (a new one on
    every call: the caller cuts it up)."""
    from core.mesh import Mesh
    from formats.igz import _load_mesh
    payload = _entry(terrain).get("base")
    if not isinstance(payload, dict):
        return None
    mesh = Mesh()
    _load_mesh(mesh, copy.deepcopy(payload))
    return mesh


def ground_z(terrain, x: float, y: float) -> Optional[float]:
    """The base ground's height at plan ``(x, y)`` (terrain coordinates),
    ``None`` off it. Read off a small cache, so a handle drag can ask on
    every frame."""
    payload = _entry(terrain).get("base")
    if not isinstance(payload, dict):
        return None
    key = (id(terrain), id(payload))
    tris = _BASE_CACHE.get(key)
    if tris is None:
        import numpy as np
        mesh = base_mesh(terrain)
        rows = []
        for f in mesh.faces:
            loop = [v.position for v in f.loop]
            for k in range(1, len(loop) - 1):
                a, b, c = loop[0], loop[k], loop[k + 1]
                rows.append((a.x(), a.y(), a.z(), b.x(), b.y(), b.z(),
                             c.x(), c.y(), c.z()))
        tris = np.array(rows, dtype=np.float64).reshape(-1, 9)
        _BASE_CACHE.clear()
        _BASE_CACHE[key] = tris
    if not len(tris):
        return None
    ax, ay, az = tris[:, 0], tris[:, 1], tris[:, 2]
    bx, by, bz = tris[:, 3], tris[:, 4], tris[:, 5]
    cx, cy, cz = tris[:, 6], tris[:, 7], tris[:, 8]
    det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    ok = abs(det) > 1e-18
    det = det + (~ok)
    l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / det
    l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / det
    l3 = 1.0 - l1 - l2
    inside = ok & (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
    import numpy as np
    idx = np.nonzero(inside)[0]
    if not len(idx):
        return None
    k = int(idx[0])
    return float(l1[k] * az[k] + l2[k] * bz[k] + l3[k] * cz[k])


# ---- Stamping ---------------------------------------------------------------

def _distances(px, py, poly):
    """``(signed distance, nearest side)`` in plan from points to the
    closed polygon ``poly``: negative inside."""
    import numpy as np
    px = np.asarray(px, dtype=np.float64)
    py = np.asarray(py, dtype=np.float64)
    best = np.full(px.shape, np.inf)
    side = np.zeros(px.shape, dtype=np.int64)
    inside = np.zeros(px.shape, dtype=bool)
    n = len(poly)
    for k in range(n):
        x0, y0 = poly[k]
        x1, y1 = poly[(k + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        l2 = dx * dx + dy * dy
        if l2 > 1e-24:
            t = np.clip(((px - x0) * dx + (py - y0) * dy) / l2, 0.0, 1.0)
        else:
            t = np.zeros(px.shape)
        d = np.hypot(px - (x0 + t * dx), py - (y0 + t * dy))
        closer = d < best
        best = np.where(closer, d, best)
        side = np.where(closer, k, side)
        if dy != 0.0:
            crosses = (y0 > py) != (y1 > py)
            xi = x0 + (py - y0) * dx / dy
            inside ^= crosses & (px < xi)
    return np.where(inside, -best, best), side


def _blended_slopes(xs, ys, poly, side_slopes, d):
    """The slope (percent) each outside point takes. In front of a side —
    its nearest point inside the side — that side's own slope, exactly.
    In the fan round an outward corner, where the nearest point is the
    corner itself, the slope turns from the one side's to the next one's
    with the angle round the corner (eased at both ends): no crease where
    the nearest side changes, and the slope's contours run round the
    corner in concentric arcs. ``poly`` turns counter-clockwise."""
    import numpy as np
    sl = np.asarray(side_slopes, dtype=np.float64)
    n = len(sl)
    if np.all(sl == sl[0]):
        return np.full(np.shape(d), sl[0])
    px = np.asarray(xs, dtype=np.float64)[:, None]
    py = np.asarray(ys, dtype=np.float64)[:, None]
    a = np.asarray(poly, dtype=np.float64)
    b = np.roll(a, -1, axis=0)
    ex, ey = (b - a)[:, 0], (b - a)[:, 1]
    l2 = np.maximum(ex * ex + ey * ey, 1e-24)
    t = ((px - a[:, 0]) * ex + (py - a[:, 1]) * ey) / l2
    tc = np.clip(t, 0.0, 1.0)
    each = np.hypot(px - (a[:, 0] + tc * ex), py - (a[:, 1] + tc * ey))
    k = each.argmin(axis=1)
    rows = np.arange(len(k))
    tk = t[rows, k]
    out = sl[k].copy()
    # The corner the nearest point is, and the sides either side of it:
    # ``sa`` ends there, ``sb`` starts there.
    at_end = tk >= 1.0
    at_start = tk <= 0.0
    corner = at_end | at_start
    if not corner.any():
        return out
    sa = np.where(at_end, k, (k - 1) % n)
    sb = (sa + 1) % n
    vx, vy = b[sa, 0], b[sa, 1]
    ln = np.sqrt(l2)
    nx, ny = ey / ln, -ex / ln                     # outward normals
    ux = px[:, 0] - vx
    uy = py[:, 0] - vy
    turn_u = np.arctan2(nx[sa] * uy - ny[sa] * ux, nx[sa] * ux + ny[sa] * uy)
    turn_b = np.arctan2(nx[sa] * ny[sb] - ny[sa] * nx[sb],
                        nx[sa] * nx[sb] + ny[sa] * ny[sb])
    convex = turn_b > 1e-6
    f = np.clip(turn_u / np.where(convex, turn_b, 1.0), 0.0, 1.0)
    f = 0.5 - 0.5 * np.cos(np.pi * f)              # eased
    mix = sl[sa] * (1.0 - f) + sl[sb] * f
    take = corner & convex
    out[take] = mix[take]
    return out


def slope_heights(xs, ys, zs, poly, height: float, side_slopes):
    """New heights for ground points: ``height`` on and inside the plan
    outline ``poly``; outside, the ground falls (or rises) from the
    outline at its nearest side's slope (percent) until it meets the
    ground as it was — filled where the ground is lower, cut where it is
    higher, untouched beyond.

    Where two sides of different slopes meet, the slope passes from one to
    the other gradually (:func:`_blended_slopes`): no crease where the
    nearest side changes, and round the corner the contours of the slope
    run concentric."""
    import numpy as np
    zs = np.asarray(zs, dtype=np.float64)
    d, _side = _distances(xs, ys, poly)
    s = _blended_slopes(xs, ys, poly, side_slopes, d) / 100.0
    out = zs.copy()
    on = d <= SNAP
    out[on] = height
    run = np.maximum(d, 0.0) * s
    fill = (~on) & (zs < height)
    cut = (~on) & (zs > height)
    out[fill] = np.maximum(zs[fill], height - run[fill])
    out[cut] = np.minimum(zs[cut], height + run[cut])
    return out


def stamp(mesh, poly, height: float, side_slopes, hole: bool = True) -> int:
    """Stamp one platform into the ground ``mesh`` (in its own
    coordinates): its outline ``poly`` (plan points) cut into the ground
    and shown, the ground inside taken away (``hole``) or set level, and
    the slopes of :func:`slope_heights` round it. Returns how many ground
    vertices moved."""
    from core.mesh import _key
    from core.terrain_mesh import imprint_segments
    from core.topology import fold_nonplanar_faces
    import numpy as np

    if len(poly) < 3:
        return 0
    ring = [QVector3D(x, y, height) for x, y in poly]
    imprint_segments(mesh, list(zip(ring, ring[1:] + ring[:1])))
    if hole:
        doomed = []
        for f in mesh.faces:
            loop = f.loop
            cx = sum(v.position.x() for v in loop) / len(loop)
            cy = sum(v.position.y() for v in loop) / len(loop)
            d, _s = _distances([cx], [cy], poly)
            if d[0] < -SNAP:
                doomed.append(f)
        for f in doomed:
            mesh.remove_face(f)
        for e in [e for e in mesh.edges if not e.faces]:
            mesh.remove_edge(e)
        mesh.prune_orphan_vertices()
    verts = list(mesh.vertices)
    if not verts:
        return 0
    xs = np.array([v.position.x() for v in verts])
    ys = np.array([v.position.y() for v in verts])
    zs = np.array([v.position.z() for v in verts])
    new = slope_heights(xs, ys, zs, poly, height, side_slopes)
    moved = []
    for v, x, y, z0, z in zip(verts, xs, ys, zs, new):
        if abs(float(z) - float(z0)) < 1e-9:
            continue
        mesh.place_vertex(v, QVector3D(float(x), float(y), float(z)))
        moved.append(v)
    if moved and any(len(f.loop) > 3 or f.hole_loops for f in mesh.faces):
        fold_nonplanar_faces(mesh, moved={_key(v.position) for v in moved})
    return len(moved)


class StampPercentCommand(Command):
    """Stamp a platform for good into loose ground (no group to keep it
    live): the outline cut in, the inside level, the slopes in percent.
    One undo step; ``result`` is how many vertices moved."""

    keeps_paint = True

    def __init__(self, mesh, outline, height: float, slope: float,
                 xform=None) -> None:
        self.mesh = mesh
        self.xform = xform
        self.outline = [QVector3D(p) for p in outline]
        self.height = float(height)
        self.slope = min(max(float(slope), MIN_SLOPE), MAX_SLOPE)
        self.result = 0
        self._before = self._after = None

    def do(self, scene) -> None:
        if self._after is not None:
            self.mesh.restore_state(self._after)
            scene.version += 1
            return
        from core.terrain_mesh import _vertical
        self._before = self.mesh.capture_state()
        if _vertical(self.xform):
            inv = self.xform.inverted()[0] if self.xform is not None else None
            local = [inv.map(QVector3D(p.x(), p.y(), self.height))
                     if inv is not None
                     else QVector3D(p.x(), p.y(), self.height)
                     for p in self.outline]
            poly = [(p.x(), p.y()) for p in local]
            if not _ccw(poly):
                poly.reverse()
            h = sum(p.z() for p in local) / len(local)
            self.result = stamp(self.mesh, poly, h, [self.slope] * len(poly),
                                hole=False)
        self._after = self.mesh.capture_state()
        scene.version += 1

    def undo(self, scene) -> None:
        if self._before is not None:
            self.mesh.restore_state(self._before)
            scene.version += 1


# ---- Making the terrain again ------------------------------------------------

def signature(terrain) -> list:
    """What the terrain's shape depends on: every platform's uid, outline,
    level and slopes, rounded — compared after each command."""
    out = []
    for p in platforms_of(terrain):
        got = describe(p)
        if got is None:
            continue
        pts, h, sl = got
        out.append([p.uid, [[round(x, 6), round(y, 6)] for x, y in pts],
                    round(h, 6), [round(s, 4) for s in sl]])
    return out


def mesh_print(mesh) -> list:
    """A cheap fingerprint of the terrain's own geometry: whether something
    other than its platforms changed it."""
    sx = sz = 0.0
    for v in mesh.vertices:
        p = v.position
        sx += p.x() + 1.000003 * p.y()
        sz += p.z()
    return [len(mesh.vertices), len(mesh.faces), round(sx, 4), round(sz, 4)]


def rebuilt(terrain):
    """The terrain mesh made again: its base with every platform stamped
    in order. ``None`` without a base."""
    mesh = base_mesh(terrain)
    if mesh is None:
        return None
    for p in platforms_of(terrain):
        got = describe(p)
        if got is not None:
            stamp(mesh, *got)
    return mesh


def _set_entry(terrain, **values) -> None:
    ext = dict(terrain.ext) if isinstance(terrain.ext, dict) else {}
    entry = dict(ext.get(TERRAIN_KEY) or {})
    for k, v in values.items():
        if v is None:
            entry.pop(k, None)
        else:
            entry[k] = v
    ext[TERRAIN_KEY] = entry
    terrain.ext = ext


def _ext_state(terrain):
    """The terrain's ``ext`` as it stands, the base shared, not copied (it
    never changes in place)."""
    ext = terrain.ext if isinstance(terrain.ext, dict) else None
    if ext is None:
        return None
    out = dict(ext)
    if isinstance(out.get(TERRAIN_KEY), dict):
        out[TERRAIN_KEY] = dict(out[TERRAIN_KEY])
    return out


def _dirty(scene) -> None:
    scene.version += 1
    from core.history import _dirty_group_chunks
    _dirty_group_chunks(scene)


class RebuildTerrainCommand(Command):
    """The terrain made again after its platforms changed (or its
    platforms settled), already applied when built — the history folds it
    into the command that caused it. Undone by restoring the terrain's
    mesh and ``ext``."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, terrain) -> None:
        self.terrain = terrain
        self.settled = False
        self._mesh_before = terrain.mesh.capture_state()
        self._ext_before = _ext_state(terrain)
        self._mesh_after = None
        self._ext_after = None

    def apply(self, scene, settle: bool = False) -> None:
        t = self.terrain
        if settle:
            self.settled = True
            _set_entry(t, base=None, sig=None, fp=None)
        else:
            mesh = rebuilt(t)
            if mesh is not None:
                t.mesh.restore_state(mesh.capture_state())
            _set_entry(t, sig=signature(t), fp=mesh_print(t.mesh))
        self._mesh_after = t.mesh.capture_state()
        self._ext_after = _ext_state(t)
        _dirty(scene)

    def do(self, scene) -> None:
        self.terrain.mesh.restore_state(self._mesh_after)
        self.terrain.ext = _ext_state_copy(self._ext_after)
        _dirty(scene)

    def undo(self, scene) -> None:
        self.terrain.mesh.restore_state(self._mesh_before)
        self.terrain.ext = _ext_state_copy(self._ext_before)
        _dirty(scene)


def _ext_state_copy(ext):
    if ext is None:
        return None
    out = dict(ext)
    if isinstance(out.get(TERRAIN_KEY), dict):
        out[TERRAIN_KEY] = dict(out[TERRAIN_KEY])
    return out


def live_terrains(scene) -> list:
    """Every group of the document whose terrain keeps a base."""
    out = []
    stack = list(getattr(scene, "groups", ()) or ())
    seen = set()
    while stack:
        g = stack.pop()
        if id(g) in seen:
            continue
        seen.add(id(g))
        if has_base(g):
            out.append(g)
        stack.extend(getattr(g, "children", None) or ())
    return out


def follow(scene) -> list:
    """After a command: make again every terrain whose platforms changed,
    and settle the ones something else edited. The commands come back
    applied, for the history to fold into the same undo step."""
    out = []
    for t in live_terrains(scene):
        entry = _entry(t)
        sig = signature(t)
        if sig != entry.get("sig"):
            cmd = RebuildTerrainCommand(t)
            cmd.apply(scene)
            out.append(cmd)
        elif mesh_print(t.mesh) != entry.get("fp"):
            cmd = RebuildTerrainCommand(t)
            cmd.apply(scene, settle=True)
            out.append(cmd)
    return out


# ---- Commands the tools run --------------------------------------------------

def platform_mesh(poly, height: float):
    """A one-face mesh: the level platform over the plan outline ``poly``."""
    from core.mesh import Mesh
    mesh = Mesh()
    face = mesh.add_face([QVector3D(x, y, height) for x, y in poly])
    if face is not None and face.normal().z() < 0.0:
        mesh.remove_face(face)
        mesh.add_face([QVector3D(x, y, height) for x, y in reversed(poly)])
    return mesh


class AddPlatformCommand(Command):
    """Stamp a platform that stays editable: a «Platform» group nested in
    ``terrain`` (its outline ``poly`` in the terrain's coordinates, at
    ``height``, every side at ``slope`` percent). The terrain keeps its
    base from the first platform on; the history's follow-up makes it
    again."""

    keeps_paint = True

    def __init__(self, terrain, poly, height: float, slope: float) -> None:
        self.terrain = terrain
        self.poly = [(float(x), float(y)) for x, y in poly]
        if not _ccw(self.poly):
            self.poly.reverse()
        self.height = float(height)
        self.slope = min(max(float(slope), MIN_SLOPE), MAX_SLOPE)
        self.group = None
        self._before = None

    def do(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        from core.group import Group
        from core.i18n import tr
        t = self.terrain
        self._before = (_ext_state(t), t.xform, t.component)
        if not has_base(t):
            _set_entry(t, base=_pack(t.mesh), sig=[], fp=mesh_print(t.mesh))
        if self.group is None:
            g = Group(platform_mesh(self.poly, self.height), tr("Platform"))
            g.ext = {PLATFORM_KEY: {"slopes": [self.slope] * len(self.poly)}}
            # A group that only carries a matrix, never a component.
            g.xform = QMatrix4x4()
            g.component = False
            self.group = g
        # A group that owns placements is an instance (Group.adopt): the
        # terrain takes an identity matrix and stays a group.
        if t.xform is None:
            t.xform = QMatrix4x4()
            t.component = False
        t.children.append(self.group)
        _dirty(scene)

    def undo(self, scene) -> None:
        t = self.terrain
        if self.group in t.children:
            t.children.remove(self.group)
        ext, xform, component = self._before
        t.ext = _ext_state_copy(ext)
        t.xform, t.component = xform, component
        _dirty(scene)


class EditPlatformCommand(Command):
    """Give ``platform`` a new outline (plan points, terrain coordinates),
    level and side slopes — what a handle drag ends in. The follow-up
    makes the terrain again."""

    keeps_paint = True

    def __init__(self, platform, poly, height: float, side_slopes) -> None:
        self.platform = platform
        self.poly = [(float(x), float(y)) for x, y in poly]
        self.height = float(height)
        self.slopes = [min(max(float(s), MIN_SLOPE), MAX_SLOPE)
                       for s in side_slopes]
        self._before = None

    def do(self, scene) -> None:
        p = self.platform
        self._before = (p.mesh.capture_state(), copy.deepcopy(p.ext),
                        p.xform)
        inv = None
        if p.xform is not None:
            inv, _ok = p.xform.inverted()
        fresh = platform_mesh(self.poly, self.height)
        if inv is not None:
            for v in list(fresh.vertices):
                fresh.place_vertex(v, inv.map(v.position))
        p.mesh.restore_state(fresh.capture_state())
        ext = dict(p.ext) if isinstance(p.ext, dict) else {}
        entry = dict(ext.get(PLATFORM_KEY) or {})
        entry["slopes"] = list(self.slopes)
        ext[PLATFORM_KEY] = entry
        p.ext = ext
        _dirty(scene)

    def undo(self, scene) -> None:
        mesh_state, ext, xform = self._before
        self.platform.mesh.restore_state(mesh_state)
        self.platform.ext = ext
        self.platform.xform = xform
        _dirty(scene)


def rebase_frame(terrain, matrix) -> None:
    """A container's matrix came down into its mesh and its children
    (:meth:`core.scene.Scene._bake_container_xform`): the base moves the
    same way, and what was recorded is read again - the terrain is the
    same terrain, in new coordinates."""
    if not has_base(terrain):
        return
    from core.group import transformed_mesh
    base = transformed_mesh(base_mesh(terrain), matrix)
    _set_entry(terrain, base=_pack(base), sig=signature(terrain),
               fp=mesh_print(terrain.mesh))


def terrain_of(scene, platform):
    """The terrain group ``platform`` is nested in, or ``None``."""
    for t in live_terrains(scene):
        if platform in (getattr(t, "children", None) or ()):
            return t
    stack = list(getattr(scene, "groups", ()) or ())
    while stack:
        g = stack.pop()
        if platform in (getattr(g, "children", None) or ()):
            return g
        stack.extend(getattr(g, "children", None) or ())
    return None


def toe_distance(terrain, poly, height: float, side: int,
                 slope: float) -> float:
    """How far out, in plan, the slope of ``side`` reaches the ground at
    its middle: the drop there over the slope. At least 0.5 (model
    units), so the handle stays clear of the outline on level ground."""
    x0, y0 = poly[side]
    x1, y1 = poly[(side + 1) % len(poly)]
    mx, my = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    nx, ny = y1 - y0, -(x1 - x0)
    ln = math.hypot(nx, ny) or 1.0
    nx, ny = nx / ln, ny / ln
    s = max(slope, MIN_SLOPE) / 100.0
    drop = 0.0
    for step in (0.5, 1.0, 2.0, 4.0, 8.0, 16.0):
        z = ground_z(terrain, mx + nx * step, my + ny * step)
        if z is not None:
            drop = abs(height - z)
            break
    return max(drop / s, 0.5)
