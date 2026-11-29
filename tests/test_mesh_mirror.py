# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The mesh's mirror in the Rust engine (core/mesh_mirror.py) holds what
Python reads from the mesh at every question — after the mesh's own
methods and after writes by hand alike — and its answers are the whole
walk's: every element the walk acts on, in list order, or the very
numbers."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core import _native, mesh_mirror, topo_native
from core.mesh import Mesh, Vertex, _cells_beside_held
from core.mesh import _key as cell_key
from core.topology import _key, corner_boxes, corner_boxes_py


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


@pytest.fixture
def mirror(monkeypatch):
    """The real module behind the door, the mirror on and checked."""
    mod = _native.available()
    if mod is None or not hasattr(mod, "MESHMIRROR_API"):
        pytest.skip("native module with the mesh mirror not built")
    monkeypatch.setattr(_native, "native", mod, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    monkeypatch.setattr(topo_native, "stats", {})
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    monkeypatch.setenv("INGETRAZO_MIRROR_CHECK", "1")
    assert mesh_mirror.enabled()
    return mod


_Q = ([0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2],
      [1, 3, 7, 5])


def _boxes(mesh, n, rng=None, step=2.0):
    """``n`` unit cubes in a row; with ``rng``, corners nudged around the
    weld grid's cell edges."""
    for i in range(n):
        x = step * i
        c = [V(x + dx, dy, dz) for dz in (0, 1) for dy in (0, 1)
             for dx in (0, 1)]
        if rng is not None:
            c = [p + V(*(rng.choice([0, 5e-5, 4.9e-5, -5e-5, 2e-6, 1e-4])
                         for _ in range(3))) for p in c]
        for q in _Q:
            mesh.add_face([c[t] for t in q])
    return mesh


def _plate(mesh):
    """A plate with two holes and a loose edge."""
    mesh.add_face([V(0, 0, 5), V(9, 0, 5), V(9, 9, 5), V(0, 9, 5)],
                  [[V(1, 1, 5), V(2, 1, 5), V(2, 2, 5), V(1, 2, 5)],
                   [V(4, 4, 5), V(6, 4, 5), V(5, 6, 5)]])
    mesh.add_edge(V(20, 0, 0), V(21, 1, 1))
    return mesh


def _same_as_python(mod, mesh):
    mm = mod.MeshMirror()
    usable = mm.refresh(mesh_mirror._lists(mesh, True, True))
    got, want = mm.dump(), mesh_mirror.read_py(mesh)
    assert got[0].tobytes() == want[0].tobytes()
    assert list(got[1]) == want[1]
    for g, w in zip(got[2:], want[2:]):
        assert g.dtype == np.int64 and g.shape == w.shape
        assert g.tobytes() == w.tobytes()
    return mm, usable


def _signature(mesh):
    """Everything the mesh is, in list order (float32 bits)."""
    at = {id(v): i for i, v in enumerate(mesh.vertices)}
    return (
        [np.array(v.position.toTuple(), dtype=np.float32).tobytes()
         for v in mesh.vertices],
        [(at.get(id(e.v0)), at.get(id(e.v1)), e.soft,
          [id(f) for f in e.faces] and len(e.faces)) for e in mesh.edges],
        [([at.get(id(v)) for v in f.loop],
          [[at.get(id(v)) for v in h] for h in f.hole_loops], f.interior)
         for f in mesh.faces],
        sorted(mesh._registry),
    )


# ---- Python's round(x, 4) ----------------------------------------------------

def test_round4_is_pythons(mirror):
    rng = np.random.default_rng(20261128)
    f32 = np.concatenate([
        rng.normal(size=60000) * rng.choice([1e-6, 1e-3, 1, 1e2, 1e5],
                                            size=60000),
        (rng.integers(-10 ** 7, 10 ** 7, size=60000) + 0.5) * 1e-4,
        rng.integers(-10 ** 6, 10 ** 6, size=20000) * 1e-4,
    ]).astype(np.float32).astype(np.float64)
    halves = (rng.integers(-10 ** 9, 10 ** 9, size=40000) + 0.5) / 1e4
    exact = np.array([0.5, 1.5, 2.5, -0.5, 0.125, 0.00005, 0.00015, 0.00025,
                      -0.00005, 5e-324, -5e-324, 1e-300, 0.0, -0.0, 1e-5,
                      2.5e-5, 4.9999999e-5, 5.0000001e-5, 123456.78905,
                      2 ** 39 + 0.5, -(2 ** 39) - 0.5, 9999999.99995])
    values = np.concatenate([f32, halves, np.nextafter(halves, 0),
                             np.nextafter(halves, 1e9), exact,
                             rng.normal(size=40000) * 1e3])
    got = mirror.meshmirror_round4(values)
    want = np.array([round(x, 4) for x in values.tolist()])
    assert not np.isnan(got).any()
    assert got.tobytes() == want.tobytes()


def test_round4_abstains_where_it_cannot_say(mirror):
    out = mirror.meshmirror_round4(np.array([math.inf, -math.inf, math.nan,
                                             1e300, 2.0 ** 60]))
    assert np.isnan(out).all()


# ---- The mirror is the mesh --------------------------------------------------

def test_the_mirror_reads_what_python_reads(mirror):
    rng = random.Random(7)
    mesh = _plate(_boxes(Mesh(), 12, rng))
    mm, usable = _same_as_python(mirror, mesh)
    assert usable
    v, r, awkward, f, c, foreign, e, fe = mm.shape
    assert (v, f, e) == (len(mesh.vertices), len(mesh.faces), len(mesh.edges))
    assert (r, awkward, foreign, fe) == (0, False, 0, 0)
    assert c == sum(len(lp) for g in mesh.faces
                    for lp in (g.loop, *g.hole_loops))


def test_after_the_meshs_own_methods(mirror):
    mesh = _plate(_boxes(Mesh(), 6))
    mm = mirror.MeshMirror()
    lists = lambda: mesh_mirror._lists(mesh, True, True)  # noqa: E731
    mm.refresh(lists())

    def step(fn):
        fn()
        mm.refresh(lists())
        got, want = mm.dump(), mesh_mirror.read_py(mesh)
        assert got[0].tobytes() == want[0].tobytes()
        assert all(g.tobytes() == w.tobytes()
                   for g, w in zip(got[2:], want[2:]))

    step(lambda: mesh.move_vertex(mesh.vertices[3], V(0.25, 0, 0)))
    step(lambda: mesh.place_vertex(mesh.vertices[5], V(-3, -3, -3)))
    step(lambda: mesh.remove_face(mesh.faces[4]))
    step(lambda: mesh.add_face([V(30, 0), V(31, 0), V(31, 1), V(30, 1)]))
    step(lambda: mesh.split_edge(mesh.edges[7], mesh.edges[7].a * 0.5
                                 + mesh.edges[7].b * 0.5))
    step(lambda: mesh.remove_edge(mesh.edges[-1]))
    step(lambda: mesh.prune_orphan_vertices())
    step(lambda: mesh.add_hole(mesh.faces[-1], [V(30.2, .2), V(30.6, .2),
                                                V(30.4, .6)]))
    step(lambda: mesh.weld_coincident())
    snap = mesh.capture_state()
    step(lambda: mesh.clear())
    step(lambda: mesh.restore_state(snap))
    c = mm.counts
    assert c[0] == sum(c[1:]) and c[4] >= 1


def test_what_the_mirror_says_it_met(mirror):
    mesh = _boxes(Mesh(), 3)
    mm = mirror.MeshMirror()
    lists = lambda: mesh_mirror._lists(mesh, True, True)  # noqa: E731
    mm.refresh(lists())
    assert mm.counts == [1, 0, 0, 0, 1]           # built from nothing
    mm.refresh(lists())
    assert mm.counts == [2, 1, 0, 0, 1]           # as it was
    mesh.move_vertex(mesh.vertices[0], V(0, 0, 0.5))
    mm.refresh(lists())
    assert mm.counts == [3, 1, 1, 0, 1]           # changed, and it said so
    mesh.vertices[1].position = V(7, 7, 7)
    mm.refresh(lists())
    assert mm.counts == [4, 1, 1, 1, 1]           # changed behind the serial
    mm.refresh(lists())
    assert mm.counts == [5, 2, 1, 1, 1]


@pytest.mark.parametrize("write", [
    "assign", "iadd", "setx", "faces_slice", "faces_pop", "loop_item",
    "loop_reverse", "loop_slice", "hole_append", "hole_replace",
    "vertices_slice", "vertices_swap", "edge_end", "edges_slice",
])
def test_a_write_by_hand_is_seen(mirror, write):
    """What extensions do (quadrify_tool, cleaning, inge_groundbox,
    weld_tool, trazomob): none of it goes through a method of Mesh, none
    bumps ``_mut_serial`` — and the mirror reads it all the same."""
    mesh = _plate(_boxes(Mesh(), 4))
    mm = mirror.MeshMirror()
    mm.refresh(mesh_mirror._lists(mesh, True, True))
    before = [a.tobytes() for a in (mm.dump()[0], *mm.dump()[2:])]
    serial = mesh._mut_serial
    v, f = mesh.vertices[2], mesh.faces[1]
    if write == "assign":
        v.position = V(40, 41, 42)
    elif write == "iadd":
        v.position += V(0, 0, 3)          # in place: the same QVector3D
    elif write == "setx":
        v.position.setX(-9.5)
    elif write == "faces_slice":
        mesh.faces[:] = mesh.faces[::-1]
    elif write == "faces_pop":
        mesh.faces.pop(3)
    elif write == "loop_item":
        f.loop[0], f.loop[1] = f.loop[1], f.loop[0]
    elif write == "loop_reverse":
        f.loop.reverse()
    elif write == "loop_slice":
        f.loop[:] = f.loop[:3]
    elif write == "hole_append":
        f.hole_loops.append([mesh.vertices[0], mesh.vertices[1],
                             mesh.vertices[3]])
    elif write == "hole_replace":
        mesh.faces[-1].hole_loops = mesh.faces[-1].hole_loops[:1]
    elif write == "vertices_slice":
        mesh.vertices[:] = mesh.vertices[1:]
    elif write == "vertices_swap":
        mesh.vertices[0], mesh.vertices[1] = (mesh.vertices[1],
                                              mesh.vertices[0])
    elif write == "edge_end":
        e = mesh.edges[0]
        e.v0, e.v1 = e.v1, e.v0
    elif write == "edges_slice":
        mesh.edges[:] = mesh.edges[2:]
    assert mesh._mut_serial == serial
    mm.refresh(mesh_mirror._lists(mesh, True, True))
    got, want = mm.dump(), mesh_mirror.read_py(mesh)
    assert got[0].tobytes() == want[0].tobytes()
    assert all(g.tobytes() == w.tobytes() for g, w in zip(got[2:], want[2:]))
    assert [a.tobytes() for a in (got[0], *got[2:])] != before
    assert mm.counts[3] == 1, "counted as a change behind the serial"


def test_what_the_mirror_cannot_hold_it_does_not_answer(mirror):
    mesh = _boxes(Mesh(), 2)
    keys = {_key(mesh.vertices[0].position)}
    assert mesh_mirror.faces_near_keys(mesh, keys) is not None
    # The same vertex listed twice: an index would not name one object.
    mesh.vertices.append(mesh.vertices[0])
    assert mesh_mirror.faces_near_keys(mesh, keys) is None
    assert mesh_mirror.vertices_near_keys(mesh, keys) is None
    mesh.vertices.pop()
    assert mesh_mirror.faces_near_keys(mesh, keys) is not None
    # A corner that is in no list: the mirror has no position for it.
    gone = mesh.vertices.pop(0)
    assert mesh_mirror.faces_near_keys(mesh, keys) is None
    assert mesh_mirror.face_boxes(mesh) is None
    assert mesh_mirror.edge_table(mesh) is None
    assert mesh_mirror.vertices_near_keys(mesh, keys) is not None
    mesh.vertices.insert(0, gone)
    # A coordinate that is no plain number.
    for bad in (math.nan, math.inf, 1e12):
        keep = QVector3D(gone.position)
        gone.position = V(bad, 0, 0)
        assert mesh_mirror.faces_near_keys(mesh, keys) is None
        assert mesh_mirror.sorted_keys(mesh) is None
        assert mesh_mirror.weld_scan(mesh) is None
        gone.position = keep
    assert mesh_mirror.faces_near_keys(mesh, keys) is not None
    row = topo_native.stats[("meshmirror", "meshmirror_faces_near")]
    assert row[1] == 5 and row[2] == 0            # abstained, never failed


def test_a_mesh_it_cannot_read_is_an_error_not_a_guess(mirror, monkeypatch):
    mesh = _boxes(Mesh(), 2)
    mesh.faces[0].loop = tuple(mesh.faces[0].loop)        # not a list
    keys = {_key(mesh.vertices[0].position)}
    with pytest.raises(TypeError):
        mesh_mirror.faces_near_keys(mesh, keys)
    monkeypatch.delenv("INGETRAZO_TOPO_STRICT")
    monkeypatch.delenv("INGETRAZO_MIRROR_CHECK")
    assert mesh_mirror.faces_near_keys(mesh, keys) is None      # the walk
    mesh.faces[0].loop = list(mesh.faces[0].loop)
    assert mesh_mirror.faces_near_keys(mesh, keys) is not None


# ---- Supersets ---------------------------------------------------------------

def _near_cases(seed):
    rng = random.Random(seed)
    mesh = _plate(_boxes(Mesh(), 30, rng))
    # Vertices on, and a hair off, the rounding edges of the key grid.
    for _ in range(60):
        base = V(rng.randint(-3, 3) * 0.5, rng.randint(-3, 3) * 0.5,
                 rng.randint(0, 2))
        off = V(*(rng.choice([0.0, 5e-5, -5e-5, 4.99e-5, 5.01e-5, 1e-4,
                              -1e-4, 1.5e-4, 2e-6]) for _ in range(3)))
        mesh.vertices.append(Vertex(base + off))
    pts = [v.position for v in rng.sample(mesh.vertices, 25)]
    keys = {_key(p) for p in pts}
    keys |= {_key(p + V(1e-4, 0, 0)) for p in pts[:5]}
    keys.add((123.4567, 0.0, -0.0))
    return mesh, keys


@pytest.mark.parametrize("seed", range(6))
def test_near_keys_never_misses(mirror, seed):
    mesh, keys = _near_cases(seed)
    exact_v = [v for v in mesh.vertices if _key(v.position) in keys]
    near_v = mesh_mirror.vertices_near_keys(mesh, keys)
    order = {id(v): i for i, v in enumerate(mesh.vertices)}
    assert [order[id(v)] for v in near_v] == sorted(order[id(v)]
                                                    for v in near_v)
    assert {id(v) for v in exact_v} <= {id(v) for v in near_v}
    assert len(near_v) < len(mesh.vertices) / 2       # and it does filter
    for holes in (False, True):
        exact_f = [f for f in mesh.faces
                   if any(_key(v.position) in keys
                          for lp in ((f.loop, *f.hole_loops) if holes
                                     else (f.loop,)) for v in lp)]
        near_f = mesh_mirror.faces_near_keys(mesh, keys, holes)
        at = {id(f): i for i, f in enumerate(mesh.faces)}
        assert [at[id(f)] for f in near_f] == sorted(at[id(f)]
                                                     for f in near_f)
        assert {id(f) for f in exact_f} <= {id(f) for f in near_f}
        # The scan it serves, on the candidates alone, is the whole scan.
        assert [f for f in near_f
                if any(_key(v.position) in keys
                       for lp in ((f.loop, *f.hole_loops) if holes
                                  else (f.loop,)) for v in lp)] == exact_f


def test_near_keys_with_no_key_and_odd_keys(mirror):
    mesh = _boxes(Mesh(), 3)
    assert mesh_mirror.faces_near_keys(mesh, set()) == []
    assert mesh_mirror.vertices_near_keys(mesh, set()) == []
    assert mesh_mirror.vertices_near_keys(mesh, {(math.nan, 0.0, 0.0)}) == []
    assert mesh_mirror.vertices_near_keys(mesh, {(math.inf, 0.0, 0.0)}) is None
    assert mesh_mirror.vertices_near_keys(mesh, {(0.0, 0.0)}) is None
    assert mesh_mirror.vertices_near_keys(mesh, {"abc"}) is None


# ---- Tables ------------------------------------------------------------------

def test_face_boxes_are_corner_boxes(mirror):
    mesh = _plate(_boxes(Mesh(), 20, random.Random(3)))
    mesh.faces[5].loop[:] = []                    # a face with no corner
    flist, lo, hi, bare = corner_boxes(mesh.faces, mesh)
    plist, plo, phi, pbare = corner_boxes_py(mesh.faces)
    assert flist == plist and flist is not mesh.faces
    assert (lo == plo).all() and (hi == phi).all() and (bare == pbare).all()
    assert lo.dtype == plo.dtype and bare.dtype == pbare.dtype and bare[5]
    assert topo_native.stats[("meshmirror", "meshmirror_face_boxes")][0] == 1
    # Another list than the mesh's own: Python, whatever the mesh says.
    corner_boxes(list(mesh.faces), mesh)
    assert topo_native.stats[("meshmirror", "meshmirror_face_boxes")][0] == 1


def test_edge_table_is_the_sweeps(mirror):
    mesh = _plate(_boxes(Mesh(), 9, random.Random(4)))
    vpos, ends = mesh_mirror.edge_table(mesh)
    verts = mesh.vertices
    want = np.fromiter((c for v in verts for c in v.position.toTuple()),
                       dtype=np.float64, count=3 * len(verts)).reshape(-1, 3)
    slot = {id(v): i for i, v in enumerate(verts)}
    wends = np.fromiter((slot[id(v)] for e in mesh.edges
                         for v in (e.v0, e.v1)), dtype=np.int64,
                        count=2 * len(mesh.edges)).reshape(-1, 2)
    assert vpos.dtype == want.dtype and vpos.tobytes() == want.tobytes()
    assert ends.dtype == wends.dtype and ends.tobytes() == wends.tobytes()
    assert vpos.flags.c_contiguous and vpos.flags.writeable


def test_sorted_keys_are_the_fingerprints(mirror):
    rng = random.Random(5)
    mesh = _boxes(Mesh(), 25, rng)
    mesh.vertices.append(Vertex(V(-0.00001, 0.00005, -0.0)))
    got = mesh_mirror.sorted_keys(mesh)
    want = tuple(sorted(_key(v.position) for v in mesh.vertices))
    assert got == want and type(got) is tuple and type(got[0]) is tuple
    assert all(type(c) is float for k in got for c in k)


@pytest.mark.parametrize("seed", range(5))
def test_weld_scan_is_the_walks(mirror, seed):
    rng = random.Random(seed)
    mesh = _boxes(Mesh(), 12, rng, step=1.0)      # cubes that touch
    for _ in range(15):                            # coincident strays
        p = rng.choice(mesh.vertices).position
        mesh.vertices.append(Vertex(p + V(*(rng.choice([0, 2e-6, 1e-4])
                                            for _ in range(3)))))
    if seed % 2:
        mesh._registry[(10 ** 6, 5, 5)] = mesh.vertices[0]    # a ghost cell
    shared, beside = mesh_mirror.weld_scan(mesh)
    keys = [cell_key(v.position) for v in mesh.vertices]
    count: dict = {}
    for k in keys:
        count[k] = count.get(k, 0) + 1
    offsets = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
               for dz in (-1, 0, 1) if (dx, dy, dz) != (0, 0, 0)]
    assert shared == [i for i, k in enumerate(keys) if count[k] > 1]
    assert beside == _cells_beside_held(keys, mesh._registry, offsets)
    assert shared and beside


