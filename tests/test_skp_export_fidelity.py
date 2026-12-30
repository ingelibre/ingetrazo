# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A .skp round-trip (import, export to .skp 2017, read again) keeps what
the original showed — the 0.6.5 Windows round found it did not:

* a tag switched off came back switched on, and whatever sat on it was
  dropped from the export;
* the dimensions on a hidden «COTAS» tag came in on the default layer, so
  they showed, and went back out visible at the root;
* a dimension standing off sideways (along Z for a horizontal segment) went
  out with offset 0, drawn on top of what it measures;
* the texts a component carries were never imported;
* one soft edge softened every edge of its face, and a hidden edge next to
  a soft one came out soft;
* a metric model opened in inches.

Each test exports and reads the file back (openskp, and our own importer).
"""
from __future__ import annotations

import pytest
from PySide6.QtGui import QVector3D

from core.dimension import Dimension
from core.history import History
from core.layers import Layer, assign_layer
from core.scene import Scene
from core.textlabel import TextLabel
from formats import skp as skp_format
from formats import skp_out
import tests.test_fuzz_engine as F

_M_TO_IN = 39.37007874


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _cube(scene):
    hist = History(scene)
    loop = [V(0, 0), V(4, 0), V(4, 4), V(0, 4)]
    F._draw_rect(scene, hist, [QVector3D(p) for p in loop], [])
    f = scene.mesh.faces[0]
    F._push(scene, hist, f, 3.0 if f.normal().z() > 0 else -3.0)


def _parse(path):
    from openskp import SkpFile
    return SkpFile.open(str(path)).parse()


def _reimport(path):
    scene = Scene()
    skp_format.load_skp(scene, path)
    return scene


def test_a_hidden_layer_goes_out_hidden_with_what_sits_on_it(tmp_path):
    scene = Scene()
    _cube(scene)
    scene.layers.append(Layer("Oculta", visible=False))
    scene.layers.append(Layer("Visible"))
    top = max(scene.mesh.faces, key=lambda f: f.centroid().z())
    assign_layer(top, "Oculta")
    assign_layer(scene.mesh.faces[0] if scene.mesh.faces[0] is not top
                 else scene.mesh.faces[1], "Visible")
    path = tmp_path / "capas.skp"
    skp_out.save_skp(scene, path)

    layers = {ly.name: ly.hidden for ly in _parse(path).layers}
    assert layers.get("Oculta") is True
    assert layers.get("Visible") is False
    back = _reimport(path)
    assert {ly.name: ly.visible for ly in back.layers}["Oculta"] is False
    faces = list(back.mesh.faces) + [f for g in back.groups
                                     for f in g.mesh.faces]
    assert len(faces) == 6          # the face on the hidden tag is kept
    assert sum(1 for f in faces if f.attrs.get("layer") == "Oculta") == 1


def test_dimensions_and_texts_keep_their_hidden_tag(tmp_path):
    scene = Scene()
    _cube(scene)
    scene.layers.append(Layer("COTAS", visible=False))
    scene.dimensions.append(Dimension(V(0, 0), V(4, 0), V(0, -0.5),
                                      layer="COTAS"))
    scene.text_labels.append(TextLabel(V(2, 0, 1.5), V(0.4, -0.3, 0.6),
                                       "MURO", layer="COTAS"))
    path = tmp_path / "cotas.skp"
    skp_out.save_skp(scene, path)

    model = _parse(path)
    assert [d.layer for d in model.dimensions] == ["COTAS"]
    assert [t.layer for t in model.root.texts] == ["COTAS"]
    back = _reimport(path)
    assert [d.layer for d in back.dimensions] == ["COTAS"]
    assert [t.layer for t in back.text_labels] == ["COTAS"]
    assert not any(back.entity_visible(d) for d in back.dimensions)
    assert not any(back.entity_visible(t) for t in back.text_labels)


def test_a_dimension_standing_off_along_z_keeps_its_offset(tmp_path):
    """A horizontal dimension lifted 0.2 m (its offset along Z): projected
    on cross(Z, segment) the offset was 0 in the file."""
    scene = Scene()
    _cube(scene)
    scene.dimensions.append(Dimension(V(0, 0), V(0, 4), V(0, 0, 0.2)))
    path = tmp_path / "cota-z.skp"
    skp_out.save_skp(scene, path)

    (dm,) = _parse(path).dimensions
    assert abs(dm.offset) == pytest.approx(0.2 * _M_TO_IN, abs=1e-6)
    (back,) = _reimport(path).dimensions
    assert back.offset.z() == pytest.approx(0.2, abs=1e-6)
    assert abs(back.offset.x()) < 1e-6 and abs(back.offset.y()) < 1e-6


def test_a_text_inside_a_component_is_imported(tmp_path):
    """Built straight with the writer: a component carrying a leader text
    on a hidden tag, placed twice."""
    import openskp
    b = openskp.create()
    tag = b.add_layer("COTAS", hidden=True)
    with b.add_component_definition("Tanque") as d:
        d.add_face([(0, 0, 0), (40, 0, 0), (40, 40, 0), (0, 40, 0)])
        d.add_text("TUBO 2\"", (20.0, 20.0, 0.0), leader=(10.0, 0.0, 10.0),
                   layer=tag)
    b.add_instance(d, translation=(0.0, 0.0, 0.0))
    b.add_instance(d, translation=(100.0, 0.0, 0.0))
    path = tmp_path / "texto-en-componente.skp"
    b.save(str(path))

    back = _reimport(path)
    assert sorted(t.text for t in back.text_labels) == ['TUBO 2"'] * 2
    assert {t.layer for t in back.text_labels} == {"COTAS"}
    xs = sorted(round(t.anchor.x() * _M_TO_IN, 3) for t in back.text_labels)
    assert xs == [20.0, 120.0]


def test_edges_keep_their_own_soft_and_hidden_flags(tmp_path):
    """One soft and one hidden edge on the cube: the file has exactly
    those, not every edge of the faces around them softened."""
    scene = Scene()
    _cube(scene)
    edges = [e for e in scene.mesh.edges if len(e.faces) == 2]
    edges[0].soft = True
    edges[1].hidden = True
    path = tmp_path / "aristas.skp"
    skp_out.save_skp(scene, path)

    model = _parse(path)
    all_edges = list(model.root.edges.values()) + [
        e for d in model.definitions.values() for e in d.edges.values()]
    assert len(all_edges) == 12
    assert sum(1 for e in all_edges if e.hidden) == 1
    assert sum(1 for e in all_edges if e.soft and not e.hidden) == 1


@pytest.mark.parametrize("length, unit", [("m", 4), ("cm", 3), ("mm", 2),
                                          ("in", 0), ("ft", 1)])
def test_the_model_units_go_out_as_the_file_units(length, unit):
    seen = {}

    class _Builder:
        def set_document_options(self, options=None, *, length_unit=0,
                                 length_precision=3, style_items=None):
            seen["unit"] = (length_unit, length_precision)

    scene = Scene()
    scene.units = {"length": length, "precision": 3}
    skp_out._set_units(scene, _Builder())
    assert seen["unit"] == (unit, 3)


def test_fractional_units_keep_the_writer_default():
    class _Builder:
        def set_document_options(self, **kw):     # pragma: no cover
            raise AssertionError("not for a fractional format")

    scene = Scene()
    scene.units = {"length": "ft-in-frac", "precision": 3}
    skp_out._set_units(scene, _Builder())


def test_a_metric_model_saves_with_its_units(tmp_path):
    """The real writer takes the call and the file still reads back."""
    scene = Scene()
    _cube(scene)
    scene.units = {"length": "cm", "precision": 1}
    path = tmp_path / "cm.skp"
    skp_out.save_skp(scene, path)
    assert len(_reimport(path).groups) + len(_reimport(path).mesh.faces) > 0


def test_a_soft_terrain_does_not_write_each_soft_edge_as_a_line(
        tmp_path, monkeypatch):
    """Writing every flagged edge as a one-segment line made the export
    quadratic (each line makes the writer go over all the edges written so
    far): a terrain of 40 000 soft triangles took 127 s instead of 1.6 s.
    Only a face whose new edges mix flags needs its flagged ones written
    first; the rest take the face's own flags. The flags stay exact."""
    import random
    import importlib
    ocreate = importlib.import_module("openskp.create")
    from core.group import Group
    from core.history import InsertGroupCommand, SoftenEdgesCommand
    from core.mesh import Mesh
    calls = []
    for cls in (ocreate.ComponentDefinitionBuilder, ocreate.SkpBuilder):
        real = cls.add_polyline

        def spy(self, *a, _real=real, **k):
            calls.append(1)
            return _real(self, *a, **k)
        monkeypatch.setattr(cls, "add_polyline", spy)
    rnd = random.Random(7)
    n = 30
    pts = {(i, j): V(i, j, round(rnd.uniform(0, 0.3), 3))
           for i in range(n + 1) for j in range(n + 1)}
    mesh = Mesh()
    for i in range(n):
        for j in range(n):
            a, b, c, d = pts[i, j], pts[i + 1, j], pts[i + 1, j + 1], pts[i, j + 1]
            mesh.add_face([a, b, c])
            mesh.add_face([a, c, d])
    scene = Scene()
    hist = History(scene)
    g = Group(mesh, name="Terreno")
    hist.execute(InsertGroupCommand(g))
    hist.execute(SoftenEdgesCommand(
        [e for e in g.mesh.edges if len(e.faces) == 2]))
    soft = sum(1 for e in g.mesh.edges if e.soft)
    assert soft == 3 * n * n - 2 * n                 # every inner edge
    path = tmp_path / "terreno.skp"
    skp_out.save_skp(scene, path)
    assert len(calls) < soft // 10, len(calls)       # not one per edge
    model = _parse(path)
    edges = [e for d in model.definitions.values() for e in d.edges.values()]
    edges += list(model.root.edges.values())
    assert sum(1 for e in edges if e.soft and not e.hidden) == soft
    assert len(edges) == len(g.mesh.edges)
