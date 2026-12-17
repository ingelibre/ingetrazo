# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Hinges and slides: a door, a lid, a drawer, a sliding panel (0.6.6).

A group or component remembers how it opens in ``group.ext["hinge"]``::

    {"kind": "turn" | "slide",
     "point": [x, y, z], "axis": [x, y, z],     # in the group's own axes
     "amount": degrees (turn) or metres (slide),
     "open": bool}

In its own axes, so the hinge goes with the piece when it is moved, turned
or copied. Opening and closing is ONE ordinary move or turn of the piece.
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtGui import QMatrix4x4, QVector3D

KEY = "hinge"
#: How far each kind opens unless told.
DOOR_DEG, LID_DEG = 90.0, 80.0
KINDS = ("door_left", "door_right", "lid", "drawer", "slide_left", "slide_right")


def hinge_of(group) -> dict | None:
    """The hinge of a group, or None. A damaged one is none."""
    h = (getattr(group, "ext", None) or {}).get(KEY)
    if not isinstance(h, dict) or h.get("kind") not in ("turn", "slide"):
        return None
    try:
        point = [float(v) for v in h["point"]]
        axis = [float(v) for v in h["axis"]]
        amount = float(h["amount"])
    except (KeyError, TypeError, ValueError):
        return None
    if (len(point) != 3 or len(axis) != 3
            or not all(map(math.isfinite, (*point, *axis, amount)))
            or math.hypot(*axis) < 1e-9 or abs(amount) < 1e-9):
        return None
    return {"kind": h["kind"], "point": point, "axis": axis,
            "amount": amount, "open": bool(h.get("open"))}


def _frame(group, parent=None) -> QMatrix4x4:
    """The world matrix of the piece's own axes; ``parent`` is the one it is
    placed in, for a piece inside a closed group."""
    from core.group import group_frame
    m = group_frame(group) or QMatrix4x4()
    return m if parent is None else parent * m


def make_hinge(group, kind: str, point, axis, amount: float,
               is_open: bool = False) -> dict:
    """The record of a hinge at the WORLD ``point`` along the world
    ``axis``; ``amount`` in degrees or metres."""
    back, ok = _frame(group).inverted()
    if not ok:
        raise ValueError("the object's axes are flat")
    a = QVector3D(*map(float, axis))
    if a.length() < 1e-9:
        raise ValueError("the axis of a hinge cannot be zero")
    p = back.map(QVector3D(*map(float, point)))
    d = back.mapVector(a.normalized())
    if kind == "turn" and back.determinant() < 0:
        amount = -amount                     # a mirrored piece turns the other way
    return {"kind": kind, "point": [p.x(), p.y(), p.z()],
            "axis": [d.x(), d.y(), d.z()], "amount": float(amount),
            "open": bool(is_open)}


def world_hinge(group, parent=None):
    """``(kind, point, unit axis, amount, open)`` in the world, or None."""
    h = hinge_of(group)
    if h is None:
        return None
    m = _frame(group, parent)
    if h["kind"] == "turn" and m.determinant() < 0:
        h["amount"] = -h["amount"]
    axis = m.mapVector(QVector3D(*h["axis"]))
    if axis.length() < 1e-12:
        return None
    return (h["kind"], m.map(QVector3D(*h["point"])), axis.normalized(),
            h["amount"], h["open"])


def swing_matrix(group, part: float = 1.0, parent=None) -> QMatrix4x4:
    """The world matrix that takes the piece, from where it is, ``part`` of
    the way (0–1) to its other position."""
    m = QMatrix4x4()
    got = world_hinge(group, parent)
    if got is None:
        return m
    kind, point, axis, amount, is_open = got
    go = (-amount if is_open else amount) * part
    if kind == "slide":
        m.translate(axis * go)
        return m
    from core.history import rotation_matrix
    return rotation_matrix(point, axis, go)


