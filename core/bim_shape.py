# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The shape of a tagged object, for :func:`core.bim.class_quantities`: the
side of a wall and the length of a linear piece — or ``None`` when the shape
gives no reliable one. A wrong metrado is worse than a missing one: it goes
into a budget without a word.

**Walls** are billed by one side. The convention is the straight wall's own,
``side × thickness = volume``: its one face, or, where the wall turns and its
two sides differ (an L, a ring, a curve), the mean of both — its axis.

**Slabs** are billed by one face, whole, whichever lines divide it: the plane
that has the rest of the slab under it.

**Linear pieces** are measured along their own axis, wherever it points.
"""
from __future__ import annotations

import numpy as np

#: Faces this parallel lie in one plane.
_SAME_DIR = 0.9999
#: A face this much turned from a wall's side still is its other side (a
#: battered retaining wall); further it is an end, a reveal or another leg.
_FACING = 0.8
#: What is thicker than a wall by this many times is not its thickness: it
#: is another leg of it, seen endways.
_OUTLIER = 2.5
#: How far a measure may be from what the volume says.
_TOL = 0.05
#: Rays a wall that turns is probed with, at most.
_MAX_RAYS = 4000


# ---- Faces as arrays ---------------------------------------------------------
def _xyz(v):
    return v.position.toTuple()


def _arrays(faces):
    """``(normals, reference points, gross areas, net areas)``, in double."""
    from core.bim import face_net_area
    n = np.array([f.normal().toTuple() for f in faces], float).reshape(-1, 3)
    ln = np.linalg.norm(n, axis=1)
    n = n / np.where(ln > 0, ln, 1.0)[:, None]
    p = np.array([np.mean([_xyz(v) for v in f.loop], axis=0) for f in faces],
                 float).reshape(-1, 3)
    gross = np.array([f.area() for f in faces], float)
    net = np.array([face_net_area(f) for f in faces], float)
    return n, p, gross, net


def _tol(p) -> float:
    """Distance below which a point lies on a plane: positions are single
    precision, so it grows with the distance to the origin."""
    return 5e-4 + 4e-7 * float(np.abs(p).max(initial=0.0))


def _planes(n, p, oriented: bool):
    """Index arrays of the faces sharing a plane (and, ``oriented``, the side
    they look to)."""
    tol = _tol(p)
    left = np.ones(len(n), bool)
    out = []
    for i in range(len(n)):
        if not left[i]:
            continue
        dot = n @ n[i]
        near = (dot if oriented else np.abs(dot)) >= _SAME_DIR
        idx = np.flatnonzero(left & near & (np.abs((p - p[i]) @ n[i]) <= tol))
        if i not in idx:                       # a degenerate face, no normal
            idx = np.array([i])
        left[idx] = False
        out.append(idx)
    return out


def _outline_area(faces) -> float:
    """The area the coplanar ``faces`` cover with the openings filled: what
    their union's outer outlines enclose."""
    if len(faces) == 1:
        return faces[0].area()
    count: dict = {}
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            for i in range(len(lp)):
                key = frozenset((lp[i - 1], lp[i]))
                count[key] = count.get(key, 0) + 1
    nexts: dict = {}
    for key, c in count.items():
        if c == 1 and len(key) == 2:
            a, b = key
            nexts.setdefault(a, []).append(b)
            nexts.setdefault(b, []).append(a)
    if any(len(w) != 2 for w in nexts.values()):
        return sum(f.area() for f in faces)
    loops, seen = [], set()
    for start in nexts:
        if start in seen:
            continue
        loop, prev, cur = [], None, start
        while cur not in seen:
            seen.add(cur)
            loop.append(_xyz(cur))
            a, b = nexts[cur]
            prev, cur = cur, (b if a is prev else a)
        loops.append(np.array(loop))
    nrm = np.array(faces[0].normal().toTuple(), float)
    k = int(np.argmax(np.abs(nrm)))
    ax = [i for i in range(3) if i != k]
    flat = [lp[:, ax] for lp in loops]
    total = 0.0
    for i, lp in enumerate(loops):
        mid = (flat[i][0] + flat[i][1]) / 2.0
        if any(j != i and _holds(flat[j], mid) for j in range(len(flat))):
            continue                                  # an opening
        c = lp - lp[0]
        total += 0.5 * float(np.linalg.norm(
            np.cross(c, np.roll(c, -1, axis=0)).sum(axis=0)))
    return total


