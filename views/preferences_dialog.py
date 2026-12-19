# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Window ▸ Preferences — the scattered QSettings, gathered in one window.

A list of categories on the left (Interface, Viewport, Navigation, Editing,
Units, Keyboard, Import & Export, Save & Load, AI Assistant, System) and
the chosen one on the right, in sections that fold away. A search box on
top filters every category at once.

Every change applies as it is made — written with a ``sync()`` flush (the
house crash-safety pattern) and pushed to the live window the same way the
old OK did: the theme, the icons, the viewports, the autosave timer… There
is no OK nor Cancel, only Close. A few things only take effect at the next
start (the language, the Rust engine, the graphics server): a note says so
next to them. Two things wait for Close: a new picture for the scale
figure (copied into the data folder once, not on every pick) and the text
boxes of the AI Assistant while they are being typed in.
"""
from __future__ import annotations

import sys

import unicodedata
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QRect, QSettings, QSize, Qt, Slot
from PySide6.QtGui import QFontDatabase, QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QInputDialog,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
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
    "Puts the settings of this window back to how IngeTrazo comes. The "
    "language, the AI Assistant, the keyboard shortcuts and the units of "
    "the open document stay as they are.")

class _GamepadStatusLabel(QLabel):
    """Track the gamepad's connection until Qt destroys the label (#1913)."""

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self._device = device
        self.refresh()
        device.status_changed.connect(self.refresh)

    @Slot()
    def refresh(self):
        name = self._device.backend_name
        shown = {"sdl": "SDL2 / pygame", "xinput": "XInput",
                 "linux": tr("Linux joystick")}.get(name, name)
        self.setText(tr("Gamepad connected ({name}).", name=shown) if name
                     else tr("No gamepad connected. The F710 must be on X "
                             "(or D with pygame installed); connection is "
                             "retried automatically."))


#: The Gamepad section zips these with ``core.gamepad``'s action tuples, so
#: the two lists must stay the same length (a test pins that). English:
#: they are translated where they are shown, in the language of the moment.
PAD_AXIS_LABELS = ("Orbit X", "Orbit Y", "Pan X", "Pan Y", "Zoom",
                   "Orbit Z", "Disabled")

PAD_BUTTON_ACTION_LABELS = (
    "Nothing", "Zoom Extents", "Top", "Bottom", "Front", "Back", "Left",
    "Right", "Isometric", "Perspective / Parallel", "Two-point perspective",
    "Zoom In", "Zoom Out", "Pan Left", "Pan Right", "Pan Up", "Pan Down",
    "Turn Left", "Turn Right", "Tilt Up", "Tilt Down",
    "Roll counterclockwise", "Roll clockwise")

PAD_STICK_LABELS = (
    "Left stick: horizontal (← / →)", "Left stick: vertical (↑ / ↓)",
    "Right stick: horizontal (← / →)", "Right stick: vertical (↑ / ↓)",
    "Left trigger (LT)", "Right trigger (RT)")

PAD_BUTTON_LABELS = (
    "D-pad up ↑", "D-pad down ↓", "D-pad left ←", "D-pad right →",
    "A", "B", "X", "Y", "LB", "RB", "Back button", "Start button",
    "Left stick click", "Right stick click")


#: The categories down the left, in their order: (key, English name, the
#: drawn icon shown beside it — None for a letter of its own).
CATEGORIES = (
    ("interface", "Interface", "styles"),
    ("viewport", "Viewport", "view_iso"),
    ("navigation", "Navigation", "orbit"),
    # A page of its own (Marco, 17-12): sticks, buttons and speeds are
    # many rows, and nobody looks for them under the mouse settings.
    ("gamepad", "Gamepad", "gamepad"),
    ("editing", "Editing", "pushpull"),
    ("units", "Units", "tape"),
    ("keyboard", "Keyboard", "keyboard"),
    ("import_export", "Import & Export", "file_import"),
    ("save_load", "Save & Load", "save"),
    ("ai", "AI Assistant", "panel_ai"),
    ("system", "System", "panel_options"),
)

#: Where the window's size is remembered between openings.
class _WrapCheckBox(QCheckBox):
    """A check box whose text goes onto more lines when the window is
    narrow. Qt's keeps its whole sentence on one line, and the longest
    («Radial menu: hold a key…») set how narrow a page could go: below
    that, a sideways scroll bar and the boxes beside it cut (Marco, 11-12).
    Same check box otherwise: text(), toggled, the whole width clicks."""

    #: How narrow it may go, in characters of its text.
    MIN_CHARS = 24

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Qt's is Minimum: never narrower than the whole sentence.
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Preferred)
        self.setSizePolicy(policy)

    def _gap(self) -> int:
        from PySide6.QtWidgets import QStyle
        st = self.style()
        return (st.pixelMetric(QStyle.PM_IndicatorWidth, None, self)
                + st.pixelMetric(QStyle.PM_CheckBoxLabelSpacing, None, self))

    def _text_height(self, width: int) -> int:
        box = QRect(0, 0, max(1, width - self._gap()), 100000)
        return self.fontMetrics().boundingRect(
            box, Qt.TextWordWrap | Qt.TextShowMnemonic, self.text()).height()

    def heightForWidth(self, width: int) -> int:  # noqa: D102
        return max(super().sizeHint().height(), self._text_height(width) + 4)

    # Not Qt's height-for-width: in the dialog's forms it squeezed the
    # rows under it and cut the wrapped line (Marco, 11-12). The box asks
    # for the height of its lines at the width it was given instead.
    def resizeEvent(self, event) -> None:  # noqa: D102
        super().resizeEvent(event)
        need = self.heightForWidth(self.width()) if self.text() else 0
        if need and need != self.minimumHeight():
            self.setMinimumHeight(need)

    def setText(self, text: str) -> None:  # noqa: D102 — a new language
        super().setText(text)
        self.setMinimumHeight(0)
        self.updateGeometry()

    def minimumSizeHint(self) -> QSize:  # noqa: D102
        base = super().minimumSizeHint()
        least = self._gap() + self.fontMetrics().averageCharWidth() \
            * self.MIN_CHARS
        return QSize(min(base.width(), least), base.height())

    def hitButton(self, pos) -> bool:  # noqa: D102 — the text clicks too
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # noqa: D102
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import (QStyle, QStyleOptionButton,
                                       QStylePainter)
        painter = QStylePainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text, opt.text = opt.text, ""
        # The indicator beside the first line, as on a one-line box.
        line = super().sizeHint().height()
        opt.rect = QRect(0, 0, self.width(), min(line, self.height()))
        painter.save()          # the style may clip to that one line
        painter.drawControl(QStyle.CE_CheckBox, opt)
        painter.restore()
        room = self.rect().adjusted(self._gap(), 0, 0, 0)
        flags = Qt.AlignLeft | Qt.TextWordWrap | Qt.TextShowMnemonic
        flags |= Qt.AlignVCenter if self._text_height(self.width()) \
            < line else Qt.AlignTop
        self.style().drawItemText(painter, room, int(flags), opt.palette,
                                  self.isEnabled(), text,
                                  QPalette.WindowText)


