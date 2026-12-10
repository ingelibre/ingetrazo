# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Position Texture: the classic fixed pins on one face (Rafael's review of
2026-09-10, C1: «no encontré manera de cambiar la escala a la textura»).

Right-click a textured face ▸ Texture ▸ Position. The image shows with a
dotted tile grid and four pins on the corners of the tile under the cursor:

* **red** — drag to MOVE the texture (dragging the texture itself does the
  same);
* **green** — drag to SCALE and ROTATE about the red pin. A small
  protractor appears on the red pin while you drag (Rafael, 2026-09-16:
  «te bloquea a los 0, a los 45 y a los 90… si no es como un poco a ojo»;
  Marco brought captures and a recording): a small disc of
  fixed screen size with the start arm across it, the wedge swept, a
  square on each arm, the current arm dashed through the green pin, and
  the angle in the Measurements box. The rotation is free; Ctrl while
  dragging steps it by 5° from where the drag began, and a typed angle is
  exact (the 0, 45 and 90 Rafael could not hit by eye) — during the drag,
  after it, or with no drag at all. To turn WITHOUT scaling, hold Shift, or
  keep the cursor by the dashed arc the pin starts on: near it the pin holds
  to the arc and the tile keeps its size, away from it the texture scales;
* **blue** — drag to SCALE vertically and SHEAR (red and green stay);
* a pin dragged or set down near a corner of the face or the middle of
  one of its edges holds there — with a mark on the
  point, as the drawing tools show it (a YouTube review of 0.6.1, #1308:
  «the texture map placement anchors don't snap to vertices or
  corners»). Ctrl lets go;
* the fourth corner (perspective distort) has no pin: the engine maps
  textures with an affine map per face (what every exporter writes), and a
  handle that does nothing only confuses.

Each pin is a disc with a white symbol of what it does — four arrows, a
turning arrow, a slanted tile — and says its name under the cursor.

A single click on a pin LIFTS it: it floats with the cursor, without
changing the texture, and the next click sets it down — the way to put the
red pin on a corner of the face before scaling from there. Right-click
inside the tool: Done, Reset, Flip, Rotate, Undo. Enter or a click outside
the face finishes; Esc first restores the position (and stays), a second
Esc leaves without changes.

The result is the face's world→UV affine map (``attrs["texture"]["uvw"]``,
see :func:`core.texture.face_uv_axes`): the viewport, the .skp/.dae/.obj
writers and the paint sampler all read that one map, so what is placed
here is what any .skp reader shows for the same file.
"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D

from core.i18n import tr
from core.texture import face_uv_axes
from tools.base import Tool, ToolContext

PIN_MOVE, PIN_SCALE_ROTATE, PIN_SCALE_SHEAR, PIN_DISTORT = range(4)

#: RGB of each pin, in the usual order: red, green, blue, yellow.
PIN_COLORS = ((0.86, 0.22, 0.27), (0.16, 0.62, 0.36),
              (0.20, 0.40, 0.78), (0.95, 0.78, 0.20))
#: What each pin says under the cursor (the fourth corner has no pin).
PIN_NAMES = ("Move", "Rotate and scale", "Stretch and slant")
#: The second line of the green one.
TURN_HINT = "Shift: rotate only · Ctrl: every 5° · or type the angle"


def _plane_basis(gu: QVector3D, gv: QVector3D, normal: QVector3D):
    """The tile axes ``(e_u, e_v)`` dual to the map's gradients within the
    face plane: ``gu·e_u = 1, gu·e_v = 0, gv·e_v = 1, gv·e_u = 0``, so one
    tile spans ``e_u`` along U and ``e_v`` along V. ``None`` when the map
    is degenerate."""
    n = QVector3D(normal)
    if n.lengthSquared() < 1e-18:
        return None
    n = n.normalized()
    gu = gu - n * QVector3D.dotProduct(gu, n)
    gv = gv - n * QVector3D.dotProduct(gv, n)
    g11 = QVector3D.dotProduct(gu, gu)
    g12 = QVector3D.dotProduct(gu, gv)
    g22 = QVector3D.dotProduct(gv, gv)
    det = g11 * g22 - g12 * g12
    if abs(det) < 1e-24:
        return None
    return ((gu * g22 - gv * g12) / det, (gv * g11 - gu * g12) / det)


def _gradients(e_u: QVector3D, e_v: QVector3D):
    """Inverse of :func:`_plane_basis`: the map's gradients from the tile
    axes. ``None`` when the axes are (nearly) parallel."""
    g11 = QVector3D.dotProduct(e_u, e_u)
    g12 = QVector3D.dotProduct(e_u, e_v)
    g22 = QVector3D.dotProduct(e_v, e_v)
    det = g11 * g22 - g12 * g12
    if abs(det) < 1e-24:
        return None
    return ((e_u * g22 - e_v * g12) / det, (e_v * g11 - e_u * g12) / det)


def _rotated(vec: QVector3D, axis: QVector3D, angle: float) -> QVector3D:
    """Rodrigues: ``vec`` turned by ``angle`` radians about unit ``axis``."""
    c, s = math.cos(angle), math.sin(angle)
    return (vec * c + QVector3D.crossProduct(axis, vec) * s
            + axis * (QVector3D.dotProduct(axis, vec) * (1.0 - c)))


