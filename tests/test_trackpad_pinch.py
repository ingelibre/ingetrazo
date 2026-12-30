# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A trackpad pinch zooms like the wheel (#248).

macOS (and libinput touchpads) deliver the pinch as ZoomNativeGesture
events the viewport did not read: on a Mac trackpad the pinch did
nothing at all (trace of a real session, 20-10: 28 pinch events, every
one dropped)."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])

CENTRE = QPointF(200, 150)


@pytest.fixture
def vp(monkeypatch):
    from views.viewport import interaction
    # Trackpad slides are macOS-only; the tests turn them on everywhere.
    monkeypatch.setattr(interaction, "_TRACKPAD_SLIDES", True)
    from views.viewport import Viewport
    view = Viewport(None)
    view.resize(400, 300)
    return view


def pinch(vp, value, at=CENTRE, local=None):
    """A pinch with the pointer at ``at`` in the viewport. ``local`` is the
    position the event itself reports, when it is not ``at`` (macOS)."""
    local = at if local is None else local
    QApplication.sendEvent(vp, QNativeGestureEvent(
        Qt.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(), 2,
        local, local, vp.mapToGlobal(at), value, QPointF(), 0))


def notch(vp, dy, at=CENTRE):
    QApplication.sendEvent(vp, QWheelEvent(
        at, at, QPoint(), QPoint(0, dy),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))


def test_spreading_the_fingers_zooms_in_and_pinching_zooms_out(vp):
    d0 = vp.camera.distance
    pinch(vp, 0.1)
    assert vp.camera.distance < d0
    d1 = vp.camera.distance
    pinch(vp, -0.1)
    assert vp.camera.distance > d1


def test_a_pinch_of_one_notchs_scale_zooms_one_notch(vp):
    from views.viewport import Viewport
    wheel = Viewport(None)
    wheel.resize(400, 300)
    # Preferences ▸ invert wheel turns the notch around (a pinch is not
    # turned): an earlier test may have left it saved in this session's
    # settings, so the notch here is the plain one.
    wheel._invert_wheel = False
    notch(wheel, 120)
    pinch(vp, 1.0 / 0.9 - 1.0)
    assert vp.camera.distance == pytest.approx(wheel.camera.distance, rel=1e-6)


def test_the_point_under_the_fingers_stays_put(vp):
    at = QPointF(260, 110)
    focus = vp._world_under_cursor(at.x(), at.y())
    assert focus is not None
    d0 = vp.camera.distance
    for _ in range(10):
        pinch(vp, 0.04, at)
    assert vp.camera.distance < d0 * 0.75          # it did zoom
    px = vp._world_to_pixel(focus)
    assert px is not None
    assert px[0] == pytest.approx(at.x(), abs=0.5)
    assert px[1] == pytest.approx(at.y(), abs=0.5)


def test_the_point_under_the_pointer_stays_put_when_the_event_is_window_relative(vp):
    """macOS hands the pinch's position() in the top-level window's
    coordinates: inside the main window it was off by the toolbars and the
    left panel (+36, +104 px in a real session), so the zoom pinned a point
    below and right of the pointer. The screen position is the right one."""
    at = QPointF(160, 90)
    focus = vp._world_under_cursor(at.x(), at.y())
    assert focus is not None
    for _ in range(10):
        pinch(vp, 0.04, at, local=at + QPointF(36, 104))
    px = vp._world_to_pixel(focus)
    assert px is not None
    assert px[0] == pytest.approx(at.x(), abs=0.5)
    assert px[1] == pytest.approx(at.y(), abs=0.5)


def test_many_small_pinch_out_steps_do_not_race_away(vp):
    # A wheel notch backs off at least 5 cm (or 1 % of the model); a pinch
    # arrives as dozens of tiny steps, and each taking that whole floor
    # threw the view a metre back on a gentle pinch from close up.
    # The floor pushes the target back (not the orbit distance), so what
    # is measured is how far the eye ends up from the point it zoomed on.
    vp.camera.distance = 0.5
    focus = vp._world_under_cursor(CENTRE.x(), CENTRE.y())
    assert focus is not None
    r0 = (vp.camera.eye() - focus).length()
    for _ in range(20):
        pinch(vp, -0.01)
    r1 = (vp.camera.eye() - focus).length()
    assert r1 == pytest.approx(r0 / 0.99 ** 20, rel=0.05)


