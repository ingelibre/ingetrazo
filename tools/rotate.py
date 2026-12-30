# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Rotate tool (Q): turn geometry with the classic protractor.

The instrument is the shared :class:`~tools.protractor.ProtractorBase` —
Rotate shows the same protractor as the Protractor tool:

- Before the centre click the disc follows the cursor, aligned to the face
  underneath and coloured by the rotation axis (red/green/blue on axis
  planes); arrow keys lock the plane, Shift freezes it.
- CLICK-DRAG from the centre sets a custom rotation axis along the drag
  (the classic fold-along-a-line gesture); a plain click keeps the inferred
  plane.
- Second click sets the reference arm; the geometry swings live with the
  cursor, snapping to the 15° ticks near the disc and free at 0.1° farther
  out. A third click commits; typing degrees or a rise:run slope commits
  exactly (sign follows the current drag direction).
- Tapping Ctrl toggles COPY mode: the original stays put and a rotated copy
  is created (a component instance copies as a sibling instance). The copy's
  wireframe previews at the cursor angle.
- After the commit the angle stays hot: typing a value + Enter redoes the
  rotation at the new angle, until the next click or tool change.
- Esc cancels and puts the geometry back.

Rotation is rigid on the rotated set, but rotating a subset of a connected
model can warp attached faces — the command autofolds them, same as Move.
"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D

from core.group import Group, copy_group, transformed_attrs
from core.history import (
    AddEdgeCommand,
    AddFaceCommand,
    AddGuideCommand,
    Command,
    CompoundCommand,
    InsertGroupCommand,
    RotateGroupCommand,
    RotateGuidesCommand,
    RotateVerticesCommand,
    rotation_matrix,
)
from core.i18n import tr
from core.mesh import Edge, Face, Mesh
from core.axes import plane_axes  # drawing axes (#44)
from core.guide import is_guide
from tools.base import ToolContext
from tools.move import (
    begin_verts_preview_for, copied_guide, faces_on_verts, gather_clouds,
    gather_targets, groups_ghost_segments, guide_ghost_segments,
    place_clouds)
from tools.protractor import ProtractorBase


class _MergeCopiedFaces(Command):
    """Merge only overlaps between a rotated copy and geometry outside it.

    All copies are stamped first. One lazy snapshot protects their combined
    mesh edit; undo restores the stamped faces before their add commands
    remove them. Disjoint copies need no snapshot and retain their topology.
    """

    keeps_groups = True

    def __init__(self, batches) -> None:
        self._batches = batches
        self._before = self._after = None
        self._selection_before = self._selection_after = None
        self._context = None

    def do(self, scene) -> None:
        if self._after is not None:
            scene.mesh.restore_state(self._after)
            if scene.edit_group is self._context:
                scene.selection = set(self._selection_after)
            scene.version += 1
            return
        from core.history import _merge_overlapping_planes

        def checkpoint():
            if self._before is None:
                self._before = scene.mesh.capture_state()
                self._selection_before = set(scene.selection)
                self._context = scene.edit_group

        pending = {c.face for batch in self._batches for c in batch if c.face is not None}
        for batch in self._batches:
            added = {c.face for c in batch if c.face is not None}
            pending.difference_update(added)
            # Include earlier array members (and their rebuilt regions), but
            # never merge the supplied faces of one copy against each other.
            before = [f for f in scene.mesh.faces if f not in pending and f not in added]
            _merge_overlapping_planes(scene, before, [c.face for c in batch],
                                       on_rebuild=checkpoint)
        if self._before is not None:
            self._after = scene.mesh.capture_state()
            self._selection_after = set(scene.selection)

    def undo(self, scene) -> None:
        if self._before is not None:
            scene.mesh.restore_state(self._before)
            if scene.edit_group is self._context:
                scene.selection = set(self._selection_before)
            scene.version += 1