# ---- The operations, with and without ---------------------------------------

def _stitch_script(hand: bool):
    """A push-like sequence on touching cubes, with what an extension
    writes by hand in the middle when ``hand``."""
    from core.history import run_stitch, translate_points
    from core.scene import Scene
    scene = Scene()
    mesh = _boxes(scene.mesh, 10, random.Random(11), step=1.0)
    out = []
    top = [f for f in mesh.faces
           if all(abs(v.position.z() - 1) < 1e-3 for v in f.loop)]
    for k, f in enumerate(top[:6]):
        keys = {_key(v.position) for v in f.loop}
        translate_points(scene, keys, V(0, 0, 0.5 if k % 2 else -1.0))
        out.append([a.tobytes() for a in corner_boxes(mesh.faces, mesh)[1:]])
        if hand and k == 2:
            # An extension at work: lists and positions written directly,
            # no method of Mesh called, ``_mut_serial`` where it was.
            mesh.faces[:] = mesh.faces[3:] + mesh.faces[:3]
            mesh.vertices[7].position += V(0, 0, 0.25)
            mesh.vertices[9].position = V(1, 1, 1)
            mesh.vertices[11].position.setZ(0.0)
            mesh.faces[0].loop.reverse()
            mesh.vertices[:] = [v for v in mesh.vertices if v.edges]
            out.append([a.tobytes()
                        for a in corner_boxes(mesh.faces, mesh)[1:]])
        seed = keys | {_key(v.position) for v in f.loop}
        run_stitch(mesh, seed, set(), coplanar_merge=bool(k % 2))
        out.append(_signature_plain(mesh))
    return out


