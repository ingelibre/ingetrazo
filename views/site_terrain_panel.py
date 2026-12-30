"""«Site and terrain»: the location, the base map, the terrain and the
survey in one side tab.

The terrain lived in two places that did not talk to each other: the old
«Terrain» tab (``views.tray.BaseMapPanel``: location, map, a lone «3D
terrain» box, the drone survey and the point clouds in one long list) and
the Terrain toolbar / Draw ▸ Terrain (the terrain tools), with the terrain
profile and the terrain surface elsewhere again. This tab puts them
together by task, in four sections:

* Location — search a place, the coordinates, north, straighten the model.
* Base map — show it, how faded, which source and how sharp.
* Terrain — create (from the map, from contours, from points, a grid),
  shape (height, deform, pad, drape, detail, flip), analyse (path,
  profile, surface).
* Survey — the drone's photo mesh, reference images, point clouds and
  surveyed points.

The look is the Render tab's (plugins/render_blender.py): sections that
fold with a click on their title (``views.fold_section.FoldSection``, the
same widget), labels on the left and fields on the right in compact rows,
plain check boxes and the theme's own buttons. Several sections can be open
at once. The **Expert** switch at the top adds the finer settings and a
search box over every setting.

The old ``BaseMapPanel`` (and ``SurveyPointsPanel``) stay alive, hidden
inside this panel, as the code behind it: their widgets hold the state, their
slots do the work, and ``GeorefTray.base_map`` / ``.survey`` keep pointing at
them for one or two releases, so extensions and tests that reach them keep
working. This panel writes into their widgets and calls their slots, and
mirrors them back (``sync``) whenever they say something changed.
"""
from __future__ import annotations

import unicodedata

from PySide6.QtCore import QSettings, QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QPushButton, QScrollArea, QSizePolicy, QSlider,
    QSpinBox, QToolButton, QVBoxLayout, QWidget)

from core.i18n import tr
from views.fold_section import FoldSection, WrapLabel, narrow, wrapping_form
from views.icons import tool_icon
from views.theme import style as theme_style

#: Settings (QSettings): a section's open state is kept under
#: ``site_terrain/open_<key>`` (FoldSection), Expert mode under
#: EXPERT_KEY. OPEN_KEY is the one card 0.6.5's first build remembered.
PREFIX = "site_terrain/"
OPEN_KEY = PREFIX + "open_card"
EXPERT_KEY = PREFIX + "expert"
CARDS = ("location", "map", "terrain", "survey")

#: Hints and the attribution: the panels' small muted text.
_HINT_SHEET = "color:{muted}; font-size:11px;"


