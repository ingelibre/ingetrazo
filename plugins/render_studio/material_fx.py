# SPDX-License-Identifier: GPL-3.0-or-later
"""Retouches of one material of a finished picture, without rendering again: hue, saturation, exposure and warmth of everything that shows
that material (the render kept which material each pixel shows: ``ids``, see ``studio_scene._render_ids``).

Pure NumPy on 8-bit RGB, like :mod:`render_studio.post`, whose exposure, saturation and warmth it reuses. Only the rows and columns the
material occupies are worked on, so a retouch of a small material is quick on a big picture.
"""
from __future__ import annotations

import numpy as np

from . import post

#: key, label, minimum, maximum, how the value reads, what it does.
CONTROLS = (
    ("hue", "Hue", -180.0, 180.0, "{:+.0f}°", "Turns the material's colours round the colour wheel"),
    ("saturation", "Saturation", 0.0, 2.0, "×{:.2f}", "How vivid the material is (0 = grey)"),
    ("exposure", "Exposure (EV)", -2.0, 2.0, "{:+.1f} EV", "Brighter or darker material, in stops"),
    ("warmth", "Warmth", -1.0, 1.0, "{:+.2f}", "Cooler ← → warmer"),
)
NEUTRAL = {"hue": 0.0, "saturation": 1.0, "exposure": 0.0, "warmth": 0.0}


def is_neutral(values: dict) -> bool:
    return all(abs(float(values.get(k, v)) - v) < 1e-6 for k, v in NEUTRAL.items())


def _hue(rgb_f: np.ndarray, degrees: float) -> np.ndarray:
    """Turn the colours of ``rgb_f`` (floats 0..1) by ``degrees`` round the wheel, keeping their lightness (a rotation in YIQ)."""
    a = np.radians(degrees)
    c, s = np.cos(a), np.sin(a)
    to = np.array([[0.299, 0.587, 0.114], [0.596, -0.274, -0.322], [0.211, -0.523, 0.312]], np.float32)
    back = np.linalg.inv(to).astype(np.float32)
    yiq = rgb_f @ to.T
    i, q = yiq[..., 1].copy(), yiq[..., 2].copy()
    yiq[..., 1], yiq[..., 2] = i * c - q * s, i * s + q * c
    return np.clip(yiq @ back.T, 0.0, 1.0)


def retouch_region(rgb: np.ndarray, values: dict) -> np.ndarray:
    """``rgb`` (H×W×3 uint8) with the hue, saturation, exposure and warmth of ``values`` applied to all of it."""
    out = post.adjust(rgb, {"exposure": values.get("exposure", 0.0), "contrast": 1.0,
                            "saturation": values.get("saturation", 1.0), "warmth": values.get("warmth", 0.0), "vignette": 0.0})
    hue = float(values.get("hue", 0.0))
    if abs(hue) > 1e-6:
        out = (_hue(out.astype(np.float32) / 255.0, hue) * 255.0 + 0.5).astype(np.uint8)
    return out


def _soft(mask: np.ndarray) -> np.ndarray:
    """The mask with a one-pixel soft edge (the render's ids have none: the retouched material blends into its neighbours)."""
    m = mask.astype(np.float32)
    p = np.pad(m, 1, mode="edge")
    return (p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:] + p[1:-1, :-2] + 2 * p[1:-1, 1:-1] + p[1:-1, 2:] + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]) / 10.0


def apply(rgb: np.ndarray, ids: np.ndarray, adjustments: dict) -> np.ndarray:
    """``rgb`` with each material of ``adjustments`` (``{id: values}``) retouched where ``ids`` says it shows. Neutral ones are skipped;
    with nothing to do the picture itself comes back."""
    todo = {k: v for k, v in adjustments.items() if not is_neutral(v)}
    if not todo or ids.shape != rgb.shape[:2]:
        return rgb
    out = rgb.copy()
    for number, values in todo.items():
        mask = ids == number
        rows, cols = np.where(mask.any(1))[0], np.where(mask.any(0))[0]
        if rows.size == 0:
            continue
        y0, y1 = max(0, rows[0] - 1), min(rgb.shape[0], rows[-1] + 2)
        x0, x1 = max(0, cols[0] - 1), min(rgb.shape[1], cols[-1] + 2)
        region = out[y0:y1, x0:x1]
        w = _soft(mask[y0:y1, x0:x1])[..., None]
        out[y0:y1, x0:x1] = (retouch_region(region, values).astype(np.float32) * w + region.astype(np.float32) * (1.0 - w) + 0.5).astype(np.uint8)
    return out


def id_at(ids: np.ndarray, x: float, y: float) -> int:
    """The material number under pixel ``(x, y)`` (0 = none: the sky)."""
    h, w = ids.shape
    return int(ids[int(min(max(y, 0), h - 1)), int(min(max(x, 0), w - 1))])
