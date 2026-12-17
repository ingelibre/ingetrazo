# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Circle and Polygon tools: a centre click, then a radius.

Both draw a regular N-gon on the work plane (a circle is just a many-sided one,
the classic way). First click sets the centre; moving sets the radius; a second
click (or typing the radius in the VCB) commits the loop + face. One vertex
points toward the cursor, so a hexagon's orientation follows the mouse.
"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D

from core.edits import build_add_edges
from core.history import (
    AddFaceCommand,
    RebuildPlanarFacesCommand,
    TagCurveCommand,
)


def flat_drawing(scene, new_points) -> bool:
    """Whether the whole drawing (existing mesh + the new loop) shares one
    plane — the gate for the classic planar arrangement, which forms
    every intersection face deterministically. 3D models keep the naive path."""
    from core.arrangement import coplanar_plane
    verts = [v.position for v in scene.mesh.vertices] + list(new_points)
    return coplanar_plane(verts) is not None


def busy_plane(scene, new_points):
    """``(origin, normal)`` of the plane the new loop lies on, when that plane
    already carries mesh content (edges or faces) — the gate for the scoped
    per-plane arrangement in 3D scenes. As soon as ANY solid exists, the
    whole-mesh flat gate goes dark; without this, a circle drawn over another
    circle on the ground stacks two full discs instead of splitting into three
    areas. ``None`` when the plane is virgin (naive path is enough)."""
    from core.arrangement import coplanar_plane
    plane = coplanar_plane(list(new_points))
    if plane is None:
        return None
    origin, normal = plane
    tol = 1e-4
    for e in scene.mesh.edges:
        if (abs(QVector3D.dotProduct(e.a - origin, normal)) < tol
                and abs(QVector3D.dotProduct(e.b - origin, normal)) < tol):
            return origin, normal
    return None
from core.i18n import tr
from core.axes import plane_axes  # drawing axes (#44)
from tools.base import (AxisMagnet, PlaneLock, Tool, ToolContext,
                        retype_open)


