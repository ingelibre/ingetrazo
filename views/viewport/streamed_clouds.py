# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked point clouds in the viewport, node by node (#1920).

A linked COPC cloud (``georef.copc_cloud.LinkedPointCloud``) has no array
of points to send in one go: its nodes come and go with what each view
looks at.

WHICH NODES
    At the start of each frame a view picks, for every linked cloud it
    shows, the nodes its camera needs (``CopcReader.select_nodes``, in the
    Rust reader): boxes out of view or behind a section cut left out, coarse
    nodes before fine ones, none finer than the point size needs
    (:func:`min_spacing_px`), and no more points than its budget
    (``georef.copc_loader.CopcLoader.view_budget``; the clouds of one view
    share it, the nodes coarsest on screen first — :func:`share_budget`).
    That runs only when what it depends on changed — the camera and the
    cloud's placement, the framebuffer's size, the cut planes, the point
    size, the cloud's file, the budget — so a still view picks nothing. The
    pick is the view's request to the loader (``CopcLoader.want``, the view
    its owner): it replaces the view's last one.

WHAT IS DRAWN
    The selected nodes that are on the GPU, in the selection's order. A
    COPC octree is ADDITIVE — a node holds points its parent does not —
    and the selection holds every selected node's parents before it, so
    while a node is still being read (or waits its turn to be sent to the
    GPU) its nearest ancestor that is there is drawn already: the place is
    shown coarser, never empty.

THE GPU
    Each node gets a GL buffer of its own in :class:`NodeBuffers` — the
    application's store, one per share group like ``CloudBuffers`` beside
    it, every view drawing from the same copy — laid out ``[positions 12·n
    | RGBA 4·n]``: another colour mode, or a tilt that changes the
    elevation's ramp, writes the colour block again and never the
    positions. A frame sends at most ``UPLOAD_POINTS`` points (a colour
    block counting a quarter, the first node of a frame whatever its size)
    and asks for another frame while more waits, with one ``glFlush`` at
    the end; the GPU holds at most ``GPU_BYTES``, the least recently drawn
    let go of first and never what a shown view selects
    (:meth:`NodeBuffers.trim`). A node the memory cache lets go of
    (``georef.copc_loader.NodeCache``) leaves the GPU at the next frame.

A view draws them all through ONE vertex array object of its own, pointed
at each node's buffer in turn (bind the buffer, point the two attributes,
draw): a VAO per node per view would be thousands of objects to make and
let go of as the nodes change. The program is the clouds' own
(``points.vert``) with the same uniforms, so the placement, the section cut
and the point size apply to a linked cloud exactly as to the others.

