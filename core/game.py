# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The games engine's geometry and collisions (0.6.6), without Qt or OpenGL.

Three things an interactive extension asks for and should not write again:

- **Shapes** (:func:`box`, :func:`sphere`, :func:`cylinder`,
  :func:`capsule`): a :class:`Shape` of triangles with normals and texture
  coordinates, ready for ``app.add_moving_object``.
- **Placements** (:func:`placement`): the 4×4 matrix of a position, a turn
  and a scale.
- **Collisions** (:class:`World`, :class:`Body`): a whole body — a ball, a
  person-sized capsule — against the model's triangles and against the
  extension's own moving objects. Rays (``app.cast_ray``) say what a line
  meets; a body is stopped by what any part of it meets, and slides along it.

Metres and seconds, Z up, points as ``(x, y, z)``.
"""
from __future__ import annotations

import math

import numpy as np

#: Triangles per block of a :class:`Solid`'s index.
BLOCK = 48
#: A surface this steep or less is ground to stand on (cosine of the slope).
GROUND = math.cos(math.radians(50.0))


# ---- shapes -------------------------------------------------------------------
class Shape:
    """Triangles to draw or collide with: ``triangles`` (T, 3, 3) metres,
    ``normals`` (T, 3, 3) one per corner, ``uvs`` (T, 3, 2) and ``colors``
    (T, 3, 3) RGB 0–1 per corner (None: white)."""

    def __init__(self, triangles, normals=None, uvs=None, colors=None) -> None:
        tris = np.asarray(triangles, dtype=np.float32).reshape(-1, 3, 3)
        n = len(tris)
        if not np.isfinite(tris).all():
            raise ValueError("a shape's points must be finite numbers")
        self.triangles = tris
        if normals is None:
            flat = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
            size = np.linalg.norm(flat, axis=1, keepdims=True)
            flat = np.where(size > 1e-12, flat / np.maximum(size, 1e-12),
                            (0.0, 0.0, 1.0))
            normals = np.repeat(flat[:, None, :], 3, axis=1)
        self.normals = np.asarray(normals, dtype=np.float32).reshape(n, 3, 3)
        self.uvs = (np.zeros((n, 3, 2), dtype=np.float32) if uvs is None
                    else np.asarray(uvs, dtype=np.float32).reshape(n, 3, 2))
        if colors is None:
            self.colors = np.ones((n, 3, 3), dtype=np.float32)
        else:
            c = np.asarray(colors, dtype=np.float32)
            if c.size == 3:
                c = np.broadcast_to(c.reshape(1, 1, 3), (n, 3, 3))
            elif c.size == n * 3:
                c = np.repeat(c.reshape(n, 1, 3), 3, axis=1)
            self.colors = np.array(c, dtype=np.float32).reshape(n, 3, 3)

    def __len__(self) -> int:
        return len(self.triangles)

    @staticmethod
    def join(*shapes) -> "Shape":
        """Several shapes as one (a car's body and its wheels)."""
        return Shape(*(np.concatenate([getattr(s, k) for s in shapes])
                       for k in ("triangles", "normals", "uvs", "colors")))

    def moved(self, matrix) -> "Shape":
        """This shape placed by a 4×4 ``matrix`` (see :func:`placement`)."""
        m = np.asarray(matrix, dtype=np.float64)
        t = self.triangles @ m[:3, :3].T + m[:3, 3]
        n = self.normals @ np.linalg.inv(m[:3, :3])
        n /= np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-12)
        return Shape(t, n, self.uvs, self.colors)

    def painted(self, color) -> "Shape":
        """This shape in one RGB 0–1 ``color``."""
        return Shape(self.triangles, self.normals, self.uvs, color)


def _grid(points, normals, uvs) -> Shape:
    """A (rows, cols) grid of corners as triangles."""
    def cut(a):
        p, q = a[:-1, :-1], a[1:, :-1]
        r, s = a[1:, 1:], a[:-1, 1:]
        return np.stack([p, q, r, p, r, s], axis=2).reshape(-1, 3, a.shape[2])
    t = cut(points)
    area = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    keep = area > 1e-12                         # the poles' empty triangles
    return Shape(t[keep], cut(normals)[keep], cut(uvs)[keep])


