# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Point clouds placed by Move, Rotate and Scale, and their snap switch
(#1920).

A cloud's points never change: ``PointCloud.xform`` places them, the GPU
draws them through it and the snap, the click and the cut test go through
the same matrix. Saved only when it is not the identity; a damaged one reads
as no placement at all.

What protects a scan is its LAYER: the import puts it on the point-cloud
layer, created locked, so no click selects it and no tool moves it — even
one still in the selection — until the layer is unlocked; its points snap
all the same. The tools act on a selected cloud only."""
from __future__ import annotations

import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.history import (AddPointCloudCommand, History,  # noqa: E402
                          RemovePointCloudsCommand,
                          SetPointCloudDisplayCommand,
                          TransformPointCloudsCommand)
from core.layers import POINT_CLOUD_LAYER, Layer  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests.test_edge_rendering import cube_viewport  # noqa: E402,F401
from tests.test_point_clouds import _grid, _top_view_mvp  # noqa: E402
from tools.base import ToolContext  # noqa: E402

_app = QApplication.instance() or QApplication([])


def V(x, y, z=0.0):
    return QVector3D(float(x), float(y), float(z))


def _turn_and_shift(deg=30.0, shift=(100.0, -20.0, 3.0)):
    """A placement no one would type: a turn about Z, then a shift."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    m = np.eye(4)
    m[:2, :2] = ((c, -s), (s, c))
    m[:3, 3] = shift
    return m


def _cloud(points=None):
    pts = _grid(5) if points is None else np.asarray(points, np.float64)
    return pc.PointCloud(pts)


def _on_cloud_layer(scene, cloud, locked=True):
    """``cloud`` on the point-cloud layer, made ``locked`` or not (or as it
    already is, when the scene has the layer)."""
    if scene.layer(POINT_CLOUD_LAYER) is None:
        scene.layers.append(Layer(POINT_CLOUD_LAYER, locked=locked))
    cloud.layer = POINT_CLOUD_LAYER
    return scene.layer(POINT_CLOUD_LAYER)


@pytest.fixture(autouse=True)
def _snap_switches_back_on():
    from core.snap import set_snap_toggle_enabled
    yield
    set_snap_toggle_enabled("point_cloud", True)


# ---- The placement ------------------------------------------------------------

def test_a_new_cloud_is_unplaced():
    cloud = pc.PointCloud(_grid(3))
    assert np.array_equal(cloud.xform, np.eye(4)) and not cloud.transformed


def test_world_bounds_are_the_box_of_the_placed_corners():
    cloud = _cloud()
    lo0, hi0 = cloud.bounds()
    cloud.xform = _turn_and_shift()
    lo, hi = cloud.world_bounds()
    corners = cloud.world_corners()
    assert np.allclose(lo, corners.min(axis=0))
    assert np.allclose(hi, corners.max(axis=0))
    # Every point placed lies in the box; the stored box did not move.
    world = cloud.to_world(cloud.positions)
    assert (world >= lo - 1e-9).all() and (world <= hi + 1e-9).all()
    assert np.array_equal(cloud.bounds()[0], lo0)
    assert np.array_equal(cloud.bounds()[1], hi0)
    # A turned square: its placed box is wider than the square itself.
    assert hi[0] - lo[0] > hi0[0] - lo0[0] + 0.5


def test_an_empty_cloud_has_no_world_bounds():
    cloud = pc.PointCloud(np.zeros((0, 3)))
    assert cloud.world_bounds() == (None, None)


# ---- The document ------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["auto", "json"])
def test_placement_and_layer_lock_survive_save_and_open(tmp_path, fmt):
    scene = Scene()
    moved = _cloud()
    moved.xform = _turn_and_shift() @ np.diag([2.0, 2.0, -1.0, 1.0])
    still = _cloud()
    _on_cloud_layer(scene, still, locked=True)
    scene.point_clouds.extend([moved, still])
    path = tmp_path / "nubes.igz"
    igz.save_scene(scene, path, fmt=fmt)
    back = Scene()
    igz.load_into(back, path)
    got_moved, got_still = back.point_clouds
    assert np.array_equal(got_moved.xform, moved.xform)
    assert np.array_equal(got_still.xform, np.eye(4))
    # The protection is the layer's, saved with the layer.
    assert got_still.layer == POINT_CLOUD_LAYER
    assert back.layer(POINT_CLOUD_LAYER).locked
    assert not back.entity_selectable(got_still)
    assert back.entity_selectable(got_moved)


def test_only_what_differs_from_the_default_is_written():
    plain = _cloud()
    placed = _cloud()
    placed.xform = _turn_and_shift()
    meta, _blobs = pc.pack_clouds([plain, placed])
    assert "xform" not in meta[0]
    assert len(meta[1]["xform"]) == 16
    # No lock of the cloud's own: a layer keeps that.
    assert "locked" not in meta[0] and "locked" not in meta[1]
    # Column-major, as a group's placement in the same file.
    assert meta[1]["xform"][12:15] == [100.0, -20.0, 3.0]


def test_the_pack_key_ignores_the_placement():
    """Moving a scan must not re-write its millions of points."""
    cloud = _cloud()
    key = pc._pack_key(cloud)
    cloud.xform = _turn_and_shift()
    assert pc._pack_key(cloud) == key


def _round_trip_meta(cloud, **entry):
    meta, blobs = pc.pack_clouds([cloud])
    meta[0].pop("xform", None)
    meta[0].update(entry)
    return pc.unpack_clouds(meta, lambda member: blobs[member])


def test_an_older_file_reads_unplaced():
    cloud = _cloud()
    cloud.xform = _turn_and_shift()
    (got,) = _round_trip_meta(cloud)
    assert np.array_equal(got.xform, np.eye(4))


@pytest.mark.parametrize("raw", [
    [1.0] * 15,                                    # one short
    [1.0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, float("nan")],
    [0.0] * 15 + [1.0],                            # singular
    "identity",                                    # not numbers at all
    [1, 0, 0, 0.5, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],   # projective
    [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, float("inf")],
])
def test_a_damaged_placement_reads_as_none(raw):
    (got,) = _round_trip_meta(_cloud(), xform=raw)
    assert np.array_equal(got.xform, np.eye(4))


def test_a_mirrored_placement_is_kept():
    m = np.diag([1.0, -1.0, 1.0, 1.0])
    (got,) = _round_trip_meta(_cloud(), xform=list(m.ravel(order="F")))
    assert np.array_equal(got.xform, m)


# ---- The command -------------------------------------------------------------

def _placed(cloud, local):
    return cloud.to_world(np.asarray([local], np.float64))[0]


@pytest.mark.parametrize("make, expect", [
    (lambda: TransformPointCloudsCommand.translation(V(1, 2, 3)),
     (2.0, 2.0, 3.0)),
    (lambda: TransformPointCloudsCommand.rotation(V(0, 0, 0), V(0, 0, 1),
                                                  90.0),
     (0.0, 1.0, 0.0)),
    (lambda: TransformPointCloudsCommand.scaling(V(0, 0, 0), 3.0),
     (3.0, 0.0, 0.0)),
    (lambda: TransformPointCloudsCommand.scaling(V(0, 0, 0), (-2.0, 1.0, 1.0)),
     (-2.0, 0.0, 0.0)),
])
def test_transform_is_one_undo_step(make, expect):
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    history.execute(TransformPointCloudsCommand([cloud], make()))
    assert np.allclose(_placed(cloud, (1, 0, 0)), expect, atol=1e-6)
    history.undo()
    assert np.array_equal(cloud.xform, np.eye(4))
    history.redo()
    assert np.allclose(_placed(cloud, (1, 0, 0)), expect, atol=1e-6)


def test_transforms_compose_in_front_of_the_placement():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(V(5, 0, 0))))
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.rotation(V(0, 0, 0), V(0, 0, 1),
                                                      90.0)))
    # Moved to x = 5 first, then swung about the origin: onto the y axis.
    assert np.allclose(_placed(cloud, (0, 0, 0)), (0, 5, 0), atol=1e-6)
    history.undo()
    assert np.allclose(_placed(cloud, (0, 0, 0)), (5, 0, 0), atol=1e-6)


