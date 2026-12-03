# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What «Material for the render» can preview a material on, besides the
ball: a cube, its corner, a cloth, a floor and a room.

A shape says, once per size, what there is at each pixel it covers — the
point, its normal, the way to the eye, where a picture falls and the light
that reaches it — as a :class:`Surface`. The material is worked out in one
place for all of them (``views.material_preview.shade``), so a slider only
redoes that. To add a shape: write a function that takes the picture's side
and returns a Surface, and name it in :data:`SHAPES`.

Everything is in metres, with y up and z toward the eye, so a picture shows
at its real size. numpy only: no OpenGL context, no Blender.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

F = np.float32


def unit(v):
    return v / np.maximum(1e-9, np.sqrt((v * v).sum(-1, keepdims=True)))


def smooth(lo, hi, x):
    t = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _way(*c):
    c = np.array(c, dtype=np.float64)
    return c / np.linalg.norm(c)


#: Where the studio's light comes from: a window and a small lamp.
KEY = _way(-0.50, 0.62, 0.60)
FILL = _way(0.80, 0.25, 0.55)
_KEY, _FILL = KEY.astype(F), FILL.astype(F)


class Surface:
    """What a shape knows of the pixels it covers.

    ``scene`` is the picture without it (side² × 3, linear), ``on`` the
    pixels it covers and ``cover`` how much of each; a pixel may come twice,
    the farther layer before ``layer``. For each one: its point ``p``, its
    normal ``n``, the way to the ``eye``, ``u`` and ``v`` along a picture in
    metres, ``across`` (the way ``u`` grows) and ``foot``, the metres a
    pixel covers. ``right`` and ``up`` are the eye's."""

    layer = None

    def __init__(self, side: int) -> None:
        self.side = side
        self._behind = None

    def diffuse(self, n):
        """The light a matt surface with the normals ``n`` sends back."""
        raise NotImplementedError

    def mirror(self, way, rough):
        """What is seen along ``way``, blurred as ``rough`` does."""
        raise NotImplementedError

    def rounded(self, _metres):
        """The normals with the hard edges rounded, where there are any."""
        return self.n

    def frame(self, turn):
        """The ways a picture turned ``turn`` grows along and up."""
        high = np.cross(self.n, self.across)
        c, s = math.cos(turn), math.sin(turn)
        return self.across * c + high * s, high * c - self.across * s

    def sample(self, picture, tile):
        """``picture`` (H×W×n) laid every ``tile``: one row per pixel."""
        sw, sh = (max(1e-3, float(t or 1.0)) for t in tile[:2])
        turn = math.radians(float(tile[2] or 0.0))
        c, s = math.cos(turn), math.sin(turn)
        return _levels(picture).at((self.u * c + self.v * s) / sw,
                                   1.0 - (self.v * c - self.u * s) / sh,
                                   self.foot / max(sw, sh))

    def behind(self, n, rough, ior):
        """What shows through: the scene, shifted as the normals lean. An
        approximation — it does not follow the light inside."""
        if self._behind is None:
            self._behind = _Levels(self.scene.reshape(self.side, self.side, 3))
        bend = 0.22 * min(1.0, (1.0 - 1.0 / max(1.0, ior)) / 0.3)
        x = (self.on % self.side + 0.5) / self.side - (n @ self.right) * bend
        y = (self.on // self.side + 0.5) / self.side + (n @ self.up) * bend
        return self._behind.at(np.clip(x, 0.01, 0.99), np.clip(y, 0.01, 0.99),
                               2.0 ** (rough * 5.0) / self.side) * F(1.1)


# ---- a picture at every distance -------------------------------------------
class _Levels:
    """A picture and its ever smaller copies, so far away it blurs instead
    of sparkling."""

    def __init__(self, picture) -> None:
        img = np.asarray(picture, dtype=F)
        levels = [img]
        while min(img.shape[:2]) > 1:
            h, w = img.shape[0] // 2 * 2, img.shape[1] // 2 * 2
            img = img[:h, :w].reshape(h // 2, 2, w // 2, 2, -1).mean((1, 3))
            levels.append(img)
        self.h = np.array([lv.shape[0] for lv in levels])
        self.w = np.array([lv.shape[1] for lv in levels])
        self.start = np.cumsum([0, *(self.h * self.w)])[:-1]
        self.flat = np.concatenate(
            [lv.reshape(-1, lv.shape[2]) for lv in levels])

    def _level(self, lv, u, v):
        h, w = self.h[lv], self.w[lv]
        x, y = u * w - 0.5, v * h - 0.5
        x0, y0 = np.floor(x), np.floor(y)
        fx, fy = (x - x0)[:, None].astype(F), (y - y0)[:, None].astype(F)
        x0, y0 = x0.astype(np.int64), y0.astype(np.int64)
        x1, y1 = (x0 + 1) % w, (y0 + 1) % h
        x0, y0 = x0 % w, y0 % h
        top, low = self.start[lv] + y0 * w, self.start[lv] + y1 * w
        flat = self.flat
        return ((flat[top + x0] * (1 - fx) + flat[top + x1] * fx) * (1 - fy)
                + (flat[low + x0] * (1 - fx) + flat[low + x1] * fx) * fy)

    def at(self, u, v, foot):
        """The colours at ``u``, ``v`` (in pictures, from the top) when a
        pixel covers ``foot`` pictures."""
        last = len(self.h) - 1
        deep = np.clip(np.log2(np.maximum(1e-6, foot * max(
            self.h[0], self.w[0]))), 0, last)
        lv = np.floor(deep).astype(np.int64)
        part = (deep - lv)[:, None].astype(F)
        out = self._level(lv, u, v)
        # Halfway between two copies, some of each: no step where they meet.
        mix = np.flatnonzero(part[:, 0] > 0.02)
        if len(mix):
            far = self._level(np.minimum(lv[mix] + 1, last), u[mix], v[mix])
            out[mix] += (far - out[mix]) * part[mix]
        return out


_kept: dict = {}


def _levels(picture) -> _Levels:
    """``picture``'s :class:`_Levels`, kept while the window uses it."""
    key = id(picture)
    if key not in _kept or _kept[key][0] is not picture:
        while len(_kept) >= 4:                  # the colour and its maps
            _kept.pop(next(iter(_kept)))
        _kept[key] = (picture, _Levels(
            picture if picture.ndim == 3 else picture[..., None]))
    return _kept[key][1]


# ---- the eye ---------------------------------------------------------------
def _look(side, eye, target, angle):
    """The eye's place, its right, up and ahead, and what a pixel spans at
    one metre."""
    eye = np.array(eye, dtype=F)
    ahead = _way(*(np.array(target) - eye)).astype(F)
    right = _way(*np.cross(ahead, (0, 1, 0))).astype(F)
    return (eye, right, np.cross(right, ahead).astype(F), ahead,
            2.0 * math.tan(math.radians(angle) / 2.0) / side)


def _rays(side, right, up, ahead, span):
    """The way through each pixel."""
    a = ((np.arange(side, dtype=F) + 0.5) - side / 2.0) * F(span)
    x, y = np.meshgrid(a, -a)
    return unit(ahead + x.reshape(-1, 1) * right + y.reshape(-1, 1) * up)


def _wall(side):
    """The ball's chequered wall."""
    a = (np.arange(side) + 0.5) / side * 2.0 - 1.0
    x, y = np.meshgrid(a, -a)
    even = (np.floor(x * 3.0) + np.floor(y * 3.0)) % 2
    return np.repeat((0.40 + (even - 0.5) * 0.22).reshape(-1, 1), 3,
                     axis=1).astype(F)


def studio(way, rough):
    """The studio's light arriving along ``way`` (N), blurred as a surface
    of roughness ``rough`` sees it."""
    blur = 0.02 + rough * 0.9
    light = 0.16 + 0.42 * smooth(-blur, blur, way[:, 1])
    # Each lamp spreads with the roughness, and dims as it spreads.
    spread = rough * rough
    for lamp, size, power in ((KEY, 0.16, 5.0), (FILL, 0.05, 2.5)):
        off = 1.0 - way @ lamp.astype(way.dtype)
        wide = size * 0.5 + spread * 1.1
        edge = 0.01 + spread * 1.1
        gain = power * size / (size + spread * 1.6)
        light = light + gain * (1.0 - smooth(wide - edge / 2,
                                             wide + edge, off))
    return light


# ---- meshes: the cube and the cloth ----------------------------------------
def _grid(rows, cols):
    """The triangles of a grid of points."""
    i = np.arange(rows * cols).reshape(rows, cols)
    a, b, c, d = (q.ravel() for q in (i[:-1, :-1], i[1:, :-1],
                                      i[1:, 1:], i[:-1, 1:]))
    return np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])


