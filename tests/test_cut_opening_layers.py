# SPDX-License-Identifier: GPL-3.0-or-later
"""A wall made of layers, one group each (brick, insulation, plaster), is cut
through every layer the hole reaches; the hole follows the window and
closes in every layer, and every step undoes as one."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core import openings  # noqa: E402
from core.group import Group  # noqa: E402
from core.history import (DeleteGroupCommand, History,  # noqa: E402
                          InsertGroupCommand, MoveGroupCommand)
from core.orient import orient_outward  # noqa: E402
from core.scene import Scene  # noqa: E402


def _layer(name, y0, y1, length=3.0, height=2.5):
    g = Group(name=name)
    m = g.mesh
    p = [V(0, y0, 0), V(length, y0, 0), V(length, y1, 0), V(0, y1, 0)]
    q = [V(0, y0, height), V(length, y0, height), V(length, y1, height),
         V(0, y1, height)]
    m.add_face(p)
    m.add_face(q)
    for i in range(4):
        j = (i + 1) % 4
        m.add_face([p[i], p[j], q[j], q[i]])
    orient_outward(m)
    return g


def _window(x=1.0):
    g = Group(name="Window")
    g.mesh.add_face([V(x, 0, 0.9), V(x + 1.0, 0, 0.9), V(x + 1.0, 0, 2.1),
                     V(x, 0, 2.1)])
    g.mesh.add_face([V(x, 0.05, 0.9), V(x, 0.05, 2.1), V(x + 1.0, 0.05, 2.1),
                     V(x + 1.0, 0.05, 0.9)])
    openings.set_ext_entry(g, {"on": True})
    return g


def _holes(layers):
    return [sum(len(f.hole_loops) for f in g.mesh.faces) for g in layers]


def _closed(g):
    return all(len(e.faces) == 2 for e in g.mesh.edges)


def _wall(thicknesses, nested):
    scene = Scene()
    history = History(scene)
    layers, y = [], 0.0
    for i, t in enumerate(thicknesses):
        layers.append(_layer(f"layer{i}", y, y + t))
        y += t
    if nested:
        wall = Group(name="Wall")
        wall.adopt(layers)
        history.execute(InsertGroupCommand(wall))
    else:
        for g in layers:
            history.execute(InsertGroupCommand(g))
    return scene, history, layers


def _cut(history, g):
    history.execute(InsertGroupCommand(g))
    history.execute(openings.SetCutPlaneCommand([g], "front"))
    assert history.last_error is None


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("thicknesses", [(0.1,), (0.1, 0.1), (0.1, 0.1, 0.05)])
def test_every_layer_is_cut(thicknesses, nested):
    scene, history, layers = _wall(thicknesses, nested)
    _cut(history, _window())
    assert all(len(g.mesh.faces) == 10 and _closed(g) for g in layers)


def test_the_hole_follows_the_window_in_every_layer():
    scene, history, layers = _wall((0.1, 0.1, 0.05), True)
    w = _window()
    _cut(history, w)
    history.execute(MoveGroupCommand(w, V(0.8, 0, 0)))
    assert all(len(g.mesh.faces) == 10 and _closed(g) for g in layers)
    xs = {round(v.x(), 3) for g in layers for f in g.mesh.faces
          for v in f.vertices if abs(v.z() - 0.9) < 1e-6}
    assert 1.8 in xs and 2.8 in xs


def test_erasing_the_window_closes_every_layer():
    scene, history, layers = _wall((0.1, 0.1, 0.05), False)
    w = _window()
    _cut(history, w)
    history.execute(DeleteGroupCommand(w))
    assert all(len(g.mesh.faces) == 6 and _closed(g) for g in layers)


def test_it_undoes_and_redoes_as_one_step():
    scene, history, layers = _wall((0.1, 0.1), False)
    w = _window()
    history.execute(InsertGroupCommand(w))
    history.execute(openings.SetCutPlaneCommand([w], "front"))
    assert [len(g.mesh.faces) for g in layers] == [10, 10]
    history.undo()
    assert [len(g.mesh.faces) for g in layers] == [6, 6]
    history.redo()
    assert [len(g.mesh.faces) for g in layers] == [10, 10]


def test_a_layer_apart_from_the_hole_is_not_cut():
    scene, history, layers = _wall((0.1,), False)
    far = _layer("far", 0.5, 0.6)                    # a gap of 0.4 m behind
    history.execute(InsertGroupCommand(far))
    _cut(history, _window())
    assert len(layers[0].mesh.faces) == 10 and len(far.mesh.faces) == 6


def test_a_wall_thicker_than_the_limit_stops_the_cut():
    scene, history, layers = _wall((0.9, 0.9, 0.9, 0.9, 0.9), False)
    _cut(history, _window())
    cut = [len(g.mesh.faces) == 10 for g in layers]
    assert cut[0] and not cut[-1]                    # it goes no deeper than 3 m


def test_moving_the_wall_moves_the_hole_in_every_layer():
    scene, history, layers = _wall((0.1, 0.1, 0.05), True)
    wall = scene.groups[0]
    _cut(history, _window())
    history.execute(MoveGroupCommand(wall, V(0, 0, 0.3)))   # the wall rises
    assert history.last_error is None
    assert all(len(g.mesh.faces) == 10 and _closed(g) for g in layers)
    history.undo()
    assert all(len(g.mesh.faces) == 10 and _closed(g) for g in layers)


def test_the_record_with_its_layers_survives_a_save(tmp_path):
    import json
    scene, history, layers = _wall((0.1, 0.1), False)
    w = _window()
    _cut(history, w)
    rec = openings.made(w)
    assert len(rec["more"]) == 1
    assert json.loads(json.dumps(rec)) == rec


def test_a_depth_limits_how_many_layers_are_cut():
    scene, history, layers = _wall((0.1, 0.1, 0.1), False)
    w = _window()
    history.execute(InsertGroupCommand(w))
    history.execute(openings.SetCutPlaneCommand([w], "front"))
    history.execute(openings.SetCutDepthCommand([w], 0.25))
    # The third layer is opened 5 cm in: a niche, with its bottom.
    assert [len(g.mesh.faces) for g in layers] == [10, 10, 11]
    assert all(_closed(g) for g in layers)
    history.execute(openings.SetCutDepthCommand([w], None))
    assert [len(g.mesh.faces) for g in layers] == [10, 10, 10]
    history.undo()
    assert [len(g.mesh.faces) for g in layers] == [10, 10, 11]


def test_a_depth_cuts_through_a_wall_thicker_than_the_automatic_limit():
    scene, history, layers = _wall((1.4,), False)
    w = _window()
    history.execute(InsertGroupCommand(w))
    history.execute(openings.SetCutPlaneCommand([w], "front"))
    assert len(layers[0].mesh.faces) == 6                # blind: front only holes
    history.execute(openings.SetCutDepthCommand([w], 1.5))
    assert len(layers[0].mesh.faces) == 10 and _closed(layers[0])


def test_the_depth_is_kept_in_the_entry():
    w = _window()
    assert openings.depth_of(w) is None
    openings.set_ext_entry(w, {"on": True, "depth": 0.3})
    assert openings.depth_of(w) == 0.3


def test_the_three_axes_keep_the_end_they_run_to():
    w = _window()
    assert openings.axis_of(w) == "z"                     # the base plane
    assert openings.side_for_axis(w, "y") == "back"        # positive end
    openings.set_ext_entry(w, {"on": True, "plane": {"n": [0.0, -1.0, 0.0],
                                                     "d": 0.0}})
    assert openings.axis_of(w) == "y"
    assert openings.side_for_axis(w, "x") == "left"
    assert openings.side_for_axis(w, "z") == "bottom"


def test_a_depth_shorter_than_the_wall_makes_a_niche_with_a_bottom():
    scene, history, layers = _wall((0.3,), False)
    w = _window()
    history.execute(InsertGroupCommand(w))
    history.execute(openings.SetCutPlaneCommand([w], "front"))
    history.execute(openings.SetCutDepthCommand([w], 0.1))
    wall = layers[0]
    assert len(wall.mesh.faces) == 11 and _closed(wall)    # 4 sides + bottom
    ys = {round(v.y(), 3) for f in wall.mesh.faces for v in f.vertices}
    assert 0.1 in ys                                       # the bottom is at 0.1
    history.execute(MoveGroupCommand(w, V(0.7, 0, 0)))
    assert len(wall.mesh.faces) == 11 and _closed(wall)
    history.execute(DeleteGroupCommand(w))
    assert len(wall.mesh.faces) == 6 and _closed(wall)     # whole again
    history.undo()
    history.undo()                                          # the move too
    assert len(wall.mesh.faces) == 11 and _closed(wall)

