# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The pictures of a BIM table (discussion #1891): one object of the model
drawn alone — square to its own front in whatever wall it stands, without
the model around it — and the table with one object per column."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402

from core import object_picture  # noqa: E402
from core.bim import tag_group  # noqa: E402
from core.bim_table import (PICTURE_KEYS, available_keys,  # noqa: E402
                            bim_elements, bim_table, bim_table_slice,
                            group_keys, table_columns, valid_key)
from core.composition import Composicion, TablaBim  # noqa: E402
from core.group import Group  # noqa: E402
from core.object_picture import common_scale, draw  # noqa: E402
from core.scene import Scene  # noqa: E402

WOOD = (0.8, 0.6, 0.4)


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _box(x0, y0, z0, x1, y1, z1, color=None, turn=0.0):
    """A box, its corners turned ``turn`` degrees about Z (geometry drawn
    in place, with no matrix)."""
    g = Group()
    m = QMatrix4x4()
    m.rotate(turn, 0, 0, 1)
    p = [m.map(V(*c)) for c in (
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))]
    for q in ([0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5],
              [2, 3, 7, 6], [3, 0, 4, 7]):
        f = g.mesh.add_face([p[i] for i in q])
        if color:
            f.attrs["color"] = color
    return g


def _matrix(deg=0.0, x=0.0, y=0.0, z=0.0):
    m = QMatrix4x4()
    m.translate(x, y, z)
    m.rotate(deg, 0, 0, 1)
    return m


def _door(name="D1", w=0.9, h=2.05, deg=0.0, x=0.0):
    """A leaf with a handle at its right, on its front (−Y) side only."""
    g = Group(None, "door")
    g.children = [_box(0, 0, 0, w, 0.05, h, WOOD),
                  _box(w - 0.2, -0.05, 1.0, w - 0.05, 0.0, 1.03,
                       (0.1, 0.1, 0.1))]
    g.xform = _matrix(deg, x)
    tag_group(g, "IfcDoor", name)
    return g


def _element(*groups, name=None):
    scene = Scene()
    scene.groups.extend(groups)
    els = bim_elements(scene)
    return next(e for e in els if name in (None, e["name"]))


def _same(a, b):
    return (a.w == pytest.approx(b.w, abs=1e-4)
            and a.h == pytest.approx(b.h, abs=1e-4)
            and len(a.lines) == len(b.lines) and len(a.fills) == len(b.fills))


# ---- one object, alone ----------------------------------------------------------
@pytest.mark.parametrize("deg", [0, 30, 90, 215])
def test_a_door_in_any_wall_shows_its_true_width_and_its_own_side(qapp, deg):
    pic = draw(_element(_door(deg=deg))["source"], "front")
    assert (pic.w, pic.h) == (pytest.approx(0.9, abs=1e-3),
                              pytest.approx(2.05, abs=1e-3))
    # the handle: at the right, seen from the front whatever way it stands
    handle = [r for rs, rgb, _o in pic.fills for r in rs if rgb[0] < 0.2]
    assert handle and min(r[:, 0].min() for r in handle) > 0.6
    # flat views keep the material's own colour, whatever the light
    assert any(rgb == pytest.approx(WOOD, abs=0.01)
               for _r, rgb, _o in pic.fills)


def test_a_door_drawn_in_place_in_a_turned_wall_is_seen_square(qapp):
    g = _box(0, 0, 0, 0.9, 0.05, 2.0, turn=40.0)
    tag_group(g, "IfcDoor", "D1")
    assert draw(_element(g)["source"], "front").w == pytest.approx(
        0.9, abs=1e-3)


def test_the_other_side_hides_the_handle(qapp):
    pic = draw(_element(_door())["source"], "front", flip=True)
    assert not any(rgb[0] < 0.2 for _r, rgb, _o in pic.fills)


def test_plan_front_and_axonometric_are_different_views(qapp):
    src = _element(_door())["source"]
    plan, front, axo = (draw(src, v) for v in object_picture.VIEWS)
    assert plan.h == pytest.approx(0.1, abs=1e-3)      # leaf and handle
    assert front.h == pytest.approx(2.05, abs=1e-3)
    assert axo.w < front.w and axo.h > front.h
    for p in (plan, front, axo):
        xy = p.lines.reshape(-1, 2)
        assert xy.min() >= -1e-9
        assert (xy.max(axis=0) <= np.array([p.w, p.h]) + 1e-9).all()


def test_the_model_around_it_never_shows(qapp):
    alone = draw(_element(_door())["source"], "front")
    scene = Scene()
    wall = _box(-1, -1, 0, 3, -0.5, 3)            # right in front of it
    scene.groups += [wall, _door(), _door("D2", x=0.5)]
    e = next(e for e in bim_elements(scene) if e["name"] == "D1")
    assert _same(draw(e["source"], "front"), alone)
    door = scene.groups[1]
    door.hidden = True                           # hidden in the open scene
    assert _same(draw(e["source"], "front"), alone)
    assert door.hidden and door.xform is not None


