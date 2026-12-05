# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Live booleans: hidden solids that keep adding to, cutting or trimming an
object, and the result follows them.

Union, Subtract and Intersect throw their inputs away, so the result can
never change afterwards. A live boolean keeps them:

* the **target** group draws the result, and remembers its own geometry
  untouched (``group.ext["live_cut"]["base"]``, so it copies and saves with
  the group);
* each **piece** (a *cutter* in the code, the first kind there was) stays an
  ordinary group, hidden, and remembers what it does to the target: union,
  subtract or intersect (``data["ops"]``; a piece with none subtracts). They
  act in the order they were added. Camera ▸ Hidden Objects shows them as
  ghosts and every tool works on them, which is the whole point: Move,
  Rotate and Scale reshape the result with nothing new to learn.

Nothing is stored as a *change*. :func:`sync` looks at where things stand after
every command, undo and redo and recomputes what no longer matches, so an undo
needs no special case: putting a cutter back is enough to put its hole back.

Both target and cutters carry an identity matrix at least (an instance moves
by composing into ``xform``, leaving the mesh alone), which is how a moved wall
is told apart from a changed one. The geometry is kept in the target's frame.

Rules :func:`sync` follows:

* the target's matrix changed → its cutters go along, unless they moved the
  same way already (both selected);
* a cutter moved relative to the target, or its operation changed → the
  result is computed again;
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
#: What a piece can do to its target, in the order the tool offers them.
OPS = (solids.UNION, solids.SUBTRACT, solids.INTERSECT)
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


def op_of(data, uid) -> str:
    """What the piece ``uid`` does to the target of ``data``."""
    op = (data.get("ops") or {}).get(uid)
    return op if op in OPS else solids.SUBTRACT


def target_of(scene, piece):
    """The object a live piece acts on, or ``None``."""
    info = cutter_info(piece)
    if info is None:
        return None
    target = scene.groups_by_uid().get(info.get("target"))
    data = cut_of(target) if target is not None else None
    if data is None or piece.uid not in data["cutters"]:
        return None
    return target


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
    """The base with every piece applied in turn (union, subtract or
    intersect), as a new mesh in the target's coordinates. Raises
    :class:`solids.SolidError` when that cannot be done."""
    base = base_mesh(data)
    if not cutters:
        return base
    sources = solids._Sources()
    man = solids._to_manifold(Group(base, name=_TEMP), sources, 0)
    n_base = len(sources.attrs)
    unseen: list = []            # the attrs of pieces that are not seen
    for i, cutter in enumerate(cutters, 1):
        if not solids.is_solid(cutter):
            raise solids.SolidError("not a solid")
        placed = Group(cutter.mesh, name=_TEMP)
        placed.xform = (to_local * cutter.xform if cutter.xform is not None
                        else QMatrix4x4(to_local))
        start = len(sources.attrs)
        other = solids._to_manifold(placed, sources, i)
        op = op_of(data, cutter.uid)
        if op == solids.UNION:
            man = man + other
            continue
        man = (man ^ other) if op == solids.INTERSECT else (man - other)
        unseen.append(range(start, len(sources.attrs)))
    # A hole's sides, or what an intersection trims, are the target's
    # material showing, not the piece's: that piece is not there to be seen
    # and its paint would be a surprise. What a union adds is the piece
    # itself, so it keeps its own.
    common = _most_common_attrs(sources.attrs[:n_base])
    for span in unseen:
        for i in span:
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
    # A copy of a cutter is an object; so is a piece whose object is gone
    # (erased, exploded): it shows again. After a command this was already
    # done, in its undo step (History: ReleasePiecesCommand); here it only
    # catches what no command did (a file edited elsewhere).
    for c in _stray(loose, by_uid):
        del c.ext[CUTTER]
        c.hidden = False
        changed = True
    if changed:
        _dirty_group_chunks(scene)
        scene.version += 1
    return changed


def _stray(loose, by_uid) -> list:
    """The pieces in ``loose`` that act on nothing: their object is not in
    the model, or does not count them (a copy of a piece)."""
    out = []
    for c in loose:
        target = by_uid.get(cutter_info(c).get("target"))
        data = cut_of(target) if target is not None else None
        if data is None or data.get("owner") != target.uid \
                or c.uid not in data["cutters"]:
            out.append(c)
    return out


def stray_pieces(scene) -> list:
    """The live pieces in the model whose object is gone (or that are a
    copy of a piece): they must show again as the objects they are."""
    from core.purge import iter_groups
    groups = list(iter_groups(scene.groups))
    loose = [g for g in groups if cutter_info(g) is not None]
    if not loose:
        return []
    return _stray(loose, {g.uid: g for g in groups})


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
    # The operation is part of what a piece does: changing it alone is a
    # change to make again.
    rel = {c.uid: f"{op_of(data, c.uid)}:{_cutter_sig(c, to_local)}"
           for c in cutters}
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


# ---- Which piece made this ---------------------------------------------------

