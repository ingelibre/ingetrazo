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
import time

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QApplication, QProgressDialog

from core.i18n import tr

#: Seconds before saying anything: a file on a disk is in by then.
PATIENCE = 1.0
_PIECE = 1 << 23


def _read_through(path, arrived: threading.Event, stop: threading.Event):
    try:
        with open(path, "rb", buffering=0) as f:
            piece = bytearray(_PIECE)
            while not stop.is_set() and f.readinto(piece):
                pass
    except OSError:
        pass            # the loader meets the same error and tells the user
    finally:
        arrived.set()


def file_arrived(parent, path, patience: float = PATIENCE) -> bool:
    """True when ``path`` is at hand (or its error is, which the loader
    reports); False when the user stopped waiting for it."""
    arrived, stop = threading.Event(), threading.Event()
    # A daemon: one stuck in the drive must not hold the program's exit.
    threading.Thread(target=_read_through, args=(path, arrived, stop),
                     name="file-wait", daemon=True).start()
    start = time.monotonic()
    while not arrived.wait(0.02):
        if time.monotonic() - start >= patience:
            break
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
    if arrived.is_set():
        return True
    dlg = QProgressDialog(
        tr("Waiting for {name}…\nIts drive or cloud folder has not "
           "delivered it yet.", name=path.name), tr("Cancel"), 0, 0, parent)
    dlg.setWindowTitle("IngeTrazo")
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.show()
    try:
        while not arrived.wait(0.02):
            QApplication.processEvents()
            if dlg.wasCanceled() or getattr(parent, "_closed", False):
                stop.set()
                return False
        return True
    finally:
        dlg.close()
        dlg.deleteLater()
