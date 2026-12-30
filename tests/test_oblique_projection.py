# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Oblique projections (#1257): cavalier, cabinet and military views, the
classic parallel drawings with the depth slanted. The face turned to the
camera (the plan, in a military) keeps its true shape; picking, the work
plane and the profiles follow the slanted sight; scenes, saved views and
the document keep it; Camera ▸ Oblique Projection and Camera Settings set
it."""
from __future__ import annotations

import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D, QVector4D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

if QApplication.instance() is None:
    QApplication([])

from core.camera import Oblique, OrbitCamera  # noqa: E402
from core.saved_views import SavedView  # noqa: E402


def _ndc(cam, p):
    q = (cam.projection_matrix() * cam.view_matrix()).map(
        QVector4D(p[0], p[1], p[2], 1.0))
    return q.x() / q.w(), q.y() / q.w()


def _axes(cam):
    """Where the unit X, Y and Z axes go on screen, from the origin, in the
    view's own height units (x scaled by the aspect)."""
    o = _ndc(cam, (0.0, 0.0, 0.0))
    out = []
    for p in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        s = _ndc(cam, p)
        out.append(((s[0] - o[0]) * cam.aspect, s[1] - o[1]))
    return out


def _cam(oblique=None, yaw_deg=-45.0, pitch_deg=30.0):
    cam = OrbitCamera()
    cam.set_aspect(1600, 900)
    cam.yaw = math.radians(yaw_deg)
    cam.pitch = math.radians(pitch_deg)
    cam.distance = 20.0
    if oblique is not None:
        cam.set_oblique(oblique)
    return cam


def _length(v):
    return math.hypot(v[0], v[1])


def _angle(v):
    return math.degrees(math.atan2(v[1], v[0]))


# ---- The settings --------------------------------------------------------

def test_the_settings_are_checked_and_kept_as_given():
    ob = Oblique("cavalier", 30.0, side=-1, scale=0.75)
    assert ob.kind == "cavalier" and ob.angle_deg == 30.0
    assert ob.side == -1 and ob.reduction == 0.75
    assert Oblique.from_dict(ob.to_dict()) == ob
    # Out of range or nonsense: the nearest sound value.
    odd = Oblique("nonsense", 200.0, side=7, scale=3.0)
    assert (odd.kind, odd.angle_deg, odd.side, odd.scale) == (
        "cabinet", 85.0, 1, 1.0)
    assert Oblique("cabinet", float("nan")).angle_deg == 45.0
    # A reduction left to the type follows it.
    assert Oblique("cavalier").reduction == 1.0
    assert Oblique("cabinet").reduction == 0.5
    assert Oblique("cabinet").replaced(kind="cavalier").reduction == 1.0
    # Unknown or missing: no oblique view at all (a plain parallel one).
    assert Oblique.from_dict({"kind": "trimetric"}) is None
    assert Oblique.from_dict(None) is None
    with pytest.raises(AttributeError):
        ob.kind = "military"


# ---- The picture ---------------------------------------------------------

@pytest.mark.parametrize("kind,share", [("cavalier", 1.0), ("cabinet", 0.5)])
@pytest.mark.parametrize("angle", [30.0, 45.0, 60.0])
def test_cavalier_and_cabinet_slant_the_depth(kind, share, angle):
    cam = _cam(Oblique(kind, angle))
    x, y, z = _axes(cam)
    # The front face is true: X across, Z straight up, the same length.
    assert abs(x[1]) < 1e-5 and x[0] > 0
    assert abs(z[0]) < 1e-5 and z[1] > 0
    assert _length(x) == pytest.approx(_length(z), rel=1e-4)
    # The depth (Y, away from the Front) slants up to the right.
    assert _angle(y) == pytest.approx(angle, abs=0.01)
    assert _length(y) == pytest.approx(share * _length(x), rel=1e-4)


def test_the_depth_runs_to_the_left_and_down_from_below():
    left = _axes(_cam(Oblique("cabinet", 30.0, side=-1)))[1]
    assert _angle(left) == pytest.approx(150.0, abs=0.01)
    below = _axes(_cam(Oblique("cavalier", 45.0), pitch_deg=-20.0))[1]
    assert _angle(below) == pytest.approx(-45.0, abs=0.01)


