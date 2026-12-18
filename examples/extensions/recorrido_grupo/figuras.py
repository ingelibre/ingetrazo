# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The others' engineers in this view: the Walkthrough's own figure, his
vest in each person's colour, moved smoothly towards what the last packet
said (packets come ~15 times a second, the view draws ~60), with the
person's name over his head."""
from __future__ import annotations

import colorsys
import math
import time

import numpy as np

#: Colours offered for the vest, in the order a room hands them out.
COLORS = [(0.95, 0.47, 0.12), (0.16, 0.55, 0.95), (0.20, 0.72, 0.30),
          (0.85, 0.20, 0.55), (0.95, 0.80, 0.15), (0.55, 0.30, 0.85),
          (0.10, 0.75, 0.75), (0.90, 0.20, 0.20), (0.55, 0.55, 0.55)]

SMOOTH = 14.0          # 1/s: how fast a figure catches up with its packets
HEAD_ABOVE = 2.05      # metres over his feet where his name goes


def engineer_module():
    """The Walkthrough's ``engineer`` module: the one the app already
    loaded (its built-in extensions are read by path, under names of their
    own), else imported from the app's ``plugins`` folder."""
    import sys
    for name, mod in list(sys.modules.items()):
        if (name.endswith("walkthrough.engineer")
                and hasattr(mod, "Engineer") and hasattr(mod, "matrix_quat")):
            return mod
    from plugins.walkthrough import engineer
    return engineer


def _engineer():
    return engineer_module().Engineer()


def vest_mask(figure) -> np.ndarray:
    """(T, 3) True at the corners of the orange safety vest (above the
    knees, so the tan boots stay as they are)."""
    c = figure.colors.reshape(-1, 3)
    z = figure.rest[figure.faces].reshape(-1, 3)[:, 2]
    hsv = np.array([colorsys.rgb_to_hsv(*map(float, x)) for x in c])
    m = (hsv[:, 0] < 0.13) & (hsv[:, 1] > 0.55) & (hsv[:, 2] > 0.8) & (z > 0.5)
    return m.reshape(figure.colors.shape[:2])


def quats(rots: np.ndarray) -> np.ndarray:
    matrix_quat = engineer_module().matrix_quat
    return np.array([matrix_quat(r) for r in rots])


class OwnVest:
    """This person's own engineer (the Walkthrough's figure) in their
    colour while in a room, as the others see him; put back on leaving."""

    def __init__(self) -> None:
        self.figure = None
        self.original = None
        self.color = None

    def paint(self, figure, color) -> None:
        if figure is not self.figure:
            self.restore()
        colors = getattr(figure, "colors", None)
        if not isinstance(colors, np.ndarray):
            return
        if self.figure is None:
            self.figure, self.original = figure, colors.copy()
            self.mask = vest_mask(figure)
            self.color = None
        key = tuple(round(c, 3) for c in color)
        if key == self.color:
            return
        self.color = key
        base = self.original
        light = base.max(axis=2, keepdims=True) / 0.99
        painted = base.copy()
        painted[self.mask] = np.asarray(key, np.float32) * light[self.mask]
        colors[...] = np.clip(painted, 0.0, 1.0)

    def restore(self) -> None:
        if self.figure is not None:
            self.figure.colors[...] = self.original
        self.figure = self.original = self.color = None


class Figure:
    """One other person, drawn where their packets say."""

    def __init__(self) -> None:
        self.position = None
        self.heading = 0.0
        self.q = None
        self.pos = None
        self.target = None
        self.name = ""
        self.color = None
        self.colors = None

    def aim(self, state) -> None:
        _seq, position, heading, rots, pos = state
        q = quats(rots)
        if self.position is None or np.linalg.norm(
                position - self.position) > 4.0:     # first, or a jump far
            self.position = position.copy()
            self.heading = heading
            self.q, self.pos = q, pos.copy()
        self.target = (position, heading, q, pos)

    def step(self, dt: float) -> None:
        if self.target is None:
            return
        k = 1.0 - math.exp(-SMOOTH * max(0.0, min(dt, 0.25)))
        position, heading, q, pos = self.target
        self.position = self.position + (position - self.position) * k
        turn = (heading - self.heading + math.pi) % (2 * math.pi) - math.pi
        self.heading += turn * k
        same = np.sign(np.sum(self.q * q, axis=1, keepdims=True))
        same[same == 0] = 1.0
        mixed = self.q + (q * same - self.q) * k
        self.q = mixed / np.linalg.norm(mixed, axis=1, keepdims=True)
        self.pos = self.pos + (pos - self.pos) * k


class Crowd:
    """Everybody else: what the mesh overlay and the name overlay draw."""

    def __init__(self) -> None:
        self.figure = None           # the engineer's mesh, loaded on first use
        self._vest = None
        self.figures: dict[int, Figure] = {}
        self._t = time.monotonic()
        self._painted: dict = {}

    def _colors_for(self, color):
        key = tuple(round(c, 3) for c in color)
        got = self._painted.get(key)
        if got is None:
            base = self.figure.colors
            got = base.copy()
            light = base.max(axis=2, keepdims=True) / 0.99
            got[self._vest] = (np.asarray(key, np.float32)
                               * light[self._vest])
            got = np.clip(got, 0.0, 1.0).astype(np.float32)
            self._painted[key] = got
        return got

    def follow(self, peers) -> None:
        """Take the room's peers: new ones appear, gone ones go."""
        seen = set()
        for p in peers:
            if p.state is None:
                continue
            seen.add(p.id)
            f = self.figures.get(p.id)
            if f is None:
                f = self.figures[p.id] = Figure()
            f.name, f.color = p.name, p.color
            f.aim(p.state)
        for pid in list(self.figures):
            if pid not in seen:
                del self.figures[pid]

    @property
    def moving(self) -> bool:
        return bool(self.figures)

    def step(self) -> None:
        now = time.monotonic()
        dt, self._t = now - self._t, now
        for f in self.figures.values():
            f.step(dt)

    def mesh(self, viewport=None):
        """The mesh overlay: every other engineer, or None."""
        if not self.figures:
            return None
        if self.figure is None:
            self.figure = _engineer()
            self._vest = vest_mask(self.figure)
        quat_matrices = engineer_module().quat_matrices
        tris, normals, colors = [], [], []
        for f in self.figures.values():
            if f.position is None:
                continue
            frame = (quat_matrices(f.q), f.pos)
            tris.append(self.figure.triangles(frame, f.position, f.heading))
            normals.append(self.figure.normals)
            colors.append(self._colors_for(f.color))
        if not tris:
            return None
        return (np.concatenate(tris), np.concatenate(colors),
                np.concatenate(normals))

    def labels(self):
        """``[(name, colour, point over the head)]``."""
        return [(f.name, f.color,
                 (f.position[0], f.position[1], f.position[2] + HEAD_ABOVE))
                for f in self.figures.values() if f.position is not None]
