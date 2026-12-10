# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Exporting casa.obj…» is a passing message, like «Saving…»: as the
bar's standing text it came back once «Exported» timed out and stayed
after an export that failed."""
from __future__ import annotations

from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication, QMessageBox

_app = QApplication.instance() or QApplication([])


def _window():
    from views.main_window import MainWindow
    win = MainWindow()
    win.viewport.scene.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0),
                                      V(0, 2, 0)])
    win.viewport.scene.version += 1
    return win


def _close(win):
    win._confirm_discard = lambda *a, **k: True
    win._saved_version = win.viewport.scene.version
    win.close()


def _write(scene, path):
    path.write_text("x")


def _fail(scene, path):
    raise OSError("disco lleno")


def test_the_bar_goes_back_to_what_it_said_after_exporting(tmp_path):
    win = _window()
    try:
        bar = win.statusBar()
        bar.showMessage("Select objects")
        assert win._write_export("OBJ", tmp_path / "casa.obj", _write)
        bar._restore()
        assert "Exporting" not in bar.currentMessage()
        assert bar.currentMessage() == "Select objects"
    finally:
        _close(win)


def test_a_failed_export_does_not_leave_exporting_on_the_bar(tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: None))
    win = _window()
    try:
        bar = win.statusBar()
        bar.showMessage("Select objects")
        assert not win._write_export("OBJ", tmp_path / "casa.obj", _fail)
        bar._restore()
        assert "Exporting" not in bar.currentMessage()
    finally:
        _close(win)
