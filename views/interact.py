# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Clicking the model to make it work: hinges and the click actions of
dynamic components, on screen (the rules are in core.interact)."""
from __future__ import annotations

import logging
import time

import numpy as np
from PySide6.QtGui import QMatrix4x4

from core import interact as I
from views.swing import Swing

log = logging.getLogger(__name__)


def path_at(viewport, x: float, y: float):
    """The piece that acts under the pixel, as a path, or None."""
    face, place = viewport.pick_face_placement(x, y)
    scene = viewport.scene
    if face is not None and place is not None:
        real = (getattr(viewport, "_proxy_real", None) or {}).get(
            id(place), place)
        return I.acting_path(I.path_to(scene, real))
    if face is not None:
        return None                         # a loose face in front
    group = viewport.pick_group(x, y)       # only lines, or a photo
    return None if group is None else I.acting_path(I.path_to(scene, group))


def proxies_of(viewport, path) -> list:
    """What the view draws for the last piece of ``path`` and everything in
    it, with the piece's real groups: ``[(real, drawn)]``."""
    viewport._placements()
    cache = getattr(viewport, "_placement_proxies", None) or {}
    out: list = []

    def walk(g, top):
        out.append((g, g if top else cache.get(id(g))))
        for c in getattr(g, "children", None) or ():
            walk(c, False)
    walk(path[-1], len(path) == 1)
    return [(g, p) for g, p in out if p is not None]


def start(viewport, path, commit, *, animate: bool = True):
    """Do what the piece at the end of ``path`` does. ``commit(command)``
    runs the undo step at the end. Returns ``(animation or None, click or
    None)``; with no animation it is already done."""
    animate = animate and getattr(viewport, "_gl", None) is not None
    if I.action_of(path[-1]) == "hinge":
        def done(_groups=None):
            commit(I.toggle_command([path]))
        if not animate:
            done()
            return None, None
        return Swing(viewport, path[-1], done, parent=I.above(path),
                     movers=[p for _g, p in proxies_of(viewport, path)]), None
    from core.dynamic.onclick import Click
    click = Click(viewport.scene, path)
    if animate and click.seconds > 0.0:
        plan = _plan(viewport, click)
        if plan is not None:
            return ClickMotion(viewport, click, plan, commit), click
    command = click.command()
    if command is not None:
        commit(command)
    return None, click


#: A redraw dearer than this (seconds) would stutter: it goes there at once.
DEAR = 0.03
#: More pieces moving each its own way, or more faces in them, too.
MANY, MANY_FACES = 60, 4000


def _np(m):
    return (np.eye(4) if m is None else
            np.array(m.data(), dtype=np.float64).reshape(4, 4).T)


class _Plan:
    """Which pieces move during a click, gathered by how they move."""


def _matrices(tree, parent):
    from core.group import iter_placements
    return [(g, _np(m)) for g, m in iter_placements(tree, parent)]