def test_a_part_hidden_inside_the_object_stays_hidden(qapp):
    door = _door()
    door.children[1].hidden = True
    pic = draw(_element(door)["source"], "front")
    assert not any(rgb[0] < 0.2 for _r, rgb, _o in pic.fills)


def test_an_object_inside_moved_groups_is_drawn_where_it_stands(qapp):
    outer = Group(None, "floor")
    outer.xform = _matrix(90, 5, 5, 3)
    outer.children = [_door(deg=15)]
    e = _element(outer)
    assert draw(e["source"], "front").w == pytest.approx(0.9, abs=1e-3)
    _h, rows, _t = bim_table([e], TablaBim(mode="list", group_by=[],
                                           columns=["name", "size"]))
    assert rows[0].cells == ("D1", "0.90 × 2.05 m")


def test_tagged_faces_are_drawn_too(qapp):
    scene = Scene()
    for f in _box(0, 0, 0, 1, 0.1, 2).mesh.faces:
        nf = scene.loose_mesh.add_face(list(f.vertices))
        nf.attrs["ifc"] = {"class": "IfcDoor", "name": "L", "id": 1}
    [e] = bim_elements(scene)
    pic = draw(e["source"], "front")
    assert (pic.w, pic.h) == (pytest.approx(1.0), pytest.approx(2.0))


def test_a_heavy_object_keeps_its_lines_and_a_huge_one_is_left_out(
        qapp, monkeypatch):
    src = _element(_door())["source"]
    monkeypatch.setattr(object_picture, "MAX_FILL_FACES", 5)
    pic = draw(src, "front")
    assert len(pic.lines) and not pic.fills
    monkeypatch.setattr(object_picture, "MAX_FACES", 5)
    assert draw(src, "front") is None


def test_one_scale_fits_them_all(qapp):
    big, small = (draw(_element(_door(w=w))["source"], "front")
                  for w in (1.1, 0.6))
    k = common_scale([big, small, None], 40.0, 30.0)
    assert k == pytest.approx(30.0 / 2.05, rel=1e-3)
    assert common_scale([], 40.0, 30.0) == 0.0


# ---- in the table -----------------------------------------------------------------
def test_pictures_are_columns_and_nothing_else(qapp):
    assert not any(valid_key(k) for k in PICTURE_KEYS)
    els = [_element(_door())]
    assert not set(PICTURE_KEYS) & set(available_keys(els))
    tb = TablaBim(mode="list", group_by=["pic:plan"], sort_by="pic:front",
                  columns=["pic:front", "count"])
    assert group_keys(tb) == []
    # a list row still needs its object's name
    assert table_columns(tb) == ["name", "pic:front", "count"]
    _h, rows, _t = bim_table(els, tb)
    assert rows[0].cells == ("D1", "", "1")
    assert rows[0].source is els[0]["source"]


def test_the_head_height_and_the_overall_size(qapp):
    from core.bim_table import value_of
    scene = Scene()
    scene.ifc_project = {"spatial": {"storeys": [
        {"id": "s1", "name": "First", "elevation": 3.0}]}}
    door = _door(deg=30)
    door.xform = _matrix(30, 0, 0, 3.1)
    door.ifc["delivery"] = {"storey_id": "s1"}
    scene.groups.append(door)
    [e] = bim_elements(scene)
    assert value_of(e, "geo:top_above_storey")[0] == pytest.approx(2.15)
    assert [value_of(e, f"geo:{k}")[0] for k in (
        "width", "depth", "height")] == pytest.approx([0.9, 0.1, 2.05],
                                                      abs=1e-3)


def test_one_object_per_column_has_no_headings_and_pages_by_object(qapp):
    scene = Scene()
    scene.groups += [_door(f"D{i}", x=2.0 * i) for i in range(5)]
    tb = TablaBim(mode="list", orientation="columns", group_by=["class"],
                  columns=["name", "size", "pic:front"], per_page=2, page=3,
                  picture_mm=30.0)
    _h, rows, _t = bim_table(bim_elements(scene), tb)
    assert [r.kind for r in rows] == ["row"] * 5
    shown, page, pages = bim_table_slice(rows, tb)
    assert (len(shown), page, pages) == (1, 3, 3)
    # its rows are the properties: as tall with one object as with two
    assert tb.height_mm(1, 1) == tb.height_mm(2, 2) == pytest.approx(
        2 * tb.PAD_MM + tb.title_mm() + 2 * tb.row_mm() + 30.0)


def test_rows_with_pictures_are_taller(qapp):
    tb = TablaBim(mode="list", columns=["name", "pic:plan"], picture_mm=30.0)
    flat = TablaBim(mode="list", columns=["name", "type"])
    assert tb.height_mm(3, 2) - flat.height_mm(3) == pytest.approx(
        2 * (30.0 - tb.row_mm()))


