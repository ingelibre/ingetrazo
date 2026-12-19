# SPDX-License-Identifier: GPL-3.0-or-later
"""Retouches that need to know how far each pixel is (the render's depth, in metres), applied to a
finished picture without rendering again: fog, depth of field and a new sky.

Pure NumPy, like :mod:`render_studio.post`. ``rgb`` is H×W×3 uint8 or float in 0..1; ``depth`` is
H×W float metres along the view axis, with a huge value (≥ :data:`SKY`) where nothing was hit.
PROTOTYPE: not wired to the preview window yet.
"""
from __future__ import annotations

import numpy as np

#: Blender writes ~1e10 where the ray hit nothing (the sky).
SKY = 1.0e8

#: The widest blur, at strength 1, as a share of the picture's width (a radius in pixels): 0.8 % is a shallow depth of field, not a smear.
SHARE = 0.008


def _float(rgb):
    return rgb.astype(np.float32) / 255.0 if rgb.dtype == np.uint8 else rgb.astype(np.float32)


def _back(x, like):
    x = np.clip(x, 0.0, 1.0)
    return (x * 255.0 + 0.5).astype(np.uint8) if like.dtype == np.uint8 else x


def sky_mask(depth, alpha=None, soften=1):
    """1 where the picture shows the sky, 0 elsewhere; the edge is softened by ``soften`` pixels."""
    m = (depth >= SKY).astype(np.float32)
    if alpha is not None:
        m = np.maximum(m, 1.0 - alpha.astype(np.float32))
    return _box(m, soften) if soften else m


def _box(a, r):
    """Box blur of radius ``r`` (2-D or H×W×C) by running sums: cost independent of ``r``. Sums in float32 along a short axis (error far
    under one grey level), in float64 along a long one."""
    r = int(r)
    if r <= 0:
        return a
    for axis in (0, 1):
        n = a.shape[axis]
        pad = [(0, 0)] * a.ndim
        pad[axis] = (r + 1, r)
        c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float32 if n <= 1200 else np.float64)
        hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
        lo = np.take(c, np.arange(0, n), axis=axis)
        a = ((hi - lo) * np.float32(1.0 / (2 * r + 1))).astype(np.float32, copy=False)
    return a


def _lerp_axis(a, n, axis):
    """``a`` stretched to ``n`` samples along ``axis`` (linear)."""
    m = a.shape[axis]
    pos = (np.arange(n, dtype=np.float32) + 0.5) * (m / n) - 0.5
    i0 = np.clip(np.floor(pos).astype(np.intp), 0, m - 1)
    i1 = np.clip(i0 + 1, 0, m - 1)
    shape = [1] * a.ndim
    shape[axis] = n
    f = np.clip(pos - i0, 0.0, 1.0).astype(np.float32).reshape(shape)
    return np.take(a, i0, axis=axis) * (1.0 - f) + np.take(a, i1, axis=axis) * f


