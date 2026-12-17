# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``app.physics_world``: the open model as fixed ground for rigid bodies,
the objects that follow them in the view, and the document left alone."""
import gc
import weakref

import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core import _native, game, physics
from core.game import box, placement
from core.group import Group
from tests.test_moving_objects import (H, W, _Window, app, picture,  # noqa: F401
                                       red, vp)
from views.extension_api import ExtensionApp
from views.game_objects import MovingSet, model_triangles
from views.viewport.moving import MovingObject

DT = 1 / 60

engine = pytest.mark.skipif(not physics.available(),
                            reason="the Rust engine is off or has no physics")


def slab(z, half=2.0, name="slab"):
    """A level square at ``z``, as a group."""
    g = Group(name=name)
    g.mesh.add_face([V(-half, -half, z), V(half, -half, z), V(half, half, z),
                     V(-half, half, z)])
    return g


def add(vp, *groups):                                        # noqa: F811
    vp.scene.groups.extend(groups)
    vp.scene.version += 1


def run(p, seconds):
    for _ in range(round(seconds * 60)):
        p.step(DT)


def heights(triangles):
    return sorted(set(np.round(triangles[:, :, 2].ravel(), 4)))


# ---- with no engine -----------------------------------------------------------------
def test_without_the_engine_only_physics_is_missing(vp, app, monkeypatch):   # noqa: F811
    add(vp, slab(1))
    monkeypatch.setattr(_native, "native", None)
    assert app.physics_available is False
    with pytest.raises(RuntimeError, match="app.physics_available"):
        app.physics_world()
    assert len(app.collision_world().solids) == 1
    obj = app.add_moving_object(box(1, 1, 1), position=(0, 0, 1))
    assert obj.position == (0, 0, 1)


# ---- what is taken from the model ------------------------------------------------------
def test_without_takes_out_groups_and_touches_nothing(vp, app):          # noqa: F811
    scene = vp.scene
    outer, inner, deep, shut = slab(1), slab(2), slab(3), slab(4)
    inner.children.append(deep)
    outer.children.append(inner)
    shut.hidden = True
    scene.mesh.add_face([V(-1, -1, 0), V(1, -1, 0), V(1, 1, 0), V(-1, 1, 0)])
    add(vp, outer, shut)
    steps = len(vp.history.undo_stack)
    before = scene.version, scene.content_version, steps
    asked = []
    vp.scene.__dict__["bump_shown"] = lambda: asked.append(1)
    for without, seen in (((), [0, 1, 2, 3]), ([outer], [0]),
                          ([inner], [0, 1]), ([deep], [0, 1, 2]),
                          ([deep, shut], [0, 1, 2]), ([shut], [0, 1, 2, 3])):
        assert heights(model_triangles(vp, without)) == seen
        assert [g.hidden for g in (outer, inner, deep, shut)] == [
            False, False, False, True]
    assert (scene.version, scene.content_version,
            len(vp.history.undo_stack)) == before and not asked
    hit = app.collision_world(without=[inner]).touching((0, 0, 2.1), 0.3)
    assert not hit and app.collision_world().touching((0, 0, 2.1), 0.3)


@pytest.mark.parametrize("without", [False, True])
def test_a_big_model_is_taken_whole(vp, without):                       # noqa: F811
    """Past a million faces the picking holds only what the pointer went
    near: the model something stands on is all of it."""
    proto = slab(0, 0.5).mesh
    groups = []
    for i in range(12):
        g = Group(proto, name=f"P{i}")
        m = QMatrix4x4()
        m.translate(3.0 * i, 0.0, 0.1 * i)
        if i % 3 == 0:
            m.scale(-1.0, 1.0, 1.0)
        g.xform = m
        groups.append(g)
    groups[5].hidden = True
    add(vp, *groups)
    out = groups[2:4] if without else ()
    want = model_triangles(vp, out)
    vp._PICK_LAZY_MIN_FACES = 1
    vp._pick_index_cache = vp._pick_block = vp._pick_lazy_memo = None
    vp._pick_live = None
    got = model_triangles(vp, out)
    assert len(want) == 2 * (11 - len(out))

    def rows(t):
        return np.array(sorted(np.round(t, 5).reshape(len(t), 9).tolist()))
    assert rows(got) == pytest.approx(rows(want), abs=1e-5)
    # And after the pointer went near some of them.
    vp._pick_index(near=("ray", V(3, 0, 10), V(0, 0, -1)))
    assert vp._pick_live
    assert rows(model_triangles(vp, out)) == pytest.approx(rows(want), abs=1e-5)


@engine
def test_things_fall_on_the_model(vp, app):                              # noqa: F811
    scene = vp.scene
    table, floor = slab(1), slab(0, 5)
    add(vp, table, floor)
    before = scene.version, scene.content_version, len(vp.history.undo_stack)
    assert app.physics_available
    p = app.physics_world()
    ball = p.add_ball(0.2, (0.3, 0.2, 2))
    run(p, 2)
    assert ball.position[2] == pytest.approx(1.2, abs=0.01)
    q = app.physics_world(without=[table])
    ball = q.add_ball(0.2, (0.3, 0.2, 2))
    run(q, 2)
    assert ball.position[2] == pytest.approx(0.2, abs=0.01)
    r = app.physics_world(model=False, gravity=2)
    ball = r.add_ball(0.2, (0, 0, 2))
    run(r, 1)
    assert r.model is None and ball.velocity[2] == pytest.approx(-2, abs=0.05)
    assert (scene.version, scene.content_version,
            len(vp.history.undo_stack)) == before


@engine
def test_an_empty_model_is_a_world_with_nothing(vp, app):                # noqa: F811
    vp.scene.groups.clear()
    vp.scene.version += 1
    p = app.physics_world()
    assert p.bodies == []
    p.ground_plane()
    ball = p.add_ball(0.2, (0, 0, 1))
    run(p, 2)
    assert ball.position[2] == pytest.approx(0.2, abs=0.01)


# ---- what is drawn --------------------------------------------------------------------------
def test_many_are_placed_at_once(vp, app, monkeypatch):                  # noqa: F811
    asked = []
    monkeypatch.setattr(vp, "update", lambda *a: asked.append(1))
    shape = box(1, 1, 1)
    a, gone, solid = (app.add_moving_object(shape) for _ in range(3))
    world = app.collision_world(model=False)
    solid.collide_in(world)
    pair = MovingSet([app.add_moving_object(shape), app.add_moving_object(shape)])
    gone.remove()
    m = np.stack([placement((i + 1, 0, 0), yaw=0.2 * i) for i in range(4)])
    asked.clear()
    assert MovingObject.place_many([a, gone, solid, pair], m) is True
    assert len(asked) == 1
    assert gone.position == (0, 0, 0) and gone.removed and not a.removed
    for obj, at in ((a, m[0]), (solid, m[2]), (pair, m[3]),
                    (pair.parts[1], m[3])):
        assert (obj.matrix == at).all()
        twin = MovingObject([], shape, matrix=at)     # one by one: the same
        row = (obj.parts[0] if obj is pair else obj)._row
        assert (row[:16] == twin._row[:16]).all()
    assert world.touching((3, 0, 0.7), 0.3) == [solid.solid]
    assert not world.touching((0, 0, 0.7), 0.3)
    assert MovingObject.place_many([a, pair], m[:2]) is False
    bad = m[:2].copy()
    bad[1, 0, 3] = np.nan
    with pytest.raises(ValueError):
        MovingObject.place_many([a, pair], bad)
    assert a.position == (1, 0, 0)
    m[0] = 7                                          # they keep their own
    assert a.position == (1, 0, 0)


@engine
def test_what_is_shown_is_seen_falling(vp, app):                         # noqa: F811
    p = app.physics_world(model=False)
    p.ground_plane(-3)
    crate = p.add_box((1, 1, 1), (0, 0, 0))
    obj = crate.show(app.add_moving_object(box(1, 1, 1), color=(1, 0, 0)))
    group = slab(0, 0.2)
    group.mesh.faces[0].attrs["color"] = (1.0, 0.0, 0.0)
    plate = p.add_hull(box(0.4, 0.4, 0.1), (1.5, 0, 0))
    pair = plate.show(app.add_moving_object(group))
    assert isinstance(pair, MovingSet)
    crate.velocity = (1.5, 0, 3)
    assert red(picture(vp))[H // 2, W // 2]
    run(p, 1)
    assert obj.matrix == pytest.approx(crate.matrix, abs=1e-9)
    assert obj._row[12:15] == pytest.approx(crate.position, abs=1e-5)
    assert pair.matrix == pytest.approx(plate.matrix, abs=1e-9)
    assert pair.position[2] < -2.5
    seen = red(picture(vp))
    assert seen.any() and not seen[H // 2, W // 2]


@engine
def test_a_drawing_removed_by_the_extension_lets_the_body_be(vp, app):   # noqa: F811
    p = app.physics_world(model=False)
    a, b = p.add_ball(0.2, (0, 0, 5)), p.add_ball(0.2, (3, 0, 5))
    one = a.show(app.add_moving_object(game.sphere(0.2)))
    two = b.show(app.add_moving_object(game.sphere(0.2)))
    run(p, 0.1)
    one.remove()
    at = one.position
    run(p, 0.1)
    assert a.alive and a.obj is None and one.position == at
    assert b.obj is two and two.position == pytest.approx(b.position, abs=1e-9)
    b.remove(shown=True)
    assert not vp._ext_moving


@engine
def test_hundreds_ask_for_one_frame_and_none_at_rest(vp, app, monkeypatch):  # noqa: F811
    p = app.physics_world(model=False)
    p.ground_plane()
    first = app.add_moving_object(box(0.3, 0.3, 0.3))
    crates = []
    for i in range(300):
        b = p.add_box((0.3, 0.3, 0.3), (i % 20, i // 20, 0.2))
        b.show(first if i == 0 else first.copy())
        crates.append(b)
    asked = []
    monkeypatch.setattr(vp, "update", lambda *a: asked.append(1))
    for _ in range(5):
        p.step(DT)
    assert len(asked) == 5
    run(p, 6)
    assert all(b.sleeping for b in crates)
    asked.clear()
    run(p, 1)
    assert not asked
    for b in crates:
        assert b.obj.position[2] == pytest.approx(0.15, abs=0.01)
        assert b.obj.matrix == pytest.approx(b.matrix, abs=1e-12)


@engine
def test_an_object_of_the_collision_world_too(vp, app):                  # noqa: F811
    """A walker of ``core.game`` bumps into what physics moves."""
    world, p = app.collision_world(model=False), app.physics_world(model=False)
    crate = p.add_box((1, 1, 1))
    solid = crate.show(app.add_moving_object(box(1, 1, 1))).collide_in(world)
    crate.velocity = (5, 0, 5)
    run(p, 1)
    assert crate.position[0] > 4
    side = np.array(crate.position) + crate.matrix[:3, 0] * 0.7
    assert world.touching(side, 0.3) == [solid]
    assert not world.touching((0.7, 0, 0), 0.3)


# ---- the end of a session ------------------------------------------------------------------------
@engine
def test_a_session_leaves_nothing_behind(vp):                            # noqa: F811
    add(vp, slab(0, 5))
    window = _Window(vp)
    handle = ExtensionApp(window, "test")

    class Play:
        def __init__(self, app):                             # noqa: F811
            self.physics = app.physics_world()
            self.crates = [self.physics.add_box((0.5, 0.5, 0.5), (0, 0, 1 + i))
                           for i in range(3)]
            for c in self.crates:
                c.show(app.add_moving_object(box(0.5, 0.5, 0.5)))
            self.physics.weld(*self.crates[:2])

        def on_frame(self, dt):
            self.physics.step(dt)

        def on_end(self, reason):
            for c in self.crates:
                c.remove(shown=True)
    play = Play(handle)
    version = vp.scene.version
    session = handle.start_session(play)
    for _ in range(30):
        session.step(DT)
    assert play.crates[0].position[2] < 1
    gc.collect()
    gc.disable()
    try:
        session.end("escape")
        assert not vp._ext_moving and vp.scene.version == version
        gone = [weakref.ref(x) for x in (play.physics, *play.crates)]
        session.handler = None
        del play
        assert [g() for g in gone] == [None] * 4
        left = weakref.ref(window)
        del handle, window, session
        assert left() is None
    finally:
        gc.enable()
