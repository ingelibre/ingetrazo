# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Components that cut an opening in the face they sit on (#1272).

A window or a door marked «Cut opening» opens its own hole in the wall it is
placed on, and the hole follows it: move, rotate or scale the component and
the old hole closes while the new one opens; erase it and the wall closes.

**What cuts.** The component's *footprint*: the outline of its largest face
lying on its own base plane (local ``z = 0``, the blue axis coming out of the
wall), or, with no face there, the rectangle the component covers on that
plane. Placed on a face of the context it lives in (the loose geometry, or
the group open for editing), the footprint cuts that face — and when a face
parallel to it stands behind, within :data:`MAX_THICKNESS`, the cut goes
THROUGH the wall: both sides open and the reveals (jambs, head, sill) are
built. A door standing on the wall's foot opens the wall's bottom face too.

**The prism.** Both operations work on the same solid: the footprint pushed
back through the wall. Each of its faces is one planar polygon:

- cutting, a polygon that lies on an existing face is drawn on it and the
  piece inside taken away (the caps, a door's sill on the wall's foot); one
  that lies on nothing is added, facing into the hole (the reveals);
- healing is the mirror: a polygon filled by a reveal loses it; one that is
  empty gets its face back, facing out, and joins the faces the opening was
  taken from — those alone: a plinth, a change of paint or of BIM tag, any
  line of the wall stays where it was, lines the opening ran over included
  (what they were is kept in the prism's ``was``, see :func:`_note`).

**Following.** :func:`records` lists, before a command runs, what every
cutting component of the context has cut; :func:`follow`, after it,
compares and brings the holes up to date, as a command of its own that the
history folds into the same undo step. So every tool — Move, Rotate, Scale,
Erase, Paste, an extension — gets it without knowing about openings.

The state lives in the container's ``ext`` (saved in the .igz, copied with
copies): ``{"on": True}`` asks for an opening, and ``"made"`` records the
one cut — by this very container (``uid``), from where (``xf``), and the
prism (``a``, ``b``). A copy carries its original's record with the other
uid, so it is read as not cut yet.
"""
from __future__ import annotations

import copy
from typing import Optional

from PySide6.QtGui import QVector3D

from core.history import Command

#: The ``ext`` key of an opening.
EXT_KEY = "opening"
#: The thickest wall a cut goes through: a face parallel to the footprint
#: further behind than this is another wall, not this one's other side.
MAX_THICKNESS = 1.0
#: Distance below which a point lies on a plane (metres).
_PLANE_EPS = 1e-4
#: Two normals this aligned are parallel.
_PARALLEL = 0.999


# ---- The mark ----------------------------------------------------------------
def wants_opening(group) -> bool:
    """Whether ``group`` is marked «Cut opening»."""
    ext = getattr(group, "ext", None)
    return bool(isinstance(ext, dict) and isinstance(ext.get(EXT_KEY), dict)
                and ext[EXT_KEY].get("on"))


def _entry(group) -> dict:
    ext = getattr(group, "ext", None)
    entry = ext.get(EXT_KEY) if isinstance(ext, dict) else None
    return entry if isinstance(entry, dict) else {}


def made(group) -> Optional[dict]:
    """The opening ``group`` itself cut, or None — a copy's inherited record
    belongs to its original and does not count."""
    rec = _entry(group).get("made")
    if not isinstance(rec, dict) or rec.get("uid") != getattr(group, "uid", None):
        return None
    return rec


def set_ext_entry(group, entry: Optional[dict]) -> None:
    """Write (or with None, drop) the opening entry of ``group``'s ``ext``."""
    ext = dict(group.ext) if isinstance(getattr(group, "ext", None), dict) else {}
    if entry:
        ext[EXT_KEY] = entry
    else:
        ext.pop(EXT_KEY, None)
    group.ext = ext or None


def siblings(scene, group) -> list:
    """``group`` and the other copies of the same component in the context —
    the mark belongs to the component, as its definition does."""
    out = [group]
    if getattr(group, "is_component", lambda: False)():
        out += [g for g in context_groups(scene)
                if g is not group and getattr(g, "mesh", None) is group.mesh
                and g.is_component()]
    return out


# ---- Plane geometry ----------------------------------------------------------
def _basis(n: QVector3D):
    """Two unit vectors square to ``n`` and to each other."""
    ref = QVector3D(0, 0, 1) if abs(n.z()) < 0.9 else QVector3D(1, 0, 0)
    u = QVector3D.crossProduct(ref, n).normalized()
    v = QVector3D.crossProduct(n, u).normalized()
    return u, v


def _to2d(points, origin, u, v):
    return [(QVector3D.dotProduct(p - origin, u),
             QVector3D.dotProduct(p - origin, v)) for p in points]


def _inside(pt, poly) -> bool:
    """Even-odd point-in-polygon, in 2D."""
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xc = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if xc > x:
                inside = not inside
    return inside


def _area2d(poly) -> float:
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % len(poly)][1]
                     - poly[(i + 1) % len(poly)][0] * poly[i][1]
                     for i in range(len(poly)))


def _normal(points) -> QVector3D:
    """Newell normal of a planar loop."""
    nx = ny = nz = 0.0
    n = len(points)
    for i in range(n):
        a, b = points[i], points[(i + 1) % n]
        nx += (a.y() - b.y()) * (a.z() + b.z())
        ny += (a.z() - b.z()) * (a.x() + b.x())
        nz += (a.x() - b.x()) * (a.y() + b.y())
    v = QVector3D(nx, ny, nz)
    return v.normalized() if v.length() > 1e-12 else QVector3D(0, 0, 0)


def _centroid(points) -> QVector3D:
    c = QVector3D(0, 0, 0)
    for p in points:
        c += p
    return c / max(1, len(points))


def _interior_point(points) -> QVector3D:
    """A point surely inside a planar polygon (its centroid, nudged off a
    concave notch toward the first corner's inside)."""
    c = _centroid(points)
    n = _normal(points)
    u, v = _basis(n)
    poly = _to2d(points, points[0], u, v)
    if _inside(_to2d([c], points[0], u, v)[0], poly):
        return c
    for i in range(len(points)):
        a, b, d = points[i - 1], points[i], points[(i + 1) % len(points)]
        cand = (a + b + d) / 3.0
        if _inside(_to2d([cand], points[0], u, v)[0], poly):
            return cand
    return c


def _face_holds(face, point: QVector3D, n: QVector3D) -> bool:
    """Whether ``point``, on ``face``'s plane, lies inside it and not in one
    of its holes."""
    loop = face.vertices
    if len(loop) < 3:
        return False
    u, v = _basis(n)
    p2 = _to2d([point], loop[0], u, v)[0]
    if not _inside(p2, _to2d(loop, loop[0], u, v)):
        return False
    return not any(_inside(p2, _to2d(h, loop[0], u, v)) for h in face.holes)


def _covers(face, points) -> bool:
    """Whether the polygon ``points``, on ``face``'s plane, lies within it:
    every corner inside or on its outline, none inside one of its holes —
    an opening that ran off the wall, or into another opening, would cut
    what is not there."""
    loop = face.vertices
    n = face.normal()
    u, v = _basis(n)
    outer = _to2d(loop, loop[0], u, v)
    holes = [_to2d(h, loop[0], u, v) for h in face.holes]
    scale = max(max(abs(x) for x, _ in outer), max(abs(y) for _, y in outer), 1.0)
    eps = 1e-6 * scale
    for c in _to2d(points, loop[0], u, v):
        if not (_inside(c, outer) or _on_boundary(c, outer, eps)):
            return False
        if any(_inside(c, h) and not _on_boundary(c, h, eps) for h in holes):
            return False
    return True


def _covered(mesh, face, points) -> bool:
    """Whether the polygon ``points`` lies within ``face``, or within it and
    the faces of its plane that carry it on across a mere division (a
    plinth's line, a change of paint). A line where a third face stands — a
    partition meeting the wall — is an edge no opening crosses."""
    n = _normal(points)
    u, v = _basis(n)
    origin = points[0]
    poly = _to2d(points, origin, u, v)
    scale = max(max(abs(x) for x, _ in poly), max(abs(y) for _, y in poly), 1.0)
    eps = 1e-6 * scale
    if _covers(face, points) and not any(
            _inside(c, poly) and not _on_boundary(c, poly, eps)
            for h in face.holes for c in _to2d(h, origin, u, v)):
        return True
    faces = _coplanar_faces(mesh, points)
    shared: dict = {}
    for f in faces:
        for e in _face_edges(mesh, f):
            shared.setdefault(id(e), [e, 0])[1] += 1
    for e, count in shared.values():
        if count == 2 and len(e.faces) == 2:
            continue                                     # a mere division
        (ax, ay), (bx, by) = _to2d((e.a, e.b), origin, u, v)
        dx, dy = bx - ax, by - ay
        stops = [0.0, 1.0]
        for i, (cx, cy) in enumerate(poly):
            fx, fy = poly[(i + 1) % len(poly)]
            ex, ey = fx - cx, fy - cy
            det = dx * ey - dy * ex
            if abs(det) < 1e-12:
                continue
            t = ((cx - ax) * ey - (cy - ay) * ex) / det
            if 0.0 < t < 1.0:
                stops.append(t)
        stops.sort()
        for t0, t1 in zip(stops, stops[1:]):
            t = (t0 + t1) / 2.0
            mid = (ax + dx * t, ay + dy * t)
            if _inside(mid, poly) and not _on_boundary(mid, poly, eps):
                return False                # the wall ends inside the opening
    for p, c in zip(points, poly):
        if not any(_face_holds(f, p, n) or _on_boundary(
                c, _to2d(f.vertices, origin, u, v), eps) for f in faces):
            return False
    return True


def _face_edges(mesh, face):
    """The edges of ``face``'s loops."""
    for lp in (face.loop, *face.hole_loops):
        for i in range(len(lp)):
            e = mesh.find_edge(lp[i - 1], lp[i])
            if e is not None:
                yield e


def _coplanar_faces(mesh, points):
    """The faces of ``mesh`` in the plane of the loop ``points``."""
    n = _normal(points)
    if n.length() < 0.5:
        return []
    nx, ny, nz = n.x(), n.y(), n.z()
    d0 = nx * points[0].x() + ny * points[0].y() + nz * points[0].z()
    out = []
    for f in mesh.faces:
        # Off the plane is the common case: three corners say so before
        # any normal is worked out (a model of a million faces).
        off = False
        for v in f.loop[:3]:
            x, y, z = v.position.toTuple()
            if abs(nx * x + ny * y + nz * z - d0) > _PLANE_EPS:
                off = True
                break
        if off:
            continue
        if abs(QVector3D.dotProduct(f.normal(), n)) < _PARALLEL:
            continue
        out.append(f)
    return out


def _host_face(mesh, points):
    """The face the polygon ``points`` lies on, or None."""
    n = _normal(points)
    probe = _interior_point(points)
    for f in _coplanar_faces(mesh, points):
        if _face_holds(f, probe, n):
            return f
    return None


def _face_around(mesh, points):
    """The face most of the outline ``points`` runs on: what the reveals
    are painted like — not a panel of the wall inside it."""
    n = _normal(points)
    best, most = None, 0.0
    for f in _coplanar_faces(mesh, points):
        on = sum((b - a).length() for a, b in _segments(points)
                 if _face_holds(f, (a + b) / 2.0, n))
        if on > most:
            best, most = f, on
    return best if best is not None else _host_face(mesh, points)