class _NarrowCombo(QComboBox):
    """A list box that shows its whole choice when there is room, and
    gives way when the window is narrow (the text is cut at the end) —
    Qt's is never narrower than its longest choice («Automatic (X11 on
    KDE Plasma …)»). The list itself still shows every name in full."""

    #: How narrow it may go, in characters.
    MIN_CHARS = 12

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Preferred)
        self.setSizePolicy(policy)

    def minimumSizeHint(self) -> QSize:  # noqa: D102
        base = super().minimumSizeHint()
        if self.sizeAdjustPolicy() != QComboBox.AdjustToContents and \
                self.sizeAdjustPolicy() != \
                QComboBox.AdjustToContentsOnFirstShow:
            return base
        least = self.fontMetrics().averageCharWidth() * self.MIN_CHARS \
            + self.iconSize().width() + 40
        return QSize(min(base.width(), least), base.height())


# Every check box and list box of the dialog gives way (the names keep the
# call sites).
QCheckBox = _WrapCheckBox  # noqa: F811
QComboBox = _NarrowCombo  # noqa: F811

_SIZE_KEY = "preferences/size"

#: The order the live sections apply in when everything is applied at once
#: (``apply``, Restore defaults): the order the old OK button kept.
_SECTION_ORDER = (
    "units", "language", "theme", "accent", "rest", "files", "flags",
    "new_document", "figure", "platform", "rust", "ndof", "gamepad", "nav",
    "cursor",
    "msaa", "soft_shadows", "icon_px", "ext_menus", "import", "ai")


def graphics_server_applies(platform: str | None = None) -> bool:
    """Whether choosing the display server means anything here: on Linux."""
    import sys
    return (platform or sys.platform).startswith("linux")


def fold_text(text: str) -> str:
    """``text`` for a search: no accents, no case («Interfaz» finds
    «interfaz», «edicion» finds «Edición»)."""
    plain = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in plain
                   if not unicodedata.combining(c)).casefold()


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

#: The size the window opens at on a screen with room for it: wide enough
#: for the longest rows, short enough to sit on a laptop screen.
_OPEN_SIZE = QSize(860, 640)


def _row_items(form: QFormLayout, row: int) -> list:
    return [it for it in (form.itemAt(row, QFormLayout.LabelRole),
                          form.itemAt(row, QFormLayout.FieldRole),
                          form.itemAt(row, QFormLayout.SpanningRole))
            if it is not None]


def _item_widgets(item) -> list:
    """The widgets an item of a form row holds, at its top level."""
    if item.widget() is not None:
        return [item.widget()]
    lay = item.layout()
    out = []
    if lay is not None:
        for i in range(lay.count()):
            out.extend(_item_widgets(lay.itemAt(i)))
    return out


def _row_text(form: QFormLayout, row: int) -> str:
    """What a search looks at in a row: its label, the text of its boxes
    and buttons and their tooltips (not the choices inside a list)."""
    parts = []
    for item in _row_items(form, row):
        for w in _item_widgets(item):
            for x in [w] + w.findChildren(QWidget):
                if isinstance(x, QLabel):
                    parts.append(x.text())
                elif isinstance(x, QAbstractButton):
                    parts.append(x.text())
                parts.append(x.toolTip())
    return fold_text(" ".join(p for p in parts if p))


