# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Window ▸ Preferences — the scattered QSettings, gathered in one dialog.

Three tabs. **General**: UI language (applied on restart, same contract as
the Window ▸ Language menu) and how the rest of the model reads while
editing a group (applied live through ``set_edit_rest_mode``, the same path
the Camera menu uses, so its checkmarks stay honest). **Import**: the units
suggested by the OBJ and DXF/DWG import dialogs (each dialog still asks —
these are the preselected answers) and the coordinate-entry mode shared by
the georef dialogs. **AI Assistant**: the same ``ia/*`` keys the assistant
dialog reads when it opens — provider, API key, model, Ollama URL,
screenshots.

Values are written on OK (with a ``sync()`` flush, the house crash-safety
pattern); Cancel touches nothing.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, QSettings, QSize, Qt, Slot
from PySide6.QtGui import QFontDatabase, QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core import _native
from core import general_settings as _gs
from core.i18n import LANGUAGE_NAMES as _LANGUAGE_NAMES
from core.i18n import SYSTEM as SYSTEM_LANGUAGE
from core.i18n import (available_languages, current_language,
                       resolve_language, tr)


class _NdofStatusLabel(QLabel):
    """Track connection status until Qt destroys the receiver widget."""

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self._device = device
        self.refresh()
        device.status_changed.connect(self.refresh)

    @Slot()
    def refresh(self):
        name = self._device.backend_name
        self.setText(tr("Device driver found: {name}", name=name) if name else tr(
            "No 3D mouse connection. On Linux start spacenavd; "
            "on Windows and macOS install the 3Dconnexion driver. "
            "Connection is retried automatically."))

# ---- Gamepad status label START -------------------------------------------
class _GamepadStatusLabel(QLabel):
    """Track the gamepad's connection until Qt destroys the label."""

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self._device = device
        self.refresh()
        device.status_changed.connect(self.refresh)

    @Slot()
    def refresh(self):
        name = self._device.backend_name
        shown = {"sdl": "SDL2 / pygame", "xinput": "XInput"}.get(name, name)
        self.setText(tr("Gamepad connected ({name}).", name=shown) if name else tr(
            "No gamepad connected. The F710 must be on X (or D with "
            "pygame installed); connection is retried automatically."))
# ---- Gamepad status label END ---------------------------------------------

#: The import dialogs' unit vocabularies (must match the dialogs in
#: main_window — the setting is their preselected answer).
_OBJ_UNITS = (("m", "Metres"), ("cm", "Centimetres"), ("mm", "Millimetres"),
              ("in", "Inches"), ("ft", "Feet"))
_DXF_UNITS = (("mm", "Millimetres"), ("cm", "Centimetres"), ("m", "Metres"),
              ("in", "Inches"), ("ft", "Feet"))
_REST_MODES = (("normal", "Show normally"), ("fade", "Fade"),
               ("hide", "Hide (fastest)"))
_UNITS_FOR_NEW_KEY = "units/use_for_new_documents"
_DEFAULTS_NOTE = (
    "Puts the settings of this window back to how IngeTrazo comes. "
    "Nothing is saved until you press OK. The language, the AI Assistant, "
    "the keyboard shortcuts and the units of the open document stay as "
    "they are.")


def graphics_server_applies(platform: str | None = None) -> bool:
    """Whether choosing the display server means anything here: on Linux."""
    import sys
    return (platform or sys.platform).startswith("linux")


def _section_label(text: str) -> QLabel:
    """A bold heading over one block of the Gamepad page."""
    label = QLabel(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class _ScrollingPage(QScrollArea):
    """A Preferences page that scrolls when the dialog is shorter than it
    (#1336). It still ASKS for its whole size, so on a screen with room
    the dialog opens as before; only its minimum drops, so the dialog can
    be made smaller than its tallest page."""

    def __init__(self, page: QWidget) -> None:
        super().__init__()
        self.setWidget(page)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

    def sizeHint(self) -> QSize:
        hint = self.widget().sizeHint()
        bar = self.verticalScrollBar().sizeHint().width()
        return QSize(hint.width() + bar, hint.height())

    def minimumSizeHint(self) -> QSize:
        # A few rows, in both directions: the dialog opens at its natural
        # size wherever it fits, so a page only scrolls on a screen too
        # small for it, or when made smaller by hand.
        return QSize(320, 120)


#: Room left for the window's title bar and frame when the dialog is
#: fitted to the screen (they are not part of its own geometry).
_FRAME_ALLOWANCE = 48
# ---- Gamepad physical controls START ----------------------------------------
#: The Gamepad page zips these with ``core.gamepad``'s action tuples, so
#: the two lists must stay the same length (a test pins that).
PAD_AXIS_LABELS = (
    tr("Orbit X"),
    tr("Orbit Y"),
    tr("Pan X"),
    tr("Pan Y"),
    tr("Zoom"),
    tr("Orbit Z"),
    tr("Disabled"))

PAD_BUTTON_ACTION_LABELS = (
    tr("Nothing"),
    tr("Zoom Extents"),
    tr("Top"),
    tr("Bottom"),
    tr("Front"),
    tr("Back"),
    tr("Left"),
    tr("Right"),
    tr("Isometric"),
    tr("Perspective / Parallel"),
    tr("Two-point perspective"),
    tr("Zoom In"),
    tr("Zoom Out"),
    tr("Pan Left"),
    tr("Pan Right"),
    tr("Pan Up"),
    tr("Pan Down"),
    tr("Turn Left"),
    tr("Turn Right"),
    tr("Tilt Up"),
    tr("Tilt Down"),
    tr("Roll counterclockwise"),
    tr("Roll clockwise"),
)
# ---- Gamepad physical controls END ------------------------------------------

class PreferencesDialog(QDialog):
    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self.setWindowTitle(tr("Preferences") + " — IngeTrazo")
        self.setMinimumWidth(440)
        st = QSettings()

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        # ---- General --------------------------------------------------------
        general = QWidget()
        form = QFormLayout(general)
        self._lang = QComboBox()
        self._lang.addItem(tr("Same as the system"), SYSTEM_LANGUAGE)
        for code in available_languages():
            self._lang.addItem(_LANGUAGE_NAMES.get(code, code), code)
        pending = str(st.value("language") or SYSTEM_LANGUAGE)
        self._lang.setCurrentIndex(max(0, self._lang.findData(pending)))
        form.addRow(tr("Language:"), self._lang)

        from views.theme import (CAMPBELL, DARK, LIGHT, SAND, SLATE,
                                 SOLARIZED, STUDIO, SYSTEM, saved_theme)
        self._theme = QComboBox()
        for key, label in ((DARK, tr("Dark")), (SLATE, tr("Slate")),
                           (STUDIO, tr("Studio")), (SOLARIZED, tr("Solarized")),
                           (CAMPBELL, tr("Campbell")),
                           (LIGHT, tr("Light")),
                           (SAND, tr("Sand")),
                           (SYSTEM, tr("Same as the system"))):
            self._theme.addItem(label, key)
        self._theme.setCurrentIndex(max(0, self._theme.findData(
            saved_theme())))
        self._theme.setToolTip(tr(
            "Colours of menus, panels and toolbars. «Same as the system» "
            "switches along with the desktop's light or dark mode. The 3D "
            "view keeps its own style. Applies at once."))
        form.addRow(tr("Theme:"), self._theme)

        from views.theme import ACCENTS, accent_color, saved_accent
        self._accent = QComboBox()
        for key, label, _rgb in ACCENTS:
            swatch = QPixmap(14, 14)
            swatch.fill(accent_color(key))
            self._accent.addItem(QIcon(swatch), tr(label), key)
        self._accent.setCurrentIndex(max(0, self._accent.findData(
            saved_accent())))
        self._accent.setToolTip(tr(
            "Colour of the details of the icons and of the toolbar buttons "
            "under the mouse. «Same as the system» uses the desktop's "
            "accent colour. The selection in the 3D view stays orange. "
            "Applies at once."))
        form.addRow(tr("Accent colour:"), self._accent)

        from views.theme import ICON_INK_CHOICES, icon_ink, saved_icon_ink
        self._icon_ink = QComboBox()
        for key, label, _rgb in ICON_INK_CHOICES:
            swatch = QPixmap(14, 14)
            swatch.fill(icon_ink(key))
            self._icon_ink.addItem(QIcon(swatch), tr(label), key)
        self._icon_ink.setCurrentIndex(max(0, self._icon_ink.findData(
            saved_icon_ink())))
        self._icon_ink.setToolTip(tr(
            "Colour of the lines of the icons in the toolbars, menus and "
            "panels. «Automatic» uses the theme's grey, light on the dark "
            "themes and dark on the light ones. Applies at once."))
        form.addRow(tr("Icon line colour:"), self._icon_ink)

        self._rest = QComboBox()
        for key, label in _REST_MODES:
            self._rest.addItem(tr(label), key)
        self._rest.setCurrentIndex(max(0, self._rest.findData(
            window.viewport.edit_rest_mode)))
        form.addRow(tr("Rest of model while editing:"), self._rest)

        # A colour wash rather than translucent geometry: the surroundings
        # keep hiding what is behind them while the open group remains at
        # full strength.
        fade_row = QHBoxLayout()
        self._rest_fade = QSlider(Qt.Horizontal)
        self._rest_fade.setRange(0, 100)
        current_fade = getattr(window.viewport, "edit_rest_fade", 0.75)
        try:
            current_fade = float(current_fade)
        except (TypeError, ValueError):
            # Lightweight viewport stand-ins used by embedders/tests may
            # provide only generic callable attributes.
            current_fade = 0.75
        self._rest_fade.setValue(round(current_fade * 100))
        from views.tray import style_slider
        style_slider(self._rest_fade)
        self._rest_fade.setToolTip(tr(
            "How strongly the rest of the model is washed toward grey while "
            "a group or component is open."))
        self._rest_fade_value = QLabel()
        self._rest_fade_value.setMinimumWidth(42)
        fade_row.addWidget(self._rest_fade, 1)
        fade_row.addWidget(self._rest_fade_value)
        form.addRow(tr("Fade intensity:"), fade_row)
        self._rest_fade.valueChanged.connect(
            self._sync_rest_fade_controls)
        self._rest.currentIndexChanged.connect(
            self._sync_rest_fade_controls)
        self._sync_rest_fade_controls()

        row = QHBoxLayout()
        self._autosave = QCheckBox(tr("Auto-save every"))
        self._autosave.setChecked(str(_gs.value("autosave", "1", st))
                                  != "0")
        row.addWidget(self._autosave)
        self._autosave_min = QSpinBox()
        self._autosave_min.setRange(1, 60)
        self._autosave_min.setSuffix(" " + tr("min"))
        try:
            self._autosave_min.setValue(int(_gs.value("autosave_min", 5, st)))
        except (TypeError, ValueError):
            self._autosave_min.setValue(5)
        self._autosave.toggled.connect(self._autosave_min.setEnabled)
        self._autosave_min.setEnabled(self._autosave.isChecked())
        row.addWidget(self._autosave_min)
        row.addStretch()
        form.addRow("", row)

        self._backup = QCheckBox(tr("Keep a backup of the previous save "
                                    "(.igz.bak)"))
        self._backup.setChecked(str(_gs.value("backup", "1", st)) != "0")
        form.addRow("", self._backup)

        self._thumbnail = QCheckBox(tr("Save a picture of the model in the "
                                       "document"))
        self._thumbnail.setToolTip(tr(
            "A small picture of the first scene (or of the view, when there "
            "are no scenes), shown by the file manager. Off, a model without "
            "textures is saved as plain text (JSON)."))
        self._thumbnail.setChecked(
            str(_gs.value("save_thumbnail", "1", st)) != "0")
        form.addRow("", self._thumbnail)
        # How Save writes the .igz (formats.igz.SAVE_FORMATS).
        self._save_format = QComboBox()
        self._save_format.addItem(tr("Automatic (compact)"), "auto")
        self._save_format.addItem(tr("Plain JSON (for version control)"),
                                  "json")
        i = self._save_format.findData(str(_gs.value("save_format", "auto",
                                                     st)))
        self._save_format.setCurrentIndex(max(i, 0))
        self._save_format.setToolTip(tr(
            "Automatic packs textures and big models into a compact archive. "
            "Plain JSON always writes readable text, so Git and other version "
            "control can show what changed; its images go to a folder beside "
            "the document (Name.assets) that travels with it."))
        form.addRow(tr("Save format"), self._save_format)

        self._undo_steps = QSpinBox()
        self._undo_steps.setRange(0, 5000)
        self._undo_steps.setSpecialValueText(tr("unlimited"))
        self._undo_steps.setValue(int(_gs.value("undo_steps", 200, st)))
        self._undo_steps.setToolTip(tr(
            "Steps kept for Undo. Each one holds a snapshot of the model, "
            "so fewer steps mean less memory on a big model; 0 = unlimited."))
        form.addRow(tr("Undo steps"), self._undo_steps)

        self._ask_section = QCheckBox(tr(
            "Ask for a name and symbol when placing a section plane"))
        self._ask_section.setChecked(
            str(st.value("section/ask_name", "1")) != "0")
        form.addRow("", self._ask_section)

        self._hover_picture = QCheckBox(tr(
            "Show a picture of the project on hover over its tab"))
        self._hover_picture.setChecked(
            str(st.value("tabs/hover_picture", "1")) != "0")
        form.addRow("", self._hover_picture)

        from core.update_check import auto_enabled, store_managed
        self._check_updates = QCheckBox(tr("Check for new versions at startup"))
        self._check_updates.setToolTip(tr(
            "Once a day, IngeTrazo asks GitHub for the latest version number. "
            "Nothing about you or your files is sent."))
        self._check_updates.setChecked(auto_enabled(st))
        # Into the form, or nowhere: setVisible(True) while it had no
        # parent yet showed it for an instant as a window of its own.
        if not store_managed():
            form.addRow("", self._check_updates)

        # A new document starts with the 1.70 m scale figure; someone who
        # models parts for a 3D printer starts on an empty sheet (#221).
        self._scale_figure = QCheckBox(tr(
            "Put the scale figure in new documents"))
        self._scale_figure.setChecked(
            str(st.value("new_document/scale_figure", "1")) != "0")
        form.addRow("", self._scale_figure)
        self._build_figure_rows(form, st)

        # What File ▸ New starts from (#221): a plain document, or one of
        # the templates. A template's own units and figure win over the
        # two settings above.
        from core import templates as _templates
        from views.templates_dialog import shown_name
        self._default_template = QComboBox()
        self._default_template.addItem(tr("None (a plain new document)"), "")
        for t in _templates.all_templates():
            self._default_template.addItem(shown_name(t), t.key)
        at = self._default_template.findData(_templates.default_key(st))
        self._default_template.setCurrentIndex(max(0, at))
        self._default_template.setToolTip(tr(
            "File ▸ New and the start of IngeTrazo begin from this "
            "template. File ▸ New from Template… shows them all."))
        form.addRow(tr("Default template:"), self._default_template)
        self._templates_at_start = QCheckBox(tr(
            "Show the templates when IngeTrazo starts"))
        self._templates_at_start.setChecked(_templates.show_at_start(st))
        form.addRow("", self._templates_at_start)

        self._invert = QCheckBox(tr("Invert mouse wheel zoom"))
        self._invert.setChecked(str(st.value("nav/invert_wheel", "0"))
                                != "0")
        form.addRow("", self._invert)

        self._invert_orbit = QCheckBox(tr("Invert vertical orbit"))
        self._invert_orbit.setChecked(str(st.value("nav/invert_orbit_y", "0"))
                                      != "0")
        form.addRow("", self._invert_orbit)

        self._free_orbit = QCheckBox(tr("Free orbit: go over the model"))
        self._free_orbit.setToolTip(tr(
            "The camera can turn all the way over the top and under the "
            "bottom; the model may end up upside down. Any standard view "
            "puts it upright again."))
        self._free_orbit.setChecked(str(st.value("nav/free_orbit", "0"))
                                    != "0")
        form.addRow("", self._free_orbit)

        self._middle_pans = QCheckBox(tr(
            "Middle-button drag pans (Shift + drag orbits)"))
        self._middle_pans.setChecked(
            str(st.value("nav/middle_drag_pans", "0")) != "0")
        form.addRow("", self._middle_pans)

        from tools.walkthrough import look_sensitivity
        self._look_sens = QSpinBox()
        self._look_sens.setRange(1, 100)
        self._look_sens.setValue(look_sensitivity())
        self._look_sens.setToolTip(tr(
            "How fast a drag turns the head in First Person"))
        form.addRow(tr("Mouse-look sensitivity:"), self._look_sens)

        # The pointer while a tool is active: its own icon (the default),
        # or the classic crosshair or the plain arrow for who prefers them.
        self._cursor_style = QComboBox()
        for key, label in (("tool", "The tool's icon"),
                           ("crosshair", "Crosshair"), ("arrow", "Arrow")):
            self._cursor_style.addItem(tr(label), key)
        self._cursor_style.setCurrentIndex(max(0, self._cursor_style.findData(
            str(_gs.value("cursor_style", "tool", st)).lower())))
        form.addRow(tr("Tool cursor:"), self._cursor_style)
        self._build_radial_rows(form, st)

        self._msaa = QComboBox()
        for n in (0, 2, 4, 8):
            self._msaa.addItem(tr("Off") if n == 0 else f"{n}x", n)
        try:
            msaa_now = int(st.value("display/msaa", 4))
        except (TypeError, ValueError):
            msaa_now = 4
        self._msaa.setCurrentIndex(max(0, self._msaa.findData(
            msaa_now if msaa_now in (0, 2, 4, 8) else 4)))
        form.addRow(tr("Anti-aliasing (MSAA):"), self._msaa)

        # Soft sun shadows (#1281): off by default, they cost the graphics
        # card more on every frame while the sun casts shadows.
        from views.viewport import SOFT_SHADOW_SPREAD
        row = QHBoxLayout()
        self._soft_shadows = QCheckBox(tr("Soft sun shadows"))
        self._soft_shadows.setToolTip(tr(
            "Shadow edges that soften away from what casts them, as in "
            "daylight. They cost the graphics card more while the sun casts "
            "shadows."))
        row.addWidget(self._soft_shadows)
        self._soft_level = QComboBox()
        for level, label in ((1, "Slight"), (2, "Moderate"), (3, "Strong")):
            self._soft_level.addItem(tr(label), level)
        try:
            soft_now = int(st.value("display/soft_shadows", 0))
        except (TypeError, ValueError):
            soft_now = 0
        try:
            level_now = int(st.value("display/soft_shadows_level", 2))
        except (TypeError, ValueError):
            level_now = 2
        if soft_now in SOFT_SHADOW_SPREAD:
            level_now = soft_now
        self._soft_level.setCurrentIndex(max(0, self._soft_level.findData(
            level_now if level_now in SOFT_SHADOW_SPREAD else 2)))
        self._soft_shadows.setChecked(soft_now in SOFT_SHADOW_SPREAD)
        self._soft_shadows.toggled.connect(self._soft_level.setEnabled)
        self._soft_level.setEnabled(self._soft_shadows.isChecked())
        row.addWidget(self._soft_level)
        row.addStretch()
        form.addRow("", row)

        from views.icons import TOOLBAR_ICON_SIZES, toolbar_icon_px
        self._icon_px = QComboBox()
        for px, label in TOOLBAR_ICON_SIZES:
            self._icon_px.addItem(f"{tr(label)} ({px} px)", px)
        self._icon_px.setCurrentIndex(max(0, self._icon_px.findData(
            toolbar_icon_px())))
        self._icon_px.setToolTip(tr(
            "Size of the icons on every toolbar — the model's and the "
            "sheet composer's. Applies at once."))
        form.addRow(tr("Toolbar icons:"), self._icon_px)

        # How the extensions' entries show (18-10: with the whole catalog
        # the Extensions menu and the right-click menu outgrew the screen).
        self._ext_menus = QComboBox()
        for code, label in (
                ("auto", "Group them when there are many"),
                ("always", "Always in submenus"),
                ("flat", "Each entry on its own")):
            self._ext_menus.addItem(tr(label), code)
        self._ext_menus.setCurrentIndex(max(0, self._ext_menus.findData(
            str(_gs.value("ext_menus", "auto", st) or "auto"))))
        self._ext_menus.setToolTip(tr(
            "How the extensions' entries show in the right-click menu "
            "(at once) and in the Extensions menu (at the next start)."))
        form.addRow(tr("Extension menus:"), self._ext_menus)

        from core.platform_choice import AUTO, WAYLAND, XCB
        self._platform = QComboBox()
        for key, label in ((AUTO, tr("Automatic (X11 on KDE Plasma or with a fractional display scale)")),
                           (WAYLAND, tr("Wayland")), (XCB, tr("X11 (XWayland)"))):
            self._platform.addItem(label, key)
        self._platform.setCurrentIndex(max(0, self._platform.findData(
            str(_gs.value("platform", AUTO, st) or AUTO))))
        self._platform.setToolTip(tr(
            "Which display server Qt draws through. Under Wayland with a "
            "125 % / 150 % display scale the viewport stutters; X11 "
            "(XWayland) draws smoothly and stays crisp. Takes effect at the "
            "next start."))
        # Wayland or X11 is a question only Linux asks: on Windows and
        # macOS the row spoke of KDE and XWayland to someone with neither
        # (#1179). The box is still made — reading and saving go through
        # it — only not shown.
        if graphics_server_applies():
            form.addRow(tr("Graphics server:"), self._platform)
        else:
            self._platform.setParent(general)
            self._platform.hide()

        # The Rust engine (core._native): on by default, read
        # once at start. Greyed out in a build that does not carry it.
        self._rust = QCheckBox(tr("Rust engine"))
        self._rust.setChecked(str(_gs.value(_native.SETTING, _native.DEFAULT, st)) == "1")
        if _native.available() is None:
            self._rust.setEnabled(False)
            self._rust.setToolTip(tr("This build of IngeTrazo does not carry "
                                     "the Rust engine."))
        else:
            self._rust.setToolTip(tr(
                "Computes the heavy parts (opening big files, hidden lines "
                "of the sheets, intersections, snapping) with the native "
                "engine, much faster on big models, with the same results. "
                "On by default: turn it off only if something looks "
                "different, and report it with the label rust-engine. "
                "Takes effect at the next start."))
        form.addRow("", self._rust)
        tabs.addTab(_ScrollingPage(general), tr("General"))

        # ---- 3D mouse (issue #108) -------------------------------------------
        from views.ndof_input import load_settings, shared_input
        nd = load_settings()
        mouse3d = QWidget()
        form = QFormLayout(mouse3d)
        self._ndof_on = QCheckBox(tr("Navigate with a 3D mouse (SpaceMouse)"))
        self._ndof_on.setChecked(nd.enabled)
        form.addRow("", self._ndof_on)
        self._ndof_speed = QSpinBox()
        self._ndof_speed.setRange(25, 400)
        self._ndof_speed.setSingleStep(25)
        self._ndof_speed.setSuffix(" %")
        self._ndof_speed.setValue(int(round(nd.sensitivity * 100)))
        form.addRow(tr("Speed:"), self._ndof_speed)
        # Legacy inversion controls have been replaced by physical-axis controls.
        # Preserve their effective values when upgrading an Original configuration.
        self._ndof_lock = QCheckBox(tr(
            "Pan and zoom only (no rotation — for drawing in plan)"))
        self._ndof_lock.setChecked(nd.lock_rotation)
        form.addRow("", self._ndof_lock)
        name = shared_input().backend_name
        status = _NdofStatusLabel(shared_input(), self)
        status.setWordWrap(True)
        form.addRow("", status)
        # Live reading: nobody on the team has a device, so an owner can say
        # which number each move of the cap changes and which way IngeTrazo
        # takes it — one look settles a sign (#108, the 12-10 video).
        if name:
            hint = QLabel(tr("Live reading — move the cap one way at a time:"))
            hint.setWordWrap(True)
            form.addRow("", hint)
            self._ndof_raw = QLabel("—")
            self._ndof_read = QLabel("—")
            mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
            for lab in (self._ndof_raw, self._ndof_read):
                lab.setFont(mono)
                lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
                form.addRow("", lab)
            dev = shared_input()
            dev.raw.connect(self._show_ndof_raw)
            dev.motion.connect(self._show_ndof_read)
            # The device outlives the dialog: let go when it closes.
            self.finished.connect(self._drop_ndof_monitor)
        # Six independent physical-axis assignments.
        from core.ndof import AXES, ACTIONS, DEFAULT_MAPPING
        self._ndof_loading = False
        self._ndof_named = self._read_named_ndof_profiles()
        self._ndof_selected_name = str(st.value("ndof/selected_profile", ""))
        self._ndof_preset = QComboBox()
        self._ndof_preset.addItem(tr("Original"), "original")
        self._ndof_preset.addItem(tr("FreeCAD-style"), "freecad")
        self._ndof_preset.addItem(tr("Custom"), "custom")
        for name in sorted(self._ndof_named, key=str.casefold):
            self._ndof_preset.addItem(name, "named:" + name)
        selected = ("named:" + self._ndof_selected_name
                    if self._ndof_selected_name in self._ndof_named
                    else nd.mapping_preset)
        self._ndof_preset.setCurrentIndex(max(0, self._ndof_preset.findData(selected)))
        form.addRow(tr("Axis mapping preset:"), self._ndof_preset)
        self._ndof_axes = {}
        axis_labels = ("Move left / right", "Move up / down", "Push / pull",
                       "Tilt forward / back", "Twist left / right",
                       "Roll left / right")
        # One label per entry of ndof.ACTIONS, in its order: zip() stops at
        # the shorter, and a missing one shifted "Disabled" onto Orbit Z.
        action_labels = ("Pan X", "Pan Y", "Zoom", "Orbit X", "Orbit Y",
                         "Orbit Z", "Disabled")
        for axis, axis_label in zip(AXES, axis_labels):
            row = QHBoxLayout()
            action = QComboBox()
            for key, label in zip(ACTIONS, action_labels):
                action.addItem(tr(label), key)
            action.setCurrentIndex(max(
                0, action.findData(nd.axis_mapping.get(axis, DEFAULT_MAPPING[axis]))))
            invert = QCheckBox(tr("Invert"))
            invert.setChecked(nd.axis_inversion.get(axis, False))
            speed = QSpinBox()
            speed.setRange(25, 400)
            speed.setSingleStep(25)
            speed.setSuffix(" %")
            speed.setValue(round(nd.axis_sensitivity.get(axis, 1.0) * 100))
            row.addWidget(action)
            row.addWidget(invert)
            row.addWidget(speed)
            form.addRow(tr(axis_label) + ":", row)
            self._ndof_axes[axis] = (action, invert, speed)

        # Do not lock axis widgets for any preset. Editing creates Custom.
        # Block change handlers while loading a preset to prevent recursion.
        def _preset_changed(_index):
            from core.ndof import FREECAD_MAPPING, FREECAD_INVERSION
            choice = self._ndof_preset.currentData()
            if choice == "custom":
                return
            if choice == "original":
                mapping = DEFAULT_MAPPING
                inversion = {axis: False for axis in AXES}
                speeds = {axis: 1.0 for axis in AXES}
                global_speed = 1.0
            elif choice == "freecad":
                mapping = FREECAD_MAPPING
                inversion = FREECAD_INVERSION
                speeds = {axis: 1.0 for axis in AXES}
                global_speed = 1.0
            elif isinstance(choice, str) and choice.startswith("named:"):
                profile = self._ndof_named.get(choice[6:])
                if profile is None:
                    return
                mapping, inversion, speeds = (profile.axis_mapping,
                                               profile.axis_inversion,
                                               profile.axis_sensitivity)
                global_speed = profile.sensitivity
            else:
                return
            self._ndof_loading = True
            try:
                self._ndof_speed.setValue(round(global_speed * 100))
                for axis, (action, invert, speed) in self._ndof_axes.items():
                    action.setCurrentIndex(action.findData(mapping[axis]))
                    invert.setChecked(inversion[axis])
                    speed.setValue(round(speeds[axis] * 100))
            finally:
                self._ndof_loading = False

        def _axis_edited(*_args):
            if self._ndof_loading:
                return
            index = self._ndof_preset.findData("custom")
            if self._ndof_preset.currentIndex() != index:
                self._ndof_preset.blockSignals(True)
                self._ndof_preset.setCurrentIndex(index)
                self._ndof_preset.blockSignals(False)

        self._ndof_preset.currentIndexChanged.connect(_preset_changed)
        for action, invert, speed in self._ndof_axes.values():
            action.currentIndexChanged.connect(_axis_edited)
            invert.toggled.connect(_axis_edited)
            speed.valueChanged.connect(_axis_edited)
        self._ndof_speed.valueChanged.connect(_axis_edited)
        # Respect saved values when opening the dialog; do not reapply the
        # preset here, which could overwrite previously customised settings.
        if nd.mapping_preset == "original":
            legacy = {
                "right": nd.invert_pan != nd.invert_pan_x,
                "up": nd.invert_pan != nd.invert_pan_y,
                "forward": nd.invert_zoom,
                "tilt": nd.invert_rotate != nd.invert_tilt,
                "spin": nd.invert_rotate != nd.invert_spin,
                "roll": False,
            }
            self._ndof_loading = True
            for axis, (_, invert, _) in self._ndof_axes.items():
                invert.setChecked(legacy[axis])
            self._ndof_loading = False
        profile_buttons = QHBoxLayout()
        self._ndof_load = QPushButton(tr("Load profile…"))
        self._ndof_save = QPushButton(tr("Save profile…"))
        self._ndof_reset = QPushButton(tr("Reset to defaults"))
        for button in (self._ndof_load, self._ndof_save, self._ndof_reset):
            profile_buttons.addWidget(button)
        form.addRow("", profile_buttons)
        self._ndof_load.clicked.connect(self._load_ndof_profile)
        self._ndof_save.clicked.connect(self._save_ndof_profile)
        self._ndof_reset.clicked.connect(self._reset_ndof_profile)
        tabs.addTab(_ScrollingPage(mouse3d), tr("3D Mouse"))

        # ---- Gamepad settings UI START --------------------------------------
        from views.gamepad_input import load_settings as load_pad
        from views.gamepad_input import shared_input as shared_pad
        from core.gamepad import (AXES as PAD_AXES,
                                  AXIS_ACTIONS as PAD_ACTIONS,
                                  BUTTONS as PAD_BUTTONS,
                                  BUTTON_ACTIONS as PAD_BUTTON_ACTIONS)
        gp = load_pad()
        gamepad = QWidget()
        form = QFormLayout(gamepad)
        self._pad_on = QCheckBox(tr("Navigate with gamepad"))
        self._pad_on.setChecked(gp.enabled)
        form.addRow("", self._pad_on)
        self._pad_backend = QComboBox()
        self._pad_backend.addItem(tr("Automatic (SDL2 first)"), "auto")
        self._pad_backend.addItem(tr("SDL2 / pygame"), "sdl")
        self._pad_backend.addItem(tr("XInput (Windows)"), "xinput")
        self._pad_backend.setCurrentIndex(max(0, self._pad_backend.findData(
            getattr(gp, "backend", "auto"))))
        self._pad_backend.setToolTip(tr(
            "Automatic uses SDL2 / pygame first and falls back to XInput "
            "on Windows; choose one to force it alone."))
        form.addRow(tr("Backend:"), self._pad_backend)
        self._pad_speed = QSpinBox()
        self._pad_speed.setRange(25, 400)
        self._pad_speed.setSingleStep(25)
        self._pad_speed.setSuffix(" %")
        self._pad_speed.setValue(int(round(gp.sensitivity * 100)))
        form.addRow(tr("Speed:"), self._pad_speed)
        self._pad_dead = QSpinBox()
        self._pad_dead.setRange(0, 50)
        self._pad_dead.setSingleStep(1)
        self._pad_dead.setSuffix(" %")
        self._pad_dead.setValue(int(round(gp.deadzone * 100)))
        self._pad_dead.setToolTip(tr(
            "How far a stick must move from the centre before it moves "
            "the view: a worn stick does not rest at zero."))
        form.addRow(tr("Dead zone:"), self._pad_dead)

        form.addRow(_section_label(tr("Controls")))
        form.addRow(QFrame(frameShape=QFrame.Shape.HLine,
                           frameShadow=QFrame.Shadow.Sunken))
        pad_axis_labels = (
            tr("Left stick: horizontal (← / →)"),
            tr("Left stick: vertical (↑ / ↓)"),
            tr("Right stick: horizontal (← / →)"),
            tr("Right stick: vertical (↑ / ↓)"),
            tr("Left trigger (LT)"),
            tr("Right trigger (RT)"),
        )
        pad_action_labels = PAD_AXIS_LABELS
        self._pad_axes = {}
        for axis, axis_label in zip(PAD_AXES, pad_axis_labels):
            row = QHBoxLayout()
            action = QComboBox()
            for key, label in zip(PAD_ACTIONS, pad_action_labels):
                action.addItem(tr(label), key)
            action.setCurrentIndex(max(0, action.findData(
                gp.axis_mapping.get(axis, "disabled"))))
            invert = QCheckBox(tr("Invert"))
            invert.setChecked(gp.axis_inversion.get(axis, False))
            speed = QSpinBox()
            speed.setRange(25, 400)
            speed.setSingleStep(25)
            speed.setSuffix(" %")
            speed.setValue(round(gp.axis_sensitivity.get(axis, 1.0) * 100))
            row.addWidget(action)
            row.addWidget(invert)
            row.addWidget(speed)
            form.addRow(tr(axis_label) + ":", row)
            self._pad_axes[axis] = (action, invert, speed)

        form.addRow(_section_label(tr("Button configuration")))
        form.addRow(QFrame(frameShape=QFrame.Shape.HLine,
                           frameShadow=QFrame.Shadow.Sunken))

        self._pad_pan = QSpinBox()
        self._pad_pan.setRange(1, 50)
        self._pad_pan.setSingleStep(1)
        self._pad_pan.setSuffix(" %")
        self._pad_pan.setValue(int(round(gp.pan_step * 100)))
        self._pad_pan.setToolTip(tr(
            "How far one step button press slides the model: a share of "
            "the viewport height."))
        form.addRow(tr("Pan step:"), self._pad_pan)
        self._pad_orbit = QSpinBox()
        self._pad_orbit.setRange(1, 90)
        self._pad_orbit.setSingleStep(1)
        self._pad_orbit.setSuffix("°")
        self._pad_orbit.setValue(int(round(gp.orbit_step_deg)))
        self._pad_orbit.setToolTip(tr(
            "How far one turn or tilt button press moves the view."))
        form.addRow(tr("Orbit step:"), self._pad_orbit)
        self._pad_zoom = QDoubleSpinBox()
        self._pad_zoom.setRange(0.5, 20.0)
        self._pad_zoom.setSingleStep(0.5)
        self._pad_zoom.setDecimals(1)
        self._pad_zoom.setValue(float(gp.zoom_step))
        self._pad_zoom.setToolTip(tr(
            "Wheel notches one zoom button press is worth."))
        form.addRow(tr("Zoom step:"), self._pad_zoom)

        form.addRow(_section_label(tr("Buttons")))
        form.addRow(QFrame(frameShape=QFrame.Shape.HLine,
                           frameShadow=QFrame.Shadow.Sunken))

        pad_button_labels = (
            tr("D-pad up ↑"),
            tr("D-pad down ↓"),
            tr("D-pad left ←"),
            tr("D-pad right →"),
            tr("A"),
            tr("B"),
            tr("X"),
            tr("Y"),
            tr("LB"),
            tr("RB"),
            tr("Back button"),
            tr("Start button"),
            tr("Left stick click"),
            tr("Right stick click"),
        )
        pad_button_action_labels = PAD_BUTTON_ACTION_LABELS
        self._pad_buttons = {}
        for name, label in zip(PAD_BUTTONS, pad_button_labels):
            action = QComboBox()
            for key, text in zip(PAD_BUTTON_ACTIONS,
                                 pad_button_action_labels):
                action.addItem(tr(text), key)
            action.setCurrentIndex(max(0, action.findData(
                gp.button_actions.get(name, "none"))))
            form.addRow(tr(label) + ":", action)
            self._pad_buttons[name] = action

        pad_status = _GamepadStatusLabel(shared_pad(), self)
        form.addRow("", pad_status)
        self._pad_raw = QLabel("—")
        self._pad_raw.setWordWrap(True)
        form.addRow(tr("Device:"), self._pad_raw)
        self._pad_held = set()
        self._pad_button_text = dict(zip(PAD_BUTTONS, pad_button_labels))
        self._pad_buttons_live = QLabel(tr("Nothing"))
        self._pad_buttons_live.setWordWrap(True)
        form.addRow(tr("Buttons held:"), self._pad_buttons_live)
        dev_pad = shared_pad()
        dev_pad.raw.connect(self._show_pad_raw)
        dev_pad.button.connect(self._show_pad_button)
        self.finished.connect(self._drop_gamepad_monitor)

        self._pad_reset = QPushButton(tr("Reset to defaults"))
        form.addRow("", self._pad_reset)
        self._pad_reset.clicked.connect(self._reset_gamepad_settings)
        tabs.addTab(_ScrollingPage(gamepad), tr("Gamepad"))
        # ---- Gamepad settings UI END ----------------------------------------

        # ---- Import ---------------------------------------------------------
        imp = QWidget()
        form = QFormLayout(imp)
        self._obj_unit = QComboBox()
        for key, label in _OBJ_UNITS:
            self._obj_unit.addItem(tr(label), key)
        self._obj_unit.setCurrentIndex(max(0, self._obj_unit.findData(
            str(st.value("import/obj_unit", "m") or "m"))))
        form.addRow(tr("Suggested unit for OBJ:"), self._obj_unit)

        self._dxf_unit = QComboBox()
        for key, label in _DXF_UNITS:
            self._dxf_unit.addItem(tr(label), key)
        self._dxf_unit.setCurrentIndex(max(0, self._dxf_unit.findData(
            str(st.value("import/dxf_unit", "mm") or "mm"))))
        form.addRow(tr("Suggested unit for DXF/DWG:"), self._dxf_unit)

        self._coord = QComboBox()
        self._coord.addItem(tr("Geographic (lat/lon)"), "geo")
        self._coord.addItem(tr("UTM WGS84"), "utm")
        self._coord.setCurrentIndex(max(0, self._coord.findData(
            str(st.value("georef/coord_mode", "geo") or "geo"))))
        form.addRow(tr("Coordinate entry:"), self._coord)
        tabs.addTab(_ScrollingPage(imp), tr("Import"))

        # ---- AI Assistant ---------------------------------------------------
        ia = QWidget()
        form = QFormLayout(ia)
        self._provider = QComboBox()
        self._provider.addItem(tr("Auto (by key prefix)"), "auto")
        try:
            from core import ai
            for prov in ai.PROVIDERS:
                self._provider.addItem(ai.PROVIDER_INFO[prov][0], prov)
        except Exception:           # noqa: BLE001 — the tab, not the dialog
            pass
        self._provider.setCurrentIndex(max(0, self._provider.findData(
            str(st.value("ia/proveedor", "auto") or "auto"))))
        form.addRow(tr("Provider:"), self._provider)

        self._api_key = QLineEdit(str(st.value("ia/api_key", "") or ""))
        self._api_key.setEchoMode(QLineEdit.Password)
        self._api_key.setPlaceholderText(tr("empty = local AI (Ollama, LM Studio)"))
        form.addRow(tr("API key:"), self._api_key)
        # The same note as the AI tab: a key the environment lends (#998).
        self._key_env = QLabel("")
        self._key_env.setWordWrap(True)
        form.addRow("", self._key_env)
        self._provider.currentIndexChanged.connect(self._refresh_key_env)
        self._api_key.textChanged.connect(self._refresh_key_env)
        self._refresh_key_env()

        self._model = QLineEdit(str(st.value("ia/modelo", "") or ""))
        self._model.setPlaceholderText(tr("model (default per provider)"))
        form.addRow(tr("Model:"), self._model)

        self._ollama = QLineEdit(str(st.value("ia/ollama_url",
                                              "http://localhost:11434") or ""))
        form.addRow(tr("Local AI URL:"), self._ollama)

        self._shots = QCheckBox(tr("Send viewport screenshots to the model"))
        self._shots.setChecked(str(st.value("ia/capturas", "1")) != "0")
        form.addRow("", self._shots)
        tabs.addTab(_ScrollingPage(ia), tr("AI Assistant"))

        # ---- Units (of THIS document) ---------------------------------------
        # Issue #33 (@pacaeiro): «when doing architecture I work in meters
        # and with mechanical pieces all the work is in millimeters». The
        # unit a bare number is typed in and every readout shows. It is a
        # property of the document (it travels in the .igz), shown here
        # because this is where people look for it (Marco, 2026-09-21).
        from core import units as _units
        from views.units_panel import UnitsPanel
        scene = getattr(getattr(self._window, "viewport", None), "scene", None)
        current = _units.model_units_of(scene)
        # The units panel (profile, length, area, volume, angle, decimal
        # separator, preview): everything a readout is shown with. Its rows
        # and the ones below share one form, like the other pages.
        self._units_panel = UnitsPanel(current)
        self._initial_units = self._units_panel.settings()
        form = self._units_panel.form
        # Issue #121: the choice used to live only in the open document, so
        # every new file went back to metres.
        self._units_for_new = QCheckBox(tr("Also use for new documents"))
        self._units_for_new.setChecked(
            str(st.value(_UNITS_FOR_NEW_KEY, "1")).lower() not in ("0", "false"))
        self._units_for_new_explicit = False
        self._units_for_new.toggled.connect(self._units_for_new_toggled)
        form.addRow("", self._units_for_new)
        from views.units_start_dialog import ask_at_start
        self._units_at_start = QCheckBox(tr("Ask which units to use at startup"))
        self._units_at_start.setChecked(ask_at_start())
        form.addRow("", self._units_at_start)
        note = QLabel(tr(
            "These are the units of the document you have open — they are "
            "saved with it. A number typed without a unit is in this unit "
            "(«2» is 2 mm in a millimetre document; «2m» is always 2 m), and "
            "every length and area on screen is shown in it. The dimension "
            "style follows it; its own panel can still set it apart."))
        note.setWordWrap(True)
        from views.theme import style as theme_style
        theme_style(note, "color:{muted}; font-size:11px;")
        form.addRow("", note)
        un = QWidget()
        page = QVBoxLayout(un)
        page.addWidget(self._units_panel)
        page.addStretch(1)
        self._units_page = _ScrollingPage(un)
        tabs.addTab(self._units_page, tr("Units"))

        # ---- Keyboard shortcuts (issue #138) -------------------------------
        # (Not wrapped: its list already scrolls on its own.)
        from views.shortcuts import ShortcutsPanel
        self._shortcuts = ShortcutsPanel(self._window)
        tabs.addTab(self._shortcuts, tr("Keyboard shortcuts"))
        self._tabs = tabs

        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Apply
                                   | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        # Apply: the changes take effect and the dialog stays open.
        self._apply_btn = buttons.button(QDialogButtonBox.Apply)
        self._apply_btn.setText(tr("Apply"))
        self._apply_btn.setAutoDefault(False)
        self._apply_btn.setToolTip(tr(
            "Apply the changes and keep Preferences open, to try several "
            "options one after another."))
        self._apply_btn.clicked.connect(self.apply)
        # Back to how IngeTrazo comes: only the controls change, so OK
        # saves it and Cancel still touches nothing.
        self._defaults_btn = buttons.addButton(tr("Restore defaults"),
                                               QDialogButtonBox.ResetRole)
        # Never the default button: focused after a click it would take
        # the highlight from OK, and Enter would restore again.
        self._defaults_btn.setAutoDefault(False)
        self._defaults_btn.setToolTip(tr(_DEFAULTS_NOTE))
        self._defaults_btn.clicked.connect(self._ask_restore_defaults)
        layout.addWidget(buttons)
        self._buttons = buttons
        screen = ((window.screen() if window is not None else None)
                  or QGuiApplication.primaryScreen())
        if screen is not None:
            self.fit_to(screen.availableGeometry())

    def fit_to(self, available: QRect) -> None:
        """Open no bigger than ``available`` (the screen's free area), so
        OK and Cancel stay reachable on a short laptop screen (#1336):
        the pages scroll instead. With room to spare it opens at its
        natural size, as before."""
        self.layout().activate()
        hint = self.sizeHint()
        self.resize(min(hint.width(), max(available.width(), 1)),
                    min(hint.height(),
                        max(available.height() - _FRAME_ALLOWANCE, 1)))

    def _refresh_key_env(self, *_args) -> None:
        try:
            from plugins.ai_assistant import env_key_note, key_placeholder
            self._api_key.setPlaceholderText(
                key_placeholder(self._provider.currentData()))
            note = env_key_note(self._provider.currentData(),
                                self._api_key.text().strip())
        except Exception:           # noqa: BLE001 — a note, not the dialog
            note = ""
        self._key_env.setText(note)
        self._key_env.setVisible(bool(note))

    def _drop_ndof_monitor(self, _result=0) -> None:
        from views.ndof_input import shared_input
        dev = shared_input()
        for sig, slot in ((dev.raw, self._show_ndof_raw),
                          (dev.motion, self._show_ndof_read)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _show_ndof_raw(self, values) -> None:
        names = ("X", "Y", "Z", "RX", "RY", "RZ")
        self._ndof_raw.setText(tr("Device:") + "  " + "  ".join(
            f"{n} {v:+5d}" for n, v in zip(names, values)))

    def _show_ndof_read(self, sample, _dt) -> None:
        self._ndof_read.setText(tr(
            "IngeTrazo: right {r:+.2f}  up {u:+.2f}  forward {f:+.2f}  "
            "tilt {t:+.2f}  twist {s:+.2f}", r=sample.right, u=sample.up,
            f=sample.forward, t=sample.tilt, s=sample.spin))
    # ---- Gamepad utilities START -----------------------------------------
    def _drop_gamepad_monitor(self, _result=0) -> None:
        from views.gamepad_input import shared_input
        dev = shared_input()
        for sig, slot in ((dev.raw, self._show_pad_raw),
                          (dev.button, self._show_pad_button)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _show_pad_raw(self, values) -> None:
        names = ("LX", "LY", "RX", "RY", "LT", "RT")
        self._pad_raw.setText("  ".join(
            f"{n} {v:+.2f}" for n, v in zip(names, values)))

    def _show_pad_button(self, name: str, down: bool) -> None:
        """Light up the canonical button the pad is holding — the D-pad
        included, so a mapping can be checked without guessing."""
        held = getattr(self, "_pad_held", set())
        if down:
            held.add(name)
        else:
            held.discard(name)
        self._pad_held = held
        labels = [self._pad_button_text[n]
                  for n in getattr(self, "_pad_buttons", {})
                  if n in held]
        self._pad_buttons_live.setText(" + ".join(labels) if labels
                                       else tr("None"))

    def _reset_gamepad_settings(self) -> None:
        """The factory mapping, speeds and step sizes — not saved until OK."""
        from core.gamepad import (DEFAULT_BUTTON_ACTIONS,
                                  DEFAULT_INVERSION, DEFAULT_MAPPING,
                                  DEFAULT_ORBIT_STEP_DEG, DEFAULT_PAN_STEP,
                                  DEFAULT_ZOOM_STEP)
        self._pad_on.setChecked(True)
        self._pad_backend.setCurrentIndex(
            max(0, self._pad_backend.findData("auto")))
        self._pad_speed.setValue(100)
        self._pad_dead.setValue(12)
        self._pad_pan.setValue(int(round(DEFAULT_PAN_STEP * 100)))
        self._pad_orbit.setValue(int(round(DEFAULT_ORBIT_STEP_DEG)))
        self._pad_zoom.setValue(float(DEFAULT_ZOOM_STEP))
        for axis, (action, invert, speed) in self._pad_axes.items():
            action.setCurrentIndex(max(0, action.findData(
                DEFAULT_MAPPING.get(axis, "disabled"))))
            invert.setChecked(DEFAULT_INVERSION.get(axis, False))
            speed.setValue(100)
        for name, action in self._pad_buttons.items():
            action.setCurrentIndex(max(0, action.findData(
                DEFAULT_BUTTON_ACTIONS.get(name, "none"))))
    # ---- Gamepad utilities END -------------------------------------------

    def show_units_page(self) -> None:
        """Open on the Units page (Window ▸ Units…, Ctrl+U)."""
        self._tabs.setCurrentWidget(self._units_page)

    def show_shortcut_of(self, action) -> None:
        """Open on the Keyboard shortcuts page with ``action`` picked."""
        self._tabs.setCurrentWidget(self._shortcuts)
        self._shortcuts.pick(action)

    def _ndof_profile_from_ui(self):
        from core.ndof import NdofSettings
        from core.ndof_profiles import profile_from_dict, profile_to_dict
        nd = NdofSettings(mapping_preset="custom")
        nd.sensitivity = self._ndof_speed.value() / 100.0
        for axis, (action, invert, speed) in self._ndof_axes.items():
            nd.axis_mapping[axis] = action.currentData()
            nd.axis_inversion[axis] = invert.isChecked()
            nd.axis_sensitivity[axis] = speed.value() / 100.0
        return profile_from_dict(profile_to_dict(nd))

    @staticmethod
    def _read_named_ndof_profiles():
        import json
        from core.ndof_profiles import profile_from_dict
        raw = QSettings().value("ndof/named_profiles", "{}")
        try:
            parsed = json.loads(str(raw))
            if not isinstance(parsed, dict):
                return {}
            return {name: profile_from_dict(data) for name, data in parsed.items()
                    if isinstance(name, str) and 0 < len(name) <= 80}
        except (ValueError, TypeError):
            return {}

    def _add_ndof_named_profile(self, name, profile):
        self._ndof_named[name] = profile
        key = "named:" + name
        index = self._ndof_preset.findData(key)
        if index < 0:
            self._ndof_preset.addItem(name, key)
            index = self._ndof_preset.findData(key)
        self._ndof_preset.setCurrentIndex(index)

    def _load_ndof_profile(self):
        from pathlib import Path
        from core.ndof_profiles import load_profile
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Load SpaceMouse profile"), "", "JSON (*.json)")
        if not path:
            return
        try:
            profile = load_profile(path)
        except (OSError, ValueError, UnicodeError) as exc:
            QMessageBox.warning(self, tr("Invalid SpaceMouse profile"), str(exc))
            return
        name = Path(path).stem
        if name in ("Original", "FreeCAD-style", "Custom"):
            name += " (imported)"
        self._add_ndof_named_profile(name, profile)

    def _save_ndof_profile(self):
        name, ok = QInputDialog.getText(
            self, tr("Save SpaceMouse profile"), tr("Profile name:"))
        if not ok:
            return
        name = name.strip()
        if not name or len(name) > 80 or name in ("Original", "FreeCAD-style", "Custom"):
            QMessageBox.warning(self, tr("Invalid profile name"),
                                tr("Choose a different name (1–80 characters)."))
            return
        if name in self._ndof_named and QMessageBox.question(
                self, tr("Replace profile?"),
                tr("Replace the existing profile '{name}'?", name=name)) != QMessageBox.Yes:
            return
        self._add_ndof_named_profile(name, self._ndof_profile_from_ui())

    def _reset_ndof_profile(self):
        self._ndof_preset.setCurrentIndex(self._ndof_preset.findData("original"))
        self._ndof_lock.setChecked(False)
        # Explicitly reload even when Original is already selected.
        if self._ndof_preset.currentData() == "original":
            from core.ndof import DEFAULT_MAPPING
            self._ndof_loading = True
            self._ndof_speed.setValue(100)
            for axis, (action, invert, speed) in self._ndof_axes.items():
                action.setCurrentIndex(action.findData(DEFAULT_MAPPING[axis]))
                invert.setChecked(False)
                speed.setValue(100)
            self._ndof_loading = False

    # ---- Apply --------------------------------------------------------------
    # ---- Scale figure of new documents (#655) ----------------------------

    def _build_figure_rows(self, form, st) -> None:
        """Which person stands in a new document: one of the bundled cutouts
        or the user's own picture (a PNG on a transparent background, and
        the height that person stands)."""
        from core import scale_figure as sf
        self._figure = QComboBox()
        for p in sf.people():
            icon = QIcon(str(sf.people_dir() / f"{p['key']}.png"))
            self._figure.addItem(
                icon, f"{tr(p['name'])} ({float(p['height']):.2f} m)",
                p["key"])
        self._figure.addItem(tr("My own picture…"), sf.CUSTOM)
        pick = str(st.value(sf.KEY_PICK, sf.DEFAULT_PICK) or sf.DEFAULT_PICK)
        self._figure.setCurrentIndex(max(0, self._figure.findData(pick)))
        form.addRow(tr("Scale figure:"), self._figure)

        # The user's own picture: what is stored, a new file only once OK
        # copies it into the data folder (Cancel leaves nothing behind).
        image = str(st.value(sf.KEY_IMAGE, "") or "")
        self._figure_image = image if Path(image).is_file() else ""
        self._figure_source = ""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        self._figure_pick_btn = QPushButton(tr("Choose picture…"))
        self._figure_pick_btn.clicked.connect(self._choose_figure_picture)
        self._figure_height = QDoubleSpinBox()
        self._figure_height.setRange(sf.MIN_HEIGHT, sf.MAX_HEIGHT)
        self._figure_height.setDecimals(2)
        self._figure_height.setSingleStep(0.01)
        self._figure_height.setSuffix(" m")
        self._figure_height.setToolTip(tr("The height this person stands"))
        try:
            self._figure_height.setValue(float(st.value(sf.KEY_HEIGHT, 1.70)))
        except (TypeError, ValueError):
            self._figure_height.setValue(1.70)
        self._figure_name = QLineEdit(str(st.value(sf.KEY_NAME, "") or ""))
        self._figure_name.setPlaceholderText(tr("Name"))
        lay.addWidget(self._figure_pick_btn)
        lay.addWidget(self._figure_height)
        lay.addWidget(self._figure_name, 1)
        self._figure_custom_row = row
        form.addRow("", row)
        self._figure_file_label = QLabel()
        self._figure_file_label.setWordWrap(True)
        form.addRow("", self._figure_file_label)

        self._figure.currentIndexChanged.connect(self._on_figure_pick)
        self._scale_figure.toggled.connect(self._sync_figure_rows)
        self._figure_last = self._figure.currentIndex()
        self._sync_figure_rows()

    def _build_radial_rows(self, form, st) -> None:
        """The radial menu (#299): off by default, and its eight tools in
        a compass, each box where its sector shows round the pointer."""
        from PySide6.QtWidgets import QGridLayout
        from views import radial_menu as rm
        self._radial_on = QCheckBox(tr(
            "Radial menu: hold a key over the 3D view to pick a tool"))
        self._radial_on.setToolTip(tr(
            "Hold the key (V, unless you give «Radial Menu (hold)» another "
            "one in Keyboard shortcuts) with the pointer over the 3D view: "
            "eight tools show round it, always in the same places. Move "
            "toward one and let go of the key, or click it. Esc closes it."))
        self._radial_on.setChecked(rm.is_enabled(st))
        form.addRow("", self._radial_on)
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        choices = rm.tool_choices(self._window)
        # N, NE, E, SE, S, SW, W, NW: clockwise from the top, as drawn.
        cells = ((0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0),
                 (0, 0))
        self._radial_tools = []
        for (row, col), key in zip(cells, rm.saved_tools(st)):
            combo = QComboBox()
            combo.addItem(tr("(empty)"), "")
            for ckey, label, icon in choices:
                combo.addItem(icon, label, ckey)
            combo.setCurrentIndex(max(0, combo.findData(key)))
            grid.addWidget(combo, row, col)
            self._radial_tools.append(combo)
        form.addRow(tr("Radial menu tools:"), box)
        self._radial_box = box
        self._radial_on.toggled.connect(box.setEnabled)
        box.setEnabled(self._radial_on.isChecked())

    def _figure_is_custom(self) -> bool:
        from core import scale_figure as sf
        return self._figure.currentData() == sf.CUSTOM

    def _sync_figure_rows(self) -> None:
        on = self._scale_figure.isChecked()
        custom = self._figure_is_custom()
        self._figure.setEnabled(on)
        self._figure_custom_row.setVisible(custom)
        self._figure_custom_row.setEnabled(on)
        shown = self._figure_source or self._figure_image
        self._figure_file_label.setVisible(custom and bool(shown))
        if shown:
            self._figure_file_label.setText(
                "<small>" + Path(shown).name + "</small>")

    def _on_figure_pick(self, _index: int) -> None:
        # «My own picture…» with none chosen yet asks for one at once; a
        # cancelled dialog goes back to the person shown before.
        if (self._figure_is_custom() and not self._figure_image
                and not self._figure_source
                and not self._choose_figure_picture()):
            self._figure.blockSignals(True)
            self._figure.setCurrentIndex(self._figure_last)
            self._figure.blockSignals(False)
        self._figure_last = self._figure.currentIndex()
        self._sync_figure_rows()

    def _choose_figure_picture(self) -> bool:
        from views.filedialogs import file_dialogs as fd
        path, _ = fd.getOpenFileName(
            self, tr("Choose the picture of your scale figure"), "",
            tr("Images") + " (*.png *.webp);;" + tr("All files") + " (*)")
        if not path:
            return False
        from PySide6.QtGui import QImage
        img = QImage(path)
        if img.isNull() or img.height() == 0:
            QMessageBox.warning(self, tr("Scale figure"),
                                tr("That file is not a picture IngeTrazo can read."))
            return False
        if not img.hasAlphaChannel():
            QMessageBox.information(
                self, tr("Scale figure"),
                tr("This picture has no transparent background, so it will "
                   "show as a rectangle. A PNG cut out around the person "
                   "looks best."))
        self._figure_source = path
        if not self._figure_name.text().strip():
            self._figure_name.setText(Path(path).stem.replace("_", " "))
        self._sync_figure_rows()
        return True

    def _save_figure(self, st) -> None:
        from core import scale_figure as sf
        pick = self._figure.currentData()
        if pick == sf.CUSTOM and self._figure_source:
            try:
                self._figure_image = str(sf.store_picture(self._figure_source))
            except (OSError, ValueError):
                QMessageBox.warning(
                    self, tr("Scale figure"),
                    tr("The picture could not be copied; the previous "
                       "figure is kept."))
                return
        if pick == sf.CUSTOM and not self._figure_image:
            return
        st.setValue(sf.KEY_PICK, pick)
        if pick == sf.CUSTOM:
            st.setValue(sf.KEY_IMAGE, self._figure_image)
            st.setValue(sf.KEY_HEIGHT, round(self._figure_height.value(), 3))
            st.setValue(sf.KEY_NAME, self._figure_name.text().strip())

    def _units_for_new_toggled(self, _checked: bool) -> None:
        self._units_for_new_explicit = True

    def _sync_rest_fade_controls(self, _value=None) -> None:
        """Keep the percentage legible and disable it outside Fade mode."""
        self._rest_fade_value.setText(f"{self._rest_fade.value()} %")
        self._rest_fade.setEnabled(self._rest.currentData() == "fade")

    def _viewports(self) -> list:
        """Every project's viewport (one per tab, #1066): a view setting
        reaches the tabs in the back too."""
        every = getattr(self._window, "all_viewports", None)
        if callable(every):
            return every()
        return [self._window.viewport]

    # ---- Restore defaults -------------------------------------------------

    def _ask_restore_defaults(self) -> None:
        answer = QMessageBox.question(
            self, tr("Restore defaults"), tr(_DEFAULTS_NOTE),
            QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer == QMessageBox.Ok:
            self.restore_defaults()

    def restore_defaults(self) -> None:
        """Set every control to the value a fresh profile gets. Left alone:
        the language (it has its own menu), the AI Assistant (a key and a
        model are an account, not a taste), the keyboard shortcuts (their
        page resets them) and the units, which belong to the document."""
        from core import scale_figure as sf
        from core.ndof import NdofSettings
        from core.platform_choice import AUTO
        from tools.walkthrough import DEFAULT_LOOK_SENSITIVITY
        from views.icons import default_toolbar_icon_px
        from views.theme import DARK, ORANGE

        def pick(combo, data):
            combo.setCurrentIndex(max(0, combo.findData(data)))

        pick(self._theme, DARK)
        pick(self._accent, ORANGE)
        from views.theme import AUTO_ICON_INK
        pick(self._icon_ink, AUTO_ICON_INK)
        pick(self._rest, "fade")
        from views.viewport import EDIT_REST_FADE
        self._rest_fade.setValue(round(EDIT_REST_FADE * 100))
        self._autosave.setChecked(True)
        self._autosave_min.setValue(5)
        self._backup.setChecked(True)
        self._thumbnail.setChecked(True)
        self._undo_steps.setValue(200)
        self._ask_section.setChecked(True)
        self._hover_picture.setChecked(True)
        self._check_updates.setChecked(True)
        self._scale_figure.setChecked(True)
        pick(self._figure, sf.DEFAULT_PICK)
        pick(self._default_template, "")
        self._templates_at_start.setChecked(True)
        self._invert.setChecked(False)
        self._invert_orbit.setChecked(False)
        self._free_orbit.setChecked(False)
        self._look_sens.setValue(DEFAULT_LOOK_SENSITIVITY)
        pick(self._cursor_style, "tool")
        from views import radial_menu as rm
        self._radial_on.setChecked(False)
        for combo, key in zip(self._radial_tools, rm.DEFAULT_TOOLS):
            pick(combo, key)
        pick(self._msaa, 4)
        self._soft_shadows.setChecked(False)
        pick(self._soft_level, 2)
        pick(self._icon_px, default_toolbar_icon_px())
        pick(self._ext_menus, "auto")
        pick(self._platform, AUTO)
        if self._rust.isEnabled():
            self._rust.setChecked(_native.DEFAULT == "1")

        # The 3D Mouse page has its own reset (Original mapping, every axis
        # at 100 %, nothing inverted); the saved named profiles stay.
        nd = NdofSettings()
        self._ndof_on.setChecked(nd.enabled)
        self._reset_ndof_profile()
        self._ndof_lock.setChecked(nd.lock_rotation)

        # ---- Reset the gamepad page with the rest of the dialog -------------
        if hasattr(self, "_pad_on"):
            self._reset_gamepad_settings()
        # -------------------------------------------------------------------
        pick(self._obj_unit, "m")
        pick(self._dxf_unit, "mm")
        pick(self._coord, "geo")

        # Quietly: an explicit tick would copy this document's units over
        # the ones new documents start with.
        self._units_for_new.blockSignals(True)
        self._units_for_new.setChecked(True)
        self._units_for_new.blockSignals(False)
        self._units_at_start.setChecked(True)

    def accept(self) -> None:  # noqa: D102 — QDialog override
        self.apply()
        super().accept()

    def apply(self) -> None:
        """Save and apply every page as it stands, leaving the dialog
        open: Apply tries one choice after another (an icon colour, a
        theme, a size) without closing Preferences each time. OK is Apply
        and close; Cancel after an Apply keeps what was applied."""
        st = QSettings()

        # Units of the open document (issue #33).
        from core import units as _units
        scene = getattr(getattr(self._window, "viewport", None), "scene", None)
        chosen = self._units_panel.settings()
        if scene is not None and chosen != _units.model_units_of(scene):
            _units.apply_units(scene, chosen)
            scene.version += 1
            notify = getattr(self._window.viewport, "notify_scene_changed", None)
            if callable(notify):
                notify()
            else:
                self._window.viewport.update()
        for_new = self._units_for_new.isChecked()
        # The checkbox is a remembered preference, independent of the model.
        # An unrelated edit must not copy this model's units over a newer
        # default chosen in another window. Explicit opt-in copies them too.
        if chosen != self._initial_units or self._units_for_new_explicit:
            st.setValue(_UNITS_FOR_NEW_KEY, "1" if for_new else "0")
            if for_new:
                _units.remember_new_document_units(chosen)
        from views.units_start_dialog import set_ask_at_start
        set_ask_at_start(self._units_at_start.isChecked())

        # Language: same contract as the menu (persists; applies on restart).
        # Reverting a still-pending change back to the running language just
        # rewrites the stored value — no restart note for a no-op (nor for
        # "Same as the system" when the system's is the running language).
        code = self._lang.currentData()
        saved = str(st.value("language") or SYSTEM_LANGUAGE)
        if code != saved:
            st.setValue("language", code)
            lang = resolve_language(code)
            if lang != current_language():
                from core.i18n import set_language
                set_language(lang)
                QMessageBox.information(
                    self, tr("Language changed"),
                    tr("Restart IngeTrazo to apply the new language."))

        # Theme: applies at once (a no-op re-apply is cheap).
        from views.theme import apply_theme, save_theme, saved_theme
        theme = self._theme.currentData()
        if theme != saved_theme():
            save_theme(theme)
            from PySide6.QtWidgets import QApplication
            apply_theme(QApplication.instance(), theme)

        from views.theme import apply_accent, save_accent, saved_accent
        accent = self._accent.currentData()
        from views.theme import save_icon_ink, saved_icon_ink
        icon_ink = self._icon_ink.currentData()
        ink_changed = icon_ink != saved_icon_ink()
        if ink_changed:
            save_icon_ink(icon_ink)
        if accent != saved_accent() or ink_changed:
            if accent != saved_accent():
                save_accent(accent)
            from PySide6.QtWidgets import QApplication
            # The same repaint as the accent: every drawn icon again.
            apply_accent(QApplication.instance())

        # Rest-of-model mode: through the viewport (it persists the setting),
        # then the Camera menu checkmark follows.
        # Every project's viewport, so a tab in the back follows too (#1066).
        fade = self._rest_fade.value() / 100.0
        mode = self._rest.currentData()
        mode_changed = mode != self._window.viewport.edit_rest_mode
        for v in self._viewports():
            set_fade = getattr(v, "set_edit_rest_fade", None)
            if callable(set_fade):
                set_fade(fade)
            if mode != v.edit_rest_mode:
                v.set_edit_rest_mode(mode)
        if mode_changed:
            act = getattr(self._window, "_rest_actions", {}).get(mode)
            if act is not None:
                act.setChecked(True)

        _gs.set_value("autosave", "1" if self._autosave.isChecked() else "0",
                      st)
        _gs.set_value("autosave_min", self._autosave_min.value(), st)
        _gs.set_value("backup", "1" if self._backup.isChecked() else "0", st)
        _gs.set_value("save_thumbnail",
                      "1" if self._thumbnail.isChecked() else "0", st)
        _gs.set_value("save_format", self._save_format.currentData(), st)
        st.setValue("section/ask_name",
                    "1" if self._ask_section.isChecked() else "0")
        st.setValue("tabs/hover_picture",
                    "1" if self._hover_picture.isChecked() else "0")
        from core.update_check import KEY_AUTO
        st.setValue(KEY_AUTO, "1" if self._check_updates.isChecked() else "0")
        st.setValue("new_document/scale_figure",
                    "1" if self._scale_figure.isChecked() else "0")
        self._save_figure(st)
        from core import templates as _templates
        _templates.set_default(self._default_template.currentData(), st)
        _templates.set_show_at_start(self._templates_at_start.isChecked(), st)
        _gs.set_value("undo_steps", int(self._undo_steps.value()), st)
        history = getattr(getattr(self._window, "viewport", None), "history", None)
        if history is not None:
            history.max_steps = int(self._undo_steps.value())
        _gs.set_value("platform", self._platform.currentData(), st)
        rust = "1" if self._rust.isChecked() else "0"
        if self._rust.isEnabled() and rust != str(
                _gs.value(_native.SETTING, _native.DEFAULT, st)):
            _gs.set_value(_native.SETTING, rust, st)
            _native.chosen_by_user(st)
            QMessageBox.information(
                self, tr("Rust engine"),
                tr("Restart IngeTrazo to switch the engine."))
        setup = getattr(self._window, "_setup_autosave", None)
        if callable(setup):
            setup()                     # re-arm the timer with the new pace

        from core.ndof import NdofSettings
        from views.ndof_input import save_settings
        nd = NdofSettings(enabled=self._ndof_on.isChecked(),
                          sensitivity=self._ndof_speed.value() / 100.0,
                          lock_rotation=self._ndof_lock.isChecked())
        selected = self._ndof_preset.currentData()
        # Named presets are materialised into Custom at runtime. Their name
        # is stored separately so the dropdown restores on the next launch.
        nd.mapping_preset = selected if selected in ("original", "freecad") else "custom"
        # Original's legacy inversion is migrated into the new per-axis
        # representation. Old QSettings inversion keys are cleared on save.
        if selected == "original":
            nd.mapping_preset = "custom"
        for axis, (action, invert, speed) in self._ndof_axes.items():
            nd.axis_mapping[axis] = action.currentData()
            nd.axis_inversion[axis] = invert.isChecked()
            nd.axis_sensitivity[axis] = speed.value() / 100.0
        from core.ndof_profiles import profile_to_dict
        import json
        st.setValue("ndof/named_profiles", json.dumps({
            name: profile_to_dict(profile)
            for name, profile in self._ndof_named.items()}))
        st.setValue("ndof/selected_profile", selected[6:]
                    if isinstance(selected, str) and selected.startswith("named:")
                    else "")
        save_settings(nd)                # every window reads it live
        # ---- Save the gamepad preferences -----------------------------------
        from core.gamepad import GamepadSettings
        from views.gamepad_input import save_settings as save_pad_settings
        pad = GamepadSettings(enabled=self._pad_on.isChecked(),
                              backend=self._pad_backend.currentData(),
                              sensitivity=self._pad_speed.value() / 100.0,
                              deadzone=self._pad_dead.value() / 100.0,
                              pan_step=self._pad_pan.value() / 100.0,
                              orbit_step_deg=float(self._pad_orbit.value()),
                              zoom_step=float(self._pad_zoom.value()))
        for axis, (action, invert, speed) in self._pad_axes.items():
            pad.axis_mapping[axis] = action.currentData()
            pad.axis_inversion[axis] = invert.isChecked()
            pad.axis_sensitivity[axis] = speed.value() / 100.0
        for name, action in self._pad_buttons.items():
            pad.button_actions[name] = action.currentData()
        save_pad_settings(pad)           # every window reads it live
        # -------------------------------------------------------------------

        st.setValue("nav/invert_wheel",
                    "1" if self._invert.isChecked() else "0")
        viewports = self._viewports()
        for v in viewports:
            v._invert_wheel = self._invert.isChecked()
        _gs.set_value("cursor_style", self._cursor_style.currentData(), st)
        from views import radial_menu as rm
        rm.save(self._radial_on.isChecked(),
                [c.currentData() for c in self._radial_tools], st)
        rm.sync(self._window, st)
        reapply = getattr(self._window.viewport, "_apply_tool_cursor", None)
        if callable(reapply):
            reapply()                  # the active tool's pointer at once

        st.setValue("nav/invert_orbit_y",
                    "1" if self._invert_orbit.isChecked() else "0")
        for v in viewports:
            v._invert_orbit_y = self._invert_orbit.isChecked()

        st.setValue("nav/free_orbit",
                    "1" if self._free_orbit.isChecked() else "0")
        for v in viewports:
            v._free_orbit = self._free_orbit.isChecked()

        st.setValue("nav/middle_drag_pans",
                    "1" if self._middle_pans.isChecked() else "0")
        self._window.viewport._middle_drag_pans = self._middle_pans.isChecked()

        # First Person reads it on every look move: nothing to push.
        st.setValue("walk/look_sensitivity", int(self._look_sens.value()))

        msaa = self._msaa.currentData()
        st.setValue("display/msaa", msaa)
        for vp in viewports:
            if getattr(vp, "_msaa", None) != msaa:
                vp._msaa = msaa
                # Void the FBO size so the next paint rebuilds it at the new
                # sample count (the rebuild happens with the context current).
                vp._fbo_size = None
                update = getattr(vp, "update", None)
                if callable(update):
                    update()

        # The same switch as the Shadows dropdown's (#1587), which follows.
        from views.viewport._support import set_soft_shadows
        set_soft_shadows(viewports, self._soft_shadows.isChecked(),
                         int(self._soft_level.currentData()), st)
        refresh_soft = getattr(getattr(self._window, "shadows_panel", None),
                               "refresh_soft_shadows", None)
        if callable(refresh_soft):
            refresh_soft()

        px = int(self._icon_px.currentData())
        from views.icons import toolbar_icon_px
        if px != toolbar_icon_px():
            apply_px = getattr(self._window, "set_toolbar_icon_size", None)
            if callable(apply_px):
                apply_px(px)             # persists and resizes every toolbar
            else:
                from views.icons import save_toolbar_icon_px
                save_toolbar_icon_px(px)

        _gs.set_value("ext_menus", self._ext_menus.currentData(), st)

        st.setValue("import/obj_unit", self._obj_unit.currentData())
        st.setValue("import/dxf_unit", self._dxf_unit.currentData())
        st.setValue("georef/coord_mode", self._coord.currentData())

        st.setValue("ia/proveedor", self._provider.currentData())
        st.setValue("ia/api_key", self._api_key.text())
        st.setValue("ia/modelo", self._model.text().strip())
        st.setValue("ia/ollama_url", self._ollama.text().strip())
        st.setValue("ia/capturas", "1" if self._shots.isChecked() else "0")
        st.sync()
        panel = getattr(self._window, "_ai_assistant", None)
        if panel is not None:          # the AI tab lives on: show the change
            panel._load_settings()
        # What is applied is the new starting point: a second Apply (or
        # OK) compares with it, and does not redo the units.
        self._initial_units = chosen
        self._units_for_new_explicit = False
