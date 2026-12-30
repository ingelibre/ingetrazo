# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Walkthrough (plugins/walkthrough, shipped inside IngeTrazo): the engineer walks the
open model in third person — on its floors and up its steps, stopped by
its walls, down off its edges — over the 0.6.6 games API, and leaves the
document exactly as it was."""
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QEvent, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QImage, QKeyEvent, QPainter  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication, QToolBar  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "plugins"))

_qapp = QApplication.instance() or QApplication([])


@pytest.fixture
def win(tmp_path, monkeypatch):
    store = tmp_path / "settings"
    store.mkdir()
    shared = next(m._settings_dir for n, m in list(sys.modules.items())
                  if n.endswith("conftest") and hasattr(m, "_settings_dir"))
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(store))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    import core.extensions as extensions
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1000, 700)
    w.show()
    _qapp.processEvents()
    # The 2D engineer of a new document is where he starts: the tests
    # about it place their own, the others start from the view.
    from core.insert import is_scale_figure
    sc = w.viewport.scene
    sc.groups[:] = [g for g in sc.groups if not is_scale_figure(g)]
    sc.version += 1
    yield w
    s = getattr(w.viewport, "_interactive_session", None)
    if s is not None:
        s.end("closed")
    for d in w.documents():             # nothing to ask on closing
        d.saved_content = d.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, shared)


def _box(mesh, lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = [V(x, y, z) for z in (z0, z1)
         for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    for f in ((0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
              (4, 5, 6, 7), (3, 2, 1, 0)):
        mesh.add_face([p[i] for i in f])


def _changed(win):
    vp = win.viewport
    vp.scene.version += 1
    if hasattr(vp, "notify_scene_changed"):
        vp.notify_scene_changed()


def _ext(win):
    from views.extension_api import ExtensionApp
    import walkthrough
    app = ExtensionApp(win, "walkthrough")
    walkthrough.setup(app)
    return app._walkthrough


def _key(win, key, pressed=True):
    kind = QEvent.KeyPress if pressed else QEvent.KeyRelease
    QApplication.sendEvent(win.viewport, QKeyEvent(kind, key, Qt.NoModifier))


def _frames(walk, n, dt=1 / 30):
    for _ in range(n):
        walk.session.step(dt)


def _play_on(win, ext, at=(0.0, 0.0, 0.0), toward=(0.0, 1.0), back=6.0,
             up=3.0, turned=True):
    """Start with the camera looking at ``at`` from behind, along
    ``toward``: he appears a little in front of it. He starts facing the
    camera; ``turned`` turns him round to face ``toward``, as after a first
    step, which is where most tests want him."""
    from views.extension_api import ExtensionApp
    app = ExtensionApp(win, "t")
    x, y, z = at
    app.place_camera((x - back * toward[0], y - back * toward[1], z + up), at)
    assert ext.play()
    if turned:
        ext.walk.heading = ext.walk.cam_yaw
    return ext.walk


def test_setup_puts_play_sit_and_exit_with_the_walkthrough_tools(win):
    """Integrated: the three buttons join Position Camera, Walk, Look Around
    and First Person in their toolbar and in the Camera menu; no toolbar or
    Extensions entry of their own."""
    ext = _ext(win)
    paseo = win.toolbars["walkthrough"]
    acts = [a for a in paseo.actions() if not a.isSeparator()]
    assert acts[:4] == [win._tool_actions[k] for k in
                        ("position_camera", "walk", "look_around",
                         "first_person")]
    assert acts[4:] == [ext.actions[k] for k in ("play", "sit", "exit")]
    camera = ext._camera_menu(win)
    assert camera is not None
    assert ext.actions["play"] in camera.actions()
    assert win.findChild(QToolBar, "walkthrough_toolbar") is None
    assert ext.t["play"] not in [a.text() for a in win._ext_menu.actions()]
    assert ext.actions["play"].isEnabled()
    assert not ext.actions["exit"].isEnabled()
    assert not ext.actions["sit"].isEnabled()
    for key in ("walkthrough_play", "walkthrough_sit", "walkthrough_exit"):
        assert not ext.actions[key.split("_")[1]].icon().isNull()
    import walkthrough
    assert walkthrough.TEXTS["es"]["name"] == "Recorrido"
    assert walkthrough.TEXTS["en"]["name"] == "Walkthrough"


def test_it_ships_inside_ingetrazo():
    from core import extensions
    assert "walkthrough" in [p.name for p in extensions.vendored_plugin_dirs()]


def test_he_starts_on_the_floor_facing_the_camera(win):
    _box(win.viewport.scene.mesh, (-10, -10, 0), (10, 10, 0.5))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0.0, 0.0, 0.5), turned=False)
    assert walk.playing and ext.playing
    assert walk.pos[2] == pytest.approx(0.5, abs=1e-3)
    assert abs(walk.pos[0]) < 0.1 and -1.0 < walk.pos[1] < 0.1
    assert abs(math.remainder(walk.heading + math.pi / 2, 2 * math.pi)) < 1e-6
    vp = win.viewport
    assert walk.draw in vp._ext_mesh_overlays
    assert walk.paint_help in vp._ext_overlays
    assert ext.actions["exit"].isEnabled() and not ext.actions["play"].isEnabled()
    _frames(walk, 10)
    assert walk.pos[2] == pytest.approx(0.5, abs=1e-3) and walk.on_ground
    tris, colors, normals = walk.draw(vp)
    assert tris.shape[1:] == (3, 3) and colors.shape == tris.shape
    assert normals.shape == tris.shape                  # smooth shading
    assert tris[..., 2].min() == pytest.approx(0.5, abs=0.02)


def test_dragging_turns_the_camera_and_a_plain_move_does_not(win):
    """Like a game's third-person camera: the pointer stays visible and
    free; only a drag with a button held turns the camera round him."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QMouseEvent
    _box(win.viewport.scene.mesh, (-10, -10, 0), (10, 10, 0.5))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0.0, 0.0, 0.5))
    vp = win.viewport
    assert not walk.session.capture_mouse

    def mouse(kind, x, y, buttons):
        button = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
        QApplication.sendEvent(vp, QMouseEvent(kind, QPointF(x, y), QPointF(x, y),
                                               button, buttons, Qt.NoModifier))

    yaw, pitch = walk.cam_yaw, walk.cam_pitch
    mouse(QEvent.MouseMove, 100, 100, Qt.NoButton)
    mouse(QEvent.MouseMove, 180, 140, Qt.NoButton)
    assert (walk.cam_yaw, walk.cam_pitch) == (yaw, pitch)
    mouse(QEvent.MouseButtonPress, 180, 140, Qt.LeftButton)
    mouse(QEvent.MouseMove, 230, 150, Qt.LeftButton)
    assert walk.cam_yaw == pytest.approx(yaw - 50 * 0.008)
    assert walk.cam_pitch == pytest.approx(pitch + 10 * 0.007)
    mouse(QEvent.MouseButtonRelease, 230, 150, Qt.NoButton)
    yaw = walk.cam_yaw
    mouse(QEvent.MouseMove, 300, 150, Qt.NoButton)
    assert walk.cam_yaw == yaw
    assert ext.playing                  # the clicks did not end or leave it


def test_w_walks_him_forward_until_a_wall_stops_him(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 4.0, 0.0), (10, 4.3, 2.6))            # the wall ahead
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    y0 = walk.pos[1]
    _key(win, Qt.Key_W)
    _frames(walk, 15)
    assert walk.pos[1] > y0 + 0.4                       # he walks
    assert walk.anim_speed > 0.8
    _frames(walk, 150)                                  # 5 s more
    assert 4.0 - 0.31 - 0.05 < walk.pos[1] < 4.0 - 0.29
    assert walk.anim_speed < 0.2                        # no marching on the spot
    _key(win, Qt.Key_W, False)
    # Shift runs.
    _key(win, Qt.Key_S)
    _key(win, Qt.Key_Shift)
    _frames(walk, 30)
    assert walk.speed == pytest.approx(3.5, abs=0.05)
    _key(win, Qt.Key_S, False)
    _key(win, Qt.Key_Shift, False)


