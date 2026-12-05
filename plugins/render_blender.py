# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender (issue #181) — the «Render» tab of the side tray.

A photorealistic image of the current view, made by the user's own Blender in
the background: Cycles for quality, EEVEE for speed. The model goes over as
GLB with the viewport's camera; the light is the sun of the Shadows panel by
day, an even sky when overcast, the 360° picture of Styles, or — at night —
the point lights and spots placed in this panel. The image comes back into the
panel to look at closely and save. Blender is not bundled: it is found where
it is installed, and when it is not, the panel says how to get it for this
package.

An extension through ``setup(app)`` (views/extension_api.py), like Levels:
the lights and the ambience live in the document (saved in the .igz, every
change one undo step), the tab sits beside Properties / Terrain, and the
lights are drawn over the viewport. The logic is in ``core/render_blender.py``
and the Blender side in ``resources/blender/render_scene.py``.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from PySide6.QtCore import (QObject, QPointF, QProcess, QProcessEnvironment,
                            QRect, QSize, QTimer, Signal,
                            QSettings, Qt)
from PySide6.QtGui import (QColor, QFont, QPainter, QPen,
                           QPixmap, QVector3D)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core import render_blender as rb
from core.desktop_open import open_url, reveal_in_folder
from core.i18n import tr
from views.filedialogs import file_dialogs
from views.icons import tool_icon
from views.fold_section import FoldSection, narrow, wrapping_form

_SETTINGS = "render/"


def _work_dir(tag: str = "") -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return rb.work_base() / (stamp + tag)


def _soft_shadows(app) -> tuple:
    """``(level, spread)`` of the soft sun shadows the view draws (#1587;
    Shadows panel and Preferences ▸ General): a setting of this computer,
    0 = off. The render softens the sun's shadows as much."""
    from views.viewport import SOFT_SHADOW_SPREAD
    level = getattr(getattr(app, "viewport", None), "_soft_shadows", None)
    if level is None:
        from views.viewport._support import _load_soft_shadows
        level = _load_soft_shadows()
    return level, SOFT_SHADOW_SPREAD.get(level, 0.0)


#: The names of the soft shadow levels, as the Shadows panel shows them.
_SOFT_NAMES = {1: "Slight", 2: "Moderate", 3: "Strong"}


# ---- The passes ---------------------------------------------------------------

def _pass_groups() -> list:
    """``(title, [(key, name, what it is for)])`` as the panel lists them."""
    return [
        (tr("To select"), [
            ("material_id", tr("Material ID"),
             tr("A flat colour per material: pick all the glass or all the "
                "wood with one click of the magic wand")),
            ("object_id", tr("Object ID"),
             tr("A flat colour per object: each group or component outside "
                "any other, with everything in it")),
            ("cryptomatte", tr("Cryptomatte"),
             tr("Selects by object or material with soft edges, in programs "
                "that read it. It is saved as an EXR file")),
            ("mask", tr("Mask"),
             tr("The model in white and the sky and the added ground in "
                "black, to cut it out and change the background")),
        ]),
        (tr("Geometry"), [
            ("depth", tr("Depth"),
             tr("White near and black far, to add fog or blur")),
            ("ao", tr("Ambient occlusion"),
             tr("Shade in joints and corners: multiply it over the image to "
                "give it depth")),
            ("normal", tr("Normals"),
             tr("Which way each surface faces, seen from the camera, to "
                "light it again")),
        ]),
        (tr("Lighting"), [
            ("reflection", tr("Reflections"),
             tr("Only the reflections, to turn them up or down")),
            ("shadow", tr("Shadows"),
             tr("Black where the light of the sun and the lamps does not "
                "reach")),
            ("diffuse", tr("Diffuse light"),
             tr("The light on matt surfaces, without reflections")),
            ("direct", tr("Direct light"),
             tr("The light that arrives straight from the sun, the sky and "
                "the lamps")),
            ("indirect", tr("Indirect light"),
             tr("The light that arrives after bouncing off something else")),
        ]),
    ]


def _pass_names() -> dict:
    return {key: name for _t, items in _pass_groups()
            for key, name, _tip in items}


