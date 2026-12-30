# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Paint: a modifier replaces a material on many faces at once (#1199).

Ctrl replaces the clicked side's material on the faces joined to it by
edges, Ctrl+Shift on every face of its group, component or loose geometry,
and Shift on every face of the model — groups and components included,
locked ones left alone. Each click is one undo step."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

_inst = QApplication.instance()
if _inst is None:
    _app = QApplication([])
elif not isinstance(_inst, QApplication):
    pytest.skip("a non-widget QGuiApplication is already active",
                allow_module_level=True)

import tools.paint as paint                                       # noqa: E402
from core.group import Group                                      # noqa: E402
from core.history import History                                  # noqa: E402
from core.mesh import Mesh                                        # noqa: E402
from core.scene import Scene                                      # noqa: E402
from tools.base import ToolContext                                # noqa: E402
from tools.paint import PaintTool                                 # noqa: E402

RED = [0.8, 0.1, 0.1]
BLUE = [0.1, 0.1, 0.8]
NEW = (0.2, 0.7, 0.3)

CTRL = Qt.ControlModifier
SHIFT = Qt.ShiftModifier
CTRL_SHIFT = Qt.ControlModifier | Qt.ShiftModifier


def _quad(mesh, x0, color=None):
    """A 1 × 1 quad at ``x0`` along X; quads one apart share an edge."""
    f = mesh.add_face([QVector3D(x0, 0, 0), QVector3D(x0 + 1, 0, 0),
                       QVector3D(x0 + 1, 1, 0), QVector3D(x0, 1, 0)])
    if color is not None:
        f.attrs["color"] = list(color)
    return f


class _Viewport:
    """Picks answer what the test chose (GL picking needs a display)."""

    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.face = self.owner = self.container = None
        self.flashed = []

    def pick_face_any(self, _x, _y):
        return self.face, self.owner

    def pick_group(self, _x, _y):
        return self.container

    def set_hover(self, *_a, **_k):
        pass

    def flash_status(self, text, *_a):
        self.flashed.append(text)

    def update(self):
        pass


def _click(vp, face, modifiers, owner=None, container=None):
    vp.face, vp.owner, vp.container = face, owner, container
    PaintTool().on_click(ToolContext(
        viewport=vp, world=QVector3D(), screen=QPointF(0, 0),
        modifiers=modifiers, snap=None))


def _color(face):
    c = face.attrs.get("color")
    return tuple(round(v, 4) for v in c) if c is not None else None


NEW_R = tuple(round(v, 4) for v in NEW)


@pytest.fixture(autouse=True)
def _paint_state():
    keep = (PaintTool.current_color, PaintTool.current_texture,
            PaintTool.current_material, PaintTool.current_opacity,
            PaintTool.current_is_default, PaintTool.recent)
    PaintTool.current_color = NEW
    PaintTool.current_texture = None
    PaintTool.current_material = None
    PaintTool.current_opacity = None
    PaintTool.current_is_default = False
    yield
    (PaintTool.current_color, PaintTool.current_texture,
     PaintTool.current_material, PaintTool.current_opacity,
     PaintTool.current_is_default, PaintTool.recent) = keep
    PaintTool.sample_armed = False


@pytest.fixture
def model():
    """Loose: a red strip of two, a blue one after it and a red quad after
    that (joined only through the blue), plus a red quad far away. A group
    with a red face, a component placed twice (one definition) with a red
    face, and a locked group with a red face."""
    scene = Scene()
    m = scene.mesh
    a, b, c, d = (_quad(m, 0, RED), _quad(m, 1, RED), _quad(m, 2, BLUE),
                  _quad(m, 3, RED))
    far = _quad(m, 10, RED)
    gm = Mesh()
    g_red = _quad(gm, 0, RED)
    g_blue = _quad(gm, 1, BLUE)
    group = Group(gm, name="Grupo")
    cm = Mesh()
    c_red = _quad(cm, 0, RED)
    comp1, comp2 = Group(cm, name="Comp"), Group(cm, name="Comp")
    lm = Mesh()
    l_red = _quad(lm, 0, RED)
    locked = Group(lm, name="Bloqueado")
    locked.locked = True
    scene.groups += [group, comp1, comp2, locked]
    faces = dict(a=a, b=b, c=c, d=d, far=far, g_red=g_red, g_blue=g_blue,
                 c_red=c_red, l_red=l_red)
    return scene, faces, dict(group=group, comp1=comp1, locked=locked)


def test_the_modifiers_pick_the_mode():
    assert paint.replace_mode(Qt.NoModifier) is None
    assert paint.replace_mode(CTRL) == paint.REPLACE_CONNECTED
    assert paint.replace_mode(CTRL_SHIFT) == paint.REPLACE_OBJECT
    assert paint.replace_mode(SHIFT) == paint.REPLACE_MODEL


def test_a_plain_click_still_paints_one_face(model):
    scene, f, _g = model
    vp = _Viewport(scene)
    _click(vp, f["a"], Qt.NoModifier)
    assert _color(f["a"]) == NEW_R
    assert _color(f["b"]) != NEW_R


