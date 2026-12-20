# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The BIM results table on a sheet (#1718).

It reads the model's BIM objects live — the takeoff's classes and
quantities, the outliner groups, IFC properties and heights —, sums them
per group (up to three levels, with subtotals) or lists them one per row
under group headings, filters by class and text, splits over several
sheets like the sheet index, and is undoable, saved and painted like
every other sheet item. Nothing is specific to one schedule: columns,
groups and sorting are all property keys."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core.bim_table import (EMPTY, available_keys,  # noqa: E402
                            bim_elements, bim_table, bim_table_slice,
                            group_keys, quantity_names, table_columns)
from core.composition import (AddItemCommand, Composicion,  # noqa: E402
                              RemoveItemCommand, TablaBim)


def _el(cls, name, metrado=None, unit="m2", **kw):
    """A record as :func:`bim_elements` gives it."""
    outline = kw.get("outline", [])
    return {"class": cls, "name": name, "type": kw.get("type", ""),
            "storey": kw.get("storey", ""), "layer": kw.get("layer", ""),
            "material": kw.get("material", ""), "status": "", "tag": "",
            "outline": outline,
            "outline_order": kw.get("order", list(range(len(outline)))),
            "props": kw.get("props", {}),
            "quantities": kw.get("quantities", {}),
            "metrado": (metrado, unit), "geo": kw.get("geo", {})}


ELEMENTS = [
    # The outliner lists «Ground floor» (order 5) before «First floor» (9).
    _el("IfcWindow", "W1", 1.0, "und", storey="Ground", layer="Windows",
        quantities={"Width": (1.2, "m"), "Height": (1.5, "m")},
        outline=["House", "Ground floor"], order=[0, 5],
        props={"Pset_WindowCommon.FireRating": "EI30"},
        geo={"bottom": 0.9, "top": 2.4, "above_storey": 0.9}),
    _el("IfcWindow", "W2", 1.0, "und", storey="First", layer="Windows",
        quantities={"Width": (0.8, "m")},
        outline=["House", "First floor"], order=[0, 9],
        geo={"bottom": 4.1, "top": 5.3, "above_storey": 1.1}),
    _el("IfcWall", "Wall A", 12.35, "m2", storey="Ground", layer="Walls",
        material="Brick", outline=["House", "Ground floor"], order=[0, 5]),
    _el("IfcWall", "Wall B", 7.5, "m2", storey="First", layer="Walls",
        material="Brick", outline=["House", "First floor"], order=[0, 9]),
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
    tb = TablaBim(mode="list", group_by="storey", group_headings=False,
                  columns=["name", "storey", "q:Width", "metrado"],
                  classes=["IfcWindow"])
    header, rows, total = bim_table(ELEMENTS, tb)
    assert header == ["Name", "Storey", "Width", "Quantity"]
    assert _cells(rows) == [("W2", "First", "0.80 m", "1 pcs"),
                            ("W1", "Ground", "1.20 m", "1 pcs")]
    # a window's width is a size, not an amount: never summed
    assert total.cells == ("Total", "", "", "2 pcs")


def test_a_summary_groups_by_storey_text_columns_show_a_common_value():
    tb = TablaBim(group_by="storey", columns=["layer", "count", "metrado"])
    assert table_columns(tb) == ["storey", "layer", "count", "metrado"]
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("First", EMPTY, "2", "7.50 m² + 1 pcs"),
                            ("Ground", EMPTY, "2", "12.35 m² + 1 pcs"),
                            ("(none)", EMPTY, "1", EMPTY)]
    _h, rows, _t = bim_table(ELEMENTS, TablaBim(
        group_by="layer", columns=["material", "count"]))
    assert ("Walls", "Brick", "2") in _cells(rows)