def test_a_step_is_climbed_and_a_high_wall_is_not(win):
    from core.group import Group
    from core.mesh import Mesh
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    # A 0.30 m step, as a group (the walk uses groups' faces as well).
    step = Mesh()
    _box(step, (-1.0, 2.0, 0.0), (1.0, 6.0, 0.30))
    win.viewport.scene.groups.append(Group(mesh=step))
    _box(m, (3.0, 2.0, 0.0), (5.0, 6.0, 1.0))           # a 1 m wall
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    assert walk.pos[2] == pytest.approx(0.30, abs=1e-3) and walk.pos[1] > 2.5
    _key(win, Qt.Key_W, False)
    walk.session.end()
    walk = _play_on(win, ext, at=(4.0, -1.0, 0.0))
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    assert walk.pos[1] < 2.0 - 0.29


def test_he_falls_off_an_edge_to_the_floor_below(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))            # the ground floor
    _box(m, (-2, -3, 0.0), (2, 1.0, 3.0))               # a platform, 3 m up
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0.0, 0.0, 3.0))
    assert walk.pos[2] == pytest.approx(3.0, abs=1e-3)
    _key(win, Qt.Key_W)
    seen_air = False
    for _ in range(90):
        _frames(walk, 1)
        seen_air = seen_air or not walk.on_ground
    assert seen_air and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    assert walk.pos[1] > 1.0


def test_c_sits_him_down_and_up_again(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _frames(walk, 5)
    standing = walk.draw(win.viewport)[0][..., 2].max() - walk.pos[2]
    _key(win, Qt.Key_C)
    _key(win, Qt.Key_C, False)
    _frames(walk, 30)
    assert walk.seated and walk.sit_w == pytest.approx(1.0)
    assert ext.actions["sit"].isChecked()
    sitting = walk.draw(win.viewport)[0][..., 2].max() - walk.pos[2]
    assert sitting < standing - 0.5
    assert walk.draw(win.viewport)[0][..., 2].min() > walk.pos[2] - 0.03
    ext.actions["sit"].trigger()                       # the toolbar stands him up
    _frames(walk, 30)
    assert not walk.seated and walk.sit_w == pytest.approx(0.0)
    assert walk.draw(win.viewport)[0][..., 2].max() - walk.pos[2] == \
        pytest.approx(standing, abs=0.03)


def test_escape_ends_it_and_leaves_the_document_and_camera_as_they_were(win):
    vp = win.viewport
    m = vp.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 4.0, 0.0), (10, 4.3, 2.6))
    _changed(win)
    ext = _ext(win)
    from views.extension_api import ExtensionApp
    ExtensionApp(win, "t").place_camera((0, -6, 3), (0, 0, 0))
    eye = vp.camera.eye()
    undo = len(vp.history.undo_stack)
    version = vp.scene.version
    assert ext.play()
    walk = ext.walk
    _key(win, Qt.Key_W)
    _key(win, Qt.Key_C)
    _frames(walk, 60)
    _key(win, Qt.Key_Space)
    _frames(walk, 10)
    _key(win, Qt.Key_Escape)
    assert not walk.playing and not ext.playing
    assert walk.draw not in vp._ext_mesh_overlays
    assert walk.paint_help not in vp._ext_overlays
    assert walk.paint_map not in vp._ext_overlays
    assert ext.actions["play"].isEnabled() and not ext.actions["exit"].isEnabled()
    assert len(vp.history.undo_stack) == undo
    assert vp.scene.version == version
    assert (vp.camera.eye() - eye).length() < 1e-4
    # The toolbar's Exit does the same.
    assert ext.play()
    ext.actions["exit"].trigger()
    assert not ext.playing and walk.draw not in vp._ext_mesh_overlays


def test_the_camera_stays_in_front_of_a_wall_behind_him(win):
    from views.extension_api import ExtensionApp
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _frames(walk, 3)
    free = walk.cam_eff
    assert free == pytest.approx(walk.cam_dist, abs=1e-6)
    walk.session.end()
    # A wall 1.2 m behind where he will stand.
    _box(m, (-10, -2.0, 0.0), (10, -1.7, 3.0))
    _changed(win)
    walk = _play_on(win, ext, back=0.5, up=8.0)       # from over the wall
    # Following him, low behind his back (the start keeps the view above).
    walk._hold, walk.cam_pitch, walk.cam_dist = None, 0.30, 3.6
    walk.cam_yaw = math.pi / 2
    _frames(walk, 3)
    assert walk.cam_eff < 1.6
    app = ExtensionApp(win, "t")
    target, _d = walk._camera_ray()
    seg = walk.eye - target
    assert app.cast_ray(tuple(target), tuple(seg),
                        reach=float(np.linalg.norm(seg))) is None
    e = win.viewport.camera.eye()
    assert e.y() > -1.7                                 # this side of the wall


def test_the_engineer_is_an_adult_and_light():
    from walkthrough import engineer as E
    fig = E.Engineer()
    # Dressed, with the hard hat: still a light mesh for a frame.
    assert 8000 < fig.triangle_count < 20000
    tris = fig.triangles(fig.pose_frame(E.idle_pose(0.0)), (0, 0, 0), 0.0)
    height = tris[..., 2].max() - tris[..., 2].min()
    assert 1.68 <= height <= 1.72       # the library's 2D engineer: 1.70 m, hat and all
    assert tris[..., 2].min() == pytest.approx(0.0, abs=0.01)
    chin, crown = E.head_extent()
    assert 6.8 <= crown / (crown - chin) <= 8.2           # not a child's head
    # Broad shoulders: across the arms more than two heads wide (a child is
    # about one and a half).
    rest = fig.triangles(fig.pose_frame(E.idle_pose(0.0)), (0, 0, 0),
                         math.pi / 2)                   # facing +y: x across
    band = rest[(rest[..., 2] > 1.30).all(axis=1) & (rest[..., 2] < 1.45).all(axis=1)]
    width = band[..., 0].max() - band[..., 0].min()
    assert width > 1.9 * (crown - chin)
    # The poses keep him in one piece and on the floor: the gait places its
    # feet itself.
    # (running, both feet leave it for a moment).
    for pose, air in ((E.gait_pose(0.7, 0.0), 0.02),
                      (E.gait_pose(2.0, 0.0), 0.02),
                      (E.gait_pose(0.3, 1.0), 0.08)):
        t = fig.triangles(fig.pose_frame(pose, plant=False), (0, 0, 0), 0.0)
        assert -0.02 < t[..., 2].min() < air
        assert 1.60 < t[..., 2].max() < 1.86
    t = fig.triangles(fig.pose_frame(E.sit_pose(0.45), plant=False), (0, 0, 0), 0.0)
    assert t[..., 2].min() > -0.03 and t[..., 2].max() < 1.45
    t = fig.triangles(fig.pose_frame(E.sit_pose(0.0), plant=False), (0, 0, 0), 0.0)
    assert t[..., 2].min() > -0.03 and t[..., 2].max() < 1.05
    # Smooth normals, one per corner, of about unit length (the blended
    # skinning shortens them a little in a deep bend).
    n = np.linalg.norm(fig.normals, axis=2)
    assert fig.normals.shape == t.shape and abs(n.mean() - 1.0) < 0.1


def test_the_feet_do_not_skate():
    """While a foot stands on the floor (the captured walk and run, from
    the left heel strike) it stays put in the world: it goes back exactly
    as fast as he goes forward (the walker's cycle is the gait's stride),
    does not slide sideways and does not sink or float."""
    from walkthrough import engineer as E
    from walkthrough import walker as W
    for run, cycle in ((0.0, W.CYCLE_WALK), (1.0, W.CYCLE_RUN)):
        g = E.WALK if run == 0.0 else E.RUN
        assert g["stride"] == pytest.approx(cycle)
        ts = g["strike"] + np.linspace(0.25, 0.6, 8) * g["stance"]
        world, low, on_heel = [], [], []
        for t in ts:
            rots, pos = E.bone_matrices(E.gait_pose(t * 2 * math.pi, run))
            s = E.sole_points(rots, pos)[:2]               # left heel, toe
            k = int(s[1][2] < s[0][2])                     # the one down
            world.append(s[k] + [0.0, cycle * t, 0.0])
            low.append(s[k][2])
            on_heel.append(k == 0)
        world, on_heel = np.array(world), np.array(on_heel)
        for part in (on_heel, ~on_heel):                  # heel, then toe
            if part.sum() > 1:
                assert np.ptp(world[part, 1]) < 0.03       # no skating to notice
                assert np.ptp(world[part, 0]) < 0.01       # nor sliding aside
        # On the floor: as he runs, the foot comes down during the first
        # part of the stance as the clip tells it.
        assert np.all(np.abs(low) < (0.08 if run else 0.02))
    # A real gait: about 1.2 m/s walking, 3–4 m/s running, as captured.
    assert 1.0 < E.WALK["stride"] / E.WALK["period"] < 1.6
    assert 2.8 < E.RUN["stride"] / E.RUN["period"] < 4.5


