# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Solid booleans on groups and components — the classic Solid Tools.

Outer Shell, Union, Subtract, Trim, Intersect and Split, with the
classic rules:

* A **solid** is a group or component instance with a closed volume: every
  edge borders exactly two faces, no stray edges, no groups nested inside.
* The result is always a **group** (a component instance used as input is
  replaced by a group; its definition and other instances do not change).
* Every face keeps the material it had; the faces a cut creates take the
  material of the solid that cut them. A container's paint is baked onto
  the faces that wore it.
* Subtract: the FIRST solid cuts the SECOND and disappears. Trim: the same,
  the cutter stays. Split: A−B, B−A and A∩B, three groups. Outer Shell:
  the union without anything inside (inner voids go too); Union keeps them.

Deviation, on purpose: the result goes on the layer of the solid that
receives the operation, not on the current layer (a habit of the classic
tool that its users complain about).

The arithmetic is manifold3d (Apache-2.0, the kernel of OpenSCAD and
Blender's booleans): robust on the coincident faces and shared edges real
models are full of. Each triangle carries the id of the face it came from,
which is how materials survive; the result's triangles are merged back into
clean polygons with holes by ``formats.fuse`` (coplanar, same material), and
the seams of curved surfaces stay soft.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtGui import QVector3D

from core.group import Group, world_mesh
from core.mesh import Mesh

#: Operations, in the classic order.
OUTER_SHELL, UNION, SUBTRACT, TRIM, INTERSECT, SPLIT = (
    "outer_shell", "union", "subtract", "trim", "intersect", "split")
OPS = (OUTER_SHELL, UNION, SUBTRACT, TRIM, INTERSECT, SPLIT)

#: The group names given to the results (translated where shown).
RESULT_NAMES = {OUTER_SHELL: "Outer shell", UNION: "Union",
                SUBTRACT: "Difference", TRIM: "Trimmed",
                INTERSECT: "Intersection", SPLIT: "Split"}


class SolidError(Exception):
    """An operation that cannot run; the message is for the user."""


# ---- What is a solid ---------------------------------------------------------

def _lazily_open(mesh) -> bool:
    """Whether a still-unbuilt mesh already shows it is no solid: an edge not
    between exactly two faces (no face of a document read back is interior).
    Selecting a big group built it, and its copy in the world when placed,
    only for the panel to say nothing about a volume (#1092)."""
    from core.lazy_mesh import plan_of
    plan = plan_of(mesh)
    return plan is not None and bool((np.diff(plan.ef_start) != 2).any())


def solid_report(mesh) -> tuple[bool, float | None]:
    """``(is_solid, volume)`` for a mesh: every edge between exactly two
    faces, no stray edges, at least one face. Volume in m³ when solid."""
    if _lazily_open(mesh):
        return False, None
    if not mesh.faces:
        return False, None
    for e in mesh.edges:
        n = sum(1 for f in e.faces if not getattr(f, "interior", False))
        if n != 2:
            return False, None
    from core.bim import face_set_volume
    vol = face_set_volume([f for f in mesh.faces
                           if not getattr(f, "interior", False)])
    if vol is None or vol <= 1e-12:
        return False, None
    return True, vol


def is_solid(group) -> bool:
    return solid_volume(group) is not None


def solid_volume(group) -> float | None:
    """The group's volume when it is a solid (a «Solid Group»),
    else ``None``. Nested groups disqualify it."""
    if not isinstance(group, Group) or getattr(group, "children", None):
        return None
    if _lazily_open(group.mesh):
        return None
    ok, vol = solid_report(world_mesh(group))
    return vol if ok else None


#: From this many faces on, the volume is worked out in slices
#: (:func:`volume_steps`): the walk of a tube frame of 305 860 faces took
#: ten seconds, in the middle of a click (#1583).
SLICED_FROM = 5000


def volume_key(group) -> tuple:
    """What :func:`solid_volume` depends on, ``mesh`` first: equal keys give
    the same volume, whatever else changed in the scene. The position of a
    placement is not in it (a move keeps the volume); its scale is."""
    from core.group import np_affine
    from core.lazy_mesh import plan_of
    mesh, m = group.mesh, getattr(group, "xform", None)
    kids = bool(getattr(group, "children", None))
    # A face turned over, marked as a partition or given a hole moves no
    # vertex, so not every one of those edits bumps the serial.
    faces = 0 if kids or plan_of(mesh) is not None else hash(tuple(
        (f.interior, len(f.hole_loops), id(f.loop[0]), id(f.loop[1]))
        for f in mesh.faces))
    return (mesh, getattr(mesh, "_mut_serial", None), kids, faces,
            None if m is None else np_affine(m)[0].tobytes())


def volume_steps(group):
    """:func:`solid_volume` of a group without nested ones as a generator:
    it yields between slices of work and returns the volume or ``None``.
    Nothing may change the mesh meanwhile (compare :func:`volume_key`)."""
    from core.lazy_mesh import plan_of
    mesh, m = group.mesh, getattr(group, "xform", None)
    plan = plan_of(mesh)
    if plan is not None:
        if bool((np.diff(plan.ef_start) != 2).any()):
            return None
        pos, corners = plan.pos, plan.corners
        sizes, counts = plan.ring_sizes, plan.ring_counts
        nedges = len(plan.edges)
    else:
        flat, sizes, counts, index, points = [], [], [], {}, []
        for k, f in enumerate(mesh.faces):
            if k % 2000 == 0:
                yield
            if f.interior:
                continue
            rings = (f.loop, *f.hole_loops)
            counts.append(len(rings))
            for ring in rings:
                sizes.append(len(ring))
                for v in ring:
                    at = index.get(v)
                    if at is None:
                        at = index[v] = len(points)
                        points.append(v.position.toTuple())
                    flat.append(at)
        nedges = len(mesh.edges)
        pos = np.array(points, dtype=np.float64).reshape((-1, 3))
        corners = np.array(flat, dtype=np.int64)
    sizes = np.asarray(sizes, dtype=np.int64)
    counts = np.asarray(counts, dtype=np.int64)
    if not len(counts):
        return None
    yield
    # Every ring's sides, and the face each belongs to.
    start = np.r_[0, np.cumsum(sizes)[:-1]]
    ring = np.repeat(np.arange(len(sizes)), sizes)
    face = np.repeat(np.arange(len(counts)), counts)[ring]
    nxt = np.arange(len(corners)) + 1
    nxt[start + sizes - 1] = start
    a, b = corners, corners[nxt]
    side = np.minimum(a, b) * len(pos) + np.maximum(a, b)
    yield
    order = np.argsort(side, kind="stable")
    yield
    side, face = side[order], face[order]
    if len(side) % 2 or len(side) != 2 * nedges:
        return None
    pairs = side.reshape((-1, 2))
    if ((pairs[:, 0] != pairs[:, 1]).any()
            or (pairs[1:, 0] == pairs[:-1, 0]).any()
            or (face.reshape((-1, 2))[:, 0] == face.reshape((-1, 2))[:, 1]).any()):
        return None
    yield
    # Each ring's vector area; a hole counts against its face's outer ring,
    # whichever way it winds.
    first = pos[corners[start]][ring]
    area = np.zeros((len(sizes), 3))
    cross = np.cross(pos[a] - first, pos[b] - first) * 0.5
    for axis in range(3):
        area[:, axis] = np.bincount(ring, cross[:, axis], len(sizes))
    yield
    outer = np.r_[0, np.cumsum(counts)[:-1]]
    owner = np.repeat(outer, counts)
    hole = np.arange(len(sizes)) != owner
    same = np.einsum("ij,ij->i", area, area[owner]) > 0
    area[hole & same] *= -1.0
    at = pos[corners[start]][owner] - pos[corners[0]]
    volume = abs(float(np.einsum("ij,ij->", area, at))) / 3.0
    if m is not None:
        from core.group import np_affine
        volume *= abs(float(np.linalg.det(np_affine(m)[0])))
    return volume if volume > 1e-12 else None


# ---- Group <-> manifold --------------------------------------------------------

class _Sources:
    """Every source face, globally numbered across the inputs: what a
    result triangle's ``face_id`` points back to."""

    def __init__(self) -> None:
        self.attrs: list[dict] = []
        #: Pairs of source face ids joined by a soft edge (curved surfaces).
        self.soft_pairs: set[tuple[int, int]] = set()
        #: Source edges that carry more than their ends — a circle's curve
        #: id, a tag, hidden — as ``(a, b, curve_key, layer, hidden)`` in
        #: world space; ``curve_key`` is ``(input index, id)`` because two
        #: instances of one component share their curve ids.
        self.flagged: list[tuple] = []


def _to_manifold(group, sources: _Sources, index_in_op: int = 0):
    import manifold3d as m3d
    from core.materials import effective_attrs
    from core.group import effective_material
    mesh = world_mesh(group)
    paint = effective_material(group)
    index: dict = {}
    verts: list = []
    tris: list = []
    fids: list = []
    face_id: dict = {}

    def vid(p: QVector3D) -> int:
        k = (p.x(), p.y(), p.z())
        i = index.get(k)
        if i is None:
            i = index[k] = len(verts)
            verts.append(k)
        return i

    for f in mesh.faces:
        if getattr(f, "interior", False):
            continue
        fid = len(sources.attrs)
        face_id[id(f)] = fid
        attrs = effective_attrs(dict(f.attrs or {}), paint)
        sources.attrs.append({k: (dict(v) if isinstance(v, dict) else v)
                              for k, v in attrs.items()})
        n = f.normal()
        for a, b, c in f.triangulate(n):
            tris.append((vid(a), vid(b), vid(c)))
            fids.append(fid)
    for e in mesh.edges:
        if getattr(e, "soft", False):
            fs = [face_id.get(id(f)) for f in e.faces]
            fs = [x for x in fs if x is not None]
            if len(fs) == 2:
                sources.soft_pairs.add((min(fs), max(fs)))
        cid = getattr(e, "curve", None)
        layer = getattr(e, "layer", None)
        hidden = getattr(e, "hidden", False)
        if cid is not None or layer is not None or hidden:
            sources.flagged.append((
                (e.a.x(), e.a.y(), e.a.z()), (e.b.x(), e.b.y(), e.b.z()),
                None if cid is None else (index_in_op, cid), layer, hidden))
    if not tris:
        raise SolidError("empty")
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.uint32)
    # Outward orientation: a negative signed volume means the faces point in.
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    if np.einsum("ij,ij->i", a, np.cross(b, c)).sum() < 0:
        t = t[:, ::-1].copy()
    f = np.asarray(fids, dtype=np.uint32)
    man = m3d.Manifold(m3d.Mesh64(vert_properties=v, tri_verts=t, face_id=f))
    if man.status() != m3d.Error.NoError:
        # A face's triangulation can leave a corner of a neighbouring face
        # lying ON one of its triangle edges — two door openings in a row,
        # their tops at one height, give a triangle whose long edge runs
        # past both holes' corners. That draws fine but is not a closed
        # triangle surface, and the boolean refuses it (#227). Only then,
        # split those triangles at the corners and try once more: what
        # converts today converts exactly as before.
        v, t, f = _conform_t_junctions(v, t, f)
        man = m3d.Manifold(m3d.Mesh64(vert_properties=v, tri_verts=t,
                                      face_id=f))
        if man.status() != m3d.Error.NoError:
            raise SolidError("not manifold")
    return man


