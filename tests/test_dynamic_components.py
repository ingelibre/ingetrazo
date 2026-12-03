# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Dynamic components: attributes and formulas on a component (core/dynamic).

A window whose leaf follows ``parent!lenx``: typing a new width in its
options redraws it as one undo step, keeps its identity, and the hole it
cut in the wall is made again at the new size — the component never
moved, only what it holds changed. The data is the attribute layout of
.skp dynamic components, so one brought from a .skp file is edited the
same way. All data here is synthetic."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core import openings  # noqa: E402
from core.dynamic import KEY  # noqa: E402
from core.dynamic import apply as A  # noqa: E402
from core.dynamic import formula as F  # noqa: E402
from core.dynamic import options as O  # noqa: E402
from core.dynamic.document import (SwapGroupCommand, is_dynamic,  # noqa: E402
                                   redraw_in_document, selected_one)
from core.dynamic.messages import Msg, tr_msg  # noqa: E402
from core.group import Group  # noqa: E402
from core.history import History, InsertGroupCommand  # noqa: E402
from core.orient import orient_outward  # noqa: E402
from core.scene import Scene  # noqa: E402

IN = 0.0254          # the stored lengths are inches
ROOT = Path(__file__).resolve().parents[1]

#: A window on the wall's front (y = 0): red along the wall, green up,
#: blue out of the wall.
_ON_FRONT = QMatrix4x4(1, 0, 0, 0,
                       0, 0, -1, 0,
                       0, 1, 0, 0,
                       0, 0, 0, 1)


def _wall(mesh, length=4.0, thick=0.2, height=2.5):
    p = [V(0, 0, 0), V(length, 0, 0), V(length, thick, 0), V(0, thick, 0)]
    q = [V(x.x(), x.y(), height) for x in p]
    mesh.add_face(p)
    mesh.add_face(q)
    for i in range(4):
        j = (i + 1) % 4
        mesh.add_face([p[i], p[j], q[j], q[i]])
    orient_outward(mesh)


def _data(name, **attrs):
    inst = {"_name": name}
    inst.update(attrs)
    return {"definition": name, "definition_attributes": {},
            "instance_attributes": inst}


def _window(w=1.0, h=1.2, x=1.0, z=0.9, cut=True, copies=None):
    """A dynamic window: the root offers its width (LenX, a text box) and a
    number of leaves; the frame follows the root's size; between leaves
    stands a mullion, copied along it (none for a single leaf)."""
    root = Group(name="Ventana")
    root.component = True
    frame = Group(name="Marco")
    frame.component = True
    outer = [V(0, 0, 0), V(w, 0, 0), V(w, h, 0), V(0, h, 0)]
    inner = [V(.05, .05, 0), V(w - .05, .05, 0), V(w - .05, h - .05, 0),
             V(.05, h - .05, 0)]
    frame.mesh.add_face(outer, [inner])
    frame.xform = QMatrix4x4()
    frame.ext = {KEY: _data("Marco", _lengthunits="CENTIMETERS",
                            _lenx_formula="parent!lenx",
                            _leny_formula="parent!leny")}
    mullion = Group(name="Parteluz")
    mullion.component = True
    mullion.mesh.add_face([V(0, 0, -.02), V(.04, 0, -.02), V(.04, h, -.02),
                           V(0, h, -.02)])
    mullion.xform = QMatrix4x4()
    mullion.ext = {KEY: _data(
        "Parteluz", _lengthunits="CENTIMETERS",
        _copies_formula="MAX(parent!hojas-2, 0)",
        _hidden_formula="parent!hojas<2",
        _x_formula="parent!lenx/parent!hojas*(copy+1)")}
    root.adopt([frame, mullion])
    t = QMatrix4x4()
    t.translate(x, 0, z)
    root.xform = t * _ON_FRONT
    attrs = dict(_lengthunits="CENTIMETERS", lenx=w / IN, leny=h / IN,
                 _lenx_nominal=w / IN, _leny_nominal=h / IN,
                 _lenx_access="TEXTBOX", _lenx_label="LenX",
                 _lenx_formlabel="Ancho",
                 hojas=2.0, _hojas_access="LIST", _hojas_formlabel="Hojas",
                 _hojas_options="&1=1&2=2&3=3&", _hojas_units="INTEGER")
    if copies is not None:
        attrs["hojas"] = float(copies)
    root.ext = {KEY: _data("Ventana", **attrs)}
    if cut:
        openings.set_ext_entry(root, {"on": True})
    return root