def test_the_overlay_api_takes_smooth_normals():
    """``add_mesh_overlay`` providers may give (T, 3, 3) colours and
    normals: the walk's figure uses them for smooth shading."""
    from walkthrough import engineer as E
    fig = E.Engineer()
    tris = fig.triangles(fig.pose_frame(E.idle_pose(0.0)), (0, 0, 0), 0.0)
    assert fig.colors.shape == tris.shape and fig.colors.dtype == np.float32
    assert 0.0 <= fig.colors.min() and fig.colors.max() <= 1.0
    # The vest is orange and the hat white, somewhere on him.
    c = fig.colors.reshape(-1, 3)
    assert ((c[:, 0] > 0.9) & (c[:, 1] > 0.3) & (c[:, 1] < 0.55) & (c[:, 2] < 0.2)).any()
    assert ((c > 0.9).all(axis=1)).any()


def test_the_minimap_draws_the_plan_once(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 4.0, 0.0), (10, 4.3, 2.6))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _frames(walk, 20)
    mm = ext.minimap
    assert mm.image is not None and mm.builds == 1
    img = QImage(win.viewport.width(), win.viewport.height(),
                 QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    walk.paint_map(win.viewport, p)
    walk.paint_help(win.viewport, p)
    p.end()
    # The wall north of him is a dark line on the light floor of the plan.
    from walkthrough.minimap import PIXELS, SPAN
    cx, cy, _ = mm.centre
    row = int(PIXELS / 2 - (4.15 - cy) * PIXELS / SPAN)
    col = int(PIXELS / 2 - cx * PIXELS / SPAN)
    wall = mm.image.pixelColor(col, row)
    floor = mm.image.pixelColor(col, int(PIXELS / 2 - (2.0 - cy) * PIXELS / SPAN))
    assert floor.lightness() > 150 and wall.lightness() < 90


def test_a_frame_is_cheap(win):
    m = win.viewport.scene.mesh
    for i in range(30):
        for j in range(30):
            _box(m, (i * 2 - 30, j * 2 - 30, 0), (i * 2 - 29, j * 2 - 29, 2.0))
    _box(m, (-40, -40, -0.2), (40, 40, 0.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0.5, 0.5, 0.0))
    _key(win, Qt.Key_W)
    _frames(walk, 5)
    costs = []
    for _ in range(30):
        _frames(walk, 1)
        costs.append(walk.frame_ms)
    assert sorted(costs)[len(costs) // 2] < 25.0


def test_he_walks_up_a_flight_of_stairs(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    for k in range(8):                     # 0.18 m risers, 0.30 m treads
        _box(m, (-1.0, 1.0 + k * 0.3, 0.0), (1.0, 1.3 + k * 0.3, 0.18 * (k + 1)))
    _box(m, (-1.0, 3.4, 0.0), (1.0, 6.0, 1.44))          # the landing
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _key(win, Qt.Key_W)
    heights = []
    for _ in range(100):                                  # ~4.6 m
        _frames(walk, 1)
        heights.append(walk.pos[2])
    assert walk.pos[2] == pytest.approx(1.44, abs=1e-3)
    assert 3.5 < walk.pos[1] < 6.0
    assert max(np.diff(heights)) <= 0.18 + 1e-6           # one riser at a time


def _cat_ladder(mesh, y=2.0, top=3.0, width=0.5):
    """Rungs 3 cm thick every 0.30 m from 0.30 m up to ``top``, at ``y``,
    and a platform at ``top`` behind them."""
    z = 0.30
    while z < top - 0.05:
        _box(mesh, (-width / 2, y, z - 0.015), (width / 2, y + 0.03, z + 0.015))
        z += 0.30
    for sx in (-1, 1):                                   # the rails
        _box(mesh, (sx * width / 2, y, 0.0), (sx * (width / 2 + 0.04), y + 0.04, top + 1.0))
    _box(mesh, (-2.0, y + 0.08, top - 0.10), (2.0, y + 4.0, top))


def test_he_climbs_a_cat_ladder_onto_the_platform_and_back_down(win):
    from walkthrough import engineer as E
    if E.CLIMB is None:
        pytest.skip("this motion has no climbing")
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _cat_ladder(m)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _key(win, Qt.Key_W)
    _frames(walk, 60)
    assert walk.climb is not None                        # on the ladder
    assert walk.pos[1] < 2.0 - 0.2                       # in front of it
    z = []
    for _ in range(30 * 12):
        _frames(walk, 1)
        z.append(walk.pos[2])
        if walk.climb is None:
            break
    _key(win, Qt.Key_W, False)
    assert walk.climb is None and walk.on_ground         # off at the top
    assert walk.pos[2] == pytest.approx(3.0, abs=1e-3) and walk.pos[1] > 2.1
    assert min(np.diff(z[:-1])) >= 0.0                   # up all the way
    _frames(walk, 30)
    assert walk.pos[2] == pytest.approx(3.0, abs=1e-3)   # standing there


def test_a_wall_is_not_a_ladder(win):
    from walkthrough import engineer as E
    if E.CLIMB is None:
        pytest.skip("this motion has no climbing")
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-2.0, 2.0, 0.0), (2.0, 2.2, 3.0))           # a wall
    _box(m, (3.0, 2.0, 0.0), (5.0, 4.0, 0.75))           # a table-high block
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    assert walk.climb is None and walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    _key(win, Qt.Key_W, False)
    walk.session.end()
    walk = _play_on(win, ext, at=(4.0, -1.0, 0.0))
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    assert walk.climb is None and walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def test_he_climbs_down_and_lets_go(win):
    from walkthrough import engineer as E
    if E.CLIMB is None:
        pytest.skip("this motion has no climbing")
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _cat_ladder(m)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    _key(win, Qt.Key_W)
    _frames(walk, 30 * 3)
    _key(win, Qt.Key_W, False)
    assert walk.climb is not None and walk.pos[2] > 0.4
    _key(win, Qt.Key_S)
    for _ in range(30 * 8):
        _frames(walk, 1)
        if walk.climb is None:
            break
    assert walk.climb is None and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    _key(win, Qt.Key_S, False)
    _key(win, Qt.Key_W)
    _frames(walk, 30 * 2)
    _key(win, Qt.Key_W, False)
    assert walk.climb is not None
    _key(win, Qt.Key_Space)
    _key(win, Qt.Key_Space, False)
    _frames(walk, 60)
    assert walk.climb is None and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


# ---- the 2D engineer becomes him ---------------------------------------------------

def test_he_greets_and_looks_at_the_plan(win):
    """G and P (Marco's clips, 17-12): once, standing; a step ends them."""
    from walkthrough import engineer as E
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _changed(win)
    walk = _play_on(win, _ext(win))
    hand = E.BONE_INDEX["hand_r"]
    _key(win, Qt.Key_G)
    _key(win, Qt.Key_G, False)
    highs = []
    for _ in range(60):
        _frames(walk, 1)
        highs.append(walk._frame[1][hand][2])
    assert max(highs) > 1.5                              # a hand up
    assert len(walk.draw(None)[0]) == len(walk.figure.colors)
    _key(win, Qt.Key_P)                                  # then the plan
    _key(win, Qt.Key_P, False)
    _frames(walk, 60)
    assert walk.gesture[0] == "plan"
    tris, colors, normals = walk.draw(None)
    assert len(tris) == len(colors) == len(normals) > len(walk.figure.colors)
    sheet = tris[len(walk.figure.colors):].reshape(-1, 3) - walk.pos
    assert 0.8 < sheet[:, 2].min() and sheet[:, 2].max() < 1.3
    at = walk.pos.copy()
    _key(win, Qt.Key_W)                                  # a step: away with it
    _frames(walk, 20)
    _key(win, Qt.Key_W, False)
    assert walk.gesture is None and walk.pos[1] > at[1] + 0.2
    assert len(walk.draw(None)[0]) == len(walk.figure.colors)
    _key(win, Qt.Key_C)                                  # seated: not now
    _key(win, Qt.Key_C, False)
    _frames(walk, 60)
    _key(win, Qt.Key_G)
    assert walk.seated and walk.gesture is None


def _leaning_ladder(mesh, lean=0.27, rungs=11, gap=0.24, width=0.44, y=2.0):
    """A hand ladder leaning away (+y), on two rails."""
    for i in range(1, rungs + 1):
        z = gap * i
        _box(mesh, (-width / 2, y + lean * z, z - 0.01),
             (width / 2, y + lean * z + 0.03, z + 0.015))
    top = gap * rungs + 0.15
    for sx in (-1, 1):
        x0, x1 = sorted((sx * width / 2, sx * (width / 2 + 0.06)))
        a = [V(x, y - 0.02, 0.0) for x in (x0, x1)]
        b = [V(x, y - 0.02 + lean * top, top) for x in (x1, x0)]
        mesh.add_face(a + b)
        mesh.add_face([v + V(0, 0.06, 0) for v in a + b])


@pytest.mark.parametrize("aside, askew", [(0.0, 0.0), (0.24, 0.0), (-0.24, 0.0),
                                          (0.0, 0.3)])
def test_he_climbs_a_leaning_ladder_along_it(win, aside, askew):
    """Marco's hand ladders (17-12): they lean, and he came at a rail."""
    from walkthrough.walker import CLIMB_GAP
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _leaning_ladder(m)
    _changed(win)
    walk = _play_on(win, _ext(win), toward=(math.sin(askew), math.cos(askew)),
                    at=(aside - math.sin(askew), 1.0, 0.0))
    walk.pos[:2] = (aside - math.sin(askew) * 1.2, 0.9)
    _key(win, Qt.Key_W)
    _frames(walk, 45)
    assert walk.climb is not None and walk.pole is None
    _frames(walk, 30 * 5)
    assert walk.lean == pytest.approx(0.27, abs=0.03)
    assert abs(walk.pos[0]) < 0.06                       # on its middle
    assert math.sin(walk.heading) > 0.99                 # square to it
    x, y, z = walk.pos
    assert z == pytest.approx(0.24 * 11 - 0.80, abs=0.06)   # it is at his waist
    from walkthrough import engineer as E
    for b in ("hand_l", "hand_r"):                       # his hands on it
        assert walk._frame[1][E.BONE_INDEX[b]][2] < 1.0
    away = 2.0 + 0.27 * z - y                            # at arm's length of it
    assert away == pytest.approx(CLIMB_GAP * math.hypot(1, 0.27), abs=0.04)
    _key(win, Qt.Key_W, False)
    _key(win, Qt.Key_S)
    _frames(walk, 30 * 6)
    assert walk.climb is None and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    at = walk.pos.copy()                                 # S held still: he waits
    _frames(walk, 10)
    assert np.allclose(walk.pos, at, atol=1e-4)
    _key(win, Qt.Key_S, False)
    _key(win, Qt.Key_W)                                  # and up again at once
    _frames(walk, 8)
    assert walk.climb is not None
    _key(win, Qt.Key_W, False)
    _key(win, Qt.Key_Space)
    _key(win, Qt.Key_Space, False)
    _frames(walk, 30)
    _key(win, Qt.Key_S)                                  # away from it
    _frames(walk, 20)
    _key(win, Qt.Key_S, False)
    assert walk.climb is None and walk.pos[1] < at[1] - 0.2


def test_taking_hold_of_a_ladder_he_does_not_jump(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _leaning_ladder(m)
    _changed(win)
    walk = _play_on(win, _ext(win))
    walk.pos[:2] = (0.15, 1.0)
    _key(win, Qt.Key_W)
    last = walk.pos.copy()
    for _ in range(60):
        _frames(walk, 1)
        assert np.linalg.norm(walk.pos - last) < 0.06
        last = walk.pos.copy()
    assert walk.climb is not None and walk.pos[2] > 0.2


def test_onto_a_step_stool_he_climbs(win):
    """It carried him up standing (Marco, 17-12): his legs climb now."""
    from walkthrough import engineer as E
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _leaning_ladder(m, lean=0.15, rungs=3, gap=0.21)
    _box(m, (-0.25, 2.12, 0.80), (0.25, 2.55, 0.83))
    _changed(win)
    walk = _play_on(win, _ext(win))
    walk.pos[:2] = (0.0, 1.2)
    _key(win, Qt.Key_W)
    knees, frames = [], 0
    for _ in range(120):
        _frames(walk, 1)
        if walk._mount is not None:
            frames += 1
            bones = walk._frame[1]
            knees.append(abs(bones[E.BONE_INDEX["foot_l"]][2]
                             - bones[E.BONE_INDEX["foot_r"]][2]))
        elif frames:
            break
    _key(win, Qt.Key_W, False)
    assert walk.on_ground and walk.pos[2] == pytest.approx(0.83, abs=1e-3)
    assert frames > 30                                   # over a second
    assert max(knees) > 0.15                             # one foot, then the other


def test_he_goes_up_a_spiral_stair(win):
    """Twenty degrees and 22 cm a step, 75 cm long: his legs met the second
    step on, and from under it looks like a ladder's rungs."""
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    step = math.radians(20.0)
    for i in range(12):
        a, z = step * i, 0.217 * (i + 1)
        ring = [(r * math.cos(b), r * math.sin(b))
                for r, b in ((0.1, a), (0.78, a), (0.78, a + step + 0.02),
                             (0.1, a + step + 0.02))]
        m.add_face([V(x, y, z) for x, y in ring])
        m.add_face([V(x, y, z - 0.035) for x, y in reversed(ring)])
        for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
            m.add_face([V(ax, ay, z - 0.035), V(bx, by, z - 0.035), V(bx, by, z),
                        V(ax, ay, z)])
    _changed(win)
    walk = _play_on(win, _ext(win))
    walk.pos[:] = (0.52, -0.35, 0.0)
    _key(win, Qt.Key_W)
    for _ in range(30 * 8):
        t = math.atan2(walk.pos[1], walk.pos[0]) + 0.45
        to = np.array([0.53 * math.cos(t), 0.53 * math.sin(t)]) - walk.pos[:2]
        walk.cam_yaw = math.atan2(to[1], to[0])
        _frames(walk, 1)
        assert walk.climb is None
        if walk.pos[2] > 2.5:
            break
    _key(win, Qt.Key_W, False)
    assert walk.pos[2] == pytest.approx(0.217 * 12, abs=0.01)


def _flagpole(mesh, x=0.0, y=2.0, top=5.6, r=0.025, sides=16, base=0.0):
    ring = [(x + r * math.cos(2 * math.pi * i / sides),
             y + r * math.sin(2 * math.pi * i / sides)) for i in range(sides)]
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        mesh.add_face([V(ax, ay, base), V(bx, by, base), V(bx, by, top), V(ax, ay, top)])
    mesh.add_face([V(px, py, top) for px, py in ring])


@pytest.mark.parametrize("r, aside", [(0.025, 0.0), (0.025, 0.07), (0.06, -0.05),
                                      (0.11, 0.0)])
def test_he_climbs_a_pole_he_pushes_against_and_comes_back_down(win, r, aside):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _flagpole(m, r=r)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[0] = aside
    _key(win, Qt.Key_W)
    _frames(walk, 75)
    assert walk.pole is not None
    assert walk.pole["radius"] == pytest.approx(r, abs=0.006)
    assert np.allclose(walk.pole["axis"], (0.0, 2.0), atol=0.01)
    z = []
    for _ in range(30 * 16):
        _frames(walk, 1)
        z.append(walk.pos[2])
    assert min(np.diff(z)) >= 0.0 and walk.pole is not None
    assert 3.4 < z[-1] < 5.6 - 1.75 and z[-1] == z[-30]      # his hands under its top
    assert np.allclose(np.hypot(*(walk.pos[:2] - (0.0, 2.0))), 0.20 + r, atol=0.01)
    _key(win, Qt.Key_W, False)
    _key(win, Qt.Key_S)
    for _ in range(30 * 14):
        _frames(walk, 1)
        if walk.pole is None:
            break
    _key(win, Qt.Key_S, False)
    assert walk.pole is None and walk.climb is None and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def test_he_goes_round_a_pole_and_lets_go(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _flagpole(m)
    _changed(win)
    walk = _play_on(win, _ext(win))
    _key(win, Qt.Key_W)
    _frames(walk, 30 * 5)
    _key(win, Qt.Key_W, False)
    up = walk.pos[2]
    assert up > 0.5
    was = walk.heading
    _key(win, Qt.Key_D)
    _frames(walk, 30)
    _key(win, Qt.Key_D, False)
    turned = (walk.heading - was + math.pi) % (2 * math.pi) - math.pi
    assert turned == pytest.approx(1.6, abs=0.06)
    assert walk.pos[2] == up
    _frames(walk, 30)
    assert walk.pos[2] == up                              # he holds on
    _key(win, Qt.Key_Space)
    _key(win, Qt.Key_Space, False)
    _frames(walk, 60)
    assert walk.pole is None and walk.on_ground
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


@pytest.mark.parametrize("what", ["wall", "wall end", "door frame", "fence",
                                  "thick column", "low post", "door leaf"])
def test_what_is_not_a_pole_is_not_climbed(win, what):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    if what == "wall":
        _box(m, (-2.0, 2.0, 0.0), (2.0, 2.2, 3.0))
    elif what == "wall end":
        _box(m, (-0.075, 2.0, 0.0), (0.075, 5.0, 3.0))
    elif what == "door frame":
        _box(m, (-0.05, 2.0, 0.0), (0.05, 2.1, 3.0))
        _box(m, (0.05, 2.03, 0.0), (2.0, 2.08, 3.0))
    elif what == "fence":
        for i in range(-12, 13):
            _box(m, (i * 0.12 - 0.01, 2.0, 0.0), (i * 0.12 + 0.01, 2.02, 3.0))
    elif what == "thick column":
        _box(m, (-0.15, 2.0, 0.0), (0.15, 2.3, 3.0))
    elif what == "low post":
        _box(m, (-0.05, 2.0, 0.0), (0.05, 2.1, 1.6))
    else:
        _box(m, (-0.02, 2.0, 0.0), (0.02, 2.9, 3.0))
    _changed(win)
    walk = _play_on(win, _ext(win))
    _key(win, Qt.Key_W)
    for _ in range(120):
        _frames(walk, 1)
        assert walk.climb is None
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def test_on_a_pole_his_hands_and_feet_stay_put_while_they_hold():
    """The pole goes by under him as he rises: what holds it does not slide."""
    from walkthrough import engineer as E
    at = {b: [] for b in ("hand_l", "hand_r", "foot_l", "foot_r")}
    us = np.linspace(0.0, 1.0, 41)
    for u in us:
        rots, pos = E.bone_matrices(E.pole_pose(2 * math.pi * min(u, 0.9999), 0.03))
        for b in at:
            at[b].append(pos[E.BONE_INDEX[b]] + [0.0, 0.0, E.POLE["rise"] * u])
    for b, (a, z) in {"hand_l": (0.0, 0.47), "hand_r": (0.0, 0.73),
                      "foot_l": (0.51, 1.0), "foot_r": (0.51, 1.0)}.items():
        held = np.array(at[b])[(us >= a) & (us <= z)]
        assert np.ptp(held, axis=0).max() < 0.02, b
        moved = np.array(at[b])
        assert moved[-1][2] - moved[0][2] == pytest.approx(E.POLE["rise"], abs=0.02)


def _figure(win, at):
    """The 2D engineer a new document carries, standing at ``at``."""
    from core import scale_figure
    from core.group import make_billboard_group
    from core.paths import app_root
    g = make_billboard_group(
        str(app_root() / "resources" / "components" / "ingeniero.png"),
        1.70, "Ingeniero", 0.4, position=V(*at))
    scale_figure.mark(g)
    win.viewport.scene.groups.append(g)
    _changed(win)
    return g


def test_the_2d_engineer_becomes_him_and_comes_back_after(win):
    vp = win.viewport
    _box(vp.scene.mesh, (-10, -10, -0.2), (10, 10, 0.0))
    _box(vp.scene.mesh, (3.0, 3.0, 0.0), (5.0, 5.0, 0.45))    # a dais
    g = _figure(win, (4.0, 4.0, 0.45))
    _changed(win)
    saved = vp.scene.content_version
    ext = _ext(win)
    walk = _play_on(win, ext)                     # the view looks at the origin
    assert walk.pos[:2] == pytest.approx([4.0, 4.0], abs=0.02)
    assert walk.pos[2] == pytest.approx(0.45, abs=1e-3)
    assert g.hidden and not vp.scene.entity_visible(g)
    _frames(walk, 5)
    assert walk.pos[2] == pytest.approx(0.45, abs=1e-3)
    _key(win, Qt.Key_Escape)
    _key(win, Qt.Key_Escape, False)
    assert not walk.playing
    assert not g.hidden and vp.scene.entity_visible(g)
    assert vp.scene.content_version == saved      # nothing to save
    assert g in vp.scene.groups


def test_going_to_another_tab_ends_the_walk(win):
    """He went along to the next project, and walked there too (16-12)."""
    vp, first = win.viewport, win._doc
    _box(vp.scene.mesh, (-10, -10, -0.2), (10, 10, 0.0))
    g = _figure(win, (4.0, 4.0, 0.0))
    _changed(win)
    saved = vp.scene.content_version
    ext = _ext(win)
    yaw, distance = vp.camera.yaw, vp.camera.distance
    assert ext.play()
    _frames(ext.walk, 5)
    assert g.hidden and vp._ext_mesh_overlays
    win._on_new_tab()
    other = win.viewport
    assert other is not vp
    assert not ext.playing
    assert ext.walk.draw not in other._ext_mesh_overlays
    assert ext.walk.paint_help not in other._ext_overlays
    assert not g.hidden and vp.scene.content_version == saved
    assert (vp.camera.yaw, vp.camera.distance) == (yaw, distance)
    win.activate_document(first)
    assert win.viewport is vp and not ext.playing
    assert ext.play()                             # and it can start again
    ext.stop()


def test_of_two_figures_he_takes_the_one_in_the_middle_of_the_view(win):
    vp = win.viewport
    _box(vp.scene.mesh, (-30, -30, -0.2), (30, 30, 0.0))
    far = _figure(win, (25.0, -25.0, 0.0))
    near = _figure(win, (0.3, 0.5, 0.0))
    ext = _ext(win)
    walk = _play_on(win, ext)
    assert walk.pos[:2] == pytest.approx([0.3, 0.5], abs=0.02)
    assert near.hidden and not far.hidden
    ext.stop()
    assert not near.hidden


def test_a_hidden_figure_stays_out_of_it(win):
    vp = win.viewport
    _box(vp.scene.mesh, (-10, -10, -0.2), (10, 10, 0.0))
    g = _figure(win, (4.0, 4.0, 0.0))
    g.hidden = True
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    assert np.hypot(walk.pos[0] - 4.0, walk.pos[1] - 4.0) > 1.0
    ext.stop()
    assert g.hidden                               # left as the user had it


# ---- a bench he looks at ------------------------------------------------------------

def _bench(mesh, x0, y0, x1, y1, top=0.45):
    """A bench: a slab ``top`` high on two thin legs, open underneath."""
    _box(mesh, (x0, y0, top - 0.05), (x1, y1, top))
    for x in (x0 + 0.05, x1 - 0.10):
        _box(mesh, (x, y0 + 0.05, 0.0), (x + 0.05, y1 - 0.05, top - 0.05))


@pytest.mark.parametrize("askew", [0.0, 0.35])
def test_c_turns_him_round_and_sits_him_on_the_bench_he_looks_at(win, askew):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _bench(m, -1.0, 1.6, 1.0, 2.0)                # its front edge at y = 1.6
    _changed(win)
    ext = _ext(win)
    toward = (math.sin(askew), math.cos(askew))
    walk = _play_on(win, ext, at=(-0.9 * toward[0] + 0.0, 0.6, 0.0),
                    toward=toward)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _frames(walk, 2)
    _key(win, Qt.Key_C)
    _key(win, Qt.Key_C, False)
    assert walk.to_seat is not None
    for _ in range(240):
        _frames(walk, 1)
        if walk.seated and walk.sit_w >= 1.0:
            break
    assert walk.seated and walk.sit_w == pytest.approx(1.0)
    # His back to the bench (facing −y), square to it even looked at askew.
    assert abs(math.remainder(walk.heading + math.pi / 2, 2 * math.pi)) < 0.08
    assert walk.seat == pytest.approx(0.45, abs=0.01)
    from walkthrough.engineer import BONE_INDEX
    pelvis = walk._frame[1][BONE_INDEX["pelvis"]]
    hips_y = walk.pos[1] - pelvis[1]              # facing −y: forward is −y
    assert 1.65 < hips_y < 1.95                   # the hips over the slab
    tris = walk.draw(win.viewport)[0]
    hips = tris[..., 2].min()
    assert hips > -0.03                           # nothing under the floor
    assert ext.actions["sit"].isChecked()
    _key(win, Qt.Key_C)                           # C again: up
    _key(win, Qt.Key_C, False)
    _frames(walk, 40)
    assert not walk.seated and walk.sit_w == pytest.approx(0.0)


def test_on_a_slatted_bench_his_calves_stay_in_front_of_it(win):
    """The gaps between its slats are not its edge: he sat 12 cm too far
    back, a calf through the front slat (the benches of a real square)."""
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    for y in (1.60, 1.72, 1.82, 1.92):             # the front one 4 cm apart
        _box(m, (-0.9, y, 0.42), (0.9, y + 0.08, 0.46))
    _box(m, (-0.9, 2.06, 0.55), (0.9, 2.10, 0.90))    # its backrest
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.7, 0.0)
    seat = walk._find_seat()
    assert seat is not None and seat["backrest"]
    from walkthrough.engineer import SIT_BACK
    hips = seat["feet"][1] + SIT_BACK["down"]         # facing −y
    assert hips == pytest.approx(1.60 + 0.15, abs=0.03)


def test_seated_his_hands_rest_on_his_thighs_and_nothing_jumps():
    """The captured loop is someone talking, a hand in the air: at rest both
    lie on his thighs. And sitting down runs into that loop, and out of it,
    without a cut (his trunk jumped 18 cm in one frame)."""
    from walkthrough import engineer as E
    at = E.BONE_INDEX
    for seat in (0.40, 0.46, 0.55):
        for t in (0.0, 2.0, 5.0, 8.0):
            _r, pos = E.bone_matrices(E.sit_pose(seat, t))
            for s in "lr":
                hip, knee = pos[at["thigh_" + s]], pos[at["calf_" + s]]
                hand = pos[at["hand_" + s]]
                axis = (knee - hip) / np.linalg.norm(knee - hip)
                along = float((hand - hip) @ axis)
                off = np.linalg.norm(hand - hip - axis * along)
                assert 0.08 < along < 0.3 and off < 0.17
    n = 54                                            # 0.9 s at 60 a second
    for rising in (False, True):
        steps = [(3.0 + i / 60, i / n) for i in range(n + 1)]
        if rising:
            steps = [(3.0 + i / 60, 1.0 - i / n) for i in range(n + 1)]
        joints = np.array([E.bone_matrices(E.sit_pose(
            0.46, t, settle, rising=rising))[1] for t, settle in steps])
        moved = np.linalg.norm(np.diff(joints, axis=0), axis=2)
        assert moved.max() < 0.09


def test_c_with_no_seat_in_sight_sits_him_where_he_stands(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _bench(m, -1.0, -3.0, 1.0, -2.6)              # behind him: not looked at
    _box(m, (-1.0, 1.5, 0.0), (1.0, 2.1, 0.75))   # a table-high block ahead
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    before = walk.pos.copy()
    walk.toggle_sit()
    assert walk.to_seat is None and walk.seated
    _frames(walk, 30)
    assert walk.pos == pytest.approx(before, abs=1e-6)


def test_a_bench_under_a_table_top_is_not_a_seat(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _bench(m, -1.0, 1.6, 1.0, 2.0)
    _box(m, (-1.2, 1.4, 1.00), (1.2, 2.2, 1.05))  # a slab just over it
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    assert walk._find_seat() is None


def test_a_step_cancels_the_way_to_the_seat(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _bench(m, -1.0, 2.0, 1.0, 2.4)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    walk.toggle_sit()
    assert walk.to_seat is not None
    _frames(walk, 5)
    _key(win, Qt.Key_A)
    _frames(walk, 2)
    _key(win, Qt.Key_A, False)
    assert walk.to_seat is None and not walk.seated


# ---- stairs and ramps ------------------------------------------------------------------

@pytest.mark.parametrize("rise,tread", [(0.15, 0.32), (0.18, 0.28),
                                        (0.20, 0.25), (0.22, 0.22)])
def test_he_walks_up_and_down_stairs_of_every_kind(win, rise, tread):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    n = 8
    for k in range(n):
        _box(m, (-1.0, 1.0 + k * tread, 0.0),
             (1.0, 1.0 + (k + 1) * tread, rise * (k + 1)))
    top = rise * n
    end = 1.0 + n * tread
    _box(m, (-1.0, end, 0.0), (1.0, end + 3.0, top))        # the landing
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.3, 0.0)
    _key(win, Qt.Key_W)
    for _ in range(150):
        _frames(walk, 1)
        if walk.pos[1] > end + 0.5:
            break
    _key(win, Qt.Key_W, False)
    assert walk.pos[2] == pytest.approx(top, abs=1e-3), (rise, tread)
    assert walk.pos[1] > end + 0.5
    # The body rises with him, a little behind his feet, not in jumps.
    _frames(walk, 15)
    assert walk.draw_z == pytest.approx(top, abs=0.01)
    _key(win, Qt.Key_S)                                     # and down again
    for _ in range(200):
        _frames(walk, 1)
        if walk.pos[1] < 0.5:
            break
    _key(win, Qt.Key_S, False)
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def _ramp(mesh, y0, y1, h, width=2.0):
    """A solid ramp from the floor at ``y0`` up to ``h`` at ``y1``."""
    x0, x1 = -width / 2, width / 2
    a, b = [V(x0, y0, 0), V(x1, y0, 0), V(x1, y1, 0), V(x0, y1, 0)], \
        [V(x0, y1, h), V(x1, y1, h)]
    mesh.add_face([a[3], a[2], a[1], a[0]])                   # under
    mesh.add_face([a[0], a[1], b[1], b[0]])                   # the slope
    mesh.add_face([a[1], a[2], b[1]])
    mesh.add_face([a[3], a[0], b[0]])
    mesh.add_face([a[2], a[3], b[0], b[1]])                   # the back


@pytest.mark.parametrize("slope", [0.08, 0.30, 0.70])
def test_he_walks_up_a_ramp(win, slope):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    length = 3.0
    h = slope * length
    _ramp(m, 1.0, 1.0 + length, h)
    _box(m, (-1.0, 1.0 + length, 0.0), (1.0, 7.0 + length, h))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.3, 0.0)
    _key(win, Qt.Key_W)
    zs = []
    for _ in range(150):
        _frames(walk, 1)
        zs.append(walk.pos[2])
        if walk.pos[1] > 1.0 + length + 0.6:
            break
    _key(win, Qt.Key_W, False)
    assert walk.pos[2] == pytest.approx(h, abs=1e-3)
    assert walk.on_ground
    assert max(np.diff(zs)) < 0.15                            # no leaps


def test_a_steep_slope_stops_him(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _ramp(m, 1.0, 2.0, 2.0)                                     # 63°
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.3, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 60)
    _key(win, Qt.Key_W, False)
    assert walk.pos[2] < 0.4


# ---- E: through a wall or a door ------------------------------------------------------

def test_holding_e_takes_him_through_a_wall_and_letting_go_stops_him(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 2.0, 0.0), (10, 2.2, 2.6))                    # a wall
    _box(m, (-10, 6.0, 0.0), (10, 6.2, 2.6))                    # another
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 60)
    assert walk.pos[1] < 2.0 - 0.25                             # stopped
    _key(win, Qt.Key_E)
    for _ in range(90):
        _frames(walk, 1)
        if walk.pos[1] > 3.0:
            break
    assert walk.pos[1] > 2.2 and walk.pos[2] == pytest.approx(0.0, abs=1e-3)
    _key(win, Qt.Key_E, False)
    _frames(walk, 120)                                          # on to the next
    _key(win, Qt.Key_W, False)
    assert 2.2 < walk.pos[1] < 6.0 - 0.25


def test_e_does_not_take_him_into_a_thick_mass(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 2.0, 0.0), (10, 5.0, 2.6))                    # 3 m of rock
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_E)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    _key(win, Qt.Key_W, False)
    _key(win, Qt.Key_E, False)
    assert walk.pos[1] < 2.0 - 0.25


