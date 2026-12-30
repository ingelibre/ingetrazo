# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender (issue #181): everything but the dialog.

IngeTrazo does not render photorealistic images itself; the user's own
Blender does, in the background (``blender -b``), with Cycles or EEVEE.
This module finds that Blender, writes the job (the model as GLB, the
current camera, the sun of the Shadows panel, engine and quality), builds
the command and the environment to run it in, and reads its progress. The
dialog is ``plugins/render_blender.py``; the Blender side is
``resources/blender/render_scene.py``.

Where Blender can be reached:

- **Windows, macOS, AppImage, .tar.gz**: directly. The packaged builds
  (PyInstaller) set ``LD_LIBRARY_PATH`` to their own libraries; Blender must
  not inherit it (:func:`clean_env`).
- **Flatpak**: the sandbox cannot see the host's programs. With the user's
  permission (``flatpak override --user --talk-name=org.freedesktop.Flatpak
  com.ingetrazo.IngeTrazo``) Blender runs through ``flatpak-spawn --host``,
  a system install or Blender's own Flatpak alike. The permission is NOT in
  the manifest: it lets the app run host commands, so it stays opt-in.
- **Snap**: strict confinement cannot run host programs at all.
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

#: QSettings key for a Blender the user picked by hand.
SETTINGS_KEY = "render/blender_path"

BLENDER_FLATPAK_ID = "org.blender.Blender"
ENGINES = ("eevee", "cycles")
#: Samples per quality, per engine: (draft, medium, high).
SAMPLES = {"eevee": (16, 64, 128), "cycles": (32, 128, 512)}

#: The pictures that can come with the image, to retouch it with
#: (``resources/blender/render_passes.py``); none unless asked for.
PASSES = ("material_id", "object_id", "cryptomatte", "mask",
          "depth", "ao", "normal",
          "reflection", "shadow", "diffuse", "direct", "indirect")
#: EEVEE does not tell the light that comes straight from the lamps and the
#: sky from the light that bounced.
CYCLES_PASSES = ("direct", "indirect")


def clean_passes(wanted, engine: str = "cycles") -> list:
    """The known ones of ``wanted`` that ``engine`` can make, in order."""
    return [k for k in PASSES if k in wanted
            and (engine == "cycles" or k not in CYCLES_PASSES)]


def pass_path(work: Path, key: str) -> Path:
    """The picture of a pass. Cryptomatte's only shows what is in the EXR."""
    name = ("cryptomatte-preview" if key == "cryptomatte"
            else key.replace("_", "-"))
    return work / f"render-{name}.png"


def passes_exr(work: Path) -> Path:
    """Cryptomatte and the light passes in their exact numbers."""
    return work / "render-passes.exr"


def in_flatpak() -> bool:
    return Path("/.flatpak-info").exists()


def in_snap() -> bool:
    return bool(os.environ.get("SNAP"))


def render_script() -> Path:
    from core.paths import app_root
    return app_root() / "resources" / "blender" / "render_scene.py"


@dataclass
class BlenderFound:
    """How to start Blender: ``command`` is the argv prefix (the program,
    or ``flatpak-spawn --host …``); ``where`` is what the dialog shows."""
    command: list
    where: str


# ---- Finding Blender ----------------------------------------------------------

def _platform_candidates() -> list:
    """Usual install locations, newest version first."""
    out: list = []
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in
                 ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        for root in filter(None, roots):
            out += sorted(glob.glob(os.path.join(
                root, "Blender Foundation", "Blender*", "blender.exe")),
                reverse=True)
            out.append(os.path.join(root, "Steam", "steamapps", "common",
                                    "Blender", "blender.exe"))
    elif sys.platform == "darwin":
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            out += sorted(glob.glob(os.path.join(
                base, "Blender*.app", "Contents", "MacOS", "Blender")),
                reverse=True)
    else:
        out += ["/usr/bin/blender", "/usr/local/bin/blender",
                "/snap/bin/blender", os.path.expanduser("~/.local/bin/blender")]
        out += sorted(glob.glob("/opt/blender*/blender"), reverse=True)
    return out


