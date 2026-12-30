# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The style's section fill pattern: one choice for every cut that has none
of its own, and taking those that have one back to it."""
from __future__ import annotations

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

from core.group import Group
from core.history import History, section_fills_as_the_style
from core.layers import Layer
from core.mesh import Mesh
from core.scene import Scene
from core.section import (FILL_PATTERNS, SectionBox, SectionPlane,
                          cuts_with_own_pattern, effective_fill)
from core.style import SECTION_FILL_PATTERNS, Style
from core.style_mix import mix_style_category

UP = V(0, 0, 1)


def _box(m, x0, y0, z0, x1, y1, z1):
    c = [V(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    for q in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6),
              (0, 2, 6, 4), (1, 5, 7, 3)):
        m.add_face([c[k] for k in q])


def _fill_scene(scene):
    """A hatched wall; plane A follows the style, plane B and the box have
    a pattern of their own."""
    scene.layers.append(Layer("Walls", hatch="brick"))
    wall = Group(Mesh(), name="Wall")
    _box(wall.mesh, 0, 0, 0, 4, 0.3, 3)
    wall.layer = "Walls"
    scene.groups.append(wall)
    a = SectionPlane(V(0, 0, 1), UP, name="A")
    b = SectionPlane(V(0, 0, 2), UP, name="B")
    b.fill = {"pattern": "cross", "color": (1.0, 0.0, 0.0)}
    box = SectionBox(V(-1, -1, -1), V(2, 2, 2), active=False, name="Box")
    box.fill = {"pattern": "hatch"}
    scene.section_planes += [a, b]
    scene.section_boxes.append(box)
    scene.set_active_section(a)
    scene.version += 1
    return a, b, box


def test_a_cut_follows_the_styles_pattern_unless_it_has_its_own():
    a = SectionPlane(V(), UP)
    style = Style()
    assert effective_fill(a, style)[0] == "solid"
    for pattern in SECTION_FILL_PATTERNS:
        assert pattern in FILL_PATTERNS
        style.section_fill_pattern = pattern
        assert effective_fill(a, style)[0] == pattern
    a.fill = {"color": (1.0, 0.0, 0.0)}          # a colour is not a pattern
    assert effective_fill(a, style)[:2] == ("layers", (1.0, 0.0, 0.0))
    a.fill = {"pattern": "solid"}
    assert effective_fill(a, style)[0] == "solid"
    a.fill = None
    style.section_fill = False                   # the master switch
    assert effective_fill(a, style)[0] == "none"


def test_the_pattern_travels_with_the_style_and_old_styles_stay_solid():
    style = Style(section_fill_pattern="layers")
    assert style.copy().section_fill_pattern == "layers"
    assert "section_fill_pattern" not in Style().to_dict()
    assert Style.from_dict({}).section_fill_pattern == "solid"
    for bad in ("plaid", "none", 3, None, ["solid"]):
        assert Style.from_dict(
            {"section_fill_pattern": bad}).section_fill_pattern == "solid"
    mixed = mix_style_category(Style(), style, "modeling")
    assert mixed.section_fill_pattern == "layers"
    assert mix_style_category(
        Style(), style, "faces").section_fill_pattern == "solid"


def test_the_pattern_is_kept_in_the_file_and_in_a_scene(tmp_path):
    from core.camera import OrbitCamera
    from core.saved_views import SavedView
    from formats import igz
    scene = Scene()
    _fill_scene(scene)
    scene.display_style = Style(section_fill_pattern="layers")
    view = SavedView.capture("Hatched", scene, OrbitCamera())
    igz.save_scene(scene, tmp_path / "fill.igz")
    loaded = Scene()
    igz.load_into(loaded, tmp_path / "fill.igz")
    assert loaded.display_style.section_fill_pattern == "layers"
    scene.display_style = Style()
    view.apply(scene, OrbitCamera())
    assert scene.display_style.section_fill_pattern == "layers"


def test_every_cut_back_to_the_style_in_one_undo_step():
    scene = Scene()
    a, b, box = _fill_scene(scene)
    history = History(scene)
    assert cuts_with_own_pattern(scene) == [b, box]
    history.execute(section_fills_as_the_style(cuts_with_own_pattern(scene)))
    assert cuts_with_own_pattern(scene) == []
    assert b.fill == {"color": (1.0, 0.0, 0.0)}             # its colour stays
    assert box.fill is None and a.fill is None
    history.undo()
    assert b.fill == {"pattern": "cross", "color": (1.0, 0.0, 0.0)}
    assert box.fill == {"pattern": "hatch"}
    history.redo()
    assert cuts_with_own_pattern(scene) == []


@pytest.fixture
def win():
    from views.main_window import MainWindow
    QApplication.instance() or QApplication([])
    window = MainWindow()
    yield window
    window._saved_version = window.viewport.scene.version


def test_the_panel_fills_every_cut_by_layer_and_back(win):
    scene = win.viewport.scene
    a, b, box = _fill_scene(scene)
    panel = win.styles_panel
    win._sync_style_menu()
    pick = panel._fill_pattern
    assert [pick.itemData(i) for i in range(pick.count())] == list(
        SECTION_FILL_PATTERNS)
    assert pick.currentData() == "solid"
    pick.setCurrentIndex(pick.findData("layers"))
    style = scene.display_style
    assert style.section_fill_pattern == "layers"
    assert effective_fill(a, style)[0] == "layers"
    assert effective_fill(b, style)[0] == "cross"

    assert not panel._own_fills.isHidden()
    assert panel._own_fills.text().endswith("2")
    panel._own_fills_reset.click()
    assert {effective_fill(c, style)[0] for c in (a, b, box)} == {"layers"}
    assert panel._own_fills.isHidden() and panel._own_fills_reset.isHidden()

    pick.setCurrentIndex(pick.findData("solid"))
    assert {effective_fill(c, style)[0] for c in (a, b, box)} == {"solid"}

    panel._fill.setChecked(False)
    assert not pick.isEnabled()
    assert effective_fill(a, style)[0] == "none"
    panel._fill.setChecked(True)
    assert pick.isEnabled() and pick.currentData() == "solid"


def test_the_panel_follows_the_browser_and_undo(win):
    scene = win.viewport.scene
    a, b, box = _fill_scene(scene)
    panel = win.styles_panel
    b.fill = box.fill = None
    win._sync_style_menu()
    assert panel._own_fills.isHidden()
    win.project_browser.outliner.set_plane_fill(a, pattern="layers")
    win.viewport.sceneVersionChanged.emit(scene.version)
    assert not panel._own_fills.isHidden()
    assert panel._own_fills.text().endswith("1")
    win.viewport.history.undo()
    win.viewport.sceneVersionChanged.emit(scene.version)
    assert panel._own_fills.isHidden()


def test_loading_a_style_shows_its_pattern_without_rewriting_it(win):
    scene = win.viewport.scene
    scene.display_style = Style(section_fill_pattern="cross")
    before = scene.display_style.to_dict()
    win._sync_style_menu()
    assert win.styles_panel._fill_pattern.currentData() == "cross"
    assert scene.display_style.to_dict() == before


def test_the_fill_rows_do_not_widen_the_page(win):
    _fill_scene(win.viewport.scene)
    panel = win.styles_panel
    win._sync_style_menu()
    page = panel._edit_stack.widget(4).widget()
    rows = (panel._fill_pattern_label, panel._fill_pattern,
            panel._own_fills, panel._own_fills_reset)
    assert not any(row.isHidden() for row in rows)

    def width():
        page.layout().invalidate()
        page.layout().activate()
        return page.minimumSizeHint().width()

    with_rows = width()
    for row in rows:
        row.hide()
    assert with_rows <= width()


# ---- The hatch picker's «Show the hatches in the model's cuts» ---------------

def _pick(win, monkeypatch, act):
    """Open the hatch picker of «Walls» and run ``act(grid)`` in it."""
    from views.layers_panel import HatchGrid
    panel = win.layers_dock.panel
    panel.refresh()
    monkeypatch.setattr(panel, "_popup", lambda menu, _at: act(
        next(w for w in menu.findChildren(HatchGrid))))
    panel.open_hatch_picker(["Walls"], win.viewport.scene.layer("Walls"))


def test_the_picker_shows_the_hatches_in_the_model_and_the_styles_follow(
        win, monkeypatch):
    scene = win.viewport.scene
    _fill_scene(scene)
    scene.display_style.section_fill_pattern = "cross"
    win._sync_style_menu()

    def on(grid):
        assert grid.model_check.isEnabled()
        assert not grid.model_check.isChecked()
        grid.model_check.click()
        assert scene.display_style.section_fill_pattern == "layers"
        grid.done.emit()
    _pick(win, monkeypatch, on)
    assert scene.display_style.section_fill_pattern == "layers"
    assert win.styles_panel._fill_pattern.currentData() == "layers"

    def off(grid):
        assert grid.model_check.isChecked()
        grid.model_check.click()
        grid.done.emit()
    _pick(win, monkeypatch, off)
    assert scene.display_style.section_fill_pattern == "solid"


def test_the_band_says_what_the_model_shows_and_keeps_its_height(
        win, monkeypatch):
    scene = win.viewport.scene
    a, b, box = _fill_scene(scene)
    scene.display_style.section_fill_pattern = "cross"
    heights = []

    def look(grid):
        assert "Cross-hatched" in grid.model_note.text()
        assert "palette(highlight)" in grid.model_band.styleSheet()
        heights.append(grid.model_band.sizeHint().height())
        grid.model_check.click()
        assert "Layers' hatches" in grid.model_note.text()
        assert "palette(highlight)" not in grid.model_band.styleSheet()
        heights.append(grid.model_band.sizeHint().height())
        grid.model_check.click()
        assert "Cross-hatched" in grid.model_note.text()
        grid.cancelled.emit()
    _pick(win, monkeypatch, look)

    scene.display_style.section_fill = False
    _pick(win, monkeypatch, lambda grid: (
        heights.append("No fill" in grid.model_note.text()),
        grid.cancelled.emit()))
    assert heights.pop() is True
    scene.display_style.section_fill = True
    a.fill = {"pattern": "hatch"}

    def own(grid):
        assert "Fill of this cut" in grid.model_note.text()   # in plain sight
        assert "palette(highlight)" not in grid.model_band.styleSheet()
        heights.append(grid.model_band.sizeHint().height())
        grid.cancelled.emit()
    _pick(win, monkeypatch, own)
    assert len(heights) == 3 and len(set(heights)) == 1


def test_cancel_puts_the_styles_fill_back(win, monkeypatch):
    scene = win.viewport.scene
    _fill_scene(scene)
    style = scene.display_style
    style.section_fill, style.section_fill_pattern = False, "cross"
    win._sync_style_menu()

    def act(grid):
        grid.model_check.click()
        assert (style.section_fill, style.section_fill_pattern) == (
            True, "layers")                       # fill off would show none
        grid.buttons["concrete"].click()
        grid.cancelled.emit()
    _pick(win, monkeypatch, act)
    assert (style.section_fill, style.section_fill_pattern) == (
        False, "cross")
    assert scene.layer("Walls").hatch == "brick"


def test_picking_a_hatch_alone_leaves_the_models_fill_alone(win, monkeypatch):
    scene = win.viewport.scene
    a, b, box = _fill_scene(scene)
    before = scene.display_style.to_dict()
    _pick(win, monkeypatch, lambda grid: (grid.buttons["concrete"].click(),
                                          grid.done.emit()))
    assert scene.layer("Walls").hatch == "concrete"
    assert scene.display_style.to_dict() == before
    assert b.fill["pattern"] == "cross" and box.fill == {"pattern": "hatch"}


def test_a_cut_with_its_own_fill_says_so_in_the_picker(win, monkeypatch):
    """A document of the version before: its plane asks for the hatches
    itself, under a style that knows nothing of them."""
    scene = win.viewport.scene
    a, b, box = _fill_scene(scene)
    seen = []

    def look(grid):
        seen.append((grid.model_check.isChecked(),
                     grid.model_check.isEnabled()))
        grid.done.emit()
    a.fill = {"pattern": "layers"}
    _pick(win, monkeypatch, look)
    a.fill = {"pattern": "hatch"}
    _pick(win, monkeypatch, look)
    a.fill = None
    _pick(win, monkeypatch, look)
    assert seen == [(True, False), (False, False), (False, True)]
    assert scene.display_style.section_fill_pattern == "solid"


def test_a_document_of_the_version_before_opens_and_saves_the_same(tmp_path):
    from formats import igz
    scene = Scene()
    a, b, box = _fill_scene(scene)
    a.fill = {"pattern": "layers"}
    assert "section_fill_pattern" not in scene.display_style.to_dict()
    igz.save_scene(scene, tmp_path / "old.igz")
    again = Scene()
    igz.load_into(again, tmp_path / "old.igz")
    got = [effective_fill(c, again.display_style)[0]
           for c in (*again.section_planes, *again.section_boxes)]
    assert got == ["layers", "cross", "hatch"]
    assert again.display_style.to_dict() == scene.display_style.to_dict()


def test_the_panel_says_when_no_layer_has_a_hatch(win):
    scene = win.viewport.scene
    _fill_scene(scene)
    panel = win.styles_panel
    panel.set_section_fill_choice(True, "layers")
    assert panel._no_hatches.isHidden()
    scene.layer("Walls").hatch = None
    panel.sync_section_fills()
    assert not panel._no_hatches.isHidden()
    panel.set_section_fill_choice(True, "solid")
    assert panel._no_hatches.isHidden()


#: Latin, Cyrillic and Greek: their text is as tall as the picker was
#: drawn for, and it must fit a laptop's 600 px WITHOUT scrolling.
_PLAIN_SCRIPTS = {"bg", "ca", "de", "el", "en", "es", "eu", "fr", "id", "it",
                  "mk", "pl", "pt-BR", "ro", "ru", "sr", "tr", "uk", "vi"}


def test_the_picker_with_the_check_still_fits_a_laptop(monkeypatch):
    """On a laptop (600 px for the picker) in every language. A script
    whose font is taller than the Latin one (Arabic, Lao, Thai... with the
    Noto fonts: 620-726 px) scrolls its catalogue and settings instead of
    running off the screen; the rest fit as they are."""
    from core import i18n
    from views.layers_panel import HatchGrid
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(HatchGrid, "_room_height", lambda self: 600)
    was = i18n.current_language()
    try:
        for lang in i18n.available_languages():
            i18n.set_language(lang)
            for shown, own in ((False, False), (True, False), (True, True)):
                grid = HatchGrid("brick", in_model=(
                    shown, own, i18n.tr("Cross-hatched")))
                assert grid.width() <= 1120 and grid.height() <= 600, lang
                if lang in _PLAIN_SCRIPTS:
                    assert grid.fit_scroll is None, lang
                room = (grid.width() - 20           # the picker's margins
                        - 22                        # the band's, its frame
                        - grid.model_note.indent())
                assert grid.model_note.fontMetrics().horizontalAdvance(
                    grid.model_note.text()) <= room, (lang, shown, own)
                grid.deleteLater()
    finally:
        i18n.set_language(was)


def test_a_picker_taller_than_its_screen_scrolls_and_keeps_its_answers(
        monkeypatch):
    """Taller than the room the screen gives it, the picker scrolls its
    catalogue and settings: never taller than the screen, «Done» and
    «Cancel» in sight at its foot, nothing cut on the right."""
    from PySide6.QtWidgets import QScrollArea
    from views.layers_panel import HatchGrid
    QApplication.instance() or QApplication([])
    whole = HatchGrid("brick", in_model=(True, False, "Solid"))
    assert whole.fit_scroll is None
    assert not whole.findChildren(QScrollArea, "hatchPickerScroll")
    tall, wide = whole.height(), whole.width()
    whole.deleteLater()
    room = tall - 150
    monkeypatch.setattr(HatchGrid, "_room_height", lambda self: room)
    grid = HatchGrid("brick", in_model=(True, False, "Solid"))
    try:
        assert grid.height() == room
        area = grid.fit_scroll
        assert area is not None and area.isAncestorOf(grid.settings)
        assert area.isAncestorOf(grid.scroll)
        assert not area.isAncestorOf(grid.done_button)
        assert not area.isAncestorOf(grid.model_check)
        grid.show()
        QApplication.processEvents()
        assert area.verticalScrollBar().maximum() > 0
        # As wide as before, plus the scroll bar: nothing narrower inside.
        assert grid.width() > wide
        assert area.widget().width() >= wide - 20
        foot = grid.done_button.mapTo(grid, grid.done_button.rect()
                                      .bottomLeft()).y()
        assert foot < grid.height()
    finally:
        grid.deleteLater()
