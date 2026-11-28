# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Rust kernels of the "orient" family (rust/ingetrazo_core/src/
orient.rs) against their Python twins in core/orient.py.

Parity is exact: the same rays to the bit, the same probe of every face,
the same verdict face by face, the same faces turned in the same order and
the same ``interior`` marks. Never a tolerance."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core import _native, orient, topo_native
from core.mesh import Face, Mesh

STATES = ("orient", "orient_side_states")
PROBES = ("orient", "orient_probes")


def _module():
    mod = _native.available()
    if mod is None or not hasattr(mod, "orient_side_states"):
        pytest.skip("native module with the orient kernels not built")
    return mod


@pytest.fixture
def door(monkeypatch):
    """The module behind the door, strict: a kernel that raises fails the
    test instead of quietly handing the job to Python."""
    mod = _module()
    monkeypatch.setattr(_native, "native", mod, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    monkeypatch.setattr(topo_native, "stats", {})
    monkeypatch.setattr(topo_native, "_logged_errors", set())
    monkeypatch.setattr(orient, "_kernels_probed", None)
    monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    monkeypatch.setenv("INGETRAZO_TOPO_STRICT", "1")
    assert topo_native.failure() is None
    assert orient._kernel_hypot() is not None
    return mod


def _row(name):
    return list(topo_native.stats.get(name, [0, 0, 0]))


# ---- Solids ------------------------------------------------------------------

class _Builder:
    """Faces as position loops, placed by one rigid map and wound at
    random, then added to a mesh."""

    def __init__(self, rng: random.Random, tilt: bool, turn: float) -> None:
        self.rng = rng
        self.turn = turn
        self.loops: list = []
        if tilt:
            a = np.array([rng.gauss(0, 1) for _ in range(3)])
            b = np.array([rng.gauss(0, 1) for _ in range(3)])
            x = a / np.linalg.norm(a)
            y = b - x * (b @ x)
            y /= np.linalg.norm(y)
            self.rot = np.stack([x, y, np.cross(x, y)])
            self.off = np.array([rng.uniform(-50, 50) for _ in range(3)])
        else:
            self.rot = np.eye(3)
            self.off = np.zeros(3)

    def face(self, loop, holes=()) -> None:
        self.loops.append((list(loop), [list(h) for h in holes]))

    def quad(self, a, b, c, d) -> None:
        self.face([a, b, c, d])

    def box(self, x0, y0, z0, x1, y1, z1, skip=()) -> None:
        sides = [
            [(x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)],
            [(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)],
            [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)],
            [(x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)],
            [(x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)],
            [(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)],
        ]
        for i, s in enumerate(sides):
            if i not in skip:
                self.face(s)

    def into(self, mesh: Mesh) -> list:
        made = []
        for loop, holes in self.loops:
            if self.rng.random() < self.turn:
                loop = loop[::-1]
            pts = [self._at(p) for p in loop]
            hs = [[self._at(p) for p in h] for h in holes]
            try:
                made.append(mesh.add_face(pts, hs or None))
            except Exception:  # noqa: BLE001 — a loop the mesh refuses
                pass
        return made

    def _at(self, p) -> QVector3D:
        x, y, z = (self.rot.T @ np.asarray(p, dtype=float)) + self.off
        return QVector3D(float(x), float(y), float(z))


def _boxes(b, rng):
    for k in range(rng.randint(1, 4)):
        x = 5.0 * k + rng.uniform(0, 1)
        b.box(x, rng.uniform(-1, 1), rng.uniform(-1, 1),
              x + rng.uniform(0.2, 3), 2 + rng.uniform(0, 2),
              2 + rng.uniform(0, 2))


def _nested(b, rng):
    b.box(0, 0, 0, 6, 6, 6)
    b.box(1, 1, 1, 3, 3, 3)
    if rng.random() < 0.5:
        b.box(1.5, 1.5, 1.5, 2.5, 2.5, 2.5)
    if rng.random() < 0.5:
        b.box(4, 4, 4, 5, 5, 5)


def _rooms(b, rng):
    """Rooms in a row sharing walls: every wall edge carries three faces."""
    n = rng.randint(2, 5)
    w = [rng.uniform(0.5, 2) for _ in range(n)]
    x = 0.0
    for k in range(n):
        x1 = x + w[k]
        b.quad((x, 0, 0), (x, 1, 0), (x1, 1, 0), (x1, 0, 0))
        b.quad((x, 0, 1), (x1, 0, 1), (x1, 1, 1), (x, 1, 1))
        b.quad((x, 0, 0), (x1, 0, 0), (x1, 0, 1), (x, 0, 1))
        b.quad((x, 1, 0), (x, 1, 1), (x1, 1, 1), (x1, 1, 0))
        b.quad((x, 0, 0), (x, 0, 1), (x, 1, 1), (x, 1, 0))     # wall
        x = x1
    b.quad((x, 0, 0), (x, 1, 0), (x, 1, 1), (x, 0, 1))


