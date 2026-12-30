# SPDX-License-Identifier: GPL-3.0-or-later
"""The 360° panorama of the drawing's style (IngeTrazo: Styles ▸ Background ▸ Panorama), so that Render Studio can use the same picture.

The style keeps ``panorama`` (a file path; "" = none), ``panorama_rotation`` (degrees, -360..360) and ``panorama_exposure`` (EV, only
meaningful for an HDR). Render Studio's own 360° background takes the same three things, so «use the style's» is a copy of them.
"""
from __future__ import annotations

import math
from pathlib import Path


def to_render(style_deg: float) -> float:
    """The turn Render Studio's own 360° background needs to look as the style's does. The style turns the picture counter-clockwise
    from above with its middle at +Y when the turn is 0 (core/panorama_backdrop.py); here 0 leaves it as Blender does, the middle
    at +X, and a positive turn goes the other way: the render's turn is -(90 + the style's), as IngeTrazo's own Blender render
    (resources/blender/render_scene.py, turn_panorama) puts it."""
    return (-90.0 - float(style_deg)) % 360.0


def to_style(render_deg: float) -> float:
    """The style's turn (-180..180°) that shows the picture as Render Studio's turn does: the inverse of ``to_render``."""
    return (-90.0 - float(render_deg) + 180.0) % 360.0 - 180.0


def of(scene) -> dict | None:
    """``{"path", "rotation" (0..360°, Render Studio's own turn: see ``to_render``), "brightness" (stops)}`` of the style's panorama, or None when it has none, the file is lost
    or this IngeTrazo has no panorama in its styles."""
    style = getattr(scene, "display_style", None)
    path = str(getattr(style, "panorama", "") or "")
    if not path or not Path(path).is_file():
        return None

    def num(name, lo, hi):
        try:
            v = float(getattr(style, name, 0.0))
        except (TypeError, ValueError):
            return 0.0
        return min(hi, max(lo, v)) if math.isfinite(v) else 0.0

    return {"path": path, "rotation": to_render(num("panorama_rotation", -360.0, 360.0)),
            "brightness": num("panorama_exposure", -3.0, 3.0)}
