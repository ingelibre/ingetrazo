# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Export ▸ SKP that fails half-way (the disk fills up) leaves no truncated
.skp under the chosen name, and the .skp that was there stays whole — the
same rule as saving an .igz. Found with a file-size cap on the process: the
export failed with «File too large» and left a 500 kB .skp that no reader
opens, written over the good one."""
from __future__ import annotations

import errno

import pytest

from core.history import History
from core.scene import Scene
from formats import skp_out
from tests.test_skp_export import _cube, _parse_skp


def _scene():
    scene = Scene()
    _cube(scene, History(scene))
    return scene


def _fill_up(monkeypatch):
    """The real writer runs, then the disk is full: the file it wrote is
    cut short and the write fails, as ``write()`` does with ENOSPC."""
    real = skp_out._write_skp

    def writer(scene, path, *a, **k):
        real(scene, path, *a, **k)
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 3])
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(skp_out, "_write_skp", writer)


def test_a_full_disk_leaves_no_half_skp(tmp_path, monkeypatch):
    out = tmp_path / "casa.skp"
    _fill_up(monkeypatch)
    with pytest.raises(OSError):
        skp_out.save_skp(_scene(), out)
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_a_full_disk_keeps_the_skp_that_was_there(tmp_path, monkeypatch):
    out = tmp_path / "casa.skp"
    skp_out.save_skp(_scene(), out)
    good = out.read_bytes()
    assert len(_parse_skp(out).root.faces) == 6
    _fill_up(monkeypatch)
    with pytest.raises(OSError):
        skp_out.save_skp(_scene(), out)
    assert out.read_bytes() == good
    assert sorted(p.name for p in tmp_path.iterdir()) == ["casa.skp"]


def test_a_good_export_leaves_only_the_skp(tmp_path):
    out = tmp_path / "casa.skp"
    skp_out.save_skp(_scene(), out)
    skp_out.save_skp(_scene(), out)          # over the previous one
    assert sorted(p.name for p in tmp_path.iterdir()) == ["casa.skp"]
    assert len(_parse_skp(out).root.faces) == 6


def test_a_folder_without_write_permission_names_the_chosen_file(tmp_path):
    import os
    import sys
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("POSIX permissions, not as root")
    folder = tmp_path / "solo-lectura"
    folder.mkdir()
    folder.chmod(0o555)
    try:
        with pytest.raises(PermissionError) as err:
            skp_out.save_skp(_scene(), folder / "casa.skp")
        assert err.value.filename == str(folder / "casa.skp")
        assert list(folder.iterdir()) == []
    finally:
        folder.chmod(0o755)


def test_an_export_through_a_link_writes_the_linked_file_and_keeps_its_mode(
        tmp_path):
    import os
    import stat
    import sys
    if sys.platform == "win32":
        pytest.skip("POSIX links and permissions")
    real = tmp_path / "proyectos" / "casa.skp"
    real.parent.mkdir()
    skp_out.save_skp(_scene(), real)
    os.chmod(real, 0o600)
    link = tmp_path / "casa-enlace.skp"
    link.symlink_to(real)
    skp_out.save_skp(_scene(), link)
    assert link.is_symlink()
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    assert len(_parse_skp(real).root.faces) == 6
    assert sorted(p.name for p in real.parent.iterdir()) == ["casa.skp"]
