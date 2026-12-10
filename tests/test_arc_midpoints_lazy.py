# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Arc Midpoint snap of a lazy mesh is read from its plan: the same
points, in the same order, as from the built mesh — and the mesh stays
unbuilt (moving anything near a plant of 2 500 meshes built them all)."""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D as V

import core._native as _native
from core import mesh as M
from core.group import Group
from core.scene import Scene
from formats import igz
from views.viewport import Viewport


@pytest.fixture
def lazy(monkeypatch):
    monkeypatch.setattr(igz, "_LARGE_DOCUMENT", 0)
    monkeypatch.setattr(igz, "_BULK_MIN", 1)
    monkeypatch.setattr(_native, "wanted", lambda: True)


def _arcs(m, cid, cx, r, n, sweep):
    pts = [V(cx + r * math.cos(sweep * k / n), r * math.sin(sweep * k / n),
             0.3 * cid) for k in range(n + 1)]
    if sweep >= 2 * math.pi - 1e-9:
        pts[-1] = pts[0]                         # a circle: closed
    for a, b in zip(pts, pts[1:]):
        try:
            m.add_edge(a, b).curve = cid
        except ValueError:
            pass


def test_lazy_arc_midpoints_are_the_built_ones(lazy, tmp_path):
    scene = Scene()
    g = Group(name="Arcos")
    for cid, (cx, r, n, sweep) in enumerate(((0, 1, 8, 1.5), (5, 2, 13, 3.0),
                                             (12, 1, 16, 2 * math.pi),
                                             (20, 3, 5, 0.7))):
        _arcs(g.mesh, 100 + cid, cx, r, n, sweep)
    g.mesh.add_face([V(30, 0, 0), V(31, 0, 0), V(31, 1, 0)])
    scene.groups.append(g)
    path = tmp_path / "arcs.igz"
    igz.save_scene(scene, path)
    opened = Scene()
    igz.load_into(opened, path)
    m = opened.groups[0].mesh
    assert type(m) is M.DeferredMesh
    got = [p.toTuple() for p in Viewport._mesh_arc_midpoints(m)]
    assert type(m) is M.DeferredMesh, "the snap built the mesh"
    _ = m.faces                                  # build it
    want = [p.toTuple() for p in Viewport._mesh_arc_midpoints(m)]
    assert got == want and len(want) == 3        # three open arcs


def _tangent_from(scene, start):
    from types import SimpleNamespace

    from tools.arc import ArcTool
    tool = ArcTool()
    tool.start_point = start
    vp = SimpleNamespace(scene=scene, _placements=lambda: list(scene.groups))
    t = tool._tangent_at_start(vp)
    return None if t is None else tuple(round(c, 6) for c in t.toTuple())


def test_an_arc_goes_on_from_a_lazy_group_without_building_the_rest(lazy, tmp_path):
    """Flujo 0.6.5 on the plaza: the first click of the Arc looked for an
    arc ending there in every group, touching its edges — every mesh of the
    model was built (1.7 s). A group whose stored points are far from the
    click stays unbuilt; the one that holds the arc gives the same tangent
    as built."""
    scene = Scene()
    g = Group(name="Arcos")
    _arcs(g.mesh, 7, 0, 1, 8, 1.5)                # ends at (cos 1.5, sin 1.5)
    far = Group(name="Lejos")
    far.mesh.add_face([V(30, 0, 0), V(31, 0, 0), V(31, 1, 0)])
    scene.groups += [g, far]
    path = tmp_path / "arcs.igz"
    igz.save_scene(scene, path)
    opened = Scene()
    igz.load_into(opened, path)
    mine, other = (x.mesh for x in opened.groups)
    assert type(mine) is M.DeferredMesh and type(other) is M.DeferredMesh
    end = V(math.cos(1.5), math.sin(1.5), 0.3 * 7)
    got = _tangent_from(opened, end)
    assert got is not None
    assert type(other) is M.DeferredMesh, "a group far from the click was built"
    assert _tangent_from(opened, V(5, 5, 5)) is None
    assert type(other) is M.DeferredMesh
    _ = other.faces
    built = Scene()
    igz.load_into(built, path)
    for x in built.groups:
        _ = x.mesh.faces                          # every mesh built
    assert _tangent_from(built, end) == got
