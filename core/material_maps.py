# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The maps of a material: pictures that say, pixel by pixel, what
a slider of «Material for the render» says for the whole surface.

``Material.maps`` is a closed dict, with only the maps a material has::

    {"normal":    {"texture": {"path": …}, "flip": True},
     "roughness": {"texture": {"path": …}, "channel": "g"},
     "metallic":  {"texture": {"path": …}, "channel": "b"},
     "opacity":   {"texture": {"path": …, "base": …}}}

Each picture hangs from a ``"texture"`` entry on purpose: the ``.igz`` and
``.igmat`` writers embed whatever hangs from that key, so the maps travel
inside the file like any texture. They are laid as the colour picture is —
same tile, same turn, same place on each face.

- ``normal`` is the relief. ``flip`` says its green runs the DirectX way.
- ``roughness`` and ``metallic`` are grey pictures; ``channel`` picks one
  from a packed picture (occlusion, roughness and metallic in R, G and B).
- ``opacity`` cuts the shape out (a leaf, a fence). It is BAKED into the
  colour picture's transparency, which the viewport, the shadows, the
  render and every export already cut by; ``base`` remembers the colour
  picture as it was, so removing the map brings it back. White stays and
  black goes; ``flip`` says this picture has it the other way round.

A plain colour has no place to lay them, so with its first map it wears a
small picture of that one colour (:func:`plain_picture`): the viewport and
every export then treat it as any textured material, and its tile says how
large the maps are. Without maps it is a colour again.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

KINDS = ("normal", "roughness", "metallic", "opacity")
_CHANNELS = "rgb"

#: What the last word of a file's name says the picture is. ``orm`` is the
#: packed one; ``color``, ``ao`` and ``height`` are recognised to be left
#: alone (the colour is the material's own picture).
_WORDS = (
    ("normal", r"normal(?:_?map)?|norm|nrm|nor|nml"),
    ("orm", r"orm|arm|(?:ambient_?)?occlusion_?roughness_?metal(?:lic|ness)?"),
    ("roughness", r"roughness|rough|rgh"),
    ("metallic", r"metallic|metalness|metallness|metal|mtl"),
    ("opacity", r"opacity|alpha|mask|cutout|transparency"),
    ("color", r"albedo|base_?colou?r|colou?r|diffuse|diff|col"),
    ("ao", r"ambient_?occlusion|occlusion|ao"),
    ("height", r"displacement|disp|height|bump"),
)
_WORDS = tuple((kind, re.compile(rf"(.*?)(?:^|_)(?:{words})$"))
               for kind, words in _WORDS)
#: Words after it that say nothing: the size, the format, a number.
_NOISE = re.compile(r"_(?:\d+k?|\d+x\d+|png|jpe?g|tiff?|webp)$")
_WAY = re.compile(r"_?(gl|opengl|dx|directx)$")


def recognise(path) -> tuple:
    """``(kind, flip, stem)`` of the picture at ``path`` by its file name:
    what it is (``None`` when the name does not say), whether a normal map
    runs the DirectX way, and the name without that word — the same for
    every picture of one set."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", Path(path).stem)
    name = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    while True:
        short = _NOISE.sub("", name)
        if short == name:
            break
        name = short
    way = _WAY.search(name)
    if way:
        kind, _flip, stem = _by_word(name[:way.start()])
        if kind == "normal":
            return kind, way.group(1) in ("dx", "directx"), stem
    return _by_word(name)


def _by_word(name: str) -> tuple:
    for kind, words in _WORDS:
        hit = words.match(name)
        if hit:
            return kind, False, hit.group(1)
    return None, False, name


def siblings(path) -> list:
    """The pictures of the same set as ``path``, in its folder: the ones
    whose names differ only in the word that says what each is."""
    path = Path(path)
    kind, _flip, stem = recognise(path)
    if kind is None or not stem:
        return [path]
    try:
        found = [p for p in sorted(path.parent.iterdir())
                 if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp",
                                         ".tif", ".tiff", ".webp", ".tga")]
    except OSError:
        return [path]
    out = [path]
    for p in found:
        other, _f, its = recognise(p)
        if p != path and other is not None and its == stem:
            out.append(p)
    return out


def entry(kind: str, path, *, flip: bool = False,
          channel: Optional[str] = None) -> dict:
    """One map's entry for :attr:`core.materials.Material.maps`."""
    out: dict = {"texture": {"path": str(path)}}
    if kind in ("normal", "opacity") and flip:
        out["flip"] = True
    if kind in ("roughness", "metallic") and channel:
        out["channel"] = channel
    return out


