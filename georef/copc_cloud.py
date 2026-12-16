# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked point clouds: a COPC file the document points to (#1920).

A COPC file (``.copc.laz``, Cloud Optimized Point Cloud) holds its points
LAZ-compressed one chunk per node of an octree, coarse nodes first: the
whole site at a few points a square metre, then finer and finer. It is
never copied into the document — a survey of a few hundred million points
is gigabytes — but LINKED: the document keeps where the file is, and the
points come from the file node by node while the program runs, read by the
Rust engine (``ingetrazo_core.CopcReader``, rust/ingetrazo_core/src/
copc.rs). LAS, PLY and text files are still read whole into the document
(``georef.pointcloud.PointCloud``).

THE LINK
    In memory the ABSOLUTE path is the truth (``LinkedPointCloud.path``).
    The document stores it with the path relative to the document's own
    folder (``{"rel", "abs"}``), and an opened document tries the relative
    one first: a project folder copied to another disk, scans and all,
    still finds its scans. ``rel`` is worked out again against the folder
    each save writes into — Save As elsewhere rewrites it — and left out
    when there is none (another drive). A file that is not found keeps the
    place it was expected at, so saving the document again writes the
    same link back rather than forgetting it.

NETWORK PATHS
    A document can carry a path like ``\\\\host\\share\\scan.copc.laz``, and
    on Windows merely asking whether that file exists makes the system log
    in to ``host`` with the user's credentials. A document from someone
    else must not make the computer do that by being opened, so such a
    path is never touched by itself unless the document lives on that same
    host: the cloud stays ``network`` (its box drawn) until the user points
    at the file with Relocate… — picking the file is the consent. Drive
    letters, mapped network drives included, are ordinary paths.

WHAT THE CLOUD IS WITHOUT ITS FILE
    A missing, unreadable or network file, or a build without the Rust
    engine, leaves the cloud in the document as it was — its name, layer,
    placement and the box of its header, which the view draws so the user
    sees where it should be — and saves it back unchanged. Turning off
    Preferences ▸ «Rust engine» does NOT hide a document's clouds: that
    switch is about speed («faster, never different»), so this module asks
    whether the module is there at all (``core._native.available()``).

THE POINTS
    A :class:`LinkedPointCloud` has no ``positions``. Its decoded nodes are
    :class:`CopcNode` objects in ``resident``, filled off the UI thread by
    ``georef.copc_loader`` and drawn one GL buffer a node
    (``views.viewport.streamed_clouds``). Which nodes: those each view
    needs for its camera (``CopcReader.select_nodes``), coarse ones first;
    nodes no view needs any more are let go of when memory runs short
    (``georef.copc_loader.NodeCache``). A view that cannot select — no
    camera, a reader without ``select_nodes`` — draws the fixed overview,
    the coarsest whole levels up to :data:`OVERVIEW_POINTS`
    (:func:`overview_nodes`). The colours of every node are stretched over
    ranges of the WHOLE file, taken from its coarsest nodes (the root, which
    every selection puts first), so that two neighbouring nodes are never
    coloured by different ramps.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath

import numpy as np

from georef.pointcloud import (COLOR_MODES, CloudBase, PointCloudError,
                               apply_display, display_entry, elevation_ramp,
                               ramp_range, read_offset, stretch_between)

log = logging.getLogger(__name__)

#: Points of a cloud's overview: its coarsest whole levels, up to this many.
#: Three million points are 48 MB on the GPU and draw at interactive rates.
OVERVIEW_POINTS = 3_000_000

#: Points of the coarsest nodes kept to stretch the colour ramps over.
_SAMPLE_POINTS = 200_000

#: What a linked cloud can be.
READY = "ready"            # the file is open and its nodes can be read
PENDING = "pending"        # not looked for yet (a document just opened)
MISSING = "missing"        # no file where the link points
UNREADABLE = "unreadable"  # a file is there, but it cannot be read as COPC
NO_ENGINE = "no_engine"    # this build has no reader for COPC files
NETWORK = "network"        # on another computer: not opened by itself
STATUSES = (READY, PENDING, MISSING, UNREADABLE, NO_ENGINE, NETWORK)


