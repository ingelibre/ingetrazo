# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The rows of a BIM results table on a sheet (issue #1718).

A :class:`core.composition.TablaBim` on a sheet shows the model's
BIM-tagged objects and any of their properties: a schedule of doors and
windows by floor, the areas of the coverings, the volume of the concrete
per storey and class... Nothing in it is specific to one use: the columns,
the grouping (up to three levels) and the sorting are all property keys
the user picks. This module turns the objects into the table's text; the
composer only paints it.

Two steps, both headless:

- :func:`bim_elements` reads the objects of a scene once — class, name,
  type, storey, layer, material, status, tag, the outliner groups around
  it, its IFC property sets, base quantities, budget measure (metrado)
  and height — the same numbers the BIM panel, the takeoff and the IFC
  export give.
- :func:`bim_table` filters, groups, sorts and formats them for one
  table: ``(header, rows, total)`` of plain strings, so a test reads them
  without Qt and the paint step stays dumb.

Property keys
-------------
``class``, ``name``, ``type``, ``storey``, ``layer``, ``material``,
``status``, ``tag``
    the object's own text.
``outline`` / ``outline:N``
    its place in the outliner: the full path («Building/Ground floor»),
    or the name of its group at depth N (1 = the top group).
``p:<Pset>.<Name>``
    an IFC property (``p:Pset_WindowCommon.FireRating``).
``q:<Name>``
    a base quantity (``q:Width``, ``q:NetArea``) — summed in groups.
``metrado``
    the class's budget measure (m², m³, m, pcs) — summed in groups.
``count``
    the number of objects.
``geo:bottom`` / ``geo:top`` / ``geo:above_storey``
    the lowest / highest point (m) and the lowest point above the floor
    of its storey (a window's sill, a beam's soffit).
