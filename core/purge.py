# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Purge unused — "Purgar sin usar", for layers and materials.

A layer is a LABEL an entity carries, never its owner (see core.layers), so
deleting the geometry cannot delete the tag: the layer you empty on purpose
to refill it must survive, and undo would have to resurrect it otherwise.
What every CAD offers instead is an explicit sweep, and this is ours.

It matters most right after an import. Marco brought a surveyed plaza in as
a reference, kept one flat drawing as a guide and deleted the rest — and the
document still carried the 13 layers and 47 materials of the big drawing,
invisible (the Materials panel builds its "In model" swatches from painted
faces, not from the registry) but saved into every ``.igz`` from then on.

The traversal descends into nested placements. ``Group.children`` are real
geometry that renders, picks and exports as part of its parent, so a name
used only inside one is IN USE — a sweep that walked ``scene.groups`` as a
flat list would delete a layer out from under a component's insides.
"""
from __future__ import annotations

from core.layers import DEFAULT_LAYER, layer_of


def iter_groups(groups):
    """Every group in ``groups``, nested placements included, each once.

    ``core.group.iter_placements`` is the canonical descent — unfiltered,
    which is what a sweep needs: a hidden group's layer is still in use, and
    so is a face-me billboard's (``Scene.placements`` drops both, on purpose,
    because it answers "what do I draw"). Instances share prototype meshes by
    identity, so ``seen`` keeps one from being counted twice.

    The same order as ``iter_placements`` (depth first, a parent before its
    children) without its matrices, which no caller here reads: composing
    one per nested placement was ~0.1 s a walk, and an edit in a model of
    40 105 groups walked them five times (layer counts, live cuts, the
    components tray; 06-12). A group met again is not descended again: its
    children are the same objects, met already.
    """
    seen: set[int] = set()
    stack = list(groups or ())
    stack.reverse()
    pop, push = stack.pop, stack.extend
    while stack:
        g = pop()
        k = id(g)
        if k in seen:
            continue
        seen.add(k)
        yield g
        children = getattr(g, "children", None)
        if children:
            push(reversed(children))


def _document_groups(scene) -> list:
    """The groups in the model plus the component definitions kept in the
    file with no copy placed (``scene.kept_components``): a material or a
    layer only a kept definition wears is still in use — purging it would
    strip the definition the user asked to keep."""
    return (list(getattr(scene, "groups", None) or ())
            + list(getattr(scene, "kept_components", None) or ()))


def iter_meshes(scene):
    """The loose mesh plus every group's mesh, each distinct mesh once.

    ``scene.loose_mesh`` rather than ``scene.mesh``: inside an open group
    edit the two differ, and sweeping the model while the user is in a group
    must still see the geometry they left outside.
    """
    seen: set[int] = set()
    meshes = [scene.loose_mesh]
    meshes += [g.mesh for g in iter_groups(_document_groups(scene))]
    for m in meshes:
        if m is not None and id(m) not in seen:
            seen.add(id(m))
            yield m


def _annotations(scene):
    for coll in ("dimensions", "text_labels", "image_planes",
                 "section_planes", "guides"):
        yield from (getattr(scene, coll, None) or ())


def layer_carriers(scene):
    """Every entity in the document that can carry a layer label: faces and
    edges of every mesh, every group (nested placements and kept definitions
    included), the annotations and the photogrammetric survey. What renaming
    or deleting a layer has to relabel — missing one leaves it tagged with a
    name that no longer exists."""
    for mesh in iter_meshes(scene):
        yield from mesh.faces
        yield from mesh.edges
    yield from iter_groups(_document_groups(scene))
    yield from _annotations(scene)
    photo = getattr(scene, "photo_mesh", None)
    if photo is not None:
        yield photo


def layer_counts(scene, *, photo: bool = True) -> dict[str, int]:
    """How many of :func:`layer_carriers` carry each layer name — without
    building a lazy mesh. Reading ``mesh.faces`` of a group the loader left
    unbuilt builds it: the Layers panel counting on every open built all
    888 of plaza's group meshes (95 MB more, release_check 0.5.11). A lazy
    mesh is counted from what it was read from: each edge's layer from its
    plan, each face's from the attribute table of its source."""
    from collections import Counter

    import numpy as np

    from core import lazy_mesh
    from core.mesh import Edge as _Edge, Face as _Face

    tally: Counter = Counter()          # raw names; None folds in at the end
    for mesh in iter_meshes(scene):
        plan = lazy_mesh.plan_of(mesh)
        if plan is None:
            # The plain mesh's own faces and edges read in place (a call to
            # layer_of each was ~0.1 s of every refresh in a 9 674-face
            # group, night of 19-11); the names fold into the default
            # below exactly as layer_of folds them. Anything else asks.
            faces, edges = mesh.faces, mesh.edges
            # Kept on the mesh while nothing says it changed (its serial,
            # counts and the marks a layer or paint change leaves): every
            # change of the scene counted the ~110 000 faces of a dozen
            # library models again, ~0.35 s after a hide (28-11).
            key = (getattr(mesh, "_mut_serial", None), len(faces),
                   len(edges), getattr(mesh, "_flags_gen", 0))
            keep = (key[0] is not None
                    and not getattr(mesh, "_attrs_dirty", False)
                    and mesh is not getattr(scene, "mesh", None))
            memo = getattr(mesh, "_layer_tally", None)
            if keep and memo is not None and memo[0] == key:
                tally.update(memo[1])
                continue
            own: Counter = Counter()
            if all(type(f) is _Face for f in faces):
                own.update(f.attrs.get("layer") for f in faces)
            else:
                own.update(layer_of(f) for f in faces)
            if all(type(e) is _Edge for e in edges):
                own.update(e.layer for e in edges)
            else:
                own.update(layer_of(e) for e in edges)
            tally.update(own)
            if keep:
                try:
                    mesh._layer_tally = (key, own)
                except AttributeError:
                    pass
            continue
        tally.update(plan.layer)
        src = mesh.__dict__["_deferred_source"]
        face_attr = src.get("face_attr")
        if face_attr is None:
            tally[None] += plan.nfaces
            continue
        # One pass over the face → attribute-row index (14 M faces on the
        # plant of #158: a Python loop per face was 0.5 s on every edit).
        table = src["meta"].get("face_attrs") or []
        rows = np.asarray(face_attr)
        per_row = np.bincount(rows[rows >= 0], minlength=len(table))
        tally[None] += int(rows.size - per_row.sum())
        for raw, n in zip(table, per_row.tolist()):
            if n:
                tally[(raw or {}).get("layer")] += n
    counts: dict[str, int] = {}

    def add(name, n=1):
        name = name or DEFAULT_LAYER
        counts[name] = counts.get(name, 0) + n

    for name, n in tally.items():
        add(name, n)
    for ent in iter_groups(_document_groups(scene)):
        add(layer_of(ent))
    for ent in _annotations(scene):
        add(layer_of(ent))
    survey = getattr(scene, "photo_mesh", None) if photo else None
    if survey is not None:
        add(layer_of(survey))
    return counts


