# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Opening: draw an opening on a face and it goes through the solid.

Any shape works too: drawn on the face of a solid with any tool (Circle,
Polygon, Lines, Freehand, an extension's), a click on it with this tool
turns it into an opening (:func:`shape_under`, :meth:`OpeningTool._from_shape`).

The tool is the Rectangle tool on the face of a solid group: the same snaps,
plane locks and typed «width,height». When the rectangle closes, a box made
from it goes right through the object and becomes its cutter
(core/live_cut.py): hidden, still cutting, and the hole follows it.

While the tool is active the cutters already in the model show as ghosts
(Camera ▸ Hidden Objects). Over a hole, its jambs or its ghost, the object
that makes it is outlined, and a click opens it for editing: Push/Pull,
Move, Scale — the ordinary tools — change the hole as they change the box,
live, and Esc leaves (:func:`open_piece`). A double click with Select does
the same (tools/select.py). To cut, add or intersect with a piece of any
shape, Live Boolean (tools/solid_tools.py) takes two clicks instead.
"""
from __future__ import annotations

from PySide6.QtGui import QVector3D

from core import live_cut, solids
from core.group import Group, world_mesh
from core.history import CompoundCommand, InsertGroupCommand
from core.i18n import tr
from core.mesh import Mesh
from tools.base import ToolContext, face_the_plane
from tools.rectangle import RectangleTool

#: The colour the cutter shows in when it is opened (it is never seen
#: otherwise): the blue of glass, to read as an opening.
CUTTER_COLOR = [0.35, 0.6, 0.9]


def _say(viewport, text: str, ms: int = 5000) -> None:
    flash = getattr(viewport, "flash_status", None)
    if flash is not None:
        flash(text, ms)


def _set_ghosts(viewport, on: bool) -> None:
    """Camera ▸ Hidden Objects, through its menu action when there is one so
    the check mark follows."""
    win = viewport.window() if hasattr(viewport, "window") else None
    act = getattr(win, "_act_hidden_objects", None)
    if act is not None:
        act.setChecked(on)
    else:
        viewport.scene.show_hidden_objects = on
        viewport.scene.version += 1


#: Set on the scene while the ghosts are on because a live-cut tool or a
#: picked-up cutter turned them on, not the user: only then do they go off
#: on their own (:func:`release_ghosts`).
_OURS = live_cut.GHOSTS


def show_ghosts(tool, viewport) -> None:
    """Turn the ghosts on while a live-cut tool is active."""
    scene = viewport.scene
    if not getattr(scene, "show_hidden_objects", False):
        setattr(scene, _OURS, True)
        _set_ghosts(viewport, True)


def hide_ghosts(tool, viewport) -> None:
    """The tool is being left: the ghosts go, unless a cutter is being
    worked on (:func:`release_ghosts`)."""
    release_ghosts(viewport, leaving=True)


def _working_on_a_cutter(scene) -> bool:
    if any(live_cut.cutter_info(g) is not None
           for g in scene.selection if isinstance(g, Group)):
        return True
    return any(live_cut.cutter_info(n["group"]) is not None
               for n in getattr(scene, "_edit_stack", ()))


def release_ghosts(viewport, leaving: bool = False) -> None:
    """Turn off the ghosts we turned on once nothing needs them: no live-cut
    tool active (``leaving`` = the one active is on its way out), no cutter
    selected and none open. Called on every change of the scene, so a click
    elsewhere or Esc after changing a hole is enough to see the model as it
    is again. Ghosts the user turned on (Camera ▸ Hidden Objects) stay."""
    scene = viewport.scene
    if not getattr(scene, _OURS, False):
        return
    if not getattr(scene, "show_hidden_objects", False):
        setattr(scene, _OURS, False)            # turned off by hand
        return
    if not leaving and getattr(getattr(viewport, "active_tool", None),
                               "shows_ghosts", False):
        return
    if _working_on_a_cutter(scene):
        return
    setattr(scene, _OURS, False)
    _set_ghosts(viewport, False)


def open_piece(viewport, piece) -> None:
    """A click on a hole or a ghost: the object that makes it opens for
    editing, as a double click opens a group, with Select in hand. Every
    change inside reaches the result at once; Esc leaves, and the piece
    hides again (core/live_cut.py)."""
    # Opened first: leaving the live tool turns the ghosts off unless a
    # piece is being worked on (release_ghosts).
    viewport.begin_group_edit(piece)
    win = viewport.window() if hasattr(viewport, "window") else None
    back = getattr(win, "_activate_tool", None)
    if callable(back):
        back("select")
    viewport.update()


def piece_under(viewport, screen_x: float, screen_y: float, point):
    """The live piece a click here would open: its ghost, or the piece
    whose surface the click lands on in a result (a hole's side, a round
    face a cylinder made). ``None`` elsewhere."""
    g = viewport.pick_group(screen_x, screen_y)
    if g is None:
        return None
    if live_cut.cutter_info(g) is not None:
        return g
    if live_cut.cut_of(g) is not None:
        return live_cut.piece_at(viewport.scene, g, point)
    return None


def _solids_cache(viewport) -> list:
    """The top-level solids a shape may lie on, kept per scene version: the
    check walks every mesh, and the hover asks on every move."""
    scene = viewport.scene
    cache = getattr(viewport, "_opening_solids", None)
    if cache is not None and cache[0] == scene.version:
        return cache[1]
    found = [g for g in scene.groups
             if isinstance(g, Group) and not g.hidden
             and live_cut.cutter_info(g) is None and solids.is_solid(g)]
    viewport._opening_solids = (scene.version, found)
    return found


def shape_target(viewport, face):
    """The solid ``face`` (a loose flat shape) was drawn on: every corner of
    it in the plane of one of the solid's faces, and its middle on that
    face. ``None`` if it lies on none."""
    if face is None or len(face.vertices) < 3:
        return None
    ring = list(face.vertices)
    mid = sum(ring, QVector3D()) / len(ring)
    for g in _solids_cache(viewport):
        for f in world_mesh(g).faces:
            plane = list(f.vertices)
            if not live_cut._on_face(mid, plane, 1e-4):
                continue
            a = plane[0]
            n = QVector3D.normal(plane[0], plane[1], plane[2])
            if all(abs(QVector3D.dotProduct(p - a, n)) < 1e-4 for p in ring):
                return g
    return None


def shape_under(viewport, screen_x: float, screen_y: float):
    """``(face, solid)``: a shape drawn on a solid, under the pointer, that a
    click would turn into an opening; ``None`` elsewhere. Only at the top
    level of the model, where a shape drawn on a wall from outside lands."""
    scene = viewport.scene
    if scene.edit_group is not None:
        return None
    pick = getattr(viewport, "pick_face", None)
    face = pick(screen_x, screen_y) if callable(pick) else None
    if face is None or face not in scene.mesh.faces:
        return None
    target = shape_target(viewport, face)
    return (face, target) if target is not None else None


def _round_shape(mesh, face) -> bool:
    """Whether the shape's outline is a curve (a circle, an arc), so the
    opening's sides come out soft."""
    ring = list(face.loop)
    for i in range(len(ring)):
        e = mesh.find_edge(ring[i], ring[(i + 1) % len(ring)])
        if e is None or getattr(e, "curve", None) is None:
            return False
    return True


def piece_outline(piece) -> list:
    """The hard edges of a piece, in the world: what the tools draw over
    the piece the cursor is on."""
    mesh = world_mesh(piece)
    return [(e.a, e.b) for e in mesh.edges
            if not getattr(e, "soft", False)]


def opening_box(target, corners, normal, smooth: bool = False) -> Mesh | None:
    """A closed box on the rectangle ``corners`` that goes right through
    ``target`` along ``normal``, standing a little proud on both sides so the
    cut never leaves a skin. ``None`` when the target is not behind the
    rectangle at all."""
    n = QVector3D(normal).normalized()
    origin = corners[0]
    depths = [QVector3D.dotProduct(p - origin, n)
              for f in world_mesh(target).faces for p in f.vertices]
    if not depths:
        return None
    if max(depths) > -min(depths):          # the object lies the other way
        n = -n
        depths = [-d for d in depths]
    depth = -min(depths)
    if depth <= 1e-6:
        return None
    margin = max(depth * 0.1, 0.005)
    ring = face_the_plane(list(corners), n)
    front = [p + n * margin for p in ring]
    back = [p - n * (depth + margin) for p in ring]
    mesh = Mesh()
    loops = [front, list(reversed(back))]
    for i in range(len(ring)):
        j = (i + 1) % len(ring)
        loops.append([back[i], back[j], front[j], front[i]])
    for loop in loops:
        mesh.add_face(loop).attrs["color"] = list(CUTTER_COLOR)
    if smooth:
        # A round shape makes a round box: its sides soft, as a pushed
        # circle's are.
        for e in mesh.edges:
            along = QVector3D.dotProduct(e.b - e.a, n)
            if abs(along) > 1e-9 and (e.b - e.a).length() - abs(along) < 1e-7:
                e.soft = True
    return mesh


class OpeningTool(RectangleTool):
    name = "Opening"
    shortcut = None
    #: Keeps the ghosts on while active (release_ghosts).
    shows_ghosts = True
    description = (
        "Draw an opening on a face of a solid: it goes through, and stays "
        "editable.")

    def __init__(self) -> None:
        super().__init__()
        #: The object the rectangle being drawn will cut.
        self._target = None
        #: The piece under the cursor, outlined: a click opens it.
        self.hover_piece = None
        #: A drawn shape under the cursor, ``(face, solid)``: a click
        #: turns it into an opening.
        self.hover_shape = None

    # ---- Lifecycle --------------------------------------------------------
    def on_activate(self, viewport) -> None:
        super().on_activate(viewport)
        self._target = None
        show_ghosts(self, viewport)

    def on_deactivate(self, viewport) -> None:
        super().on_deactivate(viewport)
        self._target = None
        hide_ghosts(self, viewport)

    def on_cancel(self, viewport) -> None:
        self._target = None
        super().on_cancel(viewport)

    # ---- Input ------------------------------------------------------------
    def on_hover(self, ctx: ToolContext) -> None:
        vp = ctx.viewport
        idle = self.start_point is None
        x, y = ctx.screen.x(), ctx.screen.y()
        shape = shape_under(vp, x, y) if idle else None
        under = (piece_under(vp, x, y, ctx.world)
                 if idle and shape is None else None)
        if under is not self.hover_piece or (
                (shape or (None,))[0] is not (self.hover_shape or (None,))[0]):
            self.hover_piece = under
            self.hover_shape = shape
            self.refresh_hint(vp)
        super().on_hover(ctx)

    def rubber_band_lines(self):
        if self.start_point is None and self.hover_shape is not None:
            ring = list(self.hover_shape[0].vertices)
            return [(ring[i], ring[(i + 1) % len(ring)])
                    for i in range(len(ring))]
        if self.start_point is None and self.hover_piece is not None:
            return piece_outline(self.hover_piece)
        return super().rubber_band_lines()

    def _from_shape(self, viewport, face, target) -> None:
        """The drawn shape becomes an opening: a box on its outline right
        through the solid, cutting it live; the shape itself goes (it was
        only the outline). One undo puts the shape back."""
        from core.history import EraseSelectionCommand
        mesh = viewport.scene.mesh
        ring = list(face.vertices)
        normal = QVector3D.normal(ring[0], ring[1], ring[2])
        box = opening_box(target, ring, normal,
                          smooth=_round_shape(mesh, face))
        if box is None:
            _say(viewport, tr("The two solids do not overlap"))
            return
        loop = list(face.loop)
        own = []                    # its edges no other face needs
        for i in range(len(loop)):
            e = mesh.find_edge(loop[i], loop[(i + 1) % len(loop)])
            if e is None:
                continue
            others = (mesh.faces_at(e.v0) & mesh.faces_at(e.v1)) - {face} \
                if hasattr(e, "v0") else set()
            if not others:
                own.append(e)
        cutter = Group(box, name=tr("Opening"))
        cut = live_cut.LiveCutCommand(cutter, target)
        from tools.solid_tools import _ERRORS
        try:
            cut.prepare()
        except solids.SolidError as err:
            _say(viewport, tr(_ERRORS.get(str(err), str(err))))
            return
        viewport.history.execute(CompoundCommand([
            EraseSelectionCommand(own, [face]),
            InsertGroupCommand(cutter), cut]))
        if viewport.history.last_error is None:
            _say(viewport, tr("Opening made. Click it to edit it"), 6000)
        self.hover_shape = None
        viewport.update()

    def on_click(self, ctx: ToolContext) -> None:
        vp = ctx.viewport
        if self.start_point is not None:
            super().on_click(ctx)
            return
        shape = shape_under(vp, ctx.screen.x(), ctx.screen.y())
        if shape is not None:
            self._from_shape(vp, *shape)
            return
        piece = piece_under(vp, ctx.screen.x(), ctx.screen.y(), ctx.world)
        if piece is not None:
            self.hover_piece = None
            open_piece(vp, piece)
            return
        g = vp.pick_group(ctx.screen.x(), ctx.screen.y())
        if g is None or not solids.is_solid(g):
            _say(vp, tr("Start on a face of a solid group or component"))
            return
        self._target = g
        super().on_click(ctx)

    def _commit_rect(self, viewport, corners, last=None) -> None:
        # An opening is not a drawn rectangle: no hot retype of its sides
        # afterwards (``last``), the ghost is how it changes.
        self._last = None
        target = self._target
        u, v = (last["u"], last["v"]) if last is not None else self._axes()
        box = (opening_box(target, corners, QVector3D.crossProduct(u, v))
               if target is not None else None)
        self._reset()
        self._target = None
        if box is None:
            _say(viewport, tr("The two solids do not overlap"))
            viewport.update()
            return
        cutter = Group(box, name=tr("Opening"))
        cut = live_cut.LiveCutCommand(cutter, target)
        from tools.solid_tools import _ERRORS
        try:
            cut.prepare()
        except solids.SolidError as err:
            _say(viewport, tr(_ERRORS.get(str(err), str(err))))
            viewport.update()
            return
        viewport.history.execute(CompoundCommand(
            [InsertGroupCommand(cutter), cut]))
        if viewport.history.last_error is None:
            _say(viewport, tr("Opening made. Click it to edit it"), 6000)
        viewport.update()
