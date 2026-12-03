# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The eyedropper shows which material it took.

A sample brings Properties to the front with Materials unfolded, scrolled
to the sampled material's swatch, which wears a frame: among twenty greys
the colour alone does not say which one it is. Two materials of the same
colour are two swatches, or the frame would sit on the wrong name."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtGui import QImage, QVector3D
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])

from core.materials import Material                               # noqa: E402
from tools.base import ToolContext                                # noqa: E402
from tools.paint import PaintTool                                 # noqa: E402


@pytest.fixture(autouse=True)
def _reset_paint_state():
    names = ("current_color", "current_texture", "current_texture_plane",
             "current_material", "current_opacity", "current_is_default",
             "sample_armed")
    saved = {n: getattr(PaintTool, n) for n in names}
    yield
    for n, v in saved.items():
        setattr(PaintTool, n, v)


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1200, 700)
    w.show()
    # The tests share one settings file: start from Properties on screen.
    w.set_tray_shown(w.tray, True)
    _section(w)._btn.setChecked(True)
    _settle()
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def _settle():
    for _ in range(5):
        QTest.qWait(10)


def _section(w):
    from views.tray import _Section
    s = w.tray.materials.parentWidget()
    while not isinstance(s, _Section):
        s = s.parentWidget()
    return s


def _face(w, i, mat=None, **attrs):
    f = w.viewport.scene.mesh.add_face(
        [QVector3D(3 * i, 0, 0), QVector3D(3 * i + 2, 0, 0),
         QVector3D(3 * i + 2, 2, 0), QVector3D(3 * i, 2, 0)])
    if mat is not None:
        w.viewport.scene.materials[mat.name] = mat
        f.attrs.update(mat.face_attrs())
    f.attrs.update(attrs)
    w.viewport.scene.version += 1
    return f


def _greys(w, n):
    return [_face(w, i, Material("Grey %02d" % i,
                                 color=(0.5 + 0.002 * i, 0.5, 0.5)))
            for i in range(n)]


def _sample(w, face, monkeypatch):
    vp = w.viewport
    monkeypatch.setattr(vp, "pick_face_any", lambda *_a: (face, None))
    monkeypatch.setattr(vp, "_pixel_to_ray", lambda *_a: (None, None))
    PaintTool().on_click(ToolContext(viewport=vp, world=QVector3D(),
                                     screen=QPointF(0, 0),
                                     modifiers=Qt.AltModifier, snap=None))
    _settle()


def _swatches(w):
    grid = w.tray.materials._in_model_grid
    return [grid.itemAt(i).widget() for i in range(grid.count())]


def _marked(w):
    return [b.toolTip() for b in _swatches(w) if b.active]


def test_the_sampled_material_is_the_one_framed(win, monkeypatch):
    faces = _greys(win, 12)
    _sample(win, faces[7], monkeypatch)
    assert _marked(win) == ["Grey 07"]
    _sample(win, faces[3], monkeypatch)
    assert _marked(win) == ["Grey 03"]


def test_two_materials_of_one_colour_are_two_swatches(win, monkeypatch):
    blue = (0.3, 0.5, 0.7)
    _face(win, 0, Material("Paint A", color=blue))
    b = _face(win, 1, Material("Paint B", color=blue))
    _sample(win, b, monkeypatch)
    assert [s.toolTip() for s in _swatches(win)] == ["Paint A", "Paint B"]
    assert _marked(win) == ["Paint B"]


def test_two_materials_of_one_picture_are_two_swatches(
        win, monkeypatch, tmp_path):
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(Qt.red)
    path = str(tmp_path / "brick.png")
    assert img.save(path)
    for i, (name, size) in enumerate((("Brick", 1.0), ("Big brick", 2.0))):
        face = _face(win, i, Material(
            name, texture={"path": path, "sw": size, "sh": size, "rot": 0.0}))
    _sample(win, face, monkeypatch)
    assert [s.toolTip() for s in _swatches(win)] == ["Brick", "Big brick"]
    assert _marked(win) == ["Big brick"]


def test_nameless_paint_shares_the_swatch_of_its_material(win, monkeypatch):
    blue = (0.3, 0.5, 0.7)
    plain = _face(win, 0, color=blue)
    _face(win, 1, Material("Paint A", color=blue))
    _sample(win, plain, monkeypatch)
    assert [s.toolTip() for s in _swatches(win)] == ["Paint A"]
    assert _marked(win) == ["Paint A"]