def _plain(text: str) -> str:
    """Lower case, accents off: «Nubes» finds «nube», «ubicacion» finds
    «Ubicación»."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _texts(widget: QWidget) -> list:
    """What a widget SAYS in the language in use — labels, buttons, the
    chosen entry, tips — so the search works in any language."""
    from PySide6.QtWidgets import QAbstractButton
    parts = []
    for w in [widget] + widget.findChildren(QWidget):
        if isinstance(w, (QLabel, QAbstractButton)):
            parts.append(w.text())
        elif isinstance(w, QComboBox):
            parts.append(w.currentText())
        parts.append(w.toolTip())
    return [p for p in parts if p]


def _initial_open() -> set:
    """The sections open on the first start of this tab. A build of 0.6.5
    that kept one open card: that one. Else from the old «Terrain» tab:
    its Base map section open → Location and Base map; its Survey points
    open → Survey. The Terrain section (new) opens too. The old keys
    stay, so an older version still finds them."""
    st = QSettings()
    if st.contains(OPEN_KEY):
        one = str(st.value(OPEN_KEY, "") or "")
        return {one} if one in CARDS else set()
    folded = lambda name: str(  # noqa: E731
        st.value(f"tray/collapsed/{name}", "0")) == "1"
    opened = {"terrain"}
    if not folded("BaseMapPanel"):
        opened |= {"location", "map"}
    if not folded("SurveyPointsPanel"):
        opened.add("survey")
    return opened


# ---- building blocks ---------------------------------------------------------
class _Entry:
    """One row of a section's form: its field (a widget, or a row of them),
    its label, whether it is an Expert setting, the words the search finds
    it by, the sub-heading it is under and ``when``: a condition for it to
    show at all (the frame of coordinates in use, a custom source)."""

    def __init__(self, field, label, expert, words, section, when,
                 subhead=False) -> None:
        self.field = field
        self.label = label
        self.expert = expert
        self.words = words
        self.section = section
        self.when = when
        self.subhead = subhead

    def text(self) -> str:
        return " ".join([self.words, self.section, self.label or ""]
                        + _texts(self.field))


class _Card(FoldSection):
    """A section of the tab: the Render tab's folding section, with a form
    in it (labels left, fields right; label above the field when narrow)."""

    def __init__(self, key: str, title: str, default_open: bool) -> None:
        super().__init__(title, PREFIX + "open_" + key, None, default_open)
        self.key = key
        self.head = self.header
        self.form = wrapping_form(self.body)
        self.rows: list[_Entry] = []
        self._section = ""
        self._quiet = False

    def add(self, field: QWidget, label: str | None = None, *,
            expert: bool = False, words: str = "", when=None) -> QWidget:
        if label:
            self.form.addRow(label, field)
        else:
            self.form.addRow(field)
        self.rows.append(_Entry(field, label, expert, words, self._section,
                                when))
        return field

    def subhead(self, text: str) -> QLabel:
        """A group's name in a section, bold as the section titles."""
        label = QLabel(text)
        label.setStyleSheet("font-weight: bold;")
        self.form.addRow(label)
        self._section = text
        self.rows.append(_Entry(label, None, False, "", text, None,
                                subhead=True))
        return label

    def set_row_visible(self, entry: _Entry, on: bool) -> None:
        self.form.setRowVisible(entry.field, on)

    def is_open(self) -> bool:
        return self.head.isChecked()

    def show_quietly(self, on: bool) -> None:
        """Open or fold it for the search, without remembering that."""
        self._quiet = True
        try:
            self.head.setChecked(on)
        finally:
            self._quiet = False

    def _toggled(self, on: bool) -> None:
        if self._quiet:
            self._show(on)
        else:
            super()._toggled(on)


def _icon(button, key: str) -> None:
    """The icon, tagged so a theme change repaints it in the new ink
    (views.theme._redraw_icons)."""
    button.setIcon(tool_icon(key))
    button.setProperty("icon_key", key)


def _tool_button(icon_key: str, text: str, tip: str = "",
                 checkable: bool = False) -> QToolButton:
    """A compact tool button: the theme's own, its icon over a short name
    in small type (the toolbar's look, not a big card button)."""
    btn = QToolButton()
    _icon(btn, icon_key)
    btn.setIconSize(QSize(22, 22))
    btn.setText(text)
    btn.setToolTip(tip or text.replace("\n", " "))
    btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
    btn.setCheckable(checkable)
    btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    font = btn.font()
    if font.pointSizeF() > 0:
        font.setPointSizeF(font.pointSizeF() * 0.9)
        btn.setFont(font)
    # Long names (Russian, Vietnamese…) must not widen the tray past its
    # 240 px floor: the button narrows, its tooltip keeps the name.
    btn.setMinimumWidth(48)
    return btn


def _button(text: str, icon_key: str | None = None,
            tip: str = "") -> QPushButton:
    """A plain button of the theme, as the Render tab's."""
    btn = QPushButton(text)
    if icon_key:
        _icon(btn, icon_key)
    btn.setToolTip(tip or text)
    btn.setAutoDefault(False)
    btn.setMinimumWidth(40)
    btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    return btn