# ---- Walls -------------------------------------------------------------------
def wall_side(faces, volume):
    """``(gross, net)`` of one side of a wall, or ``None``. ``volume`` is
    :func:`core.bim.face_set_volume` of it (``None``: not closed)."""
    n, p, gross, net = _arrays(faces)
    groups = _planes(n, p, oriented=volume is not None)
    sizes = [gross[g].sum() for g in groups]
    best = int(np.argmax(sizes))
    # A wall's side stands. A low, thick one shows a larger top; but a panel
    # drawn lying down (its edges are no side of it) is measured as it lies.
    standing = [i for i, g in enumerate(groups) if abs(n[g[0]][2]) < 0.7]
    if standing and abs(n[groups[best][0]][2]) >= 0.7:
        side = max(standing, key=lambda i: sizes[i])
        if (sizes[side] >= 0.4 * sizes[best]
                or sum(sizes[i] for i in standing) >= sizes[best]):
            best = side
    main = groups[best]
    if not sizes[best] > 0.0:
        return None
    if (volume is None and len(main) > 1
            and _SlabShape([faces[i] for i in main], n[main], p[main],
                           False).doubled(np.arange(len(main)))):
        return None
    if _is_straight(faces, main, _outward(n, p, gross, volume), p, net,
                    volume):
        own = [faces[i] for i in main]
        if len(own) == 1:
            return float(gross[main[0]]), float(net[main[0]])
        side_net = float(net[main].sum())
        return max(_outline_area(own), side_net), side_net
    if volume is None:
        return None
    return _turning_wall(faces, n, p, net, volume)


def _outward(n, p, gross, volume):
    """``n`` looking out of a closed set. A mirrored copy's faces come in
    inside out (the mirror turns their winding), and every depth behind a
    side read negative: the copy of a wall had no metrado while its
    original had one (28-11). The turning-wall measure reads the faces'
    loops along with their normals, which agree either way, so only the
    straight test takes the turned normals."""
    if volume is None or not len(n):
        return n
    if float(np.einsum("ij,ij->i", n, p - p.mean(axis=0)) @ gross) < 0.0:
        return -n
    return n


def _is_straight(faces, main, n, p, net, volume) -> bool:
    """Whether the plane of ``main`` is the whole of one side of the wall:
    what looks back at it covers as much as it does, no further than a wall
    is thick, and holds the wall's volume between."""
    nm = n[main[0]]
    rest = np.setdiff1d(np.arange(len(n)), main)
    if not len(rest):
        return True
    area = float(net[main].sum())
    cos = n[rest] @ nm
    facing = np.abs(cos) >= _FACING
    # How deep each face lies from the side, going into the wall. A slanted
    # one by the mean of its area (its corners' is a rectangle's only).
    depth = np.array([float(nm @ (p[main[0]] - _centroid(faces[i])))
                      if fc else 0.0 for i, fc in zip(rest, facing)])
    proj = net[rest] * np.abs(cos)
    if volume is None:
        span = [float(nm @ (p[main[0]] - np.array(_xyz(v), float)))
                for i in rest for v in faces[i].loop]
        deep = max(map(abs, span))
        back = facing & (np.abs(depth) > _tol(p))
        if back.any():
            t = _median(np.abs(depth[back]), proj[back])
            return (abs(proj[back].sum() - area) <= _TOL * area
                    and deep <= _OUTLIER * t)
        # A bare sheet with its reveals.
        return deep <= 1.0 and deep <= 0.25 * area ** 0.5
    back = facing & (cos < 0)
    same = facing & (cos > 0)
    if not back.any() or not proj[back].sum() > 0.0:
        return False
    # Mean thickness, not the usual one: across a ring most of what looks
    # back at a side is the far side of the opposite leg.
    t = volume / area if area > 0.0 else 0.0
    if (depth[back][proj[back] > 1e-6 * area] > _OUTLIER * t).any():
        return False
    covered = proj[back].sum() - proj[same].sum()
    held = (proj[back] * depth[back]).sum() - (proj[same] * depth[same]).sum()
    return (abs(covered - area) <= _TOL * area
            and abs(held - volume) <= _TOL * volume)


def _centroid(face):
    """The centroid of a face's area, holes left out."""
    total, c = 0.0, np.zeros(3)
    for tri in face.triangulate():
        a, b, d = (np.array(q.toTuple(), float) for q in tri)
        s = float(np.linalg.norm(np.cross(b - a, d - a)))
        total += s
        c += s * (a + b + d) / 3.0
    if total <= 0.0:
        return np.mean([_xyz(v) for v in face.loop], axis=0)
    return c / total


