# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""In a video of the scenes the sun goes from one scene's hour to the next
one's while the camera glides (core.sun.glide_shadows), instead of every
shadow jumping as the camera arrives."""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from core.scene_animation import (Pose, SceneAnimation, video_at,
                                  video_frame_count, video_leg)
from core.sun import ShadowSettings, glide_shadows, scene_sun_direction


def _sun(**kw) -> dict:
    return ShadowSettings(**{"enabled": True, **kw}).to_dict()


def _scene():
    """Barcelona, clock at UTC+1: the sun well up from 9:00 to 17:00."""
    return SimpleNamespace(
        georef=SimpleNamespace(lat=41.4, lon=2.15, north=0.0),
        shadows=ShadowSettings(enabled=True, utc_offset=1), version=7)


def _angle(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _at(scene, raw):
    scene.shadows = ShadowSettings.from_dict(raw)
    return scene_sun_direction(scene)


# ---- Which scenes the camera is between ---------------------------------------
@pytest.mark.parametrize("count,transition,pause", [
    (3, 2.0, 1.0), (2, 1.0, 0.0), (4, 0.7, 0.3), (3, 0.0, 1.0), (1, 2.0, 1.0)])
def test_the_leg_agrees_with_the_pose_of_every_frame(count, transition,
                                                     pause):
    poses = [Pose((float(i), 0.0, 0.0), 10.0, 0.0, 0.0) for i in range(count)]
    for i in range(video_frame_count(count, transition, pause, 30)):
        pose, reached = video_at(poses, transition, pause, i / 30)
        a, b, u = video_leg(count, transition, pause, i / 30)
        assert a == reached
        assert pose.target[0] == pytest.approx(a + (b - a) * u)


# ---- The sun on its way --------------------------------------------------------
def test_the_sun_goes_smoothly_from_one_hour_to_the_other():
    scene = _scene()
    a, b = (_sun(month=6, hour=h, utc_offset=1) for h in (9, 17))
    ends = _at(scene, a), _at(scene, b)
    path = [ends[0]]
    for i in range(1, 100):
        assert glide_shadows(scene, a, b, i / 100)
        path.append(scene_sun_direction(scene))
    path.append(ends[1])
    steps = [_angle(p, q) for p, q in zip(path, path[1:])]
    assert max(steps) < 2.5 and min(steps) > 0.1     # no jump, no wait
    noon = _at(scene, _sun(month=6, hour=13, utc_offset=1))
    assert _angle(path[50], noon) < 0.01             # by the clock
    assert scene.version == 7                        # no cache is rebuilt


def test_the_date_takes_the_short_way_round_the_year():
    scene = _scene()
    a = _sun(month=12, day=21, utc_offset=1)
    b = _sun(month=1, day=10, utc_offset=1)
    winter = _at(scene, a)
    for u in (0.25, 0.5, 0.75):
        glide_shadows(scene, a, b, u)
        assert _angle(scene_sun_direction(scene), winter) < 3.0


def test_the_darkness_goes_along():
    scene = _scene()
    assert glide_shadows(scene, _sun(darkness=0.2), _sun(darkness=0.6), 0.5)
    assert scene.shadows.darkness == pytest.approx(0.4)


def test_the_sun_can_set_on_the_way():
    scene = _scene()
    a, b = (_sun(month=6, hour=h, utc_offset=1) for h in (17, 23))
    glide_shadows(scene, a, b, 0.1)
    assert scene_sun_direction(scene) is not None
    glide_shadows(scene, a, b, 0.9)
    assert scene_sun_direction(scene) is None


@pytest.mark.parametrize("a,b,u", [
    (_sun(hour=9), _sun(hour=9), 0.5),                    # the same hour
    (_sun(hour=9), _sun(hour=17, enabled=False), 0.5),    # one casts none
    (None, _sun(hour=17), 0.5),                           # one keeps none
    (_sun(month=2, day=31), _sun(hour=17), 0.5),          # no such date
    (_sun(hour=9), _sun(hour=17), 0.0),                   # standing still
])
def test_with_no_way_to_go_nothing_is_touched(a, b, u):
    scene = _scene()
    before = scene.shadows.to_dict()
    assert glide_shadows(scene, a, b, u) is False
    assert scene.shadows.passing is None
    assert scene.shadows.to_dict() == before


def test_the_way_is_never_saved_and_ends_with_a_scene():
    from core.saved_views import apply_shadow_state
    scene = _scene()
    glide_shadows(scene, _sun(hour=9), _sun(hour=17), 0.5)
    assert "passing" not in scene.shadows.to_dict()
    apply_shadow_state(scene, _sun(hour=17))
    assert scene.shadows.passing is None


# ---- The two exports -----------------------------------------------------------
@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    w.scene_player.cancel()
    w._saved_version = w.viewport.scene.version
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w.close()


def _three_scenes(win) -> list:
    """9:00, 17:00 and 17:00 without shadows; returns the suns each frame
    of a fake render sees, with the scene's version."""
    from PySide6.QtGui import QImage

    from core.saved_views import SavedView
    vp = win.viewport
    scene, log = vp.scene, []
    for name, hour, on in (("A", 9, True), ("B", 17, True), ("C", 17, False)):
        scene.shadows.__dict__.update(ShadowSettings(
            enabled=on, month=12, hour=hour).__dict__)
        scene.saved_views.append(SavedView.capture(name, scene, vp.camera))
    scene.shadows.__dict__.update(
        ShadowSettings(enabled=True, hour=12).__dict__)
    scene.animation = SceneAnimation(transition=1.0, pause=0.2)

    def render(width, height=None, **_kw):
        log.append((scene_sun_direction(scene), scene.version))
        img = QImage(width, height, QImage.Format_ARGB32)
        img.fill(0xFF808080)
        return img
    vp.render_image = render
    return log