A node's buffer goes when its cloud's ``resident`` no longer holds that
very node — let go of for memory, another file relocated in, the cloud's
document closed — swept in the frame, with a context of the group current,
as the clouds' own buffers are (``PointCloudMixin._sweep_cloud_gpu``).
"""
from __future__ import annotations

import logging
import time
import weakref

import numpy as np
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGL import QOpenGLVertexArrayObject
from shiboken6 import getCppPointer, isValid

from views.viewport._support import GL_FLOAT
from views.viewport.pointclouds import (GL_POINTS, GL_UNSIGNED_BYTE,
                                        _destroy_buffers, _new_buffer,
                                        _with_group_current)

log = logging.getLogger(__name__)

#: Bytes a point takes on the GPU (12 of position, 4 of colour).
_POINT_BYTES = 16


def min_spacing_px(point_size_px: float) -> float:
    """``select_nodes``' ``min_spacing_px`` for points drawn
    ``point_size_px`` device pixels wide: half the point size, and no less
    than one pixel.

    A node's spacing is how far apart its level's points fall on screen;
    a COPC level is sampled on a grid of that spacing, and the levels down
    to it together cover the surface about that densely. Refining stops at
    the first level whose spacing is under the minimum, so the finest level
    drawn lies between the minimum and twice it apart: with the point size
    itself as the minimum, points of that size would stand up to two
    widths apart — gaps a point wide; with half of it they stand at most
    one width apart and touch, the surface closed. Finer adds nothing a
    point that size can show (and under a pixel nothing at all), only
    points against the budget, which still bounds the count. In
    perspective the spacing is taken at the node's nearest corner, so the
    far part of a node is finer already — no margin needed beyond this."""
    return max(1.0, 0.5 * float(point_size_px))


def node_priorities(spacing) -> np.ndarray:
    """The loader's priority of each selected node, from its spacing on
    screen: ``log2`` of it in eighths of an octave — the same scale in
    every view, so what is coarsest on screen in ANY view is decoded first,
    and a camera creeping along does not shuffle the queue every frame.
    The first node — the root, which the whole file's colour ramps are
    taken from — comes before all."""
    sp = np.asarray(spacing, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        prio = np.round(np.log2(np.maximum(sp, 1e-6)) * 8.0) / 8.0
    if len(prio):
        prio[0] = np.inf
    return prio


def share_budget(parts, budget: int) -> list:
    """How many of each selection to keep so that together they hold at
    most ``budget`` points: ``parts`` is ``[(spacing (K,), counts (K,))]``,
    each most important first (as ``select_nodes`` gives them). The nodes
    coarsest on screen are kept first across all of them, each part's
    first (its root) always, and what is kept of each is a PREFIX of it —
    so its parents-first order holds."""
    if not parts:
        return []
    sps, owners, cnts = [], [], []
    for i, (spacing, counts) in enumerate(parts):
        sp = np.array(spacing, dtype=np.float64).reshape(-1)
        if len(sp):
            sp[0] = np.inf
            # Never growing: a stable sort keeps each part in its order.
            sp = np.minimum.accumulate(sp)
        sps.append(sp)
        owners.append(np.full(len(sp), i, dtype=np.int64))
        cnts.append(np.asarray(counts, dtype=np.int64).reshape(-1))
    sp = np.concatenate(sps)
    own = np.concatenate(owners)
    cnt = np.concatenate(cnts)
    order = np.argsort(-sp, kind="stable")
    over = np.nonzero(np.cumsum(cnt[order]) > budget)[0]
    stop = int(over[0]) if len(over) else len(order)
    kept = np.bincount(own[order[:stop]], minlength=len(parts))
    return [max(int(k), 1 if len(s) else 0) for k, s in zip(kept, sps)]


def select_for_view(cloud, m, width, height, planes, size_px: float,
                    point_budget: int):
    """``(nodes int64, spacing_px float32)``: the nodes of ``cloud`` a view
    needs, most important first (``CopcReader.select_nodes``). ``m``: the
    ROW-major ``(4, 4)`` mvp of the cloud's own frame (``mvp · xform``);
    ``planes``: ``(k, 4)`` cut planes in that frame; ``width``,
    ``height``: the framebuffer in device pixels.

    Without a camera (``m`` ``None``) or a reader that cannot select, the
    fixed overview: the coarsest whole levels (``LinkedPointCloud.
    overview``), coarsest first."""
    select = getattr(cloud.reader, "select_nodes", None)
    if m is None or select is None:
        nodes = np.asarray(cloud.overview, dtype=np.int64).reshape(-1)
        return nodes, np.arange(len(nodes), 0, -1).astype(np.float32)
    survey = (None if cloud.offset is None
              else tuple(float(v) for v in cloud.offset))
    nodes, spacing = select(
        np.ascontiguousarray(m, dtype=np.float64).reshape(16),
        float(width), float(height), survey_offset=survey,
        planes=planes if len(planes) else None,
        point_budget=int(point_budget),
        min_spacing_px=min_spacing_px(size_px))
    return (np.asarray(nodes, dtype=np.int64),
            np.asarray(spacing, dtype=np.float32))


class UploadBudget:
    """What one frame of a view may still send to the GPU, in bytes; the
    first send of the frame goes whatever its size (a node bigger than the
    budget is never stuck). Once one is refused, so is every other this
    frame — the nodes go in the selection's order, parents first — and
    ``waiting`` says another frame is wanted."""

    __slots__ = ("left", "sent", "waiting")

    def __init__(self, points: int) -> None:
        self.left = int(points) * _POINT_BYTES
        self.sent = 0
        self.waiting = False

    def take(self, nbytes: int) -> bool:
        if self.sent and nbytes > self.left:
            self.left = 0
            self.waiting = True
            return False
        self.left -= nbytes
        self.sent += nbytes
        return True


class NodeBuffers:
    """The resident nodes of the linked clouds on the GPU: ONE buffer a
    node, ``[positions | RGBA]``, for every view of the share group.

    An entry is ``{"cloud", "node", "buffer", "count", "paint", "used"}``,
    keyed by the cloud's ``uid`` and the node's index; ``paint`` is what
    its colour block was written for (``LinkedPointCloud.paint``), ``used``
    when a view last drew it."""

    def __init__(self, group=None) -> None:
        self.group = group
        self._entries: dict = {}          # (cloud uid, node index) → entry
        self._views = weakref.WeakSet()
        self._bytes = 0
        #: Buffers filled (``positions``: whole nodes sent; ``colours``:
        #: colour blocks written, a whole node's included), bytes, and
        #: buffers let go of for the budget — what the tests count.
        self.sent = {"positions": 0, "colours": 0, "bytes": 0}
        self.evicted = 0

    def __len__(self) -> int:
        return len(self._entries)

    def holds(self, cloud, node=None) -> bool:
        """Whether ``cloud``'s node (any of its nodes) is on the GPU."""
        if node is not None:
            entry = self._entries.get((cloud.uid, node.index))
            return entry is not None and entry["node"] is node
        return any(e["cloud"] is cloud for e in self._entries.values())

    def bytes_held(self) -> int:
        return self._bytes

    def entry(self, cloud, node, view, upload=None):
        """``node``'s buffer — sent now if it is not there, its colours
        written again if the cloud's paint changed — and ``view`` counted
        among the store's users. Needs a current context of the group.

        ``upload`` (an :class:`UploadBudget`) is what the frame may still
        send: a node it has no room for is not sent (``None`` is returned:
        not on the GPU yet), colours it has no room for stay as they were
        this frame. Without one, everything is sent and flushed at once."""
        self._views.add(view)
        key = (cloud.uid, node.index)
        entry = self._entries.get(key)
        if entry is not None and (entry["cloud"] is not cloud
                                  or entry["node"] is not node):
            self._release([self._pop(key)])
            entry = None
        paint = cloud.paint()
        n = node.count
        if entry is None:
            if upload is not None and not upload.take(_POINT_BYTES * n):
                return None
            rgba = node.colours(paint)
            data = np.empty(_POINT_BYTES * n, dtype=np.uint8)
            data[:12 * n] = node.positions.view(np.uint8).reshape(-1)
            data[12 * n:] = rgba.reshape(-1)
            buf = _new_buffer()
            try:
                buf.bind()
                buf.allocate(data, data.nbytes)
                buf.release()
            except Exception:
                _destroy_buffers([buf])
                raise
            if upload is None:
                self._flush()
            entry = {"cloud": cloud, "node": node, "buffer": buf,
                     "count": n, "paint": paint, "used": 0.0}
            self._entries[key] = entry
            self._bytes += _POINT_BYTES * n
            self.sent["positions"] += 1
            self.sent["colours"] += 1
            self.sent["bytes"] += int(data.nbytes)
        elif entry["paint"] != paint and (upload is None
                                          or upload.take(4 * n)):
            rgba = node.colours(paint)
            buf = entry["buffer"]
            buf.bind()
            buf.write(12 * n, rgba, int(rgba.nbytes))
            buf.release()
            if upload is None:
                self._flush()
            entry["paint"] = paint
            self.sent["colours"] += 1
            self.sent["bytes"] += int(rgba.nbytes)
        return entry

    @staticmethod
    def _flush() -> None:
        # Done before another context draws it (see CloudBuffers._send).
        ctx = QOpenGLContext.currentContext()
        if ctx is not None:
            ctx.functions().glFlush()

    def _pop(self, key) -> dict:
        entry = self._entries.pop(key)
        self._bytes -= _POINT_BYTES * entry["count"]
        return entry

    def discard(self, cloud) -> None:
        """Free every node of ``cloud`` now (one could not be sent)."""
        gone = [k for k, e in self._entries.items() if e["cloud"] is cloud]
        if gone:
            self._release([self._pop(k) for k in gone])

    def leave(self, view) -> None:
        """``view`` draws from here no more: what it alone held is freed."""
        self._views.discard(view)
        self.sweep()

    def sweep(self) -> None:
        """Free the nodes no cloud holds any more: of a cloud no view's
        scene holds (its document closed, the cloud removed), or no longer
        among its cloud's ``resident`` nodes (let go of for memory, another
        file relocated in)."""
        if not self._entries:
            return
        held = {}
        for view in list(self._views):
            if not isValid(view):
                self._views.discard(view)
                continue
            scene = getattr(view, "scene", None)
            for cloud in getattr(scene, "point_clouds", None) or ():
                if getattr(cloud, "streamed", False):
                    held[cloud.uid] = cloud
        gone = []
        for key, entry in self._entries.items():
            cloud = entry["cloud"]
            if held.get(key[0]) is not cloud \
                    or cloud.resident.get(key[1]) is not entry["node"]:
                gone.append(key)
        if gone:
            self._release([self._pop(key) for key in gone])

    def trim(self, limit: int, pinned) -> int:
        """Keep at most ``limit`` bytes on the GPU: the least recently
        drawn go first, never one ``pinned`` (``(uid, index)``: what a
        shown view selects now — a budget its views keep within, see
        ``CopcLoader.view_budget``). Their nodes stay in memory, sent again
        if wanted again. Returns how many went."""
        if self._bytes <= limit:
            return 0
        order = sorted((e["used"], key) for key, e in self._entries.items()
                       if key not in pinned)
        gone = []
        left = self._bytes
        for _used, key in order:
            if left <= limit:
                break
            left -= _POINT_BYTES * self._entries[key]["count"]
            gone.append(self._pop(key))
        if gone:
            self._release(gone)
            self.evicted += len(gone)
        return len(gone)

    def _release(self, entries) -> None:
        buffers = [e["buffer"] for e in entries]
        _with_group_current(self.group, lambda: _destroy_buffers(buffers))