def test_e_takes_him_through_a_closed_door_in_a_wall(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 2.0, 0.0), (-0.45, 2.15, 2.6))               # the wall
    _box(m, (0.45, 2.0, 0.0), (10, 2.15, 2.6))
    _box(m, (-0.45, 2.0, 2.1), (0.45, 2.15, 2.6))              # the lintel
    _box(m, (-0.45, 2.05, 0.0), (0.45, 2.09, 2.1))             # the leaf
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 45)
    assert walk.pos[1] < 2.0 - 0.25                             # shut
    _key(win, Qt.Key_E)
    _frames(walk, 45)
    _key(win, Qt.Key_E, False)
    _key(win, Qt.Key_W, False)
    assert walk.pos[1] > 2.4


def test_let_go_of_e_inside_the_wall_he_still_comes_out(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 2.0, 0.0), (10, 2.4, 2.6))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 1.6, 0.0)
    _key(win, Qt.Key_E)
    _key(win, Qt.Key_W)
    for _ in range(60):
        _frames(walk, 1)
        if 2.05 < walk.pos[1] < 2.35:
            break
    assert 2.0 < walk.pos[1] < 2.4                              # inside it
    _key(win, Qt.Key_E, False)
    _key(win, Qt.Key_W, False)
    walk.cam_yaw += 1.2                                         # turned askew
    _key(win, Qt.Key_S)                                         # back out
    _frames(walk, 60)
    _key(win, Qt.Key_S, False)
    assert walk.pos[1] < 2.0 - 0.25 and walk._passage is None