@pytest.mark.parametrize("angle,side,x_deg,y_deg", [
    (45.0, 1, 45.0, 135.0), (30.0, 1, 30.0, 120.0), (30.0, -1, -30.0, 60.0)])
def test_military_keeps_the_plan_true_and_the_heights_straight(
        angle, side, x_deg, y_deg):
    cam = _cam(Oblique("military", angle, side=side))
    x, y, z = _axes(cam)
    assert _angle(x) == pytest.approx(x_deg, abs=0.01)
    assert _angle(y) == pytest.approx(y_deg, abs=0.01)
    assert _length(x) == pytest.approx(_length(y), rel=1e-4)
    assert abs(z[0]) < 1e-5 and z[1] > 0
    assert _length(z) == pytest.approx(_length(x), rel=1e-4)
    halved = _axes(_cam(Oblique("military", angle, side=side, scale=0.5)))
    assert _length(halved[2]) == pytest.approx(0.5 * _length(x), rel=1e-4)


def test_the_target_stays_in_the_middle():
    cam = _cam(Oblique("cavalier", 45.0))
    cam.target = QVector3D(3.0, -2.0, 1.0)
    assert _ndc(cam, (3.0, -2.0, 1.0)) == pytest.approx((0.0, 0.0), abs=1e-5)


def test_the_sight_line_lands_on_one_pixel():
    """Picking casts along the sight: every point of it is one pixel."""
    for ob in (Oblique("cavalier", 45.0), Oblique("cabinet", 30.0, -1),
               Oblique("military", 30.0)):
        cam = _cam(ob)
        s = cam.sight()
        p = QVector3D(1.0, 2.0, 0.5)
        q = p + s * 7.0
        a = _ndc(cam, (p.x(), p.y(), p.z()))
        b = _ndc(cam, (q.x(), q.y(), q.z()))
        assert a == pytest.approx(b, abs=1e-5)
    # Not along the face's normal: a cavalier sees the ground from above.
    cav = _cam(Oblique("cavalier", 45.0))
    assert cav.forward().z() == pytest.approx(0.0, abs=1e-9)
    assert cav.sight().z() < -0.3
    assert not cav.sees_from_below(0.0)
    assert _cam(Oblique("cavalier", 45.0), pitch_deg=-20.0).sees_from_below(0.0)
    # Every other view: the sight is the forward direction.
    plain = _cam()
    assert (plain.sight() - plain.forward()).length() < 1e-9


def test_the_picking_ray_follows_the_slant():
    """The viewport's rays come from the inverted matrices: a pixel's ray
    runs along the sight, so it hits what is drawn under the cursor."""
    from views.viewport.projection import ProjectionMixin

    class _View(ProjectionMixin):
        def __init__(self, cam):
            self.camera = cam

        def width(self):
            return 1600

        def height(self):
            return 900

    cam = _cam(Oblique("cabinet", 45.0))
    origin, direction = _View(cam)._pixel_to_ray(1000.0, 300.0)
    assert (direction - cam.sight()).length() < 1e-4


# ---- The projection and the camera's moves ------------------------------

def test_coming_from_a_corner_the_front_faces_the_camera():
    cam = _cam(Oblique("cabinet"))                # from the iso corner
    assert math.degrees(cam.yaw) == pytest.approx(-90.0)
    assert (cam.forward() - QVector3D(0.0, 1.0, 0.0)).length() < 1e-6
    # Orbiting steps from face to face: a small turn keeps the front.
    cam.yaw += math.radians(30.0)
    assert (cam.forward() - QVector3D(0.0, 1.0, 0.0)).length() < 1e-6
    cam.yaw += math.radians(30.0)                 # past the corner: Right
    assert (cam.forward() - QVector3D(-1.0, 0.0, 0.0)).length() < 1e-6
    # The standard views pick their face.
    cam.set_view("back")
    assert (cam.forward() - QVector3D(0.0, -1.0, 0.0)).length() < 1e-6


