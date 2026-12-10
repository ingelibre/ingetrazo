# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Insert another IngeTrazo document into the open one, as ONE component.

Like importing a .skp file: the whole file arrives as a single
component you place with a click — a pergola, an arch, a lamp post drawn
in their own files, brought into the plaza («quiero agregar mobiliario
que ya había trabajado como pérgolas, arco, luminaria… son archivos .igz»,
Marco, 2026-09-11).

What the file holds becomes the component's tree, nothing gets baked: its
loose geometry is the container's own mesh, its groups (with their own
children and matrices) its children — face-me sprites included (the torito
on the arch came with the arch). Only the app's own scale figure is left
behind: in a furniture file it is a reference, not furniture. A file that
is exactly one group inserts as that group.

Materials and layers cross over by name: a material whose name is taken
by a DIFFERENT recipe registers under "name (2)" and the faces that wear
it are restamped (see :func:`core.materials.register`); layers the file
uses and the document lacks are created, visible.
"""
from __future__ import annotations

import re

from core.group import Group, iter_placements
from core.layers import DEFAULT_LAYER, Layer, layer_of
from core.materials import register

#: The name a Group gives itself when nobody named it.
_AUTO_NAME = re.compile(r"^Group \d+$")


def is_scale_figure(group) -> bool:
    """The scale figure the app put in a fresh document — what inserting
    one document into another leaves out. Marked in ``ext`` since #655
    (any person, or the user's own picture); a file from before the mark
    is recognised by the picture the app used then (Sumari, then the
    Engineer from 26-09), since an older file carries no group names."""
    from core.scale_figure import LEGACY_IMAGES, is_marked
    if is_marked(group):
        return True
    if getattr(group, "billboard", False) is not True:
        return False
    if (group.name or "") == "Sumari":
        return True
    for f in group.mesh.faces:
        tex = (f.attrs or {}).get("texture") or {}
        path = str(tex.get("path", "")).replace("\\", "/")
        if path.rsplit("/", 1)[-1].endswith(LEGACY_IMAGES):
            return True
    return False


def component_from_scene(src, name: str):
    """The component a loaded document becomes, or ``None`` when the file
    holds no geometry at all. ``src`` is consumed: its meshes and groups
    move into the component (no copies)."""
    groups = [g for g in src.groups if not is_scale_figure(g)]
    mesh = src.mesh
    loose = bool(mesh.faces or mesh.edges)
    if not loose and not groups:
        return None
    if not loose and len(groups) == 1:
        comp = groups[0]
        if _AUTO_NAME.match(comp.name or ""):
            comp.name = name        # "Group 7" says nothing; the file does
        return comp
    if loose and not groups:
        return Group(mesh, name=name)
    comp = Group(mesh, name=name)
    comp.adopt(groups)          # a container is always an instance
    return comp


def _faces_of(comp):
    for g, _m in iter_placements(comp):
        yield from g.mesh.faces


def merge_materials(src_materials: dict, dst_materials: dict, comp) -> dict:
    """Register the file's materials in the document, restamping the
    component's faces where a name had to change. Returns the rename map."""
    renamed: dict = {}
    for old, mat in list(src_materials.items()):
        final = register(dst_materials, mat)
        if final != old:
            renamed[old] = final
    if renamed:
        for f in _faces_of(comp):
            a = f.attrs
            if not a:
                continue
            if a.get("mat") in renamed:
                a["mat"] = renamed[a["mat"]]
            back = a.get("back")
            if isinstance(back, dict) and back.get("mat") in renamed:
                back["mat"] = renamed[back["mat"]]
    return renamed


def ensure_layers(dst_scene, comp) -> list:
    """Create, visible, every layer the component's entities carry that
    the document does not have yet. Returns the names added."""
    have = {ly.name for ly in dst_scene.layers}
    needed: list = []

    def want(ent):
        n = layer_of(ent)
        if n != DEFAULT_LAYER and n not in have and n not in needed:
            needed.append(n)

    for g, _m in iter_placements(comp):
        want(g)
        for f in g.mesh.faces:
            want(f)
        for e in g.mesh.edges:
            want(e)
    for n in needed:
        dst_scene.layers.append(Layer(n))
    return needed


def import_document_as_component(dst_scene, src_scene, name: str):
    """The whole of ``src_scene`` as one component ready for placement in
    ``dst_scene``: materials merged, layers ensured. ``None`` = empty file."""
    comp = component_from_scene(src_scene, name)
    if comp is None:
        return None
    # Import is a new placement, even when the same .igz is inserted twice.
    # Keep source document/group identities out of the destination's objects.
    from core.group import new_uid
    for group, _matrix in iter_placements(comp):
        group.uid = new_uid()
    merge_materials(getattr(src_scene, "materials", {}) or {},
                    dst_scene.materials, comp)
    ensure_layers(dst_scene, comp)
    return comp


# ---- Reload a component from its file ------------------------------------
# A component inserted from a document remembers that file (``Group.source``)
# so it can be read again after the file was edited: every copy takes the
# new definition and stays where it is — the ground external references
# stand on.

#: How many entries a search of the library folders looks at, at most.
_SEARCH_BUDGET = 20000


def source_path(path) -> str:
    """What ``Group.source`` keeps for a file inserted from ``path``: the
    whole path, so the file can be read again."""
    from pathlib import Path
    p = Path(path)
    try:
        p = p.resolve()
    except OSError:
        pass
    return str(p)


def source_name(group) -> str:
    """The file name ``group`` was loaded from («silla.igz»), or ``""``.
    Documents written before the whole path was kept only hold the name."""
    src = getattr(group, "source", None)
    if not src:
        return ""
    return str(src).replace("\\", "/").rsplit("/", 1)[-1]


def _find_by_name(folder, name: str, budget: list):
    import os
    from pathlib import Path
    try:
        for root, dirs, files in os.walk(folder):
            budget[0] -= len(files) + len(dirs)
            for f in files:
                if f.casefold() == name.casefold():
                    return Path(root) / f
            if budget[0] <= 0:
                return None
    except OSError:
        return None
    return None


def source_file(group, document=None, folders=None):
    """The .igz file ``group``'s component can be reloaded from, or
    ``None``. Its kept path first; then, for a file moved or a document
    that only kept the name, a file of that name next to ``document`` (the
    open drawing's path) and in ``folders`` (My Library's, by default)."""
    from pathlib import Path
    src = getattr(group, "source", None)
    name = source_name(group)
    if not src or not name.lower().endswith(".igz"):
        return None                 # modelled here, or not a document
    p = Path(str(src))
    if p.is_absolute() and p.is_file():
        return p
    if document is not None:
        near = Path(document).parent / name
        if near.is_file():
            return near
    if folders is None:
        try:
            from core import user_library
            folders = user_library.folders()
        except Exception:  # noqa: BLE001 - no settings in a script
            folders = []
    budget = [_SEARCH_BUDGET]
    for folder in folders:
        hit = _find_by_name(folder, name, budget)
        if hit is not None:
            return hit
        if budget[0] <= 0:
            break
    return None


def placements_of(scene, mesh) -> list:
    """Every component instance whose definition's prototype is ``mesh``:
    the copies at the top of the model, those inside other groups and
    components at any depth, and the template kept in the file."""
    out: list = []
    seen: set = set()
    roots = list(getattr(scene, "groups", ()) or ())
    roots += list(getattr(scene, "kept_components", None) or ())
    for root in roots:
        for g, _m in iter_placements(root):
            if (g.mesh is mesh and id(g) not in seen
                    and getattr(g, "xform", None) is not None
                    and g.is_component()):
                seen.add(id(g))
                out.append(g)
    return out


def load_definition(dst_scene, path):
    """The component the document at ``path`` holds, ready to become a
    definition of ``dst_scene``: materials merged and layers ensured as an
    insert does, and always a component instance — a file of loose
    geometry too — at its own axes. ``None`` = the file holds no geometry.
    Raises when it cannot be read, before ``dst_scene`` changes."""
    from pathlib import Path
    from PySide6.QtGui import QMatrix4x4
    from core.scene import Scene
    from formats import igz
    path = Path(path)
    temp = Scene()
    igz.load_into(temp, path)
    comp = import_document_as_component(dst_scene, temp, path.stem)
    if comp is None:
        return None
    if comp.xform is None:
        comp.xform = QMatrix4x4()
    comp.component = True
    comp.source = source_path(path)
    return comp
