# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The preview of «Material for the render»: an approximate look at how a
material answers light, drawn in a few milliseconds as its sliders move.

It is not a render. The material goes on a ball of a metre across in a small
made-up studio — a window, a lamp, a horizon and a chequered wall behind —
or on one of the shapes of ``views.preview_shapes``: a cube, its corner, a
cloth, a floor, a room. Each pixel adds up what the render's material has:
the colour or the picture at its real size, the reflection of what is around
blurred by the roughness, the metal's tint, the varnish on top, the
refraction, the grain of the relief, a cloth's sheen, the light through a
leaf, a metal's brushing, the surface's own light and the maps
(core.material_maps). numpy only: no OpenGL context, no Blender.
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget

from core import finish as fin
from core import material_maps
from views import preview_shapes
from views.preview_shapes import FILL, KEY, Surface, smooth, studio, unit

#: The ball's radius, in half-widths of the picture.
RADIUS = 0.88
_EYE = np.array((0.0, 0.0, 1.0))


def _to_linear(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92,
                    1.055 * np.power(c, 1 / 2.4) - 0.055)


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


def _ruffled(n, p, amount):
    """The normals ``n`` at the points ``p``, ruffled by a grain."""
    here = _noise(p)
    step = 0.25
    slope = np.stack([_noise(p + axis * step) - here
                      for axis in np.eye(3, dtype=p.dtype)], axis=1) / step
    slope -= (slope * n).sum(1, keepdims=True) * n     # along the surface
    return unit(n - slope * amount)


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
    n = unit(np.stack([u * 0.45, v * 0.45, np.ones(len(u))], axis=1))
    return on, n, ((u + 1.0) / 2.0, (1.0 - v) / 2.0)


class _Ball(Surface):
    """The ball or, for a picture with a shape cut out, the card."""

    foot = 0.0

    def __init__(self, side: int, picture=None, tile=(1.0, 1.0, 0.0)) -> None:
        super().__init__(side)
        axis = (np.arange(side) + 0.5) / side * 2.0 - 1.0
        gx, gy = np.meshgrid(axis, -axis)
        x, y = gx.ravel(), gy.ravel()
        self.scene = _wall(x, y)
        if _is_cut_out(picture):
            on, self.n, self._place = _card(x, y, tile)
            self._x, self._y = self.n[:, 0], self.n[:, 1]
            cover = on.astype(float)
        else:
            # A soft shadow on the wall sets the ball off from it.
            self.scene *= (0.65 + 0.35 * smooth(
                RADIUS * 0.85, RADIUS * 1.15,
                np.hypot(x - 0.04, y + 0.06)))[:, None]
            r = np.hypot(x, y)
            cover = np.clip((RADIUS - r) * side / 2.0 + 0.5, 0.0, 1.0)
            on = cover > 0.0
            # The edge's half-covered pixels fall just outside: bring them in.
            fit = np.minimum(1.0, 0.9999 * RADIUS
                             / np.maximum(1e-9, r[on])) / RADIUS
            px, py = self._x, self._y = x[on] * fit, y[on] * fit
            self.n = np.stack([px, py, np.sqrt(1.0 - px * px - py * py)],
                              axis=1)
            self._place = _laid(self.n, tile)
        self.on = np.flatnonzero(on)
        self.cover = cover[on]
        self.eye = np.broadcast_to(_EYE, self.n.shape)
        self.p = self.n * 0.5
        self.u, self.v = self.p[:, 0], self.p[:, 1]
        self.across = unit(np.stack(
            [self.n[:, 2], np.zeros(len(self.n)), -self.n[:, 0]], axis=1))

    def sample(self, picture, tile):
        return _sample(picture, self._place)

    def diffuse(self, n):
        return (0.30 + 0.16 * n[:, 1] + 0.85 * np.clip(n @ KEY, 0.0, None)
                + 0.18 * np.clip(n @ FILL, 0.0, None))

    def mirror(self, way, rough):
        return studio(way, rough)[:, None]

    def behind(self, n, rough, ior):
        # In and out of a solid ball: the wall turned upside down, and more
        # of it toward the edge. With an index of 1 it goes straight on.
        x, y = self._x, self._y
        bend = min(1.0, (1.0 - 1.0 / max(1.0, ior)) / 0.3)
        reach = RADIUS * (1.0 - bend * (2.0 + 2.2 * (x * x + y * y)))
        shift = (n - self.n)[:, :2] * 0.8
        return 1.15 * _wall(x * reach + shift[:, 0], y * reach + shift[:, 1],
                            rough)


