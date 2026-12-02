# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The ball of «Material for the render»: an approximate preview of how a
material answers light, drawn in a few milliseconds as its sliders move.

It is not a render. One ball of a metre across stands in a small made-up
studio — a window, a lamp, a horizon and a chequered wall behind — and each
pixel adds up what the render's material has: the colour or the picture at
its real size, the reflection of the studio blurred by the roughness, the
metal's tint, the varnish on top, the refraction, the grain of the relief,
the surface's own light and the maps (core.material_maps). numpy only: no
OpenGL context, no Blender.
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget

from core import finish as fin
from core import material_maps

#: The ball's radius, in half-widths of the picture.
RADIUS = 0.88
_KEY = np.array((-0.50, 0.62, 0.60))           # the window's direction
_KEY = _KEY / np.linalg.norm(_KEY)
_FILL = np.array((0.80, 0.25, 0.55))           # the small lamp's
_FILL = _FILL / np.linalg.norm(_FILL)
_EYE = np.array((0.0, 0.0, 1.0))


def _to_linear(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92,
                    1.055 * np.power(c, 1 / 2.4) - 0.055)


def _unit(v):
    return v / np.maximum(1e-9, np.linalg.norm(v, axis=-1, keepdims=True))


def _smooth(lo, hi, x):
    t = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _studio(d, rough):
    """The studio's light arriving from the directions ``d`` (N×3), blurred
    as a surface of roughness ``rough`` sees it."""
    blur = 0.02 + rough * 0.9
    light = 0.16 + 0.42 * _smooth(-blur, blur, d[:, 1])
    # Each lamp spreads with the roughness, and dims as it spreads.
    spread = rough * rough
    for way, size, power in ((_KEY, 0.16, 5.0), (_FILL, 0.05, 2.5)):
        off = 1.0 - d @ way
        wide = size * 0.5 + spread * 1.1
        edge = 0.01 + spread * 1.1
        gain = power * size / (size + spread * 1.6)
        light = light + gain * (1.0 - _smooth(wide - edge / 2,
                                              wide + edge, off))
    return np.repeat(light[:, None], 3, axis=1)


def _wall(x, y, rough=0.0):
    """The chequered wall behind the ball; ``rough`` blurs its squares
    away, as a frosted glass does."""
    even = (np.floor(x * 3.0) + np.floor(y * 3.0)) % 2
    keep = np.maximum(0.0, 1.0 - rough * 2.2)
    grey = 0.40 + (even - 0.5) * 0.22 * keep
    return np.repeat(grey[:, None], 3, axis=1)


def _hash(ix, iy, iz):
    n = np.sin(ix * 127.1 + iy * 311.7 + iz * 74.7) * 43758.5453
    return n - np.floor(n)


def _noise(p):
    """Smooth value noise at the points ``p`` (N×3)."""
    base = np.floor(p)
    f = p - base
    f = f * f * (3.0 - 2.0 * f)
    out = np.zeros(len(p))
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                weight = ((f[:, 0] if dx else 1 - f[:, 0])
                          * (f[:, 1] if dy else 1 - f[:, 1])
                          * (f[:, 2] if dz else 1 - f[:, 2]))
                out += weight * _hash(base[:, 0] + dx, base[:, 1] + dy,
                                      base[:, 2] + dz)
    return out


def _ruffled(n, amount, scale):
    """The ball's normals ``n``, ruffled by a grain."""
    p = n * scale
    here = _noise(p)
    step = 0.25
    slope = np.stack([_noise(p + axis * step) - here
                      for axis in np.eye(3)], axis=1) / step
    slope -= (slope * n).sum(1, keepdims=True) * n     # along the surface
    return _unit(n - slope * amount)