def _draw(xy, depth, tri, side):
    """Which triangle shows at each pixel: the pixels, their triangle, the
    weight of its corners and how far it is."""
    a, b, c = (xy[tri[:, k]] for k in range(3))
    lo = np.ceil(np.minimum(np.minimum(a, b), c) - 0.5).astype(np.int64)
    hi = np.floor(np.maximum(np.maximum(a, b), c) - 0.5).astype(np.int64)
    lo, hi = np.maximum(lo, 0), np.minimum(hi, side - 1)
    size = np.maximum(hi - lo + 1, 0)
    many = size[:, 0] * size[:, 1]
    t = np.repeat(np.arange(len(tri)), many)
    k = np.arange(len(t)) - np.repeat(np.cumsum(many) - many, many)
    x = lo[t, 0] + k % size[t, 0]
    y = lo[t, 1] + k // size[t, 0]
    ab, ac = b - a, c - a
    area = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
    area = np.where(np.abs(area) < 1e-12, 1e-12, area)
    dx, dy = x + 0.5 - a[t, 0], y + 0.5 - a[t, 1]
    wb = (dx * ac[t, 1] - dy * ac[t, 0]) / area[t]
    wc = (dy * ab[t, 0] - dx * ab[t, 1]) / area[t]
    inside = (wb >= -1e-6) & (wc >= -1e-6) & (wb + wc <= 1.0 + 1e-6)
    t, wb, wc = t[inside], wb[inside], wc[inside]
    pixel = (y * side + x)[inside]
    weight = np.stack([1.0 - wb - wc, wb, wc], 1)
    far = (depth[tri[t]] * weight).sum(1)
    nearest = _nearest(pixel, far, side * side)
    return pixel[nearest], t[nearest], weight[nearest], far[nearest]