def _slabs(b, rng):
    """A tower of pushes that kept their base: partitions in a row."""
    n = rng.randint(2, 6)
    z = 0.0
    b.quad((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))
    for _ in range(n):
        z1 = z + rng.choice([0.1, 0.25, 1.0])
        b.quad((0, 0, z), (1, 0, z), (1, 0, z1), (0, 0, z1))
        b.quad((0, 1, z), (0, 1, z1), (1, 1, z1), (1, 1, z))
        b.quad((0, 0, z), (0, 0, z1), (0, 1, z1), (0, 1, z))
        b.quad((1, 0, z), (1, 1, z), (1, 1, z1), (1, 0, z1))
        b.quad((0, 0, z1), (1, 0, z1), (1, 1, z1), (0, 1, z1))
        z = z1


def _open_box(b, rng):
    b.box(0, 0, 0, 2, 3, 1, skip=(rng.randrange(6),))
    if rng.random() < 0.5:
        b.box(5, 0, 0, 6, 1, 1)


def _edge_touch(b, rng):
    """Two solids meeting along one edge (four faces on it)."""
    b.box(0, 0, 0, 1, 1, 1)
    b.box(1, 1, 0, 2, 2, 1)
    if rng.random() < 0.5:
        b.box(2, 2, 1, 3, 3, 2)             # and one by a corner


def _coplanar(b, rng):
    """A box whose sides are cut into coplanar pieces."""
    n = rng.randint(2, 4)
    b.box(0, 0, 0, n, 1, 1, skip=(0, 1, 2, 3))
    for k in range(n):
        b.quad((k, 0, 0), (k, 1, 0), (k + 1, 1, 0), (k + 1, 0, 0))
        b.quad((k, 0, 1), (k + 1, 0, 1), (k + 1, 1, 1), (k, 1, 1))
        b.face([(k, 0, 0), (k + 1, 0, 0), (k + 1, 0, 1)])
        b.face([(k, 0, 0), (k + 1, 0, 1), (k, 0, 1)])
        b.face([(k, 1, 0), (k, 1, 1), (k + 1, 1, 1)])
        b.face([(k, 1, 0), (k + 1, 1, 1), (k + 1, 1, 0)])


def _sphere(b, rng):
    """A closed mesh of triangles."""
    seg, rings = rng.randint(4, 9), rng.randint(3, 6)
    r = rng.uniform(0.3, 4)
    c = [rng.uniform(-2, 2) for _ in range(3)]

    def p(i, j):
        th = math.pi * j / rings
        ph = 2 * math.pi * (i % seg) / seg
        return (c[0] + r * math.sin(th) * math.cos(ph),
                c[1] + r * math.sin(th) * math.sin(ph),
                c[2] + r * math.cos(th))
    for j in range(rings):
        for i in range(seg):
            if j > 0:
                b.face([p(i, j), p(i, j + 1), p(i + 1, j)])
            if j < rings - 1:
                b.face([p(i + 1, j), p(i, j + 1), p(i + 1, j + 1)])


def _rim(n):
    """The base under a relief of n × n cells, a corner at every cell."""
    return ([(i, 0, 0) for i in range(n)] + [(n, j, 0) for j in range(n)]
            + [(i, n, 0) for i in range(n, 0, -1)]
            + [(0, j, 0) for j in range(n, 0, -1)])


def _terrain(b, rng):
    """A relief of triangles: closed over a flat base, or the open sheet."""
    n = rng.randint(2, 6)
    h = [[rng.uniform(1, 2) for _ in range(n + 1)] for _ in range(n + 1)]
    for i in range(n):
        for j in range(n):
            a, bb = (i, j, h[i][j]), (i + 1, j, h[i + 1][j])
            c, d = (i + 1, j + 1, h[i + 1][j + 1]), (i, j + 1, h[i][j + 1])
            b.face([a, bb, c])
            b.face([a, c, d])
    if rng.random() < 0.4:
        return                              # the open sheet
    for i in range(n):
        for y in (0, n):
            b.face([(i, y, 0), (i + 1, y, 0), (i + 1, y, h[i + 1][y]),
                    (i, y, h[i][y])])
            b.face([(y, i, 0), (y, i + 1, 0), (y, i + 1, h[y][i + 1]),
                    (y, i, h[y][i])])
    b.face(_rim(n))


def _tube(b, rng):
    """A block with a hole through it: two holed caps."""
    lo, hi = rng.uniform(0.5, 1.2), rng.uniform(1.8, 2.5)
    hole = [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]
    # Caps wound to look out, their hole walked either way round.
    b.face([(0, 0, 0), (0, 3, 0), (3, 3, 0), (3, 0, 0)],
           [[(x, y, 0) for x, y in hole[::rng.choice([1, -1])]]])
    b.face([(0, 0, 1), (3, 0, 1), (3, 3, 1), (0, 3, 1)],
           [[(x, y, 1) for x, y in hole[::rng.choice([1, -1])]]])
    b.box(0, 0, 0, 3, 3, 1, skip=(0, 1))
    for k in range(4):
        (x0, y0), (x1, y1) = hole[k], hole[(k + 1) % 4]
        b.quad((x0, y0, 0), (x0, y0, 1), (x1, y1, 1), (x1, y1, 0))


