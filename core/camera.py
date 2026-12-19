# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Orbital camera for the 3D viewport.

Z-up convention (Blender, FreeCAD): X red (east), Y green (north),
Z blue (up). The camera orbits around a ``target`` point in spherical
coordinates (``yaw``, ``pitch``, ``distance``). Both perspective and parallel
("orthographic") projections are supported.
"""
from __future__ import annotations

import copy
import math

from PySide6.QtGui import QMatrix4x4, QVector3D


#: How close the camera may get to what it is looking at. A component is
#: centimetres, not metres: half a metre away is as close as you can stand
#: to a wall, and it left the face of a figure or the rim of a wheel
#: impossible to look at. A part for a 3D printer is millimetres: at 2 cm a
#: 10 mm cube never filled the screen (#653, #692), so near the origin the
#: camera comes to 5 mm. Not closer: the engine welds vertices to a 0.1 mm
#: grid, and nearer than this that grid is what you would see.
MIN_DISTANCE = 0.005

#: Farther from the origin the floor rises (:meth:`OrbitCamera.min_distance`)
#: back to the 2 cm it always was: float32 positions lose about 0.06 mm at
#: 1 km, and a closer look there would show the model trembling. Five
#: millimetres hold up to ~40 m from the origin; past ~160 m it is 2 cm.
MIN_DISTANCE_FAR = 0.02
_MIN_PER_METRE = MIN_DISTANCE / 40.0

#: The near clipping plane never comes closer than this — what it was at
#: the old 2 cm floor (2 % of it), so the depth buffer is never coarser
#: than it was: things far behind do not start to flicker while you look
#: at a small part up close.
NEAR_FLOOR = 4e-4

#: A scene with nothing in it has no size to frame: it is framed as if it
#: were this big, as it always was.
_EMPTY_SIZE = 0.02

#: Ceiling: past this the model is a dot and the depth buffer is noise.
MAX_DISTANCE = 10000.0

#: How far behind the orbit target the view still reaches, in orbit
#: distances. A fixed 10 km far plane cut a large model in half when you
#: zoomed out to see it — the far side vanished and came back on zooming
#: in (#340). Framing a model puts the target on it at about its size, so
#: four distances is the whole model behind the target with room to spare.
FAR_PER_DISTANCE = 4.0

#: A parallel view's depth range, in multiples of the farthest reach of
#: what it holds from the eye (``OrbitCamera.parallel_depth``): the axes
#: and guides run past the model, and a dragged object may too.
PARALLEL_REACH_MARGIN = 4.0

#: The film or sensor a focal length is read for, (width, height) in
#: millimetres. A lens of so many millimetres gives the picture it gives on
#: THAT camera: the smaller the sensor, the narrower the same lens sees.
#: The full frame of 35 mm film is the default, and what a focal length
#: means when nothing else is said.
FULL_FRAME = (36.0, 24.0)
SENSORS = {
    "full_frame": FULL_FRAME,
    "aps_c": (23.6, 15.6),
    "micro_four_thirds": (17.3, 13.0),
    "super_35": (24.9, 18.7),
}
SENSOR_HEIGHT_MM = FULL_FRAME[1]

#: Bounds for a sensor typed by hand, in millimetres.
SENSOR_RANGE_MM = (1.0, 100.0)

#: The angles of view the camera may take: down to 1° for a long lens (533
#: mm on full frame is 2.6°; 1° is about 1 375 mm) and up to 120° wide.
FOV_RANGE = (1.0, 120.0)

#: The lens settings beyond the field of view (Camera ▸ Camera Settings),
#: each with the value that leaves the view as it always was.
LENS_DEFAULTS = {
    "shift_x": 0.0,         # frame slid sideways, in view widths
    "shift_y": 0.0,         # frame slid up, in view heights
    "pan_shift_x": 0.0,     # two-point canvas pan, in view widths
    "pan_shift_y": 0.0,     # two-point canvas pan, in view heights
    "roll_deg": 0.0,        # turn about the sight line, degrees
    "clip_near": None,      # metres from the eye, or None = automatic
    "clip_far": None,       # metres from the eye, or None = automatic
    "frame_aspect": None,   # width / height of the frame drawn, or None
    "sensor": None,         # (width, height) mm, or None = full frame
}

#: The composition guides a camera may show over its picture, ``"none"``
#: first (no lines); ``views.composition_guides`` draws them.
COMPOSITION_GUIDES = ("none", "thirds", "golden", "grid", "diagonals",
                      "golden_triangle", "spiral", "centre")
#: The guides with a side, which the camera's ``composition_turn`` flips
#: so their strong point falls in another corner.
TURNABLE_GUIDES = ("golden_triangle", "spiral")
#: The ``composition_turn`` is made of these: flipped left↔right, flipped
#: top↔bottom, turned 90° (the spiral only; a turned spiral winds the
#: other way round, its first square on top).
FLIP_H, FLIP_V, TURN_90 = 1, 2, 4
#: How many orientations there are (every mix of the three).
COMPOSITION_TURNS = 8


def read_composition_guide(value):
    """``value`` as a composition guide that draws lines, or ``None`` (a
    file may hold anything)."""
    return (value if isinstance(value, str) and value in COMPOSITION_GUIDES[1:]
            else None)


def read_composition_turn(value) -> int:
    """``value`` as a guide's orientation, 0–7 (:data:`FLIP_H`,
    :data:`FLIP_V`, :data:`TURN_90` added up; 0 when a file holds anything
    else)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        v = int(value)
    except (OverflowError, ValueError):
        return 0
    return v if 0 <= v < COMPOSITION_TURNS and v == value else 0


def sensor_picture_height(sensor, aspect: float | None) -> float:
    """How much of the sensor's height a picture of shape ``aspect`` (width
    / height) uses, in millimetres — as in a real camera, the picture is
    the largest rectangle of its shape inside the sensor: a 16:9 picture on
    a 3:2 sensor takes its whole width and less than its height."""
    w, h = sensor or FULL_FRAME
    if aspect and aspect > 0.0 and aspect > w / h:
        return w / aspect
    return h

#: How far the frame may slide: a whole view each way is already a picture
#: taken entirely beside where the camera points.
MAX_SHIFT = 1.0


def focal_from_fov(fov_deg: float,
                   picture_height_mm: float = SENSOR_HEIGHT_MM) -> float:
    """The focal length, in millimetres, of a lens whose vertical angle of
    view is ``fov_deg`` on a picture ``picture_height_mm`` tall (by default
    the 24 mm of the 35 mm full frame)."""
    half = math.radians(max(1e-3, min(179.0, float(fov_deg)))) / 2.0
    return (float(picture_height_mm) / 2.0) / math.tan(half)


def fov_from_focal(focal_mm: float,
                   picture_height_mm: float = SENSOR_HEIGHT_MM) -> float:
    """The vertical angle of view, in degrees, of a ``focal_mm`` lens on a
    picture ``picture_height_mm`` tall — the inverse of
    :func:`focal_from_fov`."""
    f = max(1e-3, float(focal_mm))
    return math.degrees(2.0 * math.atan((float(picture_height_mm) / 2.0) / f))


def frame_rect(width: float, height: float,
               aspect: float | None) -> tuple[float, float, float, float] | None:
    """The picture frame of shape ``aspect`` (width / height) in a view of
    ``width`` × ``height`` pixels: the largest such rectangle, centred, as
    ``(x, y, w, h)``. ``None`` without a frame or with an empty view."""
    if not aspect or aspect <= 0.0 or width <= 0 or height <= 0:
        return None
    if width / height > aspect:
        h = float(height)
        w = h * aspect
    else:
        w = float(width)
        h = w / aspect
    return ((width - w) / 2.0, (height - h) / 2.0, w, h)


#: The classic oblique projections (#1257), drawn as a drafter draws them:
#: CAVALIER and CABINET keep the face turned to the camera true and draw
#: the depth slanted at an angle — whole in a cavalier, halved in a
#: cabinet; MILITARY keeps the plan true, turned, and raises the heights
#: straight up.
OBLIQUE_KINDS = ("cavalier", "cabinet", "military")
#: The slants offered by name, degrees (the set squares' angles).
OBLIQUE_ANGLES = (30.0, 45.0, 60.0)
#: How much of the depth each kind draws (the heights, in a military).
OBLIQUE_SCALES = {"cavalier": 1.0, "cabinet": 0.5, "military": 1.0}
#: What a reduction typed by hand may be.
OBLIQUE_SCALE_RANGE = (0.1, 1.0)
#: What a slant typed by hand may be, degrees.
OBLIQUE_ANGLE_RANGE = (5.0, 85.0)


