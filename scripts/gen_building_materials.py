# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Generate the «Building materials» category of the bundled library.

Insulation, plaster, screed, pipes and metals: what a building is made of,
under names a takeoff can use. Like ``gen_textures.py`` the images are
original, deterministic (fixed seed) and seamless (everything wraps around
the tile); re-run to regenerate:

    python scripts/gen_building_materials.py

Writes ``resources/textures/library/building/<name>.png`` (512 px, one
palette of shades each) and replaces only the ``building`` category of
``resources/textures/library.json``. A material whose real surface has no
pattern (gypsum board, sanitary ceramic, white lacquer) is an entry with a
``color`` and no ``file``. Needs NumPy only.
"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import numpy as np

PX = 512
ROOT = Path(__file__).resolve().parent.parent
TEX = ROOT / "resources" / "textures"
CATEGORY = "building"


# ---- Seamless building blocks -----------------------------------------------

def _noise(rng, sx, sy=None):
    """Gaussian noise of zero mean and unit deviation, smoothed by ``sx`` and
    ``sy`` pixels. The blur is done in the frequency domain, so it wraps."""
    sy = sx if sy is None else sy
    fx = np.fft.rfftfreq(PX)
    fy = np.fft.fftfreq(PX)[:, None]
    blur = np.exp(-2 * np.pi ** 2 * ((sx * fx) ** 2 + (sy * fy) ** 2))
    out = np.fft.irfft2(np.fft.rfft2(rng.standard_normal((PX, PX))) * blur,
                        s=(PX, PX))
    return (out - out.mean()) / out.std()


