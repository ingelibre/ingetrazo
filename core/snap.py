# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Snap engine: pick the best snap target near the cursor.

Snap kinds (priority high → low):
1. ``"axis"``           — explicit axis lock from arrow keys.
2. ``"reference"``      — parallel/perpendicular lock to a reference edge.
3. ``"axis"`` via Shift — Shift held while an axis inference is active.
4. ``"close"``          — closing the current polygon chain.
5. ``"endpoint"``       — vertex of an existing edge.
6. ``"intersection"``   — where two edges / guide lines actually cross (green X).
   Under a direction lock the crossing of the lock line with an edge is
   ``"intersection_edge"`` and with a face (loose, in a group or component)
   ``"intersection_face"``.
7. ``"midpoint"``       — midpoint of an existing edge.
   ``"face_center"``    — centre of area of the face under the cursor or
                          of a selected face (with the endpoints, which
                          win a tie).
8. ``"origin"``         — world origin.
9. ``"on_edge"``        — arbitrary point along an edge (start a shape on it).
10. ``"aligned"``       — level with / in line with an encouraged point across
                          the face under the cursor (the axis plane through it).
11. ``"axis_inference"`` — soft auto-detected axis alignment (visual cue only).
12. ``"on_face"``       — the free point on the face under the cursor
                          (or, just above it, ``"intersection"`` where that
                          face meets another with no edge between them).
13. ``"none"``          — no snap.