def _bytes_of(img: QImage, side: int):
    """The picture as H×W×4 bytes, no larger than ``side``."""
    if max(img.width(), img.height()) > side:
        img = img.scaled(side, side, Qt.KeepAspectRatio,
                         Qt.SmoothTransformation)
    img = img.convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(img.constBits(), dtype=np.uint8)
    raw = raw.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return raw.reshape(img.height(), img.width(), 4).copy()


def load_picture(path, side: int = 256):
    """The picture at ``path`` as linear RGB plus alpha (H×W×4), small
    enough for the ball; ``None`` when it cannot be read."""
    img = QImage(str(path)) if path else QImage()
    if img.isNull():
        return None
    out = _bytes_of(img, side) / 255.0
    out[..., :3] = _to_linear(out[..., :3])
    return out


def load_maps(maps, side: int = 256) -> dict:
    """The pictures of ``Material.maps`` ready for :func:`ball`: the relief
    as directions (H×W×3), roughness and metallic as 0–1 (H×W)."""
    out = {}
    for kind in ("normal", "roughness", "metallic"):
        path = material_maps.path_of(maps, kind)
        img = QImage(str(path)) if path else QImage()
        if img.isNull():
            continue
        px = _bytes_of(img, side)[..., :3] / 255.0
        if kind == "normal":
            px = px * 2.0 - 1.0
            if maps[kind].get("flip"):
                px[..., 1] *= -1.0
            out[kind] = px
        else:
            out[kind] = px[..., "rgb".index(maps[kind].get("channel", "r"))]
    return out


def _laid(n, tile):
    """Where a picture falls at the ball's normals ``n``, at its real size
    on a ball of one metre: how far across and down its tile, 0–1."""
    sw, sh = (max(1e-3, float(t or 1.0)) for t in tile[:2])
    u = np.arctan2(n[:, 0], n[:, 2]) * 0.5
    v = np.arcsin(np.clip(n[:, 1], -1.0, 1.0)) * 0.5
    turn = math.radians(float(tile[2] or 0.0))
    u, v = (u * math.cos(turn) + v * math.sin(turn),
            v * math.cos(turn) - u * math.sin(turn))
    return (u / sw) % 1.0, 1.0 - (v / sh) % 1.0


def _sample(picture, place):
    h, w = picture.shape[:2]
    return picture[np.floor(place[1] * h).astype(int) % h,
                   np.floor(place[0] * w).astype(int) % w]


def _in_relief(n, slope, amount, turn):
    """The normals ``n`` leaning as a normal map says at each point:
    ``slope`` runs along the picture's width, its height and outward."""
    across = _unit(np.stack([n[:, 2], np.zeros(len(n)), -n[:, 0]], axis=1))
    up = np.cross(n, across)
    a = math.radians(float(turn or 0.0))
    wide = across * math.cos(a) + up * math.sin(a)
    high = up * math.cos(a) - across * math.sin(a)
    return _unit(wide * slope[:, 0:1] * amount + high * slope[:, 1:2] * amount
                 + n * np.maximum(0.05, slope[:, 2:3]))


def _is_cut_out(picture) -> bool:
    """Whether a picture has a shape cut out: a leaf, a fence."""
    return picture is not None and float((picture[..., 3] < 0.1).mean()) > 0.02


def _card(x, y, tile):
    """A slightly bent card wearing the whole picture once, for a shape that
    is cut out (round the ball, a leaf was all hole). Which points of the
    preview it covers, its normals, and where the picture falls there."""
    sw, sh = (max(1e-3, float(t or 1.0)) for t in tile[:2])
    big = max(sw, sh)
    wide, high = RADIUS * sw / big, RADIUS * sh / big
    on = (np.abs(x) < wide) & (np.abs(y) < high)
    u, v = x[on] / wide, y[on] / high
    n = _unit(np.stack([u * 0.45, v * 0.45, np.ones(len(u))], axis=1))
    return on, n, ((u + 1.0) / 2.0, (1.0 - v) / 2.0)


