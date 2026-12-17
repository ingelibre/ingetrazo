# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Four files of users came back empty with openskp 1.9: a 2020 file may
carry four bytes between two definitions that are no record, and the reader
took them for the end of the list."""
from types import SimpleNamespace

from formats import openskp_compat, skp_rust


def _lib():
    """A reader whose definitions start at the «D» of the data."""
    return SimpleNamespace(
        _definition_starts_at=lambda ar, at: ar.data[at:at + 1] == b"D")


def _ar(data, at=0):
    return SimpleNamespace(data=data, r=SimpleNamespace(pos=at))


def test_the_bytes_between_two_definitions_are_stepped_over():
    lib = _lib()
    assert openskp_compat._fix_definition_filler(lib)
    ar = _ar(b"\x46\x00\x00\x00D")
    assert lib._definition_starts_at(ar, 0) and ar.r.pos == 4
    ar = _ar(b"D\x00")
    assert lib._definition_starts_at(ar, 0) and ar.r.pos == 0


def test_the_end_of_the_list_stays_the_end():
    lib = _lib()
    openskp_compat._fix_definition_filler(lib)
    ar = _ar(b"\x46\x00\x00\x00\x01\x80\x00\x00D")     # the root's count
    assert not lib._definition_starts_at(ar, 0) and ar.r.pos == 0
    ar = _ar(b"....\x46\x00\x00\x00D", at=0)           # asked from elsewhere
    assert not lib._definition_starts_at(ar, 4) and ar.r.pos == 0


def test_it_is_put_on_once():
    lib = _lib()
    assert openskp_compat._fix_definition_filler(lib)
    assert not openskp_compat._fix_definition_filler(lib)


def test_a_file_with_the_filler_goes_to_the_python_reader(tmp_path):
    """Not by what came out: a file with one loose face in its root came
    back as that face alone, 87 101 of them gone."""
    path = tmp_path / "a.skp"
    path.write_bytes(b"x" * 50 + bytes.fromhex("46000000d7810580000000078000"))
    assert skp_rust._has_definition_filler(path)
    path.write_bytes(b"x" * 50 + bytes.fromhex("46000000010205800000"))
    assert not skp_rust._has_definition_filler(path)
    path.write_bytes(b"")
    assert not skp_rust._has_definition_filler(path)
