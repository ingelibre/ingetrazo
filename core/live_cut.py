# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Live cuts: a hidden solid carves a hole that follows it.

Subtract throws its inputs away, so the hole can never change afterwards. A
live cut keeps them:

* the **target** group draws the result, and remembers its uncut geometry
  (``group.ext["live_cut"]["base"]``, so it copies and saves with the group);
* each **cutter** stays an ordinary group, hidden. Camera ▸ Hidden Objects
  shows it as a ghost and every tool works on it, which is the whole point:
  Move, Rotate and Scale reshape the hole with nothing new to learn.

Nothing is stored as a *change*. :func:`sync` looks at where things stand after
every command, undo and redo and recomputes what no longer matches, so an undo
needs no special case: putting a cutter back is enough to put its hole back.

Both target and cutters carry an identity matrix at least (an instance moves
by composing into ``xform``, leaving the mesh alone), which is how a moved wall
is told apart from a changed one. The geometry is kept in the target's frame.

Rules :func:`sync` follows:

* the target's matrix changed → its cutters go along, unless they moved the
  same way already (both selected);
* a cutter moved relative to the target → the hole is computed again;
* the target's mesh is not the result we made → it is a new base: the group
  was edited (:func:`open_base` opened it on its base) or that edit was undone;
* a cutter that stops being a solid, or would leave nothing → the last good
  result stays, and ``data["error"]`` says why, until it is fixed;
* a copy of the target (another uid) is plain geometry: the cutters are the
  original's.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter

from PySide6.QtGui import QMatrix4x4

from core import solids
from core.group import Group
from core.history import Command, _dirty_group_chunks, group_owner_list
from core.mesh import Mesh

CUT = "live_cut"
CUTTER = "live_cutter"
#: What a target's name becomes in nobody's eyes: the groups built on the way
#: to a result are thrown away, only their meshes stay.
_TEMP = "live cut"


# ---- Reading ---------------------------------------------------------------

#: Set on the scene while Hidden Objects is on only because a live-cut tool
#: or a picked-up cutter turned it on (tools/live_cut_tool.py): it goes off
#: by itself, and the file and the scenes keep it off.
GHOSTS = "_live_cut_ghosts"


def ghosts_shown(scene) -> bool:
    """Hidden Objects as the user chose it: on only if they turned it on."""
    return (bool(getattr(scene, "show_hidden_objects", False))
            and not getattr(scene, GHOSTS, False))


def cut_of(group) -> dict | None:
    """The live-cut data of a target, or ``None``."""
    ext = getattr(group, "ext", None)
    return ext.get(CUT) if isinstance(ext, dict) else None


def cutter_info(group) -> dict | None:
    """The record a cutter keeps of its target, or ``None``."""
    ext = getattr(group, "ext", None)
    return ext.get(CUTTER) if isinstance(ext, dict) else None


def cutters_of(scene, group) -> list:
    """The target's cutters still in the model."""
    data = cut_of(group)
    if not data:
        return []
    by_uid = scene.groups_by_uid()
    return [by_uid[u] for u in data["cutters"] if u in by_uid]


# ---- Fingerprints ----------------------------------------------------------

def _matrix(values) -> QMatrix4x4:
    return QMatrix4x4(*values)


def _values(m) -> list:
    """Row by row, the order :func:`_matrix` takes them back."""
    m = m if m is not None else QMatrix4x4()
    out: list = []
    for r in range(4):
        row = m.row(r)
        out += [row.x(), row.y(), row.z(), row.w()]
    return out


def _digest(points) -> str:
    text = repr(sorted({(round(x, 4) + 0.0, round(y, 4) + 0.0, round(z, 4) + 0.0)
                        for x, y, z in points}))
    return hashlib.sha1(text.encode("ascii")).hexdigest()


def _mesh_points(mesh, matrix=None):
    for f in mesh.faces:
        for ring in (f.vertices, *(f.holes or ())):
            for p in ring:
                q = p if matrix is None else matrix.map(p)
                yield q.x(), q.y(), q.z()


def mesh_sig(mesh) -> str:
    """Which geometry a mesh holds, however it was built or loaded."""
    return f"{len(mesh.faces)}:{_digest(_mesh_points(mesh))}"


def _cutter_sig(cutter, frame=None) -> str:
    """The cutter's geometry in the world, or in ``frame`` (a matrix taking
    world to the target's coordinates)."""
    m = cutter.xform
    if frame is not None:
        m = frame if m is None else frame * m
    return _digest(_mesh_points(cutter.mesh, m))


# ---- The base --------------------------------------------------------------