def _host(args: list, timeout: float = 10.0) -> Optional[str]:
    """Run ``args`` on the Flatpak host; stdout, or None if not allowed."""
    try:
        r = subprocess.run(["flatpak-spawn", "--host", *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def app_bundle_executable(path: str) -> str:
    """A macOS ``Blender.app`` chosen in the picker is a folder: the
    program is ``Contents/MacOS/Blender`` inside it. Anywhere it lives
    (Blender Launcher keeps one per version under ~/Documents, #328);
    any other path comes back unchanged."""
    p = Path(path)
    if p.suffix.lower() == ".app" and p.is_dir():
        for name in ("Blender", "blender"):
            exe = p / "Contents" / "MacOS" / name
            if exe.is_file():
                return str(exe)
    return path


def find_blender(saved: str | None = None) -> Optional[BlenderFound]:
    """The Blender to render with, or None. A path the user chose wins."""
    if in_flatpak():
        if saved:
            return BlenderFound(["flatpak-spawn", "--host", saved], saved)
        path = (_host(["sh", "-c", "command -v blender"]) or "").strip()
        if path:
            return BlenderFound(["flatpak-spawn", "--host", path], path)
        if _host(["flatpak", "info", BLENDER_FLATPAK_ID]) is not None:
            return BlenderFound(
                ["flatpak-spawn", "--host", "flatpak", "run",
                 "--filesystem=home", BLENDER_FLATPAK_ID],
                f"Flatpak {BLENDER_FLATPAK_ID}")
        return None
    if saved:
        saved = app_bundle_executable(saved)
    if saved and Path(saved).is_file():
        return BlenderFound([saved], saved)
    which = shutil.which("blender")
    if which:
        return BlenderFound([which], which)
    for cand in _platform_candidates():
        if Path(cand).is_file():
            return BlenderFound([cand], cand)
    # Blender installed from Flathub, on a system where IngeTrazo itself is
    # not a Flatpak (the AppImage, the tarball): `flatpak run` it.
    flatpak = shutil.which("flatpak")
    if flatpak and sys.platform.startswith("linux"):
        try:
            r = subprocess.run([flatpak, "info", BLENDER_FLATPAK_ID],
                               capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            r = None
        if r is not None and r.returncode == 0:
            return BlenderFound([flatpak, "run", "--filesystem=home",
                                 BLENDER_FLATPAK_ID],
                                f"Flatpak {BLENDER_FLATPAK_ID}")
    return None


# ---- How to install it, for the package the user has ---------------------------

DOWNLOAD_URL = "https://www.blender.org/download/"
FLATPAK_PERMISSION = ("flatpak override --user "
                      "--talk-name=org.freedesktop.Flatpak "
                      "com.ingetrazo.IngeTrazo")


def package_kind() -> str:
    """Which IngeTrazo this is: snap, flatpak, windows, macos, or linux
    (AppImage, tarball or source — all can run a system Blender)."""
    if in_snap():
        return "snap"
    if in_flatpak():
        return "flatpak"
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def install_steps(kind: str | None = None,
                  host_allowed: bool | None = None) -> list:
    """What to do when no Blender is found, for this package: a list of
    ``(English text, command or None)``, commands ready to copy."""
    kind = kind or package_kind()
    if kind == "windows":
        return [("Download Blender from blender.org and install it, or run "
                 "in a terminal:", "winget install --id BlenderFoundation.Blender -e")]
    if kind == "macos":
        return [("Download Blender from blender.org, open the .dmg and drag "
                 "Blender to Applications.", None)]
    if kind == "flatpak":
        if host_allowed is None:
            host_allowed = flatpak_host_allowed()
        steps = [("Install Blender from Flathub (skip it if you already have "
                  "Blender):", f"flatpak install flathub {BLENDER_FLATPAK_ID}")]
        if not host_allowed:
            steps.append(("Let IngeTrazo start it (the Flatpak cannot see "
                          "other programs on its own), once:",
                          FLATPAK_PERMISSION))
        return steps
    if kind == "snap":
        return [("The Snap package cannot start other programs. To render "
                 "with Blender, use IngeTrazo's AppImage or Flatpak.", None)]
    return [("Install Blender, for example with Snap (current version):",
             "sudo snap install blender --classic"),
            ("or with Flatpak:", f"flatpak install flathub {BLENDER_FLATPAK_ID}")]


def flatpak_host_allowed() -> bool:
    """Whether this Flatpak may run host commands (the opt-in permission)."""
    return _host(["true"], timeout=5.0) is not None


# ---- The environment Blender runs in ----------------------------------------

#: Variables a frozen IngeTrazo sets for ITSELF that would break Blender.
_OURS = ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH",
         "QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM")


def clean_env(environ: dict | None = None) -> dict:
    """The environment for the Blender child: PyInstaller's
    ``LD_LIBRARY_PATH`` points at IngeTrazo's bundled libraries, and a
    Blender that inherits it loads our Qt/Python libs and dies. PyInstaller
    keeps the original in ``LD_LIBRARY_PATH_ORIG``; restore it."""
    env = dict(os.environ if environ is None else environ)
    for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        orig = env.pop(var + "_ORIG", None)
        if orig is not None:
            env[var] = orig
        elif getattr(sys, "frozen", False):
            env.pop(var, None)
    for var in _OURS:
        env.pop(var, None)
    return env


# ---- The job ------------------------------------------------------------------

def sun_toward(scene) -> Optional[tuple]:
    """Unit vector toward the sun for the date and time of the Shadows
    panel — whether or not shadows are on in the viewport: a render always
    has a sun. None at night. Same site, zone and north as the viewport."""
    import datetime as _dt
    from core import sun
    sh = getattr(scene, "shadows", None) or sun.ShadowSettings()
    datum = getattr(scene, "georef", None)
    lat = getattr(datum, "lat", None)
    lon = getattr(datum, "lon", None)
    if lat is None or lon is None:
        lat, lon = sun.DEFAULT_LAT, sun.DEFAULT_LON
    try:
        when = sh.when_utc(lon, year=_dt.date.today().year)
    except ValueError:
        return None
    d = sun.turn_sun_to_model(scene, sun.sun_direction(lat, lon, when))
    if d is None:
        return None
    return tuple(float(v) for v in d)


def camera_dict(camera) -> dict:
    """The viewport camera, in the terms the Blender script uses."""
    eye, target, up = camera.eye(), camera.target, camera.up_vector()
    half_h = camera.distance * math.tan(math.radians(camera.fov_deg) / 2.0)
    near = float(min(getattr(camera, "znear", 0.1),
                     max(camera.distance * 0.02, 1e-4)))
    far = float(getattr(camera, "zfar", 1e5))
    if not camera.perspective:
        # A parallel view shows what lies behind the eye too, as far as the
        # 3D view reaches (Camera ▸ clipping, or its own depth either way):
        # ``near`` is then negative, metres behind the eye.
        depth = _parallel_depth(camera)
        if depth is not None:
            clip_near = getattr(camera, "clip_near", None)
            clip_far = getattr(camera, "clip_far", None)
            near = -depth if clip_near is None else float(clip_near)
            far = depth if clip_far is None else float(clip_far)
            if far <= near:
                near, far = -depth, depth
    return {
        "eye": [eye.x(), eye.y(), eye.z()],
        "target": [target.x(), target.y(), target.z()],
        "up": [up.x(), up.y(), up.z()],
        "perspective": bool(camera.perspective),
        "fov_deg": float(camera.fov_deg),
        "half_height": float(half_h),
        "near": near,
        "far": far,
    }


def _parallel_depth(camera) -> Optional[float]:
    """How far in front of and behind the eye the 3D view's parallel
    projection reaches (None: a camera that does not say)."""
    fn = getattr(camera, "parallel_depth", None)
    try:
        depth = float(fn()) if callable(fn) else None
    except Exception:  # noqa: BLE001 - a stand-in camera: Blender's default
        return None
    return depth if depth is not None and math.isfinite(depth) \
        and depth > 0.0 else None


def ground_dict(scene) -> Optional[dict]:
    """A matte ground under the model to catch its shadow, as the viewport
    does: at the model's foot (or z = 0), a few times the model's size."""
    lo, hi = scene.bounds()
    if lo is None:
        return None
    size = max(hi.x() - lo.x(), hi.y() - lo.y(), 1.0)
    # Big enough that its edge sits past the horizon, not across the view.
    return {"z": min(lo.z(), 0.0) - 0.002, "size": max(size * 200.0, 4000.0),
            "color": [0.42, 0.42, 0.40]}


# ---- Ambience and lights --------------------------------------------------------

#: Day = the sun of the Shadows panel; night = no sun, a dark sky and the
#: user's lights; overcast = no sun, a bright even sky, soft shadows;
#: panorama = the 360° picture of the style lights the scene and is its sky.
AMBIENCES = ("day", "night", "overcast", "panorama")
#: Exposure per ambience: a daylit scene washes out under AgX at 0, a night
#: lit by lamps does not.
EXPOSURE = {"day": -0.6, "night": 0.0, "overcast": -0.3, "panorama": 0.0}

#: How far the panorama's light can be turned down and up (1 = as it is).
PANORAMA_LIGHT_RANGE = (0.1, 3.0)

#: The Sun lamp's strength at 100 %, per ambience. Against the physical sky
#: (resources/blender/render_scene.py, SKY_LIGHT) the day's sun lights a
#: level floor at midday about four times as much as the whole sky does, as
#: on a clear day: the sunlit side comes out neutral and only the shade
#: blue (#1698). The panorama's added sun keeps its own balance (#1814).
SUN_STRENGTH = {"day": 4.0, "panorama": 3.0}

#: Under the render's look (AgX, a daylit exposure of -0.6): the light a
#: background gives → the grey it shows as, measured in Blender 5.0. Read
#: backwards by :func:`backdrop_light`, so the style's sky shows in the
#: render in about the tones it has in the view.
_AGX_DAY = ((0.0, 0.0), (0.01, 0.02), (0.03, 0.086), (0.05, 0.137),
            (0.1, 0.235), (0.2, 0.38), (0.3, 0.482), (0.4, 0.557),
            (0.5, 0.608), (0.75, 0.694), (1.0, 0.745), (1.5, 0.808),
            (2.0, 0.847), (3.36, 0.902), (4.5, 0.929), (6.0, 0.953),
            (8.0, 0.973), (12.0, 0.996))

#: How strongly the style's sky lights the model, per unit of its linear
#: colour: a nearly white sky gives a floor about a quarter of the light
#: the day's sun gives it at midday, as the physical sky does.
STYLE_SKY_LIGHT = 0.33


def srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def backdrop_light(rgb) -> list:
    """The light per channel a Blender background needs to show as the
    screen colour ``rgb`` (0–1) under the day's look."""
    out = []
    for c in rgb[:3]:
        c = max(0.0, min(_AGX_DAY[-1][1], float(c)))
        for (e0, d0), (e1, d1) in zip(_AGX_DAY, _AGX_DAY[1:]):
            if c <= d1:
                t = (c - d0) / (d1 - d0) if d1 > d0 else 0.0
                out.append(round(e0 + t * (e1 - e0), 5))
                break
    return out


def style_sky_dict(scene) -> dict:
    """The style's sky, horizon and ground as the render's world (#1698):
    ``{"seen": [sky, horizon, ground], "light": [...], "ground": albedo}``
    — what the camera sees (in the tones of the view) and what lights the
    model (pale, so the sun still leads), as Blender's linear RGB. A style
    without a sky shows its flat background all round."""
    style = getattr(scene, "display_style", None)
    if style is None:
        from core.style import Style
        style = Style()
    if getattr(style, "sky", True):
        sky = tuple(style.sky_color)[:3]
        ground = tuple(style.ground_color)[:3]
        horizon = (tuple(style.horizon_color)[:3]
                   if style.horizon_color is not None
                   else tuple((a + b) / 2.0 for a, b in zip(sky, ground)))
    else:
        sky = horizon = ground = tuple(style.background)[:3]
    tones = (sky, horizon, ground)
    return {
        "seen": [backdrop_light(t) for t in tones],
        "light": [[round(srgb_to_linear(c) * STYLE_SKY_LIGHT, 5)
                   for c in t] for t in tones],
        "ground": [round(srgb_to_linear(c), 5) for c in ground],
    }


# ---- The photo around the model: survey and reference images -------------------

#: The longest side of a picture the backdrop sends to Blender. A drone
#: survey's atlases are already capped to what the GPU takes (often 16k);
#: 4K each is plenty for a render and keeps the job folder and Blender's
#: memory sane (Marco's plaza: 7 sheets of 4096 and 68 smaller).
BACKDROP_MAX_TEXTURE = 4096
#: The longest side of a reference image (an orthophoto under the model) the
#: render takes. One picture spread under the whole site: cut to 4K, a
#: 4630 px orthophoto of Marco's plaza lost a fifth of its detail, and a
#: render that comes close shows every pixel of it several times over.
IMAGE_MAX_TEXTURE = 8192
#: Triangles of the survey Blender renders at most; above, it simplifies
#: the mesh (a Decimate modifier) instead of choking on it.
SURVEY_MAX_TRIANGLES = 1_500_000
#: How far the photo sits below where it is, as the view's polygon offset
#: does: paving laid 1 mm above the drone photo, or a face traced ON it,
#: shows over it instead of fighting it.
BACKDROP_DROP = 0.01
#: The share of the photo's light that the sun gives it in the day render,
#: the part the model's shadows can take away. The rest is its own glow:
#: a photo already has the sun of its day in it, and lit again from
#: scratch it would come out shaded twice.
BACKDROP_SUN_SHARE = 0.6
#: The picture formats Blender reads as they are; anything else goes over
#: as PNG.
_BLENDER_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff",
                     ".bmp", ".exr", ".hdr", ".tga"}


def _survey_shown(scene):
    """The scene's photogrammetric survey when the view draws it."""
    survey = getattr(scene, "photo_mesh", None)
    if survey is None or not getattr(survey, "visible", False):
        return None
    if not getattr(survey, "triangle_count", 0):
        return None
    if hasattr(scene, "entity_visible") and not scene.entity_visible(survey):
        return None
    return survey


def shown_image_planes(scene) -> list:
    """``(image, corners)`` for every reference image the view draws:
    the loose ones and those a group holds, in world coordinates, with
    the same visibility as the view (its own Hide, its layer, its
    group's)."""
    out = []
    visible = getattr(scene, "entity_visible", lambda _e: True)
    for image in getattr(scene, "image_planes", None) or ():
        if visible(image):
            out.append((image, image.corners()))
    from core.group import iter_placements, visible_placements
    groups = getattr(scene, "groups", None) or ()
    if not any(getattr(p, "images", None)
               for g in groups for p, _m in iter_placements(g)):
        return out                      # most models: no grouped photo
    for top in groups:
        if not visible(top):
            continue
        for placed, m in visible_placements(scene, top):
            for image in getattr(placed, "images", None) or ():
                if not visible(image):
                    continue
                corners = image.corners()
                if m is not None:
                    corners = [m.map(c) for c in corners]
                out.append((image, corners))
    return out


def has_backdrop(scene) -> bool:
    """Whether the view shows a survey, a reference image, the base map
    or the 3D terrain the render can take along."""
    return (_survey_shown(scene) is not None
            or bool(shown_image_planes(scene))
            or _terrain_shown(scene) is not None
            or _base_map_shown(scene) is not None)


# ---- The base map and the 3D terrain ------------------------------------------

#: How far the base map and the 3D terrain sit below where the view draws
#: them, at the least: under the survey and the images, which the view
#: paints over them.
MAP_DROP = 2 * BACKDROP_DROP
#: The depth EEVEE's z-buffer tells apart, as a share of ``d² / clip
#: start`` at a distance ``d`` (a float depth: about 2^-24 of it; four
#: times that to be safe). From 500 m away a map 1 cm under the orthophoto
#: fought it, and so did the ground 2 mm under the map (plaza, 05-12).
DEPTH_STEP = 2.0 ** -22


def depth_gaps(cam, pos):
    """How far below a surface each point of ``pos`` (an ``(n, 3)``
    array) must lie for EEVEE not to mix the two, seen from ``cam``
    (:func:`camera_dict`); zeros without a camera. Far points need more:
    still under a pixel there, so it does not show."""
    import numpy as np
    pos = np.asarray(pos, dtype=float).reshape(-1, 3)
    if not cam:
        return np.zeros(len(pos))
    if not cam.get("perspective", True):
        # Even steps over the camera's whole reach (a parallel one reaches
        # behind the eye too: ``near`` is then negative).
        reach = float(cam.get("far", 1e5)) - min(float(cam.get("near", 0.0)), 0.0)
        return np.full(len(pos), reach * DEPTH_STEP)
    eye = np.asarray(cam["eye"], dtype=float)
    d2 = ((pos - eye) ** 2).sum(axis=1)
    return d2 / max(float(cam.get("near", 0.1)), 1e-4) * DEPTH_STEP


def _lowered(pos, cam):
    """``pos`` (float32 ``(n, 3)``) lowered under the survey and the
    images: :data:`MAP_DROP` near the camera, more far from it."""
    import numpy as np
    pos = np.asarray(pos, dtype="<f4").reshape(-1, 3).copy()
    gap = np.maximum(depth_gaps(cam, pos), BACKDROP_DROP)
    pos[:, 2] -= (BACKDROP_DROP + gap).astype("<f4")
    return pos


def _terrain_shown(scene):
    """The 3D terrain (DEM + the base map's mosaic) when the view draws it
    (views.viewport.geo ``_terrain_showing``)."""
    terrain = getattr(scene, "terrain", None)
    if terrain is None or not getattr(terrain, "visible", False):
        return None
    if not getattr(terrain, "vertices", None) or not getattr(
            terrain, "triangles", None):
        return None
    return terrain


def _base_map_shown(scene):
    """``(layer, datum)`` when the view draws the flat base map: switched
    on, on a georeferenced model and not replaced by the 3D terrain
    (views.viewport.geo ``_render_tiles``)."""
    if _terrain_shown(scene) is not None:
        return None
    layer = getattr(scene, "tile_layer", None)
    datum = getattr(scene, "georef", None)
    if layer is None or datum is None or not getattr(layer, "visible", False):
        return None
    return layer, datum


def _cached_tile(source, x: int, y: int, z: int):
    """Tile ``(x, y, z)`` of ``source`` from the disk cache the view fills,
    or ``None``: the render never downloads one."""
    from georef.tiles import default_cache_dir
    if z < 0 or z > getattr(source, "max_zoom", 19):
        return None
    path = default_cache_dir() / source.id / str(z) / str(x) / str(y)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QImage
    image = QImage()
    return image if image.loadFromData(QByteArray(data)) else None


def _mesh_files(work: Path, stem: str, pos, uv, tri) -> dict:
    """A mesh's arrays as the raw little-endian files the job carries
    (``pos``, ``uv`` in Blender's way up, ``tri``), as the survey does."""
    files = {}
    for key, data in (("pos", pos), ("uv", uv), ("tri", tri)):
        files[key] = str(work / f"{stem}-{key}.bin")
        data.tofile(files[key])
    return files


def base_map_dict(scene, work: Path, limit: int = BACKDROP_MAX_TEXTURE,
                  cam=None) -> Optional[dict]:
    """The flat base map the view shows, as a mesh for the job (the
    survey's format, plus ``name`` and ``opacity``) or ``None``.

    One square per tile already at hand (in the layer or in the disk
    cache: nothing is downloaded), with its corners where the view puts
    them (``TileLayer.quad_local``), lowered by :func:`_lowered` (``cam``:
:func:`camera_dict`, or ``None`` for :data:`MAP_DROP`). The tiles
    go to a few mosaics of at most ``limit`` pixels a side, one material
    each, so a long road keeps the detail of every tile."""
    import numpy as np
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QImage, QPainter
    from georef.terrain import TILE_PX
    shown = _base_map_shown(scene)
    if shown is None:
        return None
    layer, datum = shown
    z = layer.zoom
    try:
        tiles = layer.flat_tiles(datum)
    except Exception:  # noqa: BLE001 - the view draws nothing either
        return None
    images = getattr(layer, "images", None) or {}
    have = {}
    for x, y in tiles:
        image = images.get((x, y, z))
        if image is None:
            image = _cached_tile(layer.source, x, y, z)
        if image is not None and not image.isNull():
            have[(x, y)] = image
    if not have:
        return None
    side = max(1, int(limit) // TILE_PX)     # tiles a side per mosaic
    tx0 = min(x for x, _y in have)
    ty0 = min(y for _x, y in have)
    chunks: dict = {}
    for (x, y) in sorted(have):
        chunks.setdefault(((x - tx0) // side, (y - ty0) // side),
                          []).append((x, y))
    pos, uv, materials = [], [], []
    for n, key in enumerate(sorted(chunks)):
        cells = chunks[key]
        cx0 = min(x for x, _y in cells)
        cy0 = min(y for _x, y in cells)
        cw = max(x for x, _y in cells) - cx0 + 1
        ch = max(y for _x, y in cells) - cy0 + 1
        mosaic = QImage(cw * TILE_PX, ch * TILE_PX, QImage.Format_RGB32)
        mosaic.fill(0xFF8A8A8A)
        painter = QPainter(mosaic)
        for x, y in cells:
            painter.drawImage(QRect((x - cx0) * TILE_PX, (y - cy0) * TILE_PX,
                                    TILE_PX, TILE_PX), have[(x, y)])
        painter.end()
        texture = work / f"base-map-{n}.jpg"
        if not _fit_picture(mosaic, limit).save(str(texture), "JPG", 92):
            texture = None
        del mosaic
        start = len(pos) // 3              # in triangles, as the survey
        for x, y in cells:
            quad = layer.quad_local(datum, x, y)
            nw, ne, se, sw = quad[0][0], quad[1][0], quad[2][0], quad[5][0]
            u0, u1 = (x - cx0) / cw, (x - cx0 + 1) / cw
            # Blender's v runs up: the mosaic's top row (north) is v = 1.
            v1, v0 = 1.0 - (y - cy0) / ch, 1.0 - (y - cy0 + 1) / ch
            for p, (u, v) in ((sw, (u0, v0)), (se, (u1, v0)),
                              (ne, (u1, v1)), (sw, (u0, v0)),
                              (ne, (u1, v1)), (nw, (u0, v1))):
                pos.append([p.x(), p.y(), p.z()])
                uv.append([u, v])
        materials.append({"start": start, "count": len(pos) // 3 - start,
                          "texture": str(texture) if texture else None})
    pos = _lowered(pos, cam)
    uv_a = np.asarray(uv, dtype="<f4")
    tri = np.arange(len(pos), dtype="<u4").reshape(-1, 3)
    return {**_mesh_files(work, "base-map", pos, uv_a, tri),
            "name": "IngeTrazo base map", "vertices": int(len(pos)),
            "triangles": int(len(tri)), "materials": materials,
            "decimate": 1.0,
            "opacity": max(0.0, min(1.0, float(getattr(layer, "opacity",
                                                       1.0))))}


def terrain_dict(scene, work: Path, limit: int = BACKDROP_MAX_TEXTURE,
                 cam=None) -> Optional[dict]:
    """The 3D terrain the view shows (the DEM grid of
    ``georef.terrain.build_terrain`` with the mosaic of
    ``build_mosaic`` on it), as a mesh for the job, or ``None``."""
    import numpy as np
    terrain = _terrain_shown(scene)
    if terrain is None:
        return None
    pos = _lowered([[v.x(), v.y(), v.z()] for v in terrain.vertices], cam)
    uv = np.asarray(terrain.uvs, dtype="<f4").reshape(-1, 2).copy()
    uv[:, 1] = 1.0 - uv[:, 1]            # top-down, as GL reads it
    tri = np.asarray(terrain.triangles, dtype="<u4").reshape(-1, 3)
    texture = None
    image = getattr(terrain, "texture_image", None)
    if image is not None and not image.isNull():
        there = work / "terrain-0.jpg"
        if _fit_picture(image, limit).save(str(there), "JPG", 92):
            texture = str(there)
    return {**_mesh_files(work, "terrain", pos, uv, tri),
            "name": "IngeTrazo terrain", "vertices": int(len(pos)),
            "triangles": int(len(tri)),
            "materials": [{"start": 0, "count": int(len(tri)),
                           "texture": texture}],
            "decimate": 1.0, "opacity": 1.0}


def _fit_picture(image, limit: int):
    """``image`` (a QImage) no larger than ``limit`` on its longest side."""
    from PySide6.QtCore import Qt
    if max(image.width(), image.height()) <= limit:
        return image
    return image.scaled(limit, limit, Qt.KeepAspectRatio,
                        Qt.SmoothTransformation)


def _picture_for_blender(path: str, work: Path, stem: str,
                         limit: int) -> Optional[str]:
    """A reference image next to the job, at most ``limit`` pixels on a
    side, in a format Blender reads; ``None`` when it cannot be read."""
    from PySide6.QtGui import QImageReader
    src = Path(path)
    if not src.is_file():
        return None
    reader = QImageReader(str(src))
    size = reader.size()
    suffix = src.suffix.lower()
    if (suffix in _BLENDER_PICTURES and size.isValid()
            and max(size.width(), size.height()) <= limit):
        there = work / (stem + suffix)
        there.unlink(missing_ok=True)
        try:
            os.link(src, there)
        except OSError:
            shutil.copyfile(src, there)
        return str(there)
    image = reader.read()
    if image.isNull():
        return None
    image = _fit_picture(image, limit)
    # An orthophoto is mostly opaque photo with a clear rim: WebP keeps
    # both in a few MB where a PNG takes 25; JPG when there is no rim.
    tries = ((".webp", "WEBP", 90), (".png", "PNG", -1)) \
        if image.hasAlphaChannel() else ((".jpg", "JPG", 92),
                                         (".png", "PNG", -1))
    for suffix, kind, quality in tries:
        there = work / (stem + suffix)
        if image.save(str(there), kind, quality):
            return str(there)
    return None


def _flat(corners) -> bool:
    """Whether four corners lie level (a plan, a map, an orthophoto)."""
    zs = [c.z() for c in corners]
    return max(zs) - min(zs) < 1e-4


def backdrop_dict(scene, work: Path, limit: int = BACKDROP_MAX_TEXTURE,
                  cam=None,
                  image_limit: int = IMAGE_MAX_TEXTURE) -> Optional[dict]:
    """The survey, the reference images, and the base map or the 3D
    terrain the view shows, for the job: ``{"images": [...], "survey":
    {...} | None, "low": z}`` (plus ``"maps": [...]``, meshes in the
    survey's form, when the map or the terrain is shown) or ``None``
    when there are none. Their pictures go to ``work`` (at most ``limit``
    pixels a side for the survey's sheets, ``image_limit`` for the
    reference images); the survey's arrays to raw little-endian files.

    Each image: its four corners (UV (0,0) at the first, as the view lays
    the picture), the picture, its opacity and whether it lies level —
    a level one drops :data:`BACKDROP_DROP`, as the survey does. ``low`` is
    the lowest point of it all, for the ground to go under; with the map
    or the terrain, ``ground_below`` is where the ground goes, under them
    by what EEVEE tells apart from ``cam`` (:func:`depth_gaps`)."""
    import numpy as np
    images = []
    low = None
    for i, (image, corners) in enumerate(shown_image_planes(scene)):
        picture = _picture_for_blender(image.path, work,
                                       f"backdrop-image-{i}", image_limit)
        if picture is None:
            continue
        flat = _flat(corners)
        drop = BACKDROP_DROP if flat else 0.0
        pts = [[c.x(), c.y(), c.z() - drop] for c in corners]
        z = min(p[2] for p in pts)
        low = z if low is None else min(low, z)
        images.append({
            "name": getattr(image, "name", "") or Path(image.path).stem,
            "corners": pts, "texture": picture,
            "opacity": max(0.0, min(1.0, float(getattr(image, "opacity",
                                                       1.0)))),
            "flat": flat})
    survey = None
    mesh = _survey_shown(scene)
    if mesh is not None:
        pos = np.asarray(mesh.vertices, dtype="<f4").copy()
        pos[:, 2] -= BACKDROP_DROP
        uv = np.asarray(mesh.uvs, dtype="<f4").copy()
        uv[:, 1] = 1.0 - uv[:, 1]        # stored top-down, as GL reads it
        tri = np.asarray(mesh.triangles, dtype="<u4")
        files = _mesh_files(work, "survey", pos, uv, tri)
        pictures = getattr(mesh, "images", None) or {}
        materials = []
        for i, material in enumerate(mesh.materials):
            texture = None
            image = pictures.get(i)
            if image is not None and not image.isNull():
                there = work / f"survey-{i}.jpg"
                if _fit_picture(image, limit).save(str(there), "JPG", 92):
                    texture = str(there)
            materials.append({"start": int(material.start),
                              "count": int(material.count),
                              "texture": texture})
        count = int(tri.shape[0])
        survey = {**files, "vertices": int(pos.shape[0]),
                  "triangles": count, "materials": materials,
                  "decimate": (1.0 if count <= SURVEY_MAX_TRIANGLES
                               else round(SURVEY_MAX_TRIANGLES / count, 4))}
        z = float(pos[:, 2].min()) if len(pos) else None
        if z is not None:
            low = z if low is None else min(low, z)
    # The base map or the 3D terrain under it all (one or the other, as
    # the view): meshes in the survey's form. The key only when there is
    # one, so a job without them stays as it was.
    maps = [m for m in (terrain_dict(scene, work, limit, cam),
                        base_map_dict(scene, work, limit, cam))
            if m is not None]
    gap = 0.002
    for ground in maps:
        pos = np.fromfile(ground["pos"], dtype="<f4").reshape(-1, 3)
        if len(pos):
            z = float(pos[:, 2].min())
            low = z if low is None else min(low, z)
            gap = max(gap, float(depth_gaps(cam, pos).max()))
    if not images and survey is None and not maps:
        return None
    out = {"images": images, "survey": survey, "low": low,
           "sun_share": BACKDROP_SUN_SHARE,
           # Under the day's look: the light a texel needs to show in its
           # own colour (see backdrop_light), as (linear texel, light).
           "day_curve": [[round(srgb_to_linear(shown), 6), light]
                         for light, shown in _AGX_DAY] + [[1.0, 13.0]]}
    if maps:
        out["maps"] = maps
        out["ground_below"] = round(low - gap, 4)
    return out


# ---- The section cut ----------------------------------------------------------

def section_cuts(scene, chords_of=None) -> list:
    """The cuts the view shows, for the render (#289): ``[{"point",
    "normal", "color", "tris"}]`` — the active section plane and the faces
    of the active section box, each with the fill the view paints in it
    (``tris``: an (N, 3, 3) array, or ``None`` when the cut is not filled)
    in the colour it paints it, as linear RGB. ``chords_of(plane)`` gives
    the plane's cut through the model as the view has it
    (views.viewport ``_section_cut_segments``); without it nothing is
    filled. ``[]`` when nothing cuts."""
    from core.section import cut_planes, effective_fill, fill_triangles
    style = getattr(scene, "display_style", None)
    out = []
    for sp in cut_planes(scene):
        n, p = sp.normal, sp.point
        cut = {"point": [p.x(), p.y(), p.z()],
               "normal": [n.x(), n.y(), n.z()], "color": None, "tris": None}
        pattern, color, _spacing = (effective_fill(sp, style)
                                    if style is not None
                                    else ("solid", (0.35, 0.37, 0.41), 0))
        if pattern != "none" and chords_of is not None:
            try:
                chords = chords_of(sp)
            except Exception:                  # noqa: BLE001 — cut unfilled
                chords = None
            tris = fill_triangles(chords, n) if chords is not None else None
            if tris is not None and len(tris):
                # A hatched cut sits on a pale ground of its colour, as in
                # the view; the render shows that ground.
                if pattern != "solid":
                    color = tuple(c + (1.0 - c) * 0.78 for c in color[:3])
                cut["tris"] = tris
                cut["color"] = [srgb_to_linear(c) for c in color[:3]]
        out.append(cut)
    return out


def style_panorama(scene) -> str:
    """The path of the style's 360° picture, or "" when it has none or the
    file is gone."""
    path = getattr(getattr(scene, "display_style", None), "panorama", "")
    return path if path and Path(path).is_file() else ""


def panorama_dict(scene, light: float = 1.0) -> Optional[dict]:
    """The style's 360° picture in the terms of the Blender script: turned
    as in the view, and as bright as the exposure set in Styles (which is
    for HDR pictures only, there as here) times ``light``."""
    from core.panorama_backdrop import is_hdr_file
    path = style_panorama(scene)
    if not path:
        return None
    style = scene.display_style
    lo, hi = PANORAMA_LIGHT_RANGE
    strength = max(lo, min(hi, float(light)))
    if is_hdr_file(path):
        strength *= 2.0 ** float(style.panorama_exposure)
    return {"path": path, "rotation": float(style.panorama_rotation),
            "strength": strength}


def _bring(path: str, work: Path) -> str:
    """The picture next to the job, a folder Blender is sure to see (see
    :func:`command`) and where a kept .blend finds it again. A hard link
    when the disk allows: an HDR can be 100 MB, once per render."""
    from core.panorama_backdrop import is_hdr_file
    suffix = ".hdr" if is_hdr_file(path) else Path(path).suffix.lower()
    there = work / ("panorama" + suffix)
    there.unlink(missing_ok=True)
    try:
        os.link(path, there)
    except OSError:
        shutil.copyfile(path, there)
    return str(there)


LIGHT_KINDS = ("point", "spot", "area")
#: A light's colour is its temperature, from a candle to a blue sky.
MIN_KELVIN, MAX_KELVIN = 1800, 10000
#: The three names the first version stored (and still reads): warm ≈ a
#: street or house lamp, neutral, cool ≈ a daylight LED.
NAMED_KELVIN = {"warm": 2700, "neutral": 4000, "cool": 6500}
DEFAULT_KELVIN = 2700
#: Watts in Blender's terms, a sensible start for each kind.
DEFAULT_POWER = {"point": 400.0, "spot": 1500.0, "area": 100.0}
#: An area light's rectangle, in metres (width, depth): a ceiling panel.
DEFAULT_AREA_SIZE = (1.2, 0.6)
AREA_SIZE_RANGE = (0.05, 20.0)


def area_axes(d) -> tuple:
    """The two sides of an area light that shines along ``d``: ``(x, y)``
    unit vectors across its rectangle. ``y`` leans to north (+Y) — east
    (+X) for one that looks north or south — so a panel facing down has
    its width east–west and its depth north–south. The script in Blender
    lays the rectangle along the same two."""
    x, y, z = (float(v) for v in d)
    n = math.sqrt(x * x + y * y + z * z) or 1.0
    z_ = (-x / n, -y / n, -z / n)                  # the light's back
    hint = (0.0, 1.0, 0.0) if abs(z_[1]) < 0.99 else (1.0, 0.0, 0.0)
    dot = sum(a * b for a, b in zip(hint, z_))
    yv = [h - dot * c for h, c in zip(hint, z_)]
    ln = math.sqrt(sum(c * c for c in yv)) or 1.0
    yv = [c / ln for c in yv]
    xv = [yv[1] * z_[2] - yv[2] * z_[1], yv[2] * z_[0] - yv[0] * z_[2],
          yv[0] * z_[1] - yv[1] * z_[0]]
    return tuple(xv), tuple(yv)


def kelvin_to_rgb(kelvin: float) -> tuple:
    """The colour of a light at ``kelvin`` (black-body, Tanner Helland's
    fit), scaled so its brightest channel is 1 — the power sets how much."""
    t = max(1000.0, min(40000.0, float(kelvin))) / 100.0
    if t <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307
    else:
        r = 329.698727446 * (t - 60) ** -0.1332047592
        g = 288.1221695283 * (t - 60) ** -0.0755148492
        b = 255.0
    rgb = [max(0.0, min(255.0, c)) / 255.0 for c in (r, g, b)]
    top = max(rgb) or 1.0
    return tuple(round(c / top, 4) for c in rgb)


#: Light colours by name, kept for the first version's files and tests.
LIGHT_COLORS = {k: kelvin_to_rgb(v) for k, v in NAMED_KELVIN.items()}


def aim_from_angles(heading_deg: float, tilt_deg: float) -> list:
    """A spot's direction from its heading (0° = north, +Y, clockwise, like
    a compass) and its tilt below the horizon (90° = straight down)."""
    h, t = math.radians(heading_deg), math.radians(tilt_deg)
    return [math.cos(t) * math.sin(h), math.cos(t) * math.cos(h),
            -math.sin(t)]


def angles_from_aim(d) -> tuple:
    """``(heading, tilt)`` in degrees for a direction — the inverse of
    :func:`aim_from_angles`; a spot aiming straight down keeps heading 0."""
    x, y, z = (float(v) for v in d)
    n = math.sqrt(x * x + y * y + z * z) or 1.0
    tilt = math.degrees(math.asin(max(-1.0, min(1.0, -z / n))))
    heading = (math.degrees(math.atan2(x, y)) % 360.0
               if math.hypot(x, y) > 1e-9 else 0.0)
    return round(heading, 1), round(tilt, 1)


def clean_lights(raw) -> list:
    """The document's lights, validated: whatever a hand-edited or older
    file holds, only well-formed entries reach the job."""
    out = []
    for lt in raw if isinstance(raw, list) else []:
        try:
            kind = lt.get("kind", "point")
            if kind not in LIGHT_KINDS:
                continue
            pos = [float(v) for v in lt["pos"]][:3]
            d = [float(v) for v in lt.get("dir", (0.0, 0.0, -1.0))][:3]
            power = float(lt.get("power", DEFAULT_POWER[kind]))
            angle = float(lt.get("angle", 60.0))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        # An area light's rectangle; a bad one is the default, not lost.
        lo, hi = AREA_SIZE_RANGE
        try:
            size = [max(lo, min(hi, float(v))) for v in
                    lt.get("size", DEFAULT_AREA_SIZE)][:2]
        except (TypeError, ValueError):
            size = []
        if len(size) != 2 or not all(math.isfinite(v) for v in size):
            size = list(DEFAULT_AREA_SIZE)
        if len(pos) != 3 or not all(math.isfinite(v) for v in pos + d):
            continue
        if math.hypot(*d) < 1e-9:
            d = [0.0, 0.0, -1.0]
        # The temperature is what the panel sets; a colour name (the first
        # version) maps to one, and a plain RGB from a hand-edited file is
        # kept as it is.
        kelvin = lt.get("kelvin")
        color = lt.get("color")
        rgb = None
        try:
            if kelvin is not None:
                kelvin = int(max(MIN_KELVIN, min(MAX_KELVIN, float(kelvin))))
            elif isinstance(color, str) or color is None:
                kelvin = NAMED_KELVIN.get(color or "warm", DEFAULT_KELVIN)
            else:
                rgb = tuple(max(0.0, min(1.0, float(c))) for c in color[:3])
                if len(rgb) != 3:
                    rgb, kelvin = None, DEFAULT_KELVIN
        except (TypeError, ValueError):
            rgb, kelvin = None, DEFAULT_KELVIN
        if rgb is None:
            rgb = kelvin_to_rgb(kelvin)
        entry = {
            "kind": kind, "pos": pos, "dir": d, "kelvin": kelvin,
            "color": list(rgb),
            "power": max(0.0, min(power, 1e6)),
            "angle": max(1.0, min(angle, 179.0)),
            "on": bool(lt.get("on", True)),
            "name": str(lt.get("name", "")),
        }
        if kind == "area":
            entry["size"] = size
        out.append(entry)
    return out


# ---- The camera: exposure, white balance, depth of field ----------------------

#: Exposure the user adds to the ambience's own (EV, stops of light).
EXPOSURE_RANGE = (-5.0, 5.0)
#: The white balance is a temperature, as on a photo camera: the light of
#: that temperature comes out white. Daylight's, the default, changes
#: nothing; lower turns the picture cooler (a warm lamp looks white),
#: higher warmer.
NEUTRAL_KELVIN = 6500
WHITE_BALANCE_RANGE = (2000, 12000)
#: The apertures offered for the depth of field: the smaller the number,
#: the less is sharp around the point in focus.
FSTOPS = (1.4, 2.0, 2.8, 4.0, 5.6, 8.0, 11.0, 16.0, 22.0)
DEFAULT_FSTOP = 2.8


def clean_camera(raw) -> dict:
    """The render camera's settings from the document, validated:
    ``{"exposure": EV, "white_balance": K, "dof": bool, "focus": [x, y, z]
    or None, "fstop": f}`` — nothing set gives the render of always."""
    raw = raw if isinstance(raw, dict) else {}

    def num(key, default, lo, hi):
        try:
            v = float(raw.get(key, default))
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, v)) if math.isfinite(v) else default
    focus = raw.get("focus")
    try:
        focus = [float(v) for v in focus][:3] if focus is not None else None
        if focus is not None and (len(focus) != 3 or not all(
                math.isfinite(v) for v in focus)):
            focus = None
    except (TypeError, ValueError):
        focus = None
    return {"exposure": round(num("exposure", 0.0, *EXPOSURE_RANGE), 2),
            "white_balance": int(num("white_balance", NEUTRAL_KELVIN,
                                     *WHITE_BALANCE_RANGE)),
            "dof": raw.get("dof") is True,
            "focus": focus,
            "fstop": num("fstop", DEFAULT_FSTOP, FSTOPS[0], FSTOPS[-1])}


def focus_distance(eye, target, point) -> float:
    """How far ahead of the camera ``point`` is, along the view: what
    Blender's focus distance means (a plane, not a sphere, in focus)."""
    fwd = [t - e for t, e in zip(target, eye)]
    n = math.sqrt(sum(c * c for c in fwd)) or 1.0
    return max(0.01, sum((p - e) * f / n
                         for p, e, f in zip(point, eye, fwd)))


#: The real sun's disc, in degrees: the crisp shadows of a clear day.
SUN_DISC = 0.53


def sun_angle(soft_spread: float = 0.0) -> float:
    """The sun's disc in Blender, in degrees, for the viewport's soft sun
    shadows (#1587). The viewport opens the penumbra by ``soft_spread`` to
    each side per metre between the caster and the ground; a sun of angle
    θ opens it by θ in all, so θ = 2 × spread — Slight, Moderate and Strong
    come out at about 1.4°, 3.4° and 6.9°. Off keeps the real sun."""
    try:
        spread = max(0.0, float(soft_spread or 0.0))
    except (TypeError, ValueError):
        spread = 0.0
    return round(max(SUN_DISC, math.degrees(2.0 * spread)), 3)


def write_job(scene, camera, work: Path, *, engine: str = "eevee",
              quality: int = 1, width: int = 1600, height: int = 900,
              ground: bool = True, keep_blend: bool = False,
              ambience: str = "day", lights=(),
              sun_scale: float = 1.0, soft_spread: float = 0.0,
              panorama_light: float = 1.0, panorama_sun: bool = False,
              serve: bool = False, passes=(), style_sky: bool = False,
              transparent: bool = False, section=(),
              camera_settings=None, backdrop: bool = True) -> Path:
    """Export the model and write ``job.json`` in ``work``; returns its path.
    ``lights`` are the document's (:func:`clean_lights`); the ones switched
    off stay out. ``sun_scale`` brightens or dims the day's sun (1 = as
    measured for a clear day). ``soft_spread`` is the viewport's soft sun
    shadows (views.viewport.SOFT_SHADOW_SPREAD; 0 = off): the sun grows to
    the disc that softens its shadows as much (:func:`sun_angle`). With the
    ``panorama`` ambience, ``panorama_light`` does the same as ``sun_scale``
    for the picture and ``panorama_sun`` adds the day's sun to it.
    ``serve`` = Blender builds the scene and
    waits for cameras (:func:`sync_request`) instead of rendering once.
    ``passes`` (of :data:`PASSES`) are made after the image.
    ``style_sky``: the day's sky and ground in the style's colours instead
    of the physical sky (#1698). ``transparent``: no background — the
    image's alpha is 0 where no model is, and the ground only catches the
    shadows (#100). ``section``: :func:`section_cuts`, the cut of the view
    with its fill (#289). ``camera_settings``: :func:`clean_camera` — the
    exposure added to the ambience's, the white balance and the depth of
    field; ``None`` or the defaults leave the render as it always was.
    ``backdrop``: the drone survey, the reference images and the base map
    or the 3D terrain the view shows go along (:func:`backdrop_dict`), in
    their place and in the colours of their photo."""
    from formats.gltf import save_glb
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}")
    if ambience not in AMBIENCES:
        raise ValueError(f"unknown ambience {ambience!r}")
    work.mkdir(parents=True, exist_ok=True)
    glb = work / "model.glb"

    def toward(anchor):
        # As the viewport turns them (views.viewport._faceme_dir): to the
        # eye in perspective, along the view in a parallel projection.
        if camera.perspective:
            return camera.eye() - anchor
        return camera.eye() - camera.target

    passes = [] if serve else clean_passes(passes, engine)
    # The colours in linear light, as Blender reads them: sent as they show
    # on screen they came out washed out (a user report).
    save_glb(scene, glb, face_me=toward,
             by_object=bool({"material_id", "object_id", "cryptomatte"}
                            & set(passes)), linear_colors=True)
    panorama = (panorama_dict(scene, panorama_light)
                if ambience == "panorama" else None)
    if panorama is not None:
        panorama["path"] = _bring(panorama["path"], work)
    sunny = ambience == "day" or (ambience == "panorama" and panorama_sun)
    floor = ground_dict(scene) if ground else None
    if floor is not None and panorama is not None:
        # Only the shadows show, over the picture's own ground: Cycles
        # catches them, EEVEE paints them see-through (render_scene.py
        # shadows_only_eevee), so neither hides the lower half of the
        # picture behind a grey plane.
        floor["shadows_only"] = True
    if floor is not None and transparent:
        # Over a transparent background only the shadows can show.
        floor["shadows_only"] = True
    sky_colors = (style_sky_dict(scene)
                  if style_sky and ambience == "day" else None)
    cam_set = clean_camera(camera_settings)
    if floor is not None and sky_colors is not None:
        floor["color"] = sky_colors["ground"]
    around = (backdrop_dict(scene, work, cam=camera_dict(camera))
              if backdrop else None)
    if (floor is not None and around is not None
            and around["low"] is not None):
        # Under the photo, never through it.
        floor["z"] = min(floor["z"], around.get("ground_below",
                                                around["low"] - 0.002))
    job = {
        "glb": str(glb),
        "output": str(work / "render.png"),
        "blend": str(work / "render.blend") if keep_blend else None,
        "width": int(width), "height": int(height),
        "engine": engine,
        "samples": SAMPLES[engine][max(0, min(2, int(quality)))],
        "camera": camera_dict(camera),
        "ambience": ambience,
        "exposure": EXPOSURE[ambience] + cam_set["exposure"],
        "sun": sun_toward(scene) if sunny else None,
        "sun_strength": SUN_STRENGTH.get(ambience, 3.0) * max(
            0.0, min(float(sun_scale), 4.0)),
        "sun_angle": sun_angle(soft_spread),
        "lights": [lt for lt in clean_lights(list(lights)) if lt["on"]],
        "ground": floor,
        "panorama": panorama,
    }
    if sky_colors is not None:
        job["style_sky"] = sky_colors
    if around is not None:
        job["backdrop"] = around
    if transparent:
        job["transparent"] = True
    if cam_set["white_balance"] != NEUTRAL_KELVIN:
        job["white_balance"] = cam_set["white_balance"]
    if cam_set["dof"] and cam_set["focus"] is not None:
        job["dof"] = {"focus": cam_set["focus"], "fstop": cam_set["fstop"]}
    cuts = _write_cuts(section, work)
    if cuts:
        job["section"] = cuts
    if passes:
        job["passes"] = {
            "wanted": passes, "exr": str(passes_exr(work)),
            "png": {k: str(pass_path(work, k)) for k in passes}}
    if serve:
        job["serve"] = True
        job["blend"] = None
    path = work / "job.json"
    path.write_text(json.dumps(job, indent=2), encoding="utf-8")
    return path


