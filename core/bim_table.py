# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The rows of a BIM results table on a sheet (issue #1718).

A :class:`core.composition.TablaBim` on a sheet shows the model's
BIM-tagged objects and their quantities: a schedule of doors and windows,
the areas of the coverings, the volume of the concrete per storey... This
module turns the model's objects into the table's text; the composer only
paints it.

Two steps, both headless:

- :func:`bim_elements` reads the objects of a scene once — class, name,
  type, storey, layer, material, base quantities and budget measure
  (metrado) — the same numbers the BIM panel, the takeoff and the IFC
  export give.
- :func:`bim_table` filters, groups and formats them for one table:
  ``(header, rows, total)`` of plain strings, so a test reads them
  without Qt and the paint step stays dumb.

The rule of the takeoff holds: a quantity that cannot be measured is
left empty (``—``), never a made-up 0.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from core.i18n import tr

#: Every column a table can show, besides ``"q:<Name>"`` base quantities.
COLUMN_KEYS = ("class", "name", "type", "storey", "layer", "material",
               "count", "metrado")

#: Columns that hold text (the others hold numbers that add up).
TEXT_COLUMNS = frozenset(("class", "name", "type", "storey", "layer",
                          "material"))

#: What a summary can group by, and a list sort by.
GROUP_KEYS = ("class", "type", "storey", "layer", "material", "name")

MODES = ("summary", "list")

#: Prefix of a base-quantity column: ``"q:Width"``.
QUANTITY_PREFIX = "q:"

_HEADERS = {
    "class": "IFC class", "name": "Name", "type": "Type",
    "storey": "Storey", "layer": "Layer", "material": "Material",
    "count": "Count", "metrado": "Quantity",
}

#: The takeoff's SI units as they are printed.
_UNIT_TEXT = {"m2": "m²", "m3": "m³", "m": "m", "kg": "kg"}

#: The sign of a value that cannot be measured.
EMPTY = "—"


@dataclass(frozen=True)
class BimRow:
    """One row of the table: its cells in column order. ``total`` marks
    the sum row at the bottom."""

    cells: tuple
    total: bool = False


# ---- reading the model --------------------------------------------------------
def bim_elements(scene, memo: dict | None = None) -> list:
    """Every BIM-tagged object of ``scene`` as a plain record::

        {"class", "name", "type", "storey", "layer", "material",
         "quantities": {name: (value, unit)}, "metrado": (value, unit)}

    The same values as :func:`core.takeoff.takeoff`, without the GlobalIds
    (two objects with one identity make the IFC export refuse, a table on
    a sheet must still draw). ``memo`` is :func:`core.bim.collect_objects`'
    memo, kept by the caller between calls."""
    from core import outliner
    from core.bim import (class_quantities, collect_objects, object_faces,
                          object_metrado)
    from core.takeoff import _UNITS, _layer, _material, exported_class
    try:
        from core.turkiye_delivery import metadata
    except Exception:                              # pragma: no cover
        def metadata(_obj):
            return {}
    parents = outliner.parents(scene.groups)
    project = getattr(scene, "ifc_project", None) or {}
    spatial = project.get("spatial") or {}
    storeys = {s.get("id"): s.get("name") or ""
               for s in spatial.get("storeys") or ()}
    out = []
    for obj in collect_objects(scene, memo):
        faces = object_faces(obj)
        if not faces:
            continue
        try:
            data = metadata(obj) or {}
        except (KeyError, IndexError, AttributeError, TypeError):
            data = {}
        quantities = {}
        for kind, name, value in class_quantities(obj["class"], faces)[1]:
            if _measurable(value):
                quantities[name] = (float(value), _UNITS[kind])
        value, unit = object_metrado(obj)
        cls = exported_class(obj)
        out.append({
            "class": cls,
            "name": obj.get("name") or cls,
            "type": str(data.get("object_type") or ""),
            "storey": storeys.get(data.get("storey_id"), ""),
            "layer": _layer(obj, parents),
            "material": _material(obj, data),
            "quantities": quantities,
            "metrado": (float(value) if _measurable(value) else None, unit),
        })
    return out


def _measurable(value) -> bool:
    return (value is not None and isinstance(value, (int, float))
            and math.isfinite(value) and value > 0.0)


def quantity_names(elements) -> list:
    """The base-quantity names the objects carry (``Width``, ``NetArea``…),
    sorted — the ``q:`` columns a table can offer."""
    return sorted({n for e in elements for n in e.get("quantities", {})})


# ---- one table ------------------------------------------------------------------
def _str_list(value) -> list:
    """A list of strings from a record (a corrupt one reads as empty)."""
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v) for v in value if isinstance(v, str) and v]


def table_columns(tb) -> list:
    """The column keys table ``tb`` shows, in order. A summary starts with
    the ``group_by`` column and keeps only the number columns after it."""
    cols = [c for c in _str_list(tb.columns)
            if c in COLUMN_KEYS or c.startswith(QUANTITY_PREFIX)]
    group = tb.group_by if tb.group_by in GROUP_KEYS else "class"
    if tb.mode == "list":
        return cols or ["class", "name", "metrado"]
    nums = [c for c in cols if c not in TEXT_COLUMNS]
    return [group] + (nums or ["count"])


