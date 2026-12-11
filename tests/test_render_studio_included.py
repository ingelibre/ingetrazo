# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render Studio (moominot's extension, GPL-3.0-or-later) ships inside
IngeTrazo since 0.6.5 and is the main render, shown as «Render»:
Extensions ▸ «Render…» opens its panel, the old panel stays beside it as «Quick
render…», and Render falls back to the quick one when Render Studio is not
there. A user's own copy never makes it load twice."""
from __future__ import annotations

import json
import shutil

import pytest

from core import extensions
from core import render_blender as rb
from core.paths import app_root

SHIPPED = app_root() / "plugins"

# The suite leaves the included packages out of its windows (conftest);
# here they are the subject.
pytestmark = pytest.mark.usefixtures("vendored_extensions")


def test_the_included_copy_is_there_and_loads():
    init = SHIPPED / "render_studio" / "__init__.py"
    assert init.is_file()
    assert extensions.builtin_plugin_version("render_studio") == "0.30.5.1"
    for part in ("blender/studio_scene.py", "locales/es.json",
                 "preset_thumbs/realistic.png"):
        assert (SHIPPED / "render_studio" / part).is_file(), part
    plugins, errors = extensions.discover_plugins([SHIPPED])
    assert [e for e in errors if e.stem == "render_studio"] == []
    (studio,) = [p for p in plugins if p.stem == "render_studio"]
    assert studio.path == init and callable(studio.setup)


def _user_copy(folder, version):
    """The catalog's copy installed by the manager in the user's folder."""
    target = folder / "render_studio"
    shutil.copytree(SHIPPED / "render_studio", target,
                    ignore=shutil.ignore_patterns("__pycache__"))
    (target / "extension.json").write_text(json.dumps(
        {"id": "render_studio", "version": version, "sha256": "0" * 64}))
    return target


@pytest.mark.parametrize("version, wins", [("0.30.5.1", "shipped"),
                                           ("0.30.5", "shipped"),
                                           ("0.30.2", "shipped"),
                                           ("0.30.1", "shipped"),
                                           ("0.29.0", "shipped"),
                                           ("0.30.6", "user"),
                                           ("0.31.0", "user")])
def test_a_user_copy_never_loads_it_twice(tmp_path, version, wins):
    user = _user_copy(tmp_path, version)
    plugins, _errors = extensions.discover_plugins([SHIPPED, tmp_path])
    found = [p for p in plugins if p.stem == "render_studio"]
    assert len(found) == 1
    expected = (SHIPPED if wins == "shipped" else tmp_path) / "render_studio"
    assert found[0].path.parent == expected
    assert user.is_dir()


def test_its_model_export_takes_what_write_job_passes():
    """Its big-model export (copies shared) replaced IngeTrazo's save_glb
    with one that took (scene, path, face_me, only) only; write_job also
    passes by_object and linear_colors, so a big model failed with a
    TypeError. The included copy passes them on."""
    import importlib

    import formats.gltf as gltf
    plugins, _ = extensions.discover_plugins([SHIPPED])
    assert any(p.stem == "render_studio" for p in plugins)
    panel_mod = importlib.import_module("ingetrazo_plugin_render_studio.panel")
    seen = {}

    def real(scene, path, face_me=None, only=None, by_object=False,
             linear_colors=False):
        seen.update(face_me=face_me, by_object=by_object,
                    linear_colors=linear_colors)

    original = gltf.save_glb
    gltf.save_glb = real
    try:
        shared = panel_mod._shared_copies.__new__(panel_mod._shared_copies)
        shared.on, shared.saved = True, None
        with shared:
            gltf.save_glb(None, "x.glb", face_me=lambda a: a,
                          by_object=True, linear_colors=True)
    finally:
        gltf.save_glb = original
    assert seen == {"face_me": None, "by_object": True,
                    "linear_colors": True}


# ---- In the window --------------------------------------------------------------

