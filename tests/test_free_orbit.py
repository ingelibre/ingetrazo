# SPDX-License-Identifier: GPL-3.0-or-later
"""Free orbit (#1743): the orbit may go on over the top and under the bottom.

Off (the default) the orbit stops a degree short of the poles, as it always
did. On, the eye passes over a pole and comes down the far side upside
down. The checks are about what the user sees: the eye travels without a
jump, the picture does not spin at the pole, the model keeps following the
hand upside down, a whole turn comes back to where it started, and any pose
set from outside the orbit (a standard view) is upright again.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import math

from PySide6.QtGui import QVector3D

from core.camera import OrbitCamera

H = 600                      # viewport height in pixels
STEP = 5.0                   # pixels per small drag step
DEG_PER_PX = 180.0 / H       # orbit: pi radians per viewport height


def _camera(pitch_deg=30.0, yaw_deg=-45.0) -> OrbitCamera:
    cam = OrbitCamera()
    cam.aspect = 4.0 / 3.0
    cam.yaw = math.radians(yaw_deg)
    cam.pitch = math.radians(pitch_deg)
    return cam


def _steps(deg: float) -> int:
    return int(round(deg / (STEP * DEG_PER_PX)))


def _screen(cam, p: QVector3D) -> tuple[float, float]:
    v = (cam.projection_matrix() * cam.view_matrix()).map(p)
    return v.x(), v.y()


def _near_point(cam) -> QVector3D:
    """A point between the target and the eye, off the orbit's axes, so
    both drag directions move it visibly on screen."""
    f = cam.forward()
    right = QVector3D.crossProduct(f, cam.up_vector()).normalized()
    return cam.target - f * 2.0 + right * 1.0


# ---- off: as before ---------------------------------------------------------

def test_off_by_default_stops_short_of_the_pole():
    cam = _camera()
    for _ in range(_steps(120)):
        cam.orbit(0.0, STEP, H)
    assert math.isclose(cam.pitch, math.radians(89.0))
    assert cam.inverted is False
    for _ in range(_steps(240)):
        cam.orbit(0.0, -STEP, H)
    assert math.isclose(cam.pitch, math.radians(-89.0))
    assert cam.inverted is False


# ---- on: over the pole -------------------------------------------------------

def _cross(direction: float):
    """Drag past a pole in small steps; return the camera and the largest
    jump of the eye and of the screen's up between two steps."""
    cam = _camera()
    eye = cam.eye()
    up = cam._view_frame()[1]
    worst_eye, worst_up = 0.0, 1.0
    for _ in range(_steps(150)):
        cam.orbit(0.0, direction * STEP, H, free=True)
        e = cam.eye()
        u = cam._view_frame()[1]
        worst_eye = max(worst_eye, (e - eye).length())
        worst_up = min(worst_up, QVector3D.dotProduct(u, up))
        eye, up = e, u
    return cam, worst_eye, worst_up


def test_over_the_top_goes_on_upside_down():
    cam, worst_eye, worst_up = _cross(+1.0)
    assert cam.inverted is True
    assert -math.pi / 2 <= cam.pitch <= math.pi / 2
    # 30° + 150° = 180°: level again, on the far side, upside down
    assert abs(cam.pitch) < math.radians(2.0)
    # each 1.5° step moves the eye 1.5° of arc, never a jump
    arc = cam.distance * math.radians(STEP * DEG_PER_PX)
    assert worst_eye < arc * 1.01
    # and the picture never spins at the pole
    assert worst_up > math.cos(math.radians(5.0))
    # the eye ended up on the far side, the picture turned over
    assert cam._view_frame()[1].z() < 0.0


def test_under_the_bottom_goes_on_upside_down():
    cam, worst_eye, worst_up = _cross(-1.0)
    assert cam.inverted is True
    assert -math.pi / 2 <= cam.pitch <= math.pi / 2
    arc = cam.distance * math.radians(STEP * DEG_PER_PX)
    assert worst_eye < arc * 1.01
    assert worst_up > math.cos(math.radians(5.0))


def test_a_whole_turn_comes_back_upright():
    for direction in (+1.0, -1.0):
        cam = _camera()
        eye0 = cam.eye()
        for _ in range(_steps(360)):
            cam.orbit(0.0, direction * STEP, H, free=True)
        assert cam.inverted is False
        assert (cam.eye() - eye0).length() < 1e-3
        assert cam._view_frame()[1].z() > 0.0