def _base_json(mesh) -> dict:
    """The mesh as plain data, in the form the document stores meshes."""
    from formats.igz import _mesh_json
    return json.loads(json.dumps(_mesh_json(mesh), default=str))


def base_mesh(data) -> Mesh:
    """A new mesh with the uncut geometry."""
    from formats.igz import _load_mesh
    mesh = Mesh()
    _load_mesh(mesh, copy.deepcopy(data["base"]))
    return mesh


# ---- Computing -------------------------------------------------------------

def _compute(data, cutters, to_local) -> Mesh:
    """Base minus cutters, as a new mesh in the target's coordinates. Raises
    :class:`solids.SolidError` when that cannot be done."""
    base = base_mesh(data)
    if not cutters:
        return base
    sources = solids._Sources()
    man = solids._to_manifold(Group(base, name=_TEMP), sources, 0)
    n_base = len(sources.attrs)
    for i, cutter in enumerate(cutters, 1):
        if not solids.is_solid(cutter):
            raise solids.SolidError("not a solid")
        placed = Group(cutter.mesh, name=_TEMP)
        placed.xform = (to_local * cutter.xform if cutter.xform is not None
                        else QMatrix4x4(to_local))
        man = man - solids._to_manifold(placed, sources, i)
    # A hole's sides are the target's material showing, not the cutter's: the
    # cutter is not there to be seen. Its paint would be a surprise.
    common = _most_common_attrs(sources.attrs[:n_base])
    for i in range(n_base, len(sources.attrs)):
        sources.attrs[i] = dict(common)
    loops = solids._loops_from(man, sources)
    if not loops:
        raise solids.SolidError("empty")
    return solids._group_from_loops(loops, sources, _TEMP, None).mesh


def _most_common_attrs(attrs) -> dict:
    if not attrs:
        return {}
    counts = Counter(json.dumps(a, sort_keys=True, default=str) for a in attrs)
    return json.loads(counts.most_common(1)[0][0])


# ---- Keeping up ------------------------------------------------------------

def sync(scene) -> bool:
    """Bring every live cut up to date. True when anything changed."""
    from core.purge import iter_groups
    groups = list(iter_groups(scene.groups))
    targets = [g for g in groups if cut_of(g) is not None]
    loose = [g for g in groups if cutter_info(g) is not None]
    if not targets and not loose:
        return False
    is_open = {id(n["group"]) for n in getattr(scene, "_edit_stack", ())}
    by_uid = {g.uid: g for g in groups}
    changed = False
    for g in targets:
        data = cut_of(g)
        if data.get("owner") != g.uid:      # a copy: plain geometry
            del g.ext[CUT]
            continue
        if id(g) not in is_open and _sync_target(g, data, by_uid):
            changed = True
    for c in loose:                         # a copy of a cutter: an object
        target = by_uid.get(cutter_info(c).get("target"))
        data = cut_of(target) if target is not None else None
        if data is not None and c.uid not in data["cutters"]:
            del c.ext[CUTTER]
            c.hidden = False
            changed = True
    if changed:
        _dirty_group_chunks(scene)
        scene.version += 1
    return changed


def _sync_target(target, data, by_uid) -> bool:
    cutters = [by_uid[u] for u in data["cutters"] if u in by_uid]
    if target.xform is None:
        target.xform = QMatrix4x4()
    dirty = False
    moved = False
    if mesh_sig(target.mesh) != data["result_sig"]:
        data["base"] = _base_json(target.mesh)
        dirty = True

    xform = _values(target.xform)
    if xform != data["xform"]:
        old = _matrix(data["xform"])
        inverse, ok = old.inverted()
        if ok:
            delta = target.xform * inverse
            for c in cutters:
                if data["world"].get(c.uid) == _cutter_sig(c):
                    c.xform = delta * (c.xform if c.xform is not None
                                       else QMatrix4x4())
                    moved = True
        data["xform"] = xform

    to_local, ok = target.xform.inverted()
    if not ok:
        return moved
    world = {c.uid: _cutter_sig(c) for c in cutters}
    rel = {c.uid: _cutter_sig(c, to_local) for c in cutters}
    data["world"] = world
    if rel != data["rel"]:
        dirty = True
    if not dirty:
        return moved
    try:
        result = _compute(data, cutters, to_local)
    except solids.SolidError as err:
        data["error"] = str(err)
        return moved
    data.pop("error", None)
    data["rel"] = rel
    data["result_sig"] = mesh_sig(result)
    target.mesh = result
    return True


# ---- Group edit ------------------------------------------------------------