def _write_cuts(section, work: Path) -> list:
    """The cuts of :func:`section_cuts` for the job: each fill's triangles
    in a file of float32 beside it (a cut plaza can make a few MB)."""
    import numpy as np
    out = []
    for i, cut in enumerate(section or ()):
        entry = {"point": [float(v) for v in cut["point"]],
                 "normal": [float(v) for v in cut["normal"]]}
        tris = cut.get("tris")
        if tris is not None and len(tris):
            path = work / f"section-{i}.bin"
            np.asarray(tris, dtype="<f4").reshape(-1).tofile(path)
            entry["fill"] = str(path)
            entry["color"] = [float(c) for c in cut["color"]]
        out.append(entry)
    return out


# ---- Several scenes in a row ------------------------------------------------------

def scene_file_stem(document: str, scene_name: str, taken=()) -> str:
    """``house-Kitchen``: the name of a scene's render, safe on any system,
    and unlike the ones in ``taken`` (two scenes of the same name get -2,
    -3…). :func:`keep_render` numbers it in its folder."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_",
                  f"{document}-{scene_name}" if document else scene_name)
    name = name.strip(" .-_") or "render"
    base, n = name, 1
    while name.lower() in {t.lower() for t in taken}:
        n += 1
        name = f"{base}-{n}"
    return name


class SceneShown:
    """``with SceneShown(scene, view) as camera:`` — the model shows what the
    saved scene ``view`` shows (its layers, style, section, shadows, hidden
    objects), and ``camera`` is its camera, a camera of its own: the view's
    is never moved, not even when locked. Afterwards everything is back as
    it was, the same style object included, and the document is not
    «modified». As a click on the scene's tab recalls it, without the
    glide."""

    def __init__(self, scene, view) -> None:
        self.scene, self.view = scene, view

    def __enter__(self):
        from core.camera import OrbitCamera
        from core.saved_views import SavedView, shown_state
        scene = self.scene
        self._before = SavedView.capture("", scene, OrbitCamera())
        self._style = getattr(scene, "display_style", None)
        self._shown = shown_state(scene)
        camera = OrbitCamera()
        self.view.apply_camera(camera)
        self.view.apply_state(scene)
        scene._bounds_cache = None
        self._changed = shown_state(scene) != self._shown
        if self._changed:
            scene.bump_view()
        return camera

    def __exit__(self, *_exc) -> None:
        scene = self.scene
        self._before.apply_state(scene)
        if hasattr(scene, "display_style"):
            scene.display_style = self._style
        scene._bounds_cache = None
        if self._changed:
            scene.bump_view()
        return None


def work_base() -> Path:
    """Where each render's folder goes. Blender runs OUTSIDE the Flatpak
    sandbox, so there it must be a folder the host sees at the same path:
    the real ``~/.cache`` (the sandbox's own cache lives under
    ``~/.var/app``, which Blender's own Flatpak cannot read)."""
    if in_flatpak():
        return Path.home() / ".cache" / "IngeTrazo" / "render"
    from PySide6.QtCore import QStandardPaths
    base = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.GenericCacheLocation)
    return Path(base) / "IngeTrazo" / "render"


