# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A group's own section cut on a sheet (#1776, the sheets' half).

A plane placed inside a group cuts that group alone. The viewport has drawn
it since #1783; a sheet's hidden-line drawing now cuts it too — with its
cut's thick outline, its poché and its cap — and the model's cut through a
cut group comes out closed, clipped by the group's planes, with the line
where the two cuts meet.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.camera import OrbitCamera  # noqa: E402
from core.composition import MarcoVista, apply_frame_camera  # noqa: E402
from core.group import Group  # noqa: E402
from core.hlr import (KIND_CUT, GroupPart, HlrGeometry,  # noqa: E402
                      collect_geometry, hlr_drawing, hlr_perspective)
from core.history import PlaceSectionPlaneCommand  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.section import SectionPlane  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _box(x0, y0, z0, x1, y1, z1) -> Mesh:
    m = Mesh()
    m.add_face([V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0)])
    m.add_face([V(x0, y0, z1), V(x1, y0, z1), V(x1, y1, z1), V(x0, y1, z1)])
    m.add_face([V(x0, y0, z0), V(x1, y0, z0), V(x1, y0, z1), V(x0, y0, z1)])
    m.add_face([V(x0, y1, z0), V(x1, y1, z0), V(x1, y1, z1), V(x0, y1, z1)])
    m.add_face([V(x0, y0, z0), V(x0, y1, z0), V(x0, y1, z1), V(x0, y0, z1)])
    m.add_face([V(x1, y0, z0), V(x1, y1, z0), V(x1, y1, z1), V(x1, y0, z1)])
    return m


def _scene():
    """Group 1 at x 0..2 and group 2 at x 4..6, 2 m cubes; group 1 cut by
    its own plane at y = 1, which hides the half nearer a front view."""
    sc = Scene()
    g1 = Group(_box(0, 0, 0, 2, 2, 2), name="Grupo 1")
    g2 = Group(_box(4, 0, 0, 6, 2, 2), name="Grupo 2")
    sc.groups.extend([g1, g2])
    sc.version += 1
    own = SectionPlane(V(0, 1, 0), V(0, -1, 0))
    own.owner = g1.uid
    PlaceSectionPlaneCommand(own).do(sc)
    return sc, g1, g2, own


def _model_plane(sc, z=1.0):
    """The model's cut: a plan at ``z``, hiding what is above."""
    sp = SectionPlane(V(0, 0, z), V(0, 0, 1))
    PlaceSectionPlaneCommand(sp).do(sc)
    sc.set_active_section(sp)
    return sp


def _front(sc):
    cam = OrbitCamera()
    apply_frame_camera(cam, MarcoVista(view_key="std:front", scale_n=100.0,
                                       w_mm=100.0, h_mm=100.0),
                       saved_view=None, scene=sc)
    return cam


def _cuts(d):
    return np.asarray(d.world)[np.asarray(d.kinds) == KIND_CUT]


def test_collecting_sets_a_cut_group_apart_whole():
    sc, g1, g2, own = _scene()
    parts: list = []
    tris, _hard, _soft = collect_geometry(sc, parts=parts)
    assert len(parts) == 1 and parts[0].planes == (own,)
    # The rest is group 2 alone; group 1 comes whole in its part.
    assert all(min(p[0] for p in t) >= 4.0 for t in tris)
    xs = [p[0] for t in parts[0][0] for p in t]
    ys = [p[1] for t in parts[0][0] for p in t]
    assert max(xs) <= 2.0 and min(ys) == 0.0
    # Asked for nothing apart, everything comes as before.
    assert len(collect_geometry(sc)[0]) == len(tris) + len(parts[0][0])


def test_a_sheet_cuts_the_group_alone_with_its_outline_and_fill():
    sc, g1, g2, own = _scene()
    d = hlr_drawing(sc, _front(sc))
    cut = _cuts(d)
    assert len(cut), "the group's cut has no thick outline"
    # On its plane, inside group 1, nowhere near group 2.
    assert np.allclose(cut[:, :, 1], 1.0)
    assert cut[:, :, 0].max() <= 2.0 + 1e-9
    assert len(d.loops) == 1
    # Without the plane: no cut at all.
    own.active = False
    sc.version += 1
    d = hlr_drawing(sc, _front(sc))
    assert not len(_cuts(d)) and not d.loops