def open_base(group) -> None:
    """Called on the way into a group. A target opens on its uncut geometry:
    editing the holes' edges would be lost at the next recompute. A cutter
    has to be seen to be edited; :func:`close_edit` hides it again."""
    data = cut_of(group)
    if data is not None:
        group.mesh = base_mesh(data)
    if cutter_info(group) is not None:
        group.hidden = False


def close_edit(group) -> None:
    """Called on the way out of a group."""
    if cutter_info(group) is not None:
        group.hidden = True


# ---- Commands --------------------------------------------------------------

class _Saved:
    """What a command may change on a group, to put back on undo."""

    def __init__(self, group) -> None:
        self.group = group
        self.mesh = group.mesh
        self.xform = group.xform
        self.component = group.component
        self.hidden = group.hidden
        self.ext = copy.deepcopy(group.ext)

    def restore(self) -> None:
        g = self.group
        g.mesh, g.xform = self.mesh, self.xform
        g.component, g.hidden = self.component, self.hidden
        g.ext = copy.deepcopy(self.ext)


class _CutCommand(Command):
    """Undo by putting every touched group back as it was."""

    def __init__(self) -> None:
        self._saved: list = []
        self._selection = None

    def _remember(self, scene, groups) -> None:
        self._saved = [_Saved(g) for g in groups]
        self._selection = set(scene.selection)

    def _done(self, scene) -> None:
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        for s in self._saved:
            s.restore()
        scene.selection = set(self._selection or ())
        self._done(scene)


class LiveCutCommand(_CutCommand):
    """``cutter`` starts cutting ``target``, and disappears from view. A
    target that has a cut already takes one more cutter."""

    def __init__(self, cutter, target) -> None:
        super().__init__()
        self.cutter = cutter
        self.target = target

    def prepare(self) -> None:
        """Raises :class:`solids.SolidError` if this cut cannot be made, so
        it reaches the caller (``History.execute`` swallows what ``do``
        raises). Trim computes it on copies and changes nothing."""
        if cutter_info(self.target) is not None or \
                cut_of(self.cutter) is not None:
            raise solids.SolidError("cutter in a cut")
        solids.run(solids.TRIM, [self.cutter, self.target])

    def do(self, scene) -> None:
        cutter, target = self.cutter, self.target
        if group_owner_list(scene, cutter) is not group_owner_list(
                scene, target):
            from core.history import CommandRejected
            raise CommandRejected("Both solids must be in the same place")
        self._remember(scene, (cutter, target))
        data = cut_of(target)
        if data is None:
            if target.xform is None:
                target.xform = QMatrix4x4()
            target.component = False        # it has its own mesh from now on
            target.ext = dict(target.ext or {})
            data = target.ext[CUT] = {
                "owner": target.uid, "cutters": [], "rel": {}, "world": {},
                "base": _base_json(target.mesh),
                "result_sig": mesh_sig(target.mesh),
                "xform": _values(target.xform)}
        if cutter.xform is None:
            cutter.xform = QMatrix4x4()
        cutter.component = False
        cutter.hidden = True
        cutter.ext = dict(cutter.ext or {})
        cutter.ext[CUTTER] = {"target": target.uid}
        data["cutters"].append(cutter.uid)
        scene.selection = {target}
        sync(scene)
        self._done(scene)


class ApplyCutCommand(_CutCommand):
    """The hole stays and stops being live: the target keeps the result as
    plain geometry and its cutters leave the model."""

    def __init__(self, target) -> None:
        super().__init__()
        self.target = target
        self._slots: list = []

    def do(self, scene) -> None:
        cutters = cutters_of(scene, self.target)
        self._remember(scene, (self.target, *cutters))
        self._slots = []
        for c in cutters:
            owner = group_owner_list(scene, c)
            if owner is not None:
                self._slots.append((owner, owner.index(c), c))
                owner.remove(c)
            scene.selection.discard(c)
        del self.target.ext[CUT]
        self._done(scene)

    def undo(self, scene) -> None:
        for owner, i, c in sorted(self._slots, key=lambda s: s[1]):
            owner.insert(min(i, len(owner)), c)
        super().undo(scene)


class RemoveCutCommand(_CutCommand):
    """The way back: the target is whole again and its cutters come back as
    the ordinary objects they were."""

    def __init__(self, target) -> None:
        super().__init__()
        self.target = target

    def do(self, scene) -> None:
        cutters = cutters_of(scene, self.target)
        self._remember(scene, (self.target, *cutters))
        self.target.mesh = base_mesh(cut_of(self.target))
        del self.target.ext[CUT]
        for c in cutters:
            del c.ext[CUTTER]
            c.hidden = False
        self._done(scene)
