# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Save As on a document never saved proposes the name its tab shows,
in the interface's language: «Sin título.igz» in Spanish, not
«untitled.igz» (Windows round 0.6.5). The exports of such a document
follow it."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def spanish():
    from core import i18n
    before = i18n.current_language()
    i18n.set_language("es")
    yield
    i18n.set_language(before)


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def _proposed(monkeypatch, call):
    from views import main_window as mw
    seen = []

    def fake(parent, caption, name, *a, **k):
        seen.append(name)
        return "", ""
    monkeypatch.setattr(mw.file_dialogs, "getSaveFileName", fake)
    call()
    assert seen
    return seen[-1]


def test_save_as_proposes_the_translated_untitled(spanish, win, monkeypatch):
    assert win.active_document().display_name() == "Sin título"
    assert _proposed(monkeypatch, win._on_save_as) == "Sin título.igz"


def test_exports_of_an_unsaved_document_use_it_too(spanish, win,
                                                   monkeypatch):
    name = _proposed(monkeypatch, win._on_export_image)
    assert name == "Sin título.png"


def test_a_saved_document_keeps_its_file_name(spanish, win, monkeypatch,
                                              tmp_path):
    win._current_path = tmp_path / "casa.igz"
    assert _proposed(monkeypatch, win._on_save_as) == "casa.igz"


def test_the_name_is_a_valid_file_name(win, monkeypatch):
    """A translation with a character a file name cannot hold."""
    from core import i18n
    monkeypatch.setattr(i18n, "tr", lambda text, **k: "Sin: título?/x")
    from views import main_window as mw
    monkeypatch.setattr(mw, "tr", lambda text, **k: "Sin: título?/x")
    assert win._untitled_base() == "Sin título x"
