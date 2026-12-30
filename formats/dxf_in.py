# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""DXF import — the classic CAD import behaviour of push/pull modellers, on
our machinery. D1 + D2:

- LINE / LWPOLYLINE / POLYLINE / ARC / CIRCLE / ELLIPSE / SPLINE come in as
  edges; curved entities are flattened and share ONE curve id each, so a
  circle imported from CAD selects as one contour, exactly like a drawn one.
- **Blocks become components** (D2): each used block definition builds ONE
  prototype mesh in local metres, and every INSERT is an O(1) placement
  (``Group.xform``) — 500 trees are one proto and 500 matrices, the sharing
  nested blocks deserve (piscina's hedge lesson). INSERTs *inside* a
  block explode into its prototype for now (nested sharing deferred);
  MINSERT arrays explode in place.
- **3DFACE / SOLID / TRACE become faces** (D2), and so do the mesh
  entities CAD and joinery programs export their 3D parts with: POLYFACE
  and polygon-mesh POLYLINEs and MESH (each face of the mesh one face,
  invisible edges included). Then each mesh that gained
  faces runs the stitch + coplanar merge every importer here uses — a
  triangulated CAD terrain comes back as clean polygons, as with a "merge
  coplanar faces" option always on.
- POINT entities — a survey's spot heights — come in as **guide points**
  at their place and height, on their layer's tag, ready for Draw ▸
  Terrain ▸ Terrain from Points.
- Text, dimensions and hatches are skipped, the usual convention.
- CAD layers become groups-with-tags — the classic "import layers as
  groups" behaviour, the shape that works with our layer system. Block
  instances carry their INSERT's layer the same way.
- Units: the header's ``$INSUNITS`` is only a *claim* — offices copy
  templates and never look ("Detalles Plaza Yanque" declares millimetres
  while drawn in metres). :func:`suggest_unit_scale` measures the drawing
  itself (median entity size) and vetoes a header that produces doors a
  millimetre wide; the dialog preselects the verdict, the user confirms.
- **UTM recentring**: municipal drawings sit at N≈8,200,000 m, where the
  engine's float32 quantisation (weld keys, GPU chunks) only resolves about
  half a metre — geometry would collapse. Anything that far out is shifted
  to the origin and the offset reported.

Parsed with ezdxf (MIT), the same library IngeCAD reads its DXF with — one
set of format scars shared across the family. DWG rides the LibreDWG
``dwg2dxf`` satellite in D3, IngeCAD's ``dwg_bridge`` pattern.

DEFERRED, documented: nested block sharing (children placements), the
"import linework flattened to Z=0" option, HATCH boundaries as edges.
"""
from __future__ import annotations

import math

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtGui import QMatrix4x4, QVector3D

# Coordinates beyond RECENTER_BEYOND_M trigger recentring — the rule every
# importer shares (formats/recenter.py).
from formats.recenter import RECENTER_BEYOND_M, survey_offset  # noqa: F401

# Metres per drawing unit, by $INSUNITS code (DXF reference, group 70).
_INSUNITS_TO_M = {
    1: 0.0254,       # inches
    2: 0.3048,       # feet
    3: 1609.344,     # miles
    4: 0.001,        # millimetres
    5: 0.01,         # centimetres
    6: 1.0,          # metres
    7: 1000.0,       # kilometres
    10: 0.9144,      # yards
}


# How finely curves flatten: maximum sagitta in METRES (converted to drawing
# units per file). 1 cm reads as a smooth curve at plan scales without
# exploding a big circle into thousands of edges.
_SAGITTA_M = 0.01

# A drawing whose MEDIAN entity size (metres) falls in this range is built
# at human scale — walls, kerbs, pipes. Outside it, the unit is lying.
_SANE_MEDIAN_M = (0.05, 80.0)

_CURVED = {"CIRCLE", "ARC", "ELLIPSE", "SPLINE"}
_FACES = {"3DFACE", "SOLID", "TRACE"}
_SKIP_SILENT = {"ATTDEF", "VIEWPORT", "XLINE", "RAY"}
_MAX_INSERT_DEPTH = 8


class NothingToImport(ValueError):
    """The file reads, but its model space has nothing to build. ``skipped``:
    the entity kinds left out, with how many of each."""

    def __init__(self, skipped=None) -> None:
        super().__init__("no importable geometry (lines, polylines, arcs, "
                         "circles, ellipses, splines or faces) in the "
                         "model space")
        self.skipped = dict(skipped or {})


# ---- Reading ---------------------------------------------------------------
def open_document(path: Path):
    """ezdxf's strict reader, falling back to its recover mode — real-world
    DXF (LibreDWG conversions included) is often structurally bruised.

    One bruise ezdxf does not survive on its own: a paper-space LAYOUT the
    layout dictionary does not list (a 14 MB DWG of the Windows round 0.6.0,
    layout «OF-01»). Linking MTEXT columns asks for the layout of their
    owner, and the lookup ends in a bare KeyError where ezdxf only expects
    its own DXFKeyError. The file is read again with that lookup answering
    «no such layout», which ezdxf already handles (the block of the layout
    is used instead)."""
    try:
        return _read_document(path)
    except KeyError:
        with _unlisted_layout_is_no_layout():
            return _read_document(path)


def _read_document(path: Path):
    import ezdxf
    from ezdxf import recover

    try:
        return ezdxf.readfile(str(path))
    except ezdxf.DXFStructureError:
        doc, _auditor = recover.readfile(str(path))
        return doc


@contextmanager
def _unlisted_layout_is_no_layout():
    """While reading: a layout key whose LAYOUT is missing from the layout
    dictionary raises ezdxf's DXFKeyError, not a bare KeyError."""
    from ezdxf.lldxf.const import DXFKeyError
    from ezdxf.layouts.layouts import Layouts

    original = Layouts.get_layout_by_key

    def get_layout_by_key(self, layout_key):
        try:
            return original(self, layout_key)
        except KeyError as exc:
            if isinstance(exc, DXFKeyError):
                raise
            raise DXFKeyError(f'Layout with key "{layout_key}" is not '
                              f'listed') from exc

    Layouts.get_layout_by_key = get_layout_by_key
    try:
        yield
    finally:
        Layouts.get_layout_by_key = original


def read_unit_scale(path):
    """``(metres_per_unit, code)`` from the header, or ``(None, 0)`` when the
    file does not say (unitless DXF)."""
    doc = path if hasattr(path, "header") else None
    if doc is None:
        try:
            doc = open_document(Path(path))
        except Exception:
            return None, 0
    code = int(doc.header.get("$INSUNITS", 0) or 0)
    return _INSUNITS_TO_M.get(code), code


def suggest_unit_scale(doc) -> tuple:
    """``(scale_or_None, header_code)`` — the header's declared unit unless
    the drawing's own content rules it out (the OBJ importer's
    ``suggest_unit`` doctrine, adapted to CAD's lying headers).

    The evidence is the MEDIAN entity size over a sample: line lengths,
    circle diameters, polyline segment spans, in raw drawing units. The
    header wins while its reading lands the median at human scale; when it
    does not, the candidate unit that does is suggested instead."""
    header_scale, code = read_unit_scale(doc)
    sizes: list[float] = []
    try:
        msp = doc.modelspace()
    except Exception:
        return header_scale, code
    for e in msp:
        if len(sizes) >= 4000:
            break
        kind = e.dxftype()
        try:
            if kind == "LINE":
                sizes.append((e.dxf.end - e.dxf.start).magnitude)
            elif kind == "CIRCLE":
                sizes.append(2.0 * float(e.dxf.radius))
            elif kind == "ARC":
                sizes.append(2.0 * float(e.dxf.radius))
            elif kind == "LWPOLYLINE":
                pts = e.get_points("xy")
                for k in range(len(pts) - 1):
                    dx = pts[k + 1][0] - pts[k][0]
                    dy = pts[k + 1][1] - pts[k][1]
                    sizes.append((dx * dx + dy * dy) ** 0.5)
        except Exception:
            continue
    sizes = [s for s in sizes if s > 1e-9]
    if not sizes:
        return header_scale, code
    sizes.sort()
    median = sizes[len(sizes) // 2]

    def sane(scale: float) -> bool:
        return _SANE_MEDIAN_M[0] <= median * scale <= _SANE_MEDIAN_M[1]

    if header_scale is not None and sane(header_scale):
        return header_scale, code
    # Metres first: the 1-unit-=-1-metre habit is the region's default.
    for candidate in (1.0, 0.01, 0.001, 0.0254, 0.3048):
        if sane(candidate):
            return candidate, code
    return header_scale, code


# ---- Entity translation ----------------------------------------------------
def _iter_flat(space, depth: int = 0):
    """Entities with INSERTs expanded in place — used for MINSERT arrays and
    for the *contents of a block* while nested sharing stays deferred. A
    child on layer "0" inherits its INSERT's layer (the CAD convention).
    Yields ``(entity, layer_name)``."""
    for e in space:
        kind = e.dxftype()
        layer = getattr(e.dxf, "layer", "0") or "0"
        if kind in ("INSERT", "MINSERT") and depth < _MAX_INSERT_DEPTH:
            try:
                children = list(e.virtual_entities())
            except Exception:
                continue                    # a broken block loses only itself
            for child, sub in _iter_flat(children, depth + 1):
                yield child, (layer if sub == "0" else sub)
            continue
        yield e, layer


def _entity_segments(e, sagitta: float):
    """``(runs, curved)``: connected point runs for a linework entity, or
    ``(None, False)`` for kinds this function does not translate."""
    kind = e.dxftype()
    if kind == "LINE":
        return [[e.dxf.start, e.dxf.end]], False
    if kind in ("LWPOLYLINE", "POLYLINE") or kind in _CURVED:
        from ezdxf import path as _path

        try:
            p = _path.make_path(e)
            pts = list(p.flattening(sagitta, segments=8))
        except Exception:
            return [], False
        if len(pts) < 2:
            return [], False
        curved = kind in _CURVED
        if not curved:
            # A polyline with arc bulges is a curve for selection purposes;
            # an all-straight one stays plain edges (the classic feel).
            curved = bool(getattr(e, "has_arc", False))
            if kind == "POLYLINE":
                try:
                    curved = any(abs(v.dxf.bulge) > 1e-12
                                 for v in e.vertices)
                except Exception:
                    curved = False
        return [pts], curved
    return None, False


def _mesh_faces(e):
    """The face loops of a mesh entity (POLYFACE / polygon-mesh POLYLINE,
    MESH), or ``None`` for any other entity. A plain 2D/3D POLYLINE is
    linework and stays with :func:`_entity_segments`."""
    kind = e.dxftype()
    try:
        if kind == "POLYLINE":
            if not (e.is_poly_face_mesh or e.is_polygon_mesh):
                return None
            from ezdxf.render import MeshBuilder
            mb = MeshBuilder.from_polyface(e)
        elif kind == "MESH":
            from ezdxf.render import MeshBuilder
            mb = MeshBuilder.from_mesh(e)
        else:
            return None
    except Exception:
        return []                           # unreadable mesh: nothing, not a crash
    verts = mb.vertices
    loops = []
    for face in mb.faces:
        seen: list = []
        for i in face:
            p = verts[i]
            if not seen or (p - seen[-1]).magnitude > 1e-12:
                seen.append(p)
        if len(seen) > 1 and (seen[0] - seen[-1]).magnitude <= 1e-12:
            seen.pop()
        if len(seen) >= 3:
            loops.append(seen)
    return loops


def _entity_face(e):
    """The corner loop of a face entity, or ``None``. SOLID/TRACE store their
    quad in Z order — corners 2 and 3 swap to walk the perimeter."""
    kind = e.dxftype()
    if kind not in _FACES:
        return None
    d = e.dxf
    if kind == "3DFACE":
        pts = [d.vtx0, d.vtx1, d.vtx2]
        if d.vtx3 is not None and (d.vtx3 - d.vtx2).magnitude > 1e-12:
            pts.append(d.vtx3)
    else:                                   # SOLID / TRACE
        pts = [d.vtx0, d.vtx1, d.vtx3, d.vtx2]
        if (pts[2] - pts[3]).magnitude < 1e-12:
            pts = pts[:3]                   # degenerate quad = triangle
    seen: list = []
    for p in pts:
        if not seen or (p - seen[-1]).magnitude > 1e-12:
            seen.append(p)
    return seen if len(seen) >= 3 else None


class _Bucket:
    """Linework + faces collected for one destination mesh."""

    __slots__ = ("runs", "faces", "meshes", "points")

    def __init__(self) -> None:
        self.runs: list = []                # (point_run, curved)
        self.faces: list = []               # point loops
        self.meshes: list = []              # one list of point loops per mesh entity
        self.points: list = []              # POINT locations (guide points)


def _scan(space, sagitta, skipped, counter, per_layer, depth=0):
    """Sort a container's entities into per-layer buckets; return the
    top-level INSERT placements ``(block_name, matrix44, layer)`` found."""
    placements = []
    for e in space:
        kind = e.dxftype()
        layer = getattr(e.dxf, "layer", "0") or "0"
        if kind == "INSERT":
            try:
                m = e.matrix44()
                placements.append((e.dxf.name, m, layer))
                counter[0] += 1
                continue
            except Exception:
                pass                        # fall through to exploding it
        if kind in ("INSERT", "MINSERT"):
            for child, sub in _iter_flat([e], depth):
                _bucket_one(child, sub, sagitta, skipped, counter, per_layer)
            continue
        _bucket_one(e, layer, sagitta, skipped, counter, per_layer)
    return placements


def _expand_assemblies(doc, placements, depth: int = 0) -> list:
    """Replace each placement of an ASSEMBLY block — one whose definition
    holds nothing but INSERTs, the way stair, joinery and mechanical CAD
    export a model: one block for the whole, one per part — by placements
    of its parts, matrices composed. Each part then keeps its own name and
    its own prototype (and its own stitch), instead of all parts exploding
    into one mesh where touching pieces weld together. Blocks that mix
    geometry and INSERTs keep the current behaviour (explode into one
    prototype); a real nested hierarchy waits for nested placements."""
    out = []
    for name, m, layer in placements:
        try:
            ents = list(doc.blocks[name])
        except Exception:
            out.append((name, m, layer))
            continue
        inserts = [e for e in ents if e.dxftype() == "INSERT"]
        rest = [e for e in ents if e.dxftype() not in ("INSERT", "ATTDEF")]
        if not inserts or rest or depth >= _MAX_INSERT_DEPTH:
            out.append((name, m, layer))
            continue
        parts = []
        for e in inserts:
            try:
                km = e.matrix44()
            except Exception:
                continue
            sub = getattr(e.dxf, "layer", "0") or "0"
            # row vectors: the part's own placement first, then the whole's
            parts.append((e.dxf.name, km * m, layer if sub == "0" else sub))
        out.extend(_expand_assemblies(doc, parts, depth + 1))
    return out


def _bucket_one(e, layer, sagitta, skipped, counter, per_layer) -> None:
    kind = e.dxftype()
    if kind == "POINT":
        try:
            loc = e.dxf.location
        except Exception:
            return
        counter[0] += 1
        per_layer.setdefault(layer, _Bucket()).points.append(loc)
        return
    loops = _mesh_faces(e)
    if loops is not None:
        if loops:
            counter[0] += 1
            per_layer.setdefault(layer, _Bucket()).meshes.append(loops)
        return
    loop = _entity_face(e)
    if loop is not None:
        counter[0] += 1
        per_layer.setdefault(layer, _Bucket()).faces.append(loop)
        return
    runs, curved = _entity_segments(e, sagitta)
    if runs is None:
        if kind not in _SKIP_SILENT:
            skipped[kind] = skipped.get(kind, 0) + 1
        return
    if not runs:
        return
    counter[0] += 1
    bucket = per_layer.setdefault(layer, _Bucket())
    bucket.runs.extend((run, curved) for run in runs)


def _build_mesh(bucket: _Bucket, scale: float, offset) -> "Mesh":
    """One welded Mesh from a bucket, in metres, recentred by ``offset``.
    Faces stitch + coplanar-merge afterwards, the OBJ importer's closing
    move, so triangulated CAD comes back as clean polygons."""
    import numpy as np

    from core.mesh import Mesh

    mesh = Mesh()
    pts: list[tuple] = []
    ia: list[int] = []
    ib: list[int] = []
    flags: list[tuple] = []
    for run, curved in bucket.runs:
        curve_id = Mesh.next_curve_id() if curved and len(run) > 2 else None
        base = len(pts)
        for p in run:
            pts.append((p.x * scale - offset[0],
                        p.y * scale - offset[1],
                        p.z * scale - offset[2]))
        for k in range(len(run) - 1):
            ia.append(base + k)
            ib.append(base + k + 1)
            flags.append((False, curve_id, None))
    if pts:
        vobjs, ids = mesh.bulk_weld(np.array(pts, dtype=np.float64))
        mesh.add_edges_welded(vobjs, np.asarray(ids)[ia],
                              np.asarray(ids)[ib], flags=flags)
    if bucket.meshes:
        _add_mesh_entities(mesh, bucket.meshes, scale, offset)
    if bucket.faces:
        from core.history import run_stitch
        from core.topology import _key

        added = []
        seed = set()
        for loop in bucket.faces:
            corners = [QVector3D(p.x * scale - offset[0],
                                 p.y * scale - offset[1],
                                 p.z * scale - offset[2]) for p in loop]
            try:
                f = mesh.add_face(corners)
            except Exception:
                continue                    # degenerate sliver: only itself
            if f is not None:
                added.append(f)
                seed.update(_key(c) for c in corners)
        if added:
            try:
                run_stitch(mesh, seed, set(added), coplanar_merge=True)
            except Exception:
                pass                        # merge is a nicety, never fatal
    return mesh


def _add_mesh_entities(mesh, entities, scale: float, offset) -> None:
    """Add the faces of each mesh entity (a POLYFACE / MESH: one part as the
    CAD program wrote it) to ``mesh``, each stitched and coplanar-merged on
    its own in a scratch mesh first.

    Merging part by part keeps every merge small: a whole layer of curved
    parts (balusters, handrails: thousands of facets each) merged in the one
    destination mesh is quadratic in the number of faces — minutes, or a
    crash, on a real stair — while each part alone takes milliseconds. It is
    also the right scope: two parts that touch never fuse their faces."""
    from core.history import run_stitch
    from core.mesh import Mesh
    from core.topology import _key

    kept = set()
    for loops in entities:
        part = Mesh()
        added, seed = [], set()
        for loop in loops:
            corners = [QVector3D(p.x * scale - offset[0],
                                 p.y * scale - offset[1],
                                 p.z * scale - offset[2]) for p in loop]
            try:
                f = part.add_face(corners)
            except Exception:
                continue                    # degenerate sliver: only itself
            if f is not None:
                added.append(f)
                seed.update(_key(c) for c in corners)
        if not added:
            continue
        try:
            run_stitch(part, seed, set(added), coplanar_merge=True)
        except Exception:
            pass                            # merge is a nicety, never fatal
        for f in part.faces:
            # Two parts flush against each other, or one part written twice,
            # bring the same face: one stays, as the layer-wide stitch left
            # it. A second one on the same edges is no face of a solid.
            outline = frozenset(_key(v.position) for v in f.loop)
            if outline in kept:
                continue
            kept.add(outline)
            try:
                mesh.add_face([v.position for v in f.loop],
                              [[v.position for v in h] for h in f.hole_loops]
                              or None)
            except Exception:
                continue


def _fold_xform(m44, scale: float, offset, shift=(0.0, 0.0, 0.0)
                ) -> QMatrix4x4:
    """ezdxf's row-vector Matrix44 (translation in row 3) as the QMatrix4x4
    of a prototype in METRES: the linear part is scale-conjugation-invariant,
    the translation scales to metres and takes the recentring. ``shift``
    (metres) is what the prototype's own mesh was moved by
    (:func:`_bucket_box`): the placement puts it back, in double precision
    before anything becomes single."""
    r = [m44.get_row(i) for i in range(4)]
    t = [r[3][i] * scale - offset[i]
         + sum(shift[j] * r[j][i] for j in range(3)) for i in range(3)]
    return QMatrix4x4(
        r[0][0], r[1][0], r[2][0], t[0],
        r[0][1], r[1][1], r[2][1], t[1],
        r[0][2], r[1][2], r[2][2], t[2],
        0.0, 0.0, 0.0, 1.0)


def _bucket_box(bucket: _Bucket):
    """``(lo, hi)`` of everything in ``bucket``, in drawing units and double
    precision, or ``None`` when it holds nothing.

    A block is often drawn where the survey is — its lines at UTM
    coordinates, its base point left at 0,0 — and placed with an insertion
    point of minus those coordinates, so it lands back next to the rest of
    the drawing. Its placement alone says nothing of where it ends up, and
    its own mesh, kept at those coordinates, would lose whole metres to
    single precision."""
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    loops = ([run for run, _c in bucket.runs] + bucket.faces
             + [lp for m in bucket.meshes for lp in m] + [bucket.points])
    for loop in loops:
        for p in loop:
            for i, c in enumerate((p.x, p.y, p.z)):
                if c < lo[i]:
                    lo[i] = c
                if c > hi[i]:
                    hi[i] = c
    return (lo, hi) if lo[0] <= hi[0] else None


# ---- The loader ------------------------------------------------------------
def load_dxf(scene, path, progress=None, scale: float = 1.0,
             doc=None, name: str | None = None,
             make_faces: bool = False) -> dict:
    """See :func:`_load_dxf_inner`. Wrapped with the generational GC off —
    the same mass-construction guard every importer here carries."""
    import gc
    was = gc.isenabled()
    gc.disable()
    try:
        return _load_dxf_inner(scene, path, progress=progress, scale=scale,
                               doc=doc, name=name, make_faces=make_faces)
    finally:
        if was:
            gc.enable()


def _faces_from_outlines(mesh) -> int:
    """The import option (#1109): faces on the closed outlines of a built
    mesh. A nicety, never fatal: the lines are already there."""
    from core.make_faces import faces_from_linework

    try:
        return faces_from_linework(mesh)
    except Exception:
        return 0


def _load_dxf_inner(scene, path, progress=None, scale: float = 1.0,
                    doc=None, name: str | None = None,
                    make_faces: bool = False) -> dict:
    from core.group import Group
    from core.layers import Layer

    def tick(frac, text):
        if progress is not None:
            progress(frac, text)

    path = Path(path)
    tick(0.05, "Reading file…")
    if doc is None:
        doc = open_document(path)
    msp = doc.modelspace()
    sagitta = max(_SAGITTA_M / scale, 1e-6)

    # ---- Pass 1: sort model space into buckets + component placements ----
    tick(0.2, "Collecting entities…")
    per_layer: dict[str, _Bucket] = {}
    skipped: dict[str, int] = {}
    counter = [0]
    placements = _scan(msp, sagitta, skipped, counter, per_layer)
    placements = _expand_assemblies(doc, placements)

    # ---- Block prototypes (one mesh per used definition, local metres) ----
    proto_buckets: dict[str, dict] = {}
    for block_name, _m, _layer in placements:
        if block_name in proto_buckets:
            continue
        try:
            block = doc.blocks[block_name]
        except Exception:
            continue
        # One bucket regardless of the inner layers: the INSTANCE carries
        # the tag; per-layer splits inside a component are deferred.
        bucket = _Bucket()
        for child, _sub in _iter_flat(block):
            _bucket_one(child, "0", sagitta, skipped, [0], {"0": bucket})
        proto_buckets[block_name] = {"0": bucket}

    if not per_layer and not any(
            b["0"].runs or b["0"].faces or b["0"].meshes
            for b in proto_buckets.values()):
        raise NothingToImport(skipped)

    # ---- Measure for the UTM recentring (placements count too) ----
    tick(0.45, "Scaling…")
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3

    def absorb(x, y, z):
        for i, c in enumerate((x, y, z)):
            if c < lo[i]:
                lo[i] = c
            if c > hi[i]:
                hi[i] = c

    for bucket in per_layer.values():
        for run, _c in bucket.runs:
            for p in run:
                absorb(p.x * scale, p.y * scale, p.z * scale)
        for loop in bucket.faces + [l for m in bucket.meshes for l in m]:
            for p in loop:
                absorb(p.x * scale, p.y * scale, p.z * scale)
        for p in bucket.points:
            absorb(p.x * scale, p.y * scale, p.z * scale)
    proto_boxes = {name: _bucket_box(b["0"])
                   for name, b in proto_buckets.items()}
    for bname, m, _layer in placements:
        # Where the block's lines land, not its insertion point: the two
        # are kilometres apart in a block drawn at survey coordinates.
        box = proto_boxes.get(bname)
        if box is None:
            continue                        # nothing of it is placed
        (x0, y0, z0), (x1, y1, z1) = box
        for corner in m.transform_vertices(
                [(x, y, z) for x in (x0, x1) for y in (y0, y1)
                 for z in (z0, z1)]):
            absorb(corner.x * scale, corner.y * scale, corner.z * scale)
    offset = (survey_offset(lo, hi) if lo[0] < hi[0] else None) \
        or (0.0, 0.0, 0.0)

    # ---- Build: one tagged group per layer, one proto per block ----
    tick(0.6, "Building geometry…")
    groups_made = 0
    edges_made = 0
    faces_made = 0
    outline_faces = 0

    def ensure_tag(layer_name: str) -> None:
        if layer_name != "0" and scene.layer(layer_name) is None:
            scene.layers.append(Layer(layer_name))

    points_made = 0
    from core.guide import Guide
    for layer in sorted(per_layer):
        for p in per_layer[layer].points:
            scene.guides.append(Guide(
                QVector3D(p.x * scale - offset[0], p.y * scale - offset[1],
                          p.z * scale - offset[2]),
                layer=layer if layer != "0" else None))
            points_made += 1
        if per_layer[layer].points and layer != "0":
            ensure_tag(layer)

    for layer in sorted(per_layer):
        mesh = _build_mesh(per_layer[layer], scale, offset)
        if not mesh.edges and not mesh.faces:
            continue
        if make_faces:
            tick(0.65, "Making faces…")
            outline_faces += _faces_from_outlines(mesh)
        edges_made += len(mesh.edges)
        faces_made += len(mesh.faces)
        group = Group(mesh, name=(layer if layer != "0"
                                  else (name or path.stem)))
        if layer != "0":
            group.layer = layer
            ensure_tag(layer)
        scene.groups.append(group)
        groups_made += 1

    tick(0.75, "Placing components…")
    protos: dict[str, object] = {}
    components: dict[str, int] = {}
    shifts: dict[str, tuple] = {}
    for block_name, buckets in proto_buckets.items():
        box = proto_boxes.get(block_name)
        shift = (survey_offset([c * scale for c in box[0]],
                               [c * scale for c in box[1]])
                 if box is not None else None) or (0.0, 0.0, 0.0)
        mesh = _build_mesh(buckets["0"], scale, shift)
        if mesh.edges or mesh.faces:
            if make_faces:
                # Once per definition: its copies share this mesh.
                outline_faces += _faces_from_outlines(mesh)
            protos[block_name] = mesh
            shifts[block_name] = shift
    for block_name, m44, layer in placements:
        proto = protos.get(block_name)
        if proto is None:
            continue                        # annotation-only block
        inst = Group(proto, name=block_name)
        inst.xform = _fold_xform(m44, scale, offset, shifts[block_name])
        if layer != "0":
            inst.layer = layer
            ensure_tag(layer)
        scene.groups.append(inst)
        groups_made += 1
        components[block_name] = components.get(block_name, 0) + 1
        edges_made += (len(proto.edges)
                       if components[block_name] == 1 else 0)

    if groups_made == 0 and points_made == 0:
        raise NothingToImport(skipped)

    scene.version += 1
    tick(1.0, "Done")
    return {
        "entities": counter[0],
        "edges": edges_made,
        "faces": faces_made,
        "outline_faces": outline_faces,
        "groups": groups_made,
        "points": points_made,
        "components": components,
        "skipped": skipped,
        "offset": offset if offset != (0.0, 0.0, 0.0) else None,
    }