class TextureMap:
    """The working placement: an anchor ``R`` carrying UV ``(u_r, v_r)`` and
    the tile axes ``e_u``/``e_v`` on the face plane. Everything the pins do
    is an edit of these; the face's ``uvw`` is read back from them."""

    __slots__ = ("R", "uv", "e_u", "e_v")

    def __init__(self, R, uv, e_u, e_v) -> None:
        self.R = QVector3D(R)
        self.uv = (float(uv[0]), float(uv[1]))
        self.e_u = QVector3D(e_u)
        self.e_v = QVector3D(e_v)

    def copy(self) -> "TextureMap":
        return TextureMap(self.R, self.uv, self.e_u, self.e_v)

    def world(self, u: float, v: float) -> QVector3D:
        return (self.R + self.e_u * (u - self.uv[0])
                + self.e_v * (v - self.uv[1]))

    def uv_of(self, p: QVector3D):
        g = _gradients(self.e_u, self.e_v)
        if g is None:
            return self.uv
        d = p - self.R
        return (self.uv[0] + QVector3D.dotProduct(g[0], d),
                self.uv[1] + QVector3D.dotProduct(g[1], d))

    def uvw(self) -> list | None:
        """``[gu.xyz, cu, gv.xyz, cv]`` — the face's world→UV affine map."""
        g = _gradients(self.e_u, self.e_v)
        if g is None:
            return None
        gu, gv = g
        cu = self.uv[0] - QVector3D.dotProduct(gu, self.R)
        cv = self.uv[1] - QVector3D.dotProduct(gv, self.R)
        return [gu.x(), gu.y(), gu.z(), cu, gv.x(), gv.y(), gv.z(), cv]

    @staticmethod
    def from_face(face, tex: dict, at: QVector3D | None = None):
        """The face's current map, anchored at the tile corner below
        ``at`` (the click point) — where the red pin classically goes."""
        normal = face.normal()
        gu, cu, gv, cv = face_uv_axes(tex, normal)
        basis = _plane_basis(gu, gv, normal)
        if basis is None:
            return None
        e_u, e_v = basis
        pts = list(face.vertices)
        if at is None:
            at = QVector3D()
            for p in pts:
                at += p
            at /= float(max(len(pts), 1))
        u = QVector3D.dotProduct(gu, at) + cu
        v = QVector3D.dotProduct(gv, at) + cv
        u0, v0 = math.floor(u), math.floor(v)
        R = at + e_u * (u0 - u) + e_v * (v0 - v)
        return TextureMap(R, (u0, v0), e_u, e_v)


