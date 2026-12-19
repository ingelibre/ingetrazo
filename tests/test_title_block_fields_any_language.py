# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``{project}``, ``{author}`` and ``{sheet}`` read the title block's rows
whatever language labelled them. A new title block labels its rows in the
interface's language (PROJETO, PROJET, PROGETTO…); only the Spanish,
English and German labels used to be found, so in Portuguese, French,
Italian and most other languages ``{project}`` came out empty."""
from __future__ import annotations

import pytest

from core import i18n
from core.composition import Cajetin, Composicion, expand_fields, set_field_context
from core.i18n import available_languages, set_language


@pytest.fixture(autouse=True)
def _keep_language():
    before = i18n.current_language()
    yield
    set_language(before)
    set_field_context()


def _sheet(project="SD-42", author="A. Designer", sheet="A-02"):
    """A sheet whose new title block has its rows filled in."""
    comp = Composicion()
    comp.cajetin = Cajetin()
    rows = {attr: row for (_label, attr), row
            in zip(Cajetin.FIELDS, comp.cajetin.campos)}
    rows["proyecto"][1] = project
    rows["autor"][1] = author
    rows["lamina"][1] = sheet
    return comp


def _fields(comp):
    set_field_context(comp=comp, index=1, total=16)
    return expand_fields("{project} | {author} | {sheet} | {page}/{total}")


@pytest.mark.parametrize("lang", available_languages())
def test_the_rows_are_found_in_every_language(lang):
    set_language(lang)
    assert _fields(_sheet()) == "SD-42 | A. Designer | A-02 | 2/16"


def test_a_title_block_made_in_portuguese_reads_in_english():
    set_language("pt-BR")
    comp = _sheet()
    assert comp.cajetin.campos[0][0] == "PROJETO"
    set_language("en")
    assert _fields(comp) == "SD-42 | A. Designer | A-02 | 2/16"


@pytest.mark.parametrize("label", ["Projeto", "projet", "PROGETTO", "Projekt"])
def test_a_label_typed_in_any_language_or_case(label):
    set_language("en")
    comp = _sheet()
    comp.cajetin.campos[0][0] = label
    assert _fields(comp).startswith("SD-42 |")


def test_a_row_that_is_no_field_is_not_taken():
    set_language("pt-BR")
    comp = _sheet()
    comp.cajetin.campos[0][0] = "CLIENTE"
    assert _fields(comp).startswith(" |")       # no project row any more


def test_no_two_fields_share_a_label_in_any_language():
    from core.i18n import translations_of
    spellings = {attr: translations_of(label)
                 for attr, label in Cajetin.FIELD_LABELS.items()}
    attrs = list(spellings)
    for i, a in enumerate(attrs):
        for b in attrs[i + 1:]:
            assert not spellings[a] & spellings[b], (a, b)


def test_translations_of_holds_the_source_and_the_catalogues():
    from core.i18n import translations_of
    got = translations_of("PROJECT")
    assert {"PROJECT", "PROJETO", "PROYECTO", "PROJEKT"} <= got
    assert translations_of("no such text, nowhere") == {"no such text, nowhere"}
