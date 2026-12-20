# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The drawing of a lazy mesh, baked from its arrays (the experimental
engine): the very chunk ``Viewport._group_chunk`` bakes from the built
mesh, field for field, with no vertex, edge or face object made — so a
model that is only looked at stays deferred (core.mesh.DeferredMesh).

The face geometry (Newell normal, area, centroid, triangles) comes from
the Rust kernel, which reproduces views.viewport._face_geometry bit for
bit; the topology from core.lazy_mesh.plan. Textured and two-side
painted faces go through the viewport's own helpers on a stand-alone copy
of the face, as they are a few. tests/test_array_bake.py holds the result
to the object bake."""
from __future__ import annotations

import sys
import weakref
from array import array

import numpy as np
from PySide6.QtGui import QVector3D

import core._native as _native
from core import lazy_mesh
from core.mesh import DeferredMesh, Face, Vertex


def can_bake(mesh) -> bool:
    """Whether ``mesh`` is deferred and this engine can bake it as is."""
    return (type(mesh) is DeferredMesh and _native.native is not None
            and _native.qt_hypot() is not None)


#: While True, a face asked of a still-lazy mesh comes as a LightFace and the
#: mesh stays unbuilt: only the hover's read-only passes turn it on
#: (Viewport._process_hover, see reading_only).
_reading = False


class reading_only:
    """``with reading_only():`` the code inside only READS the faces it picks
    — their positions, their boundary's flags — and keeps none. A big lazy
    mesh is not built for that: 9 s and 2 GB on the hover that crossed into
    the largest group of a 5 M-face model, in the middle of a Line (#1092)."""

    def __enter__(self):
        global _reading
        self._was, _reading = _reading, True

    def __exit__(self, *exc):
        global _reading
        _reading = self._was


def reading_now() -> bool:
    return _reading


class LightFace(Face):
    """A face of a still-lazy mesh, read from its plan: the positions, holes,
    attributes and boundary edges (with their flags) the built face would
    have, on vertices and edges of its own. For reading only; ``real()`` is
    the mesh's own face, built with the mesh."""

    __slots__ = ("mesh", "index")

    def real(self):
        return self.mesh.faces[self.index]


def _plan_face_edges(plan):
    """``(start, edge)``: the edges incident to each face, CSR by face — the
    inverse of the plan's edge → faces table. Memoised on the plan."""
    hit = plan.extra.get("face_edges")
    if hit is None:
        n_per_edge = np.diff(plan.ef_start)
        edge_of = np.repeat(np.arange(len(plan.edges)), n_per_edge)
        order = np.argsort(plan.ef_face, kind="stable")
        counts = np.bincount(plan.ef_face, minlength=plan.nfaces)
        hit = plan.extra["face_edges"] = (
            np.concatenate([[0], np.cumsum(counts)]), edge_of[order])
    return hit


def light_face(mesh, f) -> LightFace:
    """Face ``f`` of lazy ``mesh`` as a :class:`LightFace`, the same object
    while the mesh is lazy: the picks of a hover tell faces apart by identity."""
    from core.mesh import Edge
    plan = lazy_mesh.plan_of(mesh)
    memo = plan.extra.setdefault("light_faces", {})
    hit = memo.get(f)
    if hit is not None:
        return hit
    rs = plan.extra.get("ring_start")
    if rs is None:
        rs = plan.extra["ring_start"] = np.concatenate(
            [[0], np.cumsum(plan.ring_sizes)])
        plan.extra["face_ring"] = np.concatenate(
            [[0], np.cumsum(plan.ring_counts)])
    fr = plan.extra["face_ring"]
    verts: dict = {}
    rings = []
    for k in range(int(fr[f]), int(fr[f + 1])):
        ring = []
        for i in plan.corners[int(rs[k]):int(rs[k + 1])].tolist():
            v = verts.get(i)
            if v is None:
                v = verts[i] = Vertex(QVector3D(*plan.pos[i]))
            ring.append(v)
        rings.append(ring)
    out = LightFace(rings[0], rings[1:] or None)
    out.mesh = mesh
    out.index = f
    start, edge_of = _plan_face_edges(plan)
    for e in edge_of[int(start[f]):int(start[f + 1])].tolist():
        a, b = plan.edges[e].tolist()
        va, vb = verts.get(a), verts.get(b)
        if va is None or vb is None:
            continue
        ed = Edge(va, vb)
        ed.soft = bool(plan.soft[e])
        ed.hidden = bool(plan.hidden[e])
        ed.curve = plan.curve[e]
        ed.polygon = bool(plan.polygon[e]) if plan.polygon is not None else False
        ed.layer = plan.layer[e]
        va.edges.add(ed)
        vb.edges.add(ed)
    src = mesh.__dict__["_deferred_source"]
    k = int(src["face_attr"][f])
    if k >= 0:
        from formats.igz import _face_attrs_from_json
        raw = src["meta"].get("face_attrs") or []
        out.attrs.update(_face_attrs_from_json(raw[k]) or {})
    if len(memo) > 4096:                 # a hover's worth is what matters
        memo.clear()
    memo[f] = out
    return out


class DeferredFaces:
    """The ``faces`` of a chunk baked from arrays: the drawn faces, built
    (with their whole mesh) only when one is asked for — a click on it."""

    __slots__ = ("mesh", "index")

    def __init__(self, mesh, index):
        self.mesh = mesh
        self.index = index          # drawn face → face of the mesh

    def __len__(self):
        return len(self.index)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self.mesh.faces[k] for k in self.index[i].tolist()]
        if _reading and type(self.mesh) is DeferredMesh:
            return light_face(self.mesh, int(self.index[i]))
        return self.mesh.faces[int(self.index[i])]

    def __iter__(self):
        faces = self.mesh.faces
        return (faces[k] for k in self.index.tolist())

    def layer_at(self, i):
        """The layer the ``i``-th drawn face carries (``None``: none of its
        own), read from the document while the mesh is still unbuilt: the
        section cut asks it of every face it crosses, and asking for the
        face built the whole mesh — 140 s of a first cut on a big model."""
        from core.mesh import DeferredMesh
        k = int(self.index[i])
        if type(self.mesh) is not DeferredMesh:
            return (self.mesh.faces[k].attrs or {}).get("layer")
        src = self.mesh.__dict__["_deferred_source"]
        a = int(src["face_attr"][k])
        if a < 0:
            return None
        return (src["meta"].get("face_attrs") or [])[a].get("layer") or None


def _geometry(mesh, plan):
    d = mesh.__dict__
    hit = d.get("_deferred_geom")
    if hit is None:
        hit = d["_deferred_geom"] = _native.native.face_geometry(
            plan.pos.astype(np.float32), plan.corners, plan.ring_sizes,
            plan.ring_counts, _native.qt_hypot(),
            sys.version_info >= (3, 12))
    return hit