def box(x: float, y: float, z: float, *, base: bool = False) -> Shape:
    """A box of those sizes around the origin, or standing on it with
    ``base``. Each side takes the whole picture of a texture."""
    if min(x, y, z) <= 0:
        raise ValueError("a box needs positive sizes")
    tris, uvs = [], []
    for axis in range(3):
        for sign in (-1.0, 1.0):
            a, b = (axis + 1) % 3, (axis + 2) % 3
            corner = []
            for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                p = [0.0, 0.0, 0.0]
                p[axis], p[a], p[b] = sign, u * sign, v
                corner.append(p)
            for i, j, k in ((0, 1, 2), (0, 2, 3)):
                tris.append([corner[i], corner[j], corner[k]])
                uv = ((0, 0), (1, 0), (1, 1), (0, 1))
                uvs.append([uv[i], uv[j], uv[k]])
    t = np.array(tris) * (np.array([x, y, z]) / 2.0)
    if base:
        t[:, :, 2] += z / 2.0
    return Shape(t, uvs=uvs)


def sphere(radius: float, detail: int = 16) -> Shape:
    """A ball round the origin, smooth."""
    return capsule(radius, 2.0 * radius, detail, _centred=True)


def capsule(radius: float, height: float, detail: int = 16, *,
            _centred: bool = False) -> Shape:
    """A cylinder with round ends standing on the origin, ``height`` in all:
    the shape of a :class:`Body`."""
    if radius <= 0 or height < 2 * radius - 1e-9:
        raise ValueError("a capsule needs a radius, and twice it in height")
    n = max(4, int(detail))
    lat = np.linspace(-math.pi / 2, math.pi / 2, 2 * (n // 2) + 1)
    if height > 2 * radius + 1e-9:
        lat = np.insert(lat, n // 2, 0.0)
        lift = np.where(np.arange(len(lat)) > n // 2, height - radius, radius)
    else:
        lift = np.full(len(lat), radius)
    if _centred:
        lift = np.zeros(len(lat))
    lon = np.linspace(0.0, 2 * math.pi, 2 * n + 1)
    la, lo = np.meshgrid(lat, lon)              # rows: turns; columns: up
    nrm = np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo),
                    np.sin(la)], axis=2)
    pts = nrm * radius
    pts[:, :, 2] += lift[None, :]
    uv = np.stack([lo / (2 * math.pi), (la + math.pi / 2) / math.pi], axis=2)
    return _grid(pts, nrm, uv)


def cylinder(radius: float, height: float, detail: int = 24) -> Shape:
    """A cylinder standing on the origin, smooth round its side."""
    if radius <= 0 or height <= 0:
        raise ValueError("a cylinder needs a positive radius and height")
    n = max(3, int(detail))
    a = np.linspace(0.0, 2 * math.pi, n + 1)
    c, s, o = np.cos(a), np.sin(a), np.zeros(n + 1)
    ring = np.stack([c * radius, s * radius, o], axis=1)
    top = ring + (0.0, 0.0, height)
    u = a / (2 * math.pi)
    side = _grid(np.stack([ring, top], axis=1),
                 np.repeat(np.stack([c, s, o], axis=1)[:, None], 2, axis=1),
                 np.stack([np.stack([u, o], 1), np.stack([u, o + 1], 1)], axis=1))
    caps, cuv = [], []
    disc = np.stack([c, s], axis=1) * 0.5 + 0.5
    for r, up in ((ring, False), (top, True)):
        mid = r[0] * (0.0, 0.0, 1.0)
        for i in range(n):
            j, k = (i, i + 1) if up else (i + 1, i)
            caps.append([mid, r[j], r[k]])
            cuv.append([(0.5, 0.5), disc[j], disc[k]])
    return Shape.join(side, Shape(caps, uvs=cuv))


# ---- placements ---------------------------------------------------------------
def placement(position=(0.0, 0.0, 0.0), *, yaw: float = 0.0,
              pitch: float = 0.0, roll: float = 0.0, axis=None,
              angle: float = 0.0, scale=1.0) -> np.ndarray:
    """The 4×4 matrix (row by row, the move in the last column) that scales,
    turns and then moves a shape. Angles in radians: ``roll`` round X,
    ``pitch`` round Y, ``yaw`` round Z, in that order; or ``angle`` round any
    ``axis``. ``scale`` is one number or three."""
    if axis is not None:
        ax = np.asarray(axis, dtype=np.float64)
        size = np.linalg.norm(ax)
        if size < 1e-12:
            raise ValueError("the axis of a turn cannot be zero")
        x, y, z = ax / size
        k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
        r = np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)
    else:
        cy, sy = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        cr, sr = math.cos(roll), math.sin(roll)
        r = np.array([
            [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr]])
    m = np.eye(4)
    m[:3, :3] = r * np.broadcast_to(np.asarray(scale, dtype=np.float64), (3,))
    m[:3, 3] = position
    return m