class _BoxGrid(QWidget):
    """Check boxes in two columns, or one where two would be cut short."""

    def __init__(self, boxes, parent=None) -> None:
        super().__init__(parent)
        self._boxes = boxes
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setColumnStretch(0, 1)
        self._place(1)

    def _place(self, cols: int) -> None:
        if cols == self._cols:
            return
        self._cols = cols
        self._grid.setColumnStretch(1, cols - 1)
        for i, box in enumerate(self._boxes):
            self._grid.addWidget(box, i // cols, i % cols)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        widest = max(b.sizeHint().width() for b in self._boxes)
        need = 2 * widest + self._grid.horizontalSpacing()
        self._place(2 if self.width() >= need else 1)


class PassesSection(FoldSection):
    """Which passes come with the image. None to begin with; the choice is
    remembered, also of those the engine chosen now cannot make."""

    def __init__(self, parent=None) -> None:
        super().__init__(tr("Passes"), _SETTINGS + "open_passes", parent,
                         default_open=False)
        stored = str(QSettings().value(_SETTINGS + "passes", "") or "")
        chosen = rb.clean_passes(stored.split(","))
        self._engine = "cycles"
        self.boxes: dict = {}
        self._tips: dict = {}
        lay = QVBoxLayout(self.body)
        row = QHBoxLayout()
        self.all_btn = QPushButton(tr("All"))
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn = QPushButton(tr("None"))
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        _narrow(self.all_btn, self.none_btn)
        row.addWidget(self.all_btn)
        row.addWidget(self.none_btn)
        lay.addLayout(row)
        for title, items in _pass_groups():
            head = QLabel(title)
            font = head.font()
            font.setBold(True)
            head.setFont(font)
            lay.addWidget(head)
            boxes = []
            for key, name, tip in items:
                box = QCheckBox(name)
                box.setToolTip(tip)
                box.setChecked(key in chosen)
                box.toggled.connect(self._changed)
                _narrow(box)
                self.boxes[key] = box
                self._tips[key] = tip
                boxes.append(box)
            lay.addWidget(_BoxGrid(boxes))
        self._show_count()

    def set_engine(self, engine: str) -> None:
        self._engine = engine
        can = rb.clean_passes(rb.PASSES, engine)
        for key, box in self.boxes.items():
            box.setEnabled(key in can)
            box.setToolTip(self._tips[key] if key in can else tr(
                "Only with Cycles: EEVEE does not tell direct light from "
                "indirect"))
        self._show_count()

    def wanted(self) -> list:
        return rb.clean_passes([k for k, b in self.boxes.items()
                                if b.isChecked()], self._engine)

    def _check_all(self, on: bool) -> None:
        for box in self.boxes.values():
            box.blockSignals(True)
            box.setChecked(on and (box.isEnabled() or box.isChecked()))
            box.blockSignals(False)
        self._changed()

    def _changed(self, *_a) -> None:
        QSettings().setValue(_SETTINGS + "passes", ",".join(
            k for k, b in self.boxes.items() if b.isChecked()))
        self._show_count()

    def _show_count(self) -> None:
        n = len(self.wanted())
        self.header.setText(tr("Passes") + (f" ({n})" if n else ""))


# ---- The section cut ----------------------------------------------------------

def _section(app) -> list:
    """The cut the view shows, with its fill, for the render (#289)."""
    vp = getattr(app, "viewport", None)
    chords = getattr(vp, "_section_cut_segments", None)
    return rb.section_cuts(app.scene, chords)


def _cut_key(scene) -> tuple:
    from core.section import cut_planes
    return tuple((round(sp.point.x(), 4), round(sp.point.y(), 4),
                  round(sp.point.z(), 4), round(sp.normal.x(), 5),
                  round(sp.normal.y(), 5), round(sp.normal.z(), 5))
                 for sp in cut_planes(scene))


def _fill_key(scene, style) -> tuple:
    from core.section import cut_planes, effective_fill
    if style is None:
        return ()
    return tuple(effective_fill(sp, style)[:2] for sp in cut_planes(scene))


# ---- The document's lights and ambience ---------------------------------------

def _state(app) -> dict:
    """``{"ambience", "sun_scale", "panorama_light", "panorama_sun",
    "lights"}`` from the document, cleaned."""
    raw = app.document_data({}) or {}
    if not isinstance(raw, dict):
        raw = {}
    amb = raw.get("ambience", "day")
    try:
        sun = max(0.1, min(2.0, float(raw.get("sun_scale", 1.0))))
    except (TypeError, ValueError):
        sun = 1.0
    lo, hi = rb.PANORAMA_LIGHT_RANGE
    try:
        light = max(lo, min(hi, float(raw.get("panorama_light", 1.0))))
    except (TypeError, ValueError):
        light = 1.0
    return {"ambience": amb if amb in rb.AMBIENCES else "day",
            "sun_scale": sun,
            "panorama_light": light,
            "panorama_sun": raw.get("panorama_sun") is True,
            "style_sky": raw.get("style_sky") is True,
            "camera": rb.clean_camera(raw.get("camera")),
            "lights": rb.clean_lights(raw.get("lights", []))}


def _store(app, st: dict) -> None:
    """Write back — one undo step, the document becomes unsaved."""
    data = {"ambience": st["ambience"], "sun_scale": st["sun_scale"],
            "lights": st["lights"]}
    # Written once touched: a document without a panorama saves as before.
    if st["panorama_light"] != 1.0:
        data["panorama_light"] = st["panorama_light"]
    if st["panorama_sun"]:
        data["panorama_sun"] = True
    if st.get("style_sky"):
        data["style_sky"] = True
    # The camera's settings, only those away from the render of always.
    cam = rb.clean_camera(st.get("camera"))
    neutral = rb.clean_camera(None)
    own = {k: v for k, v in cam.items() if v != neutral[k]}
    if own:
        data["camera"] = own
    app.set_document_data(data)


#: Where the Extension manager is not at hand.
STUDIO_URL = "https://ingetrazo.com/extensiones"

#: Render Studio (moominot's extension, included with IngeTrazo since
#: 0.6.5): the main render. Its panel's object name, as
#: ExtensionApp.add_panel makes it from the extension's name.
STUDIO_KEY = "render_studio"
STUDIO_DOCK = "extension_" + STUDIO_KEY


def studio_dock(window):
    """Render Studio's panel, or None when it is not there: not installed,
    switched off, or it failed to load."""
    if STUDIO_KEY in (getattr(window, "_extension_load_errors", None) or {}):
        return None
    try:
        return window.extension_panels().get(STUDIO_DOCK)
    except Exception:  # noqa: BLE001 — no panel: the quick render does
        return None


#: The oldest Blender Render Studio's scene script works with (its own
#: MIN_BLENDER); the quick render works from 3.6.
STUDIO_MIN_BLENDER = (4, 2)
_blender_versions: dict = {}


def blender_version(command) -> tuple | None:
    """``(major, minor)`` of the Blender ``command`` starts, asked once
    per command; None when it cannot be told."""
    key = tuple(command or ())
    if key not in _blender_versions:
        import re
        import subprocess
        version = None
        try:
            r = subprocess.run(
                [*key, "--version"], capture_output=True, text=True,
                timeout=30, env=rb.clean_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            m = re.search(r"Blender\s+(\d+)\.(\d+)",
                          (r.stdout or "") + (r.stderr or ""))
            if m:
                version = (int(m.group(1)), int(m.group(2)))
        except (OSError, ValueError, subprocess.SubprocessError):
            version = None
        _blender_versions[key] = version
    return _blender_versions[key]


def studio_blender_too_old():
    """The Blender found, as ``"4.0"``, when it is older than Render Studio
    needs; None when it will do, or there is none (Render Studio's panel
    says how to get one)."""
    try:
        found = rb.find_blender(
            str(QSettings().value(rb.SETTINGS_KEY, "") or "") or None)
    except Exception:  # noqa: BLE001 — not known: Render Studio decides
        return None
    if found is None or not getattr(found, "command", None):
        return None
    version = blender_version(found.command)
    if version is None or version >= STUDIO_MIN_BLENDER:
        return None
    return f"{version[0]}.{version[1]}"


def standby_if_studio(app, quick_dock) -> None:
    """With Render Studio there, the quick render's tab is closed and kept
    out of the panels list; without it, the tab is an ordinary one."""
    studio = studio_dock(app.window) is not None
    quick_dock.setProperty("ingetrazo_standby", studio)
    if studio and not quick_dock.isHidden():
        quick_dock.hide()               # not remembered: reserve, not a choice


def open_render(app, quick_dock) -> None:
    """Render: Render Studio's panel; ours (the quick render) when it is
    not there, cannot be shown, or the Blender found is older than it
    needs (Ubuntu 24.04 installs 4.0)."""
    dock = studio_dock(app.window)
    old = studio_blender_too_old() if dock is not None else None
    if old is not None:
        dock = None
        try:
            app.window.statusBar().showMessage(tr(
                "Render needs Blender {need} or newer and this is "
                "Blender {have}: the quick render opens instead.",
                need="{}.{}".format(*STUDIO_MIN_BLENDER), have=old), 10000)
        except Exception:  # noqa: BLE001 — the message is a courtesy
            pass
    if dock is not None:
        try:
            app.show_panel(dock)
            return
        except Exception:  # noqa: BLE001 — never a dead Render entry
            import logging
            logging.getLogger("ingetrazo.plugins").exception(
                "Render Studio's panel could not open")
    app.show_panel(quick_dock)


def _kelvin_groove(lo: int = rb.MIN_KELVIN, hi: int = rb.MAX_KELVIN,
                   flip: bool = False) -> str:
    """The temperature slider's groove painted with the colours it picks;
    ``flip`` for a white balance, whose low end turns the picture blue."""
    stops = []
    for i in range(9):
        k = lo + (hi - lo) * (8 - i if flip else i) / 8
        r, g, b = rb.kelvin_to_rgb(k)
        stops.append(f"stop:{i / 8:.3f} rgb({int(r * 255)},{int(g * 255)},"
                     f"{int(b * 255)})")
    return ("QSlider::groove:horizontal { height: 8px; border-radius: 4px; "
            "border: 1px solid palette(mid); background: qlineargradient("
            "x1:0, y1:0, x2:1, y2:0, " + ", ".join(stops) + "); }"
            "QSlider::handle:horizontal { width: 12px; margin: -5px 0; "
            "border-radius: 6px; background: palette(button); "
            "border: 1px solid palette(dark); }")


def _kelvin_name(k: int) -> str:
    """What a temperature looks like, in words."""
    if k < 2200:
        return tr("Candle, fire")
    if k < 3200:
        return tr("Warm — a house, a street lamp")
    if k < 4500:
        return tr("Neutral white")
    if k < 7000:
        return tr("Daylight")
    return tr("Cool — a blue sky")


def _kind_name(kind: str) -> str:
    return {"spot": tr("Spot"), "area": tr("Area light")}.get(
        kind, tr("Point light"))


# ---- A larger look at the image -------------------------------------------------

class _ZoomView(QGraphicsView):
    """The finished image: the wheel zooms around the cursor, a drag pans.
    Until then it stays fitted as the window changes size."""

    def __init__(self, pixmap: QPixmap, parent=None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self._item = QGraphicsPixmapItem(pixmap)
        self._item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self._item)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setBackgroundBrush(Qt.darkGray)
        self.setFrameShape(QFrame.NoFrame)
        self._fitted = True

    def fit(self) -> None:
        self._fitted = True
        self.fitInView(self._item, Qt.KeepAspectRatio)

    def actual_size(self) -> None:
        self._fitted = False
        self.resetTransform()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self._fitted:
            self.fit()

    def wheelEvent(self, ev) -> None:
        step = 1.25 if ev.angleDelta().y() > 0 else 0.8
        scale = self.transform().m11() * step
        if 0.02 < scale < 16.0:
            self._fitted = False
            self.scale(step, step)


#: How much of the screen the image window takes at first, and what its
#: frame needs (the title bar above, a hair at the sides).
_SHARE = (0.72, 0.80)
_FRAME_TOP, _FRAME_SIDE = 36, 8


def viewer_rect(image, screen: QRect, around: QRect, least: int,
                extra) -> QRect:
    """Where the image window opens: the shape of ``image`` (w, h) plus the
    ``extra`` its bars take, never enlarged, within a share of ``screen``'s
    free area, at least ``least`` wide and centred over ``around``. All of
    it on the screen, title bar and buttons included."""
    room_w = min(screen.width() * _SHARE[0], screen.width() - 2 * _FRAME_SIDE)
    room_h = min(screen.height() * _SHARE[1],
                 screen.height() - _FRAME_TOP - _FRAME_SIDE)
    w, h = max(image[0], 1), max(image[1], 1)
    k = min((room_w - extra[0]) / w, (room_h - extra[1]) / h, 1.0)
    width = max(round(w * k) + extra[0], least)
    height = max(round(h * k) + extra[1], round(min(360, room_h)))
    x = around.center().x() - width // 2
    y = around.center().y() - height // 2
    x = max(screen.left() + _FRAME_SIDE,
            min(x, screen.right() - _FRAME_SIDE - width + 1))
    y = max(screen.top() + _FRAME_TOP,
            min(y, screen.bottom() - _FRAME_SIDE - height + 1))
    return QRect(x, y, width, height)


class ImageViewer(QDialog):
    """A larger look at a render: fit, 100 %, zoom and pan, its passes
    (``(name, path)``) in a list — and, with «Sync with the view», the image
    that follows the camera."""

    def __init__(self, path: Path, save, parent=None, folder=None,
                 sync=None, passes=()) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        lay = QVBoxLayout(self)
        self.view = _ZoomView(QPixmap(), self)
        # Above, how to look at it; below, what to do with it: one row with
        # everything needed a window wider than many screens can spare.
        top = QHBoxLayout()
        self.pass_box = QComboBox()
        self.pass_box.setToolTip(tr("What to look at: the image or one of "
                                    "its passes. «Save image…» saves the one "
                                    "shown"))
        for name, where in ((tr("Image"), path), *passes):
            self.pass_box.addItem(name, str(where))
        self.pass_box.setVisible(bool(passes))
        self.pass_box.currentIndexChanged.connect(
            lambda i: self._show(Path(self.pass_box.itemData(i))))
        top.addWidget(self.pass_box)
        for label, slot in ((tr("Fit to window"), self.view.fit),
                            (tr("100 %"), self.view.actual_size)):
            top.addWidget(self._button(label, slot))
        self.info = QLabel()
        # The status gives way on a narrow window, never the buttons.
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.info.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self.info, 1)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.sync_box = QCheckBox(tr("Sync with the view"))
        self.sync_box.setToolTip(tr(
            "Stop moving in the model and a quick draft of what you see is "
            "rendered here by itself; «Render» still makes the final image"))
        if sync is not None:
            self.sync_box.toggled.connect(sync)
        else:
            self.sync_box.setVisible(False)
        row.addWidget(self.sync_box)
        row.addStretch(1)
        self.with_passes = QCheckBox(tr("Save the passes too"))
        self.with_passes.setToolTip(tr(
            "«Save image…» saves the image and, next to it and with its "
            "name, every pass in the list"))
        self.with_passes.setChecked(str(QSettings().value(
            _SETTINGS + "save_passes", "0")) == "1")
        self.with_passes.toggled.connect(lambda on: QSettings().setValue(
            _SETTINGS + "save_passes", "1" if on else "0"))
        self.with_passes.setVisible(bool(passes))
        row.addWidget(self.with_passes)
        self.save_btn = self._button(tr("Save image…"), save)
        self.save_btn.setDefault(True)
        row.addWidget(self.save_btn)
        if folder is not None:
            row.addWidget(self._button(tr("Open folder"), folder))
        row.addWidget(self._button(tr("Close"), self.close))
        lay.addLayout(row)
        self._shown_size = None
        self.set_image(path)
        self._placed = QRect()
        self._place()

    @staticmethod
    def _button(label: str, slot) -> QPushButton:
        b = QPushButton(label)
        b.setAutoDefault(False)
        b.clicked.connect(slot)
        return b

    def _place(self) -> None:
        """As big as the image asks for on this screen, over the middle of
        the main window."""
        parent = self.parentWidget()
        screen = (parent or self).screen()
        pix = self.view._item.pixmap()
        need = self.layout().minimumSize()
        bars = need.height() - self.view.minimumSizeHint().height()
        sides = need.width() - max(
            self.layout().itemAt(i).minimumSize().width() for i in range(3))
        around = (parent.frameGeometry() if parent is not None
                  else screen.availableGeometry())
        self._placed = viewer_rect(
            (pix.width(), pix.height()), screen.availableGeometry(), around,
            need.width(), (sides, bars))
        self.setGeometry(self._placed)

    def place_like(self, old: "ImageViewer") -> None:
        """Where the last image was, if the user had moved or resized it."""
        if old.isMaximized():
            self.setWindowState(Qt.WindowMaximized)
        elif old.geometry() != old._placed:
            self.setGeometry(old.geometry())

    def shown(self) -> Path:
        """The picture on screen."""
        return self._path

    def set_image(self, path: Path, note: str = "") -> None:
        """Show ``path``, a new image: the passes of the last one go."""
        if str(path) != self.pass_box.itemData(0):
            self.pass_box.blockSignals(True)
            while self.pass_box.count() > 1:
                self.pass_box.removeItem(1)
            self.pass_box.setItemData(0, str(path))
            self.pass_box.setCurrentIndex(0)
            self.pass_box.blockSignals(False)
            self.pass_box.setVisible(False)
            self.with_passes.setVisible(False)
        self._show(path, note)

    def _show(self, path: Path, note: str = "") -> None:
        """The zoom stays unless the picture changed size."""
        self._path = path
        pix = QPixmap(str(path))
        self.view._item.setPixmap(pix)
        self.view.scene().setSceneRect(self.view._item.boundingRect())
        self.setWindowTitle(tr("Render") + f" — {path.name}")
        self.info.setText((note + " · " if note else "") + tr(
            "Wheel: zoom · drag: move · {w} × {h} px",
            w=pix.width(), h=pix.height()))
        size = (pix.width(), pix.height())
        if self.isVisible() and size != self._shown_size:
            self.view.fit()
        self._shown_size = size

    def set_note(self, note: str) -> None:
        pix = self.view._item.pixmap()
        self.info.setText((note + " · " if note else "") + tr(
            "Wheel: zoom · drag: move · {w} × {h} px",
            w=pix.width(), h=pix.height()))

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self.view.fit()


# ---- Clicking a light into place ----------------------------------------------

def _make_pick_tool(prompt: str, done, cancelled):
    """A one-click tool: ``done(point)`` with the SNAPPED point (a post tip,
    a ceiling, an endpoint), ``cancelled()`` on Esc. Built here and not at
    module level: a module-level Tool would get its own Extensions-menu
    entry (core/extensions.py), and the panel is the only way in."""
    from tools.base import Tool

    class _PickPoint(Tool):
        name = prompt
        shortcut = None
        uses_snap = True

        def __init__(self) -> None:
            self.hover_point = None

        def on_activate(self, viewport) -> None:
            self.hover_point = None

        def on_deactivate(self, viewport) -> None:
            self.hover_point = None

        def on_hover(self, ctx) -> None:
            self.hover_point = ctx.world
            ctx.viewport.update()

        def on_click(self, ctx) -> None:
            face = ctx.snap is not None and ctx.snap.kind == "on_face"
            done(QVector3D(ctx.world), face, _facing(ctx))

        def on_key(self, viewport, key, modifiers) -> bool:
            if key == Qt.Key_Escape:
                cancelled()
                return True
            return False

        def rubber_band_lines(self):
            return []

    return _PickPoint()


def _facing(ctx):
    """The normal of the face under the click, turned to the side the
    camera sees, or ``None`` off any face: where an area light put on a
    ceiling or a wall shines."""
    vp = ctx.viewport
    try:
        face = vp.pick_face(ctx.screen.x(), ctx.screen.y())
        n = QVector3D(face.normal) if face is not None else None
    except Exception:                          # noqa: BLE001 — no face then
        return None
    if n is None or n.length() < 1e-9:
        return None
    n = n.normalized()
    if QVector3D.dotProduct(vp.camera.eye() - ctx.world, n) < 0.0:
        n = -n
    return n


# ---- The panel ---------------------------------------------------------------------

class SyncSession(QObject):
    """«Sync with the view»: one Blender kept open with the scene loaded;
    whenever the camera comes to rest somewhere new, it renders a quick
    draft of that view (issue #181, Marco: «me detenga y la ventana del
    render automáticamente detecte y haga el render»).

    Only the camera travels to Blender; an edit to the model, its lights or
    the image settings reloads the scene once. A request made while Blender
    is busy is not queued: when the running image is done, the camera as it
    is THEN is rendered, so it never falls behind a camera already left."""

    image = Signal(object)          # Path of a finished draft
    state = Signal(str)             # a line for the viewer and the panel

    POLL_MS = 150

    def __init__(self, panel) -> None:
        super().__init__(panel)
        self.panel = panel
        self._proc: QProcess | None = None
        self._ready = False
        self._busy = False
        self._buf = ""
        self._scene_key = None      # what the loaded scene was built from
        self._seen_key = None       # camera as last polled
        self._still_since = 0.0
        self._done_key = None       # camera of the image on screen (or asked)
        self._count = 0
        self._work: Path | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self._poll)

    @property
    def active(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        if self.active:
            return
        self._done_key = None
        self._seen_key = None
        self._timer.start()
        self._poll()

    def stop(self) -> None:
        self._timer.stop()
        self._shutdown()

    # ---- Watching the camera ---------------------------------------------
    def _poll(self) -> None:
        # Turning the panorama is like turning the camera: the scene stays
        # loaded and the draft waits for it to come to rest.
        panorama = self.panel._panorama()
        cam_key = rb.camera_key(self.panel.app.viewport.camera) + (
            (panorama["rotation"], panorama["strength"]) if panorama else ())
        now = time.monotonic()
        if cam_key != self._seen_key:
            self._seen_key = cam_key
            self._still_since = now
            return
        if QApplication.mouseButtons() != Qt.NoButton:
            self._still_since = now          # still dragging, only paused
            return
        if (now - self._still_since) * 1000 < rb.SYNC_REST_MS:
            return
        scene_key = self.panel._sync_scene_key()
        if scene_key != self._scene_key:
            self._load(scene_key)
            return
        if cam_key != self._done_key and self._ready and not self._busy:
            self._render(cam_key)

    # ---- The Blender that waits ------------------------------------------
    def _load(self, scene_key) -> None:
        self._shutdown()
        self._scene_key = scene_key
        self._done_key = None
        panel = self.panel
        st = _state(panel.app)
        if panel._panorama_missing():
            # Wait for one: choosing it changes the key and loads the scene.
            self.state.emit(tr("Choose a 360° panorama under Ambience "
                               "first."))
            return
        base = _work_dir()
        self._work = base.with_name(base.name + "-sync")
        self.state.emit(tr("Loading the scene into Blender…"))
        try:
            job = rb.write_job(
                panel.app.scene, panel.app.viewport.camera, self._work,
                engine=panel._engine.currentData(), quality=0,
                width=rb.SYNC_WIDTH, height=self._height(),
                ground=panel._ground.isChecked(), ambience=st["ambience"],
                lights=st["lights"], sun_scale=st["sun_scale"],
                soft_spread=_soft_shadows(panel.app)[1],
                panorama_light=st["panorama_light"],
                panorama_sun=st["panorama_sun"], serve=True,
                style_sky=st["style_sky"], section=_section(panel.app),
                camera_settings=st["camera"],
                backdrop=panel._backdrop.isChecked())
        except Exception as exc:  # noqa: BLE001 - say it, do not crash
            self.state.emit(str(exc))
            self._timer.stop()
            return
        argv = rb.command(panel._found, job)
        proc = QProcess(self)
        env = QProcessEnvironment()
        for k, v in rb.clean_env().items():
            env.insert(k, v)
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self._read)
        proc.finished.connect(self._ended)
        self._proc = proc
        self._ready = self._busy = False
        self._buf = ""
        proc.start(argv[0], argv[1:])

    def _height(self) -> int:
        return max(2, round(rb.SYNC_WIDTH / self.panel._aspect()))

    def _render(self, cam_key) -> None:
        self._count += 1
        out = self._work / f"sync-{self._count:04d}.png"
        stale = self._work / f"sync-{self._count - 3:04d}.png"
        if stale.exists():                     # keep the last few only
            try:
                stale.unlink()
            except OSError:
                pass
        self._busy = True
        self._done_key = cam_key
        self.state.emit(tr("Rendering the view…"))
        self._proc.write(rb.sync_request(
            self.panel.app.viewport.camera, out, rb.SYNC_WIDTH,
            self._height(), self.panel._engine.currentData(),
            self.panel._panorama()).encode())

    def _read(self) -> None:
        if self._proc is None:
            return
        self._buf += bytes(self._proc.readAllStandardOutput()).decode(
            "utf-8", "replace")
        *lines, self._buf = self._buf.split("\n")
        for line in lines:
            if line.startswith("INGETRAZO ready"):
                self._ready = True
                self.state.emit(tr("In sync — stop moving to update"))
            elif line.startswith("INGETRAZO done "):
                self._busy = False
                self.image.emit(Path(line[len("INGETRAZO done "):].strip()))
                self.state.emit(tr("In sync — stop moving to update"))

    def _ended(self, *_a) -> None:
        if self.sender() is not self._proc:
            return
        self._proc = None
        self._ready = self._busy = False
        if self.active:
            self._scene_key = None             # try again at the next rest
            self.state.emit(tr("Blender stopped; it will start again"))

    def _shutdown(self) -> None:
        proc, self._proc = self._proc, None
        self._ready = self._busy = False
        self._scene_key = None
        if proc is None:
            return
        try:
            proc.finished.disconnect(self._ended)
        except (RuntimeError, TypeError):
            pass
        if proc.state() != QProcess.NotRunning:
            proc.write(b'{"quit": true}\n')
            proc.closeWriteChannel()
            if not proc.waitForFinished(1500):
                proc.kill()
                proc.waitForFinished(1000)
        proc.deleteLater()


