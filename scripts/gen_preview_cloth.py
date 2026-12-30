# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Generate the cloth of «Material for the render»'s preview.

A square cloth is let fall on a ball, as points held together by threads,
and what is left is written to ``resources/preview/cloth.npz`` with how much
of the studio and of its window each point sees. IngeTrazo only reads it.
Re-run to regenerate (a few minutes):

    python scripts/gen_preview_cloth.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from views.preview_shapes import (CLOTH_BALL, CLOTH_SIDE, KEY,  # noqa: E402
                                  _draw, _grid, _way, grid_normals, unit)

OUT = ROOT / "resources" / "preview" / "cloth.npz"
POINTS = 81
STEPS, ROUNDS = 1500, 14
THICK = 0.007                       # the cloth's, over the ball
TURN = math.radians(80.0)           # a corner to the front, on the left


def threads():
    """The pairs of points that pull at each other — neighbours, diagonals
    and, for stiffness, every third — in lots where none comes twice."""
    ids = np.arange(POINTS * POINTS).reshape(POINTS, POINTS)
    i, j = np.meshgrid(np.arange(POINTS), np.arange(POINTS), indexing="ij")
    lots = []
    for di, dj, pull in ((1, 0, 1.0), (0, 1, 1.0), (1, 1, 0.5),
                         (1, -1, 0.5), (3, 0, 0.14), (0, 3, 0.14)):
        fits = (i + di < POINTS) & (j + dj < POINTS) & (j + dj >= 0)
        a, b = i[fits], j[fits]
        turn = (a // di if di else b // dj) % 2
        for lot in (0, 1):
            k = turn == lot
            lots.append((ids[a[k], b[k]], ids[a[k] + di, b[k] + dj],
                         math.hypot(di, dj) * CLOTH_SIDE / (POINTS - 1),
                         pull))
    return lots


def fall():
    """The cloth at rest on the ball (POINTS × POINTS × 3)."""
    a = np.linspace(-CLOTH_SIDE / 2, CLOTH_SIDE / 2, POINTS)
    u, v = np.meshgrid(a, a, indexing="ij")
    x = np.stack([u, np.full_like(u, CLOTH_BALL + 0.01), v], -1)
    x = x.reshape(-1, 3)
    x[:, 1] += np.random.default_rng(5).normal(0.0, 0.002, len(x))
    old, lots = x.copy(), threads()
    for step in range(STEPS):
        speed = (x - old) * (0.985 if step < STEPS * 0.7 else 0.94)
        old = x.copy()
        x = x + speed
        x[:, 1] -= 9.8 / 120.0 ** 2
        for _ in range(ROUNDS):
            for p, q, length, pull in lots:
                d = x[q] - x[p]
                now = np.sqrt((d * d).sum(1, keepdims=True))
                d *= 0.5 * pull * (1.0 - length / now)
                x[p] += d
                x[q] -= d
            r = np.sqrt((x * x).sum(1, keepdims=True))
            inside = r[:, 0] < CLOTH_BALL + THICK
            x[inside] *= (CLOTH_BALL + THICK) / r[inside]
        x[inside] = old[inside] + (x[inside] - old[inside]) * 0.35   # it rubs
    print("still moving (mm):", np.abs(x - old).max() * 1000.0)
    x = x.reshape(POINTS, POINTS, 3)
    for _ in range(3):                  # without the grid's own wrinkles
        for axis in (0, 1):
            m = np.moveaxis(x, axis, 0)
            m[1:-1] = m[1:-1] * 0.5 + (m[:-2] + m[2:]) * 0.25
    c, s = math.cos(TURN), math.sin(TURN)
    return np.stack([x[..., 0] * c - x[..., 2] * s, x[..., 1],
                     x[..., 0] * s + x[..., 2] * c], -1)


def seen(p, count, tri, way, side=320):
    """Which of the first ``count`` points a far light along ``way`` sees."""
    right = _way(*np.cross(way, (0.3, 1.0, 0.2)))
    xy = np.stack([p @ right, p @ np.cross(right, way)], 1)
    low = xy.min(0)
    xy = (xy - low) / ((xy.max(0) - low).max() * 1.02) * side
    depth = -(p @ way)
    pixel, _t, _w, far = _draw(xy, depth, tri, side)
    nearest = np.full(side * side, np.inf)
    nearest[pixel] = far
    at = np.clip(xy[:count].astype(int), 0, side - 1)
    return depth[:count] < nearest[at[:, 1] * side + at[:, 0]] + 0.016


def shadows(x):
    """Per point, how much it sees of the studio and of its window."""
    n = grid_normals(x)[0].reshape(-1, 3)
    count, rows, cols = len(n), 40, 80
    a, b = np.meshgrid(np.linspace(0, np.pi, rows),
                       np.linspace(0, 2 * np.pi, cols), indexing="ij")
    ball = (CLOTH_BALL - 0.004) * np.stack(
        [np.sin(a) * np.cos(b), np.cos(a), np.sin(a) * np.sin(b)], -1)
    p = np.concatenate([x.reshape(-1, 3), ball.reshape(-1, 3)])
    tri = np.concatenate([_grid(POINTS, POINTS), _grid(rows, cols) + count])
    total = weight = 0.0
    for k in np.arange(160) + 0.5:
        high, turn = 1.0 - k / 80.0, k * math.pi * (1.0 + 5.0 ** 0.5)
        flat = math.sqrt(1.0 - high * high)
        way = np.array((flat * math.cos(turn), high, flat * math.sin(turn)))
        facing = np.maximum(n @ way, 0.0)
        total = total + facing * seen(p, count, tri, way)
        weight = weight + facing
    rng = np.random.default_rng(1)
    lit = sum(seen(p, count, tri, unit(KEY + rng.normal(0.0, 0.10, 3)))
              for _ in range(40)) / 40.0
    return ((total / weight).reshape(x.shape[:2]),
            lit.reshape(x.shape[:2]))


def main() -> None:
    x = fall()
    sky, lit = shadows(x)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        OUT, points=np.round(x * 20000.0).astype(np.int16),
        sky=np.round(sky * 255.0).astype(np.uint8),
        lit=np.round(lit * 255.0).astype(np.uint8))
    print(OUT, OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