def test_a_moved_cloud_keeps_the_models_caches_but_dirties_the_document():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    geometry, content = scene.geometry_version, scene.content_version
    bounds_key = scene._bounds_key()
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(V(4, 0, 0))))
    assert scene.geometry_version == geometry
    assert scene._bounds_key() == bounds_key
    assert scene.content_version != content       # «save?» on close


def test_elevation_colours_follow_a_tilt_not_a_move():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    cloud.color_mode = "elevation"
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(V(0, 0, 50))))
    assert cloud.elevation_key() is None           # the same colours
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.rotation(V(0, 0, 0), V(0, 0, 1),
                                                      45.0)))
    assert cloud.elevation_key() is None           # a turn about Z neither
    flat = cloud.display_colors().copy()
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.scaling(V(0, 0, 0),
                                                     (1.0, 1.0, -1.0))))
    assert cloud.elevation_key() is not None       # upside down: re-coloured
    assert not np.array_equal(cloud.display_colors(), flat)
    history.undo()
    assert cloud.elevation_key() is None
    assert np.array_equal(cloud.display_colors(), flat)


# ---- Selection: layer, hide, import, remove -------------------------------------

def test_hiding_drops_the_cloud_from_the_selection():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    scene.point_clouds.append(cloud)
    scene.selection.add(cloud)
    history.execute(SetPointCloudDisplayCommand([cloud], visible=False))
    assert cloud not in scene.selection
    history.undo()
    assert cloud in scene.selection
    # No lock of the cloud's own to set: the layer keeps it.
    assert SetPointCloudDisplayCommand([cloud], locked=True).changes == {}


