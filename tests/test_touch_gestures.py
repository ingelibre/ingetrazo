# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Touch screen, stage 1 (0.6.5): two fingers pan and pinch-zoom toward
the point between them, three fingers orbit, one finger is still the
mouse's left button — and the tool never hears the fingers of a gesture.

The touches go through Qt's own path (``QTest.touchEvent`` on a touch
screen device), so what is tested is also that the view takes them:
with a touch accepted, Qt makes up no mouse events of its own."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice, \
    QVector3D as V, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])
#: Registered before any view is made: the view asks for touch events
#: only when the computer has a touch screen.
_SCREEN = QTest.createTouchDevice(QInputDevice.DeviceType.TouchScreen)
_PAD = QTest.createTouchDevice(QInputDevice.DeviceType.TouchPad)


def _settle():
    for _ in range(3):
        _app.processEvents()


@pytest.fixture
def vp():
    from views.viewport import Viewport
    from views.viewport.touch import TouchMixin
    view = Viewport(None)
    view.resize(400, 300)
    view.camera.set_aspect(400, 300)
    view.flash_status = lambda *a, **k: None
    view._invert_orbit_y = False
    view.show()
    QTest.qWaitForWindowExposed(view)
    view.resize(400, 300)                 # the window opened at its own size
    _settle()
    view.camera.set_aspect(view.width(), view.height())
    # Where QTest's points land in the view (the offscreen window's frame
    # shifts them a pixel or two): read from a tap, with no tool out.
    view.set_active_tool(None)
    _tap(view, QPoint(100, 100))
    got = view._touch_last_pos[0]
    view._touch_offset = QPointF(got.x() - 100, got.y() - 100)
    view._touch_last_tap = None
    view.set_active_tool(None)
    cam = view.camera
    cam.set_view("iso")
    cam.target = V(0, 0, 0)
    cam.distance = 20.0
    assert isinstance(view, TouchMixin)
    yield view
    view.close()
    view.deleteLater()
    _settle()


def _pose(cam):
    t = cam.target
    return (round(cam.yaw, 9), round(cam.pitch, 9), round(cam.distance, 6),
            round(t.x(), 6), round(t.y(), 6), round(t.z(), 6))


def _two(vp, a0, b0, a1, b1, steps=6, dev=None):
    """Two fingers down at ``a0``/``b0``, moved in ``steps`` to
    ``a1``/``b1``, lifted."""
    dev = dev or _SCREEN
    QTest.touchEvent(vp, dev).press(0, a0).press(1, b0).commit()
    for i in range(1, steps + 1):
        f = i / steps
        a = a0 + (a1 - a0) * f
        b = b0 + (b1 - b0) * f
        QTest.touchEvent(vp, dev).move(0, a).move(1, b).commit()
    QTest.touchEvent(vp, dev).release(0, a1).release(1, b1).commit()


def _three(vp, shift, at=QPoint(200, 150), steps=6):
    pts = [at + QPoint(-30, 0), at + QPoint(30, 0), at + QPoint(0, 30)]
    seq = QTest.touchEvent(vp, _SCREEN)
    for i, p in enumerate(pts):
        seq.press(i, p)
    seq.commit()
    for k in range(1, steps + 1):
        seq = QTest.touchEvent(vp, _SCREEN)
        for i, p in enumerate(pts):
            seq.move(i, p + shift * k / steps)
        seq.commit()
    seq = QTest.touchEvent(vp, _SCREEN)
    for i, p in enumerate(pts):
        seq.release(i, p + shift)
    seq.commit()


def _tap(vp, at):
    QTest.touchEvent(vp, _SCREEN).press(0, at).commit()
    QTest.touchEvent(vp, _SCREEN).release(0, at).commit()


class _Spy:
    """A tool that writes down what it hears."""

    def __init__(self):
        from tools.base import Tool

        heard = self.heard = []

        class Spy(Tool):
            name = "Spy"
            uses_snap = False

            def on_activate(self, viewport):
                pass

            def on_deactivate(self, viewport):
                pass

            def on_click(self, ctx):
                heard.append("click")

            def on_double_click(self, ctx):
                heard.append("double")

            def on_release(self, viewport):
                heard.append("release")

        self.tool = Spy()


