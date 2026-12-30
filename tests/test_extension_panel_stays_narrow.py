# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An extension's panel cannot widen the side area.

The right-hand tabs share one dock area, so the widest tab's minimum is
everyone's. The «Textures» extension ends in a row of three buttons
(«Get online…», «Import downloaded ZIP / images…», «Rescan»): with its tab
open the whole side went more than twice as wide, and the splitter would
not narrow it (a user's report, 01-12, with 16 extension tabs). Each
extension panel now sits in a scroll area: the tab may be narrower than
the panel, which then scrolls sideways."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

_app = QApplication.instance() or QApplication([])

#: The trays' own floor (``views.tray._scrolled``) plus a little slack, as
#: in tests/test_trays_stay_narrow.py.
BUDGET = 245


@pytest.fixture
def qapp(tmp_path, monkeypatch):
    path = tmp_path / "prefs.ini"
    import PySide6.QtCore as qc
    import views.main_window as mw
    factory = lambda *a: QSettings(str(path), QSettings.IniFormat)  # noqa: E731
    monkeypatch.setattr(qc, "QSettings", factory)
    monkeypatch.setattr(mw, "QSettings", factory, raising=False)
    return _app


def _wide_panel() -> QWidget:
    """Laid out like the «Textures» extension's panel."""
    panel = QWidget()
    lay = QVBoxLayout(panel)
    combo = QComboBox()
    combo.addItem("All categories of every texture library on this machine")
    lay.addWidget(combo)
    row = QHBoxLayout()
    for text in ("Get online…", "Import downloaded ZIP / images…", "Rescan"):
        row.addWidget(QPushButton(text))
    lay.addLayout(row)
    panel.wide = row
    return panel


def test_a_wide_extension_panel_leaves_the_side_narrow(qapp):
    from views.extension_api import ExtensionApp
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    qapp.processEvents()
    panel = _wide_panel()
    assert panel.minimumSizeHint().width() > BUDGET + 100   # the trouble
    dock = ExtensionApp(w, "texturas_prueba").add_panel("Textures", panel)
    w.set_tray_shown(dock, True)
    dock.raise_()
    qapp.processEvents()
    # The tab, and with it the side area, keeps the trays' floor…
    assert dock.minimumSizeHint().width() <= BUDGET
    assert w.tray.minimumSizeHint().width() <= BUDGET
    # …the panel is all there, scrolled sideways when the tab is narrower…
    scroll = dock.findChild(QScrollArea, "extension_panel_scroll")
    assert scroll is not None and scroll.widget() is panel
    # …and the extension still finds its own panel where it put it.
    assert dock.widget() is panel
    # Asking again returns the same tab, as before.
    assert ExtensionApp(w, "texturas_prueba").add_panel(
        "Textures", QWidget()) is dock
    w.close()


def test_a_shared_tab_scrolls_the_same_way(qapp):
    from views.extension_api import ExtensionApp
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    qapp.processEvents()
    first = ExtensionApp(w, "a").add_panel("AI", QWidget(), panel="ia_prueba")
    second = ExtensionApp(w, "b").add_panel("AI", _wide_panel(),
                                            panel="ia_prueba")
    assert second is first
    qapp.processEvents()
    assert first.minimumSizeHint().width() <= BUDGET
    w.close()