def engine():
    """The Rust module when it can read COPC files, else ``None``.

    Whatever Preferences ▸ «Rust engine» says: the preference is about
    speed and changes no result, and a document's clouds cannot depend on
    it (see the module notes)."""
    from core import _native
    mod = _native.available()
    return mod if mod is not None and hasattr(mod, "CopcReader") else None


# ---- Paths ------------------------------------------------------------------

def network_host(path) -> str | None:
    """The computer a path is on, lower case, when it names one — a UNC
    path ``\\\\host\\share\\…`` or ``//host/share/…``, or its long form
    ``\\\\?\\UNC\\host\\share\\…`` — else ``None``. A device path (``\\\\.\\``,
    ``\\\\?\\`` without a drive) gives ``"?"``: it is no plain file either.
    Only the text is read: the path is never touched."""
    s = str(path).replace("/", "\\")
    if s.startswith(("\\\\?\\", "\\\\.\\")):
        rest = s[4:]
        if rest[:4].upper() == "UNC\\":
            s = "\\\\" + rest[4:]
        elif len(rest) >= 2 and rest[1] == ":":
            return None                     # \\?\C:\… — a local drive
        else:
            return "?"
    if s.startswith("\\\\"):
        host = s[2:].split("\\", 1)[0]
        return host.lower() or "?"
    return None


def _absolute(text) -> bool:
    """Whether ``text`` is an absolute path, on Windows or elsewhere."""
    return (isinstance(text, str) and bool(text) and "\x00" not in text
            and (PureWindowsPath(text).is_absolute()
                 or network_host(text) is not None
                 or PurePosixPath(text).is_absolute()))


def relative_link(target, doc_dir) -> str | None:
    """``target`` relative to the folder ``doc_dir``, with ``/`` between
    its parts, or ``None`` when there is no folder or no way from one to
    the other (another drive). Text only: nothing on disk is asked."""
    if doc_dir is None or not target:
        return None
    try:
        rel = os.path.relpath(str(target), str(doc_dir))
    except ValueError:
        return None
    return rel.replace("\\", "/")


def joined_link(doc_dir, rel) -> str | None:
    """Where the stored relative path ``rel`` points from ``doc_dir``, or
    ``None``. A «relative» path that is not one — with a drive, a root or a
    computer's name — is not followed: a document could point anywhere
    with it, past the rules for network paths."""
    if doc_dir is None or not isinstance(rel, str) or not rel \
            or "\x00" in rel:
        return None
    if PureWindowsPath(rel).anchor or PurePosixPath(rel).anchor:
        return None
    return os.path.normpath(os.path.join(str(doc_dir), rel))


# ---- The header ---------------------------------------------------------------

def header_from(info: dict, attrs: dict) -> dict:
    """What a document keeps of a file's header: its box (in the FILE's
    coordinates), how many points, whether they have colours and an
    intensity worth showing, the octree's cube and spacing, and the size
    of the file — what draws the cloud's box and says what it was while
    the file is away."""
    return {"min": [float(v) for v in info["min"]],
            "max": [float(v) for v in info["max"]],
            "point_count": int(info["point_count"]),
            "has_rgb": bool(attrs.get("colors")),
            "has_intensity": bool(attrs.get("intensity")),
            "center": [float(v) for v in info.get("center", (0, 0, 0))],
            "halfsize": float(info.get("halfsize", 0.0)),
            "spacing": float(info.get("spacing", 0.0)),
            "file_size": int(info.get("file_size", 0))}