# ---- the switch ---------------------------------------------------------------
def test_touch_is_asked_for_only_with_a_touch_screen(monkeypatch):
    from views.viewport import touch
    monkeypatch.setenv("INGETRAZO_TOUCH", "0")
    assert touch.touch_screen_present() is False
    monkeypatch.setenv("INGETRAZO_TOUCH", "1")
    assert touch.touch_screen_present() is True
    monkeypatch.delenv("INGETRAZO_TOUCH")
    assert touch.touch_screen_present() is True     # _SCREEN, above
    monkeypatch.setattr(touch.QInputDevice, "devices", staticmethod(
        lambda: [QPointingDevice.primaryPointingDevice()]))
    assert touch.touch_screen_present() is False
    from views.viewport import Viewport
    view = Viewport(None)
    view.resize(100, 100)
    view.show()
    try:
        assert not view.testAttribute(Qt.WA_AcceptTouchEvents)
    finally:
        view.close()


def test_the_view_takes_touch_with_a_touch_screen(vp):
    assert vp.testAttribute(Qt.WA_AcceptTouchEvents)


# ---- two fingers --------------------------------------------------------------
def test_spreading_two_fingers_zooms_in_and_pinching_zooms_out(vp):
    d0 = vp.camera.distance
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(120, 150), QPoint(280, 150))
    assert vp.camera.distance < d0 * 0.8
    d1 = vp.camera.distance
    _two(vp, QPoint(120, 150), QPoint(280, 150),
         QPoint(170, 150), QPoint(230, 150))
    assert vp.camera.distance > d1 * 1.2
    assert not vp.touch_gesture_active()


def test_the_point_between_the_fingers_stays_put(vp):
    centre = QPointF(250, 120) + vp._touch_offset
    focus = vp._world_under_cursor(centre.x(), centre.y())
    assert focus is not None
    d0 = vp.camera.distance
    _two(vp, QPoint(220, 120), QPoint(280, 120),
         QPoint(180, 120), QPoint(320, 120), steps=10)
    assert vp.camera.distance < d0 * 0.6
    px = vp._world_to_pixel(focus)
    assert px is not None
    assert px[0] == pytest.approx(centre.x(), abs=1.0)
    assert px[1] == pytest.approx(centre.y(), abs=1.0)


def test_two_fingers_dragged_together_pan_the_view(vp):
    cam = vp.camera
    yaw, pitch, dist, t0 = cam.yaw, cam.pitch, cam.distance, V(cam.target)
    grabbed = QPointF(200, 150) + vp._touch_offset
    point = vp._orbit_pivot_at(grabbed.x(), grabbed.y())
    px0 = vp._world_to_pixel(point)
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(230, 190), QPoint(290, 190))
    assert (cam.target - t0).length() > 0.5
    assert cam.yaw == pytest.approx(yaw)
    assert cam.pitch == pytest.approx(pitch)
    assert cam.distance == pytest.approx(dist, rel=1e-6)
    # The grabbed point followed the fingers.
    px = vp._world_to_pixel(point)
    assert px[0] == pytest.approx(px0[0] + 60, abs=1.0)
    assert px[1] == pytest.approx(px0[1] + 40, abs=1.0)


def test_the_view_works_fast_while_the_fingers_are_on(vp):
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(150, 150)) \
        .press(1, QPoint(250, 150)).commit()
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(140, 150)) \
        .move(1, QPoint(260, 150)).commit()
    assert vp.touch_gesture_active()
    assert vp.view_busy()
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(140, 150)) \
        .release(1, QPoint(260, 150)).commit()
    assert not vp.touch_gesture_active()


# ---- three fingers ------------------------------------------------------------
def test_three_fingers_orbit_the_view(vp):
    cam = vp.camera
    yaw, pitch = cam.yaw, cam.pitch
    _three(vp, QPoint(80, 0))
    assert abs(cam.yaw - yaw) > 0.2
    assert cam.pitch == pytest.approx(pitch, abs=1e-6)
    yaw = cam.yaw
    _three(vp, QPoint(0, 60))
    assert abs(cam.pitch - pitch) > 0.1
    assert cam.yaw == pytest.approx(yaw, abs=1e-6)