def _notched(b, rng):
    """A prism over a U: its caps' corner average falls in the notch."""
    d = rng.uniform(0.6, 2.5)
    u = [(0, 0), (3, 0), (3, 3), (2, 3), (2, d), (1, d), (1, 3), (0, 3)]
    b.face([(x, y, 0) for x, y in u])
    b.face([(x, y, 1) for x, y in u])
    for k in range(len(u)):
        (x0, y0), (x1, y1) = u[k], u[(k + 1) % len(u)]
        b.quad((x0, y0, 0), (x1, y1, 0), (x1, y1, 1), (x0, y0, 1))


def _sliver(b, rng):
    """A solid with faces of no area and of almost none hanging on it."""
    b.box(0, 0, 0, 1, 1, 1)
    b.face([(0, 0, 1), (0.5, 0, 1), (1, 0, 1)])
    b.face([(0, 0, 0), (1, 0, 0), (0.5, 1e-5, 0)])
    b.face([(0, 1, 1), (1, 1, 1), (0.5, 1 + 3e-7, 1)])


def _mixture(b, rng):
    kinds = [_boxes, _rooms, _slabs, _open_box, _sphere, _tube, _notched]
    for k, kind in enumerate(rng.sample(kinds, rng.randint(2, 4))):
        part = _Builder(rng, False, 0.0)
        kind(part, rng)
        dx = 20.0 * (k + 1)
        for loop, holes in part.loops:
            b.face([(x + dx, y, z) for x, y, z in loop],
                   [[(x + dx, y, z) for x, y, z in h] for h in holes])


KINDS = (_boxes, _nested, _rooms, _slabs, _open_box, _edge_touch, _coplanar,
         _sphere, _terrain, _tube, _notched, _sliver, _mixture)


def _solid(seed: int, kind=None):
    """``(mesh, faces)`` — the same for the same seed."""
    rng = random.Random(seed)
    kind = kind or KINDS[seed % len(KINDS)]
    turn = rng.choice([0.0, 0.0, 0.3, 0.5, 1.0])
    b = _Builder(rng, tilt=rng.random() < 0.5, turn=turn)
    kind(b, rng)
    mesh = Mesh()
    return mesh, b.into(mesh)


def _picture(mesh, flipped):
    """Everything a pass leaves behind, in order."""
    vid = {v: i for i, v in enumerate(mesh.vertices)}
    fid = {f: i for i, f in enumerate(mesh.faces)}
    return ([fid[f] for f in flipped],
            [f.interior for f in mesh.faces],
            [[vid[v] for v in f.loop] for f in mesh.faces],
            [[[vid[v] for v in h] for h in f.hole_loops] for f in mesh.faces],
            [repr(sorted(f.attrs.items())) for f in mesh.faces])


def _run(monkeypatch, kernels: bool, seed: int, how: int, kind=None):
    """One pass over the solid of ``seed``: ``how`` 0 the whole mesh, 1
    scoped to a few faces, 2 face by face, 3 with another random seed."""
    if kernels:
        monkeypatch.delenv("INGETRAZO_TOPO", raising=False)
    else:
        monkeypatch.setenv("INGETRAZO_TOPO", "-orient")
    mesh, faces = _solid(seed, kind)
    for i, f in enumerate(mesh.faces):
        if i % 3 == 0:                      # paint by side travels with a flip
            f.attrs = {"color": [i, 0, 0, 255], "back": {"color": [0, i, 0, 255]}}
    pick = random.Random(seed * 7 + how)
    if not mesh.faces:
        return None
    if how == 0:
        flipped = orient.orient_outward(mesh)
    elif how == 1:
        only = pick.sample(mesh.faces, min(len(mesh.faces), pick.randint(1, 3)))
        flipped = orient.orient_outward(mesh, only=only)
    elif how == 2:
        some = pick.sample(mesh.faces, min(len(mesh.faces), 6))
        flipped = orient.orient_outward_each(mesh, some)
    else:
        flipped = orient.orient_outward(mesh, seed=pick.randint(0, 10 ** 6))
    again = orient.orient_outward(mesh)
    return _picture(mesh, flipped), _picture(mesh, again)


# ---- What a pass reads of the mesh ----------------------------------------------

def test_the_skins_counted_by_numpy_are_the_same():
    skins = holed = 0
    for seed in range(700):
        mesh, _faces = _solid(seed)
        if not mesh.faces:
            continue
        comp = orient._face_components(mesh)
        for faces in (list(mesh.faces)[::2], [], list(mesh.faces)):
            want = orient._coherent_shells_py(faces, comp)
            assert orient._coherent_shells_np(faces, comp) == want
        skins += len(want)
        holed += bool(want) and any(f.hole_loops for f in mesh.faces)
    # Skins with holed caps among them: a hole is read against its face.
    assert skins > 150 and holed > 8


def test_the_partitions_a_pass_starts_from():
    """Every edge of theirs shared by three faces or more."""
    some = 0
    for seed in range(400):
        mesh, _faces = _solid(seed)
        if not mesh.faces:
            continue
        tris = orient._face_triangles(mesh)
        scope = list(mesh.faces)[seed % 2::1 + seed % 2]
        touches = set()
        count: dict = {}
        for e in mesh.edges:
            for f in e.faces:
                count[f] = count.get(f, 0) + 1
                if len(e.faces) < 3:
                    touches.add(f)
        want = {f for f in scope
                if f in tris and count.get(f) and f not in touches}
        assert orient._likely_partitions(mesh, scope, tris) == want
        some += bool(want)
    assert some > 40


