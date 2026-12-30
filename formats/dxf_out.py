# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""DXF writer for view exports (composer C4, File ▸ Export ▸ Current view).

Writes a DXF R2000 through ezdxf: a real HEADER with ``$INSUNITS``, a
LTYPE table and one LAYER per line class or model layer, LINE entities
(and SOLID ones for filled areas, TEXT for the words a line type writes) —
what Illustrator, LibreCAD, AutoCAD and IngeCAD all read as vectors
(issue #428, @pkoska). The drawing is the true-size orthographic view, not
paper, in the document's length unit.
"""
from __future__ import annotations

import re
from pathlib import Path

#: The DXF release written: R2000 is the oldest that carries a full header
#: and the newest that every CAD, Illustrator included, opens.
DXF_VERSION = "R2000"

#: ``$INSUNITS`` code of each document length unit. The fractional and
#: feet-and-inches forms follow the number a length field shows for them
#: (``core.units.length_number``): decimal feet, or decimal inches.
_INSUNITS = {"m": 6, "cm": 5, "mm": 4, "in": 1, "in-frac": 1,
             "ft": 2, "ft-in": 2, "ft-in-frac": 2}

#: The line types a view export may declare: description and pattern in
#: metres at 1:1 (dash > 0, gap < 0, dot 0); the CAD's LTSCALE adapts them
#: to the plot scale.
_LTYPES = {
    "DASHED": ("__ __ __ __", (0.5, -0.25)),
    "HIDDEN": ("_ _ _ _ _ _", (0.25, -0.125)),
    "DASHEDX2": ("____  ____  ____", (1.0, -0.5)),
    "DOT": (". . . . . .", (0.0, -0.25)),
    "DASHDOT": ("__ . __ . __", (0.5, -0.25, 0.0, -0.25)),
    "DIVIDE": ("__ . . __ . . __", (0.5, -0.25, 0.0, -0.25, 0.0, -0.25)),
    "CENTER": ("____ _ ____ _ ____", (1.25, -0.25, 0.25, -0.25)),
    "PHANTOM": ("____ _ _ ____ _ _", (1.25, -0.25, 0.25, -0.25, 0.25, -0.25)),
    "BORDER": ("__ __ . __ __ .", (0.5, -0.25, 0.5, -0.25, 0.0, -0.25)),
}

_INVALID_LAYER_CHARS = re.compile(r'[<>/\\":;?*|=`\x00-\x1f]')
_INVALID_LTYPE_CHARS = _INVALID_LAYER_CHARS


def _layer_name(name: str) -> str:
    clean = _INVALID_LAYER_CHARS.sub("_", (name or "VISTA").strip().upper())
    return clean.replace(" ", "_")[:255] or "VISTA"


def _nearest_aci(rgb) -> int:
    """The standard palette colour (1–255, 7 excluded) closest to ``rgb``
    (0–1 floats). An ``int`` is already a colour index."""
    if isinstance(rgb, int):
        if not 1 <= rgb <= 255:
            raise ValueError("a DXF colour index goes from 1 to 255")
        return rgb
    from ezdxf.colors import DXF_DEFAULT_COLORS, int2rgb
    r, g, b = (float(c) * 255.0 for c in rgb[:3])
    best, best_d = 7, float("inf")
    for aci in range(1, 256):
        if aci == 7:
            continue
        cr, cg, cb = int2rgb(DXF_DEFAULT_COLORS[aci])
        d = (cr - r) ** 2 + (cg - g) ** 2 + (cb - b) ** 2
        if d < best_d:
            best, best_d = aci, d
    return best


def _document_unit() -> str:
    try:
        from core.units import model_unit
        return model_unit()
    except Exception:  # noqa: BLE001 — outside the app: metres
        return "m"


def save_dxf_lines(path: str | Path, segments, layer: str = "VISTA",
                   units: str | None = None) -> int:
    """Write ``segments`` — an iterable of (x0, y0, x1, y1) in metres —
    as LINE entities on ``layer``. Returns the number of lines written."""
    return save_dxf_layers(path, [(layer, segments)], units=units)


def save_dxf_layers(path: str | Path, groups, solids=(), texts=(),
                    units: str | None = None, arcs=(), circles=()) -> int:
    """Write several ``(layer, segments)`` groups into one DXF — the
    composer's line classes (edges / profiles / section cut) each on its
    own layer, so the CAD's pen table gives them their weights. Empty
    groups still declare their layer. Returns the number of lines, arcs and
    circles written.

    Everything comes in metres and goes out in ``units`` (a length code of
    ``core.units``; by default the document's), declared in ``$INSUNITS``.

    A group may carry a third element, its linetype: ``"DASHED"`` for the
    hidden lines (issue #81), ``"DASHDOT"`` or ``"DOT"`` for a model layer
    inked that way — declared in the LTYPE table so any CAD draws that
    layer so on its own. A fourth, an RGB colour (0–1), colours the layer
    with the nearest colour of the standard palette, or is that palette's
    index itself (1–255). A fifth, a dash
    pattern in metres, declares a line type of its own by the third's name
    (a document's custom line type).

    ``solids`` — ``(layer, quads, rgb)`` groups, each quad four corners
    (bottom left, bottom right, top left, top right, DXF's own SOLID
    order) — go out as SOLID entities on their layer, first, so the lines
    are drawn over them: the filled cuts and the grounds under the
    hatches. ``texts`` — ``(layer, x, y, height, degrees, text)`` — go out
    as TEXT entities centred on their point: the words a line type writes
    along its lines. ``arcs`` — ``(layer, cx, cy, radius, start, end)``,
    counter-clockwise degrees — and ``circles`` — ``(layer, cx, cy,
    radius)`` — go out as true ARC and CIRCLE entities (#1950)."""
    import ezdxf
    from ezdxf.enums import TextEntityAlignment

    from core.units import length_number

    unit = units if units is not None else _document_unit()
    unit = unit if unit in _INSUNITS else "m"
    scale = length_number(1.0, unit)
    doc = ezdxf.new(DXF_VERSION, units=_INSUNITS[unit])
    doc.header["$MEASUREMENT"] = 0 if unit in ("in", "in-frac", "ft",
                                               "ft-in", "ft-in-frac") else 1
    msp = doc.modelspace()

    table = dict(_LTYPES)
    for group in groups:
        if len(group) > 4 and group[2] and group[4]:
            table.setdefault(group[2], (
                "".join("_" if v > 0 else " " if v < 0 else "."
                        for v in group[4]), tuple(group[4])))

    def linetype(name) -> str:
        if not name or name == "CONTINUOUS":
            return "CONTINUOUS"
        clean = _INVALID_LTYPE_CHARS.sub("_", str(name)).replace(" ", "_")
        if clean not in doc.linetypes:
            desc, pattern = table.get(name, ("", ()))
            if not pattern:
                return "CONTINUOUS"
            scaled = [d * scale for d in pattern]
            doc.linetypes.add(clean, [sum(abs(d) for d in scaled), *scaled],
                              description=desc)
        return clean

    def layer(raw, ltype="CONTINUOUS", rgb=None) -> str:
        name = _layer_name(raw)
        if name not in doc.layers:
            lay = doc.layers.add(name, color=7, linetype=ltype)
            if rgb is not None:
                lay.dxf.color = _nearest_aci(rgb)
        return name

    def pt(x, y):
        return (x * scale, y * scale)

    for raw, quads, rgb in solids:
        name = layer(raw, rgb=rgb)
        for a, b, c, d in quads:
            msp.add_solid([pt(*a), pt(*b), pt(*c), pt(*d)],
                          dxfattribs={"layer": name})
    for raw, x, y, height, angle, words in texts:
        name = layer(raw)
        t = msp.add_text(str(words).replace("\n", " "),
                         height=height * scale,
                         dxfattribs={"layer": name, "rotation": angle})
        t.set_placement(pt(x, y), align=TextEntityAlignment.MIDDLE_CENTER)
    n = 0
    for group in groups:
        ltype = linetype(group[2] if len(group) > 2 else None)
        name = layer(group[0], ltype,
                     group[3] if len(group) > 3 else None)
        for x0, y0, x1, y1 in group[1]:
            msp.add_line(pt(x0, y0), pt(x1, y1), dxfattribs={"layer": name})
            n += 1
    for raw, cx, cy, radius, start, end in arcs:
        msp.add_arc(pt(cx, cy), radius * scale, start, end,
                    dxfattribs={"layer": layer(raw)})
        n += 1
    for raw, cx, cy, radius in circles:
        msp.add_circle(pt(cx, cy), radius * scale,
                       dxfattribs={"layer": layer(raw)})
        n += 1
    doc.saveas(str(path))
    return n