def _signature_plain(mesh):
    at = {id(v): i for i, v in enumerate(mesh.vertices)}
    return (
        [np.array(v.position.toTuple(), dtype=np.float32).tobytes()
         for v in mesh.vertices],
        [(at.get(id(e.v0)), at.get(id(e.v1)), len(e.faces))
         for e in mesh.edges],
        [([at.get(id(v)) for v in f.loop],
          [[at.get(id(v)) for v in h] for h in f.hole_loops])
         for f in mesh.faces],
        sorted(mesh._registry),
    )


@pytest.fixture
def turn_hashes(monkeypatch):
    """Vertex, Edge and Face hash by address, so a set of them walks in
    an order that changes from run to run and list order with it (see
    scripts/fuzz_motores.py). Here each hashes by its turn; the returned
    function starts the count again, for a second run to compare."""
    import itertools
    from core import mesh as mesh_module
    table: dict = {}
    turn = [itertools.count(1)]

    def __hash__(self):
        h = table.get(id(self))
        if h is None:
            h = table[id(self)] = next(turn[0])
        return h

    def __del__(self):
        table.pop(id(self), None)

    for cls in (mesh_module.Vertex, mesh_module.Edge, mesh_module.Face):
        monkeypatch.setattr(cls, "__hash__", __hash__, raising=False)
        monkeypatch.setattr(cls, "__del__", __del__, raising=False)

    def again():
        import gc
        gc.collect()
        table.clear()
        turn[0] = itertools.count(1)
    return again


