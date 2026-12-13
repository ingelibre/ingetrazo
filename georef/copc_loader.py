# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The linked point clouds' reading thread (#1920): one for the whole
application, so the window never waits for a COPC file.

Two kinds of work reach it, both handed over on the UI thread and answered
there:

* **Looking for a linked file** (:meth:`CopcLoader.resolve`), after a
  document opens: is it where the link says, can it be read, open it and
  read its octree index — on a slow or absent drive, seconds. The answer
  comes back as one status per cloud (``georef.copc_cloud.find_link``),
  and once the whole document's are in, the window is told with one
  message (``done``).
* **Decoding nodes** (:meth:`CopcLoader.want`). Whoever needs nodes of a
  cloud asks for them under its own name — an ``owner`` — and a new
  request of the same owner REPLACES its last one: nodes no longer wanted
  are dropped before they are decoded. The same node wanted by several
  owners is decoded once, at the highest priority any of them gave it.
  Nodes are decoded a batch at a time (:data:`MAX_BATCH_NODES` nodes or
  :data:`MAX_BATCH_POINTS` points of one cloud, highest priority first),
  in parallel inside the Rust reader, coloured on this thread for the
  colour mode of the moment (``georef.copc_cloud.paint_for``) and handed
  to the UI thread, which puts them in the cloud's ``resident`` nodes and
  asks the views that draw the cloud for a frame.

  For now the only owner is the cloud's OVERVIEW (:meth:`load_overview`,
  asked by the views as they draw a cloud): its coarsest whole levels,
  decoded once and kept as long as the cloud. The views asking for the
  nodes they see, each under its own name, are the next step; the queue
  is already shaped for it.

The answers travel as queued Qt signals to BOUND METHODS of the loader, an
object of the UI thread: a lambda has no receiver to be queued to, and Qt
would run it on this thread (see ``MainWindow._load_photomesh_threaded``).

Nothing here holds a cloud alive: a closed document's clouds go, and their
requests and open files with them.
"""
from __future__ import annotations

import heapq
import itertools
import logging
import threading
import weakref

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal

log = logging.getLogger(__name__)

#: A batch: at most this many nodes…
MAX_BATCH_NODES = 8
#: …or this many points, of one cloud (a node bigger than that goes alone).
MAX_BATCH_POINTS = 1_000_000
#: The overview's requests are made under this owner.
OVERVIEW = "overview"


class _Job:
    """What the thread needs of a cloud, taken on the UI thread: the open
    reader, the survey offset, the points of each node, the paint to
    colour with — never the cloud itself, which only the UI thread
    touches."""

    __slots__ = ("uid", "revision", "cloud", "reader", "offset", "keys",
                 "counts", "paint", "spec", "sample")

    def __init__(self, cloud, on_gone) -> None:
        self.uid = cloud.uid
        self.cloud = weakref.ref(cloud, on_gone)
        self.refresh(cloud)

    def refresh(self, cloud) -> None:
        self.revision = cloud.revision
        self.reader = cloud.reader
        self.offset = cloud.offset
        self.keys = cloud.keys
        self.counts = cloud.counts
        self.paint = cloud.paint()
        self.spec = cloud.paint_spec()
        self.sample = cloud.ramp_sample is not None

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

    The reader's ``decode_many`` stops at the first node it cannot read
    and says which (``CopcError.node``): that node is set aside and the
    rest decoded again, so one damaged chunk never stalls the others. An
    error of no node (the file gone, no memory) sets the whole batch
    aside, said once in the log."""
    from georef.copc_cloud import CopcNode, paint_for, sample_of
    survey = None if job.offset is None else tuple(job.offset)
    todo = list(nodes)
    bad: set = set()
    error = ""
    decoded: list = []
    while todo:
        try:
            out = job.reader.decode_many(todo, survey_offset=survey)
        except Exception as exc:  # noqa: BLE001 — CopcError, OSError, MemoryError
            node = getattr(exc, "node", None)
            error = error or str(exc) or type(exc).__name__
            if node is not None and node in todo:
                bad.add(int(node))
                todo = [n for n in todo if n != node]
                continue
            bad.update(int(n) for n in todo)
            break
        for node, (positions, colors, intensity, _cls) in zip(todo, out):
            decoded.append(CopcNode(node, job.level_of(node), positions,
                                    colors, intensity))
        break
    decoded.sort(key=lambda n: (n.level, n.index))
    sample = None if job.sample else sample_of(decoded)
    paint = job.paint
    if paint is None:
        mode, up = job.spec
        paint = paint_for(mode, up, sample)
    for node in decoded:
        node.colours(paint)
    return decoded, bad, sample, error