def test_upside_down_the_model_still_follows_the_hand():
    upright = _camera()
    flipped = _camera()
    for _ in range(_steps(120)):
        flipped.orbit(0.0, STEP, H, free=True)
    assert flipped.inverted is True
    for cam in (upright, flipped):
        p = _near_point(cam)
        x0, y0 = _screen(cam, p)
        cam.orbit(10.0, 0.0, H, free=True)        # drag right
        x1, _ = _screen(cam, p)
        assert x1 > x0, "horizontal drag must move the model right"
        x0, y0 = _screen(cam, p)
        before = cam.inverted
        cam.orbit(0.0, 10.0, H, free=True)        # drag down
        assert cam.inverted is before
        _, y1 = _screen(cam, p)
        # pan grabs the model too: both gestures move it the same way
        twin = _camera()
        twin.yaw, twin.pitch, twin.target = cam.yaw, cam.pitch, QVector3D(cam.target)
        twin.inverted = cam.inverted
        _, yp0 = _screen(twin, p)
        twin.pan(0.0, 10.0, H)
        _, yp1 = _screen(twin, p)
        assert (y1 - y0) * (yp1 - yp0) > 0.0


def test_a_standard_view_puts_it_upright():
    cam = _camera()
    for _ in range(_steps(120)):
        cam.orbit(0.0, STEP, H, free=True)
    assert cam.inverted is True
    cam.set_view("front")
    assert cam.inverted is False
    assert cam._view_frame()[1].z() > 0.99


def test_turning_free_orbit_off_upside_down_keeps_the_picture():
    cam = _camera()
    for _ in range(_steps(120)):
        cam.orbit(0.0, STEP, H, free=True)
    up = cam._view_frame()[1]
    cam.orbit(0.0, STEP, H)                      # the preference now off
    assert cam.inverted is True
    assert QVector3D.dotProduct(cam._view_frame()[1], up) > 0.99
    for _ in range(_steps(400)):
        cam.orbit(0.0, STEP, H)
    assert -math.radians(89.0) - 1e-9 <= cam.pitch <= math.radians(89.0) + 1e-9
    assert cam.inverted is True


def test_a_locked_camera_does_not_turn_over():
    cam = _camera(pitch_deg=88.0)
    cam.locked = True
    for _ in range(_steps(30)):
        cam.orbit(0.0, STEP, H, free=True)
    assert cam.inverted is False
    assert math.isclose(cam.pitch, math.radians(88.0))


# ---- about a pivot -----------------------------------------------------------

def test_orbit_about_a_pivot_over_the_pole_keeps_the_pivot_still():
    cam = _camera()
    cam.target = QVector3D(3.0, -2.0, 1.0)
    pivot = QVector3D(4.0, -1.0, 0.5)
    s0 = _screen(cam, pivot)
    d0 = cam.distance
    eye = cam.eye()
    for _ in range(_steps(150)):
        cam.orbit_about(pivot, 0.0, STEP, H, free=True)
        s = _screen(cam, pivot)
        assert abs(s[0] - s0[0]) < 1e-3 and abs(s[1] - s0[1]) < 1e-3
        e = cam.eye()
        assert (e - eye).length() < 1.0        # no jump at the pole
        eye = e
    assert cam.inverted is True
    assert math.isclose(cam.distance, d0)
    # and horizontally, upside down
    for _ in range(10):
        cam.orbit_about(pivot, STEP, 0.0, H, free=True)
        s = _screen(cam, pivot)
        assert abs(s[0] - s0[0]) < 1e-3 and abs(s[1] - s0[1]) < 1e-3


def test_orbit_about_without_free_is_unchanged():
    """Off, the pivot orbit takes its old path exactly."""
    a = _camera()
    b = _camera()
    pivot = QVector3D(1.0, 2.0, 0.0)
    for _ in range(40):
        a.orbit_about(pivot, 3.0, STEP, H)
        b.orbit_about(pivot, 3.0, STEP, H, free=False)
    assert (a.target - b.target).length() < 1e-9
    assert a.pitch == b.pitch and a.yaw == b.yaw
    assert math.isclose(a.pitch, math.radians(89.0))
