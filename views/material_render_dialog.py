# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""«Material for the render…» (#194, #1063): how a named material answers
light in Render with Blender, beyond the six finishes.

The finish stays the starting point — chosen here, in a gallery that takes the
sliders' place and shows what each looks like, or guessed from the name — and each slider adjusts one
channel of it. In sight are the ones that make that finish (core.finish.MAIN):
a velvet's sheen, a curtain's translucency; the rest fold under «Advanced». A
row that only means something with another one shows under it when it does:
the refraction index of what is transparent, the colour of what glows. A ball
previews the result (views.material_preview). A mark on each slider is the
finish's own value, so the user sees how far they moved from it, and a double
click goes back to it. Only the channels the user touched and left away from
the finish are kept (``Material.render``); «Reset to the finish» drops them.

The ball can be a cube, its corner, a cloth, a floor or a room instead
(views.preview_shapes): what is best to judge this material on. The choice is the
user's, not the material's: the next one opens on the same shape.

Any material takes maps too (core.material_maps): «Load PBR textures…» tells
them apart by their file names, and each has a card in «Maps», which folds at
the end of «Advanced». A plain colour wears a picture of itself while it has
any.
A map says its channel point by point, so its slider rests — but for the
relief's, which becomes the normal map's strength.
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QFontMetrics, QImageReader
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)

from core import finish as fin
from core import material_maps
from core.i18n import tr
from core.texture import tinted_texture
from views.filedialogs import file_dialogs
from views.material_preview import MaterialPreview
from views.material_widgets import (FinishBox, FinishGallery, FitScroll,
                                    FoldBar, MapCard, MarkedSlider,
                                    ShapePicker)
from views.popup_room import room_for


# Each row: channel, label, slider scale (stored value × scale = slider
# int), shown decimals, suffix, and whether the slider runs backwards
# (reflection is the roughness turned round).
_ROWS = (
    ("roughness", "Reflection", 100, 0, " %", True),
    ("metallic", "Metallic", 100, 0, " %", False),
    ("transmission", "Transparency", 100, 0, " %", False),
    ("ior", "Refraction index", 100, 2, "", False),
    ("bump", "Relief", 100, 0, " %", False),
    ("brushed", "Brushing", 100, 0, " %", False),
    ("sheen", "Sheen", 100, 0, " %", False),
    ("sheen_roughness", "Sheen softness", 100, 0, " %", False),
    ("translucency", "Translucency", 100, 0, " %", False),
    ("emission", "Own light", 2, 1, "", False),
    ("emission_k", "Light colour", 0.01, 0, " K", False),
    ("coat", "Varnish", 100, 0, " %", False),
    ("coat_roughness", "Varnish roughness", 100, 0, " %", False),
    ("specular", "Specular", 100, 0, " %", False),
    ("edge_radius", "Edge rounding", 2000, 1, " mm", False),
)

#: How many of a suffix's units one of the stored value is.
_UNITS = {" %": 100.0, " mm": 1000.0}

#: A row that only means something while another channel is above zero: it
#: shows under that one's, a step in.
_NEEDS = {"ior": "transmission", "emission_k": "emission",
          "coat_roughness": "coat", "sheen_roughness": "sheen",
          "thin": "transmission", "own_light": "emission"}

#: The switches: a tick under the slider they go with, and what they do.
_SWITCHES = (
    ("thin", "Thin sheet",
     "A pane: the sun comes in through it. Unticked, a solid block that "
     "bends the light."),
    ("own_light", "Light of its own colour",
     "It shines in the material's colour, or shows its picture lit up, like "
     "a screen."),
)


#: What the texture cache puts before a picture's name.
_DIGEST = re.compile(r"^(?:[0-9a-f]{16}-)+")

#: The maps' cards, in order.
_MAPS = (("normal", "Normal map"), ("roughness", "Roughness"),
         ("metallic", "Metallic"), ("opacity", "Opacity"))

_PBR_HINT = ("The relief, roughness, metal and cut-out of the surface. Its "
             "base colour (albedo, diffuse) is the material's own colour or "
             "picture.")