class Oblique:
    """An oblique projection's settings (frozen: a new one per change).

    ``angle_deg`` is the slant of the depth in a cavalier or cabinet, and
    how far the plan turns in a military (the X axis rises at that angle
    on its side). ``side`` is +1 when the depth runs off to the right (the
    X axis, in a military), -1 to the left. ``scale`` is the reduction
    typed by hand; ``None`` takes the kind's own (:data:`OBLIQUE_SCALES`),
    so switching cavalier to cabinet halves the depth by itself."""

    __slots__ = ("kind", "angle_deg", "side", "scale")

    def __init__(self, kind: str = "cabinet", angle_deg: float = 45.0,
                 side: int = 1, scale: float | None = None) -> None:
        if kind not in OBLIQUE_KINDS:
            kind = "cabinet"
        try:
            angle_deg = float(angle_deg)
        except (TypeError, ValueError):
            angle_deg = 45.0
        if not math.isfinite(angle_deg):
            angle_deg = 45.0
        if scale is not None:
            try:
                scale = float(scale)
            except (TypeError, ValueError):
                scale = None
        if scale is not None and not math.isfinite(scale):
            scale = None
        if scale is not None:
            slo, shi = OBLIQUE_SCALE_RANGE
            scale = max(slo, min(shi, scale))
        lo, hi = OBLIQUE_ANGLE_RANGE
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "angle_deg", max(lo, min(hi, angle_deg)))
        object.__setattr__(self, "side", -1 if side == -1 else 1)
        object.__setattr__(self, "scale", scale)

    def __setattr__(self, name, value):
        raise AttributeError("Oblique is frozen; make a new one")

    def __eq__(self, other) -> bool:
        return isinstance(other, Oblique) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        return (f"Oblique({self.kind!r}, {self.angle_deg:g}, "
                f"side={self.side}, scale={self.scale!r})")

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def _key(self):
        return (self.kind, self.angle_deg, self.side, self.scale)

    @property
    def reduction(self) -> float:
        """The share of the depth (of the heights, in a military) drawn."""
        return self.scale if self.scale is not None else OBLIQUE_SCALES[self.kind]

    def replaced(self, **changes) -> "Oblique":
        """A copy with ``changes`` (the constructor's own names)."""
        d = {"kind": self.kind, "angle_deg": self.angle_deg,
             "side": self.side, "scale": self.scale}
        d.update(changes)
        return Oblique(**d)

    def to_dict(self) -> dict:
        out = {"kind": self.kind, "angle": self.angle_deg}
        if self.side != 1:
            out["side"] = self.side
        if self.scale is not None:
            out["scale"] = self.scale
        return out

    @classmethod
    def from_dict(cls, raw) -> "Oblique | None":
        """What :meth:`to_dict` gave, or ``None`` when ``raw`` is not one
        (an unknown kind included: a later version's projection shows as
        an ordinary parallel one, never as something else)."""
        if not isinstance(raw, dict) or raw.get("kind") not in OBLIQUE_KINDS:
            return None
        return cls(raw["kind"], raw.get("angle", 45.0),
                   -1 if raw.get("side", 1) == -1 else 1, raw.get("scale"))


def _face_yaw(yaw: float) -> float:
    """``yaw`` (radians) to the nearest quarter turn — the side of the
    world an oblique view faces. From a corner, exactly between two, the
    face on the picture's left wins: the classic iso corner gives Front."""
    q = math.pi / 2.0
    return math.ceil(yaw / q - 0.5 - 1e-9) * q


#: What a locked camera keeps (:attr:`OrbitCamera.locked`): where it looks
#: from and how — not the picture's aspect or depth range, which follow
#: the view's size and contents.
LOCKED_FIELDS = frozenset((
    "target", "distance", "yaw", "pitch", "up", "fov_deg", "perspective",
    "two_point", "oblique", "shift_x", "shift_y", "roll_deg", "inverted"))


#: The parts of a view that can be locked one by one (menu of its label ▸
#: Lock ▸ Orbit, Pan, Zoom; #1772), and the fields each keeps. Orbit keeps
#: where the view looks from — a Top view stays a Top view — while pan and
#: zoom still move it; pan keeps where it looks at, zoom how close it is.
LOCK_PARTS = ("orbit", "pan", "zoom")
LOCK_PART_FIELDS = {
    "orbit": frozenset(("yaw", "pitch", "up", "roll_deg", "perspective",
                        "two_point", "oblique")),
    "pan": frozenset(("target", "pan_shift_x", "pan_shift_y")),
    "zoom": frozenset(("distance", "fov_deg")),
}


