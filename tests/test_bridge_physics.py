# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``simulate_physics`` through the real bridge: what falls, what stands, the
document untouched when only asked, and one exact undo step when applied."""
from __future__ import annotations

import math

import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core import _native, physics
from core.group import Group, world_mesh
from core.insert import is_scale_figure
from core.mesh import Mesh
from tests.test_bridge_tools import _err, _mcp_call, _mcp_module, _ok

engine = pytest.mark.skipif(not physics.available(),
                            reason="the Rust engine is off or has no physics")


def box_mesh(lo, size) -> Mesh:
    m = Mesh()
    x, y, z = lo
    a, b, c = size
    p = [V(x + i * a, y + j * b, z + k * c)
         for k in (0, 1) for j in (0, 1) for i in (0, 1)]
    for f in ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (1, 3, 7, 5),
              (3, 2, 6, 7), (2, 0, 4, 6)):
        m.add_face([p[i] for i in f])
    return m


def block(name, lo, size) -> Group:
    return Group(box_mesh(lo, size), name=name)


def at(*move, axis=None, degrees=0.0) -> QMatrix4x4:
    m = QMatrix4x4()
    m.translate(*move)
    if axis:
        m.rotate(degrees, *axis)
    return m


@pytest.fixture
def env():
    from plugins.ai_bridge import _Bridge
    from views.main_window import MainWindow
    win = MainWindow()
    vp = win.viewport
    vp.scene.groups[:] = [g for g in vp.scene.groups if is_scale_figure(g)]
    vp.history.clear()
    vp.scene.version += 1
    win._saved_version = vp.scene.version
    bridge = _Bridge(vp)
    bridge.start(0)
    try:
        yield win, vp, bridge
    finally:
        bridge.stop()
        win._saved_version = win.viewport.scene.version
        win.close()


def put(vp, *groups):
    vp.scene.groups.extend(groups)
    vp.scene.version += 1


def corners(group):
    return np.array([v.position.toTuple()
                     for v in world_mesh(group).vertices])


def state(win, vp):
    s = vp.scene
    return (s.version, s.content_version, len(vp.history.undo_stack),
            len(vp.history.redo_stack), win._is_dirty(), list(s.selection),
            [(g.hidden, g.xform and tuple(g.xform.data()),
              corners(g).tolist()) for g in s.groups])


def by_name(report):
    return {o["name"]: o for o in report["objects"]}


# ---- would it stand? -------------------------------------------------------------
@engine
def test_asking_changes_nothing_and_says_what_falls(env):
    win, vp, bridge = env
    shelf = block("Shelf", (0, 0, 0), (2, 2, 1))
    crate = block("Crate", (0.5, 0.5, 3), (0.5, 0.5, 0.5))
    post = block("Post", (4, 0, 0), (0.3, 0.3, 1))
    put(vp, shelf, crate, post)
    vp.scene.select([post])
    win._saved_version = vp.scene.version
    before = state(win, vp)
    out = _ok(bridge, "simulate_physics", {"names": ["Crate"],
                                           "ids": [post.uid]})
    assert state(win, vp) == before
    got = by_name(out)
    assert got["Crate"]["moved"] == pytest.approx(2.0, abs=0.01)
    assert got["Crate"]["position"] == pytest.approx([0.75, 0.75, 1.25],
                                                    abs=0.03)
    assert got["Crate"]["at_rest"] and not got["Crate"]["standing"]
    assert got["Post"]["standing"] and got["Post"]["moved"] < 0.005
    assert out["at_rest"] and not out["stable"] and out["applied"] == 0
    assert 0.6 < out["seconds"] < 5                      # it stopped by itself
    assert out["notes"] == []
    only = _ok(bridge, "simulate_physics")                  # the selection
    assert list(by_name(only)) == ["Post"] and only["stable"]


@engine
def test_a_leaning_slab_falls_and_a_wall_stands(env):
    win, vp, bridge = env
    slab = Group(box_mesh((0, 0, 0), (0.1, 1, 2)), name="Slab")
    slab.xform = at(0, 0, 0.1 * math.sin(math.radians(20)),
                    axis=(0, 1, 0), degrees=20)             # on its edge
    bricks = [block(f"B{r}{i}", (3 + i * 0.4 + (r % 2) * 0.1, 0, r * 0.2),
                    (0.4, 0.3, 0.2)) for r in range(6) for i in range(5)]
    put(vp, slab, *bricks)
    out = _ok(bridge, "simulate_physics", {"names": ["Slab"]})
    got = out["objects"][0]
    assert not out["stable"] and not got["standing"] and got["at_rest"]
    assert got["turned"] == pytest.approx(70, abs=3)           # flat on the ground
    assert got["position"][2] == pytest.approx(0.05, abs=0.02)
    assert out["notes"] == []
    wall = _ok(bridge, "simulate_physics",
               {"names": [b.name for b in bricks], "density": 1800})
    assert wall["stable"] and wall["at_rest"] and len(wall["objects"]) == 30
    assert wall["notes"] == []


@engine
@pytest.mark.parametrize("degrees, stands", [(1.5, True), (2, True), (4.5, False)])
def test_what_topples_slowly_is_not_called_standing(env, degrees, stands):
    """2 m high on 10 cm, it tips past 2.9 degrees, and at first so slowly
    that the engine itself puts it to sleep leaning."""
    _win, vp, bridge = env
    slab = Group(box_mesh((0, 0, 0), (0.1, 1, 2)), name="Slab")
    slab.xform = at(0, 0, 0.1 * math.sin(math.radians(degrees)),
                    axis=(0, 1, 0), degrees=degrees)
    put(vp, slab)
    out = _ok(bridge, "simulate_physics", {"names": ["Slab"], "seconds": 15})
    got = out["objects"][0]
    assert got["at_rest"]
    assert got["position"][2] == pytest.approx(1 if stands else 0.05, abs=0.01)
    assert got["turned"] == pytest.approx(degrees if stands else 90 - degrees,
                                          abs=0.3)


@engine
def test_the_ground_is_where_it_is_said_or_nowhere(env):
    _win, vp, bridge = env
    put(vp, block("Crate", (0, 0, 3), (1, 1, 1)))
    low = _ok(bridge, "simulate_physics", {"names": ["Crate"], "ground": 2})
    assert low["objects"][0]["position"][2] == pytest.approx(2.5, abs=0.01)
    none = _ok(bridge, "simulate_physics", {"names": ["Crate"], "ground": None,
                                            "apply": True})
    assert "fell out" in none["notes"][0] and not none["at_rest"]
    assert none["applied"] == 0 and not vp.history.undo_stack
    short = _ok(bridge, "simulate_physics", {"names": ["Crate"],
                                             "seconds": 0.2})
    assert short["seconds"] == pytest.approx(0.5, abs=0.02)
    assert "still moving" in short["notes"][0]


# ---- and leave them there ------------------------------------------------------------
@engine
def test_applied_is_one_step_and_undo_is_exact(env):
    win, vp, bridge = env
    plain = block("Plain", (0, 0, 2), (1, 1, 0.2))
    plain.mesh.faces[0].attrs["texture"] = {"path": "x.png"}
    mesh = box_mesh((0, 0, 0), (0.5, 0.5, 0.5))
    one, two = Group(mesh, name="One"), Group(mesh, name="Two")
    one.xform = at(4, 0, 1, axis=(1, 0.3, 0), degrees=25)
    two.xform = at(7, 0, 0)
    inner = Group(box_mesh((0, 0, 0), (1, 1, 1)), name="Inner")
    inner.xform = at(0, 0, 1)
    outer = Group(box_mesh((0, 0, 0), (1, 1, 1)), name="Outer")
    outer.adopt([inner])
    outer.xform = at(10, 0, 1.5)
    put(vp, plain, one, two, outer)
    win._saved_version = vp.scene.version
    was = {g.name: corners(g) for g in vp.scene.groups}
    matrices = {g.name: g.xform and tuple(g.xform.data())
                for g in vp.scene.groups}
    out = _ok(bridge, "simulate_physics", {
        "names": ["Plain", "One", "Two", "Outer"], "apply": True})
    assert out["applied"] == 3 and len(vp.history.undo_stack) == 1
    assert win._is_dirty()
    assert corners(plain)[:, 2].min() == pytest.approx(0, abs=0.005)
    assert corners(one)[:, 2].min() == pytest.approx(0, abs=0.01)
    assert np.ptp(corners(one)[:, 2]) == pytest.approx(0.5, abs=0.02)
    assert (corners(two) == was["Two"]).all()               # it stood: untouched
    low, high = corners(outer)[:, 2].min(), corners(outer)[:, 2].max()
    assert (low, high) == pytest.approx((0, 2), abs=0.01)   # both pieces
    assert one.mesh is two.mesh is mesh
    for g in (plain, one, outer):                           # rigid
        a, b = was[g.name], corners(g)
        assert np.linalg.norm(a - a[0], axis=1) == pytest.approx(
            np.linalg.norm(b - b[0], axis=1), abs=1e-5)
        seen = by_name(out)[g.name]["position"]
        assert (b.min(axis=0) + b.max(axis=0)) / 2 == pytest.approx(
            seen, abs=0.01)
    after = {g.name: corners(g) for g in vp.scene.groups}
    assert _ok(bridge, "undo")["ok"]
    for g in vp.scene.groups:
        assert (corners(g) == was[g.name]).all(), g.name
        assert (g.xform and tuple(g.xform.data())) == matrices[g.name]
    assert plain.axes is None
    assert not vp.history.undo_stack
    assert _ok(bridge, "redo")["ok"]
    assert all((corners(g) == after[g.name]).all() for g in vp.scene.groups)
    again = _ok(bridge, "simulate_physics", {
        "names": ["Plain", "One", "Two", "Outer"], "apply": True})
    assert again["stable"] and again["applied"] == 0        # nothing to do
    assert len(vp.history.undo_stack) == 1


@engine
def test_far_from_the_origin_it_lands_as_well(env):
    _win, vp, bridge = env
    mesh = box_mesh((0, 0, 0), (1, 1, 1))
    g = Group(mesh, name="Far")
    g.xform = at(200_000, 300_000, 5, axis=(0, 0, 1), degrees=30)
    put(vp, g)
    x, y = g.xform.column(3).x(), g.xform.column(3).y()
    _ok(bridge, "simulate_physics", {"names": ["Far"], "apply": True})
    assert g.xform.column(3).z() == pytest.approx(0, abs=0.01)
    assert (g.xform.column(3).x(), g.xform.column(3).y()) == pytest.approx(
        (x, y), abs=0.05)


@engine
def test_with_a_group_open_the_objects_still_fall(env):
    win, vp, bridge = env
    crate, other = (block(n, (x, 0, 2), (1, 1, 1))
                    for n, x in (("Crate", 0), ("Other", 4)))
    put(vp, crate, other)
    vp.begin_group_edit(crate)
    assert vp.scene.edit_group is crate
    before = vp.scene.version
    out = _ok(bridge, "simulate_physics", {"names": ["Crate", "Other"]})
    assert [o["moved"] for o in out["objects"]] == pytest.approx([2, 2], abs=0.01)
    assert vp.scene.version == before and vp.scene.edit_group is crate
    _ok(bridge, "simulate_physics", {"names": ["Crate"], "apply": True})
    assert corners(crate)[:, 2].min() == pytest.approx(0, abs=0.005)
    assert corners(other)[:, 2].min() == 2


# ---- honest about what it is not --------------------------------------------------------
@engine
def test_the_notes_name_what_is_rough(env):
    _win, vp, bridge = env
    top = Group(box_mesh((0, 0, 0.7), (1.6, 0.9, 0.05)), name="Table")
    top.adopt([Group(box_mesh((x, y, 0), (0.06, 0.06, 0.7)))
               for x in (0, 1.54) for y in (0, 0.84)])
    for leg in top.children:
        leg.xform = QMatrix4x4()
    rug = Group(name="Rug")
    rug.mesh.add_face([V(5, 0, 1), V(6, 0, 1), V(6, 1, 1), V(5, 1, 1)])
    a, b = block("A", (9, 0, 0), (1, 1, 1)), block("B", (9.9, 0, 0), (1, 1, 1))
    ell = Group(name="Ell")
    side = [(0, 0), (1, 0), (1, 0.3), (0.3, 0.3), (0.3, 1), (0, 1)]
    for y in (-3, -2):
        ell.mesh.add_face([V(x, y, z) for x, z in side[::1 if y == -3 else -1]])
    for (x, z), (u, w) in zip(side, side[1:] + side[:1]):
        ell.mesh.add_face([V(x, -2, z), V(u, -2, w), V(u, -3, w), V(x, -3, z)])
    put(vp, top, rug, a, b, ell)
    out = _ok(bridge, "simulate_physics",
              {"names": ["Table", "Rug", "A", "B", "Ell"]})
    got = by_name(out)
    assert got["Table"]["standing"]
    assert got["Rug"]["position"][2] == pytest.approx(0, abs=0.01)
    assert got["B"]["position"][0] - got["A"]["position"][0] == pytest.approx(
        1, abs=0.02)
    rough, flat, apart = (next(n for n in out["notes"] if w in n)
                          for w in ("wrapping", "flat", "overlapped"))
    assert "'Ell'" in rough and "'A'" not in rough and "'Table'" not in rough
    assert "'Rug'" in flat
    assert "'A'" in apart and "'B'" in apart and "'Table'" not in apart


@engine
@pytest.mark.parametrize("one_mesh", [False, True])
def test_there_is_room_under_a_table(env, one_mesh):
    """Dropped over a stool it clears it, whether its legs are groups of
    their own or loose solids of one mesh."""
    _win, vp, bridge = env
    up = 0.3
    pieces = [((0, 0, 0.7 + up), (1.6, 0.9, 0.05))] + [
        ((x, y, up), (0.06, 0.06, 0.699)) for x in (0.1, 1.4)
        for y in (0.1, 0.7)]
    if one_mesh:
        table = Group(name="Table")
        for lo, size in pieces:
            for f in box_mesh(lo, size).faces:
                table.mesh.add_face(list(f.vertices))
    else:
        table = Group(box_mesh(*pieces[0]), name="Table")
        table.adopt([Group(box_mesh(*p)) for p in pieces[1:]])
        for leg in table.children:
            leg.xform = QMatrix4x4()
    stool = block("Stool", (0.6, 0.3, 0), (0.35, 0.35, 0.45))
    put(vp, table, stool)
    out = _ok(bridge, "simulate_physics", {"names": ["Table", "Stool"]})
    got = by_name(out)
    assert got["Stool"]["standing"]
    assert got["Table"]["at_rest"]
    assert got["Table"]["moved"] == pytest.approx(up, abs=0.01)
    assert got["Table"]["turned"] < 0.5
    assert not any("wrapping" in n or "overlapped" in n for n in out["notes"])


@engine
def test_locked_hidden_empty_and_the_scale_figure(env):
    _win, vp, bridge = env
    base = block("Base", (0, 0, 2), (2, 2, 1))
    base.locked = True
    crate = block("Crate", (0.5, 0.5, 4), (1, 1, 1))
    away = block("Away", (0.5, 0.5, 3), (1, 1, 0.5))
    away.hidden = True
    line = Group(name="Line")
    line.mesh.add_edge(V(0, 0, 0), V(1, 0, 0))
    put(vp, base, crate, away, line)
    out = _ok(bridge, "simulate_physics",
              {"names": ["Base", "Crate", "Away", "Line"]})
    assert list(by_name(out)) == ["Crate"]
    assert out["objects"][0]["position"][2] == pytest.approx(3.5, abs=0.01)
    said = " ".join(out["notes"])
    for word in ("'Base'", "locked", "'Away'", "hidden", "'Line'", "no faces"):
        assert word in said
    for name in ("Base", "Away", "Line"):
        assert "nothing to let go" in _err(bridge, "simulate_physics",
                                           {"names": [name]})
    figure = next((g for g in vp.scene.groups if is_scale_figure(g)), None)
    if figure is not None:
        assert "scale" in _err(bridge, "simulate_physics",
                               {"ids": [figure.uid]})


@engine
def test_too_many_and_too_long_are_cut_and_said(env, monkeypatch):
    from views import settle
    _win, vp, bridge = env
    put(vp, *(block(f"C{i}", (2 * i, 0, 1), (1, 1, 1)) for i in range(5)))
    names = [f"C{i}" for i in range(5)]
    monkeypatch.setattr(settle, "MAX_OBJECTS", 3)
    out = _ok(bridge, "simulate_physics", {"names": names, "seconds": 99})
    assert len(out["objects"]) == 3
    assert "cut to 30" in out["notes"][0] and "'C3', 'C4'" in out["notes"][1]
    monkeypatch.setattr(settle, "MAX_OBJECTS", 300)
    clock = iter(np.arange(0, 1e6, 1.0))
    monkeypatch.setattr(settle.time, "perf_counter", lambda: next(clock))
    out = _ok(bridge, "simulate_physics", {"names": names})
    assert "cut short" in out["notes"][-1] and out["seconds"] < 0.5


@engine
def test_what_cannot_be_asked(env):
    _win, vp, bridge = env
    vp.scene.clear_selection()
    assert "nothing to simulate" in _err(bridge, "simulate_physics")
    inner = block("Inner", (0, 0, 0), (1, 1, 1))
    inner.xform = QMatrix4x4()
    outer = Group(name="Outer")
    outer.adopt([inner])
    put(vp, outer)
    assert "top-level" in _err(bridge, "simulate_physics", {"names": ["Inner"]})
    assert "Nobody" in _err(bridge, "simulate_physics", {"names": ["Nobody"]})
    for bad in ({"seconds": 0}, {"seconds": math.inf}, {"density": -1},
                {"ground": math.nan}):
        assert "ValueError" in _err(bridge, "simulate_physics",
                                    {"names": ["Outer"], **bad})


def test_without_the_engine_it_says_where_to_turn_it_on(env, monkeypatch):
    win, vp, bridge = env
    put(vp, block("Crate", (0, 0, 3), (1, 1, 1)))
    before = state(win, vp)
    monkeypatch.setattr(_native, "native", None)
    said = _err(bridge, "simulate_physics", {"names": ["Crate"],
                                             "apply": True})
    assert "Rust engine" in said and "Preferences" in said
    assert state(win, vp) == before


# ---- the MCP door -----------------------------------------------------------------------------
def test_the_tool_as_a_client_sees_it():
    tool = next(t for t in _mcp_module().TOOLS
                if t["name"] == "simulate_physics")
    assert tool["annotations"] == {"readOnlyHint": False,
                                   "destructiveHint": False,
                                   "openWorldHint": False}
    for words in ("NOT a structural calculation", "convex", "pushed apart"):
        assert words in tool["description"]
    assert tool["inputSchema"]["required"] == ["document_id"]


@engine
def test_over_mcp(env):
    _win, vp, bridge = env
    put(vp, block("Crate", (0, 0, 3), (1, 1, 1)))
    reply = _mcp_call(bridge, "simulate_physics", {"names": ["Crate"]})
    assert not reply.get("isError") and '"stable": false' in \
        reply["content"][0]["text"]


@engine
def test_the_recipe_works_as_taught(env):
    _win, vp, bridge = env
    put(vp, block("Floor", (-1, -1, 0), (2, 2, 1)))
    out = _ok(bridge, "run_python", {"code": (
        "from views.extension_api import ExtensionApp\n"
        "app = ExtensionApp(viewport.window(), 'ai')\n"
        "assert app.physics_available\n"
        "w = app.physics_world()\n"
        "b = w.add_box((0.2, 0.2, 0.2), (0, 0, 2))\n"
        "for _ in range(90): w.step(1/60)\n"
        "print(round(b.position[2], 1))")})
    assert out["error"] is None and out["stdout"].strip() == "1.1"
    assert not out["changed"]