def _nearest(pixel, far, count):
    """For each pixel that comes, which of its rows is the nearest."""
    order = np.argsort(-far, kind="stable")        # the nearest is written last
    who = np.full(count, -1)
    who[pixel[order]] = order
    return who[who >= 0]


class _Piece(Surface):
    """A mesh in the studio. ``x`` and ``n`` are its points and normals,
    ``across`` the way ``uv`` grows, ``sky`` and ``lit`` how much of the
    studio and of its window each point sees."""

    #: Samples per pixel, each way: the soft edge of the piece.
    FINE = 2

    def __init__(self, side, look, tri, x, n, uv, across, sky, lit,
                 hidden=None) -> None:
        super().__init__(side)
        eye, self.right, self.up, ahead, span = look
        rel = x - eye
        depth = rel @ ahead
        big = side * self.FINE
        scale = self.FINE / (depth * span)
        xy = np.stack([big / 2.0 + rel @ self.right * scale,
                       big / 2.0 - rel @ self.up * scale], 1)
        pixel, t, weight, far = _draw(xy, depth, tri, big)
        if hidden is not None:                  # by what is not the material
            keep = ~hidden(pixel, far, big)
            pixel, t, weight, far = (q[keep] for q in (pixel, t, weight, far))
        pixel = pixel // big // self.FINE * side + pixel % big // self.FINE
        self.covered = (np.bincount(pixel, minlength=side * side)
                        / self.FINE ** 2).astype(F)
        q = _nearest(pixel, far, side * side)
        self.on = pixel[q]
        self.cover = self.covered[self.on]
        corner = tri[t[q]]
        weight = weight[q] / depth[corner]
        weight = (weight / weight.sum(1, keepdims=True)).astype(F)

        def at(values):
            return (values.astype(F)[corner] * weight[:, :, None]).sum(1)
        self.p = at(x)
        self.eye = unit(eye - self.p)
        self.n = unit(at(n))
        # The wrong side of a cloth shows too.
        back = (self.n * self.eye).sum(1) < 0.0
        self.n[back] *= -1.0
        self.u, self.v = at(uv).T
        across = at(across)
        self.across = unit(
            across - self.n * (across * self.n).sum(1, keepdims=True))
        self.sky = np.clip(at(sky[:, None])[:, 0], 0.0, 1.0)
        self.lit = np.clip(at(lit[:, None])[:, 0], 0.0, 1.0)
        self.sky[back] *= 0.5
        self.lit[back] = 0.0
        self.foot = (far[q] * span / np.sqrt(np.maximum(
            0.15, (self.n * self.eye).sum(1)))).astype(F)

    def diffuse(self, n):
        return ((0.32 + 0.16 * n[:, 1]) * self.sky
                + 0.92 * np.maximum(n @ _KEY, 0.0) * self.lit
                + 0.18 * np.maximum(n @ _FILL, 0.0) * self.sky)

    def mirror(self, way, rough):
        return (studio(way, rough) * (0.25 + 0.75 * self.sky))[:, None]