def _Section(title: str, key: str, parent=None) -> FoldSection:
    """A folding section whose open state is kept under ``render/``."""
    return FoldSection(title, _SETTINGS + "open_" + key, parent)


_narrow = narrow
_form = wrapping_form


def _text_share(button: QPushButton) -> int:
    """The stretch that gives ``button`` a share of its row as wide as
    its words and the style's margins around them, next to the others."""
    return max(1, button.sizeHint().width())


class _FolderButton(QPushButton):
    """Shows a folder by its name, shortened to the room there is; the
    tooltip has the whole path."""

    def __init__(self) -> None:
        super().__init__()
        self._name = ""

    def set_folder(self, folder: Path | None) -> None:
        if folder is None:
            self._name = tr("Choose…")
            self.setToolTip(tr("Every finished render is saved in the folder "
                               "you choose, without replacing earlier ones"))
        else:
            self._name = folder.name or str(folder)      # a drive has no name
            self.setToolTip(str(folder))
        self._elide()

    def _elide(self) -> None:
        text = self.fontMetrics().elidedText(
            self._name, Qt.ElideMiddle, max(self.width() - 16, 24))
        self.setText(text.replace("&", "&&"))

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._elide()


class _StatusArea(QScrollArea):
    """How the render went, as tall as its text up to a limit: Blender's
    last lines after a failure scroll instead of pushing the panel away."""

    TALLEST = 110

    def __init__(self, label: QLabel) -> None:
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # A scroll area asks to grow, and the part it sits in would with it.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setWidget(label)
        self.fit()

    def fit(self) -> None:
        label = self.widget()
        self.setVisible(bool(label.text()))
        tall = label.heightForWidth(max(self.viewport().width(), 40))
        self.setFixedHeight(max(1, min(tall, self.TALLEST)))

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if ev.size().width() != ev.oldSize().width():
            self.fit()


