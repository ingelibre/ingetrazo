# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""BIM tagging layer — semantics ON TOP of freeform geometry.

The project's non-negotiable principle: the modeller is push/pull
freedom, and BIM lives as *metadata applied to selected geometry* (the
BlenderBIM pattern), never as rigid Revit-style primitives. A tag turns a set
of faces (or a whole group) into a named IFC object; tagged objects feed the
quantity takeoff — and later the IFC export to IngePresupuestos. Untagged
geometry stays plain drawing.

Storage:
- loose faces: ``face.attrs["ifc"] = {"id": n, "uid": ..., "class": ..., "name": ...}``
  — the ``attrs`` dict already survives the engine's face churn (push/pull,
  rebuilds, heals) and serialises with the document, so tags are durable.
- groups: ``group.ifc = {"class": ..., "name": ...}`` (the group IS the
  object; its isolated mesh gives exact quantities).

Grouping never drops a tag: a tagged group nested in another, and tagged
faces that went into a group's mesh, are objects wherever they sit in the
tree, measured in world space. A tagged group is its geometry less what
its tagged descendants claim, so nothing is counted twice.

Quantities are computed honestly: any face set yields its AREA; VOLUME is
reported only when the set is watertight on its own (every edge of the set
bordered by exactly two faces of the set) — the guarantee the whole engine
exists to provide.
"""
from __future__ import annotations

import math

from PySide6.QtGui import QVector3D

from core.ifc_identity import new_identity

#: Curated civil/architecture classes (IFC4 names), then building parts and
#: MEP/HVAC/electrical equipment (#1293). Every class here has the same
#: attribute layout in IFC4 and IFC4X3_ADD2 and is not deprecated, so a tag
#: exports as itself instead of falling back to IfcBuildingElementProxy.
IFC_CLASSES = [
    "IfcWall", "IfcSlab", "IfcColumn", "IfcBeam", "IfcFooting",
    "IfcRoof", "IfcStair", "IfcRamp", "IfcDoor", "IfcWindow",
    "IfcRailing", "IfcCovering", "IfcPile", "IfcMember", "IfcSpace",
    "IfcReinforcingBar",
    # Building parts, furniture, assemblies and site.
    "IfcPlate", "IfcChimney", "IfcCurtainWall", "IfcShadingDevice",
    "IfcStairFlight", "IfcRampFlight", "IfcFurniture",
    "IfcSystemFurnitureElement", "IfcElementAssembly",
    "IfcDiscreteAccessory", "IfcMechanicalFastener", "IfcTransportElement",
    "IfcGeographicElement", "IfcBuildingElementProxy",
    # Piping, heating and plumbing; ducts and air; electrical.
    "IfcPipeSegment", "IfcPipeFitting", "IfcValve", "IfcPump", "IfcTank",
    "IfcBoiler", "IfcSpaceHeater", "IfcUnitaryEquipment", "IfcSolarDevice",
    "IfcFlowMeter", "IfcActuator", "IfcDuctSegment", "IfcDuctFitting",
    "IfcDamper", "IfcAirTerminal", "IfcSanitaryTerminal", "IfcWasteTerminal",
    "IfcDistributionChamberElement", "IfcCableSegment",
    "IfcCableCarrierSegment", "IfcElectricDistributionBoard",
    "IfcSwitchingDevice", "IfcOutlet", "IfcLightFixture",
    "IfcElectricAppliance",
]

#: Density of reinforcing steel, kg/m³ — the bar's weight is its volume
#: times this, as a takeoff bills it.
STEEL_DENSITY = 7850.0


#: Bumped by :func:`tag_faces` and :func:`untag_faces`, which change a
#: mesh's tags without the mesh's mutation serial knowing.
_TAG_EPOCH = 0


def _compose(base, m):
    if m is None:
        return base
    return m if base is None else base * m


def _placed_groups(groups, base=None):
    """``(group, base)`` for every group down the tree, depth first, with
    ``base`` the matrix its ancestors compose (``None`` while none of them
    carries one)."""
    for g in groups:
        yield g, base
        kids = getattr(g, "children", None)
        if kids:
            yield from _placed_groups(kids, _compose(base, getattr(g, "xform",
                                                                   None)))


def _group_meshes(scene):
    """Every group mesh in the document, each once (copies share theirs)."""
    seen: set = set()
    for g, _base in _placed_groups(scene.groups):
        if id(g.mesh) not in seen:
            seen.add(id(g.mesh))
            yield g.mesh


def _holds_face_tags(mesh) -> bool:
    """Whether any face of ``mesh`` is tagged — a lazy mesh answers from
    the document it was read from, without being built."""
    from core.mesh import face_attrs
    return any(a.get("ifc") for a in face_attrs(mesh))


def next_object_id(scene) -> int:
    """A fresh BIM object id (max existing + 1) — over the faces inside
    groups too, so ungrouping them never merges two objects."""
    from core.mesh import face_attrs
    top = 0
    for mesh in (scene.loose_mesh, *_group_meshes(scene)):
        for attrs in face_attrs(mesh):
            tag = attrs.get("ifc")
            if isinstance(tag, dict) and isinstance(tag.get("id"), int):
                top = max(top, tag["id"])
    return top + 1


def tag_faces(faces, ifc_class: str, name: str, obj_id: int) -> None:
    global _TAG_EPOCH
    _TAG_EPOCH += 1
    faces = list(faces)
    # Updating an existing local object preserves its token. Applying a new
    # local id creates a new object (including a deleted id reused later).
    previous = next((f.attrs["ifc"] for f in faces
                     if f.attrs.get("ifc", {}).get("id") == obj_id), None)
    # A legacy tag keeps the deterministic integer-id fallback until it is
    # removed; adding a UUID during a rename would change its GlobalId.
    token = previous.get("uid") if previous is not None else new_identity()
    for f in faces:
        import copy
        extra = {"delivery": copy.deepcopy(previous["delivery"])} if (
            previous and "delivery" in previous) else {}
        f.attrs["ifc"] = {"id": obj_id, "class": ifc_class, "name": name,
                          **({"uid": token} if token else {}), **extra}


def untag_faces(faces) -> None:
    global _TAG_EPOCH
    _TAG_EPOCH += 1
    for f in faces:
        f.attrs.pop("ifc", None)


def tag_group(group, ifc_class: str, name: str) -> None:
    import copy
    previous = group.ifc or {}
    extra = {"delivery": copy.deepcopy(previous["delivery"])} if "delivery" in previous else {}
    group.ifc = {"class": ifc_class, "name": name, **extra}


def untag_group(group) -> None:
    group.ifc = None


def _dict_tag(tag, owner=None) -> dict | None:
    """``tag`` as a dict: scripts assign ``ifc`` freely, and a bare class
    name must not stop the panel, the takeoff or the export (#1527)."""
    if isinstance(tag, dict):
        return tag
    from formats.igz import _ifc_json
    return _ifc_json(tag, owner)


def _tagged(faces) -> dict:
    """``{id: (tag, faces)}`` of the tagged ``faces``; a tag that is not a
    dict is made one."""
    by_id: dict = {}
    for f in faces:
        tag = f.attrs.get("ifc")
        if tag and not isinstance(tag, dict):
            tag = f.attrs["ifc"] = _dict_tag(tag)
        if tag:
            by_id.setdefault(tag.get("id"), (tag, []))[1].append(f)
    return by_id


def _by_tag_id(item) -> tuple:
    """Sort key of :func:`_tagged`'s items: ids are numbers, but for those a
    script wrote."""
    k = item[0]
    return (0, k, "") if isinstance(k, (int, float)) else (
        (0, 0, "") if not k else (1, 0, str(k)))


def face_set_area(faces) -> float:
    return sum(f.area() for f in faces)


def _loop_area(loop) -> float:
    """Planar area of a vertex loop (half the Newell normal's length)."""
    n = QVector3D(0.0, 0.0, 0.0)
    count = len(loop)
    for i in range(count):
        curr = loop[i].position
        nxt = loop[(i + 1) % count].position
        n = n + QVector3D(
            (curr.y() - nxt.y()) * (curr.z() + nxt.z()),
            (curr.z() - nxt.z()) * (curr.x() + nxt.x()),
            (curr.x() - nxt.x()) * (curr.y() + nxt.y()),
        )
    return 0.5 * n.length()


def face_net_area(f) -> float:
    """Face area with hole loops (door/window openings) subtracted."""
    net = getattr(f, "net_area", None)
    if callable(net):
        return net()
    area = f.area()
    for h in f.hole_loops:
        area -= _loop_area(h)
    return max(area, 0.0)


def face_set_volume(faces):
    """Volume enclosed by ``faces``, or ``None`` when the set is not
    watertight by itself. Signed tetrahedron sum over the set's triangles;
    closure = every edge of the set borders exactly two faces of the set.

    The tetrahedra are measured from the set's own first vertex and
    accumulated in Python floats (double precision). Summing from the
    world origin in ``QVector3D`` (single precision) instead makes the
    terms cancel out for geometry far from the origin — a column that
    reads exactly at the origin is already wrong by percent at 300 m
    and meaningless at kilometres (#1221). For a closed set the sum is
    the same from any reference point, so the set's own vertex costs
    nothing and keeps every term the size of the set itself."""
    faces = list(faces)
    if not faces:
        return None
    fset = set(faces)
    counts: dict = {}
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            n = len(lp)
            for i in range(n):
                key = frozenset((id(lp[i]), id(lp[(i + 1) % n])))
                counts[key] = counts.get(key, 0) + 1
    if any(c != 2 for c in counts.values()):
        return None
    total = 0.0
    ref = None
    for f in faces:
        for t0, t1, t2 in f.triangulate():
            if ref is None:
                ref = (t0.x(), t0.y(), t0.z())
            ax, ay, az = t0.x() - ref[0], t0.y() - ref[1], t0.z() - ref[2]
            bx, by, bz = t1.x() - ref[0], t1.y() - ref[1], t1.z() - ref[2]
            cx, cy, cz = t2.x() - ref[0], t2.y() - ref[1], t2.z() - ref[2]
            total += (
                ax * (by * cz - bz * cy)
                - ay * (bx * cz - bz * cx)
                + az * (bx * cy - by * cx)
            ) / 6.0
    return abs(total)


def _canonical_loop(loop, reverse: bool = False) -> tuple[int, ...]:
    """Lexicographically smallest cyclic rotation of ``loop``'s vertex ids."""
    ids = [id(v) for v in (reversed(loop) if reverse else loop)]
    if not ids:
        return ()
    lo = min(ids)
    if ids.count(lo) == 1:
        k = ids.index(lo)
        return tuple(ids[k:] + ids[:k])
    return min(tuple(ids[i:] + ids[:i]) for i, x in enumerate(ids) if x == lo)


def _face_loop_keys(face) -> tuple[tuple, tuple]:
    """``(forward_key, opposite_key)`` identifying a face's oriented boundary.

    The outer loop distinguishes face orientation; hole loops are matched
    independent of starting vertex, list order, and storage winding so two
    touching faces with the same opening pair cleanly via
    ``forward_key(b) == opposite_key(a)``.
    """
    outer_fwd = _canonical_loop(face.loop, reverse=False)
    outer_rev = _canonical_loop(face.loop, reverse=True)
    holes = tuple(sorted(
        min(_canonical_loop(h, reverse=False), _canonical_loop(h, reverse=True))
        for h in face.hole_loops if len(h) >= 3
    ))
    return (outer_fwd, holes), (outer_rev, holes)


def _drop_shared_faces(faces) -> list:
    """Drop matched pairs of identical faces with opposite winding.

    Touching layers in a multi-layer wall or slab meet at pairs of coincident
    faces looking in opposite directions. Removing those internal interfaces
    leaves the outer shell for quantity measurement without relaxing
    :func:`face_set_volume`'s strict 2-manifold contract used by IFC export,
    Solid Inspector, and delivery checks.
    """
    faces = list(faces)
    if len(faces) < 2:
        return faces
    pending: dict[tuple, list[int]] = {}
    dropped: set[int] = set()
    for idx, f in enumerate(faces):
        if len(f.loop) < 3:
            continue
        fwd, rev = _face_loop_keys(f)
        if fwd == rev:
            continue
        matches = pending.get(rev)
        if matches:
            dropped.add(matches.pop())
            dropped.add(idx)
        else:
            pending.setdefault(fwd, []).append(idx)
    if not dropped:
        return faces
    return [f for idx, f in enumerate(faces) if idx not in dropped]


def _group_signature(g, base=None) -> tuple:
    """What a tagged group's quantities depend on: its tag, the matrix its
    ancestors compose and, for every placement down its tree, the mesh,
    that mesh's mutation serial, the composed matrix and whether it is
    tagged (a tagged descendant is left out). Equal signatures measure the
    same."""
    from core.group import iter_placements
    tag = tuple(sorted((k, repr(v)) for k, v in (g.ifc or {}).items()))
    parts = []
    for placed, m in iter_placements(g, base):
        mesh = placed.mesh
        parts.append((id(mesh), getattr(mesh, "_mut_serial", None),
                      None if m is None else tuple(m.data()),
                      placed is not g and bool(getattr(placed, "ifc", None))))
    return (id(g), tag, tuple(parts))


def _untagged_part(g):
    """``g`` with its tagged descendants pruned — a stand-in
    :func:`core.group.world_mesh` folds like the group itself."""
    from types import SimpleNamespace
    return SimpleNamespace(
        mesh=g.mesh, xform=getattr(g, "xform", None),
        children=[_untagged_part(c) for c in getattr(g, "children", None)
                  or () if not getattr(c, "ifc", None)])


def _tagged_group_faces(g, base) -> list:
    """A tagged group's world-space faces: its own geometry and that of
    its nested placements, less the tagged ones (objects of their own)."""
    if (base is None and getattr(g, "xform", None) is None
            and not getattr(g, "children", None)):
        return list(g.mesh.faces)
    from types import SimpleNamespace

    from core.group import world_mesh
    from core.mesh import Mesh
    part = _untagged_part(g)
    if base is not None:
        part = SimpleNamespace(mesh=Mesh(), xform=base, children=[part])
    return list(world_mesh(part).faces)


def _moved_faces(faces, m) -> list:
    """``faces`` mapped through ``m`` into a mesh of their own, welded so a
    closed set stays closed for :func:`face_set_volume`."""
    from core.mesh import Mesh
    out = Mesh()
    moved = []
    for f in faces:
        nf = out.add_face([m.map(v) for v in f.vertices],
                          [[m.map(v) for v in h] for h in f.holes] or None)
        if nf is not None:
            nf.attrs.update(f.attrs)
            moved.append(nf)
    return moved


def _face_tags_in(mesh, memo, seen) -> dict:
    """``{id: (tag, faces)}`` of the tagged faces of a group's ``mesh``.
    With a ``memo``, a mesh known to hold none is not scanned again until
    it or a tag changes — the takeoff refreshes on every edit."""
    key = None
    if memo is not None:
        key = ("untagged", id(mesh), getattr(mesh, "_mut_serial", None),
               _TAG_EPOCH)
        seen.add(key)
        if key in memo:
            return {}
    by_id = _tagged(mesh.faces) if _holds_face_tags(mesh) else {}
    if key is not None and not by_id:
        memo[key] = True
    return by_id


def object_faces(obj: dict) -> list:
    """The world-space faces a :func:`collect_objects` entry is measured
    and exported from: the tagged loose faces, or the tagged group's mesh
    with its placement and nested placements applied (PR #984, BastelBaus:
    a moved group or component instance exported at its definition's
    origin)."""
    faces = obj.get("faces")
    return faces if faces is not None else obj["world_faces"]


def collect_objects(scene, memo: dict | None = None) -> list[dict]:
    """Every tagged BIM object in the document, with live quantities:
    ``{"key", "class", "name", "area", "volume" (or None), "faces"}``.
    ``faces`` are in world space; whole-group objects also carry ``group``.
    Loose-face objects group by tag id; each tagged group is one object, at
    any depth of the tree. Tagged faces inside a group's mesh are one
    object per group and tag id: ``"faces"`` (world space) plus ``"owner"``
    (the group) and ``"tag_id"`` — a tagged group's own mesh is that group's
    object, its face tags are not read twice.

    ``memo`` (a dict the caller keeps between calls) reuses a tagged
    group's object while its :func:`_group_signature` is unchanged, so an
    edit re-measures only what it touched (#857: 238 rebar bars took 25 s
    each time); entries no longer in the model are dropped from it."""
    out: list[dict] = []
    for obj_id, (tag, faces) in sorted(
            _tagged(scene.loose_mesh.faces).items(), key=_by_tag_id):
        out.append({
            "key": ("faces", obj_id),
            "class": tag.get("class", ""),
            "name": tag.get("name", ""),
            "area": face_set_area(faces),
            "volume": face_set_volume(_drop_shared_faces(faces)),
            "faces": faces,
        })
    seen = set()
    for g, base in _placed_groups(scene.groups):
        tag = getattr(g, "ifc", None)
        if tag and not isinstance(tag, dict):
            tag = g.ifc = _dict_tag(tag, g.name)
        if not tag:
            found = _face_tags_in(g.mesh, memo, seen)
            if not found:
                continue            # most groups: no matrix to compose
            m = _compose(base, getattr(g, "xform", None))
            for obj_id, (ftag, faces) in sorted(found.items(),
                                                key=_by_tag_id):
                if m is not None:
                    faces = _moved_faces(faces, m)
                out.append({
                    "key": ("group-faces", id(g), obj_id),
                    "class": ftag.get("class", ""),
                    "name": ftag.get("name", ""),
                    "area": face_set_area(faces),
                    "volume": face_set_volume(_drop_shared_faces(faces)),
                    "faces": faces,
                    "owner": g,
                    "tag_id": obj_id,
                })
            continue
        sig = None
        if memo is not None:
            sig = _group_signature(g, base)
            seen.add(sig)
            hit = memo.get(sig)
            if hit is not None and hit.get("group") is g:
                out.append(hit)
                continue
        # Quantities are world-space, and a component's nested placements
        # are part of the object being measured.
        faces = _tagged_group_faces(g, base)
        obj = {
            "key": ("group", id(g)),
            "class": tag.get("class", ""),
            "name": tag.get("name", ""),
            "area": face_set_area(faces),
            "volume": face_set_volume(_drop_shared_faces(faces)),
            # Consumers must use the same placed geometry as the quantities;
            # g.mesh alone loses instance transforms and nested placements.
            "faces": faces,
            "group": g,
            "world_faces": faces,
        }
        if memo is not None:
            memo[sig] = obj
        out.append(obj)
    if memo is not None:
        for sig in [k for k in memo if k not in seen]:
            del memo[sig]
    return out


#: Standard IFC4 quantity-set name per class (falls back to BaseQuantities).
QSET_NAMES = {
    "IfcWall": "Qto_WallBaseQuantities",
    "IfcSlab": "Qto_SlabBaseQuantities",
    "IfcColumn": "Qto_ColumnBaseQuantities",
    "IfcBeam": "Qto_BeamBaseQuantities",
    "IfcFooting": "Qto_FootingBaseQuantities",
    "IfcRoof": "Qto_RoofBaseQuantities",
    "IfcStair": "Qto_StairBaseQuantities",
    "IfcRamp": "Qto_RampBaseQuantities",
    "IfcDoor": "Qto_DoorBaseQuantities",
    "IfcWindow": "Qto_WindowBaseQuantities",
    "IfcRailing": "Qto_RailingBaseQuantities",
    "IfcCovering": "Qto_CoveringBaseQuantities",
    "IfcPile": "Qto_PileBaseQuantities",
    "IfcMember": "Qto_MemberBaseQuantities",
    "IfcSpace": "Qto_SpaceBaseQuantities",
    "IfcReinforcingBar": "Qto_ReinforcingElementBaseQuantities",
}

#: Budget unit each class is measured in (the metrado unit downstream tools
#: like IngePresupuestos bill by): m2 = surface partidas, m3 = concrete,
#: m = linear elements, und = counted units.
METRADO_UNIT = {
    "IfcWall": "m2", "IfcSlab": "m2", "IfcRoof": "m2", "IfcStair": "m2",
    "IfcRamp": "m2", "IfcCovering": "m2", "IfcSpace": "m2",
    "IfcColumn": "m3", "IfcBeam": "m3", "IfcFooting": "m3",
    "IfcPile": "m", "IfcMember": "m", "IfcRailing": "m",
    "IfcDoor": "und", "IfcWindow": "und",
    "IfcReinforcingBar": "kg",
}


def _extents(faces):
    """World-axis extents (dx, dy, dz) of a face set's vertices."""
    xs, ys, zs = [], [], []
    for f in faces:
        for lp in (f.loop, *f.hole_loops):
            for v in lp:
                p = v.position
                xs.append(p.x()), ys.append(p.y()), zs.append(p.z())
    if not xs:
        return 0.0, 0.0, 0.0
    return (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))