def _read_header(raw) -> dict | None:
    """A stored header checked, or ``None`` when its box cannot be read."""
    if not isinstance(raw, dict):
        return None
    try:
        lo = [float(v) for v in raw["min"]]
        hi = [float(v) for v in raw["max"]]
        count = int(raw.get("point_count", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if len(lo) != 3 or len(hi) != 3 or not np.isfinite(lo + hi).all() \
            or any(a > b for a, b in zip(lo, hi)) or count < 0:
        return None
    header = {"min": lo, "max": hi, "point_count": count,
              "has_rgb": bool(raw.get("has_rgb", False)),
              "has_intensity": bool(raw.get("has_intensity", False))}
    for key, default in (("halfsize", 0.0), ("spacing", 0.0)):
        try:
            header[key] = float(raw.get(key, default))
        except (TypeError, ValueError):
            header[key] = default
    try:
        center = [float(v) for v in raw.get("center", (0, 0, 0))]
        header["center"] = center if len(center) == 3 else [0.0] * 3
    except (TypeError, ValueError):
        header["center"] = [0.0] * 3
    try:
        header["file_size"] = int(raw.get("file_size", 0))
    except (TypeError, ValueError):
        header["file_size"] = 0
    return header


# ---- Opening a file -----------------------------------------------------------

def overview_nodes(keys, counts, budget: int = OVERVIEW_POINTS) -> np.ndarray:
    """The nodes of a file's overview, coarsest first: whole octree levels,
    in key order, while their points fit in ``budget``; the coarsest level
    with points always. What a view draws when it cannot pick the nodes
    its camera needs (no camera, no ``select_nodes``).

    Whole levels, not nodes up to the budget: the next level cut part way
    would show one corner of the site denser than the rest, the corner
    whose keys sort first. ``keys`` ``(M, 4)`` (level, x, y, z) and
    ``counts`` ``(M,)`` as ``CopcReader.hierarchy()`` gives them."""
    keys = np.asarray(keys, dtype=np.int64).reshape(-1, 4)
    counts = np.asarray(counts, dtype=np.int64).reshape(-1)
    if not len(keys):
        return np.empty(0, dtype=np.int64)
    order = np.lexsort((keys[:, 3], keys[:, 2], keys[:, 1], keys[:, 0]))
    chosen: list = []
    total = 0
    for level in np.unique(keys[:, 0]):
        idx = order[keys[order, 0] == level]
        idx = idx[counts[idx] > 0]
        if not len(idx):
            continue
        n = int(counts[idx].sum())
        if chosen and total + n > budget:
            break
        chosen.extend(int(i) for i in idx)
        total += n
    return np.asarray(chosen, dtype=np.int64)


class OpenedFile:
    """A COPC file opened (off the UI thread): its reader, the header the
    document keeps, the octree index and the overview's nodes."""

    __slots__ = ("path", "reader", "header", "keys", "counts", "overview")

    def __init__(self, path, reader, header, keys, counts, overview) -> None:
        self.path = path
        self.reader = reader
        self.header = header
        self.keys = keys
        self.counts = counts
        self.overview = overview


class NoEngine(PointCloudError):
    """This build cannot read COPC files (no Rust module)."""

    def __init__(self, name: str) -> None:
        super().__init__("{name}: this build cannot read COPC point clouds",
                         name=name)


def open_file(path, mod=None) -> OpenedFile:
    """Open the COPC file at ``path``: its header, whole octree index and
    which of its points have colours (all read here — reading the index
    takes a while for a big file, so never on the UI thread). Raises the
    reader's ``CopcError`` (a ``ValueError``) or ``OSError``, or
    :class:`NoEngine`."""
    mod = mod if mod is not None else engine()
    if mod is None:
        raise NoEngine(Path(path).name)
    reader = mod.CopcReader(str(path))
    info = reader.info
    attrs = reader.point_attributes()
    keys, _offsets, _sizes, counts = reader.hierarchy()
    keys = np.asarray(keys, dtype=np.int32).reshape(-1, 4)
    counts = np.asarray(counts, dtype=np.int64).reshape(-1)
    build_selection_map(reader)
    return OpenedFile(os.path.abspath(str(path)), reader,
                      header_from(info, attrs), keys, counts,
                      overview_nodes(keys, counts))


def build_selection_map(reader) -> None:
    """Have ``reader`` link each node of its index to its children now.

    ``select_nodes`` builds those links the first time it is asked (some 4
    ms for 100 000 nodes) and keeps them; asking once here, where the file
    is opened — off the UI thread: the loader's, or the import's and
    Relocate's worker — keeps that out of the first frame that shows the
    cloud. An identity camera on a 0 × 0 view: only the root comes back.
    A reader without ``select_nodes`` is left as it is."""
    select = getattr(reader, "select_nodes", None)
    if select is None:
        return
    try:
        select(np.eye(4, dtype=np.float64).reshape(16), 0.0, 0.0)
    except Exception:  # noqa: BLE001 — the views will ask again, and say so
        log.debug("COPC node map not built ahead", exc_info=True)


def find_link(candidates, doc_host, open_fn=open_file):
    """Look for a linked file at each of ``candidates`` in turn and open
    the first that is there: ``(status, reason, error, opened)``. Off the
    UI thread (``georef.copc_loader``): a path on a drive that does not
    answer can take long to give up.

    A path on another computer than ``doc_host`` (the document's own, or
    ``None``) is not looked at (see the module notes): with nothing found
    elsewhere the status is ``network``. ``reason`` is a code as
    ``formats.igz._missing_report``'s — ``not_found``, ``no_permission``,
    ``unreadable`` — or the reader's ``CopcError.kind``; ``error`` the
    message, in English, for the log."""
    network = False
    failure = None
    for path in candidates:
        host = network_host(path)
        if host is not None and host != doc_host:
            network = True
            continue
        try:
            return READY, None, "", open_fn(path)
        except FileNotFoundError:
            continue
        except PermissionError as exc:
            failure = failure or ("no_permission", str(exc))
        except (OSError, MemoryError) as exc:
            failure = failure or ("unreadable", str(exc))
        except Exception as exc:  # noqa: BLE001 — the reader's CopcError, a damaged file
            failure = failure or (str(getattr(exc, "kind", "") or
                                      "unreadable"), str(exc))
    if failure is not None:
        return UNREADABLE, failure[0], failure[1], None
    if network:
        return NETWORK, "network", "", None
    return MISSING, "not_found", "", None


# ---- Decoded nodes and their colours ----------------------------------------

def paint_for(mode: str, up, sample) -> tuple | None:
    """What a node's colours depend on, as one tuple: ``("rgb",)``,
    ``("single",)``, ``("intensity", lo, hi)`` or ``("elevation", up, lo,
    hi)`` — ``lo``..``hi`` the 2nd and 98th percentiles of the file's
    coarsest nodes (``sample``, ``(positions, intensity)``), ``up`` the
    elevation's direction (``CloudBase.elevation_key``). ``None`` while a
    ramp is wanted and no node has come to take it from."""
    if mode in ("rgb", "single"):
        return (mode,)
    if sample is None:
        return None
    positions, intensity = sample
    if mode == "intensity" and intensity is not None:
        return ("intensity", *ramp_range(intensity))
    height = (positions[:, 2] if up is None
              else positions @ np.asarray(up, dtype=np.float32))
    return ("elevation", up, *ramp_range(height))


def sample_of(nodes) -> tuple | None:
    """``(positions, intensity)`` of the coarsest of ``nodes`` that hold
    points — the root, as a rule, always decoded first — at most
    :data:`_SAMPLE_POINTS` of them, evenly picked: the colour ramps of the
    whole file are stretched over these."""
    full = [n for n in nodes if n.count]
    if not full:
        return None
    level = min(n.level for n in full)
    coarse = [n for n in full if n.level == level]
    positions = np.concatenate([n.positions for n in coarse])
    intensity = (np.concatenate([n.intensity for n in coarse])
                 if all(n.intensity is not None for n in coarse) else None)
    step = max(1, len(positions) // _SAMPLE_POINTS)
    if step > 1:
        positions = positions[::step]
        intensity = None if intensity is None else intensity[::step]
    return np.ascontiguousarray(positions), intensity


class CopcNode:
    """One decoded node of a linked cloud: its points in the cloud's own
    frame (``positions`` float32 local metres, ``colors`` uint8 or
    ``None``, ``intensity`` float32 0..1 or ``None``), their RGBA for the
    ``paint`` they were coloured for, and their box (``lo``, ``hi``; ``None``
    for a node of no points) — what the click tests before the points.
    ``used``: when a view last drew it (``time.monotonic()``, 0 never) —
    the least recently used go first when memory runs short
    (``georef.copc_loader.NodeCache``)."""

    __slots__ = ("index", "level", "positions", "colors", "intensity",
                 "rgba", "paint", "lo", "hi", "used")

    def __init__(self, index: int, level: int, positions, colors=None,
                 intensity=None) -> None:
        self.index = int(index)
        self.level = int(level)
        self.positions = np.ascontiguousarray(positions, dtype=np.float32)
        self.colors = (None if colors is None
                       else np.ascontiguousarray(colors, dtype=np.uint8))
        self.intensity = (None if intensity is None
                          else np.ascontiguousarray(intensity,
                                                    dtype=np.float32))
        self.rgba = None
        self.paint = None
        self.used = 0.0
        if len(self.positions):
            self.lo = self.positions.min(axis=0)
            self.hi = self.positions.max(axis=0)
        else:
            self.lo = self.hi = None

    @property
    def count(self) -> int:
        return int(len(self.positions))

    @property
    def nbytes(self) -> int:
        """What it holds in memory."""
        return sum(int(a.nbytes) for a in (self.positions, self.colors,
                                           self.intensity, self.rgba)
                   if a is not None)

    def colours(self, paint) -> np.ndarray:
        """``(N, 4)`` uint8 RGBA for ``paint`` (:func:`paint_for`), made
        again only when the paint is not the one they were made for."""
        if self.rgba is None or self.paint != paint:
            self.rgba = node_rgba(self, paint)
            self.paint = paint
        return self.rgba


def node_rgba(node, paint) -> np.ndarray:
    """``node``'s points coloured as ``paint`` says (the modes of
    ``PointCloud.display_colors``, with the file's ramps)."""
    n = node.count
    rgba = np.empty((n, 4), dtype=np.uint8)
    rgba[:, 3] = 255
    mode = paint[0] if paint else "single"
    if mode == "rgb" and node.colors is not None:
        rgba[:, :3] = node.colors
    elif mode == "single" or paint is None:
        rgba[:, :3] = 150
    elif mode == "intensity" and node.intensity is not None:
        g = (60 + stretch_between(node.intensity, paint[1], paint[2])
             * 195).astype(np.uint8)
        rgba[:, 0] = rgba[:, 1] = rgba[:, 2] = g
    else:
        up = paint[1] if mode == "elevation" else None
        height = (node.positions[:, 2] if up is None
                  else node.positions @ np.asarray(up, dtype=np.float32))
        lo, hi = (paint[2], paint[3]) if mode == "elevation" else (0.0, 0.0)
        rgba[:, :3] = elevation_ramp(stretch_between(height, lo, hi))
    return rgba


# ---- The cloud ------------------------------------------------------------------

class LinkedPointCloud(CloudBase):
    """A COPC file linked to the document (see the module notes).

    ``path`` is the file's absolute path; ``rel_target`` where the
    document's relative path pointed when the file was not found there
    (what a save writes back). ``header`` is what the document keeps of
    the file (:func:`header_from`): its box gives :meth:`bounds` before a
    single point is read. ``status`` is one of :data:`STATUSES`.

    NO ``positions``: what reads a cloud's points asks ``streamed`` first.
    The decoded nodes are ``resident`` (node index → :class:`CopcNode`),
    put there on the UI thread by the loader."""

    streamed = True

    def __init__(self, path, header: dict, *, name: str = "", offset=None,
                 rel_target=None, doc_host=None) -> None:
        super().__init__(name=name, offset=offset)
        self.path = str(path)
        self.rel_target = rel_target
        #: The computer the document was opened from (``None``: this
        #: one): a link on it is followed (see the module notes).
        self.doc_host = doc_host
        self.header = dict(header)
        self.color_mode = "rgb" if self.header.get("has_rgb") else "elevation"
        self.status = PENDING
        #: Why the file is not ready (a code, see :func:`find_link`), and
        #: the reader's own words.
        self.reason = None
        self.error = ""
        #: The open ``CopcReader``, its octree index (``keys``, ``counts``)
        #: and the overview's nodes (:func:`overview_nodes`).
        self.reader = None
        self.keys = None
        self.counts = None
        self.overview = np.empty(0, dtype=np.int64)
        self.resident: dict = {}
        #: Nodes the file could not give (a damaged chunk): never asked
        #: for again.
        self.bad_nodes: set = set()
        #: ``(positions, intensity)`` of the coarsest nodes (see
        #: :func:`sample_of`), once they came.
        self.ramp_sample = None
        #: Bumped by every look for the file: an answer for an older one is
        #: dropped.
        self.link_serial = 0
        #: Bumped each time the memory cache lets go of one of its
        #: ``resident`` nodes: a view whose selection is unchanged asks for
        #: what it lost again (``views.viewport.streamed_clouds``).
        self.evictions = 0
        self._paint = None

    # ---- What it is ---------------------------------------------------------
    @property
    def point_count(self) -> int:
        """The points of the whole file (its header)."""
        return int(self.header.get("point_count", 0))

    @property
    def total_points(self) -> int:
        return self.point_count

    @property
    def thinned(self) -> bool:
        return False

    @property
    def ready(self) -> bool:
        return self.status == READY

    @property
    def resident_points(self) -> int:
        return sum(n.count for n in self.resident.values())

    def bounds(self):
        """The header's box less the survey offset, in the cloud's own
        frame (float64) — there before any point is read, and while the
        file is away."""
        lo = np.asarray(self.header["min"], dtype=np.float64)
        hi = np.asarray(self.header["max"], dtype=np.float64)
        if self.offset is not None:
            off = np.asarray(self.offset, dtype=np.float64)
            lo, hi = lo - off, hi - off
        return lo, hi

    def effective_mode(self) -> str:
        """As ``PointCloud.effective_mode``: a mode the file has no data
        for falls back to elevation."""
        mode = self.color_mode if self.color_mode in COLOR_MODES else "rgb"
        if mode == "rgb" and not self.header.get("has_rgb"):
            return "elevation"
        if mode == "intensity" and not self.header.get("has_intensity"):
            return "elevation"
        return mode

    def paint(self) -> tuple | None:
        """The paint (:func:`paint_for`) the nodes are drawn with now —
        kept until the mode, the elevation's "up" or the ramps change."""
        mode = self.effective_mode()
        up = self.elevation_key() if mode == "elevation" else None
        key = (mode, up, id(self.ramp_sample))
        if self._paint is None or self._paint[0] != key:
            # The sample is held with it, so its id() is not reused.
            self._paint = (key, paint_for(mode, up, self.ramp_sample),
                           self.ramp_sample)
        return self._paint[1]

    def paint_spec(self) -> tuple:
        """``(mode, up)``: what the loader colours new nodes for, when the
        ramps still have to be taken from them."""
        mode = self.effective_mode()
        return mode, (self.elevation_key() if mode == "elevation" else None)

    # ---- The file ---------------------------------------------------------------
    def candidates(self) -> list:
        """Where to look for the file, in order: where the relative path
        points, then the absolute path."""
        out = []
        for path in (self.rel_target, self.path):
            if path and path not in out:
                out.append(path)
        return out

    def attach(self, opened: OpenedFile) -> None:
        """The file was found and opened: read its nodes from now on. The
        header is the file's as it is now; the survey offset stays the
        document's, so the cloud keeps lining up with the others."""
        self._set_link(path=opened.path, rel_target=None, status=READY,
                       reason=None, error="", reader=opened.reader,
                       header=opened.header, keys=opened.keys,
                       counts=opened.counts, overview=opened.overview,
                       resident={}, bad_nodes=set(), ramp_sample=None)

    def detach(self, status: str, reason=None, error: str = "") -> None:
        """No file to read (``status`` says why): the cloud keeps its link
        and box, and lets go of anything read from an older file."""
        self._set_link(status=status, reason=reason, error=error,
                       reader=None, keys=None, counts=None,
                       overview=np.empty(0, dtype=np.int64), resident={},
                       bad_nodes=set(), ramp_sample=None)

    _LINK = ("path", "rel_target", "status", "reason", "error", "reader",
             "header", "keys", "counts", "overview", "resident", "bad_nodes",
             "ramp_sample")

    def link_state(self) -> dict:
        """Everything about the file, to be put back by
        :meth:`restore_link` (Relocate's undo).

        The decoded nodes go along as the very ``resident`` dict, not a
        copy: the cloud gets a new one with the new link, and the memory
        cache (``georef.copc_loader.NodeCache``), which knows each node by
        the dict that holds it, can still let go of them while they wait
        in the undo stack — first of all, as nodes of no file on show."""
        state = {k: getattr(self, k) for k in self._LINK}
        state["bad_nodes"] = set(self.bad_nodes)
        state["header"] = dict(self.header)
        return state

    def restore_link(self, state: dict) -> None:
        self._set_link(**{k: state[k] for k in self._LINK})

    def _set_link(self, **values) -> None:
        for key, value in values.items():
            setattr(self, key, value)
        # Whatever the GPU and the loader hold of the old file is stale:
        # a new revision, and the views select their nodes again.
        self.revision += 1
        self.link_serial += 1
        self._paint = None

    # ---- Stored in the document -----------------------------------------------
    def link_entry(self, doc_dir) -> dict:
        """The cloud as a document stores it: its link — ``rel`` against
        ``doc_dir`` when there is a way (see the module notes), and
        ``abs`` — the header, and how it is shown and placed. Never its
        points."""
        target = (self.path if self.status == READY or not self.rel_target
                  else self.rel_target)
        link = {}
        rel = relative_link(target, doc_dir)
        if rel is not None:
            link["rel"] = rel
        link["abs"] = self.path
        entry = {"kind": "copc", "name": self.name, "link": link,
                 "header": dict(self.header)}
        entry.update(display_entry(self))
        return entry

    def status_text(self) -> str:
        """What the user is told about the file, translated; ``""`` while
        it is ready or still being looked for."""
        from core.i18n import tr
        name = self.name or Path(self.path).name
        if self.status == MISSING:
            return tr("{name}: file not found", name=name)
        if self.status == UNREADABLE:
            return tr("{name}: the file cannot be read", name=name)
        if self.status == NO_ENGINE:
            return tr("{name}: this build cannot read COPC point clouds",
                      name=name)
        if self.status == NETWORK:
            return tr("{name}: on another computer of the network; open it "
                      "with Relocate…", name=name)
        return ""


def cloud_name(path) -> str:
    """The name a linked file's cloud gets: its file name without
    ``.copc.laz``."""
    name = Path(path).name
    for suffix in (".copc.laz", ".laz"):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)] or name
    return Path(path).stem


def from_entry(entry: dict, doc_dir=None):
    """A :class:`LinkedPointCloud` from its document entry, not looked for
    yet (``pending``), or ``None`` for an entry that cannot be one (no
    path, no box). ``doc_dir``: the folder ``rel`` is read against."""
    try:
        header = _read_header(entry.get("header"))
        link = entry.get("link")
        if header is None or not isinstance(link, dict):
            return None
        rel_target = joined_link(doc_dir, link.get("rel"))
        stored = link.get("abs")
        path = stored if _absolute(stored) else rel_target
        if not path:
            return None
        offset = read_offset(entry)
        if offset is False:
            return None
        cloud = LinkedPointCloud(
            path, header, name=str(entry.get("name", "") or cloud_name(path)),
            offset=offset, rel_target=rel_target,
            doc_host=None if doc_dir is None else network_host(doc_dir))
        apply_display(cloud, entry)
    except Exception:  # noqa: BLE001 — a broken entry is not a broken document
        log.debug("Linked point cloud entry left out", exc_info=True)
        return None
    return cloud


# ---- Importing --------------------------------------------------------------------

def link_file(path, offset=None, mod=None) -> LinkedPointCloud:
    """Link the COPC file at ``path``: opened here (call it off the UI
    thread), nothing decoded yet. ``offset`` as for
    ``georef.pointcloud.load_point_cloud``: another cloud's survey
    offset, or ``None`` to let the file's box decide."""
    from formats.recenter import survey_offset
    opened = open_file(path, mod)
    header = opened.header
    own = survey_offset(tuple(header["min"]), tuple(header["max"]))
    if offset is None or own is None:
        offset = own
    cloud = LinkedPointCloud(opened.path, header, name=cloud_name(path),
                             offset=offset)
    cloud.attach(opened)
    return cloud


def load_or_link(path, max_points, offset=None):
    """What the import reads off the UI thread: a COPC file LINKED
    (:func:`link_file`), anything else read whole by
    ``georef.pointcloud.load_point_cloud`` as before. A ``.laz`` that is
    not COPC is refused there with the usual words about LAZ; a COPC file
    that is damaged comes out as a ``PointCloudError`` too."""
    from georef import pointcloud
    path = Path(path)
    if path.suffix.lower() == ".laz":
        mod = engine()
        if mod is not None:
            try:
                return link_file(path, offset, mod)
            except Exception as exc:  # noqa: BLE001 — CopcError, OSError…
                if getattr(exc, "kind", None) != "not_copc":
                    raise PointCloudError(
                        "Could not read {file}: {error}", file=path.name,
                        error=str(exc) or type(exc).__name__) from exc
        elif path.name.lower().endswith(".copc.laz"):
            raise NoEngine(path.name)
    return pointcloud.load_point_cloud(path, max_points, offset=offset)
