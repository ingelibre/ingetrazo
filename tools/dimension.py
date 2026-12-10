# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Dimension tool (D): place a linear or circular dimension.

For a point-to-point dimension:
1. first endpoint (snapped to geometry),
2. second endpoint (snapped),
3. move to slide the dimension line off the measured segment, click to place.

A segment of a tagged circular contour starts a diameter dimension.

While placing, the rubber band previews the extension + dimension lines and the
value label shows the live measurement. The committed dimension lives in
``Scene.dimensions`` and is drawn as a persistent overlay by the viewport.
"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QVector3D

from core.dimension import Dimension, _AXIS_VECTORS, _linear_frame
from core.snap import project_to_view_plane
from core.history import AddDimensionCommand
from tools.base import AxisMagnet, Tool, ToolContext
from core.units import fmt_len


class DimensionTool(AxisMagnet, Tool):
    name = "Dimension"
    shortcut = "D"
    description = (
        "Dimension two points, an edge, a circle or a circular arc.")

    def magnet_on(self) -> bool:
        # The second endpoint is a direction from the first (issue #50:
        # «they often stick to a planar face» — the magnet lifts the
        # point onto the axis instead). The placement click is not.
        return self.b is None

    def __init__(self) -> None:
        self.a: QVector3D | None = None
        self.b: QVector3D | None = None
        self.hover_point: QVector3D | None = None
        # Read by the viewport for the work plane / snap engine (mirrors ``a``).
        self.start_point: QVector3D | None = None
        self.work_plane: tuple[QVector3D, QVector3D] | None = None
        self._vp = None
        # Last placement the free cursor asked for, and the one a held Shift
        # froze: ``(unit offset direction, axis)``.
        self._free: tuple[QVector3D, str | None] | None = None
        self._hold: tuple[QVector3D, str | None] | None = None
        self._curve = self._hover_curve = self._circular_preview = None

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._reset()

    def on_deactivate(self, viewport) -> None:
        self._reset()
        self.hover_point = None

    # ---- Spatial input ------------------------------------------------------
    def _frontal(self, ctx: ToolContext, p: QVector3D) -> QVector3D:
        """In a standard axis-aligned view, pull *p* into the first point's
        view plane so the dimension reads the frontal span, not the 3-D
        diagonal. No-op before the first point, and in oblique views."""
        if self.a is None:
            return p
        cam = getattr(ctx.viewport, "camera", None)
        if cam is None:
            return p
        # ``sight``: an oblique view (#1257) faces a side square but
        # projects slanted — no elevation to flatten the dimension into.
        sight = getattr(cam, "sight", None)
        forward = sight() if sight is not None else cam.target - cam.eye()
        return project_to_view_plane(p, self.a, forward)

    def _locked_dir(self) -> QVector3D | None:
        """The direction a held arrow pins the placement to, as in Line."""
        axis = getattr(self._vp, "axis_lock", None)
        return QVector3D(_AXIS_VECTORS[axis]) if axis in _AXIS_VECTORS else None

    @staticmethod
    def _shift_held() -> bool:
        return bool(QGuiApplication.keyboardModifiers() & Qt.ShiftModifier)

    def owns_shift_lock(self) -> bool:
        """While placing, Shift freezes what the preview already shows
        (see ``_proposed``), not the a→cursor inference the viewport
        would lock."""
        return self.b is not None

    def _curve_at(self, ctx: ToolContext):
        if getattr(ctx.snap, "kind", None) == "endpoint":
            return None
        pick = getattr(ctx.viewport, "pick_visible_edge", None)
        edge = pick(ctx.screen.x(), ctx.screen.y()) if pick is not None else None
        if getattr(edge, "curve", None) is None:
            return None
        from core.curve_segments import read_curve
        return read_curve(ctx.viewport.scene.mesh, edge)

    def _circular_dimension(self, ctx: ToolContext) -> Dimension:
        shape = self._curve
        point = ctx.viewport._ray_hit_plane(
            (ctx.screen.x(), ctx.screen.y()), (shape.center, shape.normal))
        direction = shape.u
        if point is not None:
            delta = point - shape.center
            if delta.lengthSquared() > 1e-12:
                angle = math.atan2(QVector3D.dotProduct(delta, shape.v),
                                   QVector3D.dotProduct(delta, shape.u)) % math.tau
                if not shape.closed and angle > shape.sweep:
                    angle = shape.sweep if angle - shape.sweep < math.tau - angle else 0.0
                direction = shape.u * math.cos(angle) + shape.v * math.sin(angle)
        return Dimension(shape.center, shape.center + direction * shape.radius,
                         QVector3D(), kind="diameter")

    def curve_highlight_lines(self):
        shape = self._curve if self._curve is not None else self._hover_curve
        return [(edge.a, edge.b) for edge in shape.edges] if shape is not None else []

    def on_hover(self, ctx: ToolContext) -> None:
        self._vp = ctx.viewport
        self.hover_point = self._frontal(ctx, ctx.world)
        if self._curve is not None:
            self._circular_preview = self._circular_dimension(ctx)
            return
        self._hover_curve = self._curve_at(ctx) if self.a is None else None
        if self.b is not None and not self._shift_held():
            self._free = Dimension.placement_for_cursor(
                self.a, self.b, self.hover_point)

    def on_click(self, ctx: ToolContext) -> None:
        p = ctx.world
        self._vp = ctx.viewport
        if self._curve is not None:
            ctx.viewport.history.execute(AddDimensionCommand(self._circular_dimension(ctx)))
            self._reset()
            ctx.viewport.update()
            return
        if self.a is None:
            self._curve = self._curve_at(ctx)
            if self._curve is not None:
                self._circular_preview = self._circular_dimension(ctx)
                ctx.viewport.update()
                return
            # 17.10.26 BastelBaus: clicking on an edge directly creates
            #                      the dimension from both corners of the edge
            edge = getattr(ctx.snap, "edge", None)
            if (getattr(ctx.snap, "kind", None) == "on_edge"
                    and edge is not None
                    and edge.a is not None and edge.b is not None
                    and (edge.b - edge.a).length() >= 1e-6):
                self.a = QVector3D(edge.a)
                self.b = QVector3D(edge.b)
                self.start_point = self.a
                self._free = self._hold = None
                return
            self.a = QVector3D(p)
            self.start_point = self.a
            return
        if self.b is None:
            p = self._frontal(ctx, p)
            if (p - self.a).length() < 1e-6:
                return  # need two distinct endpoints
            self.b = QVector3D(p)
            self._free = self._hold = None
            # A Shift held through the endpoint click locked the a–b
            # direction itself; the placement step needs a fresh lock.
            if getattr(ctx.viewport, "_shift_lock", None):
                ctx.viewport._shift_lock = None
            return
        # Third click: place the dimension where the cursor asks — aligned,
        # or linear along an axis when pulled past the ends (issue #50).
        ctx.viewport.history.execute(AddDimensionCommand(self._proposed(p)))
        self._reset()
        ctx.viewport.update()

    def on_cancel(self, viewport) -> None:
        self._reset()
        viewport.update()

    # ---- Live preview -------------------------------------------------------
    def rubber_band_lines(self):
        if self._circular_preview is not None:
            return [self._circular_preview.line_points()]
        if self.hover_point is None:
            return []
        if self.a is not None and self.b is None:
            return [(self.a, self.hover_point)]          # measuring span
        if self.a is not None and self.b is not None:
            ap, bp = self._proposed(self.hover_point).line_points()
            return [(self.a, ap), (self.b, bp), (ap, bp)]  # extension + dim line
        return []

    def value_label(self):
        if self._circular_preview is not None:
            dim = self._circular_preview
            return dim.display_text(dim.label()), dim.midpoint()
        if self.hover_point is None or self.a is None:
            return None
        if self.b is None:
            mid = (self.a + self.hover_point) * 0.5
            return (fmt_len((self.hover_point - self.a).length()), mid)
        proposed = self._proposed(self.hover_point)
        return (fmt_len(proposed.value()), proposed.midpoint())

    def _proposed(self, cursor: QVector3D) -> Dimension:
        """The dimension the current cursor would place (preview and
        commit share it, so what you see is what you get)."""
        lock = self._locked_dir()
        if lock is not None:
            offset, axis = self._pull_along(lock, cursor)
            if offset is None:
                offset = Dimension.offset_for_cursor(self.a, self.b, cursor)
        elif self._shift_held():
            # Shift keeps the kind and direction the preview showed when it
            # went down; the cursor only slides the line along it.
            if self._hold is None:
                off, ax = self._free or Dimension.placement_for_cursor(
                    self.a, self.b, cursor)
                if off.length() > 1e-9:
                    self._hold = (off.normalized(), ax)
            if self._hold is not None:
                direction, axis = self._hold
                offset = direction * QVector3D.dotProduct(
                    cursor - self.a, direction)
            else:
                offset, axis = Dimension.placement_for_cursor(
                    self.a, self.b, cursor)
        else:
            self._hold = None
            offset, axis = Dimension.placement_for_cursor(self.a, self.b, cursor)
        return Dimension(QVector3D(self.a), QVector3D(self.b), offset, axis=axis)

    def _pull_along(self, lv: QVector3D, cursor: QVector3D):
        """``(offset, axis)`` for a dimension whose line is pulled ALONG the
        locked axis. If the segment lies in a plane with that axis, the
        extension lines run along it and the dimension measures the other
        axis (linear); otherwise (e.g. a flat segment pulled up in Z) it is
        the aligned dimension raised along the axis. ``(None, None)`` when
        the pull would be lost along the segment."""
        ab = self.b - self.a
        d = ab / ab.length()
        t = QVector3D.dotProduct(cursor - self.a, lv)
        lo = math.sin(math.radians(15.0))
        for name in "xyz":
            frame = _linear_frame(self.a, self.b, name)
            if frame is None:
                continue
            u, e = frame
            if abs(QVector3D.dotProduct(d, u)) < lo:
                continue
            if abs(QVector3D.dotProduct(e, lv)) > 0.999:
                return lv * t, name
        along = lv - d * QVector3D.dotProduct(lv, d)
        if along.length() < 0.25:
            return None, None
        return lv * t, None

    def _reset(self) -> None:
        self._curve = self._hover_curve = self._circular_preview = None
        self.a = None
        self.b = None
        self.start_point = None
        self.work_plane = None
        self._free = self._hold = None
