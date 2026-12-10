# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The documents opened last, newest first: File ▸ Open Recent and the row
of recent files in the window shown when IngeTrazo starts (#221).

Kept in QSettings as a list of absolute paths; MainWindow puts a document
at the top each time it opens or saves one."""
from __future__ import annotations

from pathlib import Path

#: QSettings key: the list of paths, newest first.
KEY = "recent_files"


def _settings(settings=None):
    if settings is not None:
        return settings
    from PySide6.QtCore import QSettings
    return QSettings()


def paths(settings=None) -> list[str]:
    """Every path on the list, newest first, gone or not."""
    raw = _settings(settings).value(KEY, []) or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(x) for x in raw if str(x).strip()]


def existing(settings=None) -> list[Path]:
    """The documents on the list that are still there."""
    return [Path(p) for p in paths(settings) if Path(p).is_file()]


def _same(a: str, b: str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return a == b


def forget(path, settings=None) -> None:
    """Take ``path`` off the list. The document itself is not touched."""
    st = _settings(settings)
    st.setValue(KEY, [p for p in paths(st) if not _same(p, str(path))])
    st.sync()


def clear(settings=None) -> None:
    """Empty the list. No document is touched."""
    st = _settings(settings)
    st.setValue(KEY, [])
    st.sync()
