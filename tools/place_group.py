# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Place-component tool: a freshly built Group follows the cursor and a click
drops it — the classic component-placement feel.

The group is anchored at the CENTRE OF ITS BASE (bbox bottom), so by default
it *tries* to sit on the ground plane: hovering empty ground lands the base
at z=0 (the viewport's work plane), hovering a slab lands it on the slab —
guidance, not a constraint (any snap target wins). Esc discards the pending
component without inserting anything.
"""
from __future__ import annotations

from PySide6.QtGui import QVector3D

from core.history import InsertGroupCommand
from tools.base import Tool, ToolContext

#: Preview segments are plenty for the bundled starters; a hard cap keeps a
#: huge future component from turning the hover into a slideshow.
_MAX_PREVIEW_EDGES = 2000


class PlaceGroupTool(Tool):
    name = "Place component"
    uses_snap = True
    wireframe_color = (0.13, 0.17, 0.23, 1.0)
    wireframe_depth_tested = False      # the pending component floats on top

    def __init__(self, group, align_to_face: bool = False,
                 anchor: QVector3D | None = None) -> None:
        self._group = group
        # A component INSTANCE (a matrix, children or both — an imported
        # document arrives as one) is placed by composing its matrix; its
        # prototype mesh, shared with every copy, never moves. A classic
        # group is placed by moving its vertices, as always.
        self._instance = getattr(group, "xform", None) is not None
        # What the cursor holds: the centre of the base by default (a
        # starter settles on the ground), or a point the caller names — an
        # imported document hangs from its own origin, like the usual
        # component axes, so the footings its author drew below grade stay
        # below grade instead of being lifted onto the ground.
        self._anchor = (QVector3D(anchor) if anchor is not None
                        else (self._back_center(group) if align_to_face
                              else self._base_center(group)))
        self._offset = QVector3D(0.0, 0.0, 0.0)
        # 3D-text glue: when enabled, hovering a FACE re-orients
        # the group so its front (-Y) points along the face normal — a sign
        # on a wall, text lying on a slab. No face → upright on the ground.
        self._align = align_to_face
        self._face_normal: QVector3D | None = None
        # A component that cuts an opening (core/openings.py) glues by its
        # cut plane instead: the plane's normal comes out of the face, its
        # up stays up, and its origin follows the cursor, so the side that
        # cuts lies on the wall. The base plane is the component's own axes
        # (blue out of the face); a window that cuts from another side —
        # its green axis, say — stands on the wall too instead of lying
        # across it (Marco, 13-12).
        from core.openings import cut_frame, wants_opening
        self._glue = wants_opening(group)
        if self._glue:
            self._align = True
            from PySide6.QtGui import QMatrix4x4
            self._frame = QMatrix4x4(cut_frame(group))
            self._anchor = self._frame.map(QVector3D(0.0, 0.0, 0.0))
        # Local preview segments, relative to the anchor (computed once).
        # A container's own mesh is usually empty and its children can be
        # anything: a SMALL placement tree (a 3D text, one group per
        # letter) previews its real outlines; a big one (an imported
        # document) gets the box of the whole placement, the honest
        # preview that costs nothing.
        if getattr(group, "children", None):
            self._segments = self._placement_segments(group)
        else:
            self._segments = [
                (QVector3D(e.a) - self._anchor, QVector3D(e.b) - self._anchor)
                for e in group.mesh.edges[:_MAX_PREVIEW_EDGES]]
        if not self._segments:
            self._segments = self._bbox_segments(group)

    def _placement_segments(self, group) -> list:
        """Edges of the group and its nested placements in world space,
        relative to the anchor — empty when the tree holds more edges than
        the preview cap, so the caller falls back to the box."""
        from core.group import iter_placements
        placements = list(iter_placements(group))
        if sum(len(g.mesh.edges) for g, _m in placements) > _MAX_PREVIEW_EDGES:
            return []
        out = []
        for g, m in placements:
            for e in g.mesh.edges:
                a, b = QVector3D(e.a), QVector3D(e.b)
                if m is not None:
                    a, b = m.map(a), m.map(b)
                out.append((a - self._anchor, b - self._anchor))
        return out

    @staticmethod
    def _world_points(group):
        """Every vertex of the group AND its nested placements, in world
        space — what a container's extent is made of."""
        from core.group import placement_points
        return placement_points(group)

    def _bbox_segments(self, group):
        """Wireframe box fallback: meshes without edges (billboards) and
        containers (their geometry lives in the children)."""
        pts = self._world_points(group)
        if not len(pts):
            return []
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        a = QVector3D(float(lo[0]), float(lo[1]), float(lo[2])) - self._anchor
        b = QVector3D(float(hi[0]), float(hi[1]), float(hi[2])) - self._anchor
        c = [QVector3D(x, y, z)
             for z in (a.z(), b.z()) for y in (a.y(), b.y())
             for x in (a.x(), b.x())]
        idx = [(0, 1), (1, 3), (3, 2), (2, 0), (4, 5), (5, 7), (7, 6),
               (6, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
        return [(c[i], c[j]) for i, j in idx]

    @classmethod
    def _base_center(cls, group) -> QVector3D:
        pts = cls._world_points(group)
        if not len(pts):
            return QVector3D(0.0, 0.0, 0.0)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        return QVector3D(float(lo[0] + hi[0]) / 2.0,
                         float(lo[1] + hi[1]) / 2.0,
                         float(lo[2]))

    @classmethod
    def _back_center(cls, group) -> QVector3D:
        """The back-bottom-centre a sign hangs from: centred across the width,
        on the BACK face (max +Y) and the base (min Z) — the one point that
        stays put when the thickness is re-edited, so the sign is planted and
        glued by the same face."""
        pts = cls._world_points(group)
        if not len(pts):
            return QVector3D(0.0, 0.0, 0.0)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        return QVector3D(float(lo[0] + hi[0]) / 2.0,
                         float(hi[1]),
                         float(lo[2]))

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        pass

    def on_deactivate(self, viewport) -> None:
        self._group = None

    # ---- Face alignment (3D text) --------------------------------------------
    @staticmethod
    def _face_frame(normal: QVector3D):
        """Orthonormal frame turning the group's local axes onto a face:
        local -Y (its front) → the face normal, keeping the text's up
        world-up on walls and world-north when lying on a horizontal face.
        Returns ``(right, y_axis, up)`` = images of local +X, +Y, +Z."""
        n = QVector3D(normal).normalized()
        hint = (QVector3D(0.0, 1.0, 0.0) if abs(n.z()) > 0.99
                else QVector3D(0.0, 0.0, 1.0))
        right = QVector3D.crossProduct(hint, n)
        if right.length() < 1e-9:
            right = QVector3D(1.0, 0.0, 0.0)
        right = right.normalized()
        up = QVector3D.crossProduct(n, right).normalized()
        return right, -n, up

    def _rotate(self, p: QVector3D) -> QVector3D:
        if self._glue:
            return QVector3D(p)
        if self._face_normal is None:
            return QVector3D(p)
        right, y_axis, up = self._face_frame(self._face_normal)
        return right * p.x() + y_axis * p.y() + up * p.z()

    def _glue_matrix(self, world: QVector3D):
        """For a component that cuts an opening: the move that puts its
        origin at ``world`` with its blue axis along the hovered face's
        normal and its green axis up the face (north on a level face). Its
        own scale is kept. No face hovered: only the shift."""
        from PySide6.QtGui import QMatrix4x4
        f = self._frame
        o = f.map(QVector3D(0.0, 0.0, 0.0))
        m = QMatrix4x4()
        if self._face_normal is None:
            m.translate(world - o)
            return m
        z = QVector3D(self._face_normal).normalized()
        up = QVector3D(0.0, 0.0, 1.0)
        y = up - z * QVector3D.dotProduct(up, z)
        if y.length() < 1e-6:
            y = QVector3D(0.0, 1.0, 0.0)
        y = y.normalized()
        x = QVector3D.crossProduct(y, z).normalized()
        sx = f.mapVector(QVector3D(1, 0, 0)).length() or 1.0
        sy = f.mapVector(QVector3D(0, 1, 0)).length() or 1.0
        sz = f.mapVector(QVector3D(0, 0, 1)).length() or 1.0
        target = QMatrix4x4(x.x() * sx, y.x() * sy, z.x() * sz, world.x(),
                            x.y() * sx, y.y() * sy, z.y() * sz, world.y(),
                            x.z() * sx, y.z() * sy, z.z() * sz, world.z(),
                            0.0, 0.0, 0.0, 1.0)
        inv, ok = f.inverted()
        if not ok:
            m.translate(world - o)
            return m
        return target * inv

    def _pose_matrix(self, shift: QVector3D):
        """The move just applied, as one matrix: the alignment turn followed
        by ``shift`` — what :func:`core.group._remap_uvws` needs."""
        from PySide6.QtGui import QMatrix4x4
        if self._glue:
            return self._glue_matrix(shift + self._rotate(self._anchor))
        m = QMatrix4x4()
        m.translate(shift)
        if self._face_normal is not None:
            r, y, u = self._face_frame(self._face_normal)
            m = m * QMatrix4x4(r.x(), y.x(), u.x(), 0.0,
                               r.y(), y.y(), u.y(), 0.0,
                               r.z(), y.z(), u.z(), 0.0,
                               0.0, 0.0, 0.0, 1.0)
        return m

    def _update_alignment(self, ctx: ToolContext) -> None:
        if not self._align:
            return
        try:
            hit = ctx.viewport.pick_face_any(ctx.screen.x(), ctx.screen.y())
        except Exception:
            hit = None
        face = hit[0] if isinstance(hit, tuple) else hit
        self._face_normal = face.normal() if face is not None else None
        owner = hit[1] if isinstance(hit, tuple) and len(hit) > 1 else None
        xform = getattr(owner, "xform", None)
        if self._glue and self._face_normal is not None and xform is not None:
            # A wall that is a placed group keeps its faces in its own
            # coordinates: its normal, in the world's.
            n = xform.mapVector(self._face_normal)
            if n.length() > 1e-9:
                self._face_normal = n.normalized()
        if self._glue and self._face_normal is not None:
            # The side the user sees is the one the component goes on,
            # whichever way the face was drawn.
            try:
                eye = ctx.viewport.camera.eye()
            except Exception:
                eye = None
            if eye is not None and QVector3D.dotProduct(
                    self._face_normal, eye - ctx.world) < 0:
                self._face_normal = -self._face_normal

    # ---- Spatial input ------------------------------------------------------
    def on_hover(self, ctx: ToolContext) -> None:
        if self._group is None:
            return
        self._update_alignment(ctx)
        self._offset = ctx.world - self._rotate(self._anchor)
        ctx.viewport.update()

    def on_click(self, ctx: ToolContext) -> None:
        if self._group is None:
            return
        self._update_alignment(ctx)
        self.place_at(ctx.viewport, ctx.world)

    def place_at(self, viewport, world: QVector3D) -> None:
        """Drop the component with its anchor at ``world``, in one undo
        step — what a click does, for a script that already knows the
        point (``MainWindow.import_igz_path(path, at=…)``, issue #179)."""
        if self._group is None:
            return
        shift = world - self._rotate(self._anchor)
        pose = self._pose_matrix(shift)
        if self._instance:
            # The pose composes into the matrix: the prototype (and every
            # nested placement under it) stays put in its own frame.
            self._group.xform = pose * self._group.xform
        else:
            # Re-pose the group's isolated mesh BEFORE it enters the scene
            # (registry-safe per-vertex move; undo of the insert removes
            # the whole group, so no separate move step lands in history).
            for v in list(self._group.mesh.vertices):
                target = pose.map(v.position)
                delta = target - v.position
                if delta.length() > 1e-9:
                    self._group.mesh.move_vertex(v, delta)
            # A texture that came with its own coordinates is anchored to
            # world position, so the map has to travel with the geometry —
            # otherwise the image stays where the component was built and
            # the piece arrives wearing whatever happens to fall on it.
            from core.group import _remap_uvws, carry_axes
            _remap_uvws(self._group.mesh, pose)
            carry_axes(self._group, pose)   # #44
        group = self._group
        self._group = None
        viewport.history.execute(InsertGroupCommand(group))
        viewport.flash_status(self._placed_message())
        window = viewport.window()
        if hasattr(window, "_activate_tool"):
            window._activate_tool("select")
        viewport.update()

    @staticmethod
    def _placed_message() -> str:
        from core.i18n import tr
        return tr("Component placed — Move (M) adjusts it")

    def on_cancel(self, viewport) -> None:
        self._group = None
        viewport.update()

    # ---- Visual preview -----------------------------------------------------
    def rubber_band_lines(self):
        if self._group is None:
            return []
        off = self._offset
        if self._glue:
            pose = self._pose_matrix(off)
            return [(pose.map(a + self._anchor), pose.map(b + self._anchor))
                    for a, b in self._segments]
        if self._face_normal is not None:
            return [(self._rotate(a + self._anchor) + off,
                     self._rotate(b + self._anchor) + off)
                    for a, b in self._segments]
        return [(a + self._anchor + off, b + self._anchor + off)
                for a, b in self._segments]