class RenderPanel(QWidget):
    """Blender, image settings, ambience, lights and the render itself —
    top to bottom, sized for the side tray."""

    def __init__(self, app) -> None:
        super().__init__()
        self.app = app
        self._proc: QProcess | None = None
        self._work: Path | None = None
        self._image: Path | None = None
        self._asked: list = []          # the passes of the last render
        self._made: list = []           # … and those there are: (name, path)
        self._viewer = None
        self._log: list = []
        self._sync = SyncSession(self)
        self._sync.image.connect(self._synced)
        self._sync.state.connect(self._sync_state)
        QApplication.instance().aboutToQuit.connect(self._sync.stop)
        self._picking = None            # what the next click is for
        # The user's folder for the finished renders (None = only the
        # temporary one), the last image saved in it, and where the last
        # one it did not take still is.
        folder = str(QSettings().value(_SETTINGS + "folder", "") or "")
        self._folder: Path | None = Path(folder) if folder else None
        self._kept: Path | None = None
        self._unkept: Path | None = None
        self._keep_name = "render"
        self._saved = str(QSettings().value(rb.SETTINGS_KEY, "") or "")
        self._found = rb.find_blender(self._saved or None)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        # Never wider than the tray: the controls shrink instead (#181).
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll, 1)
        body = QWidget()
        body.setMinimumWidth(0)
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(8, 6, 8, 8)
        st = QSettings()

        # -- Blender
        sec = _Section(tr("Blender"), "blender")
        bl = QVBoxLayout(sec.body)
        row = QHBoxLayout()
        self._where = QLabel()
        self._where.setWordWrap(True)
        self._where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        _narrow(self._where)
        row.addWidget(self._where, 1)
        pick = QPushButton(tr("Choose…"))
        pick.clicked.connect(self._pick_blender)
        row.addWidget(pick)
        bl.addLayout(row)
        self._help = QFrame()
        self._help.setFrameShape(QFrame.StyledPanel)
        self._help_lay = QVBoxLayout(self._help)
        bl.addWidget(self._help)
        lay.addWidget(sec)

        # -- Image
        sec = _Section(tr("Image"), "image")
        form = _form(sec.body)
        self._engine = QComboBox()
        self._engine.addItem(tr("EEVEE — fast"), "eevee")
        self._engine.addItem(tr("Cycles — best quality"), "cycles")
        self._engine.setCurrentIndex(
            max(0, self._engine.findData(st.value(_SETTINGS + "engine",
                                                  "eevee"))))
        form.addRow(tr("Engine:"), self._engine)
        self._quality = QComboBox()
        for label in (tr("Draft"), tr("Medium"), tr("High")):
            self._quality.addItem(label)
        self._quality.setCurrentIndex(int(st.value(_SETTINGS + "quality", 1)))
        form.addRow(tr("Quality:"), self._quality)
        self._width = QSpinBox()
        self._width.setRange(320, 7680)
        self._width.setSingleStep(160)
        self._width.setValue(int(st.value(_SETTINGS + "width", 1920)))
        self._width.setSuffix(" px")
        self._width.valueChanged.connect(self._update_height)
        wrow = QHBoxLayout()
        self._height = QLabel()
        self._height.setToolTip(tr("The height follows the view's "
                                   "proportions"))
        wrow.addWidget(self._width, 1)
        wrow.addWidget(self._height)
        form.addRow(tr("Width:"), wrow)
        self._ground = QCheckBox(tr("Ground that catches the shadows"))
        self._ground.setChecked(
            str(st.value(_SETTINGS + "ground", "1")) != "0")
        form.addRow(self._ground)
        # The model alone, to lay over a photo or a sheet (#100).
        self._transparent = QCheckBox(tr("Transparent background"))
        self._transparent.setToolTip(tr(
            "No sky behind the model: a PNG with transparency. The ground "
            "keeps only the shadows that fall on it."))
        self._transparent.setChecked(
            str(st.value(_SETTINGS + "transparent", "0")) == "1")
        form.addRow(self._transparent)
        # The drone photo around the model, as the view shows it.
        self._backdrop = QCheckBox(tr("Include the drone survey, the "
                                      "reference images and the base map"))
        self._backdrop.setToolTip(tr(
            "The photogrammetric survey, the images placed in the model "
            "(an orthophoto under it, a plan) and the base map or the 3D "
            "terrain, where the view shows them and in the colours of "
            "their photo. Hidden ones stay out; the map takes only the "
            "tiles already downloaded."))
        self._backdrop.setChecked(
            str(st.value(_SETTINGS + "backdrop", "1")) != "0")
        form.addRow(self._backdrop)
        self._blend = QCheckBox(tr("Also keep the .blend file"))
        self._blend.setToolTip(tr("To retouch the scene in Blender "
                                  "afterwards"))
        self._blend.setChecked(str(st.value(_SETTINGS + "blend", "0")) == "1")
        form.addRow(self._blend)
        _narrow(self._engine, self._quality, self._width, self._ground,
                self._transparent, self._backdrop, self._blend)
        lay.addWidget(sec)

        # -- Passes: the pictures to retouch the image with
        self._passes = PassesSection()
        self._engine.currentIndexChanged.connect(
            lambda _i: self._passes.set_engine(self._engine.currentData()))
        self._passes.set_engine(self._engine.currentData())
        lay.addWidget(self._passes)

        # -- Ambience
        sec = _Section(tr("Ambience"), "ambience")
        form = _form(sec.body)
        self._ambience = QComboBox()
        for key, label in (("day", tr("Day — the sun of the Shadows panel")),
                           ("night", tr("Night — your lights")),
                           ("overcast", tr("Overcast — soft light")),
                           ("panorama", tr("360° panorama — the one in "
                                           "Styles"))):
            self._ambience.addItem(label, key)
        self._ambience.activated.connect(self._on_ambience)
        form.addRow(self._ambience)
        form.addRow(self._build_panorama())
        self._sun = QLabel()
        self._sun.setWordWrap(True)
        form.addRow(self._sun)
        # The day's sun: how strong, and — in the Shadows panel — when.
        self._sun_box = QWidget()
        sf = _form(self._sun_box)
        sf.setContentsMargins(0, 0, 0, 0)
        srow = QHBoxLayout()
        self._sun_scale = QSlider(Qt.Horizontal)
        self._sun_scale.setRange(10, 200)
        self._sun_scale.setSingleStep(5)
        self._sun_scale.setPageStep(25)
        self._sun_scale_lbl = QLabel()
        self._sun_scale_lbl.setMinimumWidth(44)
        self._sun_scale.valueChanged.connect(
            lambda v: self._sun_scale_lbl.setText(f"{v} %"))
        self._sun_scale.sliderReleased.connect(self._on_sun_scale)
        srow.addWidget(self._sun_scale, 1)
        srow.addWidget(self._sun_scale_lbl)
        sf.addRow(tr("Sun strength:"), srow)
        when = QPushButton(tr("Change date and time…"))
        when.setToolTip(tr("The Shadows panel: with the sun low, the sky "
                           "turns to a sunset"))
        when.clicked.connect(self._open_shadows)
        sf.addRow(when)
        form.addRow(self._sun_box)
        # The day's sky: the physical one, or the style's colours (#1698).
        self._style_sky = QCheckBox(tr("Sky and ground in the style's "
                                       "colours"))
        self._style_sky.setToolTip(tr(
            "The sky, horizon and ground of Styles instead of a real blue "
            "sky: the render keeps the colours of the view and a neutral "
            "light."))
        self._style_sky.toggled.connect(self._on_style_sky)
        form.addRow(self._style_sky)
        _narrow(self._ambience, self._sun, self._sun_scale, when,
                self._style_sky)
        lay.addWidget(sec)

        # -- Lights
        sec = _Section(tr("Lights"), "lights")
        ll = QVBoxLayout(sec.body)
        self._lights = QListWidget()
        self._lights.setMinimumHeight(70)
        self._lights.setMaximumHeight(150)
        self._lights.currentRowChanged.connect(self._on_light_selected)
        self._lights.itemChanged.connect(self._on_light_checked)
        ll.addWidget(self._lights)
        row = QHBoxLayout()
        add_point = QPushButton(tr("+ Point light"))
        add_point.clicked.connect(lambda: self._begin_pick("new", "point"))
        add_spot = QPushButton(tr("+ Spot"))
        add_spot.clicked.connect(lambda: self._begin_pick("new", "spot"))
        # A rectangle that shines one way: a ceiling panel, a light box.
        add_area = QPushButton(tr("+ Area light"))
        add_area.setToolTip(tr("A rectangle of light, as a ceiling panel or "
                               "a light box: click the ceiling or the wall "
                               "it goes on"))
        add_area.clicked.connect(lambda: self._begin_pick("new", "area"))
        self._del = QPushButton(tr("Delete"))
        self._del.clicked.connect(self._delete_light)
        # Each takes the share of the row its words need: shared evenly,
        # «+ Punto de luz» came out cut while «+ Foco» had room to spare.
        self._add_buttons = (add_point, add_spot, add_area)
        for b in self._add_buttons:
            row.addWidget(b, _text_share(b))
        _narrow(add_point, add_spot, add_area)
        ll.addLayout(row)
        self._editor = QWidget()
        ef = _form(self._editor)
        ef.setContentsMargins(0, 0, 0, 0)
        # Colour as a temperature: a slider over the black-body gradient,
        # from a candle to a blue sky, with the kelvins beside it.
        krow = QHBoxLayout()
        self._kelvin = QSlider(Qt.Horizontal)
        self._kelvin.setRange(rb.MIN_KELVIN, rb.MAX_KELVIN)
        self._kelvin.setSingleStep(100)
        self._kelvin.setPageStep(500)
        self._kelvin.setStyleSheet(_kelvin_groove())
        self._kelvin_spin = QSpinBox()
        self._kelvin_spin.setRange(rb.MIN_KELVIN, rb.MAX_KELVIN)
        self._kelvin_spin.setSingleStep(100)
        self._kelvin_spin.setSuffix(" K")
        self._kelvin.valueChanged.connect(self._kelvin_spin.setValue)
        self._kelvin_spin.valueChanged.connect(self._kelvin.setValue)
        self._kelvin_spin.valueChanged.connect(self._name_kelvin)
        self._kelvin.sliderReleased.connect(self._on_light_edited)
        self._kelvin_spin.editingFinished.connect(self._on_light_edited)
        krow.addWidget(self._kelvin, 1)
        krow.addWidget(self._kelvin_spin)
        ef.addRow(tr("Colour:"), krow)
        self._kelvin_name = QLabel()
        self._kelvin_name.setStyleSheet("color: palette(mid);")
        ef.addRow("", self._kelvin_name)
        self._power = QDoubleSpinBox()
        self._power.setRange(1.0, 100000.0)
        self._power.setDecimals(0)
        self._power.setSingleStep(50.0)
        self._power.setSuffix(" W")
        self._power.editingFinished.connect(self._on_light_edited)
        ef.addRow(tr("Power:"), self._power)
        self._angle = QDoubleSpinBox()
        self._angle.setRange(5.0, 175.0)
        self._angle.setDecimals(0)
        self._angle.setSuffix(" °")
        self._angle.editingFinished.connect(self._on_light_edited)
        self._angle_label = QLabel(tr("Opening:"))
        ef.addRow(self._angle_label, self._angle)
        # An area light's rectangle: across (east–west when it faces down)
        # and deep.
        zrow = QHBoxLayout()
        lo, hi = rb.AREA_SIZE_RANGE
        self._size_w, self._size_d = QDoubleSpinBox(), QDoubleSpinBox()
        for w in (self._size_w, self._size_d):
            w.setRange(lo, hi)
            w.setDecimals(2)
            w.setSingleStep(0.1)
            w.setSuffix(" m")
            w.editingFinished.connect(self._on_light_edited)
        zrow.addWidget(self._size_w, 1)
        zrow.addWidget(QLabel("×"))
        zrow.addWidget(self._size_d, 1)
        self._size_label = QLabel(tr("Size:"))
        self._size_box = QWidget()
        self._size_box.setLayout(zrow)
        zrow.setContentsMargins(0, 0, 0, 0)
        ef.addRow(self._size_label, self._size_box)
        # A spot's aim in numbers: its compass heading and how far it
        # tilts down (90° = straight down); Aim… does it with a click.
        self._heading = QDoubleSpinBox()
        self._heading.setRange(0.0, 359.0)
        self._heading.setDecimals(0)
        self._heading.setSingleStep(15.0)
        self._heading.setWrapping(True)
        self._heading.setSuffix(" °")
        self._heading.setToolTip(tr("0° north (green axis), 90° east (red "
                                    "axis)"))
        self._heading.editingFinished.connect(self._on_aim_edited)
        self._heading_label = QLabel(tr("Heading:"))
        ef.addRow(self._heading_label, self._heading)
        self._tilt = QDoubleSpinBox()
        self._tilt.setRange(-90.0, 90.0)
        self._tilt.setDecimals(0)
        self._tilt.setSingleStep(15.0)
        self._tilt.setSuffix(" °")
        self._tilt.setToolTip(tr("90° straight down, 0° level, negative "
                                 "upward"))
        self._tilt.editingFinished.connect(self._on_aim_edited)
        self._tilt_label = QLabel(tr("Tilt down:"))
        ef.addRow(self._tilt_label, self._tilt)
        row = QHBoxLayout()
        self._move = QPushButton(tr("Place again"))
        self._move.clicked.connect(lambda: self._begin_pick("move"))
        self._aim = QPushButton(tr("Aim…"))
        self._aim.setToolTip(tr("Click the point the spot looks at"))
        self._aim.clicked.connect(lambda: self._begin_pick("aim"))
        row.addWidget(self._move)
        row.addWidget(self._aim)
        row.addWidget(self._del)
        ef.addRow(row)
        _narrow(self._size_w, self._size_d)
        _narrow(self._kelvin, self._power, self._angle, self._heading,
                self._tilt, self._move, self._aim, self._del,
                self._kelvin_name)
        ll.addWidget(self._editor)
        hint = QLabel(tr("Click on the model to place a light — on a lamp "
                         "post, a ceiling, a bench. At night they are the "
                         "only light besides a faint moon."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(mid);")
        _narrow(hint)
        ll.addWidget(hint)
        lay.addWidget(sec)

        # -- Camera: exposure, white balance, depth of field
        lay.addWidget(self._build_camera())
        # -- Scenes: several in a row, one image each
        lay.addWidget(self._build_scenes())
        # Where the rest is: an extension with much more for the render.
        more = QLabel('<a href="#studio">' + tr(
            "More options: Render…") + "</a>")
        more.setToolTip(tr("Looks, one-click lights, a live preview, "
                           "retouching without rendering again… in "
                           "the Render panel"))
        more.setTextFormat(Qt.RichText)
        more.linkActivated.connect(lambda _l: self._open_studio())
        _narrow(more)
        lay.addWidget(more)

        lay.addStretch(1)

        # -- Render: the button, the progress and a word on how it went,
        # below the scrolling settings and so always in sight — it is what
        # the panel is for. The finished image opens in its own window,
        # which has Save and Open folder (Marco: those belong with the
        # image, not the tray); the status line keeps a link back to it.
        # What the tray has is where the NEXT renders go, chosen before the
        # first one, with a small button to look there.
        foot = QFrame()
        rl = QVBoxLayout(foot)
        rl.setContentsMargins(8, 6, 8, 8)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Save in:")))
        self._folder_btn = _FolderButton()
        self._folder_btn.clicked.connect(self._pick_folder)
        row.addWidget(self._folder_btn, 1)
        self._folder_open = QToolButton()
        self._folder_open.setIcon(tool_icon("folder_open"))
        self._folder_open.setProperty("icon_key", "folder_open")
        self._folder_open.setIconSize(QSize(18, 18))
        self._folder_open.setToolTip(tr("Open folder"))
        self._folder_open.setAccessibleName(tr("Open folder"))
        self._folder_open.clicked.connect(self._open_folder)
        row.addWidget(self._folder_open)
        self._folder_clear = QToolButton()
        self._folder_clear.setText("×")
        self._folder_clear.setToolTip(tr(
            "Stop saving in this folder (nothing in it is deleted)"))
        self._folder_clear.clicked.connect(lambda: self._set_folder(None))
        row.addWidget(self._folder_clear)
        rl.addLayout(row)
        self._show_folder()
        self._go = QPushButton(tr("Render"))
        self._go.setMinimumHeight(36)
        font = self._go.font()
        font.setBold(True)
        self._go.setFont(font)
        self._go.clicked.connect(self._start)
        self._stop = QPushButton(tr("Cancel render"))
        self._stop.setMinimumHeight(self._go.minimumHeight())
        self._stop.clicked.connect(self._cancel)
        self._stop.setVisible(False)
        rl.addWidget(self._go)
        rl.addWidget(self._stop)
        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setVisible(False)
        rl.addWidget(self._bar)
        self._sync_box = QCheckBox(tr("Sync with the view"))
        self._sync_box.setToolTip(tr(
            "Stop moving in the model and a quick draft of what you see is "
            "rendered in the image window by itself; «Render» still makes "
            "the final image"))
        self._sync_box.toggled.connect(self.set_sync)
        rl.addWidget(self._sync_box)
        self._status = QLabel()
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.RichText)
        self._status.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._status.linkActivated.connect(lambda _l: self._open_viewer())
        _narrow(self._folder_btn, self._go, self._stop, self._sync_box,
                self._status)
        self._status_area = _StatusArea(self._status)
        rl.addWidget(self._status_area)
        outer.addWidget(foot)

        # What is said under the ambience depends on these two as well.
        self._engine.currentIndexChanged.connect(
            lambda _i: self._update_sun())
        self._ground.toggled.connect(lambda _on: self._update_sun())
        self._update_height()
        self._update_where()
        self.refresh_lights()

    def _build_panorama(self) -> QWidget:
        """The 360° picture: the one of the style, changed and turned here
        as in Styles, plus how much it lights the render."""
        self._pano_box = QWidget()
        pf = _form(self._pano_box)
        pf.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self._pano_btn = QPushButton(tr("Choose…"))
        self._pano_btn.setAccessibleName(tr("Panorama"))
        self._pano_btn.clicked.connect(self._pick_panorama)
        self._pano_clear = QPushButton("×")
        self._pano_clear.setFixedWidth(28)
        self._pano_clear.setToolTip(tr("Remove the panorama"))
        self._pano_clear.setAccessibleName(tr("Remove the panorama"))
        self._pano_clear.clicked.connect(self._clear_panorama)
        row.addWidget(self._pano_btn, 1)
        row.addWidget(self._pano_clear)
        pf.addRow(tr("Image:"), row)
        from views.panorama_pick import RotationControl
        self._pano_rotation = RotationControl()
        self._pano_rotation.valueChanged.connect(self._on_pano_rotation)
        pf.addRow(tr("Rotation:"), self._pano_rotation)
        row = QHBoxLayout()
        self._pano_light = QSlider(Qt.Horizontal)
        lo, hi = rb.PANORAMA_LIGHT_RANGE
        self._pano_light.setRange(round(lo * 100), round(hi * 100))
        self._pano_light.setSingleStep(5)
        self._pano_light.setPageStep(25)
        self._pano_light.setAccessibleName(tr("Light:"))
        self._pano_light.setToolTip(tr("How bright the panorama is in the "
                                       "render; the view does not change"))
        self._pano_light_lbl = QLabel()
        self._pano_light_lbl.setMinimumWidth(44)
        self._pano_light.valueChanged.connect(
            lambda v: self._pano_light_lbl.setText(f"{v} %"))
        self._pano_light.valueChanged.connect(self._on_pano_light)
        self._pano_light.sliderReleased.connect(self._on_pano_light)
        row.addWidget(self._pano_light, 1)
        row.addWidget(self._pano_light_lbl)
        pf.addRow(tr("Light:"), row)
        self._pano_sun = QCheckBox(tr("Add the sun of Shadows"))
        self._pano_sun.setToolTip(tr(
            "For a JPG or PNG, which gives hardly any shadows; an HDR "
            "picture usually brings its own sun"))
        self._pano_sun.clicked.connect(self._on_pano_sun)
        pf.addRow(self._pano_sun)
        _narrow(self._pano_btn, self._pano_rotation, self._pano_light,
                self._pano_sun)
        return self._pano_box

    def _build_camera(self) -> FoldSection:
        """Exposure and white balance as on a photo camera, and an optional
        depth of field focused with a click on the model. Saved with the
        document, only when changed: nothing set renders as always."""
        sec = FoldSection(tr("Camera"), _SETTINGS + "open_camera", None,
                          default_open=False)
        form = _form(sec.body)
        self._exposure = QDoubleSpinBox()
        lo, hi = rb.EXPOSURE_RANGE
        self._exposure.setRange(lo, hi)
        self._exposure.setDecimals(1)
        self._exposure.setSingleStep(0.1)
        self._exposure.setSuffix(" EV")
        self._exposure.setToolTip(tr(
            "Brighter or darker, in stops of light: +1 doubles the light, "
            "−1 halves it. 0 is the ambience's own"))
        self._exposure.editingFinished.connect(self._on_camera_edited)
        form.addRow(tr("Exposure:"), self._exposure)
        wrow = QHBoxLayout()
        self._wb = QSlider(Qt.Horizontal)
        self._wb_spin = QSpinBox()
        lo, hi = rb.WHITE_BALANCE_RANGE
        for w in (self._wb, self._wb_spin):
            w.setRange(lo, hi)
            w.setSingleStep(100)
        self._wb.setPageStep(500)
        self._wb.setStyleSheet(_kelvin_groove(lo, hi, flip=True))
        self._wb_spin.setSuffix(" K")
        self._wb.valueChanged.connect(self._wb_spin.setValue)
        self._wb_spin.valueChanged.connect(self._wb.setValue)
        self._wb.sliderReleased.connect(self._on_camera_edited)
        self._wb_spin.editingFinished.connect(self._on_camera_edited)
        tip = tr("The light of this temperature comes out white, as with a "
                 "camera's white balance. 6500 K (daylight) changes nothing; "
                 "less makes the picture cooler, more warmer")
        self._wb.setToolTip(tip)
        self._wb_spin.setToolTip(tip)
        wrow.addWidget(self._wb, 1)
        wrow.addWidget(self._wb_spin)
        form.addRow(tr("White balance:"), wrow)
        self._dof = QCheckBox(tr("Depth of field"))
        self._dof.setToolTip(tr("Only what is about as far as the point in "
                                "focus is sharp; nearer and farther blur"))
        self._dof.clicked.connect(self._on_dof)
        form.addRow(self._dof)
        self._fstop = QComboBox()
        for f in rb.FSTOPS:
            self._fstop.addItem(f"f/{f:g}", f)
        self._fstop.setToolTip(tr("The aperture: the smaller the number, "
                                  "the more blurs"))
        self._fstop.activated.connect(lambda _i: self._on_camera_edited())
        form.addRow(tr("Aperture:"), self._fstop)
        frow = QHBoxLayout()
        self._focus_btn = QPushButton(tr("Focus on…"))
        self._focus_btn.setToolTip(tr("Click the point of the model that "
                                      "must be sharp"))
        self._focus_btn.clicked.connect(lambda: self._begin_pick("focus"))
        frow.addWidget(self._focus_btn)
        self._focus_lbl = QLabel()
        self._focus_lbl.setWordWrap(True)
        self._focus_lbl.setStyleSheet("color: palette(mid);")
        frow.addWidget(self._focus_lbl, 1)
        form.addRow(frow)
        _narrow(self._exposure, self._wb, self._wb_spin, self._dof,
                self._fstop, self._focus_btn, self._focus_lbl)
        return sec

    def _update_camera(self, st: dict) -> None:
        cam = st["camera"]
        for w, v in ((self._exposure, cam["exposure"]),
                     (self._wb, cam["white_balance"]),
                     (self._wb_spin, cam["white_balance"])):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self._dof.setChecked(cam["dof"])
        i = min(range(len(rb.FSTOPS)),
                key=lambda k: abs(rb.FSTOPS[k] - cam["fstop"]))
        self._fstop.setCurrentIndex(i)
        for w in (self._fstop, self._focus_btn, self._focus_lbl):
            w.setEnabled(cam["dof"])
        if cam["focus"] is None:
            self._focus_lbl.setText(tr("No point yet: without one, all is "
                                       "sharp"))
        else:
            cfg = rb.camera_dict(self.app.viewport.camera)
            d = rb.focus_distance(cfg["eye"], cfg["target"], cam["focus"])
            self._focus_lbl.setText(tr("{d} m ahead of this view",
                                       d=f"{d:.2f}"))

    def _on_camera_edited(self, *_a) -> None:
        st = _state(self.app)
        cam = dict(st["camera"], exposure=round(self._exposure.value(), 1),
                   white_balance=int(self._wb_spin.value()),
                   fstop=float(self._fstop.currentData()))
        if rb.clean_camera(cam) != st["camera"]:
            st["camera"] = cam
            _store(self.app, st)

    def _on_dof(self, on: bool) -> None:
        st = _state(self.app)
        st["camera"] = dict(st["camera"], dof=bool(on))
        _store(self.app, st)
        if on and st["camera"]["focus"] is None:
            self._begin_pick("focus")

    def _build_scenes(self) -> FoldSection:
        """The saved scenes, ticked to render one after another — each with
        its camera, style, layers, section and hidden objects — into the
        folder of «Save in», one image named after each."""
        sec = FoldSection(tr("Scenes"), _SETTINGS + "open_scenes", None,
                          default_open=False)
        sl = QVBoxLayout(sec.body)
        self._scene_list = QListWidget()
        self._scene_list.setMinimumHeight(60)
        self._scene_list.setMaximumHeight(160)
        self._scene_list.itemChanged.connect(lambda _i: self._count_scenes())
        sl.addWidget(self._scene_list)
        row = QHBoxLayout()
        every = QPushButton(tr("All"))
        every.clicked.connect(lambda: self._tick_scenes(True))
        none = QPushButton(tr("None"))
        none.clicked.connect(lambda: self._tick_scenes(False))
        _narrow(every, none)
        row.addWidget(every)
        row.addWidget(none)
        sl.addLayout(row)
        self._scenes_go = QPushButton(tr("Render the scenes"))
        self._scenes_go.setToolTip(tr(
            "One image per ticked scene, with the scene's camera, style, "
            "layers and section, saved in the folder of «Save in» with the "
            "scene's name"))
        self._scenes_go.clicked.connect(self._start_scenes)
        sl.addWidget(self._scenes_go)
        self._scenes_hint = QLabel()
        self._scenes_hint.setWordWrap(True)
        self._scenes_hint.setStyleSheet("color: palette(mid);")
        sl.addWidget(self._scenes_hint)
        _narrow(self._scene_list, every, none, self._scenes_go,
                self._scenes_hint)
        self._scenes_off: set = set()          # names the user unticked
        return sec

    def refresh_scenes(self) -> None:
        """The document's scenes, ticked unless the user unticked them."""
        views = list(getattr(self.app.scene, "saved_views", []) or [])
        lst = self._scene_list
        lst.blockSignals(True)
        lst.clear()
        for view in views:
            item = QListWidgetItem(view.name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if view.name in self._scenes_off
                               else Qt.Checked)
            lst.addItem(item)
        lst.blockSignals(False)
        self._count_scenes(remember=False)

    def _tick_scenes(self, on: bool) -> None:
        lst = self._scene_list
        lst.blockSignals(True)
        for i in range(lst.count()):
            lst.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        lst.blockSignals(False)
        self._count_scenes()

    def _count_scenes(self, remember: bool = True) -> None:
        lst = self._scene_list
        if remember:
            for i in range(lst.count()):
                item = lst.item(i)
                if item.checkState() == Qt.Checked:
                    self._scenes_off.discard(item.text())
                else:
                    self._scenes_off.add(item.text())
        n = len(self.ticked_scenes())
        self._scenes_go.setEnabled(n > 0 and self._found is not None
                                   and self._proc is None)
        self._scenes_hint.setText(
            tr("This model has no scenes yet: keep a view as a scene in the "
               "Scenes panel.") if not lst.count()
            else tr("{n} scene(s) ticked.", n=n))

    def ticked_scenes(self) -> list:
        """The saved scenes ticked in the list, in the document's order."""
        views = list(getattr(self.app.scene, "saved_views", []) or [])
        lst = self._scene_list
        if lst.count() != len(views):
            return [v for v in views if v.name not in self._scenes_off]
        return [v for i, v in enumerate(views)
                if lst.item(i).checkState() == Qt.Checked]

    def _open_studio(self) -> None:
        """Render Studio's panel; without it, the Extension manager looking
        for it, and where that cannot open, the extensions page of the
        website."""
        win = self.app.window
        dock = studio_dock(win)
        if dock is not None:
            try:
                self.app.show_panel(dock)
                return
            except Exception:  # noqa: BLE001 — the manager, as before
                pass
        opener = getattr(win, "_on_manage_extensions", None)
        try:
            opener(search="Render Studio")
        except TypeError:
            open_url(STUDIO_URL)

    # ---- Blender -------------------------------------------------------------
    def _update_where(self) -> None:
        kind = rb.package_kind()
        if self._found is not None and kind != "snap":
            self._where.setText(self._found.where)
            self._go.setEnabled(self._proc is None)
            self._help.setVisible(False)
            return
        self._go.setEnabled(False)
        self._where.setText(tr("Blender is not installed, or IngeTrazo "
                               "cannot reach it."))
        self._fill_help(kind)

    def _fill_help(self, kind: str) -> None:
        """The steps for this package, each command ready to copy."""
        while self._help_lay.count():
            w = self._help_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        title = QLabel("<b>" + tr("How to render with Blender") + "</b>")
        self._help_lay.addWidget(title)
        for text, cmd in rb.install_steps(kind):
            lbl = QLabel(tr(text))
            lbl.setWordWrap(True)
            self._help_lay.addWidget(lbl)
            if cmd:
                row = QWidget()
                h = QHBoxLayout(row)
                h.setContentsMargins(0, 0, 0, 0)
                field = QLineEdit(cmd)
                field.setReadOnly(True)
                field.setCursorPosition(0)
                copy = QPushButton(tr("Copy"))
                copy.clicked.connect(
                    lambda _=False, c=cmd: QApplication.clipboard().setText(c))
                h.addWidget(field, 1)
                h.addWidget(copy)
                self._help_lay.addWidget(row)
        if kind != "snap":
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            web = QPushButton(tr("Open blender.org"))
            web.clicked.connect(lambda: open_url(rb.DOWNLOAD_URL))
            again = QPushButton(tr("Search again"))
            again.clicked.connect(self._search_again)
            h.addWidget(web)
            h.addWidget(again)
            h.addStretch(1)
            self._help_lay.addWidget(row)
        self._help.setVisible(True)

    def _search_again(self) -> None:
        self._found = rb.find_blender(self._saved or None)
        self._update_where()
        self._say(tr("Blender found.") if self._found else tr(
            "Still no Blender. When it is installed, press Search again."))

    def _pick_blender(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Where is Blender?"), "",
            tr("Blender (blender blender.exe Blender);;All files (*)"))
        if not path:
            return
        QSettings().setValue(rb.SETTINGS_KEY, path)
        self._saved = path
        self._found = rb.find_blender(path)
        self._update_where()

    # ---- Image settings ------------------------------------------------------
    def _aspect(self) -> float:
        vp = self.app.viewport
        return max(vp.width(), 1) / max(vp.height(), 1)

    def _update_height(self) -> None:
        h = max(2, round(self._width.value() / self._aspect()))
        self._height.setText(f"× {h} px")

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._update_height()          # the view may have been resized
        self._update_sun()             # …and its soft shadows changed

    def _remember_settings(self) -> None:
        st = QSettings()
        st.setValue(_SETTINGS + "engine", self._engine.currentData())
        st.setValue(_SETTINGS + "quality", self._quality.currentIndex())
        st.setValue(_SETTINGS + "width", self._width.value())
        st.setValue(_SETTINGS + "ground", "1" if self._ground.isChecked()
                    else "0")
        st.setValue(_SETTINGS + "transparent",
                    "1" if self._transparent.isChecked() else "0")
        st.setValue(_SETTINGS + "blend", "1" if self._blend.isChecked()
                    else "0")
        st.setValue(_SETTINGS + "backdrop",
                    "1" if self._backdrop.isChecked() else "0")

    def _say(self, text: str) -> None:
        self._status.setText(text)
        self._status_area.fit()

    # ---- Where the renders go --------------------------------------------
    def _show_folder(self) -> None:
        self._folder_btn.set_folder(self._folder)
        self._folder_clear.setVisible(self._folder is not None)

    def _pick_folder(self) -> None:
        path = file_dialogs.getExistingDirectory(
            self, tr("Folder for the renders"),
            str(self._folder) if self._folder is not None else "")
        if path:
            self._set_folder(Path(path))

    def _set_folder(self, folder: Path | None) -> None:
        self._folder = folder
        self._kept = None
        self._unkept = None
        QSettings().setValue(_SETTINGS + "folder",
                             str(folder) if folder is not None else "")
        self._show_folder()

    def _render_name(self) -> str:
        doc = getattr(self.app.window, "_current_path", None)
        return Path(doc).stem + "-render" if doc else "render"

    def _keep(self) -> str:
        """Save the finished render in the user's folder; what to say."""
        self._kept = None
        self._unkept = None
        if self._folder is None:
            return tr("Done.")
        try:
            # The passes too: in the temporary folder only, they were lost
            # to whoever renders straight into a folder of their own.
            preview = rb.pass_path(self._work, "cryptomatte")
            passes = [p for _name, p in self._made if p != preview]
            if self._made:
                passes.append(rb.passes_exr(self._work))
            self._kept = rb.keep_render(self._work, self._folder,
                                        self._keep_name, passes=passes)
        except OSError as exc:
            self._unkept = self._work
            return tr("The image could not be saved in {folder} ({e}). It is "
                      "in the temporary folder: press «Open folder».",
                      folder=self._folder, e=exc.strerror or exc)
        return tr("Saved as {name}.", name=self._kept.name)

    # ---- Ambience ------------------------------------------------------------
    def _on_ambience(self, _i) -> None:
        st = _state(self.app)
        st["ambience"] = self._ambience.currentData()
        _store(self.app, st)
        self._update_sun()

    # The panorama is the style's: one picture for the view and the render.
    def _panorama(self):
        """What the render takes from it, or None with another ambience."""
        st = _state(self.app)
        if st["ambience"] != "panorama":
            return None
        return rb.panorama_dict(self.app.scene, st["panorama_light"])

    def _panorama_missing(self) -> bool:
        return (_state(self.app)["ambience"] == "panorama"
                and not rb.style_panorama(self.app.scene))

    def _edit_style(self, change) -> None:
        """``change(style)`` on the style of the view that is rendered."""
        win = self.app.window
        win.keep_other_views_style()
        change(self.app.scene.display_style)
        win._sync_style_menu()           # Styles and this panel show it
        win.repaint_styled()

    def _pick_panorama(self) -> None:
        from views.panorama_pick import choose_panorama, put_panorama
        path = choose_panorama(self, self.app.window,
                               self.app.scene.display_style.panorama)
        if path:
            self._edit_style(lambda style: put_panorama(style, path))

    def _clear_panorama(self) -> None:
        from views.panorama_pick import remove_panorama
        self._edit_style(remove_panorama)

    def _on_pano_rotation(self, value: float) -> None:
        def turn(style):
            style.panorama_rotation = value
        self._edit_style(turn)

    def _on_pano_light(self, *_a) -> None:
        if self._pano_light.isSliderDown():
            return                       # one undo step, when let go
        st = _state(self.app)
        value = self._pano_light.value() / 100.0
        if abs(st["panorama_light"] - value) > 1e-6:
            st["panorama_light"] = value
            _store(self.app, st)

    def _on_pano_sun(self, on: bool) -> None:
        st = _state(self.app)
        st["panorama_sun"] = bool(on)
        _store(self.app, st)
        self._update_sun()

    def _update_panorama(self, st: dict) -> None:
        from core.panorama_backdrop import panorama_label
        self._pano_box.setVisible(st["ambience"] == "panorama")
        style = self.app.scene.display_style
        path = rb.style_panorama(self.app.scene)
        self._pano_btn.setText(panorama_label(path) if path
                               else tr("Choose…"))
        self._pano_btn.setToolTip(path)
        self._pano_clear.setEnabled(bool(path))
        self._pano_rotation.setEnabled(bool(path))
        for w, value in ((self._pano_rotation, style.panorama_rotation),
                         (self._pano_light,
                          round(st["panorama_light"] * 100))):
            w.blockSignals(True)
            w.setValue(value)
            w.blockSignals(False)
        self._pano_light_lbl.setText(f"{self._pano_light.value()} %")
        self._pano_sun.setChecked(st["panorama_sun"])

    def _on_sun_scale(self) -> None:
        st = _state(self.app)
        value = self._sun_scale.value() / 100.0
        if abs(st["sun_scale"] - value) > 1e-6:
            st["sun_scale"] = value
            _store(self.app, st)

    def _on_style_sky(self, on: bool) -> None:
        st = _state(self.app)
        if st["style_sky"] != bool(on):
            st["style_sky"] = bool(on)
            _store(self.app, st)

    def _open_shadows(self) -> None:
        """Drop the Shadows panel down from its toolbar button, where the
        date and the time of the sun are set."""
        from PySide6.QtWidgets import QToolButton, QWidgetAction
        # Found by the panel it holds: its tooltip is the title plus a
        # line of help, so comparing it with «Shadows» never matched.
        panel = getattr(self.app.window, "shadows_panel", None)
        if panel is None:
            return
        for btn in self.app.window.findChildren(QToolButton):
            menu = btn.menu()
            if menu is not None and any(
                    isinstance(a, QWidgetAction) and a.defaultWidget() is panel
                    for a in menu.actions()):
                btn.showMenu()
                return

    def _update_sun(self) -> None:
        amb = self._ambience.currentData()
        sh = getattr(self.app.scene, "shadows", None)
        st = _state(self.app)
        self._update_panorama(st)
        self._sun_box.setVisible(
            amb == "day" or (amb == "panorama" and st["panorama_sun"]))
        self._style_sky.setVisible(amb == "day")
        self._style_sky.blockSignals(True)
        self._style_sky.setChecked(st["style_sky"])
        self._style_sky.blockSignals(False)
        scale = int(round(st["sun_scale"] * 100))
        self._sun_scale.blockSignals(True)
        self._sun_scale.setValue(scale)
        self._sun_scale.blockSignals(False)
        self._sun_scale_lbl.setText(f"{scale} %")
        if amb == "night":
            n = sum(1 for lt in _state(self.app)["lights"] if lt["on"])
            self._sun.setText(tr("No sun: a dark sky, a faint moon and your "
                                 "{n} light(s) switched on.", n=n))
        elif amb == "overcast":
            self._sun.setText(tr("No sun: an even grey sky, soft shadows."))
        elif amb == "panorama":
            self._sun.setText(tr("The same panorama as in Styles: changing "
                                 "or turning it here changes it in the view "
                                 "too."))
        elif rb.sun_toward(self.app.scene) is None:
            self._sun.setText(tr("Night at the date and time of the Shadows "
                                 "panel: sky light only."))
        elif sh is not None:
            level, _spread = _soft_shadows(self.app)
            soft = (tr("Soft shadows: {level}",
                       level=tr(_SOFT_NAMES[level])) if level in _SOFT_NAMES
                    else tr("Sharp shadows (soft shadows are off)"))
            self._sun.setText(tr(
                "{d:02d}/{m:02d} at {h:02d}:{mi:02d}, from the Shadows panel.",
                d=sh.day, m=sh.month, h=sh.hour, mi=sh.minute) + "\n" + soft)

    # ---- Lights --------------------------------------------------------------
    def selected_index(self):
        row = self._lights.currentRow()
        return row if 0 <= row < self._lights.count() else None

    def refresh_lights(self) -> None:
        """Show what the document holds (after an edit, an undo, Open)."""
        if self._view_pick is not None:
            # The lights changed under the pick: let it go, so Supr never
            # deletes by an index that now names another light.
            self._view_pick = None
            self.app.release_pick()
        st = _state(self.app)
        i = self._ambience.findData(st["ambience"])
        self._ambience.blockSignals(True)
        self._ambience.setCurrentIndex(max(0, i))
        self._ambience.blockSignals(False)
        row = self._lights.currentRow()
        self._lights.blockSignals(True)
        self._lights.clear()
        for n, lt in enumerate(st["lights"], 1):
            kind = _kind_name(lt["kind"])
            label = lt["name"] or f"{kind} {n}"
            item = QListWidgetItem(f"{label} · {int(lt['power'])} W")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if lt["on"] else Qt.Unchecked)
            self._lights.addItem(item)
        if self._lights.count():
            self._lights.setCurrentRow(min(max(row, 0),
                                           self._lights.count() - 1))
        self._lights.blockSignals(False)
        self._on_light_selected(self._lights.currentRow())
        self._update_sun()
        self._update_camera(st)
        self.refresh_scenes()
        self.app.viewport.update()

    def _on_light_selected(self, row: int) -> None:
        lights = _state(self.app)["lights"]
        has = 0 <= row < len(lights)
        self._editor.setEnabled(has)
        self._del.setEnabled(has)
        if not has:
            self.app.viewport.update()
            return
        lt = lights[row]
        k = lt["kelvin"] if lt["kelvin"] is not None else rb.DEFAULT_KELVIN
        for w in (self._kelvin, self._kelvin_spin):
            w.blockSignals(True)
        self._kelvin.setValue(k)
        self._kelvin_spin.setValue(k)
        for w in (self._kelvin, self._kelvin_spin):
            w.blockSignals(False)
        self._name_kelvin(k)
        self._power.setValue(lt["power"])
        self._angle.setValue(lt["angle"])
        heading, tilt = rb.angles_from_aim(lt["dir"])
        self._heading.setValue(heading)
        self._tilt.setValue(tilt)
        spot = lt["kind"] == "spot"
        area = lt["kind"] == "area"
        size = lt.get("size", rb.DEFAULT_AREA_SIZE)
        self._size_w.setValue(size[0])
        self._size_d.setValue(size[1])
        for w in (self._angle, self._angle_label):
            w.setVisible(spot)
        for w in (self._size_box, self._size_label):
            w.setVisible(area)
        for w in (self._aim, self._heading, self._heading_label, self._tilt,
                  self._tilt_label):
            w.setVisible(spot or area)
        self.app.viewport.update()

    def _name_kelvin(self, k: int) -> None:
        self._kelvin_name.setText(_kelvin_name(int(k)))

    def _on_aim_edited(self) -> None:
        i = self.selected_index()
        st = _state(self.app)
        if i is None or i >= len(st["lights"]):
            return
        d = rb.aim_from_angles(self._heading.value(), self._tilt.value())
        lt = st["lights"][i]
        if any(abs(a - b) > 1e-6 for a, b in zip(
                d, [c / (math.hypot(*lt["dir"]) or 1.0) for c in lt["dir"]])):
            lt["dir"] = d
            _store(self.app, st)

    def _on_light_checked(self, item) -> None:
        row = self._lights.row(item)
        st = _state(self.app)
        if 0 <= row < len(st["lights"]):
            st["lights"][row]["on"] = item.checkState() == Qt.Checked
            _store(self.app, st)

    def _on_light_edited(self, *_a) -> None:
        i = self.selected_index()
        st = _state(self.app)
        if i is None or i >= len(st["lights"]):
            return
        lt = st["lights"][i]
        k = int(self._kelvin_spin.value())
        new = dict(lt, kelvin=k, color=list(rb.kelvin_to_rgb(k)),
                   power=float(self._power.value()),
                   angle=float(self._angle.value()))
        if lt["kind"] == "area":
            new["size"] = [round(self._size_w.value(), 2),
                           round(self._size_d.value(), 2)]
        if new != lt:
            st["lights"][i] = new
            _store(self.app, st)

    # ---- Picked in the viewport (Select tool; Supr deletes — #205) --------------
    _view_pick = None               # index of the light selected in the view

    def pick_light(self, viewport, px: float, py: float):
        """The light whose bulb is under the pixel (within its rays)."""
        best, best_d = None, 12.0
        for i, lt in enumerate(_state(self.app)["lights"]):
            p = viewport._world_to_pixel(QVector3D(*lt["pos"]))
            if p is None:
                continue
            d = math.hypot(p[0] - px, p[1] - py)
            if d <= best_d:
                best, best_d = i, d
        return best

    def on_light_picked(self, index) -> None:
        self._view_pick = index
        if index is not None and 0 <= index < self._lights.count():
            self._lights.setCurrentRow(index)
        self.app.viewport.update()

    def delete_light_at(self, index) -> None:
        st = _state(self.app)
        if 0 <= index < len(st["lights"]):
            del st["lights"][index]
            _store(self.app, st)

    def _delete_light(self) -> None:
        i = self.selected_index()
        st = _state(self.app)
        if i is not None and i < len(st["lights"]):
            del st["lights"][i]
            _store(self.app, st)

    def add_light(self, kind: str, point, on_face: bool = False,
                  normal=None) -> None:
        """A new light at ``point``: a point light a hand above a face it
        was clicked on (not buried in it); a spot aiming straight down; an
        area light 2 cm off the face it was clicked on (``normal``, toward
        the camera), shining away from it — down from a ceiling, into the
        room from a wall — or straight down off any face."""
        st = _state(self.app)
        pos = [point.x(), point.y(), point.z() + (0.1 if on_face
                                                  and kind == "point" else 0.0)]
        aim = [0.0, 0.0, -1.0]
        if kind == "area" and normal is not None:
            aim = [normal.x(), normal.y(), normal.z()]
            pos = [c + 0.02 * a for c, a in zip(pos, aim)]
        light = {
            "kind": kind, "pos": pos, "dir": aim,
            "kelvin": rb.DEFAULT_KELVIN,
            "power": rb.DEFAULT_POWER[kind], "angle": 60.0, "on": True,
            "name": ""}
        if kind == "area":
            light["size"] = list(rb.DEFAULT_AREA_SIZE)
        st["lights"].append(light)
        _store(self.app, st)
        self._lights.setCurrentRow(len(st["lights"]) - 1)

    def _begin_pick(self, purpose: str, kind: str | None = None) -> None:
        if purpose not in ("new", "focus") and self.selected_index() is None:
            return
        self._picking = (purpose, kind)
        prompts = {"new": tr("Click where the light goes"),
                   "move": tr("Click the light's new place"),
                   "aim": tr("Click the point the spot looks at"),
                   "focus": tr("Click the point that must be sharp")}
        tool = _make_pick_tool(prompts[purpose], self._picked, self._end_pick)
        vp = self.app.viewport
        vp.set_active_tool(tool)
        win = self.app.window
        win.statusBar().showMessage(prompts[purpose] + " — " +
                                    tr("Esc cancels"))
        vp.setFocus()

    def _picked(self, point, on_face: bool, normal=None) -> None:
        purpose, kind = self._picking or (None, None)
        i = self.selected_index()
        if purpose == "focus":
            st = _state(self.app)
            st["camera"] = dict(st["camera"], dof=True,
                                focus=[point.x(), point.y(), point.z()])
            _store(self.app, st)
        elif purpose == "new":
            self.add_light(kind, point, on_face, normal)
        elif purpose in ("move", "aim") and i is not None:
            st = _state(self.app)
            lt = st["lights"][i]
            if purpose == "move":
                lt["pos"] = [point.x(), point.y(), point.z()]
            else:
                d = [point.x() - lt["pos"][0], point.y() - lt["pos"][1],
                     point.z() - lt["pos"][2]]
                if math.hypot(*d) > 1e-6:
                    lt["dir"] = d
            _store(self.app, st)
        self._end_pick()

    def _end_pick(self) -> None:
        self._picking = None
        win = self.app.window
        win.statusBar().clearMessage()
        activate = getattr(win, "_activate_tool", None)
        if callable(activate):
            activate("select")

    # ---- Rendering -----------------------------------------------------------
    #: The scenes still to render in a row, and how it is going.
    _queue: list = []
    _queue_total = 0
    _queue_view = None
    _queue_stopped = False
    _no_wb = False

    def _start(self) -> None:
        if self._found is None or self._proc is not None:
            return
        if self._panorama_missing():
            self._status.setText(tr("Choose a 360° panorama under Ambience "
                                    "first."))
            return
        self._remember_settings()
        self._queue, self._queue_total, self._queue_view = [], 0, None
        self._run(self.app.viewport.camera, self._render_name())

    def _start_scenes(self) -> None:
        """Render the ticked scenes one after another, each into the
        folder of «Save in» under its own name."""
        if self._found is None or self._proc is not None:
            return
        views = self.ticked_scenes()
        if not views:
            self._say(tr("Tick the scenes to render first."))
            return
        if self._folder is None:
            self._pick_folder()
            if self._folder is None:
                self._say(tr("Choose the folder for the images first."))
                return
        self._remember_settings()
        self._queue = list(views)
        self._queue_total = len(views)
        self._queue_made: list = []            # (scene, image) saved
        self._queue_lost: list = []            # scenes without an image
        self._queue_names: list = []
        self._queue_stopped = False
        self._next_scene()

    def _next_scene(self) -> None:
        if not self._queue:
            self._end_scenes()
            return
        view = self._queue.pop(0)
        self._queue_view = view
        doc = getattr(self.app.window, "_current_path", None)
        name = rb.scene_file_stem(Path(doc).stem if doc else "", view.name,
                                  self._queue_names)
        self._queue_names.append(name)
        n = self._queue_total - len(self._queue)
        # The model shows the scene only while its job is written.
        with rb.SceneShown(self.app.scene, view) as camera:
            started = self._run(camera, name, tag=f"-{n:02d}")
        if not started:
            self._queue_lost.append(view.name)
            self._queue = []
            self._end_scenes()

    def _scene_prefix(self) -> str:
        if self._queue_view is None:
            return ""
        n = self._queue_total - len(self._queue)
        return tr("Scene {n} of {total}: {name}", n=n,
                  total=self._queue_total,
                  name=self._queue_view.name) + " — "

    def _end_scenes(self) -> None:
        import html
        made, lost = self._queue_made, self._queue_lost
        self._queue_view, self._queue_total = None, 0
        self._count_scenes(remember=False)
        text = tr("{n} scene(s) rendered and saved in {folder}.",
                  n=len(made), folder=self._folder)
        if self._queue_stopped:
            text = tr("Cancelled.") + " " + text
        out = html.escape(text)
        if made:
            out += ' <a href="#show">' + tr("Show image") + "</a>"
        if lost:
            out += "<br>" + html.escape(tr("Without an image: {names}.",
                                           names=", ".join(lost)))
        self._say(out)

    def _run(self, camera, name: str, tag: str = "") -> bool:
        """Write the job for ``camera`` and start Blender on it; the image
        will be kept as ``name``. False when the job could not be written."""
        st = _state(self.app)
        self._work = _work_dir(tag) if tag else _work_dir()
        self._keep_name = name
        try:
            job = rb.write_job(
                self.app.scene, camera, self._work,
                engine=self._engine.currentData(),
                quality=self._quality.currentIndex(),
                width=self._width.value(),
                height=max(2, round(self._width.value() / self._aspect())),
                ground=self._ground.isChecked(),
                keep_blend=self._blend.isChecked(),
                ambience=st["ambience"], lights=st["lights"],
                sun_scale=st["sun_scale"],
                soft_spread=_soft_shadows(self.app)[1],
                panorama_light=st["panorama_light"],
                panorama_sun=st["panorama_sun"],
                passes=self._passes.wanted(),
                style_sky=st["style_sky"],
                transparent=self._transparent.isChecked(),
                section=_section(self.app), camera_settings=st["camera"],
                backdrop=self._backdrop.isChecked())
        except Exception as exc:  # noqa: BLE001 - say it, do not crash
            QMessageBox.critical(self, tr("Render with Blender"), str(exc))
            return False
        argv = rb.command(self._found, job)
        proc = QProcess(self)
        env = QProcessEnvironment()
        for k, v in rb.clean_env().items():
            env.insert(k, v)
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self._read)
        proc.finished.connect(self._finished)
        proc.errorOccurred.connect(self._failed_to_start)
        self._proc = proc
        self._log = []
        self._image = None
        self._asked = self._passes.wanted()
        self._made = []
        self._on_passes = False
        self._no_wb = False
        self._set_running(True)
        cycles = self._engine.currentData() == "cycles"
        self._say(
            self._scene_prefix() + tr("Blender is preparing the scene…") + (
                "<br>" + tr("The first Cycles render on a graphics card can "
                          "take a few minutes while Blender prepares it; "
                          "the next ones are fast.") if cycles else ""))
        proc.start(argv[0], argv[1:])
        return True

    def _set_running(self, running: bool) -> None:
        self._bar.setVisible(running)
        self._bar.setValue(0)
        self._go.setVisible(not running)
        self._stop.setVisible(running)
        for w in (self._engine, self._quality, self._width, self._ground,
                  self._backdrop,
                  self._blend, self._folder_btn, self._folder_clear,
                  self._passes.body, self._scene_list):
            w.setEnabled(not running)
        self._scenes_go.setEnabled(not running and bool(self.ticked_scenes()))

    def _read(self) -> None:
        if self._proc is None:
            return
        text = bytes(self._proc.readAllStandardOutput()).decode(
            "utf-8", "replace")
        for line in text.splitlines():
            self._log.append(line)
            frac = rb.progress_of(line)
            if line.startswith("INGETRAZO passes "):
                self._on_passes = True             # each has its own 0–100 %
                self._bar.setValue(1000)
                self._say(tr("Making the passes…"))
            elif self._on_passes:
                continue
            elif frac is not None:
                self._bar.setValue(int(frac * 1000))
                self._say(self._scene_prefix()
                          + tr("Rendering… {p} %", p=int(frac * 100)))
            elif line.startswith("INGETRAZO no white balance"):
                self._no_wb = True
            elif "Loading render kernels" in line or "Compiling" in line:
                self._say(tr("Blender is preparing the graphics "
                             "card (only the first time)…"))
        self._log = self._log[-400:]

    def _failed_to_start(self, error) -> None:
        if error == QProcess.FailedToStart:
            self._proc = None
            self._set_running(False)
            self._say(tr("Blender could not be started."))

    def _finished(self, code: int, _status) -> None:
        self._proc = None
        self._set_running(False)
        out = (self._work / "render.png") if self._work else None
        import html
        if self._queue_view is not None:
            self._scene_finished(code == 0 and out is not None
                                 and out.is_file())
            return
        if code == 0 and out is not None and out.is_file():
            self._image = out
            names = _pass_names()
            self._made = [(names[k], rb.pass_path(self._work, k))
                          for k in self._asked
                          if rb.pass_path(self._work, k).is_file()]
            lost = [names[k] for k in self._asked
                    if not rb.pass_path(self._work, k).is_file()]
            self._say(
                html.escape(self._keep()) + ' <a href="#show">' + tr("Show image") + "</a>"
                + ("<br>" + tr("Blender could not make these passes: "
                               "{names}.", names=", ".join(lost))
                   if lost else "")
                + ("<br>" + html.escape(tr(
                    "This Blender has no white balance (it needs 4.3 or "
                    "newer): the image has none.")) if self._no_wb else ""))
            self._open_viewer()
            return
        tail = "\n".join(line for line in self._log[-12:] if line.strip())
        self._say(html.escape(
            tr("Blender stopped without an image.")
            + ("\n\n" + tail if tail else "")).replace("\n", "<br>"))

    def _scene_finished(self, ok: bool) -> None:
        """One scene of the row is done: keep its image, go on with the
        next — unless the row was cancelled."""
        view = self._queue_view
        if ok:
            self._image = self._work / "render.png"
            names = _pass_names()
            self._made = [(names[k], rb.pass_path(self._work, k))
                          for k in self._asked
                          if rb.pass_path(self._work, k).is_file()]
            said = self._keep()
            if self._kept is not None:
                self._queue_made.append((view.name, self._kept))
            else:
                self._queue_lost.append(view.name)
                self._say(said)
                self._queue = []               # the folder does not take them
            if self._viewer is not None:
                self._viewer.set_image(self._image, view.name)
        else:
            self._queue_lost.append(view.name)
        if self._queue_stopped:
            self._queue = []
        QTimer.singleShot(0, self._next_scene)

    def _open_viewer(self) -> None:
        """The image in its own window — one, reused: a second render
        replaces the picture instead of piling up windows."""
        if self._image is None:
            return
        old = self._viewer
        self._viewer = ImageViewer(self._image, self._save_image,
                                   self.window(), folder=self._open_folder,
                                   sync=self.set_sync, passes=self._made)
        if old is not None:
            self._viewer.place_like(old)
            old.destroyed.disconnect(self._forget_viewer)
            old.close()
        self._viewer.sync_box.blockSignals(True)
        self._viewer.sync_box.setChecked(self._sync.active)
        self._viewer.sync_box.blockSignals(False)
        self._viewer.setAttribute(Qt.WA_DeleteOnClose)
        self._viewer.destroyed.connect(self._forget_viewer)
        self._viewer.show()
        self._viewer.raise_()

    def _forget_viewer(self, *_a) -> None:
        self._viewer = None
        # The synced image lives in that window: closing it ends the sync.
        if self._sync.active:
            self._sync_box.setChecked(False)

    # ---- Sync with the view ----------------------------------------------
    def set_sync(self, on: bool) -> None:
        for box in (self._sync_box,
                    getattr(self._viewer, "sync_box", None)):
            if box is not None and box.isChecked() != on:
                box.blockSignals(True)
                box.setChecked(on)
                box.blockSignals(False)
        if on and self._found is None:
            self._sync_box.setChecked(False)
            return
        if on:
            self._sync.start()
        else:
            self._sync.stop()
            if self._viewer is not None:
                self._viewer.set_note("")

    def _sync_scene_key(self):
        """What the loaded scene depends on besides the camera: the model
        (its lights and ambience included — they are document data) and
        the image settings."""
        scene = self.app.scene
        st = _state(self.app)
        style = getattr(scene, "display_style", None)
        return (id(scene), scene.content_version, self._engine.currentData(),
                self._ground.isChecked(), round(self._aspect(), 3),
                self._backdrop.isChecked(),
                getattr(getattr(scene, "photo_mesh", None), "visible", None),
                _soft_shadows(self.app)[0],
                rb.style_panorama(scene)
                if st["ambience"] == "panorama" else "",
                # The style's colours, when the sky follows them…
                repr(rb.style_sky_dict(scene))
                if st["style_sky"] and st["ambience"] == "day" else "",
                # …and the cut, which moves no version of the model.
                _cut_key(scene), repr(_fill_key(scene, style)))

    def _synced(self, path: Path) -> None:
        if not self._sync.active or not Path(path).is_file():
            return
        self._image = Path(path)
        self._made = []
        self._work = Path(path).parent
        if self._viewer is None:
            self._open_viewer()
        else:
            self._viewer.set_image(self._image, tr("In sync"))

    def _sync_state(self, text: str) -> None:
        if self._viewer is not None:
            self._viewer.set_note(text)
        if self._proc is None:
            self._say(text)

    def _cancel(self) -> None:
        if self._queue_view is not None:
            self._queue_stopped = True
            self._queue = []
        if self._proc is not None:
            self._proc.kill()

    def _save_image(self) -> None:
        if self._image is None:
            return
        source, kind = self._image, tr("PNG image (*.png)")
        name = "render.png"
        together = (self._viewer is not None and bool(self._made)
                    and self._viewer.with_passes.isChecked())
        if self._viewer is not None and self._made and not together:
            source = self._viewer.shown()
            name = source.name
            if source == rb.pass_path(source.parent, "cryptomatte"):
                # The picture only shows what the EXR holds.
                source = rb.passes_exr(source.parent)
                name = "render-cryptomatte.exr"
                kind = tr("EXR image (*.exr)")
        doc = getattr(self.app.window, "_current_path", None)
        start = (str(Path(doc).with_name(f"{Path(doc).stem}-{name}"))
                 if doc else name)
        # Over the image window, which would hide a dialog of the panel's.
        path, _ = QFileDialog.getSaveFileName(
            self._viewer or self, tr("Save image…"), start, kind)
        if path:
            self._copy_out(source, Path(path), together)

    def _copy_out(self, source: Path, path: Path, together: bool) -> None:
        """Save ``source`` as ``path`` and, ``together``, the passes beside
        it: ``house.png``, ``house-depth.png``…, ``house-passes.exr``."""
        import shutil
        files = [(source, path)]
        # «Also keep the .blend file»: it goes with the image, not left in
        # the cache folder (a user report).
        blend = source.parent / "render.blend"
        if source.name == "render.png" and blend.is_file():
            files.append((blend, path.with_suffix(".blend")))
        if together:
            preview = rb.pass_path(source.parent, "cryptomatte")
            own = [p for _name, p in self._made if p != preview]
            exr = rb.passes_exr(source.parent)
            files += [(p, path.with_name(
                path.stem + p.name[len("render"):]))
                for p in own + [exr] if p.is_file()]
        # The dialog asked about the image only.
        there = [to.name for _p, to in files[1:] if to.exists()]
        if there and QMessageBox.question(
                self._viewer or self, tr("Save image…"),
                tr("These files already exist. Replace them?")
                + "\n\n" + "\n".join(there)) != QMessageBox.Yes:
            return
        try:
            for p, to in files:
                shutil.copyfile(p, to)
        except OSError as exc:
            QMessageBox.critical(self._viewer or self, tr("Save image…"),
                                 str(exc))
            return
        if together:
            # Alone: before the hint it would be cut off.
            self._viewer.info.setText(tr("{n} files saved", n=len(files)))

    def _open_folder(self) -> None:
        """The user's folder, with the last render picked out; without one
        (or when it did not take the image), the temporary folder."""
        if self._folder is not None and self._unkept is None:
            if self._kept is not None and self._kept.is_file():
                reveal_in_folder(self._kept)
                return
            if self._folder.is_dir():
                open_url(self._folder)
                return
        folder = self._unkept or self._work
        if folder is None or not folder.is_dir():
            folder = rb.work_base()
            folder.mkdir(parents=True, exist_ok=True)
        open_url(folder)


