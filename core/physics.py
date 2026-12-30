# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Rigid bodies for the games engine (0.6.6), without Qt or OpenGL.

:mod:`core.game` moves ONE body at a time and keeps it out of walls. Here
things have weight: they fall, pile up, push each other, roll, hang from
hinges and fly apart. The sums are done by the Rust engine::

    physics = app.physics_world()            # the model, fixed
    physics.ground_plane()                   # if the model has no floor
    crate = physics.add_box((0.5, 0.5, 0.5), (0, 0, 3))
    crate.show(app.add_moving_object(core.game.box(0.5, 0.5, 0.5)))

    def on_frame(self, dt):
        physics.step(dt)                     # moves what is shown, too

- :class:`Physics` — the world: things are added to it and it steps.
- :class:`Rigid` — one body; :class:`Joint` — what ties two of them.

Each body's origin is that of the shape of the same name in
:mod:`core.game`: boxes and balls are centred, capsules and cylinders stand
on their lowest point, so one ``position`` serves the body and its drawing.

Metres, seconds, kilograms and radians, Z up, points as ``(x, y, z)``.
Without the Rust engine there is no physics: see :func:`available`.
"""
from __future__ import annotations

import math
import weakref
from typing import NamedTuple

import numpy as np

from core import _native

#: How thick :meth:`Physics.ground_plane` is: nothing falls through it.
GROUND_DEPTH = 10.0

KINDS = ("dynamic", "kinematic", "fixed")


def _engine():
    """The engine's class, or None when it is off, missing or too old."""
    cls = getattr(_native.native, "PhysicsWorld", None)
    return cls if hasattr(cls, "poses") else None


def available() -> bool:
    """Whether there is physics here: the Rust engine is on and has it."""
    return _engine() is not None


def _three(value, what) -> tuple:
    try:
        x, y, z = (float(v) for v in value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} is three numbers (x, y, z)") from None
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        raise ValueError(f"{what} must be finite numbers")
    return x, y, z


def _placed(position, matrix, turn) -> np.ndarray:
    """The 4×4 matrix of a ``position`` and a ``turn``, or ``matrix``."""
    if matrix is None:
        if "scale" in turn:
            raise TypeError("a rigid body has no scale: give it its size")
        from core.game import placement
        matrix = placement(_three(position, "a position"), **turn)
    elif turn:
        raise TypeError("a body is placed by a matrix or by a turn, not both")
    m = np.array(matrix, dtype=np.float64)
    if m.shape != (4, 4):
        raise ValueError("a body's matrix is 4×4")
    if not np.isfinite(m).all():
        raise ValueError("a body's placement must be finite numbers")
    return m


def _triangles(shape) -> np.ndarray:
    t = np.asarray(getattr(shape, "triangles", shape), dtype=np.float64)
    return np.ascontiguousarray(t.reshape(-1, 3, 3))


def _number(value) -> tuple:
    return tuple(float(v) for v in value)


class RayHit(NamedTuple):
    """What :meth:`Physics.ray` met."""
    distance: float
    body: "Rigid"
    normal: tuple
    point: tuple


