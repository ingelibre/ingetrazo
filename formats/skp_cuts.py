# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Which components of a .skp cut the face they are placed on (#722).

The file does not store the hole a window makes in its wall: it stores the
whole wall and, on the window's definition, that it cuts an opening. Neither
port of OpenSKP hands that mark over, so it is read here, straight from the
file, for the definitions a parse already found (by their GUID, which both
formats store next to it):

* 2021 and later: record ``581B`` (the definition's behaviour), field
  ``5B1B``;
* classic files: a byte of the fixed block between the definition's strings
  and its thumbnail, whose length only depends on the version.

The same bytes read in 300 files of the versions 3 to 2020 mark the windows,
doors and goals of users' projects and nothing else. Any shape not known
answers «does not cut»: the model arrives as it did before."""
from __future__ import annotations

import logging
import re
import struct
import uuid
import zipfile

log = logging.getLogger(__name__)

_STR = b"\xff\xfe\xff"
#: Distance of the mark from the end of the classic fixed block.
_MARK = 14
#: A ``model.dat`` past this is not loaded twice just for the mark.
_MAX_MODEL = 1_500_000_000


def cutting_definitions(model, path) -> set:
    """The ids of the definitions of ``model`` (parsed from ``path``) that
    cut an opening. Empty when the file says none, or cannot be read."""
    guids = {}
    for d in (getattr(model, "definitions", None) or {}).values():
        try:
            guids[uuid.UUID(str(getattr(d, "guid", ""))).bytes_le] = d.id
        except (ValueError, AttributeError):
            continue
    if not guids or path is None:
        return set()
    try:
        data = _model_2021(path)
        if data is not None:
            first = _first_after(data, _HEAD_2021, guids)

            def cuts(data, guid):
                at = first.get(guid)
                return at is not None and _cuts_2021(data, guid, at)
        else:
            with open(path, "rb") as fh:
                data = fh.read()
            block = _block_length(data)
            if block is None:
                return set()
            first = _first_before(data, _STR, guids)

            def cuts(data, guid):
                at = first.get(guid)
                return at is not None and _cuts_classic(data, guid, block, at)
        return {did for guid, did in guids.items() if cuts(data, guid)}
    except Exception:  # noqa: BLE001 — the import goes on without the marks
        log.warning("could not read which components of %s cut an opening",
                    path, exc_info=True)
        return set()


def _model_2021(path):
    """The ``model.dat`` of a 2021+ file (empty when too big to read again),
    or ``None`` for a classic one — which may hold a zip of its own, a
    picture's or a nested file's."""
    try:
        with zipfile.ZipFile(str(path)) as zf:
            if zf.getinfo("model.dat").file_size > _MAX_MODEL:
                return b""
            return zf.read("model.dat")
    except (zipfile.BadZipFile, KeyError):
        return None


_HEAD_2021 = b"\x7d\x15\x10\x00\x00\x00"


def _first_after(data: bytes, head: bytes, wanted) -> dict:
    """``{guid: position of its first «head + guid»}`` for the GUIDs in
    ``wanted``, in one pass over ``data``: one search per definition
    scanned the whole file each time, seconds on a big model (18-12)."""
    out, n, at = {}, len(head), data.find(head)
    while at >= 0:
        guid = data[at + n:at + n + 16]
        if guid in wanted and guid not in out:
            out[guid] = at
        at = data.find(head, at + 1)
    return out


def _first_before(data: bytes, tail: bytes, wanted) -> dict:
    """``{guid: position of its first «guid + tail»}``, in one pass (see
    :func:`_first_after`)."""
    out, at = {}, data.find(tail, 16)
    while at >= 0:
        guid = data[at - 16:at]
        if guid in wanted and guid not in out:
            out[guid] = at - 16
        at = data.find(tail, at + 1)
    return out


def _cuts_2021(data: bytes, guid: bytes, at: int | None = None) -> bool:
    """The definition's records follow one another: its GUID, its name …
    and its behaviour."""
    if at is None:
        at = data.find(_HEAD_2021 + guid)
    if at < 0:
        return False
    for _ in range(32):
        if at + 6 > len(data):
            return False
        tag, size = data[at:at + 2], struct.unpack_from("<I", data, at + 2)[0]
        at += 6
        if tag == b"\x58\x1b":
            end = min(at + size, len(data))
            while at + 6 <= end:
                tag = data[at:at + 2]
                size = struct.unpack_from("<I", data, at + 2)[0]
                if tag == b"\x5b\x1b":
                    return any(data[at + 6:min(at + 6 + size, end)])
                at += 6 + size
            return False
        at += size
    return False


def _block_length(data: bytes):
    """Length of the block between a definition's strings and its thumbnail
    in a classic file, or ``None`` for a version never seen."""
    text = data[:400].decode("utf-16-le", "ignore") \
        + data[1:401].decode("utf-16-le", "ignore")
    found = re.search(r"\{(\d{1,2})\.\d", text)
    if found is None:
        return None
    version = int(found.group(1))
    if 17 <= version <= 20:
        return 43
    if 7 <= version <= 16:
        return 42
    if 4 <= version <= 6:
        return 38
    return 35 if version == 3 else None


def _cuts_classic(data: bytes, guid: bytes, block: int,
                  at: int | None = None) -> bool:
    if at is None:
        at = data.find(guid + _STR)
    if at < 0:
        return False
    at += 16
    for _ in range(3):                  # name, description, source file
        if data[at:at + 3] != _STR:
            return False
        n = data[at + 3]
        at += 4
        if n == 0xFF:
            n = struct.unpack_from("<H", data, at)[0]
            at += 2
            if n == 0xFFFF:
                n = struct.unpack_from("<I", data, at)[0]
                at += 4
        at += 2 * n
    end = at + 4 + block                # a date, then the block
    # The thumbnail must start right there: a new class, or a reference to
    # it. Anything else is a block of another length, not to be guessed at.
    new = data[end:end + 2] == b"\xff\xff" \
        and data[end + 6:end + 16] == b"CThumbnail"
    if not new and (end + 2 > len(data) or not data[end + 1] & 0x80
                    and data[end:end + 2] != b"\xff\x7f"):
        return False
    return data[end - _MARK] == 1