def used_layers(scene) -> set[str]:
    """Every layer name something in the document carries — counted as the
    Layers panel counts, so a lazy group mesh is not built to answer (the
    «In use» and «Unused» filters ask on every edit). The survey's layer is
    left out, as it always was."""
    return {DEFAULT_LAYER} | set(layer_counts(scene, photo=False))


def layers_held_by_scenes(scene) -> set[str]:
    """Layer names a saved view switches off.

    An empty layer a scene deliberately hides is not litter — it is part of
    that scene's meaning, and modellers build plan/elevation scenes
    around tags they are about to fill. The sweep leaves them alone and says
    so, rather than quietly breaking a view.
    """
    held: set[str] = set()
    for view in getattr(scene, "saved_views", None) or ():
        held.update(getattr(view, "hidden_layers", None) or ())
    return held


def unused_layers(scene) -> list:
    """The :class:`core.layers.Layer` objects a purge would remove."""
    keep = used_layers(scene) | layers_held_by_scenes(scene)
    return [ly for ly in getattr(scene, "layers", None) or ()
            if ly.name != DEFAULT_LAYER and ly.name not in keep]


def used_materials(scene) -> set[str]:
    """Every registry material name a face wears (``attrs["mat"]``)."""
    used: set[str] = set()
    for mesh in iter_meshes(scene):
        for f in mesh.faces:
            name = f.attrs.get("mat")
            if name:
                used.add(name)
        for edge in mesh.edges:
            if edge.material and edge.material.get("mat"):
                used.add(edge.material["mat"])
    # A group's own paint (issue #47) lives on the group, not on its faces:
    # Purge used to delete a material that only a group wore (issue #133).
    from core.group import iter_placements
    for top in _document_groups(scene):
        for g, _m in iter_placements(top):
            paint = getattr(g, "material", None) or {}
            if paint.get("mat"):
                used.add(paint["mat"])
    return used


def unused_materials(scene) -> list[str]:
    """Registry material names no face wears, in registry order."""
    used = used_materials(scene)
    return [n for n in getattr(scene, "materials", None) or () if n not in used]