# ---- shipped inside IngeTrazo --------------------------------------------------------

def test_the_window_loads_it_into_the_walkthrough_toolbar(tmp_path, monkeypatch,
                                                          vendored_extensions):
    """The real start: the included package is discovered and set up after
    the window is shown, and its buttons land in the Walkthrough toolbar."""
    store = tmp_path / "settings"
    store.mkdir()
    shared = next(m._settings_dir for n, m in list(sys.modules.items())
                  if n.endswith("conftest") and hasattr(m, "_settings_dir"))
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(store))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    import core.extensions as extensions
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    from views.main_window import MainWindow
    w = MainWindow()
    try:
        w.show()
        import time
        end = time.monotonic() + 20.0
        bar = w.toolbars["walkthrough"]
        names = lambda: [a.text() for a in bar.actions()]  # noqa: E731
        import walkthrough
        play = {t["play"] for t in walkthrough.TEXTS.values()}
        while time.monotonic() < end and not play & set(names()):
            _qapp.processEvents()
            time.sleep(0.02)
        assert play & set(names())
        assert w.findChild(QToolBar, "walkthrough_toolbar") is None
    finally:
        w._saved_version = w.viewport.scene.version
        w.close()
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, shared)


def test_a_newer_user_copy_runs_instead_of_the_included_one(tmp_path):
    import shutil
    from core import extensions
    from core.paths import app_root
    shipped = app_root() / "plugins"
    user = tmp_path / "walkthrough"
    shutil.copytree(shipped / "walkthrough", user,
                    ignore=shutil.ignore_patterns("__pycache__"))
    init = user / "__init__.py"
    init.write_text(init.read_text("utf-8").replace(
        '__version__ = "1.0"', '__version__ = "1.0.1"'), "utf-8")
    plugins, _ = extensions.discover_plugins([shipped, tmp_path])
    found = [p for p in plugins if p.stem == "walkthrough"]
    assert len(found) == 1 and found[0].path.parent == user