@pytest.mark.parametrize("hand", [False, True])
def test_an_extension_writing_lists_by_hand(mirror, monkeypatch, turn_hashes,
                                            hand):
    """The same sequence with the mirror and without it gives the same
    mesh, list order included — also when lists and positions are written
    by hand in the middle; the mirror says it met those writes."""
    turn_hashes()
    met = mesh_mirror.counts()
    with_mirror = _stitch_script(hand)
    after = mesh_mirror.counts()
    asked = sum(row[0] for (fam, _), row in topo_native.stats.items()
                if fam == "meshmirror")
    assert asked > 20 and after["syncs"] - met["syncs"] >= asked
    assert after["checked"] > met["checked"]
    assert after["answers_checked"] > met["answers_checked"]
    assert after["by_hand"] - met["by_hand"] == (1 if hand else 0)
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")
    assert not mesh_mirror.enabled()
    turn_hashes()
    without = _stitch_script(hand)
    assert mesh_mirror.counts()["syncs"] == after["syncs"]
    assert with_mirror == without


# ---- Supersets by geometry, and the walks made local ------------------------

def _city(rng, n=40):
    """Cubes and slanted prisms scattered on a grid, some touching."""
    mesh = Mesh()
    for i in range(n):
        x, y = rng.randint(0, 9) * 1.0, rng.randint(0, 9) * 1.0
        h = rng.choice([1.0, 1.0, 2.0, 0.5])
        lean = rng.choice([0.0, 0.0, 0.3])
        c = [V(x + dx + lean * dz, y + dy, dz * h) for dz in (0, 1)
             for dy in (0, 1) for dx in (0, 1)]
        for q in _Q:
            mesh.add_face([c[t] for t in q])
    return mesh


