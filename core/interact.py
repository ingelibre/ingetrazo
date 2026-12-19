# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Acting on a piece wherever it sits (0.6.6): a door inside a house inside
a block. A piece is named by its PATH, ``[top-level object, …, piece]``.

What it does when acted on is its hinge (:mod:`core.hinges`) or the click
action of a dynamic component (:mod:`core.dynamic.onclick`); the innermost
one that has something to do answers, as clicking a handle opens its door."""
from __future__ import annotations

from PySide6.QtGui import QMatrix4x4

from core.history import Command


def action_of(group) -> str | None:
    """``"hinge"``, ``"click"`` (a dynamic component's own action) or None."""
    from core.dynamic.onclick import has_action
    from core.hinges import hinge_of
    if hinge_of(group) is not None:
        return "hinge"
    return "click" if has_action(group) else None


def roots(scene) -> list:
    """Where paths start: the parts of the open group, or the objects."""
    ctx = getattr(scene, "edit_group", None)
    return list((ctx.children if ctx is not None else scene.groups) or ())


def path_to(scene, piece, top=None) -> list | None:
    """The path of ``piece`` in the document; ``top`` (its top-level
    object, when known) saves the search."""
    def walk(g, above):
        here = above + [g]
        if g is piece:
            return here
        for c in getattr(g, "children", None) or ():
            got = walk(c, here)
            if got:
                return got
        return None
    for g in ([top] if top is not None else roots(scene)):
        got = walk(g, [])
        if got:
            return got
    return None


def path_again(scene, path) -> list | None:
    """``path`` in the document as it is now: a dynamic component drawn
    again is made of other objects with the same identity."""
    here, out = roots(scene), []
    for g in path:
        g = next((c for c in here if c is g or c.uid == g.uid), None)
        if g is None:
            return None
        out.append(g)
        here = g.children or ()
    return out


def acting_path(path) -> list | None:
    """``path`` cut at its innermost piece with something to do; None when
    there is none, or a piece on the way is locked."""
    if not path or any(getattr(g, "locked", False) for g in path):
        return None
    for i in range(len(path), 0, -1):
        if action_of(path[i - 1]) is not None:
            return path[:i]
    return None


def acting_paths(scene, kind: str | None = None) -> list:
    """Every visible, unlocked piece with something to do, as paths."""
    out: list = []

    def walk(g, above):
        if (getattr(g, "hidden", False) or getattr(g, "locked", False)
                or not scene._layer_state(g)[0]):
            return
        here = above + [g]
        what = action_of(g)
        if what is not None and kind in (None, what):
            out.append(here)
        for c in getattr(g, "children", None) or ():
            walk(c, here)
    for g in roots(scene):
        if scene.entity_visible(g):
            walk(g, [])
    return out


def above(path) -> QMatrix4x4:
    """The world matrix the last piece of ``path`` is placed in."""
    m = QMatrix4x4()
    for g in path[:-1]:
        if g.xform is not None:
            m = m * g.xform
    return m


def points_of(path):
    """Every vertex under the last piece of ``path``, (N, 3) in the world."""
    import numpy as np
    from core.group import placement_points
    pts = np.asarray(placement_points(path[-1]), dtype=np.float64)
    if len(path) > 1 and len(pts):
        m = np.array(above(path).data(), dtype=np.float64).reshape(4, 4).T
        pts = pts @ m[:3, :3].T + m[:3, 3]
    return pts


class PlacePieceCommand(Command):
    """A piece inside another takes the placement ``xform`` in it."""

    def __init__(self, group, xform) -> None:
        self.group = group
        self.xform = QMatrix4x4(xform)
        self._before = None

    def _done(self, scene) -> None:
        from core.history import _dirty_group_chunks
        scene.version += 1
        _dirty_group_chunks(scene)

    def do(self, scene) -> None:
        g = self.group
        self._before = (g.xform, g.component)
        if g.xform is None:
            g.component = False             # it was a group, it stays one
        g.xform = QMatrix4x4(self.xform)
        self._done(scene)

    def undo(self, scene) -> None:
        self.group.xform, self.group.component = self._before
        self._done(scene)


class OwnPiecesCommand(Command):
    """The containers around a piece stop being the same component as their
    copies, for the piece is about to stand differently in this one: opening
    a window of a house opens it in that house alone. Containers without
    copies are left as they are."""

    def __init__(self, containers) -> None:
        self.containers = list(containers)
        self._before: list = []

    def do(self, scene) -> None:
        from core.group import iter_placements, transformed_mesh
        self._before = []
        if not self.containers:
            return
        wanted = {id(g.mesh) for g in self.containers}
        count: dict = {}
        for top in scene.groups:
            for g, _m in iter_placements(top):
                if id(g.mesh) in wanted:
                    count[id(g.mesh)] = count.get(id(g.mesh), 0) + 1
        for g in self.containers:
            if count.get(id(g.mesh), 0) > 1:
                self._before.append((g, g.mesh))
                g.mesh = transformed_mesh(g.mesh, QMatrix4x4())
        if self._before:
            scene.version += 1

    def undo(self, scene) -> None:
        for g, mesh in reversed(self._before):
            g.mesh = mesh
        if self._before:
            scene.version += 1


def toggle_command(paths):
    """One step that opens or closes the hinge at the end of each path;
    None when none has one."""
    from core import hinges as H
    from core.history import CompoundCommand, SetGroupExtCommand
    steps: list = []
    for path in paths:
        g = path[-1]
        if len(path) == 1:
            step = H.toggle_command([g])
            if step is not None:
                steps.append(step)
            continue
        h = H.hinge_of(g)
        if h is None:
            continue
        parent = above(path)
        back, ok = parent.inverted()
        if not ok:
            continue
        world = parent * (g.xform if g.xform is not None else QMatrix4x4())
        steps += [OwnPiecesCommand(path[:-1]),
                  PlacePieceCommand(
                      g, back * H.swing_matrix(g, 1.0, parent) * world),
                  SetGroupExtCommand(g, H.KEY, {**h, "open": not h["open"]})]
    return CompoundCommand(steps) if steps else None