def _median(values, weights) -> float:
    order = np.argsort(values)
    acc = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(acc, acc[-1] / 2.0)])


def _turning_wall(faces, n, p, net, volume):
    """A wall that turns: the standing faces that have the wall's thickness
    behind them are its two sides, and half of them one."""
    up = np.abs(n[:, 2]) < 0.1
    lateral = np.flatnonzero(up)
    if len(lateral) < 4:
        return None
    tris, owner = [], []
    for i, f in enumerate(faces):
        for tri in f.triangulate():
            tris.append([q.toTuple() for q in tri])
            owner.append(i)
    tris, owner = np.array(tris, float), np.array(owner)
    ref = tris[0, 0].copy()
    tris -= ref
    a, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    size = np.linalg.norm(np.cross(e1, e2), axis=1)
    centre = tris.mean(axis=1)
    rays = []
    for i in lateral:
        mine = np.flatnonzero(owner == i)
        mine = mine[np.argsort(-size[mine])][:4]
        rays += [(i, centre[t]) for t in mine if size[t] > 0.0]
    if len(rays) > _MAX_RAYS:
        return None
    # The winding says which way is in, once the volume says it is outward.
    outward = float(np.einsum("ij,ij->i", a, np.cross(
        tris[:, 1], tris[:, 2])).sum()) >= 0.0
    eps = 10.0 * _tol(p)
    depth = {}
    for i, o in rays:
        d = -n[i] if outward else n[i]
        h = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, h)
        ok = np.abs(det) > 1e-12 * np.maximum(size, 1e-12)
        inv = 1.0 / np.where(ok, det, 1.0)
        s = o - a
        u = np.einsum("ij,ij->i", s, h) * inv
        q = np.cross(s, e1)
        v = (q @ d) * inv
        t = np.einsum("ij,ij->i", e2, q) * inv
        hit = t[ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9)
                & (t > eps) & (owner != i)]
        if len(hit):
            depth[i] = min(depth.get(i, np.inf), float(hit.min()))
    idx = np.array(sorted(depth), int)
    if not len(idx):
        return None
    d = np.array([depth[i] for i in idx])
    t = _median(d, net[idx])
    own = d <= _OUTLIER * t
    sides = idx[own]
    side_net = float(net[sides].sum()) / 2.0
    held = float((net[sides] * d[own]).sum()) / 2.0
    if not side_net > 0.0 or abs(held - volume) > _TOL * volume:
        return None
    side_gross = sum(
        _outline_area([faces[sides[k]] for k in g])
        for g in _planes(n[sides], p[sides], oriented=True)) / 2.0
    return max(side_gross, side_net), side_net


# ---- Slabs -------------------------------------------------------------------
#: A slab deeper than this is two, when nothing closes it.
_DEEP = 1.0
#: Pairs of triangles a slab is checked with, at most.
_MAX_PAIRS = 200000


def slab_side(faces, volume):
    """``(gross, net, perimeter)`` of one face of a slab — ``gross`` and
    ``perimeter`` ``None`` when its outline does not say — or ``None``."""
    n, p, gross, net = _arrays(faces)
    groups = _planes(n, p, oriented=False)
    sizes = [float(gross[g].sum()) for g in groups]
    best = int(np.argmax(sizes))
    if not sizes[best] > 0.0:
        return None
    # Single precision leaves one side of a plain slab a hair larger: the
    # other is looked at only when that one is not whole (a sunken bathroom).
    tries = sorted((i for i, g in enumerate(groups)
                    if sizes[i] >= 0.9 * sizes[best]
                    and abs(n[g[0]] @ n[groups[best][0]]) >= _SAME_DIR),
                   key=lambda i: (-sizes[i], i))
    shape = None
    for i in tries:
        main = groups[i]
        if len(main) < len(faces):
            if shape is None:
                shape = _SlabShape(faces, n, p, volume is not None)
            if not shape.covers_all(main):
                continue
        elif len(main) > 1 and _SlabShape(faces, n, p, False).doubled(main):
            continue
        if len(main) == 1:
            loop = faces[main[0]].loop
            return (float(gross[main[0]]), float(net[main[0]]), sum(
                (loop[k].position - loop[(k + 1) % len(loop)].position).length()
                for k in range(len(loop))))
        area, length = (_noded_outline([faces[k] for k in main], _tol(p))
                        or (None, None))
        return area, float(net[main].sum()), length
    return None


