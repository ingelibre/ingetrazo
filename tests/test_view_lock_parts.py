# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Lock a view's orbit, pan or zoom on its own (#1772).

The whole view locked (its label ▸ Lock ▸ Whole view) keeps it from
panning and zooming too; a Top view that only must not turn into a 3D
view locks its orbit and still pans and zooms. Each part holds its
gestures and its fields; the three together are the whole view locked.
"""
from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication(sys.argv[:1])


def _cam(*parts):
    from core.camera import OrbitCamera
    cam = OrbitCamera()
    cam.set_view("top")
    cam.perspective = False
    cam.set_lock_parts(parts)
    return cam


def _look(cam):
    return (round(cam.yaw, 9), round(cam.pitch, 9), cam.perspective,
            cam.two_point)


def _where(cam):
    t = cam.target
    return (round(t.x(), 9), round(t.y(), 9), round(t.z(), 9))


# ---- the camera ---------------------------------------------------------------
def test_an_orbit_locked_view_pans_and_zooms_but_never_turns():
    cam = _cam("orbit")
    look, where, dist = _look(cam), _where(cam), cam.distance
    cam.orbit(80, 40, 600)
    cam.orbit_about(V(3, 4, 0), 80, 40, 600)
    cam.turn(30, 10)
    cam.look_from(V(5, 5, 5), V(1, 0, 0))
    cam.set_view("front")
    cam.snap_iso()
    cam.yaw = 1.0                                # whoever sets it
    cam.perspective = True
    assert _look(cam) == look, "still a Top view"
    assert _where(cam) == where, "the turn about a pivot moved nothing"
    cam.pan(40, 25, 600)
    assert _where(cam) != where
    cam.zoom(3)
    assert cam.distance < dist
    assert _look(cam) == look


def test_an_orbit_locked_view_keeps_its_projection_oblique_included():
    # #1790 on top of #1772: an oblique projection is the orbit's, as
    # perspective is - a view locked in orbit neither turns oblique nor
    # stops being so.
    from core.camera import Oblique
    cam = _cam("orbit")
    look = _look(cam)
    cam.set_projection("oblique")
    assert cam.oblique is None and not cam.is_oblique()
    cam.set_oblique(Oblique("cavalier", 30.0))
    cam.oblique = Oblique("cabinet")                 # whoever sets it
    assert cam.oblique is None and _look(cam) == look
    cam.set_lock_parts(())
    cam.set_projection("oblique")
    assert cam.is_oblique()
    oblique = cam.oblique
    cam.set_lock_parts(("orbit",))
    cam.set_projection("perspective")
    cam.set_projection("parallel")
    cam.perspective = True
    cam.oblique = None
    assert cam.oblique is oblique and cam.is_oblique()
    # Pan and zoom locked leave the projection free.
    cam.set_lock_parts(("pan", "zoom"))
    cam.set_projection("parallel")
    assert not cam.is_oblique()


def test_a_pan_locked_view_turns_and_zooms_but_never_slides():
    cam = _cam("pan")
    where = _where(cam)
    cam.pan(40, 25, 600)
    cam.target = V(9, 9, 9)
    assert _where(cam) == where
    dist = cam.distance
    cam.zoom_to(3, V(4, 4, 0))                   # toward the cursor
    assert cam.distance < dist, "it zooms"
    assert _where(cam) == where, "about its middle: the cursor would slide it"
    yaw = cam.yaw
    cam.orbit(80, 0, 600)
    assert cam.yaw != yaw


def test_a_zoom_locked_view_turns_and_pans_but_keeps_its_scale():
    cam = _cam("zoom")
    dist, fov, where = cam.distance, cam.fov_deg, _where(cam)
    cam.zoom(3)
    cam.zoom_to(3, V(4, 4, 0))
    cam.fov_deg = 20.0
    assert (cam.distance, cam.fov_deg) == (dist, fov)
    assert _where(cam) == where, "no zoom to the cursor slid it"
    cam.pan(40, 25, 600)
    assert _where(cam) != where
    yaw = cam.yaw
    cam.orbit(80, 0, 600)
    assert cam.yaw != yaw


def test_zoom_extents_frames_an_orbit_locked_view_as_it_looks():
    cam = _cam("orbit")
    look = _look(cam)
    cam.fit_box(V(100, 100, 0), V(110, 110, 5))
    assert abs(cam.target.x() - 105) < 1e-6 and abs(cam.target.y() - 105) < 1e-6
    assert _look(cam) == look


@pytest.mark.parametrize("part", ["pan", "zoom"])
def test_zoom_extents_leaves_a_pan_or_zoom_locked_view(part):
    """Half of it would move (zoomed but not centred): nothing does."""
    cam = _cam(part)
    where, dist = _where(cam), cam.distance
    cam.fit_box(V(100, 100, 0), V(110, 110, 5))
    cam.fit_to(V(100, 100, 0), V(110, 110, 5))
    assert (_where(cam), cam.distance) == (where, dist)


def test_parts_only_take_known_names_and_free_again():
    from core.camera import LOCK_PARTS
    cam = _cam("orbit", "spin", "zoom")
    assert cam.lock_parts == {"orbit", "zoom"}
    assert cam.part_locked("orbit") and not cam.part_locked("pan")
    assert cam.any_locked()
    cam.set_lock_parts(())
    assert not cam.any_locked()
    cam.orbit(80, 0, 600)
    cam.locked = True
    assert all(cam.part_locked(p) for p in LOCK_PARTS)


def test_a_scene_leaves_a_view_with_a_part_locked():
    """A scene would move it by halves (zoomed, never turned): it stays."""
    from core.saved_views import SavedView
    from core.scene_animation import Pose
    cam = _cam("orbit")
    before = (_look(cam), _where(cam), cam.distance)
    view = SavedView.__new__(SavedView)
    view.target, view.distance, view.yaw, view.pitch = (5, 5, 5), 9, 1, .5
    view.fov_deg, view.perspective, view.two_point = 30, True, False
    view.lens = {}
    view.apply_camera(cam)
    Pose.of_view(view).put_on(cam)
    assert (_look(cam), _where(cam), cam.distance) == before


def test_the_eye_of_a_stereo_pair_is_free():
    cam = _cam("orbit", "pan")
    eye = cam.eye_camera(0.03)
    assert not eye.lock_parts and not eye.locked
    assert cam.lock_parts == {"orbit", "pan"}


# ---- the label's menu -------------------------------------------------------
@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1400, 800)
    yield w
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()


def _grid(win):
    return win._doc.view_grid


def _menu(header):
    header.menu().aboutToShow.emit()
    return {a.text(): a for a in header.menu().actions()
            if not a.isSeparator()}


def _lock(header):
    from core.i18n import tr
    sub = _menu(header)[tr("Lock")].menu()
    sub.aboutToShow.emit()
    return {a.text(): a for a in sub.actions() if not a.isSeparator()}


def test_the_lock_menu_offers_each_part_and_the_whole_view(win):
    from core.i18n import tr
    win.set_view_layout("four")
    cell = _grid(win).cells[0]                       # Top
    entries = _lock(cell.header)
    assert list(entries) == [tr("Orbiting"), tr("Panning"), tr("Zooming"),
                             tr("Whole view")]
    assert all(a.isCheckable() and not a.isChecked()
               for a in entries.values())


def test_orbit_locked_from_the_menu_keeps_the_view_and_says_so(win):
    from core.i18n import tr
    from views.multi_view import VIEWS
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    cam = cell.viewport.camera
    _lock(cell.header)[tr("Orbiting")].trigger()
    assert cam.lock_parts == {"orbit"} and not cam.locked
    assert cell.header.text() == tr("{name} (orbit locked)", name=tr("Top"))
    entries = _menu(cell.header)
    for _key, label in VIEWS:
        assert not entries[tr(label)].isEnabled()
    assert not entries[tr("Perspective")].isEnabled()
    lock = _lock(cell.header)
    assert lock[tr("Orbiting")].isChecked()
    assert not lock[tr("Whole view")].isChecked()
    win.set_view_layout("three_mirror")              # suggests other views
    win.set_view_layout("four")
    assert cell.view == "top"
    lock[tr("Orbiting")].trigger()
    assert not cam.lock_parts
    assert cell.header.text() == tr("Top")


def test_two_parts_name_both(win):
    from core.i18n import tr
    win.set_view_layout("four")
    cell = _grid(win).cells[3]                       # Right
    cell.set_part_locked("zoom", True)
    cell.set_part_locked("orbit", True)
    assert cell.header.text() == tr("{name} (orbit and zoom locked)",
                                    name=tr("Right"))


def test_the_three_parts_are_the_whole_view_and_back(win):
    from core.i18n import tr
    win.set_view_layout("four")
    cell = _grid(win).cells[3]
    cam = cell.viewport.camera
    for part in ("orbit", "pan", "zoom"):
        cell.set_part_locked(part, True)
    assert cam.locked and not cam.lock_parts
    assert cell.header.text() == tr("{name} (locked)", name=tr("Right"))
    lock = _lock(cell.header)
    assert all(a.isChecked() for a in lock.values())
    lock[tr("Panning")].trigger()                    # free one of the three
    assert not cam.locked and cam.lock_parts == {"orbit", "zoom"}
    _lock(cell.header)[tr("Whole view")].trigger()
    assert cam.locked and not cam.lock_parts
    _lock(cell.header)[tr("Whole view")].trigger()
    assert not cam.locked and not cam.lock_parts, "free again, every part"


def test_the_parts_are_kept_in_the_project_state(win):
    win.set_view_layout("four")
    grid = _grid(win)
    right = grid.cells[3]
    cam = right.viewport.camera
    right.set_part_locked("orbit", True)
    look = _look(cam)
    state = grid.state()
    grid.restore(None)
    assert not cam.lock_parts
    cam.orbit(80, 40, 600)
    grid.restore(state)
    assert cam.lock_parts == {"orbit"}
    assert _look(cam) == look, "its camera, then locked"
    grid.restore([s[:4] for s in state])
    assert not cam.lock_parts, "a state from before #1772: nothing held"


def test_the_wheel_drag_pans_a_view_whose_orbit_is_locked(win):
    """A plan is moved round with the wheel, as with the orbit free it
    would turn: the drag pans it."""
    win.set_view_layout("four")
    cell = _grid(win).cells[0]
    vp = cell.viewport
    vp.resize(600, 400)
    cam = vp.camera
    cell.set_part_locked("orbit", True)
    look, where = _look(cam), _where(cam)

    def ev(kind, x, buttons):
        return QMouseEvent(kind, QPointF(x, 200), QPointF(vp.mapToGlobal(
            QPoint(int(x), 200))), Qt.MiddleButton, buttons, Qt.NoModifier)

    from PySide6.QtCore import QEvent
    vp.mousePressEvent(ev(QEvent.MouseButtonPress, 300, Qt.MiddleButton))
    assert vp._pan_mode
    vp.mouseMoveEvent(ev(QEvent.MouseMove, 360, Qt.MiddleButton))
    vp.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, 360, Qt.NoButton))
    assert _look(cam) == look
    assert _where(cam) != where, "it panned"


def test_the_part_labels_in_spanish():
    import json
    from core.i18n import _I18N_DIR
    es = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    assert es["{name} (orbit locked)"].format(name=es["Top"]) == \
        "Superior (órbita bloqueada)"
    assert [es[k] for k in ("Orbiting", "Panning", "Zooming")] == [
        "Órbita", "Desplazamiento", "Acercamiento"]


def test_every_language_names_the_parts():
    import json
    from core.i18n import _I18N_DIR
    from views.multi_view import LOCK_PART_ENTRIES, PART_LABELS
    keys = ([label for _p, label in LOCK_PART_ENTRIES] + ["Whole view"]
            + list(PART_LABELS.values()))
    for path in _I18N_DIR.glob("*.json"):
        if path.stem == "en":
            continue                         # English reads the keys
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in keys:
            assert cat.get(key), (path.name, key)
            if "{name}" in key:
                assert "{name}" in cat[key], (path.name, key)


def test_no_part_reads_as_another_string():
    """A translation equal to another string's makes ``source_of`` give the
    wrong English source — the Orbit tool's shortcut key turned into
    «Orbiting» in Japanese, where both read オービット."""
    import json
    from core.i18n import _I18N_DIR
    from views.multi_view import LOCK_PART_ENTRIES, PART_LABELS
    keys = ([label for _p, label in LOCK_PART_ENTRIES] + ["Whole view"]
            + list(PART_LABELS.values()))
    for path in _I18N_DIR.glob("*.json"):
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in keys:
            if key not in cat:
                continue
            same = [k for k, v in cat.items() if v == cat[key] and k != key]
            assert not same, (path.name, key, same)