def _cells(rng, count, jitter=0.9):
    """A wrapped Voronoi diagram of ``count`` × ``count`` cells: each pixel's
    cell number, and its distance to the border (in pixels)."""
    size = PX / count
    off = (rng.random((count, count, 2)) - 0.5) * jitter
    y, x = np.mgrid[:PX, :PX] + 0.5
    cx, cy = (x // size).astype(int), (y // size).astype(int)
    near = np.full((PX, PX), np.inf)
    second = near.copy()
    cell = np.zeros((PX, PX), int)
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            gx, gy = cx + dx, cy + dy
            o = off[gy % count, gx % count]
            d = np.hypot((gx + 0.5 + o[..., 0]) * size - x,
                         (gy + 0.5 + o[..., 1]) * size - y)
            closer = d < near
            second = np.where(closer, near, np.minimum(second, d))
            cell = np.where(closer, (gy % count) * count + gx % count, cell)
            near = np.where(closer, d, near)
    return cell, second - near


def _fibres(rng, count, length, spread, strength):
    """``count`` curved fibres about ``length`` pixels long, lying within
    ``spread`` radians of horizontal, lighter or darker than the ground."""
    steps = max(8, int(length * 1.5))
    t = np.linspace(0.0, 1.0, steps)
    span = length * rng.uniform(0.4, 1.6, (count, 1))
    angle = (rng.normal(0.0, spread, (count, 1))
             + rng.normal(0.0, 0.35, (count, 1)) * t)
    x = rng.uniform(0, PX, (count, 1)) + np.cumsum(np.cos(angle), 1) * span / steps
    y = rng.uniform(0, PX, (count, 1)) + np.cumsum(np.sin(angle), 1) * span / steps
    tone = np.broadcast_to(rng.uniform(-1, 1, (count, 1)) * span / steps,
                           x.shape)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - x0, y - y0
    out = np.zeros((PX, PX))
    for dx, wx in ((0, 1 - fx), (1, fx)):
        for dy, wy in ((0, 1 - fy), (1, fy)):
            np.add.at(out, ((y0 + dy) % PX, (x0 + dx) % PX), tone * wx * wy)
    return out / out.std() * strength


def _seam(border, width):
    """1 on the border between cells, fading over ``width`` pixels."""
    return np.exp(-border / width)


# ---- Recipes: the change of brightness, in steps of 0–255 --------------------

def mineral_wool(rng):
    return (_fibres(rng, 9000, 55, 0.28, 13) + _noise(rng, 30, 6) * 5
            + _noise(rng, 1) * 2)


def wood_fibre(rng):
    return _fibres(rng, 14000, 14, 3.0, 11) + _noise(rng, 4) * 3


def xps(rng):
    return _noise(rng, 0.8) * 2.5 + _noise(rng, 40, 1.2) * 2


def eps(rng):
    cell, border = _cells(rng, 38)
    return (rng.normal(0, 2, 38 * 38)[cell] - 17 * _seam(border, 1.8)
            + _noise(rng, 1))


def phenolic_foam(rng):
    cell, border = _cells(rng, 90)
    return rng.normal(0, 5, 90 * 90)[cell] - 10 * _seam(border, 1.0)


def interior_plaster(rng):
    return _noise(rng, 1.1) * 2.6 + _noise(rng, 3) * 1.8


def screed(rng):
    pores = np.clip(_noise(rng, 1.3) - 2.6, 0, None)
    return (_noise(rng, 0.7) * 4 + _noise(rng, 2.5) * 2.5
            + _noise(rng, 9) * 2 - pores * 45)


def fibre_cement(rng):
    return (_fibres(rng, 1500, 16, 0.5, 3.2) + _noise(rng, 0.8) * 1.6
            + _noise(rng, 24, 2) * 1.2)


def vitrified_clay(rng):
    specks = np.clip(_noise(rng, 1.4) - 2.7, 0, None)
    return _noise(rng, 2) * 2.2 + _noise(rng, 6) * 2 - specks * 40


def zinc(rng):
    return _noise(rng, 60, 0.7) * 2 + _noise(rng, 1) * 1.2 + _noise(rng, 7) * 1.2


def structural_steel(rng):
    return _noise(rng, 1) * 1.8 + _noise(rng, 5) * 2.2 + _noise(rng, 12, 3) * 1.5


def galvanised_steel(rng):
    cell, border = _cells(rng, 34, jitter=1.3)
    return (rng.normal(0, 5, 34 * 34)[cell] - 2.5 * _seam(border, 1.2)
            + _noise(rng, 1, 5) * 1.5)


#: name, recipe, base colour (0–255), tile size in metres
TEXTURES = (
    ("Mineral wool", mineral_wool, (206, 182, 116), 0.5),
    ("Wood fibre", wood_fibre, (176, 138, 92), 0.3),
    ("XPS", xps, (160, 196, 214), 0.3),
    ("EPS", eps, (240, 241, 241), 0.2),
    ("Phenolic foam", phenolic_foam, (214, 160, 140), 0.1),
    ("Interior plaster", interior_plaster, (236, 233, 226), 0.3),
    ("Gypsum board", None, (232, 230, 224), None),
    ("Screed", screed, (160, 158, 153), 0.5),
    ("Fibre cement", fibre_cement, (196, 198, 196), 0.5),
    ("Vitrified clay", vitrified_clay, (140, 76, 48), 0.3),
    ("Zinc", zinc, (148, 156, 162), 0.6),
    ("Structural steel", structural_steel, (88, 92, 98), 0.6),
    ("Galvanised steel", galvanised_steel, (176, 182, 186), 0.4),
    ("Sanitary ceramic", None, (246, 247, 247), None),
    ("White lacquer", None, (250, 249, 245), None),
)


# ---- Output -----------------------------------------------------------------

def _png(path, shade, base):
    """Write ``base`` brightened by ``shade`` as a palette PNG."""
    step = np.clip(np.rint(shade), -128, 127).astype(int) + 128
    ramp = np.arange(256)[:, None] - 128
    # Dark colours change less than light ones, so the hue stays.
    palette = np.clip(np.rint(np.array(base) + ramp * np.array(base)
                              / max(base)), 0, 255).astype(np.uint8)
    rows = np.zeros((PX, PX + 1), np.uint8)     # first byte: no row filter
    rows[:, 1:] = step

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", PX, PX, 8, 3, 0, 0, 0))
        + chunk(b"PLTE", palette.tobytes())
        + chunk(b"IDAT", zlib.compress(rows.tobytes(), 9))
        + chunk(b"IEND", b""))


def main() -> None:
    folder = TEX / "library" / CATEGORY
    folder.mkdir(parents=True, exist_ok=True)
    items = []
    for number, (name, recipe, base, size) in enumerate(TEXTURES):
        if recipe is None:
            items.append({"name": name,
                          "color": [round(v / 255, 4) for v in base]})
            continue
        rel = f"{CATEGORY}/{recipe.__name__}.png"
        # A seed of its own: changing one recipe leaves the others alone.
        _png(TEX / "library" / rel,
             recipe(np.random.default_rng([20270101, number])), base)
        items.append({"file": rel, "name": name, "sw": size, "sh": size})
        print("wrote", rel)
    path = TEX / "library.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    entry = {"id": CATEGORY, "items": items}
    ids = [c["id"] for c in manifest["categories"]]
    if CATEGORY in ids:
        manifest["categories"][ids.index(CATEGORY)] = entry
    else:
        manifest["categories"].append(entry)
    path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8", newline="\n")
    print("manifest ok:", len(items), "building materials")


if __name__ == "__main__":
    main()