class _SlabShape:
    """The triangles of a slab, to say whether one plane of it has all the
    rest behind — looking square to it, or straight down (a sloping slab cut
    plumb). How its faces are wound does not matter."""

    def __init__(self, faces, n, p, closed) -> None:
        self.n, self.p, self.closed = n, p, closed
        tris, owner = [], []
        for i, f in enumerate(faces):
            for tri in f.triangulate():
                tris.append([q.toTuple() for q in tri])
                owner.append(i)
        self.tris, self.owner = np.array(tris, float), np.array(owner)
        self.ref = self.tris[0, 0].copy()
        self.tris = self.tris - self.ref
        # Pieces of the model: faces joined by their corners.
        root = list(range(len(faces)))

        def find(x):
            while root[x] != x:
                root[x] = root[root[x]]
                x = root[x]
            return x

        first: dict = {}
        for i, f in enumerate(faces):
            for lp in (f.loop, *f.hole_loops):
                for v in lp:
                    root[find(i)] = find(first.setdefault(id(v), i))
        self.piece = np.array([find(i) for i in range(len(faces))])

    def covers_all(self, main) -> bool:
        nm = self.n[main[0]]
        if not self._one_slab(main, nm):
            return False
        ways = [nm]
        if 0.2 < abs(nm[2]) < 1.0 - 1e-6:
            ways.append(np.array([0.0, 0.0, 1.0]))
        flat = len(ways) == 1
        # Eave and ridge of a sloping slab may be cut one way each.
        return (not self.doubled(main) and any(
            self._uncovered(main, w) <= (0.02 if flat else _TOL) for w in ways))

    def _one_slab(self, main, nm) -> bool:
        """Nothing of the object lies off the plane further than its own
        piece is deep: that is another slab of the object."""
        depth = (self.tris - (self.p[main[0]] - self.ref)) @ nm
        own = np.isin(self.piece[self.owner], self.piece[main])
        tol = 2 * _tol(self.p)
        lo, hi = float(depth[own].min()) - tol, float(depth[own].max()) + tol
        if not self.closed:
            lo, hi = min(lo, -_DEEP), max(hi, _DEEP)
            if (depth > tol).any() and (depth < -tol).any():
                return False
        return not ((depth < lo) | (depth > hi)).any()

    def _flat(self, w):
        ref = np.eye(3)[int(np.argmin(np.abs(w)))]
        u = np.cross(ref, w)
        u /= np.linalg.norm(u)
        return self.tris @ np.array([u, np.cross(w, u)]).T

    def _uncovered(self, main, w) -> float:
        """The part of the other faces ``main`` does not have under it,
        looking along ``w``, over the area of ``main``."""
        flat = self._flat(w)
        area = _areas(flat)
        mine = np.isin(self.owner, main)
        total = float(area[mine].sum())
        lean = np.abs(self.n[self.owner] @ w) > 0.02
        rest = np.flatnonzero(~mine & lean & (area > 1e-9 * total))
        got = _common(flat, area, rest, np.flatnonzero(mine))
        if got is None or total <= 0.0:
            return np.inf
        return float(np.maximum(area[rest] - got, 0.0).sum()) / total

    def doubled(self, main) -> bool:
        """Whether faces of the plane lie on one another."""
        if len(main) < 2:
            return False
        flat = self._flat(self.n[main[0]])
        area = _areas(flat)
        mine = np.flatnonzero(np.isin(self.owner, main))
        got = _common(flat, area, mine, mine)
        return got is None or float(
            (got - area[mine]).sum()) > 1e-3 * float(area[mine].sum())


def _areas(tris):
    a, b = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    return 0.5 * np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])


def _common(tris, area, some, others):
    """For each 2D triangle of ``some``, the area it shares with those of
    ``others``; ``None`` when there are too many to tell."""
    lo, hi = tris.min(axis=1), tris.max(axis=1)
    out, pairs = np.zeros(len(some)), 0
    for k, i in enumerate(some):
        near = others[((lo[others] < hi[i]) & (hi[others] > lo[i])).all(axis=1)]
        pairs += len(near)
        if pairs > _MAX_PAIRS:
            return None
        for j in near:
            if area[j] > 0.0:
                out[k] += _clipped(tris[i].tolist(), tris[j].tolist())
    return out


