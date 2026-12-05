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
    """The panel's tool buttons, not the cards' headers (the Terrain card
    wears the grid's icon too)."""
    from PySide6.QtWidgets import QToolButton
    heads = {c.header for c in panel.cards.values()}
    return [b for b in panel.findChildren(QToolButton) if b not in heads]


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


def test_several_sections_open_at_once(panel):
    """As the Render tab: no accordion, opening one leaves the others."""
    p, _old, _win = panel
    p.cards["location"].set_open(True)
    p.cards["terrain"].set_open(True)
    assert p.cards["location"].is_open() and p.cards["terrain"].is_open()


def test_the_sections_are_the_render_tabs_fold_sections(panel):
    from views.fold_section import FoldSection
    p, _old, _win = panel
    assert all(isinstance(c, FoldSection) for c in p.cards.values())


# ---- phase 2: the real tab -------------------------------------------------
def test_remove_this_source_shows_under_a_custom_source_and_removes_it(panel):
    p, old, _win = panel
    assert old.add_custom_source("Mi WMS", "https://t.example/{z}/{x}/{y}.png")
    p.sync()
    p.cards["map"].set_open(True)
    assert p.remove_source.isVisibleTo(p)
    assert p.source.currentText() == "Mi WMS"
    p.remove_source.click()
    assert old._source.findText("Mi WMS") < 0
    assert p.source.findText("Mi WMS") < 0
    assert not p.remove_source.isVisibleTo(p)


def test_a_preset_source_has_no_remove_button(panel):
    p, _old, _win = panel
    p.cards["map"].set_open(True)
    assert not p.remove_source.isVisibleTo(p)


def test_follows_the_old_panel_by_itself_when_shown(panel):
    """No sync() by hand: the old panel says it changed (the locator, a
    document opened) and the tab mirrors it."""
    p, old, _win = panel
    p.show()
    try:
        old._lat.setValue(-15.6)
        old._lon.setValue(-72.87)
        old._sync_utm_from_ll()                 # says «changed»
        QApplication.processEvents()
        assert p.lat.value() == pytest.approx(-15.6)
        assert p.utm_zone.value() == old._utm_zone.value()
    finally:
        p.hide()


def test_out_of_sight_it_waits_until_shown(panel):
    p, old, _win = panel
    old._north.setValue(33.0)
    old.changed.emit()
    QApplication.processEvents()
    assert p.north.value() != pytest.approx(33.0)     # hidden: not yet
    p.show()
    try:
        assert p.north.value() == pytest.approx(33.0)
    finally:
        p.hide()


def test_survey_points_count_follows_the_scene(panel):
    from core.i18n import tr
    p, _old, win = panel
    win.viewport.scene.geo_points = [object()]
    from views.tray import SurveyPointsPanel
    survey = SurveyPointsPanel(win)
    p2 = SiteTerrainPanel(win, base_map=_old, survey=survey)
    assert p2.survey_count.text() == tr("{n} points loaded", n=1)


def test_expert_and_the_open_sections_are_remembered():
    win = _Win()
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    p.set_expert(True)
    p.cards["location"].set_open(False)
    p.cards["terrain"].set_open(True)
    p.cards["survey"].set_open(False)
    again = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    assert again._expert and again.expert_btn.isChecked()
    assert again.cards["terrain"].is_open()
    assert not again.cards["location"].is_open()
    assert not again.cards["survey"].is_open()


def test_the_old_tabs_folds_carry_over():
    """First start after the old Terrain tab: its open sections decide —
    Base map folded and Survey points open → Survey (and Terrain, new)."""
    st = QSettings()
    st.setValue("tray/collapsed/BaseMapPanel", "1")
    st.setValue("tray/collapsed/SurveyPointsPanel", "0")
    win = _Win()
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    assert p.cards["survey"].is_open() and p.cards["terrain"].is_open()
    assert not p.cards["location"].is_open()
    assert not p.cards["map"].is_open()
    # The old keys stay, for an older version opened afterwards.
    assert st.value("tray/collapsed/BaseMapPanel") == "1"


