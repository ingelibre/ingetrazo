# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Preferences, 0.6.6: categories down the left, folding sections, a search
over every category, and changes that apply as they are made (Close and
Restore defaults are the only buttons).

Nothing of the old tabbed window may be lost: every key it wrote is still
written, now by the change itself."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QCheckBox,
                               QComboBox, QLineEdit, QMessageBox, QSlider,
                               QWidget)

_inst = QApplication.instance()
if _inst is None:
    _app = QApplication([])
elif not isinstance(_inst, QApplication):
    pytest.skip("a non-widget QGuiApplication is already active",
                allow_module_level=True)

from core import _native, i18n  # noqa: E402
from core.scene import Scene  # noqa: E402
import views.preferences_dialog as prefs_mod  # noqa: E402
from views.preferences_dialog import PreferencesDialog  # noqa: E402

#: Every key the tabbed dialog (0.6.5.1, aa5370f1) wrote on OK, listed from
#: its apply(); the ones after the blank line it wrote only when changed.
OLD_KEYS = (
    "General/autosave", "General/autosave_min", "General/backup",
    "General/cursor_style", "General/ext_menus", "General/platform",
    "General/save_format", "General/save_thumbnail", "General/undo_steps",
    "display/msaa", "display/soft_shadows", "display/soft_shadows_level",
    "georef/coord_mode", "ia/api_key", "ia/capturas", "ia/modelo",
    "ia/ollama_url", "ia/proveedor", "import/dxf_unit", "import/obj_unit",
    "nav/free_orbit", "nav/invert_orbit_y", "nav/invert_wheel",
    "nav/middle_drag_pans", "ndof/enabled", "ndof/invert_pan",
    "ndof/invert_pan_x", "ndof/invert_pan_y", "ndof/invert_rotate",
    "ndof/invert_spin", "ndof/invert_tilt", "ndof/invert_zoom",
    "ndof/lock_rotation", "ndof/map/forward", "ndof/map/right",
    "ndof/map/roll", "ndof/map/spin", "ndof/map/tilt", "ndof/map/up",
    "ndof/map_invert/forward", "ndof/map_invert/right",
    "ndof/map_invert/roll", "ndof/map_invert/spin", "ndof/map_invert/tilt",
    "ndof/map_invert/up", "ndof/map_speed/forward", "ndof/map_speed/right",
    "ndof/map_speed/roll", "ndof/map_speed/spin", "ndof/map_speed/tilt",
    "ndof/map_speed/up", "ndof/mapping_preset", "ndof/named_profiles",
    "ndof/selected_profile", "ndof/sensitivity", "new_document/scale_figure",
    "new_document/scale_figure_pick", "radial/enabled", "radial/tools",
    "section/ask_name", "tabs/hover_picture", "templates/default",
    "templates/show_at_start", "units/ask_at_start", "units/new_document",
    "units/use_for_new_documents", "updates/check_at_start",
    "walk/look_sensitivity",

    "General/theme", "General/accent", "General/icon_ink", "language",
    "ui/toolbar_icon_px",
)


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    """A settings store of its own (every module writes to it), the
    language, the theme and the file picker put back afterwards."""
    from views import filedialogs, theme
    previous = (QCoreApplication.organizationName(),
                QCoreApplication.applicationName())
    QCoreApplication.setOrganizationName("PrefsBlenderLayoutTests")
    QCoreApplication.setApplicationName(tmp_path.name)
    monkeypatch.setattr(filedialogs.file_dialogs, "getOpenFileName",
                        staticmethod(lambda *a, **k: ("", "")))
    lang = i18n.current_language()
    yield
    i18n.set_language(lang)
    app = QApplication.instance()
    theme.apply_theme(app, theme.DARK)
    QCoreApplication.setOrganizationName(previous[0])
    QCoreApplication.setApplicationName(previous[1])


class _VP:
    edit_rest_mode = "fade"
    edit_rest_fade = 0.75
    history = None

    def __init__(self):
        self.scene = Scene()
        self.updates = 0

    def set_edit_rest_mode(self, mode):
        self.edit_rest_mode = mode

    def set_edit_rest_fade(self, strength):
        self.edit_rest_fade = strength

    def update(self):
        self.updates += 1


class _Win(QWidget):
    def __init__(self):
        super().__init__()
        self.viewport = _VP()
        self._rest_actions = {}


@pytest.fixture
def win():
    w = _Win()
    yield w
    w.deleteLater()


