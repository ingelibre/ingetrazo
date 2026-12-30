# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The lean instanced pass replays what it recorded only for the very dict of
batches it recorded. Telling apart the objects that take no shadow (#1597)
made a new one every frame, so each frame recorded every draw again: orbiting
a public square went from 3 to 7 ms a frame, with no such object in it."""
from types import SimpleNamespace

from views.viewport.instancing import InstancingMixin


def _rows(*no_receive):
    return {i: (None, None, SimpleNamespace(no_receive=flag), False)
            for i, flag in enumerate(no_receive)}


def test_with_every_object_taking_shadows_the_batches_go_as_they_are():
    view, rows = InstancingMixin(), _rows(False, False)
    for overrides in (True, False):
        regular, rest = view._split_receivers(rows, overrides)
        assert regular is rows and not rest
    marked = _rows(False, True)
    assert view._split_receivers(marked, False)[0] is marked   # no shadows on


def test_the_split_is_the_same_while_the_batches_are():
    view, rows = InstancingMixin(), _rows(False, True, False)
    regular, rest = view._split_receivers(rows, True)
    assert list(regular) == [0, 2] and list(rest) == [1]
    again = view._split_receivers(rows, True)
    assert again[0] is regular and again[1] is rest
    other = _rows(True, False)                  # new batches, a new split
    assert [list(d) for d in view._split_receivers(other, True)] == [[1], [0]]
