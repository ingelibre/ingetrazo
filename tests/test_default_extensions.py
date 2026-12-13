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