# ---- the cube ----------------------------------------------------------------
class _Cube(_Piece):
    """A cube of a metre on the studio's floor, seen from a corner."""

    HALF = 0.5
    TURN = math.radians(34.0)
    BACK = -1.6                                     # the wall behind
    #: The eye, what it looks at and how wide, in degrees.
    EYE, AT, WIDE = (0.0, 1.55, 3.6), (0.0, 0.44, 0.0), 27.0

    def __init__(self, side) -> None:
        c, s = math.cos(self.TURN), math.sin(self.TURN)
        self.turn = np.array(((c, 0, -s), (0, 1, 0), (s, 0, c)), dtype=F)
        look = _look(side, self.EYE, self.AT, self.WIDE)
        half, cells = self.HALF, 13
        a, b = (q.ravel() for q in np.meshgrid(
            np.linspace(-half, half, cells), np.linspace(-half, half, cells)))
        flat = np.full_like(a, half)
        zero, one = np.zeros_like(a), np.ones_like(a)
        # The three faces this eye sees: front, left or right, and top.
        faces = (((a, b, flat), (0, 0, 1), (1, 0, 0)),
                 ((flat, b, -a), (1, 0, 0), (0, 0, -1)),
                 ((-flat, b, a), (-1, 0, 0), (0, 0, 1)),
                 ((a, flat, -b), (0, 1, 0), (1, 0, 0)))
        x, n, across, tri = [], [], [], []
        for k, (place, out, along) in enumerate(faces):
            x.append(np.stack(place, 1))
            n.append(np.outer(one, out))
            across.append(np.outer(one, along))
            tri.append(_grid(cells, cells) + k * cells * cells)
        x = np.concatenate(x) @ self.turn + (0.0, half, 0.0)
        n, across = (np.concatenate(q) @ self.turn for q in (n, across))
        uv = np.tile(np.stack([a + half, b + half], 1), (len(faces), 1))
        # Near the floor there is less light about.
        sky = 1.0 - 0.55 * np.exp(-x[:, 1] / 0.16) * (1.0 - n[:, 1])
        super().__init__(side, look, np.concatenate(tri), x, n, uv, across,
                         sky, zero.repeat(len(faces)) + 1.0)
        self.scene = self._stage(side, look)
        self._local = (self.p - F((0.0, half, 0.0))) @ self.turn.T.astype(F)

    def rounded(self, metres):
        # A pixel that holds the whole edge sees only some of it.
        wide = np.maximum(F(metres), 0.75 * self.foot)[:, None]
        over = np.maximum(np.abs(self._local) - (self.HALF - wide), 0.0)
        out = unit((over * np.sign(self._local)) @ self.turn.astype(F)
                   + self.n * F(1e-6))
        return unit(self.n + (out - self.n) * np.minimum(1.0, metres / wide))

    def _stage(self, side, look):
        """The studio's chequered floor and wall, with the cube's shadow."""
        eye, right, up, ahead, span = look
        ray = _rays(side, right, up, ahead, span)
        fall = -eye[1] / np.minimum(ray[:, 1], -1e-3)
        floor = (ray[:, 1] < -1e-3) & (eye[2] + ray[:, 2] * fall > self.BACK)
        reach = np.where(floor, fall, (self.BACK - eye[2])
                         / np.minimum(ray[:, 2], -1e-3))
        p = eye + ray * reach[:, None]
        along = np.where(floor, p[:, 2], p[:, 1])
        even = (np.floor(p[:, 0] * 3.0) + np.floor(along * 3.0)) % 2
        grey = np.where(floor, 0.42, 0.40) + (even - 0.5) * 0.14
        corner = np.abs(np.where(floor, p[:, 2] - self.BACK, p[:, 1]))
        grey *= 1.0 - 0.25 * np.exp(-corner / 0.25)
        i = np.flatnonzero(floor)
        q = p[i] @ self.turn.T
        off = np.maximum(np.abs(q[:, (0, 2)]) - self.HALF, 0.0)
        grey[i] *= 1.0 - 0.45 * np.exp(-np.hypot(*off.T) / 0.09)
        grey[i] *= 0.45 + 0.55 * self._sunlit(q)
        return np.repeat(grey[:, None], 3, axis=1).astype(F)

    def _sunlit(self, q):
        """How much of the window each point of the floor sees: rays to
        several places of it, past the cube or not."""
        half, lit = self.HALF, np.zeros(len(q), F)
        spots = [(a, b) for a in (-1, 0, 1) for b in (-1, 0, 1)]
        wide = _way(*np.cross(KEY, (0, 1, 0)))
        high = np.cross(wide, KEY)
        low = np.array((-half, 0.0, -half))
        top = np.array((half, 2.0 * half, half))
        for a, b in spots:
            way = _way(*(KEY + 0.07 * (a * wide + b * high))) @ self.turn.T
            one, two = (low - q) / way, (top - q) / way
            enter = np.minimum(one, two).max(1)
            leave = np.maximum(one, two).min(1)
            lit += (leave < np.maximum(enter, 0.0))
        return lit / len(spots)

    def mirror(self, way, rough):
        """The studio's lamps and its chequered floor, with a lit panel
        standing on it at each side: what the flat faces look at."""
        down = np.maximum(-way[:, 1], 1e-3)
        t = np.minimum(self.p[:, 1] / down, 30.0)
        x, z = self.p[:, 0] + way[:, 0] * t, self.p[:, 2] + way[:, 2] * t
        even = (np.floor(x * 3.0) + np.floor(z * 3.0)) % 2
        keep = np.clip(1.0 - 2.2 * rough, 0, 1) * np.clip(1.3 - t / 4.0, 0, 1)
        # Where the surface bends, the squares are too thin to be seen.
        bent = 1.0 - (unit(way + self.eye) * self.n).sum(1)
        keep = keep * np.clip(1.0 - bent * 40.0, 0.0, 1.0)
        floor = ((0.36 + (even - 0.5) * 0.16 * keep)
                 * (0.4 + 0.6 * smooth(0.0, 0.35, t)))
        edge = 0.02 + rough * 0.5
        below = smooth(-edge, edge, -way[:, 1])
        level = np.sqrt(way[:, 0] ** 2 + way[:, 2] ** 2 + 1e-6)
        wide, far = 0.006 + rough * 0.25, 0.04 + rough * 1.5
        turned = np.abs(np.abs(way[:, 0]) / level - 0.91)
        panel = ((1.0 - smooth(0.034 - wide, 0.034 + wide, turned))
                 * smooth(-far, far, t * level - 1.5)
                 * smooth(-edge, edge, 0.5 - way[:, 1])
                 * np.where(way[:, 0] < 0.0, 2.4, 1.5) / (1.0 + 4.0 * rough))
        return (studio(way, rough) * (1.0 - below) + floor * below
                + panel)[:, None]


