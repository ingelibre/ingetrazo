# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Windows installer speaks Korean, and every language it offers has
all of its own texts. Inno Setup does not run on every machine, so this
reads the script as text."""
from __future__ import annotations

import re
from pathlib import Path

ISS = Path(__file__).resolve().parent.parent / "installer" / "ingetrazo.iss"


def _section(name: str) -> str:
    text = ISS.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    match = re.search(rf"^\[{name}\]\n(.*?)(?=^\[\w+\]|\Z)", text,
                      re.MULTILINE | re.DOTALL)
    assert match, f"no [{name}] section"
    return match.group(1)


def _languages() -> list[str]:
    return re.findall(r'^Name: "(\w+)"', _section("Languages"), re.MULTILINE)


def _messages() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for lang, key in re.findall(r"^(\w+)\.(\w+)=", _section("CustomMessages"),
                                re.MULTILINE):
        found.setdefault(lang, set()).add(key)
    return found


def test_script_keeps_its_bom():
    # Without the BOM Inno Setup reads the Korean texts as ANSI.
    assert ISS.read_bytes().startswith(b"\xef\xbb\xbf")


def test_korean_is_offered():
    assert "korean" in _languages()
    assert r'"compiler:Languages\Korean.isl"' in _section("Languages")


def test_every_language_has_every_custom_message():
    messages = _messages()
    expected = messages["english"]
    for lang in _languages():
        assert messages.get(lang) == expected, lang