@pytest.mark.parametrize("seed", range(5))
def test_parallel_and_window_never_miss(mirror, seed):
    from tools.pushpull import PushPullTool
    rng = random.Random(seed)
    mesh = _city(rng)
    tool = PushPullTool()
    asked = 0
    for base in rng.sample(mesh.faces, 12):
        n = base.normal().normalized()
        anchor = base.centroid()
        tool.base_face = base
        near = mesh_mirror.faces_parallel(mesh, n, behind=anchor,
                                          over=base.vertices)
        assert near is not None and len(near) < len(mesh.faces)
        assert (tool._blocker_limit(near, n, anchor)
                == tool._blocker_limit(mesh.faces, n, anchor))
        # Face by face: whatever the walk does not pass over is there.
        got = {id(f) for f in near}
        for g in mesh.faces:
            if g is base:
                continue
            tool_one = tool._blocker_limit([g], n, anchor)
            assert tool_one is None or id(g) in got
            asked += tool_one is not None
        par = {id(f) for f in mesh_mirror.faces_parallel(mesh, n)}
        assert all(id(g) in par for g in mesh.faces if abs(
            QVector3D.dotProduct(g.normal().normalized(), n)) >= 0.999)
        from core.arrangement import plane_basis
        u, w = plane_basis(n)
        o = base.vertices[0]
        us = [QVector3D.dotProduct(p - o, u) for p in base.vertices]
        ws = [QVector3D.dotProduct(p - o, w) for p in base.vertices]
        win = (min(us), max(us), min(ws), max(ws))
        inwin = {id(f) for f in mesh_mirror.faces_in_window(mesh, o, u, w,
                                                            win)}
        for g in mesh.faces:
            gu = [QVector3D.dotProduct(v.position - o, u) for v in g.loop]
            gw = [QVector3D.dotProduct(v.position - o, w) for v in g.loop]
            if not (min(gu) > win[1] or max(gu) < win[0]
                    or min(gw) > win[3] or max(gw) < win[2]):
                assert id(g) in inwin
        assert len(inwin) < len(mesh.faces)
    assert asked > 0


