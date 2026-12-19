# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A file whose drive does not answer keeps nobody waiting by force."""
from __future__ import annotations

import os
import time

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QProgressDialog, QWidget

from views import file_wait


@pytest.fixture
def window():
    QApplication.instance() or QApplication([])
    w = QWidget()
    yield w
    w.deleteLater()


def test_a_file_at_hand_passes_and_so_does_one_that_is_missing(window, tmp_path):
    f = tmp_path / "a.igz"
    f.write_bytes(b"x" * 100)
    assert file_wait.file_arrived(window, f)
    assert file_wait.file_arrived(window, tmp_path / "gone.igz")
    assert not window.findChildren(QProgressDialog)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_drive_that_never_answers_can_be_left(window, tmp_path):
    # Opening a pipe nobody writes to waits for ever, as a stuck cloud does.
    f = tmp_path / "cloud.igz"
    os.mkfifo(f)
    beats = []
    clock = QTimer()
    clock.timeout.connect(lambda: beats.append(1))
    clock.start(10)

    def leave():
        for d in window.findChildren(QProgressDialog):
            assert "cloud.igz" in d.labelText()
            d.cancel()
    QTimer.singleShot(500, leave)
    start = time.monotonic()
    assert not file_wait.file_arrived(window, f, patience=0.1)
    assert time.monotonic() - start < 5
    assert len(beats) > 10                      # the window stayed alive
    with open(f, "wb"):                         # let the reader go
        pass


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_late_file_is_opened_when_it_comes(window, tmp_path):
    f = tmp_path / "cloud.igz"
    os.mkfifo(f)

    def deliver():
        with open(f, "wb") as out:
            out.write(b"here")
    QTimer.singleShot(400, deliver)
    assert file_wait.file_arrived(window, f, patience=0.1)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_cancel_is_pressed_with_the_mouse(window, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    f = tmp_path / "cloud.igz"
    os.mkfifo(f)

    def press():
        for d in window.findChildren(QProgressDialog):
            QTest.mouseClick(d.findChild(QPushButton), Qt.LeftButton)
    QTimer.singleShot(500, press)
    assert not file_wait.file_arrived(window, f, patience=0.1)
    with open(f, "wb"):
        pass


@pytest.mark.parametrize("name", ["no.igz", "no.skp", "no.dae", "no.dxf"])
def test_a_missing_file_is_said_the_same_for_every_format(
        name, tmp_path, monkeypatch):
    """Named on the command line it was passed over in silence."""
    from PySide6.QtWidgets import QMessageBox
    from main import _open_document_in
    from views.main_window import MainWindow
    QApplication.instance() or QApplication([])
    said = []
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda _w, _t, text: said.append(text)))
    win = MainWindow()
    try:
        _open_document_in(win, tmp_path / name)
        for _ in range(5):
            QApplication.processEvents()
        assert len(said) == 1 and name in said[0]
        assert len(win.documents()) == 1 and win._doc_is_blank()
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()