def cube(side) -> Surface:
    return _Cube(side)


class _Corner(_Cube):
    """The cube's nearest corner from close by: a foot of it, to see a
    rounding of millimetres."""

    EYE, AT, WIDE = (0.0, 1.62, 1.62), (-0.14, 0.965, 0.66), 14.0


def corner(side):
    return _Corner(side)


# ---- the cloth ---------------------------------------------------------------
#: The ball under the cloth, in metres; the cloth's side.
CLOTH_BALL, CLOTH_SIDE = 0.5, 2.0


@lru_cache(maxsize=1)
def cloth_mesh():
    """The cloth as ``scripts/gen_preview_cloth.py`` left it: its points,
    and how much of the studio and of its window each one sees."""
    from core.paths import app_root
    with np.load(app_root() / "resources" / "preview" / "cloth.npz") as f:
        return (f["points"] / 20000.0, f["sky"] / 255.0, f["lit"] / 255.0)


def finer(a):
    """A grid with a point more between each two, along a smooth curve."""
    for axis in (0, 1):
        a = np.moveaxis(a, axis, 0)
        p = np.concatenate([2 * a[:1] - a[1:2], a, 2 * a[-1:] - a[-2:-1]])
        out = np.empty((2 * len(a) - 1, *a.shape[1:]))
        out[::2] = a
        out[1::2] = (9.0 * (p[1:-2] + p[2:-1]) - p[:-3] - p[3:]) / 16.0
        a = np.moveaxis(out, 0, axis)
    return a


def grid_normals(x):
    """The normals of a grid of points, and the way its columns grow."""
    along = np.gradient(x, axis=1)
    return unit(np.cross(along, np.gradient(x, axis=0))), unit(along)


