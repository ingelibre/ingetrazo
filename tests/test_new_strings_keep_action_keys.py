# SPDX-License-Identifier: GPL-3.0-or-later
"""A remembered shortcut is keyed by its action's English text, found back
from the translation (core.i18n.source_of: the last string with that
translation wins). A string added later whose translation equals an
action's — a Preferences heading «Saving» translated like the action
«Save» — would rename that action's key in that language and lose its
shortcut. Every language, for the actions everyone presses."""
import json
from pathlib import Path

import pytest

I18N = Path(__file__).resolve().parent.parent / "i18n"
ACTIONS = ("Save", "Edit", "Modify", "View", "Open…", "Undo", "Redo",
           "Copy", "Paste", "Delete", "Select All")


#: Collisions already in the catalogs at 0.6.5.1 (10-12-2026): a bug of
#: their own, to be fixed with a migration of the saved shortcuts (issue
#: drafted). Listed so that no NEW one gets in; remove an entry once fixed.
KNOWN = {
    "ar": {"View", "Copy"}, "de": {"View", "Redo"}, "el": {"View", "Redo"},
    "id": {"View", "Delete"}, "it": {"Edit", "Undo", "Redo"},
    "lo": {"View", "Copy"}, "mk": {"Undo", "Redo"}, "pl": {"View", "Redo"},
    "ru": {"Redo", "Delete"}, "th": {"View", "Redo", "Copy"},
    "tr": {"Edit", "Modify"}, "uk": {"Redo", "Delete"},
    "vi": {"View", "Delete"}, "zh-CN": {"View"}, "zh-TW": {"View", "Copy"},
}


def _langs():
    return sorted(p.stem for p in I18N.glob("*.json") if p.stem != "en")


@pytest.mark.parametrize("lang", _langs())
def test_actions_find_their_own_key_back(lang):
    cat = json.loads((I18N / f"{lang}.json").read_text(encoding="utf-8"))
    reverse = {v: k for k, v in cat.items()}       # as source_of builds it
    for text in ACTIONS:
        if text in cat and text not in KNOWN.get(lang, ()):
            assert reverse[cat[text]] == text, (lang, text, cat[text])