class RotateTool(ProtractorBase):
    name = "Rotate"
    shortcut = "Q"
    option_copies = True
    description = (
        "Turn the selection around a centre with the protractor; Ctrl "
        "leaves a copy behind.")
    vcb_label = "Angle"
    accepts_angle_ratio = True  # VCB "3:12" (rise:run) arrives as degrees
    accepts_array = True  # VCB "3x" / "/3" after a copy: a POLAR array

    def __init__(self) -> None:
        super().__init__()
        self._groups: list[Group] = []
        self._splanes: list = []               # section planes being rotated
        self._images: list = []                # reference images being rotated
        self._clouds: list = []                # point clouds being rotated
        self._moved_guides: list = []                # selected construction guides
        self._positions: list[QVector3D] = []
        self._verts: list = []
        self._sel_faces: list = []          # for copy mode (loose geometry)
        self._sel_edges: list = []
        self._base_segments: list = []      # wireframe for the copy preview
        self._groups_ghost_due = False
        self._preview_deg = 0.0
        self._orig = None                   # the preview's snapshot
        self._copy = False                  # Ctrl: rotate a COPY
        self._ctrl_toggled = False          # …by the Ctrl still held down
        self._last: dict | None = None      # hot retype of the last rotation

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._reset()
        self._copy = False
        self._last = None

    def on_deactivate(self, viewport) -> None:
        self._revert_preview(viewport)
        self._end_vp_preview(viewport)
        self._reset()
        self._copy = False
        self._last = None
        self._axis_pick = None
        self.hover_point = None

    @property
    def cursor_plus(self) -> bool:
        """The little + beside the cursor while Ctrl has it making a COPY,
        as the Tape shows its guide mode: the status-bar flash alone was
        easy to miss."""
        return self._copy

    # ---- Keyboard -----------------------------------------------------------
    def on_key(self, viewport, key: int, modifiers) -> bool:
        # Ctrl toggles copy mode (rotate a copy, original stays).
        if key == Qt.Key_Control:
            self._toggle_copy(viewport)
            self._ctrl_toggled = True
            return True
        return super().on_key(viewport, key, modifiers)

    def _toggle_copy(self, viewport, say: bool = True) -> None:
        self._copy = not self._copy
        if self._copy:
            self._revert_preview(viewport)      # the original stops swinging
            if say:
                viewport.flash_status(tr("Rotate a copy: on"))
        elif say:
            viewport.flash_status(tr("Rotate a copy: off"))
        apply = getattr(viewport, "_apply_tool_cursor", None)
        if apply is not None:
            apply()                      # the + appears or disappears now
        viewport.update()

    def on_key_release(self, viewport, key: int) -> bool:
        # The copy toggle happens on the Ctrl PRESS, so the + shows at
        # once; a Ctrl that turns out to be part of a shortcut (Ctrl+Z,
        # Ctrl+C…) takes it back on the release, silently — the Tape's
        # #183, where Ctrl+Z switched its mode without a word.
        if key != Qt.Key_Control or not self._ctrl_toggled:
            return False
        self._ctrl_toggled = False
        tapped = getattr(viewport, "ctrl_tapped", None)
        if callable(tapped) and not tapped():
            self._toggle_copy(viewport, say=False)
        return True

    # ---- Spatial input ------------------------------------------------------
    def on_click(self, ctx: ToolContext) -> None:
        viewport = ctx.viewport
        self._last = None            # a click ends the retype window
        if self.start_point is None:
            groups, positions = gather_targets(ctx)
            from core.section import SectionPlane
            splanes = [p for p in viewport.scene.selection
                       if isinstance(p, SectionPlane)]
            if not splanes and not viewport.scene.selection:
                # Rotate grabs a section plane directly by its
                # frame, no pre-selection needed.
                pick = getattr(viewport, "pick_section_plane", None)
                sp = (pick(ctx.screen.x(), ctx.screen.y())
                      if pick is not None else None)
                if sp is not None:
                    splanes = [sp]
                    groups, positions = [], []
            from tools.move import gather_images
            images = gather_images(ctx)
            clouds = gather_clouds(ctx)
            guides = [g for g in viewport.scene.selection
                      if is_guide(g)]
            if not (groups or positions or splanes or images or guides
                    or clouds):
                viewport.flash_status(
                    tr("Select (or click) the geometry to rotate first"))
                return
            self._groups = groups
            self._splanes = splanes
            self._images = images
            self._clouds = clouds
            self._moved_guides = guides
            self._positions = positions
            mesh = viewport.scene.mesh
            self._verts = [v for v in (mesh.vertex_at(p) for p in positions)
                           if v is not None]
            self._vp_preview = False
            self._bent_faces = []
            if groups and not self._verts and not positions:
                # Groups-only rotate: viewport-side preview (see MoveTool) —
                # the classic-group live rotate walked 190k vertices in
                # Python and forced a 7 s chunk rebuild EVERY frame.
                begin = getattr(viewport, "begin_groups_preview", None)
                if begin is not None:
                    begin(groups)
                    self._vp_preview = True
            elif self._verts:
                # Vertices of a big open group or of the big loose model:
                # Move's vertex-drag preview, turned — nothing mutated
                # until the commit, what rides drawn through the rotation,
                # the faces it bends drawn turned here (preview_faces).
                # Each frame re-walked the whole loose model before
                # (~0.35 s for 6 400 faces, 21-11). Objects grabbed with
                # them turn through the same matrix (a mixed turn): both
                # preview, or the live turn stays for the whole.
                begin = getattr(viewport, "begin_verts_preview", None)
                got = (begin_verts_preview_for(begin, self._verts,
                                               self._groups)
                       if begin is not None else None)
                if got is not None:
                    self._bent_faces, _e, self._bent_paint = got
                    self._vp_preview = True
            self._gather_copy_entities(ctx)
            self.start_point = ctx.world
            # The centre's plane, kept so a later arrow lock can be released
            # back to it (same fix as the Protractor's shared on_key).
            self._centre_plane = (self.start_point, QVector3D(self._axis()))
            self._axis_drag_armed = True   # a DRAG from here sets the axis
            return
        if self.ref_point is None:
            arm = ctx.world - self.start_point
            if arm.length() < 1e-6:
                return
            axis = QVector3D(self._axis())
            if axis.length() > 1e-9:
                axis.normalize()
                flat = arm - axis * QVector3D.dotProduct(arm, axis)
                if flat.length() < 1e-6 * max(1.0, arm.length()):
                    # A reference along the axis gives no angle to turn
                    # through: every later click was silently ignored
                    # (#1725).
                    viewport.flash_status(tr(
                        "That point lies on the rotation axis: pick one "
                        "off it, or change the axis with the arrow keys"))
                    return
            self.ref_point = ctx.world
            return
        self._note_snap(ctx)
        deg = self._commit_deg(ctx.world)
        if deg is not None:
            self._commit(viewport, deg)

    def on_hover(self, ctx: ToolContext) -> None:
        self.hover_point = ctx.world
        self._track_axis_drag(ctx.viewport)   # live tilt preview (issue #25)
        self._infer_plane(ctx)
        self._update_screen_metrics(ctx)
        self._note_snap(ctx)
        if self.ref_point is not None and not self._copy:
            deg = self._commit_deg(ctx.world)
            if deg is not None:
                self._apply_preview(ctx.viewport, deg)
        ctx.viewport.update()

    def on_release(self, viewport) -> None:
        """A real DRAG from the centre fixes the rotation axis along it
        (the classic fold gesture); a plain click keeps the inferred plane.
        The gesture lives in :class:`ProtractorBase`, shared with the
        Protractor tool."""
        if self._release_axis_drag(viewport):
            viewport.flash_status(tr("Rotation axis set along the drag"))

    def on_value(self, viewport, value) -> bool:
        if isinstance(value, tuple):
            return False
        if self.ref_point is not None:
            # The typed angle turns the way the user is currently dragging.
            sign = -1.0 if self._preview_deg < 0 else 1.0
            if self._copy and self.hover_point is not None:
                cur = self._angle_to(self.hover_point)
                sign = -1.0 if (cur is not None and cur < 0) else 1.0
            self._commit(viewport, sign * abs(value))
            return True
        if self._last is not None:
            # Hot retype: redo the rotation just made at the new
            # angle. A typed negative flips the side.
            last = self._last
            stack = getattr(viewport.history, "undo_stack", None)
            if not stack or stack[-1] is not last["cmd"]:
                self._last = None
                return False
            side = last["sign"] * (1.0 if value >= 0 else -1.0)
            deg = side * abs(value)
            viewport.history.undo()
            cmd = last["build"]([deg])
            if cmd is None:
                self._last = None
                return False
            viewport.history.execute(cmd)
            last["cmd"] = cmd
            last["deg"] = deg
            viewport.update()
            return True
        return False

    def array_pending(self, viewport) -> bool:
        """Whether a rotate-COPY was just made, so «3x» / «/3» would fan a
        polar array: a bare «x» then opens the value box (#542). The same
        test ``on_array_value`` applies."""
        last = self._last
        if last is None or not last.get("copy") or self.ref_point is not None:
            return False
        stack = getattr(viewport.history, "undo_stack", None)
        return bool(stack) and stack[-1] is last["cmd"]

    def close_array_window(self) -> None:
        """Esc right after a rotate-copy: «3x» / «/3» stop applying and a
        bare X is the Text shortcut again (#542)."""
        self._last = None

    def on_array_value(self, viewport, count: int, mode: str) -> bool:
        """The classic polar array, typed right after a rotate-COPY: ``3x``
        lays three copies at multiples of the angle (30° → 30/60/90) and
        ``/3`` three copies dividing it (90° → 30/60/90). Retyping re-lays
        the fan; the window closes at the next click or tool change.

        Move had this since issue #20 and Rotate did not, so the typed
        number fell through to ``on_value`` and turned into an angle
        (issue #24, @pacaeiro)."""
        last = self._last
        if (last is None or not last.get("copy")
                or self.ref_point is not None or count < 1):
            return False
        stack = getattr(viewport.history, "undo_stack", None)
        if not stack or stack[-1] is not last["cmd"]:
            self._last = None
            return False
        deg = last["deg"]
        if mode == "/":
            degs = [deg * (k / float(count)) for k in range(1, count + 1)]
        else:
            degs = [deg * float(k) for k in range(1, count + 1)]
        viewport.history.undo()
        cmd = None
        if last.get("live"):
            # Groups only: the fan stays live — one container that
            # remembers the count and the angle, editable in Entity Info.
            from core.array import make_array, rotate_recipe
            cmd = make_array(viewport, last["live"], rotate_recipe(
                last["center"], last["axis"], deg, count, mode))
        if cmd is None:
            cmd = last["build"](degs)
        if cmd is None:
            self._last = None
            return False
        viewport.history.execute(cmd)
        last["cmd"] = cmd
        viewport.flash_status(tr("{n} copies").format(n=count))
        viewport.update()
        return True

    def on_cancel(self, viewport) -> None:
        self._revert_preview(viewport)
        self._end_vp_preview(viewport)
        self._reset()
        self._last = None
        apply = getattr(viewport, "_apply_tool_cursor", None)
        if apply is not None:
            apply()                      # one operation done: the + goes
        viewport.update()

    # ---- Snap exclusion -----------------------------------------------------
    def snap_excluded(self):
        """The geometry swinging live, left out of the snap candidates so
        the tool never infers against itself (issue #19). Mirrors
        MoveTool.snap_excluded; in copy mode the original stays put."""
        if self.ref_point is None or self._copy:
            return None
        edges: set[int] = set()
        for v in self._verts:
            for e in getattr(v, "edges", ()):
                edges.add(id(e))
        groups = {id(g) for g in self._groups}
        if not edges and not groups:
            return None
        return edges, groups

    def moving_face_ids(self) -> set:
        """The loose faces the turn bends or carries, as Move gives them:
        the cursor never lands on them nor takes their centre — it would
        follow the face, the face the cursor."""
        if self.ref_point is None or self._copy:
            return set()
        return faces_on_verts(self)

    def moving_guide_ids(self) -> set:
        """The guides swinging live, kept out of the snap (#627)."""
        if self.ref_point is None or self._copy:
            return set()
        return {id(g) for g in self._moved_guides}

    def moving_cloud_ids(self) -> set:
        """The point clouds swinging live, kept out of the snap (#1920)."""
        if self.ref_point is None or self._copy:
            return set()
        return {id(c) for c in self._clouds}

    # ---- Visual preview -----------------------------------------------------
    def rubber_band_lines(self):
        centre = (self.start_point if self.start_point is not None
                  else self.hover_point)
        if centre is None:
            return []
        # The disc the drag from the vertex WOULD land on, drawn as the hand
        # moves instead of only at the release (issue #25).
        tilt = self._axis_drag_live if self._axis_drag_armed else None
        segments = list(self._protractor_disc(centre, tilt))
        if self.start_point is None or self.hover_point is None:
            return segments
        segments.append((self.start_point, self.hover_point))
        if self.ref_point is not None:
            segments.append((self.start_point, self.ref_point))
            deg = self._commit_deg(self.hover_point)
            if deg is not None:
                segments.extend(self._arc_segments(deg))
                if self._copy and self._groups_ghost_due:
                    self._groups_ghost_due = False
                    self._base_segments[:0] = groups_ghost_segments(
                        self._groups)
                if self._copy and self._base_segments:
                    # Copy mode: the original stays put — preview the rotated
                    # COPY as a wireframe at the cursor angle.
                    m = rotation_matrix(self.start_point, self._axis(), deg)
                    segments.extend(
                        (m.map(a), m.map(b)) for a, b in self._base_segments)
        return segments

    def preview_faces(self):
        """Mid vertex rotation (see begin_verts_preview): the faces it
        bends, drawn turned — Move's :class:`tools.move._MovedFaces`, made
        once per angle."""
        bent = getattr(self, "_bent_faces", None)
        if (not bent or not getattr(self, "_vp_preview", False)
                or self.start_point is None):
            return []
        # Copy mode parks the turn at 0°: the bent faces where they are,
        # or they left a hole in the model.
        from tools.move import _MovedFaces
        # Not turned yet (no reference arm, or put back): the faces where
        # they are, exactly — a turn by 0° maps them through the centre.
        m = (rotation_matrix(self.start_point, self._axis(),
                             self._preview_deg)
             if self._preview_deg else None)
        key = (id(bent), tuple(m.data()) if m is not None else None)
        memo = getattr(self, "_moved_memo", None)
        if memo is not None and memo[0] == key and memo[1] is bent:
            return memo[2]
        parts = getattr(self, "_moved_parts", None)
        if parts is None or parts[0] is not bent:
            shown = [f for f in bent if not f.attrs.get("hidden")]
            parts = self._moved_parts = (
                bent, shown, frozenset(id(v) for v in self._verts))
        out = _MovedFaces(parts[1], parts[2],
                          getattr(self, "_bent_paint", None),
                          QVector3D(0.0, 0.0, 0.0), m)
        self._moved_memo = (key, bent, out)
        return out

    def _arc_segments(self, deg: float):
        """Protractor arc between the two arms, at the reference radius."""
        u, v = plane_axes(self._axis())
        a = self.ref_point - self.start_point
        r = a.length() * 0.75
        a0 = math.atan2(QVector3D.dotProduct(a, v), QVector3D.dotProduct(a, u))
        steps = max(2, int(abs(deg) // 10) + 1)
        pts = []
        for k in range(steps + 1):
            t = a0 + math.radians(deg) * k / steps
            pts.append(self.start_point + (u * math.cos(t) + v * math.sin(t)) * r)
        return list(zip(pts, pts[1:]))

    def value_label(self):
        if self.ref_point is None or self.hover_point is None:
            return None
        deg = self._display_deg(self.hover_point)
        if deg is None:
            return None
        from core.units import fmt_angle_deg
        return (fmt_angle_deg(deg, signed=True), self.hover_point)

    def vcb_caption(self) -> str:
        return "Angle"

    # ---- Internals ----------------------------------------------------------
    def _gather_copy_entities(self, ctx: ToolContext) -> None:
        """The faces/edges copy mode duplicates, and the wireframe segments
        the copy preview swings (group wireframe, or the loose selection)."""
        viewport = ctx.viewport
        self._sel_faces, self._sel_edges, self._base_segments = [], [], []
        self._groups_ghost_due = True     # asked of only when copying (#1092)
        cam = getattr(viewport, "camera", None)
        reach = max(float(getattr(cam, "distance", 10.0)), 1e-3)
        self._base_segments.extend(guide_ghost_segments(self._moved_guides, reach))
        sel = list(viewport.scene.selection)
        if not sel and not self._groups:
            # Nothing selected and no group hover-picked: the click grabbed
            # the loose entity under the cursor (mirror of gather_targets).
            edge = viewport.pick_edge(ctx.screen.x(), ctx.screen.y())
            if edge is not None:
                sel = [edge]
            else:
                face = viewport.pick_face(ctx.screen.x(), ctx.screen.y())
                if face is not None:
                    sel = [face]
        self._sel_faces = [f for f in sel if isinstance(f, Face)]
        self._sel_edges = [e for e in sel if isinstance(e, Edge)]
        for f in self._sel_faces:
            for lp in (list(f.vertices), *[list(h) for h in f.holes]):
                n = len(lp)
                for i in range(n):
                    self._base_segments.append(
                        (QVector3D(lp[i]), QVector3D(lp[(i + 1) % n])))
        for e in self._sel_edges:
            self._base_segments.append((QVector3D(e.a), QVector3D(e.b)))

    def _snapshot(self) -> dict:
        """The rotating set exactly as it was before the preview touched it.

        The live preview used to turn everything by the DELTA of each mouse
        move and, to cancel or commit, turn it back by the total: hundreds
        of single-precision rotations that do not cancel, so the geometry
        the commit started from had already drifted (issue #163). Every
        preview frame is now computed from this copy, and reverting puts
        these exact values back."""
        snap = getattr(self, "_orig", None)
        if snap is not None:
            return snap
        from PySide6.QtGui import QMatrix4x4
        snap = {"xf": [], "gv": [], "v": [], "sp": [], "im": [], "gd": [],
                "pc": [(c, c.xform.copy()) for c in self._clouds]}
        vp_only = getattr(self, "_vp_preview", False)
        if not vp_only:
            for group in self._groups:
                if getattr(group, "xform", None) is not None:
                    snap["xf"].append((group, QMatrix4x4(group.xform)))
                else:
                    snap["gv"].extend((group.mesh, vx, QVector3D(vx.position))
                                      for vx in list(group.mesh.vertices))
            snap["v"] = [(vx, QVector3D(vx.position)) for vx in self._verts]
        snap["sp"] = [(sp, QVector3D(sp.point), QVector3D(sp.normal))
                      for sp in self._splanes]
        snap["im"] = [(im, QVector3D(im.origin), QVector3D(im.u),
                       QVector3D(im.v)) for im in self._images]
        snap["gd"] = [RotateGuidesCommand.state(g) for g in self._moved_guides]
        self._orig = snap
        return snap

    def _pose(self, viewport, m) -> None:
        """Place the rotating set at ``m`` applied to its snapshot
        (``None`` puts the snapshot back as it was)."""
        snap = self._snapshot()
        for group, xf in snap["xf"]:
            group.xform = (m * xf) if m is not None else xf
        for gmesh, vx, pos in snap["gv"]:
            gmesh.place_vertex(vx, m.map(pos) if m is not None else pos)
        for vx, pos in snap["v"]:
            viewport.scene.mesh.place_vertex(
                vx, m.map(pos) if m is not None else pos)
        for sp, point, normal in snap["sp"]:
            sp.point = m.map(point) if m is not None else QVector3D(point)
            n2 = m.mapVector(normal) if m is not None else QVector3D(normal)
            sp.normal = n2.normalized() if n2.length() > 1e-12 else normal
        for im, origin, u, v in snap["im"]:
            im.origin = m.map(origin) if m is not None else QVector3D(origin)
            im.u = m.mapVector(u) if m is not None else QVector3D(u)
            im.v = m.mapVector(v) if m is not None else QVector3D(v)
        for st in snap["gd"]:
            RotateGuidesCommand.place(st, m)
        if snap["pc"]:
            from core.history import numpy_matrix
            place_clouds(snap["pc"], None if m is None else numpy_matrix(m))
        if snap["xf"] or snap["gv"] or snap["v"]:
            viewport.scene.version += 1
        elif snap["pc"] or snap["im"]:
            # Pictures and clouds alone: nothing of the model moved, but the
            # other views must show the turn too — a view bump repaints
            # them all and keeps the model's caches.
            viewport.scene.bump_view()

    def _apply_preview(self, viewport, target_deg: float) -> None:
        m = rotation_matrix(self.start_point, self._axis(), target_deg)
        self._pose(viewport, m)
        self._preview_deg = target_deg
        if getattr(self, "_vp_preview", False):
            viewport.set_groups_preview_matrix(m)

    def _revert_preview(self, viewport) -> None:
        if getattr(self, "_orig", None) is not None:
            self._pose(viewport, None)       # the exact values from before
            self._orig = None
        self._preview_deg = 0.0
        if getattr(self, "_vp_preview", False):
            from PySide6.QtGui import QMatrix4x4
            viewport.set_groups_preview_matrix(QMatrix4x4())  # park, keep freeze

    def _end_vp_preview(self, viewport) -> None:
        end = getattr(viewport, "end_groups_preview", None)
        if getattr(self, "_vp_preview", False) and end is not None:
            end()
        self._vp_preview = False

    def _make_builder(self, scene=None):
        """A closure that builds the commit command for a given angle — kept
        by the hot-retype window so the rotation can be redone at a new angle
        after the tool has reset."""
        start = QVector3D(self.start_point)
        axis = QVector3D(self._axis())
        copy = self._copy
        groups = list(self._groups)
        splanes = list(self._splanes)
        images = list(self._images)
        clouds = list(self._clouds)
        guides = list(self._moved_guides)
        positions = list(self._positions)
        faces = list(self._sel_faces)
        edges = list(self._sel_edges)

        def build(degs):
            """One command for the whole operation. ``degs`` is a LIST of
            angles: a plain rotation passes one, a polar array passes the
            whole fan, and the copies land in a single undo step."""
            degs = [float(d) for d in degs]
            cmds: list = []
            if copy:
                id_map: dict[int, int] = {}
                face_batches = []
                for deg in degs:
                    batch = []
                    m = rotation_matrix(start, axis, deg)
                    from core.section import copy_scoped_sections, sync_owned_planes
                    sync_owned_planes(scene)
                    for group in groups:
                        g = copy_group(group)  # instance → sibling instance
                        planes = copy_scoped_sections(
                            getattr(scene, "section_planes", ()), group, g, matrix=m)
                        cmds.append(InsertGroupCommand(g, planes))
                        cmds.append(RotateGroupCommand(g, start, axis, deg))
                    for gd in guides:
                        cmds.append(AddGuideCommand(copied_guide(gd, m)))
                    for f in faces:
                        face_cmd = AddFaceCommand(
                            [m.map(v) for v in f.vertices],
                            holes=[[m.map(v) for v in h] for h in f.holes]
                            or None,
                            auto=False,
                            attrs=transformed_attrs(f.attrs, m),
                        )
                        cmds.append(face_cmd)
                        batch.append(face_cmd)
                    if batch:
                        face_batches.append(batch)
                    for e in edges:
                        curve = getattr(e, "curve", None)
                        # One fresh curve id per (curve, copy): the arms of
                        # an array are separate curves, not one long one.
                        key = None if curve is None else (curve, deg)
                        if key is not None and key not in id_map:
                            id_map[key] = Mesh.next_curve_id()
                        cmds.append(AddEdgeCommand(
                            m.map(e.a), m.map(e.b),
                            soft=getattr(e, "soft", False) or None,
                            curve=id_map.get(key),
                            polygon=getattr(e, "polygon", False) or None))
                if face_batches:
                    cmds.append(_MergeCopiedFaces(face_batches))
            else:
                # Nothing is copied, so there is only ever one angle.
                deg = degs[-1]
                cmds.extend(RotateGroupCommand(g, start, axis, deg)
                            for g in groups)
                if positions:
                    cmds.append(RotateVerticesCommand(
                        positions, start, axis, deg, carry_textures=True))
                if splanes:
                    from core.history import RotateSectionPlanesCommand
                    cmds.append(RotateSectionPlanesCommand(
                        splanes, start, axis, deg))
                if images:
                    from core.history import RotateImagePlanesCommand
                    cmds.append(RotateImagePlanesCommand(
                        images, start, axis, deg))
                if clouds:
                    from core.history import TransformPointCloudsCommand
                    cmds.append(TransformPointCloudsCommand(
                        clouds, TransformPointCloudsCommand.rotation(
                            start, axis, deg)))
                if guides:
                    cmds.append(RotateGuidesCommand(
                        guides, start, axis, deg))
            if not cmds:
                return None
            return cmds[0] if len(cmds) == 1 else CompoundCommand(cmds)

        return build

    def _commit(self, viewport, deg: float) -> None:
        self._revert_preview(viewport)
        self._end_vp_preview(viewport)
        if abs(deg) > 1e-9:
            build = self._make_builder(viewport.scene)
            copy = self._copy
            cmd = build([deg])
            if cmd is None and copy and self._clouds:
                # As Move says it: a copy leaves the clouds out.
                viewport.flash_status(tr("Point clouds are not copied"))
            if cmd is not None:
                viewport.history.execute(cmd)
                # The angle stays hot — typing a value + Enter
                # redoes this rotation until the next click or tool change,
                # and after a COPY «3x» / «/3» fan it into a polar array.
                self._last = {"cmd": cmd, "build": build, "deg": float(deg),
                              "copy": copy,
                              "sign": -1.0 if deg < 0 else 1.0,
                              # Groups and nothing else: «3x» makes a
                              # live polar array of them (core/array.py).
                              "live": (list(self._groups)
                                       if copy and not (self._sel_faces
                                                        or self._sel_edges
                                                        or self._moved_guides)
                                       else None),
                              "center": QVector3D(self.start_point),
                              "axis": QVector3D(self._axis())}
        self._reset()
        apply = getattr(viewport, "_apply_tool_cursor", None)
        if apply is not None:
            apply()                      # one operation done: the + goes
        viewport.update()

    def _reset(self) -> None:
        self._reset_protractor()
        self._groups = []
        self._splanes = []
        self._images = []
        self._clouds = []
        self._moved_guides = []
        self._positions = []
        self._verts = []
        self._sel_faces = []
        self._sel_edges = []
        self._base_segments = []
        self._groups_ghost_due = False
        self._preview_deg = 0.0
        self._orig = None       # the preview's snapshot (see _snapshot)
        self._bent_faces = []
        self._moved_parts = None
        self._moved_memo = None
        self._copy = False      # the Ctrl modifier arms ONE operation
