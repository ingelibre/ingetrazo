# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linear dimension — a measured annotation between two world points.

A ``Dimension`` records two endpoints ``a``/``b`` and an ``offset`` vector
giving where the dimension line sits relative to the measured segment.

An endpoint placed ON a vertex is **anchored** to it (a dimension belongs to
the geometry it measures): the endpoint reads the vertex's
position live, so scaling, moving or stretching the drawing takes the
dimension along and re-measures it — the first thing a user of DriveMeca's
video missed (2026-09-20, Marco: «dibujamos algo, lo acotamos, después lo
escalamos y la acotación se queda allí, no se redimensiona con el dibujo
y no se actualiza la nueva medición»). A vertex inside a component reads
through its placement's transform, so moving the instance moves the
dimension too. When the vertex is gone (erased, welded away) the endpoint
freezes where it last was. An endpoint snapped to a midpoint, an edge or a
face has no vertex to hold and stays static.

It is an annotation, not geometry: it lives in ``Scene.dimensions`` and is
drawn as a screen-space overlay (extension lines + dimension line + value
label), not in the mesh.

Two kinds, the usual convention: **aligned** (``axis`` is None) — the dimension
line parallel to a–b, measuring its length — and **linear** (``axis`` is
``"x"``/``"y"``/``"z"``) — the dimension line parallel to that axis,
measuring the segment's extent along it, the extension lines square to the
axis. A slanted line dimensioned by pulling the cursor to its SIDE gives
the vertical extent, pulling ABOVE gives the horizontal one, pulling square
off the line gives the aligned length (@pacaeiro, issue #50: «the Dimension
tool should be able to measure aligned (as it does now), but also linear»).
"""
from __future__ import annotations

import math

from PySide6.QtGui import QMatrix4x4, QVector3D


#: Holds an endpoint remembers (see Dimension._live).
_MAX_HOLDS = 8


class VertexAnchor:
    """A hold on one mesh vertex: the vertex, the mesh that registers it
    (to notice when it is gone) and the chain of groups whose transforms
    place it in the world — empty for loose geometry, ``[group]`` for a
    classic group, ``[component, child, …]`` down a nested placement."""

    __slots__ = ("vertex", "mesh", "chain")

    def __init__(self, vertex, mesh, chain=()) -> None:
        self.vertex = vertex
        self.mesh = mesh
        self.chain = tuple(chain)

    def matrix(self):
        """The composed placement transform, or ``None`` when every group
        on the chain keeps its geometry in world coordinates."""
        m = None
        for g in self.chain:
            x = getattr(g, "xform", None)
            if x is None:
                continue
            m = QMatrix4x4(x) if m is None else m * x
        return m

    def alive(self, scene=None) -> bool:
        """Whether the hold still means something: the mesh registers this
        very vertex (not erased, not welded into another one), something
        references it, and — given the scene — the mesh is still part of
        the model: the loose mesh, or a group the scene still lists. A
        group exploded, or grouped into another, leaves its old mesh
        behind with the vertex in it, positions frozen for ever."""
        v = self.vertex
        try:
            # By identity: looked up by POSITION, a vertex passing over
            # another during a Move preview read as gone, and the
            # dimension dropped it (#563).
            if not v.edges or not self.mesh.registers(v):
                return False
        except Exception:  # noqa: BLE001 — a mesh that cannot answer
            return False
        if scene is None:
            return True
        if not self.chain:
            return self.mesh is getattr(scene, "loose_mesh", scene.mesh)
        if self.mesh is not getattr(self.chain[-1], "mesh", None):
            # The group holds another mesh now: entering a component swaps
            # the instance onto a world copy of its definition (placement
            # cleared), leaving swaps it back. Read through the chain, the
            # old mesh would land a placement off (#621).
            return False
        return self.chain[0] in (getattr(scene, "groups", None) or ())

    def last_position(self):
        """Where the vertex stood when the hold died, in world
        coordinates — a vertex welded into the one it landed on keeps
        that very spot — or ``None`` when the hold's own mesh is no
        longer the one its group shows (#621: the old placement would put
        the point off)."""
        if self.chain and self.mesh is not getattr(self.chain[-1], "mesh",
                                                   None):
            return None
        v = self.vertex
        m = self.matrix()
        return m.map(QVector3D(v.position)) if m is not None \
            else QVector3D(v.position)

    def position(self, scene=None):
        """The vertex's world position now — ``None`` once the hold is no
        longer :meth:`alive`, which is the anchor's cue to let go."""
        if not self.alive(scene):
            return None
        v = self.vertex
        m = self.matrix()
        return m.map(QVector3D(v.position)) if m is not None \
            else QVector3D(v.position)