def _window(monkeypatch, dirs):
    monkeypatch.setattr(extensions, "plugin_dirs", lambda: list(dirs))
    monkeypatch.setattr(rb, "find_blender",
                        lambda saved=None: rb.BlenderFound(["/x/blender"],
                                                           "/x/blender"))
    from views.main_window import MainWindow
    win = MainWindow()
    shown = []
    real = type(win).set_tray_shown

    def spy(self, dock, on, area=None):
        shown.append(dock.objectName())
        return real(self, dock, on, area)
    monkeypatch.setattr(type(win), "set_tray_shown", spy)
    return win, shown


def _close(win):
    for d in win._extension_docks:
        sync = getattr(d.widget(), "_sync", None)
        if sync is not None:
            sync.stop()
    win._saved_version = win.viewport.scene.version
    win.close()


def _actions(menu):
    for a in menu.actions():
        if a.menu() is not None:
            yield from _actions(a.menu())
        else:
            yield a


def _action(win, text):
    found = [a for a in _actions(win._ext_menu) if a.text() == text]
    assert len(found) == 1, [a.text() for a in _actions(win._ext_menu)]
    return found[0]


def _render_entry(win):
    """Extensions ▸ «Render…»: ours (Render Studio's own «Render…», in its
    submenu, is another)."""
    owners = win.__dict__.get("_ext_action_owner", {})
    found = [a for a in _actions(win._ext_menu) if a.text() == "Render…"
             and owners.get(a) == "render_blender"]
    assert len(found) == 1, [a.text() for a in _actions(win._ext_menu)]
    return found[0]


def _quick(win):
    return next(d for d in win._extension_docks
                if d.objectName() == "extension_render_blender")


def test_render_opens_render_studio_and_quick_render_waits(monkeypatch):
    """Marco 05-12: one render. With Render Studio there the quick render
    has no menu entry and no tab: closed, out of Window ▸ Panels and of
    «Show all panels»."""
    from PySide6.QtWidgets import QApplication, QMenu
    win, shown = _window(monkeypatch, [SHIPPED])
    try:
        QApplication.processEvents()        # the standby check is queued
        assert "render_studio" not in win._extension_load_errors
        studio = win.extension_panels()["extension_render_studio"]
        quick = _quick(win)
        assert quick.property("ingetrazo_standby")
        assert quick.isHidden()
        assert not [a for a in _actions(win._ext_menu)
                    if a.text() == "Quick render…"]
        menu = QMenu()
        win._fill_panels_menu(menu)
        assert "Quick render" not in [a.text() for a in menu.actions()]
        win._show_all_trays()
        assert quick.isHidden()
        render = _render_entry(win)
        render.trigger()
        assert shown[-1] == "extension_render_studio"
        assert not studio.isHidden()
        # Render Studio's own entries are there once (shown as «Render»).
        assert len([a for a in _actions(win._ext_menu)
                    if a.text() == "Render…"]) == 2
    finally:
        _close(win)


def _only_ours(tmp_path):
    """A plugins folder with the quick render and a Render Studio that
    breaks on load."""
    folder = tmp_path / "plugins"
    folder.mkdir()
    shutil.copy(SHIPPED / "render_blender.py", folder / "render_blender.py")
    broken = folder / "render_studio"
    broken.mkdir()
    (broken / "__init__.py").write_text(
        "raise RuntimeError('Render Studio broke')\n")
    return folder


def test_render_falls_back_to_the_quick_render(monkeypatch, tmp_path):
    win, shown = _window(monkeypatch, [_only_ours(tmp_path)])
    try:
        assert "render_studio" in win._extension_load_errors
        assert "extension_render_studio" not in win.extension_panels()
        _render_entry(win).trigger()
        assert shown[-1] == "extension_render_blender"
        assert not _quick(win).isHidden()
        seen = {}
        monkeypatch.setattr(type(win), "_on_manage_extensions",
                            lambda self, *a, search="": seen.update(s=search))
        _quick(win).widget()._open_studio()
        assert seen == {"s": "Render Studio"}
    finally:
        _close(win)