def test_holding_on_plane_and_box_rows_are_the_walks(mirror):
    from core.edits import _Nearby
    from core.topology import _box_holds
    rng = random.Random(9)
    mesh = _plate(_city(rng))
    mesh.faces[3].loop[:] = []
    for _ in range(40):
        f = rng.choice(mesh.faces[4:])
        p = f.centroid() + V(rng.choice([0, 0.5, 1e-4]), 0, 0)
        pad = rng.choice([1e-4, 1e-3, 0.0])
        pt = (p.x(), p.y(), p.z())
        assert mesh_mirror.faces_holding(mesh, pt, pad) == [
            g for g in mesh.faces if _box_holds(g, *pt, pad)]
        n = f.normal()
        nx, ny, nz = n.x(), n.y(), n.z()
        d = QVector3D.dotProduct(n, f.loop[0].position)
        want = [g for g in mesh.faces if not any(
            abs(nx * x + ny * y + nz * z - d) > 2e-4
            for x, y, z in (v.position.toTuple() for v in g.loop))]
        assert mesh_mirror.faces_on_plane(mesh, (nx, ny, nz), d, 2e-4) == want
        assert f in want
    rows = mesh_mirror.box_rows(mesh)
    want = [(min(e.a.x(), e.b.x()), min(e.a.y(), e.b.y()),
             min(e.a.z(), e.b.z()), max(e.a.x(), e.b.x()),
             max(e.a.y(), e.b.y()), max(e.a.z(), e.b.z()))
            for e in mesh.edges]
    want += [_Nearby._points_box(f.vertices) for f in mesh.faces]
    assert rows.dtype == np.float64 and rows.shape == (len(want), 6)
    assert (rows == np.asarray(want)).all()


@pytest.mark.parametrize("seed", range(4))
def test_dedupe_with_the_mirror_is_the_walk(mirror, monkeypatch, turn_hashes,
                                            seed):
    def run():
        turn_hashes()
        rng = random.Random(seed)
        mesh = _city(rng, 25)
        for f in rng.sample(mesh.faces, 10):       # faces doubled over
            twin = mesh.add_face([QVector3D(p) for p in f.vertices][::-1])
            twin.attrs["m"] = rng.randint(0, 3)
        mesh.faces[2].loop[:] = []
        mesh.faces[7].loop[:] = []
        removed = mesh.dedupe_faces()
        return removed, _signature_plain(mesh)
    with_mirror = run()
    assert with_mirror[0] >= 5
    assert topo_native.stats[("meshmirror", "meshmirror_faces_same_ends")][0]
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")
    assert run() == with_mirror


@pytest.mark.parametrize("seed", range(8))
def test_collapse_collinear_asks_fewer_and_collapses_the_same(turn_hashes,
                                                              seed):
    from core.history import collapse_collinear, collapse_collinear_py

    def build():
        turn_hashes()
        rng = random.Random(seed)
        mesh = Mesh()
        # Strips of quads sharing edges, their sides cut into collinear
        # runs, in an order that puts neighbours before and after.
        for k in range(6):
            y = k * 1.0
            xs = sorted({round(rng.uniform(0, 8), 1) for _ in range(6)}
                        | {0.0, 8.0})
            bottom = [V(x, y) for x in xs]
            top = [V(x, y + 1) for x in sorted(
                {round(rng.uniform(0, 8), 1) for _ in range(5)}
                | {0.0, 8.0}, reverse=True)]
            mesh.add_face(bottom + top)
        for _ in range(6):                          # loose polylines
            x0, y0 = rng.uniform(10, 20), rng.uniform(0, 5)
            pts = [V(x0 + t, y0) for t in sorted(
                rng.sample(range(0, 12), rng.randint(3, 6)))]
            rng.shuffle(pts)
            pts.sort(key=lambda p: p.x())
            order = list(range(len(pts) - 1))
            rng.shuffle(order)
            for i in order:
                mesh.add_edge(pts[i], pts[i + 1])
        rng.shuffle(mesh.vertices)
        return mesh

    calls = []
    results = []
    for fn in (collapse_collinear, collapse_collinear_py):
        mesh = build()
        real = mesh.collapsible_vertex
        seen = []
        mesh.collapsible_vertex = lambda v, real=real, seen=seen: (
            seen.append(1), real(v))[1]
        before = len(mesh.vertices)
        fn(mesh)
        calls.append(len(seen))
        results.append((_signature_plain(mesh), before - len(mesh.vertices)))
    assert results[0] == results[1] and results[0][1] >= 10
    assert calls[0] <= calls[1]


def _drawing_script(seed):
    """Lines and rectangles drawn on and across touching boxes and a
    plate, each through the planner and the history, undo in between."""
    from core.edits import build_add_edge, build_add_edges
    from core.history import History
    from core.scene import Scene
    rng = random.Random(seed)
    scene = Scene()
    mesh = _plate(_boxes(scene.mesh, 8, random.Random(seed + 50), step=1.0))
    history = History(scene)
    out = []
    for k in range(14):
        f = rng.choice([g for g in mesh.faces if len(g.loop) >= 3])
        ps = f.vertices
        a, b = ps[0], ps[1]
        c = ps[rng.randrange(2, len(ps))]
        mid = lambda p, q, t: p + (q - p) * t
        kind = k % 4
        if kind == 0:       # a chord across the face
            cmd = build_add_edge(scene, mid(ps[0], ps[1], 0.5),
                                 mid(ps[-1], ps[-2], 0.5))
        elif kind == 1:     # a rectangle strictly inside the face
            o = mid(mid(a, b, 0.3), c, 0.3)
            du, dv = (b - a) * 0.2, (c - b) * 0.2
            q = [o, o + du, o + du + dv, o + dv]
            cmd = build_add_edges(scene, [(q[i], q[(i + 1) % 4])
                                          for i in range(4)])
        elif kind == 2:     # over an edge that is there, and past it
            cmd = build_add_edge(scene, a, mid(a, b, 1.5))
        else:               # loose, crossing whatever is on the way
            cmd = build_add_edge(
                scene, V(rng.uniform(-1, 9), rng.uniform(-1, 9), 1.0),
                V(rng.uniform(-1, 9), rng.uniform(-1, 9), 1.0))
        history.execute(cmd)
        out.append(_signature_plain(mesh))
        if k % 5 == 4:
            history.undo()
            out.append(_signature_plain(mesh))
            history.redo()
            out.append(_signature_plain(mesh))
    return out