#: Where the shape the user last previewed on is kept.
_SHAPE_KEY = "material_render/shape"

_PICTURES = ("Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp);;"
             "All files (*)")


class MaterialRenderDialog(QDialog):
    """Edits a copy of one material's finish and adjustments; read the
    result from :meth:`finish`, :meth:`render`, :meth:`maps` and
    :meth:`picture`."""

    def __init__(self, name: str, finish, render, guessed: str,
                 parent=None, *, color=None, texture=None,
                 opacity=None, maps=None) -> None:
        super().__init__(parent)
        texture = texture or {}
        self._maps = material_maps.clean(maps) or {}
        # The colour picture as it is now and, with an opacity map, as it
        # was before the map cut it out. The colour painted over it stays
        # the material's: it goes on again over whatever is chosen here.
        self._start = texture.get("base") or texture.get("path")
        self._picture = self._start
        self._drawn = texture.get("path")
        self._tint = (texture.get("tint"), texture.get("tint_mode") or 0)
        self._color = tuple(color or (0.8, 0.8, 0.8))[:3]
        self.setWindowTitle(tr("Material for the render: {name}", name=name))
        self._guessed = guessed if guessed in fin.FINISHES else "matte"
        self._own = set((fin.clean(render) or {}))
        self._values = fin.effective(self._base_finish(finish), render,
                                     self._maps)
        self._rows: dict = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(12)
        columns = QHBoxLayout()
        columns.setSpacing(18)
        root.addLayout(columns, 1)
        columns.addLayout(self._look_column(color, texture, opacity, finish))

        # In the dialog from the start (the scroll area takes it below):
        # the Tab key order set in _place_rows links its rows with the
        # dialog's buttons, and Qt refuses links across windows.
        inside = QWidget(self)
        rows = QVBoxLayout(inside)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(14)
        self._main = self._grid()
        rows.addLayout(self._main)
        self.advanced = FoldBar(tr("Advanced"), "material_render/advanced",
                                self)
        body = QVBoxLayout(self.advanced.body)
        body.setContentsMargins(0, 2, 0, 0)
        body.setSpacing(12)
        self._rest = self._grid()
        body.addLayout(self._rest)
        self._add_rows()
        self._cards: dict = {}
        self.maps_bar = FoldBar(tr("Maps"), "material_render/maps", self)
        self._add_cards(self.maps_bar.body)
        body.addWidget(self.maps_bar)
        if self._maps:
            self._open(self.maps_bar)
        self._place_rows()
        if self._maps or self._own & self._folded():
            self._open(self.advanced)
        for bar in (self.advanced, self.maps_bar):
            bar.header.toggled.connect(
                lambda _on: QTimer.singleShot(0, self._fit_height))
        rows.addWidget(self.advanced)
        rows.addStretch(1)
        self._rows["emission_k"][0].set_colors(
            [fin.kelvin_rgb(lo_k) for lo_k in range(
                int(fin.CHANNELS["emission_k"][0]),
                int(fin.CHANNELS["emission_k"][1]) + 1, 1000)])
        self._scroll = FitScroll(inside, self)
        self._scroll.setMinimumWidth(430)
        columns.addWidget(self._scroll, 1)
        self.gallery = FinishGallery(self._guessed, self)
        self.gallery.setMinimumWidth(self._scroll.minimumWidth())
        self.gallery.hide()
        self.gallery.picked.connect(self.finish_box.choose)
        self.gallery.closed.connect(lambda: self.show_gallery(False))
        self.finish_box.asked.connect(
            lambda: self.show_gallery(self.gallery.isHidden()))
        columns.addWidget(self.gallery, 1)
        self._align_columns()

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        root.addWidget(line)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel, parent=self)
        self.reset_button = QPushButton(tr("Reset to the finish"))
        self.reset_button.clicked.connect(self.reset)
        buttons.addButton(self.reset_button, QDialogButtonBox.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        if self._maps:
            self.preview.show_maps(self._maps, self._drawn)
            self._allow_shapes()
        self._show_all()

    def _look_column(self, color, texture, opacity, finish) -> QVBoxLayout:
        """What the material looks like and what it starts from."""
        side = QVBoxLayout()
        side.setSpacing(6)
        self.preview = MaterialPreview(color, texture, opacity, self)
        self.preview.setAccessibleName(tr("Preview"))
        self.preview.setToolTip(tr("An approximate preview: the render shows "
                                   "the exact look."))
        side.addWidget(self.preview)
        self.shapes = ShapePicker(self.preview.SIDE, self)
        self.shapes.picked.connect(self._on_shape)
        self.preview.set_shape(str(QSettings().value(_SHAPE_KEY, "ball")))
        self.shapes.choose(self.preview.shape())
        self._allow_shapes()
        side.addWidget(self.shapes)
        side.addSpacing(2)
        label = QLabel(tr("Finish:"))
        side.addWidget(label)
        self.finish_box = FinishBox(self._guessed, self)
        self.finish_box.setCurrentIndex(
            max(0, self.finish_box.findData(
                finish if finish in fin.FINISHES else None)))
        self.finish_box.currentIndexChanged.connect(self._on_finish)
        # The box is the ball's width, whatever its longest name.
        self.finish_box.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        label.setBuddy(self.finish_box)
        self.load_button = QPushButton(tr("Load PBR textures…"))
        self.load_button.setAutoDefault(False)
        self.load_button.clicked.connect(self._load_maps)
        tip = tr(_PBR_HINT) + "\n\n" + tr(
            "Choose the pictures that came with the texture: their names "
            "say which map each one is. Choosing one brings the rest of "
            "its set.")
        if not self._start:
            tip += "\n\n" + tr(
                "On a plain colour they repeat every metre; «{edit}» in "
                "Materials changes it.", edit=tr("Edit texture"))
        self.load_button.setToolTip(tip)
        wide = max(self.preview.SIDE, self.load_button.sizeHint().width())
        for w in (self.finish_box, self.load_button):
            w.setFixedWidth(wide)
            side.addWidget(w)
        side.addStretch(1)
        return side

    def _on_shape(self, shape: str) -> None:
        self.preview.set_shape(shape)
        QSettings().setValue(_SHAPE_KEY, shape)

    def _allow_shapes(self) -> None:
        """A picture with a shape cut out has its own card."""
        self.shapes.allow(not self.preview.cut_out(), tr(
            "A cut-out picture is shown whole, on a card."))

    def _grid(self) -> QGridLayout:
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)
        return grid

    def _add_rows(self) -> None:
        """One label, slider and number per channel, and the switches."""
        for key, label, scale, decimals, suffix, flip in _ROWS:
            lab = QLabel(tr(label))
            if key in _NEEDS:
                lab.setIndent(14)
            slider = MarkedSlider(self)
            lo, hi = fin.CHANNELS[key]
            if flip:
                slider.setRange(0, int(round((hi - lo) * scale)))
            else:
                slider.setRange(int(round(lo * scale)),
                                int(round(hi * scale)))
            spin = QDoubleSpinBox(self)
            spin.setDecimals(decimals)
            spin.setSuffix(suffix)
            unit = _UNITS.get(suffix, 1.0)
            spin.setRange(lo * unit, hi * unit)
            spin.setSingleStep(1.0 if suffix in _UNITS else 1.0 / scale)
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            spin.setAccessibleName(tr(label))
            slider.setAccessibleName(tr(label))
            lab.setBuddy(spin)
            self._rows[key] = (slider, spin, scale, flip, lab)
            slider.valueChanged.connect(
                lambda v, k=key: self._on_slider(k, v))
            spin.valueChanged.connect(lambda v, k=key: self._on_spin(k, v))
            slider.reverted.connect(lambda k=key: self.revert(k))
        self._switches: dict = {}
        for key, label, tip in _SWITCHES:
            box = QCheckBox(tr(label), self)
            box.setToolTip(tr(tip))
            box.toggled.connect(
                lambda on, k=key: self.set_value(k, 1.0 if on else 0.0))
            self._switches[key] = box

    def _folded(self) -> set:
        """The channels that wait under «Advanced» for this finish."""
        main = fin.MAIN[self._base_finish()]
        return {key for key in fin.CHANNELS
                if _NEEDS.get(key, key) not in main}

    def _place_rows(self) -> None:
        """Each row where this finish has it: in sight or under «Advanced»,
        a switch right under the slider it goes with."""
        folded = self._folded()
        order = []
        for key, *_ in _ROWS:
            order.append(key)
            order += [k for k, *_ in _SWITCHES if _NEEDS[k] == key]
        for grid in (self._main, self._rest):
            while grid.count():
                grid.takeAt(0)
        for row, key in enumerate(order):
            grid = self._rest if key in folded else self._main
            home = grid.parentWidget()
            if key in self._switches:
                parts = ((self._switches[key], 1, 2),)
            else:
                slider, spin, _scale, _flip, lab = self._rows[key]
                parts = ((lab, 0, 1), (slider, 1, 1), (spin, 2, 1))
            for widget, column, span in parts:
                if home is not None and widget.parentWidget() is not home:
                    widget.setParent(home)
                grid.addWidget(widget, row, column, 1, span)
        # The Tab key follows what is seen.
        last = self.load_button
        for grid in (self._main, self._rest):
            if grid is self._rest:
                self.setTabOrder(last, self.advanced.header)
                last = self.advanced.header
            for key in order:
                if (key in folded) is not (grid is self._rest):
                    continue
                for widget in ((self._switches[key],) if key in self._switches
                               else self._rows[key][:2]):
                    self.setTabOrder(last, widget)
                    last = widget
        self.setTabOrder(last, self.maps_bar.header)

    def _add_cards(self, body: QWidget) -> None:
        """What goes here, one card per map, two abreast, and under them the
        ways round a normal map and an opacity one may come."""
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        hint = QLabel(tr(_PBR_HINT))
        hint.setWordWrap(True)
        col.addWidget(hint)
        grid = QGridLayout()
        grid.setSpacing(8)
        col.addLayout(grid)
        for i, (kind, label) in enumerate(_MAPS):
            card = MapCard(tr(label), self)
            card.clicked.connect(lambda _c=False, k=kind: self._on_map(k))
            card.removed.connect(lambda k=kind: self.set_maps({k: None}))
            grid.addWidget(card, i // 2, i % 2)
            grid.setColumnStretch(i % 2, 1)
            self._cards[kind] = card
        self.flip_box = QCheckBox(tr("Inverted relief (DirectX)"))
        self.flip_box.setToolTip(tr(
            "Tick it when what should stand out looks sunken."))
        self.invert_box = QCheckBox(tr("Inverted opacity"))
        self.invert_box.setToolTip(tr(
            "Tick it when what should be seen disappears: in this picture "
            "black is what stays."))
        self._flips = {"normal": self.flip_box, "opacity": self.invert_box}
        for i, (kind, box) in enumerate(self._flips.items()):
            box.toggled.connect(lambda on, k=kind: self._on_flip(k, on))
            grid.addWidget(box, 2, i)

    def _align_columns(self) -> None:
        """The same columns in both grids, wide enough for a bold label."""
        wide = 0
        for lab in [row[4] for row in self._rows.values()]:
            font = lab.font()
            font.setBold(True)
            wide = max(wide, QFontMetrics(font).horizontalAdvance(lab.text())
                       + max(0, lab.indent()))
        number = max(row[1].sizeHint().width() for row in self._rows.values())
        for _slider, spin, _scale, _flip, lab in self._rows.values():
            lab.setMinimumWidth(wide + 4)
            spin.setFixedWidth(number)

    def _open(self, bar: FoldBar) -> None:
        """Unfold ``bar`` because this material has something set there —
        without changing what the user left for the others."""
        header = bar.header
        header.blockSignals(True)
        header.setChecked(True)
        header.blockSignals(False)
        bar._show(True)

    def show_gallery(self, on: bool) -> None:
        """The finishes in the place of the sliders, beside the preview they
        are tried on; or the sliders again."""
        if on is not self.gallery.isHidden():
            return
        inside = self.gallery.isAncestorOf(self.focusWidget())
        # One goes before the other comes: never the width of both.
        gone, here = ((self._scroll, self.gallery) if on
                      else (self.gallery, self._scroll))
        gone.hide()
        here.show()
        self.finish_box.show_open(on)
        if on:
            self.gallery.choose(self.finish())
            self.gallery.take_focus()
        elif inside:
            self.finish_box.setFocus(Qt.OtherFocusReason)
        # It grows for them if it must, and goes back with the sliders.
        self._fit_height(shrink=not on)

    def keyPressEvent(self, ev) -> None:           # noqa: N802 — Qt override
        if ev.key() == Qt.Key_Escape and not self.gallery.isHidden():
            self.show_gallery(False)
            return
        super().keyPressEvent(ev)

    def _fit_height(self, shrink: bool = True) -> None:
        """As tall as what is unfolded needs, if the screen has room, and as
        wide as it was."""
        # What folds is inside the scroll area, which does not pass it on.
        self._scroll.widget().layout().activate()
        self._scroll.updateGeometry()
        self.layout().activate()
        room, screen = room_for(self, self.geometry())
        tall = min(self.sizeHint().height(), screen.height() - 48)
        if not self.gallery.isHidden():
            # In a small program window the finishes scroll instead.
            frame = self.frameGeometry().height() - self.height()
            tall = min(tall, max(400, self.height() if not shrink else 0,
                                 room.height() - frame))
        if not shrink and tall <= self.height():
            return
        self.resize(self.width(), tall)
        # Near the bottom it goes up: the buttons stay on the screen, and the
        # program's bottom bar in sight.
        low = self.frameGeometry().bottom() - room.bottom()
        if self.isVisible() and low > 0:
            self.move(self.x(), max(screen.top(), self.y() - low))

    def showEvent(self, ev) -> None:               # noqa: N802 — Qt override
        super().showEvent(ev)
        self._fit_height()

    # ---- the model ----------------------------------------------------------
    def _base_finish(self, finish=None) -> str:
        if finish is None and hasattr(self, "finish_box"):
            finish = self.finish_box.currentData()
        return finish if finish in fin.FINISHES else self._guessed

    def _base(self) -> dict:
        return fin.effective(self._base_finish(), None, self._maps)

    def finish(self):
        """The chosen finish, or ``None`` for «Automatic»."""
        return self.finish_box.currentData()

    def render(self) -> dict | None:
        """The adjusted channels that differ from the finish."""
        base = self._base()
        out = {k: self._values[k] for k in self._own
               if abs(self._values[k] - base[k]) > 1e-6}
        return fin.clean(out)

    def maps(self) -> dict | None:
        """The maps chosen, as ``Material.maps`` keeps them."""
        return material_maps.clean(self._maps)

    def picture(self) -> str | None:
        """The colour picture the material must wear from now on, when an
        opacity map was set, changed or removed, or a plain colour got its
        first map; ``None`` = the same."""
        return None if self._picture == self._start else self._picture

    def plain(self) -> tuple | None:
        """The colour the material goes back to being, when it wore a
        picture of it only for its maps and has none left."""
        return self._color if self._start and not self._picture else None

    def set_maps(self, new: dict) -> list:
        """Put ``new`` maps (``None`` removes one) beside the ones there
        are. Returns the pictures that could not be read, left out."""
        bad = []
        if self._picture is None and any(new.values()):
            # A plain colour: a picture of it gives the maps their place.
            self._picture = self._drawn = material_maps.plain_picture(
                self._color)
        for kind, item in new.items():
            path = ((item or {}).get("texture") or {}).get("path")
            if item is not None and QImageReader(path).size().isEmpty():
                bad.append(path)
                continue
            if kind == "opacity" and not self._cut_out(item):
                bad.append(path)
                continue
            if item is None:
                self._maps.pop(kind, None)
            else:
                self._maps[kind] = item
            if fin.MAPPED.get(kind) not in (None, "bump"):
                self._own.discard(fin.MAPPED[kind])
        if not self._maps and (self._start is None or None in new.values()):
            color = material_maps.plain_color(self._drawn)
            if color is not None:              # a plain colour again
                if self._start is not None:
                    self._color = color
                self._picture = self._drawn = None
        base = self._base()
        for key in fin.CHANNELS:
            if key not in self._own:
                self._values[key] = base[key]
        self.preview.show_maps(self._maps, self._drawn, self._color)
        self._allow_shapes()
        self._show_all()
        return bad

    def _cut_out(self, item) -> bool:
        """Cut the colour picture out by the opacity map ``item``, or put
        it back as it was with ``None``."""
        old = (self._maps.get("opacity") or {}).get("texture") or {}
        whole = old.get("base") or self._picture
        done = whole
        if item is not None:
            done = material_maps.cut_out(whole, item["texture"]["path"],
                                         flip=bool(item.get("flip")))
            if done is None:
                return False
            item["texture"]["base"] = whole
        self._picture = self._drawn = done
        tint, mode = self._tint
        if tint is not None:
            self._drawn = tinted_texture({"path": done}, tint,
                                         int(mode))["path"]
        return True

    def reset(self) -> None:
        """Every slider back to the finish's own value."""
        self._own.clear()
        self._values = self._base()
        self._show_all()

    def revert(self, key: str) -> None:
        """One slider back to the finish's own value."""
        self._own.discard(key)
        self._values[key] = self._base()[key]
        self._show_all()

    def set_value(self, key: str, value: float) -> None:
        """Adjust one channel, as moving its slider does."""
        lo, hi = fin.CHANNELS[key]
        self._values[key] = min(hi, max(lo, float(value)))
        self._own.add(key)
        if key == "edge_radius":
            self.preview.look_close(self._rows[key][0].isSliderDown)
        self._show_all()

    # ---- the widgets -----------------------------------------------------------
    def _folder(self) -> str:
        """Where the maps most likely are: beside one already chosen, else
        beside the colour picture."""
        for path in [material_maps.path_of(self._maps, k)
                     for k in material_maps.KINDS] + [self._start]:
            if path and Path(path).parent.is_dir():
                return str(Path(path).parent)
        return str(Path.home())

    def _load_maps(self) -> None:
        paths, _ = file_dialogs.getOpenFileNames(
            self, tr("Load PBR textures…"), self._folder(), tr(_PICTURES))
        if not paths:
            return
        if len(paths) == 1:
            paths = material_maps.siblings(paths[0])
        found = material_maps.from_files(paths)
        if not found:
            QMessageBox.information(self, tr("Load PBR textures…"), tr(
                "The names of these pictures do not say which map each one "
                "is. Choose them one by one under «Advanced»."))
        else:
            self._say_bad(self.set_maps(found))
        self.show_gallery(False)
        self._open(self.advanced)
        self._open(self.maps_bar)
        QTimer.singleShot(0, self._fit_height)

    def _on_map(self, kind: str) -> None:
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Choose texture"), self._folder(), tr(_PICTURES))
        if not path:
            return
        told, flip, _stem = material_maps.recognise(path)
        channel = ({"roughness": "g", "metallic": "b"}.get(kind)
                   if told == "orm" else None)
        self._say_bad(self.set_maps({kind: material_maps.entry(
            kind, path, flip=flip, channel=channel)}))

    def _say_bad(self, bad: list) -> None:
        if bad:
            QMessageBox.warning(self, tr("Load PBR textures…"), tr(
                "These pictures could not be read: {names}",
                names=", ".join(Path(p).name for p in bad)))

    def _on_flip(self, kind: str, on: bool) -> None:
        item = self._maps.get(kind)
        if item is not None:
            self._say_bad(self.set_maps({kind: material_maps.entry(
                kind, item["texture"]["path"], flip=on)}))
            self._show_maps()            # as it was, if it could not be read

    def _show_maps(self) -> None:
        for kind, card in self._cards.items():
            path = material_maps.path_of(self._maps, kind)
            item = self._maps.get(kind)
            flip = bool(item and item.get("flip"))
            card.show_map(item,
                          _DIGEST.sub("", Path(path).name) if path else "",
                          negative=flip and kind == "opacity")
            box = self._flips.get(kind)
            if box is not None:
                box.blockSignals(True)
                box.setChecked(flip)
                box.blockSignals(False)
                box.setVisible(item is not None)

    def _on_finish(self, _index) -> None:
        self.gallery.choose(self.finish())
        self._place_rows()
        base = self._base()
        for key in fin.CHANNELS:
            if key not in self._own:
                self._values[key] = base[key]
        self._show_all()

    def _on_slider(self, key: str, pos: int) -> None:
        _slider, _spin, scale, flip, _lab = self._rows[key]
        lo, hi = fin.CHANNELS[key]
        value = hi - pos / scale if flip else pos / scale
        self.set_value(key, value)

    def _on_spin(self, key: str, shown: float) -> None:
        _slider, spin, _scale, flip, _lab = self._rows[key]
        value = shown / _UNITS.get(spin.suffix(), 1.0)
        self.set_value(key, 1.0 - value if flip else value)

    def _shown(self, key: str, value: float) -> float:
        _slider, spin, _scale, flip, _lab = self._rows[key]
        return (1.0 - value if flip else value) * _UNITS.get(
            spin.suffix(), 1.0)

    def _pos(self, key: str, value: float) -> int:
        _slider, _spin, scale, flip, _lab = self._rows[key]
        lo, hi = fin.CHANNELS[key]
        return int(round((hi - value) * scale if flip else value * scale))

    def _show_all(self) -> None:
        base = self._base()
        for key, (slider, spin, _scale, _flip, lab) in self._rows.items():
            value = self._values[key]
            for w in (slider, spin):
                w.blockSignals(True)
            slider.setValue(self._pos(key, value))
            slider.set_mark(self._pos(key, base[key]))
            spin.setValue(self._shown(key, value))
            for w in (slider, spin):
                w.blockSignals(False)
            moved = abs(value - base[key]) > 1e-6
            font = lab.font()
            font.setBold(moved)
            lab.setFont(font)
        # The refraction index only means something for a surface light
        # goes through, the light's colour for one that glows, and the
        # varnish's roughness for one that has varnish.
        for key, other in _NEEDS.items():
            if key in self._rows:
                on = self._values[other] > 0.0 and not (
                    key == "emission_k" and self._values["own_light"] >= 0.5)
                slider, spin, _s, _f, lab = self._rows[key]
                for w in (slider, spin, lab):
                    w.setVisible(on)
        for key, box in self._switches.items():
            box.blockSignals(True)
            box.setChecked(self._values[key] >= 0.5)
            box.blockSignals(False)
            box.setVisible(self._values[_NEEDS[key]] > 0.0)
            font = box.font()
            font.setBold(abs(self._values[key] - base[key]) > 1e-6)
            box.setFont(font)
        # A map says its channel point by point: its slider rests.
        for key, (slider, spin, _s, _f, lab) in self._rows.items():
            rests = key in self._maps and key in ("roughness", "metallic")
            for w in (slider, spin, lab):
                w.setEnabled(not rests)
                w.setToolTip(tr("Its map sets this value.") if rests else "")
            if not rests:
                slider.setToolTip(tr("The mark is the finish's own value: "
                                     "double-click to go back to it."))
        for w in self._rows["edge_radius"][1], self._rows["edge_radius"][4]:
            w.setToolTip(tr(
                "Hard edges look rounded by this radius in the render. The "
                "model does not change. The corner shows it."))
        maps = [tr(label) for kind, label in _MAPS if kind in self._maps]
        self.maps_bar.say(maps)
        self.advanced.say(
            [tr(label) for key, label, *_ in _ROWS + _SWITCHES
             if key in self._folded()
             and abs(self._values[key] - base[key]) > 1e-6
             and self._values.get(_NEEDS.get(key), 1.0) > 0.0] + maps)
        self._show_maps()
        self.preview.show_values(
            self._values, self._base_finish() == "water",
            fin.FINE_GRAIN.get(self._base_finish(), fin.GRAIN))
        self.reset_button.setEnabled(self.render() is not None)
        # A row that shows up makes the window taller if it must; one that
        # goes leaves it: nothing jumps under the mouse.
        if self.isVisible():
            self._fit_height(shrink=False)