# ---- any property, any grouping ---------------------------------------------
def test_windows_listed_per_outliner_floor_in_the_outliners_order():
    """The schedule of the issue: every window with its sizes, sill and an
    IFC property, under a heading per floor group, with subtotals."""
    tb = TablaBim(mode="list", classes=["IfcWindow"],
                  group_by=["outline:2"],
                  columns=["name", "q:Width", "q:Height",
                           "geo:above_storey",
                           "p:Pset_WindowCommon.FireRating", "count"])
    header, rows, total = bim_table(ELEMENTS, tb)
    assert header == ["Name", "Width", "Height", "Height above storey",
                      "FireRating", "Count"]
    assert [(r.kind, r.cells) for r in rows] == [
        ("heading", ("Ground floor",)),
        ("row", ("W1", "1.20 m", "1.50 m", "0.90 m", "EI30", "1")),
        ("subtotal", ("Subtotal (1)", "", "", "", "", "1")),
        ("heading", ("First floor",)),
        ("row", ("W2", "0.80 m", EMPTY, "1.10 m", EMPTY, "1")),
        ("subtotal", ("Subtotal (1)", "", "", "", "", "1")),
    ]
    assert total.cells == ("Total", "", "", "", "", "2")


def test_areas_volumes_and_lengths_add_up_sizes_show_a_range():
    els = [_el("IfcBeam", "B1", quantities={"Length": (4.0, "m"),
                                            "Width": (0.2, "m"),
                                            "GrossVolume": (0.4, "m3")}),
           _el("IfcBeam", "B2", quantities={"Length": (6.0, "m"),
                                            "Width": (0.3, "m"),
                                            "GrossVolume": (0.9, "m3")})]
    tb = TablaBim(columns=["q:Length", "q:Width", "q:GrossVolume"])
    _h, rows, total = bim_table(els, tb)
    assert _cells(rows) == [("IfcBeam", "10.00 m", "0.20 – 0.30 m",
                             "1.30 m³")]
    assert total.cells == ("Total", "10.00 m", "", "1.30 m³")


def test_column_headings_can_be_typed():
    tb = TablaBim(group_by=["outline:2"], columns=["count"],
                  headings={"outline:2": "Floor", "count": "  "})
    header, _r, _t = bim_table(ELEMENTS, tb)
    assert header == ["Floor", "Count"]
    back = Composicion.from_dict(
        Composicion(bim_tables=[tb]).to_dict()).bim_tables[0]
    assert back.headings == {"outline:2": "Floor", "count": "  "}


def test_headings_and_subtotals_can_be_switched_off():
    tb = TablaBim(mode="list", classes=["IfcWindow"],
                  group_by=["outline:2"], columns=["name", "count"],
                  subtotals=False)
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert [r.kind for r in rows] == ["heading", "row", "heading", "row"]
    tb.group_headings = False
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("W1", "1"), ("W2", "1")]   # still in floor order


def test_a_two_level_summary_writes_subtotals_per_outer_group():
    tb = TablaBim(group_by=["outline:2", "class"],
                  columns=["count", "metrado"], classes=["IfcWall",
                                                         "IfcWindow"])
    header, rows, total = bim_table(ELEMENTS, tb)
    assert header == ["Group 2", "IFC class", "Count", "Quantity"]
    assert [(r.kind, r.cells) for r in rows] == [
        ("row", ("Ground floor", "IfcWall", "1", "12.35 m²")),
        ("row", ("Ground floor", "IfcWindow", "1", "1 pcs")),
        ("subtotal", ("Ground floor", "Subtotal", "2", "12.35 m² + 1 pcs")),
        ("row", ("First floor", "IfcWall", "1", "7.50 m²")),
        ("row", ("First floor", "IfcWindow", "1", "1 pcs")),
        ("subtotal", ("First floor", "Subtotal", "2", "7.50 m² + 1 pcs")),
    ]
    assert total.cells == ("Total", "", "4", "19.85 m² + 2 pcs")


def test_a_summary_shows_the_range_of_a_height():
    tb = TablaBim(classes=["IfcWindow"], columns=["count",
                                                  "geo:above_storey"])
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert _cells(rows) == [("IfcWindow", "2", "0.90 – 1.10 m")]


def test_sorting_by_any_key_and_descending():
    tb = TablaBim(mode="list", columns=["name", "metrado"], group_by=[],
                  classes=["IfcWall"], sort_by="metrado")
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert [r.cells[0] for r in rows] == ["Wall B", "Wall A"]
    tb.sort_desc = True
    _h, rows, _t = bim_table(ELEMENTS, tb)
    assert [r.cells[0] for r in rows] == ["Wall A", "Wall B"]