def header_text(key: str) -> str:
    """A column's heading, translated; a quantity column reads its name."""
    if key.startswith(QUANTITY_PREFIX):
        return key[len(QUANTITY_PREFIX):]
    return tr(_HEADERS.get(key, key))


def table_elements(elements, tb) -> list:
    """The objects table ``tb`` lists: its classes and its filter text
    (``*`` / ``?`` as wildcards, as in the BIM panel)."""
    from core.outliner import text_matches
    classes = {c.casefold() for c in _str_list(tb.classes)}
    query = str(tb.filter or "").strip().casefold()
    out = []
    for e in elements:
        if classes and e["class"].casefold() not in classes:
            continue
        if query and not any(text_matches(e.get(k) or "", query)
                             for k in ("name", "class", "type", "storey",
                                       "layer", "material")):
            continue
        out.append(e)
    return out


def _amounts(elements, key: str) -> dict:
    """``{unit: summed value}`` of a number column over ``elements``;
    an object that cannot be measured adds nothing."""
    sums: dict = {}
    for e in elements:
        if key == "metrado":
            value, unit = e.get("metrado") or (None, "")
        else:
            value, unit = e.get("quantities", {}).get(
                key[len(QUANTITY_PREFIX):], (None, ""))
        if value is not None:
            sums[unit] = sums.get(unit, 0.0) + value
    return sums


def unit_text(unit: str) -> str:
    """A takeoff unit as printed; counted units read «pcs»."""
    if unit == "und":
        return tr("pcs")
    return _UNIT_TEXT.get(unit, unit)


def number_text(value: float, decimals: int, unit: str = "") -> str:
    """``value`` to ``decimals`` with the document's decimal separator and
    its unit: ``12.35 m²``. Counted units have no decimals."""
    from core.units import localized
    d = 0 if unit == "und" else max(0, min(6, int(decimals)))
    text = localized(f"{value:.{d}f}")
    return f"{text} {unit_text(unit)}" if unit else text


def _amount_text(sums: dict, decimals: int) -> str:
    if not sums:
        return EMPTY
    return " + ".join(number_text(v, decimals, u)
                      for u, v in sorted(sums.items()))


def _cell(key: str, group: list, decimals: int) -> str:
    """The text of column ``key`` for a row standing for ``group``."""
    if key == "count":
        return str(len(group))
    if key == "metrado" or key.startswith(QUANTITY_PREFIX):
        return _amount_text(_amounts(group, key), decimals)
    values = {str(e.get(key) or "") for e in group}
    if len(values) == 1:
        return values.pop() or EMPTY
    return EMPTY                         # a summary column with mixed text


def _sort_key(text: str):
    return (text == "", text.casefold())


def bim_table(elements, tb) -> tuple:
    """``(header, rows, total)`` of table ``tb`` over ``elements`` (from
    :func:`bim_elements`): the column headings, one :class:`BimRow` per
    object (list) or per ``group_by`` value (summary), and the total row
    (``None`` when ``show_total`` is off or nothing is listed)."""
    cols = table_columns(tb)
    header = [header_text(c) for c in cols]
    items = table_elements(elements, tb)
    group = tb.group_by if tb.group_by in GROUP_KEYS else "class"
    decimals = tb.decimals
    rows = []
    if tb.mode == "list":
        items = sorted(items, key=lambda e: (_sort_key(str(e.get(group)
                                                           or "")),
                                             _sort_key(e.get("name") or "")))
        for e in items:
            rows.append(BimRow(tuple(_cell(c, [e], decimals) for c in cols)))
    else:
        groups: dict = {}
        for e in items:
            groups.setdefault(str(e.get(group) or ""), []).append(e)
        for value in sorted(groups, key=_sort_key):
            members = groups[value]
            cells = [value or tr("(none)")]
            cells += [_cell(c, members, decimals) for c in cols[1:]]
            rows.append(BimRow(tuple(cells)))
    total = None
    if tb.show_total and items:
        cells = []
        for i, c in enumerate(cols):
            if c in TEXT_COLUMNS:
                cells.append(tr("Total") if i == 0 else "")
            else:
                cells.append(_cell(c, items, decimals))
        if cols[0] not in TEXT_COLUMNS:
            cells[0] = f"{tr('Total')}: {cells[0]}"
        total = BimRow(tuple(cells), total=True)
    return header, rows, total


def bim_table_slice(rows: list, tb) -> tuple:
    """``(rows, page, pages)``: the rows element ``tb`` shows, as the
    sheet index splits (:func:`core.composition.toc_slice`): a page past
    the end shows none, it fills by itself once the model grows."""
    from core.composition import toc_page_count
    pages = toc_page_count(len(rows), tb.per_page)
    if tb.per_page <= 0:
        return list(rows), 1, pages
    page = max(1, int(tb.page or 1))
    if page > pages:
        return [], page, pages
    start = (page - 1) * tb.per_page
    return list(rows[start:start + tb.per_page]), page, pages