def _upward_net_area(faces, closed: bool) -> float:
    """Net area of the upward-facing faces (roof slopes, stair treads).
    On a watertight set normals are outward-consistent so the sign is
    trusted; on open sheets the winding is arbitrary, so |nz| decides."""
    total = 0.0
    for f in faces:
        nz = f.normal().z()
        if (nz if closed else abs(nz)) > 0.2:
            total += face_net_area(f)
    return total


def _face_width_height(f):
    """In-plane horizontal and vertical extents of a face — the honest
    OverallWidth/OverallHeight of a door or window drawn in any wall
    orientation. Falls back to bbox extents for horizontal faces."""
    n = f.normal()
    u = QVector3D.crossProduct(QVector3D(0.0, 0.0, 1.0), n)
    if u.length() < 1e-6:                       # face lies flat
        dx, dy, dz = _extents([f])
        return max(dx, dy), dz
    u = u.normalized()
    us = [QVector3D.dotProduct(v.position, u) for v in f.loop]
    zs = [v.position.z() for v in f.loop]
    return max(us) - min(us), max(zs) - min(zs)


def class_quantities(ifc_class: str, faces):
    """Standard per-class BaseQuantities from freeform geometry, honestly:
    every value is measured off the tagged faces (volume only when the set
    is watertight on its own), named as the IFC4 ``Qto_*`` sets so any
    downstream consumer — IngePresupuestos included — reads the metrado
    straight from the file.

    Returns ``(qset_name, entries, metrado)`` where ``entries`` is a list of
    ``(kind, name, value)`` with kind in {"area", "volume", "length",
    "weight"} and
    ``metrado`` is ``(value, unit)`` in the class's budget unit (value may
    be ``None`` when not computable, e.g. volume of an open set).

    A wall or a slab whose side, or a linear piece whose length, its shape
    does not say (:mod:`core.bim_shape`) has neither that quantity nor a
    metrado: none is better than a wrong one."""
    from core.bim_shape import axis_length, slab_side, wall_side
    faces = _drop_shared_faces(faces)
    unit = METRADO_UNIT.get(ifc_class, "m2")
    if not faces:
        return QSET_NAMES.get(ifc_class, "BaseQuantities"), [], (None, unit)
    volume = face_set_volume(faces)
    closed = volume is not None
    total = face_set_area(faces)
    dx, dy, dz = _extents(faces)
    big = max(faces, key=lambda f: f.area())
    entries: list[tuple[str, str, float]] = []

    def add(kind, name, value):
        if value is not None and value > 1e-9:
            entries.append((kind, name, float(value)))

    metrado = None
    if ifc_class == "IfcWall":
        # One side of the wall, whatever lines divide it and however it
        # turns; ``None`` for a shape that has no side to speak of.
        side_gross, side_net = wall_side(faces, volume) or (None, None)
        add("length", "Height", dz)
        if dz > 1e-9 and side_gross:
            add("length", "Length", side_gross / dz)
        if side_net and side_net > 1e-9 and closed:
            add("length", "Width", volume / side_net)
        add("area", "GrossSideArea", side_gross)
        add("area", "NetSideArea", side_net)
        add("volume", "GrossVolume", volume)
        metrado = side_net
    elif ifc_class == "IfcSlab":
        # One face of the slab, whole, whatever lines divide it.
        gross, net, perim = slab_side(faces, volume) or (None, None, None)
        add("length", "Perimeter", perim)
        if net and net > 1e-9 and closed:
            add("length", "Width", volume / net)
        add("area", "GrossArea", gross)
        add("area", "NetArea", net)
        add("volume", "GrossVolume", volume)
        metrado = net
    elif ifc_class in ("IfcRoof", "IfcStair", "IfcRamp"):
        up = _upward_net_area(faces, closed)
        add("length", "Length", max(dx, dy))
        add("area", "GrossArea", up)
        add("volume", "GrossVolume", volume)
        metrado = up
    elif ifc_class == "IfcColumn":
        add("length", "Length", dz)
        if dz > 1e-9 and closed:
            add("area", "CrossSectionArea", volume / dz)
        add("volume", "GrossVolume", volume)
        metrado = volume
    elif ifc_class == "IfcBeam":
        length = axis_length(faces)
        add("length", "Length", length)
        if length and length > 1e-9 and closed:
            add("area", "CrossSectionArea", volume / length)
        add("volume", "GrossVolume", volume)
        metrado = volume
    elif ifc_class == "IfcFooting":
        add("length", "Height", dz)
        add("area", "GrossSurfaceArea", total)
        add("volume", "GrossVolume", volume)
        metrado = volume
    elif ifc_class == "IfcPile":
        length = axis_length(faces, "upright")
        add("length", "Length", length)
        add("volume", "GrossVolume", volume)
        metrado = length
    elif ifc_class in ("IfcMember", "IfcRailing"):
        length = axis_length(
            faces, "level" if ifc_class == "IfcRailing" else "any")
        add("length", "Length", length)
        add("volume", "GrossVolume", volume)
        metrado = length
    elif ifc_class == "IfcReinforcingBar":
        # A straight bar (#495): its length is its axis', its
        # diameter the round section that holds its volume, its weight the
        # steel in it -- reinforcement is billed by the kilo.
        length = axis_length(faces)
        add("length", "Length", length)
        if closed and length and length > 1e-9:
            add("length", "NominalDiameter",
                2.0 * (volume / (math.pi * length)) ** 0.5)
        if closed:
            add("weight", "Weight", volume * STEEL_DENSITY)
            metrado = volume * STEEL_DENSITY
    elif ifc_class == "IfcCovering":
        net = sum(face_net_area(f) for f in faces)
        add("area", "GrossArea", total)
        add("area", "NetArea", net)
        metrado = net
    elif ifc_class in ("IfcDoor", "IfcWindow"):
        width, height = _face_width_height(big)
        add("length", "Width", width)
        add("length", "Height", height)
        add("area", "Area", face_net_area(big))
        metrado = 1.0
    elif ifc_class == "IfcSpace":
        floor = max((face_net_area(f) for f in faces
                     if abs(f.normal().z()) > 0.7), default=0.0)
        add("length", "Height", dz)
        add("area", "NetFloorArea", floor)
        add("volume", "GrossVolume", volume)
        metrado = floor
    else:
        add("area", "GrossArea", total)
        add("volume", "GrossVolume", volume)
        metrado = total
    if metrado is not None and metrado <= 1e-9:
        metrado = None
    return QSET_NAMES.get(ifc_class, "BaseQuantities"), entries, (metrado, unit)