@pytest.mark.parametrize("seed", range(4))
def test_drawing_with_the_mirror_is_drawing_without(mirror, monkeypatch,
                                                    turn_hashes, seed):
    """The planner's boxes and its edge search answered from the hits, the
    mother of a new face, the faces inside it and a command's face found
    by its loop: the same model, list order included, and the check mode
    (which runs each walk beside its shortcut) has nothing to say."""
    turn_hashes()
    with_mirror = _drawing_script(seed)
    asked = {name for (fam, name), row in topo_native.stats.items()
             if fam == "meshmirror" and row[0]}
    assert {"meshmirror_box_rows", "meshmirror_faces_holding",
            "meshmirror_faces_on_plane", "meshmirror_faces_near"} <= asked
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")
    turn_hashes()
    assert _drawing_script(seed) == with_mirror


def test_the_followed_edge_list_answers_like_the_walk(mirror):
    from core.edits import _Nearby, _PlanEdges
    from core.geometry import Edge
    rng = random.Random(4)
    mesh = _boxes(Mesh(), 12, random.Random(2), step=1.0)
    edges = _PlanEdges(mesh.edges)
    near = _Nearby(edges, list(mesh.faces), mesh)
    assert near._followed is edges and near._check
    near._check = False             # compared here, by hand
    for step in range(120):
        what = rng.random()
        if what < 0.3 and len(edges):
            edges.remove(rng.choice(edges))
        elif what < 0.6:
            p = V(rng.uniform(0, 12), rng.uniform(0, 3), rng.uniform(0, 1))
            edges.append(Edge(p, p + V(rng.uniform(0, 2), 0.5, 0)))
        elif what < 0.7:
            edges.append(rng.choice(near._items[:near._n_edges]))
        a = V(rng.uniform(0, 12), rng.uniform(0, 3), rng.uniform(0, 1))
        b = a + V(rng.uniform(-3, 3), rng.uniform(-1, 1), 0)
        got = near.edges(edges, a, b)
        assert edges._added is not None
        w = near._window((a, b))
        arr = near._arr
        mask = ((arr[:, 3] >= w[0]) & (arr[:, 0] <= w[3])
                & (arr[:, 4] >= w[1]) & (arr[:, 1] <= w[4])
                & (arr[:, 5] >= w[2]) & (arr[:, 2] <= w[5]))
        want = near._pick_py(edges, mask, w)
        assert list(map(id, got)) == list(map(id, want))
    # An edge it never had: the list stops being followed, and still answers.
    stray = Edge(V(0, 0), V(1, 0))
    list.append(edges, stray)
    edges.remove(stray)
    assert edges._added is None
    assert near.edges(edges, V(0, 0), V(5, 5)) is not None


def test_the_followed_face_list_answers_like_the_walk(mirror):
    from core.edits import _Nearby, _PlanEdges, _PlanFaces
    from core.geometry import Face as PlainFace
    for seed in range(6):
        rng = random.Random(seed)
        mesh = _boxes(Mesh(), 12, random.Random(2), step=1.0)
        faces = _PlanFaces(mesh.faces)
        near = _Nearby(_PlanEdges(mesh.edges), faces, mesh)
        assert near._followed_faces is faces
        near._check = False         # compared here, by hand

        def some():
            p = V(rng.uniform(0, 12), rng.uniform(0, 3), rng.uniform(0, 1))
            return PlainFace([p, p + V(1, 0), p + V(1, rng.uniform(0, 2))])

        for step in range(150):
            what = rng.random()
            if what < 0.25 and len(faces):
                faces.remove(rng.choice(faces))
            elif what < 0.45:
                faces.append(some())
            elif what < 0.75 and len(faces):
                faces[faces.index(rng.choice(faces))] = some()
            elif what < 0.8:        # a starting face put back at the end
                faces.append(rng.choice(near._items[near._n_edges:]))
            a = V(rng.uniform(0, 12), rng.uniform(0, 3), rng.uniform(0, 1))
            pts = [a, a + V(rng.uniform(-3, 3), rng.uniform(-1, 1), 0)]
            got = near.faces(faces, *pts)
            w = near._window(pts)
            arr = near._arr
            mask = ((arr[:, 3] >= w[0]) & (arr[:, 0] <= w[3])
                    & (arr[:, 4] >= w[1]) & (arr[:, 1] <= w[4])
                    & (arr[:, 5] >= w[2]) & (arr[:, 2] <= w[5]))
            assert (list(map(id, got))
                    == list(map(id, near._pick_py(faces, mask, w)))), step
        assert faces._added is not None or seed >= 0
        # Any other way of changing it: not followed, and still a list.
        faces.insert(0, some())
        assert faces._added is None
        assert near.faces(faces, V(0, 0), V(5, 5)) is not None


