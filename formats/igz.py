# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Native IngeTrazo document format (``.igz``).

Plain JSON, schema-versioned. Trivial to inspect, edit by hand, and diff
in source control. Will grow as new entity types (faces, groups,
components, materials) land — old documents must keep loading.

Layout::

    {
      "igz_format": 1,
      "app_version": __version__,
      "scene": {
        "edges": [
          {"a": [x, y, z], "b": [x, y, z]},
          ...
        ],
        "faces": [
          {"vertices": [[x, y, z], ...]}
        ]
      }
    }

**Textured documents are ZIP containers** (format 2). A texture is an image
*file*, so a plain-JSON document could only point at one — an absolute path
that broke the moment the ``.igz`` travelled to another machine. When the scene
uses textures the document becomes a ZIP holding the very same JSON as
``document.json`` plus the images under ``textures/``, and each texture entry
carries ``"embed": "textures/<hash>-<name>"`` instead of ``"path"``. The
document is then **self-contained and portable**. Opening one unpacks the
images into the app's texture cache (content-addressed, so documents sharing an
image share the file and the GPU upload) and points the entries back at real
paths — the rest of the app keeps seeing ``attrs["texture"]["path"]`` and knows
nothing about containers.

Untextured documents stay **plain JSON at format 1**: the common case remains
diffable, hand-editable, and readable by older builds. ``load_into`` sniffs the
ZIP magic, so both shapes open transparently.

**Large documents are format 3** (see ``_LARGE_DOCUMENT``): always a ZIP, and
each big mesh is a ``{"geom": {...}}`` block instead of ``edges``/``faces``
lists — its distinct points once as float32, edges and face rings as int32
indices, edge flags and a shared table of face attributes, in one raw
member under ``geom/`` (layout in the JSON, no pickles). Builds that read
only up to format 2 refuse it with a message instead of opening it empty.

**A picture of the model** rides in the container as ``thumbnail.png`` when
the window hands one to :func:`save_scene` — for the file manager's
previews (a shell thumbnail handler reads that one member, never the
model) and for whatever lists documents. It is stored, not deflated, so a
reader needs no inflater; every reader of the document passes it over.
A plain document that gets a picture becomes a container at format 2, which
every build since 0.2.4 opens: no format is raised for it.
**Plain JSON for version control** (``save_scene(..., fmt="json")``, chosen
by the user — Preferences, or ``--save-format json`` without a window) is an
extra layout beside the three above, which it leaves untouched: always
indented format-1 JSON, whatever the size, so a Git diff shows what changed.
Images cannot live in a text file, so they go to a sibling folder
``<name>.assets/`` under the same member names a container uses
(``textures/<hash>-<name>``, ``survey/…``); the entries keep their
``"embed"`` and the document names the folder in a top-level ``"assets"``
key. The header says ``"layout": "plain-json"``, and a document opened with
it is saved the same way again under Automatic (``Scene.saved_layout``) —
it stays diffable unless the user asks for another format. Otherwise it is
a format-1 document: builds older than these keys open the geometry and
show the faces untextured.
"""
from __future__ import annotations

import json
import os
import stat
from types import SimpleNamespace
import math
from pathlib import Path
from uuid import uuid4

from core.layers import edge_layer_names, layer_name
from core.version import __version__

from PySide6.QtGui import QVector3D

from core.dimension import AngleDimension, Dimension
from core.group import Group
from core.mesh import Mesh
from georef.datum import SceneDatum
from georef.geopath import GeoPath


PLAIN_FORMAT = 1        # bare JSON document (no images to carry)
CONTAINER_FORMAT = 2    # ZIP container: document.json + textures/
GEOMETRY_FORMAT = 3     # + big meshes as binary blocks under geom/
CURRENT_FORMAT = GEOMETRY_FORMAT   # the newest this build reads
#: What :func:`save_scene` can be asked to write: ``auto`` picks format 1, 2
#: or 3 as described above; ``json`` is the plain-JSON layout for version
#: control (always format 1 text, images in a sibling assets folder).
SAVE_FORMATS = ("auto", "json")
#: The header mark of the plain-JSON layout: a document opened with it keeps
#: it on an Automatic save (``Scene.saved_layout``).
PLAIN_JSON_LAYOUT = "plain-json"
#: The plain-JSON layout's sibling folder: ``Casa.igz`` → ``Casa.assets/``.
_ASSETS_SUFFIX = ".assets"
#: The sub-folders of an assets folder the writer owns (and may prune): the
#: container's member prefixes for textures and the photogrammetric survey.
_ASSET_DIRS = ("textures", "survey", "pointclouds")
_ZIP_MAGIC = b"PK\x03\x04"
_DOC_ENTRY = "document.json"
_TEX_PREFIX = "textures/"
#: The picture of the model (see the module docstring).
THUMBNAIL_ENTRY = "thumbnail.png"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
#: A picture bigger than this is not read back: the window writes ~512 px.
_THUMBNAIL_MAX_BYTES = 8 << 20
#: ``link_dir``'s default: the folder of the document read or written.
_DOC_FOLDER = object()
# Fixed timestamp for every archive member: two saves of the same scene must
# produce byte-identical files (diffable documents, and no pointless churn in
# whatever the user syncs them with).
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)

# A document with more faces + edges than this is written COMPACT (no
# indentation) and deflated at level 1. Indented, the 14 M-face model of
# #158 was 3.3 GB of text — every coordinate on a line of its own — and
# saving it peaked at 16 GB of memory; compact it is 1.4 GB, and level 1
# deflates it in 4 s instead of 20 (the file grows ~35 %). Nobody reads a
# document that size by hand, while a small one stays indented and
# diffable, at the default level where deflating costs nothing anyway.
_LARGE_DOCUMENT = 20_000

# Format 3 — a LARGE document (above) stores each mesh of at least this many
# corners as a binary block instead of JSON lists: every distinct point once
# as float32 (exactly what the QVector3D of the live mesh holds, so nothing
# is lost), and edges and faces as int32 indices into it. On the #158 model
# the JSON spelled out 19 M points to describe 2 M distinct ones, and
# parsing that text was half of the minute it took to open. Structure —
# groups, layers, materials, the face attributes — stays JSON. Small meshes
# stay JSON too: the reader rebuilds a small mesh entity by entity, a big
# one in one bulk pass (see :func:`_bulk_sized`), and the two number their
# vertices differently — a mesh goes binary only where the JSON reader
# would take the bulk pass, so either way it reopens the same.
_GEOM_PREFIX = "geom/"
_BULK_MIN = 1024
#: A document this long has its mesh blocks read by the engine (_parse_native).
_NATIVE_JSON_MIN = 32 << 20
#: The dtypes a geometry block may declare — anything else is refused, so a
#: crafted document cannot make the reader build arbitrary objects.
_GEOM_DTYPES = frozenset(("<f4", "<i4", "<i8", "|u1"))


# Keys the texture walk never needs to enter: pure coordinate blocks, and
# the edge list (fixed ``_edge_json`` schema — no attrs, no textures).
# Descending into every vertex triple and edge dict made the walk itself
# cost seconds on a 300k-face document.
_TEXTURE_WALK_SKIP = frozenset(("vertices", "holes", "a", "b", "edges",
                                "arrays"))


def _texture_entries(node):
    """Yield every ``"texture"`` dict inside a serialized payload — face
    materials, back-side materials (``attrs["back"]``), and whatever nests one
    later. Walking the JSON keeps this honest as the schema grows: a new place
    to hang a texture is embedded without touching this module. Coordinate
    blocks (:data:`_TEXTURE_WALK_SKIP`) and leaf values are skipped before
    recursing: entering a generator for every colour, offset and scalar
    dominates the walk on documents with many small JSON meshes."""
    for parent, key in _texture_slots(node):
        yield parent[key]


def _texture_slots(node):
    """Yield ``(parent, key)`` for every ``"texture"`` dict that
    :func:`_texture_entries` walks, so a caller can put a copy in its place."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "texture" and isinstance(value, dict):
                yield node, key
            elif key not in _TEXTURE_WALK_SKIP:
                if isinstance(value, dict):
                    yield from _texture_slots(value)
                elif (isinstance(value, list) and value
                      and isinstance(value[0], (dict, list))):
                    for child in value:
                        yield from _texture_slots(child)
    elif isinstance(node, list):
        if node and not isinstance(node[0], (dict, list)):
            return                       # a leaf value list (colour, offsets)
        for value in node:
            yield from _texture_slots(value)


def _unreadable_reason(src) -> str:
    """Why the image at ``src`` could not be packed, as a stable code the
    save dialog translates: ``not_found``, ``no_permission``, ``not_image``
    (the file opens but is no image this build reads) or ``unreadable``."""
    try:
        with open(src, "rb"):
            pass
    except FileNotFoundError:
        return "not_found"
    except PermissionError:
        return "no_permission"
    except OSError:
        return "unreadable"
    return "not_image"


def _missing_report(failed: dict) -> list[dict]:
    """``failed`` (source path → material name) as the ``missing_files`` the
    writers return: ``{"path", "reason", "material"}`` per image, by path."""
    return [{"path": src, "reason": _unreadable_reason(src),
             "material": failed[src]}
            for src in sorted(failed)]


def _pack_textures(payload, *, blobs=None, resolved=None,
                   failed=None) -> tuple[dict, int]:
    """Rewrite the payload's texture entries in place for storage inside the
    container: ``"path"`` (a machine-local absolute path) → ``"embed"`` (an
    archive member name). Returns ``({member name: image bytes}, missing)``,
    where *missing* counts images whose file could not be read — those keep
    their ``"path"``, so a document whose cache was wiped saves no worse than
    before instead of losing the reference outright. When given, ``failed``
    collects those paths (path → name of the material that wears it, or "")
    so the save can say WHICH images stayed out (#1742)."""
    import hashlib
    from core.texture import is_image_file, texture_file_name

    blobs = {} if blobs is None else blobs
    resolved = {} if resolved is None else resolved  # source → member ("" = unreadable)
    missing = 0
    def _member_for(src, owner=""):
        nonlocal missing
        member = resolved.get(src)
        if member is None:
            try:
                data = Path(src).read_bytes() if is_image_file(src) else None
            except OSError:
                data = None
            if data is None:
                resolved[src] = ""
                missing += 1
                if failed is not None:
                    failed.setdefault(src, owner)
                return ""
            digest = hashlib.sha1(data).hexdigest()[:16]
            # ``src`` is usually a cached file already named ``<hash>-<name>``:
            # texture_file_name drops that prefix, so the member is always
            # ``<hash>-<name>`` and never grows with the number of saves.
            member = f"{_TEX_PREFIX}{digest}-{texture_file_name(Path(src).name)}"
            resolved[src] = member
            blobs[member] = data
        return member

    # A material's maps hang one level below it ({"normal": {"texture": …,
    # "flip": …}}), so the slot's parent has no "name": remember which
    # material each map belongs to, or the warning would list its picture
    # without saying whose it is (#1742).
    map_owner = {}
    mats = payload.get("materials") if isinstance(payload, dict) else None
    for mat in mats if isinstance(mats, list) else ():
        name = mat.get("name") if isinstance(mat, dict) else None
        maps = mat.get("maps") if isinstance(mat, dict) else None
        if isinstance(name, str) and isinstance(maps, dict):
            for entry in maps.values():
                if isinstance(entry, dict):
                    map_owner[id(entry)] = name

    for parent, key in _texture_slots(payload):
        # Rewrite a copy, never the dict itself: the payload may still share
        # it with the live scene (a group's paint went in through a shallow
        # dict(), #877), and rewriting it there took "path" away for good —
        # the next save, an autosave included, wrote the texture without its
        # image.
        tex = parent[key] = dict(parent[key])
        # A registry material carries its "name"; a painted face, the
        # name of the material it wears in "mat".
        owner = parent.get("name") or parent.get("mat")
        owner = owner if isinstance(owner, str) else ""
        owner = owner or map_owner.get(id(parent), "")
        src = tex.get("path")
        if src:
            member = _member_for(src, owner)
            if member:
                tex.pop("path", None)
                tex["embed"] = member
        # A colourized entry also carries its UNTINTED source: without it a
        # document opened on another machine could only re-tint the tinted
        # image, and "remove colour" would have nothing to go back to. The
        # blobs map is content-addressed, so a base shared with another
        # material (or with an untinted face) costs nothing extra.
        base = tex.get("base")
        if base:
            member = _member_for(base, owner)
            if member:
                tex.pop("base", None)
                tex["base_embed"] = member
    # The pictures placed on sheets ride inside too: by path alone, a
    # document saved on one machine opened on another with crossed boxes
    # where its photos and renders were (Marco, 21-11: «Detalle de
    # pileta», saved on Windows, opened on the laptop).
    for images, i in _sheet_image_slots(payload):
        img = images[i] = dict(images[i])
        src = img.get("path")
        if src:
            member = _member_for(src)
            if member:
                img.pop("path", None)
                img["embed"] = member
    return blobs, missing


def _sheet_image_slots(payload):
    """Yield ``(list, index)`` for every picture placed on a sheet in a
    serialized scene payload (``compositions[*].images``)."""
    comps = payload.get("compositions") if isinstance(payload, dict) else None
    for comp in comps or ():
        images = comp.get("images") if isinstance(comp, dict) else None
        if isinstance(images, list):
            for i, img in enumerate(images):
                if isinstance(img, dict):
                    yield images, i


def _unpack_textures(payload, archive) -> None:
    """Inverse of :func:`_pack_textures`: extract each embedded image into the
    app's texture cache and point the entry back at that real file, so
    everything downstream (renderer, exporters) keeps working with paths. A
    member the archive lost leaves the entry without a texture path — the face
    renders untextured rather than the load failing."""
    from core.texture import cache_image

    unpacked: dict = {}

    def _restore(member):
        """The cached file for an archive member, or None. cache_image drops
        the member's hash prefix(es) and re-derives one from the bytes, so the
        same image lands on the same cached file whether it arrived in a
        document (even one whose member name was bloated by 0.3.10's
        stacking) or straight from a .skp."""
        out = unpacked.get(member)
        if out is None:
            try:
                data = archive.read(member)
            except KeyError:
                return None
            name = member.rsplit("/", 1)[-1]
            try:
                out = str(cache_image(data, name, "embedded"))
            except OSError:
                out = ""        # unwritable cache: the face loses its image
            unpacked[member] = out
        return out or None

    for tex in _texture_entries(payload):
        base_member = tex.pop("base_embed", None)
        if base_member and not tex.get("base"):
            restored = _restore(base_member)
            if restored:
                tex["base"] = restored
        member = tex.pop("embed", None)
        if not member or tex.get("path"):
            continue
        out = _restore(member)
        if out:
            tex["path"] = out
    for images, i in _sheet_image_slots(payload):
        img = images[i]
        member = img.pop("embed", None)
        if not member or img.get("path"):
            continue
        out = _restore(member)
        if out:
            img["path"] = out


def _face_json(f) -> dict:
    entry = {"vertices": [list(v.position.toTuple()) for v in f.loop]}
    # Holes are written only when present, so simple documents stay terse and
    # older readers ignore the extra key gracefully.
    if getattr(f, "hole_loops", None):
        entry["holes"] = [
            [list(v.position.toTuple()) for v in loop] for loop in f.hole_loops
        ]
    entry.update(_face_attrs_json(f))
    return entry