# ---- collisions ---------------------------------------------------------------
def _closest(p, a, b, c):
    """The point of each triangle ``a, b, c`` (N, 3) nearest to ``p``
    (Ericson, *Real-Time Collision Detection*, 5.1.5, over arrays)."""
    ab, ac = b - a, c - a
    ap, bp, cp = p - a, p - b, p - c

    def dot(u, v):
        return np.einsum("ij,ij->i", u, v)
    d1, d2 = dot(ab, ap), dot(ac, ap)
    d3, d4 = dot(ab, bp), dot(ac, bp)
    d5, d6 = dot(ab, cp), dot(ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2

    def part(num, den):
        return num / np.where(np.abs(den) > 1e-30, den, 1.0)
    total = va + vb + vc
    out = (a + part(vb, total)[:, None] * ab + part(vc, total)[:, None] * ac)
    # From the last case to the first, as each test there returns early.
    w = part(d4 - d3, (d4 - d3) + (d5 - d6))
    for mask, value in (
            ((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0),
             b + w[:, None] * (c - b)),
            ((vb <= 0) & (d2 >= 0) & (d6 <= 0),
             a + part(d2, d2 - d6)[:, None] * ac),
            ((d6 >= 0) & (d5 <= d6), c),
            ((vc <= 0) & (d1 >= 0) & (d3 <= 0),
             a + part(d1, d1 - d3)[:, None] * ab),
            ((d3 >= 0) & (d4 <= d3), b),
            ((d1 <= 0) & (d2 <= 0), a)):
        out[mask] = value[mask]
    return out


class Solid:
    """Triangles a body collides with, indexed in blocks of neighbours, and
    the ``matrix`` that places them (None: where they are). A moving object
    changes its matrix; its index stays."""

    def __init__(self, triangles, matrix=None) -> None:
        t = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        t = t[np.isfinite(t).all(axis=(1, 2))]
        e = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        t = t[np.linalg.norm(e, axis=1) > 1e-12]
        if len(t):
            # Neighbours together: sorted along a Morton curve.
            mid = t.mean(axis=1)
            lo = mid.min(axis=0)
            span = max(float((mid.max(axis=0) - lo).max()), 1e-9)
            q = ((mid - lo) / span * 1023).astype(np.int64)
            code = np.zeros(len(t), dtype=np.int64)
            for bit in range(10):
                for ax in range(3):
                    code |= ((q[:, ax] >> bit) & 1) << (3 * bit + ax)
            t = t[np.argsort(code, kind="stable")]
        self.t = t
        self.lo, self.hi = t.min(axis=1), t.max(axis=1)
        starts = np.arange(0, len(t), BLOCK)
        self.block_lo = (np.minimum.reduceat(self.lo, starts) if len(t)
                         else np.zeros((0, 3)))
        self.block_hi = (np.maximum.reduceat(self.hi, starts) if len(t)
                         else np.zeros((0, 3)))
        self.matrix = None
        self.place(matrix)

    def place(self, matrix) -> None:
        if matrix is None:
            self.matrix = self._inverse = None
            self._scale = 1.0
            return
        m = np.asarray(matrix, dtype=np.float64)
        self.matrix = m
        self._inverse = np.linalg.inv(m)
        # The most a metre of the world grows to, inside: the reach of a
        # search there.
        self._scale = float(np.linalg.norm(self._inverse[:3, :3], 2))

    def near(self, lo, hi):
        """The indices of the triangles whose boxes meet ``lo``–``hi``."""
        b = np.flatnonzero(((self.block_lo <= hi) & (self.block_hi >= lo)
                            ).all(axis=1))
        if not len(b):
            return b
        i = (b[:, None] * BLOCK + np.arange(BLOCK)).ravel()
        i = i[i < len(self.t)]
        return i[((self.lo[i] <= hi) & (self.hi[i] >= lo)).all(axis=1)]

    def gather(self, lo, hi):
        """The triangles (K, 3, 3) whose boxes meet the world box
        ``lo``–``hi``, in the world."""
        if self._inverse is None:
            return self.t[self.near(lo, hi)]
        c = (lo + hi) / 2.0
        half = (hi - lo) / 2.0
        inv = self._inverse
        c = inv[:3, :3] @ c + inv[:3, 3]
        half = np.abs(inv[:3, :3]) @ half
        t = self.t[self.near(c - half, c + half)]
        return t @ self.matrix[:3, :3].T + self.matrix[:3, 3]


class _Near:
    """The triangles round one movement, gathered once: the questions of a
    frame are then asked of these few and not of the whole model."""

    def __init__(self, solids, lo, hi) -> None:
        got, self.solids, owner = [], solids, []
        for k, s in enumerate(solids):
            t = s.gather(lo, hi)
            if len(t):
                got.append(t)
                owner.append(np.full(len(t), k))
        self.t = np.concatenate(got) if got else np.zeros((0, 3, 3))
        self.owner = np.concatenate(owner) if got else np.zeros(0, dtype=int)
        n = np.cross(self.t[:, 1] - self.t[:, 0], self.t[:, 2] - self.t[:, 0])
        self.n = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-30)
        #: Level enough to stand on.
        self.level = np.abs(self.n[:, 2]) >= GROUND

    def contacts(self, centres, radius):
        """``(normals, depths, triangle)`` of what is nearer than ``radius``
        to any of the ``centres``: the way out of each and how far."""
        none = np.zeros((0, 3)), np.zeros(0), np.zeros(0, dtype=int)
        if not len(self.t):
            return none
        # First by the plane of each triangle, which most are far from.
        off = np.einsum("kij,kj->ki", centres[None] - self.t[:, :1], self.n)
        k, b = np.nonzero(np.abs(off) < radius)
        if not len(k):
            return none
        t, c = self.t[k], centres[b]
        away = c - _closest(c, t[:, 0], t[:, 1], t[:, 2])
        d = np.linalg.norm(away, axis=1)
        hit = d < radius
        if not hit.any():
            return none
        k, away, d = k[hit], away[hit], d[hit]
        n = np.where(d[:, None] > 1e-9, away / np.maximum(d, 1e-12)[:, None],
                     self.n[k])          # the centre on the face itself
        return n, radius - d, k


