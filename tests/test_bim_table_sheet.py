# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The BIM results table on a sheet (#1718).

It reads the model's BIM objects live — the takeoff's classes and
quantities —, sums them per group or lists them one per row, filters by
class and text, splits over several sheets like the sheet index, and is
undoable, saved and painted like every other sheet item."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core.bim_table import (EMPTY, bim_elements, bim_table,  # noqa: E402
                            bim_table_slice, quantity_names, table_columns)
from core.composition import (AddItemCommand, Composicion,  # noqa: E402
                              RemoveItemCommand, TablaBim)


def _el(cls, name, metrado=None, unit="m2", **kw):
    """A record as :func:`bim_elements` gives it."""
    return {"class": cls, "name": name, "type": kw.get("type", ""),
            "storey": kw.get("storey", ""), "layer": kw.get("layer", ""),
            "material": kw.get("material", ""),
            "quantities": kw.get("quantities", {}),
            "metrado": (metrado, unit)}


ELEMENTS = [
    _el("IfcWindow", "W1", 1.0, "und", storey="Ground", layer="Windows",
        quantities={"Width": (1.2, "m"), "Height": (1.5, "m")}),
    _el("IfcWindow", "W2", 1.0, "und", storey="First", layer="Windows",
        quantities={"Width": (0.8, "m")}),
    _el("IfcWall", "Wall A", 12.35, "m2", storey="Ground", layer="Walls",
        material="Brick"),
    _el("IfcWall", "Wall B", 7.5, "m2", storey="First", layer="Walls",
        material="Brick"),
    _el("IfcSlab", "Open slab", None, "m2"),        # not measurable
]


def _cells(rows):
    return [r.cells for r in rows]


# ---- the rows ---------------------------------------------------------------
def test_the_default_table_sums_per_ifc_class():
    header, rows, total = bim_table(ELEMENTS, TablaBim())
    assert header == ["IFC class", "Count", "Quantity"]
    assert _cells(rows) == [("IfcSlab", "1", EMPTY),
                            ("IfcWall", "2", "19.85 m²"),
                            ("IfcWindow", "2", "2 pcs")]
    assert total.total and total.cells == ("Total", "5",
                                           "19.85 m² + 2 pcs")


def test_what_cannot_be_measured_stays_empty_not_zero():
    _h, rows, _t = bim_table([ELEMENTS[-1]], TablaBim())
    assert _cells(rows) == [("IfcSlab", "1", EMPTY)]


def test_a_list_writes_one_row_per_object_sorted_by_the_group_column():
    tb = TablaBim(mode="list", group_by="storey",
                  columns=["name", "storey", "q:Width", "metrado"],
                  classes=["IfcWindow"])
    header, rows, total = bim_table(ELEMENTS, tb)
    assert header == ["Name", "Storey", "Width", "Quantity"]
    assert _cells(rows) == [("W2", "First", "0.80 m", "1 pcs"),
                            ("W1", "Ground", "1.20 m", "1 pcs")]
    assert total.cells == ("Total", "", "2.00 m", "2 pcs")


def test_a_summary_groups_by_storey_and_keeps_only_number_columns():
    tb = TablaBim(group_by="storey", columns=["name", "count", "metrado"])
    assert table_columns(tb) == ["storey", "count", "metrado"]
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("First", "2", "7.50 m² + 1 pcs"),
                            ("Ground", "2", "12.35 m² + 1 pcs"),
                            ("(none)", "1", EMPTY)]


def test_the_filter_reads_name_layer_material_with_wildcards():
    tb = TablaBim(filter="brick")
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("IfcWall", "2", "19.85 m²")]
    tb.filter = "w?"
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert [r.cells[0] for r in rows] == ["IfcWindow"]


def test_classes_are_matched_without_case():
    tb = TablaBim(classes=["ifcwall"])
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert [r.cells[0] for r in rows] == ["IfcWall"]


def test_decimals_and_the_total_row_can_be_set():
    tb = TablaBim(decimals=0, show_total=False, classes=["IfcWall"])
    _h, rows, total = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("IfcWall", "2", "20 m²")]
    assert total is None


def test_an_empty_model_gives_no_rows_and_no_total():
    header, rows, total = bim_table([], TablaBim())
    assert header and rows == [] and total is None