def ball(side: int, values: dict, color=None, picture=None,
         tile=(1.0, 1.0, 0.0), opacity=None, ripples: bool = False,
         maps=None):
    """The preview as a ``side``×``side``×3 array of bytes.

    ``values`` are :func:`core.finish.effective`'s; ``color`` is RGB 0–1 and
    ``picture`` comes from :func:`load_picture`, laid every ``tile`` (width
    and height in metres, turn in degrees); one with a shape cut out is
    drawn on a card instead of the ball. ``ripples`` draws the relief as
    water's waves instead of a grain. ``maps`` comes from
    :func:`load_maps`, laid as the picture is."""
    maps = maps or {}
    axis = (np.arange(side) + 0.5) / side * 2.0 - 1.0
    gx, gy = np.meshgrid(axis, -axis)
    x, y = gx.ravel(), gy.ravel()
    scene = _wall(x, y)
    if _is_cut_out(picture):
        on, smooth_n, place = _card(x, y, tile)
        px, py = smooth_n[:, 0], smooth_n[:, 1]
        cover = on.astype(float)
    else:
        # A soft shadow on the wall sets the ball off from it.
        scene *= (0.65 + 0.35 * _smooth(
            RADIUS * 0.85, RADIUS * 1.15,
            np.hypot(x - 0.04, y + 0.06)))[:, None]
        r = np.hypot(x, y)
        cover = np.clip((RADIUS - r) * side / 2.0 + 0.5, 0.0, 1.0)
        on = cover > 0.0
        # The edge's half-covered pixels fall just outside: bring them in.
        fit = np.minimum(1.0, 0.9999 * RADIUS
                         / np.maximum(1e-9, r[on])) / RADIUS
        px, py = x[on] * fit, y[on] * fit
        smooth_n = np.stack([px, py, np.sqrt(1.0 - px * px - py * py)],
                            axis=1)
        place = _laid(smooth_n, tile)
    if picture is not None:
        texel = _sample(picture, place)
        base, alpha = texel[:, :3], texel[:, 3]
    else:
        rgb = tuple(color)[:3] if color is not None else (0.8, 0.8, 0.8)
        base = np.repeat(_to_linear(rgb)[None, :], len(px), axis=0)
        alpha = np.ones(len(px))

    n = smooth_n
    if "normal" in maps:
        n = _in_relief(n, _sample(maps["normal"], place), values["bump"],
                       tile[2])
    elif values["bump"] > 0.0:
        n = (_ruffled(n, values["bump"] * 1.6, 4.0) if ripples
             else _ruffled(n, values["bump"] * 0.9, 12.5))
    # One value per point: the map's, or the slider's for all of them.
    rough, metal = (_sample(maps[k], place) if k in maps
                    else np.full(len(px), float(values[k]))
                    for k in ("roughness", "metallic"))
    ior = values["ior"]
    through = values["transmission"] * (1.0 - metal)[:, None]
    metal = metal[:, None]
    facing = np.clip(n[:, 2], 0.0, 1.0)[:, None]
    bounce = 2.0 * facing * n - _EYE

    # ---- what comes back from inside: the paint, or what shows through
    shine = (0.30 + 0.16 * n[:, 1]
             + 0.85 * np.clip(n @ _KEY, 0.0, None)
             + 0.18 * np.clip(n @ _FILL, 0.0, None))
    body = base * shine[:, None]
    if values["transmission"] > 0.0:
        # In and out of a solid ball: the wall turned upside down, and more
        # of it toward the edge. With an index of 1 it goes straight on.
        bend = min(1.0, (1.0 - 1.0 / max(1.0, ior)) / 0.3)
        reach = RADIUS * (1.0 - bend * (2.0 + 2.2 * (px * px + py * py)))
        shift = (n - smooth_n)[:, :2] * 0.8
        seen = _wall(px * reach + shift[:, 0], py * reach + shift[:, 1],
                     rough)
        body = body * (1.0 - through) + seen * base * 1.15 * through

    # ---- what bounces off the surface
    f0 = min(1.0, 2.0 * values["specular"]
             * ((ior - 1.0) / (ior + 1.0)) ** 2)
    f0 = f0 * (1.0 - metal) + base * metal
    strength = f0 + (np.maximum(1.0 - rough[:, None], f0) - f0) \
        * (1.0 - facing) ** 5
    out = (body * (1.0 - metal) * (1.0 - strength)
           + _studio(bounce, rough) * strength)

    # ---- its own light, and the varnish over everything
    if values["emission"] > 0.0:
        # Held back as it grows, so a bright lamp still shows its colour.
        power = values["emission"] / (1.0 + values["emission"])
        out = out * (1.0 - power) + power * 1.1 * _to_linear(
            fin.kelvin_rgb(values["emission_k"]))
    if values["coat"] > 0.0:
        top = smooth_n[:, 2:3]
        film = values["coat"] * (0.04 + 0.96 * (1.0 - top) ** 5)
        out = (out * (1.0 - film)
               + _studio(2.0 * top * smooth_n - _EYE,
                         values["coat_roughness"]) * film)

    if opacity is not None and values["transmission"] <= 0.0:
        alpha = alpha * float(opacity)
    # A soft shoulder, so a lamp or a highlight does not burn flat.
    out = np.where(out > 0.8,
                   0.8 + 0.2 * (1.0 - np.exp(-(out - 0.8) / 0.8)), out)
    mix = (cover[on] * alpha)[:, None]
    scene[on] = scene[on] * (1.0 - mix) + out * mix
    return (_to_srgb(scene) * 255.0 + 0.5).astype(np.uint8).reshape(
        side, side, 3)