def _grid_of(buttons, columns: int) -> QWidget:
    box = QWidget()
    grid = QGridLayout(box)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(3)
    for i, btn in enumerate(buttons):
        grid.addWidget(btn, i // columns, i % columns)
    for c in range(columns):
        grid.setColumnStretch(c, 1)
    # One height for the whole grid: a one-line name beside a two-line one
    # made a shorter button.
    tall = max(b.sizeHint().height() for b in buttons)
    for btn in buttons:
        btn.setMinimumHeight(tall)
    return box


def _row(*widgets, stretch=None) -> QWidget:
    """Widgets side by side in one row of a form."""
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    for i, w in enumerate(widgets):
        lay.addWidget(w, (stretch or [1] * len(widgets))[i])
    return box


# ---- the panel ---------------------------------------------------------------
class SiteTerrainPanel(QWidget):
    """The «Site and terrain» tab. ``window`` is the main window;
    ``base_map`` / ``survey`` the old Base map and Survey points panels
    whose code the controls reuse (the window's own when not given).
    ``title``: show the panel's name over it (a dock's header already does
    in the window)."""

    def __init__(self, window=None, base_map=None, survey=None,
                 title: bool = False) -> None:
        super().__init__()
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
        self._before_search: dict | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Top: the Expert switch (as Render Studio's «Expert mode»); in
        # Expert, a search over every row.
        top = QHBoxLayout()
        top.setContentsMargins(8, 6, 8, 2)
        if title:
            name = QLabel(tr("Site and terrain"))
            name.setStyleSheet("font-weight: bold;")
            top.addWidget(name, 1)
        else:
            top.addStretch(1)
        self.expert_btn = QToolButton()
        self.expert_btn.setText(tr("Expert"))
        _icon(self.expert_btn, "panel_options")
        self.expert_btn.setIconSize(QSize(16, 16))
        self.expert_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.expert_btn.setCheckable(True)
        self.expert_btn.setAutoRaise(True)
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
        find_row.setContentsMargins(8, 2, 8, 2)
        find_row.addWidget(self.search)
        outer.addLayout(find_row)

        content = QWidget()
        content.setMinimumWidth(0)
        self._stack = QVBoxLayout(content)
        self._stack.setContentsMargins(8, 6, 8, 8)       # the Render tab's
        opened = None
        st = QSettings()
        if not any(st.contains(PREFIX + "open_" + k) for k in CARDS):
            opened = _initial_open()
        self.cards: dict[str, _Card] = {}
        for key, title_text, build in (
                ("location", tr("Location"), self._build_location),
                ("map", tr("Base map"), self._build_map),
                ("terrain", tr("Terrain"), self._build_terrain),
                ("survey", tr("Survey"), self._build_survey)):
            card = _Card(key, title_text,
                         default_open=(opened is None or key in opened))
            build(card)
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
        # Never wider than the tray: the controls shrink instead (#181).
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll, 1)
        self._content = content

        self.set_expert(str(QSettings().value(EXPERT_KEY, "0")) == "1",
                        remember=False)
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

    def _tool(self, key: str, text: str):
        """A button for a terrain tool: it triggers the window's own action
        (the Terrain toolbar's and Draw ▸ Terrain's), so the tool, its
        status-bar hint and its shortcut are the same, and it is lit while
        that tool is the active one, as on the toolbar."""
        act = self._action(key)
        tip = act.statusTip() if act is not None else ""
        btn = _tool_button(key, text, tip)
        if act is None:
            btn.setEnabled(False)
            return btn
        if act.isCheckable():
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

    # ---- Location ----------------------------------------------------------
    def _build_location(self, card: _Card) -> None:
        find = _button(tr("Search a place…"), "zoom",
                       tr("Find the site on the map by name or by pointing "
                          "at it, and draw the area to capture"))
        find.clicked.connect(self._bm_call("_open_locator"))
        card.add(find, words="search find place locator")

        # Coordinates: lat/lon or UTM, one frame at a time, as the old tab.
        self.coord_mode = QComboBox()
        self.coord_mode.addItem(tr("Geographic (lat/lon)"), "geo")
        self.coord_mode.addItem(tr("UTM WGS84"), "utm")
        self.coord_mode.currentIndexChanged.connect(self._on_coord_mode)
        card.add(self.coord_mode, tr("Coordinates:"),
                 words="geographic utm wgs84")

        geo = lambda: self.coord_mode.currentData() != "utm"  # noqa: E731
        utm = lambda: self.coord_mode.currentData() == "utm"  # noqa: E731
        self.lat = QDoubleSpinBox()
        self.lat.setRange(-85.0, 85.0)
        self.lat.setDecimals(6)
        self.lon = QDoubleSpinBox()
        self.lon.setRange(-180.0, 180.0)
        self.lon.setDecimals(6)
        for box in (self.lat, self.lon):
            box.editingFinished.connect(self._on_latlon)
        card.add(self.lat, tr("Latitude:"), words="latitude", when=geo)
        card.add(self.lon, tr("Longitude:"), words="longitude", when=geo)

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
        card.add(_row(self.utm_zone, self.utm_hemi), tr("UTM zone:"),
                 words="utm zone hemisphere", when=utm)
        card.add(self.utm_e, tr("UTM E:"), words="utm east", when=utm)
        card.add(self.utm_n, tr("UTM N:"), words="utm north", when=utm)

        go = _button(tr("Go to these coordinates"), "geopath")
        go.clicked.connect(self._bm_call("_go_to"))
        card.add(go, words="go to location coordinates")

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
        north_tool = _button(tr("Draw north"), "north")
        act = self._action("north")
        if act is not None:
            north_tool.setToolTip(act.statusTip() or north_tool.text())
            north_tool.clicked.connect(act.trigger)
        else:
            north_tool.setEnabled(False)
        card.add(_row(self.north, north_tool), tr("North:"),
                 words="north angle compass")

        straighten = _button(tr("Straighten model on the map"), None,
                             self._bm._straighten.toolTip()
                             if self._bm is not None else "")
        straighten.clicked.connect(self._bm_call("_on_straighten"))
        card.add(straighten, words="straighten rotate align")
        narrow(self.coord_mode, self.lat, self.lon, self.utm_zone,
               self.utm_hemi, self.utm_e, self.utm_n, self.north)

    # ---- Base map ----------------------------------------------------------
    def _build_map(self, card: _Card) -> None:
        self.show_map = QCheckBox(tr("Show base map"))
        self.show_map.toggled.connect(self._on_show_map)
        card.add(self.show_map, words="show base map visible")

        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(10, 100)
        self.opacity.setValue(100)
        from views.tray import style_slider
        style_slider(self.opacity)
        self.opacity_value = QLabel("100 %")
        self.opacity.valueChanged.connect(self._on_opacity)
        card.add(_row(self.opacity, self.opacity_value, stretch=[1, 0]),
                 tr("Opacity:"), words="fade transparency")

        self.source = QComboBox()
        self.source.activated.connect(self._on_source)
        card.add(self.source, tr("Source:"),
                 words="source satellite street tiles map")

        self.zoom = QSpinBox()
        self.zoom.setRange(1, 21)
        self.zoom.setToolTip(tr("Detail of the map tiles: higher is sharper "
                                "and slower to fetch"))
        self.zoom.valueChanged.connect(self._on_zoom)
        card.add(self.zoom, tr("Zoom:"), expert=True,
                 words="zoom tiles resolution detail")

        # «Remove this source»: only under a saved custom XYZ source, as
        # in the old tab.
        self.remove_source = _button(tr("Remove this source"))
        self.remove_source.clicked.connect(self._on_remove_source)
        card.add(self.remove_source, words="remove custom source xyz",
                 when=self._custom_source_selected)

        self.attribution = WrapLabel("")
        theme_style(self.attribution, "color:{muted}; font-size:10px;")
        card.add(self.attribution, words="attribution")
        narrow(self.show_map, self.source, self.zoom)

    # ---- Terrain -----------------------------------------------------------
    def _build_terrain(self, card: _Card) -> None:
        card.subhead(tr("Create"))
        self.terrain3d = _tool_button(
            "panel_terrain", tr("From the map\n(3D)"),
            tr("Raise the base map into a 3D terrain from the elevation "
               "data of the place"), checkable=True)
        self.terrain3d.toggled.connect(self._on_terrain3d)
        create = [self.terrain3d,
                  self._tool("terrain_contours", tr("From\ncontours")),
                  self._tool("terrain_points", tr("From\npoints")),
                  self._tool("terrain_grid", tr("Grid"))]
        card.add(_grid_of(create, 2),
                 words="create terrain 3d map contours points grid")

        card.subhead(tr("Sculpt"))
        model = [self._tool("terrain_height", tr("Heights")),
                 self._tool("terrain_deform", tr("Deform")),
                 self._tool("terrain_stamp", tr("Pad")),
                 self._tool("terrain_drape", tr("Project")),
                 self._tool("terrain_detail", tr("Detail")),
                 self._tool("terrain_flip", tr("Flip"))]
        card.add(_grid_of(model, 3),
                 words="model height deform stamp pad platform drape "
                       "project detail flip")

        card.subhead(tr("Analyse"))
        path = self._tool("geopath", tr("Path"))
        profile = _tool_button("comp_perfil", tr("Profile"),
                               tr("Draw the terrain profile along the "
                                  "selected path in the profile panel."))
        profile.clicked.connect(self._call("_on_terrain_profile"))
        surface = _tool_button("comp_terreno", tr("Surface"),
                               tr("Fill the selected closed path with the "
                                  "terrain: flat, draped or none"))
        surface.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(surface)
        menu.aboutToShow.connect(self._fill_surface_menu)
        surface.setMenu(menu)
        self._surface_menu = menu
        card.add(_grid_of([path, profile, surface], 3),
                 words="analyse path profile surface section")

        profile_panel = _button(tr("Show the profile panel"), "comp_perfil")
        dock = getattr(self._window, "profile_dock", None)
        if dock is not None:
            profile_panel.clicked.connect(lambda: (dock.show(), dock.raise_()))
        card.add(profile_panel, expert=True, words="profile panel dock")

    # ---- Survey ------------------------------------------------------------
    def _build_survey(self, card: _Card) -> None:
        card.subhead(tr("Photo mesh (drone)"))
        self.photo_mesh = QCheckBox(tr("Show"))
        self.photo_mesh.toggled.connect(self._on_photo_mesh)
        imp_mesh = _button(tr("Import…"), "file_import",
                           tr("Bring in a WebODM drone survey in its true "
                              "place, as a mesh to trace over."))
        imp_mesh.clicked.connect(self._call("_on_import_photomesh"))
        card.add(_row(self.photo_mesh, imp_mesh),
                 words="photogrammetric drone webodm photo mesh")
        self.photo_layer = QComboBox()
        self.photo_layer.setToolTip(tr(
            "Layer the survey is on. Hiding that layer hides the survey."))
        self.photo_layer.activated.connect(self._on_photo_layer)
        card.add(self.photo_layer, tr("Layer:"), expert=True,
                 words="photo mesh layer")

        card.subhead(tr("Reference images"))
        self.images_count = WrapLabel("")
        theme_style(self.images_count, _HINT_SHEET)
        card.add(self.images_count, words="reference images")
        imp_img = _button(tr("Image…"), "image",
                          tr("Place a picture in the model to trace over."))
        imp_img.clicked.connect(self._call("_on_import_image"))
        imp_ortho = _button(tr("Orthomosaic…"), "file_import",
                            tr("Lay a GeoTIFF orthomosaic under the model at "
                               "its true place and size, to trace over."))
        imp_ortho.clicked.connect(self._call("_on_import_orthophoto"))
        card.add(_row(imp_img, imp_ortho),
                 words="reference image orthomosaic geotiff plan")

        card.subhead(tr("Point clouds"))
        self.clouds = QCheckBox(tr("Show"))
        self.clouds.toggled.connect(self._on_clouds)
        imp_cloud = _button(tr("Import…"), "file_import",
                            tr("Bring in a laser scan or a photogrammetric "
                               "point cloud to model over, snapping to its "
                               "points."))
        imp_cloud.clicked.connect(self._call("_on_import_point_cloud"))
        card.add(_row(self.clouds, imp_cloud),
                 words="point cloud las ply xyz scan")
        self.cloud_color = QComboBox()
        for key, label in (("rgb", tr("True colour")),
                           ("elevation", tr("Elevation")),
                           ("intensity", tr("Intensity")),
                           ("single", tr("Single colour"))):
            self.cloud_color.addItem(label, key)
        self.cloud_color.activated.connect(self._on_cloud_color)
        card.add(self.cloud_color, tr("Colour:"), expert=True,
                 words="point cloud colour elevation intensity")
        # The old tab's slider, drag and all: the press and the release go
        # to it, so a drag here is its one undo step too.
        self.cloud_size = QSlider(Qt.Horizontal)
        self.cloud_size.setRange(1, 10)
        self.cloud_size.setPageStep(2)
        from views.tray import style_slider
        style_slider(self.cloud_size)
        self.cloud_size_value = QLabel("2 px")
        self.cloud_size.sliderPressed.connect(
            self._bm_call("_on_cloud_size_press"))
        self.cloud_size.valueChanged.connect(self._on_cloud_size)
        self.cloud_size.sliderReleased.connect(
            self._bm_call("_on_cloud_size_release"))
        card.add(_row(self.cloud_size, self.cloud_size_value, stretch=[1, 0]),
                 tr("Size:"), expert=True, words="point size")
        # The Georef tray's «Snap to points» (#1920).
        self.cloud_snap = QCheckBox(tr("Snap to points"))
        self.cloud_snap.setToolTip(tr("Snap to the points of point clouds."))
        self.cloud_snap.toggled.connect(self._on_cloud_snap)
        card.add(self.cloud_snap, expert=True,
                 words="point cloud snap inference")
        self.cloud_remove = _button(tr("Remove point clouds"))
        self.cloud_remove.clicked.connect(self._bm_call("_on_remove_clouds"))
        card.add(self.cloud_remove, expert=True,
                 words="remove point clouds delete")
        # A linked cloud whose file could not be opened (the old tab's
        # «Relocate…», #1920): shown, outside expert mode too, only while
        # there is one.
        self.cloud_links = WrapLabel("")
        theme_style(self.cloud_links, _HINT_SHEET)
        card.add(self.cloud_links, words="linked point cloud copc missing",
                 when=self._cloud_link_lost)
        self.cloud_relocate = _button(tr("Relocate…"), "file_import", tr(
            "Find the file of a linked point cloud that was moved or "
            "renamed, or is on another computer."))
        self.cloud_relocate.clicked.connect(self._on_cloud_relocate)
        card.add(self.cloud_relocate,
                 words="relocate linked point cloud copc missing file",
                 when=self._cloud_link_lost)

        card.subhead(tr("Survey points"))
        survey = self._survey
        self.survey_count = WrapLabel("")
        theme_style(self.survey_count, _HINT_SHEET)
        card.add(self.survey_count, words="survey points")
        imp_csv = _button(tr("Import CSV…"), "file_import",
                          tr("Survey CSV in UTM: point, north, east, "
                             "elevation, description"))
        clear_csv = _button(tr("Clear"))
        if survey is not None:
            imp_csv.clicked.connect(lambda: (survey._on_import(), self.sync()))
            clear_csv.clicked.connect(lambda: (survey._on_clear(), self.sync()))
        card.add(_row(imp_csv, clear_csv),
                 words="survey points csv utm total station gps")
        kml = _button(tr("Paths from KML / GeoJSON…"), "geopath",
                      tr("Bring in a KML, KMZ or GeoJSON alignment as paths "
                         "in their true place, ready to profile or "
                         "measure."))
        kml.clicked.connect(self._call("_on_import_georef"))
        card.add(kml, expert=True,
                 words="kml kmz geojson alignment path import")
        narrow(self.photo_mesh, self.photo_layer, self.clouds,
               self.cloud_color)

    # ---- Expert mode and the search ----------------------------------------
    def set_expert(self, on: bool, remember: bool = True) -> None:
        self._expert = bool(on)
        if remember:
            QSettings().setValue(EXPERT_KEY, "1" if self._expert else "0")
        with QSignalBlocker(self.expert_btn):
            self.expert_btn.setChecked(self._expert)
        self.search.setVisible(self._expert)
        if not self._expert:
            self.search.clear()
        self._apply_filter()

    def _apply_filter(self, *_a) -> None:
        text = _plain(self.search.text().strip()) if self._expert else ""
        if text and self._before_search is None:
            self._before_search = {k: c.is_open()
                                   for k, c in self.cards.items()}
        for card in self.cards.values():
            hits = 0
            for row in card.rows:
                show = self._expert or not row.expert
                if row.when is not None and not row.when():
                    show = False
                if text:
                    show = show and not row.subhead and \
                        text in _plain(row.text())
                card.set_row_visible(row, show)
                hits += bool(show)
            card.setVisible(not text or hits > 0)
            if text and hits:
                card.show_quietly(True)
        if not text and self._before_search is not None:
            # The search is over: the sections as they were before it.
            for key, was in self._before_search.items():
                self.cards[key].show_quietly(was)
            self._before_search = None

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
        """A theme change: the sliders' tracks are drawn from the palette
        (views.tray.style_slider), so they are drawn again."""
        super().changeEvent(ev)
        from PySide6.QtCore import QEvent
        if ev.type() == QEvent.PaletteChange and hasattr(self, "opacity"):
            from views.tray import style_slider
            style_slider(self.opacity)
            if hasattr(self, "cloud_size"):
                style_slider(self.cloud_size)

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
                   self.clouds, self.cloud_color, self.cloud_size,
                   self.cloud_snap)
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
                                 (self.cloud_snap, bm._cloud_snap),
                                 (self.cloud_remove, bm._cloud_remove)):
                mine.setEnabled(theirs.isEnabled())
            self.clouds.setChecked(bm._clouds.isChecked())
            self.cloud_color.setCurrentIndex(bm._cloud_color.currentIndex())
            self.cloud_size.setValue(bm._cloud_size.value())
            self.cloud_size_value.setText(f"{bm._cloud_size.value()} px")
            self.cloud_snap.setChecked(bm._cloud_snap.isChecked())
            self.cloud_links.setText(bm._cloud_links.text())
            self.cloud_relocate.setEnabled(bm._cloud_relocate.isEnabled())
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

    def _cloud_link_lost(self) -> bool:
        """Whether a linked cloud's file could not be opened."""
        bm = self._bm
        return bm is not None and bm._cloud_relocate.isEnabled()

    def _on_cloud_relocate(self) -> None:
        if self._bm is not None:
            self._bm._on_relocate_cloud()
        self.sync()

    # ---- hand-offs to the old tab's code -----------------------------------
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
        self.cloud_size_value.setText(f"{value} px")
        if self._bm is not None:
            self._bm._cloud_size.setValue(value)  # → _on_cloud_size_changed

    def _on_cloud_snap(self, on: bool) -> None:
        if self._bm is not None:
            self._bm._cloud_snap.setChecked(on)