class Hit:
    """What :meth:`World.move` found: ``position`` reached, ``moved`` (the
    vector gone), ``normals`` of what it touched, ``solids`` touched,
    ``ground`` (the normal underfoot, or None), ``wall`` (something steep
    was met) and ``ceiling``."""

    def __init__(self, position, start, normals, solids) -> None:
        self.position = tuple(float(v) for v in position)
        self.moved = tuple(float(v) for v in position - start)
        self.normals = normals
        self.solids = solids
        up = [n for n in normals if n[2] >= GROUND]
        self.ground = max(up, key=lambda n: n[2]) if up else None
        self.wall = any(abs(n[2]) < GROUND for n in normals)
        self.ceiling = any(n[2] <= -GROUND for n in normals)

    def __bool__(self) -> bool:
        return bool(self.normals)


class World:
    """What bodies collide with. ``app.collision_world()`` makes one with the
    visible model in it; :meth:`add` puts in more (a moving object's shape)."""

    def __init__(self, triangles=None) -> None:
        self.solids: list = []
        if triangles is not None and len(triangles):
            self.solids.append(Solid(triangles))

    def add(self, shape, matrix=None) -> Solid:
        """Put a :class:`Shape`, a :class:`Solid` or triangles in, placed by
        ``matrix``; move it later with ``solid.place(matrix)``."""
        solid = (shape if isinstance(shape, Solid)
                 else Solid(getattr(shape, "triangles", shape), matrix))
        self.solids.append(solid)
        return solid

    def remove(self, solid) -> None:
        if solid in self.solids:
            self.solids.remove(solid)

    def ground_plane(self, z: float = 0.0, half: float = 5000.0) -> Solid:
        """A flat ground at ``z`` (the model's own often has none)."""
        a = [(-half, -half, z), (half, -half, z), (half, half, z), (-half, half, z)]
        return self.add([[a[0], a[1], a[2]], [a[0], a[2], a[3]]])

    def _near(self, lo, hi, ignore=()):
        return _Near([s for s in self.solids
                      if not any(s is i for i in ignore)], lo, hi)

    def touching(self, centre, radius: float, *, ignore=()) -> list:
        """The solids a ball of ``radius`` at ``centre`` touches."""
        c = np.asarray(centre, dtype=np.float64)
        near = self._near(c - radius, c + radius, ignore)
        k = near.contacts(c[None], radius)[2]
        return [near.solids[i] for i in np.unique(near.owner[k])]

    @staticmethod
    def _balls(radius, height):
        """The centres, over its lowest point, of the balls that stand for a
        capsule."""
        top = max(height - radius, radius)
        n = max(1, int(math.ceil((top - radius) / (radius * 1.2))))
        if top - radius < 1e-9:
            return np.array([[0.0, 0.0, radius]])
        return np.array([[0.0, 0.0, radius + (top - radius) * i / n]
                         for i in range(n + 1)])

    def _around(self, pos, step, radius, height, ignore):
        """What a body may meet going ``step`` from ``pos``: sliding takes it
        no further than the step itself, plus what pushing out moves it."""
        go = np.abs(np.asarray(step, dtype=np.float64)) .max() * 1.8 + radius
        return self._near(pos - go - radius,
                          pos + go + (radius, radius, max(height, 2 * radius)),
                          ignore)

    @staticmethod
    def _push_out(near, pos, balls, radius, found, limit=6):
        """Move ``pos`` out of whatever the body is in, deepest first."""
        for _ in range(limit):
            n, d, k = near.contacts(pos + balls, radius)
            if not len(d):
                return True
            i = int(d.argmax())
            if d[i] < 1e-6:
                return True
            found.append((n[i], near.solids[near.owner[k[i]]]))
            pos += n[i] * (d[i] + 1e-6)
        return False

    def move(self, position, step, radius: float, height: float = 0.0, *,
             ignore=(), _near=None) -> Hit:
        """Take a body standing at ``position`` (its lowest point) along the
        vector ``step``, stopped by what it meets and sliding along it.
        ``height`` 0 is a ball, more a capsule. Fast bodies go in steps of
        half their radius: they never jump through a wall."""
        if radius <= 0:
            raise ValueError("a body needs a radius")
        pos = np.array(position, dtype=np.float64)
        start = pos.copy()
        step = np.asarray(step, dtype=np.float64)
        balls = self._balls(radius, height)
        if _near is None:
            _near = self._around(start, step, radius, height, ignore)
        n = max(1, int(math.ceil(np.linalg.norm(step) / (radius * 0.5))))
        found: list = []
        for _ in range(min(n, 400)):
            before = pos.copy()
            pos += step / n
            if not self._push_out(_near, pos, balls, radius, found):
                pos = before                   # squeezed: stay
                break
        return Hit(pos, start, [f[0] for f in found],
                   list({id(f[1]): f[1] for f in found}.values()))

    def drop(self, position, depth: float, radius: float, *, ignore=(),
             _near=None):
        """Lower a body straight down by ``depth`` at most, without sliding:
        ``(position, standing)`` — where it comes to rest, and whether on
        something level enough to stand on (a stair's nosing is: the tread
        ends there)."""
        pos = np.array(position, dtype=np.float64)
        if _near is None:
            _near = self._around(pos, (0.0, 0.0, depth), radius, 0.0, ignore)
        ball = np.array([[0.0, 0.0, radius]])
        # Under its middle only what pushes up counts; a wall beside it does not.

        def under(z):
            n, d, k = _near.contacts(np.array([[pos[0], pos[1], z]]) + ball, radius)
            return k[(n[:, 2] > 0.05) & (d > 1e-6)]
        top = pos[2]
        if len(under(top)):
            return tuple(pos), bool(_near.level[under(top)].any())
        n = max(1, int(math.ceil(depth / (radius * 0.8))))
        for i in range(1, n + 1):
            low = top - depth * i / n
            k = under(low)
            if not len(k):
                continue
            high = top - depth * (i - 1) / n
            for _ in range(14):
                mid = (high + low) / 2.0
                got = under(mid)
                if len(got):
                    low, k = mid, got
                else:
                    high = mid
            return (float(pos[0]), float(pos[1]), high), bool(_near.level[k].any())
        return (float(pos[0]), float(pos[1]), top - depth), False


