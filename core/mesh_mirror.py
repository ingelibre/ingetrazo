# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The mesh's mirror in the Rust engine: the scans that cost by the size
of the WHOLE mesh ask it which few faces or vertices they need to look at
(0.6.4).

``Vertex``, ``Edge``, ``Face`` and the three lists of a :class:`core.mesh.
Mesh` stay the model — nothing here replaces them, and an extension that
writes them by hand (``mesh.faces[:] = …``, ``v.position = q``, a loop
edited in place) is as right as it was. The mirror is a copy of what a scan
reads — positions, rings and edge ends as flat arrays inside Rust — and it
is **brought up to date at every question**: the kernel re-reads every
position and every ring of the live objects before it answers (see
``rust/ingetrazo_core/src/meshmirror.rs``), so there is no way to ask a
stale mirror. That read is the price (about 0.2 µs a vertex and 0.05 µs a
corner) and it is what makes a write by hand as visible as
``Mesh.move_vertex``; what the mirror remembers only lets it count what it
met (:func:`counts`).

Every function here answers ``None`` when the mirror is off or abstains,
and the caller then walks the whole list as it always did — that walk IS
the Python twin. An answer is either

* a **superset** of what the scan would act on, in list order
  (:func:`faces_near_keys`, :func:`vertices_near_keys`): the caller runs
  its own test, unchanged, on those alone — a face or vertex left out is
  one the test would have passed over without doing anything; or
* a **table** of the very numbers the twin builds (:func:`face_boxes`,
  :func:`edge_table`, :func:`sorted_keys`, :func:`weld_scan`).

