# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
# The per-copy matrix (move, then turn about a centre, the copy keeping
# its own reference point) is adapted from the Array extension by Pesi
# (github.com/PESI3D/ingetrazo-array), GPL-3.0-or-later.
"""Live arrays: an array that remembers how it was made.

``3x`` / ``/3`` typed after a Move- or Rotate-copy of groups or components
used to leave loose copies behind: twelve louvres instead of nine meant
deleting them and starting again. Now the original and its copies go into
one container — the array — whose ``array`` keeps the recipe: how many
copies, the step (a distance or an angle) and whether it repeats or
divides. Change any of them later (Entity Info) and the copies are laid
out again from the original, in one undo step; the recipe is saved in the
``.igz``. Explode gives back the plain copies of before.

The recipe, ``Group.array``::

    {"version": 1, "kind": "move" | "rotate",
     "count": 4,                    # copies, the original not counted
     "mode": "x" | "/",             # repeat the step | divide it
     "step": [x, y, z],             # move: the copy's offset
     "angle": 30.0, "center": [...], "axis": [...],   # rotate
     "frame": [16 floats],          # recipe space → container space
     "source": [uid, ...],          # the originals, laid out again
     "copies": [uid, ...]}          # what a re-layout replaces

The step is written in the space the tool worked in (the world's, for a
top-level array). ``frame`` carries it into the container's own space,
which changes when opening the container pushes its matrix down into the
children (``Scene._bake_container_xform``) — so the recipe stays true
wherever the array has been moved or turned since.
"""
from __future__ import annotations

import copy as _copy
from typing import Optional

from PySide6.QtGui import QMatrix4x4, QVector3D

from core.history import Command

MAX_COPIES = 10000          # a typo («10000x») must not freeze the app


# ---- The recipe -------------------------------------------------------------

def _vec(v) -> QVector3D:
    return QVector3D(float(v[0]), float(v[1]), float(v[2]))


def _list(v: QVector3D) -> list:
    return [float(v.x()), float(v.y()), float(v.z())]


def _matrix_list(m: QMatrix4x4) -> list:
    return [float(x) for x in m.data()]          # column-major, as Qt


def _matrix(values) -> QMatrix4x4:
    if not values or len(values) != 16:
        return QMatrix4x4()
    vals = [float(x) for x in values]
    # QMatrix4x4(*16) takes ROW-major values; ``data()`` gave column-major.
    return QMatrix4x4(*[vals[col * 4 + row] for row in range(4)
                        for col in range(4)])


def move_recipe(step: QVector3D, count: int, mode: str) -> dict:
    return {"version": 1, "kind": "move", "count": int(count),
            "mode": "/" if mode == "/" else "x", "step": _list(step)}


def rotate_recipe(center: QVector3D, axis: QVector3D, angle: float,
                  count: int, mode: str) -> dict:
    return {"version": 1, "kind": "rotate", "count": int(count),
            "mode": "/" if mode == "/" else "x", "angle": float(angle),
            "center": _list(center), "axis": _list(axis),
            "step": [0.0, 0.0, 0.0]}


def is_array(group) -> bool:
    rec = getattr(group, "array", None)
    return isinstance(rec, dict) and bool(rec.get("source"))


def _numbers(values, n: int) -> bool:
    return (isinstance(values, (list, tuple)) and len(values) == n
            and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                    and abs(v) < 1e12 for v in values))       # no nan, no inf