def test_the_keys_offered_follow_the_model():
    keys = available_keys(ELEMENTS)
    for k in ("class", "outline", "outline:1", "outline:2", "count",
              "metrado", "geo:above_storey",
              "p:Pset_WindowCommon.FireRating", "q:Width", "q:Height"):
        assert k in keys
    assert "outline:3" not in keys


def test_group_by_ignores_repeats_bad_keys_and_a_fourth_level():
    tb = TablaBim(group_by=["class", "class", "nonsense", "layer",
                            "storey", "type"])
    assert group_keys(tb) == ["class", "layer", "storey"]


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
    tb = TablaBim(mode="list", columns=["name"], group_by=[], per_page=2,
                  page=2)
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


def test_the_outliner_groups_and_heights_are_read(qapp):
    from core.bim import tag_group
    from core.group import Group
    from core.scene import Scene
    scene = Scene()
    floor = Group(None, "Ground floor")
    col = Group(_box(0.0), "column")
    tag_group(col, "IfcColumn", "C1")
    floor.children = [col]
    scene.groups.append(floor)
    scene.version += 1
    [e] = bim_elements(scene)
    assert e["outline"] == ["Ground floor"]
    assert e["geo"]["bottom"] == pytest.approx(0.0)
    assert e["geo"]["top"] == pytest.approx(1.0)
    _h, rows, _t = bim_table([e], TablaBim(group_by=["outline:1"]))
    assert _cells(rows) == [("Ground floor", "1", "1.00 m³")]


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
    item.model.group_by = []
    item.model.columns = ["name", "metrado"]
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


def test_a_repaint_does_not_work_the_rows_out_again(qapp, monkeypatch):
    """Every paint and every size query asked for the rows: 400 times for
    one look at a table of 200 objects (Marco, 13-12: «es lento»). Once
    per reading of the model and per setting of the table now."""
    import core.bim_table as bt
    from core.scene import Scene
    from views.composer import ComposerWindow
    scene = _tagged_model(Scene(), n_columns=3)
    calls = []
    real = bt.bim_table
    monkeypatch.setattr(bt, "bim_table",
                        lambda els, tb: calls.append(1) or real(els, tb))

    class _Fake:
        _scene = staticmethod(lambda: scene)
    fake = _Fake()
    rows = ComposerWindow.bim_table_rows
    fake._bim_elements = lambda: ComposerWindow._bim_elements(fake)
    tb = TablaBim(mode="list", columns=["name", "metrado"])
    first = rows(fake, tb)
    for _ in range(5):
        assert rows(fake, tb) == first
    tb.x_mm += 30                                  # moved: same rows
    rows(fake, tb)
    assert len(calls) == 1
    tb.columns = ["name"]                          # set otherwise
    assert rows(fake, tb)[0] != first[0]
    scene.version += 1                             # the model changed
    rows(fake, tb)
    assert len(calls) == 3


def test_a_rebuild_keeps_what_is_being_typed_in_the_panel(composer,
                                                          monkeypatch):
    """#1891 (@sarayoru): the panel is filled again after every canvas
    rebuild, and the IFC classes field lost what was typed before Enter."""
    item = _table_item(composer)
    composer.canvas.clearSelection()
    item.setSelected(True)
    composer.on_selection_changed()
    field = composer.bt_classes
    field.setText("IfcCol")                       # typed, not committed yet
    monkeypatch.setattr(field, "hasFocus", lambda: True)
    composer._rebuild_canvas()
    composer.on_selection_changed()
    assert field.text() == "IfcCol"
    assert item.model.classes == []               # nothing committed yet
    monkeypatch.setattr(field, "hasFocus", lambda: False)
    composer.on_selection_changed()               # not typing: model shown
    assert field.text() == ""


def test_a_rebuild_leaves_the_column_list_where_it_was(composer):
    """#1891 (@sarayoru): the column list jumped back to its top on every
    rebuild, because it was cleared and filled again."""
    item = _table_item(composer)
    composer.canvas.clearSelection()
    item.setSelected(True)
    composer.on_selection_changed()
    lst = composer.bt_columns
    first = lst.item(lst.count() - 1)
    composer._rebuild_canvas()
    composer.on_selection_changed()
    assert lst.item(lst.count() - 1) is first     # the same rows, untouched
