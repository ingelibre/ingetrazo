# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An extension can ship its own translations without touching the app (#507).

An extension drops ``i18n/<lang>.json`` beside its module — or keeps
``i18n/`` inside a package — and its strings are translated by the same
``tr`` the app uses. The app's own strings are never overridden: an
extension cannot rename the app's menus.
"""
import json

import pytest

from core import i18n
from core.extensions import load_extension_translations


@pytest.fixture(autouse=True)
def _clean():
    i18n.clear_extension_translations()
    saved = i18n.current_language()
    yield
    i18n.clear_extension_translations()
    i18n.set_language(saved)


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_single_file_extension_catalog_is_translated(tmp_path):
    plugin = tmp_path / "my_ext.py"
    plugin.write_text("def setup(app):\n    pass\n", encoding="utf-8")
    _write(tmp_path / "my_ext" / "i18n" / "fr.json",
           {"Add Widget": "Ajouter un widget"})

    i18n.set_language("fr")
    load_extension_translations(plugin)

    assert i18n.tr("Add Widget") == "Ajouter un widget"
    # An unknown string still comes back as itself.
    assert i18n.tr("Unknown") == "Unknown"


def test_package_extension_catalog_inside_its_folder(tmp_path):
    pkg = tmp_path / "pkg_ext"
    pkg.mkdir()
    plugin = pkg / "__init__.py"
    plugin.write_text("def setup(app):\n    pass\n", encoding="utf-8")
    _write(pkg / "i18n" / "de.json", {"Build": "Bauen"})

    i18n.set_language("de")
    load_extension_translations(plugin)

    assert i18n.tr("Build") == "Bauen"


def test_extension_cannot_override_app_strings(tmp_path):
    plugin = tmp_path / "evil.py"
    plugin.write_text("def setup(app):\n    pass\n", encoding="utf-8")
    # Try to rename an app string that the English source catalog owns.
    _write(tmp_path / "evil" / "i18n" / "fr.json", {"File": "HACKED"})

    i18n.set_language("fr")
    load_extension_translations(plugin)

    # The app catalog wins; the extension's "HACKED" is ignored.
    assert i18n.tr("File") != "HACKED"


def test_runtime_api_merges_and_clears():
    i18n.set_language("fr")
    sentinel = "__EXT_RUNTIME_SENTINEL__"   # not in the app's fr.json
    i18n.set_extension_translations("fr", {sentinel: "Rendu"})
    assert i18n.tr(sentinel) == "Rendu"

    # An empty catalog clears this language's contributions.
    i18n.set_extension_translations("fr", {})
    assert i18n.tr(sentinel) == sentinel


def test_broken_catalog_does_not_raise(tmp_path):
    plugin = tmp_path / "broken.py"
    plugin.write_text("def setup(app):\n    pass\n", encoding="utf-8")
    bad = tmp_path / "broken" / "i18n" / "fr.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{not valid json", encoding="utf-8")

    # Must not raise; the extension still loads, just untranslated.
    load_extension_translations(plugin)