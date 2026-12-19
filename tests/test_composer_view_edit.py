# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Editing a frame's view in place (the usual convention for sheets:
double-click the viewport, then pan / orbit / zoom; Zoom Extents recentres the model)."""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QVector3D

from core.composition import MarcoVista, apply_frame_camera


class _Cam:
    def __init__(self):
        self.fov_deg = 45.0
        self.perspective = True
        self.distance = 7.0
        self.aspect = 1.6
        self.yaw = 0.0
        self.pitch = 0.0
        self.up = QVector3D(0, 0, 1)
        self.target = QVector3D(0, 0, 0)

    def set_view(self, key):
        self.yaw, self.pitch = {"front": (math.radians(-90.0), 0.0),
                                "top": (math.radians(-90.0),
                                        math.radians(89.0))}[key]


class _Scene:
    def bounds(self):
        return QVector3D(0, 0, 0), QVector3D(4, 4, 2)


def test_frame_camera_overrides_apply_after_the_view():
    cam = _Cam()
    f = MarcoVista(view_key="std:front", scale_n=100.0,
                   cam_target=[1.0, 2.0, 3.0], cam_yaw=0.3, cam_pitch=0.2)
    apply_frame_camera(cam, f, saved_view=None, scene=_Scene())
    assert (cam.target.x(), cam.target.y(), cam.target.z()) == (1, 2, 3)
    assert (cam.yaw, cam.pitch) == (0.3, 0.2)
    # Orbiting off a plan view: Z is up again (the plan swapped it to +Y).
    cam = _Cam()
    f = MarcoVista(view_key="std:top", scale_n=100.0, cam_pitch=0.5)
    apply_frame_camera(cam, f, saved_view=None, scene=_Scene())
    assert cam.pitch == 0.5 and cam.up.z() == 1.0
    cam = _Cam()
    apply_frame_camera(cam, MarcoVista(view_key="std:top"), scene=_Scene())
    assert cam.up.y() == 1.0                      # untouched plan keeps +Y


def _composer_with_model(monkeypatch):
    from views.composer import ComposerWindow, FrameItem
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    win = MainWindow()
    scene = win.viewport.scene
    scene.mesh.add_face([QVector3D(-2, -2, 0), QVector3D(2, -2, 0),
                         QVector3D(2, 2, 0), QVector3D(-2, 2, 0)])
    scene.mesh.add_face([QVector3D(-2, -2, 0), QVector3D(2, -2, 0),
                         QVector3D(2, -2, 3), QVector3D(-2, -2, 3)])
    scene.version += 1
    comp = ComposerWindow(win)
    comp.show()
    frame = comp.comp.frames[0]
    frame.view_key = "std:front"
    frame.scale_n = 100.0
    frame.w_mm, frame.h_mm = 200.0, 100.0
    comp._rebuild_canvas()
    item = next(it for it in comp.canvas.items() if isinstance(it, FrameItem))
    return win, comp, item


def test_pan_moves_the_drawing_with_the_mouse(monkeypatch):
    win, comp, item = _composer_with_model(monkeypatch)
    try:
        frame = item.model
        origin = [(0.0, 0.0, 0.0)]
        (x0, y0), = comp._frame_world_to_page(frame, origin)
        comp.begin_view_edit(item)
        assert comp.view_edit_item is item
        before = comp._view_state(frame)
        comp.pan_view(item, 10.0, -5.0)         # drag right 10 mm, up 5 mm
        (x1, y1), = comp._frame_world_to_page(frame, origin)
        assert x1 - x0 == pytest.approx(10.0, abs=1e-6)
        assert y1 - y0 == pytest.approx(-5.0, abs=1e-6)
        assert frame.cam_target is not None
        # The gesture is one undo step.
        comp._commit_view_edit(item, before)
        comp.history.undo()
        assert frame.cam_target is None
        (x2, y2), = comp._frame_world_to_page(frame, origin)
        assert (x2, y2) == pytest.approx((x0, y0), abs=1e-6)
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def test_zoom_keeps_the_point_under_the_cursor(monkeypatch):
    win, comp, item = _composer_with_model(monkeypatch)
    try:
        frame = item.model
        corner = [(2.0, -2.0, 0.0)]
        (cx, cy), = comp._frame_world_to_page(frame, corner)
        comp.zoom_view(item, 2.0, at_mm=(cx, cy))
        assert frame.scale_n == pytest.approx(50.0)
        (cx2, cy2), = comp._frame_world_to_page(frame, corner)
        assert (cx2, cy2) == pytest.approx((cx, cy), abs=1e-6)
        # A Front stays a Front (#82): orbit only turns the free views.
        comp.orbit_view(item, 0.4, 0.2)
        assert frame.cam_yaw is None and frame.cam_pitch is None
        frame.view_key = "std:iso"
        comp.orbit_view(item, 0.4, 0.2)
        assert frame.cam_yaw == pytest.approx(math.radians(-45.0) + 0.4)
        assert frame.cam_pitch == pytest.approx(math.radians(30.0) + 0.2)
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def test_zoom_extents_fits_the_whole_model_in_the_frame(monkeypatch):
    win, comp, item = _composer_with_model(monkeypatch)
    try:
        frame = item.model
        frame.scale_n = 5.0                           # way too close
        frame.cam_target = [30.0, 0.0, 0.0]           # and off to the side
        comp.zoom_extents(item)
        assert frame.scale_n in (20.0, 25.0, 50.0)    # a common scale
        lo, hi = win.viewport.scene.bounds()
        corners = [(x, y, z) for x in (lo.x(), hi.x())
                   for y in (lo.y(), hi.y()) for z in (lo.z(), hi.z())]
        for px, py in comp._frame_world_to_page(frame, corners):
            assert frame.x_mm <= px <= frame.x_mm + frame.w_mm
            assert frame.y_mm <= py <= frame.y_mm + frame.h_mm
        comp.end_view_edit()
        assert comp.view_edit_item is None
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def test_view_edits_travel_in_the_document(tmp_path):
    from core.composition import Composicion
    c = Composicion()
    f = MarcoVista(cam_target=[1.0, 2.0, 3.0], cam_yaw=0.1, scale_n=75.0)
    c.frames.append(f)
    back = Composicion.from_dict(c.to_dict())
    g = back.frames[-1]
    assert list(g.cam_target) == [1.0, 2.0, 3.0]
    assert g.cam_yaw == 0.1 and g.cam_pitch is None and g.scale_n == 75.0


def test_view_edit_survives_a_canvas_rebuild(monkeypatch):
    """Editing a frame's view, then anything that rebuilds the canvas
    (paste, duplicate, undo…), then double-clicking another frame: the
    old edit item is dead C++ — ending it must not touch it (Marco,
    2026-09-03: three 'Internal C++ object (FrameItem) already deleted')."""
    from core.composition import AddItemCommand, MarcoVista
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    win = MainWindow()
    comp = ComposerWindow(win)
    try:
        a = MarcoVista(x_mm=10.0, y_mm=10.0, w_mm=60.0, h_mm=40.0, uid="a")
        b = MarcoVista(x_mm=90.0, y_mm=10.0, w_mm=60.0, h_mm=40.0, uid="b")
        comp.history.execute(AddItemCommand(comp.comp, a))
        comp.history.execute(AddItemCommand(comp.comp, b))
        comp._rebuild_canvas()
        comp.begin_view_edit(comp._item_for(a))
        assert comp.view_edit_item is not None
        comp._rebuild_canvas()                      # kills every item
        assert comp.view_edit_item is None
        comp.begin_view_edit(comp._item_for(b))     # used to raise here
        assert comp.view_edit_item is comp._item_for(b)
        comp.end_view_edit()
        assert comp.view_edit_item is None
        # a dead item reaching end_view_edit directly is tolerated too
        dead = comp._item_for(a)
        comp.begin_view_edit(dead)
        comp._rebuild_canvas()
        comp._view_edit = dead
        comp.end_view_edit()
        assert comp.view_edit_item is None
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def test_the_view_edit_survives_each_zoom_and_pan_commit(monkeypatch):
    """Every wheel notch and every drag commits (one undo step, canvas
    rebuilt); the edit mode must carry over to the frame's new item, or the
    second scroll needs another double-click (Marco, 2026-09-07)."""
    win, comp, item = _composer_with_model(monkeypatch)
    try:
        frame = item.model
        comp.begin_view_edit(item)
        assert comp.view_edit_item is item
        cx = frame.x_mm + frame.w_mm / 2
        cy = frame.y_mm + frame.h_mm / 2
        comp.zoom_view_gesture(comp.view_edit_item, 1.1, (cx, cy))
        assert comp.view_edit_item is not None          # still editing…
        assert comp.view_edit_item.model is frame       # …the same frame
        assert comp.view_edit_item.isSelected()
        comp.zoom_view_gesture(comp.view_edit_item, 1.1, (cx, cy))
        assert comp.view_edit_item is not None          # and a second time
        s1 = frame.scale_n
        # a pan gesture commits the same way
        from PySide6.QtCore import QPointF
        it = comp.view_edit_item
        comp.start_view_drag(it, QPointF(cx, cy), QPointF(100, 100), mode="pan")
        comp.move_view_drag(QPointF(cx + 5, cy), QPointF(110, 100))
        comp.finish_view_drag()
        assert comp.view_edit_item is not None and comp.view_edit_item.model is frame
        assert frame.scale_n == s1
        comp.end_view_edit()
        assert comp.view_edit_item is None
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


@pytest.mark.parametrize("perspective", [False, True])
def test_wheel_edit_survives_scene_version_refresh(monkeypatch, perspective):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from core.composition import AddItemCommand

    win, comp, item = _composer_with_model(monkeypatch)
    try:
        frame = item.model
        frame.perspective = perspective
        frame.cam_distance = 12.0 if perspective else None
        frame.x_mm, frame.y_mm = 15.0, 20.0
        frame.w_mm, frame.h_mm = 105.0, 75.0
        other = MarcoVista(x_mm=132.0, y_mm=20.0, w_mm=65.0, h_mm=75.0)
        view = comp._view
        viewport = view.viewport()
        QApplication.processEvents()

        comp.history.execute(AddItemCommand(comp.comp, other))
        QApplication.processEvents()
        win._composer = comp
        win.viewport.sceneVersionChanged.emit(win.viewport.scene.version)

        def point(model):
            return view.mapFromScene(comp._item_for(model).sceneBoundingRect().center())

        def wheel(pos, delta, modifiers=Qt.NoModifier):
            event = QWheelEvent(QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
                                QPoint(), QPoint(0, delta), Qt.NoButton,
                                modifiers, Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(viewport, event)
            # Offscreen GL does not announce a painted scene version.
            win.viewport.sceneVersionChanged.emit(win.viewport.scene.version)
            QApplication.processEvents()

        pos = point(frame)
        assert viewport.rect().contains(pos)
        QTest.mouseDClick(viewport, Qt.LeftButton, pos=pos)
        assert comp.view_edit_item.model is frame
        initial = frame.cam_distance if perspective else frame.scale_n
        other_before = comp._view_state(other)
        for delta in (120, 120, -120):
            wheel(pos, delta)
            assert comp.view_edit_item is comp._item_for(frame)
            assert comp.view_edit_item is not None
            zoom = frame.cam_distance if perspective else frame.scale_n
            assert zoom == pytest.approx(initial / (1.1 ** (delta / 120)),
                                         abs=0.001)
            initial = zoom

        outside = point(other)
        assert viewport.rect().contains(outside)
        view_before = comp._view_state(frame)
        page_scale = view.transform().m11()
        wheel(outside, 120)             # the wheel zooms the sheet (#83)
        assert view.transform().m11() > page_scale
        assert comp.view_edit_item is comp._item_for(frame)
        assert comp._view_state(frame) == view_before
        assert comp._view_state(other) == other_before

        pos = point(frame)
        QTest.mousePress(viewport, Qt.LeftButton, pos=pos)
        QTest.mouseMove(viewport, pos + QPoint(16, 4))
        QTest.mouseRelease(viewport, Qt.LeftButton, pos=pos + QPoint(16, 4))
        assert comp.view_edit_item is comp._item_for(frame)
        view_after = comp._view_state(frame)
        assert view_after["cam_target"] != view_before["cam_target"]
        QTest.keyClick(viewport, Qt.Key_Escape)
        assert comp.view_edit_item is None
        assert comp._view_state(frame) == view_after
        assert comp._view_state(other) == other_before
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def test_picking_another_view_source_drops_the_frame_camera_edits(monkeypatch):
    """Marco, 2026-09-08: «la escena 1 como que no me actualiza la vista» —
    a frame orbited in place keeps cam_yaw/cam_pitch/cam_target, and those
    override whatever scene is picked next, so the picture never changed.
    Picking a new source now starts from that source's own camera."""
    from PySide6.QtWidgets import QWidget
    from core.saved_views import SavedView
    from tests.test_composer_canvas import _FakeViewport
    from views.composer import ComposerWindow, FrameItem
    host = QWidget()
    host.viewport = _FakeViewport()
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    composer = ComposerWindow(host)
    frame = composer.comp.frames[0]
    frame.view_key = "std:front"
    frame.cam_yaw, frame.cam_pitch, frame.cam_target = -1.4, 0.5, [2.0, 0.2, 2.0]
    sv = SavedView(name="Escena 1")
    host.viewport.scene.saved_views.append(sv)
    composer._rebuild_canvas()
    item = next(i for i in composer.canvas.items()
                if isinstance(i, FrameItem) and i.model is frame)
    item.setSelected(True)
    composer.on_selection_changed()
    composer.view_combo.setCurrentIndex(
        composer.view_combo.findData("scene:Escena 1"))
    assert frame.view_key == "scene:Escena 1"
    assert (frame.cam_yaw, frame.cam_pitch, frame.cam_target) == (None, None, None)
    # an unrelated edit (the width) keeps a manual camera
    frame.cam_yaw = 0.3
    composer.fw_spin.setValue(frame.w_mm + 10.0)
    assert frame.cam_yaw == 0.3


def test_a_fixed_view_pans_where_a_free_one_orbits(monkeypatch):
    """#82/#83 (@pacaeiro): in a Top or a Front the middle button and
    Ctrl+drag pan — its properties name the orientation; Isometric, scenes
    and perspectives still orbit."""
    win, comp, item = _composer_with_model(monkeypatch)
    try:
        assert comp.view_is_fixed(item)                   # std:front
        item.model.view_key = "std:iso"
        assert not comp.view_is_fixed(item)
        item.model.view_key = "std:top"
        item.model.perspective = True
        assert not comp.view_is_fixed(item)
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()
