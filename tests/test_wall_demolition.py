# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""examples/games/muro_demolicion.py: the wall stands, the crane's ball
brings it down, and the document and the view end as they were."""
import importlib.util
import math
import random
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from tests.test_walkthrough_extension import _box, _changed, win  # noqa: F401

FILE = Path(__file__).parents[1] / "examples/games/muro_demolicion.py"
DT = 1 / 60


def _physics() -> bool:
    try:
        from core.physics import available
    except ImportError:
        return False
    return available()


needs_engine = pytest.mark.skipif(not _physics(), reason="no physics engine")


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("muro_demolicion", FILE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["muro_demolicion"] = mod
    spec.loader.exec_module(mod)
    random.seed(4)
    return mod


@pytest.fixture
def notices(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    got = []
    monkeypatch.setattr(QMessageBox, "information",
                        lambda _w, title, text, *a: got.append((title, text)))
    return got


def _app(win, eye=(3, -10, 4), target=(0, 0, 1)):            # noqa: F811
    from views.extension_api import ExtensionApp
    app = ExtensionApp(win, "muro_demolicion")
    app.place_camera(eye, target)
    return app


def _steps(game, seconds):
    session = game.app.session()
    for _ in range(round(seconds * 60)):
        session.step(DT)
        assert session.active, "the session ended by an error"


def _stands(game) -> bool:
    """Every block over the place it was laid, but for the little that each
    course sinks into the one below."""
    for b in game.blocks:
        (x, y, z), (x0, y0, z0) = b.position, b.data
        if math.hypot(x - x0, y - y0) > 0.01 or not -0.01 < z - z0 < 0.002:
            return False
    return game.down == 0


@needs_engine
def test_from_the_first_frame_to_the_last(win, mod, notices):  # noqa: F811
    vp, app = win.viewport, _app(win)
    _box(vp.scene.mesh, (-20, -20, -0.2), (20, 20, 0))         # a floor
    _changed(win)
    version, steps = vp.scene.version, len(vp.history.undo_stack)
    cam = vp.camera
    was = (cam.eye().toTuple(), cam.target.toTuple())
    game = mod.play(app)
    session = app.session()
    assert not notices and 200 <= len(game.blocks) <= 300

    # It stands by itself.
    _steps(game, 3.0)
    assert _stands(game)
    assert all(math.hypot(*b.velocity) < 0.02 for b in game.blocks)
    vp.grab()

    # The crane's ball is swung: back, and forward into it.
    for _ in range(6):
        near = game.frame[:3, 1] @ game.ball.velocity
        game.on_key(Qt.Key_W, near >= 0, None, "w")
        game.on_key(Qt.Key_S, near < 0, None, "s")
        _steps(game, 0.6)
    game.on_key(Qt.Key_S, False, None, "s")
    game.on_key(Qt.Key_W, True, None, "w")
    _steps(game, 1.5)
    game.on_key(Qt.Key_W, False, None, "w")
    by_crane = game.down
    assert by_crane >= 10

    # And balls thrown at what still stands, to the left of the hole; no
    # more of them kept than said.
    game.turn(0.17, 0.0)
    for _ in range(mod.SHOTS + 2):
        game.on_mouse("press", 1, 1, Qt.LeftButton, None)
        _steps(game, 0.1)
    assert game.thrown == mod.SHOTS + 2 and len(game.shots) == mod.SHOTS
    game.explode()
    _steps(game, 4.0)
    assert game.down > by_crane
    assert all(b.position[2] > 0.0 for b in game.blocks if b.alive)
    vp.grab()

    # Enter builds it again, whole and where it was.
    count, objects = len(game.blocks), len(vp._ext_moving)
    game.on_key(Qt.Key_Return, True, None, "")
    assert len(game.blocks) == count and not game.shots and game.down == 0
    assert len(vp._ext_moving) == objects - mod.SHOTS
    assert _stands(game)
    _steps(game, 1.0)
    assert _stands(game)

    session.end("escape")
    assert not vp._ext_moving and game.paint not in vp._ext_overlays
    assert not len(game.world.bodies)
    for now, then in zip((cam.eye().toTuple(), cam.target.toTuple()), was):
        assert now == pytest.approx(then, abs=1e-3)
    assert vp.scene.version == version
    assert len(vp.history.undo_stack) == steps


@needs_engine
def test_the_crane_the_pad_and_a_charge(win, mod, notices):    # noqa: F811
    from core.gamepad import GamepadSample
    app = _app(win)
    game = mod.play(app)
    tip = game.trolley.position
    game.on_gamepad(GamepadSample(left_x=1.0), DT)
    _steps(game, 1.0)
    game.on_gamepad(GamepadSample(), DT)
    gone = math.dist(game.trolley.position, tip)
    assert gone == pytest.approx(1.6, abs=0.1)
    _steps(game, 0.5)
    # The ball hangs from the trolley, at the end of its cable.
    assert math.dist(game.trolley.position, game.ball.position) == pytest.approx(
        mod.CABLE, abs=0.05)
    assert game.down == 0
    game.on_gamepad_button("a", True)
    assert game.thrown == 1
    _steps(game, 1.0)
    game.on_gamepad_button("y", True)
    assert game.thrown == 0
    game.explode()
    _steps(game, 2.0)
    assert game.down > 5
    game.on_gamepad_button("start", True)
    assert app.session() is None and not win.viewport._ext_moving


@needs_engine
def test_it_comes_nearer_than_what_is_in_the_way(win, mod, notices):  # noqa: F811
    _box(win.viewport.scene.mesh, (-12, 0, 0), (12, 0.2, 3))
    _changed(win)
    game = mod.play(_app(win, eye=(0, -12, 4), target=(0, 0.1, 1)))
    assert not notices and game.blocks[0].data[1] < -0.3
    _steps(game, 1.0)
    assert _stands(game)


@needs_engine
@pytest.mark.parametrize("low, high", [
    ((0.2, -0.5, 0), (0.6, 0.5, 0.26)),     # a step, between the rays down
    ((0.0, 0.0, 0), (0.15, 1.6, 2.7))])     # a pillar, a face on the wall's line
def test_it_is_not_laid_into_a_step_or_a_pillar(win, mod, notices, low, high):  # noqa: F811
    _box(win.viewport.scene.mesh, low, high)
    _changed(win)
    game = mod.play(_app(win, eye=(0, -12, 4), target=(0, 0, 1)))
    assert not notices and game.blocks[0].data[1] < -0.07
    _steps(game, 1.0)
    assert _stands(game)


@needs_engine
def test_no_room_is_said_and_nothing_is_left(win, mod, notices):  # noqa: F811
    mesh = win.viewport.scene.mesh
    for i in range(16):                     # rows of walls, a metre apart
        _box(mesh, (-9, -14 + i, 0), (9, -13.9 + i, 3))
    _changed(win)
    assert mod.play(_app(win, eye=(0, -12, 4), target=(0, 0, 1))) is None
    assert notices == [(mod.texts()["play"], mod.texts()["room"])]
    assert not win.viewport._ext_moving


def test_without_the_engine_it_says_so(win, mod, notices, monkeypatch):  # noqa: F811
    app = _app(win)
    if _physics():
        monkeypatch.setattr(type(app), "physics_available", False)
    assert mod.play(app) is None
    assert notices == [(mod.texts()["play"], mod.texts()["engine"])]
    assert app.session() is None and not win.viewport._ext_moving


def test_it_comes_from_the_catalog_not_the_installer():
    """«Wall demolition» is offered by the extension catalog (tag Gaming), not
    shipped in the installer (Marco, 18-12)."""
    from core.extension_manager import example_extension_files
    got = {p.name for p, _t, _b in example_extension_files()}
    assert "muro_demolicion.py" not in got
    import ast
    doc = ast.get_docstring(ast.parse(FILE.read_text("utf-8")))
    assert doc.startswith("Wall demolition")


@needs_engine
def test_the_figure_of_a_new_document_steps_aside(win, mod, notices):  # noqa: F811
    from core.insert import is_scale_figure
    win._on_new_tab()
    vp, app = win.viewport, _app(win)
    figure = next(g for g in vp.scene.groups if is_scale_figure(g))
    content = vp.scene.content_version
    game = mod.play(app)
    assert figure.hidden
    _steps(game, 1.0)
    assert _stands(game)
    app.session().end("escape")
    assert not figure.hidden and vp.scene.content_version == content