def _may_hold(mesh, local: QVector3D, tol: float) -> bool:
    """Whether ``mesh`` can have a vertex within ``tol`` of ``local``. A
    mesh still deferred (the experimental engine's lazy meshes) answers
    from its source positions, without building a single Python object:
    asking its registry built the whole mesh, and resolving one anchor on a
    3 400-placement model built all 164 of them (2 s on opening a sheet)."""
    from core.mesh import DeferredMesh
    if type(mesh) is not DeferredMesh:
        return True
    d = mesh.__dict__
    src = d.get("_deferred_source")
    if not src or "pos" not in src:
        return True
    pos = src["pos"]
    if not len(pos):
        return False
    box = d.get("_anchor_box")
    if box is None:
        import numpy as np
        a = np.asarray(pos, dtype=np.float64)
        box = d["_anchor_box"] = (a.min(axis=0), a.max(axis=0))
    # The weld can move a point by its own resolution: a margin of a few.
    pad = 4.0 * tol
    p = (local.x(), local.y(), local.z())
    lo, hi = box
    if any(p[i] < lo[i] - pad or p[i] > hi[i] + pad for i in range(3)):
        return False
    import numpy as np
    a = np.asarray(pos, dtype=np.float64)
    near = np.all(np.abs(a - np.array(p)) <= pad, axis=1)
    return bool(near.any())


def _placements_with_inverses(scene) -> list:
    """``[(top_group, placed, inverse or None)]`` for every placement,
    kept while the model does not change: each anchor resolved walked all
    of them and inverted every matrix again."""
    from core.group import iter_placements
    key = (getattr(scene, "version", None), len(getattr(scene, "groups", ()) or ()))
    cached = scene.__dict__.get("_anchor_placements")
    if cached is not None and cached[0] == key:
        return cached[1]
    out = []
    for g in getattr(scene, "groups", None) or ():
        if getattr(g, "billboard", False):
            continue
        for placed, m in iter_placements(g):
            if m is None:
                out.append((g, placed, None))
                continue
            inv, ok = m.inverted()
            if ok:
                out.append((g, placed, inv))
    scene.__dict__["_anchor_placements"] = (key, out)
    return out


def resolve_vertex_anchor(scene, point: QVector3D, tol: float = 1e-4):
    """The vertex sitting at *point* (world), as a :class:`VertexAnchor`,
    or ``None``. Loose geometry first, then every group placement, the
    point taken back into each placement's local coordinates — O(1) per
    mesh through the vertex registry, so a click costs nothing on a big
    model. ``tol`` is the registry's own weld resolution (0.1 mm): a
    point that came through a placement's float32 matrix and back lands
    within a micron of the vertex, which a tighter tolerance rejected on
    far-out coordinates. A lazy mesh is only built when its own points
    say the vertex may be there (:func:`_may_hold`)."""

    def hit(mesh, local):
        if not _may_hold(mesh, local, tol):
            return None
        v = mesh.vertex_at(local)
        if v is None or (v.position - local).length() > tol:
            return None
        if not v.edges:
            # An orphan: a vertex nothing references any more. Make Group
            # moves the geometry into the group's mesh and leaves these
            # behind in the loose one, at the very same spots — so a
            # dimension on a fresh group anchored to the ghost, and the
            # group scaled away from under it (Marco, 2026-09-20: «faltaba
            # en grupo»). A point held by nothing holds nothing.
            return None
        return v

    # The LOOSE mesh, not ``scene.mesh``: inside a group edit that is the
    # open group's, which the loop below finds with its chain — held as
    # loose, the anchor was dead from birth (#621).
    loose = getattr(scene, "loose_mesh", scene.mesh)
    v = hit(loose, QVector3D(point))
    if v is not None:
        return VertexAnchor(v, loose, ())
    for g, placed, inv in _placements_with_inverses(scene):
        local = QVector3D(point) if inv is None else inv.map(QVector3D(point))
        v = hit(placed.mesh, local)
        if v is not None:
            return VertexAnchor(v, placed.mesh, _chain_to(g, placed))
    return None


