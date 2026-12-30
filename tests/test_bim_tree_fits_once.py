# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The takeoff table fits its height once per rebuild, not once per row.

Every opened row asked for a height fit, and each fit walks the whole
list: picking a nested object in a warehouse of 500 tagged parts rebuilt
the table and took 1.8 s (09-12). «Expand all» did the same."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication, QTreeWidgetItemIterator  # noqa: E402

_app = QApplication.instance() or QApplication([])

from core.bim import tag_group  # noqa: E402
from core.group import Group  # noqa: E402
from core.mesh import Mesh  # noqa: E402


def _box(x, y):
    m = Mesh()
    p = [V(x, y, 0), V(x + 1, y, 0), V(x + 1, y + 1, 0), V(x, y + 1, 0),
         V(x, y, 1), V(x + 1, y, 1), V(x + 1, y + 1, 1), V(x, y + 1, 1)]
    for idx in ((3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4),
                (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        m.add_face([p[i] for i in idx])
    return m


def _warehouse(scene, frames=6, parts=10):
    """``frames`` frames, each a group of ``parts`` tagged plates inside a
    group of its own: three levels, as an imported model nests them."""
    for f in range(frames):
        inner = Group(Mesh(), name=f"plates {f}")
        for p in range(parts):
            leaf = Group(_box(p * 2, f * 3), name=f"plate {f}-{p}")
            tag_group(leaf, "IfcPlate", leaf.name)
            inner.children.append(leaf)
        frame = Group(Mesh(), name=f"frame {f}")
        frame.children.append(inner)
        scene.groups.append(frame)
    scene.version += 1


def _row(panel, text):
    it = QTreeWidgetItemIterator(panel.tree)
    while it.value() is not None:
        if it.value().text(1) == text:
            return it.value()
        it += 1
    raise AssertionError(text)


def _counting_fits(monkeypatch):
    """Count :meth:`BimPanel._fit_tree`, wrapped before the window exists
    so the tree's signals call the counted one."""
    from views.tray import BimPanel
    calls = []
    real = BimPanel._fit_tree

    def counted(self, *a):
        if not getattr(self, "_bulk_fold", False):     # a fit that walks
            calls.append(1)
        return real(self, *a)
    monkeypatch.setattr(BimPanel, "_fit_tree", counted)
    return calls


def test_picking_a_nested_object_fits_the_table_once(monkeypatch):
    from views.main_window import MainWindow
    calls = _counting_fits(monkeypatch)
    win = MainWindow()
    try:
        vp = win.viewport
        _warehouse(vp.scene)
        panel = win.bim_tray.bim
        panel.refresh()
        assert len(panel._objects) == 60
        calls.clear()
        cv = vp.scene.content_version
        panel._on_pick_object(_row(panel, "plate 3-4"), 0)
        panel.refresh()
        assert vp.scene.content_version != cv       # the table was rebuilt
        assert [g.name for g in vp.scene.selection] == ["plate 3-4"]
        assert len(calls) <= 2, len(calls)          # not one per row (75)
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_expand_all_and_fold_all_fit_the_table_once(monkeypatch):
    from views.main_window import MainWindow
    calls = _counting_fits(monkeypatch)
    win = MainWindow()
    try:
        _warehouse(win.viewport.scene)
        panel = win.bim_tray.bim
        panel.refresh()
        open_height = panel.tree.height()
        calls.clear()
        panel._expand_or_collapse()                 # all open: fold all
        assert len(calls) <= 1, len(calls)
        assert not _row(panel, "plate 0-0").parent().isExpanded()
        folded_height = panel.tree.height()
        assert folded_height < open_height          # and it did fit
        calls.clear()
        panel._expand_or_collapse()                 # open all again
        assert len(calls) <= 1, len(calls)
        assert panel.tree.height() == open_height
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()