def test_the_components_of_a_scope_are_the_floods(monkeypatch):
    several = 0
    for seed in range(500):
        mesh, _faces = _solid(seed)
        if not mesh.faces:
            continue
        rng = random.Random(seed)
        roots = rng.sample(mesh.faces, min(len(mesh.faces), rng.randint(1, 4)))
        roots.append(Face([]))              # one that is not of the mesh
        live = set(mesh.faces)
        want: dict = {}
        orient._flood_components(roots, live, want, 0)
        several += len(set(want.values())) > 1
        assert orient._scope_components_arrays(mesh, roots, live) == want
        for big in (4096, 0):
            # A flood that is let finish, and one dropped at its first face.
            monkeypatch.setattr(orient, "_FLOOD_BIG", big)
            assert orient._scope_components(mesh, roots, live) == want
    assert several > 30


def test_the_triangles_packed_from_the_memo_are_the_same():
    for seed in range(200):
        mesh, _faces = _solid(seed)
        if not mesh.faces:
            continue
        for turn in range(3):
            tris = orient._face_triangles(mesh)
            faces = list(tris)
            want = orient._pack_lists([tris[f] for f in faces])
            got = orient._pack_faces(mesh, faces, tris)
            for name in ("a", "e1", "e2", "face_idx"):
                g, w = getattr(got, name), getattr(want, name)
                assert g.dtype == w.dtype and g.shape == w.shape
                assert g.tobytes() == w.tobytes()
            memo = orient._tri_memo(mesh)
            with_memo = orient._loop_rows(faces, tris, memo)
            plain = orient._loop_rows(faces)
            assert all(a.tobytes() == b.tobytes()
                       for a, b in zip(with_memo, plain))
            if turn == 0:                   # move a corner: its faces re-read
                v = mesh.vertices[seed % len(mesh.vertices)]
                v.position = v.position + QVector3D(0.25, -0.5, 0.125)
            elif turn == 1:                 # turn a face: kept rows are stale
                orient.turn_face_over(mesh.faces[seed % len(mesh.faces)])
    # Triangles from before a corner moved are not the memo's any more:
    # those faces' corners are read from the faces themselves.
    mesh, _faces = _solid(4, _boxes)
    old = orient._face_triangles(mesh)
    v = mesh.vertices[0]
    v.position = v.position + QVector3D(0.5, 0.5, 0.5)
    new = orient._face_triangles(mesh)
    assert any(new[f] is not old[f] for f in mesh.faces)
    faces = list(mesh.faces)
    assert (orient._pack_faces(mesh, faces, new).a.tobytes()
            == orient._pack_lists([new[f] for f in faces]).a.tobytes())
    assert (orient._pack_faces(mesh, faces, old).a.tobytes()
            == orient._pack_lists([old[f] for f in faces]).a.tobytes())
    v.position = v.position + QVector3D(0.25, 0.0, 0.0)
    stale = orient._loop_rows(faces, old, orient._tri_memo(mesh))
    assert stale[0].tobytes() == orient._loop_rows(faces)[0].tobytes()
    # A subset, and a face the memo does not know.
    mesh, _faces = _solid(3, _rooms)
    tris = orient._face_triangles(mesh)
    some = list(tris)[1::2]
    got = orient._pack_faces(mesh, some, tris)
    want = orient._pack_lists([tris[f] for f in some])
    assert got.a.tobytes() == want.a.tobytes()
    assert got.face_idx.tolist() == want.face_idx.tolist()
    orient._TRI_MEMO.pop(mesh)
    assert orient._pack_faces(mesh, some, tris).e2.tobytes() == want.e2.tobytes()
    assert len(orient._pack_faces(mesh, [], tris).a) == 0


# ---- The random numbers --------------------------------------------------------

@pytest.mark.parametrize("seed", [12345, 0, 1, -7, 2 ** 70, 3.5, "plaza",
                                  None])
def test_the_draws_are_random_randoms(seed, monkeypatch):
    monkeypatch.setattr(orient, "_DRAW_MEMO", {})
    if seed is None:
        return                              # os entropy: nothing to repeat
    got = orient._uniform_draws(seed, 50000)
    rng = random.Random(seed)
    want = [rng.uniform(-orient._JITTER, orient._JITTER)
            for _ in range(len(got))]
    assert len(got) >= 50000
    assert got.tobytes() == np.array(want).tobytes()
    # Asked for more, the stream goes on from the same start.
    more = orient._uniform_draws(seed, 200000)
    assert more[:len(got)].tobytes() == got.tobytes()
    rng = random.Random(seed)
    assert more.tolist() == [rng.uniform(-orient._JITTER, orient._JITTER)
                             for _ in range(len(more))]


def test_the_draws_come_from_numpy_after_a_short_check(monkeypatch):
    """Python's generator hands its state over: only the first values are
    drawn one by one, to compare."""
    monkeypatch.setattr(orient, "_DRAW_MEMO", {})
    drawn = []

    class Counting(random.Random):
        def uniform(self, a, b):
            drawn.append(None)
            return super().uniform(a, b)
    monkeypatch.setattr(orient.random, "Random", Counting)
    got = orient._uniform_draws(4321, 300000)
    assert len(got) >= 300000 and len(drawn) == 2 * orient._DRAWS
    monkeypatch.undo()
    rng = random.Random(4321)
    assert got[:1000].tolist() == [
        rng.uniform(-orient._JITTER, orient._JITTER) for _ in range(1000)]


