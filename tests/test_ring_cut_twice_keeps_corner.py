# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#1723: a 200 mm square offset 10 mm inward, then two short lines from an
inner corner to the two outer sides. The 10 × 10 mm corner they close off
must become a face of its own, whichever line comes first.

The first line cuts the ring open from its hole to its rim, so the ring's
outline walks that cut both ways and passes the inner corner twice. The
chord split started the second line from the first of those two places and
dropped the corner.
"""
from __future__ import annotations

import pytest
from PySide6.QtGui import QVector3D as V

from core.edits import build_add_edges
from core.history import AddFaceCommand, CompoundCommand, DeleteFaceCommand, History
from core.scene import Scene
from core.topology import offset_loop

# (inner corner, point on one outer side, point on the other)
CORNERS = {
    "se": (V(.19, .01, 0), V(.19, 0, 0), V(.2, .01, 0)),
    "ne": (V(.19, .19, 0), V(.2, .19, 0), V(.19, .2, 0)),
    "nw": (V(.01, .19, 0), V(.01, .2, 0), V(0, .19, 0)),
    "sw": (V(.01, .01, 0), V(0, .01, 0), V(.01, 0, 0)),
}


def _ring():
    scene = Scene()
    hist = History(scene)
    base = scene.mesh.add_face([V(0, 0, 0), V(.2, 0, 0), V(.2, .2, 0), V(0, .2, 0)])
    outer = [V(p) for p in base.vertices]
    inner = offset_loop(list(outer), V(0, 0, 1), 0.01)
    hist.execute(CompoundCommand([
        DeleteFaceCommand(base),
        AddFaceCommand(outer, auto=False, holes=[list(inner)]),
        AddFaceCommand(list(inner), auto=False)]))
    return scene, hist


@pytest.mark.parametrize("corner", sorted(CORNERS))
@pytest.mark.parametrize("first", [0, 1])
def test_two_lines_from_an_inner_corner_close_off_the_corner(corner, first):
    scene, hist = _ring()
    c, p, q = CORNERS[corner]
    lines = [(c, p), (c, q)]
    if first:
        lines.reverse()
    for a, b in lines:
        assert hist.execute(build_add_edges(scene, [(a, b)])), hist.last_error
    areas = sorted(round(f.net_area() * 1e4, 3) for f in scene.mesh.faces)
    assert areas == [1.0, 75.0, 324.0], areas
    # Nothing left over: every edge of the corner bounds a face.
    loose = [e for e in scene.mesh.edges if not e.faces]
    assert not loose, [(e.a, e.b) for e in loose]
    hist.undo()
    hist.undo()
    areas = sorted(round(f.net_area() * 1e4, 3) for f in scene.mesh.faces)
    assert areas == [76.0, 324.0], areas
