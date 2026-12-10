# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render with Blender over the base map (render battery, 05-12): the
base map's tiles and the 3D terrain only lived in the view, so a render
of a georeferenced model with the map on came out over a grey ground.

They now go along with the drone survey and the reference images
(``backdrop``): the flat map as squares of the tiles already at hand (no
download), where the view lays them, a little under, with its opacity;
the 3D terrain as the DEM grid with the mosaic on it. With the map off,
the job is what it always was."""
from __future__ import annotations

import json
import shutil
import subprocess

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QVector3D as V
from PySide6.QtWidgets import QApplication

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.scene import Scene  # noqa: E402
from georef.datum import SceneDatum  # noqa: E402
from georef.terrain import build_mosaic, build_terrain  # noqa: E402
from georef.tiles import PRESETS, TileLayer  # noqa: E402

needs_blender = pytest.mark.skipif(shutil.which("blender") is None,
                                   reason="no Blender on this machine")

ORANGE = (230, 120, 20)


class _Eye:
    def __init__(self, eye, target, fov=45.0, up=(0, 1, 0)):
        self._eye, self.target, self.fov_deg = V(*eye), V(*target), fov
        self._up = V(*up)
        self.perspective = True
        self.distance = (self.target - self._eye).length()

    def eye(self):
        return self._eye

    def up_vector(self):
        return self._up


def _tile(rgb):
    img = QImage(256, 256, QImage.Format_RGB32)
    img.fill(QColor(*rgb))
    return img


def _colour(x, y):
    """A colour of its own for every tile, to find it in the mosaic."""
    return (40 + (x * 37) % 200, 40 + (y * 53) % 200, 90)


@pytest.fixture(autouse=True)
def _no_disk_cache(monkeypatch):
    # Never the user's tile cache: a test sees only the tiles it gives.
    monkeypatch.setattr(rb, "_cached_tile", lambda *_a: None)


def _map_scene(radius=60.0, zoom=18, colour=None, opacity=1.0, north=0.0,
               missing=()):
    scene = Scene()
    scene.georef = SceneDatum(-15.6, -71.9, 3400.0, north=north)
    layer = TileLayer(PRESETS["esri_imagery"], zoom=zoom)
    layer.patches = [(0.0, 0.0, radius, radius)]
    layer.opacity = opacity
    for x, y in layer.flat_tiles(scene.georef):
        if (x, y) in missing:
            continue
        layer.images[(x, y, zoom)] = _tile(colour or _colour(x, y))
    scene.tile_layer = layer
    return scene


class _Slope:
    """A DEM: the ground rises 1 m every 10 m east."""

    def elevation_at_local(self, p):
        return 3400.0 + p.x() / 10.0


def _terrain_scene(colour=ORANGE):
    scene = _map_scene(colour=colour)
    layer = scene.tile_layer
    terrain = build_terrain(scene.georef, _Slope(), 3400.0,
                            (-60.0, -60.0, 60.0, 60.0), target_cell_m=20.0,
                            zoom=layer.zoom)
    terrain.texture_image = build_mosaic(terrain, layer.images)
    scene.terrain = terrain
    layer.terrain3d = True
    return scene


def _arrays(ground):
    pos = np.fromfile(ground["pos"], dtype="<f4").reshape(-1, 3)
    uv = np.fromfile(ground["uv"], dtype="<f4").reshape(-1, 2)
    tri = np.fromfile(ground["tri"], dtype="<u4").reshape(-1, 3)
    return pos, uv, tri


# ---- The flat map -------------------------------------------------------------

def test_the_base_map_goes_where_the_view_lays_it(tmp_path):
    scene = _map_scene(opacity=0.6)
    scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    layer, datum = scene.tile_layer, scene.georef
    tiles = layer.flat_tiles(datum)
    assert len(tiles) > 1
    job = json.loads(rb.write_job(scene, _Eye((0, 0, 200), (0, 0, 0)),
                                  tmp_path / "w").read_text())
    around = job["backdrop"]
    assert around["images"] == [] and around["survey"] is None
    (ground,) = around["maps"]
    assert ground["name"] == "IngeTrazo base map"
    assert ground["opacity"] == pytest.approx(0.6)
    pos, uv, tri = _arrays(ground)
    assert ground["triangles"] == len(tri) == 2 * len(tiles)
    # Under the survey and the images, as the view paints them over it.
    # Under the survey and the images by what EEVEE tells apart from the
    # camera: more far from it.
    gaps = rb.depth_gaps(job["camera"], pos)
    assert gaps.max() > rb.BACKDROP_DROP
    want = -rb.BACKDROP_DROP - np.maximum(gaps, rb.BACKDROP_DROP)
    assert pos[:, 2] == pytest.approx(want, abs=2e-4)
    assert (pos[:, 2] <= -rb.MAP_DROP + 1e-6).all()
    assert around["low"] == pytest.approx(float(pos[:, 2].min()), abs=1e-6)
    # The ground under the map, also by the gap at its farthest corner.
    assert job["ground"]["z"] == pytest.approx(
        around["low"] - gaps.max(), abs=1e-3)
    # Every corner of every tile, where TileLayer.quad_local puts it.
    want = set()
    for x, y in tiles:
        for p, _uv in layer.quad_local(datum, x, y):
            want.add((round(p.x(), 2), round(p.y(), 2)))
    got = {(round(float(a), 2), round(float(b), 2)) for a, b, _ in pos}
    assert got == want
    # Each square shows its own tile, the right way up.
    (material,) = ground["materials"]
    mosaic = QImage(material["texture"])
    assert material["texture"].endswith(".jpg")
    for x, y in tiles:
        nw = layer.quad_local(datum, x, y)[0][0]
        se = layer.quad_local(datum, x, y)[2][0]
        mid = ((nw.x() + se.x()) / 2, (nw.y() + se.y()) / 2)
        # The triangle whose centre is nearest that tile's middle.
        centres = pos[tri].mean(axis=1)
        i = int(np.argmin((centres[:, 0] - mid[0]) ** 2
                          + (centres[:, 1] - mid[1]) ** 2))
        u, v = uv[tri[i]].mean(axis=0)
        px = mosaic.pixelColor(int(u * mosaic.width()),
                               int((1 - v) * mosaic.height()))
        r, g, _b = _colour(x, y)
        assert abs(px.red() - r) < 12 and abs(px.green() - g) < 12, (x, y)


def test_north_up_the_mosaic_is_north_on_the_ground(tmp_path):
    # Two tiles one above the other: the north one red, the south one blue.
    scene = _map_scene()
    layer, datum = scene.tile_layer, scene.georef
    x, y = layer.flat_tiles(datum)[0]

    def middle(tx, ty):
        q = layer.quad_local(datum, tx, ty)
        return (q[0][0] + q[2][0]) / 2.0
    north, south = middle(x, y), middle(x, y + 1)
    layer.patches = [(north.x(), north.y(), 1.0, 1.0),
                     (south.x(), south.y(), 1.0, 1.0)]
    layer.images = {(x, y, 18): _tile((220, 30, 30)),
                    (x, y + 1, 18): _tile((30, 30, 220))}
    ground = rb.base_map_dict(scene, tmp_path)
    pos, uv, tri = _arrays(ground)
    assert len(tri) == 4
    mosaic = QImage(ground["materials"][0]["texture"])
    centres = pos[tri].mean(axis=1)
    edge = (north.y() + south.y()) / 2.0
    for i in range(len(tri)):
        u, v = uv[tri[i]].mean(axis=0)
        px = mosaic.pixelColor(int(u * mosaic.width()),
                               int((1 - v) * mosaic.height()))
        assert (px.red() > px.blue()) is bool(centres[i][1] > edge)


def test_a_turned_north_turns_the_map_too(tmp_path):
    scene = _map_scene(north=30.0)
    layer, datum = scene.tile_layer, scene.georef
    ground = rb.base_map_dict(scene, tmp_path)
    pos, _uv, _tri = _arrays(ground)
    x, y = layer.flat_tiles(datum)[0]
    nw = layer.quad_local(datum, x, y)[0][0]
    assert np.min(np.hypot(pos[:, 0] - nw.x(), pos[:, 1] - nw.y())) < 1e-2


def test_only_the_tiles_at_hand_go_none_is_downloaded(tmp_path, monkeypatch):
    scene = _map_scene()
    layer, datum = scene.tile_layer, scene.georef
    tiles = layer.flat_tiles(datum)
    gone = tiles[0]
    del layer.images[(*gone, layer.zoom)]
    asked = []

    def from_disk(source, x, y, z):
        asked.append((x, y, z))
        return None
    monkeypatch.setattr(rb, "_cached_tile", from_disk)
    ground = rb.base_map_dict(scene, tmp_path)
    assert asked == [(*gone, layer.zoom)]           # the disk, no network
    assert ground["triangles"] == 2 * (len(tiles) - 1)
    # One the view already read from the disk cache goes along.
    monkeypatch.setattr(rb, "_cached_tile",
                        lambda *_a: _tile((10, 200, 10)))
    assert rb.base_map_dict(scene, tmp_path)["triangles"] == 2 * len(tiles)
    # No tile at all: nothing to take.
    layer.images.clear()
    monkeypatch.setattr(rb, "_cached_tile", lambda *_a: None)
    assert rb.base_map_dict(scene, tmp_path) is None
    assert "backdrop" not in json.loads(
        rb.write_job(scene, _Eye((0, 0, 50), (0, 0, 0)), tmp_path / "w")
        .read_text())


def test_a_large_map_goes_in_mosaics_no_larger_than_the_limit(tmp_path):
    scene = _map_scene(radius=200.0)
    tiles = scene.tile_layer.flat_tiles(scene.georef)
    assert len(tiles) > 4
    ground = rb.base_map_dict(scene, tmp_path, limit=512)
    assert len(ground["materials"]) > 1
    assert sum(m["count"] for m in ground["materials"]) == 2 * len(tiles)
    start = 0
    for m in ground["materials"]:
        assert m["start"] == start
        start += m["count"]
        picture = QImage(m["texture"])
        assert max(picture.width(), picture.height()) <= 512


def test_far_from_the_camera_the_map_sits_lower():
    """From 500 m a map 1 cm under the orthophoto fought it in EEVEE, and
    the ground 2 mm under the map (plaza, 05-12): the gap grows with the
    distance, still under a pixel there; nothing without a camera."""
    cam = {"eye": [0.0, 0.0, 300.0], "near": 0.1, "far": 1e5,
           "perspective": True}
    near, far = rb.depth_gaps(cam, [[0, 0, 0], [400, 0, 0]])
    assert near < far and far > 0.1
    assert far < 2 * 500 * 0.47 / 540           # under a pixel of 540 rows
    assert rb.depth_gaps(None, [[0, 0, 0]]).tolist() == [0.0]
    flat = dict(cam, perspective=False)
    assert rb.depth_gaps(flat, [[0, 0, 0], [400, 0, 0]]).tolist() == [
        pytest.approx(1e5 * rb.DEPTH_STEP)] * 2
    # Right under the camera, the least drop; 500 m away, the gap there.
    lowered = rb._lowered([[0, 0, 290], [400, 0, 0]], cam)
    assert lowered[0, 2] == pytest.approx(290 - rb.MAP_DROP, abs=1e-4)
    assert lowered[1, 2] == pytest.approx(-rb.BACKDROP_DROP - far, abs=1e-5)


# ---- The 3D terrain -------------------------------------------------------------

def test_the_3d_terrain_goes_with_its_relief_and_mosaic(tmp_path):
    scene = _terrain_scene()
    terrain = scene.terrain
    around = rb.backdrop_dict(scene, tmp_path)
    # The terrain replaces the flat map, as in the view.
    (ground,) = around["maps"]
    assert ground["name"] == "IngeTrazo terrain"
    assert ground["opacity"] == 1.0
    pos, uv, tri = _arrays(ground)
    assert len(pos) == len(terrain.vertices)
    assert len(tri) == len(terrain.triangles) == ground["triangles"]
    for i in (0, len(pos) // 2, len(pos) - 1):
        v = terrain.vertices[i]
        assert pos[i] == pytest.approx([v.x(), v.y(), v.z() - rb.MAP_DROP],
                                       abs=1e-3)
        assert uv[i] == pytest.approx([terrain.uvs[i][0],
                                       1.0 - terrain.uvs[i][1]], abs=1e-6)
    # The relief: 12 m from the west edge to the east one.
    assert float(pos[:, 2].max() - pos[:, 2].min()) == pytest.approx(12.0,
                                                                     abs=0.01)
    assert around["low"] == pytest.approx(float(pos[:, 2].min()), abs=1e-5)
    texture = ground["materials"][0]["texture"]
    picture = QImage(texture)
    c = picture.pixelColor(picture.width() // 2, picture.height() // 2)
    assert abs(c.red() - ORANGE[0]) < 12 and abs(c.blue() - ORANGE[2]) < 12


def test_a_hidden_terrain_leaves_the_flat_map(tmp_path):
    scene = _terrain_scene()
    scene.terrain.visible = False
    (ground,) = rb.backdrop_dict(scene, tmp_path)["maps"]
    assert ground["name"] == "IngeTrazo base map"
    scene.tile_layer.visible = False
    assert rb.backdrop_dict(scene, tmp_path) is None
    assert not rb.has_backdrop(scene)
    scene.terrain.visible = True
    assert rb.has_backdrop(scene)


# ---- With the map off, the job is as it always was ------------------------------

def _job_text(scene, work):
    rb.write_job(scene, _Eye((3, -8, 5), (0, 0, 0)), work, engine="cycles")
    return (work / "job.json").read_text()


def test_with_the_map_off_the_job_does_not_change(tmp_path):
    scene = _map_scene()
    scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    work = tmp_path / "w"
    layer = scene.tile_layer
    scene.tile_layer = None
    before = _job_text(scene, work)
    assert "backdrop" not in json.loads(before)
    scene.tile_layer = layer
    layer.visible = False
    assert _job_text(scene, work) == before
    # The map without a datum is not drawn either (the sun moves with the
    # datum, so only the backdrop is compared).
    layer.visible = True
    datum, scene.georef = scene.georef, None
    assert "backdrop" not in json.loads(_job_text(scene, work))
    scene.georef = datum
    # The dialog's switch off leaves the map out too.
    rb.write_job(scene, _Eye((3, -8, 5), (0, 0, 0)), work, engine="cycles",
                 backdrop=False)
    assert (work / "job.json").read_text() == before
    # And on, it goes.
    assert "maps" in json.loads(_job_text(scene, work))["backdrop"]


def test_a_survey_without_the_map_has_no_maps_key(tmp_path):
    from georef.photomesh import PhotoMaterial, PhotoMesh
    scene = Scene()
    verts = np.array([[-2, -2, 0.0], [2, -2, 0.0], [2, 2, 0.0],
                      [-2, 2, 0.0]], dtype=np.float32)
    uvs = np.array([[0, 1], [1, 1], [1, 0], [0, 0]], dtype=np.float32)
    tris = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.uint32)
    scene.photo_mesh = PhotoMesh(verts, uvs, tris,
                                 [PhotoMaterial("m0", None, 0, 2)])
    scene.photo_mesh.images = {}
    around = rb.backdrop_dict(scene, tmp_path)
    assert set(around) == {"images", "survey", "low", "sun_share",
                           "day_curve"}


# ---- In Blender: the mosaic's colour in the picture ------------------------------

def _render(job):
    run = subprocess.run(rb.command(rb.find_blender(), job),
                         capture_output=True, text=True, env=rb.clean_env(),
                         timeout=600)
    assert run.returncode == 0, run.stdout[-2000:]
    assert "INGETRAZO done" in run.stdout, run.stdout[-2000:]
    return run.stdout, QImage(str(job.parent / "render.png"))


@pytest.mark.slow
@needs_blender
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
@pytest.mark.parametrize("kind", ["flat", "terrain"])
def test_the_map_shows_in_the_render(tmp_path, engine, kind):
    scene = _terrain_scene() if kind == "terrain" else _map_scene(
        colour=ORANGE)
    job = rb.write_job(scene, _Eye((0, 0, 40), (0, 0, 0)), tmp_path / "w",
                       engine=engine, quality=0, width=96, height=96)
    out, img = _render(job)
    assert "INGETRAZO backdrop 1" in out
    for fx, fy in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.7)):
        c = img.pixelColor(int(fx * img.width()), int(fy * img.height()))
        # Orange: red well over green well over blue (the grey ground
        # under it would be red = green = blue).
        assert c.red() > c.green() + 30 > c.blue() + 50, (fx, fy, c.name())


# ---- Render Studio ----------------------------------------------------------------

def _studio():
    import importlib
    from core import extensions
    from core.paths import app_root
    extensions.discover_plugins([app_root() / "plugins"])
    return importlib.import_module("ingetrazo_plugin_render_studio.panel")


@pytest.mark.usefixtures("vendored_extensions")
def test_render_studio_takes_the_map_and_keeps_its_ground_under_it(
        tmp_path, monkeypatch):
    panel = _studio()
    scene = _map_scene(colour=ORANGE)
    scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    job, _script = panel.write_studio_job(
        scene, _Eye((0, 0, 40), (0, 0, 0)), tmp_path / "a", "clear", {},
        engine="eevee", quality=0, width=64, height=64)
    data = json.loads(job.read_text())
    (ground,) = data["backdrop"]["maps"]
    assert ground["name"] == "IngeTrazo base map"
    assert data["ground"]["z"] < data["backdrop"]["low"]
    # With a proxy out of the file it sets the ground again at the
    # model's foot: still under the map, never over it.
    from contextlib import nullcontext
    stand_in = object()
    monkeypatch.setattr(panel.proxies, "job_block",
                        lambda *_a, **_k: ([{"name": "x"}], []))
    monkeypatch.setattr(panel.proxies, "shown_proxies",
                        lambda _scene: [stand_in])
    monkeypatch.setattr(panel.proxies, "left_out",
                        lambda _groups: nullcontext())
    job, _script = panel.write_studio_job(
        scene, _Eye((0, 0, 40), (0, 0, 0)), tmp_path / "b", "clear", {},
        engine="eevee", quality=0, width=64, height=64)
    data = json.loads(job.read_text())
    assert data["ground"]["z"] < data["backdrop"]["low"]


@pytest.mark.slow
@needs_blender
@pytest.mark.parametrize("engine", ["eevee", "cycles"])
def test_from_far_the_orthophoto_stays_over_the_map(tmp_path, engine):
    """The plaza from 500 m: EEVEE showed the map through the orthophoto
    1 cm above it, and the grey ground through the map."""
    from core.image_plane import ImagePlane
    scene = _map_scene(radius=250.0, zoom=17, colour=ORANGE)
    picture = QImage(64, 64, QImage.Format_RGB32)
    picture.fill(QColor(30, 60, 220))
    picture.save(str(tmp_path / "ortho.png"))
    scene.image_planes.append(ImagePlane(str(tmp_path / "ortho.png"),
                                         V(-100, -100, 0), V(200, 0, 0),
                                         V(0, 200, 0)))
    job = rb.write_job(scene, _Eye((0, -420, 300), (0, 0, 0), fov=50.0,
                                   up=(0, 0, 1)),
                       tmp_path / "w", engine=engine, quality=0, width=240,
                       height=160)
    _out, img = _render(job)
    blue = orange = 0
    for fx in (0.42, 0.5, 0.58):
        for fy in (0.42, 0.5, 0.58):              # on the orthophoto
            c = img.pixelColor(int(fx * img.width()), int(fy * img.height()))
            blue += c.blue() > c.red() + 40
    for fx, fy in ((0.1, 0.9), (0.9, 0.9), (0.5, 0.95)):   # on the map
        c = img.pixelColor(int(fx * img.width()), int(fy * img.height()))
        orange += c.red() > c.blue() + 50
    assert blue == 9 and orange == 3, (blue, orange)
