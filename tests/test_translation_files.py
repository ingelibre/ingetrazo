# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Every translation file loads and keeps the placeholders of its source.

Contributed catalogs arrive hand-edited: a missing comma makes the whole
file unreadable (the language silently falls back to English), and a
translated placeholder — ``{名称}`` for ``{name}`` — makes ``tr`` fall back
to English for that message. Both happened with the first Chinese file.
"""
import json
import string

import pytest

from core.i18n import _I18N_DIR, LANGUAGE_NAMES, available_languages

_FILES = sorted(_I18N_DIR.glob("*.json"))


def _fields(text):
    return sorted({f for _, f, _, _ in string.Formatter().parse(text) if f})


@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.stem)
def test_file_is_valid_json_map(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in data.items())


@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.stem)
def test_placeholders_survive_translation(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    bad = [k for k, v in data.items() if _fields(k) != _fields(v)]
    assert not bad, f"{len(bad)} entries change their {{placeholders}}: {bad[:3]}"


def test_every_language_has_a_menu_name():
    assert set(available_languages()) <= set(LANGUAGE_NAMES)


@pytest.mark.parametrize("path", [p for p in _FILES
                                  if p.stem not in ("en", "es")],
                         ids=lambda p: p.stem)
def test_every_language_has_every_message(path):
    """A message added in Spanish and English but in no other catalog reads
    in English there with no warning: 21 strings of Join Segments and Zoom
    Window sat untranslated in French and Polish until a review of the
    language PRs happened on them (17-10)."""
    source = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in source if k not in data]
    assert not missing, f"{len(missing)} messages missing: {missing[:3]}"


def test_traditional_chinese_is_offered_under_its_own_name():
    """The file name is the language code, with a hyphen like ``zh-CN``: with
    an underscore the system's language would not find it (#1010)."""
    assert "zh-TW" in available_languages()
    assert LANGUAGE_NAMES["zh-TW"] == "正體中文"


def test_bulgarian_is_offered_under_its_own_name():
    """Bulgarian (#1185) only needs its file and its name."""
    assert "bg" in available_languages()
    assert LANGUAGE_NAMES["bg"] == "Български"


def test_catalan_is_offered_under_its_own_name():
    """Catalan only needs its file and its name, like Bulgarian."""
    assert "ca" in available_languages()
    assert LANGUAGE_NAMES["ca"] == "Català"


def test_traditional_chinese_keeps_the_composer_tab_generic():
    """Its source used a product's name for the sheet layout tab."""
    data = json.loads((_I18N_DIR / "zh-TW.json").read_text(encoding="utf-8"))
    assert data["Layout"] == "版面配置"


def test_lao_is_offered_again():
    """Lao (#850) is offered again since its marks compose on Windows
    (Windows round 0.6.0, views/script_fonts.py)."""
    assert (_I18N_DIR / "lo.json").is_file()
    assert {"lo", "th", "ja", "ko", "vi"} <= set(available_languages())


#: Scripts written without spaces between words: a suffix there attaches
#: straight to the number or word before it.
_NO_SPACE_SCRIPTS = {"ja", "ko", "zh-CN", "zh-TW"}


@pytest.mark.parametrize("path", [p for p in _FILES
                                  if p.stem not in _NO_SPACE_SCRIPTS],
                         ids=lambda p: p.stem)
def test_leading_and_trailing_spaces_are_kept(path):
    """A message that starts or ends with a space is glued to something
    else (« decimals» after the number of a spin box): its translation
    keeps the space, or the Windows round 0.6.0 reads «2الكسور العشرية»."""
    data = json.loads(path.read_text(encoding="utf-8"))
    lost = [k for k, v in data.items() if v and (
        (k.startswith(" ") and not v[:1].isspace())
        or (k.endswith(" ") and not v[-1:].isspace()))]
    assert not lost, f"{len(lost)} lost their space: {lost[:3]}"


def test_contributor_lines_have_translations():
    """About's roll of contributors: each description goes through
    ``tr()``, but a line whose description never entered the catalogs
    was invisible to ``test_every_language_has_every_message`` — that
    test only compares catalogs against es.json, and the line was
    missing from es.json too. 26 lines sat untranslated in every
    language that way until the 0.6.1 credits update (#1271). Pin the
    source list itself: a new CONTRIBUTORS line without its es.json
    entry fails here, and the completeness test above then carries
    the entry to every other catalog."""
    from views.about_dialog import CONTRIBUTORS
    source = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    missing = [role for _name, role, _link in CONTRIBUTORS
               if role not in source]
    assert not missing, (
        f"{len(missing)} contributor lines have no translation entry: "
        f"{missing[:3]}")


def test_every_message_of_the_interface_is_in_spanish():
    """A message written in the code and in no catalogue reads in English
    in every language with no warning: the Properties panel («Hidden»,
    «Soft», «Front:»), the extension sources and the guide circle did in
    a Spanish interface. Spanish is the catalogue the others are checked
    against, so it must carry every literal ``tr("…")`` of the program."""
    import ast
    from core.extensions import vendored_plugin_dirs
    root = _I18N_DIR.parent
    spanish = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    # An included community extension (Render Studio) translates itself
    # with its own catalogues and its own tr().
    vendored = tuple(v.resolve() for v in vendored_plugin_dirs())
    missing = {}
    for folder in ("views", "tools", "plugins", "core", "formats", "georef",
                   "analysis"):
        for path in sorted((root / folder).rglob("*.py")):
            if any(v in path.resolve().parents for v in vendored):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and getattr(node.func, "id", None) == "tr"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)
                        and node.args[0].value
                        and node.args[0].value not in spanish):
                    missing.setdefault(node.args[0].value,
                                       f"{path.name}:{node.lineno}")
    assert not missing, f"{len(missing)} not in es.json: {list(missing.items())[:5]}"


def test_spanish_says_tag_in_spanish():
    data = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    odd = [v for v in data.values() if "tagge" in v.lower()]
    assert not odd, odd[:3]
    assert data["Workspace"] == "Espacio de trabajo"


#: Names that read the same in most languages.
_SAME_EVERYWHERE = frozenset({"Wavefront OBJ (*.obj)", "Wavefront OBJ (.obj)…",
                              "SUV"})


def test_no_message_is_left_in_english_across_the_catalogs():
    """A message added with its English text copied into every catalog, as a
    placeholder until translated, passes the test above and reads in English
    everywhere: 63 of 0.6.5 (extension sources, guide circle, the
    Properties panel) did so in 23 languages. A word that stays the same in
    a few languages (Imperial, Expert) is fine; in most of them it is a
    placeholder."""
    source = json.loads((_I18N_DIR / "es.json").read_text(encoding="utf-8"))
    others = [json.loads(p.read_text(encoding="utf-8")) for p in _FILES
              if p.stem not in ("en", "es")]
    copied = [k for k, v in source.items()
              if v != k and k not in _SAME_EVERYWHERE
              and sum(data.get(k) == k for data in others) > len(others) // 2]
    assert not copied, f"{len(copied)} messages in English in most catalogs: {copied[:3]}"


def test_landscape_is_the_papers_orientation():
    """«Landscape» is the sheet turned sideways (Composer, SVG export), the
    partner of «Portrait»: Arabic said «natural scenery» and Russian
    «terrain» beside their «vertical» and «book» (0.6.5)."""
    for lang, word in (("ar", "أفقي"), ("ru", "Альбомная")):
        data = json.loads((_I18N_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        assert data["Landscape"] == word