def test_the_draws_fall_back_to_python_one_by_one(monkeypatch):
    monkeypatch.setattr(orient, "_DRAW_MEMO", {})

    class Other:
        def __init__(self, *_a):
            raise RuntimeError("another NumPy")
    monkeypatch.setattr(np.random, "RandomState", Other)
    got = orient._uniform_draws(99, 500)
    rng = random.Random(99)
    assert got.tolist() == [rng.uniform(-orient._JITTER, orient._JITTER)
                            for _ in range(len(got))]


# ---- The rays ------------------------------------------------------------------

def _directions(rng, n):
    out = rng.normal(size=(n, 3))
    out[::7] *= 1e-5
    out[1::7] *= 250.0
    out[2::7] = np.round(out[2::7])                 # along axes, zero too
    out[3::7] /= np.linalg.norm(out[3::7], axis=1, keepdims=True) + 1e-300
    out[4::7, 0] = 0.9 * np.sign(out[4::7, 0] + 1e-9)  # at the 0.9 turn
    out[5::7] = out[3::7][:len(out[5::7])] * (1 + 9e-6)  # length ~ 1
    return out.astype(np.float32)


def test_the_rays_are_qts_bit_for_bit(door):
    rng = np.random.default_rng(1)
    dirs = _directions(rng, 6000)
    draws = rng.uniform(-orient._JITTER, orient._JITTER, size=(len(dirs), 12))
    draws[::11] = 0.0
    draws[5::11] = orient._JITTER
    name = orient._kernel_hypot()
    got = door.orient_ray_dirs(dirs, draws, name)
    want = []
    for d, row in zip(dirs.tolist(), draws.tolist()):
        _n, rays = orient._jittered_rays(QVector3D(*d), orient._Draws(row))
        want.extend(r.toTuple() for r in rays)
    assert got.shape == (len(dirs) * 7, 3)
    assert got.tobytes() == np.array(want, dtype=np.float64).tobytes()


# ---- The probes ----------------------------------------------------------------

class _Corner:
    __slots__ = ("position",)

    def __init__(self, xyz):
        self.position = QVector3D(*xyz)


