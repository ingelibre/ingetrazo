# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The linked point clouds' reading thread and their memory (#1920): one of
each for the whole application, so the window never waits for a COPC file
and a few hundred million points never fill the computer.

Two kinds of work reach the thread, both handed over on the UI thread and
answered there:

* **Looking for a linked file** (:meth:`CopcLoader.resolve`), after a
  document opens: is it where the link says, can it be read, open it and
  read its octree index — on a slow or absent drive, seconds. The answer
  comes back as one status per cloud (``georef.copc_cloud.find_link``),
  and once the whole document's are in, the window is told with one
  message (``done``).
* **Decoding nodes** (:meth:`CopcLoader.want`). Each VIEW picks the nodes
  of a cloud its camera needs (``CopcReader.select_nodes``, in
  ``views.viewport.streamed_clouds``) and asks for them under its own name
  — the ``owner`` — and a new request of the same owner REPLACES its last
  one: nodes no view wants any more are dropped before they are decoded.
  The same node wanted by several views is decoded once, at the highest
  priority any of them gave it — the priority is how far apart the node
  puts its points on screen, so what is coarsest on screen comes first,
  whichever view it is in. A view's cursor, once it rests over a linked
  cloud, asks under an owner of its own for the finest nodes under it, at
  a priority above every view's: snapped to, never drawn
  (``streamed_clouds._CursorOwner``). Nodes are decoded a batch at a time
  (:data:`MAX_BATCH_NODES` nodes or :data:`MAX_BATCH_POINTS` points of one
  cloud, highest priority first) by ``decode_many(errors="return")``, in
  parallel inside the Rust reader: a node that cannot be read (a damaged
  chunk) is set aside for good — the cloud's ``bad_nodes``, never asked
  for again — and the rest of its batch comes. They are coloured on this
  thread for the colour mode of the moment, over the WHOLE file's ramps
  (taken from the root, which every selection puts first), and handed to
  the UI thread, which puts them in the cloud's ``resident`` nodes and
  asks for a frame of the views whose selection holds them — of those
  only.

