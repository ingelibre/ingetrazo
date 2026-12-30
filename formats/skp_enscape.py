# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 moominot and IngeTrazo contributors.
"""What the Enscape render plug-in keeps in a .skp, read for the render.

**Lights.** A light is a component whose attribute dictionary
``Enscape.Light`` holds, under ``LightData``, a small XML text::

    <SketchupLight xsi:type="SketchupSpotLight">
      <Luminosity>1000</Luminosity>
      <BeamAngle>1.0471975511965976</BeamAngle>
    </SketchupLight>

``Luminosity`` is in lumens and ``BeamAngle`` (the cone's full angle) in
radians. A point light's ``LightSourceRadius`` is in metres; ``Length``,
``Width`` and a disk's ``LightSourceRadius`` are in inches. There is no colour
or temperature: the light is white. It sits at the component's origin and
shines along its +Z; a rectangle's width runs along X, its length along Y. A
linear light is a tube along Y that shines all round: it comes in as four thin
area lights round it, a quarter of the lumens each.

**Library objects** (plants, furniture…). The component's dictionary is
``Enscape.Asset`` (``Id``, ``Source``) and the file holds only an envelope of
the real object. It comes in as a translucent stand-in the render leaves out.

Both go to ``group.ext["render_studio"]``, where the Render Studio extension
reads them. No XML parser: the file is untrusted input and only a handful of
numbers are read from it, so they are picked out with a pattern.
"""
from __future__ import annotations

import copy
import math
import re
import uuid

_RENDER_KEY = "render_studio"
_ASSET_KEY = "enscape_asset"
#: How a stand-in shows in the drawing: a soft green at 30 %.
STAND_IN_PAINT = {"color": (0.45, 0.75, 0.55), "opacity": 0.3}

_INCH = 0.0254
_TYPE = re.compile(r'xsi:type\s*=\s*"Sketchup(Point|Spot|Linear|Rectangular|Disk)Light"')
_TUBE_THICKNESS = 0.02


def _number(text: str, tag: str, default=None):
    m = re.search(r"<%s>\s*([-+0-9.eE]+)\s*</%s>" % (tag, tag), text)
    if not m:
        return default
    try:
        value = float(m.group(1))
    except ValueError:
        return default
    return value if math.isfinite(value) else default


def parse_light(xml_text) -> dict | None:
    """The light of a ``LightData`` text, in the component's own axes and
    without id or name; None when it is not a light we know."""
    if not isinstance(xml_text, str):
        return None
    m = _TYPE.search(xml_text)
    if not m:
        return None
    kind = m.group(1)
    light = {"on": True, "pos": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0],
             "unit": "lm",
             "power": max(0.0, _number(xml_text, "Luminosity", 1000.0)),
             "kelvin": None, "color": [1.0, 1.0, 1.0], "shadow": True}
    metre = 1.0 / _INCH          # the default length of a side, in inches
    if kind == "Point":
        light["type"] = "point"
        radius = _number(xml_text, "LightSourceRadius")
        if radius is not None:
            light["radius"] = radius
    elif kind == "Spot":
        light["type"] = "spot"
        angle = _number(xml_text, "BeamAngle")
        if angle is not None:
            light["spot_angle"] = math.degrees(angle)
    elif kind == "Disk":
        size = 2.0 * _number(xml_text, "LightSourceRadius", metre / 2) * _INCH
        light.update(type="area", shape="disk", size=size, size_y=size)
    else:
        light.update(type="area", shape="rectangle",
                     size=_number(xml_text, "Width", metre) * _INCH,
                     size_y=_number(xml_text, "Length", metre) * _INCH)
        if kind == "Linear":
            light.update(size=_TUBE_THICKNESS, tube=True)
    return light


def marks(entity) -> dict:
    """``{"light": …, "asset": …}`` of an instance or definition, each only
    when it carries it."""
    dicts = getattr(entity, "attribute_dictionaries", None)
    if not isinstance(dicts, dict):
        return {}
    out = {}
    block = dicts.get("Enscape.Light")
    if isinstance(block, dict):
        light = parse_light(block.get("LightData"))
        if light is not None:
            out["light"] = light
    block = dicts.get("Enscape.Asset")
    if isinstance(block, dict) and (block.get("Id") or block.get("Source")):
        out["asset"] = {"id": str(block.get("Id") or ""),
                        "source": str(block.get("Source") or "")}
    return out


def collect(by_id, roots):
    """``(definitions, instances)``: the marks by definition id and by the
    placement's entity id. Empty for a file without any."""
    definitions = {did: found for did, d in by_id.items()
                   if did is not None and (found := marks(d))}
    instances = {}
    for owner in list(by_id.values()) + list(roots):
        for ins in getattr(owner, "instances", None) or ():
            eid = getattr(ins, "id", None)
            if eid is not None and eid not in instances and (found := marks(ins)):
                instances[eid] = found
    return definitions, instances


def _tube_parts(light: dict) -> list:
    """Four area lights facing +Z, -Z, +X and -X round a tube along Y."""
    thick, length = light["size"], light["size_y"]
    parts = []
    for direction in ((0, 0, 1), (0, 0, -1), (1, 0, 0), (-1, 0, 0)):
        # An area light's width and length run along x and y facing ±Z, and
        # along -y and z facing ±X.
        size, size_y = (thick, length) if direction[2] else (length, thick)
        parts.append(dict(light, dir=[float(c) for c in direction],
                          pos=[c * thick / 2.0 for c in direction],
                          size=size, size_y=size_y,
                          power=light["power"] / 4.0))
    return parts


def render_lights(light: dict, name: str) -> list:
    """The lights one placement carries: its own ids, ``name``d."""
    light = dict(light)
    parts = _tube_parts(light) if light.pop("tube", False) else [light]
    for i, part in enumerate(parts):
        part["id"] = uuid.uuid4().hex[:8]
        part["name"] = name if len(parts) == 1 else f"{name} {i + 1}/{len(parts)}"
    return parts


def mark_group(group, record: dict, names: dict) -> None:
    """Put a placement's marks on its group; ``names`` maps a light type to
    the name its lights take."""
    if not record:
        return
    ext = dict(group.ext or {})
    block = dict(ext.get(_RENDER_KEY) or {})
    light = record.get("light")
    if light is not None:
        block["lights"] = render_lights(light, names[light["type"]])
    asset = record.get("asset")
    if asset is not None:
        ext[_ASSET_KEY] = dict(asset)
        # The paint it wore, to give back when the stand-in is cleared.
        block["stand_in"] = {"material": copy.deepcopy(group.material)}
        group.material = dict(STAND_IN_PAINT)
    # The component is only the symbol of a light, or the envelope of a
    # library object: it stays in the drawing and out of the render.
    block["hide_in_render"] = True
    ext[_RENDER_KEY] = block
    group.ext = ext


def strip_paint(mesh, paint_keys) -> None:
    """An envelope's own colours mean nothing: dropped, so the stand-in's
    translucent paint shows on every face."""
    for face in mesh.faces:
        for key in [k for k in face.attrs
                    if k in paint_keys or k.startswith("back_")]:
            face.attrs.pop(key)
