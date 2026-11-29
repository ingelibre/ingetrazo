# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Opening: draw an opening on a face and it goes through the solid.

The tool is the Rectangle tool on the face of a solid group: the same snaps,
plane locks and typed «width,height». When the rectangle closes, a box made
from it goes right through the object and becomes its cutter
(core/live_cut.py): hidden, still cutting, and the hole follows it.

While the tool is active the cutters already in the model show as ghosts
(Camera ▸ Hidden Objects), and a click on one selects it: that is how a hole
is changed, with Move, Scale or Push/Pull. To cut with a piece of any
shape, Live Cut (tools/solid_tools.py) takes two clicks instead.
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


def select_ghost(viewport, cutter) -> None:
    """A click on a ghost: it is selected and Select takes over, so the
    usual tools change the hole."""
    viewport.scene.selection = {cutter}
    viewport.scene.version += 1
    win = viewport.window() if hasattr(viewport, "window") else None
    back = getattr(win, "_activate_tool", None)
    if callable(back):
        back("select")
    _say(viewport, tr("Cutter selected: Move, Rotate or Scale it. Click "
                      "elsewhere or press Esc to finish"), 8000)
    viewport.update()


def opening_box(target, corners, normal) -> Mesh | None:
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
    def on_click(self, ctx: ToolContext) -> None:
        vp = ctx.viewport
        if self.start_point is not None:
            super().on_click(ctx)
            return
        g = vp.pick_group(ctx.screen.x(), ctx.screen.y())
        if g is not None and live_cut.cutter_info(g) is not None:
            select_ghost(vp, g)
            return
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
            _say(viewport, tr("Opening made. Click its ghost to move or "
                              "resize it"), 6000)
        viewport.update()
