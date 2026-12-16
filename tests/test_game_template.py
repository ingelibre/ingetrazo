# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""examples/extensions/juego_monedas.py: the template plays from start to end
and leaves the document and the view as they were."""
import importlib.util
import random
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from tests.test_walkthrough_extension import _box, _changed, win  # noqa: F401

FILE = Path(__file__).parents[1] / "examples/extensions/juego_monedas.py"


@pytest.fixture
def game(win):                                               # noqa: F811
    from views.extension_api import ExtensionApp
    spec = importlib.util.spec_from_file_location("juego_monedas", FILE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["juego_monedas"] = mod
    spec.loader.exec_module(mod)
    _box(win.viewport.scene.mesh, (-12, 3, 0), (12, 3.2, 3))
    _changed(win)
    random.seed(4)
    app = ExtensionApp(win, "juego_monedas")
    app.place_camera((0, -6, 3), (0, 0, 0))
    yield mod.play(app)


def test_a_whole_round(win, game):                             # noqa: F811
    vp = win.viewport
    scene = vp.scene
    version, steps = scene.version, len(vp.history.undo_stack)
    session = vp._interactive_session
    assert game.total == 8
    for _ in range(30):
        session.step(1 / 60)
    assert game.body.on_ground
    game.on_key(Qt.Key_W, True, None, "w")
    for _ in range(120):
        session.step(1 / 60)
    assert 1.0 < game.body.position[1] <= 2.7 + 1e-3             # the wall
    game.on_key(Qt.Key_W, False, None, "w")
    game.on_key(Qt.Key_Space, True, None, " ")
    session.step(1 / 60)
    assert not game.body.on_ground
    for _coin, (x, y, z) in list(game.coins):
        game.body.position = (x, y, z)
        session.step(1 / 60)
    assert game.over == "won" and not game.coins
    vp.grab()
    game.on_key(Qt.Key_Return, True, None, "")
    assert game.over is None and len(game.coins) == 8
    game.left = 0.01
    session.step(1 / 60)
    assert game.over == "lost"
    session.end("escape")
    assert not vp._ext_moving and game.paint not in vp._ext_overlays
    assert scene.version == version and len(vp.history.undo_stack) == steps


def test_it_is_offered_by_the_extension_manager():
    from core.extension_manager import example_extension_files
    got = {p.name: title for p, title, _b in example_extension_files()}
    assert got["juego_monedas.py"] == "Coin hunt"