def valid_recipe(rec, children) -> bool:
    """Whether a recipe read from a document can be laid out again: numbers
    where numbers go, and an original among ``children``. One that cannot
    is dropped on loading, and the container is a plain group of copies."""
    if not isinstance(rec, dict) or rec.get("kind", "move") not in ("move", "rotate"):
        return False
    count = rec.get("count")
    if (not _numbers([count], 1) or count != int(count)
            or not 1 <= count <= MAX_COPIES or rec.get("mode", "x") not in ("x", "/")):
        return False
    for key, n in (("step", 3), ("center", 3), ("axis", 3), ("frame", 16)):
        if rec.get(key) is not None and not _numbers(rec[key], n):
            return False
    if rec.get("angle") is not None and not _numbers([rec["angle"]], 1):
        return False
    if rec.get("frame") and not _matrix(rec["frame"]).inverted()[1]:
        return False
    for key in ("source", "copies"):
        uids = rec.get(key)
        if not isinstance(uids, list) or not all(isinstance(u, str) for u in uids):
            return False
    if set(rec["source"]) & set(rec["copies"]):
        return False
    there = {c.uid for c in children or ()}
    return bool(there.intersection(rec["source"]))


FULL_TURN = 360.0


def is_full_turn(rec: dict) -> bool:
    """A polar array dividing the whole circle: the original and its
    copies go evenly all the way round, and the last copy does not land
    back on the original (8 posts around = 7 copies every 45°)."""
    return (rec.get("mode") == "/"
            and abs(abs(float(rec.get("angle") or 0.0)) - FULL_TURN) < 1e-6)


def _fraction(k: int, rec: dict) -> float:
    count = max(1, int(rec.get("count", 1)))
    if is_full_turn(rec):
        return k / float(count + 1)
    return k / float(count) if rec.get("mode") == "/" else float(k)


def copy_matrix(k: int, rec: dict) -> QMatrix4x4:
    """The matrix that takes the original to copy ``k`` (1-based), in the
    container's own space.

    The copy moves by its share of the step, then turns about the centre
    by its share of the angle — both at once is a helix (a spiral stair's
    treads). ``frame`` brings that from the recipe's space."""
    f = _fraction(k, rec)
    m = QMatrix4x4()
    m.translate(_vec(rec.get("step") or (0, 0, 0)) * f)
    angle = float(rec.get("angle") or 0.0) * f
    if abs(angle) > 1e-12:
        axis = _vec(rec.get("axis") or (0, 0, 1))
        if axis.length() > 1e-12:
            c = _vec(rec.get("center") or (0, 0, 0))
            m.translate(c)
            m.rotate(angle, axis.normalized())
            m.translate(-c)
    frame = _matrix(rec.get("frame"))
    if frame != QMatrix4x4():
        inv, ok = frame.inverted()
        if ok:
            m = frame * m * inv
    return m


def placed_copy(source, m: QMatrix4x4):
    """A copy of ``source`` placed by ``m``: an instance stays an instance
    of the same definition (edit one pillar, all of them change), a
    classic group gets its own mesh."""
    from core.group import carry_axes, copy_group, transformed_mesh
    g = copy_group(source)
    if g.xform is not None:
        g.xform = m * g.xform
    else:
        g.mesh = transformed_mesh(g.mesh, m)
        carry_axes(g, m)
    return g


def lay_out(sources, rec: dict) -> list:
    """The copies the recipe asks for, in order: every original, copy 1;
    every original, copy 2; …"""
    count = max(0, min(int(rec.get("count", 0)), MAX_COPIES))
    out = []
    for k in range(1, count + 1):
        m = copy_matrix(k, rec)
        out.extend(placed_copy(s, m) for s in sources)
    return out


def rebase_frame(group, xform: QMatrix4x4) -> None:
    """The container's matrix ``xform`` just went down into its children
    (opening it): the recipe's frame takes it on the left, so the step
    still points where the copies are."""
    rec = getattr(group, "array", None)
    if not isinstance(rec, dict):
        return
    rec["frame"] = _matrix_list(xform * _matrix(rec.get("frame")))


