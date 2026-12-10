# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Document templates (#221): the ready-made ones, the user's own (.igz
in the data folder), the default one File ▸ New and the start of the app
begin from, and the windows that pick and save them."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from core import scale_figure, templates

if QApplication.instance() is None:
    QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """The user's templates in a folder of the test's own, and no default
    template left over from another test."""
    where = tmp_path / "templates"
    monkeypatch.setattr(templates, "templates_dir", lambda: where)
    templates.set_default(None)
    templates.set_show_at_start(True)
    st = QSettings()
    st.remove(templates.PINNED_KEY)
    for key in (*templates.GROUP_KEYS.values(), templates.RECENT_VIEW_KEY):
        st.remove(key)
    st.setValue(scale_figure.KEY_ON, "1")
    yield where
    st.remove(templates.PINNED_KEY)
    for key in (*templates.GROUP_KEYS.values(), templates.RECENT_VIEW_KEY):
        st.remove(key)
    templates.set_default(None)
    templates.set_show_at_start(True)
    st.setValue(scale_figure.KEY_ON, "1")


@pytest.fixture
def win():
    from views.main_window import MainWindow
    w = MainWindow()
    yield w
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()


def _has_figure(scene) -> bool:
    return any(scale_figure.is_marked(g) for g in scene.groups)


def _layer_names(scene) -> list[str]:
    return [ly.name for ly in scene.layers]


def _builtin(name: str):
    return templates.find(templates.BUILTIN_PREFIX + name)


# ---- core/templates.py ---------------------------------------------------------

def test_the_ready_made_ones_are_there_with_their_units():
    keys = [t.key for t in templates.BUILTIN]
    assert len(keys) == len(set(keys)) == 5
    units = {t.key.split(":")[1]: templates.units_of(t)["length"]
             for t in templates.BUILTIN}
    assert units == {"architecture": "m", "construction": "cm",
                     "urban": "m", "small_parts": "mm",
                     "imperial": "ft-in-frac"}


def test_no_template_means_the_units_for_new_documents():
    from core import units
    assert templates.units_of(None) == units.new_document_units()
    assert templates.wants_figure(None) is None
    assert templates.default_template() is None


def test_a_saved_template_is_an_igz_with_its_name_beside_it(folder):
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Interiores cm",
                                     "Mis capas de siempre")
    assert t.path.parent == folder and t.path.suffix == ".igz"
    assert t.path.is_file() and t.path.with_suffix(".json").is_file()
    listed, = templates.user_templates()
    assert (listed.key, listed.name, listed.description) == (
        t.key, "Interiores cm", "Mis capas de siempre")
    assert templates.find(t.key) == listed


def test_saving_under_the_same_name_replaces_it():
    from core.scene import Scene
    a = templates.save_user_template(Scene(), "Taller")
    b = templates.save_user_template(Scene(), "TALLER", "otra vez")
    assert a.path == b.path
    only, = templates.user_templates()
    assert only.description == "otra vez"


def test_an_empty_name_is_refused():
    from core.scene import Scene
    with pytest.raises(ValueError):
        templates.save_user_template(Scene(), "   ")


def test_rename_keeps_the_file_and_refuses_a_taken_name():
    from core.scene import Scene
    a = templates.save_user_template(Scene(), "Uno")
    templates.save_user_template(Scene(), "Dos")
    renamed = templates.rename_user_template(a, "Tres")
    assert renamed.path == a.path and renamed.key == a.key
    assert [t.name for t in templates.user_templates()] == ["Dos", "Tres"]
    with pytest.raises(FileExistsError):
        templates.rename_user_template(renamed, "dos")


def test_deleting_the_default_one_goes_back_to_a_plain_new():
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Borrar")
    templates.set_default(t.key)
    assert templates.default_template() == t
    templates.delete_user_template(t)
    assert not t.path.exists() and not t.path.with_suffix(".json").exists()
    assert templates.default_key() == ""


def test_a_default_whose_file_is_gone_is_no_default():
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Perdida")
    templates.set_default(t.key)
    t.path.unlink()
    assert templates.default_template() is None


def test_a_hand_copied_igz_counts_with_its_file_name(folder):
    from core.scene import Scene
    from formats import igz
    folder.mkdir(parents=True)
    igz.save_scene(Scene(), folder / "copiada.igz")
    t, = templates.user_templates()
    assert t.name == "copiada"


