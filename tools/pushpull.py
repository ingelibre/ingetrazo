# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Push/Pull tool: extrude a face along its normal.

UX (the usual push/pull convention):
- Hover a face; the cursor picks the front-most face under it.
- First click: lock onto that face and start a drag along its normal.
- Subsequent mouse motion slides the extrusion preview (wireframe of
  the future box) along the normal axis. Length is shown near the
  midpoint, same overlay as the line tool.
- Second click commits at the current distance.
- Typing a number + Enter (VCB) commits at exactly that distance,
  preserving the current direction's sign; a negative value ("-2")
  reverses it, and unit suffixes ("30cm", "1500mm") are understood.
- **Ctrl** = push/pull a copy: the start face stays in place (a slab
  division) and the extrusion stacks as a new segment — how floors are
  stacked.
- **Double-click** repeats the last committed distance on the face under
  the cursor (with Ctrl, as a copy).
- **Several faces selected**: pushing or pulling any one of them moves them
  all the same distance, each along its own normal, as one undo step.
- Esc cancels without committing.

Commit pipeline (the deterministic root-fix, no case tree):
1. Orient the mesh outward (entry invariant; no-op on open sheets).
2. Build the *naive* extrusion: consumed/kept base, moved cap (with holes),
   one wall quad per boundary/hole edge — even where a quad lands on an
   existing face's plane.
3. Stitch connectivity (T-junctions, collinear vertices).
4. On a solid: deterministically rebuild every touched plane (seams, overlaps,
   cracks) from its edges via ``core.cap_rebuild``; on a flat sheet, fall back
   to the seeded coplanar merge (no outward side exists there).
5. Orient outward again — every committed solid upholds the invariant.

A bordered (embedded) base face is consumed either direction — pushing in
carves a recess / step / through-hole (the far face is punched when the push
reaches it); pushing out grows the solid. A free-standing face keeps its base
as the cap of the new box.
"""
from __future__ import annotations

import math
import time
import weakref

from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

from core.geometry import Face
from core.i18n import tr
from core.mesh import _STITCH_TOL, PAINT_KEYS, Mesh, turn_face_over
# MeshFace is core.mesh's Face — the class scene meshes are built from. The
# geometry.Face imported above is a DIFFERENT legacy class; an isinstance
# against IT is always False, so the preselection arm checks MeshFace.
from core.mesh import Face as MeshFace
from core.history import (
    AddEdgeCommand,
    AddFaceCommand,
    DeleteFaceCommand,
    PruneOrphanEdgesCommand,
    SnapshotMutation,
    run_stitch,
    subtract_loop_from_face,
    translate_points,
)
from core.arrangement import _interior_point, _point_in_polygon, plane_basis
from core.orient import (_ray_triangle, is_closed, orient_outward,
                         orient_outward_each)
from core.cap_rebuild import (
    RebuildCache,
    _canon_loop,
    apply_rebuild,
    crack_planes,
    edges_along,
    plane_key,
    prune_plane_debris,
    seam_planes,
)
from core.topology import (
    _faces_coplanar,
    _key,
    _mesh_is_flat,
    classify_push_edge,
    heal_overlapping_faces,
    loop_inside_face,
    _SPLIT_TOLERANCE,
    _segment_on_face_boundary,
    refine_loop_with_points,
    LoopPoints,
)
from tools.base import Tool, ToolContext, ctrl_clause
from core.units import fmt_len


def _geometry_version(scene) -> int:
    """What the model's caches key on (Scene.geometry_version), or the plain
    version of a stand-in scene."""
    return getattr(scene, "geometry_version", scene.version)


def _bits3(p) -> bytes:
    """A point's three coordinates as their float32 bits (QVector3D's ==
    is a fuzzy compare)."""
    import struct
    return struct.pack("<3f", p.x(), p.y(), p.z())


def _project_loop_2d(loop, normal):
    u, v = plane_basis(normal)
    return [(QVector3D.dotProduct(p, u), QVector3D.dotProduct(p, v)) for p in loop]


def _loops_overlap_2d(a_xy, b_xy) -> bool:
    """Whether two loops projected to the same plane overlap laterally: a
    representative interior point of one inside the other, or any vertex
    strictly inside. Good for the push-clamp candidates (a far cap under the
    whole loop, a floor under a corner notch); exotic offset-cross overlaps
    with no contained vertex are not the clamp's concern. Holes are ignored."""
    if _point_in_polygon(_interior_point(a_xy), b_xy):
        return True
    if _point_in_polygon(_interior_point(b_xy), a_xy):
        return True
    return any(_point_in_polygon(p, b_xy) for p in a_xy) or \
        any(_point_in_polygon(p, a_xy) for p in b_xy)


class _GroupScene:
    """Scene facade aiming the push/pull machinery at a Group's isolated mesh.

    Mirrors the slice of :class:`core.scene.Scene` the commands, the stitch and
    the per-plane rebuild touch — ``mesh`` / ``faces`` / ``edges`` /
    ``selection`` / ``version`` — so the whole pipeline runs unchanged inside
    the group (its geometry is already in world coordinates). The version
    bump lands on the real scene so the viewport re-renders."""

    def __init__(self, scene, group) -> None:
        self._scene = scene
        self.mesh = group.mesh
        self.selection = scene.selection

    @property
    def faces(self):
        return self.mesh.faces

    @property
    def edges(self):
        return self.mesh.edges

    @property
    def version(self):
        return self._scene.version

    @version.setter
    def version(self, value):
        self._scene.version = value


def _boundary_cracks(mesh) -> int:
    """How many edges of ``mesh`` have an odd number of boundary faces
    (faces not marked interior). Round a sound solid's edge the boundary
    comes in pairs: two faces, or none where partitions meet inside. A
    push must not add an edge that breaks that."""
    return sum(1 for e in mesh.edges
               if sum(1 for f in e.faces if not f.interior) % 2)


def _position_keys(points) -> frozenset:
    """The positions of ``points`` as rounded tuples, to match loops made of
    different vertex objects."""
    return frozenset((round(p.x(), 4), round(p.y(), 4), round(p.z(), 4))
                     for p in points)


def _close_uncovered_hole(mesh, rim: frozenset) -> bool:
    """Fill the hole a pulled base leaves uncovered.

    A pit pushed down to the solid's bottom plane is left as a flat floor
    lying over a hole of the same shape in the bottom face: the floor faces
    up, the bottom around it faces down, and the outside is on both sides
    of the floor. Pulling the floor back up takes it away, and the hole in
    the bottom face is left open on every edge, so the push was refused,
    at any distance. The material now stands on that plane, so the hole is
    filled: the bottom face loses it. Only a hole with exactly the pulled
    base's rim and nothing else on its edges is filled. Returns whether one
    was."""
    filled = False
    for f in list(mesh.faces):
        for loop in list(f.hole_loops):
            if _position_keys(v.position for v in loop) != rim:
                continue
            n = len(loop)
            edges = [mesh.find_edge(loop[i], loop[(i + 1) % n])
                     for i in range(n)]
            if not all(e is not None and e.faces == [f] for e in edges):
                continue
            mesh.remove_hole(f, loop)
            for e in edges:
                if not e.faces:
                    mesh.remove_edge(e)
            filled = True
    if filled:
        mesh.prune_orphan_vertices()
    return filled


def _drop_stranded_partitions(mesh) -> bool:
    """Remove the partitions a push left with nothing around them.

    A kept base standing on a face's plane (a beam's end butting into a
    wall) has its whole rim on that face. Pushing the face out past it
    swallows the beam's end into the wall, and the rebuild drops every face
    around the old base, but not the base itself: it is left floating, open
    on every edge, and the push was refused. A partition whose every edge
    borders nothing else is inside the solid by then, so it goes. Only
    faces marked as partitions are ever removed. Returns whether anything
    was removed."""
    removed = False
    while True:
        stranded = []
        for f in mesh.faces:
            if not f.interior:
                continue
            edges = []
            for lp in (f.loop, *f.hole_loops):
                n = len(lp)
                edges.extend(mesh.find_edge(lp[i], lp[(i + 1) % n])
                             for i in range(n))
            if edges and all(e is not None and e.faces == [f] for e in edges):
                stranded.append((f, edges))
        if not stranded:
            return removed
        for f, edges in stranded:
            mesh.remove_face(f)
            for e in edges:
                if not e.faces:
                    mesh.remove_edge(e)
        mesh.prune_orphan_vertices()
        removed = True


def _component_is_closed(mesh, face) -> bool:
    """Whether ``face``'s edge-connected component is watertight — every edge
    reachable from it borders at least two faces. An open sheet (a flat
    drawing) reaches a boundary edge and reads ``False`` even when a closed
    solid exists elsewhere in the same mesh."""
    seen = {face}
    stack = [face]
    while stack:
        f = stack.pop()
        for lp in (f.loop, *f.hole_loops):
            n = len(lp)
            for i in range(n):
                e = mesh.find_edge(lp[i], lp[(i + 1) % n])
                if e is None:
                    continue
                if len(e.faces) < 2:
                    return False
                for g in e.faces:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
    return True


def _swept_by_push(neighbour: Face, push_normal: QVector3D) -> bool:
    """Whether ``neighbour`` is *swept* by a push along ``push_normal`` — it has
    an edge parallel to the push, so translating its shared edge slides the wall
    along its own length (a prism wall getting taller). A cap perpendicular to
    the prism axis (a triangular floor/top) has no such edge, so pushing one of
    *its* edges out would shear it instead — that case must add a coplanar strip
    (a box bump), not translate/extend."""
    n = push_normal.normalized()
    verts = neighbour.vertices
    m = len(verts)
    for i in range(m):
        e = verts[(i + 1) % m] - verts[i]
        if e.length() > 1e-9 and abs(QVector3D.dotProduct(e.normalized(), n)) > 0.999:
            return True
    return False


_RIM_SNAP = 5e-4
# How far apart a hand-drawn face's corners may stand, along its own normal,
# and still be read as one flat face meeting the opposite wall (#1076).
_OUT_OF_TRUE = 2e-3


def _onto_rim(p: QVector3D, face: Face) -> QVector3D:
    """``p`` laid on ``face``'s outline when it lands within ``_RIM_SNAP``
    of it: a corner of the outline first, else the nearest point of an
    outline edge. A door a hair out of true, pushed through its wall,
    reaches the far side with its sill a hundredth of a millimetre above
    the floor's edge: left there, the opening's foot made a sliver and an
    edge with three faces instead of meeting the floor (#1076)."""
    verts = face.vertices
    near = min(verts, key=lambda v: (v - p).lengthSquared())
    if (near - p).length() <= _RIM_SNAP:
        return QVector3D(near)
    best, best_d = p, _RIM_SNAP
    m = len(verts)
    for i in range(m):
        a, b = verts[i], verts[(i + 1) % m]
        ab = b - a
        ll = ab.lengthSquared()
        if ll < 1e-18:
            continue
        t = QVector3D.dotProduct(p - a, ab) / ll
        if not 0.0 < t < 1.0:
            continue
        q = a + ab * t
        d = (q - p).length()
        if d < best_d:
            best, best_d = q, d
    return best


def _faces_with_key(scene, faces, keys, holes: bool = False):
    """``faces`` — the faces of ``scene``'s mesh — or, when the mesh's
    mirror can tell (:mod:`core.mesh_mirror`), only those that can have a
    corner whose ``_key`` is in ``keys`` (on a hole too with ``holes``), in
    the same order: for a scan that passes over every other face."""
    mesh = getattr(scene, "mesh", None)
    if mesh is None or mesh.faces is not faces:
        return faces
    from core import mesh_mirror
    near = mesh_mirror.faces_near_keys(mesh, keys, holes)
    return faces if near is None else near


def _corner_dragged(face: Face, rim: set, push_normal: QVector3D) -> bool:
    """Whether a prism-cap translate moving the ``rim`` positions along
    ``push_normal`` would bend ``face`` at one of them — any of its vertices
    on the rim that isn't a straight-through point of an edge running with
    the push."""
    n = push_normal.normalized()
    for loop in [face.vertices, *face.holes]:
        m = len(loop)
        for i, v in enumerate(loop):
            if _key(v) not in rim:
                continue
            a, b = loop[i - 1] - v, loop[(i + 1) % m] - v
            if (a.length() < 1e-9 or b.length() < 1e-9
                    or abs(QVector3D.dotProduct(a.normalized(), n)) < 0.999
                    or abs(QVector3D.dotProduct(b.normalized(), n)) < 0.999):
                return True
    return False


# The smallest extrusion that still moves geometry: anything below the mesh's
# weld resolution (1e-4, ~0.1 mm) would weld the top loop onto the base loop
# vertex-by-vertex and degenerate the wall quads. Treated as a no-op push.
_MIN_EXTRUDE = 2e-4

#: Below this many pixels between press and release, the "drag" was a
#: jittery click, not a stroke: the release belongs to the click-click
#: rhythm and must not commit. Same release-vs-click disambiguation as
#: Follow Me (tools/followme.py), same threshold.
_DRAG_PX = 6.0




def _paint_of(face) -> dict:
    """The base face's paint, ready to stamp on the geometry a push creates.

    The material extrudes with the shape: pull a textured rectangle
    up and the four sides come out textured too, not bare. Only the moved cap
    inherited it here, so a pushed rectangle gave a box with one painted face
    (Marco, 2026-08-27).

    The texture's per-face ``uvw`` is deliberately NOT carried. It is a
    world→UV map fitted in the BASE's plane, so evaluating it on a wall that
    stands up out of that plane leaves the image constant along the extrusion
    — the texture smears into stripes. Dropped, each new face falls to the
    default planar projection in its OWN plane at the material's tile size,
    which is what a .skp reader draws; ``planar`` says so out loud, so the .skp
    exporter writes the default projection instead of pinning a matrix.

    The cap is not handled here: it is the base's continuation, keeps the full
    attrs (``uvw`` included), and so keeps the exact texture placement — a
    translation along the normal leaves an in-plane map unchanged.
    """
    attrs = face.attrs or {}
    paint = {k: attrs[k] for k in PAINT_KEYS if k in attrs}
    tex = paint.get("texture")
    if tex:
        paint["texture"] = {**{k: v for k, v in tex.items() if k != "uvw"},
                            "planar": True}
    return paint


def _seam_planes_along(mesh, segments) -> list:
    """``(origin, normal)`` of each plane where an edge along ``segments``
    parts two coplanar faces facing the same way with the same paint."""
    out = []
    for e in edges_along(mesh, segments):
        if len(e.faces) != 2:
            continue
        fa, fb = e.faces
        if (fa.interior or fb.interior
                or (fa.attrs or {}) != (fb.attrs or {})
                or QVector3D.dotProduct(fa.normal().normalized(),
                                        fb.normal().normalized()) < 0.9999):
            continue
        out.append((fa.centroid(), fa.normal()))
    return out


def _faces_window(faces):
    """The box around ``faces`` grown by 1 cm (plus a relative term far from
    the origin), or ``None`` for none — every crack then, as before."""
    xs, ys, zs = [], [], []
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            for v in lp:
                p = v.position
                xs.append(p.x()); ys.append(p.y()); zs.append(p.z())
    if not xs:
        return None
    lo = (min(xs), min(ys), min(zs))
    hi = (max(xs), max(ys), max(zs))
    m = 0.01 + 1e-6 * max(abs(c) for c in lo + hi)
    return (lo[0] - m, lo[1] - m, lo[2] - m, hi[0] + m, hi[1] + m, hi[2] + m)



def _face_shape(face) -> tuple:
    """Which way round a face is wound does not matter here: whether the
    rebuild handed back the same face, outline and holes."""
    def loop(pts):
        pts = list(pts)
        return min(_canon_loop(pts), _canon_loop(pts[::-1]))
    return (loop(face.vertices), frozenset(loop(h) for h in face.holes),
            face.interior)


def _scan_kernel(vp, proj):
    """``(native, mvp, width, height)`` when the engine can stand in for
    ``proj`` in the corner scan — the real ``Viewport._project_px``, whose
    arithmetic it repeats — else None (Python; test stubs project their
    own way)."""
    if proj is None:
        return None
    from core import _native
    mod = _native.native
    if mod is None or not hasattr(mod, "px_near_sorted"):
        return None
    from views.viewport import Viewport
    if getattr(proj, "__func__", None) is not Viewport._project_px:
        return None
    import numpy as np
    m = np.ascontiguousarray(vp._np_mvp(), dtype=np.float64)
    return mod, m, float(vp.width()), float(vp.height())


class _MergedRows:
    """The candidate vertices of several meshes as one list (global row
    ``k`` is the ``k``-th candidate of the concatenation), read only where
    asked: a pile of prototypes holds a million corners within the radius
    (#1092)."""

    def __init__(self, found):
        import numpy as np
        self._parts = [(f[0], f[2]) for f in found]
        self._ends = np.cumsum([len(f[2]) for f in found])

    def __getitem__(self, k):
        import numpy as np
        k = int(k)
        j = int(np.searchsorted(self._ends, k, side="right"))
        verts, cand = self._parts[j]
        start = int(self._ends[j - 1]) if j else 0
        return verts[int(cand[k - start])]


def _sweep_spec(face, off) -> tuple:
    """``(rings, off, cap_attrs, wall_attrs)``: what the drag overlay sweeps
    of ``face`` — its rings (outer first) and its paint. The walls take
    the base's PAINT, re-anchored to their own planes — the same thing
    the commit stamps on them, so the drag shows the material the push is
    about to produce instead of bare cream."""
    attrs = dict(face.attrs) if face.attrs else None
    wall_attrs = _paint_of(face) or None
    rings = [list(face.vertices)] + [list(h) for h in face.holes]
    return rings, off, attrs, wall_attrs


def _swept_faces(spec, ring_pairs: list) -> list:
    """The overlay's faces of one :func:`_sweep_spec`: the moved cap (holes
    carried) and one quad per edge of every ring; its ``(base_ring,
    moved_ring)`` pairs join ``ring_pairs``, which the wireframe reads."""
    rings, off, attrs, wall_attrs = spec
    pairs = [(low, [p + off for p in low]) for low in rings]
    ring_pairs += pairs
    out = [Face(pairs[0][1], [r[1] for r in pairs[1:]], attrs=attrs)]
    for low, high in pairs:
        count = len(low)
        for i in range(count):
            j = (i + 1) % count
            out.append(Face([low[i], low[j], high[j], high[i]],
                            attrs=wall_attrs))
    return out


def sweep_segments(ring_pairs, curve_cos: float) -> list:
    """The wireframe of a sweep (:meth:`PushPullTool.rubber_band_lines`):
    for each ``(low, high)`` ring pair, the moved edges and the risers
    that will stay hard."""
    segs = []
    for low, high in ring_pairs:
        n = len(low)
        if n < 2:
            continue
        # Wall i spans low[i]→low[i+1]; its normal is that edge crossed
        # with the sweep. The riser at corner i divides walls i-1 and i.
        off = high[0] - low[0]
        normals = []
        for i in range(n):
            nv = QVector3D.crossProduct(low[(i + 1) % n] - low[i], off)
            normals.append(nv.normalized() if nv.length() > 1e-12 else None)
        for i in range(n):
            j = (i + 1) % n
            segs.append((high[i], high[j]))
            a, b = normals[i - 1], normals[i]
            if a is not None and b is not None:
                d = QVector3D.dotProduct(a, b)
                if curve_cos < d < 0.99995:
                    continue          # curve facet: soft once committed
            segs.append((low[i], high[i]))
    return segs


def _sweep_arrays(sweeps, curve_cos: float) -> tuple:
    """``sweeps`` (:func:`_sweep_spec` each) as the engine reads them (see
    :meth:`PushPullTool.preview_sweep_arrays`)."""
    from array import array
    import numpy as np
    xyz, offs = array("f"), array("f")
    sizes, counts, caps, walls = [], [], [], []
    for rings, off, cap_attrs, wall_attrs in sweeps:
        caps.append(cap_attrs)
        walls.append(wall_attrs)
        offs.extend((off.x(), off.y(), off.z()))
        counts.append(len(rings))
        for ring in rings:
            sizes.append(len(ring))
            for p in ring:
                xyz.extend((p.x(), p.y(), p.z()))
    pos = np.frombuffer(xyz, dtype=np.float32).reshape(-1, 3)
    off3 = np.frombuffer(offs, dtype=np.float32).reshape(-1, 3)
    return pos, sizes, counts, off3, caps, walls, float(curve_cos)


class _SweepFaces:
    """The faces of a push's drag overlay, made the first time anything
    reads them (``len``, iteration, indexing, comparison) from the sweeps
    they come from — and with them the tool's wireframe rings, while they
    are still the tool's current overlay. A sweep always has its cap, so
    it is true without being made. ``arrays``: the sweep as the engine
    reads it, once read (:meth:`PushPullTool.preview_sweep_arrays`)."""

    __slots__ = ("_tool", "_sweeps", "_faces", "arrays")

    def __init__(self, tool, sweeps):
        self._tool = tool
        self._sweeps = sweeps
        self._faces = None
        self.arrays = None

    def _made(self) -> list:
        faces = self._faces
        if faces is None:
            pairs: list = []
            faces = []
            for spec in self._sweeps:
                faces += _swept_faces(spec, pairs)
            self._faces = faces
            tool = self._tool
            if tool._light_faces is self and tool._light_rings is None:
                tool._light_rings = pairs
        return faces

    def __bool__(self):
        return bool(self._sweeps)

    def __len__(self):
        return len(self._made())

    def __iter__(self):
        return iter(self._made())

    def __getitem__(self, k):
        return self._made()[k]

    def __contains__(self, x):
        return x in self._made()

    def __eq__(self, other):
        if isinstance(other, _SweepFaces):
            other = other._made()
        return self._made() == other

    def __add__(self, other):
        return self._made() + list(other)

    def __radd__(self, other):
        return list(other) + self._made()

    __hash__ = None

    def __repr__(self):
        return f"_SweepFaces({self._made()!r})"


def _within_segment(seg, outer, tol: float = 1e-5) -> bool:
    """Whether both ends of ``seg`` lie on the segment ``outer``."""
    a, b = outer
    ab = b - a
    ll = QVector3D.dotProduct(ab, ab)
    if ll < 1e-18:
        return False
    for p in seg:
        t = QVector3D.dotProduct(p - a, ab) / ll
        if t < -1e-9 or t > 1 + 1e-9 or (a + ab * t - p).length() > tol:
            return False
    return True


def _sees_through(viewport) -> bool:
    """True when the view draws faces see-through (X-ray, wireframe)."""
    style = getattr(viewport, "_effective_style", None)
    if style is None:
        return False
    from core.style import sees_through_faces
    try:
        return bool(sees_through_faces(style()))
    except Exception:  # noqa: BLE001 — a bare stand-in viewport (tests)
        return False


def _pick_pushable(viewport, x: float, y: float):
    """The face under the cursor as ``(face, group_or_None)``, as
    ``pick_face_any`` gives it — but when the view sees through faces
    (X-ray, wireframe) a closed group's face does not hide a face that CAN
    be pushed behind it. A box drawn on a plan inside a bigger box (a
    group, for a subtraction later) could not be pulled up without hiding
    the bigger one first, X-ray or not: the cursor always landed on the
    outer box, which a push refuses anyway (an architect's request, 07-12).
    Without X-ray the front face still wins: what the eye cannot see is
    not grabbed."""
    face, grp = viewport.pick_face_any(x, y)
    if grp is None or face is None:
        return face, grp
    if not _sees_through(viewport):
        return face, grp
    behind = viewport.pick_face(x, y)
    if behind is None:
        return face, grp
    return behind, None


