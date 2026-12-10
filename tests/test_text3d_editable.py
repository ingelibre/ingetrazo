# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A 3D text stays text (#731): painting its letters keeps it editable and
the paint survives a re-edit, and Properties edits its letters, font and
sizes in place, one undo step per change."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import hashlib  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtGui import QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.history import EditText3DCommand, History  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.text3d import (_face_kind, letters_fingerprint,  # noqa: E402
                         make_text_group, text_is_pristine, text_params)

_app = QApplication.instance() or QApplication([])

RED = [1.0, 0.0, 0.0]
BLUE = [0.0, 0.0, 1.0]


def _paint(letter, kind, color):
    for f in letter.mesh.faces:
        if _face_kind(f) == kind:
            f.attrs["color"] = list(color)


def _colors(letter, kind):
    return {tuple(f.attrs.get("color") or ()) for f in letter.mesh.faces
            if _face_kind(f) == kind}


# ---- Core -------------------------------------------------------------------

def test_the_fingerprint_matches_the_one_older_versions_stored():
    """Documents saved before #731 carry a fingerprint that counted paint;
    on freshly generated (unpainted) letters the new one must be equal, or
    every older text would stop being editable."""
    g = make_text_group(text_params("Yanque", "Sans"))
    parts = []
    for k in g.children:
        m = k.mesh
        cloud = sorted((round(v.position.x(), 4), round(v.position.y(), 4),
                        round(v.position.z(), 4)) for v in m.vertices)
        paint = sorted(json.dumps({
            "color": None, "mat": None, "texture": False, "back": False,
        }, sort_keys=True) for _f in m.faces)
        parts.append([k.name, len(m.faces), len(m.edges), cloud, paint])
    old = hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:16]
    assert letters_fingerprint(g.children) == old == g.text3d["hash"]


def test_a_painted_text_stays_text_and_a_re_edit_keeps_the_paint():
    scene = Scene()
    history = History(scene)
    g = make_text_group(text_params("Ab", "Sans"))
    scene.groups.append(g)
    _paint(g.children[0], "front", RED)
    _paint(g.children[1], "front", BLUE)
    _paint(g.children[1], "side", RED)
    assert text_is_pristine(g)

    history.execute(EditText3DCommand(g, text_params("Abcd", "Sans")))
    a, b, c, d = g.children
    assert _colors(a, "front") == {tuple(RED)}
    assert _colors(a, "side") == {()}                  # never painted
    assert _colors(b, "front") == {tuple(BLUE)}
    assert _colors(b, "side") == {tuple(RED)}
    # Letters past the old end take the last old letter's paint.
    assert _colors(c, "front") == _colors(d, "front") == {tuple(BLUE)}
    assert text_is_pristine(g)                         # still text

    history.undo()
    assert [k.name for k in g.children] == ["A", "b"]
    assert _colors(g.children[1], "front") == {tuple(BLUE)}


def test_a_re_edit_carries_a_letter_material_and_drops_texture_uvw():
    scene = Scene()
    history = History(scene)
    g = make_text_group(text_params("A", "Sans"))
    scene.groups.append(g)
    letter = g.children[0]
    letter.material = "Ladrillo"
    for f in letter.mesh.faces:
        if _face_kind(f) == "front":
            f.attrs["texture"] = {"path": "brick.png", "sw": 1.0, "sh": 1.0,
                                  "uvw": [[0, 0, 0]] * len(f.vertices)}
    history.execute(EditText3DCommand(
        g, text_params("A", "Sans", height=0.5)))
    new = g.children[0]
    assert new.material == "Ladrillo"
    fronts = [f for f in new.mesh.faces if _face_kind(f) == "front"]
    assert fronts and all(f.attrs["texture"]["path"] == "brick.png"
                          and "uvw" not in f.attrs["texture"] for f in fronts)


def test_a_reshaped_letter_still_makes_the_text_plain():
    g = make_text_group(text_params("Ab", "Sans"))
    v = g.children[0].mesh.vertices[0]
    g.children[0].mesh.move_vertex(v, QVector3D(0.0, 0.0, 0.01))
    assert not text_is_pristine(g)


# ---- Properties -------------------------------------------------------------

@pytest.fixture
def window():
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    yield w
    w._saved_version = w.viewport.scene.version   # no "save?" modal
    w.close()


def _panel(window):
    from views.tray import EntityInfoPanel
    panel = window.findChild(EntityInfoPanel)
    panel.refresh()
    return panel