def _check(log) -> None:
    suns = [s for s, _v in log]
    # 0.2 + 1 + 0.2 s at 10 fps: on B from frame 12, to C from frame 14.
    steps = [_angle(p, q) for p, q in zip(suns[:13], suns[1:13])]
    assert sum(steps[:2]) == pytest.approx(0.0, abs=1e-4)
    assert 5.0 < max(steps) < 25.0
    assert all(s is not None for s in suns[:24])     # B's, until C arrives
    assert suns[23] == suns[13]
    assert suns[-1] is None


def test_export_video_moves_the_sun_and_puts_it_back(win, tmp_path):
    from views.video_export import PNG, export_video
    log = _three_scenes(win)
    before = win.viewport.scene.shadows.to_dict()
    export_video(win, tmp_path / "sol.png", 64, 48, 10, fmt=PNG)
    _check(log)
    assert len({v for _s, v in log[:12]}) == 1       # not once a frame
    assert win.viewport.scene.shadows.to_dict() == before
    assert win.viewport.scene.shadows.passing is None


def test_a_background_video_moves_the_sun_too(win, tmp_path):
    from views.video_export import PNG, PngSequenceWriter, frame_folder
    from views.video_jobs import RUNNING, VideoJob
    log = _three_scenes(win)
    scene = win.viewport.scene
    before, path = scene.shadows.to_dict(), tmp_path / "sol.png"
    total = video_frame_count(3, 1.0, 0.2, 10)
    job = VideoJob(win.viewport, PngSequenceWriter(path, 64, 48, total),
                   scene.saved_views, scene.animation, 10, 64, 48, PNG,
                   False, path, tmp_path / "keys")
    while job.state == RUNNING:
        job.step()
        assert scene.shadows.passing is None         # the user's, each time
        assert scene.shadows.to_dict() == before
    _check(log)
    assert len(list(frame_folder(path).iterdir())) == total
