# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Rings pushed up inside a frame (#1853, @jftabellano-hub).

A 6 × 4 frame with a 0.15 border, a line across its middle and, in each
half, a rectangle offset 0.10 — a flat panel inside a ring — drawn with the
real tools. Two faults, in both engines:

- with the frame pushed up first, every ring was refused («would break the
  solid»): the flat rings and panels closing the frame's opening already
  left an odd edge all round it, and a ring pushed up only moved how many;
- pushing the two rings left a lid over each panel at the rings' height:
  the panel at the bottom of the open well counted as one crossing, so the
  plane rebuild read material under the well and capped it."""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

from core.edits import build_add_edge, build_add_edges
from core.history import (AddFaceCommand, History, RebuildPlaneFacesCommand,
                          TagCurveCommand)
from core.scene import Scene
from tools.circle import busy_plane
from tools.pushpull import PushPullTool

_app = QApplication.instance() or QApplication([])


class VP:
    def __init__(s, scene):
        s.scene = scene
        s.history = History(scene)
        s.msgs = []

    def update(s): pass
    def set_hover(s, *a): pass
    def set_suppressed_faces(s, *a): pass

    def flash_status(s, text, *a, **k):
        s.msgs.append(text)


W, D, MB, O = 6.0, 4.0, 0.15, 0.10


def caso(franjas=2, inferior_primero=False, sin_marco=False, d=0.1, circulos=False):
    scene = Scene()
    vp = VP(scene)

    def horiz():
        return sorted((round(f.centroid().z(), 3), round(f.area(), 3), len(f.holes))
                      for f in scene.mesh.faces if abs(f.normal().z()) > .99)

    def rect(x0, y0, w, h):
        p = [V(x0, y0, 0), V(x0 + w, y0, 0), V(x0 + w, y0 + h, 0), V(x0, y0 + h, 0)]
        vp.history.execute(build_add_edges(scene, [(p[i], p[(i + 1) % 4]) for i in range(4)],
                                           detect_faces=False, extra=[AddFaceCommand(list(p))],
                                           plane_rebuild=True))

    def circle(cx, cy, r, n=24):
        pts = [V(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n), 0)
               for i in range(n)]
        segs = [(pts[i], pts[(i + 1) % n]) for i in range(n)]
        plane = busy_plane(scene, pts)
        extra = [TagCurveCommand(list(pts), closed=True, polygon=False)]
        if plane is not None:
            extra.append(RebuildPlaneFacesCommand(*plane))
        vp.history.execute(build_add_edges(scene, segs, detect_faces=True, extra=extra))

    def push(face, dist):
        t = PushPullTool()
        t.base_face = face
        t.dragging = True
        t._group = None
        tg = t._target_scene(scene)
        t._anchor = face.centroid()
        t._normal = face.normal()
        t._attached, t._prism_cap = t._classify_base(tg)
        t._cap_positions = t._cap_loop_positions(face)
        t._keep_base = False
        t._compute_inward_limit(tg)
        t.extrusion = dist if face.normal().z() > 0 else -dist
        t._clamp_extrusion()
        n0 = len(vp.msgs)
        t._commit(vp)
        return any("refused" in m for m in vp.msgs[n0:])

    rect(0, 0, W, D)
    rect(MB, MB, W - 2 * MB, D - 2 * MB)
    h = (D - 2 * MB) / franjas
    for k in range(1, franjas):
        vp.history.execute(build_add_edge(scene, V(MB, MB + k * h, 0), V(W - MB, MB + k * h, 0),
                                          detect_faces=True))
    orden = list(range(franjas))
    if not inferior_primero:
        orden.reverse()
    for k in orden:
        y = MB + k * h
        if circulos:
            circle(W / 2, y + h / 2, h / 2 - O)
        else:
            rect(MB + O, y + O, W - 2 * MB - 2 * O, h - 2 * O)
    antes = horiz()
    r = {"antes": antes}
    marco = [f for f in scene.mesh.faces if abs(f.area() - W * D) < 1e-3 and len(f.holes) == 1]
    r["marco"] = bool(marco)
    negados = 0
    if marco and not sin_marco:
        negados += push(marco[0], 0.2)
    def anillo(k):
        # Buscado de nuevo antes de cada empuje: el anterior reconstruye
        # el plano y cambia las caras.
        y0 = MB + k * h
        for f in scene.mesh.faces:
            c = f.centroid()
            if (abs(f.normal().z()) > .99 and len(f.holes) == 1 and abs(c.z()) < 1e-6
                    and f.area() < W * D - 1e-3 and y0 < c.y() < y0 + h):
                return f
    r["anillos"] = sum(1 for k in range(franjas) if anillo(k) is not None)
    for k in orden:
        f = anillo(k)
        if f is None:
            negados += 1
            continue
        negados += push(f, d)
    final = horiz()
    r["negados"] = negados
    # «Tapas»: una cara sin agujeros por encima de z=0 con el área de un panel.
    paneles = {a for z, a, hs in antes if hs == 0}
    r["tapas"] = sum(1 for z, a, hs in final if z > 1e-6 and hs == 0 and a in paneles)
    r["final"] = final
    n = len(vp.history.undo_stack)
    for _ in range(n):
        vp.history.undo()
    r["deshacer_todo_vacio"] = len(scene.mesh.faces) == 0
    for _ in range(n):
        vp.history.redo()
    r["rehacer_igual"] = horiz() == final
    return r




@pytest.mark.parametrize("kw", [
    {},                                  # the report: frame first, rings +0.10
    {"inferior_primero": True},
    {"franjas": 3},
    {"circulos": True},
], ids=["frame-first", "lower-first", "three-strips", "circles"])
def test_rings_push_inside_a_raised_frame(kw):
    r = caso(**kw)
    assert r["marco"]
    assert r["negados"] == 0
    assert r["tapas"] == 0
    assert r["deshacer_todo_vacio"] and r["rehacer_igual"]
    rings = [hs for z, a, hs in r["final"] if abs(z - 0.1) < 1e-6]
    assert len(rings) == r["anillos"] and all(h == 1 for h in rings)


def test_rings_pushed_on_a_flat_frame_leave_no_lids():
    r = caso(sin_marco=True)
    assert r["negados"] == 0
    assert r["tapas"] == 0
    # the panels stay flat at the bottom of their wells
    assert sum(1 for z, a, hs in r["final"] if z == 0.0 and hs == 0) == 2


@pytest.mark.parametrize("d", [0.2, 0.3], ids=["level-with-frame", "above-frame"])
def test_a_ring_pushed_up_to_or_past_the_frame_reaches_the_height(d):
    """Level with the frame's top, the ring's outline sits in the top's
    opening: it was taken for a far face to punch through, lost its top and
    the walls of its well, and stopped at 0.197."""
    r = caso(d=d)
    assert r["negados"] == 0 and r["tapas"] == 0
    rings = [z for z, a, hs in r["final"] if hs == 1 and a < 23]
    assert rings == [d, d]
    assert r["deshacer_todo_vacio"] and r["rehacer_igual"]