MEMORY
    Every decoded node is counted in one cache (:class:`NodeCache`), and
    the GPU holds a part of them (``streamed_clouds.NodeBuffers``), each
    with its budget: when a delivery takes the nodes past
    :data:`RAM_BYTES` — or a view selects anew while past it, pins having
    held it there — nodes are let go of: first those of no open
    document (a cloud removed, also while its removal waits in the undo
    stack; another file relocated in; a closed document's go at once),
    then the least recently drawn. What any shown view selects now is
    never let go of. A node let go of here leaves the GPU at the next
    frame. The GPU's own budget (:data:`GPU_BYTES`) is kept by the views,
    the same way, as they draw.

    What is pinned is never let go of, so it must fit both budgets
    itself — every view's selection, its cursor's, the composer's frames
    on screen and an export's pictures together (:meth:`CopcLoader.
    pin_points`): each owner selects within what the others pin
    (:meth:`CopcLoader.room`). A selection always holds its cloud's root,
    whatever its budget, and an export's picture a view's share
    (:meth:`CopcLoader.export_points`): one share past the budgets at
    most, while the export lasts.

BUDGETS
    Module constants; each can be set with a QSettings key, read once a run
    (:func:`budget`):

    ======================  =====================================  =========
    constant                QSettings key                          unit
    ======================  =====================================  =========
    :data:`DRAW_POINTS`     ``pointcloud/stream_view_points``      points
    :data:`RAM_BYTES`       ``pointcloud/stream_ram_mb``           MB (10⁶)
    :data:`GPU_BYTES`       ``pointcloud/stream_gpu_mb``           MB (10⁶)
    :data:`UPLOAD_POINTS`   ``pointcloud/stream_upload_points``    points
    :data:`EXPORT_POINTS`   ``pointcloud/stream_export_points``    points
    ======================  =====================================  =========

The answers travel as queued Qt signals to BOUND METHODS of the loader, an
object of the UI thread: a lambda has no receiver to be queued to, and Qt
would run it on this thread (see ``MainWindow._load_photomesh_threaded``).
The decoded batches wait in a list the signal only points at: an export
waiting for some takes them in itself, with no event loop
(:meth:`CopcLoader.deliver_pending`).

Nothing here holds a cloud or a view alive: a closed document's clouds go,
and their requests, nodes and open files with them; a view that goes takes
its requests along.
"""
from __future__ import annotations

import heapq
import itertools
import logging
import math
import threading
import time
import weakref

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal

log = logging.getLogger(__name__)

#: A batch: at most this many nodes…
MAX_BATCH_NODES = 8
#: …or this many points, of one cloud (a node bigger than that goes alone).
MAX_BATCH_POINTS = 1_000_000

# ---- Budgets ----------------------------------------------------------------

#: Points one view draws at most, all its linked clouds together — the
#: ``point_budget`` of its selections. Less while several views draw linked
#: clouds: what they draw together must fit :data:`GPU_BYTES`
#: (:meth:`CopcLoader.view_budget`).
DRAW_POINTS = 3_000_000
#: Bytes of decoded nodes held in memory, all clouds together — some 20 a
#: point (positions 12, colours 3 + RGBA 4, intensity 4): 16 M points.
RAM_BYTES = 320_000_000
#: Bytes of nodes held on the GPU, a subset of those in memory — 16 a point
#: (positions 12, RGBA 4): 10 M points.
GPU_BYTES = 160_000_000
#: Points a view sends to the GPU in one frame at most (the first node of a
#: frame goes whatever its size); the rest waits for the next frame, which
#: the view asks for at once — as the base map's tiles do (``GeoMixin.
#: _TEX_PER_FRAME``). A colour block written again counts a quarter.
UPLOAD_POINTS = 1_000_000
#: Points an EXPORTED picture draws at most (``render_image``: a file, a
#: sheet, a 360° face, a video frame — :meth:`CopcLoader.export_points`).
#: A close view of the 20 M-point sample needs 7.5–10.6 M points at 4000 ×
#: 3000 for every level its point size can show, against some 3 M in a
#: 1600 × 1000 window: 8 M is 2.7 times the screen's, 128 MB on the GPU
#: (of :data:`GPU_BYTES`' 160) and some 185 MB in memory (of
#: :data:`RAM_BYTES`' 320), read from nothing in under a second at the
#: reader's ~10 M points a second. With the view drawing its 3 M on screen
#: beside it the GPU's budget leaves the picture 7 M.
EXPORT_POINTS = 8_000_000
#: What a point takes on the GPU: 12 bytes of position, 4 of colour.
GPU_POINT_BYTES = 16
#: What a decoded point takes in memory at most: 12 bytes of position, 3
#: of colour, 4 of RGBA, 4 of intensity (``CopcNode.nbytes``) — what the
#: points memory holds are counted at until some are decoded
#: (:meth:`CopcLoader.pin_points`).
RAM_POINT_BYTES = 23

#: The QSettings keys that set the budgets, and what one unit of each is.
BUDGET_KEYS = {
    "DRAW_POINTS": ("pointcloud/stream_view_points", 1),
    "RAM_BYTES": ("pointcloud/stream_ram_mb", 1_000_000),
    "GPU_BYTES": ("pointcloud/stream_gpu_mb", 1_000_000),
    "UPLOAD_POINTS": ("pointcloud/stream_upload_points", 1),
    "EXPORT_POINTS": ("pointcloud/stream_export_points", 1),
}
_OVERRIDES = None


def budget(name: str) -> int:
    """The budget ``name`` (a constant above): its QSettings key's value
    when one is set — read once a run, see :func:`reload_budgets` — else
    the constant."""
    global _OVERRIDES
    if _OVERRIDES is None:
        _OVERRIDES = _read_overrides()
    value = _OVERRIDES.get(name)
    return int(globals()[name]) if value is None else value


def reload_budgets() -> None:
    """Read the QSettings keys again at the next :func:`budget`."""
    global _OVERRIDES
    _OVERRIDES = None


def _read_overrides() -> dict:
    out: dict = {}
    try:
        from PySide6.QtCore import QSettings
        settings = QSettings()
    except Exception:  # noqa: BLE001 — no settings: the constants
        return out
    for name, (key, unit) in BUDGET_KEYS.items():
        raw = settings.value(key)
        if raw is None or raw == "":
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = float("nan")
        if not math.isfinite(value) or value <= 0:
            log.warning("Setting %s = %r ignored: not a positive number",
                        key, raw)
            continue
        out[name] = max(1, int(value * unit))
    return out


def _count(cloud, nodes) -> int:
    """The points of ``cloud``'s ``nodes`` (by its octree index)."""
    counts = getattr(cloud, "counts", None)
    if counts is None or not len(nodes):
        return 0
    try:
        counts = np.asarray(counts, dtype=np.int64).reshape(-1)
        idx = np.asarray(nodes, dtype=np.int64).reshape(-1)
        idx = idx[(idx >= 0) & (idx < len(counts))]
        return int(counts[idx].sum())
    except (TypeError, ValueError):
        return 0


# ---- What the thread is given and gives back -----------------------------------

class _Job:
    """What the thread needs of a cloud, taken on the UI thread: the open
    reader, the survey offset, the points of each node, the paint to
    colour with — never the cloud itself, which only the UI thread
    touches. ``ramp``: the sample the file's ramps are stretched over
    (``georef.copc_cloud.sample_of``), the cloud's once it has one, else
    the one this thread took from the first nodes it decoded — so a
    second batch decoded before the first is delivered is coloured over
    the same ramps."""

    __slots__ = ("uid", "revision", "cloud", "reader", "offset", "keys",
                 "counts", "paint", "spec", "ramp")

    def __init__(self, cloud, on_gone) -> None:
        self.uid = cloud.uid
        self.cloud = weakref.ref(cloud, on_gone)
        self.revision = None
        self.ramp = None
        self.refresh(cloud)

    def refresh(self, cloud) -> None:
        if self.revision != cloud.revision or cloud.ramp_sample is not None:
            self.ramp = cloud.ramp_sample
        self.revision = cloud.revision
        self.reader = cloud.reader
        self.offset = cloud.offset
        self.keys = cloud.keys
        self.counts = cloud.counts
        self.paint = cloud.paint()
        self.spec = cloud.paint_spec()

    def snapshot(self) -> "_Job":
        """A copy for one batch, taken under the lock: a Relocate that
        refreshes the job meanwhile changes nothing of the batch under way
        — its nodes come from the reader they were asked of, and are
        delivered as the revision they were asked for (then dropped)."""
        copy = object.__new__(_Job)
        for name in _Job.__slots__:
            setattr(copy, name, getattr(self, name))
        return copy

    def count_of(self, node: int) -> int:
        try:
            return int(self.counts[node])
        except (TypeError, IndexError):
            return 0

    def level_of(self, node: int) -> int:
        try:
            return int(self.keys[node][0])
        except (TypeError, IndexError):
            return 0


class _Delivery:
    """Decoded nodes of one cloud, on their way to the UI thread."""

    __slots__ = ("uid", "revision", "nodes", "bad", "sample", "error")

    def __init__(self, uid, revision, nodes, bad, sample, error) -> None:
        self.uid = uid
        self.revision = revision
        self.nodes = nodes
        self.bad = bad
        self.sample = sample
        self.error = error


class _Open:
    """A linked file to look for, and the answer once it is in."""

    __slots__ = ("cloud", "serial", "candidates", "doc_host", "batch",
                 "result")

    def __init__(self, cloud, batch) -> None:
        self.cloud = weakref.ref(cloud)
        self.serial = cloud.link_serial
        self.candidates = cloud.candidates()
        self.doc_host = cloud.doc_host
        self.batch = batch
        self.result = None


class _Batch:
    """The clouds of one :meth:`CopcLoader.resolve`, told together."""

    __slots__ = ("done", "left", "clouds")

    def __init__(self, done, count: int) -> None:
        self.done = done
        self.left = count
        self.clouds: list = []


def decode_batch(job: _Job, nodes: list):
    """Decode ``nodes`` of ``job``'s cloud (on the loader's thread):
    ``(CopcNode list, bad node set, ramp sample or None, error text)``.

    ``decode_many(errors="return")`` gives a node that cannot be read its
    error in its own slot: that node is set aside and the others come, so
    one damaged chunk never stalls the rest. What fails the whole call —
    the file gone, an index the reader does not know, the file's colours
    unreadable — sets the whole batch aside, said once in the log."""
    from georef.copc_cloud import CopcNode, paint_for, sample_of
    survey = None if job.offset is None else tuple(job.offset)
    bad: set = set()
    error = ""
    decoded: list = []
    try:
        out = job.reader.decode_many(list(nodes), survey_offset=survey,
                                     errors="return")
    except Exception as exc:  # noqa: BLE001 — CopcError, OSError, MemoryError
        error = str(exc) or type(exc).__name__
        bad.update(int(n) for n in nodes)
        out = []
    for node, got in zip(nodes, out):
        if isinstance(got, BaseException):
            bad.add(int(node))
            error = error or str(got) or type(got).__name__
            continue
        positions, colors, intensity, _cls = got
        decoded.append(CopcNode(node, job.level_of(node), positions, colors,
                                intensity))
    decoded.sort(key=lambda n: (n.level, n.index))
    sample = None
    if job.ramp is None:
        sample = sample_of(decoded)
        if sample is not None:
            job.ramp = sample           # the next batches' ramps too
    paint = job.paint
    if paint is None:
        mode, up = job.spec
        paint = paint_for(mode, up, job.ramp)
    for node in decoded:
        node.colours(paint)
    return decoded, bad, sample, error


# ---- Memory ------------------------------------------------------------------------

class NodeCache:
    """Every decoded node of the linked clouds, and which to let go of
    first (see the module notes): one for the application
    (:attr:`CopcLoader.cache`).

    A node is known by the dict that holds it — its cloud's ``resident``,
    or the same dict waiting in the undo stack after a Relocate
    (``LinkedPointCloud.link_state``) — and its index there; letting go of
    it takes it out of that dict. A cloud that is gone (its document
    closed) takes its nodes along at once (a weak reference's callback,
    which may run on any thread: hence the lock)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._held: dict = {}           # uid → {id(node): (home, index, node, bytes)}
        self._clouds: dict = {}         # uid → weakref to the cloud
        #: Bytes held, all clouds together…
        self.bytes = 0
        #: …and their points.
        self.points = 0
        #: Nodes let go of since the cache was made (tests, measurements).
        self.evicted = 0

    def __len__(self) -> int:
        with self._lock:
            return sum(len(held) for held in self._held.values())

    def add(self, cloud, nodes) -> None:
        """``nodes`` were put in ``cloud.resident``: count them."""
        home = cloud.resident
        uid = cloud.uid
        with self._lock:
            if self._clouds.get(uid) is None or self._clouds[uid]() is None:
                self._clouds[uid] = weakref.ref(cloud, self._gone(uid))
            held = self._held.setdefault(uid, {})
            for node in nodes:
                key = id(node)
                if key in held:
                    continue
                size = int(node.nbytes)
                held[key] = (home, node.index, node, size)
                self.bytes += size
                self.points += int(node.count)

    def bytes_of(self, cloud) -> int:
        with self._lock:
            return sum(e[3] for e in self._held.get(cloud.uid, {}).values())

    def _gone(self, uid):
        me = weakref.ref(self)

        def gone(_ref):
            cache = me()
            if cache is not None:
                cache._purge(uid)
        return gone

    def _purge(self, uid) -> None:
        with self._lock:
            self._clouds.pop(uid, None)
            held = self._held.pop(uid, None) or {}
            self.bytes -= sum(e[3] for e in held.values())
            self.points -= sum(int(e[2].count) for e in held.values())

    def evict(self, limit: int, pinned, open_uids) -> int:
        """Let go of nodes until at most ``limit`` bytes are held: first
        those of a cloud in no open document (not in ``open_uids``) or of
        a dict that is not their cloud's ``resident`` any more, then the
        least recently drawn (``CopcNode.used``) — never one ``pinned``
        (``(uid, index)`` pairs: what the shown views select) of a cloud
        on show. Returns how many went."""
        with self._lock:
            if self.bytes <= limit:
                return 0
            candidates = []
            # Over copies: a cloud collected meanwhile purges itself from
            # ``_held`` (its callback runs under this same lock).
            for uid, held in list(self._held.items()):
                ref = self._clouds.get(uid)
                cloud = ref() if ref is not None else None
                shown = cloud is not None and uid in open_uids
                for key, (home, index, node, _size) in list(held.items()):
                    current = (cloud is not None and home is cloud.resident
                               and home.get(index) is node)
                    if current and shown and (uid, index) in pinned:
                        continue
                    first = 1 if current and shown else 0
                    candidates.append((first, node.used, uid, key))
            cloud = None
            candidates.sort(key=lambda c: (c[0], c[1]))
            gone = 0
            for _first, _used, uid, key in candidates:
                if self.bytes <= limit:
                    break
                held = self._held.get(uid)
                entry = held.pop(key, None) if held is not None else None
                if entry is None:
                    continue                # purged with its cloud
                home, index, node, size = entry
                self.bytes -= size
                self.points -= int(node.count)
                if home.get(index) is node:
                    del home[index]
                    ref = self._clouds.get(uid)
                    cloud = ref() if ref is not None else None
                    if cloud is not None and home is cloud.resident:
                        cloud.evictions += 1
                gone += 1
            self.evicted += gone
            return gone


# ---- The loader ----------------------------------------------------------------------

class CopcLoader(QObject):
    """The reading thread and its queue (see the module notes). One for
    the application (:func:`copc_loader`), made on the UI thread."""

    #: A :class:`_Delivery` is in :attr:`_delivered`, from the thread.
    nodesReady = Signal()
    #: An :class:`_Open` answered, from the thread.
    linkFound = Signal(object)

    def __init__(self, parent=None, *, open_fn=None) -> None:
        super().__init__(parent)
        lock = threading.RLock()
        #: The thread's queue: woken for work to do.
        self._cv = threading.Condition(lock)
        #: The UI thread's: woken when a batch is decoded or the loader
        #: closes (:meth:`deliver_pending`).
        self._arrived = threading.Condition(lock)
        self._delivered: list = []            # _Delivery, decoded, not delivered
        self._heap: list = []                 # (-prio, seq, uid, rev, node)
        self._seq = itertools.count()
        self._jobs: dict = {}                 # uid → _Job
        self._requests: dict = {}             # (owner key, uid) → {node: prio}
        self._wanted: dict = {}               # (uid, rev, node) → prio
        self._inflight: set = set()           # (uid, rev, node)
        self._bad: set = set()                # (uid, rev, node): never again
        #: Each owner's whole selection, ``(owner key, uid) → frozenset``:
        #: what is pinned in memory, and whom a delivery repaints.
        self._selected: dict = {}
        #: The points of each of those selections, ``(owner key, uid) →
        #: points``: what each owner pins (:meth:`room`).
        self._selected_points: dict = {}
        self._owners: dict = {}               # owner key → weakref or str
        self._opens: list = []                # _Open, first in first out
        self._views = weakref.WeakSet()
        self._drawing = None                  # views drawing, last counted
        self._thread = None
        self._closed = False
        #: How the files are opened (``georef.copc_cloud.open_file``; the
        #: tests give a fake one).
        self._open_fn = open_fn
        #: The decoded nodes in memory (:class:`NodeCache`).
        self.cache = NodeCache()
        #: What was done since the loader was made — what the tests count.
        self.stats = {"batches": 0, "nodes": 0, "points": 0, "opened": 0,
                      "bad": 0}
        #: The threads the work ran on (the tests check it is not the UI's).
        self.threads: set = set()
        self.nodesReady.connect(self._take_delivered, Qt.QueuedConnection)
        self.linkFound.connect(self._found, Qt.QueuedConnection)

    # ---- Asked on the UI thread -----------------------------------------------
    def watch(self, view) -> None:
        """``view`` draws linked clouds: its scene is an open document
        (what :class:`NodeCache` keeps first), and a frame is asked of it
        when a cloud of its scene is found."""
        self._views.add(view)

    def resolve(self, clouds, done=None) -> list:
        """Look for the files of the linked ``clouds`` still ``pending``,
        on the thread. Without the Rust engine they are ``no_engine`` at
        once. ``done(clouds)`` is called on the UI thread when every one
        of them has its answer — at once when none had to be looked for.
        Returns the clouds looked for."""
        from georef.copc_cloud import NO_ENGINE, PENDING, engine
        todo = [c for c in clouds if getattr(c, "streamed", False)
                and c.status == PENDING]
        if not todo:
            if done is not None:
                done([])
            return []
        if self._open_fn is None and engine() is None:
            for cloud in todo:
                cloud.detach(NO_ENGINE, NO_ENGINE)
            if done is not None:
                done(todo)
            return todo
        batch = _Batch(done, len(todo))
        with self._cv:
            for cloud in todo:
                self._opens.append(_Open(cloud, batch))
            self._cv.notify()
        self._start()
        return todo

    def want(self, owner, cloud, nodes, prio=None) -> None:
        """``owner``'s selection of ``cloud``: ``nodes`` (indices into the
        cloud's octree index), most wanted first unless ``prio`` gives each
        one's priority (higher first). It replaces what ``owner`` selected
        before for this cloud. All of them are pinned in memory while the
        owner is shown; those the cloud does not hold yet, and that did not
        fail before, are asked for.

        ``owner`` is a view — held weakly: its requests go with it — or a
        name (a string)."""
        nodes = [int(n) for n in nodes]
        if prio is None:
            prio = [len(nodes) - i for i in range(len(nodes))]
        uid = cloud.uid
        resident = cloud.resident
        bad = cloud.bad_nodes
        wanted: dict = {}
        for node, p in zip(nodes, prio):
            if node in resident or node in bad:
                continue
            p = float(p)
            if wanted.get(node, -math.inf) < p:
                wanted[node] = p
        with self._cv:
            okey = self._owner_key(owner)
            job = self._jobs.get(uid)
            if job is None:
                job = self._jobs[uid] = _Job(cloud, self._gone_callback(uid))
            elif job.revision != cloud.revision:
                self._drop_locked(uid, keep_job=True)
                job.refresh(cloud)
            else:
                job.refresh(cloud)
            self._selected[(okey, uid)] = frozenset(nodes)
            self._selected_points[(okey, uid)] = _count(cloud, nodes)
            self._set_request_locked(okey, uid, job.revision, wanted,
                                     resident)
            self._cv.notify()
        self._start()
        # What the owner no longer selects is no longer pinned: memory
        # past its budget (pins held it there) is given back now.
        self.trim()

    def release(self, owner, cloud=None) -> None:
        """``owner`` no longer draws ``cloud`` (a cloud or its ``uid``;
        any cloud when ``None``): its selection is no longer pinned, and
        what it alone asked for is not decoded."""
        uid = getattr(cloud, "uid", cloud)
        with self._cv:
            okey = self._owner_key(owner, make=False)
            if okey is not None:
                self._release_locked(okey, uid)

    def forget(self, cloud) -> None:
        """Drop every request for ``cloud`` (it left the document for good)."""
        with self._cv:
            self._drop_locked(cloud.uid)

    def pending(self, cloud=None) -> int:
        """Nodes asked for and not delivered yet (of ``cloud``, or all)."""
        with self._cv:
            return sum(1 for (uid, _r, _n) in self._wanted
                       if cloud is None or uid == cloud.uid)

    def requested(self, cloud) -> dict:
        """``{node: priority}``: what is asked for of ``cloud`` now, the
        highest priority any owner gave each (the tests read it)."""
        with self._cv:
            return {n: p for (uid, _r, n), p in self._wanted.items()
                    if uid == cloud.uid}

    def busy(self) -> bool:
        """Whether anything is waiting or under way (the tests wait on it)."""
        with self._cv:
            return bool(self._wanted or self._opens or self._inflight)

    def deliver_pending(self, timeout: float = 0.0) -> int:
        """Deliver here, on the UI thread, the batches the thread has
        decoded — waiting ``timeout`` seconds at most for one while some
        are asked for or under way — as the queued signal would from the
        event loop: an export waits for its nodes with no event loop
        (``views.viewport.export_detail``). Returns how many."""
        end = time.monotonic() + max(0.0, float(timeout))
        with self._arrived:
            while not self._delivered and not self._closed \
                    and (self._wanted or self._inflight):
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._arrived.wait(left)
            batch, self._delivered = self._delivered, []
        for delivery in batch:
            self._deliver(delivery)
        return len(batch)

    def close(self, wait: float = 0.0) -> None:
        """Stop the thread (the application is closing; the tests)."""
        with self._cv:
            self._closed = True
            self._cv.notify_all()
            self._arrived.notify_all()
        thread = self._thread
        if wait and thread is not None:
            thread.join(wait)

    # ---- Who draws what ---------------------------------------------------------------
    def _owner_key(self, owner, make: bool = True):
        """The key ``owner``'s requests are filed under (under the lock):
        a name is its own key; a view, its ``id`` — held by a weak
        reference whose callback drops its requests when it goes."""
        if isinstance(owner, str):
            if make:
                self._owners[owner] = owner
            return owner
        key = id(owner)
        held = self._owners.get(key)
        if held is not None and not isinstance(held, str) \
                and held() is owner:
            return key
        if not make:
            return None
        me = weakref.ref(self)

        def gone(_ref, key=key):
            loader = me()
            if loader is not None:
                with loader._cv:
                    if loader._owners.get(key) is _ref:
                        loader._release_locked(key, None)
                        loader._owners.pop(key, None)

        self._owners[key] = weakref.ref(owner, gone)
        return key

    def _owner(self, okey):
        """The live owner of ``okey`` — a view that is shown, or a name —
        or ``None`` (gone, deleted, or hidden: not drawing)."""
        held = self._owners.get(okey)
        if held is None:
            return None
        if isinstance(held, str):
            return held
        owner = held()
        if owner is None:
            return None
        from shiboken6 import isValid
        try:
            if not isValid(owner):
                return None
            visible = getattr(owner, "isVisible", None)
            if visible is not None and not visible():
                return None
        except RuntimeError:
            return None
        return owner

    def pinned(self) -> set:
        """``(uid, node)`` of every node a live, shown owner selects now:
        never let go of, from memory or from the GPU."""
        out: set = set()
        with self._cv:
            selected = list(self._selected.items())
        for (okey, uid), nodes in selected:
            if nodes and self._owner(okey) is not None:
                out.update((uid, n) for n in nodes)
        return out

    def drawing_views(self) -> list:
        """The shown views that select nodes of a linked cloud now — not
        an owner that draws nothing (``draws`` false: a view's request for
        the nodes under its cursor, which it only snaps to)."""
        with self._cv:
            keys = {okey for (okey, _uid), nodes in self._selected.items()
                    if nodes and not isinstance(okey, str)}
        out = []
        for okey in keys:
            view = self._owner(okey)
            if view is not None and getattr(view, "draws", True):
                out.append(view)
        return out

    def pin_points(self) -> int:
        """Points that may be pinned at once, every owner together: what
        :data:`GPU_BYTES` holds, and :data:`RAM_BYTES` too — at what the
        decoded points take in memory now (19 bytes without intensity),
        :data:`RAM_POINT_BYTES` before any is."""
        cache = self.cache
        per = (cache.bytes / cache.points if cache.points > 0
               else float(RAM_POINT_BYTES))
        ram = int(budget("RAM_BYTES") / max(1.0, per))
        return max(1, min(budget("GPU_BYTES") // GPU_POINT_BYTES, ram))

    def room(self, owner=None, also=None) -> int:
        """The points ``owner`` may pin beside what every other live owner
        pins now — views, cursors, previews, an export's pictures: a node
        two of them pin counted twice, so the sum, never more than
        :meth:`pin_points`, is what they hold at most. ``also``: another
        owner left out too (an export's own view, whose nodes the picture
        pins again)."""
        with self._cv:
            mine = {self._owner_key(o, make=False)
                    for o in (owner, also) if o is not None}
            mine.discard(None)
            items = [(okey, pts) for (okey, _uid), pts
                     in self._selected_points.items()
                     if pts and okey not in mine]
        used = 0
        live: dict = {}
        for okey, pts in items:
            if okey not in live:
                live[okey] = self._owner(okey) is not None
            if live[okey]:
                used += pts
        return max(0, self.pin_points() - used)

    def _live_owners(self, kind) -> list:
        """The live owners selecting nodes now whose ``pin_kind`` is
        ``kind`` (``"preview"``: the composer's frames on screen)."""
        with self._cv:
            keys = {okey for (okey, _uid), nodes in self._selected.items()
                    if nodes and not isinstance(okey, str)}
        out = []
        for okey in keys:
            owner = self._owner(okey)
            if owner is not None and getattr(owner, "pin_kind", None) == kind:
                out.append(owner)
        return out

    def view_budget(self, view) -> int:
        """The points ``view`` may draw (its selections' ``point_budget``):
        :data:`DRAW_POINTS`, or less when several views draw linked clouds
        at once — an even share of :meth:`pin_points` each, the composer's
        frames on screen sharing one more, so that their selections, all
        pinned, fit it together; and never more than the others leave
        (:meth:`room`). When the count of views drawing changes, the
        others are asked for a frame to take their new share."""
        views = self.drawing_views()
        n = len(views) + (0 if any(v is view for v in views) else 1)
        slots = n + (1 if self._live_owners("preview") else 0)
        share = self.pin_points() // max(1, slots)
        if n != self._drawing:
            before, self._drawing = self._drawing, n
            if before is not None:
                for other in views:
                    if other is not view:
                        self._repaint(other)
        return max(1, min(budget("DRAW_POINTS"), share, self.room(view)))

    def preview_budget(self, owner) -> int:
        """The points a picture on screen that is no view — a sheet's frame
        in the composer, ``owner`` its request — may draw: the composer's
        frames share one view's part between them (as if one more view
        drew: what one frame drew before it asked for its own), evenly
        among those that ask now, and never more than the others leave
        (:meth:`room`)."""
        views = self.drawing_views()
        share = min(budget("DRAW_POINTS"),
                    self.pin_points() // (len(views) + 1))
        previews = self._live_owners("preview")
        n = len(previews) + (0 if any(p is owner for p in previews) else 1)
        return max(1, min(share // max(1, n), self.room(owner)))

    def export_points(self, view, width: int, height: int, owner=None,
                      same: bool = False) -> tuple:
        """``(points, wanted)``: the points a picture of ``view`` rendered
        ``width`` × ``height`` device pixels for an export may draw
        (``render_image``; ``owner``, its request — ``None`` for one that
        asks for nothing), and what its pixels want:

        * WANTED — the view's own share — what it draws on screen,
          :meth:`view_budget`'s — scaled by how many more pixels the
          picture has than the view's framebuffer (a picture as wide as
          the screen needs the screen's points; one twice as wide and tall,
          four times as many to be as dense), at most
          :data:`EXPORT_POINTS`, and never less than that share (a small
          picture costs no more for it: ``select_nodes`` goes no finer
          than its point size needs);
        * no more than what every other owner leaves (:meth:`room`): the
          views drawing linked clouds on screen, their cursors and the
          composer's frames keep what they pin meanwhile — the picture's
          own view too, under another camera (a sheet's frame, a 360°
          face), whose nodes on screen are others; under its own
          (``same``), the picture's nodes are the view's and finer ones,
          and the view's are left out of what is taken;
        * and never less than that share whatever the others pin: four
          views drawing their 2.5 M each left a picture nothing but the
          root (review). Pinned together they hold one share more than
          :meth:`pin_points` at most, for as long as the export lasts.

        Unlike :meth:`view_budget` it asks no view for a frame: an export
        is no view drawing."""
        views = self.drawing_views()
        # The view's share as if it drew on screen, whether it does or not.
        sharing = len(views) + (0 if any(v is view for v in views) else 1)
        share = max(1, min(budget("DRAW_POINTS"),
                           self.pin_points() // max(1, sharing)))
        try:
            vw, vh = view._fb_size()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            vw = vh = 0
        screen = float(vw) * float(vh)
        pixels = float(max(1, int(width))) * float(max(1, int(height)))
        scaled = share * pixels / screen if screen > 0 else float(share)
        wanted = int(max(share, min(budget("EXPORT_POINTS"), round(scaled))))
        room = self.room(owner, also=view if same else None)
        # The share's floor may pin up to one share more than pin_points
        # while the export lasts (accepted: the views keep theirs).
        return int(max(share, min(wanted, room))), wanted

    def export_budget(self, view, width: int, height: int, owner=None,
                      same: bool = False) -> int:
        """The points of :meth:`export_points`."""
        return self.export_points(view, width, height, owner, same)[0]

    def coming(self, cloud, nodes) -> set:
        """Of ``nodes`` of ``cloud``, those asked for and not delivered
        yet — what the thread will still decode, or has decoded (a node
        that failed included: its delivery makes it known bad): none of a
        cloud with no file open, none never asked for or known bad before
        (``want`` asks for neither), none once the loader is closed. An
        export waits for these, and for no other (``views.viewport.
        export_detail``)."""
        if getattr(cloud, "reader", None) is None:
            return set()
        uid, rev = cloud.uid, cloud.revision
        with self._cv:
            if self._closed:
                return set()
            job = self._jobs.get(uid)
            if job is None or job.revision != rev or job.reader is None:
                return set()
            return {int(n) for n in nodes
                    if (uid, rev, int(n)) in self._wanted}

    def open_uids(self) -> set:
        """The uids of the linked clouds of the open documents: those the
        scene of a watched view holds."""
        from shiboken6 import isValid
        out: set = set()
        for view in list(self._views):
            try:
                if not isValid(view):
                    self._views.discard(view)
                    continue
                scene = getattr(view, "scene", None)
            except RuntimeError:
                self._views.discard(view)
                continue
            for cloud in getattr(scene, "point_clouds", None) or ():
                if getattr(cloud, "streamed", False):
                    out.add(cloud.uid)
        return out

    def trim(self, limit=None) -> int:
        """Keep the decoded nodes within ``limit`` bytes (:data:`RAM_BYTES`
        when not given), as :meth:`NodeCache.evict` says. Returns how many
        nodes went."""
        limit = budget("RAM_BYTES") if limit is None else int(limit)
        if self.cache.bytes <= limit:
            return 0
        return self.cache.evict(limit, self.pinned(), self.open_uids())

    # ---- Bookkeeping, under the lock ----------------------------------------------
    def _gone_callback(self, uid):
        me = weakref.ref(self)

        def gone(_ref):
            loader = me()
            if loader is not None:
                with loader._cv:
                    loader._drop_locked(uid)
        return gone

    def _set_request_locked(self, okey, uid, rev, wanted, resident=()) -> None:
        """``okey``'s request for ``uid`` is ``wanted`` now: what is asked
        for, and at which priority, follows for the nodes it had or has."""
        old = self._requests.pop((okey, uid), {})
        if wanted:
            self._requests[(okey, uid)] = wanted
        mine = [req for (_o, u), req in self._requests.items() if u == uid]
        for node in set(old) | set(wanted):
            key = (uid, rev, node)
            best = max((req[node] for req in mine if node in req),
                       default=None)
            if best is None or key in self._bad or node in resident:
                self._wanted.pop(key, None)
                continue
            if self._wanted.get(key) != best:
                self._wanted[key] = best
                heapq.heappush(self._heap,
                               (-best, next(self._seq), uid, rev, node))
        if len(self._heap) > 4 * len(self._wanted) + 1024:
            # Every new priority left its old entry behind: start over
            # from what is wanted (a long orbit re-asks every frame).
            self._heap = [(-p, next(self._seq), u, r, n)
                          for (u, r, n), p in self._wanted.items()]
            heapq.heapify(self._heap)

    def _release_locked(self, okey, uid) -> None:
        for key in [k for k in self._selected
                    if k[0] == okey and (uid is None or k[1] == uid)]:
            del self._selected[key]
            self._selected_points.pop(key, None)
        for key in [k for k in self._requests
                    if k[0] == okey and (uid is None or k[1] == uid)]:
            job = self._jobs.get(key[1])
            if job is not None:
                self._set_request_locked(okey, key[1], job.revision, {})
            else:
                del self._requests[key]

    def _drop_locked(self, uid, keep_job: bool = False) -> None:
        for key in [k for k in self._requests if k[1] == uid]:
            del self._requests[key]
        for key in [k for k in self._selected if k[1] == uid]:
            del self._selected[key]
            self._selected_points.pop(key, None)
        for key in [k for k in self._wanted if k[0] == uid]:
            del self._wanted[key]
        self._bad = {k for k in self._bad if k[0] != uid}
        if not keep_job:
            self._jobs.pop(uid, None)

    def _next_batch_locked(self):
        """``(job, nodes)``: the highest-priority wanted nodes of one cloud,
        marked under way — or ``(None, [])``. Stale queue entries (no longer
        wanted, wanted at another priority, of an older revision, failed
        before) are dropped as they come up."""
        first, batch, points = None, [], 0
        put_back = []
        while self._heap:
            entry = heapq.heappop(self._heap)
            negp, _seq, uid, rev, node = entry
            key = (uid, rev, node)
            if self._wanted.get(key) != -negp or key in self._inflight:
                continue
            job = self._jobs.get(uid)
            if job is None or job.revision != rev or job.reader is None \
                    or key in self._bad:
                self._wanted.pop(key, None)
                continue
            if first is not None and job is not first:
                put_back.append(entry)
                if len(put_back) > 64:
                    break
                continue
            n = job.count_of(node)
            if batch and (len(batch) >= MAX_BATCH_NODES
                          or points + n > MAX_BATCH_POINTS):
                put_back.append(entry)
                break
            first = job
            batch.append(node)
            points += n
            self._inflight.add(key)
        for entry in put_back:
            heapq.heappush(self._heap, entry)
        return (None if first is None else first.snapshot()), batch

    # ---- The thread -----------------------------------------------------------------
    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if self._closed:
            return
        # A daemon, as the snap index's: closing the window does not wait
        # for a decode.
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="copc-loader")
        self._thread.start()

    def _run(self) -> None:
        while True:
            with self._cv:
                job, nodes, opening = None, [], None
                while not self._closed:
                    if self._opens:
                        opening = self._opens.pop(0)
                        break
                    job, nodes = self._next_batch_locked()
                    if nodes:
                        break
                    self._cv.wait()
                if self._closed:
                    return
            self.threads.add(threading.current_thread())
            try:
                if opening is not None:
                    self._open(opening)
                else:
                    self._decode(job, nodes)
            except Exception:  # noqa: BLE001 — the thread must live on
                log.exception("Linked point cloud work failed")
                if opening is None:
                    with self._cv:
                        for node in nodes:
                            key = (job.uid, job.revision, node)
                            self._inflight.discard(key)
                            self._wanted.pop(key, None)

    def _open(self, opening: _Open) -> None:
        from georef.copc_cloud import find_link, open_file
        open_fn = self._open_fn or open_file
        opening.result = find_link(opening.candidates, opening.doc_host,
                                   open_fn)
        self.stats["opened"] += 1
        self._emit(self.linkFound, opening)

    def _decode(self, job: _Job, nodes: list) -> None:
        """Decode a batch with ``job`` (a snapshot, see
        :meth:`_Job.snapshot`) and send it to the UI thread."""
        decoded, bad, sample, error = decode_batch(job, nodes)
        with self._cv:
            live = self._jobs.get(job.uid)
            if sample is not None and live is not None \
                    and live.revision == job.revision and live.ramp is None:
                live.ramp = sample      # the next batches' ramps too
            if bad:
                # Never taken again, whatever is asked meanwhile.
                self._bad.update((job.uid, job.revision, n) for n in bad)
        if bad:
            log.warning("Point cloud nodes left out (%d): %s", len(bad),
                        error)
        self.stats["batches"] += 1
        self.stats["nodes"] += len(decoded)
        self.stats["points"] += sum(n.count for n in decoded)
        self.stats["bad"] += len(bad)
        with self._arrived:
            self._delivered.append(_Delivery(job.uid, job.revision, decoded,
                                             bad, sample, error))
            self._arrived.notify_all()
        self._emit(self.nodesReady)

    def _emit(self, signal, *value) -> None:
        try:
            signal.emit(*value)
        except RuntimeError:
            pass                    # the loader went with the application

    # ---- Answers, on the UI thread ---------------------------------------------------
    def _take_delivered(self) -> None:
        """The decoded batches waiting, delivered (the queued signal's: an
        export's wait may have taken them in already)."""
        with self._cv:
            batch, self._delivered = self._delivered, []
        for delivery in batch:
            self._deliver(delivery)

    def _deliver(self, delivery: _Delivery) -> None:
        uid, rev = delivery.uid, delivery.revision
        came = {n.index for n in delivery.nodes}
        with self._cv:
            for node in came | set(delivery.bad):
                key = (uid, rev, node)
                self._inflight.discard(key)
                self._wanted.pop(key, None)
            job = self._jobs.get(uid)
            cloud = job.cloud() if job is not None else None
            current = cloud is not None and cloud.revision == rev
            if current:
                # Asked for no more: what came is held now.
                for (_o, u), req in self._requests.items():
                    if u == uid:
                        for node in came:
                            req.pop(node, None)
            owners = [okey for (okey, u), sel in self._selected.items()
                      if u == uid and not came.isdisjoint(sel)]
            self._cv.notify()
        if not current:
            return                  # an older file's nodes, or a gone cloud
        for node in delivery.nodes:
            cloud.resident[node.index] = node
        cloud.bad_nodes.update(delivery.bad)
        if delivery.sample is not None and cloud.ramp_sample is None:
            cloud.ramp_sample = delivery.sample
        self.cache.add(cloud, delivery.nodes)
        self.trim()
        for okey in owners:
            owner = self._owner(okey)
            if owner is not None and not isinstance(owner, str):
                self._repaint(owner)

    def _found(self, opening: _Open) -> None:
        from georef.copc_cloud import READY
        cloud = opening.cloud()
        batch = opening.batch
        if cloud is not None and cloud.link_serial == opening.serial:
            status, reason, error, opened = opening.result
            if status == READY:
                cloud.attach(opened)
            else:
                cloud.detach(status, reason, error)
                if error:
                    log.info("Linked point cloud «%s» not opened (%s): %s",
                             cloud.name, reason, error)
            batch.clouds.append(cloud)
            self._update_views(cloud)
        batch.left -= 1
        if batch.left == 0 and batch.done is not None:
            try:
                batch.done(batch.clouds)
            except RuntimeError:
                pass                # its window is gone
            except Exception:  # noqa: BLE001 — a message never breaks the loader
                log.exception("Linked point clouds: report failed")

    @staticmethod
    def _repaint(view) -> None:
        try:
            view.update()
        except RuntimeError:
            pass                    # deleted meanwhile

    def _update_views(self, cloud) -> None:
        from shiboken6 import isValid
        for view in list(self._views):
            try:
                if not isValid(view):
                    self._views.discard(view)
                    continue
                scene = getattr(view, "scene", None)
                if cloud in (getattr(scene, "point_clouds", None) or ()):
                    view.update()
            except RuntimeError:
                self._views.discard(view)


_LOADER = None


def copc_loader() -> CopcLoader:
    """The application's loader, made on first use (on the UI thread)."""
    global _LOADER
    from shiboken6 import isValid
    if _LOADER is None or not isValid(_LOADER):
        app = QCoreApplication.instance()
        _LOADER = CopcLoader(app)
        if app is not None:
            # No decode left running into the application's teardown.
            app.aboutToQuit.connect(_LOADER.close)
    return _LOADER
