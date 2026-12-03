# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The room «Material for the render» previews a material in: what a ball, a
cube or a cloth reflects and is lit by.

A made-up living room, worked out once from a few boxes: a skylight and a tall
window with its bars, a pale ceiling, a grey-blue wall with a door, a table
the thing stands on. It is kept as a picture of everything around, and as
ever softer copies of it, one for each roughness. The matt light is the same
picture averaged over half of what is around, plus the skylight as the one
light that shows a relief. numpy only.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

F = np.float32


def smooth(lo, hi, x):
    t = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _way(*c):
    c = np.array(c, dtype=np.float64)
    return c / np.linalg.norm(c)


#: Where most of the light comes from: the skylight.
KEY = _way(-0.50, 0.62, 0.60)

#: How strong the skylight is on a matt surface that looks at it.
SKYLIGHT = np.array((1.02, 1.00, 0.97), F)

#: How high the table's far edge is in the picture.
TABLE = -0.42

_HIGH, _WIDE = 128, 256
#: How far each copy is blurred, in radians, by its roughness.
_ROUGH = (0.0, 0.08, 0.18, 0.32, 0.5, 0.75, 1.0)
_BLUR = (0.0, 0.035, 0.09, 0.19, 0.34, 0.58, 0.85)

#: The room: its low and high corners, in metres from the ball's middle.
_LOW, _TOP = np.array((-3.0, -0.5, -2.6)), np.array((3.0, 2.3, 4.6))


def _ways():
    """The way to each pixel of the picture around, y up and z to the eye."""
    down = (np.arange(_HIGH) + 0.5) / _HIGH * np.pi
    turn = (np.arange(_WIDE) + 0.5) / _WIDE * 2.0 * np.pi - np.pi
    down, turn = np.meshgrid(down, turn, indexing="ij")
    return np.stack([np.sin(down) * np.sin(turn), np.cos(down),
                     np.sin(down) * np.cos(turn)], -1)


def _seen(way):
    """The room along each ``way``, in linear light."""
    with np.errstate(divide="ignore"):
        reach = np.maximum(_LOW / way, _TOP / way)
    axis = reach.argmin(-1)
    p = way * reach.min(-1)[..., None]
    x, y, z = np.moveaxis(p, -1, 0)
    up = way[..., 1] > 0
    out = np.zeros(way.shape)

    def lay(where, color):
        out[where] = np.broadcast_to(np.asarray(color, float),
                                     out.shape)[where]

    def box(a, lo, hi, b, low, high):
        return (a > lo) & (a < hi) & (b > low) & (b < high)
    side, flat, deep = axis == 0, axis == 1, axis == 2
    lay(side, (0.46, 0.45, 0.435))
    lay(deep, (0.17, 0.21, 0.26))                        # the grey-blue wall
    lay(flat & up, (0.56, 0.545, 0.53))
    lay(flat & ~up, (0.36, 0.35, 0.335))                  # the table
    behind = deep & (z < 0)                              # what the eye sees
    lay(behind, (0.36, 0.37, 0.39))
    # A skirting, a door left open to the dark, a picture and a sofa.
    lay((side | deep) & (y < -0.38), (0.50, 0.48, 0.45))
    front = deep & (z > 0)
    lay(front & box(x, -0.9, 0.35, y, -0.5, 1.75), (0.55, 0.52, 0.48))
    lay(front & box(x, -0.78, 0.23, y, -0.5, 1.63), (0.025, 0.022, 0.02))
    lay(front & box(x, 0.9, 2.5, y, -0.5, 0.45), (0.07, 0.05, 0.04))
    lay(front & box(x, -2.5, -1.4, y, 0.5, 1.5), (0.50, 0.38, 0.22))
    # Corners have less light.
    near = np.sort(np.minimum(np.abs(p - _LOW), np.abs(p - _TOP)), -1)[..., 1]
    out *= (1.0 - 0.45 * np.exp(-near / 0.45))[..., None]
    # A lamp on the far wall, the window with its bars, and the skylight.
    out += (np.exp(-((x - 1.7) ** 2 + (y - 0.95) ** 2) / 0.05)
            * front)[..., None] * (3.0, 2.0, 1.0)
    window = side & (x > 0) & box(z, 0.7, 3.3, y, -0.05, 1.95)
    lay(side & (x > 0) & box(z, 0.58, 3.42, y, -0.17, 2.07),
        (0.75, 0.73, 0.70))
    bars = ((np.abs(z - 2.0) < 0.07) | (np.abs(y - 1.25) < 0.04)
            | (np.abs(z - 1.35) < 0.025) | (np.abs(z - 2.65) < 0.025))
    sky = np.stack([4.2 + 0.8 * y, 4.7 + 0.8 * y, 5.4 + 0.8 * y], -1)
    sky = np.where((y < 0.35)[..., None], (1.6, 1.9, 1.7), sky)
    out[window & ~bars] = sky[window & ~bars]
    lay(flat & up & box(x, -2.5, -1.0, z, 1.35, 2.95), (13.0, 12.8, 12.4))
    # The light the window throws on the table.
    pool = np.exp(-((x - 1.2) ** 2 + (z - 1.6) ** 2) / 1.2)
    return out + ((flat & ~up) * pool)[..., None] * (0.30, 0.29, 0.28)


