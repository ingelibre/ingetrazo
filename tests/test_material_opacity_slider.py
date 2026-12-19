# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An Opacity slider under Materials ▸ Edit texture (#1326): «a quick way to
assign transparency to a material». A colour had it hidden in the colour
picker's alpha; a texture had none. «Material for the render» (#1807) has
a Transparency for the render only (glass that refracts): this one is the
material's own opacity, the one the view, the exports and the render share.

Two faces and a component are painted with a texture by the Paint tool's
clicks; the slider makes all of them see-through in one undo step, each
face keeping its own placement."""
from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QMatrix4x4, QVector3D as V
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication(sys.argv[:1])


@pytest.fixture
def scene(tmp_path, monkeypatch):
    import views.tray as tray
    from core.group import Group
    from core.mesh import Mesh
    from tools.paint import PaintTool
    from views.main_window import MainWindow
    saved = (PaintTool.current_texture, PaintTool.current_material,
             PaintTool.current_is_default, PaintTool.current_color,
             PaintTool.current_opacity, list(PaintTool.recent),
             PaintTool.sample_armed, PaintTool.current_texture_plane)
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
    image = tmp_path / "brick.png"
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor(180, 80, 60))
    img.save(str(image))
    panel = win.findChild(tray.MaterialsPanel)
    vp.camera.set_view("top")
    vp.camera.fit_to(V(-1, -1, 0), V(11, 3, 0.1))
    QApplication.processEvents()
    # An Alt tap in an earlier file can leave the shared pipette armed (a
    # MainWindow it left alive in Paint took the tap). The clicks below
    # must paint, not sample — disarm it whatever the previous test did.
    PaintTool.sample_armed = False
    panel._apply_texture(str(image), 1.0, name="Brick")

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
    yield win, panel, sc, (f1, f2, comp)
    (PaintTool.current_texture, PaintTool.current_material,
     PaintTool.current_is_default, PaintTool.current_color,
     PaintTool.current_opacity, PaintTool.recent,
     PaintTool.sample_armed, PaintTool.current_texture_plane) = saved
    win._saved_version = sc.version
    for doc in list(win._documents):
        doc.saved_content = doc.viewport.scene.content_version
    win.close()


def _opacity(worn):
    attrs = getattr(worn, "attrs", None)
    return (attrs if attrs is not None else worn.material or {}).get(
        "opacity")


def test_the_slider_makes_a_texture_see_through_everywhere(scene):
    win, panel, sc, faces = scene
    f1, f2, comp = faces
    assert comp.material.get("mat") == "Brick"     # painted whole
    f1.attrs["texture"] = {**f1.attrs["texture"], "uvw": [1, 2, 3, 4]}
    slider = panel._opacity_slider
    assert slider.value() == 100 and slider.isEnabled()
    slider.setValue(40)                            # the keyboard: applied
    assert [_opacity(f) for f in faces] == [pytest.approx(0.4)] * 3
    assert sc.materials["Brick"].opacity == pytest.approx(0.4)
    assert f1.attrs["texture"]["uvw"] == [1, 2, 3, 4]   # its own place
    assert panel._opacity_label.text() == "40 %"
    # One step back puts the whole model back.
    win.viewport.history.undo()
    assert [_opacity(f) for f in faces] == [None] * 3
    assert sc.materials["Brick"].opacity is None
    win.viewport.history.redo()
    assert [_opacity(f) for f in faces] == [pytest.approx(0.4)] * 3


def test_back_to_opaque_says_nothing_about_opacity(scene):
    """An opaque material is saved as before: no opacity key."""
    _win, panel, sc, faces = scene
    panel._opacity_slider.setValue(50)
    panel._opacity_slider.setValue(100)
    assert [_opacity(f) for f in faces] == [None] * 3
    assert "opacity" not in sc.materials["Brick"].to_dict()


def test_the_slider_shows_the_active_materials_opacity(scene):
    _win, panel, sc, _faces = scene
    from core.history import SetMaterialOpacityCommand
    panel._window.viewport.history.execute(
        SetMaterialOpacityCommand("Brick", 0.25))
    panel._restamped("Brick", sc.materials["Brick"])
    assert panel._opacity_slider.value() == 25


def test_a_colour_not_yet_in_the_model_is_painted_see_through(scene):
    _win, panel, _sc, _faces = scene
    from tools.paint import PaintTool
    panel._apply_color((0.2, 0.4, 0.8), name="Glass blue")
    panel._opacity_slider.setValue(30)
    assert PaintTool.current_opacity == pytest.approx(0.3)
    assert PaintTool.current_material.opacity == pytest.approx(0.3)


def test_the_default_material_has_no_opacity(scene):
    _win, panel, _sc, _faces = scene
    panel._apply_default()
    assert not panel._opacity_slider.isEnabled()