def prefetch(meshes) -> None:
    """Plan and face geometry of every lazy mesh in ``meshes``, side by
    side: the weld and the kernel let go of the GIL, so the meshes of a
    big model are worked out in parallel before the bake reads them."""
    todo = [m for m in {id(m): m for m in meshes}.values() if can_bake(m)
            and "_deferred_geom" not in m.__dict__]
    if len(todo) < 2:
        return
    import os
    from concurrent.futures import ThreadPoolExecutor

    def work(m):
        try:
            _geometry(m, lazy_mesh.plan_of(m))
        except Exception:          # noqa: BLE001 — the bake will retry
            pass
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as ex:
        list(ex.map(work, todo))


#: Below this a mesh's bake is mostly Python: hundreds of them in threads
#: only queue for the interpreter (the plaza opened 5 % slower).
_PREBAKE_MIN_FACES = 1000


def prebake(vp, jobs) -> None:
    """The bakes ``jobs`` (``(mesh, paint, msig)``) ask for, side by side: most
    of a bake is NumPy over the mesh's arrays and reads nothing else that can
    change. They wait in ``vp._prebaked`` for the bake that asks for them,
    which numbers them and takes them away."""
    todo = {(id(m), msig): (m, paint, msig) for m, paint, msig in jobs
            if can_bake(m) and lazy_mesh.plan_of(m).nfaces >= _PREBAKE_MIN_FACES}
    done: dict = {}
    if len(todo) >= 2:
        import os
        from concurrent.futures import ThreadPoolExecutor

        def work(item):
            key, (m, paint, msig) = item
            try:
                done[key] = _bake(vp, m, paint, msig)
            except Exception:      # noqa: BLE001 — the bake will retry
                pass
        with ThreadPoolExecutor(
                max_workers=min(8, os.cpu_count() or 2)) as ex:
            list(ex.map(work, todo.items()))
    vp._prebaked = done


def _attrs_table(src):
    """Each face's own attrs dict (a fresh one per face, as Face keeps)
    is one of a few: the document's table, parsed once."""
    from formats.igz import _face_attrs_from_json
    table = src["meta"].get("face_attrs") or []
    return [(_face_attrs_from_json(t) or {}) for t in table]


def _loose_face(plan, f):
    """A stand-alone copy of face ``f`` (its own vertices at the same
    positions): what the viewport's per-face helpers read."""
    rs = plan.extra.get("ring_start")
    if rs is None:
        rs = plan.extra["ring_start"] = np.concatenate(
            [[0], np.cumsum(plan.ring_sizes)])
        plan.extra["face_ring"] = np.concatenate(
            [[0], np.cumsum(plan.ring_counts)])
    fr = plan.extra["face_ring"]
    rings = []
    for k in range(int(fr[f]), int(fr[f + 1])):
        idx = plan.corners[int(rs[k]):int(rs[k + 1])].tolist()
        rings.append([Vertex(QVector3D(*plan.pos[i])) for i in idx])
    return Face(rings[0], rings[1:] or None)


def fingerprint(mesh, plan, table, face_attr):
    """``Viewport._mesh_fingerprint`` of the built mesh."""
    p = plan.pos
    terms = p[:, 0] + p[:, 1] * 1.000003 + p[:, 2] * 1.000007
    s = float(np.cumsum(terms)[-1]) if len(terms) else 0.0
    a = 0
    for i, k in enumerate(face_attr.tolist()):
        at = table[k] if k >= 0 else None
        if at:
            c = at.get("color")
            t = at.get("texture")
            back = at.get("back")
            a ^= hash((i,
                       None if c is None else tuple(c),
                       None if not t else (t.get("path"), t.get("sw"),
                                           t.get("sh"), t.get("rot", 0),
                                           tuple(t.get("uvw") or ())),
                       at.get("layer"),
                       at.get("opacity"),
                       repr(back) if back else None,
                       bool(at.get("hidden"))))
    soft = int(plan.soft.sum())
    hid = 0
    for i in np.flatnonzero(plan.hidden).tolist():
        hid ^= ((i + 1) * 2654435761) & 0xFFFFFFFF
    return (len(plan.pos), len(plan.edges), plan.nfaces, round(s, 4), a,
            soft, hid)


def _dot_rows(a, b):
    """Broadcast Qt float32 dot products, including Apple Clang's FMA order."""
    a, b = np.broadcast_arrays(a, b)
    if _native.qt_hypot() == "libc++":
        values = _native.native.qt_dot_rows(
            np.ascontiguousarray(a, dtype=np.float32).reshape(-1, 3),
            np.ascontiguousarray(b, dtype=np.float32).reshape(-1, 3),
            "libc++")
        return values.reshape(a.shape[:-1])
    return (a[..., 0] * b[..., 0] + a[..., 1] * b[..., 1]) + a[..., 2] * b[..., 2]


def shade_factors(vp, vecs):
    """``vp._shade_factor`` of each row of ``vecs`` (N,3) float32 — Qt's
    normalized() from the kernel, the float32 dot with the light, then the
    same float rounding (``np.rint`` ties to even, as ``round``)."""
    n = len(vecs)
    if not n:
        return np.zeros(0)
    ln, unit, _u, _v = _native.native.qt_vector_probe(
        np.ascontiguousarray(vecs, dtype=np.float32), _native.qt_hypot())
    light = np.asarray(vp._LIGHT.toTuple(), dtype=np.float32)
    d = np.abs(_dot_rows(unit, light))
    f = np.rint((0.62 + 0.38 * d.astype(np.float64)) * 32.0) / 32.0
    # A NaN or infinite normal shades as a degenerate one (#1635).
    return np.where((ln.astype(np.float64) < 1e-9) | ~np.isfinite(f),
                    0.84375, f)


def shaded_colors(base, shade):
    """``vp._shaded_color`` rows: ``base`` (N,3) by ``shade`` (N,)."""
    return np.rint(np.minimum(1.0, base * shade[:, None]) * 64.0) / 64.0


def _ordered(codes_by_face):
    """The distinct codes of a per-face array (-1 = none) in the order
    their first face comes — the order a dict filled face by face keeps."""
    c = codes_by_face[codes_by_face >= 0]
    if not len(c):
        return []
    u, first = np.unique(c, return_index=True)
    return u[np.argsort(first, kind="stable")].tolist()


def _rows(stream, tri_code, code):
    """``stream`` rows (one per triangle) of triangles coded ``code``, as
    the bytes the face-by-face ``array("f")`` fill makes."""
    return stream[tri_code == code].tobytes()


def _corner_stream(tpos, extra):
    """Per triangle, per corner: position then ``extra`` (T, 3, k)."""
    t = len(tpos)
    out = np.empty((t, 3, 3 + extra.shape[2]), dtype=np.float32)
    out[:, :, :3] = tpos
    out[:, :, 3:] = extra
    return out


