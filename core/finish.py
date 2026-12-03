# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A material's FINISH: how its surface answers light (issue #181).

The viewport paints a colour or a picture; a photorealistic render also
needs to know whether that surface is matte plaster, polished marble,
steel, glass or water. IngeTrazo stores that per named material
(``Material.finish`` in the document's registry); where nobody chose one,
it is guessed from the material's name and its picture's file name, which
already say it in most models («water_calm», «[Water Pool Light]»,
«Metal_10_1K», «Marble_07»…), and a translucent paint reads as glass.

The finish travels in the GLB twice: as plain glTF (roughness, metalness,
and ``KHR_materials_transmission``/``ior`` for glass and water), which any
program understands, and as ``extras["ingetrazo_finish"]``, which the
Render with Blender script turns into a full Blender material.
"""
from __future__ import annotations

import math
import re
from typing import Optional

#: ``auto`` means "guess"; the rest are what a user can pick.
FINISHES = ("matte", "satin", "gloss", "metal", "glass", "water")
AUTO = "auto"

#: English labels for the menu (translated with tr() where shown).
LABELS = {
    AUTO: "Automatic (from the name)",
    "matte": "Matte",
    "satin": "Satin",
    "gloss": "Gloss",
    "metal": "Metal",
    "glass": "Glass",
    "water": "Water",
}

#: What each finish means, channel by channel — the ONE table: the GLB's
#: standard values, the starting point of «Material for the render» (#194)
#: and the values the Render with Blender script sets (it keeps its own
#: copy, as it runs inside Blender: tests/test_material_render.py checks
#: they agree). ``bump`` is the relief (0–1; the water's ripples),
#: ``emission`` the strength of the surface's own light and
#: ``emission_k`` its colour temperature in kelvin. ``coat`` is a layer of
#: varnish over the surface, ``coat_roughness`` how dull that layer is, and
#: ``specular`` the strength of a non-metal's reflection (0.5 = what its
#: refraction index gives). ``edge_radius`` rounds the look of the hard
#: edges, in metres: the model stays as it is.
BASE = {
    "matte": {"roughness": 0.9, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0},
    "satin": {"roughness": 0.45, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0},
    "gloss": {"roughness": 0.1, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0},
    "metal": {"roughness": 0.28, "metallic": 1.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0},
    "glass": {"roughness": 0.0, "metallic": 0.0, "transmission": 1.0,
              "ior": 1.45, "bump": 0.0},
    "water": {"roughness": 0.02, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.33, "bump": 0.24},
}
for _finish, _values in BASE.items():
    _values.update(emission=0.0, emission_k=6500.0,
                   coat=0.5 if _finish == "gloss" else 0.0,
                   coat_roughness=0.03,
                   specular={"matte": 0.3, "glass": 1.0,
                             "water": 1.0}.get(_finish, 0.5),
                   edge_radius=0.0)

#: glTF PBR values per finish: (roughness, metallic, transmission, ior).
PBR = {f: (v["roughness"], v["metallic"], v["transmission"], v["ior"])
       for f, v in BASE.items()}

#: The channels «Material for the render» adjusts, and their range. A
#: material stores only the ones it changes (``Material.render``).
CHANNELS = {
    "roughness": (0.0, 1.0),
    "metallic": (0.0, 1.0),
    "transmission": (0.0, 1.0),
    "ior": (1.0, 3.0),
    "bump": (0.0, 1.0),
    "emission": (0.0, 50.0),
    "emission_k": (1500.0, 12000.0),
    "coat": (0.0, 1.0),
    "coat_roughness": (0.0, 1.0),
    "specular": (0.0, 1.0),
    "edge_radius": (0.0, 0.05),
}


def clean(render) -> dict | None:
    """The adjustments worth keeping: known channels only, numbers inside
    their range; ``None`` when nothing is left (a file from another
    version, a hand-edited one)."""
    if not isinstance(render, dict):
        return None
    out = {}
    for key, (lo, hi) in CHANNELS.items():
        value = render.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value != value:                          # NaN
            continue
        out[key] = min(hi, max(lo, float(value)))
    return out or None


def effective(finish: str, render=None, maps=None) -> dict:
    """Every channel's value: the finish's, then the material's own. With a
    normal map among ``maps`` (core.material_maps) the relief starts at its
    full strength instead of the finish's."""
    values = dict(BASE.get(finish, BASE["matte"]))
    if maps and "normal" in maps:
        values["bump"] = 1.0
    values.update(clean(render) or {})
    return values


def kelvin_rgb(kelvin: float) -> tuple:
    """The colour (RGB 0–1) of a light of ``kelvin`` degrees: a fit of the
    black-body curve — warm orange at 1500 K, white near 6500 K, blue above."""
    t = min(40000.0, max(1000.0, float(kelvin))) / 100.0
    if t <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307
    else:
        r = 329.698727446 * (t - 60) ** -0.1332047592
        g = 288.1221695283 * (t - 60) ** -0.0755148492
        b = 255.0
    return tuple(round(min(255.0, max(0.0, c)) / 255.0, 4) for c in (r, g, b))


#: The channel each map says instead of its slider.
MAPPED = {"normal": "bump", "roughness": "roughness", "metallic": "metallic"}


def blender_values(render, maps=()) -> dict | None:
    """What the GLB's ``extras["ingetrazo_render"]`` carries for Render with
    Blender: the adjusted channels, and the light's colour already worked
    out when it has one of its own. A channel that one of ``maps`` says is
    left out: the GLB already has the map, and its strength."""
    own = clean(render)
    for kind in maps:
        if own:
            own.pop(MAPPED.get(kind), None)
    if not own:
        return None
    out = dict(own)
    if "emission" in own or "emission_k" in own:
        out["emission_rgb"] = list(kelvin_rgb(own.get("emission_k", 6500.0)))
    return out

# Keywords, Spanish / English / Portuguese, matched as whole words or word
# starts in the name and the picture's file name. Order matters: water and
# glass before gloss (a «vidrio pulido» is glass), metal before gloss.
_WORDS = (
    # Short words must end there: «mar» is the sea, «Marble» is stone.
    ("water", r"agua|water|pool|piscina|pileta|espejo[_ ]de[_ ]agua|"
              r"(?:lago|lake|mar|sea)(?![a-záéíóúñç])|ocean|oc[eé]ano|[aá]gua"),
    ("glass", r"vidri|glass|cristal|crystal|vitral|window[_ ]?pane|"
              r"mampara|vidro"),
    ("metal", r"metal|acero|steel|a[cç]o(?![a-záéíóúñç])|alumin|hierro|"
              r"iron|ferro|chrom|"
              r"cromo|inox|bronce|bronze|cobre|copper|lat[oó]n|brass|"
              r"galvaniz|zinc|zinco|titani"),
    ("gloss", r"m[aá]rmol|marble|m[aá]rmore|granit|porcel|cer[aá]mic|"
              r"ceramic|azulej|tile|lacad|lacquer|laca|pulid|polish|"
              r"brillant|glossy|pl[aá]stic|acr[ií]lic|esmalt|enamel|"
              r"lacquered|gleam"),
    ("satin", r"madera|wood|madeira|parquet|parquet|laminad|laminate|"
              r"cuero|leather|couro|satin|satinad|semi"),
)
_RX = [(f, re.compile(r"(?:^|[^a-záéíóúñç])(?:" + pat + r")", re.IGNORECASE))
       for f, pat in _WORDS]


def guess(name: str | None, picture: str | None = None,
          opacity: float | None = None) -> str:
    """The finish a material most likely has, from what it is called."""
    for text in (name, picture):
        if not text:
            continue
        low = str(text).replace("-", "_")
        for finish, rx in _RX:
            if rx.search(low):
                return finish
    if opacity is not None and opacity < 0.999:
        return "glass"
    return "matte"


def resolve(chosen: Optional[str], name: str | None,
            picture: str | None = None,
            opacity: float | None = None) -> str:
    """The finish to use: the user's choice, or the guess when it is
    ``auto``/absent/unknown."""
    if chosen in FINISHES:
        return chosen
    return guess(name, picture, opacity)
