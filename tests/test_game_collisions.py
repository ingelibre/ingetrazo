# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``core.game``: whole bodies against walls, floors, stairs, slopes and
moving things (the rays of 0.6.5 only said what a line meets)."""
import math

import numpy as np
import pytest

from core.game import (Body, Shape, World, box, capsule, cylinder, placement,
                       sphere)


def room():
    w = World()
    w.ground_plane()
    w.add(box(10, 0.2, 3, base=True), placement((0, 3, 0)))     # its face: 2.9
    return w


def go(body, seconds, vx=0.0, vy=0.0):
    for _ in range(int(seconds * 60)):
        body.walk(vx, vy)
        body.update(1 / 60)


def person(world, at):
    return Body(world, at, radius=0.3, height=1.7, step=0.35)


@pytest.mark.parametrize("shape, volume", [
    (box(1, 2, 3), 6.0), (sphere(1, 48), 4 / 3 * math.pi),
    (cylinder(1, 2, 96), 2 * math.pi),
    (capsule(0.5, 2, 48), math.pi * 0.25 + 4 / 3 * math.pi * 0.125)])
def test_shapes_are_closed_and_face_out(shape, volume):
    t = shape.triangles.astype(float)
    got = np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6
    assert got == pytest.approx(volume, rel=0.01)
    flat = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    assert (np.einsum("ij,ij->i", flat, shape.normals.mean(axis=1)) > 0).all()


def test_it_falls_stands_and_slides_along_a_wall():
    b = person(room(), (0, 0, 1))
    go(b, 4, 0.5, 1.5)
    assert b.position == pytest.approx((2.0, 2.6, 0.0), abs=1e-3)
    assert b.on_ground and b.hit_wall


def test_nothing_is_jumped_through_however_fast():
    b = Body(room(), (0, 0, 0.5), radius=0.1, gravity=0)
    b.velocity = [0, 200, 0]
    b.update(0.1)
    assert b.position[1] == pytest.approx(2.8, abs=1e-3)


def test_stairs_up_and_down_but_not_a_table():
    w = World()
    w.ground_plane()
    for i in range(5):
        w.add(box(2, 0.3, 0.17 * (i + 1), base=True), placement((0, 1 + 0.3 * i, 0)))
    w.add(box(2, 2, 0.85, base=True), placement((0, 3.35, 0)))    # a landing
    b = person(w, (0, 0, 0))
    go(b, 2.5, 0, 1.2)
    assert b.position[2] == pytest.approx(0.85, abs=0.01) and b.on_ground
    go(b, 2.8, 0, -1.2)
    assert b.position[2] == pytest.approx(0.0, abs=0.01) and b.on_ground
    w.add(box(2, 1, 0.75, base=True), placement((6, 1, 0)))
    b = person(w, (6, 0, 0))
    go(b, 2, 0, 1.2)
    assert b.position[2] < 0.01 and b.position[1] < 0.21


def test_a_ramp_is_climbed_and_held_a_cliff_is_not():
    w = World()
    w.ground_plane()
    for x, deg in ((0, 25), (10, 65)):
        w.add(box(3, 8, 0.2), placement(
            (x, 5, 4 * math.sin(math.radians(deg))), roll=math.radians(deg)))
    b = person(w, (0, 0.5, 0))
    go(b, 3, 0, 1.4)
    up = b.position
    assert up[2] > 0.5
    go(b, 2)
    assert b.position == pytest.approx(up, abs=0.02)
    b = person(w, (10, 1, 0))
    go(b, 5, 0, 1.4)
    assert b.position[2] < 0.6


def test_a_jump_meets_the_ceiling_and_lands():
    w = room()
    w.add(box(4, 4, 0.2), placement((0, 0, 2.2)))               # under it: 2.1
    b = person(w, (0, 0, 0.0))
    go(b, 0.1)
    assert b.jump(6) and not b.jump(6)
    top = 0.0
    for _ in range(90):
        b.update(1 / 60)
        top = max(top, b.position[2])
    assert 0.3 < top <= 0.41 and b.on_ground


def test_a_ball_bounces_and_comes_to_rest():
    b = Body(room(), (0, 0, 3), radius=0.2, bounce=0.7)
    heights = []
    for _ in range(600):
        b.update(1 / 60)
        heights.append(b.position[2])
    assert 1.2 < max(heights[60:150]) < 1.7
    assert heights[-1] == pytest.approx(0, abs=0.01) and b.on_ground


def test_moving_solids_and_who_was_touched():
    w = World()
    w.ground_plane()
    door = w.add(box(1, 0.1, 2, base=True), placement((0, 1, 0)))
    b = person(w, (0, 0, 0))
    go(b, 2, 0, 1)
    assert b.position[1] < 0.7 and b.touched == [door]
    door.place(placement((0.5, 1, 0), yaw=math.pi / 2))
    go(b, 2, 0, 1)
    b2 = Body(w, (0, 0, 0), radius=0.3, height=1.7, ignore=[door])
    go(b2, 2, 0, 1)
    assert b2.position[1] == pytest.approx(2, abs=0.05)
    w.remove(door)
    assert len(w.solids) == 1


def test_a_big_model_is_asked_only_round_the_body():
    r = np.random.default_rng(1)
    mid = np.repeat(r.uniform(-100, 100, (200000, 1, 3)), 3, axis=1)
    w = World(mid + r.uniform(-0.2, 0.2, (200000, 3, 3)))
    s = w.solids[0]
    c = np.array([3.0, 4.0, 5.0])
    got = set(s.near(c - 8, c + 8))
    want = set(np.flatnonzero(((s.lo <= c + 8) & (s.hi >= c - 8)).all(axis=1)))
    assert got == want and want


def test_odd_input():
    with pytest.raises(ValueError):
        Shape([[[0, 0, 0], [1, 0, 0], [0, float("nan"), 0]]])
    with pytest.raises(ValueError):
        box(1, 0, 1)
    w = World([[[0, 0, 0], [0, 0, 0], [1, 0, 0]]])            # no area
    assert not w.touching((0, 0, 0), 1)
    b = Body(World(), (0, 0, 0))
    b.update(0.0)
    assert b.position == (0, 0, 0)