def _on_face(point, ring, tol) -> bool:
    """Whether ``point`` lies on the flat polygon ``ring`` (within ``tol``)."""
    from PySide6.QtGui import QVector3D
    if len(ring) < 3:
        return False
    a = ring[0]
    n = QVector3D()
    for i in range(len(ring)):          # Newell: any convex or not
        p, q = ring[i], ring[(i + 1) % len(ring)]
        n += QVector3D((p.y() - q.y()) * (p.z() + q.z()),
                       (p.z() - q.z()) * (p.x() + q.x()),
                       (p.x() - q.x()) * (p.y() + q.y()))
    if n.lengthSquared() < 1e-18:
        return False
    n = n.normalized()
    if abs(QVector3D.dotProduct(point - a, n)) > tol:
        return False
    # In-plane test: the polygon and the point on two axes of the plane.
    u = (ring[1] - a)
    u = (u - n * QVector3D.dotProduct(u, n)).normalized()
    v = QVector3D.crossProduct(n, u)
    pts = [(QVector3D.dotProduct(p - a, u), QVector3D.dotProduct(p - a, v))
           for p in ring]
    x, y = (QVector3D.dotProduct(point - a, u),
            QVector3D.dotProduct(point - a, v))
    inside = False
    for i in range(len(pts)):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
        # On an edge counts: the click lands on the line between two faces.
        ex, ey = x2 - x1, y2 - y1
        ll = ex * ex + ey * ey
        if ll > 0:
            t = max(0.0, min(1.0, ((x - x1) * ex + (y - y1) * ey) / ll))
            if (x1 + t * ex - x) ** 2 + (y1 + t * ey - y) ** 2 <= tol * tol:
                return True
        if (y1 > y) != (y2 > y):
            if x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def piece_at(scene, target, point, tol: float = 1e-3):
    """The live piece of ``target`` whose surface ``point`` lies on — the
    side of a hole, what a union added, what an intersection trimmed: every
    face a piece gives the result lies on that piece. ``None`` when the
    point is the target's own surface."""
    if point is None or cut_of(target) is None:
        return None
    from core.group import world_mesh
    for piece in reversed(cutters_of(scene, target)):    # the last on top
        mesh = world_mesh(piece)
        for f in mesh.faces:
            if _on_face(point, list(f.vertices), tol):
                return piece
    return None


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


def editing_piece(scene) -> bool:
    """Whether a live piece is open for editing: the view shows X-ray
    meanwhile, so the piece is seen through the wall it cuts — the edge of
    a hole is inside the wall (views/viewport/render.py)."""
    return any(cutter_info(n["group"]) is not None
               for n in getattr(scene, "_edit_stack", ()))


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


#: The plain operation that checks a live one can be made, on copies: Trim
#: is Subtract that changes nothing.
_CHECK = {solids.UNION: solids.UNION, solids.SUBTRACT: solids.TRIM,
          solids.INTERSECT: solids.INTERSECT}


class LiveCutCommand(_CutCommand):
    """``cutter`` starts acting on ``target`` (``op``: subtract, union or
    intersect), and disappears from view. A target that has live pieces
    already takes one more."""

    def __init__(self, cutter, target, op: str = solids.SUBTRACT) -> None:
        super().__init__()
        if op not in OPS:
            raise ValueError(op)
        self.cutter = cutter
        self.target = target
        self.op = op

    def prepare(self) -> None:
        """Raises :class:`solids.SolidError` if this cannot be made, so it
        reaches the caller (``History.execute`` swallows what ``do``
        raises). The check runs on copies and changes nothing."""
        if cutter_info(self.target) is not None or \
                cut_of(self.cutter) is not None:
            raise solids.SolidError("cutter in a cut")
        solids.run(_CHECK[self.op], [self.cutter, self.target])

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
        data.setdefault("ops", {})[cutter.uid] = self.op
        scene.selection = {target}
        sync(scene)
        self._done(scene)


class SetPieceOpCommand(_CutCommand):
    """A piece changes what it does to its target: union, subtract or
    intersect. The result follows at once (``History`` syncs after every
    command); one that cannot be made keeps the last good result and says
    why, as a broken piece does."""

    def __init__(self, piece, op: str) -> None:
        super().__init__()
        if op not in OPS:
            raise ValueError(op)
        self.piece = piece
        self.op = op

    def do(self, scene) -> None:
        target = target_of(scene, self.piece)
        if target is None:
            from core.history import CommandRejected
            raise CommandRejected("Not a live piece")
        self._remember(scene, (target, self.piece))
        cut_of(target).setdefault("ops", {})[self.piece.uid] = self.op
        self._done(scene)


class TakeOutPieceCommand(_CutCommand):
    """One piece leaves its live boolean: it comes back as the ordinary,
    visible object it was, and the result is made again without it. The
    last piece out leaves the object whole, with no live boolean left."""

    def __init__(self, piece) -> None:
        super().__init__()
        self.piece = piece

    def do(self, scene) -> None:
        target = target_of(scene, self.piece)
        if target is None:
            from core.history import CommandRejected
            raise CommandRejected("Not a live piece")
        self._remember(scene, (target, self.piece))
        data = cut_of(target)
        uid = self.piece.uid
        data["cutters"] = [u for u in data["cutters"] if u != uid]
        for key in ("ops", "rel", "world"):
            (data.get(key) or {}).pop(uid, None)
        del self.piece.ext[CUTTER]
        self.piece.hidden = False
        if not data["cutters"]:
            target.mesh = base_mesh(data)
            del target.ext[CUT]
        else:
            data["rel"] = {}                # made again on the sync below
        scene.selection = {self.piece}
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


class ReleasePiecesCommand(_CutCommand):
    """Pieces whose object went away (erased, exploded, its group erased)
    show again as the ordinary objects they were. History runs it right
    after the command that took the object, in the same undo step, so
    undo hides them and gives them back their object."""

    def __init__(self, pieces) -> None:
        super().__init__()
        self.pieces = list(pieces)

    def do(self, scene) -> None:
        self._remember(scene, self.pieces)
        for c in self.pieces:
            if isinstance(c.ext, dict):
                c.ext.pop(CUTTER, None)
            c.hidden = False
        self._done(scene)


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