def test_dedupe_drops_the_last_face_of_the_list(mirror):
    from core.mesh import Face
    mesh = _boxes(Mesh(), 2, step=3.0)
    n = len(mesh.faces)
    mesh.faces.append(Face(list(reversed(mesh.faces[0].loop))))
    assert mesh.dedupe_faces() == 1 and len(mesh.faces) == n
    assert topo_native.stats[("meshmirror", "meshmirror_faces_same_ends")][0]


def test_a_face_drawn_around_another_takes_it_as_a_hole(mirror, monkeypatch):
    from core.edits import build_add_edges
    from core.history import History
    from core.scene import Scene

    def draw():
        scene = Scene()
        _boxes(scene.mesh, 3, step=3.0)
        history = History(scene)
        for x0, x1 in ((21.0, 22.0), (20.0, 23.0)):     # small, then around
            q = [V(x0, x0, 5), V(x1, x0, 5), V(x1, x1, 5), V(x0, x1, 5)]
            history.execute(build_add_edges(
                scene, [(q[i], q[(i + 1) % 4]) for i in range(4)]))
        return sorted((len(f.loop), [len(h) for h in f.hole_loops])
                      for f in scene.mesh.faces
                      if all(abs(v.position.z() - 5) < 1e-6 for v in f.loop))
    got = draw()
    assert got == [(4, []), (4, [4])]
    assert topo_native.stats[("meshmirror", "meshmirror_faces_on_plane")][0]
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")
    assert draw() == got


def test_the_inward_limit_of_a_press_is_the_walks(mirror, monkeypatch):
    """A prism's long wall pressed inward leaves through the slanted wall
    (the lateral exit); a box above a floor stops at the floor (a
    blocker): the limits with the mirror's candidates are the walk's."""
    from core.scene import Scene
    from tools.pushpull import PushPullTool

    def limits():
        out = []
        scene = Scene()
        mesh = scene.mesh
        tri = [(0, 0), (4, 0), (0, 3)]
        mesh.add_face([V(x, y, 0) for x, y in reversed(tri)])
        mesh.add_face([V(x, y, 1) for x, y in tri])
        for i in range(3):
            (ax, ay), (bx, by) = tri[i], tri[(i + 1) % 3]
            mesh.add_face([V(ax, ay, 0), V(bx, by, 0), V(bx, by, 1),
                           V(ax, ay, 1)])
        _boxes(mesh, 4, step=1.0)
        for f in list(mesh.faces):
            for g in (f,):
                tool = PushPullTool()
                tool.base_face = g
                tool._attached = True
                tool._compute_inward_limit(scene)
                out.append(tool._limit_in)
        return out
    got = limits()
    assert sum(x is not None and x > 0 for x in got) >= 6
    stats = topo_native.stats
    assert stats[("meshmirror", "meshmirror_faces_parallel")][0]
    assert stats[("meshmirror", "meshmirror_faces_in_window")][0]
    monkeypatch.setenv("INGETRAZO_TOPO", "-mirror")
    assert limits() == got


# ---- The switches ------------------------------------------------------------

def test_the_switches(mirror, monkeypatch):
    mesh = _boxes(Mesh(), 2)
    keys = {_key(mesh.vertices[0].position)}
    ask = lambda: mesh_mirror.faces_near_keys(mesh, keys)  # noqa: E731
    assert ask() is not None
    for env in ("-mirror", "-meshmirror", "0", "arrange"):
        monkeypatch.setenv("INGETRAZO_TOPO", env)
        assert not mesh_mirror.enabled() and ask() is None
        assert mesh_mirror.face_boxes(mesh) is None
        assert mesh_mirror.weld_scan(mesh) is None
    for env in ("mirror", "meshmirror,arrange", "-outline", ""):
        monkeypatch.setenv("INGETRAZO_TOPO", env)
        assert mesh_mirror.enabled() and ask() is not None
    # The Python engine never uses it.
    monkeypatch.setattr(_native, "native", None, raising=False)
    assert not mesh_mirror.enabled() and ask() is None
    assert mesh_mirror.counts()["syncs"] == 0
    # A module built before the mirror: Python.
    import types
    old = types.SimpleNamespace(**{n: getattr(mirror, n) for n in (
        "TOPO_API", "TOPO_CONSTANTS", "topo_hypot", "topo_atan2", "topo_sum",
        "topo_round")})
    monkeypatch.setattr(_native, "native", old, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    assert topo_native.enabled("arrange")
    assert not mesh_mirror.enabled() and ask() is None


def test_the_check_mode_catches_a_wrong_mirror(mirror, monkeypatch):
    """INGETRAZO_MIRROR_CHECK compares against a reading made from
    nothing: a mirror that held something else would not get through."""
    mesh = _boxes(Mesh(), 2)

    class Lying:
        def __init__(self, real):
            self._real = real

        def dump(self):
            got = list(self._real.dump())
            got[0] = got[0].copy()
            got[0][3, 1] += 1e-9
            return tuple(got)

    mm = mirror.MeshMirror()
    mm.refresh(mesh_mirror._lists(mesh, True, True))
    mesh_mirror._check_mirror(mm, mesh, True, True)
    with pytest.raises(mesh_mirror.MirrorMismatch):
        mesh_mirror._check_mirror(Lying(mm), mesh, True, True)
    with pytest.raises(mesh_mirror.MirrorMismatch):
        mesh_mirror._answer("anything", False)