class MaterialPreview(QWidget):
    """The ball of one material; :meth:`show_values` redraws it."""

    SIDE = 210
    #: While a slider moves the ball is drawn this small, to follow it; in
    #: full once it rests this many milliseconds.
    QUICK = 112
    REST = 160

    def __init__(self, color=None, texture=None, opacity=None,
                 parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        texture = texture or {}
        self._look = {
            "color": color, "opacity": opacity,
            "picture": load_picture(texture.get("path")),
            "tile": (texture.get("sw"), texture.get("sh"),
                     texture.get("rot"))}
        self._values = fin.effective("matte")
        self._ripples = False
        self._image = None
        self._quick = None
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.setInterval(self.REST)
        self._rest.timeout.connect(self.update)

    def show_maps(self, maps, picture) -> None:
        """Lay other ``maps`` on the ball, over the picture at ``picture``."""
        self._look["maps"] = load_maps(maps)
        self._look["picture"] = load_picture(picture)
        self._image = None
        self.update()

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return QSize(self.SIDE, self.SIDE)

    def show_values(self, values: dict, ripples: bool = False) -> None:
        if values == self._values and ripples == self._ripples:
            return
        self._values, self._ripples = dict(values), ripples
        self._image = self._quick = None
        if self.isVisible():
            self._rest.start()
        self.update()

    def image(self) -> QImage:
        """The ball, at this screen's own pixels."""
        side = max(16, round(self.SIDE * self.devicePixelRatioF()))
        if self._image is None or self._image.width() != side:
            self._image = self._draw(side)
        return self._image

    def _draw(self, side: int) -> QImage:
        data = ball(side, self._values, ripples=self._ripples, **self._look)
        return QImage(data.tobytes(), side, side, side * 3,
                      QImage.Format_RGB888).copy()

    def _shown(self) -> QImage:
        """The ball to paint now: the quick one while a slider moves."""
        if self._image is not None or not self._rest.isActive():
            return self.image()
        if self._quick is None:
            self._quick = self._draw(self.QUICK)
        return self._quick

    def paintEvent(self, _ev) -> None:             # noqa: N802 — Qt override
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing
                         | QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 8, 8)
        p.setClipPath(path)
        p.drawImage(self.rect(), self._shown())
        p.end()