def _wiggle(w) -> None:
    """Change a control and put it back: two real edits, as by hand."""
    if isinstance(w, QCheckBox):
        w.toggle()
        w.toggle()
    elif isinstance(w, QComboBox):
        if w.count() > 1:
            i = w.currentIndex()
            w.setCurrentIndex((i + 1) % w.count())
            w.setCurrentIndex(i)
    elif isinstance(w, QAbstractSpinBox):
        v = w.value()
        w.setValue(v + w.singleStep() if v < w.maximum()
                   else v - w.singleStep())
        w.setValue(v)
    elif isinstance(w, QSlider):
        v = w.value()
        w.setValue(v + 1 if v < w.maximum() else v - 1)
        w.setValue(v)
    elif isinstance(w, QLineEdit):
        w.editingFinished.emit()


# ---- the layout -----------------------------------------------------------------

def test_the_categories_are_there_in_their_order(win):
    dlg = PreferencesDialog(win)
    keys = [dlg._nav.item(i).data(0x0100) for i in range(dlg._nav.count())]
    assert keys == ["interface", "viewport", "navigation", "gamepad", "editing",
                    "units", "keyboard", "import_export", "save_load", "ai",
                    "system"]
    assert [dlg._nav.item(i).text() for i in range(dlg._nav.count())] == [
        "Interface", "Viewport", "Navigation", "Gamepad", "Editing", "Units",
        "Keyboard", "Import & Export", "Save & Load", "AI Assistant",
        "System"]
    assert dlg._stack.count() == len(keys)
    assert dlg._stack.currentIndex() == 0            # opens on Interface
    for i in range(dlg._nav.count()):
        assert not dlg._nav.item(i).icon().isNull()
    # Each setting sits where one looks for it.
    where = {
        "interface": (dlg._theme, dlg._accent, dlg._icon_ink, dlg._icon_px,
                      dlg._lang, dlg._ext_menus, dlg._hover_picture,
                      dlg._radial_on),
        "viewport": (dlg._msaa, dlg._soft_shadows, dlg._rest,
                     dlg._rest_fade),
        "navigation": (dlg._invert, dlg._invert_orbit, dlg._free_orbit,
                       dlg._middle_pans, dlg._look_sens, dlg._ndof_on),
        "editing": (dlg._cursor_style, dlg._undo_steps, dlg._ask_section),
        "units": (dlg._units_panel, dlg._units_for_new,
                  dlg._units_at_start),
        "import_export": (dlg._obj_unit, dlg._dxf_unit, dlg._coord),
        "save_load": (dlg._autosave, dlg._backup, dlg._thumbnail,
                      dlg._save_format, dlg._default_template,
                      dlg._templates_at_start, dlg._scale_figure,
                      dlg._figure),
        "ai": (dlg._provider, dlg._api_key, dlg._model, dlg._ollama,
               dlg._shots),
        "system": (dlg._rust, dlg._platform, dlg._check_updates),
    }
    for key, widgets in where.items():
        page = dlg._stack.widget(dlg._page_index[key])
        for w in widgets:
            assert page.isAncestorOf(w), (key, w)
    assert dlg._stack.widget(dlg._page_index["keyboard"]) is dlg._shortcuts


def test_the_buttons_are_close_and_restore_defaults(win):
    from PySide6.QtWidgets import QDialogButtonBox
    dlg = PreferencesDialog(win)
    texts = sorted(b.text() for b in dlg._buttons.buttons())
    assert texts == ["Close", "Restore defaults"]
    assert dlg._buttons.buttonRole(dlg._defaults_btn) == \
        QDialogButtonBox.ResetRole
    assert dlg._buttons.button(QDialogButtonBox.Ok) is None
    assert dlg._buttons.button(QDialogButtonBox.Cancel) is None


def test_sections_fold(win):
    dlg = PreferencesDialog(win)
    sections = dlg._sections["navigation"]
    assert [s.header.text() for s in sections] == ["Mouse", "First Person",
                                                   "3D Mouse"]
    # The pad has a page of its own (Marco, 17-12).
    assert [s.header.text() for s in dlg._sections["gamepad"]] == ["Gamepad"]
    mouse = sections[0]
    mouse.set_open(False)
    assert mouse.body.isHidden()
    mouse.set_open(True)
    assert not mouse.body.isHidden()


# ---- nothing is lost --------------------------------------------------------------

