# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Scaling a dynamic component the way .skp dynamic components do.

* The ``ScaleTool`` attribute hides the Scale handles it names. It is the
  bit mask the .skp format keeps as the definition's «no scale» mask, in
  the order of the Component Attributes dialog: 1 X, 2 Y, 4 Z, 8 XZ
  (red/blue plane), 16 YZ (green/blue), 32 XY (red/green), 64 uniform (the
  corners). A value of 0 offers every handle.
* A dynamic component that has been scaled is redrawn at its new size
  (copies, parts that keep their size, formulas) instead of being
  stretched, in the same undo step as the scale.

Adapted from moominot's «dc_tools» (scale_guard), GPL-3.0-or-later.
"""
from __future__ import annotations

import logging

from . import KEY
from . import apply as _apply
from .document import SwapGroupCommand

_log = logging.getLogger(__name__)

AXIS_BITS = {(0,): 1, (1,): 2, (2,): 4, (0, 2): 8, (1, 2): 16, (0, 1): 32,
             (0, 1, 2): 64}


def scale_mask(group) -> int:
    """The component's ScaleTool value as an int (0: every handle)."""
    data = (getattr(group, "ext", None) or {}).get(KEY) or {}
    for src in ("instance_attributes", "definition_attributes"):
        v = (data.get(src) or {}).get("scaletool")
        if v not in (None, ""):
            try:
                return int(float(str(v).strip().lstrip("=")))
            except ValueError:
                return 0
    return 0


def handle_allowed(mask: int, axes) -> bool:
    """Whether the handle that scales ``axes`` (component axes 0, 1, 2) is
    available under ``mask``."""
    bit = AXIS_BITS.get(tuple(sorted(axes)))
    return not (bit and mask & bit)


def allowed_grips(selection, grips: list) -> list:
    """``grips`` of the Scale tool (each with ``.mask``: the axes it scales)
    without the ones a dynamic component hides. Only when ONE component is
    selected: its box then stands on its own axes."""
    sel = list(selection or ())
    if len(sel) != 1 or not hasattr(sel[0], "children") \
            or not hasattr(sel[0], "ext"):
        return grips
    mask = scale_mask(sel[0])
    if not mask:
        return grips
    return [g for g in grips if handle_allowed(mask, g.mask)]


class _RedrawAfterScale(SwapGroupCommand):
    """The redraw that follows a scale, run inside the same compound. A
    redraw that fails leaves the component just scaled and says so in the
    log, instead of refusing the whole scale."""

    def do(self, scene) -> None:
        try:
            super().do(scene)
        except Exception:  # noqa: BLE001
            _log.exception("redraw after scaling failed")
            self.new = None

    def undo(self, scene) -> None:
        if self.new is not None:
            super().undo(scene)


def redraw_command(scene, group):
    """The command that redraws ``group`` at the size its matrix now gives
    it, or None when it is not a dynamic component to redraw: not dynamic,
    without parts (nothing to lay out), without a matrix, or a part of an
    open dynamic component (that one is redrawn as a whole)."""
    if getattr(group, "xform", None) is None or not group.children:
        return None
    if not _apply.is_dynamic_root(group):
        return None
    ctx = getattr(scene, "edit_group", None)
    if ctx is not None and _apply.is_dynamic_root(ctx):
        return None
    return _RedrawAfterScale(
        group, lambda sc: _apply.redraw_group(group, {}, sc)[0])
