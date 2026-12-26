# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Deterministic plane rebuild for push/pull (the root-fix, "path C").

This is what replaced the fragile post-extrude heal chain — the old
``_extrude_commands`` case tree (extend-wall / notch / strip), the
``cap_boundary_loops`` crack patcher, and the winding-tolerant coplanar merge
on solids — with one deterministic recompute per touched plane:

1. Gather the mesh edges lying on the plane.
2. Run the planar arrangement (:mod:`core.arrangement`) to get every minimal
   bounded region.
3. Classify each region by **which side of the plane holds material**,
   volumetrically: parity ray-casting (the same primitive as
   :func:`core.orient.orient_outward`) from a sample point just off the
   region's interior on each side. Reading the volume keeps the answer
   independent of the order planes are rebuilt in — the overlapping coplanar
   faces a naive extrude leaves mid-cleanup cancel in crossing-parity pairs.
   Material on exactly **one** side → a boundary face (wound toward the empty
   side); on neither → a phantom outside the solid; on both → solid interior
   (e.g. the mouth ring where a pushed-out pane meets its wall — facing it
   would create an internal partition and swallow a window hole).
4. Union each side's regions (dropping the edges interior to the union) into
   the final face loops — outer boundary plus holes.

The headline win: a push that touched a plane just rebuilds that plane's faces
from its edges, instead of patching geometry with a growing tree of special
cases.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Optional

import numpy as np
from PySide6.QtGui import QVector3D

from core import topo_native
from core.arrangement import (
    _TOL,
    _area_floor,
    _interior_point,
    _point_in_polygon,
    _signed_area,
    planar_arrangement,
    plane_basis,
)
from core.mesh import _key as _vkey
from core.orient import (
    _component_arrays,
    _flood_components,
    _face_triangles,
    _pack_lists,
    ray_parity_outside,
)

# A point this close to the plane (along its normal) counts as on it.
_ON_PLANE = 1e-4


class RebuildCache:
    """Per-face memos shared across one push's plane rebuilds.

    Every plane rebuild scans the whole mesh three ways — "which faces are
    coplanar here", "triangulate everything for the parity set" — and each
    scan recomputed Newell normals and earcut triangulations from scratch. On
    an imported 3k-face barbecue that was 76k normal computations per drag
    frame, dwarfing the parity work it was feeding.

    Safe because the fixpoint loop never mutates a face in place: a rebuild
    *removes* faces and *adds* new ones, so an identity key is either still
    the same geometry or gone. (The trailing ``run_stitch``, which does mutate
    loops, runs after the loop and takes no cache.) Faces are kept as keys, not
    ``id()``s, so a dead face can never have its address reused under a live
    entry."""

    __slots__ = ("tris", "norm", "cent", "token", "_packed", "_comp",
                 "_comp_arrays", "_comp_token", "seed_faces", "_scope",
                 "_scope_token", "dropped", "_part", "_part_token",
                 "_part_next", "_part_live")

    def __init__(self) -> None:
        #: Outlines (3D segment pairs) of the strips a rebuild found inside
        #: the solid and dropped (issue #94): the planes beside them must be
        #: looked at again when a seam is left there — see
        #: :func:`edges_along` and ``tools.pushpull._seam_planes_along``.
        self.dropped: list = []
        self.tris: dict = {}
        self.norm: dict = {}
        self.cent: dict = {}
        #: Bumped by the caller whenever a rebuild actually changed the mesh;
        #: the packed parity set and the component map are memoised against it.
        self.token = 0
        self._packed: tuple = (None, None, None)
        self._comp: Optional[dict] = None
        self._comp_arrays: Optional[tuple] = None
        self._comp_token = -1
        #: Labels of SOME components (those of the faces asked about), for
        #: the current ``token``: see :meth:`components_of`.
        self._part: dict = {}
        self._part_token = -1
        self._part_next = 0
        self._part_live: Optional[set] = None
        #: The operation's own faces. Their components are the only solids a
        #: rebuild may touch, so every whole-mesh scan narrows to them.
        self.seed_faces: set = set()
        self._scope: Optional[tuple] = None
        self._scope_token = -1

    def components(self, mesh) -> dict:
        """Face → edge-connected component label, recomputed when the mesh
        changes."""
        if self._comp is None or self._comp_token != self.token:
            arrays = _component_arrays(mesh)
            self._comp = dict(zip(arrays[0], arrays[3].tolist()))
            self._comp_arrays = arrays
            self._comp_token = self.token
        return self._comp

    def components_of(self, mesh, roots) -> dict:
        """Face → component label for every face of the components of
        ``roots`` (the ones in the mesh) — and of any asked before since the
        mesh last changed. Labels are only names: they match each other,
        not :meth:`components`'.

        Found by flooding from the roots (:func:`_flood_components`) — the
        union-find of
        :meth:`components` walked every edge of the group, eleven times for
        one push in a 9 674-face group of the Plaza whose pushed solid held
        ~320 faces (night of 19-11)."""
        if self._part_token != self.token:
            self._part = {}
            self._part_token = self.token
            self._part_next = 0
            self._part_live = None
        live = self._part_live
        if live is None:
            live = self._part_live = set(mesh.faces)
        self._part_next = _flood_components(roots, live, self._part,
                                            self._part_next)
        return self._part

    def scope(self, mesh):
        """``(faces, edges)`` of the solids the operation is working in, or
        ``None`` when it has no seed to narrow by (then callers scan the whole
        mesh, as before).

        A plane rebuild reads the mesh three ways per plane — which edges lie
        on the plane, which faces are coplanar with it, which faces cover a
        region — and each scan walked every edge and face of the group. Inside
        an imported barbecue that is nineteen welded solids re-examined to
        rebuild one brick's planes, twelve planes over. Narrowing is also more
        correct: a *different* solid that happens to be coplanar was feeding
        its edges into this plane's arrangement.

        Computed once per mesh state, not once per plane — that repetition was
        the cost, more than the scans themselves."""
        if not self.seed_faces:
            return None
        if self._scope is not None and self._scope_token == self.token:
            return self._scope
        comp = self.components_of(mesh, self.seed_faces)
        live = {comp[f] for f in self.seed_faces if f in comp}
        if not live:
            self._scope, self._scope_token = None, self.token
            return None
        faces = [f for f in mesh.faces if comp.get(f) in live]
        fset = set(faces)
        # An edge belongs to the scope when a face of it does. A faceless edge
        # is plane debris a rebuild may still need to re-trace, so it stays.
        # The faces an edge lists in the mesh are all of one component, so
        # its first one answers — unless that one is gone from the mesh.
        live_faces = self._part_live
        edges = []
        add = edges.append
        for e in mesh.edges:
            fs = e.faces
            if not fs:
                add(e)
                continue
            f0 = fs[0]
            if f0 in fset:
                add(e)
            elif f0 not in live_faces and any(f in fset for f in fs):
                add(e)
        self._scope = (faces, edges)
        self._scope_token = self.token
        return self._scope

    def triangles(self, f):
        t = self.tris.get(f)
        if t is None:
            t = f.triangulate()
            self.tris[f] = t
        return t

    def normal(self, f):
        n = self.norm.get(f)
        if n is None:
            n = f.normal().normalized()
            self.norm[f] = n
        return n

    def centroid(self, f):
        c = self.cent.get(f)
        if c is None:
            c = f.centroid()
            self.cent[f] = c
        return c

    def packed(self, mesh, shadowed, want=None, comp=None):
        """The packed parity triangles of the counted faces (boundary, not
        shadowed, and — when ``want`` is given — in one of those components
        of ``comp``, the labelling they come from: :meth:`components` when
        not said), memoised until the mesh changes."""
        part = comp is not None and comp is self._part
        key = (frozenset(shadowed) if shadowed else None,
               frozenset(want) if want is not None else None, part)
        tok, k, val = self._packed
        if tok == self.token and k == key and val is not None:
            return val
        if want is not None and comp is None:
            comp = self.components(mesh)
        val = _pack_lists([
            self.triangles(f) for f in mesh.faces
            if not f.interior and f not in shadowed
            and (want is None or comp.get(f) in want)])
        self._packed = (self.token, key, val)
        return val