class _RadialTool(AxisMagnet, PlaneLock, Tool):
    """Shared centre+radius regular-polygon tool. Subclasses set ``sides``."""

    sides: int = 24
    #: The Polygon tool sets it: its edges are a polygon, not a circle.
    _polygon = False
    vcb_label = "Radius"
    #: Whether Ctrl toggles the guide-circle mode (only the Circle tool).
    _guide_capable = False

    def vcb_caption(self) -> str:
        """'Sides' before the centre, 'Radius' after — and right after
        a shape is drawn, while a typed number still resizes it (#414).

        Returns the English source label; the status bar translates it.
        """
        if self.start_point is not None or self._radius_retype_open():
            return "Radius"
        return "Sides"

    def __init__(self) -> None:
        self.start_point: QVector3D | None = None   # centre (also drives work plane)
        self.hover_point: QVector3D | None = None
        self.work_plane: tuple[QVector3D, QVector3D] | None = None
        self._viewport = None
        self._last = None      # (command, centre, first vertex, u, v)
        #: Ctrl toggles between a circle FACE and an analytic guide circle.
        self._guide_mode = False
        self._ctrl_toggled = False

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._reset()
        self._guide_mode = False   # a fresh pick-up starts as a circle face

    def on_deactivate(self, viewport) -> None:
        self._reset()
        self.hover_point = None

    # ---- Spatial input ------------------------------------------------------
    def on_click(self, ctx: ToolContext) -> None:
        self.note_plane(ctx.viewport)
        if self.start_point is None:
            self._last = None        # a new centre ends the retype window
            self.start_point = ctx.world
            if self.work_plane is None:
                self.work_plane = self.locked_work_plane(ctx.world)
            return
        if self._guide_capable and self._guide_mode:
            self._commit_guide(ctx.viewport, ctx.world)
            return
        pts = self._points(self.start_point, ctx.world)
        if pts:
            self._commit(ctx.viewport, pts)

    def on_hover(self, ctx: ToolContext) -> None:
        self.note_plane(ctx.viewport)
        self._viewport = ctx.viewport
        self.hover_point = ctx.world
        snap = ctx.snap
        if (snap is not None and snap.kind == "axis"
                and self.plane_lock is None and self.plane_ref is None):
            # The radius is magnetised onto an axis: let the viewport draw the
            # ring in the AXIS colour, not the plane's, so the lock is visible
            # (#962). An explicit plane lock/ref keeps its own colour.
            self.wireframe_color = None
        else:
            self.wireframe_color = self.lock_color()
        ctx.viewport.update()

    def on_segments_value(self, viewport, n: int) -> bool:
        """The classic "24s": the side count, typed at any moment -- and,
        right after a shape is drawn, that shape is rebuilt in place with
        the new count, one undo step, as the Arc does (#305)."""
        n = int(n)
        if n < 3:
            return False
        self.sides = n
        viewport.flash_status(tr("{n} sides", n=n))
        last = self._last
        stack = getattr(getattr(viewport, "history", None), "undo_stack", None)
        if (self.start_point is None and last is not None and stack
                and stack[-1] is last[0]):
            self._redraw_last(viewport, n, None)
        viewport.update()
        return True

    def _radius_retype_open(self) -> bool:
        """Whether a plain number typed now is the NEW RADIUS of the shape
        just drawn (#414): idle, and that shape still the last thing done.
        Outside that window an idle number is the side count, as before."""
        last = self._last
        return (self.start_point is None and last is not None
                and retype_open(self._viewport, last[0]))

    def _redraw_last(self, viewport, n: int, radius: float | None) -> None:
        """Undo the shape just drawn and draw it again in place — same
        centre, plane and vertex direction — with ``n`` sides and, if
        given, the new ``radius``. One undo step however many times."""
        _cmd, center, rim, u, v = self._last
        d = rim - center
        r = math.hypot(QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v))
        if radius is not None:
            r = radius
        a0 = math.atan2(QVector3D.dotProduct(d, v), QVector3D.dotProduct(d, u))
        pts = [center + (u * math.cos(a0 + 2.0 * math.pi * k / n)
                         + v * math.sin(a0 + 2.0 * math.pi * k / n)) * r
               for k in range(n)]
        viewport.history.undo()
        self._commit(viewport, pts, axes=(u, v), center=center)

    def value_is_unitless(self) -> bool:
        """Before the centre the typed number is a side COUNT (#176);
        after it, the radius, a length in the document's unit. Right after
        a shape is drawn it is that shape's new radius (#414), a length
        too; «24s» still sets the sides."""
        return self.start_point is None and not self._radius_retype_open()

    def on_value(self, viewport, value) -> bool:
        """Before the centre is placed, a typed number sets the **side count**
        (type sides + Enter); after it, the number is the **radius**.

        Right after a shape is drawn, the number is its new radius instead:
        the shape is redrawn in place (the hot retype of #414)."""
        if isinstance(value, tuple):
            return False
        if self._radius_retype_open():
            if value <= 0.0:
                return False
            self._redraw_last(viewport, self.sides, value)
            viewport.update()
            return True
        if self.start_point is None:
            n = int(round(value))
            if n >= 3:
                self.sides = n
                viewport.flash_status(tr("{n} sides", n=n))
                return True
            return False
        if self.hover_point is None or value <= 0.0:
            return False
        # Keep the cursor's direction, override only the radius.
        u, v = self._axes()
        d = self.hover_point - self.start_point
        ang = math.atan2(QVector3D.dotProduct(d, v), QVector3D.dotProduct(d, u))
        rim = self.start_point + (u * math.cos(ang) + v * math.sin(ang)) * value
        if self._guide_capable and self._guide_mode:
            self._commit_guide(viewport, rim)
            return True
        pts = self._points(self.start_point, rim)
        if pts:
            self._commit(viewport, pts)
        return True

    def on_cancel(self, viewport) -> None:
        self._reset()
        self._last = None            # Esc closes the retype window
        viewport.update()

    # ---- Preview ------------------------------------------------------------
    def rubber_band_lines(self):
        if self.hover_point is None:
            return []
        if self.start_point is None:
            return self._cursor_preview()
        if self._guide_capable and self._guide_mode:
            # In guide mode the temporary circle IS the guide: it is drawn
            # dashed by guide_preview_lines, never as a solid rubber band.
            return []
        pts = self._points(self.start_point, self.hover_point)
        return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))] \
            if pts else []

    def guide_preview_lines(self):
        """The dashed rim of the guide circle the next click leaves (the
        Circle tool with Ctrl held): the same analytic circle as the commit,
        shown dashed like a real guide while it is still being drawn."""
        if not (self._guide_capable and self._guide_mode):
            return []
        if self.start_point is None or self.hover_point is None:
            return []
        pts = self._points(self.start_point, self.hover_point)
        return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))] \
            if pts else []

    def value_label(self):
        if self.start_point is None or self.hover_point is None:
            return None
        # The radius DRAWN — the rim projected onto the plane — not the
        # straight distance to the cursor, which a snap off the plane
        # made longer than the circle («R 4.44» on a 2.41 m circle).
        u, v = self._axes()
        d = self.hover_point - self.start_point
        r = math.hypot(QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v))
        from core.units import fmt_len
        return ("R " + fmt_len(r) + "  (" + tr("{n} sides", n=self.sides) + ")",
                self.hover_point)

    # ---- Internals ----------------------------------------------------------
    def _cursor_preview(self):
        """The ring on the cursor before the centre is placed: the
        shape at a fixed screen size, lying on the plane it would take —
        so an arrow-key lock (drawn in the axis colour) or a face under
        the cursor is visible before committing (Rafael's review: «pulsas
        flechita y el círculo se te va orientando»)."""
        vp = self._viewport
        if vp is None:
            return []
        point, normal = self.preview_plane(vp, self.hover_point)
        u, v = plane_axes(normal)
        scale = self.plane_preview_scale(vp, self.hover_point, u, v)
        if scale is None:
            return []
        r = self.PREVIEW_PX * scale
        n = max(int(self.sides), 3)
        pts = [self.hover_point + u * (r * math.cos(2 * math.pi * i / n))
               + v * (r * math.sin(2 * math.pi * i / n)) for i in range(n)]
        return [(pts[i], pts[(i + 1) % n]) for i in range(n)]

    def _axes(self) -> tuple[QVector3D, QVector3D]:
        return plane_axes(self.drawing_plane()[1])

    def plane_points(self):
        """Centre and rim: a rim snapped off the plane turns the circle to
        the axis plane holding both (``PlaneLock.snapped_plane``)."""
        if self.start_point is None:
            return []
        return [self.start_point, self.hover_point]

    def _points(self, center: QVector3D, rim: QVector3D) -> list[QVector3D]:
        u, v = self._axes()
        d = rim - center
        du, dv = QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v)
        r = math.hypot(du, dv)
        if r < 1e-6:
            return []
        a0 = math.atan2(dv, du)  # one vertex toward the cursor
        out = []
        for k in range(self.sides):
            a = a0 + 2.0 * math.pi * k / self.sides
            out.append(center + (u * math.cos(a) + v * math.sin(a)) * r)
        return out

    def _commit(self, viewport, pts: list[QVector3D], axes=None,
                center=None) -> None:
        n = len(pts)
        if axes is None:
            axes = self._axes()
        if center is None:
            center = sum(pts, QVector3D()) / n
        segments = [(pts[i], pts[(i + 1) % n]) for i in range(n)]
        # The outline is drawn (a 24-segment circle reads round). What hides is
        # only a *swept* curve's vertical facets — done by Push/Pull, not here.
        if (plane := busy_plane(viewport.scene, pts)) is not None:
            # The drawing plane already carries content: run the SCOPED
            # arrangement on just that plane. The disc face goes in first so
            # the new regions count as covered; the rebuild then splits every
            # intersection (a circle crossing a square: the quarter inside,
            # the rest of the disc and of the square, each its own face) and
            # leaves the regions nobody covered empty. A flat drawing used to
            # take the full rebuild here, which filled every region — the
            # holes the user had cut came back (#1702).
            # The cycles the loop closes with what is there are found as a
            # drawn Line's are, so a polygon from this tool and the same
            # polygon drawn with Line give the same faces (#1702).
            from core.history import RebuildPlaneFacesCommand
            # Its own face only where it traces edges already there — a
            # circle redrawn on a hole caps it on purpose, and no cycle is
            # new for the planner to find. Elsewhere that face, laid over
            # the crossings, left a stray vertex on a crossed facet.
            mesh = viewport.scene.mesh
            traced = all(
                (va := mesh.vertex_at(a)) is not None
                and (vb := mesh.vertex_at(b)) is not None
                and mesh.find_edge(va, vb) is not None
                for a, b in segments)
            extra = ([AddFaceCommand(list(pts))] if traced else []) + [
                     TagCurveCommand(list(pts), closed=True,
                                    polygon=self._polygon),
                     RebuildPlaneFacesCommand(*plane)]
            detect = True
        else:
            extra = [AddFaceCommand(list(pts)),
                     TagCurveCommand(list(pts), closed=True,
                                    polygon=self._polygon)]
            detect = False
        cmd = build_add_edges(
            viewport.scene, segments, detect_faces=detect, extra=extra,
            # Its own sides and what they close with: past 32 corners no
            # loop was looked for, and the second circle round another had
            # no face (16-12).
            max_cycle=n + 32)
        viewport.history.execute(cmd)
        # What «Ns» or a new radius typed next needs to rebuild this shape
        # in place.
        self._last = (cmd, QVector3D(center), QVector3D(pts[0]), *axes)
        self._viewport = viewport
        self._reset()
        viewport.update()


    def on_key(self, viewport, key: int, modifiers) -> bool:
        if key == Qt.Key_Control and self._guide_capable:
            self._toggle_guide(viewport)
            self._ctrl_toggled = True
            return True
        return self.plane_lock_key(viewport, key)

    def on_key_release(self, viewport, key: int) -> bool:
        # Toggled on the PRESS so the mode changes at once; a Ctrl that was
        # part of a shortcut (Ctrl+Z…) takes it back on the release (#342).
        if key != Qt.Key_Control or not self._ctrl_toggled:
            return False
        self._ctrl_toggled = False
        tapped = getattr(viewport, "ctrl_tapped", None)
        if callable(tapped) and not tapped():
            self._toggle_guide(viewport, say=False)
        return True

    def status_clause(self) -> str:
        if not self._guide_capable:
            return ""
        # Short on purpose: the clause rides the same line as a long hint.
        return tr("Ctrl = guide")

    def _toggle_guide(self, viewport, say: bool = True) -> None:
        self._guide_mode = not self._guide_mode
        flash = getattr(viewport, "flash_status", None)
        if say and callable(flash):
            flash(tr("Guide circle") if self._guide_mode else tr("Circle"))
        hint = getattr(viewport, "refresh_status_hint", None)
        if callable(hint):
            hint()
        viewport.update()

    def _commit_guide(self, viewport, rim: QVector3D) -> None:
        """Create the analytic guide circle: centre + plane normal + radius."""
        from core.guide import GuideCircle
        from core.history import AddGuideCommand
        u, v = self._axes()
        d = rim - self.start_point
        r = math.hypot(QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v))
        if r < 1e-9:
            return
        guide = GuideCircle(QVector3D(self.start_point),
                            self.drawing_plane()[1], r)
        if not guide.is_finite():
            return
        viewport.history.execute(AddGuideCommand(guide))
        from core.units import fmt_len
        viewport.flash_status(
            tr("Guide circle, radius {r}").format(r=fmt_len(r)), 3000)
        self._reset()
        viewport.update()

    def _reset(self) -> None:
        self.start_point = None
        self.work_plane = None
        self.hover_plane = None
        self.wireframe_color = None
        self.clear_plane_lock()


class CircleTool(_RadialTool):
    name = "Circle"
    shortcut = "C"
    description = "Draw a circle from its centre and radius."
    axis_source = True
    axis_source_empty_only = True
    sides = 24
    _guide_capable = True


class PolygonTool(_RadialTool):
    #: Its edges select whole like a circle's, but its prism keeps hard
    #: sides (#1547).
    _polygon = True
    name = "Polygon"
    shortcut = None  # Polygon has no default; G = Make Component
    description = (
        "Draw a regular polygon from its centre and radius; type a "
        "number followed by «s» to change the sides.")
    sides = 6
