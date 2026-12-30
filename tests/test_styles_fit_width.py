# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Styles panel's Edit pages fit the width of the side tray: a control
that does not fit beside its name goes below it — it used to be cut on the
right, with no way to scroll to it — and comes back when there is room."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QSettings
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QScrollBar, QSlider,
                               QSpinBox, QWidget)

_app = QApplication.instance() or QApplication([])


def _settle():
    for _ in range(6):
        _app.processEvents()


@pytest.fixture
def make_panel(tmp_path, monkeypatch):
    import core.style as styles
    monkeypatch.setattr(styles, "_settings", lambda: QSettings(
        str(tmp_path / "styles.ini"), QSettings.IniFormat))
    from core import i18n
    from tests.test_styles_window import _Window
    from views.tray import StylesPanel
    made = []
    before = i18n.current_language()

    def make(lang="en"):
        i18n.set_language(lang)
        window = _Window()
        panel = StylesPanel(window)
        window.panel = panel
        made.append((window, panel))
        for sec in panel._background_sections:
            sec.set_open(True)
        panel._tabs.setCurrentIndex(1)
        panel.resize(400, 900)
        panel.show()
        _settle()
        return panel

    yield make
    i18n.set_language(before)
    for _window, panel in made:
        panel.close()
        panel.deleteLater()


def _cut(scroll) -> list:
    view = scroll.viewport()
    out = []
    for w in scroll.widget().findChildren(QWidget):
        if not w.isVisible() or isinstance(w, QScrollBar):
            continue
        right = w.mapTo(view, QPoint(0, 0)).x() + w.width()
        if right > view.width():
            out.append((type(w).__name__, w.accessibleName(),
                        right - view.width()))
    return out


@pytest.mark.parametrize("lang", ["en", "es", "de", "ru", "mk", "ro", "lo"])
def test_nothing_is_cut_at_any_width_of_the_tray(make_panel, lang):
    panel = make_panel(lang)
    for width in (400, 360, 320):
        panel.resize(width, 900)
        for index in range(panel._edit_stack.count()):
            panel._select_category(index)
            _settle()
            assert not _cut(panel._edit_stack.widget(index)), (width, index)


def _below(name, field) -> bool:
    return field.mapTo(field.window(), QPoint(0, 0)).y() >= (
        name.mapTo(name.window(), QPoint(0, 0)).y() + name.height())


def test_only_the_rows_that_do_not_fit_go_below_and_come_back(make_panel):
    panel = make_panel("es")
    panel._select_category(1)
    panel.resize(700, 900)
    _settle()
    modes = panel._face_modes.button(0)
    name = panel._edit_stack.widget(1).widget().layout().itemAtPosition(
        0, 0).widget()
    assert not _below(name, modes)
    wide = modes.mapTo(panel, QPoint(0, 0))
    panel.resize(320, 900)
    _settle()
    assert _below(name, modes)
    # A colour is narrow: it stays beside its name.
    grid = panel._edit_stack.widget(1).widget().layout()
    row = grid.getItemPosition(grid.indexOf(panel._front_c))[0]
    assert not _below(grid.itemAtPosition(row, 0).widget(), panel._front_c)
    panel.resize(700, 900)
    _settle()
    assert modes.mapTo(panel, QPoint(0, 0)) == wide


def test_the_modeling_controls_go_to_one_column_and_back():
    from views.modeling_panel import ModelingPanel
    panel = ModelingPanel(lambda: None, lambda: None)
    panel.show()
    first, second = (panel.colors[k] for k in ("selected",
                                               "section_inactive"))
    for width, one_column in ((2000, False), (10, True), (2000, False)):
        panel.fit_width(width)
        _settle()
        assert (first.x() == second.x()) is one_column
        assert (first.y() == second.y()) is not one_column
        shown = [*panel.colors.values(), *panel.visibility.values(),
                 panel.cut_width]
        assert all(w.isVisible() for w in shown)
    panel.close()


def test_the_watermark_buttons_take_two_lines_and_back():
    from core.style import Style
    from views.watermarks_panel import WatermarksPanel
    marks = WatermarksPanel(Style, lambda: None)
    marks.show()
    for width, two_lines in ((2000, False), (10, True), (2000, False)):
        marks.fit_width(width)
        _settle()
        assert (marks.remove.y() > marks.add.geometry().bottom()) is two_lines
        assert abs(marks.up.geometry().center().y()
                   - marks.remove.geometry().center().y()) <= 2
    marks.close()


@pytest.fixture
def page():
    """A page of three rows: a short one, one of two widgets and a slider."""
    from views.fit_rows import FitRows
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    grid = QGridLayout(content)
    grid.setColumnStretch(1, 1)
    content.names, content.fields = [], []
    for line in range(3):
        name = QLabel(f"Row {line}")
        name.setFixedWidth(60)
        grid.addWidget(name, line, 0)
        content.names.append(name)
    short = QPushButton()
    short.setFixedWidth(40)
    grid.addWidget(short, 0, 1)
    pair = QHBoxLayout()
    wide = [QPushButton(), QPushButton()]
    for button in wide:
        button.setFixedWidth(80)
        pair.addWidget(button)
    grid.addLayout(pair, 1, 1)
    slide = QHBoxLayout()
    slider, value = QSlider(), QSpinBox()
    from PySide6.QtCore import Qt
    slider.setOrientation(Qt.Horizontal)
    value.setFixedWidth(50)
    slide.addWidget(slider, 1)
    slide.addWidget(value)
    grid.addLayout(slide, 2, 1)
    content.fields = [short, wide[0], slider]
    scroll.setWidget(content)
    scroll.fitter = FitRows(scroll, [[grid]])
    scroll.resize(500, 300)
    scroll.show()
    _settle()
    yield scroll
    scroll.close()
    scroll.deleteLater()


def test_any_grid_of_names_and_controls_fits(page):
    content = page.widget()
    state = lambda: [_below(n, f) for n, f in zip(content.names,
                                                  content.fields)]
    assert state() == [False, False, False]
    page.resize(245, 300)
    _settle()
    assert state() == [False, True, False]
    assert not _cut(page)
    # A slider keeps a track one can drag: it goes below before it is a stub.
    page.resize(205, 300)
    _settle()
    assert state() == [False, True, True]
    assert content.fields[2].width() >= 70
    page.resize(500, 300)
    _settle()
    assert state() == [False, False, False]


def test_a_longer_name_is_noticed_without_resizing(page):
    content = page.widget()
    content.names[1].setFixedWidth(400)
    _settle()
    assert _below(content.names[1], content.fields[1])
    content.names[1].setFixedWidth(60)
    _settle()
    assert not _below(content.names[1], content.fields[1])


def test_the_rows_settle_instead_of_moving_back_and_forth(page, monkeypatch):
    from views.fit_rows import FitRows
    moves = []
    real = FitRows._place
    monkeypatch.setattr(FitRows, "_place", staticmethod(
        lambda *a: (moves.append(1), real(*a))))
    page.resize(245, 300)
    for _ in range(40):
        _app.processEvents()
    seen = len(moves)
    assert 0 < seen < 10
    for _ in range(40):
        _app.processEvents()
    assert len(moves) == seen