def test_ready_made_ones_cannot_be_renamed_or_deleted():
    t = _builtin("architecture")
    with pytest.raises(ValueError):
        templates.rename_user_template(t, "x")
    with pytest.raises(ValueError):
        templates.delete_user_template(t)


# ---- File ▸ New and the window -------------------------------------------------

def test_file_new_without_a_default_is_what_it_always_was(win):
    win._on_new()
    scene = win.viewport.scene
    assert scene.units["length"] == "m"
    assert _has_figure(scene)
    assert not win._is_dirty()


def test_file_new_starts_from_the_default_ready_made_one(win):
    templates.set_default(templates.BUILTIN_PREFIX + "small_parts")
    win._on_new()
    scene = win.viewport.scene
    assert scene.units["length"] == "mm"
    assert scene.dimension_style["units"] == "mm"
    assert not _has_figure(scene)
    assert win.viewport.camera.distance == pytest.approx(0.6)
    assert not win._is_dirty()
    assert win._doc_is_blank(), "a file opened now takes its place"


def test_the_plus_tab_starts_from_the_default_one_too(win):
    templates.set_default(templates.BUILTIN_PREFIX + "construction")
    win.viewport.scene.version += 1         # the first one is in use
    win._saved_version = -1
    before = len(win._documents)
    win._on_new_tab()
    assert len(win._documents) == before + 1
    assert win.viewport.scene.units["length"] == "cm"


def test_construction_brings_its_layers_in_the_language_shown(win):
    from core.i18n import tr
    win.new_from_template(_builtin("construction"))
    names = _layer_names(win.viewport.scene)
    for english in ("Structure", "Walls", "Services", "Carpentry"):
        assert tr(english) in names
    assert not win._is_dirty()


def test_architecture_has_the_figure_even_with_it_off_in_preferences(win):
    QSettings().setValue(scale_figure.KEY_ON, "0")
    win.new_from_template(_builtin("architecture"))
    scene = win.viewport.scene
    assert _has_figure(scene)
    assert scene.display_style.name == "Architectural"


def test_urban_planning_looks_from_high_and_far(win):
    import math
    win.new_from_template(_builtin("urban"))
    cam = win.viewport.camera
    assert cam.distance == pytest.approx(250.0)
    assert cam.pitch == pytest.approx(math.radians(55.0))
    assert not _has_figure(win.viewport.scene)


def test_a_template_of_yours_comes_back_as_a_new_untitled_document(win):
    from core.layers import Layer
    scene = win.viewport.scene
    scene.layers.append(Layer("Mobiliario fijo"))
    scene.version += 1
    saved = win.save_as_template("Mi oficina", "capas de la oficina")
    assert saved is not None and saved.path.is_file()
    # The document saved as a template is still the same, unsaved one.
    assert win._current_path is None and win._is_dirty()
    win.new_from_template(saved)
    new = win.viewport.scene
    assert new is not scene
    assert "Mobiliario fijo" in _layer_names(new)
    assert win._current_path is None, "never the template file itself"
    assert not win._is_dirty()
    assert str(saved.path.resolve()) not in win._recent_paths()


def test_a_template_of_yours_as_the_default_one(win):
    from core.layers import Layer
    win.viewport.scene.layers.append(Layer("Capa base"))
    win.save_as_template("Base", default=True)
    win.viewport.scene.version += 1
    win._on_new()
    assert "Capa base" in _layer_names(win.viewport.scene)
    assert not win._is_dirty()


