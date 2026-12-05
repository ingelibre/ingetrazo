# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Save the selection as an ``.igz`` of its own (#483): File ▸ Export ▸
IngeTrazo (.igz), selection only and the right click's Save Selection as .igz.
Every model and file here is generated in ``tmp_path``."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QMatrix4x4, QVector3D
from PySide6.QtWidgets import QApplication, QMenu

from core import user_library as lib


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _box_mesh(size=(2.0, 1.0, 3.0), at=(0.0, 0.0, 0.0), mat=None,
              layer=None):
    from core.mesh import Mesh
    m = Mesh()
    sx, sy, sz = size
    ox, oy, oz = at
    c = [V(ox + dx * sx, oy + dy * sy, oz + dz * sz)
         for dz in (0, 1) for dy in (0, 1) for dx in (0, 1)]
    for q in [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3),
              (0, 4, 6, 2), (1, 3, 7, 5)]:
        f = m.add_face([c[i] for i in q])
        if mat:
            f.attrs["mat"] = mat
        if layer:
            f.attrs["layer"] = layer
    return m


def _component(name, at, **kw):
    from core.group import Group
    g = Group(_box_mesh(**kw), name=name)
    g.xform = QMatrix4x4()
    g.xform.translate(*at)
    g.component = True
    return g


def _classic_group(name, at, **kw):
    """An ordinary group whose geometry sits in world coordinates."""
    from core.group import Group
    return Group(_box_mesh(at=at, **kw), name=name)


def _scene(*groups):
    from core.layers import Layer
    from core.materials import Material
    from core.scene import Scene
    s = Scene()
    s.groups.extend(groups)
    for n, rgb in (("Madera", (0.6, 0.4, 0.2)), ("Sin usar", (0.1, 0.1, 0.1))):
        s.materials[n] = Material(name=n, color=rgb)
    s.layers.append(Layer("Mobiliario"))
    s.layers.append(Layer("Otra capa"))
    return s


def _load(path):
    from core.scene import Scene
    from formats import igz
    doc = Scene()
    igz.load_into(doc, path)
    return doc


def _lowest_corner(doc):
    import numpy as np
    from core.group import placement_points
    arrays = [placement_points(g) for g in doc.groups]
    pts = [[p.x(), p.y(), p.z()] for e in doc.mesh.edges for p in (e.a, e.b)]
    if pts:
        arrays.append(np.asarray(pts))
    return np.concatenate([a for a in arrays if len(a)]).min(axis=0)


# ---- the document a selection becomes -------------------------------------
def test_one_component_keeps_its_own_axes(tmp_path):
    comp = _component("Mesa", at=(40.0, -3.0, 2.0), mat="Madera")
    scene = _scene(comp)
    path = lib.save_selection({comp}, scene, tmp_path / "Mesa")
    assert path == tmp_path / "Mesa.igz" and path.exists()
    back = lib.load_component(path)
    assert back.name == "Mesa" and back.is_component()
    assert back.xform == QMatrix4x4()            # not at (40, -3, 2)
    assert set(_load(path).materials) == {"Madera"}


def test_one_component_keeps_the_paint_and_layer_of_its_copy(tmp_path):
    # The casa de pruebas' chairs: wood painted on the copy, not on the
    # faces, and the copy on the Mobiliario layer. A library file leaves
    # both out (they belong to that copy); a saved selection keeps them.
    comp = _component("Silla", at=(4.0, 1.0, 0.0))
    comp.material = {"mat": "Madera", "color": [0.6, 0.4, 0.2]}
    comp.layer = "Mobiliario"
    scene = _scene(comp)
    doc = _load(lib.save_selection({comp}, scene, tmp_path / "Silla"))
    assert set(doc.materials) == {"Madera"}
    assert "Mobiliario" in {ly.name for ly in doc.layers}
    (saved,) = doc.groups
    assert saved.material["mat"] == "Madera" and saved.layer == "Mobiliario"
    # The library still saves the bare definition, as before.
    lib_doc = _load(lib.save_component(comp, scene, tmp_path / "lib"))
    assert lib_doc.groups[0].material is None and not lib_doc.materials