def _key2(p) -> tuple[int, int]:
    return (round(p[0] / _TOL), round(p[1] / _TOL))


def _on_plane(pos: QVector3D, origin: QVector3D, normal: QVector3D) -> bool:
    return abs(QVector3D.dotProduct(pos - origin, normal)) < _ON_PLANE


# Normal offset of the material sample points: clear of the welding tolerance
# (1e-4) yet far smaller than any feature the engine can represent.
_SAMPLE_OFF = 1e-3


def _flat_loops(groups):
    """``(points, xy (N,2), sizes (L,), counts (G,))`` of ``groups`` — each
    ``(outer, holes)`` — as the Rust kernels of the "outline" family read
    them: every loop's points one after another, each loop's length, each
    group's number of loops. ``points`` is the same run as a list, so a plan
    can name a point by its row and get the caller's own tuple back.
    ``None`` when the points are not all plain ``(x, y)`` numbers (or there
    are none): the Python twin then does the job."""
    pts: list = []
    sizes: list = []
    counts: list = []
    for outer, holes in groups:
        loops = (outer, *holes)
        counts.append(len(loops))
        for loop in loops:
            sizes.append(len(loop))
            pts.extend(loop)
    if not pts:
        return None
    try:
        xy = np.array(pts, dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        return None
    if xy.ndim != 2 or xy.shape[1] != 2:
        return None
    return (pts, xy, np.array(sizes, dtype=np.int64),
            np.array(counts, dtype=np.int64))


def _flat_segs(segs):
    """2D segments ``((ax, ay), (bx, by))`` as a (K,4) array, or ``None``
    when they are not plain numbers."""
    if not segs:
        return np.empty((0, 4), dtype=np.float64)
    try:
        arr = np.array(segs, dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        return None
    if arr.shape != (len(segs), 2, 2):
        return None
    return arr.reshape(-1, 4)


def _region_test_points(regions_xy):
    """:func:`_region_test_point` of every ``(outer, holes)`` of
    ``regions_xy`` in one go, by the Rust kernel — or ``None`` when it is
    off or abstains; the caller then asks :func:`_region_test_point` region
    by region, as it always did."""
    if not topo_native.enabled("outline"):
        return None
    flat = _flat_loops(regions_xy)
    if flat is None:
        return None
    return topo_native.call("outline", "outline_region_points",
                            flat[1], flat[2], flat[3])


def _region_test_point(outer_xy, holes_xy):
    """One region's test point. A lone call stays in Python (handing one
    quad to the kernel costs more than computing it); the plane rebuild asks
    for all its regions at once with :func:`_region_test_points`."""
    return _region_test_point_py(outer_xy, holes_xy)


def _region_test_point_py(outer_xy, holes_xy):
    """A point inside ``outer_xy`` but outside every hole — so the classifier
    samples the region's *material*, not a void. The plain centroid of an annular
    region (a cap with a skylight) falls in the hole, which would misread it as
    outside the solid; this nudges in from an outer edge instead when needed."""
    p = _interior_point(outer_xy)
    # Verified, not assumed: for a C-shaped region (a door cut through the
    # bottom ring of a wall) the old point could fall in the notch, the
    # region read as outside the solid and the whole bottom face was
    # dropped — the push was then refused as breaking the solid, and the
    # door would not go through (Rafael, revision 4).
    if _point_in_polygon(p, outer_xy) and not any(
            _point_in_polygon(p, h) for h in holes_xy):
        return p
    n = len(outer_xy)
    for i in range(n):
        ax, ay = outer_xy[i]
        bx, by = outer_xy[(i + 1) % n]
        mx, my = (ax + bx) / 2, (ay + by) / 2
        dx, dy = bx - ax, by - ay
        ln = math.hypot(dx, dy)
        if ln < _TOL:
            continue
        # Interior of a CCW loop is to the left of a→b: nudge along (-dy, dx).
        q = (mx - dy / ln * 1e-3, my + dx / ln * 1e-3)
        if _point_in_polygon(q, outer_xy) and not any(
            _point_in_polygon(q, h) for h in holes_xy
        ):
            return q
    from core.arrangement import scan_interior_point
    q = scan_interior_point(outer_xy, holes_xy)
    return q if q is not None else p


def _on_seg2(p, a, b, tol: float = _TOL / 2) -> bool:
    """Whether 2D point ``p`` lies on segment ``a``–``b``. Tolerance is tied
    to the arrangement's (its split points and float32-projected mesh
    coordinates can deviate well past 1e-6 on slanted planes)."""
    abx, aby = b[0] - a[0], b[1] - a[1]
    apx, apy = p[0] - a[0], p[1] - a[1]
    if abs(abx * apy - aby * apx) > tol * max(1.0, abs(abx) + abs(aby)):
        return False
    dot = apx * abx + apy * aby
    return -tol <= dot <= abx * abx + aby * aby + tol


def _pairs_on_segs(pairs, segs) -> list:
    """For each ``(a, b)`` of ``pairs``, whether both points lie on one
    segment of ``segs`` (:func:`_on_seg2`): the pair runs along it."""
    if pairs and topo_native.enabled("outline"):
        p4, s4 = _flat_segs(pairs), _flat_segs(segs)
        if p4 is not None and s4 is not None:
            plan = topo_native.call("outline", "outline_pairs_on_segs",
                                    p4, s4)
            if plan is not None:
                return plan
    return _pairs_on_segs_py(pairs, segs)


def _pairs_on_segs_py(pairs, segs) -> list:
    return [any(_on_seg2(pa, a, b) and _on_seg2(pb, a, b) for a, b in segs)
            for pa, pb in pairs]


def _union_outline(solid_regions_xy, keep_segs=None) -> list:
    """:func:`_union_outline_py` by the Rust kernel (``outline_union``) when
    it is on and does not abstain: the kernel reads the loops as flat arrays
    and answers with the faces as rows of them, so the loops returned hold
    the very point tuples that came in — as the twin's do."""
    if not isinstance(solid_regions_xy, (list, tuple)):
        solid_regions_xy = list(solid_regions_xy)
    if topo_native.enabled("outline"):
        flat = _flat_loops(solid_regions_xy)
        keep = _flat_segs(keep_segs) if flat is not None else None
        if keep is not None:
            pts = flat[0]
            plan = topo_native.call("outline", "outline_union",
                                    flat[1], flat[2], keep)
            if plan is not None:
                return [([pts[i] for i in outer],
                         [[pts[i] for i in h] for h in holes])
                        for outer, holes in plan]
    return _union_outline_py(solid_regions_xy, keep_segs)


def _union_outline_py(solid_regions_xy, keep_segs=None) -> list:
    """Union a set of 2D regions (each ``(outer, [holes])`` wound as the
    arrangement winds them — outer CCW, holes CW) into ``[(outer, [holes])]``,
    dropping every edge interior to the union (it appears in two solid regions,
    once in each direction, so the directions cancel).

    ``keep_segs`` (2D segments) are **creases**: edges a perpendicular face
    stands on. Union edges *lying on* one never cancel, so the union keeps a
    face boundary there — two roof slabs over a dividing wall stay two faces
    with a visible ridge, as users expect. The test is geometric (midpoint on
    segment): the arrangement splits edges at crossings, so an endpoint-pair
    match would lose the crease on the split-off pieces."""
    dir_count: dict = defaultdict(int)
    coords: dict = {}
    for outer, holes in solid_regions_xy:
        for loop in (outer, *holes):
            n = len(loop)
            for i in range(n):
                a, b = loop[i], loop[(i + 1) % n]
                ka, kb = _key2(a), _key2(b)
                coords[ka] = a
                coords[kb] = b
                dir_count[(ka, kb)] += 1

    def _is_crease(ka, kb) -> bool:
        if not keep_segs:
            return False
        pa, pb = coords[ka], coords[kb]
        mid = ((pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0)
        return any(_on_seg2(mid, a, b) and _on_seg2(pa, a, b)
                   and _on_seg2(pb, a, b) for a, b in keep_segs)

    # Net direction per undirected edge: interior edges cancel (a→b and b→a),
    # boundary edges survive in the direction that keeps the solid on the left.
    # Crease edges skip the cancellation — both directed copies survive, so the
    # trace closes one loop on each side of the crease.
    survivors: dict = defaultdict(int)
    for (ka, kb), c in dir_count.items():
        if _is_crease(ka, kb):
            survivors[(ka, kb)] += c
            continue
        net = c - dir_count.get((kb, ka), 0)
        if net > 0:
            survivors[(ka, kb)] += net

    # A crease that ends inside the union bounds nothing: the trace would run
    # out along it and back, a spur that splits no face and triangulates into
    # slivers facing the wrong way. It happens where a perpendicular face only
    # touches the plane along a dead-end line — a pocket corner meeting the
    # outer wall of a step pushed up beside it (#570). The edge stays in the
    # mesh for the faces that stand on it; it just isn't part of this outline.
    links: dict = defaultdict(set)
    for (ka, kb), c in survivors.items():
        if c > 0:
            links[ka].add(kb)
            links[kb].add(ka)
    stack = [k for k, ns in links.items() if len(ns) == 1]
    while stack:
        k = stack.pop()
        if len(links[k]) != 1:
            continue
        other = next(iter(links[k]))
        if not _is_crease(k, other):
            continue
        survivors[(k, other)] = 0
        survivors[(other, k)] = 0
        links[k].discard(other)
        links[other].discard(k)
        if len(links[other]) == 1:
            stack.append(other)

    # Trace the surviving directed edges into closed loops, choosing at each
    # junction the next edge *clockwise* from the arrival direction — the same
    # DCEL rule as ``core.arrangement._trace_faces``. An arbitrary choice can
    # thread straight through a crease junction and pinch the two faces it
    # should separate into one self-touching outline (the Ctrl-stack belt bug).
    nbrs: dict = defaultdict(set)
    for (ka, kb), c in survivors.items():
        if c > 0:
            nbrs[ka].add(kb)
            nbrs[kb].add(ka)
    order: dict = {}
    for k, ns in nbrs.items():
        kx, ky = coords[k]
        order[k] = sorted(ns, key=lambda m2: math.atan2(coords[m2][1] - ky,
                                                        coords[m2][0] - kx))

    loops: list = []
    for start in sorted(survivors):
        while survivors[start] > 0:
            u, v = start
            survivors[start] -= 1
            loop = []
            cu, cv = u, v
            ok = True
            while True:
                loop.append(cu)
                ring = order[cv]
                idx = ring.index(cu)
                m = len(ring)
                w = None
                for s in range(1, m + 1):
                    cand = ring[(idx - s) % m]
                    if (survivors.get((cv, cand), 0) > 0
                            or (cv, cand) == start):
                        w = cand
                        break
                if w is None or len(loop) > 100000:
                    ok = False
                    break
                cu, cv = cv, w
                if (cu, cv) == start:
                    break
                survivors[(cu, cv)] -= 1
            if ok and len(loop) >= 3:
                loops.append([coords[k] for k in loop])

    # Classify: CCW loops are outer faces, CW loops are holes; nest each hole in
    # the smallest outer that contains it.
    outers = [lp for lp in loops if _signed_area(lp) > _area_floor(lp)]
    holes = [lp for lp in loops if _signed_area(lp) < -_area_floor(lp)]
    outers.sort(key=lambda lp: _signed_area(lp))  # smallest first
    result = [(o, []) for o in outers]
    for h in holes:
        hp = _interior_point(h)
        hkeys = frozenset(_key2(p) for p in h)
        h_area = -_signed_area(h)
        for outer, hl in result:
            if (len(outer) == len(h)
                    and frozenset(_key2(p) for p in outer) == hkeys):
                # The hole is this outer's *own* outline — a region kept as
                # its own face (a crease/user-edge split). The hole belongs to
                # the enclosing face, not to the face it would annihilate.
                continue
            if _signed_area(outer) <= h_area + _area_floor(h):
                # An outer no larger than the hole lies INSIDE it: the hole's
                # sample point can land in a face kept within the hole (the
                # inner panel of a framed window: a ring pushed in and back
                # flush keeps its outline, #864, and the wall's hole went to
                # the panel in the middle — the wall came out unholed).
                continue
            if _point_in_polygon(hp, outer):
                hl.append(h)
                break
    return result


def _first_hit(packed, origin: QVector3D, direction: QVector3D):
    """Distance along ``direction`` from ``origin`` to the nearest triangle
    of ``packed`` it crosses, or ``None`` (batched Möller–Trumbore)."""
    import numpy as np
    if packed is None or not packed.a.shape[0]:
        return None
    o = np.array([origin.x(), origin.y(), origin.z()])
    d = np.array([direction.x(), direction.y(), direction.z()])
    e1, e2 = packed.e1, packed.e2
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-12
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    sv = o - packed.a
    uu = np.einsum("ij,ij->i", sv, h) * inv
    q = np.cross(sv, e1)
    vv = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (uu >= 0.0) & (vv >= 0.0) & (uu + vv <= 1.0) & (t > 1e-9)
    if not hit.any():
        return None
    return float(t[hit].min())


def _open_well(packed, ip: QVector3D, into: QVector3D, rng) -> bool:
    """Whether the material parity reads under ``ip`` (along ``into``, away
    from the plane) is a loose sheet's doing rather than a solid's: the
    crossing it counted is a flat face lying at the bottom of an open well
    — a panel left flat inside a ring pushed up around it (#1853). A point
    really inside a solid reads material sideways too; one in a well sees
    the well's walls in pairs and reads empty. Asked halfway down to the
    first face along ``into``, sideways in four directions."""
    t = _first_hit(packed, ip + into * _SAMPLE_OFF, into)
    if t is None:
        return False
    mid = ip + into * (_SAMPLE_OFF + t / 2.0)
    u, v = plane_basis(into)
    empty = 0
    for d in (u, -u, v, -v):
        if ray_parity_outside(mid, d, None, rng, packed=packed) is True:
            empty += 1
    return empty >= 3


def rebuild_plane(mesh, origin: QVector3D, normal: QVector3D,
                  fresh=(), keep_mode: bool = False,
                  removing: bool = True, op=None,
                  cache: Optional[RebuildCache] = None,
                  keep_edges=()) -> Optional[list]:
    """Recompute the solid *boundary* faces of ``mesh`` on the plane
    ``(origin, normal)``.

    A region of the plane carries a face exactly when material sits on **one**
    side of it: none → it is outside the solid (a phantom); both → it is
    interior. A both-sides region is dropped when fresh (the mouth ring where
    a pushed-out pane meets its wall — facing it would swallow a window hole),
    **kept as a partition** when an existing interior face covers it (the slab
    a Ctrl-push keeps, a wall two rooms share — deliberate structure), and
    **declared boundary by the push** when one of this push's ``fresh`` faces
    covers it: parity can't see a void still walled in by an untrimmed
    neighbouring plane, but the naive build's deterministic winding already
    says which side emptied (the fresh normal points to the empty side) — that
    is what keeps the per-plane rebuild order-free next to partitions.

    Returns ``[(outer_loop, [hole_loops], is_partition), …]`` with every loop a
    list of 3D ``QVector3D`` on the plane, boundary loops *wound outward*
    (toward the empty side) — or ``None`` when the plane carries too little to
    face (fewer than three usable edges). Pure: it reads the mesh, it does not
    mutate it.
    """
    normal = normal.normalized()
    u, v = plane_basis(normal)
    # The solids this operation may touch (see RebuildCache.scope). Falling
    # back to the whole mesh keeps direct callers — and any op with no seed —
    # behaving exactly as before.
    scope = cache.scope(mesh) if cache is not None else None
    scope_faces = mesh.faces if scope is None else scope[0]
    scope_edges = mesh.edges if scope is None else scope[1]

    def to2d(p):
        d = p - origin
        return (QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v))

    def to3d(xy):
        return origin + u * xy[0] + v * xy[1]

    segs = [
        (e.a, e.b)
        for e in scope_edges
        if _on_plane(e.a, origin, normal) and _on_plane(e.b, origin, normal)
    ]
    if len(segs) < 3:
        return None

    regions_3d = planar_arrangement(segs, origin, normal)
    if not regions_3d:
        return None

    # Material presence per side is volumetric: parity ray-casting from a point
    # just off the region's interior, away from the plane (so the ray never
    # looks back through a crack being capped). It reads the whole mesh — the
    # one source that is consistent mid-cleanup, because the overlapping
    # coplanar faces a naive extrude leaves cancel in crossing-parity pairs.
    # This is what makes the per-plane rebuild independent of plane order.
    # Two exclusions keep the counts honest:
    # - interior partitions are not boundary: a ray crossing one would flip
    #   parity without leaving the solid;
    # - in **keep mode** (Ctrl: the push stacks/divides, it removes nothing),
    #   a fresh face shadowed by a counted old face on its own plane (an
    #   inward Ctrl-stack's tube quad lying on the boundary it overlaps)
    #   double-counts a boundary that *persists* — exclude it. Shadowed by an
    #   interior partition, the quad is itself a partition-to-be (material on
    #   both sides; keep removes nothing) — exclude it too. A consumed-base
    #   push is the opposite: its sweep empties the overlapped region, and the
    #   pair must keep cancelling (two crossings = no boundary) — the original
    #   "cancel in pairs" doctrine — while a quad over an interior partner is
    #   the only crossing left there and must count.
    fresh_set = {f for f in fresh if f in mesh.faces}
    shadowed: set = set()
    for f in (fresh_set if keep_mode else ()):
        if f.interior:
            continue
        fn = f.normal().normalized() if cache is None else cache.normal(f)
        fc = f.centroid() if cache is None else cache.centroid(f)
        fu, fv = plane_basis(fn)

        def fto2d(p, fc=fc, fu=fu, fv=fv):
            d = p - fc
            return (QVector3D.dotProduct(d, fu), QVector3D.dotProduct(d, fv))

        for g in scope_faces:
            if g is f or g in fresh_set:
                continue
            gn = g.normal().normalized() if cache is None else cache.normal(g)
            if abs(QVector3D.dotProduct(gn, fn)) < 0.999:
                continue
            gc = g.centroid() if cache is None else cache.centroid(g)
            if abs(QVector3D.dotProduct(gc - fc, fn)) > _ON_PLANE:
                continue
            if _point_in_polygon((0.0, 0.0), [fto2d(p) for p in g.vertices]) \
                    and not any(_point_in_polygon((0.0, 0.0),
                                                  [fto2d(p) for p in h])
                                for h in g.holes):
                shadowed.add(f)
                break
    # Pack the counted triangles ONCE per plane. Each region's two parity
    # queries used to hand ``ray_parity_outside`` the raw triangle lists,
    # which re-packed the whole mesh per call — on an imported 3k-face
    # barbecue (hundreds of regions per drag frame) the packing alone
    # dominated the push preview.
    #
    # The parity set is also restricted to the **edge-connected component(s)**
    # this plane belongs to — the same domain :func:`core.orient.orient_outward`
    # decides orientation over, so the two agree. Inside/outside is a property
    # of one shell: a disjoint solid elsewhere in the mesh (a group holding
    # nineteen welded bricks) is crossed in and back out by any ray, so it
    # cannot change the verdict — while its *unmarked* interior partitions
    # could, by adding a lone third crossing. A single-component mesh gets the
    # whole mesh, so ordinary drawn geometry is unaffected.
    if cache is None:
        packed = _pack_lists([t for f, t in _face_triangles(mesh).items()
                              if not f.interior and f not in shadowed])
    else:
        # Narrowed to the operation's solids, the labels of their components
        # (and of the fresh faces') are all it reads; else every face's.
        comp = (cache.components_of(mesh, fresh_set) if scope is not None
                else cache.components(mesh))
        want = {comp[f] for f in scope_faces
                if f in comp and _coplanar_on(f, origin, normal, cache)}
        # A push welding a new wall onto a neighbouring solid must see both.
        want |= {comp[f] for f in fresh_set if f in comp}
        packed = cache.packed(mesh, shadowed, want or None, comp)
    rng = random.Random(54321)

    def _fnormal(f):
        return f.normal().normalized() if cache is None else cache.normal(f)

    def _proj_polys(faces):
        return [
            (([to2d(p) for p in f.vertices],
              [[to2d(p) for p in h] for h in f.holes]),
             QVector3D.dotProduct(_fnormal(f), normal) > 0)
            for f in faces if _coplanar_on(f, origin, normal, cache)
        ]

    def _poly_covers(poly, pt_xy) -> bool:
        outer_xy, holes_xy = poly
        return _point_in_polygon(pt_xy, outer_xy) and not any(
            _point_in_polygon(pt_xy, h) for h in holes_xy)

    # A fresh face *marked interior* (the cap of an inward Ctrl-stack) is a
    # deliberate division, not a boundary declaration — it counts as existing
    # structure instead. What a fresh winding may testify depends on the push:
    # an inward carve empties regions (declarations apply where material reads
    # *both* sides — a void still walled in by an untrimmed plane); an outward
    # push creates material (declarations apply where material reads *neither*
    # side — the sweep envelops old boundary faces that still miscount); a
    # Ctrl push never declares (it removes nothing and its quads are
    # divisions).
    fresh_polys = ([] if keep_mode else
                   _proj_polys(f for f in fresh_set if not f.interior))
    fresh_cover_polys = _proj_polys(f for f in fresh_set if not f.interior)
    old_polys = _proj_polys(f for f in scope_faces
                            if f not in fresh_set or f.interior)
    # An OUTWARD push whose side lands back to back on a boundary face — the
    # riser a step's pulled-up square rises against: the old face and the
    # fresh side cover the same spot with OPPOSITE windings, and material
    # now reads on both sides because the push put it there. That strip is
    # inside the solid; it goes, as it should. Kept as a «partition» it
    # left the side standing inside the solid, three faces on its edges,
    # and the guard refused the pull (issue #94, @xyont: «cannot pull up…
    # push down working properly»). Only that exact pairing: any other old
    # face covering a both-sides region keeps its partition role.
    old_boundary_polys = _proj_polys(f for f in scope_faces
                                     if f not in fresh_set and not f.interior)
    # The kept bases of earlier Ctrl-pushes: a strip that would go as inside
    # the solid (below) but shares an edge with one of them carries that
    # division on instead — the two cells the slab parts still meet there.
    # Dropped, the slab was left alone under side faces that dissolved the
    # crease it stands on, open on three edges, and the guard refused the
    # push: a box divided with Ctrl, its first part pulled up, then the
    # second part's top pulled up against it (or the first part's wall
    # pushed out over it).
    partition_segs = [
        (to2d(e.a), to2d(e.b)) for e in scope_edges
        if any(f.interior and f not in fresh_set for f in e.faces)
        and _on_plane(e.a, origin, normal) and _on_plane(e.b, origin, normal)]

    def _meets_partition(outer_xy, holes_xy) -> bool:
        for loop in (outer_xy, *holes_xy):
            n = len(loop)
            for i in range(n):
                a2, b2 = loop[i], loop[(i + 1) % n]
                if (a2[0] - b2[0]) ** 2 + (a2[1] - b2[1]) ** 2 < _TOL * _TOL:
                    continue
                for c2, d2 in partition_segs:
                    if ((_on_seg2(a2, c2, d2) and _on_seg2(b2, c2, d2))
                            or (_on_seg2(c2, a2, b2) and _on_seg2(d2, a2, b2))):
                        return True
        return False

    # Group boundary regions by which side holds the material — each group is
    # unioned separately because its faces wind the other way (outward points
    # toward the empty side). Partition and sheet regions form extra groups.
    #
    # When material reads the *same* on both sides, parity is blind there (a
    # void still walled in by an untrimmed neighbouring plane, or coincident
    # face pairs cancelling its crossings) and coverage decides:
    # - covered by this push's ``fresh`` faces in a *single* winding → the op
    #   declares the region boundary; the fresh normal points to the emptied
    #   side. Two opposite fresh windings = a collapsed coincident pair (a
    #   flush-landed fin) — debris, drop.
    # - otherwise covered by a pre-existing face → the user's structure
    #   survives: an interior partition (Ctrl-slab, shared wall) when material
    #   reads both sides, a free sheet (a plan's flat floor) when neither.
    # - covered by nothing → phantom; no face.
    solid_by_side: dict = {True: [], False: []}  # material on +side / on -side
    partitions: list = []
    sheets: list = []
    regions_xy = [([to2d(p) for p in outer],
                   [[to2d(p) for p in h] for h in holes])
                  for outer, holes in regions_3d]
    # Every region's sample point in one native call; None = ask one by one.
    test_points = _region_test_points(regions_xy)
    well_rng = random.Random(98765)       # apart: the main draws stay as they were
    for ri, (outer_xy, holes_xy) in enumerate(regions_xy):
        ip_xy = (test_points[ri] if test_points is not None
                 else _region_test_point(outer_xy, holes_xy))
        ip = to3d(ip_xy)
        mat_plus = ray_parity_outside(
            ip + normal * _SAMPLE_OFF, normal, None, rng,
            packed=packed) is False
        mat_minus = ray_parity_outside(
            ip - normal * _SAMPLE_OFF, -normal, None, rng,
            packed=packed) is False
        if mat_plus != mat_minus:
            # A region no face covers, old or this push's, gets a face only
            # where a solid really closes on it. Parity alone saw «material»
            # over the open well a ring leaves around a flat panel — the
            # panel at its bottom is one crossing — and capped the well: the
            # panel vanished under a lid at the ring's height (#1853).
            if (not any(_poly_covers(poly, ip_xy)
                        for poly, _ in old_polys)
                    and not any(_poly_covers(poly, ip_xy)
                                for poly, _ in fresh_cover_polys)
                    and _open_well(packed, ip,
                                   normal if mat_plus else -normal,
                                   well_rng)):
                continue
            solid_by_side[mat_plus].append((outer_xy, holes_xy))
            continue
        decl = {p for poly, p in fresh_polys if _poly_covers(poly, ip_xy)}
        if mat_plus:  # material on both sides
            if removing and len(decl) == 1:
                # One fresh winding covers the spot: the carve declares which
                # side emptied (parity can be blind to a void still walled in
                # by an untrimmed neighbouring plane).
                solid_by_side[not decl.pop()].append((outer_xy, holes_xy))
            elif (not removing and not keep_mode
                    and any(_poly_covers(poly, ip_xy) and any(
                        _poly_covers(fpoly, ip_xy) and fplus != plus
                        for fpoly, fplus in fresh_polys)
                        for poly, plus in old_boundary_polys)):
                if partition_segs and _meets_partition(outer_xy, holes_xy):
                    partitions.append((outer_xy, holes_xy))
                    continue
                # The strip is inside the solid now, and so is its outline:
                # the old crease along its rim (a riser's top edge) is the
                # op's seam from here on, free to dissolve when the next
                # round rebuilds the plane beside it (fuzz prism seed 80).
                rim = [(to3d(loop[i]), to3d(loop[(i + 1) % len(loop)]))
                       for loop in (outer_xy, *holes_xy)
                       for i in range(len(loop))]
                if op is not None:
                    op.extend(rim)
                if cache is not None:
                    cache.dropped.extend(rim)
            elif (not removing or not decl) and (
                any(_poly_covers(poly, ip_xy) for poly, _ in old_polys)
                or (keep_mode and any(_poly_covers(poly, ip_xy)
                                      for poly, _ in fresh_cover_polys))
            ):
                # Existing structure — or, in keep mode, the stack's own fresh
                # quad cutting through solid interior: a Ctrl-stack grown into
                # the body lays brand-new divisions where no face existed.
                partitions.append((outer_xy, holes_xy))
        else:         # material on neither side
            if not removing and len(decl) == 1:
                # An outward sweep envelops old boundary faces that still
                # count in parity ("void below" misread): its own quad
                # declares the new material side.
                solid_by_side[not decl.pop()].append((outer_xy, holes_xy))
            elif not decl and any(
                    _poly_covers(poly, ip_xy) for poly, _ in old_polys):
                sheets.append((outer_xy, holes_xy))
            # otherwise: op debris (a flush-landed cap or collapsed fin)

    # Creases: plane edges a non-coplanar face stands on. The union must keep a
    # boundary there (a roof stays split over its dividing wall). Stored as 2D
    # segments — the union tests lie-on geometrically, since the arrangement
    # may have split these edges at crossings.
    #
    # With ``op`` (the push's own naive faces), plane edges incident to *no*
    # op face are the user's hand-drawn subdivisions (a diagonal splitting a
    # wall) and survive the union too — only the op's seams (the stacked
    # strip's belt, the mouth ring) dissolve. ``op=None`` keeps the plain
    # dissolve-everything semantics for direct callers.
    # ``op`` = the push's own rim *segments* (3D position pairs, captured at
    # fixpoint entry — they outlive the op faces, which earlier rounds may
    # replace). A plane edge lying on one is the op's seam (a flush landing's
    # contact line, a strip belt — possibly split since) and may dissolve;
    # any other face-bearing plane edge is the user's structure and survives
    # the union (A.4). ``op=None`` keeps the plain dissolve-everything
    # semantics for direct callers.
    op_rim_segs: list = []
    if op is not None:
        for a3, b3 in op:
            if _on_plane(a3, origin, normal) and _on_plane(b3, origin, normal):
                op_rim_segs.append((to2d(a3), to2d(b3)))

    def _parts_paint(e) -> bool:
        """The edge parts two faces painted differently: the line between
        two coloured quadrants, even where the push's rim runs along it.
        Dissolved, one paint took the whole plane (#649: a quadrant pulled
        up and pushed back level turned the four of them green)."""
        attrs = [f.attrs or {} for f in e.faces]
        return any(a != attrs[0] for a in attrs[1:])

    # Explicit boundaries of the moved cap remain separate selectable
    # regions when it lands flush with a neighbouring face. These only
    # constrain the union of surviving regions: they cannot retain a face
    # classified as empty or recreate a collapsed internal wall.
    #
    # Only on the cap's OWN plane — the one plane that carries the whole
    # rim. A single rim edge also lies on every plane it runs along: a
    # door's sill lies on the floor. Kept there, it split the floor of a
    # door pushed through its wall along the far face (a hair off true,
    # #1076/#1094: 23 faces instead of 22) — that line was never a flush
    # landing, just the cap's edge grazing another surface. On the cap's
    # plane a through push or a collapse leaves the region inside the rim
    # empty, so the rim bounds nothing kept and changes nothing; only a
    # cap flush with a neighbour that survives there keeps its outline
    # (Marco, 19-11: #864 goes into 0.6.3, as the reference behaves).
    keep_segs = ([(to2d(a), to2d(b)) for a, b in keep_edges]
                 if keep_edges and all(
                     _on_plane(a, origin, normal)
                     and _on_plane(b, origin, normal)
                     for a, b in keep_edges)
                 else [])
    # The plane's edges in order: a crease is kept outright; a flat edge
    # with faces is kept unless it lies on the op's rim — asked for all of
    # them at once (one native call), then decided in the same order.
    plane_segs: list = []
    flat_edges: list = []       # the edge to ask about, or None for a crease
    for e in scope_edges:
        if not (_on_plane(e.a, origin, normal) and _on_plane(e.b, origin, normal)):
            continue
        if any(abs(QVector3D.dotProduct(_fnormal(f), normal)) < 0.999
               for f in e.faces):
            plane_segs.append((to2d(e.a), to2d(e.b)))
            flat_edges.append(None)
        elif op is not None and e.faces:
            plane_segs.append((to2d(e.a), to2d(e.b)))
            flat_edges.append(e)
    on_op_rim = iter(_pairs_on_segs(
        [s for s, e in zip(plane_segs, flat_edges) if e is not None],
        op_rim_segs))
    for seg, e in zip(plane_segs, flat_edges):
        if e is None or not next(on_op_rim) or _parts_paint(e):
            keep_segs.append(seg)

    result = []
    for mat_plus, regions in solid_by_side.items():
        if not regions:
            continue
        for outer, holes in _union_outline(regions, keep_segs):
            # CCW in (u, v) gives a +normal face; flip when the material is on
            # the +side so the face points outward (toward the empty side).
            if mat_plus:
                outer = list(reversed(outer))
                holes = [list(reversed(h)) for h in holes]
            result.append(
                ([to3d(p) for p in outer],
                 [[to3d(p) for p in h] for h in holes], False)
            )
    if partitions:
        # Interior partitions have no outward side; keep the arrangement's
        # winding (orientation leaves them as-is anyway).
        for outer, holes in _union_outline(partitions, keep_segs):
            result.append(
                ([to3d(p) for p in outer],
                 [[to3d(p) for p in h] for h in holes], True)
            )
    if sheets:
        # Free sheets (flat drawing attached to the solid) — not boundary, not
        # partition; they survive the rebuild as plain faces.
        for outer, holes in _union_outline(sheets, keep_segs):
            result.append(
                ([to3d(p) for p in outer],
                 [[to3d(p) for p in h] for h in holes], False)
            )
    return result


def _donor_indices(faces_xy, donors):
    """For each ``(outer, holes)`` of ``faces_xy``, the index of the first
    of ``donors`` — ``(outer, holes, attrs)`` — whose polygon holds the
    face's test point, ``-1`` for none: by the Rust kernel, or ``None`` when
    it is off or abstains."""
    if not topo_native.enabled("outline"):
        return None
    flat = _flat_loops(faces_xy)
    dflat = _flat_loops((o, hs) for o, hs, _attrs in donors)
    if flat is None or dflat is None:
        return None
    plan = topo_native.call("outline", "outline_donors", flat[1], flat[2],
                            flat[3], dflat[1], dflat[2], dflat[3])
    return None if plan is None else plan[1]


def _coplanar_on(face, origin, normal, cache=None) -> bool:
    fn = face.normal().normalized() if cache is None else cache.normal(face)
    if abs(QVector3D.dotProduct(fn, normal)) <= 0.999:
        return False
    fc = face.centroid() if cache is None else cache.centroid(face)
    return _on_plane(fc, origin, normal)


def _canon_loop(loop) -> tuple:
    """Canonical form of a vertex-position cycle: rotated so the smallest key
    leads. Winding is preserved (an orientation flip is a real change)."""
    keys = [(round(p.x() / 1e-4), round(p.y() / 1e-4), round(p.z() / 1e-4))
            for p in loop]
    i = min(range(len(keys)), key=lambda j: keys[j])
    return tuple(keys[i:] + keys[:i])


def _canon_faces(faces_as_loops) -> frozenset:
    """Order-free fingerprint of a set of faces given as ``(outer, holes,
    is_partition)``."""
    return frozenset(
        (_canon_loop(outer), frozenset(_canon_loop(h) for h in holes), interior)
        for outer, holes, interior in faces_as_loops
    )


def apply_rebuild(mesh, origin: QVector3D, normal: QVector3D,
                  fresh=(), keep_mode: bool = False,
                  removing: bool = True, prune: bool = True,
                  op=None, cache: Optional[RebuildCache] = None,
                  keep_edges=()) -> bool:
    """Rebuild one plane of ``mesh`` in place: replace its coplanar faces with the
    deterministic solid faces from :func:`rebuild_plane`, and prune the edges left
    interior to the plane (a dissolved seam) that now border nothing. Returns
    whether anything changed — **False when the plane already matches** the
    rebuilt result, so callers can iterate rebuilds to a fixpoint and know it
    terminates. No-op when the rebuild can't trace the plane (``None``); an
    *empty* rebuild is a real answer — every region is phantom or interior
    (a zero-thickness fin left by a flush collapse) — and removes the plane's
    faces. ``fresh`` (this push's new faces) lets the rebuild resolve regions
    a partition used to cover (see :func:`rebuild_plane`).

    ``prune=False`` keeps the faceless plane edges: inside the fixpoint loop a
    region can be mis-dropped while a neighbouring plane still carries its
    dirty coincidences, and a later round can only re-trace it if its edges
    survive — the caller prunes once the loop converges
    (:func:`prune_plane_debris`).

    The caller snapshots for undo (the push wraps the whole mutation), so this
    keeps no inverse of its own."""
    normal = normal.normalized()
    rebuilt = rebuild_plane(mesh, origin, normal, fresh, keep_mode, removing,
                            op, cache, keep_edges)
    if rebuilt is None:
        return False
    scope = cache.scope(mesh) if cache is not None else None
    old = [f for f in (mesh.faces if scope is None else scope[0])
           if _coplanar_on(f, origin, normal, cache)]
    if _canon_faces(rebuilt) == _canon_faces(
        [(list(f.vertices), [list(h) for h in f.holes], f.interior)
         for f in old]
    ):
        return False  # plane already in its rebuilt form — stable
    if cache is not None:
        # From here the mesh changes, so the memoised parity set is stale.
        # (Per-face memos stay valid: faces are replaced, never mutated.)
        cache.token += 1
    # Region inheritance: a new face takes the attrs (material, future BIM
    # tag) of the old face whose interior contains its interior point — the
    # face it is the continuation of. Captured before the removal.
    u, v = plane_basis(normal)

    def to2d(p):
        d = p - origin
        return (QVector3D.dotProduct(d, u), QVector3D.dotProduct(d, v))

    donors = [
        ([to2d(p) for p in f.vertices],
         [[to2d(p) for p in h] for h in f.holes], dict(f.attrs))
        for f in old if f.attrs
    ]
    # Which donor each rebuilt face takes after, in one native call (the
    # loops are positions, not mesh objects: asking before the faces exist
    # changes nothing); None = found face by face below, as always.
    donor_idx = _donor_indices(
        [([to2d(p) for p in outer],
          [[to2d(p) for p in h] for h in (holes or [])])
         for outer, holes, _i in rebuilt], donors) if donors else None
    for f in old:
        mesh.remove_face(f)
    added = []
    for fi, (outer, holes, interior) in enumerate(rebuilt):
        nf = mesh.add_face(outer, holes or None)
        nf.interior = interior
        added.append(nf)
        if donor_idx is not None:
            if donor_idx[fi] >= 0:
                nf.attrs = dict(donors[donor_idx[fi]][2])
        elif donors:
            ip = _region_test_point([to2d(p) for p in outer],
                                    [[to2d(p) for p in h] for h in (holes or [])])
            for o_xy, hs_xy, attrs in donors:
                if _point_in_polygon(ip, o_xy) and not any(
                        _point_in_polygon(ip, h) for h in hs_xy):
                    nf.attrs = dict(attrs)
                    break
    # Identity follows geometry, independently of whether a donor has paint.
    identified = sorted((f for f in old if f.uid),
                        key=lambda f: f.net_area(), reverse=True)
    if identified:
        shapes = [([to2d(p) for p in f.vertices],
                   [[to2d(p) for p in h] for h in f.holes], {})
                  for f in identified]
        continuations = {}
        for nf in added:
            ip = _region_test_point([to2d(p) for p in nf.vertices],
                                    [[to2d(p) for p in h] for h in nf.holes])
            for di, (outer, holes, _attrs) in enumerate(shapes):
                if _point_in_polygon(ip, outer) and not any(
                        _point_in_polygon(ip, h) for h in holes):
                    continuations.setdefault(di, []).append(nf)
                    break
        from core.mesh import inherit_face_uid
        for di, pieces in continuations.items():
            inherit_face_uid(identified[di], pieces)
    if prune:
        prune_plane_debris(mesh, origin, normal)
    return True


def prune_plane_debris(mesh, origin: QVector3D, normal: QVector3D) -> None:
    """Drop edges that lie fully on the plane and face nothing — the interior
    seams a union dissolved. Perimeter edges still border a wall, so they keep
    a face and survive. Vertices those edges leave behind with no incidence at
    all go too (they would otherwise haunt snapping)."""
    for e in list(mesh.edges):
        if (not e.faces
                and _on_plane(e.a, origin, normal)
                and _on_plane(e.b, origin, normal)):
            mesh.remove_edge(e)
    # Only vertices no face loop references either — deregistering a vertex a
    # loop still holds would make later welds mint a duplicate object at the
    # same position, silently severing that face's adjacency.
    referenced = {
        lv for f in mesh.faces for lp in (f.loop, *f.hole_loops) for lv in lp
    }
    for v in list(mesh.vertices):
        if not v.edges and v not in referenced:
            mesh.vertices.remove(v)
            if mesh._registry.get(_vkey(v.position)) is v:
                del mesh._registry[_vkey(v.position)]


def plane_key(point: QVector3D, normal: QVector3D):
    """Canonical ``(key, origin, normal)`` for the plane through ``point`` with
    ``normal``: the normal's largest-magnitude component is made positive, so a
    face and its flip map to one plane while the two sides of a slab stay
    distinct (their offsets ``d`` differ)."""
    n = normal.normalized()
    comps = (n.x(), n.y(), n.z())
    if comps[max(range(3), key=lambda i: abs(comps[i]))] < 0:
        n = -n
    d = QVector3D.dotProduct(n, point)
    return (round(n.x(), 3), round(n.y(), 3), round(n.z(), 3), round(d, 3)), point, n


def crack_planes(mesh, near=None) -> list:
    """Representative ``(origin, normal)`` for each distinct plane that carries a
    crack — a boundary edge bordering a single face. These are the planes a
    nested push can leave unclosed, the ones :func:`apply_rebuild` should
    recompute (the deterministic replacement for ``cap_boundary_loops``).

    ``near`` — a box ``(x0, y0, z0, x1, y1, z1)`` — keeps only the cracks with
    an end inside it: the ones the operation that box surrounds can have left.
    An imported model is open in many places, and every push re-rebuilt every
    plane with a crack anywhere in the group: 178 planes, minutes, for one
    face of the Plaza (09-10) — and planes far from the push recomputed."""
    seen: dict = {}

    def inside(p) -> bool:
        return (near[0] <= p.x() <= near[3] and near[1] <= p.y() <= near[4]
                and near[2] <= p.z() <= near[5])

    for e in mesh.edges:
        if len(e.faces) != 1:
            continue
        if near is not None and not (inside(e.a) or inside(e.b)):
            continue
        f = e.faces[0]
        key, origin, n = plane_key(f.centroid(), f.normal())
        if key not in seen:
            seen[key] = (origin, n)
    return list(seen.values())


def edges_along(mesh, segments) -> list:
    """Every edge of ``mesh`` lying along one of ``segments`` — the outline
    of a strip a rebuild dropped as inside the solid (issue #94). The plane
    beside it was rebuilt BEFORE the strip went and kept that rim as a crease
    between two faces that are now coplanar (fuzz prism seed 80); the caller
    dissolves exactly those, and nothing else in the plane is recomputed —
    a full re-rebuild there misread open sheets (the rings' membranes) as
    material and capped a hole."""
    if not segments:
        return []

    def on(p, a, b) -> bool:
        ab = b - a
        L2 = ab.lengthSquared()
        if L2 < 1e-18:
            return (p - a).length() < _ON_PLANE
        t = QVector3D.dotProduct(p - a, ab) / L2
        if t < -1e-9 or t > 1 + 1e-9:
            return False
        return (a + ab * t - p).length() < _ON_PLANE

    return [e for e in mesh.edges
            if any(on(e.a, a, b) and on(e.b, a, b) for a, b in segments)]


# cos²(1e-4 rad): the most two normals may differ to be read as ONE plane
# drawn a hair out of true (#1076: a door 0.2 mm off over 2 m, 7.5e-5).
# An imported panel leaning 5e-4 next to an exact new face is two planes:
# correcting it changed which pushes a broken bench model refused.
_HAIR_COS2 = math.cos(1e-4) ** 2


def _off_plane(face, origin, normal) -> float:
    """The farthest any of ``face``'s vertices sits from the plane."""
    return max(abs(QVector3D.dotProduct(v.position - origin, normal))
               for lp in (face.loop, *face.hole_loops) for v in lp)


def _drops_its_neighbour(f, nf, g) -> bool:
    """Whether the plane read off the op's face ``f`` would leave part of
    its bigger coplanar neighbour ``g`` off the plane, while ``g``'s own
    normal through ``f`` keeps both on it: one plane drawn a hair out of
    true, not two planes (#1076)."""
    half = _ON_PLANE / 2
    gn = g.normal().normalized()
    if QVector3D.dotProduct(nf, gn) ** 2 < _HAIR_COS2:
        return False                    # two planes, not one out of true
    oc = f.centroid()
    if _off_plane(g, oc, nf) <= half:
        return False                    # the op's plane already holds it
    return _off_plane(g, oc, gn) <= half and _off_plane(f, oc, gn) <= half


def seam_planes(mesh, new_faces) -> list:
    """Representative ``(origin, normal)`` for each plane where one of this
    operation's ``new_faces`` ended up coplanar-edge-adjacent to another face —
    the seams and overlaps a naive extrude leaves behind: a strip stacked on an
    existing wall, a phantom quad over a wall about to be notched, a fresh cap
    flush with an old roof, or two fresh quads split at a T-junction. These are
    exactly the planes :func:`apply_rebuild` must recompute so the deterministic
    union dissolves them (the replacement for the winding-tolerant coplanar
    merge of ``run_stitch`` phase 3).

    The plane is read off the op's face unless that would leave part of
    its bigger coplanar neighbour off the plane while the neighbour's own
    normal holds both; then that normal is used (the origin stays on the
    op's face). A push's new faces are small and inherit any tilt of the
    pushed face (a door drawn 1 mm out of plumb sweeps a pocket floor that
    leans 2e-5): read off that floor, the room's plane drifted past the
    on-plane tolerance a few metres away, the far half of its outline fell
    out of the arrangement, and the whole floor went as «not traced» --
    the push refused, more often the bigger the model (#1076)."""
    seen: dict = {}
    for f in new_faces:
        if f not in mesh.faces:
            continue
        nf = f.normal().normalized()
        for lp in (f.loop, *f.hole_loops):
            n = len(lp)
            for i in range(n):
                e = mesh.find_edge(lp[i], lp[(i + 1) % n])
                if e is None:
                    continue
                for g in e.faces:
                    if g is f:
                        continue
                    if abs(QVector3D.dotProduct(
                            nf, g.normal().normalized())) > 0.999:
                        key, origin, cn = plane_key(f.centroid(), nf)
                        if key in seen and seen[key][0]:
                            continue        # already corrected from a big face
                        if g.area() > f.area() and _drops_its_neighbour(
                                f, nf, g):
                            # Its normal, through the op's own face.
                            _, origin, cn = plane_key(f.centroid(),
                                                      g.normal())
                            seen[key] = (True, origin, cn)
                        elif key not in seen:
                            seen[key] = (False, origin, cn)
    return [(o, n) for _a, o, n in seen.values()]