class PreferencesDialog(QDialog):
    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self.setWindowTitle(tr("Preferences") + " — IngeTrazo")
        self.setMinimumWidth(440)
        st = QSettings()
        # While building, and inside a batch (Restore defaults, a 3D mouse
        # preset), a change only notes which section to apply.
        self._quiet = True
        self._batch = 0
        self._pending: set[str] = set()
        self._final = False             # Close: store a new figure picture
        self._search_hidden: set = set()
        self._live_widgets: list = []
        self._lang_at_open = current_language()
        self._rust_at_open = str(_gs.value(_native.SETTING, _native.DEFAULT,
                                           st)) == "1"

        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr("Search settings…"))
        self._search.setClearButtonEnabled(True)
        layout.addWidget(self._search)
        self._no_match = QLabel(tr("No setting matches this search."))
        self._no_match.hide()
        layout.addWidget(self._no_match)

        body = QHBoxLayout()
        body.setSpacing(8)
        layout.addLayout(body, 1)
        self._nav = QListWidget()
        self._nav.setIconSize(QSize(20, 20))
        self._nav.setUniformItemSizes(True)
        body.addWidget(self._nav)
        self._stack = QStackedWidget()
        body.addWidget(self._stack, 1)
        #: The page stack, under the name the tabs had (tests and callers
        #: ask it for the current page).
        self._tabs = self._stack

        # Each category's page: a column of folding sections.
        self._pages: dict[str, tuple[QWidget, QVBoxLayout]] = {}
        #: (category, section, form) for every form a search goes over.
        self._forms: list = []
        self._sections: dict[str, list] = {key: [] for key, *_ in CATEGORIES}
        for key, _name, _icon in CATEGORIES:
            page = QWidget()
            col = QVBoxLayout(page)
            col.setContentsMargins(0, 0, 4, 0)
            col.setSpacing(8)
            self._pages[key] = (page, col)

        # ---- Interface ▸ Appearance -----------------------------------------
        form = self._section("interface", "appearance", "Appearance")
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

        # ---- Interface ▸ Language -------------------------------------------
        form = self._section("interface", "language", "Language")
        self._lang = QComboBox()
        self._lang.addItem(tr("Same as the system"), SYSTEM_LANGUAGE)
        for code in available_languages():
            self._lang.addItem(_LANGUAGE_NAMES.get(code, code), code)
        pending = str(st.value("language") or SYSTEM_LANGUAGE)
        self._lang.setCurrentIndex(max(0, self._lang.findData(pending)))
        form.addRow(tr("Language:"), self._lang)
        self._lang_code_at_open = self._lang.currentData()
        # Same contract as the Window ▸ Language menu: saved at once,
        # shown at the next start.
        self._lang_note = self._restart_note(
            tr("Restart IngeTrazo to apply the new language."))
        form.addRow("", self._lang_note)

        # ---- Interface ▸ Menus ----------------------------------------------
        form = self._section("interface", "menus", "Menus")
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

        self._hover_picture = QCheckBox(tr(
            "Show a picture of the project on hover over its tab"))
        self._hover_picture.setChecked(
            str(st.value("tabs/hover_picture", "1")) != "0")
        form.addRow("", self._hover_picture)
        self._build_radial_rows(form, st)

        # ---- Viewport ▸ Quality ---------------------------------------------
        form = self._section("viewport", "quality", "Quality")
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

        # ---- Viewport ▸ Group editing ---------------------------------------
        form = self._section("viewport", "group_editing", "Group editing")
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

        # ---- Navigation ▸ Mouse ---------------------------------------------
        form = self._section("navigation", "mouse", "Mouse")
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

        self._sheet_wheel = QCheckBox(tr(
            "Mouse wheel zooms the sheet (Ctrl + wheel scrolls)"))
        self._sheet_wheel.setToolTip(tr(
            "In the Sheet Composer, as in the model. Untick it to scroll the "
            "sheet with the wheel and zoom with Ctrl + wheel, as before."))
        self._sheet_wheel.setChecked(
            str(st.value("nav/sheet_wheel_zooms", "1")) != "0")
        form.addRow("", self._sheet_wheel)

        # ---- Navigation ▸ First Person --------------------------------------
        form = self._section("navigation", "first_person", "First Person")
        from tools.walkthrough import look_sensitivity
        self._look_sens = QSpinBox()
        self._look_sens.setRange(1, 100)
        self._look_sens.setValue(look_sensitivity())
        self._look_sens.setToolTip(tr(
            "How fast a drag turns the head in First Person"))
        form.addRow(tr("Mouse-look sensitivity:"), self._look_sens)

        # ---- Navigation ▸ 3D Mouse (issue #108) -----------------------------
        form = self._section("navigation", "mouse3d", "3D Mouse")
        self._build_ndof_rows(form, st)

        # ---- Gamepad (#1913, @salinashf) ------------------------------------
        form = self._section("gamepad", "gamepad", "Gamepad")
        self._build_gamepad_rows(form)

        # ---- Editing ▸ Tools ------------------------------------------------
        form = self._section("editing", "tools", "Tools")
        # The pointer while a tool is active: its own icon (the default),
        # or the classic crosshair or the plain arrow for who prefers them.
        self._cursor_style = QComboBox()
        for key, label in (("tool", "The tool's icon"),
                           ("crosshair", "Crosshair"), ("arrow", "Arrow")):
            self._cursor_style.addItem(tr(label), key)
        self._cursor_style.setCurrentIndex(max(0, self._cursor_style.findData(
            str(_gs.value("cursor_style", "tool", st)).lower())))
        form.addRow(tr("Tool cursor:"), self._cursor_style)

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

        # ---- Units (of THIS document) ---------------------------------------
        # Issue #33 (@pacaeiro): «when doing architecture I work in meters
        # and with mechanical pieces all the work is in millimeters». The
        # unit a bare number is typed in and every readout shows. It is a
        # property of the document (it travels in the .igz), shown here
        # because this is where people look for it (Marco, 2026-09-21).
        sec = self._fold("units", "document", "Units of this document")
        from core import units as _units
        from views.units_panel import UnitsPanel
        scene = getattr(getattr(self._window, "viewport", None), "scene", None)
        current = _units.model_units_of(scene)
        # The units panel (profile, length, area, volume, angle, decimal
        # separator, preview): everything a readout is shown with. Its rows
        # and the ones below share one form, like the other pages.
        self._units_panel = UnitsPanel(current)
        self._initial_units = self._units_panel.settings()
        #: The document's units when the window opened: «Also use for new
        #: documents» is decided against these, at Close.
        self._units_at_open = self._initial_units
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
        self._style_form(form)
        box = QVBoxLayout(sec.body)
        box.setContentsMargins(8, 6, 8, 6)
        box.addWidget(self._units_panel)
        self._forms.append(("units", sec, form))

        # ---- Keyboard (issue #138) ------------------------------------------
        # (Not wrapped: its list already scrolls on its own.)
        from views.shortcuts import ShortcutsPanel
        self._shortcuts = ShortcutsPanel(self._window)

        # ---- Import & Export ▸ Import ---------------------------------------
        form = self._section("import_export", "import", "Import")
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

        # ---- Save & Load ▸ Saving -------------------------------------------
        form = self._section("save_load", "saving", "Saving")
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

        # ---- Save & Load ▸ New documents ------------------------------------
        form = self._section("save_load", "new_documents", "New documents")
        # What File ▸ New starts from (#221): a plain document, or one of
        # the templates. A template's own units and figure win over the
        # settings below.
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

        # A new document starts with the 1.70 m scale figure; someone who
        # models parts for a 3D printer starts on an empty sheet (#221).
        self._scale_figure = QCheckBox(tr(
            "Put the scale figure in new documents"))
        self._scale_figure.setChecked(
            str(st.value("new_document/scale_figure", "1")) != "0")
        form.addRow("", self._scale_figure)
        self._build_figure_rows(form, st)

        # ---- AI Assistant ▸ Connection --------------------------------------
        form = self._section("ai", "connection", "Connection")
        self._provider = QComboBox()
        self._provider.addItem(tr("Auto (by key prefix)"), "auto")
        try:
            from core import ai
            for prov in ai.PROVIDERS:
                self._provider.addItem(ai.PROVIDER_INFO[prov][0], prov)
        except Exception:           # noqa: BLE001 — the page, not the dialog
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

        self._ai_timeout = QSpinBox()
        self._ai_timeout.setRange(10, 7200)
        self._ai_timeout.setSingleStep(30)
        self._ai_timeout.setSuffix(" s")
        try:
            self._ai_timeout.setValue(int(float(st.value("ia/timeout", 180))))
        except (TypeError, ValueError):
            self._ai_timeout.setValue(180)
        self._ai_timeout.setToolTip(tr(
            "How long to wait for the model's answer. A big model on your "
            "own computer may need several minutes (#1871)."))
        form.addRow(tr("Answer timeout:"), self._ai_timeout)

        self._shots = QCheckBox(tr("Send viewport screenshots to the model"))
        self._shots.setChecked(str(st.value("ia/capturas", "1")) != "0")
        form.addRow("", self._shots)

        # ---- System ▸ Engine ------------------------------------------------
        form = self._section("system", "engine", "Engine")
        # The Rust engine (core._native): on by default, read
        # once at start. Greyed out in a build that does not carry it.
        self._rust = QCheckBox(tr("Rust engine"))
        self._rust.setChecked(self._rust_at_open)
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
        self._rust_note = self._restart_note(
            tr("Restart IngeTrazo to switch the engine."))
        form.addRow("", self._rust_note)

        # ---- System ▸ Display server ----------------------------------------
        from core.platform_choice import AUTO, WAYLAND, XCB
        self._platform = QComboBox()
        for key, label in ((AUTO, tr("Automatic (X11 on KDE Plasma or with a fractional display scale)")),
                           (WAYLAND, tr("Wayland")), (XCB, tr("X11 (XWayland)"))):
            self._platform.addItem(label, key)
        self._platform.setCurrentIndex(max(0, self._platform.findData(
            str(_gs.value("platform", AUTO, st) or AUTO))))
        self._platform_at_open = self._platform.currentData()
        self._platform.setToolTip(tr(
            "Which display server Qt draws through. Under Wayland with a "
            "125 % / 150 % display scale the viewport stutters; X11 "
            "(XWayland) draws smoothly and stays crisp. Takes effect at the "
            "next start."))
        self._platform_note = self._restart_note(
            tr("Restart IngeTrazo to use it."))
        # Wayland or X11 is a question only Linux asks: on Windows and
        # macOS the row spoke of KDE and XWayland to someone with neither
        # (#1179). The box is still made — reading and saving go through
        # it — only not shown.
        if graphics_server_applies():
            form = self._section("system", "display_server", "Display server")
            form.addRow(tr("Graphics server:"), self._platform)
            form.addRow("", self._platform_note)
        else:
            for w in (self._platform, self._platform_note):
                w.setParent(self._pages["system"][0])
                w.hide()

        # ---- System ▸ Updates -----------------------------------------------
        from core.update_check import auto_enabled, store_managed
        self._check_updates = QCheckBox(tr("Check for new versions at startup"))
        self._check_updates.setToolTip(tr(
            "Once a day, IngeTrazo asks GitHub for the latest version number. "
            "Nothing about you or your files is sent."))
        self._check_updates.setChecked(auto_enabled(st))
        # Into the form, or kept hidden: setVisible(True) while it had no
        # parent yet showed it for an instant as a window of its own.
        if not store_managed():
            form = self._section("system", "updates", "Updates")
            form.addRow("", self._check_updates)
        else:
            self._check_updates.setParent(self._pages["system"][0])
            self._check_updates.hide()

        # ---- The pages, the list beside them --------------------------------
        page_index = {}
        for key, name, icon in CATEGORIES:
            if key == "keyboard":
                widget = self._shortcuts
            else:
                page, col = self._pages[key]
                col.addStretch(1)
                self._even_labels(key)
                widget = _ScrollingPage(page)
                if key == "units":
                    self._units_page = widget
            page_index[key] = self._stack.addWidget(widget)
            item = QListWidgetItem(self._category_icon(name, icon), tr(name))
            item.setData(Qt.UserRole, key)
            self._nav.addItem(item)
        self._page_index = page_index
        # A wheel notch meant to scroll a page changed whatever field was
        # under the pointer — the units' decimals, unnoticed (Marco, 13-12):
        # the fields answer the wheel only once clicked, as in the
        # composer's panels (#1163).
        from views.wheel_guard import guard_wheel
        guard_wheel(self._stack)
        fm = self._nav.fontMetrics()
        widest = max(fm.horizontalAdvance(self._nav.item(i).text())
                     for i in range(self._nav.count()))
        self._nav.setFixedWidth(widest + 20 + 44)
        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._nav.setCurrentRow(0)
        self._search.textChanged.connect(self._apply_search)

        # Close, and Restore defaults at the left. Every change is already
        # applied: there is nothing to confirm nor to cancel.
        buttons = QDialogButtonBox()
        self._close_btn = buttons.addButton(tr("Close"),
                                            QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        self._defaults_btn = buttons.addButton(tr("Restore defaults"),
                                               QDialogButtonBox.ResetRole)
        # Never the default button: focused after a click it would take
        # the highlight from Close, and Enter would restore again.
        self._defaults_btn.setAutoDefault(False)
        self._defaults_btn.setToolTip(tr(_DEFAULTS_NOTE))
        self._defaults_btn.clicked.connect(self._ask_restore_defaults)
        layout.addWidget(buttons)
        self._buttons = buttons
        # Default once inside the dialog: set before, the dialog never
        # learnt it and picked the first button it found (Keyboard's Clear).
        self._close_btn.setDefault(True)

        self._wire_live()
        self._quiet = False
        self._refresh_restart_notes()

        screen = ((window.screen() if window is not None else None)
                  or QGuiApplication.primaryScreen())
        if screen is not None:
            available = screen.availableGeometry()
            self.fit_to(available)
            self._resize_as_last_time(available)
        self._search.setFocus()

    # ---- building -----------------------------------------------------------

    def _fold(self, category: str, key: str, title: str):
        from views.fold_section import FoldSection
        sec = FoldSection(tr(title), f"preferences/open/{key}")
        sec.setProperty("searchTitle", fold_text(tr(title)))
        # As tall as its rows, never stretched: the page's spare room
        # stays below the last section (and a search's few rows close up).
        from PySide6.QtWidgets import QSizePolicy
        sec.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self._pages[category][1].addWidget(sec)
        self._sections[category].append(sec)
        return sec

    def _section(self, category: str, key: str, title: str) -> QFormLayout:
        """A folding section of ``category``'s page and the form inside it."""
        sec = self._fold(category, key, title)
        form = QFormLayout(sec.body)
        form.setContentsMargins(8, 6, 8, 6)
        self._style_form(form)
        self._forms.append((category, sec, form))
        return form

    @staticmethod
    def _style_form(form: QFormLayout) -> None:
        # Labels right-aligned against their fields, as one column per
        # page; long rows wrap instead of widening the window.
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(5)

    def _even_labels(self, category: str) -> None:
        """One label column for the whole page: the sections' fields start
        at the same place, as in a single form."""
        labels = []
        for cat, _sec, form in self._forms:
            if cat != category:
                continue
            for r in range(form.rowCount()):
                item = form.itemAt(r, QFormLayout.LabelRole)
                if item is not None and isinstance(item.widget(), QLabel):
                    labels.append(item.widget())
        if not labels:
            return
        width = max(lab.sizeHint().width() for lab in labels)
        for lab in labels:
            lab.setMinimumWidth(width)
            lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

    @staticmethod
    def _restart_note(text: str) -> QLabel:
        note = QLabel("⟳ " + text)
        note.setWordWrap(True)
        from views.theme import style as theme_style
        theme_style(note, "color:{muted}; font-size:11px; font-style:italic;")
        note.hide()
        return note

    @staticmethod
    def _category_icon(name: str, icon: str | None) -> QIcon:
        from views.icons import letter_icon, tool_icon
        drawn = tool_icon(icon) if icon else QIcon()
        return drawn if not drawn.isNull() else letter_icon(tr(name))

    def _resize_as_last_time(self, available: QRect) -> None:
        saved = QSettings().value(_SIZE_KEY)
        if isinstance(saved, QSize) and saved.isValid():
            self.resize(max(min(saved.width(), available.width()),
                            self.minimumSizeHint().width()),
                        max(min(saved.height(),
                                available.height() - _FRAME_ALLOWANCE),
                            self.minimumSizeHint().height()))

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        """The size it opens at: a fixed, comfortable one (the pages scroll),
        never narrower than its rows ask."""
        hint = super().sizeHint()
        return QSize(max(_OPEN_SIZE.width(), min(hint.width(), 1100)),
                     _OPEN_SIZE.height())

    def fit_to(self, available: QRect) -> None:
        """Open no bigger than ``available`` (the screen's free area), so
        Close stays reachable on a short laptop screen (#1336): the pages
        scroll instead. With room to spare it opens at its natural size."""
        self.layout().activate()
        hint = self.sizeHint()
        self.resize(min(hint.width(), max(available.width(), 1)),
                    min(hint.height(),
                        max(available.height() - _FRAME_ALLOWANCE, 1)))

    # ---- live changes -------------------------------------------------------

    def _wire_live(self) -> None:
        """Each control applies its section as soon as it changes."""
        def live(section, *widgets):
            for w in widgets:
                self._live_widgets.append((w, section))
                if isinstance(w, QCheckBox):
                    w.toggled.connect(lambda _on, s=section: self._changed(s))
                elif isinstance(w, QComboBox):
                    w.currentIndexChanged.connect(
                        lambda _i, s=section: self._changed(s))
                elif isinstance(w, (QAbstractSpinBox, QSlider)):
                    w.valueChanged.connect(
                        lambda _v, s=section: self._changed(s))
                elif isinstance(w, QLineEdit):
                    # Typed text applies when the box is left (or Enter);
                    # Close applies what is still being typed.
                    w.textEdited.connect(
                        lambda _t, s=section: self._pending.add(s))
                    w.editingFinished.connect(
                        lambda s=section: self._changed(s))

        live("language", self._lang)
        live("theme", self._theme)
        live("accent", self._accent, self._icon_ink)
        live("icon_px", self._icon_px)
        live("ext_menus", self._ext_menus)
        live("flags", self._hover_picture, self._ask_section,
             self._check_updates)
        live("cursor", self._cursor_style, self._radial_on,
             *self._radial_tools)
        live("msaa", self._msaa)
        live("soft_shadows", self._soft_shadows, self._soft_level)
        live("rest", self._rest, self._rest_fade)
        live("nav", self._invert, self._invert_orbit, self._free_orbit,
             self._middle_pans, self._sheet_wheel, self._look_sens)
        nd_widgets = [self._ndof_on, self._ndof_speed, self._ndof_lock,
                      self._ndof_preset]
        for trio in self._ndof_axes.values():
            nd_widgets.extend(trio)
        live("ndof", *nd_widgets)
        pad = [self._pad_on, self._pad_backend, self._pad_speed,
               self._pad_dead, self._pad_pan, self._pad_orbit, self._pad_zoom,
               *self._pad_buttons.values()]
        for trio in self._pad_axes.values():
            pad.extend(trio)
        live("gamepad", *pad)
        live("files", self._autosave, self._autosave_min, self._backup,
             self._thumbnail, self._save_format, self._undo_steps)
        live("new_document", self._default_template,
             self._templates_at_start, self._scale_figure)
        live("figure", self._figure, self._figure_height, self._figure_name)
        live("import", self._obj_unit, self._dxf_unit, self._coord)
        live("ai", self._provider, self._api_key, self._model, self._ollama,
             self._shots, self._ai_timeout)
        live("rust", self._rust)
        live("platform", self._platform)
        live("units", self._units_for_new, self._units_at_start)
        self._units_panel.changed.connect(lambda: self._changed("units"))

    def _changed(self, section: str) -> None:
        if self._quiet:
            return
        if self._batch:
            self._pending.add(section)
            return
        self._pending.discard(section)
        self._run(section)

    def _run(self, *sections: str) -> None:
        st = QSettings()
        for name in _SECTION_ORDER:
            if name in sections:
                getattr(self, "_apply_" + name)(st)
        st.sync()
        self._refresh_restart_notes()

    @contextmanager
    def _batched(self):
        """Many controls set in one go apply once, at the end."""
        self._batch += 1
        try:
            yield
        finally:
            self._batch -= 1
            if not self._batch and not self._quiet:
                self._flush()

    def _flush(self, final: bool = False) -> None:
        """Apply what is waiting: a batch's sections, the text being typed,
        and at Close (``final``) a new picture for the scale figure."""
        pending, self._pending = set(self._pending), set()
        if self._figure_source:
            pending.add("figure")
        # Units set through the panel's code (set_settings) send no signal:
        # this compares with the document and does nothing when equal.
        pending.add("units")
        self._final = final
        try:
            self._run(*pending)
        finally:
            self._final = False

    def _refresh_restart_notes(self) -> None:
        # Only for a language picked here, not for one already waiting.
        code = self._lang.currentData()
        self._lang_note.setVisible(
            code != self._lang_code_at_open
            and resolve_language(code) != self._lang_at_open)
        self._rust_note.setVisible(self._rust.isEnabled() and
                                   self._rust.isChecked() != self._rust_at_open)
        self._platform_note.setVisible(
            graphics_server_applies()
            and self._platform.currentData() != self._platform_at_open)

    def accept(self) -> None:  # noqa: D102 — QDialog override
        self._flush(final=True)
        super().accept()

    def reject(self) -> None:  # noqa: D102 — QDialog override
        # Esc and the window's ✕ are Close: every change is already in.
        self.accept()

    def done(self, result: int) -> None:  # noqa: D102 — QDialog override
        st = QSettings()
        st.setValue(_SIZE_KEY, self.size())
        st.sync()
        super().done(result)

    # ---- search -------------------------------------------------------------

    def _apply_search(self, text: str) -> None:
        """Show only the settings whose words hold ``text`` (no accents, no
        case), on every page; a page with none is greyed in the list."""
        query = fold_text(text).strip()
        found = {key: False for key, *_ in CATEGORIES}
        names = {key: fold_text(tr(name)) for key, name, _ in CATEGORIES}
        for category, sec, form in self._forms:
            whole = bool(query) and (query in names[category]
                                     or query in sec.property("searchTitle"))
            any_row = False
            for r in range(form.rowCount()):
                mark = (id(form), r)
                if mark not in self._search_hidden and all(
                        w.isHidden() for item in _row_items(form, r)
                        for w in _item_widgets(item)):
                    continue        # hidden by the dialog itself: left so
                show = (not query or whole or query in _row_text(form, r))
                if show:
                    if mark in self._search_hidden:
                        self._search_hidden.discard(mark)
                        form.setRowVisible(r, True)
                    any_row = True
                elif mark not in self._search_hidden:
                    self._search_hidden.add(mark)
                    form.setRowVisible(r, False)
            sec.setVisible(any_row or not query)
            if query:
                # Open for the search, without changing what is remembered.
                sec.body.setVisible(any_row)
            else:
                sec.body.setVisible(sec.header.isChecked())
            found[category] = found[category] or any_row
        # The shortcuts: their own list filters by the same words.
        keys = self._shortcuts
        keys._filter.setText(text.strip() if query and query
                             not in names["keyboard"] else "")
        tree = keys._tree
        found["keyboard"] = not query or query in names["keyboard"] or any(
            not tree.topLevelItem(i).isHidden()
            for i in range(tree.topLevelItemCount()))
        first = None
        for i in range(self._nav.count()):
            item = self._nav.item(i)
            on = found[item.data(Qt.UserRole)]
            flags = item.flags()
            item.setFlags(flags | Qt.ItemIsEnabled if on
                          else flags & ~Qt.ItemIsEnabled)
            if on and first is None:
                first = i
        self._no_match.setVisible(first is None)
        current = self._nav.currentRow()
        if first is not None and not (self._nav.item(current).flags()
                                      & Qt.ItemIsEnabled):
            self._nav.setCurrentRow(first)

    def matching_categories(self) -> list[str]:
        """The categories the search leaves enabled, in their order."""
        return [self._nav.item(i).data(Qt.UserRole)
                for i in range(self._nav.count())
                if self._nav.item(i).flags() & Qt.ItemIsEnabled]

    def show_category(self, key: str) -> None:
        """Open on the page of category ``key`` (see ``CATEGORIES``)."""
        self._nav.setCurrentRow(self._page_index[key])

    # ---- the 3D mouse rows --------------------------------------------------

    def _build_ndof_rows(self, form, st) -> None:
        from views.ndof_input import load_settings, shared_input
        nd = load_settings()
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
                with self._batched():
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
        # Load and Save on one row, Reset under them: three in a row set
        # how narrow the Navigation page could go (Marco, 11-12).
        profile_buttons = QHBoxLayout()
        self._ndof_load = QPushButton(tr("Load profile…"))
        self._ndof_save = QPushButton(tr("Save profile…"))
        self._ndof_reset = QPushButton(tr("Reset to defaults"))
        for button in (self._ndof_load, self._ndof_save, self._ndof_reset):
            button.setAutoDefault(False)
        profile_buttons.addWidget(self._ndof_load)
        profile_buttons.addWidget(self._ndof_save)
        profile_buttons.addStretch(1)
        form.addRow("", profile_buttons)
        reset_row = QHBoxLayout()
        reset_row.addWidget(self._ndof_reset)
        reset_row.addStretch(1)
        form.addRow("", reset_row)
        self._ndof_load.clicked.connect(self._load_ndof_profile)
        self._ndof_save.clicked.connect(self._save_ndof_profile)
        self._ndof_reset.clicked.connect(self._reset_ndof_profile)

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

    def show_units_page(self) -> None:
        """Open on the Units page (Window ▸ Units…, Ctrl+U)."""
        self.show_category("units")

    def show_shortcut_of(self, action) -> None:
        """Open on the Keyboard page with ``action`` picked."""
        self._search.clear()
        self.show_category("keyboard")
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
        if self._ndof_preset.currentIndex() == index:
            self._changed("ndof")       # a new profile under the same name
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
        with self._batched():
            self._ndof_preset.setCurrentIndex(
                self._ndof_preset.findData("original"))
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

        # The user's own picture: what is stored, a new file only once
        # Close copies it into the data folder.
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

    #: What a radial-menu box asks for, in characters (see below).
    RADIAL_COMBO_CHARS = 10

    def _build_radial_rows(self, form, st) -> None:
        """The radial menu (#299): off by default, and its eight tools in
        two columns, each box behind the arrow of its sector."""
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
        # N, NE, E, SE, S, SW, W, NW: clockwise from the top. Two columns
        # of four, each box behind an arrow saying where its sector shows
        # round the pointer: a 3×3 compass made the window too wide
        # (Marco, 11-12).
        arrows = ("↑", "↗", "→", "↘", "↓", "↙", "←", "↖")
        self._radial_tools = []
        for i, key in enumerate(rm.saved_tools(st)):
            row, col = i % 4, (i // 4) * 2
            arrow = QLabel(arrows[i])
            arrow.setAlignment(Qt.AlignCenter)
            grid.addWidget(arrow, row, col)
            combo = QComboBox()
            combo.addItem(tr("(empty)"), "")
            for ckey, label, icon in choices:
                combo.addItem(icon, label, ckey)
            combo.setCurrentIndex(max(0, combo.findData(key)))
            # A few characters, not the longest tool's name (an
            # extension's can be long): side by side they pushed the
            # Interface page wider than the dialog, and a column was cut
            # (Marco, 11-12). They share the width; the list still shows
            # every name in full.
            combo.setSizeAdjustPolicy(
                QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(self.RADIAL_COMBO_CHARS)
            combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            grid.addWidget(combo, row, col + 1)
            self._radial_tools.append(combo)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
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
        """Set every control to the value a fresh profile gets, and apply
        it. Left alone: the language (it has its own menu), the AI
        Assistant (a key and a model are an account, not a taste), the
        keyboard shortcuts (their page resets them) and the units, which
        belong to the document."""
        from core import scale_figure as sf
        from core.ndof import NdofSettings
        from core.platform_choice import AUTO
        from tools.walkthrough import DEFAULT_LOOK_SENSITIVITY
        from views.icons import default_toolbar_icon_px
        from views.theme import DARK, ORANGE

        def pick(combo, data):
            combo.setCurrentIndex(max(0, combo.findData(data)))

        with self._batched():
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
            self._sheet_wheel.setChecked(True)
            self._reset_gamepad_settings()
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

            # The 3D Mouse section has its own reset (Original mapping,
            # every axis at 100 %, nothing inverted); the saved named
            # profiles stay.
            nd = NdofSettings()
            self._ndof_on.setChecked(nd.enabled)
            self._reset_ndof_profile()
            self._ndof_lock.setChecked(nd.lock_rotation)

            pick(self._obj_unit, "m")
            pick(self._dxf_unit, "mm")
            pick(self._coord, "geo")

            # Quietly: an explicit tick would copy this document's units
            # over the ones new documents start with.
            self._units_for_new.blockSignals(True)
            self._units_for_new.setChecked(True)
            self._units_for_new.blockSignals(False)
            self._units_at_start.setChecked(True)

    # ---- Apply --------------------------------------------------------------

    def apply(self) -> None:
        """Save and apply every section as it stands. Each change already
        applies its own section as it is made; this is everything at once
        (what the old Apply button did), kept for scripts and tests."""
        self._pending.clear()
        self._final = True
        try:
            self._run(*_SECTION_ORDER)
        finally:
            self._final = False

    def _apply_units(self, st) -> None:
        """Units of the open document (issue #33)."""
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
        # The document's units apply at once; what NEW documents get is
        # decided at Close, against the units at opening: applied live, a
        # unit picked while «Also use for new documents» was still ticked
        # became every new document's before the box could be unticked.
        if getattr(self, "_final", False):
            for_new = self._units_for_new.isChecked()
            # The checkbox is a remembered preference, independent of the
            # model. An unrelated edit must not copy this model's units over
            # a newer default chosen in another window. Explicit opt-in
            # copies them too.
            if chosen != self._units_at_open or self._units_for_new_explicit:
                st.setValue(_UNITS_FOR_NEW_KEY, "1" if for_new else "0")
                if for_new:
                    _units.remember_new_document_units(chosen)
            self._units_at_open = chosen
            self._units_for_new_explicit = False
        from views.units_start_dialog import set_ask_at_start
        set_ask_at_start(self._units_at_start.isChecked())
        # What is applied is the new starting point: the next change
        # compares with it, and does not redo the units.
        self._initial_units = chosen

    def _apply_language(self, st) -> None:
        # Same contract as the menu (persists; shown at the next start, the
        # note beside the box says so). Going back to the running language
        # just rewrites the stored value: no note for a no-op (nor for
        # "Same as the system" when the system's is the running language).
        code = self._lang.currentData()
        saved = str(st.value("language") or SYSTEM_LANGUAGE)
        if code != saved:
            st.setValue("language", code)
            lang = resolve_language(code)
            if lang != current_language():
                from core.i18n import set_language
                set_language(lang)

    def _apply_theme(self, st) -> None:
        # Applies at once (a no-op re-apply is cheap).
        from views.theme import apply_theme, save_theme, saved_theme
        theme = self._theme.currentData()
        if theme != saved_theme():
            save_theme(theme)
            from PySide6.QtWidgets import QApplication
            apply_theme(QApplication.instance(), theme)

    def _apply_accent(self, st) -> None:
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

    def _apply_rest(self, st) -> None:
        # Rest-of-model mode: through the viewport (it persists the
        # setting), then the Camera menu checkmark follows. Every project's
        # viewport, so a tab in the back follows too (#1066).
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

    def _apply_files(self, st) -> None:
        _gs.set_value("autosave", "1" if self._autosave.isChecked() else "0",
                      st)
        _gs.set_value("autosave_min", self._autosave_min.value(), st)
        _gs.set_value("backup", "1" if self._backup.isChecked() else "0", st)
        _gs.set_value("save_thumbnail",
                      "1" if self._thumbnail.isChecked() else "0", st)
        _gs.set_value("save_format", self._save_format.currentData(), st)
        _gs.set_value("undo_steps", int(self._undo_steps.value()), st)
        history = getattr(getattr(self._window, "viewport", None), "history", None)
        if history is not None:
            history.max_steps = int(self._undo_steps.value())
        setup = getattr(self._window, "_setup_autosave", None)
        if callable(setup):
            setup()                     # re-arm the timer with the new pace

    def _apply_flags(self, st) -> None:
        st.setValue("section/ask_name",
                    "1" if self._ask_section.isChecked() else "0")
        st.setValue("tabs/hover_picture",
                    "1" if self._hover_picture.isChecked() else "0")
        from core.update_check import KEY_AUTO
        st.setValue(KEY_AUTO, "1" if self._check_updates.isChecked() else "0")

    def _apply_new_document(self, st) -> None:
        st.setValue("new_document/scale_figure",
                    "1" if self._scale_figure.isChecked() else "0")
        from core import templates as _templates
        _templates.set_default(self._default_template.currentData(), st)
        _templates.set_show_at_start(self._templates_at_start.isChecked(), st)

    def _apply_figure(self, st) -> None:
        # A new picture of one's own is copied into the data folder once,
        # at Close: not one copy for every picture tried on the way.
        if (self._figure_is_custom() and self._figure_source
                and not getattr(self, "_final", False)):
            self._pending.add("figure")
            return
        self._save_figure(st)

    def _apply_platform(self, st) -> None:
        _gs.set_value("platform", self._platform.currentData(), st)

    def _apply_rust(self, st) -> None:
        rust = "1" if self._rust.isChecked() else "0"
        if self._rust.isEnabled() and rust != str(
                _gs.value(_native.SETTING, _native.DEFAULT, st)):
            _gs.set_value(_native.SETTING, rust, st)
            _native.chosen_by_user(st)

    def _apply_ndof(self, st) -> None:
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

    # ---- Gamepad (#1913) ------------------------------------------------------
    def _build_gamepad_rows(self, form: QFormLayout) -> None:
        """Gamepad navigation: on/off, the backend, speeds, what each stick
        and button does, and a live readout to check a mapping."""
        from core.gamepad import (AXES, AXIS_ACTIONS, BUTTON_ACTIONS,
                                  BUTTONS)
        from views.gamepad_input import load_settings, shared_input
        gp = load_settings()
        self._pad_on = QCheckBox(tr("Navigate with gamepad"))
        self._pad_on.setChecked(gp.enabled)
        form.addRow("", self._pad_on)
        self._pad_backend = QComboBox()
        self._pad_backend.addItem(tr("Automatic (SDL2 first)"), "auto")
        self._pad_backend.addItem(tr("SDL2 / pygame"), "sdl")
        self._pad_backend.addItem(tr("XInput (Windows)"), "xinput")
        if sys.platform.startswith("linux"):
            self._pad_backend.addItem(tr("Linux joystick"), "linux")
        self._pad_backend.setCurrentIndex(max(0, self._pad_backend.findData(
            getattr(gp, "backend", "auto"))))
        self._pad_backend.setToolTip(tr(
            "Automatic uses SDL2 / pygame first and falls back to XInput "
            "on Windows; choose one to force it alone."))
        form.addRow(tr("Backend:"), self._pad_backend)
        self._pad_speed = self._pad_percent(25, 400, 25, gp.sensitivity)
        form.addRow(tr("Speed:"), self._pad_speed)
        self._pad_dead = self._pad_percent(0, 50, 1, gp.deadzone)
        self._pad_dead.setToolTip(tr(
            "How far a stick must move from the centre before it moves "
            "the view: a worn stick does not rest at zero."))
        form.addRow(tr("Dead zone:"), self._pad_dead)

        form.addRow(self._pad_heading(tr("Controls")))
        self._pad_axes = {}
        for axis, label in zip(AXES, PAD_STICK_LABELS):
            row = QHBoxLayout()
            action = QComboBox()
            for key, text in zip(AXIS_ACTIONS, PAD_AXIS_LABELS):
                action.addItem(tr(text), key)
            action.setCurrentIndex(max(0, action.findData(
                gp.axis_mapping.get(axis, "disabled"))))
            invert = QCheckBox(tr("Invert"))
            invert.setChecked(gp.axis_inversion.get(axis, False))
            speed = self._pad_percent(25, 400, 25,
                                      gp.axis_sensitivity.get(axis, 1.0))
            row.addWidget(action, 1)
            row.addWidget(invert)
            row.addWidget(speed)
            form.addRow(tr(label) + ":", row)
            self._pad_axes[axis] = (action, invert, speed)

        form.addRow(self._pad_heading(tr("Button configuration")))
        self._pad_pan = self._pad_percent(1, 50, 1, gp.pan_step)
        self._pad_pan.setToolTip(tr(
            "How far one step button press slides the model: a share of "
            "the viewport height."))
        form.addRow(tr("Pan step:"), self._pad_pan)
        self._pad_orbit = QSpinBox()
        self._pad_orbit.setRange(1, 90)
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

        form.addRow(self._pad_heading(tr("Buttons")))
        self._pad_buttons = {}
        for name, label in zip(BUTTONS, PAD_BUTTON_LABELS):
            action = QComboBox()
            for key, text in zip(BUTTON_ACTIONS, PAD_BUTTON_ACTION_LABELS):
                action.addItem(tr(text), key)
            action.setCurrentIndex(max(0, action.findData(
                gp.button_actions.get(name, "none"))))
            form.addRow(tr(label) + ":", action)
            self._pad_buttons[name] = action

        form.addRow("", _GamepadStatusLabel(shared_input(), self))
        self._pad_raw = QLabel("—")
        self._pad_raw.setWordWrap(True)
        form.addRow(tr("Device:"), self._pad_raw)
        self._pad_held = set()
        self._pad_button_text = {n: tr(t) for n, t in
                                 zip(BUTTONS, PAD_BUTTON_LABELS)}
        self._pad_buttons_live = QLabel(tr("Nothing"))
        self._pad_buttons_live.setWordWrap(True)
        form.addRow(tr("Buttons held:"), self._pad_buttons_live)
        dev = shared_input()
        dev.raw.connect(self._show_pad_raw)
        dev.button.connect(self._show_pad_button)
        self.finished.connect(self._drop_gamepad_monitor)
        self._pad_reset = QPushButton(tr("Reset to defaults"))
        form.addRow("", self._pad_reset)
        self._pad_reset.clicked.connect(self._reset_gamepad_settings)

    @staticmethod
    def _pad_percent(lo, hi, step, share) -> QSpinBox:
        box = QSpinBox()
        box.setRange(lo, hi)
        box.setSingleStep(step)
        box.setSuffix(" %")
        box.setValue(int(round(share * 100)))
        return box

    @staticmethod
    def _pad_heading(text: str) -> QLabel:
        """A bold heading over one block of the Gamepad section."""
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        return label

    def _apply_gamepad(self, st) -> None:
        from core.gamepad import GamepadSettings
        from views.gamepad_input import save_settings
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
        save_settings(pad)               # every window reads it live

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
        """Light up the button the pad is holding — the D-pad included, so
        a mapping can be checked without guessing."""
        if down:
            self._pad_held.add(name)
        else:
            self._pad_held.discard(name)
        labels = [self._pad_button_text[n] for n in self._pad_buttons
                  if n in self._pad_held]
        self._pad_buttons_live.setText(" + ".join(labels) if labels
                                       else tr("Nothing"))

    def _reset_gamepad_settings(self) -> None:
        """The factory mapping, speeds and step sizes, applied at once."""
        from core.gamepad import (DEFAULT_BUTTON_ACTIONS, DEFAULT_INVERSION,
                                  DEFAULT_MAPPING, DEFAULT_ORBIT_STEP_DEG,
                                  DEFAULT_PAN_STEP, DEFAULT_ZOOM_STEP)
        with self._batched():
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

    def _apply_nav(self, st) -> None:
        viewports = self._viewports()
        st.setValue("nav/invert_wheel",
                    "1" if self._invert.isChecked() else "0")
        for v in viewports:
            v._invert_wheel = self._invert.isChecked()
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
        # The Sheet Composer reads it on every wheel turn: nothing to push.
        st.setValue("nav/sheet_wheel_zooms",
                    "1" if self._sheet_wheel.isChecked() else "0")
        # First Person reads it on every look move: nothing to push.
        st.setValue("walk/look_sensitivity", int(self._look_sens.value()))

    def _apply_cursor(self, st) -> None:
        _gs.set_value("cursor_style", self._cursor_style.currentData(), st)
        from views import radial_menu as rm
        rm.save(self._radial_on.isChecked(),
                [c.currentData() for c in self._radial_tools], st)
        rm.sync(self._window, st)
        reapply = getattr(self._window.viewport, "_apply_tool_cursor", None)
        if callable(reapply):
            reapply()                  # the active tool's pointer at once

    def _apply_msaa(self, st) -> None:
        msaa = self._msaa.currentData()
        st.setValue("display/msaa", msaa)
        for vp in self._viewports():
            if getattr(vp, "_msaa", None) != msaa:
                vp._msaa = msaa
                # Void the FBO size so the next paint rebuilds it at the new
                # sample count (the rebuild happens with the context current).
                vp._fbo_size = None
                update = getattr(vp, "update", None)
                if callable(update):
                    update()

    def _apply_soft_shadows(self, st) -> None:
        # The same switch as the Shadows dropdown's (#1587), which follows.
        from views.viewport._support import set_soft_shadows
        set_soft_shadows(self._viewports(), self._soft_shadows.isChecked(),
                         int(self._soft_level.currentData()), st)
        refresh_soft = getattr(getattr(self._window, "shadows_panel", None),
                               "refresh_soft_shadows", None)
        if callable(refresh_soft):
            refresh_soft()

    def _apply_icon_px(self, st) -> None:
        px = int(self._icon_px.currentData())
        from views.icons import toolbar_icon_px
        if px != toolbar_icon_px():
            apply_px = getattr(self._window, "set_toolbar_icon_size", None)
            if callable(apply_px):
                apply_px(px)             # persists and resizes every toolbar
            else:
                from views.icons import save_toolbar_icon_px
                save_toolbar_icon_px(px)

    def _apply_ext_menus(self, st) -> None:
        _gs.set_value("ext_menus", self._ext_menus.currentData(), st)

    def _apply_import(self, st) -> None:
        st.setValue("import/obj_unit", self._obj_unit.currentData())
        st.setValue("import/dxf_unit", self._dxf_unit.currentData())
        st.setValue("georef/coord_mode", self._coord.currentData())

    def _apply_ai(self, st) -> None:
        st.setValue("ia/proveedor", self._provider.currentData())
        st.setValue("ia/api_key", self._api_key.text())
        st.setValue("ia/modelo", self._model.text().strip())
        st.setValue("ia/ollama_url", self._ollama.text().strip())
        st.setValue("ia/capturas", "1" if self._shots.isChecked() else "0")
        st.setValue("ia/timeout", int(self._ai_timeout.value()))
        st.sync()
        panel = getattr(self._window, "_ai_assistant", None)
        if panel is not None:          # the AI tab lives on: show the change
            panel._load_settings()