def test_he_sits_with_his_back_to_the_backrest_whichever_side_he_comes_from(win):
    """A chair seen from its side or its back: he sits facing away from
    its backrest, not on its edge nearest to him."""
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    # A chair at (0, 1.5): seat 0.45 m square, backrest along its +x side.
    _box(m, (-0.225, 1.275, 0.40), (0.225, 1.725, 0.45))
    for cx, cy in ((-0.2, 1.3), (0.15, 1.3), (-0.2, 1.65), (0.15, 1.65)):
        _box(m, (cx, cy, 0.0), (cx + 0.05, cy + 0.05, 0.40))
    _box(m, (0.185, 1.275, 0.45), (0.225, 1.725, 1.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.6, 0.0)                  # at the chair's side
    seat = walk._find_seat()
    assert seat is not None and seat["backrest"]
    assert abs(math.remainder(seat["heading"] - math.pi, 2 * math.pi)) < 0.1
    walk.toggle_sit()
    for _ in range(300):
        _frames(walk, 1)
        if walk.seated and walk.sit_w >= 1.0:
            break
    assert walk.seated
    from walkthrough.engineer import BONE_INDEX
    pelvis = walk._frame[1][BONE_INDEX["pelvis"]]
    hips_x = walk.pos[0] - pelvis[1]               # facing −x
    assert -0.2 < hips_x < 0.18


def test_a_block_beside_a_bench_loses_to_the_bench(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-0.3, 1.0, 0.0), (0.3, 1.5, 0.45))      # a plinth, nearer
    _bench(m, -0.9, 1.8, 0.9, 2.2)                   # a bench behind it…
    _box(m, (-0.9, 2.15, 0.45), (0.9, 2.2, 0.95))    # …with a backrest
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.6, 0.3, 0.0)
    seat = walk._find_seat()
    assert seat is not None and seat["backrest"]