def _conform_t_junctions(v, t, f, rel_tol: float = 1e-9):
    """Split every triangle that has a vertex of the mesh lying inside one
    of its edges: the triangle's outline with those vertices inserted, in
    order, fanned from a new point at its centroid (strictly inside, so no
    sliver comes out). Returns new ``(vertices, triangles, face_ids)``."""
    scale = max(1.0, float(np.abs(v).max())) if len(v) else 1.0
    tol = rel_tol * scale
    verts = [tuple(p) for p in v.tolist()]
    out_t: list = []
    out_f: list = []
    for tri, fid in zip(t.tolist(), f.tolist()):
        ring: list = []
        split = False
        for k in range(3):
            a, b = tri[k], tri[(k + 1) % 3]
            ring.append(a)
            pa, pb = v[a], v[b]
            d = pb - pa
            length2 = float(d @ d)
            if length2 <= tol * tol:
                continue
            box_lo = np.minimum(pa, pb) - tol
            box_hi = np.maximum(pa, pb) + tol
            near = np.flatnonzero(np.all((v >= box_lo) & (v <= box_hi),
                                         axis=1))
            hits = []
            for i in near.tolist():
                if i in (a, b):
                    continue
                s = float((v[i] - pa) @ d) / length2
                if s <= 1e-9 or s >= 1.0 - 1e-9:
                    continue
                off = v[i] - (pa + s * d)
                if float(off @ off) <= tol * tol:
                    hits.append((s, i))
            if hits:
                split = True
                ring.extend(i for _s, i in sorted(hits))
        if not split:
            out_t.append(tri)
            out_f.append(fid)
            continue
        c = len(verts)
        verts.append(tuple(v[tri].mean(axis=0).tolist()))
        n = len(ring)
        for k in range(n):
            out_t.append((c, ring[k], ring[(k + 1) % n]))
            out_f.append(fid)
    return (np.asarray(verts, dtype=np.float64),
            np.asarray(out_t, dtype=np.uint32),
            np.asarray(out_f, dtype=np.uint32))