def test_the_models_cut_through_a_cut_group_is_closed():
    """B and D at once (the viewport's bug of Etapa 2): the model's ring
    through group 1 is taken whole and clipped by group 1's plane — closed,
    so it is filled; and the corner where the two cuts meet is inked."""
    sc, g1, g2, own = _scene()
    _model_plane(sc)
    d = hlr_drawing(sc, _front(sc))
    # Group 1's own ring (below z = 1) + the model's through group 1 and
    # through group 2.
    assert len(d.loops) == 3
    cut = _cuts(d)
    corner = [s for s in cut
              if np.allclose(s[:, 1], 1.0) and np.allclose(s[:, 2], 1.0)]
    assert corner, "no line where the group's cut meets the model's"
    # Group 2 is cut by the model alone: its cut runs its whole depth.
    g2_plan = [s for s in cut if s[:, 0].min() >= 4.0 - 1e-9
               and np.allclose(s[:, 2], 1.0)]
    assert min(s[:, 1].min() for s in g2_plan) <= 1e-9


def test_layers_tag_the_groups_cut_with_its_layer():
    sc, g1, g2, own = _scene()
    g1.layer = "Muros"
    d = hlr_drawing(sc, _front(sc), layers=True)
    assert list(d.loop_layers) == ["Muros"]
    tags = np.asarray(d.layers)[np.asarray(d.kinds) == KIND_CUT]
    assert set(tags.tolist()) == {"Muros"}


def test_arrays_with_parts_draw_as_the_walk_does():
    """The viewport's fast arrays bring the cut groups beside them
    (HlrGeometry): rows marked as a cut group's are dropped, its part is
    drawn whole and cut."""
    sc, g1, g2, own = _scene()
    parts: list = []
    tris, hard, soft = collect_geometry(sc, parts=parts)
    part = parts[0]
    arrays = (np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3),
              np.asarray(hard, dtype=np.float64).reshape(-1, 2, 3),
              np.empty((0, 2, 3)), np.empty((0, 2, 3)))
    # A clipped copy of group 1 among the rows, as the viewport keeps it:
    # it must not draw.
    junk = np.array([[[0, 1.5, 0], [2, 1.5, 0], [2, 1.5, 2]]], dtype=float)
    arrays = (np.concatenate([arrays[0], junk]),) + arrays[1:]
    rows = (np.r_[np.zeros(len(tris), bool), True],
            np.zeros(len(hard), bool), np.zeros(0, bool))
    as_arrays = GroupPart(
        np.asarray(part[0], dtype=np.float64).reshape(-1, 3, 3),
        np.asarray(part[1], dtype=np.float64).reshape(-1, 2, 3),
        np.empty((0, 2, 3)), np.empty((0, 2, 3)), None, None, None,
        part.planes)
    geo = HlrGeometry(arrays, group_parts=[as_arrays], cut_rows=rows)
    cam = _front(sc)
    fast = hlr_drawing(sc, cam, geometry=geo)
    slow = hlr_drawing(sc, cam)
    assert len(fast.loops) == len(slow.loops) == 1
    assert np.isclose(np.ptp(_cuts(fast)[:, :, 0]), np.ptp(_cuts(slow)[:, :, 0]))
    # The tuple still reads as the four arrays, junk row included.
    assert len(geo) == 4 and len(geo[0]) == len(tris) + 1


def test_a_perspective_sheet_cuts_the_group_too():
    sc, g1, g2, own = _scene()
    cam = _front(sc)
    cam.perspective = True
    cut = hlr_perspective(sc, cam)
    own.active = False
    sc.version += 1
    whole = hlr_perspective(sc, cam)
    assert len(cut) and not np.array_equal(np.asarray(cut),
                                           np.asarray(whole))


# ---- From the viewport's arrays ----------------------------------------------

