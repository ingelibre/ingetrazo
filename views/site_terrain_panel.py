"""«Site and terrain»: the location, the base map, the terrain and the
survey in one tab, as cards that fold away (MOCK-UP, phase 1).

The terrain lives today in two places that do not talk to each other: the
«Base map» tab (``views.tray.BaseMapPanel``: location, map, a lone «3D
terrain» box, the drone survey and the point clouds in one long list) and
the Terrain toolbar / Draw ▸ Terrain (the terrain tools), with the terrain
profile and the terrain surface elsewhere again. This panel puts them
together by task:

* Location — search a place, the coordinates, north, straighten the model.
* Base map — show it, how faded, which source and how sharp.
* Terrain — create (from the map, from contours, from points, a grid),
  model (height, deform, pad, drape, detail, flip), analyse (path,
  profile, surface).
* Survey — the drone's photo mesh, reference images, point clouds and
  surveyed points.

Each card shows the everyday controls; the **Expert** switch at the top
adds the finer ones and a search box over every setting.

The old ``BaseMapPanel`` (and ``SurveyPointsPanel``) stay alive, hidden
inside this panel, as the code behind it: their widgets hold the state, their
slots do the work, and ``GeorefTray.base_map`` / ``.survey`` keep pointing at
them for one or two releases, so extensions and tests that reach them keep
working. This panel writes into their widgets and calls their slots, and
mirrors them back (``sync``) whenever they say something changed.
"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QPushButton, QScrollArea, QSizePolicy, QSlider,
    QSpinBox, QToolButton, QVBoxLayout, QWidget)

import unicodedata

from core.i18n import tr
from views.icons import tool_icon
from views.theme import style as theme_style

#: The skin is the Styles panel's and the other trays': the app's own
#: widgets as the theme draws them (buttons, combos, sliders), no colours of
#: our own. A card's header is a tray section's header — a plain bold title
#: on the panel, a hairline under it, a soft hover — with its icon in the
#: theme's ink. Only palette roles and theme tokens, so every theme and
#: accent, light or dark, dresses it.
_HEAD_SHEET = (
    "QToolButton { font-weight: bold; padding: 6px 4px; border: none;"
    " border-bottom: 1px solid palette(mid); text-align: left; }"
    "QToolButton:hover { background: palette(midlight); }"
)
#: Hints and values: the Styles panel's small muted text.
_HINT_SHEET = "color:{muted}; font-size:11px;"
#: A group's name inside a card: the Styles panel's category title.
_SUBHEAD_SHEET = "font-weight:bold; margin-top:4px;"


def _plain(text: str) -> str:
    """Lower case, accents off: «Nubes» finds «nube», «ubicacion» finds
    «Ubicación»."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _shown_words(row: QWidget) -> str:
    """What a row SAYS in the language in use — its labels, buttons, list
    entries and tips — so the search works in any language."""
    from PySide6.QtWidgets import QAbstractButton
    parts = []
    for w in [row] + row.findChildren(QWidget):
        if isinstance(w, (QLabel, QAbstractButton)):
            parts.append(w.text())
        elif isinstance(w, QComboBox):
            parts.append(w.currentText())
        parts.append(w.toolTip())
    return " ".join(p for p in parts if p)


# ---- building blocks ---------------------------------------------------------
class _Row(QWidget):
    """One setting: its name ABOVE the field (labels over fields read in a
    narrow panel; side by side they squeezed the fields), shown always or
    only in Expert mode, and found by the Expert search by its words."""

    def __init__(self, label: str | None, field: QWidget | None = None, *,
                 expert: bool = False, words: str = "",
                 value: QLabel | None = None) -> None:
        super().__init__()
        self.expert = expert
        self.words = " ".join(w for w in (label or "", words) if w).lower()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        if label:
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            name = QLabel(label)
            name.setWordWrap(True)       # a long name must not widen the tray
            head.addWidget(name, 1)
            if value is not None:
                theme_style(value, _HINT_SHEET)
                head.addWidget(value)
            lay.addLayout(head)
        if field is not None:
            lay.addWidget(field)


def _icon(button, key: str) -> None:
    """The icon, tagged so a theme change repaints it in the new ink
    (views.theme._redraw_icons)."""
    button.setIcon(tool_icon(key))
    button.setProperty("icon_key", key)


def _big_button(icon_key: str, text: str, tip: str = "",
                checkable: bool = False) -> QToolButton:
    btn = QToolButton()
    _icon(btn, icon_key)
    btn.setIconSize(QSize(28, 28))
    btn.setText(text)
    btn.setToolTip(tip or text.replace("\n", " "))
    btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
    btn.setCheckable(checkable)
    btn.setAutoRaise(False)
    btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    btn.setMinimumHeight(62)
    # Long names (Russian, Vietnamese…) must not widen the trays past
    # their 240 px floor: the button narrows, its tooltip keeps the name.
    btn.setMinimumWidth(48)
    return btn