def test_projection_modes_go_round():
    cam = _cam()
    assert cam.projection_mode() == "perspective"
    cam.set_oblique(Oblique("cavalier", 60.0))
    assert cam.projection_mode() == "oblique" and cam.is_oblique()
    assert not cam.perspective and not cam.two_point
    cam.set_projection("perspective")
    assert cam.oblique is None and cam.projection_mode() == "perspective"
    # Back to oblique: the one it showed last.
    cam.set_projection("oblique")
    assert cam.oblique == Oblique("cavalier", 60.0)
    # The parallel button: the plain parallel view.
    cam.set_projection("parallel")
    assert cam.projection_mode() == "parallel" and cam.oblique is None
    # A camera that never had one takes a cabinet at 45°.
    fresh = _cam()
    fresh.set_projection("oblique")
    assert fresh.oblique == Oblique("cabinet", 45.0)
    # Shift+P and two-point leave it.
    fresh.toggle_projection()
    assert fresh.perspective and fresh.oblique is None
    fresh.set_projection("oblique")
    fresh.toggle_two_point()
    assert fresh.projection_mode() == "two_point" and fresh.oblique is None


def test_turning_perspective_on_ends_the_oblique_view():
    """A scene, a cell of four views or an extension sets ``perspective``
    directly: a parallel view later must be a plain one."""
    cam = _cam(Oblique("military"))
    cam.perspective = True
    cam.perspective = False
    assert cam.projection_mode() == "parallel"


def test_a_locked_view_keeps_its_projection():
    cam = _cam(Oblique("cabinet"))
    cam.locked = True
    cam.set_oblique(Oblique("military"))
    cam.set_projection("perspective")
    assert cam.oblique == Oblique("cabinet")
    cam.locked = False


def test_an_oblique_view_takes_no_roll():
    cam = _cam(Oblique("cavalier"))
    cam.roll(math.radians(20.0))
    assert cam.roll_deg == 0.0
    cam.roll_deg = 15.0                            # from an old scene
    _x, _y, z = _axes(cam)
    assert abs(z[0]) < 1e-5


def test_pan_slides_the_picture_plane():
    cam = _cam(Oblique("cabinet", 30.0))
    before = QVector3D(cam.target)
    cam.pan(120.0, -40.0, 900)
    moved = cam.target - before
    assert abs(QVector3D.dotProduct(moved, cam.forward())) < 1e-6
    assert moved.x() < 0.0                         # the model follows the hand
    assert moved.z() < 0.0


def test_zoom_keeps_the_point_under_the_cursor():
    cam = _cam(Oblique("cavalier", 45.0))
    focus = QVector3D(2.0, 3.0, 1.0)
    before = _ndc(cam, (focus.x(), focus.y(), focus.z()))
    cam.zoom_to(2.0, focus)
    after = _ndc(cam, (focus.x(), focus.y(), focus.z()))
    assert after == pytest.approx(before, abs=1e-4)


def test_zoom_extents_frames_the_box():
    cam = _cam(Oblique("cavalier", 45.0))
    lo, hi = QVector3D(-4.0, -1.0, 0.0), QVector3D(6.0, 9.0, 3.0)
    cam.fit_box(lo, hi)
    xs, ys = [], []
    for x in (lo.x(), hi.x()):
        for y in (lo.y(), hi.y()):
            for z in (lo.z(), hi.z()):
                sx, sy = _ndc(cam, (x, y, z))
                xs.append(sx)
                ys.append(sy)
    assert max(map(abs, xs + ys)) <= 1.0
    assert max(max(map(abs, xs)), max(map(abs, ys))) > 0.8


# ---- Drawing in it ----------------------------------------------------------

def test_points_fall_on_the_ground_not_on_a_facade():
    """A cavalier faces the Front squarely, but it is no elevation: a first
    point in empty space falls on the ground, and a dimension measures in
    3D, as in any other drawing with depth."""
    from core.snap import first_point_work_plane, project_to_view_plane
    cam = _cam(Oblique("cavalier", 45.0))
    assert first_point_work_plane(cam.forward(), QVector3D()) is not None
    assert first_point_work_plane(cam.sight(), QVector3D()) is None
    p, ref = QVector3D(1.0, 4.0, 0.0), QVector3D(0.0, 0.0, 0.0)
    assert project_to_view_plane(p, ref, cam.sight()) == p