def test_an_older_file_reads_with_one_object_per_row():
    d = Composicion(bim_tables=[TablaBim()]).to_dict()
    for k in ("orientation", "picture_mm", "picture_same_scale",
              "picture_colour", "picture_flip"):
        del d["bim_tables"][0][k]
    assert Composicion.from_dict(d).bim_tables[0] == TablaBim()


# ---- in the composer ----------------------------------------------------------------
@pytest.fixture
def composer(monkeypatch, tmp_path, qapp):
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    monkeypatch.setattr(ComposerWindow, "render_frame", lambda self, f: None)
    monkeypatch.setattr(ComposerWindow, "templates_dir",
                        staticmethod(lambda: tmp_path))
    win = MainWindow()
    scene = win.viewport.scene
    scene.groups += [_door("D1"), _door("D2", w=0.6, x=3.0)]
    scene.version += 1
    sheet = Composicion(name="Schedules")
    sheet.bim_tables.append(TablaBim(
        x_mm=20, y_mm=20, mode="list", group_by=[], show_total=False,
        orientation="columns", columns=["name", "pic:front"]))
    scene.compositions = [sheet]
    comp = ComposerWindow(win)
    comp.comp = sheet
    comp._rebuild_canvas()
    yield comp
    comp.close()
    win._saved_version = scene.version
    win.close()


def _wood_pixels(comp, small=None):
    """How many pixels of the sheet, as it prints, wear the doors' wood."""
    from PySide6.QtGui import QColor, QImage, QPainter
    img = QImage(900, 500, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.scale(4, 4)
    comp._paint_sheet(p, comp.comp, small)
    p.end()
    want = QColor.fromRgbF(*WOOD)
    return sum(1 for y in range(0, 500, 2) for x in range(0, 900, 2)
               if abs(img.pixelColor(x, y).red() - want.red()) < 4
               and abs(img.pixelColor(x, y).blue() - want.blue()) < 4)


@pytest.mark.parametrize("orientation", ["rows", "columns"])
def test_the_print_waits_for_the_pictures(composer, orientation):
    composer.comp.bim_tables[0].orientation = orientation
    assert _wood_pixels(composer, small={}) == 0     # a page's small picture
    assert _wood_pixels(composer) > 50


def test_the_canvas_draws_them_in_turns(composer, qapp):
    tb = composer.comp.bim_tables[0]
    sources = [r.source for r in composer.bim_table_rows(tb)[1]]
    later = composer.bim_pictures(tb)
    assert [later(s, "front") for s in sources] == [None, None]
    for _ in range(50):
        qapp.processEvents()
        if all(later(s, "front") for s in sources):
            break
    assert [round(later(s, "front").w, 2) for s in sources] == [0.9, 0.6]


def test_an_edit_draws_again_only_what_changed(composer, monkeypatch):
    drawn = []
    real = object_picture.draw
    monkeypatch.setattr(object_picture, "draw", lambda src, *a: (
        drawn.append(src.group.ifc["name"]), real(src, *a))[1])
    tb, scene = composer.comp.bim_tables[0], composer._scene()

    def all_now():
        now = composer.bim_pictures(tb, "now")
        return [now(r.source, "front") for r in composer.bim_table_rows(tb)[1]]
    all_now()
    all_now()
    assert drawn == ["D1", "D2"]
    from core.history import SetFaceColorCommand
    SetFaceColorCommand(scene.groups[-1].children[0].mesh.faces,
                        (0.1, 0.2, 0.9)).do(scene)
    pics = all_now()
    assert drawn == ["D1", "D2", "D2"]
    assert any(rgb[2] > 0.8 for _r, rgb, _o in pics[1].fills)


def test_the_panel_turns_the_table_and_undo_restores_it(composer):
    from PySide6.QtCore import Qt
    from views.composer import BimTableCanvasItem
    item = next(i for i in composer.canvas.items()
                if isinstance(i, BimTableCanvasItem))
    composer.canvas.clearSelection()
    item.setSelected(True)
    composer.on_selection_changed()
    offered = [composer.bt_columns.item(i).data(Qt.UserRole)
               for i in range(composer.bt_columns.count())]
    assert set(PICTURE_KEYS) <= set(offered)
    assert len(offered) == len(set(offered))
    assert composer.bt_sort.findData("pic:front") < 0
    assert not composer.bt_headings.isEnabled()
    assert composer.bt_pic_height.isEnabled()
    composer.bt_orientation.setCurrentIndex(
        composer.bt_orientation.findData("rows"))
    assert item.model.orientation == "rows"
    assert item.model.columns == ["name", "pic:front"]
    assert composer.bt_headings.isEnabled()
    composer.history.undo()
    assert item.model.orientation == "columns"