def _weld_triangles(v: np.ndarray, t: np.ndarray, fid: np.ndarray):
    """Normalize kernel output triangles to the vertex identities ``Mesh``
    will actually weld, substituting one representative position per welded
    vertex and discarding triangles whose corners collapse to fewer than
    three distinct vertices."""
    if len(t) == 0:
        return [], np.empty((0, 3), dtype=np.int64), np.empty(0, dtype=np.int64)
    used, inv = np.unique(t.reshape(-1), return_inverse=True)
    vobjs, pids = Mesh().bulk_weld(v[used])
    wt = pids[inv.reshape(-1, 3)]
    keep = ((wt[:, 0] != wt[:, 1])
            & (wt[:, 1] != wt[:, 2])
            & (wt[:, 2] != wt[:, 0]))
    reps = [vobj.position for vobj in vobjs]
    return reps, wt[keep], fid[keep]


def _loops_from(man, sources: _Sources, drop_voids: bool = False):
    """The result's triangles as ``(pts, attrs, fid)`` loops, optionally
    without the inner shells (Outer Shell)."""
    mesh = man.to_mesh64()
    v = np.asarray(mesh.vert_properties, dtype=np.float64)[:, :3]
    t = np.asarray(mesh.tri_verts, dtype=np.int64)
    fid = np.asarray(mesh.face_id, dtype=np.int64)
    if len(t) == 0:
        return []
    if drop_voids:
        keep = _outer_shell_mask(v, t)
        t = t[keep]
        fid = fid[keep]
    reps, wt, fid = _weld_triangles(v, t, fid)
    loops = []
    for (i, j, k), f in zip(wt.tolist(), fid.tolist()):
        pts = [QVector3D(reps[i]), QVector3D(reps[j]), QVector3D(reps[k])]
        attrs = sources.attrs[f] if 0 <= f < len(sources.attrs) else {}
        loops.append((pts, attrs, f))
    return loops