def ball(side: int, values: dict, color=None, picture=None,
         tile=(1.0, 1.0, 0.0), opacity=None, ripples: bool = False,
         maps=None, grain: float = fin.GRAIN):
    """The material on the ball; the rest, as in :func:`shade`."""
    return shade(_Ball(side, picture, tile), values, color, picture, tile,
                 opacity, ripples, maps, grain)


#: What each finish is shown on in the gallery: its colour, the typical one.
SAMPLES = {
    "matte": (0.83, 0.80, 0.74), "satin": (0.42, 0.56, 0.60),
    "gloss": (0.72, 0.16, 0.12), "varnished": (0.62, 0.38, 0.20),
    "glow": (1.0, 0.25, 0.50), "metal": (0.76, 0.76, 0.78),
    "brushed": (0.76, 0.76, 0.78), "mirror": (0.95, 0.95, 0.96),
    "metallic_paint": (0.62, 0.05, 0.06), "glass": (0.90, 0.97, 0.96),
    "window": (0.88, 0.96, 0.95), "frosted": (0.93, 0.98, 0.98),
    "water": (0.16, 0.42, 0.50), "fabric": (0.30, 0.46, 0.58),
    "velvet": (0.48, 0.07, 0.17), "leather": (0.45, 0.24, 0.13),
    "curtain": (0.92, 0.88, 0.78), "leaves": (0.30, 0.52, 0.14),
}
_thumbs: dict = {}