def test_corrupt_columns_from_a_file_fall_back_to_the_defaults():
    tb = TablaBim(mode="list", columns=[3, None, "nonsense"])
    assert table_columns(tb) == ["class", "name", "metrado"]


def test_quantity_names_offer_the_models_base_quantities():
    assert quantity_names(ELEMENTS) == ["Height", "Width"]


# ---- split over several sheets ----------------------------------------------
def test_per_page_splits_the_table_and_page_picks_the_slice():
    tb = TablaBim(mode="list", columns=["name"], per_page=2, page=2)
    _h, rows, _t = bim_table(ELEMENTS, tb)
    shown, page, pages = bim_table_slice(rows, tb)
    assert len(shown) == 2 and (page, pages) == (2, 3)
    tb.page = 9
    shown, page, pages = bim_table_slice(rows, tb)
    assert shown == [] and pages == 3


def test_a_split_table_keeps_a_full_page_height():
    tb = TablaBim(per_page=10)
    assert tb.height_mm(2) == tb.height_mm(10) > TablaBim().height_mm(2)


# ---- the document -----------------------------------------------------------
def test_round_trip_through_the_igz_record():
    c = Composicion(name="Schedules")
    c.bim_tables.append(TablaBim(x_mm=30, mode="list", group_by="layer",
                                 columns=["name", "q:Width"],
                                 classes=["IfcDoor"], filter="EG*",
                                 per_page=12, page=2))
    back = Composicion.from_dict(c.to_dict())
    assert back.bim_tables == c.bim_tables
    assert back.bim_tables[0] in back.all_items()


def test_a_sheet_without_a_table_saves_no_key():
    assert "bim_tables" not in Composicion().to_dict()


def test_add_and_remove_are_undoable():
    c = Composicion()
    tb = TablaBim()
    add = AddItemCommand(c, tb)
    add.do()
    assert c.bim_tables == [tb]
    add.undo()
    assert c.bim_tables == []
    c.bim_tables.append(tb)
    rem = RemoveItemCommand(c, tb)
    rem.do()
    assert c.bim_tables == []
    rem.undo()
    assert c.bim_tables == [tb]


# ---- the model ----------------------------------------------------------------
def _box(x, size=1.0):
    from core.mesh import Mesh
    m = Mesh()
    s = size
    p = [V(x, 0, 0), V(x + s, 0, 0), V(x + s, s, 0), V(x, s, 0),
         V(x, 0, s), V(x + s, 0, s), V(x + s, s, s), V(x, s, s)]
    for q in ([0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5],
              [2, 3, 7, 6], [3, 0, 4, 7]):
        m.add_face([p[i] for i in q])
    return m


def _tagged_model(scene, n_columns=2):
    from core.bim import tag_group
    from core.group import Group
    for i in range(n_columns):
        g = Group(_box(3.0 * i), f"column {i}")
        tag_group(g, "IfcColumn", f"C{i + 1}")
        scene.groups.append(g)
    scene.version += 1
    return scene


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_model_is_read_like_the_takeoff(qapp):
    from core.scene import Scene
    from core.takeoff import takeoff
    scene = _tagged_model(Scene())
    elements = bim_elements(scene)
    assert [(e["class"], e["name"]) for e in elements] == [
        ("IfcColumn", "C1"), ("IfcColumn", "C2")]
    reference = {e["name"]: e["metrado"]["value"]
                 for e in takeoff(scene)["elements"]}
    for e in elements:
        value, unit = e["metrado"]
        assert unit == "m3"
        assert value == pytest.approx(reference[e["name"]], abs=1e-6)
    _h, rows, _t = bim_table(elements, TablaBim())
    assert _cells(rows) == [("IfcColumn", "2", "2.00 m³")]