def _xs(mesh):
    return sorted({round(v.position.x(), 3) for v in mesh.vertices})


def _state(mesh):
    r = lambda p: (round(p.x(), 4), round(p.y(), 4), round(p.z(), 4))  # noqa: E731
    return sorted((tuple(sorted(r(p) for p in f.vertices)), len(f.hole_loops))
                  for f in mesh.faces)


@pytest.fixture
def model():
    scene = Scene()
    _wall(scene.mesh)
    history = History(scene)
    win = _window()
    history.execute(InsertGroupCommand(win))
    scene.selection.clear()
    return scene, history, win


class _Viewport:
    """What the redraw needs of a viewport: the scene and its history."""

    def __init__(self, scene, history) -> None:
        self.scene = scene
        self.history = history
        self.updates = 0

    def update(self) -> None:
        self.updates += 1


# ---- The formula language ------------------------------------------------------
def _ev(text, values=None):
    values = values or {}
    return F.evaluate(F.parse(text), lambda node, attr: values[(node, attr)])


def test_formulas_compute_like_a_spreadsheet():
    assert _ev("=2+3*4") == 14.0
    assert _ev("(2+3)*4") == 20.0
    assert _ev("IF(ancho>100, 2, 1)", {("self", "ancho"): 120.0}) == 2.0
    assert _ev("parent!lenx - 2*marco",
               {("parent", "lenx"): 100.0, ("self", "marco"): 5.0}) == 90.0
    assert _ev("ROUND(10/3, 2)") == 3.33
    assert _ev('"Hoja " & 2') == "Hoja 2"
    assert _ev("CHOOSE(2, 10, 20, 30)") == 20.0


def test_numbered_component_references_keep_operators_and_strings_separate():
    assert _ev('Composant n°1!LenZ + 2 * Component #2!Z',
               {('composant n°1', 'lenz'): 20.0, ('component #2', 'z'): 3.0}) == 26.0
    assert _ev('IF(Component #1!Z>0,Composant n°2!LenZ,0)',
               {('component #1', 'z'): 1.0, ('composant n°2', 'lenz'): 5.0}) == 5.0
    assert _ev('"Composant n°1!Z"') == 'Composant n°1!Z'


def test_a_formula_cannot_run_code():
    """Formulas come from files we did not write: no eval, no names out of
    the attribute space, no attribute access, bounded work."""
    for text in ("__import__('os').system('x')", "().__class__",
                 "open('x')", "1;2"):
        with pytest.raises(F.FormulaError):
            _ev(text)
    with pytest.raises(F.FormulaError):
        _ev("+".join(["1"] * 3000))          # too long


def test_formula_errors_are_translatable_messages():
    with pytest.raises(F.FormulaError) as info:
        _ev("1/0")
    assert isinstance(info.value.msg, Msg)
    assert tr_msg(info.value.msg) == "Division by zero"


# ---- Redraw ---------------------------------------------------------------------
def test_the_options_are_the_ones_the_author_exposed():
    names = [o.name for o in O.options_of(A.part_tree(_window()).attrs)]
    assert names == ["lenx", "hojas"]


def test_a_wider_window_stretches_its_frame_and_keeps_its_identity():
    win = _window()
    new, ev = A.redraw_group(win, {"lenx": 1.5 / IN})
    assert not ev.errors
    assert new.uid == win.uid
    fp = openings.footprint(new)
    assert sorted({round(p.x(), 3) for p in fp}) == [1.0, 2.5]
    # The root keeps its place in the world; the length is in its options.
    data = new.ext[KEY]["instance_attributes"]
    assert data["lenx"] == pytest.approx(1.5 / IN)


def _mullions(group):
    return [(c.name, round(c.xform.map(V(0, 0, 0)).x(), 3), c.hidden)
            for c in group.children if c.name.startswith("Parteluz")]


def test_copies_and_visibility_follow_formulas():
    new, ev = A.redraw_group(_window(copies=3), {})
    assert not ev.errors
    # Three leaves: two mullions, at a third and two thirds of 1 m.
    assert _mullions(new) == [("Parteluz", 0.333, False),
                              ("Parteluz copy 001", 0.667, False)]
    # Back to two leaves: the copy goes.
    again, _e = A.redraw_group(new, {"hojas": 2.0})
    assert _mullions(again) == [("Parteluz", 0.5, False)]
    # One leaf: no mullion to show.
    one, _e = A.redraw_group(again, {"hojas": 1.0})
    assert [m[2] for m in _mullions(one)] == [True]


