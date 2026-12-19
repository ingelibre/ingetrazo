# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""SKP import seam — IngeTrazo's own reader, behind one seam.

IngeTrazo aims to open **any** ``.skp`` (old → recent). This module is the
single seam between IngeTrazo and *how* an ``.skp`` is read, so the parser can
evolve independently of the app. The backend is **OpenSKP**
(https://github.com/iamahsanmehmood/openskp, MIT) or a maintained fork: pure
Python, offline, no Wine, no proprietary code. (Until 2026-09-28 a second
path ran a proprietary SDK through the former external converter for files
the reader could not open; it has been removed.)

**Parse then apply.** A backend *parses* a file into a plain **payload** (world-
space face loops, no ``Scene`` touched). The heavy parse runs outside the undo
history; :func:`apply_payload` then adds the geometry cheaply inside a command.
When no backend can produce geometry, :func:`parse_skp` raises
:class:`NeedsConverter` before any mutation and the UI says the file could
not be read -- so a failed parse never leaves a half-applied edit.

Nothing here imports a parser at module load — a missing OpenSKP is just an
unavailable backend.
"""
from __future__ import annotations

import logging
from pathlib import Path


class NeedsConverter(Exception):
    """No backend can read this ``.skp``; the caller reports it. (The name is
    historical: it once meant "use the external converter".) Carries the
    path and detected format."""

    def __init__(self, path, fmt: str, reason: str = "") -> None:
        msg = f"No pure SKP backend for {path} (format={fmt})"
        super().__init__(f"{msg}: {reason}" if reason else msg)
        self.path = Path(path)
        self.format = fmt
        self.reason = reason


def detect_format(path) -> str:
    """Best-effort container detection from the file's first bytes, no parser
    involved:

    * ``"skp"``     — a ``.skp`` document (UTF-16 ``Sketch…`` model marker, or
      a ``PK`` ZIP-wrapped container). Covers legacy MFC and 2021+ files alike —
      both begin with the same marker, so the *era* is not observable from the
      magic bytes (OpenSKP handles the range, so we don't need to tell them
      apart here).
    * ``"unknown"`` — not recognisably a ``.skp`` file / unreadable.
    """
    try:
        # The first 64 bytes only: read_bytes() pulled the whole file into
        # memory to look at them — 442 MB for a big model, before the
        # import had even started.
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return "unknown"
    if head[:4] == b"PK\x03\x04":
        return "skp"
    if b"S\x00k\x00e\x00t\x00c\x00h" in head:   # UTF-16LE "Sketch"
        return "skp"
    return "unknown"


class _OpenSkpBackend:
    """Pure-Python OpenSKP backend. Parses via :mod:`formats.skp_openskp`, which
    imports ``openskp`` lazily. ``available()`` is True only when the package is
    importable; ``supports`` covers any recognised ``.skp`` file (OpenSKP reads
    a broad version range). A parse that yields no geometry returns ``None`` from
    :meth:`parse`, so the seam falls back to the converter."""

    name = "openskp"

    def available(self) -> bool:
        try:
            import openskp  # noqa: F401
        except Exception as exc:  # noqa: BLE001 — optional dependency
            # NEVER silent: a broken editable install (it happened when the
            # repo moved and ~/openskp died) otherwise degrades every .skp
            # to the Wine converter and reads as "slow / does not open".
            import sys
            print(f"IngeTrazo: openskp backend unavailable ({exc!r}); "
                  f".skp imports fall back to the external converter",
                  file=sys.stderr)
            return False
        return True

    def supports(self, fmt: str) -> bool:
        return fmt == "skp"

    def parse(self, path, progress=None):
        from formats import skp_openskp
        return skp_openskp.parse(path, progress=progress)


#: Ordered list of pure-Python backends. Extend/replace as coverage grows.
_BACKENDS: list = [_OpenSkpBackend()]


def backends_status() -> list[tuple[str, bool]]:
    """``(name, available)`` for each pure backend — for diagnostics / an
    About-style report of what can be opened without the converter."""
    return [(b.name, b.available()) for b in _BACKENDS]


def can_handle(path) -> bool:
    """True when a pure backend is available and recognises ``path``. Note this
    does NOT guarantee a non-empty parse — the actual geometry check happens in
    :func:`parse_skp`, which raises :class:`NeedsConverter` on an empty result."""
    fmt = detect_format(path)
    return any(b.available() and b.supports(fmt) for b in _BACKENDS)


def parse_skp(path, progress=None) -> dict:
    """Parse ``path`` with the first pure backend that produces geometry, and
    return its payload. Raises :class:`NeedsConverter` when no pure backend can
    read the file (unrecognised format, parser error, or an empty parse) — the
    caller reports the file as unreadable. Touches no ``Scene``.

    The returned payload owns its geometry: ``apply_payload`` releases each
    group after building it. Pass ``consume=False`` to ``apply_payload`` if
    the caller needs to retain/reapply the parsed data."""
    path = Path(path)
    fmt = detect_format(path)
    error = None
    for backend in _BACKENDS:
        if not (backend.available() and backend.supports(fmt)):
            continue
        try:
            payload = backend.parse(path, progress=progress)
        except Exception as exc:  # noqa: BLE001 — a parser that chokes → try next / fall back
            # The user only hears "could not read"; the reader's own error
            # goes to the error log, or a failed import is undiagnosable.
            logging.getLogger(__name__).warning(
                "SKP backend %s could not read %s", backend.name, path,
                exc_info=True)
            error = exc
            payload = None
        # Protos count as geometry: a file whose whole content is
        # components placed once yields no plain groups at all, and
        # reading that as "empty parse" reported it as unreadable.
        if payload and (payload.get("groups") or payload.get("protos")
                        or payload.get("empty")):
            payload["_consume_geometry"] = True
            return payload
    raise NeedsConverter(path, fmt, str(error or "")) from error


def apply_payload(scene, payload, progress=None, *, consume: bool | None = None) -> str:
    """Add a parsed payload's geometry to ``scene`` as reference groups (an
    isolated ``Mesh`` per group, like the big-DAE import). Runs the same
    clean-up the DAE reference import does — coplanar fusion (merges the raw
    ``.skp`` polygons and drops double-sided duplicates) and smooth-edge
    softening — so a ``.skp`` opened through the pure backend looks identical
    to one that came through the converter. Cheap relative to the parse; the
    caller wraps it in a command for undo. Returns the backend name.

    ``progress(frac, text)``, when given, is called now and then (at most
    every 0.15 s) while the scene is built: on a 946 000-face file this
    stage ran for minutes without returning to the event loop, and Windows
    marked the window "Not Responding" (#787). It is only called while no
    half-built group is in the scene — inside a mesh not yet added, or
    between whole groups.

    ``consume=None`` uses the ownership marker set by ``parse_skp``; ordinary
    caller-built payloads remain reusable. ``consume=True`` drops each part's
    geometry after building it, then its placement records after placement.
    A consumed payload must be parsed again to retry after a failed import.
    SnapshotImport redo restores the built groups, without reading the payload.
    ``consume=False`` retains the input geometry explicitly."""
    import gc
    from PySide6.QtGui import QVector3D
    from core.group import Group
    from core.mesh import Mesh
    from formats.dae import _add_fused
    from formats.fuse import fuse_coplanar_loops, soften_smooth_edges

    # Mass object construction ahead (vertices/edges/faces per group): the
    # generational GC re-scans the ever-growing heap throughout and can cost
    # more than the build itself on many-group files. Collection is merely
    # deferred — import cycles are still reclaimed at re-enable.
    _gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        if consume is None:
            consume = payload.get("_consume_geometry", False)
        return _apply_payload_inner(scene, payload, progress, consume=consume)
    finally:
        if _gc_was_enabled:
            gc.enable()


def _soften_bulk_edges(mesh, vertices, edge_map, segments, tick):
    """Use the weld's vertices and face pass's edge index for display flags.

    Exact stored positions need no second weld lookup. Other endpoints
    (including points welded across cell boundaries) use the final registry:
    a point's vertex during construction is not necessarily what vertex_at
    returns after a later point has claimed its cell. Cache those lookups too.
    """
    from PySide6.QtGui import QVector3D

    point_ids = {v.position.toTuple(): i for i, v in enumerate(vertices)}
    vertex_ids = None
    missing = object()

    def resolve(point):
        nonlocal vertex_ids
        vertex = mesh.vertex_at(QVector3D(*point))
        if vertex_ids is None:
            vertex_ids = {v: i for i, v in enumerate(vertices)}
        index = vertex_ids.get(vertex)
        point_ids[point] = index
        return index

    count = len(vertices)
    for k, (a, b) in enumerate(segments):
        if not k & 4095:
            tick()
        a, b = tuple(a), tuple(b)
        ia = point_ids.get(a, missing)
        ib = point_ids.get(b, missing)
        if ia is missing:
            ia = resolve(a)
        if ib is missing:
            ib = resolve(b)
        if ia is None or ib is None or ia == ib:
            continue
        key = ia * count + ib if ia <= ib else ib * count + ia
        edge = edge_map.get(key)
        if edge is not None:
            edge.soft = True


def _face_order(pos, ring_sizes, ring_counts):
    """The corners of ``pos`` regrouped face by face in a canonical face
    order (see :func:`_weld_canonical`): an index array into ``pos``.

    Faces go by the low corner of their bounding box, then their size, then
    a hash of their corners' values (which ignores where the rings start):
    all taken from the geometry, so the order is the same whatever order a
    reader lists the faces in. Each face keeps its own corner order; two
    faces with the same corners weld alike in either order."""
    import numpy as np
    sizes = np.asarray(ring_sizes, dtype=np.int64)
    counts = np.asarray(ring_counts, dtype=np.int64)
    face_size = np.add.reduceat(sizes, np.cumsum(counts) - counts)
    face_end = np.cumsum(face_size)
    face_start = face_end - face_size
    # +0.0 folds -0.0 into 0.0: one point, one key.
    bits = (pos + np.float32(0.0)).view(np.uint32).astype(np.uint64)
    with np.errstate(over="ignore"):
        h = (bits[:, 0] * np.uint64(0x9E3779B97F4A7C15)
             ^ bits[:, 1] * np.uint64(0xC2B2AE3D27D4EB4F)
             ^ bits[:, 2] * np.uint64(0x165667B19E3779F9))
        h ^= h >> np.uint64(29)
        h *= np.uint64(0xBF58476D1CE4E5B9)
        h ^= h >> np.uint64(32)
        key = np.add.reduceat(h, face_start)
    # Faces swept by the low corner of their box: neighbours weld one after
    # another, as a modeller draws them. (A face order from a hash alone,
    # or sorting the single points, merges more of such fine geometry.)
    low = [np.minimum.reduceat(pos[:, axis].astype(np.float64) + 0.0,
                               face_start) for axis in range(3)]
    faces = np.lexsort((key, face_size, low[2], low[1], low[0]))
    lengths = face_size[faces]
    starts = face_start[faces]
    offsets = np.cumsum(lengths) - lengths
    return np.repeat(starts - offsets, lengths) + np.arange(int(lengths.sum()))


def _weld_canonical(mesh, pos, ring_sizes, ring_counts):
    """``mesh.bulk_weld(pos)``, with the faces welded in a canonical order.

    A weld is greedy: the first point to reach a 0.1 mm cell owns it, and a
    later one within reach of it joins it. On geometry finer than that —
    a stair's rounded nosing, a tiny screw — WHICH points merge then hangs
    on the order the reader listed the faces in, and two readers of the same
    file (the Python and the Rust one list a definition's faces in different
    orders) built different meshes: 23 more edges in one house, thousands in
    another. Welding face by face in an order taken from the geometry
    itself (:func:`_face_order`) makes the mesh a function of the faces
    alone. Returns ``(vertices, inverse)`` in ``pos``'s order, as
    :meth:`Mesh.bulk_weld` does."""
    import numpy as np
    pos = np.ascontiguousarray(pos, dtype=np.float32)
    if len(ring_counts) < 2:
        return mesh.bulk_weld(pos)
    order = _face_order(pos, ring_sizes, ring_counts)
    vertices, ids = mesh.bulk_weld(pos[order])
    inverse = np.empty_like(ids)
    inverse[order] = ids
    return vertices, inverse


def _canonical_corners(mesh, corners, ring_sizes, ring_counts):
    """The small-group form of :func:`_weld_canonical`: weld ``corners``
    (QVector3D, rings concatenated face by face) face by face in a
    canonical order, and return each corner as the position of the vertex
    it welded to — :meth:`Mesh.add_face` then finds those vertices again,
    whatever order the faces come in."""
    spans = []
    ci = ri = 0
    for nr in ring_counts:
        n = sum(ring_sizes[ri:ri + nr])
        ri += nr
        spans.append((ci, ci + n))
        ci += n

    def key(span):
        pts = sorted((p.x() + 0.0, p.y() + 0.0, p.z() + 0.0)
                     for p in corners[span[0]:span[1]])
        low = tuple(min(q[axis] for q in pts) for axis in range(3))
        return (low, span[1] - span[0], pts)

    vertex = mesh.vertex
    out = list(corners)
    for a, b in sorted(spans, key=key):
        for i in range(a, b):
            out[i] = vertex(corners[i]).position
    return out


def _canonical_segments(segments):
    """Loose edges ``(a, b[, layer])`` in a canonical order (see
    :func:`_weld_canonical`): line after line along each chain of lines
    that share an end, each line's ends in the order it is walked, chains
    taken from their free end, the lowest first. Sorting the lines by value
    alone also gives one order, but it hops across a drawing, and the weld
    then merges more of what is finer than its reach (lettering from a
    drawing scaled down) than when a polyline comes end after end, the way
    a file lists it."""
    if not segments:
        return ()

    def xyz(p):
        if hasattr(p, "x"):                    # QVector3D
            return (p.x() + 0.0, p.y() + 0.0, p.z() + 0.0)
        return (float(p[0]) + 0.0, float(p[1]) + 0.0, float(p[2]) + 0.0)

    ends = []
    keys = []
    for segment in segments:
        a, b = xyz(segment[0]), xyz(segment[1])
        ends.append((a, b))
        layer = segment[2] if len(segment) > 2 else None
        keys.append((min(a, b), max(a, b), a, str(layer or "")))
    order = sorted(range(len(segments)), key=keys.__getitem__)
    rank = [0] * len(order)
    for r, i in enumerate(order):
        rank[i] = r
    at: dict = {}
    for i in order:                     # each end's lines, lowest first
        a, b = ends[i]
        at.setdefault(a, []).append(i)
        if b != a:
            at.setdefault(b, []).append(i)
    done = [False] * len(segments)
    out = []

    def walk(i, here):
        # Line after line along the chain, from the end ``here`` of ``i``.
        while i is not None:
            done[i] = True
            a, b = ends[i]
            seg = segments[i]
            if here == a:
                out.append(seg)
                here = b
            else:               # walked backwards: its ends in walk order
                out.append((seg[1], seg[0]) + tuple(seg[2:]))
                here = a
            i = next((j for j in at[here] if not done[j]), None)

    # Chains first from a free end (an end no other line shares), then
    # what is left: closed loops, and branches.
    for start in order:
        if done[start]:
            continue
        a, b = ends[start]
        if len(at[a]) == 1:
            walk(start, a)
        elif len(at[b]) == 1:
            walk(start, b)
    for start in order:
        if not done[start]:
            walk(start, ends[start][0])
    return out


def _scene_hidden_objects(entity_ids, by_skp_id, saves=None):
    """A .skp scene's hidden entities → ``SavedView.hidden_objects``.

    The uids of the groups those entities became. ``saves`` is whether
    the scene saves its hidden objects at all (OpenSKP's
    ``Page.use_hidden_objects``, openskp#660):

    * True: the uids, even none — picking the scene shows every other
      object again, as the scene means;
    * False: ``None``, the view leaves objects alone;
    * None (an older OpenSKP, or a file that does not say): the uids, or
      ``None`` when there are none. An empty list then cannot tell "saves
      them, hides none" from "does not save them", and leaving objects
      alone is the safe reading.

    The ids that name no group are hidden edges and faces (hidden
    geometry), which an import does not hide yet."""
    if saves is False:
        return None
    uids: list = []
    seen: set = set()
    for eid in entity_ids or ():
        for g in by_skp_id.get(eid, ()):
            if g.uid not in seen:
                seen.add(g.uid)
                uids.append(g.uid)
    if saves:
        return uids
    return uids or None


def _apply_payload_inner(scene, payload, progress=None, *, consume=False) -> str:
    import time
    from PySide6.QtGui import QVector3D
    from core.group import Group
    from core.i18n import tr
    from core import openings
    from core.mesh import PAINT_KEYS, Mesh
    from formats import skp_enscape
    from formats.dae import _add_fused
    from formats.fuse import fuse_coplanar_loops, soften_smooth_edges

    groups = payload.get("groups", []) or []
    protos = payload.get("protos", []) or []
    remaining = {}
    if consume:
        for parts in (groups, protos):
            for part in parts:
                key = id(part)
                remaining[key] = remaining.get(key, 0) + 1

    def _release(part):
        if not consume:
            return
        key = id(part)
        remaining[key] -= 1
        if remaining[key]:
            return
        del remaining[key]
        # Replace references; never clear lists another part may share.
        part["faces"] = []
        part.pop("soft_edges", None)
        part.pop("loose_edges", None)

    n_parts = max(1, len(groups) + 2 * len(protos))
    done = [0, 0.0]               # parts built, time of the last report

    def _tick(step=0):
        """Report progress through this stage (0.75 → 0.96 of the bar),
        throttled so the event loop is pumped without slowing the build."""
        done[0] += step
        if progress is None:
            return
        now = time.monotonic()
        if now - done[1] < 0.15:
            return
        done[1] = now
        progress(0.75 + 0.21 * min(1.0, done[0] / n_parts),
                 "Building geometry…")

    def _q(p):
        # Payload corners are plain [x, y, z] lists from the openskp
        # adapter, or QVector3D from the image-quad path — normalize for
        # the QVector3D-based fuse/add_face clean-up below.
        return p if hasattr(p, "x") else QVector3D(p[0], p[1], p[2])

    def _add_lines(mesh, loose_edges):
        """Add loose edges, preserving their optional layer name — in a
        canonical order (see :func:`_weld_canonical`), so the welds and the
        layer a repeated line keeps do not hang on the reader's order."""
        for segment in _canonical_segments(loose_edges):
            if len(segment) == 3:
                a, b, layer = segment
            else:
                a, b = segment
                layer = None

            try:
                edge = mesh.add_edge(_q(a), _q(b))
                if layer:
                    edge.layer = layer
            except ValueError:      # endpoints weld to one vertex
                continue

    def _build_mesh(faces, soft_edges=None, loose_edges=None):
        mesh = _build_faces(faces, soft_edges)
        _add_lines(mesh, loose_edges)
        return mesh

    def _build_faces(faces, soft_edges=None):
        mesh = Mesh()
        if soft_edges is not None:
            # The backend carried the file's ORIGINAL polygons plus the
            # file's own per-edge display flags — add everything as-is and
            # soften exactly the flagged edges. No coplanar fusion: the .skp
            # format keeps coplanar same-material faces separate with their
            # edges visible (glass mullions, beam/column lines), so fusing them
            # dissolved real user lines. Built in one vectorized bulk pass —
            # the per-face add_face welding dominated big imports.
            from core.topology import _maximal_holes
            from formats.skp_coordinates import flatten_rings
            flat_rings: list = []
            corner_count = 0
            ring_sizes: list = []
            ring_counts: list = []
            attrs_list: list = []
            for outer, holes, attrs in faces:
                if holes and len(holes) > 1:
                    try:
                        holes = _maximal_holes(
                            [[QVector3D(*p) for p in h] for h in holes])
                        holes = [[p.toTuple() for p in h] for h in holes]
                    except Exception:  # noqa: BLE001 — degenerate hole ring
                        continue       # add_face would have raised: skip face
                rings = [outer] + [h for h in (holes or [])]
                ring_counts.append(len(rings))
                for r in rings:
                    ring_sizes.append(len(r))
                    flat_rings.append(r)
                    corner_count += len(r)
                attrs_list.append(attrs)
            bulk = None
            if ring_counts:
                if corner_count >= 1024:          # corners; bulk wins above ~700
                    vertices, inverse = _weld_canonical(
                        mesh, flatten_rings(flat_rings, corner_count),
                        ring_sizes, ring_counts)
                    edge_map = {}
                    mesh.add_faces_welded(vertices, inverse, ring_sizes,
                                          ring_counts, attrs_list, edge_map=edge_map)
                    bulk = vertices, edge_map
                else:
                    # Small group: the bulk pass's fixed NumPy cost loses to
                    # the plain per-face walk (a file with a thousand small
                    # groups pays that fixed cost a thousand times).
                    corners = _canonical_corners(
                        mesh, [_q(p) for ring in flat_rings for p in ring],
                        ring_sizes, ring_counts)
                    ci = 0
                    ri = 0
                    for fi, nr in enumerate(ring_counts):
                        rings = []
                        for k in range(nr):
                            n = ring_sizes[ri + k]
                            rings.append(corners[ci:ci + n])
                            ci += n
                        ri += nr
                        try:
                            face = mesh.add_face(rings[0], rings[1:] or None)
                        except Exception:  # noqa: BLE001 — degenerate
                            continue
                        if attrs_list[fi]:
                            face.attrs.update(attrs_list[fi])
            if soft_edges and bulk is not None:
                _soften_bulk_edges(mesh, *bulk, soft_edges, _tick)
            elif soft_edges:
                # Soften through the WELD itself: resolve each flagged
                # segment's endpoints to their shared vertices and mark that
                # edge — the weld tolerance is the matching tolerance, so
                # float noise between the payload's segment coordinates and
                # the stored vertex positions can never drop a flag (the old
                # rounded-cell comparison could).
                for k, (a, b) in enumerate(soft_edges):
                    if not k & 4095:
                        _tick()     # one group can carry 1.7 M flags
                    va = mesh.vertex_at(QVector3D(a[0], a[1], a[2]))
                    vb = mesh.vertex_at(QVector3D(b[0], b[1], b[2]))
                    if va is None or vb is None or va is vb:
                        continue
                    e = mesh.find_edge(va, vb)
                    if e is not None:
                        e.soft = True
            return mesh
        # Legacy payloads without edge flags: the DAE-style clean-up.
        # Fusion works on plain loops; faces with holes (window rings) keep
        # their explicit topology and are added directly.
        raw = [([_q(p) for p in outer], attrs)
               for outer, holes, attrs in faces if not holes]
        for item in fuse_coplanar_loops(raw):
            _add_fused(mesh, [item])
        for outer, holes, attrs in faces:
            if not holes:
                continue
            try:
                face = mesh.add_face([_q(p) for p in outer],
                                     [[_q(p) for p in h] for h in holes])
            except Exception:  # noqa: BLE001 — skip a degenerate polygon
                continue
            if attrs:
                face.attrs.update(attrs)
        soften_smooth_edges(mesh)
        return mesh

    # The file's named materials join the scene registry (core.materials).
    # register() dedups: an identical re-import merges silently; a name
    # collision with a DIFFERENT recipe lands as "name (2)" and the faces
    # about to be built are remapped to the final name (their attrs dicts
    # are shared per material, so each is rewritten once, by identity).
    if payload.get("materials"):
        from core.materials import Material, register
        if not hasattr(scene, "materials") or scene.materials is None:
            scene.materials = {}
        remap: dict = {}
        for raw in payload["materials"]:
            mat = Material.from_dict(raw)
            if not mat.name:
                continue
            final = register(scene.materials, mat)
            if final != mat.name:
                remap[mat.name] = final
        if remap:
            seen: set = set()
            containers = list(payload.get("groups", []) or []) + \
                list(payload.get("protos", []) or [])
            for group in containers:
                for _outer, _holes, attrs in group.get("faces", []) or []:
                    if attrs and id(attrs) not in seen:
                        seen.add(id(attrs))
                        if attrs.get("mat") in remap:
                            attrs["mat"] = remap[attrs["mat"]]

    # Register folders before their layers, including empty folders. Existing
    # folders keep the hierarchy the user chose before this import.
    if payload.get("layer_folders"):
        from core.layers import folders_of, move_folder
        known_folders = set(folders_of(scene))
        added_folders = set()
        for raw in payload["layer_folders"]:
            name = raw.get("name")
            if isinstance(name, str) and name and name not in known_folders:
                scene.layer_folders.append(name)
                known_folders.add(name)
                added_folders.add(name)
        for raw in payload["layer_folders"]:
            if raw.get("name") in added_folders and raw.get("parent"):
                move_folder(scene, raw["name"], raw["parent"])

    # The file's layers (.skp tags) join the scene's layer list, keeping
    # their visibility and colour — layers already present are left untouched
    # (a re-import must not replace the user's display settings).
    if payload.get("layers"):
        from core.layers import Layer
        known = {ly.name for ly in scene.layers}
        for raw in payload["layers"]:
            if raw.get("name") and raw["name"] not in known:
                scene.layers.append(Layer.from_dict(raw))
                known.add(raw["name"])

    # Linear dimensions (.skp dimension entities): world endpoints + an
    # offset. IngeTrazo's Dimension carries the offset as a VECTOR from
    # the a–b segment to the dimension line. The adapter resolves that
    # vector itself when the file states the dimension's constraint
    # axis (#1226); otherwise turn the .skp scalar into the in-plane
    # perpendicular direction × distance here, as before.
    if payload.get("dimensions"):
        from PySide6.QtGui import QVector3D
        from core.dimension import Dimension
        for raw in payload["dimensions"]:
            a = QVector3D(*raw["a"])
            b = QVector3D(*raw["b"])
            seg = b - a
            if seg.length() < 1e-9 or raw.get("hidden"):
                continue
            layer = raw.get("layer") or None
            if raw.get("offset_vector"):
                scene.dimensions.append(
                    Dimension(a, b, QVector3D(*raw["offset_vector"]),
                              layer=layer))
                continue
            n = QVector3D(*raw["normal"]) if raw.get("normal") \
                else QVector3D(0.0, 0.0, 1.0)
            perp = QVector3D.crossProduct(n, seg)
            if perp.length() < 1e-9:               # normal ∥ segment: fall back
                perp = QVector3D.crossProduct(QVector3D(0.0, 0.0, 1.0), seg)
            if perp.length() < 1e-9:
                perp = QVector3D.crossProduct(QVector3D(1.0, 0.0, 0.0), seg)
            perp.normalize()
            scene.dimensions.append(
                Dimension(a, b, perp * float(raw.get("offset", 0.0)),
                          layer=layer))

    # Leader texts (.skp text entities): the anchor is the pointed-at
    # spot and the label floats at its world "label" position (leader line
    # joins them) — screen texts carry no label position and float at the
    # anchor itself.
    if payload.get("texts"):
        from PySide6.QtGui import QVector3D
        from core.textlabel import TextLabel
        for raw in payload["texts"]:
            if raw.get("hidden"):
                continue
            anchor = QVector3D(*raw["anchor"])
            label = QVector3D(*raw["label"]) if raw.get("label") else anchor
            scene.text_labels.append(TextLabel(
                anchor, label - anchor, raw["text"],
                layer=raw.get("layer") or None))

    # The file's entity ids → the groups they became, for the scenes that
    # hide them. One id can be several groups: a placement inside a
    # component is one in every copy of the component.
    by_skp_id: dict = {}

    def _mark(g, ids, hidden):
        """A .skp placement's entity ids and Hide onto its group."""
        if hidden:
            g.hidden = True
        for eid in ids or ():
            by_skp_id.setdefault(eid, []).append(g)

    first_group = len(scene.groups)
    dynamic = payload.get("dynamic") or {}
    dyn_instances = dynamic.get("instances") or {}

    def _dynamic_ext(g, pr, ids):
        """The Dynamic Components data of a placement, where the
        dynamic-components engine reads it (``core.dynamic``)."""
        part = pr.get("dynamic")
        own = dyn_instances.get(ids[0]) if ids else None
        if part is None and own is None:
            return
        data = {"definition": pr.get("name") or "",
                "definition_guid": "", "instance_guid": "",
                "is_group": not pr.get("component", True),
                "definition_attributes": {}, "instance_attributes": {}}
        data.update(part or {})
        data.update(own or {})
        g.ext = {**(g.ext or {}), "skp_dc_import": data}

    enscape_instances = payload.get("enscape_instances") or {}
    light_names = {"point": tr("Point light"), "spot": tr("Spot"),
                   "area": tr("Area")}

    def _enscape_ext(g, pr, ids):
        """A placement's render light or library stand-in; its own data
        wins over its definition's."""
        own = enscape_instances.get(ids[0]) if ids else None
        skp_enscape.mark_group(
            g, {**(pr.get("enscape") or {}), **(own or {})}, light_names)

    root_group = None
    for gp in groups:
        _tick(1)
        mesh = _build_mesh(gp["faces"], gp.get("soft_edges"),
                           gp.get("loose_edges"))
        _release(gp)
        if mesh.faces or mesh.edges:        # a group of lines is one too
            g = Group(mesh, name=gp.get("name"))
            _mark(g, gp.get("skp_ids"), gp.get("hidden"))
            if gp.get("layer"):
                g.layer = gp["layer"]
            axes = gp.get("axes")
            if isinstance(axes, list) and len(axes) == 16:
                # The .skp instance's transformation, kept as the
                # group's own axes (issue #44) — its mesh stays in world
                # coordinates. Column-major, as QMatrix4x4.data() wrote it.
                from PySide6.QtGui import QMatrix4x4
                m = QMatrix4x4(*[axes[c * 4 + r] for r in range(4)
                                 for c in range(4)])
                if not m.isIdentity():
                    g.axes = m
            if gp.get("billboard"):
                # Image-entity cutout (photo person/animal/tree): the real
                # geometry turns toward the camera each frame, like the DAE
                # face-me import.
                g.billboard = "mesh"
            scene.groups.append(g)
            if gp.get("root"):
                root_group = g
    # Shared components: ONE prototype mesh (local coordinates), one Group per
    # placement with only a local->world matrix (Components v1 instances). A
    # prototype may PLACE other prototypes — the sharing a component already
    # has inside itself — and those become the instance's ``children``, one
    # object to the user however deep the tree.
    proto_meshes = []
    for pr in protos:
        _tick(1)
        proto_meshes.append(_build_mesh(pr["faces"], pr.get("soft_edges"),
                                        pr.get("loose_edges")))
        if "asset" in (pr.get("enscape") or {}):
            skp_enscape.strip_paint(proto_meshes[-1], PAINT_KEYS)
        _release(pr)

    def _place(idx, xf, layer=None, depth=0, name=None, ids=(),
               hidden=False):
        pr = protos[idx]
        # The placement's own name (what the user called the group or
        # copy), else the definition's.
        g = Group(proto_meshes[idx], name=name or pr.get("name"))
        g.xform = xf
        # A .skp GROUP stays a group: only a component definition is one.
        g.component = bool(pr.get("component", True))
        if g.component and pr.get("name"):
            # The definition's name stays apart from the copy's (#199):
            # ten «Puerta» copies named «Puerta izquierda», «Puerta
            # derecha»… keep both.
            g.definition = pr["name"]
        if layer:
            g.layer = layer
        _mark(g, ids, hidden)
        _dynamic_ext(g, pr, ids)
        _enscape_ext(g, pr, ids)
        if pr.get("cuts_opening"):
            openings.mark_imported(g)
        if depth < 32:      # a malformed file must not spin
            g.adopt(_place(kid["proto"], kid["xform"], kid.get("layer"),
                           depth + 1, kid.get("name"),
                           kid.get("skp_ids") or (),
                           bool(kid.get("hidden")))
                    for kid in pr.get("children", []) or [])
        return g

    def _nth(values, i, default=None):
        return values[i] if i < len(values) else default

    for idx, pr in enumerate(protos):
        if not proto_meshes[idx].faces and not proto_meshes[idx].edges \
                and not (pr.get("children") or []):
            continue
        _tick(1)
        layers = pr.get("instance_layers") or []
        names = pr.get("instance_names") or []
        skp_ids = pr.get("instance_skp_ids") or []
        hides = pr.get("instance_hidden") or []
        for i, xf in enumerate(pr.get("instances", []) or []):
            g = _place(idx, xf, _nth(layers, i), name=_nth(names, i),
                       ids=_nth(skp_ids, i) or (),
                       hidden=bool(_nth(hides, i)))
            scene.groups.append(g)

    if any(pr.get("cuts_opening") for pr in protos):
        openings.cut_imported(scene.groups[first_group:], root_group)

    model_da = dynamic.get("model")
    if model_da and len(scene.groups) > first_group:
        # A dynamic component saved as its own file: the file IS the
        # component. The file keeps its top-level attributes, formulas and
        # options on the MODEL, and importing the file inserts ONE component
        # whose definition takes them. Left loose, the parts would have no
        # parent, and every formula that refers to it would break.
        from PySide6.QtGui import QMatrix4x4
        kids = scene.groups[first_group:]
        del scene.groups[first_group:]
        for kid in kids:
            if kid.xform is None:     # a mesh already in world coordinates
                kid.xform = QMatrix4x4()
        name = str(model_da.get("_name") or "").strip() \
            or dynamic.get("name") or "Component"
        wrapper = Group(Mesh(), name=name)
        wrapper.xform = QMatrix4x4()
        wrapper.component = True
        wrapper.definition = name
        wrapper.ext = {"skp_dc_import": {
            "definition": dynamic.get("name") or name,
            "definition_guid": "", "instance_guid": "", "is_group": False,
            "definition_attributes": model_da, "instance_attributes": {}}}
        wrapper.adopt(kids)
        scene.groups.append(wrapper)

    # The model's section planes (#1329). The file's active plane cuts
    # unless the model already has a cut of its own; a plane the model
    # already holds (same name, place and side: a re-import) is not doubled.
    plane_uids = _apply_section_planes(scene, payload.get("section_planes"))

    # The file's saved scenes become saved views (camera + hidden layers +
    # hidden objects); a view whose name already exists is left alone
    # (re-import). After the groups, which the hidden objects name.
    if payload.get("scenes"):
        from core.saved_views import from_lookat
        existing = {v.name for v in scene.saved_views}
        for raw in payload["scenes"]:
            if raw.get("name") in existing:
                continue
            view = from_lookat(
                raw["name"], raw["eye"], raw["target"],
                raw.get("up") or (0.0, 0.0, 1.0),
                fov_deg=raw.get("fov", 45.0),
                perspective=not raw.get("parallel", False),
                ortho_height=raw.get("ortho_height") or None,
                hidden_layers=raw.get("hidden_layers"))
            view.hidden_objects = _scene_hidden_objects(
                raw.get("hidden_entities"), by_skp_id,
                raw.get("saves_hidden_objects"))
            if "section_plane" in raw:
                # The scene saves its section state: the plane it cuts
                # with, or no cut (an id the import did not keep: no cut).
                view.section = {"active": plane_uids.get(raw["section_plane"])}
            scene.saved_views.append(view)
            existing.add(raw["name"])
    if consume:
        # Names/children/instances stay available until every placement exists.
        payload["groups"] = []
        payload["protos"] = []
    back = payload.get("back_color")
    if back and getattr(scene, "back_face_color", None) is None:
        # Adopt the file's style back-face colour so unpainted faces seen
        # from behind read like they did for the author.
        scene.back_face_color = tuple(back)
    for dim in scene.dimensions:        # groups are in: hold their vertices
        if hasattr(dim, "bind"):
            dim.bind(scene)
    scene.version += 1
    return payload.get("backend", "?")


def _apply_section_planes(scene, entries) -> dict:
    """Add the payload's section planes to ``scene``; ``{file id: plane
    uid}`` for the scenes that name them."""
    if not entries:
        return {}
    from PySide6.QtGui import QVector3D

    from core.section import SectionPlane

    def key(point, normal, name, symbol):
        return (name, symbol, tuple(round(v, 6) for v in point),
                tuple(round(v, 6) for v in normal))

    model_planes = [sp for sp in scene.section_planes
                    if getattr(sp, "owner", None) is None]
    held = {key((sp.point.x(), sp.point.y(), sp.point.z()),
                (sp.normal.x(), sp.normal.y(), sp.normal.z()),
                sp.name, sp.symbol): sp for sp in model_planes}
    cutting = any(sp.active for sp in model_planes)
    uids, active = {}, None
    for raw in entries:
        k = key(raw["point"], raw["normal"], raw.get("name", ""),
                raw.get("symbol", ""))
        sp = held.get(k)
        if sp is None:
            sp = SectionPlane(QVector3D(*raw["point"]),
                              QVector3D(*raw["normal"]),
                              name=raw.get("name", ""),
                              symbol=raw.get("symbol", ""),
                              hidden=bool(raw.get("hidden")))
            sp.layer = raw.get("layer") or None
            scene.section_planes.append(sp)
            held[k] = sp
            if raw.get("active") and not cutting:
                active = sp
        if raw.get("id") is not None:
            uids[raw["id"]] = sp.uid
    if active is not None:
        scene.set_active_section(active)
    return uids


def load_skp(scene, path, progress=None) -> str:
    """Convenience: :func:`parse_skp` then :func:`apply_payload` into ``scene``.
    Returns the backend name; raises :class:`NeedsConverter` if none applies.
    (The UI splits these two so the heavy parse runs outside the undo history.)"""
    return apply_payload(scene, parse_skp(path, progress=progress))