class Rigid:
    """One body of a :class:`Physics`, made by its ``add_…`` methods.

    ``kind`` is ``"dynamic"`` (it has weight), ``"kinematic"`` (it goes
    where :meth:`place` says and pushes what it meets: a lift, a door) or
    ``"fixed"``. ``data`` is the extension's own. Once removed it is no
    longer ``alive``: its position is still the last one it had, and
    anything that acts on it raises ValueError."""

    def __init__(self, physics, world, number, kind, lift, matrix=None) -> None:
        # Weak, and the engine's world apart: no circle keeps a big world
        # alive when the extension lets go of it.
        self._physics = weakref.ref(physics)
        self._world = world
        self._id = number
        self._lift = lift           # from our origin up to the engine's
        self._last = matrix         # where it is, when the engine is not asked
        self._added = matrix        # fixed triangles: where they were added
        self._slot = -1             # its row in the physics' shown ones
        self.kind = kind
        self.obj = None
        self.data = None

    def __repr__(self) -> str:
        where = ", ".join(f"{v:.3f}" for v in self.position)
        return (f"<Rigid {self._id} {self.kind} at ({where})"
                f"{'' if self.alive else ', removed'}>")

    def _live(self):
        if self._world is None:
            raise ValueError("this body is no longer in the physics world")
        return self._world

    @property
    def alive(self) -> bool:
        """False once removed — by ``remove()``, by ``clear()``, or by the
        engine when its numbers went wild."""
        return self._world is not None

    # ---- where -----------------------------------------------------------
    @property
    def matrix(self) -> np.ndarray:
        """Its 4×4 placement, as :func:`core.game.placement` makes them."""
        if self._last is None:
            m = np.array(self._world.poses(np.array([self._id], dtype=np.int64))[0])
            m[:3, 3] -= m[:3, 2] * self._lift
            return m
        return self._last.copy()

    @property
    def position(self) -> tuple:
        return _number(self.matrix[:3, 3])

    def place(self, position=(0.0, 0.0, 0.0), matrix=None, **turn) -> None:
        """Put it there, turned as :func:`core.game.placement` says. A
        dynamic body appears there with the speed it had; a kinematic one
        travels there during the next step, pushing what is in the way."""
        world = self._live()
        m = _placed(position, matrix, turn)
        if self._added is not None:
            # The engine has them in the world: it wants the move since then
            # (with the scale they were added with, or it is no move).
            world.set_pose(self._id, m @ np.linalg.inv(self._added))
            self._last = m
        else:
            centre = m.copy()
            centre[:3, 3] += m[:3, 2] * self._lift
            world.set_pose(self._id, centre)
        if self.obj is None:
            return
        if self.kind == "kinematic":
            physics = self._physics()
            if physics is not None:
                physics._look_at(self)
        else:
            self.obj.place(matrix=m)

    # ---- how it moves ------------------------------------------------------
    @property
    def velocity(self) -> tuple:
        """Metres a second, of its centre of mass."""
        return _number(self._live().velocity(self._id)[:3])

    @velocity.setter
    def velocity(self, value) -> None:
        self._live().set_velocity(self._id, _three(value, "a velocity"))

    @property
    def spin(self) -> tuple:
        """Radians a second round each axis of the world."""
        return _number(self._live().velocity(self._id)[3:])

    @spin.setter
    def spin(self, value) -> None:
        self._live().set_velocity(self._id, None, _three(value, "a spin"))

    @property
    def mass(self) -> float:
        """Kilograms; infinite for what is not dynamic."""
        return float(self._live().mass(self._id))

    @property
    def sleeping(self) -> bool:
        """At rest for a while: it costs nothing until something wakes it."""
        return bool(self._live().sleeping(np.array([self._id], dtype=np.int64))[0])

    def push(self, impulse, at=None) -> None:
        """A blow of ``impulse`` newton-seconds (mass × change of speed), on
        its centre of mass or ``at`` a point of the world, which spins it."""
        self._live().push(self._id, _three(impulse, "an impulse"),
                          None if at is None else _three(at, "a point"))

    def wake(self) -> None:
        self._live().wake(self._id)

    # ---- what is seen of it ---------------------------------------------------
    def show(self, obj):
        """``obj``, from ``app.add_moving_object``, follows this body from
        now on (None: nothing does). Returns it."""
        self._live()
        if obj is not None:
            obj.place(matrix=self.matrix)
        self.obj = obj
        physics = self._physics()
        if physics is not None:
            physics._shown = None
        return obj

    def remove(self, shown: bool = False) -> None:
        """Take it out of the world, with the joints it has; with ``shown``
        what was drawn for it goes too."""
        physics = self._physics()
        if self._world is not None:
            last = self.matrix
            self._world.remove(self._id)
            self._gone(last)
            if physics is not None:
                physics._forget(self)
        if shown and self.obj is not None:
            self.obj.remove()
            self.obj = None

    def _gone(self, last) -> None:
        self._last, self._world = last, None


class Joint:
    """What ties two bodies, or one to the world: made by
    :meth:`Physics.hinge`, :meth:`Physics.ball_joint` and
    :meth:`Physics.weld`. It goes when one of its bodies does."""

    def __init__(self, physics, world, number, kind, a, b) -> None:
        self._physics = weakref.ref(physics)
        self._world = world
        self._id = number
        self.kind, self.a, self.b = kind, a, b

    @property
    def alive(self) -> bool:
        return self._world is not None

    def motor(self, speed: float, torque: float) -> None:
        """Turn a hinge at ``speed`` radians a second with ``torque``
        newton-metres at most; torque 0 lets it swing free."""
        if self._world is None:
            raise ValueError("this joint is no longer in the physics world")
        if self.kind != "hinge":
            raise ValueError("only a hinge has a motor")
        self._world.set_motor(self._id, float(speed), float(torque))

    def remove(self) -> None:
        """Let the bodies go their own ways."""
        world, self._world = self._world, None
        if world is not None:
            world.remove_joint(self._id)
            physics = self._physics()
            if physics is not None:
                physics._joints.pop(self._id, None)