def _window_with_cut():
    from views.main_window import MainWindow
    win = MainWindow()
    sc = win.viewport.scene
    g1 = Group(_box(0, 0, 0, 2, 2, 2), name="Grupo 1")
    g2 = Group(_box(4, 0, 0, 6, 2, 2), name="Grupo 2")
    sc.groups.extend([g1, g2])
    sc.version += 1
    own = SectionPlane(V(0, 1, 0), V(0, -1, 0))
    own.owner = g1.uid
    PlaceSectionPlaneCommand(own).do(sc)
    sc.version += 1
    return win, sc, g1, own


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_the_viewports_arrays_bring_the_cut_group_whole():
    win, sc, g1, own = _window_with_cut()
    try:
        vp = win.viewport
        cam = _front(sc)
        for tags in (False, True):
            geo = vp.hlr_geometry(tags=tags)
            assert isinstance(geo, HlrGeometry) and len(geo.group_parts) == 1
            # The rows still hold group 1 cut, as the viewport draws it.
            assert min(t[:, 1].min() for t in np.asarray(geo[0])
                       if t[:, 0].max() <= 2.0) >= 1.0 - 1e-6
            d = hlr_drawing(sc, cam, geometry=geo, layers=tags)
            assert len(d.loops) == 1
            assert np.allclose(_cuts(d)[:, :, 1], 1.0)
        geo = vp.hlr_geometry_now()
        assert isinstance(geo, HlrGeometry)
        assert len(hlr_drawing(sc, cam, geometry=geo).loops) == 1
        # No group cut: the plain tuple, as ever.
        own.active = False
        sc.version += 1
        assert not isinstance(vp.hlr_geometry(), HlrGeometry)
    finally:
        _close(win)


def test_a_cut_component_copy_is_cut_on_the_sheet_and_its_twin_is_not():
    from views.main_window import MainWindow
    win = MainWindow()
    try:
        sc = win.viewport.scene
        proto = _box(0, 0, 0, 2, 2, 2)
        from PySide6.QtGui import QMatrix4x4
        a = Group(proto, name="Caja izquierda")
        a.xform = QMatrix4x4()
        b = Group(proto, name="Caja derecha")
        b.xform = QMatrix4x4()
        b.xform.translate(4, 0, 0)
        sc.groups.extend([a, b])
        sc.version += 1
        own = SectionPlane(V(0, 1, 0), V(0, -1, 0))
        own.owner = a.uid
        PlaceSectionPlaneCommand(own).do(sc)
        sc.version += 1
        cam = _front(sc)
        for geo in (win.viewport.hlr_geometry(),
                    win.viewport.hlr_geometry_now()):
            d = hlr_drawing(sc, cam, geometry=geo)
            assert len(d.loops) == 1
            assert _cuts(d)[:, :, 0].max() <= 2.0 + 1e-6
    finally:
        _close(win)


def test_a_sheet_of_a_scene_draws_that_scenes_group_cuts():
    """The live model shows no group cut; a frame of a scene that switched
    one on draws it — and the model has none after."""
    from core.saved_views import SavedView
    from views.composer import ComposerWindow
    win, sc, g1, own = _window_with_cut()
    comp = None
    try:
        vp = win.viewport
        sc.saved_views.append(SavedView.capture("Corte", sc, vp.camera))
        own.active = False
        sc.version += 1
        comp = ComposerWindow(win)
        frame = MarcoVista(view_key="scene:Corte", style="vectorial")

        def draw():
            return hlr_drawing(sc, vp.camera, geometry=comp._scene_geometry())
        assert not comp._with_frame_camera(
            MarcoVista(view_key="std:front", style="vectorial"), draw).loops
        assert len(comp._with_frame_camera(frame, draw).loops) == 1
        assert own.active is False
        assert not isinstance(vp.hlr_geometry(), HlrGeometry)
    finally:
        if comp is not None:
            comp.close()
        _close(win)


def test_a_group_cut_seen_from_behind_paints_no_poche():
    """The sheet paints its poché over everything: a group's plane faces
    wherever its group needs, so seen from behind — its cut faces away,
    behind the group's own material — it has no fill, as a section box's
    face seen from behind has none."""
    sc, g1, g2, own = _scene()
    own.normal = V(0, 1, 0)             # now it hides the far half
    sc.version += 1
    d = hlr_drawing(sc, _front(sc))
    assert not d.loops