def test_an_import_creates_the_cloud_layer_locked_and_undo_takes_it_back():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    cloud.layer = POINT_CLOUD_LAYER
    history.execute(AddPointCloudCommand(cloud))
    layer = scene.layer(POINT_CLOUD_LAYER)
    assert layer is not None and layer.locked
    assert not scene.entity_selectable(cloud)
    history.undo()
    assert scene.point_clouds == [] and scene.layer(POINT_CLOUD_LAYER) is None
    history.redo()
    assert scene.layer(POINT_CLOUD_LAYER).locked


def test_an_import_leaves_an_existing_cloud_layer_as_the_user_set_it():
    scene = Scene()
    history = History(scene)
    first, second = _cloud(), _cloud()
    first.layer = second.layer = POINT_CLOUD_LAYER
    history.execute(AddPointCloudCommand(first))
    scene.layer(POINT_CLOUD_LAYER).locked = False     # the user unlocks it
    history.execute(AddPointCloudCommand(second))
    assert not scene.layer(POINT_CLOUD_LAYER).locked  # not locked again
    assert scene.entity_selectable(second)
    history.undo()                                    # it made no layer
    assert scene.layer(POINT_CLOUD_LAYER) is not None
    assert not scene.layer(POINT_CLOUD_LAYER).locked


def test_undoing_an_import_or_removing_drops_the_cloud_from_the_selection():
    scene = Scene()
    history = History(scene)
    cloud = _cloud()
    history.execute(AddPointCloudCommand(cloud))
    scene.selection.add(cloud)
    history.undo()
    assert cloud not in scene.selection
    history.redo()
    scene.selection.add(cloud)
    history.execute(RemovePointCloudsCommand([cloud]))
    assert cloud not in scene.selection


def test_zoom_selection_sees_the_placed_cloud():
    scene = Scene()
    cloud = _cloud()
    cloud.xform = _turn_and_shift()
    scene.point_clouds.append(cloud)
    scene.selection.add(cloud)
    lo, hi = scene.selection_bounds()
    wlo, whi = cloud.world_bounds()
    assert np.allclose((lo.x(), lo.y(), lo.z()), wlo)
    assert np.allclose((hi.x(), hi.y(), hi.z()), whi)


# ---- Snap, click and cut through the placement ---------------------------------

def _viewport_double(scene, tool=None):
    """``PointCloudMixin`` + ``SnappingMixin`` on a 200 px plan view of the
    10 m square at (5, 5) — no GL (as in test_point_clouds)."""
    from views.viewport.pointclouds import PointCloudMixin
    from views.viewport.snapping import SnappingMixin
    mvp = _top_view_mvp()

    class _VP(PointCloudMixin, SnappingMixin):
        active_tool = tool

        def __init__(self):
            self.scene = scene
            self.history = History(scene)

        def width(self):
            return 200

        def height(self):
            return 200

        def _np_mvp(self):
            return mvp

        def _world_to_pixel(self, w, mvp_=None):
            v = mvp @ np.array([w.x(), w.y(), w.z(), 1.0])
            return ((v[0] / v[3] * 0.5 + 0.5) * 200,
                    (1 - (v[1] / v[3] * 0.5 + 0.5)) * 200)

        def _nearby_group_edges(self, px, py):
            return []

        def _billboard_snap_edges(self):
            return []

        def _selection_box_points(self, skip=None):
            return []

        # What the Select tool asks before it comes to the cloud.
        def pick_group(self, x, y):
            return None

        def pick_edge(self, x, y):
            return None

        def pick_face(self, x, y):
            return None

        def pick_dimension(self, x, y):
            return None

        def pick_geopath(self, x, y):
            return None

        def update(self):
            pass

    return _VP()


def _one_point_moved_to_the_centre(scene):
    """One scanned point stored at the origin, placed at (5, 5, 0) — the
    middle of the view — by a turn and a shift."""
    cloud = _cloud([[1.0, 0.0, 0.0]])
    m = _turn_and_shift(90.0, (5.0, 4.0, 0.0))     # (1,0,0) → (5, 5, 0)
    cloud.xform = m
    scene.point_clouds.append(cloud)
    return cloud


def test_the_snap_lands_on_the_placed_point():
    scene = Scene()
    _one_point_moved_to_the_centre(scene)
    vp = _viewport_double(scene)
    hit = vp._point_cloud_snap(102, 99)
    assert hit is not None
    assert (hit - V(5, 5, 0)).length() < 1e-6
    # Where the stored point would be, unplaced, there is nothing.
    assert vp._point_cloud_snap(*vp._world_to_pixel(V(1, 0, 0))) is None


def test_the_cloud_being_moved_is_left_out_of_the_snap():
    scene = Scene()
    cloud = _one_point_moved_to_the_centre(scene)

    class _Moving:
        def moving_cloud_ids(self):
            return {id(cloud)}

    assert _viewport_double(scene, _Moving())._point_cloud_snap(100, 100) \
        is None
    assert _viewport_double(scene)._point_cloud_snap(100, 100) is not None


def test_the_switch_off_finds_no_cloud_point():
    from core.snap import set_snap_toggle_enabled
    scene = Scene()
    _one_point_moved_to_the_centre(scene)
    vp = _viewport_double(scene)
    set_snap_toggle_enabled("point_cloud", False)
    assert vp._point_cloud_snap(100, 100) is None
    set_snap_toggle_enabled("point_cloud", True)
    assert vp._point_cloud_snap(100, 100) is not None


