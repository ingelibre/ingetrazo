# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Split with a plane (#888): cut solids in two along a plane that is
geometry in the model.

* **Make the plane** — Tools ▸ Solid Tools ▸ Split with Plane puts a
  *cut plane* through the middle of the selected solids: a group holding
  one rectangle, a fifth wider than them, level, half transparent. It is
  ordinary geometry: Move, Rotate and Scale place it with every inference.
* **Split** — right-click it ▸ Split with This Plane, or Enter while it is
  selected. Every solid the rectangle goes through is cut in two along its
  plane (all the way across, even where the rectangle falls short), and
  the plane goes away: one undo step.

Any group holding a single flat face serves as a cut plane, so a face the
user drew does as well; the generated one is told apart by its mark in
``group.ext`` (it survives copies and the .igz), which is what Enter
looks for.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtGui import QVector3D

from core.group import Group, world_mesh
from core.history import Command
from core.mesh import Mesh

#: The key of the mark in ``group.ext``.
MARK = "cut_plane"
#: The generated plane's look: the accent orange, half transparent.
PLANE_COLOR = [0.85, 0.35, 0.19]
PLANE_OPACITY = 0.35
#: How much wider than the solids the generated plane is.
MARGIN = 1.2


def is_cut_plane(group) -> bool:
    """A plane this tool made (its mark), whatever was done to it since."""
    ext = getattr(group, "ext", None)
    return isinstance(ext, dict) and bool(ext.get(MARK))


def plane_of(group):
    """``(origin, normal, outline)`` of a group that holds exactly one flat
    face and nothing nested — the generated plane, or one the user drew —
    in the space the group lives in; ``None`` for anything else."""
    if not isinstance(group, Group) or getattr(group, "children", None):
        return None
    faces = [f for f in world_mesh(group).faces
             if not getattr(f, "interior", False)]
    if len(faces) != 1:
        return None
    face = faces[0]
    pts = [v.position for v in face.loop]
    if len(pts) < 3:
        return None
    normal = face.normal()
    if normal.length() < 1e-12:
        return None
    normal = normal.normalized()
    d = QVector3D.dotProduct(normal, pts[0])
    size = max((p - pts[0]).length() for p in pts)
    if any(abs(QVector3D.dotProduct(normal, p) - d) > 1e-6 * max(1.0, size)
           for p in pts):
        return None
    return pts[0], normal, pts


def _points(group) -> np.ndarray:
    pts = [v.position.toTuple() for v in world_mesh(group).vertices]
    return np.asarray(pts, dtype=np.float64).reshape((-1, 3))


def make_cut_plane(groups) -> Group:
    """The plane through the middle of ``groups``' common box, level, a
    fifth wider than them each way: a group with one face, marked."""
    from core.i18n import tr
    pts = np.vstack([_points(g) for g in groups]) if groups else np.zeros(
        (1, 3))
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    c = (lo + hi) / 2.0
    half = np.maximum((hi - lo) / 2.0 * MARGIN, 0.05)
    x0, x1 = c[0] - half[0], c[0] + half[0]
    y0, y1 = c[1] - half[1], c[1] + half[1]
    z = float(c[2])
    mesh = Mesh()
    face = mesh.add_face([QVector3D(x0, y0, z), QVector3D(x1, y0, z),
                          QVector3D(x1, y1, z), QVector3D(x0, y1, z)])
    face.attrs["color"] = list(PLANE_COLOR)
    face.attrs["opacity"] = PLANE_OPACITY
    g = Group(mesh, name=tr("Cut plane"))
    g.ext = {MARK: True}
    return g


def _crosses(group, origin, normal, outline) -> bool:
    """Whether the plane's rectangle goes through ``group``: its corners
    lie on both sides of the plane, and what of it projects onto the plane
    overlaps the rectangle (boxes in the plane's own axes)."""
    pts = _points(group)
    if not len(pts):
        return False
    o = np.array(origin.toTuple())
    n = np.array(normal.toTuple())
    side = (pts - o) @ n
    size = float(np.abs(pts - o).max()) or 1.0
    tol = 1e-9 * max(1.0, size)
    if not (side.max() > tol and side.min() < -tol):
        return False
    helper = (np.array((1.0, 0.0, 0.0)) if abs(n[0]) < 0.9
              else np.array((0.0, 1.0, 0.0)))
    u = np.cross(n, helper)
    u /= np.linalg.norm(u)
    w = np.cross(n, u)
    rect = np.array([p.toTuple() for p in outline]) - o
    obj = pts - o
    ru, rw = rect @ u, rect @ w
    ou, ow = obj @ u, obj @ w
    return (ou.min() <= ru.max() and ou.max() >= ru.min()
            and ow.min() <= rw.max() and ow.max() >= rw.min())


def crossed_solids(plane, siblings) -> list:
    """The solids among ``siblings`` (the list the plane lives in) that its
    rectangle goes through, in document order. Hidden and locked ones are
    left alone."""
    from core.solids import is_solid
    got = plane_of(plane)
    if got is None:
        return []
    origin, normal, outline = got
    out = []
    for g in siblings:
        if g is plane or not isinstance(g, Group):
            continue
        if getattr(g, "hidden", False) or getattr(g, "locked", False):
            continue
        if _crosses(g, origin, normal, outline) and is_solid(g):
            out.append(g)
    return out


class SplitWithPlaneCommand(Command):
    """Cut ``targets`` in two along ``plane`` and take the plane away, as
    one undo step: each target's two pieces take its place in the list it
    lived in, and they end up selected."""

    keeps_groups = True

    def __init__(self, plane, targets) -> None:
        self.plane = plane
        self.targets = list(targets)
        self.pieces: list | None = None      # [(target, [piece, piece])]
        self._slots: list = []               # (owner list, index, group)
        self._selection = None

    def prepare(self) -> None:
        """Cut now, so a :class:`core.solids.SolidError` reaches the caller
        (``History.execute`` swallows what ``do`` raises). A target the
        plane does not really cut is left out; none at all is the error."""
        from core.solids import SolidError, split_by_plane
        if self.pieces is not None:
            return
        got = plane_of(self.plane)
        if got is None:
            raise SolidError("not a plane")
        origin, normal, _outline = got
        pieces = []
        for g in self.targets:
            try:
                pieces.append((g, split_by_plane(g, origin, normal)))
            except SolidError as err:
                if str(err) != "no cut":
                    raise
        if not pieces:
            raise SolidError("no cut")
        self.pieces = pieces

    @property
    def created(self) -> list:
        return [p for _g, made in self.pieces or [] for p in made]

    def do(self, scene) -> None:
        from core.history import group_owner_list
        self.prepare()
        self._selection = set(scene.selection)
        self._slots = []
        for g, made in self.pieces:
            owner = group_owner_list(scene, g)
            if owner is None:
                continue
            i = owner.index(g)
            self._slots.append((owner, i, g))
            owner[i:i + 1] = made
            scene.selection.discard(g)
        owner = group_owner_list(scene, self.plane)
        if owner is not None:
            i = owner.index(self.plane)
            owner.remove(self.plane)
            self._slots.append((owner, i, self.plane))
            scene.selection.discard(self.plane)
        scene.selection = set(self.created)
        scene.version += 1

    def undo(self, scene) -> None:
        for owner, i, g in reversed(self._slots):
            made = next((m for t, m in self.pieces if t is g), None)
            if made:
                for p in made:
                    if p in owner:
                        owner.remove(p)
            owner.insert(min(i, len(owner)), g)
        scene.selection = set(self._selection or ())
        scene.version += 1