class CopcLoader(QObject):
    """The reading thread and its queue (see the module notes). One for
    the application (:func:`copc_loader`), made on the UI thread."""

    #: A :class:`_Delivery`, from the thread.
    nodesReady = Signal(object)
    #: An :class:`_Open` answered, from the thread.
    linkFound = Signal(object)

    def __init__(self, parent=None, *, open_fn=None) -> None:
        super().__init__(parent)
        self._cv = threading.Condition()
        self._heap: list = []                 # (-prio, seq, uid, rev, node)
        self._seq = itertools.count()
        self._jobs: dict = {}                 # uid → _Job
        self._requests: dict = {}             # (owner, uid) → {node: prio}
        self._wanted: dict = {}               # (uid, rev, node) → prio
        self._inflight: set = set()           # (uid, rev, node)
        self._have: set = set()               # (uid, rev, node) delivered
        self._opens: list = []                # _Open, first in first out
        self._views = weakref.WeakSet()
        self._thread = None
        self._closed = False
        #: How the files are opened (``georef.copc_cloud.open_file``; the
        #: tests give a fake one).
        self._open_fn = open_fn
        #: What was done since the loader was made — what the tests count.
        self.stats = {"batches": 0, "nodes": 0, "points": 0, "opened": 0}
        #: The threads the work ran on (the tests check it is not the UI's).
        self.threads: set = set()
        self.nodesReady.connect(self._deliver, Qt.QueuedConnection)
        self.linkFound.connect(self._found, Qt.QueuedConnection)

    # ---- Asked on the UI thread -----------------------------------------------
    def watch(self, view) -> None:
        """``view`` draws linked clouds: a frame is asked of it when nodes
        of a cloud its scene holds come in."""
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

    def load_overview(self, cloud) -> bool:
        """Ask for ``cloud``'s overview (its fixed set of coarse nodes)
        unless it was asked for at this revision already; True when asked
        now. Called by the views as they draw: an imported, opened,
        relocated or undone cloud is asked for the first time it shows."""
        if not getattr(cloud, "ready", False) \
                or cloud.overview_asked == cloud.revision:
            return False
        cloud.overview_asked = cloud.revision
        nodes = [int(n) for n in cloud.overview]
        # Coarsest first: the first node the highest priority.
        self.want(OVERVIEW, cloud, nodes,
                  [len(nodes) - i for i in range(len(nodes))])
        return True

    def want(self, owner, cloud, nodes, prio=None) -> None:
        """``owner``'s request for ``cloud``: ``nodes`` (indices into the
        cloud's octree index), most wanted first unless ``prio`` gives each
        one's priority (higher first). It replaces what ``owner`` asked
        before for this cloud; nodes the cloud already holds, or could not
        be decoded, are not asked again."""
        if prio is None:
            prio = [len(nodes) - i for i in range(len(nodes))]
        uid = cloud.uid
        wanted = {int(n): float(p) for n, p in zip(nodes, prio)
                  if int(n) not in cloud.resident
                  and int(n) not in cloud.bad_nodes}
        with self._cv:
            job = self._jobs.get(uid)
            if job is None:
                job = self._jobs[uid] = _Job(cloud, self._gone_callback(uid))
            elif job.revision != cloud.revision:
                self._drop_locked(uid, keep_job=True)
                job.refresh(cloud)
            else:
                job.refresh(cloud)
            rev = job.revision
            old = self._requests.pop((owner, uid), {})
            if wanted:
                self._requests[(owner, uid)] = wanted
            mine = [req for (_o, u), req in self._requests.items()
                    if u == uid]
            for node in set(old) | set(wanted):
                key = (uid, rev, node)
                best = max((req[node] for req in mine if node in req),
                           default=None)
                if best is None or key in self._have:
                    self._wanted.pop(key, None)
                    continue
                if self._wanted.get(key) != best:
                    self._wanted[key] = best
                    heapq.heappush(self._heap,
                                   (-best, next(self._seq), uid, rev, node))
            self._cv.notify()
        self._start()

    def forget(self, cloud) -> None:
        """Drop every request for ``cloud`` (it left the document for good)."""
        with self._cv:
            self._drop_locked(cloud.uid)

    def pending(self, cloud=None) -> int:
        """Nodes asked for and not delivered yet (of ``cloud``, or all)."""
        with self._cv:
            return sum(1 for (uid, _r, _n) in self._wanted
                       if cloud is None or uid == cloud.uid)

    def busy(self) -> bool:
        """Whether anything is waiting or under way (the tests wait on it)."""
        with self._cv:
            return bool(self._wanted or self._opens or self._inflight)

    def close(self, wait: float = 0.0) -> None:
        """Stop the thread (the application is closing; the tests)."""
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        thread = self._thread
        if wait and thread is not None:
            thread.join(wait)

    # ---- Bookkeeping, under the lock ----------------------------------------------
    def _gone_callback(self, uid):
        me = weakref.ref(self)

        def gone(_ref):
            loader = me()
            if loader is not None:
                with loader._cv:
                    loader._drop_locked(uid)
        return gone

    def _drop_locked(self, uid, keep_job: bool = False) -> None:
        for key in [k for k in self._requests if k[1] == uid]:
            del self._requests[key]
        for key in [k for k in self._wanted if k[0] == uid]:
            del self._wanted[key]
        self._have = {k for k in self._have if k[0] != uid}
        if not keep_job:
            self._jobs.pop(uid, None)

    def _next_batch_locked(self):
        """``(job, nodes)``: the highest-priority wanted nodes of one cloud,
        marked under way — or ``(None, [])``. Stale queue entries (no longer
        wanted, wanted at another priority, of an older revision) are
        dropped as they come up."""
        first, batch, points = None, [], 0
        put_back = []
        while self._heap:
            entry = heapq.heappop(self._heap)
            negp, _seq, uid, rev, node = entry
            key = (uid, rev, node)
            if self._wanted.get(key) != -negp or key in self._inflight:
                continue
            job = self._jobs.get(uid)
            if job is None or job.revision != rev or job.reader is None:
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
        return first, batch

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
                            self._inflight.discard((job.uid, job.revision,
                                                    node))
                            self._wanted.pop((job.uid, job.revision, node),
                                             None)

    def _open(self, opening: _Open) -> None:
        from georef.copc_cloud import find_link, open_file
        open_fn = self._open_fn or open_file
        opening.result = find_link(opening.candidates, opening.doc_host,
                                   open_fn)
        self.stats["opened"] += 1
        self._emit(self.linkFound, opening)

    def _decode(self, job: _Job, nodes: list) -> None:
        decoded, bad, sample, error = decode_batch(job, nodes)
        if error:
            log.warning("Point cloud nodes left out (%d): %s", len(bad),
                        error)
        self.stats["batches"] += 1
        self.stats["nodes"] += len(decoded)
        self.stats["points"] += sum(n.count for n in decoded)
        self._emit(self.nodesReady, _Delivery(job.uid, job.revision, decoded,
                                              bad, sample, error))

    def _emit(self, signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass                    # the loader went with the application

    # ---- Answers, on the UI thread ---------------------------------------------------
    def _deliver(self, delivery: _Delivery) -> None:
        uid, rev = delivery.uid, delivery.revision
        with self._cv:
            for node in [n.index for n in delivery.nodes] + list(delivery.bad):
                key = (uid, rev, node)
                self._inflight.discard(key)
                self._wanted.pop(key, None)
            job = self._jobs.get(uid)
            cloud = job.cloud() if job is not None else None
            current = cloud is not None and cloud.revision == rev
            if current:
                self._have.update((uid, rev, n.index) for n in delivery.nodes)
            self._cv.notify()
        if not current:
            return                  # an older file's nodes, or a gone cloud
        for node in delivery.nodes:
            cloud.resident[node.index] = node
        cloud.bad_nodes.update(delivery.bad)
        if delivery.sample is not None and cloud.ramp_sample is None:
            cloud.ramp_sample = delivery.sample
        self._update_views(cloud)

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
