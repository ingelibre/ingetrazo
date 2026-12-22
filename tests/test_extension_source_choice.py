# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An extension listed by the IngeTrazo catalog and by a user-added source:
the catalog's entry is the default, the user can pick the other one on the
card, and the installed copy keeps following the source it came from."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from core import extension_manager as manager
from tests.test_extension_manager import _extension, _wait_for_catalog

OFFICIAL = b"def setup(app):\n    pass\n"
AHEAD = b"def setup(app):\n    return 2\n"
URL = "https://extensions.example/catalog.json"


def _entry(payload: bytes, version: str) -> dict:
    return {
        "id": "sample", "version": version, "author": "Author",
        "license": "MIT", "repository": "https://example.org/sample",
        "download": f"https://example.org/{version}/sample.py",
        "sha256": hashlib.sha256(payload).hexdigest(), "ingetrazo": "0.1.0",
        "name": {"en": "Sample"}, "summary": {"en": "Example"}, "tags": [],
    }


def _refresh(monkeypatch, tmp_path, custom) -> manager.CatalogSnapshot:
    official = _entry(OFFICIAL, "1.0")
    answers = {
        manager.CATALOG_URL: json.dumps(
            {"format": 1, "extensions": [official]}).encode(),
        manager.REVIEWED_URL:
            f'[sample]\nsha256 = "{official["sha256"]}"\n'.encode(),
        URL: json.dumps({"format": 1, "extensions": [custom]}).encode(),
    }
    monkeypatch.setattr(manager, "catalog_cache_path",
                        lambda: tmp_path / "catalog-cache.json")
    monkeypatch.setattr(manager, "_get", lambda url, _limit: answers[url])
    return manager.refresh_catalog(
        [manager.normalize_extension_source("catalog", URL)])


@pytest.fixture
def plugins(tmp_path, monkeypatch):
    folder = tmp_path / "plugins"
    folder.mkdir()
    monkeypatch.setattr(manager, "user_plugins_dir", lambda: folder)
    return folder


def _shown(snapshot, chosen=None) -> manager.Extension:
    (entry,) = manager.choose_entries(snapshot, chosen)
    return entry


def test_newer_version_elsewhere_does_not_replace_the_catalog_entry(
        tmp_path, monkeypatch, plugins):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(AHEAD, "999.0"))
    assert [(e.version, e.source) for e in snapshot.alternatives] == [
        ("999.0", URL)]
    assert _shown(snapshot).version == "1.0"
    assert _shown(snapshot, {"sample": URL}).version == "999.0"
    assert not manager.is_reviewed(
        _shown(snapshot, {"sample": URL}), snapshot.reviewed)


def test_the_same_package_in_two_sources_is_one_entry(tmp_path, monkeypatch):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(OFFICIAL, "1.0"))
    assert len(snapshot.extensions) == 1
    assert snapshot.alternatives == ()


def test_installed_copy_follows_the_source_it_came_from(
        tmp_path, monkeypatch, plugins):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(AHEAD, "2.0"))
    ahead = snapshot.alternatives[0]
    manager.install_extension(ahead, downloaded_data=AHEAD)
    assert manager.installed_info("sample")["source"] == URL
    assert _shown(snapshot) == ahead

    # Its next version is an update from the same source.
    later = _refresh(monkeypatch, tmp_path, _entry(AHEAD + b"#", "2.1"))
    assert _shown(later).version == "2.1"
    assert not manager.is_current(_shown(later))

    # The user goes back to the catalog: nothing keeps the other source.
    manager.install_extension(_shown(later, {"sample": None}),
                              downloaded_data=OFFICIAL)
    assert "source" not in manager.installed_info("sample")
    assert _shown(later).version == "1.0"


def test_copy_installed_before_sources_were_kept_is_told_by_its_hash(
        tmp_path, monkeypatch, plugins):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(AHEAD, "2.0"))
    ahead = snapshot.alternatives[0]
    manager.install_extension(replace(ahead, source=None),
                              downloaded_data=AHEAD)
    assert "source" not in manager.installed_info("sample")
    assert _shown(snapshot) == ahead


def test_an_older_entry_is_a_downgrade():
    entry = _extension(OFFICIAL)
    assert manager.is_downgrade(entry, {"version": "1.1"})
    assert not manager.is_downgrade(entry, {"version": "1.0"})
    assert not manager.is_downgrade(entry, {"version": "0.9"})
    assert not manager.is_downgrade(entry, {"version": "Local"})
    assert not manager.is_downgrade(entry, None)


def _open(monkeypatch, snapshot):
    app = QApplication.instance() or QApplication([])
    from views import extension_manager_dialog as module
    monkeypatch.setattr(module, "load_cached_catalog", lambda: snapshot)
    monkeypatch.setattr(module, "refresh_catalog", lambda *_a: snapshot)
    monkeypatch.setattr(module, "load_extension_sources", lambda: [])
    monkeypatch.setattr(module, "bundled_extensions", lambda: [])
    dialog = module.ExtensionManagerDialog()
    _wait_for_catalog(dialog, app)
    return app, dialog


def _card(app, dialog):
    _wait_for_catalog(dialog, app)
    return dialog._pages["browse"]["rows"]["sample"]


def _texts(card, kind) -> list[str]:
    return [w.text() for w in card.findChildren(kind)]


def _pick(app, dialog, index):
    button = _card(app, dialog).findChild(QPushButton, "extSourceButton")
    button.menu().actions()[index].trigger()
    app.processEvents()
    app.processEvents()
    return _card(app, dialog)


def test_card_lets_the_user_pick_the_source(tmp_path, monkeypatch, plugins):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(AHEAD, "2.0"))
    app, dialog = _open(monkeypatch, snapshot)
    asked = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        staticmethod(lambda *a, **k: asked.append(a[2]) or QMessageBox.No))
    try:
        card = _card(app, dialog)
        assert "Source: IngeTrazo catalog" in _texts(card, QPushButton)
        assert "REVIEWED" in _texts(card, QLabel)
        assert ("v2.0 is available from extensions.example."
                in _texts(card, QLabel))

        card = _pick(app, dialog, 1)
        assert "Source: extensions.example" in _texts(card, QPushButton)
        assert "REVIEWED" not in _texts(card, QLabel)
        assert manager.installed_info("sample") is None

        # The trust warning says where this copy comes from; No keeps out.
        dialog._install(dialog._extensions[0])
        assert URL in asked[0]
        assert dialog._pending_install is None

        assert "REVIEWED" in _texts(_pick(app, dialog, 0), QLabel)
    finally:
        dialog.close()
        dialog.deleteLater()


def test_going_back_a_version_is_not_offered_as_an_update(
        tmp_path, monkeypatch, plugins):
    snapshot = _refresh(monkeypatch, tmp_path, _entry(AHEAD, "2.0"))
    manager.install_extension(snapshot.alternatives[0], downloaded_data=AHEAD)
    # The source was removed since: only the catalog's older entry is left.
    app, dialog = _open(monkeypatch, replace(snapshot, alternatives=()))
    try:
        card = _card(app, dialog)
        assert "Update" not in _texts(card, QPushButton)
        assert "Install v1.0" in _texts(card, QPushButton)
        assert not dialog._update_available(dialog._extensions[0])
    finally:
        dialog.close()
        dialog.deleteLater()