Some kinds name a POINT of the model and some name the FACE the cursor is
over; ``POINT_SNAP_KINDS`` says which is which, and a planar shape reads it
to know whether to re-plan onto a point or to follow that face (#545).

Distance checks for point snaps are done in **screen-space pixels** so the
snap radius stays constant under zoom. The caller supplies a
``world_to_pixel`` callback so this module does not depend on Qt's
viewport directly.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtGui import QVector3D

from .geometry import Edge

# Colors used by the rubber band and the 2D snap indicator. RGB floats [0, 1].
COLOR_ENDPOINT = (0.16, 0.62, 0.36)
COLOR_MIDPOINT = (0.20, 0.66, 0.74)  # cyan — midpoint of an edge
COLOR_ON_EDGE = (0.86, 0.22, 0.27)   # red — arbitrary point on an edge
COLOR_ON_FACE = (0.42, 0.46, 0.92)   # blue/violet — point on a face
COLOR_ORIGIN = (0.95, 0.45, 0.16)
COLOR_CLOSE = (0.20, 0.40, 0.78)
COLOR_AXIS_X = (0.86, 0.22, 0.27)
COLOR_AXIS_Y = (0.16, 0.62, 0.36)
COLOR_AXIS_Z = (0.20, 0.40, 0.78)
COLOR_REFERENCE = (0.85, 0.30, 0.80)  # magenta — parallel / perpendicular
COLOR_EXTENSION = (0.55, 0.55, 0.58)  # grey — collinear extension of an edge
COLOR_LOCK_INTERSECT = (0.85, 0.20, 0.20)  # red — a Shift lock meeting an acquired edge / face
COLOR_IN_GROUP = (0.85, 0.30, 0.80)   # magenta — a point inside a group / component
COLOR_TANGENT = (0.20, 0.66, 0.74)    # cyan — an arc tangent to the arc it starts from
COLOR_NONE = (0.0, 0.0, 0.0)

AXIS_COLORS = {
    "x": COLOR_AXIS_X,
    "y": COLOR_AXIS_Y,
    "z": COLOR_AXIS_Z,
}

AXIS_NAMES = {"x": "X", "y": "Y", "z": "Z"}

#: The snap kinds that name a real POINT of the model — a vertex, a midpoint,
#: a crossing, a spot on an edge, the origin. When the cursor's own snap is
#: one of these, that point is what the user aimed at (it may merely lie on a
#: face, or on no face at all) and a shape re-plans onto it, through
#: ``PlaneLock.snapped_plane``.
#:
#: Every OTHER kind names the FACE the cursor is over — ``"on_face"`` itself,
#: the inferences the engine keeps ON that face (``"aligned"``,
#: ``"from_point"``, ``"extension"``), the axis/shift locks — and there the
#: face IS the answer: a planar shape follows it (``Viewport.
#: _planar_face_plane``, #545). Same test as ``RotatedRectangleTool.
#: _POINT_SNAPS``, which asks the same question of the protractor's width.
POINT_SNAP_KINDS = frozenset({
    "endpoint", "midpoint", "intersection", "intersection_edge",
    "intersection_face", "on_edge", "on_line", "on_circle", "close",
    "origin", "center", "centre", "component_origin", "arc_midpoint",
    "quadrant",
})


@dataclass(frozen=True)
class SnapToggle:
    """One point inference the user can switch off (Tools ▸ Inferences,
    #1410). ``label`` and ``tip`` are English, translated where shown;
    ``kinds`` are the snap kinds it silences."""
    key: str
    label: str
    kinds: frozenset
    tip: str = ""


#: The built-in switches, in menu order. The explicit locks (arrow keys,
#: Shift, Down) and the linear inferences (Alt cycles them) are not here:
#: they already have their own keys. Neither is «close», the end of the
#: chain being drawn.
SNAP_TOGGLES: list[SnapToggle] = [
    SnapToggle("endpoint", "Endpoint", frozenset({"endpoint"}),
               "Snap to the ends of edges."),
    SnapToggle("midpoint", "Midpoint", frozenset({"midpoint", "arc_midpoint"}),
               "Snap to the middle of edges and arcs."),
    SnapToggle("intersection", "Intersection", frozenset({"intersection"}),
               "Snap where edges, guides and faces cross."),
    SnapToggle("on_edge", "On edge",
               frozenset({"on_edge", "on_line", "on_circle"}),
               "Snap to any point along an edge, a guide line or a guide "
               "circle."),
    SnapToggle("face_center", "Face center", frozenset({"face_center"}),
               "Snap to the centre of faces, and show a dot at the centre "
               "of the selected ones."),
    SnapToggle("center", "Center",
               frozenset({"center", "quadrant", "tangent"}),
               "Snap to the centre, quadrants and tangent points of circles "
               "and arcs."),
    SnapToggle("origin", "Origin", frozenset({"origin", "component_origin"}),
               "Snap to the model origin and to the origin of groups and "
               "components."),
    # A scan's points reach the engine as plain endpoints (zero-length
    # pseudo-edges, views/viewport/snapping.py), so no kind of theirs can
    # be filtered here: the viewport asks ``snap_toggle_enabled
    # ("point_cloud")`` before it searches the cloud at all (#1920). Off,
    # the cursor goes through a dense scan to the model behind it.
    SnapToggle("point_cloud", "Point clouds", frozenset({"point_cloud"}),
               "Snap to the points of point clouds."),
]

#: Keys of the switches that are off. Shared by every view of the app.
_disabled_toggles: set[str] = set()


def register_snap_toggle(key: str, label: str, kinds, tip: str = "") -> SnapToggle:
    """Add a switch for snap kinds of one's own (an extension's snaps) to
    Tools ▸ Inferences, or replace the switch with that ``key``."""
    toggle = SnapToggle(key, label, frozenset(kinds), tip)
    for i, old in enumerate(SNAP_TOGGLES):
        if old.key == key:
            SNAP_TOGGLES[i] = toggle
            break
    else:
        SNAP_TOGGLES.append(toggle)
    return toggle


def snap_toggle_enabled(key: str) -> bool:
    return key not in _disabled_toggles


def set_snap_toggle_enabled(key: str, enabled: bool) -> None:
    if enabled:
        _disabled_toggles.discard(key)
    else:
        _disabled_toggles.add(key)


def disabled_snap_toggles() -> frozenset:
    return frozenset(_disabled_toggles)


def set_disabled_snap_toggles(keys) -> None:
    """Replace the whole set of switches that are off (``[]``: all on)."""
    _disabled_toggles.clear()
    _disabled_toggles.update(str(k) for k in keys or () if k)


def disabled_snap_kinds() -> frozenset:
    """Every snap kind silenced by a switch that is off."""
    off = set()
    for toggle in SNAP_TOGGLES:
        if toggle.key in _disabled_toggles:
            off |= toggle.kinds
    return frozenset(off)


@dataclass
class SnapResult:
    point: QVector3D
    kind: str
    color: tuple[float, float, float] = COLOR_NONE
    axis: Optional[str] = None  # "x" / "y" / "z" when kind is "axis" or "axis_inference"
    # Two world points defining a dashed guide line to draw (the extension
    # inference shows the dashed continuation of the edge to the cursor).
    guide: Optional[tuple] = None
    # Colour for the dashed guide line when it should differ from the marker
    # colour (e.g. 'from point' draws an axis-coloured guide but a green point).
    guide_color: Optional[tuple[float, float, float]] = None
    # Extra dashed guides, ``[(a, b, rgb), ...]`` — the two-point 'from point'
    # draws one from each encouraged point.
    guides: Optional[list] = None
    # ``"group"`` / ``"component"`` when the point belongs to one — the
    # ScreenTip adds "in group" / "in component".
    context: Optional[str] = None
    #: The ScreenTip's own words, already translated — what an extension's
    #: inference says («Level PA»); wins over the kind's built-in label.
    label: Optional[str] = None
    #: The colour of the lock the point was found under (an arrow-key or
    #: Shift axis, a reference): the draw line keeps it while the point
    #: snaps to a corner on that line — locked to red, the line stays red
    #: (#711, BastelBaus: «keep line color»).
    lock_color: Optional[tuple[float, float, float]] = None
    # 17.10.26 BasteBaus: stores an edge if snapped to an edge to be used in 
    #                     dimension tool do directly create a dimension on an edge
    edge: Optional[Edge] = None


# ---- Helpers ---------------------------------------------------------------

def project_to_view_plane(point: QVector3D, ref: QVector3D,
                          forward: QVector3D, threshold: float = 0.97):
    """Project *point* onto the plane through *ref* facing the camera, when
    the view is axis-aligned (a standard front/plan/side view).

    In a front elevation, a dimension should read the FRONTAL span — the
    height/width you see — not the true 3-D diagonal that a bit of depth
    between the two picked points would add. So the moving endpoint has its
    depth (the dominant view axis) pulled to the reference point's, keeping
    the measurement in the plane of the drawing. Oblique views return the
    point untouched (true 3-D distance, the classic behaviour).
    """
    if forward.length() < 1e-9:
        return point
    f = forward.normalized()
    from core import axes as _axes
    if not _axes.is_world():
        # Inside a turned group the standard views face ITS axes (#44).
        lf = _axes.to_local(f)
        comps = [(abs(lf.x()), "x"), (abs(lf.y()), "y"), (abs(lf.z()), "z")]
        best, name = max(comps)
        if best < threshold:
            return point
        a = _axes.AXES[name]
        return point + a * QVector3D.dotProduct(ref - point, a)
    ax, ay, az = abs(f.x()), abs(f.y()), abs(f.z())
    if max(ax, ay, az) < threshold:
        return point
    if ax >= ay and ax >= az:
        return QVector3D(ref.x(), point.y(), point.z())
    if ay >= az:
        return QVector3D(point.x(), ref.y(), point.z())
    return QVector3D(point.x(), point.y(), ref.z())


def first_point_work_plane(forward: QVector3D, scene_center: QVector3D,
                           threshold: float = 0.97):
    """Fallback work plane for a tool's FIRST point clicked in empty space.

    When the camera looks (near-)straight down a principal axis — a
    standard view (front / plan / side) — the natural plane to place an
    unsnapped point on is the one FACING the camera, through the model's
    centre, not the ground: dimensioning a front view must stay in the
    frontal plane instead of dropping the point to Z=0 at some arbitrary
    depth. Returns ``(point, normal)`` for such axis-aligned views, or
    ``None`` for oblique (orbit) views, where the caller keeps its usual
    ground/face behaviour so freehand modelling is unchanged.
    """
    if forward.length() < 1e-9:
        return None
    f = forward.normalized()
    from core import axes as _axes
    if not _axes.is_world():
        lf = _axes.to_local(f)
        comps = [(abs(lf.x()), "x"), (abs(lf.y()), "y"), (abs(lf.z()), "z")]
        best, name = max(comps)
        if best < threshold:
            return None
        a = _axes.axis(name)
        sign = 1.0 if QVector3D.dotProduct(f, a) > 0 else -1.0
        return scene_center, a * sign
    if max(abs(f.x()), abs(f.y()), abs(f.z())) < threshold:
        return None                     # oblique view — not axis-aligned
    # snap the normal to the exact dominant axis so the plane is clean
    if abs(f.x()) >= abs(f.y()) and abs(f.x()) >= abs(f.z()):
        normal = QVector3D(1.0 if f.x() > 0 else -1.0, 0.0, 0.0)
    elif abs(f.y()) >= abs(f.z()):
        normal = QVector3D(0.0, 1.0 if f.y() > 0 else -1.0, 0.0)
    else:
        normal = QVector3D(0.0, 0.0, 1.0 if f.z() > 0 else -1.0)
    return scene_center, normal


def face_plane_world(face, xform=None):
    """A face's plane as ``(point, normal)`` in WORLD coordinates.

    A component instance's face lives in its prototype's local frame, so
    its centroid and normal describe the copy at the origin — using them
    raw put the drawing plane of every instance in the wrong place (no
    reference on the far face of a placed slat: Marco, 2026-09-03). The
    normal is rebuilt from the mapped polygon, exact for any affine map."""
    if xform is None:
        return face.centroid(), face.normal()
    pts = [xform.map(QVector3D(v)) for v in face.vertices]
    n = len(pts)
    c = QVector3D(0.0, 0.0, 0.0)
    for p in pts:
        c += p
    c /= float(n)
    nx = ny = nz = 0.0
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        nx += (a.y() - b.y()) * (a.z() + b.z())
        ny += (a.z() - b.z()) * (a.x() + b.x())
        nz += (a.x() - b.x()) * (a.y() + b.y())
    normal = QVector3D(nx, ny, nz)
    if normal.length() < 1e-12:
        return c, xform.mapVector(face.normal()).normalized()
    return c, normal.normalized()


def _detect_axis_alignment(
    start: QVector3D, candidate: QVector3D, angle_deg: float
) -> Optional[str]:
    """If the start→candidate direction is within ``angle_deg`` of an axis,
    return that axis as ``"x"``/``"y"``/``"z"``. Otherwise ``None``."""
    delta = candidate - start
    length = delta.length()
    if length < 1e-6:
        return None
    cos_thresh = math.cos(math.radians(angle_deg))
    from core import axes as _axes
    if not _axes.is_world():
        delta = _axes.to_local(delta)     # the context's own axes (#44)
    nx = abs(delta.x()) / length
    ny = abs(delta.y()) / length
    nz = abs(delta.z()) / length
    # Pick the strongest alignment if multiple pass.
    candidates = [(nx, "x"), (ny, "y"), (nz, "z")]
    candidates.sort(reverse=True)
    if candidates[0][0] >= cos_thresh:
        return candidates[0][1]
    return None


#: An axis whose screen projection is shorter than this is pointing at the
#: camera: its image is a dot, every cursor is "on" it, and the
#: perpendicular distance below means nothing. Skip it rather than let it
#: swallow the screen (looking straight down would glue everything to blue).
_MIN_AXIS_SCREEN_PX = 12.0

#: How far along an axis the resolved point may land, as a multiple of how
#: far the cursor itself is from the start. See ``_engaged_axis``.
_MAX_AXIS_REACH = 5.0


def _detect_axis_on_screen(
    start: QVector3D, candidate_world: QVector3D,
    candidate_pixel: tuple[float, float], world_to_pixel, threshold_px: float
) -> Optional[str]:
    """Which axis the cursor is sitting on, measured in PIXELS.

    The world-space detector above can only ever see the axes contained in
    the work plane, because that is where ``_world_from_pixel`` puts the
    candidate. Measured over the whole camera grid on 2026-09-18: every
    camera reaches exactly two axes and never three — x/y from the top,
    x/z from the front, y/z from the side. That is issue #31's second
    point, and it is geometry, not a threshold that needs widening.

    A straight line in the world projects to a straight line on screen, so
    two projected points give the axis's exact screen line and the question
    becomes the cursor's perpendicular distance to it. The reach is taken
    from how far the user is already drawing, which keeps the sampled point
    in the same region of the screen as the cursor.
    """
    reach = (candidate_world - start).length()
    if reach < 1e-6:
        return None
    origin_px = world_to_pixel(start)
    if origin_px is None:
        return None
    sx, sy = origin_px
    cx, cy = candidate_pixel
    best: Optional[tuple[float, str]] = None
    for name in ("x", "y", "z"):
        sample_px = world_to_pixel(start + _AXIS_VECTORS[name] * reach)
        if sample_px is None:
            # The sample lands where the camera cannot project (behind it, or
            # off the near plane) - seen in the plan view zoomed onto the
            # origin, where the z sample goes behind the camera. No line to
            # measure against, so this axis offers no answer.
            continue
        ax, ay = sample_px
        dx, dy = ax - sx, ay - sy
        span = math.hypot(dx, dy)
        if span < _MIN_AXIS_SCREEN_PX:
            continue
        # Distance from the cursor to the INFINITE line: the axis runs both
        # ways from the start point, as the arrow lock does.
        dist = abs((cx - sx) * dy - (cy - sy) * dx) / span
        if dist <= threshold_px and (best is None or dist < best[0]):
            best = (dist, name)
    return best[1] if best else None


def _still_along_axis(
    axis: str, start: QVector3D, candidate: QVector3D, angle_deg: float
) -> bool:
    """Whether start→candidate is still within ``angle_deg`` of ``axis``.

    The STICKY release test: looser than the engage cone, so a hand drifting
    in perspective keeps the line on the axis it already took."""
    d = candidate - start
    if d.length() < 1e-6:
        return True                       # too close to tell: keep holding
    a = _AXIS_VECTORS[axis]
    return abs(QVector3D.dotProduct(d.normalized(), a)) >= math.cos(
        math.radians(angle_deg))


#: How far (degrees) a draw may drift from an engaged axis before the STICKY
#: axis lets go. Generous on purpose: once a line is being drawn along an
#: axis, a hand drifting in perspective must not drop it (issue #1095) — but
#: far enough that a deliberate diagonal still breaks out.
_STICKY_AXIS_RELEASE_DEG = 20.0


#: How far out of a plane an axis may sit and still count as IN it: the same
#: 1 mm-per-metre the shapes use to tell a point off their plane
#: (``PlaneLock.OFF_PLANE_TOL``), so everything agrees on what "on the plane"
#: means.
_IN_PLANE_TOL = 1e-3


def _axis_in_plane(name: Optional[str], normal: Optional[QVector3D]
                   ) -> Optional[str]:
    """``name`` when that axis lies IN the plane with this normal, else
    ``None``. A missing or degenerate normal filters nothing."""
    if name is None or normal is None:
        return name
    n = QVector3D(normal)
    if n.length() < 1e-9:
        return name
    n = n.normalized()
    if abs(QVector3D.dotProduct(_AXIS_VECTORS[name], n)) > _IN_PLANE_TOL:
        return None
    return name


def _engaged_axis(
    start_point: QVector3D,
    candidate_world: QVector3D,
    candidate_pixel: tuple[float, float],
    world_to_pixel,
    project_onto_line,
    magnetic_axis_deg: Optional[float],
    screen_axis_px: Optional[float],
    work_plane_normal: Optional[QVector3D] = None,
    axis_in_plane: bool = False,
) -> Optional[str]:
    """Which axis the drag has taken command of, or ``None``.

    A tool asks for one or both detectors: ``magnetic_axis_deg`` for the work
    plane's own two axes (world space), ``screen_axis_px`` for the axes the
    plane CANNOT offer (issue #31/#42). The **screen answer wins where it
    exists**, because it is the gesture the hand is actually making - and
    ``_detect_axis_on_screen``'s whole reason to exist is that a camera-facing
    plane leaves X and Y unreachable in the world: the Move tool dragged
    exactly along X produced ``axis:z`` for all thirty steps of the iso test
    (measured 2026-09-18) because the world detector can only see the plane's
    normal. Preferring the screen cannot change an answer the world detector
    already gave on the Line tool's grid study (zero cells of 57k where the two
    disagreed), and where they DO disagree it says what the cursor points at.

    The world detector keeps its turn when the screen is blind: an axis
    pointing at the camera projects to a dot and is skipped there. A screen
    runaway - an edge-on axis is one pixel of mouse per metre of line, so a
    stray pixel is a point 16 km out (Marco, first live test) - is NOT an
    engagement: the point may not run further from the start than
    ``_MAX_AXIS_REACH`` times where the cursor actually is, and past that the
    call is handed to the world detector exactly as before.

    Point snaps are deliberately NOT consulted here. They sit above the axis
    in :func:`compute_snap` and still win - going to fetch a vertex with the
    mouse is the one thing the caller must not switch off.
    """
    if start_point is None or project_onto_line is None:
        return None
    if screen_axis_px is not None:
        axis = _detect_axis_on_screen(
            start_point, candidate_world, candidate_pixel,
            world_to_pixel, screen_axis_px,
        )
        if axis is not None and axis_in_plane:
            # A planar shape may not follow an axis its plane cannot hold:
            # keep the screen detector's generous pixel capture for the
            # plane's own two axes and let the world detector answer for
            # the rest (#962).
            axis = _axis_in_plane(axis, work_plane_normal)
        if axis is not None:
            reach = (candidate_world - start_point).length()
            locked = project_onto_line(start_point, _AXIS_VECTORS[axis])
            if (locked - start_point).length() <= _MAX_AXIS_REACH * reach:
                return axis
    if magnetic_axis_deg is not None:
        return _detect_axis_alignment(
            start_point, candidate_world, magnetic_axis_deg
        )
    return None


def _direction_from_edge(edge, mode: str,
                        plane_normal: Optional[QVector3D] = None
                        ) -> Optional[QVector3D]:
    """Return a unit-length direction for ``mode``.

    ``parallel``      → the edge's own direction.
    ``perpendicular`` → square to the edge, IN THE PLANE BEING DRAWN ON.

    The plane matters. Perpendicular used to be a flat 90° turn in XY,
    which is right on the ground and wrong everywhere else: on a ramp it
    locks the line to a horizontal direction that does not lie on the ramp,
    so drawing from one edge of the slope across to the other was pulled
    off the face by a magenta lock that could not be satisfied (Marco,
    2026-09-10). ``cross(plane_normal, edge)`` is the same thing on a
    horizontal plane — cross((0,0,1), (dx,dy,dz)) is (-dy, dx, 0), the old
    formula exactly — and the right thing on a tilted or vertical one.
    """
    direction = edge.b - edge.a
    if direction.length() < 1e-6:
        return None
    if mode == "perpendicular":
        from core.axes import AXES
        normal = plane_normal if plane_normal is not None else QVector3D(AXES["z"])
        perp = QVector3D.crossProduct(normal, direction)
        if perp.length() < 1e-9:
            return None          # the edge stands square to the plane
        return perp / perp.length()
    return direction.normalized()


# ---- Entry point ------------------------------------------------------------

# Type alias for the projection callback the viewport provides. Given the
# chain start point and a direction in world space, it returns the closest
# point on that infinite line to the camera ray that currently passes
# through the cursor pixel. This is what makes Z-axis locks usable (and
# X/Y locks correct when the start point is off the ground plane).
ProjectOntoLine = Callable[[QVector3D, QVector3D], QVector3D]


# Unit vectors for each world axis, used by the axis lock paths.
# The SAME dict as core.axes.AXES (updated in place): the world's axes at
# the top level, the open group's own inside it (issue #44).
from core.axes import AXES as _AXIS_VECTORS  # noqa: E402


def _closest_on_segment_2d(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, float]:
    """Closest point on 2D segment ``ab`` to ``p``. Returns ``(distance, t)``
    where ``t`` in [0, 1] is the parameter along ``ab`` of that closest point."""
    ax, ay = a
    bx, by = b
    px, py = p
    dx = bx - ax
    dy = by - ay
    denom = dx * dx + dy * dy
    if denom == 0.0:
        return math.hypot(px - ax, py - ay), 0.0
    t = ((px - ax) * dx + (py - ay) * dy) / denom
    t = max(0.0, min(1.0, t))
    qx = ax + t * dx
    qy = ay + t * dy
    return math.hypot(px - qx, py - qy), t


def _on_edge_point(edge, t: float,
                   project_onto_line: Optional[ProjectOntoLine]) -> QVector3D:
    """The point of ``edge`` under the cursor, given the screen parameter
    ``t`` from :func:`_closest_on_segment_2d`. Under perspective ``t`` is
    not the world parameter: on a long edge — a construction guide is tens
    of metres once clipped to the view — lerping it put the «hovered» point
    metres away and off screen, so a lock line could never take a guide's
    height (issue #166, @pacaeiro: Shift on the blue axis, hover the guide).
    Through the cursor ray instead, as rule 7 does, when the caller has it."""
    ab = edge.b - edge.a
    if project_onto_line is not None and ab.length() > 1e-9:
        proj = project_onto_line(edge.a, ab)
        if proj is not None:
            tt = QVector3D.dotProduct(proj - edge.a, ab) / QVector3D.dotProduct(ab, ab)
            return edge.a + ab * max(0.0, min(1.0, tt))
    return edge.a + ab * t


def _line_segment_intersection(
    p: QVector3D, u: QVector3D, a: QVector3D, b: QVector3D, tol: float = 1e-3
) -> Optional[QVector3D]:
    """Where the infinite line through ``p`` (unit direction ``u``) crosses the
    segment ``a``–``b``, or ``None`` if they're parallel, skew (closest approach
    > ``tol``), or the crossing falls outside the segment."""
    v = b - a
    if v.length() < 1e-9:
        return None
    w0 = p - a
    bb = QVector3D.dotProduct(u, v)
    cc = QVector3D.dotProduct(v, v)
    dd = QVector3D.dotProduct(u, w0)
    ee = QVector3D.dotProduct(v, w0)
    denom = cc - bb * bb  # u·u == 1 (u is unit)
    if abs(denom) < 1e-12:
        return None
    sc = (bb * ee - cc * dd) / denom
    tc = (ee - bb * dd) / denom
    if tc < -1e-6 or tc > 1.0 + 1e-6:
        return None
    on_line = p + u * sc
    on_seg = a + v * tc
    if (on_line - on_seg).length() > tol:
        return None  # skew — they don't actually meet
    return on_seg


def _point_on_segment_world(
    p: QVector3D, a: QVector3D, b: QVector3D, tol: float = 1e-3
) -> bool:
    """Whether ``p`` lies on segment ``a``–``b`` (within ``tol`` world units)."""
    ab = b - a
    length_sq = QVector3D.dotProduct(ab, ab)
    if length_sq < 1e-12:
        return (p - a).length() < tol
    t = QVector3D.dotProduct(p - a, ab) / length_sq
    if t < -1e-6 or t > 1.0 + 1e-6:
        return False
    return (p - (a + ab * t)).length() < tol


def fit_circle(points, tol_rel: float = 0.01):
    """The circle through ``points`` (world, coplanar): ``(centre, radius)``
    or ``None`` when they do not sit on one. Least squares in the points'
    own plane; every point must lie within ``tol_rel`` of the radius (or
    2 mm), so a polyline that merely bends never passes for an arc."""
    import numpy as np
    pts = np.array([[p.x(), p.y(), p.z()] for p in points], dtype=np.float64)
    if len(pts) < 3:
        return None
    c0 = pts.mean(axis=0)
    q = pts - c0
    # Plane basis: the two dominant directions of the point cloud.
    _w, v = np.linalg.eigh(q.T @ q)
    u, w = v[:, 2], v[:, 1]
    x, y = q @ u, q @ w
    a = np.c_[2.0 * x, 2.0 * y, np.ones(len(pts))]
    b = x * x + y * y
    try:
        sol, *_ = np.linalg.lstsq(a, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy = sol[0], sol[1]
    r2 = sol[2] + cx * cx + cy * cy
    if r2 <= 0.0:
        return None
    r = float(math.sqrt(r2))
    dev = np.abs(np.hypot(x - cx, y - cy) - r)
    if dev.max() > max(0.002, tol_rel * r):
        return None
    c = c0 + u * cx + w * cy
    return QVector3D(float(c[0]), float(c[1]), float(c[2])), r


def _boundary_runs(loop) -> list:
    """Split a boundary loop into runs of consecutive segments that belong
    to one circle or arc, as ``[[vertex, ...], ...]`` (each run's vertices
    in order). A drawn curve says so with its ``curve`` id; an imported
    one usually only with ``soft`` segments; a bare polyline gives itself
    away by equal segments turning by a constant angle — the shape of every
    circle and arc a CAD program ever wrote."""
    n = len(loop)
    if n < 3:
        return []
    segs = []
    for i in range(n):
        v0, v1 = loop[i], loop[(i + 1) % n]
        edge = next((e for e in getattr(v0, "edges", ()) if e.other(v0) is v1),
                    None)
        cid = getattr(edge, "curve", None) if edge is not None else None
        soft = bool(getattr(edge, "soft", False)) if edge is not None else False
        segs.append((cid, soft))

    def turn(i):
        a = loop[i - 1].position if i > 0 else loop[n - 1].position
        b = loop[i].position
        c = loop[(i + 1) % n].position
        u, w = (b - a), (c - b)
        lu, lw = u.length(), w.length()
        if lu < 1e-9 or lw < 1e-9:
            return None, lu, lw
        cosang = max(-1.0, min(1.0, QVector3D.dotProduct(u, w) / (lu * lw)))
        return math.degrees(math.acos(cosang)), lu, lw

    # One key per segment: the curve id, else "soft", else the geometric
    # signature (turn at its start vertex, rounded), else None.
    keys: list = []
    for i in range(n):
        cid, soft = segs[i]
        if cid is not None:
            keys.append(("id", cid))
        elif soft:
            keys.append(("soft",))
        else:
            t, lu, lw = turn(i)
            tn, lu2, lw2 = turn((i + 1) % n)
            same = (t is not None and tn is not None and 2.0 < t < 60.0
                    and abs(t - tn) < 1.5
                    and abs(lu2 - lw) < 0.05 * max(lw, 1e-9))
            keys.append(("geo",) if same else None)
    # Runs of equal keys; "geo" and "soft" runs may wrap around the loop.
    runs: list = []
    if all(k is not None and k == keys[0] for k in keys):
        return [(list(loop), keys[0][0] == "id")]   # the whole loop is one curve
    # rotate so the loop does not start mid-run
    start = 0
    for j in range(n):
        if keys[j] != keys[j - 1]:
            start = j
            break
    order = [(start + j) % n for j in range(n)]
    cur: list = []
    cur_key = None
    for j in order:
        k = keys[j]
        if k is not None and k == cur_key:
            cur.append(j)
        else:
            if cur_key is not None and len(cur) >= 2:
                runs.append(cur)
            cur, cur_key = ([j] if k is not None else []), k
    if cur_key is not None and len(cur) >= 2:
        runs.append(cur)
    out = []
    for r in runs:
        verts = [loop[j] for j in r] + [loop[(r[-1] + 1) % n]]
        out.append((verts, keys[r[0]][0] == "id"))
    return out


def curve_centers_of_face(face, xform=None) -> list:
    """The *Center* inference: the centre of every circle or arc on
    the face's boundary — a circle face gives one, a rounded corner one
    per corner, a circular hole its own. ``[(centre, radius, key)]`` in
    world space (``xform`` places a component's face). ``key`` tells the
    arcs of one face apart.

    Drawn curves carry a ``curve`` id; imported ones usually only ``soft``
    segments; and a plain polyline is read by its shape (see
    :func:`_boundary_runs`) — the plaza's circle came from a file with
    neither."""
    out: list = []
    for li, loop in enumerate([face.loop]
                              + list(getattr(face, "hole_loops", []) or [])):
        for ri, (verts, drawn) in enumerate(_boundary_runs(loop)):
            # Three points always sit on SOME circle, and four often do
            # (every isosceles trapezoid of a revolved surface is cyclic):
            # a run read from its shape or its soft flags needs five to
            # mean anything. A drawn curve says what it is: three suffice.
            if len(verts) < (3 if drawn else 5):
                continue
            pts = [v.position for v in verts]
            if xform is not None:
                pts = [xform.map(QVector3D(p)) for p in pts]
            fit = fit_circle(pts)
            if fit is not None:
                out.append((fit[0], fit[1], (li, ri)))
    return out


def _inside_2d(p, poly) -> bool:
    """Even-odd ray cast: whether ``p`` lies inside ``poly`` [(x, y)]."""
    x, y = p
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def face_center_of_face(face, xform=None) -> Optional[QVector3D]:
    """The *Face center* inference: the centre of AREA of the face, holes
    taken out, in world space (``xform`` places a component's face).

    Not the average of the corners (``Face.centroid``): a trapezoid, or a
    face with many vertices crowded on one side (a rounded corner), pulls
    that average away from the middle.

    A centre in a HOLE still counts: the middle of a frame or a ring is
    exactly the point one is after. ``None`` when it falls outside the
    outer boundary — the elbow of an L, where the point belongs to no
    part of the face — and for a degenerate face."""
    loops = [list(face.vertices)] + [list(h) for h in (face.holes or [])]
    if xform is not None:
        loops = [[xform.map(QVector3D(p)) for p in loop] for loop in loops]
    outer = loops[0]
    if len(outer) < 3:
        return None
    # Newell's normal of the outer loop, in doubles.
    nx = ny = nz = 0.0
    for i in range(len(outer)):
        a, b = outer[i], outer[(i + 1) % len(outer)]
        nx += (a.y() - b.y()) * (a.z() + b.z())
        ny += (a.z() - b.z()) * (a.x() + b.x())
        nz += (a.x() - b.x()) * (a.y() + b.y())
    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nlen < 1e-12:
        return None
    n = (nx / nlen, ny / nlen, nz / nlen)
    # An orthonormal basis (u, v) of the face's plane, origin at a corner.
    seed = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = (n[1] * seed[2] - n[2] * seed[1],
         n[2] * seed[0] - n[0] * seed[2],
         n[0] * seed[1] - n[1] * seed[0])
    ul = math.sqrt(u[0] ** 2 + u[1] ** 2 + u[2] ** 2)
    u = (u[0] / ul, u[1] / ul, u[2] / ul)
    v = (n[1] * u[2] - n[2] * u[1],
         n[2] * u[0] - n[0] * u[2],
         n[0] * u[1] - n[1] * u[0])
    o = outer[0]
    ox, oy, oz = o.x(), o.y(), o.z()

    def flat(loop):
        out = []
        for p in loop:
            dx, dy, dz = p.x() - ox, p.y() - oy, p.z() - oz
            out.append((dx * u[0] + dy * u[1] + dz * u[2],
                        dx * v[0] + dy * v[1] + dz * v[2]))
        return out

    flats = [flat(loop) for loop in loops if len(loop) >= 3]
    area = sx = sy = 0.0
    for k, poly in enumerate(flats):
        a = cx = cy = 0.0
        for i in range(len(poly)):
            x0, y0 = poly[i]
            x1, y1 = poly[(i + 1) % len(poly)]
            cr = x0 * y1 - x1 * y0
            a += cr
            cx += (x0 + x1) * cr
            cy += (y0 + y1) * cr
        if abs(a) < 1e-18:
            continue
        # Each loop's area-weighted centre, whatever its winding: the
        # outer loop adds, the holes take away.
        sign = 1.0 if k == 0 else -1.0
        w = abs(a) * 0.5 * sign
        area += w
        sx += w * cx / (3.0 * a)
        sy += w * cy / (3.0 * a)
    if area <= 1e-12:
        return None
    c = (sx / area, sy / area)
    if not _inside_2d(c, flats[0]):
        return None
    return QVector3D(ox + c[0] * u[0] + c[1] * v[0],
                     oy + c[0] * u[1] + c[1] * v[1],
                     oz + c[0] * u[2] + c[1] * v[2])


def _vertex_on_line(
    vertex: QVector3D, line_start: QVector3D, line_dir: QVector3D, tol: float = 1e-4
) -> bool:
    """Whether ``vertex`` lies on the infinite line through ``line_start`` in
    ``line_dir`` (perpendicular distance below ``tol``)."""
    rel = vertex - line_start
    proj = QVector3D.dotProduct(rel, line_dir) * line_dir
    return (rel - proj).length() < tol


def _two_point_snap(
    refs, candidate, cx, cy, world_to_pixel, threshold_px, is_occluded=None,
) -> Optional[SnapResult]:
    """Where the axis lines through two encouraged points cross: for every
    pair of points and pair of DIFFERENT axes, the crossing (if the two
    lines meet — coplanar within a millimetre) within the snap radius of
    the cursor. Green point, one dotted guide from each point in its axis
    colour."""
    pts = [p for p in refs if p is not None]
    if len(pts) < 2:
        return None
    best = None
    axes = list(_AXIS_VECTORS.items())
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            p, q = pts[i], pts[j]
            for ka, a in axes:
                for kb, b in axes:
                    if ka == kb:
                        continue
                    # Closest points of the two lines p + a·s and q + b·t.
                    w = p - q
                    ab = QVector3D.dotProduct(a, b)
                    denom = 1.0 - ab * ab
                    if denom < 1e-9:
                        continue
                    wa = QVector3D.dotProduct(w, a)
                    wb = QVector3D.dotProduct(w, b)
                    s_ = (ab * wb - wa) / denom
                    t_ = (wb - ab * wa) / denom
                    pa = p + a * s_
                    pb = q + b * t_
                    if (pa - pb).length() > 1e-3:
                        continue                    # skew: no crossing
                    if abs(s_) < 1e-3 or abs(t_) < 1e-3:
                        continue                    # on a point itself
                    px = world_to_pixel(pa)
                    if px is None:
                        continue
                    d = math.hypot(px[0] - cx, px[1] - cy)
                    if d > threshold_px:
                        continue
                    if is_occluded is not None and is_occluded(pa):
                        continue
                    if best is None or d < best[0]:
                        best = (d, pa, p, ka, q, kb)
    if best is None:
        return None
    _, cross, p, ka, q, kb = best
    return SnapResult(cross, "from_point", COLOR_ENDPOINT,
                      guide=(QVector3D(p), cross), guide_color=AXIS_COLORS[ka],
                      guides=[(QVector3D(q), cross, AXIS_COLORS[kb])])


def _first_point_from_point(
    ref, candidate, cx, cy, world_to_pixel, threshold_px, is_occluded=None,
    plane_normal=None, project_onto_line=None, free_3d=False,
) -> Optional[SnapResult]:
    """The foot of the cursor on the axis line through ``ref`` (the last
    hovered corner), when the cursor sits within the snap radius of one of
    the three axis lines — a green 'from point' with the axis-coloured
    dotted guide back to the corner. Sitting ON the corner is the endpoint
    snap's job, not this one's.

    With ``plane_normal`` — the cursor is on a face, and ``candidate`` lies
    on that face's plane — the answer stays ON that plane: an axis line
    that pierces the plane offers its piercing point, one lying in the
    plane its foot as before, and one running parallel to the plane off
    it offers nothing. It used to hand back the foot on the line in the
    air, which is a point nowhere near the wall the cursor is pointing at
    and, for a rectangle started on that wall, a corner off its plane.

    ``free_3d`` — a tool that is not a planar ``PlaneLock`` (the Line, the
    free placements) — reads the foot off the cursor RAY instead, so an
    elevated corner still offers its horizontal 'level with' line while the
    cursor sits on the ground (#1095)."""
    if free_3d and project_onto_line is not None:
        best = None
        for axis, a in _AXIS_VECTORS.items():
            foot = project_onto_line(ref, a)
            fp = world_to_pixel(foot)
            if fp is None:
                continue
            d = math.hypot(fp[0] - cx, fp[1] - cy)
            if d > threshold_px:
                continue
            if is_occluded is not None and is_occluded(foot):
                continue
            if best is None or d < best[0]:
                best = (d, foot, axis)
        if best is None:
            return None
        _, foot, axis = best
        return SnapResult(foot, "from_point", COLOR_ENDPOINT,
                          guide=(QVector3D(ref), foot),
                          guide_color=AXIS_COLORS[axis], axis=axis)
    best = None
    n = None
    if plane_normal is not None and plane_normal.length() > 1e-9:
        n = plane_normal.normalized()
    for axis, a in _AXIS_VECTORS.items():
        an = QVector3D.dotProduct(a, n) if n is not None else 0.0
        if abs(an) < 1e-6:
            # The axis line runs parallel to the plane (or there is none):
            # its foot — which lies in the plane exactly when the line does.
            s = QVector3D.dotProduct(candidate - ref, a)
            if abs(s) < 1e-3:
                continue                    # that is ``ref`` itself
            if n is not None and abs(QVector3D.dotProduct(ref - candidate, n)) > 1e-4:
                continue                    # …and here it does not
            foot = ref + a * s
        else:
            # The line pierces the plane: the one point of it on the face.
            t = QVector3D.dotProduct(candidate - ref, n) / an
            if abs(t) < 1e-3:
                continue                    # that is ``ref`` itself
            foot = ref + a * t
        fp = world_to_pixel(foot)
        if fp is None:
            continue
        d = math.hypot(fp[0] - cx, fp[1] - cy)
        if d > threshold_px:
            continue
        if is_occluded is not None and is_occluded(foot):
            continue
        if best is None or d < best[0]:
            best = (d, foot, axis)
    if best is None:
        return None
    _, foot, axis = best
    return SnapResult(foot, "from_point", COLOR_ENDPOINT,
                      guide=(QVector3D(ref), foot),
                      guide_color=AXIS_COLORS[axis], axis=axis)


def _edge_from_point_crossing(
    edge, ref, cx, cy, world_to_pixel, threshold_px, is_occluded=None,
) -> Optional[SnapResult]:
    """Where an axis line through ``ref`` (the acquired point) crosses
    ``edge``, when that crossing is within the snap radius of the cursor —
    a green 'from point' on the edge with the axis-coloured guide back to
    ``ref``. ``None`` when no axis line meets the edge near the cursor."""
    best = None
    for axis, a in _AXIS_VECTORS.items():
        hit = _line_segment_intersection(ref, a, edge.a, edge.b)
        if hit is None or (hit - ref).length() < 1e-4:
            continue
        hp = world_to_pixel(hit)
        if hp is None:
            continue
        d = math.hypot(hp[0] - cx, hp[1] - cy)
        if d > threshold_px:
            continue
        if is_occluded is not None and is_occluded(hit):
            continue
        if best is None or d < best[0]:
            best = (d, hit, axis)
    if best is None:
        return None
    _, hit, axis = best
    return SnapResult(hit, "from_point", COLOR_ENDPOINT,
                      guide=(QVector3D(ref), hit),
                      guide_color=AXIS_COLORS[axis],
                      context=getattr(edge, "context", None))


def _in_plane_with_point_snap(
    ref, candidate, plane_normal, cx, cy, world_to_pixel, threshold_px,
    is_occluded=None,
) -> Optional[SnapResult]:
    """Level with — or in line with — an encouraged point ACROSS the face
    under the cursor: where the axis plane through ``ref`` (the horizontal
    plane at its height, or a vertical one through it) cuts the plane the
    cursor is on. That cut is a line lying on the face; when the cursor is
    within the snap radius of it, the snap is the cursor's foot on it.

    Rafael, 2026-09-16 (02:20), putting windows on a house: the corner of
    the first window gives its dotted line along its own wall «estupendamente»,
    but a window on ANOTHER wall at the same height had nothing to line up
    with — «que la línea guía se extendiera por aquí y yo pudiera fijar la
    ventana aquí… tampoco eso lo hace […]». It does not: the classic
    'from point' is the axis LINE through the corner, which meets a
    perpendicular wall in a single point and the opposite wall not at all.
    The plane through the corner meets both in a line.

    Two dotted guides, so the eye can walk from the corner to the cursor:
    from ``ref`` to where it projects onto the line (along the first
    wall), and from there along the line to the foot (along the second),
    each in the colour of the axis it runs along. ``axis`` names the
    plane's normal: ``"z"`` is 'level with', the other two 'in line with'.

    Sits BELOW the axis lines through the point (a line on the face is
    exactly one of those when the point is on the same wall, and the foot
    is then the same point) — an inference derived from a point never
    beats the point, and this one never beats the line it generalises."""
    if plane_normal is None or plane_normal.length() < 1e-9:
        return None
    n = plane_normal.normalized()
    best = None
    for axis, a in _AXIS_VECTORS.items():
        d = QVector3D.crossProduct(a, n)
        if d.length() < 1e-5:     # normalized() gives the NULL vector below this
            continue      # the axis plane is parallel to the face: no line
        d = d.normalized()
        # In the face, square to the line: the way the cursor has to move
        # to reach the plane through ``ref``.
        m = QVector3D.crossProduct(n, d)
        ma = QVector3D.dotProduct(m, a)                       # = |a × n|, > 0
        s = QVector3D.dotProduct(candidate - ref, a)
        foot = candidate - m * (s / ma)
        fp = world_to_pixel(foot)
        if fp is None:
            continue
        dist = math.hypot(fp[0] - cx, fp[1] - cy)
        if dist > threshold_px:
            continue
        if is_occluded is not None and is_occluded(foot):
            continue
        if best is None or dist < best[0]:
            best = (dist, foot, axis, d)
    if best is None:
        return None
    _, foot, axis, d = best
    # The reference's own projection onto the line: the guide's elbow.
    elbow = foot + d * QVector3D.dotProduct(ref - foot, d)

    def _colour_along(v):
        if v.length() < 1e-6:
            return COLOR_EXTENSION
        u = v.normalized()
        k = max(_AXIS_VECTORS,
                key=lambda k: abs(QVector3D.dotProduct(u, _AXIS_VECTORS[k])))
        return AXIS_COLORS[k]

    guides = []
    if (elbow - QVector3D(ref)).length() > 1e-4:
        guides.append((QVector3D(ref), elbow, _colour_along(elbow - ref)))
    return SnapResult(foot, "aligned", COLOR_ENDPOINT, axis=axis,
                      guide=(elbow, foot), guide_color=_colour_along(foot - elbow),
                      guides=guides or None)


def _extension_snap(
    candidate_world, cx, cy, scene, world_to_pixel, et, start_point, is_occluded,
    project_onto_line=None, plane_normal=None, batch=None,
) -> Optional[SnapResult]:
    """Extension / intersection inference: when the draw direction is collinear
    with an edge and the cursor is on that edge's *continuation* (beyond its
    ends), snap along it — and onto where it crosses another edge (a green
    connection point), so a line extends exactly onto a perpendicular one.

    With ``plane_normal`` — the cursor is over a face — the extension is CUT
    by that face: the point offered is where the edge's line crosses the
    plane, and a crossing that lands far from the cursor is no offer at all.
    An edge already lying IN the plane cuts nothing (its line is parallel to
    it) and keeps the plain projection, which is in the plane too.

    ``None`` unless the draw is collinear with an edge near the cursor, which is
    what keeps every edge's infinite line from becoming snap noise.

    ``batch`` (:class:`core.snap_batch.EdgeBatch` of ``scene.edges``) hands
    the walk only the edges the engine could not rule out."""
    if start_point is None:
        return None
    if plane_normal is not None:
        n = QVector3D(plane_normal)
        plane_normal = n.normalized() if n.length() > 1e-9 else None
    draw = candidate_world - start_point
    if draw.length() < 1e-6:
        return None
    draw = draw.normalized()
    # The draw direction above comes from where the cursor ray meets the
    # scene. Over empty sky that is on the draw; over a face it is a point
    # on the wall BEHIND, and the direction is nonsense — the extension of
    # a sloped roof edge showed only with nothing behind it («a veces te
    # bloquea y a veces no, depende de cómo te orientes», Rafael, revision
    # 4, 03:56). So when the 3D test fails the same question is asked on
    # screen, where the cursor really is, and the point is taken on the
    # edge's line under the cursor ray instead of on that far wall.
    sp = world_to_pixel(start_point) if project_onto_line is not None else None
    sdx = sdy = 0.0
    if sp is not None:
        sdx, sdy = cx - sp[0], cy - sp[1]
    sdl = math.hypot(sdx, sdy)
    best_ext = None  # (dist, proj, from_end, edge, dir)
    edges = scene.edges
    maybe = (batch.extension_maybe(draw, start_point, not sdl < 4.0,
                                   candidate_world, plane_normal, cx, cy, et)
             if batch is not None else None)
    if maybe is not None:
        edges = [edges[i] for i in maybe]
    for edge in edges:
        # One chord of a circle, arc or smoothed surface has no line worth
        # extending — a sphere's soft edges and the next circle's segments
        # threw dashed guides across the model (issue #140) — and a hidden
        # edge is not there to be followed.
        if (getattr(edge, "soft", False) or getattr(edge, "hidden", False)
                or getattr(edge, "curve", None) is not None):
            continue
        ab = edge.b - edge.a
        if ab.length() < 1e-9:
            continue
        u = ab.normalized()
        at = candidate_world
        if abs(QVector3D.dotProduct(draw, u)) < 0.966:  # ~15°: drawing along it
            # The on-screen reading is only for EXTENDING this edge from its
            # own line (the start sits on it, as Rafael's did at the eave):
            # a merely parallel edge, or one that runs toward the camera and
            # shows as a stub, has no trustworthy screen direction — letting
            # those in handed a midpoint over to an «extension» 5.8 m deep
            # (snap matrix, front camera).
            if sdl < 4.0:
                continue
            off = start_point - edge.a
            if (off - u * QVector3D.dotProduct(off, u)).length() > 1e-3:
                continue
            pa, pb = world_to_pixel(edge.a), world_to_pixel(edge.b)
            if pa is None or pb is None:
                continue
            edx, edy = pb[0] - pa[0], pb[1] - pa[1]
            edl = math.hypot(edx, edy)
            if edl < 20.0 or abs(sdx * edx + sdy * edy) < 0.966 * sdl * edl:
                continue
            at = project_onto_line(edge.a, u)
        t = QVector3D.dotProduct(at - edge.a, u)
        if plane_normal is not None:
            # The far end of the extension is where the edge's line meets
            # the plane the cursor is on, not where the cursor ray happens
            # to fall on the edge's line (#545). ``candidate_world`` is the
            # cursor's own point on that plane, so it gives the offset.
            denom = QVector3D.dotProduct(plane_normal, u)
            if abs(denom) > 1e-6:
                t = (QVector3D.dotProduct(plane_normal,
                                          candidate_world - edge.a) / denom)
        if -1e-6 <= t <= ab.length() + 1e-6:
            continue  # on the segment itself
        proj = edge.a + u * t
        pp = world_to_pixel(proj)
        if pp is None:
            continue
        d = math.hypot(pp[0] - cx, pp[1] - cy)
        if d > et:
            continue
        if is_occluded is not None and is_occluded(proj):
            continue
        if best_ext is None or d < best_ext[0]:
            from_end = edge.a if t < 0 else edge.b
            best_ext = (d, proj, from_end, edge, u)
    if best_ext is None:
        return None
    _, proj, from_end, src, u = best_ext
    best_hit = None
    others = scene.edges
    meets = (batch.line_hits(proj, u, None, cx, cy, et)
             if batch is not None else None)
    if meets is not None:
        others = [others[i] for i in meets]
    for other in others:
        if other is src:
            continue
        hit = _line_segment_intersection(proj, u, other.a, other.b)
        if hit is None:
            continue
        hp = world_to_pixel(hit)
        if hp is None:
            continue
        dh = math.hypot(hp[0] - cx, hp[1] - cy)
        if dh > et:
            continue
        if is_occluded is not None and is_occluded(hit):
            continue
        if best_hit is None or dh < best_hit[0]:
            best_hit = (dh, hit)
    if best_hit is not None:
        if (best_hit[1] - from_end).lengthSquared() < 1e-12:
            # The extension «crosses» its neighbour at its own end: that
            # point is the Endpoint, not an Intersection (#357).
            return SnapResult(best_hit[1], "endpoint", COLOR_ENDPOINT)
        return SnapResult(best_hit[1], "intersection", COLOR_ENDPOINT,
                          guide=(from_end, best_hit[1]))
    return SnapResult(proj, "extension", COLOR_EXTENSION, guide=(from_end, proj))


def _from_point_snap(
    scene, start_point, draw_dir, cx, cy, world_to_pixel, threshold_px,
    is_occluded, extra_point=None, axis_deg: float = 10.0,
    hovered_refs: bool = False, line_dir: Optional[QVector3D] = None,
    project_onto_line: Optional[ProjectOntoLine] = None,
    edge_body: bool = True,
    midpoints: bool = True,
    batch=None,
) -> Optional[SnapResult]:
    """'From point' inference ("Desde el punto"), the single clean version.

    Without ``line_dir``, fires only when the draw runs along an axis (within
    ``axis_deg``), the way the red/green/blue axis line lights up. Under
    an explicit directional lock, ``line_dir`` supplies that locked direction
    instead. For every corner (and midpoint) it snaps to the fixed foot of that
    point on the draw line, pinning one spot instead of sliding or scattering.

    Corners → green 'from point' with an axis-coloured guide; midpoints → cyan.

    With ``hovered_refs`` (the arrow-key lock) the cursor may also sit on the
    REFERENCE itself — a corner or midpoint, or any point of an edge — far
    from the draw line, and the snap lands on that reference's foot. That is
    how the lock is used: Tape from the wall's bottom edge, ↑, hover
    the window's corner, and the guide takes the window's height (Rafael,
    04:20: «cuando pulso la flechita para subir no me hace el snap»).

    ``batch`` (:class:`core.snap_batch.EdgeBatch` of ``scene.edges``) keeps
    out the references and edges the engine rules out."""
    if start_point is None or draw_dir.length() < 1e-6:
        return None
    if line_dir is not None:
        if line_dir.length() < 1e-6:
            return None
        adir = QVector3D(line_dir).normalized()
    else:
        u = draw_dir.normalized()
        # The draw must be along an axis; orient that axis along the draw direction.
        adir = None
        cos_axis = math.cos(math.radians(axis_deg))
        for a in _AXIS_VECTORS.values():
            dp = QVector3D.dotProduct(u, a)
            if abs(dp) >= cos_axis:
                adir = a if dp > 0 else -a
                break
        if adir is None:
            return None  # diagonal draw — no clean 'from point'

    refs = []
    if extra_point is not None:
        refs.append((extra_point, "from_point", COLOR_ENDPOINT))
    kept = (batch.feet_near(batch.refs(midpoints), start_point, adir, cx, cy,
                            threshold_px, hovered_refs)
            if batch is not None else None)
    if kept is not None:
        # Only the references whose foot (or, under a lock, themselves) may
        # be in reach, in the order the walk below lists them.
        per = 3 if midpoints else 2
        for j in kept:
            i, slot = divmod(j, per)
            edge = batch.edges[i]
            if getattr(edge, "figure", False):
                continue
            if slot == 0:
                refs.append((edge.a, "from_point", COLOR_ENDPOINT))
            elif slot == 1:
                refs.append((edge.b, "from_point", COLOR_ENDPOINT))
            else:
                refs.append(((edge.a + edge.b) * 0.5, "midpoint",
                             COLOR_MIDPOINT))
    for edge in (scene.edges if kept is None else ()):
        if getattr(edge, "figure", False):
            # A face-me figure is scenery, not drawing: its feet snap when you
            # point at them, but no line of the drawing lines up with it
            # (Rafael, revision 4, 04:08: the scale figure pulled «from
            # point» guides metres away from the roof he was drawing).
            continue
        refs.append((edge.a, "from_point", COLOR_ENDPOINT))
        refs.append((edge.b, "from_point", COLOR_ENDPOINT))
        if midpoints:
            refs.append(((edge.a + edge.b) * 0.5, "midpoint", COLOR_MIDPOINT))
    # The world origin is a reference like any corner. It is a named snap of
    # its own (rule 6) but lives in no edge, so under an axis lock — which
    # returns from this function and never reaches rule 6 — it existed only
    # when a piece of geometry happened to touch it. Measured with the red
    # axis locked and the cursor four pixels off each point: a corner gave
    # an exact foot, the origin gave the cursor's own projection, i.e.
    # nothing (issue #27, @pacaeiro).
    refs.append((QVector3D(0.0, 0.0, 0.0), "origin", COLOR_ORIGIN))

    if hovered_refs and edge_body:
        # The point of an edge under the cursor is a reference too (the
        # window's sill, not just its corners): the closest point of the
        # nearest edge, as a plain 'from point'. Corners and midpoints come
        # first — a sub-pixel miss on a corner must not hand the snap to
        # the edge's body a few millimetres away — so the edge point only
        # competes when no point reference is within reach.
        # The nearest visible edge within reach; the first in scene order
        # among equals. The edges in reach are ranked first and only then
        # asked «hidden?», nearest first, stopping at the first one seen:
        # asked in scene order, every closer-so-far edge cast its ray, 87
        # rays and ~110 ms on a Move frame in a group of the Plaza (19-11)
        # for the same answer.
        near = []
        for edge in _edges_near(scene, batch, cx, cy, threshold_px):
            pa, pb = world_to_pixel(edge.a), world_to_pixel(edge.b)
            if pa is None or pb is None:
                continue
            d, t = _closest_on_segment_2d((cx, cy), pa, pb)
            if d <= threshold_px:
                near.append((d, edge, t))
        near.sort(key=lambda c: c[0])        # stable: scene order on ties
        best_edge = None
        for d, edge, t in near:
            point = _on_edge_point(edge, t, project_onto_line)
            # Only an edge you can see: one hidden behind the model
            # lined up on screen with the cursor (#1085).
            if is_occluded is not None and is_occluded(point):
                continue
            best_edge = (d, point)
            break
        if best_edge is not None:
            refs.append((best_edge[1], "from_point", COLOR_ENDPOINT, True))

    best = None  # (dist, foot, ref, kind, color)
    for entry in refs:
        ref, kind, color = entry[0], entry[1], entry[2]
        if len(entry) > 3 and best is not None:
            continue                      # the edge body yields to any point
        s = QVector3D.dotProduct(ref - start_point, adir)
        if not hovered_refs and s <= 1e-6:
            continue  # at or behind the start along the draw
        # Under a lock (``hovered_refs``) the line runs BOTH ways and the
        # reference itself is a target, so no side is "behind" — and a
        # reference level with the start (s = 0) is worth showing: its foot
        # is the start, the guide says «level with it», and a click there
        # draws nothing. The side used to be decided by where the cursor
        # RAY met the lock line, which with the cursor ON a reference far
        # from the line is anywhere: measured with six dashes and five
        # cameras, each camera lost a different dash (issue #34,
        # @pacaeiro: «not all of them are detected… Origin not always
        # detected… if the position of the Origin is negative»).
        foot = start_point + adir * s
        if (foot - ref).length() < 1e-4:
            continue  # ref already on the draw line (collinear, not a crossing)
        qp = world_to_pixel(foot)
        if qp is None:
            continue
        d = math.hypot(qp[0] - cx, qp[1] - cy)
        if hovered_refs:
            rp = world_to_pixel(ref)
            if rp is not None:
                d_ref = math.hypot(rp[0] - cx, rp[1] - cy)
                # Pointing AT a reference counts only when it can be seen:
                # with Z locked from a box's top corner in an Iso view, the
                # hidden back edge's midpoint sat right above the corner on
                # screen, and the point went DOWN to its height while the
                # cursor went up (#1085). Its foot on the lock line still
                # counts the usual way.
                if d_ref < d and not (is_occluded is not None
                                      and is_occluded(ref)):
                    d = d_ref
        if d > threshold_px:
            continue
        if is_occluded is not None and is_occluded(foot):
            continue
        if best is None or d < best[0]:
            best = (d, foot, ref, kind, color)
    if best is None:
        return None
    _, foot, ref, kind, color = best
    # The guide runs perpendicular to the draw, from the corner to the foot —
    # coloured by its axis when it RUNS along one (red/green/blue), grey
    # when it does not: a guide across the axes painted blue read as «along
    # blue» (#711).
    guide_color = None
    if kind == "from_point":
        gdn = (foot - ref).normalized()
        gaxis = max(_AXIS_VECTORS,
                    key=lambda k: abs(QVector3D.dotProduct(gdn, _AXIS_VECTORS[k])))
        along = abs(QVector3D.dotProduct(gdn, _AXIS_VECTORS[gaxis]))
        guide_color = AXIS_COLORS[gaxis] if along > 0.999 else COLOR_EXTENSION
    return SnapResult(foot, kind, color, guide=(ref, foot),
                      guide_color=guide_color)


def _through_point_snap(
    start_point, through_point, draw_dir, project_onto_line, inference_deg,
) -> Optional[SnapResult]:
    """'Through point' inference ("A través del punto"): when the draw heads
    along the line from the start *through* an encouraged point, lock onto that
    line so the segment passes exactly through it. A magenta directional lock,
    like parallel/perpendicular but toward an arbitrary point."""
    if (
        start_point is None or through_point is None
        or project_onto_line is None or draw_dir.length() < 1e-6
    ):
        return None
    dirv = through_point - start_point
    if dirv.length() < 1e-6:
        return None
    dir_u = dirv.normalized()
    if abs(QVector3D.dotProduct(draw_dir.normalized(), dir_u)) < \
            math.cos(math.radians(inference_deg)):
        return None
    locked = project_onto_line(start_point, dir_u)
    return SnapResult(locked, "through_point", COLOR_REFERENCE,
                      guide=(through_point, locked))


def _perpendicular_face_snap(
    start_point, face_normal, draw_dir, project_onto_line, inference_deg,
) -> Optional[SnapResult]:
    """'Perpendicular to face' inference ("Perpendicular a la cara"): when the
    draw runs along an encouraged face's normal, lock to it so the line leaves
    the face square-on. Magenta directional lock."""
    if (
        start_point is None or face_normal is None
        or project_onto_line is None or draw_dir.length() < 1e-6
        or face_normal.length() < 1e-6
    ):
        return None
    n_u = face_normal.normalized()
    if abs(QVector3D.dotProduct(draw_dir.normalized(), n_u)) < \
            math.cos(math.radians(inference_deg)):
        return None
    locked = project_onto_line(start_point, n_u)
    return SnapResult(locked, "perp_face", COLOR_REFERENCE)


def _pair_meetings(edges):
    """``(e1, e2, point)`` for each pair of ``edges`` (in pair order) that
    ``segment_intersection`` finds meeting. Through the engine when it
    gives Python's very points (``_native_hits``): the first stroke of a
    Line inside the Plaza's 9 674-face group asked ~470 pairs, ~20 ms of
    Python (19-11); a pair whose arithmetic raises in Python is asked of
    Python, which raises there as before."""
    from core.topology import segment_intersection
    pairs = list(_pairs_that_may_meet(edges))
    mod, hypot = (_native_hits() if len(pairs) >= _HITS_NATIVE_MIN
                  else (None, None))
    if mod is None:
        for i, j in pairs:
            e1, e2 = edges[i], edges[j]
            hit = segment_intersection(e1.a, e1.b, e2.a, e2.b)
            if hit is not None:
                yield e1, e2, hit
        return
    import numpy as np
    from core.topology import _SPLIT_TOLERANCE
    ends = np.array([(e.a.x(), e.a.y(), e.a.z(), e.b.x(), e.b.y(), e.b.z())
                     for e in edges], dtype=np.float32).reshape(-1, 2, 3)
    ij = np.array(pairs, dtype=np.int64).reshape(-1, 2)
    status, pts = mod.segment_hits(ends, np.ascontiguousarray(ij[:, 0]),
                                   np.ascontiguousarray(ij[:, 1]),
                                   _SPLIT_TOLERANCE, hypot)
    if _HITS_SHADOW[0] > 0:
        # Still on trial: Python answers, and the engine's answers are
        # compared with it (see _native_hits).
        out = []
        same = True
        for k, (i, j) in enumerate(pairs):
            e1, e2 = edges[i], edges[j]
            hit = segment_intersection(e1.a, e1.b, e2.a, e2.b)
            if status[k] != 2 and not _same_hit(status[k], pts[k], hit):
                same = False
            if hit is not None:
                out.append((e1, e2, hit))
        _HITS_SHADOW[0] = _HITS_SHADOW[0] - len(pairs) if same else 0
        if not same:
            _set_hits_native((None, None))
        yield from out
        return
    for k in np.flatnonzero(status).tolist():
        e1, e2 = edges[pairs[k][0]], edges[pairs[k][1]]
        if status[k] == 1:
            x, y, z = pts[k].tolist()
            yield e1, e2, QVector3D(x, y, z)
        else:
            hit = segment_intersection(e1.a, e1.b, e2.a, e2.b)
            if hit is not None:
                yield e1, e2, hit


#: From this many pairs the intersection snap asks the engine.
_HITS_NATIVE_MIN = 8
#: (module, hypot) once the engine's pairs were found to be Python's, or
#: (None, None); unset until first asked.
_HITS_NATIVE = None
#: How many live pairs are still answered by Python and compared with the
#: engine before the engine answers alone (any difference: Python for good).
_HITS_SHADOW = [300]


def _set_hits_native(value):
    global _HITS_NATIVE
    _HITS_NATIVE = value


def _same_hit(status, pt, hit) -> bool:
    if hit is None:
        return status == 0
    return status == 1 and tuple(pt.tolist()) == (hit.x(), hit.y(), hit.z())


def _native_hits():
    """``(core._native module, its QVector3D hypot)`` when the engine's
    ``segment_hits`` may stand in for ``segment_intersection`` here, else
    ``(None, None)``. Checked once on a fixed sample — crossings, near
    misses, parallels, shared ends, zero length, guide lines of ±10 km,
    NaN and infinity: the sums are CPython's compensated ``sum`` and the
    powers its C library's ``pow``, which another build may round
    otherwise — and then on the first live pairs (``_HITS_SHADOW``), still
    answered by Python: the sample is kept small (~5 ms), as it runs on the
    first stroke."""
    if _HITS_NATIVE is not None:
        return _HITS_NATIVE
    from core import _native
    mod = _native.native
    if mod is None or not hasattr(mod, "segment_hits"):
        return None, None                 # not cached: the switch may change
    hypot = _native.qt_hypot()
    _set_hits_native((None, None))
    if hypot is None:
        return _HITS_NATIVE
    try:
        if _hits_match(mod, hypot, _hit_sample()):
            _set_hits_native((mod, hypot))
    except Exception:  # noqa: BLE001 — then Python
        pass
    return _HITS_NATIVE


def _hit_sample(seed=1458, n=400):
    """Segments (N, 2, 3) float32 and pairs for ``_hits_match``: ones that
    cross, near misses, parallels, shared ends, zero length, guide lines
    of ±10 km, and NaN and infinity."""
    import numpy as np
    rng = np.random.default_rng(seed)
    a = rng.normal(size=(n, 3)) * 10.0 ** rng.uniform(-2, 3, (n, 1))
    b = a + rng.normal(size=(n, 3)) * 10.0 ** rng.uniform(-5, 4, (n, 1))
    ends = np.stack([a, b], axis=1)
    m = n // 2
    # The second half crosses the first: through a point on it.
    on = a[:m] + (b[:m] - a[:m]) * rng.uniform(-0.01, 1.01, (m, 1))
    off = rng.normal(size=(m, 3)) * 10.0 ** rng.uniform(-6, -2, (m, 1))
    off[: m // 2] = 0.0
    d = rng.normal(size=(m, 3)) * 10.0 ** rng.uniform(-3, 4, (m, 1))
    t = rng.uniform(-1.2, 0.2, (m, 1))
    ends[m:, 0] = on + off + d * t
    ends[m:, 1] = on + off + d * (t + 1.0)
    ends[m:m + 20, :, :] = np.round(ends[m:m + 20] * 4) / 4   # on a lattice
    ends[m + 20:m + 40, 1] = ends[:20, 1] * 3 - ends[:20, 0] * 2  # parallel
    ends[m + 40:m + 60, 0] = ends[40:60, 1]               # shared ends
    ends[m + 60:m + 65, 1] = ends[m + 60:m + 65, 0]       # zero length
    ends[m + 65:m + 85] *= 1e4 / np.maximum(               # guide lines
        1.0, np.abs(ends[m + 65:m + 85]).max(axis=(1, 2), keepdims=True))
    ends[m + 85:m + 90, 0, 0] = (np.nan, np.inf, -np.inf, 1e38, -1e38)
    ends = ends.astype(np.float32)
    ii = np.arange(m, dtype=np.int64)
    pairs = np.stack([ii, ii + m], axis=1)
    extra = rng.integers(0, n, (100, 2))
    return ends, np.concatenate([pairs, extra]).astype(np.int64)


def _hits_match(mod, hypot, sample) -> bool:
    """Whether the engine's ``segment_hits`` is ``segment_intersection``
    on ``sample`` (ends, pairs), point for point."""
    import numpy as np
    from core.topology import _SPLIT_TOLERANCE, segment_intersection
    ends, pairs = sample
    status, pts = mod.segment_hits(ends, np.ascontiguousarray(pairs[:, 0]),
                                   np.ascontiguousarray(pairs[:, 1]),
                                   _SPLIT_TOLERANCE, hypot)
    rows = ends.tolist()
    for k, (i, j) in enumerate(pairs.tolist()):
        if status[k] == 2:
            continue                      # asked of Python anyway
        p = [QVector3D(*rows[i][0]), QVector3D(*rows[i][1]),
             QVector3D(*rows[j][0]), QVector3D(*rows[j][1])]
        try:
            want = segment_intersection(*p)
        except (OverflowError, ValueError, ZeroDivisionError):
            return False                  # Python raised, the engine did not
        if want is None:
            if status[k] != 0:
                return False
        elif status[k] != 1 or tuple(pts[k].tolist()) != (
                want.x(), want.y(), want.z()):
            return False
    return True


def _edges_near(scene, batch, cx, cy, r):
    """``scene.edges``, or — with ``batch`` (its
    :class:`core.snap_batch.EdgeBatch`) — those of them whose segment on
    screen may pass within ``r`` of ``(cx, cy)``, in order: the walks that
    turn down every other edge through ``_closest_on_segment_2d``."""
    if batch is None:
        return scene.edges
    edges = batch.edges
    return [edges[i] for i in batch.segments_near(cx, cy, r)]


def _pairs_that_may_meet(edges):
    """The pairs (i < j, in order) of ``edges`` whose boxes come close
    enough for ``segment_intersection`` to find a meeting: it accepts a
    point up to its tolerance past either end and a gap up to
    ``max(tol, 1e-7 * length)``, so each box grows by more than that.
    Pairs apart are never asked — 1128 pairs under the cursor on the plant
    of #158, most of them edges a metre away from each other."""
    n = len(edges)
    if n < 8:
        return ((i, j) for i in range(n) for j in range(i + 1, n))
    import numpy as np
    from core.topology import _SPLIT_TOLERANCE as tol
    ends = np.array([(e.a.x(), e.a.y(), e.a.z(), e.b.x(), e.b.y(), e.b.z())
                     for e in edges], dtype=np.float64).reshape(n, 2, 3)
    lo, hi = ends.min(axis=1), ends.max(axis=1)
    length = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1)
    grow = (2.5 * tol + 2e-7 * length
            + 1e-6 * np.abs(ends).max(axis=(1, 2)))[:, None]
    lo, hi = lo - grow, hi + grow
    apart = ((lo[:, None, :] > hi[None, :, :])
             | (lo[None, :, :] > hi[:, None, :])).any(axis=2)
    ii, jj = np.nonzero(np.triu(~apart, 1))
    return zip(ii.tolist(), jj.tolist())


def _intersection_snap(
    cx, cy, scene, world_to_pixel, et, is_occluded, are_occluded=None,
    candidate_world=None, batch=None,
) -> Optional[SnapResult]:
    """Green intersection point where two edges, guide lines or guide circles
    actually cross.

    Every other ``"intersection"`` in this module is *directional*: it only
    appears while a lock line is active (an axis lock, a perpendicular draw, an
    extension). Two construction guides crossing produce no such direction, so
    their meeting point was never offered — the cursor slid along whichever
    guide was nearest (``on_edge``). The X of two guides is the whole reason to
    draw them, so collect the targets whose screen span passes under the cursor
    and intersect them pairwise in 3-D (edge intersection, circle-circle and
    circle-segment for the guide circles).

    ``segment_intersection`` rejects parallel and *skew* pairs, so two edges
    that merely cross in projection do not light up a point that isn't there.
    Real model edges that cross are already split into a shared vertex by the
    topology pass (the endpoint snap wins first); this mainly catches the
    guides, which live outside the mesh, and any unsplit crossing."""

    # Only edges whose screen span passes under the cursor can contribute:
    # that keeps the pairwise test tiny and stops a far-away crossing (whose
    # pixel happens to land near the cursor by coincidence of depth) from
    # firing.
    near_edges = []
    for edge in _edges_near(scene, batch, cx, cy, et):
        if getattr(edge, "center", False):
            continue  # the degenerate pseudo-edge that carries a circle centre
        ab = edge.b - edge.a
        if QVector3D.dotProduct(ab, ab) < 1e-12:
            continue
        pa = world_to_pixel(edge.a)
        pb = world_to_pixel(edge.b)
        if pa is None or pb is None:
            continue
        d, _t = _closest_on_segment_2d((cx, cy), pa, pb)
        if d <= et:
            near_edges.append(edge)
    # Guide circles whose rim passes under the cursor.
    near_circles = []
    if candidate_world is not None:
        for circ in getattr(scene, "circles", ()):
            d, _rim = _closest_on_circle(
                circ, candidate_world, cx, cy, world_to_pixel, et)
            if d is not None:
                near_circles.append(circ)
    if not near_circles and len(near_edges) < 2:
        return None

    # The crossings under the cursor, in pair order; the nearest one in
    # sight wins (the first of equals). Occlusion is asked once a point,
    # nearest first, in batches (_first_visible): under the plant of #158
    # a cursor on a hidden corner had 56 crossings, each one a ray.
    found = []

    def _offer(hit, o1, o2):
        hp = world_to_pixel(hit)
        if hp is None:
            return
        dh = math.hypot(hp[0] - cx, hp[1] - cy)
        if dh <= et:
            found.append((dh, hit, o1, o2))

    for e1, e2, hit in _pair_meetings(near_edges):
        _offer(hit, e1, e2)
    for circ in near_circles:
        for e in near_edges:
            for p in _segment_circle_intersections(
                    e.a, e.b, circ.center, circ.radius, circ.normal):
                _offer(p, e, circ)
    for i in range(len(near_circles)):
        for j in range(i + 1, len(near_circles)):
            c1, c2 = near_circles[i], near_circles[j]
            for p in _circle_circle_intersections(
                    c1.center, c1.radius, c1.normal,
                    c2.center, c2.radius, c2.normal):
                _offer(p, c1, c2)
    if not found:
        return None
    found.sort(key=lambda f: f[0])
    first = {}
    for k, f in enumerate(found):
        first.setdefault((f[1].x(), f[1].y(), f[1].z()), k)
    order = sorted(first.values())
    k = _first_visible([found[i][1] for i in order], is_occluded,
                       are_occluded)
    if k is None:
        return None
    best = found[order[k]]
    hit = best[1]
    corners = [c for c in (getattr(best[2], "a", None),
                           getattr(best[2], "b", None),
                           getattr(best[3], "a", None),
                           getattr(best[3], "b", None))
               if c is not None]
    if any((hit - c).lengthSquared() < 1e-12 for c in corners):
        # Two edges meeting at a shared corner «intersect» there, and
        # between the endpoint rule's radius and this one the corner came
        # back labelled Intersection. Same point, so it keeps the snap —
        # under its true name (#357, @kellytait).
        return SnapResult(hit, "endpoint", COLOR_ENDPOINT)
    return SnapResult(hit, "intersection", COLOR_ENDPOINT)


def _edge_face_snap(
    cx, cy, scene, world_to_pixel, et, is_occluded, outline
) -> Optional[SnapResult]:
    """Green intersection where an edge — a guide line, a loose line, a
    facet of an arc or circle — pierces the face under the cursor.

    ``_intersection_snap`` only pairs edges with edges and
    ``face_crossing`` only faces with faces, so a line through a face
    offered nothing. ``outline`` is ``(outer, holes, context)``: the face's
    loops in world space. The crossing counts only INSIDE the face (outer
    loop, outside every hole), on the edge's own span, and under the cursor.
    An edge lying in the face's plane has no single crossing and is skipped."""
    from core.topology import _point_inside_2d
    from core.triangulate import plane_axes
    outer, holes, context = outline
    if len(outer) < 3:
        return None
    nx = ny = nz = 0.0
    for i in range(len(outer)):
        a, b = outer[i], outer[(i + 1) % len(outer)]
        nx += (a.y() - b.y()) * (a.z() + b.z())
        ny += (a.z() - b.z()) * (a.x() + b.x())
        nz += (a.x() - b.x()) * (a.y() + b.y())
    n = QVector3D(nx, ny, nz)
    if n.length() < 1e-12:
        return None
    n = n.normalized()
    origin = outer[0]
    u, w = plane_axes(n)

    def proj(p):
        rel = p - origin
        return (QVector3D.dotProduct(rel, u), QVector3D.dotProduct(rel, w))

    outer2 = [proj(p) for p in outer]
    holes2 = [[proj(p) for p in h] for h in holes if len(h) >= 3]

    found = []
    for edge in scene.edges:
        if getattr(edge, "center", False):
            continue
        ab = edge.b - edge.a
        if QVector3D.dotProduct(ab, ab) < 1e-12:
            continue
        den = QVector3D.dotProduct(n, ab)
        if abs(den) < 1e-9 * ab.length():
            continue                      # parallel / in the plane
        t = QVector3D.dotProduct(n, origin - edge.a) / den
        # Strictly inside the span: an edge that merely ENDS on the face (a
        # wall rising from a slab) has an endpoint there, with its own radius.
        margin = 1e-4 / ab.length()
        if t <= margin or t >= 1.0 - margin:
            continue                      # stops short of the plane, or on it
        hit = edge.a + ab * t
        hp = world_to_pixel(hit)
        if hp is None:
            continue
        dh = math.hypot(hp[0] - cx, hp[1] - cy)
        if dh > et:
            continue
        pt = proj(hit)
        if not _point_inside_2d(pt, outer2):
            continue
        if any(_point_inside_2d(pt, h) for h in holes2):
            continue
        found.append((dh, hit))
    found.sort(key=lambda f: f[0])
    for _dh, hit in found:
        if is_occluded is None or not is_occluded(hit):
            return SnapResult(hit, "intersection", COLOR_ENDPOINT,
                              context=context)
    return None


def _lock_reference_snap(
    start_point, line_dir, world_to_pixel, hover_edge, hover_plane,
) -> Optional[SnapResult]:
    """The «constrained on line / plane» snap under a direction lock (arrow,
    Shift or reference lock): with the cursor ON an edge or a face, the point
    where the lock line meets that edge's INFINITE line
    (``intersection_edge``) or that face's PLANE (``intersection_face``) is
    offered automatically - the cursor need not be anywhere near it. The
    dotted guide runs from the edge's near end (or from the cursor, for a
    face) to the point. An edge wins over a face. ``hover_plane`` is
    ``(point, normal, ref)``; skew and parallel cases offer nothing."""
    if hover_edge is not None:
        a, b = hover_edge.a, hover_edge.b
        v = b - a
        if v.lengthSquared() > 1e-12:
            w0 = start_point - a
            bb = QVector3D.dotProduct(line_dir, v)
            cc = QVector3D.dotProduct(v, v)
            dd = QVector3D.dotProduct(line_dir, w0)
            ee = QVector3D.dotProduct(v, w0)
            uu = QVector3D.dotProduct(line_dir, line_dir)
            den = cc * uu - bb * bb
            if abs(den) > 1e-9 * cc * uu:
                s = (bb * ee - cc * dd) / den
                t = (ee * uu - bb * dd) / den
                on_line = start_point + line_dir * s
                on_edge = a + v * t
                if ((on_line - on_edge).length() <= 1e-3
                        and world_to_pixel(on_edge) is not None):
                    # Beyond an end of the edge that stretch is the dotted
                    # extension; inside it, the crossing rule answered.
                    near_end = a if t < 0.5 else b
                    return SnapResult(on_edge, "intersection_edge",
                                      COLOR_LOCK_INTERSECT,
                                      guide=(near_end, on_edge),
                                      guide_color=COLOR_EXTENSION)
    if hover_plane is not None:
        p0, n, ref = hover_plane
        den = QVector3D.dotProduct(n, line_dir)
        if abs(den) > 1e-6:
            s = QVector3D.dotProduct(n, p0 - start_point) / den
            hit = start_point + line_dir * s
            if world_to_pixel(hit) is not None:
                return SnapResult(hit, "intersection_face",
                                  COLOR_LOCK_INTERSECT, guide=(ref, hit),
                                  guide_color=COLOR_EXTENSION)
    return None


def _lock_line_snaps(
    scene, start_point, line_dir, cx, cy, world_to_pixel, threshold_px,
    is_occluded, acquired_point, chain_first_point=None,
    project_onto_line=None, hover_edge=None, hover_plane=None,
) -> Optional[SnapResult]:
    """What a directional lock still lets you fetch, in order: the chain's
    own first point (closing), a vertex sitting ON the lock line, the
    crossing of the lock line with another edge, and a corner, midpoint or
    origin — hovered, or projected onto the line. Issue #27 gave these to
    the arrow lock, #31 to the Shift lock, and #34 found the third lock —
    Shift held over a soft axis cue, when the press had nothing to capture
    — with none of them: «release Shift to reposition the camera and
    reactivate it: half of the Snap points are not detected». One body
    now, three callers. ``line_dir`` must already point at the cursor."""
    # The chain's own first point closes the polyline, lock or no lock.
    # Without this the lock TRAPS you in the chain: the rule returns
    # before the close rule is ever reached, so the click that should
    # have closed the figure came back as a plain lock and the Line tool
    # went on chaining (Marco, 2026-09-18: «se cerró la figura … sigue
    # apareciendo el eje X bloqueado» — it LOOKED closed). Only when the
    # point really is on the lock line, so closing never quietly breaks
    # the lock the user asked for.
    if chain_first_point is not None and _vertex_on_line(
            chain_first_point, start_point, line_dir):
        fp_px = world_to_pixel(chain_first_point)
        if fp_px is not None and math.hypot(
                fp_px[0] - cx, fp_px[1] - cy) <= threshold_px:
            return SnapResult(QVector3D(chain_first_point), "close", COLOR_CLOSE)
    # A vertex that sits on the lock line → endpoint snap, so you can land
    # exactly on a corner without leaving the lock.
    for edge in scene.edges:
        for vertex in (edge.a, edge.b):
            if not _vertex_on_line(vertex, start_point, line_dir):
                continue
            vp = world_to_pixel(vertex)
            if vp is None:
                continue
            if math.hypot(vp[0] - cx, vp[1] - cy) <= threshold_px:
                return SnapResult(vertex, "endpoint", COLOR_ENDPOINT)
    # Where the lock line crosses another edge → intersection (green
    # point), so a locked line landing on a crossing wall offers the exact
    # junction without breaking the lock.
    best_hit: Optional[tuple[float, QVector3D]] = None
    for edge in scene.edges:
        hit = _line_segment_intersection(start_point, line_dir, edge.a, edge.b)
        if hit is None:
            continue
        hp = world_to_pixel(hit)
        if hp is None:
            continue
        dh = math.hypot(hp[0] - cx, hp[1] - cy)
        if dh > threshold_px:
            continue
        if is_occluded is not None and is_occluded(hit):
            continue
        if best_hit is None or dh < best_hit[0]:
            best_hit = (dh, hit)
    if best_hit is not None:
        return SnapResult(best_hit[1], "intersection", COLOR_ENDPOINT,
                          guide=(start_point, best_hit[1]))
    # 'From point' along the lock line: line up with a corner (green) or
    # midpoint (cyan) projected onto the locked axis — or hover it.
    # The cursor ON an edge: its meeting with the lock line is the answer
    # (the «constrained on line» snap), so the edge's body must not offer
    # an arbitrary 'from point' instead; corners and midpoints still do.
    edge_hit = (_lock_reference_snap(start_point, line_dir, world_to_pixel,
                                     hover_edge, None)
                if hover_edge is not None else None)
    hit = _from_point_snap(
        scene, start_point, line_dir, cx, cy, world_to_pixel,
        threshold_px, is_occluded, extra_point=acquired_point,
        hovered_refs=True, line_dir=line_dir,
        project_onto_line=project_onto_line,
        edge_body=edge_hit is None,
    )
    if hit is not None:
        return hit
    if edge_hit is not None:
        return edge_hit
    # Nothing better: the cursor over a face constrains the lock line to
    # that plane.
    return _lock_reference_snap(start_point, line_dir, world_to_pixel,
                                None, hover_plane)


#: Two point candidates closer than this on screen are a tie, and the tie
#: goes to the drawing context (see ``_resolve`` in :func:`compute_snap`).
_TIE_PX = 0.5


def _first_visible(points, is_occluded, are_occluded=None):
    """Index of the first of ``points`` that is not occluded, or ``None``.

    The first is asked alone (it is usually the answer); past it the rest go
    in batches of 8, 16, 32… through ``are_occluded`` when there is one, as
    ``compute_snap``'s ``_resolve`` asks its candidates: a dense model hides
    dozens behind the first wall, and one ray each was the hover's cost."""
    if not points:
        return None
    if is_occluded is None:
        return 0
    if are_occluded is None:
        return next((i for i, p in enumerate(points) if not is_occluded(p)),
                    None)
    if not is_occluded(points[0]):
        return 0
    k, size = 1, 8
    while k < len(points):
        batch = points[k:k + size]
        for j, h in enumerate(are_occluded(batch)):
            if not h:
                return k + j
        k += size
        size *= 2
    return None


def _closest_on_circle(circ, candidate_world, cx, cy, world_to_pixel, et):
    """The nearest point on a guide circle's rim to the cursor, as
    ``(screen_distance_px, world_point)`` when within ``et``, else
    ``(None, None)``.

    The circle is analytic: the candidate is projected onto the circle's
    plane and then radially onto the rim, so the snap is exact, not a
    polygon's vertex.
    """
    c = circ.center
    n = circ.normal
    r = float(circ.radius)
    if r <= 0.0:
        return None, None
    proj = candidate_world - n * QVector3D.dotProduct(candidate_world - c, n)
    v = proj - c
    if v.length() < 1e-9:
        # On the circle's axis every rim point is equally near: pick the
        # circle's own x-axis as a stable representative.
        from core.axes import plane_axes
        u, _w = plane_axes(n)
        v = u * r
    rim = c + v.normalized() * r
    px = world_to_pixel(rim)
    if px is None:
        return None, None
    d = math.hypot(px[0] - cx, px[1] - cy)
    return (d, rim) if d <= et else (None, None)


def _circle_circle_intersections(c1, r1, n1, c2, r2, n2):
    """The points where two circles meet: a list of 0, 1 or 2 ``QVector3D``.

    The circles must be coplanar (parallel normals, same plane); otherwise
    they do not meet in a point. Exact — no polygon vertices involved.
    """
    if r1 <= 0.0 or r2 <= 0.0:
        return []
    if abs(abs(QVector3D.dotProduct(n1, n2)) - 1.0) > 1e-6:
        return []                    # not coplanar
    d = c2 - c1
    dist = d.length()
    if dist < 1e-12:
        return []                    # concentric: no two points to offer
    if abs(QVector3D.dotProduct(d, n1)) > 1e-6 * max(1.0, dist):
        return []                    # parallel planes, offset apart
    dd = d / dist
    a = (dist * dist + r1 * r1 - r2 * r2) / (2.0 * dist)
    h2 = r1 * r1 - a * a
    if h2 < -1e-12:
        return []                    # separate, or one inside the other
    h = math.sqrt(max(h2, 0.0))
    mid = c1 + dd * a
    perp = QVector3D.crossProduct(n1, dd)
    if h < 1e-9:
        return [mid]                 # tangent
    return [mid + perp * h, mid - perp * h]


def _segment_circle_intersections(a, b, c, r, n):
    """Where a finite segment ``a→b`` meets a circle (centre ``c``, radius
    ``r``, unit normal ``n``): 0, 1 or 2 points, clamped to the segment."""
    if r <= 0.0:
        return []
    ab = b - a
    lab2 = QVector3D.dotProduct(ab, ab)
    if lab2 < 1e-12:
        return []
    denom = QVector3D.dotProduct(ab, n)
    if abs(denom) > 1e-9 * math.sqrt(lab2):
        # The segment's line pierces the circle's plane once.
        t = QVector3D.dotProduct(c - a, n) / denom
        if t < 0.0 or t > 1.0:
            return []
        p = a + ab * t
        return [p] if abs((p - c).length() - r) < 1e-6 else []
    # The segment lies in (or parallel to) the circle's plane.
    if abs(QVector3D.dotProduct(c - a, n)) > 1e-6:
        return []                    # parallel, not in the plane
    f = a - c
    dd = QVector3D.dotProduct(ab, ab)
    df = QVector3D.dotProduct(ab, f)
    ff = QVector3D.dotProduct(f, f)
    disc = df * df - dd * (ff - r * r)
    if disc < 0.0:
        return []
    sq = math.sqrt(max(disc, 0.0))
    out = []
    for t in ((-df - sq) / dd, (-df + sq) / dd):
        if 0.0 <= t <= 1.0:
            p = a + ab * t
            if not out or (p - out[-1]).length() > 1e-6:
                out.append(p)
    return out


def _circle_quadrants(c, r, n):
    """The four cardinal points of a circle (centre ``c``, radius ``r``,
    plane normal ``n``): N/E/S/W in the circle's own basis."""
    if r <= 0.0:
        return []
    from core.axes import plane_axes
    u, v = plane_axes(n)
    return [c + u * r, c - u * r, c + v * r, c - v * r]


def _circle_tangent_points(c, r, n, p):
    """The tangent points on a circle from an external point ``p`` (projected
    onto the circle's plane): 0 (inside), 1 (on the rim) or 2 points."""
    if r <= 0.0:
        return []
    proj = p - n * QVector3D.dotProduct(p - c, n)
    dvec = proj - c
    d = dvec.length()
    if d < r:
        return []                     # inside: no real tangent
    if d <= r:
        return [QVector3D(proj)]      # on the rim: the point itself
    dd = dvec / d
    w = QVector3D.crossProduct(n, dd)  # unit, in the plane, ⊥ dd
    cos_b = r / d
    sin_b = math.sqrt(1.0 - cos_b * cos_b)
    return [c + (dd * cos_b + w * sin_b) * r,
            c + (dd * cos_b - w * sin_b) * r]


def compute_snap(
    candidate_world: QVector3D,
    candidate_pixel: tuple[float, float],
    scene,
    world_to_pixel: Callable[[QVector3D], Optional[tuple[float, float]]],
    threshold_px: float,
    project_onto_line: Optional[ProjectOntoLine] = None,
    chain_first_point: Optional[QVector3D] = None,
    start_point: Optional[QVector3D] = None,
    axis_lock: Optional[str] = None,
    shift_held: bool = False,
    reference_edge=None,
    reference_mode: Optional[str] = None,
    inference_angle_deg: float = 3.0,
    screen_axis_px: Optional[float] = None,
    is_occluded: Optional[Callable[[QVector3D], bool]] = None,
    are_occluded: Optional[Callable[[list], list]] = None,
    face_under_cursor: bool = False,
    edge_threshold_px: Optional[float] = None,
    magnetic_axis_deg: Optional[float] = None,
    acquired_edge=None,
    acquired_point=None,
    acquired_face_normal=None,
    acquired_points=None,
    shift_lock_dir=None,
    shift_lock_color=None,
    shift_lock_ref=None,
    linear_mode: str = "all",
    diagonal_span: bool = False,
    work_plane_normal: Optional[QVector3D] = None,
    radial_arm: bool = False,
    axis_in_plane: bool = False,
    free_3d: bool = False,
    sticky_axis: Optional[str] = None,
    dwell_axis_lock: bool = False,
    hover_lock_edge=None,
    hover_lock_plane: Optional[tuple] = None,
    face_crossing: Optional[Callable[[], Optional[tuple]]] = None,
    face_outline: Optional[Callable[[], Optional[tuple]]] = None,
    face_centers: Optional[list] = None,
    face_context: Optional[str] = None,
    disabled_kinds=None,
) -> SnapResult:
    # Linear-inference toggle (Alt): "all" = every inference, "off" =
    # point snaps only, "parallel_perp" = keep only parallel/perpendicular. The
    # explicit locks (arrow keys, Down-arrow reference) always work regardless.
    allow_axis = linear_mode == "all"          # axis / from-point / extension
    # The point inferences switched off in Tools ▸ Inferences (#1410): such
    # a candidate is never offered, so the next one in line wins — the edge
    # under an endpoint that is off still gives «On edge».
    off = frozenset(disabled_kinds or ())
    allow_parperp = linear_mode != "off"       # parallel / perpendicular
    # A protractor ARM (Rotate, Protractor) is a direction from the centre,
    # not a line being drawn: 'through point', 'extension' and 'from point'
    # are line-drawing inferences. On an arm they only fought the axis
    # magnet — a diameter 1.7° off X held the arm on its own direction
    # through the reference just clicked, and a chord of the next circle
    # turned the angle with the cursor's distance (issue #140, @pacaeiro).
    line_inferences = allow_axis and not radial_arm
    # On a face, the LINE inferences stay ON that face: rule 5 (extension)
    # and rule 8d ('level with a point across the face'). A line is drawn in
    # ONE plane, and the face under the cursor is the one the badge names —
    # an inference that answered off it left the point, the plane and the
    # readout describing three different things (#545, @pacaeiro). The point
    # inferences (endpoint, midpoint, on-edge, origin) are deliberately NOT
    # constrained: a vertex is a vertex, and the shape re-plans onto it (see
    # ``PlaneLock.snapped_plane``).
    on_plane = work_plane_normal if face_under_cursor else None
    # A point acquired where the operation STARTED adds nothing: every line
    # through the start along an axis is the axis inference itself. Left in,
    # its derived «From point» outranked the axis cue it derives from, so
    # dragging an edge along red read «From point» all the way and even
    # nudged the point off the cursor (#368, @pacaeiro — the family where a
    # derived inference must never beat what it comes from). It still counts
    # as one of TWO acquired points: their crossing is a real inference.
    if (acquired_point is not None and start_point is not None
            and (acquired_point - start_point).lengthSquared() < 1e-12):
        acquired_point = None

    # A rectangle's second click is its OPPOSITE corner: the span from the
    # start to the cursor is a DIAGONAL, not a line being drawn (#389,
    # @jonson7777: «snaps to some purpel line and turns it into a line»). A
    # thin rectangle's diagonal runs a fraction of a degree off an axis, and
    # every rule that reads start→cursor as a line's direction — the axis,
    # perpendicular, parallel, through point, extension, 'from point' along
    # the draw — held the far corner on a line through the first one: width
    # zero. Per side those inferences have nothing to do, because the sides
    # run along the drawing plane's own axes by construction. What a side
    # CAN take from the model is its length, lined up with a point — the
    # far corner level with a visited corner (8d, 8e) — and those rules
    # start at the cursor, so they stay, as do the point snaps. The
    # explicit locks (arrows, Down, a captured Shift) keep ``start_point``.
    line_start = None if diagonal_span else start_point
    if diagonal_span and start_point is not None and acquired_points:
        # The first corner, encouraged on the way to clicking it, would cross
        # its own axis lines with another point's: a corner on its own row.
        acquired_points = [p for p in acquired_points if p is not None
                           and (p - start_point).lengthSquared() >= 1e-12]

    # The axis that has taken command of the drag, settled once here and used
    # twice below: it silences the DERIVED linear inferences (rules 4b, 5, 5b,
    # 5c, 7, 8b, 8c, 8d) so nothing can steal the point off the line, and rule 9
    # returns it as the lock. The POINT inferences are deliberately NOT silenced
    # - the endpoint/close snaps, 'through point' and the origin still outrank
        # it, because fetching a vertex with the mouse is the one thing that must
    # keep winning (issue #140 pins 'through point' above the magnet on the Line
    # tool). Explicit locks always have the last word. See
    # :func:`_engaged_axis`.
    axis_engaged = None
    if allow_axis and project_onto_line is not None:
        axis_engaged = _engaged_axis(
            line_start, candidate_world, candidate_pixel, world_to_pixel,
            project_onto_line, magnetic_axis_deg, screen_axis_px,
            work_plane_normal, axis_in_plane,
        )
        if axis_in_plane:
            # A shape that lives in ONE plane can only be magnetised along
            # the axes that plane HOLDS. An axis it cannot hold would carry
            # the point off the plane, and a circle's rim — measured IN the
            # plane — collapses to nothing while the badge still reads «On
            # face» (#545, @pacaeiro: «em determinadas faces o círculo já
            # não segue a posição do rato, fica a metade ou menos ainda»).
            # Over an axis-aligned face the plane holds two world axes and
            # the magnet keeps working; over a sloped one it holds none of
            # them and the cursor's own point on the face stands.
            axis_engaged = _axis_in_plane(axis_engaged, work_plane_normal)
        if (axis_engaged is None and sticky_axis is not None
                and line_start is not None):
            # Sticky axis: the magnet engaged ``sticky_axis`` on an earlier
            # hover. Hold it while the draw keeps heading along that axis, so
            # a line started along X stays on X in perspective even as the
            # hand drifts (issue #1095). A deliberate diagonal breaks out once
            # it turns past ``_STICKY_AXIS_RELEASE_DEG``.
            if _still_along_axis(sticky_axis, line_start, candidate_world,
                                 _STICKY_AXIS_RELEASE_DEG):
                axis_engaged = sticky_axis

    # 0.5 Axis lock BEFORE the first click (issue #1095): with no start point
    #     yet, an arrow key constrains the first click to the encouraged
    #     point's own axis line, so a line starts 'level with' the dwell. The
    #     point snaps a lock normally offers stay available on that line.
    if (dwell_axis_lock and axis_lock and start_point is None
            and acquired_point is not None and project_onto_line is not None):
        axis_dir = _AXIS_VECTORS[axis_lock]
        cx, cy = candidate_pixel
        hit = _lock_line_snaps(
            scene, acquired_point, axis_dir, cx, cy, world_to_pixel,
            threshold_px, is_occluded, acquired_point, chain_first_point,
            project_onto_line, hover_lock_edge, hover_lock_plane,
        )
        guide = (QVector3D(acquired_point),
                 project_onto_line(acquired_point, _AXIS_VECTORS[axis_lock]))
        guide_color = AXIS_COLORS[axis_lock]
        if hit is not None:
            hit.lock_color = AXIS_COLORS[axis_lock]
            if hit.guide is None:
                hit.guide = guide
                hit.guide_color = guide_color
            return hit
        locked = project_onto_line(acquired_point, axis_dir)
        return SnapResult(locked, "axis", AXIS_COLORS[axis_lock], axis=axis_lock,
                          guide=guide, guide_color=guide_color)

    # 1. Explicit axis lock (arrow keys). Use the viewport's camera-aware
    #    projection so locks to Z (vertical) actually move along Z. Existing
    #    vertices that fall on the lock line still get an endpoint snap, so
    #    you can land exactly on them without leaving the lock.
    if axis_lock and start_point is not None and project_onto_line is not None:
        axis_dir = _AXIS_VECTORS[axis_lock]
        locked = project_onto_line(start_point, axis_dir)
        cx, cy = candidate_pixel
        # A lock line runs BOTH ways from the start, so point it at the
        # cursor. 'From point' below drops any reference behind the draw
        # direction — sound when the draw direction IS the cursor, but here
        # the axis was handed over as its positive vector whichever way the
        # user was going, so HALF THE AXIS offered nothing: the same corner,
        # the same lock, snapped when approached from the left and not from
        # the right (measured 2026-09-17; issue #27, @pacaeiro: «almost none
        # of them are detected»). The two rules above work on the infinite
        # line and do not care about the sign.
        if QVector3D.dotProduct(locked - start_point, axis_dir) < 0:
            axis_dir = -axis_dir
        # 1a–1d: closing, a vertex on the line, a crossing, 'from point'
        #        (``_lock_line_snaps``; issues #27, #34).
        hit = _lock_line_snaps(
            scene, start_point, axis_dir, cx, cy, world_to_pixel,
            threshold_px, is_occluded, acquired_point, chain_first_point,
            project_onto_line, hover_lock_edge, hover_lock_plane,
        )
        # A hard lock also keeps the 'level with' reference to an encouraged
        # point visible: its dashed axis line, so the cursor can go fetch
        # another point on the locked axis without losing the reference
        # (issue #1095).
        guide = guide_color = None
        if acquired_point is not None:
            guide = (QVector3D(acquired_point),
                     project_onto_line(acquired_point, _AXIS_VECTORS[axis_lock]))
            guide_color = AXIS_COLORS[axis_lock]
        if hit is not None:
            hit.lock_color = AXIS_COLORS[axis_lock]
            if hit.guide is None and guide is not None:
                hit.guide = guide
                hit.guide_color = guide_color
            return hit
        return SnapResult(locked, "axis", AXIS_COLORS[axis_lock], axis=axis_lock,
                          guide=guide, guide_color=guide_color)

    # 1.4 Shift lock BEFORE the first click (issue #1095): the lock was captured
    #     from a 'from point' reference, so it anchors on that point's own axis
    #     line until the line starts. The point snaps a lock normally offers
    #     stay available on that line.
    if (shift_lock_dir is not None and shift_lock_ref is not None
            and start_point is None and project_onto_line is not None):
        ref_pt, ref_axis = shift_lock_ref
        if ref_axis in _AXIS_VECTORS:
            axis_dir = _AXIS_VECTORS[ref_axis]
            cx, cy = candidate_pixel
            hit = _lock_line_snaps(
                scene, ref_pt, axis_dir, cx, cy, world_to_pixel,
                threshold_px, is_occluded, ref_pt, chain_first_point,
                project_onto_line, hover_lock_edge, hover_lock_plane,
            )
            color = shift_lock_color if shift_lock_color is not None else COLOR_REFERENCE
            guide = (QVector3D(ref_pt), project_onto_line(ref_pt, axis_dir))
            guide_color = AXIS_COLORS[ref_axis]
            if hit is not None:
                hit.lock_color = color
                if hit.guide is None:
                    hit.guide = guide
                    hit.guide_color = guide_color
                return hit
            locked = project_onto_line(ref_pt, axis_dir)
            return SnapResult(locked, "reference", color,
                              guide=guide, guide_color=guide_color)

    # 1.5 Sticky inference lock (Shift captured an active inference): hold that
    #     direction regardless of cursor, the way Shift classically locks whatever
    #     inference was showing. Vertices on the lock line still snap so you can
    #     land exactly on a corner without leaving the lock.
    if (
        shift_lock_dir is not None
        and start_point is not None
        and project_onto_line is not None
    ):
        cx, cy = candidate_pixel
        lock_dir = QVector3D(shift_lock_dir)
        locked = project_onto_line(start_point, lock_dir)
        # The lock line runs BOTH ways from the start: point it at the cursor,
        # exactly as rule 1 does since issue #27, or half of it offers nothing.
        if QVector3D.dotProduct(locked - start_point, lock_dir) < 0:
            lock_dir = -lock_dir
        # Everything rule 1 gained in issue #27 and this one never did.
        # @pacaeiro on 0.4.4: «when I get an Axis and locked it with Shift, I
        # do not have any Snaps… P.S. If I use hard lock (arrows) I have the
        # Snaps working». He is right, and he also says why it matters: Shift
        # is the lock you use precisely to go and fetch a point from another
        # object. Held to a direction with no points to fetch, it is half a
        # tool. Same sub-rules, same order (``_lock_line_snaps``).
        hit = _lock_line_snaps(
            scene, start_point, lock_dir, cx, cy, world_to_pixel,
            threshold_px, is_occluded, acquired_point, chain_first_point,
            project_onto_line, hover_lock_edge, hover_lock_plane,
        )
        color = shift_lock_color if shift_lock_color is not None else COLOR_REFERENCE
        # A lock captured from a 'from point' keeps its dashed, axis-coloured
        # guide (the dwell point's own axis line) while the cursor is free to
        # fetch another point on the locked line (issue #1095).
        guide = guide_color = None
        if shift_lock_ref is not None:
            ref_pt, ref_axis = shift_lock_ref
            if ref_axis in _AXIS_VECTORS:
                guide = (QVector3D(ref_pt),
                         project_onto_line(ref_pt, _AXIS_VECTORS[ref_axis]))
                guide_color = AXIS_COLORS[ref_axis]
        if hit is not None:
            hit.lock_color = color
            if hit.guide is None and guide is not None:
                hit.guide = guide
                hit.guide_color = guide_color
            return hit
        return SnapResult(locked, "reference", color,
                          guide=guide, guide_color=guide_color)

    # 2. Reference edge lock (Down arrow + edge under cursor).
    if (
        reference_edge is not None
        and reference_mode
        and start_point is not None
        and project_onto_line is not None
    ):
        direction = _direction_from_edge(reference_edge, reference_mode,
                                         work_plane_normal)
        if direction is not None:
            locked = project_onto_line(start_point, direction)
            if QVector3D.dotProduct(locked - start_point, direction) < 0:
                direction = -direction
            hit = _lock_line_snaps(
                scene, start_point, direction, candidate_pixel[0],
                candidate_pixel[1], world_to_pixel, threshold_px,
                is_occluded, acquired_point, chain_first_point,
                project_onto_line, hover_lock_edge, hover_lock_plane,
            )
            if hit is not None:
                hit.lock_color = COLOR_REFERENCE
                return hit
            return SnapResult(locked, "reference", COLOR_REFERENCE)

    # 3. Shift held + auto axis inference → lock to that axis. This is the
    #    lock you get when the Shift press found nothing to capture (after
    #    orbiting away, say) and the cursor then lines up with an axis. It
    #    had NO snaps — the third such lock (issue #34, @pacaeiro: «release
    #    Shift to reposition the camera… reactivate the Shift, half of the
    #    Snap points are not detected»). Same sub-rules as the other two.
    if allow_axis and shift_held and line_start is not None and project_onto_line is not None:
        inferred = _detect_axis_alignment(
            line_start, candidate_world, inference_angle_deg
        )
        if inferred is not None:
            axis_dir = QVector3D(_AXIS_VECTORS[inferred])
            locked = project_onto_line(line_start, axis_dir)
            if QVector3D.dotProduct(locked - line_start, axis_dir) < 0:
                axis_dir = -axis_dir
            cx3, cy3 = candidate_pixel
            hit = _lock_line_snaps(
                scene, line_start, axis_dir, cx3, cy3, world_to_pixel,
                threshold_px, is_occluded, acquired_point, chain_first_point,
                project_onto_line, hover_lock_edge, hover_lock_plane,
            )
            if hit is not None:
                hit.lock_color = AXIS_COLORS[inferred]
                return hit
            return SnapResult(locked, "axis", AXIS_COLORS[inferred], axis=inferred)

    cx, cy = candidate_pixel
    et = edge_threshold_px if edge_threshold_px is not None else threshold_px
    best: Optional[tuple[float, QVector3D, str, tuple[float, float, float]]] = None

    # Candidates within the snap radius, resolved LAZILY: sorted by screen
    # distance and occlusion-tested in that order until the first visible
    # one. Testing every candidate up front cast a ray per point — dozens
    # per hover next to dense geometry (the plaza's pergola: 70 ms a move,
    # measured 2026-09-14) for the same answer the nearest visible gives.
    pending: list = []

    # The scene's edges as the engine reads them (core.snap_batch), made on
    # the first pass that walks them: each such pass then walks only the
    # edges it could keep. None without the engine.
    batch_box: list = []

    def edge_batch():
        if not batch_box:
            from core.snap_batch import EdgeBatch
            batch_box.append(EdgeBatch.of(scene.edges, world_to_pixel))
        return batch_box[0]

    def _consider(
        world: QVector3D,
        kind: str,
        color: tuple[float, float, float],
        occludable: bool = True,
        context: Optional[str] = None,
    ) -> None:
        if kind in off:
            return
        px = world_to_pixel(world)
        if px is None:
            return
        d = math.hypot(px[0] - cx, px[1] - cy)
        if d > threshold_px:
            return
        pending.append((d, world, kind, color, context, occludable))

    def _resolve():
        """The nearest visible candidate, or ``None``; clears the list.

        Near-ties go to the point of the context being drawn in — a loose
        vertex beats a component's corner at the same spot. The two really
        do coincide when the line was started ON that corner, and only the
        loose vertex can be welded to; the component's copy (mapped through
        its placement, a float or two away) ended a line that closed no
        face, with the tip promising it had snapped (issue #36, @pacaeiro:
        «Endpoint in component and the vertice endpoint share the same
        coordinate, but no face created»). Same family as the 0.4.4 rule:
        a derived point never beats the point it derives from. Within the
        bucket the order stays as appended (named points before endpoints).
        """
        nonlocal best
        pending.sort(key=lambda c: (math.floor(c[0] / _TIE_PX),
                                    0 if c[4] is None else 1))
        chosen = None
        # Once the nearest candidate turns out hidden, the next ones are
        # asked in batches (``are_occluded``) that double in size — 8, 16,
        # 32… — until one is visible. A dense model hides dozens behind
        # the first wall and a ray each was most of the hover's cost; but
        # the first visible candidate is usually the ~9th of ~100 (city-L,
        # pileta-fuente), so one batch of ALL the rest did 10x the work
        # the one-by-one walk did. Doubling bounds the waste to ~2x.
        hidden: dict = {}
        batch = 8
        for k, (d, world, kind, color, context, occludable) in enumerate(pending):
            # Only snap to geometry the user can actually see — a vertex
            # hidden behind a face shouldn't light up.
            if occludable and is_occluded is not None:
                if k in hidden:
                    if hidden[k]:
                        continue
                elif are_occluded is not None and hidden:
                    nxt = [j for j in range(k, len(pending)) if pending[j][5]][:batch]
                    batch *= 2
                    hidden.update(zip(nxt, are_occluded(
                        [pending[j][1] for j in nxt])))
                    if hidden[k]:
                        continue
                elif is_occluded(world):
                    hidden[k] = True       # from here on, ask in batches
                    continue
            chosen = (d, world, kind, color, context)
            break
        pending.clear()
        best = chosen
        return chosen

    # 4. Vertex snaps (close, endpoint) — the highest-priority discrete points.
    if (
        chain_first_point is not None
        and start_point is not None
        and chain_first_point is not start_point
    ):
        # The point being chained to is part of the live drawing, not hidden
        # scene geometry — never occlusion-cull it.
        _consider(chain_first_point, "close", COLOR_CLOSE, occludable=False)
        _resolve()
    if best is None or best[2] != "close":
        # The named points first (a tie goes to the first considered): an
        # arc's midpoint that happens to fall on one of its facet vertices
        # reads "Arc midpoint", the usual name, not "Endpoint".
        plain = []
        plain_at = []
        for at, edge in enumerate(scene.edges):
            if getattr(edge, "center", False):
                # The centre of a circle or arc the cursor visited (the
                # viewport hands it in as a degenerate pseudo-edge).
                _consider(edge.a, "center", COLOR_ENDPOINT)
            elif getattr(edge, "component_origin", False):
                # A group's / component's own origin (the "Component
                # Origin Point") — its insertion point, worth grabbing.
                _consider(edge.a, "component_origin", COLOR_ORIGIN)
            elif getattr(edge, "arc_midpoint", False):
                # The middle of an arc's sweep, not of any one of its facets.
                _consider(edge.a, "arc_midpoint", COLOR_MIDPOINT)
            elif getattr(edge, "guide", False):
                # A construction guide's ends are not endpoints (they are
                # clipped to the view) — it offers 'on line' below.
                continue
            else:
                plain.append(edge)
                plain_at.append(at)
        # A guide circle's four quadrants are named points too — the cardinal
        # N/E/S/W of the circle, exact.
        for circ in getattr(scene, "circles", ()):
            for q in _circle_quadrants(circ.center, circ.radius, circ.normal):
                _consider(q, "quadrant", COLOR_MIDPOINT)
        # The world origin is a point inference like a corner (the
        # "Origin"), so it must beat the LINEAR inferences of rule 5 — it
        # sat in rule 6, behind 'from point' and the axis line, and a
        # cursor aligned with an encouraged point or the red axis clicked
        # millimetres beside it, leaving stubs along the axis (Marco,
        # 2026-09-15: «me quiero poner en el origen y no se pone»).
        _consider(QVector3D(0.0, 0.0, 0.0), "origin", COLOR_ORIGIN)
        batch = edge_batch() if plain and "endpoint" not in off else None
        if batch is None:
            for edge in plain:
                # The usual convention paints every point inference magenta when
                # the geometry is inside a group or component; Marco found the
                # magenta everywhere on a model made of components tiring —
                # 2026-09-14 — so the colours stay, the tip says "in component".)
                _consider(edge.a, "endpoint", COLOR_ENDPOINT, context=getattr(edge, "context", None))
                _consider(edge.b, "endpoint", COLOR_ENDPOINT, context=getattr(edge, "context", None))
        else:
            # Only the ends that may be in reach, in the same order.
            is_plain = bytearray(len(batch.edges))
            for at in plain_at:
                is_plain[at] = 1
            edges = batch.edges
            for k in batch.ends_near(cx, cy, threshold_px):
                if not is_plain[k >> 1]:
                    continue
                edge = edges[k >> 1]
                _consider(edge.b if k & 1 else edge.a, "endpoint",
                          COLOR_ENDPOINT, context=getattr(edge, "context", None))
        for point, context in face_centers or ():
            # The centres of the face under the cursor and of the selected
            # faces, ``(point, context)``. Handed in on their own, not as
            # degenerate pseudo-edges: the line rules (on edge, extension,
            # the lock's 'endpoint on the line') would read such a point as
            # a scrap of edge. After the endpoints, so a corner wins a tie.
            #
            # Not the point the operation started on: a circle begun at a
            # face's centre found that same centre again under its rim, and
            # the radius snapped back to nothing — no disc was built. A
            # corner is geometry the drawing welds to; this point is not,
            # and landing on it again only gives a zero-length step.
            if start_point is not None and (point - start_point).length() < 1e-6:
                continue
            _consider(point, "face_center", COLOR_ON_FACE, context=context)
        # A "close" already chosen stands; otherwise the nearest visible of
        # the named points and endpoints (named ones first on a tie — they
        # were appended first and the sort is stable).
        if best is None:
            _resolve()
    if best is not None:
        return SnapResult(best[1], best[2], best[3], context=best[4])

    def _edge_under_cursor(exclude_at: QVector3D) -> bool:
        """Whether a visible edge not passing through ``exclude_at`` lies within
        the on-edge reach of the cursor (rule 7's target)."""
        for edge in _edges_near(scene, edge_batch(), cx, cy, et):
            if (edge.b - edge.a).length() < 1e-9:
                continue                      # a pseudo-edge: centre, origin…
            if _point_on_segment_world(exclude_at, edge.a, edge.b):
                continue
            pa = world_to_pixel(edge.a)
            pb = world_to_pixel(edge.b)
            if pa is None or pb is None:
                continue
            if _closest_on_segment_2d((cx, cy), pa, pb)[0] > et:
                continue
            ab = edge.b - edge.a
            tt = QVector3D.dotProduct(project_onto_line(edge.a, ab) - edge.a,
                                      ab) / QVector3D.dotProduct(ab, ab)
            on_pt = edge.a + ab * max(0.0, min(1.0, tt))
            if is_occluded is None or not is_occluded(on_pt):
                return True
        return False

    def _through_point_on_edge(tp, start):
        """The through-point lock ``tp`` landed ON the edge under the cursor:
        where its line crosses that edge, within reach of the cursor — or
        ``None``, so the on-edge rule decides."""
        through = tp.guide[0] if tp.guide else None
        if through is None or "intersection" in off:
            return None
        u = tp.point - start
        if u.length() < 1e-9:
            return None
        u = u.normalized()
        best = None
        for edge in _edges_near(scene, edge_batch(), cx, cy, et):
            if (edge.b - edge.a).length() < 1e-9:
                continue
            if _point_on_segment_world(start, edge.a, edge.b):
                continue
            hit = _line_segment_intersection(start, u, edge.a, edge.b)
            if hit is None or QVector3D.dotProduct(hit - start, u) <= 0:
                continue
            hp = world_to_pixel(hit)
            if hp is None:
                continue
            dh = math.hypot(hp[0] - cx, hp[1] - cy)
            if dh > et or (is_occluded is not None and is_occluded(hit)):
                continue
            if best is None or dh < best[0]:
                best = (dh, hit)
        if best is None:
            return None
        return SnapResult(best[1], "intersection", COLOR_ENDPOINT,
                          guide=(through, best[1]))

    # 4b. Perpendicular to a wall you started on: drawing square to it locks the
    #     exact perpendicular (magenta) and predicts the connection — where that
    #     perpendicular line crosses another edge near the cursor (the parallel
    #     wall) as a green point. Gated on having started on the edge and drawing
    #     square to it, so it's high priority (beats midpoint/on-edge) without
    #     fighting free-angle drawing. Yields to an engaged axis (see above).
    if (
        allow_parperp
        and axis_engaged is None
        and line_start is not None
        and project_onto_line is not None
    ):
        draw = candidate_world - line_start
        if draw.length() > 1e-6:
            draw_u = draw.normalized()
            cos_tol = math.cos(math.radians(8.0))  # forgiving: it snaps to exact
            batch = edge_batch()
            on_start = (batch.on_segment(line_start) if batch is not None
                        else None)
            for at, edge in enumerate(scene.edges):
                if on_start is not None and not on_start[at]:
                    continue                  # the engine's own answer below
                if not _point_on_segment_world(line_start, edge.a, edge.b):
                    continue
                perp = _direction_from_edge(edge, "perpendicular",
                                            work_plane_normal)
                if perp is None:
                    continue
                if abs(QVector3D.dotProduct(draw_u, perp)) < cos_tol:
                    continue
                best_hit = None
                others = scene.edges
                ahead = (batch.line_hits(line_start, perp, draw_u, cx, cy, et)
                         if batch is not None else None)
                if ahead is not None:
                    others = [others[i] for i in ahead]
                for other in others:
                    if _point_on_segment_world(line_start, other.a, other.b):
                        continue
                    hit = _line_segment_intersection(
                        line_start, perp, other.a, other.b)
                    if hit is None:
                        continue
                    if QVector3D.dotProduct(hit - line_start, draw_u) <= 0:
                        continue  # behind the cursor
                    hp = world_to_pixel(hit)
                    if hp is None:
                        continue
                    dh = math.hypot(hp[0] - cx, hp[1] - cy)
                    if dh > et:
                        continue
                    if is_occluded is not None and is_occluded(hit):
                        continue
                    if best_hit is None or dh < best_hit[0]:
                        best_hit = (dh, hit)
                if best_hit is not None and "intersection" not in off:
                    return SnapResult(best_hit[1], "intersection", COLOR_ENDPOINT,
                                      guide=(line_start, best_hit[1]))
                # Before settling for a bare perpendicular lock, let a corner's
                # projection win: landing where this perpendicular lines up with
                # a corner is the exact point the user is after, and the generic
                # lock would otherwise shadow it.
                
                if line_inferences and axis_engaged is None:

                    fp = _from_point_snap(
                        scene, line_start, candidate_world - line_start,
                        cx, cy, world_to_pixel, threshold_px, is_occluded,
                        extra_point=acquired_point, batch=batch,
                    )
                    if fp is not None:
                        return fp
                # The lock is chosen by ANGLE (an 8 degree cone), so from a
                # corner it also catches a line meant for a point of another
                # edge: a tapered leg ends on the far edge about 8 degrees off
                # the perpendicular, and the lock moved it 27 px onto the wall
                # it started on (#544). An edge under the cursor is a target
                # the user pointed at: it wins. The edges the line starts on
                # are not such targets - the perpendicular may be one of them.
                if _edge_under_cursor(line_start):
                    break
                locked = project_onto_line(line_start, perp)
                return SnapResult(locked, "reference", COLOR_REFERENCE)

    # 4e. 'Through point': heading along the line from the start through an
    #     encouraged corner locks onto it (magenta), so the segment passes
    #     exactly through that point even past it.
    #
    #     …but not when the cursor is ON that point. Then the user is not
    #     heading through it, they are landing on it, and this rule kept
    #     them on the ray SHORT of it — pausing over a point quietly made
    #     that point unsnappable. Marco, 2026-09-18: he hooked the midpoint
    #     of a rectangle's edge, saw its marker, clicked once, and the line
    #     stopped 3.9 cm short without even splitting the edge. Measured
    #     with the cursor exactly on the midpoint:
    #
    #         nothing acquired            midpoint        0.00 cm
    #         that midpoint acquired      through_point   0.73 cm
    #
    #     The offset ran precisely back along the draw direction, which is
    #     what gave it away. Same shape as the from-point fix an hour
    #     earlier: an inference DERIVED from a point must not beat the
    #     point it came from.
    if line_inferences and line_start is not None:
        sobre_el_punto = False
        if acquired_point is not None:
            ap = world_to_pixel(acquired_point)
            if ap is not None:
                sobre_el_punto = math.hypot(ap[0] - cx, ap[1] - cy) <= threshold_px
        if not sobre_el_punto:
            tp = _through_point_snap(
                line_start, acquired_point, candidate_world - line_start,
                project_onto_line, inference_angle_deg,
            )
            if tp is not None and _edge_under_cursor(line_start):
                # An edge under the cursor is a target the user pointed at
                # (the same rule as the perpendicular lock above): the lock
                # may not leave the line short of it. A line across a plate
                # with a round hole passed near a facet corner, the lock won
                # by the far edge and the end stopped 0.3 mm inside — the
                # line did not split the plate (case 8b, 26-11). Where the
                # locked line crosses that edge near the cursor it is both
                # things at once; otherwise the edge wins.
                tp = _through_point_on_edge(tp, line_start)
            if tp is not None:
                return tp

    # 5. Extension: when drawing collinear with an edge, snap along its dashed
    #     continuation — and to where that extension crosses another edge (a
    #     definite green connection point), so you can extend a line exactly onto
    #     a perpendicular one. Gated on the draw direction being collinear with
    #     the edge, so it only fires when you mean to extend (no line noise).
    #     Runs before 'from point' so extending a line wins over a corner line-up.
    
    if line_inferences and axis_engaged is None:

        ext = _extension_snap(
            candidate_world, cx, cy, scene, world_to_pixel, et, line_start,
            is_occluded, project_onto_line=project_onto_line,
            plane_normal=on_plane, batch=edge_batch(),
        )
        if ext is not None and ext.kind not in off:
            return ext

    # 5b. 'From point' ("Desde el punto"): drawing along an axis, line up with a
    #     corner (green) or midpoint (cyan) — the fixed foot of that point on the
    #     axis-aligned draw line. Only fires on-axis, so free-angle draws stay
    #     quiet and the point never scatters or slides.
    if line_inferences and line_start is not None and axis_engaged is None:
        fp = _from_point_snap(
            scene, line_start, candidate_world - line_start,
            cx, cy, world_to_pixel, threshold_px, is_occluded,
            extra_point=acquired_point, batch=edge_batch(),
        )
        if fp is not None:
            return fp

    # 5c. Edge / guide intersection (the green X): where two edges or
    #     guide lines actually cross. Only the directional locks above build an
    #     intersection, so crossing guides never offered their meeting point —
    #     the cursor slid along the nearest guide. Runs before midpoint/on-edge
    #     so the exact crossing wins, but below every endpoint and lock.
    inter = _intersection_snap(cx, cy, scene, world_to_pixel, et, is_occluded,
                               are_occluded, candidate_world,
                               batch=edge_batch())
    if inter is not None and inter.kind in off:
        inter = None
    if inter is not None:
        if axis_engaged is None:
            return inter
        # The intersection is a POINT snap and must keep beating the engaged
        # axis (as endpoint/close do) — but only while it lies ON that axis,
        # so it never pulls the point off the lock line. Two guide circles
        # side by side cross twice on the line through their centres: that
        # chord lines up with an axis, and without this the axis magnet stole
        # the second crossing from a line started at the first (#238).
        if start_point is not None and _vertex_on_line(
                inter.point, start_point, _AXIS_VECTORS[axis_engaged]):
            return inter

    # 5d. An edge — guide, line, arc or circle facet — piercing the face under
    #     the cursor. Asked after the edge/edge crossing and before the
    #     midpoint / on-edge / on-line rules, which would otherwise slide
    #     along the edge past the crossing.
    if face_outline is not None and face_under_cursor and axis_engaged is None:
        outline = face_outline()
        if outline is not None:
            pierce = _edge_face_snap(cx, cy, scene, world_to_pixel, et,
                                     is_occluded, outline)
            if pierce is not None and pierce.kind not in off:
                return pierce

    # 6. Midpoint + origin.
    best = None
    edges = scene.edges
    batch = edge_batch() if "midpoint" not in off else None
    if batch is not None:
        # Only the edges whose midpoint may be in reach, in order.
        edges = [edges[i] for i in batch.mids_near(cx, cy, threshold_px)]
    for edge in edges:
        if getattr(edge, "guide", False) or (edge.a - edge.b).length() < 1e-9:
            continue
        _consider((edge.a + edge.b) * 0.5, "midpoint", COLOR_MIDPOINT,
                  context=getattr(edge, "context", None))
    _consider(QVector3D(0.0, 0.0, 0.0), "origin", COLOR_ORIGIN)
    _resolve()
    if best is not None:
        return SnapResult(best[1], best[2], best[3], context=best[4])

    # 6b. Tangent to a guide circle: while drawing from a fixed start, snap to
    #     the point on the circle where the segment is tangent (the classic CAD
    #     tangent). Two exist; the nearest one wins. Only meaningful with a
    #     start point — a line's, not a shape's diagonal span.
    if line_start is not None:
        for circ in getattr(scene, "circles", ()):
            for tp in _circle_tangent_points(
                    circ.center, circ.radius, circ.normal, line_start):
                _consider(tp, "tangent", COLOR_TANGENT)
        _resolve()
        if best is not None:
            return SnapResult(best[1], best[2], best[3], context=best[4])

    # 7. On-edge / on-circle: an arbitrary point along an edge or a guide
    #    circle's rim. A linear target is big, so it gets a more generous
    #    radius than the point snaps — landing a corner on it (a door on the
    #    floor line) should be forgiving.
    on_targets = []
    for edge in _edges_near(scene, edge_batch(), cx, cy, et):
        pa = world_to_pixel(edge.a)
        pb = world_to_pixel(edge.b)
        if pa is None or pb is None:
            continue
        d, t = _closest_on_segment_2d((cx, cy), pa, pb)
        if d > et or t <= 0.0 or t >= 1.0:
            # Past either end the nearest point is the endpoint itself: an
            # «On edge» there named a point the endpoint snap had already
            # turned down (#587, between its 9 px and the edge's 14 px).
            continue
        # The screen-space parameter ``t`` is NOT the world parameter under
        # perspective, so 3D-lerping it displaces the point by metres on a long,
        # foreshortened edge. Map back through the camera ray: the closest point
        # on the edge's line to the cursor ray, clamped to the segment.
        ab = edge.b - edge.a
        if project_onto_line is not None and ab.length() > 1e-9:
            proj = project_onto_line(edge.a, ab)
            tt = QVector3D.dotProduct(proj - edge.a, ab) / QVector3D.dotProduct(ab, ab)
            on_pt = edge.a + ab * max(0.0, min(1.0, tt))
        else:
            on_pt = edge.a + ab * t
        kind = "on_line" if getattr(edge, "guide", False) else "on_edge"
        if kind in off:
            continue
        on_targets.append((d, on_pt, kind, edge))
    # A guide circle's rim is the same big target, resolved exactly: the
    # nearest point on the analytic circle to the cursor.
    for circ in getattr(scene, "circles", ()) if "on_circle" not in off else ():
        d, rim_pt = _closest_on_circle(
            circ, candidate_world, cx, cy, world_to_pixel, et)
        if d is not None:
            on_targets.append((d, rim_pt, "on_circle", circ))
    # The nearest VISIBLE one, asked nearest first: a ray per target in reach
    # was most of a hover over a dense model (14 000 rays in 60 moves over
    # the SPR of #158, when only the first visible one is kept). The sort is
    # stable, so a tie goes to the target listed first, as it always did.
    on_targets.sort(key=lambda c: c[0])
    k = _first_visible([c[1] for c in on_targets], is_occluded, are_occluded)
    best_target = on_targets[k] if k is not None else None
    # 7a. With an axis engaged the on-edge point is silenced (it would pull
    #     the point off the line), but the edge under the cursor may CROSS
    #     the axis line: that crossing is on the line AND on the edge, the
    #     junction the arrow lock already offers (1c). Without it a line or
    #     arc drawn along red from one edge of a face to the opposite one
    #     landed 1–2 mm inside or outside the edge depending on the pixel,
    #     and left loose stubs (0.5.7 landed exactly; the chair backrest of
    #     the tutorial hunt, 2026-10-12). A circle rim has no such straight
    #     crossing, so it stays silenced under a lock.
    if (best_target is not None and axis_engaged is not None
            and "intersection" not in off):
        _d, _on_pt, kind, target = best_target
        if kind != "on_circle":
            hit = _line_segment_intersection(
                start_point, _AXIS_VECTORS[axis_engaged], target.a, target.b)
            if hit is not None:
                hp = world_to_pixel(hit)
                if (hp is not None
                        and math.hypot(hp[0] - cx, hp[1] - cy) <= et
                        and (is_occluded is None or not is_occluded(hit))):
                    return SnapResult(hit, "intersection", COLOR_ENDPOINT,
                                      guide=(start_point, hit))
    if best_target is not None and axis_engaged is None:
        _d, on_pt, kind, target = best_target
        if kind == "on_edge" and line_inferences and acquired_point is not None:
            # On an edge AND lined up with the acquired point: the one point
            # of the edge that is both. The edge used to win outright, the
            # dotted «from point» line vanished as the cursor reached the
            # wall and the length jumped with every pixel — «hasta el final
            # no me llega» (Rafael, revision 4, 01:30).
            cross = _edge_from_point_crossing(
                target, acquired_point, cx, cy, world_to_pixel, threshold_px,
                is_occluded)
            if cross is not None and cross.kind not in off:
                return cross
        if kind == "on_circle":
            return SnapResult(on_pt, "on_circle", COLOR_ON_EDGE)
        if kind == "on_line":
            return SnapResult(on_pt, "on_line", COLOR_ON_EDGE)   # a guide line
        return SnapResult(on_pt, "on_edge", COLOR_ON_EDGE,
                          context=getattr(target, "context", None),
                          edge=target)
                          # 17.10.26 Bastelbaus: added edge which is used on dimension tool
                          #                      to directly create a dimension by clickling
                          #                      on an edge

    # 7c. Where the face under the cursor meets another face with no edge
    #     between them — a box sunk into the floor, a beam through a wall
    #     (#819, the «Intersection» snap). Asked only here, once nothing
    #     with a name is nearer: the caller's search casts a few rays.
    if (face_crossing is not None and face_under_cursor and axis_engaged is None
            and "intersection" not in off):
        crossing = face_crossing()
        if crossing is not None:
            return SnapResult(crossing[0], "intersection", COLOR_ENDPOINT,
                              context=crossing[1])

    # 8b. Acquired-edge parallel inference. An edge the cursor hovered while
    #     drawing is held as a reference; when the draw runs parallel to it the
    #     line locks parallel (magenta), so you can align to an off-axis wall
    #     without pressing Down. Axis-aligned edges are left to the axis
    #     inference below so they keep their red/green/blue cue.
    if (
        allow_parperp
        and axis_engaged is None
        and acquired_edge is not None
        and line_start is not None
        and project_onto_line is not None
    ):
        ev = acquired_edge.b - acquired_edge.a
        draw = candidate_world - line_start
        if (
            ev.length() > 1e-9
            and draw.length() > 1e-6
            and _detect_axis_alignment(acquired_edge.a, acquired_edge.b,
                                       inference_angle_deg) is None
        ):
            ev_u = ev.normalized()
            par_cos = math.cos(math.radians(inference_angle_deg))
            if abs(QVector3D.dotProduct(draw.normalized(), ev_u)) >= par_cos:
                locked = project_onto_line(line_start, ev_u)
                return SnapResult(locked, "reference", COLOR_REFERENCE)

    # 8c. Perpendicular to an encouraged face: heading along its normal locks
    #     the line square-out of the face (magenta).
    if (
        allow_parperp
        and axis_engaged is None
        and line_start is not None
        and project_onto_line is not None
    ):
        pf = _perpendicular_face_snap(
            line_start, acquired_face_normal, candidate_world - line_start,
            project_onto_line, inference_angle_deg,
        )
        if pf is not None:
            return pf

    # 8d. 'From point' from an encouraged point — the dotted line
    #     from the corner you last hovered. This is how a window's first
    #     corner lands level with the door's top (Rafael, 2026-09-10: «te
    #     salía una línea de extensión para poder dibujar aquí la ventana»).
    #
    #     It used to live ABOVE the named points and only before the first
    #     click. Both halves of that were wrong, and Marco found them in one
    #     afternoon. Measured with a clean 4 m line and one end acquired,
    #     the cursor sitting exactly on its midpoint:
    #
    #         nothing acquired      midpoint     0.00 cm
    #         one end acquired      from_point   0.65 cm
    #
    #     An alignment LINE was beating a named POINT, so clicking the
    #     midpoint of a wall quietly landed centimetres off and the drawing
    #     came out skewed — reported twice before it was caught («del medio
    #     de la línea quiero dibujar una línea, dibujo sale desfasada»; «sí
    #     agarra, solo cuando termina el dibujo está desfasado»). His own
    #     case was 2.8 cm on a 4 m wall.
    #
    #     Down here it sits below endpoint, midpoint, intersection and
    #     origin, and above the soft axis cue — and it no longer cares
    #     whether an operation is under way, which is the other half: the
    #     reference used to die at the first click, exactly when he needed
    #     it to hold a rectangle's length to a corner.
    #
    #     Marco, 2026-09-18, drawing a step along a wall: «en la segunda
    #     esquina está la referencia pero al momento de jalar el rectángulo
    #     se pierde la referencia». Measured with the wall's far corner
    #     acquired and the cursor pulled out to give the step its depth:
    #
    #         before the first click   from_point   x = 6.430   (the corner)
    #         rectangle under way      none         x = 6.370   (drifted)
    #
    #     The machinery was built and working; it was locked away at exactly
    #     the moment he needed it. Push/pull modellers offer it mid-operation too.
    #
    #     It is a SECOND call rather than an unlocked condition on 5d,
    #     because 5d sits above the named points: opening it in place would
    #     have let an alignment line outrank a midpoint or the origin, and
    #     that precedence is not ours to spend. Down here it competes only
    #     with the soft axis cue below — the weakest rule there is.
    
    if line_inferences and axis_engaged is None:

        if acquired_points:
            tp = _two_point_snap(
                acquired_points, candidate_world, cx, cy, world_to_pixel,
                threshold_px, is_occluded,
            )
            if tp is not None:
                return tp
        if acquired_point is not None:
            # On a face, the point stays on the face (see the function and
            # ``on_plane`` up top) — except for a tool that is not a planar
            # shape, whose 'level with' reads the cursor ray in 3D (#1095).
            fp = _first_point_from_point(
                acquired_point, candidate_world, cx, cy, world_to_pixel,
                threshold_px, is_occluded, plane_normal=on_plane,
                project_onto_line=project_onto_line, free_3d=free_3d,
            )
            if fp is not None:
                return fp
            # 8e. …and level with / in line with it ACROSS this face: the
            #     axis PLANE through the point cut by the face (Rafael's
            #     window on the next wall, 2026-09-16, 02:20). Only on a
            #     face — the bare ground is not a wall to run a line along.
            if on_plane is not None:
                ip = _in_plane_with_point_snap(
                    acquired_point, candidate_world, on_plane, cx, cy,
                    world_to_pixel, threshold_px, is_occluded,
                )
                if ip is not None:
                    return ip

                # 9. The axis that took command, then the soft cue. The *magnetic* axis
    #    (Move, Line, Tape, issue #31) used to be resolved only here, under
    #    every derived inference - which is exactly what issue #42 was: the axis
    #    could not take command because it only ever spoke last, and an off-line
    #    intersection eight pixels away outranked it. The derived linear
    #    inferences are silenced while an axis is engaged (the guards above), so
    #    arriving here with one engaged means it LOCKS - projected onto the axis
    #    as the arrow lock does. Point inferences were left untouched, so a
    #    vertex, a 'through point' or the origin fetched with the mouse still
    #    wins.
    #
    #    9a. …but the engaged axis still lines up with a corner, a midpoint
    #    or the origin, as the arrow lock does (_lock_line_snaps): the foot
    #    of that point on the axis line. It lies ON the line, so it steals
    #    nothing from it — the rule above is about pulling the point off
    #    the line, as the crossing of 7a. Silenced with the rest, the
    #    magnet lost the origin: drawing back along green from a far
    #    corner, the end could not be put on the red axis (#1418,
    #    @PedroE200), while the same line under the arrow lock could.
    #    Corners and the origin only (and a point the cursor acquired): the
    #    foot of SOME edge's midpoint on the axis line is no midpoint, yet it
    #    came back as one — a line drawn along green from the ground read
    #    «Midpoint» 13 cm off the cursor, lined up with the middle of an
    #    edge 5.5 m away, where 0.6.2.1 showed the green axis (0.6.3
    #    modelling test, 20-11). The axis being dragged along wins over that;
    #    the midpoint itself, under the cursor, is a point snap and still
    #    wins over the axis.
    if (axis_engaged is not None and line_inferences
            and line_start is not None and start_point is not None):
        adir = QVector3D(_AXIS_VECTORS[axis_engaged])
        if QVector3D.dotProduct(candidate_world - line_start, adir) < 0:
            adir = -adir
        fp = _from_point_snap(
            scene, line_start, adir, cx, cy, world_to_pixel, threshold_px,
            is_occluded, extra_point=acquired_point, line_dir=adir,
            midpoints=False, batch=edge_batch(),
        )
        if fp is not None:
            fp.lock_color = AXIS_COLORS[axis_engaged]   # the line keeps its axis colour
            return fp
    if axis_engaged is not None:
        locked = project_onto_line(start_point, _AXIS_VECTORS[axis_engaged])
        return SnapResult(
            locked, "axis", AXIS_COLORS[axis_engaged], axis=axis_engaged,
        )
    #    The cue kept below is the visual-only fallback: the cursor is near an
    #    axis and the marker says so, but nothing is projected and nothing is
    #    locked.
    if line_start is not None and allow_axis:
        inferred = _detect_axis_alignment(
            line_start, candidate_world, inference_angle_deg
        )
        if axis_in_plane:
            # …and the cue itself obeys the plane: left unfiltered it lit
            # the blue axis on a face whose plane cannot hold it, and the
            # Shift lock captures whatever cue is showing (#545).
            inferred = _axis_in_plane(inferred, work_plane_normal)
        if inferred is not None:
            return SnapResult(
                candidate_world, "axis_inference", AXIS_COLORS[inferred],
                axis=inferred,
            )

    # 10. On-face: the cursor hovers a face with nothing closer to snap to.
    #     The candidate already lies on that face's plane (the work plane).
    #     ``face_context`` is what the ScreenTip says about it — the rest of
    #     the model while a group / component is open ("outside").
    if face_under_cursor:
        return SnapResult(candidate_world, "on_face", COLOR_ON_FACE,
                          context=face_context)

    return SnapResult(candidate_world, "none", COLOR_NONE)