def test_a_damaged_template_gives_a_plain_document(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Rota")
    t.path.write_bytes(b"not a document")
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    win.new_from_template(t)
    assert _has_figure(win.viewport.scene)
    assert win._current_path is None


def test_the_start_uses_the_default_template_and_skips_the_units_question(
        win, monkeypatch):
    asked = []
    import views.units_start_dialog as usd
    monkeypatch.setattr(usd, "offer_at_start", lambda w: asked.append(w))
    templates.set_default(templates.BUILTIN_PREFIX + "small_parts")
    assert win.start_from_default_template()
    assert win.viewport.scene.units["length"] == "mm"
    win.offer_units_at_start()
    assert asked == []


def test_the_start_without_a_default_changes_nothing(win, monkeypatch):
    asked = []
    import views.units_start_dialog as usd
    monkeypatch.setattr(usd, "offer_at_start", lambda w: asked.append(w))
    assert not win.start_from_default_template()
    win.offer_units_at_start()
    assert asked == [win]


def test_the_file_menu_has_both_entries(win):
    from PySide6.QtWidgets import QMenu
    from core.i18n import tr
    top = win.menuBar().actions()
    menu, = [m for m in win.findChildren(QMenu)
             if m.title() == tr("File") and m.menuAction() in top]
    texts = [a.text() for a in menu.actions()]
    i = texts.index(tr("New"))
    assert texts[i + 1] == tr("New from Template…")
    assert tr("Save as Template…") in texts


# ---- The windows -----------------------------------------------------------------

def test_the_dialog_shows_the_ready_made_ones_and_says_when_you_have_none():
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog()
    assert dlg.builtin_list.count() == 5
    assert dlg.user_list.isHidden() and not dlg.empty_note.isHidden()
    assert dlg.chosen() == templates.BUILTIN[0]
    dlg.deleteLater()


def test_the_dialog_sets_and_clears_the_default_one():
    from core.scene import Scene
    from views.templates_dialog import TemplatesDialog
    mine = templates.save_user_template(Scene(), "Propia", "la mía")
    dlg = TemplatesDialog()
    assert dlg.user_list.count() == 1 and dlg.empty_note.isHidden()
    assert dlg.select_key(mine.key)
    assert dlg.chosen() == mine
    assert dlg.builtin_list.currentItem() is None, "one picked at a time"
    assert dlg.description.text() == "la mía"
    dlg.default_box.setChecked(True)
    dlg.accept()
    assert templates.default_key() == mine.key
    dlg = TemplatesDialog()
    assert dlg.chosen() == mine, "opens on the default one"
    assert dlg.default_box.isChecked()
    dlg.default_box.setChecked(False)
    dlg.accept()
    assert templates.default_key() == ""


def test_the_dialog_renames_and_deletes_yours():
    from core.scene import Scene
    from views.templates_dialog import TemplatesDialog
    mine = templates.save_user_template(Scene(), "Vieja")
    dlg = TemplatesDialog()
    assert dlg.rename(mine, "Nueva")
    assert dlg.user_list.item(0).text() == "Nueva"
    assert dlg.delete(templates.user_templates()[0], ask=False)
    assert dlg.user_list.isHidden()
    dlg.deleteLater()


def test_every_ready_made_one_has_a_picture():
    from views.templates_dialog import PICTURE, builtin_picture
    for t in templates.BUILTIN:
        pix = builtin_picture(t)
        assert not pix.isNull()
        assert pix.deviceIndependentSize().toSize() == PICTURE


def test_the_save_dialog_wants_a_name(monkeypatch):
    from views.templates_dialog import SaveTemplateDialog
    dlg = SaveTemplateDialog()
    dlg.accept()
    assert dlg.result() == 0 and not dlg.error.isHidden()
    dlg.name.setText("  Planta  ")
    dlg.desc.setPlainText("algo")
    dlg.default_box.setChecked(True)
    dlg.accept()
    assert dlg.result() == 1
    assert dlg.values() == ("Planta", "algo", True)


def test_preferences_choose_the_default_template(win):
    from views.preferences_dialog import PreferencesDialog
    dlg = PreferencesDialog(win)
    combo = dlg._default_template
    assert combo.currentData() == ""
    assert combo.count() == 1 + len(templates.BUILTIN)
    combo.setCurrentIndex(combo.findData(
        templates.BUILTIN_PREFIX + "imperial"))
    dlg.accept()
    assert templates.default_key() == templates.BUILTIN_PREFIX + "imperial"
    dlg.deleteLater()


# ---- The templates window at startup ------------------------------------------

@pytest.fixture
def start_dialog(monkeypatch):
    """The templates window at startup, answered without showing it: set
    ``answer["key"]`` to pick that template, leave it None to cancel."""
    from views import templates_dialog as td
    answer = {"key": None, "shown": 0, "untick": False}

    def fake_exec(dlg):
        answer["shown"] += 1
        if answer["untick"]:
            dlg.start_box.setChecked(False)
        if answer["key"] is None:
            dlg.reject()
            return 0
        dlg.select_key(answer["key"])
        dlg.accept()
        return 1
    monkeypatch.setattr(td.TemplatesDialog, "exec", fake_exec)
    return answer


@pytest.fixture
def units_asked(monkeypatch):
    asked = []
    import views.units_start_dialog as usd
    monkeypatch.setattr(usd, "offer_at_start", lambda w: asked.append(w))
    return asked


def test_the_templates_window_is_on_at_start_until_unticked():
    assert templates.show_at_start()
    templates.set_show_at_start(False)
    assert not templates.show_at_start()


def test_the_start_offers_the_templates_instead_of_the_units(
        win, start_dialog, units_asked):
    start_dialog["key"] = templates.BUILTIN_PREFIX + "small_parts"
    win.offer_start_choice()
    assert start_dialog["shown"] == 1 and units_asked == []
    assert win.viewport.scene.units["length"] == "mm"
    assert len(win._documents) == 1, "it replaces the untouched first one"
    assert not win._is_dirty()


def test_cancel_at_start_keeps_the_plain_document(
        win, start_dialog, units_asked):
    win.offer_start_choice()
    assert start_dialog["shown"] == 1 and units_asked == []
    assert _has_figure(win.viewport.scene)
    assert templates.show_at_start(), "cancel does not turn it off"


def test_unticking_it_at_start_turns_it_off_for_the_next_time(
        win, start_dialog, units_asked):
    start_dialog["untick"] = True
    win.offer_start_choice()
    assert not templates.show_at_start()
    win.offer_start_choice()
    assert start_dialog["shown"] == 1, "not shown again"
    assert units_asked == [win], "the units question is back"


def test_the_file_menu_window_can_turn_it_back_on():
    from views.templates_dialog import TemplatesDialog
    templates.set_show_at_start(False)
    dlg = TemplatesDialog()
    assert not dlg.start_box.isChecked()
    dlg.start_box.setChecked(True)
    dlg.reject()
    assert templates.show_at_start()


def test_no_templates_window_over_a_file_opened_at_start(
        win, start_dialog, units_asked, tmp_path):
    win._doc.path = tmp_path / "casa.igz"
    win.offer_start_choice()
    assert start_dialog["shown"] == 0


def test_preferences_turn_the_start_window_off_and_restore_it(win):
    from views.preferences_dialog import PreferencesDialog
    dlg = PreferencesDialog(win)
    assert dlg._templates_at_start.isChecked()
    dlg._templates_at_start.setChecked(False)
    dlg.accept()
    assert not templates.show_at_start()
    dlg = PreferencesDialog(win)
    assert not dlg._templates_at_start.isChecked()
    dlg._default_template.setCurrentIndex(1)
    dlg.restore_defaults()
    assert dlg._templates_at_start.isChecked()
    assert dlg._default_template.currentData() == ""
    dlg.deleteLater()


# ---- Pinned first, loading one and saving a copy --------------------------

def _names():
    return [t.name for t in templates.user_templates()]


def test_pinned_ones_come_first_then_the_rest_by_name():
    from core.scene import Scene
    for n in ("Alfa", "Beta", "Gamma", "Delta"):
        templates.save_user_template(Scene(), n)
    assert _names() == ["Alfa", "Beta", "Delta", "Gamma"]
    gamma = templates.find_by_name("Gamma")
    beta = templates.find_by_name("Beta")
    templates.set_pinned(gamma, True)
    templates.set_pinned(beta, True)
    assert _names() == ["Beta", "Gamma", "Alfa", "Delta"]
    templates.set_pinned(gamma, False)
    assert _names() == ["Beta", "Alfa", "Delta", "Gamma"]


def test_a_pin_survives_a_rename_and_goes_with_a_delete():
    from core.scene import Scene
    templates.save_user_template(Scene(), "Zeta")
    z = templates.save_user_template(Scene(), "Zulu")
    templates.set_pinned(z, True)
    renamed = templates.rename_user_template(z, "Aaa")
    assert templates.is_pinned(renamed)
    templates.delete_user_template(renamed)
    assert templates.pinned_keys() == []


def test_a_copy_saved_elsewhere_loads_back_with_its_name(tmp_path):
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Oficina", "Mis capas")
    copy = templates.export_user_template(t, tmp_path / "llevar" / "x")
    assert copy.suffix == ".igz" and copy.is_file()
    templates.delete_user_template(t)
    assert templates.user_templates() == []
    back = templates.import_user_template(copy)
    assert (back.name, back.description) == ("Oficina", "Mis capas")
    assert back.path.parent == templates.templates_dir()
    assert copy.is_file(), "the file loaded is not moved"


def test_any_document_loads_as_a_template_named_after_its_file(tmp_path):
    from core.scene import Scene
    from formats import igz
    doc = tmp_path / "Casa tipo.igz"
    igz.save_scene(Scene(), doc)
    t = templates.import_user_template(doc)
    assert t.name == "Casa tipo"
    with pytest.raises(FileExistsError):
        templates.import_user_template(doc)
    again = templates.import_user_template(doc, replace=True)
    assert again.key == t.key and len(templates.user_templates()) == 1


def test_a_file_that_is_no_document_is_refused(tmp_path):
    bad = tmp_path / "nota.igz"
    bad.write_text("hola", encoding="utf-8")
    with pytest.raises(ValueError):
        templates.import_user_template(bad)
    assert templates.user_templates() == []


def test_the_dialog_loads_pins_and_saves_a_copy(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from core.scene import Scene
    from formats import igz
    from views.templates_dialog import TemplatesDialog
    templates.save_user_template(Scene(), "Antes")
    doc = tmp_path / "Traida.igz"
    igz.save_scene(Scene(), doc)
    dlg = TemplatesDialog()
    assert dlg.load_button.isVisibleTo(dlg)
    assert dlg.load_template(str(doc))
    assert dlg.chosen().name == "Traida", "the one loaded is picked"
    assert [dlg.user_list.item(i).text()
            for i in range(dlg.user_list.count())] == ["Antes", "Traida"]
    dlg.pin(dlg.chosen(), True)
    assert dlg.user_list.item(0).text() == "Traida"
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: warned.append(a))
    bad = tmp_path / "mal.igz"
    bad.write_bytes(b"nada")
    assert not dlg.load_template(str(bad)) and warned
    assert dlg.export(dlg.chosen(), str(tmp_path / "copia.igz"))
    assert (tmp_path / "copia.igz").is_file()
    dlg.deleteLater()


def test_the_first_start_fills_the_screen_and_later_ones_come_back_as_left():
    from views.main_window import MainWindow
    st = QSettings()
    kept = st.value("ui/window_geometry")
    st.remove("ui/window_geometry")
    try:
        first = MainWindow()
        assert first.starts_maximized
        st.setValue("ui/window_geometry", first.saveGeometry())
        first.deleteLater()
        later = MainWindow()
        assert not later.starts_maximized
        later.deleteLater()
    finally:
        if kept is None:
            st.remove("ui/window_geometry")
        else:
            st.setValue("ui/window_geometry", kept)


# ---- The recent files in the window shown at startup ------------------------

@pytest.fixture
def recent(tmp_path):
    """Three documents on the recent list (one of them since deleted)."""
    from core import recent_files
    from core.scene import Scene
    from formats import igz
    st = QSettings()
    kept = st.value(recent_files.KEY)
    docs = []
    for n in ("Obra A", "Obra B", "Borrada"):
        d = tmp_path / f"{n}.igz"
        igz.save_scene(Scene(), d)
        docs.append(str(d.resolve()))
    st.setValue(recent_files.KEY, docs)
    (tmp_path / "Borrada.igz").unlink()
    yield [Path(d) for d in docs[:2]]
    if kept is None:
        st.remove(recent_files.KEY)
    else:
        st.setValue(recent_files.KEY, kept)


def _texts(lst):
    return [lst.item(i).text() for i in range(lst.count())]


def test_the_start_window_shows_the_recent_files_still_there(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    assert dlg.windowTitle() != TemplatesDialog().windowTitle()
    assert _texts(dlg.recent_list) == ["Obra A", "Obra B"]
    assert dlg.recent_list.isVisibleTo(dlg)
    assert dlg.chosen() is not None, "a template is still picked first"
    dlg.recent_list.setCurrentRow(1)
    assert dlg.chosen() is None and dlg.chosen_file() == recent[1]
    assert not dlg.default_box.isEnabled()
    dlg.accept()
    assert dlg.result() and templates.default_key() == ""
    dlg.deleteLater()


def test_file_new_from_template_has_no_recent_row(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog()
    assert dlg.recent_list.count() == 0
    assert not dlg.recent_list.isVisibleTo(dlg)
    assert not dlg.recent_heading.isVisibleTo(dlg)
    dlg.deleteLater()


def test_a_recent_file_comes_off_the_list_and_stays_on_disk(recent):
    from core import recent_files
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    dlg.forget_recent(recent[0])
    assert _texts(dlg.recent_list) == ["Obra B"]
    assert recent[0].is_file()
    assert str(recent[0]) not in recent_files.paths()
    dlg.clear_recent()
    assert recent_files.paths() == [] and recent[1].is_file()
    assert not dlg.recent_list.isVisibleTo(dlg)
    dlg.deleteLater()


def _ticks(menu):
    return {a.text(): a for a in menu.actions() if a.isCheckable()}


def test_each_group_is_turned_on_and_off_from_the_wheel(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    dlg.recent_list.setCurrentRow(0)
    menu = dlg.options_menu()
    ticks = _ticks(menu)
    assert [ticks[n].isChecked() for n in
            ("Ready-made", "Your templates", "Recent files")] == [True] * 3
    ticks["Recent files"].trigger()
    assert not dlg.recent_list.isVisibleTo(dlg)
    assert not dlg.recent_heading.isVisibleTo(dlg)
    assert dlg.chosen_file() is None and dlg.chosen() is not None, \
        "what went out of sight is not what Create starts from"
    assert not ticks["List"].isEnabled(), "nothing to list"
    ticks["Ready-made"].trigger()
    assert not dlg.builtin_list.isVisibleTo(dlg)
    assert not ticks["Your templates"].isEnabled(), "the last one stays"
    dlg.show_group("user", False)
    assert dlg.shown_groups() == ["user"]
    dlg.deleteLater()

    again = TemplatesDialog(at_start=True)
    assert again.shown_groups() == ["user"], "kept for the next start"
    assert again.chosen() is None and not again.create_button.isEnabled()
    again.show_group("recent", True)
    assert again.recent_list.isVisibleTo(again)
    assert again.chosen_file() == recent[0], "the first one in sight"
    assert again.create_button.isEnabled()
    again.deleteLater()


def test_the_wheel_is_on_the_first_heading_shown(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    for hide, heading in ((None, dlg.builtin_heading),
                          ("builtin", dlg.user_heading),
                          ("user", dlg.recent_heading)):
        if hide:
            dlg.show_group(hide, False)
        assert dlg.options_button.parent() is heading
        assert dlg.options_button.isVisibleTo(dlg)
    dlg.show_group("builtin", True)
    assert dlg.options_button.parent() is dlg.builtin_heading
    dlg.deleteLater()


def test_the_groups_left_take_the_room_of_the_hidden_ones(recent):
    from core.scene import Scene
    from views.templates_dialog import TemplatesDialog
    templates.save_user_template(Scene(), "Mía")
    dlg = TemplatesDialog(at_start=True)
    dlg.show()
    QApplication.processEvents()
    height, full = dlg.recent_list.height(), dlg.height()
    dlg.show_group("user", False)
    QApplication.processEvents()
    assert dlg.height() == full
    assert dlg.recent_list.height() > height + 100
    dlg.show_group("recent", False)
    QApplication.processEvents()
    assert dlg.height() < full, "one row of ready-made ones: no empty room"
    dlg.show_group("recent", True)
    dlg.show_group("user", True)
    QApplication.processEvents()
    for lst in (dlg.builtin_list, dlg.user_list, dlg.recent_list):
        assert lst.height() >= lst.gridSize().height(), "a whole row again"
    dlg.close()
    dlg.deleteLater()


def test_the_wheels_menu_stays_open_while_groups_are_clicked(recent):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    dlg.show()
    QApplication.processEvents()
    seen = []

    def click_two():
        menu = QApplication.activePopupWidget()
        try:
            for name in ("Ready-made", "Your templates"):
                QTest.mouseClick(menu, Qt.LeftButton, Qt.NoModifier,
                                 menu.actionGeometry(
                                     _ticks(menu)[name]).center())
                seen.append((menu.isVisible(), dlg.shown_groups()))
        finally:
            menu.close()

    QTimer.singleShot(200, click_two)
    QTest.mouseClick(dlg.options_button, Qt.LeftButton)
    assert seen == [(True, ["user", "recent"]), (True, ["recent"])]
    assert dlg.options_button.isVisible()
    dlg.close()
    dlg.deleteLater()


def test_a_tick_on_the_default_box_survives_the_wheel(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    dlg.default_box.setChecked(True)
    dlg.show_group("recent", False)
    assert dlg.default_box.isChecked()
    dlg.deleteLater()


def test_recent_files_by_name_or_as_thumbnails(recent):
    from PySide6.QtWidgets import QListWidget
    from views.templates_dialog import _PIX, TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    assert dlg.recent_list.viewMode() == QListWidget.IconMode
    dlg.recent_list.setCurrentRow(1)
    _ticks(dlg.options_menu())["List"].trigger()
    dlg.show()
    QApplication.processEvents()
    lst = dlg.recent_list
    assert lst.viewMode() == QListWidget.ListMode
    assert _texts(lst) == ["Obra A", "Obra B"]
    assert dlg.chosen_file() == recent[1], "still the one picked"
    a, b = (lst.visualItemRect(lst.item(i)) for i in (0, 1))
    assert b.top() >= a.bottom() and a.width() > lst.viewport().width() * 0.9
    assert not dlg.grab().isNull()
    dlg.close()
    dlg.deleteLater()

    again = TemplatesDialog(at_start=True)
    assert again.recent_list.viewMode() == QListWidget.ListMode, "kept"
    _ticks(again.options_menu())["Thumbnails"].trigger()
    assert again.recent_list.viewMode() == QListWidget.IconMode
    assert again.recent_list.item(0).data(_PIX) is not None
    assert again.recent_list.isWrapping()
    again.deleteLater()


def test_only_the_recent_files_and_none_left(recent):
    from views.templates_dialog import TemplatesDialog
    for g in ("builtin", "user"):
        templates.set_show_group(g, False)
    dlg = TemplatesDialog(at_start=True)
    assert dlg.chosen_file() == recent[0]
    dlg.clear_recent()
    assert dlg.recent_note.isVisibleTo(dlg)
    assert dlg.options_button.isVisibleTo(dlg), "the way back"
    assert dlg.chosen_file() is None and not dlg.create_button.isEnabled()
    dlg.deleteLater()

    menu = TemplatesDialog()
    assert menu.shown_groups() == ["builtin", "user"], \
        "File ▸ New from Template… has templates to pick from"
    assert "List" not in _ticks(menu.options_menu())
    menu.deleteLater()


def test_a_recent_file_picked_at_start_opens_in_place_of_the_blank_one(
        win, recent, monkeypatch):
    from views import templates_dialog as td

    def fake_exec(self):
        self.recent_list.setCurrentRow(0)
        self.accept()
        return 1
    monkeypatch.setattr(td.TemplatesDialog, "exec", fake_exec)
    assert win.offer_templates_at_start()
    assert len(win._documents) == 1
    assert Path(win._current_path).resolve() == recent[0]



# ---- The picture of a template of yours ----------------------------------------

def _png(path, w=1200, h=800):
    from PySide6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(200, 60, 40))
    assert img.save(str(path), "PNG")
    return path


def test_a_template_shows_its_view_a_drawing_or_an_image(tmp_path):
    from PySide6.QtGui import QImage
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Con imagen")
    assert t.picture == "" and templates.user_templates()[0].picture == ""
    art = templates.set_picture(t, "art:landscape")
    assert templates.user_templates()[0].picture == "art:landscape"
    img = templates.set_picture(art, "image", _png(tmp_path / "foto.png"))
    kept = templates.image_path(img.path)
    assert kept.is_file() and max(QImage(str(kept)).width(),
                                  QImage(str(kept)).height()) \
        == templates.IMAGE_SIDE
    assert templates.user_templates()[0].picture == "image"
    back = templates.set_picture(img, "")
    assert not kept.exists() and templates.user_templates()[0].picture == ""
    with pytest.raises(ValueError):
        templates.set_picture(back, "art:nothing")
    bad = tmp_path / "no.png"
    bad.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        templates.set_picture(back, "image", bad)


def test_sixteen_drawings_to_choose_from_each_with_a_picture():
    from views.templates_dialog import ART_NAMES, art_picture
    assert len(templates.ART) == 16 and set(ART_NAMES) == set(templates.ART)
    for name in templates.ART:
        assert not art_picture(name).isNull()


def test_the_picture_survives_a_rename_and_travels_with_a_copy(tmp_path):
    from core.scene import Scene
    t = templates.save_user_template(Scene(), "Viajera")
    t = templates.set_picture(t, "image", _png(tmp_path / "f.png", 300, 200))
    t = templates.rename_user_template(t, "Viajera 2")
    assert templates.find(t.key).picture == "image"
    copy = templates.export_user_template(t, tmp_path / "usb" / "Viajera 2")
    assert templates.image_path(copy).is_file()
    templates.delete_user_template(t)
    assert not templates.image_path(t.path).exists()
    back = templates.import_user_template(copy)
    assert back.picture == "image" and templates.image_path(back.path).is_file()


def test_save_as_template_keeps_the_picture_chosen(win):
    saved = win.save_as_template("Con dibujo", picture="art:plan")
    assert templates.find(saved.key).picture == "art:plan"


def test_the_picker_offers_the_view_ten_drawings_and_an_image(tmp_path):
    from views.templates_dialog import PicturePicker
    picker = PicturePicker()
    assert picker.count() == 18 and picker.value() == ("", None)
    picker.select("art:interior")
    assert picker.value() == ("art:interior", None)
    image = _png(tmp_path / "mia.png", 60, 40)
    assert picker.choose_image(str(image))
    assert picker.value() == ("image", image)
    picker.deleteLater()


def test_a_bad_image_leaves_the_choice_as_it_was(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from views.templates_dialog import PicturePicker
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    picker = PicturePicker(current="art:terrain")
    bad = tmp_path / "rota.png"
    bad.write_text("x", encoding="utf-8")
    assert not picker.choose_image(str(bad))
    assert picker.value() == ("art:terrain", None)
    picker.deleteLater()


def test_the_list_changes_a_picture_from_the_right_click():
    from core.scene import Scene
    from views.templates_dialog import TemplatesDialog
    templates.save_user_template(Scene(), "Cambiar")
    dlg = TemplatesDialog()
    t = templates.user_templates()[0]
    assert dlg.change_picture(t, "art:furniture")
    assert templates.user_templates()[0].picture == "art:furniture"
    assert dlg.chosen().picture == "art:furniture"
    dlg.deleteLater()


def test_the_recent_row_is_under_the_templates(recent):
    from views.templates_dialog import TemplatesDialog
    dlg = TemplatesDialog(at_start=True)
    lay = dlg.layout()
    assert lay.indexOf(dlg.recent_list) > lay.indexOf(dlg.user_list)
    assert lay.indexOf(dlg.recent_list) > lay.indexOf(dlg.builtin_list)
    dlg.deleteLater()


def test_cards_that_do_not_fit_go_on_rows_below(tmp_path):
    """Your templates and the recent files stack down and scroll up and
    down, never sideways."""
    from PySide6.QtCore import Qt
    from core import recent_files
    from core.scene import Scene
    from formats import igz
    from views.templates_dialog import TemplatesDialog
    st = QSettings()
    kept = st.value(recent_files.KEY)
    docs = []
    for i in range(14):
        d = tmp_path / f"obra{i}.igz"
        igz.save_scene(Scene(), d)
        docs.append(str(d))
        templates.save_user_template(Scene(), f"Plantilla {i}")
    st.setValue(recent_files.KEY, docs)
    try:
        dlg = TemplatesDialog(at_start=True)
        dlg.show()
        QApplication.processEvents()
        for lst in (dlg.recent_list, dlg.user_list):
            assert lst.isWrapping()
            assert lst.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
            first = lst.visualItemRect(lst.item(0))
            last = lst.visualItemRect(lst.item(lst.count() - 1))
            assert last.top() >= first.top() + lst.gridSize().height(), \
                "on a row below"
            assert last.right() <= lst.viewport().width() + 1
            assert lst.verticalScrollBar().maximum() > 0
        dlg.close()
        dlg.deleteLater()
    finally:
        if kept is None:
            st.remove(recent_files.KEY)
        else:
            st.setValue(recent_files.KEY, kept)


def test_a_cards_words_are_not_chopped_by_a_taller_script():
    """Arabic (and Lao) come from a fallback font taller than the window
    font's line: drawn clipped to boxes of that line, a card's second line
    and its subtitle came out cut in half in the start window (0.6.5)."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QListWidgetItem, QStyleOptionViewItem

    from views import templates_dialog as td

    flags = []

    class Spy(QPainter):
        def drawText(self, *args):  # noqa: N802 - Qt override
            if len(args) == 3 and isinstance(args[1], (int, Qt.AlignmentFlag)):
                flags.append(int(args[1]))
            return super().drawText(*args)

    lst = td._Pictures()
    # The window's own script keeps the cards as they were.
    assert td._taller_script(lst.font()) == 0
    assert lst._card == td.CARD
    item = QListWidgetItem("القطع الصغيرة والطباعة ثلاثية الأبعاد")
    item.setData(td._SUB, "مليمتر (مم)")
    lst.addItem(item)
    img = QImage(td.CARD, QImage.Format_ARGB32)
    p = Spy(img)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, td.CARD.width(), td.CARD.height())
    opt.font = lst.font()
    opt.palette = lst.palette()
    lst._cards.paint(p, opt, lst.model().index(0, 0))
    p.end()
    assert len(flags) == 2
    assert all(f & int(Qt.TextDontClip) for f in flags)
