# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Texture ▸ Rotate 90° on one face or several: the image turns in place on
the selected faces alone, in one undo step, and what ran continuously from
one face to the next still does. Reset Position takes several faces too."""
from __future__ import annotations

import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication, QMenu

from core.materials import Material
from core.mesh import Mesh
from core.texture import continuous_maps, face_uv_axes, turned_maps

_inst = QApplication.instance()
if _inst is None:
    _app = QApplication([])
elif not isinstance(_inst, QApplication):
    pytest.skip("a non-widget QGuiApplication is already active",
                allow_module_level=True)

TEX = {"path": "wood.png", "sw": 0.7, "sh": 0.3}


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _quad(mesh, *pts, tex=TEX):
    face = mesh.add_face([V(*p) for p in pts])
    if tex is not None:
        face.attrs["texture"] = dict(tex)
    return face


def _floor(mesh, x0=0.0, x1=1.0, z=0.0, tex=TEX):
    return _quad(mesh, (x0, 0, z), (x1, 0, z), (x1, 1, z), (x0, 1, z), tex=tex)


def _uv(tex, face, p):
    gu, cu, gv, cv = face_uv_axes(tex, face.normal())
    return (QVector3D.dotProduct(gu, p) + cu, QVector3D.dotProduct(gv, p) + cv)


def _same(a, b, tol=1e-3):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _items(faces):
    return [(f, f.attrs["texture"], f.normal()) for f in faces]


def _cylinder(mesh, sides=12):
    ring = [(math.cos(2 * math.pi * i / sides), math.sin(2 * math.pi * i / sides))
            for i in range(sides)]
    faces = []
    for i in range(sides):
        (ax, ay), (bx, by) = ring[i], ring[(i + 1) % sides]
        faces.append(_quad(mesh, (ax, ay, 0), (bx, by, 0), (bx, by, 2), (ax, ay, 2)))
    for e in mesh.edges:
        if abs(e.a.z() - e.b.z()) > 1.0:
            e.soft = True                       # the upright seams
    assert len(mesh.surface_of(faces[0])) == sides
    return faces


# ---- The map -----------------------------------------------------------------

def test_a_quarter_turn_is_counterclockwise_about_the_middle():
    mesh = Mesh()
    face = _floor(mesh)
    new = turned_maps(mesh, _items([face]), 90.0)[id(face)]
    mid = V(0.5, 0.5)
    assert _same(_uv(new, face, mid), _uv(TEX, face, mid))
    # What lay to the right of the middle now lies above it.
    assert _same(_uv(new, face, V(0.5, 0.8)), _uv(TEX, face, V(0.8, 0.5)))
    assert {k: v for k, v in new.items() if k != "uvw"} == TEX


def test_four_turns_come_back_to_the_start():
    mesh = Mesh()
    face = _floor(mesh, tex={**TEX, "rot": 20.0})
    before = dict(face.attrs["texture"])
    for _ in range(4):
        face.attrs["texture"] = turned_maps(mesh, _items([face]), 90.0)[id(face)]
    for p in (V(0, 0), V(1, 0), V(0.3, 0.9)):
        assert _same(_uv(face.attrs["texture"], face, p), _uv(before, face, p))


def test_seen_from_the_back_it_still_turns_counterclockwise():
    mesh = Mesh()
    face = _floor(mesh)
    new = turned_maps(mesh, [(face, TEX, -face.normal())], 90.0)[id(face)]
    assert _same(_uv(new, face, V(0.5, 0.2)), _uv(TEX, face, V(0.8, 0.5)))


def test_a_floor_split_in_two_stays_continuous_whatever_the_order():
    mesh = Mesh()
    a, b = _floor(mesh, 0, 1), _floor(mesh, 1, 2.5)
    one = turned_maps(mesh, _items([a, b]), 90.0)
    two = turned_maps(mesh, _items([b, a]), 90.0)
    for p in (V(1, 0), V(1, 1)):
        assert _same(_uv(one[id(a)], a, p), _uv(one[id(b)], b, p))
        assert _same(_uv(one[id(a)], a, p), _uv(two[id(a)], a, p))


def test_each_face_turns_on_its_own_plane():
    mesh = Mesh()
    floor = _floor(mesh)
    wall = _quad(mesh, (0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))
    new = turned_maps(mesh, _items([floor, wall]), 90.0)
    for face in (floor, wall):
        gu, _cu, gv, _cv = face_uv_axes(new[id(face)], face.normal())
        ou, _cu, ov, _cv = face_uv_axes(TEX, face.normal())
        assert abs(QVector3D.dotProduct(gu, face.normal())) < 1e-5
        assert abs(QVector3D.dotProduct(gu, ou)) < 1e-4       # a right angle
        assert abs(gu.length() - ou.length()) < 1e-4          # same size
        assert abs(gv.length() - ov.length()) < 1e-4


def test_a_cylinder_turns_whole_and_gains_no_seam():
    mesh = Mesh()
    faces = _cylinder(mesh)
    wrapped = continuous_maps(mesh, faces, faces[0], TEX)
    for f in faces:
        f.attrs["texture"] = wrapped[id(f)]

    def seams(texs):
        n = 0
        for e in mesh.edges:
            if not e.soft:
                continue
            a, b = e.faces
            n += not (_same(_uv(texs[id(a)], a, e.a), _uv(texs[id(b)], b, e.a), 1e-2)
                      and _same(_uv(texs[id(a)], a, e.b), _uv(texs[id(b)], b, e.b), 1e-2))
        return n

    assert seams(wrapped) == 1                    # where the wrap closes
    new = turned_maps(mesh, _items(faces[5:] + faces[:5]), 90.0)
    assert len(new) == len(faces)
    assert seams(new) == 1


# ---- The window --------------------------------------------------------------

@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


class _NoExecMenu(QMenu):
    opened: list = []

    def exec(self, *args, **kwargs):        # noqa: A003 - Qt's name
        _NoExecMenu.opened.append(self)
        return None


def _texture_entries(win, monkeypatch, selection):
    import views.main_window as mw
    _NoExecMenu.opened.clear()
    monkeypatch.setattr(mw, "QMenu", _NoExecMenu)
    win.viewport.scene.select(list(selection))
    win.show_viewport_context_menu(QPoint(0, 0))
    menus = [m for m in _NoExecMenu.opened[0].findChildren(QMenu)
             if m.title() == "Texture"]
    return [a.text() for a in menus[0].actions()] if menus else None


def test_the_menu_offers_the_pins_on_one_face_and_the_turn_on_several(win, monkeypatch):
    mesh = win.viewport.scene.mesh
    a, b = _floor(mesh), _floor(mesh, 2, 3)
    bare = _floor(mesh, 4, 5, tex=None)
    assert _texture_entries(win, monkeypatch, [a]) == [
        "Position", "Rotate 90°", "Reset Position"]
    assert _texture_entries(win, monkeypatch, [a, b, bare]) == [
        "Rotate 90°", "Reset Position"]
    assert _texture_entries(win, monkeypatch, [bare]) is None


def test_several_faces_turn_in_one_undo_step_and_the_rest_stay(win):
    vp = win.viewport
    mesh = vp.scene.mesh
    vp.scene.materials["Wood"] = Material("Wood", texture=dict(TEX))
    a, b, other = _floor(mesh), _floor(mesh, 2, 3), _floor(mesh, 4, 5)
    bare = _floor(mesh, 6, 7, tex=None)
    for f in (a, b, other):
        f.attrs["mat"] = "Wood"
    vp.scene.select([a, b, bare])
    depth = len(vp.history.undo_stack)
    win._on_texture_rotate()
    assert len(vp.history.undo_stack) == depth + 1
    assert "uvw" in a.attrs["texture"] and "uvw" in b.attrs["texture"]
    assert a.attrs["mat"] == "Wood"
    assert other.attrs["texture"] == TEX
    assert vp.scene.materials["Wood"].texture == TEX
    assert "texture" not in bare.attrs
    vp.history.undo()
    assert a.attrs["texture"] == TEX and b.attrs["texture"] == TEX
    vp.history.redo()
    assert "uvw" in a.attrs["texture"]
    win._on_texture_reset()
    assert a.attrs["texture"] == TEX and b.attrs["texture"] == TEX
    # Nothing left to put back: no empty undo step.
    depth = len(vp.history.undo_stack)
    win._on_texture_reset()
    assert len(vp.history.undo_stack) == depth


def test_an_image_on_the_back_turns_on_the_back(win):
    vp = win.viewport
    face = _floor(vp.scene.mesh, tex=None)
    face.attrs["back"] = {"texture": dict(TEX), "mat": "Wood"}
    vp.scene.select([face])
    win._on_texture_rotate()
    assert "texture" not in face.attrs
    assert face.attrs["back"]["mat"] == "Wood"
    assert len(face.attrs["back"]["texture"]["uvw"]) == 8
    vp.history.undo()
    assert face.attrs["back"]["texture"] == TEX


def test_reset_wraps_a_cylinder_again(win):
    vp = win.viewport
    faces = _cylinder(vp.scene.mesh)
    vp.scene.select(faces)
    win._on_texture_rotate()
    win._on_texture_reset()
    texs = [f.attrs["texture"] for f in faces]
    assert all("uvw" in t for t in texs)
    joined = 0
    for e in vp.scene.mesh.edges:
        if e.soft:
            a, b = e.faces
            joined += _same(_uv(a.attrs["texture"], a, e.a),
                            _uv(b.attrs["texture"], b, e.a), 1e-2)
    assert joined >= len(faces) - 1


def test_the_far_side_of_a_cylinder_turns_with_the_near_one(win):
    # The facets behind show their back to the camera; read one by one they
    # turned the other way and the image broke along both silhouettes.
    vp = win.viewport
    vp.resize(1000, 700)
    vp.camera.set_aspect(1000, 700)
    vp.camera.target = V(0, 0, 1)
    vp.camera.distance = 8.0
    faces = _cylinder(vp.scene.mesh)
    wrapped = continuous_maps(vp.scene.mesh, faces, faces[0], TEX)
    for f in faces:
        f.attrs["texture"] = wrapped[id(f)]
    vp.scene.select(faces)
    win._on_texture_rotate()
    joined = 0
    for e in vp.scene.mesh.edges:
        if e.soft:
            a, b = e.faces
            joined += all(_same(_uv(a.attrs["texture"], a, p),
                                _uv(b.attrs["texture"], b, p), 1e-2)
                          for p in (e.a, e.b))
    assert joined == len(faces) - 1


def test_both_sides_painted_turns_only_the_side_clicked(win, monkeypatch):
    vp = win.viewport
    a, b = _floor(vp.scene.mesh), _floor(vp.scene.mesh, 2, 3)
    for f in (a, b):
        f.attrs["back"] = {"texture": dict(TEX)}
    vp.scene.select([a, b])
    monkeypatch.setattr(vp, "_context_pixel", (5, 5), raising=False)
    monkeypatch.setattr(vp, "pick_face", lambda *_a: a)
    monkeypatch.setattr(win, "_seen_side", lambda _f, _px: "back")
    win._on_texture_rotate()
    for f in (a, b):
        assert f.attrs["texture"] == TEX
        assert "uvw" in f.attrs["back"]["texture"]