def _faces_within(mesh, points):
    """The coplanar faces lying inside the polygon ``points`` (every corner
    inside or on it, the inside of the face inside it too)."""
    n = _normal(points)
    u, v = _basis(n)
    poly = _to2d(points, points[0], u, v)
    scale = max(max(abs(x) for x, _ in poly), max(abs(y) for _, y in poly), 1.0)
    eps = 1e-6 * scale
    out = []
    for f in _coplanar_faces(mesh, points):
        corners = _to2d(f.vertices, points[0], u, v)
        if not _inside(_to2d([_interior_point(f.vertices)], points[0], u, v)[0],
                       poly):
            continue
        if all(_inside(c, poly) or _on_boundary(c, poly, eps) for c in corners):
            out.append(f)
    return out


def _on_boundary(pt, poly, eps) -> bool:
    x, y = pt
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        ll = dx * dx + dy * dy
        if ll < 1e-24:
            continue
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / ll))
        if (x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2 <= eps * eps:
            return True
    return False


# ---- The footprint -----------------------------------------------------------
def _frame(group):
    from PySide6.QtGui import QMatrix4x4

    from core.group import group_frame
    f = group_frame(group)
    return QMatrix4x4(f) if f is not None else QMatrix4x4()


#: Length of the arrow that shows the way a hole is cut (metres).
ARROW_LENGTH = 0.5
#: The sides of a component that can be flush with the wall, as the normal
#: that comes out of the wall in the component's own axes.
PLANE_SIDES = {
    "front": (0.0, -1.0, 0.0), "back": (0.0, 1.0, 0.0),
    "left": (-1.0, 0.0, 0.0), "right": (1.0, 0.0, 0.0),
    "top": (0.0, 0.0, 1.0), "bottom": (0.0, 0.0, -1.0),
}
_OPPOSITE = {"front": "back", "back": "front", "left": "right",
             "right": "left", "top": "bottom", "bottom": "top"}


def side_of(group) -> Optional[str]:
    """The side of ``group`` chosen as its cut plane, or None for the base
    plane (local ``z = 0``, the blue axis out of the wall)."""
    plane = _entry(group).get("plane")
    if isinstance(plane, dict):
        n = plane.get("n")
        for name, v in PLANE_SIDES.items():
            if isinstance(n, (list, tuple)) and len(n) == 3 and all(
                    abs(float(a) - b) < 1e-6 for a, b in zip(n, v)):
                return name
    return None


#: The ways the outline of the hole is taken (:func:`outline_mode`).
OUTLINE_MODES = ("auto", "box")
#: The outline of an imported component: what its OWN lines draw on the base
#: plane, which is what the program it comes from cuts by. A sill or a trim
#: that sticks out past the wall does not widen the hole, as it would in the
#: rectangle «auto» falls back to. Not a choice of the menu: choosing one
#: there replaces it.
LINES = "lines"


def outline_mode(group) -> str:
    """How ``group``'s hole outline is taken: ``"auto"`` (the outline of
    what lies on the plane) or ``"box"`` (the rectangle the component
    covers on it). ``"box"`` is also read from the chosen plane's own
    ``"outline"`` key, where extensions put it before it had a menu."""
    entry = _entry(group)
    plane = entry.get("plane")
    if (entry.get("outline") == "box"
            or (isinstance(plane, dict) and plane.get("outline") == "box")):
        return "box"
    return "auto"


def _lines_outline(group) -> Optional[list]:
    """The outline the component's own lines draw on its base plane, in its
    own axes (``z = 0``), or None when they go round nothing there. Lines
    inside it (a frame's bars) and loose ends are left out."""
    import math
    axes = getattr(group, "axes", None)
    inv = None
    if axes is not None:
        inv, ok = axes.inverted()
        if not ok:
            return None
    at: dict = {}
    ways: dict = {}
    for e in group.mesh.edges:
        ends = []
        for p in (e.a, e.b):
            q = inv.map(p) if inv is not None else p
            if abs(q.z()) >= _PLANE_EPS:
                break
            k = (round(q.x(), 4), round(q.y(), 4))
            at.setdefault(k, (q.x(), q.y()))
            ends.append(k)
        if len(ends) == 2 and ends[0] != ends[1]:
            ways.setdefault(ends[0], set()).add(ends[1])
            ways.setdefault(ends[1], set()).add(ends[0])
    loose = [k for k, to in ways.items() if len(to) < 2]
    while loose:                                    # lines that end nowhere
        k = loose.pop()
        for other in ways.pop(k, ()):
            to = ways.get(other)
            if to is not None:
                to.discard(k)
                if len(to) < 2:
                    loose.append(other)
    best, best_area = None, 1e-8
    left = set(ways)
    while left:
        # One connected drawing at a time, walked round the outside from its
        # leftmost corner, always taking the rightmost turn.
        start = min(left)
        part, stack = {start}, [start]
        while stack:
            for other in ways[stack.pop()]:
                if other not in part:
                    part.add(other)
                    stack.append(other)
        left -= part
        ring, prev, here = [start], None, start
        back = math.pi                              # arriving from the left
        for _ in range(2 * sum(len(ways[k]) for k in part)):
            hx, hy = at[here]
            def turn(k, hx=hx, hy=hy, back=back):
                a = math.atan2(at[k][1] - hy, at[k][0] - hx)
                return (a - back) % (2 * math.pi) or 2 * math.pi
            nxt = min(ways[here], key=turn)
            if here == start and len(ring) > 1 and nxt == ring[1]:
                break
            ring.append(nxt)
            prev, here = here, nxt
            back = math.atan2(at[prev][1] - at[here][1],
                              at[prev][0] - at[here][0])
        if ring[-1] == start:
            ring.pop()
        if len(ring) < 3 or len(set(ring)) != len(ring):
            continue                                # two parts by a corner
        area = _area2d([at[k] for k in ring])
        if abs(area) > best_area:
            best, best_area = (ring if area > 0 else ring[::-1]), abs(area)
    if best is None:
        return None
    pts = [at[k] for k in best]
    out = []
    for i, (x, y) in enumerate(pts):                # corners only
        (ax, ay), (bx, by) = pts[i - 1], pts[(i + 1) % len(pts)]
        ux, uy, vx, vy = x - ax, y - ay, bx - x, by - y
        if abs(ux * vy - uy * vx) > 1e-9 * max(
                math.hypot(ux, uy) * math.hypot(vx, vy), 1e-9):
            out.append(QVector3D(x, y, 0.0))
    return out if len(out) >= 3 else None


def _distance_out(group, n) -> float:
    """How far the component reaches along ``n`` (its own axes): where its
    face on that side is."""
    from core.group import iter_placements
    inv, ok = _frame(group).inverted()
    if not ok:
        return 0.0
    nv = QVector3D(*n)
    best = float("-inf")
    for g, m in iter_placements(group):
        pts = [v for f in g.mesh.faces for v in f.vertices]
        pts += [p for e in g.mesh.edges for p in (e.a, e.b)]
        for p in pts:
            q = inv.map(m.map(p) if m is not None else QVector3D(p))
            best = max(best, QVector3D.dotProduct(q, nv))
    return best if best != float("-inf") else 0.0


def _plane_frame(group, depth: Optional[float] = None):
    """The matrix of the axes the footprint is taken in: the component's own
    frame, or — with a chosen side — the plane flush with the wall (x along
    the wall, y up it, z out of it)."""
    from PySide6.QtGui import QMatrix4x4
    frame = _frame(group)
    plane = _entry(group).get("plane")
    if not isinstance(plane, dict) or side_of(group) is None:
        return frame
    nv = QVector3D(*plane["n"]).normalized()
    if abs(nv.z()) < 0.9:
        x = QVector3D.crossProduct(QVector3D(0, 0, 1), nv).normalized()
    else:
        x = QVector3D(1, 0, 0)
    y = QVector3D.crossProduct(nv, x).normalized()
    c = nv * float(plane.get("d", 0.0) if depth is None else depth)
    return frame * QMatrix4x4(x.x(), y.x(), nv.x(), c.x(),
                              x.y(), y.y(), nv.y(), c.y(),
                              x.z(), y.z(), nv.z(), c.z(),
                              0, 0, 0, 1)


def cut_frame(group):
    """The frame a component glues to a wall by: its cut plane's (x along
    the wall, y up it, z out of it, origin on the plane), the base plane
    being the component's own axes. Pasting or placing the component puts
    this z along the face's normal, so a window that cuts along its green
    axis stands on the wall instead of lying across it."""
    return _plane_frame(group)


def footprint(group, depth: Optional[float] = None) -> Optional[list]:
    """The opening's outline in world coordinates, counter-clockwise seen
    from the blue axis of its plane, or None when the component has nothing
    to cut with.

    The plane is the component's base plane (local ``z = 0``) or, when the
    component has chosen one (:func:`side_of`), the plane of that side. The
    outline is the outer loop of the largest face lying on it when that face
    spans everything the component covers on the plane; otherwise (a frame's
    bars, a group of windows, or no face there) the rectangle the component
    covers on it. An entry that says
    ``"outline": "box"`` (:func:`outline_mode`) always takes the rectangle
    the component covers.

    ``depth`` takes a chosen side's plane that far along its normal instead
    of at its stored distance (:func:`find_host`)."""
    from core.group import iter_placements
    frame = _plane_frame(group, depth)
    inv, ok = frame.inverted()
    if not ok:
        return None
    if (_entry(group).get("outline") == LINES and depth is None
            and side_of(group) is None):
        lines = _lines_outline(group)
        if lines:
            return [frame.map(p) for p in lines]
    use_faces = outline_mode(group) != "box"
    best, best_area = None, 0.0
    lo = [float("inf")] * 2
    hi = [float("-inf")] * 2
    for g, m in iter_placements(group):
        for f in g.mesh.faces:
            loop = [m.map(p) if m is not None else QVector3D(p) for p in f.vertices]
            local = [inv.map(p) for p in loop]
            for p in local:
                lo[0], lo[1] = min(lo[0], p.x()), min(lo[1], p.y())
                hi[0], hi[1] = max(hi[0], p.x()), max(hi[1], p.y())
            if (use_faces and len(local) >= 3
                    and all(abs(p.z()) < _PLANE_EPS for p in local)):
                area = abs(_area2d([(p.x(), p.y()) for p in local]))
                if area > best_area:
                    best, best_area = local, area
        for e in g.mesh.edges:
            for p in (e.a, e.b):
                q = inv.map(m.map(p) if m is not None else QVector3D(p))
                lo[0], lo[1] = min(lo[0], q.x()), min(lo[1], q.y())
                hi[0], hi[1] = max(hi[0], q.x()), max(hi[1], q.y())
    if best is not None:
        # The largest face is the outline only when it spans everything the
        # component covers on the plane (a pane, an arch); a component made
        # of parts — a frame's bars, a group of windows — takes the
        # rectangle it covers, so all of it cuts.
        xs, ys = [p.x() for p in best], [p.y() for p in best]
        tol = 1e-3
        if (min(xs) - lo[0] > tol or hi[0] - max(xs) > tol
                or min(ys) - lo[1] > tol or hi[1] - max(ys) > tol):
            best = None
    if best is None:
        if not (hi[0] - lo[0] > 1e-4 and hi[1] - lo[1] > 1e-4):
            return None
        best = [QVector3D(lo[0], lo[1], 0), QVector3D(hi[0], lo[1], 0),
                QVector3D(hi[0], hi[1], 0), QVector3D(lo[0], hi[1], 0)]
    flat = [QVector3D(p.x(), p.y(), 0.0) for p in best]
    if _area2d([(p.x(), p.y()) for p in flat]) < 0:
        flat.reverse()
    return [frame.map(p) for p in flat]


def direction(group):
    """``(point, unit vector)`` in world coordinates: the middle of the
    component's opening on the wall's face and the way its hole is cut (into
    the wall), or None — what the arrow over a selected component shows."""
    rec = made(group)
    if side_of(group) and rec and rec.get("a") and rec.get("host") is None:
        # Where the hole really is: the wall's face may be behind a sill.
        a = [QVector3D(*p) for p in rec["a"]]
    else:
        a = footprint(group)
    if not a:
        return None
    return _centroid(a), -_normal(a)


def depth_of(group) -> Optional[float]:
    """The depth ``group``'s hole is cut to, in metres, or None for the
    automatic one: through the wall when its other side stands within
    :data:`MAX_THICKNESS`."""
    d = _entry(group).get("depth")
    try:
        d = float(d)
    except (TypeError, ValueError):
        return None
    return d if d > _PLANE_EPS else None


def _limit(group) -> float:
    """How far behind the plane a face is still the wall's other side."""
    d = depth_of(group)
    return MAX_THICKNESS if d is None else d


# ---- Where it cuts -----------------------------------------------------------
def plan_in(mesh, a, limit: float = None,
            blind: float = None) -> Optional[dict]:
    """The prism the footprint ``a`` (in ``mesh``'s own coordinates) would
    cut in ``mesh``: ``{"a": front loop, "b": back loop or None}``, or None
    when it lies on no face of it. A face behind is the wall's other side
    when it is within ``limit`` (default :data:`MAX_THICKNESS`); with none
    there and a ``blind`` depth, the hole stops that far in, with a bottom
    of its own — a niche."""
    limit = MAX_THICKNESS if limit is None else limit
    host = _host_face(mesh, a)
    if host is None or not _covered(mesh, host, a):
        return None
    n = _normal(a)
    probe = _interior_point(a)
    best = None
    for f in mesh.faces:
        # The distance first: it is cheap, and rules out nearly every face.
        d = QVector3D.dotProduct(probe - f.loop[0].position, n)
        if not (_PLANE_EPS < d <= limit):
            continue
        if abs(QVector3D.dotProduct(f.normal(), n)) < _PARALLEL:
            continue
        if best is not None and d >= best[0]:
            continue
        if (_face_holds(f, probe - n * d, n)
                and _covered(mesh, f, [p - n * d for p in a])):
            best = (d, f)
    if best is not None:
        return {"a": a, "b": [p - n * best[0] for p in a]}
    if blind:
        # A niche: its bottom is a face of the hole's own, not the wall's.
        return {"a": a, "b": [p - n * blind for p in a], "blind": True}
    return {"a": a, "b": None}


def plan(mesh, group) -> Optional[dict]:
    """The prism ``group`` would cut in ``mesh`` (in world coordinates)
    where it stands now, or None."""
    a = footprint(group)
    if a is None:
        return None
    return plan_in(mesh, a, _limit(group), depth_of(group))


def _polygons(prism) -> list:
    """The planar faces of the prism: caps first, then the sides."""
    a, b = prism["a"], prism.get("b")
    polys = [list(a)]
    if b:
        polys.append(list(b))
        n = len(a)
        polys += [[a[i], a[(i + 1) % n], b[(i + 1) % n], b[i]] for i in range(n)]
    return polys


def _prism_centre(prism) -> QVector3D:
    a, b = prism["a"], prism.get("b")
    if b:
        return (_centroid(a) + _centroid(b)) / 2.0
    return _centroid(a) - _normal(a) * 0.01


def _orient(mesh, face, centre: QVector3D, inward: bool) -> None:
    """Turn ``face`` to look toward the prism's centre (``inward``) or
    away from it."""
    looks_in = QVector3D.dotProduct(face.normal(), centre - face.centroid()) > 0
    if looks_in != inward:
        face.loop.reverse()
        for h in face.hole_loops:
            h.reverse()
        mesh._chunk_dirty = True
        mesh._mut_serial += 1


def _segments(points):
    n = len(points)
    return [(QVector3D(points[i]), QVector3D(points[(i + 1) % n]))
            for i in range(n)]


def _off_segment(p, a, b) -> float:
    """Distance from ``p`` to the segment ``a``-``b``."""
    d = b - a
    ll = d.lengthSquared()
    t = QVector3D.dotProduct(p - a, d) / ll if ll > 1e-18 else 0.0
    return (p - a - d * max(0.0, min(1.0, t))).length()


def _on_outline(p, points) -> bool:
    return any(_off_segment(p, a, b) <= _PLANE_EPS
               for a, b in _segments(points))


def _edge_on_outline(e, points) -> bool:
    return any(_off_segment(e.a, a, b) <= _PLANE_EPS
               and _off_segment(e.b, a, b) <= _PLANE_EPS
               for a, b in _segments(points))


def _chain(mesh, a, b) -> list:
    """The corners met going from ``a`` to ``b`` along the edges drawn
    between them, ``b`` left out — just ``a`` when no edges join them. A
    face built on these shares every edge of the faces around it; one built
    on ``a``-``b`` alone would leave the corners between hanging on its
    side, and the wall open."""
    cur, end = mesh.vertex_at(a), mesh.vertex_at(b)
    if cur is None or end is None:
        return [a]
    d = b - a
    ll = d.lengthSquared()
    out, t = [a], 0.0
    while cur is not end:
        best = None
        for e in cur.edges:
            w = e.other(cur)
            tw = QVector3D.dotProduct(w.position - a, d) / ll
            if (tw <= t + 1e-9 or tw > 1.0 + 1e-5
                    or _off_segment(w.position, a, b) > _PLANE_EPS):
                continue
            rank = (not e.faces, tw)
            if best is None or rank < best[0]:
                best = (rank, w, tw)
        if best is None:
            return [a]
        _rank, cur, t = best
        out.append(QVector3D(cur.position))
    return out[:-1]


def _refined(mesh, points) -> list:
    """``points`` with the corners the mesh already has along its sides."""
    return [p for a, b in _segments(points) for p in _chain(mesh, a, b)]


def _add_face(scene, points, paint: Optional[dict]):
    from core.edits import build_add_edges
    from core.history import AddFaceCommand
    face_cmd = AddFaceCommand([QVector3D(p) for p in points], auto=False)
    build_add_edges(scene, _segments(points), detect_faces=False,
                    extra=[face_cmd]).do(scene)
    face = getattr(face_cmd, "face", None)
    if face is None:
        face = _exact_face(scene.mesh, points)
    if face is not None and paint:
        face.attrs = dict(paint)
    return face


def _exact_face(mesh, points):
    keys = {_k(p) for p in points}
    for f in _coplanar_faces(mesh, points):
        if {_k(p) for p in f.vertices} == keys and not f.hole_loops:
            return f
    return None


def _k(p: QVector3D):
    return (round(p.x(), 5), round(p.y(), 5), round(p.z(), 5))


def _paint_of(face) -> Optional[dict]:
    from core.mesh import PAINT_KEYS
    attrs = getattr(face, "attrs", None) or {}
    paint = {k: attrs[k] for k in PAINT_KEYS if k in attrs}
    return paint or None


def _floor_like(mesh, face, prism) -> bool:
    """Whether a face a side of the prism lies on goes on beyond the wall —
    a floor the wall stands on, not the wall's own foot. The floor stays
    under a door; only the wall's own foot is opened."""
    a, b = prism["a"], prism.get("b")
    if not b:
        return True
    n = _normal(a)
    a0 = a[0]
    d = QVector3D.dotProduct(a0 - b[0], n)
    for v in face.loop:
        s = QVector3D.dotProduct(v.position - a0, n)
        if s > _PLANE_EPS or s < -d - _PLANE_EPS:
            return True
    fn = face.normal()
    p0 = face.loop[0].position
    for lp in (face.loop, *face.hole_loops):
        m = len(lp)
        for i in range(m):
            e = mesh.find_edge(lp[i], lp[(i + 1) % m])
            for g in (e.faces if e is not None else ()):
                if g is face:
                    continue
                if (abs(QVector3D.dotProduct(g.normal(), fn)) >= _PARALLEL
                        and abs(QVector3D.dotProduct(
                            g.loop[0].position - p0, fn)) <= _PLANE_EPS):
                    return True
    return False


def _kept(prism) -> set:
    return set(prism.get("keep") or ())


def cut(scene, prism) -> None:
    """Open ``prism`` in ``scene.mesh``. The sides lying on a floor that
    goes on beyond the wall are left alone, and listed in ``prism["keep"]``
    so the hole heals the same way."""
    mesh = scene.mesh
    centre = _prism_centre(prism)
    host = _face_around(mesh, prism["a"])
    paint = _paint_of(host) if host is not None else None
    polys = _polygons(prism)
    on_faces, keep = [], []
    for i, poly in enumerate(polys):
        under = _host_face(mesh, poly)
        if under is None:
            continue
        if i >= 2 and _floor_like(mesh, under, prism):
            keep.append(i)
        else:
            on_faces.append(i)
    prism["keep"] = keep
    had = {i: [QVector3D(x.position)
               for x in _corners_on(_coplanar_faces(mesh, polys[i]), polys[i])]
           for i in on_faces}
    for i in on_faces:
        _split_crossed(mesh, polys[i])
    was, inner = {}, {}
    for i in on_faces:
        note, edges = _take(mesh, polys[i], had[i])
        inner.update((id(e), e) for e in edges)
        if note:
            was[str(i)] = note
    prism["was"] = was
    for i, poly in enumerate(polys):
        if i in on_faces or i in keep:
            continue
        face = _add_face(scene, _refined(mesh, poly), paint)
        if face is not None:
            _orient(mesh, face, centre, inward=True)
    for e in inner.values():              # the lines the opening ran over
        if not e.faces and mesh.find_edge(e.v0, e.v1) is e:
            mesh.remove_edge(e)
    _drop_loose(mesh, prism)
    mesh.prune_orphan_vertices()
    scene.version += 1


# ---- What was there ----------------------------------------------------------
def _corners_on(faces, poly) -> list:
    """The corners of ``faces`` on the outline ``poly``."""
    return list({id(x): x for f in faces for lp in (f.loop, *f.hole_loops)
                 for x in lp if _on_outline(x.position, poly)}.values())


def _take(mesh, poly, had) -> tuple:
    """Take the polygon ``poly`` out of the faces of its plane, which keep
    their attrs and their winding. ``(note, edges)``: what healing cannot
    read off the wall around the hole — or ``{}`` — and the edges of the
    pieces taken away, some of them now loose. The note holds:

    - ``pieces``: the pieces taken, when more than one, each ``{"loop",
      "holes"}`` — with its ``attrs`` when it reached the outline nowhere
      but along lines of its own, so no face around it has them;
    - ``seams``: the parts of the outline that already were an edge;
    - ``lines``: the flags of the edges inside, those that have any;
    - ``corners``: ``had``, the corners that already were on the outline.

    Worked out here, and not drawn with the Line tool's plan: that one also
    closes cycles and faces them, over the wall it has just divided."""
    from core.mesh import edge_flags, edge_is_plain
    n = _normal(poly)
    u, v = _basis(n)
    zones = _coplanar_faces(mesh, poly)
    corners = _corners_on(zones, poly)
    ring = []
    for a, b in _segments(poly):
        d = b - a
        on = [x for x in (*corners, mesh.vertex(a))
              if _off_segment(x.position, a, b) <= _PLANE_EPS
              and x is not mesh.vertex_at(b)]
        for x in sorted(on, key=lambda x: QVector3D.dotProduct(
                x.position - a, d)):
            if x not in ring:
                ring.append(x)
    at: dict = {}

    def flat(x):
        c = at.get(x)
        if c is None:
            c = at[x] = _to2d([x.position], poly[0], u, v)[0]
        return c

    def mid(x, y):
        (ax, ay), (bx, by) = flat(x), flat(y)
        return (ax + bx) / 2.0, (ay + by) / 2.0

    outline = [flat(x) for x in ring]
    eps = 1e-5
    sides = [(x, ring[(i + 1) % len(ring)]) for i, x in enumerate(ring)]
    forward = {(id(x), id(y)) for x, y in sides}
    seams, marked, rows, edges = [], [], [], {}
    # The outline first, in its order, as the Line tool would leave it.
    drawn = set()
    for x, y in sides:
        if mesh.find_edge(x, y) is None:
            e = mesh.add_edge(x.position, y.position)
            drawn.add(id(e))
            edges[id(e)] = e
    alone = False
    for f in zones:
        loops = []
        for k, lp in enumerate((f.loop, *f.hole_loops)):
            ccw = _area2d([flat(x) for x in lp]) > 0
            loops.append(list(lp) if ccw == (k == 0) else lp[::-1])
        border = [[flat(x) for x in lp] for lp in loops]
        rest, piece = [], []
        for lp in loops:
            for i, x in enumerate(lp):
                y = lp[(i + 1) % len(lp)]
                if (id(x), id(y)) in forward:
                    piece.append((x, y))
                elif (id(y), id(x)) in forward:
                    rest.append((x, y))
                else:
                    m = mid(x, y)
                    (piece if _inside(m, outline)
                     and not _on_boundary(m, outline, eps)
                     else rest).append((x, y))
        for x, y in sides:
            m = mid(x, y)
            if (_inside(m, border[0])
                    and not any(_inside(m, h) for h in border[1:])
                    and not any(_on_boundary(m, b, eps) for b in border)):
                piece.append((x, y))
                rest.append((y, x))
        if not piece:
            continue
        attrs, interior = f.attrs, f.interior
        turned = QVector3D.dotProduct(f.normal(), n) < 0
        for e in _face_edges(mesh, f):
            edges[id(e)] = e
        taken = _trace(piece, flat)
        for loop, holes in taken:
            joined = False
            for lp in (loop, *holes):
                for i, x in enumerate(lp):
                    y = lp[(i + 1) % len(lp)]
                    e = mesh.find_edge(x, y)
                    if (id(x), id(y)) not in forward:
                        if e is not None and not edge_is_plain(e):
                            marked.append({"at": [x.position, y.position],
                                           "flags": list(edge_flags(e))})
                    elif e is not None and id(e) not in drawn:
                        seams.append([QVector3D(x.position),
                                      QVector3D(y.position)])
                    else:
                        joined = True
            row = {"loop": [QVector3D(x.position) for x in
                            (loop[::-1] if turned else loop)],
                   "holes": [[QVector3D(x.position) for x in h]
                             for h in holes]}
            if not joined:
                alone = True
                row["attrs"] = copy.deepcopy(attrs)
            rows.append(row)
        mesh.remove_face(f)
        for loop, holes in _trace(rest, flat):
            new = mesh.add_face([x.position for x in
                                 (loop[::-1] if turned else loop)],
                                [[x.position for x in h] for h in holes])
            new.attrs = copy.deepcopy(attrs)
            new.interior = interior
    note = {}
    if len(rows) > 1 or alone or any(r["holes"] for r in rows):
        note["pieces"] = rows
    if seams:
        note["seams"] = seams
    if marked:
        note["lines"] = marked
    if had:
        note["corners"] = had
    return note, list(edges.values())


def _trace(sides, flat) -> list:
    """``[(outer loop, [hole loops])]`` of the regions the directed ``sides``
    (the inside on their left) go round."""
    import math
    out: dict = {}
    for x, y in sides:
        out.setdefault(x, []).append(y)
    loops = []
    while out:
        start = next(iter(out))
        x, y = start, out[start].pop()
        if not out[start]:
            del out[start]
        loop = [x]
        while y is not start:
            loop.append(y)
            ways = out.get(y)
            if not ways:
                break                                  # an open chain
            (px, py), (qx, qy) = flat(x), flat(y)
            back = math.atan2(py - qy, px - qx)

            def turn(z, back=back, qx=qx, qy=qy):
                zx, zy = flat(z)
                return (back - math.atan2(zy - qy, zx - qx)) % (2 * math.pi)

            z = min(ways, key=lambda z: turn(z) or 2 * math.pi)
            ways.remove(z)
            if not ways:
                del out[y]
            x, y = y, z
        if len(loop) >= 3:
            loops.append(loop)
    areas = [_area2d([flat(x) for x in lp]) for lp in loops]
    outers = [(lp, a, []) for lp, a in zip(loops, areas) if a > 1e-10]
    for lp, a in zip(loops, areas):
        if a >= -1e-10:
            continue
        (ax, ay), (bx, by) = flat(lp[0]), flat(lp[1])
        m = ((ax + bx) / 2.0, (ay + by) / 2.0)
        around = [o for o in outers if o[1] > -a
                  and _inside(m, [flat(x) for x in o[0]])]
        if around:
            min(around, key=lambda o: o[1])[2].append(lp)
    return [(lp, holes) for lp, _a, holes in outers]


def _map_was(was, fn) -> dict:
    """``was`` with every list of points mapped by ``fn`` (list to list)."""
    out = {}
    for i, note in (was or {}).items():
        new = dict(note)
        if "pieces" in note:
            new["pieces"] = [{**r, "loop": fn(r["loop"]),
                              "holes": [fn(h) for h in r.get("holes") or ()]}
                             for r in note["pieces"]]
        if "seams" in note:
            new["seams"] = [fn(s) for s in note["seams"]]
        if "lines" in note:
            new["lines"] = [{**r, "at": fn(r["at"])} for r in note["lines"]]
        if "corners" in note:
            new["corners"] = fn(note["corners"])
        out[i] = new
    return out


def intact(mesh, prism) -> bool:
    """Whether the hole ``prism`` cut is still as it was made: every reveal
    in place and nothing drawn across the openings."""
    keep = _kept(prism)
    for i, poly in enumerate(_polygons(prism)):
        if i in keep:
            continue
        if i < 2 and not (i == 1 and prism.get("blind")):
            if _faces_within(mesh, poly):
                return False            # a cap was filled or drawn over
        elif _host_face(mesh, poly) is None and not _faces_within(mesh, poly):
            # A side holds a reveal, or the face of the wall it opened (a
            # door's sill on the wall's foot leaves no face): one of the two.
            if _side_was_open(mesh, poly):
                continue
            return False
    return True


def _side_was_open(mesh, poly) -> bool:
    """A side of the prism lying in the plane of an existing face whose
    region it opened (the sill of a door on a wall's foot): its plane holds
    a face touching it, but none inside it."""
    for f in _coplanar_faces(mesh, poly):
        keys = {_k(p) for p in f.vertices}
        if any(_k(p) in keys for p in poly):
            return True
    return False


def heal(scene, prism) -> bool:
    """Close the hole ``prism`` cut, as if it had never been there. False,
    and nothing touched, when the hole was edited since."""
    mesh = scene.mesh
    if not intact(mesh, prism):
        return False
    centre = _prism_centre(prism)
    keep = _kept(prism)
    was = prism.get("was") or {}
    empty, loose = [], {}
    polys = [p for i, p in enumerate(_polygons(prism)) if i not in keep]
    _weld_outlines(mesh, polys)
    for i, poly in enumerate(_polygons(prism)):
        if i in keep:
            continue
        reveals = _faces_within(mesh, poly)
        for f in reveals:
            loose.update((id(e), e) for e in _face_edges(mesh, f))
            mesh.remove_face(f)
        if not reveals:
            empty.append((i, poly))
    corners, had = [], []
    for i, poly in empty:
        note = was.get(str(i)) or {}
        had += note.get("corners") or ()
        corners += [*_refined(mesh, poly),
                    *(p for r in note.get("pieces") or () for p in r["loop"])]
        _close(mesh, poly, note, centre)
    for e in list(loose.values()):
        if not e.faces and mesh.find_edge(e.v0, e.v1) is e:
            mesh.remove_edge(e)
    _drop_loose(mesh, prism)
    mesh.prune_orphan_vertices()
    _collapse_corners(mesh, corners, had)
    scene.version += 1
    return True


def _collapse_corners(mesh, corners, had) -> None:
    """The ``corners`` of the outline left in the middle of a straight edge
    once the wall is whole again (a door's foot splits the wall's bottom
    edge) — but for those the wall ``had`` before."""
    had = {_k(p) for p in had}
    for p in corners:
        v = mesh.vertex_at(p)
        if (v is not None and _k(v.position) not in had
                and mesh.collapsible_vertex(v)):
            mesh.collapse_vertex(v)


def _close(mesh, poly, note, centre) -> None:
    """Fill the empty polygon ``poly`` of the prism with the faces the
    opening took, each joined to the face it was taken from."""
    from core.mesh import stamp_edge_flags
    rows = note.get("pieces") or [{"loop": list(poly)}]
    for row in rows:
        for p in row["loop"]:
            _ensure_corner(mesh, p, poly)
    seams = [tuple(s) for s in note.get("seams") or ()]
    chords = []
    for p, q in _divisions_met(mesh, poly):
        (seams if _on_outline((p + q) / 2.0, poly) else chords).append((p, q))
    loops = [(_refined(mesh, r["loop"]),
              [_refined(mesh, h) for h in r.get("holes") or ()],
              r.get("attrs")) for r in rows]
    for chord in chords:
        loops = [part for piece in loops for part in _split_piece(piece, chord)]
    added = []
    for loop, holes, attrs in loops:
        face = mesh.add_face(loop, holes or None)
        if attrs:
            face.attrs = copy.deepcopy(attrs)
        if "pieces" not in note:
            _orient(mesh, face, centre, inward=False)
        added.append(face)
    for row in note.get("lines") or ():
        va, vb = (mesh.vertex_at(p) for p in row["at"])
        e = (mesh.find_edge(va, vb)
             if va is not None and vb is not None else None)
        if e is not None:
            stamp_edge_flags(e, row["flags"])
    new = set(added)
    for face in added:
        new.discard(_rejoin(mesh, face, poly, seams, new))


def _weld_outlines(mesh, polys) -> None:
    """Where a corner of one face hangs in the middle of another's side along
    the outlines ``polys`` (a line drawn up to the jamb, after the opening,
    splits the jamb and not the wall), split that side too — closed as it
    is, the hole would leave the wall open there."""
    faces = {id(f): f for p in polys for f in _coplanar_faces(mesh, p)}
    corners = {id(v): v for f in faces.values()
               for lp in (f.loop, *f.hole_loops) for v in lp
               if any(_on_outline(v.position, p) for p in polys)}
    for f in faces.values():
        for lp in (f.loop, *f.hole_loops):
            i = 0
            while i < len(lp):
                va, vb = lp[i], lp[(i + 1) % len(lp)]
                i += 1
                a, b = va.position, vb.position
                if id(va) not in corners or id(vb) not in corners:
                    continue
                hang = [v for v in corners.values()
                        if v is not va and v is not vb
                        and _off_segment(v.position, a, b) <= _PLANE_EPS]
                if not hang:
                    continue
                d = b - a
                mid = min(hang, key=lambda v: QVector3D.dotProduct(
                    v.position - a, d))
                e = mesh.find_edge(va, vb)
                if e is not None:
                    _split_edge(mesh, e, mid.position)
                    continue
                lp.insert(i, mid)        # a side the split left with no edge
                for x, y in ((va, mid), (mid, vb)):
                    half = mesh.find_edge(x, y)
                    if half is not None and f not in half.faces:
                        half.faces.append(f)
                mesh._chunk_dirty = True
                mesh._mut_serial += 1


def _ensure_corner(mesh, p, poly) -> None:
    """A corner at ``p`` of ``poly``'s outline, where a line the opening ran
    over met it: erased since, the edge there is whole and is split again
    (and whole again once the pieces join)."""
    if mesh.vertex_at(p) is not None:
        return
    for a, b in _segments(poly):
        if _off_segment(p, a, b) > _PLANE_EPS:
            continue
        chain = [*_chain(mesh, a, b), b]
        for q, r in zip(chain, chain[1:]):
            if _off_segment(p, q, r) > _PLANE_EPS:
                continue
            vq, vr = mesh.vertex_at(q), mesh.vertex_at(r)
            e = (mesh.find_edge(vq, vr)
                 if vq is not None and vr is not None else None)
            if e is not None:
                _split_edge(mesh, e, p)
            return


def _split_edge(mesh, e, p) -> None:
    """Split ``e`` at ``p``, both halves keeping its flags (its layer)."""
    from core.mesh import edge_flags, stamp_edge_flags
    flags = edge_flags(e)
    for half in mesh.split_edge(e, p):
        stamp_edge_flags(half, flags)


def _split_crossed(mesh, poly) -> None:
    """Split the edges of ``poly``'s plane its outline meets, where it meets
    them. Drawn over them, the outline would split them too, but what the
    planner splits loses its layer."""
    sides = _segments(poly)
    edges = {id(e): e for f in _coplanar_faces(mesh, poly)
             for e in _face_edges(mesh, f)}
    for e in edges.values():
        points = [p for p in poly if _off_segment(p, e.a, e.b) <= _PLANE_EPS]
        d = e.b - e.a
        for a, b in sides:
            s = b - a
            c = QVector3D.crossProduct(d, s)
            if c.lengthSquared() <= 1e-10 * d.lengthSquared() * s.lengthSquared():
                continue
            t = QVector3D.dotProduct(QVector3D.crossProduct(a - e.a, s), c) \
                / c.lengthSquared()
            p = e.a + d * t
            if (0.0 < t < 1.0 and _off_segment(p, a, b) <= _PLANE_EPS
                    and not any((p - q).length() <= _PLANE_EPS for q in points)):
                points.append(p)
        rest = [e]
        for p in points:
            for k, part in enumerate(rest):
                if (min((p - part.a).length(), (p - part.b).length())
                        > _PLANE_EPS
                        and _off_segment(p, part.a, part.b) <= _PLANE_EPS):
                    va, vb = part.v0, part.v1
                    _split_edge(mesh, part, p)
                    m = mesh.vertex_at(p)
                    rest[k:k + 1] = [x for x in (mesh.find_edge(va, m),
                                                 mesh.find_edge(m, vb)) if x]
                    break


def _in_plane(face, p0, n) -> bool:
    return (abs(QVector3D.dotProduct(face.normal(), n)) >= _PARALLEL
            and all(abs(QVector3D.dotProduct(v.position - p0, n)) <= _PLANE_EPS
                    for v in face.loop[:3]))


def _divisions_met(mesh, poly) -> list:
    """``(p, q)`` for every line of the wall the opening interrupts: one that
    divides two faces of its plane reaches the outline at ``p`` and goes on,
    straight, from ``q``. Drawn after the opening was cut, or cut before
    openings kept note of what they ran over."""
    n = _normal(poly)
    ends = []
    for p in _refined(mesh, poly):
        v = mesh.vertex_at(p)
        if v is None:
            continue
        for e in v.edges:
            if len(set(e.faces)) != 2 or len(e.faces) != 2:
                continue
            if not all(_in_plane(f, poly[0], n) for f in e.faces):
                continue
            o = e.other(v).position
            if _on_outline(o, poly) and _on_outline((o + p) / 2.0, poly):
                continue
            ends.append((p, (p - o).normalized()))
    out = []
    for i, (p, d) in enumerate(ends):
        for q, g in ends[i + 1:]:
            w = q - p
            if w.length() < _PLANE_EPS:
                continue
            w = w.normalized()
            if (QVector3D.dotProduct(w, d) > 0.99999
                    and QVector3D.dotProduct(w, g) < -0.99999):
                out.append((p, q))
    return out


def _split_piece(piece, chord) -> list:
    """``(loop, holes, attrs)`` cut along ``chord`` when it joins two of its
    corners through its inside."""
    loop, holes, attrs = piece
    keys = [_k(p) for p in loop]
    try:
        i, j = sorted(keys.index(_k(p)) for p in chord)
    except ValueError:
        return [piece]
    n = _normal(loop)
    u, v = _basis(n)
    mid = (loop[i] + loop[j]) / 2.0
    if (holes or _on_outline(mid, loop) or not _inside(
            _to2d([mid], loop[0], u, v)[0], _to2d(loop, loop[0], u, v))):
        return [piece]
    return [(loop[i:j + 1], [], attrs), (loop[j:] + loop[:i + 1], [], attrs)]


def _rejoin(mesh, face, poly, seams, new):
    """Give ``face`` back to the wall: what the opening cut it from — the
    faces across the outline, where the outline was not already a line of the
    wall — passes it its attrs (paint of both sides, BIM tag, layer), and is
    one face with it again. Faces that differ, and faces a line of the wall
    divides, are left as they are. Returns ``face``."""
    n = _normal(poly)

    def is_seam(e):
        mid = (e.a + e.b) / 2.0
        return any(_off_segment(mid, a, b) <= _PLANE_EPS for a, b in seams)

    across: dict = {}                     # neighbour -> length shared with it
    for e in _face_edges(mesh, face):
        if len(e.faces) != 2 or not _edge_on_outline(e, poly) or is_seam(e):
            continue
        for g in e.faces:
            if g is not face and g not in new and _in_plane(g, poly[0], n):
                across[g] = across.get(g, 0.0) + e.length()
    if not across:
        return face
    order = sorted(across, key=lambda g: -across[g])
    leader = order[0]
    if QVector3D.dotProduct(face.normal(), leader.normal()) < 0:
        face.loop.reverse()
        for h in face.hole_loops:
            h.reverse()
        mesh._chunk_dirty = True
        mesh._mut_serial += 1
    face.attrs = copy.deepcopy(leader.attrs)
    face.interior = leader.interior
    region, lines = [face, leader], {id(e) for e in _face_edges(mesh, leader)}
    for g in order[1:]:
        own = list(_face_edges(mesh, g))
        if (g.attrs != leader.attrs
                or QVector3D.dotProduct(g.normal(), leader.normal()) < _PARALLEL
                or any(id(e) in lines for e in own)):
            continue
        region.append(g)
        lines.update(id(e) for e in own)
    keep = [e for g in region for e in _face_edges(mesh, g) if is_seam(e)]
    merged = mesh.dissolve_coplanar_region(region, keep=keep)
    if merged is not None:
        merged.attrs = copy.deepcopy(face.attrs)
        merged.interior = face.interior
    return face


def _drop_loose(mesh, prism) -> None:
    """Edges of the prism no face uses any more, and their vertices. A line
    of the user's that only touches one of its corners is not one."""
    polys = _polygons(prism)
    corners = [mesh.vertex_at(p) for loop in (prism["a"], prism.get("b") or ())
               for p in loop]
    loose = {id(e): e for v in corners if v is not None for e in v.edges
             if not e.faces and any(_edge_on_outline(e, p) for p in polys)}
    for e in loose.values():
        mesh.remove_edge(e)
    if loose:
        mesh.prune_orphan_vertices()


# ---- Hosts: where a hole is cut ---------------------------------------------
# The wall may be loose geometry, or a group of its own — the usual way to
# keep a wall — and the window or door a component beside it. A HOST is
# where a hole goes: the context's loose mesh (``group`` None), or one of
# the context's containers. Its hole is remembered in the host's own frame,
# so moving the wall and the window together moves the hole with them.
class _Host:
    """``world``: the placement's matrix composed from the context down —
    a wall inside «Ground floor ▸ Walls» sits where its parents put it.
    ``depth`` 0 is a container of the context itself."""

    def __init__(self, scene, group, world=None, depth: int = 0) -> None:
        from PySide6.QtGui import QMatrix4x4
        self.group = group
        self.uid = getattr(group, "uid", None)
        self.depth = depth
        if group is None:
            self.mesh = scene.mesh
            self.frame = QMatrix4x4()
            self.to_world = QMatrix4x4()
        else:
            self.mesh = group.mesh
            if depth == 0:
                world = getattr(group, "xform", None)
            self.to_world = (QMatrix4x4(world) if world is not None
                             else QMatrix4x4())
            axes = getattr(group, "axes", None)
            self.frame = (self.to_world * axes if axes is not None
                          else QMatrix4x4(self.to_world))
        inv, ok = self.to_world.inverted()
        self.to_mesh = inv if ok else QMatrix4x4()
        finv, ok = self.frame.inverted()
        self.from_world = finv if ok else QMatrix4x4()

    def mesh_points(self, world_points) -> list:
        """World points in the host mesh's own coordinates."""
        return [self.to_mesh.map(p) for p in world_points]

    def local_to_mesh(self, local_points) -> list:
        """Points in the host's frame, in its mesh's coordinates."""
        m = self.to_mesh * self.frame
        return [m.map(p) for p in local_points]

    def mesh_to_local(self, mesh_points) -> list:
        """Points of the host mesh, in the host's frame."""
        m = self.from_world * self.to_world
        return [m.map(p) for p in mesh_points]

    def frame_list(self) -> list:
        return [round(x, 7) for x in self.frame.data()]


def _can_host(group) -> bool:
    """A container whose own faces may take a hole: not a window or a door
    itself, not a face-me cutout, not hidden or locked, not 3D text."""
    return not (wants_opening(group) or getattr(group, "billboard", False)
                or getattr(group, "hidden", False)
                or getattr(group, "locked", False)
                or getattr(group, "text3d", None) is not None
                or not group.mesh.faces)


def _bbox(mesh):
    """``(lo, hi)`` of ``mesh``'s vertices, cached on its edit serial."""
    key = getattr(mesh, "_mut_serial", None)
    cached = getattr(mesh, "_opening_bbox", None)
    if cached is not None and key is not None and cached[0] == key:
        return cached[1]
    xs, ys, zs = [], [], []
    for v in mesh.vertices:
        x, y, z = v.position.toTuple()
        xs.append(x)
        ys.append(y)
        zs.append(z)
    box = (((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
           if xs else None)
    try:
        mesh._opening_bbox = (key, box)
    except AttributeError:
        pass
    return box


def _near(box, points, pad) -> bool:
    """Whether every point lies within ``box`` (grown by ``pad``)."""
    if box is None:
        return False
    lo, hi = box
    for p in points:
        for i, c in enumerate(p.toTuple()):
            if c < lo[i] - pad or c > hi[i] + pad:
                return False
    return True


def _depths(group) -> list:
    """The other depths a chosen side's wall face may be at, the likeliest
    first: the component's own origin, then every level its corners lie on,
    from the outermost in. A window rarely ends flat on the wall: a sill, a
    trim or a handle sticks out a few millimetres past the face it was drawn
    against."""
    from core.group import iter_placements
    side = side_of(group)
    inv, ok = _frame(group).inverted()
    if side is None or not ok:
        return []
    nv = QVector3D(*PLANE_SIDES[side])
    levels = set()
    for g, m in iter_placements(group):
        for v in g.mesh.vertices:
            p = v.position
            q = inv.map(m.map(p) if m is not None else QVector3D(p))
            levels.add(round(QVector3D.dotProduct(q, nv), 5))
    if not levels:
        return []
    lo, hi = min(levels), max(levels)
    stored = float(_entry(group)["plane"].get("d", 0.0))
    out = []
    for d in [0.0] + sorted(levels, reverse=True):
        if (lo - _PLANE_EPS <= d <= hi + _PLANE_EPS
                and all(abs(d - x) > _PLANE_EPS for x in [stored] + out)):
            out.append(d)
    return out


def _from_outside(host, prism) -> bool:
    """Whether the prism enters its wall from outside: through it, or into a
    face looking the way the plane does. A face looking the other way is met
    from inside the wall, and only that skin would be cut."""
    if prism.get("b") is not None:
        return True
    face = _host_face(host.mesh, prism["a"])
    return face is not None and QVector3D.dotProduct(
        face.normal(), _normal(prism["a"])) > 0


def find_host(scene, group):
    """``(host, prism in the host mesh's coordinates)`` for what ``group``
    would cut where it stands: the loose geometry first, then the other
    containers of the context. ``(None, None)`` when it sits on no face.

    With a chosen side, when nothing lies at its stored distance the other
    depths of the component are tried (:func:`_depths`)."""
    a = footprint(group)
    if a is not None:
        found = _host_for(scene, group, a)
        if found[0] is not None:
            return found
    for depth in _depths(group):
        a = footprint(group, depth)
        if a is None:
            continue
        found = _host_for(scene, group, a)
        if found[0] is not None and _from_outside(*found):
            return found
    return None, None


def _host_for(scene, group, a):
    """The host and prism the footprint ``a`` of ``group`` cuts, if any."""
    loose = _Host(scene, None)
    limit, blind = _limit(group), depth_of(group)
    prism = plan_in(loose.mesh, a, limit, blind)
    if prism is not None:
        return loose, prism
    for g, m, depth in _placements(scene, skip=group):
        if not _can_host(g):
            continue
        host = _Host(scene, g, m, depth)
        pts = host.mesh_points(a)
        if not _near(_bbox(host.mesh), pts, pad=10 * _PLANE_EPS):
            continue
        prism = plan_in(host.mesh, pts, limit, blind)
        if prism is not None:
            return host, prism
    return None, None


def _placements(scene, skip=None):
    """``(group, world matrix or None, depth)`` of every container of the
    context and every one nested in them, at any depth — leaving out
    ``skip`` and whatever it holds (a window's own parts are not a wall)."""
    for top in context_groups(scene):
        if top is skip:
            continue
        stack = [(top, getattr(top, "xform", None), 0)]
        while stack:
            g, m, depth = stack.pop()
            yield g, m, depth
            for child in getattr(g, "children", None) or ():
                if child is skip:
                    continue
                cm = getattr(child, "xform", None)
                if m is not None:
                    cm = m if cm is None else m * cm
                stack.append((child, cm, depth + 1))


def _find_placement(scene, uid):
    """``(group, world matrix, depth)`` of the container ``uid`` in the
    context, nested or not — None when it is gone. The top level is looked
    at first, without walking any tree."""
    for g in context_groups(scene):
        if getattr(g, "uid", None) == uid:
            return g, getattr(g, "xform", None), 0
    for g, m, depth in _placements(scene):
        if depth and getattr(g, "uid", None) == uid:
            return g, m, depth
    return None


def _host_of(scene, rec) -> Optional[_Host]:
    """The host a record cut in, as it is now — None when it is gone."""
    uid = rec.get("host")
    if uid is None:
        return _Host(scene, None)
    found = _find_placement(scene, uid)
    if found is None:
        return None
    return _Host(scene, *found)


class _Edits:
    """What a follow-up changed, to undo and redo it exactly: each mesh it
    touched (its state before, captured on first touch, and after), and
    each container made unique on the way (a copied wall group shares its
    mesh with the original until it is edited)."""

    def __init__(self) -> None:
        self.meshes: list = []          # [mesh, before, after]
        self._seen: set = set()
        self.groups: list = []          # [group, before, after]

    def touch(self, mesh) -> None:
        if id(mesh) not in self._seen:
            self._seen.add(id(mesh))
            self.meshes.append([mesh, mesh.capture_state(), None])

    def seal(self) -> None:
        for row in self.meshes:
            row[2] = row[0].capture_state()
        for row in self.groups:
            row[2] = _group_state(row[0])

    def any(self) -> bool:
        return bool(self.meshes or self.groups)


def _group_state(g):
    from PySide6.QtGui import QMatrix4x4
    return (g.mesh, QMatrix4x4(g.xform) if g.xform is not None else None,
            QMatrix4x4(g.axes) if g.axes is not None else None,
            list(g.children or ()), g.component)


def _put_group_state(g, st) -> None:
    from PySide6.QtGui import QMatrix4x4
    g.mesh = st[0]
    g.xform = QMatrix4x4(st[1]) if st[1] is not None else None
    g.axes = QMatrix4x4(st[2]) if st[2] is not None else None
    g.children = list(st[3])
    g.component = st[4]


def _shared(scene, host) -> int:
    """How many other placements of the model use ``host``'s mesh — other
    containers sharing it, or the same nested container placed again by
    the copies of a component it belongs to."""
    if host.group is None:
        return 0
    from core.group import iter_placements
    n = 0
    for top in getattr(scene, "groups", None) or ():
        for g, _m in iter_placements(top):
            if g.mesh is host.mesh:
                n += 1
    return max(0, n - 1)


def _ready(scene, host, edits: _Edits, refused: list) -> Optional[_Host]:
    """The host, ready to be cut: a copied group sharing its mesh is made
    unique first (as opening it would); a component with other copies is
    refused — cutting it would cut every copy."""
    if host.group is not None and _shared(scene, host):
        # A component's copies, or a wall nested in something placed more
        # than once (a floor copied as a component): cutting it would cut
        # every copy, and making it unique would rebuild a tree the user
        # did not ask to touch.
        if host.group.is_component() or host.depth:
            refused.append(host.group.name)
            return None
        edits.groups.append([host.group, _group_state(host.group), None])
        host.group.make_unique()
        host = _Host(scene, host.group, None, 0)
    edits.touch(host.mesh)
    return host


def _in_mesh(scene, mesh, fn):
    """Run ``fn`` with the scene's working mesh pointing at ``mesh`` — the
    drawing plan (``build_add_edges``) edits ``scene.mesh``."""
    current = scene.mesh
    scene.mesh = mesh
    try:
        return fn()
    finally:
        scene.mesh = current


def _prism_from(host, rec) -> dict:
    return {"a": host.local_to_mesh([QVector3D(*p) for p in rec["a"]]),
            "b": (host.local_to_mesh([QVector3D(*p) for p in rec["b"]])
                  if rec.get("b") else None),
            "keep": list(rec.get("keep") or ()),
            "blind": bool(rec.get("blind")),
            "was": _map_was(rec.get("was"), lambda pts: host.local_to_mesh(
                [QVector3D(*p) for p in pts]))}


def _cut_at(scene, host, prism, edits, refused):
    """Cut ``prism`` (in the host mesh's coordinates) — the host made
    unique first when it must be. The host it was cut in, or None."""
    host2 = _ready(scene, host, edits, refused)
    if host2 is None:
        return None
    if host2.mesh is not host.mesh:                    # made unique
        prism = {"a": host2.mesh_points([host.to_world.map(p)
                                         for p in prism["a"]]),
                 "b": (host2.mesh_points([host.to_world.map(p)
                                          for p in prism["b"]])
                       if prism.get("b") else None),
                 "blind": prism.get("blind")}
    _in_mesh(scene, host2.mesh, lambda: cut(scene, prism))
    return host2, prism


def _heal_part(scene, rec, edits, refused) -> bool:
    """Close what one part of a record cut (:func:`_cut_part`)."""
    if not rec.get("a"):
        return True
    host = _host_of(scene, rec)
    if host is None:
        return True                       # the wall itself was erased
    if not intact(host.mesh, _prism_from(host, rec)):
        return False
    host = _ready(scene, host, edits, refused)
    if host is None:
        return False
    prism = _prism_from(host, rec)
    return bool(_in_mesh(scene, host.mesh, lambda: heal(scene, prism)))


def _heal_at(scene, rec, edits, refused) -> bool:
    """Close what ``rec`` cut, layer by layer from the last. True when there
    is nothing left to close (or its wall is gone); False when a hole was
    edited by hand."""
    ok = True
    for part in reversed(rec.get("more") or ()):
        ok = _heal_part(scene, part, edits, refused) and ok
    return _heal_part(scene, rec, edits, refused) and ok


# ---- Following the components ------------------------------------------------
def context_groups(scene) -> list:
    """The containers that live where the tools draw now: the open group's
    children, or the model's top level."""
    edit = getattr(scene, "edit_group", None)
    if edit is not None:
        return getattr(edit, "children", None) or ()
    return getattr(scene, "groups", None) or ()


def _frame_list(group) -> list:
    f = _frame(group)
    return [round(x, 7) for x in f.data()]


def _marked(scene) -> list:
    """The containers of the context whose ``ext`` holds an opening entry —
    one quick pass: on a model of 21 000 groups, nearly all with no
    ``ext`` at all, every command pays only this."""
    key = EXT_KEY
    out = [g for g in context_groups(scene)
           if g.ext and key in g.ext]
    for g in out:
        if "ctx" in (g.ext[key].get("made") or ()):
            _settle_in(scene, g)
    return out


# ---- Components of an imported file ------------------------------------------
def _settle_in(scene, group) -> None:
    """Bring the record of a cut made inside a closed container (``ctx``,
    the frame it was written in) to the coordinates the container has now
    that it is open: wherever it was moved meanwhile, the hole went along."""
    from PySide6.QtGui import QMatrix4x4
    rec = made(group)
    if rec is None or "ctx" not in rec:
        return
    frame = getattr(scene, "drawing_frame", None)
    now = QMatrix4x4(frame) if frame is not None else QMatrix4x4()
    was = _matrix_of(rec["ctx"])
    listed = [round(x, 7) for x in now.data()]
    if listed == rec["ctx"]:
        return
    inv, ok = was.inverted()
    if not ok:
        return
    m = now * inv

    def moved(points):
        return [list(m.map(QVector3D(*p)).toTuple()) for p in points]

    rec = dict(rec, ctx=listed, xf=_frame_list(group))
    if rec.get("a") and rec.get("host") is None:
        rec["a"] = moved(rec["a"])
        if rec.get("b"):
            rec["b"] = moved(rec["b"])
        if rec.get("was"):
            rec["was"] = _map_was(rec["was"], moved)
    set_ext_entry(group, dict(_entry(group), made=rec))


#: ``data()`` of the identity, the frame of a context with no axes.
_IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0,
             0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def _matrix_of(data):
    """The matrix whose ``data()`` (by columns) is the list ``data``."""
    from PySide6.QtGui import QMatrix4x4
    return QMatrix4x4(*[float(data[c * 4 + r]) for r in range(4)
                        for c in range(4)])


def mark_imported(group) -> None:
    """Mark ``group``, a component the file it comes from has as cutting."""
    set_ext_entry(group, {"on": True, "outline": LINES})


class _Bench:
    """What :func:`cut` needs of a scene, for a mesh in none."""

    def __init__(self, mesh) -> None:
        self.mesh = mesh
        self.version = 0


def cut_imported(groups, root=None) -> int:
    """Open the holes of the marked components among ``groups`` (the objects
    of an imported file) and of those inside them, as the file shows them:
    each cuts the one face it lies on, among the faces drawn beside it —
    ``root`` holds those of the file itself, a container its own. How many
    were cut.

    The file keeps the whole wall, with the hole only shown; and it cuts a
    face, not a wall: the inner face of a thick one has its own hole or
    none. So this first cut stays in that face, and from then on they are
    cutting components like any other, through the wall when moved."""
    count = 0
    kids = [g for g in groups if wants_opening(g)]
    if kids:
        count += _cut_beside(kids, root.mesh if root is not None else None,
                             root, None)
    done: dict = {}
    stack = list(groups)
    while stack:
        g = stack.pop()
        stack.extend(g.children or ())
        kids = [c for c in g.children or () if wants_opening(c)]
        if not kids:
            continue
        first = done.get(id(g.mesh))
        if first is None:
            # In the container's own coordinates: where its copies stand
            # is each one's, and the mesh is the same in all of them.
            count += _cut_beside(kids, g.mesh, None, _IDENTITY)
            done[id(g.mesh)] = kids
            continue
        for c, like in zip(kids, first):
            rec = made(like)
            if rec is not None and like.mesh is c.mesh:
                set_ext_entry(c, dict(_entry(c), made=dict(
                    copy.deepcopy(rec), uid=c.uid)))
    return count


def _cut_beside(kids, mesh, root, ctx) -> int:
    """Cut ``mesh`` with each of ``kids``, and write their records."""
    count = 0
    host = _Host(None, root) if root is not None else None
    bench = _Bench(mesh) if mesh is not None else None
    for g in kids:
        lines = _lines_outline(g) if bench is not None else None
        prism = None
        if lines and _near(_bbox(mesh), a := [_frame(g).map(p) for p in lines],
                           pad=10 * _PLANE_EPS):
            face = _host_face(mesh, a)
            if face is not None and _covered(mesh, face, a):
                prism = {"a": a, "b": None}
                cut(bench, prism)
                count += 1
        rec = _record(g, None, None)
        if prism is not None:
            if host is not None:
                rec.update(_cut_part(host, prism))
            else:
                rec["a"] = [list(p.toTuple()) for p in prism["a"]]
                if prism.get("keep"):
                    rec["keep"] = list(prism["keep"])
                if prism.get("was"):
                    rec["was"] = _map_was(prism["was"], lambda pts: [
                        list(p.toTuple()) for p in pts])
        if ctx is not None:
            rec["ctx"] = list(ctx)
        set_ext_entry(g, dict(_entry(g), made=rec))
    return count


def records(scene) -> dict:
    """``{uid: (group, made)}`` of every container of the context that has
    cut an opening — what :func:`follow` compares against."""
    out = {}
    for g in _marked(scene):
        rec = made(g)
        if rec is not None:
            out[g.uid] = (g, rec)
    return out


def _record(group, host, prism) -> dict:
    """What ``group`` cut where it stands, in ``host``'s own frame — or,
    with ``prism`` None, that it stood on no face, so the next command does
    not look again until it moves."""
    rec = {"uid": group.uid, "xf": _frame_list(group), "a": None, "b": None,
           "host": None, "hxf": None}
    shape = _shape(group)
    if shape is not None:
        rec["fp"] = shape
        if _rule() != __name__:
            rec["fp_rule"] = _rule()
    if prism is not None:
        rec.update(_cut_part(host, prism))
    return rec


def _cut_part(host, prism) -> dict:
    """What one cut took in one host, in the host's own frame: the part of
    a record that names the wall (:func:`_record`) — a wall of several
    layers has one per layer."""
    part = {"host": host.uid, "hxf": host.frame_list()}
    if host.depth:
        part["nested"] = True
    if prism.get("blind"):
        part["blind"] = True
    part["a"] = [list(p.toTuple()) for p in host.mesh_to_local(prism["a"])]
    part["b"] = ([list(p.toTuple()) for p in host.mesh_to_local(prism["b"])]
                 if prism.get("b") else None)
    if prism.get("keep"):
        part["keep"] = list(prism["keep"])
    if prism.get("was"):
        part["was"] = _map_was(prism["was"], lambda pts: [
            list(p.toTuple()) for p in host.mesh_to_local(pts)])
    return part


#: The most layers a hole goes through, and the thickest the whole wall may
#: be: past either the cut stops, as a single wall stops at MAX_THICKNESS.
MAX_LAYERS = 8
MAX_TOTAL_THICKNESS = 3.0


def _next_host(scene, group, world_a, used, limit, blind=None):
    """``(host, prism)`` for the layer that starts where the last one's cut
    ended (``world_a``, the hole's back loop), or None. ``used`` holds the
    meshes already cut."""
    candidates = []
    loose = _Host(scene, None)
    if id(loose.mesh) not in used:
        candidates.append(loose)
    for g, m, depth in _placements(scene, skip=group):
        if _can_host(g) and id(g.mesh) not in used:
            candidates.append(_Host(scene, g, m, depth))
    for host in candidates:
        pts = host.mesh_points(world_a)
        if host.group is not None and not _near(
                _bbox(host.mesh), pts, pad=10 * _PLANE_EPS):
            continue
        prism = plan_in(host.mesh, pts, limit, blind)
        if prism is not None:
            return host, prism
    return None


def _through_layers(scene, group, host, prism, edits, refused) -> list:
    """Continue a cut through the layers behind the first one: a wall made
    of groups, one per layer, is cut through every layer the hole reaches.
    The record parts of the layers cut after the first."""
    parts = []
    used = {id(host.mesh)}
    total = 0.0
    cap = depth_of(group)
    cur_host, cur = host, prism
    for _ in range(MAX_LAYERS):
        if not cur.get("b"):
            break
        a_w = [cur_host.to_world.map(p) for p in cur["a"]]
        b_w = [cur_host.to_world.map(p) for p in cur["b"]]
        total += (b_w[0] - a_w[0]).length()
        room = (cap if cap is not None else MAX_TOTAL_THICKNESS) - total
        if room <= _PLANE_EPS:
            break
        # With a depth chosen, the layer it ends in is opened that far only.
        found = _next_host(scene, group, b_w, used,
                           room if cap is not None else min(MAX_THICKNESS, room),
                           room if cap is not None else None)
        if found is None:
            break
        done = _cut_at(scene, found[0], found[1], edits, refused)
        if done is None:
            break
        cur_host, cur = done
        used.add(id(cur_host.mesh))
        parts.append(_cut_part(cur_host, cur))
    return parts


#: ``{uid: (contents key, footprint)}``: the last footprint worked out for
#: a container, while what it holds has not changed (see :func:`_shape`).
_SHAPES: dict = {}


def _contents_key(group) -> tuple:
    """What ``group``'s footprint is made from, as it stands in this
    session: every mesh it holds with its edit count, and where it sits.
    Cheap to take; equal keys mean the same footprint."""
    from core.group import iter_placements
    out = []
    for g, m in iter_placements(group):
        mesh = g.mesh
        out.append((id(mesh), getattr(mesh, "_mut_serial", None),
                    len(mesh.faces), tuple(m.data()) if m is not None else None))
    return tuple(out)


def _rule() -> str:
    """Whose :func:`footprint` is in use: an extension may put its own in
    place of it, and outlines by two rules are not to be compared."""
    return getattr(footprint, "__module__", None) or ""


def _shape(group) -> Optional[list]:
    """``group``'s footprint in its OWN frame, rounded — what the record
    keeps, so that a component whose contents change size or shape without
    moving (a dynamic window made wider) gets its hole made again."""
    key = (_rule(), _contents_key(group))
    hit = _SHAPES.get(group.uid)
    if hit is not None and hit[0] == key:
        return hit[1]
    fp = footprint(group)
    shape = None
    if fp is not None:
        inv, ok = _frame(group).inverted()
        if ok:
            shape = [[round(c, 4) for c in inv.map(p).toTuple()]
                     for p in fp]
            if not any(p[2] for p in shape):
                shape = [p[:2] for p in shape]      # on the base plane
    if len(_SHAPES) > 4096:
        _SHAPES.clear()
    _SHAPES[group.uid] = (key, shape)
    return shape


def _stale(scene, g, rec, by_uid) -> bool:
    """Whether ``g``'s record no longer matches: the component moved or
    changed its footprint, or the wall it cut moved or went."""
    if rec.get("xf") != _frame_list(g):
        return True
    # A record from before footprints were kept has none: nothing to compare.
    # Nor with one by another rule: adding or removing an extension must not
    # close the holes already there.
    if ("fp" in rec and rec.get("fp_rule", __name__) == _rule()
            and rec["fp"] != _shape(g)):
        return True
    uid = rec.get("host")
    if rec.get("a") and uid is not None:
        if rec.get("nested"):
            found = _find_placement(scene, uid)
            if found is None:
                return True
            return rec.get("hxf") != _Host(scene, *found).frame_list()
        host = by_uid.get(uid)
        if host is None or rec.get("hxf") != _Host(scene, host).frame_list():
            return True
    for part in rec.get("more") or ():
        found = _find_placement(scene, part.get("host"))
        if found is None or part.get("hxf") != _Host(scene, *found).frame_list():
            return True
    return False


def pending(scene, before: dict) -> bool:
    """Whether anything is out of date after a command, given the records
    taken before it: a cutting container added, moved, unmarked or gone,
    or the wall it cut moved or erased."""
    now = {g.uid: g for g in _marked(scene)}
    if any(uid not in now for uid in before):
        return True
    by_uid = None
    for g in now.values():
        rec, want = made(g), wants_opening(g)
        if want and rec is None:
            return True
        if rec is None:
            continue
        if not want:
            return True
        if rec.get("host") is not None and by_uid is None:
            by_uid = {getattr(x, "uid", None): x
                      for x in context_groups(scene)}
        if _stale(scene, g, rec, by_uid or {}):
            return True
    return False


def bring_up_to_date(scene, before: dict, edits: _Edits) -> tuple:
    """Heal what moved or went, cut what is new or moved. Returns the names
    of the containers whose old hole had been edited by hand and was left
    as it is, and of the shared components that could not be cut."""
    edited, refused = [], []
    now = {g.uid: g for g in _marked(scene)}
    by_uid = {getattr(x, "uid", None): x for x in context_groups(scene)}
    for uid, (g, rec) in before.items():
        if uid not in now and not _heal_at(scene, rec, edits, refused):
            edited.append(g.name)
    for g in now.values():
        rec, want = made(g), wants_opening(g)
        if rec is None and not want:
            continue
        if rec is not None and want and not _stale(scene, g, rec, by_uid):
            continue
        entry = dict(_entry(g))
        entry.pop("made", None)
        if rec is not None and not _heal_at(scene, rec, edits, refused):
            edited.append(g.name)
        if want:
            host, prism = find_host(scene, g)
            more = []
            if host is not None:
                done = _cut_at(scene, host, prism, edits, refused)
                host, prism = done if done is not None else (None, None)
                if host is not None:
                    more = _through_layers(scene, g, host, prism, edits, refused)
            entry["made"] = _record(g, host, prism)
            if getattr(scene, "edit_group", None) is not None:
                # Inside a container: its place now, so the hole is found
                # again when the container is moved and opened another day.
                frame = getattr(scene, "drawing_frame", None)
                entry["made"]["ctx"] = (
                    [round(x, 7) for x in frame.data()] if frame is not None
                    else _IDENTITY)
            if more:
                entry["made"]["more"] = more
        set_ext_entry(g, entry)
    return edited, refused


def _copy_ext(group):
    ext = getattr(group, "ext", None)
    return copy.deepcopy(ext) if ext else None


def _concerned(scene, before: dict) -> dict:
    """``{uid: group}``: the containers of the context that ask for an
    opening or hold a record, and the ones that held one before."""
    out = {g.uid: g for g in _marked(scene)}
    for uid, (g, _r) in before.items():
        out.setdefault(uid, g)
    return out


class FollowOpeningsCommand(Command):
    """The holes brought up to date after a command — already applied when
    built, undone by restoring every mesh it touched, the containers it
    made unique and the containers' ``ext``."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, edits: _Edits, ext_before, ext_after, edited,
                 refused=()) -> None:
        self._edits = edits
        self._ext_before, self._ext_after = ext_before, ext_after
        self.edited = edited
        self.refused = list(refused)

    def _settle(self, scene) -> None:
        scene.version += 1
        if self._edits.groups or any(
                m is not scene.mesh for m, _b, _a in self._edits.meshes):
            from core.history import _dirty_group_chunks
            _dirty_group_chunks(scene)

    def do(self, scene) -> None:
        for g, _b, after in self._edits.groups:
            _put_group_state(g, after)
        for mesh, _b, after in self._edits.meshes:
            mesh.restore_state(after)
        for g, ext in self._ext_after.values():
            g.ext = copy.deepcopy(ext) if ext else None
        self._settle(scene)

    def undo(self, scene) -> None:
        for mesh, before, _a in reversed(self._edits.meshes):
            mesh.restore_state(before)
        for g, before, _a in reversed(self._edits.groups):
            _put_group_state(g, before)
        for g, ext in self._ext_before.values():
            g.ext = copy.deepcopy(ext) if ext else None
        self._settle(scene)


def follow(scene, before: dict) -> Optional[FollowOpeningsCommand]:
    """After a command: bring every opening of the context up to date, as a
    command already applied (for the history to fold into the same step),
    or None when nothing changed."""
    if not pending(scene, before):
        return None
    edits = _Edits()
    ext_before = {uid: (g, _copy_ext(g))
                  for uid, g in _concerned(scene, before).items()}
    try:
        edited, refused = bring_up_to_date(scene, before, edits)
    except Exception:
        for mesh, snap, _a in reversed(edits.meshes):
            mesh.restore_state(snap)
        for g, st, _a in reversed(edits.groups):
            _put_group_state(g, st)
        for g, ext in ext_before.values():
            g.ext = copy.deepcopy(ext) if ext else None
        scene.version += 1
        raise
    edits.seal()
    ext_after = {uid: (g, _copy_ext(g))
                 for uid, (g, _e) in ext_before.items()}
    cmd = FollowOpeningsCommand(edits, ext_before, ext_after, edited, refused)
    if edits.any():
        cmd._settle(scene)
    return cmd


def _contact_depth(scene, group, side: str) -> Optional[float]:
    """How far along ``side``'s normal the face of the wall ``group`` rests
    on lies, in its own axes: the depth its hole is cut from, entering the
    wall from outside. None when that side rests on no wall. ``group``'s
    record is left as it was."""
    n = PLANE_SIDES[side]
    saved = group.ext
    try:
        first = _distance_out(group, n)
        set_ext_entry(group, dict(_entry(group), on=True,
                                  plane={"n": list(n), "d": first}))
        for d in [first] + _depths(group):
            set_ext_entry(group, dict(_entry(group), plane={
                "n": list(n), "d": d}))
            a = footprint(group)
            if a is None:
                continue
            host, prism = _host_for(scene, group, a)
            if host is not None and _from_outside(host, prism):
                return d
        return None
    finally:
        group.ext = saved


class SetCutOpeningCommand(Command):
    """Mark or unmark containers «Cut opening»; the history's follow-up
    then cuts or closes their holes in the same step."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, groups, on: bool) -> None:
        self.groups = list(groups)
        self.on = bool(on)
        self._before = None

    def do(self, scene) -> None:
        self._before = [(g, _copy_ext(g)) for g in self.groups]
        found = self._side_on_the_wall(scene) if self.on else None
        for g in self.groups:
            entry = dict(_entry(g))
            if self.on:
                entry["on"] = True
                if found is not None:
                    side, d = found
                    entry["plane"] = {"n": list(PLANE_SIDES[side]), "d": d}
            else:
                entry.pop("on", None)
            set_ext_entry(g, entry)
        scene.version += 1

    #: The sides tried when the base plane meets no wall, walls first.
    _TRIED = ("back", "front", "right", "left", "bottom", "top")

    def _side_on_the_wall(self, scene):
        """``(side, depth)`` to cut from when the components are marked for
        the first time and their base plane rests on no face: the first side
        that does, at the depth of the wall's face. A frame drawn on a wall
        and made a component keeps the world's axes, its blue one up the
        wall, so its base plane cut into nothing (Marco, 13-12). None keeps
        the base plane: it rests on a face, a side was chosen already, or no
        side rests on one either."""
        if any("plane" in _entry(x) for x in self.groups):
            return None
        g = next((x for x in self.groups if not _entry(x).get("on")), None)
        if g is None:
            return None
        saved = g.ext
        try:
            set_ext_entry(g, dict(_entry(g), on=True))
            if find_host(scene, g)[0] is not None:
                return None
        finally:
            g.ext = saved
        for side in self._TRIED:
            d = _contact_depth(scene, g, side)
            if d is not None:
                return side, d
        return None

    def undo(self, scene) -> None:
        for g, ext in self._before or ():
            g.ext = copy.deepcopy(ext) if ext else None
        scene.version += 1


class SetCutPlaneCommand(Command):
    """Choose the side of each container that is flush with the wall (or,
    with ``side`` None, go back to the base plane). The hole it had is marked
    out of date, so the history's follow-up closes it and cuts the new one in
    the same step; the container is marked «Cut opening» too."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, groups, side: Optional[str]) -> None:
        self.groups = list(groups)
        self.side = side
        self._before = None

    def do(self, scene) -> None:
        self._before = [(g, _copy_ext(g)) for g in self.groups]
        for g in self.groups:
            entry = dict(_entry(g))
            entry["on"] = True
            if self.side is None:
                entry.pop("plane", None)
            else:
                if outline_mode(g) == "box":
                    entry["outline"] = "box"   # kept: it lived in the old plane
                n = PLANE_SIDES[self.side]
                # At the wall's face when that side rests on one, so a copy
                # pasted onto another wall lands on it, not 5 cm into it.
                d = _contact_depth(scene, g, self.side)
                entry["plane"] = {"n": list(n), "d": (
                    _distance_out(g, n) if d is None else d)}
            made_rec = entry.get("made")
            if isinstance(made_rec, dict):
                entry["made"] = dict(made_rec, xf=None)
            set_ext_entry(g, entry)
        scene.version += 1

    def undo(self, scene) -> None:
        for g, ext in self._before or ():
            g.ext = copy.deepcopy(ext) if ext else None
        scene.version += 1


class SetCutOutlineCommand(Command):
    """Choose how the hole's outline is taken, ``"auto"`` or ``"box"``
    (:func:`outline_mode`), for each container. The hole it had is marked
    out of date, so the history's follow-up closes it and cuts the new one
    in the same step; the container is marked «Cut opening» too."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, groups, mode: str) -> None:
        if mode not in OUTLINE_MODES:
            raise ValueError(mode)
        self.groups = list(groups)
        self.mode = mode
        self._before = None

    def do(self, scene) -> None:
        self._before = [(g, _copy_ext(g)) for g in self.groups]
        for g in self.groups:
            entry = dict(_entry(g))
            entry["on"] = True
            plane = entry.get("plane")
            if isinstance(plane, dict) and "outline" in plane:
                entry["plane"] = {k: v for k, v in plane.items()
                                  if k != "outline"}
            if self.mode == "box":
                entry["outline"] = "box"
            else:
                entry.pop("outline", None)
            made_rec = entry.get("made")
            if isinstance(made_rec, dict):
                entry["made"] = dict(made_rec, xf=None)
            set_ext_entry(g, entry)
        scene.version += 1

    def undo(self, scene) -> None:
        for g, ext in self._before or ():
            g.ext = copy.deepcopy(ext) if ext else None
        scene.version += 1


class SetCutDepthCommand(Command):
    """Choose how deep each container's hole is cut, in metres, or ``None``
    for the automatic depth (:func:`depth_of`). The hole it had is marked
    out of date, so the history's follow-up closes it and cuts the new one
    in the same step; the container is marked «Cut opening» too."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, groups, depth: Optional[float]) -> None:
        self.groups = list(groups)
        self.depth = float(depth) if depth else None
        self._before = None

    def do(self, scene) -> None:
        self._before = [(g, _copy_ext(g)) for g in self.groups]
        for g in self.groups:
            entry = dict(_entry(g))
            entry["on"] = True
            if self.depth is None:
                entry.pop("depth", None)
            else:
                entry["depth"] = self.depth
            made_rec = entry.get("made")
            if isinstance(made_rec, dict):
                entry["made"] = dict(made_rec, xf=None)
            set_ext_entry(g, entry)
        scene.version += 1

    def undo(self, scene) -> None:
        for g, ext in self._before or ():
            g.ext = copy.deepcopy(ext) if ext else None
        scene.version += 1


#: The axes a cut can run along, with the side of a component at each end:
#: ``(negative, positive)``. The positive end of Z is the base plane.
AXES = {"x": ("left", "right"), "y": ("front", "back"), "z": ("bottom", None)}


def axis_of(group) -> str:
    """The axis ``group``'s cut runs along: ``"x"``, ``"y"`` or ``"z"``
    (the base plane is Z)."""
    side = side_of(group)
    for axis, ends in AXES.items():
        if side in ends:
            return axis
    return "z"                              # the base plane, or a top face


def side_for_axis(group, axis: str) -> Optional[str]:
    """The side that puts ``group``'s cut along ``axis``, at the same end
    (positive or negative) it has now."""
    side = side_of(group)
    negative = side in ("left", "front", "bottom")
    low, high = AXES[axis]
    return low if negative else high


def flipped_side(group) -> Optional[str]:
    """The side opposite to ``group``'s chosen one; the base plane's opposite
    is the component's bottom (local ``-z``), as the blue axis reversed."""
    cur = side_of(group)
    return _OPPOSITE[cur] if cur else "bottom"


def cutting_targets(scene, selection) -> list:
    """The containers a «Cut opening» toggle acts on: the selected groups
    and components, with every copy of each component."""
    from core.group import Group
    out = []
    seen = set()
    for e in selection:
        if not isinstance(e, Group) or getattr(e, "billboard", False):
            continue
        for g in siblings(scene, e):
            if id(g) not in seen:
                seen.add(id(g))
                out.append(g)
    return out
