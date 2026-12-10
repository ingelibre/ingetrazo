# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Custom 1:N scales typed in the composer live in the document."""
from __future__ import annotations


def _items(combo) -> list:
    return [combo.itemText(i) for i in range(combo.count())]


def test_custom_scale_joins_the_document_and_its_frames(tmp_path):
    from core.scene import Scene
    from formats import igz as igz_format
    from views.composer import ComposerWindow
    from views.main_window import MainWindow

    win = MainWindow()
    comp = None
    try:
        scene = win.viewport.scene
        comp = ComposerWindow(win)
        assert "1:75" not in _items(comp.scale_combo)

        comp.scale_combo.setCurrentText("1:75")
        comp._on_scale_committed()                   # Enter in the box
        assert scene.custom_scales == [75.0]
        assert "1:75" in _items(comp.scale_combo)
        assert comp.scale_combo.currentText() == "1:75"
        comp._on_scale_committed()                   # no duplicates
        comp.scale_combo.setCurrentText("1:100")
        comp._on_scale_committed()                   # presets are not stored
        assert scene.custom_scales == [75.0]

        # It travels with the document…
        path = tmp_path / "escalas.igz"
        igz_format.save_scene(scene, path)
        fresh = Scene()
        igz_format.load_into(fresh, path)
        assert fresh.custom_scales == [75.0]
        # …and a composer over that document offers it on any frame.
        scene.custom_scales = list(fresh.custom_scales)
        comp._reload_scale_options()
        assert "1:75" in _items(comp.scale_combo)
        # A new document starts clean.
        scene.clear()
        assert scene.custom_scales == []
    finally:
        if comp is not None:
            comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()


def _frame_comp(monkeypatch):
    from views.composer import ComposerWindow, FrameItem
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame",
                        lambda self, frame: None)
    monkeypatch.setattr(ComposerWindow, "compute_hlr",
                        lambda self, frame: None)
    win = MainWindow()
    comp = ComposerWindow(win)
    item = next(it for it in comp.canvas.items()
                if isinstance(it, FrameItem))
    comp.canvas.clearSelection()
    item.setSelected(True)
    comp.on_selection_changed()
    return win, comp, item.model


def _close(win, comp):
    comp.close()
    win._saved_version = win.viewport.scene.version
    win.close()


def test_imperial_scales_are_offered_and_read(monkeypatch):
    """#1799 / #1479: architectural and engineering scales, inches on paper
    to feet, as the list's own entries."""
    from core.composition import parse_scale
    win, comp, frame = _frame_comp(monkeypatch)
    try:
        items = _items(comp.scale_combo)
        for label in ('1/8" = 1\'-0"', '1/4" = 1\'-0"', '1/2" = 1\'-0"',
                      '1" = 1\'-0"', '3" = 1\'-0"', '1" = 20\''):
            assert label in items
        combo = comp.scale_combo
        combo.setCurrentIndex(items.index('1/4" = 1\'-0"'))
        assert frame.scale_n == 48.0
        combo.setCurrentIndex(items.index('1" = 20\''))
        assert frame.scale_n == 240.0
        # Typed by hand too, with or without the spaces.
        combo.setCurrentText('3/16"=1\'-0"')
        assert frame.scale_n == 64.0
        assert parse_scale('1" = 1\'-6"') == 18.0
        assert parse_scale('1 1/2" = 1\'-0"') == 8.0
        # A frame at 1:96 shows its imperial name when selected again.
        frame.scale_n = 96.0
        comp.on_selection_changed()
        assert combo.currentText() == '1/8" = 1\'-0"'
        # An imperial scale is not stored as a document scale.
        comp._on_scale_committed()
        assert win.viewport.scene.custom_scales == []
    finally:
        _close(win, comp)


def test_custom_entry_asks_for_any_scale(monkeypatch):
    """«Custom…» says that any scale can be had (typing one worked, but
    nothing showed it): it asks, applies, and the document keeps it."""
    from views.composer import ComposerWindow
    from core.i18n import tr
    win, comp, frame = _frame_comp(monkeypatch)
    try:
        combo = comp.scale_combo
        idx = _items(combo).index(tr("Custom scale…"))
        assert idx == combo.count() - 1                   # last, visible
        frame.scale_n = 50.0
        comp.on_selection_changed()

        # Cancelled: the frame keeps its scale, the box shows it again.
        monkeypatch.setattr(ComposerWindow, "_ask_custom_scale",
                            lambda self, current: None)
        combo.setCurrentIndex(idx)
        combo.activated.emit(idx)
        assert frame.scale_n == 50.0
        assert combo.currentText() == "1:50"

        asked = []

        def _answer(self, current):
            asked.append(current)
            return 75.0
        monkeypatch.setattr(ComposerWindow, "_ask_custom_scale", _answer)
        combo.setCurrentIndex(idx)
        assert frame.scale_n == 50.0       # picking the entry changes nothing
        combo.activated.emit(idx)
        assert asked == [50.0]
        assert frame.scale_n == 75.0
        assert combo.currentText() == "1:75"
        assert win.viewport.scene.custom_scales == [75.0]
    finally:
        _close(win, comp)