# ---- Kept by scenes, saved views and the document --------------------------

def test_the_lens_carries_it_and_reset_lens_keeps_it():
    cam = _cam(Oblique("military", 30.0, side=-1, scale=0.8))
    lens = cam.lens_dict()
    assert lens["oblique"] == {"kind": "military", "angle": 30.0,
                               "side": -1, "scale": 0.8}
    cam.apply_lens({"shift_y": 0.1, **lens})
    assert cam.oblique == Oblique("military", 30.0, -1, 0.8)
    cam.reset_lens()
    assert cam.oblique == Oblique("military", 30.0, -1, 0.8)
    # A lens from before: no oblique view.
    cam.apply_lens({})
    assert cam.oblique is None and cam.projection_mode() == "parallel"


def test_a_scene_keeps_the_oblique_view():
    from core.scene import Scene
    cam = _cam(Oblique("cavalier", 60.0, side=-1))
    view = SavedView.capture("Caballera", Scene(), cam)
    back = SavedView.from_dict(view.to_dict())
    other = _cam()
    back.apply(Scene(), other)
    assert other.projection_mode() == "oblique"
    assert other.oblique == Oblique("cavalier", 60.0, side=-1)
    # A perspective scene after it takes it off.
    persp = SavedView.capture("Perspectiva", Scene(), _cam())
    persp.apply(Scene(), other)
    assert other.projection_mode() == "perspective" and other.oblique is None


def test_a_sheet_standard_view_is_the_plain_elevation():
    from core.composition import MarcoVista, apply_frame_camera
    cam = _cam(Oblique("cabinet"))
    frame = MarcoVista(view_key="std:front")
    apply_frame_camera(cam, frame)
    assert cam.projection_mode() == "parallel"


# ---- The window -------------------------------------------------------------

def _window():
    from views.main_window import MainWindow
    return MainWindow()


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_the_camera_menu_offers_the_classic_views():
    win = _window()
    try:
        cam = win.viewport.camera
        acts = {a.objectName(): a for a, _o in win._oblique_actions}
        assert set(acts) == {name for name, *_r in win.OBLIQUE_PRESETS}
        from tests.menu_flat import deep
        assert win._oblique_menu.menuAction() in deep(next(
            m.menu() for m in win.menuBar().actions() if m.menu()
            and win._projection_actions["parallel"] in deep(m.menu())))
        acts["oblique_cabinet_60"].trigger()
        assert cam.oblique == Oblique("cabinet", 60.0)
        # Parallel stays down: an oblique view is a parallel one.
        assert win._projection_actions["parallel"].isChecked()
        win._sync_oblique_menu()
        assert acts["oblique_cabinet_60"].isChecked()
        assert not acts["oblique_cavalier_45"].isChecked()
        acts["oblique_military_30"].trigger()
        assert cam.oblique == Oblique("military", 30.0)
        # The document keeps it.
        home = win._camera_dict()
        cam.set_projection("perspective")
        win._apply_camera_dict(home)
        assert cam.oblique == Oblique("military", 30.0)
        # A click on Parallel: the plain parallel view.
        win._projection_actions["parallel"].trigger()
        assert cam.projection_mode() == "parallel"
        win._sync_oblique_menu()
        assert not any(a.isChecked() for a in acts.values())
    finally:
        _close(win)