class PushPullTool(Tool):
    name = "Push / Pull"
    #: P is the usual key for this tool (Marco, 2026-09-10). U, the one
    #: IngeTrazo used until today, stays as a second
    #: shortcut on this same action — a decade of muscle memory is worth a
    #: line of code, and it costs nothing: P is what the card says.
    shortcut = "P"
    shortcut_alt = "U"
    description = (
        "Push or pull a face to extrude it into a solid or cut it "
        "back.")
    uses_snap = False  # picks a face to extrude; no snap markers
    hover_group_edges = True  # …but its distance infers to a group's edge too
    vcb_label = "Distance"
    # Preview lines in the normal edge colour, not the loose orange rubber band,
    # and depth-tested so the forming box hides its own back edges.
    wireframe_color = (0.13, 0.17, 0.23, 1.0)
    wireframe_depth_tested = True
    # The sweep is an OVERLAY, with no material around it to hide anything: a
    # recess drew all four of its walls, and the ones between the eye and the
    # pocket came out back-side-on, in back-face blue, over the shape the user
    # is forming (Marco, 2026-08-27). Real geometry never shows that because
    # the solid hides them. Culling the faces that point away is the same
    # result, and it costs a dot product each.
    preview_cull_back = True

    # Last committed distance (signed along the base's outward normal), shared
    # across activations: double-click repeats it on another face, as
    # push/pull users expect.
    last_distance: float | None = None

    def __init__(self) -> None:
        self.hovered_face: Face | None = None
        self.base_face: Face | None = None
        self.extrusion: float = 0.0  # signed distance along normal
        self.dragging: bool = False
        # Ctrl held = "push/pull a copy": the base face stays in place (a slab
        # division), the extrusion stacks as a new segment instead of growing
        # the neighbours — the classic way to stack floors.
        self._keep_base: bool = False
        # A Ctrl TAP hands the operation over to the modifier: the starting
        # face stays put on THIS push, which is then spent (the classic
        # one-shot modifier, like Copy in Move). `_ctrl_used` remembers that
        # Ctrl was held when the gesture began, so its release does not
        # toggle the mode on the way out.
        self._keep_mode: bool = False
        self._ctrl_used: bool = False
        # Deepest allowed inward push (positive, along −normal), computed at
        # drag start; None = unbounded. The "Offset limited to" clamp.
        self._limit_in: float | None = None
        # The Group whose face is being pushed (None = the loose mesh). The
        # machinery can run on a group's isolated mesh, but the GESTURE no
        # longer offers it: a face inside a group you have not opened is not
        # pushable. See _refuse_closed_group.
        self._group = None
        self._hover_group = None
        # The preselection arm: activated with EXACTLY one loose-mesh Face
        # selected, the tool locks onto it — the
        # hover shade goes up at once, idle hovers do not steal it, and the
        # first click ANYWHERE starts the drag on it. Disarms when a drag
        # starts, on _reset (Esc, deactivate, commit), and when the armed
        # face is no longer in the mesh (undo) — the next idle hover then
        # picks normally again.
        self._selected_arm: bool = False
        # Several faces at once: a drag started on a face while two or more
        # loose-mesh Faces are selected, that face among them, pushes them
        # all — the same distance, each along its own outward normal, one
        # undo step. ``_extra_faces`` (and their outward normals) are the
        # ones riding along with the base face in the drag under way; empty
        # = the ordinary single-face push.
        self._extra_faces: list = []
        self._extra_normals: list = []
        # Which of them are embedded, for the drag preview (see
        # _extras_attached): ``(ids, flags)``, None until asked.
        self._extra_attached = None
        # Whether the base face is embedded in a solid (its boundary edges are
        # shared), so an inner face pushed in is a recess (window/door pocket).
        self._attached: bool = False
        # A prism cap is every edge backing onto a perpendicular wall — the push
        # is a clean translation of the cap (walls following through shared
        # vertices) rather than a strip-by-strip extrude.
        self._prism_cap: bool = False
        self._drag_pre_oriented: bool = False
        self._anchor: QVector3D | None = None  # fixed centroid for measuring extrusion
        # Where the face was clicked, on its plane: the drag measures from
        # here (see _grab_point).
        self._grab: QVector3D | None = None
        self._normal: QVector3D | None = None
        self._cap_positions: list[QVector3D] = []  # original cap vertices
        # The clean model under a STAGED preview (see _show_staged_preview):
        # captured before the drag's first stage and kept until the drag ends
        # — restored whenever a staged model goes back to clean (a restage,
        # the overlay, Esc, a tool switch, a pipeline commit), and the undo
        # state of a commit that keeps the stage. The selection rides along:
        # the stage deletes the base face, which drops it from the selection.
        self._preview_snapshot: dict | None = None
        self._preview_selection: set = set()
        # How much of ``extrusion`` the prism preview has already applied to
        # the model, so a frame moves only the delta and the revert knows the
        # total to undo, and the very Vertex OBJECTS it moves.
        self._prism_applied: float = 0.0
        self._prism_verts: list = []
        # ---- Staged preview -------------------------------------------------
        # The distance the staged result was built at (None = the model is
        # NOT staged: the one indicator _revert_preview restores on), where
        # its cap currently sits, the new cap-plane Vertex OBJECTS a frame
        # slides (with their staged positions and slide rates — see
        # _slide_rate), and the open interval of
        # distances the slide stays exact in. Kept apart from the prism fields:
        # the per-frame _revert_prism_preview would otherwise undo them.
        self._stage_d: float | None = None
        self._stage_applied: float = 0.0
        self._stage_verts: list = []
        self._stage_pos: list = []
        self._stage_lo: float = 0.0
        self._stage_hi: float = 0.0
        # The faces/edges the stage created: the distance inference skips
        # them, or the drag would lock onto its own moving cap.
        self._stage_new: set = set()
        # Stages left behind when the cursor leaves their interval, at most
        # one per side of the base plane ({sign: record}, see _park_stage), so
        # dragging back and forth restores one instead of re-running the
        # pipeline; and the record the current stage came from (None = not
        # parked yet).
        self._stage_cache: dict = {}
        self._stage_rec: dict | None = None
        # ``(sign, abs(d))`` of the last refused or failed stage: that
        # direction shows the overlay and retries only once the distance has
        # doubled, so a refusal never re-runs the pipeline per frame, and a
        # tiny first frame refused by float noise does not cost the whole
        # direction its live result.
        self._stage_refusal: tuple | None = None
        # A stage slower than _SLOW_STAGE_S: no more stages this drag.
        self._stage_slow: bool = False
        # The base face is hidden for the whole drag (see _holding_base).
        self._hold_base: bool = False
        # Levels (along the normal) of the parallel faces over/under the base,
        # collected at drag start: crossing one changes the topology.
        self._plane_levels: list = []
        # ``(id(mesh), mesh._mut_serial)`` after the tool's own last edit while
        # a snapshot is held: anything else touching the mesh mid-drag (File >
        # New, a redo that bypassed on_redo) makes the snapshots stale, and
        # restoring one would resurrect the model it replaced.
        self._stage_serial: tuple | None = None
        # The model point the distance inference is currently locked onto (a
        # corner or a face hit), drawn as a green marker by the viewport overlay.
        self._inference_point: QVector3D | None = None
        self._inference_kind: str | None = None
        # Set when the last _mutate refused the push to keep the solid valid
        # (the BIM-grade guard); _commit surfaces it in the status bar.
        self._refused: bool = False
        self._topped_out: bool = False
        self._already_there: bool = False     # a copy landed on what exists (#955)
        # One "too small to commit" hint per drag: a click that does nothing
        # with no word reads as a broken tool, but repeating it on every tiny
        # click is its own annoyance. Cleared in _reset, so each drag gets one.
        self._tiny_hint_shown: bool = False
        # ---- Press-drag-release --------------------------------------------
        # Where the press landed and where the cursor is now (screen px):
        # the release compares the two to tell a stroke from a jittery click.
        # Drags armed without a real press — the hot-retype replay, the test
        # harness — leave both None, and on_release copes by doing nothing.
        self._press_screen: tuple | None = None
        self._last_screen: tuple | None = None
        # ---- Drag preview -----------------------------------------------
        # A free face and a Ctrl-copy show the naive sweep as an overlay — cap
        # plus wall quads, nothing touched in the mesh. An attached face is
        # STAGED instead (_show_staged_preview): the real pipeline runs once
        # and frames only slide its cap. Running the pipeline per mouse-move
        # cost ~0.3 s a frame on an imported barbecue.
        self._light_faces: list = []
        # The sweep's rings, ``[(base_ring, moved_ring), …]`` (outer first,
        # then holes) — the wireframe is drawn straight off them.
        self._light_rings: list = []
        # ---- Hot retype ------------------------------------------------------
        # The just-committed push, adjustable by typing (on_value): typing a
        # distance undoes that one command and re-commits the push at the
        # typed TOTAL distance — positive keeps the committed direction,
        # negative reverses it — leaving ONE undo step however many retypes.
        # Holds the drag state _commit consumed (the mesh restore is
        # identity-preserving, so the Face object comes back valid), the
        # command that must sit on the undo stack's top, and the committed
        # direction's sign. Armed only where a push actually landed; a
        # click, Esc, a tool change or the user's own undo closes it — the
        # same window contract Rotate already has (tools/rotate.py).
        self._last: dict | None = None

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._reset()
        self._keep_mode = False      # the modifier arms ONE operation
        self._ctrl_used = False
        # The preselection workflow: activated with EXACTLY one
        # Face of the loose mesh selected, the tool arms on it — the first
        # click anywhere starts the drag there, not on whatever sits under
        # the cursor. Anything else (nothing, several items, an edge, a
        # group) leaves the tool idle, as before.
        sel = viewport.scene.selection
        if len(sel) > 1:
            # Several faces: no single arm (which one would the cursor
            # measure along?), but a drag started on any of them takes them
            # all along — see _take_extras.
            faces = self._selected_faces(viewport.scene)
            if len(faces) > 1:
                viewport.flash_status(tr(
                    "{n} faces selected — push or pull one of them to move "
                    "them all", n=len(faces)), 5000)
            return
        if len(sel) != 1:
            return
        item = next(iter(sel))
        # MeshFace, not the geometry.Face imported at top: the mesh's Face
        # and the legacy one are different classes, and the loose mesh only
        # ever holds the former.
        if not isinstance(item, MeshFace) or item not in viewport.scene.mesh.faces:
            return
        self.hovered_face = item
        self._hover_group = None
        self._selected_arm = True
        viewport.set_hover(item)

    def on_deactivate(self, viewport) -> None:
        self._revert_preview(viewport)
        viewport.set_hover(None)
        viewport.set_suppressed_faces(set())
        self._reset()

    # ---- Spatial input ------------------------------------------------------
    def drag_plane(self, viewport):
        """Mid-drag, the plane through the anchor that CONTAINS the push
        axis and faces the camera — the cursor ray always hits it, so the
        viewport keeps delivering hovers and clicks wherever the cursor
        goes. The ground it used otherwise stops answering above the
        horizon (or when the ray merely grazes it), and then the box froze
        mid-pull and the click on its top was lost: «hago clic aquí para que
        quede fijado… no me deja, tengo que venirme al lateral» (Rafael,
        2026-09-16, camera at ground level). The distance itself is still
        read off the pixel (``_project_to_lock_line``); the plane only has
        to exist. Looking straight along the axis, where no plane contains
        it face-on, the base plane answers as before."""
        if not self.dragging or self._anchor is None or self._normal is None:
            return None
        cam = getattr(viewport, "camera", None)
        if cam is None:
            return None
        forward = cam.target - cam.eye()
        n = self._normal
        side = forward - n * QVector3D.dotProduct(forward, n)
        if side.length() < 1e-6:
            return None
        return QVector3D(self._anchor), side.normalized()

    def on_hover(self, ctx: ToolContext) -> None:
        viewport = ctx.viewport
        if not self.dragging:
            self._inference_point = None
            self._inference_kind = None
            # The armed preselection outranks the cursor: an idle frame
            # elsewhere must not steal it. A face gone from the mesh (undo
            # took it) disarms and falls through to a normal pick.
            if self._selected_arm and self.hovered_face is not None:
                if self.hovered_face in viewport.scene.mesh.faces:
                    viewport.set_hover(self.hovered_face)
                    return
                self._selected_arm = False
            # A closed group's face is only ever refused: a big lazy mesh is
            # not built to learn that (#1092). A face that can be pushed is
            # the real one.
            from views.array_bake import LightFace, reading_only
            with reading_only():
                self.hovered_face, self._hover_group = _pick_pushable(
                    viewport, ctx.screen.x(), ctx.screen.y())
            if self._hover_group is None and isinstance(self.hovered_face,
                                                        LightFace):
                self.hovered_face = self.hovered_face.real()
            # Shade the face that would be pushed, so the target
            # is unmistakable before clicking. A face inside a group that is not
            # open gets NO shading: it is not going to be pushed, and promising
            # it with a highlight is how the wrong thing gets modified.
            viewport.set_hover(None if self._hover_group is not None
                               else self.hovered_face)
            return

        # Tracked before any guard: the release's "was this a stroke" test
        # must know where the cursor is even when the anchor state is not
        # ready to measure an extrusion yet.
        self._last_screen = (ctx.screen.x(), ctx.screen.y())
        if self.base_face is None or self._anchor is None:
            return
        if self._drop_stale_stage(viewport):
            return
        # Ctrl can be pressed/released mid-drag; the live preview follows.
        self._sync_keep_base(ctx.modifiers)
        # Only the prism translation is undone per frame — arithmetic, so
        # inference never sees the forming solid's moving points. A staged
        # result stays put (restoring it every frame is the snapshot cost the
        # stage exists to avoid); the inference skips its geometry instead.
        self._revert_prism_preview(viewport)
        self._note_prism_rest(viewport)
        inferred = self._infer_reference_distance(ctx)
        if inferred is not None:
            self.extrusion = inferred
        else:
            grab = self._grab if self._grab is not None else self._anchor
            projected = viewport._project_to_lock_line(
                grab, self._normal, ctx.screen.x(), ctx.screen.y()
            )
            self.extrusion = QVector3D.dotProduct(
                projected - grab, self._normal)
        self._clamp_extrusion(viewport)
        self._show_drag_preview(viewport)

    def _show_drag_preview(self, viewport) -> None:
        """Which live preview a drag frame shows. A clean prism extend/shrink
        is previewed by MOVING the cap, so the model itself shows the result
        and nothing of the old shape is left standing. Any other attached
        face is STAGED: the real commit applied once, then stretched — walls
        merging and old edges going live, as the commit will leave them. A
        free face (nothing to merge with) and a Ctrl-copy show the sweep as
        an overlay — see _build_light_faces. Several faces at once: see
        _show_many_preview."""
        if self._extra_faces:
            self._show_many_preview(viewport)
        elif self._prism_cap and not self._keep_base:
            self._show_prism_preview(viewport)
        elif self._attached and not self._keep_base:
            self._show_staged_preview(viewport)
        else:
            self._show_light_preview(viewport)

    def on_click(self, ctx: ToolContext) -> None:
        viewport = ctx.viewport
        self._last = None            # a click ends the retype window
        # A CLICK latches Ctrl as the gesture's own (see _sync_keep_base): the
        # first click begins the gesture, the second commits it — and a mouse
        # MOVE must never latch it, or the tap dies whenever the hand moves.
        self._sync_keep_base(ctx.modifiers, latch_ctrl=True)
        if not self.dragging:
            face = self.hovered_face
            if face is None:
                return
            if self._hover_group is not None:
                self._refuse_closed_group(viewport)
                return
            self.base_face = face
            self._take_extras(face, viewport.scene)
            self.extrusion = 0.0
            self.dragging = True
            self._group = self._hover_group
            # The press pixel: a release far enough from it commits
            # (on_release); one on the spot is the click-click rhythm's own
            # second beat, not a stroke.
            self._press_screen = (ctx.screen.x(), ctx.screen.y())
            self._last_screen = self._press_screen
            self._selected_arm = False  # a drag exists; the arm is spent
            target = self._target_scene(viewport.scene)
            # Establish the outward invariant ONCE per drag, before anchor and
            # normal are captured. The preview restores its own snapshot (taken
            # after this), so every frame sees an already-oriented mesh and
            # _mutate_inner skips the per-frame parity pass — the drag on the
            # eye model lagged at ~4 fps re-orienting the same mesh each frame.
            # Scoped to the pushed solid: a group of welded bricks holds many,
            # and the others are not this push's business.
            orient_outward(target.mesh, only=(face,))
            self._drag_pre_oriented = True
            self._anchor = face.centroid()
            self._normal = self._outward_normal(face, target.mesh)
            self._grab = self._grab_point(viewport, ctx)
            self._attached, self._prism_cap = self._classify_base(target)
            self._cap_positions = self._cap_loop_positions(face)
            self._prism_verts = self._cap_vertices(target)
            self._compute_inward_limit(target)
            self._compute_plane_levels(target)
            self._preview_snapshot = None
            self._overlay_if_big(viewport, target.mesh)
            self._warm_inference(viewport)
            # The live preview takes over from the hover shade now.
            viewport.set_hover(None)
            viewport.update()
            return

        # Already dragging — second click commits.
        if abs(self.extrusion) < _MIN_EXTRUDE:
            # No-op extrusion; just stay in drag mode so the user can keep
            # going — but say so once: a click that does nothing with no
            # word reads as a broken tool.
            if not self._tiny_hint_shown:
                viewport.flash_status(tr(
                    "Too small a push — drag further or type a distance"), 4000)
                self._tiny_hint_shown = True
            return
        self._commit(viewport)

    def _holding_base(self) -> bool:
        """Whether this drag keeps its base face hidden throughout — a big
        mesh on the overlay (see _overlay_if_big), single face, no Ctrl.
        Toward the eye the sweep covers the base anyway, so the frame is
        the same; at a distance too small to sweep, the overlay draws the
        base in its place."""
        return (self._hold_base and self.base_face is not None
                and not self._keep_base and not self._extra_faces)

    def _warm_inference(self, viewport) -> None:
        """Read the scene's positions for the distance inference right after
        the click, before the hand moves: the first move of the first push
        read the ~900 meshes of the Plaza (~0.1 s, 19-11). Later drags find
        most of them kept (``_infer_memo``)."""
        from PySide6.QtCore import QTimer
        face = self.base_face

        def warm(face=face):
            if not (self.dragging and self.base_face is face):
                return
            if getattr(self, "_infer_cache", None) is None:
                try:
                    self._infer_cache = self._infer_entries(viewport)
                except Exception:  # noqa: BLE001 — the first move reads them
                    self._infer_cache = None
            # The edge pick's screen grid too, on the overlay: the model and
            # the camera stay as they are for the drag.
            grid = getattr(viewport, "warm_edge_grid", None)
            if grid is not None and self._stage_slow:
                try:
                    grid()
                except Exception:  # noqa: BLE001 — the second move builds it
                    pass
        QTimer.singleShot(0, warm)

    def _overlay_if_big(self, viewport, mesh) -> None:
        """A drag on a big mesh (see _BIG_STAGE_FACES), or on one whose last
        stage was slow, shows the overlay from the first frame. The open
        group's bake without the pushed face — what the overlay draws in
        place of it when the push goes away from the eye — is made right
        after the click, before the hand moves."""
        if not (self._attached and not self._prism_cap):
            return
        try:
            slow = mesh in PushPullTool._slow_meshes
        except TypeError:
            slow = False
        if not slow and len(mesh.faces) < self._BIG_STAGE_FACES:
            return
        self._stage_slow = True
        # The base stays hidden the whole drag (see _holding_base): the faces
        # buffer of every group is laid out once, right after the click, and
        # crossing the base plane no longer lays it out twice (~75 ms each,
        # 19-11).
        self._hold_base = True
        face = self.base_face
        warm = getattr(viewport, "_chunk_without", None)
        group = getattr(viewport.scene, "edit_group", None)
        if warm is None or group is None or face is None or self._extra_faces:
            return

        def bake(face=face, group=group):
            # Still this drag, on this face, with the group open.
            if (self.dragging and self.base_face is face
                    and getattr(viewport.scene, "edit_group", None) is group):
                try:
                    warm(group, {face})
                except Exception:  # noqa: BLE001 — the first frame bakes it then
                    pass
                if self._hold_base and not self._keep_base:
                    viewport.set_suppressed_faces({face})
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, bake)

    def _grab_point(self, viewport, ctx: ToolContext) -> QVector3D | None:
        """The clicked spot on the face's plane, or ``None`` (the centroid
        then stands in).

        The drag is measured along the line through this point: the cursor
        stays on it. Through the centroid instead, a click near a corner of
        a 12 m slab read -3.39 m for a 0.3 m pull, and a ring's centroid lies
        in its hole -- 1 m of cursor gave 0.13 m walls (tutorial hunt 2,
        A13/B5)."""
        hit = getattr(viewport, "_ray_hit_plane", None)
        if hit is None or self._anchor is None or self._normal is None:
            return None
        return hit((ctx.screen.x(), ctx.screen.y()),
                   (self._anchor, self._normal))

    def on_double_click(self, ctx: ToolContext) -> None:
        """Repeat the last committed distance on the face under the cursor,
        as push/pull users expect. Works both as a fresh double-click (the
        first press
        already locked the face) and right after a commit (the next quick
        click arrives as a double-click)."""
        viewport = ctx.viewport
        last = PushPullTool.last_distance
        if last is None:
            self.on_click(ctx)
            return
        self._sync_keep_base(ctx.modifiers, latch_ctrl=True)
        if not self.dragging:
            face, grp = _pick_pushable(viewport, ctx.screen.x(),
                                       ctx.screen.y())
            if face is None:
                return
            if grp is not None:
                self._refuse_closed_group(viewport)
                return
            self.base_face = face
            self._take_extras(face, viewport.scene)
            self.dragging = True
            self._group = grp
            target = self._target_scene(viewport.scene)
            orient_outward(target.mesh, only=(face,))
            self._drag_pre_oriented = True
            self._anchor = face.centroid()
            self._normal = self._outward_normal(face, target.mesh)
            self._grab = self._grab_point(viewport, ctx)
            self._attached, self._prism_cap = self._classify_base(target)
            self._cap_positions = self._cap_loop_positions(face)
            self._prism_verts = self._cap_vertices(target)
            self._compute_inward_limit(target)
            self._compute_plane_levels(target)
            self._preview_snapshot = None
            self._overlay_if_big(viewport, target.mesh)
            self._warm_inference(viewport)
            self._selected_arm = False  # never armed once a drag exists
        elif abs(self.extrusion) > _MIN_EXTRUDE:
            # Mid-drag with a real distance: treat as the commit click.
            self._commit(viewport)
            return
        self.extrusion = last
        self._clamp_extrusion(viewport)
        self._commit(viewport)

    def on_release(self, viewport) -> None:
        """Left button up mid-drag: a press-drag-release stroke commits the
        push at the distance the drag built — the way every drag tool ends.

        The contract mirrors Follow Me (tools/followme.py): only a release
        that moved ``_DRAG_PX`` from the press is a stroke. A stationary or
        jittery release is the starting click's own and leaves the drag
        open, so the click-click rhythm still works; a release trailing a
        commit, an Esc or a tool change finds ``dragging`` False and does
        nothing."""
        if not self.dragging:
            return
        a, b = self._press_screen, self._last_screen
        if a is None or b is None:
            return          # drag armed without a real press (retype replay)
        if math.hypot(b[0] - a[0], b[1] - a[1]) < _DRAG_PX:
            return          # jitter, not a stroke: never a commit
        # Ctrl re-read LIVE: the copy decision is the user's at the release,
        # not whatever the press carried. The release is a commit, so it
        # latches like the commit click does — and a tapped keep mode
        # (#322) still holds when no key is down.
        self._sync_keep_base(QApplication.queryKeyboardModifiers(),
                             latch_ctrl=True)
        if abs(self.extrusion) < _MIN_EXTRUDE:
            if not self._tiny_hint_shown:
                viewport.flash_status(tr(
                    "Too small a push — drag further or type a distance"), 4000)
                self._tiny_hint_shown = True
            return
        # The VCB buffer is NOT cleared here, deliberately: typing mid-drag
        # + release + Enter lands as the hot retype (only _dispatch_tool_click
        # clears it).
        self._commit(viewport)

    def on_value(self, viewport, value) -> bool:
        # Push/Pull only takes a single extrusion length; 3D deltas don't apply.
        if isinstance(value, tuple):
            return False
        if self.dragging and self.base_face is not None:
            if value == 0.0:
                return False
            # A positive value goes the way the user is dragging (default
            # +normal); a negative one reverses it.
            sign = -1.0 if self.extrusion < 0.0 else 1.0
            self.extrusion = sign * value
            self._clamp_extrusion(viewport)
            self._commit(viewport)
            return True
        # Idle: the hot retype — adjust the last push by typing. The typed
        # distance is the TOTAL from the base: positive keeps the committed
        # direction, negative reverses it ("sign" * value). Only the command
        # this tool just committed may be replaced; anything else on top
        # means the user's history moved on and the window is gone.
        last = self._last
        if last is None or value == 0.0:
            return False
        stack = getattr(viewport.history, "undo_stack", None)
        if not stack or stack[-1] is not last["cmd"]:
            self._last = None
            return False
        viewport.history.undo()
        # Replay the push as a drag at the typed distance: restore the state
        # _commit cleared, neutralize the preview bookkeeping, then commit.
        # _anchor/_attached/_prism_verts stay cleared — the commit path
        # never reads them.
        self.base_face = last["face"]
        self._group = last["group"]
        self._keep_base = last["keep_base"]
        self._prism_cap = last["prism_cap"]
        self._normal = last["normal"]
        self._cap_positions = last["cap_positions"]
        self._drag_pre_oriented = last["pre_oriented"]
        self._limit_in = last["limit_in"]
        self._extra_faces = last["extras"]
        self._extra_normals = last["extra_normals"]
        self.dragging = True
        self.extrusion = 0.0
        self._preview_snapshot = None
        self._prism_applied = 0.0
        self._prism_verts = []
        self._light_faces = []
        self._light_rings = []
        self._infer_cache = None
        self._refused = False
        self._topped_out = False
        self.extrusion = last["sign"] * value
        self._clamp_extrusion(viewport)
        # Re-arms the window where the replay landed (success or top-out);
        # a refusal or a too-tiny value leaves it closed.
        self._commit(viewport)
        return True

    def on_cancel(self, viewport) -> None:
        self._light_faces = []
        self._light_rings = []
        self._revert_preview(viewport)
        viewport.set_hover(None)
        viewport.set_suppressed_faces(set())
        self._reset()
        self._spend_keep_mode(viewport)
        viewport.update()

    def on_undo(self, viewport) -> bool:
        """Ctrl+Z mid-drag abandons the push, like Esc. Undoing history
        underneath a staged preview and then restoring its snapshot would
        resurrect the undone geometry. Idle, the ordinary undo runs."""
        if not self.dragging:
            return False
        self.on_cancel(viewport)
        return True

    def on_redo(self, viewport) -> bool:
        """Redo mid-drag abandons the push first, then lets the redo run (False)
        — on the clean model. Run under a staged preview, it would land on the
        staged result and leave that in the model with no undo entry."""
        if self.dragging:
            self.on_cancel(viewport)
        return False

    # ---- Visual preview -----------------------------------------------------
    # A free face and a Ctrl-copy show the naive sweep as overlay faces
    # (``preview_faces``) plus its own wireframe (``rubber_band_lines``); the
    # commit replaces both with the real stitched geometry. A prism or staged
    # preview shows the model itself and leaves both empty.
    def rubber_band_lines(self):
        """The sweep's edges: the base ring, the moved ring, and one riser per
        corner — for the outer loop and every hole.

        The overlay draws its faces FILLED and nothing else, so without this
        the forming solid slid under the cursor as a flat silhouette with no
        edges, and only snapped into a real box once the drag ended (Marco,
        2026-08-27). The mesh-mutating preview it replaced got its edges for
        free, from the mesh; the overlay has to say them out loud.

        A riser that the commit is going to SOFTEN is left out: pushing a
        circle drew every facet seam of the cylinder's side, so the shape
        arrived streaked with lines and only cleaned up on release (Marco,
        2026-08-27). The same dihedral rule ``_soften_curve_facets`` applies
        afterwards decides it here — read off the sweep's own wall normals,
        no mesh needed — so a circle previews as a smooth cylinder while a
        hexagon keeps the edges it will really have. A circle's own segments
        stay visible either way: the Circle tool does not soften them, only
        the sweep's verticals are.

        The BASE ring is not drawn at all. Those edges belong to the base
        face and are already in the mesh, so the model draws them itself —
        saying them again put a seam across the block the drag was forming,
        because the preview's polygon offset let the repeat win the depth
        test against its own faces (Marco, 2026-08-27).

        They cost a handful of points: the rings are the base face's own
        loops, already built for the sweep. Drawn in ``wireframe_color`` and
        depth-tested (class attributes above), so the box hides its own back
        edges and reads like real geometry rather than a loose rubber band."""
        if self._light_rings is None:          # still only the sweep
            len(self._light_faces)              # (made with the faces)
        return sweep_segments(self._light_rings or [], self._preview_curve_cos())

    def _preview_curve_cos(self) -> float:
        """The softening threshold the preview applies: the commit's, except
        for a polygon's base, whose prism keeps hard sides (#1547) — then
        no riser is soft (no dihedral is above a cosine of 1)."""
        face = self.base_face
        if face is None:
            return self._CURVE_FACET_COS
        cached = getattr(self, "_poly_cos_cache", None)
        if cached is not None and cached[0] is face:
            return cached[1]
        poly = False
        for loop in (face.loop, *face.hole_loops):
            n = len(loop)
            for i in range(n):
                a, b = loop[i], loop[(i + 1) % n]
                e = next((k for k in a.edges if k.other(a) is b), None)
                if e is not None and getattr(e, "polygon", False):
                    poly = True
                    break
            if poly:
                break
        cos = 1.0 if poly else self._CURVE_FACET_COS
        self._poly_cos_cache = (face, cos)
        return cos

    def preview_faces(self):
        return self._light_faces

    def preview_sweeps(self):
        """``(faces, sweeps)`` when :meth:`preview_faces` is the sweep
        ``_build_light_faces`` made — ``sweeps`` the ``(rings, off,
        cap_attrs, wall_attrs)`` of each swept face, what the viewport's
        engine bakes them from without walking them — else ``None``."""
        spec = getattr(self, "_light_spec", None)
        if spec is not None and spec[0] is self._light_faces:
            return spec
        return None

    def preview_sweep_arrays(self):
        """``(faces, (pos, ring_sizes, ring_counts, offs, cap_attrs,
        wall_attrs, curve_cos))`` — :meth:`preview_sweeps` as the arrays
        the engine bakes the overlay and draws its wireframe from (``pos``
        (N,3) and ``offs`` (S,3) float32, rings outer first, face by face),
        read once per frame — else ``None``."""
        spec = self.preview_sweeps()
        if spec is None:
            return None
        faces = spec[0]
        arrays = getattr(faces, "arrays", None)
        if arrays is None:
            arrays = _sweep_arrays(spec[1], self._preview_curve_cos())
            if isinstance(faces, _SweepFaces):
                faces.arrays = arrays
        return faces, arrays

    # ---- Drag preview ------------------------------------------------------

    def _build_light_faces(self, lazy: bool = False):
        """The naive sweep of the base face as plain preview polygons: the
        moved cap (holes carried) and one quad per boundary and hole edge.

        This is the *shape* the push makes, without any of the work that makes
        it a valid solid — no stitch, no per-plane rebuild, no guard. Those
        decide how the new geometry MERGES with what is already there, which
        is exactly what you cannot see while the shape is still moving.

        ``lazy``: a :class:`_SweepFaces` instead of the list — the faces
        are made only if something reads them; the viewport's engine bakes
        the overlay and its wireframe from the sweep itself (Bloque 6c: the
        ~400 faces of a holed slab were made each frame to be read by
        nobody)."""
        d = self.extrusion
        self._light_rings = []
        self._light_sweeps = []
        self._light_spec = None
        if (self.base_face is None or self._normal is None
                or abs(d) < _MIN_EXTRUDE):
            if self.base_face is not None and self._holding_base():
                # The hidden base, drawn where it is (see _hold_base).
                f = self.base_face
                return [Face(list(f.vertices), [list(h) for h in f.holes],
                             attrs=dict(f.attrs) if f.attrs else None)]
            return []
        if lazy:
            self._light_sweeps = [_sweep_spec(self.base_face,
                                              self._normal * d)]
            self._light_sweeps += [
                _sweep_spec(face, n * d)
                for face, n in zip(self._extra_faces, self._extra_normals)]
            self._light_rings = None            # made with the faces
            out = _SweepFaces(self, self._light_sweeps)
            self._light_spec = (out, self._light_sweeps)
            return out
        out = self._sweep_faces(self.base_face, self._normal * d)
        for face, n in zip(self._extra_faces, self._extra_normals):
            out += self._sweep_faces(face, n * d)
        self._light_spec = (out, self._light_sweeps)
        return out

    def _sweep_faces(self, face, off: QVector3D) -> list:
        """One face's naive sweep by ``off``; its rings join
        ``_light_rings``, which the wireframe reads back."""
        spec = _sweep_spec(face, off)
        sweeps = getattr(self, "_light_sweeps", None)
        if sweeps is not None:
            sweeps.append(spec)
        if self._light_rings is None:
            self._light_rings = []
        return _swept_faces(spec, self._light_rings)

    def _show_light_preview(self, viewport) -> None:
        """Drop any applied preview and show the sweep as an overlay instead.
        The mesh is left untouched, so the scene version does not move and the
        consolidated buffers are not touched either — the frame costs one small
        preview upload. A held stage is parked first (a no-op once parked):
        a Ctrl tap mid-drag must find it again, not pay for a new one."""
        self._park_stage(viewport)
        self._revert_preview(viewport)
        self._light_faces = self._build_light_faces(lazy=True)
        # Hiding the base face is what lets a drag AWAY FROM THE EYE read as
        # a recess opening instead of a cap buried behind the base. Toward
        # the eye, the sweep covers the base anyway and the frame is
        # identical either way — worth distinguishing, because suppression
        # is the one expensive thing left in a drag frame: a group with a
        # hidden face cannot use its cached chunk, so all of its faces are
        # bucketed in Python (measured at 317 ms cold on the 3054-face
        # barbecue, 13 ms once the triangulation memo is warm). A Ctrl-stack
        # keeps its base, so it never hides it.
        #
        # "Away from the eye" is the CAMERA's question, not the normal's.
        # It used to be ``extrusion < 0`` — into the material along the
        # outward normal — which is the same thing only while the normal
        # points at the viewer. Looking at a face's BACK (an inverted face,
        # or a wall seen from inside the room), a push away from the eye is
        # positive, the base stayed, and the pocket formed invisibly behind
        # it while the commit worked («no se ve cuando hago push para
        # adentro cuando tengo la cara invertida», Marco, 2026-09-18).
        hidden = set()
        if self._holding_base():
            hidden.add(self.base_face)
        elif self._light_faces and not self._keep_base:
            if (self.base_face is not None and self._attached
                    and self._sweeps_away_from_eye(viewport)):
                hidden.add(self.base_face)
            # Every other face of a multi-face push recesses the same way:
            # each one left standing covered its own pocket with a false
            # face for the whole drag (#1478) — the single face's
            # suppression, face by face.
            for face, n, att in zip(self._extra_faces, self._extra_normals,
                                    self._extras_attached(viewport)):
                if att and self._sweeps_away_from_eye(
                        viewport, face.centroid(), n):
                    hidden.add(face)
        viewport.set_suppressed_faces(hidden)
        viewport.update()

    def _extras_touch(self) -> bool:
        """Whether any pushed face shares an EDGE with another pushed face:
        their sweeps then merge on commit, and the naive overlay shows them
        apart (#1638). Two faces of separate solids, or opposite ends of
        one box, never touch — their overlay stays right, and stays cheap."""
        faces = [self.base_face, *self._extra_faces]
        seen: dict = {}
        for i, f in enumerate(faces):
            if f is None:
                continue
            for loop in [f.vertices, *f.holes]:
                for a, b in zip(loop, loop[1:] + loop[:1]):
                    key = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
                    if key in seen and seen[key] != i:
                        return True
                    seen.setdefault(key, i)
        return False

    def _extras_touch(self) -> bool:
        """Whether any pushed face shares an EDGE with another pushed face:
        their sweeps then merge on commit, and the naive overlay shows them
        apart (#1638). Two faces of separate solids, or opposite ends of
        one box, never touch — their overlay stays right, and stays cheap."""
        faces = [self.base_face, *self._extra_faces]
        seen: dict = {}
        for i, f in enumerate(faces):
            if f is None:
                continue
            for loop in [f.vertices, *f.holes]:
                for a, b in zip(loop, loop[1:] + loop[:1]):
                    key = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
                    if key in seen and seen[key] != i:
                        return True
                    seen.setdefault(key, i)
        return False

    def _extras_attached(self, viewport) -> list:
        """Whether each of ``_extra_faces`` is embedded (every edge shared,
        as ``_classify_base`` asks of the base face): only such a face opens
        a recess its own face would cover. Worked out once per drag."""
        extras = self._extra_faces
        memo = getattr(self, "_extra_attached", None)
        if memo is not None and memo[0] == [id(f) for f in extras]:
            return memo[1]
        faces = self._target_scene(viewport.scene).faces
        out = []
        for face in extras:
            kinds = {}
            out.append(all(
                classify_push_edge(face, loop[i], loop[(i + 1) % len(loop)],
                                   faces, kinds)[0] != "free"
                for loop in [face.vertices] + face.holes
                for i in range(len(loop))))
        self._extra_attached = ([id(f) for f in extras], out)
        return out

    def _sweeps_away_from_eye(self, viewport, anchor=None,
                              normal=None) -> bool:
        """Does the sweep move the cap away from the camera — behind the
        base face, where the base would hide it? Without a camera to ask
        (tests, the bridge) the normal's sign answers as it always did.
        ``anchor`` and ``normal``: another face's of a multi-face push
        (the base face's by default)."""
        anchor = self._anchor if anchor is None else anchor
        normal = self._normal if normal is None else normal
        cam = getattr(viewport, "camera", None)
        eye_fn = getattr(cam, "eye", None)
        if eye_fn is None or anchor is None or normal is None:
            return self.extrusion < 0.0
        off = normal * self.extrusion
        return QVector3D.dotProduct(off, anchor - eye_fn()) > 0.0

    def _refuse_closed_group(self, viewport) -> None:
        """A face inside a group that has not been opened is not pushable.

        The tool used to push it anyway — an instance even opened a short
        editing session behind your back and shared the result to every copy
        (2026-06-10). In a real drawing that reads as
        the model changing where you did not point: a group is a box, and you
        open a box before reaching inside (Marco, 2026-09-10) — the usual
        convention: double-click the group or component to edit it first.

        Refusing has to SPEAK: a tool that does nothing without a word is the
        one that reads as broken.
        """
        viewport.flash_status(tr(
            "That face belongs to a group — double-click to open it first, "
            "then push inside"), 4000)

    def _target_scene(self, scene):
        """The scene the machinery edits: the real one, or a facade over the
        target group's isolated mesh."""
        return scene if self._group is None else _GroupScene(scene, self._group)

    def _target_mesh(self, scene):
        return self._group.mesh if self._group is not None else scene.mesh

    def _show_prism_preview(self, viewport) -> None:
        """Preview a prism extend/shrink by translating the cap in the MODEL,
        the classic way — the walls follow it and the old shape simply
        is not there any more.

        The overlay cannot do that. It can only ADD faces on top, so pushing
        the end of a block left the original cap's edges cutting across the
        block being formed, and pushing in left the whole original block
        standing around the pocket (Marco, 2026-08-27, with a reference
        modeller beside it for comparison).

        Reversible by ARITHMETIC, not by a snapshot: the frame moves the cap
        by the delta since the last one, and the revert moves it back by the
        total. Snapshots are what made the mesh-mutating preview too slow to
        keep — measured on this machine, capture+restore is 11 ms a frame at
        3k faces and 151 ms at 40k, where translating a cap is a handful of
        points. ``_prism_cap`` is exactly the case where a translation IS the
        operation, so the two always agree.
        """
        self._light_faces = []
        self._light_rings = []
        viewport.set_suppressed_faces(set())
        delta = self.extrusion - self._prism_applied
        if abs(delta) > 1e-12:
            self._move_cap(viewport, delta, self.extrusion)
        viewport.update()

    def _cap_vertices(self, scene) -> list:
        """The Vertex OBJECTS the cap loop stands on, resolved once."""
        keys = {_key(p) for p in self._cap_positions}
        mesh = self._group.mesh if self._group is not None else scene.mesh
        return [v for v in mesh.vertices if _key(v.position) in keys]

    def _move_cap(self, viewport, delta: float, applied: float) -> None:
        """Slide the cap's own vertices by ``delta`` along the normal.

        By IDENTITY, never by position. Resolving them by position each frame
        is what warped Marco's cube (2026-08-27): pushed back until the cap
        sat flush against the far face, its key matched that face's vertices
        too, and the next frame dragged them along — the corner came out
        chamfered. ``MoveVerticesCommand`` carries the same lesson in its
        docstring; this is the cheap inverse it warns about, and holding the
        objects is what makes it safe.
        """
        mesh = self._target_mesh(viewport.scene)
        start = self._prism_start_positions()
        # Placed AT the start plus the extrusion, not moved by the delta:
        # ``(p + d) - d`` is not ``p`` in single precision, and a cap slid
        # back by arithmetic crept a micrometre off over a drag (21-11). Put
        # back, it holds its very starting bits, and so does the base a
        # release pushes from.
        step = self._normal * applied
        for v, p in zip(self._prism_verts, start):
            mesh.place_vertex(v, p + step if applied else p)
        # Booked as the TARGET, not as a running sum.
        self._prism_applied = applied
        sc = viewport.scene
        if _geometry_version(sc) != getattr(self, "_prism_own_ver", None):
            # Someone else edited the model during the drag: the rest state
            # is no longer the one the pick index was made for.
            self._prism_rest_ver = False
        sc.version += 1
        self._prism_own_ver = _geometry_version(sc)

    def _prism_start_positions(self) -> list:
        """Where the cap's vertices stood when the drag took them: read once
        per vertex list (a new push makes a new list), while the cap still
        stands there."""
        memo = getattr(self, "_prism_start", None)
        if memo is None or memo[0] is not self._prism_verts:
            memo = (self._prism_verts,
                    [QVector3D(v.position) for v in self._prism_verts])
            self._prism_start = memo
            self._prism_rest_ver = None
            self._prism_own_ver = None
        return memo[1]

    def _note_prism_rest(self, viewport) -> None:
        """The cap is back at its very starting bits: tell the viewport the
        model is the one it indexed for the first frame of the drag, so the
        pick index made then answers the distance inference again instead
        of being rebuilt — the cap's move and its revert each bump the
        version, and a rebuild per pointer move was ~30 ms in a group of
        3 400 faces and ~125 ms on a loose mesh (21-11). Only while nothing
        but this drag has touched the model."""
        if not (self._prism_cap and self._prism_verts) or self._prism_applied:
            return
        start = self._prism_start_positions()
        if any(_bits3(v.position) != _bits3(p)
               for v, p in zip(self._prism_verts, start)):
            return
        sc = viewport.scene
        gv = _geometry_version(sc)
        rest = getattr(self, "_prism_rest_ver", None)
        if rest is None:
            # The first frame: the model as the click left it.
            self._prism_rest_ver = self._prism_own_ver = rest = gv
        elif rest is False or gv != getattr(self, "_prism_own_ver", None):
            self._prism_rest_ver = False
            return
        note = getattr(viewport, "note_same_geometry", None)
        if note is not None:
            note(rest)

    def _revert_prism_preview(self, viewport) -> None:
        """Put a translated cap back where it started."""
        if self._prism_applied:
            self._move_cap(viewport, -self._prism_applied, 0.0)

    #: A stage (one pipeline run, snapshot work included) slower than this, in
    #: seconds, ends staging for the drag: leaving every parked interval shows
    #: the overlay, and a release outside them runs the pipeline as before.
    #: One pause per drag on a big model instead of one per reversal.
    _SLOW_STAGE_S = 0.25
    #: A mesh at least this many faces big drags with the overlay from the
    #: first frame: its stage is slower than _SLOW_STAGE_S anyway (~1.2 s on
    #: a 9 674-face group of the Plaza, 19-11) and froze the first move of
    #: every push, after which the drag showed the overlay regardless. The
    #: release runs the pipeline as always. Smaller meshes stage as before,
    #: and one whose last stage proved slow skips it the next time too.
    _BIG_STAGE_FACES = 5000
    #: Meshes whose last stage was slow: their next drags start on the
    #: overlay. Weak, so a mesh that goes does not stay.
    _slow_meshes = weakref.WeakKeyDictionary()
    #: Each built mesh's vertices and their positions as the distance
    #: inference read them, with the mesh's mutation serial and vertex count
    #: then (see _infer_reference_distance). Meshes over _INFER_MEMO_MAX
    #: vertices are read each drag, as before, not held.
    _infer_memo = weakref.WeakKeyDictionary()
    #: The same for a lazy mesh's plan: ``(plan, entry, bounds)``.
    _infer_plans = weakref.WeakKeyDictionary()
    _INFER_MEMO_MAX = 200_000

    def _show_staged_preview(self, viewport) -> None:
        """Preview an attached push by showing the REAL result: the commit's
        own ``_mutate`` applied to the model once ("stage"), then only its new
        cap vertices slid along the normal per frame ("stretch").

        The overlay cannot shorten a wall, merge it with a coplanar riser or
        take an old edge away, so pushing half of a split top previewed a box
        standing on the old shape, and the shape changed on release (#434).
        Running the pipeline every frame did show it, at ~0.3 s a frame.

        The slide is exact while the cap crosses no "event level" (_stage
        works them out): every face holding a moving vertex is the cap or a
        wall containing the push direction, which stays planar as its
        vertices slide — the _swept_by_push argument. Leaving that interval
        parks the stage and restores the one parked on the cursor's side, or
        stages anew (_enter_stage). A refused or failed stage, or any new one
        once staging proved slow, shows the overlay instead."""
        self._light_faces = []
        self._light_rings = []
        d = self.extrusion
        if abs(d) < _MIN_EXTRUDE and self._holding_base():
            self._show_light_preview(viewport)   # the base, drawn in place
            return
        if abs(d) < _MIN_EXTRUDE:
            # Nothing to show, as the overlay. Parked, not dropped: the
            # cursor is on its way to the other side and may come back.
            self._park_stage(viewport)
            self._revert_preview(viewport)
            viewport.set_suppressed_faces(set())
            viewport.update()
            return
        sign = 1.0 if d > 0.0 else -1.0
        if self._stage_refusal is not None and self._stage_refusal[0] != sign:
            self._stage_refusal = None
        if not self._stage_holds(d) and not self._enter_stage(viewport, sign):
            self._show_light_preview(viewport)
            return
        self._slide_stage(viewport, d)
        # The base face is genuinely gone from the staged model.
        viewport.set_suppressed_faces(set())
        viewport.update()

    def _show_many_preview(self, viewport) -> None:
        """Preview a push of several faces. Inward, the overlay adds a pocket
        but cannot take away the piece of wall a face on the rim leaves
        behind (#1571), so the real result is staged — the whole stage each
        frame: the caps move along different normals and cut one another's
        walls, so no slide is exact. A slow or big mesh, a refusal, a Ctrl
        copy and an outward push show the overlay."""
        mesh = self._target_mesh(viewport.scene)
        d = self.extrusion
        # Outward, faces that share an edge merge their sweeps on commit and
        # the overlay shows them apart (#1638): stage those too, on the
        # loose mesh (_mutate_many reads the pushed faces off it).
        outward_merge = (d >= _MIN_EXTRUDE and self._group is None
                         and self._attached and self._extras_touch())
        if (self._keep_base or (d > -_MIN_EXTRUDE and not outward_merge)
                or self._stage_slow
                or len(mesh.faces) >= self._BIG_STAGE_FACES
                or not (self._attached
                        or any(self._extras_attached(viewport)))):
            self._show_light_preview(viewport)
            return
        if self._stage_d is None or abs(d - self._stage_d) > 1e-9:
            if not self._stage(viewport):
                self._show_light_preview(viewport)
                return
        self._light_faces = []
        self._light_rings = []
        viewport.set_suppressed_faces(set())
        viewport.update()

    def _enter_stage(self, viewport, sign: float) -> bool:
        """The cursor is outside the current stage's interval (or nothing is
        staged): park the current stage, then restore the one parked on this
        side if it holds the distance, else stage anew — unless staging
        proved slow, or this direction was refused at a distance not yet
        doubled. False = show the overlay (the model is left as it was; the
        overlay's revert cleans it)."""
        d = self.extrusion
        self._park_stage(viewport)
        rec = self._stage_cache.get(sign)
        if rec is not None and self._interval_holds(d, rec["d"], rec["lo"],
                                                    rec["hi"]):
            self._unpark_stage(viewport, rec)
            return True
        refusal = self._stage_refusal
        if self._stage_slow or (refusal is not None
                                and abs(d) < 2.0 * refusal[1]):
            return False
        if self._stage(viewport):
            return True
        self._stage_refusal = (sign, abs(d))
        return False

    def _slide_stage(self, viewport, d: float) -> None:
        """Slide the stage's moving vertices to distance ``d``. Placed at
        staged position + rate × offset, not moved by deltas: float32 deltas
        drift frame by frame (place_vertex, issue #163)."""
        if not self._stage_verts or abs(d - self._stage_applied) <= 1e-12:
            return
        mesh = self._target_mesh(viewport.scene)
        off = d - self._stage_d
        for v, (p, rate) in zip(self._stage_verts, self._stage_pos):
            mesh.place_vertex(v, p + rate * off)
        self._stage_applied = d
        self._stage_serial = (id(mesh), mesh._mut_serial)
        viewport.scene.version += 1

    @staticmethod
    def _interval_holds(d: float, stage_d, lo: float, hi: float) -> bool:
        """Whether a stage built at ``stage_d`` with interval ``(lo, hi)``
        shows the commit at distance ``d``: its own distance, or strictly
        inside — kept a weld tolerance clear of the levels, where the commit
        welds the cap onto them."""
        if stage_d is None:
            return False
        if abs(d - stage_d) <= 1e-9:
            return True
        return lo + _STITCH_TOL < d < hi - _STITCH_TOL

    def _stage_holds(self, d: float) -> bool:
        return self._interval_holds(d, self._stage_d, self._stage_lo,
                                    self._stage_hi)

    def _stage(self, viewport) -> bool:
        """Apply the commit's mutation at ``extrusion`` to the clean model
        (capturing it on the drag's first stage, restoring it when the model
        is staged) and resolve what a frame may slide. False — with the clean
        model back — when the push is refused, raises, or would not stretch
        cleanly. A stage slower than _SLOW_STAGE_S makes the drag slow."""
        scene = viewport.scene
        mesh = self._target_mesh(scene)
        t0 = time.perf_counter()
        try:
            if self._preview_snapshot is None:
                self._preview_snapshot = mesh.capture_state()
                self._preview_selection = set(scene.selection)
            elif self._stage_d is not None:
                self._restore_clean(viewport)
            if self._extra_faces:
                self._mutate_many(scene)
                ok = not self._refused
                if ok:
                    self._resolve_many_stage(mesh)
            else:
                self._mutate(scene)
                ok = not self._refused and self._resolve_stage(mesh)
        except Exception:
            # The commit is guarded by History.execute's rollback; the stage
            # is not, and a pipeline error must not escape a mouse move.
            ok = False
        # The whole pause the user sat through, snapshot work included.
        took = time.perf_counter() - t0
        if self._extra_faces:          # one stage per frame: a tighter limit
            self._stage_slow = took > self._SLOW_STAGE_S / 3.0
        elif took > self._SLOW_STAGE_S:
            self._stage_slow = True
            try:
                PushPullTool._slow_meshes[mesh] = len(mesh.faces)
            except TypeError:  # a mesh that takes no weak reference
                pass
        self._refused = False          # the commit decides that for itself
        if not ok:
            if self._preview_snapshot is not None:
                self._restore_clean(viewport)
            return False
        self._stage_d = self._stage_applied = self.extrusion
        self._stage_serial = (id(mesh), mesh._mut_serial)
        scene.version += 1
        return True

    def _resolve_stage(self, mesh) -> bool:
        """After a stage: the moving vertices (new, on the cap plane), the
        open interval ``(lo, hi)`` the slide is exact in, and the new
        faces/edges. False when a face holding a moving vertex would bend.

        The interval is bounded by the nearest event levels: the base plane
        (a reversal), the parallel faces over/under the base (a through
        punch, a flush landing, an overhang), the inward limit, and every
        non-moving vertex of a face the cap drags (a wall's bottom, a
        neighbour's top, a ledge). A stage sitting ON a level is exact only
        at its own distance."""
        snap = self._preview_snapshot
        if self._extra_faces:
            # Several faces move along several normals at once: no single
            # slide rate describes the movers, so the stage is exact only
            # at its own distance and the next frame stages anew (#1638).
            # A stage that proved slow still ends staging for the drag.
            self._stage_lo = self._stage_hi = self.extrusion
            self._stage_verts = []
            self._stage_pos = []
            self._stage_new = ((set(mesh.faces) - set(snap["faces"]))
                               | (set(mesh.edges) - set(snap["edges"])))
            return True
        n, anchor, d = self._normal, self._anchor, self.extrusion
        movers = [v for v in mesh.vertices if v not in snap["vpos"]
                  and abs(QVector3D.dotProduct(v.position - anchor, n) - d)
                  < _STITCH_TOL]
        moving = set(movers)
        levels = [0.0, *self._plane_levels]
        if self._limit_in is not None:
            levels.append(-self._limit_in)
        # The faces each mover drags that keep a fixed vertex (the cap and
        # anything else wholly on the cap plane just translate with it).
        anchored: dict = {v: [] for v in movers}
        for f in {f for v in movers for f in v.faces()}:
            rest = [w for lp in (f.loop, *f.hole_loops) for w in lp
                    if w not in moving]
            if not rest:
                continue
            levels.extend(QVector3D.dotProduct(w.position - anchor, n)
                          for w in rest)
            for lp in (f.loop, *f.hole_loops):
                for w in lp:
                    if w in moving:
                        anchored[w].append(f)
        if any(abs(lv - d) <= _STITCH_TOL for lv in levels):
            # On a level: valid at exactly this distance, nothing to slide.
            self._stage_lo = self._stage_hi = d
        else:
            # No movers is right for a through punch (no cap, the same result
            # at any depth). But a base out of true by more than the tolerance
            # has a cap whose corners all miss the plane: nothing would slide,
            # and every distance would commit this frame's, the value typed
            # silently ignored. New vertices within the base's own spread of
            # the plane tell that cap from a punch.
            if not movers:
                spread = max((abs(QVector3D.dotProduct(p - anchor, n))
                              for p in self._cap_positions), default=0.0)
                if any(abs(QVector3D.dotProduct(v.position - anchor, n) - d)
                       <= spread + _STITCH_TOL
                       for v in mesh.vertices if v not in snap["vpos"]):
                    return False
            rates = [self._slide_rate(anchored[v], n) for v in movers]
            if any(r is None for r in rates):
                return False              # a face it drags would bend
            self._stage_lo = max((lv for lv in levels if lv < d),
                                 default=-math.inf)
            self._stage_hi = min((lv for lv in levels if lv > d),
                                 default=math.inf)
            self._stage_verts = movers
            self._stage_pos = [(QVector3D(v.position), r)
                               for v, r in zip(movers, rates)]
        self._stage_new = ((set(mesh.faces) - set(snap["faces"]))
                           | (set(mesh.edges) - set(snap["edges"])))
        return True

    def _resolve_many_stage(self, mesh) -> None:
        """A stage of several faces stands at its own distance only."""
        snap = self._preview_snapshot
        self._stage_lo = self._stage_hi = self.extrusion
        self._stage_new = ((set(mesh.faces) - set(snap["faces"]))
                           | (set(mesh.edges) - set(snap["edges"])))

    @staticmethod
    def _slide_rate(faces, n: QVector3D):
        """How a moving vertex travels per unit of push, keeping every face
        in ``faces`` (the ones it drags that keep a fixed vertex) flat: the
        push normal when they all contain it (a wall), otherwise the line
        the slanted face shares with the others, scaled to keep pace with
        the cap — the crossing of a cap rim with a slope runs down the
        slope's edge (#434 follow-up). None when no such line exists."""
        normals: list = []
        for f in faces:
            m = f.normal().normalized()
            if all(QVector3D.crossProduct(m, o).length() > 1e-3
                   for o in normals):
                normals.append(m)
        nn = n.normalized()
        slanted = [m for m in normals
                   if abs(QVector3D.dotProduct(m, nn)) >= 1e-3]
        if not slanted:
            return QVector3D(n)           # walls only: straight along n
        if len(normals) == 1:
            m = normals[0]
            line = nn - m * QVector3D.dotProduct(nn, m)
        else:
            line = QVector3D.crossProduct(normals[0], normals[1])
        along = QVector3D.dotProduct(line, nn)
        if line.length() < 1e-9 or abs(along) < 1e-3 * line.length():
            return None                   # the line runs in the cap plane
        rate = line * (QVector3D.dotProduct(n, nn) / along)
        if any(abs(QVector3D.dotProduct(m, rate)) > 1e-6 * rate.length()
               for m in normals):
            return None                   # 3+ faces with no common line
        return rate

    def _park_stage(self, viewport) -> None:
        """Keep the current stage for a return trip: its fields plus a
        snapshot of the staged model, captured the first time it is parked —
        its topology never changes, and re-entry re-places the movers
        absolutely. One per side of the base plane (no interval contains 0,
        a level); a newer stage replaces the older one."""
        if self._stage_d is None or self._stage_rec is not None:
            return
        self._stage_rec = {
            "d": self._stage_d, "lo": self._stage_lo, "hi": self._stage_hi,
            "verts": self._stage_verts, "pos": self._stage_pos,
            "new": self._stage_new, "applied": self._stage_applied,
            "state": self._target_mesh(viewport.scene).capture_state(),
            "sel": set(viewport.scene.selection),
        }
        self._stage_cache[1.0 if self._stage_d > 0.0 else -1.0] = self._stage_rec

    def _unpark_stage(self, viewport, rec: dict) -> None:
        """Show a parked stage again: one restore. restore_state resets every
        captured object and the lists, so whatever the model holds now —
        clean, or the other side's stage — needs no clean restore first."""
        scene = viewport.scene
        mesh = self._target_mesh(scene)
        mesh.restore_state(rec["state"])
        scene.selection.clear()
        scene.selection.update(rec["sel"])
        self._stage_d, self._stage_lo, self._stage_hi = (
            rec["d"], rec["lo"], rec["hi"])
        self._stage_verts, self._stage_pos, self._stage_new = (
            rec["verts"], rec["pos"], rec["new"])
        self._stage_applied = rec["applied"]
        self._stage_rec = rec
        self._stage_serial = (id(mesh), mesh._mut_serial)
        scene.version += 1

    def _restore_clean(self, viewport) -> None:
        """Back to the clean model the stages are built on, and its
        selection. The current stage is dropped; a parked copy survives."""
        scene = viewport.scene
        mesh = self._target_mesh(scene)
        mesh.restore_state(self._preview_snapshot)
        scene.selection.clear()
        scene.selection.update(self._preview_selection)
        self._clear_stage()
        self._stage_serial = (id(mesh), mesh._mut_serial)
        scene.version += 1

    def _clear_stage(self) -> None:
        """Forget the current stage (the model's state is the caller's)."""
        self._stage_d = None
        self._stage_applied = 0.0
        self._stage_verts = []
        self._stage_pos = []
        self._stage_new = set()
        self._stage_rec = None

    def _staged_command(self, viewport):
        """The commit of a held stage that already IS the result at
        ``extrusion``: the cap slid there, the staged model captured as the
        command's result and the clean snapshot as its undo state. Two
        snapshots and a restore instead of a pipeline run, and the commit is
        exactly the last frame. None when the pipeline must run: nothing
        staged, Ctrl, outside the interval, a stale snapshot."""
        if (self._stage_d is None or self._keep_base or self._extra_faces
                or self._drop_stale_stage(viewport)
                or abs(self.extrusion) < _MIN_EXTRUDE
                or not self._stage_holds(self.extrusion)):
            return None
        self._slide_stage(viewport, self.extrusion)
        mesh = self._target_mesh(viewport.scene)
        cmd = SnapshotMutation.from_states(
            self._preview_snapshot, mesh.capture_state(),
            mesh=self._group.mesh if self._group is not None else None)
        # The command owns the snapshots now: nothing is restored.
        self._preview_snapshot = None
        self._preview_selection = set()
        self._stage_cache = {}
        self._clear_stage()
        self._refused = False
        return cmd

    def _drop_stale_stage(self, viewport) -> bool:
        """Something other than this tool edited the mesh while a snapshot is
        held (File > New, a redo that bypassed on_redo): the snapshots no
        longer describe the model, so the drag ends WITHOUT restoring one.
        True when dropped."""
        if self._preview_snapshot is None:
            return False
        mesh = self._target_mesh(viewport.scene)
        if self._stage_serial == (id(mesh), mesh._mut_serial):
            return False
        viewport.set_suppressed_faces(set())
        self._reset()
        viewport.update()
        return True

    def _revert_preview(self, viewport) -> None:
        """Back to the clean model: the prism slid back, a staged model
        restored (its stage dropped, not parked). The overlay calls this every
        frame, so a model that is already clean must cost nothing: only a
        staged one is restored, and the snapshot stays for the drag."""
        self._revert_prism_preview(viewport)
        if self._drop_stale_stage(viewport):
            return
        if self._stage_d is not None:
            self._restore_clean(viewport)

    def inference_marker(self):
        """Return ``(world_point, kind)`` for the marker the viewport draws
        when the distance inference is locked onto model geometry, or
        ``None``. The kind selects the matching snap colour and label,
        including the cyan midpoint cue."""
        if not self.dragging or self._inference_point is None:
            return None
        return self._inference_point, self._inference_kind

    def inference_guide_lines(self):
        """The «level with that point» reference segment, from the geometry
        the distance inference locked onto to the moving cap, as
        ``(reference, moved_anchor, kind)`` — ``[]`` while nothing is
        engaged."""
        # The inference point FIRST: the hot-retype replay arms a drag with no
        # anchor, and the hook must stay [] there, never evaluate anchor math.
        if self._inference_point is None or not self.dragging:
            return []
        moved = self._anchor + self._normal * self.extrusion
        return [(self._inference_point, moved, self._inference_kind)]

    def value_label(self):
        """Return ``(text, midpoint_world)`` for the floating distance label.
        Uses the anchor captured at drag start, which stays fixed even while a
        prism cap deforms the real geometry live."""
        if not self.dragging or self._anchor is None:
            return None
        midpoint = self._anchor + self._normal * (self.extrusion * 0.5)
        return (fmt_len(abs(self.extrusion)), midpoint)

    # ---- Internals ----------------------------------------------------------
    def _compute_inward_limit(self, scene) -> None:
        """How far the face can be pushed *into* the solid before the sweep
        would shoot past blocking geometry — the "Offset limited to" rule.

        A blocker is a parallel face on the material side (−normal: solids are
        committed outward) that overlaps the base loop laterally but can't be
        punched (the loop is not strictly inside it — those are through-hole
        targets and stay unbounded; the punch stops at them on its own).
        Pushing exactly *to* the limit is allowed: landing flush dissolves or
        opens the geometry (collapse a box flat, cut a notch through a floor).

        A second, *lateral* bound: the depth at which the swept loop would
        first leave the solid through a **non-parallel** boundary face (push a
        triangular prism's long wall inward and the sweep exits through a
        slanted wall long before any parallel blocker). Beyond that depth the
        result isn't representable without boolean subtraction, so the push
        clamps there — the solid stays a solid.

        Stored in ``self._limit_in``; ``None`` = unbounded."""
        self._limit_in = None
        if not self._attached or self.base_face is None:
            return
        n = (self._normal if self._normal is not None
             else self.base_face.normal()).normalized()
        anchor = (self._anchor if self._anchor is not None
                  else self.base_face.centroid())
        # A blocker is parallel to the base, behind it and under it: the
        # mesh's mirror names the faces that can be all three, and only
        # those are asked (every face of the mesh was: its normal, its
        # centroid, its projection — ~0.35 s of a push inside a
        # 10 000-face group, 28-11). The rest fail one of the tests below.
        from core import mesh_mirror
        mesh = scene.mesh
        base_pts = self.base_face.vertices
        near = (mesh_mirror.faces_parallel(mesh, n, behind=anchor,
                                           over=base_pts)
                if mesh.faces is scene.faces else None)
        self._limit_in = self._blocker_limit(
            scene.faces if near is None else near, n, anchor)
        if near is not None and mesh_mirror.checking():
            mesh_mirror.same("inward limit: blockers", self._limit_in,
                             self._blocker_limit(scene.faces, n, anchor))

        # Immediate lateral exit: a backing wall that leans *away* from the
        # push (−n has a component out of it) overflows at any depth — the
        # long wall of a triangular prism can't move inward at all without
        # boolean subtraction. Limit 0 (the push becomes a no-op).
        # The lean is judged in metres, not as a bare cosine: how far the
        # wall's far end strays from square. Coordinates saved in single
        # precision tilt a narrow wall's normal by ~2e-5 — the 15 mm top of a
        # board read as leaning away and its corner could not be cut through
        # (#710) — while the strayed distance is a fraction of a micron.
        direction = -n
        for loop in [self.base_face.loop] + self.base_face.hole_loops:
            cnt = len(loop)
            for i in range(cnt):
                ed = mesh.find_edge(loop[i], loop[(i + 1) % cnt])
                if ed is None:
                    continue
                for g in ed.faces:
                    if g is self.base_face or g.interior:
                        continue
                    gn = g.normal().normalized()
                    if abs(QVector3D.dotProduct(gn, n)) > 0.999:
                        continue  # parallel/coplanar: not a lateral wall
                    lean = QVector3D.dotProduct(direction, gn)
                    if lean <= 1e-6:
                        continue
                    root = loop[i].position
                    depth = max(QVector3D.dotProduct(v - root, direction)
                                for v in g.vertices)
                    if lean * depth > _STITCH_TOL:
                        self._limit_in = 0.0
                        return

        # Lateral exit bound: march inward (−n) from points just inside the
        # base loop and take the first crossing of any non-parallel boundary
        # face. Parallel faces are the blocker/through logic above; interior
        # partitions are not boundary and don't end the solid.
        loop3 = self.base_face.vertices
        u, w = plane_basis(n)
        origin3 = loop3[0]
        loop_xy = [(QVector3D.dotProduct(p - origin3, u),
                    QVector3D.dotProduct(p - origin3, w)) for p in loop3]
        ip_xy = _interior_point(loop_xy)
        ip3 = origin3 + u * ip_xy[0] + w * ip_xy[1]
        samples = [ip3]
        for i, p in enumerate(loop3):
            samples.append(p + (ip3 - p) * 1e-3)
            mid = (p + loop3[(i + 1) % len(loop3)]) * 0.5
            samples.append(mid + (ip3 - mid) * 1e-3)
        lateral = None
        # A ray along ±n meets a face only inside the face's shadow on the
        # base plane: a face whose shadow box misses the samples' box cannot
        # be crossed, and is not triangulated. Every face of the mesh was
        # (~1.9 s pressing a face inside a 9 674-face group of the Plaza,
        # night of 18-11); the answer is the same.
        su = [QVector3D.dotProduct(q - origin3, u) for q in samples]
        sw = [QVector3D.dotProduct(q - origin3, w) for q in samples]
        pad = 1e-6 + 1e-9 * max(abs(c) for c in su + sw)
        su0, su1 = min(su) - pad, max(su) + pad
        sw0, sw1 = min(sw) - pad, max(sw) + pad
        window = (origin3, u, w, su0, su1, sw0, sw1)
        # The same shadow test, asked of the mesh's mirror first: the walk
        # below then reads the corners of the faces around the base only.
        near = (mesh_mirror.faces_in_window(mesh, origin3, u, w,
                                            (su0, su1, sw0, sw1))
                if mesh.faces is scene.faces else None)
        lateral = self._lateral_exit(scene.faces if near is None else near,
                                     n, samples, window)
        if near is not None and mesh_mirror.checking():
            mesh_mirror.same("inward limit: lateral exit", lateral,
                             self._lateral_exit(scene.faces, n, samples,
                                                window))
        if lateral is not None:
            # Unlike a parallel blocker (face lands flush on face and
            # dissolves), the lateral contact is an edge-on graze — landing
            # exactly there degenerates the swept walls. Stop a hair short.
            lateral = max(lateral - 1e-3, 0.0)
            if self._limit_in is None or lateral < self._limit_in:
                self._limit_in = lateral

    def _blocker_limit(self, faces, n, anchor):
        """The nearest parallel blocker behind the base among ``faces``
        (see :meth:`_compute_inward_limit`), or ``None``. A face that is
        not parallel to the base, not behind it or not under it changes
        nothing — which is why the caller may hand in only the faces that
        can be."""
        limit = None
        base_xy = _project_loop_2d(self.base_face.vertices, n)
        for g in faces:
            if g is self.base_face:
                continue
            gn = g.normal().normalized()
            if abs(QVector3D.dotProduct(gn, n)) < 0.999:
                continue  # not parallel
            dist = QVector3D.dotProduct(anchor - g.centroid(), n)
            if dist <= 1e-6:
                continue  # coplanar or on the outward side
            # A blocker stands behind the WHOLE base. The wall a door is
            # drawn on touches the door's own corners: with the door's top
            # a fraction of a millimetre out of true towards the room, its
            # centroid read the wall as a blocker 0.04 mm deep and the push
            # into the wall did nothing (#1076).
            if min(QVector3D.dotProduct(v - g.centroid(), n)
                   for v in self.base_face.vertices) <= _STITCH_TOL:
                continue
            back_loop = [v - n * dist for v in self.base_face.vertices]
            if loop_inside_face(g, back_loop):
                continue  # a through-hole target, not a blocker
            if not _loops_overlap_2d(base_xy, _project_loop_2d(g.vertices, n)):
                continue  # laterally elsewhere (another building's wall)
            if limit is None or dist < limit:
                limit = dist
        return limit

    def _lateral_exit(self, faces, n, samples, window):
        """The first crossing, marching inward from ``samples``, of a
        non-parallel boundary face among ``faces`` whose shadow reaches
        ``window`` (see :meth:`_compute_inward_limit`), or ``None``. A
        face whose shadow misses the window changes nothing."""
        origin3, u, w, su0, su1, sw0, sw1 = window
        direction = -n
        lateral = None
        # A ray along -n keeps its place on the base plane: it can meet a
        # triangle only where the triangle's shadow (grown by the rounding
        # and the hit test's tolerance) covers it. Each triangle is asked
        # about the samples under it, not about all of them: the same
        # answer, without every wall of a ring of 96 sides tried against
        # every sample on pressing (Marco, 18-12).
        import numpy as np
        su_s = np.array([QVector3D.dotProduct(q - origin3, u) for q in samples])
        sw_s = np.array([QVector3D.dotProduct(q - origin3, w) for q in samples])
        reach = float(max(np.abs(su_s).max(initial=0.0),
                          np.abs(sw_s).max(initial=0.0)))
        for g in faces:
            if g is self.base_face or g.interior:
                continue
            gu = [QVector3D.dotProduct(v.position - origin3, u) for v in g.loop]
            if not gu or min(gu) > su1 or max(gu) < su0:
                continue
            gw = [QVector3D.dotProduct(v.position - origin3, w) for v in g.loop]
            if min(gw) > sw1 or max(gw) < sw0:
                continue
            if abs(QVector3D.dotProduct(g.normal().normalized(), n)) > 0.999:
                continue  # parallel: blocker/through logic owns it
            for tri in g.triangulate():
                tu = [QVector3D.dotProduct(p - origin3, u) for p in tri]
                tw = [QVector3D.dotProduct(p - origin3, w) for p in tri]
                size = max(max(tu) - min(tu), max(tw) - min(tw))
                pad = (1e-5 + 1e-6 * size
                       + 1e-6 * max(reach, max(abs(c) for c in tu + tw)))
                under = np.nonzero((su_s >= min(tu) - pad)
                                   & (su_s <= max(tu) + pad)
                                   & (sw_s >= min(tw) - pad)
                                   & (sw_s <= max(tw) + pad))[0]
                for k in under:
                    q = samples[k]
                    t = _ray_triangle(q, direction, tri)
                    if t is not None and t > 1e-4 and (
                            lateral is None or t < lateral):
                        lateral = t
        return lateral

    def _compute_plane_levels(self, scene) -> None:
        """The levels (along the normal, both sides) of every face parallel to
        the base that overlaps it laterally — where a staged preview's
        topology changes: the far face a push punches through, a floor it
        lands flush on, an overhang a pull runs into. Stored in
        ``self._plane_levels``; see _resolve_stage."""
        self._plane_levels = []
        if (not self._attached or self._prism_cap or self.base_face is None
                or self._normal is None):
            return                # never staged: the overlay or the prism
        n = self._normal
        nn = n.normalized()
        base_xy = _project_loop_2d(self.base_face.vertices, nn)
        for g in scene.faces:
            if g is self.base_face:
                continue
            if abs(QVector3D.dotProduct(g.normal().normalized(), nn)) <= 0.999:
                continue  # not parallel
            level = QVector3D.dotProduct(g.centroid() - self._anchor, n)
            if abs(level) <= _STITCH_TOL:
                continue  # the base's own plane: level 0 is always an event
            if _loops_overlap_2d(base_xy, _project_loop_2d(g.vertices, nn)):
                self._plane_levels.append(level)

    def _clamp_extrusion(self, viewport=None) -> None:
        if self._limit_in is not None and self.extrusion < -self._limit_in:
            self.extrusion = -self._limit_in
            if viewport is not None:
                # The usual name is "Offset limited to", where *offset* is
                # the push distance — but here Offset is another tool (F), and
                # in Spanish the message named it: «Equidistancia limitada a
                # 0.02 m» in the middle of a push, with no reason given. A
                # correct limit that reads as a broken tool is a bug of its own
                # (Marco, 2026-09-10: «quiero hacer push para abajo y no me
                # deja»; the limit was 2 cm of material under one corner).
                viewport.flash_status(
                    tr("Push limited to {value} — deeper would leave the "
                       "solid", value=fmt_len(self._limit_in)), 5000)

    def _reference_hidden(self, vp, world) -> bool:
        """Whether ``world`` is a reference the user cannot see: on the
        hidden side of the active section cut, or behind other geometry.

        The snap engine runs both rules over its candidates (the viewport's
        snap scene drops cut-hidden edges; ``_is_occluded`` raycasts the
        rest), but Push/Pull sets ``uses_snap = False`` and its mid-drag
        inference read vertices and edges the eye cannot reach — the extrusion
        lunged to an invisible corner as the cursor crossed it (the "jumpy
        push" reports, #270). X-ray and wireframe show everything:
        ``_is_occluded`` is already False there, and the cut hides its side
        in every style — the same rule the snaps follow."""
        from views.viewport import _active_cut
        sp = _active_cut(vp.scene)
        if sp is not None and sp.side(world) > 1e-6:
            return True
        occluded = getattr(vp, "_is_occluded", None)   # stub viewports in tests
        return occluded is not None and occluded(world)

    def _clear_candidates(self, vp, arr, cand, exclude, verts):
        """The rows of ``cand``, in order, that may be a reference: neither
        the base's own corners, which would pin the drag to 0, nor hidden."""
        import numpy as np
        first_clear = getattr(vp, "_first_clear", None)
        start = 0
        if first_clear is not None and len(cand):
            # What a QVector3D of each holds, as _reference_hidden asks.
            pts = (arr[cand].astype(np.float32).astype(np.float64)
                   if arr.dtype != np.float32 else arr[cand].astype(np.float64))
            while start < len(cand):
                at = first_clear(pts[start:])
                if at is None:
                    break                # the engine cannot say: one by one
                if at < 0:
                    return
                start += at
                i = int(cand[start])
                start += 1
                if _key(verts[i].position) not in exclude:
                    yield i
        rest = [int(i) for i in cand[start:]]
        many = getattr(vp, "_occluded_many", None)
        if many is None or len(rest) < 2:
            for i in rest:
                p = verts[i].position
                if _key(p) not in exclude and not self._reference_hidden(vp,
                                                                         p):
                    yield i
            return
        # The rays in growing blocks, all of a block cast at once: one by
        # one they were 1 300 rays a pointer move of a push inside the
        # Plaza's 9 674-face group (~0.2 s, night of 18-11).
        # ``_occluded_many`` is ``_is_occluded`` for many points (the cut
        # first, then the same rays and the same acceptance).
        from views.viewport import _active_cut
        sp = _active_cut(vp.scene)
        k, size = 0, 8
        while k < len(rest):
            block = [i for i in rest[k:k + size]
                     if _key(verts[i].position) not in exclude]
            k += size
            size *= 4
            if not block:
                continue
            pos = [verts[i].position for i in block]
            hid = many(np.array([(p.x(), p.y(), p.z()) for p in pos],
                                dtype=np.float64))
            for i, p, h in zip(block, pos, hid):
                if sp is not None and sp.side(p) > 1e-6:
                    continue
                if not h:
                    yield i

    def _corner_boxes(self, proj, boxes) -> None:
        """Fill ``boxes`` (see _screen_boxes) for the entries it has none
        for, from the corners of each entry's 3D box, all projected in one
        go: in front of the camera, the box of a box's projected corners
        holds every vertex inside it (the projection keeps convex sets
        convex), so an entry it puts far from the cursor has no vertex near
        it. Marked approximate (a fifth term): an entry the cursor comes
        near is projected whole, and its exact box replaces this one.
        Projecting each of the Plaza's ~900 meshes, its first move cost a
        push ~0.1 s (19-11)."""
        import numpy as np
        bounds = getattr(self, "_infer_bounds", None)
        if not bounds:
            return
        todo = [n for n in range(len(bounds)) if n not in boxes]
        if not todo:
            return
        lo = np.array([bounds[n][0] for n in todo], dtype=np.float64)
        hi = np.array([bounds[n][1] for n in todo], dtype=np.float64)
        pick = np.array([[(k >> a) & 1 for a in range(3)] for k in range(8)],
                        dtype=bool)                       # (8, 3)
        corners = np.where(pick[None], hi[:, None, :], lo[:, None, :])
        px, py, ok = proj(corners.reshape(-1, 3))
        px, py, ok = (px.reshape(-1, 8), py.reshape(-1, 8),
                      ok.reshape(-1, 8))
        front = ok.all(axis=1)
        x0, x1 = px.min(axis=1), px.max(axis=1)
        y0, y1 = py.min(axis=1), py.max(axis=1)
        for j in np.flatnonzero(front).tolist():
            boxes[todo[j]] = (float(x0[j]), float(x1[j]), float(y0[j]),
                              float(y1[j]), True)

    def _screen_boxes(self, vp):
        """Per entry of ``_infer_cache``, its vertices' box in pixels (as far
        as they are known) for this camera and size; None for a viewport that
        cannot say which camera it has (stubs in tests)."""
        mvp = getattr(vp, "_np_mvp", None)
        if mvp is None:
            return None
        key = (mvp().tobytes(), vp.width(), vp.height())
        held = getattr(self, "_infer_boxes", None)
        if held is None or held[0] != key:
            held = self._infer_boxes = (key, {})
        return held[1]

    def _infer_entries(self, vp) -> list:
        """The distance inference's ``(vertices, positions)`` per mesh of
        the scene (shared prototypes once), with each one's 3D box in
        ``_infer_bounds`` — read on the first move of a drag, or right
        after its click (see on_click), from the clean model."""
        import numpy as np
        cache = []
        bounds = []                   # each entry's (lo, hi) in 3D

        def add(entry, bnd=None):
            cache.append(entry)
            if bnd is None:
                a = entry[1]
                bnd = (a.min(axis=0), a.max(axis=0))
            bounds.append(bnd)
            return bnd
        meshes = ([vp.scene.mesh]
                  + [g.mesh for g in getattr(vp.scene, "groups", [])])
        seen = set()
        for mesh in meshes:
            if id(mesh) in seen:      # shared prototypes: project once
                continue
            seen.add(id(mesh))
            from core.lazy_mesh import plan_of, PlannedVertices
            plan = plan_of(mesh)
            if plan is not None:
                # A lazy mesh (experimental engine): its planned
                # positions, the same vertices in the same order —
                # pushing beside a plant no longer builds all of it.
                if len(plan.pos):
                    # Kept between drags too: a plan's positions do
                    # not change while it is the mesh's plan.
                    try:
                        held = PushPullTool._infer_plans.get(mesh)
                    except TypeError:
                        held = None
                    if held is not None and held[0] is plan:
                        add(held[1], held[2])
                        continue
                    entry = (PlannedVertices(plan.pos), plan.pos.copy())
                    bnd = add(entry)
                    if len(plan.pos) <= self._INFER_MEMO_MAX:
                        try:
                            PushPullTool._infer_plans[mesh] = (
                                plan, entry, bnd)
                        except TypeError:
                            pass
                continue
            # Kept between drags while the mesh is unchanged: a push
            # read the ~900 meshes of the Plaza again on its first move
            # (~0.1 s), though only the one pushed in had changed.
            key = (getattr(mesh, "_mut_serial", None),
                   len(mesh.vertices))
            try:
                held = PushPullTool._infer_memo.get(mesh)
            except TypeError:
                held = None
            if held is not None and key[0] is not None \
                    and held[0] == key:
                add(held[1], held[2])
                continue
            # A COPY: a staged preview edits the live list in place, and
            # the rows of ``arr`` must keep naming the same vertices.
            verts = list(mesh.vertices)
            if not verts:
                continue
            # (One flat pass: the list of rows was ~3× slower, and this
            # runs over every prototype on the first move of a push.)
            arr = np.fromiter(
                (c for v in verts for c in v.position.toTuple()),
                dtype=np.float64, count=3 * len(verts)).reshape(-1, 3)
            bnd = add((verts, arr))
            if key[0] is not None and len(verts) <= self._INFER_MEMO_MAX:
                try:
                    PushPullTool._infer_memo[mesh] = (key, (verts, arr),
                                                      bnd)
                except TypeError:
                    pass
        self._infer_cache = cache
        self._infer_bounds = bounds
        self._infer_boxes = None
        return cache

    def _infer_reference_distance(self, ctx: ToolContext):
        """Distance making the moved face level with the model geometry under the
        cursor — the classic mid-push inference ("push until even with that
        corner / that face"). Reads the *clean* mesh (the caller reverts a prism
        preview first, the vertex cache predates any stage, and a staged
        preview's own faces/edges are skipped), so the forming solid's moving
        points never feed back. A model **vertex** within the snap threshold
        wins first (a precise corner), followed by a nearby edge's fixed
        **midpoint**. Otherwise an edge or face under the cursor is used,
        projecting its point onto the push axis (level with where you point).
        Records the engaged point in ``self._inference_point`` for the overlay
        marker. Returns ``None`` when nothing engages."""
        vp = ctx.viewport
        sx, sy = ctx.screen.x(), ctx.screen.y()
        thr = getattr(vp, "snap_threshold_px", 9.0)
        exclude = {_key(p) for p in self._cap_positions}
        best = None
        # Batch-project the candidate vertices ONCE per mesh (positions
        # cached for the whole drag — the clean mesh is constant between
        # reverts). The per-vertex ``_world_to_pixel`` walk projected the
        # WHOLE scene (~250k QMatrix4x4.map calls) on EVERY drag move —
        # 1.3 s per move, the "push sticks" report; paints starved until
        # the hand paused.
        import numpy as np
        cache = getattr(self, "_infer_cache", None)
        if cache is None:
            cache = self._infer_entries(vp)
        proj = getattr(vp, "_project_px", None)
        boxes = self._screen_boxes(vp) if proj is not None else None
        if boxes is not None:
            self._corner_boxes(proj, boxes)
        kernel = _scan_kernel(vp, proj)
        thr2 = thr * thr
        found = []              # per mesh with candidates: (verts, arr, cand, d2)
        for n, (verts, arr) in enumerate(cache):
            if proj is not None:
                # A prototype whose box on screen is far from the cursor is
                # not projected: 1 300 of them, 230 ms a move on 5 M faces.
                box = None if boxes is None else boxes.get(n)
                if box is not None and (sx + thr + 1 < box[0]
                                        or sx - thr - 1 > box[1]
                                        or sy + thr + 1 < box[2]
                                        or sy - thr - 1 > box[3]):
                    continue
                if kernel is not None:
                    # Projected, filtered and sorted in one native pass:
                    # ~0.2 ms of NumPy a mesh, ~10 meshes a move of a push
                    # inside the Plaza's 9 674-face group (19-11).
                    cand, d2, nb = kernel[0].px_near_sorted(
                        arr, kernel[1], kernel[2], kernel[3],
                        float(sx), float(sy), thr2)
                    if boxes is not None and (box is None or len(box) > 4):
                        boxes[n] = (nb if nb is not None
                                    else (np.inf, -np.inf, np.inf, -np.inf))
                else:
                    px, py, ok = proj(arr)
                    if boxes is not None and (box is None or len(box) > 4):
                        boxes[n] = ((px[ok].min(), px[ok].max(),
                                     py[ok].min(), py[ok].max()) if ok.any()
                                    else (np.inf, -np.inf, np.inf, -np.inf))
                    d2all = (px - sx) ** 2 + (py - sy) ** 2
                    near = np.flatnonzero(ok & (d2all <= thr2))
                    # Nearest first, ties in vertex order.
                    cand = near[np.argsort(d2all[near], kind="stable")]
                    d2 = d2all[cand]
            else:
                # Stub viewports (tests) expose only the scalar projector.
                dd2 = {}
                for i, vtx in enumerate(verts):
                    pix = vp._world_to_pixel(vtx.position)
                    if pix is None:
                        continue
                    dd = (pix[0] - sx) ** 2 + (pix[1] - sy) ** 2
                    if dd <= thr2:
                        dd2[i] = dd
                cand = sorted(dd2, key=dd2.get)
                d2 = [dd2[i] for i in cand]
                cand = np.array(cand, dtype=np.int64)
                d2 = np.array(d2, dtype=np.float64)
            if len(cand):
                found.append((verts, arr, cand, d2))
        best = self._nearest_clear_vertex(vp, found, exclude)
        # Tape Measure guides (issue #165): a guide POINT is a corner like
        # any vertex -- the nearest one on screen wins -- and a guide LINE
        # is tried right after, like an edge. They live in ``scene.guides``,
        # outside the mesh, so the vertex scan above never saw them.
        from views.viewport import shown_guides
        guides = shown_guides(vp.scene)
        for g in guides:
            if getattr(g, "direction", None) is not None:
                continue
            pix = vp._world_to_pixel(g.point)
            if pix is None:
                continue
            dd = (pix[0] - sx) ** 2 + (pix[1] - sy) ** 2
            if dd <= thr * thr and (best is None or dd < best[0]):
                best = (dd, QVector3D.dotProduct(
                    g.point - self._anchor, self._normal),
                    QVector3D(g.point), "guide_point")
        # The origin is a point like a corner (#407): every other tool snaps
        # to it, and pushing "level with the origin" is the usual way back
        # to the ground plane.
        origin = QVector3D(0.0, 0.0, 0.0)
        pix = vp._world_to_pixel(origin)
        if pix is not None:
            dd = (pix[0] - sx) ** 2 + (pix[1] - sy) ** 2
            if dd <= thr * thr and (best is None or dd < best[0]):
                best = (dd, QVector3D.dotProduct(
                    origin - self._anchor, self._normal), origin, "origin")
        if best is not None:
            self._inference_point = best[2]
            self._inference_kind = best[3]
            return best[1]

        midpoint = self._infer_edge_midpoint(vp, sx, sy, thr, exclude)
        if midpoint is not None:
            self._inference_point = midpoint
            self._inference_kind = "midpoint"
            return QVector3D.dotProduct(midpoint - self._anchor, self._normal)

        line_hit = self._infer_guide_line(vp, guides, sx, sy, thr)
        if line_hit is not None:
            on, dist = line_hit
            self._inference_point = on
            self._inference_kind = "guide_line"
            return dist

        # No corner nearby: the EDGE under the cursor — the usual "On edge"
        # while pushing (Marco's capture, 2026-09-14: the half cylinder
        # pushed until level with the slab's far edge). The point on the
        # edge nearest the cursor ray sets the distance; the base's own
        # edges are not references, nor the ones a staged preview created.
        edge = getattr(vp, "_hover_edge", None)
        project = getattr(vp, "_project_to_lock_line", None)
        if edge is not None and project is not None and edge not in self._stage_new:
            a, b = QVector3D(edge.a), QVector3D(edge.b)
            ab = b - a
            # An edge along the push axis says nothing about how far to push
            # (the guide-line rule): its nearest point clamps to an end, and
            # a box's own vertical edge snapped an inward push back to the
            # top (#839).
            along = (ab.length() > 1e-9 and abs(QVector3D.dotProduct(
                ab.normalized(), self._normal)) > 0.999)
            if (_key(a) not in exclude or _key(b) not in exclude) \
                    and ab.length() > 1e-9 and not along:
                on = project(a, ab, sx, sy)
                t = QVector3D.dotProduct(on - a, ab) / QVector3D.dotProduct(ab, ab)
                on = a + ab * max(0.0, min(1.0, t))
                dist = QVector3D.dotProduct(on - self._anchor, self._normal)
                if abs(dist) >= _MIN_EXTRUDE \
                        and not self._reference_hidden(vp, on):
                    self._inference_point = on
                    self._inference_kind = "edge"
                    return dist

        # No edge either: align to the face under the cursor (its plane).
        # Project the ray∩plane hit onto the push axis. The base face (and
        # anything coplanar with it) reads ~0 distance — guarded out so the
        # push doesn't pin to its own plane; a face the staged preview
        # created (its moving cap, a riser) would pin it to itself.
        # Not through X-ray: the faces are seen through, so the one under
        # the cursor is not what the hand aims at — a box pulled up inside
        # a bigger one read the height off the bigger one's front wall
        # (1.5 m with the cursor at 0.5). Corners and edges still engage.
        if _sees_through(vp):
            self._inference_point = None
            self._inference_kind = None
            return None
        pick = getattr(vp, "pick_face_placement", None) or vp.pick_face_any
        from views.array_bake import reading_only
        with reading_only():                # its plane is all it is asked
            face, _grp = pick(sx, sy)
        if (face is not None and face is not self.base_face
                and face not in self._stage_new
                and not (_grp is None and self._borders_base(face, exclude))):
            origin, direction = vp._pixel_to_ray(sx, sy)
            if origin is not None and direction is not None:
                # In world space — a placed component's face lives in its
                # prototype's frame.
                from core.snap import face_plane_world
                fpt, fn = face_plane_world(face, getattr(_grp, "xform", None))
                fn = fn.normalized()
                denom = QVector3D.dotProduct(fn, direction)
                if abs(denom) >= 1e-6:
                    t = QVector3D.dotProduct(fn, fpt - origin) / denom
                    if t > 0:
                        hit = origin + direction * t
                        dist = QVector3D.dotProduct(
                            hit - self._anchor, self._normal)
                        if abs(dist) >= _MIN_EXTRUDE:
                            self._inference_point = hit
                            self._inference_kind = "face"
                            return dist
        self._inference_point = None
        self._inference_kind = None
        return None

    #: Up to this many corners within the radius, all meshes' go through
    #: the occlusion test as one list; past it, mesh by mesh, each only
    #: under the best so far (prototypes piled up at their origin, #1092).
    _MERGE_MAX = 65536

    def _nearest_clear_vertex(self, vp, found, exclude):
        """``(d2, push distance, point, "vertex")`` of the nearest corner
        that may be a reference among ``found`` — per mesh, in cache order,
        its candidate rows nearest first and their squared pixel distances
        — or None. The first of equals wins, mesh order then vertex order:
        what scanning the meshes one by one, each only under the best so
        far, keeps. Asked as one list, the occlusion rays of all meshes go
        in one call: mesh by mesh, a push inside the Plaza's 9 674-face
        group cast 2–3 batches a move, ~1.8 ms each (19-11)."""
        import numpy as np
        if not found:
            return None
        total = sum(len(f[2]) for f in found)
        if len(found) > 1 and total <= self._MERGE_MAX:
            d2 = np.concatenate([f[3] for f in found])
            # What _clear_candidates reads of each row: its QVector3D's
            # float values (so the float32 round trip there keeps them).
            pts = np.concatenate([
                (f[1][f[2]].astype(np.float32).astype(np.float64)
                 if f[1].dtype != np.float32
                 else f[1][f[2]].astype(np.float64)) for f in found])
            rows = _MergedRows(found)
            order = np.argsort(d2, kind="stable")
            for i in self._clear_candidates(vp, pts, order, exclude, rows):
                p = rows[i].position
                return (float(d2[i]), QVector3D.dotProduct(
                    p - self._anchor, self._normal), QVector3D(p), "vertex")
            return None
        best = None
        for verts, arr, cand, d2 in found:
            if best is not None:
                # The sorted prefix under the best so far.
                cand = cand[:int(np.searchsorted(d2, best[0], side="left"))]
                if not len(cand):
                    continue
            pos = {int(c): k for k, c in enumerate(cand.tolist())}
            for i in self._clear_candidates(vp, arr, cand, exclude, verts):
                p = verts[i].position
                best = (float(d2[pos[i]]), QVector3D.dotProduct(
                    p - self._anchor, self._normal), QVector3D(p), "vertex")
                break
        return best

    def _infer_edge_midpoint(self, vp, sx, sy, thr, exclude):
        """A visible fixed midpoint within the normal point-snap radius.

        Read nearby loose and placed edges in world space, excluding the
        cap and staged edges. Spatial prefilters avoid walking every edge
        of a large import. An edge parallel to the push axis still has a
        precise midpoint, even though an arbitrary point along it is not a
        useful distance reference.
        """
        edges = []
        for name in ("_nearby_loose_edges", "_nearby_group_edges"):
            nearby = getattr(vp, name, None)
            if callable(nearby):
                edges.extend(nearby(sx, sy, radius_px=thr))
        hovered = getattr(vp, "_hover_edge", None)
        if hovered is not None:
            edges.append(hovered)
        near = []
        for edge in edges:
            if edge in self._stage_new or getattr(edge, "guide", False):
                continue
            a, b = QVector3D(edge.a), QVector3D(edge.b)
            if (a - b).lengthSquared() < 1e-18:
                continue
            if _key(a) in exclude or _key(b) in exclude:
                # The moving cap's own edges, and the side edges of the
                # solid being pushed (one end on the cap), are no reference
                # — the same as its side faces since #839.
                continue
            point = (a + b) * 0.5
            pixel = vp._world_to_pixel(point)
            if pixel is None:
                continue
            dd = (pixel[0] - sx) ** 2 + (pixel[1] - sy) ** 2
            if dd <= thr * thr:
                near.append((dd, point))
        if not near:
            return None
        # The nearest visible one — the first of equals, as one by one —
        # with the rays of all of them cast at once.
        near.sort(key=lambda t: t[0])
        import numpy as np
        many = getattr(vp, "_occluded_many", None)
        if many is None or len(near) < 2:
            for dd, point in near:
                if not self._reference_hidden(vp, point):
                    return point
            return None
        from views.viewport import _active_cut
        sp = _active_cut(vp.scene)
        hid = many(np.array([(p.x(), p.y(), p.z()) for _d, p in near],
                            dtype=np.float64))
        for (dd, point), h in zip(near, hid):
            if sp is not None and sp.side(point) > 1e-6:
                continue
            if not h:
                return point
        return None

    @staticmethod
    def _borders_base(face, base_keys) -> bool:
        """Whether *face* shares an edge with the face being pushed: its
        walls stretch or shrink with the push, so they are part of the
        operation, not a level to push to (#839, @hamzah1985: pushing a
        box's top inward, the cursor crossing the front wall snapped the
        cap back up to where the wall was). Other faces, however far,
        still engage — the classic "push until level with that face"."""
        for lp in (face.loop, *face.hole_loops):
            n = len(lp)
            for i in range(n):
                if (_key(lp[i].position) in base_keys
                        and _key(lp[(i + 1) % n].position) in base_keys):
                    return True
        return False

    def _infer_guide_line(self, vp, guides, sx, sy, thr):
        """The guide LINE under the cursor, as (point on it, push distance):
        the point of the guide nearest the cursor's ray, taken when it lands
        within the snap threshold on screen. A guide parallel to the push
        axis says nothing about how far to push, so it is skipped."""
        lines = [g for g in guides if getattr(g, "direction", None) is not None]
        to_ray = getattr(vp, "_pixel_to_ray", None)
        if not lines or to_ray is None:
            return None
        origin, direction = to_ray(sx, sy)
        if origin is None or direction is None:
            return None
        best = None
        for g in lines:
            gd = getattr(g, "direction", None)
            if gd is None:
                continue
            if abs(QVector3D.dotProduct(gd, self._normal)) > 0.999:
                continue
            # closest points between the guide line and the cursor ray
            w0 = g.point - origin
            a = QVector3D.dotProduct(gd, gd)
            b = QVector3D.dotProduct(gd, direction)
            c = QVector3D.dotProduct(direction, direction)
            d = QVector3D.dotProduct(gd, w0)
            e = QVector3D.dotProduct(direction, w0)
            den = a * c - b * b
            if abs(den) < 1e-12:
                continue
            s_ = (b * e - c * d) / den
            on = g.point + gd * s_
            pix = vp._world_to_pixel(on)
            if pix is None:
                continue
            dd = (pix[0] - sx) ** 2 + (pix[1] - sy) ** 2
            if dd > thr * thr:
                continue
            dist = QVector3D.dotProduct(on - self._anchor, self._normal)
            if abs(dist) < _MIN_EXTRUDE:
                continue
            if best is None or dd < best[0]:
                best = (dd, QVector3D(on), dist)
        return None if best is None else (best[1], best[2])

    @staticmethod
    def _cap_loop_positions(face) -> list[QVector3D]:
        """Every boundary position of ``face`` — outer loop *and* hole rims.
        The prism-translate path moves all of them (a hole rim left behind
        warps the cap into a non-planar holed face), and reference inference
        excludes all of them from snapping."""
        pts = [QVector3D(v) for v in face.vertices]
        for hole in face.holes:
            pts.extend(QVector3D(v) for v in hole)
        return pts

    @classmethod
    def _outward_normal(cls, face, mesh) -> QVector3D:
        """The normal this drag signs ``extrusion`` along: ``face``'s own, or
        the surface's when the face disagrees with it and nothing else can say.

        The tool's whole sign convention rests on the base pointing OUTWARD —
        the recess rule reads "negative = into the material, so hide the base
        and show an opening". ``orient_outward`` establishes that at drag
        start and is the authority whenever it HAS a volume to test parity
        against, so a closed mesh is left to it untouched. A flat sheet has no
        outward at all, and is left alone too.

        What is left is the OPEN shell, where orient_outward has nothing to
        count and leaves every winding as the draw made it. A face that came
        out wound the other way then points INTO the model, a drag into the
        wall reads as positive, the base is never hidden, and the outer face
        stands there covering the pocket forming behind it: pushing a door
        into Marco's cube looked like nothing was happening while the push
        itself worked (cubo.igz, 2026-08-27 — a door disagreeing with all
        five of its coplanar neighbours).

        There, the coplanar faces across the boundary ARE the surface this
        face was cut out of, so they are what it has to agree with; a majority
        settles it, and no coplanar neighbour at all leaves the normal alone.
        """
        if is_closed(mesh) or _mesh_is_flat(mesh):
            return face.normal()
        return cls._surface_normal(face)

    @staticmethod
    def _surface_normal(face) -> QVector3D:
        """``face``'s normal, turned to agree with its coplanar neighbours —
        the surface it was cut out of. See :meth:`_outward_normal` for when
        this is the right question to ask."""
        n = face.normal().normalized()
        on_loop = {id(v) for v in face.loop}
        agree = disagree = 0
        for v in face.loop:
            for edge in v.edges:
                if id(edge.v0) not in on_loop or id(edge.v1) not in on_loop:
                    continue                      # not a boundary edge
                for other in edge.faces:
                    if other is face:
                        continue
                    d = QVector3D.dotProduct(other.normal().normalized(), n)
                    if abs(d) > 0.999:            # the same plane
                        if d > 0:
                            agree += 1
                        else:
                            disagree += 1
        return -n if disagree > agree else n

    def _classify_base(self, scene) -> tuple[bool, bool]:
        """Classify the base face for previewing.

        Returns ``(attached, prism_cap)``:
        - ``attached`` — every edge is shared (embedded in a surface/solid), so
          an inner face pushed in is a recess (hidden so the pocket shows).
        - ``prism_cap`` — every edge backs onto a *perpendicular* wall, so the
          push is a clean prism extend/shrink and can be previewed by live
          translation (walls deform with the cap, clean both ways).

        Hole rims count as edges of the cap too: a hole edge backing onto a
        coplanar inner panel (a rectangle drawn on a wall) breaks prism_cap —
        translating the cap would leave the panel and rim behind. A hole whose
        rim backs onto perpendicular swept walls (a window tube through the
        slab) keeps the clean translate.
        """
        faces = scene.faces
        kinds = []
        memo: dict = {"mesh": getattr(scene, "mesh", None)}
        for loop in [self.base_face.vertices] + self.base_face.holes:
            n = len(loop)
            kinds.extend(
                classify_push_edge(self.base_face, loop[i], loop[(i + 1) % n],
                                   faces, memo)
                for i in range(n)
            )
        normal = self.base_face.normal()
        attached = all(kind != "free" for kind, _ in kinds)
        # A clean prism-cap translate only applies when every backing wall is
        # *swept* by the push (has an edge along the normal). Otherwise the push
        # is into a cap that would shear — handle that via the extrude path so it
        # adds a box bump instead of dragging the whole cross-section.
        prism_cap = bool(kinds) and all(
            kind == "perp" and nb is not None and _swept_by_push(nb, normal)
            for kind, nb in kinds
        )
        if prism_cap:
            # The translate moves every face carrying a rim position. A face
            # that only touches the rim at a vertex — the next room's corner
            # landing on a wall's edge — shares no edge with the cap, so it
            # isn't a wall the push stretches: dragging its corner skews it.
            # Unless the position only slides along a straight edge of it that
            # runs with the push (a T-point on the host wall's top edge).
            walls = {id(nb) for _, nb in kinds}
            rim = {_key(p) for loop in [self.base_face.vertices]
                   + self.base_face.holes for p in loop}
            # Only a face with a corner on the rim can be dragged: the
            # mesh's mirror names those, the others are not asked.
            prism_cap = not any(
                _corner_dragged(g, rim, normal)
                for g in _faces_with_key(scene, faces, rim, holes=True)
                if g is not self.base_face and id(g) not in walls)
        return attached, prism_cap

    def _commit(self, viewport) -> None:
        viewport.set_hover(None)  # the hovered face is about to be replaced
        self._light_faces = []
        self._light_rings = []
        viewport.set_suppressed_faces(set())
        # A held stage showing this very distance is kept as the result;
        # otherwise drop the live preview and redo it for real.
        cmd = self._staged_command(viewport)
        if cmd is None:
            self._revert_preview(viewport)
        if self.base_face is None or abs(self.extrusion) < _MIN_EXTRUDE:
            self._reset()
            self._spend_keep_mode(viewport)
            viewport.update()
            return
        # One snapshot wraps the edit *and* the watertight stitch: undo is exact,
        # and it is the identical mutation the live preview just showed. A push
        # aimed at a group snapshots that group's mesh instead.
        self._topped_out = False
        self._multi_missed = 0
        if cmd is None:
            run = (self._mutate_many if self._extra_faces
                   else self._mutate_or_top_out)

            def mutate(scene):
                # The command has just copied the mesh as its undo state:
                # the guard's copy of that same model is lent, not retaken.
                target = cmd._target(scene)
                self._lend_guard(target, cmd.before)
                try:
                    run(scene)
                finally:
                    self._guard_loan = None

            cmd = SnapshotMutation(
                mutate,
                mesh=self._group.mesh if self._group is not None else None)
        viewport.history.execute(cmd)
        # The retype window's payload, captured BEFORE _reset clears the drag
        # state (the sign is the direction actually committed — the reduced
        # distance on a top-out). Armed only where a push landed: a refusal
        # left the mesh untouched, so there is nothing to retype.
        last = None
        if self._topped_out:
            viewport.flash_status(tr(
                "Push stopped at {d}: going further would break the "
                "solid", d=fmt_len(abs(self.extrusion))), 4000)
            PushPullTool.last_distance = self.extrusion
            last = self._retype_state(cmd)
        elif self._refused and getattr(self, "_already_there", False):
            pass        # the copy landed on what is already drawn (#955)
        elif self._refused:
            # The guard rolled the push back to keep the solid watertight; tell
            # the user so the no-op isn't silent — long timeout, it's easy to
            # miss and the tool otherwise looks broken.
            viewport.flash_status(
                tr("Push refused: would break the solid (left it unchanged)"),
                6000)
        else:
            PushPullTool.last_distance = self.extrusion  # double-click repeats it
            last = self._retype_state(cmd)
            if self._multi_missed:
                total = len(self._extra_faces) + 1
                viewport.flash_status(tr(
                    "Pushed {done} of {total} faces — the others would "
                    "break the solid", done=total - self._multi_missed,
                    total=total), 6000)
        self._reset()
        self._spend_keep_mode(viewport)
        self._last = last             # arms the retype window, if one opened
        viewport.update()

    def _retype_state(self, cmd) -> dict:
        """The ``_last`` payload: everything a hot retype (on_value, tool
        idle) needs to replay the push _commit is about to finish — the drag
        state _reset clears next line, plus the command to beat on the undo
        stack's top. See the ``_last`` declaration for the window contract."""
        return {
            "cmd": cmd,
            "face": self.base_face,
            "group": self._group,
            "keep_base": self._keep_base,
            "prism_cap": self._prism_cap,
            # _normal can be None on a directly-driven commit (tests); the
            # replay falls back to the face's own, exactly as the original.
            "normal": (None if self._normal is None
                       else QVector3D(self._normal)),
            "cap_positions": list(self._cap_positions),
            "pre_oriented": self._drag_pre_oriented,
            "limit_in": self._limit_in,
            "sign": 1.0 if self.extrusion >= 0.0 else -1.0,
            "extras": list(self._extra_faces),
            "extra_normals": list(self._extra_normals),
        }

    @staticmethod
    def _selected_faces(scene) -> list:
        """The selected Faces of the loose mesh."""
        return [f for f in scene.selection
                if isinstance(f, MeshFace) and f in scene.mesh.faces]

    def _take_extras(self, face, scene) -> None:
        """A drag starting on one of two or more selected faces takes the
        others along; on any other face it is the ordinary single push.

        The selection is read HERE, at every drag's start, not kept from the
        activation: the pushed caps stay selected, and pushing the same
        faces again moved only the one under the cursor."""
        self._extra_attached = None
        faces = self._selected_faces(scene)
        if len(faces) < 2 or not any(f is face for f in faces):
            self._extra_faces, self._extra_normals = [], []
            return
        mesh = scene.mesh
        # In the mesh's order, not the selection's (a set): when the faces
        # meet, which goes first decides the result.
        place = {id(f): i for i, f in enumerate(mesh.faces)}
        faces.sort(key=lambda f: place.get(id(f), 0))
        self._extra_faces = [f for f in faces if f is not face]
        # The same as orienting them one by one, but the component is read
        # once, not once per face: 100 faces of a 16 000-face group took
        # 21 s on the click (0.6.3 modelling test, 20-11).
        orient_outward_each(mesh, self._extra_faces)
        self._extra_normals = [self._outward_normal(f, mesh)
                               for f in self._extra_faces]

    #: The drag state that belongs to ONE base face: _mutate_many swaps it
    #: per face and hands the base face's back.
    _FACE_STATE = ("base_face", "_normal", "_anchor", "_attached",
                   "_prism_cap", "_cap_positions", "_limit_in",
                   "_drag_pre_oriented", "_refused", "_topped_out",
                   "extrusion")

    def _mutate_many(self, scene) -> None:
        """A multi-face push, inside the commit's one SnapshotMutation: the
        base face first, then each other face the same signed distance along
        its OWN outward normal — every one through the single-face pipeline,
        guard included. A face the guard refuses, or that cannot go the whole
        distance, is left as it
        was and counted in ``_multi_missed``; only when ALL are refused is
        the push itself refused. A face an earlier push rebuilt (a
        neighbour) is found again by its outline."""
        wanted = self.extrusion
        self._mutate_or_top_out(scene)
        lead = {k: getattr(self, k) for k in self._FACE_STATE}
        missed = 1 if self._refused else 0
        mesh = scene.mesh
        shapes = [_face_shape(f) for f in self._extra_faces]
        for face, shape in zip(self._extra_faces, shapes):
            if face not in mesh.faces:
                face = next((f for f in mesh.faces
                             if _face_shape(f) == shape), None)
            if face is None:
                missed += 1
                continue
            orient_outward(mesh, only=(face,))
            self.base_face = face
            self._drag_pre_oriented = True
            self._anchor = face.centroid()
            self._normal = self._outward_normal(face, mesh)
            self._attached, self._prism_cap = self._classify_base(scene)
            self._cap_positions = self._cap_loop_positions(face)
            self.extrusion = wanted
            self._compute_inward_limit(scene)
            self._clamp_extrusion()
            # Only the whole distance, or nothing. The drag showed the
            # base face's own limit and no other: a face that can go only
            # part of the way — its solid thinner than the push, or made
            # thinner by a face pushed just before it — used to go as far
            # as it could without a word, which took a thin slab away
            # entirely and flattened a box pushed from both ends. It is
            # left as it was and counted with the refused ones.
            if abs(self.extrusion - wanted) > _MIN_EXTRUDE:
                missed += 1
                continue
            before = mesh.capture_state()
            self._lend_guard(mesh, before)
            try:
                self._mutate_or_top_out(scene)
            finally:
                self._guard_loan = None
            if self._topped_out and not self._refused:
                mesh.restore_state(before)      # stopped short: same rule
                self._refused = True
            if self._refused:
                missed += 1
        for k, v in lead.items():
            setattr(self, k, v)
        total = len(self._extra_faces) + 1
        self._refused = missed == total
        # A partial top-out has no single distance to report: the count
        # says it instead.
        self._topped_out = False
        self.extrusion = wanted
        self._multi_missed = 0 if self._refused else missed

    #: ``(mesh, snapshot, serial)``: a copy of ``mesh`` a caller of
    #: :meth:`_mutate` took an instant ago and still holds — the command's
    #: undo state, or a multi-face push's per-face one. The guard uses it
    #: instead of copying the same model again (a commit on a 10 000-face
    #: mesh spent a fifth of its time on those copies). Lent for ONE use and
    #: only while the mesh still stands at the serial it was copied at.
    _guard_loan = None

    def _lend_guard(self, mesh, snapshot) -> None:
        self._guard_loan = (None if snapshot is None else
                            (mesh, snapshot, mesh._mut_serial))

    def _take_guard_loan(self, mesh):
        loan, self._guard_loan = self._guard_loan, None
        if (loan is None or loan[0] is not mesh
                or loan[2] != mesh._mut_serial):
            return None
        return loan[1]

    #: How many halvings the commit tries when the guard refuses the distance
    #: the user dragged to. Each costs a full pipeline run, so this buys a
    #: reachable height for about a second in the worst case — only ever spent
    #: on a push that would otherwise do nothing at all.
    _CLAMP_TRIES = 6

    def _mutate_or_top_out(self, scene) -> None:
        """Commit the push; if the guard refuses the dragged distance, commit
        the furthest one it accepts instead.

        A flush landing the rebuild digests — an annulus pushed exactly level
        with an already-raised neighbour — is refused, and refusing outright
        would leave the user's drag doing nothing. The live preview used to
        carry this: it re-ran the pipeline per mouse-move and remembered the
        last distance that worked. Now that the drag no longer re-runs the
        pipeline per frame there is no such record, so the search happens
        here, where it is paid once and only on a push that was going to be a
        no-op. Bisection finds a closer height than the old sampling did — it
        converges on the true limit rather than on wherever the cursor
        happened to be."""
        self._already_there = False
        self._mutate(scene)
        if not self._refused or self._already_there:
            return
        target = self._target_mesh(scene)
        wanted = self.extrusion
        lo, hi = 0.0, 1.0          # fractions of the dragged distance
        best = None
        for _ in range(self._CLAMP_TRIES):
            mid = (lo + hi) / 2.0
            snap = target.capture_state()
            self.extrusion = wanted * mid
            self._mutate(scene)
            if self._refused or abs(self.extrusion) < _MIN_EXTRUDE:
                target.restore_state(snap)
                hi = mid
            else:
                best = self.extrusion
                target.restore_state(snap)
                lo = mid
        if best is None:
            self.extrusion = wanted
            self._refused = True
            return
        self.extrusion = best
        self._mutate(scene)
        self._topped_out = True

    def _mutate(self, scene, preview: bool = False) -> None:
        """Apply the push and stitch watertight, with a **BIM-grade refusal
        guard**: a push on a closed solid must leave a closed solid (or collapse
        it flat). If the operation would leave the mesh cracked — an ill-defined
        push *through* an interior partition, a hole rim detached from a column
        anchored to it, a degenerate collapse — the result is **refused**: the
        solid is restored untouched rather than committing a non-watertight mesh
        that would poison volume/area takeoff and IFC/STL export. A surface
        modeler commits the mess; a solid modeler feeding a quantity engine
        must not.

        The guard only fires on a mesh that *was* a valid closed solid; a flat
        sheet (a recess in a surface, the first flat→solid extrude) legitimately
        opens, so it is never guarded."""
        self._refused = False
        target = self._target_scene(scene)
        mesh = target.mesh
        before_edges = set(mesh.edges)
        # Pushing a tagged face EXTENDS its BIM object: the walls and cap the
        # extrusion creates join the base's tag (thickening a tagged slab, or
        # raising a wall from a rect the active class stamped, yields a fully
        # tagged solid). Capture before the mutation — the base is consumed.
        base_tag = None
        base_paint = None
        base_layer = None
        if self.base_face is not None:
            t = self.base_face.attrs.get("ifc")
            if t:
                base_tag = dict(t)
            base_paint = _paint_of(self.base_face)
            base_layer = self.base_face.attrs.get("layer")
            if base_layer:
                # Every loop: a frame's inner walls stand on its hole.
                layer_rim = _position_keys(
                    v.position for loop in (self.base_face.loop,
                                            *self.base_face.hole_loops)
                    for v in loop)
        before_verts = ({id(v) for v in mesh.vertices}
                        if base_tag is not None or base_paint or base_layer
                        else None)
        curve_runs = (self._curve_runs(mesh, self.base_face)
                      if self.base_face is not None else [])
        # A polygon's prism keeps hard sides (#1547): the positions of the
        # base's polygon runs, and where the push takes them.
        poly_keys = self._polygon_keys(curve_runs)
        base_rim = (_position_keys(self.base_face.vertices)
                    if self.base_face is not None else None)
        loan = self._take_guard_loan(mesh)
        guard = ((loan if loan is not None else mesh.capture_state())
                 if is_closed(mesh) and not _mesh_is_flat(mesh) else None)
        fp_before = self._mesh_fingerprint(mesh) if guard is not None else None
        self._cracks_before = None
        self._mutate_inner(scene, preview)
        if guard is not None and not is_closed(mesh) and base_rim:
            _close_uncovered_hole(mesh, base_rim)
        if guard is not None and not is_closed(mesh):
            _drop_stranded_partitions(mesh)
        if guard is not None and not (is_closed(mesh) or _mesh_is_flat(mesh)):
            mesh.restore_state(guard)
            self._refused = True
            return
        if (guard is not None and not preview
                and self._cracks_before == 0
                and _boundary_cracks(mesh) > 0):
            # Closed, but not sound: a partition left standing where the
            # boundary needed a face (or a boundary face doubled up), so
            # some edge has an odd number of boundary faces. Every
            # edge has two faces or more, so is_closed can't see it, and
            # committing it skewed the volume and broke the pushes after.
            # Only a solid that was sound is held to it: a raised frame
            # whose opening is closed by the flat faces still lying on its
            # base plane already has an odd edge all round the opening, and
            # how many there are says nothing about the push — a ring
            # pushed up there moves them (6 → 8) and was refused (#1853).
            mesh.restore_state(guard)
            self._refused = True
            return
        if (fp_before is not None and abs(self.extrusion) >= _MIN_EXTRUDE
                and self._mesh_fingerprint(mesh) == fp_before):
            # The rebuild digested the push back to the starting state (the
            # known holed-face-between-levels class): geometrically a no-op.
            # A COPY (Ctrl) that lands on a face already there — a box whose
            # inner face already sits in the wall's plane, the copy pushed to
            # that wall (#955) — is not a broken push. The reference lands
            # the copy on it and the two cancel: the partition goes, the box
            # joins the wall. Before, the commit took "nothing changed" for a
            # refusal and retried shorter, leaving a 1 cm strip.
            if self._keep_base and self._dissolve_landed_partition(mesh,
                                                                   guard):
                self._already_there = False
            else:
                # Flag it so the commit tells the user instead of failing
                # silently — unless it is a copy, which is just already there.
                self._refused = True
                self._already_there = bool(self._keep_base)
                return
        self._soften_curve_facets(mesh, before_edges, poly_keys)
        self._tag_moved_curves(mesh, curve_runs)
        if base_tag is not None or base_paint or base_layer:
            # Only faces carrying at least one vertex this push created — the
            # extrusion's own walls/cap. Rebuilt neighbours (an untagged floor
            # plane re-emitted over its OLD vertices) are never touched, and a
            # face that already carries a tag (or its own paint) keeps it. Runs
            # inside the commit's SnapshotMutation (and the reverted preview),
            # so undo is exact.
            #
            # Reached FROM the new vertices instead of by scanning the model:
            # a face is fresh exactly when it holds one, so the pass costs the
            # push rather than the mesh.
            fresh: set = set()
            for v in mesh.vertices:
                if id(v) not in before_verts:
                    fresh.update(v.faces())
            for f in fresh:
                if base_tag is not None and not f.attrs.get("ifc"):
                    f.attrs["ifc"] = dict(base_tag)
                if base_paint and not any(k in f.attrs for k in PAINT_KEYS):
                    f.attrs.update(base_paint)
                if base_layer:
                    self._inherit_layer(mesh, f, base_layer, before_verts,
                                        layer_rim)

    @staticmethod
    def _inherit_layer(mesh, face, layer, before_verts, rim) -> None:
        """Put a wall the push raised, and its new edges, on the base's
        layer (#1971). A wall stands on the base's rim; a neighbour the push
        only stretched also has old corners off it, and keeps its layer, as
        does anything that already carries one."""
        loops = (face.loop, *face.hole_loops)
        old = [v.position for loop in loops for v in loop
               if id(v) in before_verts]
        if face.attrs.get("layer") or not _position_keys(old) <= rim:
            return
        face.attrs["layer"] = layer
        for loop in loops:
            for a, b in zip(loop, loop[1:] + loop[:1]):
                if id(a) in before_verts and id(b) in before_verts:
                    continue
                e = mesh.find_edge(a, b)
                if e is not None and e.layer is None:
                    e.layer = layer

    @staticmethod
    def _curve_runs(mesh, face) -> list:
        """The base's curves as runs of positions: each stretch of its loops
        whose edges share one curve id (a circle is one closed run, a
        rounded rectangle four open ones). Read before the push."""
        runs = []
        for loop in (face.loop, *face.hole_loops):
            n = len(loop)
            if n < 2:
                continue
            ids = []
            poly: dict = {}
            for i in range(n):
                e = mesh.find_edge(loop[i], loop[(i + 1) % n])
                cid = getattr(e, "curve", None) if e is not None else None
                ids.append(cid)
                if cid is not None and getattr(e, "polygon", False):
                    poly[cid] = True
            if ids[0] is not None and all(c == ids[0] for c in ids):
                runs.append(([QVector3D(v.position) for v in loop], True,
                             poly.get(ids[0], False)))
                continue
            start = next((i for i in range(n) if ids[i] != ids[i - 1]), None)
            if start is None:
                continue
            i = start
            for _ in range(n):
                if ids[i] is not None and ids[i] != ids[i - 1]:
                    pts = [QVector3D(loop[i].position)]
                    j = i
                    while ids[j] == ids[i] and len(pts) <= n:
                        j = (j + 1) % n
                        pts.append(QVector3D(loop[j].position))
                    runs.append((pts, False, poly.get(ids[i], False)))
                i = (i + 1) % n
        return runs

    def _tag_moved_curves(self, mesh, runs) -> None:
        """The base's curves, carried to the moved cap: the ring a pushed
        circle leaves on top is a curve again, one click selects it all
        (#626). Only the cap's own edges are looked up -- the cost is the
        curve's, not the model's."""
        if not runs or self._normal is None:
            return
        shift = self._normal * self.extrusion
        for pts, closed, polygon in runs:
            moved = [mesh.vertex_at(p + shift) for p in pts]
            if any(v is None for v in moved):
                continue
            pairs = list(zip(moved, moved[1:]))
            if closed:
                pairs.append((moved[-1], moved[0]))
            edges = [mesh.find_edge(a, b) for a, b in pairs]
            if any(e is None or e.curve is not None for e in edges):
                continue
            cid = Mesh.next_curve_id()
            for e in edges:
                e.curve = cid
                e.polygon = polygon

    def _dissolve_landed_partition(self, mesh, guard) -> bool:
        """A copy push came back as the model it started from: its cap fell
        on a face already there. Remove that face when it is an inner
        partition — the solid stays closed and sound without it — and say
        whether it did (#955). Otherwise the mesh is left as it was."""
        if self._normal is None or not self._cap_positions:
            return False
        shift = self._normal.normalized() * self.extrusion
        keys = {_key(p + shift) for p in self._cap_positions}
        landed = [f for f in mesh.faces
                  if not f.hole_loops and len(f.loop) == len(keys)
                  and {_key(v.position) for v in f.loop} == keys]
        if len(landed) != 1:
            return False
        cracks = _boundary_cracks(mesh)
        mesh.remove_face(landed[0])
        if is_closed(mesh) and _boundary_cracks(mesh) <= cracks:
            return True
        mesh.restore_state(guard)
        return False

    def _polygon_keys(self, runs) -> set:
        """Grid keys of the base's polygon runs and of where the push moves
        them: a new edge with both ends among them is a polygon prism's
        side, which stays hard (#1547). Empty for a circle or a plain face —
        the usual case costs nothing."""
        keys: set = set()
        if not runs or self._normal is None:
            return keys
        shift = self._normal * self.extrusion
        for pts, _closed, polygon in runs:
            if not polygon:
                continue
            for p in pts:
                keys.add(_key(p))
                keys.add(_key(p + shift))
        return keys

    @staticmethod
    def _mesh_fingerprint(mesh):
        """Cheap canonical state: counts + the sorted vertex grid keys. Enough
        to detect 'the push dissolved itself back to the original solid'."""
        from core import mesh_mirror
        keys = mesh_mirror.sorted_keys(mesh)
        if keys is None:
            keys = tuple(sorted(_key(v.position) for v in mesh.vertices))
        return (len(mesh.faces), len(mesh.edges), keys)

    # The dihedral above which a swept seam reads as a *curve* facet (a
    # cylinder's side) rather than a real corner. cos(31.8°): a 24-side circle
    # (15° steps) softens, a hexagon/octagon (≥45°) keeps its visible edges.
    _CURVE_FACET_COS = 0.85

    def _soften_curve_facets(self, mesh, before_edges, poly_keys=()) -> None:
        """Hide the *new* edges between two faces that meet at a shallow dihedral
        — the vertical facet seams of a swept curve — so a pushed circle reads as
        a smooth cylinder while its circle outline (and a polygon's flat sides,
        which meet at a real angle) stay visible. Topology-free: only the render
        flag changes. A polygon's sides (``poly_keys``, #1547) stay hard:
        a 12-sided prism meets at 30°, under the threshold, and read as a
        cylinder."""
        for e in mesh.edges:
            if e in before_edges or e.soft or len(e.faces) != 2:
                continue
            if poly_keys and _key(e.a) in poly_keys and _key(e.b) in poly_keys:
                continue
            d = QVector3D.dotProduct(e.faces[0].normal().normalized(),
                                     e.faces[1].normal().normalized())
            if self._CURVE_FACET_COS < d < 0.99995:
                e.soft = True

    def _mutate_inner(self, scene, preview: bool = False) -> None:
        """Apply the push to the target mesh (the scene's, or the locked
        group's) and stitch it watertight. Shared by the committed edit
        (wrapped in :class:`SnapshotMutation`) and the live preview, so the
        drag renders exactly what will commit."""
        scene = self._target_scene(scene)
        face = self.base_face
        d = self.extrusion
        # Keep the moved face's outline as a selectable division when it
        # becomes flush with a neighbour. Snapshot positions before either
        # translation or extrusion replaces the face and its vertices.
        normal = self._normal if self._normal is not None else face.normal()
        shift = normal * d
        cap_rim = []
        for loop in (face.loop, *face.hole_loops):
            for i in range(len(loop)):
                cap_rim.append((loop[i].position + shift,
                                loop[(i + 1) % len(loop)].position + shift))

        # A prism cap is exactly a translation of the cap along its normal; the
        # walls follow through shared vertices. Then repair connectivity
        # (welds, T-junctions, collinear) — no coplanar-merge, nothing new is
        # added. Ctrl ("push/pull a copy") must not translate: it stacks a new
        # segment, so it takes the extrude path below with the base kept.
        if (self._prism_cap and not self._keep_base
                and not self._cap_passes_a_wall_vertex(scene, face, d)):
            normal = self._normal if self._normal is not None else face.normal()
            drawn = self._drawn_divisions(scene.mesh, normal * d)
            translate_points(scene, {_key(p) for p in self._cap_positions},
                             normal * d)
            seed = list(self._cap_positions) + [p + normal * d
                                                for p in self._cap_positions]
            seedkeys = {_key(p) for p in seed}
            run_stitch(scene.mesh, seedkeys, set(), coplanar_merge=False)
            # A shrink can land the cap flush on a coplanar neighbour — a bump
            # pushed back level with its host wall, or a side flank pushed
            # clear across the bump onto the opposite flank. The weld may then
            # consume the pushed face itself (the coincident pair must vanish,
            # not survive as a zero-thickness fin), so the cleanup can't hinge
            # on it: run the same fixpoint plane rebuild as the extrude path
            # over every face the translation touched.
            if not _mesh_is_flat(scene.mesh):
                fresh = {f for f in _faces_with_key(scene, scene.mesh.faces,
                                                    seedkeys)
                         if any(_key(v) in seedkeys for v in f.vertices)}
                self._rebuild_planes_fixpoint(scene.mesh, fresh, seedkeys,
                                              removing=d < 0,
                                              keep_edges=cap_rim,
                                              drawn=drawn)
            else:
                # A full collapse flattened the solid. The cap may have landed
                # on a *subdivided* base (hole-bearing cycles never dedupe as
                # identical): it is now a redundant mother over the
                # subdivision — exactly what the flat-drawing heal removes.
                heal_overlapping_faces(scene.mesh)
            # Deferred during drag PREVIEW frames, same as the extrude path
            # below: the state is discarded next frame and the shading is
            # winding-proof, so a parity pass per mouse move only added lag
            # (~10 s/frame on an imported 3k-face barbecue). The commit runs
            # it for real.
            if not preview:
                orient_outward(scene.mesh, only=self._touched_faces(
                    scene.mesh, seedkeys))
            return

        # Establish the outward invariant *up front* instead of trusting history:
        # hand-built or loaded meshes can arrive with mixed winding, and every
        # downstream decision (the wall quads' deterministic winding, the
        # per-plane rebuild's material-side classification) reads face normals.
        # If the base face flips, the drag distance flips with it so the push
        # still goes where the user dragged.
        #
        # PERF: on an OPEN mesh orient never flips a face — it only marks
        # interior partitions for the volumetric rebuild's parity queries — so
        # for open meshes the (expensive) pass is deferred until we know the
        # push takes the solid path at all; a pure sheet push skips it. The
        # per-drag flag skips repeating it every preview frame (the preview
        # snapshot preserves the oriented state). Re-orienting the eye model
        # each frame made the drag lag at ~4 fps.
        entry_closed = is_closed(scene.mesh)
        # ``d`` is signed along the normal the DRAG used, which is the base's
        # surface normal (see _surface_normal) — not necessarily the winding
        # the face carries. Reconcile the two, the same way this already
        # reconciles a face orient_outward flips underneath it: on an open
        # shell the two disagree, and taking the face's word for it swept the
        # push the wrong way, so a door previewed going IN and came out going
        # OUT at the commit (Marco, 2026-08-27).
        pre_normal = (self._normal if self._normal is not None
                      else face.normal())
        if entry_closed and not self._drag_pre_oriented:
            orient_outward(scene.mesh, only=(face,))
        if entry_closed and not preview:
            # Counted once the partitions are marked: _mutate compares.
            self._cracks_before = _boundary_cracks(scene.mesh)
        normal = face.normal()
        if QVector3D.dotProduct(normal, pre_normal) < 0:
            d = -d
        allverts = LoopPoints(v.position for v in scene.mesh.vertices)
        # Split the base loop at any existing vertex sitting on one of its edges
        # (a T-junction where the host wall ends and an earlier overhang's floor
        # begins) so each sub-edge is carried by one face and classifies right.
        base = refine_loop_with_points(face.vertices, allverts)
        top = [v + normal * d for v in base]
        # A face with holes (an offset ring — the wall footprint) extrudes its
        # holes too: the inner walls rise and the cap keeps the opening, so a
        # ring lifts as walls-with-thickness, not the whole footprint.
        base_holes = [refine_loop_with_points(h, allverts) for h in face.holes]
        top_holes = [[v + normal * d for v in h] for h in base_holes]
        count = len(base)
        faces = scene.faces
        memo: dict = {"mesh": getattr(scene, "mesh", None)}
        kinds = [
            classify_push_edge(face, base[i], base[(i + 1) % count], faces,
                               memo)
            for i in range(count)
        ]
        # Ctrl ("push/pull a copy") forces the free-extrusion semantics: the
        # base face stays in place as a slab division and no through-hole is
        # punched — the stacked segment and its belt of edges are the point,
        # the classic behaviour. The solid rebuild still runs: the kept base /
        # inward cap are interior partitions the rebuild preserves, the belt
        # survives as crease boundaries (``keep_keys``), and an inward stack's
        # tube quads dissolve into the boundary faces they overlap instead of
        # festering as opposite-winding coincident pairs that corrupt later
        # parity queries.
        attached_any = all(kind != "free" for kind, _ in kinds)
        attached = attached_any and not self._keep_base
        through = self._find_through_face(face, d, faces) if attached else None
        # "Solid" must be a property of the REGION being pushed, not just the
        # whole mesh: a flat drawing with a box standing elsewhere is 'not
        # flat', but pushing one of the drawing's sheet regions must take the
        # sheet path — the volumetric plane rebuild reads an open sheet's
        # regions as phantoms and deletes the neighbours (xc.igz: pushing a
        # circle∩square lens made the rest of the drawing disappear). A base
        # whose rim (outer + hole loops) backs onto ONLY coplanar faces and
        # whose connected component has open edges is pure sheet; any
        # perpendicular backing (a room raised from the plan, a corner step's
        # walls — matched even across unsplit T-junction edges, which is why
        # this reads ``kinds`` and not raw edge sharing) keeps the solid
        # pipeline.
        sheet_fast = (not entry_closed
                      and all(kind == "coplanar" for kind, _ in kinds))
        if sheet_fast:
            for h in base_holes:
                m = len(h)
                if any(classify_push_edge(face, h[i], h[(i + 1) % m],
                                          faces, memo)[0] != "coplanar"
                       for i in range(m)):
                    sheet_fast = False
                    break
        if sheet_fast and _component_is_closed(scene.mesh, face):
            sheet_fast = False
        was_solid = not _mesh_is_flat(scene.mesh) and not sheet_fast
        if was_solid and not entry_closed and not self._drag_pre_oriented:
            # Open mixed mesh taking the solid path: mark interior partitions
            # for the rebuild's parity (orient never flips faces here).
            orient_outward(scene.mesh, only=(face,))

        before = set(scene.mesh.faces)
        self._cap_cmd = None
        landed: list = []
        base_attrs = dict(face.attrs)
        if through is None and not attached_any and self._sweeps_a_free_sheet(
                face, base, base_holes, faces):
            # A sheet swept free has no outside to orient against until it is
            # a block, and when it shares an edge with another sheet the block
            # is part of an open piece the orientation pass leaves alone: the
            # base stayed facing into the new block (#550). Wound outward by
            # construction instead — the base faces away from the sweep, the
            # cap and the sides along it.
            if d > 0:
                turn_face_over(face)
            else:
                base.reverse()
                top.reverse()
                for lp in (*base_holes, *top_holes):
                    lp.reverse()
        landed = ([] if (through is not None or attached_any
                         or self._keep_base)
                  else self._landing_hole_walls(scene.mesh, face, base_holes,
                                                normal * d))
        if through is not None:
            commands = self._through_commands(face, base, through,
                                              base_holes, faces)
        else:
            commands = self._extrude_commands(
                face, base, top, base_holes, top_holes, count, attached,
                landed=landed
            )
        for cmd in commands:
            cmd.do(scene)
        if landed and QVector3D.dotProduct(face.normal(), normal * d) > 0:
            # The base stays as the floor of what was raised, facing away.
            turn_face_over(face)
        if (base_attrs and self._cap_cmd is not None
                and self._cap_cmd.face in scene.mesh.faces):
            # The moved cap continues the (consumed) base: same attrs.
            self._cap_cmd.face.attrs = dict(base_attrs)
        far = getattr(self, "_far_cmd", None)
        self._far_cmd = None
        if far is not None and far[1] and far[0].face in scene.mesh.faces:
            far[0].face.attrs = dict(far[1])
        new_faces = set(scene.mesh.faces) - before
        if self._keep_base and attached_any and d < 0:
            # The Ctrl-stack grows *into* the solid: its cap is a deliberate
            # interior division (the inward counterpart of the kept base), not
            # a boundary declaration — mark it so the rebuild preserves it.
            for f in new_faces:
                fn = f.normal().normalized()
                if (abs(QVector3D.dotProduct(fn, normal)) > 0.999
                        and abs(QVector3D.dotProduct(
                            f.centroid() - top[0], normal)) < 1e-4):
                    f.interior = True
        seed = list(base) + list(top)
        for hb, ht in zip(base_holes, top_holes):
            seed += list(hb) + list(ht)
        seedkeys = {_key(p) for p in seed}
        # On a solid, the naive extrude's seams and overlaps are dissolved by the
        # deterministic per-plane rebuild below, so the winding-tolerant coplanar
        # merge (phase 3) stays off. On raw/open geometry (a flat sheet) there is
        # no "outside" to classify against, so the merge still applies there.
        solid = attached_any and was_solid
        # On solids the identical-cycle dedupe waits for the rebuild: a flush
        # collapse's sweep quad lands identical to the face it annihilates
        # with, and only the volumetric classification can tell "keep one"
        # (shared wall) from "drop both" (emptied region).
        # A cap landed on a plateau's rim stays a face of its own: merging
        # it with the plateau's top dropped every hole of the union.
        run_stitch(scene.mesh, seedkeys, new_faces,
                   coplanar_merge=(not solid and not self._keep_base
                                   and not landed),
                   dedupe=not solid)
        if solid:
            self._rebuild_planes_fixpoint(scene.mesh, set(new_faces), seedkeys,
                                          keep_mode=self._keep_base,
                                          removing=d < 0,
                                          keep_edges=cap_rim)
        # Give any closed solid a consistent outward orientation — every face's
        # normal pointing out. The extrude can otherwise commit a closed solid
        # wound inconsistently (a flipped cap, or the base of a first flat→solid
        # extrude), invisible until you push that face and it extrudes *inward*.
        # PERF: deferred during drag PREVIEW frames — the state is discarded
        # next frame and the face shading is winding-proof (abs), so paying a
        # parity pass per mouse move only made the drag lag; the commit runs
        # it for real. A sheet-path push whose result is still open has
        # nothing to orient either way (open meshes never flip; interior
        # marking is recomputed by the next solid op). What counts is the
        # pushed solid, not the whole mesh: an open piece elsewhere left a
        # new box with its base reversed (#230).
        if not preview:
            touched = self._touched_faces(scene.mesh, seedkeys)
            if (not sheet_fast or is_closed(scene.mesh)
                    or (touched and _component_is_closed(scene.mesh,
                                                         touched[0]))):
                orient_outward(scene.mesh, only=touched)

    def _drawn_divisions(self, mesh, shift) -> list:
        """The lines the user drew on the walls the slide stretches: edges
        that already part two faces of one plane, as position pairs where
        the slide leaves them. Every face the slide touches is handed to the
        plane rebuild, whose union would dissolve these as the push's own
        seams; they are the user's and stay (#1213)."""
        cap = {_key(p) for p in self._cap_positions}
        touched = set()
        from core import mesh_mirror
        near = mesh_mirror.vertices_near_keys(mesh, cap)
        for v in (mesh.vertices if near is None else near):
            if _key(v.position) in cap:
                for e in v.edges:
                    touched.update(e.faces)
        seen, out = set(), []
        for f in touched:
            for lp in (f.loop, *f.hole_loops):
                for v in lp:
                    for g in v.edges:
                        if id(g) in seen or len(g.faces) < 2:
                            continue
                        seen.add(id(g))
                        n0 = g.faces[0].normal()
                        if not all(_faces_coplanar(n0, h.normal())
                                   for h in g.faces[1:]):
                            continue
                        a, b = g.v0.position, g.v1.position
                        out.append((QVector3D(a + shift if _key(a) in cap
                                              else a),
                                    QVector3D(b + shift if _key(b) in cap
                                              else b)))
        return out

    def _cap_passes_a_wall_vertex(self, scene, face, d: float) -> bool:
        """Whether shrinking the prism cap by ``d`` carries it past a vertex
        partway up one of its walls — the next room's corner sitting on the
        wall. The translate leaves that vertex where it is, so the wall would
        fold into a spike around it (or a zero-area sliver at a full
        collapse); the extrude path cuts the wall instead."""
        if d >= 0:
            return False
        normal = self._normal if self._normal is not None else face.normal()
        rim = {_key(p) for p in self._cap_positions}
        origin = self._cap_positions[0] if self._cap_positions else None
        if origin is None:
            return False
        walls = []
        for g in scene.mesh.faces:
            if g is face or not any(_key(v) in rim for v in g.vertices):
                continue
            walls.append([QVector3D.dotProduct(origin - v, normal)
                          for v in g.vertices if _key(v) not in rim])
        depths = [t for w in walls for t in w]
        if not depths:
            return False
        far = max(depths)
        if any(1e-6 < t < far - 1e-6 and t < -d + 1e-6 for t in depths):
            return True
        # A full collapse folds each wall onto its far edge. A wall whose far
        # edge carries a third vertex (that corner again) folds into a
        # zero-area sliver instead of vanishing.
        return -d > far - 1e-6 and any(
            sum(1 for t in w if t > far - 1e-6) > 2 for w in walls)

    @staticmethod
    def _sweeps_a_free_sheet(face, base, base_holes, faces) -> bool:
        """Whether ``face`` is a sheet whose whole rim — outline and holes —
        borders only other sheets on its plane or nothing at all: no face off
        its plane (a room's wall beside it) stands on any rim edge."""
        normal = face.normal()
        off_plane = [g for g in faces if g is not face
                     and not _faces_coplanar(normal, g.normal())]
        if not off_plane:
            return True
        # A rim segment lies on an edge of ``g`` only inside ``g``'s box
        # (grown by the on-segment tolerance): the faces whose box misses
        # both of its ends are not asked. Same answer; a ring of 96 sides
        # among its neighbours' walls asked every wall about every side,
        # 0,4 s on letting go (Marco, 18-12).
        import numpy as np
        boxes = np.empty((len(off_plane), 6))
        for k, g in enumerate(off_plane):
            xs = [(p.x(), p.y(), p.z()) for lp in (g.vertices, *g.holes)
                  for p in lp]
            arr = np.asarray(xs, dtype=float)
            boxes[k, :3] = arr.min(axis=0)
            boxes[k, 3:] = arr.max(axis=0)
        span = float(np.abs(boxes).max())
        pad = 4.0 * _SPLIT_TOLERANCE + 1e-6 * span
        lo = boxes[:, :3] - pad
        hi = boxes[:, 3:] + pad
        for lp in (base, *base_holes):
            m = len(lp)
            for i in range(m):
                a, b = lp[i], lp[(i + 1) % m]
                pa = np.array((a.x(), a.y(), a.z()))
                pb = np.array((b.x(), b.y(), b.z()))
                near = np.nonzero(((lo <= pa) & (pa <= hi)
                                   & (lo <= pb) & (pb <= hi)).all(axis=1))[0]
                if any(_segment_on_face_boundary(a, b, off_plane[k])
                       for k in near):
                    return False
        return True

    @staticmethod
    def _touched_faces(mesh, seedkeys: set):
        """The faces carrying one of the operation's seed positions — the
        entry point into the solid(s) it edited, for scoping the orientation
        pass to those components. ``None`` (meaning "the whole mesh") when the
        op left none, so a collapse can never silently skip orientation."""
        from core.topology import _key
        # A corner's key once per vertex, the loop read in place: the list
        # of positions and a generator per face were most of this scan.
        keys: dict = {}
        hit = []
        from core import mesh_mirror
        near = mesh_mirror.faces_near_keys(mesh, seedkeys)
        for f in (mesh.faces if near is None else near):
            for v in f.loop:
                k = keys.get(id(v))
                if k is None:
                    k = keys[id(v)] = (_key(v.position), v)
                if k[0] in seedkeys:
                    hit.append(f)
                    break
        return hit or None

    @staticmethod
    def _rebuild_planes_fixpoint(mesh, fresh: set, seedkeys: set,
                                 keep_mode: bool = False,
                                 removing: bool = True,
                                 keep_edges=(), drawn=()) -> None:
        """Deterministic root-fix (path C): recompute each touched plane's
        faces from its edges — the planar arrangement finds every region,
        winding-classification keeps the ones inside the solid and drops
        phantoms outside, and the union dissolves coplanar seams. Seam planes
        (a fresh face coplanar-adjacent to another) cover the strip stacked on
        a wall and the quad overlapping a wall to be notched; crack planes
        cover anything a nested push left unfaced. Shared by the extrude path
        and the prism-translate path (whose flush landings need the same
        volumetric resolution).

        Rebuilt to a **fixpoint**: a plane's classification reads the current
        mesh, so a plane rebuilt while a neighbour still carries its dirty
        phantom can come out wrong — which made the result depend on iteration
        order (set order = the Python hash seed). Treating the faces a rebuild
        adds as fresh re-flags the affected planes next round, and
        ``apply_rebuild`` returning False on a stable plane makes the loop
        terminate. Plane keys are sorted, so the whole pass is
        order-deterministic. No case tree."""
        # The push's own rims, captured by *position* before any rebuild (the
        # objects die as rounds consolidate them): plane edges lying on none
        # of these are the user's hand-drawn subdivisions and survive the
        # union (A.4); edges on them are the op's seams and may dissolve.
        op_rims: list = []
        for f in fresh:
            for lp in (f.loop, *f.hole_loops):
                cnt = len(lp)
                for i in range(cnt):
                    seg = (QVector3D(lp[i].position),
                           QVector3D(lp[(i + 1) % cnt].position))
                    # A line the user drew there is not the push's seam.
                    if not any(_within_segment(seg, u) for u in drawn):
                        op_rims.append(seg)
        # Per-face memos (normal, centroid, triangles) and the packed parity
        # set, shared across every plane and round: faces are never mutated in
        # place inside this loop (rebuilds remove + add), so identity-keyed
        # entries stay valid. Without it each plane visit re-ran Newell over
        # the whole mesh — 76k normals per drag frame on the barbecue.
        cache = RebuildCache()
        # The shape of each face, by identity, for the same reason: every
        # plane that changed read the shape of EVERY face of the mesh to
        # tell the user's own faces from the op's — 78 000 shapes for one
        # push inside a 9 674-face group of the Plaza (~2.6 s, night of
        # 18-11). A face keeps its shape while it lives here.
        shapes: dict = {}

        def shape_of(f):
            hit = shapes.get(id(f))
            if hit is None or hit[0] is not f:
                hit = shapes[id(f)] = (f, _face_shape(f))
            return hit[1]

        # Two faces of one shape have the same lowest corner key (the
        # rounding of _canon_loop, whose cycles lead with it), so a face a
        # rebuild hands back is compared with the faces sharing its lowest
        # corner, not with the shape of every face of the mesh — which,
        # kept per face, still cost ~0.25 s a push in that group (19-11).
        vkeys: dict = {}

        def low(f):
            best = None
            for v in f.loop:
                hit = vkeys.get(id(v))
                if hit is None or hit[0] is not v:
                    p = v.position
                    hit = vkeys[id(v)] = (v, (round(p.x() / 1e-4),
                                              round(p.y() / 1e-4),
                                              round(p.z() / 1e-4)))
                if best is None or hit[1] < best:
                    best = hit[1]
            return best

        by_low: dict = {}
        indexed: set = set()

        def users_own(added, before, fresh):
            """The faces of ``added`` with the shape of a face of
            ``before`` that is not fresh: the user's own, handed back."""
            for f in before - indexed:
                by_low.setdefault(low(f), []).append(f)
                indexed.add(f)
            out = set()
            for g in added:
                sg = None
                for f in by_low.get(low(g), ()):
                    if f in before and f not in fresh:
                        if sg is None:
                            sg = shape_of(g)
                        if shape_of(f) == sg:
                            out.add(g)
                            break
            return out

        for _ in range(4):  # converges in 1-2 rounds; hard cap for safety
            # The op's own faces name the solids it may touch, so the plane
            # scans narrow to them instead of walking the whole group.
            cache.seed_faces = set(fresh)
            planes: dict = {}
            for origin, plane_n in seam_planes(mesh, fresh):
                planes.setdefault(plane_key(origin, plane_n)[0],
                                  (origin, plane_n))
            for origin, plane_n in crack_planes(mesh, _faces_window(fresh)):
                planes.setdefault(plane_key(origin, plane_n)[0],
                                  (origin, plane_n))
            # A strip the last round dropped as inside the solid (#94) leaves
            # its rim as a crease in the plane beside it, rebuilt before the
            # strip went: two faces now coplanar, same way, same paint (fuzz
            # prism seed 80). Only a plane with such a seam is looked at again
            # — re-rebuilding every plane along the rim misread the rings'
            # open sheets as material and capped a hole.
            for origin, plane_n in _seam_planes_along(mesh, cache.dropped):
                planes.setdefault(plane_key(origin, plane_n)[0],
                                  (origin, plane_n))
            cache.dropped = []
            changed = False
            for key in sorted(planes):
                origin, plane_n = planes[key]
                before_faces = set(mesh.faces)
                if apply_rebuild(mesh, origin, plane_n, fresh, keep_mode,
                                 removing, op=op_rims, cache=cache,
                                 keep_edges=keep_edges):
                    changed = True
                    # A rebuild replaces every face of the plane, so the
                    # user's own faces there come back as new objects. One
                    # that comes back unchanged is still the user's, not the
                    # op's: counted as fresh, the next round read a free
                    # sheet (a triangle drawn on the ground beside the
                    # solid) as op debris and deleted it (#552).
                    added = set(mesh.faces) - before_faces
                    fresh |= added - users_own(added, before_faces, fresh)
            if not changed:
                break
            fresh = {f for f in fresh if f in mesh.faces}
        # The dissolved seams can leave redundant collinear vertices on the
        # rebuilt faces' borders (the old cap ring's corners); one more
        # connectivity pass collapses them. No merge — rebuild already did.
        run_stitch(mesh, seedkeys, None, coplanar_merge=False)

    @staticmethod
    def _landing_hole_walls(mesh, face, base_holes, shift) -> list:
        """For each hole of a free ``face``, the walls standing on its rim
        that rise exactly ``shift`` (as ``(hole index, walls)``), when every
        edge of the rim has one.

        A ground ring around a raised plateau, pulled up to the plateau's
        height: its hole's rim already carries the plateau's walls, and they
        end where the ring's cap lands. The sweep would raise a second wall
        on each, coincident with the first, and the stitch then tore the
        cap into three holes and left both walls standing. Those walls are
        what the pull takes away instead: the cap meets the plateau's rim."""
        out = []
        for hi, (loop, hole) in enumerate(zip(face.hole_loops, base_holes)):
            n = len(loop)
            if n != len(hole) or n < 3:
                continue          # refined with extra points: not this case
            walls = []
            for i in range(n):
                va, vb = loop[i], loop[(i + 1) % n]
                e = mesh.find_edge(va, vb)
                want = {_key(va.position), _key(vb.position),
                        _key(va.position + shift), _key(vb.position + shift)}
                found = None
                for f in (e.faces if e is not None else ()):
                    if (f is not face and not f.hole_loops
                            and len(f.loop) == 4
                            and {_key(v.position) for v in f.loop} == want):
                        found = f
                        break
                if found is None:
                    walls = None
                    break
                walls.append(found)
            if walls:
                out.append((hi, walls))
        return out

    def _extrude_commands(self, face, base, top, base_holes, top_holes,
                          count, attached, landed=()) -> list:
        """Build the naive extrusion of ``face`` to ``top``: a consumed/kept
        base, the moved cap (carrying any holes), one wall quad per boundary
        edge, and an inner wall per hole edge — no special cases. Where a quad
        lands on an existing face's plane (a strip on a wall, a phantom over a
        region being carved away) the per-plane rebuild dissolves it.

        Winding is deterministic: with the base wound outward (the commit
        invariant on solids), ``[a, b, b2, a2]`` is outward for *both* push
        directions — flipping the push flips the quad's geometric normal and
        which side holds material together — and the cap keeps the base's
        winding (+n faces out of an added box and out of a carved pocket
        alike). That is what lets the rebuild trust fresh faces' normals."""
        commands: list = []
        landed_holes = {hi for hi, _ in landed}
        for _, walls in landed:
            commands.extend(DeleteFaceCommand(w) for w in walls)
        if attached:
            commands.append(DeleteFaceCommand(face))  # base consumed into the solid
        for i in range(count):
            commands.append(AddEdgeCommand(top[i], top[(i + 1) % count]))
        for i in range(count):
            commands.append(AddEdgeCommand(base[i], top[i]))
        # A cap on a plateau's rim keeps exactly its own holes: looking for
        # more took the plateau's inner rims as holes too.
        cap_cmd = AddFaceCommand(
            list(top), auto=not attached and not landed,
            holes=[list(th) for th in top_holes] or None)
        commands.append(cap_cmd)
        # The moved cap is the base's continuation: it inherits its attrs
        # (material, future BIM tag). Remembered so _mutate can stamp the face
        # the command creates when it runs.
        self._cap_cmd = cap_cmd

        # Inner walls: each hole edge raises a wall to the moved cap's opening.
        for k, (hb, ht) in enumerate(zip(base_holes, top_holes)):
            hn = len(hb)
            if k in landed_holes:
                # Its walls are gone; their upright edges go with them.
                commands.append(PruneOrphanEdgesCommand(list(hb) + list(ht)))
                continue
            for i in range(hn):
                commands.append(AddEdgeCommand(ht[i], ht[(i + 1) % hn]))
            for i in range(hn):
                commands.append(AddEdgeCommand(hb[i], ht[i]))
            for i in range(hn):
                j = (i + 1) % hn
                commands.append(AddFaceCommand([hb[i], hb[j], ht[j], ht[i]], auto=False))

        for i in range(count):
            j = (i + 1) % count
            commands.append(AddFaceCommand(
                [base[i], base[j], top[j], top[i]], auto=False))

        if attached:
            commands.append(PruneOrphanEdgesCommand(list(base)))
        return commands

    # ---- Through-hole -------------------------------------------------------
    @staticmethod
    def _meets_a_hole_of(face, g, shift) -> bool:
        """Whether a point of ``face``'s own material, carried by ``shift``,
        lands in one of ``g``'s holes (seen along ``g``'s normal)."""
        if not g.holes:
            return False
        from core.arrangement import _point_in_polygon
        from core.orient import _interior_probe
        from core.triangulate import plane_axes
        gn = g.normal().normalized()
        u, w = plane_axes(gn)
        origin = g.centroid()

        def proj(p):
            rel = p - origin
            return (QVector3D.dotProduct(rel, u), QVector3D.dotProduct(rel, w))

        probe = proj(_interior_probe(face) + shift)
        return any(_point_in_polygon(probe, [proj(p) for p in h])
                   for h in g.holes)

    def _find_through_face(self, face, d: float, faces):
        """If pushing ``face`` by ``d`` along its normal reaches a face parallel
        to it on the far side of the solid (the opposite wall), return
        ``(far_face, back_loop)`` — the face to punch and the opening projected
        onto it. Otherwise ``None`` (a blind recess)."""
        fn = face.normal().normalized()
        push = fn if d > 0 else -fn
        origin = face.centroid()
        best = None
        # The far face must overlap the box the push sweeps (the face and its
        # copy |d| along the push): only those reach the normal and the
        # containment tests — every face's Newell normal was computed before,
        # on every push (09-10). Grown far beyond the 1e-4 tolerances.
        swept = list(face.vertices) + [v + push * abs(d) for v in face.vertices]
        sx = [p.x() for p in swept]; sy = [p.y() for p in swept]
        sz = [p.z() for p in swept]
        mg = 0.01 + 1e-6 * max(map(abs, sx + sy + sz))
        w0 = (min(sx) - mg, min(sy) - mg, min(sz) - mg)
        w1 = (max(sx) + mg, max(sy) + mg, max(sz) + mg)
        # Every face's corner box in one flat pass (the corners walked face
        # by face were ~0.06 s a push in a 9 674-face group, 19-11). A face
        # with no corner has no box and is left out.
        import numpy as np
        from core.topology import corner_boxes
        flist, glo, ghi, bare = corner_boxes(faces)
        lo_w, hi_w = np.asarray(w0), np.asarray(w1)
        reach_box = (~bare & (ghi >= lo_w).all(axis=1)
                     & (glo <= hi_w).all(axis=1))
        for g in (flist[i] for i in np.flatnonzero(reach_box).tolist()):
            if g is face:
                continue
            if abs(QVector3D.dotProduct(fn, g.normal().normalized())) < 0.999:
                continue  # not parallel
            dist = QVector3D.dotProduct(g.centroid() - origin, push)
            # How far each corner has to go to meet the far plane. A door a
            # fraction of a millimetre out of true reaches it with three
            # corners while its centroid is still short: pushed the wall's
            # thickness, it stopped at the centroid's 1e-4 and left its cap
            # on the far wall (#1076). Within _OUT_OF_TRUE the push meets
            # the face as soon as any corner does.
            # Measured to the far PLANE along the push: projected on the
            # push, the way to the far face's centroid also counted how far
            # to the side it lies, tenths of a millimetre on a door 1 mm out
            # of true, and the face read as beyond the push (#1094).
            toward = QVector3D.dotProduct(push, g.normal().normalized())
            reach = [QVector3D.dotProduct(g.centroid() - v,
                                          g.normal().normalized()) / toward
                     for v in face.vertices]
            lo, hi = min(reach), max(reach)
            if hi - lo > _OUT_OF_TRUE:
                lo = hi = dist
            if dist <= 1e-4 or lo > abs(d) + 1e-4:
                continue  # coplanar / behind / farther than the push reaches
            if self._meets_a_hole_of(face, g, push * dist):
                # The push rises through the far face's HOLE, not its
                # material: a ring pushed up level with the frame around it
                # (#1853) reached the frame's top, whose opening its outline
                # sits in — the «inside» test reads the outer rim only — and
                # was punched through it: the ring lost its top and the walls
                # of its well, and the push stopped 3 mm short.
                continue
            # Laid ON the far face's plane, not just carried ``dist`` along:
            # a hand-drawn door 0.2 mm out of true (one corner off its
            # plane) arrives that far off the opposite wall, outside every
            # 1e-4 test below -- no hole, and the cap left almost flush on
            # the wall wrecked the solid (#1076).
            gn = g.normal().normalized()
            gc = g.centroid()
            back_loop = []
            for v in face.vertices:
                p = v + push * dist
                back_loop.append(_onto_rim(
                    p - gn * QVector3D.dotProduct(p - gc, gn), g))
            if loop_inside_face(g, back_loop):
                if best is None or dist < best[0]:
                    best = (dist, g, back_loop, None)
                continue
            # Reaching the far face with the opening on its rim — the corner
            # piece left by a rounding arc pushed right through (Marco,
            # 2026-09-15: «debería eliminarme ese triángulo»), a door whose
            # sill is the floor. Not a hole: the far face is trimmed to what
            # is left of it (the arc becomes its outline) and the cap goes.
            # Pushed PAST the far face too, as a window's hole already was:
            # flush-only sent a door dragged a hair beyond the wall down the
            # blind-recess path, which poked the cap out the back and left
            # edges with three faces (#1076). Past it only where the push
            # leaves the material through that face (it faces along the
            # push): a face looking back at the push belongs to something
            # in front, which a push past it must not bite.
            if (not lo - 1e-4 <= abs(d) <= hi + 1e-4
                    and QVector3D.dotProduct(gn, push) <= 0):
                continue
            remainder = subtract_loop_from_face(g, back_loop)
            if remainder is not None and (best is None or dist < best[0]):
                best = (dist, g, back_loop, remainder)
        if best is None:
            return None
        return best[1], best[2], best[3]

    def _through_commands(self, face, base, through, base_holes=(),
                          faces=()) -> list:
        """Build the commands for a through-hole: punch the far face, join it to
        the front opening with a tunnel, and sweep the dangling base edges.

        A ring (a face whose holes are filled by faces of their own, the
        «islands») pushed right through carries each island down as a
        block: walls along the hole and a bottom on the far face (#1083).
        Without them the island hung open and the push topped out at the
        far face, its bottom never punched."""
        far_face, back_loop, remainder = through
        count = len(base)
        islands = (self._through_islands(face, base_holes, far_face,
                                         back_loop, faces)
                   if base_holes and remainder is None else [])
        commands: list = [
            DeleteFaceCommand(face),       # remove the pushed cap (window pane)
            DeleteFaceCommand(far_face),   # re-add the far face with a new hole
        ]
        if remainder is None:
            far_cmd = AddFaceCommand(
                list(far_face.vertices), auto=False,
                holes=[list(h) for h in far_face.holes] + [list(back_loop)],
            )
            commands.append(far_cmd)
            for i in range(count):         # back opening boundary
                commands.append(AddEdgeCommand(back_loop[i], back_loop[(i + 1) % count]))
        else:
            # A notch on the rim: the far face becomes what is left of it;
            # the opening's outline that ran along the old rim is nobody's
            # edge any more and the prune below sweeps it.
            far_cmd = AddFaceCommand(
                list(remainder), auto=False,
                holes=[list(h) for h in far_face.holes])
            commands.append(far_cmd)
        # The rebuilt far face is the same face with a bite out of it: it
        # keeps its paint (test_attrs_survive_corner_notch_through_floor).
        self._far_cmd = (far_cmd, dict(far_face.attrs))
        for i in range(count):             # tunnel verticals
            commands.append(AddEdgeCommand(base[i], back_loop[i]))
        for i in range(count):             # tunnel walls
            j = (i + 1) % count
            commands.append(AddFaceCommand(
                [base[i], base[j], back_loop[j], back_loop[i]], auto=False))
        for hole, back in islands:
            m = len(hole)
            for i in range(m):
                commands.append(AddEdgeCommand(back[i], back[(i + 1) % m]))
            for i in range(m):
                commands.append(AddEdgeCommand(hole[i], back[i]))
            for i in range(m):
                j = (i + 1) % m
                commands.append(AddFaceCommand(
                    [hole[i], hole[j], back[j], back[i]], auto=False))
            commands.append(AddFaceCommand(list(back), auto=False))
        commands.append(PruneOrphanEdgesCommand(list(base) + list(back_loop)))
        return commands

    @staticmethod
    def _through_islands(face, base_holes, far_face, back_loop, faces):
        """``[(hole, back_hole)]`` for a ring pushed through: each hole of
        ``face`` with its copy on the far face's plane — or ``[]`` (no
        island geometry, the old behaviour) unless EVERY hole is filled by
        a single hole-free face on the same plane (the island), so an
        opening that already goes through (a window the ring frames) is
        never capped."""
        if not base_holes or len(back_loop) < 3:
            return []
        gn = far_face.normal().normalized()
        gc = far_face.centroid()
        # The push direction, from the opening's own sweep.
        lead = back_loop[0] - face.vertices[0]
        if lead.length() < 1e-9:
            return []
        push = lead.normalized()
        den = QVector3D.dotProduct(push, gn)
        if den < 1e-6:
            # Only through the face the push LEAVES the material by (it
            # faces along the push). An outward push that meets a face
            # looking back at it -- the eye model's iris raised past the
            # outer ring -- is not a ring carved through a slab.
            return []
        # The opening must land strictly INSIDE the far face, clear of its
        # rim and of its holes: an iris raised to an outer ring's cap meets
        # it along the cap's own hole, which is no slab to carve through.
        def _clear(p) -> bool:
            for lp in (far_face.vertices, *far_face.holes):
                k = len(lp)
                for i in range(k):
                    a, b = lp[i], lp[(i + 1) % k]
                    ab = b - a
                    L2 = ab.lengthSquared()
                    t = 0.0 if L2 < 1e-18 else max(0.0, min(
                        1.0, QVector3D.dotProduct(p - a, ab) / L2))
                    if (a + ab * t - p).length() < 1e-4:
                        return False
            return True
        if not all(_clear(p) for p in back_loop):
            return []
        out = []
        for hole in base_holes:
            m = len(hole)
            if m < 3:
                return []
            filled = None
            for i in range(m):
                kind, g = classify_push_edge(face, hole[i], hole[(i + 1) % m],
                                             faces)
                if kind != "coplanar" or g is None or g.holes \
                        or (filled is not None and g is not filled):
                    return []
                filled = g
            if filled is None or len(filled.vertices) != m:
                return []
            back = []
            for p in hole:
                t = QVector3D.dotProduct(gc - p, gn) / den
                back.append(p + push * t)
            if not loop_inside_face(far_face, back):
                return []
            out.append((list(hole), back))
        return out

    def _reset(self) -> None:
        self.hovered_face = None
        self.base_face = None
        self.extrusion = 0.0
        self.dragging = False
        self._attached = False
        self._prism_cap = False
        self._prism_applied = 0.0
        self._prism_verts = []
        self._keep_base = False
        self._limit_in = None
        self._group = None
        self._hover_group = None
        self._selected_arm = False
        self._extra_faces = []
        self._extra_normals = []
        self._extra_attached = None
        self._anchor = None
        self._grab = None
        self._normal = None
        self._cap_positions = []
        self._preview_snapshot = None
        self._preview_selection = set()
        self._clear_stage()
        self._stage_cache = {}
        self._stage_refusal = None
        self._stage_slow = False
        self._hold_base = False
        self._plane_levels = []
        self._stage_serial = None
        self._drag_pre_oriented = False
        self._inference_point = None
        self._inference_kind = None
        self._infer_cache = None       # per-drag projected-vertex candidates
        self._infer_boxes = None       # ... and where they fall on screen
        self._refused = False
        self._tiny_hint_shown = False
        self._press_screen = None
        self._last_screen = None
        self._light_faces = []
        self._light_rings = []
        self._last = None             # the retype window closes with the drag

    # ---- Modifier: Ctrl keeps the starting face -----------------------------
    def on_key(self, viewport, key: int, modifiers) -> bool:
        """Swallow the Ctrl press — the tap acts on the RELEASE, where
        ``ctrl_tapped`` tells a tap from the Ctrl of a shortcut (#183) and
        Ctrl+P (Push/Pull's own key) never arms the mode in passing."""
        if key == Qt.Key_Control:
            return True
        return super().on_key(viewport, key, modifiers)

    def on_key_release(self, viewport, key: int) -> bool:
        if key != Qt.Key_Control:
            return False
        if self._ctrl_used:
            self._ctrl_used = False
            return True                  # the gesture's own Ctrl, not a tap
        if not self.ctrl_tapped(viewport):
            return False                 # Ctrl was part of a shortcut
        self._keep_mode = not self._keep_mode
        self._keep_base = self._keep_mode
        viewport.flash_status(tr("Keep the base: on") if self._keep_mode
                              else tr("Keep the base: off"))
        self.refresh_hint(viewport)
        viewport.update()
        return True

    def status_clause(self) -> str:
        # Short on purpose: the clause rides the same line as the hint, and
        # the classic bar spends a whole one on «Ctrl = Crear un nuevo punto
        # de partida». "Keep the base" / "move the base" is the same idea in
        # the tool's own words (base_face, _keep_base).
        return ctrl_clause(self._keep_mode, "keep the base", "move the base")

    def _sync_keep_base(self, modifiers, latch_ctrl: bool = False) -> None:
        """Read Ctrl where it is HELD: it keeps the base face for THIS push
        only, so a gesture begun while Ctrl was down never latches the mode
        (its release finds ``_ctrl_used`` and stops there). A Ctrl tapped on
        its own arms ``_keep_mode`` instead, and that mode stands by itself.

        ``latch_ctrl`` is True only where a CLICK happens — the gesture's
        start and its commit. Whether Ctrl was a TAP is a question about keys,
        and latching on every mouse MOVE answered it with the hand's position
        instead: mid-drag, the first hover after the press claimed that Ctrl
        as the gesture's own, so the mode only toggled with the cursor parked
        — the one case where no hover came in between the press and the release (@pacaeiro, 2026-10-01: «si estoy moviendo
        el ratón mientras hago Ctrl, el Ctrl no altera el estado»). The live follow is unchanged:
        Ctrl held mid-drag still keeps the base for the push in progress."""
        held = bool(modifiers & Qt.ControlModifier)
        if latch_ctrl:
            self._ctrl_used = held
        self._keep_base = held or self._keep_mode

    def _spend_keep_mode(self, viewport) -> None:
        """The Ctrl mode is spent by the push it armed, like Copy in Move
        and Rotate: the bar stops advertising it the moment the push lands
        (or Esc drops it), so the modifier never leaks into the next face."""
        if not self._keep_mode:
            return
        self._keep_mode = False
        self._keep_base = False
        self.refresh_hint(viewport)