#: ``NodeBuffers`` by the address of their share group.
_STORES: dict = {}


def node_buffers(context=None):
    """The :class:`NodeBuffers` of ``context``'s share group (the current
    context's when not given), made on first use; ``None`` without one."""
    ctx = context if context is not None else QOpenGLContext.currentContext()
    group = ctx.shareGroup() if ctx is not None else None
    if group is None:
        return None
    key = getCppPointer(group)[0]
    store = _STORES.get(key)
    if store is None:
        store = _STORES[key] = NodeBuffers(group)
        group.destroyed.connect(lambda *_a, k=key: _STORES.pop(k, None))
    return store


def _box_near(lo, hi, m, width, height, px, py, radius) -> bool:
    """Whether the box ``lo``..``hi`` (projected by ``m``) comes within
    ``radius`` pixels of the cursor; a box across the eye's plane does."""
    corners = np.array([[x, y, z] for x in (lo[0], hi[0])
                        for y in (lo[1], hi[1]) for z in (lo[2], hi[2])],
                       dtype=np.float64)
    clip = corners @ m[:, :3].T + m[:, 3]
    w = clip[:, 3]
    if (w <= 1e-6).all():
        return False                    # behind the eye
    if (w <= 1e-6).any():
        return True
    sx = (clip[:, 0] / w * 0.5 + 0.5) * width
    sy = (1.0 - (clip[:, 1] / w * 0.5 + 0.5)) * height
    r = radius + 1.0
    return bool(sx.min() <= px + r and sx.max() >= px - r
                and sy.min() <= py + r and sy.max() >= py - r)