def test_render_falls_back_when_its_setup_fails(monkeypatch):
    """It loaded, made its panel, then its setup raised: a load error, and
    Render goes to the quick render instead of a half-made panel."""
    real_import = extensions._import_by_path

    def import_by_path(stem, file):
        mod = real_import(stem, file)
        if stem == "render_studio":
            setup = mod.setup

            def broken(app):
                setup(app)
                raise RuntimeError("late failure")
            mod.setup = broken
        return mod
    monkeypatch.setattr(extensions, "_import_by_path", import_by_path)
    win, shown = _window(monkeypatch, [SHIPPED])
    try:
        assert "render_studio" in win._extension_load_errors
        _render_entry(win).trigger()
        assert shown[-1] == "extension_render_blender"
    finally:
        _close(win)


def test_switched_off_by_the_user_render_is_the_quick_render(monkeypatch,
                                                             tmp_path):
    user = _user_copy(tmp_path / "user", "0.30.1")
    (user / ".disabled").write_text("")
    win, shown = _window(monkeypatch, [SHIPPED, tmp_path / "user"])
    try:
        assert "extension_render_studio" not in win.extension_panels()
        _render_entry(win).trigger()
        assert shown[-1] == "extension_render_blender"
    finally:
        _close(win)


def test_with_a_user_copy_one_panel_and_one_menu(monkeypatch, tmp_path):
    _user_copy(tmp_path / "user", "0.30.1")
    win, _shown = _window(monkeypatch, [SHIPPED, tmp_path / "user"])
    try:
        docks = [d for d in win._extension_docks
                 if d.objectName() == "extension_render_studio"]
        assert len(docks) == 1
        assert len([a for a in _actions(win._ext_menu)
                    if a.text() == "Render…"]) == 2
        assert "render_studio" not in win._extension_load_errors
    finally:
        _close(win)


@pytest.mark.parametrize("version, opens", [((4, 0), "extension_render_blender"),
                                            ((3, 6), "extension_render_blender"),
                                            ((4, 2), "extension_render_studio"),
                                            ((5, 0), "extension_render_studio"),
                                            (None, "extension_render_studio")])
def test_an_older_blender_than_render_studio_needs_opens_the_quick_render(
        monkeypatch, version, opens):
    """Render Studio's scene script needs Blender 4.2 (Ubuntu 24.04
    installs 4.0); the quick render works from 3.6, so Render goes there
    and says why."""
    win, shown = _window(monkeypatch, [SHIPPED])
    try:
        quick = _quick(win).widget()
        mod = __import__(type(quick).__module__, fromlist=["x"])
        monkeypatch.setattr(mod, "blender_version", lambda command: version)
        _render_entry(win).trigger()
        assert shown[-1] == opens
        if opens == "extension_render_blender":
            assert "Blender 4.2 or newer" in win.statusBar().currentMessage()
    finally:
        _close(win)


@pytest.mark.skipif(shutil.which("blender") is None,
                    reason="no Blender on this machine")
def test_the_blender_version_is_read_from_blender_itself():
    plugins, _ = extensions.discover_plugins([SHIPPED])
    (rb_plugin,) = [p for p in plugins if p.stem == "render_blender"]
    import sys
    mod = sys.modules[f"ingetrazo_plugin_{rb_plugin.stem}"]
    version = mod.blender_version([shutil.which("blender")])
    assert version is not None and version >= (2, 80)
    assert mod.blender_version(["/no/such/blender"]) is None


def test_its_blender_script_builds_the_survey_and_the_images():
    """Render Studio builds its scene with a script of its own that used
    IngeTrazo's pieces but never the job's ``backdrop``: the drone survey
    and the reference images write_job sends were left out of its renders
    (checked with the plaza, 05-12). The included copy calls IngeTrazo's
    ``add_backdrop``, whose signature is pinned here on both sides."""
    import ast
    studio = (SHIPPED / "render_studio" / "blender" /
              "studio_scene.py").read_text(encoding="utf-8")
    assert 'core["add_backdrop"](scene, job["backdrop"], ' in studio
    ours = ast.parse(rb.render_script().read_text(encoding="utf-8"))
    (fn,) = [n for n in ours.body if isinstance(n, ast.FunctionDef)
             and n.name == "add_backdrop"]
    assert [a.arg for a in fn.args.args] == ["scene", "cfg", "ambience"]