def from_files(paths) -> dict:
    """The maps in ``paths``, told by their names. A picture of its own wins
    over the same channel of a packed one; of two normal maps (some sets
    bring both ways), the OpenGL one."""
    out: dict = {}
    packed = None
    for path in paths:
        kind, flip, _stem = recognise(path)
        if kind == "orm":
            packed = packed or path
        elif kind in KINDS:
            if kind not in out or (out[kind].get("flip") and not flip):
                out[kind] = entry(kind, path, flip=flip)
    if packed is not None:
        out.setdefault("roughness", entry("roughness", packed, channel="g"))
        out.setdefault("metallic", entry("metallic", packed, channel="b"))
    return {k: out[k] for k in KINDS if k in out}


def clean(maps) -> Optional[dict]:
    """The maps worth keeping: known ones that still have their picture
    (a file may have lost it); ``None`` when nothing is left."""
    if not isinstance(maps, dict):
        return None
    out: dict = {}
    for kind in KINDS:
        raw = maps.get(kind)
        tex = raw.get("texture") if isinstance(raw, dict) else None
        path = tex.get("path") if isinstance(tex, dict) else None
        if not isinstance(path, str) or not path:
            continue
        channel = raw.get("channel")
        item = entry(kind, path, flip=raw.get("flip") is True,
                     channel=channel if channel in tuple(_CHANNELS) else None)
        if kind == "opacity" and isinstance(tex.get("base"), str):
            item["texture"]["base"] = tex["base"]
        out[kind] = item
    return out or None


def path_of(maps, kind: str) -> Optional[str]:
    """The picture of the map ``kind``, or ``None``."""
    return (((maps or {}).get(kind) or {}).get("texture") or {}).get("path")


# ---- pixels -----------------------------------------------------------------------

def _pixels(path, size=None):
    """The picture at ``path`` as H×W×4 bytes, scaled to ``size`` (a QSize)
    when given; ``None`` when it cannot be read."""
    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    img = QImage(str(path)) if path else QImage()
    if img.isNull():
        return None
    if size is not None and img.size() != size:
        img = img.scaled(size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    img = img.convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(img.constBits(), dtype=np.uint8)
    raw = raw.reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4]
    return raw.reshape(img.height(), img.width(), 4).copy()


def _png(px) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    h, w, n = px.shape
    img = QImage(px.tobytes(), w, h, w * n,
                 QImage.Format_RGBA8888 if n == 4 else QImage.Format_RGB888)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _stamp(path):
    try:
        st = Path(path).stat()
    except (OSError, TypeError):
        return None
    return str(path), st.st_mtime_ns, st.st_size


#: What was worked out for the last exports, by the files it came from:
#: rendering again does not encode the same 4K pictures again. Held up to
#: _MADE_BYTES of pictures (a 4K map is 20-50 MB encoded: 32 of them held
#: a gigabyte for as long as the app ran), the least recently used first
#: to go, and at most _MADE_COUNT answers.
_made: dict = {}
_MADE_BYTES = 256 * 1024 * 1024
_MADE_COUNT = 64


def _weight(value) -> int:
    return len(value) if isinstance(value, (bytes, bytearray)) else 0


def _once(key, make):
    if key in _made:
        _made[key] = _made.pop(key)           # the most recent goes last
        return _made[key]
    value = make()
    weight = _weight(value)
    if weight > _MADE_BYTES:
        return value                          # too big to keep at all
    held = sum(_weight(v) for v in _made.values())
    while _made and (held + weight > _MADE_BYTES or len(_made) >= _MADE_COUNT):
        held -= _weight(_made.pop(next(iter(_made))))
    _made[key] = value
    return value


def _grey(px, item):
    channel = item.get("channel")
    return px[..., _CHANNELS.index(channel) if channel else 0]


def thumbnail(item, side: int, negative: bool = False):
    """The map ``item`` as a small QImage, ``side`` across: the channel it
    uses of a packed picture, in grey; an inverted opacity, as it is used
    (white stays). ``None`` when it cannot be read."""
    import numpy as np
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImage, QImageReader
    path = ((item or {}).get("texture") or {}).get("path")
    if not path:
        return None
    reader = QImageReader(str(path))
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > side * 2:
        # A 4K picture is read small from the start.
        reader.setScaledSize(size.scaled(QSize(side * 2, side * 2),
                                         Qt.KeepAspectRatioByExpanding))
    img = reader.read()
    if img.isNull():
        return None
    img = img.scaled(side, side, Qt.KeepAspectRatioByExpanding,
                     Qt.SmoothTransformation)
    img = img.copy((img.width() - side) // 2, (img.height() - side) // 2,
                   side, side)
    if negative:
        img.invertPixels()
    if not item.get("channel"):
        return img
    img = img.convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(
        side, img.bytesPerLine())[:, :side * 4].reshape(side, side, 4)
    grey = np.ascontiguousarray(_grey(raw, item))
    return QImage(grey.tobytes(), side, side, side,
                  QImage.Format_Grayscale8).copy()


#: The side of a plain colour's picture, in pixels.
_PLAIN = 8