class OrbitCamera:
    """Camera that orbits around a target point."""

    #: A locked view (one of several, menu of its label ▸ Lock ▸ Whole
    #: view): every change of its pose is ignored, whoever asks — orbit,
    #: pan, zoom, a standard view, Zoom Extents, a scene, a tool or an
    #: extension — while drawing and selecting in it carry on.
    locked = False
    #: The parts locked on their own (:data:`LOCK_PARTS`), the rest of the
    #: pose free: with only ``"orbit"`` the view pans and zooms but never
    #: turns. The gestures of a locked part do nothing (:meth:`part_locked`)
    #: and its fields refuse a new value, whoever sets them.
    lock_parts = frozenset()

    #: Upside down: a free orbit (#1743, Preferences ▸ Free orbit) carried
    #: the eye over a pole, so the picture's up is ``-up``. ``pitch`` stays
    #: within ±90° all the same — the eye over the top is the eye at the
    #: mirrored elevation, half a turn round — so the standard views, the
    #: two-point perspective, saved views and the composer, which all read
    #: ``pitch`` as an elevation, never see anything new. Any pose set from
    #: outside the orbit (a ``pitch`` written) is upright again.
    inverted = False

    def __setattr__(self, name, value) -> None:
        if name in self.__dict__:
            if self.locked and name in LOCKED_FIELDS:
                return
            for part in self.lock_parts:
                if name in LOCK_PART_FIELDS[part]:
                    return
        if (name == "perspective" and value
                and self.__dict__.get("oblique") is not None):
            # A perspective has no oblique: whoever turns it on (a standard
            # view's cell, a scene, an extension) ends it, so a parallel
            # view later is an ordinary one. ``set_projection("oblique")``
            # brings it back. (A locked orbit refused it just above.)
            self._last_oblique = self.__dict__["oblique"]
            super().__setattr__("oblique", None)
        super().__setattr__(name, value)
        if name == "pitch" and self.__dict__.get("inverted"):
            super().__setattr__("inverted", False)

    def part_locked(self, part: str) -> bool:
        """Whether ``part`` (``"orbit"``, ``"pan"`` or ``"zoom"``) of the
        pose is held, on its own or with the whole view."""
        return bool(self.locked) or part in self.lock_parts

    def any_locked(self) -> bool:
        """Whether some part of the pose, or the whole of it, is held."""
        return bool(self.locked) or bool(self.lock_parts)

    def set_lock_parts(self, parts) -> None:
        """Lock these parts (:data:`LOCK_PARTS`) and free the others."""
        self.lock_parts = frozenset(p for p in parts if p in LOCK_PARTS)

    def __init__(self) -> None:
        self.target = QVector3D(0.0, 0.0, 0.0)
        self.distance = 20.0
        self.yaw = math.radians(-45.0)
        self.pitch = math.radians(30.0)
        self.up = QVector3D(0.0, 0.0, 1.0)
        self.inverted = False
        self.fov_deg = 45.0
        self.aspect = 1.0
        self.znear = 0.1
        self.zfar = 10000.0
        self.perspective = True
        #: Two-Point Perspective: vertical lines stay vertical
        #: (José Castro Basso, FADU–UDELAR, for teaching architectural
        #: drawing). Only in perspective; see ``_level_forward``.
        self.two_point = False
        #: An oblique projection (:class:`Oblique`, #1257) — cavalier,
        #: cabinet or military — or ``None``. Only a parallel view shows
        #: it; ``_oblique_axes`` says how it looks.
        self.oblique = None
        #: What the view holds, as a bounding sphere ``(centre, radius)``
        #: the viewport keeps up to date, or ``None`` (unknown). Parallel
        #: projection fits its depth range to it (``parallel_depth``).
        self.depth_reach = None
        #: The lens (:data:`LENS_DEFAULTS`). The frame SHIFT slides the
        #: picture without turning the camera, as a view camera's rise
        #: does: a tall facade fills the frame and its verticals stay
        #: parallel. ROLL turns the picture about the sight line. The
        #: CLIP distances, when set, replace the automatic near and far
        #: planes — a near plane past a wall looks through it. The FRAME
        #: is the shape of the picture, drawn over the view.
        self.shift_x = 0.0
        self.shift_y = 0.0
        self.pan_shift_x = 0.0
        self.pan_shift_y = 0.0
        self.roll_deg = 0.0
        self.clip_near = None
        self.clip_far = None
        self.frame_aspect = None
        #: The COMPOSITION GUIDE drawn over the picture (the rule of
        #: thirds, the golden ratio… — ``views.composition_guides``), or
        #: ``None``. Only drawn, never rendered; kept with the lens, so a
        #: scene brings its own.
        self.composition_guide = None
        #: How the golden triangle and spiral are TURNED (0–7: flipped
        #: either way and turned 90°, :data:`FLIP_H` and the rest): which
        #: corner their strong point falls in. Kept even while another
        #: guide is shown.
        self.composition_turn = 0
        #: The SENSOR a focal length is read for, ``(width, height)`` mm,
        #: or ``None`` for the 35 mm full frame (:data:`SENSORS`).
        self.sensor = None
        #: One eye of a stereo pair (``eye_camera`` sets them): metres along
        #: the camera's right, negative for the left eye, and the depth along
        #: the line of sight shown at screen level. 0 is an ordinary view.
        self.eye_offset = 0.0
        self.zero_parallax = 0.0

    # ---- Lens -------------------------------------------------------------
    def lens_dict(self) -> dict:
        """The lens settings that differ from :data:`LENS_DEFAULTS` — what
        a scene and the document keep (``{}`` for an ordinary camera)."""
        out = {}
        for k, default in LENS_DEFAULTS.items():
            v = getattr(self, k)
            if k == "sensor":
                if v is not None and tuple(v) != FULL_FRAME:
                    out[k] = [float(v[0]), float(v[1])]
            elif v != default:
                out[k] = v
        if self.composition_guide:
            out["composition_guide"] = self.composition_guide
        if self.composition_turn:
            out["composition_turn"] = self.composition_turn
        if self.oblique is not None:
            # Kept with the lens: scenes, saved views and the document
            # already carry it, and a version without oblique views reads
            # the camera as the parallel one it is underneath.
            out["oblique"] = self.oblique.to_dict()
        return out

    @staticmethod
    def _read_sensor(v):
        """A sensor as given in a lens dict — ``[width, height]`` mm — or
        ``None`` when it is not one (the full frame then)."""
        if not isinstance(v, (list, tuple)) or len(v) != 2:
            return None
        try:
            w, h = float(v[0]), float(v[1])
        except (TypeError, ValueError):
            return None
        lo, hi = SENSOR_RANGE_MM
        if not (math.isfinite(w) and math.isfinite(h)
                and lo <= w <= hi and lo <= h <= hi):
            return None
        return None if (w, h) == FULL_FRAME else (w, h)

    def apply_lens(self, raw) -> None:
        """Put back what :meth:`lens_dict` gave; every setting it does not
        name goes back to its default, so a scene saved with an ordinary
        lens takes off a shift or a roll left by the one before. Values
        that are not numbers are ignored (the default stays)."""
        raw = raw if isinstance(raw, dict) else {}
        self.composition_guide = read_composition_guide(
            raw.get("composition_guide"))
        self.composition_turn = read_composition_turn(
            raw.get("composition_turn"))
        self.oblique = Oblique.from_dict(raw.get("oblique"))
        for k, default in LENS_DEFAULTS.items():
            setattr(self, k, default)
            v = raw.get(k)
            if v is None:
                continue
            if k == "sensor":
                self.sensor = self._read_sensor(v)
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(v):
                continue
            if k in ("shift_x", "shift_y", "pan_shift_x", "pan_shift_y"):
                v = max(-MAX_SHIFT, min(MAX_SHIFT, v))
            elif k == "roll_deg":
                v = math.remainder(v, 360.0)
            elif v <= 0.0:          # a clip distance or aspect must be > 0
                continue
            setattr(self, k, v)
        if (self.clip_near is not None and self.clip_far is not None
                and self.clip_far <= self.clip_near):
            self.clip_far = None

    def reset_lens(self) -> None:
        """Shift, roll, clipping and frame back to :data:`LENS_DEFAULTS`.
        The sensor stays: it is the camera, not a setting of the shot; so
        does the composition guide, which is not the lens's either, and
        the oblique projection, which is the projection's."""
        sensor, guide = self.sensor, self.composition_guide
        turn, oblique = self.composition_turn, self.oblique
        self.apply_lens({})
        self.sensor, self.composition_guide = sensor, guide
        self.composition_turn, self.oblique = turn, oblique

    def set_sensor(self, size) -> None:
        """Read focal lengths for the sensor ``size`` ``(width, height)`` mm
        (``None``: the full frame). The picture stays as it is — the angle
        of view is kept; only what it reads in millimetres changes."""
        self.sensor = None if size is None else self._read_sensor(size)

    def sensor_size(self) -> tuple[float, float]:
        """The sensor, ``(width, height)`` mm."""
        return tuple(self.sensor) if self.sensor else FULL_FRAME

    def picture_aspect(self) -> float:
        """The shape of the picture: the frame's when one is set, else the
        view's."""
        return self.frame_aspect or self.aspect

    def picture_height_mm(self) -> float:
        """The height of the sensor the picture uses (as in a real camera,
        the largest rectangle of the picture's shape inside the sensor)."""
        return sensor_picture_height(self.sensor_size(),
                                     self.picture_aspect())

    @property
    def focal_mm(self) -> float:
        """The field of view as a focal length on this camera's sensor."""
        return focal_from_fov(self.fov_deg, self.picture_height_mm())

    def fov_for_focal(self, focal_mm: float) -> float:
        """The vertical angle of view of a ``focal_mm`` lens on this
        camera's sensor and picture."""
        return fov_from_focal(focal_mm, self.picture_height_mm())

    def focal_for_fov(self, fov_deg: float) -> float:
        """The focal length that gives ``fov_deg`` on this camera."""
        return focal_from_fov(fov_deg, self.picture_height_mm())

    def place(self, eye: QVector3D, target: QVector3D) -> bool:
        """Put the eye exactly at ``eye`` looking at ``target`` — the
        coordinates typed in the camera settings. The target becomes the
        orbit centre, so orbiting afterwards turns about it. ``False`` (and
        nothing changes) when the two points coincide or are not numbers."""
        d = target - eye
        length = d.length()
        if not math.isfinite(length) or length < 1e-6:
            return False
        before = (QVector3D(self.target), self.distance, self.yaw, self.pitch)
        self.distance = min(length, MAX_DISTANCE)
        self.look_from(eye, d)
        if not self.is_finite():
            self.target, self.distance, self.yaw, self.pitch = before
            return False
        return True

    # ---- Oblique projections (#1257) ----------------------------------------
    def is_oblique(self) -> bool:
        """The view shows an oblique projection (a parallel view with one)."""
        return self.oblique is not None and not self.perspective

    def _oblique_axes(self) -> tuple[QVector3D, QVector3D] | None:
        """``(forward, up)`` of an oblique view's picture plane, or ``None``
        for any other view.

        The picture plane faces one of the four sides of the world: the yaw
        is read to the nearest quarter turn, so orbiting steps from face
        to face and the standard views pick theirs (Front: the front
        face). A cavalier or cabinet looks level at that face; a military
        looks straight down on the plan, turned by its angle so its X axis
        rises at that angle on its side. The pitch only says whether a
        cavalier or cabinet is seen from above or below (``_oblique_shear``)."""
        ob = self.oblique
        if ob is None or self.perspective:
            return None
        yaw = _face_yaw(self.yaw)
        if ob.kind == "military":
            yaw -= ob.side * math.radians(ob.angle_deg)
            up = QVector3D(-math.cos(yaw), -math.sin(yaw), 0.0)
            return QVector3D(0.0, 0.0, -1.0), up
        forward = QVector3D(-math.cos(yaw), -math.sin(yaw), 0.0)
        return forward, QVector3D(0.0, 0.0, 1.0)

    def _oblique_shear(self) -> tuple[float, float] | None:
        """How far, across and up the picture, a point is drawn per metre
        it lies deeper than the orbit target: ``(a, b)``, or ``None`` when
        the view is not oblique. In a cavalier or cabinet the depth runs
        off at the slant, up (down, seen from below) and to the chosen
        side; in a military the heights rise straight up — a point a metre
        higher is a metre LESS deep, hence the negative ``b``."""
        ob = self.oblique
        if ob is None or self.perspective:
            return None
        k = ob.reduction
        if ob.kind == "military":
            return 0.0, -k
        t = math.radians(ob.angle_deg)
        below = -1.0 if self.pitch < 0.0 else 1.0
        return ob.side * k * math.cos(t), below * k * math.sin(t)

    def sight(self) -> QVector3D:
        """The direction the picture is projected along, away from the
        eye: every point on a line this way lands on the same pixel.
        :meth:`forward` in every view but an oblique one, where the
        projection slants away from the picture plane's normal — what a
        face turned from the viewer, a profile or a frontal plane is
        judged by."""
        shear = self._oblique_shear()
        f = self.forward()
        if shear is None:
            return f
        a, b = shear
        up = self.up_vector()
        right = QVector3D.crossProduct(f, up).normalized()
        return (f - right * a - up * b).normalized()

    # ---- Derived state ------------------------------------------------------
    def eye(self) -> QVector3D:
        axes = self._oblique_axes()
        if axes is not None:
            return self.target - axes[0] * self.distance
        cp = math.cos(self.pitch)
        sp = math.sin(self.pitch)
        cy = math.cos(self.yaw)
        sy = math.sin(self.yaw)
        return self.target + QVector3D(
            self.distance * cp * cy,
            self.distance * cp * sy,
            self.distance * sp,
        )

    def forward(self) -> QVector3D:
        """Unit view direction, eye → target."""
        d = self.target - self.eye()
        return d.normalized() if d.lengthSquared() > 1e-18 else QVector3D(0, 1, 0)

    def up_vector(self) -> QVector3D:
        """The up vector every projection must use: ``up`` itself, unless
        the sight line runs along it — the exact Top and Bottom views —
        where ``lookAt`` has no right and a cross product gives nothing.
        There it is the limit of the view a hair short of vertical: north
        up the screen in Top (y+ at the default yaw), the same axis the
        other way in Bottom, so the exact view looks like the 89° one it
        replaces, only straight. A rolled ``up`` (the composer turning a
        plan) is never along the sight line and comes back as it is.

        A ``roll_deg`` turns that up about the sight line (positive turns
        the camera to the left, the picture to the right). Panning, Zoom
        Extents and the picture itself all read the up from here, so they
        agree. A two-point perspective keeps its verticals upright and
        takes no roll, nor does an oblique view: its picture plane is
        square to the world."""
        axes = self._oblique_axes()
        if axes is not None:
            return QVector3D(axes[1])
        f = self.forward()
        base = -self.up if self.inverted else self.up
        if abs(QVector3D.dotProduct(f, base)) < 0.9999:
            up = base
        else:
            sign = -1.0 if self.pitch > 0 else 1.0
            if self.inverted:
                sign = -sign
            up = QVector3D(sign * math.cos(self.yaw),
                           sign * math.sin(self.yaw), 0.0)
        if self.roll_deg and self._level_forward() is None:
            from PySide6.QtGui import QQuaternion
            up = QQuaternion.fromAxisAndAngle(f, self.roll_deg).rotatedVector(up)
        return up

    def roll_with_ref(self, angle_rad: float, pivot: QVector3D | None = None) -> None:
        """Roll the view about the sight line through *pivot*.

        :meth:`roll` turns the picture about the camera target, which is
        the centre of the screen. Navigation anchored on a pivot (the last
        selection or the point under the cursor) has to turn about THAT
        point instead: the whole camera (eye and target) swings around the
        axis through *pivot* parallel to the sight line while its up turns
        by the same angle, so the pivot keeps the same pixel and the image
        rolls around it. Without a usable *pivot* this is :meth:`roll`,
        which leaves the camera pose untouched.
        """
        before = self.roll_deg
        self.roll(angle_rad)
        if self.roll_deg == before:
            # Two-point/oblique views take no roll (and a zero angle is no
            # move either): rotating the pose would slide the pivot.
            return
        if pivot is None:
            return
        try:
            if not all(math.isfinite(c) for c in
                       (pivot.x(), pivot.y(), pivot.z())):
                return
        except (AttributeError, TypeError, ValueError):
            return
        from PySide6.QtGui import QQuaternion

        old_target = QVector3D(self.target)
        # Turn the camera about the pivot around the sight line. The eye
        # follows from yaw/pitch/distance and the direction from the target
        # to the eye is the axis itself, so the pose angles do not change:
        # only the target's place in the world does.
        axis = self.forward()
        rot = QQuaternion.fromAxisAndAngle(axis, math.degrees(angle_rad))
        self.target = pivot + rot.rotatedVector(self.target - pivot)
        if not self.is_finite():
            self.target = old_target
            self.roll_deg = before

    def roll(self, angle_rad: float) -> None:
        """Roll the view around its forward axis by *angle_rad* radians
        (the 3D mouse's Orbit Z, PR #1406).

        It turns :attr:`roll_deg`, the same roll Camera Settings sets: the
        up the camera keeps (``up``) stays Z, so orbiting, the standard
        views and a scene's saved lens all go on agreeing with it, and the
        roll is undone the way it is set. A two-point perspective takes no
        roll (see :meth:`up_vector`), so there it does nothing.
        """
        angle = float(angle_rad)
        if (not math.isfinite(angle) or abs(angle) < 1e-12 or self.two_point
                or self.is_oblique()):
            return
        self.roll_deg = math.remainder(self.roll_deg + math.degrees(angle),
                                       360.0)

    # ---- First person (Position Camera / Look Around / Walk) ---------------
    # The orbit model stays: a walkthrough only ever asks "the eye is HERE,
    # looking THERE", and that is a target at ``distance`` along the look
    # direction. Nothing else in the viewport has to learn a second camera.

    def look_from(self, eye: QVector3D, direction: QVector3D) -> None:
        """Put the eye at ``eye`` looking along ``direction`` (any length).
        A near-vertical look keeps just off the pole, like ``orbit``."""
        # Orbit locked: the look never turns (Look Around, a walk).
        if self.part_locked("orbit"):
            return
        d = QVector3D(direction)
        if d.lengthSquared() < 1e-18:
            d = self.forward()
        d = d.normalized()
        # eye = target + distance·(cp·cy, cp·sy, sp): the eye sits BEHIND
        # the target along -forward, so the spherical angles come from -d.
        pitch = math.asin(max(-1.0, min(1.0, -d.z())))
        pitch = max(min(pitch, math.radians(89.0)), math.radians(-89.0))
        if abs(math.cos(pitch)) > 1e-9:
            yaw = math.atan2(-d.y(), -d.x())
        else:
            yaw = self.yaw
        self.yaw, self.pitch = yaw, pitch
        self.target = eye + d * self.distance

    def turn(self, d_yaw_deg: float, d_pitch_deg: float) -> None:
        """Turn the head: the eye stays put, the look direction swings by
        ``d_yaw_deg`` to the right (clockwise seen from above) and
        ``d_pitch_deg`` upward."""
        # Orbit locked: the head does not turn either.
        if self.part_locked("orbit"):
            return
        eye = self.eye()
        d = self.forward()
        yaw = math.atan2(d.y(), d.x()) - math.radians(d_yaw_deg)
        pitch = math.asin(max(-1.0, min(1.0, d.z()))) + math.radians(d_pitch_deg)
        pitch = max(min(pitch, math.radians(89.0)), math.radians(-89.0))
        cp = math.cos(pitch)
        self.look_from(eye, QVector3D(cp * math.cos(yaw), cp * math.sin(yaw),
                                      math.sin(pitch)))

    def move_eye(self, delta: QVector3D) -> None:
        """Walk: eye and target move together, the look stays the same."""
        self.target = self.target + delta

    #: Two-point perspective gives way to the ordinary one past this pitch
    #: (about 78°): looking nearly straight down, the frustum shift that
    #: keeps the target centred grows without bound.
    _TWO_POINT_MIN_COS = 0.2

    def _level_forward(self) -> QVector3D | None:
        """The level sight line of a two-point perspective — the view
        direction with its slope taken out — or ``None`` when the view is
        an ordinary one (the mode off, parallel, or looking too steeply)."""
        if not (self.two_point and self.perspective):
            return None
        f = self.forward()
        h = QVector3D(f.x(), f.y(), 0.0)
        if h.length() < self._TWO_POINT_MIN_COS:
            return None
        return h / h.length()

    # ---- Stereo: one world, two cameras ------------------------------------
    def right_vector(self) -> QVector3D:
        """The camera's own right on screen, as ``view_matrix`` has it."""
        level = self._level_forward()
        forward = level if level is not None else self.forward()
        up = QVector3D(0.0, 0.0, 1.0) if level is not None else self.up_vector()
        r = QVector3D.crossProduct(forward, up)
        return r.normalized() if r.lengthSquared() > 1e-18 else QVector3D(1, 0, 0)

    def target_depth(self) -> float:
        """The depth of the orbit target along the line of sight."""
        level = self._level_forward()
        if level is None:
            return self.distance
        return max(QVector3D.dotProduct(self.target - self.eye(), level), 1e-9)

    def depth_of(self, point: QVector3D) -> float:
        """How far ``point`` lies in front of the eye along the sight line
        (the near plane's normal), at least a hair above zero.

        This is what one pixel of pan is worth at that point and the plane
        a camera turn about it keeps square to the view — the same measure
        :meth:`target_depth` gives the orbit target. A gamepad pan and
        zoom that must feel anchored on a selected object use it instead of
        the distance to the target, which may be nowhere near the object.
        """
        return max(QVector3D.dotProduct(point - self.eye(), self.forward()),
                   1e-9)

    def eye_camera(self, offset: float,
                   zero_parallax: float | None = None) -> "OrbitCamera":
        """A copy of this camera as one eye of a stereo pair, ``offset``
        metres along its right (negative for the left eye); this camera is
        not touched.

        The axes stay parallel (never toe-in, which makes keystone and
        vertical disparity) and the frustum shifts so the plane
        ``zero_parallax`` metres along the line of sight, by default the
        orbit target's, stays at screen depth: nearer things come out of the
        screen, farther ones go in. In perspective, two-point included, the
        eye moves and a point at depth ``Z`` lands ``offset * (1 - C / Z)``
        metres, measured on that plane at depth ``C``, from where this
        camera shows it. A parallel view does not change when its eye moves,
        so it is sheared about that plane instead, with the same disparity
        per metre of depth as the perspective at the plane."""
        eye = copy.copy(self)
        # A locked camera refuses a new target; its eye is a new camera
        # (copy.copy carried the lock along).
        eye.locked = False
        eye.lock_parts = frozenset()
        eye.up = QVector3D(self.up)
        eye.target = QVector3D(self.target)
        eye.eye_offset = float(offset)
        eye.zero_parallax = float(self.target_depth() if zero_parallax is None
                                  else zero_parallax)
        if self.perspective:
            eye.target = eye.target + self.right_vector() * eye.eye_offset
        return eye

    def view_matrix(self) -> QMatrix4x4:
        m = QMatrix4x4()
        level = self._level_forward()
        if level is not None:
            # The picture plane stands upright, so verticals stay vertical;
            # the projection's shift (below) puts the target back on centre.
            eye = self.eye()
            m.lookAt(eye, eye + level, QVector3D(0.0, 0.0, 1.0))
            return m
        m.lookAt(self.eye(), self.target, self.up_vector())
        return m

    def projection_matrix(self) -> QMatrix4x4:
        m = QMatrix4x4()
        if self.perspective:
            # The near plane follows the camera in: at any normal working
            # distance it is the usual 0.1 m, and only when you come right up
            # to something does it step back out of the way — otherwise the
            # near plane itself is what stops you.
            near = self.near_plane()
            level = self._level_forward()
            if level is not None or self.eye_offset:
                half_h = near * math.tan(math.radians(self.fov_deg) / 2.0)
                half_w = half_h * self.aspect
                shift_x = shift_y = 0.0
                if self.eye_offset and self.zero_parallax > 0.0:
                    # One eye of a pair (PR #1311): the window on the near
                    # plane slides so the zero-parallax plane stays put.
                    shift_x = -self.eye_offset * near / self.zero_parallax
                if level is not None:
                    # A view camera's rise: the frustum slides up or down by
                    # the target's height over the level sight line, so what
                    # you orbit around stays in the middle of the screen.
                    rel = self.target - self.eye()
                    depth = QVector3D.dotProduct(rel, level)
                    shift_y = rel.z() * near / depth
                    shift_x += self.pan_shift_x * 2.0 * half_w
                    shift_y += self.pan_shift_y * 2.0 * half_h
                sx, sy = self._shift(half_w, half_h)
                m.frustum(-half_w + shift_x + sx, half_w + shift_x + sx,
                          -half_h + shift_y + sy, half_h + shift_y + sy,
                          near, self.far_plane())
                return m
            if self.shift_x or self.shift_y:
                half_h = near * math.tan(math.radians(self.fov_deg) / 2.0)
                half_w = half_h * self.aspect
                sx, sy = self._shift(half_w, half_h)
                m.frustum(-half_w + sx, half_w + sx, -half_h + sy,
                          half_h + sy, near, self.far_plane())
                return m
            m.perspective(self.fov_deg, self.aspect, near, self.far_plane())
        else:
            # Parallel projection — size derived from camera distance so the
            # framing matches what the user sees in perspective.
            half_h = self.distance * math.tan(math.radians(self.fov_deg) / 2.0)
            half_w = half_h * self.aspect
            depth = self.parallel_depth()
            sx, sy = self._shift(half_w, half_h)
            near = -depth if self.clip_near is None else self.clip_near
            far = depth if self.clip_far is None else self.clip_far
            if far <= near:
                near, far = -depth, depth
            m.ortho(-half_w + sx, half_w + sx, -half_h + sy, half_h + sy,
                    near, far)
            shear = self._oblique_shear()
            if shear is not None:
                # An oblique view (#1257): a point Z deep is drawn
                # (a, b) * (Z - C) off the picture plane's own projection,
                # C being the orbit target's depth — the target's plane stays
                # where an ordinary parallel view has it. Depth is untouched,
                # so what hides what does not change.
                a, b = shear
                c = self.distance
                m = m * QMatrix4x4(1.0, 0.0, -a, -a * c,
                                   0.0, 1.0, -b, -b * c,
                                   0.0, 0.0, 1.0, 0.0,
                                   0.0, 0.0, 0.0, 1.0)
            if self.eye_offset and self.zero_parallax > 0.0:
                # One eye of a pair: x' = x + (offset / C) * (Z - C), with
                # Z = -z in eye space, a shear about the plane at depth C.
                k = self.eye_offset / self.zero_parallax
                m = m * QMatrix4x4(1.0, 0.0, -k, -self.eye_offset,
                                   0.0, 1.0, 0.0, 0.0,
                                   0.0, 0.0, 1.0, 0.0,
                                   0.0, 0.0, 0.0, 1.0)
        return m

    def _shift(self, half_w: float, half_h: float) -> tuple[float, float]:
        """The frame shift as offsets of a frustum ``2·half_w`` wide and
        ``2·half_h`` tall."""
        return (self.shift_x * 2.0 * half_w, self.shift_y * 2.0 * half_h)

    def parallel_depth(self) -> float:
        """How far in front of and behind the eye a parallel view reaches.

        The depth buffer splits this range evenly, so ±``far_plane()`` —
        ±10 km — left 1.2 mm steps: a smooth surface and the lines over it
        traded places in a zigzag that perspective, with its 0.1 m near
        plane, never showed (issue #874). With what the view holds known
        (``depth_reach``), the range is a few times its reach from the eye
        — room for the axes, guides and a drag past it — and never more
        than before."""
        far = self.far_plane()
        reach = self.depth_reach
        if reach is None:
            return far
        centre, radius = reach
        held = (self.eye() - centre).length() + float(radius)
        if not math.isfinite(held):
            return far
        return min(far, max(self.distance * FAR_PER_DISTANCE,
                            held * PARALLEL_REACH_MARGIN, 1.0))

    def near_plane(self) -> float:
        """The near clipping distance in perspective: the usual ``znear``
        at any working distance, stepping back with the camera when you come
        right up to something — otherwise the near plane itself is what
        stops you — but never closer than :data:`NEAR_FLOOR`. A ``clip_near``
        set by hand is used as it is (Camera Settings ▸ Clipping)."""
        if self.clip_near is not None:
            return max(float(self.clip_near), NEAR_FLOOR)
        return min(self.znear, max(self.distance * 0.02, NEAR_FLOOR))

    def min_distance(self, at: QVector3D | None = None) -> float:
        """How close the camera may come to ``at`` (the target when not
        given): :data:`MIN_DISTANCE` near the origin, rising with the
        distance from it up to :data:`MIN_DISTANCE_FAR`."""
        p = self.target if at is None else at
        far = math.sqrt(p.x() * p.x() + p.y() * p.y() + p.z() * p.z())
        if not math.isfinite(far):
            return MIN_DISTANCE_FAR
        return min(MIN_DISTANCE_FAR, max(MIN_DISTANCE, far * _MIN_PER_METRE))

    def far_plane(self) -> float:
        """The far clipping distance: ``zfar`` at any working distance,
        growing with the orbit distance when zoomed far out (#340); a
        ``clip_far`` set by hand is used as it is, never nearer than just
        past the near plane."""
        if self.clip_far is not None:
            return max(float(self.clip_far), self.near_plane() * 1.01)
        return max(self.zfar, self.distance * FAR_PER_DISTANCE)

    # ---- Navigation ---------------------------------------------------------
    def orbit(self, dx_pixels: float, dy_pixels: float, viewport_h: int,
              free: bool = False) -> None:
        """Turn the model under the cursor, Blender style.

        Both axes GRAB THE MODEL: drag right and the model swings right,
        drag down and it tips down — you come up over it and see its top.
        Same gesture as :meth:`pan`, and that is the check that matters,
        because until 2026-09-09 the vertical axis disagreed with it:
        ``pitch`` went the other way, so dragging down moved the CAMERA
        down and the model appeared to slide up while the horizontal axis
        kept grabbing. Two users reported it the same day (GitHub #7 and
        an e-mail), neither able to say which of the two axes was wrong —
        which is exactly what a single inverted axis feels like from the
        outside.

        Callers that let the user ask for the old feel negate ``dy_pixels``
        (Preferences ▸ Invert vertical orbit); the convention itself lives
        here.

        ``free`` (Preferences ▸ Free orbit, #1743) lets the eye go on over
        the top or under the bottom instead of stopping a degree short: it
        comes down the far side half a turn round, upside down
        (:attr:`inverted`). Upside down the picture is turned over, so both
        angles move the other way and the model keeps following the hand.
        """
        # Orbit locked (#1772): the view keeps looking the same way.
        if self.part_locked("orbit"):
            return
        scale = math.pi / max(viewport_h, 1)
        inverted = self.inverted
        hand = -1.0 if inverted else 1.0
        yaw = self.yaw - hand * dx_pixels * scale
        pitch = self.pitch + hand * dy_pixels * scale
        if free:
            half = math.pi / 2.0
            if pitch > half or pitch < -half:
                # over a pole: the same eye, at the mirrored elevation
                # seen from half a turn round, with the picture turned over
                pitch = (math.pi if pitch > 0 else -math.pi) - pitch
                yaw += math.pi
                inverted = not inverted
        else:
            # Clamp to just shy of poles to avoid the up-vector singularity.
            pitch = max(min(pitch, math.radians(89.0)), math.radians(-89.0))
        self.yaw = yaw
        self.pitch = pitch               # an outside pitch is upright …
        if inverted and not self.locked:
            self.inverted = True         # … this one may be upside down

    def orbit_about(self, pivot: QVector3D, dx_pixels: float,
                    dy_pixels: float, viewport_h: int,
                    free: bool = False) -> None:
        """:meth:`orbit` around ``pivot`` instead of the target (#164).

        Same drag convention and the same yaw/pitch change, but the whole
        camera (eye AND target) turns rigidly about ``pivot``: the model
        point the gesture started on stays where it was on screen, instead
        of the view swinging around the target -- which, on a model far
        from the origin, was a point nowhere near what you were looking at.
        The yaw turn is about the world vertical through the pivot, the
        pitch turn about the view's horizontal axis, so the horizon stays
        level (no roll) and the distance to the target never changes.

        A ``free`` orbit (#1743) may carry the eye over a pole, where the
        angles jump half a turn; the camera then turns as the frame it
        sees does, from the old right/up/forward to the new ones.
        """
        # Not even its target moves: the turn about a pivot carries it.
        if self.part_locked("orbit"):
            return
        from PySide6.QtGui import QQuaternion

        if not all(math.isfinite(c) for c in (pivot.x(), pivot.y(), pivot.z())):
            self.orbit(dx_pixels, dy_pixels, viewport_h, free)  # about the target
            return
        old_yaw, old_pitch = self.yaw, self.pitch
        old_inverted = self.inverted
        old_target = QVector3D(self.target)
        if free or old_inverted:
            before = self._view_frame()
            self.orbit(dx_pixels, dy_pixels, viewport_h, free)
            after = self._view_frame()
            v = self.target - pivot
            coords = [QVector3D.dotProduct(v, axis) for axis in before]
            self.target = pivot + (after[0] * coords[0] + after[1] * coords[1]
                                   + after[2] * coords[2])
            if not self.is_finite():
                self.yaw, self.pitch, self.target = old_yaw, old_pitch, old_target
                if old_inverted and not self.locked:
                    self.inverted = True
            return
        self.orbit(dx_pixels, dy_pixels, viewport_h)     # the angles, clamped
        d_yaw = self.yaw - old_yaw
        d_pitch = self.pitch - old_pitch
        if abs(d_yaw) < 1e-12 and abs(d_pitch) < 1e-12:
            return
        z = QVector3D(0.0, 0.0, 1.0)
        rot_yaw = QQuaternion.fromAxisAndAngle(z, math.degrees(d_yaw))
        # the eye's direction from the target after the yaw turn; raising
        # its elevation is a turn about (offset x Z), right-handed
        cp = math.cos(old_pitch)
        offset = QVector3D(cp * math.cos(self.yaw), cp * math.sin(self.yaw),
                           math.sin(old_pitch))
        axis = QVector3D.crossProduct(offset, z)
        if axis.length() < 1e-9:
            rot = rot_yaw
        else:
            rot = QQuaternion.fromAxisAndAngle(
                axis.normalized(), math.degrees(d_pitch)) * rot_yaw
        self.target = pivot + rot.rotatedVector(self.target - pivot)
        if not self.is_finite():
            # A pivot so far away that the turn overflowed: keep the pose the
            # gesture had, never a NaN one (#485).
            self.yaw, self.pitch, self.target = old_yaw, old_pitch, old_target

    def _view_frame(self) -> tuple[QVector3D, QVector3D, QVector3D]:
        """Right, up and forward of the picture, orthonormal: the frame an
        orbit about a pivot turns the camera with (:meth:`orbit_about`)."""
        f = self.forward()
        right = QVector3D.crossProduct(f, self.up_vector()).normalized()
        up = QVector3D.crossProduct(right, f).normalized()
        return right, up, f

    def pan(self, dx_pixels: float, dy_pixels: float, viewport_h: int,
            depth: float | None = None) -> None:
        """Slide the view by a drag of ``(dx, dy)`` pixels.

        ``depth`` is how far in front of the eye the point grabbed under
        the cursor lies: in perspective, a pixel spans more the deeper it
        is, so moving by that depth keeps the grabbed point under the
        cursor, as users expect. Without it the pan used the distance to
        the orbit target, which zooming in shrinks to 2 cm: at full zoom a
        wall metres away barely moved (Alejandro Limón, #184). Parallel
        views scale the same at every depth and ignore it."""
        # Pan locked (#1772).
        if self.part_locked("pan"):
            return
        if self._level_forward() is not None:
            # In two-point mode, move the picture across the frame like a
            # drafting canvas. The eye and target stay fixed, so perspective
            # does not change. Offsets are fractions of the frame dimensions.
            h = max(viewport_h, 1)
            w = max(h * self.aspect, 1.0)
            self.pan_shift_x = max(
                -MAX_SHIFT, min(MAX_SHIFT, self.pan_shift_x - dx_pixels / w))
            self.pan_shift_y = max(
                -MAX_SHIFT, min(MAX_SHIFT, self.pan_shift_y + dy_pixels / h))
            return
        cp = math.cos(self.pitch)
        sp = math.sin(self.pitch)
        cy = math.cos(self.yaw)
        sy = math.sin(self.yaw)
        # View direction (eye → target): the eye sits at
        # target + distance·(cp·cy, cp·sy, sp), so forward is its negation.
        # Using +that vector flipped screen-right, inverting horizontal pan.
        forward = QVector3D(-cp * cy, -cp * sy, -sp)
        if self.is_oblique():
            # An oblique view's picture plane is not where the angles put
            # the eye (see ``_oblique_axes``); the pan slides along it.
            forward = self.forward()
        right = QVector3D.crossProduct(forward, self.up_vector()).normalized()
        screen_up = QVector3D.crossProduct(right, forward).normalized()
        span = self.distance
        if (self.perspective and depth is not None and math.isfinite(depth)
                and depth > 1e-6):
            span = depth
        world_per_pixel = (
            2.0
            * span
            * math.tan(math.radians(self.fov_deg) / 2.0)
            / max(viewport_h, 1)
        )
        self.target = self.target - right * (dx_pixels * world_per_pixel)
        self.target = self.target + screen_up * (dy_pixels * world_per_pixel)

    def zoom(self, steps: float) -> None:
        # Zoom locked (#1772).
        if self.part_locked("zoom"):
            return
        factor = 0.9 ** steps
        self.distance = max(self.min_distance(),
                            min(self.distance * factor, MAX_DISTANCE))

    def zoom_to(self, steps: float, focus: QVector3D,
                min_step: float = 0.0) -> None:
        """Zoom keeping the world point ``focus`` (under the cursor) fixed on
        screen, as usual. The whole frame scales toward ``focus``, so both
        the distance and the target move by the same factor.

        Two escapes from the "stuck" close-up (the orbit distance pinned at
        :meth:`min_distance`): zooming IN keeps sliding the target toward the
        focus even when the distance cannot shrink any more, and zooming OUT
        retreats the eye by at least ``min_step`` (the viewport passes ~1 %
        of the model's size) — at 2 cm a plain 10 % step was 2 mm per
        notch, dozens of notches to see anything, so users reached for Zoom
        Extents instead.

        Zooming OUT has a ceiling, though: once the eye is MAX_DISTANCE
        from the focus, or the distance is pinned there, the frame stops
        growing. Until 0.5.7 the target kept scaling away from the focus
        ×1.11 per notch with the distance already pinned — 125 km after a
        hundred notches, where float32 can no longer draw the model, then
        infinity and NaN, and a camera that refused to save (#383)."""
        # Zoom locked (#1772): toward the cursor would slide the view.
        if self.part_locked("zoom"):
            return
        eye_before = self.eye()
        if steps < 0 and (eye_before - focus).length() >= MAX_DISTANCE:
            self.zoom(steps)
            return
        factor = 0.9 ** steps
        new_distance = max(self.min_distance(focus),
                           min(self.distance * factor, MAX_DISTANCE))
        if steps < 0 and self.distance > 0.0:
            # the frame grows only as much as the distance could
            factor = min(factor, new_distance / self.distance)
        before = (QVector3D(self.target), self.distance)
        self.target = focus + (self.target - focus) * factor
        self.distance = new_distance
        if steps < 0 and min_step > 0.0 and new_distance < MAX_DISTANCE:
            moved = (self.eye() - eye_before).length()
            if moved < min_step:
                # The eye backs off along the view by growing the DISTANCE,
                # the target staying on what you look at — the same eye as
                # pushing the target back, but the distance keeps meaning
                # how far the model is. Pushing the target left a 2 cm
                # distance tens of metres out after a deep zoom-in, and the
                # near plane derived from it (0.4 mm) made every surface
                # less than a metre from another flicker (#579).
                self.distance = min(MAX_DISTANCE,
                                    self.distance + (min_step - moved))
        if not self.is_finite():
            self.target, self.distance = before

    def is_finite(self) -> bool:
        """Every number of the pose is a real number (no NaN, no inf)."""
        t = self.target
        return all(math.isfinite(v) for v in (
            t.x(), t.y(), t.z(), self.distance, self.yaw, self.pitch))

    def sees_from_below(self, z: float) -> bool:
        """The view looks at the horizontal plane at height ``z`` from
        underneath: in perspective the eye is at or below it; in parallel
        projection, whose eye is only a point at ``distance``, the view
        looks upward. The ground's shadows are not drawn then (#1301)."""
        if self.perspective:
            return self.eye().z() <= z
        # ``sight``: a cavalier seen from below looks up at the ground
        # though its picture plane stands upright.
        return self.sight().z() > 1e-9

    def set_aspect(self, w: int, h: int) -> None:
        self.aspect = max(w, 1) / max(h, 1)

    def toggle_projection(self) -> None:
        self.perspective = not self.perspective
        self.two_point = False
        self.oblique = None

    def toggle_two_point(self) -> None:
        """Camera ▸ Two-Point Perspective; turning it on also
        turns a parallel view back into a perspective."""
        self.two_point = not self.two_point
        if self.two_point:
            self.perspective = True
            self.oblique = None

    #: The projections a camera can show: the View toolbar's three quick
    #: buttons, then the oblique ones (Camera ▸ Oblique Projection).
    PROJECTIONS = ("parallel", "perspective", "two_point", "oblique")

    #: The oblique projection a camera that never had one takes, and the
    #: last one this camera showed (``set_projection("oblique")`` brings it
    #: back after a spell in perspective).
    _last_oblique = None

    def projection_mode(self) -> str:
        """``"parallel"``, ``"perspective"``, ``"two_point"`` or
        ``"oblique"`` — what the camera is showing. ``two_point`` set on a
        parallel camera is no two-point view, so it reads parallel."""
        if not self.perspective:
            return "oblique" if self.oblique is not None else "parallel"
        return "two_point" if self.two_point else "perspective"

    def set_projection(self, mode: str) -> None:
        """Put the camera in one of :attr:`PROJECTIONS` (an unknown name
        is ignored). The pose — target, angles, distance — is untouched,
        but for an oblique view's face (see :meth:`set_oblique`)."""
        if mode not in self.PROJECTIONS:
            return
        if mode == "oblique":
            self.set_oblique(self.oblique or self._last_oblique or Oblique())
            return
        if self.oblique is not None:
            self._last_oblique = self.oblique
        self.perspective = mode != "parallel"
        self.two_point = mode == "two_point"
        self.oblique = None

    def set_oblique(self, oblique: "Oblique") -> None:
        """Show ``oblique`` (an :class:`Oblique`). Coming from another
        projection, the camera turns to face the side of the world it
        looked at most squarely — from a corner, the face on its left, so
        the classic iso corner gives the front — and orbiting then steps
        from face to face."""
        if not isinstance(oblique, Oblique):
            return
        if self.part_locked("orbit"):          # the projection is the orbit's
            return
        if not self.is_oblique():
            self.yaw = _face_yaw(self.yaw)
        self.perspective = False
        self.two_point = False
        self.oblique = oblique
        self._last_oblique = oblique

    # ---- Navigation presets ------------------------------------------------
    def fit_to(self, min_pt: QVector3D, max_pt: QVector3D, margin: float = 1.3) -> None:
        """Center the camera on the AABB and back up enough to frame it."""
        # Pan or zoom locked: framing would half move the view; it stays.
        if self.part_locked("pan") or self.part_locked("zoom"):
            return
        center = QVector3D(
            (min_pt.x() + max_pt.x()) * 0.5,
            (min_pt.y() + max_pt.y()) * 0.5,
            (min_pt.z() + max_pt.z()) * 0.5,
        )
        diag = (max_pt - min_pt).length()
        floor = self.min_distance(center)
        if diag < 1e-9:
            diag = _EMPTY_SIZE       # an empty scene still needs a distance
        diag = max(diag, floor)
        self.target = center
        fov_rad = math.radians(self.fov_deg)
        self.distance = max(diag * margin / (2.0 * math.tan(fov_rad / 2.0)),
                            floor)

    def fit_box(self, min_pt: QVector3D, max_pt: QVector3D,
                margin: float = 1.1) -> None:
        """Zoom Extents: frame the box as the camera looks at it NOW.

        ``fit_to`` frames the box's bounding SPHERE, which does not depend
        on the view — so after an orbit or a standard view it gave back the
        very same target and distance, and a second Zoom Extents did
        nothing even with the model a fraction of the screen (Marco: «a
        veces no hace efecto, en determinadas posiciones»). Here the eight
        corners are measured along the camera's right and up, so the model
        fills the window in this orientation and for this window shape;
        in perspective the camera also backs off by how far the box comes
        toward it, so the near side is not cut by the frame."""
        # Pan or zoom locked: framing would half move the view; it stays.
        if self.part_locked("pan") or self.part_locked("zoom"):
            return
        f = self.forward()
        r = QVector3D.crossProduct(f, self.up_vector())
        if r.lengthSquared() < 1e-18:
            self.fit_to(min_pt, max_pt)
            return
        r = r.normalized()
        u = QVector3D.crossProduct(r, f)
        xs = (min_pt.x(), max_pt.x())
        ys = (min_pt.y(), max_pt.y())
        zs = (min_pt.z(), max_pt.z())
        corners = [QVector3D(x, y, z) for x in xs for y in ys for z in zs]
        center = (min_pt + max_pt) * 0.5
        pr = [QVector3D.dotProduct(c - center, r) for c in corners]
        pu = [QVector3D.dotProduct(c - center, u) for c in corners]
        shear = self._oblique_shear()
        if shear is not None:
            # An oblique view draws a corner off by its depth past the
            # target's (#1257); sliding the target across the picture
            # keeps that depth, so the box is measured as drawn.
            a, b = shear
            pf = [QVector3D.dotProduct(c - center, f) for c in corners]
            pr = [x + a * d for x, d in zip(pr, pf)]
            pu = [y + b * d for y, d in zip(pu, pf)]
        target = center + r * ((max(pr) + min(pr)) * 0.5) \
            + u * ((max(pu) + min(pu)) * 0.5)
        half_w = (max(pr) - min(pr)) * 0.5
        half_h = (max(pu) - min(pu)) * 0.5
        t = math.tan(math.radians(self.fov_deg) / 2.0)
        aspect = self.aspect if self.aspect > 1e-6 else 1.0
        floor = self.min_distance(target)
        half = max(half_h, half_w / aspect, floor) * margin
        distance = half / t
        if self.perspective:
            toward = max(-QVector3D.dotProduct(c - target, f)
                         for c in corners)
            distance += max(toward, 0.0)
        self.target = target
        self.distance = min(max(distance, floor), MAX_DISTANCE)
        if self.perspective:
            self._settle_perspective_fit(corners, margin)

    def _settle_perspective_fit(self, corners, margin: float) -> None:
        """The perspective estimate above backs off for the NEAREST corner
        as if every corner were that close, and centres the box in space,
        not on screen — a deep box came out at 60 % of the window and low.
        Measure the real projection: slide the target so the box is centred
        on screen, then walk the distance in until its wider half-span sits
        at ``1 / margin`` of the window — never past a corner reaching the
        camera."""
        from PySide6.QtGui import QVector4D
        goal = 1.0 / margin
        t = math.tan(math.radians(self.fov_deg) / 2.0)
        for _ in range(8):
            mvp = self.projection_matrix() * self.view_matrix()
            xs, ys = [], []
            for c in corners:
                p = mvp.map(QVector4D(c.x(), c.y(), c.z(), 1.0))
                if p.w() <= 1e-9:
                    return
                xs.append(p.x() / p.w())
                ys.append(p.y() / p.w())
            cx = (max(xs) + min(xs)) * 0.5
            cy = (max(ys) + min(ys)) * 0.5
            reach = max((max(xs) - min(xs)) * 0.5, (max(ys) - min(ys)) * 0.5)
            if reach <= 0.0:
                return
            if abs(reach - goal) < 0.005 and abs(cx) < 0.005 and abs(cy) < 0.005:
                return
            f = self.forward()
            r = QVector3D.crossProduct(f, self.up_vector()).normalized()
            u = QVector3D.crossProduct(r, f)
            half_h = self.distance * t
            self.target = self.target + r * (cx * half_h * self.aspect) \
                + u * (cy * half_h)
            nearest = max(-QVector3D.dotProduct(c - self.target, f)
                          for c in corners)
            gap = self.distance - nearest       # eye to the nearest corner
            self.distance = min(max(nearest + gap * reach / goal,
                                    self.min_distance()), MAX_DISTANCE)

    # Yaw / pitch presets for standard architectural views (Z-up convention).
    # Top and Bottom are EXACTLY vertical: at 89° the parallel projection
    # showed every vertical edge as a short line and a plan came out a
    # hair oblique (@pacaeiro, issue #45: «Top and Bottom views are not
    # straight (camera not perpendicular to view)»). ``up_vector`` keeps
    # lookAt and the camera bases from degenerating there.
    _STANDARD_VIEWS = {
        "top":    (math.radians(-90.0), math.radians(90.0)),
        "bottom": (math.radians(-90.0), math.radians(-90.0)),
        "front":  (math.radians(-90.0), 0.0),
        "back":   (math.radians(90.0), 0.0),
        "right":  (0.0, 0.0),
        "left":   (math.radians(180.0), 0.0),
        "iso":    (math.radians(-45.0), math.radians(30.0)),
    }

    #: The four diagonal yaws of the eight isometric views (four above,
    #: four below). -45° comes first so it wins the ties — the classic corner.
    _ISO_YAWS = (-45.0, 45.0, 135.0, 225.0)
    _ISO_PITCH_DEG = 30.0
    #: How far UP the camera must look before the Iso command picks a view
    #: from below (#1181): a camera held about level — at eye height, after
    #: Walk or Look Around — still gets a corner above, as the command's
    #: tooltip says; only a camera clearly looking up from underneath the
    #: model gets one of the four below.
    _ISO_BELOW_DEG = 10.0

    def set_view(self, name: str) -> None:
        # Orbit locked: no other standard view.
        if self.part_locked("orbit"):
            return
        preset = self._STANDARD_VIEWS.get(name)
        if preset is None:
            return
        self.yaw, self.pitch = preset

    def snap_iso(self) -> None:
        """Snap to the isometric orientation nearest the current camera pose.

        The static ``"iso"`` preset is one fixed corner, so the command
        always swung the camera there no matter where it was. The eight
        isometric views (four diagonal yaws, seen from above or below)
        are the same picture from different corners; the command now
        lands on whichever one the camera already points nearest to, so
        the swing is the shortest available. ``set_view("iso")`` stays
        the deterministic corner for sheets and scripts.

        Above or below is decided first: below only when the camera looks
        up by more than ``_ISO_BELOW_DEG`` (#1181) — nearly level, a
        degree up was enough to land underneath the model.
        """
        # Orbit locked: no other standard view.
        if self.part_locked("orbit"):
            return
        f = self.forward()
        below = f.z() > math.sin(math.radians(self._ISO_BELOW_DEG))
        best_yaw = math.radians(self._ISO_YAWS[0])
        best_pitch = math.radians(self._ISO_PITCH_DEG)
        best_dot = -2.0
        for sign in ((-1.0,) if below else (1.0,)):
            pitch = sign * math.radians(self._ISO_PITCH_DEG)
            cp = math.cos(pitch)
            sp = math.sin(pitch)
            for yaw_deg in self._ISO_YAWS:
                yaw = math.radians(yaw_deg)
                # The direction the camera looks from that corner.
                d = QVector3D(-cp * math.cos(yaw), -cp * math.sin(yaw), -sp)
                dot = QVector3D.dotProduct(f, d)
                if dot > best_dot:
                    best_dot = dot
                    best_yaw, best_pitch = yaw, pitch
        self.yaw, self.pitch = best_yaw, best_pitch