# ---- his body is solid --------------------------------------------------------------

def _table(mesh, x0, y0, x1, y1, top=0.75):
    _box(mesh, (x0, y0, top - 0.03), (x1, y1, top))
    for x, y in ((x0, y0), (x1 - 0.05, y0), (x0, y1 - 0.05), (x1 - 0.05, y1 - 0.05)):
        _box(mesh, (x, y, 0.0), (x + 0.05, y + 0.05, top - 0.03))


@pytest.mark.parametrize("thing", ["table", "post", "beam", "bench", "rail"])
def test_he_does_not_walk_into_things(win, thing):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    if thing == "table":
        _table(m, -0.8, 2.0, 0.8, 2.9)
    elif thing == "post":
        _box(m, (0.10, 2.0, 0.0), (0.16, 2.06, 3.0))       # off his middle
    elif thing == "beam":
        _box(m, (-3, 2.0, 1.55), (3, 2.2, 1.65))            # at his face
    elif thing == "bench":
        _bench(m, -1.0, 2.0, 1.0, 2.4)
    else:
        _box(m, (-3, 2.0, 0.95), (3, 2.05, 1.0))            # a thin rail
        for x in (-3.0, 3.0):
            _box(m, (x, 2.0, 0.0), (x + 0.05, 2.05, 0.95))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    _key(win, Qt.Key_W, False)
    assert walk.pos[1] < 2.0 - 0.2, thing
    assert walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def test_e_takes_him_through_a_table(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _table(m, -0.8, 2.0, 0.8, 2.9)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 45)
    assert walk.pos[1] < 1.8
    _key(win, Qt.Key_E)
    _frames(walk, 75)
    _key(win, Qt.Key_E, False)
    _key(win, Qt.Key_W, False)
    assert walk.pos[1] > 2.9 + 0.2 and walk.pos[2] == pytest.approx(0.0, abs=1e-3)