def test_a_finger_more_or_less_does_not_jump(vp):
    """Two fingers panning, a third lands: the orbit starts from where the
    fingers are, without a jump; lifting it goes back to the pan."""
    cam = vp.camera
    seq = QTest.touchEvent(vp, _SCREEN)
    seq.press(0, QPoint(170, 150)).press(1, QPoint(230, 150)).commit()
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(170, 150)) \
        .move(1, QPoint(230, 150)).press(2, QPoint(200, 220)).commit()
    before = _pose(cam)
    # The third finger's landing alone moved nothing.
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(170, 150)) \
        .move(1, QPoint(230, 150)).move(2, QPoint(200, 220)).commit()
    assert _pose(cam) == before
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(170, 150)) \
        .release(1, QPoint(230, 150)).release(2, QPoint(200, 220)).commit()


# ---- one finger: the mouse, as before -----------------------------------------
def test_one_finger_taps_still_draw_a_line(vp):
    from tools.line import LineTool
    tool = LineTool()
    vp.set_active_tool(tool)
    edges = len(vp.scene.mesh.edges)
    pose = _pose(vp.camera)
    _tap(vp, QPoint(150, 160))
    assert tool.start_point is not None
    QTest.qWait(500)                      # not a double tap
    _tap(vp, QPoint(260, 180))
    assert len(vp.scene.mesh.edges) == edges + 1
    assert _pose(vp.camera) == pose       # the camera never moved
    tool.on_cancel(vp)


def test_a_lone_finger_held_still_presses_after_the_wait(vp):
    spy = _Spy()
    vp.set_active_tool(spy.tool)
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(150, 150)).commit()
    assert spy.heard == []                # held back a moment…
    QTest.qWait(250)
    assert spy.heard == ["click"]         # …then it is a click
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(150, 150)).commit()
    assert spy.heard == ["click", "release"]


def test_a_lone_finger_that_moves_presses_at_once(vp):
    spy = _Spy()
    vp.set_active_tool(spy.tool)
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(150, 150)).commit()
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(180, 150)).commit()
    assert spy.heard == ["click"]
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(180, 150)).commit()


def test_a_double_tap_is_a_double_click(vp):
    spy = _Spy()
    vp.set_active_tool(spy.tool)
    _tap(vp, QPoint(150, 150))
    _tap(vp, QPoint(152, 151))
    assert spy.heard == ["click", "release", "double", "release"]
    _tap(vp, QPoint(152, 151))            # a third tap starts over
    assert spy.heard[-2:] == ["click", "release"]


# ---- the tool never hears a gesture -------------------------------------------
def test_two_fingers_landing_together_send_the_tool_nothing(vp):
    from tools.line import LineTool
    tool = LineTool()
    vp.set_active_tool(tool)
    edges = len(vp.scene.mesh.edges)
    d0 = vp.camera.distance
    # The second finger lands a moment after the first, as hands do.
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(170, 150)).commit()
    QTest.qWait(30)
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(171, 150)) \
        .press(1, QPoint(230, 150)).commit()
    for i in range(1, 6):
        QTest.touchEvent(vp, _SCREEN).move(0, QPoint(171 - 10 * i, 150)) \
            .move(1, QPoint(230 + 10 * i, 150)).commit()
    QTest.qWait(250)                      # the hold's timer runs out
    QTest.touchEvent(vp, _SCREEN).release(1, QPoint(280, 150)) \
        .move(0, QPoint(121, 150)).commit()
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(90, 120)).commit()
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(90, 120)).commit()
    assert tool.start_point is None       # no line was started
    assert len(vp.scene.mesh.edges) == edges
    assert vp.camera.distance < d0        # it zoomed instead


def test_a_box_begun_by_one_finger_closes_empty_when_a_second_lands(vp):
    from tools.select import SelectTool
    tool = SelectTool()
    vp.set_active_tool(tool)
    boxed = []
    tool.on_box_select = lambda *a, **k: boxed.append(a)
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(100, 100)).commit()
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(150, 140)).commit()
    assert vp._box_active                 # one finger: a box, as the mouse
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(150, 140)) \
        .press(1, QPoint(250, 140)).commit()
    assert not vp._box_active
    QTest.touchEvent(vp, _SCREEN).move(0, QPoint(140, 140)) \
        .move(1, QPoint(260, 140)).commit()
    QTest.touchEvent(vp, _SCREEN).release(0, QPoint(140, 140)) \
        .release(1, QPoint(260, 140)).commit()
    assert boxed == []


