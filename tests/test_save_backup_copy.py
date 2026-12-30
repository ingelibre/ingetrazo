# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The backup copy of File ▸ Save (``.igz.bak``, Preferences ▸ General) is
copied aside and then put in place (igz tests of the 0.6.5 round): a copy
cut short — a full disk — left a truncated ``.bak`` where the good one of
the previous save had been, and a read-only ``.bak`` was never renewed."""
from __future__ import annotations

import errno
import os
import shutil
import sys

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

from core.scene import Scene
from formats import igz

_app = QApplication.instance() or QApplication([])

posix_only = pytest.mark.skipif(sys.platform == "win32",
                                reason="POSIX permission bits")


def _faces(path) -> int:
    s = Scene()
    igz.load_into(s, path)
    return len(s.mesh.faces)


def _window():
    from views.main_window import MainWindow
    win = MainWindow()
    win.backup_override = True
    scene = win.viewport.scene
    scene.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0)])
    scene.version += 1
    return win


def _close(win):
    win._confirm_discard = lambda *a, **k: True
    win._saved_version = win.viewport.scene.version
    win.close()


def test_a_backup_cut_short_keeps_the_previous_backup(tmp_path, monkeypatch):
    path = tmp_path / "casa.igz"
    bak = tmp_path / "casa.igz.bak"
    win = _window()
    try:
        win.write_document(path)
        bak.write_bytes(b"the backup of the save before")

        def copy_then_disk_full(src, dst, *a, **k):
            with open(src, "rb") as f, open(dst, "wb") as out:
                out.write(f.read(100))
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(shutil, "copy2", copy_then_disk_full)
        win.viewport.scene.version += 1
        win.write_document(path)
        # The previous backup is still whole, and nothing half-written is
        # left beside the document.
        assert bak.read_bytes() == b"the backup of the save before"
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            "casa.igz", "casa.igz.bak"]
        assert _faces(path) == 1
    finally:
        _close(win)


@posix_only
def test_a_read_only_backup_is_still_renewed(tmp_path):
    path = tmp_path / "casa.igz"
    bak = tmp_path / "casa.igz.bak"
    win = _window()
    try:
        win.write_document(path)
        first = path.read_bytes()
        bak.write_bytes(b"old")
        bak.chmod(0o444)
        win.viewport.scene.version += 1
        win.write_document(path)
        assert bak.read_bytes() == first
    finally:
        if bak.exists():
            os.chmod(bak, 0o644)
        _close(win)