def test_he_still_goes_through_an_open_doorway_and_under_a_lintel(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _box(m, (-10, 2.0, 0.0), (-0.40, 2.15, 2.6))              # 0.80 m door
    _box(m, (0.40, 2.0, 0.0), (10, 2.15, 2.6))
    _box(m, (-0.40, 2.0, 2.05), (0.40, 2.15, 2.6))            # its lintel
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    _key(win, Qt.Key_W)
    _frames(walk, 90)
    _key(win, Qt.Key_W, False)
    assert walk.pos[1] > 3.0


def test_he_walks_round_a_table_sliding_along_it(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _table(m, -0.8, 2.0, 0.8, 2.9)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, toward=(0.45, 0.89))
    walk.pos[:] = (0.0, 0.5, 0.0)
    walk.cam_yaw = math.atan2(0.89, 0.45)                 # askew at its corner
    _key(win, Qt.Key_W)
    _frames(walk, 150)
    _key(win, Qt.Key_W, False)
    assert walk.pos[1] > 3.0                                # past it, round it


# ---- water is not solid, glass is ---------------------------------------------------

def _painted_box(mesh, lo, hi, attrs):
    before = len(mesh.faces)
    _box(mesh, lo, hi)
    for f in list(mesh.faces)[before:]:
        f.attrs.update(attrs)


def test_he_wades_into_water_and_glass_stops_him(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    # A pond: a volume of water 0.4 m deep standing on the floor.
    _painted_box(m, (-3, 2.0, 0.0), (3, 5.0, 0.4),
                 {"mat": "Agua", "color": (0.2, 0.45, 0.8), "opacity": 0.6})
    # Glass: see-through but solid.
    _painted_box(m, (-3, 7.0, 0.0), (3, 7.02, 2.5),
                 {"mat": "Vidrio", "color": (0.8, 0.9, 1.0), "opacity": 0.25})
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    walk.pos[:] = (0.0, 0.5, 0.0)
    assert walk._passable is not None                 # it found the water
    _key(win, Qt.Key_W)
    zs = []
    for _ in range(150):
        _frames(walk, 1)
        zs.append(walk.pos[2])
        if walk.pos[1] > 6.6:
            break
    _frames(walk, 60)
    _key(win, Qt.Key_W, False)
    assert max(zs) < 0.05                              # through, not over it
    assert 5.5 < walk.pos[1] < 7.0 - 0.25              # the glass stopped him


def test_a_model_without_water_keeps_the_plain_rays(win):
    m = win.viewport.scene.mesh
    _box(m, (-10, -10, -0.2), (10, 10, 0.0))
    _painted_box(m, (-3, 7.0, 0.0), (3, 7.02, 2.5),
                 {"mat": "Vidrio", "opacity": 0.25})
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    assert walk._passable is None


def test_the_keys_fade_after_a_few_seconds_and_h_brings_them_back(win):
    _box(win.viewport.scene.mesh, (-10, -10, -0.2), (10, 10, 0.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext)
    assert walk._help_alpha() == 1.0
    _frames(walk, int(30 * (walk.HELP_SHOW + walk.HELP_FADE)) + 5)
    assert walk._help_alpha() == 0.0                    # only «H — keys» left
    _key(win, Qt.Key_H)
    _key(win, Qt.Key_H, False)
    _frames(walk, 300)
    assert walk._help_alpha() == 1.0                    # stays while wanted
    _key(win, Qt.Key_H)
    _key(win, Qt.Key_H, False)
    assert walk._help_alpha() == 0.0
    win.viewport.grabFramebuffer()                      # paints either way


def test_a_2d_engineer_inside_a_group_becomes_him_where_it_stands(win):
    """Marco's plaza (14-12): the figure he sees sits inside a group moved
    away from the origin, and two others at the top level are hidden. He
    starts where the one he sees stands, and that one is hidden for the
    walk and back after."""
    from PySide6.QtGui import QMatrix4x4
    from core import scale_figure
    from core.group import Group, make_billboard_group
    from core.mesh import Mesh
    from core.paths import app_root
    vp = win.viewport
    _box(vp.scene.mesh, (-20, -20, -0.2), (20, 20, 0.0))
    hidden = _figure(win, (0.2, 0.3, 0.0))
    hidden.hidden = True
    child = make_billboard_group(
        str(app_root() / "resources" / "components" / "ingeniero.png"),
        1.70, "Engineer", 0.4, position=V(1.0, 0.0, 0.0))
    child.xform = QMatrix4x4()
    parent = Group(Mesh(), name="Plaza")
    m = QMatrix4x4()
    m.translate(5.0, 4.0, 0.0)
    parent.xform = m
    parent.children = [child]
    child.owner = parent
    vp.scene.groups.append(parent)
    _changed(win)
    saved = vp.scene.content_version
    ext = _ext(win)
    walk = _play_on(win, ext)
    assert walk.pos[:2] == pytest.approx([6.0, 4.0], abs=0.03)
    assert child.hidden and walk._hidden_figure is child
    ext.stop()
    assert not child.hidden and hidden.hidden
    assert vp.scene.content_version == saved


def test_he_starts_facing_the_camera_and_turns_round_to_walk(win):
    import math
    _box(win.viewport.scene.mesh, (-10, -10, -0.2), (10, 10, 0.0))
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, turned=False)
    gap = (walk.heading - walk.cam_yaw) % (2 * math.pi)
    assert gap == pytest.approx(math.pi, abs=1e-6)        # his face to us
    _key(win, Qt.Key_W)
    _frames(walk, 60)
    _key(win, Qt.Key_W, False)
    gap = (walk.heading - walk.cam_yaw + math.pi) % (2 * math.pi) - math.pi
    assert abs(gap) < 0.2                                 # walks away from us


@pytest.mark.parametrize("back,up", [(4.0, 2.0), (30.0, 25.0)])
def test_he_appears_in_the_very_view_the_user_had(win, back, up):
    """Marco (14-12): from near or far, Play keeps the view; once he walks
    it glides onto him, at the distance the view saw him from."""
    import math
    _box(win.viewport.scene.mesh, (-60, -60, -0.2), (60, 60, 0.0))
    _changed(win)
    ext = _ext(win)
    fig = _figure(win, (2.0, 3.0, 0.0))
    from views.extension_api import ExtensionApp
    ExtensionApp(win, "t").place_camera((2.0, 3.0 - back, up), (2.0, 3.0, 0.0))
    cam = win.viewport.camera
    e0 = cam.eye()
    assert ext.play()
    walk = ext.walk
    assert fig.hidden and walk.pos[:2] == pytest.approx([2.0, 3.0], abs=0.03)
    _frames(walk, 5)
    e = cam.eye()
    assert (e - e0).length() < 1e-3                     # not a jump
    assert walk.cam_dist == pytest.approx(math.dist(
        (e0.x(), e0.y(), e0.z()), (2.0, 3.0, walk.pos[2] + 1.6)), rel=0.1)
    _key(win, Qt.Key_W)
    _frames(walk, 60)
    _key(win, Qt.Key_W, False)
    assert walk._hold is None                           # following him now
    ext.stop()


def test_f_opens_the_door_and_the_model_is_left_as_it_was(win):
    """A door with a hinge (core.hinges): F opens it, he walks through, and
    it is shut again when the walk ends — no undo step, nothing unsaved."""
    from core.group import Group, placement_points
    from core.hinges import guess_hinge, hinge_of
    from core.mesh import Mesh
    scene = win.viewport.scene
    wall, door = Group(Mesh()), Group(Mesh())
    for lo, hi in (((-5, 2, 0), (-0.5, 2.1, 2.5)), ((0.5, 2, 0), (5, 2.1, 2.5))):
        _box(wall.mesh, lo, hi)
    _box(door.mesh, (-0.5, 2, 0.01), (0.5, 2.05, 2.1))
    door.ext = {"hinge": guess_hinge(door, "door_left", (0, 9, 1))}
    scene.groups += [wall, door]
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0, -1, 0))
    before = np.array(placement_points(door))
    steps, content = len(win.viewport.history.undo_stack), scene.content_version
    _key(win, Qt.Key_W)
    _frames(walk, 120)
    assert walk.pos[1] < 2.0
    _key(win, Qt.Key_F)
    if getattr(win.viewport, "_gl", None) is not None:
        assert walk._swing is not None
        walk._swing.finish()            # with no 3D view it opens at once
    assert hinge_of(door)["open"]
    _frames(walk, 90)
    assert walk.pos[1] > 3.0
    ext.stop()
    assert not hinge_of(door)["open"]
    assert np.allclose(placement_points(door), before, atol=1e-5)
    assert len(win.viewport.history.undo_stack) == steps
    assert scene.content_version == content


def test_f_and_a_click_work_a_dynamic_door_inside_a_house(win):
    """The same for a dynamic component's click action, two groups down."""
    from core.group import Group
    from core.interact import path_to, points_of
    from tests.test_interact import door, moved
    scene = win.viewport.scene
    house = Group(name="House")
    house.xform = moved(x=-0.5, y=2)
    house.children = [door('ANIMATEFAST("Leaf!RotZ",0,90)')]
    scene.groups.append(house)
    _changed(win)
    ext = _ext(win)
    walk = _play_on(win, ext, at=(0, 1, 0))
    walk.heading = np.pi / 2
    root, content = house.children[0], scene.content_version

    def deep():
        return points_of(path_to(scene, house.children[0].children[0]))[:, 1].max()
    shut = deep()
    _key(win, Qt.Key_F)
    assert walk._swing is not None or walk._doors
    if walk._swing is not None:
        walk._swing.finish()
    assert deep() > shut + 0.7
    walk._swing = None
    path = walk._door_ahead()
    assert path is not None and path[-1] is house.children[0]
    x, y = 100.0, 100.0
    import views.interact as V
    old, V.path_at = V.path_at, lambda _vp, _x, _y: path
    try:
        walk.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
        walk.on_mouse("release", x + 30, y, Qt.LeftButton, Qt.NoModifier)
        assert len(walk._doors) == 1                   # a drag turns the view
        walk.on_mouse("press", x, y, Qt.LeftButton, Qt.NoModifier)
        walk.on_mouse("release", x, y, Qt.LeftButton, Qt.NoModifier)
    finally:
        V.path_at = old
    if walk._swing is not None:
        walk._swing.finish()
    assert len(walk._doors) == 2 and deep() == pytest.approx(shut, abs=1e-3)
    ext.stop()
    assert house.children[0] is root and scene.content_version == content
