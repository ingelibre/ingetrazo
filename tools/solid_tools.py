# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Solid Tools: Outer Shell, Union, Subtract, Trim, Intersect,
Split (the operations live in :mod:`core.solids`), and Split with Plane
(:mod:`core.cut_plane`, #888).

Two ways in:

* **Pre-selection** — select the solids, then pick the tool: Outer Shell,
  Union and Intersect run at once on every solid selected; Split on two.
  Subtract and Trim need to know which solid cuts, and a selection has no
  order, so they fall to the clicks.
* **Clicks** — pick the tool, click solid 1, then solid 2. For Subtract and
  Trim the FIRST one is the cutter. Union and Outer Shell keep going:
  every further click adds another solid to the result.

The pointer says what a click would do: a red circle-and-slash over
anything that is not a solid, a «1» or «2» over a solid.
"""
from __future__ import annotations

from PySide6.QtGui import QVector3D

from core import solids
from core.i18n import tr
from tools.base import Tool, ToolContext

#: How the user is told why an operation did not run.
_ERRORS = {
    "not a solid": "That is not a solid — a group or component closed all "
                   "round, with nothing nested inside",
    "no overlap": "The two solids do not overlap",
    "empty": "The operation leaves nothing",
    "not manifold": "That solid has a flaw the operation cannot read",
    "two solids": "Pick two solids",
    "no cut": "The plane does not cut any solid",
    "not a plane": "That is not a plane — a group holding one flat face",
    "cutter in a cut": "A live piece cannot act, or be acted on, in turn",
}


class SolidTool(Tool):
    """One Solid Tool; subclasses set ``op``, ``name`` and ``icon``."""

    op = solids.UNION
    uses_snap = False
    #: Union and Outer Shell accept more solids after the first result.
    _CHAINS = (solids.UNION, solids.OUTER_SHELL)

    def __init__(self) -> None:
        self.first = None
        self._badge = "no"
        self._cache: dict = {}
        self._cache_version = None

    # ---- Phase ---------------------------------------------------------------
    @property
    def dragging(self) -> bool:
        """Mid-operation once the first solid is picked: the status bar
        shows the second step and Esc drops the pick (``start_point`` is
        read as a 3-D point elsewhere, so it is not borrowed here)."""
        return self.first is not None

    # ---- Lifecycle ------------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self.first = None
        self._badge = "no"
        scene = viewport.scene
        from core.group import Group
        picked = [g for g in scene.groups if g in scene.selection
                  and isinstance(g, Group)]            # document order
        solid = [g for g in picked if self._is_solid(scene, g)]
        runs_on_selection = (
            (self.op in (solids.UNION, solids.OUTER_SHELL, solids.INTERSECT)
             and len(solid) >= 2)
            or (self.op == solids.SPLIT and len(solid) == 2))
        if runs_on_selection and len(solid) == len(picked):
            if self._execute(viewport, solid):
                win = viewport.window() if hasattr(viewport, "window") else None
                back = getattr(win, "_activate_tool", None)
                if callable(back):
                    back("select")
                return
        if picked and self.op in (solids.SUBTRACT, solids.TRIM,
                                  "live_cut"):
            viewport.flash_status(tr(
                "Click the solid that cuts, then the one it cuts"), 4000)
        scene.selection.clear()
        scene.bump_view()

    def on_deactivate(self, viewport) -> None:
        self.first = None

    def on_cancel(self, viewport) -> None:
        self.first = None
        viewport.scene.selection.clear()
        viewport.scene.bump_view()
        viewport.update()

    # ---- Input ----------------------------------------------------------------
    def on_hover(self, ctx: ToolContext) -> None:
        vp = ctx.viewport
        g = vp.pick_group(ctx.screen.x(), ctx.screen.y())
        if g is not None and g is not self.first and self._is_solid(vp.scene, g):
            badge = "1" if self.first is None else "2"
        else:
            badge = "no"
        if badge != self._badge:
            self._badge = badge
            apply = getattr(vp, "_apply_tool_cursor", None)
            if apply is not None:
                apply()

    def on_click(self, ctx: ToolContext) -> None:
        vp = ctx.viewport
        g = vp.pick_group(ctx.screen.x(), ctx.screen.y())
        if g is None or g is self.first:
            return
        if not self._is_solid(vp.scene, g):
            vp.flash_status(tr(_ERRORS["not a solid"]), 4000)
            return
        if self.first is None:
            self.first = g
            vp.scene.selection = {g}
            vp.scene.version += 1
            vp.update()
            return
        made = self._execute(vp, [self.first, g])
        if made and self.op in self._CHAINS:
            self.first = made[0]           # keep adding solids to it
        else:
            self.first = None
            if not made:
                vp.scene.selection.clear()
                vp.scene.version += 1
        self._badge = "no"
        vp.update()

    # ---- Pointer ----------------------------------------------------------------
    @property
    def qt_cursor(self):
        from views.icons import solid_cursor
        return solid_cursor(self._badge)

    # ---- Internals --------------------------------------------------------------
    def _is_solid(self, scene, group) -> bool:
        """Cached per scene version: the check walks the whole mesh and the
        hover asks on every move."""
        if self._cache_version != scene.version:
            self._cache = {}
            self._cache_version = scene.version
        key = id(group)
        if key not in self._cache:
            self._cache[key] = solids.is_solid(group)
        return self._cache[key]

    def _execute(self, viewport, groups) -> list:
        cmd = solids.SolidOperationCommand(self.op, groups)
        try:
            cmd.prepare()
        except solids.SolidError as err:
            viewport.flash_status(tr(_ERRORS.get(str(err), str(err))), 5000)
            return []
        viewport.history.execute(cmd)
        viewport.update()
        return list(cmd.created or [])


class OuterShellTool(SolidTool):
    name = "Outer Shell"
    description = (
        "Merge the selected solids into one, keeping only their outer "
        "skin.")
    op = solids.OUTER_SHELL


class UnionTool(SolidTool):
    name = "Union"
    description = "Join solids into a single solid."
    op = solids.UNION


class SubtractTool(SolidTool):
    name = "Subtract"
    description = (
        "Cut the first solid clicked out of the second, and remove "
        "the first.")
    op = solids.SUBTRACT


class TrimTool(SolidTool):
    name = "Trim"
    description = (
        "Cut the first solid clicked out of the second, and keep the "
        "first.")
    op = solids.TRIM


class IntersectTool(SolidTool):
    name = "Intersect"
    description = "Keep only the part where the solids overlap."
    op = solids.INTERSECT


class SplitTool(SolidTool):
    name = "Split"
    description = (
        "Split two overlapping solids into their separate parts and "
        "their common part.")
    op = solids.SPLIT


def _owner_of(scene, group):
    from core.history import group_owner_list
    return group_owner_list(scene, group) or scene.groups


def split_with_plane(viewport, plane, targets=None) -> list:
    """Cut the solids ``plane`` goes through (or ``targets``) in two along
    it, the plane going away — one undo step (:mod:`core.cut_plane`).
    Returns the pieces; on failure says why and returns ``[]``."""
    from core import cut_plane
    scene = viewport.scene
    if cut_plane.plane_of(plane) is None:
        viewport.flash_status(tr(_ERRORS["not a plane"]), 5000)
        return []
    if not targets:
        targets = cut_plane.crossed_solids(plane, _owner_of(scene, plane))
    if not targets:
        viewport.flash_status(tr(_ERRORS["no cut"]), 5000)
        return []
    cmd = cut_plane.SplitWithPlaneCommand(plane, targets)
    try:
        cmd.prepare()
    except solids.SolidError as err:
        viewport.flash_status(tr(_ERRORS.get(str(err), str(err))), 5000)
        return []
    viewport.history.execute(cmd)
    viewport.update()
    return cmd.created


def selected_cut_plane(scene, selection=None):
    """The cut plane in the selection to split with: a generated one, or
    a single selected group holding one flat face; else ``None``."""
    from core import cut_plane
    from core.group import Group
    selection = scene.selection if selection is None else selection
    picked = [g for g in selection if isinstance(g, Group)]
    marked = [g for g in picked if cut_plane.is_cut_plane(g)]
    if marked:
        return marked[0]
    if len(picked) == 1 and cut_plane.plane_of(picked[0]) is not None:
        return picked[0]
    return None


class SplitPlaneTool(Tool):
    """Split with Plane (#888). Picked with solids selected, it puts a cut
    plane through them and hands over to Move to place it; picked with a
    cut plane selected, it splits along it (as right-click ▸ Split with
    This Plane and Enter do). Either way it goes back to Select or Move:
    the tool itself takes no clicks."""

    name = "Split with Plane"
    description = ("Put a plane through the selected solids; place it, "
                   "then split them in two along it.")
    uses_snap = False

    def on_activate(self, viewport) -> None:
        from core import cut_plane
        from core.group import Group
        from core.history import InsertGroupCommand
        scene = viewport.scene
        win = viewport.window() if hasattr(viewport, "window") else None
        back = getattr(win, "_activate_tool", None)
        plane = selected_cut_plane(scene)
        if plane is not None:
            others = [g for g in scene.selection if isinstance(g, Group)
                      and g is not plane and solids.is_solid(g)]
            split_with_plane(viewport, plane, others or None)
            if callable(back):
                back("select")
            return
        picked = [g for g in scene.selection if isinstance(g, Group)]
        solid = [g for g in picked if solids.is_solid(g)]
        if not solid:
            viewport.flash_status(tr(_ERRORS["not a solid"]) if picked else tr(
                "Select the solids to cut, then pick Split with Plane"), 5000)
            if callable(back):
                back("select")
            return
        made = cut_plane.make_cut_plane(solid)
        ctx = getattr(scene, "edit_group", None)
        if ctx is not None and getattr(ctx, "xform", None) is not None:
            # The solids' geometry is in the open container's space;
            # InsertGroupCommand expects the world.
            from core.group import transformed_mesh
            made.mesh = transformed_mesh(made.mesh, ctx.xform)
        viewport.history.execute(InsertGroupCommand(made))
        scene.selection = {made}
        scene.version += 1
        viewport.flash_status(tr(
            "Place the plane with Move or Rotate, then right-click it ▸ "
            "Split with This Plane (or Enter)"), 8000)
        viewport.update()
        if callable(back):
            back("move")

    def on_deactivate(self, viewport) -> None:
        pass
#: What each does, in a word or two: the label by the pointer (the live
#: tools), so the operation reads at a glance where the eye already is.
_LIVE_SAYS = {solids.UNION: "Union: adds the piece",
              solids.SUBTRACT: "Subtract: the piece cuts a hole",
              solids.INTERSECT: "Intersect: only what both share stays"}


class LiveCutTool(SolidTool):
    """Subtract that keeps the piece: hidden, still cutting, and the result
    follows it (core/live_cut.py). :class:`LiveUnionTool` and
    :class:`LiveIntersectTool` do the same with their operation; the three
    sit on the Live Booleans toolbar, one button each. The piece can be any
    closed solid the user made: a box, a cylinder, a whole window frame."""
    name = "Live Subtract"
    description = (
        "Cut the first solid clicked out of the second and hide it: the "
        "hole follows it when it is moved or changed.")
    op = "live_cut"
    #: What the piece does to the object (core/live_cut.py).
    live_op = solids.SUBTRACT
    #: Keeps the ghosts on while active (tools.live_cut_tool).
    shows_ghosts = True

    def __init__(self) -> None:
        super().__init__()
        #: Where the pointer is, for the label that says the operation.
        self._label_at = None
        #: A live piece under the pointer, before the first pick: it is
        #: outlined, and a click opens it (as with the Opening tool).
        self.hover_piece = None

    def value_label(self):
        """The operation, by the pointer, all the time the tool is in hand.
        Over a piece already made, what a click does instead."""
        if self._label_at is None:
            return None
        if self.hover_piece is not None:
            return (tr("Click: edit «{name}»", name=self.hover_piece.name),
                    self._label_at)
        return (tr(_LIVE_SAYS[self.live_op]), self._label_at)

    def rubber_band_lines(self):
        if self.hover_piece is not None:
            from tools.live_cut_tool import piece_outline
            return piece_outline(self.hover_piece)
        return []

    def on_hover(self, ctx: ToolContext) -> None:
        if ctx.world is not None:
            self._label_at = QVector3D(ctx.world)
        piece = None
        if self.first is None:
            from tools.live_cut_tool import piece_under
            piece = piece_under(ctx.viewport, ctx.screen.x(), ctx.screen.y(),
                                ctx.world)
        if piece is not self.hover_piece:
            self.hover_piece = piece
            ctx.viewport.update()
        super().on_hover(ctx)

    @property
    def qt_cursor(self):
        from views.icons import solid_cursor
        return solid_cursor(self._badge, self.live_op)

    def on_activate(self, viewport) -> None:
        from tools.live_cut_tool import show_ghosts
        show_ghosts(self, viewport)
        super().on_activate(viewport)

    def on_deactivate(self, viewport) -> None:
        from tools.live_cut_tool import hide_ghosts
        super().on_deactivate(viewport)
        hide_ghosts(self, viewport)

    def on_click(self, ctx: ToolContext) -> None:
        # Before the first pick, a click on a piece already made (its ghost,
        # or what it made in a result) opens it, as with the Opening tool.
        from tools.live_cut_tool import open_piece, piece_under
        vp = ctx.viewport
        piece = (piece_under(vp, ctx.screen.x(), ctx.screen.y(), ctx.world)
                 if self.first is None else None)
        if piece is not None:
            self.hover_piece = None
            open_piece(vp, piece)
            return
        super().on_click(ctx)

    def _is_solid(self, scene, group) -> bool:
        from core.live_cut import cutter_info
        return (cutter_info(group) is None
                and super()._is_solid(scene, group))

    def _execute(self, viewport, groups) -> list:
        from core.live_cut import LiveCutCommand
        cmd = LiveCutCommand(*groups, op=self.live_op)
        try:
            cmd.prepare()
        except solids.SolidError as err:
            viewport.flash_status(tr(_ERRORS.get(str(err), str(err))), 5000)
            return []
        viewport.history.execute(cmd)
        viewport.flash_status(tr(
            "Done. Click the ghost of the piece to move or change it"), 6000)
        viewport.update()
        return [groups[1]]


class LiveUnionTool(LiveCutTool):
    """Union that keeps the piece: it is added, hidden, and what it adds
    follows it."""
    name = "Live Union"
    description = (
        "Add the first solid clicked to the second and hide it: what it "
        "adds follows it when it is moved or changed.")
    op = "live_union"
    live_op = solids.UNION


class LiveIntersectTool(LiveCutTool):
    """Intersect that keeps the piece: only what both share stays, and it
    follows the piece."""
    name = "Live Intersect"
    description = (
        "Keep only what the first solid clicked shares with the second, and "
        "hide it: the result follows it when it is moved or changed.")
    op = "live_intersect"
    live_op = solids.INTERSECT


#: Tool key → class, in the classic order (toolbar and menu).
SOLID_TOOLS = (
    ("outer_shell", OuterShellTool), ("solid_union", UnionTool),
    ("solid_subtract", SubtractTool), ("solid_trim", TrimTool),
    ("solid_intersect", IntersectTool), ("solid_split", SplitTool),
    ("solid_split_plane", SplitPlaneTool),
    ("solid_live_union", LiveUnionTool), ("solid_live_cut", LiveCutTool),
    ("solid_live_intersect", LiveIntersectTool),
)
