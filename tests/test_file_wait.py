# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A file whose drive does not answer keeps nobody waiting by force."""
from __future__ import annotations

import os
import threading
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


@pytest.mark.parametrize("reader", ["blocked", "fifo"])
@pytest.mark.parametrize("interval", [10, 120])
def test_a_drive_that_never_answers_can_be_left(
        window, tmp_path, monkeypatch, reader, interval):
    if reader == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("needs a named pipe")
    f = tmp_path / "cloud.igz"
    released = threading.Event()
    if reader == "fifo":
        # Opening a pipe nobody writes to waits forever, as a stuck cloud does.
        os.mkfifo(f)
    else:
        # Exercise the same wait/cancel path on platforms without named pipes.
        def blocked(_path, arrived, _stop, _problem):
            released.wait()
            arrived.set()
        monkeypatch.setattr(file_wait, "_read_through", blocked)
    beats = []
    clock = QTimer()

    def leave():
        for d in window.findChildren(QProgressDialog):
            assert "cloud.igz" in d.labelText()
            d.cancel()

    def beat():
        beats.append(1)
        # Cancel after observing a responsive event loop. A fixed 500 ms
        # deadline raced these callbacks on a busy CI runner (only 4 beats).
        if len(beats) > 10:
            leave()

    clock.timeout.connect(beat)
    clock.start(interval)  # 120 ms also exercises delayed timer delivery.
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(leave)
    watchdog.start(4000)
    start = time.monotonic()
    try:
        assert not file_wait.file_arrived(window, f, patience=0.1)
        assert time.monotonic() - start < 5
        assert len(beats) > 10                  # the window stayed alive
    finally:
        clock.stop()
        watchdog.stop()
        if reader == "fifo":
            with open(f, "wb"):                 # let the reader go, even on failure
                pass
        else:
            released.set()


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
