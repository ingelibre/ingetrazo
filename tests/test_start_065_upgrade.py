# SPDX-License-Identifier: GPL-3.0-or-later
"""Starting 0.6.5 over 0.6.4's settings (09-12): the Render tab and the
startup window stay as the user had them; Render Studio's panel is built
when it is needed, not at start-up."""
from types import SimpleNamespace

from PySide6.QtCore import QSettings

from core import templates
from views.main_window import MainWindow

STUDIO, QUICK = "extension_render_studio", "extension_render_blender"


def _settings(tmp_path, **values):
    st = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    for key, value in values.items():
        st.setValue(key.replace("__", "/"), value)
    return st


def _hidden(st):
    me = SimpleNamespace(_start_hidden={STUDIO},
                         _NEW_HIDDEN_TRAYS=MainWindow._NEW_HIDDEN_TRAYS,
                         DEFAULT_HIDDEN_TRAYS=MainWindow.DEFAULT_HIDDEN_TRAYS,
                         _TRAY_SUCCESSORS=MainWindow._TRAY_SUCCESSORS)
    return MainWindow._hidden_tray_names(me, st)


def test_who_had_the_quick_render_open_finds_render_studio_open(tmp_path):
    st = _settings(tmp_path, ui__hidden_trays=["tray_bim"],
                   ui__known_trays=["tray_bim", QUICK])
    assert STUDIO not in _hidden(st)


def test_who_had_closed_the_quick_render_finds_render_studio_closed(tmp_path):
    st = _settings(tmp_path, ui__hidden_trays=["tray_bim", QUICK],
                   ui__known_trays=["tray_bim", QUICK])
    assert STUDIO in _hidden(st)


def test_a_first_run_keeps_render_studio_closed(tmp_path):
    assert STUDIO in _hidden(_settings(tmp_path))


def test_once_seen_the_users_choice_rules(tmp_path):
    st = _settings(tmp_path, ui__hidden_trays=["tray_bim", STUDIO],
                   ui__known_trays=["tray_bim", QUICK, STUDIO])
    assert STUDIO in _hidden(st)


def test_the_units_question_turned_off_means_no_window_at_start(tmp_path):
    assert templates.show_at_start(_settings(tmp_path)) is True
    assert templates.show_at_start(
        _settings(tmp_path, units__ask_at_start="0")) is False


def test_the_templates_choice_wins_over_the_old_question(tmp_path):
    st = _settings(tmp_path, units__ask_at_start="0")
    templates.set_show_at_start(True, st)
    assert templates.show_at_start(st) is True
    templates.set_show_at_start(False, st)
    st.setValue("units/ask_at_start", "1")
    assert templates.show_at_start(st) is False