def test_every_key_of_the_old_dialog_is_written_by_the_change_itself(win):
    dlg = PreferencesDialog(win)
    for widget, _section in dlg._live_widgets:
        _wiggle(widget)
    written = set(QSettings().allKeys())       # no apply(), no button
    # What NEW documents get is decided at Close: written live, a unit
    # picked with «Also use for new documents» still ticked became every
    # new document's before the box could be unticked.
    at_close = {"units/new_document", "units/use_for_new_documents"}
    missing = [k for k in OLD_KEYS if k not in written and k not in at_close]
    assert missing == []
    assert at_close, "the test no longer sees the units keys"
    dlg.accept()
    assert at_close <= set(QSettings().allKeys())
    if dlg._rust.isEnabled():
        assert "General/" + _native.SETTING in written


def test_every_control_of_the_old_dialog_is_still_there(win):
    """The attributes other code and the older tests reach for."""
    dlg = PreferencesDialog(win)
    for name in ("_lang", "_theme", "_accent", "_icon_ink", "_rest",
                 "_rest_fade", "_autosave", "_autosave_min", "_backup",
                 "_thumbnail", "_save_format", "_undo_steps", "_ask_section",
                 "_hover_picture", "_check_updates", "_scale_figure",
                 "_figure", "_default_template", "_templates_at_start",
                 "_invert", "_invert_orbit", "_free_orbit", "_middle_pans",
                 "_look_sens", "_cursor_style", "_radial_on", "_msaa",
                 "_soft_shadows", "_soft_level", "_icon_px", "_ext_menus",
                 "_platform", "_rust", "_ndof_on", "_ndof_speed",
                 "_ndof_lock", "_ndof_preset", "_obj_unit", "_dxf_unit",
                 "_coord", "_provider", "_api_key", "_model", "_ollama",
                 "_shots", "_units_panel", "_units_for_new",
                 "_units_at_start", "_shortcuts", "_units_page", "_tabs",
                 "_buttons", "_defaults_btn"):
        assert getattr(dlg, name, None) is not None, name
    for method in ("apply", "accept", "reject", "restore_defaults",
                   "show_units_page", "show_shortcut_of", "fit_to"):
        assert callable(getattr(dlg, method))


# ---- live --------------------------------------------------------------------------

def test_a_change_applies_at_once_without_any_button(win):
    dlg = PreferencesDialog(win)
    dlg._backup.setChecked(False)
    assert QSettings().value("General/backup") == "0"
    dlg._msaa.setCurrentIndex(dlg._msaa.findData(8))
    assert int(QSettings().value("display/msaa")) == 8
    assert win.viewport._msaa == 8
    dlg._invert.setChecked(True)
    assert win.viewport._invert_wheel is True
    dlg._rest.setCurrentIndex(dlg._rest.findData("hide"))
    assert win.viewport.edit_rest_mode == "hide"
    dlg._undo_steps.setValue(30)
    assert int(QSettings().value("General/undo_steps")) == 30


def test_typed_text_applies_when_left_or_at_close(win):
    dlg = PreferencesDialog(win)
    dlg._model.setText("my-model")
    dlg._model.textEdited.emit("my-model")      # as typed by hand
    assert QSettings().value("ia/modelo") in (None, "")
    dlg._model.editingFinished.emit()
    assert QSettings().value("ia/modelo") == "my-model"
    dlg._ollama.setText("http://box:11434")
    dlg._ollama.textEdited.emit("http://box:11434")
    dlg.accept()                                  # Close takes the rest
    assert QSettings().value("ia/ollama_url") == "http://box:11434"


def test_settings_for_the_next_start_say_so_beside_them(win, monkeypatch):
    monkeypatch.setattr(prefs_mod, "graphics_server_applies", lambda: True)
    dlg = PreferencesDialog(win)
    assert dlg._lang_note.isHidden()
    assert dlg._platform_note.isHidden()
    assert dlg._rust_note.isHidden()
    dlg._platform.setCurrentIndex((dlg._platform.currentIndex() + 1)
                                  % dlg._platform.count())
    assert not dlg._platform_note.isHidden()
    if dlg._rust.isEnabled():
        dlg._rust.toggle()
        assert not dlg._rust_note.isHidden()
        dlg._rust.toggle()                     # back as it runs: no note
        assert dlg._rust_note.isHidden()
    other = next(c for c in i18n.available_languages()
                 if c != i18n.current_language())
    dlg._lang.setCurrentIndex(dlg._lang.findData(other))
    assert not dlg._lang_note.isHidden()
    assert QSettings().value("language") == other