def thumbnail(finish: str, side: int) -> QImage:
    """What ``finish`` looks like, ``side`` pixels across; drawn once."""
    key = finish, side
    if key not in _thumbs:
        big = side * 2                         # finer than drawn that small
        data = ball(big, fin.effective(finish), SAMPLES[finish],
                    ripples=finish == "water",
                    grain=fin.FINE_GRAIN.get(finish, fin.GRAIN))
        _thumbs[key] = QImage(
            data.tobytes(), big, big, big * 3, QImage.Format_RGB888).scaled(
            side, side, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return _thumbs[key]


def _brushed_mirror(on, n, rough, amount):
    """The reflection stretched across the scratches, and the scratches."""
    _wide, high = on.frame(0.0)
    out = 0.0
    for lean, weight in ((-1.0, 0.15), (-0.5, 0.22), (0.0, 0.26),
                         (0.5, 0.22), (1.0, 0.15)):
        m = unit(n + high * (lean * 0.45 * amount))
        up = (m * on.eye).sum(1)[:, None]
        out = out + weight * on.mirror(2.0 * up * m - on.eye, rough)
    lines = _noise(np.stack([on.u * 2.5, on.v * 130.0,
                             np.zeros(len(n))], axis=1)) - 0.5
    seen = np.clip(1.3 - on.foot * 80.0, 0.0, 1.0)     # none from afar
    return out * (1.0 + 0.45 * amount * lines * seen)[:, None]


def shade(on, values: dict, color=None, picture=None,
          tile=(1.0, 1.0, 0.0), opacity=None, ripples: bool = False,
          maps=None, grain: float = fin.GRAIN):
    """The material on the surface ``on`` (preview_shapes.Surface), as a
    side × side × 3 array of bytes.

    ``values`` are :func:`core.finish.effective`'s; ``color`` is RGB 0–1 and
    ``picture`` comes from :func:`load_picture`, laid every ``tile`` (width
    and height in metres, turn in degrees). ``ripples`` draws the relief as
    water's waves instead of a grain, ``grain`` of them to the metre. ``maps`` comes from :func:`load_maps`,
    laid as the picture is."""
    maps = maps or {}
    many = len(on.n)
    if picture is not None:
        texel = on.sample(picture, tile)
        base, alpha = texel[:, :3], texel[:, 3]
    else:
        rgb = tuple(color)[:3] if color is not None else (0.8, 0.8, 0.8)
        base = np.repeat(_to_linear(rgb)[None, :], many,
                         axis=0).astype(on.n.dtype)
        alpha = np.ones(many)

    n = smooth_n = on.n
    if values["edge_radius"] > 0.0:
        n = smooth_n = on.rounded(values["edge_radius"])
    if "normal" in maps:
        slope, amount = on.sample(maps["normal"], tile), values["bump"]
        wide, high = on.frame(math.radians(float(tile[2] or 0.0)))
        n = unit(wide * slope[:, 0:1] * amount
                 + high * slope[:, 1:2] * amount
                 + n * np.maximum(0.05, slope[:, 2:3]))
    elif values["bump"] > 0.0:
        # So many to the metre, and none where a pixel would hold several.
        scale, amount = (8.0, 1.6) if ripples else (grain, 0.9)
        amount = values["bump"] * amount * np.clip(1.2 - on.foot * scale,
                                                   0.0, 1.0)
        n = _ruffled(n, on.p * scale, np.reshape(amount, (-1, 1)))
    # One value per point: the map's, or the slider's for all of them.
    rough, metal = (on.sample(maps[k], tile).reshape(-1) if k in maps
                    else np.full(many, values[k], dtype=on.n.dtype)
                    for k in ("roughness", "metallic"))
    ior = values["ior"]
    through = values["transmission"] * (1.0 - metal)[:, None]
    metal = metal[:, None]
    facing = np.clip((n * on.eye).sum(1), 0.0, 1.0)[:, None]

    # ---- what comes back from inside: the paint, or what shows through
    body = base * on.diffuse(n)[:, None]
    if values["translucency"] > 0.0:
        # The light behind it, the other side of the studio.
        glow = base * (0.65 + 0.5 * on.diffuse(-n)[:, None])
        body += (glow - body) * values["translucency"]
    if values["transmission"] > 0.0:
        # Through a thin sheet everything shows straight.
        seen = (on.behind(on.n, rough * 0.0, 1.0) if values["thin"] >= 0.5
                else on.behind(n, rough, ior))
        body = body * (1.0 - through) + seen * base * through

    # ---- what bounces off the surface
    f0 = min(1.0, 2.0 * values["specular"]
             * ((ior - 1.0) / (ior + 1.0)) ** 2)
    f0 = f0 * (1.0 - metal) + base * metal
    strength = f0 + (np.maximum(1.0 - rough[:, None], f0) - f0) \
        * (1.0 - facing) ** 5
    shine = (on.mirror(2.0 * facing * n - on.eye, rough)
             if values["brushed"] <= 0.0 else
             _brushed_mirror(on, n, rough, values["brushed"]))
    out = body * (1.0 - metal) * (1.0 - strength) + shine * strength
    if values["sheen"] > 0.0:
        # A cloth's fuzz catches the light at its rim.
        rim = (1.0 - facing) ** (5.0 - 3.5 * values["sheen_roughness"])
        fuzz = values["sheen"] * 0.75 * rim
        out = out * (1.0 - fuzz) + fuzz * (
            0.25 + 0.75 * on.diffuse(n)[:, None])

    # ---- its own light, and the varnish over everything
    if values["emission"] > 0.0:
        # Held back as it grows, so a bright lamp still shows its colour.
        power = values["emission"] / (1.0 + values["emission"])
        light = (base if values["own_light"] >= 0.5
                 else _to_linear(fin.kelvin_rgb(values["emission_k"])))
        out = out * (1.0 - power) + power * 1.1 * light
    if values["coat"] > 0.0:
        top = np.clip((smooth_n * on.eye).sum(1), 0.0, 1.0)[:, None]
        film = values["coat"] * (0.04 + 0.96 * (1.0 - top) ** 5)
        dull = np.full(many, values["coat_roughness"], dtype=on.n.dtype)
        out = (out * (1.0 - film)
               + on.mirror(2.0 * top * smooth_n - on.eye, dull) * film)

    if opacity is not None and values["transmission"] <= 0.0:
        alpha = alpha * float(opacity)
    # A soft shoulder, so a lamp or a highlight does not burn flat.
    out = np.where(out > 0.8,
                   0.8 + 0.2 * (1.0 - np.exp(-(out - 0.8) / 0.8)), out)
    mix = (on.cover * alpha)[:, None]
    scene = on.scene.copy()
    first = many if on.layer is None else on.layer
    for part in (slice(0, first), slice(first, None)):
        at = on.on[part]
        scene[at] = scene[at] * (1.0 - mix[part]) + out[part] * mix[part]
    return (_to_srgb(scene) * 255.0 + 0.5).astype(np.uint8).reshape(
        on.side, on.side, 3)


class MaterialPreview(QWidget):
    """One material on a shape; :meth:`show_values` redraws it."""

    SIDE = 210
    #: While a slider moves it is drawn this small, to follow it; in
    #: full once it rests this many milliseconds.
    QUICK = 112
    REST = 160
    #: How long the close look at an edge stays after the last change.
    CLOSE = 2000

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
        self._grain = fin.GRAIN
        self._shape = "ball"
        self._image = None
        self._quick = None
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.setInterval(self.REST)
        self._rest.timeout.connect(self.update)
        self._near = QTimer(self)
        self._near.setSingleShot(True)
        self._near.setInterval(self.CLOSE)
        self._near.timeout.connect(self.step_back)

    def show_maps(self, maps, picture, color=None) -> None:
        """Lay other ``maps``, over the picture at ``picture`` or, with
        none, the plain ``color``."""
        if color is not None:
            self._look["color"] = color
        self._look["maps"] = load_maps(maps)
        self._look["picture"] = load_picture(picture)
        self._image = self._quick = None
        self.update()

    def cut_out(self) -> bool:
        """Whether the picture has a shape cut out: it is drawn whole on a
        card, whatever the shape."""
        return _is_cut_out(self._look["picture"])

    def shape(self) -> str:
        return self._shape

    def set_shape(self, shape: str) -> None:
        """Show the material on ``shape``: "ball" or one of
        ``preview_shapes.SHAPES``."""
        shape = shape if shape in preview_shapes.SHAPES else "ball"
        if shape == self._shape and not self._near.isActive():
            return
        self._near.stop()
        self._shape = shape
        self._redraw()

    def look_close(self, held=lambda: False) -> None:
        """Show the corner of a cube for a moment, and while ``held`` says
        so, whatever the shape: an edge's rounding is millimetres, a pixel
        or two on the whole cube."""
        if self.cut_out() or self._shape == "corner":
            return
        self._held = held
        was = self._near.isActive()
        self._near.start()
        if not was:
            self._redraw()

    def step_back(self) -> None:
        """Back to the whole shape, once nothing is held."""
        if self._held():
            self._near.start()
        else:
            self._redraw()

    def drawn_shape(self) -> str:
        """The shape on view now: the chosen one, or the close look."""
        return "corner" if self._near.isActive() else self._shape

    def _redraw(self) -> None:
        self._image = self._quick = None
        if self.isVisible():
            self._rest.start()
        self.update()

    def sizeHint(self) -> QSize:                   # noqa: N802 — Qt override
        return QSize(self.SIDE, self.SIDE)

    def show_values(self, values: dict, ripples: bool = False,
                    grain: float = fin.GRAIN) -> None:
        if (values, ripples, grain) == (self._values, self._ripples,
                                        self._grain):
            return
        self._values, self._ripples = dict(values), ripples
        self._grain = grain
        self._redraw()

    def image(self) -> QImage:
        """The preview, at this screen's own pixels."""
        side = max(16, round(self.SIDE * self.devicePixelRatioF()))
        if self._image is None or self._image.width() != side:
            self._image = self._draw(side)
        return self._image

    def _draw(self, side: int) -> QImage:
        shape = self.drawn_shape()
        if shape == "ball" or self.cut_out():
            data = ball(side, self._values, ripples=self._ripples,
                        grain=self._grain, **self._look)
        else:
            data = shade(preview_shapes.surface(shape, side),
                         self._values, ripples=self._ripples,
                         grain=self._grain, **self._look)
        return QImage(data.tobytes(), side, side, side * 3,
                      QImage.Format_RGB888).copy()

    def _shown(self) -> QImage:
        """The one to paint now: the quick one while a slider moves."""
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
