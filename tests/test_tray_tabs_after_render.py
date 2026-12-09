# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Windows round 0.6.5: after Render (Render Studio's tab), the Properties
tab could not be brought to the front until Window ▸ Panels ▸ «Restore
default panels».

As the app starts (extensions after the window shows, #440) with a saved
layout, Render Studio's toolbar arrives late and the saved layout is
restored a second time with the window on screen
(``restore_late_toolbars``). Qt then left tab bars of earlier layouts
visible over the real one — one still listed the quick render, closed —
and a click on their Properties tab did nothing. Those leftovers are
hidden now; every tray tab bar on screen is a real one."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import extensions  # noqa: E402
from core import render_blender as rb  # noqa: E402
from core.paths import app_root  # noqa: E402

_app = QApplication.instance() or QApplication([])

pytestmark = pytest.mark.usefixtures("vendored_extensions")


def _settle(n=6):
    for _ in range(n):
        QApplication.processEvents()


def _start(monkeypatch):
    """The window as main.py makes it: shown, then the extensions."""
    monkeypatch.setattr(extensions, "plugin_dirs",
                        lambda: [app_root() / "plugins"])
    monkeypatch.setattr(rb, "find_blender", lambda saved=None:
                        rb.BlenderFound(["/x/blender"], "/x/blender"))
    from views.main_window import MainWindow
    win = MainWindow(defer_extensions=True)
    win.resize(1400, 900)
    win.show()
    _settle(2)
    win.load_extensions()
    _settle()
    return win


def _close(win):
    for d in win._extension_docks:
        sync = getattr(d.widget(), "_sync", None)
        if sync is not None:
            sync.stop()
    win._saved_version = win.viewport.scene.version
    win.close()
    _settle(2)


def _render(win):
    owners = win.__dict__.get("_ext_action_owner", {})
    entry = next(a for a in win._ext_menu.actions()
                 if a.menu() is None and owners.get(a) == "render_blender")
    entry.trigger()
    _settle()


def _bars_on_screen(win, studio):
    """The tray tab bars on screen with Properties: each a real one."""
    bars = [b for b in win._dock_tab_bars() if b.isVisible()
            and any(win._dock_of_tab(b, i) is win.tray
                    for i in range(b.count()))]
    assert bars
    for bar in bars:
        docks = [win._dock_of_tab(bar, i) for i in range(bar.count())]
        assert all(not d.isHidden() for d in docks), \
            [d.objectName() for d in docks]
        assert studio in docks
    return bars


@pytest.fixture
def fresh_panels():
    st = QSettings()
    for key in ("ui/hidden_trays", "ui/known_trays"):
        st.remove(key)
    yield
    for key in ("ui/hidden_trays", "ui/known_trays", "ui/window_state"):
        st.remove(key)


def test_properties_comes_to_the_front_after_render(monkeypatch,
                                                    fresh_panels):
    from PySide6.QtTest import QTest
    win = _start(monkeypatch)                  # a first start, then saved
    _render(win)
    _close(win)
    win = _start(monkeypatch)                  # the next start
    try:
        _render(win)
        studio = win.extension_panels()["extension_render_studio"]
        assert not studio.isHidden()
        bars = _bars_on_screen(win, studio)
        # Another tab opened and closed: the window laid out again.
        for on in (True, False):
            win.set_tray_shown(win.bim_tray, on)
            _settle()
            assert _bars_on_screen(win, studio)
        # Each bar on screen answers: its Properties tab brings it front.
        for bar in bars:
            win.set_tray_shown(studio, True)
            _settle()
            i = next(i for i in range(bar.count())
                     if win._dock_of_tab(bar, i) is win.tray)
            QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier,
                             bar.tabRect(i).center())
            _settle()
            assert not win.tray.visibleRegion().isEmpty()
    finally:
        _close(win)


def test_tab_strip_brings_properties_back_after_closing_render(
        monkeypatch, fresh_panels):
    """Windows round 0.6.5: with more tabs than fit, closing the Render
    panel left the strip scrolled with Properties out of sight (x=-100)
    and its arrows did not bring it back: the arrows clicked were those
    of a leftover bar. The one bar on screen shows its current tab and
    its left arrow brings Properties back."""
    from PySide6.QtWidgets import QToolButton
    win = _start(monkeypatch)
    for tray in (win.bim_tray, win.georef_tray):
        win.set_tray_shown(tray, True)
        _settle()
    _render(win)
    _close(win)
    win = _start(monkeypatch)                  # the next start
    try:
        _render(win)
        studio = win.extension_panels()["extension_render_studio"]
        win.resizeDocks([studio], [60], Qt.Horizontal)   # as narrow as it goes
        _settle()
        win.set_tray_shown(studio, False)
        _settle()
        bars = [b for b in win._dock_tab_bars() if b.isVisible()
                and any(win._dock_of_tab(b, i) is win.tray
                        for i in range(b.count()))]
        assert len(bars) == 1
        bar = bars[0]
        shown = bar.tabRect(bar.currentIndex())
        assert shown.x() >= 0 and shown.x() < bar.width()
        props = next(i for i in range(bar.count())
                     if win._dock_of_tab(bar, i) is win.tray)
        left = next(b for b in bar.findChildren(QToolButton)
                    if b.objectName() == "ScrollLeftButton")
        for _ in range(bar.count()):
            if bar.tabRect(props).x() >= 0:
                break
            assert left.isVisible() and left.isEnabled()
            left.click()
            _settle()
        assert bar.tabRect(props).x() >= 0
    finally:
        _close(win)