class Physics:
    """A world of rigid bodies. ``app.physics_world()`` makes one with the
    visible model in it, fixed; ``triangles`` — a :class:`core.game.Shape`
    or (T, 3, 3) metres — is that. ``gravity`` pulls down, in m/s²."""

    def __init__(self, triangles=None, *, gravity: float = 9.81) -> None:
        if not available():
            raise RuntimeError(
                "rigid-body physics needs IngeTrazo's Rust engine, which is "
                "off or not in this installation (Preferences ▸ General ▸ "
                "Rust engine). Ask app.physics_available before "
                "app.physics_world().")
        self.gravity = float(gravity)
        if not math.isfinite(self.gravity):
            raise ValueError("gravity must be a finite number")
        self._start()
        #: The fixed body of the model, or None: what a contact or a ray
        #: gives when it is the model itself.
        self.model = None
        if triangles is not None:
            t = _triangles(triangles)
            if len(t):
                try:
                    self.model = self.add_static(t)
                except ValueError:
                    pass        # nothing but empty triangles: no model to hit

    def _start(self) -> None:
        # The engine's world, made when the first thing says where: it
        # reckons from there, or a georeferenced site would move in jumps.
        self._world = None
        self._origin = None
        self._bodies: dict = {}
        self._joints: dict = {}
        self._shown = None              # the moving ones drawn, or None: look
        self._ground = None             # one put before anything said where

    # ---- what is in it --------------------------------------------------------
    @property
    def bodies(self) -> list:
        """Every body in it, the fixed ones and the model too (see
        ``Rigid.kind``)."""
        return list(self._bodies.values())

    def _put(self, make, at, kind, lift=0.0, matrix=None) -> Rigid:
        """A body that ``make(world)`` adds; the first gives the origin."""
        if self._ground is not None:
            self._settle(at)
        world = self._world
        origin = self._origin
        if world is None:
            origin = _number(at)
            world = _engine()(origin, (0.0, 0.0, -self.gravity))
        number = make(world)
        self._world, self._origin = world, origin
        body = self._bodies[number] = Rigid(self, world, number, kind, lift,
                                            matrix)
        return body

    def _settle(self, at) -> None:
        """A ground given before anything said where goes under the first
        thing that does, when that is far from zero."""
        (body, z, sizes, look), self._ground = self._ground, None
        x, y = float(at[0]), float(at[1])
        if not body.alive or math.hypot(x, y) < 1000.0:
            return
        origin = (x, y, z)
        world = _engine()(origin, (0.0, 0.0, -self.gravity))
        m = np.eye(4)
        m[:3, 3] = x, y, z - GROUND_DEPTH / 2.0
        number = world.add_box(sizes, matrix=m, kind="fixed", **look)
        self._world, self._origin = world, origin
        self._bodies = {number: body}
        body._world, body._id = world, number

    def add_static(self, shape, matrix=None, friction: float = 0.6,
                   bounce: float = 0.0) -> Rigid:
        """A fixed :class:`core.game.Shape`, or (T, 3, 3) triangles, hollow
        or open as they may be, placed by ``matrix`` (which may scale)."""
        t = _triangles(shape)
        m = np.eye(4) if matrix is None else _placed(None, matrix, {})
        if matrix is not None:
            t = np.ascontiguousarray(t @ m[:3, :3].T + m[:3, 3])
        flat = t.reshape(-1, 3)
        # Where most of it is, from a sample: the middle of its box would be
        # half way to anything left at zero by a site in map coordinates.
        some = flat[::max(1, len(flat) // 100_000)]
        some = some[np.isfinite(some).all(axis=1)]
        if not len(some):
            some = flat[np.isfinite(flat).all(axis=1)]
        middle = np.median(some, axis=0) if len(some) else np.zeros(3)
        return self._put(
            lambda w: w.add_static(t, friction=float(friction),
                                   bounce=float(bounce)),
            middle, "fixed", matrix=m)

    def ground_plane(self, z: float = 0.0, half: float = 500.0, *,
                     centre=None, friction: float = 0.6,
                     bounce: float = 0.0) -> Rigid:
        """A level ground with its top at ``z``, reaching ``half`` metres
        each way from ``centre`` (x, y) — by default the middle of the model,
        or of what is added first."""
        z, half = float(z), float(half)
        first = centre is None and self._world is None
        if centre is None:
            centre = (self._origin or (0.0, 0.0))[:2]
        x, y = centre
        sizes = (2 * half, 2 * half, GROUND_DEPTH)
        body = self._solid(
            "add_box", (sizes,), (x, y, z), None, {},
            lift=-GROUND_DEPTH / 2.0, kind="fixed",
            friction=friction, bounce=bounce)
        if first:
            self._ground = (body, z, sizes, {"friction": float(friction),
                                             "bounce": float(bounce)})
        return body

    def _solid(self, name, sizes, position, matrix, turn, *, lift=0.0,
               density=1000.0, friction=0.6, bounce=0.0, kind="dynamic",
               fast=False) -> Rigid:
        if kind not in KINDS:
            raise ValueError(f"kind is one of {', '.join(KINDS)}")
        m = _placed(position, matrix, turn)
        m[:3, 3] += m[:3, 2] * lift
        return self._put(
            lambda w: getattr(w, name)(
                *sizes, matrix=m, density=float(density),
                friction=float(friction), bounce=float(bounce), kind=kind,
                ccd=bool(fast)),
            m[:3, 3], kind, lift)

    def add_box(self, size, position=(0.0, 0.0, 0.0), *,
                density: float = 1000.0, friction: float = 0.6,
                bounce: float = 0.0, kind: str = "dynamic",
                fast: bool = False, matrix=None, **turn) -> Rigid:
        """A box of sizes ``(x, y, z)`` round ``position``, as
        ``core.game.box``, turned by ``yaw``, ``pitch``, ``roll`` or
        ``axis`` and ``angle``, or placed by a 4×4 ``matrix``.

        ``density`` is kg/m³ (wood 600, water 1000, brick 1800, steel
        7850); ``friction`` 0 is ice, 1 rubber; ``bounce`` 0–1 is the speed
        given back; of two that touch, the mean friction and the higher
        bounce count. ``fast``
        is for a small quick body (a bullet) among thin things that MOVE, a
        loose pane: without it, it can pass from one side to the other
        between two steps. What is fixed, the model too, stops any body
        without it. The same in every ``add_…``."""
        return self._solid("add_box", (_three(size, "a box's size"),),
                           position, matrix, turn, density=density,
                           friction=friction, bounce=bounce, kind=kind,
                           fast=fast)

    def add_ball(self, radius: float, position=(0.0, 0.0, 0.0), *,
                 density: float = 1000.0, friction: float = 0.6,
                 bounce: float = 0.0, kind: str = "dynamic",
                 fast: bool = False, matrix=None, **turn) -> Rigid:
        """A ball round ``position``, as ``core.game.sphere``."""
        return self._solid("add_ball", (float(radius),), position, matrix,
                           turn, density=density, friction=friction,
                           bounce=bounce, kind=kind, fast=fast)

    def add_capsule(self, radius: float, height: float,
                    position=(0.0, 0.0, 0.0), *, density: float = 1000.0,
                    friction: float = 0.6, bounce: float = 0.0,
                    kind: str = "dynamic", fast: bool = False, matrix=None,
                    **turn) -> Rigid:
        """A cylinder with round ends, ``height`` in all, standing on
        ``position``, as ``core.game.capsule``."""
        return self._solid("add_capsule", (float(radius), float(height)),
                           position, matrix, turn, lift=float(height) / 2.0,
                           density=density, friction=friction, bounce=bounce,
                           kind=kind, fast=fast)

    def add_cylinder(self, radius: float, height: float,
                     position=(0.0, 0.0, 0.0), *, density: float = 1000.0,
                     friction: float = 0.6, bounce: float = 0.0,
                     kind: str = "dynamic", fast: bool = False, matrix=None,
                     **turn) -> Rigid:
        """A cylinder standing on ``position``, as ``core.game.cylinder``."""
        return self._solid("add_cylinder", (float(radius), float(height)),
                           position, matrix, turn, lift=float(height) / 2.0,
                           density=density, friction=friction, bounce=bounce,
                           kind=kind, fast=fast)

    def add_hull(self, shape, position=(0.0, 0.0, 0.0), *,
                 density: float = 1000.0, friction: float = 0.6,
                 bounce: float = 0.0, kind: str = "dynamic",
                 fast: bool = False, matrix=None, **turn) -> Rigid:
        """The skin stretched over a :class:`core.game.Shape`, or over
        (N, 3) points: its hollows are filled. ``position`` is where the
        shape's own origin goes."""
        points = np.asarray(getattr(shape, "triangles", shape),
                            dtype=np.float64).reshape(-1, 3)
        points = np.ascontiguousarray(np.unique(points, axis=0))
        return self._solid("add_hull", (points,), position, matrix, turn,
                           density=density, friction=friction, bounce=bounce,
                           kind=kind, fast=fast)

    def add_compound(self, parts, position=(0.0, 0.0, 0.0), *,
                     density: float = 1000.0, friction: float = 0.6,
                     bounce: float = 0.0, kind: str = "dynamic",
                     fast: bool = False, matrix=None, **turn) -> Rigid:
        """One body of several convex ``parts`` (1 to 256), each a
        :class:`core.game.Shape` or (N, 3) points as for :meth:`add_hull`,
        all from one origin, which goes to ``position``: a table is its top
        and its legs, with room under it. Where two parts overlap, the mass
        counts twice."""
        if hasattr(parts, "triangles"):
            raise TypeError("parts is a list of shapes or of (N, 3) points")
        clouds = [np.ascontiguousarray(np.unique(np.asarray(
            getattr(part, "triangles", part),
            dtype=np.float64).reshape(-1, 3), axis=0)) for part in parts]
        return self._solid("add_compound", (clouds,), position, matrix, turn,
                           density=density, friction=friction, bounce=bounce,
                           kind=kind, fast=fast)

    def clear(self) -> None:
        """Empty the world, the model too, to start again. What was drawn
        stays: it is the extension's to remove."""
        if self._bodies:
            bodies = self.bodies
            ids = np.array([b._id for b in bodies], dtype=np.int64)
            poses = np.array(self._world.poses(ids))
            for body, m in zip(bodies, poses):
                m[:3, 3] -= m[:3, 2] * body._lift
                body._gone(body._last if body._last is not None else m.copy())
        for joint in self._joints.values():
            joint._world = None
        self.model = None
        self._start()

    def _forget(self, body) -> None:
        self._bodies.pop(body._id, None)
        for joint in [j for j in self._joints.values()
                      if j.a is body or j.b is body]:
            joint._world = None
            del self._joints[joint._id]
        if body is self.model:
            self.model = None
        self._shown = None

    # ---- joints -----------------------------------------------------------------
    def _number_of(self, body):
        if body is None:
            return None
        if not isinstance(body, Rigid):
            raise TypeError("a joint ties bodies of this world, or None")
        if body._live() is not self._world:
            raise ValueError("that body is of another physics world")
        return body._id

    def _tie(self, kind, a, b, make) -> Joint:
        one, two = self._number_of(a), self._number_of(b)
        if one is None and two is None:
            raise ValueError("a joint needs a body")
        world = self._world
        number = make(world, one, two)
        joint = self._joints[number] = Joint(self, world, number, kind, a, b)
        return joint

    def hinge(self, a, b, point, axis, limits=None, motor=None) -> Joint:
        """``a`` turns on ``b`` (either may be None: the world) round
        ``axis`` through ``point``, both of the world: a door, a wheel.
        ``limits`` are two angles from how they are now, ``motor`` is
        ``(radians a second, newton-metres at most)``: positive is ``a``
        turning about ``axis`` by the right-hand rule, as seen from
        ``b``."""
        point, axis = _three(point, "a point"), _three(axis, "an axis")
        if limits is not None:
            limits = (float(limits[0]), float(limits[1]))
        if motor is not None:
            motor = (float(motor[0]), float(motor[1]))
        return self._tie("hinge", a, b, lambda w, i, j: w.hinge(
            i, j, point, axis, limits=limits, motor=motor))

    def ball_joint(self, a, b, point) -> Joint:
        """``a`` hangs from ``b`` (None: the world) at ``point`` and turns
        every way: a chain, a lamp."""
        point = _three(point, "a point")
        return self._tie("ball", a, b, lambda w, i, j: w.ball_joint(i, j, point))

    def weld(self, a, b) -> Joint:
        """``a`` and ``b`` (None: the world) as one piece, as they are now,
        until ``remove()``."""
        return self._tie("weld", a, b, lambda w, i, j: w.weld(i, j))

    # ---- questions and blows --------------------------------------------------------
    def blast(self, centre, radius: float, speed: float) -> int:
        """An explosion: every dynamic body within ``radius`` is thrown
        from ``centre``, at ``speed`` m/s there and less further out, down
        to nothing at ``radius``. Returns how many."""
        centre = _three(centre, "a centre")
        if self._world is None:
            return 0
        return int(self._world.blast(centre, float(radius), float(speed)))

    def ray(self, origin, direction, reach: float = 1000.0, skip=()):
        """The first thing on a line within ``reach`` metres, as a
        :class:`RayHit` ``(distance, body, normal, point)``, or None.
        ``skip``: bodies it goes through."""
        origin = _three(origin, "an origin")
        d = np.array(_three(direction, "a direction"))
        size = float(np.linalg.norm(d))
        if size < 1e-12:
            raise ValueError("a direction cannot be zero")
        if self._world is None:
            return None
        d /= size
        if isinstance(skip, Rigid):
            skip = (skip,)
        got = self._world.ray(origin, _number(d), float(reach),
                              skip=[b._id for b in skip
                                    if b._world is self._world])
        if got is None:
            return None
        far, number, normal = got
        return RayHit(float(far), self._bodies[number], _number(normal),
                      _number(np.array(origin) + d * far))

    # ---- time ------------------------------------------------------------------------
    def step(self, dt: float) -> int:
        """``dt`` seconds later (the one ``on_frame`` gets): everything has
        moved, and what is shown with it. It goes in one to four equal
        parts of 1/48 s at most; time beyond that is dropped — a slow frame
        slows the world instead of blowing it up — and less than 1/240 s
        waits for the next call. Returns how many parts it took."""
        dt = float(dt)
        if not math.isfinite(dt):
            raise ValueError("a step takes a finite number of seconds")
        world = self._world
        if world is None:
            return 0
        taken = int(world.step(dt))
        if taken:
            if len(world) != len(self._bodies):
                self._bury()
            self._follow()
        return taken

    def contacts(self) -> list:
        """``[(one, other, impulse)]``: the bodies that began to touch
        during the last :meth:`step`, with how hard (newton-seconds): a
        sound to play, a pane to break."""
        if self._world is None:
            return []
        pairs, blows = self._world.contacts()
        get = self._bodies.get
        out = []
        for (i, j), blow in zip(np.asarray(pairs).tolist(),
                                np.asarray(blows).tolist()):
            a, b = get(i), get(j)
            if a is not None and b is not None:       # not removed since
                out.append((a, b, blow))
        return out

    def _bury(self) -> None:
        """Forget the bodies the engine took out in a step, their numbers
        no longer finite."""
        for body in self.bodies:
            try:
                self._world.mass(body._id)
            except ValueError:
                body._gone(body.matrix)
                self._forget(body)

    def _look_at(self, body) -> None:
        """``body`` was moved by hand: place its drawing after the next
        step even if it sleeps."""
        if self._shown is not None and body._slot >= 0:
            self._shown.moving[body._slot] = True

    def _follow(self) -> None:
        """Put what is drawn where its body is: one question to the engine,
        and only for what moves or has just stopped."""
        shown = self._shown
        if shown is None:
            shown = self._shown = _Shown(self._bodies.values())
        if not len(shown.ids):
            return
        awake = ~np.asarray(self._world.sleeping(shown.ids), dtype=bool)
        rows = np.flatnonzero(awake | shown.moving)
        shown.moving = awake
        if not len(rows):
            return
        poses = np.array(self._world.poses(shown.ids[rows]))
        poses[:, :3, 3] -= poses[:, :3, 2] * shown.lifts[rows, None]
        bodies = shown.bodies
        objects = [bodies[i].obj for i in rows.tolist()]
        # Moving objects of the view take them all at once.
        many = getattr(objects[0], "place_many", None)
        if many is not None and all(
                getattr(o, "place_many", None) is many for o in objects):
            lost = many(objects, poses)
        else:
            lost = False
            for obj, m in zip(objects, poses):
                obj.place(matrix=m)
                lost = lost or getattr(obj, "removed", False)
        if lost:
            # The extension took the drawing away itself: the body goes on.
            for body in bodies:
                if getattr(body.obj, "removed", False):
                    body.obj = None
            self._shown = None


class _Shown:
    """The bodies that move and are drawn, as rows for the engine."""

    def __init__(self, bodies) -> None:
        self.bodies = [b for b in bodies
                       if b.obj is not None and b.kind != "fixed"]
        for i, b in enumerate(self.bodies):
            b._slot = i
        self.ids = np.array([b._id for b in self.bodies], dtype=np.int64)
        self.lifts = np.array([b._lift for b in self.bodies], dtype=np.float64)
        self.moving = np.ones(len(self.bodies), dtype=bool)
