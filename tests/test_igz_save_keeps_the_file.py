# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A save replaces the document, never the things around it (igz tests of
the 0.6.5 round).

* A document reached through a symbolic link is written into the file the
  link points at: the save put a plain file in place of the link, and the
  linked file stayed as it was.
* The document keeps its permissions: a private file (0600) came back
  readable by the group, and a read-only one came back writable.
"""
from __future__ import annotations

import stat
import sys

import pytest
from PySide6.QtGui import QVector3D as V

from core.scene import Scene
from formats import igz

posix_only = pytest.mark.skipif(sys.platform == "win32",
                                reason="POSIX links and permission bits")


def _scene(n: int = 1) -> Scene:
    s = Scene()
    for k in range(n):
        s.mesh.add_face([V(k, 0, 0), V(k + 1, 0, 0), V(k + 1, 1, 0),
                         V(k, 1, 0)])
    return s


def _faces(path) -> int:
    s = Scene()
    igz.load_into(s, path)
    return len(s.mesh.faces)


@posix_only
def test_a_save_through_a_link_writes_the_linked_file(tmp_path):
    real = tmp_path / "proyectos" / "casa.igz"
    real.parent.mkdir()
    igz.save_scene(_scene(1), real)
    link = tmp_path / "casa.igz"
    link.symlink_to(real)
    igz.save_scene(_scene(3), link)
    assert link.is_symlink()
    assert _faces(real) == 3
    assert not real.with_name(real.name + ".part").exists()


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o444])
def test_a_save_keeps_the_documents_permissions(tmp_path, mode):
    path = tmp_path / "casa.igz"
    igz.save_scene(_scene(1), path)
    path.chmod(mode)
    try:
        igz.save_scene(_scene(2), path)
        assert stat.S_IMODE(path.stat().st_mode) == mode
        assert _faces(path) == 2
    finally:
        path.chmod(0o644)


def test_a_new_document_still_gets_the_usual_permissions(tmp_path):
    path = tmp_path / "nuevo.igz"
    igz.save_scene(_scene(1), path)
    assert _faces(path) == 1