def test_the_cut_keeps_the_same_points_in_either_frame():
    """The planes taken into the cloud's frame keep exactly the points the
    world planes keep once placed — what the shader and the snap rely on."""
    from core.section import SectionPlane, cut_planes
    from views.viewport.pointclouds import cloud_clip_vecs, world_cut_rows
    from PySide6.QtGui import QVector4D
    rng = np.random.default_rng(1920)
    local = rng.uniform(-5, 5, size=(400, 3))
    cloud = _cloud(local)
    cloud.xform = (_turn_and_shift(37.0, (3.0, -1.0, 2.0))
                   @ np.diag([1.5, -0.5, 2.0, 1.0]))
    scene = Scene()
    scene.section_planes.append(SectionPlane(V(1, 0.5, 2.5), V(0.3, 0.2, 0.9),
                                             active=True))
    rows = world_cut_rows(cut_planes(scene))
    world = cloud.to_world(cloud.positions)
    by_world = (world @ rows[:, :3].T + rows[:, 3] >= 0).all(axis=1)
    planes = pc.local_planes(rows, cloud.xform)
    by_local = pc.kept_by_planes(cloud.positions, planes, tol=0.0)
    assert 50 < by_world.sum() < 350               # the plane does cut
    assert np.array_equal(by_local, by_world)
    # The shader's vectors are the same planes.
    vecs = cloud_clip_vecs([QVector4D(*map(float, r)) for r in rows], cloud)
    assert np.allclose([(v.x(), v.y(), v.z(), v.w()) for v in vecs],
                       planes, atol=1e-5)


def test_the_snap_skips_what_the_cut_hides_on_a_placed_cloud():
    from core.section import SectionPlane
    scene = Scene()
    # A floor point a pixel off and a roof point right under the cursor,
    # z 0 and z 3, lifted 10 m by the placement.
    cloud = _cloud([[5.05, 5.0, 0.0], [5.0, 5.0, 3.0]])
    cloud.xform = TransformPointCloudsCommand.translation(V(0, 0, 10))
    scene.point_clouds.append(cloud)
    vp = _viewport_double(scene)
    assert vp._point_cloud_snap(100, 100).z() == pytest.approx(13.0)
    # A cut at 11.5 takes away what is above it.
    scene.section_planes.append(SectionPlane(V(0, 0, 11.5), V(0, 0, 1),
                                             active=True))
    assert vp._point_cloud_snap(100, 100).z() == pytest.approx(10.0)


def test_a_click_selects_a_cloud_last_and_never_on_a_locked_layer():
    from tools.select import SelectTool
    scene = Scene()
    cloud = _one_point_moved_to_the_centre(scene)
    layer = _on_cloud_layer(scene, cloud, locked=True)
    vp = _viewport_double(scene)
    tool = SelectTool()

    def click(x, y):
        # What on_click asks: everything _pick finds, then the cloud.
        return tool._pick(vp, x, y) or tool._pick_cloud(vp, x, y)

    assert click(100, 100) is None               # locked: the click goes by
    layer.locked = False                         # unlocked: it is picked
    assert click(100, 100) is cloud
    assert tool._pick(vp, 100, 100) is None      # the hover's pick: never
    assert click(160, 160) is None               # bare sky
    face = scene.mesh.add_face([V(0, 0), V(10, 0), V(10, 10), V(0, 10)])
    vp.pick_face = lambda x, y: face
    assert click(100, 100) is face               # model first
    # A hidden layer: not picked either.
    vp.pick_face = lambda x, y: None
    layer.visible = False
    assert click(100, 100) is None


def test_the_snap_reaches_a_cloud_on_a_locked_layer():
    """A lock protects from editing, not from snapping: the scan the user
    models on sits on a locked layer. A hidden layer takes the snap too."""
    scene = Scene()
    cloud = _one_point_moved_to_the_centre(scene)
    layer = _on_cloud_layer(scene, cloud, locked=True)
    vp = _viewport_double(scene)
    assert vp.pick_point_cloud(100, 100) is None
    hit = vp._point_cloud_snap(100, 100)
    assert hit is not None and (hit - V(5, 5, 0)).length() < 1e-6
    layer.visible = False
    assert vp._point_cloud_snap(100, 100) is None


def test_the_hover_never_marks_a_cloud():
    from tools.select import SelectTool
    scene = Scene()
    _one_point_moved_to_the_centre(scene)
    vp = _viewport_double(scene)
    marked = []
    vp.set_hover = marked.append
    tool = SelectTool()
    tool.on_hover(ToolContext(viewport=vp, world=V(5, 5), screen=QPointF(
        100, 100), modifiers=Qt.NoModifier, snap=None))
    assert marked in ([], [None])


