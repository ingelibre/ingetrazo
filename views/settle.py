# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Objects of the model let go under their own weight (0.6.6): what the AI
bridge's ``simulate_physics`` answers «would it stand?» with.

Each object is ONE rigid body: a box when that is what it comes to, or the
skin stretched over it (a convex hull), one for each of its loose parts, so a
table made of a top and four legs has room under it. A part with hollows of
its own (an L drawn in one piece) counts as solid, and the answer says which
objects that is true of. For staging and a quick look, never a structural
calculation: nothing here bends, cracks or holds by a screw.

:func:`settle` only reads the document; :class:`PlaceGroupsCommand` is how
the bridge leaves the objects where they came to rest.
"""
from __future__ import annotations

import math
import time

import numpy as np

from core.history import Command

#: More objects than this are not let go; the rest stay fixed.
MAX_OBJECTS = 300
MAX_SECONDS = 30.0
#: Loose parts of one object, as the engine takes them.
MAX_PARTS = 256
#: Nobody can work while it runs: how long that may be, in real seconds.
MAX_WALL = 20.0
#: What still counts as standing: metres and degrees.
STAND_MOVED, STAND_TURNED = 0.02, 2.0
#: Less than this is the engine's own settling: such an object is not touched.
STILL_MOVED, STILL_TURNED = 0.005, 0.1
#: This far under everything there is, it is falling for ever.
LOST_BELOW = 20.0
#: A sheet with no thickness gets this much (metres), or it has no weight.
SHEET = 0.002
DT = 1.0 / 60.0
#: At rest is to have moved and turned no more than this (metres, degrees)
#: in the last LOOK steps. Not the engine's own sleep: that takes what
#: topples slowly for still, and would call a slab about to fall standing.
LOOK, REST_MOVED, REST_TURNED = 30, 0.0005, 0.03

NO_ENGINE = ("physics needs IngeTrazo's Rust engine, which is off or not in "
             "this installation. Turn it on in Preferences > General > Rust "
             "engine and start IngeTrazo again (without --python-engine or "
             "INGETRAZO_RUST=0)")


class PlaceGroupsCommand(Command):
    """Move and turn whole groups and components, each by its own rigid
    4×4 matrix of the world, as one step: what Move and Rotate do to a
    group (``MoveGroupCommand``, ``RotateGroupCommand``), with an undo that
    puts back the very placements there were."""

    keeps_paint = True

    def __init__(self, moves) -> None:
        #: ``[(group, matrix)]``, numpy in double precision.
        self.moves = [(g, np.array(m, dtype=np.float64)) for g, m in moves]
        self._before: list = []
        self._after: list | None = None

    @staticmethod
    def _state(group):
        if group.xform is not None:
            return group.xform, None, None
        return None, group.mesh.capture_state(), group.axes

    @staticmethod
    def _restore(group, state) -> None:
        xform, mesh, axes = state
        if mesh is None:
            group.xform = xform
        else:
            group.mesh.restore_state(mesh)
            group.axes = axes

    def do(self, scene) -> None:
        if self._after is not None:                              # redo
            for (group, _m), state in zip(self.moves, self._after):
                self._restore(group, state)
            scene.version += 1
            return
        self._before = [self._state(g) for g, _m in self.moves]
        done = 0
        try:
            for group, m in self.moves:
                done += 1
                self._move(group, m)
        except Exception:
            # History puts back the open mesh only, not these.
            for (group, _m), state in zip(self.moves[:done], self._before):
                self._restore(group, state)
            raise
        self._after = [self._state(g) for g, _m in self.moves]
        scene.version += 1

    @staticmethod
    def _move(group, m) -> None:
        from PySide6.QtGui import QMatrix4x4, QVector3D
        from core.group import _remap_uvws, carry_axes
        if group.xform is not None:
            old = np.array(group.xform.data(), dtype=np.float64)
            new = m @ old.reshape(4, 4).T
            group.xform = QMatrix4x4(*(float(v) for v in new.ravel()))
            return
        vertices = list(group.mesh.vertices)
        at = np.array([v.position.toTuple() for v in vertices],
                      dtype=np.float64).reshape(-1, 3)
        by = at @ m[:3, :3].T + m[:3, 3] - at
        for v, d in zip(vertices, by.tolist()):
            group.mesh.move_vertex(v, QVector3D(*d))
        q = QMatrix4x4(*(float(v) for v in m.ravel()))
        _remap_uvws(group.mesh, q)              # the texture goes with it
        carry_axes(group, q)                    # and its axes

    def undo(self, scene) -> None:
        for (group, _m), state in zip(self.moves, self._before):
            self._restore(group, state)
        scene.version += 1


def refuse(scene, group) -> str | None:
    """Why ``group`` cannot be let go, or None."""
    from core.insert import is_scale_figure
    if getattr(group, "billboard", False) or is_scale_figure(group):
        return "is a flat figure (the scale), not a body"
    if not scene.entity_visible(group):
        return "is hidden"
    if scene.entity_locked(group) or scene._layer_state(group)[1]:
        return "is locked: it stays fixed, and the others rest on it"
    return None


def _triangles(viewport, group) -> list:
    """The visible triangles of a group and of all in it, one world array
    (T, 3, 3) a piece, from what the view keeps to draw them."""
    scene, out = viewport.scene, []
    for piece in viewport._expand_placements(group):
        if getattr(piece, "billboard", False) or (
                piece is not group and not scene.entity_visible(piece)):
            continue
        chunk = viewport._group_chunk_raw(piece)
        if chunk.get("v0") is None or not len(chunk["v0"]):
            continue
        v0 = np.asarray(chunk["v0"], dtype=np.float64)
        out.append(np.stack([v0, v0 + chunk["e1"], v0 + chunk["e2"]], axis=1))
    return out


def _skin(points):
    """The points the hull of ``points`` needs, about their middle, with
    some thickness if they are all in one plane: ``(points, middle,
    flat)``, or None when they are a line or a dot."""
    p = np.unique(points, axis=0)
    p = p[np.isfinite(p).all(axis=1)]
    if len(p) < 3:
        return None
    middle = (p.min(axis=0) + p.max(axis=0)) / 2.0
    p = p - middle
    if len(p) > 2000:
        # The farthest one each way: the hull to a few parts in a thousand.
        n = 1500
        z = 1.0 - (2.0 * np.arange(n) + 1.0) / n
        a = np.arange(n) * (math.pi * (3.0 - math.sqrt(5.0)))
        r = np.sqrt(1.0 - z * z)
        ways = np.stack([r * np.cos(a), r * np.sin(a), z])
        best = np.full(n, -np.inf)
        who = np.zeros(n, dtype=np.int64)
        for at in range(0, len(p), 20_000):
            d = p[at:at + 20_000] @ ways
            i = d.argmax(axis=0)
            far = d[i, np.arange(n)]
            who = np.where(far > best, at + i, who)
            best = np.maximum(far, best)
        p = p[np.unique(who)]
    _u, _s, axes = np.linalg.svd(p - p.mean(axis=0), full_matrices=False)
    reach = np.ptp(p @ axes.T, axis=0)
    if reach[1] < 1e-4:
        return None
    flat = bool(reach[2] < SHEET / 2.0)
    if flat:
        p = np.concatenate([p - axes[2] * SHEET / 2, p + axes[2] * SHEET / 2])
    return p, middle, flat


def _islands(tris) -> list:
    """The triangles (T, 3, 3) of one piece, sorted into what hangs together
    by its corners. Two of them are one when only the view's single
    precision tells them apart."""
    p = tris.reshape(-1, 3)
    slack = 1e-6 + 4e-7 * float(np.abs(p).max())
    rank = np.empty(p.shape, dtype=np.int64)
    for k in range(3):
        order = np.argsort(p[:, k], kind="stable")
        rank[order, k] = np.concatenate(
            [[0], np.cumsum(np.diff(p[order, k]) > slack)])
    _p, at = np.unique(rank, axis=0, return_inverse=True)
    at = at.reshape(-1, 3)
    label = np.arange(int(at.max()) + 1)
    while True:
        low = label[at].min(axis=1)
        new = label.copy()
        for k in range(3):
            np.minimum.at(new, at[:, k], low)
        new = new[new]
        if (new == label).all():
            break
        label = new
    mine = label[at[:, 0]]
    order = np.argsort(mine, kind="stable")
    cuts = np.flatnonzero(np.diff(mine[order])) + 1
    return [tris[i] for i in np.split(order, cuts)]


def _volume(tris) -> float:
    return abs(float(np.einsum("ij,ij->i", tris[:, 0], np.cross(
        tris[:, 1], tris[:, 2])).sum())) / 6.0


def _parts(tris, middle):
    """``(points of each part, volume)`` about ``middle`` of an object of
    several loose parts, or None: it is one, or too many, or nothing but
    loose faces, which are better taken as the walls of one solid."""
    out, solid, bodies = [], 0.0, 0
    for piece in tris:
        for island in _islands(piece):
            island = island - middle
            skin = _skin(island.reshape(-1, 3))
            if skin is None:
                continue
            points, centre, flat = skin
            out.append(points + centre)
            if len(out) > MAX_PARTS:
                return None
            if not flat:
                solid += _volume(island - centre)
                bodies += 1
    return (out, solid) if bodies and len(out) > 1 else None


def _as_box(points, tris, middle):
    """``(sizes, frame)`` when the skin of ``points`` is a box, however
    turned and however many corners its faces have: most things are one —
    a brick, a board, a wall — and a box is exact and stacks better."""
    slack = 1e-4 + 4e-7 * float(np.abs(middle).max())  # the model's own rounding
    e1, e2 = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    n = np.cross(e1, e2)
    area = np.linalg.norm(n, axis=1)
    for i in np.argsort(-area, kind="stable")[:6].tolist():
        if area[i] < 1e-12:
            break
        up = n[i] / area[i]
        for side in (e1[i], e2[i], e2[i] - e1[i]):
            along = side / np.linalg.norm(side)
            frame = np.stack([along, np.cross(up, along), up], axis=1)
            q = points @ frame
            lo, hi = q.min(axis=0), q.max(axis=0)
            if (np.abs(lo + hi) > 2 * slack).any():
                continue
            corners = np.array([[x, y, z] for x in (lo[0], hi[0])
                                for y in (lo[1], hi[1])
                                for z in (lo[2], hi[2])])
            gap = np.abs(corners[:, None] - q[None]).max(axis=2).min(axis=1)
            if (gap <= slack).all():
                return hi - lo, frame
    return None


def _turned(r) -> float:
    """Degrees of a rotation matrix, exact near zero."""
    half = min(1.0, float(np.linalg.norm(r - np.eye(3))) / math.sqrt(8.0))
    return math.degrees(2.0 * math.asin(half))


def _names(groups) -> str:
    said = [repr(g.name) for g in groups[:8]]
    return ", ".join(said) + (f" and {len(groups) - 8} more"
                              if len(groups) > 8 else "")


class _Thing:
    """One object let go."""

    def __init__(self, group, body, start) -> None:
        self.group, self.body = group, body
        self.middle = start[:3, 3].copy()
        self._back = np.linalg.inv(start)
        self.fell = self.rest = False
        self._seen = start

    def look(self) -> bool:
        """Whether it has rested since the last look; kept awake."""
        if not self.body.alive:
            self.rest = False
            return True                          # nothing to wait for
        now, was = self.body.matrix, self._seen
        self.rest = bool(
            np.linalg.norm(now[:3, 3] - was[:3, 3]) <= REST_MOVED
            and _turned(now[:3, :3] @ was[:3, :3].T) <= REST_TURNED
            # Nor rocking, and by chance where it was half a second ago.
            and np.linalg.norm(self.body.velocity) < 0.02
            and np.linalg.norm(self.body.spin) < 0.02)
        self._seen = now
        self.body.wake()
        return self.rest

    def turn(self):
        """How it has turned since the start, 3×3."""
        r = self.body.matrix[:3, :3] @ self._back[:3, :3]
        u, _s, vt = np.linalg.svd(r)                  # single precision's dust
        return u @ vt

    def move(self):
        """What has taken it from where it was, as a matrix of the world."""
        out = np.eye(4)
        r = self.turn()
        if _turned(r) >= STILL_TURNED:
            out[:3, :3] = r
        out[:3, 3] = self.body.matrix[:3, 3] - out[:3, :3] @ self.middle
        return out

    def moved(self) -> float:
        return float(np.linalg.norm(self.body.matrix[:3, 3] - self.middle))

    def turned(self) -> float:
        return _turned(self.turn())


def _pushed(thing) -> bool:
    """After one step from rest: whether it went where no weight takes it —
    up, or aside without coming down —, so something it was inside of
    pushed it."""
    dx, dy, dz = thing.body.matrix[:3, 3] - thing.middle
    aside, drop = math.hypot(dx, dy), max(-dz, 0.0)
    return dz > 0.0003 or (aside > 0.0005 and aside > 2.5 * drop + 0.00035)


def settle(viewport, groups, *, seconds: float = 5.0, ground=0.0,
           density: float = 1000.0):
    """Let ``groups`` (top-level objects) go for ``seconds``: ``(report,
    moves)``, the answer for the agent and ``[(group, matrix)]`` of those
    that ended somewhere else, for :class:`PlaceGroupsCommand`. The document
    is only read."""
    from core import physics
    from views.game_objects import model_triangles
    if not physics.available():
        raise RuntimeError(NO_ENGINE)
    began = time.perf_counter()
    seconds, density = float(seconds), float(density)
    if not (math.isfinite(seconds) and seconds > 0):
        raise ValueError("seconds must be more than 0 (30 at most)")
    if not (math.isfinite(density) and density > 0):
        raise ValueError("density must be more than 0 (kg/m3)")
    if ground is not None and not math.isfinite(float(ground)):
        raise ValueError("ground is a height in metres, or null for none")
    notes: list = []
    if seconds > MAX_SECONDS:
        seconds = MAX_SECONDS
        notes.append(f"seconds was cut to {MAX_SECONDS:g}")

    scene = viewport.scene
    viewport._placements()                    # the nested pieces, up to date
    ready, left = [], {}
    for g in groups:
        why = refuse(scene, g)
        skin = None
        if why is None and len(ready) >= MAX_OBJECTS:
            why = (f"over the {MAX_OBJECTS} objects let go at once: fixed "
                   "this time")
        if why is None:
            tris = _triangles(viewport, g)
            if tris:
                skin = _skin(np.concatenate(tris).reshape(-1, 3))
            if skin is None:
                why = "has no faces that could have weight"
        if why is not None:
            left.setdefault(why, []).append(g)
        else:
            ready.append((g, tris, skin))
        if time.perf_counter() - began > MAX_WALL:
            raise RuntimeError("the objects are too heavy to simulate: "
                               f"reading them took over {MAX_WALL:g} s")
    for why, which in left.items():
        notes.append(f"left out, {why}: {_names(which)}")
    if not ready:
        raise ValueError("nothing to let go: " + "; ".join(notes))

    fixed = model_triangles(viewport, [g for g, _t, _s in ready])
    world = physics.Physics(fixed)
    middles = np.array([skin[1] for _g, _t, skin in ready])
    lowest = [float(middles[:, 2].min())]
    if len(fixed):
        lowest.append(float(np.nanmin(fixed[:, :, 2])))
    if ground is not None:
        lo, hi = middles[:, :2].min(axis=0), middles[:, :2].max(axis=0)
        lowest.append(float(ground))
        world.ground_plane(float(ground), 500.0 + float((hi - lo).max()),
                           centre=tuple((lo + hi) / 2.0))
    bottom = min(lowest) - LOST_BELOW

    things, hollow, sheets = [], [], []
    for g, tris, (points, middle, flat) in ready:
        start = np.eye(4)
        start[:3, 3] = middle
        box = _as_box(points, np.concatenate(tris) - middle, middle)
        parts = None if flat else _parts(tris, middle)
        if box is not None and parts is not None:
            # A table with its legs at the corners is wrapped by a box too.
            if parts[1] < 0.95 * float(np.prod(box[0])):
                box = None
            else:
                parts = None
        try:
            if box is not None:
                start[:3, :3] = box[1]
                body = world.add_box(box[0], matrix=start, density=density)
            elif parts is not None:
                body = world.add_compound(parts[0], tuple(middle),
                                          density=density)
            else:
                body = world.add_hull(points, tuple(middle), density=density)
        except ValueError:
            left.setdefault("", []).append(g)
            notes.append(f"left out, its shape makes no body: {g.name!r}")
            continue
        things.append(_Thing(g, body, start))
        if flat:
            sheets.append(g)
            continue
        solid = (parts[1] if parts is not None
                 else sum(_volume(t - middle) for t in tris))
        if solid < 0.95 * body.mass / density:
            hollow.append(g)
    if not things:
        raise ValueError("nothing to let go: " + "; ".join(notes))

    # Whole looks: less than half a second would not tell still from slow.
    total = LOOK * max(1, round(seconds / DT / LOOK))
    taken, cut = 0, False
    inside: list = []
    while taken < total:
        ran = world.step(DT)
        if ran and not taken:
            inside = [t for t in things if _pushed(t)]
        taken += ran
        if time.perf_counter() - began > MAX_WALL:
            cut = taken < total
            break
        if not ran or taken % LOOK:
            continue
        for t in things:
            if t.body.alive and t.body.position[2] < bottom:
                t.fell = True
                t.body.remove()
        if all([t.look() for t in things]):
            break

    objects, moves = [], []
    for t in things:
        moved, turned = t.moved(), t.turned()
        objects.append({
            "id": t.group.uid, "name": t.group.name,
            "moved": round(moved, 4), "turned": round(turned, 2),
            "standing": bool(t.rest and moved <= STAND_MOVED
                             and turned <= STAND_TURNED),
            "at_rest": t.rest,
            "position": [round(v, 4) for v in t.body.position]})
        if t.body.alive and (moved > STILL_MOVED or turned > STILL_TURNED):
            moves.append((t.group, t.move()))
    fell = [t.group for t in things if t.fell]
    lost = [t.group for t in things if not t.body.alive and not t.fell]
    still = [t.group for t, o in zip(things, objects)
             if t.body.alive and not o["at_rest"]]
    if inside:
        notes.append("overlapped something at the start and were pushed out "
                     "of it, which is not falling: "
                     + _names([t.group for t in inside]))
    if hollow:
        notes.append("taken as the convex wrapping of each part, hollows "
                     "and overhangs filled in, so only roughly: " + _names(hollow))
    if sheets:
        notes.append(f"flat, given {SHEET * 1000:g} mm of thickness: "
                     + _names(sheets))
    if fell:
        notes.append("fell out of the model, nothing under them (apply "
                     "leaves them where they were): " + _names(fell))
    if lost:
        notes.append("lost by the engine: " + _names(lost))
    if still and not cut:
        notes.append("still moving at the end, more seconds may tell: "
                     + _names(still))
    if cut:
        notes.append(f"cut short after {MAX_WALL:g} s of work: the answer is "
                     "for the seconds simulated")
    return {
        "at_rest": all(o["at_rest"] for o in objects),
        "stable": all(o["standing"] for o in objects),
        "seconds": round(taken * DT, 2),
        "objects": objects, "notes": notes,
    }, moves
