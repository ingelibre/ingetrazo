# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Entity Info keeps a steady height: clicking from a face to an edge or to
nothing never shrinks it, so the panels below it don't slide up and down
with every click (23-09), even with the rows #1521 added."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _window():
    from views.main_window import MainWindow
    win = MainWindow()
    win.show()
    _app.processEvents()
    return win


def test_the_panel_never_shrinks_when_the_selection_changes():
    win = _window()
    vp = win.viewport
    try:
        scene = vp.scene
        face = scene.mesh.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                                    QVector3D(1, 1, 0), QVector3D(0, 1, 0)])
        panel = win.tray.entity_info
        scene.select([])
        panel.refresh()
        empty = panel.minimumHeight()
        scene.select([face])
        panel.refresh()
        with_face = panel.minimumHeight()
        assert with_face >= empty
        edge = next(iter(scene.mesh.edges))
        for sel in ([edge], [], [face], []):
            scene.select(sel)
            panel.refresh()
            assert panel.minimumHeight() == with_face
    finally:
        win._saved_version = vp.scene.version
        win.close()