def test_a_group_is_saved_with_its_lower_corner_at_the_origin(tmp_path):
    g = _classic_group("Sofá", at=(12.0, 7.0, 0.5), mat="Madera",
                       layer="Mobiliario")
    scene = _scene(g)
    before = [QVector3D(p) for f in g.mesh.faces for p in f.vertices]
    path = lib.save_selection({g}, scene, tmp_path / "Sofá.igz")
    doc = _load(path)
    assert len(doc.groups) == 1 and doc.groups[0].name == "Sofá"
    assert list(_lowest_corner(doc)) == pytest.approx([0.0, 0.0, 0.0])
    # Only the material and layer it wears go with it.
    assert set(doc.materials) == {"Madera"}
    names = {ly.name for ly in doc.layers}
    assert "Mobiliario" in names and "Otra capa" not in names
    # The open model did not move.
    assert [QVector3D(p) for f in g.mesh.faces for p in f.vertices] == before


def test_several_objects_and_loose_geometry_go_together(tmp_path):
    a = _component("Silla", at=(10.0, 10.0, 0.0), size=(0.5, 0.5, 1.0))
    b = _classic_group("Mesa", at=(11.0, 10.0, 0.0))
    scene = _scene(a, b)
    rug = scene.mesh.add_face([V(9, 9, 0), V(13, 9, 0), V(13, 12, 0),
                               V(9, 12, 0)])
    rug.attrs["mat"] = "Madera"
    loose = scene.mesh.add_edge(V(9, 8, 0), V(13, 8, 0))   # lowest y: 8
    path = lib.save_selection({a, b, rug, loose}, scene,
                              tmp_path / "Comedor.igz")
    doc = _load(path)
    assert sorted(g.name for g in doc.groups) == ["Mesa", "Silla"]
    assert len(doc.mesh.faces) == 1
    assert set(doc.materials) == {"Madera"}
    lo = _lowest_corner(doc)
    assert list(lo) == pytest.approx([0.0, 0.0, 0.0])
    # The edge kept its distance to the rug: 1 m in front of it.
    ys = sorted({round(p.y(), 6) for e in doc.mesh.edges for p in (e.a, e.b)})
    assert ys[0] == pytest.approx(0.0) and 1.0 in ys

    # Imported back, the whole file is ONE component, as File ▸ Import does.
    from core.insert import import_document_as_component
    from core.scene import Scene
    comp = import_document_as_component(Scene(), doc, path.stem)
    assert comp is not None and comp.name == "Comedor"


def test_two_different_components_are_not_saved_as_one(tmp_path):
    a = _component("Silla", at=(5.0, 0.0, 0.0))
    b = _component("Mesa", at=(8.0, 0.0, 0.0))
    assert lib.selection_component({a, b}) is None
    doc = _load(lib.save_selection({a, b}, _scene(a, b), tmp_path / "x"))
    assert sorted(g.name for g in doc.groups) == ["Mesa", "Silla"]


def test_nothing_selected_writes_nothing(tmp_path):
    with pytest.raises(ValueError):
        lib.save_selection(set(), _scene(), tmp_path / "vacío.igz")
    assert not (tmp_path / "vacío.igz").exists()


# ---- in the window --------------------------------------------------------
class _MenuNotModal(QMenu):
    shown: list = []

    def exec(self, *args, **kwargs):        # noqa: A003 - Qt's name
        _MenuNotModal.shown.append(self)
        return None


@pytest.fixture
def window():
    QApplication.instance() or QApplication([])
    from views.main_window import MainWindow
    win = MainWindow()
    yield win
    win._saved_version = win.viewport.scene.version
    win.close()


def _context_texts(window, monkeypatch):
    import views.main_window as mw
    _MenuNotModal.shown.clear()
    monkeypatch.setattr(mw, "QMenu", _MenuNotModal)
    window.show_viewport_context_menu(QPoint(0, 0))
    return [a.text() for a in _MenuNotModal.shown[0].actions()]


def test_the_export_entry_is_greyed_without_a_selection(window):
    act = window._export_selection_action
    menu = next(m for m in window.findChildren(QMenu)
                if act in m.actions())
    menu.aboutToShow.emit()
    assert not act.isEnabled()
    g = _classic_group("Mesa", at=(3.0, 3.0, 0.0))
    window.viewport.scene.groups.append(g)
    window.viewport.scene.selection = {g}
    menu.aboutToShow.emit()
    assert act.isEnabled()