def test_delete_removes_the_selected_cloud_and_undo_brings_it_back():
    from tools.select import erase_entities
    scene = Scene()
    cloud = _one_point_moved_to_the_centre(scene)
    face = scene.mesh.add_face([V(0, 0), V(1, 0), V(1, 1), V(0, 1)])
    scene.selection.update([cloud, face])
    vp = _viewport_double(scene)
    assert erase_entities(vp, list(scene.selection))
    assert scene.point_clouds == [] and not scene.mesh.faces
    vp.history.undo()                               # ONE step for both
    assert scene.point_clouds == [cloud] and scene.mesh.faces


def test_a_selected_cloud_shows_its_placed_box():
    """Twelve sides, in the selection colour, at the PLACED corners; an
    unselected cloud shows none."""
    scene = Scene()
    cloud = _cloud()
    cloud.xform = _turn_and_shift(20.0, (1.0, 1.0, 0.0))
    scene.point_clouds.append(cloud)
    vp = _viewport_double(scene)
    vp._modeling_color = lambda key, default=None: (1.0, 0.5, 0.0)
    vp._clip_segment_front = lambda a, b: (a, b)
    lines = []

    class _Painter:
        def setPen(self, pen):
            pass

        def drawLine(self, a, b):
            lines.append(((a.x(), a.y()), (b.x(), b.y())))

    vp._draw_cloud_outlines(_Painter())
    assert lines == []
    scene.selection.add(cloud)
    vp._draw_cloud_outlines(_Painter())
    assert len(lines) == 12
    corners = {tuple(round(c, 6) for c in vp._world_to_pixel(V(*p)))
               for p in cloud.world_corners()}
    ends = {tuple(round(c, 6) for c in end) for line in lines for end in line}
    assert ends == corners


# ---- The tools -----------------------------------------------------------------

class _ToolVp:
    """What Move, Rotate and Scale touch of a viewport."""

    def __init__(self, scene):
        self.scene = scene
        self.history = History(scene)
        self.flashed = []

    def update(self):
        pass

    def flash_status(self, msg, *a, **k):
        self.flashed.append(msg)

    def pick_edge(self, x, y):
        return None

    def pick_face(self, x, y):
        return None

    def pick_group(self, x, y):
        return None


def _ctx(vp, x, y, z=0.0):
    return ToolContext(viewport=vp, world=V(x, y, z), screen=QPointF(0, 0),
                       modifiers=Qt.NoModifier, snap=None)


def _selected_cloud(layer_locked=None):
    """A scene with one SELECTED cloud — on the default layer, or (with
    ``layer_locked`` given) on the point-cloud layer made so: the case of a
    cloud still selected when its layer gets locked."""
    scene = Scene()
    cloud = _cloud()
    if layer_locked is not None:
        _on_cloud_layer(scene, cloud, locked=layer_locked)
    scene.point_clouds.append(cloud)
    scene.selection.add(cloud)
    return scene, cloud


def test_move_carries_a_selected_cloud_live_and_cancel_puts_it_back():
    from tools.move import MoveTool
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = MoveTool()
    geometry = scene.geometry_version
    tool.on_click(_ctx(vp, 0, 0))
    assert tool.moving_cloud_ids() == {id(cloud)}
    tool.on_hover(_ctx(vp, 2, 1))
    assert np.allclose(cloud.xform[:3, 3], (2, 1, 0))
    tool.on_hover(_ctx(vp, 3, 0))
    assert np.allclose(cloud.xform[:3, 3], (3, 0, 0))
    assert scene.geometry_version == geometry       # no model cache thrown
    tool.on_cancel(vp)
    assert np.array_equal(cloud.xform, np.eye(4))
    assert not vp.history.undo_stack


def test_move_commits_one_undo_step():
    from tools.move import MoveTool
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = MoveTool()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_hover(_ctx(vp, 1, 0))
    tool.on_click(_ctx(vp, 4, 2))
    assert np.allclose(cloud.xform[:3, 3], (4, 2, 0))
    assert len(vp.history.undo_stack) == 1
    vp.history.undo()
    assert np.array_equal(cloud.xform, np.eye(4))


def test_move_leaves_a_cloud_on_a_locked_layer_or_unselected_alone():
    from tools.move import MoveTool
    scene, cloud = _selected_cloud(layer_locked=True)
    vp = _ToolVp(scene)
    tool = MoveTool()
    tool.on_click(_ctx(vp, 0, 0))
    assert tool.moving_cloud_ids() == set()
    tool.on_click(_ctx(vp, 4, 0))
    assert np.array_equal(cloud.xform, np.eye(4))
    assert not vp.history.undo_stack
    # Unlocked but not selected: still left where it is.
    scene.selection.clear()
    scene.layer(POINT_CLOUD_LAYER).locked = False
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 4, 0))
    assert np.array_equal(cloud.xform, np.eye(4))
    # Unlocked and selected: the deliberate step, and it moves.
    scene.selection.add(cloud)
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_click(_ctx(vp, 4, 0))
    assert np.allclose(cloud.xform[:3, 3], (4, 0, 0))