def swap_children(group, children, rec: dict, at: QMatrix4x4) -> None:
    """Give an array ``children`` and the recipe ``rec``, in the frame it has
    NOW. Opening an array pushes its matrix down into the children it holds
    and is no undo step: the ones that were outside, put aside when the
    frame was ``at``, take what it pushed meanwhile."""
    now = (group.array or {}).get("frame")
    frame = _matrix(now)
    if frame != at:
        inv, ok = at.inverted()
        if ok:
            inside = {id(c) for c in group.children or ()}
            m = frame * inv
            for c in children:
                if id(c) not in inside:
                    c.xform = (m * c.xform if c.xform is not None
                               else QMatrix4x4(m))
    rec = _copy.deepcopy(rec)
    rec.pop("frame", None)
    if now is not None:
        rec["frame"] = list(now)
    group.array = rec
    group.children[:] = children


def remap_uids(rec: dict, old_children, new_children) -> dict:
    """A copied array (Copy/Paste, a Move-copy of the array itself): its
    children got new uids, so the recipe names them instead."""
    rec = _copy.deepcopy(rec)
    table = {getattr(o, "uid", None): getattr(n, "uid", None)
             for o, n in zip(old_children or (), new_children or ())}
    for key in ("source", "copies"):
        rec[key] = [table.get(u, u) for u in rec.get(key) or ()]
    return rec


def sources_of(group) -> list:
    rec = getattr(group, "array", None) or {}
    wanted = set(rec.get("source") or ())
    return [c for c in (group.children or ()) if c.uid in wanted]


def copies_of(group) -> list:
    """The array's copies still inside it — the ones deleted by hand
    (open the array, select a copy, Delete) are not."""
    rec = getattr(group, "array", None) or {}
    wanted = set(rec.get("copies") or ())
    return [c for c in (group.children or ()) if c.uid in wanted]


def removed_copies(group) -> int:
    """How many copies the recipe lays out that are no longer there."""
    rec = getattr(group, "array", None) or {}
    return max(0, len(rec.get("copies") or ()) - len(copies_of(group)))


# ---- Commands ---------------------------------------------------------------

def _parent(scene, group):
    """The container ``group`` lives in: the open one, or None for the
    model's top level."""
    ctx = getattr(scene, "edit_group", None)
    if ctx is not None and group in (getattr(ctx, "children", None) or ()):
        return ctx
    return None


def _near(a, b) -> bool:
    return all(abs(x - y) < 1e-4 for x, y in zip(a.data(), b.data()))


def _leaf(group) -> QMatrix4x4:
    """Where ``group``'s first innermost part stands in the group's parent:
    opening the group leaves it as it is, opening the parent moves it."""
    m = QMatrix4x4()
    g = group
    while g is not None:
        if g.xform is not None:
            m = m * g.xform
        g = g.children[0] if g.children else None
    return m