def _clipped(poly, clip) -> float:
    (ax, ay), (bx, by), (cx, cy) = clip
    if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0:
        clip = clip[::-1]
    for i in range(3):
        (ax, ay), (bx, by) = clip[i], clip[(i + 1) % 3]
        dx, dy = bx - ax, by - ay
        side = [dx * (y - ay) - dy * (x - ax) for x, y in poly]
        new = []
        for k in range(len(poly)):
            (x0, y0), (x1, y1) = poly[k - 1], poly[k]
            s0, s1 = side[k - 1], side[k]
            if (s0 >= 0) != (s1 >= 0):
                t = s0 / (s0 - s1)
                new.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
            if s1 >= 0:
                new.append((x1, y1))
        poly = new
        if len(poly) < 3:
            return 0.0
    x0, y0 = poly[0]
    return 0.5 * abs(sum(
        (poly[k][0] - x0) * (poly[k + 1][1] - y0)
        - (poly[k][1] - y0) * (poly[k + 1][0] - x0)
        for k in range(1, len(poly) - 1)))


def _noded_outline(faces, tol):
    """``(area, length)`` of the outer outlines of what the coplanar ``faces``
    cover, openings filled — ``None`` when it cannot be told. A corner of one
    face on the middle of another's side is a corner of both."""
    count: dict = {}
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            for i in range(len(lp)):
                key = frozenset((lp[i - 1], lp[i]))
                count[key] = count.get(key, 0) + 1
    sides = [tuple(k) for k, c in count.items() if c == 1 and len(k) == 2]
    ends = list({v for s in sides for v in s})
    if not ends:
        return None
    at = {v: np.array(_xyz(v), float) for v in ends}
    pts = np.array([at[v] for v in ends])
    noded: dict = {}
    for a, b in sides:
        d = at[b] - at[a]
        ll = float(d @ d)
        if ll <= 0.0:
            continue
        t = (pts - at[a]) @ d / ll
        off = np.linalg.norm(pts - at[a] - t[:, None] * d, axis=1)
        eps = tol / ll ** 0.5
        mid = np.flatnonzero((off <= tol) & (t > eps) & (t < 1.0 - eps))
        chain = [a, *(ends[k] for k in mid[np.argsort(t[mid])]), b]
        for x, y in zip(chain, chain[1:]):
            key = frozenset((x, y))
            noded[key] = noded.get(key, 0) + 1
    nexts: dict = {}
    for key, c in noded.items():
        if c == 1:
            a, b = key
            nexts.setdefault(a, []).append(b)
            nexts.setdefault(b, []).append(a)
        elif c > 2:
            return None
    if any(len(w) != 2 for w in nexts.values()):
        return None
    k = int(np.argmax(np.abs(np.array(faces[0].normal().toTuple(), float))))
    ax = [i for i in range(3) if i != k]
    loops, seen = [], set()
    for start in nexts:
        loop, prev, cur = [], None, start
        while cur not in seen:
            seen.add(cur)
            loop.append(at[cur])
            a, b = nexts[cur]
            prev, cur = cur, (b if a is prev else a)
        if loop:
            loops.append(np.array(loop))
    area = length = 0.0
    for i, lp in enumerate(loops):
        pt = ((lp[0] + lp[1]) / 2.0)[ax]
        if any(j != i and _holds(other[:, ax], pt)
               for j, other in enumerate(loops)):
            continue                                  # an opening
        c = lp - lp[0]
        area += 0.5 * float(np.linalg.norm(
            np.cross(c, np.roll(c, -1, axis=0)).sum(axis=0)))
        length += float(np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1).sum())
    return area, length