def test_a_trackpad_scroll_backs_out_as_gently_as_it_zooms_in(vp):
    """A Mac trackpad's two-finger scroll is a stream of tiny wheel events
    (here a twentieth of a notch each). Every one took the whole zoom-out
    floor, so scrolling back flung the view away while scrolling forward
    crept in (#1887): out must undo in, step for step."""
    vp._invert_wheel = False
    vp.camera.distance = 0.5
    focus = vp._world_under_cursor(CENTRE.x(), CENTRE.y())
    assert focus is not None
    r0 = (vp.camera.eye() - focus).length()
    for _ in range(20):
        notch(vp, -6)
    r1 = (vp.camera.eye() - focus).length()
    assert r1 == pytest.approx(r0 / 0.9, rel=0.05)       # one notch's worth
    for _ in range(20):
        notch(vp, 6)
    r2 = (vp.camera.eye() - focus).length()
    assert r2 == pytest.approx(r0, rel=0.05)


def test_a_whole_notch_still_backs_out_by_the_floor(vp):
    vp._invert_wheel = False
    vp.camera.distance = 0.5
    focus = vp._world_under_cursor(CENTRE.x(), CENTRE.y())
    assert focus is not None
    eye0 = vp.camera.eye()
    notch(vp, -120)
    assert (vp.camera.eye() - eye0).length() >= vp._zoom_out_step() - 1e-5


def test_the_wheel_preference_does_not_flip_the_pinch(vp):
    vp._invert_wheel = True
    d0 = vp.camera.distance
    pinch(vp, 0.1)
    assert vp.camera.distance < d0


# ---- smart zoom (two-finger double tap) ------------------------------------

def smart_zoom(vp):
    QApplication.sendEvent(vp, QNativeGestureEvent(
        Qt.SmartZoomNativeGesture, QPointingDevice.primaryPointingDevice(),
        2, CENTRE, CENTRE, CENTRE, 1.0, QPointF(), 0))


class _Window:
    """The two MainWindow methods under test, over a real viewport, with
    Zoom Extents framing a fixed box."""

    def __init__(self, vp):
        from types import MethodType

        from PySide6.QtGui import QVector3D
        from views.main_window import MainWindow
        self.viewport = vp
        self._camera_pose = MethodType(MainWindow._camera_pose, self)
        self._on_smart_zoom = MethodType(MainWindow._on_smart_zoom, self)
        self.box = (QVector3D(0, 0, 0), QVector3D(20, 10, 6))
        vp.smartZoomRequested.connect(self._on_smart_zoom)

    def _on_zoom_extents(self):
        self.viewport.camera.fit_box(*self.box)


def test_a_double_tap_frames_the_model_and_a_second_goes_back(vp):
    win = _Window(vp)
    vp.camera.distance = 2.0
    start = win._camera_pose()
    smart_zoom(vp)
    framed = win._camera_pose()
    assert framed != start                        # Zoom Extents ran
    smart_zoom(vp)
    assert win._camera_pose() == pytest.approx(start)


def test_after_moving_the_view_a_double_tap_frames_again(vp):
    win = _Window(vp)
    vp.camera.distance = 2.0
    start = win._camera_pose()
    smart_zoom(vp)
    framed = win._camera_pose()
    pinch(vp, 0.2)                                # the user moved on
    moved = win._camera_pose()
    smart_zoom(vp)
    # Framed again (same orientation, so the same pose as the first time),
    # not sent back to where the first tap started.
    assert win._camera_pose() == pytest.approx(framed)
    assert win._camera_pose() != pytest.approx(start)
    assert win._camera_pose() != pytest.approx(moved)


