# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Saving casa.igz…» is a passing message (igz tests of the 0.6.5 round).

It was shown as the bar's standing text: once «Saved casa.igz.» timed out
the bar went back to «Saving casa.igz…» and stayed there, and a save that
failed left it there too — the document looked still being saved."""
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


def test_the_bar_goes_back_to_what_it_said_after_saving(tmp_path):
    win = _window()
    try:
        bar = win.statusBar()
        bar.showMessage("Select objects")           # a tool's standing hint
        win._do_save(tmp_path / "casa.igz")
        assert "Saved" in bar.currentMessage()
        bar._restore()                              # the 4 s are over
        assert bar.currentMessage() == "Select objects"
    finally:
        _close(win)


def test_a_failed_save_does_not_leave_saving_on_the_bar(tmp_path,
                                                         monkeypatch):
    monkeypatch.setattr(QMessageBox, "critical",
                        staticmethod(lambda *a, **k: None))
    win = _window()
    try:
        bar = win.statusBar()
        bar.showMessage("Select objects")
        win._do_save(tmp_path / "no-such-folder" / "casa.igz")
        assert "Saving" not in bar.currentMessage()
    finally:
        _close(win)