def keep_render(work: Path, folder: Path, name: str,
                passes=()) -> Path:
    """Copy the finished image of ``work`` — and its .blend, when there is
    one — to the user's ``folder`` as ``name-001.png``, ``name-002.png``…
    Returns the image's new path; nothing already there is ever replaced.

    ``passes`` are the pass pictures of this render (``render-depth.png``…,
    ``render-passes.exr``): they go beside it under the same number, as
    «Save image…» with the passes names them (``name-001-depth.png``…).

    A copy, and not Blender writing there itself: Blender may be another
    sandbox (Flatpak) that cannot see the folder. Raises ``OSError`` when
    the folder is gone or does not take the files, and leaves no halves."""
    import shutil
    sources = [p for p in (work / "render.png", work / "render.blend")
               if p.suffix == ".png" or p.is_file()]
    sources += [Path(p) for p in passes if Path(p).is_file()]
    numbered = re.compile(re.escape(name) + r"-(\d+)\.(?:png|blend)",
                          re.IGNORECASE)
    n = 1 + max((int(m.group(1)) for m in
                 (numbered.fullmatch(p.name) for p in folder.iterdir())
                 if m), default=0)
    while True:
        made = []
        try:
            for src in sources:
                own = (src.suffix if src.stem == "render"
                       else src.name[len("render"):])
                target = folder / f"{name}-{n:03d}{own}"
                with open(src, "rb") as data, open(target, "xb") as out:
                    made.append(target)
                    shutil.copyfileobj(data, out)
            return made[0]
        except OSError as exc:
            for path in made:
                path.unlink(missing_ok=True)
            if not isinstance(exc, FileExistsError):
                raise
            n += 1                     # another window took that number


