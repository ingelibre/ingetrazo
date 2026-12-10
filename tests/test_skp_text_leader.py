# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Imported leader texts: the label floats beside its anchor whether the
.skp stores the leader as a vector from the anchor (files saved by the
original application, and openskp 1.8's writer) or as the label's
absolute position (openskp's writer before 1.8, IngeTrazo 0.3.3-0.5.4)."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from formats.skp_openskp import _INCH, _text_entry


def _label(point, stored):
    tx = NS(text="nota", point=point, label_point=stored, hidden=False)
    return _text_entry(tx)["label"]


def test_a_leader_stored_from_the_anchor_lands_beside_it():
    # Values of a real file saved by the original application (a pipe
    # label inside a water-tank component, 08 - MOdelado.skp).
    point = (97.5226528370867, 62.286175427987246, 2.0)
    stored = (-0.7242176854454385, 3.6242556147677796, 6.157880257541244)
    want = [(p + d) * _INCH for p, d in zip(point, stored)]
    assert _label(point, stored) == pytest.approx(want)


def test_a_label_stored_as_an_absolute_position_stays_there():
    # prueba-cotas.skp, written by IngeTrazo's export before openskp 1.8.
    point = (78.74015748, 0.0, 78.74015748)
    stored = (98.74015748, -15.0, 93.74015748)
    assert _label(point, stored) == pytest.approx([c * _INCH for c in stored])


def test_a_recovered_vff_label_is_already_absolute():
    tx = NS(text="9 steps", point=(100.0, 0.0, 0.0),
            label_point=(110.0, 0.0, 0.0), hidden=False, vff_recovered=True)
    assert _text_entry(tx)["label"] == pytest.approx([110.0 * _INCH, 0.0, 0.0])