def _ifc_json(tag, owner: str | None = None) -> dict | None:
    """A BIM tag as a dict (core/bim.py). Scripts assign ``ifc`` freely: a
    bare class name becomes a tag of that class, and what cannot be one is
    left out (``None``) instead of failing the whole save (#1527)."""
    if isinstance(tag, dict):
        return dict(tag)
    import logging
    if isinstance(tag, str) and tag.strip():
        fixed = {"class": tag.strip(), "name": owner or ""}
    else:
        try:
            fixed = dict(tag)
        except (TypeError, ValueError):
            fixed = None
    logging.getLogger(__name__).warning(
        "BIM tag of %r is %s, not a dict: %s", owner or "a face",
        type(tag).__name__, "left out" if fixed is None else f"saved as {fixed}")
    return fixed


def _face_attrs_json(f) -> dict:
    """Everything a face stores besides its loops — the part a format-3
    geometry block keeps as JSON, in a table shared by equal faces."""
    entry: dict = {}
    # One lookup of the attrs dict, not one per key: this runs once per
    # face, millions of times on a big save.
    get = getattr(f, "attrs", {}).get
    # Material colour (the Paint tool), written only when set.
    color = get("color")
    if color is not None:
        entry["color"] = list(color)
    texture = get("texture")
    if texture is not None:
        entry["texture"] = dict(texture)
    layer = get("layer")
    if layer is not None:
        entry["layer"] = layer
    ifc = get("ifc")
    if ifc is not None:
        ifc = _ifc_json(ifc)
        if ifc is not None:
            entry["ifc"] = ifc
    opacity = get("opacity")
    if opacity is not None:
        entry["opacity"] = float(opacity)
    if get("hidden"):
        entry["hidden"] = True          # Hide on a face
    # Material identity (core.materials): the registry name this face was
    # painted with. Written only when present; older readers ignore it.
    mat = get("mat")
    if mat:
        entry["mat"] = mat
    back = get("back")
    if isinstance(back, dict):
        # Deep-copy the nested texture: _pack_textures rewrites the entries it
        # finds, and it must never reach into the live scene's attrs.
        entry["back"] = {k: dict(v) if isinstance(v, dict) else v
                         for k, v in back.items()}
    elif back is True:
        # A two-sided face: the back mirrors the front (what the mesh
        # formats describe, and what a .skp face painted the same on
        # both sides becomes). Absent = the style's default back.
        entry["back"] = True
    return entry


#: The key equal face attributes share in a format-3 attribute table: the
#: entry as compact, key-sorted JSON. One encoder for the whole save —
#: json.dumps builds a fresh one per call, a quarter of the key's cost on
#: two million faces.
_attrs_key = json.JSONEncoder(sort_keys=True, separators=(",", ":")).encode


def _edge_json(e) -> dict:
    entry = {"a": list(e.v0.position.toTuple()),
             "b": list(e.v1.position.toTuple())}
    if getattr(e, "soft", False):
        entry["soft"] = True
    if getattr(e, "hidden", False):
        entry["hidden"] = True
    if getattr(e, "curve", None) is not None:
        entry["curve"] = e.curve
    if getattr(e, "polygon", False):
        entry["polygon"] = True         # a polygon, not a circle (#1547)
    if getattr(e, "layer", None) is not None:
        entry["layer"] = e.layer
    if getattr(e, "material", None):
        entry["material"] = _face_attrs_json(SimpleNamespace(attrs=e.material))
    return entry