def test_the_double_tap_works_in_every_project_tab():
    """The window connected only its first viewport, so in a second
    project tab a double tap did nothing; every viewport is wired now."""
    from unittest import mock
    from views.main_window import MainWindow
    win = MainWindow()
    try:
        win.show()
        first = win.viewport
        win._project_tabs.plus.click()
        assert win.viewport is not first
        with mock.patch.object(MainWindow, "_on_smart_zoom") as zoom:
            win.viewport.smartZoomRequested.emit()
            assert zoom.call_count == 1
            first.smartZoomRequested.emit()     # not the project in front
            assert zoom.call_count == 1
    finally:
        for doc in list(win._documents):
            doc.saved_content = doc.viewport.scene.content_version
        win._saved_version = win.viewport.scene.version
        win.close()


def slide(vp, dx, dy, mods=Qt.NoModifier, phase=Qt.ScrollUpdate):
    """Two fingers sliding on a trackpad: a pixel delta and a scroll phase."""
    at = CENTRE
    QApplication.sendEvent(vp, QWheelEvent(
        at, at, QPoint(dx, dy), QPoint(dx, dy),
        Qt.NoButton, mods, phase, False))


def test_two_fingers_pan_instead_of_zooming(vp):
    d0, t0, yaw0 = vp.camera.distance, vp.camera.target, vp.camera.yaw
    slide(vp, 40, 20, phase=Qt.ScrollBegin)
    assert vp.camera.target != t0
    assert vp.camera.yaw == yaw0
    assert vp.camera.distance == d0


def test_shift_and_two_fingers_orbit(vp):
    d0, yaw0 = vp.camera.distance, vp.camera.yaw
    slide(vp, 40, 0, Qt.ShiftModifier, phase=Qt.ScrollBegin)
    slide(vp, 40, 0, Qt.ShiftModifier)
    assert vp.camera.yaw != yaw0
    assert vp.camera.distance == d0


def test_option_and_two_fingers_orbit_too(vp):
    yaw0 = vp.camera.yaw
    slide(vp, 40, 0, Qt.AltModifier, phase=Qt.ScrollBegin)
    assert vp.camera.yaw != yaw0


def test_ctrl_and_two_fingers_zoom(vp):
    d0, t0, yaw0 = vp.camera.distance, vp.camera.target, vp.camera.yaw
    slide(vp, 0, 60, Qt.ControlModifier, phase=Qt.ScrollBegin)
    d1 = vp.camera.distance
    assert d1 != d0
    slide(vp, 0, -60, Qt.MetaModifier)       # the Ctrl key on a Mac
    assert vp.camera.distance != d1
    assert vp.camera.yaw == yaw0


def test_a_wheel_notch_still_zooms(vp):
    d0, yaw0 = vp.camera.distance, vp.camera.yaw
    notch(vp, 120)
    assert vp.camera.distance != d0
    assert vp.camera.yaw == yaw0


def test_a_phased_slide_still_zooms_off_macOS(vp, monkeypatch):
    from views.viewport import interaction
    monkeypatch.setattr(interaction, "_TRACKPAD_SLIDES", False)
    d0, yaw0 = vp.camera.distance, vp.camera.yaw
    slide(vp, 0, 120, phase=Qt.ScrollUpdate)
    assert vp.camera.distance != d0
    assert vp.camera.yaw == yaw0


def test_each_gesture_picks_its_pivot_on_its_first_slide(vp):
    picks = []
    real = vp._orbit_pivot_at
    vp._orbit_pivot_at = lambda x, y: (picks.append(1), real(x, y))[1]
    for _ in range(2):
        # The real begin carries no delta, and is not a slide.
        slide(vp, 0, 0, Qt.ShiftModifier, phase=Qt.ScrollBegin)
        slide(vp, 20, 0, Qt.ShiftModifier)
        slide(vp, 20, 0, Qt.ShiftModifier)
    assert len(picks) == 2


def test_ctrl_zoom_follows_the_invert_wheel_preference(vp):
    vp._invert_wheel = False
    d0 = vp.camera.distance
    slide(vp, 0, 60, Qt.ControlModifier, phase=Qt.ScrollUpdate)
    plain_in = vp.camera.distance < d0
    vp.camera.distance = d0
    vp._invert_wheel = True
    slide(vp, 0, 60, Qt.ControlModifier, phase=Qt.ScrollUpdate)
    assert (vp.camera.distance < d0) != plain_in
