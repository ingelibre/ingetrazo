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


#: The pictures the guests may fetch: id → file. Only what a block uses is
#: listed, so the server never hands out any other file of the computer.
TEXTURES: dict = {}


def _texture_id(path: str):
    """The id a picture is fetched by, or None when its file is not there."""
    import os
    if not path or not os.path.isfile(path):
        return None
    tid = hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()[:12]
    TEXTURES[tid] = path
    return tid


def _shown_attrs(face, paint=None) -> dict:
    attrs = getattr(face, "attrs", None) or {}
    try:
        from core.materials import effective_attrs
        return effective_attrs(attrs, paint) or {}
    except Exception:  # noqa: BLE001 — outside the app (tests)
        return attrs


def _figure_uv(face):
    """A face-me figure's picture spans its rectangle exactly, left to right
    as seen from the front, foot to head — not tiled across the plane."""
    from PySide6.QtGui import QVector3D
    n = face.normal()
    right = QVector3D.crossProduct(-n, QVector3D(0.0, 0.0, 1.0))
    if right.length() < 1e-9:
        right = QVector3D(1.0, 0.0, 0.0)
    right = right.normalized()
    pts = list(face.vertices)
    us = [QVector3D.dotProduct(p, right) for p in pts]
    zs = [p.z() for p in pts]
    u0, w = min(us), (max(us) - min(us)) or 1.0
    z0, h = min(zs), (max(zs) - min(zs)) or 1.0
    return lambda tri: [((QVector3D.dotProduct(p, right) - u0) / w,
                         (p.z() - z0) / h) for p in tri]


def _face_texture(face, paint=None, figure=False):
    """``(id, uv_of)`` of the picture on ``face``'s front, as the viewport
    maps it (the face's own UVs, or the planar projection), or None."""
    if _LOOK.get("flat"):
        return None
    tex = _shown_attrs(face, paint).get("texture")
    if not isinstance(tex, dict) or not tex.get("path"):
        return None
    tid = _texture_id(str(tex["path"]))
    if tid is None:
        return None
    if figure:
        return tid, _figure_uv(face)
    from core.texture import affine_uv, planar_uv
    uvw = tex.get("uvw")
    normal = face.normal()
    sw = float(tex.get("sw", 1.0) or 1.0)
    sh = float(tex.get("sh", 1.0) or 1.0)
    rot = float(tex.get("rot", 0.0))

    def uv_of(pts):
        return (affine_uv(uvw, pts) if uvw
                else planar_uv(normal, pts, sw, sh, rot))
    return tid, uv_of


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
    data = faces_data(faces, matrix, paint, edges)
    return data["pos"], data["rgb"], data["lines"]


def faces_data(faces, matrix=None, paint=None, edges=None,
               figure=False) -> dict:
    """:func:`faces_block`'s arrays and the pictures: ``uv`` float32
    (T*6,), ``ti`` uint16 (T,) — 0 plain, k the k-th of ``tex`` — and
    ``tex``, the ids of the pictures the triangles wear. The colour stays
    the picture's average, for a guest that has not loaded it yet."""
    pos, rgb, lines, uvs, ti, texs = [], [], [], [], [], []
    for f in faces:
        try:
            tris = f.triangulate()
        except Exception:  # noqa: BLE001 — a degenerate face draws nothing
            continue
        if not tris:
            continue
        front, back = _rgb(f, paint)
        c = tuple(int(round(x * 255)) for x in front + back)
        pic = _face_texture(f, paint, figure)
        k = 0
        if pic is not None:
            if pic[0] not in texs:
                texs.append(pic[0])
            k = texs.index(pic[0]) + 1
        for a, b, cc in tris:
            pos.extend(_map(matrix, a) + _map(matrix, b) + _map(matrix, cc))
            rgb.extend(c)
            ti.append(k)
            if k:
                try:
                    (u0, v0), (u1, v1), (u2, v2) = pic[1]([a, b, cc])
                    uvs.extend((u0, v0, u1, v1, u2, v2))
                except Exception:  # noqa: BLE001 — draw it plain
                    ti[-1] = 0
                    uvs.extend((0.0,) * 6)
            else:
                uvs.extend((0.0,) * 6)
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
    return {"pos": np.asarray(pos, dtype=np.float32),
            "rgb": np.asarray(rgb, dtype=np.uint8),
            "lines": np.asarray(lines, dtype=np.float32),
            "uv": np.asarray(uvs, dtype=np.float32),
            "ti": np.asarray(ti, dtype=np.uint16), "tex": texs}


def images_data(images, matrix=None) -> dict:
    """Reference pictures (:class:`core.image_plane.ImagePlane`) as
    textured quads, in :func:`faces_data`'s form; a picture whose file is
    missing is left out."""
    pos, rgb, uvs, ti, texs = [], [], [], [], []
    for img in images:
        tid = _texture_id(str(getattr(img, "path", "") or ""))
        if tid is None:
            continue
        if tid not in texs:
            texs.append(tid)
        k = texs.index(tid) + 1
        p = [_map(matrix, q) for q in img.corners()]
        quad_uv = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        for a, b, c in ((0, 1, 2), (0, 2, 3)):
            pos.extend(p[a] + p[b] + p[c])
            rgb.extend((255,) * 6)
            uvs.extend(quad_uv[a] + quad_uv[b] + quad_uv[c])
            ti.append(k)
    return {"pos": np.asarray(pos, dtype=np.float32),
            "rgb": np.asarray(rgb, dtype=np.uint8),
            "lines": np.zeros(0, dtype=np.float32),
            "uv": np.asarray(uvs, dtype=np.float32),
            "ti": np.asarray(ti, dtype=np.uint16), "tex": texs}