class TexturePositionTool(Tool):
    name = "Position Texture"
    icon = "texture_position"
    uses_snap = False
    vcb_label = "Angle"
    #: The viewport shows this Qt cursor while the tool is active (a
    #: hand) — the tool has no drawn icon cursor.
    qt_cursor = Qt.OpenHandCursor
    #: Opacity of the live preview (the texture shows translucent
    #: with the dotted tile grid over it).
    preview_opacity = 0.75
    #: Pixel radius that grabs a pin.
    GRAB_PX = 14.0
    #: Press/release closer than this is a click (lifts a pin), not a drag.
    CLICK_PX = 4.0
    #: Pin radius, px, and the reach of the white symbol inside it.
    PIN_PX = 12.0
    SYMBOL_PX = 6.5
    #: How near the arc the green pin starts on, on screen, the pin holds to
    #: it and the texture turns without scaling.
    ARC_PX = 10.0
    #: A small protractor on the red pin while the green one
    #: drags: a disc of fixed SCREEN radius. The rotation is free, as the
    #: hand turns it; with Ctrl it steps by STEP_DEG from the drag's start.
    DISC_PX = 30.0
    STEP_DEG = 5.0
    #: How near on screen a pin's spot must come to a corner or an edge
    #: middle of the face to hold to it. Not to the edges themselves: the
    #: green pin's turn would stick to them along every side.
    SNAP_PX = 10.0

    def __init__(self) -> None:
        self.face = None
        self.side = "front"
        self._tex0: dict | None = None
        self._entry: TextureMap | None = None
        self.map: TextureMap | None = None
        self.pin_uv: list[tuple[float, float]] = []
        self._lifted: int | None = None
        self._lifted_pos: QVector3D | None = None
        self._drag = None            # ("pin", i, state0) | ("texture", state0)
        self._drag_start: QVector3D | None = None
        self._press_px = None
        self._moved = False
        self._undo: list[tuple[TextureMap, list]] = []
        self._hover_pin: int | None = None
        #: While the green pin drags: the rotation swept since the drag
        #: began (deg, as the Measurements box shows it), None otherwise;
        #: whether that value sits on a 5° step; and the cursor's distance
        #: from the pivot in pixels.
        self._sweep_deg: float | None = None
        self._on_tick = False
        self._pivot_px_dist = 0.0
        self._ctrl = False               # Ctrl held: 5° steps, no corners
        self._turn_only = False          # Shift held: rotate, never scale
        self._on_arc = False             # the green drag keeps the size
        self._scale = 1.0                # what it scales by
        #: The last turn, for a typed angle to redo: the placement it began
        #: from, its scale and its sweep. Any other edit forgets it.
        self._last_turn: tuple[TextureMap, float, float] | None = None
        #: The point a pin holds to and what it is ("corner", "middle"),
        #: or None — drawn as the drawing tools draw it.
        self._held: tuple[QVector3D, str] | None = None
        self._cursor: QVector3D | None = None
        self._viewport = None
        self._esc_armed = False
        self._plane = None

    # ---- Entry ----------------------------------------------------------------
    @staticmethod
    def side_texture(face, side: str):
        """The image texture dict of ``face``'s ``side`` ("front"/"back"),
        or ``None``. A back painted as a mirror of the front (``True``)
        has no texture of its own."""
        attrs = getattr(face, "attrs", None) or {}
        if side == "back":
            back = attrs.get("back")
            tex = back.get("texture") if isinstance(back, dict) else None
        else:
            tex = attrs.get("texture")
        if not tex or not tex.get("path"):
            return None
        return tex

    def begin(self, viewport, face, at: QVector3D | None = None,
              side: str = "front") -> bool:
        """Start positioning the texture of ``face``'s ``side`` with the
        pins on the tile under ``at``. Returns False when that side has no
        image texture. The back side projects with the same plane basis as
        the front (the renderer builds both from the face normal), so one
        map serves either; only where it is stored differs."""
        tex = self.side_texture(face, side)
        if tex is None:
            return False
        self.side = side
        m = TextureMap.from_face(face, tex, at)
        if m is None:
            return False
        self.face = face
        self._viewport = viewport
        self._tex0 = dict(tex)
        self._entry = m.copy()
        self.map = m
        u0, v0 = m.uv
        self.pin_uv = [(u0, v0), (u0 + 1.0, v0), (u0, v0 + 1.0),
                       (u0 + 1.0, v0 + 1.0)]
        self._undo = []
        self._lifted = None
        self._drag = None
        self._esc_armed = False
        self._last_turn = None
        n = face.normal()
        self._plane = (QVector3D(face.vertices[0]), n.normalized()
                       if n.lengthSquared() > 1e-18 else QVector3D(0, 0, 1))
        self._sweep_deg = None
        suppress = getattr(viewport, "set_suppressed_faces", None)
        if suppress is not None:
            suppress({face})
        flash = getattr(viewport, "flash_status", None)
        if flash is not None:
            flash(tr("Drag the texture or a pin — red moves, green scales and "
                     "rotates, blue scales and shears. Enter finishes."), 6000)
        update = getattr(viewport, "update", None)
        if update is not None:
            update()
        return True

    @property
    def active(self) -> bool:
        return self.face is not None and self.map is not None

    @property
    def dragging(self) -> bool:      # keeps Esc inside the tool (viewport rule)
        return self.active

    # ---- Lifecycle ------------------------------------------------------------
    def on_activate(self, viewport) -> None:
        self._viewport = viewport

    def on_deactivate(self, viewport) -> None:
        self._leave(viewport)

    def _leave(self, viewport) -> None:
        suppress = getattr(viewport, "set_suppressed_faces", None)
        if suppress is not None:
            suppress(set())
        self.face = None
        self.map = None
        self._entry = None
        self._tex0 = None
        self._drag = None
        self._lifted = None
        self._undo = []
        self._hover_pin = None
        self._esc_armed = False

    def _exit(self, viewport) -> None:
        """Back to Select (the classic tool returns to the previous one)."""
        self._leave(viewport)
        win = viewport.window() if hasattr(viewport, "window") else None
        activate = getattr(win, "_activate_tool", None)
        if activate is not None:
            activate("select")
        else:
            set_tool = getattr(viewport, "set_active_tool", None)
            if set_tool is not None:
                set_tool(None)
        update = getattr(viewport, "update", None)
        if update is not None:
            update()

    # ---- Geometry helpers -----------------------------------------------------
    def pins(self) -> list[QVector3D]:
        """World position of the four pins (a lifted one floats)."""
        if self.map is None:
            return []
        out = [self.map.world(u, v) for u, v in self.pin_uv]
        if self._lifted is not None and self._lifted_pos is not None:
            out[self._lifted] = QVector3D(self._lifted_pos)
        return out

    def _on_plane(self, viewport, screen) -> QVector3D | None:
        """The cursor's point on the face plane."""
        if self._plane is None or screen is None:
            return None
        ray = getattr(viewport, "_pixel_to_ray", None)
        hit = getattr(viewport, "_ray_plane", None)
        if ray is None or hit is None:
            return None
        origin, direction = ray(screen.x(), screen.y())
        if origin is None:
            return None
        return hit(origin, direction, self._plane[0], self._plane[1])

    def _outline(self) -> list[tuple[QVector3D, QVector3D]]:
        """The face's edges, holes included, as world segments."""
        out = []
        for loop in (self.face.vertices, *getattr(self.face, "holes", ())):
            pts = [QVector3D(p) for p in loop]
            out.extend(zip(pts, pts[1:] + pts[:1]))
        return out

    def _hold(self, viewport, want: QVector3D | None):
        """``want``, held to the corner or the edge middle of the face
        that is within SNAP_PX of it on screen — a corner first, as the
        drawing tools rank them; ``want`` itself when none is (or with
        Ctrl). Notes what it held to for the overlay."""
        self._held = None
        to_px = getattr(viewport, "_world_to_pixel", None)
        if want is None or to_px is None or self._ctrl \
                or self.face is None:
            return want
        w = to_px(want)
        if w is None:
            return want
        edges = self._outline()

        def nearest(points):
            best = None
            for q in points:
                pq = to_px(q)
                if pq is None:
                    continue
                d = math.hypot(pq[0] - w[0], pq[1] - w[1])
                if d <= self.SNAP_PX and (best is None or d < best[0]):
                    best = (d, q)
            return None if best is None else best[1]

        for kind, points in (("corner", [a for a, _b in edges]),
                             ("middle", [(a + b) * 0.5 for a, b in edges])):
            q = nearest(points)
            if q is not None:
                self._held = (QVector3D(q), kind)
                return QVector3D(q)
        return want

    def _held_drag_point(self, viewport, p: QVector3D) -> QVector3D:
        """The cursor point for a pin drag, moved so that the PIN lands on
        what it holds to: the red pin follows the cursor's offset from
        where it was grabbed, the green and blue go to the cursor."""
        _k, pin, m0, uv0 = self._drag
        if pin == PIN_MOVE:
            start = m0.world(*uv0[PIN_MOVE])
            spot = start + (p - self._drag_start)
            held = self._hold(viewport, spot)
            return p + (held - spot)
        if pin == PIN_SCALE_ROTATE and self._turn_only:
            self._held = None            # a corner would ask for a scale
            return p
        return self._hold(viewport, p)

    def _pin_at(self, viewport, screen) -> int | None:
        to_px = getattr(viewport, "_world_to_pixel", None)
        if to_px is None or screen is None:
            return None
        best = None
        for i, p in enumerate(self.pins()[:PIN_DISTORT]):
            q = to_px(p)
            if q is None:
                continue
            d = math.hypot(q[0] - screen.x(), q[1] - screen.y())
            if d <= self.GRAB_PX and (best is None or d < best[0]):
                best = (d, i)
        return None if best is None else best[1]

    def _on_face(self, viewport, screen) -> bool:
        pick = getattr(viewport, "pick_face", None)
        if pick is None or screen is None:
            return True
        return pick(screen.x(), screen.y()) is self.face

    # ---- Mouse ----------------------------------------------------------------
    def on_click(self, ctx: ToolContext) -> None:
        if not self.active:
            return
        vp = ctx.viewport
        self._viewport = vp
        self._press_px = ctx.screen
        self._moved = False
        self._esc_armed = False
        if self._lifted is not None:
            # Set the floating pin down: it now holds the UV under it.
            self._ctrl = bool(ctx.modifiers & Qt.ControlModifier)
            p = self._hold(vp, self._on_plane(vp, ctx.screen))
            if p is not None:
                self.pin_uv[self._lifted] = self.map.uv_of(p)
                self._last_turn = None
            self._held = None
            self._lifted = None
            self._lifted_pos = None
            self._drag = None
            vp.update()
            return
        pin = self._pin_at(vp, ctx.screen)
        if pin is not None:
            self._drag = ("pin", pin, self.map.copy(), list(self.pin_uv))
            self._drag_start = self._on_plane(vp, ctx.screen)
            return
        if self._on_face(vp, ctx.screen):
            self._drag = ("texture", self.map.copy(), list(self.pin_uv))
            self._drag_start = self._on_plane(vp, ctx.screen)
            return
        # A click outside the face: Done.
        self.commit(vp)

    def on_hover(self, ctx: ToolContext) -> None:
        if not self.active:
            return
        vp = ctx.viewport
        self._viewport = vp
        p = self._on_plane(vp, ctx.screen)
        self._cursor = p
        if self._press_px is not None and not self._moved and ctx.screen is not None:
            if (math.hypot(ctx.screen.x() - self._press_px.x(),
                           ctx.screen.y() - self._press_px.y()) > self.CLICK_PX):
                self._moved = True
        if self._lifted is not None:
            self._ctrl = bool(ctx.modifiers & Qt.ControlModifier)
            p = self._hold(vp, p)
            if p is not None:
                self._lifted_pos = p
            vp.update()
            return
        if self._drag is not None and self._moved and p is not None \
                and self._drag_start is not None:
            self._ctrl = bool(ctx.modifiers & Qt.ControlModifier)
            self._turn_only = bool(ctx.modifiers & Qt.ShiftModifier)
            self._pivot_px_dist = self._px_from_pivot(vp, ctx.screen)
            if self._drag[0] == "pin":
                p = self._held_drag_point(vp, p)
            self._apply_drag(p)
            vp.update()
            return
        self._hover_pin = self._pin_at(vp, ctx.screen)
        vp.update()

    def on_release(self, viewport) -> None:
        if not self.active or self._drag is None:
            self._press_px = None
            return
        drag = self._drag
        self._drag = None
        self._press_px = None
        sweep = self._sweep_deg          # only the green pin sweeps
        self._sweep_deg = None
        self._on_arc = False
        self._held = None
        if not self._moved:
            if drag[0] == "pin":
                # A click on a pin lifts it: it floats with the
                # cursor and the next click sets it down.
                self._lifted = drag[1]
                self._lifted_pos = self.pins()[drag[1]]
                viewport.flash_status(
                    tr("Pin lifted — click where it should sit."), 3000)
            return
        # A finished drag is one undoable step inside the tool.
        before = drag[2] if drag[0] == "pin" else drag[1]
        before_uv = drag[3] if drag[0] == "pin" else drag[2]
        self._undo.append((before, before_uv))
        self._last_turn = ((before.copy(), self._scale, sweep)
                           if sweep is not None else None)
        viewport.update()

    def _apply_drag(self, p: QVector3D) -> None:
        kind = self._drag[0]
        if kind == "texture":
            m0 = self._drag[1]
            delta = p - self._drag_start
            self.map = m0.copy()
            self.map.R = m0.R + delta
            return
        _k, pin, m0, _uv0 = self._drag
        if pin == PIN_MOVE:
            delta = p - self._drag_start
            self.map = m0.copy()
            self.map.R = m0.R + delta
        elif pin == PIN_SCALE_ROTATE:
            self.map = self._scale_rotate(m0, p)
        elif pin == PIN_SCALE_SHEAR:
            self.map = self._scale_shear(m0, p)

    def _scale_rotate(self, m0: TextureMap, p: QVector3D) -> TextureMap:
        """The similarity about the red pin that takes the green pin to
        ``p``: rotation in the face plane plus uniform scale — or rotation
        alone with Shift or by the arc (:meth:`_keeps_scale`)."""
        R = m0.world(*self.pin_uv[PIN_MOVE])
        G = m0.world(*self.pin_uv[PIN_SCALE_ROTATE])
        a, b = G - R, p - R
        la, lb = a.length(), b.length()
        if la < 1e-9 or lb < 1e-9:
            return m0.copy()
        n = self._plane[1]
        self._on_arc = self._keeps_scale(R, b, la, lb)
        s = 1.0 if self._on_arc else lb / la
        cos_t = max(-1.0, min(1.0, QVector3D.dotProduct(a, b) / (la * lb)))
        sin_t = QVector3D.dotProduct(n, QVector3D.crossProduct(a, b)) / (la * lb)
        theta = math.atan2(sin_t, cos_t)
        if self._held is None:
            theta = self._snap_rotation(theta)
        else:
            # Held to a point of the face: the pin goes exactly there.
            self._sweep_deg = round(math.degrees(theta), 1)
            self._on_tick = False
        self._scale = s
        return self._turned(m0, math.degrees(theta), s)

    def _turned(self, m0: TextureMap, degrees: float, scale: float) -> TextureMap:
        """``m0`` turned and scaled about the red pin."""
        n, a = self._plane[1], math.radians(degrees)
        return TextureMap(m0.world(*self.pin_uv[PIN_MOVE]), self.pin_uv[PIN_MOVE],
                          _rotated(m0.e_u, n, a) * scale,
                          _rotated(m0.e_v, n, a) * scale)

    def value_is_unitless(self) -> bool:
        return True                      # the box takes degrees

    def on_value(self, viewport, value) -> bool:
        """A typed angle turns the texture about the red pin by exactly that,
        keeping the size it shows. While the green pin drags it ends the drag
        there, the way the hand was turning; right after a turn it redoes it,
        as the Rotate tool does; otherwise it turns from where it is. A minus
        sign turns the other way."""
        if not self.active or isinstance(value, tuple) or self._lifted is not None:
            return False
        drag = self._drag
        if drag is not None and not (self._moved and drag[0] == "pin"
                                     and drag[1] == PIN_SCALE_ROTATE):
            return False
        if drag is not None:
            m0, scale, sweep = drag[2], self._scale, self._sweep_deg or 0.0
            self._undo.append((m0.copy(), list(drag[3])))
            self._drag = None
            self._held = None
            self._on_arc = False
            self._sweep_deg = None
        elif self._last_turn is not None:
            m0, scale, sweep = self._last_turn
        else:
            m0, scale, sweep = self.map.copy(), 1.0, 0.0
            self._push_undo()
        degrees = float(value) * (-1.0 if sweep < 0.0 else 1.0)
        self.map = self._turned(m0, degrees, scale)
        self._last_turn = (m0.copy(), scale, sweep if sweep else degrees)
        self._esc_armed = False
        viewport.update()
        return True

    def _keeps_scale(self, pivot, arm, la: float, lb: float) -> bool:
        """Whether the green drag only turns: always with Shift; else while
        the cursor (``arm`` from the pivot, ``lb`` long) is within ARC_PX on
        screen of the arc of radius ``la`` the pin started on. A corner of
        the face the pin holds to wins."""
        if self._turn_only:
            return True
        if self._held is not None:
            return False
        to_px = getattr(self._viewport, "_world_to_pixel", None)
        if to_px is None:
            return False
        o, on_arc, at = (to_px(pivot), to_px(pivot + arm * (la / lb)),
                         to_px(pivot + arm))
        if o is None or on_arc is None or at is None:
            return False
        # A tile small on screen keeps room to scale on both sides.
        reach = min(self.ARC_PX, 0.25 * math.hypot(on_arc[0] - o[0], on_arc[1] - o[1]))
        return math.hypot(at[0] - on_arc[0], at[1] - on_arc[1]) <= reach

    def _px_from_pivot(self, viewport, screen) -> float:
        """How far the cursor is from the red pin, on screen."""
        to_px = getattr(viewport, "_world_to_pixel", None)
        if to_px is None or screen is None or not self.active:
            return 0.0
        pr = to_px(self.map.world(*self.pin_uv[PIN_MOVE]))
        if pr is None:
            return 0.0
        return math.hypot(screen.x() - pr[0], screen.y() - pr[1])

    def _snap_rotation(self, theta: float) -> float:
        """The green-pin rule: the sweep goes where the hand takes it, at
        0.1°; Ctrl steps it by 5° measured from where the drag began,
        wherever the cursor is. ``_sweep_deg`` is what the Measurements box
        and the overlay show."""
        deg = math.degrees(theta)
        self._on_tick = self._ctrl
        if self._ctrl:
            deg = round(deg / self.STEP_DEG) * self.STEP_DEG
        else:
            deg = round(deg, 1)
        while deg <= -180.0:
            deg += 360.0
        while deg > 180.0:
            deg -= 360.0
        self._sweep_deg = deg
        return math.radians(deg)

    def value_label(self):
        """``(text, anchor)`` while the green pin rotates — the angle swept,
        as the Measurements box shows it; ``None`` otherwise."""
        if self._sweep_deg is None or not self.active:
            return None
        from core.units import fmt_angle_deg
        return (fmt_angle_deg(self._sweep_deg, signed=True),
                self.map.world(*self.pin_uv[PIN_SCALE_ROTATE]))

    def _protractor_segments(self, viewport):
        """The protractor on the red pin while the green one drags,
        read off Marco's recording of 2026-09-18 frame by frame: a small
        disc of fixed SCREEN radius with the start arm drawn across it as
        a diameter, the swept wedge filled, a small square on each arm at
        the same reach (the start arm's stub dashed up to it), and the
        current arm dashed from the pivot through the green pin and on
        past it. No ticks, no angle text: the Measurements box says the
        angle. ``None`` when the green pin is not dragging."""
        drag = self._drag
        if drag is None or drag[0] != "pin" or drag[1] != PIN_SCALE_ROTATE:
            return None
        m0 = drag[2]
        R = m0.world(*self.pin_uv[PIN_MOVE])
        G0 = m0.world(*self.pin_uv[PIN_SCALE_ROTATE])
        base = G0 - R
        if base.lengthSquared() < 1e-18:
            return None
        n = self._plane[1]
        u = base.normalized()
        v = QVector3D.crossProduct(n, u).normalized()
        to_px = getattr(viewport, "_world_to_pixel", None)
        if to_px is None:
            return None
        p0, p1 = to_px(R), to_px(R + u)
        if p0 is None or p1 is None:
            return None
        px_per_unit = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if px_per_unit < 1e-6:
            return None
        r = self.DISC_PX / px_per_unit

        def rim(t: float, k: float = 1.0):
            return R + (u * math.cos(t) + v * math.sin(t)) * (r * k)

        count = 48
        pts = [rim(2 * math.pi * k / count) for k in range(count)]
        ring = [(pts[k], pts[(k + 1) % count]) for k in range(count)]
        sweep = math.radians(self._sweep_deg or 0.0)
        steps = max(2, int(abs(self._sweep_deg or 0.0) / 5.0) + 1)
        wedge = [R] + [rim(sweep * k / steps) for k in range(steps + 1)]
        cur = u * math.cos(sweep) + v * math.sin(sweep)
        G = self.map.world(*self.pin_uv[PIN_SCALE_ROTATE])
        reach = max((G - R).length() * 1.3, r * 1.7)
        # The arc the pin started on: along it the texture only turns.
        k = base.length() / r
        arc = [rim(sweep + math.radians(a), k) for a in range(-60, 61, 5)]
        return {
            "ring": ring,
            "diameter": (R - u * r, R + u * r),
            "wedge": wedge,
            "base_stub": (R, R + u * r * 1.7),
            "squares": (R + u * r * 1.7, R + cur * r * 1.7),
            "current_arm": (R, R + cur * reach),
            "arc": arc,
            "frame": (R, u, v, r),
        }

    def _scale_shear(self, m0: TextureMap, p: QVector3D) -> TextureMap:
        """The affine map that keeps the red and green pins and takes the
        blue pin to ``p``: vertical scale plus shear."""
        uv_r = self.pin_uv[PIN_MOVE]
        uv_g = self.pin_uv[PIN_SCALE_ROTATE]
        uv_b = self.pin_uv[PIN_SCALE_SHEAR]
        R = m0.world(*uv_r)
        G = m0.world(*uv_g)
        du_g, dv_g = uv_g[0] - uv_r[0], uv_g[1] - uv_r[1]
        du_b, dv_b = uv_b[0] - uv_r[0], uv_b[1] - uv_r[1]
        det = du_g * dv_b - dv_g * du_b
        if abs(det) < 1e-12:
            return m0.copy()
        # [du_g dv_g; du_b dv_b] · [e_u; e_v] = [G−R; p−R]
        g, b = G - R, p - R
        e_u = (g * dv_b - b * dv_g) / det
        e_v = (b * du_g - g * du_b) / det
        if _gradients(e_u, e_v) is None:
            return m0.copy()
        return TextureMap(R, uv_r, e_u, e_v)

    # ---- Menu commands (the right-click inside the tool) -------------------
    def _push_undo(self) -> None:
        self._last_turn = None
        self._undo.append((self.map.copy(), list(self.pin_uv)))

    def rotate(self, degrees: float) -> None:
        """Turn the texture about the red pin (90 / 180 / 270)."""
        if not self.active:
            return
        self._push_undo()
        R = self.map.world(*self.pin_uv[PIN_MOVE])
        n = self._plane[1]
        a = math.radians(degrees)
        self.map = TextureMap(R, self.pin_uv[PIN_MOVE],
                              _rotated(self.map.e_u, n, a),
                              _rotated(self.map.e_v, n, a))

    def flip(self, horizontal: bool) -> None:
        """Mirror the texture about the red pin: left/right or up/down."""
        if not self.active:
            return
        self._push_undo()
        R = self.map.world(*self.pin_uv[PIN_MOVE])
        e_u, e_v = self.map.e_u, self.map.e_v
        if horizontal:
            e_u = -e_u
        else:
            e_v = -e_v
        self.map = TextureMap(R, self.pin_uv[PIN_MOVE], e_u, e_v)

    def undo_step(self) -> bool:
        if not self._undo:
            return False
        self._last_turn = None
        m, uv = self._undo.pop()
        self.map = m.copy()
        self.pin_uv = list(uv)
        self._lifted = None
        return True

    def reset(self) -> None:
        """Back to the placement the tool was entered with."""
        if self._entry is None:
            return
        self._push_undo()
        self.map = self._entry.copy()
        u0, v0 = self.map.uv
        self.pin_uv = [(u0, v0), (u0 + 1.0, v0), (u0, v0 + 1.0),
                       (u0 + 1.0, v0 + 1.0)]
        self._lifted = None

    def changed(self) -> bool:
        if self.map is None or self._entry is None:
            return False
        a, b = self.map.uvw(), self._entry.uvw()
        if a is None or b is None:
            return a is not b
        return any(abs(x - y) > 1e-9 for x, y in zip(a, b))

    def result_texture(self) -> dict | None:
        """The texture dict the face gets on Done."""
        if self.map is None or self._tex0 is None:
            return None
        uvw = self.map.uvw()
        if uvw is None:
            return None
        tex = {k: v for k, v in self._tex0.items() if k != "rot"}
        tex["uvw"] = uvw
        return tex

    def commit(self, viewport) -> None:
        """Done: write the map to the face as one undoable step."""
        if not self.active:
            return
        if self.changed():
            tex = self.result_texture()
            if tex is not None:
                viewport.history.execute(self.side_command(self.face, self.side, tex))
        self._exit(viewport)

    @staticmethod
    def side_command(face, side: str, tex: dict | None):
        """The undoable command that puts ``tex`` on ``face``'s ``side``
        (``None`` clears the texture of that side)."""
        if side == "back":
            from core.history import SetFaceBackCommand
            back = dict(face.attrs.get("back") or {})
            if tex is None:
                back.pop("texture", None)
            else:
                back["texture"] = dict(tex)
            return SetFaceBackCommand([face], [back])
        from core.history import SetFaceTextureCommand
        return SetFaceTextureCommand([face], tex)

    def cancel(self, viewport) -> None:
        self._exit(viewport)

    def on_cancel(self, viewport) -> None:
        """Esc: the first press restores the entry placement and stays; a
        second one (or one with nothing to restore) leaves."""
        if not self.active:
            return
        if self._lifted is not None:
            self._lifted = None
            self._lifted_pos = None
            viewport.update()
            return
        if self.changed() and not self._esc_armed:
            self.reset()
            self._esc_armed = True
            viewport.flash_status(tr("Position restored — Esc again to leave."), 3000)
            viewport.update()
            return
        self.cancel(viewport)

    def on_key(self, viewport, key: int, modifiers) -> bool:
        if not self.active:
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.commit(viewport)
            return True
        return False

    def context_menu(self, viewport, global_pos) -> bool:
        """The tool's own right-click menu (replaces the viewport's)."""
        if not self.active:
            return False
        from PySide6.QtWidgets import QMenu
        menu = QMenu(viewport)
        menu.addAction(tr("Done"), lambda: self.commit(viewport))
        menu.addAction(tr("Reset"), lambda: (self.reset(), viewport.update()))
        flip = menu.addMenu(tr("Flip"))
        flip.addAction(tr("Left / Right"), lambda: (self.flip(True), viewport.update()))
        flip.addAction(tr("Up / Down"), lambda: (self.flip(False), viewport.update()))
        rot = menu.addMenu(tr("Rotate"))
        for deg in (90, 180, 270):
            rot.addAction(f"{deg}°", lambda d=deg: (self.rotate(d), viewport.update()))
        undo = menu.addAction(tr("Undo"), lambda: (self.undo_step(), viewport.update()))
        undo.setEnabled(bool(self._undo))
        menu.exec(global_pos)
        return True

    # ---- Preview --------------------------------------------------------------
    def preview_faces(self):
        if not self.active:
            return []
        tex = self.result_texture()
        if tex is None:
            return []
        from core.geometry import Face as PreviewFace
        return [PreviewFace(list(self.face.vertices),
                            [list(h) for h in self.face.holes], {"texture": tex})]

    def grid_lines(self) -> list[tuple[QVector3D, QVector3D]]:
        """The tile lattice over the face's UV extent: the «matrix of dotted
        lines»."""
        if not self.active:
            return []
        uvs = [self.map.uv_of(p) for p in self.face.vertices]
        if not uvs:
            return []
        eps = 1e-4                      # float noise must not add a line
        umin = math.floor(min(u for u, _v in uvs) + eps)
        umax = math.ceil(max(u for u, _v in uvs) - eps)
        vmin = math.floor(min(v for _u, v in uvs) + eps)
        vmax = math.ceil(max(v for _u, v in uvs) - eps)
        if (umax - umin) * (vmax - vmin) > 2500:
            return []                       # a tiny tile on a huge face: skip
        lines = []
        for k in range(umin, umax + 1):
            lines.append((self.map.world(k, vmin), self.map.world(k, vmax)))
        for k in range(vmin, vmax + 1):
            lines.append((self.map.world(umin, k), self.map.world(umax, k)))
        return lines

    def draw_overlay(self, viewport, painter) -> None:
        if not self.active:
            return
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QColor, QPen
        to_px = getattr(viewport, "_world_to_pixel", None)
        if to_px is None:
            return
        pen = QPen(QColor(255, 255, 255, 170), 1.0, Qt.DotLine)
        painter.setPen(pen)
        for a, b in self.grid_lines():
            pa, pb = to_px(a), to_px(b)
            if pa is None or pb is None:
                continue
            painter.drawLine(QPointF(*pa), QPointF(*pb))
        if self._drag is not None and self._drag[0] == "pin" \
                and self._drag[1] == PIN_SCALE_ROTATE and self._moved:
            disc = self._protractor_segments(viewport)
            if disc is not None:
                # The instrument, in its UI blue whatever the face.
                from PySide6.QtGui import QPolygonF
                blue = QColor(60, 60, 225, 235)
                R, u, v, r = disc["frame"]

                def line(a, b, pen):
                    pa, pb = to_px(a), to_px(b)
                    if pa is not None and pb is not None:
                        painter.setPen(pen)
                        painter.drawLine(QPointF(*pa), QPointF(*pb))

                dashed = QPen(blue, 1.3, Qt.DashLine)
                line(*disc["current_arm"], dashed)
                line(*disc["base_stub"], dashed)
                # Whole while the pin holds to it, dashed while it scales.
                arc = [to_px(w) for w in disc["arc"]]
                if all(q is not None for q in arc):
                    painter.setPen(QPen(blue, 2.0) if self._on_arc else dashed)
                    painter.drawPolyline([QPointF(*q) for q in arc])
                poly = [to_px(w) for w in disc["wedge"]]
                if all(q is not None for q in poly):
                    painter.setPen(QPen(blue, 1.0))
                    painter.setBrush(QColor(60, 60, 225, 70))
                    painter.drawPolygon(QPolygonF([QPointF(*q) for q in poly]))
                    painter.setBrush(Qt.NoBrush)
                solid = QPen(blue, 1.3)
                for a, b in disc["ring"]:
                    line(a, b, solid)
                line(*disc["diameter"], solid)
                # The two squares, joined (the chord between the arms).
                line(*disc["squares"], QPen(blue, 1.0))
                painter.setBrush(blue)
                painter.setPen(QPen(blue, 1.0))
                for q in disc["squares"]:
                    pq = to_px(q)
                    if pq is not None:
                        painter.drawRect(pq[0] - 2.5, pq[1] - 2.5, 5.0, 5.0)
                painter.setBrush(Qt.NoBrush)
        if self._held is not None:
            q = to_px(self._held[0])
            if q is not None:
                # The drawing tools' marks: green corner, cyan middle.
                colour = (QColor(40, 200, 220) if self._held[1] == "middle"
                          else QColor(40, 200, 60))
                painter.setPen(QPen(colour, 2.0))
                painter.setBrush(Qt.NoBrush)
                if self._held[1] == "middle":
                    from PySide6.QtGui import QPolygonF
                    r = 7.0
                    painter.drawPolygon(QPolygonF([
                        QPointF(q[0], q[1] - r), QPointF(q[0] + r, q[1] + r * 0.8),
                        QPointF(q[0] - r, q[1] + r * 0.8)]))
                else:
                    painter.drawRect(q[0] - 6.0, q[1] - 6.0, 12.0, 12.0)
        from PySide6.QtGui import QPainter
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        radius = self.PIN_PX
        label = None
        for i, p in enumerate(self.pins()[:PIN_DISTORT]):
            q = to_px(p)
            if q is None:
                continue
            centre = QPointF(*q)
            fill = QColor.fromRgbF(*PIN_COLORS[i])
            hot = i == self._hover_pin or i == self._lifted
            painter.setPen(QPen(QColor(30, 30, 30) if hot
                                else QColor(255, 255, 255, 240), 2.0))
            painter.setBrush(fill)
            painter.drawEllipse(centre, radius, radius)
            self._draw_symbol(painter, i, centre, self.SYMBOL_PX)
            if i == self._lifted:
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(fill, 1.5))
                painter.drawEllipse(centre, radius * 1.6, radius * 1.6)
            if i == self._hover_pin and self._drag is None and self._lifted is None:
                label = (centre, tr(PIN_NAMES[i]) + (
                    "\n" + tr(TURN_HINT) if i == PIN_SCALE_ROTATE else ""))
        if label is not None:
            self._draw_label(viewport, painter, *label)
        painter.restore()

    @staticmethod
    def _draw_symbol(painter, pin: int, c, k: float) -> None:
        """What the pin does, in white strokes reaching ``k`` px from ``c``."""
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QPen, QPolygonF

        def at(x, y):
            return QPointF(c.x() + x * k, c.y() + y * k)

        def arrow(tip, angle, size):
            """The head at ``tip`` of an arrow pointing to ``angle``."""
            for turn in (2.5, -2.5):
                painter.drawLine(tip, QPointF(
                    tip.x() + math.cos(angle + turn) * size * k,
                    tip.y() + math.sin(angle + turn) * size * k))

        painter.setPen(QPen(QColor(255, 255, 255), 1.7, Qt.SolidLine,
                            Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        if pin == PIN_MOVE:
            for a in range(4):
                t = a * math.pi / 2.0
                tip = at(math.cos(t), math.sin(t))
                painter.drawLine(c, tip)
                arrow(tip, t, 0.5)
        elif pin == PIN_SCALE_ROTATE:
            # Turning: most of a circle, from the left round the bottom to
            # the top, ending in a solid head (a touch low, to centre it).
            r, end = 0.88, math.radians(62.0)
            c = at(0.0, 0.14)
            painter.setPen(QPen(QColor(255, 255, 255), 2.0, Qt.SolidLine,
                                Qt.RoundCap, Qt.RoundJoin))
            painter.drawArc(QRectF(at(-r, -r), at(r, r)), 180 * 16, 242 * 16)
            out = (math.cos(end), -math.sin(end))
            on = (-math.sin(end), -math.cos(end))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255))
            painter.drawPolygon(QPolygonF([
                at(out[0] * (r + 0.6), out[1] * (r + 0.6)),
                at(out[0] * (r - 0.6), out[1] * (r - 0.6)),
                at(out[0] * r + on[0] * 1.05, out[1] * r + on[1] * 1.05)]))
        elif pin == PIN_SCALE_SHEAR:
            painter.drawPolygon(QPolygonF([at(-1.0, 0.8), at(0.4, 0.8),
                                           at(1.0, -0.8), at(-0.4, -0.8)]))

    def _draw_label(self, viewport, painter, c, text: str) -> None:
        """The pin's name in a dark box below it, kept inside the view."""
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor
        metrics, lines = painter.fontMetrics(), text.split("\n")
        w = max(metrics.horizontalAdvance(t) for t in lines) + 16.0
        h = metrics.lineSpacing() * len(lines) + 8.0
        x = max(4.0, min(c.x() - w / 2.0, viewport.width() - w - 4.0))
        y = c.y() + self.PIN_PX + 6.0
        if y + h > viewport.height() - 4.0:
            y = c.y() - self.PIN_PX - 6.0 - h
        rect = QRectF(x, y, w, h)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(30, 30, 30, 225))
        painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(rect, Qt.AlignCenter, text)