def test_camera_settings_show_and_set_the_oblique_view():
    win = _window()
    try:
        win._show_camera_settings()
        dlg = win._camera_settings
        cam = win.viewport.camera
        cam.set_projection("perspective")
        dlg.refresh()
        assert not dlg._oblique_form.isRowVisible(dlg.oblique_kind)
        dlg.projection.setCurrentIndex(dlg.projection.findData("oblique"))
        assert cam.projection_mode() == "oblique"
        assert dlg._oblique_form.isRowVisible(dlg.oblique_kind)
        dlg.oblique_kind.setCurrentIndex(dlg.oblique_kind.findData("cavalier"))
        assert cam.oblique.kind == "cavalier"
        assert dlg.oblique_scale.value() == pytest.approx(1.0)
        dlg.oblique_angle.setValue(30.0)
        assert cam.oblique.angle_deg == 30.0
        dlg.oblique_side.setCurrentIndex(dlg.oblique_side.findData(-1))
        assert cam.oblique.side == -1
        dlg.oblique_scale.setValue(0.7)
        assert cam.oblique.reduction == pytest.approx(0.7)
        # The type puts its own reduction back.
        dlg.oblique_kind.setCurrentIndex(dlg.oblique_kind.findData("cabinet"))
        assert cam.oblique.reduction == pytest.approx(0.5)
        # A shift typed in leaves the projection as it is.
        dlg.shift_y.setValue(10.0)
        assert cam.projection_mode() == "oblique"
        assert cam.oblique == Oblique("cabinet", 30.0, side=-1)
        assert not dlg.roll.isEnabled()
        dlg.projection.setCurrentIndex(dlg.projection.findData("perspective"))
        assert cam.oblique is None
        assert not dlg._oblique_form.isRowVisible(dlg.oblique_kind)
        dlg.close()
    finally:
        _close(win)


def test_every_language_names_the_oblique_views():
    import json
    from core.i18n import _I18N_DIR
    keys = ("Oblique Projection", "Cavalier 45°", "Cabinet 30°",
            "Military 30°/60°", "Oblique type:", "To the right")
    for path in _I18N_DIR.glob("*.json"):
        if path.stem == "en":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        assert all(data.get(k) for k in keys), path.stem


# ---- Drawn in lines (sheets, SVG, DXF) --------------------------------------

def _cube_scene():
    from core.group import Group
    from core.mesh import Mesh
    from core.scene import Scene
    m = Mesh()
    p = [QVector3D(x, y, z) for z in (0.0, 2.0)
         for x, y in ((0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0))]
    for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                (2, 3, 7, 6), (3, 0, 4, 7)):
        m.add_face([p[i] for i in idx])
    sc = Scene()
    sc.groups.append(Group(m, name="Cubo"))
    return sc


@pytest.mark.parametrize("ob,hidden", [
    (Oblique("cavalier", 45.0), (0.0, 2.0, 0.0)),
    (Oblique("cabinet", 30.0, side=-1), (2.0, 2.0, 0.0)),
    (Oblique("military", 30.0), (2.0, 2.0, 0.0))])
def test_the_line_drawing_lies_where_the_view_draws(ob, hidden):
    """The hidden-line drawing of a sheet or an export puts every line
    where the view shows it, and hides the three edges of the cube's far
    corner — the one the slant tucks behind it."""
    import numpy as np
    from core.hlr import hlr_view
    cam = _cam(ob)
    cam.target = QVector3D(1.0, 1.0, 1.0)
    segs, world = hlr_view(_cube_scene(), cam, return_world=True)
    assert len(segs)
    half_h = cam.distance * math.tan(math.radians(cam.fov_deg) / 2.0)
    for seg, ends in zip(segs, world):
        for k in (0, 1):
            nx, ny = _ndc(cam, tuple(ends[k]))
            assert seg[2 * k] == pytest.approx(nx * half_h * cam.aspect,
                                               abs=1e-3)
            assert seg[2 * k + 1] == pytest.approx(ny * half_h, abs=1e-3)
    corner = np.array(hidden)
    tucked = 0.0
    for a, b in world:
        # a piece of an edge through the far corner: on the line from it
        # along one axis
        for p in (a, b):
            off = np.abs(np.asarray(p) - corner)
            if (off > 1e-6).sum() > 1:
                break
        else:
            tucked += float(np.linalg.norm(np.asarray(b) - np.asarray(a)))
    assert tucked < 0.01
    assert sum(float(np.linalg.norm(np.asarray(b) - np.asarray(a)))
               for a, b in world) > 9 * 2.0 - 0.01      # the nine others