def _blurred(x, q):
    """``x`` (H×W×3 floats) blurred by two box passes of radius ``q``. A wide blur is done on a smaller copy (every ~``q / 2.5`` pixels) and
    stretched back: it is as soft as it should be, and several times quicker on a big picture."""
    k = int(q / 2.5)
    h, w = x.shape[:2]
    if k < 2 or h < 2 * k or w < 2 * k:
        return _box(_box(x, q), q)
    h2, w2 = (h // k) * k, (w // k) * k
    s = x[:h2, :w2].reshape(h2 // k, k, w2 // k, k, -1).mean((1, 3), dtype=np.float32)
    qq = max(1, int(round(q / k)))
    s = _box(_box(s, qq), qq)
    return _lerp_axis(_lerp_axis(s, h, 0), w, 1)


def glass_mask(depth, solid, tol=0.02):
    """True where something see-through (glass, water) is in front of what ``depth`` measures.
    ``depth`` is the render's own depth, which looks through glass; ``solid`` is the depth of a quick
    second render with every see-through material made opaque, so it stops at the glass."""
    if solid is None:
        return np.zeros(depth.shape, bool)
    seen = np.minimum(depth, 1e6)
    return solid < seen * (1.0 - tol) - 1e-3


def fog(rgb, depth, color=(0.80, 0.85, 0.92), start=20.0, thickness=150.0, amount=0.6, sky_fogged=False, solid=None):
    """Veil what is far with ``color``: nothing before ``start`` metres, ``amount`` of the fog from
    ``start + thickness`` on (smoothstep between). The sky stays as it is unless ``sky_fogged``.
    With ``solid`` (see :func:`glass_mask`) a pane of glass is fogged by its own distance."""
    x = _float(rgb)
    g = glass_mask(depth, solid)
    depth = np.where(g, solid, depth) if g.any() else depth
    t = np.clip((np.minimum(depth, 1e6) - start) / max(thickness, 1e-3), 0.0, 1.0)
    t = t * t * (3 - 2 * t) * float(amount)
    if not sky_fogged:
        t = np.where(depth >= SKY, 0.0, t)
    c = np.asarray(color, np.float32)
    return _back(x * (1 - t[..., None]) + c * t[..., None], rgb)


def coc_px(depth, focus, strength, width, zone=0.0):
    """Circle-of-confusion radius in pixels: grows with the distance in front of or behind ``focus``
    (as a share of it), up to ``strength`` × :data:`SHARE` of the picture's width. Sky counts as very far.
    ``zone`` (0..1) is the share of the focus distance, either side of it, that stays sharp."""
    d = np.minimum(depth, focus * 50.0)
    k = np.abs(d - focus) / max(focus, 1e-3) - float(zone)
    return np.clip(k, 0.0, 1.0) * float(strength) * SHARE * width


def depth_of_field(rgb, depth, focus, strength=1.0, levels=6, solid=None, glass_opacity=0.3, zone=0.0):
    """Blur by distance from the in-focus plane ``focus`` (metres). ``strength`` 0..2. Each pixel takes
    the blur of its own circle of confusion, from ``levels`` precomputed ones (blended between the two
    nearest), so what is in focus stays sharp and the foreground never smears onto its own edge.
    Through a pane of glass (``solid``, see :func:`glass_mask`) the blur is that of the pane for its
    share ``glass_opacity`` of what is seen and that of what is behind it for the rest."""
    x = _float(rgb)
    r = coc_px(depth, focus, strength, x.shape[1], zone)
    g = glass_mask(depth, solid)
    if g.any():
        a = float(glass_opacity)
        r = np.where(g, a * coc_px(solid, focus, strength, x.shape[1], zone) + (1.0 - a) * r, r)
    top = float(r.max())
    if top < 0.5:
        return rgb
    radii = np.linspace(0.0, top, levels)
    pos = np.clip(r / top * (levels - 1), 0, levels - 1)
    out = np.zeros_like(x)
    for i in range(levels):                               # one blurred level at a time: memory stays small
        w = np.clip(1.0 - np.abs(pos - i), 0.0, 1.0)
        if not w.any():
            continue
        q = int(round(radii[i] / 2))
        lvl = x if q < 1 else _blurred(x, q)
        out += lvl * w[..., None]
    return _back(out, rgb)


def _row_sky(x, sky, known):
    """The colour the old sky had on each row, from the sky pixels that have no glass in front
    (rows with none take it from the nearest ones)."""
    h = x.shape[0]
    n = known.sum(1)
    rows = np.where(n > 0)[0]
    if rows.size == 0:
        return None
    mean = (x * known[..., None]).sum(1)[rows] / n[rows, None]
    return np.stack([np.interp(np.arange(h), rows, mean[:, c]) for c in range(3)], 1).astype(np.float32)


def new_sky(rgb, depth, sky_rgb, alpha=None, keep_light=0.0, solid=None):
    """Put ``sky_rgb`` (a picture of the same size) where the sky is. The scene keeps the light it was
    rendered with: a very different sky will look pasted on, a similar one will not.
    Glass in front of the sky (``solid``, see :func:`glass_mask`) is not wiped out: its pixels keep
    their tint and take the new sky's light, in proportion to how the sky changed on that row."""
    x, s = _float(rgb), _float(sky_rgb)
    g = glass_mask(depth, solid) & (depth >= SKY)
    m = sky_mask(depth, alpha)
    out = x * (1 - m[..., None]) + s * m[..., None]
    if g.any():
        old = _row_sky(x, depth, ((depth >= SKY) & ~g).astype(np.float32))
        new = _row_sky(s, depth, ((depth >= SKY) & ~g).astype(np.float32))
        ratio = (np.clip(new / np.maximum(old, 1e-3), 0.0, 4.0)[:, None, :]
                 if old is not None and new is not None else 1.0)
        out = np.where(g[..., None], x * ratio, out)
    return _back(out, rgb)


def pick(depth, x, y):
    """The distance (metres) at pixel ``(x, y)``, the median of its neighbourhood; the focus when the
    user clicks the picture. ``None`` on the sky."""
    h, w = depth.shape
    x, y = int(min(max(x, 0), w - 1)), int(min(max(y, 0), h - 1))
    v = float(np.median(depth[max(0, y - 2):y + 3, max(0, x - 2):x + 3]))
    return None if v >= SKY else v


def shrink(rgb, depth, max_width=1200):
    """A smaller copy of the picture and its depth for the live sliders: whole-number steps, the
    picture averaged and the depth taken as it is (an average of two distances is a distance
    nobody sees). Returns ``(rgb, depth, factor)``; the settings are shares of the width, so what
    the sliders show here is what the full size gets."""
    k = max(1, int(np.ceil(rgb.shape[1] / float(max_width))))
    if k == 1:
        return rgb, depth, 1
    h, w = (rgb.shape[0] // k) * k, (rgb.shape[1] // k) * k
    x = _float(rgb)[:h, :w].reshape(h // k, k, w // k, k, -1).mean((1, 3))
    return _back(x, rgb), depth[:h:k, :w:k], k


# ---- what the final picture's window does with them ------------------------------------------------------------------------

#: The sliders of the window: key, label, minimum, maximum, how the value reads, what it does.
CONTROLS = (
    ("fog", "Fog", 0.0, 1.0, "{:.2f}", "Veils what is far with the colour of the sky's light: the farther, the more"),
    ("dof", "Depth of field", 0.0, 2.0, "{:.2f}", "How blurred what is out of focus gets: 0 is none (click “Focus” and then the "
                                                  "picture to choose what stays sharp)"),
    ("zone", "Sharp zone", 0.0, 1.0, "{:.2f}", "How far in front of and behind the focus it stays sharp, as a share of its distance"),
)
NEUTRAL = {"fog": 0.0, "dof": 0.0, "zone": 0.0}


def depth_file(png):
    """Where the final picture ``png`` has its distances (``studio_scene.depth_file`` writes them)."""
    import os
    return os.path.splitext(str(png))[0] + ".depth.npz"


def load(png, shape):
    """``(depth, solid)`` of the picture ``png`` if its file is there and fits ``shape`` (H, W); else ``None``. ``solid`` is ``None``
    with no glass in the picture."""
    import os
    path = depth_file(png)
    if not os.path.isfile(path):
        return None
    try:
        with np.load(path) as z:
            depth = z["depth"]
            solid = z["solid"] if "solid" in z.files else None
    except (OSError, ValueError, KeyError):
        return None
    if depth.shape != tuple(shape[:2]) or (solid is not None and solid.shape != depth.shape):
        return None
    return depth, solid


def is_neutral(values, sky=None):
    return sky is None and all(abs(float(values.get(k, 0.0))) < 1e-6 for k in ("fog", "dof"))     # (the sharp zone alone changes nothing)


def default_focus(depth):
    """The distance at the middle of the picture (the median of what is there), or of everything seen when that is sky."""
    h, w = depth.shape
    mid = depth[h // 3:2 * h // 3, w // 3:2 * w // 3]
    near = mid[mid < SKY]
    if near.size == 0:
        near = depth[depth < SKY]
    return float(np.median(near)) if near.size else 10.0


def scale_of_fog(depth, solid=None):
    """Where a scene's fog starts and how thick it is, from the distances it has (so it works for a room and for a landscape):
    from the fifth of what is seen to its far end."""
    seen = depth[depth < SKY]
    if seen.size == 0:
        return 1.0, 1.0
    lo, hi = np.percentile(seen[::max(1, seen.size // 100000)], [15, 97])
    return float(lo), float(max(hi - lo, 0.5))


def retouch(rgb, depth, solid, values, focus=None, sky_rgb=None, alpha=None):
    """The picture with the sky, the fog and the depth of field of ``values`` (``CONTROLS`` keys; ``focus`` in metres, ``sky_rgb`` a
    picture of the same size). In that order: the sky is the farthest thing, the blur the last."""
    out = rgb
    if sky_rgb is not None:
        out = new_sky(out, depth, sky_rgb, alpha=alpha, solid=solid)
    fogv = float(values.get("fog", 0.0))
    if fogv > 0.0:
        start, thick = scale_of_fog(depth)
        out = fog(out, depth, start=start, thickness=thick, amount=fogv, solid=solid)
    dof = float(values.get("dof", 0.0))
    if dof > 0.0:
        out = depth_of_field(out, depth, focus if focus else default_focus(depth), dof, solid=solid, zone=float(values.get("zone", 0.0)))
    return out


def layers_file(png):
    """The PSD of the layers a render made beside its picture ``png``: ``<name>.psd``."""
    import os
    return os.path.splitext(str(png))[0] + ".psd"


def copy_layers(src, dest) -> bool:
    """When the picture ``src`` has its layers (PSD) beside it, the same beside ``dest``, named as ``dest`` is. Never raises."""
    import os
    import shutil
    try:
        mine = layers_file(src)
        if os.path.isfile(mine):
            shutil.copyfile(mine, layers_file(dest))
            return True
    except OSError:
        pass
    return False


def load_all(png, shape):
    """What the render kept beside ``png`` as a dict (``depth``, ``solid`` or ``None``, ``ids`` or ``None`` and ``names``); ``None`` when
    there is no file or it does not fit ``shape`` (H, W)."""
    import os
    path = depth_file(png)
    if not os.path.isfile(path):
        return None
    try:
        with np.load(path) as z:
            got = {k: z[k] for k in z.files}
    except (OSError, ValueError, KeyError):
        return None
    shape = tuple(shape[:2])
    depth = got.get("depth")
    depth = depth if depth is not None and depth.shape == shape else None
    ids = got.get("ids")
    ids = ids if ids is not None and ids.shape == shape else None
    light = got.get("light")
    light = light if light is not None and light.ndim == 3 and light.shape[2] == 3 else None
    if depth is None and ids is None and light is None:
        return None
    solid = got.get("solid")
    return {"depth": depth, "solid": solid if depth is not None and solid is not None and solid.shape == shape else None,
            "ids": ids, "light": light,
            "names": [str(n) for n in got["names"]] if "names" in got else []}