class _Cloth(_Piece):
    """A square cloth let fall on a ball, against the ball's wall."""

    def __init__(self, side) -> None:
        x, sky, lit = cloth_mesh()
        x = finer(x)
        look = _look(side, (0.0, 1.0, 5.0), (0.0, -0.15, 0.0), 16.4)
        eye, right, up, ahead, span = look
        radius = CLOTH_BALL - 0.004
        n, across = grid_normals(x)
        a = np.linspace(-CLOTH_SIDE / 2, CLOTH_SIDE / 2, len(x))
        # The cloth lies turned: so, a picture stands upright on its front.
        uv = np.stack(np.meshgrid(-a, -a), -1)

        def ball(ray):
            """How far each ray meets the ball, and by how much it misses."""
            b = ray @ eye
            gap = np.sqrt(np.maximum(0.0, eye @ eye - b * b)) - radius
            return (-b - np.sqrt(np.maximum(
                0.0, b * b - (eye @ eye - radius ** 2))), gap, -b)

        def hidden(pixel, far, big):
            px = (pixel % big + 0.5 - big / 2.0) * span / self.FINE
            py = (big / 2.0 - pixel // big - 0.5) * span / self.FINE
            ray = unit(ahead + px[:, None] * right + py[:, None] * up)
            reach, gap, _b = ball(ray)
            return (gap < 0.0) & (far > reach * (ray @ ahead) + 0.02)
        super().__init__(
            side, look, _grid(*x.shape[:2]), x.reshape(-1, 3),
            n.reshape(-1, 3), uv.reshape(-1, 2), -across.reshape(-1, 3),
            0.15 + 0.85 * finer(sky).ravel(), finer(lit).ravel(), hidden)

        # The dark ball that shows under it, and the shadow of both.
        ray = _rays(side, right, up, ahead, span)
        reach, gap, away = ball(ray)
        edge = np.clip(0.5 - gap / (away * span), 0.0, 1.0)
        shade = np.maximum(self.covered, edge).reshape(side, side)
        step, wide = max(1, round(side * 0.02)), max(1, round(side * 0.03))
        shade = _blurred(np.pad(shade, wide * 3)[
            wide * 3 - 2 * step:, wide * 3 - step:], wide)[:side, :side]
        scene = _wall(side) * (1.0 - 0.45 * shade.reshape(-1, 1))
        m = unit(eye + ray * reach[:, None])
        grey = (0.16 * (0.45 + 0.35 * m[:, 1] + 0.4 * np.maximum(m @ _KEY, 0))
                * (1.0 - 0.5 * smooth(-0.35, 0.1, m[:, 1])))
        self.scene = (scene + (np.maximum(grey, 0.02) - scene.T).T
                      * edge[:, None]).astype(F)


def _blurred(a, wide):
    """``a`` softened over ``wide`` pixels each way."""
    for _ in range(3):
        for axis in (0, 1):
            total = np.cumsum(np.moveaxis(
                np.pad(a, [(wide + 1, wide) if k == axis else (0, 0)
                           for k in (0, 1)]), axis, 0), axis=0)
            a = np.moveaxis((total[2 * wide + 1:] - total[:-2 * wide - 1])
                            / (2 * wide + 1), 0, axis)
    return a


def cloth(side) -> Surface:
    return _Cloth(side)


# ---- the floor -----------------------------------------------------------------
class _Floor(Surface):
    """A floor seen from standing on it, up to a wall with a big window."""

    BACK = F(-4.2)

    def __init__(self, side) -> None:
        super().__init__(side)
        eye, self.right, self.up, ahead, span = _look(
            side, (0.0, 1.25, 2.6), (0.0, 0.10, -0.6), 48.0)
        ray = _rays(side, self.right, self.up, ahead, span)
        self.p = np.broadcast_to(eye, ray.shape)
        self.scene = np.repeat(np.minimum(
            self.mirror(ray, np.zeros(len(ray), F)), 1.6), 3, 1).astype(F)
        reach = -eye[1] / np.minimum(ray[:, 1], -1e-3)
        self.on = np.flatnonzero((ray[:, 1] < -1e-3)
                                 & (eye[2] + ray[:, 2] * reach > self.BACK))
        reach = reach[self.on]
        self.cover = np.ones(len(self.on), F)
        self.eye = -ray[self.on]
        self.p = p = (eye - self.eye * reach[:, None]).astype(F)
        # What a see-through floor lets see.
        even = (np.floor(p[:, 0] * 2.0) + np.floor(p[:, 2] * 2.0)) % 2
        self.scene[self.on] = (0.36 + (even - 0.5) * 0.12)[:, None]
        self.n = np.zeros_like(p)
        self.n[:, 1] = 1.0
        self.across = np.zeros_like(p)
        self.across[:, 0] = 1.0
        self.u, self.v = p[:, 0], -p[:, 2]
        self.foot = reach * F(span) / np.sqrt(
            np.maximum(0.03, self.eye[:, 1]))
        self._sky = 1.0 - 0.5 * np.exp(-(p[:, 2] - self.BACK) / 0.35)
        to = np.array((-0.5, 1.5, self.BACK), F) - p
        far = np.sqrt((to * to).sum(1))
        self._to = to / far[:, None]
        self._pour = (3.2 * np.clip(-self._to[:, 2], 0, 1)
                      / (0.8 + far * far * 0.35))

    def diffuse(self, n):
        return ((0.34 + 0.16 * n[:, 1]) * self._sky
                + self._pour * np.maximum((n * self._to).sum(1), 0.0))

    def mirror(self, way, rough):
        """The wall and its window, or the ceiling."""
        t = (self.BACK - self.p[:, 2]) / np.minimum(way[:, 2], -1e-3)
        x = self.p[:, 0] + way[:, 0] * t + F(0.5)
        y = self.p[:, 1] + way[:, 1] * t
        blur = 0.015 + rough * np.minimum(t, 8.0) * 0.55
        pane = (smooth(-blur, blur, 1.5 - np.abs(x))
                * smooth(-blur, blur, y - 0.45) * smooth(-blur, blur, 2.5 - y))
        bar = 1.0 - 0.8 * (1.0 - smooth(0.02, 0.05 + blur, np.abs(x))) \
            * np.maximum(0.0, 1.0 - 3.0 * rough)
        wall = 0.34 + 0.05 * np.clip(y, 0.0, 2.0)
        return np.where(way[:, 2] < -0.02, wall * (1.0 - pane)
                        + 2.6 * pane * bar,
                        0.45 + 0.3 * np.clip(way[:, 1], 0, 1))[:, None]


def floor(side) -> Surface:
    return _Floor(side)


# ---- the room ------------------------------------------------------------------
class _Room(Surface):
    """A room lit by the window on its left, with the material on the floor
    and on a ball of a metre."""

    LOW, HIGH = np.array((-2, 0, -2.2), F), np.array((2, 2.5, 3.2), F)
    #: The window: its sill and head, and its two sides along the wall.
    SILL, HEAD, FAR, NEAR = 0.75, 2.15, -1.5, 0.1
    SUN = _way(-0.80, 0.62, -0.18).astype(F)
    BALL, RADIUS = np.array((0.42, 0.5, 0.25), F), F(0.5)

    def __init__(self, side) -> None:
        super().__init__(side)
        eye, self.right, self.up, ahead, span = _look(
            side, (0.75, 1.35, 3.0), (-0.22, 0.78, -1.0), 54.0)
        ray = _rays(side, self.right, self.up, ahead, span)
        reach, axis = self._walls(eye, ray)
        p = (eye + ray * reach[:, None]).astype(F)
        n = np.zeros_like(p)
        rows = np.arange(len(p))
        n[rows, axis] = -np.sign(ray[rows, axis])
        ground = (axis == 1) & (p[:, 1] < 1.0)
        self.scene = self._decor(p, n, axis, ground)

        # The ball, with a soft edge.
        rel = eye - self.BALL
        b = ray @ rel
        root = b * b - (rel @ rel - self.RADIUS ** 2)
        gap = np.sqrt(np.maximum(0.0, rel @ rel - b * b)) - self.RADIUS
        edge = np.clip(0.5 - gap / (np.maximum(-b, 0.1) * span), 0.0, 1.0)
        one, two = np.flatnonzero(ground & (edge < 1.0)), np.flatnonzero(edge)
        near = -b[two] - np.sqrt(np.maximum(root[two], 0.0))
        ball = (eye + ray[two] * near[:, None]).astype(F)
        out = unit(ball - self.BALL)
        self.layer = len(one)
        self.on = np.concatenate([one, two])
        self.cover = np.concatenate([np.ones(len(one)), edge[two]]).astype(F)
        self.eye = -ray[self.on]
        self.p = np.concatenate([p[one], ball])
        self.n = np.concatenate([n[one], out]).astype(F)
        self.u = np.concatenate([p[one, 0], np.arctan2(out[:, 0], out[:, 2])
                                 * self.RADIUS])
        self.v = np.concatenate([-p[one, 2], np.arcsin(np.clip(
            out[:, 1], -1, 1)) * self.RADIUS])
        along = np.zeros((len(one), 3), F)
        along[:, 0] = 1.0
        self.across = np.concatenate([along, unit(np.stack(
            [out[:, 2], 0.0 * out[:, 0], -out[:, 0]], 1))]).astype(F)
        self.foot = (np.concatenate([reach[one], near]) * span / np.sqrt(
            np.maximum(0.1, (self.n * self.eye).sum(1)))).astype(F)
        self._light = self._lights(self.p, self.n,
                                   np.arange(len(self.on)) >= self.layer)

    def _walls(self, p, way):
        """How far the room ends from ``p`` along ``way``, and across which
        axis."""
        safe = np.where(np.abs(way) < 1e-6, 1e-6, way)
        t = np.where(safe > 0, (self.HIGH - p) / safe, (self.LOW - p) / safe)
        axis = t.argmin(1)
        return np.take_along_axis(t, axis[:, None], 1)[:, 0], axis

    def _window(self, y, z, blur):
        return (smooth(-blur, blur, y - self.SILL)
                * smooth(-blur, blur, self.HEAD - y)
                * smooth(-blur, blur, z - self.FAR)
                * smooth(-blur, blur, self.NEAR - z))

    def _decor(self, p, n, axis, ground):
        """The room without the material: plaster, skirting and window."""
        paint = np.full((len(p), 3), 0.72)
        paint[axis == 1] = 0.80
        paint[ground] = (0.40, 0.37, 0.34)
        paint[(axis != 1) & (p[:, 1] < 0.09)] = 0.82
        self._light = self._lights(p, n, np.zeros(len(p), bool))
        scene = paint * self.diffuse(n)[:, None]
        left, (y, z) = (axis == 0) & (p[:, 0] < 0.0), p.T[1:]
        scene[left & (y > self.SILL - 0.06) & (y < self.HEAD + 0.06)
              & (z > self.FAR - 0.06) & (z < self.NEAR + 0.06)] = 0.62
        pane = (self._window(y, z, 0.012) * left
                * (np.abs(z - self._bar()) > 0.03))[:, None]
        return (scene * (1.0 - pane)
                + np.array((0.95, 1.02, 1.15)) * pane).astype(F)

    def _bar(self):
        return (self.FAR + self.NEAR) / 2.0

    def _pour(self, p):
        """The window's light at ``p`` as a vector: its product with any
        normal is what that surface gets."""
        out, rows, cols = np.zeros_like(p), 3, 4
        high, wide = self.HEAD - self.SILL, self.NEAR - self.FAR
        for i in range(rows):
            for j in range(cols):
                to = np.array((self.LOW[0] - 0.02,
                               self.SILL + (i + 0.5) / rows * high,
                               self.FAR + (j + 0.5) / cols * wide), F) - p
                r2 = (to * to).sum(1) + F(0.05)
                r = np.sqrt(r2)
                out += to * (np.maximum(0.0, -to[:, 0] / r) / (r2 * r))[
                    :, None]
        return out * F(1.15 * high * wide / (rows * cols))

    def _lights(self, p, n, on_ball):
        """The window, the corners' dimness and the patch of sun at ``p``,
        with what the ball keeps from them."""
        rel = p - self.BALL
        r2 = (rel * rel).sum(1)

        def past(way):
            m = (rel * way).sum(1)
            return (m < 0.0) & ~on_ball, np.sqrt(
                np.maximum(0.0, r2 - m * m)) - self.RADIUS
        before, gap = past(unit(np.array((-2.0, 1.45, -0.7), F) - p))
        pour = self._pour(p) * np.where(
            before, smooth(-0.25, 0.25, gap), 1.0)[:, None].astype(F)
        dim = np.ones(len(p), F)
        for k in range(3):
            for off in (p[:, k] - self.LOW[k], self.HIGH[k] - p[:, k]):
                dim *= 1.0 - 0.42 * np.exp(-np.maximum(off, 0.0) / 0.30) \
                    * (1.0 - np.abs(n[:, k]))
        r = np.maximum(np.sqrt(r2), self.RADIUS)
        dim *= np.where(on_ball, 1.0, 1.0 - 0.75 * (self.RADIUS / r) ** 3
                        * np.clip(0.2 - (rel * n).sum(1) / r, 0, 1))
        t = (self.LOW[0] - p[:, 0]) / self.SUN[0]
        _x, y, z = (p + self.SUN * t[:, None]).T
        before, gap = past(self.SUN)
        sun = (1.5 * self._window(y, z, 0.03) * (t > 0.02)
               * (np.abs(z - self._bar()) > 0.03)
               * np.where(before, smooth(-0.02, 0.02, gap), 1.0))
        return pour, dim, sun.astype(F)

    def diffuse(self, n):
        pour, dim, sun = self._light
        return (0.36 * dim + np.maximum((n * pour).sum(1), 0.0)
                + sun * np.maximum(n @ self.SUN, 0.0))

    def mirror(self, way, rough):
        """The walls, the window and, from the floor, the ball."""
        t, axis = self._walls(self.p, way)
        x, y, z = (self.p + way * t[:, None]).T
        t = np.minimum(t, 4.0)
        glow = np.where((axis == 1) & (y < 1.0), 0.24,
                        np.where(axis == 0, 0.50, 0.52))
        blur = 0.02 + rough * t * 0.8
        pane = self._window(y, z, blur) * (
            (way[:, 0] < 0.0) & (np.abs(x - self.LOW[0]) < blur))
        out = (glow * (1.0 - pane)
               + 3.2 / (1.0 + 2.0 * rough * rough * t) * pane)
        k = self.layer
        rel = self.p[:k] - self.BALL
        m = (rel * way[:k]).sum(1)
        gap = np.sqrt(np.maximum(0.0, (rel * rel).sum(1) - m * m)) \
            - self.RADIUS
        edge = 0.01 + rough[:k] * np.minimum(np.abs(m), 2.0) * 0.6
        seen = smooth(-edge, edge, -gap) * (m < 0.0)
        out[:k] += (0.26 - out[:k]) * seen
        return out[:, None]


def room(side) -> Surface:
    return _Room(side)


#: The shapes besides the ball, by the name the settings keep.
SHAPES = {"cube": cube, "corner": corner, "cloth": cloth, "floor": floor,
          "room": room}


@lru_cache(maxsize=8)
def surface(shape: str, side: int) -> Surface:
    """``shape`` drawn ``side`` pixels wide, kept for the next time."""
    return SHAPES[shape](side)