``geo:top_above_storey``
    the highest point above the floor of its storey (a door's head).
``geo:width`` / ``geo:depth`` / ``geo:height``
    the object's overall size along its own directions, as its front view
    shows it — for what has no such base quantity (furniture).
``size``
    the overall width × height in one cell, the frame included (the base
    quantity ``q:Width`` of a door is its largest face's, the leaf).
``pic:plan`` / ``pic:front`` / ``pic:axo``
    a drawing of the object alone (:mod:`core.object_picture`). A column
    only: nothing is grouped, sorted or filtered by a picture.

The rule of the takeoff holds: a value that cannot be measured is left
empty (``—``), never a made-up 0.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from core.i18n import tr

#: The object's own text properties.
TEXT_KEYS = ("class", "name", "type", "storey", "layer", "material",
             "status", "tag")

#: Numbers that add up in a group: the count, the budget measure and
#: every ``q:`` base quantity.
SUM_KEYS = ("count", "metrado")

#: Heights of the object (m): not added up, a group shows their range.
GEO_KEYS = ("geo:bottom", "geo:top", "geo:above_storey",
            "geo:top_above_storey", "geo:width", "geo:depth", "geo:height")

#: Those measured only when a table asks for them (:func:`_overall`).
_OVERALL_KEYS = ("geo:width", "geo:depth", "geo:height")

#: Width × height in one cell.
SIZE_KEY = "size"

#: Pictures of the object, by view (:data:`core.object_picture.VIEWS`).
PICTURE_PREFIX = "pic:"
PICTURE_KEYS = ("pic:plan", "pic:front", "pic:axo")

#: The fixed keys, in the order the panel offers them (``outline:N``,
#: ``p:`` and ``q:`` keys come from the model).
COLUMN_KEYS = TEXT_KEYS + ("outline",) + SUM_KEYS + GEO_KEYS + (
    SIZE_KEY,)

MODES = ("summary", "list")

#: ``rows``: an object (or group) per row; ``columns``: one per column, its
#: properties down the side.
ORIENTATIONS = ("rows", "columns")

#: Grouping levels a table can have.
MAX_GROUP_LEVELS = 3

QUANTITY_PREFIX = "q:"
PROPERTY_PREFIX = "p:"
OUTLINE_PREFIX = "outline:"

_LABELS = {
    "class": "IFC class", "name": "Name", "type": "Type",
    "storey": "Storey", "layer": "Layer", "material": "Material",
    "status": "Status", "tag": "Tag", "outline": "Outliner path",
    "count": "Count", "metrado": "Quantity",
    "geo:bottom": "Bottom elevation", "geo:top": "Top elevation",
    "geo:above_storey": "Height above storey",
    "geo:top_above_storey": "Top above storey",
    "geo:width": "Overall width", "geo:depth": "Overall depth",
    "geo:height": "Overall height", "size": "Width × height",
    "pic:plan": "Plan", "pic:front": "Front view",
    "pic:axo": "Axonometric view",
}

#: The takeoff's SI units as they are printed.
_UNIT_TEXT = {"m2": "m²", "m3": "m³", "m": "m", "kg": "kg"}

#: The sign of a value that cannot be measured, or differs in a group.
EMPTY = "—"


@dataclass(frozen=True)
class BimRow:
    """One row of the table: its cells in column order.

    ``kind`` is ``"row"`` (an object or a summary group), ``"heading"``
    (a group's title in a list: one cell, drawn across the table),
    ``"subtotal"`` (the sums of a group) or ``"total"``. ``level`` is the
    group depth of a heading or subtotal (0 = the outermost). ``source``
    is the object its pictures show — the first one of a group — or
    ``None`` (:class:`core.object_picture.Source`)."""

    cells: tuple
    kind: str = "row"
    level: int = 0
    source: object = field(default=None, compare=False, repr=False)

    @property
    def total(self) -> bool:
        return self.kind == "total"


# ---- keys ---------------------------------------------------------------------
def valid_key(key) -> bool:
    """Whether ``key`` names a property (a corrupt file may hold anything)."""
    if not isinstance(key, str) or not key:
        return False
    if key in COLUMN_KEYS:
        return True
    if key.startswith(OUTLINE_PREFIX):
        return key[len(OUTLINE_PREFIX):].isdigit() and int(
            key[len(OUTLINE_PREFIX):]) >= 1
    if key.startswith(QUANTITY_PREFIX):
        return len(key) > len(QUANTITY_PREFIX)
    if key.startswith(PROPERTY_PREFIX):
        return "." in key[len(PROPERTY_PREFIX):]
    return False


def valid_column(key) -> bool:
    """Whether ``key`` can be a column: a property or a picture."""
    return valid_key(key) or key in PICTURE_KEYS


def is_picture(key: str) -> bool:
    return key in PICTURE_KEYS


def in_columns(tb) -> bool:
    """Whether table ``tb`` writes one object per column."""
    return getattr(tb, "orientation", "rows") == "columns"


def has_pictures(tb) -> bool:
    return any(is_picture(c) for c in table_columns(tb))


def summable(key: str) -> bool:
    """Number columns that may add up over a group: the count, the metrado
    and the base quantities (see :func:`adds_up` for which really do)."""
    return key in SUM_KEYS or key.startswith(QUANTITY_PREFIX)


#: Base quantities in metres that still add up: a length of beams or
#: pipes, a perimeter. Any other length (a window's Width, a slab's Depth)
#: is a size of one object — a group shows its range, never a sum.
_ADDING_LENGTHS = ("Length", "Perimeter")


def adds_up(key: str, elements) -> bool:
    """Whether column ``key`` is summed over ``elements``: the count, the
    metrado, areas, volumes and weights do; a size in metres does not."""
    if key in SUM_KEYS:
        return True
    if not key.startswith(QUANTITY_PREFIX):
        return False
    name = key[len(QUANTITY_PREFIX):]
    if any(name.endswith(n) for n in _ADDING_LENGTHS):
        return True
    units = {value_of(e, key)[1] for e in elements
             if value_of(e, key)[0] is not None}
    return bool(units) and units != {"m"}


def key_label(key: str) -> str:
    """The long name of a key, for the panel: «Outliner level 2»,
    «Pset_WindowCommon › FireRating», «Width (base quantity)»."""
    if key.startswith(OUTLINE_PREFIX):
        return tr("Outliner level {n}").format(n=key[len(OUTLINE_PREFIX):])
    if key.startswith(QUANTITY_PREFIX):
        return tr("{name} (base quantity)").format(
            name=key[len(QUANTITY_PREFIX):])
    if key.startswith(PROPERTY_PREFIX):
        pset, _dot, name = key[len(PROPERTY_PREFIX):].partition(".")
        return f"{pset} › {name}"
    if is_picture(key):
        return tr("Picture: {view}").format(view=tr(_LABELS[key]))
    return tr(_LABELS.get(key, key))


def header_text(key: str, tb=None) -> str:
    """A column's heading on paper: the text the user typed for it on
    table ``tb``, else a short default — a property or quantity reads its
    own name."""
    custom = getattr(tb, "headings", None)
    if isinstance(custom, dict) and isinstance(custom.get(key), str) \
            and custom[key].strip():
        return custom[key].strip()
    if key.startswith(QUANTITY_PREFIX):
        return key[len(QUANTITY_PREFIX):]
    if key.startswith(PROPERTY_PREFIX):
        return key[len(PROPERTY_PREFIX):].partition(".")[2]
    if key.startswith(OUTLINE_PREFIX):
        return tr("Group {n}").format(n=key[len(OUTLINE_PREFIX):])
    return tr(_LABELS.get(key, key))


def available_keys(elements) -> list:
    """Every key the panel can offer for this model, in order: the fixed
    ones, one ``outline:N`` per depth of the outliner, then the IFC
    properties and the base quantities the objects carry."""
    depth = max((len(e.get("outline") or ()) for e in elements), default=0)
    keys = list(TEXT_KEYS) + ["outline"]
    keys += [f"{OUTLINE_PREFIX}{n}" for n in range(1, depth + 1)]
    keys += list(SUM_KEYS) + list(GEO_KEYS) + [SIZE_KEY]
    keys += sorted({PROPERTY_PREFIX + k for e in elements
                    for k in (e.get("props") or {})})
    keys += sorted({QUANTITY_PREFIX + k for e in elements
                    for k in (e.get("quantities") or {})})
    return keys


def quantity_names(elements) -> list:
    """The base-quantity names the objects carry (``Width``, ``NetArea``…),
    sorted."""
    return sorted({n for e in elements for n in e.get("quantities", {})})


def value_of(e: dict, key: str):
    """``(value, unit)`` of property ``key`` of object ``e``: a string for
    text, a float (or ``None`` when it cannot be measured) for numbers."""
    if key in TEXT_KEYS:
        return str(e.get(key) or ""), None
    if key == "outline":
        return "/".join(e.get("outline") or ()), None
    if key.startswith(OUTLINE_PREFIX):
        path = e.get("outline") or ()
        n = int(key[len(OUTLINE_PREFIX):])
        return (str(path[n - 1]) if len(path) >= n else ""), None
    if key == "count":
        return 1.0, ""
    if key == "metrado":
        return tuple(e.get("metrado") or (None, ""))
    if key.startswith(QUANTITY_PREFIX):
        return tuple(e.get("quantities", {}).get(
            key[len(QUANTITY_PREFIX):], (None, "")))
    if key.startswith(PROPERTY_PREFIX):
        v = (e.get("props") or {}).get(key[len(PROPERTY_PREFIX):])
        if isinstance(v, bool):
            return (tr("Yes") if v else tr("No")), None
        if isinstance(v, (int, float)) and math.isfinite(v):
            return float(v), ""
        return ("" if v is None else str(v)), None
    if key == SIZE_KEY:
        return size_text(e, 2), None
    if key in _OVERALL_KEYS:
        return _overall(e).get(key[4:]), "m"
    if key in GEO_KEYS:
        v = (e.get("geo") or {}).get(key[4:])
        return (float(v) if isinstance(v, (int, float))
                and math.isfinite(v) else None), "m"
    return "", None


def _overall(e: dict) -> dict:
    """The object's overall width, depth and height, measured the first
    time a table asks and kept on the record."""
    got = e.get("overall")
    if got is None:
        from core.object_picture import overall_size
        src, faces = e.get("source"), e.get("faces")
        size = overall_size(src, faces) if src is not None and faces else None
        got = e["overall"] = (
            {n: float(v) for n, v in zip(("width", "depth", "height"), size)
             if _measurable(v)} if size else {})
    return got


def size_of(e: dict):
    """The overall ``(width, height)`` in metres, ``None`` when it cannot
    be measured."""
    o = _overall(e)
    return ((o["width"], o["height"]) if "width" in o and "height" in o
            else None)


def size_text(e: dict, decimals: int) -> str:
    """«0.90 × 2.05 m», or nothing when it cannot be measured."""
    wh = size_of(e)
    if wh is None:
        return ""
    return (f"{number_text(wh[0], decimals)} × "
            f"{number_text(wh[1], decimals, 'm')}")


# ---- reading the model --------------------------------------------------------
def bim_elements(scene, memo: dict | None = None) -> list:
    """Every BIM-tagged object of ``scene`` as a plain record::

        {"class", "name", "type", "storey", "layer", "material", "status",
         "tag", "outline": [group names from the top],
         "props": {"Pset.Name": value},
         "quantities": {name: (value, unit)}, "metrado": (value, unit),
         "geo": {"bottom", "top", "above_storey", "top_above_storey"},
         "source": where its geometry is, "faces": its world faces}

    The same values as :func:`core.takeoff.takeoff`, without the GlobalIds
    (two objects with one identity make the IFC export refuse, a table on
    a sheet must still draw). ``memo`` is :func:`core.bim.collect_objects`'
    memo, kept by the caller between calls."""
    from core import outliner
    from core.bim import (class_quantities, collect_objects, object_faces,
                          object_metrado)
    from core.object_picture import Source
    from core.takeoff import _UNITS, _layer, _material, exported_class
    try:
        from core.turkiye_delivery import metadata
    except Exception:                              # pragma: no cover
        def metadata(_obj):
            return {}
    parents = outliner.parents(scene.groups)
    project = getattr(scene, "ifc_project", None) or {}
    spatial = project.get("spatial") or {}
    storeys = {s.get("id"): s for s in spatial.get("storeys") or ()
               if isinstance(s, dict)}
    # The outliner's own order: a group listed first sorts first.
    seq = {id(g): i for i, (g, _p, _d) in enumerate(outliner.walk(
        scene.groups))}
    paths: dict = {}

    def path_of(g) -> tuple:
        """``(names, order)`` of the groups from the top down to ``g``."""
        if g is None:
            return [], []
        p = paths.get(id(g))
        if p is None:
            names, order = path_of(parents.get(id(g)))
            p = paths[id(g)] = (names + [_label(g)],
                                order + [seq.get(id(g), 0)])
        return p

    placed: dict = {}

    def placed_in(g) -> tuple:
        """``(matrix, paint)`` an object inside group ``g`` inherits."""
        if g is None:
            return None, None
        got = placed.get(id(g))
        if got is None:
            base, paint = placed_in(parents.get(id(g)))
            xf = getattr(g, "xform", None)
            if xf is not None:
                base = xf if base is None else base * xf
            got = placed[id(g)] = (base, getattr(g, "material", None) or paint)
        return got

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
        storey = storeys.get(data.get("storey_id")) or {}
        tag = _tag(obj)
        if "group" in obj:
            parent = parents.get(id(obj["group"]))
            outline, order = path_of(parent)
            base, paint = placed_in(parent)
            source = Source(obj["group"], base, paint)
        else:
            outline, order = path_of(obj.get("owner"))
            source = Source(paint=placed_in(obj.get("owner"))[1],
                            faces=tuple(faces))
        out.append({
            "class": cls,
            "name": obj.get("name") or cls,
            "type": str(data.get("object_type") or ""),
            "storey": str(storey.get("name") or ""),
            "layer": _layer(obj, parents),
            "material": _material(obj, data),
            "status": str(tag.get("status") or "").strip().upper(),
            "tag": str(data.get("tag") or data.get("room_number") or ""),
            "outline": list(outline),
            "outline_order": list(order),
            "props": _props(data),
            "quantities": quantities,
            "metrado": (float(value) if _measurable(value) else None, unit),
            "geo": _heights(faces, storey.get("elevation")),
            "source": source,
            "faces": faces,
        })
    return out


def _label(g) -> str:
    """A group's name as the outliner shows it."""
    from core import outliner
    return g.name or (tr("Component") if outliner.kind(g) == "component"
                      else tr("Group"))


def _tag(obj) -> dict:
    group = obj.get("group")
    tag = group.ifc if group is not None else (
        obj["faces"][0].attrs.get("ifc") if obj.get("faces") else None)
    return tag if isinstance(tag, dict) else {}


def _props(data) -> dict:
    """``{"Pset.Name": value}`` of the object's IFC property sets, read
    as stored (a value the IFC export would refuse still shows here)."""
    out = {}
    psets = data.get("psets") if isinstance(data, dict) else None
    if not isinstance(psets, dict):
        return out
    for pset, values in psets.items():
        if not isinstance(values, dict):
            continue
        for name, value in values.items():
            if value is None or value == "":
                continue
            if isinstance(value, (str, bool, int, float)):
                out[f"{pset}.{name}"] = value
    return out


def _heights(faces, storey_elevation) -> dict:
    zs = [v.position.z() for f in faces
          for lp in (f.loop, *f.hole_loops) for v in lp]
    if not zs:
        return {}
    geo = {"bottom": min(zs), "top": max(zs)}
    if isinstance(storey_elevation, (int, float)) and math.isfinite(
            storey_elevation):
        geo["above_storey"] = min(zs) - float(storey_elevation)
        geo["top_above_storey"] = max(zs) - float(storey_elevation)
    return geo


def _measurable(value) -> bool:
    return (value is not None and isinstance(value, (int, float))
            and math.isfinite(value) and value > 0.0)


# ---- one table ------------------------------------------------------------------
def _str_list(value) -> list:
    """A list of strings from a record (a corrupt one reads as empty)."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v) for v in value if isinstance(v, str) and v]


def group_keys(tb) -> list:
    """The grouping levels of table ``tb`` (at most three, no repeats);
    an old record with a single string reads as one level."""
    out = []
    for k in _str_list(tb.group_by):
        if valid_key(k) and k not in out and k != "count":
            out.append(k)
    return out[:MAX_GROUP_LEVELS]


def table_columns(tb) -> list:
    """The column keys table ``tb`` shows, in order. A summary starts with
    one column per grouping level, then the chosen columns."""
    cols = [c for c in _str_list(tb.columns) if valid_column(c)]
    groups = group_keys(tb)
    if tb.mode == "list":
        if not any(not summable(c) and not is_picture(c) for c in cols):
            cols = ["name"] + cols         # a list row needs its object
        return cols if len(cols) > 1 else ["class", "name", "metrado"]
    rest = [c for c in cols if c not in groups]
    return (groups or ["class"]) + (rest or ["count"])


def table_elements(elements, tb) -> list:
    """The objects table ``tb`` lists: its classes and its filter text
    (``*`` / ``?`` as wildcards, as in the BIM panel), matched against the
    object's text properties and its outliner path."""
    from core.outliner import text_matches
    classes = {c.casefold() for c in _str_list(tb.classes)}
    query = str(tb.filter or "").strip().casefold()
    out = []
    for e in elements:
        if classes and e["class"].casefold() not in classes:
            continue
        if query and not any(
                text_matches(value_of(e, k)[0] or "", query)
                for k in TEXT_KEYS + ("outline",)):
            continue
        out.append(e)
    return out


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


def _cell(key: str, group: list, decimals: int, sums_only=False) -> str:
    """The text of column ``key`` for a row standing for ``group``: a
    count, a sum per unit, the common text of the group (``—`` when it
    differs) or the range of a height. ``sums_only`` (subtotal and total
    rows) leaves the non-summed columns blank."""
    if key == "count":
        return str(len(group))
    if is_picture(key):
        return ""                       # drawn, not written
    if key == SIZE_KEY:
        texts = {size_text(e, decimals) for e in group}
        return "" if sums_only else (
            texts.pop() if len(texts) == 1 else "") or EMPTY
    if adds_up(key, group):
        sums: dict = {}
        for e in group:
            value, unit = value_of(e, key)
            if value is not None:
                sums[unit] = sums.get(unit, 0.0) + value
        if not sums:
            return EMPTY
        return " + ".join(number_text(v, decimals, u)
                          for u, v in sorted(sums.items()))
    if sums_only:
        return ""
    values = [value_of(e, key) for e in group]
    numbers = [(v, u) for v, u in values if isinstance(v, float)]
    if numbers and len(numbers) == len(values):
        lo = min(v for v, _u in numbers)
        hi = max(v for v, _u in numbers)
        unit = numbers[0][1] or ""
        a, b = number_text(lo, decimals, unit), number_text(hi, decimals, unit)
        return a if a == b else f"{number_text(lo, decimals)} – {b}"
    if any(v is None for v, _u in values):
        if all(v is None for v, _u in values):
            return EMPTY
    texts = {str(v) if v is not None else "" for v, _u in values}
    if len(texts) == 1:
        return texts.pop() or EMPTY
    return EMPTY


def _sort_value(e: dict, key: str):
    """A sort key for objects: numbers before text, empty values last;
    outliner groups in the outliner's order, not the alphabet's."""
    if key.startswith(OUTLINE_PREFIX) or key == "outline":
        order = e.get("outline_order")
        names = e.get("outline") or ()
        if order and len(order) == len(names):
            n = (len(names) if key == "outline"
                 else int(key[len(OUTLINE_PREFIX):]))
            if len(names) >= n:
                return (0, tuple(order[:n]), "")
            return (2, (), "")
    if key == SIZE_KEY:
        wh = size_of(e)
        return (0, wh, "") if wh else (2, (), "")
    v, _u = value_of(e, key)
    if v is None or v == "":
        return (2, (), "")
    if isinstance(v, float):
        return (0, (v,), "")
    return (1, (), str(v).casefold())


def _group_value(e: dict, key: str) -> str:
    """The text an object is grouped under: numbers grouped by their
    printed value, so 1.2 m and 1.20 m fall together."""
    v, unit = value_of(e, key)
    if isinstance(v, float):
        return number_text(v, 2, unit or "")
    return "" if v is None else str(v)


def _group_order(e: dict, key: str):
    return _sort_value(e, key)


def _split(items, key):
    """``[(value text, members)]`` of ``items`` grouped by ``key``, in
    sort order (empty last)."""
    groups: dict = {}
    order: dict = {}
    for e in items:
        g = _group_value(e, key)
        groups.setdefault(g, []).append(e)
        order.setdefault(g, _group_order(e, key))
    return [(g, groups[g]) for g in sorted(groups, key=lambda g: order[g])]


def _sorted(items, tb) -> list:
    key = tb.sort_by if valid_key(tb.sort_by) else "name"
    out = sorted(items, key=lambda e: (_sort_value(e, key),
                                       _sort_value(e, "name")))
    return out[::-1] if tb.sort_desc else out


def bim_table(elements, tb) -> tuple:
    """``(header, rows, total)`` of table ``tb`` over ``elements`` (from
    :func:`bim_elements`).

    - *summary*: one row per combination of the grouping levels, a column
      for each level, then the chosen columns summed; with ``subtotals``
      and two or more levels, a subtotal row closes each outer group.
    - *list*: one row per object, sorted by ``sort_by``; with grouping
      levels the objects are ordered by them, and with ``group_headings``
      each group gets a heading row and (``subtotals``) a subtotal row.

    One object per column (``orientation``) writes neither headings nor
    subtotals: the rows are its columns, and those belong to rows.

    The total row is ``None`` when ``show_total`` is off or nothing is
    listed."""
    cols = table_columns(tb)
    header = [header_text(c, tb) for c in cols]
    items = table_elements(elements, tb)
    groups = group_keys(tb)
    d = tb.decimals
    headings = bool(tb.group_headings) and not in_columns(tb)
    subtotals = bool(tb.subtotals) and not in_columns(tb)
    rows: list = []

    def sums_row(members, level, label_cells):
        cells = list(label_cells)
        for c in cols[len(cells):]:
            cells.append(_cell(c, members, d, sums_only=True))
        return BimRow(tuple(cells), "subtotal", level)

    if tb.mode == "list":
        def emit(members, level):
            if level >= len(groups):
                for e in _sorted(members, tb):
                    rows.append(BimRow(tuple(_cell(c, [e], d)
                                             for c in cols),
                                       source=e.get("source")))
                return
            key = groups[level]
            for value, sub in _split(members, key):
                if headings:
                    rows.append(BimRow((value or tr("(none)"),),
                                       "heading", level))
                emit(sub, level + 1)
                if headings and subtotals:
                    first = f"{tr('Subtotal')} ({len(sub)})"
                    cells = [first] + [
                        _cell(c, sub, d, sums_only=True)
                        for c in cols[1:]]
                    if adds_up(cols[0], sub):
                        cells[0] = (f"{tr('Subtotal')}: "
                                    f"{_cell(cols[0], sub, d)}")
                    rows.append(BimRow(tuple(cells), "subtotal", level))
        if groups and headings:
            emit(items, 0)
        else:
            ordered = _sorted(items, tb)
            for key in reversed(groups):        # stable: outer level last
                ordered.sort(key=lambda e, k=key: _group_order(e, k))
            for e in ordered:
                rows.append(BimRow(tuple(_cell(c, [e], d) for c in cols),
                                   source=e.get("source")))
    else:
        levels = groups or ["class"]

        def emit_summary(members, level, prefix):
            key = levels[level]
            for value, sub in _split(members, key):
                here = prefix + [value or tr("(none)")]
                if level + 1 < len(levels):
                    emit_summary(sub, level + 1, here)
                    if subtotals:
                        label = here + [tr("Subtotal")] + [""] * (
                            len(levels) - len(here) - 1)
                        rows.append(sums_row(sub, level, label))
                else:
                    cells = here + [_cell(c, sub, d)
                                    for c in cols[len(levels):]]
                    rows.append(BimRow(tuple(cells),
                                       source=_sorted(sub, tb)[0].get(
                                           "source")))
        if items:
            emit_summary(items, 0, [])
    total = None
    if tb.show_total and items:
        cells = []
        for i, c in enumerate(cols):
            if adds_up(c, items):
                cells.append(_cell(c, items, d))
            else:
                cells.append(tr("Total") if i == 0 else "")
        if adds_up(cols[0], items):
            cells[0] = f"{tr('Total')}: {cells[0]}"
        total = BimRow(tuple(cells), "total")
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


# ---- {bim:…} fields in any sheet text -------------------------------------------
#: Short property names a field may use, each tried in order until one the
#: selected objects carry: ``{bim:IfcSlab.area}`` sums NetArea, else
#: GrossArea…
FIELD_ALIASES = {
    "area": ("q:NetArea", "q:GrossArea", "q:NetSideArea", "q:GrossSideArea",
             "q:NetFloorArea", "q:GrossFloorArea", "q:Area"),
    "volume": ("q:NetVolume", "q:GrossVolume", "q:Volume"),
    "length": ("q:Length", "q:NetLength", "q:GrossLength"),
    "width": ("q:Width", "q:OverallWidth"),
    "height": ("q:Height", "q:OverallHeight"),
    "perimeter": ("q:Perimeter", "q:GrossPerimeter", "q:NetPerimeter"),
    "weight": ("q:NetWeight", "q:GrossWeight", "q:Weight"),
    "quantity": ("metrado",),
    "sill": ("geo:above_storey",),
}


def _split_field(body: str) -> list:
    """The ``.``-separated parts of a field body; a part in double quotes
    may hold dots (``name="W0.1"``) and ``p:<Pset>.<Name>`` stays one part."""
    parts, cur, quoted = [], "", False
    for ch in body:
        if ch == '"':
            quoted = not quoted
            cur += ch
        elif ch == "." and not quoted:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    out: list = []
    for p in parts:
        prev = out[-1] if out else None
        if (prev is not None and prev.strip().startswith(PROPERTY_PREFIX)
                and "." not in prev and "=" not in prev):
            out[-1] = prev + "." + p          # p:Pset + Name → p:Pset.Name
        else:
            out.append(p)
    return [p.strip() for p in out]


def parse_field(body: str):
    """``(classes, filters, key)`` of a field body such as
    ``layer=Walls.IfcWall.volume``, or ``None`` when it does not read as
    one (the text then stays as typed, so the mistake shows on paper).

    The last part is the property — an alias of :data:`FIELD_ALIASES` or
    any table key —; every part before it selects objects: an IFC class
    (several classes add up), or ``key=value`` on any text key
    (``layer``, ``storey``, ``outline:2``, ``p:Pset_….Name``…) with ``*``
    and ``?`` as wildcards."""
    parts = _split_field(body)
    if len(parts) < 1 or not parts[-1]:
        return None
    prop = parts[-1]
    if prop.lower() in FIELD_ALIASES:
        key = prop.lower()
    elif valid_key(prop):
        key = prop
    else:
        return None
    classes, filters = [], []
    for part in parts[:-1]:
        if "=" in part:
            k, _eq, v = part.partition("=")
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            if not valid_key(k) or summable(k):
                return None
            filters.append((k, v))
        elif part.lower().startswith("ifc") and part.replace("_", "").isalnum():
            classes.append(part)
        else:
            return None
    return classes, filters, key


def field_elements(elements, classes, filters) -> list:
    """The objects a field's selectors pick."""
    from core.outliner import text_matches
    wanted = {c.casefold() for c in classes}
    out = []
    for e in elements:
        if wanted and e["class"].casefold() not in wanted:
            continue
        if any(not text_matches(str(value_of(e, k)[0] or ""), v.casefold())
               for k, v in filters):
            continue
        out.append(e)
    return out


def bim_field(body: str, elements, decimals: int = 2):
    """The text of field ``{bim:<body>}`` over ``elements``: a count, a sum
    per unit, the common text of the objects or the range of a size —
    exactly as a BIM table's cell for the same objects. ``None`` when the
    body does not parse (the caller leaves the field as typed)."""
    parsed = parse_field(body)
    if parsed is None:
        return None
    classes, filters, key = parsed
    picked = field_elements(elements, classes, filters)
    if key in FIELD_ALIASES:
        aliases = FIELD_ALIASES[key]
        key = next((a for a in aliases
                    if any(value_of(e, a)[0] not in (None, "")
                           for e in picked)), aliases[0])
    if key == "count":
        return str(len(picked))
    if not picked:
        return EMPTY
    return _cell(key, picked, decimals)


_FIELD_CACHE: dict = {}


def scene_elements(scene) -> list:
    """:func:`bim_elements` of ``scene``, read once per model version (a
    sheet with many fields, and every page of a print, share one read)."""
    if scene is None:
        return []
    key = (id(scene), getattr(scene, "version", None))
    hit = _FIELD_CACHE.get("key")
    if hit == key:
        return _FIELD_CACHE["elements"]
    if _FIELD_CACHE.get("scene_id") != id(scene):
        _FIELD_CACHE["memo"] = {}            # another document: a fresh memo
    try:
        elements = bim_elements(scene, _FIELD_CACHE.setdefault("memo", {}))
    except Exception:              # a field must never break the sheet
        import logging
        logging.getLogger(__name__).exception("BIM field: reading the "
                                              "model failed")
        elements = []
    _FIELD_CACHE.update(key=key, elements=elements, scene_id=id(scene))
    return elements
