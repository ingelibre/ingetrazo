# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Point clouds in the viewport: one copy of each cloud on the GPU, shared
by every view, drawn as points.

The cloud is reference content (``georef.pointcloud``), drawn with the other
reference layers before the model, depth-tested both ways: a wall you model
hides the scan behind it and the scan hides what is behind it. The section
cut applies, so slicing a scanned building at 1 m shows its floor plan.

Its points and colours are sent once into :class:`CloudBuffers`, the
application's store, and every view draws from there (see the class); the
colours have a buffer of their own, so another colour mode sends 4 bytes a
point again and never the 12 of the positions.

A cloud the tools have placed (``PointCloud.xform``, #1920) is drawn through
its matrix — ``mvp · xform`` — and the cut planes are taken into its own
frame instead (``georef.pointcloud.local_planes``), so ``points.vert`` and
the points on the GPU stay as they were. The snap and the click project
through the same matrix and test the same planes.

The click and the snap part ways at the cloud's LAYER: a click picks a
cloud only on a layer neither hidden nor locked, the snap finds its points
on any visible one — a scan comes in on the locked point-cloud layer, to be
modelled on and not knocked out of place.

A LINKED cloud (``georef.copc_cloud``, ``streamed``) has no array of points:
it is drawn node by node from its own store — the nodes each view's camera
needs (``views.viewport.streamed_clouds``) — and clicked and snapped to on
the nodes the view drew, with the finer ones its cursor brought once it
rested there. Each place below that reads a cloud's points says so. Its box
is drawn whenever its file could not be opened, with the reason beside it,
so a document whose scans stayed on another disk shows where they belong.
"""
from __future__ import annotations

import logging
import weakref

from PySide6.QtCore import QPointF
from PySide6.QtGui import (QColor, QMatrix4x4, QOffscreenSurface,
                           QOpenGLContext, QPen, QVector3D, QVector4D)
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLVertexArrayObject
from shiboken6 import getCppPointer, isValid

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


# ---- One copy on the GPU for every view -------------------------------------

def _new_buffer() -> QOpenGLBuffer:
    """A vertex buffer made in the current context."""
    buf = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
    buf.setUsagePattern(QOpenGLBuffer.StaticDraw)
    buf.create()
    return buf


def _same_object(a, b) -> bool:
    """Whether two wrappers stand for the same C++ object (PySide may give
    two Python wrappers for one ``QOpenGLContextGroup``)."""
    return getCppPointer(a)[0] == getCppPointer(b)[0]


def _context_of(group):
    """A context of ``group`` to make current: the application's global
    share context when it is of the group (with ``AA_ShareOpenGLContexts``,
    main.py, it always is: it lives as long as the application), else any
    valid one of the group, else ``None``."""
    share = QOpenGLContext.globalShareContext()
    if share is not None and share.isValid() \
            and _same_object(share.shareGroup(), group):
        return share
    return next((c for c in group.shares() if c.isValid()), None)


def _with_group_current(group, fn) -> None:
    """Run ``fn`` with a context of ``group`` current — the one current
    already when it is of the group, else :func:`_context_of` made current
    on an offscreen surface of its own, and the previous context current
    again after (what ``QOpenGLVertexArrayObject`` does to delete itself).

    With none to make current, ``fn`` runs anyway: a ``QOpenGLBuffer``
    destroyed then is left to Qt, which deletes it the next time a context
    of its group is made current (``QOpenGLSharedResource``) — late, but
    never leaked; and a group that is gone took its buffers with it."""
    current = QOpenGLContext.currentContext()
    if group is None or not isValid(group) or (
            current is not None
            and _same_object(current.shareGroup(), group)):
        fn()
        return
    ctx = _context_of(group)
    surface = made = before = None
    if ctx is not None:
        surface = QOffscreenSurface()
        surface.setFormat(ctx.format())
        surface.create()
        before = current.surface() if current is not None else None
        made = surface.isValid() and ctx.makeCurrent(surface)
    try:
        fn()
    finally:
        if made:
            if current is not None and before is not None \
                    and before.surfaceHandle() is not None:
                current.makeCurrent(before)
            else:
                ctx.doneCurrent()
        if surface is not None:
            surface.destroy()


def _destroy_buffers(buffers) -> None:
    for buf in buffers:
        try:
            buf.destroy()
        except RuntimeError:
            pass                        # its wrapper is already gone


class CloudBuffers:
    """The point clouds on the GPU: ONE copy of each, for every view.

    A view kept a buffer per cloud in its own GL context, so four views
    (``views/multi_view.py``) packed and sent a five-million-point scan four
    times — 320 MB of video memory for one cloud, and a second or more of
    packing. Every context now shares with every other (the application
    sets ``Qt.AA_ShareOpenGLContexts``, main.py), and a buffer made in one
    is drawn by all: a cloud's points and colours are sent once, here. What
    cannot be shared is the vertex array object — a container, it belongs
    to the context that made it — so each view keeps its own, pointing at
    these buffers (``PointCloudMixin._cloud_vaos``).

    Two buffers a cloud: the positions (12 bytes a point), sent again only
    when the points change (``revision``), and the colours (RGBA, 4 bytes),
    sent again when the colour mode or the elevation's "up" changes. A new
    colour mode never sends the positions.

    A cloud's buffers go when no open document holds it any more: the views
    that draw from the store are its users, and a cloud none of their
    scenes holds — removed, its import undone, its document closed — is
    freed, with a context of the group current, the next time one of them
    draws or lets go (:meth:`leave`, from ``release_gl_textures``). A view
    whose scene still holds the cloud keeps it, so a buffer another view
    draws is never deleted under it.

    One store per SHARE GROUP (:func:`cloud_buffers`): with the attribute
    set that is one for the whole application, and a context that shares
    with nobody — a script that made its QApplication without the
    attribute, a driver whose global share context failed — gets a store of
    its own rather than drawing buffer names that mean nothing there."""

    def __init__(self, group=None) -> None:
        #: The ``QOpenGLContextGroup`` the buffers belong to.
        self.group = group
        self._entries: dict = {}             # id(cloud) → entry
        self._views = weakref.WeakSet()
        #: What has been sent since the store was made — buffers filled, by
        #: kind, and bytes: what the tests count.
        self.sent = {"positions": 0, "colours": 0, "bytes": 0}

    def __len__(self) -> int:
        return len(self._entries)

    def holds(self, cloud) -> bool:
        entry = self._entries.get(id(cloud))
        return entry is not None and entry["cloud"] is cloud

    def entry(self, cloud, view) -> dict:
        """``{"positions", "colours", "count", ...}``: ``cloud``'s buffers,
        sent now if its points or colours changed since, and ``view``
        counted among their users. Needs a current context of the group."""
        import numpy as np

        self._views.add(view)
        entry = self._entries.get(id(cloud))
        if entry is not None and entry["cloud"] is not cloud:
            # A gone cloud's id, reused by a new one.
            self._release([self._entries.pop(id(cloud))])
            entry = None
        if entry is None:
            entry = {"cloud": cloud, "positions": _new_buffer(),
                     "colours": _new_buffer(), "points": None,
                     "paint": None, "count": 0}
            self._entries[id(cloud)] = entry
        n = cloud.point_count
        points = (cloud.revision, id(cloud.positions), n)
        if entry["points"] != points:
            entry["points"] = entry["paint"] = None   # half sent: not kept
            self._send(entry["positions"], np.ascontiguousarray(
                cloud.positions, dtype=np.float32), "positions")
            entry["points"] = points
        mode = cloud.effective_mode()
        # The placement only counts where it changes a colour: a tilt or a
        # flip of a cloud coloured by elevation, once committed. A move, a
        # turn about Z or a scale sends nothing.
        paint = (points, mode,
                 cloud.elevation_key() if mode == "elevation" else None)
        if entry["paint"] != paint:
            rgba = np.empty((n, 4), dtype=np.uint8)
            rgba[:, :3] = cloud.display_colors()
            rgba[:, 3] = 255
            self._send(entry["colours"], rgba, "colours")
            entry["paint"] = paint
        entry["count"] = n
        return entry

    def _send(self, buf, data, kind: str) -> None:
        buf.bind()
        buf.allocate(data, data.nbytes)
        buf.release()
        self.sent[kind] += 1
        self.sent["bytes"] += int(data.nbytes)
        # Done before another context draws it: what one context sends is
        # only sure to be seen by the others once it is flushed.
        ctx = QOpenGLContext.currentContext()
        if ctx is not None:
            ctx.functions().glFlush()

    def discard(self, cloud) -> None:
        """Free ``cloud``'s buffers now, whatever holds it: one that could
        not be sent is not drawn half sent (the next try starts over)."""
        entry = self._entries.get(id(cloud))
        if entry is not None and entry["cloud"] is cloud:
            self._release([self._entries.pop(id(cloud))])

    def leave(self, view) -> None:
        """``view`` draws from here no more (its context is going, its
        document closing): what it alone held is freed."""
        self._views.discard(view)
        self.sweep()

    def sweep(self) -> None:
        """Free the buffers of every cloud that no scene of a view drawing
        from here holds — the clouds of no open document."""
        if not self._entries:
            return
        held = {}
        for view in list(self._views):
            if not isValid(view):
                self._views.discard(view)        # deleted, not yet collected
                continue
            scene = getattr(view, "scene", None)
            for cloud in getattr(scene, "point_clouds", None) or ():
                held[id(cloud)] = cloud
        gone = [key for key, entry in self._entries.items()
                if held.get(key) is not entry["cloud"]]
        if gone:
            self._release([self._entries.pop(key) for key in gone])

    def _release(self, entries) -> None:
        buffers = [e[k] for e in entries for k in ("positions", "colours")]
        _with_group_current(self.group, lambda: _destroy_buffers(buffers))


#: ``CloudBuffers`` by the address of their share group.
_STORES: dict = {}


def cloud_buffers(context=None):
    """The :class:`CloudBuffers` of ``context``'s share group — the current
    context's when not given — made on first use; ``None`` without one."""
    ctx = context if context is not None else QOpenGLContext.currentContext()
    group = ctx.shareGroup() if ctx is not None else None
    if group is None:
        return None
    key = getCppPointer(group)[0]
    store = _STORES.get(key)
    if store is None:
        store = _STORES[key] = CloudBuffers(group)
        # Gone with the group: its buffers went with its last context, and
        # a new group may be made at the same address.
        group.destroyed.connect(lambda *_a, k=key: _STORES.pop(k, None))
    return store


class PointCloudMixin:
    """Point clouds: upload, draw and the point under the cursor."""

    _cloud_program = None
    #: ``id(cloud) → {"cloud", "vao", "shared", "count"}``: this view's VAO
    #: for each cloud, pointed at the shared buffers.
    _cloud_vaos = None
    _cloud_failed = None
    #: The :class:`CloudBuffers` this view draws its clouds from.
    _cloud_store = None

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

    def _cloud_buffers(self) -> CloudBuffers | None:
        """The store of this view's share group (:func:`cloud_buffers`).
        Needs the context current."""
        store = cloud_buffers(self.context())
        held = self._cloud_store
        if held is not store:
            if held is not None:
                # A context made again in another group: what this view
                # alone held in the old one goes.
                held.leave(self)
            self._cloud_store = store
        return store

    def _cloud_entry(self, cloud):
        """``{"vao", "count", ...}`` for ``cloud`` in this view: the shared
        buffers (:class:`CloudBuffers`, sent when the points or the colours
        changed) behind a VAO of this view's own context. Needs a current
        context."""
        shared = self._cloud_buffers().entry(cloud, self)
        vaos = self._cloud_vaos
        if vaos is None:
            vaos = self._cloud_vaos = {}
        rec = vaos.get(id(cloud))
        if rec is not None and rec["cloud"] is cloud \
                and rec["shared"] is shared:
            rec["count"] = shared["count"]
            return rec
        if rec is not None:
            self._destroy_cloud_vao(rec)
        # The VAO is pointed at the buffers once: a buffer sent again keeps
        # its name, so only new buffers (another cloud, one sent over after
        # a failure) need it pointed again.
        vao = QOpenGLVertexArrayObject(self)
        vao.create()
        rec = {"cloud": cloud, "vao": vao, "shared": shared,
               "count": shared["count"]}
        vaos[id(cloud)] = rec
        prog = self._ensure_cloud_program()
        vao.bind()
        prog.bind()
        shared["positions"].bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, 12)
        shared["colours"].bind()
        prog.enableAttributeArray(2)
        prog.setAttributeBuffer(2, GL_UNSIGNED_BYTE, 0, 4, 4)
        shared["colours"].release()
        vao.release()
        return rec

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
            half = (self._cloud_vaos or {}).pop(id(cloud), None)
            if half is not None:
                self._destroy_cloud_vao(half)
            # Never drawn half sent, here or in another view: the next try
            # sends it whole.
            if self._cloud_store is not None:
                self._cloud_store.discard(cloud)
            return None
        failed.pop(id(cloud), None)
        return entry

    @staticmethod
    def _destroy_cloud_vao(rec) -> None:
        try:
            rec["vao"].destroy()
        except RuntimeError:
            pass                        # its context is already gone

    def _sweep_cloud_gpu(self, keep) -> None:
        """Let go of the clouds no longer drawn here (removed, undone, or
        the previous document's): this view's VAOs now, and their shared
        buffers once no open document holds them (:meth:`CloudBuffers.
        sweep`)."""
        alive = {id(c): c for c in keep}
        failed = self._cloud_failed or {}
        for key in list(failed):
            if alive.get(key) is not failed[key][0]:
                del failed[key]
        vaos = self._cloud_vaos
        if vaos:
            for key in list(vaos):
                if alive.get(key) is not vaos[key]["cloud"]:
                    self._destroy_cloud_vao(vaos.pop(key))
        if self._cloud_store is not None:
            self._cloud_store.sweep()
        # The linked clouds' nodes too (StreamedCloudMixin).
        sweep_nodes = getattr(self, "_sweep_streamed_gpu", None)
        if sweep_nodes is not None:
            sweep_nodes()

    def _release_cloud_gpu(self) -> None:
        """This view draws no cloud any more — its context is going, or its
        document is closing (``release_gl_textures``, the context current):
        its VAOs go, and the shared buffers it alone held."""
        vaos, self._cloud_vaos = self._cloud_vaos, None
        for rec in (vaos or {}).values():
            self._destroy_cloud_vao(rec)
        store, self._cloud_store = self._cloud_store, None
        if store is not None:
            store.leave(self)
        release_nodes = getattr(self, "_release_streamed_gpu", None)
        if release_nodes is not None:
            release_nodes()

    def _drawable_streamed(self, cloud, prog) -> None:
        """Draw a linked cloud's nodes (``StreamedCloudMixin``); a cloud
        that cannot be drawn is reported once — until more of its nodes
        come, its colours or its file change — and never left half sent."""
        failed = self._cloud_failed
        if failed is None:
            failed = self._cloud_failed = {}
        key = (cloud.revision, cloud.color_mode, len(cloud.resident))
        if failed.get(id(cloud)) == (cloud, key):
            return
        try:
            self._draw_streamed_cloud(cloud, prog)
        except Exception:  # noqa: BLE001 — a frame must never raise
            logging.getLogger(__name__).exception(
                "Point cloud «%s» could not be drawn", cloud.name)
            failed[id(cloud)] = (cloud, key)
            discard = getattr(self, "_discard_streamed", None)
            if discard is not None:
                discard(cloud)
            return
        failed.pop(id(cloud), None)

    # ---- Frame --------------------------------------------------------------
    def _render_point_clouds(self, mvp) -> None:
        clouds = self._visible_point_clouds()
        self._sweep_cloud_gpu(getattr(self.scene, "point_clouds", ()) or ())
        # The linked clouds' nodes this view needs, picked when its camera,
        # size or cut changed (StreamedCloudMixin) — and those it no longer
        # draws let go of, so before the early way out.
        select = getattr(self, "_select_streamed", None)
        if select is not None:
            try:
                select(clouds, mvp)
            except Exception:  # noqa: BLE001 — a frame must never raise
                logging.getLogger(__name__).exception(
                    "Linked point clouds: nodes not selected")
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
                # A linked cloud has no points of its own to send: its
                # nodes are drawn below, from their own buffers.
                entry = (None if cloud.streamed
                         else self._drawable_cloud_entry(cloud))
                if entry is None and not cloud.streamed:
                    continue
                prog.bind()
                prog.setUniformValue(locs["mvp"], cloud_mvp(mvp, cloud))
                for i, v in enumerate(cloud_clip_vecs(vecs, cloud)):
                    prog.setUniformValue(locs["planes"][i], v)
                prog.setUniformValue(locs["count"], len(vecs))
                size = max(1.0, float(cloud.point_size)) * dpr
                prog.setUniformValue1f(locs["size"], size)
                prog.setUniformValue(locs["round"], 1 if size >= 3.0 else 0)
                if cloud.streamed:
                    self._drawable_streamed(cloud, prog)
                    continue
                entry["vao"].bind()
                gl.glDrawArrays(GL_POINTS, 0, entry["count"])
                entry["vao"].release()
        finally:
            for i in range(len(vecs)):
                gl.glDisable(GL_CLIP_DISTANCE0 + i)
            gl.glDisable(GL_PROGRAM_POINT_SIZE)
            # One flush for the nodes sent, the GPU budget kept, another
            # frame asked for while nodes wait (StreamedCloudMixin).
            finish = getattr(self, "_finish_streamed_frame", None)
            if finish is not None:
                try:
                    finish()
                except Exception:  # noqa: BLE001 — a frame must never raise
                    logging.getLogger(__name__).exception(
                        "Linked point clouds: frame not finished")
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
            # Nothing to search: the nodes asked for under the cursor
            # (StreamedCloudMixin) are not wanted either.
            forget = getattr(self, "_forget_cursor", None)
            if forget is not None:
                forget()
            return None
        clouds = self._visible_point_clouds()
        moving = getattr(getattr(self, "active_tool", None),
                         "moving_cloud_ids", None)
        moving = moving() if callable(moving) else ()
        if moving:
            clouds = [c for c in clouds if id(c) not in moving]
        hit = self._cloud_under_cursor(clouds, px, py, hover=True)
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
        if hit is not None:
            return hit[0]
        # A linked cloud with no points to click — its file not found,
        # say — is picked on the box drawn for it: the one way to select
        # it alone, to remove or relocate it.
        return self._cloud_box_under_cursor(
            [c for c in clouds if c.streamed and not c.resident], px, py)

    def _cloud_box_under_cursor(self, clouds, px: float, py: float):
        """The first of ``clouds`` whose box, as drawn, passes within
        :data:`SNAP_RADIUS_PX` of the cursor, or ``None``."""
        for cloud in clouds:
            corners = cloud.world_corners()
            if corners is None:
                continue
            pts = [QVector3D(*map(float, c)) for c in corners]
            for i, k in _BOX_SIDES:
                seg = self._clip_segment_front(pts[i], pts[k])
                if seg is None:
                    continue
                pa = self._world_to_pixel(seg[0])
                pb = self._world_to_pixel(seg[1])
                if pa is None or pb is None:
                    continue
                if _segment_distance(px, py, pa, pb) <= SNAP_RADIUS_PX:
                    return cloud
        return None

    def _cloud_under_cursor(self, clouds, px: float, py: float,
                            hover: bool = False):
        """``(cloud, world QVector3D)`` of the point of ``clouds`` nearest
        the cursor on screen within :data:`SNAP_RADIUS_PX`, or ``None``.

        Each cloud is searched in its own frame — the projection through
        ``mvp · xform``, the cut planes taken into its frame — so its snap
        index, built over the stored points, holds wherever the cloud is
        put; the point found is then placed in the world in double
        precision.

        The index is never made here, on the UI thread: a big cloud whose
        index is not ready (a document just opened) has it made on a thread
        (``georef.pointcloud.index_in_background``) and is left out of the
        ``hover`` — the snap, asked on every mouse move — until it is; a
        click, asked once, looks at all its points instead.

        A LINKED cloud is searched in what this view drew of it and the
        nodes its cursor brought (``StreamedCloudMixin._streamed_point_at``:
        the nodes are in memory already, nothing is decoded or waited for),
        the click and the hover alike; the ``hover`` also tells the view
        where the cursor is, over which clouds' boxes, which asks for the
        finest nodes under it once it rests there
        (``StreamedCloudMixin._track_cursor``)."""
        streamed = []
        if not clouds:
            self._track_streamed(hover, streamed, px, py, None, None, 0, 0)
            return None
        from functools import partial
        from core.section import cut_planes
        from georef.pointcloud import (index_in_background, kept_by_planes,
                                       local_planes, nearest_screen_point)

        rows = world_cut_rows(cut_planes(self.scene))
        mvp = self._np_mvp()
        w, h = float(self.width()), float(self.height())
        best = None
        for cloud in clouds:
            planes = local_planes(rows, cloud.xform) if len(rows) else None
            moved = cloud.transformed
            m = mvp @ cloud.xform if moved else mvp
            if cloud.streamed:
                at = getattr(self, "_streamed_point_at", None)
                if at is None:
                    continue
                if hover and self._streamed_box_near(
                        cloud, m, w, h, px, py, SNAP_RADIUS_PX, planes):
                    streamed.append(cloud)
                local = at(cloud, m, w, h, px, py, SNAP_RADIUS_PX, planes)
                if local is None:
                    continue
                p = cloud.to_world(local)[0] if moved else local
            else:
                ready, index = cloud.ready_snap_index()
                if not ready:
                    index_in_background([cloud])    # nothing if under way
                    if hover:
                        continue
                keep = (None if planes is None
                        else partial(kept_by_planes, planes=planes))
                i = nearest_screen_point(cloud.positions, m, w, h, px, py,
                                         SNAP_RADIUS_PX, keep=keep,
                                         index=index)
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
        self._track_streamed(hover, streamed, px, py, mvp, rows, w, h)
        return None if best is None else best[1:]

    def _track_streamed(self, hover, clouds, px, py, mvp, rows, w, h) -> None:
        """Tell the view where the hover's cursor is and over which linked
        clouds (``StreamedCloudMixin._track_cursor``); a click tells
        nothing."""
        if not hover:
            return
        if not clouds:
            forget = getattr(self, "_forget_cursor", None)
            if forget is not None:
                forget()
            return
        self._track_cursor(px, py, clouds, mvp, rows, w, h)

    # ---- Overlay ------------------------------------------------------------
    def _draw_cloud_outlines(self, painter) -> None:
        """The box of each SELECTED cloud, turned with it, in the selection
        colour — the cue a reference image's border gives: millions of
        points cannot all be tinted to say «this one».

        A linked cloud whose file could not be opened has its box drawn
        ALWAYS, dashed, with the reason beside it: it has no point to show
        where it is, and the user has to know it is there to relocate it."""
        from PySide6.QtCore import Qt
        scene = self.scene
        selection = scene.selection
        clouds = [c for c in getattr(scene, "point_clouds", None) or ()
                  if (c in selection or _broken_link(c)) and c.visible
                  and c.point_count and scene.entity_visible(c)]
        if not clouds:
            return
        for cloud in clouds:
            broken = _broken_link(cloud)
            key = "selected" if cloud in selection else "locked"
            pen = QPen(QColor.fromRgbF(*self._modeling_color(key)), 2)
            if broken:
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            corners = [QVector3D(*map(float, c))
                       for c in cloud.world_corners()]
            top = None
            for i, k in _BOX_SIDES:
                seg = self._clip_segment_front(corners[i], corners[k])
                if seg is None:
                    continue
                pa = self._world_to_pixel(seg[0])
                pb = self._world_to_pixel(seg[1])
                if pa is not None and pb is not None:
                    painter.drawLine(QPointF(*pa), QPointF(*pb))
                    for p in (pa, pb):
                        if top is None or p[1] < top[1]:
                            top = p
            if broken and top is not None:
                text = cloud.status_text()
                if text:
                    painter.drawText(QPointF(top[0] + 4, top[1] - 6), text)


def _broken_link(cloud) -> bool:
    """A linked cloud whose file could not be opened (not while it is
    being looked for, nor once it is open)."""
    return bool(getattr(cloud, "streamed", False)) and cloud.status not in (
        "ready", "pending")


def _segment_distance(px: float, py: float, a, b) -> float:
    """Pixels from ``(px, py)`` to the segment ``a``–``b``."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    span = dx * dx + dy * dy
    t = 0.0 if span <= 0 else max(0.0, min(1.0, ((px - ax) * dx
                                                 + (py - ay) * dy) / span))
    cx, cy = ax + t * dx, ay + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5