def _holds(poly, pt) -> bool:
    a, b = poly, np.roll(poly, -1, axis=0)
    cross = (a[:, 1] > pt[1]) != (b[:, 1] > pt[1])
    dy = np.where(cross, b[:, 1] - a[:, 1], 1.0)
    x = a[:, 0] + (pt[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / dy
    return bool(np.count_nonzero(cross & (x > pt[0])) % 2)


# ---- Linear pieces -----------------------------------------------------------
def axis_length(faces, kind: str = "any"):
    """The length of a straight piece along its own axis, or ``None`` when it
    bends. ``kind``: "any"; "upright", a pile, whose axis is the one nearest
    the vertical; "level", a railing, whose posts are not its length — it is
    straight when it is in plan, and a stair's is measured on the slope."""
    edges: dict = {}
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            for i in range(len(lp)):
                edges[frozenset((id(lp[i - 1]), id(lp[i])))] = (
                    _xyz(lp[i - 1]), _xyz(lp[i]))
    if not edges:
        return None
    seg = np.array(list(edges.values()), float)
    seg -= seg[0, 0].copy()
    a, b = seg[:, 0], seg[:, 1]
    d = b - a
    ln = np.linalg.norm(d, axis=1)
    keep = ln > 1e-9
    if not keep.any():
        return None
    u = _axis(d[keep], ln[keep], np.vstack([a, b]), kind)
    if u is None:
        return None
    pts = np.vstack([a, b])
    along = u
    if kind == "level":
        along = np.array([u[0], u[1], 0.0])
        run = float(np.linalg.norm(along))
        along /= run
    k = int(np.argmax(np.abs(along)))
    if abs(along[k]) > 1.0 - 1e-9:               # a world axis, to the digit
        along = np.eye(3)[k]
    ts = pts @ along
    length = float(ts.max() - ts.min())
    if length <= 1e-9:
        return None
    ref = np.array([0.0, 0.0, 1.0]) if abs(along[2]) < 0.9 else np.array(
        [1.0, 0.0, 0.0])
    h1 = np.cross(ref, along)
    h1 /= np.linalg.norm(h1)
    across = [h1] if kind == "level" else [h1, np.cross(along, h1)]
    # A disc, or a curved rib seen flat: that was not its length.
    if max(float(np.ptp(pts @ h)) for h in across) > 2.0 * length:
        return None
    if not _runs_straight(a, b, along, across, ts.min(), length):
        return None
    return length / run if kind == "level" else length


def _axis(d, ln, pts, kind):
    """The direction the piece's edges run in: of those most of its edge
    length follows, the one it is longest along."""
    dirs = d / ln[:, None]
    # One of the two senses: the first component that says, positive.
    lead = np.argmax(np.abs(dirs) > 1e-3, axis=1)
    sign = np.sign(dirs[np.arange(len(dirs)), lead])
    dirs = dirs * np.where(sign == 0, 1.0, sign)[:, None]
    if kind == "level":
        ok = np.abs(dirs[:, 2]) < 0.9
    elif kind == "upright":
        ok = np.abs(dirs[:, 2]) > 0.7
    else:
        ok = np.ones(len(dirs), bool)
    dirs, w = dirs[ok], ln[ok]
    if not len(dirs):
        return None
    left = np.ones(len(dirs), bool)
    found = []
    for i in np.argsort(-w):
        if not left[i]:
            continue
        mine = left & (np.abs(dirs @ dirs[i]) >= 0.99995)
        left &= ~mine
        mean = (dirs[mine] * w[mine][:, None]
                * np.sign(dirs[mine] @ dirs[i])[:, None]).sum(axis=0)
        found.append((float(w[mine].sum()), mean / np.linalg.norm(mean)))
    top = max(x[0] for x in found)
    return max((x[1] for x in found if x[0] >= 0.4 * top),
               key=lambda u: float(np.ptp(pts @ u)))


def _runs_straight(a, b, along, across, t0, length) -> bool:
    """Whether the piece is straight along ``along``: every section it is cut
    in overlaps the usual one, and nothing reaches out of that one further
    than it is long — the other leg of an L. A bell, a haunch, a base plate
    do not bend it."""
    count = 128
    ta, tb = a @ along - t0, b @ along - t0
    lo_t, hi_t = np.minimum(ta, tb), np.maximum(ta, tb)
    boxes = []
    for s in (np.arange(count) + 0.5) / count * length:
        hit = (lo_t <= s) & (hi_t >= s) & (hi_t - lo_t > 1e-12)
        if not hit.any():
            continue
        f = ((s - ta[hit]) / (tb[hit] - ta[hit]))[:, None]
        q = a[hit] + (b[hit] - a[hit]) * f
        boxes.append([(float((q @ h).min()), float((q @ h).max()))
                      for h in across])
    if len(boxes) < 0.9 * count:
        return False                            # pieces apart
    boxes = np.array(boxes)                     # station, across, (lo, hi)
    core_lo = np.median(boxes[:, :, 0], axis=0)
    core_hi = np.median(boxes[:, :, 1], axis=0)
    slack = 0.02 * length
    if ((boxes[:, :, 0] > core_hi + slack)
            | (boxes[:, :, 1] < core_lo - slack)).any():
        return False
    pts = np.vstack([a, b])
    for j, h in enumerate(across):
        q = pts @ h
        for out, over in (
                (core_lo[j] - q.min(), core_lo[j] - boxes[:, j, 0]),
                (q.max() - core_hi[j], boxes[:, j, 1] - core_hi[j])):
            if out <= 0.05 * length:
                continue
            wide = (np.count_nonzero(over > out / 2.0) + 1) / count * length
            if out > wide:
                return False
    return True
