# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Layers panel rebuilds its rows without deleting them on the spot
(#1713): ``QTreeWidget.clear()`` closed the app inside Qt on a Linux
session with an accessibility bridge and an input method watching the
tree. The rows are taken out, the selection and the current row let go
first, and the old rows are deleted on the next turn of the event loop."""
from __future__ import annotations

import gc
import weakref

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication

from core import layers as L
from core.layers import DEFAULT_LAYER, Layer

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def panel():
    from views.main_window import MainWindow
    from PySide6.QtCore import QSettings
    w = MainWindow()
    w.show()
    _app.processEvents()
    scene = w.viewport.scene
    arq = L.add_folder(scene, "Arq")
    scene.layers += [Layer("A"), Layer("B", folder=arq), Layer("C")]
    p = w.layers_dock.panel
    p.refresh()
    yield p
    w._saved_version = w.viewport.scene.version
    w.close()
    # As test_layers_panel's window: leave no saved layout behind.
    QSettings().remove("ui/window_state")
    QSettings().remove("ui/window_geometry")


def _names(panel):
    return sorted(it.text(0) for it in panel._all_items())


def test_a_rebuild_keeps_the_old_rows_until_the_next_turn(panel):
    old = panel.item_for("A")
    folder = panel.item_for("B").parent()            # B sits in a folder
    panel.refresh()
    assert panel.item_for("A") is not old            # rebuilt
    assert shiboken6.isValid(old) and shiboken6.isValid(folder)
    assert old.treeWidget() is None                  # out of the tree
    retired = panel.tree._retired
    assert any(r is old for r in retired)            # held, not deleted
    assert any(r is folder for r in retired)         # B goes with it
    gone = [weakref.ref(old), weakref.ref(folder)]
    del old, folder, retired
    _app.processEvents()                             # the next turn
    gc.collect()
    assert not panel.tree._retired
    assert all(r() is None for r in gone)            # let go


def test_two_rebuilds_in_one_turn_show_each_row_once(panel):
    first = _names(panel)
    panel.refresh()
    panel.refresh()
    assert _names(panel) == first
    assert {DEFAULT_LAYER, "A", "B", "C"} <= set(first)
    _app.processEvents()
    assert not panel.tree._retired


def test_the_selection_and_the_current_row_survive_the_rebuild(panel):
    panel.tree.setCurrentItem(panel.item_for("C"))
    panel.item_for("A").setSelected(True)
    panel.refresh()
    assert panel.tree.currentItem() is panel.item_for("C")
    picked = {it.text(0) for it in panel.tree.selectedItems()}
    assert {"A", "C"} <= picked