def test_a_failing_formula_keeps_the_value_it_had():
    win = _window()
    win.children[0].ext[KEY]["instance_attributes"]["_lenx_formula"] = "1/0"
    new, ev = A.redraw_group(win, {})
    assert ev.errors and "Division by zero" in ev.errors[0][3]
    assert sorted({round(p.x(), 3) for p in openings.footprint(new)}) == [1.0, 2.0]


def test_a_part_of_a_skp_file_reads_its_formulas_in_its_own_units():
    """A .skp component stores lengths in inches and writes its formulas
    in its ``_lengthunits``: «parent!lenx - 10» in a CENTIMETERS part is
    10 cm less than its parent."""
    win = _window()
    win.children[0].ext[KEY]["instance_attributes"]["_lenx_formula"] = \
        "parent!lenx - 10"
    new, _ev_ = A.redraw_group(win, {})
    xs = sorted({round(v.position.x(), 3) for v in new.children[0].mesh.vertices})
    frame = new.children[0].xform
    width = frame.map(V(xs[-1], 0, 0)).x() - frame.map(V(xs[0], 0, 0)).x()
    assert width == pytest.approx(0.9, abs=1e-4)


def test_make_dynamic_puts_its_axes_at_the_lower_corner():
    g = Group(name="Caja")
    g.mesh.add_face([V(2, 3, 1), V(3, 3, 1), V(3, 4, 1), V(2, 4, 1)])
    new = A.make_dynamic_tree(g, "Caja")
    assert is_dynamic(new)
    assert new.xform.map(V(0, 0, 0)).toTuple() == pytest.approx((2, 3, 1))
    assert min(v.position.x() for v in new.mesh.vertices) == pytest.approx(0)


# ---- In the document: one undo step, the hole follows --------------------------
def test_redraw_is_one_undo_step_and_the_hole_follows_the_new_width(model):
    scene, history, win = model
    assert _xs(scene.mesh) == [0.0, 1.0, 2.0, 4.0]          # 1 m hole
    before = _state(scene.mesh)
    scene.selection.add(win)
    vp = _Viewport(scene, history)
    new, problems = redraw_in_document(vp, win, {"lenx": 1.5 / IN})
    assert not problems
    assert new in scene.groups and win not in scene.groups
    assert new in scene.selection and win not in scene.selection
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]          # 1.5 m hole
    assert all(len(e.faces) == 2 for e in scene.mesh.edges)
    history.undo()
    assert win in scene.groups and new not in scene.groups
    assert _state(scene.mesh) == before
    history.redo()
    assert new in scene.groups
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]


def test_a_hole_follows_contents_that_change_without_moving(model):
    """The fix in core/openings.py: before it, only a moved component
    remade its hole; one whose parts changed size kept the old hole."""
    scene, history, win = model
    new, _ev_ = A.redraw_group(win, {"lenx": 2.0 / IN})
    history.execute(SwapGroupCommand(win, lambda _s: new))
    assert _xs(scene.mesh) == [0.0, 1.0, 3.0, 4.0]


def test_an_old_record_without_a_footprint_is_left_alone(model):
    """A file saved before footprints were recorded: nothing to compare,
    no hole made again on the next command."""
    scene, history, win = model
    rec = openings.made(win)
    rec.pop("fp", None)
    assert not openings.pending(scene, openings.records(scene))


def test_selected_one_is_the_one_dynamic_component_of_the_context(model):
    scene, _history, win = model
    plain = Group(name="Caja")
    scene.groups.append(plain)
    assert selected_one(scene) is None
    scene.selection.add(plain)
    assert selected_one(scene) is None
    assert selected_one(scene, dynamic_only=False) is plain
    scene.selection.add(win)
    assert selected_one(scene) is win
    assert selected_one(scene, dynamic_only=False) is None    # two


# ---- The panel ----------------------------------------------------------------
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _Window:
    def __init__(self, viewport) -> None:
        self.viewport = viewport


