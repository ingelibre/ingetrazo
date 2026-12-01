#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Sequence fuzzer: the Python engine against the Rust engine.

The same seeded sequence of real user operations — rectangles, circles and
polygons (the tools' own commit), lines, lines across a face, rectangles on
a face, Push/Pull (plain and Ctrl, stacked, through a solid, of half a cut
face), face deletion, undo/redo — runs in two
processes, one with ``INGETRAZO_RUST=0`` and one with ``=1`` (the engine is
fixed per process). After every step both take an EXACT fingerprint of the
scene, in list order: vertices as float32 bits, edges with their flags,
faces with loop, hole loops, ``interior`` and ``attrs``. The first step
whose fingerprints differ is reported with the sequence that led to it.

    scripts/fuzz_motores.py --lib DIR                 # seeds 0..299
    scripts/fuzz_motores.py --lib DIR --seeds 40:60 --steps 20
    scripts/fuzz_motores.py --lib DIR --seeds 17 --show   # print a sequence
    scripts/fuzz_motores.py --same --hashes address   # run-to-run noise

``--lib`` is the folder holding the built ``ingetrazo_core`` (default: the
``LIB`` environment variable, else whatever this Python already imports).
The exit code is 0 only when every seed ran and none diverges.

``--env-a`` / ``--env-b`` set each side's environment, comma separated, to
bisect a kernel family (see core/topo_native.py)::

    --env-a INGETRAZO_RUST=1,INGETRAZO_TOPO=0 --env-b INGETRAZO_RUST=1
    --env-b INGETRAZO_RUST=1,INGETRAZO_TOPO=-outline

Side B's header prints the kernels that ran, with [plans, abstentions,
errors]: a kernel that never returns a plan is compared with nothing.