def _flat_button(text: str, icon_key: str | None = None,
                 tip: str = "") -> QPushButton:
    btn = QPushButton(text)
    if icon_key:
        _icon(btn, icon_key)
        btn.setIconSize(QSize(18, 18))
    btn.setToolTip(tip or text)
    btn.setMinimumWidth(60)          # as the big buttons: never the floor
    return btn


def _grid_of(buttons, columns: int) -> QWidget:
    box = QWidget()
    grid = QGridLayout(box)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(6)
    for i, btn in enumerate(buttons):
        grid.addWidget(btn, i // columns, i % columns)
    for c in range(columns):
        grid.setColumnStretch(c, 1)
    return box


def _narrow(widget: QWidget) -> QWidget:
    """A number box as narrow as the tray allows: its hint is sized to its
    largest value (10 000 000.00 m for UTM north), which made a pair of
    them wider than the trays' 240 px floor."""
    from PySide6.QtWidgets import QAbstractSpinBox
    for box in [widget] + widget.findChildren(QAbstractSpinBox):
        if isinstance(box, QAbstractSpinBox):
            box.setMinimumWidth(60)
    return widget


def _pair(left: QWidget, right: QWidget) -> QWidget:
    _narrow(left)
    _narrow(right)
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    lay.addWidget(left, 1)
    lay.addWidget(right, 1)
    return box


def _subhead(text: str) -> QLabel:
    label = QLabel(text)
    label.subhead = True
    theme_style(label, _SUBHEAD_SHEET)
    label.setWordWrap(True)
    return label


class _Card(QFrame):
    """A group of settings under a header with its icon, which folds away."""

    opened = Signal(object)

    def __init__(self, icon_key: str, title: str) -> None:
        super().__init__()
        self.setObjectName("siteCard")
        self.setFrameShape(QFrame.NoFrame)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.head = QToolButton()
        self.head.setObjectName("siteCardHead")
        _icon(self.head, icon_key)
        self.head.setIconSize(QSize(20, 20))
        self.head.setText("  " + title)
        self.head.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.head.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.head.setCheckable(True)
        self.head.setStyleSheet(_HEAD_SHEET)
        self.head.toggled.connect(self._on_toggle)
        # The fold arrow on the right, in the hints' muted colour.
        self._arrow = QLabel("▸")
        theme_style(self._arrow, "color:{muted};")
        self._arrow.setAttribute(Qt.WA_TransparentForMouseEvents)
        head_row = QHBoxLayout(self.head)
        head_row.setContentsMargins(0, 0, 10, 0)
        head_row.addStretch(1)
        head_row.addWidget(self._arrow)
        lay.addWidget(self.head)
        self.body = QWidget()
        self._body = QVBoxLayout(self.body)
        self._body.setContentsMargins(6, 10, 6, 12)
        self._body.setSpacing(10)
        self.body.setVisible(False)
        lay.addWidget(self.body)
        self.rows: list[QWidget] = []

    def add(self, widget: QWidget) -> QWidget:
        """Add a row; a sub-heading names the rows under it, so the search
        finds «Colour» under «Point clouds» by «cloud» too."""
        if getattr(widget, "subhead", False):
            self._section = widget.text()
        else:
            widget.section = getattr(self, "_section", "")
        self._body.addWidget(widget)
        self.rows.append(widget)
        return widget

    def is_open(self) -> bool:
        return self.head.isChecked()

    def set_open(self, on: bool) -> None:
        self.head.setChecked(on)

    def _on_toggle(self, on: bool) -> None:
        self.body.setVisible(on)
        self._arrow.setText("▾" if on else "▸")
        if on:
            self.opened.emit(self)


# ---- the panel ---------------------------------------------------------------
#: Settings of the panel (QSettings): the card left open ("" = none), Expert
#: on or off, and whether opening a card folds the others.
OPEN_KEY = "site_terrain/open_card"
EXPERT_KEY = "site_terrain/expert"
ACCORDION_KEY = "site_terrain/accordion"


def _initial_card() -> str:
    """The card to open at start: the one left open; on the first start
    after the old «Terrain» tab, the one that matches the section the user
    had open there (Base map → Location, else Survey points → Survey) —
    the old tab's choice is carried over, not lost. The old keys stay, so
    an older version still finds them."""
    from PySide6.QtCore import QSettings
    st = QSettings()
    if st.contains(OPEN_KEY):
        return str(st.value(OPEN_KEY, "") or "")
    folded = lambda name: str(  # noqa: E731
        st.value(f"tray/collapsed/{name}", "0")) == "1"
    order = [str(n) for n in (st.value(
        "tray/section_order/BaseMapPanel|SurveyPointsPanel", [], type=list)
        or [])]
    open_old = [n for n in (order or ["BaseMapPanel", "SurveyPointsPanel"])
                if n in ("BaseMapPanel", "SurveyPointsPanel")
                and not folded(n)]
    card = {"BaseMapPanel": "location",
            "SurveyPointsPanel": "survey"}.get(open_old[0], "") \
        if open_old else ""
    st.setValue(OPEN_KEY, card)
    return card


class SiteTerrainPanel(QWidget):
    """The «Site and terrain» tab. ``window`` is the main window;
    ``base_map`` / ``survey`` the old Base map and Survey points panels
    whose code the controls reuse (the window's own when not given).
    ``title``: show the panel's name over it (a dock's header already does
    in the window)."""

    def __init__(self, window=None, base_map=None, survey=None,
                 title: bool = False) -> None:
        super().__init__()
        from PySide6.QtCore import QSettings
        self._window = window
        tray = getattr(window, "georef_tray", None)
        if base_map is None:
            base_map = getattr(tray, "base_map", None)
        if survey is None:
            survey = getattr(tray, "survey", None)
        self._bm = base_map
        self._survey = survey
        self._expert = False
        self._dirty = False
        self._sync_queued = False
        self.accordion = str(QSettings().value(ACCORDION_KEY, "1")) != "0"

        outer = QVBoxLayout(self)
        # The margins go inside: the scroll area alone sets the tray's
        # floor (240 px, as every tray), not it plus a frame around it.
        outer.setContentsMargins(0, 10, 0, 0)
        outer.setSpacing(10)

        # Top bar: the Expert switch; in Expert, a search over every row.
        top = QHBoxLayout()
        top.setContentsMargins(10, 0, 10, 0)
        if title:
            name = QLabel(tr("Site and terrain"))
            name.setStyleSheet("font-weight:bold;")
            top.addWidget(name, 1)
        else:
            top.addStretch(1)
        self.expert_btn = QToolButton()
        self.expert_btn.setText(tr("Expert"))
        _icon(self.expert_btn, "panel_options")
        self.expert_btn.setIconSize(QSize(16, 16))
        self.expert_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.expert_btn.setCheckable(True)
        self.expert_btn.setToolTip(tr(
            "Show every setting, the fine ones too, with a search box"))
        self.expert_btn.toggled.connect(lambda on: self.set_expert(on))
        top.addWidget(self.expert_btn)
        outer.addLayout(top)

        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search a setting…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        self.search.setVisible(False)
        find_row = QHBoxLayout()
        find_row.setContentsMargins(10, 0, 10, 0)
        find_row.addWidget(self.search)
        outer.addLayout(find_row)

        content = QWidget()
        self._stack = QVBoxLayout(content)
        self._stack.setContentsMargins(10, 0, 10, 10)
        self._stack.setSpacing(2)
        self.cards: dict[str, _Card] = {}
        for key, build in (("location", self._build_location),
                           ("map", self._build_map),
                           ("terrain", self._build_terrain),
                           ("survey", self._build_survey)):
            card = build()
            card.opened.connect(self._on_card_opened)
            self.cards[key] = card
            self._stack.addWidget(card)
        self._stack.addStretch(1)
        # As narrow as the other trays (240 px): combos ask for a few
        # characters, not their longest item.
        from views.tray import _let_narrow
        _let_narrow(content)
        self.scroll = QScrollArea()
        self.scroll.setMinimumWidth(240)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll, 1)
        self._content = content

        for card in self.cards.values():
            card.head.setContextMenuPolicy(Qt.CustomContextMenu)
            card.head.customContextMenuRequested.connect(
                lambda _pos, c=card: self._card_menu(c))
            card.head.toggled.connect(self._remember_open)

        self.set_expert(str(QSettings().value(EXPERT_KEY, "0")) == "1",
                        remember=False)
        start = _initial_card()
        if start in self.cards:
            self._restoring = True
            self.cards[start].set_open(True)
            self._restoring = False
        # The old panels say when what they show changed (a document
        # opened, an import, an undo, a scene recalled, the locator).
        for old in (self._bm, self._survey):
            signal = getattr(old, "changed", None)
            if signal is not None:
                signal.connect(self.queue_sync)
        self.sync()

    # ---- the window's pieces, when there is a window ----------------------
    def _action(self, key: str):
        acts = getattr(self._window, "_tool_actions", None) or {}
        return acts.get(key)

    def _tool(self, key: str, text: str, big: bool = True):
        """A button for a terrain tool: it triggers the window's own action
        (the Terrain toolbar's and Draw ▸ Terrain's), so the tool, its
        status-bar hint and its shortcut are the same."""
        act = self._action(key)
        tip = act.statusTip() if act is not None else ""
        btn = _big_button(key, text, tip)
        if not big:
            btn.setIconSize(QSize(22, 22))
            btn.setMinimumHeight(54)
        if act is None:
            btn.setEnabled(False)
            return btn
        if act.isCheckable():
            # Lit while its tool is the active one, as on the toolbar.
            btn.setCheckable(True)
            btn.setChecked(act.isChecked())
            act.toggled.connect(btn.setChecked)

        def run(*_a, a=act, b=btn):
            a.trigger()
            if b.isCheckable():
                b.setChecked(a.isChecked())
        btn.clicked.connect(run)
        return btn

    def _call(self, name: str):
        """A slot of the window, or nothing to do without one."""
        fn = getattr(self._window, name, None)
        return (lambda *_a: fn()) if callable(fn) else (lambda *_a: None)

    def _bm_call(self, name: str):
        fn = getattr(self._bm, name, None)
        return (lambda *_a: fn()) if callable(fn) else (lambda *_a: None)

    def _bm_widget(self, name: str):
        return getattr(self._bm, name, None)

    # ---- Location ----------------------------------------------------------
    def _build_location(self) -> _Card:
        card = _Card("north", tr("Location"))
        find = _big_button("zoom", tr("Search a place…"),
                           tr("Find the site on the map by name or by "
                              "pointing at it, and draw the area to capture"))
        find.setMinimumHeight(44)
        find.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        find.setIconSize(QSize(20, 20))
        find.clicked.connect(self._bm_call("_open_locator"))
        card.add(_Row(None, find, words="search find place locator"))

        # Coordinates: lat/lon or UTM, one frame at a time, as the old tab.
        self.coord_mode = QComboBox()
        self.coord_mode.addItem(tr("Geographic (lat/lon)"), "geo")
        self.coord_mode.addItem(tr("UTM WGS84"), "utm")
        self.coord_mode.currentIndexChanged.connect(self._on_coord_mode)
        card.add(_Row(tr("Coordinates"), self.coord_mode,
                      words="geographic utm wgs84"))

        self.lat = QDoubleSpinBox()
        self.lat.setRange(-85.0, 85.0)
        self.lat.setDecimals(6)
        self.lon = QDoubleSpinBox()
        self.lon.setRange(-180.0, 180.0)
        self.lon.setDecimals(6)
        for box in (self.lat, self.lon):
            box.editingFinished.connect(self._on_latlon)
        self._geo_row = card.add(_pair(_Row(tr("Latitude"), self.lat),
                                       _Row(tr("Longitude"), self.lon)))
        self._geo_row.words = "latitude longitude"
        self._geo_row.expert = False

        self.utm_zone = QSpinBox()
        self.utm_zone.setRange(1, 60)
        self.utm_hemi = QComboBox()
        self.utm_hemi.addItem(tr("North"), True)
        self.utm_hemi.addItem(tr("South"), False)
        self.utm_e = QDoubleSpinBox()
        self.utm_e.setRange(100000.0, 900000.0)
        self.utm_e.setDecimals(2)
        self.utm_e.setGroupSeparatorShown(True)
        self.utm_n = QDoubleSpinBox()
        self.utm_n.setRange(0.0, 10000000.0)
        self.utm_n.setDecimals(2)
        self.utm_n.setGroupSeparatorShown(True)
        for w in (self.utm_zone, self.utm_e, self.utm_n):
            w.editingFinished.connect(self._on_utm)
        self.utm_hemi.activated.connect(self._on_utm)
        utm = QWidget()
        ul = QVBoxLayout(utm)
        ul.setContentsMargins(0, 0, 0, 0)
        ul.setSpacing(6)
        ul.addWidget(_pair(_Row(tr("UTM zone"), self.utm_zone),
                           _Row(tr("Hemisphere"), self.utm_hemi)))
        ul.addWidget(_pair(_Row(tr("East (m)"), self.utm_e),
                           _Row(tr("North (m)"), self.utm_n)))
        self._utm_row = card.add(utm)
        self._utm_row.words = "utm zone east north hemisphere"
        self._utm_row.expert = False

        go = _flat_button(tr("Go to these coordinates"), "geopath")
        go.clicked.connect(self._bm_call("_go_to"))
        card.add(_Row(None, go, words="go to location coordinates"))

        self.north = QDoubleSpinBox()
        self.north.setRange(-180.0, 180.0)
        self.north.setDecimals(2)
        self.north.setWrapping(True)
        self.north.setSuffix("°")
        self.north.setToolTip(tr(
            "Where true north lies, in degrees clockwise from the green (Y) "
            "axis. Turns the base map, the terrain and every geographic "
            "import under the model; the model itself does not move, so its "
            "front/right/top views and axis locks stay square."))
        self.north.editingFinished.connect(self._on_north)
        north_tool = self._tool("north", tr("Draw north"), big=False)
        north_tool.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        north_tool.setMinimumHeight(28)
        north_tool.setIconSize(QSize(18, 18))
        card.add(_Row(tr("North"), _pair(self.north, north_tool),
                      words="north angle compass"))

        straighten = _flat_button(tr("Straighten model on the map"), None,
                                  self._bm._straighten.toolTip()
                                  if self._bm is not None else "")
        straighten.clicked.connect(self._bm_call("_on_straighten"))
        card.add(_Row(None, straighten, words="straighten rotate align"))
        return card

    # ---- Base map ----------------------------------------------------------
    def _build_map(self) -> _Card:
        card = _Card("image", tr("Base map"))
        from views.tray import _wrapping_check
        self.show_map, show_row = _wrapping_check(tr("Show base map"))
        self.show_map.toggled.connect(self._on_show_map)
        card.add(_Row(None, show_row, words="show base map visible"))

        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(10, 100)
        self.opacity.setValue(100)
        try:
            from views.tray import style_slider
            style_slider(self.opacity)
        except ImportError:
            pass
        self.opacity_value = QLabel("100 %")
        self.opacity.valueChanged.connect(self._on_opacity)
        card.add(_Row(tr("Opacity"), self.opacity, value=self.opacity_value,
                      words="fade transparency"))

        self.source = QComboBox()
        self.source.activated.connect(self._on_source)
        card.add(_Row(tr("Map"), self.source,
                      words="source satellite street tiles"))

        self.zoom = QSpinBox()
        self.zoom.setRange(1, 21)
        self.zoom.setToolTip(tr("Detail of the map tiles: higher is sharper "
                                "and slower to fetch"))
        self.zoom.valueChanged.connect(self._on_zoom)
        card.add(_Row(tr("Map detail (zoom)"), self.zoom, expert=True,
                      words="zoom tiles resolution"))

        # «Remove this source»: only under a saved custom XYZ source, as
        # in the old tab.
        self.remove_source = _flat_button(tr("Remove this source"))
        self.remove_source.clicked.connect(self._on_remove_source)
        row = card.add(_Row(None, self.remove_source,
                            words="remove custom source xyz"))
        row.when = self._custom_source_selected

        self.attribution = QLabel("")
        self.attribution.setWordWrap(True)
        theme_style(self.attribution, "color:{muted}; font-size:10px;")
        card.add(_Row(None, self.attribution, words="attribution"))
        return card

    # ---- Terrain -----------------------------------------------------------
    def _build_terrain(self) -> _Card:
        card = _Card("terrain_grid", tr("Terrain"))
        card.add(_subhead(tr("Create")))
        self.terrain3d = _big_button(
            "panel_terrain", tr("From the map\n(3D)"),
            tr("Raise the base map into a 3D terrain from the elevation "
               "data of the place"), checkable=True)
        self.terrain3d.toggled.connect(self._on_terrain3d)
        create = [self.terrain3d,
                  self._tool("terrain_contours", tr("From\ncontours")),
                  self._tool("terrain_points", tr("From\npoints")),
                  self._tool("terrain_grid", tr("Grid"))]
        for btn in create:
            btn.setFixedHeight(70)
        card.add(_Row(None, _grid_of(create, 2),
                      words="create terrain 3d map contours points grid"))

        card.add(_subhead(tr("Sculpt")))
        model = [self._tool("terrain_height", tr("Heights"), big=False),
                 self._tool("terrain_deform", tr("Deform"), big=False),
                 self._tool("terrain_stamp", tr("Pad"), big=False),
                 self._tool("terrain_drape", tr("Project"), big=False),
                 self._tool("terrain_detail", tr("Detail"), big=False),
                 self._tool("terrain_flip", tr("Flip"), big=False)]
        card.add(_Row(None, _grid_of(model, 3),
                      words="model height deform stamp pad platform drape "
                            "project detail flip"))

        card.add(_subhead(tr("Analyse")))
        path = self._tool("geopath", tr("Path"), big=False)
        profile = _big_button("comp_perfil", tr("Profile"),
                              tr("Draw the terrain profile along the "
                                 "selected path in the profile panel."))
        profile.setIconSize(QSize(22, 22))
        profile.setMinimumHeight(54)
        profile.clicked.connect(self._call("_on_terrain_profile"))
        surface = _big_button("comp_terreno", tr("Surface"),
                              tr("Fill the selected closed path with the "
                                 "terrain: flat, draped or none"))
        surface.setIconSize(QSize(22, 22))
        surface.setMinimumHeight(54)
        surface.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(surface)
        menu.aboutToShow.connect(self._fill_surface_menu)
        surface.setMenu(menu)
        self._surface_menu = menu
        card.add(_Row(None, _grid_of([path, profile, surface], 3),
                      words="analyse path profile surface section"))

        profile_panel = _flat_button(tr("Show the profile panel"),
                                     "comp_perfil")
        dock = getattr(self._window, "profile_dock", None)
        if dock is not None:
            profile_panel.clicked.connect(lambda: (dock.show(), dock.raise_()))
        card.add(_Row(None, profile_panel, expert=True,
                      words="profile panel dock"))
        return card

    # ---- Survey ------------------------------------------------------------
    def _build_survey(self) -> _Card:
        card = _Card("photo_new", tr("Survey"))

        card.add(_subhead(tr("Photo mesh (drone)")))
        self.photo_mesh = QCheckBox(tr("Show"))
        self.photo_mesh.toggled.connect(self._on_photo_mesh)
        imp_mesh = _flat_button(tr("Import…"), "file_import",
                                tr("Bring in a WebODM drone survey in its "
                                   "true place, as a mesh to trace over."))
        imp_mesh.clicked.connect(self._call("_on_import_photomesh"))
        card.add(_Row(None, _pair(self.photo_mesh, imp_mesh),
                      words="photogrammetric drone webodm photo mesh"))
        self.photo_layer = QComboBox()
        self.photo_layer.setToolTip(tr(
            "Layer the survey is on. Hiding that layer hides the survey."))
        self.photo_layer.activated.connect(self._on_photo_layer)
        card.add(_Row(tr("Layer of the photo mesh"), self.photo_layer,
                      expert=True, words="photo mesh layer"))

        card.add(_subhead(tr("Reference images")))
        self.images_count = QLabel("")
        self.images_count.setWordWrap(True)
        imp_img = _flat_button(tr("Image…"), "image",
                               tr("Place a picture in the model to trace "
                                  "over."))
        imp_img.clicked.connect(self._call("_on_import_image"))
        imp_ortho = _flat_button(tr("Orthomosaic…"), "file_import",
                                 tr("Lay a GeoTIFF orthomosaic under the "
                                    "model at its true place and size, to "
                                    "trace over."))
        imp_ortho.clicked.connect(self._call("_on_import_orthophoto"))
        card.add(_Row(None, self.images_count, words="reference images"))
        card.add(_Row(None, _pair(imp_img, imp_ortho),
                      words="reference image orthomosaic geotiff plan"))

        card.add(_subhead(tr("Point clouds")))
        self.clouds = QCheckBox(tr("Show"))
        self.clouds.toggled.connect(self._on_clouds)
        imp_cloud = _flat_button(tr("Import…"), "file_import",
                                 tr("Bring in a laser scan or a "
                                    "photogrammetric point cloud to model "
                                    "over, snapping to its points."))
        imp_cloud.clicked.connect(self._call("_on_import_point_cloud"))
        card.add(_Row(None, _pair(self.clouds, imp_cloud),
                      words="point cloud las ply xyz scan"))
        self.cloud_color = QComboBox()
        for key, label in (("rgb", tr("True colour")),
                           ("elevation", tr("Elevation")),
                           ("intensity", tr("Intensity")),
                           ("single", tr("Single colour"))):
            self.cloud_color.addItem(label, key)
        self.cloud_color.activated.connect(self._on_cloud_color)
        self.cloud_size = QSpinBox()
        self.cloud_size.setRange(1, 10)
        self.cloud_size.setSuffix(" px")
        self.cloud_size.valueChanged.connect(self._on_cloud_size)
        card.add(_pair(_Row(tr("Colour"), self.cloud_color, expert=True,
                            words="point cloud colour elevation intensity"),
                       _Row(tr("Point size"), self.cloud_size, expert=True,
                            words="point size")))
        card.rows[-1].expert = True
        card.rows[-1].words = "point cloud colour elevation intensity size"
        self.cloud_remove = _flat_button(tr("Remove point clouds"))
        self.cloud_remove.clicked.connect(self._bm_call("_on_remove_clouds"))
        card.add(_Row(None, self.cloud_remove, expert=True,
                      words="remove point clouds delete"))

        card.add(_subhead(tr("Survey points")))
        survey = self._survey
        self.survey_count = QLabel("")
        self.survey_count.setWordWrap(True)
        imp_csv = _flat_button(tr("Import CSV…"), "file_import",
                               tr("Survey CSV in UTM: point, north, east, "
                                  "elevation, description"))
        clear_csv = _flat_button(tr("Clear"))
        if survey is not None:
            imp_csv.clicked.connect(lambda: (survey._on_import(), self.sync()))
            clear_csv.clicked.connect(lambda: (survey._on_clear(), self.sync()))
        card.add(_Row(None, self.survey_count, words="survey points"))
        card.add(_Row(None, _pair(imp_csv, clear_csv),
                      words="survey points csv utm total station gps"))
        kml = _flat_button(tr("Paths from KML / GeoJSON…"), "geopath",
                           tr("Bring in a KML, KMZ or GeoJSON alignment as "
                              "paths in their true place, ready to profile "
                              "or measure."))
        kml.clicked.connect(self._call("_on_import_georef"))
        card.add(_Row(None, kml, expert=True,
                      words="kml kmz geojson alignment path import"))
        return card

    # ---- Expert mode and the search ----------------------------------------
    def set_expert(self, on: bool, remember: bool = True) -> None:
        self._expert = bool(on)
        if remember:
            from PySide6.QtCore import QSettings
            QSettings().setValue(EXPERT_KEY, "1" if self._expert else "0")
        with QSignalBlocker(self.expert_btn):
            self.expert_btn.setChecked(self._expert)
        self.search.setVisible(self._expert)
        if not self._expert:
            self.search.clear()
        self._apply_filter()

    def _apply_filter(self, *_a) -> None:
        text = _plain(self.search.text().strip()) if self._expert else ""
        for card in self.cards.values():
            hits = 0
            for row in card.rows:
                expert = getattr(row, "expert", False)
                words = getattr(row, "words", None)
                show = self._expert or not expert
                when = getattr(row, "when", None)
                if when is not None and not when():
                    show = False
                if text and words is not None:
                    show = show and text in _plain(" ".join((
                        words, getattr(row, "section", ""),
                        _shown_words(row))))
                elif text:          # a sub-heading: shown with its card
                    show = False
                row.setVisible(show)
                hits += bool(show and words is not None)
            card.setVisible(not text or hits > 0)
            if text and hits:
                with QSignalBlocker(card.head):
                    card.head.setChecked(True)
                    card._on_toggle(True)
        self._coord_rows()

    def _remember_open(self, *_a) -> None:
        """The card left open, for the next start (the first open one; none
        when all are folded). Not while a search opens cards for it."""
        if self.search.text() or getattr(self, "_restoring", False):
            return
        from PySide6.QtCore import QSettings
        key = next((k for k, c in self.cards.items() if c.is_open()), "")
        QSettings().setValue(OPEN_KEY, key)

    def _card_menu(self, card) -> None:
        """Right-click on a card's header: one card at a time or several."""
        from PySide6.QtGui import QCursor
        menu = QMenu(self)
        act = menu.addAction(tr("Open one card at a time"))
        act.setCheckable(True)
        act.setChecked(self.accordion)
        act.toggled.connect(self.set_accordion)
        menu.exec(QCursor.pos())

    def set_accordion(self, on: bool) -> None:
        from PySide6.QtCore import QSettings
        self.accordion = bool(on)
        QSettings().setValue(ACCORDION_KEY, "1" if on else "0")

    def _on_card_opened(self, card) -> None:
        """Accordion: opening a card folds the others (unless searching)."""
        if not self.accordion or self.search.text():
            return
        for other in self.cards.values():
            if other is not card and other.is_open():
                other.set_open(False)

    # ---- mirror the document (from the old tab's widgets) ------------------
    def queue_sync(self) -> None:
        """Mirror the old panels once the burst of changes is over (an open
        fires several syncs in a row); a panel out of sight waits until it
        is shown."""
        if not self.isVisible():
            self._dirty = True
            return
        if self._sync_queued:
            return
        self._sync_queued = True
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self._queued_sync)

    def _queued_sync(self) -> None:
        self._sync_queued = False
        try:
            self.sync()
        except RuntimeError:            # closing: a widget already gone
            pass

    def changeEvent(self, ev) -> None:  # noqa: N802 — Qt override
        """A theme change: the slider's track is drawn from the palette
        (views.tray.style_slider), so it is drawn again."""
        super().changeEvent(ev)
        from PySide6.QtCore import QEvent
        if ev.type() == QEvent.PaletteChange and hasattr(self, "opacity"):
            from views.tray import style_slider
            style_slider(self.opacity)

    def showEvent(self, ev) -> None:    # noqa: N802 — Qt override
        super().showEvent(ev)
        if self._dirty:
            self._dirty = False
            self.sync()

    def sync(self) -> None:
        """Copy the state the old Base map tab shows (it reads the document)
        into these controls, signals blocked: a passive mirror."""
        self._dirty = False
        bm = self._bm
        widgets = (self.coord_mode, self.lat, self.lon, self.utm_zone,
                   self.utm_hemi, self.utm_e, self.utm_n, self.north,
                   self.show_map, self.opacity, self.source, self.zoom,
                   self.terrain3d, self.photo_mesh, self.photo_layer,
                   self.clouds, self.cloud_color, self.cloud_size)
        blockers = [QSignalBlocker(w) for w in widgets]
        if bm is not None:
            self.coord_mode.setCurrentIndex(bm._coord_mode.currentIndex())
            for mine, theirs in ((self.lat, bm._lat), (self.lon, bm._lon),
                                 (self.utm_e, bm._utm_e),
                                 (self.utm_n, bm._utm_n),
                                 (self.north, bm._north)):
                mine.setValue(theirs.value())
            self.utm_zone.setValue(bm._utm_zone.value())
            self.utm_hemi.setCurrentIndex(bm._utm_hemi.currentIndex())
            self.show_map.setChecked(bm._show.isChecked())
            self.opacity.setValue(bm._opacity.value())
            self.opacity_value.setText(f"{bm._opacity.value()} %")
            self.source.clear()
            for i in range(bm._source.count()):
                self.source.addItem(bm._source.itemText(i),
                                    bm._source.itemData(i))
            self.source.setCurrentIndex(bm._source.currentIndex())
            self.zoom.setValue(bm._zoom.value())
            self.attribution.setText(bm._attribution.text())
            self.terrain3d.setChecked(bm._terrain3d.isChecked())
            self.photo_mesh.setEnabled(bm._photo_mesh.isEnabled())
            self.photo_mesh.setChecked(bm._photo_mesh.isChecked())
            self.photo_layer.clear()
            for i in range(bm._photo_layer.count()):
                self.photo_layer.addItem(bm._photo_layer.itemText(i))
            self.photo_layer.setCurrentIndex(bm._photo_layer.currentIndex())
            self.photo_layer.setEnabled(bm._photo_layer.isEnabled())
            for mine, theirs in ((self.clouds, bm._clouds),
                                 (self.cloud_color, bm._cloud_color),
                                 (self.cloud_size, bm._cloud_size),
                                 (self.cloud_remove, bm._cloud_remove)):
                mine.setEnabled(theirs.isEnabled())
            self.clouds.setChecked(bm._clouds.isChecked())
            self.cloud_color.setCurrentIndex(bm._cloud_color.currentIndex())
            self.cloud_size.setValue(bm._cloud_size.value())
        scene = getattr(getattr(self._window, "viewport", None), "scene",
                        None)
        images = len(getattr(scene, "image_planes", None) or ())
        self.images_count.setText(
            tr("No reference images in the model") if not images else
            tr("{n} reference images in the model", n=images))
        points = len(getattr(scene, "geo_points", None) or ())
        self.survey_count.setText(tr("{n} points loaded", n=points))
        del blockers
        self._apply_filter()

    def on_scene_changed(self) -> None:
        self.queue_sync()

    # ---- hand-offs to the old tab's code -----------------------------------
    def _coord_rows(self) -> None:
        """One frame of coordinates at a time: the other one's row goes
        (the search may have hidden the shown one too; that stays)."""
        utm = self.coord_mode.currentData() == "utm"
        (self._geo_row if utm else self._utm_row).setVisible(False)

    def _on_coord_mode(self, index: int) -> None:
        if self._bm is not None:
            self._bm._coord_mode.setCurrentIndex(index)   # its own slot runs
        self.sync()
        self._apply_filter()

    def _on_latlon(self) -> None:
        if self._bm is None:
            return
        self._bm._lat.setValue(self.lat.value())
        self._bm._lon.setValue(self.lon.value())
        self._bm._sync_utm_from_ll()
        self.sync()

    def _on_utm(self, *_a) -> None:
        if self._bm is None:
            return
        self._bm._utm_zone.setValue(self.utm_zone.value())
        self._bm._utm_hemi.setCurrentIndex(self.utm_hemi.currentIndex())
        self._bm._utm_e.setValue(self.utm_e.value())
        self._bm._utm_n.setValue(self.utm_n.value())
        self._bm._sync_ll_from_utm()
        self.sync()

    def _on_north(self) -> None:
        if self._bm is None:
            return
        self._bm._north.setValue(self.north.value())
        self._bm._on_north_edited()

    def _on_show_map(self, on: bool) -> None:
        if self._bm is not None:
            self._bm._show.setChecked(on)        # → _on_toggle_visible

    def _on_opacity(self, value: int) -> None:
        self.opacity_value.setText(f"{value} %")
        if self._bm is not None:
            self._bm._opacity.setValue(value)    # → _on_opacity_changed

    def _on_source(self, index: int) -> None:
        if self._bm is not None:
            self._bm._source.setCurrentIndex(index)  # → _on_source_changed
            self.sync()

    def _on_zoom(self, value: int) -> None:
        if self._bm is not None:
            self._bm._zoom.setValue(value)       # → _on_zoom_changed

    def _on_terrain3d(self, on: bool) -> None:
        if self._bm is not None:
            self._bm._terrain3d.setChecked(on)   # → set_terrain_enabled

    def _custom_source_selected(self) -> bool:
        bm = self._bm
        return bm is not None and \
            bm._source.currentData() in bm._custom_entries

    def _on_remove_source(self) -> None:
        if self._bm is not None:
            self._bm._remove_current_custom()
            self.sync()

    def _surface_paths(self) -> list:
        from georef.geopath import GeoPath
        scene = getattr(getattr(self._window, "viewport", None), "scene",
                        None)
        return [p for p in (getattr(scene, "selection", None) or ())
                if isinstance(p, GeoPath) and len(p.points) >= 3]

    def _fill_surface_menu(self) -> None:
        """The three fills, or why there is nothing to fill: they act on
        the selected closed paths only."""
        menu = self._surface_menu
        menu.clear()
        have = bool(self._surface_paths())
        if not have:
            hint = menu.addAction(tr("Select a closed path first"))
            hint.setEnabled(False)
            menu.addSeparator()
        for text, mode in ((tr("Flat (single slope)"), "flat"),
                           (tr("Draped (follow relief)"), "draped"),
                           (tr("None (line only)"), None)):
            act = menu.addAction(text, lambda m=mode: self._set_surface(m))
            act.setEnabled(have)

    def _set_surface(self, mode) -> None:
        fn = getattr(self._window, "_on_set_surface", None)
        if callable(fn):
            fn(mode)

    def _on_photo_mesh(self, on: bool) -> None:
        if self._bm is not None:
            self._bm._photo_mesh.setChecked(on)

    def _on_photo_layer(self, index: int) -> None:
        if self._bm is not None:
            self._bm._photo_layer.setCurrentIndex(index)

    def _on_clouds(self, on: bool) -> None:
        if self._bm is not None:
            self._bm._clouds.setChecked(on)

    def _on_cloud_color(self, index: int) -> None:
        if self._bm is not None:
            self._bm._cloud_color.setCurrentIndex(index)

    def _on_cloud_size(self, value: int) -> None:
        if self._bm is not None:
            self._bm._cloud_size.setValue(value)
