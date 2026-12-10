# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Choosing, turning and removing a style's 360° panorama: one way for the two
places that offer it, the Styles window and the Render tab."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QDoubleSpinBox, QHBoxLayout,
                               QMessageBox, QSlider, QWidget)

from core.i18n import tr
from views.filedialogs import file_dialogs


class RotationControl(QWidget):
    """The turn of the panorama in degrees: a slider for half a turn to each
    side, to drag while looking at the view, and the number beside it."""

    valueChanged = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(-180, 180)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(15)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-360.0, 360.0)
        self.spin.setDecimals(0)
        self.spin.setSingleStep(5.0)
        self.spin.setWrapping(True)
        self.spin.setSuffix(" °")
        for w in (self.slider, self.spin):
            w.setAccessibleName(tr("Rotation:"))
            w.setToolTip(tr(
                "Turns the panorama around the vertical, to line up the sun "
                "or a street with the model"))
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self._changed)
        row.addWidget(self.slider, 1)
        row.addWidget(self.spin)

    def value(self) -> float:
        return self.spin.value()

    def setValue(self, degrees: float) -> None:  # noqa: N802 — as Qt's own
        self.spin.setValue(degrees)

    def _changed(self, degrees: float) -> None:
        turn = round(degrees)
        # The same turn at either end: a slider dragged there stays there.
        if (self.slider.value() - turn) % 360:
            self.slider.blockSignals(True)
            self.slider.setValue(turn if abs(turn) <= 180
                                 else (turn + 180) % 360 - 180)
            self.slider.blockSignals(False)
        self.valueChanged.emit(degrees)


def choose_panorama(parent, window, current: str = "") -> str:
    """Ask for an equirectangular picture and read it once. Returns its path,
    or ``""`` when cancelled or when it cannot be used (which is said)."""
    from core.panorama_backdrop import load_pixels
    start = str(Path(current).parent) if current else str(Path.home())
    path, _ = file_dialogs.getOpenFileName(
        parent, tr("Choose a 360° panorama"), start,
        ";;".join((tr("Panoramas (*.hdr *.jpg *.jpeg *.png)"),
                   tr("HDR image (*.hdr)"),
                   tr("Pictures (*.jpg *.jpeg *.png)"))))
    if not path:
        return ""
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        pixels = load_pixels(path)           # read once: refuse a bad file
    except (OSError, ValueError, MemoryError) as exc:
        pixels = None
        error = str(exc)
    finally:
        QApplication.restoreOverrideCursor()
    if pixels is None:
        QMessageBox.warning(parent, tr("Panorama"), tr(
            "This picture cannot be used as a panorama:\n{error}",
            error=error))
        return ""
    h, w = pixels.shape[:2]
    status_bar = getattr(window, "statusBar", None)
    if abs(w / max(h, 1) - 2.0) > 0.05 and callable(status_bar):
        status_bar().showMessage(tr(
            "The picture is not 2:1: a 360° panorama will look stretched."),
            6000)
    return path


def put_panorama(style, path: str) -> None:
    """``path`` becomes the style's sky, which is switched on to show it."""
    style.panorama = path
    style.sky = True


def remove_panorama(style) -> None:
    style.panorama = ""
    style.panorama_rotation = 0.0
    style.panorama_exposure = 0.0
