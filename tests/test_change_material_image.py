# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A textured material of the model takes another image, keeping its name.

Issue #1771: there was no way to change the picture of a material already
in the model. Painting a new texture brought it in under the file's name,
and whatever looks the material up by name — attributes, formulas, a
dynamic component — lost it. Here two faces and a component wear «Brick»;
the panel's «Image ▸ Change…» (and the swatch's right-click «Change
image…») gives it another picture: every face and the component change,
the name stays, each face keeps its place, size and colour, one undo puts
it all back."""
from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QVector3D as V
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication(sys.argv[:1])

BLUE = QColor(40, 120, 220)


def _image(path, w, h, rgb):
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(*rgb))
    assert img.save(str(path))
    return path


# ---- core: the entry with another image ------------------------------------
def test_image_replaced_keeps_place_and_follows_proportions(tmp_path):
    from core.texture import image_replaced
    tex = {"path": "a.png", "sw": 1.0, "sh": 1.0, "rot": 30.0,
           "uvw": [1, 2, 3, 4]}
    out = image_replaced(tex, tmp_path / "b.png", 1.0, 0.5)
    assert out["path"] == str(tmp_path / "b.png")
    assert (out["sw"], out["sh"], out["rot"]) == (1.0, 0.5, 30.0)
    assert out["uvw"] == [1, 2, 3, 4]
    assert tex["path"] == "a.png"                     # not edited in place


def test_a_height_set_apart_from_the_image_stays(tmp_path):
    from core.texture import image_replaced
    tex = {"path": "a.png", "sw": 0.25, "sh": 0.5}    # 1:1 image, 1:2 tile
    out = image_replaced(tex, tmp_path / "b.png", 1.0, 0.5)
    assert (out["sw"], out["sh"]) == (0.25, 0.5)
    # Unknown proportions: the size is left alone.
    out = image_replaced({"path": "a.png", "sw": 1.0, "sh": 1.0},
                         tmp_path / "b.png")
    assert out["sh"] == 1.0


def test_a_tinted_entry_is_tinted_again_from_the_new_image(tmp_path,
                                                           monkeypatch):
    monkeypatch.setenv("INGETRAZO_TEXTURE_CACHE", str(tmp_path / "cache"))
    from core.texture import image_replaced, tinted_texture
    old = _image(tmp_path / "old.png", 4, 4, (180, 80, 60))
    new = _image(tmp_path / "new.png", 4, 4, (200, 200, 200))
    tex = tinted_texture({"path": str(old), "sw": 1.0, "sh": 1.0},
                         (0.2, 0.4, 0.8), 1)
    out = image_replaced(tex, new, 1.0, 1.0)
    assert out["base"] == str(new)
    assert out["path"] != str(new) and out["path"] != tex["path"]
    assert out["tint"] == tex["tint"] and out["tint_mode"] == 1


# ---- the panel, on a model ------------------------------------------------
@pytest.fixture
def scene(tmp_path, monkeypatch):
    import views.tray as tray
    from core.group import Group
    from core.mesh import Mesh
    from tools.paint import PaintTool
    from views.main_window import MainWindow
    monkeypatch.setenv("INGETRAZO_TEXTURE_CACHE", str(tmp_path / "cache"))
    saved = (PaintTool.current_texture, PaintTool.current_material,
             PaintTool.current_is_default, PaintTool.current_color,
             PaintTool.current_opacity, list(PaintTool.recent))
    monkeypatch.setattr(tray, "save_recent_materials", lambda *_a: None)
    win = MainWindow()
    win.resize(1200, 900)
    win.show()
    vp, sc = win.viewport, win.viewport.scene
    f1 = sc.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0)])
    f2 = sc.mesh.add_face([V(4, 0, 0), V(6, 0, 0), V(6, 2, 0), V(4, 2, 0)])
    m = Mesh()
    m.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0)])
    comp = Group(m, name="Tile")
    comp.xform = QMatrix4x4()
    comp.xform.translate(8, 0, 0)
    sc.groups.append(comp)
    sc.version += 1
    brick = _image(tmp_path / "brick.png", 8, 8, (180, 80, 60))
    stone = _image(tmp_path / "stone.png", 16, 8, (120, 120, 110))
    panel = win.findChild(tray.MaterialsPanel)
    vp.camera.set_view("top")
    vp.camera.fit_to(V(-1, -1, 0), V(11, 3, 0.1))
    QApplication.processEvents()
    panel._apply_texture(str(brick), 1.0, name="Brick")

    def click(p):
        w, h = vp.width(), vp.height()
        vp.camera.set_aspect(w, h)
        c = (vp.camera.projection_matrix() * vp.camera.view_matrix()).map(p)
        QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier,
                         QPoint(round((c.x() + 1) / 2 * w),
                                round((1 - c.y()) / 2 * h)))
        QApplication.processEvents()

    for p in (V(1, 1, 0), V(5, 1, 0), V(9, 1, 0)):
        click(p)
    monkeypatch.setattr(tray, "get_color", lambda *a, **k: BLUE)
    monkeypatch.setattr(tray.file_dialogs, "getOpenFileName",
                        lambda *a, **k: (str(stone), ""))
    yield win, panel, sc, (f1, f2, comp), (brick, stone)
    (PaintTool.current_texture, PaintTool.current_material,
     PaintTool.current_is_default, PaintTool.current_color,
     PaintTool.current_opacity, PaintTool.recent) = saved
    win._saved_version = sc.version
    for doc in list(win._documents):
        doc.saved_content = doc.viewport.scene.content_version
    win.close()


def _tex(worn):
    attrs = getattr(worn, "attrs", None)
    return ((attrs if attrs is not None else worn.material or {})
            .get("texture") or {})


def _mat(worn):
    attrs = getattr(worn, "attrs", None)
    return (attrs if attrs is not None else worn.material or {}).get("mat")


def test_change_reaches_every_face_and_keeps_the_name(scene):
    win, panel, sc, worn, (brick, stone) = scene
    assert [_tex(w)["path"] for w in worn] == [str(brick)] * 3
    assert not panel._image_row.isHidden()
    assert panel._image_name.text() == "brick.png"
    panel._image_row.findChild(type(panel._tint_btn)).click()
    assert [_tex(w)["path"] for w in worn] == [str(stone)] * 3
    assert [_mat(w) for w in worn] == ["Brick"] * 3
    assert set(sc.materials) >= {"Brick"} and "stone" not in sc.materials
    assert sc.materials["Brick"].texture["path"] == str(stone)
    # The 1:1 tile followed the 1:1 brick: it follows the 2:1 stone.
    assert [_tex(w)["sh"] for w in worn] == [0.5] * 3
    assert panel._image_name.text() == "stone.png"
    # The next paint is the new image too.
    from tools.paint import PaintTool
    assert PaintTool.current_texture["path"] == str(stone)
    # One step back: everything as it was.
    win.viewport.history.undo()
    assert [_tex(w)["path"] for w in worn] == [str(brick)] * 3
    assert sc.materials["Brick"].texture["path"] == str(brick)


def test_each_face_keeps_its_place_size_and_colour(scene):
    win, panel, sc, (f1, f2, comp), (_brick, stone) = scene
    sc.selection.clear()
    panel._on_pick_tint()
    panel._on_apply_texture_edit()          # «Brick» in blue everywhere
    f1.attrs["texture"] = {**f1.attrs["texture"], "uvw": [1, 2, 3, 4]}
    f2.attrs["texture"] = {**f2.attrs["texture"], "sw": 0.25, "sh": 0.5}
    tint = f1.attrs["texture"]["tint"]
    assert panel._change_image("Brick")
    assert f1.attrs["texture"]["uvw"] == [1, 2, 3, 4]
    assert (f2.attrs["texture"]["sw"], f2.attrs["texture"]["sh"]) == (0.25,
                                                                      0.5)
    for w in (f1, f2, comp):
        assert _tex(w)["base"] == str(stone)
        assert _tex(w)["tint"] == tint
    # One coloured picture for all of them, not one per face.
    assert len({_tex(w)["path"] for w in (f1, f2, comp)}) == 1


def test_right_click_offers_change_image_only_on_textured(scene,
                                                         monkeypatch):
    import PySide6.QtWidgets as qw
    from PySide6.QtWidgets import QPushButton
    win, panel, sc, _worn, _imgs = scene
    seen = []

    class Menu(qw.QMenu):
        def exec(self, *_a):         # read the entries, open nothing
            seen.append([a.text() for a in self.actions()])

    monkeypatch.setattr(qw, "QMenu", Menu)
    from core.materials import Material
    sc.materials["Paint"] = Material("Paint", color=(0.5, 0.5, 0.5))
    button = QPushButton()
    panel._swatch_menu(button, "Brick")
    panel._swatch_menu(button, "Paint", (0.5, 0.5, 0.5))
    assert "Change image…" in seen[0]
    assert "Change image…" not in seen[1]


def test_the_image_row_hides_for_a_colour(scene):
    win, panel, sc, _worn, _imgs = scene
    from tools.paint import PaintTool
    assert not panel._image_row.isHidden()
    PaintTool.current_texture = None
    PaintTool.current_color = (0.2, 0.3, 0.4)
    panel._refresh_preview()
    assert panel._image_row.isHidden()


def test_the_row_names_an_unpacked_image_by_its_own_name(scene, tmp_path):
    win, panel, sc, _worn, _imgs = scene
    unpacked = _image(tmp_path / "1f51d59819293759-brick.png", 4, 4,
                      (180, 80, 60))
    from core.materials import Material
    panel._refresh_image_row(Material(
        "Brick", texture={"path": str(unpacked), "sw": 1.0, "sh": 1.0}))
    assert panel._image_name.text() == "brick.png"


def test_not_an_image_changes_nothing(scene, tmp_path, monkeypatch):
    import views.tray as tray
    win, panel, sc, worn, (brick, _stone) = scene
    bogus = tmp_path / "notes.txt"
    bogus.write_text("hello")
    monkeypatch.setattr(tray.file_dialogs, "getOpenFileName",
                        lambda *a, **k: (str(bogus), ""))
    assert not panel._change_image("Brick")
    assert [_tex(w)["path"] for w in worn] == [str(brick)] * 3
