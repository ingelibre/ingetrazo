# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Delete what is under the cursor: hover an edge or a face (the blue
highlight) and press Delete — no click needed. A selection still wins;
the hover grows like a click would (a whole drawn curve, a whole smooth
surface), and it is one undoable step."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D

from core.history import History
from core.image_plane import ImagePlane
from core.scene import Scene
from tests.test_fuzz_engine import V, _draw_rect
from tools.select import SelectTool, delete_selection_or_hover


class _StubViewport:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self._hover_entity = None

    def set_hover(self, entity):
        self._hover_entity = entity

    def update(self):
        pass


def _square():
    scene = Scene()
    vp = _StubViewport(scene)
    _draw_rect(scene, vp.history, [V(0, 0), V(4, 0), V(4, 4), V(0, 4)], [])
    return scene, vp


def test_delete_erases_the_hovered_face_without_a_click():
    scene, vp = _square()
    face = scene.mesh.faces[0]
    n_edges = len(scene.mesh.edges)
    vp._hover_entity = face
    assert SelectTool().on_key(vp, Qt.Key_Delete, Qt.NoModifier) is True
    assert face not in scene.mesh.faces
    assert len(scene.mesh.edges) == n_edges          # the face alone goes
    assert vp._hover_entity is None                  # no dangling highlight
    vp.history.undo()                                # one step
    assert len(scene.mesh.faces) == 1


def test_delete_erases_the_hovered_edge_and_its_face():
    scene, vp = _square()
    edge = scene.mesh.edges[0]
    vp._hover_entity = edge
    assert delete_selection_or_hover(vp) is True
    assert edge not in scene.mesh.edges
    assert scene.mesh.faces == []                    # the face follows


def test_a_selection_wins_over_the_hover():
    scene, vp = _square()
    face = scene.mesh.faces[0]
    edge = scene.mesh.edges[0]
    scene.selection.add(face)
    vp._hover_entity = edge                          # cursor elsewhere
    assert delete_selection_or_hover(vp) is True
    assert face not in scene.mesh.faces
    assert edge in scene.mesh.edges                  # hover untouched


def test_nothing_hovered_nothing_selected_is_a_no_op():
    scene, vp = _square()
    assert delete_selection_or_hover(vp) is False
    assert len(scene.mesh.faces) == 1
    assert SelectTool().on_key(vp, Qt.Key_Delete, Qt.NoModifier) is True


def test_backspace_never_erases_the_hover():
    # Correcting a typed value, one Backspace too many falls through to
    # the Select tool: it must not take the face under the cursor.
    scene, vp = _square()
    face = scene.mesh.faces[0]
    vp._hover_entity = face
    assert SelectTool().on_key(vp, Qt.Key_Backspace, Qt.NoModifier) is True
    assert face in scene.mesh.faces
    assert vp._hover_entity is face


def test_backspace_still_erases_the_selection():
    scene, vp = _square()
    face = scene.mesh.faces[0]
    scene.selection.add(face)
    assert SelectTool().on_key(vp, Qt.Key_Backspace, Qt.NoModifier) is True
    assert face not in scene.mesh.faces


def test_other_tools_wait_while_an_operation_holds_geometry():
    from views.viewport import Viewport

    class _Idle:
        pass

    class _Pushing:
        dragging = True

    class _Offsetting:
        base_face = object()

    assert Viewport._tool_busy_for_delete(_Idle()) is False
    assert Viewport._tool_busy_for_delete(_Pushing()) is True
    assert Viewport._tool_busy_for_delete(_Offsetting()) is True


def _image(scene):
    image = ImagePlane("scan.png", V(10, 0), V(4, 0), V(0, 3))
    scene.image_planes.append(image)
    return image


class _HoverViewport(_StubViewport):
    """Bare picture under the cursor: every other pick misses."""

    def __init__(self, scene, image):
        super().__init__(scene)
        self.pick_group = self.pick_edge = self.pick_face = self._miss
        self.pick_dimension = self.pick_geopath = self._miss
        self.pick_image_plane = lambda x, y: image

    def _miss(self, *args):
        return None


def test_hovering_an_image_does_not_arm_delete():
    # A picture is not marked under the cursor, so nothing says Delete
    # would take it: only a selected image goes.
    scene, _ = _square()
    image = _image(scene)
    vp = _HoverViewport(scene, image)
    SelectTool().on_hover(SimpleNamespace(viewport=vp, world=None,
                                          screen=QVector3D()))
    assert vp._hover_entity is None
    assert SelectTool().on_key(vp, Qt.Key_Delete, Qt.NoModifier) is True
    assert scene.image_planes == [image]


def test_delete_erases_a_selected_image_and_undo_redo_restore_it():
    scene, vp = _square()
    first, image, last = _image(scene), _image(scene), _image(scene)
    scene.selection.add(image)
    assert SelectTool().on_key(vp, Qt.Key_Delete, Qt.NoModifier) is True
    assert scene.image_planes == [first, last]
    assert image not in scene.selection
    vp.history.undo()
    assert scene.image_planes == [first, image, last]     # same stacking
    vp.history.redo()
    assert scene.image_planes == [first, last]


def test_delete_takes_an_image_and_geometry_in_one_undo_step():
    scene, vp = _square()
    image = _image(scene)
    face = scene.mesh.faces[0]
    scene.selection.update([face, image])
    assert delete_selection_or_hover(vp) is True
    assert scene.image_planes == [] and scene.mesh.faces == []
    vp.history.undo()                                # one step
    assert scene.image_planes == [image]
    assert len(scene.mesh.faces) == 1


def test_delete_erases_a_selected_locked_image():
    # A click skips a locked picture, but a right-click selects it and its
    # menu offers Delete: the key does the same.
    scene, vp = _square()
    image = _image(scene)
    image.locked = True
    scene.selection.add(image)
    assert SelectTool().on_key(vp, Qt.Key_Backspace, Qt.NoModifier) is True
    assert scene.image_planes == []
