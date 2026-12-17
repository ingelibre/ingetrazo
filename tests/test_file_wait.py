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
