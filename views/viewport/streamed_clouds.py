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

EXPORTS
    A picture ``render_image`` draws (``_export_size`` set) selects for
    ITS size, camera and cut into a selection of its own — the view's on
    screen, its request to the loader and what its snap searches are left
    as they were, and so is any other picture's. Whether it asks the
    loader for the rest — under its own owner, at which priority — and
    whether the picture waits for it, is the policy ``render_image``'s
    ``linked`` gives (``views.viewport.export_detail``); with none it
    draws what memory holds and asks for nothing. A picture that waits (an
    export's) selects within ``CopcLoader.export_points`` — the same
    budget each time it is drawn again after a wait, so its selection is
    the same; marked ``clamped`` when what the others pin held it below
    what its pixels want and that left nodes out — and sends every
    selected node in memory to the GPU in that one frame: there is no next
    frame; one on screen (a sheet's frame in the composer) within
    ``CopcLoader.preview_budget``, sending at a view's pace.
"""
from __future__ import annotations

import itertools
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
    ``waiting`` says another frame is wanted. ``points`` ``None``: no
    limit — an exported picture's, which has no next frame to send the
    rest in."""

    __slots__ = ("left", "sent", "waiting")

    def __init__(self, points) -> None:
        self.left = (float("inf") if points is None
                     else int(points) * _POINT_BYTES)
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


def boxes_near(corners, m, width, height, px, py, radius,
               planes=None) -> np.ndarray:
    """Indices (ascending) of the boxes ``corners`` (``(K, 8, 3)``, each
    box's eight corners) that can hold a point the snap would take: their
    projection by ``m`` comes within ``radius`` pixels of the cursor — a
    box across the eye's plane does, one wholly behind it does not — and
    no plane of ``planes`` (``(k, 4)``, kept where ``n·p + d >= 0``) has it
    wholly on its hidden side. All boxes at once: a few hundred nodes take
    some tens of microseconds."""
    corners = np.asarray(corners, dtype=np.float64).reshape(-1, 8, 3)
    if not len(corners):
        return np.empty(0, dtype=np.int64)
    m = np.asarray(m, dtype=np.float64)
    x, y, w = np.moveaxis(corners @ m[(0, 1, 3), :3].T + m[(0, 1, 3), 3],
                          -1, 0)
    front = w > 1e-6
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        sx = (x / w * 0.5 + 0.5) * width
        sy = (1.0 - (y / w * 0.5 + 0.5)) * height
    r = radius + 1.0
    hit = ((sx.min(axis=1) <= px + r) & (sx.max(axis=1) >= px - r)
           & (sy.min(axis=1) <= py + r) & (sy.max(axis=1) >= py - r))
    hit = np.where(front.all(axis=1), hit, front.any(axis=1))
    if planes is not None and len(planes):
        rows = np.asarray(planes, dtype=np.float64).reshape(-1, 4)
        # A plane is linear: over a box its most is at a corner. The grace
        # beyond the points' own (1e-6) only keeps rounding on the safe side.
        side = corners @ rows[:, :3].T + rows[:, 3]          # (K, 8, k)
        hit &= (side.max(axis=1) >= -1e-5).all(axis=1)
    return np.flatnonzero(hit)


def pick_matrix(px, py, width, height, half) -> np.ndarray:
    """``gluPickMatrix``: the ``(4, 4)`` row-major matrix that, applied
    after a projection (``pick @ mvp``), stretches the window of ``±half``
    pixels about the cursor ``(px, py)`` of a ``width × height`` view
    (pixels from the top left) over the whole clip square — what a
    selection made through it sees is what that window sees, as many
    pixels across as it has."""
    sx = 2.0 * half / width
    sy = 2.0 * half / height
    cx = 2.0 * px / width - 1.0
    cy = 1.0 - 2.0 * py / height
    return np.array([[1.0 / sx, 0.0, 0.0, -cx / sx],
                     [0.0, 1.0 / sy, 0.0, -cy / sy],
                     [0.0, 0.0, 1.0, 0.0],
                     [0.0, 0.0, 0.0, 1.0]], dtype=np.float64)


def select_for_cursor(cloud, m, size_px, planes):
    """``(nodes int64, spacing_px float32)``: the nodes of ``cloud`` under
    the cursor, down to its finest (``CopcReader.select_nodes`` through
    ``m``, the cursor window's :func:`pick_matrix` · the cloud's own mvp,
    ``size_px`` device pixels square), at most :data:`CURSOR_POINTS`
    points, coarse first — or ``None`` for a reader that cannot select."""
    select = getattr(cloud.reader, "select_nodes", None)
    if select is None:
        return None
    survey = (None if cloud.offset is None
              else tuple(float(v) for v in cloud.offset))
    nodes, spacing = select(
        np.ascontiguousarray(m, dtype=np.float64).reshape(16),
        float(size_px), float(size_px), survey_offset=survey,
        planes=planes if len(planes) else None,
        point_budget=int(CURSOR_POINTS),
        min_spacing_px=float(CURSOR_MIN_SPACING_PX))
    return (np.asarray(nodes, dtype=np.int64),
            np.asarray(spacing, dtype=np.float32))


# ---- The nodes under the cursor ---------------------------------------------

#: The window the cursor's nodes are picked for: this many (widget) pixels
#: each way from the cursor — twice the snap's reach, so a hand that drifts
#: by up to the other half stays inside it and asks for nothing new.
CURSOR_WINDOW_PX = 16.0
#: Points the cursor's nodes may hold together. Over the 20 M-point sample
#: (``scripts``' terrain, nodes of ≤ 15 000 points) a 32-pixel window
#: reaches the finest level with some 150 000 even in the whole-site view.
CURSOR_POINTS = 500_000
#: How fine the cursor's nodes go: a twentieth of a pixel — down to the
#: file's own points wherever they are not packed twenty to a pixel.
CURSOR_MIN_SPACING_PX = 0.05
#: Added to the cursor's nodes' priorities (``node_priorities``, which
#: never pass a few dozen): decoded before any view's.
CURSOR_PRIORITY = 1e6
#: Milliseconds the cursor must rest within one window before its nodes
#: are asked for. A sweep across the view leaves a 32-pixel window every
#: mouse event or two (8–16 ms) and asks for nothing; a hand settling on a
#: target stays put far longer than this. 60 ms is well under the ~100 ms
#: past which a wait is noticed, and over four events of a 60–125 Hz mouse
#: — the snap reaches full resolution some 60 ms plus one decode after the
#: hand stops.
CURSOR_DELAY_MS = 60
#: Metres a linked cloud's box (its file header's) is taken wider when
#: telling whether the cursor is over it: a header rounded to the file's
#: scale still holds every point.
BOX_PAD_M = 0.01


class _CursorOwner:
    """The loader's owner of one view's cursor request (``CopcLoader.want``
    takes it as it takes a view): shown while its view is, and told —
    ``update`` — when nodes it asked for come, which re-runs the view's
    snap. It draws nothing: ``draws`` keeps it out of the views sharing
    the GPU's budget (``CopcLoader.drawing_views``)."""

    draws = False

    def __init__(self, view) -> None:
        self._view = weakref.ref(view)

    def view(self):
        view = self._view()
        if view is None or not isValid(view):
            return None
        return view

    def isVisible(self) -> bool:  # noqa: N802 — as a view's
        view = self.view()
        return view is not None and _shown(view)

    def update(self) -> None:
        view = self.view()
        if view is not None:
            view._cursor_nodes_came()


class _Cursor:
    """A view's request for the nodes under its cursor.

    ``pending``: what the timer will do — ``("want", key, clouds)`` (weak
    references) or ``("release",)`` — and ``spot`` where the cursor was
    when that began (the window it must stay in); ``last`` the cursor's
    latest place. ``sent`` is where the request in the loader is centred,
    ``key`` what it was picked for (camera, size, cut, the clouds and their
    placement), ``nodes`` ``uid → [node]`` what it asked for; ``version``
    changes whenever what the snap searches does (a request, a delivery).
    ``resnaps`` counts the snaps a delivery re-ran (tests, measurements)."""

    __slots__ = ("owner", "timer", "resnap", "pending", "spot", "last",
                 "sent", "key", "nodes", "version", "resnaps", "sends")

    def __init__(self, view) -> None:
        from PySide6.QtCore import QObject, QTimer
        self.owner = _CursorOwner(view)
        parent = view if isinstance(view, QObject) else None
        self.timer = QTimer(parent)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(view._cursor_fire)
        self.resnap = QTimer(parent)
        self.resnap.setSingleShot(True)
        self.resnap.timeout.connect(view._cursor_resnap)
        self.pending = None
        self.spot = None
        self.last = None
        self.sent = None
        self.key = None
        self.nodes: dict = {}
        self.version = 0
        self.resnaps = 0
        self.sends = 0


#: Numbers a view's drawn list (``_Selection.drawn_gen``) each time it is
#: another: what the snap's search set was made from, without holding it.
_DRAWN_GEN = itertools.count(1)


class _SnapNodes:
    """What a view's snap searches of one linked cloud: ``index``, the
    nodes (the drawn ones and those under the cursor, resident, with
    points), and the corners of their boxes ``(K, 8, 3)`` — kept until what
    they come from changes (``key``).

    Node NUMBERS, never the nodes: their points are memory's to let go of
    (``NodeCache``, within its budget) — the search takes them from
    ``cloud.resident`` when it runs."""

    __slots__ = ("key", "index", "corners")

    def __init__(self, key, nodes) -> None:
        from georef.pointcloud import _CORNER_BITS
        self.key = key
        self.index = [n.index for n in nodes]
        if nodes:
            lo = np.array([n.lo for n in nodes], dtype=np.float64)
            hi = np.array([n.hi for n in nodes], dtype=np.float64)
            self.corners = np.where(_CORNER_BITS[None], hi[:, None, :],
                                    lo[:, None, :])
        else:
            self.corners = np.empty((0, 8, 3), dtype=np.float64)


class _Selection:
    """What a view draws of one linked cloud: the key it was picked for,
    ``select_nodes``' answer (``nodes``, ``spacing``), what of it the view
    keeps (``order``, a list, parents first; ``prio``, the loader's
    priorities), what was last sent to the loader (``sent``) and the nodes
    drawn in the last frame (``drawn``, their numbers: what a click and the
    snap search; ``drawn_rev``, the cloud's revision then; ``drawn_gen``,
    changed with the list)."""

    __slots__ = ("key", "nodes", "spacing", "order", "prio", "sent",
                 "drawn", "drawn_rev", "drawn_gen")

    def __init__(self) -> None:
        self.key = None
        self.nodes = np.empty(0, dtype=np.int64)
        self.spacing = np.empty(0, dtype=np.float32)
        self.order: list = []
        self.prio: list = []
        self.sent = None
        self.drawn = None
        self.drawn_rev = None
        self.drawn_gen = 0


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
    #: The picture ``render_image`` is drawing now — its selection and
    #: request (``export_detail._Picture``, of its ``linked``); ``None``
    #: between pictures and for one with no policy.
    _stream_export = None
    #: ``uid → _Selection`` of the pictures drawn with no policy.
    _stream_export_sel = None
    #: ``(mvp, cut planes)`` of this view's last frame on screen: a picture
    #: under the same camera pins its nodes again (``_as_on_screen``).
    _stream_screen = None
    #: This frame's :class:`UploadBudget`.
    _stream_upload = None
    #: The request for the nodes under the cursor (:class:`_Cursor`).
    _stream_cursor = None
    #: ``uid → _SnapNodes``: what the snap searches of each linked cloud.
    _stream_snap = None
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

    def _exporting(self) -> bool:
        """Whether this frame is a picture ``render_image`` draws."""
        return bool(getattr(self, "_export_size", None))

    def _frame_sels(self) -> dict:
        """``uid → _Selection`` of what this frame draws: the view's own,
        or, in a picture for an export, the picture's (see the module
        notes) — its own, or the one kept for pictures that ask nothing."""
        if not self._exporting():
            sels = self._stream_sel
            if sels is None:
                sels = self._stream_sel = {}
            return sels
        picture = self._stream_export
        if picture is not None:
            return picture.sels
        sels = self._stream_export_sel
        if sels is None:
            sels = self._stream_export_sel = {}
        return sels

    def _select_streamed(self, clouds, mvp) -> None:
        """Pick the nodes this view needs of each linked cloud among
        ``clouds`` (those it draws this frame), with ``mvp`` (a
        ``QMatrix4x4``, ``None`` without a camera), and ask the loader for
        them — ``select_nodes`` only for a cloud whose key changed (see the
        module notes). A cloud no longer drawn here is let go of.

        In a picture for an export, its own selection, budget and owner
        (see EXPORTS in the module notes); a picture with no policy asks
        for nothing."""
        from georef.copc_loader import budget, copc_loader
        from georef.pointcloud import local_planes
        stats = self._streamed_stats()
        stats["frames"] += 1
        stats["drawn_points"] = stats["drawn_nodes"] = 0
        export = self._exporting()
        picture = self._stream_export if export else None
        sels = self._frame_sels()
        # The loader's owner of the request: the view, or the picture.
        owner = (self if not export
                 else picture if getattr(picture, "asks", False) else None)
        waits = bool(getattr(picture, "waits", False))
        # Only a picture that waits sends all it draws at once: it has no
        # next frame. A preview goes at a view's pace.
        self._stream_upload = UploadBudget(
            None if waits else budget("UPLOAD_POINTS"))
        linked = [c for c in clouds
                  if getattr(c, "streamed", False) and c.ready]
        live = {c.uid for c in linked}
        gone = [uid for uid in sels if uid not in live]
        if not linked and not gone:
            return
        loader = copc_loader()
        cursor = None if export else self._stream_cursor
        for uid in gone:
            del sels[uid]
            if owner is not None:
                loader.release(owner, uid)
            if export:
                continue
            if self._stream_snap is not None:
                self._stream_snap.pop(uid, None)
            if cursor is not None and cursor.nodes.pop(uid, None) is not None:
                loader.release(cursor.owner, uid)
                cursor.version += 1
        if not linked:
            return
        loader.watch(self)
        width, height = self._stream_frame_size()
        base = None if mvp is None else _row_major(mvp)
        vecs = getattr(self, "_clip_vecs", None) or []
        rows = np.array([(v.x(), v.y(), v.z(), v.w()) for v in vecs],
                        dtype=np.float64).reshape(-1, 4)
        wanted = None
        if not export:
            points = loader.view_budget(self)
            self._stream_screen = (base, rows)
        elif picture is not None and not waits:
            points = loader.preview_budget(picture)
        elif picture is not None and picture.budget is not None:
            # Drawn again after its wait: the budget it waited for, so its
            # selection is the same (export_detail.ExportDetail.shoot).
            points, wanted = picture.budget, picture.wanted
        else:
            points, wanted = loader.export_points(
                self, width, height, owner,
                same=self._as_on_screen(base, rows))
            if picture is not None:
                picture.budget, picture.wanted = points, wanted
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
            if picture is not None and wanted is not None:
                from views.viewport.export_detail import CLAMP_REPORT
                if points < CLAMP_REPORT * wanted:
                    # Held well below what its pixels want (the others pin
                    # the rest): incomplete if that left out a node it
                    # needs.
                    picture.clamped = self._clamped(
                        picked, keep, base, rows, width, height, dpr,
                        wanted)
            for (cloud, sel), k in zip(picked, keep):
                order = sel.nodes[:k].tolist()
                prio = node_priorities(sel.spacing[:k])
                if owner is not None and owner is not self:
                    prio = picture.priorities(prio)  # an export's scale
                prio = prio.tolist()
                if order != sel.order or prio != sel.prio:
                    sel.order, sel.prio, sel.sent = order, prio, None
        if owner is None:
            return                      # a picture that asks for nothing
        if owner is not self:
            # Pinned from now on, before ``want`` trims memory: what it is
            # about to draw stays.
            picture.asking(loader)
        for cloud, sel in picked:
            # Sent again with the same nodes when the cloud's file changed
            # (the loader dropped the old one's) or memory let go of some
            # (this view hidden meanwhile: its selection was not pinned).
            if sel.sent != (cloud.revision, cloud.evictions):
                loader.want(owner, cloud, sel.order, sel.prio)
                sel.sent = (cloud.revision, cloud.evictions)

    def _as_on_screen(self, base, rows) -> bool:
        """Whether a picture is drawn under the camera and cut this view
        draws with on screen: its frustum the same within 2 % of the
        picture (one of another shape stretches the projection a little),
        so its nodes are the view's and finer ones (``CopcLoader.
        export_points``' ``same``)."""
        held = getattr(self, "_stream_screen", None)
        if held is None or base is None or held[0] is None:
            return False
        screen, cut = held
        if cut.shape != rows.shape or not np.allclose(cut, rows):
            return False
        ndc = np.array([(x, y, z, 1.0) for x in (-1.0, 1.0)
                        for y in (-1.0, 1.0) for z in (-0.5, 0.5)])
        try:
            world = ndc @ np.linalg.inv(screen).T
        except np.linalg.LinAlgError:
            return False
        clip = world @ np.asarray(base, dtype=np.float64).T
        w = clip[:, 3]
        if np.any(np.abs(world[:, 3]) < 1e-12) \
                or np.any(w * world[:, 3] <= 0):
            return False
        return bool(np.max(np.abs(clip[:, :2] / w[:, None] - ndc[:, :2]))
                    <= 0.02)

    def _clamped(self, picked, keep, base, rows, width, height, dpr,
                 wanted) -> bool:
        """Whether a picture held below the ``wanted`` points of its
        pixels left out nodes it needs: some cut away to share the budget
        between clouds, or more of a cloud selected with ``wanted``."""
        from georef.pointcloud import local_planes
        if any(k < len(sel.nodes) for (_c, sel), k in zip(picked, keep)):
            return True
        for cloud, sel in picked:
            m = base
            if m is not None and cloud.transformed:
                m = m @ np.asarray(cloud.xform, dtype=np.float64)
            planes = local_planes(rows, cloud.xform) if len(rows) else rows
            size = max(1.0, float(cloud.point_size)) * dpr
            try:
                more, _sp = select_for_view(cloud, m, width, height, planes,
                                            size, wanted)
            except Exception:  # noqa: BLE001 — a frame must never raise
                continue
            if len(more) > len(sel.nodes):
                return True
        return False

    # ---- Drawing -------------------------------------------------------------------
    def _draw_streamed_cloud(self, cloud, prog) -> None:
        """Draw ``cloud``'s selected nodes that are on the GPU, sending
        those that are not within the frame's budget, with the program
        bound and the cloud's uniforms set (see the module notes)."""
        sel = self._frame_sels().get(cloud.uid)
        if sel is None or not sel.order:
            return
        from georef.copc_loader import budget
        upload = self._stream_upload
        if upload is None:
            waits = self._exporting() and bool(
                getattr(self._stream_export, "waits", False))
            upload = self._stream_upload = UploadBudget(
                None if waits else budget("UPLOAD_POINTS"))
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
        drawn = [e["node"].index for e in entries]
        if drawn != sel.drawn or sel.drawn_rev != cloud.revision:
            # Numbered anew only when it changed: the snap's search set is
            # made again only then (``_streamed_search``).
            sel.drawn = drawn
            sel.drawn_rev = cloud.revision
            sel.drawn_gen = next(_DRAWN_GEN)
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
        self._stream_snap = None
        self._stream_export_sel = None
        if self._stream_sel:
            self._stream_sel = None
            from georef.copc_loader import copc_loader
            copc_loader().release(self)
        self._forget_cursor(now=True)

    def _discard_streamed(self, cloud) -> None:
        if self._stream_store is not None:
            self._stream_store.discard(cloud)

    # ---- The snap and the click ---------------------------------------------
    def _streamed_drawn(self, cloud) -> list:
        """The nodes of ``cloud`` this view drew in its last frame and
        memory still holds, or all its resident nodes when the view has
        drawn none of it yet."""
        sel = (self._stream_sel or {}).get(cloud.uid)
        resident = cloud.resident
        if sel is None or sel.drawn is None:
            return list(resident.values())
        if sel.drawn_rev != cloud.revision:
            return []                   # another file's: none drawn yet
        return [n for n in map(resident.get, sel.drawn) if n is not None]

    def _streamed_search(self, cloud) -> _SnapNodes:
        """What the snap and the click search of ``cloud`` here: the nodes
        :meth:`_streamed_drawn` gives and, beside them, those the cursor's
        request brought (:meth:`_track_cursor`) — snapped to, never drawn —
        with their boxes, made again only when one of these changed: the
        drawn list (its ``drawn_gen``, see :meth:`_draw_streamed_cloud`),
        the cursor's request or deliveries (its ``version``), the cloud's
        file, or what memory holds."""
        sel = (self._stream_sel or {}).get(cloud.uid)
        cursor = self._stream_cursor
        key = (cloud.revision, cloud.evictions, len(cloud.resident),
               None if cursor is None else cursor.version,
               None if sel is None or sel.drawn is None else sel.drawn_gen)
        cache = self._stream_snap
        if cache is None:
            cache = self._stream_snap = {}
        held = cache.get(cloud.uid)
        if held is not None and held.key == key:
            return held
        nodes = self._streamed_drawn(cloud)
        extra = () if cursor is None else cursor.nodes.get(cloud.uid, ())
        if extra:
            have = {n.index for n in nodes}
            resident = cloud.resident
            for index in extra:
                node = resident.get(index)
                if node is not None and index not in have:
                    have.add(index)
                    nodes.append(node)
        nodes = [n for n in nodes if n.count and n.lo is not None]
        held = cache[cloud.uid] = _SnapNodes(key, nodes)
        return held

    def _streamed_point_at(self, cloud, m, width, height, px, py, radius,
                           planes=None):
        """The point of ``cloud`` under the cursor, in the cloud's own
        frame (``(3,)`` float32), or ``None``: of the nodes
        :meth:`_streamed_search` gives, those whose box comes near the
        cursor (:func:`boxes_near`, all at once) are searched together by
        ``georef.pointcloud.nearest_screen_point_in`` — the embedded
        clouds' rule over all of them, the layer nearest the eye first.
        ``m`` projects the cloud's own frame (``mvp · xform``); ``planes``
        are the cut in that frame (``local_planes``). The hover's snap and
        the click both come here; nothing is decoded or waited for, and a
        node memory let go of since is simply not there."""
        from georef.pointcloud import nearest_screen_point_in
        search = self._streamed_search(cloud)
        if not search.index:
            return None
        near = boxes_near(search.corners, m, width, height, px, py, radius,
                          planes)
        if not len(near):
            return None
        resident = cloud.resident
        arrays = []
        for j in near:
            node = resident.get(search.index[j])
            if node is not None:
                arrays.append(node.positions)
        if not arrays:
            return None
        got = nearest_screen_point_in(arrays, m, width, height, px, py,
                                      radius, planes)
        if got is None:
            return None
        k, i = got
        return arrays[k][i]

    def _streamed_box_near(self, cloud, m, width, height, px, py, radius,
                           planes=None) -> bool:
        """Whether ``cloud``'s box (its file's, :data:`BOX_PAD_M` wider,
        through ``m``, kept by ``planes`` as :func:`boxes_near` keeps one)
        comes within ``radius`` pixels of the cursor: whether a rest there
        can bring it any point to snap to."""
        from georef.pointcloud import _CORNER_BITS
        lo, hi = cloud.bounds()
        if lo is None:
            return False
        lo = np.asarray(lo, dtype=np.float64) - BOX_PAD_M
        hi = np.asarray(hi, dtype=np.float64) + BOX_PAD_M
        corners = np.where(_CORNER_BITS, hi, lo)[None]
        return bool(len(boxes_near(corners, m, width, height, px, py,
                                   radius, planes)))

    # ---- The nodes under the cursor -----------------------------------------
    def _cursor_state(self) -> _Cursor:
        cursor = self._stream_cursor
        if cursor is None:
            cursor = self._stream_cursor = _Cursor(self)
        return cursor

    def _cursor_key(self, clouds, mvp, rows, width, height) -> tuple:
        """What the cursor's nodes depend on besides its place: the camera,
        the view's size, the cut, and each cloud's file and placement."""
        return (np.asarray(mvp, dtype=np.float64).tobytes(),
                np.asarray(rows, dtype=np.float64).tobytes(),
                float(width), float(height),
                tuple((c.uid, c.revision,
                       np.asarray(c.xform, dtype=np.float64).tobytes())
                      for c in clouds))

    def _track_cursor(self, px, py, clouds, mvp, rows, width, height) -> None:
        """The hover's snap searched the linked ``clouds`` with the cursor at
        ``(px, py)`` (``mvp``, the cut ``rows`` and the size it used): ask,
        once the cursor rests, for the finest nodes under it.

        Nothing is asked here — this runs on every mouse move — only a
        timer started: while the cursor stays within ``CURSOR_WINDOW_PX -
        SNAP_RADIUS_PX`` of where the request in the loader is centred, so
        that its snap circle stays inside the window asked for, nothing at
        all; when it leaves, :data:`CURSOR_DELAY_MS` once it has stayed that
        close to one spot (:meth:`_cursor_fire` then replaces the request).
        ``clouds`` are those whose box comes within the snap's reach
        (:meth:`_streamed_box_near`); with none, or the mouse not over the
        view (a snap run again by a key, the cursor elsewhere), the request
        is let go of."""
        from views.viewport.pointclouds import SNAP_RADIUS_PX
        linked = [c for c in clouds if c.ready
                  and getattr(c.reader, "select_nodes", None) is not None]
        if not linked or not _cursor_in(self):
            self._forget_cursor()
            return
        cursor = self._cursor_state()
        cursor.last = (float(px), float(py))
        key = self._cursor_key(linked, mvp, rows, width, height)
        slack = CURSOR_WINDOW_PX - SNAP_RADIUS_PX

        def within(spot):
            return (spot is not None and abs(px - spot[0]) <= slack
                    and abs(py - spot[1]) <= slack)

        if cursor.sent is not None and cursor.key == key \
                and within(cursor.sent):
            if cursor.pending is not None:
                cursor.pending = None   # back inside what was asked for
                cursor.timer.stop()
            return
        pending = cursor.pending
        if pending is not None and pending[0] == "want" \
                and pending[1] == key and within(cursor.spot):
            return                      # settling: the timer runs on
        cursor.pending = ("want", key, [weakref.ref(c) for c in linked])
        cursor.spot = cursor.last
        cursor.timer.start(CURSOR_DELAY_MS)

    def _forget_cursor(self, now: bool = False) -> None:
        """Let go of the cursor's request: from the hover (the snap off, no
        linked cloud to search) on the next turn of the event loop, never
        under the loader's lock in the mouse move itself; ``now`` when the
        cursor leaves the view, the tool changes, or the view goes."""
        cursor = self._stream_cursor
        if cursor is None:
            return
        if cursor.sent is None and not cursor.nodes:
            if cursor.pending is not None:
                cursor.pending = None
                _stop(cursor.timer)
            return
        if now:
            cursor.pending = None
            _stop(cursor.timer)
            self._release_cursor()
        elif cursor.pending != ("release",):
            cursor.pending = ("release",)
            cursor.timer.start(0)

    def _release_cursor(self) -> None:
        cursor = self._stream_cursor
        if cursor is None or (cursor.sent is None and not cursor.nodes):
            return
        from georef.copc_loader import copc_loader
        copc_loader().release(cursor.owner)
        cursor.nodes = {}
        cursor.sent = cursor.key = None
        cursor.version += 1

    def _cursor_fire(self) -> None:
        """The cursor rested (or the request is to go): ask the loader for
        the nodes under it, for each linked cloud the hover searched, under
        this view's cursor owner — replacing what it asked before, letting
        go of the clouds it no longer searches — at a priority above every
        view's (:data:`CURSOR_PRIORITY`).

        The nodes come through :func:`pick_matrix`: the window of
        ``±CURSOR_WINDOW_PX`` about the cursor stretched over the clip
        square, as many device pixels across as it has, so
        ``select_nodes`` refines in it as the view would there — down to
        :data:`CURSOR_MIN_SPACING_PX`, within :data:`CURSOR_POINTS`. Only
        the nodes this view does not draw are asked for: none (a window over
        a part with no finer node, or drawn at its finest already) is no
        request at all."""
        cursor = self._stream_cursor
        if cursor is None:
            return
        pending, cursor.pending = cursor.pending, None
        if pending is None:
            return
        if pending[0] == "release" or not _shown(self) \
                or not _cursor_in(self):
            self._release_cursor()
            return
        from core.section import cut_planes
        from georef.copc_loader import copc_loader
        from georef.pointcloud import local_planes
        from views.viewport.pointclouds import world_cut_rows
        scene_clouds = getattr(self.scene, "point_clouds", None) or ()
        clouds = [c for c in (ref() for ref in pending[2])
                  if c is not None and c.ready and c in scene_clouds]
        width, height = float(self.width()), float(self.height())
        if not clouds or width <= 0 or height <= 0 or cursor.last is None:
            self._release_cursor()
            return
        px, py = cursor.last
        mvp = self._np_mvp()
        rows = world_cut_rows(cut_planes(self.scene))
        try:
            dpr = float(self.devicePixelRatioF())
        except (AttributeError, RuntimeError):
            dpr = 1.0
        pick = pick_matrix(px, py, width, height, CURSOR_WINDOW_PX)
        size = 2.0 * CURSOR_WINDOW_PX * dpr
        loader = copc_loader()
        asked: dict = {}
        in_memory = False
        for cloud in clouds:
            m = mvp @ cloud.xform if cloud.transformed else mvp
            planes = local_planes(rows, cloud.xform) if len(rows) else rows
            try:
                got = select_for_cursor(cloud, pick @ m, size, planes)
            except Exception:  # noqa: BLE001 — the snap keeps what is drawn
                log.debug("Point cloud «%s»: cursor nodes not selected",
                          cloud.name, exc_info=True)
                continue
            if got is None:
                continue
            nodes, spacing = got
            drawn = {n.index for n in self._streamed_drawn(cloud)}
            fresh = [k for k, n in enumerate(nodes.tolist())
                     if n not in drawn]
            if not fresh:
                continue                # nothing finer than what is drawn
            nodes = nodes[fresh]
            prio = CURSOR_PRIORITY + node_priorities(spacing[fresh])
            loader.want(cursor.owner, cloud, nodes, prio)
            asked[cloud.uid] = [int(n) for n in nodes]
            if not in_memory:
                resident = cloud.resident
                in_memory = any(i in resident for i in asked[cloud.uid])
        for uid in cursor.nodes:
            if uid not in asked:
                loader.release(cursor.owner, uid)
        cursor.nodes = asked
        cursor.sent = (px, py)
        cursor.key = self._cursor_key(clouds, mvp, rows, width, height)
        cursor.version += 1
        cursor.sends += 1
        if in_memory:
            # Some were in memory already (another view's, or not let go
            # of yet): no delivery will tell, and they are not drawn here.
            self._cursor_nodes_came()

    def _cursor_nodes_came(self) -> None:
        """Nodes the cursor asked for came (the loader's delivery, on this
        thread): what the snap searches changed — and, the hand resting,
        no mouse move will come to show it, so the snap is run again with
        the cursor where it is, once for all that came in this turn of the
        event loop."""
        cursor = self._stream_cursor
        if cursor is None:
            return
        cursor.version += 1
        if not cursor.resnap.isActive():
            cursor.resnap.start(0)

    def _cursor_resnap(self) -> None:
        cursor = self._stream_cursor
        if cursor is None or cursor.sent is None or not _shown(self):
            return
        if getattr(self, "_last_pos", None) is not None \
                or getattr(self, "_box_active", False):
            return                      # a camera drag, a box: not a hover
        refresh = getattr(self, "_refresh_snap", None)
        if refresh is None:
            return
        cursor.resnaps += 1
        refresh()


def _shown(view) -> bool:
    """Whether ``view`` is shown (a stand-in without ``isVisible`` is)."""
    visible = getattr(view, "isVisible", None)
    try:
        return visible is None or bool(visible())
    except RuntimeError:
        return False                    # deleted meanwhile


def _cursor_in(view) -> bool:
    """Whether the mouse is over ``view`` (``QWidget.underMouse``, which
    its enter and leave keep; a stand-in without it says yes)."""
    under = getattr(view, "underMouse", None)
    try:
        return under is None or bool(under())
    except RuntimeError:
        return False                    # deleted meanwhile


def _stop(timer) -> None:
    """Stop ``timer``, unless it went with its view already (a late
    teardown)."""
    try:
        timer.stop()
    except RuntimeError:
        pass


def _counts(cloud, nodes) -> np.ndarray:
    """The points of each of ``nodes`` (the cloud's index)."""
    counts = cloud.counts
    if counts is None or not len(nodes):
        return np.zeros(len(nodes), dtype=np.int64)
    return np.asarray(counts, dtype=np.int64)[np.asarray(nodes, np.int64)]
