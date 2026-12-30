# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""US papers (ANSI A–E, ARCH A–E) and a custom width × height for a sheet
(#1799, #1479), saved so that an older IngeTrazo still opens the file.

0.6.4.2 and before look ``"paper"`` up in a table of the five ISO sizes and
fail on any other name, so the .igz keeps an ISO name there (the closest
one) and carries the real paper apart, under ``"paper_size"``."""
from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from core.composition import (CUSTOM_PAPER, LEGACY_PAPERS, PAPER_SIZES_MM,
                              Composicion, nearest_legacy_paper)

#: What 0.6.4.2 knows: exactly these keys, looked up with ``[]``.
_OLD_TABLE = {"A4": (210.0, 297.0), "A3": (297.0, 420.0),
              "A2": (420.0, 594.0), "A1": (594.0, 841.0),
              "A0": (841.0, 1189.0)}


def _old_reader(d: dict) -> tuple:
    """The page 0.6.4.2 lays out for a sheet record: its loader keeps
    ``paper`` as given and ``page_size_mm`` indexes the ISO table."""
    w, h = _OLD_TABLE[d.get("paper", "A4")]
    return (h, w) if d.get("landscape", True) else (w, h)


def _roundtrip(c: Composicion) -> tuple[dict, Composicion]:
    d = json.loads(json.dumps(c.to_dict()))
    return d, Composicion.from_dict(d)


def test_the_us_series_are_offered():
    for s in ("ANSI", "ARCH"):
        for letter in "ABCDE":
            assert f"{s} {letter}" in PAPER_SIZES_MM
    assert PAPER_SIZES_MM["ANSI A"] == pytest.approx((215.9, 279.4))
    assert PAPER_SIZES_MM["ARCH D"] == pytest.approx((609.6, 914.4))


@pytest.mark.parametrize("paper", ["ANSI A", "ANSI D", "ARCH B", "ARCH E"])
@pytest.mark.parametrize("landscape", [True, False])
def test_a_us_paper_survives_the_file_and_an_older_version(paper, landscape):
    c = Composicion(paper=paper, landscape=landscape)
    d, back = _roundtrip(c)
    assert back.paper == paper and back.landscape is landscape
    assert back.page_size_mm() == c.page_size_mm()
    # 0.6.4.2 opens it on the nearest ISO paper, the same way round.
    assert d["paper"] in LEGACY_PAPERS
    ow, oh = _old_reader(d)
    pw, ph = c.page_size_mm()
    assert (ow > oh) == (pw > ph)


def test_a_custom_paper_is_width_by_height_as_on_screen():
    c = Composicion(paper="A4")
    c.set_custom_page_mm(600.0, 400.0)
    assert c.paper == CUSTOM_PAPER and c.landscape
    assert c.page_size_mm() == (600.0, 400.0)
    c.set_custom_page_mm(250.0, 1200.0)
    assert not c.landscape and c.page_size_mm() == (250.0, 1200.0)
    c.landscape = True                    # turning it, like any paper
    assert c.page_size_mm() == (1200.0, 250.0)


def test_a_custom_paper_survives_the_file_and_an_older_version():
    c = Composicion()
    c.set_custom_page_mm(700.0, 500.0)
    c.frames.append(c.default_frame())
    d, back = _roundtrip(c)
    assert back.paper == CUSTOM_PAPER
    assert back.page_size_mm() == (700.0, 500.0)
    assert d["paper"] == nearest_legacy_paper(700.0, 500.0) == "A2"
    assert d["paper_size"] == {"name": CUSTOM_PAPER, "w_mm": 500.0,
                               "h_mm": 700.0}
    assert _old_reader(d) == (594.0, 420.0)     # A2 landscape, no error


def test_an_old_sheet_record_opens_as_before_and_saves_as_before():
    old = {"name": "L-01", "paper": "A1", "landscape": False,
           "margin_mm": 10.0, "frames": []}
    c = Composicion.from_dict(old)
    assert c.paper == "A1" and c.page_size_mm() == (594.0, 841.0)
    assert "paper_size" not in c.to_dict()      # an ISO sheet writes as ever


def test_unknown_or_broken_papers_fall_back_instead_of_failing():
    # A paper name from some newer version, with no size: A4.
    c = Composicion.from_dict({"paper": "B5"})
    assert c.paper == "A4" and c.page_size_mm() == (297.0, 210.0)
    # A newer named paper this version lacks, but with its size: kept.
    c = Composicion.from_dict({"paper": "A3", "landscape": False,
                               "paper_size": {"name": "JIS B4",
                                              "w_mm": 257, "h_mm": 364}})
    assert c.paper == CUSTOM_PAPER and c.page_size_mm() == (257.0, 364.0)
    # A broken size: the ISO name beside it.
    c = Composicion.from_dict({"paper": "A3", "paper_size": {
        "name": "custom", "w_mm": "x", "h_mm": None}})
    assert c.paper == "A3"
    # A custom sheet whose size got lost reads as A4, never raises.
    c = Composicion(paper=CUSTOM_PAPER)
    assert c.page_size_mm() == (297.0, 210.0)


def test_the_print_page_matches_the_sheet():
    from views.composer import sheet_page_size
    from PySide6.QtGui import QPageSize
    c = Composicion()
    c.set_custom_page_mm(500.0, 300.0)
    size = sheet_page_size(c).size(QPageSize.Millimeter)
    assert (size.width(), size.height()) == pytest.approx((300.0, 500.0))
    c = Composicion(paper="ARCH D")
    assert sheet_page_size(c).id() == QPageSize.ArchD
    assert sheet_page_size(Composicion(paper="A3")).id() == QPageSize.A3


def _no_render(self, frame):
    return None


def test_the_paper_row_offers_custom_size(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from formats import igz as igz_format
    from core.scene import Scene
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", _no_render)
    monkeypatch.setattr(ComposerWindow, "compute_hlr", _no_render)
    win = MainWindow()
    comp = None
    try:
        scene = win.viewport.scene
        comp = ComposerWindow(win)
        combo = comp.paper_combo
        keys = [combo.itemData(i) for i in range(combo.count())]
        assert {"A4", "ANSI B", "ARCH D", CUSTOM_PAPER} <= set(keys)
        assert not comp._paper_size_row.isVisibleTo(comp)
        combo.setCurrentIndex(combo.findData("ARCH D"))
        assert comp.comp.paper == "ARCH D"
        assert comp.comp.page_size_mm() == (914.4, 609.6)
        # Custom starts from the paper the sheet had…
        combo.setCurrentIndex(combo.findData(CUSTOM_PAPER))
        assert comp.comp.paper == CUSTOM_PAPER
        assert comp.comp.page_size_mm() == (914.4, 609.6)
        assert comp._paper_size_row.isVisibleTo(comp)
        assert comp.paper_w_spin.value() == pytest.approx(914.4)
        # …and a typed size takes over, Landscape following its shape.
        comp.paper_w_spin.setValue(300.0)
        comp.paper_h_spin.setValue(800.0)
        assert comp.comp.page_size_mm() == (300.0, 800.0)
        assert not comp.landscape_check.isChecked()
        comp.landscape_check.setChecked(True)
        assert comp.comp.page_size_mm() == (800.0, 300.0)
        assert comp.paper_w_spin.value() == pytest.approx(800.0)
        # The document keeps it.
        path = tmp_path / "papel.igz"
        igz_format.save_scene(scene, path)
        fresh = Scene()
        igz_format.load_into(fresh, path)
        sheet = fresh.compositions[0]
        assert sheet.paper == CUSTOM_PAPER
        assert sheet.page_size_mm() == (800.0, 300.0)
        # Back to an ISO paper hides the size row.
        combo.setCurrentIndex(combo.findData("A3"))
        assert comp.comp.paper == "A3"
        assert not comp._paper_size_row.isVisibleTo(comp)
    finally:
        if comp is not None:
            comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()