def test_move_carries_the_geometry_but_not_a_cloud_on_a_locked_layer():
    from tools.move import MoveTool
    scene, cloud = _selected_cloud(layer_locked=True)
    face = scene.mesh.add_face([V(0, 0), V(1, 0), V(1, 1), V(0, 1)])
    scene.selection.add(face)
    vp = _ToolVp(scene)
    tool = MoveTool()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_hover(_ctx(vp, 2, 0))
    assert np.array_equal(cloud.xform, np.eye(4))   # not even live
    tool.on_click(_ctx(vp, 2, 0))
    assert min(v.x() for f in scene.mesh.faces for v in f.vertices) == 2.0
    assert np.array_equal(cloud.xform, np.eye(4))


def test_rotate_leaves_a_cloud_on_a_locked_layer_alone():
    from core.i18n import tr
    from tools.rotate import RotateTool
    scene, cloud = _selected_cloud(layer_locked=True)
    vp = _ToolVp(scene)
    tool = RotateTool()
    tool.on_click(_ctx(vp, 0, 0))
    assert tool._clouds == [] and tool.start_point is None
    assert tr("Select (or click) the geometry to rotate first") in vp.flashed
    assert np.array_equal(cloud.xform, np.eye(4))


def test_scale_leaves_a_cloud_on_a_locked_layer_alone():
    from tools.scale import ScaleTool
    scene, cloud = _selected_cloud(layer_locked=True)
    vp = _ToolVp(scene)
    tool = ScaleTool()
    tool.on_activate(vp)
    assert tool._lo is None                          # no box, no grips
    # Beside a face, the box is the face's and the cloud stays put.
    face = scene.mesh.add_face([V(20, 0), V(21, 0), V(21, 1), V(20, 1)])
    scene.selection.add(face)
    scene.version += 1
    tool._refresh_box(vp)
    assert tool._lo.x() == pytest.approx(20.0)
    side = next(g for g in tool._grips if g.mask == (0,))
    tool._grab(vp, side, (0.0, 0.0))
    assert tool._clouds == [] and tool.moving_cloud_ids() == set()
    tool._commit(vp, (2.0, 1.0, 1.0))
    xs = [v.x() for f in scene.mesh.faces for v in f.vertices]
    assert max(xs) - min(xs) == pytest.approx(2.0)  # the face did scale
    assert np.array_equal(cloud.xform, np.eye(4))


def test_a_ctrl_copy_of_a_cloud_says_it_is_not_copied():
    from tools.move import MoveTool
    from core.i18n import tr
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = MoveTool()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_key(vp, Qt.Key_Control, Qt.NoModifier)
    tool.on_click(_ctx(vp, 3, 0))
    assert scene.point_clouds == [cloud]
    assert np.array_equal(cloud.xform, np.eye(4))
    assert tr("Point clouds are not copied") in vp.flashed


def test_move_carries_a_cloud_with_the_geometry_beside_it():
    from tools.move import MoveTool
    scene, cloud = _selected_cloud()
    face = scene.mesh.add_face([V(0, 0), V(1, 0), V(1, 1), V(0, 1)])
    scene.selection.add(face)
    vp = _ToolVp(scene)
    tool = MoveTool()
    tool.on_click(_ctx(vp, 0, 0))
    tool.on_hover(_ctx(vp, 2, 0))
    tool.on_click(_ctx(vp, 2, 0))
    assert np.allclose(cloud.xform[:3, 3], (2, 0, 0))
    assert min(v.x() for f in scene.mesh.faces for v in f.vertices) == 2.0
    vp.history.undo()
    assert np.array_equal(cloud.xform, np.eye(4))
    assert min(v.x() for f in scene.mesh.faces for v in f.vertices) == 0.0


def test_rotate_turns_a_selected_cloud_and_undo_turns_it_back():
    from tools.rotate import RotateTool
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = RotateTool()
    tool._reset()
    tool._clouds = [cloud]
    tool.start_point = V(0, 0, 0)
    tool._axis = lambda: V(0, 0, 1)
    vp.history.execute(tool._make_builder()([90.0]))
    assert np.allclose(_placed(cloud, (1, 0, 0)), (0, 1, 0), atol=1e-6)
    vp.history.undo()
    assert np.array_equal(cloud.xform, np.eye(4))


def test_rotate_preview_is_exact_and_bumps_only_the_view():
    from tools.rotate import RotateTool
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = RotateTool()
    tool._reset()
    tool._clouds = [cloud]
    tool.start_point = V(0, 0, 0)
    tool.ref_point = V(1, 0, 0)
    tool._axis = lambda: V(0, 0, 1)
    assert tool.moving_cloud_ids() == {id(cloud)}
    geometry, view = scene.geometry_version, scene.view_version
    for deg in (10.0, 33.0, 90.0):
        tool._apply_preview(vp, deg)
    assert np.allclose(_placed(cloud, (1, 0, 0)), (0, 1, 0), atol=1e-6)
    assert scene.geometry_version == geometry and scene.view_version > view
    tool._revert_preview(vp)
    assert np.array_equal(cloud.xform, np.eye(4))