# ---- on paper -----------------------------------------------------------------
def _ink(tb, elements, **kw):
    from PySide6.QtGui import QColor, QImage, QPainter
    from views.composer import paint_bim_table_mm
    header, rows, total = bim_table(elements, tb)
    img = QImage(1000, 600, QImage.Format_ARGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.scale(8, 8)                                   # 8 px per mm
    paint_bim_table_mm(p, tb, header, rows, total, **kw)
    p.end()
    return img


def test_the_table_paints_its_rows(qapp):
    tb = TablaBim(border=False, show_title=False)
    assert _ink(tb, ELEMENTS) != _ink(tb, [])


def test_a_table_page_past_the_end_prints_nothing(qapp):
    from PySide6.QtGui import QColor, QImage, QPainter
    from views.composer import paint_bim_table_mm
    tb = TablaBim(per_page=2, page=5)
    img = QImage(200, 200, QImage.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    painter = QPainter(img)
    paint_bim_table_mm(painter, tb, ["IFC class"], [], None, 5, 2)
    painter.end()
    assert all(img.pixelColor(x, y).alpha() == 0
               for x in range(0, 200, 5) for y in range(0, 200, 5))


# ---- in the composer ------------------------------------------------------------
@pytest.fixture
def composer(monkeypatch, tmp_path, qapp):
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    monkeypatch.setattr(ComposerWindow, "templates_dir",
                        staticmethod(lambda: tmp_path))
    win = MainWindow()
    _tagged_model(win.viewport.scene)
    sheet = Composicion(name="Schedules")
    sheet.bim_tables.append(TablaBim(x_mm=20, y_mm=20))
    win.viewport.scene.compositions = [sheet]
    comp = ComposerWindow(win)
    comp.comp = sheet
    comp._rebuild_canvas()
    yield comp
    comp.close()
    win._saved_version = win.viewport.scene.version
    win.close()


def _table_item(comp):
    from views.composer import BimTableCanvasItem
    return next(i for i in comp.canvas.items()
                if isinstance(i, BimTableCanvasItem))


def test_the_tool_places_a_table(composer):
    assert "tabla_bim" in composer._tool_actions
    composer.tool_mode = "tabla_bim"
    composer.place_tool(50, 60, 50, 60)
    assert len(composer.comp.bim_tables) == 2
    assert composer.comp.bim_tables[-1].x_mm == pytest.approx(50)


def test_the_table_is_on_the_canvas_and_follows_the_model(composer):
    item = _table_item(composer)
    _h, rows, _t, _p, _n = composer.bim_table_rows(item.model)
    assert _cells(rows) == [("IfcColumn", "2", "2.00 m³")]
    item.model.mode = "list"
    item.model.columns = ["name"]
    h2 = item.size_mm()[1]
    scene = composer._scene()
    from core.bim import tag_group
    from core.group import Group
    g = Group(_box(20.0), "column 3")
    tag_group(g, "IfcColumn", "C3")
    scene.groups.append(g)
    scene.version += 1
    composer._on_model_version(scene.version)
    assert item.size_mm()[1] > h2
    _h, rows, _t, _p, _n = composer.bim_table_rows(item.model)
    assert [r.cells[0] for r in rows] == ["C1", "C2", "C3"]


def test_the_panel_edits_the_table_and_undo_restores_it(composer):
    from PySide6.QtCore import Qt
    item = _table_item(composer)
    composer.canvas.clearSelection()
    item.setSelected(True)
    composer.on_selection_changed()
    assert composer.props.currentIndex() == 17
    keys = [composer.bt_columns.item(i).data(Qt.UserRole)
            for i in range(composer.bt_columns.count())]
    assert keys[:2] == ["count", "metrado"]          # ticked first
    assert any(k.startswith("q:") for k in keys)     # the model's quantities
    composer.bt_mode.blockSignals(True)               # one edit, one undo
    composer.bt_mode.setCurrentIndex(composer.bt_mode.findData("list"))
    composer.bt_mode.blockSignals(False)
    composer.bt_classes.setText("IfcColumn, IfcBeam")
    composer._on_bim_table_props()
    assert item.model.mode == "list"
    assert item.model.classes == ["IfcColumn", "IfcBeam"]
    composer.history.undo()
    assert item.model.mode == "summary" and item.model.classes == []


def test_the_print_paints_the_table(composer):
    from PySide6.QtGui import QColor, QImage, QPainter
    from views.composer import paint_bim_table_mm
    tb = composer.comp.bim_tables[0]
    img = QImage(1000, 600, QImage.Format_ARGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.scale(8, 8)
    paint_bim_table_mm(p, tb, *composer.bim_table_rows(tb))
    p.end()
    blank = QImage(1000, 600, QImage.Format_ARGB32)
    blank.fill(QColor(255, 255, 255))
    assert img != blank