def _outer_shell_mask(v, t):
    """Keep the triangles of the shells that bound volume from outside:
    an inner void is a connected shell of negative signed volume."""
    n = len(t)
    parent = list(range(len(v)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in t.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    roots = np.array([find(a) for a in t[:, 0].tolist()])
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    vol = np.einsum("ij,ij->i", a, np.cross(b, c))
    keep = np.ones(n, dtype=bool)
    for r in set(roots.tolist()):
        sel = roots == r
        if vol[sel].sum() < 0:
            keep[sel] = False
    return keep


def _group_from_loops(loops, sources: _Sources, name: str, layer):
    """A new group with clean polygon faces: coplanar same-material
    triangles merged (formats.fuse), collinear corners dropped, and the
    seams between faces that came from a soft pair kept soft."""
    from formats.fuse import fuse_coplanar_loops
    tagged = []
    for pts, attrs, f in loops:
        a = dict(attrs)
        a["_solid_src"] = f            # travels through the fuse, then goes
        tagged.append((pts, a))
    fused = fuse_coplanar_loops(tagged)
    mesh = Mesh()
    polys = []
    for outer, holes, attrs, originals in fused:
        polys.append((list(outer), [list(h) for h in (holes or [])],
                      attrs, originals))
    _drop_collinear(polys)
    face_src: dict = {}
    for outer, holes, attrs, originals in polys:
        clean = dict(attrs or {})
        src = clean.pop("_solid_src", None)
        try:
            face = mesh.add_face(outer, holes or None)
            made = [face]
        except Exception:  # noqa: BLE001 — fall back to the source loops
            made = []
            for pts in originals:
                try:
                    made.append(mesh.add_face(pts))
                except Exception:  # noqa: BLE001
                    pass
        for face in made:
            face.attrs.update(clean)
            face_src[id(face)] = src
    for e in mesh.edges:
        fs = [face_src.get(id(f)) for f in e.faces]
        if len(fs) == 2 and None not in fs:
            if (min(fs), max(fs)) in sources.soft_pairs:
                e.soft = True
    _carry_edge_flags(mesh, sources)
    g = Group(mesh, name=name)
    if layer is not None:
        g.layer = layer
    return g


def _carry_edge_flags(mesh, sources: _Sources, rel_tol: float = 1e-7) -> None:
    """Every result edge lying along a source edge takes that edge's curve,
    tag and hidden flag. Without this a cylinder's top circle came out of
    any cut as loose segments — even when the cut never touched it. A curve
    the cut broke comes back as one curve per remaining arc."""
    if not sources.flagged or not mesh.edges:
        return
    a = np.array([f[0] for f in sources.flagged], dtype=np.float64)
    b = np.array([f[1] for f in sources.flagged], dtype=np.float64)
    d = b - a
    len2 = np.maximum((d * d).sum(axis=1), 1e-300)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    scale = max(1.0, float(np.abs(np.concatenate([a, b])).max()))
    tol = rel_tol * scale

    def off2(p):
        s = np.clip(((p - a) * d).sum(axis=1) / len2, 0.0, 1.0)
        q = a + s[:, None] * d - p
        return (q * q).sum(axis=1)

    by_key: dict = {}
    for e in mesh.edges:
        pa = np.array((e.a.x(), e.a.y(), e.a.z()))
        pb = np.array((e.b.x(), e.b.y(), e.b.z()))
        near = (np.all(lo <= np.minimum(pa, pb) + tol, axis=1)
                & np.all(hi >= np.maximum(pa, pb) - tol, axis=1))
        if not near.any():
            continue
        hit = near & (off2(pa) <= tol * tol) & (off2(pb) <= tol * tol)
        idx = np.flatnonzero(hit)
        if not len(idx):
            continue
        _a, _b, key, layer, hidden = sources.flagged[int(idx[0])]
        e.layer = layer
        e.hidden = bool(hidden)
        if key is not None:
            by_key.setdefault(key, []).append(e)
    # One id per unbroken run: the chain goes on through a vertex where
    # exactly two of its edges meet (the side seams of a cylinder meet the
    # rim there too, so other edges do not break it).
    for edges in by_key.values():
        eset = set(edges)
        parent = {e: e for e in edges}

        def find(x):
            while parent[x] is not x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for e in edges:
            for v in (e.v0, e.v1):
                mine = [o for o in v.edges if o in eset]
                if len(mine) == 2:
                    parent[find(mine[0])] = find(mine[1])
        ids: dict = {}
        for e in edges:
            r = find(e)
            if r not in ids:
                ids[r] = Mesh.next_curve_id()
            e.curve = ids[r]


def _drop_collinear(polys, tol: float = 1e-9) -> None:
    """A corner every ring passes straight through is not a corner: the
    triangulation left them along edges, and the classic result has none."""
    def key(p):
        return (round(p.x(), 7), round(p.y(), 7), round(p.z(), 7))

    rings = []
    for outer, holes, _a, _o in polys:
        rings.append(outer)
        rings.extend(holes or [])
    straight: dict = {}
    for ring in rings:
        n = len(ring)
        for i in range(n):
            p0, p1, p2 = ring[i - 1], ring[i], ring[(i + 1) % n]
            d1, d2 = p1 - p0, p2 - p1
            ok = (QVector3D.crossProduct(d1, d2).length()
                  <= tol * max(d1.length() * d2.length(), 1e-12) * 1e3
                  and QVector3D.dotProduct(d1, d2) > 0)
            k = key(p1)
            straight[k] = straight.get(k, True) and ok
    drop = {k for k, v in straight.items() if v}
    if not drop:
        return
    for ring in rings:
        if len(ring) - sum(1 for p in ring if key(p) in drop) >= 3:
            ring[:] = [p for p in ring if key(p) not in drop]


# ---- The operations ------------------------------------------------------------

def _need_solid(g) -> None:
    if not is_solid(g):
        raise SolidError("not a solid")


def run(op: str, groups: list) -> tuple[list, list]:
    """Run ``op`` on ``groups`` (in pick order: for Subtract and Trim the
    first is the cutter, the second the target). Returns
    ``(removed, created)`` — the groups to take out of the model and the
    new result groups, in the order they should appear."""
    import manifold3d as m3d
    if op not in OPS:
        raise ValueError(op)
    if len(groups) < 2:
        raise SolidError("two solids")
    for g in groups:
        _need_solid(g)
    sources = _Sources()
    mans = [_to_manifold(g, sources, i) for i, g in enumerate(groups)]
    first, second = groups[0], groups[1]
    from core.i18n import tr
    name = tr(RESULT_NAMES[op])

    def out(man, label, layer, drop_voids=False):
        loops = _loops_from(man, sources, drop_voids)
        if not loops:
            return None
        return _group_from_loops(loops, sources, label, layer)

    target_layer = getattr(second if op in (SUBTRACT, TRIM) else first,
                           "layer", None)
    if op in (UNION, OUTER_SHELL):
        man = m3d.Manifold.batch_boolean(mans, m3d.OpType.Add)
        res = out(man, name, target_layer, drop_voids=(op == OUTER_SHELL))
        if res is None:
            raise SolidError("empty")
        return list(groups), [res]
    if op == INTERSECT:
        man = m3d.Manifold.batch_boolean(mans, m3d.OpType.Intersect)
        res = out(man, name, target_layer)
        if res is None:
            raise SolidError("no overlap")
        return list(groups), [res]
    a, b = mans[0], mans[1]
    if (a ^ b).is_empty():
        raise SolidError("no overlap")
    if op in (SUBTRACT, TRIM):
        res = out(b - a, name, target_layer)
        if res is None:
            raise SolidError("empty")
        removed = [first, second] if op == SUBTRACT else [second]
        return removed, [res]
    # SPLIT: B−A, A−B, A∩B — three groups.
    made = [out(b - a, name, getattr(second, "layer", None)),
            out(a - b, name, getattr(first, "layer", None)),
            out(a ^ b, name, getattr(first, "layer", None))]
    return [first, second], [g for g in made if g is not None]


# ---- Undoable command ----------------------------------------------------------

from core.history import Command  # noqa: E402  (history imports group, not us)


class SolidOperationCommand(Command):
    """One solid operation as one undo step: the inputs leave the list they
    live in (the model, or the container being edited), the results take
    the place of the first input that left, and they end up selected."""

    def __init__(self, op: str, groups: list) -> None:
        self.op = op
        self.groups = list(groups)
        self.removed: list | None = None
        self.created: list | None = None
        self._slots: list = []            # (owner list, index, group)
        self._home = None
        self._selection = None

    def prepare(self) -> None:
        """Run the boolean now, so a :class:`SolidError` reaches the caller
        (``History.execute`` swallows what ``do`` raises)."""
        if self.created is None:
            self.removed, self.created = run(self.op, self.groups)

    def do(self, scene) -> None:
        from core.history import group_owner_list
        self.prepare()                     # once; redo reuses the result
        self._selection = set(scene.selection)
        home = group_owner_list(scene, self.groups[-1 if self.op in (
            SUBTRACT, TRIM) else 0]) or scene.groups
        self._home = home
        self._slots = []
        for g in self.removed:
            owner = group_owner_list(scene, g)
            if owner is None:
                continue
            i = owner.index(g)
            self._slots.append((owner, i, g))
        at = min((i for o, i, _g in self._slots if o is home),
                 default=len(home))
        for owner, _i, g in self._slots:
            owner.remove(g)
            scene.selection.discard(g)
        home[at:at] = self.created
        scene.selection = set(self.created)
        scene.version += 1

    def undo(self, scene) -> None:
        for g in self.created or []:
            if g in self._home:
                self._home.remove(g)
        for owner, i, g in sorted(self._slots, key=lambda s: s[1]):
            owner.insert(min(i, len(owner)), g)
        scene.selection = set(self._selection or ())
        scene.version += 1


# ---- Split by a plane ----------------------------------------------------------

def _half_space(origin, normal, reach: float, fid: int):
    """A box ``reach`` wide every way that has one face on the plane
    through ``origin`` and lies on the side ``normal`` points to. Every
    triangle carries ``fid``: the cut faces it leaves are told apart from
    the solid's own by that id."""
    import manifold3d as m3d
    n = np.asarray(normal, dtype=np.float64)
    n = n / np.linalg.norm(n)
    helper = (np.array((1.0, 0.0, 0.0)) if abs(n[0]) < 0.9
              else np.array((0.0, 1.0, 0.0)))
    u = np.cross(n, helper)
    u /= np.linalg.norm(u)
    w = np.cross(n, u)
    o = np.asarray(origin, dtype=np.float64)
    v = np.array([o + reach * (su * u + sw * w) + reach * h * n
                  for h in (0.0, 1.0) for su in (-1, 1) for sw in (-1, 1)])
    # Corners: index = 4*h + 2*(su>0) + (sw>0).
    quads = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
             (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    t = []
    for a, b, c, d in quads:
        t += [(a, b, c), (a, c, d)]
    t = np.asarray(t, dtype=np.uint64)
    pa, pb, pc = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    if np.einsum("ij,ij->i", pa - o, np.cross(pb - o, pc - o)).sum() < 0:
        t = t[:, ::-1].copy()
    f = np.full(len(t), fid, dtype=np.uint64)
    return m3d.Manifold(m3d.Mesh64(vert_properties=v, tri_verts=t, face_id=f))


def _cut_face_attrs(group, paint, effective_attrs) -> dict:
    """What the faces a plane cut opens wear: the group's paint, else the
    material that covers most of its surface — a red box cut in two shows
    red inside, not the default white."""
    if paint:
        return dict(effective_attrs({}, paint))
    keys = ("color", "texture", "opacity", "mat")
    area: dict = {}
    first: dict = {}
    for f in world_mesh(group).faces:
        if getattr(f, "interior", False):
            continue
        attrs = f.attrs or {}
        mine = {k: attrs[k] for k in keys if k in attrs}
        key = repr(sorted(mine.items()))
        area[key] = area.get(key, 0.0) + f.area()
        first.setdefault(key, mine)
    if not area:
        return {}
    best = max(area, key=area.get)
    return {k: (dict(v) if isinstance(v, dict) else
                list(v) if isinstance(v, list) else v)
            for k, v in first[best].items()}


def split_by_plane(group, origin, normal) -> list:
    """The two pieces a plane cuts a solid group or component into, as new
    groups: the piece on the side ``normal`` points to first. Both keep the
    group's name and layer and every face its material; the faces the cut
    opens take the group's paint, else its most used material. Raises :class:`SolidError` when it is no
    solid or the plane does not go through it (a plane lying on one of its
    faces does not cut it either)."""
    from core.group import effective_material
    from core.materials import effective_attrs
    _need_solid(group)
    sources = _Sources()
    man = _to_manifold(group, sources)
    cap = len(sources.attrs)
    sources.attrs.append(_cut_face_attrs(group, effective_material(group),
                                         effective_attrs))
    o = np.array((origin.x(), origin.y(), origin.z()), dtype=np.float64)
    n = np.array((normal.x(), normal.y(), normal.z()), dtype=np.float64)
    if np.linalg.norm(n) < 1e-12:
        raise SolidError("no cut")
    lo, hi = man.bounding_box()[:3], man.bounding_box()[3:]
    corners = np.array([(x, y, z) for x in (lo[0], hi[0])
                        for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    reach = 4.0 * float(np.abs(corners - o).max()) + 1.0
    box = _half_space(o, n, reach, cap)
    tiny = 1e-9 * max(1.0, reach) ** 3
    pieces = []
    for part in (man ^ box, man - box):
        if part.is_empty() or part.volume() <= tiny:
            raise SolidError("no cut")
        pieces.append(part)
    layer = getattr(group, "layer", None)
    made = []
    for part in pieces:
        loops = _loops_from(part, sources)
        if not loops:
            raise SolidError("no cut")
        made.append(_group_from_loops(loops, sources, group.name, layer))
    return made