def _chain_to(root, target) -> tuple:
    """The groups from *root* down to *target* (inclusive) — the transforms
    an anchor composes. Depth-first, like ``iter_placements``."""
    if root is target:
        return (root,)
    for child in getattr(root, "children", None) or ():
        below = _chain_to(child, target)
        if below:
            return (root,) + below
    return ()


_AXIS_VECTORS = {
    "x": QVector3D(1.0, 0.0, 0.0),
    "y": QVector3D(0.0, 1.0, 0.0),
    "z": QVector3D(0.0, 0.0, 1.0),
}

#: A linear dimension is offered only when the segment makes at least this
#: angle with the axis (a near-parallel one reads the same as the aligned
#: dimension) and at most its complement (a near-square one measures
#: nothing). Between those, the two kinds say different things.
_LINEAR_MIN_DEG = 15.0

#: The cursor pulled square off the segment — within this angle of its
#: perpendicular, measured from the midpoint — always asks for the aligned
#: dimension, however far it goes: on a steep line a square pull soon
#: passes the lower endpoint's column, and without this corridor it would
#: turn into the vertical linear one under the drafter's hand.
_ALIGNED_CONE_DEG = 20.0


def _linear_frame(a: QVector3D, b: QVector3D, axis: str | None):
    """``(u, e)`` for a linear dimension along ``axis``: ``u`` the axis and
    ``e`` the extension-line direction — square to ``u``, in the plane of
    the axis and the segment. ``None`` for an aligned dimension, a
    degenerate segment, or a segment that runs along the axis (nothing to
    project; the dimension falls back to aligned)."""
    u = _AXIS_VECTORS.get(axis)
    if u is None:
        return None
    ab = b - a
    length = ab.length()
    if length < 1e-9:
        return None
    d = ab / length
    e = d - u * QVector3D.dotProduct(d, u)
    if e.length() < 1e-6:
        return None
    return u, e / e.length()


