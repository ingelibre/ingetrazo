# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""STL export of the selected objects only (#1873).

A selected component writes its own faces where it stands; faces picked
inside an open component are written where the component puts them, not
at its prototype's origin; with nothing selected there is nothing to
write, and the export dialog says so beside the greyed option (Marco's
test, 13-12: «aparece la opción pero no se deja activar»)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core.group import Group  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import stl  # noqa: E402


def _square(mesh, z=0.0):
    return mesh.add_face([V(0, 0, z), V(1, 0, z), V(1, 1, z), V(0, 1, z)])


def _scene():
    scene = Scene()
    _square(scene.mesh, z=5.0)                   # loose, not selected
    comp = Group(name="C")
    _square(comp.mesh)
    t = QMatrix4x4()
    t.translate(10, 0, 0)
    comp.xform = t
    comp.component = True
    scene.groups.append(comp)
    return scene, comp


def _xs(scene):
    return sorted({round(p.x(), 4) for tri in stl.iter_triangles(
        scene, selection_only=True) for p in tri})


def test_nothing_selected_has_nothing_to_write():
    scene, _comp = _scene()
    assert not stl.has_selection(scene)
    assert _xs(scene) == []


def test_a_selected_component_is_written_where_it_stands():
    scene, comp = _scene()
    scene.selection.add(comp)
    assert stl.has_selection(scene)
    assert _xs(scene) == [10.0, 11.0]


def test_faces_picked_inside_an_open_component_are_placed():
    scene, comp = _scene()
    scene.begin_group_edit(comp)
    face = scene.mesh.faces[0]
    scene.selection.add(face)
    assert stl.has_selection(scene)
    assert _xs(scene) == [10.0, 11.0]            # not 0 and 1
    scene.end_group_edit()