def _plan(viewport, click):
    """How to show ``click`` moving, or None when it cannot be (the number
    of pieces changes, it is too heavy): it then simply happens."""
    base = I.above(click.containers + [click.root])
    t0 = time.perf_counter()
    try:
        half = _matrices(click.tree(click.seconds * 0.5), base)
        cost = time.perf_counter() - t0
        if cost > DEAR:
            return None
        ends = _matrices(click.tree(), base)
    except Exception:  # noqa: BLE001 - the command will say what is wrong
        log.exception("a click action could not be previewed")
        return None
    path = click.containers + [click.root]
    old = _matrices(click.root, base)
    drawn = dict((id(g), p) for g, p in proxies_of(viewport, path))
    if not len(old) == len(half) == len(ends):
        return None
    sets: list = []                       # [(S half, S end, [(k, drawn)])]
    for k, ((g, m0), (a, m1), (b, m2)) in enumerate(zip(old, half, ends)):
        if len(g.mesh.vertices) != len(a.mesh.vertices) \
                or len(g.mesh.vertices) != len(b.mesh.vertices):
            return None                   # not the same pieces in that order
        if (np.allclose(m0, m1, atol=1e-6) and np.allclose(m0, m2, atol=1e-6)
                or not g.mesh.vertices):
            continue
        if id(g) not in drawn or abs(np.linalg.det(m0)) < 1e-15:
            return None
        back = np.linalg.inv(m0)
        s1, s2 = m1 @ back, m2 @ back
        for c1, c2, members in sets:
            if np.allclose(c1, s1, atol=1e-4) and np.allclose(c2, s2, atol=1e-4):
                members.append((k, drawn[id(g)]))
                break
        else:
            sets.append((s1, s2, [(k, drawn[id(g)])]))
    if not sets or len(sets) > MANY:
        return None
    if len(sets) > 1 and sum(len(p.mesh.faces) for _a, _b, ms in sets
                             for _k, p in ms) > MANY_FACES:
        return None
    plan = _Plan()
    plan.base = base
    plan.sets = [ms for _a, _b, ms in sets]
    plan.back = {ms[0][0]: np.linalg.inv(old[ms[0][0]][1]) for ms in plan.sets}
    return plan


class ClickMotion:
    """A dynamic component moving as its click action says; the model
    changes at the end, in one undo step. Same calls as a Swing."""

    def __init__(self, vp, click, plan, commit) -> None:
        from PySide6.QtCore import QTimer
        self.vp, self.click, self.plan, self.commit = vp, click, plan, commit
        self.version = vp.scene.version
        self.over = False
        self.objects: list = []
        movers = [p for ms in plan.sets for _k, p in ms]
        if len(plan.sets) > 1:
            self._make_objects()
        vp.begin_groups_preview(movers)
        if self.objects:
            # Each set has its own way: they are drawn as moving objects,
            # and the preview only keeps them out of the model meanwhile.
            vp.makeCurrent()
            try:
                vp._upload_preview_chunks([])
            finally:
                vp.doneCurrent()
        self.t0 = time.perf_counter()
        self.timer = QTimer(vp)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def _make_objects(self) -> None:
        from views.game_objects import MovingSet, group_shapes
        from views.viewport.moving import MovingObject
        live = self.vp._ext_moving
        for ms in self.plan.sets:
            parts = [MovingObject(live, shape, picture, (1.0, 1.0, 1.0), 1.0,
                                  np.eye(4))
                     for _k, p in ms for shape, picture in group_shapes(self.vp, p)]
            live.extend(parts)
            self.objects.append(MovingSet(parts))

    def tick(self) -> None:
        if self.over:
            return
        if self.vp.scene.version != self.version:
            self.finish(False)                  # the model changed meanwhile
            return
        t = time.perf_counter() - self.t0
        if t >= self.click.seconds:
            self.finish()
            return
        try:
            now = _matrices(self.click.tree(t), self.plan.base)
            ways = [now[ms[0][0]][1] @ self.plan.back[ms[0][0]]
                    for ms in self.plan.sets]
        except Exception:  # noqa: BLE001 - a formula that fails half way
            log.exception("a click action stopped")
            self.finish()
            return
        if self.objects:
            for obj, way in zip(self.objects, ways):
                obj.place(matrix=way)
            self.vp.update()
        else:
            self.vp.set_groups_preview_matrix(
                QMatrix4x4(*(float(v) for v in ways[0].reshape(-1))))

    def finish(self, commit: bool = True) -> None:
        if self.over:
            return
        self.over = True
        try:
            self.timer.stop()
            self.timer.deleteLater()
            self.vp.end_groups_preview()
            for obj in self.objects:
                obj.remove()
            if commit and self.vp.scene.version == self.version:
                command = self.click.command()
                if command is not None:
                    self.commit(command)
            self.vp.update()
        except RuntimeError:                    # the view is gone
            pass