def plain_picture(rgb) -> Optional[str]:
    """The picture of the plain colour ``rgb`` (0–1) for a material with
    maps, in the texture cache."""
    import numpy as np
    from core.texture import cache_image
    px = np.empty((_PLAIN, _PLAIN, 3), dtype=np.uint8)
    px[:] = [round(min(1.0, max(0.0, float(c))) * 255) for c in rgb[:3]]
    try:
        return str(cache_image(_png(px), "plain.png", "plain"))
    except OSError:
        return None


def plain_color(path) -> Optional[tuple]:
    """The colour (RGB 0–1) of a :func:`plain_picture`, tinted or not;
    ``None`` for any other picture."""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImageReader
    if not path or QImageReader(str(path)).size() != QSize(_PLAIN, _PLAIN):
        return None
    px = _pixels(path)
    if px is None or (px != px[0, 0]).any() or px[0, 0, 3] != 255:
        return None
    return tuple(int(c) / 255.0 for c in px[0, 0, :3])


def brightened(path) -> str:
    """The cut-out plain picture at ``path`` as the exports need it. They
    write a plain colour's numbers as they are, and whoever opens the file
    darkens a picture's (sRGB): this one comes out as the plain colour."""
    def make():
        import numpy as np
        from core.texture import cache_image
        px = _pixels(path)
        if px is None:
            return str(path)
        c = px[..., :3] / 255.0
        c = np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)
        px[..., :3] = np.rint(c * 255)
        try:
            return str(cache_image(_png(px), "plain.png", "plain"))
        except OSError:
            return str(path)
    return _once(("brightened", _stamp(path)), make)


def recoloured(maps, rgb) -> tuple:
    """A plain colour with ``maps`` in another colour: the picture it wears
    and its maps, cut out again if they do that."""
    from copy import deepcopy
    picture, maps = plain_picture(rgb), deepcopy(maps)
    item = (maps or {}).get("opacity")
    if picture and item:
        item["texture"]["base"] = picture
        picture = cut_out(picture, item["texture"]["path"],
                          flip=bool(item.get("flip")))
    return picture, maps


def metallic_roughness(maps) -> Optional[bytes]:
    """The roughness and metallic maps as ONE picture, roughness in green
    and metallic in blue, as glTF wants them (PNG bytes). A map the material
    lacks is white there, so its factor decides. ``None`` without either."""
    from PySide6.QtCore import QSize
    items = {k: (maps or {}).get(k) for k in ("roughness", "metallic")}
    paths = {k: path_of(maps, k) for k in items}
    if not any(paths.values()):
        return None

    def make():
        import numpy as np
        px = {k: _pixels(p) for k, p in paths.items() if p}
        px = {k: v for k, v in px.items() if v is not None}
        if not px:
            return None
        h, w = max((v.shape[:2] for v in px.values()),
                   key=lambda s: s[0] * s[1])
        out = np.full((h, w, 3), 255, dtype=np.uint8)
        for k, v in px.items():
            if v.shape[:2] != (h, w):
                v = _pixels(paths[k], QSize(w, h))
            out[..., 1 if k == "roughness" else 2] = _grey(v, items[k])
        return _png(out)
    return _once(("mr", *((_stamp(paths[k]), (items[k] or {}).get("channel"))
                          for k in paths)), make)


def normal_map(maps) -> Optional[bytes]:
    """The normal map with its green running the OpenGL way, as every format
    wants it (PNG bytes), or ``None``."""
    path = path_of(maps, "normal")
    if not path:
        return None
    flip = bool(maps["normal"].get("flip"))

    def make():
        px = _pixels(path)
        if px is None:
            return None
        if flip:
            px[..., 1] = 255 - px[..., 1]
        return _png(px[..., :3].copy())
    return _once(("normal", _stamp(path), flip), make)


def cut_out(base, mask, flip: bool = False) -> Optional[str]:
    """The colour picture ``base`` with the opacity map ``mask`` as its
    transparency: the path of the result in the texture cache, or ``None``
    when either cannot be read. White stays, black goes (with ``flip``, the
    other way round); a mask that says it with its own transparency instead
    works too."""
    import numpy as np
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImageReader
    from core.texture import cache_image
    if plain_color(base) is not None:          # as fine as the mask, then
        px = _pixels(base, QImageReader(str(mask)).size())
    else:
        px = _pixels(base)
    if px is None:
        return None
    m = _pixels(mask, QSize(px.shape[1], px.shape[0]))
    if m is None:
        return None
    own = m[..., 3]
    grey = own if int(own.min()) < 250 else np.rint(
        m[..., :3] @ np.array((0.299, 0.587, 0.114))).astype(np.uint8)
    if flip:
        grey = 255 - grey
    px[..., 3] = np.minimum(px[..., 3], grey)
    try:
        return str(cache_image(_png(px), Path(base).stem + ".png", "cutout"))
    except OSError:
        return None
