# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A small BVH reader (numpy only), for ``bake_motion.py``: the joints,
and every frame's global joint rotations and positions."""
from __future__ import annotations

import numpy as np


def _axis_rot(axis, deg):
    a = np.radians(deg)
    c, s = np.cos(a), np.sin(a)
    n = len(a)
    m = np.zeros((n, 3, 3))
    i = "XYZ".index(axis)
    j, k = (i + 1) % 3, (i + 2) % 3
    m[:, i, i] = 1.0
    m[:, j, j] = c
    m[:, k, k] = c
    m[:, j, k] = -s
    m[:, k, j] = s
    return m


class BVH:
    """``names``, ``parents``, ``offsets`` (J, 3), ``ends`` (end-site offset
    or None per joint), ``frame_time``, and per frame ``rot`` (F, J, 3, 3)
    and ``pos`` (F, J, 3) — global, in the file's own axes and units."""

    def __init__(self, path):
        tokens = open(path).read().split()
        self.names, self.parents, self.offsets, self.ends = [], [], [], []
        channels = []
        stack = []
        i = 0
        last = -1
        while tokens[i] != "MOTION":
            t = tokens[i]
            if t in ("ROOT", "JOINT"):
                self.names.append(tokens[i + 1])
                self.parents.append(stack[-1] if stack else -1)
                self.ends.append(None)
                last = len(self.names) - 1
                i += 2
            elif t == "End":
                # End Site { OFFSET x y z }
                self.ends[stack[-1]] = np.array([float(v) for v in tokens[i + 4:i + 7]])
                i += 8
            elif t == "{":
                stack.append(last)
                i += 1
            elif t == "}":
                stack.pop()
                i += 1
            elif t == "OFFSET":
                self.offsets.append(np.array([float(v) for v in tokens[i + 1:i + 4]]))
                i += 4
            elif t == "CHANNELS":
                n = int(tokens[i + 1])
                channels.append(tokens[i + 2:i + 2 + n])
                i += 2 + n
            else:
                i += 1
        nf = int(tokens[i + 2])
        self.frame_time = float(tokens[i + 5])
        data = np.array(tokens[i + 6:], dtype=float)
        width = sum(len(c) for c in channels)
        data = data[:nf * width].reshape(nf, width)
        self.offsets = np.array(self.offsets)
        self.parents = np.array(self.parents)
        nj = len(self.names)
        self.rot = np.zeros((nf, nj, 3, 3))
        self.pos = np.zeros((nf, nj, 3))
        col = 0
        for j in range(nj):
            local = np.broadcast_to(np.eye(3), (nf, 3, 3)).copy()
            trans = None
            for ch in channels[j]:
                v = data[:, col]
                col += 1
                if ch.endswith("position"):
                    if trans is None:
                        trans = np.zeros((nf, 3))
                    trans[:, "XYZ".index(ch[0])] = v
                else:
                    local = local @ _axis_rot(ch[0], v)
            p = self.parents[j]
            if p < 0:
                self.rot[:, j] = local
                self.pos[:, j] = trans if trans is not None else self.offsets[j]
            else:
                self.rot[:, j] = self.rot[:, p] @ local
                self.pos[:, j] = self.pos[:, p] + np.einsum(
                    "fij,j->fi", self.rot[:, p], self.offsets[j])
        self.index = {n: k for k, n in enumerate(self.names)}

    def zero_pose(self):
        """A one-frame copy in the skeleton's own rest (every joint's
        rotation zero: CMU's T pose)."""
        z = object.__new__(BVH)
        z.__dict__.update(self.__dict__)
        nj = len(self.names)
        z.rot = np.broadcast_to(np.eye(3), (1, nj, 3, 3)).copy()
        z.pos = np.zeros((1, nj, 3))
        for j in range(nj):
            p = self.parents[j]
            z.pos[0, j] = self.offsets[j] if p < 0 else z.pos[0, p] + self.offsets[j]
        return z

    def end_pos(self, name):
        """The end site's (or, without one, the first child's) position."""
        j = self.index[name]
        if self.ends[j] is not None:
            return self.pos[:, j] + np.einsum("fij,j->fi", self.rot[:, j], self.ends[j])
        child = int(np.flatnonzero(self.parents == j)[0])
        return self.pos[:, child]