class LazyFingerprint:
    """A chunk's ``fp`` that is only worked out when compared — a per-face
    walk, and a lazy mesh's chunk is only checked against its fingerprint
    once the mesh is built. Compares, slices and extends as the tuple."""

    __slots__ = ("_args", "_suffix", "_value")

    def __init__(self, args, suffix=()):
        self._args = args
        self._suffix = suffix
        self._value = None

    def value(self) -> tuple:
        if self._value is None:
            self._value = fingerprint(*self._args) + self._suffix
            self._args = None
        return self._value

    def __add__(self, other):
        if self._value is not None:
            return self._value + tuple(other)
        return LazyFingerprint(self._args, self._suffix + tuple(other))

    def __eq__(self, other):
        if isinstance(other, LazyFingerprint):
            other = other.value()
        return self.value() == other

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash(self.value())

    def __getitem__(self, i):
        return self.value()[i]

    def __len__(self):
        return len(self.value())

    def __iter__(self):
        return iter(self.value())

    def __repr__(self):
        return f"LazyFingerprint({self.value()!r})"


def bake(vp, mesh, paint, msig, vkey, uid):
    """The chunk entry of deferred ``mesh`` inside a container of paint
    ``paint`` — ``Viewport._group_chunk``'s rebuild, from arrays."""
    ready = getattr(vp, "_prebaked", None)
    fresh = ready.pop((id(mesh), msig), None) if ready else None
    if fresh is None:
        # Another view of this document holds this very bake: its arrays do
        # (four views of a big model were four copies of them, past 16 GB).
        other = _live_bakes.get((id(mesh), msig))
        fresh = (other.as_baked if other is not None and other["mesh"] is mesh
                 else _bake(vp, mesh, paint, msig))
    entry = BakedEntry(fresh)
    entry.as_baked = fresh
    entry["vkey"], entry["uid"] = vkey, uid
    _live_bakes[(id(mesh), msig)] = entry
    return entry


class BakedEntry(dict):
    """A chunk entry of a lazy mesh: one view's own dict, which that view goes
    on to write its own keys in, and ``as_baked``, the fields as they left the
    bake, what another view's entry is made from."""


#: (mesh id, paint signature) → a live entry of that bake, in any view.
_live_bakes: weakref.WeakValueDictionary = weakref.WeakValueDictionary()


def _bake(vp, mesh, paint, msig):
    """:func:`bake`, all but the entry's number and the scene's version."""
    plan = lazy_mesh.plan_of(mesh)
    src = mesh.__dict__["_deferred_source"]
    table = _attrs_table(src)
    face_attr = np.asarray(src["face_attr"], dtype=np.int64)
    return _bake_arrays(
        vp, mesh, paint, msig, plan, _geometry(mesh, plan), table,
        face_attr, lambda drawn: DeferredFaces(mesh, drawn),
        LazyFingerprint((mesh, plan, table, face_attr)), None)


