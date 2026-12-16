# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Auto-save recovery slots — the usual General ▸ Auto-save, our way.

One ``.igz`` slot per document in the user data dir (NOT beside the
document: the project folder may live in a syncing drive — pCloud has
truncated mid-write files there before — and recovery files are session
state, not project files). The slot's name is the document's stem plus a
hash of its absolute path, so two ``casa.igz`` in different folders never
share a slot; a document with no path yet uses the ``untitled`` slot.

The invariant that makes recovery detection trivial: **a slot exists only
between a change and the next clean save/close.** The main window clears it
on save, on close, and when a document is discarded — so a slot found on
disk means a session that never got to say goodbye (crash, power cut), and
its mere existence is the "offer to recover" signal.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def _app_data_base() -> Path:
    """The per-user data folder the slots live under.

    On Windows the base is built from the process's ``APPDATA`` variable
    whenever one is set (#1180): ``QStandardPaths`` resolves the roaming
    folder through the OS and never looks at the variable, so a caller
    that points ``APPDATA`` somewhere else — the test suite points it at
    a sandbox — still wrote its slots into the real profile. The
    ``org/app`` suffix Qt appends is kept, so a normal run (whose
    ``APPDATA`` IS the roaming folder) lands exactly where it always has.
    The suffix is the organization and application name ``main.py``
    registers — asked of ``QCoreApplication`` instead, a caller that
    never set them (a test runner) would get a name derived from
    ``argv[0]`` and a different folder again.
    """
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "IngeTrazo" / "IngeTrazo"
    from PySide6.QtCore import QStandardPaths
    return Path(QStandardPaths.writableLocation(
        QStandardPaths.AppDataLocation) or str(Path.home() / ".ingetrazo"))


def autosave_dir() -> Path:
    d = _app_data_base() / "autosave"
    d.mkdir(parents=True, exist_ok=True)
    return d


def slot_for(path: Path | None, untitled: int = 1) -> Path:
    """The recovery slot for a document (``None`` = an unsaved document).

    With several projects open in tabs (#1066) each untitled one has its
    own slot: ``untitled`` 1 is the classic ``untitled.igz``, the others
    ``untitled-<n>.igz``."""
    if path is None:
        n = max(1, int(untitled or 1))
        return autosave_dir() / ("untitled.igz" if n == 1
                                 else f"untitled-{n}.igz")
    p = Path(path).absolute()
    digest = hashlib.sha1(str(p).encode("utf-8")).hexdigest()[:8]
    return autosave_dir() / f"{p.stem}-{digest}.igz"


def write(scene, path: Path | None, untitled: int = 1) -> Path:
    """Save ``scene`` into the document's slot; returns the slot path.

    A linked point cloud's relative path is written against the folder of
    the DOCUMENT (``path``), not the slot's: the copy is recovered in its
    place, and the scans beside it must still be found from there. A
    document never saved has no folder: its links keep their absolute
    path alone."""
    from formats import igz
    slot = slot_for(path, untitled)
    folder = None if path is None else Path(path).absolute().parent
    igz.save_scene(scene, slot, link_dir=folder)
    return slot


def pending(path: Path | None, untitled: int = 1) -> Path | None:
    """The slot file, if an interrupted session left one."""
    slot = slot_for(path, untitled)
    return slot if slot.is_file() else None


def pending_untitled() -> list:
    """Every untitled slot an interrupted session left, as ``(n, slot)``
    pairs in slot order."""
    import re
    found = []
    for slot in autosave_dir().glob("untitled*.igz"):
        m = re.fullmatch(r"untitled(?:-(\d+))?\.igz", slot.name)
        if m:
            found.append((int(m.group(1) or 1), slot))
    return sorted(found)


#: How many retired slots to keep in ``autosave_dir()/descartados``.
KEEP_DISCARDED = 20


def discarded_dir() -> Path:
    d = autosave_dir() / "descartados"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clear(path: Path | None, untitled: int = 1) -> None:
    """Retire the document's slot (clean save / clean close / discarded).

    The slot is MOVED into ``descartados/`` with a timestamp, never deleted:
    "Quit without saving" answered by mistake used to erase the only copy
    of a whole afternoon (Marco, 2026-09-03 — five hours of a bench model
    gone at the close dialog). The invariant that drives recovery stays —
    no slot in the live folder means a clean goodbye — while the retired
    copy waits in the folder Archivo ▸ Recover a discarded auto-save… opens.
    Only the newest :data:`KEEP_DISCARDED` are kept."""
    import datetime
    slot = slot_for(path, untitled)
    if not slot.is_file():
        return
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = discarded_dir() / f"{slot.stem}-{stamp}.igz"
    try:
        slot.replace(target)
    except OSError:
        slot.unlink(missing_ok=True)
        return
    kept = sorted(discarded_dir().glob("*.igz"),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[KEEP_DISCARDED:]:
        try:
            old.unlink()
        except OSError:
            pass