class _Selection:
    """What a view draws of one linked cloud: the key it was picked for,
    ``select_nodes``' answer (``nodes``, ``spacing``), what of it the view
    keeps (``order``, a list, parents first; ``prio``, the loader's
    priorities), what was last sent to the loader (``sent``) and the nodes
    drawn in the last frame (``drawn``: what a click searches)."""

    __slots__ = ("key", "nodes", "spacing", "order", "prio", "sent",
                 "drawn")

    def __init__(self) -> None:
        self.key = None
        self.nodes = np.empty(0, dtype=np.int64)
        self.spacing = np.empty(0, dtype=np.float32)
        self.order: list = []
        self.prio: list = []
        self.sent = None
        self.drawn = None


def _row_major(mvp) -> np.ndarray:
    """A ``QMatrix4x4`` as a row-major ``(4, 4)`` float64 array (``data()``
    is column-major), as ``Viewport._np_mvp``."""
    return np.array(mvp.data(), dtype=np.float64).reshape(4, 4, order="F")


class StreamedCloudMixin:
    """Linked clouds: which nodes, on the GPU, drawn, and clicked."""

    #: The :class:`NodeBuffers` this view draws from, and its one VAO.
    _stream_store = None
    _stream_vao = None
    #: ``uid → _Selection``: what this view draws of each linked cloud.
    _stream_sel = None
    #: This frame's :class:`UploadBudget`.
    _stream_upload = None
    #: What this view did, for the tests and the measurements:
    #: ``selections`` (``select_nodes`` calls) and the seconds they took
    #: (``select_s``, ``select_max_s``); of the last frame, ``drawn_points``,
    #: ``drawn_nodes``, ``uploaded_points``, ``waiting``.
    stream_stats = None

    def _streamed_stats(self) -> dict:
        stats = self.stream_stats
        if stats is None:
            stats = self.stream_stats = {
                "frames": 0, "selections": 0, "select_s": 0.0,
                "select_max_s": 0.0, "drawn_points": 0, "drawn_nodes": 0,
                "uploaded_points": 0, "waiting": False}
        return stats

    def _node_buffers(self):
        """The store of this view's share group. Needs the context current."""
        store = node_buffers(self.context())
        held = self._stream_store
        if held is not store:
            if held is not None:
                held.leave(self)
            self._stream_store = store
        return store

    def _streamed_vao(self, prog):
        vao = self._stream_vao
        if vao is None:
            vao = QOpenGLVertexArrayObject(self)
            vao.create()
            vao.bind()
            prog.enableAttributeArray(0)
            prog.enableAttributeArray(2)
            vao.release()
            self._stream_vao = vao
        return vao

    # ---- Which nodes -----------------------------------------------------------
    def _stream_frame_size(self) -> tuple:
        """The framebuffer this frame draws into, in device pixels (an
        export's own size while one is drawn)."""
        export = getattr(self, "_export_size", None)
        if export:
            return int(export[0]), int(export[1])
        fb = getattr(self, "_fb_size", None)
        try:
            return fb() if fb is not None else (0, 0)
        except (AttributeError, RuntimeError):
            return 0, 0

    def _select_streamed(self, clouds, mvp) -> None:
        """Pick the nodes this view needs of each linked cloud among
        ``clouds`` (those it draws this frame), with ``mvp`` (a
        ``QMatrix4x4``, ``None`` without a camera), and ask the loader for
        them — ``select_nodes`` only for a cloud whose key changed (see the
        module notes). A cloud no longer drawn here is let go of."""
        from georef.copc_loader import budget, copc_loader
        from georef.pointcloud import local_planes
        stats = self._streamed_stats()
        stats["frames"] += 1
        stats["drawn_points"] = stats["drawn_nodes"] = 0
        sels = self._stream_sel
        if sels is None:
            sels = self._stream_sel = {}
        self._stream_upload = UploadBudget(budget("UPLOAD_POINTS"))
        linked = [c for c in clouds
                  if getattr(c, "streamed", False) and c.ready]
        live = {c.uid for c in linked}
        gone = [uid for uid in sels if uid not in live]
        if not linked and not gone:
            return
        loader = copc_loader()
        for uid in gone:
            del sels[uid]
            loader.release(self, uid)
        if not linked:
            return
        loader.watch(self)
        points = loader.view_budget(self)
        base = None if mvp is None else _row_major(mvp)
        width, height = self._stream_frame_size()
        vecs = getattr(self, "_clip_vecs", None) or []
        rows = np.array([(v.x(), v.y(), v.z(), v.w()) for v in vecs],
                        dtype=np.float64).reshape(-1, 4)
        try:
            dpr = float(self.devicePixelRatioF())
        except (AttributeError, RuntimeError):
            dpr = 1.0
        picked = []
        changed = False
        for cloud in linked:
            sel = sels.get(cloud.uid)
            if sel is None:
                sel = sels[cloud.uid] = _Selection()
            picked.append((cloud, sel))
            size = max(1.0, float(cloud.point_size)) * dpr
            m = base
            if m is not None and cloud.transformed:
                m = m @ np.asarray(cloud.xform, dtype=np.float64)
            planes = local_planes(rows, cloud.xform) if len(rows) else rows
            key = (None if m is None else m.tobytes(), width, height,
                   planes.tobytes(), size, cloud.revision, points)
            if key == sel.key:
                continue
            sel.key = key
            changed = True
            t0 = time.perf_counter()
            try:
                sel.nodes, sel.spacing = select_for_view(
                    cloud, m, width, height, planes, size, points)
            except Exception:  # noqa: BLE001 — a frame must never raise
                log.debug("Point cloud «%s»: nodes not selected", cloud.name,
                          exc_info=True)
            dt = time.perf_counter() - t0
            stats["selections"] += 1
            stats["select_s"] += dt
            stats["select_max_s"] = max(stats["select_max_s"], dt)
        if changed:
            if len(picked) == 1:
                keep = [len(picked[0][1].nodes)]
            else:
                keep = share_budget(
                    [(sel.spacing, _counts(cloud, sel.nodes))
                     for cloud, sel in picked], points)
            for (cloud, sel), k in zip(picked, keep):
                order = sel.nodes[:k].tolist()
                prio = node_priorities(sel.spacing[:k]).tolist()
                if order != sel.order or prio != sel.prio:
                    sel.order, sel.prio, sel.sent = order, prio, None
        for cloud, sel in picked:
            # Sent again with the same nodes when the cloud's file changed
            # (the loader dropped the old one's) or memory let go of some
            # (this view hidden meanwhile: its selection was not pinned).
            if sel.sent != (cloud.revision, cloud.evictions):
                loader.want(self, cloud, sel.order, sel.prio)
                sel.sent = (cloud.revision, cloud.evictions)

    # ---- Drawing -------------------------------------------------------------------
    def _draw_streamed_cloud(self, cloud, prog) -> None:
        """Draw ``cloud``'s selected nodes that are on the GPU, sending
        those that are not within the frame's budget, with the program
        bound and the cloud's uniforms set (see the module notes)."""
        sel = (self._stream_sel or {}).get(cloud.uid)
        if sel is None or not sel.order:
            return
        from georef.copc_loader import budget
        upload = self._stream_upload
        if upload is None:
            upload = self._stream_upload = UploadBudget(
                budget("UPLOAD_POINTS"))
        resident = cloud.resident
        store = self._node_buffers()
        now = time.monotonic()
        entries = []
        points = 0
        for index in sel.order:
            node = resident.get(index)
            if node is None or not node.count:
                continue
            node.used = now
            entry = store.entry(cloud, node, self, upload)
            if entry is None:
                continue                # next frame: its parents show it
            entry["used"] = now
            entries.append(entry)
            points += entry["count"]
        sel.drawn = [e["node"] for e in entries]
        stats = self._streamed_stats()
        stats["drawn_points"] += points
        stats["drawn_nodes"] += len(entries)
        if not entries:
            return
        gl = self._gl
        vao = self._streamed_vao(prog)
        vao.bind()
        try:
            for entry in entries:
                buf = entry["buffer"]
                buf.bind()
                prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, 12)
                prog.setAttributeBuffer(2, GL_UNSIGNED_BYTE, 12 * entry["count"],
                                        4, 4)
                gl.glDrawArrays(GL_POINTS, 0, entry["count"])
                buf.release()
        finally:
            vao.release()

    def _finish_streamed_frame(self) -> None:
        """After the clouds of a frame: one ``glFlush`` for what was sent,
        the GPU kept within its budget, and another frame asked for while
        nodes wait to be sent."""
        upload, self._stream_upload = self._stream_upload, None
        if upload is None:
            return
        stats = self._streamed_stats()
        stats["uploaded_points"] = upload.sent // _POINT_BYTES
        stats["waiting"] = upload.waiting
        if upload.sent:
            # Once, before another context draws them (CloudBuffers._send).
            ctx = QOpenGLContext.currentContext()
            if ctx is not None:
                ctx.functions().glFlush()
        store = self._stream_store
        if store is not None and store.bytes_held():
            from georef.copc_loader import budget, copc_loader
            limit = budget("GPU_BYTES")
            if store.bytes_held() > limit:
                store.trim(limit, copc_loader().pinned())
        if upload.waiting:
            self.update()

    def _sweep_streamed_gpu(self) -> None:
        if self._stream_store is not None:
            self._stream_store.sweep()

    def _release_streamed_gpu(self) -> None:
        """This view draws no linked cloud any more (its context is going,
        its document closing): its VAO goes, the nodes it alone held, and
        its requests to the loader."""
        vao, self._stream_vao = self._stream_vao, None
        if vao is not None:
            try:
                vao.destroy()
            except RuntimeError:
                pass                    # its context is already gone
        store, self._stream_store = self._stream_store, None
        if store is not None:
            store.leave(self)
        if self._stream_sel:
            self._stream_sel = None
            from georef.copc_loader import copc_loader
            copc_loader().release(self)

    def _discard_streamed(self, cloud) -> None:
        if self._stream_store is not None:
            self._stream_store.discard(cloud)

    # ---- The click ----------------------------------------------------------
    def _streamed_drawn(self, cloud) -> list:
        """The nodes of ``cloud`` this view drew in its last frame and
        still holds — what a click searches — or all its resident nodes
        when the view has drawn none of it yet."""
        sel = (self._stream_sel or {}).get(cloud.uid)
        if sel is None or sel.drawn is None:
            return list(cloud.resident.values())
        resident = cloud.resident
        return [n for n in sel.drawn if resident.get(n.index) is n]

    def _streamed_point_at(self, cloud, m, width, height, px, py, radius,
                           keep=None):
        """The point of ``cloud``'s drawn nodes under the cursor, in the
        cloud's own frame (``(3,)`` float32), or ``None`` — only the nodes
        whose box comes near the cursor are searched. ``m`` projects the
        cloud's own frame (``mvp · xform``); of the points found, those
        nearest the eye win, as ``georef.pointcloud.nearest_screen_point``
        says."""
        from georef.pointcloud import nearest_screen_point
        found = []
        for node in self._streamed_drawn(cloud):
            if not node.count or node.lo is None:
                continue
            if not _box_near(node.lo, node.hi, m, width, height, px, py,
                             radius):
                continue
            i = nearest_screen_point(node.positions, m, width, height, px,
                                     py, radius, keep=keep)
            if i is None:
                continue
            p = node.positions[i]
            clip = m @ np.array([p[0], p[1], p[2], 1.0], dtype=np.float64)
            sx = (clip[0] / clip[3] * 0.5 + 0.5) * width
            sy = (1.0 - (clip[1] / clip[3] * 0.5 + 0.5)) * height
            found.append((float(clip[3]), (sx - px) ** 2 + (sy - py) ** 2, p))
        if not found:
            return None
        nearest = min(f[0] for f in found)
        front = [f for f in found if f[0] <= nearest * 1.03 + 0.02]
        return min(front, key=lambda f: f[1])[2]


def _counts(cloud, nodes) -> np.ndarray:
    """The points of each of ``nodes`` (the cloud's index)."""
    counts = cloud.counts
    if counts is None or not len(nodes):
        return np.zeros(len(nodes), dtype=np.int64)
    return np.asarray(counts, dtype=np.int64)[np.asarray(nodes, np.int64)]