class MakeArrayCommand(Command):
    """Wrap ``sources`` and the copies of ``recipe`` into a new array
    container, where the first original stood. The copies are made once:
    redo puts the very same objects back."""


    def __init__(self, sources, recipe: dict, name: str = "Array") -> None:
        self.sources = list(sources)
        self.recipe = dict(recipe)
        self.name = name
        self.container = None
        self._parent = None
        self._places: list = []
        self._copies: Optional[list] = None
        self._poses: list = []
        self._leaf: Optional[QMatrix4x4] = None      # of the source, undone

    def do(self, scene) -> None:
        from core.group import Group
        from core.mesh import Mesh
        if self._copies is None:
            rec = dict(self.recipe)
            # Kept for redo, which may come with the container closed.
            ctx = self._parent = _parent(scene, self.sources[0])
            if ctx is not None and ctx.xform is not None:
                # Inside an open container with a matrix of its own: the
                # tool's step is the world's, the children's space is not.
                inv, ok = ctx.xform.inverted()
                if ok:
                    rec["frame"] = _matrix_list(inv)
            self._copies = lay_out(self.sources, rec)
            self.container = Group(Mesh(), name=self.name)
            rec["source"] = [s.uid for s in self.sources]
            rec["copies"] = [c.uid for c in self._copies]
            self.container.array = rec
        elif self._leaf is not None:
            # Opened since, the container around pushed its matrix down
            # into the sources; the copies were not there to take it.
            now, (inv, ok) = _leaf(self.sources[0]), self._leaf.inverted()
            if ok and not _near(now, self._leaf):
                m = now * inv
                for g in self._copies:
                    g.xform = m * g.xform if g.xform is not None else QMatrix4x4(m)
                rebase_frame(self.container, m)
        owner = self._owner(scene)
        members = self.sources + self._copies
        self._poses = [(g, QMatrix4x4(g.xform) if g.xform is not None
                        else None, g.component) for g in members]
        self.container.axes = None
        self._places = sorted(((owner.index(s), s) for s in self.sources
                               if s in owner), key=lambda p: p[0])
        at = self._places[0][0] if self._places else len(owner)
        for _i, s in self._places:
            owner.remove(s)
            scene.selection.discard(s)
        self.container.adopt(members)
        self.container.component = False
        owner.insert(min(at, len(owner)), self.container)
        scene.selection.clear()
        scene.selection.add(self.container)
        scene.version += 1

    def undo(self, scene) -> None:
        owner = self._owner(scene)
        if self.container in owner:
            owner.remove(self.container)
        # Opening the array may have pushed a matrix down into what it
        # holds, no undo step of its own: what was left up there follows.
        xform = self.container.xform
        if xform is not None and not _near(xform, QMatrix4x4()):
            for g in self.container.children:
                g.xform = xform * g.xform if g.xform is not None else QMatrix4x4(xform)
            rebase_frame(self.container, xform)
        self.container.children = []
        self.container.xform = None
        for g, pose, component in self._poses:
            if g.xform is not None and _near(g.xform, pose or QMatrix4x4()):
                # Where it stood: exactly, and a classic group again.
                g.xform = QMatrix4x4(pose) if pose is not None else None
                g.component = component
        self._leaf = _leaf(self.sources[0])
        for idx, s in self._places:
            owner.insert(min(idx, len(owner)), s)
        # Back to the originals, selected, as a plain copy's undo leaves them.
        scene.selection.clear()
        scene.selection.update(s for _i, s in self._places)
        scene.version += 1


    def _owner(self, scene) -> list:
        return scene.groups if self._parent is None else self._parent.children