# ---- The lights over the viewport ------------------------------------------------

def draw_lights(app, panel, viewport, painter) -> None:
    """A small bulb at each light (tinted by its colour, grey when off), a
    stroke along a spot's aim, the selected one ringed and named."""
    lights = _state(app)["lights"]
    if not lights:
        return
    selected = panel.selected_index()
    font = QFont()
    font.setPointSize(8)
    painter.setFont(font)
    painter.setRenderHint(QPainter.Antialiasing)
    for i, lt in enumerate(lights):
        p = QVector3D(*lt["pos"])
        px = viewport._world_to_pixel(p)
        if px is None:
            continue
        c = QPointF(px[0], px[1])
        tint = (QColor.fromRgbF(*lt["color"]) if lt["on"]
                else QColor(150, 150, 150))
        if lt["kind"] == "area":
            # Its rectangle, as Blender lays it.
            ax, ay = (QVector3D(*v) for v in rb.area_axes(lt["dir"]))
            w, h = (v / 2.0 for v in lt.get("size", rb.DEFAULT_AREA_SIZE))
            corners = [viewport._world_to_pixel(p + ax * sx * w + ay * sy * h)
                       for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            if all(c is not None for c in corners):
                painter.setPen(QPen(tint.darker(130), 1.6))
                painter.setBrush(Qt.NoBrush)
                for a, b in zip(corners, corners[1:] + corners[:1]):
                    painter.drawLine(QPointF(*a[:2]), QPointF(*b[:2]))
        if lt["kind"] in ("spot", "area"):
            d = QVector3D(*lt["dir"]).normalized()
            tip = viewport._world_to_pixel(p + d * 0.8)
            if tip is not None:
                painter.setPen(QPen(tint.darker(130), 1.6, Qt.DashLine))
                painter.drawLine(c, QPointF(tip[0], tip[1]))
        painter.setPen(QPen(QColor(40, 40, 40), 1.2))
        painter.setBrush(tint)
        painter.drawEllipse(c, 6.0, 6.0)
        painter.setPen(QPen(tint.darker(140), 1.4))
        for k in range(8):
            a = k * math.pi / 4
            painter.drawLine(QPointF(c.x() + 8 * math.cos(a),
                                     c.y() + 8 * math.sin(a)),
                             QPointF(c.x() + 11 * math.cos(a),
                                     c.y() + 11 * math.sin(a)))
        if i == panel._view_pick:
            # Selected in the view, like any selected entity: the
            # selection orange, and Supr deletes it.
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(242, 115, 41), 3.0))
            painter.drawEllipse(c, 15.0, 15.0)
        if i == selected:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(54, 137, 230), 2.0))
            painter.drawEllipse(c, 14.0, 14.0)
            kind = _kind_name(lt["kind"])
            painter.setPen(QPen(QColor(20, 20, 20)))
            painter.drawText(QPointF(c.x() + 16, c.y() - 10),
                             f"{lt['name'] or kind} · {int(lt['power'])} W")