def test_the_options_panel_redraws_the_selected_component(qapp, model):
    from PySide6.QtWidgets import QComboBox, QLineEdit
    from views.dynamic_panel import ComponentOptionsPanel
    scene, history, win = model
    panel = ComponentOptionsPanel(_Window(_Viewport(scene, history)))
    panel.refresh()
    assert panel.group is None and not panel.apply_btn.isEnabled()
    scene.selection.add(win)
    panel.refresh()
    assert panel.group is win
    widgets = {opt.name: w for opt, w, _i in panel.rows}
    assert isinstance(widgets["lenx"], QLineEdit)
    assert widgets["lenx"].text() == "100 cm"
    assert isinstance(widgets["hojas"], QComboBox)
    widgets["lenx"].setText("150 cm")
    panel.apply()
    assert panel.group is not win and panel.group.uid == win.uid
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]
    assert {o.name: w for o, w, _i in panel.rows}["lenx"].text() == "150 cm"


def test_the_options_panel_says_when_a_number_does_not_read(qapp, model):
    from views.dynamic_panel import ComponentOptionsPanel
    scene, history, win = model
    scene.selection.add(win)
    panel = ComponentOptionsPanel(_Window(_Viewport(scene, history)))
    panel.refresh()
    {o.name: w for o, w, _i in panel.rows}["lenx"].setText("ancho")
    panel.apply()
    assert panel.group is win                     # nothing redrawn
    assert "ancho" in panel.status.text()


def test_revert_goes_back_to_the_values_it_had_when_selected(qapp, model):
    """Revert first drops what was typed; once applied (Enter applies),
    it goes back to the options the component had when it was selected —
    one more undo step — and says so when there is nothing to undo."""
    from views.dynamic_panel import ComponentOptionsPanel
    scene, history, win = model
    scene.selection.add(win)
    panel = ComponentOptionsPanel(_Window(_Viewport(scene, history)))
    panel.refresh()

    def field(name):
        return {o.name: w for o, w, _i in panel.rows}[name]

    field("lenx").setText("170 cm")
    panel.revert()                                   # typed, not applied
    assert field("lenx").text() == "100 cm"
    assert _xs(scene.mesh) == [0.0, 1.0, 2.0, 4.0]
    field("lenx").setText("150 cm")
    panel.apply()
    field("hojas").setCurrentIndex(2)
    panel.apply()
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]
    panel.revert()                                   # applied: back to 100 cm, 2 leaves
    assert field("lenx").text() == "100 cm"
    assert field("hojas").currentText() == "2"
    assert _xs(scene.mesh) == [0.0, 1.0, 2.0, 4.0]
    assert panel.group.uid == win.uid
    panel.revert()
    assert "Nothing to revert" in panel.status.text()
    history.undo()                                   # the revert was one step
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]


def test_the_attributes_window_writes_a_formula(qapp, model):
    from views.dynamic_panel import AttributesDialog
    scene, history, win = model
    scene.selection.add(win)
    dlg = AttributesDialog(_Window(_Viewport(scene, history)))
    dlg.show_root(win, (0,))                       # the frame
    row = next(r for r in range(dlg.table.rowCount())
               if dlg.table.item(r, 0) is not None
               and dlg.table.item(r, 0).data(0x0100) == "lenx"
               and tuple(dlg.table.item(r, 0).data(0x0101) or ()) == (0,))
    dlg.table.item(row, 1).setText("=parent!lenx - 20")
    root = dlg.root
    assert root is not win and root.uid == win.uid
    frame = root.children[0].ext[KEY]["instance_attributes"]
    assert frame["_lenx_formula"] == "parent!lenx - 20"
    history.undo()
    assert win in scene.groups


def _attribute_row(dlg, name):
    return next(r for r in range(dlg.table.rowCount())
               if dlg.table.item(r, 0) is not None
               and dlg.table.item(r, 0).data(0x0100) == name
               and tuple(dlg.table.item(r, 0).data(0x0101) or ()) == dlg.path)


def _type_attribute(dlg, name, text):
    dlg.table.item(_attribute_row(dlg, name), 1).setText(text)


def test_a_size_typed_in_the_attributes_window_resizes_the_component(qapp, model):
    """LenX typed as a plain value in the attributes window: the value was
    stored and the component stayed as it was, while the same value in the
    options resized it. Both redraw it the same now."""
    from views.dynamic_panel import AttributesDialog
    scene, history, win = model
    scene.selection.add(win)
    dlg = AttributesDialog(_Window(_Viewport(scene, history)))
    dlg.show_root(win, ())
    assert _xs(scene.mesh) == [0.0, 1.0, 2.0, 4.0]
    _type_attribute(dlg, "lenx", "150 cm")
    assert _xs(scene.mesh) == [0.0, 1.0, 2.5, 4.0]     # the opening follows
    assert dlg.table.item(_attribute_row(dlg, "lenx"), 2).text() == "150 cm"
    history.undo()                                     # one step
    assert _xs(scene.mesh) == [0.0, 1.0, 2.0, 4.0]