def _figures(scene):
    """The visible face-me figures, with their world matrix, at any depth."""
    visible = getattr(scene, "entity_visible", lambda e: True)

    def walk(groups, base):
        for g in groups:
            if not visible(g):
                continue
            m = getattr(g, "xform", None)
            if base is not None:
                m = base if m is None else base * m
            if getattr(g, "billboard", False):
                yield g, m
            else:
                yield from walk(getattr(g, "children", None) or (), m)
    yield from walk(scene.groups, None)


def _billboard(group, matrix):
    """``[x, y, z, yaw]`` of a figure that turns to face whoever looks:
    the foot of its middle, and the way its picture faces now. None for
    any other object."""
    if not getattr(group, "billboard", False) or not group.mesh.faces:
        return None
    pts = [_map(matrix, v.position) for v in group.mesh.vertices]
    xs, ys, zs = zip(*pts)
    n = group.mesh.faces[0].normal()
    if matrix is not None:
        n = matrix.mapVector(n)
    import math
    return [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, min(zs),
            math.atan2(n.y(), n.x())]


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
        bills = {}
        pictures = []
        for g, m in scene.placements():
            key = getattr(g, "uid", None) or id(g)
            items.append((key, g.mesh, m, None,
                          getattr(g, "material", None)))
            bb = _billboard(g, m)
            if bb is not None:
                bills[key] = bb
            if getattr(g, "images", None):
                pictures.append((("img", key), list(g.images), m))
        # Face-me figures: placements() leaves them out (the viewport turns
        # them every frame); the guest turns them toward its own camera.
        for g, m in _figures(scene):
            key = ("fig", getattr(g, "uid", None) or id(g))
            items.append((key, g.mesh, m, None, getattr(g, "material", None)))
            bills[key] = _billboard(g, m)
        shown_planes = [im for im in getattr(scene, "image_planes", []) or []
                        if not getattr(im, "hidden", False)]
        if shown_planes:
            pictures.append((("img", "scene"), shown_planes, None))
        look = (tuple(_LOOK["front"]), tuple(_LOOK["back"]),
                bool(_LOOK.get("flat")))
        for key, mesh, m, faces, paint in items:
            # A paint or an undone paint leaves the geometry alone: its own
            # counter (Marco, 18-12: the guest kept a texture painted over).
            sig = (id(mesh), getattr(mesh, "_mut_serial", None),
                   getattr(mesh, "_attrs_serial", 0), len(mesh.faces), _matrix_key(m),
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
                    figure = isinstance(key, tuple) and key[0] == "fig"
                    # A figure's outline is its picture's, not the
                    # rectangle's edges.
                    data = faces_data(mesh.faces, m, paint,
                                      edges=[] if figure
                                      else list(mesh.edges),
                                      figure=figure)
                else:
                    shown = [e for e in mesh.edges
                             if scene.entity_visible(e)] \
                        if hasattr(scene, "entity_visible") else None
                    data = faces_data(faces, m, paint, edges=shown)
                bid = self._store(data, bills.get(key))
                self._cache[key] = (sig, bid)
            seen.add(key)
            order.append(bid)
        for key, images, m in pictures:
            sig = (tuple((id(im), str(im.path), tuple(
                (q.x(), q.y(), q.z()) for q in im.corners()))
                for im in images), _matrix_key(m))
            cached = self._cache.get(key)
            if cached is not None and cached[0] == sig:
                bid = cached[1]
            else:
                bid = self._store(images_data(images, m), None)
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


def _b64(arr) -> str:
    return base64.b64encode(arr.tobytes()).decode()


def _store_block(blocks: dict, data: dict, bill) -> str:
    """Put a block's payload in ``blocks`` (once per content); its id."""
    h = hashlib.sha1(data["pos"].tobytes() + data["rgb"].tobytes()
                     + data["lines"].tobytes() + data["uv"].tobytes()
                     + data["ti"].tobytes()
                     + repr((data["tex"], bill)).encode())
    bid = h.hexdigest()[:16]
    if bid not in blocks:
        block = {"id": bid, "n": int(len(data["rgb"]) // 6),
                 "pos": _b64(data["pos"]), "rgb": _b64(data["rgb"]),
                 "lines": _b64(data["lines"])}
        if data["tex"]:
            block.update(tex=list(data["tex"]), uv=_b64(data["uv"]),
                         ti=_b64(data["ti"]))
        if bill is not None:
            block["bb"] = bill
        blocks[bid] = block
    return bid


SceneBlocks._store = lambda self, data, bill: _store_block(
    self.blocks, data, bill)


def camera_of(viewport):
    cam = viewport.camera
    e, t = cam.eye(), cam.target
    return {"eye": [e.x(), e.y(), e.z()], "target": [t.x(), t.y(), t.z()],
            "fov": float(getattr(cam, "fov_deg", 45.0))}