NOISE — why the workers change how four classes hash (``--hashes``).
Vertex, Edge, Face and Group hash by identity, that is by memory address,
and the engine walks sets of them (``Vertex.edges``; the ``edges`` set of
``core.mesh._trace_loops``, whose ``next(iter(edges))`` picks the vertex a
dissolved region's loop starts at; ...). Their order changes from run to
run, so the Python engine does not repeat itself. Measured on r064,
27-11-2026, 300 seeds x 12 steps, Python against Python (``--same --hashes
address``, three runs): 89 to 97 seeds differ exactly — every one first at
a push —, 68 to 75 still differ with every loop rotated to its smallest
vertex, and 7 to 12 differ in GEOMETRY alone (other faces, not another
order). Without address randomisation and with PYTHONHASHSEED=0
(``setarch -R``) the same comparison gave 0, and so does hashing those
four classes by turn (``--hashes serial``, the default): addresses are the
whole noise.

So the workers hash them by turn — the n-th object of its class to be
hashed gets n — which is one of the orders a real run could take, and the
same one on both sides as long as both engines create and hash objects in
the same order: what a plan kernel must do anyway. ``--hashes 7`` (any
integer) is another repeatable order; serial against 7, Python on both
sides, differs in 113 seeds exactly, 92 rotated, 16 by geometry (14 at a
push; seed 102 is the shortest: 7 faces or 6 after six steps) — the
engine's own dependence on set order, repeatable for whoever goes after it:

    --same --env-b INGETRAZO_RUST=0,FUZZ_HASHES=7 --level geom

Each sequence starts from a fresh count (hash turns, curve ids), so a seed
gives the same alone as in a batch.

What a clean run is worth (same date, before any topological kernel): the
engines agree on 300 of 300 seeds, exactly, with ``serial`` and with ``7``
— and the only native kernel these sequences reach is ``earcut``. Planted
faults on side B (FUZZ_MOTORES_PRELOAD), 100 seeds: an interior point
0.3 m off diverges in 17, a rotated traced loop in 10 (exact only), a
point-in-polygon test 1 mm off in 3. A subtle fault needs more seeds and
steps than the default, and a kernel needs its own bit-for-bit test.

``--level rot`` (loops rotated to their smallest vertex, direction kept)
and ``--level geom`` (no list order at all: vertices, edges and faces by
their coordinates) loosen what decides; the three counts are always
printed. The engine itself is never changed.

``FUZZ_MOTORES_PRELOAD=file.py`` runs that file in each worker before the
sequences (an experiment: patch a suspect and see whether a count moves).

``--undo-check`` — undo and redo must be EXACT. After every step each
worker undoes the commands the step left on the stack and compares the
scene's exact fingerprint with the one before the step, redoes them and
compares with the one after it; and, at steps drawn from the seed, goes
several steps back and forth in a row (undo n, redo some, undo them again,
redo all), comparing at every step boundary it lands on. A scene that does
not come back is listed per seed (``undo/redo``) and fails the run, on
either side. The detour ends where it started, so the sequence and the
A-against-B comparison are the ones of a run without it.

It goes back only through commands that undo by restoring a snapshot of
the mesh (SnapshotCompound, SnapshotMutation…), the ones that promise the
exact model. ``--undo-check all`` goes through every command: on r064 a
lone AddEdgeCommand or DeleteFaceCommand, which undo by an inverse edit,
give the model back in another order and sometimes another model (63 of
100 seeds flagged, 28-11-2026) — a baseline to compare with ``--dump`` /
``--against``, not a gate.

``--hashes birth`` numbers the four classes by turn of CREATION, not of
first hashing: an order that does not move when a snapshot of the mesh
(which hashes every object it copies) is taken earlier, later or not at
all. ``--dump FILE`` writes side A's per-step digests, and ``--against
FILE`` compares them with another run's — another checkout's, to show a
change left every step's result exactly as it was::

    (old tree) scripts/fuzz_motores.py --same --hashes birth --dump old.json
    (new tree) scripts/fuzz_motores.py --same --hashes birth --against old.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# ============================================================================
# Worker side: one engine, many seeds.
# ============================================================================

def _worker_imports():
    sys.path.insert(0, str(ROOT))
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    return app


def _V(x, y, z=0.0):
    from PySide6.QtGui import QVector3D
    return QVector3D(float(x), float(y), float(z))


# ---- generators (from the #1702 differential fuzzer) ------------------------

def gen_ngon(rng):
    n = rng.choice([3, 4, 5, 6, 8, 12, 24])
    r = rng.choice([0.3, 0.5, 0.8, 1.2])
    cx, cy = rng.randint(0, 8) * 0.5, rng.randint(0, 6) * 0.5
    a0 = rng.choice([0.0, math.pi / n])
    return [(round(cx + r * math.cos(a0 + 2 * math.pi * i / n), 6),
             round(cy + r * math.sin(a0 + 2 * math.pi * i / n), 6), 0.0)
            for i in range(n)]


def gen_rect(rng):
    x0, y0 = rng.randint(-2, 8) * 0.5, rng.randint(-2, 6) * 0.5
    w, h = rng.randint(1, 8) * 0.5, rng.randint(1, 6) * 0.5
    return [(x0, y0, 0.0), (x0 + w, y0, 0.0), (x0 + w, y0 + h, 0.0),
            (x0, y0 + h, 0.0)]


def gen_ops(rng, steps):
    """The sequence, decided up front from the seed alone. What depends on
    the scene (which face) is a number resolved against the scene's lists
    when the step runs — the same lists on both sides until they diverge."""
    seq = [("rect", gen_rect(rng))]
    for _ in range(steps):
        t = rng.random()
        if t < 0.16:
            seq.append(("curve", gen_ngon(rng)))
        elif t < 0.28:
            seq.append(("rect", gen_rect(rng)))
        elif t < 0.42:
            a = (rng.randint(-2, 10) * 0.5, rng.randint(-2, 8) * 0.5, 0.0)
            b = (rng.randint(-2, 10) * 0.5, rng.randint(-2, 8) * 0.5, 0.0)
            if a != b:
                seq.append(("line", [a, b]))
        elif t < 0.70:
            r = rng.random()
            dist = (rng.choice([0.25, 0.5, 1.0, 1.5, 2.0]) if r < 0.5
                    else -rng.choice([0.25, 0.5, 1.0, 1.5]) if r < 0.9
                    else -50.0)
            seq.append(("push", [rng.random(), dist, rng.random() < 0.15]))
        elif t < 0.80:
            seq.append(("face_line", [rng.random(), rng.random(),
                                      rng.random()]))
        elif t < 0.88:
            seq.append(("face_rect", [rng.random(), rng.getrandbits(32)]))
        elif t < 0.94:
            seq.append(("delete", [rng.random() * 5, rng.random() * 4]))
        else:
            seq.append(("undo_redo", [rng.randint(1, 3), rng.randint(0, 2)]))
    _add_subdivided_pushes(random.Random(rng.getrandbits(64)), seq)
    _add_solid_pushes(random.Random(rng.getrandbits(64)), seq)
    return seq


def _add_subdivided_pushes(rng, seq):
    """In half the sequences, somewhere: a face cut into a grid of cells,
    some faces painted, and pushes of faces that stand on a subdivided one
    (the wall beside a tiled floor) — the plane rebuild's union of many
    regions with creases, and the attrs its new faces take after the old
    (the "outline" kernels). Its own random stream, drawn after the
    sequence: the steps above are the same with or without this."""
    if rng.random() < 0.5:
        return
    at = rng.randint(1, len(seq))
    block = [("grid", [rng.random(), rng.randint(1, 4), rng.randint(1, 4)])]
    if rng.random() < 0.6:
        block.append(("paint", [rng.getrandbits(32),
                                rng.choice([0.3, 0.6, 1.0])]))
    for _ in range(rng.randint(1, 3)):
        r = rng.random()
        dist = (rng.choice([0.25, 0.5, 1.0]) if r < 0.5
                else -rng.choice([0.25, 0.5, 1.0, 1.5]))
        block.append(("side_push", [rng.random(), dist,
                                    rng.random() < 0.15]))
    seq[at:at] = block


def _add_solid_pushes(rng, seq):
    """In half the sequences, somewhere: what the orientation pass has to
    tell apart face by face (the "orient" kernels) — Ctrl pushes stacked on
    one another (partitions in a row), a face cut in two with one half
    pushed with Ctrl (a partition standing on shared edges), and a
    rectangle pushed through its solid (a hole, its caps holed faces). Its
    own random stream, drawn last: the rest is the same without it."""
    if rng.random() < 0.5:
        return
    at = rng.randint(1, len(seq))
    block = []
    for _ in range(rng.randint(1, 3)):
        r = rng.random()
        if r < 0.4:
            block.append(("stack", [rng.random(),
                                    [rng.choice([0.25, 0.5, 1.0])
                                     for _ in range(rng.randint(2, 4))]]))
        elif r < 0.7:
            block.append(("hole", [rng.random(), rng.getrandbits(32),
                                   rng.random() < 0.3]))
        else:
            block.append(("wall", [rng.random(), rng.random(),
                                   rng.choice([0.25, 0.5, 1.0, -0.25])]))
    seq[at:at] = block


# ---- applying one step ------------------------------------------------------

class _StubVP:
    """What the tools ask of a viewport when they commit."""

    def __init__(self, scene, history):
        self.scene = scene
        self.history = history

    def __getattr__(self, name):
        return lambda *a, **k: None


def _pick(items, fraction):
    return items[min(len(items) - 1, int(fraction * len(items)))]


def apply_op(scene, hist, op):
    """Run one step. Returns a short note on what it resolved to."""
    from core.edits import build_add_edges
    from core.history import DeleteFaceCommand
    kind, data = op
    mesh = scene.mesh
    if kind == "rect":
        pts = [_V(*p) for p in data]
        hist.execute(build_add_edges(
            scene, [(pts[i], pts[(i + 1) % 4]) for i in range(4)]))
        return ""
    if kind == "curve":
        from tools.circle import CircleTool, PolygonTool
        pts = [_V(*p) for p in data]
        tool = (CircleTool if len(pts) == 24 else PolygonTool)()
        centre = sum(pts, _V(0, 0, 0)) / len(pts)
        tool._commit(_StubVP(scene, hist), list(pts),
                     axes=(_V(1, 0, 0), _V(0, 1, 0)), center=centre)
        return ""
    if kind == "line":
        hist.execute(build_add_edges(scene, [(_V(*data[0]), _V(*data[1]))]))
        return ""
    if kind == "delete":
        if not mesh.faces:
            return "no faces"
        px, py = data

        def far(face):
            c = sum((v.position for v in face.loop), _V(0, 0, 0)) \
                / len(face.loop)
            return (c.x() - px) ** 2 + (c.y() - py) ** 2
        # The first of the nearest, in list order.
        hist.execute(DeleteFaceCommand(min(mesh.faces, key=far)))
        return ""
    if kind == "push":
        from tests.test_fuzz_engine import _push
        frac, dist, keep = data
        faces = [f for f in mesh.faces
                 if f.area() > 1e-6 and f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        done = _push(scene, hist, face, dist, keep_base=keep)
        return "face %d %s" % (which,
                               "committed" if done else "clamped to nothing")
    if kind == "face_line":
        # A line between two boundary points of one face: across it.
        frac, fa, fb = data
        faces = [f for f in mesh.faces if len(f.loop) >= 3]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        pts = []
        loop = [v.position for v in face.loop]
        for i, p in enumerate(loop):
            pts.append(p)
            pts.append((p + loop[(i + 1) % len(loop)]) / 2.0)
        a, b = _pick(pts, fa), _pick(pts, fb)
        if (a - b).length() < 1e-6:
            return "same point"
        hist.execute(build_add_edges(scene, [(_V(a.x(), a.y(), a.z()),
                                              _V(b.x(), b.y(), b.z()))]))
        return ""
    if kind == "face_rect":
        from tests.test_fuzz_engine import _draw_rect, _sample_rect_on_face
        frac, sub = data
        faces = [f for f in mesh.faces if f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        rect = _sample_rect_on_face(random.Random(sub), _pick(faces, frac))
        if rect is None:
            return "no room"
        _draw_rect(scene, hist, rect, [])
        return ""
    if kind == "grid":
        # Lines across one face, both ways: it becomes a grid of cells.
        from PySide6.QtGui import QVector3D
        from core.triangulate import plane_axes
        frac, nu, nv = data
        faces = [f for f in mesh.faces
                 if len(f.loop) >= 3 and f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        loop = [v.position for v in face.loop]
        origin = _V(loop[0].x(), loop[0].y(), loop[0].z())
        u, w = plane_axes(face.normal())
        us = [QVector3D.dotProduct(p - origin, u) for p in loop]
        ws = [QVector3D.dotProduct(p - origin, w) for p in loop]
        (u0, u1), (w0, w1) = (min(us), max(us)), (min(ws), max(ws))
        lines = [(origin + u * (u0 + (u1 - u0) * k / (nu + 1)) + w * w0,
                  origin + u * (u0 + (u1 - u0) * k / (nu + 1)) + w * w1)
                 for k in range(1, nu + 1)]
        lines += [(origin + u * u0 + w * (w0 + (w1 - w0) * k / (nv + 1)),
                   origin + u * u1 + w * (w0 + (w1 - w0) * k / (nv + 1)))
                  for k in range(1, nv + 1)]
        drawn = 0
        for a, b in lines:
            if (a - b).length() < 1e-6:
                continue
            hist.execute(build_add_edges(scene, [(_V(a.x(), a.y(), a.z()),
                                                  _V(b.x(), b.y(), b.z()))]))
            drawn += 1
        return "face %d, %d lines" % (which, drawn)
    if kind == "paint":
        bits, share = data
        rng = random.Random(bits)
        done = 0
        for f in mesh.faces:
            if rng.random() < share:
                f.attrs = {"material": "m%d" % rng.randint(0, 3)}
                done += 1
        return "%d faces" % done
    if kind == "side_push":
        # A face standing on a subdivided one: a neighbour across one of
        # its edges, not coplanar with it, that has coplanar neighbours.
        from PySide6.QtGui import QVector3D
        from tests.test_fuzz_engine import _push
        frac, dist, keep = data

        def unit(f):
            n = f.normal()
            return n.normalized() if n.length() > 1e-6 else None

        def flat_with(f, g):
            nf, ng = unit(f), unit(g)
            return (nf is not None and ng is not None
                    and abs(QVector3D.dotProduct(nf, ng)) > 0.999)

        def across(f):
            out = []
            for lp in (f.loop, *f.hole_loops):
                for i in range(len(lp)):
                    e = mesh.find_edge(lp[i], lp[(i + 1) % len(lp)])
                    for g in (e.faces if e is not None else ()):
                        if g is not f and all(g is not h for h in out):
                            out.append(g)
            return out

        faces = []
        for f in mesh.faces:
            if f.area() <= 1e-6 or unit(f) is None:
                continue
            if any(not flat_with(f, g)
                   and any(flat_with(g, h) for h in across(g))
                   for g in across(f)):
                faces.append(f)
        if not faces:
            return "no face beside a subdivided one"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        done = _push(scene, hist, face, dist, keep_base=keep)
        return "face %d %s" % (which,
                               "committed" if done else "clamped to nothing")
    if kind == "stack":
        # Ctrl pushes, each on the face the last one raised.
        from PySide6.QtGui import QVector3D
        from tests.test_fuzz_engine import _push
        frac, dists = data
        faces = [f for f in mesh.faces
                 if f.area() > 1e-6 and f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        done = 0
        for dist in dists:
            n = face.normal()
            top = face.centroid() + n * dist
            if not _push(scene, hist, face, dist, keep_base=True):
                break
            done += 1
            face = next((f for f in scene.mesh.faces
                         if (f.centroid() - top).length() < 1e-4
                         and abs(QVector3D.dotProduct(f.normal(), n)) > 0.999),
                        None)
            if face is None:
                break
        return "face %d, %d pushes" % (which, done)
    if kind == "hole":
        # A rectangle on a face, pushed through to the other side.
        from tests.test_fuzz_engine import (_draw_rect, _push,
                                            _sample_rect_on_face)
        frac, sub, keep = data
        faces = [f for f in mesh.faces
                 if f.area() > 1e-6 and f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        rect = _sample_rect_on_face(random.Random(sub), face)
        if rect is None:
            return "face %d, no room" % which
        _draw_rect(scene, hist, rect, [])
        centre = sum(rect, _V(0, 0, 0)) / 4.0
        inner = next((f for f in scene.mesh.faces
                      if len(f.loop) == 4 and not f.hole_loops
                      and (f.centroid() - centre).length() < 1e-4), None)
        if inner is None:
            return "face %d, no rectangle" % which
        done = _push(scene, hist, inner, -50.0, keep_base=keep)
        return "face %d %s" % (which,
                               "committed" if done else "clamped to nothing")
    if kind == "wall":
        # A line across a face, and one of its halves pushed with Ctrl.
        from tests.test_fuzz_engine import _push
        frac, fa, dist = data
        faces = [f for f in mesh.faces
                 if len(f.loop) >= 4 and f.area() > 1e-6
                 and f.normal().length() > 1e-6]
        if not faces:
            return "no faces"
        face = _pick(faces, frac)
        which = mesh_index(mesh.faces, face)
        loop = [v.position for v in face.loop]
        k = len(loop)
        i = min(k - 1, int(fa * k))
        j = (i + k // 2) % k
        a = (loop[i] + loop[(i + 1) % k]) / 2.0
        b = (loop[j] + loop[(j + 1) % k]) / 2.0
        if (a - b).length() < 1e-6:
            return "same point"
        hist.execute(build_add_edges(scene, [(_V(a.x(), a.y(), a.z()),
                                              _V(b.x(), b.y(), b.z()))]))

        def has(f, p):
            return any((v.position - p).length() < 1e-5 for v in f.loop)
        half = next((f for f in scene.mesh.faces
                     if has(f, a) and has(f, b) and f.area() > 1e-6), None)
        if half is None:
            return "face %d, not cut" % which
        done = _push(scene, hist, half, dist, keep_base=True)
        return "face %d %s" % (which,
                               "committed" if done else "clamped to nothing")
    if kind == "undo_redo":
        undos, keep_undone = data
        done = 0
        for _ in range(undos):
            if len(hist.undo_stack) <= 1 or not hist.undo():
                break
            done += 1
        redone = 0
        for _ in range(max(0, done - keep_undone)):
            if hist.redo():
                redone += 1
        return "undo %d redo %d" % (done, redone)
    raise ValueError(kind)


def mesh_index(items, item):
    for i, it in enumerate(items):
        if it is item:
            return i
    return -1


# ---- the fingerprint --------------------------------------------------------

_ADDRESS = re.compile(r"0x[0-9a-fA-F]+")


def _plain(value):
    """A value of a flag or an attrs dict as JSON-able data, the same in two
    processes (no memory addresses)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in sorted(value.items(),
                                                     key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=repr)
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return "<%s %s>" % (type(value).__name__, name)
    return _ADDRESS.sub("0x", repr(value))


def _bits(p) -> str:
    return struct.pack("<3f", p.x(), p.y(), p.z()).hex()


def _rotated(loop, keys):
    """``loop`` (indices) rotated to start at its smallest vertex by
    coordinates, direction kept."""
    if not loop:
        return loop
    k = min(range(len(loop)), key=lambda i: (keys[loop[i]], i))
    return loop[k:] + loop[:k]


def mesh_fingerprint(mesh, canon: str = "") -> dict:
    from core.mesh import EDGE_FLAG_DEFAULTS, EDGE_FLAG_NAMES
    index = {id(v): i for i, v in enumerate(mesh.vertices)}
    verts = [_bits(v.position) for v in mesh.vertices]
    edges = [[index.get(id(e.v0), -1), index.get(id(e.v1), -1),
              [_plain(getattr(e, name, default))
               for name, default in zip(EDGE_FLAG_NAMES, EDGE_FLAG_DEFAULTS)]]
             for e in mesh.edges]

    def ring(lp):
        out = [index.get(id(v), -1) for v in lp]
        return _rotated(out, verts) if canon else out

    faces = [{"loop": ring(f.loop),
              "holes": [ring(h) for h in f.hole_loops],
              "interior": bool(f.interior),
              "attrs": _plain(f.attrs)} for f in mesh.faces]
    if canon == "geom":
        # No list order at all: everything by coordinates.
        def geo(lp):
            return [verts[i] if i >= 0 else "?" for i in lp]
        edges = sorted([sorted([verts[a] if a >= 0 else "?",
                                verts[b] if b >= 0 else "?"]), fl]
                       for a, b, fl in edges)
        faces = sorted(({"loop": geo(f["loop"]),
                         "holes": sorted(geo(h) for h in f["holes"]),
                         "interior": f["interior"], "attrs": f["attrs"]}
                        for f in faces),
                       key=lambda f: json.dumps(f, sort_keys=True))
        verts = sorted(verts)
    return {"vertices": verts, "edges": edges, "faces": faces}


def scene_fingerprint(scene, canon: str = "") -> dict:
    out = {"mesh": mesh_fingerprint(scene.mesh, canon)}
    groups = [mesh_fingerprint(g.mesh, canon)
              for g in getattr(scene, "groups", [])]
    if groups:
        out["groups"] = groups
    return out


LEVELS = ("exact", "rot", "geom")


def _digest(fp, row) -> str:
    """What must match at a step: the scene, the step's note and its error."""
    blob = json.dumps([fp, row.get("note"), row.get("error")], sort_keys=True)
    return hashlib.blake2b(blob.encode(), digest_size=12).hexdigest()


# ---- undo and redo must be exact (--undo-check) ----------------------------

class UndoCheck:
    """After each step: undo what it pushed, compare; redo, compare; and now
    and then several steps both ways. Fingerprints are kept per depth of the
    undo stack, at step boundaries — a tool may run more than one command a
    step and touch the model between them."""

    def __init__(self, scene, hist, seed: int, mode: str = "snapshot") -> None:
        self.scene, self.hist = scene, hist
        self.every = mode == "all"
        self.rng = random.Random((seed << 8) ^ 0x5EED)
        self.at = {0: self._fp()}       # stack depth -> exact digest
        self.floor = 0                  # never undo below (see ``paint``)
        self.checks = 0

    def _fp(self) -> tuple:
        """The scene's digest at each of LEVELS."""
        out = []
        for canon in ("", "rot", "geom"):
            blob = json.dumps(scene_fingerprint(self.scene, canon),
                              sort_keys=True)
            out.append(hashlib.blake2b(blob.encode(),
                                       digest_size=12).hexdigest())
        return tuple(out)

    def _compare(self, what: str, found: list) -> None:
        depth = len(self.hist.undo_stack)
        want = self.at.get(depth)
        if want is None:                # not a step boundary: nothing known
            return
        self.checks += 1
        got = self._fp()
        if got != want:
            # The loosest level that still differs says how bad it is.
            level = max(k for k in range(3) if got[k] != want[k])
            found.append("%s to depth %d [%s]" % (what, depth, LEVELS[level]))

    def _undo(self, n: int, found: list) -> int:
        done = 0
        for _ in range(n):
            if (len(self.hist.undo_stack) <= self.floor
                    or not self.hist.undo()):
                break
            done += 1
            self._compare("undo", found)
        return done

    def _redo(self, n: int, found: list) -> int:
        done = 0
        for _ in range(n):
            if not self.hist.redo():
                break
            done += 1
            self._compare("redo", found)
        return done

    @staticmethod
    def exact(cmd) -> bool:
        """Whether the command undoes by restoring a snapshot of the mesh.
        The others (a lone AddEdgeCommand, DeleteFaceCommand) undo by an
        inverse edit, which gives the model back in another order — and,
        measured on r064, not always the same model."""
        return any(isinstance(getattr(cmd, name, None), dict)
                   for name in ("before", "_before", "snapshot"))

    def after_step(self, kind: str, depth0: int) -> list:
        """Run the checks for the step just applied (the stack stood at
        ``depth0`` before it). Returns what did not come back."""
        hist = self.hist
        depth = len(hist.undo_stack)
        # Always drawn, so the stream does not depend on the scene.
        deep = self.rng.random() < 0.35
        back = self.rng.randint(2, 6)
        part = self.rng.random()
        # Depths the step ran through are no boundaries (any more).
        self.at = {d: v for d, v in self.at.items()
                   if d <= min(depth0, depth)}
        self.at[depth] = self._fp()
        if kind == "paint":
            # Painted behind the history's back: an undo past this point
            # and its redo would rightly lose it. Stay above.
            self.floor = depth
        self.floor = min(self.floor, depth)
        if not self.every:
            # Only snapshot commands are held to «exact»: stay above the
            # last one that is not.
            for d in range(depth, max(depth0, self.floor), -1):
                if not self.exact(hist.undo_stack[d - 1]):
                    self.floor = d
                    break
        found: list = []
        if hist.redo_stack:
            # The sequence's own undo left steps to redo: checking would
            # be fine, but a redo of ours must not eat them. Leave it.
            return found
        pushed = depth - max(depth0, self.floor)
        if pushed > 0:
            n = self._undo(pushed, found)
            if self._redo(n, found) != n:
                found.append("redo refused")
        if deep and depth - self.floor >= 2:
            n = self._undo(min(back, depth - self.floor), found)
            some = max(1, int(part * n)) if n else 0
            got = self._redo(some, found)
            got = self._undo(got, found)
            if self._redo(n - some + got, found) != n - some + got:
                found.append("redo refused")
        if len(hist.undo_stack) != depth or self._fp() != self.at[depth]:
            found.append("the detour did not end where it started [geom]")
        return found


# ---- running ----------------------------------------------------------------

def run_seed(seed: int, steps: int, full: str = "",
             undo_check: str = "") -> dict:
    """One sequence: per step, the op, a note, and the digest of the scene at
    each of LEVELS (and the fingerprint itself at level ``full``). An
    exception ends the sequence — its text is part of what must match."""
    from core.history import History
    from core.scene import Scene
    seq = gen_ops(random.Random(seed), steps)
    fresh_process_state()
    scene = Scene()
    hist = History(scene)
    check = UndoCheck(scene, hist, seed, undo_check) if undo_check else None
    rows = []
    for op in seq:
        row = {"op": op[0]}
        depth0 = len(hist.undo_stack)
        try:
            row["note"] = apply_op(scene, hist, op)
        except Exception as exc:  # noqa: BLE001 — recorded, compared
            row["error"] = "%s: %s" % (type(exc).__name__,
                                       _ADDRESS.sub("0x", str(exc))[:300])
        if check is not None and "error" not in row:
            try:
                lost = check.after_step(op[0], depth0)
            except Exception as exc:  # noqa: BLE001 — an undo that raises
                lost = ["%s: %s" % (type(exc).__name__,
                                    _ADDRESS.sub("0x", str(exc))[:200])]
            if lost:
                row["undo"] = lost
        fp = scene_fingerprint(scene)
        row["d"] = [_digest(fp, row),
                    _digest(scene_fingerprint(scene, "rot"), row),
                    _digest(scene_fingerprint(scene, "geom"), row)]
        row["size"] = [len(fp["mesh"]["vertices"]), len(fp["mesh"]["edges"]),
                       len(fp["mesh"]["faces"])]
        if full:
            row["fp"] = fp if full == "exact" else scene_fingerprint(
                scene, full)
        rows.append(row)
        if "error" in row:
            break
    out = {"seed": seed, "steps": rows}
    if check is not None:
        out["undo_checks"] = check.checks
    return out


#: What puts the process back as a new one, before each sequence.
_FRESH: list = []


def fresh_process_state() -> None:
    import gc
    from core import mesh
    gc.collect()
    if not hasattr(fresh_process_state, "curve0"):
        fresh_process_state.curve0 = mesh._CURVE_COUNTER
    mesh._CURVE_COUNTER = fresh_process_state.curve0
    for reset in _FRESH:
        reset()


def stable_hashes(order: str) -> None:
    """Take memory addresses out of the engine's sets.

    Vertex, Edge, Face and Group hash by identity — by address — so a set of
    them walks in an order that changes from run to run, and with it list
    order and now and then the geometry (NOISE, in the module's docstring).
    Here each object hashes by its turn instead: the n-th one of its class
    to be hashed gets n (``serial``), or a scramble of n and a salt (an
    integer: another order, just as legitimate, and repeatable). The engine
    is not touched: any of these orders is one a real run could take."""
    if order == "address":
        return
    import itertools
    from core import mesh
    from core.group import Group
    birth = order == "birth"
    salt = 0 if order in ("serial", "birth") else int(order)

    def install(cls):
        table: dict = {}
        turn = [itertools.count(1)]
        # A sequence starts its count again: what it gives does not depend
        # on the seeds that ran before it in the process.
        _FRESH.append(lambda: turn.__setitem__(0, itertools.count(1)))

        def __hash__(self):
            h = table.get(id(self))
            if h is None:
                n = next(turn[0])
                h = table[id(self)] = n if not salt else (
                    (n + salt) * 0x9E3779B97F4A7C15) % (2 ** 61 - 1) + 1
            return h

        def __del__(self):          # the address is free to be used again
            table.pop(id(self), None)

        cls.__hash__ = __hash__
        cls.__del__ = __del__
        if birth:
            # Numbered when made: taking a snapshot sooner or later (it
            # hashes all it copies) no longer moves anyone's number.
            init = cls.__init__

            def __init__(self, *a, **k):
                table[id(self)] = next(turn[0])
                init(self, *a, **k)

            cls.__init__ = __init__

    for cls in (mesh.Vertex, mesh.Edge, mesh.Face, Group):
        install(cls)


def worker(args) -> int:
    _worker_imports()
    stable_hashes(os.environ.get("FUZZ_HASHES") or args.hashes)
    preload = os.environ.get("FUZZ_MOTORES_PRELOAD")
    if preload:         # an experiment: patch a suspect before the sequences
        exec(compile(Path(preload).read_text(encoding="utf-8"), preload,
                     "exec"), {"__name__": "fuzz_preload"})
    from core import _native, topo_native
    out = open(args.out, "w", encoding="utf-8")
    head = {"engine": _native.engine(), "topo_failure": topo_native.failure(),
            "topo_families": [f for f in topo_native.FAMILIES
                              if topo_native.enabled(f)],
            "hashes": os.environ.get("FUZZ_HASHES") or args.hashes,
            "python": sys.version.split()[0]}
    out.write(json.dumps(head) + "\n")
    for seed in args.seed_list:
        out.write(json.dumps(run_seed(seed, args.steps, args.full,
                                      args.undo_check)) + "\n")
        out.flush()
    from core import mesh_mirror
    out.write(json.dumps({"topo_stats": {"%s.%s" % k: v for k, v
                                         in topo_native.stats.items()},
                          "mirror": mesh_mirror.counts()})
              + "\n")
    out.close()
    return 0


# ============================================================================
# Parent side: two workers, compare.
# ============================================================================

def _env_of(args, spec: str, work: Path, tag: str) -> dict:
    env = dict(os.environ)
    for name in ("INGETRAZO_RUST", "INGETRAZO_TOPO", "FUZZ_HASHES"):
        env.pop(name, None)
    env["INGETRAZO_TOPO_STRICT"] = "1"
    env["QT_QPA_PLATFORM"] = os.environ.get("QT_QPA_PLATFORM", "offscreen")
    for var, sub in (("XDG_CONFIG_HOME", "c"), ("XDG_DATA_HOME", "d"),
                     ("XDG_CACHE_HOME", "k")):
        env[var] = str(work / ("xdg-" + tag) / sub)
    if args.lib:
        old = env.get("PYTHONPATH")
        env["PYTHONPATH"] = args.lib + os.pathsep + old if old else args.lib
    for pair in filter(None, spec.split(",")):
        name, _, value = pair.partition("=")
        env[name.strip()] = value.strip()
    return env


def _spawn(args, spec, tag, seeds, work, full=False):
    out = work / ("%s.jsonl" % tag)
    cmd = [sys.executable, str(Path(__file__).resolve()), "--worker",
           "--out", str(out), "--steps", str(args.steps),
           "--hashes", args.hashes,
           "--seed-list", ",".join(map(str, seeds))]
    if full:
        cmd += ["--full", args.level]
    if args.undo_check:
        cmd += ["--undo-check", args.undo_check]
    log = open(work / (tag + ".log"), "a", encoding="utf-8")
    proc = subprocess.Popen(cmd, env=_env_of(args, spec, work, tag),
                            cwd=str(ROOT), stdout=log, stderr=log)
    return proc, out


def _read(path):
    head, seeds, stats, mirror = {}, {}, {}, None
    if not Path(path).exists():
        return head, seeds, stats
    for line in open(path, encoding="utf-8"):
        row = json.loads(line)
        if "seed" in row:
            seeds[row["seed"]] = row["steps"]
            if "undo_checks" in row:
                head.setdefault("undo_checks", 0)
                head["undo_checks"] += row["undo_checks"]
        elif "topo_stats" in row:
            stats = row["topo_stats"]
            mirror = row.get("mirror")
        else:
            head = row
    if mirror:
        head["mirror"] = mirror
    return head, seeds, stats


def _run_pair(args, seeds, work, tags=("a", "b"), full=False):
    pa, out_a = _spawn(args, args.env_a, tags[0], seeds, work, full)
    pb, out_b = _spawn(args, args.env_b, tags[1], seeds, work, full)
    ra, rb = pa.wait(), pb.wait()
    return (ra, _read(out_a)), (rb, _read(out_b))


def _first_difference(a, b, path=""):
    """Where two fingerprints first differ, as text."""
    if type(a) is not type(b):
        return "%s: %r | %r" % (path, a, b)
    if isinstance(a, dict):
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                return _first_difference(a.get(key), b.get(key),
                                         "%s.%s" % (path, key))
    if isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return _first_difference(x, y, "%s[%d]" % (path, i))
        return "%s: %d items | %d items" % (path, len(a), len(b))
    return "%s: %s | %s" % (path, str(a)[:200], str(b)[:200])


def _show_sequence(seed, steps, upto=None):
    seq = gen_ops(random.Random(seed), steps)
    for i, (kind, data) in enumerate(seq):
        if upto is not None and i > upto:
            break
        print("    %2d %-10s %s" % (i, kind, json.dumps(data)))


def first_split(a, b, lv):
    """The first step where two runs of a seed differ at level ``lv``
    (an index into LEVELS), or None."""
    for i, (x, y) in enumerate(zip(a, b)):
        if x["d"][lv] != y["d"][lv]:
            return i
    return None if len(a) == len(b) else min(len(a), len(b))


def parent(args) -> int:
    seeds = list(args.seed_list)
    work = Path(args.work or tempfile.mkdtemp(prefix="fuzz-motores-"))
    work.mkdir(parents=True, exist_ok=True)
    print("fuzz_motores: %d seeds x %d steps, A[%s] against B[%s], hashes "
          "%s; files in %s" % (len(seeds), args.steps, args.env_a,
                               args.env_b, args.hashes, work))
    (ra, (head_a, got_a, _sa)), (rb, (head_b, got_b, stats_b)) = \
        _run_pair(args, seeds, work)
    for tag, head in (("A", head_a), ("B", head_b)):
        print("  %s: engine %s, topological kernels %s, hashes %s%s" % (
            tag, head.get("engine"), head.get("topo_families") or "off",
            head.get("hashes"), " (probe FAILED: %s)" % head["topo_failure"]
            if head.get("topo_failure") else ""))
    if stats_b:
        print("  B kernels [plans, abstentions, errors]: %s" % stats_b)
    m = head_b.get("mirror")
    if m and m.get("syncs"):
        # core/mesh_mirror.py: the mesh is read again at every question.
        print("  B mesh mirror: read %(syncs)d times — %(clean)d found the "
              "mesh as it was, %(changed)d changed with the serial, "
              "%(by_hand)d changed behind it, %(built)d built from nothing; "
              "check mode compared %(checked)d mirrors and "
              "%(answers_checked)d answers" % m)
    bad = 0
    if ra or rb:
        print("  !! a worker died (exit %s / %s): see a.log, b.log in %s — "
              "seeds it did not reach count as not run" % (ra, rb, work))
        bad = 1
    if (not args.same and "INGETRAZO_RUST=1" in args.env_b
            and head_b.get("engine") != "Rust"):
        print("  !! side B did NOT load the Rust engine (pass --lib): this "
              "run compared Python with Python")
        bad = 1

    lv = LEVELS.index(args.level)
    ran = [s for s in seeds if s in got_a and s in got_b]
    errors = [s for s in ran if any("error" in r for r in got_a[s])
              or any("error" in r for r in got_b[s])]
    splits = {s: [first_split(got_a[s], got_b[s], k) for k in range(3)]
              for s in ran}
    diverged = [s for s in ran if splits[s][lv] is not None]

    if diverged:
        only = diverged[:args.detail]
        (_x, (_h, full_a, _s)), (_y, (_h2, full_b, _s2)) = _run_pair(
            args, only, work, tags=("a-detail", "b-detail"), full=True)
    for seed in diverged:
        a, b = got_a[seed], got_b[seed]
        step = splits[seed][lv]
        op = a[step]["op"] if step < len(a) else "(A ended)"
        print("\nDIVERGES seed %d at step %d (%s)" % (seed, step, op))
        for tag, rows in (("A", a), ("B", b)):
            if step < len(rows):
                r = rows[step]
                print("  %s: v/e/f %s%s%s" % (
                    tag, r["size"],
                    " note=" + r["note"] if r.get("note") else "",
                    " ERROR " + r["error"] if r.get("error") else ""))
        fa, fb = full_a.get(seed), full_b.get(seed)
        if fa and fb and step < len(fa) and step < len(fb):
            if (fa[step]["d"], fb[step]["d"]) != (a[step]["d"], b[step]["d"]):
                print("  (a second run did not repeat the first: run-to-run "
                      "noise — hashes on 'address'? — or state that "
                      "outlives a sequence)")
            if fa[step]["fp"] != fb[step]["fp"]:
                print("  first difference (A | B): " + _first_difference(
                    fa[step]["fp"], fb[step]["fp"]))
            elif fa[step].get("error") != fb[step].get("error") \
                    or fa[step].get("note") != fb[step].get("note"):
                print("  same scene; the step's note or error differs")
        print("  sequence:")
        _show_sequence(seed, args.steps, upto=step)

    lost = {}
    if args.undo_check:
        for tag, got in (("A", got_a), ("B", got_b)):
            for s in ran:
                for i, r in enumerate(got[s]):
                    if r.get("undo"):
                        lost.setdefault(s, []).append(
                            "%s step %d (%s): %s" % (tag, i, r["op"],
                                                     "; ".join(r["undo"])))
        for s in sorted(lost)[:args.detail]:
            print("\nUNDO/REDO seed %d" % s)
            for line in lost[s]:
                print("  " + line)
            print("  sequence:")
            _show_sequence(s, args.steps)
        tally: dict = {}
        for tag, got in (("A", got_a), ("B", got_b)):
            for s in ran:
                for r in got[s]:
                    for text in r.get("undo", ()):
                        key = "%s %s %s" % (tag, r["op"], text.split(" to ")[0]
                                            + " " + text[text.rfind("["):])
                        tally[key] = tally.get(key, 0) + 1
        print("\nundo/redo: %d + %d comparisons (A + B), seeds where the "
              "scene did not come back: %d%s" % (
                  head_a.get("undo_checks", 0), head_b.get("undo_checks", 0),
                  len(lost), " %s" % sorted(lost) if lost else ""))
        for key in sorted(tally):
            print("  %-50s %d" % (key, tally[key]))
    changed = []
    if args.dump:
        Path(args.dump).write_text(json.dumps(
            {str(s): [[r["op"], r["d"], r.get("note"), r.get("error"),
                       r.get("undo")]
                      for r in got_a[s]] for s in ran}), encoding="utf-8")
        print("side A's digests written to %s" % args.dump)
    if args.against:
        old = json.loads(Path(args.against).read_text(encoding="utf-8"))
        common = [s for s in ran if str(s) in old]
        for s in common:
            mine = [[r["op"], r["d"], r.get("note"), r.get("error"),
                     r.get("undo")] for r in got_a[s]]
            if json.loads(json.dumps(mine)) != old[str(s)]:
                step = next((i for i, (x, y) in enumerate(zip(mine, old[str(s)]))
                             if json.loads(json.dumps(x)) != y),
                            min(len(mine), len(old[str(s)])))
                changed.append((s, step))
        print("against %s: %d seeds in both, %d differ%s" % (
            args.against, len(common), len(changed),
            " (seed, first step): %s" % changed[:40] if changed else ""))
        if len(common) < len(ran):
            print("  !! %d seeds are not in that file" % (len(ran) - len(common)))
            bad = 1

    print("\nRESULT: %d seeds, %d run; diverging: %s%s" % (
        len(seeds), len(ran), ", ".join(
            "%s %d" % (name, sum(1 for s in ran if splits[s][k] is not None))
            for k, name in enumerate(LEVELS)),
        " (--level %s decides)" % args.level))
    if diverged:
        print("  %s: %s" % (args.level, diverged))
    if errors:
        print("  with an exception (the same on both sides unless listed "
              "as diverging): %s" % errors)
    return 1 if (diverged or bad or lost or changed
                 or len(ran) < len(seeds)) else 0


def _seed_list(text: str):
    out = []
    for part in text.split(","):
        if ":" in part:
            lo, hi = part.split(":")
            out.extend(range(int(lo), int(hi)))
        elif part:
            out.append(int(part))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seeds", "--seed", "--seed-list", dest="seed_list",
                    type=_seed_list, default=list(range(300)),
                    help="0:300, or 3,17,40:60")
    ap.add_argument("--steps", type=int, default=12)
    ap.add_argument("--lib", default=os.environ.get("LIB", ""),
                    help="folder with the built ingetrazo_core")
    ap.add_argument("--same", action="store_true",
                    help="side A against itself: run-to-run noise")
    ap.add_argument("--env-a", default="INGETRAZO_RUST=0")
    ap.add_argument("--env-b", default=None,
                    help="default INGETRAZO_RUST=1, or side A's with --same")
    ap.add_argument("--level", choices=LEVELS, default="exact",
                    help="the fingerprint that decides: exact (list order), "
                         "rot (loops rotated to their smallest vertex) or "
                         "geom (no list order at all)")
    ap.add_argument("--hashes", default="serial",
                    help="how Vertex/Edge/Face/Group hash in the workers: "
                         "serial (default: no run-to-run noise), birth (by "
                         "turn of creation), an integer (another repeatable "
                         "set order), or address (the app's own: noisy). "
                         "FUZZ_HASHES in --env-a/--env-b sets one side's")
    ap.add_argument("--undo-check", nargs="?", const="snapshot", default="",
                    choices=("snapshot", "all"),
                    help="after every step, undo and redo (one step, and "
                         "now and then several) and require the exact "
                         "scene back. 'snapshot' (default) goes back only "
                         "through commands that undo by a snapshot; 'all' "
                         "through every command (r064: the inverse-edit "
                         "ones do not come back exactly)")
    ap.add_argument("--dump", default="",
                    help="write side A's per-step digests to this file")
    ap.add_argument("--against", default="",
                    help="compare side A's digests with a --dump file")
    ap.add_argument("--detail", type=int, default=5,
                    help="how many flagged seeds to explain in full")
    ap.add_argument("--work", default="", help="folder for the run's files")
    ap.add_argument("--show", action="store_true",
                    help="print the sequences and exit")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    ap.add_argument("--full", default="", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.worker:
        return worker(args)
    if args.show:
        for seed in args.seed_list:
            print("seed %d" % seed)
            _show_sequence(seed, args.steps)
        return 0
    if args.env_b is None:
        args.env_b = args.env_a if args.same else "INGETRAZO_RUST=1"
    return parent(args)


if __name__ == "__main__":
    sys.exit(main())
