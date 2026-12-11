# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Component options: the header shows the component's description and
picture, and the ScaleTool attribute is edited with one tick per Scale
handle instead of a raw number. All data is synthetic."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.dynamic import KEY  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.scene import Scene  # noqa: E402
from tests.test_dynamic_components import (_Viewport, _Window,  # noqa: E402
                                           _wall, _window, qapp)  # noqa: F401


def _panel_for(attrs: dict):
    from views.dynamic_panel import ComponentOptionsPanel
    scene = Scene()
    _wall(scene.mesh)
    history = History(scene)
    win = _window(cut=False)
    win.ext[KEY]["instance_attributes"].update(attrs)
    history.execute(InsertGroupCommand(win))
    scene.selection.clear()
    scene.selection.add(win)
    panel = ComponentOptionsPanel(_Window(_Viewport(scene, history)))
    panel.refresh()
    return panel


def test_the_header_shows_the_description(qapp):
    panel = _panel_for({"description": "A window with two leaves"})
    assert panel.description.text() == "A window with two leaves"
    assert not panel.description.isHidden()


def test_a_description_the_author_hides_is_not_shown(qapp):
    panel = _panel_for({"description": "secret", "_description_access": "NONE"})
    assert panel.description.isHidden()


def test_the_picture_is_a_local_file_only(qapp, tmp_path):
    from PySide6.QtGui import QImage
    png = tmp_path / "w.png"
    img = QImage(40, 30, QImage.Format_RGB32)
    img.fill(0xFF8800)
    assert img.save(str(png))
    assert not _panel_for({"imageurl": str(png)}).thumb.isHidden()
    assert _panel_for({"imageurl": "https://example.com/w.png"}).thumb.isHidden()
    assert _panel_for({"imageurl": str(tmp_path / "none.png")}).thumb.isHidden()
    assert _panel_for({}).thumb.isHidden()


def test_the_scale_handles_are_ticks_not_a_number(qapp):
    from views.dynamic_panel import AttributeOptionsDialog
    # 114 = 2 + 16 + 32 + 64: only X, Z and the red/blue plane stay.
    dlg = AttributeOptionsDialog(None, "scaletool", {"scaletool": 114})
    ticked = {bit: cb.isChecked() for bit, cb in dlg.handles}
    assert ticked == {1: True, 2: False, 4: True, 8: True,
                      16: False, 32: False, 64: False}
    assert dlg.scale_mask() == 114
    assert dlg.changes("scaletool")["scaletool"] == "114"
    dlg.handles[0][1].setChecked(False)               # hide X too
    assert dlg.changes("scaletool")["scaletool"] == "115"


def test_no_ticks_on_other_attributes(qapp):
    from views.dynamic_panel import AttributeOptionsDialog
    dlg = AttributeOptionsDialog(None, "lenx", {})
    assert dlg.handles == [] and dlg.scale_mask() is None
    assert "lenx" not in dlg.changes("lenx")


def test_the_ticks_name_the_handles_that_stay(qapp):
    from views.dynamic_panel import SCALE_HANDLES, AttributeOptionsDialog
    dlg = AttributeOptionsDialog(None, "scaletool", {"scaletool": 0})
    for bit, cb in dlg.handles:
        cb.setChecked(bit in (4, 8))                   # Z and the red/blue plane
    mask = dlg.scale_mask()
    assert mask == 1 + 2 + 16 + 32 + 64
    assert {axes for bit, _t, axes in SCALE_HANDLES
            if not mask & bit} == {"Z", "XZ"}
