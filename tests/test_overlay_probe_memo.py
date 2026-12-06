# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Whether a prototype can have glass is asked of its faces once, not on
every edit (06-12: ~0.7 s an edit beside a model of 33 746 placements,
re-walking the faces of every prototype). The answer is kept on the mesh
while nothing says it changed — and a face, a material or a container
made see-through, or that undone, must still reach the picture. Needs a
GL context; skipped where there is none."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V
from PySide6.QtWidgets import QApplication

import views.viewport.instancing as inst_mod

_app = QApplication.instance() or QApplication([])


def _box_proto():
    from core.mesh import Mesh
    m = Mesh()
    p = [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0),
         V(0, 0, 1), V(1, 0, 1), V(1, 1, 1), V(0, 1, 1)]
    for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                (2, 3, 7, 6), (3, 0, 4, 7)):
        f = m.add_face([p[i] for i in idx])
        f.attrs["color"] = [0.8, 0.7, 0.5]
        f.attrs["mat"] = "Wood"
    return m


@pytest.fixture
def scene_window():
    from core.group import Group
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    _app.processEvents()
    vp = win.viewport
    if getattr(vp, "_gl", None) is None or not vp.isValid():
        win.close()
        pytest.skip("no OpenGL context on this platform")
    vp.scene.guides.clear()
    proto = _box_proto()
    for i in range(6):
        g = Group(proto, name=f"B{i}")
        m = QMatrix4x4()
        m.translate(3.0 * i, 0.0, 0.0)
        g.xform = m
        vp.scene.groups.append(g)
    vp.scene.version += 1
    _app.processEvents()
    try:
        yield win, vp, proto
    finally:
        win._saved_version = vp.scene.version
        win.close()


def _draw(vp):
    vp.scene.bump_view()
    vp.render_image(160, 120, overlays=False)


def _glass(vp):
    """The copies whose glass is drawn: placed one by one (the consolidated
    passes), or instanced from a prototype entry with glass runs."""
    from core.materials import material_sig
    from views.viewport._support import _paint_of
    out = {g.name for g in vp._overlay_placements(vp._placements())}
    if getattr(vp, "_glass_inst_sync", False):
        made = getattr(vp, "_proto_draw", None) or {}
        for g in vp.scene.groups:
            if g.xform is None or not vp._instanced_eligible(g):
                continue
            entry = made.get((id(g.mesh), material_sig(_paint_of(vp, g))))
            if entry is not None and (entry.get("gcol_runs")
                                      or entry.get("gtex_runs")):
                out.add(g.name)
    return out


def test_an_edit_asks_no_face_again_and_glass_still_shows(scene_window,
                                                          monkeypatch):
    from core.history import (MoveGroupCommand, SetFaceOpacityCommand,
                              SetMaterialOpacityCommand)
    from core.materials import Material
    _win, vp, proto = scene_window
    sc = vp.scene
    _draw(vp)
    assert _glass(vp) == set()

    asked = []
    real = inst_mod._faces_may_overlay
    monkeypatch.setattr(inst_mod, "_faces_may_overlay",
                        lambda m, p: asked.append(m) or real(m, p))
    # An edit that touches no prototype: no face is walked again.
    vp.history.execute(MoveGroupCommand(sc.groups[-1], V(0.0, 2.0, 0.0)))
    _draw(vp)
    assert _glass(vp) == set()
    assert asked == []

    # A face of the prototype made see-through: every copy has glass.
    names = {g.name for g in sc.groups if g.name.startswith("B")}
    vp.history.execute(SetFaceOpacityCommand([proto.faces[0]], 0.4))
    _draw(vp)
    assert _glass(vp) == names
    # Undone: none again.
    vp.history.undo()
    _draw(vp)
    assert _glass(vp) == set()

    # The material they wear made see-through.
    sc.materials["Wood"] = Material(name="Wood", color=(0.8, 0.7, 0.5))
    vp.history.execute(SetMaterialOpacityCommand("Wood", 0.3))
    _draw(vp)
    assert _glass(vp) == names
    vp.history.undo()
    _draw(vp)
    assert _glass(vp) == set()


def test_a_copy_painted_see_through_has_glass_its_siblings_not(scene_window):
    """The answer is the prototype's in ONE container paint: a copy painted
    translucent is a variant of its own."""
    from core.history import SetGroupMaterialCommand
    _win, vp, proto = scene_window
    for f in proto.faces:          # default faces take the container's paint
        f.attrs.clear()
    proto._attrs_dirty = True
    sc = vp.scene
    _draw(vp)
    assert _glass(vp) == set()
    vp.history.execute(SetGroupMaterialCommand(
        sc.groups[-2], {"color": [0.1, 0.2, 0.9], "opacity": 0.5}))
    _draw(vp)
    assert _glass(vp) == {sc.groups[-2].name}
    # The plain variant's answer, kept, stays right for the siblings.
    vp.history.execute(SetGroupMaterialCommand(
        sc.groups[-3], {"color": [0.9, 0.2, 0.1]}))
    _draw(vp)
    assert _glass(vp) == {sc.groups[-2].name}
