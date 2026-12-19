# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Adapter: an OpenSKP parse → an IngeTrazo geometry payload.

Kept in its own module so ``import openskp`` happens lazily (only when this
backend actually runs) — ``formats/skp.py`` must stay importable without the
optional parser installed.

OpenSKP 0.8-era data model (v0.2.0), discovered by introspection:

* ``SkpFile.open(path).parse()`` → ``SkpModel`` with ``definitions`` (dict:
  id → ``Definition``), ``materials``, ``layers``, ``version``.
* ``Definition``: ``id``, ``name``, ``vertices`` (dict id → ``Vertex(x,y,z)``),
  ``edges`` (dict id → ``Edge(v1_id, v2_id)``), ``faces`` (dict id → ``Face``),
  ``instances`` (list of ``Instance``).
* ``Face``: ``loops`` — a list of loops, each ``[(edge_id, sense), …]``; the
  first loop is the outer boundary, the rest are holes. Plus ``normal`` and
  ``material_id``. ``sense`` is NOT read: what it holds changed between
  OpenSKP releases, so ``_ring_raw`` walks the loop's connectivity instead.
* ``Instance``: ``matrix`` (a 3×3 rotation/scale row-major + a translation, 13
  floats), ``ref_idx`` (→ the placed definition's id), ``children``.

The .skp format stores lengths in **inches** and is **Z-up** — same up axis as
IngeTrazo, so we only scale (inches → metres); no axis swap. The instance tree
is flattened to world-space polygons (reference geometry, like the big-DAE
import path). Per-face materials resolve through ``SkpModel.materials_by_id``
(our upstream PR iamahsanmehmood/openskp#3): plain colours become
``attrs["color"]``, and textured materials (``Material.texture``, PR openskp#4)
become ``attrs["texture"]`` — image bytes extracted to the app's texture cache
(see :func:`_texture_dir`), tile size in metres, rendered with IngeTrazo's planar projection
(the .skp format's default texture behaviour; per-face UVs from the TLV are a
later refinement). Both joins are guarded, so PyPI 0.2.0 still imports (uncoloured).
"""
from __future__ import annotations

import math
import re
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path

from PySide6.QtGui import QMatrix4x4, QVector3D

from core.texture import fit_uv_affine, projection_basis
from formats.skp_consumption import SoftSegments
from formats.skp_coordinates import PointRows as _PointRows

_INCH = 0.0254          # .skp internal unit → metres
_MAX_DEPTH = 32         # guard against pathological instance nesting
# How many objects, in the whole model, the copies of definitions shared
# INSIDE a component may add when they are kept as its children instead of
# being flattened into it. Outer levels are kept first; a part repeated
# beyond what is left flattens into what holds it, as before.
_NESTED_KEEP_BUDGET = 1500

_GEOMETRY_CACHE_BYTES = 64 * 1024 * 1024
_geometry_cache = ContextVar("skp_geometry_cache", default=None)


class _GeometryCache:
    """Bound adapter-owned derived geometry for one adaptation.

    Eviction drops only our cached reference; callers currently reading the
    geometry keep their local references. Raw definition geometry is untouched.
    """

    def __init__(self, limit):
        self.limit = limit
        self.entries = OrderedDict()
        self.size = 0

    def remember(self, definition, attribute, value, size):
        key = (id(definition), attribute)
        previous = self.entries.pop(key, None)
        if previous is not None:
            self.size -= previous[3]
        self.entries[key] = (definition, attribute, value, size)
        self.size += size
        while self.size > self.limit:
            self._evict()

    def _evict(self):
        _key, (definition, attribute, value, size) = self.entries.popitem(last=False)
        self.size -= size
        if getattr(definition, attribute, None) is value:
            delattr(definition, attribute)

    def clear(self):
        while self.entries:
            self._evict()


def _remember_geometry(definition, attribute, value, size):
    try:
        setattr(definition, attribute, value)
    except AttributeError:  # __slots__ definition: skip the cache
        return
    cache = _geometry_cache.get()
    if cache is not None:
        cache.remember(definition, attribute, value, size)


def _ring_raw(defn, loop):
    """Resolve one ``[(edge_id, sense), …]`` loop to raw local ``(x, y, z)``
    tuples in INCHES. Returns ``None`` on any dangling reference.

    The ring is read from the loop's CONNECTIVITY — each coedge contributes
    the vertex it shares with the next one — and NOT from ``sense``, because
    OpenSKP changed what that flag carries. It used to be the .skp format's
    own storage bit (0 = forward, 1 = reversed); upstream 0cd14d7 normalized it
    to the documented +1 / -1, and under ±1 BOTH values are truthy, so a
    boolean test silently took the same endpoint for every coedge. Every
    polygon with a reversed coedge then came out as a self-intersecting star:
    plaza Yanque lost 68% of its surface (43008 → 13590 m², same faces, same
    bounding box) and drew as spikes across the whole terrain.

    Consecutive coedges connect head-to-tail under either encoding, so each
    coedge ENDS at the vertex it shares with the next one — which is the very
    vertex the flag used to select, so a parser on either contract now yields
    the identical ring (verified corner-for-corner over a 116k-face file).
    ``sense`` only breaks the tie for a degenerate loop whose neighbours share
    both endpoints."""
    n = len(loop)
    edges = []
    for eid, _sense in loop:
        edge = defn.edges.get(eid)
        if edge is None:
            return None
        edges.append(edge)
    pts = []
    vertices = defn.vertices
    for i, edge in enumerate(edges):
        a = edge.v1_id
        b = edge.v2_id
        nxt = edges[i + 1] if i + 1 < n else edges[0]
        vid = None
        if nxt is not edge:
            na = nxt.v1_id
            nb = nxt.v2_id
            a_shared = a == na or a == nb
            b_shared = b == na or b == nb
            if a_shared != b_shared:
                vid = b if b_shared else a
        if vid is None:         # degenerate loop: fall back to the flag
            vid = a if loop[i][1] else b
        v = vertices.get(vid)
        if v is None:
            return None
        pts.append((v.x, v.y, v.z))
    return pts


def _matrix(m) -> QMatrix4x4:
    """An OpenSKP instance ``matrix`` (row-major 3×3 + translation, in inches)
    as a ``QMatrix4x4`` whose translation is already in metres.

    Element 12 is a uniform scale the reader has already worked out: a
    placement stored with w = 100 reaches us as 0.01, with the 3×3 and the
    translation as stored, so both are multiplied by it. Ignoring it brought
    such a component in 100x large (#865); dividing by it, 10000x (#1196)."""
    s = float(m[12]) if len(m) > 12 and m[12] else 1.0
    return QMatrix4x4(
        m[0] * s, m[1] * s, m[2] * s, m[9] * s * _INCH,
        m[3] * s, m[4] * s, m[5] * s, m[10] * s * _INCH,
        m[6] * s, m[7] * s, m[8] * s, m[11] * s * _INCH,
        0.0, 0.0, 0.0, 1.0)


def _placements_by_definition(model):
    """{definition id: [world matrix, ...]} — every placement of every
    definition, composed over the model's instance tree. The matrices
    map definition-local metres to world metres (see :func:`_matrix`)."""
    out = {}

    def walk(defn, parent, depth):
        if defn is None or depth > _MAX_DEPTH:
            return
        for inst in getattr(defn, "instances", None) or []:
            local = getattr(inst, "matrix", None)
            if not local:
                continue
            world = parent * _matrix(local)
            ref = getattr(inst, "ref_idx", None)
            out.setdefault(ref, []).append(world)
            walk((getattr(model, "definitions", None) or {}).get(ref),
                 world, depth + 1)

    walk(getattr(model, "root", None), QMatrix4x4(), 0)
    return out


def _cross3(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _annotation_tag(x) -> dict:
    """A dimension's or text's own tag and Hide, for the payload: an
    annotation on a hidden tag («COTAS») stays on it instead of landing on
    the default layer, where it showed — and went back out to .skp — in
    plain sight."""
    out = {}
    name = getattr(x, "layer", "") or ""
    if isinstance(name, str) and name and name not in ("Layer0", "Untagged"):
        out["layer"] = name
    if getattr(x, "hidden", False):
        out["hidden"] = True
    return out


def _dimension_entry(dm, world=None):
    """One payload dimension (metres, world space) for an OpenSKP
    dimension; ``world`` lifts a definition-local one by one placement
    of its definition.

    The offset leaves as a VECTOR when the dimension's constraint axis
    is known (VFF files, via openskp_compat): with N the plane normal
    (``plane_x``, stored in 5BCF) and X the plane's x axis (``normal``,
    stored in 5BD0), the grammar upstream resolved (openskp#481) is
    ``(N × X) · offset`` for axis 1 and ``−X · offset`` for axis 2.
    Without an axis the scalar + stored axis go out as before and the
    consumer keeps its historical reading of them."""
    a = [c * _INCH for c in dm.a]
    b = [c * _INCH for c in dm.b]
    offset = float(getattr(dm, "offset", 0.0) or 0.0) * _INCH
    frame_x = getattr(dm, "normal", None)      # 5BD0 — the plane's X axis
    plane_n = getattr(dm, "plane_x", None)     # 5BCF — the plane's normal
    axis = getattr(dm, "vff_axis", None)
    ov = None
    if axis in (1, 2) and plane_n and frame_x:
        d = _cross3(plane_n, frame_x) if axis == 1 \
            else tuple(-c for c in frame_x)
        ov = [c * offset for c in d]
    if world is not None:
        a = list(world.map(QVector3D(*a)).toTuple())
        b = list(world.map(QVector3D(*b)).toTuple())
        if ov is not None:
            ov = list(world.mapVector(QVector3D(*ov)).toTuple())
    entry = {"a": a, "b": b, "text": getattr(dm, "text", "") or ""}
    entry.update(_annotation_tag(dm))
    if ov is not None:
        entry["offset_vector"] = ov
    else:
        entry["offset"] = offset
        if frame_x:
            n = [float(c) for c in frame_x]
            if world is not None:
                n = list(world.mapVector(QVector3D(*n)).toTuple())
            entry["normal"] = n
    return entry


def _leader_label_point(point, stored):
    """Where a leader text's label floats, from its anchor and the stored
    3-vector. Files saved by the original application store the leader
    as a vector FROM the anchor; files written by openskp before 1.8
    (IngeTrazo's .skp export up to 0.5.4, and anything re-saved from
    one) store the label's absolute position. Both shapes are in the
    wild, so take the reading with the shorter leader: a label sits next
    to what it points at. When the anchor is near the origin the two
    readings land close together and either is fine."""
    rel = math.dist((0.0, 0.0, 0.0), stored)
    absolute = math.dist(point, stored)
    if absolute < rel:
        return tuple(stored)
    return tuple(p + d for p, d in zip(point, stored))


def _text_entry(tx, world=None):
    """One payload leader text (metres, world space) for an OpenSKP text;
    ``world`` lifts a definition-local one by one placement. A text
    whose anchor did not resolve still shows at its label position."""
    pt = getattr(tx, "point", None)
    lp = getattr(tx, "label_point", None)
    if pt is None and lp is None:
        return None
    anchor = pt if pt is not None else lp
    entry = {"anchor": [c * _INCH for c in anchor],
             "text": (getattr(tx, "text", "") or "").strip(),
             "hidden": bool(getattr(tx, "hidden", False))}
    entry.update(_annotation_tag(tx))
    if lp is not None and pt is not None:
        if not getattr(tx, "vff_recovered", False):
            lp = _leader_label_point(pt, lp)
        entry["label"] = [c * _INCH for c in lp]
    if world is not None:
        entry["anchor"] = list(world.map(QVector3D(*entry["anchor"]))
                               .toTuple())
        if "label" in entry:
            entry["label"] = list(world.map(QVector3D(*entry["label"]))
                                  .toTuple())
    return entry


def _texture_dir(skp_path) -> Path:
    """Directory for a ``.skp``'s extracted texture images, inside the app's
    own cache (``core.texture.texture_cache_root()``) — importing must never
    litter the user's folders, which is what the old ``<stem>/`` next to the
    ``.skp`` did. One subfolder per source file, keyed by its path + size +
    mtime, so re-importing the same file reuses the images and an edited file
    gets its own. Saving the document as ``.igz`` copies the images INTO the
    container, so the cache is disposable. Falls back to a temp dir when the
    cache is not writable."""
    from core.texture import texture_cache_root
    skp_path = Path(skp_path)
    try:
        st = skp_path.stat()
        stamp = f"{skp_path.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        stamp = str(skp_path)
    import hashlib
    key = hashlib.sha1(stamp.encode("utf-8", "replace")).hexdigest()[:10]
    # Keep the stem in the folder name so the cache stays human-readable, but
    # strip anything the filesystem could choke on.
    stem = "".join(c for c in skp_path.stem if c.isalnum() or c in " ._-").strip()
    d = texture_cache_root() / "skp" / f"{stem or 'model'}-{key}"
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        import tempfile
        return Path(tempfile.mkdtemp(prefix="ingetrazo-skp-tex-"))






# The colourize maths moved to core.texture (the material editor needs it
# too); these names stay as the importer's local spelling.
from core.texture import colorize_image as _colorize_image  # noqa: E402
from core.texture import hls_to_rgb as _hls_to_rgb  # noqa: E402,F401
from core.texture import rgb_to_hls as _rgb_to_hls  # noqa: E402,F401


# Keep only compressed results, not source images or full-resolution arrays.
# Imports may run in workers; protect accounting, not the expensive transform.
from collections import OrderedDict  # noqa: E402
from threading import Lock  # noqa: E402

_COLORIZE_CACHE_LIMIT = 32 * 1024 * 1024
_colorize_cache = OrderedDict()
_colorize_cache_lock = Lock()


def _cached_colorize(data, color, ctype):
    """Reuse exact colourized bytes across materials and repeated imports."""
    import hashlib

    try:
        key = (hashlib.sha256(data).digest(), tuple(color[:3]), ctype)
        with _colorize_cache_lock:
            cached = _colorize_cache.get(key)
            if cached is not None:
                _colorize_cache.move_to_end(key)
                return cached
    except (TypeError, ValueError):
        return _colorize_image(data, color, ctype)
    result = _colorize_image(data, color, ctype)
    # The transform returns its input on failure. Retrying must remain possible.
    if result is not data and len(result) <= _COLORIZE_CACHE_LIMIT:
        with _colorize_cache_lock:
            _colorize_cache[key] = result
            _colorize_cache.move_to_end(key)
            size = sum(len(value) for value in _colorize_cache.values())
            while size > _COLORIZE_CACHE_LIMIT or len(_colorize_cache) > 128:
                _, removed = _colorize_cache.popitem(last=False)
                size -= len(removed)
    return result


def _needs_tint(data, declared_rgb) -> bool:
    """Whether a colourized-flagged texture actually needs re-tinting: only
    when the declared material colour differs from the image's (alpha-
    weighted) average — i.e. the user really recoloured it. The legacy
    format flags more materials than were ever tinted."""
    if not data or declared_rgb is None:
        return False
    from PySide6.QtGui import QImage
    img = QImage.fromData(data)
    if img.isNull():
        return False
    img = img.convertToFormat(QImage.Format_ARGB32)
    small = img.scaled(16, 16)
    sr = sg = sb = sa = 0
    for y in range(small.height()):
        for x in range(small.width()):
            c = small.pixelColor(x, y)
            a = c.alpha()
            sr += c.red() * a
            sg += c.green() * a
            sb += c.blue() * a
            sa += a
    if sa == 0:
        return False
    avg = (sr / sa, sg / sa, sb / sa)
    d = max(abs(avg[i] - declared_rgb[i]) for i in range(3))
    return d > 24.0




def _tile_size(width, height):
    """The texture's physical tile as ``(sw, sh)`` in metres, from a
    material's stored applied size.

    A file need not carry a usable one. ``openskp.create`` writes a fixed
    1-inch width and a SENTINEL for the height, which decodes as a denormal
    around 1e-231 — and the UV reconstruction divides by it, so every
    coordinate came out infinite and the mapping was lost. Anything that is
    not a sane positive size reads as "not specified": fall back to the other
    axis, or to the one-metre default this importer has always used when a
    material carried no size at all.
    """
    def _sane(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        # A tile below a micron or above a kilometre is not a size anyone
        # meant; a denormal sentinel lands far outside both.
        return v if 1e-6 < v < 1e5 else None

    w, h = _sane(width), _sane(height)
    if w is None and h is None:
        w = h = 1.0 / _INCH
    elif w is None:
        w = h
    elif h is None:
        h = w
    return w * _INCH, h * _INCH


#: Characters no file name may hold on Windows, the strictest system.
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{i}" for i in range(1, 10)),
                   *(f"LPT{i}" for i in range(1, 10))}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
                   ".tga", ".gif", ".webp"}


def _image_suffix(data) -> str:
    """The file suffix the image bytes ``data`` call for, or ``""``."""
    head = bytes(data[:12]) if data else b""
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head.startswith(b"\xff\xd8"):
        return ".jpg"
    if head.startswith(b"BM"):
        return ".bmp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    return ""


def _texture_file_name(filename, data) -> str:
    """A file name every system accepts for a material's texture image, or
    ``""`` when the file gives none.

    The .skp keeps the name the author's image had, which may be a whole
    path ("C:\\Users\\...\\toro.png") or, for a Live Component, a 3D
    Warehouse URL whose last part is ``image?download=true``: Windows
    refuses the «?», and the texture was then lost. Only the last part
    is kept, the characters Windows forbids become «-», trailing dots and
    spaces go, a reserved name (CON, NUL…) gets a «_», and a name with no
    image suffix gets the one its bytes call for, so the exporters that go
    by the suffix (glTF's MIME type) read it right."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD_NAME_CHARS.sub("-", name).strip().rstrip(". ")
    if not name:
        return ""
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = "_" + name
    if Path(name).suffix.lower() not in _IMAGE_SUFFIXES:
        name += _image_suffix(data)
    if len(name) > 150:             # keep the suffix when cutting it short
        suffix = Path(name).suffix
        name = name[:150 - len(suffix)].rstrip(". ") + suffix
    return name


# Texture files this session wrote or read whole, by path: their size,
# their time stamp and the hash of their bytes. Reopening a model then
# finds its pictures without reading each one back — the parse runs on a
# worker thread, and every read there waited on the window's thread
# (+0.4 s on a model with 16 textures, 18-12).
_SEEN_TEXTURES: dict = {}


def _remember(path, data) -> None:
    """``data`` was just written to ``path``."""
    try:
        st = path.stat()
        _SEEN_TEXTURES[str(path)] = (st.st_size, st.st_mtime_ns,
                                     hash(bytes(data)))
    except OSError:
        _SEEN_TEXTURES.pop(str(path), None)


def _holds(path, data) -> bool:
    """Whether the file at ``path`` holds exactly ``data``; the size is
    checked first, so a file of another size is not read, and a file this
    session already read or wrote, unchanged since, is not read again."""
    try:
        st = path.stat()
        if st.st_size != len(data):
            return False
        seen = _SEEN_TEXTURES.get(str(path))
        if seen is not None and seen[:2] == (st.st_size, st.st_mtime_ns):
            return seen[2] == hash(bytes(data))
        same = path.read_bytes() == data
        if same:
            _SEEN_TEXTURES[str(path)] = (st.st_size, st.st_mtime_ns,
                                         hash(bytes(data)))
        return same
    except OSError:
        return False


def _material_attrs(model, skp_path):
    """Map ``material_id`` → IngeTrazo ``Face.attrs`` dict.

    A textured material (``Material.texture``, our upstream PR openskp#4)
    becomes ``{"texture": {"path", "sw", "sh"}}`` — image bytes written once
    to :func:`_texture_dir`, tile size converted inches → metres (defaulting
    to 1 m when the file omits it). A plain material becomes
    ``{"color": [r, g, b]}`` in 0..1 (PR openskp#3). Empty when the installed
    OpenSKP predates the joins.

    Since the material registry (core.materials) each entry also carries
    ``"mat"``: the .skp material NAME — "Concreto visto" stops
    dissolving into an anonymous colour at the border. Returns
    ``(attrs, materials)`` where *materials* is the registry payload
    (one dict per named material, `.igz`-shaped)."""
    attrs: dict = {}
    tex_dir = None
    for mid, mat in (getattr(model, "materials_by_id", None) or {}).items():
        tex = getattr(mat, "texture", None)
        if tex is not None and getattr(tex, "data", None):
            if tex_dir is None:
                tex_dir = _texture_dir(skp_path)
            # A .skp often stores the author's FULL original path as the
            # texture filename ("C:\Users\...\toro.png", "P:/Proyectos
            # /.../x.png") — reduce to a safe basename or the image
            # lands in nonexistent subdirectories (or an unwritable name on
            # Windows). On a basename collision with different bytes, prefix
            # the material id.
            data = tex.data
            safe = _texture_file_name(tex.filename, data)
            if getattr(mat, "colorized", False) and \
                    _needs_tint(data, getattr(mat, "color", None)):
                # Colourized copy ("[Name]1"): the stored image is SHARED
                # with the source material — re-tint it toward the material
                # colour (the .skp shift/tint) and keep it under its own
                # name so the base texture stays untouched. The _needs_tint
                # guard skips materials whose declared colour already IS the
                # image average (the legacy colourized flag is greedy —
                # e.g. geolocation snapshots would go greyscale otherwise).
                data = _cached_colorize(
                    data, getattr(mat, "color", (128, 128, 128)),
                    getattr(mat, "colorize_type", 0))
                safe = f"{mid}_{safe or 'material.png'}"
            img = tex_dir / (safe or f"material_{mid}.png")
            try:
                # Another material's picture under the same name — two
                # Live Components both call theirs "image?download=true" —
                # moves this one to an id-prefixed name. Compared by
                # content, not size: two pictures of one size are not one.
                # Each file is read at most once: reopening a model found
                # every texture on disk and read it twice (18-12).
                same = _holds(img, data)
                if not same and img.exists():
                    img = tex_dir / f"{mid}_{img.name}"
                    same = _holds(img, data)
                if not same:
                    img.write_bytes(data)
                    _remember(img, data)
            except OSError:
                img = None
            if img is not None:
                sw, sh = _tile_size(getattr(tex, "width", None),
                                    getattr(tex, "height", None))
                entry = {"texture": {"path": str(img), "sw": sw, "sh": sh}}
                op = getattr(mat, "transparency", 1.0)
                if op < 0.999:
                    entry["opacity"] = float(op)
                attrs[mid] = entry
                continue
        color = getattr(mat, "color", None)
        if color is not None and len(color) >= 3:
            entry = {"color": [color[0] / 255.0, color[1] / 255.0,
                               color[2] / 255.0]}
            op = getattr(mat, "transparency", 1.0)
            if op < 0.999:
                entry["opacity"] = float(op)
            attrs[mid] = entry

    # Registry: give every named entry its identity. register() dedups —
    # two .skp materials with the same name and the same recipe merge;
    # same name with a different recipe gets "name (2)" so neither silently
    # repaints the other's faces. The final name lands in the shared entry
    # dict, so every face built from it carries attrs["mat"] for free.
    from core.materials import Material, register
    registry: dict = {}
    for mid, mat in (getattr(model, "materials_by_id", None) or {}).items():
        entry = attrs.get(mid)
        name = getattr(mat, "name", "") or ""
        if entry is None or not name.strip():
            continue
        color = entry.get("color")
        final = register(registry, Material(
            name=name.strip(),
            color=tuple(color) if color is not None else None,
            texture=dict(entry["texture"]) if entry.get("texture") else None,
            opacity=entry.get("opacity"),
        ))
        entry["mat"] = final
    return attrs, [m.to_dict() for m in registry.values()]


def _face_attrs(face, attr_map, inherited=None):
    """IngeTrazo ``Face.attrs`` for an OpenSKP face, or ``None``.

    A face with no material of its own inherits ``inherited`` — the material
    painted on the nearest enclosing instance (the .skp "paint the
    component" rule; ``Instance.material_id``, our upstream PR openskp#5)."""
    mid = getattr(face, "material_id", None)
    if mid is None:
        mid = inherited
    return attr_map.get(mid) if mid is not None else None


# The .skp format's canonical in-plane axes for a face normal — the basis its
# per-face texture mapping is expressed in. Lives in core.texture now, as the
# one recipe the renderer and every exporter share; this module was where it
# was first calibrated (the controlled textura.skp) and keeps the short name.
_plane_basis = projection_basis


def _positioned_uvs(face, raw_ring, tex, matrix=None, projected=False):
    """Per-vertex UVs for a face whose texture was positioned / photo-fitted
    (``Face.uv_transform``, our upstream PR openskp#6), or ``None``.

    The stored 3×3 row-major matrix maps texture space → face plane; the UV
    of a local point ``p`` (INCHES) is ``[p·xr, p·yr, 1] @ inv(M)``, then
    ``/q`` and ``/tile`` — the recipe calibrated against SDK ground truth
    (exact for rotated and 4-pin distorted mappings alike). ``matrix``
    overrides the face's front transform (e.g. ``uv_transform_back`` when
    rendering a back-painted face)."""
    mat = matrix if matrix is not None else getattr(face, "uv_transform", None)
    if mat is None or len(mat) != 9:
        return None
    tw = (tex.get("sw", 0.0) or 0.0) / _INCH   # tile back to inches
    th = (tex.get("sh", 0.0) or 0.0) / _INCH
    if tw <= 0 or th <= 0:
        return None
    m = [list(mat[0:3]), list(mat[3:6]), list(mat[6:9])]
    # Invert the 3×3 (adjugate / determinant).
    det = (m[0][0]*(m[1][1]*m[2][2]-m[1][2]*m[2][1])
           - m[0][1]*(m[1][0]*m[2][2]-m[1][2]*m[2][0])
           + m[0][2]*(m[1][0]*m[2][1]-m[1][1]*m[2][0]))
    if abs(det) < 1e-15:
        return None
    inv = [[(m[1][1]*m[2][2]-m[1][2]*m[2][1])/det,
            (m[0][2]*m[2][1]-m[0][1]*m[2][2])/det,
            (m[0][1]*m[1][2]-m[0][2]*m[1][1])/det],
           [(m[1][2]*m[2][0]-m[1][0]*m[2][2])/det,
            (m[0][0]*m[2][2]-m[0][2]*m[2][0])/det,
            (m[0][2]*m[1][0]-m[0][0]*m[1][2])/det],
           [(m[1][0]*m[2][1]-m[1][1]*m[2][0])/det,
            (m[0][1]*m[2][0]-m[0][0]*m[2][1])/det,
            (m[0][0]*m[1][1]-m[0][1]*m[1][0])/det]]
    if projected:
        # PROJECTED texture (Add Location terrain drape): the mapping runs
        # in the projection plane — plan XY for the vertical drape — so
        # every face of the terrain samples one continuous image regardless
        # of its tilt. (Non-vertical projection axes are not decoded yet.)
        xr = yr = None
    else:
        xr, yr = _plane_basis(face.normal or (0.0, 0.0, 1.0))
    uvs = []
    for x, y, z in raw_ring:                    # local INCHES
        if projected:
            x2, y2 = x, y
        else:
            x2 = x * xr[0] + y * xr[1] + z * xr[2]
            y2 = x * yr[0] + y * yr[1] + z * yr[2]
        # row-vector: uvq = [x2, y2, 1] @ inv
        u = x2*inv[0][0] + y2*inv[1][0] + inv[2][0]
        v = x2*inv[0][1] + y2*inv[1][1] + inv[2][1]
        q = x2*inv[0][2] + y2*inv[1][2] + inv[2][2]
        if abs(q) < 1e-12:
            return None
        uvs.append((u/q/tw, v/q/th))
    return uvs


def _defn_geom(defn):
    """The definition's face geometry, flattened once and cached: a
    ``(P, 3)`` float64 array of every resolved ring corner in LOCAL METRES,
    the same corners as INCH tuples (the frame the UV math runs in), and
    per-face ``(face, outer_start, outer_end, [(hole_start, hole_end), …])``
    metadata. An instanced component pays the ring resolution once; each
    placement is then a single matrix multiply over the whole array instead
    of a QVector3D construction + map per corner."""
    geom = getattr(defn, "_geom", None)
    if geom is not None:
        return geom
    import numpy as np
    flat: list = []
    meta: list = []
    n = 0
    for face in defn.faces.values():
        loops = getattr(face, "loops", None)
        if not loops:
            continue
        raw = _ring_raw(defn, loops[0])
        if not raw or len(raw) < 3:
            continue
        s0 = n
        flat.extend(raw)
        n += len(raw)
        s1 = n
        hs = []
        for lp in loops[1:]:
            h = _ring_raw(defn, lp)
            if h and len(h) >= 3:
                hs.append((n, n + len(h)))
                flat.extend(h)
                n += len(h)
        meta.append((face, s0, s1, hs))
    pos_m = np.asarray(flat, dtype=np.float64).reshape(-1, 3) * _INCH
    geom = (pos_m, flat, meta)
    # Estimate Python tuple/list metadata conservatively without traversing
    # every coordinate again. Float objects themselves belong to the source.
    size = pos_m.nbytes + 96 * len(flat) + 256 * len(meta)
    size += 128 * sum(len(item[3]) for item in meta)
    _remember_geometry(defn, "_geom", geom, size)
    return geom


def _world_points(pos_m, xform):
    """``pos_m`` (local metres) transformed by the QMatrix4x4 ``xform``, as a
    sequence of ``[x, y, z]`` rows. Float32-quantized so the payload carries the
    same values a ``Vertex`` will store — welding and soft-edge matching key
    on those."""
    import numpy as np
    if xform.isIdentity():
        world = pos_m
    else:
        m = np.array(xform.data(), dtype=np.float64).reshape(4, 4, order="F")
        world = pos_m @ m[:3, :3].T + m[:3, 3]
    return _PointRows(world.astype(np.float32))


def _face_entry(face, wl, raw_l, s0, s1, holes_sl, attr_map,
                inherited=None, layer=None, mirrored=False):
    """One payload face ``(outer, holes, attrs)`` for ``face``, its corners
    already transformed in ``wl`` (see :func:`_world_points`; ``raw_l`` keeps
    the same corners in local inches for the UV math). Bakes a positioned /
    photo-fitted texture's exact per-face UVs (``Face.uv_transform``,
    upstream PR openskp#6) into a world→UV affine — the ``"uvw"``
    IngeTrazo's renderer and exporters already consume. Exact for triangles;
    a per-face affine fit of the projective map otherwise.

    ``layer`` is the .skp layer (tag) of the nearest enclosing tagged
    instance — a face with no tag of its own carries it, so hiding the tag's
    layer in IngeTrazo hides what the file marks as hidden.

    ``mirrored`` says the corners in ``wl`` went through a placement with a
    negative determinant (a component scaled by -1, #1045): that reverses the
    winding, so the rings are walked backwards to keep the front where the
    file has it."""
    raw = raw_l[s0:s1]
    outer = wl[s0:s1]
    if mirrored:
        raw = raw[::-1]
        outer = outer[::-1]
    # Material precedence (the .skp rule): the face's OWN material wins —
    # front side first, then back side (flipping the face so the painted
    # side fronts, what "Reverse Faces + paint" produces) — and only a face
    # with no material of its own inherits the enclosing instance's paint.
    # (An instance-painted group whose faces carry their own back materials —
    # e.g. a bullring painted blue as a group but with grey/red faces —
    # must show the faces' colours, not the blue.)
    uv_mat = getattr(face, "uv_transform", None)
    flipped = False
    mid = getattr(face, "material_id", None)
    attrs = attr_map.get(mid) if mid is not None else None
    if attrs is None:
        battrs = attr_map.get(getattr(face, "back_material_id", None))
        if battrs is not None:
            attrs = battrs
            uv_mat = getattr(face, "uv_transform_back", None)
            raw = raw[::-1]
            outer = outer[::-1]
            flipped = True
        elif inherited is not None:
            attrs = attr_map.get(inherited)
    holes = []
    for ha, hb in holes_sl:
        h = wl[ha:hb]
        if flipped != mirrored:
            h = h[::-1]
        holes.append(h)
    def _bake_uvs(entry, uv_matrix, projected=False):
        """Return ``entry`` with the texture's per-face ``uvw`` baked in."""
        if not entry or "texture" not in entry:
            return entry
        if uv_matrix is not None:
            uvs = _positioned_uvs(face, raw, entry["texture"], matrix=uv_matrix,
                                  projected=projected)
        else:
            # The .skp DEFAULT mapping runs in the face's LOCAL frame:
            # u = (p·xr)/tile, plane basis from the local normal (the recipe
            # calibrated with the controlled textura.skp). Baking it per face
            # keeps every slat of a component sampling the same patch — a
            # world-space projection would give each slat (and each copy) a
            # different slice of the tile.
            tex = entry["texture"]
            tw = (tex.get("sw", 0.0) or 0.0) / _INCH
            th = (tex.get("sh", 0.0) or 0.0) / _INCH
            uvs = None
            if tw > 0 and th > 0:
                xr, yr = _plane_basis(face.normal or (0.0, 0.0, 1.0))
                uvs = [((x * xr[0] + y * xr[1] + z * xr[2]) / tw,
                        (x * yr[0] + y * yr[1] + z * yr[2]) / th)
                       for x, y, z in raw]
        if uvs is not None:
            uvw = fit_uv_affine(outer, uvs)
            if uvw is not None:
                tex = {**entry["texture"], "uvw": uvw}
                if uv_matrix is None:
                    # The .skp DEFAULT projection: the file carries no
                    # per-face record for it, the material's applied size IS
                    # the mapping. Marked so the exporter writes it back the
                    # same way instead of pinning an explicit one.
                    tex["planar"] = True
                return {**entry, "texture": tex}
        return entry

    front_src = attrs
    # projected = the format's per-side flag (legacy path) OR the geometric
    # detection pre-pass (_mark_projected_faces, needed on the VFF path where
    # the flag is absent).
    uv_proj = (getattr(face, "uv_projected_back", False) if flipped
               else getattr(face, "uv_projected", False)) \
        or getattr(face, "_projected", False)
    attrs = _bake_uvs(attrs, uv_mat, uv_proj)
    # A .skp paints each side on its own. A back painted DIFFERENTLY
    # (front green wall, back roof tiles — possibly via instance
    # inheritance on the unpainted side) travels as its own material in
    # attrs["back"]; a back painted the SAME as the front is a two-sided
    # face (``back = True``); a back left unpainted is absent and shows the
    # style's default back colour, as the file intends. Flipped
    # faces already front their painted side, so their back is the default.
    if not flipped:
        back_src = attr_map.get(getattr(face, "back_material_id", None))
        if back_src is None and inherited is not None:
            back_src = attr_map.get(inherited)
        if back_src is not None:
            base = dict(attrs) if attrs else {}
            if back_src is front_src:
                base["back"] = True
            else:
                base["back"] = _bake_uvs(
                    back_src, getattr(face, "uv_transform_back", None),
                    getattr(face, "uv_projected_back", False))
            attrs = base
    lay = getattr(face, "layer", "") or layer
    if lay:
        attrs = {**(attrs or {}), "layer": lay}
    return (outer, holes, attrs)


def _image_has_cutout(path) -> bool:
    """See :func:`core.texture.image_has_cutout` — one test for the import,
    the renderer's back-side rule and the exporter."""
    from core.texture import image_has_cutout
    return image_has_cutout(path)


def _image_quad_faces(child, placed, attr_map, inherited):
    """Payload faces for an Image entity's quad, with whole-picture UVs.

    An image quad always shows the whole picture once, so per-vertex UV =
    the vertex's normalised position on the LOCAL quad, baked as an exact
    world→UV affine (the default planar projection would sample in world
    space, after the placement rotation/scale — wrong region entirely)."""
    raws = [(_ring_raw(child, f.loops[0]) if getattr(f, "loops", None)
             else None, f) for f in child.faces.values()]
    pts = [p for raw, _f in raws if raw for p in raw]
    if not pts:
        return []
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    wspan = (x1 - x0) or 1.0
    hspan = (y1 - y0) or 1.0
    faces = []
    for raw, face in raws:
        if not raw or len(raw) < 3:
            continue
        outer = [placed.map(QVector3D(x * _INCH, y * _INCH, z * _INCH))
                 for x, y, z in raw]
        attrs = _face_attrs(face, attr_map, inherited)
        if attrs and "texture" in attrs:
            uvs = [((x - x0) / wspan, (y - y0) / hspan) for x, y, _z in raw]
            uvw = fit_uv_affine(outer, uvs)
            if uvw is not None:
                attrs = {**attrs, "texture": {**attrs["texture"], "uvw": uvw}}
        faces.append((outer, [], attrs))
    return faces


def _image_part_faces(child, placed, attr_map, inherited, layer):
    """:func:`_image_quad_faces` for an image that stays part of the group
    or prototype holding it, on the tag of the nearest tagged placement
    above it there (``layer``) like the faces flattened beside it."""
    return _faces_on_layer(
        _image_quad_faces(child, placed, attr_map, inherited), layer)


def _faces_on_layer(faces, layer):
    """Payload ``faces`` with the tag ``layer`` on each, when there is one."""
    if layer:
        faces = [(outer, holes, {**(attrs or {}), "layer": layer})
                 for outer, holes, attrs in faces]
    return faces


def _image_texture(faces):
    """The picture file of an image's payload ``faces``, or ``None``."""
    return next((a["texture"]["path"] for _o, _h, a in faces
                 if a and "texture" in a), None)


def _image_picture(child, attr_map, inherited):
    """The picture file of the Image entity ``child``, read off its
    materials alone: what :func:`_image_texture` finds on its faces, with
    no quad built to ask."""
    for face in child.faces.values():
        attrs = _face_attrs(face, attr_map, inherited)
        if attrs and "texture" in attrs:
            return attrs["texture"]["path"]
    return None


# How close an image may lie to a face and still count as stuck on it: the
# logos of #429 sit 0–1.5 mm off their faces, the plaza's free-standing bull
# and statue 8 m and 19 cm from anything parallel.
_GLUE_TOL = 0.01


def _face_boxes(defn):
    """Per-face local bounding boxes of ``defn`` (metres), cached: ``(lo,
    hi)`` arrays of shape ``(F, 3)`` in the order of ``_defn_geom``'s
    metadata. Holes lie inside their outer ring, so a face's corners — holes
    included — are one contiguous run and one ``reduceat`` boxes them all."""
    boxes = getattr(defn, "_face_boxes", None)
    if boxes is not None:
        return boxes
    import numpy as np
    pos_m, _raw, meta = _defn_geom(defn)
    if not meta:
        boxes = (np.empty((0, 3)), np.empty((0, 3)))
    else:
        starts = np.fromiter((m[1] for m in meta), dtype=np.intp,
                             count=len(meta))
        boxes = (np.minimum.reduceat(pos_m, starts, axis=0),
                 np.maximum.reduceat(pos_m, starts, axis=0))
    _remember_geometry(defn, "_face_boxes", boxes,
                       sum(array.nbytes for array in boxes))
    return boxes


def _image_geometry_bounds(defn):
    """A conservative local box, without resolving any face rings.

    Every resolved ring corner comes from this vertex table. Unused vertices
    can only enlarge the box. Invalid/non-finite unused coordinates must not
    reject valid faces: in that case leave the existing face test in charge.
    The caller caches only six floats per definition for this image query.
    """
    import numpy as np

    vertices = getattr(defn, "vertices", {})
    if not vertices or not getattr(defn, "faces", None):
        return None
    try:
        points = np.fromiter(
            (c for v in vertices.values() for c in (v.x, v.y, v.z)),
            dtype=np.float64, count=3 * len(vertices)).reshape(-1, 3)
        points *= _INCH
        lo, hi = points.min(axis=0), points.max(axis=0)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    if not (np.isfinite(lo).all() and np.isfinite(hi).all()):
        return None
    return lo, hi


def _placed_boxes(defn, by_id, cache, stack=frozenset()):
    """What ``defn`` places, boxed: ``(children, lo, hi)`` — the placements
    :func:`_rests_on_a_face` walks, as ``(definition, matrix)``, and each
    one's whole subtree in ``defn``'s own frame. Built once per definition:
    a file with thousands of cut-out images asks for each of them."""
    import numpy as np
    key = id(defn)
    if key in cache:
        return cache[key]
    inner = stack | {key}
    children, los, his = [], [], []
    for ins in getattr(defn, "instances", ()):
        child = by_id.get(getattr(ins, "ref_idx", None))
        if child is None or getattr(child, "is_image", False) or \
                getattr(child, "always_faces_camera", False):
            continue
        cm = np.array(_matrix(ins.matrix).data(),
                      dtype=np.float64).reshape(4, 4, order="F")
        lo, hi = np.full(3, -np.inf), np.full(3, np.inf)    # unknown: walked
        if id(child) not in inner and len(inner) <= _MAX_DEPTH:
            box = _subtree_box(child, by_id, cache, inner)
            if box is None:                 # nothing below: never walked
                continue
            if np.isfinite(box).all() and np.isfinite(cm).all():
                blo, bhi = box
                corners = np.array([[x, y, z] for x in (blo[0], bhi[0])
                                    for y in (blo[1], bhi[1])
                                    for z in (blo[2], bhi[2])])
                corners = corners @ cm[:3, :3].T + cm[:3, 3]
                lo, hi = corners.min(axis=0), corners.max(axis=0)
        children.append((child, cm))
        los.append(lo)
        his.append(hi)
    found = (children, np.array(los).reshape(-1, 3),
             np.array(his).reshape(-1, 3))
    cache[key] = found
    return found


def _subtree_box(defn, by_id, cache, stack):
    """``(lo, hi)`` of ``defn``'s faces and all it places, in its own frame;
    ``None`` with no face at all, infinite when it cannot be told."""
    import numpy as np
    key = ("box", id(defn))
    if key in cache:
        return cache[key]
    _children, los, his = _placed_boxes(defn, by_id, cache, stack)
    if getattr(defn, "faces", None):
        own = _image_geometry_bounds(defn)
        if own is None:
            own = (np.full(3, -np.inf), np.full(3, np.inf))
        los, his = np.vstack([los, own[0]]), np.vstack([his, own[1]])
    box = (los.min(axis=0), his.max(axis=0)) if len(los) else None
    cache[key] = box
    return box


def _rests_on_a_face(roots, by_id, quad, cache=None) -> bool:
    """Whether the image quad ``quad`` (world ``QVector3D`` corners) lies ON
    a face of the model: parallel to it, within ``_GLUE_TOL``, with its
    centre over the face. That is a logo or a sign stuck to a surface, which
    must stay put (#429); a cut-out standing free — the plaza's bull and
    statue — is the one turned to face the camera.

    Walks the placement tree in NumPy: each definition's face boxes are
    tested against the image centre in that definition's own frame, and only
    the few faces whose box holds it get the exact plane test. A placement
    whose whole subtree lies elsewhere is not entered (``cache``, shared by
    the images of one file, keeps those boxes)."""
    import numpy as np
    if cache is None:
        cache = {}
    q = np.array([[p.x(), p.y(), p.z()] for p in quad], dtype=np.float64)
    if len(q) < 3:
        return False
    centre = q.mean(axis=0)
    n = np.zeros(3)
    for i in range(len(q)):
        n += np.cross(q[i], q[(i + 1) % len(q)])
    if np.linalg.norm(n) < 1e-12:
        return False
    n /= np.linalg.norm(n)

    def on_face(world):
        fn = np.zeros(3)
        for i in range(len(world)):
            fn += np.cross(world[i], world[(i + 1) % len(world)])
        ln = np.linalg.norm(fn)
        if ln < 1e-12:
            return False
        fn /= ln
        if abs(abs(fn @ n) - 1.0) > 1e-3:
            return False
        if abs((centre - world[0]) @ fn) > _GLUE_TOL:
            return False
        # The centre over the face: even-odd in the face's own plane.
        a = np.cross(fn, [1.0, 0.0, 0.0] if abs(fn[0]) < 0.9
                     else [0.0, 1.0, 0.0])
        a /= np.linalg.norm(a)
        b = np.cross(fn, a)
        uv = np.stack([(world - centre) @ a, (world - centre) @ b], axis=1)
        inside = False
        for i in range(len(uv)):
            (x0, y0), (x1, y1) = uv[i], uv[i - 1]
            if (y0 > 0) != (y1 > 0) and 0 < x0 + (x1 - x0) * (-y0) / (y1 - y0):
                inside = not inside
        return inside

    def walk(defn, m, depth, stack):
        if depth > _MAX_DEPTH or id(defn) in stack:
            return False
        stack = stack | {id(defn)}
        # In ``cache``, shared by every image of the file: kept per image,
        # each image read every vertex of every definition it walked again
        # (VIVIENDA MULTIFAMILIAR.skp, 05-12: past 10 minutes).
        key = ("gbounds", id(defn))
        if key not in cache:
            cache[key] = _image_geometry_bounds(defn)
        box = cache[key]
        test_faces = True
        if box is not None:
            try:
                inv = np.linalg.inv(m)
            except np.linalg.LinAlgError:
                # Preserve the old behavior for singular placements: an empty
                # resolved mesh need not invert, a nonempty one still raises.
                pass
            else:
                c = inv[:3, :3] @ centre + inv[:3, 3]
                s = min(np.linalg.norm(m[:3, :3], axis=0).min(), 1.0) or 1.0
                tol = _GLUE_TOL / s
                lo, hi = box
                test_faces = bool(np.all((lo - tol <= c) & (c <= hi + tol)))
        if test_faces:
            lo, hi = _face_boxes(defn)
            if len(lo):
                inv = np.linalg.inv(m)
                c = inv[:3, :3] @ centre + inv[:3, 3]
                # The tolerance in this frame: a scaled-down copy needs more.
                s = min(np.linalg.norm(m[:3, :3], axis=0).min(), 1.0) or 1.0
                tol = _GLUE_TOL / s
                hit = np.nonzero(np.all((lo - tol <= c) & (c <= hi + tol),
                                        axis=1))[0]
                if len(hit):
                    pos_m, _raw, meta = _defn_geom(defn)
                    for k in hit:
                        _f, s0, s1, _hs = meta[k]
                        world = pos_m[s0:s1] @ m[:3, :3].T + m[:3, 3]
                        if on_face(world):
                            return True
        children, los, his = _placed_boxes(defn, by_id, cache)
        if not children:
            return False
        near = range(len(children))
        try:
            inv = np.linalg.inv(m)
            # A face that holds the centre is within _GLUE_TOL of it in the
            # world; the smallest stretch of ``m`` says how far that is here.
            # Doubled, with a float's worth of slack for far-off coordinates.
            tol = 2 * _GLUE_TOL / np.linalg.svd(
                m[:3, :3], compute_uv=False).min()
        except (np.linalg.LinAlgError, ZeroDivisionError):
            pass
        else:
            c = inv[:3, :3] @ centre + inv[:3, 3]
            tol += 1e-5 * np.abs(c).max()
            if np.isfinite(c).all() and np.isfinite(tol):
                near = np.nonzero(np.all(
                    (los - tol <= c) & (c <= his + tol), axis=1))[0]
        for k in near:
            child, cm = children[k]
            if walk(child, m @ cm, depth + 1, stack):
                return True
        return False

    return any(walk(r, np.eye(4), 0, frozenset()) for r in roots)



def _image_use_key(child, placed, inherited):
    import struct
    return id(child), struct.pack("=16f", *placed.data()), inherited


class _OutOfBudget(Exception):
    """The image attachment tests ran out of time (_IMAGE_TEST_BUDGET_S)."""


#: More images than this in one file, and those that stay put share one
#: group per name and tag instead of a group each. The same count of
#: pictures kept as objects INSIDE what holds them (see ``_adapt``), and
#: they all melt into its faces instead.
_IMAGE_GROUPS_MAX = 5000

#: A group or component holding more pictures than this keeps them as its
#: faces, not as objects inside it: by then they are a surface made of
#: pictures (a hedge of leaves, a mosaic), not things to pick one by one,
#: and an object each is what filled the memory in the files above.
_IMAGE_CHILDREN_MAX = 500

#: Seconds the cut-out images of one file may spend finding whether they
#: rest on a face; the rest stay put, as plain images.
_IMAGE_TEST_BUDGET_S = 5.0


def _image_billboard_flags(roots, by_id, attr_map, proto_ids):
    """Finish image attachment tests before an owned model loses geometry.

    Called only after FlatGeometry proves the reachable graph is acyclic and
    within the census depth limit. Follow the same world matrix/material chain
    as _collect and, through a prototype, as _expand_images: the keys are the
    exact matrices the image step composes, once per placement. Face-camera
    subtrees flatten their own images and never run these attachment tests.
    Only the booleans survive, not the source model or derived face geometry.
    """
    import time
    flags = {}
    boxes: dict = {}
    has_image: dict = {}
    deadline = [time.perf_counter() + _IMAGE_TEST_BUDGET_S]

    def holds_image(definition):
        """Whether anything below ``definition`` is tested: most prototypes
        hold no image, and their placements need no walking."""
        oid = id(definition)
        if oid not in has_image:
            has_image[oid] = False
            has_image[oid] = any(
                getattr(child, "is_image", False)
                or (not getattr(child, "always_faces_camera", False)
                    and holds_image(child))
                for ins in getattr(definition, "instances", ())
                if (child := by_id.get(getattr(ins, "ref_idx", None))) is not None)
        return has_image[oid]

    def walk(definition, xform, inherited, world=None, top=False):
        for ins in getattr(definition, "instances", ()):
            child = by_id.get(getattr(ins, "ref_idx", None))
            if child is None:
                continue
            matrix = _matrix(ins.matrix)
            placed = matrix if top else xform * matrix
            material = getattr(ins, "material_id", None)
            inh = material if top else material or inherited
            if getattr(child, "is_image", False):
                seen = placed if world is None else world * placed
                key = _image_use_key(child, seen, inh)
                if key not in flags and time.perf_counter() > deadline[0]:
                    # Past the budget an image is not tested: it stays where
                    # it is, as a plain image (VIVIENDA MULTIFAMILIAR.skp,
                    # 05-12: 829 487 placements of two images, one walk of
                    # the model each, never opened). Nor is the rest of the
                    # tree walked: a missing flag reads as False.
                    raise _OutOfBudget
                if key not in flags:
                    faces = _image_quad_faces(child, seen, attr_map, inh)
                    tex = _image_texture(faces)
                    flags[key] = bool(tex and _image_has_cutout(tex)
                                      and not _rests_on_a_face(
                                          roots, by_id, faces[0][0], boxes))
            elif getattr(child, "always_faces_camera", False) \
                    or not holds_image(child):
                continue
            elif getattr(child, "id", None) in proto_ids:
                walk(child, QMatrix4x4(), inh,
                     placed if world is None else world * placed)
            else:
                walk(child, placed, inh, world)

    try:
        for root in roots:
            walk(root, QMatrix4x4(), None, top=True)
    except _OutOfBudget:
        pass
    return flags

def _soft_edge_segments(defn, xform, out) -> None:
    """Append the transformed endpoint pairs of ``defn``'s soft/smooth/
    hidden edges to ``out`` — the file's own edge-display flags, used by
    ``apply_payload`` instead of angle-based softening.

    The flagged endpoints (local metres) are cached on the definition as one
    array — an instanced component pays the edge filter once, and each
    placement is a single matrix multiply (float32-quantized like the face
    corners, so the soft keys match the welded vertex positions)."""
    import numpy as np
    arr = getattr(defn, "_soft_arr", None)
    if arr is None:
        pairs = []
        for e in getattr(defn, "edges", {}).values():
            if not (getattr(e, "soft", False) or getattr(e, "smooth", False)
                    or getattr(e, "hidden", False)):
                continue
            va = defn.vertices.get(e.v1_id)
            vb = defn.vertices.get(e.v2_id)
            if va is None or vb is None:
                continue
            pairs.append((va.x, va.y, va.z))
            pairs.append((vb.x, vb.y, vb.z))
        arr = np.asarray(pairs, dtype=np.float64).reshape(-1, 3) * _INCH
        _remember_geometry(defn, "_soft_arr", arr, arr.nbytes)
    if not len(arr):
        return
    if isinstance(out, SoftSegments):
        # Same arithmetic and final quantization as _world_points, without
        # expanding the endpoint array into millions of Python floats.
        if xform.isIdentity():
            world = arr
        else:
            m = np.array(xform.data(), dtype=np.float64).reshape(4, 4, order="F")
            world = arr @ m[:3, :3].T + m[:3, 3]
        out.add(world.astype(np.float32))
        return
    wl = _world_points(arr, xform)
    for i in range(0, len(wl), 2):
        a = wl[i]
        b = wl[i + 1]
        out.append(((a[0], a[1], a[2]), (b[0], b[1], b[2])))


#: The tags the file being adapted hides, by name AND by id (an edge's
#: ``layer`` is the tag's id in a 2021+ file): see _loose_edge_segments.
_hidden_tags: frozenset = frozenset()


def _kept(ins, scene_hidden=frozenset()) -> bool:
    """Whether a nested placement must stay an object of its own instead of
    melting into what holds it: it has a tag, it is hidden itself
    (the Hide stored on the placement), or a scene hides it. A tag and a hide only work on an
    object, and once the geometry is flattened into the parent's mesh there
    is none left to work on (#1329: every hidden group came in visible)."""
    return bool(getattr(ins, "layer", "") or getattr(ins, "hidden", False)
                or (scene_hidden and getattr(ins, "id", None) in scene_hidden))


_DA = "dynamic_attributes"


def _json_safe(value):
    """``value`` as something the .igz (JSON) keeps: tuples become lists,
    non-finite floats and unknown objects become strings."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _dynamic_attrs(entity) -> dict:
    """The ``dynamic_attributes`` dictionary of an instance, definition or
    model, JSON-safe ({} when it has none)."""
    dicts = getattr(entity, "attribute_dictionaries", None) or {}
    da = dicts.get(_DA) if isinstance(dicts, dict) else None
    return _json_safe(da) if da else {}


def _dynamic_components(model, by_id, roots):
    """What the file keeps of its Dynamic Components, for the
    prototypes and placements that carry them.

    Returns ``(definitions, instances, model_da)``: ``definitions`` maps a
    definition id to the part's own record (its dictionary holds the
    attributes, formulas and options, in inches), ``instances`` maps an
    instance's entity id to its current values, and ``model_da`` is the
    model's own dictionary (a component saved as a file keeps its top-level
    attributes there). Empty when the file has none, which is almost
    always."""
    definitions: dict = {}
    for did, d in by_id.items():
        da = _dynamic_attrs(d)
        if da and did is not None:
            definitions[did] = {
                "definition": getattr(d, "name", "") or "",
                "definition_guid": getattr(d, "guid", "") or "",
                "is_group": bool(getattr(d, "is_group", False)),
                "definition_attributes": da}
    instances: dict = {}
    for owner in list(by_id.values()) + list(roots):
        for ins in getattr(owner, "instances", None) or ():
            eid = getattr(ins, "id", None)
            if eid is None or eid in instances:
                continue
            da = _dynamic_attrs(ins)
            child = by_id.get(getattr(ins, "ref_idx", None))
            if da or getattr(child, "id", None) in definitions:
                instances[eid] = {
                    "instance_guid": getattr(ins, "guid", "") or "",
                    "instance_attributes": da}
    return definitions, instances, _dynamic_attrs(model)


def _dynamic_prototypes(roots, by_id, definitions, instances, proto_ids,
                        uses) -> None:
    """Make every dynamic part a prototype, with all it holds and all that
    holds it.

    A part's attributes, formulas and options belong to its placement, and
    the formulas refer to the parts around it (parent, siblings, children):
    flattened into one mesh, a component would lose all of that. So a
    dynamic definition, every definition below it and every one above it
    (up to the top of the file) stays a nested placement."""
    if not definitions and not instances:
        return
    marked = {getattr(by_id.get(getattr(ins_, "ref_idx", None)), "id", None)
              for owner in list(by_id.values()) + list(roots)
              for ins_ in getattr(owner, "instances", None) or ()
              if getattr(ins_, "id", None) in instances}
    marked |= set(definitions)
    memo: dict = {}

    def walk(d, inside, stack) -> bool:
        key = (id(d), inside)
        if key in memo:
            return memo[key]
        if id(d) in stack:
            return False
        stack = stack | {id(d)}
        here = inside or getattr(d, "id", None) in marked
        hit = getattr(d, "id", None) in marked
        for ins in getattr(d, "instances", None) or ():
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is None:
                continue
            if getattr(ins, "id", None) in instances:
                hit = here = True
            if walk(c, here, stack):
                hit = True
        memo[key] = hit or inside
        if memo[key] and not (getattr(d, "is_image", False)
                              or getattr(d, "always_faces_camera", False)):
            proto_ids.add(d.id)
        return memo[key]

    for r in roots:
        for ins in getattr(r, "instances", None) or ():
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None:
                walk(c, getattr(ins, "id", None) in instances, frozenset())


def _put_ident(entry, ids, hidden) -> None:
    """Note :func:`_ident`'s ``(ids, hidden)`` on a payload group or child."""
    if ids:
        entry["skp_ids"] = list(ids)
    if hidden:
        entry["hidden"] = True


def _ident(ins, chain=(), hidden_above=False):
    """``(ids, hidden)`` for a placement that becomes an object.

    ``ids`` is its own entity id first, then those of the flattened
    placements around it (``chain``): when a scene hides one of those, it
    hides this object with it, as the file means, although here the object
    sits beside the mesh it came out of rather than inside it. ``hidden`` is
    the placement's own Hide, or one above it (``hidden_above``)."""
    own = getattr(ins, "id", None)
    ids = ((own,) if own is not None else ()) + tuple(chain)
    return ids, bool(hidden_above or getattr(ins, "hidden", False))


def _loose_edge_segments(defn, xform, out, tagged=False) -> None:
    """Append the transformed endpoint pairs ``(a, b)`` of ``defn``'s LOOSE
    edges — lines that bound no face — to ``out``. Hidden edges stay out,
    and so do the lines on a tag the file hides (``_hidden_tags``).

    ``tagged=True`` (IngeTrazo's own importer) also appends the face-bound
    edges that carry a tag of their own, and an edge with a tag comes as
    ``(a, b, layer)``. Without it the result is plain pairs of loose lines,
    as before 0.6.4: extensions read the file with this helper and unpack
    ``a, b`` (#1780: «Parametric components from .skp» imported nothing).
    Cached on the definition like the soft edges."""
    import numpy as np

    arr = getattr(defn, "_loose_arr", None)
    layers = getattr(defn, "_loose_layers", None)
    bound = getattr(defn, "_loose_bound", None)

    if arr is None or layers is None or bound is None:
        hidden_tags = _hidden_tags
        used = set()
        for face in getattr(defn, "faces", {}).values():
            for loop in getattr(face, "loops", None) or ():
                used.update(eid for eid, _sense in loop)

        pairs = []
        layers = []
        bound = []

        for eid, e in getattr(defn, "edges", {}).items():
            if getattr(e, "hidden", False):
                continue

            layer = getattr(e, "layer", None)

            if eid in used and not layer:
                continue

            if hidden_tags and layer in hidden_tags:
                continue

            va = defn.vertices.get(e.v1_id)
            vb = defn.vertices.get(e.v2_id)
            if va is None or vb is None:
                continue

            pairs.append((va.x, va.y, va.z))
            pairs.append((vb.x, vb.y, vb.z))
            layers.append(layer or None)
            bound.append(eid in used)

        arr = np.asarray(pairs, dtype=np.float64).reshape(-1, 3) * _INCH

        _remember_geometry(defn, "_loose_arr", arr, arr.nbytes)
        _remember_geometry(
            defn, "_loose_layers", layers,
            len(layers) * 8
        )
        _remember_geometry(defn, "_loose_bound", bound, len(bound) * 8)

    if not len(arr):
        return

    wl = _world_points(arr, xform)
    for i in range(0, len(wl), 2):
        k = i // 2
        if not tagged and k < len(bound) and bound[k]:
            continue                    # a face's edge: only for tagged=True
        a = wl[i]
        b = wl[i + 1]
        segment = ((a[0], a[1], a[2]), (b[0], b[1], b[2]))
        layer = layers[k] if tagged and k < len(layers) else None
        out.append(segment + (layer,) if layer else segment)


def _collect(defn, xform, by_id, attr_map, out, depth, stack,
             proto_ids=frozenset(), proto_uses=None, inherited=None,
             image_uses=None, edges_out=None, layer=None,
             layer_uses=None, group_layer=None, loose_out=None,
             release=None, scene_hidden=frozenset(), chain=(),
             hidden_above=False, image_stays=None) -> None:
    """Append ``(outer, holes, attrs)`` faces for ``defn`` (transformed by
    ``xform``) and, recursively, for every definition its instances place.

    ``inherited`` is the material of the nearest enclosing painted instance —
    faces with no material of their own take it (.skp inheritance).
    ``layer`` is the layer (tag) of the nearest enclosing tagged instance,
    carried onto the flattened faces the same way.
    ``group_layer`` is the layer of the group the faces land in (the caller
    puts it on that group, not on the faces). What is pulled OUT of the group
    — images, face-me components, prototype placements — takes it when
    nothing closer is tagged, so hiding the tag hides them too.

    When ``layer_uses`` is given, a nested instance that carries its OWN
    layer (tag) is NOT flattened here — it is recorded to become a separate
    group with that layer, so hiding the layer in IngeTrazo hides exactly
    what the file marks as hidden (reference-group chunks render whole groups;
    per-face layers inside them are not filtered).

    When an instance references a definition in ``proto_ids``, its geometry is
    NOT flattened here — the composed placement matrix is recorded in
    ``proto_uses[(def_id, inherited)]`` instead, so the shared prototype is
    built once per inherited material and every copy becomes an O(1) instance
    (``Group.xform``); the entry is ``(matrix, layer, instance name, ids,
    hidden)``, the last two from :func:`_ident`.

    A hidden placement, or one a scene hides (``scene_hidden``, entity ids),
    is kept like a tagged one (:func:`_kept`), and a ``layer_uses`` entry is
    ``(definition, matrix, inherited, layer, ids, hidden)``. ``chain`` and
    ``hidden_above`` describe the flattened placements the faces belong to.

    ``loose_out`` collects the loose edges (lines on no face), like
    ``edges_out`` the soft ones.

    ``image_stays(image, placement, matrix, inherited, layer, out_layer)``
    says what becomes of an Image entity found below ``defn``, and returns
    the faces it adds to ``out``. A picture belongs to what holds it, and
    moves and hides with it (#1329): as an object inside it where that can
    hold objects (a prototype), else as its faces. One that is to be an
    object — inside, or of its own as a cut-out that turns to face the
    camera must — the callback puts aside itself and returns no face for
    (``out_layer`` is the tag an object outside takes)."""
    if depth > _MAX_DEPTH or id(defn) in stack:
        return
    stack = stack | {id(defn)}
    pos_m, raw_l, meta = _defn_geom(defn)
    if meta:
        wl = _world_points(pos_m, xform)
        mirrored = xform.determinant() < 0.0
        for face, s0, s1, hs in meta:
            entry = _face_entry(face, wl, raw_l, s0, s1, hs, attr_map,
                                inherited, layer, mirrored)
            if entry is not None:
                out.append(entry)
    if edges_out is not None:
        _soft_edge_segments(defn, xform, edges_out)
    if loose_out is not None:
        _loose_edge_segments(defn, xform, loose_out, tagged=True)
    if release is not None:
        release(defn)
        # No raw face/flattening locals need to survive child recursion.
        del pos_m, raw_l, meta
    for ins in getattr(defn, "instances", []):
        rid = getattr(ins, "ref_idx", None)
        child = by_id.get(rid)
        if child is None:
            continue
        placed = xform * _matrix(ins.matrix)
        child_inherited = getattr(ins, "material_id", None) or inherited
        child_layer = getattr(ins, "layer", "") or layer
        # What leaves the group as an object of its own carries the group's
        # layer, which the flattened faces get from the group itself.
        out_layer = child_layer or group_layer
        cid = getattr(child, "id", None)
        if getattr(child, "is_image", False):
            if image_uses is None:
                # Inside a face-me component being flattened: the image
                # stays part of it, with its whole-picture UVs.
                out.extend(_image_quad_faces(child, placed, attr_map,
                                             child_inherited))
                continue
            # An Image entity (photo placed as an object) belongs to the
            # group or component it was put in: pulled out to the top of
            # the model, a photo on a cabinet door stayed behind when the
            # cabinet was moved or hidden, and the component it was the
            # only content of arrived empty (#1329). Only a cut-out that
            # turns to face the camera leaves (billboard, like the DAE
            # import).
            if image_stays is not None:
                out.extend(image_stays(child, ins, placed, child_inherited,
                                       child_layer, out_layer))
            else:
                image_uses.append((child, placed, child_inherited,
                                   out_layer))
            continue
        if image_uses is not None and \
                getattr(child, "always_faces_camera", False):
            # An "always face camera" component (2D people like
            # Susan): extracted as its own billboard group.
            image_uses.append((child, placed, child_inherited, out_layer))
            continue
        if proto_uses is not None and cid in proto_ids:
            proto_uses.setdefault((cid, child_inherited), []).append(
                (placed, out_layer, getattr(ins, "name", "") or None,
                 *_ident(ins, chain, hidden_above)))
            continue
        if layer_uses is not None and _kept(ins, scene_hidden):
            # Tagged or hidden nested instance → its own group, carrying
            # its layer and its hide.
            layer_uses.append((child, placed, child_inherited, out_layer,
                               *_ident(ins, chain, hidden_above)))
            continue
        _collect(child, placed, by_id, attr_map, out, depth + 1, stack,
                 proto_ids, proto_uses, child_inherited, image_uses,
                 edges_out, child_layer, layer_uses, group_layer, loose_out,
                 release, scene_hidden, chain, hidden_above, image_stays)


def _subtree_polys(defn, by_id, memo, stack) -> int:
    """Total polygon count of ``defn``'s subtree (own faces + instanced)."""
    cid = id(defn)
    if cid in stack:
        return 0
    cached = memo.get(cid)
    if cached is not None:
        return cached
    stack = stack | {cid}
    n = len(getattr(defn, "faces", {}) or {})
    for ins in getattr(defn, "instances", []):
        child = by_id.get(getattr(ins, "ref_idx", None))
        if child is not None:
            n += _subtree_polys(child, by_id, memo, stack)
    memo[cid] = n
    return n


def _census(defn, by_id, uses, depth, stack) -> None:
    """Count how many times each definition id is placed, walking only the
    tree actually reachable from ``defn`` (dangling library definitions and
    their internal references don't inflate the counts)."""
    if depth > _MAX_DEPTH or id(defn) in stack:
        return
    stack = stack | {id(defn)}
    for ins in getattr(defn, "instances", []):
        rid = getattr(ins, "ref_idx", None)
        child = by_id.get(rid)
        if child is None:
            continue
        uses[getattr(child, "id", None)] = uses.get(
            getattr(child, "id", None), 0) + 1
        _census(child, by_id, uses, depth + 1, stack)


#: A plan-projected drape (a terrain) may hold some steep faces — a
#: cliff, an embankment — but a group whose textured area is mostly steep
#: was projected along another axis.
_DRAPE_STEEP_MAX = 0.25
#: |normal.z| below this counts as steep: the plan projection squeezes such a
#: face's picture to under a quarter of its height.
_DRAPE_STEEP_NZ = 0.25


def _steep_share(defn, faces) -> float:
    """The share of ``faces``' area (outer rings) on steep faces, whose
    normal is closer to horizontal than :data:`_DRAPE_STEEP_NZ`."""
    total = steep = 0.0
    for f in faces:
        raw = _ring_raw(defn, f.loops[0]) if getattr(f, "loops", None) \
            else None
        if not raw or len(raw) < 3:
            continue
        nx = ny = nz = 0.0                     # Newell: 2 × the area vector
        for (x1, y1, z1), (x2, y2, z2) in zip(raw, raw[1:] + raw[:1]):
            nx += (y1 - y2) * (z1 + z2)
            ny += (z1 - z2) * (x1 + x2)
            nz += (x1 - x2) * (y1 + y2)
        area = math.sqrt(nx * nx + ny * ny + nz * nz)
        if area <= 0.0:
            continue
        total += area
        if abs(nz) / area < _DRAPE_STEEP_NZ:
            steep += area
    return steep / total if total > 0.0 else 0.0


def _mark_projected_faces(defn, attr_map) -> None:
    """Detect PROJECTED textures (a geolocated terrain drape) and
    set ``face._projected`` on them.

    A projected texture shares one mapping matrix across many faces of a
    curved/tilted surface — an aerial photo cast straight down, sampled in
    plan. The FTC record itself carries no reliable projected flag on the
    VFF (2021+) path, so this uses the definitive geometric test: group
    textured faces by (material, matrix); if the face-LOCAL projection makes
    the shared-vertex UVs badly discontinuous while the PLAN-XY projection
    keeps them continuous, the group is a plan-projected drape. The test is
    conservative — a face is only marked projected when plan-XY actually
    resolves the seams, so it can never worsen a mapping it doesn't
    understand. Plan-XY resolves the seams of ANY shared matrix (its UVs
    depend on the point alone), so a group whose area is mostly on steep
    faces — a photo projected onto a wall or a TV's front — is left on the
    face-local path first (:func:`_steep_share`)."""
    from collections import defaultdict

    groups: dict = defaultdict(list)
    for f in getattr(defn, "faces", {}).values():
        mid = getattr(f, "material_id", None)
        uvm = getattr(f, "uv_transform", None)
        if mid is None or not uvm:
            continue
        tex = attr_map.get(mid)
        if not tex or "texture" not in tex:
            continue
        groups[(mid, tuple(round(x, 1) for x in uvm))].append(f)

    for (mid, _key), faces in groups.items():
        if len(faces) < 8:                     # too few to judge a drape
            continue
        if _steep_share(defn, faces) > _DRAPE_STEEP_MAX:
            # Not cast from above: plan-XY would smear the picture down
            # every steep face. Any shared matrix makes the plan test pass
            # (plan UVs depend on the point alone), so the projection axis
            # is checked here: a photo projected onto a TV's front (#1329)
            # was read as a terrain drape and its bezel came out as stripes.
            continue
        tex = attr_map[mid]["texture"]
        sample = faces[:80]

        def _disc(projected):
            uv_at: dict = defaultdict(set)
            for f in sample:
                raw = _ring_raw(f_defn := defn, f.loops[0])
                uvs = _positioned_uvs(f, raw, tex, matrix=f.uv_transform,
                                      projected=projected)
                if uvs is None:
                    return None
                for p, uv in zip(raw, uvs):
                    uv_at[tuple(round(c, 1) for c in p)].add(
                        (round(uv[0], 2), round(uv[1], 2)))
            if not uv_at:
                return None
            bad = sum(1 for v in uv_at.values() if len(v) > 1)
            return bad / len(uv_at)

        local = _disc(False)
        plan = _disc(True)
        if local is not None and plan is not None \
                and local > 0.3 and plan < 0.1:
            for f in faces:
                f._projected = True


def _proto_placements(protos) -> list:
    """How many times each prototype is placed in the model: its own
    placements plus, through every parent that places it, the parent's."""
    parents: dict = {}
    for i, pr in enumerate(protos):
        for kid in pr["children"]:
            parents.setdefault(kid["proto"], []).append(i)
    memo: dict = {}

    def total(i, depth=0):
        if i in memo:
            return memo[i]
        if depth > 64:          # a malformed file must not spin
            return 0
        memo[i] = 0             # a cycle counts once
        n = len(protos[i]["instances"])
        for par in parents.get(i, ()):
            n += total(par, depth + 1)
        memo[i] = n
        return n

    return [total(i) for i in range(len(protos))]


#: A prototype placed at least this many times keeps ALL its images as its
#: own faces, the cut-outs too: none of them is tested, none turns, and
#: none is an object.
_IMAGE_PROTO_PLACEMENTS = 16


def _keep_images_in_protos(protos, attr_map) -> None:
    """Move the images of much-placed prototypes (``_pictures``) into their
    faces, each on the tag it carries."""
    if not any(pr.get("_pictures") for pr in protos):
        return
    counts = _proto_placements(protos)
    for i, pr in enumerate(protos):
        if counts[i] < _IMAGE_PROTO_PLACEMENTS:
            continue
        for child, placed, inh, lay, *_rest in pr["_pictures"]:
            pr["faces"].extend(
                _image_part_faces(child, placed, attr_map, inh, lay))
        pr["_pictures"] = []


def _merge_equal_protos(protos):
    """Fold prototypes with identical content onto one entry, repointing
    every reference.

    Prototypes are keyed while building by ``(definition, inherited
    material)``, and a .skp can hold the SAME material under two ids — two
    entries of the .skp material table that a component's placements paint
    with interchangeably. That split the hedge's leaves into two identical
    prototypes of 4480 and 5120 faces: 9600 faces stored twice for no reason.
    Comparing the built content catches that, and any other route to the same
    duplication, instead of trusting the ids.

    Signatures are computed over child indices, so folding a child can make
    two parents equal: the pass repeats until it settles. Candidates are
    bucketed by cheap shape first, so the full comparison only ever runs
    between prototypes that could actually be equal."""
    if len(protos) < 2:
        return protos
    for _round in range(8):
        buckets: dict = {}
        for i, e in enumerate(protos):
            buckets.setdefault(
                (e["name"], len(e["faces"]), len(e["soft_edges"]),
                 len(e["children"])), []).append(i)
        remap: dict = {}
        for bucket in buckets.values():
            if len(bucket) < 2:
                continue
            seen: dict = {}
            for i in bucket:
                e = protos[i]
                sig = repr((e["faces"], e["soft_edges"], e["children"],
                            e.get("loose_edges"), e.get("component", True),
                            e.get("dynamic"), e.get("enscape"),
                            e.get("cuts_opening")))
                first = seen.setdefault(sig, i)
                if first != i:
                    remap[i] = first
        if not remap:
            break
        # Placements of a folded prototype move to the one that survives.
        for i, keep in remap.items():
            src, dst = protos[i], protos[keep]
            if not src["instances"]:
                continue
            for key in ("instance_layers", "instance_names",
                        "instance_skp_ids", "instance_hidden"):
                if key in src or key in dst:
                    dst.setdefault(key, [None] * len(dst["instances"])).extend(
                        src.get(key) or [None] * len(src["instances"]))
            dst["instances"].extend(src["instances"])
        keep_ix = [i for i in range(len(protos)) if i not in remap]
        new_of = {old_i: new_i for new_i, old_i in enumerate(keep_ix)}
        out = []
        for i in keep_ix:
            e = protos[i]
            e["children"] = [{**k, "proto": new_of[remap.get(k["proto"],
                                                             k["proto"])]}
                             for k in e["children"]]
            out.append(e)
        protos = out
    return protos


def _tag_opacities(path) -> dict:
    """Tag name → opacity, read from the ``Layer_<tag>`` material XMLs of a
    VFF file. openskp 1.6 (the installers' pin) keeps only a tag's RGB and
    leaves those materials out of ``model.materials``, so an imported tag
    lost its transparency (CI, 29-11). Same rule as the reader's own:
    ``useTrans="1"`` → opacity ``1 - trans``, otherwise opaque."""
    import zipfile
    from xml.etree import ElementTree as ET
    out: dict = {}
    if not path:
        return out
    try:
        with zipfile.ZipFile(str(path)) as archive:
            for entry in archive.namelist():
                if not (entry.startswith("materials/")
                        and entry.endswith("/material.xml")):
                    continue
                if archive.getinfo(entry).file_size > 1 << 20:
                    continue
                root = ET.fromstring(archive.read(entry))
                for el in root.iter():
                    name = el.get("name") or ""
                    if not (el.tag.endswith("material")
                            and name.startswith("Layer_")):
                        continue
                    if el.get("useTrans") == "1":
                        try:
                            trans = float(el.get("trans", 0.0))
                        except ValueError:
                            trans = 0.0
                        out[name[6:]] = min(max(1.0 - trans, 0.0), 1.0)
                    else:
                        out[name[6:]] = 1.0
    except (OSError, zipfile.BadZipFile, ET.ParseError, KeyError):
        return {}
    return out


def file_layer_records(model):
    """The file's tags with visibility and RGB/RGBA colour — Scene-level,
    so the importer can register them even when nothing sits on one yet.
    The model's default layer never travels (it IS IngeTrazo's default).

    openskp spells the switch ``hidden``; this asked for ``visible``, which
    no generation of the library has ever had, so the ``getattr`` default
    won every time and EVERY layer arrived visible however the author had
    left it. Rafael's ``edificio.skp`` hides ``Camera_FOV_Lines`` and
    ``Camera_FOV_Volume``: the author saw a small camera glyph, IngeTrazo
    drew the whole frustum across the model (Marco, 2026-09-17, comparing
    screenshots). ``visible`` is still honoured if a future library grows
    it, but ``hidden`` is what decides today.
    """
    # VFF tag materials are kept in materials, not materials_by_id (the
    # latter only joins paints used on geometry). Despite its name,
    # OpenSKP's Material.transparency is already an opacity in 0..1.
    tag_materials = {mat.name[6:]: mat
                     for mat in getattr(model, "materials", []) or []
                     if getattr(mat, "name", "").startswith("Layer_")}
    opacities = {name: float(getattr(mat, "transparency", 1.0))
                 for name, mat in tag_materials.items()}
    if not opacities:
        opacities = _tag_opacities(getattr(model, "_ingetrazo_source", None)
                                   or getattr(model, "path", None))
    out = []
    for ly in getattr(model, "layers", []) or []:
        name = getattr(ly, "name", "")
        if (not name or getattr(ly, "default", False)
                or name in ("Layer0", "Untagged")):
            continue
        if hasattr(ly, "hidden"):
            visible = not bool(ly.hidden)
        else:
            visible = bool(getattr(ly, "visible", True))
        record = {"name": name, "visible": visible}
        rgb = [getattr(ly, "color_" + c, None) for c in "rgb"]
        if all(c is not None for c in rgb):
            color = [c / 255.0 for c in rgb]
            opacity = opacities.get(name, 1.0)
            if opacity < 0.99995:
                color.append(float(opacity))
            record["color"] = color
        out.append(record)
    return out


def _is_empty_model(model, skp_path, legacy_era: bool) -> bool:
    """True when the file is a .skp model with nothing in it, as opposed
    to one whose geometry the parser failed to find. The parse alone cannot
    tell the two apart, so ask the file: a 2021+ ``.skp`` carries its
    authoring program's own render of the model
    (``meta/model_thumbnail.png``), which is one flat
    colour when there is no geometry. Legacy files, and any doubt, answer
    False — the converter stays the fallback."""
    if legacy_era or skp_path is None:
        return False
    root = getattr(model, "root", None)
    if getattr(model, "definitions", None) or root is None:
        return False
    if any(getattr(root, a, None) for a in (
            "faces", "edges", "instances", "texts", "dimensions",
            "construction_lines", "construction_points")):
        return False
    import io
    import zipfile
    from PySide6.QtGui import QImage
    try:
        data = Path(skp_path).read_bytes()
        start = data.find(b"PK\x03\x04")
        if start < 0:
            return False
        from core import zip_limits
        with zipfile.ZipFile(io.BytesIO(data[start:])) as zf:
            png = zip_limits.read(zf, "meta/model_thumbnail.png")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False
    img = QImage.fromData(png)
    if img.isNull():
        return False
    import numpy as np
    img = img.convertToFormat(QImage.Format_RGBA8888)
    px = np.frombuffer(img.constBits(), np.uint32, count=img.sizeInBytes() // 4)
    return bool((px == px[0]).all())


def _section_plane_entry(plane, name, symbol, hidden, layer, sid=None,
                         active=False) -> dict | None:
    """A ``.skp`` plane (``a x + b y + c z + d = 0`` in inches, the normal
    toward the side SketchUp keeps) → a payload entry: a point on it and
    the normal toward the side IngeTrazo HIDES, in metres; ``None`` for a
    degenerate plane."""
    try:
        a, b, c, d = (float(v) for v in plane)
    except (TypeError, ValueError):
        return None
    n2 = a * a + b * b + c * c
    if not n2 > 1e-24 or not all(map(math.isfinite, (a, b, c, d))):
        return None
    k = -d / n2 * _INCH
    length = math.sqrt(n2)
    entry = {"point": [a * k, b * k, c * k],
             "normal": [-a / length, -b / length, -c / length],
             "name": name or "", "symbol": symbol or "",
             "hidden": bool(hidden), "active": bool(active)}
    from formats.openskp_compat import _DEFAULT_TAGS
    if layer and layer not in _DEFAULT_TAGS:
        entry["layer"] = layer
    if sid is not None:
        entry["id"] = sid
    return entry


def _section_planes(model) -> tuple[list, dict]:
    """The model's section planes as payload entries, and ``{page index:
    plane id or None}`` for the scenes that save their section planes.

    OpenSKP gives each plane's id, the model's active plane and the plane
    each scene cuts with (``None``: no cut) for 2021+ files
    (iamahsanmehmood/openskp#921, #922). Classic files give the planes, but
    neither the active one nor a scene's cut, so none of them cuts."""
    root = getattr(model, "root", None)
    active = getattr(root, "active_section_plane_id", None)
    planes = []
    for sp in getattr(root, "section_planes", None) or []:
        layer = getattr(sp, "layer", None)
        sid = getattr(sp, "id", None)
        entry = _section_plane_entry(
            getattr(sp, "plane", None), getattr(sp, "name", ""),
            getattr(sp, "label", ""), getattr(sp, "hidden", False),
            layer if isinstance(layer, str) else None, sid,
            active=sid is not None and sid == active)
        if entry is not None:
            planes.append(entry)
    ids = {e["id"] for e in planes if "id" in e}
    cuts = {}
    if ids:
        for i, pg in enumerate(getattr(model, "pages", None) or []):
            uses = getattr(pg, "use_section_planes", None)
            uses = uses() if callable(uses) else uses
            if uses:
                cut = getattr(pg, "active_section_plane_id", None)
                cuts[i] = cut if cut in ids else None
    return planes, cuts


def _adapt(model, name: str, skp_path=None, *, consume=False):
    """Adapt with a bounded temporary geometry cache, including on failure."""
    import gc

    enabled = gc.isenabled()
    cache = _GeometryCache(_GEOMETRY_CACHE_BYTES)
    token = _geometry_cache.set(cache)
    gc.disable()
    try:
        if consume:
            return _adapt_inner(model, name, skp_path, consume=True)
        return _adapt_inner(model, name, skp_path)
    finally:
        try:
            cache.clear()
            _geometry_cache.reset(token)
        finally:
            if enabled:
                gc.enable()


def _adapt_inner(model, name: str, skp_path=None, *, consume=False):
    """An ``SkpModel`` → a payload ``{"backend", "groups", "protos"}`` or
    ``None`` when it yields no geometry (the seam reports it as unreadable).

    Grouped structure, mirroring the DAE reference import:

    * the root's loose faces → one group named after the file;
    * each top-level instance → its own group (its subtree flattened into it),
      so every placed component is selectable/movable on its own;
    * a definition placed ≥2 times whose subtree is worth sharing (same
      thresholds as the DAE import) → ONE prototype, extracted at ANY depth,
      each copy an O(1) placement matrix (``Group.xform``).

    Definitions with faces that nothing instances are library entries not
    placed in the model — they are not part of the visible model, so we skip
    them.
    ``consume=True`` transfers raw geometry ownership to this adaptation.
    Geometry is discarded after its last prototype use; a failed consumed
    adaptation must be reparsed. The default leaves caller models reusable.
    ``skp_path`` anchors where extracted texture images land; the material
    joins are guarded so PyPI 0.2.0 still imports (uncoloured)."""
    from formats.dae import _INST_MIN_POLYS, _INST_MIN_SAVED

    defs = getattr(model, "definitions", {}) or {}
    attr_map, materials = _material_attrs(model, skp_path or name)
    global _hidden_tags
    from formats import openskp_compat
    _hidden_tags = openskp_compat.hidden_tags(
        r["name"] for r in file_layer_records(model) if not r["visible"])
    # openskp ≥ 0.4 exposes the implicit root as its own field; older
    # releases keep it inside ``definitions`` under the name ROOT_MODEL.
    root = getattr(model, "root", None)
    # The geometric drape detection exists because the VFF (2021+) path has
    # no reliable per-side projected flag. The legacy walker DOES decode the
    # real flag (FTC flags bit 1), so on legacy files the flag rules — the
    # heuristic must not run there: a building painted with one identity-
    # mapped texture across many orientations reads as "plan resolves the
    # seams" and gets falsely draped (real 2018 file: every brick wall
    # facing ±X rendered as 1-D stripes).
    _ver_digits = "".join(
        ch for ch in str(getattr(model, "version", "") or "").lstrip("{")
        if ch.isdigit() or ch == "."
    ).split(".")[0]
    legacy_era = _ver_digits.isdigit() and int(_ver_digits) < 21
    if not legacy_era:
        if root is not None:
            _mark_projected_faces(root, attr_map)
        for d in defs.values():
            _mark_projected_faces(d, attr_map)
    by_id = {}
    for d in defs.values():
        by_id[getattr(d, "id", None)] = d
        if root is None and getattr(d, "name", None) == "ROOT_MODEL":
            root = d
    roots = [root] if root is not None else list(defs.values())
    # The entities the file's scenes hide (openskp ≥ Nov 2026): placements
    # among them stay objects of their own, so a scene can hide them.
    scene_hidden = frozenset(
        eid for pg in (getattr(model, "pages", None) or [])
        for eid in (getattr(pg, "hidden_entity_ids", None) or ()))

    # Shared-prototype census over the reachable tree.
    uses: dict = {}
    memo: dict = {}
    for r in roots:
        _census(r, by_id, uses, 0, set())
    def _subtree_has_faceme(d, stack=frozenset()):
        if getattr(d, "is_image", False) or \
                getattr(d, "always_faces_camera", False):
            return True
        if id(d) in stack:
            return False
        for ins in getattr(d, "instances", []):
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None and _subtree_has_faceme(c, stack | {id(d)}):
                return True
        return False

    def _subtree_has_kept(d, stack=frozenset()):
        # A tagged or hidden placement, or one a scene hides (``_kept``).
        if id(d) in stack:
            return False
        for ins in getattr(d, "instances", []):
            if _kept(ins, scene_hidden):
                return True
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None and _subtree_has_kept(c, stack | {id(d)}):
                return True
        return False

    def _subtree_faces_camera(d, stack=frozenset()):
        if getattr(d, "always_faces_camera", False):
            return True
        if id(d) in stack:
            return False
        for ins in getattr(d, "instances", []):
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None and not getattr(c, "is_image", False) \
                    and _subtree_faces_camera(c, stack | {id(d)}):
                return True
        return False

    def _shareable(d) -> bool:
        # Face-camera components are excluded from sharing: each copy's
        # billboard needs its own world spot. Images no longer are (06-12):
        # a prototype keeps the plain ones inside, as objects (#1329), and
        # placed many times all of them as faces, drawn once and repeated
        # by the GPU; only one placed a few times sends its free-standing
        # cut-outs out per placement (_keep_images_in_protos) — a plant
        # whose leaves are images was copied whole, leaves and all, for
        # each of its 829 387 leaf placements. Tagged-instance-carrying
        # subtrees are excluded too: each copy's tagged subtree must
        # extract as its own layer group (the tagged child itself usually
        # re-shares one level down, with per-placement layers). Hidden
        # placements count as tagged ones (``_kept``).
        return not (_subtree_faces_camera(d) or _subtree_has_kept(d))

    proto_ids = set()
    for did, cnt in uses.items():
        d = by_id.get(did)
        if d is None or cnt < 2 or not _shareable(d):
            continue
        polys = _subtree_polys(d, by_id, memo, set())
        if polys >= _INST_MIN_POLYS and polys * (cnt - 1) >= _INST_MIN_SAVED:
            proto_ids.add(did)
    # A definition placed ONCE is still a definition. The thresholds above ask
    # "does sharing this save memory", which is the wrong question for a
    # component placed a single time: the answer is no, and the model's
    # structure is lost for it — the library pieces in Marco's pool (the
    # barbecue, the pool itself) are component definitions in the .skp and
    # arrived as flat groups, with their placement matrix baked into the
    # vertices. Keeping the placement means the group knows its own axes (the
    # selection box has real ones to draw instead of derived), and Move,
    # Rotate and copy take the O(1) instance paths.
    #
    # Starting where the definition is placed at the TOP level, and going
    # down from there through every definition placed ONCE: a prototype
    # keeps the prototypes it places as ``children`` (see ``_build_proto``),
    # so the file's own nesting — «geometries» holding «closed» holding a
    # circle and a rectangle — arrives as nested groups instead of flattened
    # into the outermost one. A ``cnt == 1`` definition is placed exactly
    # once, so promoting it can only keep it inside its parent, never pull it
    # out next to it. Shared definitions below the sharing thresholds are
    # kept further down, when every placement sits in a prototype (#1328).
    #
    # Tagged placements inside are no reason to flatten any more: a
    # prototype's children carry their own tag, so hiding it hides them
    # whole. They only must not be flattened into the parent's mesh, where
    # a tag survives as a per-face one the renderer does not filter — so a
    # tagged placement, and a shared definition with tagged placements
    # inside, becomes a prototype too. «01_EG» (walls, doors and furniture
    # in subgroups on their own tags) arrived as one flat mesh. A hidden
    # placement, or one a scene hides, likewise (#1329).
    def _promote_nested(d, stack=frozenset()):
        if id(d) in stack:
            return
        for ins in getattr(d, "instances", []):
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is None or getattr(c, "is_image", False) or \
                    getattr(c, "always_faces_camera", False):
                continue
            if uses.get(getattr(c, "id", None)) == 1:
                proto_ids.add(c.id)
            elif ((_kept(ins, scene_hidden) or _subtree_has_kept(c))
                    and not _subtree_has_faceme(c)):
                proto_ids.add(c.id)
            _promote_nested(c, stack | {id(d)})

    for r in roots:
        for ins in getattr(r, "instances", []):
            child = by_id.get(getattr(ins, "ref_idx", None))
            if child is None or uses.get(getattr(child, "id", None)) != 1:
                continue
            if getattr(child, "is_image", False) or \
                    getattr(child, "always_faces_camera", False):
                continue
            proto_ids.add(child.id)
            _promote_nested(child)
    # Dynamic Components keep their attributes, formulas and options on each
    # part, and the formulas read the parts around it: a part with them, all
    # it holds and all that holds it stay nested placements.
    dyn_defs, dyn_instances, dyn_model = _dynamic_components(model, by_id, roots)
    # A render plug-in's lights and library objects belong to a placement
    # too: those parts stay placements the same way.
    from formats import skp_enscape
    ens_defs, ens_instances = skp_enscape.collect(by_id, roots)
    # A window or a door that cuts the wall it is placed on (#722) has to be
    # an object of its own, beside the wall it cuts.
    from formats.skp_cuts import cutting_definitions
    cut_defs = {did: True for did in cutting_definitions(model, skp_path)
                if uses.get(did)}
    _dynamic_prototypes(roots, by_id, {**dyn_defs, **ens_defs, **cut_defs},
                        {**dyn_instances, **ens_instances}, proto_ids, uses)
    # Which definitions the file places as GROUPS, not components (see
    # openskp_compat): they import as groups.
    from formats import openskp_compat
    openskp_compat.note_model_kinds(model)
    single_groups = {did for did in openskp_compat.group_definitions()
                     if uses.get(did) == 1}
    # A COMPONENT copied side by side at the top level is a component however
    # small (#1029: six 6-face shelves of one definition arrived as six
    # loose groups, so the file's components read as groups). The sharing
    # thresholds above guard against a tiny part repeated inside a parent
    # turning into hundreds of child objects; at the top level every copy is
    # its own object either way, so sharing its mesh adds none. Only when
    # the parse told groups from components, and only definitions placed
    # nowhere else — a nested copy would be pulled out of its parent.
    if openskp_compat.kinds_known(legacy_era):
        group_ids = openskp_compat.group_definitions()
        top_uses: dict = {}
        for r in roots:
            for ins in getattr(r, "instances", []):
                cid = getattr(by_id.get(getattr(ins, "ref_idx", None)),
                              "id", None)
                if cid is not None:
                    top_uses[cid] = top_uses.get(cid, 0) + 1
        for cid, n in top_uses.items():
            if n < 2 or uses.get(cid) != n or cid in group_ids \
                    or cid in proto_ids:
                continue
            child = by_id[cid]
            if getattr(child, "is_image", False) or \
                    getattr(child, "always_faces_camera", False) \
                    or not _shareable(child):
                continue
            proto_ids.add(cid)

    # A definition shared INSIDE a component keeps its place there too.
    # ``_promote_nested`` above only goes down through definitions placed
    # once, so a component holding two copies of a sub-assembly — each with
    # its brackets, bolts and washers, none big enough for the sharing
    # thresholds — arrived as ONE mesh named after the outermost component:
    # the whole tree melted into it. Every definition whose placements ALL
    # sit inside prototypes becomes a prototype too, outer levels first, so
    # it stays a child of what holds it (never pulled out next to it). The
    # budget keeps a tiny part repeated thousands of times flattened.
    parents: dict = {}
    for r in roots:
        for ins in getattr(r, "instances", []):
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None:
                parents.setdefault(getattr(c, "id", None), set()).add(None)
    for did in uses:
        d = by_id.get(did)
        for ins in getattr(d, "instances", []) if d is not None else ():
            c = by_id.get(getattr(ins, "ref_idx", None))
            if c is not None:
                parents.setdefault(getattr(c, "id", None), set()).add(did)
    budget = _NESTED_KEEP_BUDGET
    grew = True
    while grew and budget > 0:
        # Rounds until nothing more joins: a part placed in two prototypes
        # qualifies only once both of them have.
        grew = False
        level = list(proto_ids)
        seen = set(level)
        while level and budget > 0:
            nxt: list = []
            for pid in level:
                p = by_id.get(pid)
                for ins in getattr(p, "instances", []) if p is not None \
                        else ():
                    c = by_id.get(getattr(ins, "ref_idx", None))
                    cid = getattr(c, "id", None)
                    if c is None or cid in seen:
                        continue
                    seen.add(cid)
                    nxt.append(cid)
                    if cid in proto_ids or getattr(c, "is_image", False) \
                            or getattr(c, "always_faces_camera", False):
                        continue
                    if not parents.get(cid, {None}) <= proto_ids:
                        continue        # placed somewhere that flattens
                    n = uses.get(cid, 0)
                    if n < 1 or n > budget:
                        continue
                    proto_ids.add(cid)
                    budget -= n
                    grew = True
            level = nxt

    # An owned model may drop raw geometry as it is copied, but images are
    # placed last, after every prototype exists. So settle each image's
    # attachment test first and keep what that last step still reads. A graph
    # the census cannot prove safe keeps all of its geometry.
    release_flat = None
    image_flags = None
    keep_images = frozenset()
    if consume:
        from formats.skp_consumption import FlatGeometry, image_stage_geometry
        keep_images = image_stage_geometry(by_id)
        flat = FlatGeometry(by_id, proto_ids, uses, roots, _MAX_DEPTH,
                            keep_images)
        if flat.proved:
            image_flags = _image_billboard_flags(roots, by_id, attr_map, proto_ids)
            release_flat = flat.release

    groups: list = []
    proto_uses: dict = {}
    image_uses: list = []
    layer_uses: list = []
    image_boxes: dict = {}

    def _turns(child, placed, inh, faces=None) -> bool:
        """Whether the image placed at ``placed`` (WORLD matrix) becomes a
        billboard. A cut-out turns to face the camera — unless it is stuck
        on a face, like a logo on a device (#429): the file has no face-me
        flag for images, and they are never turned. One the precomputed
        tests ran out of time for (``image_flags`` holds no flag for it)
        reads as plain, and stays put. ``faces``: its quad there, when the
        caller has built it already."""
        if image_flags is not None:
            return image_flags.get(_image_use_key(child, placed, inh), False)
        if faces is None:
            faces = _image_quad_faces(child, placed, attr_map, inh)
        tex = _image_texture(faces)
        return bool(tex and _image_has_cutout(tex)
                    and not _rests_on_a_face(
                        roots, by_id, faces[0][0], image_boxes))

    # An entry of ``image_uses`` is ``(definition, matrix, inherited, tag)``,
    # and for an image already decided on the way two more: whether it
    # turns, and its quad when that was built to tell (``None`` otherwise)
    # — neither is worked out twice (20 000 cut-outs in one group).
    def _stays_in_group(child, ins, placed, inh, lay, out_lay):
        """``_collect``'s ``image_stays`` for a flattened group, whose
        matrices are the world's: the image is tested where it stands, and
        one that turns to face the camera leaves. A flattened group is one
        mesh and holds no objects, so a picture that stays is its faces —
        but for one on a tag of its own, which leaves like any tagged
        placement there: a tag only works on an object."""
        if getattr(ins, "layer", ""):
            image_uses.append((child, placed, inh, out_lay))
            return ()
        faces = _image_quad_faces(child, placed, attr_map, inh)
        if _turns(child, placed, inh, faces):
            image_uses.append((child, placed, inh, out_lay, True, faces))
            return ()
        return _faces_on_layer(faces, lay)

    for r in roots:
        # The root's own loose faces (no instance recursion).
        loose: list = []
        ident = QMatrix4x4()
        pos_m, raw_l, meta = _defn_geom(r)
        if meta:
            wl = _world_points(pos_m, ident)
            for face, s0, s1, hs in meta:
                entry = _face_entry(face, wl, raw_l, s0, s1, hs, attr_map)
                if entry is not None:
                    loose.append(entry)
        lines: list = []
        _loose_edge_segments(r, ident, lines, tagged=True)
        if loose or lines:
            loose_edges = SoftSegments()
            _soft_edge_segments(r, ident, loose_edges)
            groups.append({"name": name, "faces": loose, "root": True,
                           "soft_edges": loose_edges, "loose_edges": lines})
        # Each top-level instance → its own group (or a shared-proto use).
        # The instance's layer (tag) rides on the whole group; nested tagged
        # instances land as per-face layers inside it.
        for ins in getattr(r, "instances", []):
            child = by_id.get(getattr(ins, "ref_idx", None))
            if child is None:
                continue
            placed = _matrix(ins.matrix)
            inh = getattr(ins, "material_id", None)
            lay = getattr(ins, "layer", "") or None
            if getattr(child, "is_image", False) or \
                    getattr(child, "always_faces_camera", False):
                image_uses.append((child, placed, inh, lay))
                continue
            ins_name = getattr(ins, "name", "") or None
            ids, hid = _ident(ins)
            if getattr(child, "id", None) in proto_ids:
                proto_uses.setdefault((child.id, inh), []).append(
                    (placed, lay, ins_name, ids, hid))
                continue
            sub: list = []
            sub_edges = SoftSegments()
            sub_lines: list = []
            _collect(child, placed, by_id, attr_map, sub, 0, set(),
                     proto_ids, proto_uses, inh, image_uses, sub_edges,
                     layer_uses=layer_uses, group_layer=lay,
                     loose_out=sub_lines, release=release_flat,
                     scene_hidden=scene_hidden, chain=ids, hidden_above=hid,
                     image_stays=_stays_in_group)
            if sub or sub_lines:
                # The name the user gave the group or copy, else its
                # definition's («Group#3» is all a .skp names a group).
                gp = {"name": ins_name or getattr(child, "name", None) or name,
                      "faces": sub, "soft_edges": sub_edges,
                      "loose_edges": sub_lines,
                      # The instance's own axes (issue #44): flattened into
                      # world coordinates, it still faces the way it did.
                      "axes": [float(x) for x in placed.data()]}
                if lay:
                    gp["layer"] = lay
                _put_ident(gp, ids, hid)
                groups.append(gp)

    # Tagged and hidden nested instances → their own groups carrying the
    # layer and the hide, so a layer toggle or a scene hides them whole
    # (faces AND edges) with no renderer work. The list grows while we walk
    # it: a kept instance inside a kept instance extracts recursively.
    i = 0
    while i < len(layer_uses):
        child, placed, inh, lay, ids, hid = layer_uses[i]
        i += 1
        sub = []
        sub_edges = SoftSegments()
        _collect(child, placed, by_id, attr_map, sub, 0, set(),
                 proto_ids, proto_uses, inh, image_uses, sub_edges,
                 layer_uses=layer_uses, group_layer=lay, release=release_flat,
                 scene_hidden=scene_hidden, chain=ids, hidden_above=hid,
                 image_stays=_stays_in_group)
        if sub:
            gp = {"name": getattr(child, "name", None) or name,
                  "faces": sub, "soft_edges": sub_edges,
                  "axes": [float(x) for x in placed.data()]}
            if lay:
                gp["layer"] = lay
            _put_ident(gp, ids, hid)
            groups.append(gp)

    # Build each shared prototype ONCE, in local coordinates — per inherited
    # material, so a component painted red and green as a whole yields two
    # prototypes, not one wrongly shared.
    #
    # A prototype KEEPS the prototypes its own subtree places, as ``children``
    # (proto index + local matrix). Flattening them instead — the old
    # "no proto-in-proto" rule — threw away the sharing the file had already
    # done inside a component: the hedge in piscina.igz is 4480 + 5120 faces
    # placed 48 times, and it arrived as 230400 real ones, twenty-four times
    # over, for the element that is 89% of that model.
    # Count every inherited-material variant before releasing anything: a
    # child may be flattened into several prototypes or shared by parents.
    consumer = None
    if image_flags is not None:
        from formats.skp_consumption import PrototypeGeometry
        consumer = PrototypeGeometry(by_id, proto_ids, proto_uses, roots,
                                     _MAX_DEPTH, keep_images)
    protos: list = []
    index_of: dict = {}

    def _build_proto(did, inh):
        """Index of the prototype for ``(did, inh)``, building it (and any
        prototype it places) on the way. Reserves its slot before recursing
        so a cycle cannot spin."""
        key = (did, inh)
        if key in index_of:
            return index_of[key]
        d = by_id.get(did)
        if d is None:
            return None
        idx = index_of[key] = len(protos)
        protos.append(None)
        local: list = []
        local_edges = SoftSegments()
        local_lines: list = []
        local_images: list = []
        local_pictures: list = []
        child_uses: dict = {}

        def stays(child, ins, placed, cinh, lay, _out_lay):
            # Every image waits (``_pictures``, queued here: no face yet).
            # What becomes of it is for the prototype's placements to say:
            # how many they are, and for a cut-out where each puts it. A
            # picture with no see-through pixel never turns wherever it
            # stands.
            tex = _image_picture(child, attr_map, cinh)
            local_pictures.append(
                (child, placed, cinh, lay, getattr(ins, "name", "") or None,
                 *_ident(ins), bool(tex and _image_has_cutout(tex))))
            return ()

        _collect(d, QMatrix4x4(), by_id, attr_map, local, 0, set(),
                 proto_ids, child_uses, inh, local_images,
                 edges_out=local_edges, loose_out=local_lines,
                 image_stays=stays)
        if consumer is not None:
            consumer.release(key)
        children: list = []
        for (cid, cinh), places in child_uses.items():
            ci = _build_proto(cid, cinh)
            if ci is None:
                continue
            for xf, ly, nm, ids, hid in places:
                kid = {"proto": ci, "xform": xf}
                if ly:
                    kid["layer"] = ly
                if nm:
                    kid["name"] = nm
                _put_ident(kid, ids, hid)
                children.append(kid)
        protos[idx] = {"name": getattr(d, "name", None) or name,
                       "faces": local, "soft_edges": local_edges,
                       "loose_edges": local_lines,
                       # A GROUP placed once is a group. Copies of a group
                       # share its definition in the file; they stay
                       # components here, so editing one cannot reach into
                       # the mesh the others share.
                       "component": did not in single_groups,
                       "children": children, "instances": [],
                       # face-me pieces inside, in local coordinates: they
                       # leave as billboards once the placements are known
                       "_images": local_images,
                       # images, as ``(definition, matrix, inherited, tag,
                       # name, ids, hidden, cut-out)``: children, faces or
                       # billboards once the placements are known
                       "_pictures": local_pictures}
        if did in dyn_defs:
            protos[idx]["dynamic"] = dyn_defs[did]
        if did in ens_defs:
            protos[idx]["enscape"] = ens_defs[did]
        if did in cut_defs:
            protos[idx]["cuts_opening"] = True
        return idx

    for (did, inh), uses in list(proto_uses.items()):
        if not uses:
            continue
        idx = _build_proto(did, inh)
        if idx is None:
            continue
        protos[idx]["instances"] = [u[0] for u in uses]
        if any(u[1] for u in uses):
            # Layer (tag) per PLACEMENT — copies of one component can sit on
            # different layers.
            protos[idx]["instance_layers"] = [u[1] for u in uses]
        if any(u[2] for u in uses):
            # Name per PLACEMENT too: each copy can carry its own.
            protos[idx]["instance_names"] = [u[2] for u in uses]
        if any(u[3] for u in uses):
            # Entity ids per placement, for the scenes that hide it.
            protos[idx]["instance_skp_ids"] = [list(u[3]) for u in uses]
        if any(u[4] for u in uses):
            # And whether each copy is hidden: one can be, the next not.
            protos[idx]["instance_hidden"] = [u[4] for u in uses]

    # Images inside a prototype placed many times are its own faces, in its
    # local coordinates: the view then draws them once and the GPU repeats
    # them (instancing). The file has no face-me flag for an image, and
    # the program that made it never turns one: only the free-standing
    # cut-outs placed a few times (the plaza's bull and statue) are turned
    # here. Taken out one per placement, the 829 387 leaves of VIVIENDA
    # MULTIFAMILIAR.skp (05-12) were as many groups and never finished
    # preparing the view. "Always faces camera" components still leave as
    # billboards.
    _keep_images_in_protos(protos, attr_map)

    # The face-me pieces a prototype holds turn toward the camera from
    # their own WORLD spot, so they leave it like the ones outside any
    # prototype: one per placement, its matrix composed down the tree, its
    # tag the nearest one above it. A cut-out image is first followed to
    # each of its placements, fewer than _IMAGE_PROTO_PLACEMENTS of them.
    cutout_uses: dict = {}

    def _expand_images(idx, world, tag, depth=0):
        pr = protos[idx]
        for child, placed, inh, lay in pr["_images"]:
            image_uses.append((child, world * placed, inh, lay or tag))
        for k, (child, placed, inh, lay, *_rest, cut) in enumerate(
                pr["_pictures"]):
            if cut:
                cutout_uses.setdefault((idx, k), []).append(
                    (child, world * placed, inh, lay or tag))
        if depth < 32:      # a malformed file must not spin
            for kid in pr["children"]:
                _expand_images(kid["proto"], world * kid["xform"],
                               kid.get("layer") or tag, depth + 1)

    for idx, pr in enumerate(protos):
        lays = pr.get("instance_layers") or []
        for i, xf in enumerate(pr["instances"]):
            _expand_images(idx, xf, lays[i] if i < len(lays) else None)
    # A prototype is one mesh for all its placements, so its cut-out leaves
    # it in all of them or in none. Where no placement turns it — stuck on
    # a face in each (the logo on a device, #429), or past the time the
    # tests are given — it is a plain image and stays inside (#1329).
    # Where one does, it leaves every placement as before: turned in those,
    # a panel of its own in the others.
    left = set()
    for (idx, k), found in cutout_uses.items():
        # With the precomputed flags no quad is needed to tell.
        built = [None if image_flags is not None
                 else _image_quad_faces(child, placed, attr_map, inh)
                 for child, placed, inh, _lay in found]
        turns = [_turns(child, placed, inh, faces)
                 for (child, placed, inh, _lay), faces in zip(found, built)]
        if any(turns):
            left.add((idx, k))
            image_uses.extend(
                (*use, turn, faces)
                for use, turn, faces in zip(found, turns, built))

    # The pictures that stay are objects INSIDE the prototype, like the
    # groups and components it places: «LiebKS» holds «Bild#6», named,
    # picked, moved and hidden as in the file, on its own tag and with its
    # own Hide (#1329). One prototype per image and inherited material,
    # placed wherever that image is, so a photo used in ten cabinets is
    # one mesh.
    #
    # Within limits, as a group each is what a file of leaf images could
    # not afford: a prototype with more than _IMAGE_CHILDREN_MAX pictures
    # keeps them as its faces, and so do all of them once the objects they
    # would add to the model (one per placement of what holds them) pass
    # _IMAGE_GROUPS_MAX — the count past which the images outside any
    # prototype share a group, further down.
    staying = {
        idx: [e for k, e in enumerate(pr["_pictures"])
              if (idx, k) not in left]
        for idx, pr in enumerate(protos) if pr["_pictures"]}
    placements = _proto_placements(protos) if staying else []
    as_faces = {idx for idx, kept in staying.items()
                if len(kept) > _IMAGE_CHILDREN_MAX}
    if sum(len(kept) * max(placements[idx], 1)
           for idx, kept in staying.items()
           if idx not in as_faces) > _IMAGE_GROUPS_MAX:
        as_faces = set(staying)
    picture_of: dict = {}

    def _picture_proto(child, inh):
        """Index of the prototype of the image ``child`` under the
        inherited material ``inh``: its quad, with the whole picture."""
        key = (id(child), inh)
        if key not in picture_of:
            faces = _image_quad_faces(child, QMatrix4x4(), attr_map, inh)
            if not faces:
                picture_of[key] = None
            else:
                picture_of[key] = len(protos)
                protos.append({"name": getattr(child, "name", None) or name,
                               "faces": faces, "soft_edges": SoftSegments(),
                               "loose_edges": [], "component": False,
                               "children": [], "instances": []})
        return picture_of[key]

    for idx, kept in staying.items():
        pr = protos[idx]
        for child, placed, inh, lay, nm, ids, hid, _cut in kept:
            pi = None if idx in as_faces else _picture_proto(child, inh)
            if pi is None:
                pr["faces"].extend(
                    _image_part_faces(child, placed, attr_map, inh, lay))
                continue
            kid = {"proto": pi, "xform": placed}
            if lay:
                kid["layer"] = lay
            if nm:
                kid["name"] = nm
            _put_ident(kid, ids, hid)
            pr["children"].append(kid)
    for pr in protos:
        pr.pop("_images", None)
        pr.pop("_pictures", None)
    if picture_of:
        # A picture placed once is a group; one the model shows several
        # times shares its mesh, as the copies of a component do.
        placements = _proto_placements(protos)
        for pi in picture_of.values():
            if pi is not None:
                protos[pi]["component"] = placements[pi] != 1

    # What left its parent → its own group: a cut-out image (real alpha)
    # standing free becomes a face-me billboard that turns toward the
    # camera — same rule as the DAE face-me import; an image at the top
    # level of the file, on a tag of its own in a flattened group, or
    # beside a turning copy of itself stays a static panel. An image quad
    # always shows the WHOLE picture once (see _image_quad_faces). An
    # "always faces camera" component (Susan) flattens its whole subtree
    # into one billboard group — the flag decides, no heuristic needed.
    # A file with a great many images (a hedge of 829 387 leaf images,
    # VIVIENDA MULTIFAMILIAR.skp, 05-12): one group each never finished
    # preparing the view and filled the memory. Past _IMAGE_GROUPS_MAX the
    # images that stay put share one group per name and tag.
    merged: dict | None = {} if len(image_uses) > _IMAGE_GROUPS_MAX else None
    for child, placed, inh, lay, *decided in image_uses:
        if getattr(child, "is_image", False):
            faces = decided[1] if decided else None
            if faces is None:
                faces = _image_quad_faces(child, placed, attr_map, inh)
            billboard = decided[0] if decided \
                else _turns(child, placed, inh, faces)
        else:
            faces = []
            _collect(child, placed, by_id, attr_map, faces, 0, set(),
                     inherited=inh)
            billboard = True
        if not faces:
            continue
        if merged is not None and not billboard:
            mkey = (getattr(child, "name", None) or name, lay)
            gp = merged.get(mkey)
            if gp is not None:
                gp["faces"].extend(faces)
                continue
            # With (no) edge flags of the file's own: the bulk build, in
            # one vectorised pass and with no coplanar fusion, which a
            # quarter of a million picture quads do not need.
            gp = merged[mkey] = {"name": mkey[0], "faces": list(faces),
                                 "billboard": False,
                                 "soft_edges": SoftSegments()}
            if lay:
                gp["layer"] = lay
            groups.append(gp)
            continue
        gp = {"name": getattr(child, "name", None) or name,
              "faces": faces, "billboard": billboard}
        if lay:
            gp["layer"] = lay
        groups.append(gp)
    # NOT filtered: ``children`` reference prototypes by INDEX, so dropping
    # an entry would silently repoint every reference after it. A container
    # with no faces of its own is real anyway — the hedge's top definition
    # holds nothing but one placement — and a wholly empty entry simply
    # places nothing.
    protos = _merge_equal_protos(protos)
    # Recursive helpers keep their closure cells alive until cyclic GC.
    # Drop this private index now: applying the payload disables GC while
    # constructing the scene, and must not retain the raw model alongside it.
    by_id.clear()

    payload = {"backend": "openskp", "groups": groups, "protos": protos}
    if dyn_instances or dyn_defs or dyn_model:
        # What its Dynamic Components keep, by the placement's entity
        # id (its first ``skp_ids``); the definitions' own are on the protos.
        payload["dynamic"] = {
            "instances": dyn_instances, "model": dyn_model,
            "name": Path(skp_path).stem if skp_path else ""}
    if ens_instances:
        payload["enscape_instances"] = ens_instances
    if not groups and not any(e["faces"] or e["children"]
                              or e.get("loose_edges") for e in protos):
        # Nothing to draw. Either the parser missed the geometry (→ None,
        # the caller reports it as unreadable) or the file really is empty
        # — a template, #103: reporting THAT as unreadable would be wrong,
        # it is a blank page.
        if not _is_empty_model(model, skp_path, legacy_era):
            return None
        payload["empty"] = True
    # The file's named materials → the scene registry (core.materials).
    if materials:
        payload["materials"] = materials
    file_layers = file_layer_records(model)
    if file_layers:
        placements = {ly.name: getattr(ly, "folder", None)
                      for ly in getattr(model, "layers", []) or []}
        for raw in file_layers:
            folder = placements.get(raw["name"])
            if isinstance(folder, str) and folder:
                raw["folder"] = folder
        payload["layers"] = file_layers
    if getattr(model, "layer_folders", None):
        payload["layer_folders"] = [dict(f) for f in model.layer_folders]
    # The model's section planes, and the one each scene cuts with (#1329).
    planes, cuts = _section_planes(model)
    if planes:
        payload["section_planes"] = planes
    # The file's saved scenes (camera + hidden layers + the entities they
    # hide), inches → metres.
    scenes = []
    for index, pg in enumerate(getattr(model, "pages", []) or []):
        if getattr(pg, "eye", None) is None or \
                getattr(pg, "target", None) is None:
            continue
        scenes.append({
            "name": pg.name or f"Scene {len(scenes) + 1}",
            "eye": [c * _INCH for c in pg.eye],
            "target": [c * _INCH for c in pg.target],
            "up": list(pg.up or (0.0, 0.0, 1.0)),
            "fov": getattr(pg, "fov", 35.0),
            "parallel": getattr(pg, "parallel", False),
            "ortho_height": getattr(pg, "ortho_height", 0.0) * _INCH,
            "hidden_layers": list(getattr(pg, "hidden_layers", []) or []),
            # Entity ids (placements, and edges and faces for hidden
            # geometry): apply_payload turns the placements into groups.
            "hidden_entities": list(
                getattr(pg, "hidden_entity_ids", None) or []),
            # Whether the scene saves its hidden objects at all ("Hidden
            # Objects" ticked): True, False, or None when the file or an
            # older OpenSKP does not say (openskp#660).
            "saves_hidden_objects": getattr(pg, "use_hidden_objects", None),
        })
        if index in cuts:
            # "Active Section Planes" ticked: the plane's id, or None for a
            # scene that cuts with none.
            scenes[-1]["section_plane"] = cuts[index]
    if scenes:
        payload["scenes"] = scenes
    # Linear dimensions (.skp dimension entities), inches → metres. Model
    # dimensions are world space; the ones openskp_compat moved onto a
    # definition (#1226) are definition-local, so each placement of that
    # definition contributes a world-space copy.
    dims = []
    for dm in getattr(model, "dimensions", []) or []:
        if getattr(dm, "a", None) is None or getattr(dm, "b", None) is None:
            continue
        dims.append(_dimension_entry(dm))
    placements = None
    for did, defn in (getattr(model, "definitions", None) or {}).items():
        owned = [dm for dm in (getattr(defn, "dimensions", None) or [])
                 if getattr(dm, "vff_owned", False)
                 and getattr(dm, "a", None) is not None
                 and getattr(dm, "b", None) is not None]
        if not owned:
            continue
        if placements is None:
            placements = _placements_by_definition(model)
        for world in placements.get(did, []):
            dims.extend(_dimension_entry(dm, world) for dm in owned)
    if dims:
        payload["dimensions"] = dims
    # Leader texts (.skp text entities), inches → metres. Only free
    # (point-anchored) texts carry a resolved anchor; model-root texts are
    # world space. The texts openskp_compat recovered from VFF records
    # (#1226) may sit on a definition — placed per instance like its
    # dimensions — and one whose anchor did not resolve still shows at
    # its label position.
    texts = []
    root_def = getattr(model, "root", None)
    for tx in (getattr(root_def, "texts", []) or []) if root_def else []:
        if getattr(tx, "point", None) is None \
                and not getattr(tx, "vff_recovered", False):
            continue
        if not (getattr(tx, "text", "") or "").strip():
            continue
        entry = _text_entry(tx)
        if entry:
            texts.append(entry)
    for did, defn in (getattr(model, "definitions", None) or {}).items():
        # Every text a group or component carries, placed once per copy
        # (a pipe label inside a tank component was lost on import, and so
        # on a .skp round-trip): the recovered VFF ones and the ordinary
        # point-anchored ones alike.
        recovered = [tx for tx in (getattr(defn, "texts", None) or [])
                     if (getattr(tx, "vff_recovered", False)
                         or getattr(tx, "point", None) is not None)
                     and (getattr(tx, "text", "") or "").strip()]
        if not recovered:
            continue
        if placements is None:
            placements = _placements_by_definition(model)
        for world in placements.get(did, []):
            for tx in recovered:
                entry = _text_entry(tx, world)
                if entry:
                    texts.append(entry)
    if texts:
        payload["texts"] = texts
    # The file's style back-face colour (our upstream PR openskp#10): adopt it
    # so unpainted faces seen from behind read like they did for the author
    # (instead of IngeTrazo's own blue-grey default).
    for st in getattr(model, "styles", []) or []:
        back = getattr(st, "back_color", None)
        if back:
            payload["back_color"] = tuple(c / 255.0 for c in back)
            break
    return payload


def parse(path, progress=None):
    """Parse ``path`` with OpenSKP and adapt it to a payload, or ``None`` when
    no geometry comes out. Raises whatever OpenSKP raises on a file it cannot
    read (the caller treats that as "fall back to the converter")."""
    import openskp
    from formats import openskp_compat
    openskp_compat.apply()          # fixes still waiting upstream
    openskp_compat.reset_group_definitions()
    if progress is not None:
        progress(0.1, "Parsing .skp (OpenSKP)…")
    from formats import skp_rust
    model = skp_rust.parse_model(openskp_compat, path)
    if model is None or getattr(model, "_ingetrazo_partial", False):
        partial = model
        openskp_compat.reset_group_definitions()
        try:
            model = _parse_raw(openskp, openskp_compat, path)
        except Exception:
            if partial is None:
                raise
            # The Python reader cannot read it at all: what the Rust one
            # read is better than nothing.
            import logging
            logging.getLogger(__name__).warning(
                "Python .skp reader failed on %s; keeping the Rust reader's "
                "partial model", path, exc_info=True)
            model = skp_rust.parse_model(openskp_compat, path)
            if model is None:
                raise
    if progress is not None:
        progress(0.6, "Building geometry…")
    # This model is private to this parse. Direct _adapt callers keep the
    # reusable-model default; only the owned parse hands its geometry over.
    return _adapt(model, Path(path).stem, skp_path=path, consume=True)


def _parse_raw(openskp, openskp_compat, path):
    """Run OpenSKP's eager parse with the cyclic garbage collector paused.

    The parse builds tens of millions of small objects (vertices, edges, loops,
    faces) that are all kept alive by the model, so every automatic generation
    scan walks a growing graph and frees nothing. Reference counting still
    runs; only the automatic cyclic scans are deferred until the parse returns,
    and the caller's collector state is restored on every exit. Peak memory is
    unchanged because nothing built here is garbage before the model exists.
    Space_AsBuilt_Track.skp (442 MB): raw parse 95.9 s -> 61.8 s on the same
    interpreter, max RSS 8.24 -> 8.51 GB.
    """
    import gc
    enabled = gc.isenabled()
    gc.disable()
    try:
        model = openskp.SkpFile.open(str(path)).parse()
        try:
            model._ingetrazo_source = str(path)   # for _tag_opacities
        except (AttributeError, TypeError):
            pass
        openskp_compat.resolve_face_layers(model)   # tag ids → names (#700)
        openskp_compat.resolve_layer_folders(model)   # VFF tag hierarchy
        openskp_compat.resolve_vff_annotations(model)   # dims/texts (#1226)
    finally:
        if enabled:
            gc.enable()
    return model
