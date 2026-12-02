# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Material for the render…» (#194, #1063): how a named material answers
light in Render with Blender, beyond the six finishes.

The finish stays the starting point — chosen here or guessed from the name
— and each slider adjusts one channel of it: reflection (the roughness
turned round), metallic, transparency with its refraction index, relief
and the surface's own light with its colour temperature. A grey mark on
each slider shows the finish's own value, so the user sees how far they
moved from it. Only the channels the user touched and left away from the
finish are kept (``Material.render``); «Reset to the finish» drops them.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QSlider,
                               QStyle, QStyleOptionSlider, QVBoxLayout)

from core import finish as fin
from core.i18n import tr


class MarkedSlider(QSlider):
    """A horizontal slider with a grey mark at a reference value."""

    def __init__(self, parent=None) -> None:
        super().__init__(Qt.Horizontal, parent)
        self._mark = None

    def set_mark(self, value) -> None:
        self._mark = None if value is None else int(round(value))
        self.update()

    def mark(self):
        return self._mark

    def paintEvent(self, ev) -> None:              # noqa: N802 — Qt override
        super().paintEvent(ev)
        if self._mark is None:
            return
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        span = max(1, groove.width() - handle.width())
        x = groove.x() + handle.width() // 2 + QStyle.sliderPositionFromValue(
            self.minimum(), self.maximum(), self._mark, span,
            opt.upsideDown)
        p = QPainter(self)
        # From the text's colour: it shows on a light and on a dark theme.
        color = self.palette().windowText().color()
        color.setAlpha(170)
        p.setPen(QPen(color, 2))
        p.drawLine(x, groove.center().y() - 8, x, groove.center().y() + 8)
        p.end()


# Each row: channel, label, slider scale (stored value × scale = slider
# int), shown decimals, suffix, and whether the slider runs backwards
# (reflection is the roughness turned round).
_ROWS = (
    ("roughness", "Reflection", 100, 0, " %", True),
    ("metallic", "Metallic", 100, 0, " %", False),
    ("transmission", "Transparency", 100, 0, " %", False),
    ("ior", "Refraction index", 100, 2, "", False),
    ("bump", "Relief", 100, 0, " %", False),
    ("emission", "Own light", 2, 1, "", False),
    ("emission_k", "Light colour", 0.01, 0, " K", False),
)


