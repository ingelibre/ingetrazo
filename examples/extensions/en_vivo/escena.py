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

DEFAULT_RGB = (1.0, 1.0, 1.0)
DEFAULT_BACK = (0.643, 0.698, 0.733)

#: What the faces wearing no material show, and the look around them —
#: the author's style, so the phone sees what the laptop shows. Filled by
#: :func:`look_of` before each update.
_LOOK = {"front": DEFAULT_RGB, "back": DEFAULT_BACK}

def _texture_rgb(tex):
    """The average colour of a texture image, as the line drawing takes
    it: a phone gets one colour per face, not the picture, but the right
    one."""
    path = (tex or {}).get("path") if isinstance(tex, dict) else None
    if not path:
        return None
    try:
        from core.vista_caras import texture_average
        return texture_average(path)
    except Exception:  # noqa: BLE001 — a missing picture shows plain
        return None


def _side_rgb(attrs, default):
    """The colour one side of a face shows: its colour, else its texture's
    average, else the style's colour for unpainted faces."""
    attrs = attrs or {}
    col = attrs.get("color")
    try:
        if col is not None and len(col) >= 3:
            c = [float(x) for x in col[:3]]
            if max(c) > 1.0:
                c = [x / 255.0 for x in c]
            return tuple(min(max(x, 0.0), 1.0) for x in c)
    except (TypeError, ValueError):
        pass
    tex = _texture_rgb(attrs.get("texture"))
    return tex if tex is not None else default


def _rgb(face, paint=None):
    """(front, back) colours of ``face`` as the viewport draws them: its
    own material, a container's paint on the unpainted faces, the back's
    own material or the style's back colour."""
    attrs = getattr(face, "attrs", None) or {}
    if _LOOK.get("flat"):
        return _LOOK["front"], _LOOK["back"]
    try:
        from core.materials import effective_attrs
        shown = effective_attrs(attrs, paint) or {}
    except Exception:  # noqa: BLE001 — outside the app (tests)
        shown = attrs
    front = _side_rgb(shown, _LOOK["front"])
    back = shown.get("back") if isinstance(shown.get("back"), dict) else None
    if back:
        back_rgb = _side_rgb(back, _LOOK["back"])
    elif shown.get("color") is not None or shown.get("texture"):
        back_rgb = front              # a painted face is painted both sides
    else:
        back_rgb = _LOOK["back"]
    return front, back_rgb


def _map(m, p):
    q = p if m is None else m.map(p)
    return (q.x(), q.y(), q.z())


def _edge_drawn(e) -> bool:
    return not (getattr(e, "soft", False) or getattr(e, "hidden", False))


def faces_block(faces, matrix=None, paint=None, edges=None):
    """``(pos float32 (T*9,), rgb uint8 (T*6,), lines float32 (L*6,))``:
    the triangles, each with its front and back colour, and the edges
    the viewport draws (not soft, not hidden) of these faces, or of
    ``edges`` when given (loose lines too)."""
    pos, rgb, lines = [], [], []
    for f in faces:
        try:
            tris = f.triangulate()
        except Exception:  # noqa: BLE001 — a degenerate face draws nothing
            continue
        if not tris:
            continue
        front, back = _rgb(f, paint)
        c = tuple(int(round(x * 255)) for x in front + back)
        for a, b, cc in tris:
            pos.extend(_map(matrix, a) + _map(matrix, b) + _map(matrix, cc))
            rgb.extend(c)
    if edges is None:
        seen, edges = set(), []
        for f in faces:
            for e in getattr(f, "edges", ()) or ():
                if id(e) not in seen:
                    seen.add(id(e))
                    edges.append(e)
    for e in edges:
        if not _edge_drawn(e):
            continue
        try:
            a, b = e.v0.position, e.v1.position
        except AttributeError:
            continue
        lines.extend(_map(matrix, a) + _map(matrix, b))
    return (np.asarray(pos, dtype=np.float32),
            np.asarray(rgb, dtype=np.uint8),
            np.asarray(lines, dtype=np.float32))


