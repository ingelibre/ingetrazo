# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Move tool: drag geometry (and everything connected to it) to a new spot.

UX (the classic push/pull modeller behaviour):
- If there's a selection, Move acts on it; otherwise the first click grabs the
  edge / face under the cursor.
- First click sets the grab point (a snapped handle). Move the mouse — snap,
  axis lock (arrow keys) and the VCB all work, same as drawing — and the real
  geometry deforms live as you drag (faces tilt, walls stretch).
- Second click drops at the current offset. Typing a length + Enter moves
  exactly that far along the current direction; ``X;Y;Z`` + Enter is a 3D delta.
- Tapping Ctrl toggles COPY mode (issue #20): the original stays
  put and a translated copy is created (a component instance copies as a
  sibling instance); the copy's wireframe previews at the cursor. Right after
  a copy, typing ``3x`` (or ``3*``, ``*3``) makes an external array — three
  copies at multiples of the distance — and ``/3`` (or ``3/``) an internal
  one — three copies dividing the distance. Retyping re-lays the array.
- Esc (or switching tools) cancels and snaps the geometry back.

Move shifts *positions*: every point coincident with a grabbed vertex moves with
it, so connected faces deform instead of tearing — that's what lets you raise a
ridge edge into a gable roof.

The live preview mutates the scene directly (no history entry); the move only
lands on the undo stack on commit, and is reverted on cancel — so the undo
history stays clean while you still see the deformation as it happens.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QMatrix4x4, QVector3D

from core.group import Group, copy_group, transformed_attrs
from core.i18n import tr
from core.mesh import Edge, Face, Mesh
from core.dimension import Dimension
from core.guide import Guide, is_guide
from core.history import (AddEdgeCommand, AddFaceCommand, AddGuideCommand,
                          Command, CommandRejected, CompoundCommand,
                          InsertGroupCommand, MoveGroupCommand,
                          MoveDimensionsCommand, MoveGuidesCommand,
                          MoveTextLabelsCommand, MoveVerticesCommand)
from core.textlabel import TextLabel
from core.topology import _key
from tools.base import Tool, ToolContext
from core.units import fmt_len



def _dedup(positions: list[QVector3D]) -> list[QVector3D]:
    seen = set()
    out = []
    for p in positions:
        k = _key(p)
        if k not in seen:
            seen.add(k)
            out.append(QVector3D(p))
    return out


def gather_targets(ctx: ToolContext):
    """What a transform tool acts on: ``(groups, positions)``. EVERY selected
    (or hovered) group transforms as a unit — a mixed selection carries the
    groups AND the loose geometry together (rotating a whole drawing used to
    grab only the first group). Positions are the unique loose coordinates
    from the selection or the entity under the cursor. Shared by Move,
    Rotate and Scale."""
    viewport = ctx.viewport
    entities = list(viewport.scene.selection)
    if not entities:
        group = viewport.pick_group(ctx.screen.x(), ctx.screen.y())
        if group is not None:
            return [group], []
        edge = viewport.pick_edge(ctx.screen.x(), ctx.screen.y())
        if edge is not None:
            entities = [edge]
        else:
            face = viewport.pick_face(ctx.screen.x(), ctx.screen.y())
            if face is not None:
                entities = [face]
    groups = [ent for ent in entities if isinstance(ent, Group)]
    positions: list[QVector3D] = []
    for ent in entities:
        if isinstance(ent, Edge):
            positions.extend([ent.a, ent.b])
        elif isinstance(ent, Face):
            positions.extend(ent.vertices)
    return groups, _dedup(positions)


#: The most edges a Ctrl-copy's ghost draws one by one.
GHOST_EDGES = 4000


def groups_ghost_segments(groups) -> list:
    """Every edge of ``groups`` as a world segment: the wireframe a Ctrl-copy
    previews. A component's geometry lives in the placements it holds, so the
    ghost has to swing the whole subtree — the top-level mesh of an imported
    component is often empty. It reads every mesh, so it waits until a copy is
    asked for: on the first click of a plain move it built the whole group,
    seconds and gigabytes on a big one (#1092)."""
    from core.group import iter_placements
    from core.lazy_mesh import plan_of

    def edge_count(mesh):
        plan = plan_of(mesh)
        return len(mesh.edges) if plan is None else len(plan.edges)

    pieces = [list(iter_placements(g)) for g in groups]
    if sum(edge_count(pg.mesh) for ps in pieces for pg, _m in ps) > GHOST_EDGES:
        return _big_ghost(pieces)
    segments = []
    for placements in pieces:
        for pg, xf in placements:
            for e in pg.mesh.edges:
                a, b = QVector3D(e.a), QVector3D(e.b)
                if xf is not None:
                    a, b = xf.map(a), xf.map(b)
                segments.append((a, b))
    return segments


def _big_ghost(pieces) -> list:
    """The ghost of more than ``GHOST_EDGES`` edges: the hard ones alone
    (neither soft nor hidden) or, when they still are too many or a piece
    has none, each group's box — one box for hundreds of groups. Every line is
    painted again on each frame: a frame of 468 702 edges took sixteen
    seconds (#1583). A mesh not built yet stays so."""
    import numpy as np
    from core.group import np_affine
    from core.lazy_mesh import plan_of
    meshes: dict = {}

    def read(mesh):
        """``(corners, hard edges as an (N, 2, 3) array)``, once per mesh."""
        hit = meshes.get(id(mesh))
        if hit is None:
            plan = plan_of(mesh)
            if plan is not None:
                pts = plan.pos
                hard = pts[plan.edges[~(plan.soft | plan.hidden)]]
            else:
                pts = np.array([v.position.toTuple() for v in mesh.vertices],
                               dtype=np.float64).reshape((-1, 3))
                hard = np.array([(e.a.toTuple(), e.b.toTuple())
                                 for e in mesh.edges
                                 if not (e.soft or e.hidden)],
                                dtype=np.float64).reshape((-1, 2, 3))
            lo, hi = ((pts.min(axis=0), pts.max(axis=0)) if len(pts)
                      else (None, None))
            hit = meshes[id(mesh)] = (lo, hi, hard)
        return hit

    def mapped(pts, m):
        if m is None:
            return pts
        rot, trans = np_affine(m)
        return pts @ rot.T + trans

    def corners(lo, hi):
        return np.array([(x, y, z) for x in (lo[0], hi[0])
                         for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])

    hard = [len(read(pg.mesh)[2]) for ps in pieces for pg, _m in ps
            if read(pg.mesh)[0] is not None]
    if min(hard, default=0) > 0 and sum(hard) <= GHOST_EDGES:
        ends = np.concatenate([
            mapped(read(pg.mesh)[2].reshape((-1, 3)), m)
            for ps in pieces for pg, m in ps]).reshape((-1, 2, 3))
        return [(QVector3D(*a), QVector3D(*b)) for a, b in ends.tolist()]
    boxes = []
    for placements in pieces:
        root = placements[0][1]               # the box turns with its group
        inverse, ok = root.inverted() if root is not None else (None, True)
        if not ok:
            root = inverse = None
        ends = []
        for pg, m in placements:
            lo, hi, _hard = read(pg.mesh)
            if lo is not None:
                ends.append(mapped(mapped(corners(lo, hi), m), inverse))
        if ends:
            ends = np.concatenate(ends)
            boxes.append(mapped(corners(ends.min(axis=0), ends.max(axis=0)), root))
    if len(boxes) * 12 > GHOST_EDGES:
        ends = np.concatenate(boxes)
        boxes = [corners(ends.min(axis=0), ends.max(axis=0))]
    sides = [(i, i ^ bit) for bit in (1, 2, 4) for i in range(8) if not i & bit]
    return [(QVector3D(*box[i]), QVector3D(*box[k]))
            for box in (b.tolist() for b in boxes) for i, k in sides]


def gather_dimensions(ctx: ToolContext, groups, verts) -> dict:
    """Dimensions Move acts on, each with how: the selected ones, or (with
    nothing selected) the one under the cursor. ``"line"`` — both ends
    anchored to geometry: the dimension LINE slides and the extension
    lines stretch from their vertices (the user of DriveMeca's video:
    «no se puede mover después de colocarlo»); ``"rigid"`` — a free end
    travels with the delta. A dimension whose anchors are themselves
    being moved in this very drag is left alone: it rides along with its
    vertices, and shifting its line too would move it twice."""
    viewport = ctx.viewport
    dims = [d for d in viewport.scene.selection if isinstance(d, Dimension)]
    if not dims and not viewport.scene.selection:
        pick = getattr(viewport, "pick_dimension", None)
        d = pick(ctx.screen.x(), ctx.screen.y()) if pick else None
        if d is not None:
            dims = [d]
    moving_verts = {id(v) for v in verts}
    moving_groups = {id(g) for g in groups}
    out: dict = {}
    for d in dims:
        anchors = [an for an in (getattr(d, "anchor_" + w) for w in d._ENDS)
                   if an is not None]
        riding = [an for an in anchors
                  if id(an.vertex) in moving_verts
                  or any(id(g) in moving_groups for g in an.chain)]
        held = len(anchors) == len(d._ENDS)
        if held and len(riding) == len(anchors):
            continue                          # follows its vertices
        out[d] = "line" if held else "rigid"
    return out


def gather_labels(ctx: ToolContext) -> list[TextLabel]:
    """Leader texts Move acts on: the selected ones, or (with nothing
    selected) the one whose text block is under the cursor — the glyphs
    overdraw all geometry, so that grab is exclusive. Their label end
    translates while the anchor stays pinned — the classic Move-on-text
    behaviour."""
    viewport = ctx.viewport
    labels = [t for t in viewport.scene.selection if isinstance(t, TextLabel)]
    if not labels and not viewport.scene.selection:
        pick = getattr(viewport, "pick_text_label", None)
        lab = (pick(ctx.screen.x(), ctx.screen.y(), rect_only=True)
               if pick else None)
        if lab is not None:
            labels = [lab]
    return labels


def gather_guides(ctx: ToolContext) -> list[Guide]:
    """Construction guides Move acts on (#627): the selected ones, or (with
    nothing selected) the guide under the cursor. A loose edge under the
    cursor wins over the guide — the edge is the finer target — while the
    guide wins over the face or group behind it. To move something else
    from a point on a guide, select it first."""
    viewport = ctx.viewport
    guides = [g for g in viewport.scene.selection if is_guide(g)]
    if guides or viewport.scene.selection:
        return guides
    pick = getattr(viewport, "pick_guide", None)
    guide = pick(ctx.screen.x(), ctx.screen.y()) if pick else None
    if guide is None or not viewport.scene.entity_selectable(guide):
        return []
    if viewport.pick_edge(ctx.screen.x(), ctx.screen.y()) is not None:
        return []
    return [guide]


def guide_ghost_segments(guides, reach: float) -> list:
    """Wireframe of guides for a copy preview: a guide line as a segment
    ``reach`` long each way (its 10 km span would end behind the camera),
    a guide point as a small cross, plus its dashed segment's line."""
    out = []
    tick = reach * 0.02
    for g in guides:
        if g.direction is not None:
            d = g.direction * reach
            out.append((g.point - d, g.point + d))
            continue
        for ax in (QVector3D(tick, 0, 0), QVector3D(0, tick, 0),
                   QVector3D(0, 0, tick)):
            out.append((g.point - ax, g.point + ax))
        if g.origin is not None:
            out.append((QVector3D(g.origin), QVector3D(g.point)))
    return out


def copied_guide(guide, m: QMatrix4x4):
    """A new guide: ``guide`` carried by the transform ``m``. A circle stays
    a circle — centre mapped, plane normal rotated, radius kept — instead of
    collapsing into a guide line (Ctrl+copy of a guide circle, #238)."""
    from core.guide import GuideCircle
    if getattr(guide, "is_circle", False):
        return GuideCircle(m.map(guide.center),
                           m.mapVector(guide.normal),
                           guide.radius,
                           layer=getattr(guide, "layer", None))
    return Guide(m.map(guide.point),
                 None if guide.direction is None
                 else m.mapVector(guide.direction),
                 None if guide.origin is None else m.map(guide.origin))


def gather_images(ctx: ToolContext):
    """Reference images a transform tool acts on: the selected ones, or (with
    nothing selected) the picture under the cursor. Locked images are already
    filtered out by ``pick_image_plane`` — an aligned scan should not jump
    because the user grabbed near it. Shared by Move, Rotate and Scale."""
    from core.image_plane import ImagePlane
    viewport = ctx.viewport
    images = [e for e in viewport.scene.selection if isinstance(e, ImagePlane)]
    if not images and not viewport.scene.selection:
        pick = getattr(viewport, "pick_image_plane", None)
        hit = pick(ctx.screen.x(), ctx.screen.y()) if pick else None
        if hit is not None:
            images = [hit]
    return images


def selected_clouds(scene) -> list:
    """The point clouds of the selection a transform tool may act on
    (#1920): those ``scene.entity_selectable`` still allows — not on a
    locked or hidden layer. A cloud whose layer was locked while it was
    selected is left where it is, whatever road locked it."""
    from georef.pointcloud import CloudBase
    return [c for c in scene.selection
            if isinstance(c, CloudBase) and scene.entity_selectable(c)]


def gather_clouds(ctx: ToolContext) -> list:
    """Point clouds a transform tool acts on (#1920): the SELECTED ones,
    and only those (:func:`selected_clouds`). Unlike a picture, a cloud is
    never taken from under the cursor with nothing selected: a scan covers
    the whole view, and every grab of the model on top of it would carry
    the survey away. Selecting it first — its layer unlocked, which the
    point-cloud layer is not as it comes in — is the deliberate step.
    Shared by Move and Rotate; Scale asks :func:`selected_clouds`."""
    return selected_clouds(ctx.viewport.scene)


def place_clouds(originals, matrix) -> None:
    """Put each cloud of ``originals`` — ``(cloud, xform at the grab)`` —
    at ``matrix @ xform`` (a NumPy matrix), or exactly back where it was
    for ``None``. Every preview frame is computed from the grab, never as
    a step from the frame before: chained steps drift, and the cancel must
    leave the cloud where it stood to the last bit. Shared by Move, Rotate
    and Scale."""
    for cloud, x0 in originals:
        cloud.xform = x0.copy() if matrix is None else matrix @ x0


#: How near (px) the cursor must come to a rotation grip to take it.
GRIP_PX = 9.0
#: A grip nearer than this (px) to its face's centre on screen is not
#: offered: the face is too small to turn by its grips without stealing
#: every click meant to Move it.
GRIP_MIN_PX = 12.0
#: A grip reaches at most this fraction of its distance to the face centre.
GRIP_REACH = 1.0 / 3.0
#: With an axis locked, a drag shorter than this (px) is no drag: a typed
#: distance then goes the axis's positive way.
LOCK_DRAG_PX = 3.0
#: Where the four grips of a face sit: this fraction of the face's size
#: from its centre, along each of its two directions.
GRIP_SPREAD = 0.3
_FLAT = 1e-6


def _convex_hull(points) -> list:
    """Andrew's monotone chain over (x, y) pairs: the hull, traversed
    consistently, with no repeated last point."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return ((a[0] - o[0]) * (b[1] - o[1])
                - (a[1] - o[1]) * (b[0] - o[0]))

    lower: list = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _within_hull(hull, x: float, y: float, margin: float) -> bool:
    """(x, y) inside a convex hull, or within *margin* px of it: the
    signed distance to every edge line stays above −margin."""
    if len(hull) < 3:
        return False
    for i, a in enumerate(hull):
        b = hull[(i + 1) % len(hull)]
        ex, ey = b[0] - a[0], b[1] - a[1]
        length = (ex * ex + ey * ey) ** 0.5
        if length == 0.0:
            continue
        if (ex * (y - a[1]) - ey * (x - a[0])) / length < -margin:
            return False
    return True


def rotation_grips(obb, eye: QVector3D) -> list:
    """Rotation grips on a group's box (issue #115): four on
    each face turned toward *eye*, as ``(position, face_centre, normal)``.
    Taking one rotates the object in that face's plane, about the axis
    through the box centre along the normal. ``obb`` is the viewport's
    ``(frame, lo, hi)``."""
    frame, lo, hi = obb
    axes = [QVector3D(a) for a in frame]
    ext = [hi[i] - lo[i] for i in range(3)]
    mid = [(lo[i] + hi[i]) * 0.5 for i in range(3)]
    centre = axes[0] * mid[0] + axes[1] * mid[1] + axes[2] * mid[2]
    out = []
    for i in range(3):
        j, k = [a for a in range(3) if a != i]
        if ext[j] <= _FLAT and ext[k] <= _FLAT:
            continue                         # a face with no area
        for side in (1.0, -1.0):
            normal = axes[i] * side
            face_c = centre + normal * (ext[i] * 0.5)
            if QVector3D.dotProduct(normal, eye - face_c) <= 0.0:
                continue                     # turned away from the eye
            for a in (j, k):
                if ext[a] <= _FLAT:
                    continue
                for sgn in (1.0, -1.0):
                    pos = face_c + axes[a] * (sgn * GRIP_SPREAD * ext[a])
                    out.append((pos, face_c, normal))
    return out


class _PlannedWhenRun(Command):
    """Drawn edges planned when the command RUNS, not when it is built:
    by then the copied faces before it in the same compound are in the
    model, so the Line tool's planner splits the faces the edges land on
    without laying another face over the copied ones (#379). Redo
    replays the same plan. Supplied faces are kept verbatim: empty cycles,
    including holes and open internal rims, must stay empty (#1087)."""

    def __init__(self, segments) -> None:
        self._segments = list(segments)
        self._cmd = None

    def do(self, scene) -> None:
        if self._cmd is None:
            from core.edits import build_add_edges
            self._cmd = build_add_edges(scene, self._segments,
                                        preserve_faces=True, plane_rebuild=True)
        self._cmd.do(scene)

    def undo(self, scene) -> None:
        if self._cmd is not None:
            self._cmd.undo(scene)


def _copied_edges(mesh, segments):
    """Resolve copied strokes after welding and splitting, using incidence.

    A copied edge may now be several edges, or reuse an existing one. Walk
    only its collinear chain rather than scanning the whole model per edge.
    """
    picked = set()
    for a, b in segments:
        start, end = mesh.vertex_at(a), mesh.vertex_at(b)
        if start is None or end is None or start is end:
            continue
        ab = b - a
        length2 = ab.lengthSquared()
        if length2 < 1e-18:
            continue
        todo, seen = [start], {start}
        while todo:
            vertex = todo.pop()
            for edge in vertex.edges:
                other = edge.v1 if edge.v0 is vertex else edge.v0
                if other is not start and other is not end:
                    p = other.position
                    t = QVector3D.dotProduct(p - a, ab) / length2
                    if not 0 <= t <= 1 or (p - (a + ab * t)).length() > 1e-4:
                        continue
                picked.add(edge)
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
    return picked


class _MoveCopiesCommand(CompoundCommand):
    """Select the entire copy/array; undo restores the source selection."""

    def __init__(self, commands, groups, guides, faces, segments) -> None:
        super().__init__(commands)
        self._groups = groups
        self._guides = guides
        self._faces = faces
        self._segments = segments
        self._before_selection = None
        self._context = None

    def do(self, scene) -> None:
        before = set(scene.selection)
        scene.selection = set(before)
        try:
            super().do(scene)
        except CommandRejected:
            # A late refusal may already have inserted (and undone) groups,
            # whose commands each replace the selection.
            scene.selection = before
            scene.bump_view()
            raise
        if self._before_selection is None:
            self._before_selection = before
            self._context = scene.edit_group
        if scene.edit_group is not self._context:
            # History can replay this mesh after its group was closed.
            # Its contents must not become a selection in the outer model.
            scene.selection = before
            scene.bump_view()
            return
        picked = set(self._groups) | set(self._guides)
        if self._faces:
            live = set(scene.mesh.faces)
            picked.update(cmd.face for cmd in self._faces if cmd.face in live)
        picked.update(_copied_edges(scene.mesh, self._segments))
        scene.selection = picked
        scene.bump_view()

    def undo(self, scene) -> None:
        picked = (self._before_selection if scene.edit_group is self._context
                  else set(scene.selection))
        super().undo(scene)
        scene.selection = set(picked or ())
        scene.bump_view()



def begin_verts_preview_for(begin, verts, groups):
    """``begin`` (a viewport's ``begin_verts_preview``) for ``verts``, and
    for the objects ``groups`` grabbed with them when there are any — a
    mixed drag previews both or neither (None: the live drag stays).
    Move, Rotate and Scale share it."""
    if groups:
        return begin(verts, list(groups))
    return begin(verts)


def faces_on_verts(tool) -> set:
    """``id`` of every face with a corner on one of ``tool._verts`` —
    what a vertex drag bends or carries. Kept per grabbed list: the snap
    asks several times a frame."""
    verts = tool._verts
    memo = getattr(tool, "_faces_on_memo", None)
    if memo is not None and memo[0] is verts:
        return memo[1]
    out = {id(f) for v in verts for e in getattr(v, "edges", ())
           for f in e.faces}
    tool._faces_on_memo = (verts, out)
    return out


class _MovedFaces:
    """The faces a vertex drag stretches (``shown``, mesh faces), each
    corner in ``moving`` (vertex ids) moved by ``d`` — or, given ``m`` (a
    Rotate's ``QMatrix4x4``), placed at ``m.map`` of where it is: what
    :meth:`MoveTool.preview_faces` (and Rotate's) draws. A sequence of
    ``core.geometry.Face`` built on first walk — as the tools always built
    them — while ``moved_parts`` hands the viewport what its engine bakes
    them from without (``Viewport._bake_preview_moved_native``)."""

    __slots__ = ("shown", "moving", "paint", "d", "m", "_faces")

    def __init__(self, shown, moving, paint, d, m=None) -> None:
        self.shown = shown
        self.moving = moving
        self.paint = paint
        self.d = d
        self.m = m
        self._faces = None

    @property
    def moved_parts(self):
        return self.shown, self.moving, self.paint, self.d, self.m

    def faces(self) -> list:
        out = self._faces
        if out is None:
            from core.geometry import Face as GeomFace
            from core.materials import effective_attrs
            d, m, moving, paint = self.d, self.m, self.moving, self.paint
            if m is not None:
                def at(v):
                    return m.map(v.position) if id(v) in moving else v.position
            else:
                def at(v):
                    return v.position + d if id(v) in moving else v.position
            out = self._faces = [GeomFace(
                [at(v) for v in f.loop],
                [[at(v) for v in h] for h in f.hole_loops],
                attrs=effective_attrs(f.attrs, paint) or None)
                for f in self.shown]
        return out

    def __len__(self) -> int:
        return len(self.shown)

    def __iter__(self):
        return iter(self.faces())

    def __getitem__(self, i):
        return self.faces()[i]


class MoveTool(Tool):
    name = "Move"
    shortcut = "M"
    option_copies = True
    description = (
        "Move the selection, or what you click, to a new place; Ctrl "
        "leaves a copy behind.")
    vcb_label = "Distance"

    # Drag on a camera-facing vertical plane (not the ground) so pulling the
    # mouse up raises geometry — what lets you lift a roof ridge straight up.
    prefers_vertical_drag = True
    # Magnetically lock to the nearest world axis within this angle, projecting
    # onto the axis line. Keeps a move rigid and axis-aligned (a 3 m ridge stays
    # 3 m and level) without holding Shift; arrow-key locks still override it.
    magnetic_axis_deg = 15.0
    #: …and the two axes that plane can NEVER hold. The drag plane above is
    #: vertical and faces the camera, so it contains Z and one horizontal
    #: direction — the camera's own, which is X or Y only when the view is
    #: square to the model. From any oblique view the world detector saw
    #: X and Y at the camera's yaw and never fired: «MOVE/COPY cannot
    #: detect X, Y soft magnetic snaps, but it aligns well with the Z axis»
    #: (@pacaeiro, issue #42). The screen detector the Line tool got for
    #: issue #31 finds them by where the cursor points and projects onto
    #: the world axis, so the move goes along X or Y exactly.
    screen_axis_px = 9.0
    accepts_array = True  # VCB "3x" / "/3" after a copy (arrays)

    def __init__(self) -> None:
        # ``start_point`` drives the viewport's snap / axis-lock machinery, same
        # as the drawing tools. ``grab`` is the handle the delta is measured
        # from (identical to start_point, kept separate for clarity).
        self.start_point: QVector3D | None = None
        self.grab: QVector3D | None = None
        self.hover_point: QVector3D | None = None
        self.chain_first_point: QVector3D | None = None  # silence close-snap
        self._positions: list[QVector3D] = []  # unique positions to translate
        self._verts: list = []                 # resolved vertex objects (identity)
        self._homes: list | None = None        # …and where the drag found them
        self._groups: list[Group] = []         # whole groups being moved
        self._splanes: list = []               # section planes being moved
        self._images: list = []                # reference images being moved
        self._clouds: list = []                # point clouds being moved
        self._cloud_orig: list = []            # …and their xform at the grab
        # The wall grabbed windows and doors slide on (#1272), or None.
        self._glide = None
        self._labels: list[TextLabel] = []     # leader texts whose label moves
        self._moved_guides: list[Guide] = []         # construction guides being moved
        self._dims: dict = {}                  # dimension → "line" | "rigid"
        self._preview_delta = QVector3D(0.0, 0.0, 0.0)  # currently applied live
        self._copy = False                     # Ctrl: move a COPY
        self._ctrl_toggled = False             # …by the Ctrl still held down
        self._sel_faces: list = []             # loose geometry copy mode duplicates
        self._sel_edges: list = []
        self._base_segments: list = []         # wireframe for the copy preview
        self._groups_ghost_due = False
        self._last: dict | None = None         # the copy just made, for "3x" / "/3"
        # Rotation grips (issue #115): the group they sit on, the grips,
        # the one under the cursor, and — once one is taken — the Rotate
        # tool that runs the turn (its protractor, snaps, VCB and commit).
        self._grip_group = None
        self._grips: list = []
        self._hot_grip: int | None = None
        self._grip_rot = None
        self._grip_rot_done = None             # its hot retype after the commit

    # ---- Lifecycle ----------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._grip_rot = self._grip_rot_done = None
        self._clear_grips()
        self._reset()
        self._copy = False
        self._last = None

    def on_deactivate(self, viewport) -> None:
        if self._grip_rot is not None:
            self._grip_rot.on_cancel(viewport)
        # A helper left here kept the next Move a Rotate (#480).
        self._grip_rot = self._grip_rot_done = None
        self._clear_grips()
        self._end_freeze(viewport)
        self._revert_preview(viewport)
        self._reset()
        self._copy = False
        self._last = None

    @property
    def cursor_plus(self) -> bool:
        """The little + beside the cursor while Ctrl has it making a COPY,
        as the Tape shows its guide mode: the status-bar flash alone was
        easy to miss."""
        return self._copy

    # ---- Keyboard -----------------------------------------------------------
    def on_key(self, viewport, key: int, modifiers) -> bool:
        if self._grip_rot is not None:
            return self._grip_rot.on_key(viewport, key, modifiers)
        # Ctrl toggles copy mode (move a copy, the original stays).
        if key == Qt.Key_Control:
            self._toggle_copy(viewport)
            self._ctrl_toggled = True
            return True
        return False

    def _toggle_copy(self, viewport, say: bool = True) -> None:
        self._copy = not self._copy
        if self._copy:
            # The original stops following the cursor; the copy's
            # wireframe takes over in rubber_band_lines.
            self._revert_preview(viewport)
            park = getattr(viewport, "set_groups_preview_offset", None)
            if getattr(self, "_vp_preview", False) and park is not None:
                park(QVector3D(0.0, 0.0, 0.0))
            if say:
                viewport.flash_status(tr("Move a copy: on"))
        else:
            if self.grab is not None and self.hover_point is not None:
                self._apply_preview(viewport, self.hover_point - self.grab)
            if say:
                viewport.flash_status(tr("Move a copy: off"))
        apply = getattr(viewport, "_apply_tool_cursor", None)
        if apply is not None:
            apply()                      # the + appears or disappears now
        viewport.update()

    def on_key_release(self, viewport, key: int) -> bool:
        if self._grip_rot is not None:
            return self._grip_rot.on_key_release(viewport, key)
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
        self._grip_rot_done = None           # a click ends the angle retype
        if self._grip_rot is not None:
            rot = self._grip_rot
            rot.on_click(ctx)                # the second click commits
            if rot.start_point is None:
                self._grip_rot, self._grip_rot_done = None, rot
                self._clear_grips()
            return
        if self.start_point is None and self._hot_grip is not None:
            self._start_grip_rotation(ctx)
            return
        if self.start_point is None:
            groups, positions = self._gather(ctx)
            labels = gather_labels(ctx)
            guides = gather_guides(ctx)
            from core.section import SectionPlane
            splanes = [p for p in viewport.scene.selection
                       if isinstance(p, SectionPlane)]
            if not splanes and not viewport.scene.selection:
                # Move grabs a section plane directly by hovering
                # its frame — no pre-selection needed. The cut follows live.
                pick = getattr(viewport, "pick_section_plane", None)
                sp = (pick(ctx.screen.x(), ctx.screen.y())
                      if pick is not None else None)
                if sp is not None:
                    splanes = [sp]
                    groups, positions, guides = [], [], []
            if labels and not viewport.scene.selection:
                # A click on the glyphs grabs just the text, never the
                # geometry that happens to sit behind it.
                groups, positions, guides = [], [], []
            hovered_guide = bool(guides) and not viewport.scene.selection
            if hovered_guide:
                # A click on a guide grabs the guide, not the face behind.
                groups, positions = [], []
            images = [] if hovered_guide else gather_images(ctx)
            clouds = gather_clouds(ctx)
            mesh = viewport.scene.mesh
            verts = [v for v in (mesh.vertex_at(p) for p in positions)
                     if v is not None]
            dims = gather_dimensions(ctx, groups, verts)
            if dims and not viewport.scene.selection:
                # A click on a dimension's lines grabs the dimension, not
                # the geometry behind it.
                groups, positions, verts, guides = [], [], [], []
            if not (groups or positions or labels or splanes or images
                    or dims or guides or clouds):
                return  # nothing under the cursor / selected to move
            self._last = None            # a new move ends the array window
            self.start_point = ctx.world
            self.grab = ctx.world
            self._groups = groups
            self._positions = positions
            self._labels = labels
            self._moved_guides = guides
            self._dims = dims
            self._splanes = splanes
            self._images = images
            self._clouds = clouds
            self._cloud_orig = [(c, c.xform.copy()) for c in clouds]
            # The grabbed positions resolved to vertex OBJECTS once: the live
            # preview then moves these identities directly, so dragging through
            # (or onto) a coincident vertex never drags the innocent one along.
            self._verts = verts
            self._vp_preview = False
            self._glide = self._glide_plane(viewport)
            if self._glide is not None:
                from core.i18n import tr
                viewport.flash_status(tr(
                    "Sliding on the wall: hold Alt to move it freely"), 4000)
            if (self._groups and not self._verts and not self._positions):
                # Groups-only drag: viewport-side preview — the caches
                # freeze and the movers render from one-time scratch VBOs
                # at a translated MVP (the per-frame rebuild storm was the
                # 'mover un grupo demora' lag).
                begin = getattr(viewport, "begin_groups_preview", None)
                if begin is not None:
                    begin(self._groups)
                    self._vp_preview = True
            elif self._verts:
                # Vertices of a big open group, or of the big loose model —
                # with objects grabbed too, or not (a mixed drag: the
                # objects ride the same offset, ~0.3 s a frame re-walking
                # the loose model before, 21-11). Either all of it previews
                # or none of it does: the live drag stays for the whole.
                # The same viewport-side preview — the rest of the mesh
                # baked once, what rides the drag drawn at the offset, the
                # faces it stretches drawn moved here (preview_faces). A
                # frame re-baked the whole open group before (~0.4 s, night
                # of 18-11), or re-walked the whole loose model (~0.33 s
                # for 6 400 faces, 21-11).
                begin = getattr(viewport, "begin_verts_preview", None)
                got = (begin_verts_preview_for(begin, self._verts, self._groups)
                       if begin is not None else None)
                if got is not None:
                    self._bent_faces, _e, self._bent_paint = got
                    self._vp_preview = True
            self._gather_copy_entities(ctx)
            return
        self._commit(viewport, self._glided(ctx) - self.grab)

    # ---- Sliding on the wall (#1272) ------------------------------------------
    def _glide_plane(self, viewport):
        """``(point, normal)`` of the wall the grabbed windows and doors cut
        — they slide on it instead of flying off with the cursor — or None.
        Only when everything grabbed is a «Cut opening» container that sits
        on a wall now, all of them on parallel walls."""
        if (not self._groups or self._positions or self._labels
                or self._moved_guides or self._dims or self._splanes
                or self._images or self._clouds):
            return None
        from core import openings
        normal = None
        for g in self._groups:
            rec = openings.made(g)
            if not openings.wants_opening(g) or not rec or not rec.get("a"):
                return None
            fp = openings.footprint(g)
            if fp is None:
                return None
            n = openings._normal(fp)
            if normal is None:
                normal = n
            elif abs(QVector3D.dotProduct(n, normal)) < 0.999:
                return None
        return QVector3D(self.grab), normal

    def _glided(self, ctx: ToolContext) -> QVector3D:
        """The cursor's point, read on the wall the windows slide on: the
        line of sight through the snapped point meets the wall's plane. Alt
        held, or nothing sliding: the point as it is."""
        glide = getattr(self, "_glide", None)
        if glide is None or (ctx.modifiers & Qt.AltModifier):
            return ctx.world
        origin, n = glide
        p = QVector3D(ctx.world)
        cam = getattr(ctx.viewport, "camera", None)
        direction = None
        if cam is not None:
            try:
                if getattr(cam, "perspective", True):
                    direction = p - cam.eye()
                else:
                    direction = cam.target - cam.eye()
            except Exception:
                direction = None
        off = QVector3D.dotProduct(origin - p, n)
        if direction is not None and direction.length() > 1e-9:
            d = direction.normalized()
            along = QVector3D.dotProduct(d, n)
            if abs(along) > 0.05:
                return p + d * (off / along)
        return p + n * off          # looking along the wall: straight onto it

    def on_hover(self, ctx: ToolContext) -> None:
        if self._grip_rot is not None:
            self._grip_rot.on_hover(ctx)
            return
        if self.start_point is None:
            self._track_grips(ctx)
        world = self._glided(ctx) if self.grab is not None else ctx.world
        self.hover_point = world
        if self.grab is not None and not self._copy:
            self._apply_preview(ctx.viewport, world - self.grab)
        ctx.viewport.update()

    def value_is_unitless(self) -> bool:
        """A rotation grip held (or just used) takes an ANGLE (#176);
        otherwise the value is a distance."""
        rot = self._grip_rot or self._grip_rot_done
        return rot is not None and self.start_point is None

    def on_value(self, viewport, value) -> bool:
        rot = self._grip_rot or self._grip_rot_done
        if rot is not None and self.start_point is None:
            # A typed angle: exact turn while a grip is held, or the hot
            # retype of the one just made.
            done = rot.on_value(viewport, value)
            if self._grip_rot is not None and rot.start_point is None:
                self._grip_rot, self._grip_rot_done = None, rot
                self._clear_grips()
            return done
        if self.start_point is None or self.grab is None:
            return False
        if isinstance(value, tuple):
            if len(value) != 3:
                return False  # 2-tuple is a rectangle's W×H, not a move delta
            delta = QVector3D(value[0], value[1], value[2])
        else:
            direction = (self.hover_point - self.grab
                         if self.hover_point is not None else QVector3D())
            lock = getattr(viewport, "axis_lock", None)
            if lock is not None and self._drag_px(viewport) < LOCK_DRAG_PX:
                # A hand never holds the mouse dead still: a drag of a
                # pixel or two picked the way at random (minipc 27-11:
                # «2» went to +X four times and to −X three). Below
                # LOCK_DRAG_PX it counts as no drag at all.
                direction = QVector3D()
            if direction.length() < 1e-9:
                # The cursor has not left the grab point, but an arrow key
                # locked an axis: that axis is the direction, positive way
                # (minipc 27-11: «with the axis locked and 0 m dragged,
                # Move ignores the typed distance»). A negative value goes
                # the other way, as on any axis.
                lock = getattr(viewport, "axis_lock", None)
                if lock is None:
                    return False
                from core.axes import AXES
                direction = QVector3D(AXES[lock])
            delta = direction.normalized() * value
        self._commit(viewport, delta)
        return True

    def _drag_px(self, viewport) -> float:
        """How far (px) the cursor has gone on screen from the grab point;
        infinite when it cannot be told (no projection), so a real drag is
        never mistaken for none."""
        if self.hover_point is None or self.grab is None:
            return 0.0
        w2p = getattr(viewport, "_world_to_pixel", None)
        if w2p is None:
            return float("inf")
        a, b = w2p(self.grab), w2p(self.hover_point)
        if a is None or b is None:
            return float("inf")
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

    def array_pending(self, viewport) -> bool:
        """Whether a copy was just made, so «3x» / «/3» would lay an array:
        the viewport then lets a bare «x» open the value box (#542) instead
        of switching to Text. The same test ``on_array_value`` applies."""
        last = self._last
        if last is None or self.start_point is not None:
            return False
        stack = getattr(viewport.history, "undo_stack", None)
        return bool(stack) and stack[-1] is last["cmd"]

    def close_array_window(self) -> None:
        """Esc right after a copy: «3x» / «/3» stop applying and a bare X
        is the Text shortcut again (#542)."""
        self._last = None

    def on_array_value(self, viewport, count: int, mode: str,
                       step: float | None = None) -> bool:
        """Arrays, typed right after a Move-copy: ``3x`` lays
        three copies at multiples of the distance (external), ``/3`` three
        copies dividing it (internal). Retyping re-lays the array; the
        window closes at the next click or tool change.

        ``5x10m`` (#111) carries the spacing too: typed right after a copy
        it re-lays the copies ten metres apart along the copy's direction;
        typed DURING a Ctrl-drag it makes the copy there and then — the
        cursor gave the direction, the entry the count and the spacing."""
        if step is not None and self.start_point is not None:
            if not self._copy or self.hover_point is None or self.grab is None:
                return False
            direction = self.hover_point - self.grab
            if direction.length() < 1e-9:
                return False
            self._commit(viewport, direction.normalized() * step)
            if self._last is None:
                return False
            return self.on_array_value(viewport, count, mode)
        if step is not None and self._last is not None:
            d = self._last["delta"]
            if d.length() < 1e-9:
                return False
            self._last["delta"] = d.normalized() * step
        last = self._last
        if last is None or self.start_point is not None or count < 1:
            return False
        stack = getattr(viewport.history, "undo_stack", None)
        if not stack or stack[-1] is not last["cmd"]:
            self._last = None
            return False
        delta = last["delta"]
        if mode == "/":
            deltas = [delta * (k / float(count)) for k in range(1, count + 1)]
        else:
            deltas = [delta * float(k) for k in range(1, count + 1)]
        viewport.history.undo()
        cmd = None
        if last.get("live"):
            # Groups only: the array stays live — one container that
            # remembers the count and the step, editable in Entity Info.
            from core.array import make_array, move_recipe
            cmd = make_array(viewport, last["live"],
                             move_recipe(delta, count, mode))
        if cmd is None:
            cmd = last["build"](deltas)
        if cmd is None:
            self._last = None
            return False
        viewport.history.execute(cmd)
        last["cmd"] = cmd
        viewport.flash_status(tr("{n} copies").format(n=count))
        viewport.update()
        return True

    def on_cancel(self, viewport) -> None:
        if self._grip_rot is not None:
            self._grip_rot.on_cancel(viewport)
            self._grip_rot = None
            self._clear_grips()
            viewport.update()
            return
        self._end_freeze(viewport)
        self._revert_preview(viewport)
        self._reset()
        self._last = None
        viewport.update()

    # ---- Visual preview -----------------------------------------------------
    def rubber_band_lines(self):
        if self._grip_rot is not None:
            return self._grip_rot.rubber_band_lines()
        # The geometry deforms live, so the only extra cue is the move vector
        # from the grab point to the cursor (also carries the axis-lock colour).
        if self.grab is None or self.hover_point is None:
            return []
        segments = [(self.grab, self.hover_point)]
        if self._copy:
            self._fill_groups_ghost()
        if self._copy and self._base_segments:
            # Copy mode: the original stays put — preview the translated
            # COPY as a wireframe at the cursor offset.
            d = self.hover_point - self.grab
            segments.extend((a + d, b + d) for a, b in self._base_segments)
        return segments

    def preview_faces(self):
        """Mid vertex drag (see begin_verts_preview): the faces it
        stretches, drawn where they are going — with their own look. A
        :class:`_MovedFaces`, made once per offset: the viewport's engine
        bakes it from arrays packed at the grab, and only Python's bake
        walks the faces it builds."""
        bent = getattr(self, "_bent_faces", None)
        if not bent or not getattr(self, "_vp_preview", False):
            return []
        # Copy mode: the original stays — the bent faces where they are
        # (the offset is parked at zero), or they left a hole in the model.
        d = self._preview_delta
        key = (id(bent), d.x(), d.y(), d.z())
        memo = getattr(self, "_moved_memo", None)
        if memo is not None and memo[0] == key and memo[1] is bent:
            return memo[2]
        parts = getattr(self, "_moved_parts", None)
        if parts is None or parts[0] is not bent:
            shown = [f for f in bent if not f.attrs.get("hidden")]
            parts = self._moved_parts = (
                bent, shown, frozenset(id(v) for v in self._verts))
        out = _MovedFaces(parts[1], parts[2],
                          getattr(self, "_bent_paint", None), QVector3D(d))
        self._moved_memo = (key, bent, out)
        return out

    def value_label(self):
        if self._grip_rot is not None:
            return self._grip_rot.value_label()
        if self.grab is None or self.hover_point is None:
            return None
        delta = self.hover_point - self.grab
        mid = (self.grab + self.hover_point) * 0.5
        return (fmt_len(delta.length()), mid)

    # ---- Snap exclusion -----------------------------------------------------
    def snap_excluded(self):
        """What is in motion, for the snap engine to leave out of its
        candidates: ``(edge ids, group ids)`` or ``None``. The entities
        being moved are excluded from inference — otherwise the tool snaps
        to the very geometry it is dragging (issue #19, @pacaeiro). In copy
        mode nothing moves (the ghost is a wireframe), so nothing is left
        out."""
        if self._grip_rot is not None:
            return self._grip_rot.snap_excluded()
        if self.grab is None or self._copy:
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
        """The loose faces the drag bends — any face with a corner on a
        grabbed vertex. The viewport keeps the cursor from landing on
        them (it chased its own face and shook)."""
        if self.grab is None or self._copy:
            return set()
        return {id(f) for v in self._verts
                for e in getattr(v, "edges", ()) for f in e.faces}

    def moving_guide_ids(self) -> set:
        """The guides the drag carries (#627). They pass through the
        cursor all the way, so the viewport keeps them out of the snap
        candidates — the cursor would otherwise lock onto its own guide."""
        if self.grab is None or self._copy:
            return set()
        return {id(g) for g in self._moved_guides}

    def moving_cloud_ids(self) -> set:
        """The point clouds the drag carries (#1920): the viewport keeps
        their points out of the snap, or the grab point — a scanned point,
        as often as not — would stay under the cursor all the way and the
        move would land on itself."""
        if self.grab is None or self._copy:
            return set()
        return {id(c) for c in self._clouds}

    # ---- Rotation grips (issue #115) ----------------------------------------
    @property
    def _drag(self):
        """Busy while a grip is held — the viewport's Esc asks this."""
        return self._grip_rot

    @property
    def wireframe_color(self):  # type: ignore[override]
        # While a grip turns the object, the protractor's axis colour.
        return (self._grip_rot.wireframe_color
                if self._grip_rot is not None else None)

    def drag_plane(self, viewport):
        """While a grip turns the object the cursor is read on the plane of
        the turn — the face the grip sits on."""
        if self._grip_rot is not None:
            return (QVector3D(self._grip_rot.start_point),
                    QVector3D(self._grip_rot._axis()))
        return None

    def _clear_grips(self) -> None:
        self._grip_group = None
        self._grips = []
        self._hot_grip = None

    def _grip_candidate(self, viewport, x: float, y: float):
        """The group that should show grips: the one under the cursor, when
        nothing else is selected (Move would act on the selection)."""
        pick = getattr(viewport, "pick_group", None)
        g = pick(x, y) if pick is not None else None
        if g is None or getattr(g, "billboard", False):
            return None
        sel = viewport.scene.selection
        if sel and set(sel) != {g}:
            return None
        return g

    def _grips_stay(self, viewport, obb_of, w2p, x: float, y: float) -> bool:
        """Whether the grips on show may stay although the cursor is off
        the group's geometry and off every grip: the selection must still
        be this group (or nothing), and the cursor still inside the
        group's box as projected on screen, GRIP_PX of margin around it.
        On a thin, long object — a pipe, an elbow — the grips sit on the
        box, far from the mesh, and the way from the mesh out to one of
        them crosses a stretch where the pick finds nothing and no grip
        is near yet: the grips vanished mid-journey and none could be
        taken (issue #871). This only ever KEEPS grips that are already
        on show; acquiring a group still takes the pick, as before."""
        group = self._grip_group
        if group is None or not self._grips:
            return False
        sel = viewport.scene.selection
        if sel and set(sel) != {group}:
            return False
        frame, lo, hi = obb_of(group)
        axes = [QVector3D(a) for a in frame]
        pts = []
        for i in (0, 1):
            for j in (0, 1):
                for k in (0, 1):
                    corner = (axes[0] * (hi[0] if i else lo[0])
                              + axes[1] * (hi[1] if j else lo[1])
                              + axes[2] * (hi[2] if k else lo[2]))
                    p = w2p(corner)
                    if p is None:
                        return False
                    pts.append((p[0], p[1]))
        return _within_hull(_convex_hull(pts), x, y, GRIP_PX)

    def _track_grips(self, ctx: ToolContext) -> None:
        viewport = ctx.viewport
        obb_of = getattr(viewport, "_group_obb", None)
        w2p = getattr(viewport, "_world_to_pixel", None)
        cam = getattr(viewport, "camera", None)
        if obb_of is None or w2p is None or cam is None:
            return
        x, y = ctx.screen.x(), ctx.screen.y()
        g = self._grip_candidate(viewport, x, y)
        # A grip can sit off the geometry (the box of an L is bigger than
        # the L): while the cursor is on one, the grips stay.
        hot = self._grip_under(w2p, x, y)
        if g is None and hot is not None:
            self._hot_grip = hot
            return
        if g is None and self._grips_stay(viewport, obb_of, w2p, x, y):
            # Off the mesh but still inside the shown group's box: the
            # grips stay (issue #871). The camera may have moved: re-face
            # them, exactly as when the group is picked again.
            self._grips = rotation_grips(obb_of(self._grip_group),
                                         cam.eye())
            self._hot_grip = self._grip_under(w2p, x, y)
            return
        if g is not self._grip_group:
            self._grip_group = g
            self._grips = (rotation_grips(obb_of(g), cam.eye())
                           if g is not None else [])
        elif g is not None:
            # The camera may have moved: re-face the grips.
            self._grips = rotation_grips(obb_of(g), cam.eye())
        self._hot_grip = self._grip_under(w2p, x, y)

    def _grip_under(self, w2p, x: float, y: float):
        best, best_d = None, GRIP_PX
        for i, (pos, centre, _n) in enumerate(self._grips):
            p = w2p(pos)
            if p is None:
                continue
            # On a box small on screen the grips sit a few pixels from
            # their face's centre, and at a fixed GRIP_PX they covered the
            # whole face: a click meant to Move took a grip and turned the
            # box (minipc 27-11). A grip reaches at most a third of its
            # distance to the face centre, which leaves the middle of the
            # face to Move; one closer than GRIP_MIN_PX to the centre (a
            # face under ~40 px) is not offered at all.
            c = w2p(centre)
            reach = GRIP_PX
            if c is not None:
                to_centre = ((p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2) ** 0.5
                if to_centre < GRIP_MIN_PX:
                    continue
                reach = min(GRIP_PX, GRIP_REACH * to_centre)
            d = ((p[0] - x) ** 2 + (p[1] - y) ** 2) ** 0.5
            if d <= reach and d <= best_d:
                best, best_d = i, d
        return best

    def _start_grip_rotation(self, ctx: ToolContext) -> None:
        """Hand the turn to a Rotate tool set up the classic way: the
        protractor on the grip's face, its centre where the axis through
        the box centre pierces that face, the grip as the zero arm."""
        from tools.rotate import RotateTool
        viewport = ctx.viewport
        pos, face_c, normal = self._grips[self._hot_grip]
        group = self._grip_group
        rot = RotateTool()
        rot.on_activate(viewport)
        rot._groups = [group]
        rot._vp_preview = False
        begin = getattr(viewport, "begin_groups_preview", None)
        if begin is not None:
            begin([group])
            rot._vp_preview = True
        rot._gather_copy_entities(ctx)
        rot._custom_axis = QVector3D(normal).normalized()
        rot.start_point = QVector3D(face_c)
        rot.ref_point = QVector3D(pos)
        rot.hover_point = QVector3D(pos)
        self._grip_rot = rot
        viewport.flash_status(tr(
            "Rotate: move to turn, click or type the angle. Ctrl = copy"))
        viewport.update()

    def draw_overlay(self, viewport, painter) -> None:
        """The red rotation grips — the «+» marks on the box."""
        if self._grip_rot is not None or not self._grips:
            return
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QColor, QPen
        red = QColor(220, 40, 40)
        for i, (pos, centre, _n) in enumerate(self._grips):
            p = viewport._world_to_pixel(pos)
            if p is None:
                continue
            c = viewport._world_to_pixel(centre)
            if c is not None and ((p[0] - c[0]) ** 2
                                  + (p[1] - c[1]) ** 2) ** 0.5 < GRIP_MIN_PX:
                continue                     # not offered (_grip_under)
            hot = i == self._hot_grip
            r = 6.0 if hot else 4.0
            painter.setPen(QPen(red, 3.0 if hot else 2.0))
            painter.drawLine(QPointF(p[0] - r, p[1]), QPointF(p[0] + r, p[1]))
            painter.drawLine(QPointF(p[0], p[1] - r), QPointF(p[0], p[1] + r))

    # ---- Internals ----------------------------------------------------------
    def _gather(self, ctx: ToolContext):
        vertex = self._hovered_vertex(ctx)
        if vertex is not None:
            return [], [QVector3D(vertex.position)]
        return gather_targets(ctx)

    @staticmethod
    def _hovered_vertex(ctx: ToolContext):
        """With nothing selected, a grab ON a corner (the Endpoint snap of
        loose geometry) takes that one vertex — not the edge or face it
        belongs to, which is what the pick under the cursor would give."""
        viewport = ctx.viewport
        snap = getattr(ctx, "snap", None)
        if (viewport.scene.selection or snap is None
                or snap.kind != "endpoint" or snap.context):
            return None
        return viewport.scene.mesh.vertex_at(snap.point)

    def _fill_groups_ghost(self) -> None:
        """The grabbed groups' wireframe, first thing in the copy preview."""
        if self._groups_ghost_due:
            self._groups_ghost_due = False
            self._base_segments[:0] = groups_ghost_segments(self._groups)

    def _gather_copy_entities(self, ctx: ToolContext) -> None:
        """The faces/edges copy mode duplicates, and the wireframe segments
        the copy preview carries (group wireframe, or the loose selection).
        Mirrors RotateTool._gather_copy_entities."""
        viewport = ctx.viewport
        self._sel_faces, self._sel_edges, self._base_segments = [], [], []
        self._groups_ghost_due = True     # asked of only when copying (#1092)
        cam = getattr(viewport, "camera", None)
        reach = max(float(getattr(cam, "distance", 10.0)), 1e-3)
        self._base_segments.extend(guide_ghost_segments(self._moved_guides, reach))
        sel = list(viewport.scene.selection)
        if not sel and not self._groups and not self._moved_guides:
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

    def _make_copy_builder(self, scene=None):
        """A closure that builds the copy command for a list of offsets —
        one copy per offset. Kept by the array window so ``3x`` / ``/3`` can
        re-lay the copies after the tool has reset.

        Stamp the supplied topology verbatim. Only edges touching geometry
        outside their copy need the intersection planner (#177, #379).
        Replanning the copy against itself split imported faces and invented
        floors across empty rims, depending on selection order (#1087)."""
        groups = list(self._groups)
        faces = list(self._sel_faces)
        edges = list(self._sel_edges)
        guides = list(self._moved_guides)

        def build(deltas):
            from core.edits import touching_segments
            from core.section import copy_scoped_sections, sync_owned_planes
            sync_owned_planes(scene)
            from core.geometry import Edge as GeomEdge, Face as GeomFace
            deltas = list(deltas)
            cmds: list = []
            copied_groups, copied_guides, copied_faces, copied_segments = [], [], [], []
            # Other array members are outside this copy too. Build their
            # geometric views before execution, so array order is irrelevant.
            copies = []
            for d in deltas:
                ef = [GeomEdge(e.a + d, e.b + d) for e in edges]
                ff = [GeomFace([v + d for v in f.vertices],
                               [[v + d for v in h] for h in f.holes]) for f in faces]
                copies.append((ef, ff))
            for index, d in enumerate(deltas):
                planned = []
                if scene is not None:
                    outside_edges, outside_faces = list(scene.edges), list(scene.faces)
                    for j, (ef, ff) in enumerate(copies):
                        if j != index:
                            outside_edges.extend(ef)
                            outside_faces.extend(ff)
                    hard = [(e.a + d, e.b + d) for e in edges
                            if e.curve is None and not e.soft]
                    planned = touching_segments(hard, outside_edges, outside_faces)
                planned_keys = {(_key(a), _key(b)) for a, b in planned}
                m = QMatrix4x4()
                m.translate(d)
                for group in groups:
                    clone = copy_group(group, d)
                    copied_groups.append(clone)
                    planes = copy_scoped_sections(getattr(scene, "section_planes", ()),
                                                   group, clone, d)
                    cmds.append(InsertGroupCommand(clone, planes))
                for g in guides:
                    clone = copied_guide(g, m)
                    copied_guides.append(clone)
                    cmds.append(AddGuideCommand(clone))
                for f in faces:
                    cmd = AddFaceCommand(
                        [v + d for v in f.vertices],
                        holes=[[v + d for v in h] for h in f.holes] or None,
                        auto=False,
                        attrs=transformed_attrs(f.attrs, m),
                        interior=f.interior,
                    )
                    copied_faces.append(cmd)
                    cmds.append(cmd)
                id_map: dict[int, int] = {}
                for e in edges:
                    copied_segments.append((e.a + d, e.b + d))
                    curve = getattr(e, "curve", None)
                    soft = getattr(e, "soft", False)
                    if scene is not None and curve is None and not soft:
                        if (_key(e.a + d), _key(e.b + d)) in planned_keys:
                            continue
                    # Soft edges and curves keep their flags on the copy.
                    if curve is not None and curve not in id_map:
                        id_map[curve] = Mesh.next_curve_id()
                    cmds.append(AddEdgeCommand(
                        e.a + d, e.b + d,
                        soft=soft or None,
                        curve=id_map.get(curve),
                        polygon=getattr(e, "polygon", False) or None))
                if planned:
                    cmds.append(_PlannedWhenRun(planned))
            if not cmds:
                return None
            return _MoveCopiesCommand(cmds, copied_groups, copied_guides,
                                      copied_faces, copied_segments)

        return build

    def _shift(self, viewport, step: QVector3D) -> None:
        """Translate what rides the drag by ``step``: the instances, labels,
        guides, dimensions, section planes and images."""
        for group in self._groups:
            if getattr(group, "xform", None) is not None:
                from PySide6.QtGui import QMatrix4x4
                t = QMatrix4x4()
                t.translate(step)
                group.xform = t * group.xform   # instance: O(1)
        for lab in self._labels:
            lab.offset = lab.offset + step
        for g in self._moved_guides:
            MoveGuidesCommand.shift(g, step)
        for dim, mode in self._dims.items():
            MoveDimensionsCommand.shift(dim, mode, step)
        for sp in self._splanes:
            sp.point = sp.point + step
        for im in self._images:
            im.origin = im.origin + step
        # (The point clouds and the vertices are placed from the grab, by
        # _place_clouds and _place_verts.)
        model = (self._groups or self._verts or self._labels
                 or self._moved_guides or self._dims or self._images)
        if self._splanes and not model:
            # Only section planes ride the drag: no face moved, so nothing
            # built from the model is thrown away on each pointer move.
            viewport.scene.bump_sections()
        elif not model and self._clouds:
            # Only point clouds: a view bump repaints every view, and the
            # model's caches stay (the commit is the clouds' own bump).
            viewport.scene.bump_view()
        else:
            viewport.scene.version += 1

    def _place_clouds(self, delta) -> None:
        """The grabbed clouds at ``delta`` from the grab (``None``: back
        exactly where they were)."""
        if not self._cloud_orig:
            return
        from core.history import TransformPointCloudsCommand
        place_clouds(self._cloud_orig, None if delta is None
                     else TransformPointCloudsCommand.translation(delta))

    def _place_verts(self, viewport, delta) -> None:
        """The grabbed vertices, loose and of plain groups, at ``delta``
        from the grab (``None``: back exactly where they were). Moving them
        step by step drifted in single precision, and the commit, which
        finds the vertices by position, left some behind (#1777)."""
        if self._homes is None:
            mesh = viewport.scene.mesh
            self._homes = [(mesh, v, QVector3D(v.position))
                           for v in self._verts]
            self._homes += [(g.mesh, v, QVector3D(v.position))
                            for g in self._groups
                            if getattr(g, "xform", None) is None
                            for v in g.mesh.vertices]
        for mesh, v, home in self._homes:
            mesh.place_vertex(v, home if delta is None else home + delta)

    def _apply_preview(self, viewport, target_delta: QVector3D) -> None:
        """Live-deform the scene so the current offset is ``target_delta`` from
        the grab point, by translating the incremental step."""
        step = target_delta - self._preview_delta
        if step.length() < 1e-12:
            return
        if getattr(self, "_vp_preview", False):
            # Groups-only drag: the viewport draws the frozen scratch copy
            # at the offset — no geometry mutation, no version churn, no
            # rebuilds. Labels/section planes ride along in Python (few).
            for lab in self._labels:
                lab.offset = lab.offset + step
            for g in self._moved_guides:
                MoveGuidesCommand.shift(g, step)
            for dim, mode in self._dims.items():
                MoveDimensionsCommand.shift(dim, mode, step)
            for sp in self._splanes:
                sp.point = sp.point + step
            for im in self._images:
                im.origin = im.origin + step
            self._place_clouds(target_delta)
            self._preview_delta = target_delta
            viewport.set_groups_preview_offset(target_delta)
            return
        self._place_clouds(target_delta)
        self._place_verts(viewport, target_delta)
        self._shift(viewport, step)
        self._preview_delta = target_delta

    def _revert_preview(self, viewport) -> None:
        """Undo the live deformation, returning geometry to its grab-time spot."""
        if getattr(self, "_vp_preview", False):
            # Viewport-side preview: no geometry was mutated — only the
            # labels/section planes moved live. Put those back.
            if self._preview_delta.length() >= 1e-12:
                step = -self._preview_delta
                for lab in self._labels:
                    lab.offset = lab.offset + step
                for g in self._moved_guides:
                    MoveGuidesCommand.shift(g, step)
                for dim, mode in self._dims.items():
                    MoveDimensionsCommand.shift(dim, mode, step)
                for sp in self._splanes:
                    sp.point = sp.point + step
                for im in self._images:
                    im.origin = im.origin + step
            self._place_clouds(None)
            self._preview_delta = QVector3D(0.0, 0.0, 0.0)
            return
        if self._preview_delta.length() < 1e-12:
            return
        self._place_clouds(None)
        self._place_verts(viewport, None)
        self._shift(viewport, -self._preview_delta)
        self._preview_delta = QVector3D(0.0, 0.0, 0.0)

    def _end_freeze(self, viewport) -> None:
        end = getattr(viewport, "end_groups_preview", None)
        if end is not None:
            end()

    def _commit(self, viewport, delta: QVector3D) -> None:
        self._end_freeze(viewport)
        # Revert the live preview, then apply the move as one undoable command so
        # the history holds a single clean entry (and the geometry doesn't shift
        # by double the delta).
        self._revert_preview(viewport)
        if self._copy and delta.length() > 1e-9:
            # Copy mode: the original never moved; stamp the copies.
            build = self._make_copy_builder(viewport.scene)
            cmd = build([delta])
            if cmd is None and self._clouds:
                # A Ctrl-copy of a scan alone: say why nothing happened
                # rather than leave the click unanswered (a copy of five
                # million points is not what a copy is for).
                viewport.flash_status(tr("Point clouds are not copied"))
            if cmd is not None:
                viewport.history.execute(cmd)
                # Right after the copy, "3x" / "/3" make an array.
                self._last = {"cmd": cmd, "build": build,
                              "delta": QVector3D(delta),
                              # Groups and nothing else: «3x» makes a
                              # live array of them (core/array.py).
                              "live": (list(self._groups)
                                       if not (self._sel_faces
                                               or self._sel_edges
                                               or self._moved_guides)
                                       else None)}
            self._reset()
            viewport.update()
            return
        if delta.length() > 1e-9:
            commands = []
            commands.extend(MoveGroupCommand(g, delta) for g in self._groups)
            if self._positions:
                commands.append(MoveVerticesCommand(self._positions, delta,
                                                     carry_textures=True))
            if self._labels:
                commands.append(MoveTextLabelsCommand(self._labels, delta))
            if self._moved_guides:
                commands.append(MoveGuidesCommand(self._moved_guides, delta))
            if self._dims:
                commands.append(MoveDimensionsCommand(self._dims, delta))
            if self._splanes:
                from core.history import MoveSectionPlanesCommand
                commands.append(
                    MoveSectionPlanesCommand(self._splanes, delta))
            if self._images:
                from core.history import MoveImagePlanesCommand
                commands.append(
                    MoveImagePlanesCommand(self._images, delta))
            if self._clouds:
                from core.history import TransformPointCloudsCommand
                commands.append(TransformPointCloudsCommand(
                    self._clouds,
                    TransformPointCloudsCommand.translation(delta)))
            if len(commands) == 1:
                viewport.history.execute(commands[0])
            elif commands:
                viewport.history.execute(CompoundCommand(commands))
            self._tell_join(viewport, commands)
        self._reset()
        viewport.update()

    @staticmethod
    def _tell_join(viewport, commands) -> None:
        """Say what became of a landing on other vertices: joined, or
        refused (and the move undone) because the join would break a
        face."""
        flash = getattr(viewport, "flash_status", None)
        if flash is None:
            return
        refused = getattr(viewport.history, "last_rejected", None)
        if refused:
            flash(refused, 8000)
        elif any(getattr(c, "welded", False) for c in commands):
            flash(tr("Vertices joined"))

    def _reset(self) -> None:
        self.start_point = None
        self.grab = None
        self.hover_point = None
        self._positions = []
        self._verts = []
        self._homes = None
        self._groups = []
        self._labels = []
        self._moved_guides = []
        self._dims = {}
        self._splanes = []
        self._images = []
        self._clouds = []
        self._cloud_orig = []
        self._glide = None
        self._preview_delta = QVector3D(0.0, 0.0, 0.0)
        self._sel_faces = []
        self._sel_edges = []
        self._base_segments = []
        self._groups_ghost_due = False
        self._vp_preview = False
        self._bent_faces = []
        self._moved_parts = None
        self._moved_memo = None
        self._copy = False      # the Ctrl modifier arms ONE operation