def _loose_faces(rng, n):
    """Faces of every kind on their own: convex, notched, slivers, with no
    area, with one or two corners, far away, with a hole."""
    shapes = (
        [(0, 0), (1, 0), (0, 1)],
        [(0, 0), (2, 0), (2, 1), (0, 1)],
        [(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3)],
        [(0, 0), (4, 0), (4, 3), (3, 3), (3, 1), (1, 1), (1, 3), (0, 3)],
        [(0, 0), (1, 0), (2, 0)],
        [(0, 0), (1, 0), (0.5, 1e-6)],
        [(0, 0), (1, 0)],
        [(0, 0)],
        [(0, 0), (1, 0), (1, 1), (0.5, 0.2), (0, 1)],
        [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)],
    )
    faces = []
    for k in range(n):
        a, b = rng.normal(size=3), rng.normal(size=3)
        if k % 4 == 0:
            a, b = np.eye(3)[k % 3], np.eye(3)[(k + 1) % 3]
        if k % 9 == 0:
            a, b = np.eye(3)[(k // 9) % 3] * 1.0, rng.normal(size=3) * 1e-3
        origin = rng.normal(size=3) * rng.choice([0.0, 1.0, 30.0, 1000.0])
        size = float(rng.choice([1e-4, 0.01, 0.5, 1.0, 40.0]))
        shape = shapes[int(rng.integers(len(shapes)))]
        if rng.random() < 0.5:
            shape = shape[::-1]
        loop = [_Corner((origin + size * (x * a + y * b)).tolist())
                for x, y in shape]
        holes = None
        if len(shape) == 4 and k % 5 == 0:
            holes = [[_Corner((origin + size * (x * a + y * b)).tolist())
                      for x, y in ((0.4, 0.3), (0.6, 0.3), (0.6, 0.7),
                                   (0.4, 0.7))]]
        faces.append(Face(loop, holes))
    # Corners of very different sizes: their sum is not exact in doubles,
    # and Python's sum() makes up for what a plain one loses.
    wild = [1.6e7, -1.6e7, 3.0e7, 1.0, -1.0, 1e-3, 3e-5, -7e-6, 2.5e-7]
    for _ in range(n // 10):
        k = int(rng.integers(3, 9))
        faces.append(Face([_Corner(rng.choice(wild, size=3).tolist())
                           for _ in range(k)]))
    return faces


def test_the_probes_are_pythons_bit_for_bit(door):
    rng = np.random.default_rng(2)
    faces = _loose_faces(rng, 5000)
    name = orient._kernel_hypot()
    want = orient._probe_rows_py(faces, {}, {})
    got = orient._probe_rows(faces, {}, {}, name)
    assert _row(PROBES) == [1, 0, 0]
    for g, w in zip(got, want):
        assert g.dtype == w.dtype and g.shape == w.shape
        assert g.tobytes() == w.tobytes()
    # Every kind of answer was among them.
    _n, _p, kind = door.orient_probes(*orient._loop_rows(faces), name)
    assert set(kind.tolist()) == {1, 2}
    assert 0.1 < float((kind == 2).mean()) < 0.9
    assert bool(want[0].all())


def test_the_probe_rows_of_a_pass_are_kept_and_grow(door):
    rng = np.random.default_rng(3)
    faces = _loose_faces(rng, 60)[:60]
    name = orient._kernel_hypot()
    want = orient._probe_rows_py(faces, {}, {})
    rows = orient._ProbeRows()
    first = rows.take(faces[10:30], {}, {}, name)
    order = faces[25:50] + faces[:12]
    second = rows.take(order, {}, {}, name)
    third = rows.take(faces, {}, {}, name)
    assert _row(PROBES)[0] == 3             # only the new faces are asked
    pick = [faces.index(f) for f in order]
    for g, w in zip(first, want):
        assert g.tobytes() == w[10:30].tobytes()
    for g, w in zip(second, want):
        assert g.tobytes() == w[pick].tobytes()
    for g, w in zip(third, want):
        assert g.tobytes() == w.tobytes()


def test_the_probes_kernel_abstains_on_what_is_not_a_number(door):
    name = orient._kernel_hypot()
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=np.float32)
    sizes = np.array([3], dtype=np.int64)
    assert door.orient_probes(pos, sizes, name) is not None
    for bad in (math.nan, math.inf, -math.inf):
        p = pos.copy()
        p[1, 2] = bad
        assert door.orient_probes(p, sizes, name) is None
    # Corners so far apart that the normal overflows float32.
    assert door.orient_probes(pos * np.float32(3e30), sizes, name) is None
    with pytest.raises(ValueError):
        door.orient_probes(pos, np.array([2], dtype=np.int64), name)
    with pytest.raises(ValueError):
        door.orient_probes(pos, sizes, "no such hypot")


# ---- The states ----------------------------------------------------------------

def _spy(monkeypatch, log):
    """Every ``_side_states`` of a pass also asks the twin, off its own
    memo, and the two answers are compared on the spot."""
    real = orient._side_states

    def both(faces, seed, comp_of, sub, masks, fidx, boundary, probes,
             all_tris, rows=None):
        before = _row(STATES)
        got = real(faces, seed, comp_of, sub, masks, fidx, boundary, probes,
                   all_tris, rows)
        ran = _row(STATES)[0] > before[0]
        want = list(orient._side_states_py(
            faces, seed, comp_of, sub, masks, fidx, boundary, {}, all_tris))
        got = list(got)
        assert got == want
        log.append((len(faces), ran, tuple(got)))
        return got
    monkeypatch.setattr(orient, "_side_states", both)


def test_every_face_reads_the_same_in_thousands_of_solids(door, monkeypatch):
    log: list = []
    _spy(monkeypatch, log)
    seen = set()
    for seed in range(1300):
        mesh, _faces = _solid(seed)
        if not mesh.faces:
            continue
        orient.orient_outward(mesh, seed=12345 if seed % 3 else seed)
        if seed % 4 == 0:
            orient.orient_outward(mesh, only=mesh.faces[:2])
    for _n, _ran, states in log:
        seen.update(states)
    asked = sum(n for n, _r, _s in log)
    # (Seven rays never tie, and a face always has a normal: no None.)
    assert seen == {"outward", "inward", "interior"}
    assert asked > 20000
    assert all(ran for n, ran, _s in log if n)
    plans, abstained, errors = _row(STATES)
    assert plans == sum(1 for n, _r, _s in log if n) and plans > 2000
    assert abstained == 0 and errors == 0
    assert _row(PROBES)[1:] == [0, 0]


@pytest.mark.parametrize("how", [0, 1, 2, 3])
@pytest.mark.parametrize("reading", ["as it comes", "arrays"])
def test_a_pass_leaves_the_same_mesh_with_and_without_the_kernels(
        door, monkeypatch, how, reading):
    if reading == "arrays":
        # Small solids read the way big ones are: NumPy counts the skins
        # and labels the components.
        monkeypatch.setattr(orient, "_SHELLS_NUMPY", 0)
        monkeypatch.setattr(orient, "_FLOOD_BIG", 0)
    differ = 0
    turned = marked = 0
    for seed in range(520):
        a = _run(monkeypatch, True, seed, how)
        b = _run(monkeypatch, False, seed, how)
        if a != b:
            differ += 1
        if a:
            turned += len(a[0][0])
            marked += sum(a[0][1])
    assert differ == 0
    assert turned > 300 and marked > 50
    assert _row(STATES)[0] > 500 and _row(STATES)[2] == 0


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.__name__.strip("_"))
def test_each_kind_of_solid_with_and_without_the_kernels(door, monkeypatch,
                                                         kind):
    for seed in range(60):
        for how in (0, 1):
            assert (_run(monkeypatch, True, seed, how, kind)
                    == _run(monkeypatch, False, seed, how, kind)), (seed, how)
    assert _row(STATES)[0] > 0


def test_asked_in_turn_and_side_by_side_the_same_rays_are_cast(
        door, monkeypatch):
    """The kernel's two ways through a row of faces, on the rows of real
    passes — the faces in turn, and side by side from guessed starts —
    against the twin, ray by ray: the states alone hardly tell which
    random numbers went into which ray."""
    rows = []
    kernel_args = []
    real_call = topo_native.call
    real_states = orient._side_states
    real_rays = orient._jittered_rays

    def call(family, name, *args):
        if name == "orient_side_states":
            kernel_args.append(args)
        return real_call(family, name, *args)

    def states(faces, seed, comp_of, sub, masks, fidx, boundary, probes,
               all_tris, rows_memo=None):
        del kernel_args[:]
        out = real_states(faces, seed, comp_of, sub, masks, fidx, boundary,
                          probes, all_tris, rows_memo)
        if kernel_args:
            cast = []

            def rays(direction, rng):
                n, rs = real_rays(direction, rng)
                cast.extend(r.toTuple() for r in rs)
                return n, rs
            with monkeypatch.context() as mp:
                mp.setattr(orient, "_jittered_rays", rays)
                want = list(orient._side_states_py(
                    faces, seed, comp_of, sub, masks, fidx, boundary, {},
                    all_tris))
            rows.append((kernel_args[-1],
                         [orient._STATES.index(w) for w in want],
                         np.array(cast, dtype=np.float64).reshape(-1, 3)))
        return out
    monkeypatch.setattr(topo_native, "call", call)
    monkeypatch.setattr(orient, "_side_states", states)
    for seed in range(600):
        mesh, _faces = _solid(seed)
        if mesh.faces:
            orient.orient_outward(mesh)
    monkeypatch.setattr(topo_native, "call", real_call)
    monkeypatch.setattr(orient, "_side_states", real_states)
    twice = mixed = 0
    for args, want, cast in rows:
        assert door.orient_side_states(*args).tolist() == want
        for how in (1, 2):
            got = door.orient_side_rays(*args, how)
            assert got is not None          # side by side settles
            assert got[0].tolist() == want
            assert got[1].shape == cast.shape
            assert got[1].tobytes() == cast.tobytes()
        asked_twice = [w in (2, 3) for w in want]
        twice += any(asked_twice)
        # A face asked twice with faces after it: their rays start later.
        mixed += any(asked_twice[:-1]) and not all(asked_twice)
        assert len(cast) == 7 * (len(want) + sum(asked_twice))
    assert len(rows) > 800 and twice > 200 and mixed > 100


def test_a_big_component_goes_through_the_ray_index(door, monkeypatch):
    """Above the NumPy side's index threshold and the Rust leaves."""
    log: list = []
    _spy(monkeypatch, log)
    b = _Builder(random.Random(5), tilt=True, turn=0.3)
    rng = random.Random(5)
    n = 36
    h = [[rng.uniform(1, 2) for _ in range(n + 1)] for _ in range(n + 1)]
    for i in range(n):
        for j in range(n):
            a, bb = (i, j, h[i][j]), (i + 1, j, h[i + 1][j])
            c, d = (i + 1, j + 1, h[i + 1][j + 1]), (i, j + 1, h[i][j + 1])
            b.face([a, bb, c])
            b.face([a, c, d])
    for i in range(n):
        for y in (0, n):
            b.face([(i, y, 0), (i + 1, y, 0), (i + 1, y, h[i + 1][y]),
                    (i, y, h[i][y])])
            b.face([(y, i, 0), (y, i + 1, 0), (y, i + 1, h[y][i + 1]),
                    (y, i, h[y][i])])
    b.face(_rim(n))
    mesh = Mesh()
    b.into(mesh)
    assert len(mesh.faces) > orient._BVH_MIN_TRIS
    flipped = orient.orient_outward(mesh)
    assert flipped and max(n for n, _r, _s in log) == len(mesh.faces)
    assert orient.orient_outward(mesh) == []
    assert orient.signed_volume(mesh) > 0


def test_a_skin_is_still_asked_a_handful_of_faces(door, monkeypatch):
    log: list = []
    _spy(monkeypatch, log)
    b = _Builder(random.Random(7), tilt=True, turn=1.0)
    _sphere(b, random.Random(7))
    mesh = Mesh()
    b.into(mesh)
    assert len(mesh.faces) > 20
    orient.orient_outward(mesh)
    assert [n for n, _r, _s in log] == [orient._SHELL_SAMPLES]


def test_a_skin_whose_sample_disagrees_is_asked_face_by_face(monkeypatch):
    """A few faces speak for a skin only while they all say the same."""
    b = _Builder(random.Random(9), tilt=False, turn=0.0)
    _sphere(b, random.Random(9))
    mesh = Mesh()
    b.into(mesh)
    real = orient._side_states
    asked = []

    def states(faces, *a, **k):
        asked.append(len(faces))
        out = list(real(faces, *a, **k))
        if len(asked) == 1:
            assert set(out) == {"outward"}
            out[-1] = "inward"              # one of the sample is misread
        return out
    monkeypatch.setattr(orient, "_side_states", states)
    assert orient.orient_outward(mesh) == []
    assert asked[0] == orient._SHELL_SAMPLES
    assert asked[1:] and set(asked[1:]) == {len(mesh.faces)}


def _one_box():
    mesh = Mesh()
    b = _Builder(random.Random(1), tilt=False, turn=0.0)
    b.box(0, 0, 0, 1, 2, 3)
    b.loops[2] = (b.loops[2][0][::-1], [])
    b.into(mesh)
    return mesh


def _states_args(mesh, monkeypatch):
    """The arguments of the kernel in a real pass, caught at the door."""
    caught = []
    real = topo_native.call

    def call(family, name, *args):
        if name == "orient_side_states":
            caught.append(args)
        return real(family, name, *args)
    monkeypatch.setattr(topo_native, "call", call)
    orient.orient_outward(mesh)
    monkeypatch.setattr(topo_native, "call", real)
    return caught[-1]


def test_the_states_kernel_abstains_and_the_twin_answers(door, monkeypatch):
    mesh = _one_box()
    args = list(_states_args(mesh, monkeypatch))
    sets, masks, slot, skip, valid, normal, point, draws, name = args
    good = door.orient_side_states(*args)
    assert good is not None and set(good.tolist()) <= {1, 2}
    # Too few random numbers, or one that is not a number.
    assert door.orient_side_states(sets, masks, slot, skip, valid, normal,
                                   point, draws[:11], name) is None
    bad = draws.copy()
    bad[3] = math.nan
    assert door.orient_side_states(sets, masks, slot, skip, valid, normal,
                                   point, bad, name) is None
    for arr, at in ((normal, 4), (point, 5)):
        for value in (math.nan, math.inf):
            broken = arr.copy()
            broken.flat[at] = value
            a = list(args)
            a[5 if arr is normal else 6] = broken
            assert door.orient_side_states(*a) is None
    # A face whose normal is too short is undecided, and draws nothing.
    off = valid.copy()
    off[0] = False
    part = door.orient_side_states(sets, masks, slot, skip, off, normal,
                                   point, draws, name)
    assert part[0] == 0
    # Rows that do not match are an error, not an abstention.
    with pytest.raises(ValueError):
        door.orient_side_states(sets, masks, slot[:-1], skip, valid, normal,
                                point, draws, name)
    with pytest.raises(ValueError):
        door.orient_side_states(sets, [m[:-1] for m in masks], slot, skip,
                                valid, normal, point, draws, name)
    with pytest.raises(ValueError):
        door.orient_side_states(sets, masks, slot + 5, skip, valid, normal,
                                point, draws, name)

    # An abstention in a pass: the twin's answer, the same mesh.
    want = _picture(_one_box(), [])
    for name_off in ("orient_side_states", "orient_probes"):
        mesh2 = _one_box()
        real = topo_native.call
        monkeypatch.setattr(
            topo_native, "call",
            lambda family, name, *a, _off=name_off:
                None if name == _off else real(family, name, *a))
        flipped = orient.orient_outward(mesh2)
        monkeypatch.setattr(topo_native, "call", real)
        assert len(flipped) == 1
        assert _picture(mesh2, [])[1:] == _picture(mesh, [])[1:]
    assert want[1] == [False] * 6


def test_the_door_turns_the_family_off(door, monkeypatch):
    monkeypatch.setenv("INGETRAZO_TOPO", "-orient")
    assert orient._kernel_hypot() is None
    mesh = _one_box()
    assert len(orient.orient_outward(mesh)) == 1
    assert topo_native.stats == {}
    monkeypatch.delenv("INGETRAZO_TOPO")
    mesh = _one_box()
    assert len(orient.orient_outward(mesh)) == 1
    assert _row(STATES)[0] > 0 and _row(PROBES)[0] > 0


def test_without_the_engine_the_pass_is_pythons(monkeypatch):
    monkeypatch.setattr(_native, "native", None, raising=False)
    assert orient._kernel_hypot() is None
    mesh = _one_box()
    assert len(orient.orient_outward(mesh)) == 1


@pytest.mark.parametrize("wrong", ["rays", "probes", "hypot"])
def test_kernels_that_do_not_match_this_qt_stay_off(door, monkeypatch, wrong):
    """The check against Qt itself: a module whose arithmetic is another's
    is never asked."""
    import types
    fake = types.SimpleNamespace(**{k: getattr(door, k) for k in dir(door)
                                    if not k.startswith("__")})
    if wrong == "rays":
        def rays(d, draws, name):
            out = door.orient_ray_dirs(d, draws, name)
            out[5, 1] = np.nextafter(out[5, 1], 2.0)
            return out
        fake.orient_ray_dirs = rays
    elif wrong == "probes":
        def probes(pos, sizes, name):
            n, p, k = door.orient_probes(pos, sizes, name)
            n[3, 0] = np.nextafter(n[3, 0], np.float32(1e9))
            return n, p, k
        fake.orient_probes = probes
    else:
        monkeypatch.setattr(_native, "qt_hypot", lambda: None)
    monkeypatch.setattr(_native, "native", fake, raising=False)
    monkeypatch.setattr(topo_native, "_probed", None)
    assert topo_native.failure() is None
    assert orient._kernel_hypot() is None
    mesh = _one_box()
    assert len(orient.orient_outward(mesh)) == 1
    assert _row(STATES) == [0, 0, 0]
