# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked point clouds in the viewport, node by node (#1920).

A linked COPC cloud (``georef.copc_cloud.LinkedPointCloud``) has no array
of points to send in one go: its decoded nodes arrive a batch at a time
from the loader's thread (``georef.copc_loader``) and, later, come and go
with what each view looks at. So each NODE gets a GL buffer of its own in
:class:`NodeBuffers` — the application's store, one per share group like
``CloudBuffers`` beside it, every view drawing from the same copy — laid
out ``[positions 12·n | RGBA 4·n]``: another colour mode writes the colour
block again and never the positions.

A view draws them all through ONE vertex array object of its own, pointed
at each node's buffer in turn (bind the buffer, point the two attributes,
draw): a VAO per node per view would be thousands of objects to make and
let go of as the nodes change. The program is the clouds' own
(``points.vert``) with the same uniforms, so the placement, the section cut
and the point size apply to a linked cloud exactly as to the others.

A node's buffer goes when its cloud's ``resident`` no longer holds that
very node — another file relocated in, the cloud's document closed — swept
in the frame, with a context of the group current, as the clouds' own
buffers are (``PointCloudMixin._sweep_cloud_gpu``).
"""
from __future__ import annotations

import weakref

import numpy as np
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGL import QOpenGLVertexArrayObject
from shiboken6 import getCppPointer, isValid

from views.viewport._support import GL_FLOAT
from views.viewport.pointclouds import (GL_POINTS, GL_UNSIGNED_BYTE,
                                        _destroy_buffers, _new_buffer,
                                        _with_group_current)


class NodeBuffers:
    """The resident nodes of the linked clouds on the GPU: ONE buffer a
    node, ``[positions | RGBA]``, for every view of the share group.

    An entry is ``{"cloud", "node", "buffer", "count", "paint"}``, keyed by
    the cloud's ``uid`` and the node's index; ``paint`` is what its colour
    block was written for (``LinkedPointCloud.paint``)."""

    def __init__(self, group=None) -> None:
        self.group = group
        self._entries: dict = {}          # (cloud uid, node index) → entry
        self._views = weakref.WeakSet()
        #: Buffers filled (``positions``: whole nodes sent; ``colours``:
        #: colour blocks written, a whole node's included) and bytes — what
        #: the tests count.
        self.sent = {"positions": 0, "colours": 0, "bytes": 0}

    def __len__(self) -> int:
        return len(self._entries)

    def holds(self, cloud, node=None) -> bool:
        """Whether ``cloud``'s node (any of its nodes) is on the GPU."""
        if node is not None:
            entry = self._entries.get((cloud.uid, node.index))
            return entry is not None and entry["node"] is node
        return any(e["cloud"] is cloud for e in self._entries.values())

    def bytes_held(self) -> int:
        return sum(16 * e["count"] for e in self._entries.values())

    def entry(self, cloud, node, view) -> dict:
        """``node``'s buffer, sent now if it is not there and its colours
        written again if the cloud's paint changed; ``view`` counted among
        the store's users. Needs a current context of the group."""
        self._views.add(view)
        key = (cloud.uid, node.index)
        entry = self._entries.get(key)
        if entry is not None and (entry["cloud"] is not cloud
                                  or entry["node"] is not node):
            self._release([self._entries.pop(key)])
            entry = None
        paint = cloud.paint()
        n = node.count
        if entry is None:
            rgba = node.colours(paint)
            data = np.empty(16 * n, dtype=np.uint8)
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
            self._flush()
            entry = {"cloud": cloud, "node": node, "buffer": buf,
                     "count": n, "paint": paint}
            self._entries[key] = entry
            self.sent["positions"] += 1
            self.sent["colours"] += 1
            self.sent["bytes"] += int(data.nbytes)
        elif entry["paint"] != paint:
            rgba = node.colours(paint)
            buf = entry["buffer"]
            buf.bind()
            buf.write(12 * n, rgba, int(rgba.nbytes))
            buf.release()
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

    def discard(self, cloud) -> None:
        """Free every node of ``cloud`` now (one could not be sent)."""
        gone = [k for k, e in self._entries.items() if e["cloud"] is cloud]
        if gone:
            self._release([self._entries.pop(k) for k in gone])

    def leave(self, view) -> None:
        """``view`` draws from here no more: what it alone held is freed."""
        self._views.discard(view)
        self.sweep()

    def sweep(self) -> None:
        """Free the nodes no cloud holds any more: of a cloud no view's
        scene holds (its document closed, the cloud removed), or no longer
        among its cloud's ``resident`` nodes (another file relocated in;
        later, a node let go for one nearer the eye)."""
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
            self._release([self._entries.pop(key) for key in gone])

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


class StreamedCloudMixin:
    """Linked clouds: their nodes on the GPU, drawn, and clicked."""

    #: The :class:`NodeBuffers` this view draws from, and its one VAO.
    _stream_store = None
    _stream_vao = None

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

    def _draw_streamed_cloud(self, cloud, prog) -> None:
        """Draw ``cloud``'s resident nodes with the program bound and the
        cloud's uniforms set; ask for its overview the first time it shows
        (``georef.copc_loader``), and for a frame when its nodes come."""
        from georef.copc_loader import copc_loader
        loader = copc_loader()
        loader.watch(self)
        loader.load_overview(cloud)
        nodes = [n for n in cloud.resident.values() if n.count]
        if not nodes:
            return
        store = self._node_buffers()
        gl = self._gl
        vao = self._streamed_vao(prog)
        vao.bind()
        try:
            for node in nodes:
                entry = store.entry(cloud, node, self)
                buf = entry["buffer"]
                buf.bind()
                prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, 12)
                prog.setAttributeBuffer(2, GL_UNSIGNED_BYTE, 12 * entry["count"],
                                        4, 4)
                gl.glDrawArrays(GL_POINTS, 0, entry["count"])
                buf.release()
        finally:
            vao.release()

    def _sweep_streamed_gpu(self) -> None:
        if self._stream_store is not None:
            self._stream_store.sweep()

    def _release_streamed_gpu(self) -> None:
        """This view draws no linked cloud any more (its context is going,
        its document closing): its VAO goes, and the nodes it alone held."""
        vao, self._stream_vao = self._stream_vao, None
        if vao is not None:
            try:
                vao.destroy()
            except RuntimeError:
                pass                    # its context is already gone
        store, self._stream_store = self._stream_store, None
        if store is not None:
            store.leave(self)

    def _discard_streamed(self, cloud) -> None:
        if self._stream_store is not None:
            self._stream_store.discard(cloud)

    # ---- The click ----------------------------------------------------------
    def _streamed_point_at(self, cloud, m, width, height, px, py, radius,
                           keep=None):
        """The point of ``cloud``'s resident nodes under the cursor, in the
        cloud's own frame (``(3,)`` float32), or ``None`` — only the nodes
        whose box comes near the cursor are searched. ``m`` projects the
        cloud's own frame (``mvp · xform``); of the points found, those
        nearest the eye win, as ``georef.pointcloud.nearest_screen_point``
        says."""
        from georef.pointcloud import nearest_screen_point
        found = []
        for node in cloud.resident.values():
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
