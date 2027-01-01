# SPDX-License-Identifier: GPL-3.0-or-later
"""The «Building materials» category: what a building is made of, as named
materials in both pickers, some of them a plain colour with no image."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QToolButton

from core.i18n import tr
from scripts import gen_building_materials as gen
from tools.paint import PaintTool
from views.outliner import library_catalog

_TEX = Path(__file__).resolve().parent.parent / "resources" / "textures"


def _items():
    data = json.loads((_TEX / "library.json").read_text(encoding="utf-8"))
    return next(c["items"] for c in data["categories"]
                if c["id"] == gen.CATEGORY)


def test_the_manifest_holds_what_the_script_generates():
    items = _items()
    assert [it["name"] for it in items] == [t[0] for t in gen.TEXTURES]
    for it in items:
        assert ("file" in it) != ("color" in it), it["name"]
        if "color" in it:
            assert len(it["color"]) == 3
            assert all(0.0 <= v <= 1.0 for v in it["color"])


@pytest.mark.parametrize("item", [it for it in _items() if "file" in it],
                         ids=lambda it: it["name"])
def test_each_tile_is_seamless(item):
    """The step across the tile's edge is no larger than between any two
    neighbouring rows or columns inside it."""
    img = QImage(str(_TEX / "library" / item["file"]))
    img = img.convertToFormat(QImage.Format_Grayscale8)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(
        img.height(), img.bytesPerLine())[:, :img.width()].astype(float)
    for axis in (0, 1):
        inside = np.abs(np.diff(a, axis=axis)).mean(axis=1 - axis)
        edge = np.abs(a.take(0, axis) - a.take(-1, axis)).mean()
        assert edge <= inside.max() * 1.1, axis


def test_the_library_window_offers_colours_and_textures():
    entries = {label: (paint, swatch) for label, paint, swatch
               in dict(library_catalog())[tr("Building materials")]}
    assert len(entries) == len(gen.TEXTURES)
    paint, swatch = entries[tr("Gypsum board")]
    assert paint["mat"] == tr("Gypsum board")
    assert len(paint["color"]) == 3 and "texture" not in paint
    assert swatch() is not None
    paint, swatch = entries[tr("Mineral wool")]
    assert paint["texture"]["sw"] == 0.5 and "color" not in paint
    assert swatch() is not None


def test_the_tray_paints_with_a_plain_colour_under_its_name():
    from views.main_window import MainWindow
    state = {k: v for k, v in vars(PaintTool).items()
             if k.startswith("current_")}
    win = MainWindow()
    try:
        panel = win.tray.materials
        title = tr("Building materials")
        next(b for b in panel.findChildren(QToolButton)
             if b.text().strip().startswith(title)).setChecked(True)
        next(b for b in panel.findChildren(QToolButton)
             if b.toolTip() == tr("Gypsum board")).click()
        mat = PaintTool.current_material
        assert mat.name == tr("Gypsum board")
        assert mat.texture is None and PaintTool.current_texture is None
        item = next(it for it in _items() if it["name"] == "Gypsum board")
        assert tuple(mat.color) == tuple(item["color"])
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()
        for key, value in state.items():
            setattr(PaintTool, key, value)