class Dimension:
    """See the module docstring. ``a`` and ``b`` read live through their
    anchors; assigning them sets the frozen position (what a rigid
    transform of the whole model does) and keeps the anchor."""

    #: The endpoints that read live through vertex anchors. The angular
    #: dimension adds the second edge's two (``c``, ``d``).
    _ENDS: tuple = ("a", "b")

    def __init__(self, a: QVector3D, b: QVector3D, offset: QVector3D,
                 layer: str | None = None, text: str | None = None,
                 axis: str | None = None, kind: str | None = None,
                 label_outside: bool = False) -> None:
        self._a = QVector3D(a)
        self._b = QVector3D(b)
        #: displacement from the a–b segment to the dimension line
        self.offset = QVector3D(offset)
        #: ``None`` = aligned; ``"x"``/``"y"``/``"z"`` = linear along that
        #: world axis (see the module docstring).
        # Circular dimensions store the centre and a point on the true curve.
        self.kind = kind if kind in ("radius", "diameter") else None
        self.label_outside = label_outside is True and self.kind is not None
        self.axis = axis if self.kind is None and axis in _AXIS_VECTORS else None
        #: Layer (tag) the annotation lives on; ``None`` = default
        #: layer. Scenes hide layers, so a plan scene can show a clean model
        #: and an "Anotaciones" layer can carry the cotas and leader texts.
        self.layer = layer
        #: Custom text (double-click the value to edit it);
        #: ``None`` shows the measured value, and ``<>`` inside the text
        #: stands for it.
        self.text = text
        self.anchor_a: VertexAnchor | None = None
        self.anchor_b: VertexAnchor | None = None
        #: Every hold each endpoint has had, oldest first (see _live).
        self._holds: dict = {k: [] for k in self._ENDS}
        self._scene = None                   # set by bind(); re-binding

    # ---- endpoints ----------------------------------------------------------
    def _hold(self, which: str, anchor) -> None:
        """Make ``anchor`` the endpoint's hold and remember it."""
        setattr(self, "anchor_" + which, anchor)
        if anchor is None:
            return
        holds = self._holds_of(which)
        if not any(h.vertex is anchor.vertex and h.mesh is anchor.mesh
                   for h in holds):
            holds.append(anchor)
            del holds[:-_MAX_HOLDS]

    def _holds_of(self, which: str) -> list:
        holds = getattr(self, "_holds", None)
        if holds is None:
            holds = self._holds = {k: [] for k in self._ENDS}
        return holds.setdefault(which, [])

    def _live(self, which: str) -> QVector3D:
        holds = self._holds_of(which)
        anchor = getattr(self, "anchor_" + which)
        if anchor is None and not holds:
            return getattr(self, "_" + which)
        scene = self._scene
        # The OLDEST hold still alive wins. A push collapsing the measured
        # edge welds its vertex into the one below, and the endpoint takes
        # that one; undo — or the next preview frame of the same drag —
        # brings the first vertex back, and the dimension must go back to
        # it, not stay on the one it fell onto (#254).
        for h in holds:
            p = h.position(scene)
            if p is not None:
                setattr(self, "anchor_" + which, h)
                setattr(self, "_" + which, p)
                return p
        if anchor is not None and anchor not in holds:
            p = anchor.position(scene)
            if p is not None:
                setattr(self, "_" + which, p)
                return p
        # The hold is gone — but the geometry may just have changed
        # hands: Make Group puts new vertices in the group's mesh at
        # the very spots the loose ones stood, Explode the other way
        # round (Marco, 2026-09-20: a cube dimensioned, then cube AND
        # dimension grouped, then scaled — «la cota no sigue»). Look
        # again where the endpoint last was; freeze only when nothing
        # stands there any more.
        frozen = getattr(self, "_" + which)
        again = self._resolve_again(which, scene)
        p = again.position(scene) if again is not None else None
        if p is None:
            setattr(self, "anchor_" + which, None)
            return frozen
        self._hold(which, again)
        setattr(self, "_" + which, p)
        return p

    def _resolve_again(self, which: str, scene):
        """The vertex to hold now that every hold of the endpoint died.
        First where the last hold's vertex died: a vertex welded into the
        one it was moved onto keeps that spot, while the frozen position
        may be older — read before the move — and another vertex may stand
        there by now (#563). Then the frozen position, as before."""
        if scene is None:
            return None
        holds = self._holds_of(which)
        anchor = getattr(self, "anchor_" + which)
        last = holds[-1] if holds else anchor
        frozen = getattr(self, "_" + which)
        if last is not None:
            spot = last.last_position()
            if spot is not None and (spot - frozen).lengthSquared() > 1e-12:
                found = resolve_vertex_anchor(scene, spot)
                if found is not None:
                    return found
        return resolve_vertex_anchor(scene, frozen)

    @property
    def a(self) -> QVector3D:
        return self._live("a")

    @a.setter
    def a(self, value: QVector3D) -> None:
        self._a = QVector3D(value)

    @property
    def b(self) -> QVector3D:
        return self._live("b")

    @b.setter
    def b(self, value: QVector3D) -> None:
        self._b = QVector3D(value)

    def bind(self, scene) -> None:
        """Anchor each endpoint to the vertex under it, if there is one —
        at placement, and again when a document is opened (the .igz keeps
        positions, and the vertex at that very position is the one the
        drafter snapped to)."""
        self._scene = scene
        self._holds = {k: [] for k in self._ENDS}
        if self.kind is not None:
            return
        for which in self._ENDS:
            self._hold(which, resolve_vertex_anchor(
                scene, getattr(self, "_" + which)))

    def refresh_anchors(self, scene) -> None:
        """Re-take a hold that died — the vertex changed meshes — from the
        vertex now standing at the endpoint; the history calls this after
        every command, so a group made and scaled in one breath still
        carries its dimension. An endpoint never anchored stays static."""
        self._scene = scene
        for which in self._ENDS:
            anchor = getattr(self, "anchor_" + which)
            if anchor is None and not self._holds_of(which):
                continue
            if any(h.alive(scene) for h in self._holds_of(which)):
                continue
            if anchor is not None and anchor.alive(scene):
                continue
            self._hold(which, self._resolve_again(which, scene))

    @property
    def anchored(self) -> bool:
        """Every endpoint held by a vertex."""
        return all(getattr(self, "anchor_" + w) is not None
                   for w in self._ENDS)

    def anchor_points(self) -> list:
        """The world positions of the anchored endpoints (0, 1 or 2; up
        to 4 on an angular dimension)."""
        return [getattr(self, w) for w in self._ENDS
                if getattr(self, "anchor_" + w) is not None]

    # ---- geometry -----------------------------------------------------------
    def display_text(self, measured: str) -> str:
        """What the annotation shows: the custom text with ``<>`` swapped
        for the formatted measurement, or the measurement itself."""
        if self.kind is not None:
            measured = ("R" if self.kind == "radius" else "Ø") + measured
        if self.text:
            return self.text.replace("<>", measured)
        return measured

    def value(self) -> float:
        """Measured length (metres): the segment's, or — linear — its extent
        along the axis."""
        if self.kind == "diameter":
            return 2.0 * (self.b - self.a).length()
        frame = _linear_frame(self.a, self.b, self.axis)
        if frame is not None:
            return abs(QVector3D.dotProduct(self.b - self.a, frame[0]))
        return (self.b - self.a).length()

    def label(self) -> str:
        from core.units import fmt_len
        return fmt_len(self.value())

    def perpendicular_offset(self) -> QVector3D:
        """The offset with any component ALONG the measured segment
        removed: the geometry may have turned under an anchored dimension
        since it was placed, and the extension lines must stay square to
        the line (the line itself is parallel to a–b whatever the offset)."""
        frame = _linear_frame(self.a, self.b, self.axis)
        if frame is not None:
            # Linear: only the pull along the extension direction counts.
            e = frame[1]
            return e * QVector3D.dotProduct(self.offset, e)
        ab = self.b - self.a
        length = ab.length()
        if length < 1e-9:
            return QVector3D(self.offset)
        dir_ = ab / length
        along = QVector3D.dotProduct(self.offset, dir_)
        return self.offset - dir_ * along

    # 17.10.26 BastelBaus
    # quick adder, later should be speed optimized
    @property
    def line_point_a(self) -> QVector3D:
        return self.line_points()[0]

    @property
    def line_point_b(self) -> QVector3D:
        return self.line_points()[1]

    def line_points(self) -> tuple[QVector3D, QVector3D]:
        """The dimension line's endpoints. Aligned: ``a``/``b`` shifted by
        the offset. Linear: each endpoint pushed along the extension
        direction until both sit on one line parallel to the axis — the one
        through ``a + offset``."""
        if self.kind == "radius":
            return self.a, self.b
        if self.kind == "diameter":
            return 2.0 * self.a - self.b, self.b
        frame = _linear_frame(self.a, self.b, self.axis)
        if frame is not None:
            _u, e = frame
            t_a = QVector3D.dotProduct(self.offset, e)
            t_b = t_a - QVector3D.dotProduct(self.b - self.a, e)
            return self.a + e * t_a, self.b + e * t_b
        off = self.perpendicular_offset()
        return self.a + off, self.b + off

    def midpoint(self) -> QVector3D:
        ap, bp = self.line_points()
        return (ap + bp) * 0.5

    def label_point(self) -> QVector3D:
        """Where the value text sits: the dimension line's midpoint, or
        past the circle for a radius/diameter whose label goes outside."""
        if self.label_outside:
            return self.b + (self.b - self.a) * 0.25
        return self.midpoint()

    def extension_segments(self, ap, bp):
        if self.kind is None:
            return ((self.a, ap), (self.b, bp))
        if self.label_outside:
            return ((bp, self.label_point()),)
        return ()

    def ends_riding(self, group_ids) -> tuple:
        """Which endpoints (``"a"``, ``"b"``…) hold a vertex placed by one
        of the groups whose ``id`` is in *group_ids* — the ones a transform
        of those groups carries along."""
        return tuple(
            which for which in self._ENDS
            if (an := getattr(self, "anchor_" + which)) is not None
            and any(id(g) in group_ids for g in an.chain))

    def carried(self, m: QMatrix4x4, ends) -> "Dimension":
        """A frozen copy with the endpoints in *ends* taken through *m*:
        what the dimension will read once a groups transform previewed
        through *m* is committed (#621). The offset stays, as the commit
        leaves it; :meth:`line_points` squares it to the new segment."""
        import copy
        c = copy.copy(self)
        for w in self._ENDS:
            p = getattr(self, w)
            setattr(c, "_" + w, m.map(p) if w in ends else QVector3D(p))
            setattr(c, "anchor_" + w, None)
        c.offset = QVector3D(self.offset)
        c._holds = {k: [] for k in self._ENDS}
        c._scene = None
        return c

    def segments(self) -> list:
        """The drawn lines, world ``[(p, q), …]``: what a click picks and
        what the snap engine offers — the two extension lines and the
        dimension line."""
        ap, bp = self.line_points()
        return [*self.extension_segments(ap, bp), (ap, bp)]

    def formatted_value(self, style: dict) -> str:
        """The measurement as the dimension style writes it (no custom
        text): a length, in the style's unit and precision (#374)."""
        from core.units import format_length
        return format_length(self.value(), style.get("units", "m"),
                             int(style.get("decimals", 2)),
                             bool(style.get("show_unit", True)))


    def box_segments(self) -> list:
        """What a selection box must take in (or cross) to pick the
        dimension, and what the snap engine offers on it: the dimension
        line."""
        return [self.line_points()]

    def end_points(self) -> list:
        """Every endpoint's position now, in ``_ENDS`` order."""
        return [QVector3D(getattr(self, w)) for w in self._ENDS]

    def set_ends(self, points) -> None:
        """Set the frozen positions, in ``_ENDS`` order (anchors kept)."""
        for w, p in zip(self._ENDS, points):
            setattr(self, w, QVector3D(p))

    def move_free_ends(self, fn) -> None:
        """Send each endpoint NOT held by a vertex through ``fn``: a held
        one follows its vertex by itself."""
        for w in self._ENDS:
            if getattr(self, "anchor_" + w) is None:
                setattr(self, w, fn(getattr(self, w)))

    def slide_line(self, step: QVector3D) -> None:
        """Move the dimension line by ``step``, minus any component along
        the measured segment — the line stays parallel to it."""
        ab = self.b - self.a
        length = ab.length()
        if length > 1e-9:
            d = ab / length
            step = step - d * QVector3D.dotProduct(step, d)
        self.offset = self.offset + step

    @staticmethod
    def offset_for_cursor(a: QVector3D, b: QVector3D,
                          cursor: QVector3D) -> QVector3D:
        """Offset placing the dimension line through ``cursor`` while staying
        parallel to ``a``–``b``: the component of ``cursor − a`` perpendicular
        to the segment direction."""
        ab = b - a
        length = ab.length()
        if length < 1e-9:
            return cursor - a
        dir_ = ab / length
        to_cursor = cursor - a
        along = QVector3D.dotProduct(to_cursor, dir_)
        return to_cursor - dir_ * along

    @staticmethod
    def placement_for_cursor(a: QVector3D, b: QVector3D,
                             cursor: QVector3D) -> tuple[QVector3D, str | None]:
        """``(offset, axis)`` for the cursor's position — which dimension
        the drafter is asking for, and where its line goes. The usual
        reading: the cursor pulled PAST both endpoints along an axis's
        extension direction asks for the linear dimension along that axis
        (to the side of a slanted line → its vertical extent; above it →
        the horizontal one); pulled square off the segment, anywhere else,
        or past both endpoints in two directions at once (the corner), the
        aligned one. An axis within
        ``_LINEAR_MIN_DEG`` of the segment, or of square to it, is never
        offered: the linear reading would only duplicate or annul the
        aligned one."""
        import math
        ab = b - a
        length = ab.length()
        if length < 1e-9:
            return cursor - a, None
        d = ab / length
        aligned = Dimension.offset_for_cursor(a, b, cursor)
        w = cursor - (a + b) * 0.5
        along = abs(QVector3D.dotProduct(w, d))
        perp = (w - d * QVector3D.dotProduct(w, d)).length()
        if along <= math.tan(math.radians(_ALIGNED_CONE_DEG)) * perp:
            return aligned, None
        lo = math.sin(math.radians(_LINEAR_MIN_DEG))
        hi = math.cos(math.radians(_LINEAR_MIN_DEG))
        best = None                          # (overshoot, axis, offset)
        beyond = 0
        for name in ("x", "y", "z"):
            frame = _linear_frame(a, b, name)
            if frame is None:
                continue
            u, e = frame
            along = abs(QVector3D.dotProduct(d, u))
            if along < lo or along > hi:
                continue
            t = QVector3D.dotProduct(cursor - a, e)
            span = QVector3D.dotProduct(ab, e)
            low, high = min(0.0, span), max(0.0, span)
            over = (low - t) if t < low else (t - high) if t > high else 0.0
            if over <= 1e-9:
                continue
            beyond += 1
            if best is None or over > best[0]:
                best = (over, name, e * t)
        if best is None or beyond > 1:
            return aligned, None
        return best[2], best[1]