class Body:
    """A ball or a person-sized capsule with weight. Set ``velocity`` (or
    call :meth:`walk` every frame) and :meth:`update`::

        body = Body(world, (0, 0, 2), radius=0.3, height=1.7)
        body.walk(1.4, 0.0)          # metres a second, on the ground plane
        body.update(dt)
        body.position, body.on_ground, body.touched

    ``step`` climbs what is no higher (a stair); ``bounce`` 0–1 gives back
    that much of the speed against what it hits (a ball)."""

    def __init__(self, world: World, position=(0.0, 0.0, 0.0), *,
                 radius: float = 0.3, height: float = 0.0, step: float = 0.0,
                 bounce: float = 0.0, gravity: float = 9.81, ignore=()) -> None:
        self.world = world
        self.position = tuple(float(v) for v in position)
        self.velocity = [0.0, 0.0, 0.0]
        self.radius, self.height = float(radius), float(height)
        self.step, self.bounce = float(step), float(bounce)
        self.gravity = float(gravity)
        self.ignore = list(ignore)
        self.on_ground = False
        #: The solids met in the last update, and whether a wall was.
        self.touched: list = []
        self.hit_wall = False

    @property
    def centre(self):
        x, y, z = self.position
        return x, y, z + max(self.height / 2.0, self.radius)

    def walk(self, vx: float, vy: float) -> None:
        self.velocity[0], self.velocity[1] = float(vx), float(vy)

    def jump(self, speed: float = 4.0) -> bool:
        """Off the ground at ``speed``; False in the air."""
        if not self.on_ground:
            return False
        self.velocity[2] = float(speed)
        self.on_ground = False
        return True

    def update(self, dt: float) -> None:
        """One frame of ``dt`` seconds: across, then down."""
        dt = float(dt)
        if dt <= 0.0:
            return
        v, world = self.velocity, self.world
        standing = self.on_ground and v[2] <= 0.0
        v[2] -= self.gravity * dt
        across = np.array([v[0] * dt, v[1] * dt, 0.0])
        want = float(np.hypot(across[0], across[1]))
        climb = self.step if standing else 0.0
        fall = -v[2] * dt                        # down, positive
        # What there is round the whole frame, gathered once.
        near = world._around(np.array(self.position),
                             (want, abs(fall) + climb, 0.0),
                             self.radius, self.height, self.ignore)
        kw = {"ignore": self.ignore, "_near": near}

        def go(start, step):
            return world.move(start, step, self.radius, self.height, **kw)
        hits = []
        pos = self.position
        if want > 1e-9:
            hit = go(pos, across)
            # Up a stair: the same move from a step higher, when the way is
            # barred, it gets further there and it ends on a tread.
            if hit.wall and climb > 0.0:
                up = go(pos, (0.0, 0.0, climb))
                ahead = go(up.position, across)
                if (np.hypot(*ahead.moved[:2])
                        > np.hypot(*hit.moved[:2]) + want * 0.1):
                    low, tread = world.drop(
                        ahead.position, ahead.position[2] - pos[2],
                        self.radius, **kw)
                    if tread:
                        ahead.position = low
                        hit = ahead
            hits.append(hit)
            pos = hit.position
        self.on_ground = False
        if standing:
            # Kept on a slope or a stair going down; off an edge it falls.
            low, level = world.drop(pos, max(climb, want, fall, 0.02),
                                    self.radius, **kw)
            if level:
                pos, self.on_ground = low, True
        if not self.on_ground:
            hit = go(pos, (0.0, 0.0, -fall))
            hits.append(hit)
            pos = hit.position
            if v[2] <= 0.0:
                self.on_ground = hit.ground is not None or (
                    bool(hit) and world.drop(pos, 0.01, self.radius, **kw)[1])
            elif hit.ceiling:
                v[2] = 0.0
        self.position = pos
        self.hit_wall = any(h.wall for h in hits)
        seen = {id(s): s for h in hits for s in h.solids}
        self.touched = list(seen.values())
        if self.bounce > 0.0:
            for h in hits:
                for n in h.normals:
                    into = v[0] * n[0] + v[1] * n[1] + v[2] * n[2]
                    if into < 0.0:
                        back = 1.0 + (self.bounce if into < -0.5 else 0.0)
                        for i in range(3):
                            v[i] -= back * into * float(n[i])
            self.on_ground = self.on_ground and abs(v[2]) < 0.2
        if self.on_ground:
            v[2] = 0.0
