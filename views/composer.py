# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The sheet composer window — QGIS-composer-shaped (docs/composer-plan.md).

C2: several model-view frames per sheet, text / image / title-block items,
drag with snapping (page edges, margins, centre, other items), corner
resize, a composition manager (N sheets per document, persisted in the
.igz), and composer-scoped undo. The canvas is a ``QGraphicsScene`` whose
units are paper MILLIMETRES; every item paints itself in mm-space through
the same code the PDF export uses, so screen and paper always agree.
"""
from __future__ import annotations

from views import prompts as _prompts

import datetime
import functools
import math
import re
from typing import Optional

from PySide6.QtCore import (QEvent, QLineF, QPoint, QPointF, QRectF, QSize,
                            QSizeF, Qt, QTimer)
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QKeySequence,
                           QWheelEvent,
                           QPageLayout, QPageSize, QPainter,
                           QPainterPath, QPalette, QPdfWriter,
                           QPen, QPolygonF, QShortcut, QTransform, QVector3D)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGraphicsItem,
                               QGraphicsTextItem,
                               QGraphicsScene, QGraphicsView, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QSpinBox, QStackedWidget, QTabBar, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget)

from core.composition import (COMMON_SCALES, CUSTOM_PAPER, CUSTOM_PAPER_MAX_MM,
                              CUSTOM_PAPER_MIN_MM, NEW_FRAME_STYLE, PAPER_SIZES_MM, RENDER_DPI,
                              AddItemCommand, BarraEscala, Cajetin,
                              ComposerHistory, Composicion, CompoundCommand, CotaAngularItem, CotaItem,
                              CotaRadialItem,
                              EditItemCommand, EtiquetaItem, expand_fields, local_field_names, set_field_context, FlechaNorte, FormaItem, LlamadaItem, NivelItem,
                              ImagenItem, IndiceLaminas, Leyenda, MarcoVista,
                              PerfilTerreno, RemoveItemCommand, TablaBim,
                              TextoItem, apply_frame_camera, cota_line_deg,
                              IMPERIAL_SCALES, format_scale, parse_scale,
                              readable_deg, snap_mm)
from views.color_dialog import get_color
from core.i18n import tr
from views.theme import style as theme_style
from core.composition import pen_px
from core.saved_views import (apply_shadow_state, georef_objects,
                              visibility_sig)
from PySide6.QtWidgets import QGraphicsLineItem, QGraphicsRectItem, QGridLayout, QWidget as _QWidget  # noqa: E402
from views.filedialogs import file_dialogs
from views.icons import toolbar_icon_px

PT_TO_MM = 25.4 / 72.0
_HANDLE_MM = 3.0          # corner resize handle, in paper mm
_SNAP_MM = 2.0
_MIN_W_MM, _MIN_H_MM = 10.0, 6.0   # the least a corner drag leaves

#: Standard views offered as frame sources (label key → camera.set_view key).
_STD_VIEWS = (
    ("Top (plan)", "top"),
    ("Front", "front"),
    ("Back", "back"),
    ("Left", "left"),
    ("Right", "right"),
    ("Isometric", "iso"),
)


# ── mm-space painters (shared by canvas and PDF) ────────────────────────────

def _draw_text_mm(painter: QPainter, rect: QRectF, text: str, size_mm: float,
                  bold: bool = False, align=Qt.AlignLeft | Qt.AlignTop,
                  color: QColor = QColor(30, 36, 44),
                  italic: bool = False, family: str = "Sans Serif",
                  underline: bool = False) -> None:
    """Draw *text* inside *rect* (mm units) at ``size_mm`` tall. Fonts don't
    take fractional-mm sizes, so set a large pixel size and scale the
    painter down — crisp at any output DPI."""
    if not text:
        return
    painter.save()
    font = QFont(family or "Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    font.setItalic(italic)
    font.setUnderline(underline)
    painter.setFont(font)
    painter.setPen(color)
    s = size_mm / 100.0 * 0.75   # pixelSize≈cap height/0.75 — visual match
    painter.scale(s, s)
    painter.drawText(QRectF(rect.x() / s, rect.y() / s,
                            rect.width() / s, rect.height() / s),
                     int(align | Qt.TextWordWrap), text)
    painter.restore()


def text_baseline_rect_mm(size_mm: float, baseline_y: float,
                          width: float = 80.0, bold: bool = False,
                          family: str = "Sans Serif") -> QRectF:
    """A rect for :func:`_draw_text_mm` (top-aligned) whose BASELINE lands
    exactly on ``baseline_y`` (mm), centred on x = 0. The gap between a
    dimension line and its number is measured to the baseline — that is
    what «distancia texto–línea» means on Rafael's sheet — so the offset a
    drafter sets is the gap he sees, not the gap plus a font's ascent."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont(family or "Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    fm = QFontMetricsF(font)
    s = size_mm / 100.0 * 0.75              # the scale _draw_text_mm applies
    asc, desc = fm.ascent() * s, fm.descent() * s
    return QRectF(-width / 2, baseline_y - asc, width, asc + desc)


def text_cap_rect_mm(size_mm: float, cap_top_y: float,
                     width: float = 80.0) -> QRectF:
    """Like :func:`text_baseline_rect_mm`, but the TOP of the capitals and
    figures lands on ``cap_top_y`` — the gap of a label hanging BELOW a
    dimension line is measured to where its letters begin."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    cap = QFontMetricsF(font).capHeight() * size_mm / 100.0 * 0.75
    return text_baseline_rect_mm(size_mm, cap_top_y + cap, width)


def _fit_text_size_mm(text: str, rect: QRectF, base_size_mm: float,
                      bold: bool = False,
                      family: str = "Sans Serif") -> float:
    """Largest size ≤ base at which *text*, word-wrapped, fits *rect*
    (mm units) — the title-block habit: a long project name drops to two
    or three lines and only then starts shrinking."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont(family or "Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    fm = QFontMetricsF(font)
    size = base_size_mm
    while size > 1.0:
        s = size / 100.0 * 0.75
        box = QRectF(0, 0, rect.width() / s, rect.height() / s)
        need = fm.boundingRect(box, int(Qt.AlignLeft | Qt.TextWordWrap),
                               text)
        if need.height() <= box.height() and need.width() <= box.width():
            return size
        size *= 0.88
    return 1.0


def _text_height_mm(text: str, width_mm: float, size_mm: float,
                    bold: bool = False, family: str = "Sans Serif") -> float:
    """Height that *text*, word-wrapped at ``size_mm``, needs in a column
    ``width_mm`` wide (mm). The twin of :func:`_fit_text_size_mm`: that one
    answers «how big may it be here», this one «how much room does it want»."""
    from PySide6.QtGui import QFontMetricsF
    if not text:
        return 0.0
    font = QFont(family or "Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    fm = QFontMetricsF(font)
    s = size_mm / 100.0 * 0.75
    box = QRectF(0, 0, max(width_mm, 0.5) / s, 1e6)
    need = fm.boundingRect(box, int(Qt.AlignLeft | Qt.TextWordWrap), text)
    return float(need.height()) * s


#: How far a title-block row may stray from an equal share to fit what it
#: holds — three times as tall for a long project name, and never under 60 %
#: for the rows that only carry a date. Past that the text shrinks, as it
#: always did.
CAJETIN_ROW_GROW = 3.0
CAJETIN_ROW_SHRINK = 0.6


def cajetin_row_heights(rows, cols: int, per: int, body_h: float,
                        col_w: float, label_w: float,
                        layout: str = "grid") -> list:
    """Height of every row of the title block's grid, in mm.

    Equal shares while everything fits — which is every ordinary title
    block. A row whose value needs more room takes it instead of shrinking
    its type: a project name of six lines used to drop to a size that made
    every other row look oversized beside it (Marco, 2026-09-07: «no se ve
    bien porque la fuente disminuye y lo demás se hace más grande»). The
    room is paid for by the rows that never used theirs, so the block keeps
    the height the user gave it, and the values come out at about one size.
    Rows are measured index by index ACROSS the columns, so the horizontal
    lines of a multi-column block still line up."""
    base = body_h / max(per, 1)
    if per <= 1 or base <= 0:
        return [body_h] * max(per, 1)
    minimal = layout == "minimal"
    inner = max((col_w - 3.0) if minimal else (col_w - label_w - 3.0), 1.0)
    frac = 0.62 if minimal else 1.0          # of the row the value may use
    nominal = base * (0.42 if minimal else 0.52)     # the size it wants
    lab_w = max(label_w - 2.0, 1.0)
    lab_nominal = base * (0.24 if minimal else 0.38)
    weights = []
    for j in range(per):
        want = 0.0
        for k in range(cols):
            idx = k * per + j
            if idx >= len(rows):
                continue
            label, value = rows[idx][0], rows[idx][1]
            # An empty field still asks for one line: a title block waiting
            # to be filled in must read as a regular grid, and the row has
            # to hold what the user types next.
            want = max(want,
                       _text_height_mm(str(value or "") or "M", inner,
                                       nominal) / frac + 1.0)
            if not minimal:
                want = max(want, _text_height_mm(
                    str(label or ""), lab_w, lab_nominal, bold=True) + 1.0)
        # A row asks for what it holds — no more, so the rows carrying a
        # date or a sheet number hand their slack to the one that needs it,
        # and no less than the floor, so nothing collapses to a hairline.
        weights.append(min(max(want / base, CAJETIN_ROW_SHRINK),
                           CAJETIN_ROW_GROW))
    total = sum(weights)
    return [body_h * w / total for w in weights]


def frame_view_name(frame: MarcoVista) -> str:
    """The view's own name: the scene's, the standard view's, or «View»."""
    key = frame.view_key
    if key.startswith("scene:"):
        return key[6:]
    if key.startswith("std:"):
        return {k: tr(lbl) for lbl, k in _STD_VIEWS}.get(key[4:], key[4:])
    return tr("View")


def apply_frame_shadows(frame, scene) -> None:
    """The frame's own sun, over whatever the scene left: a field 3D wants
    shadows while the plan beside it does not, and neither should have to
    move the model's sun to get them (Marco, 2026-09-17). Runs inside
    ``_with_frame_camera``, which puts the model's settings back after."""
    want = getattr(frame, "shadows", None)
    hour = getattr(frame, "sun_hour", None)
    if (want is None and hour is None) or getattr(scene, "shadows",
                                                  None) is None:
        return
    state = scene.shadows.to_dict()
    if want is not None:
        state["enabled"] = bool(want)
    if hour is not None:
        h = max(0.0, min(23.999, float(hour)))
        state["hour"] = int(h)
        state["minute"] = int(round((h - int(h)) * 60.0))
    apply_shadow_state(scene, state)


def _resync_visibility(vp) -> None:
    """Make the viewport look at the layers and objects again before its
    next draw. ``_with_frame_camera`` switches them for a frame and back
    WITHOUT a version bump, and the consolidated face / edge buffers
    (``Viewport._sync_edges``) are kept for as long as the version holds.
    The instanced placements re-key on the layer states by themselves, but
    glass never draws instanced: a frame whose scene hid a floor drew that
    floor's window panes floating, with their edges, until something else
    bumped the version (issue #1520). Rebuilt only when the content key
    really moved; an unchanged visibility costs the key, not a rebuild."""
    if hasattr(vp, "_edges_version"):
        vp._edges_version = -1


def frame_title_text(frame: MarcoVista) -> str:
    """The automatic title: view name — scale («Planta — 1:100»). A
    perspective frame has no scale to give, so it says what it is."""
    if getattr(frame, "perspective", False):
        return f"{frame_view_name(frame)} — {tr('perspective')}"
    return f"{frame_view_name(frame)} — {format_scale(frame.scale_n)}"


def view_title_texts(frame: MarcoVista) -> dict:
    """The strings of the frame's title, fields expanded: ``title``
    (the view's name, its folder path or the typed text, as
    ``title_source`` says), ``subtitle``, ``scale``
    («ESC. 1:N» or ""), ``number`` and ``sheet`` (the bubble). ``{escala}``
    always reads THIS frame's scale, bound uid or not."""
    from core.composition import FIELD_NAMES, expand_fields, frame_view_path
    uid = getattr(frame, "uid", "") or ""
    # A perspective frame is not drawn to any scale: «ESC. 1:N» under it
    # would be a lie on a printed sheet, so it reads «SIN ESCALA» — what
    # the usual convention under a perspective viewport (Marco, 2026-09-17).
    persp = bool(getattr(frame, "perspective", False))
    n = f"{frame.scale_n:g}"
    scale_field = tr("no scale") if persp else format_scale(frame.scale_n)

    name = frame_view_name(frame)
    path, folder = frame_view_path(frame, name)
    # Like {escala}, the view fields read THIS frame, bound uid or not.
    own = {"escala": scale_field, "vista": name, "ruta": path,
           "carpeta": folder}
    for es in ("vista", "ruta", "carpeta"):
        for alias in FIELD_NAMES[es]:
            own[alias] = own[es]

    def ex(text) -> str:
        text = text or ""
        if "{" in text:
            for key, value in own.items():
                text = text.replace("{%s}" % key, value)
        return expand_fields(text, uid) if text else ""
    source = getattr(frame, "title_source", "") or ""
    if source == "path":
        title = path
    elif source == "name":
        title = name
    else:                    # "custom", or "" (a document from before)
        title = ex(getattr(frame, "title_text", "")) or name
    return {
        "title": title,
        "subtitle": ex(getattr(frame, "title_subtitle", "")),
        "scale": ("" if not getattr(frame, "title_scale", True)
                  else tr("NO SCALE") if persp
                  else tr("SCALE {escala}").replace(
                      "{escala}", format_scale(frame.scale_n))),
        "number": ex(getattr(frame, "title_number", "")),
        "sheet": ex(getattr(frame, "title_sheet", "")),
    }


def _text_width_mm(text: str, size_mm: float, bold: bool = False) -> float:
    """Advance width of *text* as :func:`_draw_text_mm` would draw it."""
    if not text:
        return 0.0
    from PySide6.QtGui import QFontMetricsF
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    return QFontMetricsF(font).horizontalAdvance(text) * (size_mm / 100.0 * 0.75)


def view_title_extent(frame: MarcoVista) -> tuple:
    """Paper the title adds around the frame, as (left, top, bottom) mm —
    the canvas item's bounding box and the print both grow by it."""
    if not getattr(frame, "show_title", False):
        return (0.0, 0.0, 0.0)
    size = max(1.5, float(getattr(frame, "title_mm", 4.0) or 4.0))
    style = getattr(frame, "title_style", "layout") or "layout"
    t = view_title_texts(frame)
    if style == "bar":
        w = 2.0 + size * 1.5
        if t["subtitle"]:
            w += size * 1.1
        if t["scale"]:
            w += size * 1.1
        return (w + 1.0, 0.0, 0.0)
    if style == "simple":
        h = 1.2 + size * 1.6 + (size * 1.0 if t["subtitle"] else 0.0)
    else:
        bubble = size * 2.4 if t["number"] else 0.0
        h = (1.2 + max(bubble, size * 1.5) + 0.6
             + (size * 1.0 + 0.6 if t["subtitle"] else 0.0))
    if (getattr(frame, "title_pos", "below") or "below") == "above":
        return (0.0, h, 0.0)
    return (0.0, 0.0, h)


def _paint_title_bubble(painter: QPainter, cx: float, cy: float, d: float,
                        number: str, sheet: str, ink: QColor) -> None:
    """The view bubble: a circle with the number, split by a rule
    with the sheet reference underneath when there is one."""
    pen = QPen(ink)
    pen.setWidthF(0.35)
    painter.setPen(pen)
    painter.setBrush(QBrush(QColor(255, 255, 255)))
    painter.drawEllipse(QPointF(cx, cy), d / 2.0, d / 2.0)
    painter.setBrush(Qt.NoBrush)
    if sheet:
        painter.drawLine(QPointF(cx - d / 2.0, cy), QPointF(cx + d / 2.0, cy))
        _draw_text_mm(painter, QRectF(cx - d / 2.0, cy - d / 2.0, d, d / 2.0),
                      number, d * 0.34, bold=True,
                      align=Qt.AlignHCenter | Qt.AlignVCenter, color=ink)
        _draw_text_mm(painter, QRectF(cx - d / 2.0, cy, d, d / 2.0),
                      sheet, d * 0.26, align=Qt.AlignHCenter | Qt.AlignVCenter,
                      color=ink)
    else:
        _draw_text_mm(painter, QRectF(cx - d / 2.0, cy - d / 2.0, d, d),
                      number, d * 0.42, bold=True,
                      align=Qt.AlignHCenter | Qt.AlignVCenter, color=ink)


def _paint_view_title_mm(painter: QPainter, frame: MarcoVista) -> None:
    """The frame's title in its style (see MarcoVista.title_style)."""
    ink = QColor(30, 36, 44)
    size = max(1.5, float(getattr(frame, "title_mm", 4.0) or 4.0))
    style = getattr(frame, "title_style", "layout") or "layout"
    align = getattr(frame, "title_align", "left") or "left"
    t = view_title_texts(frame)
    w, h = frame.w_mm, frame.h_mm
    left, top, bottom = view_title_extent(frame)
    if style == "bar":
        strip_w = left - 1.0
        strip = QRectF(-left, 0.0, strip_w, h)
        pen = QPen(ink)
        pen.setWidthF(0.25)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(strip)
        painter.save()
        # Turn the strip: local x runs UP the page, local y toward the frame.
        painter.translate(strip.left(), strip.bottom())
        painter.rotate(-90.0)
        y0 = 0.0
        x0 = 0.0
        if t["number"]:
            d = min(strip_w, size * 2.4) * 0.9
            painter.save()
            painter.rotate(90.0)          # the bubble reads upright
            _paint_title_bubble(painter, strip_w / 2.0, -(d / 2.0 + 1.0), d,
                                t["number"], t["sheet"], ink)
            painter.restore()
            x0 = d + 2.0
        pad = 1.0
        cols = [(t["title"], size, True, size * 1.5)]
        if t["subtitle"]:
            cols.append((t["subtitle"], size * 0.75, False, size * 1.1))
        if t["scale"]:
            cols.append((t["scale"], size * 0.75, False, size * 1.1))
        y = y0 + pad
        for text, sz, bold, col_h in cols:
            _draw_text_mm(painter, QRectF(x0 + 1.0, y, h - x0 - 2.0, col_h),
                          text, sz, bold=bold,
                          align=Qt.AlignLeft | Qt.AlignVCenter, color=ink)
            y += col_h
        painter.restore()
        return
    above = (getattr(frame, "title_pos", "below") or "below") == "above"
    block_h = top if above else bottom
    by = -block_h if above else h + 1.2
    if style == "simple":
        text = t["title"] + (f" — {t['scale'][5:]}" if t["scale"] else "")
        qa = {"left": Qt.AlignLeft, "right": Qt.AlignRight}.get(
            align, Qt.AlignHCenter)
        _draw_text_mm(painter, QRectF(0, by, w, size * 1.6), text, size,
                      bold=True, align=qa | Qt.AlignTop, color=ink)
        if t["subtitle"]:
            _draw_text_mm(painter, QRectF(0, by + size * 1.6, w, size * 1.0),
                          t["subtitle"], size * 0.7, align=qa | Qt.AlignTop,
                          color=ink)
        return
    # "layout": bubble + title + scale over a rule, subtitle under it
    d = size * 2.4 if t["number"] else 0.0
    gap = size * 0.5
    title_w = _text_width_mm(t["title"], size, bold=True)
    scale_w = _text_width_mm(t["scale"], size * 0.8)
    text_w = title_w + (gap + scale_w if t["scale"] else 0.0)
    total = (d + gap if d else 0.0) + text_w
    if align == "right":
        x_b = max(0.0, w - total)
    elif align == "center":
        x_b = max(0.0, (w - total) / 2.0)
    else:
        x_b = 0.0
    x_text = x_b + (d + gap if d else 0.0)
    line_h = max(d, size * 1.5)
    rule_y = by + line_h
    if d:
        _paint_title_bubble(painter, x_b + d / 2.0, rule_y - d / 2.0, d,
                            t["number"], t["sheet"], ink)
    _draw_text_mm(painter, QRectF(x_text, rule_y - size * 1.5, w, size * 1.5),
                  t["title"], size, bold=True,
                  align=Qt.AlignLeft | Qt.AlignBottom, color=ink)
    if t["scale"]:
        _draw_text_mm(painter,
                      QRectF(x_text + title_w + gap, rule_y - size * 1.5,
                             w, size * 1.5 - size * 0.08),
                      t["scale"], size * 0.8,
                      align=Qt.AlignLeft | Qt.AlignBottom, color=ink)
    pen = QPen(ink)
    pen.setWidthF(0.35)
    painter.setPen(pen)
    x_rule = x_b + d if (align == "left" and d) else 0.0
    painter.drawLine(QPointF(x_rule, rule_y + 0.2), QPointF(w, rule_y + 0.2))
    if t["subtitle"]:
        _draw_text_mm(painter, QRectF(x_text, rule_y + 0.6, w, size * 1.0),
                      t["subtitle"], size * 0.7,
                      align=Qt.AlignLeft | Qt.AlignTop, color=ink)


def _paint_scale_label_mm(painter: QPainter, frame: MarcoVista) -> None:
    """The frame's scale label, under a corner or inside it (with a white
    halo box inside, over the render)."""
    size = max(1.5, float(getattr(frame, "scale_mm", 3.0) or 3.0))
    text = frame.scale_label()
    pos = getattr(frame, "scale_pos", "under-right") or "under-right"
    h = size * 1.4
    if pos.startswith("under"):
        rect = QRectF(0, frame.h_mm + 1.0, frame.w_mm, h)
        align = (Qt.AlignLeft if pos == "under-left" else Qt.AlignRight)
        _draw_text_mm(painter, rect, text, size, bold=True,
                      align=align | Qt.AlignTop, color=QColor(40, 46, 54))
        return
    pad = 1.0
    w = len(text) * size * 0.62 + 2 * pad
    x = pad if pos == "inside-bl" else frame.w_mm - w - pad
    rect = QRectF(x, frame.h_mm - h - pad, w, h)
    painter.save()
    painter.setClipRect(QRectF(0, 0, frame.w_mm, frame.h_mm))
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(255, 255, 255, 220)))
    painter.drawRect(rect)
    _draw_text_mm(painter, rect, text, size, bold=True,
                  align=Qt.AlignHCenter | Qt.AlignVCenter,
                  color=QColor(40, 46, 54))
    painter.restore()


def _set_text_unless_typing(edit, text: str) -> None:
    """Show *text* in line edit *edit*, unless the user is typing in it.

    A panel is filled again after every canvas rebuild (the selection is
    restored, and a model change or an auto-render rebuilds), and a field
    that commits on Enter or focus loss would lose what was typed so far
    (@sarayoru, #1891: the IFC classes kept erasing themselves). What is
    typed is committed when the field is left, and the panel follows."""
    if edit.hasFocus() and edit.text() != text:
        return
    if edit.text() != text:
        edit.setText(text)


def _paint_stale_badge(painter: QPainter, frame: MarcoVista) -> None:
    """Small "Outdated" tag in the frame's top-right corner: the model
    changed since this view was rendered (auto-render off, or a vector
    frame waiting for Update)."""
    text = tr("Outdated")
    font = QFont()
    font.setPointSizeF(2.6)
    painter.setFont(font)
    fm = painter.fontMetrics()
    w = fm.horizontalAdvance(text) + 3.0
    h = fm.height() + 1.5
    r = QRectF(frame.w_mm - w - 1.5, 1.5, w, h)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(255, 196, 60, 215))
    painter.drawRoundedRect(r, 1.0, 1.0)
    painter.setPen(QColor(60, 40, 0))
    painter.drawText(r, Qt.AlignCenter, text)


def _paint_view_edit_border(painter: QPainter, frame: MarcoVista) -> None:
    """The frame whose view is being edited in place: a blue dashed inset
    border and a small tag (sheet layout programs grey the page instead)."""
    pen = QPen(QColor(58, 110, 165), 0.6, Qt.DashLine)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(QRectF(0.8, 0.8, frame.w_mm - 1.6, frame.h_mm - 1.6))
    text = tr("Editing view")
    font = QFont()
    font.setPointSizeF(2.6)
    painter.setFont(font)
    fm = painter.fontMetrics()
    w = fm.horizontalAdvance(text) + 3.0
    h = fm.height() + 1.5
    r = QRectF(1.5, frame.h_mm - h - 1.5, w, h)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(58, 110, 165, 215))
    painter.drawRoundedRect(r, 1.0, 1.0)
    painter.setPen(QColor(255, 255, 255))
    painter.drawText(r, Qt.AlignCenter, text)


#: Traced georef paths on paper: the viewport's cyan, so the sheet reads
#: like the model (Marco, 2026-09-05: "no se ve la línea del path").
_GEO_PATH_INK = QColor(0, 150, 170)


class _SheetContext:
    """What an extension's sheet provider is told about the frame
    (``ExtensionApp.add_sheet_annotations``)."""

    def __init__(self, scale_n: float, text_mm: float, paper) -> None:
        self.scale_n = scale_n
        self.text_mm = text_mm
        self.paper = paper


def _annot_text_width_mm(text: str, size: float) -> float:
    """How wide :func:`_paint_annots_mm` writes a ``("text", …)`` value
    (mm): bold Sans Serif at ``size`` — what keeps a model dimension's
    words clear of its own lines."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    font.setBold(True)
    return QFontMetricsF(font).horizontalAdvance(text) * size / 100.0 * 0.75


def _paint_annots_mm(painter: QPainter, frame: MarcoVista, annots) -> None:
    """Model dimensions, leader texts and traced paths projected into the
    frame (mm): ``("line", x0, y0, x1, y1)``,
    ``("text", x, y, deg, text, size)`` and ``("poly", [(x, y), …])``."""
    r = QRectF(0, 0, frame.w_mm, frame.h_mm)
    painter.save()
    painter.setClipRect(r)
    ink = QColor(45, 55, 75)
    halo = QColor(255, 255, 255, 230)
    # Lines first with a white halo under the ink, so a leader over dark
    # water or stone still reads.
    for a in annots:
        if a[0] == "line":
            painter.setPen(QPen(halo, 0.7))
            painter.drawLine(QPointF(a[1], a[2]), QPointF(a[3], a[4]))
        elif a[0] == "secmark":
            painter.setPen(QPen(halo, 1.0))
            painter.drawLine(QPointF(a[1], a[2]), QPointF(a[3], a[4]))
        elif a[0] == "poly":
            pts = [QPointF(x, y) for x, y in a[1]]
            painter.setPen(QPen(halo, 0.9, Qt.SolidLine, Qt.RoundCap,
                                Qt.RoundJoin))
            painter.drawPolyline(pts)
    for a in annots:
        if a[0] == "poly":
            pts = [QPointF(x, y) for x, y in a[1]]
            painter.setPen(QPen(_GEO_PATH_INK, 0.4, Qt.SolidLine,
                                Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPolyline(pts)
            # Node marks, as the viewport draws them — small on paper.
            painter.setBrush(_GEO_PATH_INK)
            painter.setPen(QPen(halo, 0.15))
            for q in pts:
                painter.drawEllipse(q, 0.45, 0.45)
            painter.setBrush(Qt.NoBrush)
        elif a[0] == "line":
            painter.setPen(QPen(ink, 0.25))
            painter.drawLine(QPointF(a[1], a[2]), QPointF(a[3], a[4]))
        elif a[0] == "arrow":
            # a dimension's arrowhead: tip at (x, y), wings trailing back
            # along (dx, dy) — the sheet cota's own proportions
            from PySide6.QtGui import QPolygonF
            import math as _math
            _kind, x, y, dx, dy = a
            L = 1.8
            base = _math.radians(12)
            ang = _math.atan2(dy, dx)
            painter.save()
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink)
            painter.drawPolygon(QPolygonF([
                QPointF(x, y),
                QPointF(x + L * _math.cos(ang + base),
                        y + L * _math.sin(ang + base)),
                QPointF(x + L * _math.cos(ang - base),
                        y + L * _math.sin(ang - base))]))
            painter.restore()
        elif a[0] == "secmark":
            _paint_section_mark_mm(painter, a, ink, halo)
        elif a[0] == "xpoly":                 # an extension's line
            painter.setPen(QPen(QColor(*a[3]), a[2], Qt.SolidLine,
                                Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPolyline([QPointF(x, y) for x, y in a[1]])
        elif a[0] == "xtext":                 # an extension's label
            (_kind, x, y, deg, text, size, bold, rgb, bg, alpha,
             left, w, h) = a
            box = QRectF(left, -h / 2, w, h)
            painter.save()
            painter.translate(QPointF(x, y))
            painter.rotate(deg)
            if bg:
                fill = QColor(*bg)
                fill.setAlphaF(alpha)
                painter.setPen(Qt.NoPen)
                painter.setBrush(fill)
                painter.drawRoundedRect(box, h * 0.15, h * 0.15)
                painter.setBrush(Qt.NoBrush)
            _draw_text_mm(painter, box, text, size, bold=bold,
                          align=Qt.AlignCenter, color=QColor(*rgb))
            painter.restore()
        elif a[0] == "text":
            _kind, x, y, deg, text, size = a
            box = QRectF(-60, -size * 1.3, 120, size * 1.3)
            painter.save()
            painter.translate(QPointF(x, y))
            painter.rotate(deg)
            d = max(0.12, size * 0.06)
            for dx, dy in ((-d, 0), (d, 0), (0, -d), (0, d),
                           (-d, -d), (d, d), (-d, d), (d, -d)):
                _draw_text_mm(painter, box.translated(dx, dy), text, size,
                              bold=True,
                              align=Qt.AlignHCenter | Qt.AlignBottom,
                              color=halo)
            _draw_text_mm(painter, box, text, size, bold=True,
                          align=Qt.AlignHCenter | Qt.AlignBottom, color=ink)
            painter.restore()
    painter.restore()


_VECTOR_INK = QColor(30, 36, 44)


def grain_layers(scene) -> list:
    """The layers whose timber is crossed where it is cut across its grain
    (``Layer.hatch_cross``): for them a view measures how far each cut piece
    runs through the plane."""
    from core.hatches import WOOD
    return [ly.name for ly in getattr(scene, "layers", ())
            if getattr(ly, "hatch_cross", False)
            and getattr(ly, "hatch", None) in WOOD]


#: The scale a view exported without a sheet («File ▸ Export ▸ Current
#: view as DXF») draws its hatches at: the usual one of a plan or a section
#: with its materials.
DXF_VIEW_SCALE = 50.0


def dxf_cut_layers(scene, camera, scale_n: float = DXF_VIEW_SCALE, k=None,
                   frame_scale: float = 1.0, geometry=None) -> tuple:
    """The section cut of ``scene`` under ``camera`` (parallel) as a DXF
    carries it, in MODEL units like the view's lines: ``(groups, solids)``
    for formats.dxf_out.save_dxf_layers. ``groups``: one layer
    «<layer>-TRAMA» per hatched model layer, in its colour (its hatch ink
    when it has one), the pattern as a sheet at 1:``scale_n`` draws it, as
    lines (R12 has no hatch entity: any CAD shows them as they are).
    ``solids``: a layer's solid fill on «<layer>-TRAMA» and the ground under
    its hatch on «<layer>-FONDO», in their colours, as SOLID strips drawn
    under the lines. ``k`` — paper mm per model unit (a frame's; 1000 /
    ``scale_n`` for metres); ``frame_scale`` the frame's own hatch size."""
    import numpy as np
    from core.hatches import fill_quads, hatch_lines
    from core.hlr import hlr_drawing
    from core.layers import (cut_hatch_forms, cut_hatches, hatch_ground_rgb,
                             hatch_ink_rgb, layer_color)
    hatches = cut_hatches(scene)
    if not hatches:
        return [], []
    # ``geometry``: the tagged arrays of Viewport.hlr_geometry(tags=True)
    # (world space, any camera), so the drawing is not walked out of the
    # model.
    drawing = hlr_drawing(scene, camera, profiles=False, fills=True,
                          layers=True, depth_layers=grain_layers(scene),
                          geometry=geometry)
    if drawing.loop_layers is None:
        return [], []
    scale_n = float(scale_n or DXF_VIEW_SCALE)
    k = float(k) if k else 1000.0 / scale_n
    # Paper mm, the paper's y down as on a sheet: the patterns keep the
    # sheet's size, turn and phase.
    forms = cut_hatch_forms(scene, scale_n)
    cut = section_cut_kind(scene)
    by_tag: dict = {}
    depths = drawing.loop_depths or [None] * len(drawing.loops)
    for ring, tag, d in zip(drawing.loops, drawing.loop_layers, depths):
        if tag in hatches:
            rings, ds = by_tag.setdefault(tag, ([], []))
            rings.append([(float(x) * k, -float(y) * k) for x, y in ring])
            ds.append(None if d is None else d * k)

    def back(pts):
        return tuple((x / k, -y / k) for x, y in pts)
    groups, solids = [], []
    for tag, (rings, ds) in by_tag.items():
        ly = scene.layer(tag) if hasattr(scene, "layer") else None
        colour = layer_color(ly) if ly is not None else None
        ink = (hatch_ink_rgb(ly) if ly is not None else None) or colour
        ground = hatch_ground_rgb(ly) if ly is not None else None
        quads = None
        if ground is not None or hatches[tag] == "solid":
            # Strips in model units, the right way up again.
            quads = [back((q[2], q[3], q[0], q[1])) for q in fill_quads(rings)]
        if ground is not None:
            solids.append((f"{tag}-FONDO", quads, ground))
        if hatches[tag] == "solid":
            solids.append((f"{tag}-TRAMA", quads, ink))
            continue
        lines = hatch_lines(hatches[tag], rings,
                            dict(forms.get(tag, {}), cut=cut), frame_scale,
                            ds)
        if lines:
            segs = np.array([(x0 / k, -y0 / k, x1 / k, -y1 / k)
                             for x0, y0, x1, y1 in lines])
            groups.append((f"{tag}-TRAMA", segs, "CONTINUOUS", ink))
    return groups, solids


def section_cut_kind(scene):
    """What kind of cut a view of ``scene`` shows: ``"plan"`` (the active
    section plane lies flat), ``"vertical"`` (it stands), ``None`` (no
    section) — masonry is drawn one way in a plan, another in a section."""
    plane = (scene.active_section() if hasattr(scene, "active_section")
             else None)
    if plane is None:
        return None
    return "plan" if abs(plane.normal.z()) >= 0.7 else "vertical"


def dxf_groups_by_layer(drawing, view_layer: str, hidden_lines: bool,
                        texts=None) -> list:
    """The DXF groups of a layer-tagged view drawing: one DXF layer per
    model layer — its name, its line type and its colour (the default
    layer keeps the CAD's own) — and its profiles beside it on
    «<layer>-PERFIL», so a plan's outlines stay on their layer and keep
    their own pen; the cut beside them too, on «<layer>-CORTE», continuous
    in the layer's colour (a cut that belongs to no layer stays on the
    view's «-CORTE»); the hidden lines, which belong to no layer, on the
    view's «-OCULTAS». ``texts`` — a list — takes the words of the layers
    whose line type writes some (GAS…), ``(layer, x, y, height, degrees,
    text)`` in drawing units along their lines: R12 has no line type with
    text, so they go as TEXT entities where a sheet at 1:100 puts them."""
    from core.hlr import KIND_CUT, KIND_HIDDEN, KIND_PROFILE
    from core.layers import DXF_LINETYPES
    styles = getattr(drawing, "styles", None) or {}
    k = drawing.kinds
    tags = drawing.layers
    groups = [(f"{view_layer}-CORTE", drawing.segs[[
        i for i in range(len(k)) if k[i] == KIND_CUT and not tags[i]]])]
    if hidden_lines:
        groups.append((f"{view_layer}-OCULTAS", drawing.segs[k == KIND_HIDDEN],
                       "DASHED"))
    by_tag: dict = {}
    for i in range(len(k)):
        if k[i] == KIND_HIDDEN or (k[i] == KIND_CUT and not tags[i]):
            continue
        suffix = ("-PERFIL" if k[i] == KIND_PROFILE
                  else "-CORTE" if k[i] == KIND_CUT else "")
        by_tag.setdefault((tags[i] or view_layer, suffix), []).append(i)
    for (tag, suffix), ids in by_tag.items():
        style = styles.get(tag) or (None, "continuous")
        rgb, linetype = style[0], style[1]
        # The sixth element, the layer's own pen in mm, is the SVG
        # export's (R12 DXF leaves weights to the CAD's pen table); its
        # profiles and cuts keep their class's pen.
        weight = style[2] if len(style) > 2 and not suffix else None
        if suffix == "-CORTE":
            linetype = "continuous"
        pattern = style[4] if len(style) > 4 else ()
        if linetype in DXF_LINETYPES or not pattern:
            # A continuous line type of the document's own (a colour of its
            # own, no dashes) is the CAD's CONTINUOUS: nothing to declare.
            groups.append((tag + suffix, drawing.segs[ids],
                           DXF_LINETYPES.get(linetype, "CONTINUOUS"), rgb,
                           None, weight))
            continue
        # The document's own line type: declared in the file, by its name,
        # its pattern in drawing units as the standard ones are (paper mm
        # at 1:100 — the CAD's line type scale adapts it).
        name = re.sub(r"[^A-Za-z0-9_]+", "_",
                      linetype.split(":", 1)[-1]).upper()[:31] or "OWN"
        from core.layers import file_dashes
        groups.append((tag + suffix, drawing.segs[ids], name, rgb,
                       tuple(v * 0.1 for v in file_dashes(pattern)), weight))
        words = style[5] if len(style) > 5 else None
        if texts is not None and words is not None and suffix != "-CORTE":
            from core.layers import text_marks
            spec = (words[0], words[1] * 0.1, words[2] * 0.1, words[3] * 0.1)
            for x0, y0, x1, y1 in drawing.segs[ids]:
                for x, y, angle in text_marks((float(x0), float(y0)),
                                              (float(x1), float(y1)), spec):
                    texts.append((tag + suffix, x, y, spec[1], angle,
                                  words[0]))
    return groups


def vector_pens(frame: MarcoVista) -> dict:
    """The three pens of the vector style, by line class (core.hlr KIND_*):
    cut / profile / edge widths from the frame, in paper mm."""
    from core.hlr import KIND_CUT, KIND_EDGE, KIND_HIDDEN, KIND_PROFILE
    widths = {
        KIND_HIDDEN: float(getattr(frame, "pen_edge_mm", 0.18) or 0.18),
        KIND_EDGE: float(getattr(frame, "pen_edge_mm", 0.18) or 0.18),
        KIND_PROFILE: float(getattr(frame, "pen_profile_mm", 0.35) or 0.35),
        KIND_CUT: float(getattr(frame, "pen_cut_mm", 0.5) or 0.5)}
    pens = {}
    for kind, w in widths.items():
        pen = QPen(_VECTOR_INK)
        pen.setWidthF(max(0.05, w))
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if kind == KIND_HIDDEN:
            # Dashed, in paper mm whatever the pen: 1.5 mm dash, 0.8 gap.
            pen.setCapStyle(Qt.FlatCap)
            w = max(0.05, w)
            pen.setDashPattern([1.5 / w, 0.8 / w])
        pens[kind] = pen
    return pens


def _layer_pen(base: QPen, style, kind) -> QPen:
    """``base`` (the class pen) with a layer's own line on it: its colour,
    its weight and its dash pattern in paper millimetres. A hidden line
    stays dashed; a cut keeps the cut's pen — ink and continuous line —
    with only the layer's cut weight on it, when it has one."""
    from core.hlr import KIND_CUT, KIND_HIDDEN
    from core.layers import LINETYPES
    if style is None:
        return base
    rgb, linetype, weight = style[:3]
    if kind == KIND_CUT:
        cut_weight = style[3] if len(style) > 3 else None
        if cut_weight is None:
            return base
        pen = QPen(base)
        pen.setWidthF(max(0.05, float(cut_weight)))
        return pen
    pen = QPen(base)
    if rgb is not None:
        # A shade darker than the swatch: the mid tones read on paper.
        pen.setColor(QColor.fromRgbF(*[c * 0.8 for c in rgb[:3]]))
    if weight is not None:
        pen.setWidthF(max(0.05, float(weight)))
    w = max(0.05, pen.widthF())
    pattern = (style[4] if len(style) > 4 and style[4] is not None
               else LINETYPES.get(linetype, ()))
    if kind == KIND_HIDDEN:
        pen.setDashPattern([1.5 / w, 0.8 / w])
    elif pattern:
        pen.setCapStyle(Qt.FlatCap)
        pen.setDashPattern([max(0.05, d) / w for d in pattern])
    return pen


def _paint_hlr_lines_mm(painter: QPainter, frame: MarcoVista, hlr,
                        kinds, budget=None, styles=None) -> None:
    """Ink the hidden-line segments thin → profile → cut, so the heavy
    lines always sit on top where they cross the light ones.

    With a ``budget`` it inks at most that many, keeping the SILHOUETTE:
    every cut line and every profile first, plain edges with what is left.
    That is the drag pass — see ``_DRAG_SEG_BUDGET``; a printed or exported
    sheet never passes one.

    ``styles`` — ``(tags, {layer: (rgb, linetype, weight, cut weight)})``
    from the layer-tagged drawing — inks each layer's lines with its own
    pen."""
    import numpy as np
    from PySide6.QtCore import QLineF
    from core.hlr import KIND_CUT, KIND_EDGE, KIND_HIDDEN, KIND_PROFILE
    segs = np.asarray(hlr, dtype=float).reshape(-1, 4)
    pens = vector_pens(frame)
    if kinds is None or len(kinds) != len(segs):
        groups = [(KIND_EDGE, segs
                   if budget is None else segs[:int(budget)])]
    else:
        k = np.asarray(kinds)
        rows = {kind: segs[k == kind]
                for kind in (KIND_HIDDEN, KIND_EDGE, KIND_PROFILE, KIND_CUT)}
        if budget is not None and len(segs) > budget:
            left = int(budget)
            for kind in (KIND_CUT, KIND_PROFILE, KIND_EDGE, KIND_HIDDEN):
                take = max(0, min(len(rows[kind]), left))
                rows[kind] = rows[kind][:take]
                left -= take
        groups = [(kind, rows[kind])
                  for kind in (KIND_HIDDEN, KIND_EDGE, KIND_PROFILE,
                               KIND_CUT)]
        tags = styles[0] if styles is not None else None
        if tags is not None and len(tags) == len(segs):
            # The same rows, split by layer: each layer with its own pen.
            groups = []
            for kind in (KIND_HIDDEN, KIND_EDGE, KIND_PROFILE, KIND_CUT):
                idx = np.nonzero(k == kind)[0][:len(rows[kind])]
                by_tag: dict = {}
                for i in idx:
                    by_tag.setdefault(tags[i], []).append(i)
                for tag, ids in by_tag.items():
                    style = styles[1].get(tag)
                    # The words of a line type (GAS…), on its edges only.
                    words = (style[5] if style is not None and len(style) > 5
                             and kind in (KIND_EDGE, KIND_PROFILE) else None)
                    groups.append((kind, segs[ids],
                                   _layer_pen(pens[kind], style, kind),
                                   words))
    for group in groups:
        kind, rows = group[0], group[1]
        if not len(rows):
            continue
        pen = group[2] if len(group) > 2 else pens[kind]
        painter.setPen(pen)
        painter.drawLines([QLineF(float(x0), float(y0), float(x1), float(y1))
                           for x0, y0, x1, y1 in rows])
        if len(group) > 3 and group[3] is not None:
            from views.hatch_paint import paint_line_text
            paint_line_text(painter, rows, group[3], pen.color())


def hatch_pen_mm(frame) -> float:
    """The pen of a frame's hatch lines, in paper mm: its own, else 70 % of
    the edges' pen — always the thin line of the drawing."""
    own = float(getattr(frame, "pen_hatch_mm", 0.0) or 0.0)
    if own > 0.0:
        return max(0.03, own)
    return max(0.03, 0.7 * float(getattr(frame, "pen_edge_mm", 0.18) or 0.18))


def _paint_cut_fills_mm(painter: QPainter, frame: MarcoVista, fills,
                        styles=None) -> None:
    """The poché: fill the closed section-cut rings (even-odd, so a hollow
    wall stays hollow) solid or with 45° hatching, under the lines.

    ``styles`` — one ``(QColor or None, pattern or None[, ground QColor or
    None[, ink QColor or None]])`` per ring, in the order of ``fills`` —
    fills each ring with its layer's colour and its layer's hatch pattern
    (core.hatches) over the layer's solid ground, the pattern in the
    layer's own ink; ``None`` in any place (and no list at all) is the
    frame's own."""
    mode = getattr(frame, "cut_fill", "solid") or "solid"
    if not fills or mode == "none":
        return
    if styles is not None and len(styles) == len(fills):
        # One pass per look, each even-odd on its own: a hollow wall stays
        # hollow, and the wall beside a door keeps its own fill.
        by_look: dict = {}
        for ring, style in zip(fills, styles):
            look = (tuple(style or ()) + (None,) * 5)[:5]
            key = tuple(c.name() if isinstance(c, QColor) else repr(c)
                        if isinstance(c, dict) else c for c in look)
            by_look.setdefault(key, (look, []))[1].append(ring)
        for look, rings in by_look.values():
            _fill_cut_rings(painter, frame, rings, *look)
        return
    _fill_cut_rings(painter, frame, fills, None)


def _fill_cut_rings(painter: QPainter, frame: MarcoVista, fills,
                    colour, hatch=None, ground=None, ink=None,
                    form=None) -> None:
    """Fill ``fills`` the frame's way (solid or hatched), in ``colour`` or,
    with ``None``, the frame's fill colour — or with ``hatch``, the layer's
    pattern: in the layer's colour over a pale ground of it when the frame
    fills by layer, else in the frame's fill colour on the paper; over
    ``ground``, the layer's own solid colour, and in ``ink``, the layer's
    own ink, whenever it has them. ``form`` — ``{"angle", "scale",
    "families"}`` (core.layers.cut_hatch_forms) — turns and sizes the
    pattern, and draws an imported one."""
    mode = getattr(frame, "cut_fill", "solid") or "solid"
    from PySide6.QtCore import QLineF
    from PySide6.QtGui import QPainterPath
    path = QPainterPath()
    path.setFillRule(Qt.OddEvenFill)
    for ring in fills:
        pts = [QPointF(float(x), float(y)) for x, y in ring]
        if len(pts) < 3:
            continue
        path.moveTo(pts[0])
        for q in pts[1:]:
            path.lineTo(q)
        path.closeSubpath()
    if path.isEmpty():
        return
    color = (QColor(colour) if colour is not None
             else QColor(getattr(frame, "cut_fill_color", "") or "#595e69"))
    if hatch:
        from views.hatch_paint import paint_hatch
        ink_frame, pale = color, None
        if colour is not None and hatch != "solid":
            ink_frame = QColor.fromRgbF(*[c * 0.7
                                          for c in color.getRgbF()[:3]])
            pale = QColor.fromRgbF(*[c + (1.0 - c) * 0.82
                                     for c in color.getRgbF()[:3]])
        scale = max(0.2, float(getattr(frame, "cut_hatch_mm", 1.5)
                               or 1.5) / 1.5)
        form = form or {}
        frame_scale = scale
        scale *= float(form.get("scale", 1.0) or 1.0)
        width = hatch_pen_mm(frame)
        ink = ink if ink is not None else ink_frame
        from core.hatches import COURSED, FITTED, PLACED, WOOD, paper_offset
        if hatch in WOOD and form.get("cross") and form.get("cut"):
            # Timber: a cross on each piece cut across its grain, the
            # wood pattern on the rest.
            from core.hatches import cut_across, fit_band
            from views.hatch_paint import paint_fitted
            n = float(form.get("scale_n", 100.0) or 100.0)
            # The grain from the 3D piece when known (form["depth"], how
            # far it runs through the plane), else from the cut's shape.
            depth = form.get("depth")
            across = [r for r in fills if cut_across(fit_band(r), n, depth)]
            if across:
                ids = {id(r) for r in across}
                rest = [r for r in fills if id(r) not in ids]
                cross_path = QPainterPath()
                cross_path.setFillRule(Qt.OddEvenFill)
                for ring in across:
                    cross_path.moveTo(QPointF(float(ring[0][0]),
                                              float(ring[0][1])))
                    for q in ring[1:]:
                        cross_path.lineTo(QPointF(float(q[0]), float(q[1])))
                    cross_path.closeSubpath()
                paint_fitted(painter, cross_path, across, "wood_cross", ink,
                             width, 1.0,
                             ground if ground is not None else pale)
                if not rest:
                    return
                path = QPainterPath()
                path.setFillRule(Qt.OddEvenFill)
                for ring in rest:
                    path.moveTo(QPointF(float(ring[0][0]),
                                        float(ring[0][1])))
                    for q in ring[1:]:
                        path.lineTo(QPointF(float(q[0]), float(q[1])))
                    path.closeSubpath()
                fills = rest
        if hatch in COURSED and form.get("cut") in ("plan", "vertical"):
            # Masonry as it is built: in a plan, the top of a course brick
            # by brick along each wall; in a vertical section, the courses
            # split where their bricks meet. A piece that is no wall (a
            # paved area, a wall cut along: its face) takes the pattern.
            from core.hatches import joints_mode
            from views.hatch_paint import paint_bond
            mode = joints_mode(form.get("joints"),
                               float(form.get("scale_n", 100.0) or 100.0))
            under = ground if ground is not None else pale
            if mode == "hatch":
                # Too small a scale for bricks: the 45° hatch.
                paint_hatch(painter, path, "diagonal", ink, width,
                            frame_scale * float(form.get("hatch_scale", 1.0)
                                                or 1.0), under)
                return
            if mode == "none":         # the outline only, on its ground
                if under is not None:
                    painter.fillPath(path, under)
                return
            rest = paint_bond(painter, path, fills, hatch, ink, width, under,
                              dict(form, scale=scale, joints=mode))
            if rest:
                rest_path = QPainterPath()
                rest_path.setFillRule(Qt.OddEvenFill)
                for ring in rest:
                    rest_path.moveTo(QPointF(float(ring[0][0]),
                                             float(ring[0][1])))
                    for q in ring[1:]:
                        rest_path.lineTo(QPointF(float(q[0]), float(q[1])))
                    rest_path.closeSubpath()
                paint_hatch(painter, rest_path, hatch, ink, width, scale,
                            None, float(form.get("angle", 0.0) or 0.0),
                            form.get("families"), paper_offset(form))
            return
        if hatch in FITTED:
            # Fitted to each piece: the symbol spans the layer's thickness.
            from views.hatch_paint import paint_fitted
            paint_fitted(painter, path, fills, hatch, ink, width,
                         1.0 / max(0.2, float(form.get("scale", 1.0) or 1.0)),
                         ground if ground is not None else pale)
            return
        paint_hatch(painter, path, hatch, ink, width, scale,
                    ground if ground is not None else pale,
                    float(form.get("angle", 0.0) or 0.0),
                    form.get("families"),
                    paper_offset(form) if hatch in PLACED else None)
        return
    painter.save()
    if mode == "hatch":
        painter.setClipPath(path, Qt.IntersectClip)
        step = max(0.3, float(getattr(frame, "cut_hatch_mm", 1.5) or 1.5))
        pen = QPen(color)
        pen.setWidthF(hatch_pen_mm(frame))
        painter.setPen(pen)
        br = path.boundingRect()
        # lines x + y = c, phase-locked to the frame so a moved frame keeps
        # its hatching
        c = math.floor((br.left() + br.top()) / step) * step
        c_end = br.right() + br.bottom()
        lines = []
        while c <= c_end:
            xa = max(br.left(), c - br.bottom())
            xb = min(br.right(), c - br.top())
            if xb > xa:
                lines.append(QLineF(xa, c - xa, xb, c - xb))
            c += step
        if lines:
            painter.drawLines(lines)
    else:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPath(path)
    painter.restore()


def _paint_section_mark_mm(painter: QPainter, a, ink: QColor,
                           halo: QColor) -> None:
    """A section mark: the cut line dash-dotted with a heavy stub at each
    end, an arrow toward the side the section looks at, and the letter
    in a bubble past the arrow — «A … A» across the plan."""
    import math as _math
    from PySide6.QtGui import QPolygonF
    _kind, x0, y0, x1, y1, ax, ay, label, size = a
    pen = QPen(ink, 0.35)
    pen.setDashPattern([8.0, 2.0, 1.0, 2.0])         # dash-dot, in pen widths
    pen.setCapStyle(Qt.FlatCap)
    painter.setPen(pen)
    painter.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    dx, dy = x1 - x0, y1 - y0
    ln = _math.hypot(dx, dy) or 1.0
    ux, uy = dx / ln, dy / ln
    stub = max(3.0, size * 1.2)
    arrow = max(2.5, size * 1.0)
    r = size * 0.95                                    # bubble radius
    heavy = QPen(ink, 0.7)
    heavy.setCapStyle(Qt.FlatCap)
    for ex, ey, sx, sy in ((x0, y0, ux, uy), (x1, y1, -ux, -uy)):
        # the stub: the last bit of the line, heavy
        painter.setPen(heavy)
        painter.drawLine(QPointF(ex, ey), QPointF(ex + sx * stub, ey + sy * stub))
        # the arrow: a filled triangle sitting on the stub, pointing (ax, ay)
        bx, by = ex + sx * stub * 0.5, ey + sy * stub * 0.5
        tip = QPointF(bx + ax * arrow, by + ay * arrow)
        wing = arrow * 0.45
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ink))
        painter.drawPolygon(QPolygonF([
            tip, QPointF(bx + ux * wing, by + uy * wing),
            QPointF(bx - ux * wing, by - uy * wing)]))
        painter.restore()
        # the letter, in a bubble past the arrow
        cx, cy = bx + ax * (arrow + 0.8 + r), by + ay * (arrow + 0.8 + r)
        painter.setPen(QPen(ink, 0.35))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        painter.setBrush(Qt.NoBrush)
        _draw_text_mm(painter, QRectF(cx - r, cy - r, 2 * r, 2 * r), label,
                      size * 0.9, bold=True,
                      align=Qt.AlignHCenter | Qt.AlignVCenter, color=ink)


def paint_frame_mm(painter: QPainter, frame: MarcoVista,
                   image: Optional[QImage], hlr=None, annots=None,
                   screen: bool = False, kinds=None, fills=None,
                   budget=None, missing: Optional[str] = None,
                   styles=None, fill_styles=None,
                   dpi: float = RENDER_DPI) -> None:
    r = QRectF(0, 0, frame.w_mm, frame.h_mm)
    if missing is not None:
        # The frame names a scene the model no longer has. It used to
        # render the live camera instead — an axonometric, uncut, where a
        # plan or a section was meant, with nothing to say why. It says so.
        painter.fillRect(r, QColor(253, 246, 236))
        pen = QPen(QColor(214, 120, 40))
        pen.setWidthF(0.35)
        pen.setStyle(Qt.DashLine)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(r)
        painter.restore()
        _draw_text_mm(painter, r.adjusted(3, 3, -3, -3), tr(
            "The scene «{name}» is missing: pick another view for this "
            "frame (Item properties ▸ View)", name=missing), 3.5,
            color=QColor(170, 90, 20))
        return
    if frame.style == "vectorial":
        painter.fillRect(r, QColor(255, 255, 255))
        if hlr is not None and len(hlr):
            painter.save()
            painter.setClipRect(r)
            _paint_cut_fills_mm(painter, frame, fills, fill_styles)
            _paint_hlr_lines_mm(painter, frame, hlr, kinds, budget, styles)
            painter.restore()
        else:
            _draw_text_mm(painter, r.adjusted(2, 2, -2, -2),
                          tr("Update the view to render"), 3.5,
                          color=QColor(140, 150, 160))
    elif image is not None and not image.isNull():
        # Never stretch the picture: draw it at the size it was rendered
        # for and clip it to the frame, so a frame resized mid-gesture
        # keeps an undistorted drawing (#80). What no longer fits is
        # hidden and the new area is paper; when the frame has not
        # changed since the render the two rects coincide (a 1:1 blit).
        img_r = QRectF(0, 0, image.width() * 25.4 / dpi,
                       image.height() * 25.4 / dpi)
        if (abs(img_r.width() - r.width()) < 0.1
                and abs(img_r.height() - r.height()) < 0.1):
            painter.drawImage(r, image)
        else:
            painter.fillRect(r, QColor(255, 255, 255))
            painter.save()
            painter.setClipRect(r)
            painter.drawImage(img_r, image)
            painter.restore()
        if getattr(frame, "hybrid", False) and hlr is not None and len(hlr):
            # Hybrid: the exact vector lines over the picture (rendered
            # without edges of its own) — they stay lines in the PDF.
            painter.save()
            painter.setClipRect(r)
            _paint_cut_fills_mm(painter, frame, fills, fill_styles)
            _paint_hlr_lines_mm(painter, frame, hlr, kinds, budget, styles)
            painter.restore()
    else:
        painter.fillRect(r, QColor(245, 246, 248))
        _draw_text_mm(painter, r.adjusted(2, 2, -2, -2),
                      tr("Update the view to render"), 3.5,
                      color=QColor(140, 150, 160))
    if annots:
        _paint_annots_mm(painter, frame, annots)
    if frame.grid_m > 0 and not getattr(frame, "perspective", False):
        # the graticule: model-metre grid at the frame's scale (a
        # perspective frame has none, so its squares would be a fiction)
        from core.composition import model_height_for_frame
        model_h = model_height_for_frame(frame.h_mm, frame.scale_n)
        step = frame.grid_m * frame.h_mm / model_h
        if step >= 2.0:                     # below 2 mm it's just moiré
            gpen = QPen(QColor(90, 140, 190, 120))
            gpen.setWidthF(0.12)
            painter.save()
            painter.setClipRect(r)
            painter.setPen(gpen)
            x = step
            while x < frame.w_mm:
                painter.drawLine(QPointF(x, 0), QPointF(x, frame.h_mm))
                x += step
            y = step
            while y < frame.h_mm:
                painter.drawLine(QPointF(0, y), QPointF(frame.w_mm, y))
                y += step
            painter.restore()
    if getattr(frame, "border", False):
        pen = QPen(QColor(getattr(frame, "border_color", "#282e36")))
        pen.setWidthF(max(0.1, float(getattr(frame, "border_mm", 0.3))))
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(r)
    elif screen:
        # Canvas-only guide so a borderless frame still reads as a frame;
        # the print gets nothing here (Marco, 2026-09-02).
        pen = QPen(QColor(150, 158, 166), 0.2, Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(r)
    if frame.show_title:
        _paint_view_title_mm(painter, frame)
    if getattr(frame, "show_scale", False):
        _paint_scale_label_mm(painter, frame)


def scalebar_ink_rect(sb: BarraEscala) -> QRectF:
    """What a scale bar inks (mm, item coordinates): the boxes, the end
    labels that hang past them and the caption under them."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    fm = QFontMetricsF(font)
    s = 2.6 / 100.0 * 0.75                  # the scale _draw_text_mm applies
    seg_m = sb.segment_m()
    first = fm.horizontalAdvance("0") * s
    last = fm.horizontalAdvance(f"{sb.segments * seg_m:g}") * s
    cap = fm.horizontalAdvance(
        tr("metres — scale 1:{n}", n=f"{sb.scale_n:g}")) * s
    w = sb.w_mm
    left = min(-first / 2.0, (w - cap) / 2.0, 0.0)
    right = max(w + last / 2.0, (w + cap) / 2.0, w)
    bottom = 2.4 + 4.6 + fm.height() * s
    return QRectF(left, -0.15, right - left, bottom + 0.15)


def paint_scalebar_mm(painter: QPainter, sb: BarraEscala) -> None:
    """Alternating black/white boxes + metre labels + the 1:N caption."""
    paint_item_bg(painter, sb)
    seg_mm = sb.segment_mm()
    seg_m = sb.segment_m()
    bar_h = 2.4
    pen = QPen(QColor(30, 36, 44))
    pen.setWidthF(0.25)
    painter.setPen(pen)
    for i in range(sb.segments):
        r = QRectF(i * seg_mm, 0, seg_mm, bar_h)
        painter.setBrush(QBrush(QColor(30, 36, 44)) if i % 2 == 0
                         else QBrush(QColor(255, 255, 255)))
        painter.drawRect(r)
    for i in range(sb.segments + 1):
        v = i * seg_m
        label = f"{v:g}"
        _draw_text_mm(painter,
                      QRectF(i * seg_mm - 12, bar_h + 0.8, 24, 4),
                      label, 2.6, align=Qt.AlignHCenter | Qt.AlignTop)
    _draw_text_mm(painter,
                  QRectF(0, bar_h + 4.6, sb.w_mm, 4),
                  tr("metres — scale 1:{n}", n=f"{sb.scale_n:g}"), 2.6,
                  align=Qt.AlignHCenter | Qt.AlignTop)


def chainage_step(length: float, step_m: float = 0.0) -> float:
    """The chainage step in metres: the user's, or the round one that spans
    *length* in about six marks. Shared by the profile's axis and the plan
    view's marks, so a sheet's chainages agree by construction."""
    from views.profile_panel import _nice_ticks
    if step_m and step_m > 0:
        return float(step_m)
    ticks = _nice_ticks(0.0, length, 6)
    return (ticks[1] - ticks[0]) if len(ticks) > 1 else (length or 1.0)


def _chainage(s: float, step: float) -> str:
    """Civil chainage, ``1+250`` style; decimals only when the step needs them."""
    km, m = int(s // 1000), s % 1000
    if step >= 1.0:
        return f"{km}+{m:03.0f}"
    return f"{km}+{m:06.2f}"


def paint_perfil_mm(painter: QPainter, m: PerfilTerreno, profile,
                    path_name: str = "", message=None) -> None:
    """The longitudinal profile in paper mm: title and scale caption, the
    grid with chainage and elevation labels, the ground line over its
    tinted fill, the axes. Horizontal scale 1:N (or fit to the width) and a
    vertical exaggeration (or fit to the height) — the pair every road and
    canal plan states next to the profile."""
    from views.profile_panel import _nice_ticks
    w, h = float(m.w_mm), float(m.h_mm)
    ink = QColor(30, 36, 44)
    grey = QColor(90, 98, 110)
    pen = QPen(ink)
    pen.setWidthF(0.25)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(QRectF(0, 0, w, h))
    t = max(1.0, float(m.text_mm))
    title = m.title or tr("Longitudinal profile — {name}",
                          name=path_name or tr("path"))
    _draw_text_mm(painter, QRectF(2.0, 1.0, w - 4.0, t * 1.7), title,
                  t * 1.15, bold=True)
    if profile is None or not profile.samples or profile.max_elevation() is None:
        _draw_text_mm(painter, QRectF(2.0, h / 2 - t, w - 4.0, t * 2.2),
                      message or tr("Loading terrain…"), t,
                      align=Qt.AlignCenter, color=grey)
        return
    left, right = 4.0 + t * 4.2, w - 3.0
    top, bottom = t * 1.7 + 3.0 + t * 1.4, h - (t * 2.2 + 3.0)
    pw, ph = right - left, bottom - top
    if pw < 10.0 or ph < 8.0:
        return
    length = profile.length or 1.0
    elo, ehi = profile.min_elevation(), profile.max_elevation()
    if ehi - elo < 1.0:
        elo, ehi = elo - 1.0, ehi + 1.0
    v_ticks = _nice_ticks(elo, ehi, 4)
    step_v = float(m.grid_v_m) or (v_ticks[1] - v_ticks[0] if len(v_ticks) > 1 else 1.0)
    base = math.floor(elo / step_v) * step_v            # cota de comparación
    topv = math.ceil(ehi / step_v) * step_v
    if topv <= base:
        topv = base + step_v
    fitted_h = False
    if m.scale_n > 0:
        mm_per_m_h = 1000.0 / float(m.scale_n)
        if length * mm_per_m_h > pw:                    # would not fit: fall back
            mm_per_m_h, fitted_h = pw / length, True
    else:
        mm_per_m_h = pw / length
    if m.exag > 0:
        mm_per_m_v = mm_per_m_h * float(m.exag)
        if (topv - base) * mm_per_m_v > ph:
            mm_per_m_v = ph / (topv - base)
    else:
        mm_per_m_v = ph / (topv - base)
    exag_eff = mm_per_m_v / mm_per_m_h if mm_per_m_h > 0 else 1.0

    def sx(s):
        return left + s * mm_per_m_h

    def sy(e):
        return bottom - (e - base) * mm_per_m_v

    plot_right = sx(length)
    plot_top = sy(topv)
    # grid + labels
    step_h = chainage_step(length, float(m.grid_h_m))
    light = QPen(QColor(200, 206, 214))
    light.setWidthF(0.12)
    s_val = 0.0
    while s_val <= length + 1e-6:
        x = sx(s_val)
        if m.grid:
            painter.setPen(light)
            painter.drawLine(QPointF(x, plot_top), QPointF(x, bottom))
        _draw_text_mm(painter, QRectF(x - 12.0, bottom + 0.8, 24.0, t * 1.4),
                      _chainage(s_val, step_h), t,
                      align=Qt.AlignHCenter | Qt.AlignTop, color=grey)
        s_val += step_h
    e_val = base
    while e_val <= topv + 1e-6:
        y = sy(e_val)
        if m.grid:
            painter.setPen(light)
            painter.drawLine(QPointF(left, y), QPointF(plot_right, y))
        _draw_text_mm(painter, QRectF(1.0, y - t * 0.7, left - 2.0, t * 1.4),
                      f"{e_val:g}", t, align=Qt.AlignRight | Qt.AlignVCenter,
                      color=grey)
        e_val += step_v
    # the ground: runs split where the DEM is still missing
    runs, cur = [], []
    for smp in profile.samples:
        if smp.elevation is None:
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(QPointF(sx(smp.station), sy(smp.elevation)))
    if cur:
        runs.append(cur)
    from PySide6.QtGui import QPolygonF
    for run in runs:
        if len(run) < 2:
            continue
        if m.fill:
            poly = QPolygonF(run + [QPointF(run[-1].x(), bottom),
                                    QPointF(run[0].x(), bottom)])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(120, 170, 110, 60)))
            painter.drawPolygon(poly)
            painter.setBrush(Qt.NoBrush)
        line = QPen(QColor(60, 110, 50))
        line.setWidthF(0.4)
        painter.setPen(line)
        painter.drawPolyline(QPolygonF(run))
    # axes
    axis = QPen(ink)
    axis.setWidthF(0.3)
    painter.setPen(axis)
    painter.drawLine(QPointF(left, plot_top), QPointF(left, bottom))
    painter.drawLine(QPointF(left, bottom), QPointF(plot_right, bottom))
    # caption: the scales, as a plan states them
    cap = tr("Scale H 1:{h} · V 1:{v} · vert. exag. ×{k}",
             h=f"{1000.0 / mm_per_m_h:.0f}", v=f"{1000.0 / mm_per_m_v:.0f}",
             k=f"{exag_eff:.1f}")
    if fitted_h:
        cap += "  " + tr("(fitted to the width)")
    if message:
        cap += "  " + message
    _draw_text_mm(painter, QRectF(2.0, t * 1.7 + 1.6, w - 4.0, t * 1.4), cap,
                  t * 0.9, color=grey)


def paint_norte_mm(painter: QPainter, n: FlechaNorte) -> None:
    """Circle + needle + N, the whole symbol rotated to the project north.

    The N rides the needle's tip, outside the circle, and turns with it
    (Marco, 2026-09-20: «cuando giro la N de norte debería la N girar
    también») — at 0° it sits where its band used to be, above the
    compass. The compass is centred in the box and sized so the letter
    stays inside the box at every angle: the item paints nothing beyond
    its own bounds."""
    paint_item_bg(painter, n)
    sz = n.size_mm
    c = sz / 2.0
    rad = sz * 0.30
    painter.save()
    painter.translate(c, c)
    painter.rotate(n.angle_deg)
    pen = QPen(QColor(30, 36, 44))
    pen.setWidthF(0.35)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawEllipse(QPointF(0, 0), rad * 0.92, rad * 0.92)
    from PySide6.QtGui import QPolygonF
    r = rad * 0.78
    painter.setBrush(QBrush(QColor(30, 36, 44)))
    painter.drawPolygon(QPolygonF([QPointF(0, -r), QPointF(r * 0.28, r * 0.35),
                                   QPointF(0, r * 0.12)]))
    painter.setBrush(QBrush(QColor(255, 255, 255)))
    painter.drawPolygon(QPolygonF([QPointF(0, -r), QPointF(-r * 0.28, r * 0.35),
                                   QPointF(0, r * 0.12)]))
    # the N: centred 0.40·sz out along the needle, 0.18·sz tall — its far
    # edge at 0.49·sz, just inside the box whichever way it points
    h = sz * 0.18
    _draw_text_mm(painter, QRectF(-c, -sz * 0.40 - h / 2, sz, h), "N", h,
                  bold=True, align=Qt.AlignCenter)
    painter.restore()


def _entry_rgb(sw: dict, default: QColor) -> QColor:
    rgb = sw.get("color")
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        try:
            return QColor.fromRgbF(*[max(0.0, min(1.0, float(c)))
                                     for c in rgb[:3]])
        except (TypeError, ValueError):
            pass
    return QColor(default)


def _entry_pattern(sw: dict) -> list:
    from core.layers import LINETYPES
    return list(sw.get("pattern") or LINETYPES.get(sw.get("linetype"), ()))


def _sample_pen(color: QColor, width: float, pattern) -> QPen:
    """A legend sample's line: the line type shrunk to fit the 4 mm box,
    as the legend always drew it."""
    pen = QPen(color, width)
    pen.setCapStyle(Qt.FlatCap)
    if pattern:
        pen.setDashPattern([max(0.05, d) / width * 0.4 for d in pattern])
    return pen


def _paint_entry_hatch(painter: QPainter, sw: dict, box: QRectF) -> None:
    """The layer's cut hatch over its colour, as on the cut."""
    hatch = sw.get("hatch")
    if not hatch:
        return
    from PySide6.QtGui import QPainterPath
    from views.hatch_paint import paint_hatch
    path = QPainterPath()
    path.addRect(box)
    under = sw.get("hatch_ground")
    own = sw.get("hatch_color")
    paint_hatch(painter, path, hatch,
                QColor.fromRgbF(*[float(c) for c in own[:3]])
                if isinstance(own, (list, tuple)) and len(own) >= 3
                else QColor(30, 36, 44), 0.12, 0.6,
                angle=float(sw.get("hatch_angle", 0.0) or 0.0),
                families=sw.get("hatch_families"),
                ground=(QColor.fromRgbF(*[float(c) for c in under[:3]])
                        if isinstance(under, (list, tuple))
                        and len(under) >= 3
                        else QColor(255, 255, 255)
                        if hatch != "solid" else None))
    painter.setPen(QPen(QColor(30, 36, 44), 0.2))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(box)


def paint_legend_sample(painter: QPainter, sw: dict, box: QRectF) -> None:
    """One legend row's sample in ``box`` (mm): the layer's own look, or
    the line / fill / line-and-fill the user picked for the row (Marco,
    19-11: «como lo hace QGIS»)."""
    ink = QColor(30, 36, 44)
    symbol = sw.get("symbol", "") or ""
    mid = box.center().y()
    if symbol == "line":
        painter.setPen(_sample_pen(_entry_rgb(sw, ink), 0.35,
                                   _entry_pattern(sw)))
        painter.drawLine(QPointF(box.left(), mid), QPointF(box.right(), mid))
        return
    if symbol == "line_fill":
        col = _entry_rgb(sw, ink)
        fill = QColor(col)
        fill.setAlphaF(0.35)
        painter.setBrush(QBrush(fill))
        painter.setPen(_sample_pen(col, 0.35, _entry_pattern(sw)))
        painter.drawRect(box)
        return
    painter.setBrush(QBrush(_entry_rgb(sw, QColor(226, 232, 238))))
    painter.setPen(QPen(ink, 0.2))
    painter.drawRect(box)
    _paint_entry_hatch(painter, sw, box)
    if symbol == "fill":
        return
    pattern = _entry_pattern(sw)
    if pattern:
        # The layer's line type, drawn across the swatch.
        painter.setPen(_sample_pen(ink, 0.25, pattern))
        painter.drawLine(QPointF(box.left(), mid), QPointF(box.right(), mid))


def item_bg_rect(m) -> Optional[QRectF]:
    """Where an item's background fill goes (mm, item coordinates), or None
    when it has none: the drawing's own extent plus the margin."""
    if not (getattr(m, "bg_color", "") or ""):
        return None
    pad = max(0.0, float(getattr(m, "bg_margin_mm", 0.0) or 0.0))
    if isinstance(m, BarraEscala):
        r = scalebar_ink_rect(m)
    elif isinstance(m, FlechaNorte):
        r = QRectF(0, 0, m.size_mm, m.size_mm)
    else:
        r = QRectF(0, 0, m.w_mm, m.h_mm)
    return r.adjusted(-pad, -pad, pad, pad)


def paint_item_bg(painter: QPainter, m) -> None:
    """The fill behind a scale bar, a north arrow or a legend — painted
    first, so the drawing sits on it on the canvas and in every export."""
    r = item_bg_rect(m)
    if r is None:
        return
    painter.fillRect(r, _with_opacity(m.bg_color,
                                      getattr(m, "bg_opacity", 1.0)))


def paint_leyenda_mm(painter: QPainter, le: Leyenda) -> None:
    from core.composition import legend_entries
    r = QRectF(0, 0, le.w_mm, le.h_mm)
    paint_item_bg(painter, le)
    pen = QPen(QColor(30, 36, 44))
    pen.setWidthF(0.3)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(r)
    _draw_text_mm(painter, QRectF(2, 1.4, le.w_mm - 4, 5), le.title,
                  3.2, bold=True)
    y = 7.5
    entries = legend_entries(le) or [{"label": tr("(no layers)")}]
    for sw in entries:
        paint_legend_sample(painter, sw, QRectF(2.2, y + 0.8, 4.0, 3.2))
        _draw_text_mm(painter, QRectF(8, y + 0.7, le.w_mm - 10, 5),
                      str(sw.get("label", "")), 2.8)
        y += 5.5


def toc_page_empty(ix: IndiceLaminas, rows, page: int, pages: int) -> bool:
    """A split index's element whose page lies past the end: no rows yet."""
    return ix.per_page > 0 and page > pages and not rows


def paint_indice_mm(painter: QPainter, ix: IndiceLaminas, rows,
                    page: int = 1, pages: int = 1) -> None:
    """A sheet index (issue #1409): the title, then one row per sheet —
    its name, a dotted (or plain) leader and its number at the right
    edge. Folder rows (tree layout) are bold, without a number.

    A split index's element set to a page past the end has nothing to
    list yet: nothing is drawn — no frame, no title — until the document
    grows enough to fill that page (see :func:`toc_slice`)."""
    from PySide6.QtGui import QFontMetricsF
    if toc_page_empty(ix, rows, page, pages):
        return
    w = ix.w_mm
    h = ix.height_mm(len(rows))
    ink = QColor(30, 36, 44)
    if ix.border:
        r = QRectF(0, 0, w, h)
        painter.fillRect(r, QColor(255, 255, 255))
        pen = QPen(ink)
        pen.setWidthF(0.3)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(r)
    pad = ix.PAD_MM
    size = ix.text_mm()
    y = pad
    if ix.show_title:
        title = ix.title or tr("SHEET INDEX")
        if pages > 1:
            title += f"  ({page}/{pages})"
        _draw_text_mm(painter, QRectF(pad, y, w - 2 * pad, ix.title_mm()),
                      title, size * 1.15, bold=True)
        y += ix.title_mm()
    # Measured the way _draw_text_mm draws: a 100 px font scaled by s.
    s = size / 100.0 * 0.75
    row_h = ix.row_mm()
    right = w - pad
    gap = size * 0.4
    for e in rows:
        font = QFont("Sans Serif")
        font.setPixelSize(100)
        font.setBold(e.folder)
        fm = QFontMetricsF(font)
        x0 = pad + e.level * size * 1.5
        num_w = 0.0
        if ix.show_numbers and e.number:
            num_w = fm.horizontalAdvance(e.number) * s
            _draw_text_mm(painter, QRectF(right - num_w - size, y,
                                          num_w + size, row_h),
                          e.number, size, align=Qt.AlignRight | Qt.AlignTop)
        avail = max(0.0, right - x0 - (num_w + gap if num_w else 0.0))
        label = fm.elidedText(e.label, Qt.ElideRight, avail / s)
        _draw_text_mm(painter, QRectF(x0, y, avail + size, row_h), label,
                      size, bold=e.folder)
        lead_x0 = x0 + fm.horizontalAdvance(label) * s + gap
        lead_x1 = right - num_w - gap
        if (ix.leader != "none" and num_w and not e.folder
                and lead_x1 - lead_x0 > size):
            base = y + fm.ascent() * s
            if ix.leader == "line":
                lpen = QPen(ink, max(0.08, size * 0.05))
                base -= size * 0.05
            else:
                dot = max(0.12, size * 0.1)
                lpen = QPen(ink, dot)
                lpen.setCapStyle(Qt.RoundCap)
                # dashes of next to nothing with round caps: a row of dots
                lpen.setDashPattern([0.001, size * 0.45 / dot])
                base -= dot / 2
            painter.setPen(lpen)
            painter.drawLine(QPointF(lead_x0, base), QPointF(lead_x1, base))
        y += row_h


def _bim_table_settings(tb: TablaBim) -> tuple:
    """What the rows of BIM table *tb* depend on: all its settings but its
    place and stacking on the sheet."""
    from dataclasses import fields
    return tuple((f.name, repr(getattr(tb, f.name)))
                 for f in fields(tb)
                 if f.name not in ("x_mm", "y_mm", "z", "locked",
                                   "group_id", "hidden"))


def bim_table_column_widths(tb: TablaBim, header, rows, total) -> list:
    """The width (mm) of each column of a BIM table: what its longest text
    needs; when they do not fit ``w_mm`` the text columns give up room
    first (their text is elided), then every column alike."""
    from PySide6.QtGui import QFontMetricsF
    from core.bim_table import is_picture, summable, table_columns
    n = len(header)
    if not n:
        return []
    keys = table_columns(tb)
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    font.setBold(True)
    fm = QFontMetricsF(font)
    s = tb.text_mm() / 100.0 * 0.75
    gap = tb.text_mm() * 1.2               # cell padding, both sides
    need = [0.0] * n
    lines = [header] + [r.cells for r in rows if r.kind != "heading"] + (
        [total.cells] if total is not None else [])
    for cells in lines:
        for i, text in enumerate(cells[:n]):
            need[i] = max(need[i], fm.horizontalAdvance(str(text)) * s + gap)
    for i, k in enumerate(keys[:n]):
        if is_picture(k):
            need[i] = max(need[i], tb.picture_height_mm() + gap)
    avail = max(1.0, tb.w_mm - 2 * tb.PAD_MM)
    widths = list(need)
    if sum(widths) > avail:
        text_cols = [i for i, k in enumerate(keys[:n])
                     if not summable(k) and not is_picture(k)]
        fixed = sum(w for i, w in enumerate(widths) if i not in text_cols)
        room = avail - fixed
        if text_cols and room > gap * len(text_cols):
            want = sum(widths[i] for i in text_cols)
            for i in text_cols:
                widths[i] = room * widths[i] / want
        else:
            widths = [w * avail / sum(widths) for w in widths]
    elif sum(widths) < avail:
        extra = (avail - sum(widths)) / n   # spread the slack evenly
        widths = [w + extra for w in widths]
    return widths


def bim_table_height_mm(tb: TablaBim, rows) -> float:
    """The height of a BIM table showing ``rows``: those of an object or a
    group are taller when the table has pictures."""
    from core.bim_table import has_pictures
    pictured = (sum(1 for r in rows if r.kind == "row")
                if has_pictures(tb) else 0)
    return tb.height_mm(len(rows), pictured)


def paint_object_picture_mm(painter: QPainter, pic, rect: QRectF,
                            k: float) -> None:
    """A :class:`core.object_picture.Picture` centred in ``rect`` (mm) at
    ``k`` mm per metre: the colours far to near, the lines over them."""
    ox = rect.x() + (rect.width() - pic.w * k) / 2.0
    oy = rect.y() + (rect.height() - pic.h * k) / 2.0
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    for rings, rgb, opacity in pic.fills:
        path = QPainterPath()
        path.setFillRule(Qt.OddEvenFill)
        for ring in rings:
            path.addPolygon(QPolygonF([QPointF(ox + x * k, oy + y * k)
                                       for x, y in ring]))
            path.closeSubpath()
        colour = QColor.fromRgbF(*(max(0.0, min(1.0, float(c)))
                                   for c in rgb))
        colour.setAlphaF(max(0.0, min(1.0, opacity)))
        # A hair of its own colour closes the seam between two faces; on
        # glass it would show twice.
        painter.setPen(QPen(colour, 0.05) if opacity >= 1.0 else Qt.NoPen)
        painter.setBrush(colour)
        painter.drawPath(path)
    ink = QColor(30, 36, 44)
    for outline, width in ((False, 0.09), (True, 0.18)):
        pen = QPen(ink, width)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawLines([QLineF(ox + a * k, oy + b * k,
                                  ox + c * k, oy + d * k)
                           for a, b, c, d in pic.lines[pic.profile == outline]])
    painter.restore()


def _paint_bim_pictures(painter, tb, cells, picture) -> None:
    """The pictures of one view: ``cells`` are ``(source, rect)``. At one
    scale, or each filling its cell (``tb.picture_same_scale``)."""
    from core.object_picture import common_scale
    if picture is None:
        return
    shown = []
    for source, rect in cells:
        pic = picture(source) if source is not None else None
        if pic is not None:
            m = min(1.0, rect.width() * 0.1, rect.height() * 0.1)
            shown.append((pic, rect.adjusted(m, m, -m, -m)))
    if not shown:
        return
    one = min(common_scale([pic], r.width(), r.height()) for pic, r in shown)
    for pic, r in shown:
        paint_object_picture_mm(
            painter, pic, r, one if tb.picture_same_scale
            else common_scale([pic], r.width(), r.height()))


def _paint_bim_columns_mm(painter, tb, header, rows, total, y,
                          pictures) -> None:
    """The body of a BIM table with one object per column: a line per
    property, its name at the left, then the objects; the total is the last
    column. ``y``: under the title. A paged table keeps the column width of
    a full page."""
    from PySide6.QtGui import QFontMetricsF
    from core.bim_table import is_picture, table_columns
    keys = table_columns(tb)
    size = tb.text_mm()
    half, s = size * 0.6, size / 100.0 * 0.75
    ink = QColor(30, 36, 44)
    font = QFont("Sans Serif")
    font.setPixelSize(100)
    font.setBold(True)
    bold_fm = QFontMetricsF(font)
    plain = QFont(font)
    plain.setBold(False)
    plain_fm = QFontMetricsF(plain)
    x0, avail = tb.PAD_MM, max(1.0, tb.w_mm - 2 * tb.PAD_MM)
    label_w = 0.0
    if tb.show_header:
        label_w = min(avail * 0.4, max(
            (bold_fm.horizontalAdvance(t) * s for t in header),
            default=0.0) + 2 * half + 0.5)
    shown = list(rows) + ([total] if total is not None else [])
    n = max(len(rows), tb.per_page) + (1 if total is not None else 0)
    cw = (avail - label_w) / max(n, 1)
    x1 = x0 + label_w + cw * len(shown)
    tops = [y]
    for i, key in enumerate(keys):
        pictured = is_picture(key)
        h = tb.picture_height_mm() if pictured else tb.row_mm()
        ty = y + (h - size * 1.2) / 2.0 if pictured else y + size * 0.2
        if tb.show_header:
            _draw_text_mm(painter, QRectF(x0 + half, ty,
                                          label_w - half + size, h),
                          bold_fm.elidedText(header[i], Qt.ElideRight,
                                             (label_w - 2 * half) / s),
                          size, bold=True)
        for j, row in enumerate(shown):
            x = x0 + label_w + j * cw
            bold = row.kind == "total"
            text = (bold_fm if bold else plain_fm).elidedText(
                str(row.cells[i]), Qt.ElideRight, max(0.0, cw - 2 * half) / s)
            _draw_text_mm(painter, QRectF(x, ty, cw, h), text, size,
                          bold=bold, align=Qt.AlignHCenter | Qt.AlignTop)
        if pictured and pictures is not None:
            _paint_bim_pictures(
                painter, tb, [(r.source, QRectF(x0 + label_w + j * cw, y,
                                                cw, h))
                              for j, r in enumerate(rows)],
                lambda src, v=key[4:]: pictures(src, v))
        y += h
        tops.append(y)
    if tb.grid:
        painter.setPen(QPen(ink, 0.12))
        for t in tops:
            painter.drawLine(QPointF(x0, t), QPointF(x1, t))
        xs = [x0] + [x0 + label_w + j * cw for j in range(len(shown) + 1)]
        for x in xs:
            painter.drawLine(QPointF(x, tops[0]), QPointF(x, tops[-1]))


def paint_bim_table_mm(painter: QPainter, tb: TablaBim, header, rows,
                       total=None, page: int = 1, pages: int = 1,
                       pictures=None) -> None:
    """A BIM results table (issue #1718): the title, a header row, one row
    per object or group — with the groups' heading rows across the table
    and their bold subtotal rows —, and the total row; text columns left,
    sums right, thin rules between the rows.

    Like the sheet index, a split table's element set to a page past the
    end draws nothing until the model grows enough to fill that page.

    ``pictures(source, view)`` gives the drawing of an object
    (:func:`core.object_picture.draw`), or ``None`` for an empty cell."""
    from PySide6.QtGui import QFontMetricsF
    from core.bim_table import (has_pictures, in_columns, is_picture,
                                summable, table_columns)
    if tb.per_page > 0 and page > pages and not rows:
        return
    w = tb.w_mm
    h = bim_table_height_mm(tb, rows)
    ink = QColor(30, 36, 44)
    if tb.border:
        r = QRectF(0, 0, w, h)
        painter.fillRect(r, QColor(255, 255, 255))
        pen = QPen(ink)
        pen.setWidthF(0.3)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(r)
    pad = tb.PAD_MM
    size = tb.text_mm()
    y = pad
    if tb.show_title:
        title = tb.title or tr("BIM SCHEDULE")
        if pages > 1:
            title += f"  ({page}/{pages})"
        _draw_text_mm(painter, QRectF(pad, y, w - 2 * pad, tb.title_mm()),
                      title, size * 1.15, bold=True)
        y += tb.title_mm()
    if in_columns(tb):
        _paint_bim_columns_mm(painter, tb, header, rows, total, y, pictures)
        return
    widths = bim_table_column_widths(tb, header, rows, total)
    keys = table_columns(tb)
    tall = tb.picture_height_mm() if has_pictures(tb) else tb.row_mm()
    from core.bim_table import GEO_KEYS
    numeric = [summable(k) or k in GEO_KEYS for k in keys]
    row_h = tb.row_mm()
    half = size * 0.6
    s = size / 100.0 * 0.75

    def _line(cells, bold=False, high=row_h):
        down = (high - row_h) / 2.0         # beside a picture: centred
        font = QFont("Sans Serif")
        font.setPixelSize(100)
        font.setBold(bold)
        fm = QFontMetricsF(font)
        x = pad
        for i, text in enumerate(cells[:len(widths)]):
            cw = widths[i]
            inner = max(0.0, cw - 2 * half)
            shown = fm.elidedText(str(text), Qt.ElideRight, inner / s)
            right = i < len(numeric) and numeric[i]
            align = (Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignTop
            _draw_text_mm(painter, QRectF(x + half, y + down + size * 0.2,
                                          inner + (size if not right else 0),
                                          row_h), shown, size, bold=bold,
                          align=align)
            x += cw

    rule = QPen(ink, 0.12)
    strong = QPen(ink, 0.25)
    x1 = pad + sum(widths)
    if tb.show_header:
        _line(header, bold=True)
        y += row_h
        painter.setPen(strong)
        painter.drawLine(QPointF(pad, y), QPointF(x1, y))
    cells_of: dict = {}                # view → its cells, (source, rect)
    for i, row in enumerate(rows):
        high = tall if row.kind == "row" else row_h
        if row.kind == "heading":
            # A group's title: one cell across the table, indented per level.
            indent = half + row.level * size
            _draw_text_mm(painter, QRectF(pad + indent, y + size * 0.2,
                                          max(1.0, x1 - pad - indent),
                                          row_h), str(row.cells[0]),
                          size, bold=True)
        else:
            _line(row.cells, bold=row.kind == "subtotal", high=high)
        if row.kind == "row":
            x = pad
            for key, cw in zip(keys, widths):
                if is_picture(key):
                    cells_of.setdefault(key[4:], []).append(
                        (row.source, QRectF(x, y, cw, high)))
                x += cw
        y += high
        if tb.grid and i < len(rows) - 1:
            painter.setPen(rule)
            painter.drawLine(QPointF(pad, y), QPointF(x1, y))
    if total is not None:
        painter.setPen(strong)
        painter.drawLine(QPointF(pad, y), QPointF(x1, y))
        _line(total.cells, bold=True)
        y += row_h
    if pictures is not None:
        for view, cells in cells_of.items():
            _paint_bim_pictures(painter, tb, cells,
                                lambda src, v=view: pictures(src, v))


#: The corners the «back to the index» button may sit in (#1695).
TOC_BACK_CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")


def toc_back_box_mm(comp, ix: IndiceLaminas) -> tuple:
    """``(x, y, w, h)`` of the «back to the index» button on sheet
    ``comp``, in sheet mm: a square of ``ix.pdf_back_size_mm`` in the
    corner ``ix.pdf_back_corner``, inside the sheet's margin."""
    w_mm, h_mm = comp.page_size_mm()
    side = min(max(3.0, float(ix.pdf_back_size_mm or 8.0)), 40.0)
    m = max(2.0, float(getattr(comp, "margin_mm", 10.0) or 0.0) / 2.0)
    corner = (ix.pdf_back_corner if ix.pdf_back_corner in TOC_BACK_CORNERS
              else "top-right")
    x = m if corner.endswith("left") else w_mm - m - side
    y = m if corner.startswith("top") else h_mm - m - side
    return (x, y, side, side)


def paint_toc_back_mm(painter: QPainter, box) -> None:
    """The «back to the index» button (#1695): a rounded square with the
    lines of a list and an arrow up — drawn on the PDF pages only."""
    x, y, w, h = box
    ink = QColor(30, 36, 44)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(ink, max(0.15, w * 0.04))
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(QColor(255, 255, 255, 230))
    painter.drawRoundedRect(QRectF(x, y, w, h), w * 0.18, w * 0.18)
    # Three lines of a list on the left…
    for k in range(3):
        ly = y + h * (0.32 + 0.18 * k)
        painter.drawLine(QPointF(x + w * 0.2, ly), QPointF(x + w * 0.24, ly))
        painter.drawLine(QPointF(x + w * 0.33, ly), QPointF(x + w * 0.56, ly))
    # …and an arrow up on the right: back to it.
    ax = x + w * 0.74
    painter.drawLine(QPointF(ax, y + h * 0.72), QPointF(ax, y + h * 0.28))
    painter.drawLine(QPointF(ax, y + h * 0.28),
                     QPointF(ax - w * 0.1, y + h * 0.4))
    painter.drawLine(QPointF(ax, y + h * 0.28),
                     QPointF(ax + w * 0.1, y + h * 0.4))
    painter.restore()


def paint_forma_mm(painter: QPainter, f: FormaItem) -> None:
    pen = QPen(QColor(f.color))
    pen.setWidthF(f.stroke_mm)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(QBrush(QColor(f.fill_color))
                     if f.fill and f.kind in ("rect", "elipse", "poligono")
                     else Qt.NoBrush)
    r = QRectF(0, 0, f.w_mm, f.h_mm)
    if f.kind == "rect":
        rad = min(f.radius_mm, f.w_mm / 2, f.h_mm / 2)
        if rad > 0.01:
            painter.drawRoundedRect(r, rad, rad)
        else:
            painter.drawRect(r)
    elif f.kind == "elipse":
        painter.drawEllipse(r)
    elif f.kind == "poligono":
        import math as _math
        from PySide6.QtGui import QPolygonF
        n = max(3, min(int(f.sides), 24))
        cx, cy = f.w_mm / 2, f.h_mm / 2
        # vertex at the top, inscribed in the item's box (an octagon in a
        # square box comes out regular)
        pts = [QPointF(cx + cx * _math.sin(2 * _math.pi * i / n),
                       cy - cy * _math.cos(2 * _math.pi * i / n))
               for i in range(n)]
        painter.drawPolygon(QPolygonF(pts))
    else:
        a = QPointF(0, f.h_mm if f.invert else 0)
        b = QPointF(f.w_mm, 0 if f.invert else f.h_mm)
        if f.kind == "terreno":
            _paint_ground_mm(painter, f, a, b)
        painter.drawLine(a, b)
        if f.kind == "flecha":
            import math as _math
            from PySide6.QtGui import QPolygonF
            ang = _math.atan2(b.y() - a.y(), b.x() - a.x())
            L = max(2.5, f.stroke_mm * 7)
            for da in (_math.radians(153), -_math.radians(153)):
                painter.drawLine(b, QPointF(
                    b.x() + L * _math.cos(ang + da),
                    b.y() + L * _math.sin(ang + da)))


def _paint_ground_mm(painter: QPainter, f: FormaItem, a: QPointF,
                     b: QPointF) -> None:
    """What hangs UNDER a ground line (the line itself is drawn by the
    caller, on top): 45° ticks, a hatched band or a filled band. «Under»
    is the side of positive page y, whichever way the line slopes, so a
    grade drawn right-to-left still buries the right side."""
    import math as _math
    from PySide6.QtGui import QPolygonF
    dx, dy = b.x() - a.x(), b.y() - a.y()
    length = _math.hypot(dx, dy)
    if length < 1e-6:
        return
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux                     # a normal; flip it to point DOWN
    if ny < 0:
        nx, ny = -nx, -ny
    step = max(0.5, float(f.tick_step_mm))
    tick = max(0.2, float(f.tick_mm))
    depth = max(0.5, float(f.band_mm))
    mode = f.ground or "ticks"
    if mode == "band":
        col = QColor(f.fill_color)
        col.setAlphaF(0.6)
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(col))
        painter.drawPolygon(QPolygonF([
            a, b, QPointF(b.x() + nx * depth, b.y() + ny * depth),
            QPointF(a.x() + nx * depth, a.y() + ny * depth)]))
        painter.restore()
        return
    # 45° strokes: from the line, down and BACK along it (the classic
    # earth ticks lean against the direction of travel). A hatch band is
    # the same strokes, longer, clipped to the band and closed underneath.
    pen = QPen(QColor(f.color))
    pen.setWidthF(max(0.1, f.stroke_mm * 0.6))
    pen.setCapStyle(Qt.RoundCap)
    painter.save()
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    if mode == "hatch":
        band = QPolygonF([
            a, b, QPointF(b.x() + nx * depth, b.y() + ny * depth),
            QPointF(a.x() + nx * depth, a.y() + ny * depth)])
        painter.setClipRect(painter.clipBoundingRect()
                            if painter.hasClipping() else
                            QRectF(-1e6, -1e6, 2e6, 2e6))
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addPolygon(band)
        painter.setClipPath(path, Qt.IntersectClip)
        reach = depth * _math.sqrt(2.0)      # a 45° stroke spanning the band
        t = -depth
        while t < length + depth:
            x0, y0 = a.x() + ux * t, a.y() + uy * t
            painter.drawLine(QPointF(x0, y0), QPointF(
                x0 + (nx - ux) * reach / _math.sqrt(2.0),
                y0 + (ny - uy) * reach / _math.sqrt(2.0)))
            t += step
        painter.restore()
        painter.save()
        painter.setPen(pen)
        painter.drawLine(QPointF(a.x() + nx * depth, a.y() + ny * depth),
                         QPointF(b.x() + nx * depth, b.y() + ny * depth))
        painter.restore()
        return
    t = step / 2.0
    k = tick / _math.sqrt(2.0)
    while t <= length:
        x0, y0 = a.x() + ux * t, a.y() + uy * t
        painter.drawLine(QPointF(x0, y0),
                         QPointF(x0 + (nx - ux) * k, y0 + (ny - uy) * k))
        t += step
    painter.restore()


def cota_label_anchor(ct: CotaItem) -> tuple:
    """The label's reference point in item space: the dimension line's
    midpoint, moved outside its start or end when ``text_along`` says so,
    plus the free drag (``text_dx_mm``/``text_dy_mm``) — the usual convention lets the
    text box be dragged anywhere, and the line stays put."""
    import math as _math
    (a2x, a2y), (b2x, b2y) = ct.line_points()
    mx, my = (a2x + b2x) / 2, (a2y + b2y) / 2
    along = getattr(ct, "text_along", "middle") or "middle"
    if along in ("start", "end"):
        ldx, ldy = b2x - a2x, b2y - a2y
        length = _math.hypot(ldx, ldy)
        if length > 1e-9:
            ux, uy = ldx / length, ldy / length
            extent = ct.label_extent_mm()     # the box's shadow along the line
            shift = length / 2 + extent / 2 + 1.0
            if along == "start":
                shift = -shift
            mx, my = mx + ux * shift, my + uy * shift
    return (mx + float(getattr(ct, "text_dx_mm", 0.0) or 0.0),
            my + float(getattr(ct, "text_dy_mm", 0.0) or 0.0))


def cota_label_is_automatic(ct: CotaItem) -> bool:
    """Whether the label sits where the line's middle puts it — only then
    may a centered label open the line around itself."""
    return ((getattr(ct, "text_along", "middle") or "middle") == "middle"
            and abs(float(getattr(ct, "text_dx_mm", 0.0) or 0.0)) < 1e-9
            and abs(float(getattr(ct, "text_dy_mm", 0.0) or 0.0)) < 1e-9)


def cota_aside_frame(ct: CotaItem) -> tuple:
    """Where a «beside the line» label sits: ``(ox, oy, deg, tw, th)`` —
    the label box's centre relative to the dimension line's midpoint
    (page mm), the text's rotation, and the box size. The box stands
    clear of the line by ``offset_mm`` on the line's «above» side
    (``aside``) or the other one (``aside_below``); a horizontal label on
    a vertical cota therefore lands to its left or right, whole, instead
    of straddling it (Marco, 2026-09-08: «sería bueno que la posición de
    texto en acotar también haya una opción para ponerla a un costado»)."""
    import math as _math
    deg = cota_line_deg(ct)
    horizontal = (getattr(ct, "text_align", "aligned")
                  or "aligned") == "horizontal"
    label = ct.label()
    tw = len(label) * ct.text_mm * 0.62 + 2.0
    th = ct.text_mm * 1.3 + 0.8
    d = _math.radians(deg)
    ux, uy = _math.sin(d), -_math.cos(d)          # the «above» side
    if (getattr(ct, "text_pos", "") or "") == "aside_below":
        ux, uy = -ux, -uy
    half = (tw / 2 * abs(ux) + th / 2 * abs(uy)) if horizontal else th / 2
    dist = ct.offset_mm + half
    if horizontal:
        deg = 0.0
    elif getattr(ct, "text_flip", False):
        deg += 180.0                      # same spot, read the other way
    return ux * dist, uy * dist, deg, tw, th


def cota_text_layout(ct: CotaItem) -> tuple:
    """``(pos, deg)`` a cota's label is laid out with, in the frame the
    text is drawn in: the rotation, and which side of the line (``above``
    = the frame's -y) the words go to.

    A flipped label turns half a turn to read the other way along its line
    (a vertical cota read from the right) but keeps its SIDE: in the
    turned frame the side the drafter chose is the other one, so «above»
    and «below» swap. A horizontal label has no other way to read and is
    never flipped."""
    pos = getattr(ct, "text_pos", "above") or "above"
    if (getattr(ct, "text_align", "aligned") or "aligned") == "horizontal":
        return pos, 0.0
    deg = cota_line_deg(ct)                       # ISO: head to the LEFT
    if getattr(ct, "text_flip", False):
        deg += 180.0
        pos = {"above": "below", "below": "above"}.get(pos, pos)
    return pos, deg


def snap_sep_to_cotas(origin, frame, pos, cotas, thr_mm: float,
                      exclude=None) -> tuple:
    """``(sep, dot)``: the sep the page point *pos* gives a dimension line
    measured from *origin* along ``frame = (ux, uy, nx, ny)`` (its
    direction and the normal its sep runs along) — pulled onto the line of
    a PARALLEL cota of *cotas* when it passes within *thr_mm*, so
    dimensions line up in a row without counting millimetres. ``dot`` is
    the end of the line it took (``None`` when free). Drawing a cota and
    dragging the line of one use it alike; *exclude* is the dragged one."""
    import math as _math
    ox, oy = origin
    ux, uy, nx, ny = frame
    sep = (pos[0] - ox) * nx + (pos[1] - oy) * ny
    best = None
    for ct in cotas:
        if ct is exclude or getattr(ct, "hidden", False):
            continue
        (p0x, p0y), (p1x, p1y) = ct.line_points()
        p0x, p0y = p0x + ct.x_mm, p0y + ct.y_mm
        p1x, p1y = p1x + ct.x_mm, p1y + ct.y_mm
        ln = _math.hypot(p1x - p0x, p1y - p0y)
        if ln < 1e-9:
            continue
        if abs((p1x - p0x) / ln * uy - (p1y - p0y) / ln * ux) > 0.01:
            continue                                      # not parallel
        cand = (p0x - ox) * nx + (p0y - oy) * ny
        d = abs(cand - sep)
        if best is None or d < best[0]:
            # the end of that line nearer the cursor carries the dot
            near = min(((p0x, p0y), (p1x, p1y)),
                       key=lambda p: _math.hypot(p[0] - pos[0],
                                                 p[1] - pos[1]))
            best = (d, cand, near)
    if best is not None and best[0] <= thr_mm:
        return best[1], best[2]
    return sep, None


def oblique_tick_angle(line_angle: float) -> float:
    """Direction (radians, y DOWN) of the oblique tick that ends a
    dimension line running at ``line_angle``: 45° to the line, turned
    counter-clockwise ON THE SHEET, so a horizontal cota ends in «/» as the
    technical-drawing standards draw it. Adding 45° in y-down space gave
    «\\», 135° to the line (#741). The line's sense does not matter: a
    reversed line gives the same tick."""
    import math as _math
    return line_angle - _math.pi / 4


def paint_cota_mm(painter: QPainter, ct: CotaItem) -> None:
    """Architect-style dimension: the line runs ``sep_mm`` off the measured
    points along their normal, tied back with extension
    lines; oblique ticks / arrows / bare ends; centred label of the REAL
    model distance (paper length × N).

    The standard is carried by ``text_pos``, not by a switch over it:
    ``above`` is ISO, whose dimension line is NEVER interrupted (rule 5 of
    Rafael's video, 09:00), and ``centered`` IS the German/Japanese
    rendering, which opens the line around the text (rule 18, 14:00). Only
    ISO is on the menu for now (Marco, 2026-09-20); the other values still
    paint so a drawing that already carries them keeps its look."""
    import math as _math
    from PySide6.QtGui import QBrush, QPolygonF
    a = QPointF(0, 0)
    b = QPointF(ct.dx_mm, ct.dy_mm)
    (a2x, a2y), (b2x, b2y) = ct.line_points()
    a2, b2 = QPointF(a2x, a2y), QPointF(b2x, b2y)
    color = QColor(ct.color)
    pen = QPen(color)
    pen.setWidthF(ct.stroke_mm)
    painter.setPen(pen)
    # Extension lines: small gap at the measured point, small overshoot past
    # the dimension line (the usual drafting convention). Each one
    # runs from ITS point to ITS foot, so a cota forced straight over two
    # points at different heights gets extension lines of different lengths
    # — which is the whole point of forcing it.
    for p, p2 in ((a, a2), (b, b2)):
        ex, ey = p2.x() - p.x(), p2.y() - p.y()
        ln = _math.hypot(ex, ey)
        if ln <= 0.05:                  # the point is on the line already
            continue
        ux, uy = ex / ln, ey / ln
        painter.drawLine(QPointF(p.x() + ux, p.y() + uy),
                         QPointF(p2.x() + ux * 1.2, p2.y() + uy * 1.2))
    tail = ct.text_tail()                 # rule 4: the line covers the words
    if tail is not None:
        (tx0, ty0), (tx1, ty1) = tail
        painter.drawLine(QPointF(tx0, ty0), QPointF(tx1, ty1))
    ang = _math.atan2(b2.y() - a2.y(), b2.x() - a2.x())
    label = ct.label()
    mid = QPointF((a2.x() + b2.x()) / 2, (a2.y() + b2.y()) / 2)
    text_pos = getattr(ct, "text_pos", "above") or "above"
    length = _math.hypot(ct.dx_mm, ct.dy_mm)
    if text_pos == "centered" and cota_label_is_automatic(ct):
        # The label sits ON the line, which opens around it (the
        # "centered" text position). The opening is the label box's
        # shadow ALONG the line: a horizontal label on a vertical cota
        # only covers its own height there — measuring its width opened
        # the whole line (Marco, 2026-09-08: «en 0.80 no se ve la línea
        # de acotación y en la 0.50 sí»).
        ux, uy = _math.cos(ang), _math.sin(ang)
        tw = len(label) * ct.text_mm * 0.62 + 2.0
        th = ct.text_mm * 1.3 + 0.8
        horizontal = (getattr(ct, "text_align", "aligned")
                      or "aligned") == "horizontal"
        extent = abs(tw * ux) + abs(th * uy) if horizontal else tw
        half = extent / 2 + 0.5
        if 2 * half < length - 2.0:
            painter.drawLine(a2, QPointF(mid.x() - ux * half,
                                         mid.y() - uy * half))
            painter.drawLine(QPointF(mid.x() + ux * half,
                                     mid.y() + uy * half), b2)
        else:
            painter.drawLine(a2, b2)
    else:
        painter.drawLine(a2, b2)
    if ct.ends == "arrow":
        L = max(1.8, ct.stroke_mm * 6)
        painter.save()
        painter.setBrush(QBrush(color))
        painter.setPen(Qt.NoPen)
        for pt, direction in ((a2, ang), (b2, ang + _math.pi)):
            tip = pt
            base = _math.radians(12)
            painter.drawPolygon(QPolygonF([
                tip,
                QPointF(tip.x() + L * _math.cos(direction + base),
                        tip.y() + L * _math.sin(direction + base)),
                QPointF(tip.x() + L * _math.cos(direction - base),
                        tip.y() + L * _math.sin(direction - base))]))
        painter.restore()
    elif ct.ends != "none":
        tick = 1.6
        t = oblique_tick_angle(ang)
        for pt in (a2, b2):
            painter.drawLine(
                QPointF(pt.x() - tick * _math.cos(t),
                        pt.y() - tick * _math.sin(t)),
                QPointF(pt.x() + tick * _math.cos(t),
                        pt.y() + tick * _math.sin(t)))
    painter.save()
    tcol = QColor(ct.text_color) if getattr(ct, "text_color", "") else color
    lx, ly = cota_label_anchor(ct)          # outside an end / dragged
    if text_pos in ("aside", "aside_below"):
        ox, oy, deg, _tw, th = cota_aside_frame(ct)
        painter.translate(lx + ox, ly + oy)
        painter.rotate(deg)
        rect = QRectF(-40, -th / 2, 80, th)
        align = Qt.AlignHCenter | Qt.AlignVCenter
    else:
        painter.translate(lx, ly)
        text_pos, deg = cota_text_layout(ct)
        painter.rotate(deg)
        if text_pos == "below":
            rect = text_cap_rect_mm(ct.text_mm, ct.offset_mm)
            align = Qt.AlignHCenter | Qt.AlignTop
        elif text_pos == "centered":
            rect = QRectF(-40, -ct.text_mm * 0.65, 80, ct.text_mm * 1.3)
            align = Qt.AlignHCenter | Qt.AlignVCenter
        else:
            rect = text_baseline_rect_mm(ct.text_mm, -ct.offset_mm)
            align = Qt.AlignHCenter | Qt.AlignTop
    bg = getattr(ct, "text_bg", "") or ""
    if bg and label:
        tw = len(label) * ct.text_mm * 0.62 + 2.0
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(_with_opacity(
            bg, getattr(ct, "text_bg_opacity", 1.0))))
        painter.drawRect(QRectF(-tw / 2, rect.top() - 0.4, tw,
                                rect.height() + 0.8))
        painter.restore()
    _draw_text_mm(painter, rect, label, ct.text_mm, align=align, color=tcol)
    painter.restore()


def _text_metrics(size_mm: float, bold: bool = False,
                  family: str = "Sans Serif"):
    """``(QFontMetricsF, scale)`` for the font :func:`_draw_text_mm` uses."""
    from PySide6.QtGui import QFontMetricsF
    font = QFont(family or "Sans Serif")
    font.setPixelSize(100)
    font.setBold(bold)
    return QFontMetricsF(font), size_mm / 100.0 * 0.75


def _line_count(text: str, width_mm: float, size_mm: float,
                bold: bool = False, family: str = "Sans Serif") -> int:
    """Lines *text* takes word-wrapped in ``width_mm`` (typed breaks and
    automatic ones), read off the font's bounding box."""
    if not text:
        return 0
    fm, s = _text_metrics(size_mm, bold, family)
    box = QRectF(0, 0, max(width_mm, 0.5) / s, 1e6)
    need = fm.boundingRect(box, int(Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap), text)
    return max(1, int(round(need.height() / max(fm.height(), 1e-6))))


def _laid_out_height_mm(text: str, width_mm: float, size_mm: float,
                        bold: bool = False, family: str = "Sans Serif") -> float:
    """Height :func:`_draw_text_mm` really lays *text* out in: the first
    line's ascent + descent, then the font's LINE SPACING per extra line
    (QPainter stacks lines at that pitch — measured 4.0 mm at 11 pt while
    ``QFontMetricsF.boundingRect`` summed bare line heights and came out
    short: a three-line label's last descender poked out of its
    background)."""
    n = _line_count(text, width_mm, size_mm, bold, family)
    if n == 0:
        return 0.0
    fm, s = _text_metrics(size_mm, bold, family)
    return (fm.ascent() + fm.descent() + (n - 1) * fm.lineSpacing()) * s


def text_bg_span_mm(text: str, width_mm: float, size_mm: float,
                    bold: bool = False, family: str = "Sans Serif") -> tuple:
    """``(y0, y1)`` of a background slab that hugs the LETTERS of *text*
    laid out from y = 0: a line box carries ~1 mm of air above the
    capitals at 11 pt, so a slab hugging the box read as a wide band above
    and below the words (Marco, 2026-09-14: «arriba y abajo… reducirlo
    más»). Measured against the painter: the slab starts 0.25 × the size
    above the capitals (room for accents) and ends 0.05 × the size under
    the last line's descent."""
    n = _line_count(text, width_mm, size_mm, bold, family)
    fm, s = _text_metrics(size_mm, bold, family)
    if n == 0:
        return 0.0, size_mm
    y0 = (fm.ascent() - fm.capHeight()) * s - 0.25 * size_mm
    y1 = (fm.ascent() + fm.descent() + (n - 1) * fm.lineSpacing()) * s + 0.05 * size_mm
    return y0, y1


def _label_block_h(et: EtiquetaItem) -> float:
    """The label's inked height: the wrapped lines as painted, plus a hair.
    The model's ``h_mm`` (1.4 × size per line, 6 mm floor) is a generous
    guess that left a blank band under every label's background — the
    three-line «Escultura de campesino con pedestal» sat on 4 mm of empty
    white (Marco, 2026-09-14: «ese fondo blanco… ocupa mucho espacio»)."""
    size_mm = et.size_pt * PT_TO_MM
    h = _laid_out_height_mm(expand_fields(et.text), float(et.w_mm), size_mm,
                            et.bold)
    return max(size_mm * 1.15, h)


def etiqueta_ink_w_mm(et: EtiquetaItem) -> float:
    """The width the label's text actually inks, capped at the block: the
    leader starts at the TEXT, not at the far edge of a block much wider
    than its two words (Marco, 2026-09-08: «¿por qué no me sale la línea
    hasta el texto?» — a 50 mm block around «farola ornamental»)."""
    text = expand_fields(et.text)
    size_mm = et.size_pt * PT_TO_MM
    widest = max((_text_width_mm(line, size_mm, et.bold)
                  for line in text.split("\n")), default=0.0)
    return max(2.0, min(float(et.w_mm), widest + 0.2))


def etiqueta_bg_rect_mm(et: EtiquetaItem) -> QRectF:
    """The label's background slab: the inked text plus the side pad,
    hugging the letters top and bottom — ``w_mm`` stays the WRAP width,
    not the painted one."""
    y0, y1 = text_bg_span_mm(expand_fields(et.text), float(et.w_mm),
                             et.size_pt * PT_TO_MM, et.bold)
    return QRectF(-TEXT_BG_PAD_MM, y0,
                  etiqueta_ink_w_mm(et) + 2 * TEXT_BG_PAD_MM, max(1.0, y1 - y0))


def etiqueta_leader_start(et: EtiquetaItem, spot=None) -> tuple:
    """Where a leader leaves the text: the midpoint of the text box's
    edge that faces the pointed-at spot (the first one, or ``spot`` =
    ``(ax_mm, ay_mm)`` of an extra leader)."""
    ax, ay = (et.ax_mm, et.ay_mm) if spot is None else spot
    tw, h = etiqueta_ink_w_mm(et), _label_block_h(et)
    cx, cy = tw / 2, h / 2
    if ax < 0:
        return -0.8, cy
    if ax > tw:
        return tw + 0.8, cy
    if ay < 0:
        return cx, -0.8
    return cx, h + 0.8


def paint_etiqueta_mm(painter: QPainter, et: EtiquetaItem) -> None:
    """Label with a leader: the text block at the origin, a line from the
    text's nearest edge midpoint to the pointed-at spot, arrow head there."""
    import math as _math
    from PySide6.QtGui import QBrush, QPolygonF
    text = expand_fields(et.text)
    size_mm = et.size_pt * PT_TO_MM
    h = _label_block_h(et)
    color = QColor(et.color)
    pen = QPen(color)
    pen.setWidthF(et.stroke_mm)
    pen.setCapStyle(Qt.RoundCap)
    # One leader per pointed-at spot: the first, then the extra ones (a
    # multileader — «BUZÓN» naming three manholes with one word).
    dot_r = max(0.45, et.stroke_mm * 1.8) if getattr(et, "dot", True) else 0.0
    for ax, ay in et.spots():
        sx, sy = etiqueta_leader_start(et, (ax, ay))
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(QPointF(sx, sy), QPointF(ax, ay))
        if dot_r:
            painter.save()
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(QPointF(sx, sy), dot_r, dot_r)
            painter.restore()
        if et.arrow:
            ang = _math.atan2(sy - ay, sx - ax)        # from the tip back
            L = max(1.8, et.stroke_mm * 7)
            base = _math.radians(14)
            painter.save()
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.NoPen)
            painter.drawPolygon(QPolygonF([
                QPointF(ax, ay),
                QPointF(ax + L * _math.cos(ang + base), ay + L * _math.sin(ang + base)),
                QPointF(ax + L * _math.cos(ang - base), ay + L * _math.sin(ang - base))]))
            painter.restore()
    bg = et.bg_color or ""
    if bg:
        # The background hugs the inked text (like the leader does), not
        # the 50 mm wrap box: a one-word label used to sit in a wide white
        # slab that blanked the drawing beside it (Marco, 2026-09-14,
        # «BUZÓN» on the plaza sheet).
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(_with_opacity(bg, et.bg_opacity)))
        painter.drawRect(etiqueta_bg_rect_mm(et))
        painter.restore()
    _draw_text_mm(painter, QRectF(0, 0, et.w_mm, h + size_mm), text, size_mm,
                  et.bold, align=Qt.AlignLeft | Qt.AlignTop, color=color,
                  italic=getattr(et, "italic", False),
                  underline=getattr(et, "underline", False))


def nivel_text_x_mm(nv: NivelItem) -> float:
    """Where the label starts along the level line: past the symbol."""
    s = nv.symbol_mm
    return (s / 2.0 if nv.symbol == "circle" else s / 2.0) + 0.6


def nivel_line_mm(nv: NivelItem) -> float:
    """The level line's drawn length: the set length, or longer when the
    label needs it — a bigger text (or a long prefix) must never wrap onto
    a second line and lose its top half (Marco, 2026-09-08: «cuando
    aumento el tamaño de la letra de NPT se distorsiona»)."""
    need = nivel_text_x_mm(nv) + _text_width_mm(nv.label(), nv.size_mm) + 1.0
    return max(float(nv.line_mm), need)


def nivel_bounds_mm(nv: NivelItem) -> QRectF:
    """The mark's ink box in item space (the apex at the origin)."""
    s = nv.symbol_mm
    sign = -1.0 if nv.mirror else 1.0
    text_h = nv.size_mm * 1.4
    line = nivel_line_mm(nv)
    x0 = min(-s / 2.0, sign * (line + 0.5), nv.ax_mm, 0.0)
    x1 = max(s / 2.0, sign * (line + 0.5), nv.ax_mm, 0.0)
    if nv.symbol == "circle":
        y0 = min(-s / 2.0 - text_h, nv.ay_mm)
        y1 = max(s / 2.0, nv.ay_mm)
    else:
        y0 = min(-s - text_h, nv.ay_mm)
        y1 = max(0.5, nv.ay_mm)
    return QRectF(x0 - 0.5, y0 - 0.5, x1 - x0 + 1.0, y1 - y0 + 1.0)


def paint_nivel_mm(painter: QPainter, nv: NivelItem) -> None:
    """Level mark: the symbol on its point, the level line from it and the
    value above the line («N.P.T. +0.15»); a hair-thin leader from the
    model point when the mark was slid away from it."""
    import math as _math
    from PySide6.QtGui import QBrush, QPainterPath, QPolygonF
    color = QColor(nv.color)
    pen = QPen(color)
    pen.setWidthF(nv.stroke_mm)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    s = nv.symbol_mm
    sign = -1.0 if nv.mirror else 1.0
    if _math.hypot(nv.ax_mm, nv.ay_mm) > 0.3:
        thin = QPen(color)
        thin.setWidthF(max(0.1, nv.stroke_mm * 0.5))
        painter.setPen(thin)
        painter.drawLine(QPointF(nv.ax_mm, nv.ay_mm), QPointF(0.0, 0.0))
        painter.setPen(pen)
    if nv.symbol == "circle":
        # the plan symbol: a circle with two opposite quadrants filled
        r = s / 2.0
        painter.drawEllipse(QPointF(0.0, 0.0), r, r)
        path = QPainterPath()
        for start in (0.0, 180.0):
            path.moveTo(0.0, 0.0)
            path.arcTo(QRectF(-r, -r, 2 * r, 2 * r), start, 90.0)
            path.closeSubpath()
        painter.fillPath(path, QBrush(color))
        line_y = -r
        text_x = sign * (r + 0.6)
    else:
        # the section symbol: an open triangle standing on its apex
        half = s / 2.0
        hgt = s * 0.866
        painter.drawPolygon(QPolygonF([QPointF(0.0, 0.0),
                                       QPointF(-half, -hgt),
                                       QPointF(half, -hgt)]))
        line_y = -hgt
        text_x = sign * (half + 0.6)
    line = nivel_line_mm(nv)                 # grows with the label
    painter.drawLine(QPointF(0.0, line_y), QPointF(sign * line, line_y))
    text_h = nv.size_mm * 1.4
    if nv.mirror:
        rect = QRectF(-line, line_y - text_h, line - abs(text_x), text_h)
        align = Qt.AlignRight | Qt.AlignBottom
    else:
        rect = QRectF(text_x, line_y - text_h, line - text_x, text_h)
        align = Qt.AlignLeft | Qt.AlignBottom
    _draw_text_mm(painter, rect, nv.label(), nv.size_mm, bold=False,
                  align=align, color=color)


def llamada_bounds_mm(ll: LlamadaItem) -> QRectF:
    """Box ∪ bubble, in item space (the box's top-left at the origin)."""
    r = ll.bubble_mm / 2.0
    x0 = min(0.0, ll.bx_mm - r)
    y0 = min(0.0, ll.by_mm - r)
    x1 = max(ll.w_mm, ll.bx_mm + r)
    y1 = max(ll.h_mm, ll.by_mm + r)
    return QRectF(x0 - 1.0, y0 - 1.0, x1 - x0 + 2.0, y1 - y0 + 2.0)


def _llamada_leader(ll: LlamadaItem):
    """Endpoints of the leader: the box outline's point nearest the bubble
    and the bubble edge facing it (None when the bubble sits inside)."""
    import math as _math
    cx, cy = ll.bx_mm, ll.by_mm
    if ll.shape == "circle":
        ox, oy = ll.w_mm / 2.0, ll.h_mm / 2.0
        rx, ry = ll.w_mm / 2.0, ll.h_mm / 2.0
        dx, dy = cx - ox, cy - oy
        # inside the ellipse: no leader
        if rx > 1e-9 and ry > 1e-9 and (dx / rx) ** 2 + (dy / ry) ** 2 <= 1.0:
            return None
        ang = _math.atan2(dy / max(ry, 1e-9), dx / max(rx, 1e-9))
        px, py = ox + rx * _math.cos(ang), oy + ry * _math.sin(ang)
    else:
        if 0.0 <= cx <= ll.w_mm and 0.0 <= cy <= ll.h_mm:
            return None
        px = min(max(cx, 0.0), ll.w_mm)
        py = min(max(cy, 0.0), ll.h_mm)
    dx, dy = cx - px, cy - py
    ln = _math.hypot(dx, dy)
    r = ll.bubble_mm / 2.0
    if ln <= r + 0.3:
        return None
    return (px, py, cx - dx / ln * r, cy - dy / ln * r)


def paint_llamada_mm(painter: QPainter, ll: LlamadaItem) -> None:
    """Detail callout: the dashed box or circle, the leader, the bubble
    («3» over «L-05»)."""
    color = QColor(ll.color)
    pen = QPen(color)
    pen.setWidthF(ll.stroke_mm)
    pen.setDashPattern([6.0, 3.0])
    pen.setCapStyle(Qt.FlatCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    box = QRectF(0.0, 0.0, ll.w_mm, ll.h_mm)
    if ll.shape == "circle":
        painter.drawEllipse(box)
    else:
        painter.drawRoundedRect(box, 1.5, 1.5)
    leader = _llamada_leader(ll)
    solid = QPen(color)
    solid.setWidthF(ll.stroke_mm)
    painter.setPen(solid)
    if leader is not None:
        painter.drawLine(QPointF(leader[0], leader[1]),
                         QPointF(leader[2], leader[3]))
    from core.composition import expand_fields
    number = expand_fields(ll.number or "", ll.frame_uid or "")
    sheet = expand_fields(ll.sheet or "", ll.frame_uid or "")
    _paint_title_bubble(painter, ll.bx_mm, ll.by_mm, ll.bubble_mm,
                        number, sheet, color)


def paint_cota_angular_mm(painter: QPainter, ca: CotaAngularItem) -> None:
    """Angular dimension: two rays from the vertex to the measured points
    (extended to the arc when shorter), the arc at ``radius_mm`` with
    arrows / ticks, and the angle label outside its middle."""
    import math as _math
    from PySide6.QtGui import QBrush, QPainterPath, QPolygonF
    color = QColor(ca.color)
    pen = QPen(color)
    pen.setWidthF(ca.stroke_mm)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    a0, sweep = ca.angles()
    R = max(ca.radius_mm, 1.0)
    for px, py in ((ca.ax_mm, ca.ay_mm), (ca.bx_mm, ca.by_mm)):
        length = _math.hypot(px, py)
        if length < 1e-9:
            continue
        reach = max(length, R + 1.2)
        painter.drawLine(QPointF(0, 0), QPointF(px / length * reach,
                                                py / length * reach))
    rect = QRectF(-R, -R, 2 * R, 2 * R)
    path = QPainterPath()
    path.arcMoveTo(rect, -_math.degrees(a0))
    path.arcTo(rect, -_math.degrees(a0), -_math.degrees(sweep))
    painter.drawPath(path)
    a1 = a0 + sweep
    sgn = 1.0 if sweep >= 0 else -1.0
    ends = [(a0, sgn), (a1, -sgn)]           # (angle, direction into the arc)
    if ca.ends == "arrow":
        L = max(1.8, ca.stroke_mm * 6)
        painter.save()
        painter.setBrush(QBrush(color))
        painter.setPen(Qt.NoPen)
        for ang, d in ends:
            tip = QPointF(R * _math.cos(ang), R * _math.sin(ang))
            heading = _math.atan2(d * _math.cos(ang), -d * _math.sin(ang))
            base = _math.radians(12)
            painter.drawPolygon(QPolygonF([
                tip,
                QPointF(tip.x() + L * _math.cos(heading + base),
                        tip.y() + L * _math.sin(heading + base)),
                QPointF(tip.x() + L * _math.cos(heading - base),
                        tip.y() + L * _math.sin(heading - base))]))
        painter.restore()
    elif ca.ends != "none":
        tick = 1.6
        for ang, _d in ends:
            cx, cy = R * _math.cos(ang), R * _math.sin(ang)
            # the arc's tangent is ang + 90°: same «/» as a straight cota
            t = oblique_tick_angle(ang + _math.pi / 2)
            painter.drawLine(QPointF(cx - tick * _math.cos(t),
                                     cy - tick * _math.sin(t)),
                             QPointF(cx + tick * _math.cos(t),
                                     cy + tick * _math.sin(t)))
    am = a0 + sweep / 2.0
    d = R + ca.offset_mm + ca.text_mm * 0.75
    lx, ly = d * _math.cos(am), d * _math.sin(am)
    tcol = QColor(ca.text_color) if ca.text_color else color
    label = ca.label()
    bg = getattr(ca, "text_bg", "") or ""
    if bg and label:
        tw = len(label) * ca.text_mm * 0.62 + 2.0
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(_with_opacity(
            bg, getattr(ca, "text_bg_opacity", 1.0))))
        painter.drawRect(QRectF(lx - tw / 2, ly - ca.text_mm * 0.75, tw,
                                ca.text_mm * 1.5))
        painter.restore()
    _draw_text_mm(painter, QRectF(lx - 20, ly - ca.text_mm * 0.65, 40,
                                  ca.text_mm * 1.3),
                  label, ca.text_mm,
                  align=Qt.AlignHCenter | Qt.AlignVCenter, color=tcol)


def paint_cota_radial_mm(painter: QPainter, cr) -> None:
    """Radius / diameter dimension, to Rafael's reference sheet.

    The line always reaches the centre (rules 8, 12, 15). It fits → the
    words ride above its middle and the arrows point outward at the arc
    (rule 9). It does not → the line is prolonged past the arc, the words
    sit on that prolongation and the arrows point back AT the centre
    (rules 10, 14). The text never reads upside down, whatever quadrant it
    is in, because it turns by :func:`readable_deg` (rule 13)."""
    import math as _math
    from PySide6.QtGui import QBrush, QPolygonF
    color = QColor(cr.color)
    pen = QPen(color)
    pen.setWidthF(cr.stroke_mm)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    (ax, ay), (bx, by) = cr.line_points()
    tx, ty = cr.tail_end()
    out = cr.outside()
    painter.drawLine(QPointF(ax, ay), QPointF(bx, by))
    if out:                                   # «la línea se prolonga»
        painter.drawLine(QPointF(bx, by), QPointF(tx, ty))
    if cr.centre_mark:                        # the centre it measures from
        m = max(1.0, cr.text_mm * 0.45)
        painter.drawLine(QPointF(-m, 0.0), QPointF(m, 0.0))
        painter.drawLine(QPointF(0.0, -m), QPointF(0.0, m))
    ux, uy = cr.heading()
    # (tip, heading) per arrow: outward at the arc when the words are
    # inside, back toward the centre when they are out.
    tips = [((bx, by), (-ux, -uy) if out else (ux, uy))]
    if cr.kind == "diameter":
        tips.append(((ax, ay), (ux, uy) if out else (-ux, -uy)))
    if cr.ends == "arrow":
        L = max(1.8, cr.stroke_mm * 6)
        base = _math.radians(12)
        painter.save()
        painter.setBrush(QBrush(color))
        painter.setPen(Qt.NoPen)
        for (px, py), (hx, hy) in tips:
            head = _math.atan2(hy, hx) + _math.pi   # the wings trail behind
            tip = QPointF(px, py)
            painter.drawPolygon(QPolygonF([
                tip,
                QPointF(tip.x() + L * _math.cos(head + base),
                        tip.y() + L * _math.sin(head + base)),
                QPointF(tip.x() + L * _math.cos(head - base),
                        tip.y() + L * _math.sin(head - base))]))
        painter.restore()
    elif cr.ends != "none":
        t = 1.6
        ang = oblique_tick_angle(_math.atan2(uy, ux))
        for (px, py), _h in tips:
            painter.drawLine(
                QPointF(px - t * _math.cos(ang), py - t * _math.sin(ang)),
                QPointF(px + t * _math.cos(ang), py + t * _math.sin(ang)))
    lx, ly = cr.text_anchor()
    label = cr.label()
    tcol = QColor(cr.text_color) if cr.text_color else color
    painter.save()
    painter.translate(lx, ly)
    painter.rotate(readable_deg(ux, uy))       # rule 13, for free
    rect = text_baseline_rect_mm(cr.text_mm, -cr.offset_mm)
    bg = getattr(cr, "text_bg", "") or ""
    if bg and label:
        tw = cr.label_width_mm()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(_with_opacity(
            bg, getattr(cr, "text_bg_opacity", 1.0))))
        painter.drawRect(QRectF(-tw / 2, rect.top() - 0.4, tw,
                                rect.height() + 0.8))
    _draw_text_mm(painter, rect, label, cr.text_mm,
                  align=Qt.AlignHCenter | Qt.AlignTop, color=tcol)
    painter.restore()


#: Margin of a text / label background around the inked words. 1 mm read
#: as a wide slab around a one-word label at plan scale (Marco, 2026-09-14:
#: «sigue viéndose ancho»); 0.5 mm is a hair of paper, enough to lift the
#: words off the drawing.
TEXT_BG_PAD_MM = 0.5


def _with_opacity(color: str, opacity) -> QColor:
    c = QColor(color)
    try:
        c.setAlphaF(max(0.0, min(1.0, float(opacity))))
    except (TypeError, ValueError):
        pass
    return c


def paint_sheet_border_mm(painter: QPainter, comp) -> None:
    """The sheet's border on the margin rectangle: width, colour, rounded
    corners and line type (single / double / dashed)."""
    if not getattr(comp, "border", False):
        return
    pw, ph = comp.page_size_mm()
    m = comp.margin_mm
    r = QRectF(m, m, pw - 2 * m, ph - 2 * m)
    width = max(0.1, float(comp.border_mm))
    radius = max(0.0, float(comp.border_radius_mm))
    pen = QPen(QColor(comp.border_color), width)
    if comp.border_style == "dashed":
        pen.setStyle(Qt.DashLine)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.save()
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    def rect_path(rr):
        if radius > 0.01:
            painter.drawRoundedRect(rr, radius, radius)
        else:
            painter.drawRect(rr)
    rect_path(r)
    if comp.border_style == "double":
        inset = width * 2.0 + 1.5
        pen2 = QPen(QColor(comp.border_color), max(0.1, width * 0.5))
        pen2.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen2)
        rect_path(r.adjusted(inset, inset, -inset, -inset))
    painter.restore()


#: Qt's own page ids for the named papers, so a printer driver sees «Letter»
#: or «Arch D» and not an anonymous size.
_QT_PAGE_IDS = {"ANSI A": "Letter", "ANSI B": "Tabloid", "ANSI C": "AnsiC",
                "ANSI D": "AnsiD", "ANSI E": "AnsiE", "ARCH A": "ArchA",
                "ARCH B": "ArchB", "ARCH C": "ArchC", "ARCH D": "ArchD",
                "ARCH E": "ArchE"}


def sheet_page_size(comp) -> QPageSize:
    """The QPageSize (portrait) a sheet prints and exports on: Qt's named
    page for ISO, ANSI and ARCH, an exact millimetre size otherwise."""
    qt_id = getattr(QPageSize, _QT_PAGE_IDS.get(comp.paper, comp.paper), None)
    if comp.paper in PAPER_SIZES_MM and isinstance(qt_id, QPageSize.PageSizeId):
        return QPageSize(qt_id)
    w, h = comp.paper_size_mm()
    return QPageSize(QSizeF(w, h), QPageSize.Millimeter, "",
                     QPageSize.ExactMatch)


@functools.lru_cache(maxsize=512)
def _wrapped_text_h_mm(text: str, width_mm: float, size_mm: float,
                       bold: bool, family: str) -> float:
    return _laid_out_height_mm(text, width_mm, size_mm, bold, family)


def text_box_h_mm(item: TextoItem) -> float:
    """Height of a text block on the sheet: every line its words wrap to
    in its width, or the height its corner was dragged to if taller. The
    old count saw only typed line breaks, so a paragraph typed on one line
    showed its first two lines and lost the rest (#1770)."""
    size_mm = item.size_pt * PT_TO_MM
    text = expand_fields(item.text, getattr(item, "frame_uid", "") or "")
    lines = item.text.count("\n") + 1
    auto = max(6.0, size_mm * 1.4 * lines)
    if text:
        auto = max(auto, _wrapped_text_h_mm(
            text, round(float(item.w_mm), 3), round(size_mm, 4),
            bool(item.bold), getattr(item, "family", "") or "Sans Serif")
            + 0.2 * size_mm)
    return max(auto, float(getattr(item, "h_mm", 0.0) or 0.0))


def paint_text_mm(painter: QPainter, item: TextoItem) -> None:
    size_mm = item.size_pt * PT_TO_MM
    text = expand_fields(item.text, getattr(item, "frame_uid", "") or "")
    box_h = text_box_h_mm(item)
    bg = getattr(item, "bg_color", "") or ""
    if bg:
        # The fill is as tall as the wrapped words really are (auto-wrapped
        # lines included — the old line count saw only typed newlines, so
        # a wrapped block's fill fell short while a one-liner's sat on a
        # blank band; Marco, 2026-09-14).
        y0, y1 = text_bg_span_mm(text, float(item.w_mm), size_mm, item.bold,
                                 getattr(item, "family", "") or "Sans Serif")
        if float(getattr(item, "h_mm", 0.0) or 0.0) > 0.0:
            y1 = max(y1, box_h)          # a box dragged taller is filled
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(_with_opacity(
            bg, getattr(item, "bg_opacity", 1.0))))
        painter.drawRect(QRectF(-TEXT_BG_PAD_MM, y0,
                                item.w_mm + 2 * TEXT_BG_PAD_MM,
                                max(1.0, y1 - y0)))
        painter.restore()
    rect = QRectF(0, 0, item.w_mm,
                  max(box_h, size_mm * 1.35 * (text.count("\n") + 3)))
    align = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter,
             "right": Qt.AlignRight}.get(item.align, Qt.AlignLeft)
    _draw_text_mm(painter, rect, text, size_mm, item.bold,
                  align=align | Qt.AlignTop, color=QColor(item.color),
                  italic=item.italic, family=item.family,
                  underline=getattr(item, "underline", False))


#: Composited images (shape, feather, opacity, fit applied), keyed by the
#: source's cacheKey and the presentation fields — a drag repaints the
#: canvas many times a second, and the mask is NumPy work per pixel.
_IMG_COMPOSITE_CACHE: dict = {}
_IMG_COMPOSITE_MAX = 24
_IMG_COMPOSITE_PX = 2048           # longest side of a composite


def _shape_alpha(W: int, H: int, shape: str, radius_px: float,
                 feather_px: float):
    """Per-pixel alpha (H, W) of the cut-out: 1 inside, 0 outside, with a
    smooth fade ``feather_px`` wide inward from the outline (or a 1 px
    anti-aliased edge when there is no feather)."""
    import numpy as np
    ys, xs = np.mgrid[0:H, 0:W].astype(np.float64)
    xs += 0.5
    ys += 0.5
    if shape == "ellipse":
        a, b = W / 2.0, H / 2.0
        dx, dy = xs - a, ys - b
        nd = np.sqrt((dx / a) ** 2 + (dy / b) ** 2)      # 1 on the outline
        ang = np.arctan2(dy, dx)
        r_dir = 1.0 / np.sqrt((np.cos(ang) / a) ** 2 + (np.sin(ang) / b) ** 2)
        dist = (1.0 - nd) * r_dir                          # px inside (+)
    else:
        r = max(0.0, min(radius_px if shape == "rounded" else 0.0,
                         W / 2.0, H / 2.0))
        qx = np.abs(xs - W / 2.0) - (W / 2.0 - r)
        qy = np.abs(ys - H / 2.0) - (H / 2.0 - r)
        outside = np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2)
        inside = np.minimum(np.maximum(qx, qy), 0.0)
        dist = -(outside + inside - r)
    if feather_px <= 0.5:
        return np.clip(dist + 0.5, 0.0, 1.0)
    t = np.clip(dist / feather_px, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)                          # smoothstep


def composited_image(image: QImage, item: ImagenItem) -> QImage:
    """*image* as the sheet shows it: cropped or letterboxed per ``fit`` to
    the box's aspect, cut to ``shape`` with a ``feather_mm`` fade, at
    ``opacity``. Plain rect / no feather / opaque = the image itself."""
    shape = getattr(item, "shape", "rect") or "rect"
    feather = float(getattr(item, "feather_mm", 0.0) or 0.0)
    opacity = float(getattr(item, "opacity", 1.0))
    fit = getattr(item, "fit", "stretch") or "stretch"
    plain = (shape == "rect" and feather <= 0.0 and opacity >= 1.0
             and fit == "stretch")
    if plain or image is None or image.isNull() or item.w_mm <= 0 \
            or item.h_mm <= 0:
        return image
    key = (image.cacheKey(), shape, round(float(item.radius_mm), 3),
           round(feather, 3), fit, round(opacity, 3),
           round(item.w_mm / item.h_mm, 4), round(item.w_mm, 2))
    hit = _IMG_COMPOSITE_CACHE.get(key)
    if hit is not None:
        return hit
    import numpy as np
    aspect = item.w_mm / item.h_mm
    sw, sh = float(image.width()), float(image.height())
    src = QRectF(0.0, 0.0, sw, sh)
    if fit == "cover":
        if sw / sh > aspect:
            cw = sh * aspect
            src = QRectF((sw - cw) / 2.0, 0.0, cw, sh)
        else:
            ch = sw / aspect
            src = QRectF(0.0, (sh - ch) / 2.0, sw, ch)
        W, H = src.width(), src.height()
    elif fit == "contain":
        W, H = (sw, sw / aspect) if sw / sh > aspect else (sh * aspect, sh)
    else:
        W, H = sw, sw / aspect
    m = min(1.0, _IMG_COMPOSITE_PX / max(W, H, 1.0))
    W, H = max(1, int(round(W * m))), max(1, int(round(H * m)))
    out = QImage(W, H, QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    if fit == "contain":
        k = min(W / sw, H / sh)
        dw, dh = sw * k, sh * k
        dest = QRectF((W - dw) / 2.0, (H - dh) / 2.0, dw, dh)
    else:
        dest = QRectF(0.0, 0.0, float(W), float(H))
    p.drawImage(dest, image, src)
    p.end()
    px_per_mm = W / item.w_mm
    alpha = _shape_alpha(W, H, shape,
                         float(item.radius_mm) * px_per_mm,
                         feather * px_per_mm) * max(0.0, min(1.0, opacity))
    buf = np.frombuffer(out.bits(), np.uint8).reshape(H, W, 4)
    buf[:, :, 3] = np.clip(buf[:, :, 3].astype(np.float64) * alpha, 0,
                           255).astype(np.uint8)
    if len(_IMG_COMPOSITE_CACHE) >= _IMG_COMPOSITE_MAX:
        _IMG_COMPOSITE_CACHE.pop(next(iter(_IMG_COMPOSITE_CACHE)))
    _IMG_COMPOSITE_CACHE[key] = out
    return out


def image_outline_path(item: ImagenItem):
    """The cut-out's outline in item mm — the border, the selection."""
    from PySide6.QtGui import QPainterPath
    shape = getattr(item, "shape", "rect") or "rect"
    r = QRectF(0, 0, item.w_mm, item.h_mm)
    path = QPainterPath()
    if shape == "ellipse":
        path.addEllipse(r)
    elif shape == "rounded":
        rad = max(0.0, min(float(getattr(item, "radius_mm", 0.0) or 0.0),
                           item.w_mm / 2.0, item.h_mm / 2.0))
        path.addRoundedRect(r, rad, rad)
    else:
        path.addRect(r)
    return path


def paint_image_mm(painter: QPainter, item: ImagenItem,
                   image: Optional[QImage]) -> None:
    r = QRectF(0, 0, item.w_mm, item.h_mm)
    if image is not None and not image.isNull():
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(r, composited_image(image, item))
        painter.restore()
        if getattr(item, "border", False):
            pen = QPen(QColor(getattr(item, "border_color", "#282e36")))
            pen.setWidthF(max(0.1, float(getattr(item, "border_mm", 0.3))))
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(image_outline_path(item))
    else:
        painter.fillRect(r, QColor(240, 240, 242))
        pen = QPen(QColor(170, 176, 184))
        pen.setWidthF(0.25)
        painter.setPen(pen)
        painter.drawRect(r)
        painter.drawLine(r.topLeft(), r.bottomRight())
        painter.drawLine(r.topRight(), r.bottomLeft())


def _outline_path(w: float, h: float, corner: str, r: float):
    """The title block's outline: square, rounded or chamfered corners."""
    from PySide6.QtGui import QPainterPath
    r = max(0.0, min(float(r or 0.0), w / 2.0, h / 2.0))
    path = QPainterPath()
    if corner == "rounded" and r > 0:
        path.addRoundedRect(QRectF(0, 0, w, h), r, r)
    elif corner == "chamfer" and r > 0:
        pts = [(r, 0), (w - r, 0), (w, r), (w, h - r), (w - r, h), (r, h),
               (0, h - r), (0, r)]
        path.moveTo(QPointF(*pts[0]))
        for p in pts[1:]:
            path.lineTo(QPointF(*p))
        path.closeSubpath()
    else:
        path.addRect(QRectF(0, 0, w, h))
    return path


def cajetin_outline(c: Cajetin):
    return _outline_path(c.w_mm, c.h_mm, getattr(c, "corner", "square"),
                         getattr(c, "radius_mm", 0.0))


def paint_cajetin_mm(painter: QPainter, c: Cajetin) -> None:
    """The title block in its design: the outline shape (square / rounded /
    chamfered, optionally doubled), then the rows as a labelled grid, a
    header band over a grid, or a line-free minimal layout."""
    import math as _math
    w, h = c.w_mm, c.h_mm
    outline = cajetin_outline(c)
    corner = getattr(c, "corner", "square") or "square"
    layout = getattr(c, "layout", "grid") or "grid"
    fill = getattr(c, "fill_color", "") or ""
    line_color = QColor(getattr(c, "line_color", "") or "#1e242c")
    label_color = QColor(getattr(c, "label_color", "") or "#5a626c")
    text_color = QColor(getattr(c, "text_color", "") or "#1e242c")
    heavy = QPen(line_color)
    heavy.setWidthF(c.border_mm)
    light = QPen(line_color)
    light.setWidthF(c.line_mm)
    campos = c.campos or c.default_rows()
    # Dynamic fields in the values; an empty scale row (in whichever
    # language it is labelled) reads the sheet's main frame by itself —
    # the title block that never lies about scale.
    scale_labels = Cajetin.field_labels("escala")
    expanded = []
    for label, value in campos:
        v = expand_fields(str(value or ""))
        if not v and str(label).strip().upper() in scale_labels:
            v = expand_fields("{escala}")
        expanded.append([label, v])
    campos = expanded

    painter.save()
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(255, 255, 255)))
    painter.drawPath(outline)
    painter.setClipPath(outline)          # fills and lines stay in shape

    band, rest = (None, campos)
    if layout == "banded" and len(campos) > 1:
        band, rest = campos[0], campos[1:]
    band_h = 0.0
    if band is not None:
        band_h = h * 1.5 / (len(rest) + 1.5)
        if fill:
            painter.fillRect(QRectF(0, 0, w, band_h), QColor(fill))
        painter.setPen(light)
        painter.drawLine(QPointF(0, band_h), QPointF(w, band_h))
        lrect = QRectF(1.5, 0.4, w - 3.0, band_h * 0.32)
        _draw_text_mm(painter, lrect, str(band[0]), max(1.4, band_h * 0.2),
                      bold=True, align=Qt.AlignLeft | Qt.AlignTop,
                      color=label_color)
        vrect = QRectF(1.5, band_h * 0.3, w - 3.0, band_h * 0.68)
        vsize = _fit_text_size_mm(str(band[1]), vrect, band_h * 0.4,
                                  bold=True)
        _draw_text_mm(painter, vrect, str(band[1]), vsize, bold=True,
                      align=Qt.AlignHCenter | Qt.AlignVCenter,
                      color=text_color)
    y_top = band_h
    body_h = h - band_h
    cols = max(1, min(int(c.columns), max(1, len(rest))))
    per = max(1, _math.ceil(len(rest) / cols))
    col_w = w / cols
    label_mm = float(getattr(c, "label_mm", 0.0) or 0.0)
    label_w = (min(col_w * 0.6, label_mm) if label_mm > 0
               else min(28.0, col_w * 0.3))
    # Rows share the block's height, except where a value needs more of it
    # (see cajetin_row_heights): the row grows and the type stays readable.
    row_hs = cajetin_row_heights(rest, cols, per, body_h, col_w, label_w,
                                 layout)
    # The nominal type size of the block: what an EQUAL row would use. Every
    # value aims for it, so a grown row does not come out bigger than its
    # neighbours either — the whole point is one size across the block.
    base_h = body_h / per
    for k in range(cols):
        x0 = k * col_w
        chunk = rest[k * per:(k + 1) * per]
        if layout == "minimal":
            # no lines at all: a small label over its value, per cell
            y = y_top
            for j, (label, value) in enumerate(chunk):
                row_h = row_hs[j]
                lrect = QRectF(x0 + 1.5, y + 0.4, col_w - 3.0, row_h * 0.36)
                _draw_text_mm(painter, lrect, str(label),
                              max(1.4, base_h * 0.24), bold=True,
                              align=Qt.AlignLeft | Qt.AlignTop,
                              color=label_color)
                vrect = QRectF(x0 + 1.5, y + row_h * 0.36, col_w - 3.0,
                               row_h * 0.62)
                vsize = _fit_text_size_mm(str(value), vrect, base_h * 0.42)
                _draw_text_mm(painter, vrect, str(value), vsize,
                              align=Qt.AlignLeft | Qt.AlignVCenter,
                              color=text_color)
                y += row_h
            continue
        if fill:
            painter.fillRect(QRectF(x0, y_top, label_w, body_h), QColor(fill))
        painter.setPen(light)
        if k:
            painter.drawLine(QPointF(x0, y_top), QPointF(x0, h))
        painter.drawLine(QPointF(x0 + label_w, y_top),
                         QPointF(x0 + label_w, h))
        y = y_top
        for j, (label, value) in enumerate(chunk):
            row_h = row_hs[j]
            if j:
                painter.drawLine(QPointF(x0, y), QPointF(x0 + col_w, y))
            # Long content wraps to more lines inside its cell and only
            # shrinks when even wrapped — and even in the taller row it
            # earned — it does not fit.
            lrect = QRectF(x0 + 1.2, y + 0.5, label_w - 2, row_h - 1.0)
            lsize = _fit_text_size_mm(str(label), lrect, base_h * 0.38,
                                      bold=True)
            _draw_text_mm(painter, lrect, str(label), lsize, bold=True,
                          align=Qt.AlignLeft | Qt.AlignVCenter,
                          color=label_color)
            vrect = QRectF(x0 + label_w + 1.5, y + 0.5,
                           col_w - label_w - 3, row_h - 1.0)
            vsize = _fit_text_size_mm(str(value), vrect, base_h * 0.52)
            _draw_text_mm(painter, vrect, str(value), vsize,
                          align=Qt.AlignLeft | Qt.AlignVCenter,
                          color=text_color)
            y += row_h
    painter.restore()
    painter.setPen(heavy)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(outline)
    if getattr(c, "double_border", False):
        inset = 1.2
        inner = _outline_path(w - 2 * inset, h - 2 * inset, corner,
                              float(getattr(c, "radius_mm", 0.0) or 0.0) - inset)
        painter.save()
        painter.translate(inset, inset)
        painter.setPen(light)
        painter.drawPath(inner)
        painter.restore()


# ── Canvas items ────────────────────────────────────────────────────────────

class _RefillComboBox(QComboBox):
    """A combo that refills its entries (``refill``) just before its list
    opens, so it offers what exists now, not what existed when the panel
    was built (#1283: styles saved while the composer is open)."""

    def __init__(self, refill, parent=None) -> None:
        super().__init__(parent)
        self._refill = refill

    def showPopup(self) -> None:
        self._refill()
        super().showPopup()


class InlineTextEditor(QGraphicsTextItem):
    """Edit a text block or a label IN PLACE on the sheet: the same
    font at the same paper size, over the item; focus-out or Ctrl+Enter
    commits (one undo step), Esc cancels."""

    def __init__(self, composer, item) -> None:
        super().__init__()
        self.composer = composer
        self.item = item
        m = item.model
        self._original = m.text
        size_mm = float(m.size_pt) * PT_TO_MM
        font = QFont(getattr(m, "family", "") or "Sans Serif")
        font.setPixelSize(100)                # like _draw_text_mm…
        font.setBold(bool(getattr(m, "bold", False)))
        font.setItalic(bool(getattr(m, "italic", False)))
        font.setUnderline(bool(getattr(m, "underline", False)))
        self.setFont(font)
        self.setDefaultTextColor(QColor(getattr(m, "color", "#1e242c")))
        s = size_mm / 100.0 * 0.75            # …scaled like _draw_text_mm
        self.setScale(s)
        # No document margin: QGraphicsTextItem pads its text by 4 units,
        # which shifted the editor's words ~1.5 mm off the painted ones
        # AND narrowed the wrap width, so a two-word label wrapped
        # differently in the editor than on the sheet — the «distorted»
        # doubled text Marco saw on double-click (2026-09-14).
        self.document().setDocumentMargin(0.0)
        self.setTextWidth(max(10.0, float(m.w_mm)) / s)
        self.setPlainText(m.text)
        self.setPos(item.pos())
        self.setZValue(2e6)
        self.setTextInteractionFlags(Qt.TextEditorInteraction)
        self._done = False

    def paint(self, painter, option, widget=None) -> None:
        # an opaque white card under the words so the item beneath never
        # bleeds through (a translucent card ghosted the painted text)
        pad = TEXT_BG_PAD_MM / max(self.scale(), 1e-6)   # item units
        painter.save()
        painter.setPen(QPen(QColor(58, 110, 165), 0.0))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        painter.drawRect(self.boundingRect().adjusted(-pad, -pad, pad, pad))
        painter.restore()
        super().paint(painter, option, widget)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.finish(commit=False)
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and (
                event.modifiers() & Qt.ControlModifier):
            self.finish(commit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.finish(commit=True)

    def finish(self, commit: bool) -> None:
        if self._done:
            return
        self._done = True
        text = self.toPlainText().rstrip("\n")
        self.composer.end_inline_edit(self, text if commit else None)


class GuideItem(QGraphicsLineItem):
    """A QGIS guide: a dashed line across the page at one x (``axis``
    ``"v"``) or one y (``"h"``), dragged off a ruler. It slides along its
    own axis only; dropping it back on the ruler removes it, Delete too.
    Items snap to it while dragging or resizing. Never printed."""

    def __init__(self, composer, axis: str, mm: float, page_w: float,
                 page_h: float, preview: bool = False) -> None:
        super().__init__()
        self.composer = composer
        self.axis = axis
        self.mm = float(mm)
        self.preview = preview
        if axis == "v":
            self.setLine(0.0, -20.0, 0.0, page_h + 20.0)
        else:
            self.setLine(-20.0, 0.0, page_w + 20.0, 0.0)
        pen = QPen(QColor(0, 150, 200, 200), 0.0, Qt.DashLine)   # cosmetic
        pen.setDashPattern([6.0, 4.0])
        self.setPen(pen)
        self.setZValue(99999)
        if not preview:
            self.setFlag(QGraphicsItem.ItemIsMovable, True)
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
            self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
            self.setAcceptHoverEvents(True)
            self.setCursor(Qt.SizeHorCursor if axis == "v"
                           else Qt.SizeVerCursor)
        self.setPos(self.mm if axis == "v" else 0.0,
                    self.mm if axis == "h" else 0.0)

    def shape(self):
        """A grip a couple of mm wide — a hairline is impossible to catch."""
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        path = QPainterPath()
        path.moveTo(self.line().p1())
        path.lineTo(self.line().p2())
        stroker = QPainterPathStroker()
        stroker.setWidth(2.5)
        return stroker.createStroke(path)

    def boundingRect(self) -> QRectF:
        return self.shape().controlPointRect()

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange:
            # along its own axis only
            return (QPointF(value.x(), 0.0) if self.axis == "v"
                    else QPointF(0.0, value.y()))
        return super().itemChange(change, value)

    def mousePressEvent(self, event) -> None:
        self._press_mm = self.mm
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        new_mm = self.pos().x() if self.axis == "v" else self.pos().y()
        view = self.scene().views()[0] if self.scene() and self.scene().views() else None
        on_ruler = False
        if view is not None:
            vp = view.viewport()
            on_ruler = not vp.rect().contains(
                vp.mapFromGlobal(event.screenPos()))
        if on_ruler:
            self.composer.remove_guide(self.axis, self._press_mm)
        elif abs(new_mm - self._press_mm) > 1e-9:
            self.composer.move_guide(self.axis, self._press_mm, new_mm)


class RulerWidget(_QWidget):
    """QGIS's ruler: millimetres along the top (``horizontal``) or the
    left of the canvas, following the view's zoom and pan, with the
    cursor's position marked. Press and drag off it to pull a new guide
    onto the page; right-click to clear the guides."""

    THICK = 22

    def __init__(self, composer, view, horizontal: bool, parent=None) -> None:
        super().__init__(parent)
        self.composer = composer
        self.view = view
        self.horizontal = horizontal
        self._cursor_mm = None
        self._drag_preview = None
        self.setMouseTracking(False)
        self.setToolTip(tr(
            "Millimetres of paper. Drag off the ruler to pull a guide onto "
            "the page; items snap to guides. Drag a guide back here (or "
            "press Delete) to remove it."))
        if horizontal:
            self.setFixedHeight(self.THICK)
        else:
            self.setFixedWidth(self.THICK)

    def _alive(self) -> bool:
        """The view can be half-destroyed when the window closes and the
        layout repaints the rulers one last time — never touch it then."""
        from shiboken6 import isValid
        return isValid(self) and isValid(self.view) and isValid(self.view.viewport())

    # ---- geometry -------------------------------------------------------------
    def _offset_px(self) -> float:
        """Where the view's viewport starts along this ruler, in ruler px."""
        vp = self.view.viewport()
        g = vp.mapToGlobal(QPoint(0, 0))
        here = self.mapFromGlobal(g)
        return float(here.x() if self.horizontal else here.y())

    def mm_to_px(self, mm: float) -> float:
        origin = self.view.mapFromScene(QPointF(0.0, 0.0))
        s = self.view.transform().m11()
        base = origin.x() if self.horizontal else origin.y()
        return self._offset_px() + base + mm * s

    def px_to_mm(self, px: float) -> float:
        origin = self.view.mapFromScene(QPointF(0.0, 0.0))
        s = max(self.view.transform().m11(), 1e-9)
        base = origin.x() if self.horizontal else origin.y()
        return (px - self._offset_px() - base) / s

    def set_cursor_mm(self, mm) -> None:
        self._cursor_mm = mm
        self.update()

    # ---- painting -------------------------------------------------------------
    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QFontMetrics
        if not self._alive():
            return
        p = QPainter(self)
        # The theme's own colours: dark rulers on the dark theme (Marco,
        # 2026-09-08: «no combina blanco con el tema oscuro»).
        from PySide6.QtGui import QPalette
        pal = self.palette()
        bg = pal.color(QPalette.Window)
        ink = pal.color(QPalette.WindowText)
        ink.setAlphaF(0.75)
        p.fillRect(self.rect(), bg)
        p.setPen(QPen(ink, 1.0))
        s = max(self.view.transform().m11(), 1e-9)
        step = next((L for L in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)
                     if L * s >= 42.0), 1000)
        minor = step / 5.0 if step >= 5 else step
        font = QFont()
        font.setPointSize(7)
        p.setFont(font)
        fm = QFontMetrics(font)
        length = self.width() if self.horizontal else self.height()
        lo = self.px_to_mm(0.0)
        hi = self.px_to_mm(float(length))
        import math as _math
        k0 = int(_math.floor(min(lo, hi) / minor)) - 1
        k1 = int(_math.ceil(max(lo, hi) / minor)) + 1
        T = self.THICK
        for k in range(k0, k1 + 1):
            mm = k * minor
            px = self.mm_to_px(mm)
            major = abs(mm / step - round(mm / step)) < 1e-6
            tick = T * (0.55 if major else 0.25)
            if self.horizontal:
                p.drawLine(QPointF(px, T), QPointF(px, T - tick))
                if major:
                    p.drawText(QPointF(px + 2, T - tick - 1), f"{mm:g}")
            else:
                p.drawLine(QPointF(T, px), QPointF(T - tick, px))
                if major:
                    p.save()
                    p.translate(T - tick - 2, px - 2)
                    p.rotate(-90)
                    p.drawText(QPointF(0, 0), f"{mm:g}")
                    p.restore()
        if self._cursor_mm is not None:
            px = self.mm_to_px(self._cursor_mm)
            p.setPen(QPen(QColor(0, 150, 200), 1.0))
            if self.horizontal:
                p.drawLine(QPointF(px, 0), QPointF(px, T))
            else:
                p.drawLine(QPointF(0, px), QPointF(T, px))
        edge = pal.color(QPalette.Mid)
        p.setPen(QPen(edge, 1.0))
        if self.horizontal:
            p.drawLine(QPointF(0, T - 0.5), QPointF(self.width(), T - 0.5))
        else:
            p.drawLine(QPointF(T - 0.5, 0), QPointF(T - 0.5, self.height()))
        p.end()

    # ---- pulling a guide off the ruler ---------------------------------------
    def _mm_at_global(self, gpos) -> float:
        vp = self.view.viewport()
        local = vp.mapFromGlobal(gpos)
        scene = self.view.mapToScene(local)
        return scene.x() if self.horizontal else scene.y()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._pulling = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not getattr(self, "_pulling", False):
            return
        gpos = event.globalPosition().toPoint()
        mm = self._mm_at_global(gpos)
        axis = "v" if self.horizontal else "h"
        if self._drag_preview is None:
            pw, ph = self.composer.comp.page_size_mm()
            self._drag_preview = GuideItem(self.composer, axis, mm, pw, ph,
                                           preview=True)
            self.composer.canvas.addItem(self._drag_preview)
        self._drag_preview.setPos(mm if axis == "v" else 0.0,
                                  mm if axis == "h" else 0.0)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if not getattr(self, "_pulling", False):
            super().mouseReleaseEvent(event)
            return
        self._pulling = False
        gpos = event.globalPosition().toPoint()
        if self._drag_preview is not None:
            self.composer.canvas.removeItem(self._drag_preview)
            self._drag_preview = None
        vp = self.view.viewport()
        if vp.rect().contains(vp.mapFromGlobal(gpos)):
            self.composer.add_guide("v" if self.horizontal else "h",
                                    self._mm_at_global(gpos))
        event.accept()

    def contextMenuEvent(self, event) -> None:
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        clear = menu.addAction(tr("Clear all guides"))
        comp = self.composer.comp
        clear.setEnabled(bool(comp.guides_v or comp.guides_h))
        if menu.exec(event.globalPos()) is clear:
            self.composer.clear_guides()


class _SheetBorderCanvasItem(QGraphicsItem):
    """The sheet border on the canvas — the same painter the print uses."""

    def __init__(self, comp) -> None:
        super().__init__()
        self.comp = comp
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def boundingRect(self) -> QRectF:
        pw, ph = self.comp.page_size_mm()
        return QRectF(-2, -2, pw + 4, ph + 4)

    def paint(self, painter, option, widget=None) -> None:
        paint_sheet_border_mm(painter, self.comp)


#: A device-coordinate cache turns dragging an item into a blit instead of
#: redrawing it — and a view frame redraws by scaling its 300-dpi render,
#: which is what made the drag feel heavy (Marco, 2026-09-07: «siento algo
#: de lag en composiciones cuando arrastro un objeto»). Measured on his
#: Yanque sheet, 4 frames at 47 %: 20.6 → 8.3 ms per step. The cache costs
#: one pixmap per item at SCREEN resolution, so an item that would need
#: more than this many pixels (a frame zoomed right in) paints directly
#: instead — see ComposerWindow._sync_item_caches.
_ITEM_CACHE_MAX_PX = 4_000_000

#: How many line segments a vector frame inks while it is being DRAGGED.
#: Past this it draws its silhouette — cut lines and profiles first, plain
#: edges until the budget runs out — so the cost of a drag stops depending
#: on the model. Measured on a 200×140 mm frame at 4 px/mm: 5 000 segments
#: cost 29 ms to ink, 20 000 cost 120 ms and 60 000 cost 351. 3 000 keeps a
#: drag near 20 ms, which reads as smooth; the whole drawing comes back,
#: exactly, the moment the mouse comes up.
_DRAG_SEG_BUDGET = 3_000


class _SheetItem(QGraphicsItem):
    """A sheet item on the canvas: movable, snappable, corner-resizable.
    Wraps one dataclass (``model`` with x_mm/y_mm and usually w_mm/h_mm)."""

    RESIZABLE = True

    #: A Ctrl+click on this item is being taken as a selection toggle.
    _ctrl_toggle = False

    def _owns_ctrl_press(self, pos) -> bool:
        """Whether a Ctrl+press at ``pos`` is this item's own gesture
        rather than «add to / remove from the selection»."""
        return False

    def sceneEvent(self, event) -> bool:
        """Ctrl+click = add to or remove from the selection, wherever the
        item is hit (Marco, 24-09: selecting several cotas with Ctrl «es un
        poco difícil»). A press on a cota's text or on a handle used to
        select the item itself to start dragging it, and Qt's own Ctrl
        toggle on release then took it straight back off; a one-pixel
        wobble counted as a drag and toggled nothing. Taken whole here:
        press toggles, the rest of the click is swallowed."""
        t = event.type()
        if (t == QEvent.GraphicsSceneMousePress
                and event.button() == Qt.LeftButton
                and event.modifiers() & Qt.ControlModifier
                and getattr(self.composer, "tool_mode", "select") == "select"
                and not self._owns_ctrl_press(event.pos())):
            self._ctrl_toggle = True
            self.setSelected(not self.isSelected())
            event.accept()
            return True
        if self._ctrl_toggle and t in (QEvent.GraphicsSceneMouseMove,
                                       QEvent.GraphicsSceneMouseRelease):
            if t == QEvent.GraphicsSceneMouseRelease:
                self._ctrl_toggle = False
            event.accept()
            return True
        return super().sceneEvent(event)

    def __init__(self, composer: "ComposerWindow", model) -> None:
        super().__init__()
        self.composer = composer
        self.model = model
        self.setPos(model.x_mm, model.y_mm)
        self.setZValue(getattr(model, "z", 0.0))
        # A locked item stays visible but is out of the mouse's way: not
        # selectable on the canvas (a click or a box over it goes to the
        # cotas and texts drawn on top, or to the page) and never dragged or
        # resized. It is picked from the Items list of the panel — that is
        # the one way to reach it and unlock it (Marco, 2026-09-07: «cuando
        # bloqueo un model view ya no debería poder seleccionarse ese cuadro,
        # la única forma sería en Items… para que no se mezcle con las cotas
        # y demás»). force_select() opens the flag for that list pick;
        # itemChange closes it again when the selection moves on.
        locked = getattr(model, "locked", False)
        self.setFlag(QGraphicsItem.ItemIsMovable, not locked)
        self.setFlag(QGraphicsItem.ItemIsSelectable, not locked)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setAcceptHoverEvents(not locked)
        if locked:
            self.setAcceptedMouseButtons(Qt.NoButton)
        # Painted once, then blitted while it is dragged; the zoom decides
        # whether it still fits (_sync_item_caches).
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self._press_state: Optional[dict] = None
        self._resizing = False

    def force_select(self) -> None:
        """Select this item from the panel's Items list — the only door for
        a locked item, whose canvas flag is closed."""
        if getattr(self.model, "locked", False):
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setSelected(True)

    def _select_on_press(self, event) -> None:
        """A press that grabs a handle or a cota's text, which the item
        takes for itself instead of Qt: select it as a plain click would.
        Adding it to the selection left the item selected before (often
        the frame under a cota) in charge of the panel, so the cota's
        properties did not show; Ctrl / Shift still add it."""
        if (not self.isSelected() and self.scene() is not None
                and not (event.modifiers()
                         & (Qt.ControlModifier | Qt.ShiftModifier))):
            self.scene().clearSelection()
        self.setSelected(True)

    # -- hover: advertise the resize handle with the right cursor -------------
    def hoverMoveEvent(self, event) -> None:
        if (not getattr(self.model, "locked", False)
                and self._on_resize_handle(event.pos())):
            self.setCursor(Qt.SizeFDiagCursor)
        else:
            self.unsetCursor()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    # -- arrange / lock (context menu) ----------------------------------------
    def contextMenuEvent(self, event) -> None:
        from PySide6.QtWidgets import QMenu
        menu = QMenu()
        front = menu.addAction(tr("Bring to front"))
        up = menu.addAction(tr("Raise"))
        down = menu.addAction(tr("Lower"))
        back = menu.addAction(tr("Send to back"))
        menu.addSeparator()
        grp = menu.addAction(tr("Group (Ctrl+G)"))
        ungrp = menu.addAction(tr("Ungroup (Ctrl+Shift+G)"))
        ungrp.setEnabled(bool(getattr(self.model, "group_id", "")))
        cp = menu.addAction(tr("Copy (Ctrl+C)"))
        cut = menu.addAction(tr("Cut (Ctrl+X)"))
        paste = menu.addAction(tr("Paste (Ctrl+V)"))
        paste.setEnabled(bool(getattr(self.composer, "_clipboard", None)))
        dup = menu.addAction(tr("Duplicate (Ctrl+D)"))
        copy_style = menu.addAction(tr("Copy style"))
        paste_style = menu.addAction(tr("Paste style"))
        paste_style.setEnabled(self.composer.can_paste_style(self.model))
        # Align / distribute against the other selected items (the Arrange
        # toolbar's commands, which is hidden by default).
        arrange = menu.addMenu(tr("Arrange"))
        n_sel = len(self.composer._selected_sheet_items())
        arrange_slots: dict = {}
        from views.icons import tool_icon
        arrange.setToolTipsVisible(True)
        for icon, label, tip, slot in self.composer._arrange_entries()[:8]:
            act = arrange.addAction(tool_icon(icon), label)
            act.setToolTip(tip)
            act.setEnabled(n_sel >= (3 if label.startswith(tr("Distribute"))
                                     else 2))
            arrange_slots[act] = slot
        edit_view = fit = None
        if hasattr(self.model, "view_key"):          # a model-view frame
            menu.addSeparator()
            edit_view = menu.addAction(
                tr("Edit view (pan / turn / orbit / zoom)"))
            fit = menu.addAction(tr("Frame the model"))
        restore = None
        if isinstance(self, ImageItem):
            menu.addSeparator()
            restore = menu.addAction(tr("Restore the picture's proportions"))
            restore.setEnabled(bool(
                self.composer.picture_proportion_targets(self)))
        menu.addSeparator()
        # The keyboard-free way to reach an item hidden under this one:
        # Alt+click does it too, but GNOME keeps Alt for itself (Marco,
        # 2026-09-08: «no funciona alt clic en mi escritorio ubuntu»).
        beneath = None
        view = self.scene().views()[0] if self.scene() and self.scene().views() else None
        stacked = (view is not None and hasattr(view, "_select_beneath")
                   and view._stack_at(view.mapFromScene(event.scenePos())))
        if stacked and len(stacked) > 1:
            beneath = menu.addAction(tr("Select the item underneath"))
        lock = menu.addAction(tr("Unlock")
                              if getattr(self.model, "locked", False)
                              else tr("Lock"))
        chosen = menu.exec(event.screenPos())
        if chosen is None:
            return
        if restore is not None and chosen is restore:
            # From the event loop: the restore rebuilds the canvas, which
            # would delete this item while its own event is still running.
            models = self.composer.picture_proportion_targets(self)
            QTimer.singleShot(
                0, lambda: self.composer.restore_picture_proportions(models))
            return
        if chosen is beneath:
            self.setSelected(True)
            view._select_beneath(view.mapFromScene(event.scenePos()))
            return
        if chosen in arrange_slots:
            self.setSelected(True)
            arrange_slots[chosen]()
            return
        if chosen is grp:
            self.setSelected(True)
            self.composer.group_selected()
            return
        if chosen is ungrp:
            self.setSelected(True)
            self.composer.ungroup_selected()
            return
        if chosen is dup:
            self.setSelected(True)
            self.composer.duplicate_selected()
            return
        if chosen is cp:
            self.setSelected(True)
            self.composer.copy_selected()
            return
        if chosen is cut:
            self.setSelected(True)
            self.composer.cut_selected()
            return
        if chosen is paste:
            self.composer.paste_clipboard()
            return
        if chosen is copy_style:
            self.composer.copy_style(self)
            return
        if chosen is paste_style:
            self.composer.paste_style()
            return
        if edit_view is not None and chosen is edit_view:
            self.composer.begin_view_edit(self)
        elif fit is not None and chosen is fit:
            self.composer.zoom_extents(self)
        elif chosen is front:
            self.composer.z_shift(self, "front")
        elif chosen is up:
            self.composer.z_shift(self, "raise")
        elif chosen is down:
            self.composer.z_shift(self, "lower")
        elif chosen is back:
            self.composer.z_shift(self, "back")
        elif chosen is lock:
            self.composer.toggle_lock(self)
        event.accept()

    # -- geometry ------------------------------------------------------------
    def size_mm(self) -> tuple[float, float]:
        return self.model.w_mm, getattr(self.model, "h_mm", 12.0)

    def boundingRect(self) -> QRectF:
        w, h = self.size_mm()
        pad = _HANDLE_MM
        return QRectF(-0.5, -0.5, w + pad + 0.5, h + pad + 0.5)

    def _paint_selection(self, painter: QPainter) -> None:
        if not self.isSelected():
            return
        w, h = self.size_mm()
        pen = QPen(QColor(58, 110, 165), 0.35, Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(0, 0, w, h))
        if self.RESIZABLE and not getattr(self.model, "locked", False):
            painter.setBrush(QBrush(QColor(58, 110, 165)))
            painter.setPen(QPen(QColor(255, 255, 255), 0.3))
            painter.drawRect(QRectF(w - _HANDLE_MM / 2, h - _HANDLE_MM / 2,
                                    _HANDLE_MM, _HANDLE_MM))

    # -- interaction ---------------------------------------------------------
    def _on_resize_handle(self, pos: QPointF) -> bool:
        w, h = self.size_mm()
        return (self.RESIZABLE
                and abs(pos.x() - w) <= _HANDLE_MM
                and abs(pos.y() - h) <= _HANDLE_MM)

    def _free_size(self, pos: QPointF) -> tuple[float, float]:
        """The size a corner dragged to ``pos`` gives, each axis snapped on
        its own."""
        w = max(_MIN_W_MM, pos.x())
        h = max(_MIN_H_MM, pos.y())
        targets_x = self.composer.snap_targets_x(exclude=self)
        targets_y = self.composer.snap_targets_y(exclude=self)
        w = snap_mm(self.pos().x() + w, targets_x, _SNAP_MM) - self.pos().x()
        h = snap_mm(self.pos().y() + h, targets_y, _SNAP_MM) - self.pos().y()
        return w, h

    def _set_drag_cache(self, on: bool) -> None:
        """Put every frame being dragged into its FAST mode, and take it
        out again when the mouse comes up.

        A vector frame inks every visible edge of the model, one QLineF at
        a time, on every repaint: measured on a 200×140 mm frame of 20 000
        segments at 4 px/mm, **203 ms** — five frames a second while you
        drag it. That is Rafael's «trato de mover y como que parpadea la
        ventana» (35:20, 36:50), and Marco read the cause right: «cuando
        pones vectorial la gráfica trabaja más».

        The device cache the items already keep cannot fix it: Qt re-renders
        a DeviceCoordinateCache whenever the item's device position moves by
        a fraction of a pixel, which a drag does constantly — measured, the
        cached item still repainted on half the moves. So the drag does what
        the viewport does while you orbit (2026-09-07): it draws the
        drawing's SILHOUETTE — the cut lines and the profiles first, plain
        edges until a fixed budget runs out — and the whole thing again,
        exactly, the moment you let go. The cost of a drag stops depending
        on the model.
        """
        items = list(self.scene().selectedItems()) if self.scene() else []
        for it in items + [self]:
            if isinstance(it, FrameItem) and it._dragging != on:
                it._dragging = on
                it.update()

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._press_state = {
            k: getattr(self.model, k)
            for k in ("x_mm", "y_mm", "w_mm", "h_mm")
            if hasattr(self.model, k)}
        self._resizing = (not getattr(self.model, "locked", False)
                          and self._on_resize_handle(event.pos()))
        if self._resizing:
            event.accept()
            self._select_on_press(event)
            return
        self._set_drag_cache(True)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            w, h = self._free_size(event.pos())
            self.prepareGeometryChange()
            self.model.w_mm = w
            if hasattr(self.model, "h_mm"):
                self.model.h_mm = h
            self.composer.on_item_geometry(self)
            self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        was_resizing = self._resizing
        self._resizing = False
        self._set_drag_cache(False)
        super().mouseReleaseEvent(event)
        # A click that did not move keeps only the clicked item selected
        # (Qt clears the rest on release), which dropped the partners the
        # press had just pulled in: a grouped item clicked alone looked
        # ungrouped and was moved alone (#1042). Bring the group back.
        if self.isSelected() and getattr(self.model, "group_id", ""):
            self.composer.sync_group_selection(self)
        if self._press_state is None:
            return
        current = {k: getattr(self.model, k) for k in self._press_state}
        moved = current != self._press_state
        if moved:
            self.composer.push_geometry_edit(self.model, current,
                                             self._press_state)
        self._press_state = None
        if was_resizing:
            self.composer.on_item_geometry(self, final=True)
        elif moved:
            self.composer.on_item_moved(self)

    #: True while nudge_selected moves this item by a fixed step: the
    #: magnetic snap of a drag must not swallow a 1 mm arrow-key move.
    _nudging = False

    #: Whether this kind of item magnetises to the MODEL's geometry under
    #: it, not just to the page's margins, guides and other items. An
    #: image dropped over a view has to sit ON something — «aquí sería
    #: guapo que hiciese snap al objeto para que no quedase el objeto
    #: volando y quedara eso perfectamente alineado» (Rafael, 40:50). The
    #: rest of the items are furniture of the sheet and keep to the page.
    SNAPS_TO_DRAWING = False

    def _snap_corner_to_drawing(self, x, y, w, h):
        """Land whichever corner of the item is nearest a drawn point of a
        view exactly on it, or ``None`` to leave the position alone."""
        if not self.SNAPS_TO_DRAWING:
            return None
        near = getattr(self.composer, "nearest_snap_point", None)
        if near is None:
            return None
        best = None
        for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
            # A drawn point, not any point along a line: a text dragged past
            # an edge must not stick to it the whole way.
            hit = near(cx, cy, _SNAP_MM, edges=False)
            if hit is None:
                continue
            d2 = (hit[0] - cx) ** 2 + (hit[1] - cy) ** 2
            if best is None or d2 < best[0]:
                best = (d2, x + (hit[0] - cx), y + (hit[1] - cy))
        return None if best is None else (best[1], best[2])

    def itemChange(self, change, value):
        if (change == QGraphicsItem.ItemPositionChange and self.scene()
                and not self._nudging):
            w, h = self.size_mm()
            x = snap_mm(value.x(), self.composer.snap_targets_x(exclude=self),
                        _SNAP_MM)
            x = snap_mm(x + w, self.composer.snap_targets_x(exclude=self),
                        _SNAP_MM) - w
            y = snap_mm(value.y(), self.composer.snap_targets_y(exclude=self),
                        _SNAP_MM)
            y = snap_mm(y + h, self.composer.snap_targets_y(exclude=self),
                        _SNAP_MM) - h
            got = self._snap_corner_to_drawing(x, y, w, h)
            return QPointF(*got) if got is not None else QPointF(x, y)
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.model.x_mm = self.pos().x()
            self.model.y_mm = self.pos().y()
        if change == QGraphicsItem.ItemSelectedHasChanged:
            if value and getattr(self.model, "group_id", ""):
                sync = getattr(self.composer, "sync_group_selection", None)
                if sync is not None:
                    sync(self)
            if not value and getattr(self.model, "locked", False):
                # the list pick is over: back out of the mouse's reach
                self.setFlag(QGraphicsItem.ItemIsSelectable, False)
            self.composer.on_selection_changed()
        return super().itemChange(change, value)


class FrameItem(_SheetItem):
    #: True from the mouse going down on a drag to it coming up.
    _dragging = False

    def boundingRect(self) -> QRectF:
        r = super().boundingRect()
        left, top, bottom = view_title_extent(self.model)
        if left:
            r.setLeft(r.left() - left)
        if top:
            r.setTop(r.top() - top)
        if bottom:
            r.setBottom(r.bottom() + bottom)
        return r

    def paint(self, painter, option, widget=None) -> None:
        fid = id(self.model)
        paint_frame_mm(painter, self.model,
                       self.composer.render_cache.get(fid),
                       hlr=self.composer.hlr_cache.get(fid),
                       annots=self.composer.annot_cache.get(fid),
                       screen=True, kinds=self.composer.hlr_kinds.get(fid),
                       fills=self.composer.hlr_fills.get(fid),
                       budget=_DRAG_SEG_BUDGET if self._dragging else None,
                       missing=self.composer.missing_scene(self.model),
                       styles=self.composer.hlr_styles.get(fid),
                       fill_styles=self.composer.hlr_fill_styles.get(fid))
        if self.composer.is_stale(self.model):
            _paint_stale_badge(painter, self.model)
        if self.composer.view_edit_item is self:
            _paint_view_edit_border(painter, self.model)
        self._paint_selection(painter)

    def mouseDoubleClickEvent(self, event) -> None:
        # Double-click a model viewport to edit its view in place.
        self.composer.begin_view_edit(self)
        event.accept()


def _with_bg_bounds(rect: QRectF, model) -> QRectF:
    """An item's bounds grown to take its background and margin in."""
    bg = item_bg_rect(model)
    return rect if bg is None else rect.united(bg.adjusted(-0.5, -0.5,
                                                           0.5, 0.5))


class ScaleBarItem(_SheetItem):
    RESIZABLE = False

    def boundingRect(self) -> QRectF:
        return _with_bg_bounds(
            QRectF(-12.5, -0.5, self.model.w_mm + 25.0, 12.0), self.model)

    def paint(self, painter, option, widget=None) -> None:
        paint_scalebar_mm(painter, self.model)
        self._paint_selection(painter)


class PerfilItem(_SheetItem):
    """A terrain-profile item: resizable like a frame, sampled on demand."""
    def paint(self, painter, option, widget=None) -> None:
        profile, name, message = self.composer.profile_for(self.model)
        paint_perfil_mm(painter, self.model, profile, name, message)
        self._paint_selection(painter)


class TextItem(_SheetItem):
    RESIZABLE = True

    def size_mm(self):
        return self.model.w_mm, text_box_h_mm(self.model)

    def boundingRect(self) -> QRectF:
        r = super().boundingRect()
        if getattr(self.model, "bg_color", ""):
            pad = TEXT_BG_PAD_MM + 0.5
            return r.adjusted(-pad, -pad, pad, pad)
        return r

    def mouseDoubleClickEvent(self, event) -> None:
        # Double-click a text block to edit it.
        self.composer.edit_text_item(self)
        event.accept()

    def paint(self, painter, option, widget=None) -> None:
        paint_text_mm(painter, self.model)
        self._paint_selection(painter)


class ImageItem(_SheetItem):
    #: An image dropped over a view has to sit ON something (Rafael, 40:50).
    SNAPS_TO_DRAWING = True

    #: Where the corner was last dragged to, so Shift can act without a move.
    _resize_pos: Optional[QPointF] = None

    def mousePressEvent(self, event) -> None:
        self._resize_pos = None
        super().mousePressEvent(event)
        if self._resizing:
            self.composer.show_image_resize_hint(True)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        self.composer.show_image_resize_hint(False)

    def mouseMoveEvent(self, event) -> None:
        if not self._resizing:
            super().mouseMoveEvent(event)
            return
        self._resize_pos = QPointF(event.pos())
        self._resize_to(self._resize_pos,
                        bool(event.modifiers() & Qt.ShiftModifier))

    def resize_shift_changed(self, down: bool) -> None:
        """Shift went down or up in the middle of a resize: show the other
        mode where the cursor already is."""
        if self._resizing and self._resize_pos is not None:
            self._resize_to(self._resize_pos, down)

    def _resize_to(self, pos: QPointF, free: bool) -> None:
        """Drag the corner to ``pos``: in proportion, or ``free`` (Shift) to
        stretch each axis on its own (#448)."""
        size = None if free else self._proportional_size(pos)
        if size is None:
            size = self._free_size(pos)
        self.prepareGeometryChange()
        self.model.w_mm, self.model.h_mm = size
        self.composer.on_item_geometry(self)
        self.update()

    def _proportional_size(self, pos: QPointF) -> Optional[tuple[float, float]]:
        """The box the drag began with, scaled to follow the cursor along its
        diagonal. One edge snaps (the nearer to its target) and the other
        follows. The box, not the picture, gives the proportion: an image
        stretched on purpose stays so, and Cover and Contain keep theirs.
        ``None`` when there is no proportion to keep."""
        before = self._press_state or {}
        w0, h0 = before.get("w_mm", 0.0), before.get("h_mm", 0.0)
        if w0 <= 0.0 or h0 <= 0.0:
            return None
        # A box already under the minimum is not made to jump up to it.
        least = min(1.0, max(_MIN_W_MM / w0, _MIN_H_MM / h0))
        scale = max(least, (pos.x() * w0 + pos.y() * h0) / (w0 * w0 + h0 * h0))
        snapped = []
        for origin, full, targets in (
                (self.pos().x(), w0, self.composer.snap_targets_x(exclude=self)),
                (self.pos().y(), h0, self.composer.snap_targets_y(exclude=self))):
            edge = origin + full * scale
            hit = snap_mm(edge, targets, _SNAP_MM)
            hit_scale = (hit - origin) / full
            if (hit != edge or edge in targets) and hit_scale >= least:
                snapped.append((abs(hit - edge), hit_scale))
        if snapped:
            scale = min(snapped)[1]
        return w0 * scale, h0 * scale

    def paint(self, painter, option, widget=None) -> None:
        paint_image_mm(painter, self.model,
                       self.composer.image_cache(self.model.path))
        self._paint_selection(painter)


class CajetinItem(_SheetItem):
    def paint(self, painter, option, widget=None) -> None:
        paint_cajetin_mm(painter, self.model)
        self._paint_selection(painter)


class NorteItem(_SheetItem):
    def boundingRect(self) -> QRectF:
        return _with_bg_bounds(super().boundingRect(), self.model)

    def paint(self, painter, option, widget=None) -> None:
        paint_norte_mm(painter, self.model)
        self._paint_selection(painter)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            self.prepareGeometryChange()
            self.model.size_mm = max(8.0, min(event.pos().x(),
                                              event.pos().y()))
            self.update()
            return
        super(_SheetItem, self).mouseMoveEvent(event)


class LeyendaItem(_SheetItem):
    def boundingRect(self) -> QRectF:
        return _with_bg_bounds(super().boundingRect(), self.model)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            self.prepareGeometryChange()
            self.model.w_mm = max(25.0, event.pos().x())
            self.update()
            return
        super(_SheetItem, self).mouseMoveEvent(event)

    def paint(self, painter, option, widget=None) -> None:
        paint_leyenda_mm(painter, self.model)
        self._paint_selection(painter)


class IndiceCanvasItem(_SheetItem):
    """A sheet index on the canvas: its height follows the rows it shows,
    only the width is dragged (like the legend)."""

    def _rows(self):
        return self.composer.toc_rows(self.model)

    def size_mm(self):
        rows, _p, _n = self._rows()
        return self.model.w_mm, self.model.height_mm(len(rows))

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            self.prepareGeometryChange()
            self.model.w_mm = max(30.0, event.pos().x())
            self.update()
            return
        super(_SheetItem, self).mouseMoveEvent(event)

    def paint(self, painter, option, widget=None) -> None:
        rows, page, pages = self._rows()
        if toc_page_empty(self.model, rows, page, pages):
            # Nothing prints, but on screen the element must stay visible
            # and pickable: a faint dashed box, never exported.
            w, h = self.size_mm()
            pen = QPen(QColor(150, 158, 168), 0.25, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRectF(0, 0, w, h))
        else:
            paint_indice_mm(painter, self.model, rows, page, pages)
        self._paint_selection(painter)


class BimTableCanvasItem(_SheetItem):
    """A BIM results table on the canvas (issue #1718): its height
    follows the rows it shows, only the width is dragged (like the
    sheet index)."""

    def _table(self):
        return self.composer.bim_table_rows(self.model)

    def size_mm(self):
        _h, rows, _t, _p, _n = self._table()
        return self.model.w_mm, bim_table_height_mm(self.model, rows)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing:
            self.prepareGeometryChange()
            self.model.w_mm = max(30.0, event.pos().x())
            self.update()
            return
        super(_SheetItem, self).mouseMoveEvent(event)

    def paint(self, painter, option, widget=None) -> None:
        header, rows, total, page, pages = self._table()
        if self.model.per_page > 0 and page > pages and not rows:
            # Nothing prints, but on screen the element must stay visible
            # and pickable: a faint dashed box, never exported.
            w, h = self.size_mm()
            pen = QPen(QColor(150, 158, 168), 0.25, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRectF(0, 0, w, h))
        else:
            paint_bim_table_mm(painter, self.model, header, rows, total,
                               page, pages,
                               self.composer.bim_pictures(self.model))
        self._paint_selection(painter)


class FormaCanvasItem(_SheetItem):
    _LINE_KINDS = frozenset(("linea", "flecha", "terreno"))
    _drag_end_idx: Optional[int] = None
    _fixed_pt: Optional[QPointF] = None

    def _is_line(self) -> bool:
        return self.model.kind in self._LINE_KINDS

    def _endpoints(self) -> tuple[QPointF, QPointF]:
        m = self.model
        return (QPointF(0.0, m.h_mm if m.invert else 0.0),
                QPointF(m.w_mm, 0.0 if m.invert else m.h_mm))

    def _line_handle_at(self, pos: QPointF) -> Optional[int]:
        if getattr(self.model, "locked", False) or not self._is_line():
            return None
        a, b = self._endpoints()
        for idx, pt in ((1, b), (0, a)):
            if (abs(pos.x() - pt.x()) <= _HANDLE_MM
                    and abs(pos.y() - pt.y()) <= _HANDLE_MM):
                return idx
        return None

    def _on_resize_handle(self, pos: QPointF) -> bool:
        if self._is_line():
            return self._line_handle_at(pos) is not None
        return super()._on_resize_handle(pos)

    def hoverMoveEvent(self, event) -> None:
        if self._is_line():
            if self._line_handle_at(event.pos()) is not None:
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.unsetCursor()
            QGraphicsItem.hoverMoveEvent(self, event)
            return
        super().hoverMoveEvent(event)

    def boundingRect(self) -> QRectF:
        m = self.model
        if self._is_line():
            pad = _HANDLE_MM
            r = QRectF(-pad, -pad, m.w_mm + 2 * pad, m.h_mm + 2 * pad)
            if m.kind == "terreno":
                below = max(m.tick_mm, m.band_mm) + 1.0
                r.setBottom(max(r.bottom(), m.h_mm + below))
                r.setLeft(min(r.left(), -below))
                r.setRight(max(r.right(), m.w_mm + below))
            return r
        return super().boundingRect()

    def shape(self):
        if not self._is_line():
            return super().shape()
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        a, b = self._endpoints()
        line = QPainterPath(a)
        line.lineTo(b)
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * _HANDLE_MM)
        stroker.setCapStyle(Qt.RoundCap)
        path = stroker.createStroke(line)
        if self.isSelected():
            for p in (a, b):
                path.addRect(QRectF(p.x() - _HANDLE_MM, p.y() - _HANDLE_MM,
                                    2 * _HANDLE_MM, 2 * _HANDLE_MM))
        return path

    def _paint_selection(self, painter: QPainter) -> None:
        if not self._is_line():
            super()._paint_selection(painter)
            return
        if not self.isSelected():
            return
        if not getattr(self.model, "locked", False):
            a, b = self._endpoints()
            painter.setBrush(QBrush(QColor(58, 110, 165)))
            painter.setPen(QPen(QColor(255, 255, 255), 0.3))
            for p in (a, b):
                painter.drawRect(QRectF(p.x() - 1.2, p.y() - 1.2, 2.4, 2.4))

    def _snap_line_endpoint(self, raw_x: float, raw_y: float,
                            fx: float, fy: float, mods) -> tuple[float, float]:
        mx, my = raw_x, raw_y
        snapped_geom = False
        near = getattr(self.composer, "nearest_snap_point", None)
        views = self.scene().views() if self.scene() is not None else []
        if callable(near) and views:
            thr = 7.0 / max(views[0].transform().m11(), 1e-6)
            hit = near(mx, my, thr)
            if hit is not None:
                mx, my = hit[0], hit[1]
                snapped_geom = True
        targets_x = self.composer.snap_targets_x(exclude=self)
        targets_y = self.composer.snap_targets_y(exclude=self)
        if mods & Qt.ShiftModifier:
            if abs(mx - fx) >= abs(my - fy):
                my = fy
                if not snapped_geom:
                    mx = snap_mm(mx, targets_x, _SNAP_MM)
            else:
                mx = fx
                if not snapped_geom:
                    my = snap_mm(my, targets_y, _SNAP_MM)
        elif not snapped_geom:
            if abs(my - fy) <= _SNAP_MM and abs(mx - fx) >= 1.0:
                my = fy
            else:
                my = snap_mm(my, targets_y, _SNAP_MM)
            if abs(mx - fx) <= _SNAP_MM and abs(my - fy) >= 1.0:
                mx = fx
            else:
                mx = snap_mm(mx, targets_x, _SNAP_MM)
        return mx, my

    def mousePressEvent(self, event) -> None:
        if self._is_line():
            self._drag_end_idx = self._line_handle_at(event.pos())
            if self._drag_end_idx is not None:
                a, b = self._endpoints()
                opp = b if self._drag_end_idx == 0 else a
                self._fixed_pt = QPointF(self.model.x_mm + opp.x(),
                                         self.model.y_mm + opp.y())
            else:
                self._fixed_pt = None
        super().mousePressEvent(event)
        if self._is_line() and self._press_state is not None:
            self._press_state["invert"] = self.model.invert

    def mouseMoveEvent(self, event) -> None:
        if (self._resizing and self._is_line()
                and self._drag_end_idx is not None
                and self._fixed_pt is not None):
            fx, fy = self._fixed_pt.x(), self._fixed_pt.y()
            raw = self.pos() + event.pos()
            mx, my = self._snap_line_endpoint(
                raw.x(), raw.y(), fx, fy, event.modifiers())
            if math.hypot(mx - fx, my - fy) < 1.0:
                return
            p0 = QPointF(mx, my) if self._drag_end_idx == 0 else self._fixed_pt
            p1 = self._fixed_pt if self._drag_end_idx == 0 else QPointF(mx, my)
            nx, ny = min(p0.x(), p1.x()), min(p0.y(), p1.y())
            nw, nh = abs(p1.x() - p0.x()), abs(p1.y() - p0.y())
            ninvert = (p1.x() < p0.x()) != (p1.y() < p0.y())
            self.prepareGeometryChange()
            self.model.x_mm, self.model.y_mm = nx, ny
            self.model.w_mm, self.model.h_mm = nw, nh
            self.model.invert = ninvert
            self._nudging = True
            try:
                self.setPos(nx, ny)
            finally:
                self._nudging = False
            self.composer.on_item_geometry(self)
            self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_end_idx = None
        self._fixed_pt = None
        super().mouseReleaseEvent(event)

    def paint(self, painter, option, widget=None) -> None:
        paint_forma_mm(painter, self.model)
        self._paint_selection(painter)


class EtiquetaCanvasItem(_SheetItem):
    """A label on the canvas: drag moves the text (the pointed-at spot
    stays put — it is stored relative, so we counter-move it); dragging the
    spot's handle moves only the spot; double-click edits the text."""

    def size_mm(self):
        return (self.model.w_mm, _label_block_h(self.model))

    def boundingRect(self) -> QRectF:
        m = self.model
        xs = [ax for ax, _ay in m.spots()]
        ys = [ay for _ax, ay in m.spots()]
        x0 = min(0.0, *xs) - 3.0
        y0 = min(0.0, *ys) - 3.0
        x1 = max(m.w_mm, *xs) + 3.0
        y1 = max(_label_block_h(m), *ys) + 3.0
        return QRectF(x0, y0, x1 - x0, y1 - y0)

    def shape(self):
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        m = self.model
        path = QPainterPath()
        # Clickable where it is visible: the inked text, not the wrap box…
        path.addRect(QRectF(-1, -1, etiqueta_ink_w_mm(m) + 2,
                            _label_block_h(m) + 2))
        # …plus the corner handle of the wrap box while selected: it sits
        # past the words, and a press outside the shape never reaches the
        # item — the handle showed but could not be grabbed (Marco,
        # 2026-09-14: «redimensionar el cuadradito azul… no»).
        if self.isSelected():
            w, h = self.size_mm()
            path.addRect(QRectF(w - _HANDLE_MM, h - _HANDLE_MM,
                                2 * _HANDLE_MM, 2 * _HANDLE_MM))
        line = QPainterPath()
        for ax, ay in m.spots():
            line.moveTo(*etiqueta_leader_start(m, (ax, ay)))
            line.lineTo(ax, ay)
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * _HANDLE_MM)
        path.addPath(stroker.createStroke(line))
        # Winding fill: where a leader's stroke overlaps the words, the
        # default odd-even rule would read the overlap as OUTSIDE.
        path.setFillRule(Qt.WindingFill)
        return path

    #: The wrap box can't be narrower than this (a couple of letters).
    MIN_W_MM = 4.0

    def _spot_at(self, pos: QPointF):
        """Index of the arrow-tip handle under ``pos``: 0 = the first spot,
        1… = the extra leaders, ``None`` = none. Extra leaders first, so a
        tip dropped near the first one stays reachable."""
        spots = self.model.spots()
        for i in range(len(spots) - 1, -1, -1):
            ax, ay = spots[i]
            if abs(pos.x() - ax) <= _HANDLE_MM and abs(pos.y() - ay) <= _HANDLE_MM:
                return i
        return None

    def _on_anchor_handle(self, pos: QPointF) -> bool:
        return self._spot_at(pos) is not None

    def hoverMoveEvent(self, event) -> None:
        locked = getattr(self.model, "locked", False)
        if not locked and self._on_anchor_handle(event.pos()):
            self.setCursor(Qt.CrossCursor)
        elif not locked and self._on_resize_handle(event.pos()):
            self.setCursor(Qt.SizeHorCursor)     # width only: height follows the text
        else:
            self.unsetCursor()
        super(_SheetItem, self).hoverMoveEvent(event)

    def _snapshot(self) -> dict:
        m = self.model
        return {"x_mm": m.x_mm, "y_mm": m.y_mm, "w_mm": m.w_mm,
                "ax_mm": m.ax_mm, "ay_mm": m.ay_mm,
                "anchor_uid": m.anchor_uid, "a_world": m.a_world,
                "leaders": [dict(ld) for ld in (m.leaders or [])]}

    def _owns_ctrl_press(self, pos) -> bool:
        """Ctrl-drag on an arrow tip pulls a new leader (below)."""
        return (not getattr(self.model, "locked", False)
                and self._spot_at(pos) is not None)

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._press_state = self._snapshot()
        locked = getattr(self.model, "locked", False)
        spot = None if locked else self._spot_at(event.pos())
        self._anchor_drag = spot is not None
        self._drag_spot = spot
        if self._anchor_drag and event.modifiers() & Qt.ControlModifier:
            # Ctrl-drag an arrow tip: a NEW leader for the same words
            # (the copy idiom), dragged off the one it was pulled from.
            ax, ay = self.model.spots()[spot]
            self.model.add_leader(ax, ay)
            self._drag_spot = len(self.model.spots()) - 1
        # The corner handle resizes the WRAP box (the dashed rectangle):
        # it was drawn but did nothing (Marco, 2026-09-14: «me gustaría
        # poder redimensionarlo»). The painted background hugs the text
        # whatever the box; the box sets where a long label wraps.
        self._resizing = (not locked and not self._anchor_drag
                          and self._on_resize_handle(event.pos()))
        if self._anchor_drag or self._resizing:
            event.accept()
            self._select_on_press(event)
            return
        QGraphicsItem.mousePressEvent(self, event)

    def _set_spot(self, index: int, x: float, y: float) -> None:
        """Move a pointed-at spot by hand: it comes off the model (a
        reprojection would snap it right back); undo restores the anchor."""
        m = self.model
        if index == 0:
            m.ax_mm, m.ay_mm = x, y
            m.anchor_uid, m.a_world = "", None
        else:
            ld = m.leaders[index - 1]
            ld["ax_mm"], ld["ay_mm"] = x, y
            ld["anchor_uid"], ld["a_world"] = "", None

    def mouseMoveEvent(self, event) -> None:
        if getattr(self, "_anchor_drag", False):
            self.prepareGeometryChange()
            self._set_spot(self._drag_spot, event.pos().x(), event.pos().y())
            self.update()
            return
        if getattr(self, "_resizing", False):
            self.prepareGeometryChange()
            self.model.w_mm = max(self.MIN_W_MM, float(event.pos().x()))
            self.update()
            return
        QGraphicsItem.mouseMoveEvent(self, event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged and \
                getattr(self, "_press_state", None) is not None and \
                not getattr(self, "_anchor_drag", False):
            # the block moved: keep every pointed-at spot where it was
            dx = self.pos().x() - self._press_state["x_mm"]
            dy = self.pos().y() - self._press_state["y_mm"]
            self.model.ax_mm = self._press_state["ax_mm"] - dx
            self.model.ay_mm = self._press_state["ay_mm"] - dy
            before = self._press_state.get("leaders") or []
            for ld, was in zip(self.model.leaders or [], before):
                ld["ax_mm"] = was["ax_mm"] - dx
                ld["ay_mm"] = was["ay_mm"] - dy
            self.prepareGeometryChange()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event) -> None:
        was = (getattr(self, "_anchor_drag", False)
               or getattr(self, "_resizing", False))
        spot = getattr(self, "_drag_spot", None)
        self._anchor_drag = False
        self._resizing = False
        self._drag_spot = None
        QGraphicsItem.mouseReleaseEvent(self, event)
        if self._press_state is None:
            return
        m = self.model
        # An extra leader dropped back on the words is taken away — the
        # one gesture that removes it (the first spot IS the label).
        if was and spot is not None and spot > 0:
            ax, ay = m.spots()[spot]
            if 0.0 <= ax <= etiqueta_ink_w_mm(m) and 0.0 <= ay <= _label_block_h(m):
                self.prepareGeometryChange()
                m.leaders = [ld for i, ld in enumerate(m.leaders) if i != spot - 1]
        current = self._snapshot()
        if current != self._press_state:
            self.composer.push_geometry_edit(m, current, self._press_state)
        self._press_state = None
        if was:
            self.composer.on_item_geometry(self, final=True)

    def mouseDoubleClickEvent(self, event) -> None:
        self.composer.edit_text_item(self)
        event.accept()

    def paint(self, painter, option, widget=None) -> None:
        paint_etiqueta_mm(painter, self.model)
        self._paint_selection(painter)
        if self.isSelected():
            # A handle on every arrow tip: green when tied to the model,
            # blue when paper-only. Drag one to move it, Ctrl-drag to pull
            # a NEW leader off it, drop it on the words to remove it.
            m = self.model
            anchored = [m.anchored] + [bool(ld.get("anchor_uid") and ld.get("a_world"))
                                       for ld in (m.leaders or [])]
            painter.setPen(QPen(QColor(255, 255, 255), 0.3))
            for (ax, ay), tied in zip(m.spots(), anchored):
                painter.setBrush(QBrush(QColor(41, 158, 92) if tied
                                        else QColor(58, 110, 165)))
                painter.drawRect(QRectF(ax - _HANDLE_MM / 2, ay - _HANDLE_MM / 2,
                                        _HANDLE_MM, _HANDLE_MM))


class LlamadaCanvasItem(_SheetItem):
    """A detail callout on the canvas: move/resize the box like any item;
    drag the bubble on its own (the leader follows)."""

    def size_mm(self):
        return (self.model.w_mm, self.model.h_mm)

    def boundingRect(self) -> QRectF:
        return llamada_bounds_mm(self.model).adjusted(-_HANDLE_MM, -_HANDLE_MM,
                                                      _HANDLE_MM, _HANDLE_MM)

    def shape(self):
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        m = self.model
        outline = QPainterPath()
        box = QRectF(0.0, 0.0, m.w_mm, m.h_mm)
        if m.shape == "circle":
            outline.addEllipse(box)
        else:
            outline.addRect(box)
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * _HANDLE_MM)
        path = stroker.createStroke(outline)
        r = m.bubble_mm / 2.0 + _HANDLE_MM
        path.addEllipse(QPointF(m.bx_mm, m.by_mm), r, r)
        path.addRect(QRectF(m.w_mm - _HANDLE_MM, m.h_mm - _HANDLE_MM,
                            2 * _HANDLE_MM, 2 * _HANDLE_MM))
        return path

    def _on_bubble(self, pos: QPointF) -> bool:
        m = self.model
        r = m.bubble_mm / 2.0 + _HANDLE_MM / 2.0
        return (pos.x() - m.bx_mm) ** 2 + (pos.y() - m.by_mm) ** 2 <= r * r

    def hoverMoveEvent(self, event) -> None:
        if not getattr(self.model, "locked", False) and \
                self._on_bubble(event.pos()):
            self.setCursor(Qt.CrossCursor)
            QGraphicsItem.hoverMoveEvent(self, event)
            return
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._bubble_drag = (not getattr(self.model, "locked", False)
                             and self._on_bubble(event.pos()))
        if self._bubble_drag:
            note = getattr(self.composer, "note_drag_start", None)
            if note is not None:
                note()
            self._press_state = {k: getattr(self.model, k)
                                 for k in ("bx_mm", "by_mm")}
            event.accept()
            self._select_on_press(event)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if getattr(self, "_bubble_drag", False):
            self.prepareGeometryChange()
            self.model.bx_mm = event.pos().x()
            self.model.by_mm = event.pos().y()
            self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if getattr(self, "_bubble_drag", False):
            self._bubble_drag = False
            QGraphicsItem.mouseReleaseEvent(self, event)
            if self._press_state is not None:
                current = {k: getattr(self.model, k) for k in self._press_state}
                if current != self._press_state:
                    self.composer.push_geometry_edit(self.model, current,
                                                     self._press_state)
                self._press_state = None
            return
        super().mouseReleaseEvent(event)

    def paint(self, painter, option, widget=None) -> None:
        paint_llamada_mm(painter, self.model)
        self._paint_selection(painter)


class NivelCanvasItem(_SheetItem):
    """A level mark on the canvas: drag slides the mark while the model
    point stays put (a thin leader appears); re-anchoring is a new click
    with the tool. Not an EtiquetaCanvasItem on purpose — the label's
    panel and text editor must never see it."""

    RESIZABLE = False

    def size_mm(self):
        r = nivel_bounds_mm(self.model)
        return (r.width(), r.height())

    def boundingRect(self) -> QRectF:
        return nivel_bounds_mm(self.model).adjusted(-2.0, -2.0, 2.0, 2.0)

    def shape(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRect(nivel_bounds_mm(self.model))
        return path

    def _on_resize_handle(self, pos: QPointF) -> bool:
        return False

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._press_state = {k: getattr(self.model, k)
                             for k in ("x_mm", "y_mm", "ax_mm", "ay_mm")}
        QGraphicsItem.mousePressEvent(self, event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged and \
                getattr(self, "_press_state", None) is not None:
            # the mark slid: the model point stays where it was
            dx = self.pos().x() - self._press_state["x_mm"]
            dy = self.pos().y() - self._press_state["y_mm"]
            self.model.ax_mm = self._press_state["ax_mm"] - dx
            self.model.ay_mm = self._press_state["ay_mm"] - dy
            self.prepareGeometryChange()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event) -> None:
        QGraphicsItem.mouseReleaseEvent(self, event)
        if self._press_state is None:
            return
        current = {k: getattr(self.model, k) for k in self._press_state}
        if current != self._press_state:
            self.composer.push_geometry_edit(self.model, current,
                                             self._press_state)
        self._press_state = None

    def mouseDoubleClickEvent(self, event) -> None:
        event.accept()

    def _paint_selection(self, painter: QPainter) -> None:
        if not self.isSelected():
            return
        anchored = QColor(41, 158, 92)
        free = QColor(58, 110, 165)
        pen = QPen(anchored if self.model.anchored else free, 0.35,
                   Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(nivel_bounds_mm(self.model))

    def paint(self, painter, option, widget=None) -> None:
        paint_nivel_mm(painter, self.model)
        self._paint_selection(painter)


class CotaAngularCanvasItem(_SheetItem):
    """An angular dimension on the canvas: the vertex is the item's
    position; dragging near the arc's middle changes its radius."""

    def size_mm(self):
        return (self.model.w_mm, self.model.h_mm)

    def _arc_mid(self) -> tuple[float, float]:
        import math as _math
        a0, sweep = self.model.angles()
        am = a0 + sweep / 2.0
        R = self.model.radius_mm
        return (R * _math.cos(am), R * _math.sin(am))

    def boundingRect(self) -> QRectF:
        m = self.model
        reach = max(m.radius_mm + m.offset_mm + m.text_mm * 2.5,
                    abs(m.ax_mm), abs(m.ay_mm), abs(m.bx_mm), abs(m.by_mm))
        pad = 3.0
        return QRectF(-reach - pad, -reach - pad,
                      2 * (reach + pad), 2 * (reach + pad))

    def shape(self):
        import math as _math
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        m = self.model
        R = max(m.radius_mm, 1.0)
        a0, sweep = m.angles()
        lines = QPainterPath()
        for px, py in ((m.ax_mm, m.ay_mm), (m.bx_mm, m.by_mm)):
            length = _math.hypot(px, py)
            if length < 1e-9:
                continue
            reach = max(length, R + 1.2)
            lines.moveTo(0, 0)
            lines.lineTo(px / length * reach, py / length * reach)
        rect = QRectF(-R, -R, 2 * R, 2 * R)
        lines.arcMoveTo(rect, -_math.degrees(a0))
        lines.arcTo(rect, -_math.degrees(a0), -_math.degrees(sweep))
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * _HANDLE_MM)
        path = stroker.createStroke(lines)
        am = a0 + sweep / 2.0
        d = R + m.offset_mm + m.text_mm * 0.75
        w = len(m.label()) * m.text_mm * 0.7 + 2.0
        path.addRect(QRectF(d * _math.cos(am) - w / 2,
                            d * _math.sin(am) - m.text_mm * 0.8, w,
                            m.text_mm * 1.6))
        return path

    def _on_resize_handle(self, pos: QPointF) -> bool:
        return False

    def _on_radius_handle(self, pos: QPointF) -> bool:
        mx, my = self._arc_mid()
        return abs(pos.x() - mx) <= _HANDLE_MM and abs(pos.y() - my) <= _HANDLE_MM

    def hoverMoveEvent(self, event) -> None:
        if not getattr(self.model, "locked", False) and \
                self._on_radius_handle(event.pos()):
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.unsetCursor()
        super(_SheetItem, self).hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._press_state = {k: getattr(self.model, k)
                             for k in ("x_mm", "y_mm", "radius_mm")}
        self._radius_drag = (not getattr(self.model, "locked", False)
                             and self._on_radius_handle(event.pos()))
        if self._radius_drag:
            event.accept()
            self._select_on_press(event)
            return
        QGraphicsItem.mousePressEvent(self, event)

    def mouseMoveEvent(self, event) -> None:
        if getattr(self, "_radius_drag", False):
            import math as _math
            self.prepareGeometryChange()
            self.model.radius_mm = max(2.0, _math.hypot(event.pos().x(),
                                                        event.pos().y()))
            self.update()
            return
        QGraphicsItem.mouseMoveEvent(self, event)

    def mouseReleaseEvent(self, event) -> None:
        was = getattr(self, "_radius_drag", False)
        self._radius_drag = False
        QGraphicsItem.mouseReleaseEvent(self, event)
        if self._press_state is None:
            return
        current = {k: getattr(self.model, k) for k in self._press_state}
        if current != self._press_state:
            self.composer.push_geometry_edit(self.model, current,
                                             self._press_state)
        self._press_state = None
        if was:
            self.composer.on_item_geometry(self, final=True)

    def paint(self, painter, option, widget=None) -> None:
        paint_cota_angular_mm(painter, self.model)
        self._paint_selection(painter)


class CotaRadialCanvasItem(_SheetItem):
    """A radius / diameter dimension on the canvas: the CENTRE is the
    item's position, and dragging the arc end turns it and resizes it —
    the two things a drafter adjusts, since the value follows the arc."""

    def size_mm(self):
        return (self.model.w_mm, self.model.h_mm)

    def _arc_end(self) -> tuple[float, float]:
        ux, uy = self.model.heading()
        r = self.model.radius_mm
        return (ux * r, uy * r)

    def boundingRect(self) -> QRectF:
        m = self.model
        tx, ty = m.tail_end()
        reach = max(m.radius_mm, abs(tx), abs(ty)) + m.text_mm * 2.0 + 4.0
        return QRectF(-reach, -reach, 2 * reach, 2 * reach)

    def shape(self):
        import math as _math
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        m = self.model
        (ax, ay), (bx, by) = m.line_points()
        tx, ty = m.tail_end()
        lines = QPainterPath()
        lines.moveTo(ax, ay)
        lines.lineTo(bx, by)
        lines.lineTo(tx, ty)
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * _HANDLE_MM)
        path = stroker.createStroke(lines)
        lx, ly = m.text_anchor()
        w = m.label_width_mm()
        deg = readable_deg(*m.heading())
        box = QPainterPath()
        box.addRect(QRectF(-w / 2, -m.offset_mm - m.text_mm * 1.4,
                           w, m.text_mm * 1.7))
        path.addPath(QTransform().translate(lx, ly).rotate(deg).map(box))
        return path

    def _on_resize_handle(self, pos: QPointF) -> bool:
        return False

    def _on_arc_handle(self, pos: QPointF) -> bool:
        ex, ey = self._arc_end()
        return (abs(pos.x() - ex) <= _HANDLE_MM
                and abs(pos.y() - ey) <= _HANDLE_MM)

    def hoverMoveEvent(self, event) -> None:
        if not getattr(self.model, "locked", False) and \
                self._on_arc_handle(event.pos()):
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.unsetCursor()
        super(_SheetItem, self).hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._press_state = {k: getattr(self.model, k)
                             for k in ("x_mm", "y_mm", "radius_mm",
                                       "angle_deg")}
        self._arc_drag = (not getattr(self.model, "locked", False)
                          and self._on_arc_handle(event.pos()))
        if self._arc_drag:
            event.accept()
            self._select_on_press(event)
            return
        QGraphicsItem.mousePressEvent(self, event)

    def mouseMoveEvent(self, event) -> None:
        if getattr(self, "_arc_drag", False):
            import math as _math
            self.prepareGeometryChange()
            x, y = event.pos().x(), event.pos().y()
            self.model.radius_mm = max(1.0, _math.hypot(x, y))
            self.model.angle_deg = _math.degrees(_math.atan2(y, x))
            self.update()
            return
        QGraphicsItem.mouseMoveEvent(self, event)

    def mouseReleaseEvent(self, event) -> None:
        was = getattr(self, "_arc_drag", False)
        self._arc_drag = False
        QGraphicsItem.mouseReleaseEvent(self, event)
        if self._press_state is None:
            return
        current = {k: getattr(self.model, k) for k in self._press_state}
        if current != self._press_state:
            self.composer.push_geometry_edit(self.model, current,
                                             self._press_state)
        self._press_state = None
        if was:
            self.composer.on_item_geometry(self, final=True)

    def mouseDoubleClickEvent(self, event) -> None:
        self.composer.edit_cota_text(self)
        event.accept()

    def paint(self, painter, option, widget=None) -> None:
        paint_cota_radial_mm(painter, self.model)
        self._paint_selection(painter)


class CotaCanvasItem(_SheetItem):
    def mouseDoubleClickEvent(self, event) -> None:
        # Double-click a dimension to edit its text.
        self.composer.edit_cota_text(self)
        event.accept()

    _sep_dragging = False

    def size_mm(self):
        return self.model.w_mm, self.model.h_mm

    _text_dragging = False

    def hoverMoveEvent(self, event) -> None:
        if not getattr(self.model, "locked", False) and (
                self._on_sep_handle(event.pos())
                or self._on_resize_handle(event.pos())
                or self._label_path().contains(event.pos())):
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.unsetCursor()
        super(_SheetItem, self).hoverMoveEvent(event)

    def _line_mid(self) -> tuple[float, float]:
        (ax, ay), (bx, by) = self.model.line_points()
        return ((ax + bx) / 2, (ay + by) / 2)

    def shape(self):
        """Hit area = the drawn lines (extension, dimension, label strip)
        with a few mm of slack — not the bounding box, which for a long
        oblique cota covers half the sheet and steals every click meant for
        the small cotas inside it (Marco, 2026-09-02).

        The slack is a few SCREEN pixels (at most the old 3 mm) and stops
        square at the line's ends: 3 mm of paper on every side, capped
        past each end, buried a short cota of a chain under its
        neighbours' slack at any zoom, so it could not be picked."""
        from PySide6.QtGui import QPainterPath, QPainterPathStroker
        m = self.model
        p0, p1 = QPointF(0.0, 0.0), QPointF(m.dx_mm, m.dy_mm)
        (a2x, a2y), (b2x, b2y) = m.line_points()
        a2, b2 = QPointF(a2x, a2y), QPointF(b2x, b2y)
        import math as _math
        slack = self._hit_slack_mm()
        lines = QPainterPath()
        segs = [(a2, b2)]
        # The extension lines stop short of the dimension line: the next
        # cota of a chain SHARES them, so near the line they would hand the
        # click to whichever of the two is on top.
        for p, foot in ((p0, a2), (p1, b2)):
            ln = _math.hypot(foot.x() - p.x(), foot.y() - p.y())
            if ln > 2 * slack:
                k = (ln - 2 * slack) / ln
                segs.append((p, QPointF(p.x() + (foot.x() - p.x()) * k,
                                        p.y() + (foot.y() - p.y()) * k)))
        tail = m.text_tail()
        if tail is not None:
            segs.append((QPointF(*tail[0]), QPointF(*tail[1])))
        for a, b in segs:
            lines.moveTo(a)
            lines.lineTo(b)
        stroker = QPainterPathStroker()
        stroker.setWidth(2.0 * slack)
        stroker.setCapStyle(Qt.FlatCap)
        path = stroker.createStroke(lines)
        path.addPath(self._label_path())
        return path

    #: How far from its lines a press still picks a cota, on screen.
    _HIT_SLACK_PX = 6.0

    def _hit_slack_mm(self) -> float:
        views = self.scene().views() if self.scene() is not None else []
        if not views:
            return _HANDLE_MM
        px = self._HIT_SLACK_PX / max(views[0].transform().m11(), 1e-6)
        return min(_HANDLE_MM, px)

    def _label_path(self):
        """The label's strip in item space — what a press must hit to drag
        the TEXT alone («click and drag it by its selection box»),
        as opposed to the lines, which drag the whole cota."""
        from PySide6.QtGui import QPainterPath, QTransform
        m = self.model
        # the words themselves: a strip the whole line long, and a text
        # height past each end, covered the next cota of a chain
        w = len(m.label()) * m.text_mm * 0.62 + 2.0
        strip = QPainterPath()
        pos = getattr(m, "text_pos", "above") or "above"
        lx, ly = cota_label_anchor(m)
        if pos in ("aside", "aside_below"):
            ox, oy, deg, tw, th = cota_aside_frame(m)
            strip.addRect(QRectF(-tw / 2 - 1.0, -th / 2 - 1.0,
                                 tw + 2.0, th + 2.0))
            t = QTransform().translate(lx + ox, ly + oy).rotate(deg)
            return t.map(strip)
        pos, deg = cota_text_layout(m)
        if pos == "below":
            strip.addRect(QRectF(-w / 2, -1.0, w,
                                 m.offset_mm + m.text_mm * 1.3 + 2.0))
        elif pos == "centered":
            strip.addRect(QRectF(-w / 2, -m.text_mm * 0.8, w,
                                 m.text_mm * 1.6))
        else:
            strip.addRect(QRectF(-w / 2, -m.offset_mm - m.text_mm * 1.3 - 1.0,
                                 w, m.offset_mm + m.text_mm * 1.3 + 2.0))
        t = QTransform().translate(lx, ly).rotate(deg)
        return t.map(strip)

    def boundingRect(self) -> QRectF:
        import math as _math
        m = self.model
        pad = m.offset_mm + m.text_mm + 4
        if (getattr(m, "text_pos", "") or "") in ("aside", "aside_below"):
            pad += cota_aside_frame(m)[3]        # the label box stands off
        if not cota_label_is_automatic(m):
            # the label may sit outside an end or wherever it was dragged
            lx, ly = cota_label_anchor(m)
            mx, my = self._line_mid()
            pad += _math.hypot(lx - mx, ly - my) + \
                len(m.label()) * m.text_mm * 0.62 + 2.0
        (a2x, a2y), (b2x, b2y) = m.line_points()
        xs = [0.0, m.dx_mm, a2x, b2x]
        ys = [0.0, m.dy_mm, a2y, b2y]
        tail = m.text_tail()
        if tail is not None:
            xs += [tail[0][0], tail[1][0]]
            ys += [tail[0][1], tail[1][1]]
        return QRectF(min(xs) - pad, min(ys) - pad,
                      max(xs) - min(xs) + 2 * pad,
                      max(ys) - min(ys) + 2 * pad)

    def _on_resize_handle(self, pos: QPointF) -> bool:
        return (abs(pos.x() - self.model.dx_mm) <= _HANDLE_MM
                and abs(pos.y() - self.model.dy_mm) <= _HANDLE_MM)

    def _on_sep_handle(self, pos: QPointF) -> bool:
        mx, my = self._line_mid()
        return (abs(pos.x() - mx) <= _HANDLE_MM
                and abs(pos.y() - my) <= _HANDLE_MM)

    #: Whether the press has travelled the platform's drag distance yet.
    _drag_armed = True

    def _past_drag_distance(self, event) -> bool:
        """A press only becomes a drag once the pointer has travelled the
        system's drag distance. Before, the first pixel of a hand's
        jitter moved the cota — the sheet's magnet could then pull it
        2 mm — and the release took that for a move by hand and broke the
        anchor; on the text it left a hand offset, so the label no longer
        sat in its automatic spot."""
        if not self._drag_armed:
            travel = (event.screenPos()
                      - event.buttonDownScreenPos(Qt.LeftButton))
            self._drag_armed = travel.manhattanLength() >= _drag_px()
        return self._drag_armed

    def mouseMoveEvent(self, event) -> None:
        if not self._past_drag_distance(event):
            event.accept()
            return
        if self._text_dragging:
            # The text box goes where the mouse takes it; the
            # dimension line stays.
            p0, dx0, dy0 = self._text_drag_origin
            self.prepareGeometryChange()
            self.model.text_dx_mm = dx0 + (event.pos().x() - p0.x())
            self.model.text_dy_mm = dy0 + (event.pos().y() - p0.y())
            self.update()
            return
        if self._sep_dragging:
            self.prepareGeometryChange()
            self.model.sep_mm = self._dragged_sep(event.pos())
            self.update()
            return
        if self._resizing:
            self.prepareGeometryChange()
            self.model.dx_mm, self.model.dy_mm = self._snap_end(event.pos())
            self.update()
            return
        super(_SheetItem, self).mouseMoveEvent(event)

    def _dragged_sep(self, pos) -> float:
        """The sep the line handle dragged to *pos* (item space) gives —
        onto a parallel cota's line when it passes near one, as when the
        cota was drawn; the snap dot shows which."""
        m = self.model
        if m.axis == "h":                # the line only moves up and down
            frame = (1.0, 0.0, 0.0, 1.0)
        elif m.axis == "v":
            frame = (0.0, 1.0, 1.0, 0.0)
        else:
            nx, ny = m.normal()
            frame = (ny, -nx, nx, ny)
        o = self.pos()
        views = self.scene().views() if self.scene() is not None else []
        comp = getattr(self.composer, "comp", None)
        if not views or comp is None:
            return (pos.x() * frame[2] + pos.y() * frame[3])
        view = views[0]
        thr = 7.0 / max(view.transform().m11(), 1e-6)
        sep, dot = snap_sep_to_cotas(
            (o.x(), o.y()), frame, (o.x() + pos.x(), o.y() + pos.y()),
            getattr(comp, "cotas", None) or (), thr, exclude=m)
        if hasattr(view, "_show_snap_marker"):
            if dot is not None:
                view._show_snap_marker(*dot)
            else:
                view._clear_snap_marker()
        return sep

    def _snap_end(self, pos) -> tuple:
        """The dragged measured point, snapped to the views' geometry the
        way the cota tool snaps (~7 px on screen) — what lets a point
        dragged off the model go back ON it and anchor again (#1053).
        Remembers the hit for the release; item coordinates in and out."""
        self._end_hit = None
        snap = getattr(self.composer, "nearest_snap_point", None)
        views = self.scene().views() if self.scene() is not None else []
        if not callable(snap) or not views:
            return pos.x(), pos.y()
        thr = 7.0 / max(views[0].transform().m11(), 1e-6)
        o = self.pos()
        hit = snap(o.x() + pos.x(), o.y() + pos.y(), thr)
        if hit is None or hit[3] is None:
            return pos.x(), pos.y()
        self._end_hit = hit
        return hit[0] - o.x(), hit[1] - o.y()

    def _reanchor(self) -> None:
        """A measured point dragged back onto the model anchors the cota
        again (#1053): the dragged end snapped to a view's geometry and the
        other end sits on that same view's geometry too — the rule a new
        cota is anchored by. Drawn as the green handles again."""
        hit_b = getattr(self, "_end_hit", None)
        self._end_hit = None
        snap = getattr(self.composer, "nearest_snap_point", None)
        if hit_b is None or not callable(snap):
            return
        m = self.model
        frame = hit_b[3]
        views = self.scene().views() if self.scene() is not None else []
        thr = (7.0 / max(views[0].transform().m11(), 1e-6) if views
               else 1e-3)
        hit_a = snap(m.x_mm, m.y_mm, thr)        # the end left in place
        if hit_a is None or hit_a[3] is not frame:
            return
        if (hit_a[0], hit_a[1]) != (m.x_mm, m.y_mm):
            # onto its point, the dragged end staying where it snapped
            bx, by = m.x_mm + m.dx_mm, m.y_mm + m.dy_mm
            self.prepareGeometryChange()
            m.x_mm, m.y_mm = hit_a[0], hit_a[1]
            m.dx_mm, m.dy_mm = bx - m.x_mm, by - m.y_mm
            self._nudging = True             # exact: no magnetic snap
            try:
                self.setPos(m.x_mm, m.y_mm)
            finally:
                self._nudging = False
        if not frame.uid:
            import uuid
            frame.uid = uuid.uuid4().hex
        m.anchor_uid = frame.uid
        m.a_world = list(hit_a[2])
        m.b_world = list(hit_b[2])
        follow = getattr(self.composer, "_follow_anchor", None)
        if callable(follow):
            follow(m, "a_world")
            follow(m, "b_world")

    def mousePressEvent(self, event) -> None:
        note = getattr(self.composer, "note_drag_start", None)
        if note is not None:
            note()
        self._drag_armed = False
        self._press_state = {k: getattr(self.model, k, 0.0)
                             for k in ("x_mm", "y_mm", "dx_mm", "dy_mm",
                                       "sep_mm", "anchor_uid", "a_world",
                                       "b_world", "text_dx_mm",
                                       "text_dy_mm")}
        locked = getattr(self.model, "locked", False)
        self._sep_dragging = (not locked
                              and self._on_sep_handle(event.pos()))
        self._resizing = (not locked and not self._sep_dragging
                          and self._on_resize_handle(event.pos()))
        self._text_dragging = (not locked and not self._sep_dragging
                               and not self._resizing
                               and self._label_path().contains(event.pos()))
        if self._text_dragging:
            self._text_drag_origin = (
                QPointF(event.pos()),
                float(getattr(self.model, "text_dx_mm", 0.0) or 0.0),
                float(getattr(self.model, "text_dy_mm", 0.0) or 0.0))
        if self._sep_dragging or self._resizing or self._text_dragging:
            event.accept()
            self._select_on_press(event)
            return
        super(_SheetItem, self).mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._sep_dragging and self.scene() is not None:
            for view in self.scene().views():
                if hasattr(view, "_clear_snap_marker"):
                    view._clear_snap_marker()      # the line's snap dot
        self._sep_dragging = False
        self._text_dragging = False
        # Moving the cota or one of its measured points BY HAND means the
        # user wants it off the geometry: break the model anchor (the next
        # reprojection would otherwise snap it right back). Undoable — the
        # anchor fields ride in the same _press_state snapshot.
        if self._press_state is not None and self.model.anchored:
            moved = any(getattr(self.model, k) != self._press_state[k]
                        for k in ("x_mm", "y_mm", "dx_mm", "dy_mm"))
            if moved:
                self.model.anchor_uid = ""
                self.model.a_world = None
                self.model.b_world = None
        if self._press_state is not None and self._resizing:
            self._reanchor()
        super().mouseReleaseEvent(event)

    def _paint_selection(self, painter: QPainter) -> None:
        if not self.isSelected():
            return
        anchored = QColor(41, 158, 92)       # green: tied to the model
        free = QColor(58, 110, 165)          # blue: paper-only points
        painter.setBrush(QBrush(anchored if self.model.anchored else free))
        painter.setPen(Qt.NoPen)
        mx, my = self._line_mid()
        for px, py in ((0.0, 0.0), (self.model.dx_mm, self.model.dy_mm),
                       (mx, my)):
            painter.drawRect(QRectF(px - 1.2, py - 1.2, 2.4, 2.4))

    def paint(self, painter, option, widget=None) -> None:
        paint_cota_mm(painter, self.model)
        self._paint_selection(painter)


def _drag_px() -> int:
    """How far the pointer must travel for a press to count as a drag —
    the platform's own setting (10 px by default)."""
    from PySide6.QtWidgets import QApplication
    return max(4, QApplication.startDragDistance())


class _CotaGhostItem(QGraphicsItem):
    """Preview-only cota of a chain run: painted exactly like a placed cota
    (paint_cota_mm), half transparent, deaf to the mouse. Lives as a child
    of the canvas preview item, so every place that drops the preview
    drops it too."""

    def __init__(self, model, parent=None) -> None:
        super().__init__(parent)
        self.model = model
        self.setPos(model.x_mm, model.y_mm)
        self.setOpacity(0.55)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setAcceptHoverEvents(False)

    def boundingRect(self) -> QRectF:
        m = self.model
        (ax, ay), (bx, by) = m.line_points()
        xs = (0.0, m.dx_mm, ax, bx)
        ys = (0.0, m.dy_mm, ay, by)
        pad = 12.0 * float(getattr(m, "text_mm", 2.5) or 2.5) + 5.0
        return QRectF(min(xs) - pad, min(ys) - pad,
                      max(xs) - min(xs) + 2 * pad,
                      max(ys) - min(ys) + 2 * pad)

    def paint(self, painter, option, widget=None) -> None:
        paint_cota_mm(painter, self.model)


#: What the «Views and sheets» panel drags: scene names, one per line.
SCENE_MIME = "application/x-ingetrazo-scene"


def sheet_wheel_zooms() -> bool:
    """Whether the wheel zooms the sheet (#83, the default since 0.6.6) or
    scrolls it, as before (Preferences ▸ Navigation ▸ Mouse)."""
    from PySide6.QtCore import QSettings
    return str(QSettings().value("nav/sheet_wheel_zooms", "1")) != "0"


def wheel_inverted() -> bool:
    """«Invert mouse wheel zoom», the same for the sheet as for the model."""
    from PySide6.QtCore import QSettings
    return str(QSettings().value("nav/invert_wheel", "0")) != "0"


class ComposerCanvasView(QGraphicsView):
    """The page view: placement clicks/drags for the left-toolbar tools,
    live mm cursor readout, Ctrl+wheel zoom (QGIS habits). A scene dragged
    from the «Views and sheets» panel lands as a view where it is dropped.
    """

    def drawBackground(self, painter, rect) -> None:
        # The sheet fields ({proyecto}, {hoja}…) read one module-wide
        # context, and another composer window — or a thumbnail or print
        # of another sheet — may have pointed it elsewhere since: every
        # repaint of this canvas reads this window's own sheet. (A second
        # window's timer firing in between left a text showing the other
        # sheet's title-block row, and an edit of this one's never showed.)
        comp = getattr(getattr(self, "composer", None), "comp", None)
        if comp is not None:
            try:
                self.composer._set_field_context(comp)
            except (AttributeError, RuntimeError):  # mid-construction/teardown
                pass
        super().drawBackground(painter, rect)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(SCENE_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(SCENE_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        data = event.mimeData()
        if not data.hasFormat(SCENE_MIME):
            super().dropEvent(event)
            return
        names = [n for n in bytes(data.data(SCENE_MIME)).decode(
            "utf-8").splitlines() if n]
        pos = self.mapToScene(event.position().toPoint())
        for i, name in enumerate(names):
            self.composer.place_scene_at(name, pos.x() + 12.0 * i,
                                         pos.y() + 12.0 * i)
        event.acceptProposedAction()

    def __init__(self, canvas, composer) -> None:
        super().__init__(canvas)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        # Always-on scroll bars: the page pans at every zoom (update_pan_range),
        # and a bar that came and went would resize the viewport under it.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.composer = composer
        self.setMouseTracking(True)
        self._drag_start = None
        self._press_vp = None          # viewport px of the press (click vs drag)
        self._ignore_release = False   # release of a finishing second click
        self._second_pt = None         # cota: measured points fixed, placing
        self._preview = None           #       the dimension line (sep phase)
        #: Shift during a cota gesture straightens it: "" aligned, "h", "v".
        #: STICKY until the cota is placed or dropped — Rafael lost one by
        #: letting Shift go a moment early, and the panel can still change
        #: it afterwards, so there is nothing to gain by forgetting it.
        self._cota_axis = ""
        self._chain_axis = ""
        self._rad_centre = None        # radius / diameter: the centre clicked
        self._snap_marker = None       # green dot over a frame vertex/edge
        self._last_hit = None          # richest snap hit of the last _snapped
        self._hit_a = None             # snap hits of the two measured points
        self._chain_pts: list = []     # chain dimensions: (QPointF, hit) so far
        self._chain_sep = None         # the chain's line offset once fixed
        self._last_raw = None          # last cursor position (scene mm)
        self._chain_cotas: list = []   # the cotas placed by this chain
        self._hit_b = None             # (world anchors for the cota)
        self._pan_last = None          # viewport px while panning the sheet
        self._ang_pts: list = []       # angular cota: vertex, A, B (page mm)
        self._band_start = None        # box selection: scene mm of the press
        self._band_vp = None           #   …and its viewport px (click vs box)
        self._band_item = None         #   the rubber band drawn while dragging
        self._band_mods = Qt.NoModifier
        self._band_zoom = False        #   the band belongs to Zoom Window
        self._zoom_last = None         # viewport px while the Zoom tool drags
        self._zoom_anchor_vp = None    #   …and where it pressed
        # Tools that define a segment/rectangle take EITHER a drag or two
        # clicks (click the first vertex, move, click the second) — the
        # click-click habit of the model's dimension tool must work here too.
        self._two_point = {m for m, _i, _t, drag in composer.TOOLS if drag}

    #: Tools that draw OVER the model views and deserve geometry snapping.
    #: Frames, text blocks, images etc. place freely — computing the snap
    #: set for them froze the composer on photogrammetry-scale models.
    _GEOM_SNAP_TOOLS = frozenset(
        ("cota", "cota_cadena", "cota_base", "cota_ang", "cota_radio",
         "linea", "flecha",
         "terreno", "rect", "elipse", "poligono", "etiqueta", "nivel"))

    #: Tools whose second point Shift locks to the horizontal or the
    #: vertical through the first (Marco, 2026-09-08: «cuando acote para
    #: sacar una distancia me gustaría que apretando Shift me restrinja de
    #: forma ortogonal» — AutoCAD's Ortho, an axis lock).
    _ORTHO_TOOLS = frozenset(("linea", "flecha", "terreno"))
    _LINE_PREVIEW_TOOLS = frozenset(("linea", "flecha", "terreno", "cota"))

    #: Tools whose Shift forces the DIMENSION straight instead of moving
    #: the point: the second point stays on the geometry it snapped to and
    #: the cota measures only its horizontal or vertical part, with
    #: extension lines of different lengths (AutoCAD's DIMLINEAR). Moving
    #: the point instead threw the snap away and left the measurement to
    #: the eye — Rafael, 41:30: «me lo hizo inclinado porque seguramente
    #: solté yo el shift antes de tiempo… software técnico: a ojo no».
    _STRAIGHT_TOOLS = frozenset(("cota", "cota_cadena", "cota_base"))

    #: The two tools that keep placing cotas off one gesture: AutoCAD's
    #: DIMCONTINUE, each from the LAST point on one line, and DIMBASELINE,
    #: each from the FIRST, stacked a row further out. Same state, same
    #: clicks; the only difference is which point they measure from.
    _RUN_TOOLS = frozenset(("cota_cadena", "cota_base"))

    def _ortho_anchor(self):
        """The fixed point the cursor is measured from while a segment is
        being drawn, or ``None`` when Shift has nothing to lock to (no
        first point yet, or the cursor is placing a dimension line's
        offset — locking that would fight the separation)."""
        mode = self.composer.tool_mode
        if mode not in self._ORTHO_TOOLS:
            return None
        if self._drag_start is not None and self._second_pt is None:
            return self._drag_start
        return None

    def _straighten(self, a, b, mods) -> str:
        """Shift while a cota is being drawn: force the dimension straight
        along whichever of the two axes the points are further apart on,
        and remember it. It replaces the old lock of the POINT — the point
        keeps its snap, and only the MEASUREMENT is projected, which is
        what makes the cota exact instead of «a ojo»."""
        if mods & Qt.ShiftModifier and a is not None and b is not None:
            dx, dy = abs(b.x() - a.x()), abs(b.y() - a.y())
            return "h" if dx >= dy else "v"
        return ""

    def _run_axis(self, pos, mods) -> str:
        """Axis of a chain / baseline run for the cursor at *pos*. Once the
        run's dimension line is placed it is fixed — every cota of the run
        sits on that one line (a run placed free still lets Shift straighten
        one segment, live). Before that, Shift decides it live and its
        release frees it: from the first point by the cursor's direction,
        while the offset is chosen by where the cursor is pulled out (as
        DIMLINEAR: above/below = horizontal, left/right = vertical)."""
        pts = self._chain_pts
        if not pts:
            return self._chain_axis
        if self._chain_sep is not None:
            first = self._chain_cotas[0] if self._chain_cotas else None
            fixed = getattr(first, "axis", "") if first is not None else ""
            if fixed in ("h", "v"):
                return fixed
            return (self._straighten(pts[-1][0], pos, mods)
                    if mods & Qt.ShiftModifier else "")
        if not (mods & Qt.ShiftModifier):
            return ""
        if len(pts) < 2:
            return self._straighten(pts[-1][0], pos, mods)
        a, b = pts[0][0], pts[1][0]
        x0, x1 = sorted((a.x(), b.x()))
        y0, y1 = sorted((a.y(), b.y()))
        out_x = max(x0 - pos.x(), pos.x() - x1, 0.0)
        out_y = max(y0 - pos.y(), pos.y() - y1, 0.0)
        if out_y > out_x:
            return "h"
        if out_x > out_y:
            return "v"
        return self._chain_axis or self._straighten(a, b, mods)

    def _straighten_at(self, a, b, pos, mods) -> str:
        """Shift once both points are down: the CURSOR picks the direction,
        as AutoCAD's DIMLINEAR does (#104). Pulled out above or below the
        two points the cota measures horizontally, out to the left or the
        right it measures vertically — so a cota can go from one to the
        other, which judging by the points alone never allowed. Diagonally
        out (as far out one way as the other) keeps what it had."""
        if not (mods & Qt.ShiftModifier) or a is None or b is None:
            return ""
        x0, x1 = sorted((a.x(), b.x()))
        y0, y1 = sorted((a.y(), b.y()))
        out_x = max(x0 - pos.x(), pos.x() - x1, 0.0)
        out_y = max(y0 - pos.y(), pos.y() - y1, 0.0)
        if out_y > out_x:
            return "h"
        if out_x > out_y:
            return "v"
        return self._cota_axis or self._straighten(a, b, mods)

    @staticmethod
    def _line_ends(a, b, sep: float, axis: str):
        """The dimension LINE's two ends in PAGE mm — the view's mirror of
        ``CotaItem.line_points``, for previews before the item exists."""
        import math as _math
        if axis == "h":
            return QPointF(a.x(), a.y() + sep), QPointF(b.x(), a.y() + sep)
        if axis == "v":
            return QPointF(a.x() + sep, a.y()), QPointF(a.x() + sep, b.y())
        dx, dy = b.x() - a.x(), b.y() - a.y()
        ln = _math.hypot(dx, dy)
        nx, ny = ((-dy / ln, dx / ln) if ln > 1e-9 else (0.0, -1.0))
        return (QPointF(a.x() + nx * sep, a.y() + ny * sep),
                QPointF(b.x() + nx * sep, b.y() + ny * sep))

    def _constrain(self, pos, mods):
        """*pos* locked to the horizontal or the vertical through the
        anchor (whichever the cursor is closer to) while Shift is held,
        or gently snapped to an axis when near it without a model snap.
        Snapping runs first, so a snapped point still lands on the
        locked axis."""
        a = self._ortho_anchor()
        if a is None:
            return pos
        dx, dy = pos.x() - a.x(), pos.y() - a.y()
        if mods & Qt.ShiftModifier:
            if abs(dx) >= abs(dy):
                return QPointF(pos.x(), a.y())
            return QPointF(a.x(), pos.y())
        if self._last_hit is None:
            if abs(dy) <= _SNAP_MM and abs(dx) > _SNAP_MM:
                return QPointF(pos.x(), a.y())
            if abs(dx) <= _SNAP_MM and abs(dy) > _SNAP_MM:
                return QPointF(a.x(), pos.y())
        return pos

    def _snap_thr_mm(self) -> float:
        """The snap radius in page mm: ~7 px on screen at the current zoom."""
        return 7.0 / max(self.transform().m11(), 1e-6)

    def _snapped(self, pos):
        """Snap *pos* (scene mm) to the nearest frame geometry point when a
        drawing tool is armed. Returns (QPointF, hit). Threshold scales with
        zoom so it's ~7 px on screen."""
        from PySide6.QtCore import QPointF
        if self.composer.tool_mode not in self._GEOM_SNAP_TOOLS:
            self._last_hit = None
            return pos, False
        if self._second_pt is not None:
            # sep phase: the points are fixed; the dimension line goes where
            # the cursor says — snapping would fight the offset.
            self._clear_snap_marker()
            return pos, False
        thr_mm = self._snap_thr_mm()
        hit = self.composer.nearest_snap_point(pos.x(), pos.y(), thr_mm)
        self._last_hit = hit
        if hit is None:
            self._clear_snap_marker()
            return pos, False
        self._show_snap_marker(hit[0], hit[1],
                               on_edge=getattr(hit, "on_edge", False))
        return QPointF(hit[0], hit[1]), True

    #: The snap dot's radius ON SCREEN — it must not grow with the zoom
    #: (Marco, 2026-09-08: «cuando me pongo en una esquina del dibujo el
    #: círculo verde es enorme, cuando estaba lejos estaba bien»).
    _SNAP_DOT_PX = 4.5

    def _show_snap_marker(self, x, y, on_edge: bool = False):
        from PySide6.QtGui import QBrush
        if self._snap_marker is None:
            pen = QPen(QColor(255, 255, 255), 0.0)   # cosmetic: 1 px always
            self._snap_marker = self.scene().addEllipse(QRectF(), pen)
            self._snap_marker.setZValue(100001)
        # Green on a point; along an edge, the red «on edge» of the 3D view.
        self._snap_marker.setBrush(QBrush(
            QColor(219, 56, 69) if on_edge else QColor(41, 158, 92)))
        r = self._SNAP_DOT_PX / max(self.transform().m11(), 1e-6)
        self._snap_marker.setRect(QRectF(x - r, y - r, 2 * r, 2 * r))

    def _clear_snap_marker(self):
        if self._snap_marker is not None:
            self.scene().removeItem(self._snap_marker)
            self._snap_marker = None

    #: Strip of the page that always stays in view when panning to the limit.
    _KEEP_MM = 20.0

    def update_pan_range(self) -> None:
        """Let the page be panned anywhere, as in any CAD program: the
        scrollable area is the page grown by the viewport on every side, so
        the wheel and the middle button pan even when the whole sheet fits
        the window (Marco, 2026-09-07: «cuando hago pan con la rueda no
        hace, solo cuando la hoja es muy grande»). A 20 mm strip of the page
        always stays in view, so it cannot be lost off-screen."""
        comp = getattr(self.composer, "comp", None)
        if comp is None or not hasattr(comp, "page_size_mm"):
            return                                   # stub composers (tests)
        if getattr(self, "_pan_range_busy", False):
            return
        # Reentrancy guard: setSceneRect can move the scroll bars, which
        # resizes the viewport, which lands back here — with as-needed scroll
        # bars that oscillated until the stack blew (a segfault in
        # fitInView). The bars are also pinned always-on in __init__ so the
        # viewport's size never depends on the range we are computing.
        self._pan_range_busy = True
        try:
            pw, ph = comp.page_size_mm()
            scale = max(self.transform().m11(), 1e-6)
            ex = max(self.viewport().width() / scale - self._KEEP_MM, 0.0)
            ey = max(self.viewport().height() / scale - self._KEEP_MM, 0.0)
            rect = QRectF(-ex, -ey, pw + 2 * ex, ph + 2 * ey)
            if rect == self.sceneRect():
                return
            centre = self.mapToScene(self.viewport().rect().center())
            self.setSceneRect(rect)
            self.centerOn(centre)                    # the view does not jump
        finally:
            self._pan_range_busy = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.update_pan_range()

    def wheelEvent(self, event) -> None:
        edit = getattr(self.composer, "view_edit_item", None)
        if edit is not None:
            pos = self.mapToScene(event.position().toPoint())
            if edit.sceneBoundingRect().contains(pos):
                steps = event.angleDelta().y() / 120.0
                self.composer.zoom_view_gesture(edit, 1.1 ** steps,
                                                (pos.x(), pos.y()))
                event.accept()
                return
        self._wheel_page(event)

    def _wheel_page(self, event) -> None:
        """The wheel zooms the sheet toward the cursor, as in the model, and
        Ctrl+wheel scrolls it (#83: going back and forth between the two,
        the wheel did opposite things). Preferences ▸ Navigation ▸ Mouse
        gives back the old way round: the wheel scrolls, Ctrl+wheel zooms.
        Shift+wheel and a sideways scroll still move the sheet sideways."""
        dy = event.angleDelta().y()
        ctrl = bool(event.modifiers() & Qt.ControlModifier)
        if (dy and not event.modifiers() & Qt.ShiftModifier
                and ctrl != sheet_wheel_zooms()):
            if wheel_inverted():
                dy = -dy
            f = 1.25 ** (dy / 120.0)
            # Toward the point the wheel turned over: AnchorUnderMouse
            # would take the last mouse MOVE, stale after a click or a
            # wheel turned without moving.
            at = event.position().toPoint()
            under = self.mapToScene(at)
            anchor = self.transformationAnchor()
            self.setTransformationAnchor(QGraphicsView.NoAnchor)
            self.scale(f, f)
            self.setTransformationAnchor(anchor)
            off = self.mapFromScene(under) - at
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() + off.x())
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() + off.y())
            self.composer.update_zoom_label()
            event.accept()
            return
        if ctrl:
            # Scrolling with Ctrl held: the view's own handler would zoom.
            event = QWheelEvent(
                event.position(), event.globalPosition(),
                event.pixelDelta(), event.angleDelta(), event.buttons(),
                event.modifiers() & ~Qt.ControlModifier, event.phase(),
                event.inverted(), event.source())
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:
        edit = getattr(self.composer, "view_edit_item", None)
        if edit is not None:
            pos = self.mapToScene(event.position().toPoint())
            inside = edit.sceneBoundingRect().contains(pos)
            if inside and event.button() in (Qt.LeftButton, Qt.MiddleButton):
                mods = event.modifiers()
                if event.button() == Qt.LeftButton and mods & Qt.ShiftModifier:
                    mode = "rotate"          # Shift+drag turns the drawing
                elif ((event.button() == Qt.MiddleButton
                        or mods & Qt.ControlModifier)
                        and not self.composer.view_is_fixed(edit)):
                    mode = "orbit"
                else:
                    # A Top or a Front stays one: its panel says what it
                    # shows, so the hand only slides it (#82, @pacaeiro)
                    # — and the middle button pans, as on the sheet (#83).
                    mode = "pan"
                self.composer.start_view_drag(
                    edit, pos, event.position().toPoint(),
                    mode == "orbit", mode=mode)
                event.accept()
                return
            if not inside and event.button() == Qt.LeftButton:
                self.composer.end_view_edit()      # click outside = done
        mode = self.composer.tool_mode
        if mode == "estilo" and event.button() == Qt.LeftButton:
            hit = next((it for it in self.items(event.position().toPoint())
                        if isinstance(it, _SheetItem)), None)
            self.composer.format_painter_click(hit)
            event.accept()
            return
        if mode in self._RUN_TOOLS and event.button() == Qt.LeftButton:
            pos, _ = self._snapped(self.mapToScene(event.position().toPoint()))
            if self._chain_pts:
                self._chain_axis = self._run_axis(pos, event.modifiers())
            self._chain_click(pos, self._last_hit)
            event.accept()
            return
        if mode == "cota_radio" and event.button() == Qt.LeftButton:
            raw = self.mapToScene(event.position().toPoint())
            pos, _ = self._snapped(raw)
            kind = ("diameter" if event.modifiers() & Qt.ControlModifier
                    else "radius")
            circ = (self.composer.circle_at(raw.x(), raw.y(),
                                            self._snap_thr_mm())
                    if self._rad_centre is None else None)
            if circ is not None:
                # One click ON the arc: the circle lends its centre and
                # its radius, the click only says which way the line
                # leaves (AutoCAD's DIMRADIUS; Marco, 2026-09-20: «no
                # reconoce el centro de un círculo»).
                import math as _math
                cx, cy, r = circ
                a = _math.atan2(raw.y() - cy, raw.x() - cx)
                self.cancel_placement()
                self.composer.place_radial(
                    (cx, cy), (cx + r * _math.cos(a), cy + r * _math.sin(a)),
                    kind)
            elif self._rad_centre is None:
                self._rad_centre = QPointF(pos)
                self._update_radial_preview(pos)
            else:
                c = self._rad_centre
                self.cancel_placement()
                self.composer.place_radial((c.x(), c.y()),
                                           (pos.x(), pos.y()), kind)
            event.accept()
            return
        if mode == "cota_ang" and event.button() == Qt.LeftButton:
            pos, _ = self._snapped(self.mapToScene(event.position().toPoint()))
            pos = self._ang_step(pos, event.modifiers())
            if len(self._ang_pts) < 3:
                self._ang_pts.append((pos.x(), pos.y()))
                self._update_angular_preview(pos)
            else:
                import math as _math
                v = self._ang_pts[0]
                radius = _math.hypot(pos.x() - v[0], pos.y() - v[1])
                pts = list(self._ang_pts)
                self.cancel_placement()
                self.composer.place_angular(pts[0], pts[1], pts[2], radius)
            event.accept()
            return
        if event.button() == Qt.MiddleButton or (
                event.button() == Qt.LeftButton and mode == "pan"):
            # Pan the sheet: the middle button anywhere, or the Pan tool.
            self._pan_last = event.position().toPoint()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if mode == "zoom" and event.button() == Qt.LeftButton:
            # The model's Zoom tool: drag up / down, about the press point
            # (Marco, 2026-09-20: «en composición de láminas deberíamos
            # colocar un icono de zoom y zoom ventana»).
            self._zoom_last = event.position().toPoint()
            self._zoom_anchor_vp = event.position().toPoint()
            self._zoom_anchor_scene = self.mapToScene(self._zoom_anchor_vp)
            self._zoom_start_scale = self.transform().m11()
            self._zoom_moved = False
            event.accept()
            return
        if mode == "zoom_ventana" and event.button() == Qt.LeftButton:
            self._band_start = self.mapToScene(event.position().toPoint())
            self._band_vp = event.position().toPoint()
            self._band_zoom = True
            event.accept()
            return
        if mode != "select" and event.button() == Qt.LeftButton:
            pos, _ = self._snapped(self.mapToScene(event.position().toPoint()))
            pos = self._constrain(pos, event.modifiers())
            if self._second_pt is not None:
                # Third click of a dimension: fixes the line separation.
                if mode in self._STRAIGHT_TOOLS:
                    self._cota_axis = self._straighten_at(
                        self._drag_start, self._second_pt, pos,
                        event.modifiers()) or self._cota_axis
                self._finish_cota(pos)
                self._ignore_release = True
                event.accept()
                return
            if self._drag_start is not None:
                # Second click of a click-move-click placement finishes it
                # (unless it lands on the first point — keep waiting). The
                # test is in SCENE mm at the current zoom: the user may
                # have panned/zoomed between the clicks, so the first
                # press's viewport pixels mean nothing here.
                thr = 4.0 / max(self.transform().m11(), 1e-6)
                if (abs(pos.x() - self._drag_start.x())
                        + abs(pos.y() - self._drag_start.y())) >= thr:
                    if mode == "cota":
                        self._enter_sep_phase(pos)
                    else:
                        self._finish_placement(pos)
                    self._ignore_release = True
                event.accept()
                return
            self._drag_start = pos
            self._hit_a = self._last_hit
            self._press_vp = event.position().toPoint()
            event.accept()
            return
        if (mode == "select" and event.button() == Qt.LeftButton
                and event.modifiers() & Qt.AltModifier
                and self._select_beneath(event.position().toPoint())):
            event.accept()
            return
        if (mode == "select" and event.button() == Qt.LeftButton
                and not self._item_under(event.position().toPoint())):
            # Box selection (Marco, 2026-09-07: «falta seleccionar varios
            # objetos con el mouse haciendo un cuadro»): a press on the
            # empty sheet starts a rubber band; the release picks the items
            # it encloses (dragged left→right) or touches (right→left),
            # the usual window / crossing rule, with the same modifiers as
            # the model's Select tool. A tiny box is a plain click.
            self._band_start = self.mapToScene(event.position().toPoint())
            self._band_vp = event.position().toPoint()
            self._band_mods = event.modifiers()
            event.accept()
            return
        self._scene_dispatch(super().mousePressEvent, event)

    def _select_beneath(self, vp_pos) -> bool:
        """Alt+click: select the item UNDER the one on top (Inkscape /
        Illustrator's select-behind), cycling down through everything
        stacked at that spot and back to the top. A frame's scale label
        sat wholly under a taller title text and could not be picked with
        the mouse at all (Marco, 2026-09-08: «no puedo seleccionar ese
        objeto porque "detalle de letra y escultura" está casi encima de
        "esc. 1:25"»). False when fewer than two items are stacked."""
        stack = self._stack_at(vp_pos)
        if len(stack) < 2:
            return False
        picked = next((i for i, it in enumerate(stack) if it.isSelected()), -1)
        target = stack[(picked + 1) % len(stack)]
        self.scene().clearSelection()
        target.setSelected(True)
        notify = getattr(self.composer, "on_selection_changed", None)
        if notify is not None:
            notify()
        return True

    def _stack_at(self, vp_pos) -> list:
        """The selectable sheet items under a viewport point, topmost first."""
        return [it for it in self.items(vp_pos)
                if isinstance(it, _SheetItem)
                and it.flags() & QGraphicsItem.ItemIsSelectable]

    def _item_under(self, vp_pos) -> bool:
        """Is there something under the cursor that takes a left press —
        a sheet item, or the in-place text editor? The page rectangles
        and locked items (no mouse buttons) do not count."""
        take = (QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable
                | QGraphicsItem.ItemIsFocusable)
        for it in self.items(vp_pos):
            if (it.acceptedMouseButtons() & Qt.LeftButton) and (it.flags() & take):
                return True
        return False

    # ---- box selection --------------------------------------------------------
    _BAND_CLICK_PX = 4

    def _band_rect(self, scene_pos) -> QRectF:
        a, b = self._band_start, scene_pos
        return QRectF(min(a.x(), b.x()), min(a.y(), b.y()),
                      abs(b.x() - a.x()), abs(b.y() - a.y()))

    def _band_crossing(self, scene_pos) -> bool:
        """Dragged right→left = crossing (anything touched); left→right =
        window (only what is enclosed)."""
        return scene_pos.x() < self._band_start.x()

    def _update_band(self, scene_pos) -> None:
        crossing = (not self._band_zoom) and self._band_crossing(scene_pos)
        if self._band_item is None:
            self._band_item = self.scene().addRect(QRectF())
            self._band_item.setZValue(100002)
        pen = QPen(QColor(41, 158, 92) if crossing else QColor(41, 128, 214), 0)
        pen.setCosmetic(True)
        pen.setStyle(Qt.DashLine if crossing else Qt.SolidLine)
        self._band_item.setPen(pen)
        self._band_item.setBrush(QBrush(QColor(41, 158, 92, 40) if crossing
                                        else QColor(41, 128, 214, 40)))
        self._band_item.setRect(self._band_rect(scene_pos))

    def _drop_band(self) -> None:
        if self._band_item is not None:
            if self._band_item.scene() is not None:
                self.scene().removeItem(self._band_item)
            self._band_item = None
            # The view repaints only what the scene marks dirty; repaint it
            # all once so no trace of the box is left behind (#1859).
            self.viewport().update()
        self._band_start = None
        self._band_vp = None
        self._band_zoom = False

    def box_select(self, rect: QRectF, crossing: bool, modifiers) -> list:
        """Select the sheet items in ``rect`` (page mm): enclosed ones in
        window mode, touched ones in crossing mode; locked items never.
        Returns the items the box found."""
        from tools.select import selection_mode
        how = selection_mode(modifiers)
        mode = (Qt.IntersectsItemBoundingRect if crossing
                else Qt.ContainsItemBoundingRect)
        found = [it for it in self.scene().items(rect, mode)
                 if isinstance(it, _SheetItem)
                 and it.flags() & QGraphicsItem.ItemIsSelectable
                 and not getattr(it.model, "locked", False)]
        if how == "replace":
            self.scene().clearSelection()
        for it in found:
            if how == "toggle":
                it.setSelected(not it.isSelected())
            elif how == "remove":
                it.setSelected(False)
            else:
                it.setSelected(True)
        self._selection_changed()
        return found

    def _finish_band(self, scene_pos, modifiers) -> None:
        start_vp = self._band_vp
        rect = self._band_rect(scene_pos)
        crossing = self._band_crossing(scene_pos)
        self._drop_band()
        vp = self.mapFromScene(scene_pos)
        if (start_vp is None
                or (vp - start_vp).manhattanLength() < self._BAND_CLICK_PX):
            # A click on the empty sheet: plain click empties the
            # selection; with a modifier it leaves it alone.
            from tools.select import selection_mode
            if selection_mode(modifiers) == "replace":
                self.scene().clearSelection()
                self._selection_changed()
            return
        self.box_select(rect, crossing, modifiers)

    def _selection_changed(self) -> None:
        notify = getattr(self.composer, "on_selection_changed", None)
        if notify is not None:
            notify()

    def mouseMoveEvent(self, event) -> None:
        self._mouse_move(event)
        # An armed tool keeps its cursor over the items too: their hover
        # cursors (move, resize) belong to Select.
        if self._pan_last is None and self.composer.tool_mode != "select":
            self.show_tool_cursor()

    def _mouse_move(self, event) -> None:
        if self._pan_last is not None:
            if not (event.buttons() & (Qt.MiddleButton | Qt.LeftButton)):
                # The release never came. It does not always: a screenshot,
                # a workspace switch or a dialog takes the pointer grab
                # mid-drag and the button comes up somewhere else. Trusting
                # it left the sheet panning for ever — the fist cursor
                # stuck and every later move dragging the page (Marco,
                # 2026-09-19, with the screenshot that caught it). The
                # buttons that are actually DOWN are the truth.
                self._end_pan()
                return
            p = event.position().toPoint()
            d = p - self._pan_last
            self._pan_last = p
            hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
            hbar.setValue(hbar.value() - d.x())
            vbar.setValue(vbar.value() - d.y())
            event.accept()
            return
        if self._zoom_last is not None:
            if not (event.buttons() & Qt.LeftButton):
                self._zoom_last = None                # the release never came
                return
            p = event.position().toPoint()
            if p != self._zoom_last:
                self._zoom_last = p
                self._zoom_moved = True
                total = 1.01 ** (self._zoom_anchor_vp.y() - p.y())   # up = in
                self._zoom_anchored(self._zoom_start_scale * total,
                                    self._zoom_anchor_scene,
                                    self._zoom_anchor_vp)
            event.accept()
            return
        raw = self.mapToScene(event.position().toPoint())
        if self._band_start is not None:
            if not (event.buttons() & Qt.LeftButton):
                # The release never came (a dialog, a window switch or a
                # screenshot took the pointer mid-band): the box stayed on
                # the sheet and followed the cursor for ever (#1859). The
                # buttons actually down are the truth, as for the pan.
                self._drop_band()
                event.accept()
                return
            if (event.position().toPoint() - self._band_vp).manhattanLength() \
                    >= self._BAND_CLICK_PX:
                self._update_band(raw)
            event.accept()
            return
        if getattr(self.composer, "view_drag_active", lambda: False)():
            self.composer.move_view_drag(raw, event.position().toPoint())
            event.accept()
            return
        self._last_raw = QPointF(raw)
        if self._track(raw, event.modifiers()):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _track(self, raw, mods) -> bool:
        """Follow the cursor at *raw* (scene mm) with the armed tool's
        rubber band; True when a tool consumed it. Replayed when Shift
        goes down or up so the lock shows without moving the mouse."""
        pos, _ = self._snapped(raw)
        pos = self._constrain(pos, mods)
        self.composer.update_cursor_label(pos.x(), pos.y())
        mode = self.composer.tool_mode
        if self._drag_start is not None and not self._typed:
            self._show_live_size()
        if mode in self._RUN_TOOLS and self._chain_pts:
            self._chain_axis = self._run_axis(pos, mods)
        elif mode in self._STRAIGHT_TOOLS and (mods & Qt.ShiftModifier):
            if self._second_pt is not None:
                self._cota_axis = self._straighten_at(
                    self._drag_start, self._second_pt, pos,
                    mods) or self._cota_axis
            elif self._drag_start is not None:
                self._cota_axis = self._straighten(
                    self._drag_start, pos, mods) or self._cota_axis
        if self._chain_pts:
            self._update_chain_preview(pos)
            return True
        if self._rad_centre is not None:
            self._update_radial_preview(pos)
            return True
        if mode == "cota_radio":
            self._update_circle_hint(raw, mods)
            return True
        if self._ang_pts:
            self._update_angular_preview(self._ang_step(pos, mods))
            return True
        if self._second_pt is not None:
            self._update_sep_preview(pos)
            return True
        if self._drag_start is not None:
            want_line = mode in self._LINE_PREVIEW_TOOLS
            want_cls = QGraphicsLineItem if want_line else QGraphicsRectItem
            if not isinstance(self._preview, want_cls):
                if self._preview is not None:
                    self.scene().removeItem(self._preview)
                pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
                self._preview = (
                    self.scene().addLine(QLineF(), pen)
                    if want_line
                    else self.scene().addRect(QRectF(), pen)
                )
                self._preview.setZValue(100000)
            if want_line:
                self._preview.setLine(QLineF(self._drag_start, pos))
            else:
                self._preview.setRect(
                    QRectF(self._drag_start, pos).normalized())
            return True
        return False

    # ---- dimension sep phase (points fixed, placing the line) ---------------

    def _cota_sep(self, pos) -> float:
        """Where the cursor puts the dimension line: the ⟂ distance from
        the measured segment, or — when the cota is forced straight — the
        page row or column the line sits on."""
        a, b = self._drag_start, self._second_pt
        return self._sep_on_other_lines(a, b, self._cota_axis, pos)

    def _sep_frame(self, a, b, axis: str):
        """``(ux, uy, nx, ny)``: the direction of the dimension line a cota
        a→b gets and the normal its sep is measured along — the same
        convention as :meth:`CotaItem.line_points`."""
        import math as _math
        if axis == "h":
            return 1.0, 0.0, 0.0, 1.0
        if axis == "v":
            return 0.0, 1.0, 1.0, 0.0
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = _math.hypot(dx, dy)
        if length < 1e-9:
            return None
        ux, uy = dx / length, dy / length
        return ux, uy, -uy, ux

    def _sep_on_other_lines(self, a, b, axis: str, pos,
                            on_geometry: bool = False) -> float:
        """The sep the cursor at *pos* gives the dimension line of a cota
        a→b — pulled onto the line of a PARALLEL cota already on the sheet
        when it passes within the snap radius, so dimensions line up in a
        row without counting millimetres. The dot marks the end of the
        line it took.

        *on_geometry*: *pos* is already snapped to a point of the model
        (the chain's offset click). That snap wins and keeps its dot —
        taking it away made snapping to the drawing look dead."""
        frame = self._sep_frame(a, b, axis)
        if frame is None:
            return 0.0
        if on_geometry:
            ux, uy, nx, ny = frame
            return (pos.x() - a.x()) * nx + (pos.y() - a.y()) * ny
        comp = getattr(self.composer, "comp", None)
        sep, dot = snap_sep_to_cotas(
            (a.x(), a.y()), frame, (pos.x(), pos.y()),
            getattr(comp, "cotas", None) or (), self._snap_thr_mm())
        if dot is not None:
            self._show_snap_marker(*dot)
        else:
            self._clear_snap_marker()
        return sep

    def _enter_sep_phase(self, second) -> None:
        self._second_pt = second
        self._hit_b = self._last_hit
        self._clear_snap_marker()
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._update_sep_preview(second)

    def _update_sep_preview(self, pos) -> None:
        import math as _math
        from PySide6.QtGui import QPainterPath
        from PySide6.QtWidgets import QGraphicsPathItem
        if self._preview is None or not isinstance(
                self._preview, QGraphicsPathItem):
            if self._preview is not None:
                self.scene().removeItem(self._preview)
            pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
            self._preview = QGraphicsPathItem()
            self._preview.setPen(pen)
            self._preview.setZValue(100000)
            self.scene().addItem(self._preview)
        a, b = self._drag_start, self._second_pt
        s = self._cota_sep(pos)
        a2, b2 = self._line_ends(a, b, s, self._cota_axis)
        path = QPainterPath()
        for p, p2 in ((a, a2), (b, b2)):
            path.moveTo(p)
            path.lineTo(p2)
        path.moveTo(a2)
        path.lineTo(b2)
        self._preview.setPath(path)

    ANG_STEP_DEG = 15.0

    def _ang_step(self, pos, mods):
        """Shift while placing an arm of an angular dimension puts it on an
        exact multiple of 15°: the first arm from the page horizontal, the
        second from the FIRST one — so the sweep itself is 90°, 45°, 30°.

        Rafael, 29:20: «no engancha a nada, no hay manera de poner 90°».
        The snapping to the drawing does most of it (a square corner reads
        90.0° by itself now that this tool snaps at all); this is the
        guarantee when the geometry is not square, or not there."""
        import math as _math
        if not (mods & Qt.ShiftModifier) or not self._ang_pts:
            return pos
        v = self._ang_pts[0]
        dx, dy = pos.x() - v[0], pos.y() - v[1]
        r = _math.hypot(dx, dy)
        if r < 1e-9:
            return pos
        base = 0.0
        if len(self._ang_pts) >= 2:          # the second arm: off the first
            a = self._ang_pts[1]
            base = _math.degrees(_math.atan2(a[1] - v[1], a[0] - v[0]))
        deg = _math.degrees(_math.atan2(dy, dx)) - base
        deg = round(deg / self.ANG_STEP_DEG) * self.ANG_STEP_DEG + base
        rad = _math.radians(deg)
        return QPointF(v[0] + r * _math.cos(rad), v[1] + r * _math.sin(rad))

    def _update_radial_preview(self, pos) -> None:
        """Rubber band of a radius / diameter: the circle the second click
        is tracing, and the line out from the centre."""
        import math as _math
        from PySide6.QtGui import QPainterPath
        from PySide6.QtWidgets import QGraphicsPathItem
        if self._preview is None or not isinstance(
                self._preview, QGraphicsPathItem):
            if self._preview is not None:
                self.scene().removeItem(self._preview)
            pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
            self._preview = QGraphicsPathItem()
            self._preview.setPen(pen)
            self._preview.setZValue(100000)
            self.scene().addItem(self._preview)
        c = self._rad_centre
        r = max(0.5, _math.hypot(pos.x() - c.x(), pos.y() - c.y()))
        path = QPainterPath()
        path.addEllipse(c, r, r)
        path.moveTo(c)
        path.lineTo(pos)
        self._preview.setPath(path)

    def _update_circle_hint(self, raw, mods) -> None:
        """Before the radius tool's first click: when the cursor rides an
        arc of the drawing, ghost the dimension that one click would
        place — its centre marked and the line out to the cursor's side —
        so the drafter sees the circle was recognised before committing.
        Off the arc, nothing (the click would then be a centre)."""
        import math as _math
        from PySide6.QtGui import QPainterPath
        from PySide6.QtWidgets import QGraphicsPathItem
        circ = self.composer.circle_at(raw.x(), raw.y(), self._snap_thr_mm())
        if circ is None:
            if self._preview is not None:
                self.scene().removeItem(self._preview)
                self._preview = None
            return
        if self._preview is None or not isinstance(
                self._preview, QGraphicsPathItem):
            if self._preview is not None:
                self.scene().removeItem(self._preview)
            pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
            self._preview = QGraphicsPathItem()
            self._preview.setPen(pen)
            self._preview.setZValue(100000)
            self.scene().addItem(self._preview)
        cx, cy, r = circ
        a = _math.atan2(raw.y() - cy, raw.x() - cx)
        tip = QPointF(cx + r * _math.cos(a), cy + r * _math.sin(a))
        path = QPainterPath()
        m = max(1.0, self._snap_thr_mm() * 0.6)          # the centre's cross
        path.moveTo(cx - m, cy)
        path.lineTo(cx + m, cy)
        path.moveTo(cx, cy - m)
        path.lineTo(cx, cy + m)
        if mods & Qt.ControlModifier:                    # Ø: right across
            path.moveTo(QPointF(cx - r * _math.cos(a), cy - r * _math.sin(a)))
        else:
            path.moveTo(QPointF(cx, cy))
        path.lineTo(tip)
        self._preview.setPath(path)

    def _update_angular_preview(self, pos) -> None:
        """Rubber band of the angular tool: the rays placed so far, and
        once both are down, the arc at the cursor's distance."""
        import math as _math
        from PySide6.QtGui import QPainterPath
        from PySide6.QtWidgets import QGraphicsPathItem
        if self._preview is None or not isinstance(
                self._preview, QGraphicsPathItem):
            if self._preview is not None:
                self.scene().removeItem(self._preview)
            pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
            self._preview = QGraphicsPathItem()
            self._preview.setPen(pen)
            self._preview.setZValue(100000)
            self.scene().addItem(self._preview)
        pts = self._ang_pts
        v = pts[0]
        path = QPainterPath()
        targets = pts[1:] + ([(pos.x(), pos.y())] if len(pts) < 3 else [])
        for t in targets:
            path.moveTo(QPointF(*v))
            path.lineTo(QPointF(*t))
        if len(pts) == 3:
            R = max(2.0, _math.hypot(pos.x() - v[0], pos.y() - v[1]))
            model = CotaAngularItem(ax_mm=pts[1][0] - v[0], ay_mm=pts[1][1] - v[1],
                                    bx_mm=pts[2][0] - v[0], by_mm=pts[2][1] - v[1])
            a0, sweep = model.angles()
            rect = QRectF(v[0] - R, v[1] - R, 2 * R, 2 * R)
            path.arcMoveTo(rect, -_math.degrees(a0))
            path.arcTo(rect, -_math.degrees(a0), -_math.degrees(sweep))
        self._preview.setPath(path)

    # ---- chain dimensions (points in a row on one dimension line) ---------

    def _from_base(self) -> bool:
        """True while the BASELINE tool is the armed one: every cota then
        measures from the first point instead of the last."""
        return self.composer.tool_mode == "cota_base"

    def _run_step_mm(self) -> float:
        """How far apart the rows of a baseline run sit, in paper mm —
        AutoCAD's DIMDLI. It is a number the drafter sets (Estilo de cota ▸
        Escalón de línea base), not one derived from the text height:
        Marco's call, 2026-09-19. It lives in the document, so a drawing
        keeps the spacing it was drawn with."""
        try:
            style = self.composer._scene().dimension_style or {}
            step = float(style.get("base_step_mm", 8.0))
        except (AttributeError, TypeError, ValueError):
            step = 8.0
        return step if step > 0.1 else 8.0

    def _seed_run_from(self, cota) -> bool:
        """Start a chain / baseline run OFF AN EXISTING COTA, the way
        AutoCAD does: DIMCONTINUE and DIMBASELINE do not ask for two
        points and an offset again, they carry on from a dimension that is
        already there — the chain from its second extension line, the
        baseline from its first — keeping its line, its offset and whether
        it was forced straight (Marco, 2026-09-19: «la forma de acotar
        debería ser igual a AutoCAD»).

        Here the dimension is the SELECTED one, which is also AutoCAD's
        «select base dimension». With nothing selected the run starts from
        scratch, as it did. Returns whether it took."""
        if cota is None:
            return False
        a = QPointF(cota.x_mm, cota.y_mm)
        b = QPointF(cota.x_mm + cota.dx_mm, cota.y_mm + cota.dy_mm)
        self._chain_pts = [(a, None), (b, None)]
        self._chain_sep = float(cota.sep_mm)
        self._chain_axis = getattr(cota, "axis", "") or ""
        self._chain_cotas = [cota]          # it counts for the stack and the total
        return True

    def _selected_cota(self):
        """The one cota selected on the canvas, or None."""
        if self.scene() is None:
            return None
        picked = [it for it in self.scene().selectedItems()
                  if isinstance(it, CotaCanvasItem)]
        if len(picked) != 1 or getattr(picked[0].model, "locked", False):
            return None
        return picked[0].model

    def _chain_click(self, pos, hit) -> None:
        """One click of the chain / baseline tools: the first two points,
        then the line's offset, then every further point adds another cota
        — from the LAST point on the same line (chain), or from the FIRST
        one a row further out (baseline). A click on the last point, Esc,
        or switching tools ends the run; a chain stacks its total."""
        pts = self._chain_pts
        if not pts:
            # The sheet this run belongs to: a rebuild keeps the run, a
            # change of sheet ends it (forget_scene_items, #187).
            self._chain_comp = getattr(self.composer, "comp", None)
        if not pts and self._seed_run_from(self._selected_cota()):
            pts = self._chain_pts           # carrying on from a cota: this
            # click is already the next point, so fall through to the tail
        thr = 4.0 / max(self.transform().m11(), 1e-6)
        if pts and (abs(pos.x() - pts[-1][0].x())
                    + abs(pos.y() - pts[-1][0].y())) < thr:
            self.finish_chain()
            return
        if len(pts) < 2:
            pts.append((QPointF(pos), hit))
            self._update_chain_preview(pos)
            return
        if self._chain_sep is None:
            a, b = pts[0][0], pts[1][0]
            self._chain_sep = self._sep_between(a, b, pos)
            self._chain_cotas.append(self.composer.place_chain_cota(
                (a.x(), a.y()), (b.x(), b.y()), self._chain_sep,
                self._pair_anchors(pts[0][1], pts[1][1]), self._chain_axis))
            self._clear_snap_marker()
            self._update_chain_preview(pos)
            return
        base = self._from_base()
        prev = pts[0] if base else pts[-1]
        if base:
            step = self._run_step_mm() * len(self._chain_cotas)
            sep = self._chain_sep + (step if self._chain_sep >= 0 else -step)
        else:
            sep = self._chain_sep_for(prev[0], pos)
        pts.append((QPointF(pos), hit))
        self._chain_cotas.append(self.composer.place_chain_cota(
            (prev[0].x(), prev[0].y()), (pos.x(), pos.y()), sep,
            self._pair_anchors(prev[1], hit), self._chain_axis))
        self._update_chain_preview(pos)

    @staticmethod
    def _pair_anchors(hit_a, hit_b):
        if (hit_a is not None and hit_b is not None
                and hit_a[3] is hit_b[3]):
            return (hit_a[3], hit_a[2], hit_b[2])
        return None

    def _sep_between(self, a, b, pos) -> float:
        """Signed ⟂ distance from segment a→b to *pos* (page mm), or the
        row / column the line sits on when the chain is forced straight —
        onto a parallel cota's line when the cursor passes near it."""
        return self._sep_on_other_lines(a, b, self._chain_axis, pos,
                                        on_geometry=self._last_hit is not None)

    def _chain_sep_for(self, a, b) -> float:
        """The sep that puts cota a→b's line ON the chain's dimension line
        (the first cota's, offset ``_chain_sep`` from its points). Equal
        to the chain sep for collinear points; for a jog, the distance
        from *a* to the chain line along the new cota's normal."""
        import math as _math
        p1, p2 = self._chain_pts[0][0], self._chain_pts[1][0]
        if self._chain_axis in ("h", "v"):
            # every cota of a forced chain shares ONE line, so its offset is
            # just that row (or column) measured from its own first point
            sep = float(self._chain_sep or 0.0)
            if self._chain_axis == "h":
                return p1.y() + sep - a.y()
            return p1.x() + sep - a.x()
        d12x, d12y = p2.x() - p1.x(), p2.y() - p1.y()
        l12 = _math.hypot(d12x, d12y)
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = _math.hypot(dx, dy)
        sep = float(self._chain_sep or 0.0)
        if l12 < 1e-9 or length < 1e-9:
            return sep
        n12x, n12y = -d12y / l12, d12x / l12
        qx, qy = p1.x() + n12x * sep, p1.y() + n12y * sep   # on the chain line
        nx, ny = -dy / length, dx / length
        den = nx * d12y - ny * d12x                         # n × d12
        if abs(den) < 1e-9:
            return sep
        return ((qx - a.x()) * d12y - (qy - a.y()) * d12x) / den

    def _update_chain_preview(self, pos) -> None:
        """Preview of the chain: a ghost of the cota the next click will
        place — extension lines, ends and the live value, drawn by the same
        painter as a placed cota, so what you see is what you get (also
        for a run forced horizontal / vertical). The cotas already placed
        are real items on the sheet; a bare dashed rubber band only before
        the second point."""
        from PySide6.QtGui import QPainterPath
        from PySide6.QtWidgets import QGraphicsPathItem
        if self._preview is None or not isinstance(
                self._preview, QGraphicsPathItem):
            if self._preview is not None:
                self.scene().removeItem(self._preview)
            pen = QPen(QColor(58, 110, 165), 0.3, Qt.DashLine)
            self._preview = QGraphicsPathItem()
            self._preview.setPen(pen)
            self._preview.setZValue(100000)
            self.scene().addItem(self._preview)
        for child in list(self._preview.childItems()):
            self.scene().removeItem(child)
        pts = [p for p, _h in self._chain_pts]
        path = QPainterPath()
        ghost = None                     # (a, b, sep) of the cota to preview
        if pts:
            if self._chain_sep is None:
                if len(pts) < 2:
                    path.moveTo(pts[0])
                    path.lineTo(pos)
                    ghost = (pts[0], pos, 0.0)
                else:
                    a, b = pts[0], pts[1]
                    ghost = (a, b, self._sep_between(a, b, pos))
            else:
                base = self._from_base()
                last = pts[0] if base else pts[-1]
                if base:
                    step = self._run_step_mm() * len(self._chain_cotas)
                    sep = self._chain_sep + (step if self._chain_sep >= 0
                                             else -step)
                else:
                    sep = self._chain_sep_for(last, pos)
                ghost = (last, pos, sep)
        self._preview.setPath(path)
        if ghost is None:
            return
        a, b, sep = ghost
        if abs(b.x() - a.x()) + abs(b.y() - a.y()) < 1e-6:
            return
        try:
            model = self.composer._new_cota((a.x(), a.y()), (b.x(), b.y()),
                                            float(sep), None,
                                            self._chain_axis)
            _CotaGhostItem(model, self._preview)
        except Exception:                 # a preview must never break the tool
            pass

    def finish_chain(self) -> None:
        """End the chain: stack the total over two or more segments, clear
        the state; the tool stays armed for the next chain."""
        pts, cotas, sep = self._chain_pts, self._chain_cotas, self._chain_sep
        base = self._from_base()
        axis, self._chain_axis = self._chain_axis, ""
        self._chain_pts, self._chain_cotas, self._chain_sep = [], [], None
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._clear_snap_marker()
        if len(cotas) >= 2 and sep is not None and not base:
            first, last = pts[0], pts[-1]
            self.composer.place_chain_total(
                (first[0].x(), first[0].y()), (last[0].x(), last[0].y()),
                sep, cotas, self._pair_anchors(first[1], last[1]), axis)

    def _finish_cota(self, pos) -> None:
        start, second = self._drag_start, self._second_pt
        sep = self._cota_sep(pos)          # reads _cota_axis: set it first
        # Both points snapped to geometry of the SAME frame → the cota
        # anchors to those 3D model points and follows the model.
        anchors = None
        if (self._hit_a is not None and self._hit_b is not None
                and self._hit_a[3] is self._hit_b[3]):
            anchors = (self._hit_a[3], self._hit_a[2], self._hit_b[2])
        self._drag_start = None
        self._second_pt = None
        self._press_vp = None
        self._hit_a = self._hit_b = None
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._clear_snap_marker()
        axis, self._cota_axis = self._cota_axis, ""
        self.composer.place_tool(start.x(), start.y(),
                                 second.x(), second.y(), sep_mm=sep,
                                 anchors=anchors, axis=axis)

    #: The cursor each armed tool shows on the sheet.
    _TOOL_CURSORS = {"pan": Qt.OpenHandCursor, "estilo": Qt.CrossCursor,
                     "zoom": Qt.SizeVerCursor, "zoom_ventana": Qt.CrossCursor}

    def tool_cursor(self):
        """The armed tool's cursor: its own, a cross for every tool that
        places or draws something, the arrow for Select."""
        mode = self.composer.tool_mode
        if mode == "select":
            return Qt.ArrowCursor
        return self._TOOL_CURSORS.get(mode, Qt.CrossCursor)

    def show_tool_cursor(self) -> None:
        """On the VIEWPORT, not the view (#79, @pacaeiro: «the cursor is
        always the Select»): once the pointer has crossed an item with a
        cursor of its own, QGraphicsView hands the viewport an explicit
        cursor of its own, and from then on the view's never shows."""
        self.viewport().setCursor(self.tool_cursor())

    def _end_pan(self) -> None:
        """Stop panning and give the cursor back to the armed tool."""
        self._pan_last = None
        self.show_tool_cursor()

    # ---- zoom tools (the model's Zoom and Zoom Window, on the sheet) ------

    def _zoom_about(self, factor: float, anchor_vp) -> None:
        """Scale the view by *factor* keeping the page point under the
        viewport pixel *anchor_vp* where it is."""
        self._zoom_anchored(self.transform().m11() * factor,
                            self.mapToScene(anchor_vp), anchor_vp)

    def _zoom_anchored(self, scale: float, anchor_scene, anchor_vp) -> None:
        """Set the view's scale so that *anchor_scene* (page mm) stays
        under *anchor_vp* (viewport px). Computed from those two absolutes
        every time — a drag re-derives its total from the press, never
        accumulates steps, so the scroll bars' integer rounding cannot
        drift the anchor over a long drag."""
        scale = max(1e-3, float(scale))
        self.setTransform(QTransform().scale(scale, scale))
        self.update_pan_range()          # room to centre where asked
        vc = self.viewport().rect().center()
        self.centerOn(QPointF(anchor_scene.x() + (vc.x() - anchor_vp.x()) / scale,
                              anchor_scene.y() + (vc.y() - anchor_vp.y()) / scale))
        self.composer.update_zoom_label()

    def _finish_zoom_band(self, scene_pos) -> None:
        """Zoom Window's release: fill the view with the box, or — for a
        box too small to be one — zoom in ×2 on the point."""
        start_vp = self._band_vp
        rect = self._band_rect(scene_pos)
        self._drop_band()
        vp = self.mapFromScene(scene_pos)
        if (start_vp is None
                or (vp - start_vp).manhattanLength() < self._BAND_CLICK_PX):
            self._zoom_about(2.0, vp)
        else:
            self.fitInView(rect, Qt.KeepAspectRatio)
            if self.composer.zoom_percent() > 1600.0:   # the combo's ceiling
                self.composer.set_zoom(1600.0)
            self.composer.update_zoom_label()
        self.update_pan_range()

    def enterEvent(self, event) -> None:
        # Coming back in with nothing pressed: whatever happened out there,
        # the drag is over.
        from PySide6.QtWidgets import QApplication as _App
        if self._pan_last is not None and not (
                _App.mouseButtons() & (Qt.MiddleButton | Qt.LeftButton)):
            self._end_pan()
        super().enterEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._pan_last is not None and event.button() in (
                Qt.MiddleButton, Qt.LeftButton):
            self._end_pan()
            event.accept()
            return
        if self._zoom_last is not None and event.button() == Qt.LeftButton:
            if not self._zoom_moved:                  # a click: in, ×1.25
                self._zoom_about(1.25, self._zoom_anchor_vp)
            self._zoom_last = None
            self.update_pan_range()
            event.accept()
            return
        if self._band_start is not None and event.button() == Qt.LeftButton:
            if self._band_zoom:
                self._finish_zoom_band(
                    self.mapToScene(event.position().toPoint()))
            else:
                self._finish_band(
                    self.mapToScene(event.position().toPoint()),
                    event.modifiers())
            event.accept()
            return
        if getattr(self.composer, "view_drag_active", lambda: False)():
            self.composer.finish_view_drag()
            event.accept()
            return
        if self._ignore_release and event.button() == Qt.LeftButton:
            self._ignore_release = False
            event.accept()
            return
        if self._second_pt is not None and event.button() == Qt.LeftButton:
            event.accept()                # sep phase ends on the next press
            return
        if self._drag_start is not None and event.button() == Qt.LeftButton:
            # A press-and-release on the same spot with a two-point tool is
            # the FIRST click of click-move-click: keep the rubber band (and
            # the snapping) alive until the second click.
            # The system's drag distance, not 4 px: a hand that moved 5 px
            # between press and release (a touchpad, a 120 % screen) made
            # the FIRST click a tiny drag — a minimum-size frame dropped at
            # once and the second click lost (#95, @pacaeiro: «The 2 clicks
            # option do not work»).
            if (self.composer.tool_mode in self._two_point
                    and (event.position().toPoint() - self._press_vp
                         ).manhattanLength()
                    < _drag_px()):
                event.accept()
                return
            end, _ = self._snapped(self.mapToScene(event.position().toPoint()))
            end = self._constrain(end, event.modifiers())
            if self.composer.tool_mode == "cota":
                self._enter_sep_phase(end)
            else:
                self._finish_placement(end)
            event.accept()
            return
        self._scene_dispatch(super().mouseReleaseEvent, event)

    def _scene_dispatch(self, handler, event) -> None:
        """Hand an event to the scene, and survive a canvas item that has
        lost its Python half (Marco's 0.3.13 log: «pure virtual method
        'QGraphicsItem.boundingRect' not implemented» from the scene's
        release dispatch, and the process died right after). The scene
        cannot go on with such an item; rebuilding the canvas from the
        models replaces every item, from the event loop."""
        try:
            handler(event)
        except NotImplementedError as exc:
            import logging
            logging.getLogger(__name__).error(
                "canvas item without its Python object during %s: %s — "
                "rebuilding the sheet", type(event).__name__, exc)
            event.accept()
            QTimer.singleShot(0, self.composer._rebuild_canvas)

    def _finish_placement(self, end) -> None:
        start = self._drag_start
        self._drag_start = None
        self._press_vp = None
        self._hit_a = self._hit_b = None
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._clear_snap_marker()
        hit_a = self._hit_a
        self._hit_a = None
        if self.composer.tool_mode in ("etiqueta", "nivel"):
            self.composer.place_tool(start.x(), start.y(), end.x(), end.y(),
                                     hit_a=hit_a)
        else:
            self.composer.place_tool(start.x(), start.y(), end.x(), end.y())

    def forget_scene_items(self) -> None:
        """The canvas is about to be cleared: let go of the preview, the snap
        marker and the rubber band — they die with it — but KEEP the points
        of a placement in progress. Every rebuild used to drop the placement
        instead, and a rebuild between the two clicks is ordinary: the view
        just drawn finishes its render, a field refreshes… so the first
        click of «two clicks» was lost and nothing was placed (#95,
        @pacaeiro: still in 0.5.2 for views and arrows). The next mouse
        move draws the rubber band again.

        A chain (or baseline) run survives too (#187, tonfdd). It used to be
        finished here «because it holds placed items» — but placing each of
        its cotas goes through the history, which rebuilds the canvas, so a
        chain never lived past its first segment and its total was never
        stacked. What it holds are the DOCUMENT's cotas and frames, which
        outlive the canvas: it only ends when the sheet itself changes, and
        a cota undone meanwhile drops out of it."""
        if self._chain_pts or self._chain_cotas:
            comp = getattr(self.composer, "comp", None)
            if comp is None or comp is not getattr(self, "_chain_comp", comp):
                self.cancel_placement()          # another sheet / document
                return
            live = {id(c) for c in comp.cotas}
            kept = [c for c in self._chain_cotas if id(c) in live]
            if len(kept) != len(self._chain_cotas):
                # An undo took a segment back: the points after it go too,
                # so the next click continues from where the chain now ends.
                self._chain_cotas = kept
                n = len(kept) + 1 if kept else 0
                self._chain_pts = self._chain_pts[:max(n, 0)]
                if not kept:
                    self._chain_sep = None
                    self._chain_pts = []
        self._preview = None
        self._snap_marker = None
        self._band_item = None
        self._band_start = None
        self._band_vp = None
        self._band_zoom = False

    # ---- typed sizes ---------------------------------------------------------
    #: What has been typed for a shape's size (the value box).
    _typed = ""

    def _typed_target(self):
        """The kind of shape a typed size goes to: the one being drawn, or
        the one just drawn (``last`` True). ``(None, False)`` when none."""
        composer = self.composer
        mode = getattr(composer, "tool_mode", "select")
        shapes = getattr(composer, "SHAPE_TOOLS", ())
        if self._drag_start is not None and mode in shapes:
            return mode, False
        finder = getattr(composer, "last_drawn_shape", None)
        last = finder() if finder is not None else None
        if last is not None:
            return last[0].kind, True
        return None, False

    def _set_typed(self, text: str, kind=None) -> None:
        self._typed = text
        show = getattr(self.composer, "show_typed_size", None)
        if show is None:
            return
        if kind is None:
            kind, _last = self._typed_target()
        if text:
            show(kind, text, typing=True)
        elif kind is not None and self._drag_start is not None \
                and self._last_raw is not None:
            self._show_live_size()
        else:
            show(None)

    def _typed_key(self, event) -> bool:
        """A key for the value box: digits, separators, units, Enter,
        Backspace and Esc. False when it is not for it."""
        kind, last = self._typed_target()
        if kind is None:
            if self._typed:
                self._set_typed("")
            return False
        key, text, buf = event.key(), event.text(), self._typed
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if not buf:
                return False
            self._apply_typed(kind, last, event.modifiers())
            return True
        if key == Qt.Key_Backspace and buf:
            self._set_typed(buf[:-1], kind)
            return True
        if key == Qt.Key_Escape and buf:
            self._set_typed("", kind)
            return True
        from views.viewport._support import _is_chord
        if _is_chord(event.modifiers()) or len(text) != 1:
            return False
        has_digit = any(c.isdigit() for c in buf)
        if (text.isdigit() or text in ".,;=-+*/()"
                or (has_digit and (text.isalpha() or text in " '\""))):
            self._set_typed(buf + text, kind)
            return True
        return False

    def _apply_typed(self, kind, last, mods) -> None:
        """Enter: the typed size gives the shape its far point."""
        from views.viewport.value_input import ValueInputMixin
        line = kind in self.composer.LINE_TOOLS
        value = ValueInputMixin._parse_value_buffer(
            self._typed, comma_lists=not line, unit="mm")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = (value,) if line else (value, value)
        ok = (isinstance(value, tuple) and len(value) == (1 if line else 2)
              and all(isinstance(v, (int, float)) and abs(v) > 1e-9
                      for v in value))
        if not ok:
            self.composer.statusBar().showMessage(
                tr("Type one value") if line else tr("Type a value"), 4000)
            return
        sizes = [v * 1000.0 for v in value]          # metres → paper mm
        if last:
            _item, start, end = self.composer.last_drawn_shape()
            toward = QPointF(*end)
            start = QPointF(*start)
        else:
            start = self._drag_start
            toward, _ = self._snapped(self._last_raw or start)
            toward = self._constrain(toward, mods)
        dx, dy = toward.x() - start.x(), toward.y() - start.y()
        if line:
            length = math.hypot(dx, dy)
            ux, uy = (dx / length, dy / length) if length > 1e-9 else (1.0, 0.0)
            end = QPointF(start.x() + ux * sizes[0], start.y() + uy * sizes[0])
        else:
            sx = -1.0 if dx < 0 else 1.0
            sy = -1.0 if dy < 0 else 1.0
            end = QPointF(start.x() + sx * sizes[0], start.y() + sy * sizes[1])
        self._set_typed("", kind)
        if last:
            self.composer.resize_last_drawn((end.x(), end.y()))
        else:
            self._finish_placement(end)
        self._set_typed("")

    def _show_live_size(self) -> None:
        """The value box while a shape is drawn: its size so far."""
        mode = self.composer.tool_mode
        start = self._drag_start
        show = getattr(self.composer, "show_typed_size", None)
        if show is None or start is None or self._typed \
                or mode not in getattr(self.composer, "SHAPE_TOOLS", ()):
            return
        pos, _ = self._snapped(self._last_raw)
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        if mode in self.composer.LINE_TOOLS:
            show(mode, f"{math.hypot(dx, dy):.1f} mm")
        else:
            show(mode, f"{abs(dx):.1f}; {abs(dy):.1f} mm")

    def cancel_placement(self) -> None:
        """Drop an in-progress two-point placement (Esc / tool switch); a
        chain in progress is FINISHED, not dropped — its cotas are placed."""
        if self._typed or getattr(self.composer, "show_typed_size", None):
            self._set_typed("")
        if self._chain_pts or self._chain_cotas:
            self.finish_chain()
        self._drag_start = None
        self._second_pt = None
        self._ang_pts = []
        self._rad_centre = None
        self._press_vp = None
        self._ignore_release = False
        self._hit_a = self._hit_b = None
        self._cota_axis = ""
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._clear_snap_marker()
        self._drop_band()
        self._zoom_last = None

    def _shift_changed(self, down: bool) -> None:
        """Shift went down or up while a segment is being drawn: redraw
        the rubber band locked (or freed) where the cursor already is. An
        image being resized is freed (or put back in proportion) too."""
        scene = self.scene()
        grabber = scene.mouseGrabberItem() if scene is not None else None
        if isinstance(grabber, ImageItem):
            grabber.resize_shift_changed(down)
            return
        busy = (self._ortho_anchor() is not None or bool(self._chain_pts)
                or self._second_pt is not None)
        if self._last_raw is not None and busy:
            self._track(self._last_raw,
                        Qt.ShiftModifier if down else Qt.NoModifier)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key_Shift and not event.isAutoRepeat():
            self._shift_changed(False)
        super().keyReleaseEvent(event)

    _CLIPBOARD_KEYS = ((QKeySequence.Copy, "copy_selected"),
                       (QKeySequence.Cut, "cut_selected"),
                       (QKeySequence.Paste, "paste_clipboard"))

    def event(self, event) -> bool:
        # Claim Ctrl+C/X/V before any window shortcut: a model window's Copy
        # action (the active window, or the composer's host) took the keys
        # and the sheet never saw them. Inline editing keeps its own keys.
        if event.type() == QEvent.ShortcutOverride:
            scene = self.scene()
            editing = scene is not None and isinstance(scene.focusItem(),
                                                       InlineTextEditor)
            if not editing and any(
                    event.matches(seq) and hasattr(self.composer, slot)
                    for seq, slot in self._CLIPBOARD_KEYS):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Shift and not event.isAutoRepeat():
            self._shift_changed(True)
        scene = self.scene()
        editing = scene is not None and isinstance(scene.focusItem(),
                                                   InlineTextEditor)
        if not editing:
            for seq, slot in ((QKeySequence.Copy, "copy_selected"),
                              (QKeySequence.Cut, "cut_selected"),
                              (QKeySequence.Paste, "paste_clipboard")):
                if event.matches(seq) and hasattr(self.composer, slot):
                    getattr(self.composer, slot)()
                    event.accept()
                    return
            if self._typed_key(event):
                event.accept()
                return
        if (event.key() == Qt.Key_Escape
                and getattr(self.composer, "cancel_drag", None) is not None
                and self.composer.cancel_drag()):
            event.accept()              # a drag undone in place (#504)
            return
        if (event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)
                and getattr(self.composer, "view_edit_item", None)
                is not None):
            self.composer.end_view_edit()
            event.accept()
            return
        if event.key() == Qt.Key_Escape and (
                self._drag_start is not None or self._ang_pts
                or self._chain_pts or self._rad_centre is not None):
            self.cancel_placement()
            event.accept()
            return
        if (event.key() == Qt.Key_Escape
                and self.composer.tool_mode != "select"
                and hasattr(self.composer, "_set_tool_mode")):
            # Esc with nothing in progress leaves the tool (a second Esc
            # after cancelling a placement); the format painter too.
            self.composer._set_tool_mode("select")
            actions = getattr(self.composer, "_tool_actions", {})
            if "select" in actions:
                actions["select"].setChecked(True)
            event.accept()
            return
        if (event.key() == Qt.Key_Space and not editing
                and not event.isAutoRepeat()
                and not event.modifiers() & ~Qt.KeypadModifier
                and hasattr(self.composer, "_set_tool_mode")):
            # Space = Select, as in the model: it ends whatever
            # is being placed — a chain of dimensions is finished, as Esc
            # does — and puts the arrow back (#83, @pacaeiro: «in Model
            # view Space ends a command, in Sheet Composer it is Esc»).
            self.cancel_placement()
            self.composer._set_tool_mode("select")
            actions = getattr(self.composer, "_tool_actions", {})
            if "select" in actions:
                actions["select"].setChecked(True)
            event.accept()
            return
        arrows = {Qt.Key_Left: (-1.0, 0.0), Qt.Key_Right: (1.0, 0.0),
                  Qt.Key_Up: (0.0, -1.0), Qt.Key_Down: (0.0, 1.0)}
        if (event.key() in arrows and not editing
                and self._drag_start is None and not self._ang_pts
                and not self._chain_pts
                and hasattr(self.composer, "nudge_selected")):
            # QGIS: arrows nudge the selection 1 mm, Shift 10 mm, Alt 0.1.
            # «Pega unos saltos un poco grandes las flechitas» (Rafael,
            # 23:00) — the fine step was already there, he had no way of
            # knowing: the hint in the status bar says so now.
            mods = event.modifiers()
            step = (10.0 if mods & Qt.ShiftModifier
                    else 0.1 if mods & Qt.AltModifier else 1.0)
            ux, uy = arrows[event.key()]
            if self.composer.nudge_selected(ux * step, uy * step):
                event.accept()
                return
        if event.key() == Qt.Key_Escape and self.scene() is not None:
            # Esc drops the selection.
            self.scene().clearSelection()
            notify = getattr(self.composer, "on_selection_changed", None)
            if notify is not None:
                notify()
            event.accept()
            return
        super().keyPressEvent(event)


# ── The window ──────────────────────────────────────────────────────────────
#: A side-panel tab dragged out of its bar: the key of its page.
TAB_MIME = "application/x-ingetrazo-composer-tab"


class _PanelTabBar(QTabBar):
    """The tabs of a side panel: dragged along the bar they reorder (Qt's
    own move); dragged out of it, they carry their page to wherever they
    are dropped — the other side's tabs, or a spot on this bar."""

    _OUT_PX = 24                     # how far off the bar a drag leaves it

    def __init__(self, composer, side: str) -> None:
        super().__init__()
        self.composer = composer
        self.side = side
        self.setMovable(True)
        self.setUsesScrollButtons(True)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: composer._tab_menu(self, pos))
        self._press = None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            i = self.tabAt(event.position().toPoint())
            self._press = i if i >= 0 else None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press is not None and event.buttons() & Qt.LeftButton:
            p = event.position().toPoint()
            r = self.rect().adjusted(-self._OUT_PX, -self._OUT_PX,
                                     self._OUT_PX, self._OUT_PX)
            if not r.contains(p):
                self._drag_out(self._press, event)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._press = None
        super().mouseReleaseEvent(event)

    def _drag_out(self, index: int, event) -> None:
        from PySide6.QtCore import QEvent, QMimeData
        from PySide6.QtGui import QDrag, QMouseEvent
        self._press = None
        tabs = self.parent()
        key = self.composer.page_key(tabs.widget(index))
        # End Qt's own move of the tab first, where it stands.
        super().mouseReleaseEvent(QMouseEvent(
            QEvent.MouseButtonRelease, event.position(),
            event.globalPosition(), Qt.LeftButton, Qt.NoButton,
            event.modifiers()))
        if key is None:
            return
        data = QMimeData()
        data.setData(TAB_MIME, key.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.setPixmap(self.grab(self.tabRect(index)))
        # A folded other side opens for the drag, so there is somewhere to
        # drop on; it folds back if nothing landed there.
        comp = self.composer
        other = "left" if self.side == "right" else "right"
        act = comp._act_views if other == "left" else comp._act_sidebar
        opened = not act.isChecked()
        if opened:
            act.setChecked(True)
        drag.exec(Qt.MoveAction)
        if opened and not comp._side_tabs(other).count():
            act.setChecked(False)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(TAB_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event) -> None:
        if not event.mimeData().hasFormat(TAB_MIME):
            super().dropEvent(event)
            return
        key = bytes(event.mimeData().data(TAB_MIME)).decode("utf-8")
        i = self.tabAt(event.position().toPoint())
        self.composer.move_page(key, self.side, i if i >= 0 else None)
        event.acceptProposedAction()


def _active_name_tab_style(composer):
    """The style of the composer's side tab bars: the open tab with its
    icon and name, the others with their icon only (as Inkscape's docked
    dialogs). One per composer."""
    style = getattr(composer, "_tab_style", None)
    if style is not None:
        return style
    from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle, \
        QStyleOptionTab
    from views.main_window import _IconTabStyle

    class _ActiveNameTabStyle(_IconTabStyle):
        @staticmethod
        def _open(option) -> bool:
            return (isinstance(option, QStyleOptionTab)
                    and bool(option.state & QStyle.State_Selected))

        def drawControl(self, element, option, painter, widget=None):
            if element == QStyle.CE_TabBarTabLabel and self._open(option):
                QProxyStyle.drawControl(self, element, option, painter,
                                        widget)
                return
            super().drawControl(element, option, painter, widget)

        def sizeFromContents(self, kind, option, size, widget=None):
            if kind == QStyle.CT_TabBarTab and self._open(option):
                return QProxyStyle.sizeFromContents(self, kind, option,
                                                    size, widget)
            return super().sizeFromContents(kind, option, size, widget)

    style = _ActiveNameTabStyle(QApplication.style().name() or "Fusion")
    style.setParent(composer)
    composer._tab_style = style
    return style


class _PanelTabs(QTabWidget):
    """A side panel of the composer: tabs on top, as the properties panel
    always had. Empty, it says where its tabs went — and takes them back
    when one is dropped on it."""

    #: The icon of each page's tab. As Inkscape's docked dialogs: the open
    #: tab shows its icon and name, the others their icon alone (the name
    #: their tooltip) — so all fit on the bar (Marco, 2026-11-12).
    PAGE_ICONS = {"layout": "sheet_layout", "items": "sheet_items",
                  "props": "panel_properties", "views": "sheet_views",
                  "scenes": "scenes_thumbs"}

    def __init__(self, composer, side: str) -> None:
        super().__init__()
        self.composer = composer
        self.side = side
        bar = _PanelTabBar(composer, side)
        self.setTabBar(bar)
        from PySide6.QtCore import QSize
        from views.main_window import DOCK_TAB_ICON_PX
        bar.setIconSize(QSize(DOCK_TAB_ICON_PX, DOCK_TAB_ICON_PX))
        bar.setElideMode(Qt.ElideNone)
        bar.setStyle(_active_name_tab_style(composer))
        # The open tab grows to show its name, the others shrink to their
        # icon: measured again on every change of tab.
        self.currentChanged.connect(self._remeasure)
        self.setAcceptDrops(True)

    def _remeasure(self, *_a) -> None:
        bar = self.tabBar()
        bar.setIconSize(bar.iconSize())

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(TAB_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event) -> None:
        if not event.mimeData().hasFormat(TAB_MIME):
            super().dropEvent(event)
            return
        key = bytes(event.mimeData().data(TAB_MIME)).decode("utf-8")
        self.composer.move_page(key, self.side)
        event.acceptProposedAction()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count():
            return
        p = QPainter(self)
        p.setPen(self.palette().color(QPalette.PlaceholderText))
        p.drawText(self.rect().adjusted(12, 12, -12, -12),
                   Qt.AlignCenter | Qt.TextWordWrap,
                   tr("Drag a tab here"))
        p.end()


def bring_to_front(window) -> None:
    """Show ``window``, out of the taskbar if minimised, and raise it —
    ``show()`` alone leaves a minimised window where it is."""
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
    window.show()
    window.raise_()
    window.activateWindow()


class _EdgeSnapHit(tuple):
    """A snap hit along an edge: the ``(x, y, world_xyz, frame)`` of any hit,
    which tells the marker apart."""
    on_edge = True


def _clip_snap_edges(frame, page, world, depth):
    """The edges whose page box touches *frame*: far fewer to search on every
    move of the mouse."""
    import numpy as np
    x0, y0, x1, y1 = page[:, 0], page[:, 1], page[:, 2], page[:, 3]
    keep = (np.maximum(x0, x1) >= frame.x_mm - 0.5) \
        & (np.minimum(x0, x1) <= frame.x_mm + frame.w_mm + 0.5) \
        & (np.maximum(y0, y1) >= frame.y_mm - 0.5) \
        & (np.minimum(y0, y1) <= frame.y_mm + frame.h_mm + 0.5)
    return (page[keep], world[keep], None if depth is None else depth[keep])


def _closest_on_snap_edges(edges, frame, x_mm, y_mm):
    """``(squared distance, page x, page y, world_xyz)`` of the closest point
    to the cursor along *edges* and inside *frame*, or None. The world point
    is taken along the edge in the model: with a depth, one step on the page
    is not one step along the edge."""
    import numpy as np
    page, world, depth = edges
    if not len(page):
        return None
    ax, ay = page[:, 0], page[:, 1]
    dx, dy = page[:, 2] - ax, page[:, 3] - ay
    length2 = dx * dx + dy * dy
    with np.errstate(divide="ignore", invalid="ignore"):
        t = ((x_mm - ax) * dx + (y_mm - ay) * dy) / length2
    t = np.where(length2 > 1e-12, np.clip(t, 0.0, 1.0), 0.0)
    fx, fy = ax + t * dx, ay + t * dy
    inside = ((fx >= frame.x_mm - 0.5) & (fx <= frame.x_mm + frame.w_mm + 0.5)
              & (fy >= frame.y_mm - 0.5)
              & (fy <= frame.y_mm + frame.h_mm + 0.5))
    if not inside.any():
        return None
    d2 = np.where(inside, (fx - x_mm) ** 2 + (fy - y_mm) ** 2, np.inf)
    i = int(np.argmin(d2))
    s = float(t[i])
    if depth is not None:
        z0, z1 = float(depth[i, 0]), float(depth[i, 1])
        s = s * z0 / ((1.0 - s) * z1 + s * z0)
    w = world[i, 0] + s * (world[i, 1] - world[i, 0])
    return (float(d2[i]), float(fx[i]), float(fy[i]),
            (float(w[0]), float(w[1]), float(w[2])))


#: A point this close to an edge in metres (the registry's weld resolution)
#: already sits on it.
_ON_EDGE_TOL_M = 1e-4


def _resnap_anchor(memo, item, attr, wpts, tol, edges):
    """Where ``item.<attr>``, an anchored world point, goes when the model may
    have moved under it, as a list. A point on a corner goes with the nearest
    point within *tol*, as ever. One placed along an edge stays there while
    that edge passes through it, even with a corner in reach: re-attached to
    the nearest point, a cota on an edge near a corner would jump to the
    corner (#1219). Failing both, the nearest spot along an edge within *tol*.

    Which of the two a point is gets decided the first time it is seen, and
    *memo* keeps it: later, a corner left behind by a stretched wall sits on
    that wall too, and has to follow the corner. *edges* is called only if
    needed: a sheet with its cotas on corners never builds them."""
    import numpy as np
    w = np.asarray(getattr(item, attr), dtype=np.float64)
    tol_on = _ON_EDGE_TOL_M * _ON_EDGE_TOL_M
    point = None
    if len(wpts):
        d2 = ((wpts - w) ** 2).sum(axis=1)
        i = int(np.argmin(d2))
        if d2[i] <= tol_on:
            memo[(id(item), attr)] = (item, [float(v) for v in wpts[i]], False)
            return [float(v) for v in wpts[i]]
        if d2[i] <= tol * tol:
            point = wpts[i]
    foot = None
    on_edge = False
    found = edges()
    if found is not None and len(found[1]):
        a, b = found[1][:, 0], found[1][:, 1]
        ab = b - a
        length2 = (ab * ab).sum(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = ((w - a) * ab).sum(axis=1) / length2
        t = np.where(length2 > 1e-18, np.clip(t, 0.0, 1.0), 0.0)
        feet = a + t[:, None] * ab
        dist2 = ((feet - w) ** 2).sum(axis=1)
        j = int(np.argmin(dist2))
        on_edge = bool(dist2[j] <= tol_on)
        if dist2[j] <= tol * tol:
            foot = feet[j]
    held = memo.get((id(item), attr))
    cur = [float(v) for v in w]
    placed_on_edge = (held[2] if held is not None and held[0] is item
                      and held[1] == cur else on_edge)
    if on_edge and placed_on_edge:
        memo[(id(item), attr)] = (item, cur, True)
        return cur
    now = point if point is not None else foot
    if now is None:
        return cur
    out = [float(v) for v in now]
    memo[(id(item), attr)] = (item, out, point is None)
    return out


class ComposerWindow(QMainWindow):
    """Page canvas on the left, composition manager + properties on the
    right. Compositions live in ``scene.compositions`` and persist in the
    .igz; every mutation goes through the composer's own undo history."""

    def _apply_desk_colour(self) -> None:
        """The desk behind the sheet: slate on the dark chrome, a soft grey
        on the light one — slate there glared against the white paper
        (Marco, 2026-09-22)."""
        dark = self.palette().color(QPalette.Window).lightness() < 128
        self._view.setBackgroundBrush(QColor(70, 76, 84) if dark
                                      else QColor(200, 204, 210))

    def changeEvent(self, event) -> None:
        # The chrome flipped light/dark (views/theme.py): the desk follows.
        if event.type() in (QEvent.ApplicationPaletteChange,
                            QEvent.PaletteChange) and hasattr(self, "_view"):
            self._apply_desk_colour()
        super().changeEvent(event)
        if event.type() in (QEvent.ActivationChange,
                            QEvent.WindowStateChange):
            self._model_window_covered()

    # Whether this window covers the model window decides whether that one
    # paints (MainWindow.sync_covered_paint): a covered window's repaints
    # wait ~1 s each on the compositor, six per sheet rendered (19-11).
    def moveEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().moveEvent(event)
        self._model_window_covered()

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(event)
        self._model_window_covered()

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().hideEvent(event)
        self._model_window_covered()

    def _model_window_covered(self) -> None:
        sync = getattr(getattr(self, "_window", None), "sync_covered_paint",
                       None)
        if sync is not None:
            sync()

    def __init__(self, main_window) -> None:
        # A window of its own, not one OWNED by the model window: an owned
        # window has no taskbar button, always stays above the model and,
        # under Windows, minimises to a stub over the model's bottom-left
        # corner that cannot be moved. On its own it minimises to the
        # taskbar, goes behind the model, Alt+Tabs and moves to another
        # monitor as any program does. The model window closes it on quit.
        super().__init__(None)
        self.setWindowFlag(Qt.Window, True)
        self._window = main_window
        from views.floating_toolbar import watch_toolbars
        watch_toolbars(self)        # a torn-off bar gets a title and a ×
        import sys as _sys
        if _sys.platform == "darwin":
            # macOS has ONE menu bar, and a window without its own shows its
            # parent's: the model's menus — and their key equivalents — stayed
            # live over the composer, so Cmd+0 blanked the model window
            # (#114) and Cmd+Z / Cmd+C / Cmd+V would have acted on the model
            # too. A menu bar of its own (empty) hands the keys back to the
            # composer's shortcuts.
            from PySide6.QtWidgets import QMenuBar
            self.setMenuBar(QMenuBar(self))
        # Auto-render ("Auto"): the viewport announces every model
        # version; stale frames get a badge and, when auto is on and the
        # window is visible, the raster ones re-render by themselves after a
        # short quiet period. Vector frames (seconds each) wait for Update.
        from PySide6.QtCore import QSettings
        self._load_default_cota_style()
        self._auto_render = str(QSettings().value(
            "composer/auto_render", "1")) != "0"
        self._stale: set = set()
        self._sheet_version = None
        vp = getattr(main_window, "viewport", None)
        self._last_model_version = (vp.scene.version
                                    if vp is not None else None)
        self._view_edit = None            # FrameItem whose view is edited
        self._view_drag = None            # the gesture in progress
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.setInterval(400)
        self._auto_timer.timeout.connect(self._auto_render_stale)
        if vp is not None and hasattr(vp, "sceneVersionChanged"):
            vp.sceneVersionChanged.connect(self._on_model_version)
        self.render_cache: dict[int, QImage] = {}
        self.hlr_cache: dict[int, object] = {}
        self.hlr_kinds: dict[int, object] = {}     # line class per segment
        self.hlr_fills: dict[int, object] = {}     # section-cut rings, mm
        self.hlr_styles: dict[int, object] = {}    # layer pens per segment
        self.hlr_fill_styles: dict[int, object] = {}    # layer fill per ring
        self.edge_snap_cache: dict[int, object] = {}  # frame → (stamp, edges)
        self.snap_cache: dict[int, object] = {}   # frame → (page stamp, snap pts)
        self.circle_cache: dict[int, list] = {}   # frame → page-mm circles
        self.annot_cache: dict[int, list] = {}    # frame → model annotations
        self._images: dict[str, QImage] = {}
        self._updating = False
        self.history = ComposerHistory(on_change=self._on_history_change)
        # A script (run_python, the console) that edits a sheet's content:
        # see _on_sheets_edited_outside. Held weakly.
        import weakref
        from core.history import SHEET_CONTENT_LISTENERS
        SHEET_CONTENT_LISTENERS.append(
            weakref.WeakMethod(self._on_sheets_edited_outside))

        scene = main_window.viewport.scene
        if not scene.compositions:
            comp = Composicion()
            comp.frames.append(comp.default_frame())
            scene.compositions.append(comp)
        self.comp: Composicion = scene.compositions[0]

        self.set_document_title(None)
        self.resize(1280, 840)
        # Size, place, monitor and maximised as the user left them.
        geometry = QSettings().value("composer/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        self.tool_mode = "select"
        self.canvas = QGraphicsScene(self)
        view = ComposerCanvasView(self.canvas, self)
        view.setRenderHints(QPainter.Antialiasing
                            | QPainter.SmoothPixmapTransform)
        self._view = view
        self._apply_desk_colour()
        # Factory arrangement (Marco, 2026-09-14: «como están organizados
        # ahora es la que será por defecto»): the sheet-item tools down the
        # left; along the top, Sheet, then Draw, then Arrange — shown.
        self._build_sheet_toolbar()
        self._build_tools_toolbar()
        self._build_arrange_toolbar()

        panel = self._build_panel()
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QSplitter
        split = QSplitter(Qt.Horizontal)
        self._canvas_area = self._build_canvas_area(view)
        # «Views and sheets» on the left, the page in the middle, the
        # properties on the right: the two side panels fold away the same
        # way, each with its handle on the splitter line and its key.
        # The same Scenes-above-Sheets page as the main window's Sheets tab
        # (views/sheet_browser.py). Its key stays «views», so a side and
        # place the user gave it are kept.
        from views.sheet_browser import SheetsTab
        self.views_panel = SheetsTab(main_window, composer=self)
        self._pages["views"] = self.views_panel
        self._page_titles["views"] = tr("Sheets")
        # The scenes on a page of their own, beside the sheets (Marco,
        # 20-11): together, a double-click meant for a sheet placed a scene.
        self._pages["scenes"] = self.views_panel.scenes_page
        self._page_titles["scenes"] = tr("Scenes")
        # The sheets as pages (Marco, 19-11: «como un gestor de laminas … que
        # se muestren en miniatura»): the explorer's Thumbnails mode — the
        # same panel as the folders and the Print switch (PR #932), not a
        # second «Sheets» tab. A sheet's picture follows what the canvas
        # shows: any change on it (an edit, a render that landed, a new
        # paper) paints it again, 300 ms after the last one.
        self.canvas.changed.connect(
            lambda *_a: self._touch_sheet_page(self.comp))
        self._left_tabs = _PanelTabs(self, "left")
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.addWidget(self._left_tabs, 1)
        left.setMinimumWidth(200)
        self._left_panel = left
        self._side_panel = panel
        self._arrange_pages()
        split.addWidget(left)
        split.addWidget(self._canvas_area)
        split.addWidget(panel)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)      # the canvas absorbs resizes
        split.setStretchFactor(2, 0)
        split.setCollapsible(1, False)
        split.setHandleWidth(10)          # room for the sidebar handles
        self._splitter = split
        self._apply_side_sizes()
        split.splitterMoved.connect(lambda *_a: self._remember_side_sizes())
        self.setCentralWidget(split)

        # The same Model | sheets strip as the main window, in the status
        # bar's left end, marking the sheet that is open here.
        from views.sheet_tabs import SheetStatusBar
        bar = SheetStatusBar(self, on_model=self._show_model,
                             on_sheet=self.show_sheet,
                             on_new=self._new_sheet_tab,
                             on_menu=lambda i, pos: self.sheet_tab_menu(
                                 i, pos, self),
                             on_move=self.move_sheet)
        # Its messages are short and timed («Saved.»): the sheet tabs get
        # the room the main window keeps for its standing hint (Marco,
        # 21-11: about three tabs showed with the bar half empty).
        bar.set_message_reserve(12)
        self.setStatusBar(bar)
        self._build_window_actions()
        self._build_sidebar_handle()
        # Toolbar arrangement: what the user drags survives sessions; a
        # fresh profile shows the toolbars as they are laid out here
        # (tools left, sheet + arrange top) — the factory look (Marco,
        # 2026-09-14). Restored AFTER every toolbar exists (objectName).
        state = QSettings().value("composer/window_state")
        if state:
            self.restoreState(state)
            # Arrange's own setting stays the word on whether it shows.
            self._arrange_tb.setVisible(str(QSettings().value(
                "composer/arrange_toolbar", "1")) == "1")
        self._sheet_tabs = bar.tabs
        # Auto-render lives on the status row, right of the Model | sheet
        # tabs and before the cursor position (Marco, 2026-09-08: «abajo en
        # la fila donde están los botones del modelo y lámina, a la
        # derecha, antes de las x y y»).
        self.auto_check = QCheckBox(tr("Auto-render"))
        self.auto_check.setToolTip(tr(
            "Re-render the views by themselves when the model changes. "
            "Vector views keep their badge and wait for Update."))
        self.auto_check.setChecked(self._auto_render)
        self.auto_check.toggled.connect(self._set_auto_render)
        self.statusBar().addPermanentWidget(self.auto_check)
        # The value box (#…): a shape's size while it is drawn, or what is
        # typed for it -- the 3D view's measurements box, on the sheet.
        self._vcb_name = QLabel("")
        theme_style(self._vcb_name, "color:{muted}; padding:0 4px;")
        self._vcb_value = QLabel("")
        self._vcb_value.setMinimumWidth(110)
        self._vcb_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.statusBar().addPermanentWidget(self._vcb_name)
        self.statusBar().addPermanentWidget(self._vcb_value)
        self.show_typed_size(None)
        self._pos_label = QLabel("")
        self.statusBar().addPermanentWidget(self._pos_label)
        # QGIS-style zoom combo: fit modes + presets, editable percentage.
        self._zoom_combo = QComboBox()
        self._zoom_combo.setEditable(True)
        self._zoom_combo.setInsertPolicy(QComboBox.NoInsert)
        self._zoom_combo.setMinimumWidth(170)
        self._zoom_combo.addItem(tr("Fit page width"), "fitw")
        self._zoom_combo.addItem(tr("Fit page"), "fit")
        for pct in (800.0, 400.0, 200.0, 100.0, 50.0, 25.0, 12.5):
            self._zoom_combo.addItem(f"{pct:g}%", pct)
        self._zoom_combo.activated.connect(self._on_zoom_chosen)
        self._zoom_combo.lineEdit().returnPressed.connect(
            self._on_zoom_typed)
        self.statusBar().addPermanentWidget(self._zoom_combo)
        self._refresh_sheet_tabs()
        self.update_zoom_label()

        QShortcut(QKeySequence.Undo, self, activated=self._on_undo)
        QShortcut(QKeySequence.Redo, self, activated=self._on_redo)
        QShortcut(QKeySequence.Delete, self, activated=self._on_delete_item)
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self.duplicate_selected)
        QShortcut(QKeySequence("Ctrl+G"), self, activated=self.group_selected)
        QShortcut(QKeySequence("Ctrl+Shift+G"), self,
                  activated=self.ungroup_selected)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.lock_selected)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, activated=self.copy_style)
        QShortcut(QKeySequence("Ctrl+Shift+V"), self, activated=self.paste_style)
        # The document's Save lives on the model window's menu, whose
        # shortcuts do not reach this window; the sheets are part of the
        # same document (Marco, 2026-09-08: «me gustaría que haya
        # autoguardado o el icono de guardar en composiciones»).
        QShortcut(QKeySequence.Save, self, activated=self.save_document)
        QShortcut(QKeySequence.SaveAs, self, activated=self.save_document_as)
        # Ctrl+Tab: back to the model (#91, @pacaeiro); Ctrl+PgUp / PgDn:
        # the sheet before / after, as Calc walks its sheets.
        for seq in ("Ctrl+Tab", "Ctrl+Shift+Tab"):
            QShortcut(QKeySequence(seq), self, activated=self._show_model)
        QShortcut(QKeySequence("Ctrl+PgUp"), self,
                  activated=lambda: self.step_sheet(-1))
        QShortcut(QKeySequence("Ctrl+PgDown"), self,
                  activated=lambda: self.step_sheet(1))

        self._rebuild_canvas()

    def save_document(self) -> None:
        """Ctrl+S here saves the whole document — model and sheets."""
        slot = getattr(self._window, "_on_save", None)
        if slot is not None:
            slot()
            self.statusBar().showMessage(tr("Saved."), 2000)

    def save_document_as(self) -> None:
        slot = getattr(self._window, "_on_save_as", None)
        if slot is not None:
            slot()

    # ---- left tools toolbar (QGIS-style) -------------------------------------
    #: mode → (icon key, tooltip, drag?) — drag tools take a press-release
    #: extent, click tools place at the click point.
    TOOLS = (
        ("select", "select",
         "Select / move items. Arrow keys nudge 1 mm, Shift 10 mm, Alt 0.1 mm "
         "(Ctrl+Alt+click, or the right-click menu, picks the item underneath)",
         False),
        ("pan", "pan", "Pan the sheet (or drag with the middle button "
                       "anywhere)", False),
        ("zoom", "zoom",
         "Zoom: drag up to zoom in, down to zoom out, around the point you "
         "pressed (Ctrl+wheel does the same with any tool)", False),
        ("zoom_ventana", "zoom_window",
         "Zoom window: drag a box and the view fills with it (a click "
         "zooms in on the point)", False),
        ("estilo", "eyedropper",
         "Format painter: click an item to copy its style, then click the "
         "items to paste it on (Esc to finish)", False),
        ("vista", "comp_vista", "Add a model-view frame (two clicks or drag)", True),
        ("texto", "text", "Add a text block", False),
        ("etiqueta", "comp_etiqueta",
         "Add a label with a leader (click the point, then where the text "
         "goes)", True),
        ("nivel", "comp_nivel",
         "Add a level mark (click a point of a model view: it reads its "
         "height)", False),
        ("llamada", "comp_llamada",
         "Add a detail callout: box the part of a view another drawing "
         "enlarges (two clicks or drag); the bubble names the detail and "
         "its sheet", True),
        ("imagen", "image", "Add an image", False),
        ("cajetin", "comp_cajetin", "Add the title block", False),
        ("escala", "comp_escala", "Add a graphic scale bar", False),
        ("norte", "comp_norte", "Add a north arrow", False),
        ("leyenda", "comp_leyenda", "Add the layer legend", False),
        ("indice", "comp_indice",
         "Add a sheet index: the table of contents of the document's "
         "sheets, kept up to date", False),
        ("tabla_bim", "comp_tabla_bim",
         "Add a BIM table: the model's BIM objects and their quantities "
         "(a schedule of doors, windows, areas...), kept up to date",
         False),
        ("perfil", "comp_perfil",
         "Add a terrain profile along a traced path (two clicks or drag)", True),
        ("linea", "line", "Draw a line (two clicks or drag; Shift locks it horizontal or vertical)", True),
        ("flecha", "comp_flecha", "Draw an arrow (two clicks or drag; Shift locks it horizontal or vertical)", True),
        ("terreno", "comp_terreno",
         "Draw a ground line: the terrain of an elevation, with earth "
         "ticks, a hatched band or a filled band under it (two clicks or "
         "drag; Shift locks it horizontal or vertical)", True),
        ("rect", "rectangle", "Draw a rectangle (two clicks or drag)", True),
        ("elipse", "circle", "Draw an ellipse (two clicks or drag)", True),
        ("poligono", "polygon", "Draw a polygon (two clicks or drag)", True),
        ("cota", "dimension",
         "Draw a dimension: two points and the line's offset. Shift "
         "forces it straight (horizontal or vertical) WITHOUT moving "
         "the points, so it keeps what it snapped to", True),
        ("cota_cadena", "dimension_chain",
         "Chain dimensions the way AutoCAD does: every click adds the "
         "next cota from the last point, on the same line. Select a cota "
         "first and it carries on from that one; otherwise give it two "
         "points and the offset. Click the last point or Esc to end (the "
         "total is stacked above); Shift forces the chain straight", False),
        ("cota_base", "dimension_baseline",
         "Baseline dimensions, the way AutoCAD does: every cota measures "
         "from the SAME first point, each one stacked a row further out. "
         "Select a cota first and it carries on from that one; otherwise "
         "give it two points and the offset. Esc ends the run, Shift "
         "forces them all straight", False),
        ("cota_ang", "dimension_angular",
         "Draw an angular dimension (vertex, two points, then the arc). "
         "Shift puts an arm on an exact multiple of 15\u00b0 — the second "
         "one measured from the first, so the angle comes out round", False),
        ("cota_radio", "dimension_radius",
         "Draw a radius dimension: click ON a circle or arc of the drawing "
         "and it takes the centre and the radius by itself (the click "
         "picks the side the line leaves by). Elsewhere, click the centre, "
         "then a point on the arc. Ctrl makes it a diameter. The line "
         "always reaches the centre and the symbol (R / \u00d8) goes with "
         "the value, as the standard asks", False),
    )

    #: The tools' names — their text in F3 and wherever an action is
    #: listed. The long sentence of TOOLS is the tooltip: as a name it was
    #: F3's row, cut off halfway (Marco, 2026-09-28).
    TOOL_NAMES = {
        "select": "Select", "pan": "Pan", "zoom": "Zoom",
        "zoom_ventana": "Zoom window", "estilo": "Format painter",
        "vista": "Model view", "texto": "Text", "etiqueta": "Label",
        "nivel": "Level mark", "llamada": "Detail callout", "imagen": "Image",
        "cajetin": "Title block", "escala": "Scale bar",
        "norte": "North arrow", "leyenda": "Layer legend",
        "indice": "Sheet index", "tabla_bim": "BIM table",
        "perfil": "Terrain profile", "linea": "Line", "flecha": "Arrow",
        "terreno": "Ground line", "rect": "Rectangle", "elipse": "Ellipse",
        "poligono": "Polygon", "cota": "Dimension",
        "cota_cadena": "Chain dimension", "cota_base": "Baseline dimension",
        "cota_ang": "Angular dimension", "cota_radio": "Radius dimension",
    }

    def set_toolbar_icon_size(self, px: int) -> None:
        """Every toolbar of the composer at ``px`` (Preferences ▸ General)."""
        from PySide6.QtWidgets import QToolBar
        for tb in self.findChildren(QToolBar):
            tb.setIconSize(QSize(int(px), int(px)))

    #: The drawing tools go on a bar of their own along the TOP: 23 tools in
    #: one vertical bar at 32 px ran past a laptop's 768 px and the last
    #: ones vanished behind the overflow chevron (Marco, 2026-09-14). The
    #: sheet-item tools (14) stay at the left, the usual convention for sheets.
    DRAW_TOOLS = ("linea", "flecha", "terreno", "rect", "elipse", "poligono",
                  "cota", "cota_cadena", "cota_base", "cota_ang",
                  "cota_radio")

    def _build_tools_toolbar(self) -> None:
        from PySide6.QtGui import QAction, QActionGroup
        from PySide6.QtWidgets import QToolBar
        from views.icons import tool_icon
        tb = QToolBar(tr("Composer tools"), self)
        tb.toggleViewAction().setStatusTip(tr("Show or hide this toolbar."))
        tb.setObjectName("composer_tools")
        tb.setOrientation(Qt.Vertical)
        tb.setIconSize(QSize(toolbar_icon_px(), toolbar_icon_px()))
        draw = QToolBar(tr("Draw"), self)
        draw.toggleViewAction().setStatusTip(tr("Show or hide this toolbar."))
        draw.setObjectName("composer_draw")
        draw.setIconSize(QSize(toolbar_icon_px(), toolbar_icon_px()))
        group = QActionGroup(self)
        group.setExclusive(True)
        self._tool_actions = {}
        for mode, icon_key, tip, _drag in self.TOOLS:
            act = QAction(tool_icon(icon_key),
                          tr(self.TOOL_NAMES.get(mode, tip)), self)
            act.setToolTip(tr(tip))
            act.setProperty("icon_key", icon_key)   # redrawn on theme change
            act.setCheckable(True)
            act.setChecked(mode == "select")
            act.triggered.connect(
                lambda _c, m=mode: self._set_tool_mode(m))
            group.addAction(act)
            (draw if mode in self.DRAW_TOOLS else tb).addAction(act)
            self._tool_actions[mode] = act
        self.addToolBar(Qt.LeftToolBarArea, tb)
        self.addToolBar(Qt.TopToolBarArea, draw)
        self._tools_tb = tb
        self._draw_tb = draw
        from views.icons import style_overflow_button
        style_overflow_button(tb)
        style_overflow_button(draw)

    def _set_tool_mode(self, mode: str) -> None:
        if hasattr(self, "_view"):
            self._view.cancel_placement()
        self.tool_mode = mode
        if hasattr(self, "_view"):
            self._view.show_tool_cursor()
        if mode == "estilo":
            # The format painter starts by taking a style: the first click
            # copies, every later click pastes.
            self._painter_armed = True
            self.statusBar().showMessage(tr(
                "Format painter: click the item whose style you want to "
                "copy."), 6000)
        if mode == "imagen":
            # the image tool needs its file first; place at margins
            self._on_add_image()
            self._set_tool_mode("select")
            self._tool_actions["select"].setChecked(True)

    #: Tools that stay armed after placing, for the next one: ONLY the
    #: dimensions — AutoCAD keeps a dimension command running until Esc or
    #: the Select tool (Marco, 2026-09-08: «acoto una medida bien, pero
    #: quiero seguir acotando… que siga activo ese comando a no ser que
    #: apriete Esc o haga clic en el icono del cursor»). Every other tool
    #: hands back to Select after one item — the same afternoon, having
    #: tried it on all of them: «creo que fue mala idea repetir el
    #: comando, tal vez eso solo para lo que es acotar».
    STICKY_TOOLS = frozenset(("cota", "cota_ang", "cota_radio"))

    def _after_place(self) -> None:
        """The tool just placed something: keep it armed if it is one of
        the repeatable ones, else back to Select."""
        if self.tool_mode in self.STICKY_TOOLS:
            return
        self.tool_mode = "select"
        self._tool_actions["select"].setChecked(True)

    def _etiqueta_at_page(self, x_mm: float, y_mm: float):
        """The label whose text block covers page point (x, y), topmost
        first, or ``None``."""
        best = None
        for et in getattr(self.comp, "etiquetas", []) or []:
            if getattr(et, "locked", False):
                continue
            if (et.x_mm - TEXT_BG_PAD_MM <= x_mm
                    <= et.x_mm + etiqueta_ink_w_mm(et) + TEXT_BG_PAD_MM
                    and et.y_mm - TEXT_BG_PAD_MM <= y_mm
                    <= et.y_mm + _label_block_h(et) + TEXT_BG_PAD_MM):
                if best is None or getattr(et, "z", 0.0) >= getattr(best, "z", 0.0):
                    best = et
        return best

    def place_tool(self, x0: float, y0: float, x1: float, y1: float,
                   sep_mm: float = 0.0, anchors=None, hit_a=None,
                   axis: str = "") -> None:
        """A click (or drag) landed on the page with a placement tool
        armed: create the item there, through the history. ``anchors``
        (cota only) is ``(frame, a_world, b_world)`` when both measured
        points snapped to the same frame's geometry."""
        mode = self.tool_mode
        w = abs(x1 - x0)
        h = abs(y1 - y0)
        x = min(x0, x1)
        y = min(y0, y1)
        item = None
        if mode == "vista":
            item = MarcoVista(x_mm=x, y_mm=y,
                              w_mm=max(w, 60.0), h_mm=max(h, 50.0),
                              style=NEW_FRAME_STYLE)
        elif mode == "texto":
            item = TextoItem(x_mm=x0, y_mm=y0, text=tr("Text"))
        elif mode == "etiqueta":
            # first click = the pointed-at spot, second = the text block.
            # A second click ON an existing label adds the spot to THAT
            # label as another leader (one word, several arrows — Marco,
            # 2026-09-14: «señalar 2 o 3 cosas con la misma etiqueta»).
            target = self._etiqueta_at_page(x1, y1)
            if target is not None:
                anchor_uid, a_world = "", None
                if hit_a is not None and hit_a[3] is not None:
                    frame = hit_a[3]
                    if not frame.uid:
                        import uuid
                        frame.uid = uuid.uuid4().hex
                    anchor_uid, a_world = frame.uid, list(hit_a[2])
                before = [dict(ld) for ld in (target.leaders or [])]
                after = before + [{"ax_mm": x0 - target.x_mm,
                                   "ay_mm": y0 - target.y_mm,
                                   "anchor_uid": anchor_uid,
                                   "a_world": a_world}]
                self._pending_sel = target
                self.history.execute(EditItemCommand(
                    target, {"leaders": after}, {"leaders": before}))
                self._after_place()
                return
            item = EtiquetaItem(x_mm=x1, y_mm=y1, ax_mm=x0 - x1,
                                ay_mm=y0 - y1, text=tr("Label"))
            if hit_a is not None and hit_a[3] is not None:
                frame = hit_a[3]
                if not frame.uid:
                    import uuid
                    frame.uid = uuid.uuid4().hex
                item.anchor_uid = frame.uid
                item.a_world = list(hit_a[2])
                self._follow_anchor(item, "a_world")
        elif mode == "nivel":
            style = dict(getattr(self, "_last_nivel_style", None) or {})
            # Born in the document's units. A remembered look may carry a
            # unit from the last mark; the document wins, the same way a
            # new cota does (issue #403).
            style.update(self._document_length_style())
            item = NivelItem(x_mm=x0, y_mm=y0, **style)
            # An elevation's page rows ARE the model's heights, so even a
            # click that snapped to nothing knows its own level.
            host = self.frame_at_page(x0, y0)
            if host is not None:
                z = self.frame_level_at(host, x0, y0)
                if z is not None:
                    item.z_m = z
                if host.view_key == "std:top":
                    item.symbol = "circle"
            if hit_a is not None and hit_a[3] is not None:
                frame = hit_a[3]
                if not frame.uid:
                    import uuid
                    frame.uid = uuid.uuid4().hex
                item.anchor_uid = frame.uid
                item.a_world = [float(v) for v in hit_a[2]]
                self._follow_anchor(item, "a_world")
                item.x_mm, item.y_mm = float(hit_a[0]), float(hit_a[1])
                # a plan (looking down) wants the plan symbol
                if frame.view_key == "std:top":
                    item.symbol = "circle"
        elif mode == "llamada":
            item = LlamadaItem(x_mm=x, y_mm=y, w_mm=max(w, 8.0),
                               h_mm=max(h, 8.0),
                               number=str(len(self.comp.llamadas) + 1))
            item.bx_mm = item.w_mm + item.bubble_mm
            item.by_mm = -item.bubble_mm * 0.9
            cx, cy = x + item.w_mm / 2.0, y + item.h_mm / 2.0
            # bound to the frame it was drawn on: it moves along
            host = next((f for f in reversed(self.comp.frames)
                         if f.x_mm <= cx <= f.x_mm + f.w_mm
                         and f.y_mm <= cy <= f.y_mm + f.h_mm), None)
            if host is not None:
                if not host.uid:
                    import uuid
                    host.uid = uuid.uuid4().hex
                item.frame_uid = host.uid
        elif mode == "cajetin":
            if self.comp.cajetin is None:
                self._on_add_cajetin()
        elif mode == "escala":
            n = self.comp.frames[0].scale_n if self.comp.frames else 100.0
            item = BarraEscala(x_mm=x0, y_mm=y0, scale_n=n)
        elif mode == "norte":
            item = FlechaNorte(x_mm=x0, y_mm=y0)
        elif mode == "leyenda":
            from core.layers import legend_rows
            rows, swatches = legend_rows(self._scene())
            item = Leyenda(x_mm=x0, y_mm=y0, rows=rows, swatches=swatches)
        elif mode == "indice":
            item = IndiceLaminas(x_mm=x0, y_mm=y0, title=tr("SHEET INDEX"))
        elif mode == "tabla_bim":
            item = TablaBim(x_mm=x0, y_mm=y0, title=tr("BIM SCHEDULE"))
        elif mode == "perfil":
            paths = getattr(self._scene(), "geo_paths", None) or []
            item = PerfilTerreno(x_mm=x, y_mm=y, w_mm=max(w, 80.0),
                                 h_mm=max(h, 40.0),
                                 path_index=self._perfil_default_path(paths))
        elif mode in self.SHAPE_TOOLS:
            item = FormaItem(kind=mode,
                             **self._shape_box(mode, x0, y0, x1, y1))
            if mode == "terreno":
                # a ground line reads as ground: a heavier pen and the
                # sheet's remembered look
                item.stroke_mm = 0.5
                for k, v in (getattr(self, "_last_ground_style", None)
                             or {}).items():
                    setattr(item, k, v)
        elif mode == "cota":
            item = self._new_cota((x0, y0), (x1, y1), sep_mm, anchors, axis)
        if item is not None:
            item.z = self._next_z()         # new items land on top (QGIS)
            self._pending_sel = item
            cmd = AddItemCommand(self.comp, item)
            self.history.execute(cmd)
            if mode in self.SHAPE_TOOLS:
                self._last_drawn = (item, (x0, y0), (x1, y1), cmd)
        self._after_place()

    #: The drawing shapes. Lines run corner to corner of their box.
    SHAPE_TOOLS = ("linea", "flecha", "terreno", "rect", "elipse",
                   "poligono")
    LINE_TOOLS = ("linea", "flecha", "terreno")

    @classmethod
    def _shape_box(cls, kind, x0, y0, x1, y1) -> dict:
        """The box of a shape drawn from (x0, y0) to (x1, y1)."""
        x, y, w, h = min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)
        if kind in cls.LINE_TOOLS:
            # a line's box legitimately degenerates to zero in one
            # axis — clamping tilted every snapped horizontal by 2 mm
            return {"x_mm": x, "y_mm": y, "w_mm": w, "h_mm": h,
                    "invert": (x1 < x0) != (y1 < y0)}
        return {"x_mm": x, "y_mm": y, "w_mm": max(w, 2.0),
                "h_mm": max(h, 2.0)}

    # ---- typed sizes (the value box) ---------------------------------------
    _VCB_IDLE_STYLE = (
        "color:#0F141B; background:#FFFFFF; border:1px solid #9aa3ad;"
        "border-radius:3px; padding:2px 8px;")
    _VCB_ACTIVE_STYLE = (
        "color:#0F141B; background:#FFF3C4; border:1px solid #E0A800;"
        "border-radius:3px; padding:2px 8px;")

    def show_typed_size(self, kind, text: str = "",
                        typing: bool = False) -> None:
        """The value box: hidden when ``kind`` is None, else «Length» or
        «Dimensions» and ``text`` (what is typed, highlighted)."""
        name, value = getattr(self, "_vcb_name", None), \
            getattr(self, "_vcb_value", None)
        if name is None or value is None:
            return
        shown = kind is not None
        name.setVisible(shown)
        value.setVisible(shown)
        if not shown:
            return
        name.setText(tr("Length") if kind in self.LINE_TOOLS
                     else tr("Dimensions"))
        value.setText(text)
        value.setStyleSheet(self._VCB_ACTIVE_STYLE if typing
                            else self._VCB_IDLE_STYLE)

    def last_drawn_shape(self):
        """``(item, start, end)`` of the shape just drawn while a typed
        size may still change it: nothing done since, and it is the one
        item selected. Else None."""
        last = getattr(self, "_last_drawn", None)
        if last is None or self.tool_mode != "select":
            return None
        item, start, end, cmd = last
        top = self.history._undo[-1] if self.history._undo else None
        selected = [it.model for it in self.canvas.selectedItems()
                    if isinstance(it, _SheetItem)]
        if top is not cmd or selected != [item] or item not in self.comp.shapes:
            return None
        return item, start, end

    def resize_last_drawn(self, end) -> None:
        """Give the shape just drawn the new far point ``end``: its first
        point stays. One undo step."""
        item, start, _end, _cmd = self._last_drawn
        after = self._shape_box(item.kind, start[0], start[1], end[0], end[1])
        before = {k: getattr(item, k) for k in after}
        cmd = EditItemCommand(item, after, before)
        self._pending_sel = item
        self.history.execute(cmd)
        self._mark_dirty()
        self._rebuild_canvas()
        self._reselect([item])
        self._last_drawn = (item, start, tuple(end), cmd)

    def _new_cota(self, a, b, sep_mm: float, anchors=None,
                  axis: str = "") -> CotaItem:
        """A cota from page point *a* to *b* in the sheet's remembered
        style, anchored when both points snapped to one frame. ``axis``
        forces the dimension line horizontal or vertical (AutoCAD's
        DIMLINEAR) instead of measuring the segment itself."""
        n = self.comp.frames[0].scale_n if self.comp.frames else 100.0
        style = dict(getattr(self, "_last_cota_style", None) or {})
        # The document's units, every time. The remembered style used to
        # carry ``units`` and ``decimals``, so a feet document still bore
        # metre cotas (issue #403). The look (text, ends, colour) stays.
        style.update(self._document_length_style())
        style["show_unit"] = self._document_shows_unit()
        # The gap line → baseline. Rafael's sheet shows about a quarter of
        # the text height (AutoCAD's DIMGAP); 0.5 mm reads like it at the
        # 2.5 mm text a new cota takes.
        style.setdefault("offset_mm", 0.5)
        # The text runs ALONG the line (ISO's first method, the one on
        # Rafael's sheet: a vertical cota reads bottom-to-top at the left
        # of its line); the horizontal orientation straddled the line and
        # is off the menu (Marco, 2026-09-20, holding his sheet against
        # Rafael's: «todavía no se ve como la norma»).
        style["text_align"] = "aligned"
        # Rule 1: the text goes ABOVE the line — «el texto ahí abajo es
        # impensable» (Rafael, 06:00). ISO is the only standard on offer
        # for now (Marco, 2026-09-20: «hagamos las ISO por ahora, la
        # alemana o japonesa quítalo para otras releases futuras… en
        # posición de texto sé restrictivo»), so a new cota is born above
        # whatever the document or the remembered style say — the other
        # positions still paint, for drawings that already carry them.
        style["text_pos"] = "above"
        # …and over the MIDDLE of the line: where the words sit along it
        # is placed per cota, never inherited (Marco's sheet of 2026-09-20
        # had every number at an end because one dragged cota had taught
        # the rest). The factory ends are Rafael's arrows — «esa es la que
        # deberá acotar por defecto» —, while the dataclass keeps «tick»
        # so a sheet from before the field existed still draws its ticks.
        style["text_along"] = "middle"
        style.setdefault("ends", "arrow")
        item = CotaItem(x_mm=a[0], y_mm=a[1], dx_mm=b[0] - a[0],
                        dy_mm=b[1] - a[1], scale_n=n, sep_mm=sep_mm,
                        axis=axis, **style)
        if anchors is not None:
            frame, a_world, b_world = anchors
            if not frame.uid:
                import uuid
                frame.uid = uuid.uuid4().hex
            item.anchor_uid = frame.uid
            item.a_world = list(a_world)
            item.b_world = list(b_world)
            item.scale_n = frame.scale_n
            # Take the hold now, while both points sit on their vertices.
            self._follow_anchor(item, "a_world")
            self._follow_anchor(item, "b_world")
        return item

    def place_chain_cota(self, a, b, sep_mm: float, anchors=None,
                         axis: str = "") -> CotaItem:
        """One segment of a chain: placed through the history like any
        item, but the tool stays armed for the next point."""
        item = self._new_cota(a, b, sep_mm, anchors, axis)
        item.z = self._next_z()
        self._pending_sel = item
        self.history.execute(AddItemCommand(self.comp, item))
        return item

    def place_chain_total(self, a, b, sep_mm: float, segments,
                          anchors=None, axis: str = "") -> CotaItem:
        """The chain's total, stacked one row beyond its dimension line
        (a text height plus clearances, on the side the chain sits)."""
        import math as _math
        text_mm = max((float(getattr(c, "text_mm", 2.8)) for c in segments),
                      default=2.8)
        step = text_mm * 2.0 + 2.5
        sep = sep_mm + (step if sep_mm >= 0 else -step)
        p1 = segments[0]
        if axis in ("h", "v"):
            # the chain's line is one page row (or column); the total sits
            # a row further out, measured from the total's own first point
            (l0x, l0y), _ = p1.line_points()
            line = (p1.x_mm + l0x, p1.y_mm + l0y)
            out = step if sep_mm >= 0 else -step
            sep = ((line[1] - a[1]) + out if axis == "h"
                   else (line[0] - a[0]) + out)
        else:
            # the total runs along the chain line: its own normal is a→b's,
            # so measure the stack from the chain line, not from a→b
            nx, ny = p1.normal()
            chain_line = (p1.x_mm + nx * p1.sep_mm, p1.y_mm + ny * p1.sep_mm)
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = _math.hypot(dx, dy)
            if length > 1e-9:
                tnx, tny = -dy / length, dx / length
                on_line = ((chain_line[0] - a[0]) * tnx
                           + (chain_line[1] - a[1]) * tny)
                sep = on_line + (step if sep_mm >= 0 else -step)
        item = self._new_cota(a, b, sep, anchors, axis)
        item.z = self._next_z()
        self._pending_sel = item
        self.history.execute(AddItemCommand(self.comp, item))
        return item

    def place_radial(self, centre, arc_point, kind: str = "radius") -> None:
        """The radius / diameter tool's two clicks landed: the centre and a
        point on the arc. The scale comes from the frame the centre fell
        in, so the value reads in model units like every other cota."""
        import math as _math
        r = _math.hypot(arc_point[0] - centre[0], arc_point[1] - centre[1])
        if r < 0.5:
            return
        host = self.frame_at_page(centre[0], centre[1])
        n = (host.scale_n if host is not None
             else (self.comp.frames[0].scale_n if self.comp.frames else 100.0))
        style = dict(getattr(self, "_last_cota_style", None) or {})
        keep = {k: v for k, v in style.items()
                if k in ("text_mm", "stroke_mm",
                         "color", "text_color", "ends", "text_bg",
                         "text_bg_opacity", "offset_mm")}
        keep.update(self._document_length_style())
        keep["show_unit"] = self._document_shows_unit()
        item = CotaRadialItem(
            x_mm=centre[0], y_mm=centre[1], radius_mm=r, scale_n=n,
            kind=("diameter" if kind == "diameter" else "radius"),
            angle_deg=_math.degrees(_math.atan2(arc_point[1] - centre[1],
                                                arc_point[0] - centre[0])),
            **keep)
        item.z = self._next_z()
        self._pending_sel = item
        self.history.execute(AddItemCommand(self.comp, item))
        self._after_place()

    def place_angular(self, vertex, a, b, radius_mm: float) -> None:
        """The angular tool's four clicks landed: vertex, a point on each
        side, and the arc's radius."""
        import math as _math
        radius = max(2.0, float(radius_mm))
        style = dict(getattr(self, "_last_cota_style", None) or {})
        keep = {k: v for k, v in style.items()
                if k in ("text_mm", "stroke_mm", "color", "text_color")}
        item = CotaAngularItem(x_mm=vertex[0], y_mm=vertex[1],
                               ax_mm=a[0] - vertex[0], ay_mm=a[1] - vertex[1],
                               bx_mm=b[0] - vertex[0], by_mm=b[1] - vertex[1],
                               radius_mm=radius, **keep)
        if _math.hypot(item.ax_mm, item.ay_mm) < 1e-6 or \
                _math.hypot(item.bx_mm, item.by_mm) < 1e-6:
            return
        item.z = self._next_z()
        self._pending_sel = item
        self.history.execute(AddItemCommand(self.comp, item))
        self._after_place()

    def update_cursor_label(self, x: float, y: float) -> None:
        self._pos_label.setText(f"x: {x:.1f} mm  y: {y:.1f} mm")
        rh, rv = getattr(self, "ruler_h", None), getattr(self, "ruler_v", None)
        if rh is not None:
            rh.set_cursor_mm(x)
        if rv is not None:
            rv.set_cursor_mm(y)

    # ---- zoom (QGIS-style combo) ---------------------------------------------
    def _px_per_mm(self) -> float:
        """Screen pixels per PAPER millimetre at 100% (true paper size)."""
        return self._view.logicalDpiX() / 25.4

    def zoom_percent(self) -> float:
        return self._view.transform().m11() / self._px_per_mm() * 100.0

    def set_zoom(self, pct: float) -> None:
        """Zoom to *pct* percent of true paper size, keeping the view
        centred where it was."""
        pct = max(1.0, min(float(pct), 1600.0))
        center = self._view.mapToScene(
            self._view.viewport().rect().center())
        s = pct / 100.0 * self._px_per_mm()
        self._view.setTransform(QTransform().scale(s, s))
        self._view.centerOn(center)
        self.update_zoom_label()

    def zoom_fit_page(self) -> None:
        pw, ph = self.comp.page_size_mm()
        self._view.fitInView(QRectF(-5, -5, pw + 10, ph + 10),
                             Qt.KeepAspectRatio)
        self.update_zoom_label()

    def zoom_fit_width(self) -> None:
        pw, _ph = self.comp.page_size_mm()
        vw = max(self._view.viewport().width(), 1)
        s = vw / (pw + 10.0)
        y = self._view.mapToScene(
            self._view.viewport().rect().center()).y()
        self._view.setTransform(QTransform().scale(s, s))
        self._view.centerOn(QPointF(pw / 2.0, y))
        self.update_zoom_label()

    def _on_zoom_chosen(self, index: int) -> None:
        data = self._zoom_combo.itemData(index)
        if data == "fitw":
            self.zoom_fit_width()
        elif data == "fit":
            self.zoom_fit_page()
        elif data is not None:
            self.set_zoom(float(data))

    def _on_zoom_typed(self) -> None:
        text = self._zoom_combo.lineEdit().text().strip().rstrip("%")
        try:
            self.set_zoom(float(text.replace(",", ".")))
        except ValueError:
            self.update_zoom_label()

    def update_zoom_label(self) -> None:
        self._sync_item_caches()      # the zoom decides which caches still fit
        view = getattr(self, "_view", None)
        if view is not None and hasattr(view, "update_pan_range"):
            view.update_pan_range()   # the zoom decides how far the page pans
        if not hasattr(self, "_zoom_combo") or not hasattr(self, "_view"):
            return
        self._zoom_combo.blockSignals(True)
        self._zoom_combo.setEditText(f"{self.zoom_percent():.1f}%")
        self._zoom_combo.blockSignals(False)

    # ---- panel ---------------------------------------------------------------
        self._refresh_rulers()

    def _build_panel(self) -> QWidget:
        from PySide6.QtWidgets import QListWidget, QTabWidget
        panel = QWidget()
        panel.setMinimumWidth(230)        # resizable via the splitter
        outer = QVBoxLayout(panel)

        self._tabs = _PanelTabs(self, "right")
        outer.addWidget(self._tabs, 1)

        # -- tab Diseño: page + sheet manager
        dis = QWidget()
        dis_lay = QVBoxLayout(dis)

        # Composition manager
        mgr = QHBoxLayout()
        self.comp_combo = QComboBox()
        self.comp_combo.setEditable(True)
        self.comp_combo.setInsertPolicy(QComboBox.NoInsert)
        self.comp_combo.setToolTip(tr("Type to rename the sheet"))
        self._reload_comp_combo()
        self.comp_combo.currentIndexChanged.connect(self._on_comp_switched)
        self.comp_combo.lineEdit().editingFinished.connect(self._on_comp_rename)
        mgr.addWidget(self.comp_combo, 1)
        for text, tip, slot in ((tr("+"), tr("New sheet"), self._on_comp_add),
                                (tr("⧉"), tr("Duplicate sheet"),
                                 self._on_comp_dup),
                                (tr("−"), tr("Delete sheet"),
                                 self._on_comp_del)):
            b = QPushButton(text)
            b.setFixedWidth(28)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            mgr.addWidget(b)
        tpl_btn = QPushButton(tr("Templates…"))
        tpl_btn.setToolTip(tr(
            "Save this sheet as a template, start a new sheet from one, or "
            "pick the template every new sheet uses."))
        tpl_btn.clicked.connect(self._on_templates_menu)
        mgr.addWidget(tpl_btn)
        dis_lay.addLayout(mgr)
        fields_note = QLabel(local_field_names(tr(
            "Dynamic fields for texts and the title block: {proyecto} "
            "{autor} {lamina} {escala} {escena} {fecha} {archivo} {hoja} "
            "{total} {juego}")) + "\n" + tr(
            "BIM values: {bim:IfcWindow.count}, {bim:IfcSlab.area}, "
            "{bim:layer=Walls.IfcWall.volume}, {bim:outline:2=Ground "
            "floor.IfcWindow.count}"))
        fields_note.setWordWrap(True)
        theme_style(fields_note, "color:{muted}; font-size: 11px;")
        dis_lay.addWidget(fields_note)

        # Page
        form = QFormLayout()
        self.paper_combo = QComboBox()
        # ISO, then ANSI and ARCH (#1799), then a size of one's own.
        prev = None
        for key in PAPER_SIZES_MM:
            series = key.split(" ")[0] if " " in key else "ISO"
            if prev is not None and series != prev:
                self.paper_combo.insertSeparator(self.paper_combo.count())
            prev = series
            self.paper_combo.addItem(key, key)
        self.paper_combo.insertSeparator(self.paper_combo.count())
        self.paper_combo.addItem(tr("Custom size"), CUSTOM_PAPER)
        self.paper_combo.currentIndexChanged.connect(self._on_page_changed)
        form.addRow(tr("Paper"), self.paper_combo)
        # Width × height of a custom paper, shown only for that one.
        self.paper_w_spin = QDoubleSpinBox()
        self.paper_h_spin = QDoubleSpinBox()
        for sp in (self.paper_w_spin, self.paper_h_spin):
            sp.setRange(CUSTOM_PAPER_MIN_MM, CUSTOM_PAPER_MAX_MM)
            sp.setDecimals(1)
            sp.setSuffix(" mm")
            sp.setKeyboardTracking(False)       # rebuild once, not per key
            sp.valueChanged.connect(self._on_custom_paper_changed)
        self.paper_w_spin.setToolTip(tr("Paper width"))
        self.paper_h_spin.setToolTip(tr("Paper height"))
        size_row = QWidget()
        size_lay = QHBoxLayout(size_row)
        size_lay.setContentsMargins(0, 0, 0, 0)
        size_lay.addWidget(self.paper_w_spin, 1)
        size_lay.addWidget(QLabel("×"))
        size_lay.addWidget(self.paper_h_spin, 1)
        self._paper_size_row = size_row
        self._paper_form = form
        form.addRow(tr("Size"), size_row)
        form.setRowVisible(size_row, False)
        self.landscape_check = QCheckBox(tr("Landscape"))
        self.landscape_check.toggled.connect(self._on_page_changed)
        form.addRow("", self.landscape_check)
        self.border_check = QCheckBox(tr("Sheet border"))
        self.border_check.setToolTip(tr(
            "Draw a border on the margin rectangle, on screen and in print."))
        self.border_check.toggled.connect(self._on_border_changed)
        form.addRow("", self.border_check)
        self.border_mm = QDoubleSpinBox()
        self.border_mm.setRange(0.1, 3.0)
        self.border_mm.setSingleStep(0.1)
        self.border_mm.setSuffix(" mm")
        self.border_mm.setValue(0.5)
        self.border_mm.valueChanged.connect(self._on_border_changed)
        form.addRow(tr("Border width"), self.border_mm)
        self.border_radius = QDoubleSpinBox()
        self.border_radius.setRange(0.0, 30.0)
        self.border_radius.setSingleStep(0.5)
        self.border_radius.setSuffix(" mm")
        self.border_radius.valueChanged.connect(self._on_border_changed)
        form.addRow(tr("Corner radius"), self.border_radius)
        self.border_style = QComboBox()
        for label, key in ((tr("Single"), "single"), (tr("Double"), "double"),
                           (tr("Dashed"), "dashed")):
            self.border_style.addItem(label, key)
        self.border_style.currentIndexChanged.connect(self._on_border_changed)
        form.addRow(tr("Border style"), self.border_style)
        self.border_color_btn = QPushButton()
        self.border_color_btn.setFixedHeight(22)
        self.border_color_btn.clicked.connect(self._on_pick_border_color)
        form.addRow(tr("Border colour"), self.border_color_btn)
        dis_lay.addLayout(form)
        # The plan sets this sheet is in (#1519) — and the one place sets
        # are made, renamed and deleted.
        from views.sheet_sets_ui import PlanSetsBox
        self.plan_sets = PlanSetsBox(self._window,
                                     on_changed=self._after_sets_changed,
                                     on_open=self._open_sheet_of_set)
        dis_lay.addWidget(self.plan_sets)
        renum_btn = QPushButton(tr("Renumber sheets"))
        renum_btn.setToolTip(tr(
            "Set every title block's sheet number to L-01, L-02, … "
            "in manager order."))
        renum_btn.clicked.connect(self._on_renumber)
        dis_lay.addWidget(renum_btn)
        atlas_btn = QPushButton(tr("Export all sheets…"))
        atlas_btn.clicked.connect(self._on_export_all)
        dis_lay.addWidget(atlas_btn)
        dis_lay.addStretch(1)
        # Scrolls when it does not fit: the plan sets box (#1519) made the
        # tab taller than a small screen gives the composer window.
        from PySide6.QtWidgets import QScrollArea
        dis_scroll = QScrollArea()
        dis_scroll.setFrameShape(QScrollArea.NoFrame)
        dis_scroll.setWidgetResizable(True)
        dis_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        dis_scroll.setWidget(dis)
        dis = dis_scroll
        self._tabs.addTab(dis, tr("Layout"))

        # -- tab Elementos: the item list — names of one's own and folders
        # by type (issue #93, @pacaeiro). Its own tab, the properties in the
        # next one: Marco tried the list and the properties sharing one tab
        # (two scrolls), folded and floating, and kept separate tabs.
        from PySide6.QtWidgets import QAbstractItemView, QTreeWidget
        ele = QWidget()
        ele_lay = QVBoxLayout(ele)
        self.items_group_check = QCheckBox(tr("Group by type"))
        self.items_group_check.setToolTip(tr(
            "Show the items in folders — views, annotations, dimensions, "
            "graphics — instead of one list in stacking order."))
        from PySide6.QtCore import QSettings as _QS
        self.items_group_check.setChecked(
            str(_QS().value("composer/items_grouped", "0")) == "1")
        self.items_group_check.toggled.connect(self._on_items_grouping)
        self.items_list = QTreeWidget()
        # QGIS's Items panel: an eye and a padlock per item, then its name.
        self.items_list.setColumnCount(3)
        self.items_list.setHeaderLabels(["👁", "🔒", tr("Item")])
        head = self.items_list.header()
        head.setStretchLastSection(True)
        from PySide6.QtWidgets import QHeaderView
        head.setSectionResizeMode(0, QHeaderView.Fixed)
        head.setSectionResizeMode(1, QHeaderView.Fixed)
        head.resizeSection(0, 30)
        head.resizeSection(1, 30)
        self.items_list.headerItem().setToolTip(0, tr("Visible"))
        self.items_list.headerItem().setToolTip(1, tr("Locked"))
        # The folders' arrows and indentation go with the NAME, so the eye
        # and the padlock stay lined up on the left whatever the grouping.
        self.items_list.setTreePosition(2)
        self.items_list.setRootIsDecorated(False)
        # A file manager's habits (Marco, 26-09: «cuando seleccione uno de
        # la lista debería llevarme a las propiedades»): a click selects and
        # stays, a double-click opens the item's properties, F2 or the
        # right-click menu renames. Only the name column is ever typed
        # into; the eye and the padlock are plain check boxes.
        self.items_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.items_list.itemDoubleClicked.connect(
            lambda row, col: (row.data(0, Qt.UserRole) is not None
                              and col == 2 and self._open_item_properties()))
        self.items_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.items_list.customContextMenuRequested.connect(
            self._items_context_menu)
        from PySide6.QtGui import QShortcut as _QShortcut
        f2 = _QShortcut(QKeySequence(Qt.Key_F2), self.items_list)
        f2.setContext(Qt.WidgetShortcut)
        f2.activated.connect(
            lambda: (self.items_list.currentItem() is not None
                     and self.items_list.currentItem().data(0, Qt.UserRole)
                     is not None
                     and self.items_list.editItem(
                         self.items_list.currentItem(), 2)))
        self.items_list.setToolTip(tr(
            "Double-click: the item's properties. F2 or right-click: rename "
            "it (an empty name goes back to the automatic one)."))
        self.items_list.itemSelectionChanged.connect(self._on_list_select)
        self.items_list.itemChanged.connect(self._on_item_renamed)
        ele_lay.addWidget(self.items_group_check)
        ele_lay.addWidget(self.items_list, 1)
        self._tabs.addTab(ele, tr("Items"))

        # -- tab Propiedades: per-type pages
        self.props = QStackedWidget()

        def _top_aligned(page: QWidget) -> QWidget:
            # A form given the whole tab spreads its rows over the height;
            # keep them together at the top and scroll when they don't fit.
            from PySide6.QtWidgets import QScrollArea
            form = page.layout()
            if isinstance(form, QFormLayout):
                # A narrow panel drops the field under its label instead of
                # clipping it (Marco, 2026-09-05: the panel at 480 px cut
                # the texts of some rows).
                form.setRowWrapPolicy(QFormLayout.WrapLongRows)
                form.setFieldGrowthPolicy(
                    QFormLayout.AllNonFixedFieldsGrow)
            outer = QWidget()
            lay = QVBoxLayout(outer)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(page)
            lay.addStretch(1)
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(outer)
            return scroll

        self.props.addWidget(_top_aligned(self._page_none()))      # 0: nothing selected
        self.props.addWidget(_top_aligned(self._page_frame()))     # 1
        self.props.addWidget(_top_aligned(self._page_text()))      # 2
        self.props.addWidget(_top_aligned(self._page_image()))     # 3
        self.props.addWidget(_top_aligned(self._page_cajetin()))   # 4
        self.props.addWidget(_top_aligned(self._page_scalebar()))  # 5
        self.props.addWidget(_top_aligned(self._page_norte()))     # 6
        self.props.addWidget(_top_aligned(self._page_leyenda()))   # 7
        self.props.addWidget(_top_aligned(self._page_forma()))     # 8
        self.props.addWidget(_top_aligned(self._page_cota()))      # 9
        self.props.addWidget(_top_aligned(self._page_cota_ang()))  # 10
        self.props.addWidget(_top_aligned(self._page_etiqueta()))  # 11
        self.props.addWidget(_top_aligned(self._page_perfil()))    # 12
        self.props.addWidget(_top_aligned(self._page_nivel()))     # 13
        self.props.addWidget(_top_aligned(self._page_llamada()))   # 14
        self.props.addWidget(_top_aligned(self._page_cota_rad()))  # 15
        self.props.addWidget(_top_aligned(self._page_indice()))    # 16
        self.props.addWidget(_top_aligned(self._page_bim_table()))  # 17
        self._tabs.addTab(self.props, tr("Item properties"))
        #: Every side-panel page by key, and its tab title — the tabs can
        #: be reordered and moved to the other side (see ``move_page``).
        self._pages = {"layout": dis, "items": ele, "props": self.props}
        self._page_titles = {"layout": tr("Layout"), "items": tr("Items"),
                             "props": tr("Item properties")}

        # Save / update / export live on the sheet toolbar at the top
        # (Marco, 2026-09-08: «para no sobrecargar la barra lateral derecha»).
        from views.wheel_guard import guard_wheel
        guard_wheel(panel)
        return panel

    def _build_canvas_area(self, view) -> _QWidget:
        """The view with a ruler on top and one on the left (QGIS): the
        rulers follow every pan and zoom of the view."""
        area = _QWidget()
        grid = QGridLayout(area)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        corner = _QWidget()
        corner.setFixedSize(RulerWidget.THICK, RulerWidget.THICK)
        corner.setAutoFillBackground(True)
        self.ruler_h = RulerWidget(self, view, horizontal=True)
        self.ruler_v = RulerWidget(self, view, horizontal=False)
        grid.addWidget(corner, 0, 0)
        grid.addWidget(self.ruler_h, 0, 1)
        grid.addWidget(self.ruler_v, 1, 0)
        grid.addWidget(view, 1, 1)
        # The sheet is a drawing: its rulers and canvas stay as they are in a
        # right-to-left interface (#1067), the ruler on the left included.
        from views.rtl import keep_ltr
        keep_ltr(area)
        for bar in (view.horizontalScrollBar(), view.verticalScrollBar()):
            bar.valueChanged.connect(lambda *_a: self._refresh_rulers())
        return area

    def _refresh_rulers(self) -> None:
        from shiboken6 import isValid
        for r in (getattr(self, "ruler_h", None), getattr(self, "ruler_v", None)):
            if r is not None and isValid(r) and r._alive():
                r.update()

    # ---- guides (QGIS) ---------------------------------------------------------
    def _set_guides(self, axis: str, values: list) -> None:
        """One undo step on the sheet's guide list, then the guide items
        are redrawn (the rest of the canvas stays put)."""
        key = "guides_v" if axis == "v" else "guides_h"
        values = sorted(round(float(v), 3) for v in values)
        if values == list(getattr(self.comp, key)):
            return
        self.history.execute(EditItemCommand(self.comp, {key: values}),
                             notify=False)
        self._mark_dirty()
        self._add_guide_items()

    def add_guide(self, axis: str, mm: float) -> None:
        key = "guides_v" if axis == "v" else "guides_h"
        self._set_guides(axis, list(getattr(self.comp, key)) + [mm])

    def remove_guide(self, axis: str, mm: float) -> None:
        key = "guides_v" if axis == "v" else "guides_h"
        keep = [v for v in getattr(self.comp, key) if abs(v - mm) > 1e-6]
        self._set_guides(axis, keep)

    def move_guide(self, axis: str, old_mm: float, new_mm: float) -> None:
        key = "guides_v" if axis == "v" else "guides_h"
        vals = [v for v in getattr(self.comp, key) if abs(v - old_mm) > 1e-6]
        self._set_guides(axis, vals + [new_mm])

    def clear_guides(self) -> None:
        cmds = [EditItemCommand(self.comp, {k: []})
                for k in ("guides_v", "guides_h") if getattr(self.comp, k)]
        if not cmds:
            return
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self._add_guide_items()

    def _add_guide_items(self) -> None:
        """(Re)create the guide lines from the sheet's lists."""
        for it in list(self.canvas.items()):
            if isinstance(it, GuideItem) and not it.preview:
                self.canvas.removeItem(it)
        pw, ph = self.comp.page_size_mm()
        for x in self.comp.guides_v:
            self.canvas.addItem(GuideItem(self, "v", x, pw, ph))
        for y in self.comp.guides_h:
            self.canvas.addItem(GuideItem(self, "h", y, pw, ph))

    def _build_sheet_toolbar(self) -> None:
        """The document commands of a sheet, on one row under the title
        bar: save, update the views, auto-render, export to PDF or to an
        image, print preview."""
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QToolBar
        from views.icons import tool_icon
        tb = QToolBar(tr("Sheet"), self)
        tb.toggleViewAction().setStatusTip(tr("Show or hide this toolbar."))
        tb.setObjectName("sheet_toolbar")
        tb.setToolButtonStyle(Qt.ToolButtonIconOnly)   # icons, like the tools
        tb.setIconSize(QSize(toolbar_icon_px(), toolbar_icon_px()))

        def act(icon, text, tip, slot):
            a = QAction(tool_icon(icon), text, self)
            a.setProperty("icon_key", icon)
            a.setToolTip(tip)
            a.triggered.connect(lambda _c: slot())
            tb.addAction(a)
            return a
        self.save_action = act("save", tr("Save"), tr(
            "Save the document — the model and every sheet — to its .igz "
            "(Ctrl+S). Auto-save (Preferences) keeps a recovery copy too."),
            self.save_document)
        tb.addSeparator()
        self.refresh_action = act("refresh", tr("Update views"), tr(
            "Re-render every view of this sheet from the model."),
            self.refresh_all_frames)
        tb.addSeparator()
        self.export_pdf_action = act("export_pdf", tr("Export PDF…"), tr(
            "This sheet as a PDF at its exact paper size."), self._on_export_pdf)
        self.export_image_action = act("image", tr("Export image…"), tr(
            "This sheet as a PNG or JPG at the resolution you choose."),
            self._on_export_image)
        self.preview_action = act("print_preview", tr("Print preview…"), tr(
            "See the sheet exactly as it prints, and print it from there."),
            self._on_print_preview)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self._sheet_tb = tb
        from views.icons import style_overflow_button
        style_overflow_button(tb)

    def _page_none(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        hint = QLabel(tr("Select an item to edit it. Drag to move; the "
                         "corner handle resizes. Items snap to margins "
                         "and to each other."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        return w

    def _page_frame(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        # Rows of the two optional sections (view title, vector pens): they
        # hide when the section does not apply, so the panel stays short.
        self._frame_form = form
        self._title_rows: list = []
        self._pen_rows: list = []
        #: Rows only a perspective frame shows (its lens).
        self._persp_rows: list = []
        #: The subset of pen rows a RASTER frame shows too (edge and profile
        #: weights thicken its GL lines; cut pen and poché are vector-only).
        self._pen_rows_raster: list = []

        def _row(rows, label, widget) -> None:
            if label is None:
                form.addRow(widget)             # spans both columns
            else:
                form.addRow(label, widget)
            rows.append(form.rowCount() - 1)
        self.view_combo = QComboBox()
        self.view_combo.currentIndexChanged.connect(self._on_frame_props)
        form.addRow(tr("View"), self.view_combo)
        self.scale_combo = QComboBox()
        self.scale_combo.setEditable(True)
        # Enter keeps the typed scale in the box; the document's list takes
        # it (_on_scale_committed), not the combo's own list after «Custom…».
        self.scale_combo.setInsertPolicy(QComboBox.NoInsert)
        self.scale_combo.setToolTip(tr(
            "Pick a scale, or type one: 1:75, 10:1, 1/4\" = 1'-0\""))
        self._reload_scale_options()
        self.scale_combo.currentTextChanged.connect(self._on_frame_props)
        self.scale_combo.activated.connect(self._on_scale_activated)
        # A typed scale beyond the presets joins the document's list once
        # committed (Enter / focus out), so every frame offers it again.
        self.scale_combo.lineEdit().editingFinished.connect(
            self._on_scale_committed)
        form.addRow(tr("Scale"), self.scale_combo)
        # Perspective: the one frame on a sheet that is not a drawing but a
        # look at the thing — «que se vea como un 3D de verdad, como si lo
        # viera en campo» (Marco, 2026-09-17).
        self.persp_check = QCheckBox(tr("Perspective"))
        self.persp_check.setToolTip(tr(
            "Render this frame with a vanishing point instead of the "
            "parallel projection of a drawing — the view as the eye sees "
            "it standing there. A perspective frame has no scale: its "
            "framing is the eye's distance and the field of view, the "
            "scale box steps aside and the label reads «SIN ESCALA». "
            "Double-click the frame to walk it: drag orbits, the wheel "
            "steps closer, Shift+drag pans."))
        self.persp_check.toggled.connect(self._on_frame_perspective)
        form.addRow("", self.persp_check)
        self.fov_spin = QDoubleSpinBox()
        self.fov_spin.setRange(10.0, 120.0)
        self.fov_spin.setDecimals(0)
        self.fov_spin.setSuffix("°")
        self.fov_spin.setValue(45.0)
        self.fov_spin.setToolTip(tr(
            "Field of view, like a lens: 35° is a long lens that keeps the "
            "lines calm, 60–75° is the wide angle that takes a whole "
            "courtyard in from inside it."))
        self.fov_spin.valueChanged.connect(self._on_frame_perspective)
        _row(self._persp_rows, tr("Field of view"), self.fov_spin)
        self.shadow_combo = QComboBox()
        self.shadow_combo.addItem(tr("As the model"), "model")
        self.shadow_combo.addItem(tr("Sun on"), "on")
        self.shadow_combo.addItem(tr("Sun off"), "off")
        self.shadow_combo.setToolTip(tr(
            "Sun shadows in THIS frame. «As the model» follows the shadow "
            "settings the model (or the frame's scene) carries; the other "
            "two decide for this frame alone, so the field 3D can stand in "
            "the sun next to a plan that does not."))
        self.shadow_combo.currentIndexChanged.connect(self._on_frame_props)
        form.addRow(tr("Shadows"), self.shadow_combo)
        self.sun_hour_spin = QDoubleSpinBox()
        self.sun_hour_spin.setRange(0.0, 23.5)
        self.sun_hour_spin.setDecimals(1)
        self.sun_hour_spin.setSingleStep(0.5)
        self.sun_hour_spin.setSpecialValueText(tr("model's hour"))
        self.sun_hour_spin.setSuffix(" h")
        self.sun_hour_spin.setToolTip(tr(
            "Time of day for this frame's sun, without moving the model's. "
            "Mid-morning or mid-afternoon rakes the light across the "
            "façades; noon flattens them. 0 = the model's own hour."))
        self.sun_hour_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Sun hour"), self.sun_hour_spin)
        self.rot_spin = QDoubleSpinBox()
        self.rot_spin.setRange(-360.0, 360.0)
        self.rot_spin.setDecimals(1)
        self.rot_spin.setSingleStep(15.0)
        self.rot_spin.setWrapping(True)
        self.rot_spin.setSuffix("°")
        self.rot_spin.setToolTip(tr(
            "Turn the drawing inside the frame, clockwise — the same angle "
            "the north arrow needs. The frame, its title and everything else "
            "on the sheet stay put; the model is not touched. In view edit "
            "(double-click the frame) Shift+drag turns it by hand."))
        self.rot_spin.valueChanged.connect(self._on_frame_rotation)
        form.addRow(tr("View rotation"), self.rot_spin)
        self.fw_spin = QDoubleSpinBox()
        self.fw_spin.setRange(10.0, 2000.0)
        self.fw_spin.setSuffix(" mm")
        self.fw_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Frame width"), self.fw_spin)
        self.fh_spin = QDoubleSpinBox()
        self.fh_spin.setRange(10.0, 2000.0)
        self.fh_spin.setSuffix(" mm")
        self.fh_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Frame height"), self.fh_spin)
        # Refilled whenever its list opens: a style saved after the composer
        # opened must be there to pick (#1283).
        self.style_combo = _RefillComboBox(self._reload_style_options)
        self._reload_style_options()
        self.style_combo.currentIndexChanged.connect(self._on_frame_props)
        form.addRow(tr("Style"), self.style_combo)
        self.paper_bg_check = QCheckBox(tr("Paper background"))
        self.paper_bg_check.setToolTip(tr(
            "Render on white with no sky or ground, whatever the style's "
            "own background is — the paper shows through. Off, the frame "
            "keeps the style's background (grey and sky for Default and "
            "X-ray)."))
        self.paper_bg_check.toggled.connect(self._on_frame_props)
        form.addRow("", self.paper_bg_check)
        self.hybrid_check = QCheckBox(tr("Vector lines on top (hybrid)"))
        self.hybrid_check.setToolTip(tr(
            "The style's picture — colours, textures, shadows — with the "
            "exact vector lines drawn over it: the edges stay sharp lines "
            "in the PDF at any zoom. Like the vector style, it is drawn "
            "with Update views and on export; parallel views only."))
        self.hybrid_check.toggled.connect(self._on_frame_props)
        form.addRow("", self.hybrid_check)
        self.title_check = QCheckBox(tr("View title"))
        self.title_check.setToolTip(local_field_names(tr(
            "The label of the view: a numbered bubble, the title and the "
            "scale over a rule, a vertical bar beside the frame, "
            "or a plain centred line. Fields like {escala}, {lamina} and "
            "{escena} expand.")))
        self.title_check.toggled.connect(self._on_frame_props)
        form.addRow(self.title_check)
        self.title_style_combo = QComboBox()
        self.title_style_combo.addItem(tr("Numbered, rule under"), "layout")
        self.title_style_combo.addItem(tr("Vertical bar"), "bar")
        self.title_style_combo.addItem(tr("Simple line"), "simple")
        self.title_style_combo.currentIndexChanged.connect(
            self._on_frame_title)
        _row(self._title_rows, tr("Title style"), self.title_style_combo)
        self.title_source_combo = QComboBox()
        self.title_source_combo.addItem(tr("View name"), "name")
        self.title_source_combo.addItem(tr("Full path"), "path")
        self.title_source_combo.addItem(tr("Custom text"), "custom")
        self.title_source_combo.setToolTip(local_field_names(tr(
            "What the title says: the view's name, its full path through "
            "the folders of the Scenes tab, or the text typed below. Any "
            "title text can also use {vista}, {ruta} and {carpeta}.")))
        self.title_source_combo.currentIndexChanged.connect(
            self._on_frame_title)
        _row(self._title_rows, tr("Title source"), self.title_source_combo)
        # The path's own rows: shown only while the title is the path.
        self._title_path_rows: list = []
        self.title_sep_combo = QComboBox()
        self.title_sep_combo.setEditable(True)
        for sep in (" / ", " › ", " > ", " – ", " | "):
            self.title_sep_combo.addItem(sep.strip(), sep)
        self.title_sep_combo.setToolTip(tr(
            "What goes between the folders and the view's name."))
        self.title_sep_combo.currentIndexChanged.connect(self._on_frame_title)
        self.title_sep_combo.lineEdit().textEdited.connect(
            self._on_frame_title)
        _row(self._title_path_rows, tr("Path separator"),
             self.title_sep_combo)
        self.title_levels_spin = QSpinBox()
        self.title_levels_spin.setRange(0, 20)
        self.title_levels_spin.setSpecialValueText(tr("all"))
        self.title_levels_spin.setToolTip(tr(
            "How many of the innermost folders the path keeps; all = "
            "every folder from the top."))
        self.title_levels_spin.valueChanged.connect(self._on_frame_title)
        _row(self._title_path_rows, tr("Folder levels"),
             self.title_levels_spin)
        self.title_strip_check = QCheckBox(tr("Strip folder numbers"))
        self.title_strip_check.setToolTip(tr(
            "Leave out the numbers that sort the folders: «01 Plans» "
            "reads «Plans»."))
        self.title_strip_check.toggled.connect(self._on_frame_title)
        _row(self._title_path_rows, None, self.title_strip_check)
        self.title_text_edit = QLineEdit()
        self.title_text_edit.setPlaceholderText(tr("automatic: the view's name"))
        self.title_text_edit.textChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Title"), self.title_text_edit)
        self.title_sub_edit = QLineEdit()
        self.title_sub_edit.setPlaceholderText(tr("none"))
        self.title_sub_edit.textChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Subtitle"), self.title_sub_edit)
        self.title_number_edit = QLineEdit()
        self.title_number_edit.setPlaceholderText(tr("no bubble"))
        self.title_number_edit.setToolTip(tr(
            "The view's number in the bubble («1»)."))
        self.title_number_edit.textChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Number"), self.title_number_edit)
        self.title_sheet_edit = QLineEdit()
        self.title_sheet_edit.setPlaceholderText(tr("none"))
        self.title_sheet_edit.setToolTip(local_field_names(tr(
            "The bubble's lower half: the sheet the view lives on "
            "(«A101», or {lamina} to read the title block).")))
        self.title_sheet_edit.textChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Sheet in the bubble"), self.title_sheet_edit)
        self.title_scale_check = QCheckBox(tr("Append the scale"))
        self.title_scale_check.setToolTip(tr("«ESC. 1:N» after the title."))
        self.title_scale_check.setChecked(True)
        self.title_scale_check.toggled.connect(self._on_frame_title)
        _row(self._title_rows, None, self.title_scale_check)
        self.title_align_combo = QComboBox()
        self.title_align_combo.addItem(tr("Left"), "left")
        self.title_align_combo.addItem(tr("Centre"), "center")
        self.title_align_combo.addItem(tr("Right"), "right")
        self.title_align_combo.currentIndexChanged.connect(
            self._on_frame_title)
        _row(self._title_rows, tr("Alignment"), self.title_align_combo)
        self.title_pos_combo = QComboBox()
        self.title_pos_combo.addItem(tr("Below the frame"), "below")
        self.title_pos_combo.addItem(tr("Above the frame"), "above")
        self.title_pos_combo.currentIndexChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Position"), self.title_pos_combo)
        self.title_mm_spin = QDoubleSpinBox()
        self.title_mm_spin.setRange(1.5, 15.0)
        self.title_mm_spin.setSingleStep(0.5)
        self.title_mm_spin.setDecimals(1)
        self.title_mm_spin.setSuffix(" mm")
        self.title_mm_spin.setValue(4.0)
        self.title_mm_spin.valueChanged.connect(self._on_frame_title)
        _row(self._title_rows, tr("Title size"), self.title_mm_spin)
        self.annot_check = QCheckBox(tr("Model annotations"))
        self.annot_check.setToolTip(tr(
            "Draw the model's own cotas and texts in this frame. Hide "
            "their layer in the scene to leave them out."))
        self.annot_check.toggled.connect(self._on_frame_props)
        form.addRow(self.annot_check)
        self.annot_mm_spin = QDoubleSpinBox()
        self.annot_mm_spin.setRange(1.0, 12.0)
        self.annot_mm_spin.setSingleStep(0.2)
        self.annot_mm_spin.setSuffix(" mm")
        self.annot_mm_spin.setValue(2.8)
        self.annot_mm_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Annotation size"), self.annot_mm_spin)
        self.secmark_check = QCheckBox(tr("Section marks (A–A)"))
        self.secmark_check.setToolTip(tr(
            "Draw the model's section planes that cut across this view as "
            "cut lines with arrows and letters — the plan tells where each "
            "section was taken. Name the letter in the plane's symbol."))
        self.secmark_check.toggled.connect(self._on_frame_props)
        form.addRow(self.secmark_check)
        self.km_check = QCheckBox(tr("Chainage marks"))
        self.km_check.setToolTip(tr(
            "A tick and a 0+020 label every step along each traced path, "
            "measured as the profile does. Step «auto» is the one the "
            "profile picks, so plan and profile agree; type the same step "
            "in both to choose it."))
        self.km_check.toggled.connect(self._on_frame_props)
        form.addRow(self.km_check)
        self.km_step_spin = QDoubleSpinBox()
        self.km_step_spin.setRange(0.0, 100000.0)
        self.km_step_spin.setDecimals(1)
        self.km_step_spin.setSuffix(" m")
        self.km_step_spin.setSpecialValueText(tr("auto"))
        self.km_step_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Chainage step"), self.km_step_spin)
        self.frame_border_check = QCheckBox(tr("Printed border"))
        self.frame_border_check.setToolTip(tr(
            "Draw the frame's outline in print. Off, the canvas still shows "
            "a light guide that never prints."))
        self.frame_border_check.toggled.connect(self._on_frame_props)
        form.addRow(self.frame_border_check)
        self.frame_border_mm = QDoubleSpinBox()
        self.frame_border_mm.setRange(0.1, 2.0)
        self.frame_border_mm.setSingleStep(0.05)
        self.frame_border_mm.setSuffix(" mm")
        self.frame_border_mm.setValue(0.3)
        self.frame_border_mm.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Border width"), self.frame_border_mm)
        self.frame_border_btn = QPushButton()
        self.frame_border_btn.setFixedHeight(22)
        self.frame_border_btn.clicked.connect(
            lambda: self._pick_item_color("border_color",
                                          self.frame_border_btn))
        form.addRow(tr("Border colour"), self.frame_border_btn)
        # Pens: the three weights of a plan and the poché. The vector style
        # takes all of them; a raster style takes Edges and Profiles, which
        # set how thick its GL lines render on paper (Marco, 2026-09-14: at
        # 300 dpi the one-pixel lines «casi no se ven»).
        pens = QLabel(tr("Pens (mm)"))
        pens.setStyleSheet("font-weight: bold; margin-top: 6px;")
        _row(self._pen_rows, None, pens)
        self._pen_rows_raster.append(self._pen_rows[-1])

        def _pen_spin(default: float, tip: str) -> QDoubleSpinBox:
            sp = QDoubleSpinBox()
            sp.setRange(0.05, 2.0)
            sp.setSingleStep(0.05)
            sp.setDecimals(2)
            sp.setSuffix(" mm")
            sp.setValue(default)
            sp.setToolTip(tip)
            sp.valueChanged.connect(self._on_frame_pens)
            return sp
        self.pen_cut_spin = _pen_spin(0.5, tr(
            "Lines where the section plane cuts through a solid."))
        _row(self._pen_rows, tr("Section cut"), self.pen_cut_spin)
        self.pen_profile_spin = _pen_spin(0.35, tr(
            "Silhouettes and outlines against the background."))
        _row(self._pen_rows, tr("Profiles"), self.pen_profile_spin)
        self._pen_rows_raster.append(self._pen_rows[-1])
        self.pen_edge_spin = _pen_spin(0.18, tr(
            "Every other edge, between two visible faces."))
        _row(self._pen_rows, tr("Edges"), self.pen_edge_spin)
        self._pen_rows_raster.append(self._pen_rows[-1])
        self.pen_hatch_spin = _pen_spin(0.0, tr(
            "The lines of the cut's hatches, the same for every material — "
            "Automatic: 70 % of the Edges pen."))
        self.pen_hatch_spin.setRange(0.0, 1.0)
        self.pen_hatch_spin.setSpecialValueText(tr("Automatic"))
        self.pen_hatch_spin.setValue(0.0)
        _row(self._pen_rows, tr("Hatches"), self.pen_hatch_spin)
        self.profiles_check = QCheckBox(tr("Draw profiles thicker"))
        self.profiles_check.setChecked(True)
        self.profiles_check.setToolTip(tr(
            "Off, every edge uses the Edges pen (recomputes the view)."))
        self.profiles_check.toggled.connect(self._on_frame_pens)
        _row(self._pen_rows, None, self.profiles_check)
        self.hidden_check = QCheckBox(tr("Hidden lines (dashed)"))
        self.hidden_check.setToolTip(tr(
            "Edges behind the model's faces, thin and dashed — the standard "
            "of a technical drawing (recomputes the view)."))
        self.hidden_check.toggled.connect(self._on_frame_pens)
        _row(self._pen_rows, None, self.hidden_check)
        self.layer_colours_check = QCheckBox(tr("Lines in their layer's colour"))
        self.layer_colours_check.setToolTip(tr(
            "Each line in the colour of its layer, the faces in their "
            "material — a services or zoning plan in colour (recomputes the "
            "view)."))
        self.layer_colours_check.toggled.connect(self._on_frame_pens)
        _row(self._pen_rows, None, self.layer_colours_check)
        self.cut_fill_combo = QComboBox()
        self.cut_fill_combo.addItem(tr("Solid"), "solid")
        self.cut_fill_combo.addItem(tr("Hatched 45°"), "hatch")
        self.cut_fill_combo.addItem(tr("None"), "none")
        self.cut_fill_combo.setToolTip(tr(
            "Fill where the section plane slices a solid (the poché). Only "
            "closed solids fill; an open surface stays white."))
        self.cut_fill_combo.currentIndexChanged.connect(self._on_frame_pens)
        _row(self._pen_rows, tr("Section fill"), self.cut_fill_combo)
        self.cut_fill_btn = QPushButton()
        self.cut_fill_btn.setFixedHeight(22)
        self.cut_fill_btn.clicked.connect(
            lambda: self._pick_item_color("cut_fill_color",
                                          self.cut_fill_btn))
        _row(self._pen_rows, tr("Fill colour"), self.cut_fill_btn)
        self.cut_fill_layers_check = QCheckBox(
            tr("Fill in each layer's colour"))
        self.cut_fill_layers_check.setToolTip(tr(
            "Each cut solid filled with the colour of its layer — walls, "
            "slabs and joinery told apart; Layer 0 keeps the fill colour "
            "(recomputes the view)."))
        self.cut_fill_layers_check.toggled.connect(self._on_frame_pens)
        _row(self._pen_rows, None, self.cut_fill_layers_check)
        self.cut_hatch_spin = QDoubleSpinBox()
        self.cut_hatch_spin.setRange(0.3, 10.0)
        self.cut_hatch_spin.setSingleStep(0.1)
        self.cut_hatch_spin.setDecimals(1)
        self.cut_hatch_spin.setSuffix(" mm")
        self.cut_hatch_spin.setValue(1.5)
        self.cut_hatch_spin.valueChanged.connect(self._on_frame_pens)
        _row(self._pen_rows, tr("Hatch spacing"), self.cut_hatch_spin)
        scale_btn = QPushButton(tr("Add a scale label"))
        scale_btn.setToolTip(tr(
            "A text block bound to this frame: it reads the frame's scale "
            "({escala}), moves with the frame, and you can drag it anywhere "
            "and double-click to edit it."))
        scale_btn.clicked.connect(self._on_add_scale_label)
        form.addRow(scale_btn)
        self.grid_spin = QDoubleSpinBox()
        self.grid_spin.setRange(0.0, 1000.0)
        self.grid_spin.setSuffix(" m")
        self.grid_spin.setToolTip(tr("Coordinate grid spacing (0 = off)"))
        self.grid_spin.valueChanged.connect(self._on_frame_props)
        form.addRow(tr("Grid"), self.grid_spin)
        btn = QPushButton(tr("Update view"))
        btn.clicked.connect(self._on_refresh_selected_frame)
        form.addRow(btn)
        fit_btn = QPushButton(tr("Frame the model"))
        fit_btn.setToolTip(tr(
            "Centre the whole model in the frame at the largest common "
            "scale that fits. Double-click the "
            "frame to pan, orbit, zoom and (with Shift) turn the view by "
            "hand."))
        fit_btn.clicked.connect(self._on_zoom_extents_selected)
        form.addRow(fit_btn)
        dxf_btn = QPushButton(tr("Export view as DXF…"))
        dxf_btn.setToolTip(tr(
            "Write the hidden-line view as DXF lines in model units "
            "(metres) — open it in IngeCAD."))
        dxf_btn.clicked.connect(self._on_export_dxf)
        form.addRow(dxf_btn)
        svg_btn = QPushButton(tr("Export view as SVG…"))
        svg_btn.setToolTip(tr(
            "Write the view as an SVG vector drawing at the frame's scale: "
            "the faces in their colours and textures under the lines, one "
            "layer per model layer — to edit in an illustration program."))
        svg_btn.clicked.connect(self._on_export_svg)
        form.addRow(svg_btn)
        return w

    def _page_text(self) -> QWidget:
        from PySide6.QtWidgets import QFontComboBox
        w = QWidget()
        form = QFormLayout(w)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setToolTip(local_field_names(tr(
            "Dynamic fields: {proyecto} {autor} {lamina} {escala} {escena} "
            "{fecha} {archivo} {nombre} {hoja} {total}")) + "\n" + tr(
            "BIM values: {bim:IfcWindow.count}, {bim:IfcSlab.area}, "
            "{bim:layer=Walls.IfcWall.volume}, {bim:outline:2=Ground "
            "floor.IfcWindow.count}"))
        self.text_edit.setFixedHeight(70)
        self.text_edit.textChanged.connect(self._on_text_props)
        form.addRow(tr("Text"), self.text_edit)
        self.text_family = QFontComboBox()
        self.text_family.currentFontChanged.connect(self._on_text_family)
        form.addRow(tr("Font"), self.text_family)
        self.text_size = QDoubleSpinBox()
        self.text_size.setRange(4.0, 96.0)
        self.text_size.setSuffix(" pt")
        self.text_size.valueChanged.connect(self._on_text_props)
        form.addRow(tr("Size"), self.text_size)
        style_row = QHBoxLayout()
        self.text_bold = QCheckBox(tr("Bold"))
        self.text_bold.toggled.connect(self._on_text_props)
        style_row.addWidget(self.text_bold)
        self.text_italic = QCheckBox(tr("Italic"))
        self.text_italic.toggled.connect(self._on_text_props)
        style_row.addWidget(self.text_italic)
        self.text_underline = QCheckBox(tr("Underline"))
        self.text_underline.toggled.connect(self._on_text_props)
        style_row.addWidget(self.text_underline)
        form.addRow("", style_row)
        self.text_align = QComboBox()
        for label, key in ((tr("Left"), "left"), (tr("Center"), "center"),
                           (tr("Right"), "right")):
            self.text_align.addItem(label, key)
        self.text_align.currentIndexChanged.connect(self._on_text_align)
        form.addRow(tr("Alignment"), self.text_align)
        self.text_color_btn = QPushButton()
        self.text_color_btn.setFixedHeight(22)
        self.text_color_btn.clicked.connect(self._on_pick_text_color)
        form.addRow(tr("Colour"), self.text_color_btn)
        self.text_bg_check = QCheckBox(tr("Background"))
        self.text_bg_check.toggled.connect(self._on_text_bg_toggled)
        form.addRow("", self.text_bg_check)
        self.text_bg_btn = QPushButton()
        self.text_bg_btn.setFixedHeight(22)
        self.text_bg_btn.clicked.connect(self._on_pick_text_bg)
        form.addRow(tr("Background colour"), self.text_bg_btn)
        self.text_bg_opacity = self._opacity_spin("bg_opacity")
        form.addRow(tr("Background opacity"), self.text_bg_opacity)
        return w

    def _page_norte(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.norte_size = QDoubleSpinBox()
        self.norte_size.setRange(8.0, 80.0)
        self.norte_size.setSuffix(" mm")
        self.norte_size.valueChanged.connect(self._on_norte_props)
        form.addRow(tr("Size"), self.norte_size)
        self.norte_angle = QDoubleSpinBox()
        self.norte_angle.setRange(-180.0, 180.0)
        self.norte_angle.setSuffix(" °")
        self.norte_angle.valueChanged.connect(self._on_norte_props)
        form.addRow(tr("Angle"), self.norte_angle)
        self._add_bg_rows(form, "norte")
        return w

    def _add_bg_rows(self, form: QFormLayout, prefix: str) -> None:
        """Background, its colour, opacity and margin — for the items that
        get lost over an orthophoto (Marco, 19-11: «debería poder
        configurarse su fondo de algún color como blanco u otro»). The
        same rows a text or a label has; white is the first colour."""
        check = QCheckBox(tr("Background"))
        btn = QPushButton()
        btn.setFixedHeight(22)
        check.toggled.connect(
            lambda on, b=btn: self._toggle_item_bg("bg_color", on, b))
        btn.clicked.connect(
            lambda _=False, c=check, b=btn: self._pick_item_bg(
                "bg_color", c, b))
        form.addRow("", check)
        form.addRow(tr("Background colour"), btn)
        opacity = self._opacity_spin("bg_opacity")
        form.addRow(tr("Background opacity"), opacity)
        margin = QDoubleSpinBox()
        margin.setRange(0.0, 20.0)
        margin.setSingleStep(0.5)
        margin.setSuffix(" mm")
        margin.valueChanged.connect(self._on_bg_margin)
        form.addRow(tr("Background margin"), margin)
        setattr(self, f"{prefix}_bg_check", check)
        setattr(self, f"{prefix}_bg_btn", btn)
        setattr(self, f"{prefix}_bg_opacity", opacity)
        setattr(self, f"{prefix}_bg_margin", margin)

    def _sync_bg_rows(self, prefix: str, m) -> None:
        """Show item ``m``'s background in its page's rows (``_updating`` is
        already on)."""
        bg = getattr(m, "bg_color", "") or ""
        getattr(self, f"{prefix}_bg_check").setChecked(bool(bg))
        getattr(self, f"{prefix}_bg_btn").setStyleSheet(
            f"QAbstractButton {{ background: {bg}; }}" if bg else "")
        getattr(self, f"{prefix}_bg_opacity").setValue(
            100.0 * float(getattr(m, "bg_opacity", 1.0)))
        getattr(self, f"{prefix}_bg_margin").setValue(
            float(getattr(m, "bg_margin_mm", 0.0) or 0.0))

    def _on_bg_margin(self, value: float) -> None:
        item = self._selected_item()
        if (self._updating or item is None
                or not hasattr(item.model, "bg_margin_mm")):
            return
        self._panel_edit(item, {"bg_margin_mm": float(value)})

    def _page_leyenda(self) -> QWidget:
        from PySide6.QtWidgets import QListWidget, QMenu, QToolButton
        w = QWidget()
        form = QFormLayout(w)
        self.ley_title = QLineEdit()
        self.ley_title.editingFinished.connect(self._on_leyenda_props)
        form.addRow(tr("Title"), self.ley_title)
        # The rows, QGIS-style: a list with + − ↑ ↓ under it and the
        # selected row's text and sample below (Marco, 19-11: «debería
        # poder editar cada capa en lámina cambiando el nombre, color del
        # layer… como agregar otras capas o líneas en leyenda, algo así
        # como lo hace QGIS»). It edits the legend only, never the layer.
        form.addRow(QLabel(tr("Rows")))
        self.ley_rows = QListWidget()
        self.ley_rows.setIconSize(QSize(24, 16))
        self.ley_rows.setFixedHeight(140)
        self.ley_rows.currentRowChanged.connect(self._on_ley_row_selected)
        form.addRow(self.ley_rows)
        bar = QHBoxLayout()
        self.ley_add_btn = QToolButton()
        self.ley_add_btn.setText("+")
        self.ley_add_btn.setToolTip(tr("Add a row"))
        self.ley_add_menu = QMenu(self.ley_add_btn)
        self.ley_add_menu.aboutToShow.connect(self._fill_ley_add_menu)
        self.ley_add_btn.setMenu(self.ley_add_menu)
        self.ley_add_btn.setPopupMode(QToolButton.InstantPopup)
        bar.addWidget(self.ley_add_btn)
        for attr, text, tip, slot in (
                ("ley_del_btn", "\u2212", "Remove row", self._on_ley_remove),
                ("ley_up_btn", "\u2191", "Move row up",
                 lambda: self._on_ley_move(-1)),
                ("ley_down_btn", "\u2193", "Move row down",
                 lambda: self._on_ley_move(1))):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tr(tip))
            b.clicked.connect(slot)
            bar.addWidget(b)
            setattr(self, attr, b)
        bar.addStretch(1)
        form.addRow(bar)
        self.ley_label = QLineEdit()
        self.ley_label.setToolTip(tr(
            "Only the legend changes: the model's layer stays as it is."))
        self.ley_label.editingFinished.connect(self._on_ley_label)
        form.addRow(tr("Text"), self.ley_label)
        self.ley_color_btn = QPushButton()
        self.ley_color_btn.setFixedHeight(22)
        self.ley_color_btn.clicked.connect(self._on_ley_color)
        form.addRow(tr("Colour"), self.ley_color_btn)
        self.ley_symbol = QComboBox()
        for key, label in (("", "As the layer"), ("line", "Line"),
                           ("fill", "Fill"), ("line_fill", "Line and fill")):
            self.ley_symbol.addItem(tr(label), key)
        self.ley_symbol.currentIndexChanged.connect(self._on_ley_symbol)
        form.addRow(tr("Symbol"), self.ley_symbol)
        self.ley_linetype = QComboBox()
        self.ley_linetype.currentIndexChanged.connect(self._on_ley_linetype)
        form.addRow(tr("Line type"), self.ley_linetype)
        btn = QPushButton(tr("Refresh layers"))
        btn.setToolTip(tr(
            "Re-read the visible layers of the model. Rows you edited and "
            "your own rows stay as they are; new layers are added at the "
            "end."))
        btn.clicked.connect(self._on_leyenda_refresh)
        form.addRow(btn)
        self._add_bg_rows(form, "ley")
        return w

    def _page_indice(self) -> QWidget:
        """The sheet index's properties (issue #1409)."""
        w = QWidget()
        form = QFormLayout(w)
        self.ix_title = QLineEdit()
        self.ix_title.editingFinished.connect(self._on_indice_props)
        form.addRow(tr("Title"), self.ix_title)
        self.ix_show_title = QCheckBox(tr("Show the title"))
        self.ix_show_title.toggled.connect(self._on_indice_props)
        form.addRow(self.ix_show_title)
        self.ix_size = QDoubleSpinBox()
        self.ix_size.setRange(4.0, 36.0)
        self.ix_size.setSingleStep(0.5)
        self.ix_size.setSuffix(" pt")
        self.ix_size.valueChanged.connect(self._on_indice_props)
        form.addRow(tr("Text size"), self.ix_size)
        self.ix_leader = QComboBox()
        for key, label in (("dots", "Dotted"), ("line", "Line"),
                           ("none", "None")):
            self.ix_leader.addItem(tr(label), key)
        self.ix_leader.currentIndexChanged.connect(self._on_indice_props)
        form.addRow(tr("Leader"), self.ix_leader)
        self.ix_numbers = QCheckBox(tr("Show sheet numbers"))
        self.ix_numbers.toggled.connect(self._on_indice_props)
        form.addRow(self.ix_numbers)
        self.ix_layout = QComboBox()
        self.ix_layout.addItem(tr("Flat list"), "flat")
        self.ix_layout.addItem(tr("By folder"), "tree")
        self.ix_layout.setToolTip(tr(
            "By folder lists the sheets under their folders, indented. "
            "Sheets outside any folder are listed flat."))
        self.ix_layout.currentIndexChanged.connect(self._on_indice_props)
        form.addRow(tr("Layout"), self.ix_layout)
        self.ix_self = QCheckBox(tr("List this sheet too"))
        self.ix_self.toggled.connect(self._on_indice_props)
        form.addRow(self.ix_self)
        self.ix_border = QCheckBox(tr("Border"))
        self.ix_border.toggled.connect(self._on_indice_props)
        form.addRow(self.ix_border)
        self.ix_per_page = QSpinBox()
        self.ix_per_page.setRange(0, 999)
        self.ix_per_page.setSpecialValueText(tr("All"))
        self.ix_per_page.setToolTip(tr(
            "Split a long index over several sheets: put one index on "
            "each and pick the page each one shows."))
        self.ix_per_page.valueChanged.connect(self._on_indice_props)
        form.addRow(tr("Entries per page"), self.ix_per_page)
        self.ix_page = QSpinBox()
        self.ix_page.setRange(1, 999)
        self.ix_page.valueChanged.connect(self._on_indice_props)
        form.addRow(tr("Index page"), self.ix_page)
        self.ix_info = QLabel()
        form.addRow(self.ix_info)
        # The PDF of all the sheets (#1695): the rows link to their sheets;
        # a button on the other pages leads back here.
        tip = tr("In the PDF of all the sheets every row opens its sheet; "
                 "this button on every other page leads back to the index.")
        self.ix_back = QCheckBox(tr("Back-to-index button in the PDF"))
        self.ix_back.setToolTip(tip)
        self.ix_back.toggled.connect(self._on_indice_props)
        form.addRow(self.ix_back)
        self.ix_back_corner = QComboBox()
        for key, label in (("top-right", "Top right"),
                           ("top-left", "Top left"),
                           ("bottom-right", "Bottom right"),
                           ("bottom-left", "Bottom left")):
            self.ix_back_corner.addItem(tr(label), key)
        self.ix_back_corner.setToolTip(tip)
        self.ix_back_corner.currentIndexChanged.connect(
            self._on_indice_props)
        form.addRow(tr("Position"), self.ix_back_corner)
        self.ix_back_size = QDoubleSpinBox()
        self.ix_back_size.setRange(3.0, 40.0)
        self.ix_back_size.setSingleStep(1.0)
        self.ix_back_size.setSuffix(" mm")
        self.ix_back_size.setToolTip(tip)
        self.ix_back_size.valueChanged.connect(self._on_indice_props)
        form.addRow(tr("Button size"), self.ix_back_size)
        return w

    def _page_bim_table(self) -> QWidget:
        """The BIM table's properties (issue #1718). Columns, grouping and
        sorting all pick from the same property keys — whatever the
        model's objects carry — so any schedule can be built."""
        from PySide6.QtWidgets import QListWidget
        w = QWidget()
        form = QFormLayout(w)
        self.bt_title = QLineEdit()
        self.bt_title.editingFinished.connect(self._on_bim_table_props)
        form.addRow(tr("Title"), self.bt_title)
        self.bt_show_title = QCheckBox(tr("Show the title"))
        self.bt_show_title.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_show_title)
        self.bt_size = QDoubleSpinBox()
        self.bt_size.setRange(4.0, 36.0)
        self.bt_size.setSingleStep(0.5)
        self.bt_size.setSuffix(" pt")
        self.bt_size.valueChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Text size"), self.bt_size)
        self.bt_mode = QComboBox()
        self.bt_mode.addItem(tr("Summary: one row per group"), "summary")
        self.bt_mode.addItem(tr("List: one row per object"), "list")
        self.bt_mode.currentIndexChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Rows"), self.bt_mode)
        self.bt_orientation = QComboBox()
        self.bt_orientation.addItem(tr("One object per row"), "rows")
        self.bt_orientation.addItem(tr("One object per column"), "columns")
        self.bt_orientation.setToolTip(tr(
            "Properties and pictures go down the side, as in a door "
            "schedule. No group headings or subtotals."))
        self.bt_orientation.currentIndexChanged.connect(
            self._on_bim_table_props)
        form.addRow(tr("Layout"), self.bt_orientation)
        self.bt_groups = []
        for i, label in enumerate((tr("Group by"), tr("then by"),
                                   tr("then by"))):
            combo = QComboBox()
            combo.setToolTip(tr(
                "Any property of the objects: IFC class, storey, layer, "
                "an outliner level, an IFC property... A summary writes "
                "one row per group; a list a heading and a subtotal."))
            combo.currentIndexChanged.connect(self._on_bim_table_props)
            self.bt_groups.append(combo)
            form.addRow(label, combo)
        self.bt_sort = QComboBox()
        self.bt_sort.currentIndexChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Sort objects by"), self.bt_sort)
        self.bt_sort_desc = QCheckBox(tr("Descending"))
        self.bt_sort_desc.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_sort_desc)
        self.bt_headings = QCheckBox(tr("Group headings in a list"))
        self.bt_headings.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_headings)
        self.bt_subtotals = QCheckBox(tr("Subtotals per group"))
        self.bt_subtotals.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_subtotals)
        self.bt_columns = QListWidget()
        self.bt_columns.setMinimumHeight(160)
        self.bt_columns.setToolTip(tr(
            "Tick the columns to show: any property, base quantity or "
            "IFC property the objects carry. Move a ticked column with "
            "the arrows."))
        self.bt_columns.itemChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Columns"), self.bt_columns)
        moves = QHBoxLayout()
        self.bt_col_up = QPushButton("\u25b2")
        self.bt_col_up.setToolTip(tr("Move the column left"))
        self.bt_col_up.clicked.connect(lambda: self._move_bim_column(-1))
        self.bt_col_down = QPushButton("\u25bc")
        self.bt_col_down.setToolTip(tr("Move the column right"))
        self.bt_col_down.clicked.connect(lambda: self._move_bim_column(1))
        moves.addWidget(self.bt_col_up)
        moves.addWidget(self.bt_col_down)
        moves.addStretch(1)
        form.addRow(moves)
        self.bt_heading = QLineEdit()
        self.bt_heading.setToolTip(tr(
            "The heading of the selected column on the sheet (empty: its "
            "default name)."))
        self.bt_heading.editingFinished.connect(self._on_bim_table_props)
        self.bt_columns.currentRowChanged.connect(self._sync_bim_heading)
        form.addRow(tr("Column heading"), self.bt_heading)
        self.bt_pic_height = QDoubleSpinBox()
        self.bt_pic_height.setRange(5.0, 300.0)
        self.bt_pic_height.setDecimals(1)
        self.bt_pic_height.setSuffix(" mm")
        self.bt_pic_height.valueChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Picture height"), self.bt_pic_height)
        self.bt_pic_scale = QCheckBox(tr("Pictures at the same scale"))
        self.bt_pic_scale.setToolTip(tr(
            "On: a smaller object looks smaller. Off: each picture fills "
            "its cell."))
        self.bt_pic_scale.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_pic_scale)
        self.bt_pic_colour = QCheckBox(tr("Pictures in colour"))
        self.bt_pic_colour.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_pic_colour)
        self.bt_pic_flip = QCheckBox(tr("Pictures from the other side"))
        self.bt_pic_flip.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_pic_flip)
        self.bt_classes = QLineEdit()
        self.bt_classes.setPlaceholderText(tr("All classes"))
        self.bt_classes.setToolTip(tr(
            "IFC classes to list, separated by commas (IfcDoor, "
            "IfcWindow). Empty: every class."))
        self.bt_classes.editingFinished.connect(self._on_bim_table_props)
        form.addRow(tr("IFC classes"), self.bt_classes)
        self.bt_filter = QLineEdit()
        self.bt_filter.setToolTip(tr(
            "Only objects whose name, class, type, storey, layer, "
            "material or outliner path contains this text (* and ? as "
            "wildcards)."))
        self.bt_filter.editingFinished.connect(self._on_bim_table_props)
        form.addRow(tr("Filter"), self.bt_filter)
        self.bt_decimals = QSpinBox()
        self.bt_decimals.setRange(0, 6)
        self.bt_decimals.valueChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Decimals"), self.bt_decimals)
        self.bt_header = QCheckBox(tr("Header row"))
        self.bt_header.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_header)
        self.bt_total = QCheckBox(tr("Total row"))
        self.bt_total.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_total)
        self.bt_grid = QCheckBox(tr("Lines between the rows"))
        self.bt_grid.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_grid)
        self.bt_border = QCheckBox(tr("Border"))
        self.bt_border.toggled.connect(self._on_bim_table_props)
        form.addRow(self.bt_border)
        self.bt_per_page = QSpinBox()
        self.bt_per_page.setRange(0, 999)
        self.bt_per_page.setSpecialValueText(tr("All"))
        self.bt_per_page.setToolTip(tr(
            "Split a long table over several sheets: put one table on "
            "each and pick the page each one shows."))
        self.bt_per_page.valueChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Rows per page"), self.bt_per_page)
        self.bt_page = QSpinBox()
        self.bt_page.setRange(1, 999)
        self.bt_page.valueChanged.connect(self._on_bim_table_props)
        form.addRow(tr("Table page"), self.bt_page)
        self.bt_info = QLabel()
        form.addRow(self.bt_info)
        return w

    def _page_forma(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self._forma_form = form
        self.forma_stroke = QDoubleSpinBox()
        self.forma_stroke.setRange(0.1, 3.0)
        self.forma_stroke.setSingleStep(0.05)
        self.forma_stroke.setSuffix(" mm")
        self.forma_stroke.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Line width"), self.forma_stroke)
        self.forma_color_btn = QPushButton()
        self.forma_color_btn.setFixedHeight(22)
        self.forma_color_btn.clicked.connect(
            lambda: self._pick_forma_color("color", self.forma_color_btn))
        form.addRow(tr("Line colour"), self.forma_color_btn)
        self.forma_radius = QDoubleSpinBox()
        self.forma_radius.setRange(0.0, 100.0)
        self.forma_radius.setSingleStep(0.5)
        self.forma_radius.setSuffix(" mm")
        self.forma_radius.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Corner radius"), self.forma_radius)
        self.forma_sides = QDoubleSpinBox()
        self.forma_sides.setRange(3, 24)
        self.forma_sides.setDecimals(0)
        self.forma_sides.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Sides"), self.forma_sides)
        self.forma_fill = QCheckBox(tr("Fill"))
        self.forma_fill.toggled.connect(self._on_forma_props)
        form.addRow("", self.forma_fill)
        self.forma_fill_btn = QPushButton()
        self.forma_fill_btn.setFixedHeight(22)
        self.forma_fill_btn.clicked.connect(
            lambda: self._pick_forma_color("fill_color",
                                           self.forma_fill_btn))
        form.addRow(tr("Fill colour"), self.forma_fill_btn)
        self.forma_invert = QCheckBox(tr("Flip diagonal"))
        self.forma_invert.toggled.connect(self._on_forma_props)
        form.addRow("", self.forma_invert)
        # ground line
        self.forma_ground = QComboBox()
        for label, key in ((tr("Earth ticks"), "ticks"),
                           (tr("Hatched band"), "hatch"),
                           (tr("Filled band"), "band")):
            self.forma_ground.addItem(label, key)
        self.forma_ground.setToolTip(tr(
            "What hangs under the ground line: the classic 45° earth "
            "ticks, a 45° hatched band, or a translucent band in the fill "
            "colour."))
        self.forma_ground.currentIndexChanged.connect(self._on_forma_props)
        form.addRow(tr("Ground"), self.forma_ground)
        self.forma_tick = QDoubleSpinBox()
        self.forma_tick.setRange(0.5, 20.0)
        self.forma_tick.setSingleStep(0.5)
        self.forma_tick.setSuffix(" mm")
        self.forma_tick.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Tick length"), self.forma_tick)
        self.forma_tick_step = QDoubleSpinBox()
        self.forma_tick_step.setRange(0.5, 30.0)
        self.forma_tick_step.setSingleStep(0.5)
        self.forma_tick_step.setSuffix(" mm")
        self.forma_tick_step.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Tick spacing"), self.forma_tick_step)
        self.forma_band = QDoubleSpinBox()
        self.forma_band.setRange(1.0, 100.0)
        self.forma_band.setSingleStep(1.0)
        self.forma_band.setSuffix(" mm")
        self.forma_band.valueChanged.connect(self._on_forma_props)
        form.addRow(tr("Band depth"), self.forma_band)
        return w

    def _forma_row_visible(self, widget, visible: bool) -> None:
        widget.setVisible(visible)
        label = self._forma_form.labelForField(widget)
        if label is not None:
            label.setVisible(visible)

    def _pick_forma_color(self, attr: str, button) -> None:
        item = self._selected_item()
        if not isinstance(item, FormaCanvasItem):
            return
        col = get_color(QColor(getattr(item.model, attr)),
                                    self, tr("Colour"))
        if col.isValid():
            self._panel_edit(item, {attr: col.name()})
            button.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")

    def _page_cota(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.cota_scale = QComboBox()
        self.cota_scale.setEditable(True)
        self.cota_scale.addItems([format_scale(n) for n in COMMON_SCALES])
        self.cota_scale.currentTextChanged.connect(self._on_cota_props)
        form.addRow(tr("Scale"), self.cota_scale)
        self.cota_text = QLineEdit()
        self.cota_text.setPlaceholderText(tr("(automatic)"))
        self.cota_text.editingFinished.connect(self._on_cota_props)
        form.addRow(tr("Label"), self.cota_text)
        self.cota_sep = QDoubleSpinBox()
        self.cota_sep.setRange(-1000.0, 1000.0)   # an A0 is 1189 mm long
        self.cota_sep.setSingleStep(0.5)
        self.cota_sep.setSuffix(" mm")
        self.cota_sep.valueChanged.connect(self._on_cota_props)
        form.addRow(tr("Separation"), self.cota_sep)
        self.cota_text_mm = QDoubleSpinBox()
        self.cota_text_mm.setRange(1.0, 10.0)
        self.cota_text_mm.setSingleStep(0.2)
        self.cota_text_mm.setSuffix(" mm")
        self.cota_text_mm.valueChanged.connect(self._on_cota_props)
        form.addRow(tr("Text height"), self.cota_text_mm)
        self.cota_decimals = QDoubleSpinBox()
        self.cota_decimals.setRange(0, 6)
        self.cota_decimals.setDecimals(0)
        self.cota_decimals.valueChanged.connect(self._on_cota_props)
        form.addRow(tr("Decimals"), self.cota_decimals)
        self.cota_units = QComboBox()
        from core.units import UNIT_CHOICES
        self.cota_units.addItems(list(UNIT_CHOICES))
        self.cota_units.setToolTip(tr(
            "How the measurement reads: metres, centimetres, millimetres, "
            "decimal inches or feet, feet-and-inches, or fractional inches "
            "(1 1/2\"). For fractions, Decimals picks the finest denominator: "
            "0 = whole inches, 1 = 1/4, 2 = 1/16, 3 = 1/32, 4 = 1/64."))
        self.cota_units.currentTextChanged.connect(self._on_cota_props)
        form.addRow(tr("Units"), self.cota_units)
        self.cota_show_unit = QCheckBox(tr("Show unit"))
        self.cota_show_unit.setToolTip(tr(
            "Off: only the number (1.30 instead of 1.30 m), for sheets "
            "that state the unit once. Feet and inches together keep "
            "their marks."))
        self.cota_show_unit.toggled.connect(self._on_cota_props)
        form.addRow("", self.cota_show_unit)
        self.cota_ends = QComboBox()
        for label, key in ((tr("Arrows"), "arrow"),
                           (tr("Oblique ticks"), "tick"),
                           (tr("None"), "none")):
            self.cota_ends.addItem(label, key)
        self.cota_ends.currentIndexChanged.connect(self._on_cota_props)
        form.addRow(tr("Ends"), self.cota_ends)
        self.cota_stroke = QDoubleSpinBox()
        self.cota_stroke.setRange(0.1, 1.5)
        self.cota_stroke.setSingleStep(0.05)
        self.cota_stroke.setSuffix(" mm")
        self.cota_stroke.valueChanged.connect(self._on_cota_props)
        form.addRow(tr("Line width"), self.cota_stroke)
        self.cota_color_btn = QPushButton()
        self.cota_color_btn.setFixedHeight(22)
        self.cota_color_btn.clicked.connect(self._on_pick_cota_color)
        form.addRow(tr("Colour"), self.cota_color_btn)
        # ISO's «above» is what every new cota is born with; «below» is
        # for the cota whose upper side is taken (a wall, another chain).
        # The German/Japanese «centered» and the «aside» positions stay off
        # the menu (Marco, 2026-09-20: «en posición de texto sé
        # restrictivo»); the painter still honours a cota that carries one
        # of them, so an existing sheet keeps its look.
        self.cota_text_pos = QComboBox()
        self.cota_text_pos.addItem(tr("Above the line (ISO)"), "above")
        self.cota_text_pos.addItem(tr("Below the line"), "below")
        self.cota_text_pos.currentIndexChanged.connect(self._on_cota_props)
        form.addRow(tr("Text position"), self.cota_text_pos)
        self.cota_offset = QDoubleSpinBox()
        self.cota_offset.setRange(0.0, 20.0)
        self.cota_offset.setSingleStep(0.1)
        self.cota_offset.setSuffix(" mm")
        self.cota_offset.setToolTip(tr(
            "Gap between the dimension line and its text, on paper. "
            "(Separation moves the line away from the measured points.)"))
        self.cota_offset.valueChanged.connect(self._on_cota_props)
        form.addRow(tr("Text gap"), self.cota_offset)
        self.cota_text_flip = QCheckBox(tr("Flip text direction"))
        self.cota_text_flip.setToolTip(tr(
            "Turns the text half a turn so it reads the other way along "
            "the line — a vertical dimension read from the right instead "
            "of from the left. The text stays on the same side."))
        self.cota_text_flip.toggled.connect(self._on_cota_props)
        form.addRow("", self.cota_text_flip)
        # AutoCAD's DIMALIGNED / DIMLINEAR. A cota already drawn can be
        # straightened from here, which is the way back when Shift was let
        # go a moment early (Rafael, 41:30).
        self.cota_axis = QComboBox()
        for label, key in ((tr("Aligned with the two points"), ""),
                           (tr("Forced horizontal"), "h"),
                           (tr("Forced vertical"), "v")):
            self.cota_axis.addItem(label, key)
        self.cota_axis.setToolTip(tr(
            "A forced dimension measures only the horizontal or vertical "
            "part between the two points and draws its line straight, with "
            "extension lines of different lengths. Shift while drawing does "
            "the same."))
        self.cota_axis.currentIndexChanged.connect(self._on_cota_props)
        form.addRow(tr("Direction"), self.cota_axis)
        self.cota_text_along = QComboBox()
        for label, key in ((tr("Over the middle"), "middle"),
                           (tr("Outside the start"), "start"),
                           (tr("Outside the end"), "end")):
            self.cota_text_along.addItem(label, key)
        self.cota_text_along.setToolTip(tr(
            "Where the label sits along the dimension line: over its "
            "middle, or beyond its first or its second point (the text "
            "beside the dimension, left or right)."))
        self.cota_text_along.currentIndexChanged.connect(self._on_cota_props)
        form.addRow(tr("Along the line"), self.cota_text_along)
        self.cota_text_reset = QPushButton(tr("Put the text back"))
        self.cota_text_reset.setToolTip(tr(
            "The label can be dragged anywhere with the mouse: "
            "grab it by its text. This returns it to its automatic spot."))
        self.cota_text_reset.clicked.connect(self._on_cota_text_reset)
        form.addRow("", self.cota_text_reset)
        # Aligned is ISO's first method, the one on Rafael's sheet, and
        # what every new cota is born with. Horizontal stays on the menu,
        # named for what it is, so a cota that carries it can be brought
        # back to the standard from here (2026-09-20).
        self.cota_text_align = QComboBox()
        for label, key in ((tr("Aligned to the line (ISO)"), "aligned"),
                           (tr("Horizontal (outside the standard)"),
                            "horizontal")):
            self.cota_text_align.addItem(label, key)
        self.cota_text_align.currentIndexChanged.connect(self._on_cota_props)
        form.addRow(tr("Text orientation"), self.cota_text_align)
        self.cota_text_same = QCheckBox(tr("Text colour = line colour"))
        self.cota_text_same.setChecked(True)
        self.cota_text_same.toggled.connect(self._on_cota_props)
        form.addRow("", self.cota_text_same)
        self.cota_text_color_btn = QPushButton()
        self.cota_text_color_btn.setFixedHeight(22)
        self.cota_text_color_btn.clicked.connect(self._on_pick_cota_text_color)
        form.addRow(tr("Text colour"), self.cota_text_color_btn)
        self.cota_bg_check = QCheckBox(tr("Text background"))
        self.cota_bg_check.toggled.connect(
            lambda on: self._toggle_item_bg("text_bg", on, self.cota_bg_btn))
        form.addRow("", self.cota_bg_check)
        self.cota_bg_btn = QPushButton()
        self.cota_bg_btn.setFixedHeight(22)
        self.cota_bg_btn.clicked.connect(
            lambda: self._pick_item_bg("text_bg", self.cota_bg_check,
                                       self.cota_bg_btn))
        form.addRow(tr("Background colour"), self.cota_bg_btn)
        self.cota_bg_opacity = self._opacity_spin("text_bg_opacity")
        form.addRow(tr("Background opacity"), self.cota_bg_opacity)
        return w

    def _page_llamada(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.ll_number = QLineEdit()
        self.ll_number.setToolTip(tr("The detail's number (upper half of "
                                     "the bubble)."))
        self.ll_number.textChanged.connect(self._on_llamada_props)
        form.addRow(tr("Detail number"), self.ll_number)
        self.ll_sheet = QLineEdit()
        self.ll_sheet.setToolTip(local_field_names(tr(
            "The sheet the detail is drawn on (lower half): «L-05», or "
            "{lamina} for this sheet's own name.")))
        self.ll_sheet.textChanged.connect(self._on_llamada_props)
        form.addRow(tr("Detail sheet"), self.ll_sheet)
        self.ll_shape = QComboBox()
        self.ll_shape.addItem(tr("Rectangle"), "rect")
        self.ll_shape.addItem(tr("Circle"), "circle")
        self.ll_shape.currentIndexChanged.connect(self._on_llamada_props)
        form.addRow(tr("Shape"), self.ll_shape)
        self.ll_size = QDoubleSpinBox()
        self.ll_size.setRange(1.5, 10.0)
        self.ll_size.setSingleStep(0.25)
        self.ll_size.setSuffix(" mm")
        self.ll_size.valueChanged.connect(self._on_llamada_props)
        form.addRow(tr("Text height"), self.ll_size)
        self.ll_stroke = QDoubleSpinBox()
        self.ll_stroke.setRange(0.1, 1.5)
        self.ll_stroke.setSingleStep(0.05)
        self.ll_stroke.setSuffix(" mm")
        self.ll_stroke.valueChanged.connect(self._on_llamada_props)
        form.addRow(tr("Line width"), self.ll_stroke)
        self.ll_color_btn = QPushButton()
        self.ll_color_btn.setFixedHeight(22)
        self.ll_color_btn.clicked.connect(
            lambda: self._pick_item_color("color", self.ll_color_btn))
        form.addRow(tr("Colour"), self.ll_color_btn)
        self.ll_follow = QCheckBox(tr("Moves with its frame"))
        self.ll_follow.toggled.connect(self._on_llamada_props)
        form.addRow("", self.ll_follow)
        return w

    def _page_nivel(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.nv_text = QLineEdit()
        self.nv_text.setToolTip(tr(
            "{z} is the level; a text without it gets the level appended."))
        self.nv_text.textChanged.connect(self._on_nivel_props)
        form.addRow(tr("Text"), self.nv_text)
        self.nv_symbol = QComboBox()
        self.nv_symbol.addItem(tr("Triangle (section, elevation)"), "triangle")
        self.nv_symbol.addItem(tr("Quartered circle (plan)"), "circle")
        self.nv_symbol.currentIndexChanged.connect(self._on_nivel_props)
        form.addRow(tr("Symbol"), self.nv_symbol)
        self.nv_state = QLabel("")
        form.addRow("", self.nv_state)
        self.nv_units = QComboBox()
        from core.units import UNIT_CHOICES
        self.nv_units.addItems(list(UNIT_CHOICES))
        self.nv_units.setToolTip(tr(
            "How the measurement reads: metres, centimetres, millimetres, "
            "decimal inches or feet, feet-and-inches, or fractional inches "
            "(1 1/2\"). For fractions, Decimals picks the finest denominator: "
            "0 = whole inches, 1 = 1/4, 2 = 1/16, 3 = 1/32, 4 = 1/64."))
        self.nv_units.currentTextChanged.connect(self._on_nivel_props)
        form.addRow(tr("Units"), self.nv_units)
        self.nv_z = QDoubleSpinBox()
        self.nv_z.setRange(-100000.0, 100000.0)
        self.nv_z.setDecimals(3)
        self.nv_z.setSuffix(" m")
        self.nv_z.setToolTip(tr(
            "The level of a free mark. An anchored mark reads the model "
            "point's height instead."))
        self.nv_z.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Level"), self.nv_z)
        self.nv_datum = QDoubleSpinBox()
        self.nv_datum.setRange(-100000.0, 100000.0)
        self.nv_datum.setDecimals(3)
        self.nv_datum.setSuffix(" m")
        self.nv_datum.setToolTip(tr(
            "The model height that reads ±0.00 (the finished floor of the "
            "ground level, say)."))
        self.nv_datum.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Datum"), self.nv_datum)
        self.nv_decimals = QDoubleSpinBox()
        self.nv_decimals.setRange(0, 6)
        self.nv_decimals.setDecimals(0)
        self.nv_decimals.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Decimals"), self.nv_decimals)
        self.nv_size = QDoubleSpinBox()
        self.nv_size.setRange(1.0, 12.0)
        self.nv_size.setSingleStep(0.25)
        self.nv_size.setSuffix(" mm")
        self.nv_size.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Text height"), self.nv_size)
        self.nv_line = QDoubleSpinBox()
        self.nv_line.setRange(2.0, 200.0)
        self.nv_line.setSuffix(" mm")
        self.nv_line.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Level line"), self.nv_line)
        self.nv_mirror = QCheckBox(tr("Line and text to the left"))
        self.nv_mirror.toggled.connect(self._on_nivel_props)
        form.addRow("", self.nv_mirror)
        self.nv_stroke = QDoubleSpinBox()
        self.nv_stroke.setRange(0.1, 1.5)
        self.nv_stroke.setSingleStep(0.05)
        self.nv_stroke.setSuffix(" mm")
        self.nv_stroke.valueChanged.connect(self._on_nivel_props)
        form.addRow(tr("Line width"), self.nv_stroke)
        self.nv_color_btn = QPushButton()
        self.nv_color_btn.setFixedHeight(22)
        self.nv_color_btn.clicked.connect(
            lambda: self._pick_item_color("color", self.nv_color_btn))
        form.addRow(tr("Colour"), self.nv_color_btn)
        return w

    def _page_etiqueta(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.et_text = QPlainTextEdit()
        self.et_text.setMaximumHeight(70)
        self.et_text.setToolTip(local_field_names(tr(
            "Dynamic fields: {proyecto} {autor} {lamina} {escala} {escena} "
            "{fecha} {archivo} {nombre} {hoja} {total}")) + "\n" + tr(
            "BIM values: {bim:IfcWindow.count}, {bim:IfcSlab.area}, "
            "{bim:layer=Walls.IfcWall.volume}, {bim:outline:2=Ground "
            "floor.IfcWindow.count}"))
        self.et_text.textChanged.connect(self._on_etiqueta_props)
        form.addRow(tr("Text"), self.et_text)
        self.et_size = QDoubleSpinBox()
        self.et_size.setRange(4.0, 72.0)
        self.et_size.setSuffix(" pt")
        self.et_size.setValue(11.0)
        self.et_size.valueChanged.connect(self._on_etiqueta_props)
        form.addRow(tr("Size"), self.et_size)
        et_style = QHBoxLayout()
        self.et_bold = QCheckBox(tr("Bold"))
        self.et_bold.toggled.connect(self._on_etiqueta_props)
        et_style.addWidget(self.et_bold)
        self.et_italic = QCheckBox(tr("Italic"))
        self.et_italic.toggled.connect(self._on_etiqueta_props)
        et_style.addWidget(self.et_italic)
        self.et_underline = QCheckBox(tr("Underline"))
        self.et_underline.toggled.connect(self._on_etiqueta_props)
        et_style.addWidget(self.et_underline)
        form.addRow("", et_style)
        self.et_arrow = QCheckBox(tr("Arrow head"))
        self.et_arrow.setChecked(True)
        self.et_arrow.toggled.connect(self._on_etiqueta_props)
        self.et_dot = QCheckBox(tr("Dot at the text"))
        self.et_dot.setChecked(True)
        self.et_dot.toggled.connect(self._on_etiqueta_props)
        ends = QHBoxLayout()
        ends.addWidget(self.et_arrow)
        ends.addWidget(self.et_dot)
        form.addRow("", ends)
        self.et_stroke = QDoubleSpinBox()
        self.et_stroke.setRange(0.1, 1.5)
        self.et_stroke.setSingleStep(0.05)
        self.et_stroke.setSuffix(" mm")
        self.et_stroke.setValue(0.25)
        self.et_stroke.valueChanged.connect(self._on_etiqueta_props)
        form.addRow(tr("Line width"), self.et_stroke)
        self.et_color_btn = QPushButton()
        self.et_color_btn.setFixedHeight(22)
        self.et_color_btn.clicked.connect(
            lambda: self._pick_item_color("color", self.et_color_btn))
        form.addRow(tr("Colour"), self.et_color_btn)
        self.et_bg_check = QCheckBox(tr("Background"))
        self.et_bg_check.toggled.connect(
            lambda on: self._toggle_item_bg("bg_color", on, self.et_bg_btn))
        form.addRow("", self.et_bg_check)
        self.et_bg_btn = QPushButton()
        self.et_bg_btn.setFixedHeight(22)
        self.et_bg_btn.clicked.connect(
            lambda: self._pick_item_bg("bg_color", self.et_bg_check,
                                       self.et_bg_btn))
        form.addRow(tr("Background colour"), self.et_bg_btn)
        self.et_bg_opacity = self._opacity_spin("bg_opacity")
        form.addRow(tr("Background opacity"), self.et_bg_opacity)
        return w

    def _page_cota_rad(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.crad_kind = QComboBox()
        for label, key in ((tr("Radius (R)"), "radius"),
                           (tr("Diameter (\u00d8)"), "diameter")):
            self.crad_kind.addItem(label, key)
        self.crad_kind.currentIndexChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Type"), self.crad_kind)
        self.crad_text = QLineEdit()
        self.crad_text.setPlaceholderText(tr("(automatic)"))
        self.crad_text.editingFinished.connect(self._on_cota_rad_props)
        form.addRow(tr("Label"), self.crad_text)
        self.crad_radius = QDoubleSpinBox()
        self.crad_radius.setRange(0.5, 600.0)
        self.crad_radius.setSingleStep(0.5)
        self.crad_radius.setSuffix(" mm")
        self.crad_radius.valueChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Radius on paper"), self.crad_radius)
        self.crad_angle = QDoubleSpinBox()
        self.crad_angle.setRange(-180.0, 180.0)
        self.crad_angle.setSingleStep(5.0)
        self.crad_angle.setSuffix("\u00b0")
        self.crad_angle.valueChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Direction"), self.crad_angle)
        self.crad_place = QComboBox()
        for label, key in ((tr("Automatic"), "auto"),
                           (tr("Inside"), "in"),
                           (tr("Outside"), "out")):
            self.crad_place.addItem(label, key)
        self.crad_place.setToolTip(tr(
            "Where the words and the arrows go. Automatic puts them inside "
            "while they fit and takes them out when they do not, which is "
            "what the standard asks."))
        self.crad_place.currentIndexChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Text placement"), self.crad_place)
        self.crad_centre = QCheckBox(tr("Centre mark"))
        self.crad_centre.toggled.connect(self._on_cota_rad_props)
        form.addRow("", self.crad_centre)
        self.crad_text_mm = QDoubleSpinBox()
        self.crad_text_mm.setRange(1.0, 10.0)
        self.crad_text_mm.setSingleStep(0.2)
        self.crad_text_mm.setSuffix(" mm")
        self.crad_text_mm.valueChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Text height"), self.crad_text_mm)
        self.crad_decimals = QDoubleSpinBox()
        self.crad_decimals.setRange(0, 6)
        self.crad_decimals.setDecimals(0)
        self.crad_decimals.valueChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Decimals"), self.crad_decimals)
        self.crad_units = QComboBox()
        from core.units import UNIT_CHOICES
        self.crad_units.addItems(list(UNIT_CHOICES))
        self.crad_units.currentTextChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Units"), self.crad_units)
        self.crad_show_unit = QCheckBox(tr("Show unit"))
        self.crad_show_unit.toggled.connect(self._on_cota_rad_props)
        form.addRow("", self.crad_show_unit)
        self.crad_ends = QComboBox()
        for label, key in ((tr("Arrows"), "arrow"),
                           (tr("Oblique ticks"), "tick"),
                           (tr("None"), "none")):
            self.crad_ends.addItem(label, key)
        self.crad_ends.currentIndexChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Ends"), self.crad_ends)
        self.crad_stroke = QDoubleSpinBox()
        self.crad_stroke.setRange(0.1, 1.5)
        self.crad_stroke.setSingleStep(0.05)
        self.crad_stroke.setSuffix(" mm")
        self.crad_stroke.valueChanged.connect(self._on_cota_rad_props)
        form.addRow(tr("Line width"), self.crad_stroke)
        self.crad_color_btn = QPushButton()
        self.crad_color_btn.setFixedHeight(22)
        self.crad_color_btn.clicked.connect(
            lambda: self._pick_item_color("color", self.crad_color_btn))
        form.addRow(tr("Colour"), self.crad_color_btn)
        return w

    def _on_cota_rad_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CotaRadialCanvasItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "kind": self.crad_kind.currentData() or "radius",
            "text": self.crad_text.text(),
            "radius_mm": self.crad_radius.value(),
            "angle_deg": self.crad_angle.value(),
            "placement": self.crad_place.currentData() or "auto",
            "centre_mark": self.crad_centre.isChecked(),
            "text_mm": self.crad_text_mm.value(),
            "decimals": int(self.crad_decimals.value()),
            "units": self.crad_units.currentText() or "m",
            "show_unit": self.crad_show_unit.isChecked(),
            "ends": self.crad_ends.currentData() or "arrow",
            "stroke_mm": self.crad_stroke.value()})

    def _page_cota_ang(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.cang_text = QLineEdit()
        self.cang_text.setPlaceholderText(tr("(automatic)"))
        self.cang_text.editingFinished.connect(self._on_cota_ang_props)
        form.addRow(tr("Label"), self.cang_text)
        self.cang_radius = QDoubleSpinBox()
        self.cang_radius.setRange(2.0, 300.0)
        self.cang_radius.setSingleStep(0.5)
        self.cang_radius.setSuffix(" mm")
        self.cang_radius.valueChanged.connect(self._on_cota_ang_props)
        form.addRow(tr("Arc radius"), self.cang_radius)
        self.cang_text_mm = QDoubleSpinBox()
        self.cang_text_mm.setRange(1.0, 10.0)
        self.cang_text_mm.setSingleStep(0.2)
        self.cang_text_mm.setSuffix(" mm")
        self.cang_text_mm.valueChanged.connect(self._on_cota_ang_props)
        form.addRow(tr("Text height"), self.cang_text_mm)
        self.cang_decimals = QDoubleSpinBox()
        self.cang_decimals.setRange(0, 4)
        self.cang_decimals.setDecimals(0)
        self.cang_decimals.valueChanged.connect(self._on_cota_ang_props)
        form.addRow(tr("Decimals"), self.cang_decimals)
        self.cang_ends = QComboBox()
        for label, key in ((tr("Arrows"), "arrow"),
                           (tr("Oblique ticks"), "tick"),
                           (tr("None"), "none")):
            self.cang_ends.addItem(label, key)
        self.cang_ends.currentIndexChanged.connect(self._on_cota_ang_props)
        form.addRow(tr("Ends"), self.cang_ends)
        self.cang_stroke = QDoubleSpinBox()
        self.cang_stroke.setRange(0.1, 1.5)
        self.cang_stroke.setSingleStep(0.05)
        self.cang_stroke.setSuffix(" mm")
        self.cang_stroke.valueChanged.connect(self._on_cota_ang_props)
        form.addRow(tr("Line width"), self.cang_stroke)
        self.cang_color_btn = QPushButton()
        self.cang_color_btn.setFixedHeight(22)
        self.cang_color_btn.clicked.connect(
            lambda: self._pick_item_color("color", self.cang_color_btn))
        form.addRow(tr("Colour"), self.cang_color_btn)
        self.cang_text_color_btn = QPushButton()
        self.cang_text_color_btn.setFixedHeight(22)
        self.cang_text_color_btn.clicked.connect(
            lambda: self._pick_item_color("text_color",
                                          self.cang_text_color_btn))
        form.addRow(tr("Text colour"), self.cang_text_color_btn)
        self.cang_bg_check = QCheckBox(tr("Text background"))
        self.cang_bg_check.toggled.connect(
            lambda on: self._toggle_item_bg("text_bg", on, self.cang_bg_btn))
        form.addRow("", self.cang_bg_check)
        self.cang_bg_btn = QPushButton()
        self.cang_bg_btn.setFixedHeight(22)
        self.cang_bg_btn.clicked.connect(
            lambda: self._pick_item_bg("text_bg", self.cang_bg_check,
                                       self.cang_bg_btn))
        form.addRow(tr("Background colour"), self.cang_bg_btn)
        self.cang_bg_opacity = self._opacity_spin("text_bg_opacity")
        form.addRow(tr("Background opacity"), self.cang_bg_opacity)
        return w

    def _page_image(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.img_label = QLabel("—")
        self.img_label.setWordWrap(True)
        form.addRow(tr("File"), self.img_label)
        btn = QPushButton(tr("Choose image…"))
        btn.clicked.connect(self._on_pick_image)
        form.addRow(btn)
        self.img_restore = QPushButton(tr("Restore the picture's proportions"))
        self.img_restore.setToolTip(tr(
            "Give the box the picture's own proportions, inside the box it "
            "has now. With several images selected, all of them."))
        self.img_restore.clicked.connect(self._on_restore_proportions)
        form.addRow(self.img_restore)
        self.img_opacity = self._opacity_spin("opacity")
        form.addRow(tr("Opacity"), self.img_opacity)
        self.img_shape = QComboBox()
        self.img_shape.addItem(tr("Rectangle"), "rect")
        self.img_shape.addItem(tr("Rounded corners"), "rounded")
        self.img_shape.addItem(tr("Ellipse / circle"), "ellipse")
        self.img_shape.setToolTip(tr(
            "The cut-out. Make the box square for a circle; pick «Cover» "
            "below so the photo is cropped, not squashed."))
        self.img_shape.currentIndexChanged.connect(self._on_image_props)
        form.addRow(tr("Shape"), self.img_shape)
        self.img_radius = QDoubleSpinBox()
        self.img_radius.setRange(0.5, 100.0)
        self.img_radius.setSingleStep(0.5)
        self.img_radius.setSuffix(" mm")
        self.img_radius.setValue(4.0)
        self.img_radius.valueChanged.connect(self._on_image_props)
        form.addRow(tr("Corner radius"), self.img_radius)
        self.img_feather = QDoubleSpinBox()
        self.img_feather.setRange(0.0, 50.0)
        self.img_feather.setSingleStep(0.5)
        self.img_feather.setSuffix(" mm")
        self.img_feather.setSpecialValueText(tr("hard edge"))
        self.img_feather.setToolTip(tr(
            "Fade the edge into the paper over this width."))
        self.img_feather.valueChanged.connect(self._on_image_props)
        form.addRow(tr("Feathered edge"), self.img_feather)
        self.img_fit = QComboBox()
        self.img_fit.addItem(tr("Stretch to the box"), "stretch")
        self.img_fit.addItem(tr("Cover (crop to fill)"), "cover")
        self.img_fit.addItem(tr("Contain (fit inside)"), "contain")
        self.img_fit.currentIndexChanged.connect(self._on_image_props)
        form.addRow(tr("Fit"), self.img_fit)
        self.img_border = QCheckBox(tr("Outline"))
        self.img_border.toggled.connect(self._on_image_props)
        form.addRow(self.img_border)
        self.img_border_mm = QDoubleSpinBox()
        self.img_border_mm.setRange(0.1, 2.0)
        self.img_border_mm.setSingleStep(0.05)
        self.img_border_mm.setSuffix(" mm")
        self.img_border_mm.setValue(0.3)
        self.img_border_mm.valueChanged.connect(self._on_image_props)
        form.addRow(tr("Outline width"), self.img_border_mm)
        self.img_border_btn = QPushButton()
        self.img_border_btn.setFixedHeight(22)
        self.img_border_btn.clicked.connect(
            lambda: self._pick_item_color("border_color", self.img_border_btn))
        form.addRow(tr("Outline colour"), self.img_border_btn)
        return w

    def _on_image_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, ImageItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "shape": self.img_shape.currentData() or "rect",
            "radius_mm": float(self.img_radius.value()),
            "feather_mm": float(self.img_feather.value()),
            "fit": self.img_fit.currentData() or "stretch",
            "border": self.img_border.isChecked(),
            "border_mm": float(self.img_border_mm.value())})
        self.img_radius.setEnabled(item.model.shape == "rounded")

    def _page_cajetin(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        # -- design: the built-in looks, then the user's saved title blocks
        design_row = QWidget()
        dh = QHBoxLayout(design_row)
        dh.setContentsMargins(0, 0, 0, 0)
        self.caj_design = QComboBox()
        self.caj_design.setToolTip(tr(
            "A built-in look, or one of your saved title blocks (rows, "
            "size and look). The rows stay yours when you pick a look."))
        self.caj_design.currentIndexChanged.connect(self._on_cajetin_design)
        dh.addWidget(self.caj_design, 1)
        tpl_btn = QPushButton(tr("Templates…"))
        tpl_btn.setToolTip(tr(
            "Save this title block as a template, apply one, or make one "
            "the default for new title blocks."))
        tpl_btn.clicked.connect(self._on_cajetin_templates_menu)
        dh.addWidget(tpl_btn)
        form.addRow(tr("Design"), design_row)
        self._reload_cajetin_designs()
        self.caj_table = QTableWidget(0, 2)
        self.caj_table.setHorizontalHeaderLabels([tr("Field"), tr("Value")])
        self.caj_table.horizontalHeader().setStretchLastSection(True)
        self.caj_table.verticalHeader().setVisible(False)
        self.caj_table.setMinimumHeight(150)
        self.caj_table.itemChanged.connect(self._on_cajetin_props)
        form.addRow(self.caj_table)
        btns = QWidget()
        hb = QHBoxLayout(btns)
        hb.setContentsMargins(0, 0, 0, 0)
        add_btn = QPushButton(tr("+ Row"))
        add_btn.clicked.connect(self._on_cajetin_add_row)
        del_btn = QPushButton(tr("− Row"))
        del_btn.clicked.connect(self._on_cajetin_del_row)
        hb.addWidget(add_btn)
        hb.addWidget(del_btn)
        hb.addStretch(1)
        form.addRow(btns)
        self.caj_w = QDoubleSpinBox()
        self.caj_w.setRange(30.0, 2000.0)
        self.caj_w.setSuffix(" mm")
        self.caj_w.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Width"), self.caj_w)
        self.caj_h = QDoubleSpinBox()
        self.caj_h.setRange(10.0, 500.0)
        self.caj_h.setSuffix(" mm")
        self.caj_h.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Height"), self.caj_h)
        self.caj_columns = QDoubleSpinBox()
        self.caj_columns.setRange(1, 4)
        self.caj_columns.setDecimals(0)
        self.caj_columns.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Columns"), self.caj_columns)
        self.caj_label_mm = QDoubleSpinBox()
        self.caj_label_mm.setRange(0.0, 150.0)
        self.caj_label_mm.setSingleStep(1.0)
        self.caj_label_mm.setSuffix(" mm")
        self.caj_label_mm.setSpecialValueText(tr("automatic"))
        self.caj_label_mm.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Label column"), self.caj_label_mm)
        self.caj_layout = QComboBox()
        for label, key in ((tr("Grid"), "grid"), (tr("Header band"), "banded"),
                           (tr("Minimal"), "minimal")):
            self.caj_layout.addItem(label, key)
        self.caj_layout.currentIndexChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Layout"), self.caj_layout)
        self.caj_corner = QComboBox()
        for label, key in ((tr("Square"), "square"), (tr("Rounded"), "rounded"),
                           (tr("Chamfered"), "chamfer")):
            self.caj_corner.addItem(label, key)
        self.caj_corner.currentIndexChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Corners"), self.caj_corner)
        self.caj_radius = QDoubleSpinBox()
        self.caj_radius.setRange(0.5, 25.0)
        self.caj_radius.setSingleStep(0.5)
        self.caj_radius.setSuffix(" mm")
        self.caj_radius.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Corner radius"), self.caj_radius)
        self.caj_border = QDoubleSpinBox()
        self.caj_border.setRange(0.1, 2.5)
        self.caj_border.setSingleStep(0.05)
        self.caj_border.setSuffix(" mm")
        self.caj_border.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Outer border"), self.caj_border)
        self.caj_line = QDoubleSpinBox()
        self.caj_line.setRange(0.05, 1.5)
        self.caj_line.setSingleStep(0.05)
        self.caj_line.setSuffix(" mm")
        self.caj_line.valueChanged.connect(self._on_cajetin_props)
        form.addRow(tr("Inner lines"), self.caj_line)
        self.caj_double = QCheckBox(tr("Double border"))
        self.caj_double.toggled.connect(self._on_cajetin_props)
        form.addRow("", self.caj_double)
        self.caj_fill_check = QCheckBox(tr("Fill (labels / band)"))
        self.caj_fill_check.toggled.connect(self._on_cajetin_fill_toggled)
        form.addRow("", self.caj_fill_check)
        self.caj_fill_btn = QPushButton()
        self.caj_fill_btn.setFixedHeight(22)
        self.caj_fill_btn.clicked.connect(
            lambda: self._pick_item_bg("fill_color", self.caj_fill_check,
                                       self.caj_fill_btn))
        form.addRow(tr("Fill colour"), self.caj_fill_btn)
        self.caj_color_btns = {}
        for attr, label in (("label_color", tr("Label colour")),
                            ("text_color", tr("Text colour")),
                            ("line_color", tr("Line colour"))):
            btn = QPushButton()
            btn.setFixedHeight(22)
            btn.clicked.connect(
                lambda _c=False, a=attr, b=btn: self._pick_item_color(a, b))
            form.addRow(label, btn)
            self.caj_color_btns[attr] = btn
        return w

    def _reload_cajetin_designs(self) -> None:
        """The design combo: "(custom)", the built-in looks, then the
        user's saved title blocks."""
        from core.composition import CAJETIN_DESIGNS
        combo = self.caj_design
        was = self._updating
        self._updating = True
        combo.clear()
        combo.addItem(tr("(custom)"), "")
        for key, label, _fields in CAJETIN_DESIGNS:
            combo.addItem(tr(label), key)
        names = self.cajetin_template_names()
        if names:
            combo.insertSeparator(combo.count())
            for n in names:
                combo.addItem(n, "tpl:" + n)
        self._updating = was

    def _page_scalebar(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.sb_scale = QComboBox()
        self.sb_scale.setEditable(True)
        self.sb_scale.addItems([f"1:{n}" for n in COMMON_SCALES])
        self.sb_scale.currentTextChanged.connect(self._on_scalebar_props)
        form.addRow(tr("Scale"), self.sb_scale)
        self.sb_segments = QDoubleSpinBox()
        self.sb_segments.setRange(2, 10)
        self.sb_segments.setDecimals(0)
        self.sb_segments.valueChanged.connect(self._on_scalebar_props)
        form.addRow(tr("Segments"), self.sb_segments)
        self._add_bg_rows(form, "sb")
        return w

    def _page_perfil(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.pf_path = QComboBox()
        self.pf_path.currentIndexChanged.connect(self._on_perfil_props)
        form.addRow(tr("Traced path"), self.pf_path)
        self.pf_scale = QComboBox()
        self.pf_scale.setEditable(True)
        self.pf_scale.addItem(tr("Fit to width"), 0.0)
        for n in COMMON_SCALES:
            self.pf_scale.addItem(f"1:{n}", float(n))
        self.pf_scale.currentTextChanged.connect(self._on_perfil_props)
        form.addRow(tr("Horizontal scale"), self.pf_scale)
        self.pf_exag = QDoubleSpinBox()
        self.pf_exag.setRange(0.0, 100.0)
        self.pf_exag.setDecimals(1)
        self.pf_exag.setSingleStep(1.0)
        self.pf_exag.setPrefix("×")
        self.pf_exag.setSpecialValueText(tr("auto (fit the height)"))
        self.pf_exag.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Vertical exaggeration"), self.pf_exag)
        self.pf_grid = QCheckBox(tr("Grid"))
        self.pf_grid.toggled.connect(self._on_perfil_props)
        form.addRow("", self.pf_grid)
        self.pf_grid_h = QDoubleSpinBox()
        self.pf_grid_h.setRange(0.0, 100000.0)
        self.pf_grid_h.setDecimals(1)
        self.pf_grid_h.setSuffix(" m")
        self.pf_grid_h.setSpecialValueText(tr("auto"))
        self.pf_grid_h.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Chainage step"), self.pf_grid_h)
        self.pf_grid_v = QDoubleSpinBox()
        self.pf_grid_v.setRange(0.0, 10000.0)
        self.pf_grid_v.setDecimals(1)
        self.pf_grid_v.setSuffix(" m")
        self.pf_grid_v.setSpecialValueText(tr("auto"))
        self.pf_grid_v.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Elevation step"), self.pf_grid_v)
        self.pf_fill = QCheckBox(tr("Tint the ground"))
        self.pf_fill.toggled.connect(self._on_perfil_props)
        form.addRow("", self.pf_fill)
        self.pf_title = QLineEdit()
        self.pf_title.setPlaceholderText(tr("Longitudinal profile — <path>"))
        self.pf_title.textChanged.connect(self._on_perfil_props)
        form.addRow(tr("Title"), self.pf_title)
        self.pf_text = QDoubleSpinBox()
        self.pf_text.setRange(1.0, 8.0)
        self.pf_text.setDecimals(1)
        self.pf_text.setSingleStep(0.2)
        self.pf_text.setSuffix(" mm")
        self.pf_text.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Text size"), self.pf_text)
        self.pf_w = QDoubleSpinBox()
        self.pf_w.setRange(20.0, 2000.0)
        self.pf_w.setSuffix(" mm")
        self.pf_w.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Width"), self.pf_w)
        self.pf_h = QDoubleSpinBox()
        self.pf_h.setRange(15.0, 2000.0)
        self.pf_h.setSuffix(" mm")
        self.pf_h.valueChanged.connect(self._on_perfil_props)
        form.addRow(tr("Height"), self.pf_h)
        return w

    # ---- composition manager -------------------------------------------------
    def _scene(self):
        return self._window.viewport.scene

    def _reload_comp_combo(self) -> None:
        self._updating = True
        self.comp_combo.clear()
        for c in self._scene().compositions:
            self.comp_combo.addItem(c.name)
        self.comp_combo.setCurrentIndex(
            self._scene().compositions.index(self.comp)
            if self.comp in self._scene().compositions else 0)
        self._updating = False
        self._refresh_sheet_tabs()      # added / renamed / deleted sheets
        self._refresh_toc_items()       # ...and every sheet index with them

    def _on_comp_switched(self, idx: int) -> None:
        QTimer.singleShot(0, self._auto_render_stale)
        if self._updating or idx < 0:
            return
        comps = self._scene().compositions
        if 0 <= idx < len(comps):
            self.comp = comps[idx]
            self.history = self._history_for_another_sheet()
            self._rebuild_canvas()
            self._refresh_sheet_tabs()

    def _history_for_another_sheet(self):
        """A fresh undo for the sheet just opened — what was done on the
        last one stays with it — that still holds the steps made to the SET
        of sheets (added, copied, deleted, renamed, moved — the Sheets tab
        and the strip): opening another page in the Sheets tab, as one does
        all the time, must not lose the undo of the paste just made."""
        from views.sheet_pages import SheetOrderCommand, SheetSetCommand
        new = ComposerHistory(on_change=self._on_history_change)
        old = getattr(self, "history", None)
        if old is not None:
            new._undo = [c for c in old._undo
                         if isinstance(c, (SheetSetCommand,
                                           SheetOrderCommand))]
        return new

    def _on_sheets_edited_outside(self, scene, sheets) -> None:
        """A script's step (``run_python``, the console) changed these
        sheets' content, or undo/redo put it back.

        The rule between the two histories: such a step belongs to the
        DOCUMENT's history (the model window's Ctrl+Z and the bridge's
        ``undo``), never to this window's. This window's item steps for
        the open sheet end where it begins, as they do when another sheet
        is opened: their before/after values were taken from a sheet the
        script has since changed, and undoing one now would overwrite the
        script's edit field by field. The steps on the SET of sheets
        stay. The frames, texts and lists are still the same objects (the
        step restores them in place), so only the canvas is redrawn."""
        if scene is not self._scene():
            return
        if any(s is self.comp for s in sheets):
            self.history = self._history_for_another_sheet()
        QTimer.singleShot(0, self._after_outside_sheet_edit)

    def _after_outside_sheet_edit(self) -> None:
        if self.comp not in self._scene().compositions:
            return                  # the open sheet went (undo of a paste…)
        self._reload_comp_combo()   # a renamed sheet: combo, tabs, indices
        self._rebuild_canvas()

    # ---- Model / sheet tabs (the strip at the bottom) -----------------------
    def _refresh_sheet_tabs(self) -> None:
        """Both strips follow the document: this one marks the open sheet,
        the main window's marks «Model»."""
        tabs = getattr(self, "_sheet_tabs", None)
        if tabs is None:
            return
        comps = self._scene().compositions
        cur = comps.index(self.comp) if self.comp in comps else 0
        tabs.refresh([c.name for c in comps], cur)
        # (the Sheets panel follows through the main window's refresh,
        # which catches the changes made over there too)
        sync = getattr(self._window, "_refresh_sheet_tabs", None)
        if sync is not None:
            sync()

    def show_sheet(self, index: int) -> None:
        """Bring this window up on sheet ``index`` (a tab click, from
        either window)."""
        comps = self._scene().compositions
        if 0 <= index < len(comps) and comps[index] is not self.comp:
            self.comp_combo.setCurrentIndex(index)     # → _on_comp_switched
        bring_to_front(self)
        self._refresh_sheet_tabs()

    def set_document_title(self, name) -> None:
        """«Sheet composer — <document>»: its taskbar button tells which
        model's sheets it holds."""
        title = tr("Sheet composer")
        self.setWindowTitle(f"{title} — {name}" if name else title)

    def step_sheet(self, step: int) -> None:
        """The sheet ``step`` places before or after this one — no
        wrap-around, as in Calc."""
        comps = self._scene().compositions
        if self.comp not in comps:
            return
        i = comps.index(self.comp) + step
        if 0 <= i < len(comps):
            self.show_sheet(i)

    def _new_sheet_tab(self) -> None:
        """The «+» tab: a new sheet, shown here."""
        self._on_comp_add()
        self.show()
        self.raise_()
        self.activateWindow()
        self._refresh_sheet_tabs()

    def _show_model(self) -> None:
        """The «Model» tab: back to the model window; this strip keeps
        marking the sheet it shows.

        Raising another window is not something a window can count on:
        under Wayland ``raise_()`` is a no-op and ``activateWindow()``
        needs a token GNOME does not always grant (Marco, 0.3.13 Flatpak:
        «quiero cambiar con los botones de abajo, no cambia»; and later,
        with a grace-period guess in place, «a veces no hace efecto, como
        que tengo que hacer doble clic»). So the hand-over does not guess: if
        this window overlaps the model window it steps aside by hiding,
        at once, on every platform — a sheet tab in the model window
        brings it back exactly as it was. Side by side (two monitors)
        both stay."""
        win = self._window
        bring_to_front(win)
        self._refresh_sheet_tabs()
        if self._covers(win):
            self.hide()

    def _covers(self, other) -> bool:
        """Whether this window's frame overlaps ``other``'s on screen."""
        return self.frameGeometry().intersects(other.frameGeometry())

    def _on_comp_rename(self) -> None:
        if self._updating:
            return
        name = self.comp_combo.currentText().strip()
        if name and name != self.comp.name:
            self.comp.name = name
            self._mark_dirty()
            self._reload_comp_combo()

    def _on_comp_add(self) -> None:
        comps = self._scene().compositions
        default = self.default_template_name()
        comp = self._composition_from_template(default) if default else None
        if comp is None:
            comp = Composicion(name=tr("Sheet {n}", n=len(comps) + 1))
            comp.frames.append(comp.default_frame())
        else:
            comp.name = tr("Sheet {n}", n=len(comps) + 1)
        comps.append(comp)
        self.comp = comp
        self._mark_dirty()
        self._reload_comp_combo()
        self._rebuild_canvas()

    def _on_comp_dup(self) -> None:
        comps = self._scene().compositions
        self.duplicate_sheet(comps.index(self.comp), show=True)

    def _on_comp_del(self) -> None:
        comps = self._scene().compositions
        self.delete_sheet(comps.index(self.comp), self)

    # ---- sheet management, shared with the Model | sheets strips -------------
    # Each of these is ONE step of this window's undo (SheetSetCommand),
    # however many sheets it touches (Marco, 20-11: the Sheets tab as the
    # pages of a PDF reader — move, copy, paste, delete).
    def _sheet_set_step(self, change) -> bool:
        """Run ``change()`` on the set of sheets as one undo step; whether
        it changed anything (nothing changed: no step, and the document is
        not marked modified)."""
        from views.sheet_pages import SheetSetCommand
        cmd = SheetSetCommand(self._scene(), change, composer=self,
                              after=self._after_sheet_set)
        if not cmd.run():
            return False
        self.history._undo.append(cmd)
        self.history._redo.clear()
        self._after_sheet_set(cmd, None)
        self._on_history_change()
        return True

    def _after_sheet_set(self, cmd, opened) -> None:
        """The set of sheets changed (a step done, undone or redone): the
        sheet shown, the strips, the sheet numbers and the pages follow.
        The canvas is rebuilt — once — by the history's own change call
        (:meth:`_on_history_change`), which also marks the document."""
        from views.sheet_pages import holds
        scene = self._scene()
        comps = scene.compositions
        if opened is not None and opened is not self.comp:
            self.comp = opened
        elif not holds(comps, self.comp) and comps:
            self.comp = comps[0]
        # This window made the change and follows it here: the sheet strip's
        # call back (sheet_browser.sync_composer) need not rebuild the
        # canvas again — the history's change call does, once.
        from core import outliner
        self._synced_shape = outliner.sheets_shape(scene)
        self._reload_comp_combo()
        # Numbers ({hoja}) may have changed on every page after the first
        # one that moved: those pages are painted again.
        before = cmd._before["sheets"] if cmd._before else []
        for i, c in enumerate(comps):
            if i >= len(before) or before[i] is not c:
                self._touch_sheet_page(c)
        panel = getattr(getattr(self, "views_panel", None), "sheets", None)
        if panel is not None:
            panel.refresh(force=True)

    def rename_sheet(self, index: int, name: str) -> None:
        comps = self._scene().compositions
        name = (name or "").strip()
        if not (0 <= index < len(comps)) or not name or comps[index].name == name:
            return
        sheet = comps[index]

        def change():
            sheet.name = name
        self._sheet_set_step(change)

    def _copy_of(self, data: dict, name: str):
        dup = Composicion.from_dict(data)
        dup.name = name + tr(" (copy)")
        dup.uid = ""              # a new sheet: in none of the original's sets
        return dup

    def duplicate_sheet(self, index: int, show: bool = False) -> None:
        """A copy of sheet *index*, right after it; ``show`` opens it here."""
        comps = self._scene().compositions
        if not (0 <= index < len(comps)):
            return
        made = self.duplicate_sheets([comps[index]])
        if show and made:
            self.comp = made[0]
            self._reload_comp_combo()
            self._rebuild_canvas()

    def duplicate_sheets(self, sheets) -> list:
        """A copy of each of ``sheets`` right after it, in its folder — one
        undo step. Returns the copies. Sheets are told apart by identity:
        two copies of one sheet are equal."""
        from views.sheet_pages import holds, index_of, place_block
        scene = self._scene()
        sheets = [c for c in scene.compositions if holds(sheets, c)]
        made: list = []

        def change():
            for src in sheets:
                dup = self._copy_of(src.to_dict(), src.name)
                comps = list(scene.compositions)
                at = index_of(comps, src) + 1
                place_block(scene, comps[:at] + [dup] + comps[at:], [dup])
                made.append(dup)
        self._sheet_set_step(change)
        return made

    def paste_sheets(self, data: list, after=None) -> list:
        """Copies of the sheets in ``data`` (``to_dict()`` of each) right
        after sheet ``after`` (``None``: the open one), in its folder —
        one undo step. Returns the new sheets."""
        from views.sheet_pages import holds, index_of, place_block
        scene = self._scene()
        if not data:
            return []
        anchor = after if holds(scene.compositions, after) else self.comp
        made = [self._copy_of(d, d.get("name") or tr("Sheet"))
                for d in data]

        def change():
            comps = list(scene.compositions)
            at = index_of(comps, anchor)
            at = at + 1 if at >= 0 else len(comps)
            for c in made:
                c.folder_id = getattr(anchor, "folder_id", None)
            place_block(scene, comps[:at] + made + comps[at:], made)
        self._sheet_set_step(change)
        return made

    def move_sheets(self, sheets, gap: int) -> bool:
        """``sheets`` (in the order of the set) to place ``gap`` between
        two sheets (0: the front, ``len``: the end) — a drag in the Sheets
        tab — as one undo step. The sheet open here stays open."""
        from views.sheet_pages import holds, moved_order, place_block
        scene = self._scene()
        comps = list(scene.compositions)
        block = [c for c in comps if holds(sheets, c)]
        if not block:
            return False
        order = moved_order(comps, block, gap)
        if [id(c) for c in order] == [id(c) for c in comps]:
            return False
        return self._sheet_set_step(lambda: place_block(scene, order, block))

    def new_sheet_after(self, after=None):
        """A new sheet — as the «+» tab makes it — right after sheet
        ``after`` (``None``: at the end), opened here; one undo step."""
        from views.sheet_pages import index_of, place_block
        scene = self._scene()
        made: list = []

        def change():
            self._on_comp_add()             # appends it and opens it
            new = scene.compositions[-1]
            made.append(new)
            comps = [c for c in scene.compositions if c is not new]
            k = index_of(comps, after) if after is not None else -1
            at = k + 1 if k >= 0 else len(comps)
            new.folder_id = getattr(after, "folder_id", None) \
                if k >= 0 else None
            place_block(scene, comps[:at] + [new] + comps[at:], [new])
        self._sheet_set_step(change)
        return made[0] if made else None

    def delete_sheet(self, index: int, parent=None) -> bool:
        """Delete sheet *index* after asking; a document keeps at least
        one sheet. If this window showed it, the neighbour takes over."""
        comps = self._scene().compositions
        if not (0 <= index < len(comps)):
            return False
        return self.delete_sheets([comps[index]], parent)

    def delete_sheets(self, sheets, parent=None) -> bool:
        """Delete ``sheets`` after asking once — one undo step; a document
        keeps at least one sheet. If this window showed one of them, the
        sheet after it (or before) takes over."""
        from views.sheet_pages import holds, index_of
        scene = self._scene()
        comps = scene.compositions
        victims = [c for c in comps if holds(sheets, c)]
        if not victims:
            return False
        if len(victims) >= len(comps):
            QMessageBox.information(
                parent or self, tr("Delete sheet"),
                tr("A document keeps at least one sheet."))
            return False
        question = (tr("Delete '{name}'?", name=victims[0].name)
                    if len(victims) == 1 else
                    tr("Delete these {n} sheets?", n=len(victims)))
        if QMessageBox.question(parent or self, tr("Delete sheet"),
                                question) != QMessageBox.Yes:
            return False
        gone = {id(c) for c in victims}

        def change():
            if id(self.comp) in gone:
                at = index_of(comps, self.comp)
                rest = ([c for c in comps[at:] if id(c) not in gone]
                        + [c for c in reversed(comps[:at])
                           if id(c) not in gone])
                self.comp = rest[0]
            comps[:] = [c for c in comps if id(c) not in gone]
        return self._sheet_set_step(change)

    def move_sheet(self, index: int, to: int) -> None:
        """Sheet ``index`` to place ``to`` — a tab dragged along the strip
        or a page in the Sheets panel (Marco, 19-11) — as one undo step.
        The sheet open here stays open."""
        comps = self._scene().compositions
        if not (0 <= index < len(comps)) or index == to:
            return
        from views.sheet_pages import SheetOrderCommand
        self.history.execute(SheetOrderCommand(
            self._scene(), comps[index], to, after=self._after_sheet_order))

    def _after_sheet_order(self, old: int, new: int) -> None:
        """A sheet went from ``old`` to ``new`` (or back, on undo)."""
        scene = self._scene()
        # The move bumped the version itself: ours, not a model change —
        # taken for one it made every frame stale and re-rendered them.
        own = self.__dict__.setdefault("_sheet_versions", set())
        own.add(scene.version)
        self._sheet_version = scene.version
        # The sheets in between changed number ({hoja}): their pictures.
        comps = scene.compositions
        for i in range(min(old, new), max(old, new) + 1):
            if 0 <= i < len(comps):
                self._touch_sheet_page(comps[i])
        self._reload_comp_combo()

    def _touch_sheet_page(self, comp) -> None:
        panel = getattr(self, "views_panel", None)
        sheets = getattr(panel, "sheets", None)
        if sheets is not None and comp is not None:
            sheets.touch_picture(comp)

    def _touch_frame_sheet(self, frame) -> None:
        """The sheet holding ``frame`` changed its picture (a render of it
        landed) — that sheet, not merely the open one; a frame of no sheet
        (a scene's or a page's own small render) touches nothing."""
        if any(f is frame for f in getattr(self.comp, "frames", ()) or ()):
            self._touch_sheet_page(self.comp)
            return
        for comp in getattr(self._scene(), "compositions", None) or ():
            if any(f is frame for f in comp.frames):
                self._touch_sheet_page(comp)
                return

    #: The dpi of a frame's small render for its page's picture: a page
    #: in the Sheets tab is ~300 px wide on a 420 mm sheet (18 dpi); 50
    #: leaves room for a wide panel and a sharp screen.
    THUMB_RENDER_DPI = 50

    def _thumb_store(self):
        """The pages' small renders (:class:`views.sheet_pages.ThumbRenders`)."""
        store = self.__dict__.get("_thumb_renders")
        if store is None:
            from views.sheet_pages import ThumbRenders
            store = self.__dict__["_thumb_renders"] = ThumbRenders()
        return store

    def thumbnail_missing(self, comp):
        """The first frame of ``comp`` whose page picture still has nothing
        to show — no render or drawing of its own in this window and no
        small render either (or an old one: the model changed since) — or
        ``None``. A frame whose scene is missing shows that already."""
        store = self._thumb_store()
        for f in comp.frames:
            if not isinstance(f, MarcoVista):
                continue
            key = id(f)
            if key in self.render_cache:
                continue                # even an old one: the canvas shows it
            if f.style == "vectorial" and self.hlr_cache.get(key) is not None:
                continue
            if store.fresh(f):
                continue
            if self.missing_scene(f) is not None:
                continue
            return f
        return None

    def thumbnail_render(self, frame):
        """A small render of ``frame`` for its page's picture alone, kept
        apart from the frame's own render (the canvas and the export never
        see it). A vector frame renders as technical lines: its exact
        hidden-line pass costs seconds. Returns the picture (``None``:
        it would not render — not tried again until the model changes)."""
        import copy
        tmp = copy.copy(frame)
        if tmp.style == "vectorial":
            tmp.style = "lineas"
        tmp.hybrid = False                  # the lines' pass costs seconds
        self.__dict__["_render_dpi"] = self.THUMB_RENDER_DPI
        image = annots = None
        try:
            image = self.render_frame(tmp)
        except Exception:                            # noqa: BLE001
            image = None
        finally:
            self.__dict__["_render_dpi"] = None
            annots = self.annot_cache.pop(id(tmp), None)
            for cache in (self.render_cache, self.hlr_cache):
                cache.pop(id(tmp), None)
            self._stale.discard(id(tmp))
        if image is not None and image.isNull():
            image = None
        self._thumb_store().put(frame, image, annots)
        return image

    def _forget_thumbnail_renders(self) -> None:
        """The model changed: every small render is old (kept on show until
        its new one lands)."""
        self._thumb_store().forget()
        panel = getattr(getattr(self, "views_panel", None), "sheets", None)
        if panel is not None and panel.pictures is not None:
            panel.pictures.kick_later()

    def sheet_thumbnail(self, comp, w_px: int, h_px: int):
        """``comp`` as a ``w_px``×``h_px`` picture, painted from what this
        window already holds — the frames' cached renders and drawings, as
        the export prints them, and the small renders made for the pages
        (:meth:`thumbnail_render`) where a frame has none. Never a render
        of its own: the Sheets tab calls this for every sheet."""
        from views.sheet_pages import paint_thumbnail
        small = self._thumb_store()
        try:
            return paint_thumbnail(
                lambda painter, c: self._paint_sheet(painter, c,
                                                     small=small),
                comp, w_px, h_px)
        finally:
            # _paint_sheet points the sheet fields ({hoja}, {lamina}…) at
            # the sheet it paints; the canvas reads them for the open one.
            self._set_field_context(self.comp)

    def sheet_tab_menu(self, index: int, global_pos, parent) -> None:
        """The right-click menu of a sheet tab (either window's strip)."""
        from PySide6.QtWidgets import QInputDialog, QMenu
        comps = self._scene().compositions
        if not (0 <= index < len(comps)):
            return
        sheet = comps[index]
        menu = QMenu(parent)
        rename = menu.addAction(tr("Rename sheet…"))
        dup = menu.addAction(tr("Duplicate sheet"))
        delete = menu.addAction(tr("Delete sheet"))
        menu.addSeparator()
        new = menu.addAction(tr("New sheet"))
        chosen = menu.exec(global_pos)
        if chosen is rename:
            name, ok = _prompts.get_text(parent, tr("Rename sheet…"),
                                            tr("Sheet name:"), text=sheet.name)
            if ok:
                self.rename_sheet(index, name)
        elif chosen is dup:
            self.duplicate_sheet(index, show=self.isVisible())
        elif chosen is delete:
            self.delete_sheet(index, parent)
        elif chosen is new:
            self._on_comp_add()

    # ---- canvas --------------------------------------------------------------
    def _rebuild_canvas(self) -> None:
        self._updating = True
        self._evict_dead_frames()   # id(frame) keys outlive their frames
        # The selection lives on the items, and the items die with the
        # canvas: every rebuild — the auto-render pass after a scale or size
        # edit, a page change, a title-block field — dropped it, so each
        # property change in the panel meant clicking the frame again for
        # the next one (Marco, 2026-09-05). Remember the selected MODELS and
        # pick their new items up below; a caller's _pending_sel still wins.
        keep = [it.model for it in self.canvas.selectedItems()
                if isinstance(it, _SheetItem)]
        # canvas.clear() below deletes EVERY item — including the snap
        # marker and rubber-band preview the canvas view may be holding
        # mid-placement (undo between the two clicks is routine). Drop the
        # placement first or the next mouse move touches dead C++ objects.
        if hasattr(self, "_view"):
            self._view.forget_scene_items()
        # Likewise the frame whose view is being edited in place: its item
        # dies with the canvas, and ending the edit afterwards (the next
        # double-click does) would touch a deleted C++ object.
        self._view_edit = None
        self._view_drag = None
        # …and the in-place text editor, for the same reason: its item dies
        # with the canvas, and end_inline_edit on the dead wrapper raised
        # «Internal C++ object (InlineTextEditor) already deleted» at the
        # next double-click on a text (Marco's log, 2026-09-07).
        self._inline_editor = None
        self._reproject_anchored_cotas()
        self._set_field_context(self.comp)
        self.canvas.clear()
        pw, ph = self.comp.page_size_mm()
        self.canvas.setSceneRect(-20, -20, pw + 40, ph + 40)
        if hasattr(self, "_view"):
            self._view.update_pan_range()            # the paper may have changed
            # The view repaints only what the scene marks dirty, and the
            # items cleared above may lie outside the new, smaller sheet:
            # going from A3 to A4 left the right half of the A3 sheet
            # painted until a scroll or a resize (#1741). Repaint it all.
            self._view.viewport().update()
        shadow =self.canvas.addRect(2.0, 2.0, pw, ph, QPen(Qt.NoPen),
                                     QBrush(QColor(0, 0, 0, 70)))
        shadow.setZValue(-100003)
        page = self.canvas.addRect(0, 0, pw, ph,
                                   QPen(QColor(120, 128, 136), 0.3),
                                   QBrush(QColor(255, 255, 255)))
        page.setZValue(-100002)
        self._add_guide_items()
        m = self.comp.margin_mm
        margin = self.canvas.addRect(m, m, pw - 2 * m, ph - 2 * m,
                                     QPen(QColor(190, 196, 202), 0.2,
                                          Qt.DashLine))
        margin.setZValue(-100001)
        if getattr(self.comp, "border", False):
            border_item = _SheetBorderCanvasItem(self.comp)
            border_item.setZValue(1e6)            # above every item…
            border_item.setAcceptedMouseButtons(Qt.NoButton)   # …but inert
            border_item.setAcceptHoverEvents(False)
            self.canvas.addItem(border_item)

        for f in self.comp.frames:
            self.canvas.addItem(FrameItem(self, f))
        for t in self.comp.texts:
            self.canvas.addItem(TextItem(self, t))
        for i in self.comp.images:
            self.canvas.addItem(ImageItem(self, i))
        for sb in self.comp.scalebars:
            self.canvas.addItem(ScaleBarItem(self, sb))
        for n in self.comp.nortes:
            self.canvas.addItem(NorteItem(self, n))
        for le in self.comp.leyendas:
            self.canvas.addItem(LeyendaItem(self, le))
        for ix in getattr(self.comp, "indices", []) or []:
            self.canvas.addItem(IndiceCanvasItem(self, ix))
        for tb in getattr(self.comp, "bim_tables", []) or []:
            self.canvas.addItem(BimTableCanvasItem(self, tb))
        for fo in self.comp.shapes:
            self.canvas.addItem(FormaCanvasItem(self, fo))
        for ct in self.comp.cotas:
            self.canvas.addItem(CotaCanvasItem(self, ct))
        for ca in getattr(self.comp, "cotas_ang", []) or []:
            self.canvas.addItem(CotaAngularCanvasItem(self, ca))
        for cr in getattr(self.comp, "cotas_rad", []) or []:
            self.canvas.addItem(CotaRadialCanvasItem(self, cr))
        for et in getattr(self.comp, "etiquetas", []) or []:
            self.canvas.addItem(EtiquetaCanvasItem(self, et))
        for pf in getattr(self.comp, "perfiles", []) or []:
            self.canvas.addItem(PerfilItem(self, pf))
        for nv in getattr(self.comp, "niveles", []) or []:
            self.canvas.addItem(NivelCanvasItem(self, nv))
        for ll in getattr(self.comp, "llamadas", []) or []:
            self.canvas.addItem(LlamadaCanvasItem(self, ll))
        if self.comp.cajetin is not None:
            self.canvas.addItem(CajetinItem(self, self.comp.cajetin))
        # Hidden from the Items list's eye: not drawn, not picked (#93).
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and getattr(it.model, "hidden",
                                                      False):
                it.setVisible(False)
        if keep:
            for it in self.canvas.items():
                if isinstance(it, _SheetItem) and any(it.model is m for m in keep):
                    it.force_select()

        self._sync_paper_panel()
        if hasattr(self, "border_check"):
            self._sync_border_panel()
        if hasattr(self, "plan_sets"):
            self.plan_sets.set_sheet(self.comp)
        self._refresh_items_list()
        self._sync_item_caches()      # fresh items, current zoom
        self._updating = False
        self.on_selection_changed()

    def _selected_item(self) -> Optional[_SheetItem]:
        """The selected item the panel speaks for: the one it already
        shows while that one stays selected, else the first. Qt hands
        ``selectedItems()`` back in no set order — with several cotas
        selected the panel was filled from one and the edit landed on
        another, which took ALL the first one's values (its offset, its
        axis) and jumped (Marco, 24-09: «algunas cotas cambian de
        ubicación»)."""
        shown = getattr(self, "_panel_model", None)
        first = None
        for it in self.canvas.selectedItems():
            if isinstance(it, _SheetItem):
                if it.model is shown:
                    return it
                if first is None:
                    first = it
        return first

    def on_selection_changed(self) -> None:
        if self._updating:
            return
        item = self._selected_item()
        # Jump to the properties tab only when a DIFFERENT item got
        # selected. Every rebuild restores the selection and lands here,
        # so a sheet edit from the Layout tab (the page's corner radius,
        # one spinbox click at a time) used to throw the panel over to the
        # properties of whatever was selected (Marco, 2026-09-14).
        model = item.model if item is not None else None
        fresh = model is not getattr(self, "_panel_model", None)
        self._panel_model = model
        self._updating = True
        try:
            if isinstance(item, FrameItem):
                self._reload_view_sources()
                self._reload_scale_options()
                self._reload_style_options()
                f: MarcoVista = item.model
                idx = self.view_combo.findData(f.view_key)
                self.view_combo.setCurrentIndex(max(idx, 0))
                self._show_scale(f.scale_n)
                self.persp_check.setChecked(
                    bool(getattr(f, "perspective", False)))
                self.fov_spin.setValue(
                    float(getattr(f, "cam_fov", None) or 45.0))
                sh = getattr(f, "shadows", None)
                sidx2 = self.shadow_combo.findData(
                    "model" if sh is None else ("on" if sh else "off"))
                self.shadow_combo.setCurrentIndex(max(sidx2, 0))
                self.sun_hour_spin.setValue(
                    float(getattr(f, "sun_hour", None) or 0.0))
                self._sync_perspective_widgets(f)
                self.rot_spin.setValue(
                    float(getattr(f, "rot_deg", 0.0) or 0.0))
                self.fw_spin.setValue(f.w_mm)
                self.fh_spin.setValue(f.h_mm)
                skey = {"tecnico": "style:Hidden line",
                        "lineas": "style:Wireframe"}.get(f.style, f.style)
                sidx = self.style_combo.findData(skey)
                self.style_combo.setCurrentIndex(max(sidx, 0))
                self.paper_bg_check.setChecked(
                    bool(getattr(f, "paper_bg", False)))
                self.hybrid_check.setChecked(
                    bool(getattr(f, "hybrid", False)))
                self.title_check.setChecked(f.show_title)
                tidx = self.title_style_combo.findData(
                    getattr(f, "title_style", "layout") or "layout")
                self.title_style_combo.setCurrentIndex(max(tidx, 0))
                self.title_text_edit.setText(getattr(f, "title_text", "") or "")
                self._show_title_source(f)
                self.title_sub_edit.setText(
                    getattr(f, "title_subtitle", "") or "")
                self.title_number_edit.setText(
                    getattr(f, "title_number", "") or "")
                self.title_sheet_edit.setText(
                    getattr(f, "title_sheet", "") or "")
                self.title_scale_check.setChecked(
                    bool(getattr(f, "title_scale", True)))
                aidx = self.title_align_combo.findData(
                    getattr(f, "title_align", "left") or "left")
                self.title_align_combo.setCurrentIndex(max(aidx, 0))
                pidx = self.title_pos_combo.findData(
                    getattr(f, "title_pos", "below") or "below")
                self.title_pos_combo.setCurrentIndex(max(pidx, 0))
                self.title_mm_spin.setValue(
                    float(getattr(f, "title_mm", 4.0) or 4.0))
                self._sync_title_widgets(f)
                self.annot_check.setChecked(getattr(f, "annotations", False))
                self.annot_mm_spin.setValue(
                    float(getattr(f, "annot_text_mm", 2.8) or 2.8))
                self.secmark_check.setChecked(
                    bool(getattr(f, "section_marks", False)))
                self.km_check.setChecked(bool(getattr(f, "km_marks", False)))
                self.km_step_spin.setValue(
                    float(getattr(f, "km_step_m", 0.0) or 0.0))
                self.frame_border_check.setChecked(
                    bool(getattr(f, "border", False)))
                self.frame_border_mm.setValue(
                    float(getattr(f, "border_mm", 0.3) or 0.3))
                self.frame_border_btn.setStyleSheet(
                    f"background: {getattr(f, 'border_color', '#282e36')};")
                self.pen_cut_spin.setValue(
                    float(getattr(f, "pen_cut_mm", 0.5) or 0.5))
                self.pen_profile_spin.setValue(
                    float(getattr(f, "pen_profile_mm", 0.35) or 0.35))
                self.pen_edge_spin.setValue(
                    float(getattr(f, "pen_edge_mm", 0.18) or 0.18))
                self.pen_hatch_spin.setValue(
                    float(getattr(f, "pen_hatch_mm", 0.0) or 0.0))
                self.profiles_check.setChecked(
                    bool(getattr(f, "profiles", True)))
                self.hidden_check.setChecked(
                    bool(getattr(f, "hidden_lines", False)))
                self.layer_colours_check.setChecked(
                    bool(getattr(f, "layer_colours", False)))
                fidx = self.cut_fill_combo.findData(
                    getattr(f, "cut_fill", "solid") or "solid")
                self.cut_fill_combo.setCurrentIndex(max(fidx, 0))
                self.cut_fill_btn.setStyleSheet(
                    f"background: "
                    f"{getattr(f, 'cut_fill_color', '') or '#595e69'};")
                self.cut_fill_layers_check.setChecked(
                    bool(getattr(f, "cut_fill_by_layer", False)))
                self.cut_hatch_spin.setValue(
                    float(getattr(f, "cut_hatch_mm", 1.5) or 1.5))
                self._sync_vector_widgets(f)
                self.grid_spin.setValue(f.grid_m)
                self.props.setCurrentIndex(1)
            elif isinstance(item, TextItem):
                t: TextoItem = item.model
                if self.text_edit.toPlainText() != t.text:
                    self.text_edit.setPlainText(t.text)
                self.text_size.setValue(t.size_pt)
                self.text_bold.setChecked(t.bold)
                self.text_italic.setChecked(t.italic)
                self.text_underline.setChecked(
                    bool(getattr(t, "underline", False)))
                from PySide6.QtGui import QFont as _QF
                self.text_family.setCurrentFont(_QF(t.family))
                aidx = self.text_align.findData(t.align)
                self.text_align.setCurrentIndex(max(aidx, 0))
                self.text_color_btn.setStyleSheet(
                    f"background: {t.color};")
                bg = getattr(t, "bg_color", "") or ""
                self.text_bg_check.setChecked(bool(bg))
                self.text_bg_btn.setStyleSheet(
                    f"background: {bg};" if bg else "")
                self.text_bg_opacity.setValue(
                    100.0 * float(getattr(t, "bg_opacity", 1.0)))
                self.props.setCurrentIndex(2)
            elif isinstance(item, ImageItem):
                m = item.model
                self.img_label.setText(m.path or "—")
                self.img_restore.setEnabled(
                    bool(self.picture_proportion_targets(item)))
                self.img_opacity.setValue(
                    100.0 * float(getattr(m, "opacity", 1.0)))
                sidx = self.img_shape.findData(getattr(m, "shape", "rect")
                                               or "rect")
                self.img_shape.setCurrentIndex(max(sidx, 0))
                self.img_radius.setValue(
                    float(getattr(m, "radius_mm", 4.0) or 4.0))
                self.img_radius.setEnabled(
                    getattr(m, "shape", "rect") == "rounded")
                self.img_feather.setValue(
                    float(getattr(m, "feather_mm", 0.0) or 0.0))
                fidx = self.img_fit.findData(getattr(m, "fit", "stretch")
                                             or "stretch")
                self.img_fit.setCurrentIndex(max(fidx, 0))
                self.img_border.setChecked(bool(getattr(m, "border", False)))
                self.img_border_mm.setValue(
                    float(getattr(m, "border_mm", 0.3) or 0.3))
                self.img_border_btn.setStyleSheet(
                    f"background: {getattr(m, 'border_color', '#282e36')};")
                self.props.setCurrentIndex(3)
            elif isinstance(item, CajetinItem):
                c = item.model
                self.caj_table.blockSignals(True)
                self.caj_table.setRowCount(len(c.campos))
                for i, (label, value) in enumerate(c.campos):
                    self.caj_table.setItem(
                        i, 0, QTableWidgetItem(str(label)))
                    self.caj_table.setItem(
                        i, 1, QTableWidgetItem(str(value)))
                self.caj_table.blockSignals(False)
                self.caj_w.setValue(c.w_mm)
                self.caj_h.setValue(c.h_mm)
                self.caj_columns.setValue(c.columns)
                self.caj_border.setValue(c.border_mm)
                self.caj_line.setValue(c.line_mm)
                self.caj_label_mm.setValue(
                    float(getattr(c, "label_mm", 0.0) or 0.0))
                self.caj_layout.setCurrentIndex(max(0, self.caj_layout.findData(
                    getattr(c, "layout", "grid") or "grid")))
                self.caj_corner.setCurrentIndex(max(0, self.caj_corner.findData(
                    getattr(c, "corner", "square") or "square")))
                self.caj_radius.setValue(
                    float(getattr(c, "radius_mm", 3.0) or 3.0))
                self.caj_double.setChecked(
                    bool(getattr(c, "double_border", False)))
                fill = getattr(c, "fill_color", "") or ""
                self.caj_fill_check.setChecked(bool(fill))
                self.caj_fill_btn.setStyleSheet(
                    f"background: {fill};" if fill else "")
                for attr, btn in self.caj_color_btns.items():
                    btn.setStyleSheet(
                        f"background: {getattr(c, attr, '') or '#1e242c'};")
                self._reload_cajetin_designs()
                key = c.design_key() if hasattr(c, "design_key") else ""
                self.caj_design.setCurrentIndex(
                    max(0, self.caj_design.findData(key)) if key else 0)
                self.props.setCurrentIndex(4)
            elif isinstance(item, ScaleBarItem):
                self.sb_scale.setCurrentText(f"1:{item.model.scale_n:g}")
                self.sb_segments.setValue(item.model.segments)
                self._sync_bg_rows("sb", item.model)
                self.props.setCurrentIndex(5)
            elif isinstance(item, NorteItem):
                self.norte_size.setValue(item.model.size_mm)
                self.norte_angle.setValue(item.model.angle_deg)
                self._sync_bg_rows("norte", item.model)
                self.props.setCurrentIndex(6)
            elif isinstance(item, LeyendaItem):
                self.ley_title.setText(item.model.title)
                self._sync_bg_rows("ley", item.model)
                self._ley_reload(item.model)
                self.props.setCurrentIndex(7)
            elif isinstance(item, IndiceCanvasItem):
                ix = item.model
                self.ix_title.setText(ix.title)
                self.ix_show_title.setChecked(bool(ix.show_title))
                self.ix_size.setValue(float(ix.size_pt))
                self.ix_leader.setCurrentIndex(
                    max(0, self.ix_leader.findData(ix.leader)))
                self.ix_numbers.setChecked(bool(ix.show_numbers))
                self.ix_layout.setCurrentIndex(
                    max(0, self.ix_layout.findData(ix.layout)))
                self.ix_self.setChecked(bool(ix.include_self))
                self.ix_border.setChecked(bool(ix.border))
                self.ix_per_page.setValue(int(ix.per_page))
                self.ix_page.setValue(int(ix.page))
                self.ix_back.setChecked(bool(ix.pdf_back_link))
                self.ix_back_corner.setCurrentIndex(
                    max(0, self.ix_back_corner.findData(ix.pdf_back_corner)))
                self.ix_back_size.setValue(float(ix.pdf_back_size_mm))
                self._sync_indice_info(item)
                self.props.setCurrentIndex(16)
            elif isinstance(item, BimTableCanvasItem):
                self._sync_bim_table_panel(item)
                self.props.setCurrentIndex(17)
            elif isinstance(item, FormaCanvasItem):
                fm = item.model
                fillable = fm.kind in ("rect", "elipse", "poligono")
                ground = fm.kind == "terreno"
                self.forma_stroke.setValue(fm.stroke_mm)
                self.forma_fill.setChecked(fm.fill)
                self.forma_invert.setChecked(fm.invert)
                self.forma_radius.setValue(fm.radius_mm)
                self.forma_sides.setValue(fm.sides)
                self.forma_color_btn.setStyleSheet(
                    f"background: {fm.color};")
                self.forma_fill_btn.setStyleSheet(
                    f"background: {fm.fill_color};")
                self.forma_invert.setVisible(
                    fm.kind in ("linea", "flecha", "terreno"))
                self.forma_fill.setVisible(fillable)
                self._forma_row_visible(self.forma_radius,
                                        fm.kind == "rect")
                self._forma_row_visible(self.forma_sides,
                                        fm.kind == "poligono")
                gi = self.forma_ground.findData(fm.ground or "ticks")
                self.forma_ground.setCurrentIndex(max(0, gi))
                self.forma_tick.setValue(fm.tick_mm)
                self.forma_tick_step.setValue(fm.tick_step_mm)
                self.forma_band.setValue(fm.band_mm)
                self._forma_row_visible(self.forma_ground, ground)
                self._forma_row_visible(self.forma_tick,
                                        ground and fm.ground == "ticks")
                self._forma_row_visible(self.forma_tick_step,
                                        ground and fm.ground != "band")
                self._forma_row_visible(self.forma_band,
                                        ground and fm.ground != "ticks")
                # the fill colour is the band's colour
                self._forma_row_visible(
                    self.forma_fill_btn,
                    fillable or (ground and fm.ground == "band"))
                self.props.setCurrentIndex(8)
            elif isinstance(item, CotaCanvasItem):
                self.cota_scale.setCurrentText(f"1:{item.model.scale_n:g}")
                self.cota_text.setText(item.model.text)
                self.cota_sep.setValue(item.model.sep_mm)
                self.cota_text_mm.setValue(item.model.text_mm)
                self.cota_decimals.setValue(item.model.decimals)
                self.cota_units.setCurrentText(
                    getattr(item.model, "units", "m") or "m")
                self.cota_show_unit.setChecked(
                    bool(getattr(item.model, "show_unit", True)))
                eidx = self.cota_ends.findData(item.model.ends)
                self.cota_ends.setCurrentIndex(max(eidx, 0))
                self.cota_stroke.setValue(item.model.stroke_mm)
                self.cota_color_btn.setStyleSheet(
                    f"background: {item.model.color};")
                pidx = self.cota_text_pos.findData(
                    getattr(item.model, "text_pos", "above") or "above")
                self.cota_text_pos.setCurrentIndex(max(pidx, 0))
                self.cota_offset.setValue(item.model.offset_mm)
                self.cota_text_flip.setChecked(
                    bool(getattr(item.model, "text_flip", False)))
                self.cota_text_flip.setEnabled(
                    (getattr(item.model, "text_align", "aligned")
                     or "aligned") != "horizontal")
                xidx = self.cota_axis.findData(
                    getattr(item.model, "axis", "") or "")
                self.cota_axis.setCurrentIndex(max(xidx, 0))
                lidx = self.cota_text_along.findData(
                    getattr(item.model, "text_along", "middle") or "middle")
                self.cota_text_along.setCurrentIndex(max(lidx, 0))
                self.cota_text_reset.setEnabled(
                    not cota_label_is_automatic(item.model))
                aidx = self.cota_text_align.findData(
                    getattr(item.model, "text_align", "aligned") or "aligned")
                self.cota_text_align.setCurrentIndex(max(aidx, 0))
                tcol = getattr(item.model, "text_color", "") or ""
                self.cota_text_same.setChecked(not tcol)
                self.cota_text_color_btn.setStyleSheet(
                    f"background: {tcol or item.model.color};")
                tbg = getattr(item.model, "text_bg", "") or ""
                self.cota_bg_check.setChecked(bool(tbg))
                self.cota_bg_btn.setStyleSheet(
                    f"background: {tbg};" if tbg else "")
                self.cota_bg_opacity.setValue(100.0 * float(
                    getattr(item.model, "text_bg_opacity", 1.0)))
                self.props.setCurrentIndex(9)
            elif isinstance(item, EtiquetaCanvasItem):
                m = item.model
                if self.et_text.toPlainText() != m.text:
                    self.et_text.setPlainText(m.text)
                self.et_size.setValue(m.size_pt)
                self.et_bold.setChecked(m.bold)
                self.et_italic.setChecked(bool(getattr(m, "italic", False)))
                self.et_underline.setChecked(
                    bool(getattr(m, "underline", False)))
                self.et_arrow.setChecked(m.arrow)
                self.et_dot.setChecked(bool(getattr(m, "dot", True)))
                self.et_stroke.setValue(m.stroke_mm)
                self.et_color_btn.setStyleSheet(f"QAbstractButton {{ background: {m.color}; }}")
                self.et_bg_check.setChecked(bool(m.bg_color))
                self.et_bg_btn.setStyleSheet(
                    f"background: {m.bg_color};" if m.bg_color else "")
                self.et_bg_opacity.setValue(100.0 * float(m.bg_opacity))
                self.props.setCurrentIndex(11)
            elif isinstance(item, LlamadaCanvasItem):
                m = item.model
                if self.ll_number.text() != m.number:
                    self.ll_number.setText(m.number)
                if self.ll_sheet.text() != m.sheet:
                    self.ll_sheet.setText(m.sheet)
                sidx = self.ll_shape.findData(m.shape or "rect")
                self.ll_shape.setCurrentIndex(max(sidx, 0))
                self.ll_size.setValue(float(m.size_mm))
                self.ll_stroke.setValue(float(m.stroke_mm))
                self.ll_color_btn.setStyleSheet(f"QAbstractButton {{ background: {m.color}; }}")
                self.ll_follow.setChecked(bool(m.follow))
                self.ll_follow.setEnabled(bool(m.frame_uid))
                self.props.setCurrentIndex(14)
            elif isinstance(item, NivelCanvasItem):
                m = item.model
                if self.nv_text.text() != m.text:
                    self.nv_text.setText(m.text)
                sidx = self.nv_symbol.findData(m.symbol or "triangle")
                self.nv_symbol.setCurrentIndex(max(sidx, 0))
                self.nv_state.setText(
                    tr("Anchored to the model: reads its height")
                    if m.anchored else tr("Free mark: type the level"))
                self.nv_z.setEnabled(not m.anchored)
                units = getattr(m, "units", "m") or "m"
                if self.nv_units.currentText() != units:
                    self.nv_units.setCurrentText(units)
                z_show = (float(m.a_world[2]) if m.anchored and m.a_world
                          else float(m.z_m))
                self._show_nivel_length(self.nv_z, z_show, units)
                self._show_nivel_length(self.nv_datum, float(m.datum_m), units)
                self.nv_decimals.setValue(int(m.decimals))
                self.nv_size.setValue(float(m.size_mm))
                self.nv_line.setValue(float(m.line_mm))
                self.nv_mirror.setChecked(bool(m.mirror))
                self.nv_stroke.setValue(float(m.stroke_mm))
                self.nv_color_btn.setStyleSheet(f"QAbstractButton {{ background: {m.color}; }}")
                self.props.setCurrentIndex(13)
            elif isinstance(item, PerfilItem):
                m = item.model
                self._reload_perfil_paths()
                self.pf_path.setCurrentIndex(
                    max(0, self.pf_path.findData(int(m.path_index))))
                self.pf_scale.setCurrentText(
                    tr("Fit to width") if not m.scale_n else f"1:{m.scale_n:g}")
                self.pf_exag.setValue(float(m.exag))
                self.pf_grid.setChecked(bool(m.grid))
                self.pf_grid_h.setValue(float(m.grid_h_m))
                self.pf_grid_v.setValue(float(m.grid_v_m))
                self.pf_fill.setChecked(bool(m.fill))
                if self.pf_title.text() != m.title:
                    self.pf_title.setText(m.title)
                self.pf_text.setValue(float(m.text_mm))
                self.pf_w.setValue(float(m.w_mm))
                self.pf_h.setValue(float(m.h_mm))
                self.props.setCurrentIndex(12)
            elif isinstance(item, CotaRadialCanvasItem):
                m = item.model
                kidx = self.crad_kind.findData(m.kind)
                self.crad_kind.setCurrentIndex(max(kidx, 0))
                self.crad_text.setText(m.text)
                self.crad_radius.setValue(m.radius_mm)
                self.crad_angle.setValue(m.angle_deg)
                pidx = self.crad_place.findData(
                    getattr(m, "placement", "auto") or "auto")
                self.crad_place.setCurrentIndex(max(pidx, 0))
                self.crad_centre.setChecked(bool(m.centre_mark))
                self.crad_text_mm.setValue(m.text_mm)
                self.crad_decimals.setValue(m.decimals)
                self.crad_units.setCurrentText(
                    getattr(m, "units", "m") or "m")
                self.crad_show_unit.setChecked(
                    bool(getattr(m, "show_unit", True)))
                eidx = self.crad_ends.findData(m.ends)
                self.crad_ends.setCurrentIndex(max(eidx, 0))
                self.crad_stroke.setValue(m.stroke_mm)
                self.crad_color_btn.setStyleSheet(f"QAbstractButton {{ background: {m.color}; }}")
                self.props.setCurrentIndex(15)
            elif isinstance(item, CotaAngularCanvasItem):
                m = item.model
                self.cang_text.setText(m.text)
                self.cang_radius.setValue(m.radius_mm)
                self.cang_text_mm.setValue(m.text_mm)
                self.cang_decimals.setValue(m.decimals)
                eidx = self.cang_ends.findData(m.ends)
                self.cang_ends.setCurrentIndex(max(eidx, 0))
                self.cang_stroke.setValue(m.stroke_mm)
                self.cang_color_btn.setStyleSheet(f"QAbstractButton {{ background: {m.color}; }}")
                self.cang_text_color_btn.setStyleSheet(
                    f"background: {m.text_color or m.color};")
                abg = getattr(m, "text_bg", "") or ""
                self.cang_bg_check.setChecked(bool(abg))
                self.cang_bg_btn.setStyleSheet(
                    f"background: {abg};" if abg else "")
                self.cang_bg_opacity.setValue(
                    100.0 * float(getattr(m, "text_bg_opacity", 1.0)))
                self.props.setCurrentIndex(10)
            else:
                self.props.setCurrentIndex(0)
            if (item is not None and fresh and hasattr(self, "_tabs")
                    and not getattr(self, "_picking_from_list", False)):
                # A pick on the sheet jumps to the properties; one made in
                # the Items list stays there, or a double-click to rename
                # would never reach its second click (#93).
                self._show_page("props")          # jump to properties
            self._sync_items_list(item)
        finally:
            self._updating = False

    # ---- snapping ------------------------------------------------------------
    def snap_targets_x(self, exclude=None) -> list[float]:
        pw, _ = self.comp.page_size_mm()
        m = self.comp.margin_mm
        out = [0.0, m, pw / 2, pw - m, pw] + list(self.comp.guides_v)
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and it is not exclude:
                w, _h = it.size_mm()
                out += [it.pos().x(), it.pos().x() + w]
        return out

    def snap_targets_y(self, exclude=None) -> list[float]:
        _, ph = self.comp.page_size_mm()
        m = self.comp.margin_mm
        out = [0.0, m, ph / 2, ph - m, ph] + list(self.comp.guides_h)
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and it is not exclude:
                _w, h = it.size_mm()
                out += [it.pos().y(), it.pos().y() + h]
        return out

    # ---- item mutations (all through the composer history) -------------------
    def _follow_commands(self, model, after: dict, before: dict) -> list:
        """Texts bound to a moved frame move by the same delta (one undo
        step with the frame): the movable scale label stays put relative
        to its view."""
        if not isinstance(model, MarcoVista) or not model.uid:
            return []
        dx = float(after.get("x_mm", before.get("x_mm", 0.0))) - float(
            before.get("x_mm", after.get("x_mm", 0.0)))
        dy = float(after.get("y_mm", before.get("y_mm", 0.0))) - float(
            before.get("y_mm", after.get("y_mm", 0.0)))
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return []
        bound = list(self.comp.texts) + list(
            getattr(self.comp, "llamadas", []) or [])
        return [EditItemCommand(t, {"x_mm": t.x_mm + dx, "y_mm": t.y_mm + dy})
                for t in bound
                if getattr(t, "frame_uid", "") == model.uid
                and getattr(t, "follow", True)]

    def note_drag_start(self) -> None:
        """Called when any item is pressed: remember where every selected
        item was, so a drag that moved the whole selection (a group) can
        be undone as one step."""
        self._drag_snapshot = {
            id(it.model): (float(it.model.x_mm), float(it.model.y_mm))
            for it in self.canvas.selectedItems() if isinstance(it, _SheetItem)}

    def cancel_drag(self) -> bool:
        """Esc while an item is being dragged or resized: everything the
        drag moved goes back where it was, and the drag ends with no undo
        step (#504, @pacaeiro: the view stayed where Esc caught it). False
        when no drag is in progress."""
        grabber = self.canvas.mouseGrabberItem()
        snap = getattr(self, "_drag_snapshot", None) or {}
        if not isinstance(grabber, _SheetItem) or (
                getattr(grabber, "_press_state", None) is None
                and id(grabber.model) not in snap):
            return False
        items = [it for it in self.canvas.selectedItems()
                 if isinstance(it, _SheetItem)]
        if grabber not in items:
            items.append(grabber)
        for it in items:
            was = (getattr(it, "_press_state", None) if it is grabber
                   else None)
            if was is None:
                xy = snap.get(id(it.model))
                if xy is None:
                    continue
                was = {"x_mm": xy[0], "y_mm": xy[1]}
            it.prepareGeometryChange()
            for key, value in was.items():
                setattr(it.model, key, value)
            it._nudging = True          # no magnetic snap on the way back
            try:
                it.setPos(QPointF(it.model.x_mm, it.model.y_mm))
            finally:
                it._nudging = False
            it.update()
        grabber._press_state = None     # its release must not commit
        grabber._resizing = False
        set_cache = getattr(grabber, "_set_drag_cache", None)
        if set_cache is not None:
            set_cache(False)
        grabber.ungrabMouse()
        self.show_image_resize_hint(False)
        self._drag_snapshot = None
        return True

    def _group_drag_commands(self, model) -> list:
        snap = getattr(self, "_drag_snapshot", None) or {}
        cmds = []
        for it in self.canvas.selectedItems():
            if not isinstance(it, _SheetItem) or it.model is model:
                continue
            was = snap.get(id(it.model))
            if was is None:
                continue
            m = it.model
            if abs(m.x_mm - was[0]) > 1e-9 or abs(m.y_mm - was[1]) > 1e-9:
                cmds.append(EditItemCommand(
                    m, {"x_mm": m.x_mm, "y_mm": m.y_mm},
                    before={"x_mm": was[0], "y_mm": was[1]}))
        return cmds

    def push_geometry_edit(self, model, after: dict, before: dict) -> None:
        """The undo step of a finished drag / resize. The dragged item
        already shows its model, so the canvas is rebuilt only when
        something ELSE must follow: texts bound to a moved frame, cotas
        anchored to it, a group dragged along, or a cota that re-snaps to
        its anchor. Dropping a label or a level used to rebuild every item
        and repaint the whole sheet cold — an 80 ms hitch at every drop on
        a full sheet (Marco, 2026-09-07: «cierto lag cuando arrastro un
        leader»); now it is the undo entry and a dirty mark."""
        extra = self._follow_commands(model, after, before)
        extra += self._group_drag_commands(model)
        self._drag_snapshot = {}
        cmd = (CompoundCommand([EditItemCommand(model, after, before)] + extra)
               if extra else EditItemCommand(model, after, before))
        self.history.execute(cmd, notify=False)
        self._mark_dirty()
        if (extra or isinstance(model, MarcoVista)
                or getattr(model, "anchored", False)):
            # From the event loop, never here: this runs inside the dropped
            # item's mouseReleaseEvent, and _rebuild_canvas clears the
            # canvas — deleting the very item Qt is still delivering the
            # release to (a crash waiting for the right timing).
            QTimer.singleShot(0, lambda: self._rebuild_after_drop(model))

    def _rebuild_after_drop(self, model) -> None:
        from shiboken6 import isValid
        if not isValid(self) or not isValid(self.canvas):
            return                                # the window closed meanwhile
        self._rebuild_canvas()
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and it.model is model:
                it.force_select()

    def add_scale_label(self, frame) -> TextoItem:
        """A movable scale label for *frame*: a bound text block under its
        bottom-right corner, «SCALE {escala}» in the interface's language,
        bold."""
        import uuid
        if not frame.uid:
            frame.uid = uuid.uuid4().hex
        item = TextoItem(x_mm=frame.x_mm + frame.w_mm - 40.0,
                         y_mm=frame.y_mm + frame.h_mm + 1.5, w_mm=40.0,
                         text=tr("SCALE {escala}"), size_pt=10.0, bold=True,
                         align="right", frame_uid=frame.uid, follow=True)
        item.z = self._next_z()
        self._pending_sel = item
        self.history.execute(AddItemCommand(self.comp, item))
        return item

    def _on_add_scale_label(self) -> None:
        it = self._selected_item()
        if isinstance(it, FrameItem):
            self.add_scale_label(it.model)

    def _frame_caches(self) -> tuple:
        return (self.render_cache, self.hlr_cache, self.hlr_kinds,
                self.hlr_fills, self.hlr_styles, self.hlr_fill_styles,
                self.snap_cache, self.edge_snap_cache,
                self.circle_cache, self.annot_cache)

    def _forget_frame(self, frame) -> None:
        """Drop every cache of *frame*: render, lines and their classes,
        fills, snap points, annotations."""
        fid = id(frame)
        for cache in self._frame_caches():
            cache.pop(fid, None)
        self._hybrid_previews().discard(fid)

    def _evict_dead_frames(self) -> None:
        """Forget the caches of frames that are no longer in the document.

        They are keyed on ``id(frame)``, and **CPython hands the same
        address to the next object of that size**: delete a view and add
        another, and the new one came up wearing the dead one's render —
        «pongo una ventana y me muestra ese previo que yo ya no tengo»
        (Rafael, 2026-09-16, 33:40). Deleting never dropped them, and
        neither did cut, nor the undo of an add, nor loading a template;
        sweeping after each rebuild closes all of those at once. Frames on
        the document's OTHER sheets stay: switching sheets must not throw
        away renders that cost seconds to make.
        """
        live = {id(f) for c in (self._scene().compositions or [self.comp])
                for f in c.frames}
        live.update(id(f) for f in self.comp.frames)
        for cache in self._frame_caches():
            for fid in [k for k in cache if k not in live]:
                cache.pop(fid, None)
        self._stale.intersection_update(live)

    def on_item_geometry(self, item: _SheetItem, final: bool = False) -> None:
        if isinstance(item, ImageItem) and final \
                and item is self._selected_item():
            self.img_restore.setEnabled(
                bool(self.picture_proportion_targets(item)))
        if isinstance(item, FrameItem) and final:
            self._on_view_resized(item)
        if isinstance(item, FrameItem) and not self._updating \
                and item is self._selected_item():
            self._updating = True
            self.fw_spin.setValue(item.model.w_mm)
            self.fh_spin.setValue(item.model.h_mm)
            self._updating = False

    def show_image_resize_hint(self, on: bool) -> None:
        """Say what Shift does while an image's corner is dragged, and take
        it back — unless another message has come up since."""
        hint = tr("Keeps the image's proportions. Shift = stretch freely.")
        bar = self.statusBar()
        if on:
            # Timed, so that clearing it brings the standing text back.
            bar.showMessage(hint, 60000)
        elif bar.currentMessage() == hint:
            bar.clearMessage()

    def on_item_moved(self, item: _SheetItem) -> None:
        """A finished move: the picture travels with the frame (paint_frame_mm
        draws it from the frame's millimetres), but everything the frame caches
        in PAGE millimetres -- snap points, circles, vector lines, annotations
        -- was measured from the OLD spot, and Dimension kept catching the
        vertices where the frame used to be. A move changes no size, so there
        is nothing to re-render: the resize's sibling, minus the auto pass."""
        if not isinstance(item, FrameItem):
            return
        frame = item.model
        image = self.render_cache.get(id(frame))
        self._forget_frame(frame)          # every page-mm cache is stale now
        if image is not None:
            self.render_cache[id(frame)] = image   # ... but not the picture
        item.update()

    def _on_view_resized(self, item: FrameItem) -> None:
        """A finished resize must not blank the frame (#80: the user was told to
        Update after every corner drag). Everything the frame caches in PAGE
        millimetres -- snap points, circles, vector lines, annotations -- was
        projected through its OLD size and has to go, or Dimension keeps
        catching the vertices where they used to be. The picture is the one
        exception: it stays, cropped to the new frame by paint_frame_mm, and
        the 400 ms auto timer renders it again off the release; with
        Auto-render off the badge asks for it."""
        frame = item.model
        image = self.render_cache.get(id(frame))
        self._forget_frame(frame)          # every page-mm cache is stale now
        if image is not None:
            self.render_cache[id(frame)] = image   # ... but not the picture
        self._stale.add(id(frame))
        self.refresh_items()               # the stale badge is painted here
        item.update()
        if self._auto_render and self.isVisible():
            self._auto_timer.start()       # 400 ms: off the release, coalesced

    # ---- Sheet templates (QGIS layout templates) ------------------------------
    @staticmethod
    def templates_dir():
        from pathlib import Path
        from PySide6.QtCore import QStandardPaths
        base = (QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
                or str(Path.home() / ".ingetrazo"))
        d = Path(base) / "plantillas"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def template_names(self) -> list:
        return sorted(p.stem for p in self.templates_dir().glob("*.json"))

    def save_template(self, name: str):
        """Write the current sheet (every item, page settings, border) as a
        reusable template; frames keep their view bindings by name."""
        import json
        name = (name or "").strip()
        if not name:
            return None
        safe = "".join(ch if ch not in '/\\:*?"<>|' else "_" for ch in name)
        path = self.templates_dir() / f"{safe}.json"
        d = self.comp.to_dict()
        d["name"] = name
        path.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return path

    def _composition_from_template(self, name: str):
        import json
        import uuid
        path = self.templates_dir() / f"{name}.json"
        if not path.is_file():
            return None
        try:
            comp = Composicion.from_dict(json.loads(
                path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 — a broken template is skipped
            return None
        comp.uid = ""                       # fresh identities per sheet
        for f in comp.frames:
            f.uid = uuid.uuid4().hex
        for ct in comp.cotas:
            ct.anchor_uid, ct.a_world, ct.b_world = "", None, None
        return comp

    def new_sheet_from_template(self, name: str):
        comps = self._scene().compositions
        comp = self._composition_from_template(name)
        if comp is None:
            return None
        comp.name = tr("Sheet {n}", n=len(comps) + 1)
        comps.append(comp)
        self.comp = comp
        self._mark_dirty()
        self._reload_comp_combo()
        self._rebuild_canvas()
        return comp

    @staticmethod
    def default_template_name():
        from PySide6.QtCore import QSettings
        name = str(QSettings().value("composer/default_template", "") or "")
        return name or None

    @staticmethod
    def set_default_template(name) -> None:
        from PySide6.QtCore import QSettings
        QSettings().setValue("composer/default_template", name or "")

    def _on_templates_menu(self) -> None:
        from PySide6.QtWidgets import QInputDialog, QMenu
        from PySide6.QtGui import QCursor
        from core.desktop_open import open_url
        menu = QMenu(self)
        save = menu.addAction(tr("Save this sheet as a template…"))
        names = self.template_names()
        new_menu = menu.addMenu(tr("New sheet from template"))
        new_acts = {new_menu.addAction(n): n for n in names}
        new_menu.setEnabled(bool(names))
        def_menu = menu.addMenu(tr("Default template for new sheets"))
        current = self.default_template_name()
        none_act = def_menu.addAction(tr("(none — an empty sheet)"))
        none_act.setCheckable(True)
        none_act.setChecked(not current)
        def_acts = {}
        for n in names:
            a = def_menu.addAction(n)
            a.setCheckable(True)
            a.setChecked(n == current)
            def_acts[a] = n
        menu.addSeparator()
        folder = menu.addAction(tr("Open the templates folder"))
        chosen = menu.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen is save:
            name, ok = _prompts.get_text(
                self, tr("Save template"), tr("Template name:"),
                text=self.comp.name)
            if ok and name.strip():
                self.save_template(name)
                self.statusBar().showMessage(
                    tr("Template saved: {name}", name=name.strip()), 4000)
        elif chosen in new_acts:
            self.new_sheet_from_template(new_acts[chosen])
        elif chosen is none_act:
            self.set_default_template(None)
        elif chosen in def_acts:
            self.set_default_template(def_acts[chosen])
        elif chosen is folder:
            open_url(self.templates_dir())

    # ---- Arrange: align / distribute / duplicate (QGIS's Align toolbar) -----
    def _sync_item_caches(self) -> None:
        """Keep each item's paint cache in step with the zoom: cached while
        its pixmap stays screen-sized, straight painting when zooming in
        would blow the budget."""
        view = getattr(self, "_view", None)
        if view is None:
            return
        scale = view.transform().m11()
        for it in self.canvas.items():
            if not isinstance(it, _SheetItem):
                continue
            r = it.boundingRect()
            fits = (r.width() * scale) * (r.height() * scale) <= _ITEM_CACHE_MAX_PX
            want = (QGraphicsItem.DeviceCoordinateCache if fits
                    else QGraphicsItem.NoCache)
            if it.cacheMode() != want:
                it.setCacheMode(want)

    def refresh_items(self) -> None:
        """Repaint every sheet item. What a plain ``canvas.update()`` did
        before the items kept paint caches: a cached item has to be told
        that WHAT it draws changed (a field, a stale badge, a sampled
        profile), not just the region it sits in."""
        for it in self.canvas.items():
            if isinstance(it, _SheetItem):
                it.update()
        self.canvas.update()

    def _selected_sheet_items(self) -> list:
        return [it for it in self.canvas.selectedItems()
                if isinstance(it, _SheetItem)
                and not getattr(it.model, "locked", False)]

    @staticmethod
    def _item_box(it) -> tuple:
        m = it.model
        if isinstance(m, CotaItem):
            # What Align / Distribute line up for a cota is its DIMENSION
            # LINE, not the two measured points (#1089): a vertical cota's
            # line sits at ``x_mm + sep_mm`` whatever ``x_mm`` says, so
            # two cotas sharing ``x_mm`` with different ``sep_mm`` looked
            # already aligned while their lines stood millimetres apart.
            # The box is the line's own box (its ends from line_points(),
            # so a negative dx/dy puts it on the side it is drawn on).
            (ax, ay), (bx, by) = m.line_points()
            x0 = float(m.x_mm) + min(ax, bx)
            y0 = float(m.y_mm) + min(ay, by)
            return (x0, y0, abs(bx - ax), abs(by - ay))
        w, h = it.size_mm()
        return (float(m.x_mm), float(m.y_mm), float(w), float(h))

    def nudge_selected(self, dx_mm: float, dy_mm: float) -> bool:
        """Arrow keys move the selection by a fixed step (QGIS's layout:
        1 mm, 10 mm with Shift; Marco, 2026-09-08: «una vez seleccionado
        debería mover con las teclas de desplazamiento, así como lo hace
        QGIS»). One undo step for the whole selection; the items slide in
        place (no canvas rebuild) unless something must follow them — a
        text bound to a moved frame — or a cota leaves its model anchor
        by hand, exactly as a mouse drag would. Returns False with nothing
        movable selected."""
        items = self._selected_sheet_items()
        if not items or (abs(dx_mm) < 1e-9 and abs(dy_mm) < 1e-9):
            return False
        cmds, follow = [], []
        for it in items:
            m = it.model
            before = {"x_mm": float(m.x_mm), "y_mm": float(m.y_mm)}
            after = {"x_mm": before["x_mm"] + dx_mm,
                     "y_mm": before["y_mm"] + dy_mm}
            if getattr(m, "anchored", False) and hasattr(m, "a_world"):
                # moved by hand: off the geometry, like a drag
                before.update(anchor_uid=m.anchor_uid, a_world=m.a_world,
                              b_world=m.b_world)
                after.update(anchor_uid="", a_world=None, b_world=None)
                follow.append(m)
            cmds.append(EditItemCommand(m, after, before))
            follow += self._follow_commands(m, after, before)
        cmd = CompoundCommand(cmds + [c for c in follow
                                      if isinstance(c, EditItemCommand)])
        self.history.execute(cmd, notify=False)
        self._mark_dirty()
        for it in items:                   # arrow keys are a move too: the
            if isinstance(it, FrameItem):  # page-mm caches are just as stale
                self.on_item_moved(it)
        if follow:
            keep = [it.model for it in items]
            self._rebuild_canvas()
            for it in self.canvas.items():
                if isinstance(it, _SheetItem) and any(it.model is k for k in keep):
                    it.force_select()
            return True
        for it in items:
            it._nudging = True
            try:
                it.setPos(it.model.x_mm, it.model.y_mm)
            finally:
                it._nudging = False
            it.update()
        self.on_selection_changed()          # the panel's x/y follow
        return True

    def _apply_moves(self, moves: list) -> None:
        """``moves`` = [(item, new_box_x, new_box_y)] → one undo step,
        rebuilt canvas, selection kept.

        The targets are _item_box() positions. For a cota the box is its
        dimension line (#1089), and a move ACROSS the line — sideways for
        a vertical cota, up/down for a horizontal one — is done by
        changing ``sep_mm``, never by dragging the measured points off
        the geometry they measure: ``x_mm``/``y_mm`` stay put, and an
        anchored cota keeps its anchor (reprojection only rewrites the
        points, never ``sep_mm``, so the alignment survives the rebuild
        this method triggers). A move ALONG the line still slides the
        points, as for any other item."""
        cmds = []
        for it, nx, ny in moves:
            m = it.model
            bx, by, _w, _h = self._item_box(it)
            dx, dy = nx - bx, ny - by
            changes = {}
            if isinstance(m, CotaItem) and m.axis == "v" \
                    and abs(dx) > 1e-9:
                changes["sep_mm"] = float(m.sep_mm) + dx
                dx = 0.0
            elif isinstance(m, CotaItem) and m.axis == "h" \
                    and abs(dy) > 1e-9:
                changes["sep_mm"] = float(m.sep_mm) + dy
                dy = 0.0
            if abs(dx) > 1e-9:
                changes["x_mm"] = float(m.x_mm) + dx
            if abs(dy) > 1e-9:
                changes["y_mm"] = float(m.y_mm) + dy
            if changes:
                cmds.append(EditItemCommand(m, changes))
        if not cmds:
            return
        keep = [it.model for it, _x, _y in moves]
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self._rebuild_canvas()
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and any(it.model is k for k in keep):
                it.force_select()

    def align_selected(self, mode: str) -> None:
        """left | right | top | bottom | hcenter | vcenter, against the
        selection's bounding box (QGIS). A cota counts by its dimension
        line, and lines up by ``sep_mm`` across it (#1089)."""
        items = self._selected_sheet_items()
        if len(items) < 2:
            return
        boxes = {id(it): self._item_box(it) for it in items}
        x0 = min(b[0] for b in boxes.values())
        x1 = max(b[0] + b[2] for b in boxes.values())
        y0 = min(b[1] for b in boxes.values())
        y1 = max(b[1] + b[3] for b in boxes.values())
        moves = []
        for it in items:
            x, y, w, h = boxes[id(it)]
            nx, ny = x, y
            if mode == "left":
                nx = x0
            elif mode == "right":
                nx = x1 - w
            elif mode == "hcenter":
                nx = (x0 + x1) / 2 - w / 2
            elif mode == "top":
                ny = y0
            elif mode == "bottom":
                ny = y1 - h
            elif mode == "vcenter":
                ny = (y0 + y1) / 2 - h / 2
            moves.append((it, nx, ny))
        self._apply_moves(moves)

    def distribute_selected(self, axis: str) -> None:
        """Equal gaps between the selected items along ``x`` or ``y``.
        Cotas take part by their dimension lines, as in align (#1089)."""
        items = self._selected_sheet_items()
        if len(items) < 3:
            return
        k = 0 if axis == "x" else 1
        boxes = {id(it): self._item_box(it) for it in items}
        order = sorted(items, key=lambda it: boxes[id(it)][k])
        first, last = boxes[id(order[0])], boxes[id(order[-1])]
        span = (last[k] + last[k + 2]) - first[k]
        inner = sum(boxes[id(it)][k + 2] for it in order)
        gap = (span - inner) / (len(order) - 1)
        pos = first[k]
        moves = []
        for it in order:
            x, y, w, h = boxes[id(it)]
            if k == 0:
                moves.append((it, pos, y))
            else:
                moves.append((it, x, pos))
            pos += (w if k == 0 else h) + gap
        self._apply_moves(moves)

    def sync_group_selection(self, item) -> None:
        """Selecting one member of a group selects the whole group."""
        if getattr(self, "_syncing_sel", False):
            return
        gid = getattr(item.model, "group_id", "")
        if not gid:
            return
        self._syncing_sel = True
        try:
            for it in self.canvas.items():
                if (isinstance(it, _SheetItem)
                        and getattr(it.model, "group_id", "") == gid
                        and not it.isSelected()):
                    it.force_select()
        finally:
            self._syncing_sel = False

    def _reselect(self, models) -> None:
        keep = list(models)
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and any(it.model is k for k in keep):
                it.force_select()

    def group_selected(self) -> None:
        """Ctrl+G: the selected items become one group (the title block
        stays on its own)."""
        import uuid
        items = [it for it in self.canvas.selectedItems()
                 if isinstance(it, _SheetItem)
                 and not isinstance(it.model, Cajetin)]
        if len(items) < 2:
            self.statusBar().showMessage(
                tr("Select two or more items to group them."), 3000)
            return
        gid = uuid.uuid4().hex
        cmds = [EditItemCommand(it.model, {"group_id": gid}) for it in items]
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self._rebuild_canvas()
        self._reselect([it.model for it in items])
        self.statusBar().showMessage(
            tr("{n} items grouped.", n=len(items)), 3000)

    def ungroup_selected(self) -> None:
        """Ctrl+Shift+G: dissolve every group touched by the selection."""
        gids = {getattr(it.model, "group_id", "")
                for it in self.canvas.selectedItems()
                if isinstance(it, _SheetItem)}
        gids.discard("")
        if not gids:
            return
        members = [m for m in self.comp.all_items()
                   if getattr(m, "group_id", "") in gids]
        cmds = [EditItemCommand(m, {"group_id": ""}) for m in members]
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self._rebuild_canvas()
        self._reselect(members)
        self.statusBar().showMessage(tr("Ungrouped."), 3000)

    def lock_selected(self) -> None:
        """Ctrl+L: lock the selection; if every selected item is already
        locked, unlock them instead."""
        items = [it for it in self.canvas.selectedItems()
                 if isinstance(it, _SheetItem)]
        if not items:
            return
        lock = not all(getattr(it.model, "locked", False) for it in items)
        cmds = [EditItemCommand(it.model, {"locked": lock}) for it in items
                if getattr(it.model, "locked", False) != lock]
        if not cmds:
            return
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self._rebuild_canvas()
        self._reselect([it.model for it in items])
        self.statusBar().showMessage(
            tr("{n} item(s) locked.", n=len(cmds)) if lock
            else tr("{n} item(s) unlocked.", n=len(cmds)), 3000)

    def duplicate_selected(self) -> None:
        """Ctrl+D: copies 5 mm down-right, on top, selected afterwards."""
        import copy
        import uuid
        items = [it for it in self.canvas.selectedItems()
                 if isinstance(it, _SheetItem)
                 and not isinstance(it.model, Cajetin)]
        if not items:
            return
        cmds, copies = [], []
        new_gids: dict = {}
        for it in items:
            m = copy.deepcopy(it.model)
            m.x_mm += 5.0
            m.y_mm += 5.0
            m.locked = False
            old_gid = getattr(m, "group_id", "")
            if old_gid:
                m.group_id = new_gids.setdefault(old_gid, uuid.uuid4().hex)
            if hasattr(m, "uid"):
                m.uid = uuid.uuid4().hex if isinstance(m, MarcoVista) else ""
            if hasattr(m, "anchor_uid"):
                m.anchor_uid, m.a_world, m.b_world = "", None, None
            m.z = self._next_z() + len(copies)
            cmds.append(AddItemCommand(self.comp, m))
            copies.append(m)
        self.history.execute(CompoundCommand(cmds), notify=False)
        self._mark_dirty()
        self.canvas.clearSelection()         # the copies become the selection
        self._rebuild_canvas()
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and any(it.model is c for c in copies):
                it.force_select()
        self.statusBar().showMessage(
            tr("{n} item(s) duplicated.", n=len(copies)), 3000)


    # ---- Clipboard (Ctrl+C / Ctrl+X / Ctrl+V) --------------------------------
    #: The sheet clipboard: deep copies of the models, shared by every sheet
    #: and composer window so items travel between láminas. A copied text
    #: block or label also lands on the system clipboard as plain text.
    _clipboard: list = []
    _clipboard_from = None

    def _copyable(self) -> list:
        # The title block too: pasting it on another sheet is the quickest
        # way to carry a finished one over (Marco, 2026-09-08: «quiero
        # copiar el cajetín que hice… y pegarlo a la lámina 2»). A sheet
        # holds one, so pasting REPLACES that sheet's (undoable).
        return [it.model for it in self.canvas.selectedItems()
                if isinstance(it, _SheetItem)]

    def copy_selected(self) -> None:
        """Ctrl+C: the selected items go to the sheet clipboard."""
        import copy
        models = self._copyable()
        if not models:
            return
        ComposerWindow._clipboard = [copy.deepcopy(m) for m in models]
        ComposerWindow._clipboard_from = self.comp
        texts = [m.text for m in models
                 if isinstance(m, (TextoItem, EtiquetaItem)) and m.text]
        if texts:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText("\n".join(texts))
        self.statusBar().showMessage(
            tr("{n} item(s) copied.", n=len(models)), 3000)

    def cut_selected(self) -> None:
        """Ctrl+X: copy, then remove — one undo step."""
        models = self._copyable()
        if not models:
            return
        self.copy_selected()
        self.history.execute(CompoundCommand(
            [RemoveItemCommand(self.comp, m) for m in models]))

    def paste_clipboard(self) -> None:
        """Ctrl+V: the clipboard's items land on this sheet — 5 mm down-right
        of the originals on the same sheet, at the same place on another —
        on top and selected, one undo step; pasting again steps further.
        Frames get a new uid; a text bound to a copied frame, and a cota or
        label anchored to one, follow the pasted frame. Anchors to frames
        that were not copied are dropped (like Duplicate: the copy would
        otherwise snap back onto the original); a text's binding to a
        frame that is on this sheet is kept."""
        import copy
        import uuid
        src = ComposerWindow._clipboard
        if not src:
            return
        same = ComposerWindow._clipboard_from is self.comp
        step = 5.0 if same else 0.0
        here = {f.uid for f in self.comp.frames if f.uid}
        uid_map: dict = {}
        new_gids: dict = {}
        pasted = []
        z = self._next_z()
        for m0 in src:
            m = copy.deepcopy(m0)
            if isinstance(m, Cajetin):
                # one per sheet: it takes the place of this sheet's, where
                # the original sits (never stepped off its corner)
                m.x_mm, m.y_mm = m0.x_mm, m0.y_mm
            else:
                m.x_mm += step
                m.y_mm += step
            m.locked = False
            gid = getattr(m, "group_id", "")
            if gid:
                m.group_id = new_gids.setdefault(gid, uuid.uuid4().hex)
            if isinstance(m, MarcoVista):
                new_uid = uuid.uuid4().hex
                if m.uid:
                    uid_map[m.uid] = new_uid
                m.uid = new_uid
            elif hasattr(m, "uid"):
                m.uid = ""
            m.z = z
            z += 1.0
            pasted.append(m)
        for m in pasted:
            ref = getattr(m, "frame_uid", "")
            if ref in uid_map:                  # its frame was copied too
                m.frame_uid = uid_map[ref]
            elif ref and ref not in here:
                m.frame_uid = ""
            ref = getattr(m, "anchor_uid", "")
            if ref:
                m.anchor_uid = uid_map.get(ref, "")
                if not m.anchor_uid:
                    m.a_world = None
                    if hasattr(m, "b_world"):
                        m.b_world = None
        self.history.execute(CompoundCommand(
            [AddItemCommand(self.comp, m) for m in pasted]), notify=False)
        self._mark_dirty()
        self.canvas.clearSelection()         # what was pasted is the selection
        self._rebuild_canvas()
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and any(it.model is p for p in pasted):
                it.force_select()
        for m0, m in zip(src, pasted):      # the next paste steps on from here
            if not isinstance(m, Cajetin):
                m0.x_mm, m0.y_mm = m.x_mm, m.y_mm
        ComposerWindow._clipboard_from = self.comp
        self.statusBar().showMessage(
            tr("{n} item(s) pasted.", n=len(pasted)), 3000)

    def _arrange_entries(self) -> list:
        """(icon key, label, what it does, slot) of the Arrange commands —
        the toolbar and the items' right-click menu share them. Align needs
        two selected items, distribute three; group / lock / duplicate have
        keys."""
        return [
            ("arr_left", tr("Align left"),
             tr("Line up the left edges of the selected items with the "
                "leftmost one."),
             lambda: self.align_selected("left")),
            ("arr_right", tr("Align right"),
             tr("Line up the right edges of the selected items with the "
                "rightmost one."),
             lambda: self.align_selected("right")),
            ("arr_top", tr("Align top"),
             tr("Line up the top edges of the selected items with the "
                "highest one."),
             lambda: self.align_selected("top")),
            ("arr_bottom", tr("Align bottom"),
             tr("Line up the bottom edges of the selected items with the "
                "lowest one."),
             lambda: self.align_selected("bottom")),
            ("arr_hcenter", tr("Center horizontally"),
             tr("Line up the centres of the selected items on one vertical "
                "line, in the middle of the selection."),
             lambda: self.align_selected("hcenter")),
            ("arr_vcenter", tr("Center vertically"),
             tr("Line up the centres of the selected items on one "
                "horizontal line, in the middle of the selection."),
             lambda: self.align_selected("vcenter")),
            ("arr_dist_h", tr("Distribute horizontally"),
             tr("Space three or more selected items evenly from left to "
                "right."),
             lambda: self.distribute_selected("x")),
            ("arr_dist_v", tr("Distribute vertically"),
             tr("Space three or more selected items evenly from top to "
                "bottom."),
             lambda: self.distribute_selected("y")),
            ("arr_duplicate", tr("Duplicate (Ctrl+D)"),
             tr("Place a copy of the selected items a little below and to "
                "the right."),
             self.duplicate_selected),
            ("arr_group", tr("Group (Ctrl+G)"),
             tr("Join the selected items into a group that moves as one."),
             self.group_selected),
            ("arr_ungroup", tr("Ungroup (Ctrl+Shift+G)"),
             tr("Break the selected group back into its items."),
             self.ungroup_selected),
            ("arr_lock", tr("Lock / unlock (Ctrl+L)"),
             tr("Lock the selected items so they cannot be moved by "
                "accident; when they all are locked, unlock them."),
             self.lock_selected)]

    def _build_arrange_toolbar(self) -> None:
        """The Arrange toolbar: shown by default since 2026-09-14 (Marco kept
        it open once its icons were redrawn; on 2026-09-05 it was hidden —
        «nunca la he usado, ocupa espacio»). Every command also lives in
        the items' right-click menu and on the keys; right-click a toolbar
        to hide or show it, and the choice is remembered."""
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QToolBar
        tb = QToolBar(tr("Arrange"), self)
        tb.toggleViewAction().setStatusTip(tr("Show or hide this toolbar."))
        tb.setObjectName("arrange_toolbar")
        tb.setIconSize(QSize(toolbar_icon_px(), toolbar_icon_px()))
        from views.icons import tool_icon
        for icon, label, tip, slot in self._arrange_entries():
            act = QAction(tool_icon(icon), label, self)
            act.setProperty("icon_key", icon)
            act.setToolTip(f"{label}\n{tip}")
            act.setStatusTip(tip)
            act.triggered.connect(lambda _c, s=slot: s())
            tb.addAction(act)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self._arrange_tb = tb
        from views.icons import style_overflow_button
        style_overflow_button(tb)
        shown = str(QSettings().value("composer/arrange_toolbar", "1")) == "1"
        tb.setVisible(shown)
        tb.toggleViewAction().toggled.connect(
            lambda on: QSettings().setValue("composer/arrange_toolbar",
                                            "1" if on else "0"))

    # ---- Copy / paste style (Edit ▸ Copy Style / Paste Style) ----------------
    #: The look of each item kind — never its geometry or content.
    STYLE_FIELDS = {
        CotaItem: ("text_mm", "decimals", "units", "show_unit", "ends",
                   "stroke_mm", "color",
                   "offset_mm",
                   "text_color", "text_bg", "text_bg_opacity"),
        TextoItem: ("size_pt", "bold", "italic", "underline", "family",
                    "color", "align", "bg_color", "bg_opacity"),
        FormaItem: ("stroke_mm", "color", "fill", "fill_color", "radius_mm"),
        ImagenItem: ("opacity", "shape", "radius_mm", "feather_mm", "fit",
                     "border", "border_mm", "border_color"),
        MarcoVista: ("style", "scale_n", "rot_deg", "show_title", "annotations",
                     "annot_text_mm", "km_marks", "km_step_m", "grid_m",
                     "shadows", "sun_hour",
                     "section_marks", "border", "border_mm", "border_color",
                     "title_style", "title_scale", "title_align",
                     "title_pos", "title_mm",
                     "pen_cut_mm", "pen_profile_mm", "pen_edge_mm",
                     "pen_hatch_mm",
                     "profiles", "hidden_lines", "layer_colours",
                     "cut_fill",
                     "cut_fill_color", "cut_fill_by_layer", "cut_hatch_mm"),
        CotaRadialItem: ("text_mm", "decimals", "units", "show_unit", "ends",
                         "stroke_mm", "color", "text_color", "offset_mm",
                         "text_bg", "text_bg_opacity", "centre_mark"),
        CotaAngularItem: ("text_mm", "decimals", "ends", "stroke_mm",
                          "color", "offset_mm", "text_color", "text_bg",
                          "text_bg_opacity"),
        EtiquetaItem: ("size_pt", "bold", "italic", "underline", "color",
                       "bg_color", "bg_opacity", "arrow", "stroke_mm"),
        NivelItem: ("symbol", "text", "units", "decimals", "size_mm",
                    "line_mm", "stroke_mm", "color", "datum_m"),
        LlamadaItem: ("shape", "size_mm", "stroke_mm", "color"),
        Cajetin: Cajetin.LOOK_FIELDS,
    }

    def _style_fields_for(self, model):
        for kind, fields in self.STYLE_FIELDS.items():
            if isinstance(model, kind):
                return kind, tuple(f for f in fields if hasattr(model, f))
        return None, ()

    def copy_style(self, item=None) -> None:
        """Remember the selected item's look (Ctrl+Shift+C)."""
        item = item if item is not None else self._selected_item()
        if item is None:
            return
        kind, fields = self._style_fields_for(item.model)
        if kind is None:
            self.statusBar().showMessage(
                tr("This item has no style to copy."), 3000)
            return
        self._style_clip = (kind, {f: getattr(item.model, f) for f in fields})
        self.statusBar().showMessage(tr("Style copied — select items of the "
                                        "same kind and paste it."), 4000)

    def format_painter_click(self, item) -> None:
        """The format-painter tool clicked *item*: the first click takes its
        style, the following ones paste it onto items of the same kind."""
        if item is None:
            return
        if getattr(self, "_painter_armed", True) or \
                getattr(self, "_style_clip", None) is None:
            kind, _f = self._style_fields_for(item.model)
            if kind is None:
                self.statusBar().showMessage(
                    tr("This item has no style to copy."), 3000)
                return
            self.copy_style(item)
            self._painter_armed = False
            self.statusBar().showMessage(tr(
                "Style copied — click the items to paste it on (Esc to "
                "finish)."), 6000)
            return
        if not self.can_paste_style(item.model):
            self.statusBar().showMessage(
                tr("That item is of another kind — the style does not "
                   "apply."), 3000)
            return
        self._apply_style([item])

    def can_paste_style(self, model) -> bool:
        clip = getattr(self, "_style_clip", None)
        return clip is not None and isinstance(model, clip[0])

    def paste_style(self) -> None:
        """Apply the remembered look to every selected item of that kind
        (Ctrl+Shift+V); one undo step per item."""
        clip = getattr(self, "_style_clip", None)
        if clip is None:
            return
        kind, style = clip
        targets = [it for it in self.canvas.selectedItems()
                   if isinstance(it, _SheetItem) and isinstance(it.model, kind)]
        self._apply_style(targets)

    def _apply_style(self, targets) -> None:
        clip = getattr(self, "_style_clip", None)
        if clip is None:
            return
        kind, style = clip
        n = 0
        for it in targets:
            changes = {k: v for k, v in style.items()
                       if getattr(it.model, k, None) != v}
            if not changes:
                continue
            it.prepareGeometryChange()
            self.history.execute(EditItemCommand(it.model, changes),
                                 notify=False)
            if isinstance(it.model, MarcoVista):
                self._forget_frame(it.model)
            if isinstance(it.model, CotaItem):
                self._remember_cota_style(it.model)
            n += 1
        if n:
            self._mark_dirty()
            self._rebuild_canvas()
            for it in self.canvas.items():
                if isinstance(it, _SheetItem) and any(
                        it.model is t.model for t in targets):
                    it.force_select()
            self.on_selection_changed()
        self.statusBar().showMessage(
            tr("Style pasted on {n} item(s).", n=n), 3000)

    # ---- Editing a frame's view in place -------------------------------------
    @property
    def view_edit_item(self):
        return self._view_edit

    def view_is_fixed(self, item) -> bool:
        """A frame whose orientation its properties name — Top, Front,
        Back, Left, Right, parallel. Editing it in place pans, zooms and
        turns it (the turn is a property too), never orbits it off what it
        says it is (#82, @pacaeiro: «the properties stop corresponding to
        the reality of the View»)."""
        frame = getattr(item, "model", None)
        key = str(getattr(frame, "view_key", "") or "")
        return (key.startswith("std:") and key != "std:iso"
                and not getattr(frame, "perspective", False))

    def begin_view_edit(self, item) -> None:
        """Double-click on a frame: pan / orbit / zoom its view with the
        mouse until Enter, Esc or a click outside."""
        if not isinstance(item, FrameItem) or getattr(item.model, "locked",
                                                      False):
            return
        if self._view_edit is not None and self._view_edit is not item:
            self.end_view_edit()
        self._view_edit = item
        item.force_select()
        item.update()
        if self.view_is_fixed(item):
            self.statusBar().showMessage(tr(
                "Editing the view: drag or middle button = pan, Shift+drag = "
                "turn, wheel = zoom, Enter/Esc = done. A fixed view does not "
                "orbit: change it in its properties."), 8000)
        else:
            self.statusBar().showMessage(tr(
                "Editing the view: drag = pan, Shift+drag = turn, middle "
                "button or Ctrl+drag = orbit, wheel = zoom, Enter/Esc = "
                "done."), 8000)

    def end_view_edit(self) -> None:
        item = self._view_edit
        if item is None:
            return
        self._view_edit = None
        self._view_drag = None
        import shiboken6
        if shiboken6.isValid(item):
            item.update()
        self.statusBar().clearMessage()

    def _item_for(self, model):
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and it.model is model:
                return it
        return None

    def _frame_camera_state(self, item):
        """``(target, right, up, yaw, pitch)`` of the frame's camera as it
        is applied for rendering — every pan/orbit step builds on it."""
        from core.hlr import camera_basis

        def run():
            cam = self._window.viewport.camera
            _e, right, up, _f = camera_basis(cam)
            t = cam.target
            return ((t.x(), t.y(), t.z()), right.copy(), up.copy(),
                    cam.yaw, cam.pitch)
        return self._with_frame_camera(item.model, run)

    def _frame_eye(self, frame) -> tuple:
        """``(distance, fov_deg)`` the frame's camera stands at — what a
        perspective frame has instead of a scale."""
        def run():
            cam = self._window.viewport.camera
            return (float(cam.distance), float(cam.fov_deg))
        return self._with_frame_camera(frame, run)

    def _view_scale_k(self, frame) -> float:
        """Page millimetres per model metre. A parallel frame has one for
        the whole drawing (that IS its scale); a perspective frame only has
        one AT THE CAMERA TARGET — which is the depth the hand is working
        at while it pans or zooms, so it is the right one for the gesture."""
        import math
        if self.frame_is_perspective(frame):
            dist, fov = self._frame_eye(frame)
            half_h = dist * math.tan(math.radians(fov) / 2.0)
            return frame.h_mm / (2.0 * half_h) if half_h > 0 else 0.0
        from core.composition import model_height_for_frame
        return frame.h_mm / model_height_for_frame(frame.h_mm, frame.scale_n)

    @staticmethod
    def _view_state(frame) -> dict:
        return {"cam_target": (None if frame.cam_target is None
                               else list(frame.cam_target)),
                "cam_yaw": frame.cam_yaw, "cam_pitch": frame.cam_pitch,
                "rot_deg": float(getattr(frame, "rot_deg", 0.0) or 0.0),
                "scale_n": frame.scale_n,
                "cam_distance": getattr(frame, "cam_distance", None),
                "cam_fov": getattr(frame, "cam_fov", None)}

    def pan_view(self, item, dx_mm: float, dy_mm: float) -> None:
        """Slide the drawing inside the frame by a page delta: the camera
        target moves the other way, in its own plane."""
        import numpy as np
        frame = item.model
        (tx, ty, tz), right, up, _y, _p = self._frame_camera_state(item)
        k = self._view_scale_k(frame)
        t = np.array([tx, ty, tz]) - right * (dx_mm / k) + up * (dy_mm / k)
        frame.cam_target = [float(v) for v in t]
        self._after_view_edit(item)

    def orbit_view(self, item, dyaw: float, dpitch: float) -> None:
        import math
        if self.view_is_fixed(item):
            return                  # a Top stays a Top (#82)
        frame = item.model
        _t, _r, _u, yaw, pitch = self._frame_camera_state(item)
        frame.cam_yaw = float(yaw + dyaw)
        frame.cam_pitch = float(max(-math.radians(89.0),
                                    min(math.radians(89.0), pitch + dpitch)))
        self._after_view_edit(item)

    #: While turning a view by hand, an angle this close to a multiple of
    #: 15° snaps onto it — the protractor's magnetism, so a plan lands on a
    #: round turn instead of 43.7°.
    _ROT_SNAP_DEG = 15.0
    _ROT_MAGNET_DEG = 2.0

    def set_view_rotation(self, item, deg: float, snap: bool = False) -> None:
        """Turn the drawing inside the frame to ``deg`` degrees clockwise
        (the paper does not move). ``snap`` pulls near-round angles onto the
        15° marks, as the hand gesture wants."""
        frame = item.model
        deg = ((float(deg) + 180.0) % 360.0) - 180.0     # keep it readable
        if snap:
            near = round(deg / self._ROT_SNAP_DEG) * self._ROT_SNAP_DEG
            if abs(deg - near) <= self._ROT_MAGNET_DEG:
                deg = near
        deg = round(deg, 3)
        if deg == float(getattr(frame, "rot_deg", 0.0) or 0.0):
            return
        frame.rot_deg = deg
        self._after_view_edit(item)

    def zoom_view(self, item, factor: float, at_mm=None) -> None:
        """Zoom by ``factor`` (>1 = closer: 1:N with a smaller N). With
        ``at_mm`` (a page point) the model under the cursor stays put."""
        import numpy as np
        frame = item.model
        if self.frame_is_perspective(frame):
            # No scale to divide: the eye WALKS toward what it looks at.
            dist, _fov = self._frame_eye(frame)
            new_d = max(0.01, dist / max(factor, 1e-6))
            if at_mm is not None:
                (tx, ty, tz), right, up, _y, _p = \
                    self._frame_camera_state(item)
                k = self._view_scale_k(frame)
                if k > 0:
                    mx = (at_mm[0] - frame.x_mm) / k - (frame.w_mm / k) / 2.0
                    my = (frame.h_mm / k) / 2.0 - (at_mm[1] - frame.y_mm) / k
                    sfac = new_d / dist if dist else 1.0
                    t = (np.array([tx, ty, tz])
                         + (right * mx + up * my) * (1.0 - sfac))
                    frame.cam_target = [float(v) for v in t]
            frame.cam_distance = round(new_d, 4)
            self._after_view_edit(item)
            return
        old_n = frame.scale_n
        new_n = max(0.01, old_n / factor)
        if at_mm is not None:
            (tx, ty, tz), right, up, _y, _p = self._frame_camera_state(item)
            k = self._view_scale_k(frame)
            mx = (at_mm[0] - frame.x_mm) / k - (frame.w_mm / k) / 2.0
            my = (frame.h_mm / k) / 2.0 - (at_mm[1] - frame.y_mm) / k
            s = new_n / old_n
            t = np.array([tx, ty, tz]) + (right * mx + up * my) * (1.0 - s)
            frame.cam_target = [float(v) for v in t]
        frame.scale_n = round(new_n, 3)
        self._after_view_edit(item)

    def zoom_extents(self, item) -> None:
        """Zoom Extents: centre the whole model in the frame at the
        largest common scale that still fits it."""
        import numpy as np
        from core.hlr import _to_cam, drawing_basis
        frame = item.model
        scene = self._scene()
        lo, hi = scene.bounds()
        if lo is None:
            return
        before = self._view_state(frame)
        frame.cam_target = [(lo.x() + hi.x()) / 2.0, (lo.y() + hi.y()) / 2.0,
                            (lo.z() + hi.z()) / 2.0]
        corners = np.array([[x, y, z] for x in (lo.x(), hi.x())
                            for y in (lo.y(), hi.y())
                            for z in (lo.z(), hi.z())], dtype=np.float64)

        def run():
            cam = self._window.viewport.camera
            eye, right, up, fwd = drawing_basis(cam)
            return _to_cam(corners, eye, right, up, fwd)
        c = self._with_frame_camera(frame, run)
        ext_w = float(c[:, 0].max() - c[:, 0].min())
        ext_h = float(c[:, 1].max() - c[:, 1].min())
        need_h = max(ext_h, ext_w * frame.h_mm / frame.w_mm) * 1.1 or 1.0
        if self.frame_is_perspective(frame):
            # Fit by STEPPING BACK until the model subtends the frame.
            from core.composition import ortho_distance_for_height
            _d, fov = self._frame_eye(frame)
            frame.cam_distance = round(
                ortho_distance_for_height(need_h, fov), 4)
            self._commit_view_edit(item, before)
            return
        n_min = need_h * 1000.0 / frame.h_mm        # 1:N showing need_h
        candidates = sorted(set(COMMON_SCALES) | {
            1, 2, 5, 10, 20, 25, 75, 125, 150, 300, 400, 750, 1500, 2500,
            5000})
        frame.scale_n = float(next((n for n in candidates if n >= n_min),
                                   round(n_min, 1)))
        self._commit_view_edit(item, before)

    def _after_view_edit(self, item, final: bool = False) -> None:
        """Live feedback while dragging: raster frames re-render (a few
        hundredths of a second); vector frames wait for the release."""
        frame = item.model
        self._forget_frame(frame)
        if final or frame.style != "vectorial":
            self._quick_render(frame, whole=final)
        item.update()

    def _commit_view_edit(self, item, before: dict) -> None:
        """One undo step for a whole pan / orbit / zoom gesture."""
        frame = item.model
        after = self._view_state(frame)
        if after != before:
            self.history.execute(EditItemCommand(frame, after, before),
                                 notify=False)
            self._mark_dirty()
        self._after_view_edit(item, final=True)
        self.on_selection_changed()          # the scale combo follows
        self._rebuild_preserving_view_edit()  # anchored cotas reproject

    def _rebuild_preserving_view_edit(self) -> None:
        # Canvas items are replaced on rebuild. Keep editing the same model
        # when a navigation commit or deferred refresh recreates its item.
        active = self._view_edit
        frame = active.model if active is not None else None
        self._rebuild_canvas()
        if frame is not None:
            item = self._item_for(frame)
            if isinstance(item, FrameItem) and item.isVisible() and not frame.locked:
                self._view_edit = item
                item.force_select()
                item.update()

    def start_view_drag(self, item, pos_mm, pos_px, orbit: bool = False,
                        mode: str | None = None) -> None:
        """Begin a view gesture: ``"pan"`` (left drag), ``"orbit"`` (Ctrl or
        the middle button) or ``"rotate"`` (Shift — turn the drawing on the
        paper). ``orbit`` is the older two-state spelling."""
        mode = mode or ("orbit" if orbit else "pan")
        frame = item.model
        from views.viewport import _load_invert_orbit_y
        self._view_drag = {"item": item, "orbit": mode == "orbit",
                           "mode": mode,
                           "invert_y": _load_invert_orbit_y(),
                           "last_mm": (pos_mm.x(), pos_mm.y()),
                           "last_px": (pos_px.x(), pos_px.y()),
                           "rot0": float(getattr(frame, "rot_deg", 0.0) or 0.0),
                           "ang0": self._page_angle(frame, pos_mm),
                           "before": self._view_state(frame)}

    @staticmethod
    def _page_angle(frame, pos_mm) -> float:
        """Degrees of the page point around the frame's centre. Page y grows
        downward, so a growing angle IS clockwise on paper — the same sign
        ``rot_deg`` uses."""
        import math
        return math.degrees(math.atan2(
            pos_mm.y() - (frame.y_mm + frame.h_mm / 2.0),
            pos_mm.x() - (frame.x_mm + frame.w_mm / 2.0)))

    def view_drag_active(self) -> bool:
        return self._view_drag is not None

    def move_view_drag(self, pos_mm, pos_px) -> None:
        d = self._view_drag
        if d is None:
            return
        item = d["item"]
        if d.get("mode") == "rotate":
            frame = item.model
            swept = self._page_angle(frame, pos_mm) - d["ang0"]
            self.set_view_rotation(item, d["rot0"] + swept, snap=True)
        elif d["orbit"]:
            dx = pos_px.x() - d["last_px"][0]
            dy = pos_px.y() - d["last_px"][1]
            # Like the viewport, preference included: yaw runs against dx
            # (OrbitCamera.orbit subtracts it), pitch WITH dy — both axes
            # grab the model. See core/camera.py::orbit.
            if d.get("invert_y"):
                dy = -dy
            self.orbit_view(item, -dx * 0.01, dy * 0.01)
        else:
            self.pan_view(item, pos_mm.x() - d["last_mm"][0],
                          pos_mm.y() - d["last_mm"][1])
        d["last_mm"] = (pos_mm.x(), pos_mm.y())
        d["last_px"] = (pos_px.x(), pos_px.y())

    def finish_view_drag(self) -> None:
        d = self._view_drag
        self._view_drag = None
        if d is not None:
            self._commit_view_edit(d["item"], d["before"])

    def zoom_view_gesture(self, item, factor: float, at_mm) -> None:
        before = self._view_state(item.model)
        self.zoom_view(item, factor, at_mm)
        self._commit_view_edit(item, before)

    def edit_text_item(self, item) -> None:
        """Double-click on a text block or a label: edit it in place."""
        self.begin_inline_edit(item)

    def begin_inline_edit(self, item) -> None:
        if getattr(item.model, "locked", False):
            return
        self.end_inline_edit(None, None)          # one editor at a time
        editor = InlineTextEditor(self, item)
        self.canvas.addItem(editor)
        self._inline_editor = editor
        editor.setFocus(Qt.MouseFocusReason)
        cursor = editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        editor.setTextCursor(cursor)
        self.statusBar().showMessage(tr(
            "Editing the text: click outside or Ctrl+Enter to finish, "
            "Esc to cancel."), 6000)

    def end_inline_edit(self, editor, text) -> None:
        """Remove the inline editor; ``text`` = the committed text, or None
        to cancel. One undo step when it changed."""
        current = getattr(self, "_inline_editor", None)
        if editor is None:
            editor = current
        if editor is None:
            return
        if editor is current:
            self._inline_editor = None
        try:
            from shiboken6 import isValid
        except ImportError:                       # pragma: no cover
            isValid = None
        if isValid is not None and not isValid(editor):
            return                                # the canvas took it already
        item = editor.item
        if editor.scene() is not None:
            editor.scene().removeItem(editor)
        # This runs from the editor's own focusOutEvent: once removed from
        # the scene the editor belongs to Python, and dropping the last
        # reference here would delete the C++ item while Qt is still inside
        # its event. Hold it until the event loop comes round.
        self._retired_editor = editor
        QTimer.singleShot(0, lambda: setattr(self, "_retired_editor", None))
        if text is not None and text != item.model.text:
            item.prepareGeometryChange()
            self.history.execute(EditItemCommand(item.model, {"text": text}),
                                 notify=False)
            self._mark_dirty()
        item.update()
        self.on_selection_changed()

    def edit_cota_text(self, item) -> None:
        """Double-click on a sheet cota: edit its text. ``<>`` stands for
        the measured value; an empty text (or a bare ``<>``, or the value
        itself) goes back to the automatic label. One undo step."""
        from PySide6.QtWidgets import QInputDialog
        model = item.model
        if getattr(model, "locked", False):
            return
        auto = model.auto_label()
        current = model.text if model.text else auto
        text, ok = _prompts.get_text(
            self, tr("Dimension"),
            tr("Dimension text (<> = measured value):"), text=current)
        if not ok:
            return
        new = text.strip()
        if new in ("", "<>", auto):
            new = ""
        if new == (model.text or ""):
            return
        item.prepareGeometryChange()
        self.history.execute(EditItemCommand(model, {"text": new}),
                             notify=False)
        self._mark_dirty()
        item.update()
        self.on_selection_changed()          # the Label box follows

    def compute_annotations(self, frame: MarcoVista) -> list:
        """The model's paper overlay for *frame* (frame-local mm), every
        style alike — the GL render comes back without overlays and the
        vector pass only knows edges. Traced georef paths ALWAYS (they are
        the design, drawn on the ground as the viewport drapes them);
        dimensions and leader texts when the frame opts in. Hidden layers
        of the frame's scene apply."""
        import math
        import numpy as np
        from core.composition import frame_page_projector
        from core.hlr import _to_cam, drawing_basis

        def run():
            vp = self._window.viewport
            scene = vp.scene
            eye, right, up, fwd = drawing_basis(vp.camera)
            # One projector for every overlay: the scale for a parallel
            # frame, the depth divide for a perspective one.
            to_page = frame_page_projector(frame, vp.camera)

            def pt(p):
                c = _to_cam(np.array([[p.x(), p.y(), p.z()]], dtype=float),
                            eye, right, up, fwd)[0]
                return to_page(c[0], c[1], c[2])

            out: list = []
            drape = getattr(vp, "drape", None) or (lambda p: p)
            for path in getattr(scene, "geo_paths", None) or []:
                pts = [pt(drape(p)) for p in path.points]
                if len(pts) < 2:
                    continue
                if path.closed and len(pts) > 2:
                    pts.append(pts[0])
                out.append(("poly", pts))
            if getattr(frame, "km_marks", False):
                out.extend(self._chainage_marks(frame, scene, pt, drape))
            if getattr(frame, "section_marks", False):
                out.extend(self._section_marks(frame, scene, pt, fwd))
            out.extend(self._extension_marks(frame, scene, pt))
            if not getattr(frame, "annotations", False):
                return out
            size = float(getattr(frame, "annot_text_mm", 2.8) or 2.8)
            style = getattr(scene, "dimension_style", {}) or {}
            fmt = getattr(vp, "_format_dim_value", None)
            for dim in getattr(scene, "dimensions", []) or []:
                if not scene.entity_visible(dim):
                    continue
                if getattr(dim, "arc_points", None) is not None:
                    out.extend(self._angle_dimension_marks(
                        dim, pt, style, size))
                    continue
                ap, bp = dim.line_points()
                a2, b2 = pt(ap), pt(bp)
                for start, end in dim.extension_segments(ap, bp):
                    out.append(("line", *pt(start), *pt(end)))
                out.append(("line", a2[0], a2[1], b2[0], b2[1]))
                ang = math.atan2(b2[1] - a2[1], b2[0] - a2[0])
                ends = style.get("ends", "arrow") or "arrow"
                tips = ((a2, ang), (b2, ang + math.pi))
                if getattr(dim, "kind", None) == "radius":
                    tips = tips[1:]
                for (x, y), heading in tips:
                    if ends == "tick":                # oblique ticks
                        t, k = 1.6, oblique_tick_angle(ang)
                        out.append(("line",
                                    x - t * math.cos(k), y - t * math.sin(k),
                                    x + t * math.cos(k), y + t * math.sin(k)))
                    elif ends != "none":              # inside arrows
                        out.append(("arrow", x, y, math.cos(heading),
                                    math.sin(heading)))
                measured = (fmt(dim.value(), style) if fmt is not None
                            else dim.label())
                text = (dim.display_text(measured)
                        if hasattr(dim, "display_text") else measured)
                deg = readable_deg(b2[0] - a2[0], b2[1] - a2[1])
                tx, ty = pt(dim.label_point())
                if (getattr(dim, "kind", None) == "diameter"
                        and not dim.label_outside):
                    # Not on the centre — it belongs to the axes (rule 3)
                    # — but halfway out along the half the text reads
                    # towards, as the sheet's own diameter cota does
                    # (Marco, 2026-09-20).
                    # A small circle keeps the words inside its arrows.
                    h = math.radians(deg)
                    r = math.hypot(b2[0] - a2[0], b2[1] - a2[1]) / 2.0
                    half = max(0.0, min(r / 2.0, r - 1.8
                                        - _annot_text_width_mm(text, size) / 2.0))
                    tx, ty = tx + math.cos(h) * half, ty + math.sin(h) * half
                if dim.label_outside:
                    side = -1 if b2[0] < a2[0] else 1
                    landing = tx + side * size * 1.5
                    out.append(("line", tx, ty, landing, ty))
                    tx = landing + side * size * (0.5 + len(text) * 0.3)
                    deg = 0
                out.append(("text", tx, ty, deg, text, size))
            for lab in getattr(scene, "text_labels", []) or []:
                if not scene.entity_visible(lab):
                    continue
                a = pt(lab.anchor)
                p = pt(lab.position())
                out.append(("line", a[0], a[1], p[0], p[1]))
                lines = lab.text.splitlines() or [""]
                side = 1.0 if p[0] >= a[0] else -1.0    # away from the anchor
                for i, line in enumerate(lines):
                    width = max(len(line) * size * 0.55, 1.0)
                    x = p[0] + side * (1.5 + width / 2)
                    out.append(("text", x, p[1] + i * size * 1.3, 0.0,
                                line, size))
            return out
        return self._with_frame_camera(frame, run)

    @staticmethod
    def _angle_dimension_marks(dim, pt, style: dict, size: float) -> list:
        """A model angular dimension, projected onto the frame: extension
        lines, the arc as short lines, its ends and the value at its
        middle (sheet millimetres, the frame's own ``pt``)."""
        import math
        pts = [pt(p) for p in dim.arc_points()]
        if len(pts) < 2:
            return []
        out = []
        for p, q in dim.extension_lines():
            (x0, y0), (x1, y1) = pt(p), pt(q)
            out.append(("line", x0, y0, x1, y1))
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            out.append(("line", x0, y0, x1, y1))
        ends = style.get("ends", "arrow") or "arrow"
        for (x, y), (ix, iy) in ((pts[0], pts[1]), (pts[-1], pts[-2])):
            dx, dy = ix - x, iy - y
            ln = math.hypot(dx, dy)
            if ln < 1e-9:
                continue
            if ends == "tick":
                ang = math.atan2(dy, dx)
                t, k = 1.6, oblique_tick_angle(ang)
                out.append(("line", x - t * math.cos(k), y - t * math.sin(k),
                            x + t * math.cos(k), y + t * math.sin(k)))
            elif ends != "none":
                out.append(("arrow", x, y, dx / ln, dy / ln))
        text = dim.display_text(dim.formatted_value(style))
        mx, my = pt(dim.label_point())
        deg, lift = 0.0, 0.0
        f = dim.frame()
        if f is not None:
            # Along the arc and ABOVE it, read anticlockwise like a linear
            # dimension's (rules 1 and 2): flat on the page, the value
            # straddled the arc wherever it ran steep.
            half = math.radians(dim.value()) * 0.5
            (x0, y0) = pt(dim._arc_at(half - 0.01, f))
            (x1, y1) = pt(dim._arc_at(half + 0.01, f))
            deg = readable_deg(x1 - x0, y1 - y0)
            vx, vy = pt(f[0])
            rad = math.hypot(mx - vx, my - vy)
            ux, uy = math.sin(math.radians(deg)), -math.cos(math.radians(deg))
            if rad > 1e-9 and (ux * (mx - vx) + uy * (my - vy)) < 0.0:
                # «Above» is the arc's hollow side: lift the words by how
                # far the arc bends back within their half-width.
                w = _annot_text_width_mm(text, size)
                lift = rad - math.sqrt(max(rad * rad - (w / 2.0) ** 2, 0.0))
                mx, my = mx + ux * lift, my + uy * lift
        out.append(("text", mx, my, deg, text, size))
        return out

    def _extension_marks(self, frame: MarcoVista, scene, pt) -> list:
        """The extensions' own sheet items (``add_sheet_annotations``),
        projected into the frame: ``("xpoly", pts, width_mm, rgb)`` and
        ``("xtext", x, y, deg, text, size, bold, rgb, bg_rgb, bg_alpha,
        left, w, h)``, the box ``(left, -h/2, w, h)`` in the text's own
        turned axes. Texts with a ``priority`` give way where they would
        overlap. A provider that raises is logged once and dropped."""
        import logging
        import math
        from PySide6.QtGui import QFontMetricsF
        fns = list(getattr(self._window, "_ext_sheet_annots", None) or ())
        if not fns:
            return []

        def paper(points):
            return [pt(QVector3D(*map(float, p))) for p in points]

        sheet = _SheetContext(
            0.0 if getattr(frame, "perspective", False)
            else float(frame.scale_n),
            float(getattr(frame, "annot_text_mm", 2.8) or 2.8), paper)
        polys, texts = [], []
        for fn in fns:
            try:
                items = list(fn(scene, sheet) or ())
            except Exception:  # noqa: BLE001 — a plugin never breaks a sheet
                logging.getLogger("ingetrazo.plugins").exception(
                    "extension sheet annotations %r failed; removed", fn)
                try:
                    self._window._ext_sheet_annots.remove(fn)
                except ValueError:
                    pass
                continue
            for it in items:
                if not isinstance(it, dict):
                    continue
                if it.get("line"):
                    pts = paper(it["line"])
                    if len(pts) >= 2:
                        polys.append(("xpoly", pts,
                                      float(it.get("width_mm", 0.25)),
                                      tuple(it.get("color") or (45, 55, 75))))
                elif it.get("text") and it.get("at") is not None:
                    texts.append(it)
        fonts: dict = {}
        placed = []
        for it in texts:
            text = str(it["text"])
            size = float(it.get("size_mm") or sheet.text_mm)
            bold = bool(it.get("bold", True))
            fm = fonts.get(bold)
            if fm is None:
                font = QFont("Sans Serif")
                font.setPixelSize(100)
                font.setBold(bold)
                fm = fonts[bold] = QFontMetricsF(font)
            s = size / 100.0 * 0.75          # the scale _draw_text_mm applies
            pad = size * 0.3
            w = fm.horizontalAdvance(text) * s + 2 * pad
            h = fm.height() * s + pad
            x, y = pt(QVector3D(*map(float, it["at"])))
            deg, left = 0.0, -w / 2.0
            if it.get("toward") is not None:
                qx, qy = pt(QVector3D(*map(float, it["toward"])))
                if math.hypot(qx - x, qy - y) > 1e-6:
                    deg = math.degrees(math.atan2(qy - y, qx - x))
                    flipped = abs(deg) > 90.0          # never upside down
                    if flipped:
                        deg += 180.0 if deg < 0 else -180.0
                    if it.get("anchor") == "start":
                        left = -w if flipped else 0.0
            c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
            corners = [(x + u * c - v * sn, y + u * sn + v * c)
                       for u in (left, left + w) for v in (-h / 2, h / 2)]
            box = (min(q[0] for q in corners), min(q[1] for q in corners),
                   max(q[0] for q in corners), max(q[1] for q in corners))
            bg = it.get("background")
            alpha = max(0.0, min(1.0, float(
                it.get("background_opacity", 100)) / 100.0))
            placed.append((it.get("priority"), len(placed), box, (
                "xtext", x, y, deg, text, size, bold,
                tuple(it.get("color") or (45, 55, 75)),
                tuple(bg) if bg else None, alpha, left, w, h)))
        out = list(polys)
        taken = []
        # the free ones first, then the ranked ones from the lowest number
        for prio, _n, box, item in sorted(
                placed, key=lambda r: (r[0] is not None, r[0] or 0, r[1])):
            if prio is not None and any(
                    box[0] < t[2] and t[0] < box[2]
                    and box[1] < t[3] and t[1] < box[3] for t in taken):
                continue
            taken.append(box)
            out.append(item)
        return out

    def _section_marks(self, frame: MarcoVista, scene, pt, fwd) -> list:
        """One ``("secmark", x0, y0, x1, y1, ax, ay, label, size)`` per
        section plane that cuts ACROSS the frame's view (a plane face-on
        to the view has no trace and gets none): the plane's trace on
        paper, clipped to the model's extent plus a margin, the paper
        direction the section looks along (its arrows), the plane's
        letter (its symbol, else A, B, C… by order) and the text size.
        A plane on a layer the frame's scene hides leaves no mark — the
        same rule that already takes its cut away (#316) — so a sheet can
        show the main sections and leave the detail planes out."""
        import math
        import numpy as np
        out: list = []
        planes = list(getattr(scene, "section_planes", None) or [])
        if not planes:
            return out
        size = float(getattr(frame, "annot_text_mm", 2.8) or 2.8)
        try:
            tris = self._scene_geometry()[0]
        except Exception:  # noqa: BLE001 — no geometry, no extent
            tris = None
        if tris is None or not len(tris):
            return out
        # the model's extent on paper (frame-local mm)
        v = np.asarray(tris, dtype=float).reshape(-1, 3)
        corners = [QVector3D(float(x), float(y), float(z))
                   for x in (v[:, 0].min(), v[:, 0].max())
                   for y in (v[:, 1].min(), v[:, 1].max())
                   for z in (v[:, 2].min(), v[:, 2].max())]
        pc = [pt(c) for c in corners]
        # …limited to what the frame shows: a model spanning far past the
        # frame (two fountains 22 m apart) must not run the mark off the
        # sheet. The line ends stay 1 mm inside the frame.
        inset = 1.0
        fx0, fy0 = inset, inset
        fx1, fy1 = frame.w_mm - inset, frame.h_mm - inset
        bx0 = max(min(q[0] for q in pc), fx0)
        bx1 = min(max(q[0] for q in pc), fx1)
        by0 = max(min(q[1] for q in pc), fy0)
        by1 = min(max(q[1] for q in pc), fy1)
        if bx1 <= bx0 or by1 <= by0:
            return out
        margin = 6.0
        layer_state = getattr(scene, "_layer_state", None)
        for i, sp in enumerate(planes):
            if layer_state is not None and not layer_state(sp)[0]:
                continue                       # its layer is off here
            n = np.array([sp.normal.x(), sp.normal.y(), sp.normal.z()],
                         dtype=float)
            if abs(float(np.dot(n, fwd))) > 0.999:
                continue                       # face-on: no trace
            d = np.cross(n, fwd)
            d /= max(float(np.linalg.norm(d)), 1e-12)
            o = sp.point
            p0 = pt(o)
            p1 = pt(QVector3D(o.x() + d[0], o.y() + d[1], o.z() + d[2]))
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            ln = math.hypot(dx, dy)
            if ln < 1e-9:
                continue
            dx, dy = dx / ln, dy / ln
            # clip the infinite trace to the extent box (Liang–Barsky)
            t0, t1 = -1e9, 1e9
            for pdir, q, lo, hi in ((dx, p0[0], bx0, bx1),
                                    (dy, p0[1], by0, by1)):
                if abs(pdir) < 1e-12:
                    if q < lo or q > hi:
                        t0, t1 = 1.0, 0.0
                        break
                    continue
                ta, tb = (lo - q) / pdir, (hi - q) / pdir
                t0, t1 = max(t0, min(ta, tb)), min(t1, max(ta, tb))
            if t1 <= t0:
                continue                       # misses the model on paper
            # the margin past the model, as far as the frame allows
            ta, tb = t0 - margin, t1 + margin
            for pdir, q, lo, hi in ((dx, p0[0], fx0, fx1),
                                    (dy, p0[1], fy0, fy1)):
                if abs(pdir) < 1e-12:
                    continue
                u, w = sorted(((lo - q) / pdir, (hi - q) / pdir))
                ta, tb = max(ta, u), min(tb, w)
            a = (p0[0] + dx * ta, p0[1] + dy * ta)
            b = (p0[0] + dx * tb, p0[1] + dy * tb)
            # the section looks along −n: that way point the arrows
            q = pt(QVector3D(o.x() - sp.normal.x(), o.y() - sp.normal.y(),
                             o.z() - sp.normal.z()))
            ax, ay = q[0] - p0[0], q[1] - p0[1]
            la = math.hypot(ax, ay)
            if la < 1e-9:
                continue
            label = (sp.symbol or "").strip() or chr(ord("A") + i % 26)
            out.append(("secmark", a[0], a[1], b[0], b[1], ax / la, ay / la,
                        label, size))
        return out

    @staticmethod
    def _chainage_marks(frame: MarcoVista, scene, pt, drape) -> list:
        """Tick + «0+020» label at every chainage step along each traced
        path, as ``("line", …)`` / ``("text", …)`` overlay tuples (paper
        mm). Chainage is the horizontal length the profile plots, and the
        step the same one the profile picks, so the plan's marks line up
        with the profile's axis. Labels stand perpendicular to the path
        (the civil convention: they never pile up on a short step)."""
        import math
        from georef.profile import point_at_station, polyline_length
        out: list = []
        size = float(getattr(frame, "annot_text_mm", 2.8) or 2.8)
        tick = 0.9
        for path in getattr(scene, "geo_paths", None) or []:
            nodes = path.profile_points()
            length = polyline_length(nodes)
            if len(nodes) < 2 or length <= 1e-9:
                continue
            step = chainage_step(length, getattr(frame, "km_step_m", 0.0))
            stations, s = [], 0.0
            while s <= length + 1e-6:
                stations.append(min(s, length))
                s += step
            # The end of the path too, unless a mark already (nearly) sits
            # there.
            if length - stations[-1] > 0.3 * step:
                stations.append(length)
            for s in stations:
                x, y = point_at_station(nodes, s)
                p = pt(drape(QVector3D(x, y, 0.0)))
                # Local direction on paper from a point half a metre along
                # (backwards at the very end).
                if s + 0.5 <= length:
                    xq, yq = point_at_station(nodes, s + 0.5)
                    q = pt(drape(QVector3D(xq, yq, 0.0)))
                    dx, dy = q[0] - p[0], q[1] - p[1]
                else:
                    xq, yq = point_at_station(nodes, max(s - 0.5, 0.0))
                    q = pt(drape(QVector3D(xq, yq, 0.0)))
                    dx, dy = p[0] - q[0], p[1] - q[1]
                norm = math.hypot(dx, dy)
                if norm < 1e-9:
                    dx, dy = 1.0, 0.0
                else:
                    dx, dy = dx / norm, dy / norm
                nx, ny = -dy, dx
                out.append(("line", p[0] - nx * tick, p[1] - ny * tick,
                            p[0] + nx * tick, p[1] + ny * tick))
                # Always the same side of the path (the right of travel);
                # the reading direction alone flips so the label is never
                # upside down (vertical ones read bottom-up, as dimensions
                # do). The text is centred on its anchor, so the side holds
                # whichever way it reads.
                deg = (math.degrees(math.atan2(ny, nx)) + 90.0) % 180.0 - 90.0
                text = _chainage(s, step)
                width = max(len(text) * size * 0.55, 1.0)
                off = tick + 0.6 + width / 2
                out.append(("text", p[0] + nx * off, p[1] + ny * off, deg,
                            text, size))
        return out

    def _on_zoom_extents_selected(self) -> None:
        item = self._selected_item()
        if isinstance(item, FrameItem):
            self.zoom_extents(item)

    # ---- Auto-render (Auto) --------------------------------------------------
    def _on_model_version(self, version) -> None:
        """The viewport painted a new scene version: unless it is one of our
        own sheet edits, every frame is now stale."""
        if (version == self._sheet_version
                or version in self.__dict__.get("_sheet_versions", ())):
            self._last_model_version = version
            return
        if version == self._last_model_version:
            return
        self._last_model_version = version
        self._invalidate_geometry_caches()
        self.__dict__.setdefault("_profile_cache", {}).clear()   # a path may have moved
        self.__dict__.pop("_bim_cache", None)      # BIM tables re-read the model
        self._refresh_bim_items()
        for comp in getattr(self._scene(), "compositions", []) or []:
            for f in comp.frames:
                self._stale.add(id(f))
        self._hybrid_previews().clear()
        self._forget_thumbnail_renders()
        self.refresh_items()          # the stale badges are painted BY the items
        if self._auto_render and self.isVisible():
            self._auto_timer.start()

    def is_stale(self, frame) -> bool:
        return id(frame) in self._stale

    def _set_auto_render(self, on: bool) -> None:
        from PySide6.QtCore import QSettings
        self._auto_render = bool(on)
        QSettings().setValue("composer/auto_render", "1" if on else "0")
        if on:
            self._auto_render_stale()

    def _auto_render_stale(self) -> None:
        """Re-render the current sheet's stale (or never rendered) raster
        frames; vector frames keep their badge and wait for Update — their
        exact pass costs seconds on a real model."""
        self._auto_timer.stop()          # a pending auto pass is this one
        if not self._auto_render or not self.isVisible():
            return
        done = False
        previews = self._hybrid_previews()
        for f in list(self.comp.frames):
            if f.style == "vectorial":
                continue
            if (id(f) in previews and id(f) in self.render_cache
                    and not self._render_outgrown(f)):
                continue                # its quick picture waits for Update
            if (id(f) in self._stale or id(f) not in self.render_cache
                    or self._render_outgrown(f)):
                self._quick_render(f)
                done = True
        if done:
            self._rebuild_preserving_view_edit()
        else:
            self.canvas.update()

    def _render_outgrown(self, frame) -> bool:
        """The frame was resized since its render: the picture no longer
        has its size (#80, @pacaeiro: «each time I redimension the View I
        have to Update the View»)."""
        image = self.render_cache.get(id(frame))
        if image is None:
            return False
        w, h = frame.render_px(RENDER_DPI)
        return (image.width(), image.height()) != (w, h)

    def _on_history_change(self) -> None:
        self._mark_dirty()
        self._note_anchor_kinds()
        # Commands mutate the models; a rebuild keeps canvas and panel
        # honest. DEFERRED: the change may arrive mid mouse-release, and a
        # synchronous clear would destroy the item still handling the event.
        if getattr(self, "_pending_sel", None) is None:
            selected = self._selected_item()
            self._pending_sel = selected.model if selected else None
        QTimer.singleShot(0, self._rebuild_after_change)

    def _rebuild_after_change(self) -> None:
        self._rebuild_preserving_view_edit()
        if self._auto_render and any(self._render_outgrown(f)
                                     for f in self.comp.frames):
            self._auto_timer.start()
        if getattr(self, "_pending_sel", None) is not None:
            for it in self.canvas.items():
                if isinstance(it, _SheetItem) and it.model is self._pending_sel:
                    it.force_select()
                    break
        self._pending_sel = None

    def _own_view_bump(self, scene) -> None:
        """A frame's view-only bump (its scene's hidden objects in and
        out), counted as OURS like a sheet edit: taken for a model change,
        it made every frame stale, the re-render bumped again, and the
        sheet never stopped rendering — ~1.5 s passes for as long as it
        was open (final plaza, 19-11). Only when the composer had already
        seen the version before it: a real edit not yet reported must
        still reach :meth:`_on_model_version`."""
        before = scene.version
        known = (before == getattr(self, "_last_model_version", None)
                 or before == getattr(self, "_sheet_version", None)
                 or before in self.__dict__.get("_sheet_versions", ()))
        # Shown, not merely viewed: the caches of what the model draws key
        # on geometry_version, which a view bump does not move (20-11).
        getattr(scene, "bump_shown", scene.bump_view)()
        if known:
            own = self.__dict__.setdefault("_sheet_versions", set())
            own.add(scene.version)
            if len(own) > 256:
                own.difference_update(sorted(own)[:128])

    def _mark_dirty(self) -> None:
        scene = self._scene()
        scene.version += 1
        self._sheet_version = scene.version      # ours: not a model change
        # Every version WE produced, not just the last: the viewport reports
        # versions as it paints, and two sheet edits between two paints left
        # the first one looking like a model change — every frame went
        # stale, the snap sets were dropped and the exact hidden-line pass
        # ran again for each frame (~1 s per frame on the pole sheet): the
        # random freeze Marco felt while dragging labels (2026-09-07).
        own = self.__dict__.setdefault("_sheet_versions", set())
        own.add(scene.version)
        if len(own) > 256:
            own.difference_update(sorted(own)[:128])
        if hasattr(self._window, "set_dirty"):
            self._window.set_dirty()

    def _on_undo(self) -> None:
        self.history.undo()

    def _on_redo(self) -> None:
        self.history.redo()

    def _on_delete_item(self) -> None:
        from PySide6.QtWidgets import (QApplication, QAbstractSpinBox,
                                       QLineEdit, QPlainTextEdit)
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit, QAbstractSpinBox)) \
                or isinstance(focus, QComboBox):
            return                      # Delete belongs to the text field
        guides = [it for it in self.canvas.selectedItems()
                  if isinstance(it, GuideItem)]
        for g in guides:
            self.remove_guide(g.axis, g.mm)
        items = [it for it in self.canvas.selectedItems()
                 if isinstance(it, _SheetItem)]
        if not items:
            return
        if len(items) == 1:
            self.history.execute(RemoveItemCommand(self.comp, items[0].model))
            return
        self.history.execute(CompoundCommand(
            [RemoveItemCommand(self.comp, it.model) for it in items]))

    # ---- add items -----------------------------------------------------------
    def _on_add_frame(self) -> None:
        pw, ph = self.comp.page_size_mm()
        f = MarcoVista(x_mm=self.comp.margin_mm + 5 * len(self.comp.frames),
                       y_mm=self.comp.margin_mm + 5 * len(self.comp.frames),
                       w_mm=min(120.0, pw / 2), h_mm=min(90.0, ph / 2),
                       style=NEW_FRAME_STYLE)
        f.z = self._next_z()
        self.history.execute(AddItemCommand(self.comp, f))

    def _on_add_text(self) -> None:
        t = TextoItem(x_mm=self.comp.margin_mm + 4,
                      y_mm=self.comp.margin_mm + 4,
                      text=tr("Text"))
        t.z = self._next_z()
        self.history.execute(AddItemCommand(self.comp, t))

    def _on_add_image(self) -> None:
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Choose image…"), "",
            tr("Images (*.png *.jpg *.jpeg)"))
        if not path:
            return
        img = QImage(path)
        w_mm = 60.0
        h_mm = w_mm * (img.height() / img.width()) if img.width() else 40.0
        self.history.execute(AddItemCommand(self.comp, ImagenItem(
            x_mm=self.comp.margin_mm + 4, y_mm=self.comp.margin_mm + 4,
            w_mm=w_mm, h_mm=h_mm, path=path, z=self._next_z())))

    def _on_add_scalebar(self) -> None:
        n = self.comp.frames[0].scale_n if self.comp.frames else 100.0
        _pw, ph = self.comp.page_size_mm()
        self.history.execute(AddItemCommand(self.comp, BarraEscala(
            x_mm=self.comp.margin_mm + 4,
            y_mm=ph - self.comp.margin_mm - 12, scale_n=n,
            z=self._next_z())))

    def _on_add_cajetin(self) -> None:
        if self.comp.cajetin is not None:
            return
        c = self.comp.default_cajetin()
        default = self.default_cajetin_template_name()
        tpl = self.load_cajetin_template(default) if default else None
        if tpl:
            for k, v in tpl.items():
                setattr(c, k, v)
            pw, ph = self.comp.page_size_mm()      # keep it docked
            m = self.comp.margin_mm
            c.x_mm, c.y_mm = pw - m - c.w_mm, ph - m - c.h_mm
        c.set_field("fecha", datetime.date.today().strftime("%d/%m/%Y"))
        if self.comp.frames:
            f = self.comp.frames[0]
            c.set_field("escala", f"1:{f.scale_n:g}")
        c.z = self._next_z()
        self.history.execute(AddItemCommand(self.comp, c))

    # ---- property edits ------------------------------------------------------
    #: The data of the scale list's «Custom…» entry.
    _CUSTOM_SCALE = "custom"

    def _scale_options(self) -> list:
        """1:N presets plus the scales this document has collected (those
        an imperial entry already offers are listed there instead)."""
        custom = getattr(self._scene(), "custom_scales", None) or []
        imperial = [n for _l, n in IMPERIAL_SCALES]
        return sorted(set(float(n) for n in COMMON_SCALES)
                      | {float(n) for n in custom
                         if not any(abs(float(n) - k) < 1e-6
                                    for k in imperial)})

    def _known_scale(self, n: float) -> bool:
        return any(abs(n - k) < 1e-6 for k in self._scale_options()) or \
            any(abs(n - k) < 1e-6 for _l, k in IMPERIAL_SCALES)

    def _reload_scale_options(self) -> None:
        """Metric 1:N, then the imperial scales (#1799), then «Custom…»,
        which asks for any other one — typing it in the box works too,
        but nothing said so (#1479)."""
        combo = self.scale_combo
        combo.blockSignals(True)
        current = combo.currentText()
        combo.clear()
        for n in self._scale_options():
            combo.addItem(format_scale(n), float(n))
        combo.insertSeparator(combo.count())
        for label, n in IMPERIAL_SCALES:
            combo.addItem(label, float(n))
            combo.setItemData(combo.count() - 1, format_scale(n),
                              Qt.ToolTipRole)
        combo.insertSeparator(combo.count())
        combo.addItem(tr("Custom scale…"), self._CUSTOM_SCALE)
        if current and current != tr("Custom scale…"):
            combo.setCurrentText(current)
        combo.blockSignals(False)

    def _show_scale(self, n: float) -> None:
        """Put the scale ``n`` in the box: its entry in the list when it has
        one (an imperial scale reads as such), else ``1:N`` typed in."""
        combo = self.scale_combo
        for i in range(combo.count()):
            d = combo.itemData(i)
            if isinstance(d, float) and abs(d - float(n)) < 1e-6:
                combo.setCurrentIndex(i)
                if combo.currentText() != combo.itemText(i):
                    combo.setCurrentText(combo.itemText(i))
                return
        combo.setCurrentText(format_scale(n))

    def _frame_scale_now(self) -> float:
        item = self._selected_item()
        if isinstance(item, FrameItem):
            return float(item.model.scale_n)
        return 100.0

    def _ask_custom_scale(self, current: float) -> Optional[float]:
        """The scale the user types in the «Custom…» dialog, or None."""
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self, tr("Custom scale"),
            tr("Scale (1:N, N:1 or 1/4\" = 1'-0\"):"),
            text=format_scale(current))
        if not ok:
            return None
        n = parse_scale(text, -1.0)
        return n if n > 0 else None

    def _on_scale_activated(self, index: int) -> None:
        """«Custom…» picked: ask for the scale, then take it as if typed."""
        if self.scale_combo.itemData(index) != self._CUSTOM_SCALE:
            return
        before = self._frame_scale_now()
        n = self._ask_custom_scale(before)
        if n is None:
            self.scale_combo.blockSignals(True)
            self._show_scale(before)
            self.scale_combo.blockSignals(False)
            return
        self._show_scale(n)
        self._on_scale_committed()

    def _on_scale_committed(self) -> None:
        """Enter / focus-out on the scale box: remember a new 1:N in the
        document (not only the presets; here a project's odd
        scale, say 1:75, is one click away on the next frame)."""
        n = round(self._current_scale_n(), 3)
        if self._known_scale(n):
            return
        scales = getattr(self._scene(), "custom_scales", None)
        if scales is None:
            return
        scales.append(n)
        self._mark_dirty()
        self._reload_scale_options()

    def _current_scale_n(self) -> float:
        text = self.scale_combo.currentText()
        if text == tr("Custom scale…"):          # asking: the frame keeps its own
            return self._frame_scale_now()
        return parse_scale(text, 100.0)

    def _sync_paper_panel(self) -> None:
        """The Paper row, the custom size and Landscape as the sheet has
        them (no signals: showing is not editing)."""
        c = self.comp
        idx = self.paper_combo.findData(c.paper)
        if idx < 0:
            idx = self.paper_combo.findData("A4")
        custom = c.paper == CUSTOM_PAPER
        pw, ph = c.page_size_mm()
        for w, call in ((self.paper_combo, lambda: self.paper_combo.setCurrentIndex(idx)),
                        (self.landscape_check, lambda: self.landscape_check.setChecked(bool(c.landscape))),
                        (self.paper_w_spin, lambda: self.paper_w_spin.setValue(pw)),
                        (self.paper_h_spin, lambda: self.paper_h_spin.setValue(ph))):
            w.blockSignals(True)
            try:
                call()
            finally:
                w.blockSignals(False)
        self._paper_form.setRowVisible(self._paper_size_row, custom)

    def _on_page_changed(self, *_a) -> None:
        if self._updating:
            return
        key = self.paper_combo.currentData()
        if key is None:                      # a separator, never a paper
            return
        if key == CUSTOM_PAPER and self.comp.paper != CUSTOM_PAPER:
            # Start from the paper the sheet had: switching to a custom
            # size changes nothing on the page until a size is typed.
            self.comp.paper_w_mm, self.comp.paper_h_mm = \
                self.comp.paper_size_mm()
        self.comp.paper = key
        self.comp.landscape = self.landscape_check.isChecked()
        self._mark_dirty()
        self._rebuild_canvas()

    def _on_custom_paper_changed(self, *_a) -> None:
        """Width × height typed for a custom paper, as the page lies on the
        screen (the wider side across turns Landscape on)."""
        if self._updating or self.comp.paper != CUSTOM_PAPER:
            return
        self.comp.set_custom_page_mm(self.paper_w_spin.value(),
                                     self.paper_h_spin.value())
        self._mark_dirty()
        self._rebuild_canvas()

    def _on_border_changed(self, *_a) -> None:
        if self._updating:
            return
        self.comp.border = self.border_check.isChecked()
        self.comp.border_mm = self.border_mm.value()
        self.comp.border_radius_mm = self.border_radius.value()
        self.comp.border_style = self.border_style.currentData() or "single"
        self._mark_dirty()
        self._rebuild_canvas()

    def _on_pick_border_color(self) -> None:
        col = get_color(QColor(self.comp.border_color), self,
                                    tr("Border colour"))
        if col.isValid():
            self.comp.border_color = col.name()
            self.border_color_btn.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")
            self._mark_dirty()
            self._rebuild_canvas()

    def _sync_border_panel(self) -> None:
        self._updating = True
        try:
            c = self.comp
            self.border_check.setChecked(bool(getattr(c, "border", False)))
            self.border_mm.setValue(float(getattr(c, "border_mm", 0.5)))
            self.border_radius.setValue(
                float(getattr(c, "border_radius_mm", 0.0)))
            sidx = self.border_style.findData(
                getattr(c, "border_style", "single") or "single")
            self.border_style.setCurrentIndex(max(sidx, 0))
            self.border_color_btn.setStyleSheet(
                f"background: {getattr(c, 'border_color', '#1e242c')};")
        finally:
            self._updating = False

    def _document_length_style(self) -> dict:
        """Unit and precision a new sheet annotation is born with: the
        document's, the same pair the model's dimensions follow."""
        from core.units import model_units_of
        try:
            scene = self._scene()
        except AttributeError:
            scene = None
        chosen = model_units_of(scene)
        return {"units": chosen["length"],
                "decimals": int(chosen["precision"])}

    def _document_shows_unit(self) -> bool:
        """Whether a new sheet cota is born with its unit symbol: what the
        document's dimension style says, so «1.30» on the model is «1.30»
        on the sheet too (#374, #637). Each cota can still change it."""
        try:
            style = self._scene().dimension_style or {}
        except AttributeError:
            return True
        return bool(style.get("show_unit", True))

    def dimension_norma(self) -> str:
        """The drafting standard the DOCUMENT's dimensions obey — ``"iso"``
        (the default, and so UNE) or ``"din"`` (German/Japanese). It lives
        in ``scene.dimension_style`` so it travels in the .igz with the
        drawing instead of following the machine (Marco, 2026-09-17).
        Nothing reads it yet: only ISO is on the menu for now, and a new
        cota is born ``above`` regardless (Marco, 2026-09-20)."""
        try:
            style = self._window.viewport.scene.dimension_style or {}
        except AttributeError:
            return "iso"
        return str(style.get("norma", "iso") or "iso")

    # ---- arrange / lock ------------------------------------------------------
    def _next_z(self) -> float:
        """z for a NEW item: on top of everything already on the sheet."""
        zs = [getattr(m, "z", 0.0) for m in self.comp.all_items()]
        return (max(zs) + 1.0) if zs else 0.0

    def _normalize_z(self) -> None:
        """Re-number z as 0..N-1 in the current visual order — a visual
        no-op that gives the step operations clean integer neighbours."""
        for i, m in enumerate(sorted(self.comp.all_items(),
                                     key=lambda m: getattr(m, "z", 0.0))):
            m.z = float(i)

    def z_shift(self, item: "_SheetItem", op: str) -> None:
        """QGIS-style arrange: front / raise / lower / back, one undo step."""
        self._normalize_z()
        order = sorted(self.comp.all_items(),
                       key=lambda m: getattr(m, "z", 0.0))
        model = item.model
        # identity, not ==: dataclasses compare by value and two identical
        # items (say, two fresh text blocks) must not alias each other
        idx = next(i for i, m in enumerate(order) if m is model)
        if op == "front" and idx < len(order) - 1:
            new = order[-1].z + 1.0
        elif op == "back" and idx > 0:
            new = order[0].z - 1.0
        elif op == "raise" and idx < len(order) - 1:
            new = order[idx + 1].z + 0.5
        elif op == "lower" and idx > 0:
            new = order[idx - 1].z - 0.5
        else:
            return                          # already at that end
        self._pending_sel = model           # keep it selected after rebuild
        self.history.execute(EditItemCommand(model, {"z": new}))

    def toggle_lock(self, item: "_SheetItem") -> None:
        self._pending_sel = item.model
        self.history.execute(EditItemCommand(
            item.model,
            {"locked": not getattr(item.model, "locked", False)}))

    def _panel_edit(self, item: "_SheetItem", changes: dict) -> list:
        """A live property edit from the panel: one coalesced undo step,
        repainting just the touched items (no canvas rebuild mid-typing).
        Returns the OTHER selected items the edit also went to."""
        model = item.model
        changed = {k: v for k, v in changes.items()
                   if getattr(model, k) != v}
        if not changed:
            return []
        # The panel shows ONE item, but what the user changed there goes to
        # every selected item of its kind: several cotas selected, the unit
        # set to m, all of them in m (Marco, 24-09: «solo una nomas cambia
        # las demás no»). Only the fields that changed — each keeps its own
        # text, place and the rest.
        others = [it for it in self.canvas.selectedItems()
                  if isinstance(it, _SheetItem) and it is not item
                  and type(it.model) is type(model)
                  and all(hasattr(it.model, k) for k in changed)]
        item.prepareGeometryChange()
        for it in others:
            it.prepareGeometryChange()
        if others:
            cmd = CompoundCommand(
                [EditItemCommand(model, changes)]
                + [EditItemCommand(it.model, changed) for it in others])
        else:
            cmd = EditItemCommand(model, changes)
        self.history.execute(cmd, notify=False, coalesce=True)
        self._mark_dirty()
        item.update()
        for it in others:
            it.update()
        if "campos" in changed and isinstance(model, Cajetin):
            self.refresh_items()             # any text may read these rows
        return others

    def _on_frame_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, FrameItem):
            return
        changes = {
            "view_key": self.view_combo.currentData() or "__current__",
            "scale_n": self._current_scale_n(),
            "w_mm": self.fw_spin.value(),
            "h_mm": self.fh_spin.value(),
            "style": self.style_combo.currentData() or "sombreado",
            "paper_bg": self.paper_bg_check.isChecked(),
            "hybrid": self.hybrid_check.isChecked(),
            "show_title": self.title_check.isChecked(),
            "annotations": self.annot_check.isChecked(),
            "annot_text_mm": self.annot_mm_spin.value(),
            "km_marks": self.km_check.isChecked(),
            "km_step_m": float(self.km_step_spin.value()),
            "grid_m": float(self.grid_spin.value()),
            "section_marks": self.secmark_check.isChecked(),
            "border": self.frame_border_check.isChecked(),
            "border_mm": self.frame_border_mm.value(),
            "shadows": {"model": None, "on": True, "off": False}.get(
                self.shadow_combo.currentData(), None),
            "sun_hour": (None if self.sun_hour_spin.value() <= 0.0
                         else float(self.sun_hour_spin.value()))}
        m = item.model
        if changes["view_key"] != m.view_key:
            # A new source is a new camera: the in-place view edits (orbit,
            # pan, zoom inside the frame) belonged to the old one and would
            # override the scene just picked, so the picture never changed
            # (Marco, 2026-09-08: «la escena 1 como que no me actualiza la
            # vista»).
            changes.update({"cam_target": None, "cam_yaw": None,
                            "cam_pitch": None, "cam_distance": None})
        # The title and the border are paint-only: a vector frame keeps its
        # drawing instead of going blank until the next Update. The paper
        # overlay's own switches only redo the overlay (cheap).
        paint_only = {"show_title", "border", "border_mm"}
        annot_only = {"annotations", "annot_text_mm", "km_marks",
                      "km_step_m", "section_marks"}
        paint_only = paint_only | {"grid_m"}
        changed = {k for k, v in changes.items() if getattr(m, k) != v}
        others = self._panel_edit(item, changes)
        for fm in [m] + [it.model for it in others]:
            if changed - paint_only - annot_only:
                self._forget_frame(fm)
            elif changed & annot_only:
                try:
                    self.annot_cache[id(fm)] = self.compute_annotations(fm)
                except Exception:  # noqa: BLE001 — a stub viewport in tests
                    self.annot_cache.pop(id(fm), None)
        self._sync_vector_widgets(m)
        self._sync_title_widgets(m)
        if "hybrid" in changed and self.frame_is_hybrid(m):
            # Asked for by hand: draw it whole now, as Update would.
            self.render_frame(m)
            item.update()
        self.refresh_items()                 # bound scale labels re-read {escala}
        if (self._auto_render and self.isVisible()
                and changed - paint_only - annot_only):
            # The picture was dropped above: let the auto pass bring the
            # raster frames back on its own instead of asking for a manual
            # Update after every panel edit (#80).
            self._auto_timer.start()

    def _on_frame_perspective(self, *_a) -> None:
        """The perspective switch and its lens. Turning it ON seeds the eye
        from the frame's scene (or fits the model) so the view opens looking
        at something instead of from inside a wall; turning it OFF leaves
        the distance stored, so flipping back and forth does not lose the
        walk the user already did."""
        item = self._selected_item()
        if self._updating or not isinstance(item, FrameItem):
            return
        frame = item.model
        on = self.persp_check.isChecked()
        fov = float(self.fov_spin.value())
        changes = {"perspective": on, "cam_fov": fov}
        if on and getattr(frame, "cam_distance", None) is None:
            changes["cam_distance"] = round(self._seed_eye_distance(frame), 4)
        if all(getattr(frame, k) == v for k, v in changes.items()):
            return
        self._panel_edit(item, changes)
        self._sync_perspective_widgets(frame)
        self._sync_vector_widgets(frame)
        self._forget_frame(frame)
        self.render_frame(frame)
        self.refresh_items()                 # the «SIN ESCALA» label follows
        self._rebuild_canvas()

    def _seed_eye_distance(self, frame) -> float:
        """Where the eye stands the first time a frame turns perspective:
        the bound scene's own distance if it has one, else a fit to the
        model."""
        from core.composition import fit_distance_for_scene
        scene = self._scene()
        if frame.view_key.startswith("scene:"):
            name = frame.view_key[6:]
            sv = next((v for v in getattr(scene, "saved_views", [])
                       if v.name == name), None)
            if sv is not None and getattr(sv, "distance", None):
                return float(sv.distance)
        fov = float(getattr(frame, "cam_fov", None) or self.fov_spin.value())
        return fit_distance_for_scene(scene, fov)

    def _sync_perspective_widgets(self, frame) -> None:
        """A perspective frame has a lens instead of a scale, and the exact
        hidden-line pass cannot draw it (it projects in parallel)."""
        on = self.frame_is_perspective(frame)
        self.scale_combo.setEnabled(not on)
        for w in (self.fov_spin,):
            w.setEnabled(on)
        # The scale-bound overlays measure paper millimetres per metre —
        # a perspective frame has no single one, so they step aside.
        for w in (self.grid_spin, self.km_check, self.km_step_spin,
                  self.secmark_check):
            w.setEnabled(not on)
        vidx = self.style_combo.findData("vectorial")
        model = self.style_combo.model()
        if vidx >= 0 and model is not None:
            entry = model.item(vidx)
            if entry is not None:
                entry.setEnabled(not on)
        form = getattr(self, "_frame_form", None)
        if form is not None:
            for r in getattr(self, "_persp_rows", []):
                form.setRowVisible(r, on)

    def _on_frame_rotation(self, *_a) -> None:
        """The view's turn, from the panel: apply it and refill the frame
        right away (turning a plan is done by eye, and a raster frame that
        blanked until the next Update would make it guesswork). A vector
        frame keeps the Update rule — its exact pass costs seconds."""
        item = self._selected_item()
        if self._updating or not isinstance(item, FrameItem):
            return
        deg = round(float(self.rot_spin.value()), 3)
        if deg == round(float(getattr(item.model, "rot_deg", 0.0) or 0.0), 3):
            return
        self._panel_edit(item, {"rot_deg": deg})
        self._after_view_edit(item)
        self._rebuild_canvas()               # anchored cotas turn along

    def _sync_vector_widgets(self, frame) -> None:
        """The cut pen and the poché only mean something to the vector
        style; the edge and profile pens serve every style (a raster frame
        renders its lines that thick)."""
        on = frame.style == "vectorial" or self.frame_is_hybrid(frame)
        self.hybrid_check.setEnabled(frame.style != "vectorial"
                                     and not self.frame_is_perspective(frame))
        for w in (self.pen_cut_spin, self.pen_hatch_spin,
                  self.profiles_check, self.hidden_check,
                  self.cut_fill_combo, self.cut_fill_btn,
                  self.cut_fill_layers_check, self.cut_hatch_spin):
            w.setEnabled(on)
        for w in (self.pen_profile_spin, self.pen_edge_spin):
            w.setEnabled(True)
        form = getattr(self, "_frame_form", None)
        if form is not None:
            raster_rows = set(getattr(self, "_pen_rows_raster", []))
            for r in getattr(self, "_pen_rows", []):
                form.setRowVisible(r, on or r in raster_rows)

    @staticmethod
    def _title_source_of(frame) -> str:
        """The title source the panel shows: a frame from before the
        field (``""``) reads as custom text when it has some, else as the
        view's name — what it draws."""
        source = getattr(frame, "title_source", "") or ""
        if source in ("name", "path", "custom"):
            return source
        return "custom" if (getattr(frame, "title_text", "") or "") else "name"

    def _show_title_source(self, frame) -> None:
        """Fill the title-source and path widgets from ``frame``
        (called with ``self._updating`` set)."""
        self.title_source_combo.setCurrentIndex(max(
            self.title_source_combo.findData(self._title_source_of(frame)), 0))
        sep = getattr(frame, "title_path_sep", " / ")
        sep = " / " if sep is None or sep == "" else sep
        idx = self.title_sep_combo.findData(sep)
        if idx >= 0:
            self.title_sep_combo.setCurrentIndex(idx)
        else:
            self.title_sep_combo.setEditText(sep.strip() or sep)
        self.title_levels_spin.setValue(
            int(getattr(frame, "title_path_levels", 0) or 0))
        self.title_strip_check.setChecked(
            bool(getattr(frame, "title_path_strip", False)))

    def _title_sep(self) -> str:
        """The separator the combo holds: a listed one as stored (with its
        spaces), a typed one padded with a space on each side."""
        text = self.title_sep_combo.currentText()
        idx = self.title_sep_combo.findText(text)
        if idx >= 0:
            return self.title_sep_combo.itemData(idx) or " / "
        return f" {text.strip()} " if text.strip() else " / "

    def _sync_title_widgets(self, frame) -> None:
        """Alignment and position mean nothing to the vertical bar; the
        path rows show only while the title is the path, and the title
        text is typed only for a custom title."""
        on = bool(getattr(frame, "show_title", False))
        bar = (getattr(frame, "title_style", "layout") or "layout") == "bar"
        source = self._title_source_of(frame)
        for w in (self.title_style_combo, self.title_source_combo,
                  self.title_sub_edit, self.title_number_edit,
                  self.title_sheet_edit, self.title_scale_check,
                  self.title_mm_spin, self.title_sep_combo,
                  self.title_levels_spin, self.title_strip_check):
            w.setEnabled(on)
        self.title_text_edit.setEnabled(on and source == "custom")
        self.title_align_combo.setEnabled(on and not bar)
        self.title_pos_combo.setEnabled(on and not bar)
        form = getattr(self, "_frame_form", None)
        if form is not None:
            for r in getattr(self, "_title_rows", []):
                form.setRowVisible(r, on)
            for r in getattr(self, "_title_path_rows", []):
                form.setRowVisible(r, on and source == "path")

    def _on_frame_title(self, *_a) -> None:
        """The title is paint-only: no render or hidden-line pass to redo,
        just the item's box (the title may grow it) and a repaint."""
        item = self._selected_item()
        if self._updating or not isinstance(item, FrameItem):
            return
        self._panel_edit(item, {
            "title_style": self.title_style_combo.currentData() or "layout",
            "title_source": self.title_source_combo.currentData() or "name",
            "title_path_sep": self._title_sep(),
            "title_path_levels": int(self.title_levels_spin.value()),
            "title_path_strip": self.title_strip_check.isChecked(),
            "title_text": self.title_text_edit.text(),
            "title_subtitle": self.title_sub_edit.text(),
            "title_number": self.title_number_edit.text(),
            "title_sheet": self.title_sheet_edit.text(),
            "title_scale": self.title_scale_check.isChecked(),
            "title_align": self.title_align_combo.currentData() or "left",
            "title_pos": self.title_pos_combo.currentData() or "below",
            "title_mm": float(self.title_mm_spin.value())})
        self._sync_title_widgets(item.model)
        item.update()

    def _on_frame_pens(self, *_a) -> None:
        """Pen widths and poché repaint from the cached drawing; only the
        profiles toggle and switching the fill on/off recompute it (they
        change what the hidden-line pass classifies and collects)."""
        item = self._selected_item()
        if self._updating or not isinstance(item, FrameItem):
            return
        m = item.model
        changes = {
            "pen_cut_mm": float(self.pen_cut_spin.value()),
            "pen_hatch_mm": float(self.pen_hatch_spin.value()),
            "pen_profile_mm": float(self.pen_profile_spin.value()),
            "pen_edge_mm": float(self.pen_edge_spin.value()),
            "profiles": self.profiles_check.isChecked(),
            "hidden_lines": self.hidden_check.isChecked(),
            "layer_colours": self.layer_colours_check.isChecked(),
            "cut_fill": self.cut_fill_combo.currentData() or "solid",
            "cut_fill_by_layer": self.cut_fill_layers_check.isChecked(),
            "cut_hatch_mm": float(self.cut_hatch_spin.value())}
        recompute = (changes["profiles"] != getattr(m, "profiles", True)
                     or changes["hidden_lines"] != getattr(m, "hidden_lines",
                                                           False)
                     or changes["layer_colours"] != getattr(m, "layer_colours",
                                                            False)
                     or changes["cut_fill_by_layer"]
                     != getattr(m, "cut_fill_by_layer", False)
                     or ((changes["cut_fill"] == "none")
                         != (getattr(m, "cut_fill", "solid") == "none")))
        # A raster frame bakes the edge / profile pens into its pixels.
        rerender = (m.style != "vectorial" and (
            changes["pen_edge_mm"] != getattr(m, "pen_edge_mm", 0.18)
            or changes["pen_profile_mm"] != getattr(m, "pen_profile_mm",
                                                     0.35)))
        self._panel_edit(item, changes)
        lines = m.style == "vectorial" or self.frame_is_hybrid(m)
        if (recompute and lines) or rerender:
            self._forget_frame(m)
            self.render_frame(m)
        item.update()

    def _on_text_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, TextItem):
            return
        self._panel_edit(item, {
            "text": self.text_edit.toPlainText(),
            "size_pt": self.text_size.value(),
            "bold": self.text_bold.isChecked(),
            "italic": self.text_italic.isChecked(),
            "underline": self.text_underline.isChecked()})

    def _on_text_family(self, font) -> None:
        # Its own step: the combo settles on the nearest installed family
        # while syncing, so folding it into _on_text_props would rewrite
        # the stored family on every unrelated edit.
        item = self._selected_item()
        if self._updating or not isinstance(item, TextItem):
            return
        self._panel_edit(item, {"family": font.family()})

    def _on_text_align(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, TextItem):
            return
        self._panel_edit(item, {"align": self.text_align.currentData()
                                or "left"})

    def _on_pick_image(self) -> None:
        item = self._selected_item()
        if not isinstance(item, ImageItem):
            return
        path, _ = file_dialogs.getOpenFileName(
            self, tr("Choose image…"), "",
            tr("Images (*.png *.jpg *.jpeg)"))
        if not path:
            return
        self.history.execute(EditItemCommand(item.model, {"path": path}))

    def _cajetin_table_rows(self) -> list:
        rows = []
        for i in range(self.caj_table.rowCount()):
            label = self.caj_table.item(i, 0)
            value = self.caj_table.item(i, 1)
            rows.append([label.text() if label else "",
                         value.text() if value else ""])
        return rows

    def _on_cajetin_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CajetinItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "campos": self._cajetin_table_rows(),
            "w_mm": self.caj_w.value(),
            "h_mm": self.caj_h.value(),
            "columns": int(self.caj_columns.value()),
            "border_mm": self.caj_border.value(),
            "line_mm": self.caj_line.value(),
            "label_mm": self.caj_label_mm.value(),
            "layout": self.caj_layout.currentData() or "grid",
            "corner": self.caj_corner.currentData() or "square",
            "radius_mm": self.caj_radius.value(),
            "double_border": self.caj_double.isChecked()})
        self._sync_cajetin_design_combo(item.model)

    def _sync_cajetin_design_combo(self, c) -> None:
        was = self._updating
        self._updating = True
        key = c.design_key() if hasattr(c, "design_key") else ""
        self.caj_design.setCurrentIndex(
            max(0, self.caj_design.findData(key)) if key else 0)
        self._updating = was

    def _on_cajetin_fill_toggled(self, on: bool) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CajetinItem):
            return
        last = getattr(self, "_last_cajetin_fill", "#e9ecf0")
        item.prepareGeometryChange()
        self._panel_edit(item, {"fill_color": last if on else ""})
        self.caj_fill_btn.setStyleSheet(f"QAbstractButton {{ background: {last}; }}" if on else "")
        self._sync_cajetin_design_combo(item.model)

    def _on_cajetin_design(self, *_a) -> None:
        """A built-in look keeps the rows and the size; a saved title block
        brings its rows, size and look."""
        from core.composition import CAJETIN_DESIGN_BASE, CAJETIN_DESIGNS
        item = self._selected_item()
        if self._updating or not isinstance(item, CajetinItem):
            return
        data = self.caj_design.currentData()
        if not data:
            return
        if str(data).startswith("tpl:"):
            self.apply_cajetin_template(item, str(data)[4:])
            return
        fields = next((dict(CAJETIN_DESIGN_BASE, **f)
                       for k, _l, f in CAJETIN_DESIGNS if k == data), None)
        if fields is None:
            return
        item.prepareGeometryChange()
        self._panel_edit(item, fields)
        self.on_selection_changed()

    # ---- Title-block templates (the user's own designs) ----------------------
    @staticmethod
    def cajetin_templates_dir():
        from pathlib import Path
        from PySide6.QtCore import QStandardPaths
        base = (QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
                or str(Path.home() / ".ingetrazo"))
        d = Path(base) / "cajetines"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def cajetin_template_names(self) -> list:
        try:
            return sorted(p.stem for p in self.cajetin_templates_dir().glob("*.json"))
        except OSError:
            return []

    def save_cajetin_template(self, name: str, cajetin):
        """Write a title block (rows, size, look — not its place) as a
        reusable template."""
        import json
        name = (name or "").strip()
        if not name:
            return None
        safe = "".join(ch if ch not in '/\\:*?"<>|' else "_" for ch in name)
        path = self.cajetin_templates_dir() / f"{safe}.json"
        d = cajetin.template_dict()
        d["name"] = name
        path.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return path

    def load_cajetin_template(self, name: str):
        """The template's fields, restricted to what a Cajetin has."""
        import json
        from dataclasses import fields as _fields
        path = self.cajetin_templates_dir() / f"{name}.json"
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        allowed = {f.name for f in _fields(Cajetin)} - {
            "x_mm", "y_mm", "z", "locked", "group_id"}
        d = {k: v for k, v in raw.items() if k in allowed}
        if "campos" in d:
            d["campos"] = [[str(r[0]), str(r[1])] for r in d["campos"]
                           if isinstance(r, (list, tuple)) and len(r) >= 2]
        return d or None

    def apply_cajetin_template(self, item, name: str) -> bool:
        d = self.load_cajetin_template(name)
        if d is None or not isinstance(item, CajetinItem):
            return False
        item.prepareGeometryChange()
        self._panel_edit(item, d)
        self.on_selection_changed()
        return True

    @staticmethod
    def default_cajetin_template_name():
        from PySide6.QtCore import QSettings
        name = str(QSettings().value("composer/default_cajetin", "") or "")
        return name or None

    @staticmethod
    def set_default_cajetin_template(name) -> None:
        from PySide6.QtCore import QSettings
        QSettings().setValue("composer/default_cajetin", name or "")

    def _on_cajetin_templates_menu(self) -> None:
        from PySide6.QtWidgets import QInputDialog, QMenu
        from PySide6.QtGui import QCursor
        from core.desktop_open import open_url
        item = self._selected_item()
        have = isinstance(item, CajetinItem)
        menu = QMenu(self)
        save = menu.addAction(tr("Save this title block as a template…"))
        save.setEnabled(have)
        names = self.cajetin_template_names()
        apply_menu = menu.addMenu(tr("Apply template"))
        apply_acts = {apply_menu.addAction(n): n for n in names}
        apply_menu.setEnabled(bool(names) and have)
        def_menu = menu.addMenu(tr("Default for new title blocks"))
        current = self.default_cajetin_template_name()
        none_act = def_menu.addAction(tr("(none — the classic block)"))
        none_act.setCheckable(True)
        none_act.setChecked(not current)
        def_acts = {}
        for n in names:
            a = def_menu.addAction(n)
            a.setCheckable(True)
            a.setChecked(n == current)
            def_acts[a] = n
        del_menu = menu.addMenu(tr("Delete template"))
        del_acts = {del_menu.addAction(n): n for n in names}
        del_menu.setEnabled(bool(names))
        menu.addSeparator()
        folder = menu.addAction(tr("Open the title blocks folder"))
        chosen = menu.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen is save:
            name, ok = _prompts.get_text(
                self, tr("Save template"), tr("Template name:"),
                text=tr("My title block"))
            if ok and name.strip():
                self.save_cajetin_template(name, item.model)
                self._reload_cajetin_designs()
                self._sync_cajetin_design_combo(item.model)
                self.statusBar().showMessage(tr(
                    "Title block template saved: {name}",
                    name=name.strip()), 4000)
        elif chosen in apply_acts:
            self.apply_cajetin_template(item, apply_acts[chosen])
        elif chosen is none_act:
            self.set_default_cajetin_template(None)
        elif chosen in def_acts:
            self.set_default_cajetin_template(def_acts[chosen])
        elif chosen in del_acts:
            try:
                (self.cajetin_templates_dir()
                 / f"{del_acts[chosen]}.json").unlink()
            except OSError:
                pass
            if self.default_cajetin_template_name() == del_acts[chosen]:
                self.set_default_cajetin_template(None)
            self._reload_cajetin_designs()
            if have:
                self._sync_cajetin_design_combo(item.model)
        elif chosen is folder:
            open_url(self.cajetin_templates_dir())

    def _on_cajetin_add_row(self) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CajetinItem):
            return
        rows = self._cajetin_table_rows() + [[tr("FIELD"), ""]]
        self._panel_edit(item, {"campos": rows})
        self.on_selection_changed()          # refresh the table

    def _on_cajetin_del_row(self) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CajetinItem):
            return
        rows = self._cajetin_table_rows()
        if len(rows) <= 1:
            return                           # a title block keeps one row
        idx = self.caj_table.currentRow()
        rows.pop(idx if 0 <= idx < len(rows) else len(rows) - 1)
        self._panel_edit(item, {"campos": rows})
        self.on_selection_changed()

    def _on_text_bg_toggled(self, on: bool) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, TextItem):
            return
        last = getattr(self, "_last_text_bg", "#ffffff")
        item.prepareGeometryChange()
        self._panel_edit(item, {"bg_color": last if on else ""})
        self.text_bg_btn.setStyleSheet(
            f"background: {last};" if on else "")

    def _on_pick_text_bg(self) -> None:
        item = self._selected_item()
        if not isinstance(item, TextItem):
            return
        current = item.model.bg_color or getattr(self, "_last_text_bg",
                                                 "#ffffff")
        col = get_color(QColor(current), self,
                                    tr("Background colour"))
        if col.isValid():
            self._last_text_bg = col.name()
            item.prepareGeometryChange()
            self._panel_edit(item, {"bg_color": col.name()})
            self._updating = True
            self.text_bg_check.setChecked(True)
            self._updating = False
            self.text_bg_btn.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")

    def _on_pick_text_color(self) -> None:
        item = self._selected_item()
        if not isinstance(item, TextItem):
            return
        col = get_color(QColor(item.model.color), self,
                                    tr("Colour"))
        if col.isValid():
            self._panel_edit(item, {"color": col.name()})
            self.text_color_btn.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")

    def _on_norte_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, NorteItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {"size_mm": self.norte_size.value(),
                                "angle_deg": self.norte_angle.value()})

    def _on_leyenda_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, LeyendaItem):
            return
        self._panel_edit(item, {"title": self.ley_title.text()})

    def _on_leyenda_refresh(self) -> None:
        """Re-read the model's layers. A legend never edited takes them as
        it always did; an edited one keeps the rows the user touched and
        his own rows, refreshes the others and gains the new layers at the
        end (see ``refreshed_legend_entries``)."""
        item = self._selected_item()
        if not isinstance(item, LeyendaItem):
            return
        item.prepareGeometryChange()
        from core.composition import refreshed_legend_entries
        from core.layers import legend_rows
        rows, swatches = legend_rows(self._scene())
        changes = {"rows": rows, "swatches": swatches}
        if item.model.entries is None:
            self._panel_edit(item, changes)
        else:
            # this legend's own rows: not copied to other selected legends
            changes["entries"] = refreshed_legend_entries(
                item.model.entries, rows, swatches)
            self.history.execute(EditItemCommand(item.model, changes),
                                 notify=False)
            self._mark_dirty()
            item.update()
        self._ley_reload(item.model)

    # ---- legend rows (Marco, 19-11) -----------------------------------------
    def _ley_item(self) -> Optional["LeyendaItem"]:
        item = self._selected_item()
        return item if isinstance(item, LeyendaItem) else None

    def _ley_set_entries(self, item: "LeyendaItem", entries: list,
                         row: Optional[int] = None) -> None:
        """One undo step per row edit — never coalesced: an added row and
        its retyping are two steps, as they were two actions."""
        item.prepareGeometryChange()
        self.history.execute(EditItemCommand(item.model,
                                             {"entries": entries}),
                             notify=False)
        self._mark_dirty()
        item.update()
        self._ley_reload(item.model, row)

    def _ley_current(self):
        """(item, entries, row) of the legend row selected in the panel, or
        None. ``entries`` is a fresh copy to edit and hand back."""
        from core.composition import legend_entries
        item = self._ley_item()
        if item is None:
            return None
        entries = legend_entries(item.model)
        row = self.ley_rows.currentRow()
        if not 0 <= row < len(entries):
            return None
        return item, entries, row

    def _ley_reload(self, model, row: Optional[int] = None) -> None:
        """Fill the rows list and the selected row's editors."""
        from PySide6.QtWidgets import QListWidgetItem
        from core.composition import legend_entries
        entries = legend_entries(model)
        if row is None:
            row = getattr(self, "_ley_row", 0)
        row = max(0, min(int(row), len(entries) - 1))
        was = self._updating
        self._updating = True
        try:
            self.ley_rows.clear()
            for e in entries:
                it = QListWidgetItem(self._ley_icon(e),
                                     str(e.get("label", "")))
                layer = e.get("layer", "") or ""
                it.setToolTip(tr("Layer: {name}", name=layer) if layer
                              else tr("Own row (no layer)"))
                self.ley_rows.addItem(it)
            if entries:
                self.ley_rows.setCurrentRow(row)
        finally:
            self._updating = was
        self._ley_row = row
        self._ley_sync_row(entries[row] if entries else None)

    def _ley_icon(self, entry: dict):
        from PySide6.QtGui import QIcon, QPixmap
        pm = QPixmap(24, 16)
        pm.fill(QColor(255, 255, 255))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(4.0, 4.0)
        paint_legend_sample(p, entry, QRectF(0.5, 0.6, 5.0, 2.8))
        p.end()
        return QIcon(pm)

    def _ley_sync_row(self, entry: Optional[dict]) -> None:
        from views.layers_panel import LayersPanel
        on = entry is not None
        for wdg in (self.ley_label, self.ley_color_btn, self.ley_symbol,
                    self.ley_linetype, self.ley_del_btn, self.ley_up_btn,
                    self.ley_down_btn):
            wdg.setEnabled(on)
        was = self._updating
        self._updating = True
        try:
            self.ley_linetype.clear()
            for key, label in LayersPanel.LINETYPE_LABELS:
                self.ley_linetype.addItem(tr(label), key)
            if not on:
                self.ley_label.clear()
                self.ley_color_btn.setStyleSheet("")
                return
            self.ley_label.setText(str(entry.get("label", "")))
            col = _entry_rgb(entry, QColor(226, 232, 238))
            self.ley_color_btn.setStyleSheet(
                f"QAbstractButton {{ background: {col.name()}; }}")
            self.ley_symbol.setCurrentIndex(max(0, self.ley_symbol.findData(
                entry.get("symbol", "") or "")))
            lt = entry.get("linetype") or "continuous"
            i = self.ley_linetype.findData(lt)
            if i < 0:
                # a custom line type of the layer: offered as it is
                self.ley_linetype.addItem(str(lt).split(":", 1)[-1], lt)
                i = self.ley_linetype.count() - 1
            self.ley_linetype.setCurrentIndex(i)
        finally:
            self._updating = was

    def _on_ley_row_selected(self, row: int) -> None:
        if self._updating:
            return
        from core.composition import legend_entries
        item = self._ley_item()
        if item is None:
            return
        entries = legend_entries(item.model)
        self._ley_row = row
        self._ley_sync_row(entries[row] if 0 <= row < len(entries) else None)

    def _ley_edit_row(self, changes: dict) -> None:
        cur = self._ley_current()
        if cur is None or self._updating:
            return
        item, entries, row = cur
        e = entries[row]
        if all(e.get(k) == v for k, v in changes.items()):
            return
        e.update(changes)
        e["edited"] = True
        self._ley_set_entries(item, entries, row)

    def _on_ley_label(self) -> None:
        cur = self._ley_current()
        if cur is None or self._updating:
            return
        text = self.ley_label.text().strip()
        if not text:
            text = cur[1][cur[2]].get("layer", "") or ""
        self._ley_edit_row({"label": text})

    def _on_ley_color(self) -> None:
        cur = self._ley_current()
        if cur is None:
            return
        e = cur[1][cur[2]]
        col = get_color(_entry_rgb(e, QColor(30, 36, 44)), self, tr("Colour"))
        if col.isValid():
            self._ley_edit_row({"color": [round(col.redF(), 4),
                                          round(col.greenF(), 4),
                                          round(col.blueF(), 4)]})

    def _on_ley_symbol(self, *_a) -> None:
        if self._updating:
            return
        self._ley_edit_row({"symbol": self.ley_symbol.currentData() or ""})

    def _on_ley_linetype(self, *_a) -> None:
        cur = self._ley_current()
        if cur is None or self._updating:
            return
        key = self.ley_linetype.currentData() or "continuous"
        item, entries, row = cur
        e = entries[row]
        if e.get("linetype") == key:
            return
        e["linetype"] = key
        # a custom layer pattern belongs to the layer's own line type only
        if not str(key).startswith("lin:"):
            e.pop("pattern", None)
        e["edited"] = True
        self._ley_set_entries(item, entries, row)

    def _ley_missing_layers(self) -> list:
        """The model's layers the legend does not list, in model order."""
        from core.composition import legend_entries
        item = self._ley_item()
        if item is None:
            return []
        listed = {e.get("layer") for e in legend_entries(item.model)}
        return [ly for ly in getattr(self._scene(), "layers", ())
                if ly.name not in listed]

    def _fill_ley_add_menu(self) -> None:
        menu = self.ley_add_menu
        menu.clear()
        missing = self._ley_missing_layers()
        for ly in missing:
            menu.addAction(ly.name,
                           lambda _=False, n=ly.name: self.add_legend_layer(n))
        if not missing:
            act = menu.addAction(tr("Every layer is in the legend"))
            act.setEnabled(False)
        menu.addSeparator()
        menu.addAction(tr("Free entry"), self.add_legend_free_row)

    def _ley_insert(self, entry: dict) -> None:
        from core.composition import legend_entries
        item = self._ley_item()
        if item is None:
            return
        entries = legend_entries(item.model)
        row = self.ley_rows.currentRow()
        at = row + 1 if 0 <= row < len(entries) else len(entries)
        entries.insert(at, entry)
        self._ley_set_entries(item, entries, at)

    def add_legend_layer(self, name: str) -> None:
        """Add model layer ``name`` to the selected legend, under the
        selected row — kept by «Refresh layers» even if hidden later."""
        from core.composition import layer_legend_entry
        from core.layers import layer_swatch
        ly = next((ly for ly in getattr(self._scene(), "layers", ())
                   if ly.name == name), None)
        if ly is None:
            return
        entry = layer_legend_entry(name, {name: layer_swatch(self._scene(),
                                                             ly)})
        entry["edited"] = True
        self._ley_insert(entry)

    def add_legend_free_row(self) -> None:
        """A row of the legend's own, under the selected one; its text is
        ready to type."""
        from core.composition import free_legend_entry
        self._ley_insert(free_legend_entry(tr("New entry")))
        self.ley_label.setFocus()
        self.ley_label.selectAll()

    def _on_ley_remove(self) -> None:
        cur = self._ley_current()
        if cur is None:
            return
        item, entries, row = cur
        del entries[row]
        self._ley_set_entries(item, entries, min(row, len(entries) - 1))

    def _on_ley_move(self, step: int) -> None:
        cur = self._ley_current()
        if cur is None:
            return
        item, entries, row = cur
        to = row + step
        if not 0 <= to < len(entries):
            return
        entries[row], entries[to] = entries[to], entries[row]
        self._ley_set_entries(item, entries, to)

    def _on_indice_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, IndiceCanvasItem):
            return
        self._panel_edit(item, {
            "title": self.ix_title.text(),
            "show_title": self.ix_show_title.isChecked(),
            "size_pt": self.ix_size.value(),
            "leader": self.ix_leader.currentData() or "dots",
            "show_numbers": self.ix_numbers.isChecked(),
            "layout": self.ix_layout.currentData() or "flat",
            "include_self": self.ix_self.isChecked(),
            "border": self.ix_border.isChecked(),
            "per_page": int(self.ix_per_page.value()),
            "page": int(self.ix_page.value()),
            "pdf_back_link": self.ix_back.isChecked(),
            "pdf_back_corner": (self.ix_back_corner.currentData()
                                or "top-right"),
            "pdf_back_size_mm": float(self.ix_back_size.value())})
        self._sync_indice_info(item)

    def _sync_indice_info(self, item) -> None:
        """The page spin only means something on a split index; the line
        under it says how many rows and pages the index has."""
        from core.composition import toc_entries, toc_page_count
        ix = item.model
        n = len(toc_entries(self._scene().compositions, ix, self.comp,
                            getattr(self._scene(), "sheet_folders", None)))
        pages = toc_page_count(n, ix.per_page)
        self.ix_page.setEnabled(ix.per_page > 0)
        self.ix_back_corner.setEnabled(bool(ix.pdf_back_link))
        self.ix_back_size.setEnabled(bool(ix.pdf_back_link))
        self.ix_info.setText(tr("{n} entries on {pages} page(s)").format(
            n=n, pages=pages))

    def toc_rows(self, ix: IndiceLaminas, comp=None) -> tuple:
        """``(rows, page, pages)`` of sheet index *ix* sitting on *comp*
        (the open sheet by default), read from the document now."""
        from core.composition import toc_entries, toc_slice
        comps, _set_name = self._counted_sheets()   # a set prints its own
        here = comp if comp is not None else self.comp
        return toc_slice(toc_entries(
            comps, ix, here, getattr(self._scene(), "sheet_folders", None)),
            ix)

    # ---- BIM tables (issue #1718) -------------------------------------------
    def _bim_elements(self) -> list:
        """The model's BIM objects as :func:`core.bim_table.bim_elements`
        reads them, once per model version: every table on every sheet
        (and every page of a print) shares one read."""
        from core.bim_table import scene_elements
        scene = self._scene()
        version = getattr(scene, "version", None)
        cache = self.__dict__.get("_bim_cache")
        if cache is not None and cache[0] == version and cache[1] is scene:
            return cache[2]
        # The same read as the {bim:…} fields' (once per model version, a
        # failure read as no objects): a sheet with a table and fields
        # read the model twice.
        elements = scene_elements(scene)
        self._bim_cache = (version, scene, elements)
        self._bim_keys = {}        # pictures: is each object still the same?
        self.__dict__.setdefault("_bim_queue", {}).clear()
        return elements

    def bim_table_rows(self, tb: TablaBim) -> tuple:
        """``(header, rows, total, page, pages)`` of BIM table *tb*, read
        from the model now. A split table prints its total on its last
        page only."""
        from core.bim_table import bim_table, bim_table_slice
        elements = self._bim_elements()
        # Every paint asks, and so does every size query of the canvas:
        # 400 times for one look at a table of 200 objects, 17 ms each
        # (Marco, 13-12: «es lento»). Worked out once per reading of the
        # model and per setting of the table — its place on the sheet
        # changes no row.
        key = (id(elements), _bim_table_settings(tb))
        memo = self.__dict__.setdefault("_bim_rows", {})
        hit = memo.get(id(tb))
        if hit is not None and hit[0] == key and hit[1] is elements:
            header, rows, total = hit[2]
        else:
            header, rows, total = bim_table(elements, tb)
            if len(memo) > 200:
                memo.clear()
            memo[id(tb)] = (key, elements, (header, rows, total))
        shown, page, pages = bim_table_slice(rows, tb)
        if page != pages:
            total = None
        return header, shown, total, page, pages

    #: Object pictures kept at most; past it, the cache starts over.
    _BIM_PICTURES_MAX = 2000

    def bim_pictures(self, tb: TablaBim, when: str = "later"):
        """The ``pictures`` of :func:`paint_bim_table_mm` for table *tb*. A
        picture not drawn yet is drawn ``"now"`` (print, export), is queued
        and its cell left empty meanwhile (``"later"``, the canvas), or is
        left empty (``"held"``, a page's small picture)."""
        coloured, flip = bool(tb.picture_colour), bool(tb.picture_flip)

        def picture(source, view):
            cache = self.__dict__.setdefault("_bim_pics", {})
            key = (self._bim_source_key(source), view, coloured, flip)
            if key in cache:
                return cache[key][0]
            if when == "now":
                return self._draw_bim_picture(key, source)
            if when == "later":
                queue = self.__dict__.setdefault("_bim_queue", {})
                queue[key] = source
                if not self.__dict__.get("_bim_drawing"):
                    self._bim_drawing = True
                    QTimer.singleShot(0, self._draw_next_bim_picture)
            return None
        return picture

    def _bim_source_key(self, source) -> tuple:
        """What an object's picture depends on — its geometry, its paint and
        how it stands — read once per reading of the model."""
        keys = self.__dict__.setdefault("_bim_keys", {})
        hit = keys.get(id(source))
        if hit is not None and hit[0] is source:
            return hit[1]
        from core.object_picture import stand_in
        from views.component_thumbs import _paint_key, _signature
        if source.group is None:
            key = (_paint_key(source.paint), tuple(
                (tuple(v.toTuple() for v in f.vertices),
                 tuple(tuple(v.toTuple() for v in h) for h in f.holes),
                 _paint_key(f.attrs)) for f in source.faces))
        else:
            g = stand_in(source)
            key = (None if g.xform is None else tuple(g.xform.data()),
                   _signature(g))
        keys[id(source)] = (source, key)
        return key

    def _draw_bim_picture(self, key, source):
        from core.object_picture import draw
        _sig, view, coloured, flip = key
        try:
            pic = draw(source, view, coloured, flip)
        except Exception:          # a picture must never break the sheet
            import logging
            logging.getLogger(__name__).exception(
                "BIM table: drawing an object failed")
            pic = None
        cache = self.__dict__.setdefault("_bim_pics", {})
        if len(cache) >= self._BIM_PICTURES_MAX:
            cache.clear()
        # The source is kept too: the key names its meshes by identity.
        cache[key] = (pic, source)
        return pic

    #: How long one turn of the loop may spend drawing queued pictures.
    _BIM_PICTURES_TURN_S = 0.05

    def _draw_next_bim_picture(self) -> None:
        """The queued pictures, a few per turn of the loop (50 ms' worth),
        so the window answers meanwhile; the tables repaint once a turn —
        once per picture, a table of 200 objects repainted 200 times."""
        import time
        self._bim_drawing = False
        queue = self.__dict__.get("_bim_queue") or {}
        if not queue:
            return
        pics = self.__dict__.setdefault("_bim_pics", {})
        start = time.perf_counter()
        while queue:
            key = next(iter(queue))
            source = queue.pop(key)
            if key not in pics:
                self._draw_bim_picture(key, source)
            if time.perf_counter() - start > self._BIM_PICTURES_TURN_S:
                break
        if queue:
            self._bim_drawing = True
            QTimer.singleShot(0, self._draw_next_bim_picture)
        try:
            for it in self.canvas.items():
                if isinstance(it, BimTableCanvasItem):
                    it.update()
        except (AttributeError, RuntimeError):      # the window is closing
            queue.clear()

    def _sync_bim_table_panel(self, item) -> None:
        """The panel shows BIM table *item* (called with ``_updating``)."""
        from core.bim_table import (PICTURE_KEYS, available_keys, group_keys,
                                    valid_column, valid_key)
        tb = item.model
        _set_text_unless_typing(self.bt_title, tb.title)
        self.bt_show_title.setChecked(bool(tb.show_title))
        self.bt_size.setValue(float(tb.size_pt))
        self.bt_mode.setCurrentIndex(max(0, self.bt_mode.findData(tb.mode)))
        keys = available_keys(self._bim_elements())
        chosen = [c for c in (tb.columns or []) if valid_column(c)]
        groups = group_keys(tb)
        # a key the model no longer has stays offered while the table uses it
        for k in chosen + groups + [tb.sort_by]:
            if valid_key(k) and k not in keys:
                keys.append(k)
        self._fill_bim_key_combos(keys, groups, tb.sort_by)
        self._bim_headings = dict(tb.headings) if isinstance(
            tb.headings, dict) else {}
        self.bt_sort_desc.setChecked(bool(tb.sort_desc))
        self.bt_headings.setChecked(bool(tb.group_headings))
        self.bt_subtotals.setChecked(bool(tb.subtotals))
        at = keys.index("size") + 1 if "size" in keys else len(keys)
        self._fill_bim_columns(
            keys[:at] + list(PICTURE_KEYS) + keys[at:], chosen)
        self.bt_orientation.setCurrentIndex(
            max(0, self.bt_orientation.findData(tb.orientation)))
        self.bt_pic_height.setValue(float(tb.picture_mm))
        self.bt_pic_scale.setChecked(bool(tb.picture_same_scale))
        self.bt_pic_colour.setChecked(bool(tb.picture_colour))
        self.bt_pic_flip.setChecked(bool(tb.picture_flip))
        _set_text_unless_typing(self.bt_classes, ", ".join(
            c for c in (tb.classes or []) if isinstance(c, str)))
        _set_text_unless_typing(self.bt_filter, str(tb.filter or ""))
        self.bt_decimals.setValue(int(tb.decimals))
        self.bt_header.setChecked(bool(tb.show_header))
        self.bt_total.setChecked(bool(tb.show_total))
        self.bt_grid.setChecked(bool(tb.grid))
        self.bt_border.setChecked(bool(tb.border))
        self.bt_per_page.setValue(int(tb.per_page))
        self.bt_page.setValue(int(tb.page))
        self._sync_bim_table_info(item)

    def _fill_bim_key_combos(self, keys, groups, sort_by) -> None:
        from core.bim_table import key_label
        for i, combo in enumerate(self.bt_groups):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr("(none)"), "")
            for k in keys:
                if k != "count":
                    combo.addItem(key_label(k), k)
            want = groups[i] if i < len(groups) else ""
            combo.setCurrentIndex(max(0, combo.findData(want)))
            combo.blockSignals(False)
        self.bt_sort.blockSignals(True)
        self.bt_sort.clear()
        for k in keys:
            if k != "count":
                self.bt_sort.addItem(key_label(k), k)
        self.bt_sort.setCurrentIndex(max(0, self.bt_sort.findData(sort_by)))
        self.bt_sort.blockSignals(False)

    def _fill_bim_columns(self, keys, chosen) -> None:
        """The column checklist: the ticked columns first, in their order,
        then every other key the model offers."""
        from PySide6.QtWidgets import QListWidgetItem
        from core.bim_table import key_label
        order = chosen + [k for k in keys if k not in chosen]
        lst = self.bt_columns
        # Every canvas rebuild lands here (the selection is restored); a
        # list that already shows these columns is left alone, so it keeps
        # its scroll position (@sarayoru, #1891: «the column keeps going up
        # by itself»).
        if [lst.item(i).data(Qt.UserRole) for i in range(lst.count())] \
                == order and all(
                    (lst.item(i).checkState() == Qt.Checked)
                    == (order[i] in chosen) for i in range(lst.count())):
            self._sync_bim_heading()
            return
        bar = lst.verticalScrollBar()
        scrolled = bar.value()
        self.bt_columns.blockSignals(True)
        current = self.bt_columns.currentRow()
        self.bt_columns.clear()
        for key in order:
            row = QListWidgetItem(key_label(key))
            row.setData(Qt.UserRole, key)
            row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked if key in chosen else Qt.Unchecked)
            self.bt_columns.addItem(row)
        if 0 <= current < self.bt_columns.count():
            self.bt_columns.setCurrentRow(current)
        lst.doItemsLayout()                 # the scroll range is known now
        bar.setValue(scrolled)
        self.bt_columns.blockSignals(False)
        self._sync_bim_heading()

    def _sync_bim_heading(self, *_a) -> None:
        """The heading field shows the selected column's own heading."""
        from core.bim_table import header_text
        it = self.bt_columns.currentItem()
        was = self._updating
        self._updating = True
        key = it.data(Qt.UserRole) if it is not None else None
        self.bt_heading.setEnabled(key is not None)
        self.bt_heading.setPlaceholderText(header_text(key) if key else "")
        _set_text_unless_typing(self.bt_heading, getattr(
            self, "_bim_headings", {}).get(key, "") if key else "")
        self._updating = was

    def _move_bim_column(self, step: int) -> None:
        """Move the current ticked column one place left (-1) or right."""
        row = self.bt_columns.currentRow()
        it = self.bt_columns.item(row) if row >= 0 else None
        if it is None or it.checkState() != Qt.Checked:
            return
        ticked = sum(1 for i in range(self.bt_columns.count())
                     if self.bt_columns.item(i).checkState() == Qt.Checked)
        to = row + step
        if not 0 <= to < ticked:
            return
        self.bt_columns.blockSignals(True)
        moved = self.bt_columns.takeItem(row)
        self.bt_columns.insertItem(to, moved)
        self.bt_columns.setCurrentRow(to)
        self.bt_columns.blockSignals(False)
        self._on_bim_table_props()

    def _on_bim_table_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, BimTableCanvasItem):
            return
        columns = [self.bt_columns.item(i).data(Qt.UserRole)
                   for i in range(self.bt_columns.count())
                   if self.bt_columns.item(i).checkState() == Qt.Checked]
        groups = []
        for combo in self.bt_groups:
            k = combo.currentData()
            if k and k not in groups:
                groups.append(k)
        classes = [c.strip() for c in self.bt_classes.text().split(",")
                   if c.strip()]
        headings = dict(getattr(self, "_bim_headings", {}))
        current = self.bt_columns.currentItem()
        if current is not None:
            key = current.data(Qt.UserRole)
            text = self.bt_heading.text().strip()
            if text:
                headings[key] = text
            else:
                headings.pop(key, None)
        self._bim_headings = headings
        self._panel_edit(item, {
            "title": self.bt_title.text(),
            "show_title": self.bt_show_title.isChecked(),
            "size_pt": self.bt_size.value(),
            "mode": self.bt_mode.currentData() or "summary",
            "orientation": self.bt_orientation.currentData() or "rows",
            "picture_mm": self.bt_pic_height.value(),
            "picture_same_scale": self.bt_pic_scale.isChecked(),
            "picture_colour": self.bt_pic_colour.isChecked(),
            "picture_flip": self.bt_pic_flip.isChecked(),
            "headings": headings,
            "group_by": groups,
            "sort_by": self.bt_sort.currentData() or "name",
            "sort_desc": self.bt_sort_desc.isChecked(),
            "group_headings": self.bt_headings.isChecked(),
            "subtotals": self.bt_subtotals.isChecked(),
            "columns": columns,
            "classes": classes,
            "filter": self.bt_filter.text().strip(),
            "decimals": int(self.bt_decimals.value()),
            "show_header": self.bt_header.isChecked(),
            "show_total": self.bt_total.isChecked(),
            "grid": self.bt_grid.isChecked(),
            "border": self.bt_border.isChecked(),
            "per_page": int(self.bt_per_page.value()),
            "page": int(self.bt_page.value())})
        self._sync_bim_table_info(item)

    def _sync_bim_table_info(self, item) -> None:
        """The page spin only means something on a split table; the line
        under it says how many rows and pages the table has."""
        from core.bim_table import bim_table, has_pictures, in_columns
        from core.composition import toc_page_count
        tb = item.model
        _h, rows, _t = bim_table(self._bim_elements(), tb)
        pages = toc_page_count(len(rows), tb.per_page)
        self.bt_page.setEnabled(tb.per_page > 0)
        columns, pictures = in_columns(tb), has_pictures(tb)
        self.bt_headings.setEnabled(not columns)
        self.bt_subtotals.setEnabled(not columns)
        for w in (self.bt_pic_height, self.bt_pic_scale, self.bt_pic_colour,
                  self.bt_pic_flip):
            w.setEnabled(pictures)
        self.bt_info.setText(tr("{n} rows on {pages} page(s)").format(
            n=len(rows), pages=pages))

    def _refresh_bim_items(self) -> None:
        """The model changed: every BIM table on the canvas re-reads it
        (its height may change too)."""
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            return
        for it in canvas.items():
            if isinstance(it, BimTableCanvasItem):
                it.prepareGeometryChange()
                it.update()

    def _refresh_toc_items(self) -> None:
        """A sheet added, renamed, moved or deleted: every index on the
        canvas re-reads the sheets (its height may change too)."""
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            return
        for it in canvas.items():
            if isinstance(it, IndiceCanvasItem):
                it.prepareGeometryChange()
                it.update()

    def _on_forma_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, FormaCanvasItem):
            return
        item.prepareGeometryChange()
        changes = {"stroke_mm": self.forma_stroke.value(),
                   "fill": self.forma_fill.isChecked(),
                   "invert": self.forma_invert.isChecked(),
                   "radius_mm": self.forma_radius.value(),
                   "sides": int(self.forma_sides.value())}
        if item.model.kind == "terreno":
            changes.update({
                "ground": self.forma_ground.currentData() or "ticks",
                "tick_mm": self.forma_tick.value(),
                "tick_step_mm": self.forma_tick_step.value(),
                "band_mm": self.forma_band.value()})
            # the next ground line of this sheet starts with this look
            self._last_ground_style = {
                k: changes[k] for k in ("ground", "tick_mm",
                                        "tick_step_mm", "band_mm")}
            self._last_ground_style["stroke_mm"] = changes["stroke_mm"]
        mode_before = item.model.ground
        self._panel_edit(item, changes)
        if item.model.kind == "terreno" and item.model.ground != mode_before:
            self.on_selection_changed()   # rows come and go with the mode

    def _on_cota_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CotaCanvasItem):
            return
        text = self.cota_scale.currentText().strip()
        if ":" in text:
            text = text.split(":", 1)[1]
        try:
            n = float(text.replace(",", "."))
        except ValueError:
            n = item.model.scale_n
        m = item.model

        def spun(spin, attr):
            # Every edit writes the whole panel back. A box the user did
            # not touch shows the cota's value rounded (2 decimals) and
            # clamped to its range: writing THAT back moved the line of a
            # cota placed further than the range on any edit — the «Show
            # unit» tick included. Untouched, the cota keeps its own value.
            cur = float(getattr(m, attr))
            shown = min(max(round(cur, spin.decimals()), spin.minimum()),
                        spin.maximum())
            return cur if abs(spin.value() - shown) < 1e-9 else spin.value()

        pos = self.cota_text_pos.currentData() or "above"
        if (self.cota_text_pos.findData(getattr(m, "text_pos", "above"))
                < 0 and self.cota_text_pos.currentIndex() == 0):
            # a position off the menu («centered», «aside» of older
            # sheets) shows as the first entry; untouched, it stays
            pos = m.text_pos
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "scale_n": n if n > 0 else item.model.scale_n,
            "text": self.cota_text.text(),
            "sep_mm": spun(self.cota_sep, "sep_mm"),
            "text_mm": spun(self.cota_text_mm, "text_mm"),
            "decimals": int(self.cota_decimals.value()),
            "units": self.cota_units.currentText() or "m",
            "show_unit": self.cota_show_unit.isChecked(),
            "ends": self.cota_ends.currentData() or "arrow",
            "stroke_mm": spun(self.cota_stroke, "stroke_mm"),
            "text_pos": pos,
            "offset_mm": spun(self.cota_offset, "offset_mm"),
            "text_flip": self.cota_text_flip.isChecked(),
            "axis": self.cota_axis.currentData() or "",
            "text_along": self.cota_text_along.currentData() or "middle",
            "text_align": self.cota_text_align.currentData() or "aligned",
            "text_color": ("" if self.cota_text_same.isChecked()
                           else (item.model.text_color or item.model.color))})
        self._remember_cota_style(item.model)
        self.cota_text_flip.setEnabled(
            (item.model.text_align or "aligned") != "horizontal")
        self.cota_text_reset.setEnabled(
            not cota_label_is_automatic(item.model))

    def _on_cota_text_reset(self) -> None:
        """Back to the automatic label spot after a mouse drag."""
        item = self._selected_item()
        if not isinstance(item, CotaCanvasItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {"text_dx_mm": 0.0, "text_dy_mm": 0.0,
                                "text_along": "middle"})
        self._updating = True
        try:
            self.cota_text_along.setCurrentIndex(0)
        finally:
            self._updating = False
        self.cota_text_reset.setEnabled(False)

    def _on_llamada_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, LlamadaCanvasItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "number": self.ll_number.text(),
            "sheet": self.ll_sheet.text(),
            "shape": self.ll_shape.currentData() or "rect",
            "size_mm": float(self.ll_size.value()),
            "stroke_mm": float(self.ll_stroke.value()),
            "follow": self.ll_follow.isChecked()})

    def _show_nivel_length(self, spin, metres: float, units: str) -> None:
        """Show a stored metre value in the mark's unit. Feet-and-inches
        edit as decimal feet; the text on the sheet stays feet-and-inches."""
        from core.units import length_number, length_suffix
        spin.setSuffix(length_suffix(units))
        lo = length_number(-100000.0, units)
        hi = length_number(100000.0, units)
        spin.setRange(min(lo, hi), max(lo, hi))
        spin.setValue(length_number(float(metres), units))

    def _metres_from_nivel_spin(self, spin, units: str,
                               stored_metres: float) -> float:
        """The metres the spin names. An untouched box is rounded to its
        decimals, so it still means the stored height; a box the user
        edited means the number it shows."""
        from core.units import length_number, metres_from_number
        shown = float(spin.value())
        exact = length_number(float(stored_metres), units)
        half = 0.5 * 10 ** (-int(spin.decimals()))
        if abs(shown - exact) <= half + 1e-9:
            return float(stored_metres)
        return metres_from_number(shown, units)

    def _on_nivel_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, NivelCanvasItem):
            return
        item.prepareGeometryChange()
        new_units = self.nv_units.currentText() or "m"
        old_units = getattr(item.model, "units", "m") or "m"
        stored_z = (float(item.model.a_world[2])
                    if item.model.anchored and item.model.a_world
                    else float(item.model.z_m))
        # The spins still show the previous unit while the combo has
        # already moved. Read them in that unit, then rescaling leaves
        # the stored metres where they were.
        read_units = old_units if new_units != old_units else new_units
        z_m = self._metres_from_nivel_spin(self.nv_z, read_units, stored_z)
        datum_m = self._metres_from_nivel_spin(
            self.nv_datum, read_units, float(item.model.datum_m))
        if new_units != old_units:
            self._updating = True
            try:
                self._show_nivel_length(self.nv_z, z_m, new_units)
                self._show_nivel_length(self.nv_datum, datum_m, new_units)
            finally:
                self._updating = False
        changes = {
            "text": self.nv_text.text(),
            "symbol": self.nv_symbol.currentData() or "triangle",
            "units": new_units,
            "datum_m": datum_m,
            "decimals": int(self.nv_decimals.value()),
            "size_mm": float(self.nv_size.value()),
            "line_mm": float(self.nv_line.value()),
            "mirror": self.nv_mirror.isChecked(),
            "stroke_mm": float(self.nv_stroke.value())}
        if not item.model.anchored:
            changes["z_m"] = z_m
        self._panel_edit(item, changes)
        # the next mark inherits the look. Units and decimals do not:
        # the next mark is born in the document's (issue #403).
        self._last_nivel_style = {k: changes[k] for k in
                                  ("text", "symbol", "datum_m",
                                   "size_mm", "line_mm", "mirror",
                                   "stroke_mm")}

    def _on_etiqueta_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, EtiquetaCanvasItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "text": self.et_text.toPlainText(),
            "size_pt": self.et_size.value(),
            "bold": self.et_bold.isChecked(),
            "italic": self.et_italic.isChecked(),
            "underline": self.et_underline.isChecked(),
            "arrow": self.et_arrow.isChecked(),
            "dot": self.et_dot.isChecked(),
            "stroke_mm": self.et_stroke.value()})

    def _on_cota_ang_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, CotaAngularCanvasItem):
            return
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "text": self.cang_text.text(),
            "radius_mm": self.cang_radius.value(),
            "text_mm": self.cang_text_mm.value(),
            "decimals": int(self.cang_decimals.value()),
            "ends": self.cang_ends.currentData() or "arrow",
            "stroke_mm": self.cang_stroke.value()})

    def _opacity_spin(self, attr: str) -> QDoubleSpinBox:
        """A 0–100 % spin bound to a 0..1 opacity field of the selected
        item (background fills)."""
        spin = QDoubleSpinBox()
        spin.setRange(0.0, 100.0)
        spin.setSingleStep(5.0)
        spin.setDecimals(0)
        spin.setSuffix(" %")
        spin.setValue(100.0)
        spin.valueChanged.connect(
            lambda v, a=attr: self._on_opacity_changed(a, v))
        return spin

    def _on_opacity_changed(self, attr: str, value: float) -> None:
        item = self._selected_item()
        if self._updating or item is None or not hasattr(item.model, attr):
            return
        item.update()
        self._panel_edit(item, {attr: max(0.0, min(1.0, value / 100.0))})
        if isinstance(item.model, CotaItem):
            self._remember_cota_style(item.model)

    def _toggle_item_bg(self, attr: str, on: bool, button) -> None:
        item = self._selected_item()
        if self._updating or item is None or not hasattr(item.model, attr):
            return
        last = getattr(self, "_last_text_bg", "#ffffff")
        item.prepareGeometryChange()
        self._panel_edit(item, {attr: last if on else ""})
        button.setStyleSheet(f"QAbstractButton {{ background: {last}; }}" if on else "")
        if isinstance(item.model, CotaItem):
            self._remember_cota_style(item.model)

    def _pick_item_bg(self, attr: str, check, button) -> None:
        item = self._selected_item()
        if item is None or not hasattr(item.model, attr):
            return
        current = getattr(item.model, attr, "") or getattr(
            self, "_last_text_bg", "#ffffff")
        col = get_color(QColor(current), self,
                                    tr("Background colour"))
        if col.isValid():
            self._last_text_bg = col.name()
            item.prepareGeometryChange()
            self._panel_edit(item, {attr: col.name()})
            self._updating = True
            check.setChecked(True)
            self._updating = False
            button.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")
            if isinstance(item.model, CotaItem):
                self._remember_cota_style(item.model)

    def _pick_item_color(self, attr: str, button) -> None:
        item = self._selected_item()
        if item is None:
            return
        current = getattr(item.model, attr, "") or getattr(
            item.model, "color", "#1e242c")
        col = get_color(QColor(current), self, tr("Colour"))
        if col.isValid():
            item.prepareGeometryChange()
            self._panel_edit(item, {attr: col.name()})
            button.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")

    def _on_pick_cota_text_color(self) -> None:
        item = self._selected_item()
        if not isinstance(item, CotaCanvasItem):
            return
        col = get_color(
            QColor(item.model.text_color or item.model.color), self,
            tr("Text colour"))
        if col.isValid():
            self._updating = True
            self.cota_text_same.setChecked(False)
            self._updating = False
            self._panel_edit(item, {"text_color": col.name()})
            self.cota_text_color_btn.setStyleSheet(
                f"background: {col.name()};")
            self._remember_cota_style(item.model)

    #: Style fields a new cota inherits from the last one edited (the usual
    #: convention: new dimensions take the current style settings).
    _COTA_STYLE_FIELDS = ("text_mm", "ends", "stroke_mm",
                          "color", "offset_mm",
                          "text_color", "text_bg",
                          "text_bg_opacity")

    #: QSettings key of the remembered cota style. Each bump is a decision
    #: that changed what a field means or what a new cota should be born
    #: with, and a style saved before it would keep beating the new
    #: factory defaults for ever — so the older key is read once, minus
    #: the fields the decision covers, and saved under the new one. «2»
    #: (2026-09-20): ISO only — a remembered «tick» / «end» / «centered»
    #: no longer travels. «3» (same day): the gap is measured to the
    #: baseline and born at 0.5 mm — a remembered 0.8 meant the old,
    #: larger gap. «4» (issue #403): units and decimals come from the
    #: document at birth, so a remembered «m» no longer beats a feet file.
    _COTA_STYLE_KEY = "composer/default_cota_style_4"
    _COTA_STYLE_KEYS_OLD = (
        ("composer/default_cota_style_3", ("units", "decimals")),
        ("composer/default_cota_style_2",
         ("offset_mm", "units", "decimals")),
        ("composer/default_cota_style",
         ("ends", "text_along", "text_pos", "offset_mm",
          "units", "decimals")),
    )
    _COTA_STYLE_KEY_OLD = _COTA_STYLE_KEYS_OLD[-1][0]

    def _remember_cota_style(self, model) -> None:
        """The last edited cota's look becomes the sheet's default for new
        cotas — and the app's, across sessions (QSettings)."""
        import json
        from PySide6.QtCore import QSettings
        self._last_cota_style = {k: getattr(model, k)
                                 for k in self._COTA_STYLE_FIELDS
                                 if hasattr(model, k)}
        try:
            QSettings().setValue(self._COTA_STYLE_KEY,
                                 json.dumps(self._last_cota_style))
        except Exception:  # noqa: BLE001 — a style that won't serialise
            pass

    def _load_default_cota_style(self) -> None:
        import json
        from PySide6.QtCore import QSettings

        def read(key):
            raw = QSettings().value(key, "")
            try:
                style = json.loads(str(raw or "")) if raw else {}
            except Exception:  # noqa: BLE001
                style = {}
            return dict(style) if isinstance(style, dict) else {}

        style = read(self._COTA_STYLE_KEY)
        for key, dropped in self._COTA_STYLE_KEYS_OLD:
            if style:
                break
            style = {k: v for k, v in read(key).items() if k not in dropped}
        probe = CotaItem()
        self._last_cota_style = {
            k: v for k, v in style.items()
            if k in self._COTA_STYLE_FIELDS and hasattr(probe, k)}

    def _on_pick_cota_color(self) -> None:
        item = self._selected_item()
        if not isinstance(item, CotaCanvasItem):
            return
        col = get_color(QColor(item.model.color), self,
                                    tr("Colour"))
        if col.isValid():
            self._panel_edit(item, {"color": col.name()})
            self.cota_color_btn.setStyleSheet(f"QAbstractButton {{ background: {col.name()}; }}")

    def _item_label(self, model) -> str:
        if isinstance(model, EtiquetaItem):
            first = model.text.split("\n")[0][:24] if model.text else "—"
            return tr("Label") + ": " + first
        if isinstance(model, CotaAngularItem):
            return tr("Angle") + " " + model.label()
        if isinstance(model, CotaRadialItem):
            return model.label()
        if isinstance(model, NivelItem):
            return tr("Level") + " " + model.label()
        if isinstance(model, LlamadaItem):
            return tr("Detail callout") + f" {model.number}/{model.sheet}"
        if isinstance(model, MarcoVista):
            return frame_title_text(model)
        if isinstance(model, TextoItem):
            first = model.text.split("\n")[0][:24] if model.text else "—"
            return tr("Text") + ": " + first
        if isinstance(model, ImagenItem):
            return tr("Image")
        if isinstance(model, BarraEscala):
            return tr("Scale bar") + f" 1:{model.scale_n:g}"
        if isinstance(model, FlechaNorte):
            return tr("North arrow")
        if isinstance(model, PerfilTerreno):
            return tr("Terrain profile") + (": " + model.title if model.title else "")
        if isinstance(model, Leyenda):
            return model.title or tr("Legend")
        if isinstance(model, IndiceLaminas):
            return model.title or tr("Sheet index")
        if isinstance(model, TablaBim):
            return model.title or tr("BIM table")
        if isinstance(model, FormaItem):
            return {"linea": tr("Line"), "flecha": tr("Arrow"),
                    "terreno": tr("Ground line"),
                    "rect": tr("Rectangle"), "elipse": tr("Ellipse"),
                    "poligono": tr("Polygon")}.get(model.kind, model.kind)
        if isinstance(model, CotaItem):
            return tr("Dimension") + " " + model.label()
        if isinstance(model, Cajetin):
            return tr("Title block")
        return type(model).__name__

    #: Folders of the grouped Items list (issue #93), in this order.
    _ITEM_CATEGORIES = (
        ("views", "Views"), ("dimensions", "Dimensions"),
        ("annotations", "Annotations"), ("graphics", "Graphics"),
        ("sheet", "Sheet elements"))

    @staticmethod
    def _item_category(model) -> str:
        if isinstance(model, MarcoVista):
            return "views"
        if isinstance(model, (CotaItem, CotaAngularItem, CotaRadialItem,
                              NivelItem)):
            return "dimensions"
        if isinstance(model, (TextoItem, EtiquetaItem, LlamadaItem)):
            return "annotations"
        if isinstance(model, (FormaItem, ImagenItem)):
            return "graphics"
        return "sheet"            # title block, scale bar, north, legend…

    def _list_text(self, model) -> str:
        """What the Items list shows: the user's name, or the automatic
        one (the eye and the padlock have their own columns)."""
        name = (getattr(model, "list_name", "") or "").strip()
        return name or self._item_label(model)

    def _refresh_items_list(self) -> None:
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtWidgets import QTreeWidgetItem
        tree = self.items_list
        tree.blockSignals(True)
        tree.clear()
        grouped = self.items_group_check.isChecked()
        tree.setRootIsDecorated(grouped)
        folders: dict = {}
        if grouped:
            for key, title in self._ITEM_CATEGORIES:
                f = QTreeWidgetItem(["", "", tr(title)])
                f.setFlags(_Qt.ItemIsEnabled)          # a folder: no select
                f.setFirstColumnSpanned(False)
                f.setData(0, _Qt.UserRole, None)
                folders[key] = f
        # top of the stack first — the reading order of a layers panel
        for model in sorted(self.comp.all_items(),
                            key=lambda m: getattr(m, "z", 0.0),
                            reverse=True):
            row = QTreeWidgetItem(["", "", self._list_text(model)])
            row.setData(0, _Qt.UserRole, id(model))
            row.setFlags(_Qt.ItemIsEnabled | _Qt.ItemIsSelectable
                         | _Qt.ItemIsEditable | _Qt.ItemIsUserCheckable)
            row.setCheckState(0, _Qt.Unchecked
                              if getattr(model, "hidden", False)
                              else _Qt.Checked)
            row.setCheckState(1, _Qt.Checked
                              if getattr(model, "locked", False)
                              else _Qt.Unchecked)
            row.setToolTip(0, tr("Visible"))
            row.setToolTip(1, tr("Locked"))
            if grouped:
                folders[self._item_category(model)].addChild(row)
            else:
                tree.addTopLevelItem(row)
        if grouped:
            for key, _t in self._ITEM_CATEGORIES:
                f = folders[key]
                if f.childCount():
                    f.setText(2, f"{f.text(2)} ({f.childCount()})")
                    tree.addTopLevelItem(f)
                    f.setExpanded(True)
        tree.blockSignals(False)

    def _item_rows(self):
        """Every item row of the list, folders or not, top to bottom.

        By hand, not with a QTreeWidgetItemIterator: PySide makes the tree
        the Python parent of one, so it outlives the walk and stays
        registered in the tree's model. clear() deletes a row that Python
        still holds (the right-click menu's actions hold theirs) without
        telling the iterators, and the next clear() walks up from the one
        left dangling — the native crash Marco hit, 05-11."""
        tree = self.items_list
        stack = [tree.topLevelItem(i)
                 for i in range(tree.topLevelItemCount() - 1, -1, -1)]
        while stack:
            row = stack.pop()
            if row.data(0, Qt.UserRole) is not None:
                yield row
            stack.extend(row.child(i)
                         for i in range(row.childCount() - 1, -1, -1))

    def _sync_items_list(self, item) -> None:
        self.items_list.blockSignals(True)
        self.items_list.clearSelection()
        if item is not None:
            target = id(item.model)
            for row in self._item_rows():
                if row.data(0, Qt.UserRole) == target:
                    self.items_list.setCurrentItem(row)
                    self.items_list.scrollToItem(row)
                    break
        self.items_list.blockSignals(False)

    def _on_list_select(self) -> None:
        if self._updating:
            return
        rows = [r for r in self.items_list.selectedItems()
                if r.data(0, Qt.UserRole) is not None]
        if not rows:
            return
        target = rows[0].data(0, Qt.UserRole)
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and id(it.model) == target:
                self._updating = True
                self.canvas.clearSelection()
                self._updating = False
                self._picking_from_list = True
                try:
                    it.force_select()
                finally:
                    self._picking_from_list = False
                break

    def _on_item_renamed(self, row, column=2) -> None:
        """A change in the Items list: the eye (column 0) shows or hides
        the item, the padlock (1) locks it, the name (2, double-click or
        F2) renames it — each undoable; an empty name goes back to the
        automatic one."""
        target = row.data(0, Qt.UserRole)
        if target is None:
            return
        if column in (0, 1):
            field = "hidden" if column == 0 else "locked"
            on = row.checkState(column) == Qt.Checked
            value = (not on) if column == 0 else on
            model = next((m for m in self.comp.all_items()
                          if id(m) == target), None)
            if model is not None and getattr(model, field, False) != value:
                self.history.execute(EditItemCommand(model, {field: value}),
                                     notify=False)
                self._mark_dirty()
                QTimer.singleShot(0, self._rebuild_canvas)
            return
        for it in self.canvas.items():
            if isinstance(it, _SheetItem) and id(it.model) == target:
                text = row.text(2).strip()
                auto = self._item_label(it.model)
                name = "" if text in ("", auto) else text
                if name != (getattr(it.model, "list_name", "") or ""):
                    # This item only — the panel's edits go to every
                    # selected item of the kind, a name must not. Applied
                    # from the event loop: the command rebuilds this list,
                    # and rebuilding it inside the row's own itemChanged
                    # deleted the row Qt was still editing — the native
                    # crash test_composer_items_panel hit now and then.
                    model = it.model

                    def rename(model=model, name=name) -> None:
                        self.history.execute(
                            EditItemCommand(model, {"list_name": name}))
                        self._mark_dirty()

                    QTimer.singleShot(0, rename)
                break
        # Show the resolved text (the automatic name, the lock) again.
        QTimer.singleShot(0, self._refresh_items_list)

    def _open_item_properties(self) -> None:
        """The Properties tab for the item picked in the list."""
        self._show_page("props")

    def _items_context_menu(self, pos) -> None:
        row = self.items_list.itemAt(pos)
        if row is None or row.data(0, Qt.UserRole) is None:
            return
        self.items_list.setCurrentItem(row)
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self.items_list)
        menu.addAction(tr("Properties"), self._open_item_properties)
        menu.addAction(tr("Rename"),
                       lambda r=row: self.items_list.editItem(r, 2))
        menu.addSeparator()
        shown = row.checkState(0) == Qt.Checked
        locked = row.checkState(1) == Qt.Checked
        menu.addAction(tr("Hide") if shown else tr("Show"),
                       lambda r=row, s=shown: r.setCheckState(
                           0, Qt.Unchecked if s else Qt.Checked))
        menu.addAction(tr("Unlock") if locked else tr("Lock"),
                       lambda r=row, l=locked: r.setCheckState(
                           1, Qt.Unchecked if l else Qt.Checked))
        menu.exec(self.items_list.viewport().mapToGlobal(pos))

    def _on_items_grouping(self, on: bool) -> None:
        from PySide6.QtCore import QSettings
        QSettings().setValue("composer/items_grouped", "1" if on else "0")
        self._refresh_items_list()
        self._sync_items_list(self._selected_item())

    def _on_scalebar_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, ScaleBarItem):
            return
        text = self.sb_scale.currentText().strip()
        if ":" in text:
            text = text.split(":", 1)[1]
        try:
            n = float(text.replace(",", "."))
        except ValueError:
            n = item.model.scale_n
        item.prepareGeometryChange()
        self._panel_edit(item, {"scale_n": n if n > 0 else item.model.scale_n,
                                "segments": int(self.sb_segments.value())})

    # ---- terrain profile items ------------------------------------------------
    @staticmethod
    def _perfil_default_path(paths) -> int:
        """The path a new profile item starts on: the first open one (a road,
        a canal), else the first."""
        for i, p in enumerate(paths):
            if not getattr(p, "closed", False) and len(getattr(p, "points", [])) >= 2:
                return i
        return 0

    def _reload_perfil_paths(self) -> None:
        was = self._updating
        self._updating = True
        try:
            self.pf_path.clear()
            paths = getattr(self._scene(), "geo_paths", None) or []
            for i, p in enumerate(paths):
                name = p.name or tr("Path {n}", n=i + 1)
                self.pf_path.addItem(
                    f"{name} — {p.length():.0f} m", i)
            if not paths:
                self.pf_path.addItem(tr("(no traced path yet)"), 0)
        finally:
            self._updating = was

    def _on_perfil_props(self, *_a) -> None:
        item = self._selected_item()
        if self._updating or not isinstance(item, PerfilItem):
            return
        m = item.model
        text = self.pf_scale.currentText().strip()
        if ":" in text:
            try:
                n = float(text.split(":", 1)[1].replace(",", "."))
            except ValueError:
                n = m.scale_n
        elif text == self.pf_scale.itemText(0) or not text:
            n = 0.0
        else:
            try:
                n = float(text.replace(",", "."))
            except ValueError:
                n = m.scale_n
        data = self.pf_path.currentData()
        item.prepareGeometryChange()
        self._panel_edit(item, {
            "path_index": int(data) if data is not None else int(m.path_index),
            "scale_n": max(0.0, n),
            "exag": float(self.pf_exag.value()),
            "grid": self.pf_grid.isChecked(),
            "grid_h_m": float(self.pf_grid_h.value()),
            "grid_v_m": float(self.pf_grid_v.value()),
            "fill": self.pf_fill.isChecked(),
            "title": self.pf_title.text(),
            "text_mm": float(self.pf_text.value()),
            "w_mm": float(self.pf_w.value()),
            "h_mm": float(self.pf_h.value())})
        self.__dict__.setdefault("_profile_cache", {}).pop(id(m), None)
        item.update()

    def _profile_sampler(self, datum):
        """The elevation sampler a profile item reads — the same choice the
        profile dock makes: a visible photogrammetric survey beats the DEM
        (the profile that decides where a canal sits comes off the flight
        the engineer made), the DEM answers everywhere else. Rebuilt when
        the datum or the survey changes; DEM tiles arriving later repaint."""
        scene = self._scene()
        cur = getattr(self, "_prof_sampler", None)
        cur_datum = getattr(self, "_prof_datum", None)
        cur_kind = getattr(self, "_prof_kind", None)
        survey = getattr(scene, "photo_mesh", None)
        if survey is not None and getattr(survey, "visible", False):
            if (cur_kind == "survey" and cur_datum is datum
                    and getattr(cur, "mesh", None) is survey):
                return cur
            from georef.photomesh import PhotoMeshSampler
            self._prof_sampler = PhotoMeshSampler(survey, datum)
            self._prof_datum, self._prof_kind = datum, "survey"
            return self._prof_sampler
        if cur_kind == "dem" and cur_datum is datum:
            return cur
        from georef.dem import DEMSampler
        sampler = DEMSampler(datum, parent=self)
        sampler.changed.connect(self._on_profile_terrain_changed)
        self._prof_sampler, self._prof_datum, self._prof_kind = sampler, datum, "dem"
        return sampler

    def _on_profile_terrain_changed(self) -> None:
        self.__dict__.setdefault("_profile_cache", {}).clear()
        self.refresh_items()          # the profiles redraw with new samples

    def profile_for(self, m) -> tuple:
        """``(profile, path_name, message)`` for a PerfilTerreno: the sampled
        terrain under its path (cached until the path, the sampler or the
        item's sampling changes), the path's display name, and what to show
        instead when there is nothing to plot yet."""
        scene = self._scene()
        paths = getattr(scene, "geo_paths", None) or []
        if not paths:
            return None, "", tr("Trace a path with the Path tool (T) first.")
        idx = int(m.path_index)
        if idx < 0 or idx >= len(paths):
            return None, "", tr("Path {n} no longer exists.", n=idx + 1)
        path = paths[idx]
        name = path.name or tr("Path {n}", n=idx + 1)
        datum = getattr(scene, "georef", None)
        if datum is None:
            return None, name, tr("Set a base map location first (Tray ▸ Base map).")
        pts = path.profile_points()
        if len(pts) < 2:
            return None, name, tr("The path needs two points.")
        sampler = self._profile_sampler(datum)
        key = (idx, tuple((round(p.x(), 3), round(p.y(), 3)) for p in pts),
               float(m.spacing_m), id(sampler))
        cache = self.__dict__.setdefault("_profile_cache", {})
        hit = cache.get(id(m))
        if hit is not None and hit[0] == key:
            prof = hit[1]
        else:
            from georef.profile import sample_profile
            prof = sample_profile(pts, sampler, spacing=m.spacing_m or None)
            cache[id(m)] = (key, prof)
        if not prof.samples or prof.max_elevation() is None:
            return prof, name, tr("Loading terrain…")
        return prof, name, (tr("(loading DEM…)") if not prof.complete else None)

    # ---- rendering -----------------------------------------------------------
    def picture_proportion_size(self, model) -> Optional[tuple[float, float]]:
        """The size that shows ``model``'s picture undistorted, fitted inside
        the box it has now: one side shrinks, none grows over a neighbour,
        and the top-left corner stays. ``None`` when there is nothing to
        restore: a locked image, a picture that cannot be read, or a box
        already in the picture's proportions."""
        if getattr(model, "locked", False):
            return None
        img = self.image_cache(model.path)
        if img is None or img.isNull() or img.width() <= 0 \
                or img.height() <= 0:
            return None
        w, h = model.w_mm, model.h_mm
        if w <= 0.0 or h <= 0.0:
            return None
        aspect = img.width() / img.height()
        size = (h * aspect, h) if w / h > aspect else (w, w / aspect)
        if abs(size[0] - w) < 0.01 and abs(size[1] - h) < 0.01:
            return None
        return size

    def picture_proportion_targets(self, item) -> list:
        """The images «Restore the picture's proportions» changes from
        ``item``: every selected image when ``item`` is selected, else
        ``item`` alone; only those with something to restore."""
        items = ([it for it in self.canvas.selectedItems()
                  if isinstance(it, ImageItem)]
                 if item.isSelected() else [item])
        return [it.model for it in items
                if self.picture_proportion_size(it.model) is not None]

    def restore_picture_proportions(self, models) -> None:
        """Give each image in ``models`` its picture's proportions: one undo
        step for all of them."""
        cmds = []
        for m in models:
            size = self.picture_proportion_size(m)
            if size is not None:
                cmds.append(EditItemCommand(m, {"w_mm": size[0],
                                                "h_mm": size[1]}))
        if not cmds:
            return
        keep = [it.model for it in self.canvas.selectedItems()
                if isinstance(it, _SheetItem)]
        self.history.execute(cmds[0] if len(cmds) == 1
                             else CompoundCommand(cmds))
        self._mark_dirty()
        self._rebuild_canvas()
        self._reselect(keep)

    def _on_restore_proportions(self) -> None:
        item = self._selected_item()
        if isinstance(item, ImageItem):
            self.restore_picture_proportions(
                self.picture_proportion_targets(item))

    def image_cache(self, path: str) -> Optional[QImage]:
        if not path:
            return None
        if path not in self._images:
            self._images[path] = QImage(path)
        return self._images[path]

    def _reload_style_options(self) -> None:
        """Fill the frame's Style list from the styles as they are NOW.

        The model's display styles, one to one (sheet viewports pick any
        style). "Model style" = whatever is active in the model; legacy
        "tecnico"/"lineas" frames map onto Hidden line / Wireframe. The
        user library is read afresh each time: filled once, a style saved
        after the composer opened never showed, and a frame already using
        it showed «Model style» (#1283). Keeps the pick and whether
        «Vector» is greyed out (a perspective frame), without signals."""
        from core.style import BUILTIN_STYLES, user_styles
        combo = self.style_combo
        current = combo.currentData()
        vidx = combo.findData("vectorial")
        entry = combo.model().item(vidx) if vidx >= 0 else None
        vector_on = entry.isEnabled() if entry is not None else True
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem(tr("Model style"), "sombreado")
            for preset in BUILTIN_STYLES:
                combo.addItem(tr(preset.name), f"style:{preset.name}")
            for saved in user_styles():
                # The user library too (saved names stay verbatim — they
                # are the user's own words, not ours to translate).
                combo.addItem(saved.name, f"style:{saved.name}")
            combo.addItem(tr("Vector (hidden lines removed)"), "vectorial")
            entry = combo.model().item(combo.count() - 1)
            if entry is not None:
                entry.setEnabled(vector_on)
            idx = combo.findData(current) if current is not None else -1
            combo.setCurrentIndex(max(idx, 0))
        finally:
            combo.blockSignals(False)

    def _reload_view_sources(self) -> None:
        self.view_combo.blockSignals(True)
        current = self.view_combo.currentData()
        self.view_combo.clear()
        self.view_combo.addItem(tr("Current view"), "__current__")
        for label, key in _STD_VIEWS:
            self.view_combo.addItem(tr(label), f"std:{key}")
        for sv in self._scene().saved_views:
            self.view_combo.addItem(tr("Scene: {name}", name=sv.name),
                                    f"scene:{sv.name}")
        idx = self.view_combo.findData(current)
        if idx >= 0:
            self.view_combo.setCurrentIndex(idx)
        self.view_combo.blockSignals(False)

    def _on_refresh_selected_frame(self) -> None:
        item = self._selected_item()
        if isinstance(item, FrameItem):
            self._invalidate_geometry_caches()
            self._on_frame_props()
            self.render_frame(item.model)
            self._rebuild_canvas()

    def refresh_all_frames(self) -> None:
        self._invalidate_geometry_caches()
        for f in self.comp.frames:
            self.render_frame(f)
        # anchored cotas follow the refreshed drawing (rebuild reprojects)
        self._rebuild_canvas()

    def frame_level_at(self, frame: MarcoVista, page_x: float,
                       page_y: float):
        """The model height (metres) a page point stands at inside *frame*,
        or ``None`` when the view cannot tell.

        In an elevation or a horizontal section the page's vertical axis IS
        the model's Z, so a click anywhere in the frame knows its own
        height — no geometry needed, no snap to miss. Rafael, 21:20: «¿sería
        posible que detectase la altura? Sería un puntazo para no tener tú
        que anotarlo». A plan looks down and an axonometric looks across, so
        neither can say: there the level still comes from a snapped point or
        from the typed value.
        """
        if getattr(frame, "perspective", False) or frame.h_mm <= 0:
            return None
        from core.composition import model_height_for_frame
        from core.hlr import camera_basis

        def run():
            eye, right, up, fwd = camera_basis(self._window.viewport.camera)
            if abs(float(fwd[2])) > 1e-3:        # not a horizontal view
                return None
            half_h = model_height_for_frame(frame.h_mm, frame.scale_n) / 2.0
            if half_h <= 1e-9:
                return None
            k = frame.h_mm / (2.0 * half_h)
            half_w = half_h * (frame.w_mm / frame.h_mm)
            cx = (page_x - frame.x_mm) / k - half_w
            cy = half_h - (page_y - frame.y_mm) / k
            return float(eye[2] + right[2] * cx + up[2] * cy)

        return self._with_frame_camera(frame, run)

    def frame_at_page(self, page_x: float, page_y: float):
        """The topmost frame the page point falls in, or ``None``."""
        return next((f for f in reversed(self.comp.frames)
                     if f.x_mm <= page_x <= f.x_mm + f.w_mm
                     and f.y_mm <= page_y <= f.y_mm + f.h_mm), None)

    def _with_frame_camera(self, frame: MarcoVista, fn):
        """Run ``fn()`` with the live camera pointed at *frame* (exact
        scale), restoring camera, aspect, up, layer visibility, section
        state and display style after — the composer never disturbs the
        viewport. A frame bound to a scene applies that scene WHOLE (its
        cut and style included, via SavedView.apply), so all of it must
        come back: a sheet with a section scene used to leave the live
        model cut and restyled (Marco, 2026-09-02)."""
        vp = self._window.viewport
        cam = vp.camera
        scene = vp.scene
        saved_view = None
        if frame.view_key.startswith("scene:"):
            name = frame.view_key[6:]
            saved_view = next((sv for sv in scene.saved_views
                               if sv.name == name), None)
        keep = (cam.target, cam.distance, cam.yaw, cam.pitch, cam.fov_deg,
                cam.perspective, cam.aspect, cam.up,
                [(ly, ly.visible) for ly in scene.layers])
        # A scene puts its two-point switch and its lens (shift, roll,
        # clipping, frame, sensor) on the camera too: they come back as
        # well, or a scene's picture left the live view in its lens.
        keep_two_point = getattr(cam, "two_point", None)
        keep_lens = (cam.lens_dict() if hasattr(cam, "lens_dict") else None)
        keep_sensor = getattr(cam, "sensor", None)
        keep_section = (
            scene.active_section() if hasattr(scene, "active_section")
            else None,
            getattr(scene, "show_section_planes", True),
            getattr(scene, "show_section_cuts", True))
        # And each group's own cut (#1776): a scene switches them too.
        keep_group_cuts = [(sp, sp.active) for sp in
                           getattr(scene, "section_planes", None) or ()
                           if getattr(sp, "owner", None) is not None]
        # The section box too: a scene brings its own (or none) to cut,
        # and the one cutting live must come back.
        live_box = (scene.active_section_box()
                    if hasattr(scene, "active_section_box") else None)
        keep_style = getattr(scene, "display_style", None)
        # Base map / terrain / survey: a scene records their visibility too
        # (a plan sheet WITH the map next to a detail WITHOUT it).
        keep_georef = [(obj, obj.visible) for _key, obj in georef_objects(scene)
                       if obj is not None and hasattr(obj, "visible")]
        # Shadows too: a scene captured with the sun on renders its frame
        # with shadows; the live viewport gets its own settings back.
        shadows = getattr(scene, "shadows", None)
        keep_shadows = shadows.to_dict() if shadows is not None else None
        # The objects a scene hides (hidden_objects sets ``hidden`` on
        # every group of the tree, nested ones too) and its «show hidden»
        # switches come back as well: they did not, and a detail sheet
        # left the live model with its 3 402 groups hidden — the next
        # sheet drew the pergola over a missing fountain, the model tab
        # lost the plaza while orbiting (Marco, 16/19-11, final plaza).
        hides = (saved_view is not None
                 and (getattr(saved_view, "hidden_objects", None) is not None
                      or getattr(saved_view, "hidden_shown", None) is not None))
        keep_hidden = ([(g, bool(getattr(g, "hidden", False)))
                        for g in scene.groups_by_uid().values()]
                       if hides else None)
        keep_hidden_shown = (getattr(scene, "show_hidden_objects", False),
                             getattr(scene, "show_hidden_geometry", False))
        hidden_moved = False
        # ``Scene.bounds()`` caches by version, and swapping layer
        # visibility here does not bump it: a bounds read during the frame
        # would outlive it, and Zoom Extents would frame the sheet's view
        # instead of the live model. Forget it on the way in and out.
        scene._bounds_cache = None
        try:
            apply_frame_camera(cam, frame, saved_view, scene)
            apply_frame_shadows(frame, scene)
            if keep_hidden is not None:
                # What is drawn, picked and collected keys on the version:
                # objects shown or hidden by the scene must be seen (the
                # edges of hidden lamp posts drew on the fountain's sheet).
                # A view-only bump — the document is not edited — and only
                # when something changed: the usual frame is the live view.
                hidden_moved = (
                    any(bool(getattr(g, "hidden", False)) != was
                        for g, was in keep_hidden)
                    or keep_hidden_shown != (
                        getattr(scene, "show_hidden_objects", False),
                        getattr(scene, "show_hidden_geometry", False)))
                if hidden_moved and hasattr(scene, "bump_view"):
                    self._own_view_bump(scene)
            # The scene's group cuts (#1776) change what is drawn the same
            # way: the caches must see them, and the live ones after.
            group_cuts_in = any(sp.active != was
                                for sp, was in keep_group_cuts)
            if (group_cuts_in and not hidden_moved
                    and hasattr(scene, "bump_view")):
                self._own_view_bump(scene)
            # A layer set not to print stays out of every sheet, whatever
            # the frame's scene shows (the visibility comes back below).
            # A scene's picture in the Scenes tab is the screen, where
            # those layers show.
            if not getattr(frame, "screen", False):
                from core.layers import hide_unprinted
                hide_unprinted(scene)
            _resync_visibility(vp)
            return fn()
        finally:
            (cam.target, cam.distance, cam.yaw, cam.pitch, cam.fov_deg,
             cam.perspective, cam.aspect, cam.up) = keep[:8]
            if keep_two_point is not None:
                cam.two_point = keep_two_point
            if keep_lens is not None:
                cam.apply_lens(keep_lens)
                cam.sensor = keep_sensor
            for ly, visible in keep[8]:
                ly.visible = visible
            scene._bounds_cache = None
            if hasattr(scene, "set_active_section"):
                scene.set_active_section(keep_section[0])
                scene.show_section_planes = keep_section[1]
                scene.show_section_cuts = keep_section[2]
            group_cuts_moved = False
            for sp, was in keep_group_cuts:
                group_cuts_moved |= sp.active != was
                sp.active = was
            if hasattr(scene, "set_active_section_box"):
                scene.set_active_section_box(live_box)
            if hasattr(scene, "display_style"):
                scene.display_style = keep_style
            for obj, visible in keep_georef:
                obj.visible = visible
            if keep_shadows is not None:
                apply_shadow_state(scene, keep_shadows)
            if keep_hidden is not None:
                for g, was in keep_hidden:
                    g.hidden = was
                (scene.show_hidden_objects,
                 scene.show_hidden_geometry) = keep_hidden_shown
                if hidden_moved and hasattr(scene, "bump_view"):
                    self._own_view_bump(scene)
            if (group_cuts_moved and not hidden_moved
                    and hasattr(scene, "bump_view")):
                # The cuts drawn key on the version: the live ones must
                # be seen again.
                self._own_view_bump(scene)
            # And back: the live view draws its own layers' glass again.
            _resync_visibility(vp)
            # The live view gets its camera and objects back — redrawn now
            # when it shows, when it comes back when this window covers it:
            # a repaint of the covered model window waits ~1 s on the
            # compositor, once per frame rendered or cota reprojected (6 s
            # to open a sheet of the final plaza, 0.7 s of it work, 19-11).
            later = getattr(self._window, "update_viewport_when_seen", None)
            if later is not None:
                later()
            else:
                vp.update()

    def frame_is_perspective(self, frame) -> bool:
        """Whether *frame* renders with a vanishing point. A plain read of
        the frame's own switch — kept as a method so every caller asks the
        same question and a future «inherit from the scene» has one place
        to live."""
        return bool(getattr(frame, "perspective", False))

    #: Above this many hard edges the EXACT hidden-line snap pass (minutes
    #: on a photogrammetry-scale scene — it is O(edges × triangles)) gives
    #: way to projecting every edge point without occlusion: instant, and
    #: an occasional snap to a hidden vertex beats a frozen composer.
    _EXACT_SNAP_EDGE_BUDGET = 20_000

    def _scene_geometry(self):
        """collect_geometry(scene), cached — camera-independent, so every
        frame (and every re-snap) shares one collection. Follows the same
        staleness rule as the frame renders: refreshed when the composer
        reopens or a frame is explicitly refreshed, not on sheet edits.
        Keyed on the visibility too: a frame whose scene matches the live
        one shares it, but the live layers may have moved since it was
        built — a scene recalled while the version signal is still on its
        way — and serving the old collection would draw the old layers
        (#1450: a copied frame came back with the ORIGINAL portal's
        layers). A rebuild then re-collects from the layers as they are
        now, not from the pick index: the index OMITS the faces of hidden
        layers outright, so re-reading it under the new layers still
        shows the old ones."""
        cached = getattr(self, "_geom_cache", None)
        sig = self._visibility_sig()
        if cached is not None and getattr(self, "_geom_cache_sig", None) == sig:
            return cached
        vp = self._window.viewport
        now = getattr(vp, "hlr_geometry_now", None)
        if now is not None and getattr(self, "_geom_cache_sig", None) is not None:
            self._geom_cache = now()   # layers as they are switched NOW
        else:
            fast = getattr(vp, "hlr_geometry", None)
            if fast is not None:
                self._geom_cache = fast()           # arrays, ~30 ms
            else:                                   # stub viewports (tests)
                self._geom_cache = self._collect_geometry_arrays()
        self._geom_cache_sig = sig
        return self._geom_cache

    def _collect_geometry_arrays(self):
        """collect_geometry(scene) as the arrays :meth:`_scene_geometry`
        hands out — the slow Python walk, which honours the layers as they
        are switched NOW."""
        from core.hlr import collect_geometry
        import numpy as np
        tris, hard, soft = collect_geometry(self._scene())
        nan3 = (float("nan"),) * 3
        return (
            np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3),
            np.asarray(hard, dtype=np.float64).reshape(-1, 2, 3),
            np.asarray([(p0, p1) for p0, p1, _a, _b in soft],
                       dtype=np.float64).reshape(-1, 2, 3),
            np.asarray([(na, nan3 if nb is None else nb)
                        for _p0, _p1, na, nb in soft],
                       dtype=np.float64).reshape(-1, 2, 3))

    def _visibility_sig(self) -> tuple:
        """Which layers and map / terrain objects are switched on, now —
        and which objects are hidden: a detail scene hides all but one, and
        a frame of it collected the live model's lines (the edges of hidden
        posts and pines drew on the fountain's sheet, 16-11). See
        :func:`core.saved_views.visibility_sig` (#1450)."""
        return visibility_sig(self._scene())

    def _frame_geometry(self, live_sig: tuple):
        """The geometry a frame shows — called with its camera applied.

        The shared collection (:meth:`_scene_geometry`) is the LIVE model's:
        the viewport's fast arrays take their triangles from a pick index
        built with the live layers. A frame whose scene switches other
        layers on — the upper floor's plan, while the model shows the
        attic — found none of its walls there: nothing on that sheet would
        snap. Such a frame gets its own collection, kept per set of
        layers, until the model changes. *live_sig* is
        :meth:`_visibility_sig` taken OUTSIDE the frame."""
        sig = self._visibility_sig()
        if sig == live_sig:
            return self._scene_geometry()
        by_sig = getattr(self, "_geom_by_sig", None)
        if by_sig is None:
            by_sig = self._geom_by_sig = {}
        geometry = by_sig.get(sig)
        if geometry is None:
            # From each visible placement's cached arrays — not the
            # per-face walk, ~20 s on a big plaza (2026-11-12).
            now = getattr(self._window.viewport, "hlr_geometry_now", None)
            geometry = by_sig[sig] = (now() if now is not None
                                      else self._collect_geometry_arrays())
        return geometry

    def _scene_circles(self) -> list:
        """collect_circles(scene), cached like :meth:`_scene_geometry` —
        the walk over every face (1.3 s on the 116 000-face plaza) happens
        once per collection, not once per frame; each frame then only
        projects what it can see."""
        cached = getattr(self, "_circles_cache", None)
        if cached is None:
            from core.hlr import collect_circles
            cached = self._circles_cache = collect_circles(self._scene())
        return cached

    def _invalidate_geometry_caches(self) -> None:
        """The model may have changed: drop the collected geometry and
        every frame's snap set (renders are handled by their own caches)."""
        self._geom_cache = None
        self._geom_cache_sig = None
        self._geom_by_sig = None
        self._circles_cache = None
        self.snap_cache.clear()
        self.edge_snap_cache.clear()
        self.circle_cache.clear()

    def frame_circles(self, frame: MarcoVista) -> list:
        """The model's circles and arcs as *frame* shows them —
        ``[(cx, cy, r)]`` in PAGE millimetres — but only the ones FACE-ON
        to the frame's view: a circle seen obliquely is an ellipse on
        paper and has no radius to dimension. A perspective frame has
        none (a radius there is a picture, not a measure). Cached by frame
        id, dropped with the geometry caches."""
        import math as _math
        import numpy as np
        cached = self.circle_cache.get(id(frame))
        if cached is not None:
            return cached
        if self.frame_is_perspective(frame):
            self.circle_cache[id(frame)] = []
            return []
        from core.composition import frame_page_projector
        from core.hlr import _to_cam, camera_basis, drawing_basis
        circles = self._scene_circles()

        def run():
            vp = self._window.viewport
            eye, right, up, fwd = camera_basis(vp.camera)
            local = frame_page_projector(frame, vp.camera)
            out = []
            for c, r, n in circles:
                if abs(n.x() * fwd[0] + n.y() * fwd[1]
                       + n.z() * fwd[2]) < 0.9995:
                    continue                       # seen at a slant
                c3 = np.array([c.x(), c.y(), c.z()], dtype=np.float64)
                # the centre and a point one radius away ALONG THE VIEW's
                # right, which lies in the face's plane: their distance on
                # paper is the radius at the frame's scale (placed as the
                # frame draws them: an oblique view slides both alike)
                pts = _to_cam(np.stack([c3, c3 + right * r]),
                              *drawing_basis(vp.camera))
                px, py = local(pts[0][0], pts[0][1], pts[0][2])
                qx, qy = local(pts[1][0], pts[1][1], pts[1][2])
                out.append((frame.x_mm + float(px), frame.y_mm + float(py),
                            float(_math.hypot(qx - px, qy - py))))
            return out

        out = self._with_frame_camera(frame, run)
        self.circle_cache[id(frame)] = out
        return out

    def circle_at(self, x_mm: float, y_mm: float, thr_mm: float):
        """The circle or arc whose RING passes within *thr_mm* of the page
        point — ``(cx, cy, r)`` or None. It is looked for in the frame
        under the point, so the radius tool can take the centre and the
        radius from one click on the arc, as AutoCAD does, instead of
        asking for a centre the drawing does not mark."""
        import math as _math
        host = self.frame_at_page(x_mm, y_mm)
        if host is None:
            return None
        best = None
        for cx, cy, r in self.frame_circles(host):
            if r < 0.5:
                continue
            d = abs(_math.hypot(x_mm - cx, y_mm - cy) - r)
            if d <= thr_mm and (best is None or d < best[0]):
                best = (d, (cx, cy, r))
        return best[1] if best else None

    def _frame_page_stamp(self, frame: MarcoVista) -> tuple:
        """The page geometry ``frame_snap_points`` projects through, so its
        cache can tell **by itself** whether the pair it holds still belongs
        to where the frame is.

        A move must not depend on whoever moved it remembering to drop the
        cache: a drag lands in ``push_geometry_edit`` and an undo in
        ``_on_history_change`` -> ``_rebuild_after_change``, and neither of
        them forgets anything. The style and the hidden-lines switch are in
        it too: they decide whether the edges behind the faces snap."""
        return (frame.x_mm, frame.y_mm, frame.w_mm, frame.h_mm,
                frame.style, bool(getattr(frame, "hidden_lines", False)))

    def _frame_sees_through(self, frame: MarcoVista) -> bool:
        """Whether *frame* draws the edges hidden behind faces — a
        Wireframe or X-ray style, or hidden lines inked dashed — so its
        snap set must hold them. Called with the frame's camera applied:
        a «Model style» frame bound to a scene takes that scene's style."""
        if getattr(frame, "hidden_lines", False):
            return True
        key = {"lineas": "style:Wireframe"}.get(frame.style, frame.style)
        if isinstance(key, str) and key.startswith("style:"):
            from core.style import style_by_name
            style = style_by_name(key[6:])
        elif key == "sombreado":
            style = getattr(self._window.viewport.scene, "display_style",
                            None)
        else:
            return False
        # X-ray is a flag of the style since #1218, not a face mode.
        from core.style import sees_through_faces
        return style is not None and sees_through_faces(style)

    def frame_snap_points(self, frame: MarcoVista):
        """Snappable geometry points of *frame*'s view — an ``(M, 2)`` array
        in PAGE millimetres paired with the same points in WORLD metres
        ``(M, 3)`` (the anchor data): every edge endpoint plus each edge's
        midpoint. Cached by frame id *and* the page geometry it was computed
        at: a frame moved behind the cache's back (a drag, an undo) must
                never be read with the endpoints of where it used to be. Small scenes
        use the same exact hidden-line pass the vector style uses (a point
        only snaps where the drawing shows an edge); big scenes project every
        edge without the visibility kernel (see ``_EXACT_SNAP_EDGE_BUDGET``)."""
        import numpy as np
        stamp = self._frame_page_stamp(frame)
        cached = self.snap_cache.get(id(frame))
        if cached is not None and cached[0] == stamp:
            return cached[1]

        from core.composition import frame_page_projector
        from core.hlr import KIND_HIDDEN, _to_cam, drawing_basis, hlr_drawing

        live_sig = self._visibility_sig()       # taken OUTSIDE the frame

        def page_mapper():
            local = frame_page_projector(
                frame, self._window.viewport.camera)

            def to_page(mx, my, mz=None):
                px, py = local(mx, my, mz)
                return (frame.x_mm + px, frame.y_mm + py)
            return to_page

        def clip_mask(arr):
            return ((arr[:, 0] >= frame.x_mm - 0.5)
                    & (arr[:, 0] <= frame.x_mm + frame.w_mm + 0.5)
                    & (arr[:, 1] >= frame.y_mm - 0.5)
                    & (arr[:, 1] <= frame.y_mm + frame.h_mm + 0.5))

        def clip(arr, warr):
            m = clip_mask(arr)
            return arr[m], warr[m]

        #: how many of the points are DRAWN edges (the rest hidden ones);
        #: None = all of them
        visible = [None]

        def run_exact(geometry, hidden: bool = False):
            vp = self._window.viewport
            # ``hidden``: the edges behind the faces too — still through
            # the section cut and the layers, as the frame draws them.
            d = hlr_drawing(vp.scene, vp.camera, geometry=geometry,
                            profiles=False, fills=False, hidden=hidden)
            segs, world = d.segs, d.world
            if not len(segs):
                return np.empty((0, 2)), np.empty((0, 3))
            if hidden:
                # the drawn edges FIRST, the hidden ones after them: the
                # snap looks through the first ``visible`` points before
                # the rest (see ``frame_snap_visible``)
                order = np.argsort(np.asarray(d.kinds) == KIND_HIDDEN,
                                   kind="stable")
                segs, world = segs[order], world[order]
                visible[0] = 3 * int((np.asarray(d.kinds)
                                      != KIND_HIDDEN).sum())
            to_page = page_mapper()
            pts = []
            wpts = []
            page_segs = []
            for (x0, y0, x1, y1), (w0, w1) in zip(segs, world):
                pts.append(to_page(x0, y0))
                pts.append(to_page(x1, y1))
                pts.append(to_page((x0 + x1) / 2, (y0 + y1) / 2))
                wpts.extend((w0, w1, (w0 + w1) / 2))
                page_segs.append((*pts[-3], *pts[-2]))
            # A point ALONG an edge (#1219) keeps to the drawn edges: the
            # hidden ones of a see-through frame offer their points only.
            drawn = len(page_segs) if visible[0] is None else visible[0] // 3
            self.edge_snap_cache[id(frame)] = (stamp, _clip_snap_edges(
                frame, np.array(page_segs[:drawn]).reshape(-1, 4),
                np.asarray(world)[:drawn].reshape(-1, 2, 3), None))
            pts, wpts = np.array(pts), np.array(wpts)
            if visible[0] is not None:
                visible[0] = int(clip_mask(pts)[:visible[0]].sum())
            return clip(pts, wpts)

        def run_fast(geometry):
            _tris, hard, soft, _soft_n = geometry
            vp = self._window.viewport
            E = np.concatenate([np.asarray(hard, dtype=np.float64),
                                np.asarray(soft, dtype=np.float64)])
            if not len(E):
                return np.empty((0, 2)), np.empty((0, 3))
            eye, right, up, fwd = drawing_basis(vp.camera)
            a3 = _to_cam(E[:, 0, :], eye, right, up, fwd)
            b3 = _to_cam(E[:, 1, :], eye, right, up, fwd)
            to_page = page_mapper()
            cam = np.concatenate([a3, b3, (a3 + b3) / 2.0])
            world = np.concatenate([E[:, 0, :], E[:, 1, :],
                                    (E[:, 0, :] + E[:, 1, :]) / 2.0])
            px, py = to_page(cam[:, 0], cam[:, 1], cam[:, 2])
            return clip(np.stack([px, py], axis=1), world)

        def run():
            # The geometry of the layers THIS frame shows, not the live
            # model's (see ``_frame_geometry``).
            geometry = self._frame_geometry(live_sig)
            _tris, hard, soft, _soft_n = geometry
            # The exact pass goes through ``hlr_drawing``, which projects
            # in PARALLEL: a perspective frame always takes the projected
            # path, whose points carry their depth.
            exact = (len(hard) + len(soft) <= self._EXACT_SNAP_EDGE_BUDGET
                     and not self.frame_is_perspective(frame))
            if not exact:
                return run_fast(geometry)
            # A frame that draws the edges behind the faces snaps to them
            # too. Through the exact pass, asked for its hidden edges: a
            # raw projection of every edge also offered the floors above a
            # plan's cut, whose corners then beat the drawn ones.
            return run_exact(geometry,
                             hidden=self._frame_sees_through(frame))
        pair = self._with_frame_camera(frame, run)
        self.snap_cache[id(frame)] = (stamp, pair, visible[0])

        return pair

    def frame_snap_edges(self, frame: MarcoVista):
        """The edges of *frame*'s view a point along them can snap to:
        ``(page (E, 4), world (E, 2, 3), depth (E, 2) or None)``, the same
        edges ``frame_snap_points`` takes its points from. The depth comes
        with a perspective frame, where the middle of an edge on the page is
        not its middle in the model. Built on the first look, not with the
        points: a sheet whose cotas all land on corners never pays for it."""
        import numpy as np
        stamp = self._frame_page_stamp(frame)
        cached = self.edge_snap_cache.get(id(frame))
        if cached is not None and cached[0] == stamp:
            return cached[1]

        from core.composition import frame_page_projector
        from core.hlr import _to_cam, drawing_basis, hlr_view

        live_sig = self._visibility_sig()       # taken OUTSIDE the frame
        empty = (np.empty((0, 4)), np.empty((0, 2, 3)), None)
        perspective = self.frame_is_perspective(frame)

        def run():
            # the layers THIS frame shows, as its points (``_frame_geometry``)
            geometry = self._frame_geometry(live_sig)
            _tris, hard, soft, _soft_n = geometry
            vp = self._window.viewport
            local = frame_page_projector(frame, vp.camera)
            if (len(hard) + len(soft) <= self._EXACT_SNAP_EDGE_BUDGET
                    and not perspective):
                segs, world = hlr_view(vp.scene, vp.camera, return_world=True,
                                       geometry=geometry)
                if not len(segs):
                    return empty
                segs = np.asarray(segs, dtype=np.float64)
                x0, y0 = local(segs[:, 0], segs[:, 1])
                x1, y1 = local(segs[:, 2], segs[:, 3])
                world = np.asarray(world, dtype=np.float64)
                depth = None
            else:
                world = np.concatenate([np.asarray(hard, dtype=np.float64),
                                        np.asarray(soft, dtype=np.float64)])
                if not len(world):
                    return empty
                eye, right, up, fwd = drawing_basis(vp.camera)
                a = _to_cam(world[:, 0, :], eye, right, up, fwd)
                b = _to_cam(world[:, 1, :], eye, right, up, fwd)
                depth = None
                if perspective:
                    # An edge reaching behind the eye has no line on the page.
                    front = (a[:, 2] > 1e-3) & (b[:, 2] > 1e-3)
                    a, b, world = a[front], b[front], world[front]
                    depth = np.stack([a[:, 2], b[:, 2]], axis=1)
                x0, y0 = local(a[:, 0], a[:, 1], a[:, 2])
                x1, y1 = local(b[:, 0], b[:, 1], b[:, 2])
            page = np.stack([x0 + frame.x_mm, y0 + frame.y_mm,
                             x1 + frame.x_mm, y1 + frame.y_mm], axis=1)
            return _clip_snap_edges(frame, page, world, depth)

        edges = self._with_frame_camera(frame, run)
        self.edge_snap_cache[id(frame)] = (stamp, edges)
        return edges

    def _frame_world_to_page(self, frame: MarcoVista, world_pts):
        """Project points in WORLD metres to PAGE millimetres through
        *frame*'s camera — the inverse trip of a snap hit."""
        import numpy as np
        from core.composition import frame_page_projector
        from core.hlr import _to_cam, drawing_basis

        def run():
            vp = self._window.viewport
            eye, right, up, fwd = drawing_basis(vp.camera)
            cam = _to_cam(np.asarray(world_pts, dtype=np.float64),
                          eye, right, up, fwd)
            to_page = frame_page_projector(frame, vp.camera)
            out = []
            for mx, my, mz in cam:
                px, py = to_page(mx, my, mz)
                out.append((frame.x_mm + px, frame.y_mm + py))
            return out

        return self._with_frame_camera(frame, run)

    def _follow_anchor(self, item, attr: str) -> bool:
        """Carry ``item.<attr>`` (a world point) along with the model vertex
        it was placed on, however far that vertex moved — the re-snap below
        only reaches 2.5 paper mm (#854, @cescmari: a face pushed further
        left the cota behind). The hold is the model dimensions' own
        :class:`VertexAnchor`, taken while the point still sits on the
        vertex and kept for the session; vertex identity survives move,
        scale and undo. True when the hold answered (moved or not), so the
        nearest-point re-snap is not needed; False leaves it to that."""
        from PySide6.QtGui import QVector3D
        from core.dimension import resolve_vertex_anchor
        try:
            scene = self._scene()
        except Exception:  # noqa: BLE001 — no model behind the composer
            return False
        holds = self.__dict__.setdefault("_anchor_holds", {})
        cur = getattr(item, attr, None)
        if not cur:
            return False
        key = (id(item), attr)
        held = holds.get(key)
        if held is None or held[0] is not item or held[1] != list(cur):
            hold = resolve_vertex_anchor(scene, QVector3D(*cur))
            holds[key] = (item, list(cur), hold)
            return hold is not None
        hold = held[2]
        if hold is None:
            return False
        p = hold.position(scene)
        if p is None:                     # erased or welded away: let go
            holds[key] = (item, list(cur), None)
            return False
        now = [float(p.x()), float(p.y()), float(p.z())]
        if now != list(cur):
            setattr(item, attr, now)
            holds[key] = (item, now, hold)
        return True

    def _note_anchor_kinds(self) -> None:
        """Whether each new anchored point sits on a corner or along an edge,
        decided now, while the model is the one it was placed on: the rebuild
        that would see it is deferred, and an edit may come first."""
        memo = self.__dict__.setdefault("_edge_anchor_kinds", {})
        frames = {f.uid: f for f in self.comp.frames if f.uid}
        points = [(ct, a) for ct in self.comp.cotas if ct.anchored
                  for a in ("a_world", "b_world")]
        points += [(it, "a_world")
                   for it in (*(getattr(self.comp, "etiquetas", None) or []),
                              *(getattr(self.comp, "niveles", None) or []))
                   if it.anchored]
        for item, attr in points:
            frame = frames.get(item.anchor_uid)
            held = memo.get((id(item), attr))
            if frame is None or (held is not None and held[0] is item):
                continue
            try:
                _pts, wpts = self.frame_snap_points(frame)
                _resnap_anchor(memo, item, attr, wpts, 0.0,
                               lambda f=frame: self.frame_snap_edges(f))
            except Exception:  # noqa: BLE001 — never in the way of an edit
                pass

    def _reproject_anchored_cotas(self) -> None:
        """Anchored cotas follow the model: re-attach each 3D anchor to the
        nearest CURRENT snap point within a small paper tolerance (the
        wall moved → the cota moves with it, and the label re-measures),
        then reproject through the frame's camera so moving/rescaling the
        frame or changing its view keeps the cota true. Derived-state
        sync, like the render caches — never an undo step."""
        import numpy as np
        frames = {f.uid: f for f in self.comp.frames if f.uid}
        # The fake reprojector of the tests has no model to follow.
        follow = getattr(self, "_follow_anchor", None) or (lambda *_: False)
        # Nor does it have edges: its anchors can only sit on points.
        edges_of = getattr(self, "frame_snap_edges", None) or (lambda _: None)
        memo = self.__dict__.setdefault("_edge_anchor_kinds", {})
        for ct in self.comp.cotas:
            if not ct.anchored:
                continue
            frame = frames.get(ct.anchor_uid)
            if frame is None:
                continue                  # frame gone: a free paper cota now
            try:
                # The frame's snap points only when an end needs them: an
                # end held by its vertex (``follow``) does not, and building
                # them for a frame with other layers cost 1.3 s on opening
                # a big model's sheet.
                snap = []

                def wpts_of(frame=frame, snap=snap):
                    if not snap:
                        snap.append(self.frame_snap_points(frame)[1])
                    return snap[0]
                # 2.5 paper mm at the frame scale, hard-capped at 0.5 m —
                # at 1:1000 an uncapped tolerance is 2.5 m and captures
                # unrelated vertices.
                tol = min(2.5 * frame.scale_n / 1000.0, 0.5)
                old_pages = self._frame_world_to_page(
                    frame, [ct.a_world, ct.b_world])
                for attr, (px, py) in zip(("a_world", "b_world"),
                                          old_pages):
                    if follow(ct, attr):
                        continue
                    # An anchor whose point projects OUTSIDE the frame is
                    # clipped from the snap set, not moved — re-snapping it
                    # would capture whatever visible point is nearest.
                    inside = (frame.x_mm - 0.5 <= px
                              <= frame.x_mm + frame.w_mm + 0.5
                              and frame.y_mm - 0.5 <= py
                              <= frame.y_mm + frame.h_mm + 0.5)
                    if not inside:
                        continue
                    setattr(ct, attr, _resnap_anchor(
                        memo, ct, attr, wpts_of(), tol,
                        lambda: edges_of(frame)))
                (ax, ay), (bx, by) = self._frame_world_to_page(
                    frame, [ct.a_world, ct.b_world])
                ct.x_mm, ct.y_mm = ax, ay
                ct.dx_mm, ct.dy_mm = bx - ax, by - ay
                ct.scale_n = frame.scale_n
            except Exception:  # noqa: BLE001 — a broken projection must
                pass           # never take the composer down; cota stays put
        # Labels: the pointed-at spot follows the model; the text stays.
        for et in getattr(self.comp, "etiquetas", []) or []:
            if not et.anchored:
                continue
            frame = frames.get(et.anchor_uid)
            if frame is None:
                continue
            try:
                tol = min(2.5 * frame.scale_n / 1000.0, 0.5)
                (px, py), = self._frame_world_to_page(frame, [et.a_world])
                inside = (frame.x_mm - 0.5 <= px <= frame.x_mm + frame.w_mm + 0.5
                          and frame.y_mm - 0.5 <= py
                          <= frame.y_mm + frame.h_mm + 0.5)
                if follow(et, "a_world"):
                    inside = False
                if inside:
                    _pts, wpts = self.frame_snap_points(frame)
                    et.a_world = _resnap_anchor(
                        memo, et, "a_world", wpts, tol,
                        lambda: edges_of(frame))
                (px, py), = self._frame_world_to_page(frame, [et.a_world])
                et.ax_mm, et.ay_mm = px - et.x_mm, py - et.y_mm
            except Exception:  # noqa: BLE001
                pass
        # …and every extra leader that is anchored, the same way.
        for et in getattr(self.comp, "etiquetas", []) or []:
            for ld in getattr(et, "leaders", None) or []:
                frame = frames.get(ld.get("anchor_uid") or "")
                if frame is None or not ld.get("a_world"):
                    continue
                try:
                    (px, py), = self._frame_world_to_page(frame, [ld["a_world"]])
                    ld["ax_mm"], ld["ay_mm"] = px - et.x_mm, py - et.y_mm
                except Exception:  # noqa: BLE001
                    pass
        # Level marks: the point follows the model (and so does the height
        # it reads); the mark keeps its slide from the point.
        for nv in getattr(self.comp, "niveles", []) or []:
            if not nv.anchored:
                continue
            frame = frames.get(nv.anchor_uid)
            if frame is None:
                continue
            try:
                tol = min(2.5 * frame.scale_n / 1000.0, 0.5)
                (px, py), = self._frame_world_to_page(frame, [nv.a_world])
                inside = (frame.x_mm - 0.5 <= px <= frame.x_mm + frame.w_mm + 0.5
                          and frame.y_mm - 0.5 <= py
                          <= frame.y_mm + frame.h_mm + 0.5)
                if follow(nv, "a_world"):
                    inside = False
                if inside:
                    _pts, wpts = self.frame_snap_points(frame)
                    nv.a_world = _resnap_anchor(
                        memo, nv, "a_world", wpts, tol,
                        lambda: edges_of(frame))
                (px, py), = self._frame_world_to_page(frame, [nv.a_world])
                nv.x_mm, nv.y_mm = px - nv.ax_mm, py - nv.ay_mm
            except Exception:  # noqa: BLE001
                pass

    def nearest_snap_point(self, x_mm: float, y_mm: float, thr_mm: float,
                           edges: bool = True):
        """Nearest frame snap point to (x_mm, y_mm) within *thr_mm*, or
        None. Returns ``(x, y, world_xyz, frame)`` — the page position, the
        matching model point in world metres, and the frame it belongs to.
        Searches every frame whose rectangle contains the cursor first, then
        all frames (so an edge just past a frame border still catches).

        Endpoints and midpoints win, so a corner keeps catching as it always
        has; with none in reach and *edges* on, the closest point along an
        edge the view shows answers (#1219), flagged ``on_edge``."""
        import numpy as np
        frames = [f for f in self.comp.frames
                  if not getattr(f, "hidden", False)]  # hidden views: none
        # The DRAWN edges first; the edges a see-through frame shows behind
        # the faces only when nothing drawn is in reach — they are many,
        # and crowding the drawn corners they took the snap off them.
        for hidden_pass in (False, True):
            best = None
            best_d2 = thr_mm * thr_mm
            for frame in frames:
                pts, wpts = self.frame_snap_points(frame)
                nv = self.frame_snap_visible(frame)
                sl = (slice(nv, None) if hidden_pass else slice(0, nv))
                pts, wpts = pts[sl], wpts[sl]
                if not len(pts):
                    continue
                d2 = ((pts[:, 0] - x_mm) ** 2 + (pts[:, 1] - y_mm) ** 2)
                i = int(np.argmin(d2))
                if d2[i] < best_d2:
                    best_d2 = float(d2[i])
                    best = (float(pts[i, 0]), float(pts[i, 1]),
                            (float(wpts[i, 0]), float(wpts[i, 1]),
                             float(wpts[i, 2])), frame)
            if best is not None:
                return best
        # No point in reach, drawn or hidden: a point along a drawn edge.
        if edges:
            return self._nearest_snap_on_edge(x_mm, y_mm, thr_mm)
        return None

    def frame_snap_visible(self, frame: MarcoVista) -> int:
        """How many of :meth:`frame_snap_points` lie on DRAWN edges — they
        come first; the rest are edges hidden behind faces, which only a
        see-through frame offers. All of them when the cache says
        nothing (an older entry, a fast pass)."""
        self.frame_snap_points(frame)
        cached = self.snap_cache.get(id(frame))
        nv = cached[2] if cached is not None and len(cached) > 2 else None
        return len(cached[1][0]) if nv is None else nv

    def _nearest_snap_on_edge(self, x_mm: float, y_mm: float, thr_mm: float):
        """The closest point along a shown edge within *thr_mm*, as a
        :class:`_EdgeSnapHit`, or None."""
        best = None
        best_d2 = thr_mm * thr_mm
        for frame in self.comp.frames:
            if getattr(frame, "hidden", False):
                continue
            hit = _closest_on_snap_edges(
                self.frame_snap_edges(frame), frame, x_mm, y_mm)
            if hit is not None and hit[0] < best_d2:
                best_d2 = hit[0]
                best = _EdgeSnapHit((hit[1], hit[2], hit[3], frame))
        return best

    def compute_hlr(self, frame: MarcoVista):
        """Hidden-line segments of *frame*'s view in PAPER millimetres
        (frame-local), cached by frame identity."""
        import numpy as np
        from core.composition import model_height_for_frame
        from core.hlr import hlr_drawing
        live_sig = self._visibility_sig()       # taken OUTSIDE the frame

        def run():
            from core.layers import (cut_fill_colours, cut_hatch_forms,
                                     cut_hatch_grounds,
                                     cut_hatch_inks, cut_hatches,
                                     layer_lines_wanted, line_styles,
                                     unprinted)
            vp = self._window.viewport
            coloured = bool(getattr(frame, "layer_colours", False))
            filled = (getattr(frame, "cut_fill", "solid")
                      or "solid") != "none"
            fill_by_layer = (bool(getattr(frame, "cut_fill_by_layer", False))
                             and filled)
            hatches = cut_hatches(vp.scene) if filled else {}
            by_layer = (layer_lines_wanted(vp.scene) or coloured
                        or fill_by_layer or bool(hatches))
            # The shared geometry is collected once for every frame; with a
            # layer left out of the sheets this one is collected fresh,
            # without it.
            fresh = by_layer or bool(unprinted(vp.scene))
            drawing = hlr_drawing(
                vp.scene, vp.camera,
                geometry=None if fresh else self._frame_geometry(live_sig),
                profiles=bool(getattr(frame, "profiles", True)),
                fills=(getattr(frame, "cut_fill", "solid") or "solid")
                != "none",
                hidden=bool(getattr(frame, "hidden_lines", False)),
                layers=by_layer, depth_layers=grain_layers(vp.scene))
            style = getattr(vp.scene, "display_style", None)
            self.hlr_styles[id(frame)] = (
                (drawing.layers, line_styles(
                    vp.scene, coloured
                    or bool(getattr(style, "color_by_layer", False))))
                if drawing.layers is not None else None)
            segs = drawing.segs
            model_h = model_height_for_frame(frame.h_mm, frame.scale_n)
            k = frame.h_mm / model_h                 # paper mm per metre
            half_h = model_h / 2.0
            half_w = half_h * (frame.w_mm / frame.h_mm)
            if len(segs):
                out = np.empty_like(segs)
                out[:, 0] = (segs[:, 0] + half_w) * k
                out[:, 1] = (half_h - segs[:, 1]) * k
                out[:, 2] = (segs[:, 2] + half_w) * k
                out[:, 3] = (half_h - segs[:, 3]) * k
            else:
                out = segs
            fills = []
            for ring in drawing.loops:
                mm = np.empty_like(ring)
                mm[:, 0] = (ring[:, 0] + half_w) * k
                mm[:, 1] = (half_h - ring[:, 1]) * k
                fills.append(mm)
            looks = None
            ring_layers = drawing.loop_layers
            if (fill_by_layer or hatches) and ring_layers is not None:
                table = cut_fill_colours(vp.scene) if fill_by_layer else {}
                grounds = cut_hatch_grounds(vp.scene)
                inks = cut_hatch_inks(vp.scene)
                forms = cut_hatch_forms(vp.scene, float(frame.scale_n or 100.0))
                # What kind of cut the frame shows: masonry is drawn one way
                # in a plan and another in a vertical section.
                cut = section_cut_kind(vp.scene)
                forms = {tag: dict(f, cut=cut) for tag, f in forms.items()}

                def qc(table, tag):
                    return (QColor.fromRgbF(*table[tag][:3])
                            if tag in table else None)

                def form_of(i, tag):
                    # Timber: how far this ring's piece runs through the
                    # plane, paper mm — its grain, from the 3D piece.
                    form = forms.get(tag)
                    d = (drawing.loop_depths[i] if drawing.loop_depths
                         else None)
                    return form if d is None or form is None \
                        else dict(form, depth=round(d * k, 4))
                looks = [(qc(table, tag), hatches.get(tag),
                          qc(grounds, tag), qc(inks, tag), form_of(i, tag))
                         for i, tag in enumerate(ring_layers)]
            self._stale.discard(id(frame))
            self.hlr_cache[id(frame)] = out
            self.hlr_kinds[id(frame)] = drawing.kinds
            self.hlr_fills[id(frame)] = fills
            self.hlr_fill_styles[id(frame)] = looks
            return out

        return self._with_frame_camera(frame, run)

    def model_view_segments(self, frame: MarcoVista):
        """The frame's hidden-line view in MODEL units (metres, view
        plane) — what the DXF bridge to IngeCAD writes."""
        return self.model_view_drawing(frame).segs

    def dxf_cut_layers(self, frame: MarcoVista) -> tuple:
        """The cut hatches and fills of *frame*'s view for its DXF
        (:func:`dxf_cut_layers`), drawn as the frame draws them. Nothing when
        the frame fills nothing."""
        from core.composition import model_height_for_frame
        if (getattr(frame, "cut_fill", "solid") or "solid") == "none":
            return [], []
        scale_n = float(frame.scale_n or 100.0)
        k = frame.h_mm / model_height_for_frame(frame.h_mm, scale_n)
        frame_scale = max(0.2, float(getattr(frame, "cut_hatch_mm", 1.5)
                                     or 1.5) / 1.5)
        vp = self._window.viewport
        # The viewport's arrays with their layers (a stand-in without them
        # walks the model, as before).
        tagged = getattr(vp, "hlr_geometry", None)
        return self._with_frame_camera(frame, lambda: dxf_cut_layers(
            vp.scene, vp.camera, scale_n, k, frame_scale,
            geometry=tagged(tags=True) if tagged is not None else None))

    def dxf_hatch_groups(self, frame: MarcoVista) -> list:
        """The line groups of :meth:`dxf_cut_layers` alone."""
        return self.dxf_cut_layers(frame)[0]

    def model_view_drawing(self, frame: MarcoVista, for_dxf: bool = False):
        """The frame's classified line drawing (core.hlr.HlrDrawing) in
        MODEL units: segments + cut / profile / edge classes, no fills.
        ``for_dxf``: split by layer whenever the model has layers, each with
        its colour — a CAD file arrives organised, its layers coloured as
        CAD users expect (the sheet itself still prints black)."""
        from core.hlr import hlr_drawing

        def run():
            from core.layers import layer_lines_wanted, unprinted
            vp = self._window.viewport
            by_layer = layer_lines_wanted(vp.scene) or (
                for_dxf and len(getattr(vp.scene, "layers", ())) > 1)
            fresh = by_layer or bool(unprinted(vp.scene))   # see compute_hlr
            drawing = hlr_drawing(vp.scene, vp.camera,
                                  geometry=(None if fresh
                                            else self._scene_geometry()),
                                  profiles=bool(getattr(frame, "profiles",
                                                        True)),
                                  fills=False,
                                  hidden=bool(getattr(frame, "hidden_lines",
                                                      False)),
                                  layers=by_layer)
            if drawing.layers is not None:
                # What the DXF export needs to write each layer as itself.
                from core.layers import line_styles
                style = getattr(vp.scene, "display_style", None)
                drawing.styles = line_styles(
                    vp.scene, for_dxf
                    or bool(getattr(style, "color_by_layer", False)))
            return drawing

        return self._with_frame_camera(frame, run)

    def place_scene_at(self, name: str, x_mm=None, y_mm=None):
        """A view of scene ``name`` on the open sheet, centred on
        (``x_mm``, ``y_mm``) — a free place on the page when not given — kept
        inside the margins, at the standard scale that fits the model in
        it. One step of this window's undo. Returns the frame."""
        from core import outliner
        scene = self._scene()
        view = next((v for v in scene.saved_views if v.name == name), None)
        if view is None:
            return None
        comp = self.comp
        pw, ph = comp.page_size_mm()
        m = float(comp.margin_mm or 0.0)
        w, h = min(120.0, pw / 2), min(90.0, ph / 2)
        if x_mm is None or y_mm is None:
            # No drop point: a free place on the page, smaller where there
            # is less room, over the others only on a full page.
            spot = None
            for k in (1.0, 0.75, 0.5, 0.35):
                spot = outliner.free_slot(comp, w * k, h * k,
                                          fallback=False)
                if spot is not None:
                    w, h = w * k, h * k
                    break
            if spot is None:
                spot = outliner.free_slot(comp, w, h)
            x_mm, y_mm = spot[0] + w / 2, spot[1] + h / 2
        x = max(m, min(float(x_mm) - w / 2, pw - m - w))
        y = max(m, min(float(y_mm) - h / 2, ph - m - h))
        f = MarcoVista(x_mm=x, y_mm=y, w_mm=w, h_mm=h,
                       view_key=f"scene:{name}",
                       scale_n=outliner.fit_scale(scene, view, w, h),
                       style=NEW_FRAME_STYLE, show_title=True)
        f.z = self._next_z()
        self._pending_sel = f
        self.history.execute(AddItemCommand(comp, f))
        QTimer.singleShot(0, self._auto_render_stale)
        self.statusBar().showMessage(tr(
            "«{scene}» placed at 1:{n}", scene=name, n=int(f.scale_n)), 4000)
        return f

    def scene_thumbnail(self, name: str):
        """A small picture of scene ``name`` (cached by name; ``forget``
        it with :meth:`forget_thumbnails`) — the scene as the screen shows
        it when it is recalled, at a size for a list. ``None`` when it
        cannot render.

        It used to be the render of a sheet frame: always parallel, at the
        scale that fits the WHOLE model, 3:2 and on white paper — a scene
        saved close up, or in perspective, came out as another, farther
        view. Now the frame is the screen's: the scene's own projection,
        field of view and distance, the viewport's shape and the scene's
        background (:meth:`screen_frame`)."""
        cache = self.__dict__.setdefault("_thumbs", {})
        if name in cache:
            return cache[name]
        scene = self._scene()
        view = next((v for v in scene.saved_views if v.name == name), None)
        if view is None:
            return None
        tmp = self.screen_frame(view)
        image = None
        try:
            image = self.render_frame(tmp)
        except Exception:                           # noqa: BLE001
            image = None
        finally:
            for c in (self.render_cache, self.hlr_cache, self.annot_cache):
                c.pop(id(tmp), None)
        if image is None or image.isNull():
            return None
        from PySide6.QtGui import QIcon, QPixmap
        icon = QIcon(QPixmap.fromImage(image.scaled(
            96, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        cache[name] = icon
        return icon

    def forget_thumbnails(self) -> None:
        self.__dict__["_thumbs"] = {}

    #: The height of a scene's picture frame, in paper mm: at RENDER_DPI it
    #: renders ~280 px tall, four times the list's picture.
    _SCREEN_FRAME_H_MM = 24.0

    def screen_frame(self, view) -> MarcoVista:
        """A frame that renders ``view`` (a saved scene) as the screen
        shows it when the scene is recalled: its projection, field of view
        and distance — a parallel scene at the height its distance gives
        the live camera, not a fit to the model — in the shape of the
        viewport, on the scene's own background, with every layer the
        scene shows (``screen``: :meth:`_with_frame_camera` does not hide
        the layers set not to print, :meth:`render_frame` draws the
        screen's hairlines and shadows)."""
        aspect = 1.5
        vp = getattr(self._window, "viewport", None)
        try:
            w, h = vp.width(), vp.height()
            if w > 0 and h > 0:
                aspect = w / h
        except (AttributeError, RuntimeError):
            pass
        aspect = max(0.25, min(4.0, aspect))
        h_mm = self._SCREEN_FRAME_H_MM
        frame = MarcoVista(w_mm=h_mm * aspect, h_mm=h_mm,
                           view_key=f"scene:{view.name}", style="sombreado",
                           paper_bg=False, perspective=bool(view.perspective),
                           cam_distance=float(view.distance),
                           cam_fov=float(view.fov_deg))
        # The live camera's parallel half-height is distance·tan(fov/2)
        # (core/camera.py); 1:N on a frame h_mm tall shows h_mm·N/1000 m.
        model_h = 2.0 * float(view.distance) * math.tan(
            math.radians(float(view.fov_deg)) / 2.0)
        frame.scale_n = max(model_h * 1000.0 / h_mm, 1e-6)
        frame.screen = True
        return frame

    def missing_scene(self, frame) -> Optional[str]:
        """The name of the scene *frame* shows when the model no longer
        has it (deleted, or renamed by an older version) — else None."""
        key = getattr(frame, "view_key", "") or ""
        if not key.startswith("scene:"):
            return None
        name = key[6:]
        views = getattr(self._scene(), "saved_views", None) or ()
        return None if any(v.name == name for v in views) else name

    def frame_is_hybrid(self, frame) -> bool:
        """Whether *frame* draws the hybrid way — its raster style's picture
        under the exact vector lines. Not the vector style itself, nor a
        perspective frame (the hidden-line pass projects in parallel)."""
        return (bool(getattr(frame, "hybrid", False))
                and frame.style != "vectorial"
                and not self.frame_is_perspective(frame))

    def _hybrid_previews(self) -> set:
        """Hybrid frames showing their quick picture (edges and all, no
        vector lines) until the next Update: the auto pass leaves them
        alone, as it leaves vector frames."""
        return self.__dict__.setdefault("_hybrid_preview_ids", set())

    def _quick_render(self, frame, whole: bool = False):
        """A render that never waits on the lines' pass: a hybrid frame
        shows its plain picture (``whole`` draws it all, as Update does)."""
        if self.frame_is_hybrid(frame) and not whole:
            return self.render_frame(frame, lines=False)
        return self.render_frame(frame)

    def render_frame(self, frame: MarcoVista,
                     lines: bool = True) -> Optional[QImage]:
        """Fill *frame*: a GL render for the raster styles, the exact
        hidden-line pass for the vector style. Cached by frame identity;
        the live viewport state always comes back untouched.

        A hybrid frame (:meth:`frame_is_hybrid`) gets both: the picture
        without its edges and the vector lines over it. ``lines`` off (the
        auto pass, a drag) skips the lines' seconds-long pass: the frame
        shows its plain picture, edges and all, and keeps its badge until
        an Update or an export draws it whole."""
        if self.missing_scene(frame) is not None:
            # Nothing to render: the frame says its scene is missing.
            for cache in (self.render_cache, self.hlr_cache):
                cache.pop(id(frame), None)
            return None
        # The model's annotations (and traced paths) are a paper overlay for
        # EVERY style: text at a paper height with a halo, never baked into
        # the render pixels (where a 9 pt screen font came out unreadably
        # small).
        self.annot_cache[id(frame)] = self.compute_annotations(frame)
        if frame.style == "vectorial" and not self.frame_is_perspective(frame):
            self.compute_hlr(frame)
            self._touch_frame_sheet(frame)      # its picture in Sheets
            return None
        hybrid = self.frame_is_hybrid(frame)
        bare = hybrid and lines                 # the picture without edges
        # By name: the Scenes tab's SceneThumbnailer borrows this method
        # and keeps only some of these caches.
        for name in ("hlr_cache", "hlr_kinds", "hlr_fills", "hlr_styles",
                     "hlr_fill_styles"):
            cache = getattr(self, name, None)
            if cache is not None:
                cache.pop(id(frame), None)
        if bare:
            self.compute_hlr(frame)
        self._hybrid_previews().discard(id(frame))

        def run():
            vp = self._window.viewport
            # The model view's own style, put back afterwards: a frame
            # render must not clear a style the window had set.
            prev = (getattr(vp, "plano_style", None),
                    getattr(vp, "style_override", None),
                    getattr(vp, "_export_edge_px", 1),
                    getattr(vp, "_export_profile_px", 1))
            try:
                # The frame draws in its own style only.
                vp.plano_style = None
                vp.style_override = None
                if frame.style in ("tecnico", "lineas"):
                    vp.plano_style = frame.style
                elif frame.style == "vectorial":
                    # A perspective frame asked for the vector style: the
                    # exact hidden-line pass projects in PARALLEL by
                    # construction, so it renders shaded instead of coming
                    # back blank. The panel greys the option out; a document
                    # can still carry the pair.
                    pass
                elif (isinstance(frame.style, str)
                        and frame.style.startswith("style:")):
                    from core.style import style_by_name
                    vp.style_override = style_by_name(frame.style[6:])
                if getattr(frame, "paper_bg", False) and vp.plano_style is None:
                    # the paper is the background: white, no sky/ground
                    from dataclasses import replace
                    vp.style_override = replace(
                        vp._effective_style(), background=(1.0, 1.0, 1.0),
                        sky=False)
                if bare:
                    # Hybrid: the vector lines draw every edge on top; the
                    # picture keeps only faces, colours and shadows.
                    from dataclasses import replace
                    vp.plano_style = None
                    vp.style_override = replace(
                        vp._effective_style(), edges=False, profiles=False,
                        back_edges=False)
                # A page picture's small render asks for its own dpi.
                dpi = self.__dict__.get("_render_dpi") or RENDER_DPI
                w_px, h_px = frame.render_px(dpi)
                screen = getattr(frame, "screen", False)
                # The edge / profile pens, in pixels at the render dpi:
                # the GL pass thickens its one-pixel lines to match. A
                # picture of the screen keeps the screen's hairlines.
                vp._export_edge_px = 1 if screen else pen_px(
                    getattr(frame, "pen_edge_mm", 0.18), dpi)
                vp._export_profile_px = 1 if screen else pen_px(
                    getattr(frame, "pen_profile_mm", 0.35), dpi)
                return vp.render_image(w_px, h_px, overlays=False,
                                       sharp_shadows=not screen)
            finally:
                (vp.plano_style, vp.style_override,
                 vp._export_edge_px, vp._export_profile_px) = prev

        image = self._with_frame_camera(frame, run)
        if image is not None and image.hasAlphaChannel():
            # The FBO read-back comes back labelled premultiplied while a
            # translucent face (the water, opacity 0.75) leaves alpha ≈ 0.8
            # under fully bright texels — invalid premultiplied data that
            # the canvas's smooth scaling turns into red and yellow blotches
            # on the water (Marco, 2026-09-02). The render already composed
            # its own background: on paper it is simply opaque.
            image = image.copy()
            # Treat the already composed RGB bytes as opaque BEFORE conversion:
            # unpremultiplying invalid bright texels can overflow on some Qt builds.
            straight = {
                QImage.Format_ARGB32_Premultiplied: QImage.Format_ARGB32,
                QImage.Format_RGBA8888_Premultiplied: QImage.Format_RGBA8888,
            }.get(image.format())
            if straight is not None:
                image.reinterpretAsFormat(straight)
            image = image.convertToFormat(QImage.Format_RGB32)
        if image is not None:
            self.render_cache[id(frame)] = image
        if hybrid and not lines:
            # A quick picture: the vector lines still wait for an Update.
            self._stale.add(id(frame))
            self._hybrid_previews().add(id(frame))
        else:
            self._stale.discard(id(frame))
        self._touch_frame_sheet(frame)          # its picture in Sheets
        return image

    def _on_renumber(self) -> None:
        for i, comp in enumerate(self._scene().compositions):
            if comp.cajetin is not None:
                comp.cajetin.set_field("lamina", f"L-{i + 1:02d}")
        self._mark_dirty()
        self._rebuild_canvas()

    def _on_export_all(self) -> None:
        """Export all: the sheets marked for printing in the sheet
        explorer, in its order — or the sheet set its Set box shows
        (#1519) — as PDF, PNG or SVG (the file type picked)."""
        from views.sheet_sets_ui import export_sheets_interactive
        explorer = getattr(getattr(self, "views_panel", None), "sheets",
                           None)
        current = explorer.current_set_id() if explorer is not None else None
        export_sheets_interactive(
            self, self, current,
            status=lambda text, ms: self.statusBar().showMessage(text, ms))

    def _after_sets_changed(self) -> None:
        """A plan set made, renamed, deleted or ticked: the explorer's Set
        box and greyed rows follow."""
        explorer = getattr(getattr(self, "views_panel", None), "sheets",
                           None)
        if explorer is not None:
            explorer.refresh(force=True)

    def _open_sheet_of_set(self, sheet) -> None:
        """A sheet double-clicked in the Plan sets box's list of a set's
        sheets: the composer goes to it."""
        comps = self._scene().compositions
        if sheet in comps:
            self.show_sheet(comps.index(sheet))

    def frame_line_groups(self, frame: MarcoVista) -> list:
        """The frame's hidden-line view as the line groups the DXF and SVG
        exports write (formats.dxf_out.save_dxf_layers), in metres."""
        drawing = self.model_view_drawing(frame, for_dxf=True)
        from core.hlr import KIND_CUT, KIND_EDGE, KIND_HIDDEN, KIND_PROFILE
        layer = frame_title_text(frame).split(" — ")[0]
        hidden = getattr(frame, "hidden_lines", False)
        if drawing.layers is not None:
            # Each model layer as a layer of its own, with its colour
            # and line type; the cut and the hidden lines keep theirs.
            return dxf_groups_by_layer(drawing, layer, hidden)
        # One layer per line class — IngeCAD's pen table does the weights;
        # the hidden lines go on their own layer, dashed (#81).
        k = drawing.kinds
        groups = [
            (layer, drawing.segs[k == KIND_EDGE]),
            (f"{layer}-PERFIL", drawing.segs[k == KIND_PROFILE]),
            (f"{layer}-CORTE", drawing.segs[k == KIND_CUT])]
        if hidden:
            groups.append((f"{layer}-OCULTAS", drawing.segs[k == KIND_HIDDEN],
                           "DASHED"))
        return groups

    def _on_export_dxf(self) -> None:
        item = self._selected_item()
        if not isinstance(item, FrameItem):
            return
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export view as DXF…"), "vista.dxf", "DXF (*.dxf)")
        if not path:
            return
        from formats.dxf_out import save_dxf_layers
        drawing = self.model_view_drawing(item.model, for_dxf=True)
        from core.hlr import KIND_CUT, KIND_EDGE, KIND_HIDDEN, KIND_PROFILE
        layer = frame_title_text(item.model).split(" — ")[0]
        k = drawing.kinds
        if drawing.layers is not None:
            # Each model layer as a DXF layer of its own, with its colour
            # and line type; the cut and the hidden lines keep theirs.
            texts: list = []
            groups = dxf_groups_by_layer(drawing, layer,
                                         getattr(item.model, "hidden_lines",
                                                 False), texts)
            lines, solids = self.dxf_cut_layers(item.model)
            n = save_dxf_layers(path, groups + lines, solids, texts)
            self.statusBar().showMessage(
                tr("Exported {n} lines to {name}", n=n, name=path), 5000)
            return
        # One layer per line class — IngeCAD's pen table does the weights;
        # the hidden lines go on their own layer, dashed (#81).
        groups = [
            (layer, drawing.segs[k == KIND_EDGE]),
            (f"{layer}-PERFIL", drawing.segs[k == KIND_PROFILE]),
            (f"{layer}-CORTE", drawing.segs[k == KIND_CUT])]
        if getattr(item.model, "hidden_lines", False):
            groups.append((f"{layer}-OCULTAS", drawing.segs[k == KIND_HIDDEN],
                           "DASHED"))
        lines, solids = self.dxf_cut_layers(item.model)
        n = save_dxf_layers(path, groups + lines, solids)
        self.statusBar().showMessage(
            tr("Exported {n} lines to {name}", n=n, name=path), 5000)

    def _on_export_svg(self) -> None:
        """The selected frame as an SVG at its own scale and pens, or
        fitted on a sheet — the dialog previews it."""
        item = self._selected_item()
        if not isinstance(item, FrameItem):
            return
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export view as SVG…"), "vista.svg", "SVG (*.svg)")
        if not path:
            return
        if not path.lower().endswith(".svg"):
            path += ".svg"
        from PySide6.QtWidgets import QApplication
        from core.sun import scene_sun_direction
        from views.export_svg_dialog import (SvgCancelled, ask_svg_options,
                                             faces_progress)
        frame = item.model
        builder = self.frame_svg_builder(frame)
        ok, opts, paper = ask_svg_options(
            self, builder.build,
            tr("Frame scale ({scale})",
               scale=format_scale(getattr(frame, "scale_n", 100.0))),
            scene_sun_direction(self._window.viewport.scene) is not None,
            tr("In the frame"),
            bool(getattr(self._window.viewport.scene, "show_axes", True)),
            builder.screen_mm, tr("The frame"),
            hold=self._window.viewport)
        if not ok:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            with faces_progress(self, self._window.viewport):
                self.export_frame_svg(frame, path, faces=opts, paper=paper,
                                      builder=builder)
        except SvgCancelled:
            self.statusBar().showMessage(tr("SVG export cancelled"), 5000)
        finally:
            QApplication.restoreOverrideCursor()

    def frame_faces(self, frame: MarcoVista, **options) -> list:
        """The frame's visible faces (core.vista_caras.view_faces, with its
        ``options``) under its own camera, scene and style — in the plane
        of its line drawing."""
        from core.vista_caras import view_faces
        vp = self._window.viewport
        return self._with_frame_camera(
            frame, lambda: view_faces(vp.scene, vp.camera, **options))

    def frame_view_image(self, frame: MarcoVista, _width_px: int = 0,
                         axes: bool = True):
        """The frame's picture as the sheet shows it and the window it
        covers in the plane of its line drawing — the SVG export's
        «Picture of the view»; ``axes`` off, drawn without the axes (and
        the sheet's picture drawn again after, as it was)."""
        from core.vista_caras import view_rect
        vp = self._window.viewport
        shown = getattr(vp.scene, "show_axes", True)
        if axes or not shown:
            image = self.render_frame(frame)
        else:
            vp.scene.show_axes = False
            try:
                image = self.render_frame(frame)
            finally:
                vp.scene.show_axes = True
            self.render_frame(frame)        # the sheet's own, axes and all
        rect = self._with_frame_camera(frame, lambda: view_rect(vp.camera))
        return image, rect

    def frame_svg_builder(self, frame: MarcoVista):
        """The SVG builder (views.svg_export) of ``frame``: its lines,
        faces and picture, at its scale and with its pens."""
        from core.hlr import KIND_CUT, KIND_EDGE, KIND_PROFILE
        from views.svg_export import SvgBuilder
        widths = {kind: pen.widthF()
                  for kind, pen in vector_pens(frame).items()}
        from core.vista_caras import view_rect
        vp = self._window.viewport
        return SvgBuilder(
            lambda: self.frame_line_groups(frame),
            lambda **o: self.frame_faces(frame, **o),
            lambda w, axes=True: self.frame_view_image(frame, w, axes),
            scale_n=float(getattr(frame, "scale_n", 100.0) or 100.0),
            pens={"cut": widths[KIND_CUT], "profile": widths[KIND_PROFILE],
                  "edge": widths[KIND_EDGE]},
            # «In the frame»: the frame as the sheet shows it.
            window=lambda: self._with_frame_camera(
                frame, lambda: view_rect(vp.camera)),
            screen_mm=(float(frame.w_mm), float(frame.h_mm)))

    def export_frame_svg(self, frame: MarcoVista, path: str,
                         faces: dict | None = None, paper=None,
                         builder=None) -> int:
        """Write ``frame``'s view to ``path`` as SVG at 1:``scale_n`` with
        the frame's cut / profile / edge pens — or fitted on ``paper``
        (``(width_mm, height_mm)``). ``faces`` — the face options of the
        export dialog (``materials``, ``textures``, ``as_view``,
        ``shadows``; ``{"image": True}`` for the picture of the view) to
        put under the lines, ``None`` for the lines alone. Returns the
        segments."""
        from pathlib import Path as _Path
        builder = builder or self.frame_svg_builder(frame)
        text, n = builder.build(faces, paper)
        _Path(path).write_text(text, encoding="utf-8")
        self.statusBar().showMessage(
            tr("Exported {n} lines to {name}", n=n, name=path), 5000)
        return n

    # ---- export --------------------------------------------------------------
    def default_pdf_path(self) -> str:
        """Where a PDF export is offered to go: named after the project,
        beside it («Casa.igz» → «Casa.pdf»); ``sheets.pdf`` for a document
        never saved."""
        current = getattr(self._window, "_current_path", None)
        if current:
            from pathlib import Path
            return str(Path(current).with_suffix(".pdf"))
        return "sheets.pdf"

    def _on_export_pdf(self) -> None:
        self.refresh_all_frames()
        path, _ = file_dialogs.getSaveFileName(
            self, tr("Export PDF…"), self.default_pdf_path(), "PDF (*.pdf)")
        if not path:
            return
        self.export_pdf(path)
        self.statusBar().showMessage(tr("Exported {name}", name=path), 4000)

    #: Default resolution of an image export, dots per inch.
    IMAGE_EXPORT_DPI = 200

    def _on_export_image(self) -> None:
        """The sheet as a PNG or JPG (Marco, 2026-09-08: «sería bueno poder
        guardar o exportar la lámina en jpg o png»): pick the file, then
        the resolution; the page comes out at its paper size × dpi."""
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QInputDialog
        self.refresh_all_frames()
        path, chosen = file_dialogs.getSaveFileName(
            self, tr("Export image…"), "lamina.png",
            "PNG (*.png);;JPEG (*.jpg *.jpeg)")
        if not path:
            return
        if not path.lower().endswith((".png", ".jpg", ".jpeg")):
            path += ".jpg" if "JPEG" in (chosen or "") else ".png"
        st = QSettings()
        dpi, ok = QInputDialog.getInt(
            self, tr("Export image…"), tr("Resolution (dpi):"),
            int(st.value("composer/image_dpi", self.IMAGE_EXPORT_DPI)),
            50, 1200, 10)
        if not ok:
            return
        st.setValue("composer/image_dpi", int(dpi))
        self.export_image(path, dpi)
        self.statusBar().showMessage(tr("Exported {name}", name=path), 4000)

    def export_image(self, path: str, dpi: float = IMAGE_EXPORT_DPI) -> None:
        """Write the current sheet to ``path`` as a raster image: white
        paper, ``dpi`` dots per inch, the same painter as the PDF."""
        img = self._sheet_qimage(self.comp, dpi)
        quality = 92 if path.lower().endswith((".jpg", ".jpeg")) else -1
        if not img.save(path, None, quality):
            raise OSError(f"could not write {path}")

    def _sheet_qimage(self, comp, dpi: float):
        """``comp`` painted on white paper at ``dpi``, from the renders its
        frames have now."""
        from PySide6.QtGui import QImage
        pw, ph = comp.page_size_mm()
        scale = float(dpi) / 25.4
        w_px = max(1, int(round(pw * scale)))
        h_px = max(1, int(round(ph * scale)))
        img = QImage(w_px, h_px, QImage.Format_RGB32)
        img.fill(Qt.white)
        img.setDotsPerMeterX(int(round(dpi / 0.0254)))
        img.setDotsPerMeterY(int(round(dpi / 0.0254)))
        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.scale(scale, scale)
            self._paint_sheet(painter, comp)
        finally:
            painter.end()
        return img

    # ---- for the AI bridge and the sheets API (#1505) ------------------------
    def render_sheet_image(self, comp, dpi: float = IMAGE_EXPORT_DPI):
        """``(image, not_rendered)``: ``comp`` painted at ``dpi`` with its
        views rendered fresh, as the PDF atlas does, and the names of the
        views that failed. The window need never have been shown, and it
        stays on the sheet it was on."""
        self.sync_with_document()
        blank = self._render_views_of(comp)
        self._set_field_context(comp)
        try:
            return self._sheet_qimage(comp, dpi), blank
        finally:
            self._set_field_context(self.comp)

    def sync_with_document(self) -> None:
        """Catch up with sheets changed from outside the window (the AI
        bridge's sheet tools, an undo of one of them): the open sheet may
        be gone or renamed. Combo, tabs and canvas follow."""
        comps = self._scene().compositions
        if not comps:
            return
        if self.comp not in comps:
            self.comp = comps[0]
            self.history = ComposerHistory(on_change=self._on_history_change)
        self._reload_comp_combo()
        self._rebuild_canvas()

    @staticmethod
    def print_support():
        """Qt's printing module, or ``None`` when the build does not carry
        it. It is an OPTIONAL dependency on purpose: everything else about
        a sheet — PDF, image, the canvas — goes through QtGui, so a build
        without QtPrintSupport still does its whole job except previewing
        and printing. What it must never do is fail in silence."""
        try:
            from PySide6 import QtPrintSupport
        except ImportError:
            return None
        return QtPrintSupport

    def _printer_for_sheet(self):
        from PySide6.QtGui import QPageLayout, QPageSize
        from PySide6.QtPrintSupport import QPrinter
        printer = QPrinter(QPrinter.HighResolution)
        self._sheet_page_on(printer)
        return printer

    def _sheet_page_on(self, printer) -> None:
        """Give *printer* the current sheet's paper and orientation."""
        from PySide6.QtGui import QPageLayout, QPageSize
        printer.setFullPage(True)         # the sheet carries its own margins
        printer.setPageSize(sheet_page_size(self.comp))
        printer.setPageOrientation(QPageLayout.Landscape if self.comp.landscape
                                   else QPageLayout.Portrait)

    def _paint_to_printer(self, printer) -> None:
        """Paint the current sheet on *printer* (preview or real print) at
        its resolution, in mm space like the PDF export.

        The sheet's paper and orientation go on the printer again first:
        picking another printer in the system's dialog brings that
        printer's own defaults with it (Letter, portrait), and an A4
        landscape sheet printed cut off. The sheet is drawn 1:1 in mm, so
        its own page is the only one it fits — as printing several sheets
        already does page by page."""
        self._sheet_page_on(printer)
        painter = QPainter(printer)
        try:
            dpi = float(printer.resolution() or RENDER_DPI)
            painter.scale(dpi / 25.4, dpi / 25.4)
            self._paint_sheet(painter, self.comp)
        finally:
            painter.end()

    def _on_print_preview(self) -> None:
        """See the sheet as it prints. The import is what decided whether
        this button worked at all: it lives inside the slot, so in a build
        with QtPrintSupport trimmed away it raised where nobody could see
        it and the button just did nothing (Rafael, 2026-09-16, 30:20).
        Now it says so, and points at the export that does work."""
        mod = self.print_support()
        if mod is None:
            QMessageBox.information(
                self, tr("Print preview"),
                tr("This build of IngeTrazo has no printing support "
                   "(Qt's print module is missing), so the sheet cannot "
                   "be previewed or printed from here.\n\nExport PDF "
                   "gives you the same sheet, at its exact paper size, "
                   "ready to print."))
            return
        printer = self._printer_for_sheet()
        dlg = mod.QPrintPreviewDialog(printer, self)
        dlg.setWindowTitle(tr("Print preview") + " — " + self.comp.name)
        dlg.paintRequested.connect(self._paint_to_printer)
        dlg.resize(1100, 800)
        dlg.exec()

    def export_pdf(self, path: str, *, archival: bool = False) -> None:
        """Write the current sheet to ``path`` with exact physical page
        metrics. Every item paints through the same mm-space painters the
        canvas uses; the painter is scaled device-px-per-mm once."""
        if archival:
            for frame in self.comp.frames:
                if not frame.view_key.startswith(("std:", "scene:")):
                    raise ValueError("Delivery frames must reference a standard or saved model view")
                if frame.style != "vectorial" or self.frame_is_perspective(frame):
                    raise ValueError("Delivery PDF/A requires parallel vector frames")
                if self.missing_scene(frame) is not None or frame.hidden:
                    raise ValueError("Delivery sheet requires visible frames with existing model views")
                self.render_frame(frame)
                if id(frame) not in self.hlr_cache:
                    raise ValueError("Delivery view could not be rendered")
        writer = QPdfWriter(path)
        if archival:
            from PySide6.QtGui import QPagedPaintDevice
            writer.setPdfVersion(QPagedPaintDevice.PdfVersion_A1b)
            writer.setTitle(self.comp.name)
            writer.setCreator("IngeTrazo")
        writer.setPageSize(sheet_page_size(self.comp))
        if self.comp.landscape:
            writer.setPageOrientation(QPageLayout.Landscape)
        writer.setResolution(RENDER_DPI)
        painter = QPainter(writer)
        try:
            painter.scale(RENDER_DPI / 25.4, RENDER_DPI / 25.4)
            self._paint_sheet(painter, self.comp)
        finally:
            painter.end()

        if archival:
            del painter
            del writer
            from formats.pdfa import normalize_qt_metadata
            normalize_qt_metadata(path)

    def export_all_pdf(self, path: str, sheets=None,
                       sheet_set=None) -> list:
        """The atlas: every sheet of the document into ONE PDF, each on
        its own page at its own paper size. Returns the names of the sheets
        where a frame would not render.

        A frame that blows up must not take the rest of the document with
        it: the atlas used to abort on the first bad render and leave a PDF
        with the sheets it had got to, with nothing said — Marco exported
        Plaza Yanque and got three pages of four, and only the terminal
        knew why (2026-09-17). Now that frame prints as «Actualiza la
        vista» and the caller says which sheets to look at.

        ``sheets`` limits it to those (in the document's order) — the
        Browser exports the ones selected there. ``sheet_set`` (a set, its
        name or id; #1519) exports that set instead, in its own order, its
        pages numbered within it (see :meth:`export_scope`)."""
        comps, name = self._sheets_to_export(sheets, sheet_set)
        with self.export_scope(comps if sheet_set is not None else None,
                               name):
            return self._paint_atlas_pdf(path, comps)

    def _paint_atlas_pdf(self, path: str, comps) -> list:
        """``comps`` as they are given into one PDF (in whatever export
        scope is current): the sheets where a frame would not render."""
        writer = QPdfWriter(path)
        writer.setResolution(RENDER_DPI)
        links: list = []
        troubled = self._paint_atlas(writer, comps, RENDER_DPI, links=links)
        del writer                       # the file closed before it is read
        if links:
            # The sheet index's rows and the «back to the index» buttons
            # become links between the pages (#1695). A file the linker
            # cannot read stays as Qt wrote it.
            from formats.pdf_links import add_links
            try:
                add_links(path, links)
            except (OSError, ValueError):
                import logging
                logging.getLogger(__name__).warning(
                    "PDF links not added to %s", path, exc_info=True)
        return troubled

    def _atlas_index(self, comps) -> tuple:
        """``(pages, home, back)`` for an atlas of ``comps``: the atlas
        pages that hold a sheet index (shown), the first of them — where
        «back to the index» leads — and that index's element, whose
        settings the button follows (``None`` when there is no index or
        its button is off)."""
        pages = [i for i, c in enumerate(comps)
                 if any(not getattr(ix, "hidden", False)
                        for ix in getattr(c, "indices", ()) or ())]
        if not pages:
            return (), None, None
        home = pages[0]
        first = next(ix for ix in comps[home].indices
                     if not getattr(ix, "hidden", False))
        return (tuple(pages), home,
                first if getattr(first, "pdf_back_link", True) else None)

    def _atlas_links(self, device, comps, i, comp, index, painter) -> list:
        """The links of atlas page ``i`` (sheet ``comp``): one per row of
        each sheet index on it, to the page of the row's sheet, and — on a
        page without an index — the «back to the index» button, painted
        here (``painter`` still in sheet mm) and linked to the index's
        page."""
        from PySide6.QtGui import QPageLayout
        from core.composition import toc_row_boxes
        from formats.pdf_links import PdfLink, mm_rect_to_pdf
        index_pages, home, back = index
        layout = device.pageLayout()
        paint = layout.paintRect(QPageLayout.Point)
        full = layout.fullRect(QPageLayout.Point)
        origin = (paint.left() - full.left(), paint.top() - full.top())
        page_h = full.height()
        where = {id(c): j for j, c in enumerate(comps)}
        out: list = []
        for ix in getattr(comp, "indices", ()) or ():
            if getattr(ix, "hidden", False):
                continue
            rows, _page, _pages = self.toc_rows(ix, comp)
            for entry, (x, y, w, h) in toc_row_boxes(ix, rows):
                target = where.get(id(entry.sheet)) if entry.sheet else None
                if target is None or entry.folder:
                    continue
                out.append(PdfLink(i, mm_rect_to_pdf(
                    (ix.x_mm + x, ix.y_mm + y, w, h), origin, page_h),
                    target, entry.label))
        if back is not None and i not in index_pages:
            box = toc_back_box_mm(comp, back)
            paint_toc_back_mm(painter, box)
            out.append(PdfLink(i, mm_rect_to_pdf(box, origin, page_h), home,
                               back.title or tr("SHEET INDEX")))
        return out

    def export_sheets(self, path: str, sheets=None, fmt: str = "pdf",
                      dpi: float = 150.0, sheet_set=None) -> dict:
        """Export ``sheets`` (default: every sheet), or the sheet set
        ``sheet_set`` numbered within it (#1519), without the window being
        shown: ``pdf`` is ONE file, the atlas; ``png`` and ``svg`` one file
        per sheet (see :meth:`export_sheet_files`). Returns ``{"files":
        [...], "errors": {sheet: [messages]}}``."""
        comps, set_name = self._sheets_to_export(sheets, sheet_set)
        fmt = (fmt or "pdf").lower()
        with self.export_scope(comps if sheet_set is not None else None,
                               set_name):
            if fmt == "pdf":
                troubled = self._paint_atlas_pdf(str(path), comps)
                return {"files": [str(path)],
                        "errors": {name: [tr("a view did not render")]
                                   for name in troubled}}
            return self.export_sheet_files(comps, path, fmt, dpi)

    def export_sheet_files(self, comps, path, fmt: str = "png",
                           dpi: float = 150.0) -> dict:
        """One file per sheet of ``comps``, ``<stem>-<nn>-<sheet>.<fmt>``
        beside ``path`` (a file name) or ``<nn>-<sheet>.<fmt>`` inside it
        (a folder): ``png`` at ``dpi``, or ``svg`` drawn by the PDF's
        painter. Each sheet's views rendered fresh, the window never shown.
        Returns ``{"files": [...], "errors": {sheet: [view names]}}``."""
        import re
        from pathlib import Path
        fmt = (fmt or "png").lower()
        if fmt not in ("png", "svg"):
            raise ValueError(f"format must be 'png' or 'svg', not {fmt!r}")
        out = Path(path)
        if out.suffix:
            folder, stem = out.parent, out.stem + "-"
        else:
            folder, stem = out, ""
        folder.mkdir(parents=True, exist_ok=True)
        files, errors = [], {}
        for i, c in enumerate(comps, 1):
            safe = re.sub(r"[^\w\-]+", "_", c.name).strip("_") or "sheet"
            target = folder / f"{stem}{i:02d}-{safe}.{fmt}"
            if fmt == "svg":
                blank = self._render_views_of(c)
                ok = self._sheet_svg(c, str(target))
            else:
                image, blank = self.render_sheet_image(c, dpi)
                ok = image.save(str(target))
            if not ok:
                raise OSError(f"could not write {target}")
            files.append(str(target))
            if blank:
                errors[c.name] = blank
        return {"files": files, "errors": errors}

    def _render_views_of(self, comp) -> list:
        """Render ``comp``'s views fresh; the names of those that failed."""
        saved = self.comp
        self.comp = comp
        blank = []
        try:
            for f in comp.frames:
                try:
                    self.render_frame(f)
                except Exception:  # noqa: BLE001 — one view, not the sheet
                    self._forget_frame(f)
                    blank.append(f.list_name or f.title_text or f.view_key)
        finally:
            self.comp = saved
        return blank

    def _sheet_svg(self, comp, path: str) -> bool:
        """``comp`` as an SVG file, page size in millimetres, drawn by the
        same painter as the PDF from the renders its views have now."""
        from pathlib import Path
        from PySide6.QtCore import QRectF, QSize
        from PySide6.QtSvg import QSvgGenerator
        pw, ph = comp.page_size_mm()
        gen = QSvgGenerator()
        gen.setFileName(str(path))
        gen.setResolution(int(RENDER_DPI))
        scale = RENDER_DPI / 25.4
        gen.setSize(QSize(int(round(pw * scale)), int(round(ph * scale))))
        gen.setViewBox(QRectF(0, 0, pw * scale, ph * scale))
        gen.setTitle(comp.name)
        painter = QPainter()
        if not painter.begin(gen):
            return False
        self._set_field_context(comp)
        try:
            painter.fillRect(QRectF(0, 0, pw * scale, ph * scale), Qt.white)
            painter.scale(scale, scale)
            self._paint_sheet(painter, comp)
        finally:
            painter.end()
            self._set_field_context(self.comp)
        return Path(path).is_file()

    def _sheets_to_export(self, sheets=None, sheet_set=None) -> tuple:
        """``(sheets, set name)``: ``sheet_set`` given, what printing that
        set takes (its members with Print on, in its order) and its name —
        an unknown set raises ``ValueError``; else ``sheets`` in the
        document's order, or every sheet."""
        scene = self._scene()
        if sheet_set is not None:
            from core import sheet_sets as ss
            found = ss.find_set(scene, sheet_set)
            return ss.export_list(scene, found), (found.name if found
                                                  else "")
        comps = list(scene.compositions)
        if sheets is not None:
            wanted = {id(c) for c in sheets}
            comps = [c for c in comps if id(c) in wanted]
        return comps, ""

    def export_scope(self, sheets=None, set_name: str = ""):
        """A context in which the sheets painted count within ``sheets``
        (a sheet set being printed or exported, #1519): ``{hoja}`` /
        ``{total}`` say the place and count in it, ``{juego}`` / ``{set}``
        its name, and every sheet index lists only those sheets, numbered
        alike. ``None``: the document, as on the canvas."""
        import contextlib

        @contextlib.contextmanager
        def scope():
            saved = getattr(self, "_export_scope", None)
            self._export_scope = (None if sheets is None
                                  else (list(sheets), set_name or ""))
            try:
                yield
            finally:
                self._export_scope = saved
        return scope()

    def _paint_atlas(self, device, comps, dpi, links=None) -> list:
        """Paint ``comps`` on ``device`` (a PDF writer or a printer), one
        page each at its own paper size and orientation. Returns the names
        of the sheets where a frame would not render. ``links`` (a list):
        a PDF of them all — the sheet index's links and its «back» buttons
        are collected into it (#1695); a printer gets neither."""
        painter = None
        troubled: list = []
        index = self._atlas_index(comps) if links is not None else None
        try:
            for i, comp in enumerate(comps):
                for f in comp.frames:          # fresh renders per sheet
                    saved = self.comp
                    self.comp = comp
                    try:
                        self.render_frame(f)
                    except Exception:  # noqa: BLE001 — one frame, not the doc
                        import traceback
                        traceback.print_exc()
                        self._forget_frame(f)
                        if comp.name not in troubled:
                            troubled.append(comp.name)
                    finally:
                        self.comp = saved
                device.setPageSize(sheet_page_size(comp))
                device.setPageOrientation(
                    QPageLayout.Landscape if comp.landscape
                    else QPageLayout.Portrait)
                if painter is None:
                    painter = QPainter(device)
                else:
                    device.newPage()
                painter.resetTransform()
                painter.scale(dpi / 25.4, dpi / 25.4)
                self._paint_sheet(painter, comp)
                if index is not None and index[0]:
                    links.extend(self._atlas_links(device, comps, i, comp,
                                                   index, painter))
        finally:
            if painter is not None:
                painter.end()
        return troubled

    def print_sheets(self, sheets, parent=None, printer=None,
                     sheet_set=None) -> bool:
        """Print ``sheets`` — the printer dialog once, then one page per
        sheet at its own paper size and orientation, as the PDF atlas lays
        them out. ``printer`` skips the dialog (tests print to a PDF file).
        Without Qt's print module it says so and points at Export all,
        which gives the same pages. True if anything went to print.
        ``sheet_set`` prints that set instead (#1519), its pages numbered
        within it."""
        set_name = ""
        if sheet_set is not None:
            sheets, set_name = self._sheets_to_export(None, sheet_set)
        sheets = [c for c in sheets if c in self._scene().compositions]
        if not sheets:
            return False
        mod = self.print_support()
        if mod is None and printer is None:
            QMessageBox.information(
                parent or self, tr("Print all…"),
                tr("This build of IngeTrazo has no printing support "
                   "(Qt's print module is missing), so the sheets cannot "
                   "be printed from here.\n\nExport all (PDF) gives you "
                   "the same sheets, each at its exact paper size, ready "
                   "to print."))
            return False
        if printer is None:
            from PySide6.QtGui import QPageLayout, QPageSize
            printer = mod.QPrinter(mod.QPrinter.HighResolution)
            printer.setFullPage(True)     # the sheets carry their margins
            first = sheets[0]
            printer.setPageSize(sheet_page_size(first))
            printer.setPageOrientation(
                QPageLayout.Landscape if first.landscape
                else QPageLayout.Portrait)
            dlg = mod.QPrintDialog(printer, parent or self)
            dlg.setWindowTitle(tr("Print all…"))
            if not dlg.exec():                   # cancelled
                return False
        dpi = float(printer.resolution() or RENDER_DPI)
        with self.export_scope(sheets if sheet_set is not None else None,
                               set_name):
            troubled = self._paint_atlas(printer, sheets, dpi)
        if troubled:
            self.statusBar().showMessage(
                tr("Printed — but a view would not render on {sheets}",
                   sheets=", ".join(troubled)), 10000)
        return True

    def _set_field_context(self, comp) -> None:
        comps, set_name = self._counted_sheets()
        idx = next((i for i, c in enumerate(comps) if c is comp), None)
        set_field_context(comp=comp, scene=self._scene(),
                          path=getattr(self._window, "_current_path", None),
                          index=idx, total=len(comps), set_name=set_name)

    def _counted_sheets(self) -> tuple:
        """``(sheets, set name)`` that {hoja}, {total} and the sheet index
        count in: the sheet set being printed (see :meth:`export_scope`),
        else the document."""
        scope = getattr(self, "_export_scope", None)
        if scope is not None:
            return scope
        return list(getattr(self._scene(), "compositions", []) or []), ""

    def _paint_sheet(self, painter: QPainter, comp: Composicion,
                     small=None) -> None:
        """Draw one sheet's items in mm space (painter already scaled), in
        STACKING order (z) — the print must layer exactly like the canvas.
        ``small``: the pages' own small renders, for a frame that has no
        render or drawing here (a page's picture only)."""
        self._set_field_context(comp)
        def paint(m) -> None:
            if isinstance(m, MarcoVista):
                image = self.render_cache.get(id(m))
                hlr = self.hlr_cache.get(id(m))
                annots = self.annot_cache.get(id(m))
                held = (small.get(m) if small is not None
                        and image is None and not (
                            m.style == "vectorial" and hlr is not None)
                        else None)
                if held is not None:
                    shot, shot_annots = held
                    if shot is not None:
                        if m.style == "vectorial":
                            import copy
                            m = copy.copy(m)
                            m.style = "lineas"
                        paint_frame_mm(painter, m, shot, annots=shot_annots,
                                       dpi=self.THUMB_RENDER_DPI)
                        return
                paint_frame_mm(painter, m, image,
                               hlr=hlr,
                               annots=annots,
                               kinds=self.hlr_kinds.get(id(m)),
                               fills=self.hlr_fills.get(id(m)),
                               missing=self.missing_scene(m),
                               styles=self.hlr_styles.get(id(m)),
                               fill_styles=self.hlr_fill_styles.get(id(m)))
            elif isinstance(m, ImagenItem):
                paint_image_mm(painter, m, self.image_cache(m.path))
            elif isinstance(m, TextoItem):
                paint_text_mm(painter, m)
            elif isinstance(m, BarraEscala):
                paint_scalebar_mm(painter, m)
            elif isinstance(m, PerfilTerreno):
                paint_perfil_mm(painter, m, *self.profile_for(m))
            elif isinstance(m, FlechaNorte):
                paint_norte_mm(painter, m)
            elif isinstance(m, Leyenda):
                paint_leyenda_mm(painter, m)
            elif isinstance(m, IndiceLaminas):
                paint_indice_mm(painter, m, *self.toc_rows(m, comp))
            elif isinstance(m, TablaBim):
                # A page's small picture takes what is drawn already; the
                # print and the exports wait for every one.
                paint_bim_table_mm(
                    painter, m, *self.bim_table_rows(m),
                    pictures=self.bim_pictures(
                        m, "held" if small is not None else "now"))
            elif isinstance(m, FormaItem):
                paint_forma_mm(painter, m)
            elif isinstance(m, CotaItem):
                paint_cota_mm(painter, m)
            elif isinstance(m, CotaAngularItem):
                paint_cota_angular_mm(painter, m)
            elif isinstance(m, CotaRadialItem):
                paint_cota_radial_mm(painter, m)
            elif isinstance(m, EtiquetaItem):
                paint_etiqueta_mm(painter, m)
            elif isinstance(m, NivelItem):
                paint_nivel_mm(painter, m)
            elif isinstance(m, LlamadaItem):
                paint_llamada_mm(painter, m)
            elif isinstance(m, Cajetin):
                paint_cajetin_mm(painter, m)

        for m in sorted(comp.all_items(),
                        key=lambda it: getattr(it, "z", 0.0)):
            if getattr(m, "hidden", False):
                continue            # hidden from the Items list: not printed
            painter.save()
            painter.translate(m.x_mm, m.y_mm)
            paint(m)
            painter.restore()
        # The sheet border goes on top: a frame that reaches the margin
        # must not cover it with its render (Marco, 2026-09-02).
        paint_sheet_border_mm(painter, comp)

    # ---- lifecycle -----------------------------------------------------------
    def closeEvent(self, event) -> None:
        from PySide6.QtCore import QSettings
        st = QSettings()
        self._remember_side_sizes()
        # The toolbar arrangement IS a preference; closing mid-presentation
        # must remember the workspace, not the clean screen's nothing.
        clean = getattr(self, "_clean_screen_state", None)
        st.setValue("composer/window_state",
                    clean if (self._act_clean_screen.isChecked()
                              and clean is not None) else self.saveState())
        st.setValue("composer/geometry", self.saveGeometry())
        super().closeEvent(event)

    # ---- Window: sidebar handle + clean screen (as in the model window) ------
    def _build_window_actions(self) -> None:
        """Ctrl+F5 folds the right panel away and back; Ctrl+0 is
        AutoCAD's clean screen — only the page, for presenting — with a
        small exit button for whoever does not know the key."""
        from PySide6.QtGui import QAction, QKeySequence
        act = QAction(tr("Sidebar"), self)
        act.setCheckable(True)
        act.setChecked(True)
        act.setShortcut(QKeySequence("Ctrl+F5"))
        act.setToolTip(tr("Show or hide the sidebar (Ctrl+F5)"))
        act.toggled.connect(self._set_sidebar_visible)
        self.addAction(act)
        self._act_sidebar = act
        from PySide6.QtCore import QSettings
        views = QAction(tr("Left panel"), self)
        views.setCheckable(True)
        # Unfolded when it holds tabs (the user's last choice wins).
        default = "1" if self._left_tabs.count() else "0"
        views.setChecked(str(QSettings().value(
            "composer/views_visible", default)) != "0")
        views.setShortcut(QKeySequence("Ctrl+F6"))
        views.setToolTip(tr("Show or hide the left panel (Ctrl+F6)"))
        views.setStatusTip(tr(
            "The tabs on the left of the page: drag any tab there, or back "
            "to the right."))
        views.toggled.connect(self._set_views_visible)
        self.addAction(views)
        self._act_views = views
        clean = QAction(tr("Clean screen"), self)
        clean.setStatusTip(tr(
            "Fold away every toolbar and panel so only the sheet and the "
            "status bar show; once more brings them all back."))
        clean.setShortcut(QKeySequence("Ctrl+0"))
        clean.setCheckable(True)
        clean.toggled.connect(self._toggle_clean_screen)
        self.addAction(clean)
        self._act_clean_screen = clean
        # F3, the command search of the main window, over this window's
        # own commands (views/command_search.py).
        from views.command_search import OBJECT_NAME, open_search
        search = QAction(tr("Search commands…"), self)
        search.setObjectName(OBJECT_NAME)
        search.setShortcut(QKeySequence("F3"))
        search.triggered.connect(lambda: open_search(self))
        self.addAction(search)
        from views.command_search import warm_up
        warm_up(self)

    def command_search_area(self):
        """Where F3 opens: the sheet with its rulers, not the side panel."""
        return self._canvas_area

    @property
    def _panel(self):
        return self._side_panel

    # ---- Side-panel tabs: either side, any order ------------------------------
    #: Every tab on the right to start with, «Views and sheets» second; the
    #: left side starts empty and folded, and opens when a tab is dragged
    #: there.
    _DEFAULT_SIDES = {"left": [],
                      "right": ["layout", "views", "scenes", "items",
                                "props"]}

    def _side_tabs(self, side: str):
        return self._left_tabs if side == "left" else self._tabs

    def page_key(self, widget):
        return next((k for k, w in self._pages.items() if w is widget), None)

    def page_side(self, key: str):
        w = self._pages.get(key)
        for side in ("left", "right"):
            if self._side_tabs(side).indexOf(w) >= 0:
                return side
        return None

    def _arrange_pages(self) -> None:
        """Put every page on the side and at the place the user left it
        (``composer/tab_layout``); pages it does not name keep their
        factory side."""
        import json
        from PySide6.QtCore import QSettings
        layout = {k: list(v) for k, v in self._DEFAULT_SIDES.items()}
        raw = QSettings().value("composer/tab_layout")
        try:
            saved = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            saved = None
        if isinstance(saved, dict):
            seen = set()
            for side in ("left", "right"):
                keys = [k for k in saved.get(side) or ()
                        if k in self._pages and k not in seen]
                seen.update(keys)
                layout[side] = keys
            # A page younger than the saved layout goes where its factory
            # neighbour is: Scenes (20-11) right after the Sheets page,
            # wherever the user put that.
            for side, keys in self._DEFAULT_SIDES.items():
                for k in keys:
                    if k in seen:
                        continue
                    seen.add(k)
                    after = "views" if k == "scenes" else None
                    home = next((sd for sd in ("left", "right")
                                 if after in layout[sd]), side)
                    if after is not None and after in layout[home]:
                        layout[home].insert(layout[home].index(after) + 1, k)
                    else:
                        layout[home].append(k)
        for side in ("left", "right"):
            tabs = self._side_tabs(side)
            for i, key in enumerate(layout[side]):
                self._place_page(key, tabs, i)
            if tabs.count():
                tabs.setCurrentIndex(0)

    def _place_page(self, key: str, tabs, index=None) -> None:
        w = self._pages[key]
        for side in ("left", "right"):
            other = self._side_tabs(side)
            j = other.indexOf(w)
            if j >= 0:
                other.removeTab(j)
        i = tabs.count() if index is None else max(0, min(index,
                                                          tabs.count()))
        from views.icons import tool_icon
        icon_key = _PanelTabs.PAGE_ICONS.get(key)
        title = self._page_titles[key]
        if icon_key:
            w.setProperty("tab_icon_key", icon_key)  # redrawn with the theme
            at = tabs.insertTab(i, w, tool_icon(icon_key), title)
        else:
            at = tabs.insertTab(i, w, title)
        tabs.setTabToolTip(at, title)

    def _save_tab_layout(self) -> None:
        import json
        from PySide6.QtCore import QSettings
        out = {}
        for side in ("left", "right"):
            tabs = self._side_tabs(side)
            out[side] = [self.page_key(tabs.widget(i))
                         for i in range(tabs.count())]
        QSettings().setValue("composer/tab_layout", json.dumps(out))

    def move_page(self, key: str, side: str, index=None) -> None:
        """Move a tab to ``side`` (``"left"`` / ``"right"``), at ``index``
        (the end when ``None``) — dragged there, or from its menu; shown,
        and its side unfolded. Remembered."""
        if key not in self._pages:
            return
        tabs = self._side_tabs(side)
        self._place_page(key, tabs, index)
        tabs.setCurrentWidget(self._pages[key])
        act = self._act_views if side == "left" else self._act_sidebar
        if not act.isChecked():
            act.setChecked(True)
        # A side left without tabs folds away (its handle brings it back).
        other = "right" if side == "left" else "left"
        if not self._side_tabs(other).count():
            gone = self._act_views if other == "left" else self._act_sidebar
            if gone.isChecked():
                gone.setChecked(False)
        self._save_tab_layout()

    def restore_default_tabs(self) -> None:
        """Every tab back to its factory side and order — all on the
        right, the left side folded — and the choice forgotten."""
        from PySide6.QtCore import QSettings
        st = QSettings()
        st.remove("composer/tab_layout")
        st.remove("composer/views_visible")
        self._arrange_pages()
        self._act_views.setChecked(bool(self._left_tabs.count()))
        self._act_sidebar.setChecked(True)

    def _show_page(self, key: str) -> None:
        """Bring a page to the front, whichever side it is on."""
        side = self.page_side(key)
        if side is not None:
            self._side_tabs(side).setCurrentWidget(self._pages[key])

    def _tab_menu(self, bar, pos) -> None:
        from PySide6.QtWidgets import QMenu
        i = bar.tabAt(pos)
        if i < 0:
            return
        key = self.page_key(bar.parent().widget(i))
        other = "right" if bar.side == "left" else "left"
        menu = QMenu(self)
        menu.addAction(tr("Move to the right side") if other == "right"
                       else tr("Move to the left side"),
                       lambda: self.move_page(key, other))
        menu.addSeparator()
        menu.addAction(tr("Restore default tabs"), self.restore_default_tabs)
        menu.exec(bar.mapToGlobal(pos))

    def _apply_side_sizes(self) -> None:
        """The splitter's three sizes from what is shown and the widths
        the user left the side panels at."""
        from PySide6.QtCore import QSettings
        st = QSettings()
        left = (st.value("composer/views_width", 260, int)
                if not self._left_panel.isHidden() else 0)
        right = (st.value("composer/panel_width", 300, int)
                 if not self._side_panel.isHidden() else 0)
        self._splitter.setSizes(
            [left, max(self.width() - left - right, 400), right])

    def _remember_side_sizes(self) -> None:
        from PySide6.QtCore import QSettings
        st = QSettings()
        sizes = self._splitter.sizes()
        if not self._left_panel.isHidden() and sizes[0] > 0:
            st.setValue("composer/views_width", sizes[0])
        if not self._side_panel.isHidden() and sizes[2] > 0:
            st.setValue("composer/panel_width", sizes[2])

    def _set_views_visible(self, on: bool) -> None:
        """Ctrl+F6 / the left handle: the left panel folds away and back,
        remembered — as the right one does with Ctrl+F5."""
        from PySide6.QtCore import QSettings
        from views.icons import tool_icon
        if on:
            self._left_panel.show()
        else:
            self._remember_side_sizes()
            self._left_panel.hide()
        QSettings().setValue("composer/views_visible", "1" if on else "0")
        self._apply_side_sizes()
        btn = getattr(self, "_views_handle", None)
        if btn is not None:
            # Mirrored: the left panel folds to the left.
            key = "side_expand" if on else "side_collapse"
            btn.setIcon(tool_icon(key))
            btn.setProperty("icon_key", key)
            QTimer.singleShot(0, self._place_sidebar_handle)

    def _set_sidebar_visible(self, on: bool) -> None:
        from PySide6.QtCore import QSettings
        from views.icons import tool_icon
        panel = self._panel
        if on:
            panel.show()
        else:
            if panel.isVisible():
                self._remember_side_sizes()
            panel.hide()
        self._apply_side_sizes()
        btn = getattr(self, "_sidebar_handle", None)
        if btn is not None:
            key = "side_collapse" if on else "side_expand"
            btn.setIcon(tool_icon(key))
            btn.setProperty("icon_key", key)
            QTimer.singleShot(0, self._place_sidebar_handle)

    def _build_sidebar_handle(self) -> None:
        """LibreOffice's handle on the splitter line, half-way down: click
        folds the panel away, the handle rests at the window's edge
        pointing back in, click brings the panel back (Marco, 2026-09-14:
        «en composiciones implementa ese mismo botón»)."""
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QToolButton
        from views.icons import tool_icon
        btn = QToolButton(self)
        btn.setObjectName("sidebar_handle")
        btn.setFixedSize(14, 56)
        btn.setIconSize(QSize(12, 12))
        btn.setIcon(tool_icon("side_collapse"))
        btn.setProperty("icon_key", "side_collapse")
        btn.setToolTip(self._act_sidebar.toolTip())
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        from views.theme import style as theme_style
        theme_style(btn,             # {accent_rgb}: Preferences ▸ Accent colour
            "QToolButton {{ background: palette(mid); border: none;"
            " border-radius: 4px; }}"
            "QToolButton:hover {{ background: rgb({accent_rgb}); }}")
        btn.clicked.connect(
            lambda: self._act_sidebar.setChecked(
                not self._act_sidebar.isChecked()))
        self._sidebar_handle = btn
        # Its twin on the left line, for «Views and sheets».
        left = QToolButton(self)
        left.setObjectName("views_handle")
        left.setFixedSize(14, 56)
        left.setIconSize(QSize(12, 12))
        key = "side_expand" if self._act_views.isChecked() else \
            "side_collapse"
        left.setIcon(tool_icon(key))
        left.setProperty("icon_key", key)
        left.setToolTip(self._act_views.toolTip())
        left.setCursor(Qt.PointingHandCursor)
        left.setAutoRaise(True)
        left.setStyleSheet(btn.styleSheet())
        left.clicked.connect(
            lambda: self._act_views.setChecked(
                not self._act_views.isChecked()))
        self._views_handle = left
        if not self._act_views.isChecked():
            self._left_panel.hide()
            self._apply_side_sizes()
        area = self._canvas_area
        area.installEventFilter(self)
        self._splitter.splitterMoved.connect(
            lambda *_a: self._place_sidebar_handle())
        self._place_sidebar_handle()

    def _place_sidebar_handle(self) -> None:
        btn = getattr(self, "_sidebar_handle", None)
        if btn is None:
            return
        from PySide6.QtCore import QPoint
        area = self._canvas_area
        edge = area.mapTo(self, QPoint(area.width(), 0))
        # Starts AT the canvas' edge, never over its scroll bar (Marco,
        # 2026-09-14): the splitter handle plus the panel's margin hold it.
        x = max(0, min(edge.x(), self.width() - btn.width()))
        y = edge.y() + (area.height() - btn.height()) // 2
        btn.move(x, max(0, y))
        btn.raise_()
        btn.setVisible(not self._act_clean_screen.isChecked())
        left = getattr(self, "_views_handle", None)
        if left is not None:
            start = area.mapTo(self, QPoint(0, 0))
            left.move(max(0, start.x() - left.width()), max(0, y))
            left.raise_()
            left.setVisible(not self._act_clean_screen.isChecked())

    def _toggle_clean_screen(self, on: bool) -> None:
        from PySide6.QtWidgets import QToolBar
        # The status bar stays (the hint), and so do the hidden bars'
        # and menus' shortcuts: views/clean_screen.py.
        from views.clean_screen import keep_shortcuts_alive, release_shortcuts
        if on:
            self._clean_screen_state = self.saveState()
            self._clean_screen_panel = self._act_sidebar.isChecked()
            self._clean_screen_views = self._act_views.isChecked()
            release_shortcuts(self, getattr(self, "_clean_screen_actions", None))
            self._clean_screen_actions = keep_shortcuts_alive(self)
            for tb in self.findChildren(QToolBar):
                tb.hide()
            self._panel.hide()
            self._left_panel.hide()
            self.statusBar().show()
            self.ruler_h.hide()
            self.ruler_v.hide()
            self._clean_screen_exit_button()
            self._clean_exit_fader.start()      # shows it, gone in 3 s
            self._place_clean_screen_exit()
            self._sidebar_handle.hide()
        else:
            fader = getattr(self, "_clean_exit_fader", None)
            if fader is not None:
                fader.stop()                    # hides the button too
            release_shortcuts(self, getattr(self, "_clean_screen_actions", None))
            self._clean_screen_actions = []
            state = getattr(self, "_clean_screen_state", None)
            if state is not None:
                self.restoreState(state)
            self.statusBar().show()
            self.ruler_h.show()
            self.ruler_v.show()
            if getattr(self, "_clean_screen_panel", True):
                self._set_sidebar_visible(True)
            if getattr(self, "_clean_screen_views", True):
                self._set_views_visible(True)
            QTimer.singleShot(0, self._place_sidebar_handle)

    def _clean_screen_exit_button(self):
        btn = getattr(self, "_clean_exit_btn", None)
        if btn is not None:
            return btn
        from PySide6.QtWidgets import QToolButton
        btn = QToolButton(self._view)
        btn.setObjectName("clean_screen_exit")
        btn.setText("✕  " + tr("Exit clean screen"))
        btn.setToolTip(tr("Back to the workspace (Ctrl+0)"))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoRaise(True)
        from views.theme import style as theme_style
        theme_style(btn,
            "QToolButton {{ background: rgba(30, 36, 44, 170); color: white;"
            " border: 1px solid rgba(255, 255, 255, 90); border-radius: 6px;"
            " padding: 4px 10px; font-weight: bold; }}"
            "QToolButton:hover {{ background: rgba({accent_rgb}, 220); }}")
        btn.clicked.connect(lambda: self._act_clean_screen.setChecked(False))
        btn.hide()
        self._clean_exit_btn = btn
        # Goes after a few seconds, back with the mouse near its corner.
        from views.clean_screen import ExitButtonFader
        self._clean_exit_fader = ExitButtonFader(btn, self._view)
        self._clean_exit_fader.shown.connect(self._place_clean_screen_exit)
        self._view.installEventFilter(self)
        return btn

    def _place_clean_screen_exit(self) -> None:
        btn = getattr(self, "_clean_exit_btn", None)
        if btn is None or not btn.isVisible():
            return
        btn.adjustSize()
        btn.move(self._view.width() - btn.width() - 12, 12)
        btn.raise_()

    def eventFilter(self, obj, event):  # noqa: N802 — Qt override
        from PySide6.QtCore import QEvent
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show):
            if obj is getattr(self, "_view", None):
                self._place_clean_screen_exit()
            if obj is getattr(self, "_canvas_area", None):
                self._place_sidebar_handle()
        return super().eventFilter(obj, event)

    def _ensure_toolbars(self) -> None:
        """Never open with no toolbar at all (#114, macOS: the composer came
        up with none, not even the tools). Hiding one is a choice — made by
        right-clicking a toolbar, and remembered; hiding EVERY one leaves
        nothing to right-click to bring them back, so it is never a choice
        but a broken saved arrangement. Then the factory layout comes back:
        tools on the left, sheet and draw on top."""
        if self._act_clean_screen.isChecked() or not self.isVisible():
            return
        main = (self._tools_tb, self._draw_tb, self._sheet_tb)
        if any(tb.isVisible() for tb in main):
            return
        self.addToolBar(Qt.TopToolBarArea, self._sheet_tb)
        self.addToolBar(Qt.TopToolBarArea, self._draw_tb)
        self.addToolBar(Qt.LeftToolBarArea, self._tools_tb)
        for tb in main:
            tb.show()
        self.statusBar().showMessage(
            tr("The toolbars were hidden — they are back in their places."),
            6000)

    def showEvent(self, event) -> None:
        QTimer.singleShot(0, self._ensure_toolbars)
        QTimer.singleShot(0, self._auto_render_stale)
        QTimer.singleShot(0, self._reload_scale_options)
        # The document may have been swapped under us (New / Open) while
        # the window was closed — re-adopt the scene's compositions.
        scene = self._scene()
        if not scene.compositions:
            comp = Composicion()
            comp.frames.append(comp.default_frame())
            scene.compositions.append(comp)
        if self.comp not in scene.compositions:
            self.comp = scene.compositions[0]
            self.history = ComposerHistory(on_change=self._on_history_change)
        self._reload_comp_combo()
        self._invalidate_geometry_caches()
        self._rebuild_canvas()
        super().showEvent(event)
        # First impression: the whole page in view, whatever the paper size.
        self._view.fitInView(self.canvas.sceneRect(), Qt.KeepAspectRatio)
        self.update_zoom_label()


class SceneThumbnailer:
    """The pictures of the Scenes tab without the composer window.

    The tab drew each scene through ``ComposerWindow.scene_thumbnail``, and
    asking for the composer BUILT it — hidden, with its canvas and its
    sheet's frames — on every document with scenes, since the tab shows by
    default: the plaza opened 2.2 s slower and kept ~140 MB more than in
    0.6.1 (release check, 14-11). A picture needs none of that: only the
    frame camera and the live viewport's render, which this borrows from
    the composer, so the picture is the one a sheet frame gets."""

    render_frame = ComposerWindow.render_frame
    scene_thumbnail = ComposerWindow.scene_thumbnail
    forget_thumbnails = ComposerWindow.forget_thumbnails
    screen_frame = ComposerWindow.screen_frame
    _SCREEN_FRAME_H_MM = ComposerWindow._SCREEN_FRAME_H_MM
    missing_scene = ComposerWindow.missing_scene
    frame_is_perspective = ComposerWindow.frame_is_perspective
    # render_frame asks it (hybrid sheets): without it every scene picture
    # came back empty, the error swallowed by the Scenes tab.
    frame_is_hybrid = ComposerWindow.frame_is_hybrid
    _hybrid_previews = ComposerWindow._hybrid_previews
    _with_frame_camera = ComposerWindow._with_frame_camera
    _scene = ComposerWindow._scene
    comp = None            # no open sheet: read by the borrowed render_frame

    def __init__(self, window) -> None:
        self._window = window
        self.render_cache: dict = {}
        self.hlr_cache: dict = {}
        self.annot_cache: dict = {}
        self._stale: set = set()

    def compute_annotations(self, frame):
        return []                     # a list picture carries no paper text

    def _touch_frame_sheet(self, frame) -> None:
        """No Sheets panel here either (see :meth:`_touch_sheet_page`)."""

    def _touch_sheet_page(self, comp) -> None:
        """No Sheets panel here: the borrowed ``render_frame`` tells the
        composer's panel that a sheet's picture changed (19-11), and this
        list picture has neither the panel nor a sheet to tell."""

    def compute_hlr(self, frame):
        return None                   # pictures are shaded, never vector

    def _own_view_bump(self, scene) -> None:
        """The borrowed ``_with_frame_camera`` bumps the view when a scene
        hides objects, through the composer's own counting (19-11). There
        is no composer here to count it: a plain view bump. Without it the
        picture raised half way, the live view kept the scene's hidden
        objects in its caches and the sheets drew a detail scene's objects
        (Marco, final plaza, 20-11)."""
        getattr(scene, "bump_shown", scene.bump_view)()