class MaterialRenderDialog(QDialog):
    """Edits a copy of one material's finish and adjustments; read the
    result from :meth:`finish` and :meth:`render`."""

    def __init__(self, name: str, finish, render, guessed: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Material for the render: {name}", name=name))
        self._guessed = guessed if guessed in fin.FINISHES else "matte"
        self._own = set((fin.clean(render) or {}))
        self._values = fin.effective(self._base_finish(finish), render)
        self._rows: dict = {}

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel(tr("Finish:")))
        self.finish_box = QComboBox(self)
        self.finish_box.addItem(tr("Automatic: {finish}",
                                   finish=tr(fin.LABELS[self._guessed])), None)
        for key in fin.FINISHES:
            self.finish_box.addItem(tr(fin.LABELS[key]), key)
        self.finish_box.setCurrentIndex(
            max(0, self.finish_box.findData(
                finish if finish in fin.FINISHES else None)))
        self.finish_box.currentIndexChanged.connect(self._on_finish)
        top.addWidget(self.finish_box, 1)
        root.addLayout(top)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        for i, (key, label, scale, decimals, suffix, flip) in enumerate(_ROWS):
            row = i if i < 5 else i + 1
            if i == 5:
                line = QFrame(self)
                line.setFrameShape(QFrame.HLine)
                line.setFrameShadow(QFrame.Sunken)
                grid.addWidget(line, 5, 0, 1, 3)
            lab = QLabel(tr(label))
            slider = MarkedSlider(self)
            lo, hi = fin.CHANNELS[key]
            if flip:
                slider.setRange(0, int(round((hi - lo) * scale)))
            else:
                slider.setRange(int(round(lo * scale)),
                                int(round(hi * scale)))
            spin = QDoubleSpinBox(self)
            spin.setDecimals(decimals)
            spin.setSuffix(suffix)
            if suffix == " %":
                spin.setRange(0.0, 100.0)
                spin.setSingleStep(1.0)
            else:
                spin.setRange(lo, hi)
                spin.setSingleStep(1.0 / scale)
            spin.setAccessibleName(tr(label))
            slider.setAccessibleName(tr(label))
            lab.setBuddy(spin)
            grid.addWidget(lab, row, 0)
            grid.addWidget(slider, row, 1)
            grid.addWidget(spin, row, 2)
            self._rows[key] = (slider, spin, scale, flip, lab)
            slider.valueChanged.connect(
                lambda v, k=key: self._on_slider(k, v))
            spin.valueChanged.connect(lambda v, k=key: self._on_spin(k, v))
        root.addLayout(grid)

        self.note = QLabel(tr("The grey mark on each slider is the finish's "
                              "own value."))
        self.note.setWordWrap(True)
        self.note.setEnabled(False)
        root.addWidget(self.note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel, parent=self)
        self.reset_button = QPushButton(tr("Reset to the finish"))
        self.reset_button.clicked.connect(self.reset)
        buttons.addButton(self.reset_button, QDialogButtonBox.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._show_all()

    # ---- the model ----------------------------------------------------------
    def _base_finish(self, finish=None) -> str:
        if finish is None and hasattr(self, "finish_box"):
            finish = self.finish_box.currentData()
        return finish if finish in fin.FINISHES else self._guessed

    def _base(self) -> dict:
        return fin.effective(self._base_finish())

    def finish(self):
        """The chosen finish, or ``None`` for «Automatic»."""
        return self.finish_box.currentData()

    def render(self) -> dict | None:
        """The adjusted channels that differ from the finish."""
        base = self._base()
        out = {k: self._values[k] for k in self._own
               if abs(self._values[k] - base[k]) > 1e-6}
        return fin.clean(out)

    def reset(self) -> None:
        """Every slider back to the finish's own value."""
        self._own.clear()
        self._values = self._base()
        self._show_all()

    def set_value(self, key: str, value: float) -> None:
        """Adjust one channel, as moving its slider does."""
        lo, hi = fin.CHANNELS[key]
        self._values[key] = min(hi, max(lo, float(value)))
        self._own.add(key)
        self._show_all()

    # ---- the widgets -----------------------------------------------------------
    def _on_finish(self, _index) -> None:
        base = self._base()
        for key in fin.CHANNELS:
            if key not in self._own:
                self._values[key] = base[key]
        self._show_all()

    def _on_slider(self, key: str, pos: int) -> None:
        _slider, _spin, scale, flip, _lab = self._rows[key]
        lo, hi = fin.CHANNELS[key]
        value = hi - pos / scale if flip else pos / scale
        self.set_value(key, value)

    def _on_spin(self, key: str, shown: float) -> None:
        _slider, spin, _scale, flip, _lab = self._rows[key]
        if spin.suffix() == " %":
            value = 1.0 - shown / 100.0 if flip else shown / 100.0
        else:
            value = shown
        self.set_value(key, value)

    def _shown(self, key: str, value: float) -> float:
        _slider, spin, _scale, flip, _lab = self._rows[key]
        if spin.suffix() == " %":
            return (1.0 - value if flip else value) * 100.0
        return value

    def _pos(self, key: str, value: float) -> int:
        _slider, _spin, scale, flip, _lab = self._rows[key]
        lo, hi = fin.CHANNELS[key]
        return int(round((hi - value) * scale if flip else value * scale))

    def _show_all(self) -> None:
        base = self._base()
        for key, (slider, spin, _scale, _flip, lab) in self._rows.items():
            value = self._values[key]
            for w in (slider, spin):
                w.blockSignals(True)
            slider.setValue(self._pos(key, value))
            slider.set_mark(self._pos(key, base[key]))
            spin.setValue(self._shown(key, value))
            for w in (slider, spin):
                w.blockSignals(False)
            moved = abs(value - base[key]) > 1e-6
            font = lab.font()
            font.setBold(moved)
            lab.setFont(font)
        # The refraction index only means something for a surface light
        # goes through; the light's colour only for one that glows.
        see_through = self._values["transmission"] > 0.0
        glows = self._values["emission"] > 0.0
        for key, on in (("ior", see_through), ("emission_k", glows)):
            slider, spin, _s, _f, lab = self._rows[key]
            for w in (slider, spin, lab):
                w.setEnabled(on)
        self.reset_button.setEnabled(self.render() is not None)
