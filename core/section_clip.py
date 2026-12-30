# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A group's own section cut, as geometry (#1776).

The model's cut is the renderer's: one set of clip planes for everything
drawn (``gl_ClipDistance``). A group's plane cuts that group alone, and the
model is drawn from buffers that hold every group at once, so its cut is
made here instead: the group's drawn arrays — faces of every kind, edges,
the pick triangles — are clipped on the CPU, once per pose of the plane,
and drawn, picked and snapped as they come out.

Every array is a run of vertices whose first three floats are the world
position and the rest (colour, texture coordinates) is interpolated along
with it. A point ON a plane is kept, as the renderer keeps it. Triangles
keep their winding; a triangle with one corner past a plane becomes one
triangle, with two corners kept it becomes two.
"""
from __future__ import annotations

import numpy as np

#: Within this of a plane a corner counts as on it (kept): the corners the
#: clip itself made, cut again by the next plane, never come out a sliver.
_ON = 1e-9


def plane_rows(planes) -> list:
    """``[(normal (3,), offset)]`` of planes with ``normal``/``point``
    (QVector3D): ``p @ normal - offset > 0`` is the HIDDEN side."""
    rows = []
    for sp in planes or ():
        n = np.array([sp.normal.x(), sp.normal.y(), sp.normal.z()],
                     dtype=np.float64)
        o = np.array([sp.point.x(), sp.point.y(), sp.point.z()],
                     dtype=np.float64)
        rows.append((n, float(n @ o)))
    return rows


def clip_triangle_array(tris, rows):
    """Clip ``tris`` ((T, 3, S): three corners of S floats, position
    first) by every plane of ``rows``: ``(out (T', 3, S), source (T',))`` —
    the kept pieces and the triangle each came from."""
    out = np.asarray(tris, dtype=np.float64)
    src = np.arange(len(out), dtype=np.int64)
    for n, c in rows:
        if not len(out):
            break
        out, keep = _clip_once(out, n, c)
        src = src[keep]
    return out, src


def _clip_once(tris, n, c):
    d = tris[:, :, :3] @ n - c                       # (T, 3), > 0 hidden
    d = np.where(np.abs(d) < _ON, 0.0, d)
    inside = d <= 0.0
    k = inside.sum(axis=1)
    whole = k == 3
    pieces = [tris[whole]]
    sources = [np.nonzero(whole)[0]]
    # One corner kept: it, and the two points where its sides cross.
    one = np.nonzero(k == 1)[0]
    if len(one):
        first = np.argmax(inside[one], axis=1)
        a, b, cc = _rotated(tris[one], d[one], first)
        pa, pb, pc = a
        da, db, dc = b
        ab = pa + (pb - pa) * (da / (da - db))[:, None]
        ac = pa + (pc - pa) * (da / (da - dc))[:, None]
        pieces.append(np.stack([pa, ab, ac], axis=1))
        sources.append(one)
    # Two corners kept: the quad between them and the crossings, in two.
    two = np.nonzero(k == 2)[0]
    if len(two):
        first = np.argmax(~inside[two], axis=1)      # the corner cut off
        a, b, _cc = _rotated(tris[two], d[two], first)
        po, p1, p2 = a
        do, d1, d2 = b
        q1 = po + (p1 - po) * (do / (do - d1))[:, None]
        q2 = po + (p2 - po) * (do / (do - d2))[:, None]
        pieces.append(np.stack([q1, p1, p2], axis=1))
        pieces.append(np.stack([q1, p2, q2], axis=1))
        sources += [two, two]
    out = np.concatenate(pieces) if pieces else tris[:0]
    src = np.concatenate(sources) if sources else np.zeros(0, np.int64)
    return out, src


def _rotated(tris, d, first):
    """Corners and distances of each triangle turned so corner ``first``
    comes first — a turn, so the winding stays."""
    idx = (first[:, None] + np.arange(3)[None, :]) % 3
    rows = np.arange(len(tris))[:, None]
    t = tris[rows, idx]
    dd = d[rows, idx]
    return ((t[:, 0], t[:, 1], t[:, 2]), (dd[:, 0], dd[:, 1], dd[:, 2]),
            None)


def clip_triangle_bytes(raw: bytes, stride: int, rows) -> bytes:
    """``raw`` float32 triangles of ``stride`` floats a corner, clipped."""
    if not raw or not rows:
        return raw
    tris = np.frombuffer(raw, dtype=np.float32).reshape(-1, 3, stride)
    out, _src = clip_triangle_array(tris, rows)
    return out.astype(np.float32).tobytes()


def clip_segment_array(segs, rows):
    """Clip ``segs`` ((N, 2, S), position first) by every plane:
    ``(out (N', 2, S), source (N',))`` — a segment past a plane is gone,
    one crossing it ends where it crosses."""
    out = np.asarray(segs, dtype=np.float64)
    src = np.arange(len(out), dtype=np.int64)
    for n, c in rows:
        if not len(out):
            break
        d = out[:, :, :3] @ n - c
        d = np.where(np.abs(d) < _ON, 0.0, d)
        keep = ~((d[:, 0] > 0.0) & (d[:, 1] > 0.0))
        out, d, src = out[keep], d[keep], src[keep]
        for end, other in ((0, 1), (1, 0)):
            cut = d[:, end] > 0.0
            if cut.any():
                t = (d[cut, other] / (d[cut, other] - d[cut, end]))[:, None]
                a = out[cut, other]
                out[cut, end] = a + (out[cut, end] - a) * t
    return out, src


def clip_segment_bytes(raw: bytes, stride: int, rows):
    """``raw`` float32 segments of ``stride`` floats an end, clipped:
    ``(bytes, source)``."""
    segs = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2, stride)
    out, src = clip_segment_array(segs, rows)
    return out.astype(np.float32).tobytes(), src


#: The chunk's triangle runs and how many floats each corner holds: colour
#: runs are position + rgb, textured runs position + uv, the default-back
#: tint position only.
_TRI_RUNS = (("vcol", 6), ("tcol", 6), ("back_vcol", 6), ("back_tcol", 6),
             ("fvcol", 6), ("by_texture", 5), ("ttex", 5), ("back_tex", 5),
             ("back_ttex", 5), ("dback", 3))


def clip_chunk(chunk: dict, planes) -> dict:
    """A copy of a viewport chunk (``views/viewport/chunks.py``) with its
    geometry cut by ``planes``: every face run, the hard and the soft
    edges, the pick triangles and the box around what is left. The faces
    list stays (the pick triangles still name them by index)."""
    rows = plane_rows(planes)
    out = dict(chunk)
    if not rows:
        return out
    for key, stride in _TRI_RUNS:
        val = chunk.get(key)
        if isinstance(val, dict):
            out[key] = {k: clip_triangle_bytes(v, stride, rows)
                        for k, v in val.items()}
        elif val:
            out[key] = clip_triangle_bytes(val, stride, rows)
    edges = chunk.get("edges")
    if edges:
        raw, src = clip_segment_bytes(edges, 3, rows)
        out["edges"] = raw
        layer = chunk.get("edge_layer")
        if layer is not None and len(layer) * 24 == len(edges):
            out["edge_layer"] = [layer[i] for i in src.tolist()]
    soft = chunk.get("soft_pts")
    if soft is not None and len(soft):
        segs = np.asarray(soft, dtype=np.float64).reshape(-1, 2, 3)
        cut, src = clip_segment_array(segs, rows)
        out["soft_pts"] = cut.reshape(-1, 6).astype(np.float32)
        for key in ("soft_n0", "soft_c0", "soft_n1", "soft_c1",
                    "soft_single"):
            arr = chunk.get(key)
            if arr is not None and len(arr) == len(soft):
                out[key] = np.asarray(arr)[src]
        layer = chunk.get("soft_layer")
        if layer is not None and len(layer) == len(soft):
            out["soft_layer"] = [layer[i] for i in src.tolist()]
    v0 = chunk.get("v0")
    if v0 is not None and len(v0):
        v0 = np.asarray(v0, dtype=np.float64)
        corners = np.stack([v0, v0 + chunk["e1"], v0 + chunk["e2"]], axis=1)
        cut, src = clip_triangle_array(corners, rows)
        if len(cut):
            out["v0"] = cut[:, 0].copy()
            out["e1"] = cut[:, 1] - cut[:, 0]
            out["e2"] = cut[:, 2] - cut[:, 0]
            out["tri_ent"] = np.asarray(chunk["tri_ent"])[src]
        else:
            out["v0"] = out["e1"] = out["e2"] = out["tri_ent"] = None
    out["bbox"] = _bbox(out)
    # The box in the group's axes is the whole group's: made again, lazily.
    out["obb"] = None
    return out


def _bbox(chunk):
    """The world box of what a chunk draws (as the chunk build makes it)."""
    lo = hi = None
    v0 = chunk.get("v0")
    if v0 is not None and len(v0):
        allv = np.concatenate((v0, v0 + chunk["e1"], v0 + chunk["e2"]))
        lo, hi = allv.min(axis=0), allv.max(axis=0)
    edges = chunk.get("edges")
    if edges:
        ea = np.frombuffer(edges, dtype=np.float32).reshape(-1, 3)
        lo = ea.min(axis=0) if lo is None else np.minimum(lo, ea.min(axis=0))
        hi = ea.max(axis=0) if hi is None else np.maximum(hi, ea.max(axis=0))
    if lo is None:
        return None
    return ((float(lo[0]), float(lo[1]), float(lo[2])),
            (float(hi[0]), float(hi[1]), float(hi[2])))


def model_cut_of_cut_group(chunks, plane, own_planes):
    """The model's cut ``plane`` (a section plane or a box face) through
    groups their own planes ``own_planes`` cut already: ``(fill, lines,
    corners)``.

    Their drawn triangles are clipped, so the model's cut through them
    finds an open ring, and an open ring is no fill — a block cut down
    its middle by its own plane and across by the model's showed hollow
    where the two meet. The cut is taken from their WHOLE triangles
    instead, as if no own plane were there, and then the own planes take
    away what they hide: ``fill`` (T, 3, 3) the fill triangles, ``lines``
    (K, 2, 3) the outline's chords, ``corners`` (M, 2, 3) where the model's
    cut meets each own plane inside the material — float32, or ``None``
    each when there is nothing."""
    from core.section import fill_triangles, plane_pair_line
    chords = cut_chords_of(chunks, plane)
    if chords is None or not len(chords):
        return None, None, None
    rows = plane_rows(own_planes)
    tris = fill_triangles(chords, plane.normal)
    fill = None
    if len(tris):
        cut, _src = clip_triangle_array(tris, rows)
        fill = cut.astype(np.float32) if len(cut) else None
    lines, _src = clip_segment_array(chords, rows)
    lines = lines.astype(np.float32) if len(lines) else None
    corners = []
    for i, sp in enumerate(own_planes):
        seg = plane_pair_line(plane, sp, chords)
        if seg is None or not len(seg):
            continue
        # The corner lies ON this own plane: only the others may hide it.
        others = [r for j, r in enumerate(rows) if j != i]
        seg, _src = clip_segment_array(seg, others)
        if len(seg):
            corners.append(seg)
    corners = (np.concatenate(corners).astype(np.float32)
               if corners else None)
    return fill, lines, corners


def cut_chords_of(chunks, plane):
    """The chords ``plane`` cuts out of the (unclipped) pick triangles of
    ``chunks`` — what the group's cut fill and thick lines are made of:
    (K, 2, 3) float32, or ``None``."""
    from core.section import cut_chords
    parts = []
    for ch in chunks:
        v0 = ch.get("v0")
        if v0 is None or not len(v0):
            continue
        segs = cut_chords(np.asarray(v0, dtype=np.float64),
                          np.asarray(ch["e1"], dtype=np.float64),
                          np.asarray(ch["e2"], dtype=np.float64),
                          plane.normal, plane.point)
        if segs is not None and len(segs):
            parts.append(segs)
    if not parts:
        return None
    return np.concatenate(parts).astype(np.float32)