def _bake_arrays(vp, mesh, paint, msig, plan, geometry, table, face_attr,
                 faces_of, fp, built_faces):
    """The bake from ``plan`` and its face ``geometry`` (the kernel's),
    faces painted ``table[face_attr]``. ``faces_of(drawn)`` is the entry's
    ``faces``; ``built_faces``, when the mesh is built, its faces in plan
    order — for what still needs the objects (the round shade of curved
    surfaces, #131)."""
    from core.materials import back_is_default, effective_attrs
    from core.texture import face_uv_axes

    (normal, ln, cen, tris_v, tri_face, unit, tris_u,
     tri_face_u) = geometry
    nf = plan.nfaces
    pos32 = plan.pos.astype(np.float32)

    # Everything but the normal is decided by a face's attrs, i.e. by its
    # table entry (k; -1: no attrs): one row per entry.
    keys = [-1] + [k for k in np.unique(face_attr).tolist() if k >= 0]
    ent = []
    for k in keys:
        own = table[k] if k >= 0 else {}
        fattrs = effective_attrs(own, paint)
        tex = fattrs.get("texture")
        back = fattrs.get("back")
        e = {"hidden": bool(own.get("hidden")), "fattrs": fattrs,
             "textured": tex is not None and bool(tex.get("path")),
             "op": float(fattrs.get("opacity", 1.0)),
             "dback": back_is_default(fattrs), "back": None}
        col = fattrs.get("color")
        e["base"] = tuple(col) if col is not None else vp.DEFAULT_FACE_COLOR
        if isinstance(back, dict):
            bop = float(back.get("opacity", 1.0))
            btex = back.get("texture")
            if btex is not None and btex.get("path"):
                e["back"] = ("ttex" if bop < 0.999 else "tex", btex,
                             round(bop, 3))
            elif back.get("color") is not None:
                e["back"] = ("tcol" if bop < 0.999 else "vcol",
                             tuple(back["color"]), round(bop, 3))
        ckind = e["back"][0] if e["back"] else None
        e["fcull"] = 1 if ckind in ("tcol", "ttex") else 0
        ent.append(e)
    fk = np.searchsorted(np.asarray(keys, dtype=np.int64), face_attr)

    def per_key(name, dtype=bool):
        return np.array([e[name] for e in ent], dtype=dtype)[fk] \
            if nf else np.zeros(0, dtype=dtype)
    hidden = per_key("hidden")
    drawn = np.flatnonzero(~hidden)
    is_drawn = ~hidden
    faces = faces_of(drawn)
    draw_index = np.full(nf, -1, dtype=np.int64)
    draw_index[drawn] = np.arange(len(drawn))

    # The two triangle streams: by the plain normal (colour faces, pick)
    # and by the unit normal (textures, back sides).
    tfa = tri_face.astype(np.int64)
    tva = tris_v.astype(np.int64)
    tpa = pos32[tva]
    tfb = tri_face_u.astype(np.int64)
    tpb = pos32[tris_u.astype(np.int64)]
    has_tris = np.bincount(tfa, minlength=nf) > 0 if nf else \
        np.zeros(0, dtype=bool)

    # The shade of every face, by both normals, vectorized.
    shade_a = shade_factors(vp, normal)
    shade_bv = shade_factors(vp, unit)
    shade_b_vals, shade_ix = np.unique(shade_bv, return_inverse=True)
    shade_b = shade_b_vals.tolist()
    shade_ix = shade_ix.reshape(-1)

    # ---- back sides (two-side paint) -----------------------------------
    back_vcol_parts: list = []
    back_tex: dict = {}
    back_tcol: dict = {}
    back_ttex: dict = {}
    bcode = np.full(nf, -1, dtype=np.int64)       # face → back bucket
    b_rgb = np.zeros((nf, 3), dtype=np.float64)
    bnames: dict = {}                             # code → bucket key
    nbits_a = normal.view(np.uint32).reshape(nf, 3) if nf else \
        np.zeros((0, 3), np.uint32)

    def uv_maps(faces_ix, tex_of_key):
        """Per face of ``faces_ix``, its world→UV map (texture of its key,
        the plain normal): once per distinct pair. ``(gu, cu, gv, cv)``
        arrays, one row per face."""
        pairs = np.concatenate([fk[faces_ix][:, None].astype(np.uint32),
                                nbits_a[faces_ix]], axis=1)
        u, inv = np.unique(pairs, axis=0, return_inverse=True)
        gu = np.empty((len(u), 3), np.float32)
        gv = np.empty((len(u), 3), np.float32)
        cu = np.empty(len(u))
        cv = np.empty(len(u))
        for j, r in enumerate(u):
            n = QVector3D(*r[1:].astype(np.uint32).view(np.float32).tolist())
            m = face_uv_axes(tex_of_key[int(r[0])], n)
            gu[j], cu[j], gv[j], cv[j] = m[0].toTuple(), m[1], \
                m[2].toTuple(), m[3]
        inv = inv.reshape(-1)
        out = np.full(nf, -1, dtype=np.int64)
        out[faces_ix] = inv
        return out, (gu, cu, gv, cv)

    def uv_stream(face_map, maps):
        """Unit-normal triangles with ``u, v`` per corner (rows of faces
        without a map: zeros)."""
        uv = np.zeros((len(tpb), 3, 2), dtype=np.float32)
        tm = face_map[tfb] if len(tfb) else np.zeros(0, np.int64)
        rows = np.flatnonzero(tm >= 0)
        if len(rows):
            gu, cu, gv, cv = maps
            mi = tm[rows]
            P = tpb[rows]
            g = gu[mi][:, None, :]
            du = _dot_rows(P, g)
            g = gv[mi][:, None, :]
            dv = _dot_rows(P, g)
            uv[rows, :, 0] = (du.astype(np.float64)
                              + cu[mi][:, None]).astype(np.float32)
            uv[rows, :, 1] = (dv.astype(np.float64)
                              + cv[mi][:, None]).astype(np.float32)
        return _corner_stream(tpb, uv)

    kinds_b = np.array([e["back"][0] if e["back"] else "" for e in ent])
    fkind_b = kinds_b[fk] if nf else np.zeros(0, dtype=kinds_b.dtype)
    # Colour backs: the bucket is the key's; the shade the unit normal's.
    cb = np.flatnonzero(is_drawn & np.isin(fkind_b, ["vcol", "tcol"]))
    if len(cb):
        bases_b = np.array([e["back"][1][:3] if e["back"] and e["back"][0]
                            in ("vcol", "tcol") else (0.0, 0.0, 0.0)
                            for e in ent], dtype=np.float64)
        b_rgb[cb] = shaded_colors(bases_b[fk[cb]], shade_bv[cb])
        key_code = {}
        for i, e in enumerate(ent):
            if e["back"] and e["back"][0] in ("vcol", "tcol"):
                name = ("bvcol",) if e["back"][0] == "vcol" else \
                    ("btcol", e["back"][2])
                key_code[i] = bnames.setdefault(name, len(bnames))
        kc = np.full(len(ent), -1, dtype=np.int64)
        for i, c in key_code.items():
            kc[i] = c
        bcode[cb] = kc[fk[cb]]
    # Textured backs: the bucket is (texture, shade of the unit normal).
    tb = np.flatnonzero(is_drawn & np.isin(fkind_b, ["tex", "ttex"]))
    b_map = np.full(nf, -1, dtype=np.int64)
    b_maps = None
    if len(tb):
        pairs = np.stack([fk[tb], shade_ix[tb]], axis=1)
        u, inv = np.unique(pairs, axis=0, return_inverse=True)
        codes = []
        for k, si in u.tolist():
            kind, btex, bop = ent[k]["back"]
            tkey = (btex["path"], shade_b[si])
            name = ("btex", tkey) if kind == "tex" else ("bttex", (tkey, bop))
            codes.append(bnames.setdefault(name, len(bnames)))
        bcode[tb] = np.asarray(codes, dtype=np.int64)[inv.reshape(-1)]
        tex_b = [e["back"][1] if e["back"] else None for e in ent]
        b_map, b_maps = uv_maps(tb, tex_b)
    # The buckets in the order their first face fills them.
    names_of = {c: n for n, c in bnames.items()}
    bt_code = bcode[tfb] if len(tfb) else np.zeros(0, dtype=np.int64)
    if len(cb):
        col_b = _corner_stream(tpb, np.repeat(b_rgb[tfb][:, None, :], 3,
                                              axis=1))
    if len(tb):
        uvs_b = uv_stream(b_map, b_maps)
    for code in _ordered(bcode):
        name = names_of[code]
        if name[0] == "bvcol":
            back_vcol_parts.append(_rows(col_b, bt_code, code))
        elif name[0] == "btcol":
            back_tcol.setdefault(name[1], []).append(
                _rows(col_b, bt_code, code))
        elif name[0] == "btex":
            back_tex.setdefault(name[1], []).append(
                _rows(uvs_b, bt_code, code))
        else:
            back_ttex.setdefault(name[1], []).append(
                _rows(uvs_b, bt_code, code))

    # ---- fronts ---------------------------------------------------------
    textured = per_key("textured") & is_drawn
    plain = ~per_key("textured") & is_drawn
    op = per_key("op", np.float64)
    fcull = per_key("fcull", np.int64)
    by_texture: dict = {}
    by_ttexture: dict = {}
    tcode = np.full(nf, -1, dtype=np.int64)
    tnames: dict = {}
    tf_ix = np.flatnonzero(textured)
    if len(tf_ix):
        pairs = np.stack([fk[tf_ix], shade_ix[tf_ix]], axis=1)
        u, inv = np.unique(pairs, axis=0, return_inverse=True)
        codes = []
        for k, si in u.tolist():
            e = ent[k]
            tkey = (e["fattrs"]["texture"]["path"], shade_b[si])
            name = (tkey,) if e["op"] >= 0.999 else \
                ((round(e["op"], 3), int(e["fcull"])), tkey)
            codes.append(tnames.setdefault(name, len(tnames)))
        tcode[tf_ix] = np.asarray(codes, dtype=np.int64)[inv.reshape(-1)]
        tex_f = [e["fattrs"].get("texture") for e in ent]
        f_map, f_maps = uv_maps(tf_ix, tex_f)
        uvs_f = uv_stream(f_map, f_maps)
        tt_code = tcode[tfb]
    tnames_of = {c: n for n, c in tnames.items()}
    for code in _ordered(tcode):
        name = tnames_of[code]
        rows = _rows(uvs_f, tt_code, code)
        if len(name) == 1:
            by_texture[name[0]] = rows
        else:
            by_ttexture.setdefault(name[0], {})[name[1]] = rows

    # Colour faces: their shade by the plain normal.
    f_rgb = np.zeros((nf, 3), dtype=np.float64)
    pf = np.flatnonzero(plain)
    if len(pf):
        # RGB only: an imported colour may carry its alpha as a fourth
        # value (opacity is its own attr), which the object bake ignores.
        bases = np.array([e["base"][:3] for e in ent], dtype=np.float64)
        f_rgb[pf] = shaded_colors(bases[fk[pf]], shade_a[pf])
    ccode = np.full(nf, -1, dtype=np.int64)     # 0 vcol, 1 fvcol, 2+ tcol
    cnames = {}
    translucent = plain & (op < 0.999)
    ccode[plain & ~translucent & (fcull == 1)] = 1
    ccode[plain & ~translucent & (fcull == 0)] = 0
    for f in np.flatnonzero(translucent).tolist():
        key = (round(float(op[f]), 3), int(fcull[f]))
        ccode[f] = cnames.setdefault(key, 2 + len(cnames))
    cnames_of = {c: n for n, c in cnames.items()}
    ct_code = ccode[tfa] if len(tfa) else np.zeros(0, dtype=np.int64)
    col_a = _corner_stream(tpa, np.repeat(f_rgb[tfa][:, None, :], 3, axis=1))
    if built_faces is not None and len(pf):
        _round_curved(vp, mesh, built_faces, plain, ent, fk, f_rgb, tfa,
                      tpa, col_a, plan)
    vcol = _rows(col_a, ct_code, 0)
    fcull_vcol = _rows(col_a, ct_code, 1)
    tcol = {}
    for code in _ordered(np.where(ccode >= 2, ccode, -1)):
        tcol[cnames_of[code]] = _rows(col_a, ct_code, code)

    # Pick triangles, areas, the default-back tint.
    areas = (0.5 * ln.astype(np.float64))[drawn]
    tkeep = is_drawn[tfa] if len(tfa) else np.zeros(0, dtype=bool)
    tf = tfa[tkeep]
    dback = is_drawn & has_tris & per_key("dback")
    if len(tf):
        t = tpa[tkeep].astype(np.float64)
        v0, e1, e2 = t[:, 0], t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
        tri_ent_a = draw_index[tf]
        dback_raw = (t[dback[tf]].astype(np.float32).tobytes()
                     if dback.any() else b"")
    else:
        v0 = e1 = e2 = tri_ent_a = None
        dback_raw = b""
    by_texture_b = by_texture
    by_ttexture_b = by_ttexture

    # Edges: hard ones drawn, soft ones kept for the silhouettes with the
    # normal and centroid of their (one or two) faces.
    vis = ~plan.hidden
    ef_n = np.diff(plan.ef_start)
    hard = np.flatnonzero(vis & ~plan.soft)
    edges_data = pos32[plan.edges[hard]].reshape(-1).tobytes() \
        if len(hard) else b""
    softs = np.flatnonzero(vis & plan.soft & ((ef_n == 1) | (ef_n == 2)))
    # The layer each drawn edge carries of its own (None: its object's), in
    # the order of ``edges`` and of ``soft_pts``: what a sheet inks a line
    # with, read here so the hidden-line pass need not walk the mesh.
    edge_layer = [plan.layer[int(k)] for k in hard]
    soft_layer = [plan.layer[int(k)] for k in softs]
    fn = normal.astype(np.float64)
    fc = cen.astype(np.float64)
    short = np.isnan(fc[:, 0]) if nf else np.zeros(0, dtype=bool)
    if short.any():                       # under 3 corners: Face.centroid
        rs = np.concatenate([[0], np.cumsum(plan.ring_sizes)])
        fr = np.concatenate([[0], np.cumsum(plan.ring_counts)])
        for f in np.flatnonzero(short).tolist():
            idx = plan.corners[int(rs[fr[f]]):int(rs[fr[f] + 1])].tolist()
            if idx:
                p = pos32[idx].astype(np.float64)
                cnt = len(idx)
                c = [sum(p[:, k].tolist()) / cnt for k in range(3)]
            else:
                c = [0.0, 0.0, 0.0]
            fc[f] = np.float32(c)
    if len(softs):
        f0 = plan.ef_face[plan.ef_start[softs]]
        two = ef_n[softs] == 2
        f1 = np.where(two, plan.ef_face[np.minimum(plan.ef_start[softs] + 1,
                                                   len(plan.ef_face) - 1)],
                      f0)
        soft_pts = pos32[plan.edges[softs]].reshape(-1, 6)
        soft_n0, soft_c0 = fn[f0], fc[f0]
        from core.profile_edges import plan_normal_signs
        soft_n1 = fn[f1] * plan_normal_signs(plan)[softs, None]
        soft_c1 = fc[f1]
        soft_single = ~two
    else:
        soft_pts = None
        soft_n0 = soft_c0 = soft_n1 = soft_c1 = np.zeros((0,))
        soft_single = np.zeros(0, dtype=bool)

    blo = bhi = None
    if v0 is not None:
        allv = np.concatenate((v0, v0 + e1, v0 + e2))
        blo, bhi = allv.min(axis=0), allv.max(axis=0)
    if len(edges_data):
        ea = np.frombuffer(edges_data, dtype=np.float32).reshape(-1, 3)
        elo, ehi = ea.min(axis=0), ea.max(axis=0)
        blo = elo if blo is None else np.minimum(blo, elo)
        bhi = ehi if bhi is None else np.maximum(bhi, ehi)
    bbox = (((float(blo[0]), float(blo[1]), float(blo[2])),
             (float(bhi[0]), float(bhi[1]), float(bhi[2])))
            if blo is not None else None)
    nv = len(plan.pos)
    idxs = sorted({k * max(nv - 1, 0) // 31 for k in range(32)}) if nv else []
    samples = [(i, tuple(plan.pos[i].tolist())) for i in idxs]
    return {"fp": fp, "vkey": None, "rev": 0, "uid": None,
            "msig": msig, "serial": None,
            "flags_gen": getattr(mesh, "_flags_gen", 0),
            "nv": nv, "ne": len(plan.edges), "nf": nf,
            "samples": samples, "coordsum": _coordsum(plan), "bbox": bbox,
            "obb": None,
            "edges": edges_data,
            "vcol": vcol,
            "by_texture": by_texture_b,
            "tcol": tcol,
            "ttex": {(pth, a, fc_): v
                     for (a, fc_), d in by_ttexture_b.items()
                     for pth, v in d.items()},
            "back_vcol": b"".join(back_vcol_parts),
            "back_tex": {k: b"".join(v) for k, v in back_tex.items()},
            "back_tcol": {k: b"".join(v) for k, v in back_tcol.items()},
            "back_ttex": {k: b"".join(v) for k, v in back_ttex.items()},
            "fvcol": fcull_vcol,
            "dback": dback_raw,
            "faces": faces,
            "areas": areas,
            "v0": v0, "e1": e1, "e2": e2, "tri_ent": tri_ent_a,
            "soft_pts": soft_pts,
            "soft_n0": soft_n0, "soft_c0": soft_c0,
            "soft_n1": soft_n1, "soft_c1": soft_c1,
            "soft_single": soft_single,
            "edge_layer": edge_layer, "soft_layer": soft_layer,
            "mesh": mesh}


def _round_curved(vp, mesh, faces, plain, ent, fk, f_rgb, tfa, tpa, col_a,
                  plan=None):
    """The colour rows of the faces on a curved surface (a soft edge joins
    them to another face) shaded corner by corner, as the object bake does
    (``views.viewport._smooth_vcol``, #131): written into ``col_a`` in
    place, so every bucket the rows go to takes them.

    A corner's colour is the face's flat colour or its paint times a shade
    the geometry alone decides. The shades are worked out once per mesh
    content (:func:`_curved_shades`) and only the paint is applied here:
    painting a 43 000-face truck re-shaded every corner of its curved
    bodywork in Python, ~3 s for each new paint (28-11)."""
    shades = _curved_shades(vp, mesh, faces, tfa, tpa, plan)
    if shades is None:
        return
    rows, flat, shade, face_of = shades
    sel = plain[face_of]
    if not sel.any():
        return
    rows, flat, shade, face_of = rows[sel], flat[sel], shade[sel], face_of[sel]
    bases = np.array([e["base"][:3] for e in ent], dtype=np.float64)
    base = bases[fk[face_of]][:, None, :]
    rgb = np.where(flat[:, :, None], f_rgb[face_of][:, None, :],
                   np.minimum(1.0, base * shade[:, :, None]))
    col_a[rows, :, 3:6] = rgb.astype(np.float32)


def _curved_shades(vp, mesh, faces, tfa, tpa, plan=None):
    """``(rows, flat, shade, face_of)`` of ``mesh``'s curved faces: for
    each of their triangles (a row of the corner stream), whether each
    corner keeps the flat colour and the shade it takes otherwise, and the
    face it belongs to — or ``None`` when no face is curved. Kept on the
    mesh while its serial, counts, sampled vertices and soft edges say
    nothing changed."""
    from formats.meshexport import SmoothNormals
    from views.viewport import _curved_faces
    verts = mesh.vertices
    n = len(verts)
    light = vp._LIGHT
    # Softening is the one change to what shades a corner that bumps no
    # serial: the soft edges are in the key, by index.
    soft = 0
    for i, e in enumerate(mesh.edges):
        if getattr(e, "soft", False):
            soft ^= ((i + 1) * 2654435761) & 0xFFFFFFFF
    key = (getattr(mesh, "_mut_serial", None), n, len(mesh.edges),
           len(mesh.faces), soft, getattr(mesh, "_winding_rev", 0),
           len(faces), len(tfa), (light.x(), light.y(), light.z()),
           tuple(verts[i].position.toTuple()
                 for i in sorted({0, n // 3, 2 * n // 3, n - 1}) if n))
    keep = key[0] is not None
    memo = getattr(mesh, "_curved_shades", None)
    if keep and memo is not None and memo[0] == key:
        return memo[1]
    out = None
    curved = _curved_faces(mesh)
    index = {id(f): i for i, f in enumerate(faces)}
    ix = sorted(index[id(f)] for f in curved if id(f) in index)
    if ix:
        try:
            out = _curved_shades_np(mesh, faces, ix, tfa, tpa, light, plan)
            ix = []                     # done: skip the per-face walk
        except Exception:  # noqa: BLE001 — the walk below still answers
            import logging
            logging.getLogger("ingetrazo").exception(
                "curved shades: the array pass failed; per-face walk")
            out = None
    if ix:
        order = np.argsort(tfa, kind="stable")
        starts = np.searchsorted(tfa[order], np.asarray(ix), side="left")
        ends = np.searchsorted(tfa[order], np.asarray(ix), side="right")
        smoother = SmoothNormals()
        all_rows, all_flat, all_shade, all_face = [], [], [], []
        for i, a, b in zip(ix, starts.tolist(), ends.tolist()):
            rows = order[a:b]
            if not len(rows):
                continue
            tris = [tuple(tuple(c) for c in tri)
                    for tri in tpa[rows].astype(np.float64).tolist()]
            fl, sh = _corner_shades(faces[i], smoother, tris, light)
            all_rows.append(rows)
            all_flat.append(fl)
            all_shade.append(sh)
            all_face.append(np.full(len(rows), i, dtype=np.int64))
        if all_rows:
            out = (np.concatenate(all_rows),
                   np.concatenate(all_flat).reshape(-1, 3),
                   np.concatenate(all_shade).reshape(-1, 3),
                   np.concatenate(all_face))
    if keep:
        try:
            mesh._curved_shades = (key, out)
        except AttributeError:
            pass
    return out


def _curved_shades_np(mesh, faces, ix, tfa, tpa, light, plan=None):
    """:func:`_curved_shades`'s answer worked out over arrays (#1878): the
    per-face walk through :class:`formats.meshexport.SmoothNormals` cost
    ~0.07 ms a face, most of the first frame after an extension replaced a
    smooth surface of a few thousand faces.

    The same rule, step for step: around each vertex the faces that soft
    edges join through it form groups (here by label propagation instead
    of one union-find per vertex); a group of two or more sums its faces'
    flat normals, each turned to agree with the group's reference, and every
    member takes that sum, turned to agree with its own normal. A corner
    keeps the flat colour when it has no group or its normal is the face's
    own (dot > 0.99999); otherwise its shade is ``0.62 + 0.38·|n·light|``.
    The reference is the group's largest normal, so the answer does not
    hang on the order the faces come in."""
    verts = mesh.vertices
    whole = (plan is not None and len(plan.edges) == len(mesh.edges)
             and len(plan.pos) == len(verts)
             and len(plan.ring_counts) == len(faces)
             and not (plan.ef_face < 0).any())
    if whole:
        # The bake's own arrays: the soft edges and their faces, no walk.
        nf_e = np.diff(plan.ef_start)
        live = np.flatnonzero(plan.soft & (nf_e >= 2))
        if not len(live):
            return None
        k = nf_e[live]
        face_rows = np.concatenate([np.arange(plan.ef_start[i],
                                              plan.ef_start[i + 1])
                                    for i in live.tolist()])
        e_faces = plan.ef_face[face_rows]
        e_of = np.repeat(np.arange(len(live)), k)
        start = np.concatenate([[0], np.cumsum(k)[:-1]])
        nodes_v, nodes_f, la, lb = [], [], [], []
        base = 0
        for end in (0, 1):
            v_end = plan.edges[live, end]
            nodes_v.append(np.repeat(v_end, k))
            nodes_f.append(e_faces)
            pos_in = np.arange(len(e_faces))
            other = pos_in[pos_in != start[e_of]]
            la.append(base + start[e_of[other]])
            lb.append(base + other)
            base += len(e_faces)
        nv = np.concatenate(nodes_v)
        nf = np.concatenate(nodes_f)
        la = np.concatenate(la)
        lb = np.concatenate(lb)
        return _curved_shades_finish(nv, nf, la, lb, faces, ix, tfa, tpa,
                                     light, plan.pos)
    vid = {id(v): i for i, v in enumerate(verts)}
    fid = {id(f): i for i, f in enumerate(faces)}
    # Links (vertex, face) — (vertex, face) through every soft edge.
    la, lb, nodes_v, nodes_f = [], [], [], []
    for e in mesh.edges:
        if not getattr(e, "soft", False) or len(e.faces) < 2:
            continue
        fs = [fid.get(id(f)) for f in e.faces]
        if any(f is None for f in fs):
            raise ValueError("a soft edge's face is not in the bake")
        for v in (e.v0, e.v1) if hasattr(e, "v0") else (e.a, e.b):
            i = vid[id(v)]
            for f in fs:
                nodes_v.append(i)
                nodes_f.append(f)
            first = len(nodes_v) - len(fs)
            for k in range(1, len(fs)):
                la.append(first)
                lb.append(first + k)
    if not la:
        return None
    pos = np.array([v.position.toTuple() for v in verts], dtype=np.float32)
    return _curved_shades_finish(np.asarray(nodes_v, dtype=np.int64),
                                 np.asarray(nodes_f, dtype=np.int64),
                                 np.asarray(la, dtype=np.int64),
                                 np.asarray(lb, dtype=np.int64),
                                 faces, ix, tfa, tpa, light, pos)


def _curved_shades_finish(nv, nf, la, lb, faces, ix, tfa, tpa, light, pos):
    """The second half of :func:`_curved_shades_np`: from the (vertex,
    face) nodes and their links to the corners' flags and shades."""
    # One node per distinct (vertex, face): repeated pairs share a label.
    key = nv * (len(faces) + 1) + nf
    ukey, node = np.unique(key, return_inverse=True)
    node = node.reshape(-1)
    a = node[la]
    b = node[lb]
    label = np.arange(len(ukey))
    while True:                          # propagate the smallest label
        m = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, a, m)
        np.minimum.at(new, b, m)
        new = new[new]                   # jump: converge in a few rounds
        if np.array_equal(new, label):
            break
        label = new
    u_v = ukey // (len(faces) + 1)
    u_f = ukey % (len(faces) + 1)
    # The faces' flat normals, as SmoothNormals.flat takes them.
    need = np.unique(u_f)
    fn = np.zeros((len(faces), 3), dtype=np.float64)
    for i in need.tolist():
        fn[i] = faces[i].normal().toTuple()
    n_node = fn[u_f]
    # Group reference: its largest normal, (x, y, z) compared in that
    # order — as SmoothNormals takes it, and whatever order the nodes are
    # in (where three faces meet a seam the reference changes the sum).
    order = np.lexsort((n_node[:, 2], n_node[:, 1], n_node[:, 0], label))
    order = order[::-1]             # largest first in each group
    first_of = np.full(len(ukey), -1, dtype=np.int64)
    lab_sorted = label[order]
    starts = np.flatnonzero(np.r_[True, lab_sorted[1:] != lab_sorted[:-1]])
    first_of[lab_sorted[starts]] = order[starts]
    ref = n_node[first_of[label]]
    sign = np.where((n_node * ref).sum(1) >= 0, 1.0, -1.0)
    total = np.zeros((len(ukey), 3))
    np.add.at(total, label, n_node * sign[:, None])
    count = np.bincount(label, minlength=len(ukey))
    s_lab = total[label]
    length = np.linalg.norm(s_lab, axis=1)
    ok = (count[label] >= 2) & (length >= 1e-9)
    unit = s_lab / np.maximum(length, 1e-300)[:, None]
    turn = np.where((n_node * unit).sum(1) >= 0, 1.0, -1.0)
    nrm = (unit * turn[:, None]).astype(np.float32)
    # Each corner of the curved faces' triangles: its vertex by position.
    pos = np.ascontiguousarray(pos, dtype=np.float32)
    pkey = pos.view(np.dtype((np.void, 12))).ravel()
    porder = np.argsort(pkey)
    psorted = pkey[porder]
    ixa = np.asarray(ix, dtype=np.int64)
    sel = np.isin(tfa, ixa)
    rows = np.flatnonzero(sel)
    rows = rows[np.argsort(tfa[rows], kind="stable")]
    corner = np.ascontiguousarray(tpa[rows].astype(np.float32)
                                  ).reshape(-1, 3)
    ckey = corner.view(np.dtype((np.void, 12))).ravel()
    at = np.searchsorted(psorted, ckey)
    at = np.minimum(at, len(psorted) - 1)
    found = psorted[at] == ckey
    cv = porder[at]
    cf = np.repeat(tfa[rows], 3)
    nkey = cv * (len(faces) + 1) + cf
    j = np.searchsorted(ukey, nkey)
    j = np.minimum(j, len(ukey) - 1)
    has = found & (ukey[j] == nkey) & ok[j]
    flat_f = fn[cf].astype(np.float32)
    cn = nrm[j]
    dflat = _dot_rows(cn, flat_f)
    keep_flat = ~has | (dflat > 0.99999)
    lt = np.asarray(light.toTuple(), dtype=np.float32)
    # The dot products in single precision, as QVector3D takes them (with
    # Apple Clang's FMA order on macOS); the shade itself in double, as the
    # per-face walk works it out.
    d = np.abs(_dot_rows(cn, lt)).astype(np.float64)
    shade = np.where(keep_flat, 1.0, 0.62 + 0.38 * d)
    return (rows, keep_flat.reshape(-1, 3),
            shade.astype(np.float64).reshape(-1, 3), tfa[rows].astype(np.int64))


def _corner_shades(face, smoother, tris, light):
    """Per corner of ``tris``: does it keep the flat colour, and its shade
    otherwise — the geometric half of ``views.viewport._smooth_vcol``,
    which it must follow step for step."""
    from PySide6.QtGui import QVector3D
    corners = smoother.corners(face)
    flat = smoother.flat(face)
    at: dict = {}
    fl: list = []
    sh: list = []
    for tri in tris:
        for p in tri:
            hit = at.get(p)
            if hit is None:
                nrm = corners.get(p)
                if nrm is None or QVector3D.dotProduct(nrm, flat) > 0.99999:
                    hit = (True, 1.0)
                else:
                    d = abs(QVector3D.dotProduct(nrm, light))
                    hit = (False, 0.62 + 0.38 * d)
                at[p] = hit
            fl.append(hit[0])
            sh.append(hit[1])
    return np.asarray(fl, dtype=bool), np.asarray(sh, dtype=np.float64)


#: A built mesh is baked from arrays from this many faces on: below, the
#: walk that reads it into arrays is most of the work anyway.
BUILT_MIN_FACES = 500


def can_bake_built(mesh, min_faces: int | None = None) -> bool:
    """Whether built ``mesh`` can be baked from arrays by this engine —
    from ``min_faces`` faces on (default ``BUILT_MIN_FACES``)."""
    if min_faces is None:
        min_faces = BUILT_MIN_FACES
    return (type(mesh) is not DeferredMesh
            and _native.native is not None
            and _native.qt_hypot() is not None
            and len(mesh.faces) >= min_faces)


def built_plan(mesh, faces=None, edges=None):
    """``(plan, table, face_attr, faces)``: built ``mesh`` read into the
    arrays a lazy mesh's plan holds — its vertices, edges and faces in
    their own order, so the bake comes out as the object bake would.

    ``faces``/``edges`` (lists, in mesh order) bake a PART of the mesh —
    the Move preview's two halves: what stays and what rides the drag.
    An edge then lists only the faces of the part."""
    from core.lazy_mesh import Plan
    verts = mesh.vertices
    vid = {id(v): i for i, v in enumerate(verts)}
    pos = np.fromiter((c for v in verts for c in v.position.toTuple()),
                      dtype=np.float64, count=3 * len(verts)).reshape(-1, 3)
    part = faces is not None
    faces = list(mesh.faces) if faces is None else list(faces)
    fid = {id(f): i for i, f in enumerate(faces)}
    corners: list = []
    sizes: list = []
    counts: list = []
    table: list = []
    tix: dict = {}
    face_attr = np.full(len(faces), -1, dtype=np.int64)
    for i, f in enumerate(faces):
        n = 0
        for loop in (f.loop, *f.hole_loops):
            corners.extend(vid[id(v)] for v in loop)
            sizes.append(len(loop))
            n += 1
        counts.append(n)
        at = f.attrs
        if at:
            k = tix.get(id(at))
            if k is None:
                k = tix[id(at)] = len(table)
                table.append(at)
            face_attr[i] = k
    edges = list(mesh.edges) if edges is None else list(edges)
    ne = len(edges)
    e_ab = np.fromiter((vid[id(v)] for e in edges for v in (e.v0, e.v1)),
                       dtype=np.int64, count=2 * ne).reshape(-1, 2)
    soft = np.fromiter((bool(getattr(e, "soft", False)) for e in edges),
                       dtype=bool, count=ne)
    hidden = np.fromiter((bool(getattr(e, "hidden", False)) for e in edges),
                         dtype=bool, count=ne)
    curve = [getattr(e, "curve", None) for e in edges]
    layer = [getattr(e, "layer", None) for e in edges]
    if part:
        lists = [[fid[id(f)] for f in e.faces if id(f) in fid]
                 for e in edges]
        ef_n = np.fromiter((len(x) for x in lists), dtype=np.int64,
                           count=ne)
        ef_face = np.fromiter((i for x in lists for i in x),
                              dtype=np.int64, count=int(ef_n.sum()))
    else:
        ef_n = np.fromiter((len(e.faces) for e in edges), dtype=np.int64,
                           count=ne)
        ef_face = np.fromiter((fid.get(id(f), -1) for e in edges
                               for f in e.faces),
                              dtype=np.int64, count=int(ef_n.sum()))
    plan = Plan(pos=pos, edges=e_ab, soft=soft, hidden=hidden, curve=curve,
                layer=layer,
                corners=np.asarray(corners, dtype=np.int64),
                ring_sizes=np.asarray(sizes, dtype=np.int64),
                ring_counts=np.asarray(counts, dtype=np.int64),
                ef_start=np.concatenate([[0], np.cumsum(ef_n)]).astype(
                    np.int64),
                ef_face=ef_face)
    return plan, table, face_attr, faces


def bake_built(vp, mesh, paint, msig, fp, faces=None, edges=None):
    """The chunk fields of BUILT ``mesh`` (the one open for editing, most
    often) baked from arrays: read into a plan (~25 ms for 15 800 faces),
    the face geometry from the kernel, the rest in NumPy — the object bake
    walked every face in Python on every edit (~0.4 s warm, ~1.3 s after
    a Move of the whole 15 799-face flag of the Plaza Yanque, 18-11).
    ``fp`` is the object fingerprint the caller took; ``faces``/``edges``
    a part of the mesh (see :func:`built_plan`)."""
    plan, table, face_attr, faces = built_plan(mesh, faces, edges)
    if len(plan.ef_face) and int(plan.ef_face.min()) < 0:
        return None          # an edge still lists a face gone from the mesh
    geometry = _native.native.face_geometry(
        plan.pos.astype(np.float32), plan.corners, plan.ring_sizes,
        plan.ring_counts, _native.qt_hypot(), sys.version_info >= (3, 12))
    return _bake_arrays(
        vp, mesh, paint, msig, plan, geometry, table, face_attr,
        lambda drawn: [faces[i] for i in drawn.tolist()], fp, faces)


def _coordsum(plan) -> float:
    p = plan.pos
    if not len(p):
        return 0.0
    return float(np.cumsum(p[:, 0] + p[:, 1] * 1.000003
                           + p[:, 2] * 1.000007)[-1])


class LazyPairs:
    """``[(face, owner) for face in faces]`` of a :class:`DeferredFaces`,
    made one by one when asked for."""

    __slots__ = ("faces", "owner")

    def __init__(self, faces, owner):
        self.faces = faces
        self.owner = owner

    def __len__(self):
        return len(self.faces)

    def __getitem__(self, i):
        return (self.faces[i], self.owner)

    def owner_at(self, _i):
        return self.owner

    def __iter__(self):
        owner = self.owner
        return ((f, owner) for f in self.faces)

    def layer_at(self, i):
        """``(the face's own layer or None, owner)`` — see
        :meth:`DeferredFaces.layer_at`."""
        faces = self.faces
        if hasattr(faces, "layer_at"):
            return faces.layer_at(i), self.owner
        return (getattr(faces[i], "attrs", None) or {}).get("layer"), \
            self.owner


class PickEntities:
    """The pick index's ``entities`` — one list of ``(face, owner)`` — kept
    as the pieces it is made of, so a lazy mesh's faces are only built
    when a pick lands on one. Only used once a lazy piece is in."""

    __slots__ = ("_parts", "_starts", "_len")

    def __init__(self, first=()):
        self._parts: list = []
        self._starts: list = []
        self._len = 0
        self.extend(first)

    def extend(self, seq):
        if isinstance(seq, PickEntities):
            for part in seq._parts:
                self.extend(part)
            return
        n = len(seq)
        if n:
            self._parts.append(seq)
            self._starts.append(self._len)
            self._len += n

    def __len__(self):
        return self._len

    def __bool__(self):
        return self._len > 0

    def __getitem__(self, i):
        import bisect
        i = int(i)
        if i < 0:
            i += self._len
        if not 0 <= i < self._len:
            raise IndexError(i)
        k = bisect.bisect_right(self._starts, i) - 1
        return self._parts[k][i - self._starts[k]]

    def owner_at(self, i):
        """The owner half of entity ``i``, with no face made for it."""
        import bisect
        i = int(i)
        if i < 0:
            i += self._len
        k = bisect.bisect_right(self._starts, i) - 1
        part = self._parts[k]
        j = i - self._starts[k]
        return part.owner_at(j) if isinstance(part, LazyPairs) else part[j][1]

    def __iter__(self):
        for part in self._parts:
            yield from part

    def layer_at(self, i):
        """``(the face's own layer or None, owner)`` of entity ``i``,
        without building a lazy mesh for it."""
        import bisect
        i = int(i)
        k = bisect.bisect_right(self._starts, i) - 1
        part, j = self._parts[k], i - self._starts[k]
        if hasattr(part, "layer_at"):
            return part.layer_at(j)
        face, owner = part[j]
        return (getattr(face, "attrs", None) or {}).get("layer"), owner
