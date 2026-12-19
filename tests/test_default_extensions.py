# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""En vivo comes installed from the start, once: an uninstall stays
(Marco, 13-12)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402

import core.extension_manager as em  # noqa: E402
import core.extensions as extensions  # noqa: E402


def test_installed_once_and_an_uninstall_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    monkeypatch.setattr(em, "user_plugins_dir", lambda: tmp_path / "plugins")
    st = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    assert em.install_default_extensions(st) == ["en_vivo"]
    assert em.installed_info("en_vivo") is not None
    assert (tmp_path / "plugins" / "en_vivo" / "visor.html").is_file()
    assert em.install_default_extensions(st) == []
    em.uninstall_extension("en_vivo")
    assert em.install_default_extensions(st) == []        # not back
    assert em.installed_info("en_vivo") is None


def test_the_catalog_entry_of_the_shipped_copy_offers_no_update(
        tmp_path, monkeypatch):
    """En vivo is in the catalog too, as a zip: right after it comes
    installed from the copy inside IngeTrazo, the catalog entry of the same
    version is not an update — a newer one is (18-12)."""
    from dataclasses import replace
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    monkeypatch.setattr(em, "user_plugins_dir", lambda: tmp_path / "plugins")
    st = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    assert em.install_default_extensions(st) == ["en_vivo"]
    shipped = next(e for e in em.bundled_extensions() if e.id == "en_vivo")
    zipped = replace(shipped, bundled=None, sha256="ab" * 32,
                     download="https://example.invalid/en_vivo.zip")
    assert em.is_current(zipped)
    assert not em.is_current(replace(zipped, version="9.9.9"))


def test_the_catalog_zip_is_the_shipped_folder(tmp_path, monkeypatch):
    """examples/catalog/en_vivo.zip, what the catalog installs, holds the
    same files as the shipped folder: change one and rebuild the zip with
    examples/catalog/hacer_zips.py (and the catalog entry's sha256)."""
    import hashlib
    import zipfile
    from dataclasses import replace
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    folder = root / "examples" / "extensions" / "en_vivo"
    data = (root / "examples" / "catalog" / "en_vivo.zip").read_bytes()
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
        packed = {n: z.read(n) for n in z.namelist()}
    shipped = {f"en_vivo/{p.relative_to(folder).as_posix()}": p.read_bytes()
               for p in folder.rglob("*") if p.is_file()
               and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    assert packed == shipped
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    monkeypatch.setattr(em, "user_plugins_dir", lambda: tmp_path / "plugins")
    entry = next(e for e in em.bundled_extensions() if e.id == "en_vivo")
    entry = replace(entry, bundled=None, sha256=hashlib.sha256(data).hexdigest(),
                    download="https://example.invalid/en_vivo.zip")
    em.install_extension(entry, downloaded_data=data)
    assert (tmp_path / "plugins" / "en_vivo" / "visor.html").read_bytes() \
        == (folder / "visor.html").read_bytes()