def test_the_first_065_builds_open_card_carries_over():
    from views.site_terrain_panel import OPEN_KEY
    QSettings().setValue(OPEN_KEY, "map")
    win = _Win()
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    assert [k for k, c in p.cards.items() if c.is_open()] == ["map"]


def test_the_old_tab_open_as_shipped_opens_location_and_map():
    win = _Win()
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    assert p.cards["location"].is_open() and p.cards["map"].is_open()


def test_a_search_does_not_change_the_open_sections():
    win = _Win()
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    for key in ("location", "map", "survey"):
        p.cards[key].set_open(False)
    p.set_expert(True)
    p.search.setText("cloud")
    assert p.cards["survey"].is_open()
    p.search.clear()
    assert not p.cards["survey"].is_open()
    from views.site_terrain_panel import PREFIX
    assert QSettings().value(PREFIX + "open_survey") == "0"


def test_surface_menu_says_why_it_is_empty(panel):
    p, _old, _win = panel
    p._fill_surface_menu()
    acts = [a for a in p._surface_menu.actions() if not a.isSeparator()]
    assert not acts[0].isEnabled()                   # the hint
    assert all(not a.isEnabled() for a in acts[1:])  # nothing to fill


def test_a_lit_tool_button_follows_its_action():
    win = _Win()
    act = win._tool_actions["terrain_stamp"]
    act.setCheckable(True)
    p = SiteTerrainPanel(win, base_map=BaseMapPanel(win))
    btn = next(b for b in _buttons(p)
               if b.property("icon_key") == "terrain_stamp")
    assert btn.isCheckable() and not btn.isChecked()
    act.setChecked(True)                    # the tool taken elsewhere
    assert btn.isChecked()
    act.setChecked(False)
    assert not btn.isChecked()


# ---- in the window ------------------------------------------------------------
def test_the_window_tab_is_site_and_terrain_with_the_old_panels_inside():
    from core.i18n import tr
    from views.main_window import MainWindow
    win = MainWindow()
    try:
        tray = win.georef_tray
        assert tray.objectName() == "tray_georef"          # same place
        assert tray.windowTitle() == tr("Site and terrain")
        assert tray.widget() is tray.site
        # The old panels live on, hidden, as the code behind the tab.
        assert tray.base_map.isHidden() and tray.survey.isHidden()
        assert tray.base_map.parentWidget() is tray.site
        assert tray.site._bm is tray.base_map
        # A terrain button takes the window's own tool.
        btn = next(b for b in _buttons(tray.site)
                   if b.property("icon_key") == "terrain_grid")
        btn.click()
        assert win._tool_actions["terrain_grid"].isChecked()
        assert btn.isChecked()
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_opening_a_georeferenced_file_fills_the_tab(tmp_path):
    from formats import igz
    from views.main_window import MainWindow
    from core.scene import Scene
    from georef.datum import SceneDatum
    from georef.tiles import PRESETS, TileLayer
    scene = Scene()
    scene.georef = SceneDatum(-15.601361, -72.870139, north=12.0)
    layer = TileLayer(PRESETS["esri_imagery"], zoom=17)
    layer.set_rectangle(400.0, 300.0)
    layer.opacity = 0.6
    scene.tile_layer = layer
    path = tmp_path / "plaza.igz"
    igz.save_scene(scene, path)
    win = MainWindow()
    try:
        win.show()
        win.set_tray_shown(win.georef_tray, True)
        win.georef_tray.raise_()
        assert win.open_path(path)
        QApplication.processEvents()
        site = win.georef_tray.site
        site.sync()            # whether shown or not offscreen, it is right
        assert site.lat.value() == pytest.approx(-15.601361)
        assert site.north.value() == pytest.approx(12.0)
        assert site.opacity.value() == 60
        assert site.zoom.value() == 17
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()