def _sky_table(viewport, style):
    """The viewport's sky-and-ground gradient as the guest needs it: for
    the horizon at each height on the screen (−1.2…1.2 in steps of 0.1),
    its five colours (sky at the horizon and at the top, ground at the
    horizon and at the bottom, the horizon line), so the phone paints the
    same backdrop at its own camera's horizon. None without a sky."""
    if not getattr(style, "sky", False) or getattr(style, "ground", None) \
            is not None:
        return None
    try:
        from views.viewport._support import (fog_backdrop_strength,
                                             fog_sky_colors)
        sky, horizon, ground = fog_sky_colors(style)
        fog = fog_backdrop_strength(style)
        grad = type(viewport)._sky_gradient
        rows = []
        for i in range(25):
            hy = round(-1.2 + 0.1 * i, 2)
            rows.append([hy] + [round(float(c), 4) for col in
                                grad(sky, horizon, ground, hy, fog)
                                for c in tuple(col)[:3]])
        return rows
    except Exception:  # noqa: BLE001 — a plain background then
        return None


def look_of(viewport, scene) -> dict:
    """The author's style as the viewer needs it: background (or sky and
    ground), edge colour, unpainted front and back; also sets what
    :func:`faces_block` paints unpainted faces with."""
    out = {"bg": [0.90, 0.91, 0.92], "edge": [0.13, 0.17, 0.23],
           "front": list(DEFAULT_RGB), "back": list(DEFAULT_BACK),
           "edges": True}
    try:
        from core.style import effective_back_color
        style = viewport._view_style()
        out["bg"] = list(style.background)[:3]
        if getattr(style, "sky", False):
            out["sky"] = list(style.sky_color)[:3]
            out["ground"] = list(style.ground_color)[:3]
        out["grad"] = _sky_table(viewport, style)
        out["edge"] = list(style.edge_color)[:3]
        # As the line drawing works it out (core.vista_caras): in Hidden
        # line and Monochrome every face is the front colour; in the other
        # modes the unpainted ones wear the default face colour under it.
        from core.style import DEFAULT_FACE_COLOR
        front = [float(c) for c in (style.front_color or (1, 1, 1))[:3]]
        flat = getattr(style, "face_mode", "textures") in ("hidden_line",
                                                           "monochrome")
        out["flat"] = flat
        out["front"] = front if flat else [
            d * c for d, c in zip(DEFAULT_FACE_COLOR, front)]
        out["back"] = list(effective_back_color(style, scene))[:3]
        out["edges"] = bool(getattr(style, "edges", True))
    except Exception:  # noqa: BLE001 — the defaults are the default style
        pass
    _LOOK["front"] = tuple(out["front"])
    _LOOK["back"] = tuple(out["back"])
    _LOOK["flat"] = bool(out.get("flat"))
    return out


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
                  [f for f in loose.faces if scene.entity_visible(f)], None)]
        for g, m in scene.placements():
            items.append((getattr(g, "uid", None) or id(g), g.mesh, m, None,
                          getattr(g, "material", None)))
        look = (tuple(_LOOK["front"]), tuple(_LOOK["back"]),
                bool(_LOOK.get("flat")))
        for key, mesh, m, faces, paint in items:
            sig = (id(mesh), getattr(mesh, "_mut_serial", None),
                   len(mesh.faces), _matrix_key(m),
                   len(faces) if faces is not None else -1,
                   repr(paint), look)
            if key == "loose":
                # The loose faces' visibility (hidden tags) is not in the
                # serial: hash which ones are shown.
                sig += (hash(tuple(id(f) for f in faces)),)
            cached = self._cache.get(key)
            if cached is not None and cached[0] == sig:
                bid = cached[1]
            else:
                if faces is None:
                    pos, rgb, lines = faces_block(mesh.faces, m, paint,
                                                  edges=list(mesh.edges))
                else:
                    shown = [e for e in mesh.edges
                             if scene.entity_visible(e)] \
                        if hasattr(scene, "entity_visible") else None
                    pos, rgb, lines = faces_block(faces, m, paint,
                                                  edges=shown)
                bid = hashlib.sha1(pos.tobytes() + rgb.tobytes()
                                   + lines.tobytes()).hexdigest()[:16]
                if bid not in self.blocks:
                    self.blocks[bid] = {
                        "id": bid, "n": int(len(rgb) // 6),
                        "pos": base64.b64encode(pos.tobytes()).decode(),
                        "rgb": base64.b64encode(rgb.tobytes()).decode(),
                        "lines": base64.b64encode(lines.tobytes()).decode()}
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