def test_a_place_typed_for_a_part_in_the_attributes_window_moves_it(qapp):
    """The same for a part inside: X and LenX typed for it, with no
    formula, place and size that part; its sibling stays."""
    from views.dynamic_panel import AttributesDialog
    scene = Scene()
    history = History(scene)
    root = Group(name="Mueble")
    root.component = True
    root.xform = QMatrix4x4()
    parts = []
    for name, x0 in (("Tabla", 0.0), ("Otra", 2.0)):
        g = Group(name=name)
        g.component = True
        g.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
        g.xform = QMatrix4x4()
        g.xform.translate(x0, 0, 0)
        parts.append(g)
    root.adopt(parts)
    history.execute(InsertGroupCommand(root))

    def spans():
        out = []
        for c in dlg.root.children:
            xs = [c.xform.map(v.position).x() for v in c.mesh.vertices]
            out.append((round(min(xs), 3), round(max(xs), 3)))
        return out

    dlg = AttributesDialog(_Window(_Viewport(scene, history)))
    dlg.show_root(root, ())
    assert dlg.make_dynamic()
    dlg.show_root(dlg.root, (0,))
    dlg.add_attribute("x")
    dlg.add_attribute("lenx")
    assert spans() == [(0.0, 1.0), (2.0, 3.0)]         # added: nothing moves
    _type_attribute(dlg, "x", "50 cm")
    assert spans() == [(0.5, 1.5), (2.0, 3.0)]
    _type_attribute(dlg, "lenx", "30 cm")
    assert spans() == [(0.5, 0.8), (2.0, 3.0)]


# ---- Every new message is translated ----------------------------------------------
def _messages():
    src = (ROOT / "views/dynamic_panel.py").read_text(encoding="utf-8")
    pat = r'\btr\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)'
    out = {"".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1)))
           for m in re.finditer(pat, src)}
    for f in (ROOT / "core/dynamic").glob("*.py"):
        t = f.read_text(encoding="utf-8")
        for fn in ("Msg", "N_"):
            for m in re.finditer(r'\b' + fn + r'\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)', t):
                out.add("".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))))
    out.discard("Copy {index}: {error}")          # a docstring's example
    return sorted(s for s in out if s)


@pytest.mark.parametrize("lang", sorted(p.stem for p in (ROOT / "i18n").glob("*.json")
                                        if p.stem != "en"))