Switches: the family is ``meshmirror`` in :mod:`core.topo_native`
(``INGETRAZO_TOPO=-mirror`` turns it off; never used with the Python
engine). ``INGETRAZO_MIRROR_CHECK=1`` compares, after every question, what
the mirror holds with a reading of the mesh made from nothing in Python,
and each answer with what the whole walk gives — :class:`MirrorMismatch`
when they differ.
"""
from __future__ import annotations

import os
import weakref

from core import topo_native

FAMILY = "meshmirror"
#: The ``MESHMIRROR_API`` of the module this file was written against.
API = 1

#: mesh → its MeshMirror (dies with the mesh).
_mirrors: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()

#: What the check mode did: [mirrors compared, answers compared].
checks = [0, 0]


class MirrorMismatch(AssertionError):
    """``INGETRAZO_MIRROR_CHECK``: the mirror, or an answer of it, is not
    what Python reads from the mesh."""


def _check_on() -> bool:
    return os.environ.get("INGETRAZO_MIRROR_CHECK") == "1"


def _strict() -> bool:
    return os.environ.get("INGETRAZO_TOPO_STRICT") == "1"


def counts() -> dict:
    """What the mirrors met since the process started: how many times one
    was read (``syncs``), and of those how many found the mesh as it was
    (``clean``), changed along with ``Mesh._mut_serial`` (``changed``),
    changed behind it — a write by hand, or one of the core's own that
    does not count itself (``by_hand``) — or had nothing to compare with
    (``built``)."""
    from core import _native
    mod = _native.native
    fn = getattr(mod, "meshmirror_counts", None) if mod is not None else None
    got = list(fn()) if fn is not None else [0] * 5
    return dict(zip(("syncs", "clean", "changed", "by_hand", "built"), got),
                checked=checks[0], answers_checked=checks[1])


def _module():
    """The native module when the mirror may be used now, else ``None``."""
    if not topo_native.enabled(FAMILY):
        return None
    from core import _native
    mod = _native.native
    if getattr(mod, "MESHMIRROR_API", None) != API:
        return None
    return mod


def enabled() -> bool:
    return _module() is not None


def _lists(mesh, faces: bool, edges: bool) -> tuple:
    """What a kernel reads of the mesh, listed here because a comprehension
    reads a slot faster than the C API does."""
    verts = mesh.vertices
    pos = [v.position for v in verts]
    loops = holes = v0s = v1s = None
    if faces:
        fs = mesh.faces
        loops = [f.loop for f in fs]
        holes = [f.hole_loops for f in fs]
    if edges:
        es = mesh.edges
        v0s = [e.v0 for e in es]
        v1s = [e.v1 for e in es]
    return (verts, pos, loops, holes, v0s, v1s, mesh._mut_serial)


def _call(name: str, mesh, faces: bool, edges: bool, *args):
    """Ask kernel ``name`` about ``mesh`` as it is now. ``None``: off,
    abstained or failed — the caller walks the lists."""
    mod = _module()
    if mod is None:
        return None
    try:
        mm = _mirrors.get(mesh)
        if mm is None:
            mm = _mirrors[mesh] = mod.MeshMirror()
        lists = _lists(mesh, faces, edges)
    except Exception:  # noqa: BLE001 — not a mesh the mirror can read
        if _strict():
            raise
        return None
    plan = topo_native.call(FAMILY, name, mm, lists, *args)
    if _check_on():
        _check_mirror(mm, mesh, faces, edges)
    return plan


# ---- The check mode ----------------------------------------------------------

def read_py(mesh, faces: bool = True, edges: bool = True) -> tuple:
    """The mesh as the mirror should hold it, read from nothing in Python:
    ``(positions (V,3), vertex ids, ring starts per face, corner starts per
    ring, corners, edge ends (E,2))`` — a part not asked for is ``None``."""
    import numpy as np
    verts = mesh.vertices
    at: dict = {}
    for i, v in enumerate(verts):
        at.setdefault(id(v), i)
    pos = np.array([v.position.toTuple() for v in verts],
                   dtype=np.float64).reshape(-1, 3)
    fring = roff = corner = ends = None
    if faces:
        fring, roff, corner = [0], [0], []
        for f in mesh.faces:
            for ring in (f.loop, *f.hole_loops):
                corner.extend(at.get(id(v), -1) for v in ring)
                roff.append(len(corner))
            fring.append(len(roff) - 1)
        fring, roff, corner = (np.array(a, dtype=np.int64)
                               for a in (fring, roff, corner))
    if edges:
        ends = np.array([(at.get(id(e.v0), -1), at.get(id(e.v1), -1))
                         for e in mesh.edges], dtype=np.int64).reshape(-1, 2)
    return pos, [id(v) for v in verts], fring, roff, corner, ends


def _check_mirror(mm, mesh, faces: bool, edges: bool) -> None:
    import numpy as np
    try:
        got = mm.dump()
    except ValueError:
        return                  # the kernel failed before it read: no mirror
    want = read_py(mesh, faces, edges)
    names = ("positions", "vertex ids", "ring starts", "corner starts",
             "corners", "edge ends")
    checks[0] += 1
    for name, g, w in zip(names, got, want):
        if w is None:
            continue
        if g is None:
            raise MirrorMismatch("the mirror did not read the %s" % name)
        if name == "vertex ids":
            same = list(g) == list(w)
        else:
            g, w = np.asarray(g), np.asarray(w)
            same = g.shape == w.shape and g.tobytes() == w.tobytes()
        if not same:
            raise MirrorMismatch("the mirror's %s are not the mesh's" % name)


def _answer(what: str, ok: bool) -> None:
    checks[1] += 1
    if not ok:
        raise MirrorMismatch("the mirror's answer differs from the walk: %s"
                             % what)


# ---- Supersets ---------------------------------------------------------------

def _keys_array(keys):
    import numpy as np
    return np.array(list(keys), dtype=np.float64).reshape(-1, 3)


def vertices_near_keys(mesh, keys):
    """The vertices of ``mesh``, in list order, whose
    ``core.topology._key(v.position)`` can be in ``keys`` — every one that
    is, and maybe a neighbour. ``None``: ask every vertex."""
    if _module() is None:
        return None
    try:
        arr = _keys_array(keys)
    except (TypeError, ValueError):
        return None
    idx = _call("meshmirror_vertices_near", mesh, False, False, arr)
    if idx is None:
        return None
    verts = mesh.vertices
    out = [verts[i] for i in idx]
    if _check_on():
        from core.topology import _key
        got = set(map(id, out))
        _answer("vertices near keys",
                all(id(v) in got for v in verts if _key(v.position) in keys))
    return out


def faces_near_keys(mesh, keys, holes: bool = False):
    """The faces of ``mesh``, in list order, that can have a corner whose
    ``core.topology._key`` is in ``keys`` — on the outer loop, or on a
    hole too with ``holes``. Every one that has, and maybe a neighbour.
    ``None``: ask every face."""
    if _module() is None:
        return None
    try:
        arr = _keys_array(keys)
    except (TypeError, ValueError):
        return None
    idx = _call("meshmirror_faces_near", mesh, True, False, arr, bool(holes))
    if idx is None:
        return None
    faces = mesh.faces
    out = [faces[i] for i in idx]
    if _check_on():
        from core.topology import _key
        got = set(map(id, out))
        _answer("faces near keys", all(
            id(f) in got for f in faces
            if any(_key(v.position) in keys
                   for lp in ((f.loop, *f.hole_loops) if holes else (f.loop,))
                   for v in lp)))
    return out


# ---- Tables ------------------------------------------------------------------

def face_boxes(mesh):
    """``(lo, hi, bare)`` of ``core.topology.corner_boxes(mesh.faces)`` —
    the very numbers — or ``None``."""
    got = _call("meshmirror_face_boxes", mesh, True, False)
    if got is not None and _check_on():
        from core.topology import corner_boxes_py
        _, lo, hi, bare = corner_boxes_py(mesh.faces)
        _answer("face boxes", bool((got[0] == lo).all() and (got[1] == hi).all()
                                   and (got[2] == bare).all()))
    return got


def edge_table(mesh):
    """``(positions (V,3) float64, ends (E,2) int64)``: where each vertex
    of ``mesh.vertices`` is and which two each edge of ``mesh.edges``
    joins — or ``None``."""
    return _call("meshmirror_edge_table", mesh, False, True)


def sorted_keys(mesh):
    """``tuple(sorted(core.topology._key(v.position) for v in
    mesh.vertices))`` — or ``None``."""
    arr = _call("meshmirror_sorted_keys", mesh, False, False)
    if arr is None:
        return None
    out = tuple(map(tuple, arr.tolist()))
    if _check_on():
        from core.topology import _key
        _answer("sorted keys",
                out == tuple(sorted(_key(v.position) for v in mesh.vertices)))
    return out


def weld_scan(mesh):
    """What ``Mesh.weld_coincident`` asks before it walks anything:
    ``(shared, beside)`` — the indices (ascending) of the vertices whose
    weld cell another vertex of the mesh is in, and of those with a cell
    the registry holds among their 26 neighbours
    (``core.mesh._cells_beside_held``). ``None``: walk."""
    if _module() is None:
        return None
    import numpy as np
    from itertools import chain
    reg = mesh._registry
    try:
        held = np.fromiter(chain.from_iterable(reg), dtype=np.int64,
                           count=3 * len(reg)).reshape(-1, 3)
    except (TypeError, ValueError, OverflowError):
        return None
    got = _call("meshmirror_weld_scan", mesh, False, False, held)
    if got is not None and _check_on():
        from core.mesh import _cells_beside_held, _key
        keys = [_key(v.position) for v in mesh.vertices]
        seen: dict = {}
        for k in keys:
            seen[k] = seen.get(k, 0) + 1
        offsets = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                   for dz in (-1, 0, 1) if (dx, dy, dz) != (0, 0, 0)]
        _answer("weld scan", (
            got[0] == [i for i, k in enumerate(keys) if seen[k] > 1]
            and got[1] == _cells_beside_held(keys, reg, offsets)))
    return got
