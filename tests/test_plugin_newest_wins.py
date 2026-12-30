# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An extension that ships inside IngeTrazo and that the user also has in
their own folder loads ONCE, and the newer copy is the one: before, the
included copy always won (first folder), so a user who updated it from the
catalog kept running the old one without knowing. The extension manager
shows the included one as included."""
from __future__ import annotations

import hashlib
import json

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from core import extensions
from core.extensions import discover_plugins, is_newer_version


def _package(folder, name, version=None, managed_version=None,
             disabled=False):
    pkg = folder / name
    pkg.mkdir(parents=True)
    head = f"__version__ = {version!r}\n" if version is not None else ""
    (pkg / "__init__.py").write_text(
        head + f"WHERE = {str(folder)!r}\n"
        "def setup(app):\n    pass\n", encoding="utf-8")
    if managed_version is not None:
        (pkg / "extension.json").write_text(json.dumps(
            {"id": name, "version": managed_version, "sha256": "0" * 64}))
    if disabled:
        (pkg / ".disabled").write_text("")
    return pkg


def _loaded(dirs):
    plugins, errors = discover_plugins(dirs)
    assert errors == []
    return [(p.stem, str(p.path.parent.parent)) for p in plugins]


def test_versions_compare_as_numbers():
    assert is_newer_version("0.31.0", "0.30.1")
    assert is_newer_version("0.30.10", "0.30.9")
    assert is_newer_version("1.0.1", "1.0")
    assert not is_newer_version("0.30.1", "0.30.1")
    assert not is_newer_version("1.0", "1.0.0")
    assert not is_newer_version("0.29", "0.30.1")
    assert not is_newer_version(None, "0.1")
    assert not is_newer_version("beta", "0.1")


def test_a_newer_user_copy_wins_and_only_one_loads(tmp_path):
    ship, user = tmp_path / "ship", tmp_path / "user"
    _package(ship, "studio", "0.30.1")
    _package(user, "studio", "0.31.0")
    assert _loaded([ship, user]) == [("studio", str(user))]


def test_the_manager_s_version_counts_for_the_user_copy(tmp_path):
    ship, user = tmp_path / "ship", tmp_path / "user"
    _package(ship, "studio", "0.30.1")
    _package(user, "studio", "0.30.0", managed_version="0.32.0")
    assert _loaded([ship, user]) == [("studio", str(user))]


def test_an_older_or_equal_user_copy_leaves_the_included_one(tmp_path):
    ship, user = tmp_path / "ship", tmp_path / "user"
    _package(ship, "studio", "0.30.1")
    _package(user, "studio", "0.29.0")
    _package(ship, "same", "1.0")
    _package(user, "same", "1.0")
    _package(ship, "nover")
    _package(user, "nover")
    assert sorted(_loaded([ship, user])) == [
        ("nover", str(ship)), ("same", str(ship)), ("studio", str(ship))]


def test_a_user_copy_switched_off_switches_the_name_off(tmp_path):
    """Switched off in the manager: the user said no to that extension,
    and the included copy does not come back in its place."""
    ship, user = tmp_path / "ship", tmp_path / "user"
    _package(ship, "studio", "0.30.1")
    _package(user, "studio", "0.31.0", disabled=True)
    assert _loaded([ship, user]) == []


def test_builtin_version_reads_the_shipped_package(tmp_path, monkeypatch):
    monkeypatch.setattr(extensions, "app_root", lambda: tmp_path)
    _package(tmp_path / "plugins", "studio", "0.30.1")
    _package(tmp_path / "plugins", "plain")
    (tmp_path / "plugins" / "loose.py").write_text("def setup(app): pass\n")
    assert extensions.builtin_plugin_version("studio") == "0.30.1"
    assert extensions.builtin_plugin_version("plain") == "0"
    assert extensions.builtin_plugin_version("loose") is None
    assert extensions.builtin_plugin_version("missing") is None
    assert [p.name for p in extensions.vendored_plugin_dirs()] == [
        "plain", "studio"]


def _manager_row(monkeypatch, tmp_path, version, user_version=None):
    from core import extension_manager as manager
    from views import extension_manager_dialog as dialog_module
    from tests.test_extension_manager import _stub_catalog, _wait_for_catalog
    ext = manager.Extension(
        id="studio", version=version, author="moominot",
        license="GPL-3.0-or-later",
        repository="https://github.com/example/studio",
        download="https://example.org/studio.zip",
        sha256=hashlib.sha256(b"x").hexdigest(), minimum_version="0.1.0",
        name={"en": "Studio"}, summary={"en": "Renders"}, tags=())
    _stub_catalog(monkeypatch, dialog_module, [ext])
    monkeypatch.setattr(manager, "user_plugins_dir", lambda: tmp_path)
    monkeypatch.setattr(dialog_module, "builtin_plugin_version",
                        lambda ident: "0.30.1" if ident == "studio" else None)
    if user_version is not None:
        _package(tmp_path, "studio", user_version,
                 managed_version=user_version)
    app = QApplication.instance()
    dialog = dialog_module.ExtensionManagerDialog()
    _wait_for_catalog(dialog, app)
    row = dialog._pages["browse"]["grid"].itemAt(0).widget()
    labels = [lb.text() for lb in row.findChildren(QLabel)]
    buttons = {b.text(): b.isEnabled() for b in row.findChildren(QPushButton)}
    installed = dialog._filtered_extensions("installed")
    dialog.close()
    dialog.deleteLater()
    app.processEvents()
    return labels, buttons, [e.id for e in installed]


def test_the_manager_shows_the_included_one_as_included(tmp_path,
                                                        monkeypatch):
    labels, buttons, installed = _manager_row(monkeypatch, tmp_path, "0.30.0")
    assert "INCLUDED" in labels
    assert "Included with IngeTrazo · v0.30.1" in labels
    assert buttons.get("Up to date") is False
    assert "Download" not in buttons
    assert installed == ["studio"]


def test_a_newer_catalog_version_can_still_be_downloaded(tmp_path,
                                                         monkeypatch):
    labels, buttons, _ = _manager_row(monkeypatch, tmp_path, "0.31.0")
    assert "Included with IngeTrazo · v0.30.1" in labels
    assert buttons.get("Download") is True


def test_an_older_user_copy_says_the_included_one_runs(tmp_path,
                                                       monkeypatch):
    labels, _buttons, _ = _manager_row(monkeypatch, tmp_path, "0.30.0",
                                       user_version="0.29.0")
    assert ("The copy included with IngeTrazo (v0.30.1) is the one that "
            "runs.") in labels