def test_its_blender_script_tunes_the_photo_to_its_exposure():
    """The photo came out darker under its own look and automatic exposure
    (-3.3 EV with the plaza's sky): once the exposure is set it asks
    IngeTrazo's ``tune_backdrop(scene)`` to show the photo in its colours."""
    import ast
    studio = (SHIPPED / "render_studio" / "blender" /
              "studio_scene.py").read_text(encoding="utf-8")
    tree = ast.parse(studio)
    (expose,) = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name == "_expose"]
    body = ast.get_source_segment(studio, expose)
    assert body.index('core["tune_backdrop"](scene)') > body.index("scene.view_settings.exposure =")
    ours = ast.parse(rb.render_script().read_text(encoding="utf-8"))
    (fn,) = [n for n in ours.body if isinstance(n, ast.FunctionDef)
             and n.name == "tune_backdrop"]
    assert [a.arg for a in fn.args.args] == ["scene"]


# ---- Shown as «Render» (Marco, 05-12) ------------------------------------------------

def test_it_is_shown_as_render_and_credited_as_render_studio(monkeypatch):
    """Its panel, windows, menu and messages say «Render»; the Extension
    manager, About and AUTHORS keep «Render Studio» (moominot's)."""
    win, _shown = _window(monkeypatch, [SHIPPED])
    try:
        studio = win.extension_panels()["extension_render_studio"]
        assert studio.windowTitle() == "Render"
        assert win._extension_name("render_studio") == "Render"
        texts = [a.text() for a in _actions(win._ext_menu)]
        assert "Render materials…" in texts and "Render lights…" in texts
        assert not [t for t in texts if "Render Studio" in t], texts
        subs = [a.text() for a in win._ext_menu.actions() if a.menu()]
        assert "Render Studio" not in subs
        panel = studio.widget().studio_panel()
        import importlib
        i18n = importlib.import_module(
            type(panel).__module__.rsplit(".", 1)[0] + ".i18n")
        assert i18n.tr("Blender was not found: choose it in the Render "
                       "Studio panel.").endswith("in the Render panel.")
        # another extension's name is left as it is
        assert i18n.named("Render Studio Library is not installed.") == \
            "Render Studio Library is not installed."
        from PySide6.QtWidgets import QWidget
        seen = [w.windowTitle() for w in [panel, *panel.findChildren(QWidget)]]
        assert not [t for t in seen if "Render Studio" in t], seen
        about = (app_root() / "AUTHORS").read_text(encoding="utf-8")
        assert "Render Studio" in about and "moominot" in about
    finally:
        _close(win)


def test_without_a_name_from_the_program_it_keeps_its_own():
    """The hook is for a program that gives one (``app.display_name``):
    without it, Render Studio as its author publishes it."""
    plugins, _ = extensions.discover_plugins([SHIPPED])
    assert any(p.stem == "render_studio" for p in plugins)
    import importlib
    i18n = importlib.import_module("ingetrazo_plugin_render_studio.i18n")
    keep = i18n._shown_as
    try:
        i18n.show_name_as("Render Studio", None)
        assert i18n.tr("Render Studio…") == "Render Studio…"
        i18n.show_name_as("Render Studio", "Render",
                          keep=("Render Studio Library",))
        assert i18n.tr("Render Studio…") == "Render…"
        assert i18n.named("Render Studio Library") == "Render Studio Library"
    finally:
        i18n._shown_as = keep
    from views.extension_api import ExtensionApp
    assert ExtensionApp(None, "render_studio").display_name == "Render"
    assert ExtensionApp(None, "planarq").display_name is None


# ---- It wears IngeTrazo's theme (Marco, 05-12: «adáptalo parecido a Estilos») ---------