def _edge_material_map(meta) -> dict:
    """Read optional sparse edge paint; old documents simply have none."""
    from core.mesh import edge_material_key
    out = {}
    entries = meta.get("edge_materials") or []
    if not isinstance(entries, list):
        return out
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("material"), dict):
            continue
        try:
            key = edge_material_key(entry["a"], entry["b"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        paint = _face_attrs_from_json(entry["material"])
        if paint:
            out[key] = paint
    return out


def _restore_edge_materials(mesh, meta) -> None:
    from core.mesh import edge_material_key
    paints = _edge_material_map(meta)
    if paints:
        import copy
        for edge in mesh.edges:
            paint = paints.get(edge_material_key(edge.a, edge.b))
            if paint:
                edge.material = copy.deepcopy(paint)


def _mesh_json(mesh, geom_sink=None) -> dict:
    """Geometry and optional sparse face identities, independent of paint."""
    src = mesh.__dict__.get("_deferred_source")
    if src is not None:
        identities = [list(pair) for pair in src["meta"].get("face_uids", ())]
    else:
        identities = [[i, f.uid] for i, f in enumerate(mesh.faces) if f.uid]
    block = _mesh_geometry_json(mesh, geom_sink)
    if identities:
        block["face_uids"] = identities
    return block


def _mesh_geometry_json(mesh, geom_sink=None) -> dict:
    """The mesh block. With a ``geom_sink`` (a large document) a big mesh
    goes to a binary block in the sink and the JSON keeps only its
    reference and face-attribute table (format 3)."""
    from core.lazy_mesh import plan_of
    plan = plan_of(mesh)
    if plan is not None and geom_sink is not None and _bulk_sized(
            len(plan.edges), plan.nfaces):
        # A lazy mesh (experimental engine): written from its arrays, the
        # same bytes, without building it.
        return {"geom": _pack_plan(mesh, plan, geom_sink)}
    if plan is not None:
        return _plan_json(mesh, plan)
    if geom_sink is not None and _bulk_sized(len(mesh.edges),
                                             len(mesh.faces)):
        return {"geom": _pack_geometry(mesh, geom_sink)}
    return {
        "edges": [_edge_json(e) for e in mesh.edges],
        "faces": [_face_json(f) for f in mesh.faces],
    }


def _plan_json(mesh, plan) -> dict:
    """The JSON block :func:`_mesh_json` writes for the mesh a deferred
    ``mesh`` would build, from its plan: the same entries, keys in the
    same order."""
    pos = plan.pos.tolist()
    from core.mesh import edge_material_key
    paints = _edge_material_map(mesh.__dict__["_deferred_source"]["meta"])
    edges = []
    for i, (a, b) in enumerate(plan.edges.tolist()):
        entry = {"a": list(pos[a]), "b": list(pos[b])}
        if plan.soft[i]:
            entry["soft"] = True
        if plan.hidden[i]:
            entry["hidden"] = True
        if plan.curve[i] is not None:
            entry["curve"] = plan.curve[i]
        if plan.polygon is not None and plan.polygon[i]:
            entry["polygon"] = True
        if plan.layer[i] is not None:
            entry["layer"] = plan.layer[i]
        paint = paints.get(edge_material_key(pos[a], pos[b])) if paints else None
        if paint:
            entry["material"] = _face_attrs_json(SimpleNamespace(attrs=paint))
        edges.append(entry)
    src = mesh.__dict__["_deferred_source"]
    raw = src["meta"].get("face_attrs") or []
    attrs_of: dict = {}
    corners = plan.corners.tolist()
    sizes = plan.ring_sizes.tolist()
    faces = []
    c = r = 0
    for f, (nr, k) in enumerate(zip(plan.ring_counts.tolist(),
                                    src["face_attr"].tolist())):
        rings = []
        for _ in range(nr):
            rings.append([list(pos[i]) for i in corners[c:c + sizes[r]]])
            c += sizes[r]
            r += 1
        entry = {"vertices": rings[0]}
        if len(rings) > 1:
            entry["holes"] = rings[1:]
        if k >= 0:
            parsed = attrs_of.get(k)
            if parsed is None:
                parsed = attrs_of[k] = _face_attrs_from_json(raw[k]) or {}
            # Fresh dicts per face, as the object writer makes (the
            # texture packer rewrites them in place).
            entry.update(_face_attrs_json(SimpleNamespace(attrs=parsed)))
        faces.append(entry)
    return {"edges": edges, "faces": faces}


def _bulk_sized(n_edges: int, n_faces: int) -> bool:
    """Whether a mesh this size is rebuilt in one bulk pass (a rough corner
    count) — the same test for the JSON reader and the format-3 writer."""
    return n_edges + n_faces * 4 >= _BULK_MIN


def _pack_geometry(mesh, sink: dict) -> dict:
    """Write ``mesh`` as a format-3 geometry block into ``sink`` (member
    name → bytes) and return its JSON side.

    The points are numbered in the order a JSON document lists them —
    every edge's two ends, then every face's outer ring and holes — so
    the reader's weld meets them in the same order and rebuilds the same
    vertices. Holes nested in a bigger hole are dropped here, where the
    JSON reader drops them (:func:`core.topology._maximal_holes`)."""
    import numpy as np
    from core.topology import _maximal_holes

    edges = mesh.edges
    corners: list = []
    for e in edges:
        corners.append(e.v0)
        corners.append(e.v1)
    ring_sizes: list = []
    ring_counts: list = []
    face_attr: list = []
    table: list = []
    table_index: dict = {}
    previous_color = previous_mat = None
    previous_index = -1
    for f in mesh.faces:
        loop = f.loop
        holes = f.hole_loops or ()
        if len(holes) > 1:
            pos = [[QVector3D(v.position) for v in h] for h in holes]
            kept = {id(k) for k in _maximal_holes(pos)}
            holes = [h for h, p in zip(holes, pos) if id(p) in kept]
        ring_counts.append(1 + len(holes))
        ring_sizes.append(len(loop))
        corners.extend(loop)
        for h in holes:
            ring_sizes.append(len(h))
            corners.extend(h)
        raw = f.attrs
        if not raw:
            face_attr.append(-1)
            continue
        color = mat = remember_color = None
        if type(raw) is dict and len(raw) == 2:
            color, mat = raw.get("color"), raw.get("mat")
        if (type(color) in (list, tuple) and len(color) == 3
                and type(mat) is str and mat):
            r, g, b = color
            # Loaded faces have their own lists but can share immutable RGB
            # values. Identity keeps signed zero and JSON number types apart.
            if (previous_color is not None and mat is previous_mat
                    and r is previous_color[0] and g is previous_color[1]
                    and b is previous_color[2]):
                face_attr.append(previous_index)
                continue
            attrs = {"color": list(color), "mat": mat}
            if type(r) is float and type(g) is float and type(b) is float:
                remember_color = (r, g, b)
        else:
            attrs = _face_attrs_json(f)
        k = -1
        if attrs:
            key = _attrs_key(attrs)
            k = table_index.get(key)
            if k is None:
                k = table_index[key] = len(table)
                table.append(attrs)
        face_attr.append(k)
        if remember_color is not None:
            previous_color, previous_mat, previous_index = remember_color, mat, k

    # Number the vertex objects by first appearance.
    ids = np.fromiter(map(id, corners), dtype=np.uint64,
                      count=len(corners))
    unique_ids, first, inverse = np.unique(ids, return_index=True,
                                          return_inverse=True)
    del ids, unique_ids
    order = np.argsort(first, kind="stable")
    rank = np.empty(len(order), dtype=np.int32)
    rank[order] = np.arange(len(order), dtype=np.int32)
    index = rank[inverse.reshape(-1)]
    del rank, inverse
    pos = np.array([corners[i].position.toTuple()
                    for i in first[order].tolist()],
                   dtype=np.float32).reshape(-1, 3)
    if not np.isfinite(pos).all():
        raise NonFiniteDocumentError("geometry")

    ne = len(edges)
    arrays = {
        "pos": pos,
        "edges": index[:2 * ne].reshape(-1, 2),
        "rings": index[2 * ne:],
        "ring_sizes": np.asarray(ring_sizes, dtype=np.int32),
        "ring_counts": np.asarray(ring_counts, dtype=np.int32),
        "face_attr": np.asarray(face_attr, dtype=np.int32),
    }
    flags = np.zeros(ne, dtype=np.uint8)
    curves = layers = None
    layer_table: list = []
    layer_index: dict = {}
    for i, e in enumerate(edges):
        if e.soft:
            flags[i] |= 1
        if e.hidden:
            flags[i] |= 2
        if e.polygon:
            flags[i] |= 4
        if e.curve is not None:
            if curves is None:
                curves = np.full(ne, -1, dtype=np.int64)
            curves[i] = e.curve
        if e.layer is not None:
            if layers is None:
                layers = np.full(ne, -1, dtype=np.int32)
            k = layer_index.get(e.layer)
            if k is None:
                k = layer_index[e.layer] = len(layer_table)
                layer_table.append(e.layer)
            layers[i] = k
    arrays["edge_flags"] = flags
    if curves is not None:
        arrays["edge_curve"] = curves
    if layers is not None:
        arrays["edge_layer"] = layers
    meta = _write_geometry(arrays, table, layer_table, sink)
    painted = [_edge_json(edge) for edge in edges if edge.material]
    if painted:
        meta["edge_materials"] = painted
    return meta


def _write_geometry(arrays, table, layer_table, sink: dict) -> dict:
    """The blob of a format-3 block into ``sink``; its JSON side."""
    import numpy as np
    # One raw blob, each array at an 8-byte-aligned offset: no pickles, no
    # per-save timestamps (an .npz carries them), so two saves of the same
    # model stay byte-identical.
    layout: dict = {}
    chunks: list = []
    offset = 0
    for name, arr in arrays.items():
        arr = np.ascontiguousarray(arr)
        data = arr.tobytes()
        layout[name] = [arr.dtype.str, list(arr.shape), offset]
        pad = (-len(data)) % 8
        chunks.append(data + b"\0" * pad)
        offset += len(data) + pad
    member = f"{_GEOM_PREFIX}{len(sink)}.bin"
    sink[member] = b"".join(chunks)
    meta = {"member": member, "arrays": layout}
    if table:
        meta["face_attrs"] = table
    if layer_table:
        meta["edge_layers"] = layer_table
    return meta


def _plan_vertex_indices(corners, vertex_count):
    """Vertex IDs in first-use order and their int32 indices on disk."""
    import numpy as np

    count = len(corners)
    if vertex_count > count:
        # A file can carry many vertices these edges and rings never use.
        _, first, inverse = np.unique(corners, return_index=True,
                                      return_inverse=True)
        order = np.argsort(first, kind="stable")
        rank = np.empty(len(order), dtype=np.int32)
        rank[order] = np.arange(len(order), dtype=np.int32)
        return corners[first[order]], rank[inverse.reshape(-1)]

    first = np.full(vertex_count, count, dtype=np.intp)
    np.minimum.at(first, corners, np.arange(count, dtype=np.intp))
    # Mark first uses in traversal order. The last slot absorbs unused IDs.
    is_first = np.zeros(count + 1, dtype=bool)
    is_first[first] = True
    del first
    order = corners[is_first[:-1]]
    del is_first
    rank = np.empty(vertex_count, dtype=np.int32)
    rank[order] = np.arange(len(order), dtype=np.int32)
    return order, rank[corners]


def _pack_plan(mesh, plan, sink: dict) -> dict:
    """:func:`_pack_geometry` of the mesh a deferred ``mesh`` would build
    (``plan``, core.lazy_mesh), from its arrays: the same point numbering,
    rings, attribute and layer tables, flags — the same bytes."""
    import numpy as np
    from core.topology import _maximal_holes

    src = mesh.__dict__["_deferred_source"]
    corners_v = plan.corners
    sizes = plan.ring_sizes
    counts = plan.ring_counts
    # Faces with more than one hole drop the nested ones, as the object
    # writer does (by their positions).
    if len(counts) and (counts > 2).any():
        # A plan does not change: the next save (the autosave) has it.
        keep_ring = plan.extra.get("keep_ring")
        if keep_ring is None:
            rs = np.concatenate([[0], np.cumsum(sizes)])
            fr = np.concatenate([[0], np.cumsum(counts)])
            keep_ring = np.ones(len(sizes), dtype=bool)
            for f in np.flatnonzero(counts > 2).tolist():
                hk = list(range(int(fr[f]) + 1, int(fr[f + 1])))
                pos = [[QVector3D(*p) for p in plan.pos[
                    corners_v[int(rs[k]):int(rs[k + 1])]].tolist()]
                    for k in hk]
                kept = {id(x) for x in _maximal_holes(pos)}
                for k, p in zip(hk, pos):
                    keep_ring[k] = id(p) in kept
            plan.extra["keep_ring"] = keep_ring
        if not keep_ring.all():
            corners_v = corners_v[np.repeat(keep_ring, sizes)]
            ring_face = np.repeat(np.arange(len(counts)), counts)
            counts = np.bincount(ring_face[keep_ring],
                                 minlength=len(counts))
            sizes = sizes[keep_ring]
    corners = np.concatenate([plan.edges.reshape(-1), corners_v]) \
        if len(plan.edges) else corners_v
    order, index = _plan_vertex_indices(corners, len(plan.pos))
    pos = plan.pos[order].astype(np.float32).reshape(-1, 3)
    if not np.isfinite(pos).all():
        raise NonFiniteDocumentError("geometry")
    # The attribute table, renumbered in the order faces first use it.
    raw = src["meta"].get("face_attrs") or []
    fa_src = np.asarray(src["face_attr"], dtype=np.int64)
    table: list = []
    table_index: dict = {}
    remap: dict = {}
    if len(fa_src):
        u, firsts = np.unique(fa_src, return_index=True)
        for k in u[np.argsort(firsts, kind="stable")].tolist():
            attrs = _face_attrs_from_json(raw[k]) if k >= 0 else None
            js = _face_attrs_json(SimpleNamespace(attrs=attrs)) \
                if attrs else None
            if js:
                key = _attrs_key(js)
                t = table_index.get(key)
                if t is None:
                    t = table_index[key] = len(table)
                    table.append(js)
                remap[k] = t
            else:
                remap[k] = -1
    keys = np.array(sorted(remap), dtype=np.int64)
    vals = np.array([remap[k] for k in keys.tolist()], dtype=np.int32)
    face_attr = vals[np.searchsorted(keys, fa_src)] if len(fa_src) else \
        np.zeros(0, dtype=np.int32)
    ne = len(plan.edges)
    arrays = {
        "pos": pos,
        "edges": index[:2 * ne].reshape(-1, 2),
        "rings": index[2 * ne:],
        "ring_sizes": np.asarray(sizes, dtype=np.int32),
        "ring_counts": np.asarray(counts, dtype=np.int32),
        "face_attr": face_attr.astype(np.int32),
    }
    flags = (plan.soft.astype(np.uint8) | (plan.hidden.astype(np.uint8) << 1))
    if plan.polygon is not None:
        flags |= plan.polygon.astype(np.uint8) << 2
    arrays["edge_flags"] = flags
    # (list.count: a generator over millions of edges took seconds to say no.)
    if plan.curve.count(None) != len(plan.curve):
        arrays["edge_curve"] = np.array(
            [-1 if c is None else c for c in plan.curve], dtype=np.int64)
    layer_table: list = []
    if plan.layer.count(None) != len(plan.layer):
        layer_index: dict = {}
        layers = np.full(ne, -1, dtype=np.int32)
        for i, l in enumerate(plan.layer):
            if l is not None:
                k = layer_index.get(l)
                if k is None:
                    k = layer_index[l] = len(layer_table)
                    layer_table.append(l)
                layers[i] = k
        arrays["edge_layer"] = layers
    meta = _write_geometry(arrays, table, layer_table, sink)
    if src["meta"].get("edge_materials"):
        import copy
        meta["edge_materials"] = copy.deepcopy(src["meta"]["edge_materials"])
    return meta


def save_scene(scene, path: Path, thumbnail: bytes | None = None,
               progress=None, *, fmt: str = "auto",
               link_dir=_DOC_FOLDER) -> dict:
    """Write ``scene`` to ``path``. Returns ``{"embedded", "missing"}``: how
    many texture images were packed into the document, and how many could not
    be read (those keep pointing at their original path). When some could
    not, ``"missing_files"`` lists them: ``{"path", "reason", "material"}``
    each, ``reason`` one of ``not_found``, ``no_permission``, ``not_image``,
    ``unreadable``.

    ``thumbnail``: the PNG bytes of a picture of the model, stored as
    ``thumbnail.png`` (see the module docstring). Anything that is not a
    PNG is left out — the document is written all the same.

    ``fmt`` is one of :data:`SAVE_FORMATS`. ``"auto"`` (the default) is the
    format 1 / 2 / 3 choice described in the module docstring. ``"json"``
    always writes indented plain JSON — see :func:`_write_plain_json`; it
    carries no picture (a PNG that changes on every save would be noise in
    every diff, and the plain layout is for version control).

    ``progress(fraction, stage)``, when given, is told the milestones of the
    write (PR #666).

    ``link_dir``: the folder a linked point cloud's relative path is
    written against (``georef.copc_cloud``) — the folder of ``path`` unless
    said otherwise: the auto-save writes into the user's data folder, and
    gives the real document's folder, or ``None`` for one never saved."""
    if fmt not in SAVE_FORMATS:
        raise ValueError(f"unknown save format {fmt!r}; "
                         f"one of {', '.join(SAVE_FORMATS)}")
    plain = fmt == "json"
    import gc

    # Mass object construction ahead, as in load_into and
    # formats.skp.apply_payload: the document tree of a big model is tens of
    # millions of small containers made in one go, and the generational GC
    # re-scanning that growing heap took 15 of the 36 s a 2.5 M-face model
    # needed to save. Collection is merely deferred: whatever cycles the
    # save leaves are reclaimed once it is re-enabled.
    _gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        if link_dir is _DOC_FOLDER:
            link_dir = Path(path).absolute().parent
        return _save_scene_inner(scene, path, thumbnail, progress, plain,
                                 link_dir)
    finally:
        if _gc_was_enabled:
            gc.enable()


def _save_scene_inner(scene, path: Path, thumbnail, progress, plain,
                      link_dir=None) -> dict:
    if progress:
        progress(0.1, "Serializing geometry…")
    # Decided BEFORE anything is serialized: a large document writes its
    # big meshes as binary blocks (format 3) and never builds their JSON.
    # Plain JSON never does: every mesh stays JSON lists.
    large = not plain and _live_element_count(scene) > _LARGE_DOCUMENT
    if large:
        from formats.igz_stream import SaveStream
        with SaveStream() as stream:
            return _save_document(scene, path, large=True, stream=stream,
                                  thumbnail=thumbnail, progress=progress,
                                  link_dir=link_dir)
    return _save_document(scene, path, large=False, thumbnail=thumbnail,
                          progress=progress, plain=plain, link_dir=link_dir)


def _loose(scene):
    """The loose mesh of a Scene, whatever group is open; a bare Mesh as is."""
    if not hasattr(scene, "mesh"):
        return scene
    loose = getattr(scene, "loose_mesh", None)
    return scene.mesh if loose is None else loose


def _save_document(scene, path, *, large, stream=None, thumbnail=None,
                   progress=None, plain=False, link_dir=None):
    # Accept a Scene or a bare Mesh (the M1 read-compat path feeds a Mesh).
    # With a group open ``scene.mesh`` is that group's mesh: the loose
    # geometry is ``loose_mesh`` (the autosave writes mid-edit; Save and
    # Export close every edit first).
    mesh = _loose(scene)
    geom = stream if large else None
    failed: dict = {}    # images that could not be packed (#1742)

    def mesh_json(mesh):
        block = _mesh_json(mesh, geom)
        if stream is not None:
            _, missing = _pack_textures(block, blobs=stream.blobs,
                                        resolved=stream.resolved,
                                        failed=failed)
            stream.missing += missing
            try:
                block = {key: stream.json(value) for key, value in block.items()}
            except ValueError:
                raise NonFiniteDocumentError(_non_finite_where(block)) from None
        return block

    payload = mesh_json(mesh)
    namespace = getattr(scene, "ifc_namespace", None)
    if namespace:
        payload["ifc_namespace"] = namespace
    if getattr(scene, "ifc_project", None):
        payload["ifc_project"] = dict(scene.ifc_project)
    groups = getattr(scene, "groups", None)
    kept = getattr(scene, "kept_components", None)
    if groups or kept:
        # Component prototypes: each shared instance mesh is written ONCE —
        # including the ones only NESTED placements reference, which is what
        # keeps a component's internal repetition (the hedge: 9600 faces
        # placed 48 times) from being written out 48 times over.
        proto_index: dict = {}
        protos: list = []

        def _entry(g):
            xf = getattr(g, "xform", None)
            if xf is not None:
                idx = proto_index.get(id(g.mesh))
                if idx is None:
                    idx = proto_index[id(g.mesh)] = len(protos)
                    protos.append(None)          # reserve: recursion is depth
                    protos[idx] = mesh_json(g.mesh)
                entry = {"proto": idx,
                         "xform": [float(x) for x in xf.data()]}
                # Group or component (issue #90): a group of groups and a
                # copied group carry a matrix too. Written for EVERY
                # instance — a file without the key is an older one, which
                # the reader tells apart its own way. Older readers ignore it.
                entry["component"] = bool(getattr(g, "component", True))
            else:
                entry = mesh_json(g.mesh)
            # The name — never written until 2026-09-11, so every reopened
            # document renumbered its groups and a "Pérgola" came back as
            # "Group 7". Older readers ignore the key.
            if getattr(g, "name", None):
                entry["name"] = g.name
            if getattr(g, "definition", None):
                # The definition's name, apart from this copy's own
                # (#199); older readers ignore it and show the copy's.
                entry["definition"] = str(g.definition)
            axes = getattr(g, "axes", None)
            if axes is not None:
                # A classic group's own axes (issue #44), column-major like
                # "xform"; older readers ignore the key.
                entry["axes"] = [float(x) for x in axes.data()]
            if getattr(g, "layer", None) is not None:
                entry["layer"] = g.layer
            if getattr(g, "ifc", None):
                tag = _ifc_json(g.ifc, g.name)
                if tag is not None:
                    entry["ifc"] = tag
            # True = legacy textured-quad face-me; "mesh" = a component whose
            # real geometry turns toward the camera — also while it stands
            # still for an open edit (Scene.stands_open), for an auto-save.
            bb = getattr(g, "billboard", False)
            if not bb and getattr(scene, "stands_open", None) is not None \
                    and scene.stands_open(g):
                bb = "mesh"
            if bb:
                entry["billboard"] = bb
            if getattr(g, "material", None):
                # The container's own paint (issue #47); older readers
                # ignore the key and show the faces in the default.
                entry["material"] = dict(g.material)
            if getattr(g, "text3d", None):
                # A 3D text keeps what it was made from, so it reopens
                # editable. Older readers ignore the key.
                entry["text3d"] = dict(g.text3d)
            if getattr(g, "array", None):
                # A live array keeps its recipe, so it reopens editable
                # (core/array.py). Older readers ignore the key and see
                # a plain group of copies.
                entry["array"] = json.loads(json.dumps(g.array))
            if getattr(g, "ext", None):
                # Extensions' parameters for this container (JSON-safe by
                # contract); older readers ignore the key.
                entry["ext"] = json.loads(json.dumps(g.ext, default=str))
            if getattr(g, "uid", None):
                # The identity a scene's hidden-object list names.
                entry["uid"] = g.uid
            if getattr(g, "hidden", False):
                entry["hidden"] = True
            if getattr(g, "locked", False):
                entry["locked"] = True          # older readers ignore it
            if not g.casts_shadows:
                entry["casts_shadows"] = False
            if not g.receives_shadows:
                entry["receives_shadows"] = False
            if getattr(g, "source", None):
                # The external file a component was loaded from (a model
                # resize keeps it at its size); older readers ignore it.
                entry["source"] = str(g.source)
            if getattr(g, "exploded", None):
                # An exploded view and each part's share of it, so the
                # document reopens able to reassemble (core/explode.py).
                # Older readers ignore both and see the parts where they
                # stand.
                entry["exploded"] = dict(g.exploded)
            if getattr(g, "explode_offset", None):
                entry["explode_offset"] = list(g.explode_offset)
            images = getattr(g, "images", None)
            if images:
                # Photos remain first-class image entities inside a group or
                # component.  The nested ``texture`` keys also make the
                # ordinary packer embed their source files in the .igz.
                entry["images"] = [image.to_dict() for image in images]
            kids = getattr(g, "children", None)
            if kids:
                entry["children"] = [_entry(c) for c in kids]
            return entry

        payload["groups"] = [_entry(g) for g in groups or ()]
        if kept:
            # Definitions kept with no copy placed: written like instances
            # through the SAME prototype table, so one still in use is not
            # written twice. Older readers ignore the key (and lose them).
            payload["kept_components"] = [_entry(t) for t in kept]
        if protos:
            payload["protos"] = protos
    layers = getattr(scene, "layers", None)
    if layers is not None and (len(layers) > 1 or any(
            not ly.visible or ly.locked or ly.has_style()
            for ly in layers)):
        payload["layers"] = [ly.to_dict() for ly in layers]
    # Older readers ignore both keys: new objects simply go to the default
    # layer there, and the layers show as one flat list.
    if getattr(scene, "active_layer", None):
        payload["active_layer"] = scene.active_layer
    folders = getattr(scene, "layer_folders", None)
    if folders:
        payload["layer_folders"] = list(folders)
    from core.layers import folder_parent
    parents = {f: folder_parent(scene, f) for f in folders or ()
               if folder_parent(scene, f)}
    if parents:
        payload["layer_folder_parents"] = parents
    own_lines = getattr(scene, "line_types", None)
    if own_lines:
        payload["line_types"] = {
            n: dict({"label": e.get("label", n), "pattern": list(e["pattern"])},
                    **{k: (list(e[k]) if k == "color" else e[k])
                       for k in ("text", "text_size", "text_at", "pieces",
                                 "color") if k in e})
            # An empty pattern is a continuous line of its own (#1465).
            for n, e in own_lines.items()
            if isinstance(e, dict)
            and isinstance(e.get("pattern"), (list, tuple))}
    if getattr(scene, "linetype_colors", None):
        payload["linetype_colors"] = {
            k: [round(float(c), 4) for c in v]
            for k, v in scene.linetype_colors.items()}
    if getattr(scene, "bricks", None):
        payload["bricks"] = {k: [round(float(v), 2) for v in size]
                             for k, size in scene.bricks.items()}
    patterns = getattr(scene, "hatch_patterns", None)
    if patterns:
        payload["hatch_patterns"] = {
            n: {"label": p.get("label", n), "families": p.get("families", [])}
            for n, p in patterns.items() if isinstance(p, dict)}
    views = getattr(scene, "saved_views", None)
    if views:
        payload["saved_views"] = [v.to_dict() for v in views]
    # The Scenes tab's folders (#1158). Older readers ignore both keys and
    # the "folder" of each scene: the scenes show as one flat list there.
    from core import scene_folders as SF
    scene_folders = SF.folders_of(scene)
    if scene_folders:
        payload["scene_folders"] = scene_folders
        parents = {f: SF.folder_parent(scene, f) for f in scene_folders
                   if SF.folder_parent(scene, f)}
        if parents:
            payload["scene_folder_parents"] = parents
    comps = getattr(scene, "compositions", None)
    if comps:
        payload["compositions"] = [c.to_dict() for c in comps]
    sheet_folders = getattr(scene, "sheet_folders", None)
    if sheet_folders:
        payload["sheet_folders"] = [f.to_dict() for f in sheet_folders]
    # Which branches of the side trees are folded (#1694). View state:
    # older readers ignore the key and open every tree as they always did.
    from core.tree_folds import to_payload as _folds
    tree_folds = _folds(scene)
    if tree_folds:
        payload["tree_folds"] = tree_folds
    sheet_sets = getattr(scene, "sheet_sets", None)
    if sheet_sets:
        payload["sheet_sets"] = [s.to_dict() for s in sheet_sets]
    dims = getattr(scene, "dimensions", None)
    # Angular dimensions go under a key of their own: a reader from before
    # them skips it, where the linear list would have turned each one into
    # a wrong linear dimension.
    angles = [d for d in dims or () if isinstance(d, AngleDimension)]
    dims = [d for d in dims or () if not isinstance(d, AngleDimension)]
    if angles:
        payload["angle_dimensions"] = [
            {**{k: [p.x(), p.y(), p.z()]
                for k, p in (("a", d.a), ("b", d.b), ("c", d.c), ("d", d.d),
                             ("offset", d.offset))},
             **({"layer": d.layer} if getattr(d, "layer", None) else {}),
             **({"text": d.text} if getattr(d, "text", None) else {})}
            for d in angles
        ]
    if dims:
        payload["dimensions"] = [
            {"a": [d.a.x(), d.a.y(), d.a.z()],
             "b": [d.b.x(), d.b.y(), d.b.z()],
             "offset": [d.offset.x(), d.offset.y(), d.offset.z()],
             **({"label_outside": True} if getattr(d, "label_outside", False) else {}),
             **({"kind": d.kind} if getattr(d, "kind", None) else {}),
             **({"axis": d.axis} if getattr(d, "axis", None) else {}),
             **({"layer": d.layer} if getattr(d, "layer", None) else {}),
             **({"text": d.text} if getattr(d, "text", None) else {})}
            for d in dims
        ]
    mats = getattr(scene, "materials", None)
    if mats:
        payload["materials"] = [m.to_dict() for m in mats.values()]
    style = getattr(scene, "dimension_style", None)
    if style:
        payload["dimension_style"] = dict(style)
    cam = getattr(scene, "camera_home", None)
    if isinstance(cam, dict) and _non_finite_where(cam) == "scene":
        payload["camera"] = dict(cam)      # what the author was looking at
    # A camera holding a NaN is left out instead of refusing the save: it is
    # only the view, and the file opens framed on the model (#485). The
    # geometry keeps its own guard below.
    views = getattr(scene, "views_home", None)
    if isinstance(views, dict) and _non_finite_where(views) == "scene":
        payload["views"] = dict(views)
    units = getattr(scene, "units", None)
    if isinstance(units, dict) and units != {"length": "m", "precision": 2}:
        payload["units"] = dict(units)     # only when not the metre default
    from core.units import model_variables
    variables = model_variables(scene)
    if variables:
        payload["variables"] = variables   # only when the model has some
    pdata = getattr(scene, "plugin_data", None)
    if pdata:
        # Extensions' data: JSON-safe by contract; a value that is not is
        # dropped with its key rather than breaking the save.
        import json as _json
        keep = {}
        for key, value in pdata.items():
            try:
                keep[str(key)] = _json.loads(_json.dumps(value))
            except (TypeError, ValueError):
                continue
        if keep:
            payload["plugin_data"] = keep
    scales = getattr(scene, "custom_scales", None)
    if scales:
        payload["custom_scales"] = [float(n) for n in scales]
    back = getattr(scene, "back_face_color", None)
    if back:
        payload["back_face_color"] = list(back)
    splanes = getattr(scene, "section_planes", None)
    if splanes and any(getattr(sp, "owner", None) is not None
                       for sp in splanes):
        # A group's planes are written where the group stands now, and go
        # with it: a group deleted takes its planes out of the file (#1776).
        from core.section import sync_owned_planes
        frames = sync_owned_planes(scene)
        splanes = [sp for sp in splanes
                   if getattr(sp, "owner", None) is None
                   or sp.owner in frames]
    sboxes = getattr(scene, "section_boxes", None)
    if sboxes:
        payload["section_boxes"] = [b.to_dict() for b in sboxes]
    if splanes or sboxes:
        if splanes:
            payload["section_planes"] = [sp.to_dict() for sp in splanes]
        vis = {}
        if not getattr(scene, "show_section_planes", True):
            vis["planes_hidden"] = True
        if not getattr(scene, "show_section_cuts", True):
            vis["cuts_hidden"] = True
        if vis:
            payload["section_view"] = vis
    shown = {}
    from core.live_cut import ghosts_shown
    if ghosts_shown(scene):          # not the live-cut tools' passing ghosts
        shown["objects"] = True
    if getattr(scene, "show_hidden_geometry", False):
        shown["geometry"] = True
    if shown:
        payload["hidden_view"] = shown       # View ▸ Hidden Objects / Geometry
    if not getattr(scene, "show_axes", True):
        payload["axes_hidden"] = True        # Camera ▸ Axes (shown is implicit)
    from core.grid import to_payload as _grid_payload
    grid = _grid_payload(scene)
    if grid is not None:
        payload["grid"] = grid               # View ▸ Grid (#780), once set
    dstyle = getattr(scene, "display_style", None)
    if dstyle is not None:
        from core.style import Style
        d = dstyle.to_dict()
        if d != Style().to_dict():   # default stays implicit (terse files)
            payload["display_style"] = d
    # Tools ▸ North without a location (with one, the datum carries it).
    north_deg = float(getattr(scene, "north_deg", 0.0) or 0.0)
    if north_deg:
        payload["north_deg"] = round(north_deg, 6)
    shadows = getattr(scene, "shadows", None)
    if shadows is not None:
        from core.sun import ShadowSettings
        d = shadows.to_dict()
        if d != ShadowSettings().to_dict():
            payload["shadows"] = d
    animation = getattr(scene, "animation", None)
    if animation is not None and animation.to_dict():
        payload["scene_animation"] = animation.to_dict()
    # Georeferencing datum (Track G) — optional block, written only when set so
    # ungeoreferenced documents stay terse and older readers ignore it.
    datum = getattr(scene, "georef", None)
    if datum is not None:
        payload["georef"] = {"datum": datum.to_dict()}
    # Base-map capture (Track G, G1). Only the capture rectangle and the
    # source, never the tiles — see TileLayer.to_dict.
    tile_layer = getattr(scene, "tile_layer", None)
    if tile_layer is not None:
        payload["tile_layer"] = tile_layer.to_dict()
    paths = getattr(scene, "geo_paths", None)
    if paths:
        payload["geo_paths"] = [p.to_dict() for p in paths]
    points = getattr(scene, "geo_points", None)
    if points:
        payload["geo_points"] = [p.to_dict() for p in points]
    labels = getattr(scene, "text_labels", None)
    if labels:
        payload["text_labels"] = [t.to_dict() for t in labels]
    guides = getattr(scene, "guides", None)
    if guides:
        # A guide at NaN is left out instead of refusing the save (#723):
        # it is only scaffolding, and the loader drops it anyway (#185).
        sound = [g for g in guides
                 if not hasattr(g, "is_finite") or g.is_finite()]
        # Circles under a key of their own: a version that knows only
        # guide lines read every entry of "guides" as one and refused the
        # whole document at the first circle (KeyError 'point'). It now
        # finds its lines where it looks and passes over the circles.
        lines = [g.to_dict() for g in sound
                 if not getattr(g, "is_circle", False)]
        circles = [g.to_dict() for g in sound
                   if getattr(g, "is_circle", False)]
        if lines:
            payload["guides"] = lines
        if circles:
            payload["guide_circles"] = circles
    # Reference images. Written BEFORE the packing step below on purpose:
    # each entry hangs its file under a "texture" key, so the same walk that
    # embeds face textures embeds the scans too.
    images = getattr(scene, "image_planes", None)
    if images:
        payload["image_planes"] = [im.to_dict() for im in images]
    # Images ride INSIDE the document (see the module docstring). Only a scene
    # that actually has textures pays for the container; everything else stays
    # plain JSON at format 1, readable by older builds.
    if progress:
        progress(0.6, "Packing textures…")
    if stream is None:
        blobs, missing = _pack_textures(payload, failed=failed)
    else:
        blobs, missing = _pack_textures(payload, blobs=stream.blobs,
                                        resolved=stream.resolved,
                                        failed=failed)
        missing += stream.missing
    # The photogrammetric survey (Track G, G6) rides inside the document too,
    # for the same reason the textures do: a reference mesh that lives in a
    # folder next to the .igz is one move away from being lost.
    survey = getattr(scene, "photo_mesh", None)
    if survey is not None and getattr(survey, "triangle_count", 0):
        from georef.photomesh import pack_mesh
        meta, survey_blobs = pack_mesh(survey)
        payload["photo_mesh"] = meta
        blobs.update(survey_blobs)
    # Point clouds travel inside the document for the same reason — all
    # but the linked COPC files, which stay where they are and are written
    # as their link (georef.copc_cloud), relative to ``link_dir``.
    clouds = getattr(scene, "point_clouds", None)
    if clouds:
        from georef.pointcloud import pack_clouds
        meta, cloud_blobs = pack_clouds(clouds, link_dir)
        if meta:
            payload["point_clouds"] = meta
            blobs.update(cloud_blobs)
    if plain:
        stats = _write_plain_json(path, payload, blobs, missing)
        if failed:
            stats["missing_files"] = _missing_report(failed)
        return stats
    embedded = len(blobs)
    if thumbnail and bytes(thumbnail[:8]) == _PNG_MAGIC:
        blobs[THUMBNAIL_ENTRY] = bytes(thumbnail)
    data = {
        "igz_format": (GEOMETRY_FORMAT if geom else
                       CONTAINER_FORMAT if blobs else PLAIN_FORMAT),
        "app_version": __version__,
        "scene": payload,
    }
    if progress:
        progress(0.8, "Writing file…")
    try:
        if large:
            doc = stream.document(data)
        else:
            doc = json.dumps(data, indent=2, allow_nan=False)
    except ValueError:
        # A NaN or an infinity in a coordinate (#185). Python would write
        # it as the bare word NaN — not JSON, and a broken shape for good.
        # Refuse, and leave the file on disk as it was.
        raise NonFiniteDocumentError(_non_finite_where(payload)) from None
    # Through a symbolic link, into the file it points at (the plain-JSON
    # layout above keeps its assets beside the path it was given).
    path = _link_target(Path(path))
    if blobs or geom:
        _write_container(path, doc, blobs, fast=large, deflated=geom)
    else:
        if stream is None:
            _write_atomic(path, doc.encode("utf-8"))
        else:
            _write_stream_atomic(path, doc.chunks())
    if progress:
        progress(1.0, "Saved")
    # ``embedded`` counts textures and survey blobs, not the thumbnail.
    stats = {"embedded": embedded, "missing": missing}
    if failed:
        # Which images stayed out, where they were expected and why: the
        # save dialog names them (#1742).
        stats["missing_files"] = _missing_report(failed)
    return stats


def _live_element_count(scene) -> int:
    """Faces + edges the document will hold: the loose mesh, and every
    distinct mesh of the groups (a component prototype is written once,
    however many times it is placed). Only list lengths."""
    from core.lazy_mesh import entity_count
    mesh = _loose(scene)
    total = entity_count(mesh)
    seen: set = set()
    stack = (list(getattr(scene, "groups", None) or ())
             + list(getattr(scene, "kept_components", None) or ()))
    while stack:
        g = stack.pop()
        m = getattr(g, "mesh", None)
        if m is not None and id(m) not in seen:
            seen.add(id(m))
            total += entity_count(m)
        stack.extend(getattr(g, "children", None) or ())
    return total


class NonFiniteDocumentError(ValueError):
    """The document holds a coordinate that is not a number; it is not
    written, so the file on disk keeps its last good version."""

    def __init__(self, where: str) -> None:
        from core.i18n import tr
        self.where = where
        super().__init__(tr(
            "The model has a point with invalid coordinates (not a number), "
            "so it was not saved and the file on disk keeps its last good "
            "version. Undo the last step and save again. Where: {where}",
            where=where))


def _non_finite_where(node, path: str = "scene") -> str:
    """The first place in the payload holding a NaN or an infinity."""
    import math as _math
    stack = [(node, path)]
    while stack:
        cur, here = stack.pop()
        if isinstance(cur, float) and not _math.isfinite(cur):
            return here
        if isinstance(cur, dict):
            stack.extend((v, f"{here} › {k}") for k, v in
                         reversed(list(cur.items())))
        elif isinstance(cur, (list, tuple)):
            stack.extend((v, f"{here}[{i}]") for i, v in
                         reversed(list(enumerate(cur))))
    return path


def _link_target(path: Path) -> Path:
    """The file a save writes: the one a symbolic link points at, so the
    link stays a link (the temp file + rename put a plain file in its
    place, and the linked file kept the old version)."""
    try:
        if path.is_symlink():
            return Path(os.path.realpath(path))
    except OSError:
        pass
    return path


def _replace(tmp: Path, path: Path) -> None:
    """``tmp.replace(path)``, the new file wearing the permissions of the
    one it replaces (a private 0600 document came back readable by the
    group, a read-only one writable). POSIX only: on Windows the bits are
    the read-only flag, and a replace onto a read-only file fails anyway."""
    if os.name == "posix":
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = None                     # a new document: the usual mode
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass                        # a drive without permissions
    tmp.replace(path)


def _write_atomic(path: Path, data: bytes) -> None:
    """Write via a sibling temp file + rename: a failure mid-write must not
    leave the user's existing document truncated."""
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_bytes(data)
        _replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def _write_container(path: Path, doc: str, blobs: dict,
                     fast: bool = False, deflated: dict | None = None) -> None:
    """The ZIP shape: ``document.json`` deflated, images stored as-is (PNG/JPG
    are already compressed — deflating them again costs time for nothing;
    only an HDR panorama is deflated too).
    ``fast`` deflates at level 1 (see ``_LARGE_DOCUMENT``). ``deflated``
    holds members compressed like the document — the geometry blocks."""
    import zipfile
    from formats.igz_stream import Fragment

    tmp = path.with_name(path.name + ".part")
    try:
        with zipfile.ZipFile(tmp, "w") as zf:
            def write(member, data, compression):
                info = zipfile.ZipInfo(member, date_time=_ZIP_EPOCH)
                info.compress_type = compression
                if isinstance(data, Fragment):
                    # Match writestr's headers, including its known size and
                    # Unix file permissions. A seekable archive needs no data
                    # descriptor and deflate is independent of write boundaries.
                    info.file_size = data.size
                    info.external_attr = 0o600 << 16
                    info._compresslevel = 1 if fast else None
                    with zf.open(info, "w") as dest:
                        for chunk in data.chunks():
                            dest.write(chunk)
                else:
                    zf.writestr(info, data, compresslevel=1 if fast else None)

            write(_DOC_ENTRY, doc, zipfile.ZIP_DEFLATED)
            for member in sorted(deflated or ()):
                write(member, deflated[member], zipfile.ZIP_DEFLATED)
            for member in sorted(blobs):
                # A Radiance .hdr (a 360° backdrop) is barely compressed by
                # its own run-length scheme: deflate it like the document.
                write(member, blobs[member],
                      zipfile.ZIP_DEFLATED if member.lower().endswith(".hdr")
                      else zipfile.ZIP_STORED)
        _replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _write_stream_atomic(path, chunks):
    """The same atomic replacement for a large, untextured JSON document."""
    tmp = path.with_name(path.name + ".part")
    try:
        with tmp.open("wb") as dest:
            for chunk in chunks:
                dest.write(chunk)
        _replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_thumbnail(path) -> bytes | None:
    """The PNG bytes of the picture stored in the document at ``path``, or
    ``None`` (a plain document, one saved without a picture, or not a
    document at all). Reads that one member — never the model."""
    import zipfile
    try:
        with open(path, "rb") as f:
            if f.read(4) != _ZIP_MAGIC:
                return None
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(THUMBNAIL_ENTRY)
            if info.file_size > _THUMBNAIL_MAX_BYTES:
                return None
            data = archive.read(info)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None
    return data if data[:8] == _PNG_MAGIC else None
def _assets_dir_for(path: Path) -> Path:
    return path.with_name(path.stem + _ASSETS_SUFFIX)


def _write_plain_json(path: Path, payload: dict, blobs: dict,
                      missing: int) -> dict:
    """The plain-JSON layout (see the module docstring): the document as
    indented JSON, its images as files in ``<name>.assets/``.

    The images go first and the document last, so a document on disk never
    names an image that is not there yet; images whose bytes did not change
    are not rewritten. Files left in the writer's own sub-folders that the
    document no longer names are deleted afterwards — a texture taken off
    must leave the repository too. Nothing else in the folder is touched."""
    assets = _assets_dir_for(path)
    for member in sorted(blobs):
        target = assets.joinpath(*member.split("/"))
        data = blobs[member]
        try:
            if target.is_file() and target.read_bytes() == data:
                continue
        except OSError:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(target, data)
    data = {"igz_format": PLAIN_FORMAT, "app_version": __version__,
            "layout": PLAIN_JSON_LAYOUT}
    if blobs:
        data["assets"] = assets.name
    data["scene"] = payload
    try:
        doc = json.dumps(data, indent=2, allow_nan=False)
    except ValueError:
        raise NonFiniteDocumentError(_non_finite_where(payload)) from None
    _write_atomic(path, doc.encode("utf-8"))
    _prune_assets(assets, set(blobs))
    return {"embedded": 0, "assets": len(blobs), "missing": missing}


def _prune_assets(assets: Path, keep: set) -> None:
    """Delete the files under the writer's sub-folders of ``assets`` that
    are not in ``keep`` (member names), then the folders left empty."""
    for sub in _ASSET_DIRS:
        folder = assets / sub
        if not folder.is_dir():
            continue
        for f in sorted(folder.rglob("*"), reverse=True):
            rel = f.relative_to(assets).as_posix()
            try:
                if f.is_file() and rel not in keep:
                    f.unlink()
                elif f.is_dir() and not any(f.iterdir()):
                    f.rmdir()
            except OSError:
                pass
        try:
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
    try:
        if assets.is_dir() and not any(assets.iterdir()):
            assets.rmdir()
    except OSError:
        pass


class _AssetFolder:
    """Reads a plain-JSON document's images from its ``<name>.assets/``
    folder with the one method the container's unpacking calls on a ZIP —
    ``read(member)``, ``KeyError`` when it is not there — so both layouts
    share it. A member name that would leave the folder is refused."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def read(self, member: str) -> bytes:
        if not isinstance(member, str) or member.split("/", 1)[0] \
                not in _ASSET_DIRS:
            raise KeyError(member)
        target = self.root.joinpath(*member.split("/")).resolve()
        if not target.is_relative_to(self.root) or not target.is_file():
            raise KeyError(member)
        return target.read_bytes()


def _in_worker(work, pump=None):
    """``work()`` — in a worker thread while ``pump`` keeps the window
    answering, when given. Reading a 3.3 GB document took 24 s in one call,
    and the desktop flagged IngeTrazo as «not responding» after five (Marco,
    01-10, the model of #158); the JSON parser and zlib let the main thread
    in."""
    if pump is None:
        return work()
    import threading
    box: dict = {}

    def run():
        try:
            box["data"] = work()
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            box["error"] = exc
    th = threading.Thread(target=run, daemon=True)
    th.start()
    while th.is_alive():
        th.join(0.1)
        pump()
    if "error" in box:
        raise box["error"]
    return box["data"]


def _native_blocks(meta) -> dict:
    """What :func:`_json_arrays` makes of a mesh block, from what the engine
    read of it (ingetrazo_core.json_mesh_blocks): the same arrays, the same
    attribute table in the same order."""
    import numpy as np
    from core.topology import _maximal_holes
    pos, flags, curves, layers, raw_names, sizes, counts, face_attr, \
        raw_attrs, multi = meta
    ne = len(flags)
    n_edge_pts = 2 * ne
    nf = len(counts)
    small = not _bulk_sized(ne, nf)
    # The names kept, numbered in the order they first come. Two spellings
    # of one name are one layer.
    names: dict = {}
    lut = []
    for text in raw_names:
        lay = json.loads(text)
        lut.append(-1 if small and not lay else names.setdefault(lay, len(names)))
    if names:
        layers = np.asarray(lut + [-1], dtype=np.int32)[layers]
    table = [json.loads(text, parse_constant=_note_constant)
             for text in raw_attrs]
    if len(multi):
        # Nested holes dropped, in Python like every other reader: only
        # these few faces pay for it.
        first_ring = np.cumsum(counts) - counts
        starts = n_edge_pts + np.cumsum(sizes) - sizes
        pieces = []
        keep_rings = np.ones(len(sizes), dtype=bool)
        new_counts = counts.copy()
        new_sizes = sizes.copy()
        at = 0
        for f in multi.tolist():
            r0 = int(first_ring[f])
            nr = int(counts[f])
            ends = starts[r0 + 1:r0 + nr] + sizes[r0 + 1:r0 + nr]
            lo, hi = int(starts[r0 + 1]), int(ends[-1])
            loops = [[QVector3D(*v) for v in pos[int(a):int(b)].tolist()]
                     for a, b in zip(starts[r0 + 1:r0 + nr].tolist(),
                                     ends.tolist())]
            kept = _maximal_holes(loops)
            pieces.append(pos[at:lo])
            flat = [(p.x(), p.y(), p.z()) for loop in kept for p in loop]
            if flat:
                pieces.append(np.asarray(flat, dtype=np.float64))
            at = hi
            keep_rings[r0 + 1 + len(kept):r0 + nr] = False
            new_sizes[r0 + 1:r0 + 1 + len(kept)] = [len(k) for k in kept]
            new_counts[f] = 1 + len(kept)
        pieces.append(pos[at:])
        pos = np.concatenate(pieces)
        sizes = new_sizes[keep_rings]
        counts = new_counts
    meta_out: dict = {"face_attrs": table}
    if names:
        meta_out["edge_layers"] = list(names)
    # In the dtypes of a format-3 block, for the arrays this stays alive as:
    # a saved point is a float32 written out in full, so nothing is lost
    # (hundreds of MB on the plant of #158). A value that is not one keeps
    # its double.
    pos32 = pos.astype(np.float32)
    if pos32.astype(np.float64).tobytes() == pos.tobytes():
        pos = pos32
    index = np.int32 if len(pos) < 2 ** 31 else np.int64
    return dict(
        meta=meta_out,
        pos=pos,
        edges=np.arange(n_edge_pts, dtype=index).reshape(-1, 2),
        flags=flags,
        curves=curves if (curves >= 0).any() else None,
        layers=layers if names else None,
        rings=np.arange(n_edge_pts, len(pos), dtype=index),
        sizes=sizes.astype(np.int32),
        counts=counts.astype(np.int32),
        face_attr=face_attr,
        sequential=small)


def _merge_native_attrs(src) -> None:
    """The last of :func:`_json_arrays` for an engine-read block: equal
    attributes are one table entry, and those that say nothing none. Run
    when the mesh is read, as _json_arrays is: textures unpacked by then."""
    import numpy as np
    table: list = []
    table_index: dict = {}
    lut = []
    for attrs in src["meta"]["face_attrs"]:
        if _face_attrs_from_json(attrs):
            key = json.dumps(attrs, sort_keys=True, default=str)
            k = table_index.get(key)
            if k is None:
                k = table_index[key] = len(table)
                table.append(attrs)
            lut.append(k)
        else:
            lut.append(-1)
    src["face_attr"] = np.asarray(lut + [-1], dtype=np.int32)[src["face_attr"]]
    src["meta"]["face_attrs"] = table


def _adopt_native_blocks(data, blocks) -> None:
    """Hang each block's arrays where the document left its number. The very
    places the engine looked (jsondoc.rs), no deeper."""
    def walk_group(raw):
        adopt(raw)
        for c in raw.get("children") if isinstance(raw.get("children"),
                                                   list) else ():
            if isinstance(c, dict):
                walk_group(c)

    def adopt(raw):
        n = raw.pop("_njb", None)
        if n is not None:
            raw["_arrays"] = _native_blocks(blocks[n])
    scene = data.get("scene")
    if not isinstance(scene, dict):
        return
    adopt(scene)
    for key, walk in (("protos", adopt), ("groups", walk_group),
                      ("kept_components", walk_group)):
        items = scene.get(key)
        for raw in items if isinstance(items, list) else ():
            if isinstance(raw, dict):
                walk(raw)


def _parse_native(raw: bytes):
    """A document's tree with its mesh blocks' arrays read by the engine
    (under ``"_arrays"``, for :func:`_load_mesh`), or ``None`` when it should
    go through the plain parser: the engine is off, the document is small, or
    anything in it is not plain enough (jsondoc.rs). The tree of a 3.3 GB
    document was 8.8 GB, for the loader to flatten into arrays and drop."""
    if len(raw) < _NATIVE_JSON_MIN:
        return None
    from core import _native
    mod = _native.native
    if mod is None or not hasattr(mod, "json_mesh_blocks"):
        return None
    got = mod.json_mesh_blocks(raw)
    if got is None:
        return None
    text, blocks = got
    was = _saw_nonfinite[0]
    try:
        data = json.loads(text.decode("utf-8"), parse_constant=_note_constant)
        _adopt_native_blocks(data, blocks)
    except Exception:  # noqa: BLE001 — the plain parser says what is wrong
        _saw_nonfinite[0] = was
        return None
    if _saw_nonfinite[0]:
        return None                      # _without_nonfinite reads the tree
    return data


def _parse_document(read, pump=None):
    """The tree of the document ``read()`` returns the bytes of (read in the
    worker too: inflating is most of the wait)."""
    def work():
        raw = read()
        data = _parse_native(raw)
        if data is not None:
            return data
        text = raw.decode("utf-8")
        del raw
        return json.loads(text, parse_constant=_note_constant)
    return _in_worker(work, pump)


def _read_member_flat(archive, name):
    """``archive.read(name)``. A long member goes into a buffer of its size,
    a piece at a time: read() grows its result as it inflates, and for an
    instant holds the whole of it twice (6.6 GB for the document of #158)."""
    info = archive.getinfo(name)
    if info.file_size < _NATIVE_JSON_MIN:
        return archive.read(name)
    buf = bytearray(info.file_size)
    view = memoryview(buf)
    at = 0
    with archive.open(info) as f:
        while at < len(buf):
            got = f.readinto(view[at:at + (1 << 24)])
            if not got:
                break
            at += got
    view.release()
    if at < len(buf):
        del buf[at:]
    return buf


def _read_document(path: Path, pump=None):
    """``(data, archive)`` for a document of either shape — the archive is
    ``None`` for a plain-JSON one, and stays open while the caller extracts
    embedded images."""
    raw = path.read_bytes()
    if not raw.startswith(_ZIP_MAGIC):
        return _parse_document(lambda: raw, pump), None
    import zipfile
    from core import zip_limits
    archive = zipfile.ZipFile(path)
    try:
        # Every later read (geometry blocks, textures, the survey) is from
        # this archive: one check covers them all.
        zip_limits.check(archive, path.name)
    except zipfile.BadZipFile:
        archive.close()
        raise
    try:
        data = _parse_document(lambda: _read_member_flat(archive, _DOC_ENTRY),
                               pump)
    except KeyError:
        archive.close()
        raise ValueError(
            f"{path.name} is not an IngeTrazo document (no {_DOC_ENTRY}).")
    return data, archive


def _read_members(archive, names: list) -> dict:
    """``{name: bytes}``, inflated side by side (zlib lets go of the
    interpreter; a big document has hundreds of blocks). A damaged member
    raises what it raises read alone, the first in ``names`` first."""
    if len(names) < 2:
        return {n: archive.read(n) for n in names}
    import os
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as ex:
        return dict(zip(names, ex.map(archive.read, names)))


def _unpack_photo_mesh(payload: dict, archive):
    """Rebuild the stored survey, or ``None`` when the document has none."""
    meta = payload.get("photo_mesh")
    if not meta:
        return None
    from georef.photomesh import unpack_mesh

    def read_blob(member: str) -> bytes:
        try:
            return archive.read(member)
        except KeyError:
            return b""

    return unpack_mesh(meta, read_blob)


def _unpack_point_clouds(payload: dict, archive, link_dir=None) -> list:
    """The stored point clouds; an empty list when the document has none.
    ``archive`` is ``None`` for a bare JSON document, which can only hold
    linked clouds (they need no member of their own)."""
    meta = payload.get("point_clouds")
    if not meta:
        return []
    from georef.pointcloud import unpack_clouds

    def read_blob(member: str) -> bytes:
        if archive is None:
            return b""
        try:
            return archive.read(member)
        except KeyError:
            return b""

    return unpack_clouds(meta, read_blob, link_dir)


def load_into(scene, path: Path, progress=None, *,
              link_dir=_DOC_FOLDER) -> None:
    """Replace ``scene`` contents with what's stored at ``path``.

    ``progress(fraction, text)``, when given, is called at the loader's
    milestones so the window can show a bar: a big document took seconds
    with nothing on screen and read as frozen (issue #59, @pacaeiro).

    ``link_dir``: the folder a linked point cloud's relative path is read
    against — the folder of ``path`` unless said otherwise: an auto-saved
    copy is read from the user's data folder, its links written against
    the real document's (``None``: only the absolute paths). Nothing is
    looked for on disk here (see ``georef.pointcloud.unpack_clouds``)."""
    if link_dir is _DOC_FOLDER:
        link_dir = Path(path).absolute().parent
    import gc

    # Mass object construction ahead — see formats.skp.apply_payload: the
    # generational GC re-scanning the growing heap can dominate big loads.
    _gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        _load_into_inner(scene, path, progress, link_dir)
    finally:
        if _gc_was_enabled:
            gc.enable()


#: Entities left out of the document being opened because a coordinate
#: is not a number (NaN / inf) — counted per load, reported on the scene.
_dropped_nonfinite = [0]
#: Whether the document text holds any NaN / Infinity at all. The JSON
#: parser reports them as it reads (``parse_constant``), so a clean
#: document — nearly every one — skips the per-coordinate check entirely.
_saw_nonfinite = [False]


def _note_constant(token: str) -> float:
    _saw_nonfinite[0] = True
    return float(token)


def _finite_points(*points) -> bool:
    try:
        return all(math.isfinite(float(c)) for p in points for c in p)
    except (TypeError, ValueError):
        return False


def _without_nonfinite(payload: dict) -> dict:
    """The mesh block minus the edges and faces with a NaN or infinite
    coordinate. One such corner made the WHOLE document unopenable
    («cannot convert float NaN to integer», #185): the rest of the model
    opens, the damaged pieces are left out and counted."""
    if not _saw_nonfinite[0]:
        return payload
    edges = [r for r in payload.get("edges", [])
             if _finite_points(r.get("a", ()), r.get("b", ()))]
    faces = [r for r in payload.get("faces", [])
             if _finite_points(*r.get("vertices", ()),
                               *(p for h in r.get("holes", []) for p in h))]
    dropped = (len(payload.get("edges", [])) - len(edges)
               + len(payload.get("faces", [])) - len(faces))
    if not dropped:
        return payload
    _dropped_nonfinite[0] += dropped
    return dict(payload, edges=edges, faces=faces)


def _normalize_text_curve_ids(payload: dict, geom: dict) -> None:
    """Map stored text curve identities to the engine's integer identities.

    JSON documents can carry named curves. Their segments must stay grouped,
    but the engine's counter and binary geometry writer require integer ids.
    Reserve the document's existing integers first, including binary meshes
    loaded later, so a name cannot collide with an existing numeric curve.
    """
    import core.mesh as _mesh_mod

    def group_meshes(groups, depth=0):
        for raw in groups:
            if not isinstance(raw, dict):
                continue
            # A placement uses its prototype, not any local geometry block.
            if raw.get("xform") is None or "proto" not in raw:
                yield raw
            if depth < 32:             # the same limit as _group_from
                yield from group_meshes(raw.get("children", []) or [],
                                        depth + 1)

    def meshes():
        yield payload
        yield from payload.get("protos", [])
        yield from group_meshes(payload.get("groups", []) or [])
        yield from group_meshes(payload.get("kept_components", []) or [])

    text_edges = []
    binary_meshes = []
    top = _mesh_mod._CURVE_COUNTER - 1
    for block in meshes():
        if "geom" in block:
            binary_meshes.append(block["geom"])
            continue
        for raw in block.get("edges", []):
            cid = raw.get("curve")
            if isinstance(cid, str):
                text_edges.append(raw)
            elif isinstance(cid, int):
                top = max(top, cid)
    if not text_edges:
        return                         # no extra scan of ordinary binary meshes

    for meta in binary_meshes:
        curves = _document_geometry_arrays(meta, geom).get("edge_curve")
        if curves is not None and curves.size:
            top = max(top, int(curves.max()))
    _mesh_mod._CURVE_COUNTER = top + 1
    ids: dict[str, int] = {}
    for raw in text_edges:
        name = raw["curve"]
        if name not in ids:
            ids[name] = Mesh.next_curve_id()
        raw["curve"] = ids[name]


def _load_into_inner(scene, path: Path, progress=None,
                     link_dir=None) -> None:
    def tick(frac, text):
        if progress is not None:
            progress(frac, text)

    _dropped_nonfinite[0] = 0
    _saw_nonfinite[0] = False

    tick(0.05, "Reading the document…")
    data, archive = _read_document(
        path, pump=(lambda: tick(0.1, "Reading the document…"))
        if progress is not None else None)
    survey = None
    clouds: list = []
    geom: dict = {}
    try:
        if archive is not None:
            # Format 3's binary geometry blocks, read while the archive is
            # open (it closes below).
            geom = _read_members(archive, [n for n in archive.namelist()
                                           if n.startswith(_GEOM_PREFIX)])
            tick(0.2, "Unpacking textures…")
            _unpack_textures(data.get("scene", {}), archive)
            # Rebuilt here, while the archive is still open — it closes below
            # and the survey's blobs live inside it.
            survey = _unpack_photo_mesh(data.get("scene", {}), archive)
            clouds = _unpack_point_clouds(data.get("scene", {}), archive,
                                          link_dir)
        elif isinstance(data.get("assets"), str):
            # The plain-JSON layout: the same members, from the folder
            # beside the document instead of from inside it. Only the
            # folder's own name counts — never a path somewhere else.
            folder = _AssetFolder(path.parent / Path(data["assets"]).name)
            tick(0.2, "Unpacking textures…")
            _unpack_textures(data.get("scene", {}), folder)
            survey = _unpack_photo_mesh(data.get("scene", {}), folder)
            clouds = _unpack_point_clouds(data.get("scene", {}), folder,
                                          link_dir)
        else:
            # A bare JSON document: its linked clouds, if any (an embedded
            # cloud always made the writer choose the container).
            clouds = _unpack_point_clouds(data.get("scene", {}), None,
                                          link_dir)
    finally:
        if archive is not None:
            archive.close()
    fmt = data.get("igz_format", 1)
    if fmt > CURRENT_FORMAT:
        raise ValueError(
            f"Document format v{fmt} is newer than this build (v{CURRENT_FORMAT})."
        )

    payload = data.get("scene", {})
    from core.ifc_identity import document_identity
    scene.ifc_namespace = document_identity(payload.get("ifc_namespace"), path)
    project = payload.get("ifc_project", {})
    scene.ifc_project = dict(project) if isinstance(project, dict) else {}
    _normalize_text_curve_ids(payload, geom)

    # A newly opened file is a new runtime target, including reopening the
    # same path. Invalidate queued bridge requests before replacing geometry.
    scene.document_id = uuid4().hex
    scene.mesh.clear()
    scene.selection.clear()
    scene.groups.clear()
    scene.geo_paths.clear()
    scene.geo_points.clear()
    scene.text_labels.clear()
    scene.dimensions.clear()
    scene.georef = None
    scene.saved_layout = ("json" if data.get("layout") == PLAIN_JSON_LAYOUT
                          else None)
    scene.photo_mesh = survey
    scene.point_clouds = clouds
    scene.tile_layer = None
    # The writer leaves a block out when it holds the default (no planes,
    # nothing hidden, no own scales…), so what the file does not bring is
    # reset here — or it leaked from the document open before (#602).
    from core.layers import DEFAULT_LAYER, Layer
    scene.layers = [Layer(DEFAULT_LAYER)]
    scene.active_layer = None
    scene.layer_folders = []
    scene.folder_parents = {}
    scene.hatch_patterns = {}
    scene.line_types = {}
    scene.linetype_colors = {}
    scene.bricks = {}
    scene.scene_folders = []
    scene.scene_folder_parents = {}
    scene.section_planes = []
    scene.section_boxes = []
    scene.show_section_planes = True
    scene.show_section_cuts = True
    scene.show_hidden_objects = False
    scene._live_cut_ghosts = False
    scene.show_hidden_geometry = False
    scene.show_axes = True
    scene.grid = None
    scene.custom_scales = []
    scene.back_face_color = None
    from core.scene import Scene
    scene.dimension_style = \
        Scene.__dataclass_fields__["dimension_style"].default_factory()

    tick(0.35, "Building geometry…")
    _load_mesh(scene.mesh, payload, geom)
    raw_layers = payload.get("layers")
    if raw_layers:
        from core.layers import DEFAULT_LAYER, Layer
        scene.layers = [Layer.from_dict(r) for r in raw_layers
                        if isinstance(r.get("name", ""), str)]
        if not any(ly.name == DEFAULT_LAYER for ly in scene.layers):
            scene.layers.insert(0, Layer(DEFAULT_LAYER))
    active = payload.get("active_layer")
    if isinstance(active, str) and scene.layer(active) is not None:
        scene.active_layer = active
    raw_folders = payload.get("layer_folders")
    if isinstance(raw_folders, list):
        scene.layer_folders = [f for f in raw_folders
                               if isinstance(f, str) and f]
    raw_parents = payload.get("layer_folder_parents")
    if isinstance(raw_parents, dict):
        scene.folder_parents = {f: p for f, p in raw_parents.items()
                                if isinstance(f, str) and isinstance(p, str)}
    from core.layers import load_line_types, load_linetype_colors
    load_line_types(scene, payload.get("line_types"))
    load_linetype_colors(scene, payload.get("linetype_colors"))
    from core.layers import load_bricks
    load_bricks(scene, payload.get("bricks"))
    raw_patterns = payload.get("hatch_patterns")
    if isinstance(raw_patterns, dict):
        from core.hatches import clean_families
        for name, raw in list(raw_patterns.items())[:500]:
            if not (isinstance(name, str) and name and isinstance(raw, dict)):
                continue
            families = clean_families(raw.get("families"))
            if families:
                label = raw.get("label")
                scene.hatch_patterns[name[:64]] = {
                    "label": label[:120] if isinstance(label, str) else name,
                    "families": families}
    raw_tiles = payload.get("tile_layer")
    if raw_tiles:
        from georef.tiles import TileLayer
        try:
            scene.tile_layer = TileLayer.from_dict(raw_tiles)
        except Exception:  # noqa: BLE001 — a bad block costs the map, not the file
            scene.tile_layer = None
    from core.materials import Material
    scene.materials = {}
    for raw in payload.get("materials", []):
        mat = Material.from_dict(raw)
        if mat.name:
            scene.materials[mat.name] = mat
    from core.saved_views import SavedView
    scene.saved_views = [SavedView.from_dict(r)
                         for r in payload.get("saved_views", [])]
    raw_sf = payload.get("scene_folders")
    if isinstance(raw_sf, list):
        scene.scene_folders = [f for f in raw_sf if isinstance(f, str) and f]
    raw_sfp = payload.get("scene_folder_parents")
    if isinstance(raw_sfp, dict):
        scene.scene_folder_parents = {
            f: p for f, p in raw_sfp.items()
            if isinstance(f, str) and isinstance(p, str)}
    from core.composition import Composicion
    scene.compositions = []
    for r in payload.get("compositions", []):
        # A sheet this version cannot rebuild must not take the model down
        # with it: keep the others, log the one that failed.
        try:
            scene.compositions.append(Composicion.from_dict(r))
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning(
                "sheet %r skipped: %s", r.get("name", "?"), exc)
    # The sheet explorer's folders. A file from before them has none: every
    # sheet at the top. repair() mends a damaged tree (a missing folder or
    # parent, a cycle, a duplicate id) so the file opens anyway.
    from core.sheet_folders import SheetFolder, repair
    scene.sheet_folders = [SheetFolder.from_dict(r)
                           for r in payload.get("sheet_folders", []) or []
                           if isinstance(r, dict)]
    repair(scene)
    from core.tree_folds import from_payload as _folds
    _folds(scene, payload.get("tree_folds"))
    # The sheet sets (#1519): none in a file from before them. Their
    # repair drops references to sheets the file does not have.
    from core import sheet_sets as _sets
    scene.sheet_sets = [_sets.SheetSet.from_dict(r)
                        for r in payload.get("sheet_sets", []) or []
                        if isinstance(r, dict)]
    _sets.repair(scene)
    proto_meshes: list = []
    import time as _time
    raw_protos = payload.get("protos", [])
    last = _time.monotonic()
    for k, raw in enumerate(raw_protos):
        m = Mesh()
        _load_mesh(m, raw, geom)
        proto_meshes.append(m)
        if _time.monotonic() - last > 0.25:
            # Thousands of components took 25 s here without a word to the
            # window, which the desktop reads as a hang (#158).
            tick(0.35 + 0.25 * k / max(1, len(raw_protos)),
                 "Building geometry…")
            last = _time.monotonic()
    names: list = []

    legacy_group_index = 0

    def _group_from(raw, depth=0):
        nonlocal legacy_group_index
        legacy_group_index += 1
        legacy_index = legacy_group_index
        name = raw.get("name") or None
        if name:
            names.append(name)
        if raw.get("xform") is not None and "proto" in raw:
            from PySide6.QtGui import QMatrix4x4
            group = Group(proto_meshes[int(raw["proto"])], name=name)
            vals = [float(x) for x in raw["xform"]]
            # data() is column-major; the constructor takes row-major.
            rm = [vals[col * 4 + row] for row in range(4) for col in range(4)]
            group.xform = QMatrix4x4(*rm)
        else:
            group = Group(name=name)
            _load_mesh(group.mesh, raw, geom)
        if isinstance(raw.get("axes"), list) and len(raw["axes"]) == 16:
            from PySide6.QtGui import QMatrix4x4
            vals = [float(x) for x in raw["axes"]]
            group.axes = QMatrix4x4(*[vals[col * 4 + row] for row in range(4)
                                      for col in range(4)])
        if raw.get("definition"):
            group.definition = str(raw["definition"])
        if layer_name(raw.get("layer")):
            group.layer = raw["layer"]
        if raw.get("ifc"):
            group.ifc = dict(raw["ifc"])
        if raw.get("billboard"):
            group.billboard = raw["billboard"]   # True | "mesh"
        if isinstance(raw.get("text3d"), dict):
            group.text3d = dict(raw["text3d"])
        if isinstance(raw.get("ext"), dict):
            group.ext = raw["ext"]
        if raw.get("uid"):
            group.uid = str(raw["uid"])
        else:
            # Pre-uid files must not generate new element IDs on every open.
            import uuid
            group.uid = uuid.uuid5(uuid.UUID(scene.ifc_namespace),
                                   f"legacy-group:{legacy_index}").hex
        if raw.get("hidden"):
            group.hidden = True
        if raw.get("locked"):
            group.locked = True
        group.casts_shadows = raw.get("casts_shadows") is not False
        group.receives_shadows = raw.get("receives_shadows") is not False
        if raw.get("source"):
            group.source = str(raw["source"])
        if isinstance(raw.get("material"), dict):
            group.material = dict(raw["material"])
        if isinstance(raw.get("exploded"), dict):
            group.exploded = dict(raw["exploded"])
        off = raw.get("explode_offset")
        if isinstance(off, list) and len(off) == 3:
            group.explode_offset = tuple(float(v) for v in off)
        from core.image_plane import ImagePlane
        group.images = [ImagePlane.from_dict(image)
                        for image in raw.get("images", [])
                        if isinstance(image, dict)]
        if depth < 32:              # a corrupt document must not spin
            group.adopt(_group_from(c, depth + 1)
                        for c in raw.get("children", []) or [])
        if raw.get("array") is not None:
            from core.array import valid_recipe
            if valid_recipe(raw["array"], group.children):
                group.array = dict(raw["array"])
        if "component" in raw:
            group.component = bool(raw["component"])
        elif any(isinstance(c, dict) and "xform" not in c
                 for c in raw.get("children", []) or []):
            # Saved before the key existed (issue #90): a container holding
            # a CLASSIC group can only be Make Group's — a .skp import
            # places every child with a matrix. A group, then.
            group.component = False
        return group

    # Every name the document itself stores, children included: the groups
    # it carries WITHOUT one are numbered continuing these, not the
    # session's counter — the same file must load to the same names
    # whatever was opened before it (issue #943).
    stored_names: list = []

    def _collect_name(raw, depth=0):
        if not isinstance(raw, dict):
            return
        if raw.get("name"):
            stored_names.append(raw["name"])
        if depth < 32:              # the same limit as _group_from
            for c in raw.get("children", []) or []:
                _collect_name(c, depth + 1)

    for raw in payload.get("groups", []) or []:
        _collect_name(raw)
    for raw in payload.get("kept_components", []) or []:
        _collect_name(raw)

    from core.group import document_name_scope
    raw_groups = payload.get("groups", []) or []
    with document_name_scope(stored_names):
        for i, raw in enumerate(raw_groups):
            if i % 50 == 0:
                tick(0.6 + 0.35 * i / max(1, len(raw_groups)),
                     "Placing groups…")
            scene.groups.append(_group_from(raw))
        scene.kept_components = [
            t for t in (_group_from(raw) for raw in
                        payload.get("kept_components", []) or []
                        if isinstance(raw, dict))
            if t.is_component()]
    tick(0.96, "Finishing…")
    if names:
        from core.group import reserve_group_names
        reserve_group_names(names)   # new groups never reuse a stored "Group N"

    # Until #765 every open-and-save doubled the dimensions: a file can hold
    # each one 128 times over (1024 entries for 8, reported). The copies
    # are identical entry for entry, so an entry equal to one already read
    # is dropped; two dimensions that differ in anything both stay.
    seen_dims: set = set()
    for raw in payload.get("dimensions", []):
        key = json.dumps(raw, sort_keys=True, default=str)
        if key in seen_dims:
            continue
        seen_dims.add(key)
        dim = Dimension(
            QVector3D(*raw["a"]), QVector3D(*raw["b"]),
            QVector3D(*raw["offset"]), layer=raw.get("layer") or None,
            text=raw.get("text") or None, axis=raw.get("axis") or None,
            kind=raw.get("kind"), label_outside=raw.get("label_outside", False))
        dim.bind(scene)         # the vertex at that spot is the one snapped to
        scene.dimensions.append(dim)
    for raw in payload.get("angle_dimensions", []):
        key = json.dumps(raw, sort_keys=True, default=str)
        if key in seen_dims:
            continue
        seen_dims.add(key)
        try:
            dim = AngleDimension(
                *(QVector3D(*raw[k]) for k in ("a", "b", "c", "d", "offset")),
                layer=raw.get("layer") or None, text=raw.get("text") or None)
        except (KeyError, TypeError, ValueError):
            continue                      # a damaged entry: leave it out
        dim.bind(scene)
        scene.dimensions.append(dim)

    # A document from before the ends could be chosen drew oblique ticks:
    # it keeps them. Only a NEW document is born with arrows.
    style = payload.get("dimension_style")
    scene.dimension_style.update(
        {"ends": "tick", **(style if isinstance(style, dict) else {})})
    cam = payload.get("camera")
    scene.camera_home = dict(cam) if isinstance(cam, dict) else None
    views = payload.get("views")
    scene.views_home = dict(views) if isinstance(views, dict) else None
    from core.units import model_units_of
    scene.units = model_units_of(payload)   # validated; absent = metres
    from core.units import model_variables
    scene.variables = model_variables(payload)   # validated; absent = none
    from core.grid import from_payload as _grid_from
    scene.grid = _grid_from(payload, scene.units.get("length", "m"))
    pdata = payload.get("plugin_data")
    scene.plugin_data = dict(pdata) if isinstance(pdata, dict) else {}
    scales = payload.get("custom_scales")
    if isinstance(scales, list):
        scene.custom_scales = [float(n) for n in scales
                               if isinstance(n, (int, float)) and n > 0]

    back = payload.get("back_face_color")
    if isinstance(back, list) and len(back) == 3:
        scene.back_face_color = tuple(float(c) for c in back)

    # Defaults stay implicit in the file (terse), so a document WITHOUT the
    # block must reset the field — otherwise the previous document's look or
    # sun leaks into the one being opened.
    from core.style import Style
    dstyle = payload.get("display_style")
    scene.display_style = (Style.from_dict(dstyle)
                           if isinstance(dstyle, dict) else Style())

    from core.sun import ShadowSettings
    shadows = payload.get("shadows")
    scene.shadows = (ShadowSettings.from_dict(shadows)
                     if isinstance(shadows, dict) else ShadowSettings())

    from core.scene_animation import SceneAnimation
    scene.animation = SceneAnimation.from_dict(payload.get("scene_animation"))

    raw_planes = payload.get("section_planes")
    if isinstance(raw_planes, list):
        from core.section import SectionPlane
        scene.section_planes = [SectionPlane.from_dict(r)
                                for r in raw_planes]
        # One active cut max per context — the model's, each group's
        # (#1776): keep the FIRST marked active.
        seen_active: set = set()
        for sp in scene.section_planes:
            owner = getattr(sp, "owner", None)
            if sp.active and owner in seen_active:
                sp.active = False
            if sp.active:
                seen_active.add(owner)
    raw_boxes = payload.get("section_boxes")
    if isinstance(raw_boxes, list):
        from core.section import SectionBox
        seen_active = False
        for raw_box in raw_boxes:
            try:
                box = SectionBox.from_dict(raw_box)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue                    # a damaged entry is left out
            # One cuts at a time: keep the FIRST marked to.
            box.active = box.active and not seen_active
            seen_active = seen_active or box.active
            scene.section_boxes.append(box)
    vis = payload.get("section_view")
    if isinstance(vis, dict):
        scene.show_section_planes = not vis.get("planes_hidden", False)
        scene.show_section_cuts = not vis.get("cuts_hidden", False)
    shown = payload.get("hidden_view")
    if isinstance(shown, dict):
        scene.show_hidden_objects = bool(shown.get("objects", False))
        scene.show_hidden_geometry = bool(shown.get("geometry", False))
    scene.show_axes = not bool(payload.get("axes_hidden", False))
    from core.sun import wrap_north_deg
    try:
        scene.north_deg = wrap_north_deg(float(payload.get("north_deg", 0.0)))
    except (TypeError, ValueError):
        scene.north_deg = 0.0


    from core.modeling_style import apply_modeling_visibility
    apply_modeling_visibility(scene)

    georef = payload.get("georef")
    if isinstance(georef, dict) and isinstance(georef.get("datum"), dict):
        scene.georef = SceneDatum.from_dict(georef["datum"])

    for raw in payload.get("geo_paths", []):
        scene.geo_paths.append(GeoPath.from_dict(raw))

    from georef.points import GeoPoint
    for raw in payload.get("geo_points", []):
        scene.geo_points.append(GeoPoint.from_dict(raw))

    from core.textlabel import TextLabel
    for raw in payload.get("text_labels", []):
        scene.text_labels.append(TextLabel.from_dict(raw))

    from core.guide import guide_from_dict
    scene.guides.clear()
    # Circles live in "guide_circles"; one found among the lines (a file
    # from a build that wrote them there) is read all the same.
    for raw in (list(payload.get("guides", []))
                + [dict(c, kind="circle")
                   for c in payload.get("guide_circles", [])]):
        # A guide at (nan, nan, nan) stalled every tool (#185): left out.
        if raw.get("kind") == "circle":
            radius = raw.get("radius", 0.0)
            finite = (_finite_points(raw.get("center", ()),
                                     raw.get("normal") or ())
                      and isinstance(radius, (int, float))
                      and math.isfinite(radius))
        else:
            finite = _finite_points(raw.get("point", ()),
                                    raw.get("direction") or (),
                                    raw.get("origin") or ())
        if not finite:
            _dropped_nonfinite[0] += 1
            continue
        scene.guides.append(guide_from_dict(raw))
    # What had to be left out, for the window to say so.
    scene.load_repairs = _dropped_nonfinite[0]

    from core.image_plane import ImagePlane
    scene.image_planes.clear()
    for raw in payload.get("image_planes", []):
        scene.image_planes.append(ImagePlane.from_dict(raw))

    if progress is not None:
        _release_in_steps(data, lambda: tick(0.98, "Finishing…"))
    data = payload = None
    scene.version += 1


def _bulky(node) -> bool:
    """A container worth taking apart before dropping: a long list, or a
    dict holding one (a group, a prototype, the scene). Coordinates and
    small face records just go with their parent."""
    if isinstance(node, list):
        return len(node) > 64
    if isinstance(node, dict):
        return any(isinstance(v, (list, dict)) and len(v) > 64
                   for v in node.values())
    return False


def _release_in_steps(data, pump) -> None:
    """Drop the parsed document a slice at a time, ``pump()`` between
    slices. Released in one go when the loader returned, the JSON tree of
    a 3.3 GB document — tens of millions of objects — kept the window from
    answering for 8 s, long enough for the desktop to call IngeTrazo «not
    responding» (#158)."""
    import time
    last = time.monotonic()
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in list(node):
                child = node.pop(key)
                if _bulky(child):
                    stack.append(child)
        elif isinstance(node, list):
            while node:
                child = node.pop()
                if _bulky(child):
                    stack.append(child)
                if time.monotonic() - last > 0.25:
                    pump()
                    last = time.monotonic()
        if time.monotonic() - last > 0.25:
            pump()
            last = time.monotonic()


def _face_attrs_from_json(raw) -> dict | None:
    attrs: dict = {}
    color = raw.get("color")
    if color is not None:
        attrs["color"] = list(color)
    texture = raw.get("texture")
    if texture is not None:
        attrs["texture"] = dict(texture)
    if layer_name(raw.get("layer")):
        attrs["layer"] = raw["layer"]
    if raw.get("ifc"):
        attrs["ifc"] = dict(raw["ifc"])
    if raw.get("opacity") is not None:
        attrs["opacity"] = float(raw["opacity"])
    if raw.get("hidden"):
        attrs["hidden"] = True
    if raw.get("mat"):
        attrs["mat"] = raw["mat"]
    back = raw.get("back")
    if isinstance(back, dict):
        attrs["back"] = dict(back)
    elif back is True:
        attrs["back"] = True
    return attrs or None


def _load_mesh_small(mesh, payload) -> None:
    """The plain per-entity walk — faster than the bulk pass's fixed NumPy
    cost for the many small groups a document can carry."""
    import core.mesh as _mesh_mod
    for raw in payload.get("edges", []):
        try:
            edge = mesh.add_edge(QVector3D(*raw["a"]), QVector3D(*raw["b"]))
        except ValueError:
            continue  # degenerate edge in the document — skip
        if raw.get("soft"):
            edge.soft = True
        if raw.get("hidden"):
            edge.hidden = True
        if raw.get("polygon"):
            edge.polygon = True
        if layer_name(raw.get("layer")):
            edge.layer = raw["layer"]
        if isinstance(raw.get("material"), dict):
            edge.material = _face_attrs_from_json(raw["material"])
        cid = raw.get("curve")
        if cid is not None:
            edge.curve = cid
            # Keep new curves unique after loading stored ids.
            if cid >= _mesh_mod._CURVE_COUNTER:
                _mesh_mod._CURVE_COUNTER = cid + 1
    for raw in payload.get("faces", []):
        verts = [QVector3D(*v) for v in raw["vertices"]]
        holes = [[QVector3D(*v) for v in loop] for loop in raw.get("holes", [])]
        face = mesh.add_face(verts, holes)
        attrs = _face_attrs_from_json(raw)
        if attrs:
            face.attrs.update(attrs)


def _restore_face_uids(mesh, identities) -> None:
    """Restore valid sparse identities; ignore unknown/damaged entries."""
    seen = set()
    faces = mesh.faces
    assigned = set()
    for pair in identities:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        index, uid = pair
        if (type(index) is int and 0 <= index < len(faces)
                and isinstance(uid, str) and uid and uid not in seen
                and index not in assigned):
            faces[index].uid = uid
            seen.add(uid)
            assigned.add(index)


def _load_mesh(mesh, payload, geom=None) -> None:
    """Read geometry and its optional identity table, including lazy meshes."""
    import copy
    raw = payload.get("face_uids")
    identities = [copy.deepcopy(pair) for pair in raw
                  if isinstance(pair, (list, tuple)) and len(pair) == 2
                  and type(pair[0]) is int and pair[0] >= 0
                  and isinstance(pair[1], str) and pair[1]] if isinstance(raw, list) else []
    _load_mesh_geometry(mesh, payload, geom)
    if not identities:
        return
    if "_deferred" in mesh.__dict__:
        # The document JSON is released in place after loading: own this list.
        mesh.__dict__["_deferred_source"]["meta"]["face_uids"] = identities
        build = mesh.__dict__["_deferred"]

        def identified(m):
            build(m)
            _restore_face_uids(m, identities)

        mesh.__dict__["_deferred"] = identified
    else:
        _restore_face_uids(mesh, identities)


def _load_mesh_geometry(mesh, payload, geom=None) -> None:
    """Rebuild a mesh from its JSON block in ONE bulk pass: every edge
    endpoint and face corner welds through :meth:`Mesh.bulk_weld` at once,
    then the edges and faces are created vectorized — the per-entity
    ``add_edge``/``add_face`` walk dominated opening big documents. Small
    groups take the plain walk (the bulk pass's fixed cost loses there).
    A format-3 block (``"geom"``) is read from ``geom``, the document's
    binary members."""
    import numpy as np
    import core.mesh as _mesh_mod
    from core.topology import _maximal_holes

    if "geom" in payload:
        _load_geometry(mesh, payload["geom"], geom or {})
        return

    src = payload.get("_arrays")
    if src is not None:
        _merge_native_attrs(src)
    else:
        payload = _without_nonfinite(payload)
    from core import _native
    if src is not None or (_native.wanted() and type(mesh) is _mesh_mod.Mesh):
        # A lazy mesh (experimental engine): its arrays now, its objects —
        # built by the very walk below — on first touch.
        if src is None:
            src = _json_arrays(payload)
        if src is not None:
            curves = src["curves"]
            if curves is not None and curves.size and \
                    int(curves.max()) >= _mesh_mod._CURVE_COUNTER:
                _mesh_mod._CURVE_COUNTER = int(curves.max()) + 1
            # Built from its own arrays, not from ``payload``: the loader
            # empties the document tree in place once it is read
            # (_release_in_steps), and a mesh built later from it came out
            # with no faces at all.
            def build(m, src=src):
                _load_mesh_json(m, _payload_from_arrays(src))
            if _mesh_mod.DeferredMesh.defer(mesh, build, len(src["counts"]),
                                            src):
                return
            if "_arrays" in payload:
                payload = _payload_from_arrays(src)
    _load_mesh_json(mesh, payload)


def _json_arrays(payload) -> dict | None:
    """A JSON mesh block as the arrays of a format-3 one (the deferred
    source core.lazy_mesh plans from), or ``None`` when it holds nothing.
    The points in the order both JSON readers weld them: every edge's two
    ends, then each face's ring and its holes (nested ones dropped first,
    as add_face and the bulk reader do)."""
    import numpy as np
    from core.topology import _maximal_holes
    raw_edges = payload.get("edges", [])
    raw_faces = payload.get("faces", [])
    small = not _bulk_sized(len(raw_edges), len(raw_faces))
    flat: list = []
    flags: list = []
    curves: list = []
    layers: list = []
    names: dict = {}
    for raw in raw_edges:
        flat.append(raw["a"])
        flat.append(raw["b"])
        flags.append((1 if raw.get("soft") else 0)
                     | (2 if raw.get("hidden") else 0)
                     | (4 if raw.get("polygon") else 0))
        cid = raw.get("curve")
        curves.append(-1 if cid is None else int(cid))
        lay = raw.get("layer")
        if not isinstance(lay, str):
            lay = None                  # a tag number, not a name (#1953)
        # The per-entity walk keeps a layer only when it is truthy, the
        # bulk one whenever it is present.
        if lay is None or (small and not lay):
            layers.append(-1)
        else:
            layers.append(names.setdefault(lay, len(names)))
    n_edge_pts = len(flat)
    ring_sizes: list = []
    ring_counts: list = []
    face_attr: list = []
    table: list = []
    table_index: dict = {}
    for raw in raw_faces:
        verts = raw["vertices"]
        holes = raw.get("holes", [])
        if len(holes) > 1:
            qholes = _maximal_holes(
                [[QVector3D(*v) for v in loop] for loop in holes])
            holes = [[(p.x(), p.y(), p.z()) for p in loop] for loop in qholes]
        ring_counts.append(1 + len(holes))
        ring_sizes.append(len(verts))
        flat.extend(verts)
        for loop in holes:
            ring_sizes.append(len(loop))
            flat.extend(loop)
        attrs = {k: v for k, v in raw.items()
                 if k not in ("vertices", "holes")}
        if _face_attrs_from_json(attrs):
            key = json.dumps(attrs, sort_keys=True, default=str)
            k = table_index.get(key)
            if k is None:
                k = table_index[key] = len(table)
                table.append(attrs)
            face_attr.append(k)
        else:
            face_attr.append(-1)
    if not flat:
        return None
    ne = len(raw_edges)
    meta: dict = {"face_attrs": table}
    import copy
    painted = [copy.deepcopy(raw) for raw in raw_edges
               if isinstance(raw.get("material"), dict)]
    if painted:
        meta["edge_materials"] = painted
    if names:
        meta["edge_layers"] = list(names)
    return dict(
        meta=meta,
        pos=np.asarray(flat, dtype=np.float64).reshape(-1, 3),
        edges=np.arange(2 * ne, dtype=np.int64).reshape(-1, 2),
        flags=np.asarray(flags, dtype=np.uint8),
        curves=(np.asarray(curves, dtype=np.int64)
                if any(c >= 0 for c in curves) else None),
        layers=(np.asarray(layers, dtype=np.int32) if names else None),
        rings=np.arange(n_edge_pts, len(flat), dtype=np.int64),
        sizes=np.asarray(ring_sizes, dtype=np.int64),
        counts=np.asarray(ring_counts, dtype=np.int64),
        face_attr=np.asarray(face_attr, dtype=np.int64),
        sequential=small)


def _payload_from_arrays(src) -> dict:
    """The JSON block :func:`_json_arrays` read, back from its arrays: the
    same points (the document's own floats), flags, curves, layers, rings
    (nested holes already dropped — dropping again keeps them) and face
    attributes, for :func:`_load_mesh_json`."""
    pos = src["pos"].tolist()
    names = edge_layer_names(src["meta"])
    flags = src["flags"].tolist()
    curves = src["curves"].tolist() if src["curves"] is not None else None
    layers = src["layers"].tolist() if src["layers"] is not None else None
    edges = []
    from core.mesh import edge_material_key
    paints = _edge_material_map(src["meta"])
    for i, (a, b) in enumerate(src["edges"].tolist()):
        raw = {"a": pos[a], "b": pos[b]}
        if flags[i] & 1:
            raw["soft"] = True
        if flags[i] & 2:
            raw["hidden"] = True
        if flags[i] & 4:
            raw["polygon"] = True
        if curves is not None and curves[i] >= 0:
            raw["curve"] = curves[i]
        if layers is not None and layers[i] >= 0:
            raw["layer"] = names[layers[i]]
        paint = paints.get(edge_material_key(pos[a], pos[b])) if paints else None
        if paint:
            raw["material"] = _face_attrs_json(SimpleNamespace(attrs=paint))
        edges.append(raw)
    rings = src["rings"].tolist()
    sizes = src["sizes"].tolist()
    table = src["meta"].get("face_attrs") or []
    faces = []
    c = r = 0
    for nr, k in zip(src["counts"].tolist(), src["face_attr"].tolist()):
        loops = []
        for _ in range(nr):
            loops.append([pos[i] for i in rings[c:c + sizes[r]]])
            c += sizes[r]
            r += 1
        raw = dict(table[k]) if k >= 0 else {}
        raw["vertices"] = loops[0]
        if len(loops) > 1:
            raw["holes"] = loops[1:]
        faces.append(raw)
    return {"edges": edges, "faces": faces}


def _load_mesh_json(mesh, payload) -> None:
    """:func:`_load_mesh` of a JSON block already cleared of non-finite
    points: the bulk pass, or the per-entity walk for a small one."""
    import numpy as np
    import core.mesh as _mesh_mod
    from core.topology import _maximal_holes

    raw_edges = payload.get("edges", [])
    raw_faces = payload.get("faces", [])
    if not _bulk_sized(len(raw_edges), len(raw_faces)):
        _load_mesh_small(mesh, payload)
        return
    flat: list = []
    for raw in raw_edges:
        flat.append(raw["a"])
        flat.append(raw["b"])
    n_edge_pts = len(flat)
    ring_sizes: list = []
    ring_counts: list = []
    attrs_list: list = []
    for raw in raw_faces:
        verts = raw["vertices"]
        holes = raw.get("holes", [])
        if len(holes) > 1:
            qholes = _maximal_holes(
                [[QVector3D(*v) for v in loop] for loop in holes])
            holes = [[(p.x(), p.y(), p.z()) for p in loop] for loop in qholes]
        ring_counts.append(1 + len(holes))
        ring_sizes.append(len(verts))
        flat.extend(verts)
        for loop in holes:
            ring_sizes.append(len(loop))
            flat.extend(loop)
        attrs_list.append(_face_attrs_from_json(raw))
    if not flat:
        return
    vobjs, inverse = mesh.bulk_weld(np.array(flat, dtype=np.float64))
    emap = None
    if raw_edges:
        flags = []
        max_curve = None
        for raw in raw_edges:
            cid = raw.get("curve")
            if cid is not None and (max_curve is None or cid > max_curve):
                max_curve = cid
            flags.append((bool(raw.get("soft")), cid, layer_name(raw.get("layer")),
                          bool(raw.get("hidden")),
                          _face_attrs_from_json(raw["material"])
                          if isinstance(raw.get("material"), dict) else None,
                          bool(raw.get("polygon"))))
        emap = mesh.add_edges_welded(
            vobjs, inverse[0:n_edge_pts:2], inverse[1:n_edge_pts:2], flags)
        # Keep new curves unique after loading stored ids.
        if max_curve is not None and max_curve >= _mesh_mod._CURVE_COUNTER:
            _mesh_mod._CURVE_COUNTER = max_curve + 1
    if ring_counts:
        mesh.add_faces_welded(vobjs, inverse[n_edge_pts:], ring_sizes,
                              ring_counts, attrs_list, edge_map=emap)


def _geometry_arrays(meta, blob: bytes) -> dict:
    """The arrays of a format-3 block, checked: known dtypes, inside the
    blob, and every index pointing at something that exists. A damaged or
    crafted document fails with a ValueError instead of building garbage."""
    import numpy as np

    def bad(why):
        return ValueError(f"damaged geometry block ({why})")

    layout = meta.get("arrays") if isinstance(meta, dict) else None
    if not isinstance(layout, dict):
        raise bad("no layout")
    out = {}
    for name, spec in layout.items():
        try:
            dtype, shape, offset = spec
            shape = tuple(int(n) for n in shape)
            offset = int(offset)
        except (TypeError, ValueError):
            raise bad(name) from None
        if dtype not in _GEOM_DTYPES or offset < 0 or any(n < 0 for n in shape):
            raise bad(name)
        count = 1
        for n in shape:
            count *= n
        size = count * np.dtype(dtype).itemsize
        if offset + size > len(blob):
            raise bad(name)
        out[name] = np.frombuffer(blob, dtype=dtype, count=count,
                                  offset=offset).reshape(shape)
    for name in ("pos", "edges", "rings", "ring_sizes", "ring_counts",
                 "face_attr", "edge_flags"):
        if name not in out:
            raise bad(f"missing {name}")
    pos = out["pos"]
    nv = len(pos)
    ne = len(out["edges"])
    if pos.ndim != 2 or pos.shape[1] != 3:
        raise bad("pos")
    if out["edges"].ndim != 2 or out["edges"].shape[1] != 2:
        raise bad("edges")
    for name in ("edges", "rings"):
        a = out[name]
        if a.size and (a.min() < 0 or a.max() >= nv):
            raise bad(name)
    sizes, counts = out["ring_sizes"], out["ring_counts"]
    if (sizes.size and sizes.min() < 1) or (counts.size and counts.min() < 1):
        raise bad("rings")
    if int(sizes.sum()) != len(out["rings"]) or int(counts.sum()) != len(sizes):
        raise bad("rings")
    n_attrs = len(meta.get("face_attrs") or ())
    fa = out["face_attr"]
    if len(fa) != len(counts) or (fa.size and (fa.min() < -1
                                               or fa.max() >= n_attrs)):
        raise bad("face_attr")
    n_layers = len(meta.get("edge_layers") or ())
    for name in ("edge_flags", "edge_curve", "edge_layer"):
        if name in out and len(out[name]) != ne:
            raise bad(name)
    el = out.get("edge_layer")
    if el is not None and el.size and (el.min() < -1 or el.max() >= n_layers):
        raise bad("edge_layer")
    return out


def _document_geometry_arrays(meta, geom: dict) -> dict:
    """Read and validate a mesh's referenced format-3 geometry block."""
    member = meta.get("member") if isinstance(meta, dict) else None
    blob = geom.get(member)
    if blob is None:
        raise ValueError(f"the document lost its geometry block {member!r}")
    return _geometry_arrays(meta, blob)


def _load_geometry(mesh, meta, geom: dict) -> None:
    """Rebuild a mesh from its format-3 block — the same weld and the same
    bulk edge/face creation as the JSON path, fed from arrays."""
    import copy

    import numpy as np
    import core.mesh as _mesh_mod

    # Owned, not borrowed: load_into empties the parsed document tree in
    # place (_release_in_steps) once it is read, and everything that reads
    # a still-deferred mesh — build, save, plans, the material tally —
    # reads this meta. A deep copy: the release also empties any attribute
    # dict holding a list of more than 64 entries. Same rule the JSON path
    # already follows: it builds from its own arrays, not from the payload.
    meta = copy.deepcopy(meta)

    a = _document_geometry_arrays(meta, geom)
    pos = a["pos"]
    edges, rings = a["edges"], a["rings"]
    sizes, counts = a["ring_sizes"], a["ring_counts"]
    face_attr = a["face_attr"]
    flags, curves, layers = (a["edge_flags"], a.get("edge_curve"),
                             a.get("edge_layer"))

    bad = ~np.isfinite(pos).all(axis=1)
    if bad.any():
        # Never written by this build (it refuses to save such a point),
        # but a damaged document opens like a JSON one: the pieces touching
        # the bad points are left out and counted (#185).
        keep_e = ~(bad[edges[:, 0]] | bad[edges[:, 1]])
        ring_bad = np.add.reduceat(bad[rings].astype(np.int64),
                                   np.cumsum(sizes) - sizes) > 0 \
            if len(sizes) else np.zeros(0, dtype=bool)
        face_bad = np.add.reduceat(ring_bad.astype(np.int64),
                                   np.cumsum(counts) - counts) > 0 \
            if len(counts) else np.zeros(0, dtype=bool)
        _dropped_nonfinite[0] += int((~keep_e).sum() + face_bad.sum())
        edges, flags = edges[keep_e], flags[keep_e]
        curves = curves[keep_e] if curves is not None else None
        layers = layers[keep_e] if layers is not None else None
        ring_face = np.repeat(np.arange(len(counts)), counts)
        keep_r = ~face_bad[ring_face]
        rings = rings[np.repeat(keep_r, sizes)]
        sizes, counts = sizes[keep_r], counts[~face_bad]
        face_attr = face_attr[~face_bad]
    if not len(pos) or not (len(edges) or len(counts)):
        return
    if curves is not None and curves.size:
        top = int(curves.max())
        if top >= _mesh_mod._CURVE_COUNTER:
            _mesh_mod._CURVE_COUNTER = top + 1

    from core import _native
    if _native.wanted():
        # Owned, not borrowed: a deferred mesh is built (or saved, or its
        # materials counted) after load_into has emptied the parsed tree in
        # place (_release_in_steps) — its face_attrs table came back empty
        # and the mesh lost every face, in the file too once saved (#1533).
        # (A pickle round trip: a deep copy, ~5× faster than copy's.)
        import pickle
        meta = pickle.loads(pickle.dumps(meta, pickle.HIGHEST_PROTOCOL))

    def build(mesh):
        _build_geometry(mesh, meta, pos, edges, flags, curves, layers,
                        rings, sizes, counts, face_attr)
    if not (_native.wanted()
            and _mesh_mod.DeferredMesh.defer(
                mesh, build, len(counts),
                dict(meta=meta, pos=pos, edges=edges, flags=flags,
                     curves=curves, layers=layers, rings=rings, sizes=sizes,
                     counts=counts, face_attr=face_attr))):
        build(mesh)


def _build_geometry(mesh, meta, pos, edges, flags, curves, layers, rings,
                    sizes, counts, face_attr) -> None:
    """The objects of a format-3 block: :func:`_load_geometry`'s second
    half, run at once or, for a lazy mesh, on its first touch."""
    import numpy as np

    vobjs, inverse = mesh.bulk_weld(pos.astype(np.float64))
    emap = None
    if len(edges):
        eflags = None
        if flags.any() or curves is not None or layers is not None:
            names = edge_layer_names(meta)
            soft = (flags & 1).astype(bool).tolist()
            hidden = (flags & 2).astype(bool).tolist()
            poly = (flags & 4).astype(bool).tolist()
            cl = (curves.tolist() if curves is not None
                  else [-1] * len(edges))
            ll = (layers.tolist() if layers is not None
                  else [-1] * len(edges))
            eflags = [(s, c if c >= 0 else None, names[l] if l >= 0 else None,
                       h, None, p)
                      for s, c, l, h, p in zip(soft, cl, ll, hidden, poly)]
        emap = mesh.add_edges_welded(vobjs, inverse[edges[:, 0]],
                                     inverse[edges[:, 1]], eflags)
    if len(counts):
        table = meta.get("face_attrs") or []
        attrs = [_face_attrs_from_json(table[k]) if k >= 0 else None
                 for k in face_attr.tolist()]
        mesh.add_faces_welded(vobjs, inverse[rings], sizes, counts, attrs,
                              edge_map=emap)
    _restore_edge_materials(mesh, meta)
