# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An STL holds what the view shows: a hidden group inside another group, or
one on a hidden tag, was exported (and printed) along with the rest."""
from __future__ import annotations

import pytest

from core.group import Group
from core.layers import Layer
from core.scene import Scene
from formats import stl
from tests.test_hinges import slab


def _scene(instance):
    a, b = slab(instance=instance), slab(at=(2, 0, 0), instance=instance)
    box = Group(name="box")
    box.adopt([a, b])
    scene = Scene()
    scene.groups.append(box)
    return scene, box, b


@pytest.mark.parametrize("instance", [False, True])
@pytest.mark.parametrize("selected", [False, True])
def test_a_hidden_part_stays_out(instance, selected):
    scene, box, b = _scene(instance)
    scene.selection.add(box)

    def count():
        return len(list(stl.iter_triangles(scene, selected)))
    assert count() == 24
    b.hidden = True
    assert count() == 12
    b.hidden = False
    scene.layers.append(Layer("Furniture", visible=False))
    b.layer = "Furniture"
    assert count() == 12
