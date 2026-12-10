# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Style colors and visibility of the modeling aids."""
from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QGridLayout, QLabel, QPushButton, QWidget
from PySide6.QtGui import QColor

from core.i18n import tr
from core.modeling_style import modeling_color, set_modeling_visibility
from views.color_dialog import get_color


class ModelingPanel(QWidget):
    def __init__(self, scene_provider, changed, parent=None):
        super().__init__(parent)
        self._scene = scene_provider
        self._changed = changed
        self._updating = False
        grid = self._grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        self.colors = {}
        self._color_names = {}
        for key, label in (
                ("selected", tr("Selected")),
                ("locked", tr("Locked")),
                ("guides", tr("Guides")),
                ("section_inactive", tr("Inactive section")),
                ("section_active", tr("Active section")),
                ("section_cut", tr("Section cuts"))):
            text = QLabel(label)
            text.setWordWrap(True)
            self._color_names[key] = text
            button = QPushButton()
            button.setAutoDefault(False)
            button.setFixedSize(36, 24)
            button.setToolTip(label)
            if key == "locked":
                button.setToolTip(tr("Color of the selection outline for locked objects."))
            button.setAccessibleName(label)
            button.clicked.connect(lambda _checked=False, key=key: self._pick_color(key))
            self.colors[key] = button
        self._cut_width_name = QLabel(tr("Section cut width:"))
        self.cut_width = QDoubleSpinBox()
        self.cut_width.setRange(1, 20)
        self.cut_width.setDecimals(1)
        self.cut_width.setSingleStep(0.5)
        self.cut_width.setSuffix(tr(" px"))
        self.cut_width.valueChanged.connect(self._apply)
        self.visibility = {}
        for key, label in (
                ("show_hidden_geometry", tr("Hidden Geometry")),
                ("show_section_planes", tr("Section Planes")),
                ("color_by_layer", tr("Color by layer")),
                ("show_section_cuts", tr("Section Cuts")),
                ("show_guides", tr("Guides")),
                ("show_axes", tr("Model axes"))):
            check = QCheckBox(label)
            check.toggled.connect(self._apply)
            self.visibility[key] = check
        self._one_column = None
        self._place(False)

    def _place(self, one_column: bool) -> None:
        """Two columns of colours and switches; one in a narrow panel."""
        if one_column == self._one_column:
            return
        self._one_column = one_column
        grid = self._grid
        while grid.count():
            grid.removeWidget(grid.itemAt(0).widget())
        grid.setColumnStretch(2, 0 if one_column else 1)
        side = len(self.colors) if one_column else len(self.colors) // 2
        for index, (key, button) in enumerate(self.colors.items()):
            column, row = divmod(index, side)
            grid.addWidget(self._color_names[key], row, column * 2)
            grid.addWidget(button, row, column * 2 + 1)
        row = side
        grid.addWidget(self._cut_width_name, row, 0, 1, 2)
        if one_column:
            row += 1
            grid.addWidget(self.cut_width, row, 0, 1, 2)
        else:
            grid.addWidget(self.cut_width, row, 2, 1, 2)
        columns = 1 if one_column else 2
        for index, check in enumerate(self.visibility.values()):
            line, column = divmod(index, columns)
            grid.addWidget(check, row + 1 + line, column * 2, 1, 2)

    def fit_width(self, width: int) -> None:
        """Called by the page (views.fit_rows) with the width there is."""
        if not self._one_column:
            self._need = self._grid.minimumSize().width()
        self._place(self._need > width)

    def refresh(self):
        scene = self._scene()
        style = scene.display_style
        self._updating = True
        try:
            for key, button in self.colors.items():
                fallback = style.edge_color if key == "section_cut" else None
                color = modeling_color(style, key, fallback)
                rgb = ",".join(str(round(c * 255)) for c in color)
                button.setStyleSheet(f"QPushButton {{ background: rgb({rgb}); }}")
            self.cut_width.setValue(style.section_cut_width)
            for key, check in self.visibility.items():
                owner = style if key in ("show_guides", "color_by_layer") else scene
                check.setChecked(bool(getattr(owner, key)))
        finally:
            self._updating = False

    def _apply(self, *_args):
        if self._updating:
            return
        scene = self._scene()
        style = scene.display_style
        style.section_cut_width = self.cut_width.value()
        style.color_by_layer = self.visibility["color_by_layer"].isChecked()
        guides = self.visibility["show_guides"].isChecked()
        if guides != style.show_guides:
            style.show_guides = guides
            if not guides:
                for guide in scene.guides:
                    scene.selection.discard(guide)
            scene.version += 1
        for key, check in self.visibility.items():
            if key not in ("show_guides", "color_by_layer"):
                set_modeling_visibility(scene, key, check.isChecked())
        self._changed()

    def _pick_color(self, key):
        scene = self._scene()
        color = modeling_color(scene.display_style, key,
                               scene.display_style.edge_color if key == "section_cut" else None)
        chosen = get_color(QColor.fromRgbF(*color), self, self.colors[key].toolTip())
        if chosen.isValid():
            scene.display_style.modeling_colors[key] = (chosen.redF(), chosen.greenF(), chosen.blueF())
            self._changed()
