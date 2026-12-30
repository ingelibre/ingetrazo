# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""No third-party vendor files (copyright notice, 2026-09-28): a .skp the
built-in reader cannot open is reported -- no converter runs, nothing is
downloaded -- and no bundle carries the blank template older openskp
writers built their files on. The .skp export is back since openskp 1.8,
whose writer builds the whole document in code."""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def test_an_unreadable_skp_is_reported_and_nothing_else_runs(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox

    from views.main_window import MainWindow

    for name in ("_find_skp_converter", "_install_skp_converter",
                 "_extract_skp_dlls"):
        assert not hasattr(MainWindow, name), name
    said = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: said.append(a[2]) or QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: pytest.fail("asked to install something")))
    # The Render tab looks for Blender when the window opens (one
    # `flatpak info` where Flatpak exists): that is not the .skp import.
    import core.render_blender as rb
    monkeypatch.setattr(rb, "find_blender", lambda *a, **k: None)
    import subprocess
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: pytest.fail("ran an external program"))
    win = MainWindow()
    try:
        bad = tmp_path / "roto.skp"
        bad.write_bytes(b"not a .skp file at all")
        assert win.import_skp_path(bad) is False
        assert said and "COLLADA" in said[-1]
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_the_skp_export_is_the_2017_format_one():
    """Export > SKP 2017 is back: openskp 1.8 builds the classic (v17)
    document in code, so no template file is read or shipped."""
    from views.main_window import MainWindow

    win = MainWindow()
    try:
        exports = []
        for action in win.menuBar().actions():
            menu = action.menu()
            if menu is None:
                continue
            for sub in menu.actions():
                inner = sub.menu()
                if inner is not None and sub.text().replace("&", "") in ("Export", "Exportar"):
                    exports += [a.text() for a in inner.actions()]
        assert exports, "no Export menu found"
        assert [t for t in exports if ".skp" in t] == ["SKP 2017 (.skp)…"], exports
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_the_installed_openskp_carries_no_template_file():
    import openskp
    from pathlib import Path as _P
    root = _P(openskp.__file__).parent
    assert not list(root.rglob("*.skp")), "openskp ships a .skp file"
    assert not (root / "_scaffold").exists()


def test_the_bundle_spec_leaves_the_sdk_template_out():
    text = (ROOT / "ingetrazo.spec").read_text(encoding="utf-8")
    assert "'_scaffold' not in src" in text
    flatpak = (ROOT / "packaging/flatpak/com.ingetrazo.IngeTrazo.yml").read_text(encoding="utf-8")
    assert "openskp/_scaffold" in flatpak and "rm -rf" in flatpak
    snap = (ROOT / "packaging/snap/snapcraft.yaml.in").read_text(encoding="utf-8")
    assert "_scaffold" in snap
