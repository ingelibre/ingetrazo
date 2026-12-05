# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The «Site and terrain» mock-up (phase 1): its controls hand their work to
the code the old Base map tab and the window already run — nothing of the
old tab is lost on the way."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication

_inst = QApplication.instance()
if _inst is None:
    _app = QApplication([])

from core.scene import Scene                                     # noqa: E402
from views.site_terrain_panel import SiteTerrainPanel           # noqa: E402
from views.tray import BaseMapPanel                              # noqa: E402

TERRAIN = ("terrain_grid", "terrain_contours", "terrain_points",
           "terrain_height", "terrain_deform", "terrain_stamp",
           "terrain_drape", "terrain_detail", "terrain_flip")


class _Viewport:
    def __init__(self):
        self.scene = Scene()

    def update(self):
        pass


class _Win:
    def __init__(self):
        self.viewport = _Viewport()
        self.terrain_calls = []
        self.profiled = 0
        self._tool_actions = {}
        for key in TERRAIN + ("north", "geopath"):
            act = QAction(key)
            act.fired = 0

            def bump(*_a, a=act):
                a.fired += 1
            act.triggered.connect(bump)
            self._tool_actions[key] = act

    def set_terrain_enabled(self, on):
        self.terrain_calls.append(on)

    def _on_terrain_profile(self):
        self.profiled += 1


@pytest.fixture(autouse=True)
def _isolated_settings():
    prev_org = QCoreApplication.organizationName()
    prev_app = QCoreApplication.applicationName()
    QCoreApplication.setOrganizationName("IngeTrazoTest")
    QCoreApplication.setApplicationName("site-terrain-test")
    QSettings().clear()
    yield
    QSettings().clear()
    QCoreApplication.setOrganizationName(prev_org)
    QCoreApplication.setApplicationName(prev_app)


@pytest.fixture
def panel():
    win = _Win()
    old = BaseMapPanel(win)
    return SiteTerrainPanel(win, base_map=old), old, win


def _buttons(panel):
    from PySide6.QtWidgets import QToolButton
    return panel.findChildren(QToolButton)


def test_every_terrain_tool_triggers_the_windows_action(panel):
    p, _old, win = panel
    by_icon = {b.property("icon_key"): b for b in _buttons(p)}
    for key in TERRAIN:
        by_icon[key].click()
        assert win._tool_actions[key].fired == 1, key


def test_from_the_map_turns_on_the_3d_terrain_of_the_old_tab(panel):
    p, old, win = panel
    p.terrain3d.click()
    assert old._terrain3d.isChecked()
    assert win.terrain_calls == [True]


def test_map_controls_reach_the_old_tab(panel):
    p, old, _win = panel
    p.opacity.setValue(40)
    assert old._opacity.value() == 40
    p.show_map.setChecked(not old._show.isChecked())
    assert p.show_map.isChecked() == old._show.isChecked()
    p.zoom.setValue(12)
    assert old._zoom.value() == 12


def test_mirrors_the_old_tab(panel):
    p, old, _win = panel
    old._lat.setValue(-15.6)
    old._north.setValue(12.5)
    p.sync()
    assert p.lat.value() == pytest.approx(-15.6)
    assert p.north.value() == pytest.approx(12.5)
    assert p.source.count() == old._source.count()


def test_expert_settings_only_in_expert_mode(panel):
    p, _old, _win = panel
    p.cards["map"].set_open(True)
    assert not p.zoom.isVisibleTo(p)
    p.set_expert(True)
    assert p.zoom.isVisibleTo(p)


def test_search_finds_a_setting_by_its_section(panel):
    p, _old, _win = panel
    p.set_expert(True)
    p.search.setText("cloud")
    assert p.cards["survey"].isVisibleTo(p)
    assert not p.cards["terrain"].isVisibleTo(p)
    assert p.cloud_size.isVisibleTo(p)


def test_accordion_folds_the_other_cards(panel):
    p, _old, _win = panel
    p.cards["location"].set_open(True)
    p.cards["terrain"].set_open(True)
    assert not p.cards["location"].is_open()
