# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A note or a name of 255 characters or more is cut in the .skp, instead
of failing the whole export (openskp's string writer refuses it)."""
from __future__ import annotations

import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D as V

from core.group import Group, copy_group
from core.layers import Layer, assign_layer
from core.scene import Scene
from core.textlabel import TextLabel
from formats import skp, skp_out
from tests.test_cut_opening_1272 import _wall

LONG = "Ñandú 😀 " * 40                    # surrogate pairs at the cut too


def _scene(name="W", component=False):
    scene = Scene()
    g = Group(name=name)
    _wall(g.mesh)
    if component:
        g.xform = QMatrix4x4()
    scene.groups.append(g)
    return scene, g


def _back(scene, tmp_path):
    path = tmp_path / "a.skp"
    skp_out.save_skp(scene, path)
    out = Scene()
    skp.load_skp(out, path)
    return out


@pytest.mark.parametrize("component", [False, True])
def test_names(tmp_path, component):
    scene, g = _scene(LONG, component)
    if component:
        g.definition = LONG
        scene.groups.append(copy_group(g, V(5, 0, 0)))
    child = Group(name=LONG)
    _wall(child.mesh)
    g.adopt([child])
    g.component = component
    out = _back(scene, tmp_path)
    assert len(out.groups) == len(scene.groups)
    assert all(LONG.startswith(x.name.rstrip("…")) and len(x.name) > 150
               for x in (*out.groups, *out.groups[0].children))


def test_a_note(tmp_path):
    scene, _g = _scene()
    scene.text_labels.append(TextLabel(anchor=V(0, 0, 0), offset=V(1, 1, 1),
                                       text=LONG))
    label, = _back(scene, tmp_path).text_labels
    assert label.text.endswith("…") and len(label.text) > 150


def test_layers_and_materials_with_one_beginning_stay_apart(tmp_path):
    scene, g = _scene()
    for i, f in enumerate(g.mesh.faces[:3]):
        name = LONG + str(i)
        scene.layers.append(Layer(name))
        assign_layer(f, name)
        f.attrs.update(mat=name, color=(i / 4.0, 0.0, 0.0))
    faces = _back(scene, tmp_path).groups[0].mesh.faces
    painted = [f.attrs for f in faces if f.attrs.get("mat") and
               f.attrs["mat"].startswith("Ñandú")]
    assert len({a["mat"] for a in painted}) == 3
    assert len({a["layer"] for a in painted}) == 3