def command(found: BlenderFound, job: Path) -> list:
    """The full argv: Blender in the background, without the user's startup
    file or add-ons, running our script on the job.

    The script always travels next to the job, a folder Blender is sure to
    see. Its own path may exist only for IngeTrazo: inside our Flatpak
    (``/app/ingetrazo/…``, «Python file … could not be opened»), or under
    the AppImage's ``/tmp/.mount_…`` when Blender is the Flathub one, whose
    sandbox sees the home folder but not our /tmp."""
    import shutil
    script = job.parent / render_script().name
    shutil.copyfile(render_script(), script)
    shutil.copyfile(render_script().with_name("render_passes.py"),
                    job.parent / "render_passes.py")
    return [*found.command, "-b", "--factory-startup",
            "--python", str(script), "--", str(job)]


# ---- Sync with the view ----------------------------------------------------------

#: A synced image is a draft: small and few samples, so it is back within a
#: second or two of the camera stopping. Render gives the final one.
SYNC_WIDTH = 960
SYNC_SAMPLES = {"eevee": 8, "cycles": 16}
#: How long the camera must rest before a synced render starts (ms).
SYNC_REST_MS = 700


def sync_request(camera, output, width: int, height: int,
                 engine: str = "eevee",
                 panorama: Optional[dict] = None) -> str:
    """One line for a serving Blender: render this camera to ``output``.
    With ``panorama`` (:func:`panorama_dict`) the picture already loaded is
    turned and dimmed first."""
    req = {"camera": camera_dict(camera), "output": str(output),
           "width": int(width), "height": int(height),
           "samples": SYNC_SAMPLES.get(engine, 8)}
    if panorama is not None:
        req["panorama"] = {k: panorama[k] for k in ("rotation", "strength")}
    return json.dumps(req) + "\n"


def camera_key(camera) -> tuple:
    """What a synced image depends on in the camera, rounded so that a
    redraw with the camera untouched never asks for a new one."""
    d = camera_dict(camera)
    return (tuple(round(v, 3) for v in d["eye"] + d["target"] + d["up"]),
            d["perspective"], round(d["fov_deg"], 2),
            round(d["half_height"], 3))


# ---- Progress -----------------------------------------------------------------

_SAMPLES_RE = (re.compile(r"Sample (\d+)\s*/\s*(\d+)"),          # Cycles
               re.compile(r"Rendering (\d+)\s*/\s*(\d+) samples"))  # EEVEE


def progress_of(line: str) -> Optional[float]:
    """0..1 from a line of Blender's output, when it says how far it is."""
    for rx in _SAMPLES_RE:
        m = rx.search(line)
        if m:
            done, total = int(m.group(1)), int(m.group(2))
            if total > 0:
                return max(0.0, min(1.0, done / total))
    return None
