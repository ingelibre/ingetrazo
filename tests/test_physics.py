# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``core.physics``: things with weight fall, rest, pile up, swing and fly as
they should. What is checked is where they end, with room for the rounding
of other processors."""
import gc
import math
import os
import subprocess
import sys
import weakref
from pathlib import Path

import numpy as np
import pytest

from core import _native, physics
from core.game import box, capsule, cylinder, placement, sphere
from core.physics import Physics

ROOT = Path(__file__).parents[1]
DT = 1 / 60
FAR = (500_000.0, 8_000_000.0, 3_800.0)

engine = pytest.mark.skipif(not physics.available(),
                            reason="the Rust engine is off or has no physics")


def run(p, seconds):
    for _ in range(round(seconds * 60)):
        p.step(DT)


def grounded(**kw):
    p = Physics(**kw)
    p.ground_plane()
    return p


def up(body):
    return body.matrix[:3, 2]


class Drawn:
    """What a moving object is to the physics, and how often it is placed."""

    def __init__(self):
        self.matrix, self.times, self.gone = None, 0, False

    def place(self, position=None, *, matrix=None):
        self.matrix, self.times = np.array(matrix), self.times + 1

    def remove(self):
        self.gone = True


# ---- without the engine -----------------------------------------------------------
def test_without_the_engine_it_says_so(monkeypatch):
    monkeypatch.setattr(_native, "native", None)
    assert physics.available() is False
    with pytest.raises(RuntimeError, match="physics_available"):
        Physics()


def test_an_engine_without_physics_is_none(monkeypatch):
    class Old:
        pass
    monkeypatch.setattr(_native, "native", Old)
    assert physics.available() is False
    with pytest.raises(RuntimeError, match="Rust engine"):
        Physics()


def test_it_needs_neither_qt_nor_opengl():
    code = ("import sys, core.physics as p; p.available(); "
            "assert not [m for m in sys.modules if m.startswith('PySide6')]")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(ROOT), *[q for q in sys.path if q]]))
    env.setdefault("INGETRAZO_RUST", "1")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)


# ---- falling and resting ------------------------------------------------------------
@engine
def test_free_fall():
    p = Physics()
    b = p.add_ball(0.1, (0, 0, 100))
    run(p, 2)
    assert b.position[2] == pytest.approx(100 - 9.81 * 2, abs=0.4)
    assert b.velocity[2] == pytest.approx(-9.81 * 2, rel=0.01)
    q = Physics(gravity=1.62)                       # on the moon
    c = q.add_ball(0.1, (0, 0, 100))
    run(q, 2)
    assert c.position[2] == pytest.approx(100 - 1.62 * 2, abs=0.1)


@engine
@pytest.mark.parametrize("add, rest", [
    (lambda p: p.add_box((1, 1, 0.5), (0, 0, 2)), 0.25),
    (lambda p: p.add_ball(0.3, (0, 0, 2)), 0.3),
    (lambda p: p.add_capsule(0.3, 1.7, (0, 0, 2)), 0.0),
    (lambda p: p.add_cylinder(0.5, 0.8, (0, 0, 2)), 0.0),
    (lambda p: p.add_hull(box(1, 1, 1, base=True), (0, 0, 2)), 0.0)])
def test_each_rests_as_its_shape_stands(add, rest):
    p = grounded()
    b = add(p)
    run(p, 1.5)
    x, y, z = b.position
    assert z == pytest.approx(rest, abs=0.01)
    # (Landing dead flat, a cylinder goes a few centimetres to one side.)
    assert math.hypot(x, y) < 0.15
    assert up(b)[2] > 0.99


@engine
@pytest.mark.parametrize("name, sizes, shape", [
    ("add_box", ((0.4, 0.6, 1.0),), box(0.4, 0.6, 1.0)),
    ("add_ball", (0.5,), sphere(0.5, 24)),
    ("add_capsule", (0.3, 1.7), capsule(0.3, 1.7, 24)),
    ("add_cylinder", (0.3, 1.7), cylinder(0.3, 1.7, 48)),
    ("add_hull", (box(1, 2, 0.5, base=True),), box(1, 2, 0.5, base=True))])
def test_body_and_shape_coincide_however_turned(name, sizes, shape):
    turn = {"yaw": 0.4, "pitch": 0.9, "roll": -0.3}
    p = Physics()
    b = getattr(p, name)(*sizes, (1, 2, 3), kind="fixed", **turn)
    m = placement((1, 2, 3), **turn)
    assert b.matrix == pytest.approx(m, abs=1e-5)
    assert b.position == pytest.approx((1, 2, 3), abs=1e-5)
    t = shape.moved(m).triangles.astype(float).reshape(-1, 3)
    for axis in np.eye(3):
        low, high = (t @ axis).min(), (t @ axis).max()
        # Lines along the axis from outside, at a corner reached: it meets
        # the body no sooner than the drawing's edge, and by little.
        corner = t[(t @ axis).argmax()]
        inside = t.mean(axis=0)
        aim = corner + (inside - corner) * 0.02
        hit = p.ray(aim + axis * 10, -axis)
        assert hit is not None and hit.body is b
        assert hit.point @ axis <= high + 1e-3
        assert hit.point @ axis >= high - 0.15 * (high - low)
    back = b.matrix
    b.place(matrix=back)
    assert b.matrix == pytest.approx(back, abs=1e-5)


@engine
def test_a_lying_capsule_rests_on_its_side():
    p = grounded()
    b = p.add_capsule(0.25, 1.5, (0, 0, 0.6), roll=math.pi / 2)
    run(p, 3)
    assert b.position[2] == pytest.approx(0.25, abs=0.02)
    assert abs(up(b)[2]) < 0.05


@engine
def test_how_far_a_throw_goes():
    p = Physics()
    b = p.add_ball(0.05, (0, 0, 0))
    b.velocity = (10, 0, 10)
    assert b.velocity == pytest.approx((10, 0, 10))
    seconds = 2 * 10 / 9.81
    run(p, seconds)
    x, y, z = b.position
    assert x == pytest.approx(10 * seconds, abs=0.5)
    assert abs(z) < 0.5 and abs(y) < 1e-3


@engine
def test_mass_and_push():
    p = Physics(gravity=0)
    b = p.add_box((1, 2, 0.5), density=600)
    assert b.mass == pytest.approx(600, rel=1e-3)
    b.push((600, 0, 0))
    run(p, 1)
    assert b.velocity == pytest.approx((1, 0, 0), abs=0.01)
    assert b.position[0] == pytest.approx(1, abs=0.03)
    assert b.spin == pytest.approx((0, 0, 0), abs=1e-3)
    b.push((0, 300, 0), at=(b.position[0] + 0.5, 0, 0))
    assert b.spin[2] > 0.1
    b.spin = (0, 0, 2)
    assert b.spin == pytest.approx((0, 0, 2), abs=1e-3)
    assert b.velocity[0] == pytest.approx(1, abs=0.01)         # kept


@engine
def test_bounce_and_friction():
    p = Physics()
    p.ground_plane(bounce=0.8, friction=0.0)
    ball = p.add_ball(0.2, (0, 0, 2), bounce=0.8)
    dead = p.add_ball(0.2, (5, 0, 2))
    top, seen = 0.0, False
    for _ in range(120):
        p.step(DT)
        seen = seen or ball.velocity[2] > 1
        if seen:
            top = max(top, ball.position[2])
    assert 0.9 < top < 1.8
    assert dead.position[2] < top
    q = grounded()
    ice = q.add_box((0.5, 0.5, 0.2), (0, 0, 0.1), friction=0.0)
    wood = q.add_box((0.5, 0.5, 0.2), (0, 3, 0.1), friction=0.6)
    ice.velocity = wood.velocity = (3, 0, 0)
    run(q, 2)
    assert ice.position[0] > wood.position[0] * 1.5          # half as rough
    assert wood.velocity[0] == pytest.approx(0, abs=0.05)


@engine
def test_a_stack_stands_and_sleeps_until_hit():
    p = grounded()
    pile = [p.add_box((0.4, 0.2, 0.2), (0, 0, 0.1 + 0.2 * i), density=1800)
            for i in range(8)]
    run(p, 6)
    for i, b in enumerate(pile):
        assert b.position == pytest.approx((0, 0, 0.1 + 0.2 * i), abs=0.03)
    assert all(b.sleeping for b in pile)
    shot = p.add_ball(0.15, (0, -3, 1.2), density=7850, fast=True)
    shot.velocity = (0, 20, 0)
    run(p, 2)
    assert pile[-1].position[2] < 1.0               # no longer standing


# ---- the model ---------------------------------------------------------------------
@engine
def test_the_model_is_solid_and_tells_itself():
    ramp = box(4, 4, 0.2).moved(placement((0, 0, 1), pitch=math.radians(30)))
    p = Physics(ramp.triangles)
    assert p.model in p.bodies and p.model.kind == "fixed"
    ball = p.add_ball(0.2, (-1, 0, 3))
    met = []
    for _ in range(60):
        p.step(DT)
        met += p.contacts()
    assert {met[0][0], met[0][1]} == {p.model, ball}
    assert ball.position[0] > 0                      # rolled down
    hit = p.ray((0, 0, 10), (0, 0, -3), skip=[ball])
    assert hit.body is p.model
    assert hit.distance == pytest.approx(9 - 0.1 / math.cos(math.radians(30)),
                                         abs=1e-3)
    assert hit.normal == pytest.approx((0.5, 0, math.cos(math.radians(30))),
                                       abs=1e-3)


@engine
def test_static_shapes_with_their_matrix():
    p = Physics()
    table = p.add_static(box(1, 1, 1), placement((5, 0, 1), scale=(2, 2, 2)))
    assert table.position == (5, 0, 1)
    b = p.add_box((0.2, 0.2, 0.2), (5, 0, 4))
    run(p, 2)
    assert b.position[2] == pytest.approx(2.1, abs=0.02)
    with pytest.raises(ValueError):
        table.place((0, 0, 0))                        # it was twice as big
    assert table.position == (5, 0, 1)
    moved = placement((5, 0, 0), yaw=0.5, scale=2)
    table.place(matrix=moved)
    assert (table.matrix == moved).all()
    assert p.ray((5, 0, 9), (0, 0, -1), skip=[b]).distance == pytest.approx(8)
    b.wake()
    run(p, 1)
    assert b.position[2] == pytest.approx(1.1, abs=0.02)
    table.remove()
    run(p, 1)
    assert b.position[2] < 0.5                        # it was holding it up


@engine
def test_a_thin_wall_is_not_crossed():
    wall = [[(0, -5, -5), (0, 5, -5), (0, 5, 5)],
            [(0, -5, -5), (0, 5, 5), (0, -5, 5)]]
    p = Physics(wall, gravity=0)
    shots = [p.add_ball(0.05, (-3 - 0.37 * i, i - 3, 0.1), fast=True)
             for i in range(6)]
    for b in shots:
        b.velocity = (150, 0, 0)
    run(p, 0.5)
    assert all(b.position[0] < 0.0 for b in shots)
    # Nor without ``fast``: the wall does not move.
    slow = p.add_ball(0.05, (-3, 0, 0.1))
    slow.velocity = (150, 0, 0)
    run(p, 0.5)
    assert slow.position[0] < 0.0


@engine
def test_a_fast_one_hits_a_loose_pane():
    """Thin and moving: what ``fast`` is for."""
    for k in range(8):
        p = Physics(gravity=0)
        pane = p.add_box((0.005, 4, 4), density=2500)
        shot = p.add_ball(0.02, (-1 - 0.137 * k, 0.1, 0.1), density=7850,
                          fast=True)
        shot.velocity = (150, 0, 0)
        met = []
        for _ in range(20):
            p.step(DT)
            met += p.contacts()
        assert met and {met[0][0], met[0][1]} == {pane, shot}


@engine
def test_an_empty_or_useless_model_is_nothing():
    for triangles in (None, np.zeros((0, 3, 3)), np.zeros((4, 3, 3))):
        p = Physics(triangles)
        assert p.model is None and p.bodies == []
        assert p.step(DT) == 0 and p.contacts() == []
        assert p.ray((0, 0, 1), (0, 0, -1)) is None and p.blast((0, 0, 0), 5, 5) == 0
        p.clear()


@engine
def test_far_from_the_origin_it_is_as_near_it():
    """A georeferenced site: 8 000 km away nothing shakes nor sinks."""
    def drop(at):
        x, y, z = at
        p = Physics(box(20, 20, 1).triangles.astype(float)
                    + (x, y, z - 0.5))
        b = [p.add_box((0.3, 0.3, 0.3), (x + 0.01 * i, y, z + 0.5 + 0.4 * i),
                       yaw=0.2) for i in range(4)]
        c = p.add_capsule(0.2, 1.0, (x + 3, y, z + 0.5))
        run(p, 4)
        return np.array([np.subtract(q.position, at) for q in (*b, c)])
    near, away = drop((0, 0, 0)), drop(FAR)
    assert near[:4, 2] == pytest.approx(0.15 + 0.3 * np.arange(4), abs=0.02)
    assert away == pytest.approx(near, abs=0.02)
    assert away[4] == pytest.approx((3, 0, 0), abs=0.02)


@engine
def test_the_ground_goes_where_things_are():
    p = Physics()
    b = p.add_ball(0.5, FAR)
    g = p.ground_plane(FAR[2] - 2)
    assert g.position == pytest.approx((FAR[0], FAR[1], FAR[2] - 2), abs=1e-3)
    run(p, 2)
    assert b.position[2] == pytest.approx(FAR[2] - 1.5, abs=0.02)
    q = Physics()
    assert q.ground_plane(1, 10, centre=(100, 50)).position == pytest.approx(
        (100, 50, 1), abs=1e-4)


# ---- moved by hand --------------------------------------------------------------------
@engine
def test_a_lift_carries_and_a_door_pushes():
    p = grounded()
    lift = p.add_box((2, 2, 0.2), (0, 0, 0.1), kind="kinematic")
    crate = p.add_box((0.5, 0.5, 0.5), (0, 0, 0.45))
    run(p, 0.5)
    for i in range(120):
        lift.place((0, 0, 0.1 + i / 60))
        p.step(DT)
    p.step(DT)
    assert lift.position[2] == pytest.approx(0.1 + 119 / 60, abs=0.02)
    assert crate.position[2] == pytest.approx(lift.position[2] + 0.35, abs=0.06)
    # Teleported, a dynamic one simply is there, and falls.
    crate.place((8, 0, 3), yaw=1.0)
    assert crate.position == pytest.approx((8, 0, 3), abs=1e-4)
    assert crate.matrix == pytest.approx(placement((8, 0, 3), yaw=1.0), abs=1e-5)
    run(p, 3)
    assert crate.position[2] == pytest.approx(0.25, abs=0.02)


# ---- joints -----------------------------------------------------------------------------
@engine
def test_a_door_turns_on_its_hinge_within_its_limits():
    p = Physics(gravity=0)
    door = p.add_box((1, 0.05, 2), (0.5, 0, 1), density=600)
    hinge = p.hinge(door, None, (0, 0, 1), (0, 0, 1),
                    limits=(-math.pi / 2, math.pi / 2))
    angle = []
    door.push((0, 200, 0), at=(1, 0, 1))
    for _ in range(240):
        p.step(DT)
        m = door.matrix
        angle.append(math.atan2(m[1, 0], m[0, 0]))
        edge = m[:3, 3] - m[:3, 0] * 0.5
        assert np.hypot(*edge[:2]) < 0.03            # it stays on its hinge
    assert max(angle) == pytest.approx(math.pi / 2, abs=0.12)
    assert min(angle) > -math.pi / 2 - 0.12
    assert hinge.alive
    hinge.remove()
    hinge.remove()
    assert not hinge.alive
    door.velocity = (0, 0, 3)
    run(p, 1)
    assert door.position[2] > 3


@engine
@pytest.mark.parametrize("door_first, sign", [(True, 1), (False, -1)])
def test_which_way_a_hinge_turns(door_first, sign):
    """Positive is the first one turning about the axis by the right-hand
    rule, as seen from the second: with the world first, the door turns the
    other way."""
    def hung(**kw):
        p = Physics(gravity=0)
        door = p.add_box((1, 0.05, 2), (0.5, 0, 1), density=600)
        pair = (door, None) if door_first else (None, door)
        return p, door, p.hinge(*pair, (0, 0, 1), (0, 0, 1), **kw)

    def angle(door):
        return math.atan2(door.matrix[1, 0], door.matrix[0, 0])
    p, door, hinge = hung(motor=(0.5, 1e5))
    run(p, 1)
    assert angle(door) == pytest.approx(0.5 * sign, abs=0.06)
    assert door.spin[2] == pytest.approx(0.5 * sign, abs=0.05)
    hinge.motor(-0.5, 1e5)
    run(p, 1)
    assert angle(door) == pytest.approx(0, abs=0.08)
    # From 0.3 back to 1.2 on: pushed one way and the other, it stops there.
    for way, stop in ((1, 1.2), (-1, -0.3)):
        p, door, _hinge = hung(limits=(-0.3, 1.2))
        door.spin = (0, 0, 2 * way * sign)
        seen = []                # held at its edge, it keeps a quarter of it
        for _ in range(240):
            p.step(DT)
            seen.append(angle(door) * sign)
        assert max(seen, key=lambda v: v * way) == pytest.approx(stop, abs=0.06)


@engine
def test_a_motor_turns_a_wheel():
    p = Physics(gravity=0)
    post = p.add_box((0.1, 0.1, 0.1), kind="fixed")
    wheel = p.add_cylinder(0.5, 0.1, (0, 0, 0.2))
    hinge = p.hinge(wheel, post, (0, 0, 0.2), (0, 0, 1), motor=(3.0, 1e4))
    run(p, 2)
    assert wheel.spin == pytest.approx((0, 0, 3), abs=0.2)
    hinge.motor(-1.0, 1e4)
    run(p, 2)
    assert wheel.spin == pytest.approx((0, 0, -1), abs=0.2)
    with pytest.raises(ValueError, match="motor"):
        p.ball_joint(wheel, None, (0, 0, 0.2)).motor(1, 1)


@engine
def test_a_pendulum_hangs_from_its_joint():
    p = Physics()
    bob = p.add_ball(0.1, (1, 0, 5))
    p.ball_joint(bob, None, (0, 0, 5))
    low = 9.0
    for _ in range(180):
        p.step(DT)
        assert math.dist(bob.position, (0, 0, 5)) == pytest.approx(1, abs=0.05)
        low = min(low, bob.position[2])
    assert low == pytest.approx(4, abs=0.05)


@engine
def test_welded_they_fall_as_one_and_apart_when_let_go():
    p = grounded()
    a = p.add_box((0.5, 0.5, 0.5), (0, 0, 2.25))
    b = p.add_box((1.5, 0.2, 0.2), (1.0, 0, 2.25))
    weld = p.weld(a, b)
    run(p, 0.5)
    between = np.linalg.inv(a.matrix) @ b.matrix
    assert between[:3, 3] == pytest.approx((1, 0, 0), abs=0.03)
    assert between[:3, :3] == pytest.approx(np.eye(3), abs=0.05)
    weld.remove()
    a.velocity, b.velocity = (-2, 0, 2), (2, 0, 2)
    run(p, 1)
    assert math.dist(a.position, b.position) > 2
    with pytest.raises(ValueError, match="needs a body"):
        p.weld(None, None)
    with pytest.raises(ValueError, match="another"):
        p.weld(a, Physics().add_ball(1))


# ---- blows, rays and contacts ------------------------------------------------------------
@engine
def test_a_blast_throws_more_what_is_nearer():
    p = Physics(gravity=0)
    near, far, out = (p.add_ball(0.1, (x, 0, 0)) for x in (1, 3, 6))
    p.add_box((1, 1, 1), (0, 1, 0), kind="fixed")
    assert p.blast((0, 0, 0), 4, 20) == 2
    assert near.velocity == pytest.approx((15, 0, 0), abs=0.5)
    assert far.velocity == pytest.approx((5, 0, 0), abs=0.5)
    assert out.velocity == (0, 0, 0)


@engine
def test_rays():
    p = Physics()
    a = p.add_box((1, 1, 1), (5, 0, 0))
    b = p.add_ball(0.5, (8, 0, 0))
    hit = p.ray((0, 0, 0), (7, 0, 0))               # any length of direction
    assert hit.body is a and hit.distance == pytest.approx(4.5, abs=1e-4)
    assert hit.point == pytest.approx((4.5, 0, 0), abs=1e-4)
    assert hit.normal == pytest.approx((-1, 0, 0), abs=1e-4)
    assert p.ray((0, 0, 0), (1, 0, 0), skip=[a]).body is b
    assert p.ray((0, 0, 0), (1, 0, 0), skip=(a, b)) is None
    assert p.ray((0, 0, 0), (1, 0, 0), reach=4) is None
    a.place((5, 5, 0))                              # seen where it is now
    assert p.ray((0, 0, 0), (1, 0, 0)).body is b
    b.remove()
    assert p.ray((0, 0, 0), (1, 0, 0), skip=[b]) is None
    with pytest.raises(ValueError):
        p.ray((0, 0, 0), (0, 0, 0))


@engine
def test_contacts_begin_once_and_say_how_hard():
    p = grounded()
    ground = p.bodies[0]
    light = p.add_box((0.5, 0.5, 0.5), (0, 0, 1.25), density=100)
    heavy = p.add_box((0.5, 0.5, 0.5), (3, 0, 1.25), density=1000)
    hard: dict = {}
    for _ in range(90):
        p.step(DT)
        for a, b, blow in p.contacts():
            assert ground in (a, b)
            hard.setdefault(b if a is ground else a, []).append(blow)
    speed = math.sqrt(2 * 9.81 * 1.0)
    for body in (light, heavy):
        assert len(hard[body]) <= 3                   # not at every frame
        assert 0.3 * body.mass * speed < max(hard[body]) < 2 * body.mass * speed
    p.step(DT)
    assert p.contacts() == []
    # One removed before its contact is asked for is not in the answer.
    c = p.add_ball(0.2, (8, 0, 0.19))
    p.step(DT)
    c.remove()
    assert p.contacts() == []


# ---- what is drawn ---------------------------------------------------------------------------
@engine
def test_what_is_shown_follows_and_rests_in_its_last_place():
    p = grounded()
    a, b = p.add_cylinder(0.2, 0.6, (0, 0, 1), roll=0.3), p.add_ball(0.2, (4, 0, 5))
    drawn = a.show(Drawn())
    assert a.obj is drawn and drawn.matrix == pytest.approx(a.matrix)
    run(p, 0.2)
    assert drawn.matrix == pytest.approx(a.matrix, abs=1e-9)
    b.show(Drawn())                                    # one more on the way
    run(p, 10)
    assert a.sleeping
    assert drawn.matrix == pytest.approx(a.matrix, abs=1e-9)
    times = drawn.times
    run(p, 1)
    assert drawn.times == times                        # at rest it costs nothing
    a.push((0, 0, a.mass * 3))
    run(p, 0.2)
    assert drawn.times > times and drawn.matrix[2, 3] > 0.3
    a.place((1, 1, 2))
    assert drawn.matrix[:3, 3] == pytest.approx((1, 1, 2), abs=1e-5)
    a.show(None)
    times = drawn.times
    run(p, 0.2)
    assert drawn.times == times and not drawn.gone


@engine
def test_a_kinematic_one_is_drawn_where_it_went():
    p = Physics()
    lift = p.add_box((1, 1, 0.1), kind="kinematic")
    drawn = lift.show(Drawn())
    run(p, 3)
    lift.place((0, 0, 1))
    assert p.step(0) == 0
    p.step(DT)
    p.step(DT)
    assert lift.position == pytest.approx((0, 0, 1), abs=1e-5)
    assert drawn.matrix == pytest.approx(lift.matrix, abs=1e-9)


# ---- life --------------------------------------------------------------------------------------
@engine
def test_removed_with_its_joints():
    p = Physics()
    a, b, c = (p.add_ball(0.2, (x, 0, 0)) for x in range(3))
    ab, bc = p.ball_joint(a, b, (0.5, 0, 0)), p.ball_joint(b, c, (1.5, 0, 0))
    drawn = b.show(Drawn())
    b.data = "mine"
    run(p, 0.1)
    at = b.position
    b.remove()
    assert not b.alive and not ab.alive and not bc.alive and a.alive
    assert p.bodies == [a, c]
    ab.remove()
    b.remove()
    assert b.position == at and b.data == "mine" and not drawn.gone
    for act in (lambda: b.push((1, 0, 0)), lambda: b.place((0, 0, 0)),
                lambda: b.velocity, b.wake, lambda: ab.motor(1, 1),
                lambda: b.show(Drawn()), lambda: p.weld(a, b)):
        with pytest.raises(ValueError, match="no longer"):
            act()
    run(p, 0.1)
    b.remove(shown=True)
    assert drawn.gone and b.obj is None
    a.show(other := Drawn())
    a.remove(shown=True)
    assert other.gone
    run(p, 0.1)


@engine
def test_clear_and_start_again_elsewhere():
    p = Physics(box(4, 4, 1))
    a = p.add_ball(0.2, (0, 0, 2))
    joint = p.ball_joint(a, None, (0, 0, 3))
    drawn = a.show(Drawn())
    run(p, 0.1)
    at = a.position
    p.clear()
    assert p.bodies == [] and p.model is None and not a.alive and not joint.alive
    assert a.position == pytest.approx(at, abs=1e-6) and not drawn.gone
    assert p.step(DT) == 0 and p.contacts() == []
    b = p.add_ball(0.2, FAR)
    p.ground_plane(FAR[2] - 1)
    run(p, 2)
    assert b.position[2] == pytest.approx(FAR[2] - 0.8, abs=0.02)
    joint.remove()
    a.remove()                                        # of before: touches nothing
    assert len(p.bodies) == 2


@engine
def test_nothing_is_kept_alive_by_a_circle():
    gc.collect()
    gc.disable()
    try:
        p = Physics(box(4, 4, 1))
        b = p.add_ball(0.2, (0, 0, 2))
        p.hinge(b, None, (0, 0, 2), (0, 0, 1))
        b.show(Drawn())
        run(p, 0.1)
        gone = weakref.ref(p), weakref.ref(b), weakref.ref(b.obj)
        del p, b
        assert [g() for g in gone] == [None, None, None]
    finally:
        gc.enable()


@engine
def test_a_body_outlives_the_name_of_its_world():
    b = Physics().add_ball(0.2, (1, 2, 3))
    assert b.position == pytest.approx((1, 2, 3))
    b.remove()
    assert not b.alive


@engine
def test_one_whose_numbers_go_wild_is_let_go():
    p = Physics(gravity=0)
    good = p.add_ball(0.2, (5, 0, 0))
    mad = p.add_ball(0.2)
    mad.show(Drawn())
    p.ball_joint(mad, None, (0, 0, 0)).remove()
    mad.velocity = (3e38, 3e38, 3e38)
    for _ in range(20):
        p.step(DT)
    good.velocity = (1, 0, 0)
    run(p, 1)
    assert good.alive and good.position[0] == pytest.approx(6, abs=0.1)
    assert np.isfinite(mad.matrix).all()
    if not mad.alive:
        assert p.bodies == [good]


# ---- what is refused -----------------------------------------------------------------------------
@engine
@pytest.mark.parametrize("call", [
    lambda p: p.add_box((1, 0, 1)), lambda p: p.add_box((1, 1)),
    lambda p: p.add_box((1, 1, float("nan"))), lambda p: p.add_ball(-1),
    lambda p: p.add_ball(1, (0, 0, float("inf"))),
    lambda p: p.add_ball(1, matrix=np.diag([2.0, 1, 1, 1])),
    lambda p: p.add_ball(1, matrix=np.eye(3)),
    lambda p: p.add_ball(1, kind="solid"),
    lambda p: p.add_cylinder(0.5, 0), lambda p: p.add_hull(np.zeros((0, 3))),
    lambda p: p.add_compound([]), lambda p: p.add_compound([np.zeros((3, 3))]),
    lambda p: p.add_static(np.zeros((1, 3, 3))), lambda p: p.step(float("nan")),
    lambda p: p.blast((0, 0), 1, 1)])
def test_nonsense_is_refused_and_leaves_nothing(call):
    p = Physics()
    with pytest.raises(ValueError):
        call(p)
    assert p.bodies == []
    b = p.add_ball(0.5, FAR)                  # and did not take the origin
    assert b.position == pytest.approx(FAR, abs=1e-6)


@engine
def test_a_scale_or_two_placements_are_refused():
    p = Physics()
    with pytest.raises(TypeError, match="size"):
        p.add_ball(1, scale=2)
    with pytest.raises(TypeError, match="not both"):
        p.add_ball(1, matrix=np.eye(4), yaw=1)


@engine
def test_a_body_takes_the_matrix_of_another():
    p = Physics()
    a = p.add_box((1, 1, 1), FAR, yaw=0.3, pitch=0.7, roll=-1.1)
    a.spin = (3, 2, 1)
    for _ in range(50):
        p.step(DT)
        b = p.add_capsule(0.2, 1, matrix=a.matrix)
        assert b.matrix == pytest.approx(a.matrix, abs=1e-5)
        b.remove()


@engine
def test_a_site_in_map_coordinates_with_something_left_at_zero():
    """The world reckons from where most of the model is: half way to a
    stray piece at zero the floor was too fine to be told apart."""
    site = np.array((500000.0, 8000000.0, 3800.0))
    cells = [(i * 0.5, j * 0.5) for i in range(-8, 8) for j in range(-8, 8)]
    floor = np.array([t for x, y in cells for t in (
        [(x, y, 0), (x + .5, y, 0), (x + .5, y + .5, 0)],
        [(x, y, 0), (x + .5, y + .5, 0), (x, y + .5, 0)])]) + site
    stray = np.array([[(0, 0, 0), (1, 0, 0), (1, 1, 0)]], dtype=float)
    p = Physics(np.concatenate([stray, floor]))
    b = p.add_box((0.4, 0.4, 0.4), tuple(site + (1.3, 1.7, 1.0)))
    run(p, 2)
    at = np.array(b.position) - site
    assert at[:2] == pytest.approx((1.3, 1.7), abs=0.05)
    assert at[2] == pytest.approx(0.2, abs=0.005)


@engine
def test_a_ground_put_first_goes_where_the_first_thing_is():
    p = Physics()
    ground = p.ground_plane(3800)
    b = p.add_box((0.4, 0.4, 0.4), (500001.3, 8000001.7, 3801))
    run(p, 2)
    assert b.position == pytest.approx((500001.3, 8000001.7, 3800.2), abs=0.05)
    assert p.bodies == [ground, b] and ground.alive
    assert ground.position[2] == pytest.approx(3800)
    ground.remove()
    run(p, 1)
    assert b.position[2] < 3799


@engine
def test_turning_what_is_placed_does_not_move_it():
    p = Physics()
    k = p.add_box((1, 1, 1), (0, 0, 0), kind="kinematic")
    k.place((1, 0, 0))
    k.spin = (0, 0, 1)
    run(p, 1)
    assert k.position == pytest.approx((1, 0, 0), abs=1e-3)
    assert math.atan2(k.matrix[1, 0], k.matrix[0, 0]) == pytest.approx(1, abs=.05)
    k.place((1.05, 0, 0))
    p.step(DT)
    k.spin = (0, 0, 1)                   # what took it there is spent
    run(p, 1)
    assert k.position == pytest.approx((1.05, 0, 0), abs=1e-3)
    k.velocity = (1, 0, 0)
    k.spin = (0, 0, 0)                   # and a speed given is kept
    run(p, 1)
    assert k.position[0] == pytest.approx(2.05, abs=0.05)


@engine
def test_what_is_left_of_a_motor_sleeps():
    p = grounded()
    a = p.add_box((1, 1, 1), (0, 0, 0.5))
    b = p.add_box((1, 1, 1), (1.1, 0, 0.5))
    p.hinge(a, b, (0.55, 0, 0.5), (0, 0, 1), motor=(0.1, 1))
    run(p, 0.5)
    a.remove()
    run(p, 4)
    assert b.sleeping


@engine
def test_without_gravity_what_is_slow_goes_on():
    p = Physics(gravity=0)
    b = p.add_ball(0.2, (0, 0, 0))
    b.velocity = (0.05, 0, 0)
    run(p, 10)
    assert b.position[0] == pytest.approx(0.5, abs=0.02)


@engine
def test_several_parts_are_one_body_with_room_between():
    top = box(1.6, 0.9, 0.05).moved(placement((0, 0, 0.725)))
    legs = [box(0.06, 0.06, 0.7).moved(placement((x, y, 0.35)))
            for x in (-0.7, 0.7) for y in (-0.4, 0.4)]
    p = grounded()
    stool = p.add_box((0.4, 0.4, 0.4), (0, 0, 0.2))
    table = p.add_compound([top, *legs], (0, 0, 0.2), density=600)
    assert table.mass == pytest.approx(
        600 * (1.6 * 0.9 * 0.05 + 4 * 0.06 * 0.06 * 0.7), rel=1e-3)
    run(p, 2)
    assert table.position[2] == pytest.approx(0, abs=0.005)
    assert stool.position == pytest.approx((0, 0, 0.2), abs=0.005)
    with pytest.raises(TypeError):
        p.add_compound(top)
