# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Scaling a dynamic component (core/dynamic/scale.py): the ScaleTool
attribute hides the handles it names, and a component that is scaled is
redrawn at its new size in the same undo step. All data is synthetic."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from core import openings  # noqa: E402
from core.dynamic import KEY  # noqa: E402
from core.dynamic.scale import handle_allowed, scale_mask  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.scene import Scene  # noqa: E402
from tests.test_dynamic_components import _wall, _window  # noqa: E402
from tools.scale import ScaleTool  # noqa: E402

IN = 0.0254


class _Stub:
    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)

    def flash_status(self, *a):
        pass

    def update(self):
        pass


def _setup(mask=None):
    scene = Scene()
    _wall(scene.mesh)
    vp = _Stub(scene)
    win = _window()
    if mask is not None:
        win.ext[KEY]["instance_attributes"]["scaletool"] = mask
    vp.history.execute(InsertGroupCommand(win))
    scene.selection.clear()
    scene.selection.add(win)
    tool = ScaleTool()
    tool.on_activate(vp)
    return scene, vp, win, tool


def _scale(tool, vp, mask_axes, factor):
    grip = next(g for g in tool._grips if g.mask == mask_axes)
    tool._grab(vp, grip, None)
    tool._commit(vp, (factor, 1.0, 1.0) if mask_axes == (0,)
                 else (factor,) * 3)


def _only(scene):
    return [g for g in scene.groups if g.name == "Ventana"]


def test_the_scaletool_bits_name_the_hidden_handles():
    # 114 = 2 + 16 + 32 + 64: X, XY and Z stay (a window that stretches).
    assert not handle_allowed(114, (1,))
    assert not handle_allowed(114, (1, 2))
    assert not handle_allowed(114, (0, 1, 2))
    assert handle_allowed(114, (0,))
    assert handle_allowed(114, (2,))
    assert handle_allowed(0, (0, 1, 2))


def test_the_mask_is_read_from_the_instance_then_the_definition():
    win = _window()
    assert scale_mask(win) == 0
    win.ext[KEY]["definition_attributes"]["scaletool"] = "=4"
    assert scale_mask(win) == 4
    win.ext[KEY]["instance_attributes"]["scaletool"] = 2.0
    assert scale_mask(win) == 2
    win.ext[KEY]["instance_attributes"]["scaletool"] = "junk"
    assert scale_mask(win) == 0


def test_a_dynamic_component_only_offers_the_handles_it_allows():
    _scene, _vp, _win, tool = _setup(mask=1 + 2 + 32 + 64)   # only Z, XZ, YZ
    masks = {g.mask for g in tool._grips}
    assert masks == {(2,), (0, 2), (1, 2)}


def test_a_component_without_the_attribute_keeps_every_handle():
    _scene, _vp, _win, tool = _setup()
    assert len(tool._grips) == 26


def test_scaling_redraws_the_component_in_one_undo_step():
    scene, vp, win, tool = _setup()
    before = len(vp.history.undo_stack)
    _scale(tool, vp, (0,), 2.0)
    assert len(vp.history.undo_stack) == before + 1
    new = _only(scene)[0]
    assert new is not win and new.uid == win.uid
    # Redrawn at its new size: its length lives in the options, the frame
    # follows it, and it no longer carries the stretch in its matrix.
    assert new.ext[KEY]["instance_attributes"]["lenx"] == pytest.approx(
        2.0 / IN, rel=1e-3)
    fp = openings.footprint(new)
    assert max(p.x() for p in fp) - min(p.x() for p in fp) == pytest.approx(
        2.0, abs=1e-3)
    vp.history.undo()
    assert _only(scene) == [win]
    vp.history.redo()
    assert _only(scene)[0].uid == win.uid
    assert _only(scene)[0].ext[KEY]["instance_attributes"]["lenx"] == \
        pytest.approx(2.0 / IN, rel=1e-3)


def test_a_typed_value_right_after_redoes_the_scale_and_the_redraw():
    scene, vp, win, tool = _setup()
    _scale(tool, vp, (0,), 2.0)
    assert tool.on_value(vp, 3.0)
    got = _only(scene)
    assert len(got) == 1
    assert got[0].ext[KEY]["instance_attributes"]["lenx"] == pytest.approx(
        3.0 / IN, rel=1e-3)
    vp.history.undo()
    assert _only(scene) == [win]


def test_a_plain_group_is_scaled_as_before():
    scene = Scene()
    vp = _Stub(scene)
    win = _window()
    win.ext = {}
    vp.history.execute(InsertGroupCommand(win))
    scene.selection.clear()
    scene.selection.add(win)
    tool = ScaleTool()
    tool.on_activate(vp)
    n = len(vp.history.undo_stack)
    _scale(tool, vp, (0,), 2.0)
    assert _only(scene) == [win] and len(vp.history.undo_stack) == n + 1


def test_a_failing_redraw_leaves_the_scale_alone(monkeypatch):
    from core.dynamic import apply as A
    scene, vp, win, tool = _setup()

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(A, "redraw_group", boom)
    _scale(tool, vp, (0,), 2.0)
    assert _only(scene) == [win]                   # scaled, not redrawn
    vp.history.undo()
    assert _only(scene) == [win]
