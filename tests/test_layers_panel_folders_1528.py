# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Hiding and showing layers inside a folder, and the folder itself, with
real clicks on the eye — and renaming the folder in between — keeps the
app up and the rows right (#1528: the app closed on Windows and macOS).

The crash never showed here, offscreen; the rows are no longer rebuilt
under an open name editor (0.6.3.3) nor deleted on the spot (#1713).
This walks the reporter's steps on the reporter's own layers so a
change to the panel that brings the crash back meets them first."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import shiboken6
from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from core.layers import Layer
from views import layers_panel as LP

_app = QApplication.instance() or QApplication([])

#: The layers of the reporter's test file, all in «Folder 1».
NAMES = ("Piastrelle", "Battiscopa", "Controparete", "Controsoffitto",
         "Piatto doccia", "Cabina doccia", "Specchio")


@pytest.fixture
def panel():
    from PySide6.QtCore import QSettings
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    w.layers_dock.show()
    w.layers_dock.raise_()
    scene = w.viewport.scene
    scene.layer_folders = ["Folder 1"]
    scene.layers += [Layer(n, folder="Folder 1") for n in NAMES]
    p = w.layers_dock.panel
    p.refresh()
    _app.processEvents()
    yield p
    w._saved_version = scene.version
    w.close()
    QSettings().remove("ui/window_state")
    QSettings().remove("ui/window_geometry")


@pytest.fixture
def complaints():
    """What Qt says of a row or an editor that went from under it."""
    seen = []

    def take(_kind, _ctx, text):
        if "does not belong" in text or "editing failed" in text:
            seen.append(text)
    before = qInstallMessageHandler(take)
    yield seen
    qInstallMessageHandler(before)


def _settle():
    for _ in range(3):
        _app.processEvents()


def _eye(panel, name, kind=LP.KIND_LAYER):
    tree = panel.tree
    item = panel.item_for(name, kind)
    old = item
    rect = tree.visualItemRect(item)
    x = tree.columnViewportPosition(LP.COL_EYE) + tree.columnWidth(LP.COL_EYE) // 2
    QTest.mouseClick(tree.viewport(), Qt.LeftButton, Qt.NoModifier,
                     QPoint(x, rect.center().y()))
    _settle()
    return old


def test_clicking_the_eyes_in_a_folder_and_on_it(panel, complaints):
    scene = panel._scene()
    seen = []
    for name in NAMES[:4]:
        seen.append(_eye(panel, name))
    assert [scene.layer(n).visible for n in NAMES[:4]] == [False] * 4
    assert all(scene.layer(n).visible for n in NAMES[4:])
    seen.append(_eye(panel, "Folder 1", LP.KIND_FOLDER))   # shown → hide all
    assert not any(scene.layer(n).visible for n in NAMES)
    seen.append(_eye(panel, "Folder 1", LP.KIND_FOLDER))   # and show again
    assert all(scene.layer(n).visible for n in NAMES)
    for _ in range(3):                    # quick on and off, one row
        seen.append(_eye(panel, NAMES[2]))
    assert not scene.layer(NAMES[2]).visible
    # Every click rebuilt the rows; the old ones are out of the tree, and
    # the new ones say what the document says.
    assert all(not shiboken6.isValid(it) or it.treeWidget() is None
               for it in seen)
    for name in NAMES:
        item = panel.item_for(name)
        assert item is not None and item.parent() is not None
    assert complaints == []


def test_renaming_the_folder_between_clicks(panel, complaints):
    scene = panel._scene()
    _eye(panel, NAMES[0])
    tree = panel.tree
    tree.editItem(panel.item_for("Folder 1", LP.KIND_FOLDER), LP.COL_NAME)
    editor = next(e for e in tree.viewport().findChildren(QLineEdit)
                  if not e.isHidden())
    editor.selectAll()
    QTest.keyClicks(editor, "Bagno")
    _eye(panel, NAMES[1])                # a click while the name is typed
    # The click took the name and closed the editor, as a click elsewhere
    # does; the eye acted too.
    assert not tree.editing()
    assert not scene.layer(NAMES[1]).visible
    assert scene.layer_folders == ["Bagno"]
    _eye(panel, "Bagno", LP.KIND_FOLDER)          # shown → hide all
    assert not any(scene.layer(n).visible for n in NAMES)
    _eye(panel, "Bagno", LP.KIND_FOLDER)          # and show again
    assert scene.layer_folders == ["Bagno"]
    assert all(scene.layer(n).folder == "Bagno" for n in NAMES)
    assert all(scene.layer(n).visible for n in NAMES)
    assert panel.item_for("Folder 1", LP.KIND_FOLDER) is None
    assert panel.item_for("Bagno", LP.KIND_FOLDER).childCount() == len(NAMES)
    assert complaints == []
