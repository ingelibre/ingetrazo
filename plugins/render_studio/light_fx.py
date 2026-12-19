# SPDX-License-Identifier: GPL-3.0-or-later
"""Retouch the light of a finished picture: more or less of its direct light (so its shadows), of its bounced light and of its
reflections, without rendering again.

The render kept, for each pixel, the *shares* of its brightness that come from direct diffuse light, bounced diffuse light and
reflections (``light``: H×W×3, see ``studio_scene._render_light``; what is left up to 1 is emission and sky). Each is multiplied by its
gain, in linear light: ``picture × (1 + Σ (gain − 1) × share)``, so with every gain at 1 the picture is exactly the one rendered,
whatever compositing it went through.
"""
from __future__ import annotations

import numpy as np

from . import post

#: key, label, minimum, maximum, how the value reads, what it does. (EEVEE keeps no bounced light apart: its «Bounced» is hidden.)
CONTROLS = (
    ("direct", "Direct light", 0.0, 2.0, "×{:.2f}", "The light that comes straight from the sun and the lamps: less of it softens the shadows, more deepens them"),
    ("bounced", "Bounced light", 0.0, 2.0, "×{:.2f}", "The light that comes off other surfaces (only in renders made with Cycles)"),
    ("reflections", "Reflections", 0.0, 2.0, "×{:.2f}", "How strong the reflections are: 0 takes them away"),
)
NEUTRAL = {"direct": 1.0, "bounced": 1.0, "reflections": 1.0}
_CHANNEL = {"direct": 0, "bounced": 1, "reflections": 2}


def is_neutral(values: dict) -> bool:
    return all(abs(float(values.get(k, v)) - v) < 0.005 for k, v in NEUTRAL.items())


def has(light: np.ndarray, key: str) -> bool:
    """Whether the render has any of the light ``key`` to retouch."""
    return bool(light is not None and float(light[..., _CHANNEL[key]].max()) > 0.02)


def _upsample(a: np.ndarray, h: int, w: int) -> np.ndarray:
    """``a`` (h0×w0, floats) resized to h×w by linear interpolation (the shares are smooth: they were rendered at half size)."""
    h0, w0 = a.shape
    if (h0, w0) == (h, w):
        return a
    ys = (np.arange(h) + 0.5) * h0 / h - 0.5
    xs = (np.arange(w) + 0.5) * w0 / w - 0.5
    y0 = np.clip(np.floor(ys).astype(int), 0, h0 - 1)
    x0 = np.clip(np.floor(xs).astype(int), 0, w0 - 1)
    y1, x1 = np.minimum(y0 + 1, h0 - 1), np.minimum(x0 + 1, w0 - 1)
    fy = np.clip(ys - y0, 0.0, 1.0)[:, None].astype(np.float32)
    fx = np.clip(xs - x0, 0.0, 1.0)[None, :].astype(np.float32)
    top = a[y0][:, x0] * (1 - fx) + a[y0][:, x1] * fx
    bot = a[y1][:, x0] * (1 - fx) + a[y1][:, x1] * fx
    return top * (1 - fy) + bot * fy


def apply(rgb: np.ndarray, light: np.ndarray, values: dict) -> np.ndarray:
    """``rgb`` (H×W×3 uint8) with the light retouched by ``values`` (gains); the picture itself when they are all neutral."""
    if light is None or is_neutral(values):
        return rgb
    h, w = rgb.shape[:2]
    factor = np.ones((h, w), np.float32)
    for key, ch in _CHANNEL.items():
        gain = float(values.get(key, 1.0))
        if abs(gain - 1.0) < 1e-6 or not has(light, key):
            continue
        share = _upsample(light[..., ch].astype(np.float32) / 255.0, h, w)
        factor += (gain - 1.0) * share
    np.maximum(factor, 0.0, out=factor)
    lin = post._to_linear(rgb.astype(np.float32) / 255.0) * factor[..., None]
    return (post._to_srgb(lin) * 255.0 + 0.5).astype(np.uint8)