class EditArrayCommand(Command):
    """Lay an array out again with new numbers: its copies go, the recipe's
    copies come from the originals as they are now. Whatever else was
    put inside the container stays. The other copies of an array that is a
    component have the same parts, so they are laid out with it."""


    def __init__(self, container, changes: dict) -> None:
        self.container = container
        self.changes = dict(changes)
        self._old: Optional[tuple] = None
        self._new: Optional[tuple] = None
        #: The array's frame when the children now out of it left it.
        self._frame = QMatrix4x4()
        self._siblings: list = []       # (copy, its old state, its new one)
        self._parked_sections = []      # sections on copies absent from this layout

    def do(self, scene) -> None:
        g = self.container
        if self._new is None:
            self._old = (list(g.children or ()), _copy.deepcopy(g.array))
            rec = _copy.deepcopy(g.array)
            rec.update(self.changes)
            rec["count"] = max(1, min(int(rec.get("count", 1)), MAX_COPIES))
            gone = set(rec.get("copies") or ())
            sources = sources_of(g)
            kept = [c for c in g.children if c.uid not in gone]
            copies = lay_out(sources, rec)
            rec["copies"] = [c.uid for c in copies]
            self._new = (kept + copies, rec)
            self._frame = _matrix(g.array.get("frame"))
            self._siblings = self._sibling_states(scene)
        self._put(scene, *self._new)
        for c in self._old[0]:
            if c not in g.children:
                scene.selection.discard(c)
        scene.version += 1

    def undo(self, scene) -> None:
        g = self.container
        for c in self._new[0]:
            if c not in self._old[0]:
                scene.selection.discard(c)
        self._put(scene, *self._old)
        scene.version += 1

    def _sibling_states(self, scene) -> list:
        from core.component_parts import definition_copies
        from core.group import copy_group
        g = self.container
        if not g.is_component():
            return []
        out = []
        for sib in list(definition_copies(scene.groups, g.mesh, g)):
            if not is_array(sib):
                continue
            kept = {}
            for c in sib.children or ():
                kept.setdefault((c.name, id(c.mesh)), []).append(c)
            kids = []
            for c in self._new[0]:
                # One that is the same part, in the same place, stays.
                mine = kept.get((c.name, id(c.mesh)), [])
                same = next((k for k in mine if k.xform == c.xform
                             or (k.xform and c.xform and _near(k.xform, c.xform))), None)
                if same is not None:
                    mine.remove(same)
                kids.append(same or copy_group(c, _in_definition=True))
            out.append((sib, (list(sib.children), _copy.deepcopy(sib.array)),
                        (kids, remap_uids(self._new[1], self._new[0], kids))))
        return out

    def _put(self, scene, children, rec) -> None:
        from core.group import iter_placements
        from core.section import reframe_owned_sections, section_owner_frames

        g = self.container
        scoped = (bool(self._parked_sections)
                  or any(sp.owner_uid is not None for sp in scene.section_planes))
        frames = section_owner_frames(scene) if scoped else None
        replacements = {}

        def remap(container, kids, recipe):
            before = {child.uid: child for child in container.children}
            after = {child.uid: child for child in kids}
            for old, new in zip(container.array.get("copies", ()),
                                recipe.get("copies", ())):
                if old not in before or new not in after:
                    continue
                for (left, _), (right, _) in zip(iter_placements(before[old]),
                                                  iter_placements(after[new])):
                    replacements[left.uid] = right.uid

        if scoped:
            remap(g, children, rec)
        for sib, old, new in self._siblings:
            kids, its = new if rec is self._new[1] else old
            if scoped:
                remap(sib, kids, its)
            sib.children[:] = kids
            sib.array = _copy.deepcopy(its)
        now = _matrix(g.array.get("frame"))
        swap_children(g, children, rec, self._frame)
        self._frame = now
        if frames is not None:
            after = section_owner_frames(scene)
            missing = [(i, plane, frames[plane.owner_uid])
                       for i, plane in enumerate(scene.section_planes)
                       if plane.owner_uid in frames
                       and replacements.get(plane.owner_uid, plane.owner_uid) not in after]
            for _, plane, _ in missing:
                scene.section_planes.remove(plane)
                scene.selection.discard(plane)
            for i, plane, frame in self._parked_sections:
                scene.section_planes.insert(i, plane)
                frames[plane.owner_uid] = frame
            self._parked_sections = missing
            reframe_owned_sections(scene, frames, replacements, after=after)


def can_edit(group) -> bool:
    """An array whose originals are still inside it, with at least one of
    its copies: with every copy deleted by hand there is no array left,
    only a group with the original in it (2026-11-25: «si no hay ninguna
    copia no hay matriz»). Undoing the deletion brings it back."""
    return (is_array(group) and bool(sources_of(group))
            and bool(copies_of(group)))


def _cuts_opening(group) -> bool:
    """Whether ``group``, or anything nested in it, cuts an opening. The
    openings follow the containers of the context alone, so one moved into
    an array would close its hole."""
    from core.openings import made, wants_opening
    stack = [group]
    while stack:
        g = stack.pop()
        if wants_opening(g) or made(g) is not None:
            return True
        stack.extend(getattr(g, "children", None) or ())
    return False


def make_array(viewport, sources, recipe: dict) -> Optional[Command]:
    """The command a tool runs for ``3x`` / ``/3`` on groups, or ``None``
    when it is not a live array (fewer than two copies, or something that
    cuts an opening: its copies stay loose, each with its own hole)."""
    if not sources or int(recipe.get("count", 0)) < 2:
        return None
    if any(_cuts_opening(s) for s in sources):
        return None
    from core.i18n import tr
    return MakeArrayCommand(sources, recipe, name=tr("Array"))
