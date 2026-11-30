# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Lightweight JSON-based UI translation.

English is the *source* language: the keys passed to :func:`tr` are the English
strings themselves, so any untranslated string falls back to readable English
instead of a cryptic key. Other languages live as flat ``{english: translation}``
maps in ``i18n/<lang>.json`` (``i18n/en.json`` is the identity map, kept empty).

This deliberately avoids Qt's ``.ts``/``.qm`` + Linguist toolchain to stay
dependency-free, matching the project's minimal stack.

Usage::

    from core.i18n import tr
    label = tr("File")                       # -> "Archivo" in Spanish
    msg = tr("Imported {name}", name="a.obj")  # interpolates after lookup
"""
from __future__ import annotations

import json
from pathlib import Path

from core.paths import app_root

_I18N_DIR = app_root() / "i18n"

#: How each language names itself in the Language menu and Preferences.
LANGUAGE_NAMES = {"en": "English", "es": "Español", "ca": "Català",
                  "pt-BR": "Português (Brasil)", "zh-CN": "简体中文",
                  "zh-TW": "正體中文", "it": "Italiano",
                  "id": "Bahasa Indonesia", "fr": "Français", "de": "Deutsch",
                  "pl": "Polski", "ru": "Русский", "vi": "Tiếng Việt",
                  "lo": "ລາວ", "th": "ไทย",
                  "ja": "日本語", "ko": "한국어", "uk": "Українська",
                  "ar": "العربية", "bg": "Български", "tr": "Türkçe",
                  "el": "Ελληνικά", "mk": "Македонски", "ro": "Română",
                  "sr": "Српски", "eu": "Euskara"}

#: Languages written from right to left: the whole interface is mirrored
#: for them (see views/rtl.py). Arabic ships; the rest are ready for when
#: their catalogue comes.
RTL_LANGUAGES = frozenset({"ar", "he", "fa", "ur"})


def is_rtl(lang: str | None) -> bool:
    """Whether ``lang`` (``"ar"``, ``"fa-IR"``…) is written right to left."""
    return str(lang or "").split("-")[0].split("_")[0].lower() in RTL_LANGUAGES


#: The saved choice that follows the operating system's language (#818);
#: also what an unset choice means.
SYSTEM = "system"

_catalog: dict[str, str] = {}
_lang = "en"

#: Translations contributed by extensions, ``{lang: {source: translation}}``
#: (#507). Kept apart from the app's own :data:`_catalog` so an extension can
#: translate its own strings but can never rename the app's menus: the app
#: catalog is always consulted first.
_extension_catalogs: dict[str, dict[str, str]] = {}


#: Catalogues that ship but are not offered yet. Lao (#850) was here until
#: its marks composed on Windows (views/script_fonts.py, round 0.6.0).
HIDDEN_LANGUAGES: frozenset[str] = frozenset()


def available_languages() -> list[str]:
    """Language codes with a JSON file in ``i18n/`` (e.g. ``["en", "es"]``),
    less :data:`HIDDEN_LANGUAGES`."""
    if not _I18N_DIR.is_dir():
        return ["en"]
    return sorted(p.stem for p in _I18N_DIR.glob("*.json")
                  if p.stem not in HIDDEN_LANGUAGES)


#: What in a Chinese locale tag means the traditional script: a system in
#: Taiwan says ``zh-Hant-TW``, which would read the simplified catalog by its
#: base language.
_TRADITIONAL_CHINESE = frozenset({"hant", "tw", "hk", "mo"})


def language_for_locales(locales) -> str:
    """The catalog that best serves ``locales`` — the system's UI
    languages, most preferred first (``["pt-PT", "en-US"]``).

    An exact tag wins, else the same base language: Portuguese from
    Portugal reads the Brazilian catalog, ``zh-Hans-CN`` the simplified
    Chinese one, and ``zh-Hant-TW`` or ``zh-HK`` the traditional one. The
    first locale with any match decides, so an English system stays English;
    nothing matching at all means English."""
    have = available_languages()
    by_tag = {code.lower(): code for code in have}
    by_base: dict[str, str] = {}
    for code in have:
        by_base.setdefault(code.lower().split("-")[0], code)
    for name in locales:
        tag = str(name).replace("_", "-").lower()
        found = by_tag.get(tag)
        if not found and _TRADITIONAL_CHINESE.intersection(tag.split("-")[1:]) \
                and tag.startswith("zh-"):
            found = by_tag.get("zh-tw")
        found = found or by_base.get(tag.split("-")[0])
        if found:
            return found
    return "en"


def resolve_language(choice: str | None) -> str:
    """The language code a saved ``choice`` runs in: itself, or for
    :data:`SYSTEM` (or no choice yet) the operating system's."""
    if choice and str(choice) != SYSTEM:
        return str(choice)
    from PySide6.QtCore import QLocale
    return language_for_locales(QLocale.system().uiLanguages())


def set_language(lang: str) -> None:
    """Activate ``lang`` for subsequent :func:`tr` calls.

    English (or a missing/broken file) loads an empty catalog, so ``tr`` returns
    the source string unchanged.
    """
    global _catalog, _lang
    _lang = lang or "en"
    path = _I18N_DIR / f"{_lang}.json"
    if _lang == "en" or not path.exists():
        _catalog = {}
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _catalog = {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError):
        _catalog = {}


def current_language() -> str:
    return _lang


def set_extension_translations(lang: str, catalog: dict) -> None:
    """Merge an extension's ``{english: translation}`` map for ``lang`` (#507).

    The extension's strings join the lookup for subsequent :func:`tr` calls
    WITHOUT overriding the app's own strings: an extension must not be able to
    rename the app's menus. Passing an empty (or non-dict) catalog removes any
    strings this extension contributed for ``lang``.
    """
    lang = str(lang or "en")
    clean = {str(k): str(v) for k, v in dict(catalog or {}).items()}
    if clean:
        _extension_catalogs.setdefault(lang, {}).update(clean)
    else:
        # No strings for this language: drop the extension's contribution.
        _extension_catalogs.pop(lang, None)


def clear_extension_translations() -> None:
    """Forget every extension-contributed string (test / language reload)."""
    _extension_catalogs.clear()


_reverse: dict[str, str] | None = None
_reverse_of: dict | None = None


def source_of(text: str) -> str:
    """The English source of a string ``tr`` produced — for a key that
    must not change with the language (a remembered keyboard shortcut).
    Text that is not a translation comes back as it is."""
    global _reverse, _reverse_of
    if _reverse_of is not _catalog:
        _reverse = {v: k for k, v in _catalog.items()}
        _reverse_of = _catalog
    return _reverse.get(text, text)


def tr(text: str, /, **kwargs) -> str:
    """Translate ``text`` into the active language; interpolate ``kwargs``.

    ``.format`` runs only when keyword arguments are given, so source strings
    that contain literal braces are safe when called without kwargs.
    """
    out = _catalog.get(text)
    if out is None:
        # Not one of the app's own strings: an extension may have translated
        # it (#507). The app catalog above always wins, so an extension can
        # never rename the app's menus.
        ext = _extension_catalogs.get(_lang)
        if ext:
            out = ext.get(text)
    if out is None:
        out = text
    if kwargs:
        try:
            out = out.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            out = text.format(**kwargs)
    return out