def test_esc_closes_like_close_and_remembers_the_size(win):
    from PySide6.QtCore import QRect, QSize
    dlg = PreferencesDialog(win)
    dlg.resize(900, 600)
    dlg.reject()
    assert dlg.result() == dlg.DialogCode.Accepted
    assert QSettings().value("preferences/size") == QSize(900, 600)
    again = PreferencesDialog(win)
    again.fit_to(QRect(0, 0, 4000, 3000))
    again._resize_as_last_time(QRect(0, 0, 4000, 3000))
    assert again.size() == QSize(900, 600)
    # Never bigger than the screen it opens on.
    again._resize_as_last_time(QRect(0, 0, 800, 500))
    assert again.width() <= 800 and again.height() <= 500


# ---- search -----------------------------------------------------------------------

def test_search_filters_every_category_and_clearing_restores(win):
    dlg = PreferencesDialog(win)
    hidden_before = {w for w, _ in dlg._live_widgets if w.isHidden()}
    dlg._search.setText("orbit")
    assert dlg.matching_categories() == ["navigation", "gamepad"]   # the pad orbits too
    assert dlg._stack.currentIndex() == dlg._page_index["navigation"]
    assert not dlg._invert_orbit.isHidden()
    assert not dlg._free_orbit.isHidden()
    assert dlg._invert.isHidden()             # «mouse wheel zoom»: no orbit
    assert dlg._ndof_on.isHidden()
    # A word of a tooltip finds its setting too.
    dlg._search.setText("GitHub")
    assert dlg.matching_categories() == ["system"]
    assert not dlg._check_updates.isHidden()
    # Nothing at all: said so, every category greyed.
    dlg._search.setText("zzqqxx")
    assert dlg.matching_categories() == []
    assert not dlg._no_match.isHidden()
    dlg._search.clear()
    assert len(dlg.matching_categories()) == len(prefs_mod.CATEGORIES)
    assert dlg._no_match.isHidden()
    assert {w for w, _ in dlg._live_widgets if w.isHidden()} == hidden_before
    # What the dialog hides itself stays hidden after a search.
    assert dlg._lang_note.isHidden()
    assert dlg._key_env.isHidden() == (dlg._key_env.text() == "")


def test_a_section_title_finds_the_whole_section(win):
    dlg = PreferencesDialog(win)
    dlg._search.setText("3D Mouse")
    assert "navigation" in dlg.matching_categories()
    assert not dlg._ndof_on.isHidden()
    assert not dlg._ndof_speed.isHidden()
    assert dlg._invert.isHidden()


def test_search_ignores_accents_and_case_in_the_current_language(win):
    i18n.set_language("es")
    dlg = PreferencesDialog(win)
    assert dlg._nav.item(0).text() == "Interfaz"
    dlg._search.setText("ORBITA")              # «órbita» in the labels
    assert "navigation" in dlg.matching_categories()
    assert not dlg._free_orbit.isHidden()
    dlg._search.setText("órbita")
    assert "navigation" in dlg.matching_categories()
    dlg._search.setText("edición de grupos")    # a section title
    assert dlg.matching_categories() == ["viewport"]


def test_search_reaches_the_keyboard_shortcuts(win):
    act = QAction("Frobnicate Walls", win)
    act.setShortcut(QKeySequence("Ctrl+Alt+F"))
    dlg = PreferencesDialog(win)
    dlg._search.setText("frobnicate")
    assert dlg.matching_categories() == ["keyboard"]
    tree = dlg._shortcuts._tree
    shown = [tree.topLevelItem(i).text(0)
             for i in range(tree.topLevelItemCount())
             if not tree.topLevelItem(i).isHidden()]
    assert shown == ["Frobnicate Walls"]
    dlg._search.clear()
    assert dlg._shortcuts._filter.text() == ""


# ---- restore defaults ---------------------------------------------------------------

def test_restore_defaults_asks_then_applies_at_once(win, monkeypatch):
    dlg = PreferencesDialog(win)
    dlg._autosave_min.setValue(30)
    dlg._invert.setChecked(True)
    dlg._obj_unit.setCurrentIndex(dlg._obj_unit.findData("ft"))
    dlg._msaa.setCurrentIndex(dlg._msaa.findData(0))
    monkeypatch.setattr(prefs_mod.QMessageBox, "question",
                        lambda *a, **k: QMessageBox.Cancel)
    dlg._defaults_btn.click()
    assert QSettings().value("import/obj_unit") == "ft"      # declined
    monkeypatch.setattr(prefs_mod.QMessageBox, "question",
                        lambda *a, **k: QMessageBox.Ok)
    dlg._defaults_btn.click()
    st = QSettings()
    assert int(st.value("General/autosave_min")) == 5
    assert st.value("nav/invert_wheel") == "0"
    assert st.value("import/obj_unit") == "m"
    assert int(st.value("display/msaa")) == 4
    assert win.viewport._invert_wheel is False
    assert win.viewport._msaa == 4