def test_scale_boxes_the_placed_cloud_and_scales_it():
    from tools.scale import ScaleTool
    scene, cloud = _selected_cloud()
    cloud.xform = TransformPointCloudsCommand.translation(V(10, 0, 0))
    vp = _ToolVp(scene)
    tool = ScaleTool()
    tool.on_activate(vp)
    lo, hi = cloud.world_bounds()
    assert np.allclose((tool._lo.x(), tool._lo.y(), tool._lo.z()), lo)
    assert np.allclose((tool._hi.x(), tool._hi.y(), tool._hi.z()), hi)
    corner = next(g for g in tool._grips if len(g.mask) == 3)
    tool._grab(vp, corner, (0.0, 0.0))
    assert tool.moving_cloud_ids() == {id(cloud)}
    geometry = scene.geometry_version
    tool._apply_preview(vp, (2.0, 2.0, 2.0))
    assert np.linalg.det(cloud.xform[:3, :3]) == pytest.approx(8.0)
    assert scene.geometry_version == geometry
    tool._revert_preview(vp)
    assert np.array_equal(cloud.xform,
                          TransformPointCloudsCommand.translation(V(10, 0, 0)))
    tool._commit(vp, (2.0, 2.0, 2.0))
    lo2, hi2 = cloud.world_bounds()
    assert np.allclose(hi2 - lo2, 2 * (hi - lo))
    vp.history.undo()
    assert np.allclose(cloud.world_bounds()[0], lo)


def test_scale_mirrors_a_cloud_but_refuses_zero():
    from tools.scale import ScaleTool
    scene, cloud = _selected_cloud()
    vp = _ToolVp(scene)
    tool = ScaleTool()
    tool.on_activate(vp)
    face_grip = next(g for g in tool._grips if g.mask == (0,))
    tool._grab(vp, face_grip, (0.0, 0.0))
    assert tool._typed_factors(0.0, absolute=False) is None
    assert tool._typed_factors(-1.0, absolute=False) == (-1.0, 1.0, 1.0)
    tool._commit(vp, (-1.0, 1.0, 1.0))
    assert np.linalg.det(cloud.xform[:3, :3]) == pytest.approx(-1.0)


# ---- The window ----------------------------------------------------------------

@pytest.fixture
def window():
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    yield w
    w._saved_version = w.viewport.scene.version   # no «save?» box
    w.close()


def _window_with_a_selected_cloud(window):
    scene = window.viewport.scene
    cloud = _cloud()
    window.viewport.history.execute(AddPointCloudCommand(cloud))
    face = scene.mesh.add_face([V(20, 0), V(21, 0), V(21, 1), V(20, 1)])
    scene.selection.update([cloud, face])
    scene.version += 1
    return scene, cloud


def test_the_windows_commands_take_a_cloud_in_the_selection(window):
    """Hide, Flip, Make Group, Copy, Select All, Invert and Zoom Selection
    leave the cloud as it is, and none of them stumbles on it."""
    from views.tray import EntityInfoPanel
    scene, cloud = _window_with_a_selected_cloud(window)
    _app.processEvents()
    window.findChild(EntityInfoPanel).refresh()
    window._on_zoom_selection()
    window._on_hide()
    assert cloud.visible
    scene.selection.clear()
    scene.selection.add(cloud)
    window._on_flip_along("x")
    window.viewport.copy_selection()
    assert np.array_equal(cloud.xform, np.eye(4))
    window._on_make_group()
    assert scene.point_clouds == [cloud]
    window._on_select_all()
    window._on_invert_selection()
    window._on_select_all()
    assert cloud not in scene.selection
    scene.select([cloud])                           # as a click puts it
    _app.processEvents()
    window.findChild(EntityInfoPanel).refresh()


def test_delete_in_the_window_removes_the_selected_cloud(window):
    scene, cloud = _window_with_a_selected_cloud(window)
    window._on_delete_selection()
    assert scene.point_clouds == []
    window.viewport.history.undo()
    assert scene.point_clouds == [cloud]


def _scan_file(tmp_path, name="scan.xyz"):
    path = tmp_path / name
    path.write_text("0 0 0\n1 0 0\n0 1 0\n1 1 0.5\n", encoding="utf-8")
    return path


def test_the_import_puts_the_cloud_on_its_layer_made_locked(window, tmp_path):
    scene = window.viewport.scene
    assert scene.layer(POINT_CLOUD_LAYER) is None
    assert window.import_point_cloud(_scan_file(tmp_path))
    (cloud,) = scene.point_clouds
    assert cloud.layer == POINT_CLOUD_LAYER
    assert scene.layer(POINT_CLOUD_LAYER).locked
    assert not scene.entity_selectable(cloud)
    window.viewport.history.undo()                  # the import, whole
    assert scene.point_clouds == [] and scene.layer(POINT_CLOUD_LAYER) is None


