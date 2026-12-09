# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Walking a tray list leaves nothing behind.

PySide makes the tree the Python parent of a QTreeWidgetItemIterator, so
each walk with one left it alive and registered in the tree's model for
good. The memory check of 0.6.5 counted ten more after every opening of
plaza.igz — the Scenes list and the BIM panel walk their rows on each
refresh — and a dangling one is what crashed the sheets' Items list
(05-11). The rows are walked by hand now (``views.side_tree.tree_rows``)."""
from __future__ import annotations

import gc

from PySide6.QtWidgets import (QTreeWidget, QTreeWidgetItem,
                               QTreeWidgetItemIterator)

from tests.test_bim_panel_view import panel  # noqa: F401 — fixture


def _live_iterators() -> int:
    gc.collect()
    return sum(type(o) is QTreeWidgetItemIterator for o in gc.get_objects())


def _iterator_rows(tree, flags):
    out = []
    it = QTreeWidgetItemIterator(tree, flags)
    while it.value() is not None:
        out.append(it.value())
        it += 1
    return out


def test_tree_rows_walks_as_the_iterator_does():
    from views.side_tree import tree_rows
    tree = QTreeWidget()
    for a in range(3):
        top = QTreeWidgetItem(tree, [f"t{a}"])
        for b in range(2):
            mid = QTreeWidgetItem(top, [f"t{a}.{b}"])
            for c in range(2):
                QTreeWidgetItem(mid, [f"t{a}.{b}.{c}"])
    tree.expandAll()
    tree.topLevelItem(1).setHidden(True)            # its children are not
    tree.topLevelItem(0).child(1).child(0).setHidden(True)
    assert tree_rows(tree) == _iterator_rows(tree, QTreeWidgetItemIterator.All)
    shown = _iterator_rows(tree, QTreeWidgetItemIterator.NotHidden)
    assert tree_rows(tree, shown_only=True) == shown
    assert len(shown) == len(tree_rows(tree)) - 2
    assert tree_rows(QTreeWidget()) == []


def test_bim_panel_walks_leave_no_iterator(panel):  # noqa: F811
    before = _live_iterators()
    for how in ("class", "none", "group"):
        panel.set_group_by(how)
        panel._fill_tree({"anything"})              # the folded rows' walk
        panel._fit_tree()
        assert panel.shown_objects()
    assert _live_iterators() == before


def test_scenes_and_layers_walks_leave_no_iterator(panel):  # noqa: F811
    win = panel.window()
    while win.parentWidget() is not None:
        win = win.parentWidget()
    scenes = win.scenes_dock.panel
    layers = win.layers_dock.panel
    name = layers.add_folder(edit=False)
    before = _live_iterators()
    for _ in range(3):
        scenes._rows()
        scenes.scene_rows()
        assert layers.tree.folder_item(name) is not None
    assert _live_iterators() == before