def _softened(img, wide):
    """The picture around blurred ``wide`` radians: along each row as much
    as its ring is small, then down, over the poles."""
    if wide <= 0.0:
        return img
    down = (np.arange(_HIGH) + 0.5) / _HIGH * np.pi
    rows = np.minimum(wide / np.sin(down), 6.0)
    wave = np.arange(_WIDE // 2 + 1)
    out = np.fft.irfft(np.fft.rfft(img, axis=1) * np.exp(
        -0.5 * (wave[None] * rows[:, None]) ** 2)[..., None], _WIDE, axis=1)
    # Past a pole the picture goes on at the other side, upside down.
    ring = np.concatenate([out, np.roll(out[::-1], _WIDE // 2, axis=1)])
    wave = np.arange(_HIGH + 1)
    ring = np.fft.irfft(np.fft.rfft(ring, axis=0) * np.exp(
        -0.5 * (wave * wide) ** 2)[:, None, None], 2 * _HIGH, axis=0)
    return np.maximum(ring[:_HIGH], 0.0)


def _harmonics(n):
    """The nine smooth functions a matt surface tells light by."""
    x, y, z = n[:, 0], n[:, 1], n[:, 2]
    return np.stack([np.ones_like(x), x, y, z, x * y, y * z, x * z,
                     3.0 * z * z - 1.0, x * x - y * y], 1)


@lru_cache(maxsize=1)
def _room():
    """The copies of the room, with a column more to join its ends, and its
    matt light."""
    way = _ways()
    img = _seen(way)
    copies = np.stack([_softened(img, wide) for wide in _BLUR])
    copies = np.concatenate([copies, copies[:, :, :1]], 2).astype(F)
    part = np.sqrt(np.maximum(0.0, 1.0 - way[..., 1] ** 2)).ravel()
    part *= 4.0 * np.pi / part.sum()
    of = _harmonics(way.reshape(-1, 3))
    norm = np.array([1, 3, 3, 3, 15, 15, 15, 1.25, 3.75]) / (4.0 * np.pi)
    bend = np.array([1] + [2 / 3] * 3 + [1 / 4] * 5)
    # The skylight is worked out apart.
    calm = 0.82 * np.minimum(img.reshape(-1, 3), 3.0)
    matt = (of * part[:, None]).T @ calm * (norm * bend)[:, None]
    return copies, matt.astype(F)


def studio(way, rough):
    """The room along ``way`` (N×3), as a surface of roughness ``rough`` (N)
    blurs it: N×3."""
    copies, _matt = _room()
    rough = np.broadcast_to(np.asarray(rough, F), way.shape[:1])
    v = np.arccos(np.clip(way[:, 1], -1.0, 1.0)) / np.pi * _HIGH - 0.5
    u = ((np.arctan2(way[:, 0], way[:, 2]) + np.pi) / (2.0 * np.pi) * _WIDE
         - 0.5) % _WIDE
    v = np.clip(v, 0.0, _HIGH - 1.001)
    u0, v0 = u.astype(np.int64), v.astype(np.int64)
    u0 = np.minimum(u0, _WIDE - 1)
    fu, fv = (u - u0)[:, None].astype(F), (v - v0)[:, None].astype(F)
    deep = np.interp(rough, _ROUGH, np.arange(len(_ROUGH)))
    low = np.minimum(deep.astype(np.int64), len(_ROUGH) - 2)
    part = (deep - low)[:, None].astype(F)
    flat = copies.reshape(-1, 3)
    wide = _WIDE + 1

    def copy(k):
        at = (k * _HIGH + v0) * wide + u0
        return ((flat[at] * (1 - fu) + flat[at + 1] * fu) * (1 - fv)
                + (flat[at + wide] * (1 - fu) + flat[at + wide + 1] * fu)
                * fv)
    return copy(low) * (1 - part) + copy(low + 1) * part


def backdrop(x, y, rough=0.0, table=True):
    """The striped wall behind the thing and the table it stands on, at the
    places ``x``, ``y`` of the picture (-1 to 1, up); ``rough`` blurs them,
    as a frosted glass does."""
    soft = 0.012 + 0.45 * np.asarray(rough)
    wave = np.abs((x * 1.5 + 0.25) % 2.0 - 1.0) - 0.5
    part = smooth(-soft, soft, wave)[:, None]
    # Too blurred to tell them, they are one grey.
    part = 0.5 + (part - 0.5) * np.maximum(
        0.0, 1.0 - 1.1 * np.asarray(rough)).reshape(-1, 1)
    out = (np.array((0.155, 0.20, 0.27)) * (1.0 - part)
           + np.array((0.47, 0.465, 0.455)) * part)
    out = out * (0.92 + 0.12 * y - 0.06 * x)[:, None]
    if table:
        on = smooth(-soft, soft, TABLE - y)[:, None]
        top = np.array((0.40, 0.385, 0.365)) * (
            0.80 + 0.35 * np.clip(TABLE - y, 0.0, 0.6))[:, None]
        out = out * (1.0 - on) + top * on
    return out


def matt(n):
    """The light of the room on a matt surface with the normals ``n``, but
    for the skylight's: N×3."""
    return np.maximum(_harmonics(n).astype(F) @ _room()[1], 0.0)