def test_every_message_is_translated(lang):
    data = json.loads((ROOT / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
    missing = [m for m in _messages() if m not in data]
    assert not missing, f"{len(missing)} missing in {lang}: {missing[:3]}"


def test_properties_shows_the_options_of_the_selected_component(qapp):
    """In the real window: Properties ▸ Component options follows the
    selection, and Apply redraws the component in the document."""
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    try:
        vp = w.viewport
        scene = vp.scene
        _wall(scene.mesh)
        win = _window()
        vp.history.execute(InsertGroupCommand(win))
        scene.selection.clear()
        scene.selection.add(win)
        panel = w.tray.component_options
        w.tray.on_scene_changed()
        assert panel.group is win
        {o.name: x for o, x, _i in panel.rows}["lenx"].setText("130 cm")
        panel.apply()
        new = panel.group
        assert new is not win and new in scene.groups
        assert sorted({round(p.x(), 3) for p in openings.footprint(new)}) == [1.0, 2.3]
        vp.history.undo()
        assert win in scene.groups
    finally:
        w._saved_version = w.viewport.scene.version
        w.close()


# ---- Data from anywhere --------------------------------------------------------

def test_a_classic_part_inside_a_classic_part_is_read():
    win = _window(cut=False)
    inner = Group(name="Clásico")
    inner.mesh.add_face([V(0, 0, 0), V(9, 0, 0), V(9, 1, 0)])
    win.children[0].children = [inner]          # no matrix, in a plain part
    assert A.part_tree(win).base[0] == pytest.approx(9 / IN)
    new, _ev = A.redraw_group(win, {"hojas": 3.0})
    assert len(new.children[0].children) == 1


_BAD = [[1], "x", 5, {"definition_attributes": [1]},
        {"instance_attributes": "x", "definition_attributes": {"a": 1}},
        {"instance_attributes": {"²": 1, "_²_access": "VIEW"}},
        {"instance_attributes": {"_lenx_nominal": "nan", "copies": "inf",
                                 "copy": float("nan"), "x": float("inf"),
                                 "lenx": 10 ** 400}},
        {"instance_attributes": {"a": [1], "_a_access": "VIEW",
                                 "_b_formula": "a+{", "_c_formula": "a*2",
                                 "_c_access": "TEXTBOX", "_name": {"x": 1}}}]


@pytest.mark.parametrize("data", _BAD, ids=[str(i) for i in range(len(_BAD))])
def test_malformed_attributes_never_raise(data):
    g = _window(cut=False)
    g.ext = {KEY: data}
    is_dynamic(g)
    root = A.part_tree(g)
    O.options_of(root.attrs)
    g2 = _window(cut=False)
    g2.children[1].ext = {KEY: data}
    for m in (g, g2):
        new, _ev = A.redraw_group(m, {"hojas": 3.0})
        assert len(new.children) >= 2
        for c in new.children:
            assert all(abs(v) < 1e6 for v in c.xform.data())
    A.make_dynamic_tree(g, "Otro")


def test_the_panel_survives_what_it_cannot_read(monkeypatch):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from views import dynamic_panel as P
    scene = Scene()
    vp = _Viewport(scene, History(scene))
    panel = P.ComponentOptionsPanel(type("W", (), {"viewport": vp})())
    win = _window(cut=False)
    scene.groups.append(win)
    scene.selection.add(win)

    def boom(*_a):
        raise TypeError("odd data")
    monkeypatch.setattr(P.A, "part_in_context", boom)
    panel.refresh()                                  # no exception
    assert "odd data" in panel.status.text()
    assert not panel.apply_btn.isEnabled()


@pytest.mark.parametrize("nested", [False, True])
def test_too_many_copies_are_refused_and_nothing_changes(nested):
    from core.dynamic.document import DynamicError
    scene = Scene()
    vp = _Viewport(scene, History(scene))
    win = _window(cut=False)
    attrs = win.children[1].ext[KEY]["instance_attributes"]
    attrs["_copies_formula"] = "200" if nested else "20000"
    if nested:
        part = Group(name="Hijo")
        part.xform = QMatrix4x4()
        part.ext = {KEY: _data("Hijo", _copies_formula="200")}
        win.children[1].adopt([part])
    scene.groups.append(win)
    with pytest.raises(DynamicError, match="10000"):
        redraw_in_document(vp, win, {"hojas": 3.0})
    assert scene.groups == [win] and len(win.children) == 2
    assert not vp.history.undo_stack
    attrs["_copies_formula"] = "30"
    new, _p = redraw_in_document(vp, win, {"hojas": 3.0})
    assert len(new.children) == 32


# ---- What a redraw keeps ---------------------------------------------------------

def _photo():
    from core.image_plane import ImagePlane
    return ImagePlane("no-such-photo.png", V(0, 0, 0), V(1, 0, 0), V(0, 1, 0))


def _kept(g, o):
    for attr in ("name", "definition", "source", "layer", "ifc", "billboard",
                 "text3d", "hidden", "locked", "material", "exploded",
                 "component"):
        assert getattr(g, attr) == getattr(o, attr), attr
    assert len(g.images) == len(o.images)


def _dress(g):
    g.definition, g.source, g.layer = "Def " + g.name, "s.igz", "Capa"
    g.ifc, g.locked, g.hidden = {"class": "IfcWindow"}, True, True
    g.exploded = {"factor": 1.0, "mode": "x"}
    g.material = {"color": (1.0, 0.0, 0.0)}
    g.images = [_photo()]


def _uids(g):
    out = [g.uid]
    for c in g.children:
        out += _uids(c)
    return out


def test_a_redraw_keeps_every_property():
    win = _window(cut=False)
    for g in (win, *win.children):
        _dress(g)
    win.children[1].ext[KEY]["instance_attributes"].pop("_hidden_formula")
    win.children[0].explode_offset = (1.0, 2.0, 3.0)
    win.children[1].explode_offset = (1.0, 2.0, 3.0)
    new, _ev = A.redraw_group(win, {"hojas": 4.0})
    assert len(new.children) == 4
    _kept(new, win)
    for n, o in zip(new.children[:2], win.children):
        _kept(n, o)
    assert new.children[0].explode_offset == (1.0, 2.0, 3.0)
    # Its X is a formula: along X the redraw put it back assembled.
    assert new.children[1].explode_offset == (0.0, 2.0, 3.0)
    assert new.uid == win.uid
    assert [c.uid for c in new.children[:2]] == [c.uid for c in win.children]
    assert len(set(_uids(new))) == len(_uids(new))


def test_a_redraw_keeps_the_live_array_inside():
    from core.array import EditArrayCommand, can_edit, sources_of
    from core.array import MakeArrayCommand, move_recipe
    scene = Scene()
    vp = _Viewport(scene, History(scene))
    bar = Group(name="Barra")
    bar.mesh.add_face([V(0, 0, 0), V(.1, 0, 0), V(.1, .1, 0)])
    bar.xform = QMatrix4x4()
    scene.groups.append(bar)
    vp.history.execute(MakeArrayCommand([bar], move_recipe(V(.2, 0, 0), 2, "x")))
    arr = scene.groups.pop()
    win = _window(cut=False)
    win.adopt([*win.children, arr])
    t = QMatrix4x4()
    t.scale(2, 1, 1)
    win.xform = win.xform * t                      # scaled: its parts stretch
    new, _ev = A.redraw_group(win, {})
    got = new.children[-1]
    assert can_edit(got) and sources_of(got)[0] is got.children[0]
    scene.groups.append(new)
    vp.history.execute(EditArrayCommand(got, {"count": 3}))
    xs = [c.xform.column(3).x() for c in got.children]
    assert xs == pytest.approx([0, .2, .4, .6], abs=1e-5)
    # The array itself made the root of a dynamic component, and resized.
    root = A.make_dynamic_tree(arr)
    assert can_edit(root) and root.uid == arr.uid
    root.ext[KEY]["instance_attributes"]["_lenx_nominal"] = 0.5 / IN
    t2 = QMatrix4x4()
    t2.scale(2, 1, 1)
    root.xform = root.xform * t2
    wide, _ev = A.redraw_group(root, {})
    vp.history.execute(EditArrayCommand(wide, {"count": 3}))
    xs = [wide.xform.map(c.xform.map(V(0, 0, 0))).x() for c in wide.children]
    steps = [b - a for a, b in zip(xs, xs[1:])]
    assert steps == pytest.approx([.4] * 3, abs=1e-5)


def test_make_dynamic_keeps_every_property_and_the_hole():
    g = Group(name="Foto")
    g.mesh.add_face([V(3, 4, 5), V(5, 4, 5), V(5, 5, 5)])
    _dress(g)
    new = A.make_dynamic_tree(g)
    _kept(new, g)
    assert new.uid == g.uid
    # The photo stays where it was: new.xform * local == the old place.
    assert (new.xform.map(new.images[0].corners()[0])
            - g.images[0].corners()[0]).length() < 1e-5
    scene = Scene()
    _wall(scene.mesh)
    vp = _Viewport(scene, History(scene))
    win = _window()
    win.ext = {k: v for k, v in win.ext.items() if k != KEY}
    vp.history.execute(InsertGroupCommand(win))
    before = _state(scene.mesh)
    from core.dynamic.document import make_dynamic_in_document
    made = make_dynamic_in_document(vp, win)
    assert openings.made(made) is not None and made.uid == win.uid
    assert _state(scene.mesh) == before
    vp.history.undo()
    assert scene.groups == [win] and _state(scene.mesh) == before
    vp.history.redo()
    assert _state(scene.mesh) == before


def test_make_dynamic_of_one_copy_leaves_the_other_its_parts():
    scene = Scene()
    vp = _Viewport(scene, History(scene))
    a = Group(name="Mesa")
    leg = Group(name="Pata")
    leg.xform = QMatrix4x4()
    leg.mesh.add_face([V(1, 1, 0), V(2, 1, 0), V(2, 2, 0)])
    a.adopt([leg])
    from core.dynamic.document import make_dynamic_in_document
    from core.group import copy_group
    b = copy_group(a, V(5, 0, 0))
    scene.groups += [a, b]
    new = make_dynamic_in_document(vp, a)
    assert new.mesh is not b.mesh                   # the axes moved: its own
    assert b.children[0].xform == QMatrix4x4()


# ---- Each size its own definition -------------------------------------------------

def _places(g):
    return [(c.name, tuple(round(v, 4) for v in c.xform.data()))
            for c in g.children]


def test_editing_a_redrawn_copy_leaves_the_other_alone():
    from core.group import copy_group
    from core.history import MoveGroupCommand
    scene = Scene()
    vp = _Viewport(scene, History(scene))
    a = _window(cut=False)
    b = copy_group(a, V(5, 0, 0))
    c = copy_group(a, V(9, 0, 0))
    scene.groups += [a, b, c]
    new, _p = redraw_in_document(vp, a, {"hojas": 3.0})
    assert new.mesh is not b.mesh and b.mesh is c.mesh
    before = _places(b)
    scene.begin_group_edit(new)
    vp.history.execute(MoveGroupCommand(new.children[-1], V(.1, 0, 0)))
    scene.end_group_edit()
    assert _places(b) == before and _places(c) == before
    # The two that are still the same component keep sharing.
    scene.begin_group_edit(b)
    vp.history.execute(MoveGroupCommand(b.children[-1], V(.1, 0, 0)))
    scene.end_group_edit()
    assert _places(c) == _places(b) != before
    assert len(new.children) == 3


def test_copies_of_a_part_with_parts_share_only_what_is_alike():
    """A shelf copied along, each holding a bar; in one variant the bar's
    place depends on which copy it is."""
    for formula, alike in (("10", True), ("parent!copy*2", False)):
        root = Group(name="Mueble")
        shelf = Group(name="Balda")
        bar = Group(name="Barra")
        bar.mesh.add_face([V(0, 0, 0), V(.1, 0, 0), V(.1, .1, 0)])
        bar.xform = QMatrix4x4()
        bar.ext = {KEY: _data("Barra", _x_formula=formula)}
        shelf.adopt([bar])
        shelf.ext = {KEY: _data("Balda", _copies_formula="3",
                                _z_formula="copy*10")}
        root.adopt([shelf])
        root.ext = {KEY: _data("Mueble", a=1.0)}
        new, _ev = A.redraw_group(root, {})
        meshes = {id(s.mesh) for s in new.children}
        assert len(new.children) == 4
        assert len(meshes) == (1 if alike else 4)
        assert all(s.children[0].mesh is bar.mesh for s in new.children)
        # Redrawn again with nothing changed: the same definition.
        again, _ev = A.redraw_group(new, {})
        assert again.mesh is new.mesh
        assert [s.mesh for s in again.children] == [s.mesh for s in new.children]


# ---- A footprint of another rule ---------------------------------------------------

@pytest.mark.parametrize("theirs_first", [False, True])
def test_a_replaced_footprint_rule_keeps_the_holes(model, monkeypatch, theirs_first):
    """An extension may replace ``openings.footprint``: the holes cut
    before it was installed (or with it, once removed) stay."""
    from core.history import MoveGroupCommand
    core_rule = openings.footprint

    def none(_group):
        return None

    def tall(group):
        fp = core_rule(group)
        return [p + V(0, 0, -.2) if p.z() < 1 else p for p in fp]
    tall.__module__ = none.__module__ = "some_extension"
    scene, history, win = model
    holes = lambda: sum(len(f.hole_loops) for f in scene.mesh.faces)  # noqa: E731
    if theirs_first:
        monkeypatch.setattr(openings, "footprint", tall)
        history.execute(MoveGroupCommand(win, V(.5, 0, 0)))
        monkeypatch.setattr(openings, "footprint", core_rule)
    else:
        monkeypatch.setattr(openings, "footprint", none)
    openings._SHAPES.clear()                          # as after reopening
    before = _state(scene.mesh)
    assert holes() == 2
    history.execute(InsertGroupCommand(_window(x=40, cut=False)))
    assert _state(scene.mesh) == before
    # Moved, it is cut again by the rule in use.
    history.execute(MoveGroupCommand(win, V(.5, 0, 0)))
    assert holes() == (2 if theirs_first else 0)


def test_a_footprint_off_the_base_plane_is_followed_in_height(model, monkeypatch):
    """A rule whose plane stands up: growing in height is a change too."""
    scene, history, win = model
    size = [1.0]

    def upright(_group):
        return [V(.5, 0, .5), V(1, 0, .5), V(1, 0, .5 + size[0]),
                V(.5, 0, .5 + size[0])]
    upright.__module__ = "some_extension"
    monkeypatch.setattr(openings, "footprint", upright)
    monkeypatch.setattr(openings, "_frame", lambda g: QMatrix4x4())
    openings._SHAPES.clear()
    one = openings._shape(win)
    size[0] = 2.0
    openings._SHAPES.clear()
    assert openings._shape(win) != one