def test_an_unpainted_face_frames_the_default_swatch(win, monkeypatch):
    painted = _greys(win, 2)[0]
    bare = _face(win, 5)
    panel = win.tray.materials
    _sample(win, bare, monkeypatch)
    assert panel._default_btn.active and _marked(win) == []
    _sample(win, painted, monkeypatch)
    assert not panel._default_btn.active and _marked(win) == ["Grey 00"]


def test_the_frame_follows_the_active_paint(win, monkeypatch):
    _greys(win, 3)
    panel = win.tray.materials
    panel.refresh_in_model()
    _swatches(win)[2].click()
    assert _marked(win) == ["Grey 02"]
    # One the model does not wear: no swatch is framed.
    panel._apply_color((0.9, 0.1, 0.1), name="New red")
    assert _marked(win) == []
    # …until it is painted and the list is made again.
    _face(win, 4, PaintTool.current_material)
    panel.refresh_in_model()
    assert _marked(win) == ["New red"]


def test_the_frame_is_drawn(win):
    _greys(win, 2)
    win.tray.materials.refresh_in_model()
    b = _swatches(win)[0]
    before = b.grab().toImage()
    b.set_active(not b.active)
    assert b.grab().toImage() != before


def test_properties_comes_to_the_front(win, monkeypatch):
    face = _greys(win, 2)[1]
    win._show_tray(win.layers_dock)
    _settle()
    assert not win._tray_in_front(win.tray)
    _sample(win, face, monkeypatch)
    assert win._tray_in_front(win.tray)
    assert not win.tray_is_temporary(win.tray)


def test_a_closed_properties_opens_for_a_while(win, monkeypatch):
    face = _greys(win, 2)[1]
    win.set_tray_shown(win.tray, False)
    _settle()
    _sample(win, face, monkeypatch)
    assert win._tray_in_front(win.tray)
    assert win.tray_is_temporary(win.tray)
    assert _marked(win) == ["Grey 01"]
    win._show_tray(win.layers_dock)
    _settle()
    assert win.tray.isHidden()


def test_a_folded_sidebar_unfolds_and_keeps_its_tabs(win, monkeypatch):
    face = _greys(win, 2)[1]
    win._act_sidebar.setChecked(False)
    _settle()
    assert win.tray.isHidden()
    _sample(win, face, monkeypatch)
    assert win._act_sidebar.isChecked()
    assert win._tray_in_front(win.tray)
    assert not win.tray_is_temporary(win.tray)


def test_a_clean_screen_stays_clean(win, monkeypatch):
    face = _greys(win, 2)[1]
    win._act_clean_screen.setChecked(True)
    _settle()
    _sample(win, face, monkeypatch)
    assert PaintTool.current_material.name == "Grey 01"
    assert win.tray.isHidden()
    win._act_clean_screen.setChecked(False)
    _settle()


def test_a_folded_section_opens_without_being_remembered(win, monkeypatch):
    face = _greys(win, 2)[1]
    section = _section(win)
    section._btn.setChecked(False)
    try:
        _sample(win, face, monkeypatch)
        assert win.tray.materials.isVisible()
        assert str(QSettings().value(section._key)) == "1"
    finally:
        section._btn.setChecked(False)
        section._btn.setChecked(True)


def test_the_list_scrolls_to_the_swatch(win, monkeypatch):
    faces = _greys(win, 150)
    panel = win.tray.materials
    _sample(win, faces[-1], monkeypatch)
    last = _swatches(win)[-1]
    assert last.active
    assert last.visibleRegion().boundingRect() == last.rect()
    bar = win.tray.widget().verticalScrollBar()
    at = bar.value()
    assert at > 0
    # In sight already: the list does not move.
    _sample(win, faces[-2], monkeypatch)
    assert bar.value() == at
    # And back up to the first one.
    _sample(win, faces[0], monkeypatch)
    first = _swatches(win)[0]
    assert first.visibleRegion().boundingRect() == first.rect()
    assert panel._preview.pixmap() is not None


def test_an_edge_sample_shows_its_material_too(win, monkeypatch):
    mat = Material("Steel", color=(0.2, 0.3, 0.4))
    face = _face(win, 0, mat)
    edge = next(iter(win.viewport.scene.mesh.edges))
    edge.material = dict(mat.face_attrs())
    win.viewport.scene.version += 1
    win._show_tray(win.layers_dock)
    _settle()
    monkeypatch.setattr(PaintTool, "_edge_under",
                        staticmethod(lambda _ctx: edge))
    _sample(win, face, monkeypatch)
    assert win._tray_in_front(win.tray)
    assert _marked(win) == ["Steel"]