def _text(window, text="Hola"):
    scene = window.viewport.scene
    g = make_text_group(text_params(text, "Sans", height=0.25,
                                    thickness=0.05))
    scene.groups.append(g)
    scene.select([g])
    return g


def test_properties_shows_the_text_fields(window):
    g = _text(window)
    panel = _panel(window)
    assert panel._text3d is g and not panel._text3d_row.isHidden()
    assert panel._text3d_row.isEnabled()
    assert panel._t3d_text.text() == "Hola"
    assert panel._t3d_bold.isChecked() and not panel._t3d_italic.isChecked()
    assert panel._t3d_height.value() == pytest.approx(0.25)
    assert panel._t3d_depth.value() == pytest.approx(0.05)


def test_properties_edits_the_text_in_one_undo_step_each(window):
    g = _text(window)
    panel = _panel(window)
    history = window.viewport.history

    panel._t3d_text.setText("Hola mundo")
    panel._t3d_text.editingFinished.emit()
    assert g.text3d["text"] == "Hola mundo"
    assert "".join(k.name for k in g.children) == "Holamundo"
    assert g.name == "Hola mundo"

    panel._t3d_height.setValue(0.5)
    assert g.text3d["height"] == pytest.approx(0.5)
    panel._t3d_italic.setChecked(True)
    assert g.text3d["italic"] is True
    panel._t3d_depth.setValue(0.0)
    assert g.text3d["thickness"] == 0.0
    assert all(_face_kind(f) == "front"
               for k in g.children for f in k.mesh.faces)

    history.undo()                                     # thickness
    history.undo()                                     # italic
    assert g.text3d["italic"] is False
    history.undo()                                     # height
    history.undo()                                     # text
    assert g.text3d["text"] == "Hola"
    panel.refresh()
    assert panel._t3d_text.text() == "Hola"


def test_a_blank_text_field_keeps_the_letters(window):
    g = _text(window)
    kids = list(g.children)
    panel = _panel(window)
    panel._t3d_text.setText("   ")
    panel._t3d_text.editingFinished.emit()
    assert g.text3d["text"] == "Hola" and g.children == kids
    assert panel._t3d_text.text() == "Hola"


def test_a_painted_text_stays_editable_in_properties(window):
    g = _text(window)
    _paint(g.children[0], "front", RED)
    panel = _panel(window)
    assert panel._text3d_row.isEnabled()
    panel._t3d_text.setText("Hala")
    panel._t3d_text.editingFinished.emit()
    assert _colors(g.children[0], "front") == {tuple(RED)}


def test_a_reshaped_text_greys_the_fields_and_says_why(window):
    from core.i18n import tr
    g = _text(window)
    v = g.children[0].mesh.vertices[0]
    g.children[0].mesh.move_vertex(v, QVector3D(0.0, 0.0, 0.01))
    panel = _panel(window)
    assert not panel._text3d_row.isHidden()
    assert not panel._text3d_row.isEnabled()
    assert tr("This text's letters were edited by hand, so it can no "
              "longer be regenerated as text.") in panel._label.text()


def test_a_plain_group_shows_no_text_fields(window):
    from core.group import Group
    from core.mesh import Mesh
    m = Mesh()
    m.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0), QVector3D(1, 1, 0)])
    g = Group(m, name="Caja")
    window.viewport.scene.groups.append(g)
    window.viewport.scene.select([g])
    panel = _panel(window)
    assert panel._text3d is None and panel._text3d_row.isHidden()


@pytest.mark.parametrize("lang", ["en", "es", "fr", "de", "ru"])
def test_the_text_fields_keep_properties_narrow(lang):
    """Properties shares the right-hand dock: with a 3D text selected it
    must still fit the trays' 245 px floor (test_trays_stay_narrow), in
    the languages with the longest captions too."""
    from core.i18n import current_language, set_language
    from views.main_window import MainWindow
    from views.tray import EntityInfoPanel
    before = current_language()
    set_language(lang)
    try:
        w = MainWindow()
        w.show()
        try:
            _text(w, "IngeTrazo editable")
            panel = w.findChild(EntityInfoPanel)
            panel.refresh()
            _app.processEvents()
            assert not panel._text3d_row.isHidden()
            assert panel.minimumSizeHint().width() <= 245
        finally:
            w._saved_version = w.viewport.scene.version
            w.close()
    finally:
        set_language(before)