def test_a_cancelled_touch_clicks_nothing(vp):
    spy = _Spy()
    vp.set_active_tool(spy.tool)
    QTest.touchEvent(vp, _SCREEN).press(0, QPoint(150, 150)).commit()
    vp.event(_cancel())
    QTest.qWait(250)
    assert spy.heard == []


def _cancel():
    from PySide6.QtGui import QTouchEvent
    return QTouchEvent(QEvent.TouchCancel, _SCREEN, Qt.NoModifier, [])


# ---- the mouse, the wheel and the touchpad as before --------------------------
def test_a_touchpad_touch_is_left_alone(vp):
    pose = _pose(vp.camera)
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(120, 190), QPoint(280, 190), dev=_PAD)
    assert _pose(vp.camera) == pose
    assert not vp.touch_gesture_active()


def test_the_wheel_and_the_middle_drag_are_unchanged(vp):
    from views.viewport import Viewport
    plain = Viewport(None)                # one that never saw a finger
    plain.resize(400, 300)
    plain.camera.set_aspect(400, 300)
    plain._invert_orbit_y = False
    for view in (vp, plain):
        view._invert_wheel = False
        view._middle_drag_pans = False
        cam = view.camera
        cam.set_view("iso")
        cam.target = V(0, 0, 0)
        cam.distance = 20.0
        at = QPointF(220, 140)
        QApplication.sendEvent(view, QWheelEvent(
            at, view.mapToGlobal(at), QPoint(), QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        for kind, x, button, buttons in (
                (QEvent.MouseButtonPress, 200, Qt.MiddleButton,
                 Qt.MiddleButton),
                (QEvent.MouseMove, 240, Qt.NoButton, Qt.MiddleButton),
                (QEvent.MouseButtonRelease, 240, Qt.MiddleButton,
                 Qt.NoButton)):
            p = QPointF(x, 150)
            QApplication.sendEvent(view, QMouseEvent(
                kind, p, view.mapToGlobal(p), button, buttons,
                Qt.NoModifier))
    assert _pose(vp.camera) == _pose(plain.camera)
    iso = plain.camera.__class__()
    iso.set_view("iso")
    assert vp.camera.distance < 20.0              # the notch zoomed in
    assert vp.camera.yaw != pytest.approx(iso.yaw)  # the drag orbited


# ---- views locked (#1772) -----------------------------------------------------
def test_a_zoom_locked_view_does_not_zoom_with_a_pinch(vp):
    vp.camera.set_lock_parts({"zoom"})
    d0 = vp.camera.distance
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(120, 150), QPoint(280, 150))
    assert vp.camera.distance == d0


def test_a_pan_locked_view_does_not_slide_under_two_fingers(vp):
    vp.camera.set_lock_parts({"pan"})
    t0 = V(vp.camera.target)
    d0 = vp.camera.distance
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(230, 190), QPoint(290, 190))
    assert (vp.camera.target - t0).length() < 1e-9
    assert vp.camera.distance == pytest.approx(d0)


def test_an_orbit_locked_view_slides_under_three_fingers(vp):
    cam = vp.camera
    cam.set_lock_parts({"orbit"})
    yaw, pitch, t0 = cam.yaw, cam.pitch, V(cam.target)
    _three(vp, QPoint(80, 40))
    assert (cam.yaw, cam.pitch) == (yaw, pitch)
    assert (cam.target - t0).length() > 0.5      # it slid, as the wheel-drag


def test_a_locked_view_holds_still_under_every_gesture(vp):
    cam = vp.camera
    cam.locked = True
    pose = _pose(cam)
    _two(vp, QPoint(170, 150), QPoint(230, 150),
         QPoint(100, 190), QPoint(300, 190))
    _three(vp, QPoint(80, 40))
    assert _pose(cam) == pose