def test_the_right_click_saves_any_selection(window, monkeypatch, tmp_path):
    scene = window.viewport.scene
    face = scene.mesh.add_face([V(4, 4, 0), V(6, 4, 0), V(6, 5, 0),
                                V(4, 5, 0)])
    window.viewport.notify_scene_changed()
    scene.selection = {face}
    assert "Save Selection as .igz…" in _context_texts(window, monkeypatch)

    import views.main_window as mw
    target = tmp_path / "Encimera.igz"
    asked = {}

    def fake_dialog(_parent, _title, suggested, _filter):
        asked["name"] = suggested
        return str(target), ""

    monkeypatch.setattr(mw.file_dialogs, "getSaveFileName", fake_dialog)
    window._on_save_selection()
    assert asked["name"] == "Selection.igz"
    doc = _load(target)
    assert len(doc.mesh.faces) == 1
    assert list(_lowest_corner(doc)) == pytest.approx([0.0, 0.0, 0.0])


def test_one_component_suggests_its_own_name(window, monkeypatch, tmp_path):
    comp = _component("Lámpara", at=(2.0, 2.0, 0.0))
    window.viewport.scene.groups.append(comp)
    window.viewport.scene.selection = {comp}
    import views.main_window as mw
    asked = {}

    def fake_dialog(_parent, _title, suggested, _filter):
        asked["name"] = suggested
        return "", ""                         # cancelled

    monkeypatch.setattr(mw.file_dialogs, "getSaveFileName", fake_dialog)
    window._on_save_selection()
    assert asked["name"] == "Lámpara.igz"
    assert not list(tmp_path.iterdir())       # nothing written
    # With a document open, the dialog starts beside it.
    window._current_path = tmp_path / "Casa.igz"
    window._on_save_selection()
    assert asked["name"] == str(tmp_path / "Lámpara.igz")


# ---- the picture the file manager shows ------------------------------------
class _Viewport:
    """The parts of the GL viewport the picture uses; it records what the
    model and the camera are like at the moment it renders."""

    def __init__(self, scene):
        from core.camera import OrbitCamera
        self.scene = scene
        self.camera = OrbitCamera()
        self.camera.aspect = 16 / 9
        self.seen = []

    def render_image(self, w, h, overlays=True, **_kw):
        from PySide6.QtGui import QColor, QImage
        from core.guide import Guide
        s = self.scene
        self.seen.append({
            "size": (w, h), "overlays": overlays,
            "aspect": self.camera.aspect,
            "target": QVector3D(self.camera.target),
            "selection": set(s.selection),
            "axes": getattr(s, "show_axes", True),
            "guides": [g for g in s.guides if s.entity_visible(g)],
            "others": [g.name for g in s.groups if not g.hidden],
        })
        img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        img.fill(QColor("#468"))
        return img

    def update(self):
        pass


def test_the_saved_file_carries_a_picture_of_the_selection_alone(tmp_path):
    from core.guide import Guide
    from formats import igz
    from views import document_thumbnail
    silla = _component("Silla", at=(30.0, 20.0, 0.0))
    mesa = _classic_group("Mesa", at=(0.0, 0.0, 0.0))
    scene = _scene(silla, mesa)
    scene.guides.append(Guide(V(0, 0, 0), V(1, 0, 0)))
    scene.selection = {silla}
    vp = _Viewport(scene)
    keep_target = QVector3D(vp.camera.target)

    png = document_thumbnail.for_selection(vp)
    assert png and png.startswith(b"\x89PNG")
    shot = vp.seen[-1]
    assert shot["size"] == (document_thumbnail.SIZE,) * 2
    assert shot["overlays"] is False and shot["axes"] is False
    assert shot["aspect"] == pytest.approx(1.0)
    assert shot["selection"] == set()          # no highlight in the picture
    assert shot["guides"] == []                # nor this model's guides
    assert shot["others"] == ["Silla"]         # the table is not in it
    assert shot["target"] != keep_target       # framed on the chair
    # Everything is back as it was.
    assert scene.selection == {silla} and not mesa.hidden
    assert vp.camera.aspect == pytest.approx(16 / 9)
    assert vp.camera.target == keep_target
    assert [g for g in scene.guides if scene.entity_visible(g)]

    path = lib.save_selection({silla}, scene, tmp_path / "Silla",
                              thumbnail=png)
    assert igz.read_thumbnail(path) == png


def test_no_picture_when_it_is_off(monkeypatch):
    from core import general_settings
    from views import document_thumbnail
    monkeypatch.setattr(general_settings, "value",
                        lambda name, default=None, settings=None:
                        "0" if name == document_thumbnail.SETTING
                        else default)
    silla = _component("Silla", at=(3.0, 2.0, 0.0))
    scene = _scene(silla)
    scene.selection = {silla}
    vp = _Viewport(scene)
    assert document_thumbnail.for_selection(vp) is None
    assert not vp.seen