# ---- Entry point -------------------------------------------------------------------

def setup(app) -> None:
    panel = RenderPanel(app)
    # Since 0.6.5 Render Studio is the main render; this tab is the quick
    # one, with all it had. Same object name: it stays where it was.
    dock = app.add_panel(tr("Quick render"), panel, icon="panel_render")
    # Render opens Render Studio's panel (found when clicked: it loads
    # after this one), and this tab when Render Studio is not there.
    # «Render…» (in Spanish «Renderizar…», the verb, as «Renderizar con
    # Blender…» was): Render Studio is shown as «Render» (core.extensions
    # SHOWN_NAMES) and its own submenu «Render ▸» starts with «Render…»;
    # the verb keeps this entry apart from it where the language allows.
    app.add_menu_action(tr("Render…"),
                        lambda: open_render(app, dock), tip=tr(
                            "Render the model in Blender: looks, lights, "
                            "live preview."))
    # Since 05-12 (Marco: one render, Render Studio) the quick render has
    # no menu entry nor tab of its own: it waits in reserve, out of
    # Window ▸ Panels, and «Render…» opens it only when Render Studio
    # cannot (not there, switched off, or the Blender is too old for it).
    # Render Studio still uses this code (contours, the drone photo).
    # Checked once every extension has loaded: Render Studio comes after.
    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, dock, lambda: standby_if_studio(app, dock))
    app.on_document_changed(panel.refresh_lights)
    app.on_style_changed(panel._update_sun)      # the panorama is there
    app.add_overlay(lambda vp, painter: draw_lights(app, panel, vp, painter))
    # A bulb is clicked with the Select tool and Supr deletes it (#205).
    app.add_pickable(panel.pick_light, on_select=panel.on_light_picked,
                     delete=panel.delete_light_at)
