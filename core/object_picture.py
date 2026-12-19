# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A line drawing of ONE object of the model: the pictures of a BIM table
on a sheet (a door's plan and front view in a door schedule).

The object is put alone in a scene of its own and drawn by the engines the
sheets use — :func:`core.hlr.hlr_drawing` for the lines,
:func:`core.vista_caras.view_faces` for the colours —, so the model around
it, its section planes, its scenes and its layers' visibility never show in
the picture, the 3D view is never touched and no OpenGL is needed. What
comes out is plain geometry in metres (:class:`Picture`): a PDF stays sharp
at any size.

Only what is modelled is drawn: a door's swing arc shows when the component
has one, it is never made up.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: The views a picture can show.
VIEWS = ("plan", "front", "axo")

#: Over this many faces a picture has its lines only: colouring a detailed
#: sofa (8 000 faces) takes several seconds.
MAX_FILL_FACES = 5000
#: Over this many, no picture at all (a tree of 100 000 leaves).
MAX_FACES = 40000


@dataclass(frozen=True, eq=False)
class Source:
    """Where an object's geometry is: a tagged ``group`` with the matrix
    its ancestors compose (``base``) and the paint it inherits, or — for
    tagged faces — the world-space ``faces`` themselves."""

    group: object = None
    base: object = None
    paint: dict | None = None
    faces: tuple = ()


@dataclass(eq=False)
class Picture:
    """A drawing in metres, its origin at the top left and y down.

    ``lines`` is (N, 4): x0, y0, x1, y1; ``profile`` (N,) tells the outline
    from the plain edges; ``fills`` are ``(rings, rgb, opacity)`` from the
    farthest to the nearest."""

    w: float
    h: float
    lines: np.ndarray
    profile: np.ndarray
    fills: list = field(default_factory=list)


# ---- the object alone ---------------------------------------------------------
def _pruned(group):
    """``group`` without the parts hidden inside it (Edit ▸ Hide): itself
    when there are none."""
    kids = list(getattr(group, "children", None) or ())
    shown = [_pruned(c) for c in kids if not getattr(c, "hidden", False)]
    if len(shown) == len(kids) and all(a is b for a, b in zip(shown, kids)):
        return group
    return _copy(group, group.xform, group.material, shown)


def _copy(group, xform, material, children):
    from core.group import Group
    g = Group(group.mesh, group.name)
    g.xform = xform
    g.material = material
    g.children = children
    g.billboard = bool(getattr(group, "billboard", False))
    return g


def stand_in(src: Source):
    """A group that draws as the object does where it stands. It shares the
    object's meshes (nothing is copied) but not its Hide, its layer or its
    place in the tree."""
    from core.group import Group
    if src.group is None:
        from PySide6.QtGui import QVector3D
        g = Group()
        for f in src.faces:
            nf = g.mesh.add_face(
                [QVector3D(v) for v in f.vertices],
                [[QVector3D(v) for v in h] for h in f.holes] or None)
            if nf is not None:
                nf.attrs.update(f.attrs)
        g.material = src.paint
        return g
    g = _pruned(src.group)
    xf = getattr(g, "xform", None)
    if src.base is not None:
        xf = src.base if xf is None else src.base * xf
    return _copy(g, xf, g.material or src.paint, list(g.children or ()))


def _face_count(group) -> int:
    return len(group.mesh.faces) + sum(
        _face_count(c) for c in getattr(group, "children", None) or ())


# ---- its front ------------------------------------------------------------------
def _unit2(x, y):
    n = math.hypot(x, y)
    return (x / n, y / n) if n > 1e-9 else None


def front_direction(src: Source, faces) -> tuple:
    """The horizontal unit vector ``(x, y)`` from the object towards who
    looks at its front.

    A door or a window is seen square to its leaf in whatever wall it
    stands: the direction most of its upright faces' area looks along. A
    piece with no such side (a toilet, a round table) or whose own front
    is about as large is seen from its own front, the side a component is
    modelled towards (−Y of its axes) — which also says from which of its
    two sides a door is seen, so every copy shows the same one."""
    own = (0.0, -1.0)
    m = None
    if src.group is not None:
        m = getattr(src.group, "xform", None)
        if src.base is not None:
            m = src.base if m is None else src.base * m
    if m is not None:
        from PySide6.QtGui import QVector3D
        v = m.mapVector(QVector3D(0.0, -1.0, 0.0))
        own = _unit2(v.x(), v.y()) or own
    # Upright area per direction, the two sides of a leaf together.
    bins: dict = {}
    for f in faces:
        n = f.normal()
        d = _unit2(n.x(), n.y())
        if d is None or abs(n.z()) > 0.2 * n.length():
            continue
        deg = math.degrees(math.atan2(d[1], d[0])) % 180.0
        area = f.area()
        acc = bins.setdefault(int(round(deg / 2.0)) % 90, [0.0, 0.0, 0.0])
        # Averaged on doubled angles: 179.9° and 0.1° are one direction.
        acc[0] += area
        acc[1] += area * math.cos(math.radians(2.0 * deg))
        acc[2] += area * math.sin(math.radians(2.0 * deg))
    if not bins:
        return own
    total = sum(b[0] for b in bins.values())
    best = max(bins.values(), key=lambda b: b[0])
    own_deg = math.degrees(math.atan2(own[1], own[0])) % 180.0
    own_bin = int(round(own_deg / 2.0)) % 90
    own_area = sum(bins.get((own_bin + k) % 90, (0.0,))[0]
                   for k in (-1, 0, 1))
    if own_area >= 0.5 * best[0] or best[0] < 0.35 * total:
        return own
    half = 0.5 * math.atan2(best[2], best[1])
    d = (math.cos(half), math.sin(half))
    side = d[0] * own[0] + d[1] * own[1]
    if abs(side) < 1e-3:                # square to its own front: its right
        side = d[0] * -own[1] + d[1] * own[0]
    return d if side > 0.0 else (-d[0], -d[1])


def overall_size(src: Source, faces) -> tuple | None:
    """``(width, depth, height)`` in metres of the object as its front view
    shows it, measured along its own directions and not the model's: a
    wardrobe in a wall at 30° keeps its width."""
    pts = [v.position for f in faces for v in f.loop]
    if not pts:
        return None
    d = front_direction(src, faces)
    across = [p.x() * -d[1] + p.y() * d[0] for p in pts]
    along = [p.x() * d[0] + p.y() * d[1] for p in pts]
    zs = [p.z() for p in pts]
    return (max(across) - min(across), max(along) - min(along),
            max(zs) - min(zs))


# ---- the drawing ------------------------------------------------------------------
def _camera(view: str, centre):
    """The camera of ``view`` on an object whose front looks to −Y."""
    from core.camera import OrbitCamera
    cam = OrbitCamera()
    cam.perspective = False
    yaw = math.radians(-90.0)
    if view == "plan":
        pitch = math.radians(90.0)              # its front at the bottom
    elif view == "axo":
        yaw += math.radians(45.0)
        pitch = math.radians(30.0)
    else:
        pitch = 0.0
    cam.yaw, cam.pitch = yaw, pitch
    cam.target = centre
    return cam


def draw(src: Source, view: str, coloured: bool = True,
         flip: bool = False) -> Picture | None:
    """The picture of an object from ``view`` (:data:`VIEWS`); ``flip``
    looks at it from its other side. ``None`` when there is nothing to
    draw, or far too much."""
    from PySide6.QtGui import QMatrix4x4, QVector3D

    from core.group import world_mesh
    from core.hlr import KIND_PROFILE, hlr_drawing
    from core.scene import Scene
    from core.vista_caras import view_faces
    group = stand_in(src)
    n_faces = _face_count(group)
    if not n_faces or n_faces > MAX_FACES or group.billboard:
        return None
    faces = world_mesh(group).faces
    front = front_direction(src, faces)
    if flip:
        front = (-front[0], -front[1])
    pts = np.array([v.position.toTuple() for f in faces for v in f.loop],
                   dtype=np.float64)
    if not len(pts):
        return None
    mid = (pts.min(axis=0) + pts.max(axis=0)) / 2.0
    centre = QVector3D(*(float(c) for c in mid))
    # Turned to look to −Y: the light falls the same on every object, so one
    # wood reads as one wood whatever wall the door is in.
    turn = QMatrix4x4()
    turn.translate(centre)
    turn.rotate(-90.0 - math.degrees(math.atan2(front[1], front[0])),
                0.0, 0.0, 1.0)
    turn.translate(-centre)
    group.xform = turn if group.xform is None else turn * group.xform
    camera = _camera(view, centre)
    scene = Scene()
    scene.groups.append(group)
    drawing = hlr_drawing(scene, camera)
    segs = np.asarray(drawing.segs, dtype=np.float64).reshape(-1, 4)
    fills = []
    if coloured and n_faces <= MAX_FILL_FACES:
        # Seen flat, the material's own colour; in space, with its light.
        for f in view_faces(scene, camera, as_view=view == "axo",
                            textures=False):
            rings = [np.asarray(r, dtype=np.float64) for r in f.rings
                     if len(r) >= 3]
            if rings:
                fills.append((rings, tuple(f.rgb[:3]), float(f.opacity)))
    xy = [segs[:, :2], segs[:, 2:]] + [r for rs, _c, _o in fills for r in rs]
    xy = np.concatenate(xy)
    if not len(xy):
        return None
    x0, y0 = xy.min(axis=0)
    x1, y1 = xy.max(axis=0)
    lines = np.column_stack([segs[:, 0] - x0, y1 - segs[:, 1],
                             segs[:, 2] - x0, y1 - segs[:, 3]])
    fills = [([np.column_stack([r[:, 0] - x0, y1 - r[:, 1]]) for r in rs],
              rgb, op) for rs, rgb, op in fills]
    return Picture(float(x1 - x0), float(y1 - y0), lines,
                   np.asarray(drawing.kinds) == KIND_PROFILE, fills)


def common_scale(pictures, w_mm: float, h_mm: float) -> float:
    """Paper mm per metre at which every one of ``pictures`` fits a cell of
    ``w_mm`` × ``h_mm``: side by side, a 60 cm door looks smaller than a
    110 cm one."""
    k = [min(w_mm / max(p.w, 1e-6), h_mm / max(p.h, 1e-6))
         for p in pictures if p is not None]
    return min(k) if k else 0.0
