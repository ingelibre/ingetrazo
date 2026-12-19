# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Wait for a file whose drive may not answer, without freezing the window.

A cloud folder (pCloud, OneDrive, a network share) shows files it has not
brought yet, and opening one waits for the network with no time limit. The
loaders read on the interface's thread: with the cloud stuck, IngeTrazo
froze, and not even closing it by force ended it (16-12).

``file_arrived`` reads the file through in a thread of its own, so a drive
that never answers blocks that thread and nothing else. After a moment a
small dialog says so and lets the user give up. What was read stays in the
system's cache: the loader that follows does not wait again.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QProgressDialog

from core.i18n import tr

#: Seconds before saying anything: a file on a disk is in by then.
PATIENCE = 1.0
_PIECE = 1 << 23


def _read_through(path, arrived: threading.Event, stop: threading.Event,
                  problem: list):
    try:
        with open(path, "rb", buffering=0) as f:
            piece = bytearray(_PIECE)
            while not stop.is_set() and f.readinto(piece):
                pass
    except OSError as exc:
        problem.append(exc)
    finally:
        arrived.set()


def _until(done, flags, seconds: float | None = None) -> None:
    """Let the window live until ``done()``, or for ``seconds``. A loop of
    its own and not ``processEvents`` over and over: on Windows that let the
    keyboard through but no click, and Cancel could not be pressed."""
    loop = QEventLoop()
    look = QTimer()
    look.timeout.connect(lambda: done() and loop.quit())
    look.start(20)
    if seconds is not None:
        QTimer.singleShot(int(seconds * 1000), loop, loop.quit)
    if not done():
        loop.exec(flags)
    look.stop()


def file_arrived(parent, path, patience: float = PATIENCE,
                 problem: list | None = None) -> bool:
    """True when ``path`` is at hand, or its error is, which is added to
    ``problem``; False when the user stopped waiting for it."""
    arrived, stop = threading.Event(), threading.Event()
    # A daemon: one stuck in the drive must not hold the program's exit.
    threading.Thread(target=_read_through,
                     args=(path, arrived, stop,
                           [] if problem is None else problem),
                     name="file-wait", daemon=True).start()
    if arrived.wait(0.05):
        return True
    _until(arrived.is_set, QEventLoop.ExcludeUserInputEvents, patience)
    if arrived.is_set():
        return True
    dlg = QProgressDialog(
        tr("Waiting for {name}…\nIts drive or cloud folder has not "
           "delivered it yet.", name=path.name), tr("Cancel"), 0, 0, parent)
    dlg.setWindowTitle("IngeTrazo")
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.show()

    def left() -> bool:
        return dlg.wasCanceled() or bool(getattr(parent, "_closed", False))
    try:
        _until(lambda: arrived.is_set() or left(), QEventLoop.AllEvents)
        if arrived.is_set():
            return True
        stop.set()
        return False
    finally:
        dlg.close()
        dlg.deleteLater()