def test_ctrl_replaces_on_the_faces_joined_to_it(model):
    scene, f, _g = model
    vp = _Viewport(scene)
    _click(vp, f["a"], CTRL)
    assert _color(f["a"]) == _color(f["b"]) == NEW_R
    # the blue face stops the spread: the red one past it keeps its red
    assert _color(f["c"]) == tuple(BLUE)
    assert _color(f["d"]) == tuple(RED)
    assert _color(f["far"]) == tuple(RED)
    assert vp.flashed[-1] == "Material replaced on 2 faces"


def test_ctrl_shift_replaces_in_its_own_object_only(model):
    scene, f, _g = model
    vp = _Viewport(scene)
    _click(vp, f["a"], CTRL_SHIFT)
    for k in ("a", "b", "d", "far"):
        assert _color(f[k]) == NEW_R, k
    assert _color(f["c"]) == tuple(BLUE)
    for k in ("g_red", "c_red", "l_red"):     # other objects untouched
        assert _color(f[k]) == tuple(RED), k


def test_ctrl_shift_on_a_closed_group_replaces_inside_it(model):
    scene, f, g = model
    vp = _Viewport(scene)
    _click(vp, f["g_red"], CTRL_SHIFT, owner=g["group"],
           container=g["group"])
    assert _color(f["g_red"]) == NEW_R
    assert _color(f["g_blue"]) == tuple(BLUE)
    assert g["group"].material is None        # the faces, not the container
    assert _color(f["a"]) == tuple(RED)


def test_shift_replaces_everywhere_but_in_locked_groups(model):
    scene, f, g = model
    vp = _Viewport(scene)
    _click(vp, f["a"], SHIFT)
    for k in ("a", "b", "d", "far", "g_red", "c_red"):
        assert _color(f[k]) == NEW_R, k
    assert _color(f["l_red"]) == tuple(RED)
    assert _color(f["c"]) == _color(f["g_blue"]) == tuple(BLUE)
    # the component's two copies share the face: counted once
    assert vp.flashed[-1] == "Material replaced on 6 faces"


def test_shift_repaints_a_group_painted_whole_with_that_material(model):
    scene, f, g = model
    g["comp1"].material = {"color": list(RED)}
    vp = _Viewport(scene)
    _click(vp, f["a"], SHIFT)
    assert g["comp1"].material["color"] == list(NEW)


def test_a_replace_is_one_undo_step(model):
    scene, f, g = model
    g["comp1"].material = {"color": list(RED)}
    vp = _Viewport(scene)
    _click(vp, f["a"], SHIFT)
    assert vp.history.undo()
    for k in ("a", "b", "d", "far", "g_red", "c_red", "l_red"):
        assert _color(f[k]) == tuple(RED), k
    assert g["comp1"].material == {"color": list(RED)}


def test_a_named_material_matches_by_name(model):
    scene, f, _g = model
    f["a"].attrs["mat"] = "Ladrillo"
    f["b"].attrs["mat"] = "Ladrillo"
    f["d"].attrs["mat"] = "Otro rojo"     # same colour, another material
    vp = _Viewport(scene)
    _click(vp, f["a"], CTRL_SHIFT)
    assert _color(f["a"]) == _color(f["b"]) == NEW_R
    assert _color(f["d"]) == tuple(RED)
    assert _color(f["far"]) == tuple(RED)  # unnamed red is not «Ladrillo»


def test_the_default_material_is_one_too(model):
    scene, f, _g = model
    plain = _quad(scene.mesh, 20)
    other = _quad(scene.mesh, 22)
    vp = _Viewport(scene)
    _click(vp, plain, CTRL_SHIFT)
    assert _color(plain) == _color(other) == NEW_R
    assert _color(f["a"]) == tuple(RED)


def test_the_back_side_replaces_backs_only(model, monkeypatch):
    scene, f, _g = model
    f["a"].attrs["back"] = {"color": list(BLUE)}
    f["far"].attrs["back"] = {"color": list(BLUE)}
    monkeypatch.setattr(paint, "clicked_back_side", lambda *a: True)
    vp = _Viewport(scene)
    _click(vp, f["a"], CTRL_SHIFT)
    assert f["a"].attrs["back"]["color"] == list(NEW)
    assert f["far"].attrs["back"]["color"] == list(NEW)
    assert _color(f["a"]) == tuple(RED)          # fronts untouched
    assert "back" not in f["b"].attrs            # a default back stays


def test_the_modifier_wins_over_the_selection(model):
    scene, f, _g = model
    scene.selection.add(f["a"])
    scene.selection.add(f["c"])
    vp = _Viewport(scene)
    _click(vp, f["a"], CTRL)
    assert _color(f["b"]) == NEW_R
    assert _color(f["c"]) == tuple(BLUE)        # selected, not the material


def test_alt_with_shift_still_samples(model):
    scene, f, _g = model
    vp = _Viewport(scene)
    _click(vp, f["c"], Qt.AltModifier | SHIFT)
    assert _color(f["a"]) == tuple(RED)
    assert tuple(round(v, 4) for v in PaintTool.current_color) == tuple(BLUE)