# ---- Angular dimension -------------------------------------------------------

#: Two edges closer to parallel than this (degrees) make no angle to
#: dimension: their meeting point runs off to infinity.
ANGLE_MIN_DEG = 0.5

#: Segments of the drawn arc per 90°.
_ARC_STEPS_PER_QUARTER = 12


def _closest_between_lines(p1: QVector3D, d1: QVector3D,
                           p2: QVector3D, d2: QVector3D):
    """The point where the lines ``p1 + s·d1`` and ``p2 + t·d2`` meet —
    the midpoint of their closest approach when they are skew — or
    ``None`` when they are parallel. ``d1``/``d2`` are unit vectors."""
    k = QVector3D.dotProduct(d1, d2)
    den = 1.0 - k * k
    if den < 1e-12:
        return None
    w = p1 - p2
    e1 = QVector3D.dotProduct(d1, w)
    e2 = QVector3D.dotProduct(d2, w)
    s = (k * e2 - e1) / den
    t = (e2 - k * e1) / den
    return (p1 + d1 * s + p2 + d2 * t) * 0.5


class AngleDimension(Dimension):
    """The angle between two edges (or two arms from one vertex), drawn as
    an arc between them with the value on it.

    The first edge runs ``a``→``b``, the second ``c``→``d``; all four read
    live through vertex anchors like a linear dimension's ends, so the
    angle follows the model when it is stretched, turned or scaled. The
    vertex is where the two lines meet — extended past the edges when
    they do not touch. ``offset`` is the vector from that vertex to the
    point the arc passes through: its length is the arc's radius, and the
    sector it falls in picks which of the four angles the two lines make
    is dimensioned (the cursor at placement). A rigid transform carries
    it like a linear dimension's offset.
    """

    _ENDS = ("a", "b", "c", "d")

    def __init__(self, a: QVector3D, b: QVector3D, c: QVector3D,
                 d: QVector3D, offset: QVector3D, layer: str | None = None,
                 text: str | None = None) -> None:
        self._c = QVector3D(c)
        self._d = QVector3D(d)
        self.anchor_c: VertexAnchor | None = None
        self.anchor_d: VertexAnchor | None = None
        super().__init__(a, b, offset, layer=layer, text=text)

    @property
    def c(self) -> QVector3D:
        return self._live("c")

    @c.setter
    def c(self, value: QVector3D) -> None:
        self._c = QVector3D(value)

    @property
    def d(self) -> QVector3D:
        return self._live("d")

    @d.setter
    def d(self, value: QVector3D) -> None:
        self._d = QVector3D(value)

    # ---- geometry -----------------------------------------------------------
    @staticmethod
    def lines_angle_ok(a, b, c, d) -> bool:
        """Whether the edges ``a–b`` and ``c–d`` make an angle to
        dimension: both have a length and they are not parallel."""
        u, v = b - a, d - c
        if u.length() < 1e-9 or v.length() < 1e-9:
            return False
        k = abs(QVector3D.dotProduct(u.normalized(), v.normalized()))
        return k < math.cos(math.radians(ANGLE_MIN_DEG))

    def frame(self, offset: QVector3D | None = None):
        """``(vertex, r1, r2, radius)``: the vertex, the unit directions of
        the two arms the arc runs between, and the arc's radius — or
        ``None`` when the edges have gone parallel or degenerate."""
        a, b, c, d = self.a, self.b, self.c, self.d
        if not self.lines_angle_ok(a, b, c, d):
            return None
        d1 = (b - a).normalized()
        d2 = (d - c).normalized()
        v = _closest_between_lines(a, d1, c, d2)
        if v is None:
            return None
        w = QVector3D(self.offset if offset is None else offset)
        n = QVector3D.crossProduct(d1, d2).normalized()
        w = w - n * QVector3D.dotProduct(w, n)        # into the arms' plane
        # w = x·d1 + y·d2: the signs say which sector the point is in.
        k = QVector3D.dotProduct(d1, d2)
        w1 = QVector3D.dotProduct(w, d1)
        w2 = QVector3D.dotProduct(w, d2)
        den = 1.0 - k * k
        x = (w1 - k * w2) / den
        y = (w2 - k * w1) / den
        r1 = d1 if x >= 0.0 else -d1
        r2 = d2 if y >= 0.0 else -d2
        return v, r1, r2, w.length()

    def vertex(self) -> QVector3D | None:
        f = self.frame()
        return None if f is None else f[0]

    def value(self) -> float:
        """The angle, in degrees (0–180)."""
        f = self.frame()
        if f is None:
            return 0.0
        k = max(-1.0, min(1.0, QVector3D.dotProduct(f[1], f[2])))
        return math.degrees(math.acos(k))

    def label(self) -> str:
        from core.units import fmt_angle_deg
        return fmt_angle_deg(self.value())

    def formatted_value(self, style: dict) -> str:
        """The angle in the document's angle unit and precision — what the
        Protractor shows."""
        return self.label()

    @staticmethod
    def _arc_at(t: float, f) -> QVector3D:
        v, r1, r2, radius = f
        perp = (r2 - r1 * QVector3D.dotProduct(r2, r1)).normalized()
        return v + (r1 * math.cos(t) + perp * math.sin(t)) * radius

    def arc_points(self) -> list:
        """The arc, world points from the first arm to the second."""
        f = self.frame()
        if f is None or f[3] < 1e-9:
            return []
        theta = math.radians(self.value())
        n = max(2, int(math.ceil(
            theta / (math.pi / 2) * _ARC_STEPS_PER_QUARTER)))
        return [self._arc_at(theta * i / n, f) for i in range(n + 1)]

    @staticmethod
    def _extension(p: QVector3D, q: QVector3D, v: QVector3D,
                   ray: QVector3D, radius: float):
        """The extension line along ``ray`` from the edge ``p–q`` out to
        the arc (or from the arc in to the edge), or ``None`` when the arc
        already crosses the edge."""
        tp = QVector3D.dotProduct(p - v, ray)
        tq = QVector3D.dotProduct(q - v, ray)
        lo, hi = max(0.0, min(tp, tq)), max(0.0, tp, tq)
        if radius > hi + 1e-9:
            return v + ray * hi, v + ray * radius
        if radius < lo - 1e-9:
            return v + ray * radius, v + ray * lo
        return None

    def extension_lines(self) -> list:
        """The lines that carry each edge out (or in) to the arc."""
        f = self.frame()
        if f is None:
            return []
        v, r1, r2, radius = f
        out = []
        for (p, q), ray in (((self.a, self.b), r1), ((self.c, self.d), r2)):
            seg = self._extension(p, q, v, ray, radius)
            if seg is not None:
                out.append(seg)
        return out

    def segments(self) -> list:
        pts = self.arc_points()
        return self.extension_lines() + list(zip(pts, pts[1:]))

    def line_points(self) -> tuple[QVector3D, QVector3D]:
        """The arc's two ends (what a caller that only knows linear
        dimensions reads as «the dimension line»)."""
        pts = self.arc_points()
        if not pts:
            return QVector3D(self.a), QVector3D(self.c)
        return pts[0], pts[-1]

    def midpoint(self) -> QVector3D:
        """The middle of the arc — where the value sits."""
        f = self.frame()
        if f is None:
            return (self.a + self.c) * 0.5
        return self._arc_at(math.radians(self.value()) * 0.5, f)

    def perpendicular_offset(self) -> QVector3D:
        return QVector3D(self.offset)

    def box_segments(self) -> list:
        pts = self.arc_points()
        return list(zip(pts, pts[1:]))

    def slide_line(self, step: QVector3D) -> None:
        """Move the arc with the hand: the point it passes through goes
        along by ``step`` (a larger or smaller radius, another sector)."""
        self.offset = self.offset + step
