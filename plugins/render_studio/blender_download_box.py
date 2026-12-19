# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The "Download Blender" button with its progress bar (issue #1919 of IngeTrazo).

When no Blender is found, one
button fetches the official portable build (``blender_download.py``) and
``installed(path)`` is emitted when it is ready to use. Hidden where the
download is not possible (Snap, Flatpak, unknown systems)."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from . import blender_download as bd
from .i18n import tr


class _Worker(QThread):
    progress = Signal(int, int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop = False

    def cancel(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            path = bd.download_blender(
                progress=lambda a, b: self.progress.emit(a, b),
                cancelled=lambda: self._stop)
        except bd.Cancelled:
            self.failed.emit("")
        except bd.DownloadError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 — never leave the button stuck
            self.failed.emit(str(exc))
        else:
            self.done.emit(path)


class BlenderDownloadBox(QWidget):
    """Button + progress + cancel. ``installed(path)`` on success."""

    installed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker: _Worker | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._button = QPushButton(
            tr("Download Blender (about {mb} MB)").format(mb=bd.APPROX_MB))
        self._button.setToolTip(tr(
            "Downloads the official Blender from blender.org into IngeTrazo's "
            "own folder. Nothing is installed on your system."))
        self._button.clicked.connect(self.start)
        lay.addWidget(self._button)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self._bar = QProgressBar()
        self._bar.setTextVisible(True)
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.clicked.connect(self._on_cancel)
        h.addWidget(self._bar, 1)
        h.addWidget(self._cancel)
        self._row = row
        row.setVisible(False)
        lay.addWidget(row)
        self._msg = QLabel("")
        self._msg.setWordWrap(True)
        self._msg.setVisible(False)
        lay.addWidget(self._msg)
        self.setVisible(bd.supported())

    def busy(self) -> bool:
        return self._worker is not None

    def start(self) -> None:
        if self._worker is not None:
            return
        self._button.setEnabled(False)
        self._row.setVisible(True)
        self._bar.setRange(0, 0)
        self._bar.setFormat("")
        self._say(tr("Connecting to blender.org…"))
        w = _Worker(self)
        w.progress.connect(self._on_progress)
        w.done.connect(self._on_done)
        w.failed.connect(self._on_failed)
        w.finished.connect(self._cleanup)
        self._worker = w
        app = QApplication.instance()
        if app is not None:                 # never quit with the thread alive
            app.aboutToQuit.connect(self._stop_now)
        w.start()

    def _stop_now(self) -> None:
        w = self._worker
        if w is not None:
            w.cancel()
            w.wait(5000)

    def _on_cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._cancel.setEnabled(False)

    def _on_progress(self, done: int, total: int) -> None:
        if done < 0:
            self._bar.setRange(0, 0)
            self._say(tr("Unpacking Blender…"))
            self._cancel.setEnabled(False)
        elif total > 0:
            self._bar.setRange(0, 1000)
            self._bar.setValue(int(1000 * done / total))
            self._bar.setFormat(f"{done / 1e6:.0f} / {total / 1e6:.0f} MB")
            self._say(tr("Downloading Blender…"))

    def _on_done(self, path: str) -> None:
        self._say(tr("Blender is ready."))
        self.installed.emit(path)

    def _on_failed(self, why: str) -> None:
        self._say(tr(why) if why else tr("Download cancelled."))

    def _cleanup(self) -> None:
        w, self._worker = self._worker, None
        if w is not None:
            w.deleteLater()
        self._button.setEnabled(True)
        self._cancel.setEnabled(True)
        self._row.setVisible(False)

    def _say(self, text: str) -> None:
        self._msg.setText(text)
        self._msg.setVisible(bool(text))
