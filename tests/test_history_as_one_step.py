# SPDX-License-Identifier: GPL-3.0-or-later
"""``History.as_one_step``: the commands a function executes, as one step."""
from __future__ import annotations

import pytest

from core.history import History, SetPluginDataCommand
from core.scene import Scene


@pytest.fixture
def made():
    scene = Scene()
    return scene, History(scene)


def _put(history, *values):
    for v in values:
        assert history.execute(SetPluginDataCommand("x", v))
    return "done"


def test_several_commands_undo_and_redo_together(made):
    scene, history = made
    _put(history, 1)
    assert history.as_one_step(lambda: _put(history, 2, 3, 4)) == ("done",
                                                                   True)
    assert len(history.undo_stack) == 2
    history.undo()
    assert scene.plugin_data["x"] == 1
    history.redo()
    assert scene.plugin_data["x"] == 4
    history.undo()
    history.undo()
    assert "x" not in scene.plugin_data


def test_a_failure_undoes_them_all_and_keeps_the_redo(made):
    scene, history = made
    _put(history, 1, 2)
    history.undo()

    def fail():
        _put(history, 5, 6)
        raise ValueError("no")
    with pytest.raises(ValueError, match="no"):
        history.as_one_step(fail)
    assert scene.plugin_data["x"] == 1 and len(history.undo_stack) == 1
    history.redo()
    assert scene.plugin_data["x"] == 2


def test_nothing_done_is_no_step_and_the_redo_stays(made):
    _scene, history = made
    _put(history, 1)
    history.undo()
    assert history.as_one_step(lambda: 7) == (7, False)
    assert not history.undo_stack and len(history.redo_stack) == 1


def test_the_limit_of_steps_counts_it_as_one(made):
    scene, history = made
    history.max_steps = 3
    _put(history, 1, 2, 3)
    history.as_one_step(lambda: _put(history, *range(10, 20)))
    assert len(history.undo_stack) == 3 and history.max_steps == 3
    history.undo()
    assert scene.plugin_data["x"] == 3
