# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The model as the web viewer draws it: triangles and colours, one block
per object, worked out on the Qt thread and cached per object.

An object whose mesh did not change (same mutation serial, same matrix)
keeps the block it had: after an edit only what was touched is
triangulated again, and the guests fetch only the blocks they lack.
"""
from __future__ import annotations

import base64
import hashlib

import numpy as np

DEFAULT_RGB = (0.80, 0.79, 0.76)


def _rgb(face):
    attrs = getattr(face, "attrs", None) or {}
    col = attrs.get("color")
    try:
        if col is not None and len(col) >= 3:
            c = [float(x) for x in col[:3]]
            if max(c) > 1.0:
                c = [x / 255.0 for x in c]
            return tuple(min(max(x, 0.0), 1.0) for x in c)
    except (TypeError, ValueError):
        pass
    return DEFAULT_RGB


def _map(m, p):
    q = p if m is None else m.map(p)
    return (q.x(), q.y(), q.z())


def faces_block(faces, matrix=None):
    """``(pos float32 (T*9,), rgb uint8 (T*3,))`` of these faces."""
    pos, rgb = [], []
    for f in faces:
        try:
            tris = f.triangulate()
        except Exception:  # noqa: BLE001 — a degenerate face draws nothing
            continue
        if not tris:
            continue
        c = tuple(int(round(x * 255)) for x in _rgb(f))
        for a, b, cc in tris:
            pos.extend(_map(matrix, a) + _map(matrix, b) + _map(matrix, cc))
            rgb.extend(c)
    return (np.asarray(pos, dtype=np.float32),
            np.asarray(rgb, dtype=np.uint8))


def _matrix_key(m):
    return None if m is None else tuple(round(x, 6) for x in m.data())


class SceneBlocks:
    """Per-object blocks of the scene with a cache: ``update(scene)``
    returns the current list of block ids; ``block(id)`` the block's JSON
    payload."""

    def __init__(self) -> None:
        self._cache: dict = {}      # key → (sig, block_id)
        self.blocks: dict = {}      # block_id → payload dict
        self.order: list = []

    def update(self, scene) -> list:
        seen, order = set(), []
        loose = scene.loose_mesh
        items = [("loose", loose, None,
                  [f for f in loose.faces if scene.entity_visible(f)])]
        for g, m in scene.placements():
            items.append((getattr(g, "uid", None) or id(g), g.mesh, m, None))
        for key, mesh, m, faces in items:
            sig = (id(mesh), getattr(mesh, "_mut_serial", None),
                   len(mesh.faces), _matrix_key(m),
                   len(faces) if faces is not None else -1)
            if key == "loose":
                # The loose faces' visibility (hidden tags) is not in the
                # serial: hash which ones are shown.
                sig += (hash(tuple(id(f) for f in faces)),)
            cached = self._cache.get(key)
            if cached is not None and cached[0] == sig:
                bid = cached[1]
            else:
                pos, rgb = faces_block(mesh.faces if faces is None
                                       else faces, m)
                bid = hashlib.sha1(pos.tobytes() + rgb.tobytes()
                                   ).hexdigest()[:16]
                if bid not in self.blocks:
                    self.blocks[bid] = {
                        "id": bid, "n": int(len(rgb) // 3),
                        "pos": base64.b64encode(pos.tobytes()).decode(),
                        "rgb": base64.b64encode(rgb.tobytes()).decode()}
                self._cache[key] = (sig, bid)
            seen.add(key)
            order.append(bid)
        for key in [k for k in self._cache if k not in seen]:
            del self._cache[key]
        alive = set(order)
        for bid in [b for b in self.blocks if b not in alive]:
            del self.blocks[bid]
        self.order = order
        return order


def camera_of(viewport):
    cam = viewport.camera
    e, t = cam.eye(), cam.target
    return {"eye": [e.x(), e.y(), e.z()], "target": [t.x(), t.y(), t.z()],
            "fov": float(getattr(cam, "fov_deg", 45.0))}
