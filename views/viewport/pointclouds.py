# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Point clouds in the viewport: one GPU buffer per cloud, drawn as points.

The cloud is reference content (``georef.pointcloud``), drawn with the other
reference layers before the model, depth-tested both ways: a wall you model
hides the scan behind it and the scan hides what is behind it. The section
cut applies, so slicing a scanned building at 1 m shows its floor plan.

A cloud the tools have placed (``PointCloud.xform``, #1920) is drawn through
its matrix — ``mvp · xform`` — and the cut planes are taken into its own
frame instead (``georef.pointcloud.local_planes``), so ``points.vert`` and
the points on the GPU stay as they were. The snap and the click project
through the same matrix and test the same planes.

The click and the snap part ways at the cloud's LAYER: a click picks a
cloud only on a layer neither hidden nor locked, the snap finds its points
on any visible one — a scan comes in on the locked point-cloud layer, to be
modelled on and not knocked out of place.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QMatrix4x4, QPen, QVector3D, QVector4D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLVertexArrayObject

from views.viewport._support import GL_CLIP_DISTANCE0, GL_FLOAT

GL_POINTS = 0x0000
GL_UNSIGNED_BYTE = 0x1401
GL_PROGRAM_POINT_SIZE = 0x8642

#: Pixels around the cursor in which a cloud point is snapped to.
SNAP_RADIUS_PX = 8.0

#: The twelve sides of a box, as pairs of :data:`georef.pointcloud.
#: _CORNER_BITS` corners one bit apart.
_BOX_SIDES = tuple((i, i ^ bit) for bit in (4, 2, 1) for i in range(8)
                   if not i & bit)


def cloud_mvp(mvp, cloud):
    """``mvp · cloud.xform`` as a ``QMatrix4x4`` — the ``u_mvp`` the cloud
    is drawn with — or ``mvp`` itself for a cloud nobody moved (no cost,
    and the old frame exactly)."""
    if mvp is None or not cloud.transformed:
        return mvp
    m = cloud.xform
    # QMatrix4x4's sixteen-number constructor is ROW-major, as NumPy is.
    return mvp * QMatrix4x4(*(float(v) for v in m.reshape(16)))


def cloud_clip_vecs(vecs, cloud) -> list:
    """The cut planes ``vecs`` (world ``QVector4D``s, ``basic.vert``'s
    contract) in the cloud's own frame: what ``u_clip_planes`` gets. The
    same :func:`georef.pointcloud.local_planes` the snap's cut test
    uses, so the drawn points and the snapped ones cannot disagree."""
    if not vecs or not cloud.transformed:
        return list(vecs)
    from georef.pointcloud import local_planes
    rows = local_planes([(v.x(), v.y(), v.z(), v.w()) for v in vecs],
                        cloud.xform)
    return [QVector4D(*(float(x) for x in row)) for row in rows]


def world_cut_rows(planes):
    """The section planes ``planes`` (``core.section.cut_planes``) as
    ``(k, 4)`` rows ``(n, d)`` kept where ``n·p + d >= 0`` — the very
    vectors the frame hands the shaders (``RenderMixin``'s
    ``_clip_vecs``)."""
    import numpy as np
    return np.array([(-p.normal.x(), -p.normal.y(), -p.normal.z(),
                      QVector3D.dotProduct(p.normal, p.point))
                     for p in planes], dtype=np.float64).reshape(-1, 4)


class PointCloudMixin:
    """Point clouds: upload, draw and the point under the cursor."""

    _cloud_program = None
    _cloud_gpu = None
    _cloud_failed = None

    def _visible_point_clouds(self) -> list:
        scene = self.scene
        return [c for c in getattr(scene, "point_clouds", None) or ()
                if getattr(c, "visible", False) and c.point_count
                and scene.entity_visible(c)]

    def _point_clouds_showing(self) -> bool:
        return bool(self._visible_point_clouds())

    # ---- GPU ----------------------------------------------------------------
    def _ensure_cloud_program(self):
        fresh = self._cloud_program is None
        prog = self._frame_program("_cloud_program", "points.vert",
                                   "points.frag")
        if fresh and prog is not None:
            self._cloud_locs = {
                "mvp": prog.uniformLocation("u_mvp"),
                "size": prog.uniformLocation("u_point_size"),
                "round": prog.uniformLocation("u_round"),
                "count": prog.uniformLocation("u_clip_count"),
                "planes": [prog.uniformLocation(f"u_clip_planes[{i}]")
                           for i in range(7)],
            }
        return prog

    def _cloud_entry(self, cloud):
        """``(vao, vbo, count)`` for ``cloud``, uploading when its points or
        colours changed since the last frame. Needs a current context."""
        import numpy as np

        if self._cloud_gpu is None:
            self._cloud_gpu = {}
        mode = cloud.effective_mode()
        # The placement only counts where it changes a colour: a tilt or a
        # flip of a cloud coloured by elevation, once committed. A move, a
        # turn about Z or a scale re-uploads nothing.
        key = (cloud.revision, mode, cloud.point_count,
               cloud.elevation_key() if mode == "elevation" else None)
        entry = self._cloud_gpu.get(id(cloud))
        if entry is not None and entry["cloud"] is cloud \
                and entry["key"] == key:
            return entry
        if entry is None or entry["cloud"] is not cloud:
            if entry is not None:
                self._destroy_cloud_entry(entry)
            vao = QOpenGLVertexArrayObject(self)
            vao.create()
            vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            vbo.setUsagePattern(QOpenGLBuffer.StaticDraw)
            vbo.create()
            entry = {"vao": vao, "vbo": vbo, "cloud": cloud}
            self._cloud_gpu[id(cloud)] = entry
        # 16 bytes a point: position (3 floats) + RGBA (4 normalised bytes).
        n = cloud.point_count
        packed = np.empty(n, dtype=[("p", "<f4", 3), ("c", "u1", 4)])
        packed["p"] = cloud.positions
        packed["c"][:, :3] = cloud.display_colors()
        packed["c"][:, 3] = 255
        raw = packed.tobytes()
        vao, vbo = entry["vao"], entry["vbo"]
        vao.bind()
        vbo.bind()
        vbo.allocate(raw, len(raw))
        prog = self._ensure_cloud_program()
        prog.bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, 16)
        prog.enableAttributeArray(2)
        prog.setAttributeBuffer(2, GL_UNSIGNED_BYTE, 12, 4, 16)
        vbo.release()
        vao.release()
        entry["key"] = key
        entry["count"] = n
        return entry

    def _drawable_cloud_entry(self, cloud):
        """:meth:`_cloud_entry`, or ``None`` for a cloud that could not be
        uploaded: reported once and left out of the frames that follow."""
        failed = self._cloud_failed
        if failed is None:
            failed = self._cloud_failed = {}
        key = (cloud.revision, cloud.color_mode)
        if failed.get(id(cloud)) == (cloud, key):
            return None
        try:
            entry = self._cloud_entry(cloud)
        except Exception:  # noqa: BLE001 — a frame must never raise
            logging.getLogger(__name__).exception(
                "Point cloud «%s» could not be drawn", cloud.name)
            failed[id(cloud)] = (cloud, key)
            half = (self._cloud_gpu or {}).pop(id(cloud), None)
            if half is not None:
                self._destroy_cloud_entry(half)
            return None
        failed.pop(id(cloud), None)
        return entry

    @staticmethod
    def _destroy_cloud_entry(entry) -> None:
        try:
            entry["vbo"].destroy()
            entry["vao"].destroy()
        except RuntimeError:
            pass                        # its context is already gone

    def _sweep_cloud_gpu(self, keep) -> None:
        """Free the buffers of clouds no longer drawn (removed, undone, or
        the previous document's)."""
        alive = {id(c): c for c in keep}
        failed = self._cloud_failed or {}
        for key in list(failed):
            if alive.get(key) is not failed[key][0]:
                del failed[key]
        if not self._cloud_gpu:
            return
        for key in list(self._cloud_gpu):
            entry = self._cloud_gpu[key]
            if alive.get(key) is not entry["cloud"]:
                self._destroy_cloud_entry(entry)
                del self._cloud_gpu[key]

    # ---- Frame --------------------------------------------------------------
    def _render_point_clouds(self, mvp) -> None:
        clouds = self._visible_point_clouds()
        self._sweep_cloud_gpu(getattr(self.scene, "point_clouds", ()) or ())
        if not clouds:
            return
        prog = self._ensure_cloud_program()
        if prog is None:
            return
        locs = self._cloud_locs
        gl = self._gl
        vecs = getattr(self, "_clip_vecs", None) or []
        try:
            dpr = float(self.devicePixelRatioF())
        except (AttributeError, RuntimeError):
            dpr = 1.0
        gl.glEnable(GL_PROGRAM_POINT_SIZE)
        for i in range(len(vecs)):
            gl.glEnable(GL_CLIP_DISTANCE0 + i)
        try:
            for cloud in clouds:
                entry = self._drawable_cloud_entry(cloud)
                if entry is None:
                    continue
                prog.bind()
                prog.setUniformValue(locs["mvp"], cloud_mvp(mvp, cloud))
                for i, v in enumerate(cloud_clip_vecs(vecs, cloud)):
                    prog.setUniformValue(locs["planes"][i], v)
                prog.setUniformValue(locs["count"], len(vecs))
                size = max(1.0, float(cloud.point_size)) * dpr
                prog.setUniformValue1f(locs["size"], size)
                prog.setUniformValue(locs["round"], 1 if size >= 3.0 else 0)
                entry["vao"].bind()
                gl.glDrawArrays(GL_POINTS, 0, entry["count"])
                entry["vao"].release()
        finally:
            for i in range(len(vecs)):
                gl.glDisable(GL_CLIP_DISTANCE0 + i)
            gl.glDisable(GL_PROGRAM_POINT_SIZE)
            # The rest of the frame draws with the main program.
            self._program.bind()

    # ---- Snap ---------------------------------------------------------------
    def _point_cloud_snap(self, px: float, py: float):
        """The cloud point under the cursor as a ``QVector3D``, or ``None``.

        Points a section cut hides are left out, the way the cut leaves
        hidden edges out of the snap. Nothing is searched while Tools ▸
        Inferences ▸ Point clouds is off (``core.snap``'s ``point_cloud``
        switch, the Georef tray's «Snap to points» too) — the cloud's
        points reach the engine as plain endpoints, so this is where the
        switch has to act. Clouds a tool is moving (``moving_cloud_ids``)
        are left out too: the cursor would land on the very scan it drags
        and drag it after itself. A cloud on a LOCKED layer is searched
        like any other (visibility only, ``_visible_point_clouds``): the
        lock that keeps a scan from being clicked must not keep the user
        from modelling on it."""
        from core.snap import snap_toggle_enabled
        if not snap_toggle_enabled("point_cloud"):
            return None
        clouds = self._visible_point_clouds()
        moving = getattr(getattr(self, "active_tool", None),
                         "moving_cloud_ids", None)
        moving = moving() if callable(moving) else ()
        if moving:
            clouds = [c for c in clouds if id(c) not in moving]
        hit = self._cloud_under_cursor(clouds, px, py)
        return None if hit is None else hit[1]

    def pick_point_cloud(self, px: float, py: float):
        """The cloud a click at ``(px, py)`` selects, or ``None``: one of
        its points within the snap radius, the cloud visible and on a layer
        that is neither hidden nor locked (``Scene.entity_selectable``). A
        cloud on a LOCKED layer is never picked — how a scan comes in (the
        point-cloud layer is made locked, #1920), so a click on it reaches
        the model drawn over it. Its points still snap
        (:meth:`_point_cloud_snap` asks visibility only): the lock protects
        from editing, not from snapping, as for a locked group."""
        scene = self.scene
        clouds = [c for c in self._visible_point_clouds()
                  if scene.entity_selectable(c)]
        hit = self._cloud_under_cursor(clouds, px, py)
        return None if hit is None else hit[0]

    def _cloud_under_cursor(self, clouds, px: float, py: float):
        """``(cloud, world QVector3D)`` of the point of ``clouds`` nearest
        the cursor on screen within :data:`SNAP_RADIUS_PX`, or ``None``.

        Each cloud is searched in its own frame — the projection through
        ``mvp · xform``, the cut planes taken into its frame — so its snap
        index, built over the stored points, holds wherever the cloud is
        put; the point found is then placed in the world in double
        precision."""
        if not clouds:
            return None
        from functools import partial
        from core.section import cut_planes
        from georef.pointcloud import (kept_by_planes, local_planes,
                                       nearest_screen_point)

        rows = world_cut_rows(cut_planes(self.scene))
        mvp = self._np_mvp()
        w, h = float(self.width()), float(self.height())
        best = None
        for cloud in clouds:
            keep = (partial(kept_by_planes,
                            planes=local_planes(rows, cloud.xform))
                    if len(rows) else None)
            moved = cloud.transformed
            i = nearest_screen_point(cloud.positions,
                                     mvp @ cloud.xform if moved else mvp,
                                     w, h, px, py, SNAP_RADIUS_PX, keep=keep,
                                     index=cloud.snap_index())
            if i is None:
                continue
            p = (cloud.to_world(cloud.positions[i])[0] if moved
                 else cloud.positions[i])
            point = QVector3D(float(p[0]), float(p[1]), float(p[2]))
            pix = self._world_to_pixel(point)
            if pix is None:
                continue
            d = (pix[0] - px) ** 2 + (pix[1] - py) ** 2
            if best is None or d < best[0]:
                best = (d, cloud, point)
        return None if best is None else best[1:]

    # ---- Overlay ------------------------------------------------------------
    def _draw_cloud_outlines(self, painter) -> None:
        """The box of each SELECTED cloud, turned with it, in the selection
        colour — the cue a reference image's border gives: millions of
        points cannot all be tinted to say «this one»."""
        scene = self.scene
        selection = scene.selection
        clouds = [c for c in getattr(scene, "point_clouds", None) or ()
                  if c in selection and c.visible and c.point_count
                  and scene.entity_visible(c)]
        if not clouds:
            return
        painter.setPen(QPen(QColor.fromRgbF(
            *self._modeling_color("selected")), 2))
        for cloud in clouds:
            corners = [QVector3D(*map(float, c))
                       for c in cloud.world_corners()]
            for i, k in _BOX_SIDES:
                seg = self._clip_segment_front(corners[i], corners[k])
                if seg is None:
                    continue
                pa = self._world_to_pixel(seg[0])
                pb = self._world_to_pixel(seg[1])
                if pa is not None and pb is not None:
                    painter.drawLine(QPointF(*pa), QPointF(*pb))