# ---- where a hinge goes by itself ----------------------------------------------
def _box_of(group):
    """The upright box that fits the piece best: ``(corner, u, v, sizes)``,
    ``u`` the unit direction of its longer side on the ground plane, ``v``
    across it, ``sizes`` along u, v and up. None without geometry."""
    from core.group import placement_points
    pts = placement_points(group)
    if pts is None or len(pts) < 2:
        return None
    pts = np.asarray(pts, dtype=np.float64)
    flat = pts[:, :2] - pts[0, :2]
    if len(flat) > 4000:
        flat = flat[:: len(flat) // 4000 + 1]

    def area(angles):
        c, s = np.cos(angles), np.sin(angles)
        a = flat @ np.stack([c, s])
        b = flat @ np.stack([-s, c])
        return (np.ptp(a, axis=0) + 1e-6) * (np.ptp(b, axis=0) + 1e-6)
    coarse = np.radians(np.arange(0.0, 90.0, 1.0))
    best = coarse[int(area(coarse).argmin())]
    for width in (1.0, 0.02):
        fine = best + np.radians(np.linspace(-width, width, 101))
        # The middle first on a tie: a straight piece stays straight.
        fine = fine[np.argsort(np.abs(fine - best), kind="stable")]
        best = fine[int(area(fine).argmin())]
    u = np.array([math.cos(best), math.sin(best), 0.0])
    v = np.array([-u[1], u[0], 0.0])
    a, b, z = pts @ u, pts @ v, pts[:, 2]
    if np.ptp(b) > np.ptp(a):
        u, v = v, -u
        a, b = pts @ u, pts @ v
    corner = u * a.min() + v * b.min() + np.array([0, 0, z.min()])
    return corner, u, v, np.array([np.ptp(a), np.ptp(b), np.ptp(z)])


def guess_hinge(group, what: str, eye) -> dict:
    """The hinge of one of :data:`KINDS` for someone looking from ``eye``: a
    door or a drawer opens towards them, «left» is their left."""
    if what not in KINDS:
        raise ValueError(what)
    box = _box_of(group)
    if box is None:
        raise ValueError("the object has no geometry")
    corner, u, v, size = box
    up = np.array([0.0, 0.0, 1.0])
    middle = corner + (u * size[0] + v * size[1] + up * size[2]) / 2.0
    look = np.asarray(eye, dtype=np.float64) - middle
    look[2] = 0.0
    if what == "drawer":
        # Out of the side they see most of: from a corner, a wide drawer
        # still shows its front.
        d, n, _seen = max(((u, size[0], size[1]), (v, size[1], size[0])),
                          key=lambda t: abs(float(t[0] @ look)) * t[2])
        d = d if d @ look >= 0 else -d
        far = float(n) * 0.8 if n > 0.1 else 0.4
        return make_hinge(group, "slide", middle, d, far)
    front = v if v @ look >= 0 else -v          # through its thickness
    right = np.cross(up, front)                 # of who looks at it
    face = middle + front * size[1] / 2.0
    if what in ("slide_left", "slide_right"):
        side = right if what == "slide_right" else -right
        return make_hinge(group, "slide", middle, side, float(size[0]) * 0.95)
    if what == "lid":
        # Lying or upright, along its top edge, on the far side.
        edge = middle - front * size[1] / 2.0 + up * size[2] / 2.0
        return make_hinge(group, "turn", edge, -right, LID_DEG)
    side = -right if what == "door_left" else right
    edge = face + side * size[0] / 2.0
    # From the hinge towards the leaf, turned towards the front.
    turn = 1.0 if np.cross(up, -side) @ front > 0 else -1.0
    return make_hinge(group, "turn", edge, up, DOOR_DEG * turn)


# ---- undoable steps ---------------------------------------------------------------
def set_hinge_command(groups_and_hinges):
    """One step that gives each ``(group, hinge record or None)``."""
    from core.history import CompoundCommand, SetGroupExtCommand
    return CompoundCommand([SetGroupExtCommand(g, KEY, h)
                            for g, h in groups_and_hinges])


def toggle_command(groups):
    """One step that opens the closed pieces and closes the open ones;
    None when none of them has a hinge."""
    from core.history import (CompoundCommand, MoveGroupCommand,
                              RotateGroupCommand, SetGroupExtCommand)
    steps = []
    for g in groups:
        got = world_hinge(g)
        if got is None:
            continue
        kind, point, axis, amount, is_open = got
        go = -amount if is_open else amount
        steps.append(MoveGroupCommand(g, axis * go) if kind == "slide"
                     else RotateGroupCommand(g, point, axis, go))
        steps.append(SetGroupExtCommand(g, KEY, {**hinge_of(g),
                                                 "open": not is_open}))
    return CompoundCommand(steps) if steps else None
