# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A small model's shadow starts at its base (user report, 01-12: a box of
5 x 7.6 x 22 cm seemed to float, its shadow off its foot in the view and
in exports; only «Defined shadows» drew it right).

Two causes, both fixed here: the sun's map never got smaller than for a
2 m model, so a small one had the margins and texels of a 2 m one; and the
margins against acne stayed in depth units of the map even when the map's
texels were finer (the export's 8 192 map, the view's fitted map #958).
They are now capped at the same number of THEIR texels the whole-model
2 048 map was tuned with, which that map keeps exactly."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QVector3D as V
from PySide6.QtWidgets import QApplication

from views.viewport import Viewport

_app = QApplication.instance() or QApplication([])

SUN = (-0.5755, 0.5727, 0.5838)            # the report's: 5 June, 14:19
SIZE = Viewport._SHADOW_MAP_SIZE


def _metres(light_vp, size=None):
    depth = Viewport._shadow_footprint(light_vp)[1]
    return [b * depth for b in Viewport._shadow_biases(light_vp, size)]


def test_a_small_model_gets_a_map_of_its_own_size():
    _view, r = Viewport._light_view(SUN, V(0, 0, 0), V(0.05, 0.076, 0.22))
    assert r < 0.35                      # was 2.17 m, as for a 2 m model
    small = _metres(Viewport._light_vp(SUN, V(0, 0, 0), V(0.05, 0.076, 0.22)),
                    SIZE)
    big = _metres(Viewport._light_vp(SUN, V(0, 0, 0), V(2.0, 2.0, 2.0)), SIZE)
    assert small[0] + small[2] < (big[0] + big[2]) / 5


@pytest.mark.parametrize("lo,hi", [
    (V(0, 0, 0), V(10, 8, 6)),
    (V(-20, -20, 0), V(20, 20, 30)),
    (V(-0.3, -0.5, 0), V(0.84, 0.88, 0.23)),
])
def test_the_whole_model_map_keeps_the_tuned_margins(lo, hi):
    vp = Viewport._light_vp(SUN, lo, hi)
    assert Viewport._shadow_biases(vp, SIZE) == pytest.approx(
        Viewport._shadow_biases(vp))


def test_a_finer_map_has_margins_of_its_own_texels():
    lo, hi = V(-0.3, -0.5, 0), V(0.84, 0.88, 0.23)   # the report's model
    vp = Viewport._light_vp(SUN, lo, hi)
    whole = _metres(vp, SIZE)
    export = _metres(vp, 4 * SIZE)
    for w, e in zip(whole, export):
        assert e == pytest.approx(w / 4)
    # The view's fitted map (#958) over the 30 cm the view shows: as deep
    # as the whole one, but its margins follow its finer texels.
    fitted = Viewport._light_vp(SUN, lo, hi, (0.0, 0.0, 0.15))
    fine = _metres(fitted, SIZE)
    assert fine[0] + fine[2] < (whole[0] + whole[2]) / 4
    # A millimetre or so: the foot of a 5 cm box stays in its shadow.
    assert fine[0] + fine[2] < 0.0015


def test_the_margins_never_exceed_the_tuned_ones():
    for side in (0.05, 0.5, 2.0, 40.0, 4000.0):
        vp = Viewport._light_vp(SUN, V(0, 0, 0), V(side, side, side / 3))
        for size in (None, SIZE, 4 * SIZE):
            for b, t in zip(Viewport._shadow_biases(vp, size),
                            Viewport._SHADOW_BIAS_TUNED):
                assert 0.0 < b <= t + 1e-12
