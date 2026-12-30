# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Angular dimension tool (Shift+D): the angle between two edges, left in
the model as a dimension — the Protractor measures an angle but leaves
only a guide or a passing reading behind.

Two ways in, chosen by the first click:

- **On an edge**: click the first edge, then the second; the vertex is
  where their lines meet (extended when the edges do not touch). Move to
  pick which of the four angles and how far out the arc goes, click to
  place it.
- **On a point** (a corner, or empty space): that point is the vertex;
  click a point on each arm, then place the arc the same way.

The dimension holds the vertices it was drawn on (core.dimension), so it
follows the model when it is moved, stretched or scaled.
"""
from __future__ import annotations

from PySide6.QtGui import QVector3D

from core.dimension import AngleDimension
from core.history import AddDimensionCommand
from tools.base import Tool, ToolContext

#: Snap kinds that name a POINT the drafter aimed at: a click on one of
#: them is the vertex, not the edge it lies on.
_POINT_SNAPS = frozenset({"endpoint", "intersection", "center", "origin",
                          "guide_point", "intersection_face"})

#: Snap kinds that only follow the cursor: in the placement step the
#: cursor is taken onto the arms' plane instead.
_FREE_SNAPS = frozenset({"none", "on_face"})


class AngleDimensionTool(Tool):
    name = "Angular Dimension"
    shortcut = "Shift+D"
    description = "Dimension the angle between two edges."

    def __init__(self) -> None:
        #: The first edge (or the vertex → first arm point), ``(p, q)``.
        self.edge1: tuple[QVector3D, QVector3D] | None = None
        self.edge2: tuple[QVector3D, QVector3D] | None = None
        #: Point mode: the vertex clicked first.
        self.vertex: QVector3D | None = None
        self.hover_point: QVector3D | None = None
        #: The edge under the cursor while one is being picked (preview).
        self.hover_edge: tuple[QVector3D, QVector3D] | None = None
        # Read by the viewport (status hint phase, inference anchor).
        self.start_point: QVector3D | None = None
        self.work_plane: tuple[QVector3D, QVector3D] | None = None
        self._vp = None

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._reset()

    def on_deactivate(self, viewport) -> None:
        self._reset()
        self.hover_point = None
        self.hover_edge = None

    def on_cancel(self, viewport) -> None:
        self._reset()
        viewport.update()

    # ---- Picking ------------------------------------------------------------
    @staticmethod
    def _edge_under(ctx: ToolContext):
        """The edge under the cursor, in world coordinates, or ``None``
        when the click names a point (a corner…) or nothing."""
        kind = getattr(ctx.snap, "kind", None) or "none"
        if kind in _POINT_SNAPS:
            return None
        edge = getattr(ctx.snap, "edge", None) if kind == "on_edge" else None
        if edge is None:
            edge = getattr(ctx.viewport, "_hover_edge", None)
        if edge is None or getattr(edge, "guide", False):
            return None
        a, b = QVector3D(edge.a), QVector3D(edge.b)
        if (b - a).length() < 1e-6:
            return None
        return a, b

    def _placing(self) -> bool:
        return self.edge1 is not None and self.edge2 is not None

    def _plane(self):
        """``(point, normal)`` of the arms' plane, once both are known."""
        if not self._placing():
            return None
        (a, b), (c, d) = self.edge1, self.edge2
        n = QVector3D.crossProduct(b - a, d - c)
        if n.length() < 1e-12:
            return None
        return QVector3D(a), n.normalized()

    def _cursor(self, ctx: ToolContext) -> QVector3D:
        """Where the cursor is for the placement step: the point it snaps
        to, or — over nothing in particular — where its ray meets the
        arms' plane, so the arc follows the hand in any view."""
        p = QVector3D(ctx.world)
        plane = self._plane()
        kind = getattr(ctx.snap, "kind", None) or "none"
        if plane is None or kind not in _FREE_SNAPS:
            return p
        hit = getattr(ctx.viewport, "_ray_hit_plane", None)
        if hit is None:
            return p
        try:
            q = hit((ctx.screen.x(), ctx.screen.y()), plane)
        except Exception:                      # noqa: BLE001 — a stub viewport
            q = None
        return QVector3D(q) if q is not None else p

    # ---- Spatial input ------------------------------------------------------
    def on_hover(self, ctx: ToolContext) -> None:
        self._vp = ctx.viewport
        if self._placing():
            self.hover_point = self._cursor(ctx)
            self.hover_edge = None
        else:
            self.hover_point = QVector3D(ctx.world)
            self.hover_edge = (self._edge_under(ctx)
                               if self.vertex is None else None)

    def on_click(self, ctx: ToolContext) -> None:
        self._vp = ctx.viewport
        p = QVector3D(ctx.world)
        if self._placing():
            dim = self._proposed(self._cursor(ctx))
            if dim is not None and dim.frame() is not None:
                ctx.viewport.history.execute(AddDimensionCommand(dim))
            self._reset()
            ctx.viewport.update()
            return
        if self.vertex is not None:            # point mode: the two arms
            if (p - self.vertex).length() < 1e-6:
                return
            if self.edge1 is None:
                self.edge1 = (QVector3D(self.vertex), p)
                return
            arm = (QVector3D(self.vertex), p)
            if not AngleDimension.lines_angle_ok(*self.edge1, *arm):
                self._say(ctx.viewport,
                          "The two arms are in line: there is no angle.")
                return
            self.edge2 = arm
            self._enter_placement()
            return
        edge = self._edge_under(ctx)
        if self.edge1 is None:
            if edge is None:
                self.vertex = p                # a point: it is the vertex
            else:
                self.edge1 = edge
            self.start_point = QVector3D(p)
            return
        if edge is None:
            self._say(ctx.viewport, "Click a second edge.")
            return
        if not AngleDimension.lines_angle_ok(*self.edge1, *edge):
            self._say(ctx.viewport,
                      "The edges are parallel: there is no angle.")
            return
        self.edge2 = edge
        self._enter_placement()

    def _enter_placement(self) -> None:
        plane = self._plane()
        self.work_plane = plane
        self.hover_edge = None

    @staticmethod
    def _say(viewport, text: str) -> None:
        from core.i18n import tr
        flash = getattr(viewport, "flash_status", None)
        if flash is not None:
            flash(tr(text))

    # ---- Preview ------------------------------------------------------------
    def _proposed(self, cursor: QVector3D) -> AngleDimension | None:
        """The dimension the cursor would place — the preview and the
        click share it, so what you see is what you get."""
        if not self._placing():
            return None
        (a, b), (c, d) = self.edge1, self.edge2
        dim = AngleDimension(a, b, c, d, QVector3D(0, 0, 0))
        f = dim.frame()
        if f is None:
            return None
        dim.offset = cursor - f[0]
        return dim

    def rubber_band_lines(self):
        lines = []
        if self.edge1 is not None:
            lines.append(self.edge1)
        if self.edge2 is not None:
            lines.append(self.edge2)
        if self.hover_edge is not None:
            lines.append(self.hover_edge)
        if self.hover_point is None:
            return lines
        if self.vertex is not None and not self._placing():
            lines.append((self.vertex, self.hover_point))
        dim = self._proposed(self.hover_point)
        if dim is not None:
            lines.extend(dim.segments())
        return lines

    def value_label(self):
        if self.hover_point is None:
            return None
        dim = self._proposed(self.hover_point)
        if dim is None or dim.frame() is None:
            return None
        return (dim.label(), dim.label_point())

    # ---- Internals ----------------------------------------------------------
    def _reset(self) -> None:
        self.edge1 = None
        self.edge2 = None
        self.vertex = None
        self.start_point = None
        self.work_plane = None