def test_its_cards_and_buttons_follow_the_apps_theme(monkeypatch):
    """No colour of its own: a card's header is the app palette's button
    shade (not the accent, which made it wine red), its buttons the app's
    button with a darker frame, and a change of theme reaches them."""
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication
    from views import theme
    import importlib
    app = QApplication.instance()
    before = theme._applied or theme.saved_theme()
    win, _shown = _window(monkeypatch, [SHIPPED])
    try:
        panel = win.extension_panels()["extension_render_studio"].widget().studio_panel()
        pkg = type(panel).__module__.rsplit(".", 1)[0]
        widgets = importlib.import_module(pkg + ".widgets")
        flat = widgets.flat_style()
        assert "background: palette(button)" in flat
        assert "rgba(128,128,128" not in flat + widgets.SPLIT_STYLE
        accent = theme.accent_color()
        assert f"rgba({accent.red()},{accent.green()},{accent.blue()}" not in flat
        card = panel.findChildren(widgets.Card)[0]
        card.resize(300, 120)
        seen = []
        for mode in ("dark", "light"):
            theme.apply_theme(app, mode)
            QApplication.processEvents()
            img = card.grab().toImage()
            header = img.pixelColor(card.width() // 2, 4)
            want = app.palette().color(QPalette.Button)
            assert abs(header.red() - want.red()) <= 3, (mode, header.name(), want.name())
            assert abs(header.green() - want.green()) <= 3
            assert abs(header.blue() - want.blue()) <= 3
            seen.append(header.name())
        assert seen[0] != seen[1]
    finally:
        theme.apply_theme(app, before)
        _close(win)


def test_the_entries_under_a_buttons_arrow_read_in_the_language():
    """The arrow of Render (Render and save…, Render the selected scenes,
    Open in Blender…) and of Save picture (Copy picture) opened a menu in
    English in every language: QActions are not widgets, so the panel's
    translation pass never reached them."""
    import importlib

    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication

    from core import i18n as core_i18n
    QApplication.instance() or QApplication([])
    extensions.discover_plugins([SHIPPED])
    widgets = importlib.import_module("ingetrazo_plugin_render_studio.widgets")
    before = core_i18n.current_language()
    core_i18n.set_language("de")
    try:
        act = QAction("Open in Blender…")
        act.setToolTip("Expert mode: opens the scene, as Render would make it, "
                       "in a Blender with its own window to work in it. The "
                       "file is saved first; nothing is rendered.")
        b = widgets.split_button("Render", lambda: None, "", [act])
        (shown,) = b.menu().actions()
        assert shown.text() == "In Blender öffnen…"
        assert shown.toolTip().startswith("Expertenmodus: ")
    finally:
        core_i18n.set_language(before)


def test_its_panel_is_built_when_needed_not_at_start(monkeypatch):
    """Building the panel took most of a second of IngeTrazo's start (09-12):
    it waits for its tab to show, and then comes on its own."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    st = QSettings()
    for key in ("ui/hidden_trays", "ui/known_trays"):   # a first run: the tab closed
        st.remove(key)
    win, _shown = _window(monkeypatch, [SHIPPED])
    try:
        assert win.extension_panels()["extension_render_studio"].isHidden()
        win.show()
        for _ in range(5):
            QApplication.processEvents()
        host = win.extension_panels()["extension_render_studio"].widget()
        assert host.findChild(QWidget_type(), "render_studio_panel") is None
        win.show_panel(win.extension_panels()["extension_render_studio"]) \
            if hasattr(win, "show_panel") else \
            win.extension_panels()["extension_render_studio"].show()
        win.extension_panels()["extension_render_studio"].raise_()
        for _ in range(5):
            QApplication.processEvents()
        panel = host.findChild(QWidget_type(), "render_studio_panel")
        assert panel is not None and panel.isVisible()
        assert host.studio_panel() is panel             # built once
        # The toolbar's actions are the panel's own.
        assert panel.commands.materials.parent() is host
    finally:
        _close(win)


def test_a_menu_entry_builds_the_panel(monkeypatch):
    win, _shown = _window(monkeypatch, [SHIPPED])
    try:
        host = win.extension_panels()["extension_render_studio"].widget()
        opened = []
        panel_mod = __import__("importlib").import_module(
            "ingetrazo_plugin_render_studio.panel")
        monkeypatch.setattr(panel_mod.StudioPanel, "open_materials",
                            lambda self: opened.append(self))
        _action(win, "Render materials…").trigger()
        assert opened and opened[0] is host.studio_panel()
    finally:
        _close(win)


def QWidget_type():
    from PySide6.QtWidgets import QWidget
    return QWidget