# ---- the pages other windows open on -------------------------------------------------

def test_the_shortcut_page_opens_with_its_action_picked(win):
    act = QAction("Frobnicate Walls", win)
    dlg = PreferencesDialog(win)
    dlg._search.setText("orbit")
    dlg.show_shortcut_of(act)
    assert dlg._search.text() == ""
    assert dlg._tabs.currentWidget() is dlg._shortcuts
    assert dlg._nav.currentRow() == dlg._page_index["keyboard"]
    assert dlg._shortcuts._current()[1] is act


def test_the_units_page_opens_and_applies_to_the_document(win):
    dlg = PreferencesDialog(win)
    dlg.show_units_page()
    assert dlg._tabs.currentWidget() is dlg._units_page
    assert dlg._nav.currentRow() == dlg._page_index["units"]
    panel = dlg._units_panel
    version = win.viewport.scene.version
    panel.length.setCurrentIndex(panel.length.findData("mm"))
    assert win.viewport.scene.units["length"] == "mm"           # at once
    assert win.viewport.scene.version == version + 1


def test_ai_answer_timeout_is_saved_at_once(win, monkeypatch):
    """#1871: the AI page sets how long to wait for the model."""
    import core.ai as ai
    monkeypatch.delenv("INGETRAZO_AI_TIMEOUT", raising=False)
    dlg = PreferencesDialog(win)
    dlg._ai_timeout.setValue(900)
    assert ai.answer_timeout() == 900
    dlg.close()


def test_the_radial_boxes_do_not_widen_the_interface_page(win, monkeypatch):
    """Three radial-menu boxes side by side asked for the longest tool's
    name each, and the Interface page went wider than the dialog — its
    third column cut, a sideways scroll bar (Marco, 11-12). They ask for a
    few characters and share the width."""
    from views import radial_menu as rm
    real = rm.tool_choices

    def long_names(window):
        out = list(real(window))
        return out + [("x_long", "An extension's tool with a very long "
                       "name indeed, as some of them have", out[0][2])]

    monkeypatch.setattr(rm, "tool_choices", long_names)
    dlg = PreferencesDialog(win)
    for combo in dlg._radial_tools:
        combo.setCurrentIndex(combo.findData("x_long"))
    grid_need = dlg._radial_box.minimumSizeHint().width()
    name = dlg._radial_tools[0].currentText()
    one = dlg._radial_tools[0].fontMetrics().horizontalAdvance(name)
    assert grid_need < one          # both columns: less than ONE name
    page = dlg._stack.widget(dlg._page_index["interface"])
    dlg.resize(dlg.sizeHint())
    dlg.show()
    QApplication.instance().processEvents()
    assert page.widget().minimumSizeHint().width() <= page.viewport().width()


def test_every_page_fits_a_700_px_window(win):
    """Long check-box sentences, long list-box choices and a row of three
    buttons set how narrow a page could go: below ~880 px a sideways
    scroll bar, the radial boxes cut (Marco, 11-12). Now they give way:
    check boxes wrap, list boxes cut their text, buttons go two rows."""
    dlg = PreferencesDialog(win)
    dlg.resize(700, 700)
    dlg.show()
    app = QApplication.instance()
    for key, index in dlg._page_index.items():
        dlg._nav.setCurrentRow(index)
        app.processEvents()
        page = dlg._stack.widget(index)
        if not hasattr(page, "viewport"):
            continue
        need = page.widget().minimumSizeHint().width()
        assert need <= page.viewport().width(), (key, need)


def test_a_wrapping_check_box_is_still_a_check_box(win):
    dlg = PreferencesDialog(win)
    box = dlg._radial_on
    assert box.text().startswith("Radial menu")
    narrow = box.heightForWidth(220)
    wide = box.heightForWidth(2000)
    assert narrow > wide                      # more lines when narrow
    before = box.isChecked()
    from PySide6.QtCore import QPoint
    assert box.hitButton(QPoint(box.width() - 2, 2))   # the text clicks
    box.click()
    assert box.isChecked() != before