def test_a_second_import_keeps_the_unlocked_layer_unlocked(window, tmp_path):
    scene = window.viewport.scene
    panel = window.layers_dock.panel
    assert window.import_point_cloud(_scan_file(tmp_path, "a.xyz"))
    panel.set_locked([POINT_CLOUD_LAYER], False)
    assert window.import_point_cloud(_scan_file(tmp_path, "b.xyz"))
    first, second = scene.point_clouds
    assert first.layer == second.layer == POINT_CLOUD_LAYER
    assert not scene.layer(POINT_CLOUD_LAYER).locked
    assert scene.entity_selectable(second)
    window.viewport.history.undo()                  # the second import
    assert scene.point_clouds == [first]
    assert not scene.layer(POINT_CLOUD_LAYER).locked


def test_locking_the_layer_drops_a_selected_cloud_as_it_drops_a_group(window):
    """The Layers panel takes what a lock makes unselectable out of the
    selection — a group, and a cloud the same way."""
    from core.group import Group
    from core.mesh import Mesh
    scene = window.viewport.scene
    panel = window.layers_dock.panel
    cloud = _cloud()
    cloud.layer = POINT_CLOUD_LAYER
    window.viewport.history.execute(AddPointCloudCommand(cloud))
    panel.set_locked([POINT_CLOUD_LAYER], False)
    group = Group(Mesh(), name="caja")
    group.layer = POINT_CLOUD_LAYER
    scene.groups.append(group)
    scene.selection.update([cloud, group])
    panel.set_locked([POINT_CLOUD_LAYER], True)
    assert group not in scene.selection and cloud not in scene.selection


def test_the_tray_snap_box_and_the_inference_menu_are_one_switch(window):
    from core.snap import snap_toggle_enabled
    base_map = window.georef_tray.base_map
    _window_with_a_selected_cloud(window)
    base_map.sync_point_clouds()
    assert base_map._cloud_snap.isChecked()
    base_map._cloud_snap.setChecked(False)
    assert not snap_toggle_enabled("point_cloud")
    window._on_inference_toggled("point_cloud", True)
    assert snap_toggle_enabled("point_cloud")
    assert base_map._cloud_snap.isChecked()


def test_a_right_click_selects_a_cloud_only_on_an_unlocked_layer(window):
    vp = window.viewport
    scene = vp.scene
    cloud = _cloud([[0.0, 0.0, 0.0]])
    cloud.layer = POINT_CLOUD_LAYER
    vp.history.execute(AddPointCloudCommand(cloud))   # the layer, locked
    vp.camera.set_view("top")
    vp.camera.fit_to(V(-1, -1, -0.1), V(1, 1, 0.1))
    scene.clear_selection()
    x, y = vp._world_to_pixel(V(0, 0, 0))
    assert vp._context_pick(x + 2, y) is None
    assert cloud not in scene.selection
    window.layers_dock.panel.set_locked([POINT_CLOUD_LAYER], False)
    assert vp._context_pick(x + 2, y) is cloud
    assert cloud in scene.selection


def test_the_extents_reach_the_placed_cloud(window):
    scene, cloud = _window_with_a_selected_cloud(window)
    window.viewport.history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(V(500, 0, 0))))
    lo, hi = window._point_cloud_bounds()
    assert lo.x() == pytest.approx(500.0) and hi.x() == pytest.approx(504.0)


# ---- Drawn on screen (native OpenGL only) ---------------------------------------

def test_a_placed_cloud_is_drawn_where_it_is_and_cut_there(cube_viewport):  # noqa: F811
    """Red points stored 5 m east and 3 m down, placed back at the centre:
    drawn at the centre, and gone once a cut takes away what is above
    z = -0.5 — the cut acting on the PLACED points, not the stored ones."""
    from PySide6.QtGui import QImage
    from core.section import SectionPlane
    vp = cube_viewport
    scene = vp.scene
    scene.mesh.clear()
    xyz = _grid(30) / 29.0 * 2.0 - np.array([1.0, 1.0, 0.0])
    xyz[:, 2] = 0.0
    xyz += (5.0, 0.0, -3.0)
    rgb = np.tile(np.array([[255, 0, 0]], dtype=np.uint8), (len(xyz), 1))
    cloud = pc.PointCloud(xyz, rgb)
    cloud.point_size = 6.0
    scene.point_clouds.append(cloud)
    vp.history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(V(-5, 0, 3))))
    vp.camera.set_view("top")
    vp.camera.fit_to(QVector3D(-1.2, -1.2, -0.1), QVector3D(1.2, 1.2, 0.1))
    scene.version += 1

    def red_in_centre():
        image = vp.render_image(300, 250, overlays=False).convertToFormat(
            QImage.Format_RGBA8888)
        px = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
            (250, image.bytesPerLine() // 4, 4))[:, :300, :3]
        block = px[110:140, 135:165].reshape(-1, 3).astype(int)
        return bool((np.abs(block - (255, 0, 0)).sum(axis=1) < 40).any())

    assert red_in_centre()
    plane = SectionPlane(QVector3D(0, 0, -0.5), QVector3D(0, 0, 1),
                         active=True, hidden=True)
    scene.section_planes.append(plane)
    scene.version += 1
    assert not red_in_centre()            # stored at z = -3: kept, if wrong
    plane.point = QVector3D(0, 0, 0.5)
    scene.version += 1
    assert red_in_centre()                # stored at z = -3: also kept