def object_matches(obj: dict, query: str = "",
                   classes: set | None = None) -> bool:
    """Whether a takeoff object passes the BIM panel's filters: its class
    among ``classes`` (``None``: every class) and ``query`` (already
    casefolded) in its name, its class or its ``outline`` (the groups it
    sits in, «Group 1/Group 2») — with ``*`` and ``?`` as wildcards, as in
    the Browser."""
    from core.outliner import text_matches
    cls = obj.get("class", "")
    if classes is not None and cls not in classes:
        return False
    if not query:
        return True
    return any(text_matches(t, query) for t in (
        obj.get("name") or "", cls, cls.removeprefix("Ifc"),
        obj.get("outline") or ""))


def object_metrado(obj: dict) -> tuple:
    """``(metrado, unit)`` of a takeoff object — the class's budget
    measure — kept on the object, so a memoised one reuses it."""
    if "metrado" not in obj:
        # object_faces: world space, as PR #984 measures a placed group.
        obj["metrado"] = class_quantities(obj["class"],
                                          object_faces(obj))[2]
    return obj["metrado"]


def quantities_csv(scene, objects: list | None = None) -> str:
    """The takeoff table (metrado) as CSV — the pre-IFC bridge to
    IngePresupuestos: model → budget quantities in one export. ``metrado``
    is the per-class budget measure (wall face m², column m³, pile m,
    door und); area/volume stay as the raw shell numbers. ``area_m2`` is
    the gross shell area, openings included; ``net_area_m2``, last so the
    columns before it keep their place, leaves the holes out — the area
    the model report (:mod:`core.model_report`) reads (#1736). ``objects``
    (from :func:`collect_objects`) exports those alone — the rows the BIM
    panel shows; ``None``: every object of the model."""
    lines = ["class,name,metrado,unit,area_m2,volume_m3,net_area_m2"]
    for obj in collect_objects(scene) if objects is None else objects:
        metrado, unit = object_metrado(obj)
        met = "" if metrado is None else f"{metrado:.4f}"
        vol = "" if obj["volume"] is None else f"{obj['volume']:.4f}"
        net = sum(face_net_area(f) for f in object_faces(obj))
        name = (obj["name"] or "").replace('"', "'")
        lines.append(f"{obj['class']},\"{name}\",{met},{unit},"
                     f"{obj['area']:.4f},{vol},{net:.4f}")
    return "\n".join(lines) + "\n"
