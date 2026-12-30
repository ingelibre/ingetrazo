# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Back-to-front ordering for the viewport's translucent material triangles."""
from __future__ import annotations

import numpy as np


class TransparencyRun:
    """A run of translucent triangles already in a GPU buffer: where it
    starts, how many vertices, and how to draw it. Their centres, which only
    the triangle-sorted mode ("nicer") reads, are worked out the first time
    they are asked for: the default mode draws whole runs, and computing them
    on every rebuild was ~1.2 s of each edit on a model with 65 680 glass
    faces placed 100 times (06-12)."""

    __slots__ = ("start", "opacity", "path", "shade", "side", "_parts",
                 "_stride", "_centers", "_count")

    def __init__(self, start, opacity, centers=None, path=None, shade=1.0,
                 side="both", parts=None, stride=3):
        self.start = start
        self.opacity = opacity
        self.path = path
        self.shade = shade
        self.side = side
        if centers is not None:
            self._centers = np.asarray(centers, dtype=np.float32).reshape(-1, 3)
            self._parts = None
            self._count = len(self._centers) * 3
        else:
            self._centers = None
            self._parts = [raw for raw in (parts or ()) if raw]
            self._stride = stride
            per_vertex = 4 * stride
            self._count = sum(len(raw) // (3 * per_vertex)
                              for raw in self._parts) * 3

    @property
    def count(self) -> int:
        return self._count

    @property
    def centers(self) -> np.ndarray:
        if self._centers is None:
            stride = self._stride
            centers = [np.frombuffer(raw, dtype=np.float32)
                       .reshape((-1, 3, stride))[:, :, :3].mean(axis=1)
                       for raw in self._parts]
            self._centers = (np.concatenate(centers) if centers
                             else np.empty((0, 3), dtype=np.float32))
            self._parts = None
        return self._centers


def transparency_run(parts, start, stride, opacity, path=None, shade=1.0, side="both"):
    """Keep the triangles' bytes (shared with the buffers' own) for their
    centres, worked out only if a sorted draw asks; vertices remain in the
    existing GPU buffers."""
    return TransparencyRun(start, opacity, None, path, shade, side,
                           parts=parts, stride=stride)


def transparency_draws(runs, eye, forward, sorted_triangles=False):
    """Return (run, first vertex, count), merging contiguous sorted triangles.

    Faster preserves material batches. Nicer orders triangle centers across
    colors, textures and front/back overrides, not just within each material.
    """
    runs = [run for run in runs if run.count]
    if not sorted_triangles or not runs:
        return [(run, run.start, run.count) for run in runs]
    centers = np.concatenate([run.centers for run in runs])
    owners = np.repeat(np.arange(len(runs)), [len(run.centers) for run in runs])
    starts = np.concatenate([run.start + np.arange(len(run.centers)) * 3 for run in runs])
    depths = (centers - np.asarray(eye)) @ np.asarray(forward)
    order = np.argsort(-depths, kind="stable")
    draws = []
    for index in order:
        run, start = runs[int(owners[index])], int(starts[index])
        if draws and draws[-1][0] is run and draws[-1][1] + draws[-1][2] == start:
            previous = draws[-1]
            draws[-1] = (run, previous[1], previous[2] + 3)
        else:
            draws.append((run, start, 3))
    return draws
