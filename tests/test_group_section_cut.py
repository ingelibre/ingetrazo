# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A group's own section plane cuts that group alone (#1776).

Two boxes, each its own group, side by side. A plane placed inside group 1
belongs to it: it cuts group 1 (and what group 1 holds) and leaves group 2
whole; group 2 can have its own plane, cutting at the same time; each group
has its own active cut apart from the model's. The plane travels with its
group, is saved with it and is remembered by the scenes. Every model here
is generated."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

if QApplication.instance() is None:
    QApplication([])

from core.group import Group  # noqa: E402
from core.history import (MoveGroupCommand, PlaceSectionPlaneCommand,  # noqa: E402
                          RotateGroupCommand, SetActiveSectionCommand,
                          SetSectionModeCommand)
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402
from core.section import (SectionPlane, cuts_by_group, group_cuts,  # noqa: E402
                          sync_owned_planes)
from core.section_clip import (clip_chunk, clip_segment_array,  # noqa: E402
                               clip_triangle_array, plane_rows)

_QUADS = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6),
          (0, 2, 6, 4), (1, 5, 7, 3)]


def _box_mesh(x0, y0, z0, sx, sy, sz) -> Mesh:
    m = Mesh()
    c = [V(x0 + dx * sx, y0 + dy * sy, z0 + dz * sz)
         for dz in (0, 1) for dy in (0, 1) for dx in (0, 1)]
    for q in _QUADS:
        m.add_face([c[k] for k in q])
    return m


def _two_groups(scene):
    """Group 1 at x 0..2, group 2 at x 4..6, both 2 m tall."""
    g1 = Group(_box_mesh(0, 0, 0, 2, 2, 2), name="Grupo 1")
    g2 = Group(_box_mesh(4, 0, 0, 2, 2, 2), name="Grupo 2")
    scene.groups.extend([g1, g2])
    scene.version += 1
    return g1, g2


def _plane(owner=None, z=1.0, up=True):
    sp = SectionPlane(V(0, 0, z), V(0, 0, 1 if up else -1))
    sp.owner = owner
    return sp


# ---- The clip itself ---------------------------------------------------------

def _area(tris) -> float:
    t = np.asarray(tris, dtype=np.float64)[:, :, :3]
    return float(0.5 * np.linalg.norm(
        np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())


def _normals(tris):
    t = np.asarray(tris, dtype=np.float64)[:, :, :3]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    return n / np.linalg.norm(n, axis=1)[:, None]


def test_a_triangle_across_the_plane_keeps_the_part_below_it():
    # A vertical right triangle, 2 × 2, half of it above z = 1.
    tri = np.array([[[0, 0, 0], [2, 0, 0], [0, 0, 2]]], dtype=np.float64)
    out, src = clip_triangle_array(tri, plane_rows([_plane(z=1.0)]))
    assert np.all(out[:, :, 2] <= 1.0 + 1e-12)
    assert abs(_area(out) - (2.0 - 0.5)) < 1e-9        # 2 minus the tip
    assert set(src.tolist()) == {0}
    # The winding stays: every piece faces the way the triangle did.
    assert np.allclose(_normals(out), _normals(tri))


def test_one_corner_kept_gives_one_triangle_and_the_rest_is_gone():
    tri = np.array([[[0, 0, 0], [2, 0, 2], [0, 0, 2]]], dtype=np.float64)
    out, _src = clip_triangle_array(tri, plane_rows([_plane(z=1.0)]))
    assert len(out) == 1
    assert abs(_area(out) - 0.5) < 1e-9             # 2 m², at half size
    gone = np.array([[[0, 0, 3], [2, 0, 3], [0, 0, 4]]], dtype=np.float64)
    assert len(clip_triangle_array(gone, plane_rows([_plane()]))[0]) == 0
    kept = np.array([[[0, 0, 0], [2, 0, 0], [0, 0, 1]]], dtype=np.float64)
    out, _src = clip_triangle_array(kept, plane_rows([_plane()]))
    assert np.allclose(out, kept)                       # on the plane: kept


def test_colour_and_texture_ride_along_with_the_corners():
    # pos + uv: u runs with z, so the cut corners get u = 0.5.
    tri = np.array([[[0, 0, 0, 0, 0], [2, 0, 0, 0, 0], [0, 0, 2, 1, 0]]],
                   dtype=np.float64)
    out, _src = clip_triangle_array(tri, plane_rows([_plane(z=1.0)]))
    assert np.allclose(out[:, :, 3], out[:, :, 2] / 2.0)


def test_segments_end_where_they_cross_and_vanish_past_the_plane():
    segs = np.array([[[0, 0, 0], [0, 0, 3]], [[1, 0, 2], [1, 0, 3]],
                     [[2, 0, 0], [2, 0, 0.5]]], dtype=np.float64)
    out, src = clip_segment_array(segs, plane_rows([_plane(z=1.0)]))
    assert src.tolist() == [0, 2]
    assert np.allclose(out[0], [[0, 0, 0], [0, 0, 1]])


def test_a_chunk_is_cut_run_by_run_and_its_box_shrinks():
    tri = np.array([[0, 0, 0, .5, .5, .5, 2, 0, 0, .5, .5, .5,
                     0, 0, 2, .5, .5, .5]], dtype=np.float32)
    corners = np.array([[[0, 0, 0], [2, 0, 0], [0, 0, 2]]], dtype=np.float64)
    chunk = {"vcol": tri.tobytes(), "by_texture": {}, "tcol": {},
             "ttex": {}, "back_vcol": b"", "back_tex": {}, "back_tcol": {},
             "back_ttex": {}, "fvcol": b"",
             "dback": corners.astype(np.float32).tobytes(),
             "edges": np.array([0, 0, 0, 0, 0, 2], np.float32).tobytes(),
             "edge_layer": ["Muros"], "soft_pts": None,
             "v0": corners[:, 0], "e1": corners[:, 1] - corners[:, 0],
             "e2": corners[:, 2] - corners[:, 0],
             "tri_ent": np.array([0]), "faces": ["f"],
             "bbox": ((0, 0, 0), (2, 0, 2))}
    cut = clip_chunk(chunk, [_plane(z=1.0)])
    vcol = np.frombuffer(cut["vcol"], np.float32).reshape(-1, 3, 6)
    assert vcol[:, :, 2].max() <= 1.0 + 1e-6
    assert np.allclose(vcol[:, :, 3:], 0.5)               # the colour stays
    assert np.frombuffer(cut["dback"], np.float32).reshape(-1, 3)[:, 2].max() \
        <= 1.0 + 1e-6
    assert np.frombuffer(cut["edges"], np.float32)[5] == 1.0
    assert cut["edge_layer"] == ["Muros"]
    assert cut["bbox"][1][2] <= 1.0 + 1e-6
    assert set(cut["tri_ent"].tolist()) == {0}
    assert cut["faces"] == ["f"]
    assert chunk["bbox"] == ((0, 0, 0), (2, 0, 2))        # the original stays


# ---- The plane of a group ----------------------------------------------------

def test_each_group_and_the_model_have_their_own_active_cut():
    sc = Scene()
    g1, g2 = _two_groups(sc)
    a, b, c = _plane(g1.uid), _plane(g2.uid), _plane(None)
    for sp in (a, b, c):
        PlaceSectionPlaneCommand(sp).do(sc)
    assert a.active and b.active and c.active
    assert sc.active_section() is c
    assert sc.active_section(g1.uid) is a
    # Switching the model's off leaves the groups' cutting.
    SetActiveSectionCommand(None).do(sc)
    assert not c.active and a.active and b.active
    # A second plane in group 1 takes over group 1's cut only.
    a2 = _plane(g1.uid, z=0.5)
    cmd = PlaceSectionPlaneCommand(a2)
    cmd.do(sc)
    assert a2.active and not a.active and b.active
    cmd.undo(sc)
    assert a.active and b.active


def test_a_group_plane_cuts_that_group_and_what_it_holds_only():
    sc = Scene()
    g1, g2 = _two_groups(sc)
    inner = Group(_box_mesh(0.5, 0.5, 0, 1, 1, 1), name="Dentro")
    g1.adopt([inner])
    sp = _plane(g1.uid)
    PlaceSectionPlaneCommand(sp).do(sc)
    cuts = cuts_by_group(sc)
    assert cuts[id(g1)] == (sp,) and cuts[id(inner)] == (sp,)
    assert id(g2) not in cuts
    assert [(g, p) for g, p in group_cuts(sc)] == [(g1, sp)]


def test_switching_a_group_cut_off_from_the_browser_keeps_the_others():
    sc = Scene()
    g1, g2 = _two_groups(sc)
    a, b = _plane(g1.uid), _plane(g2.uid)
    PlaceSectionPlaneCommand(a).do(sc)
    PlaceSectionPlaneCommand(b).do(sc)
    cmd = SetSectionModeCommand(a, cut=False, frame=True)
    cmd.do(sc)
    assert not a.active and b.active
    assert [p for _g, p in group_cuts(sc)] == [b]
    cmd.undo(sc)
    assert a.active and b.active


def test_section_cuts_off_switches_the_group_cuts_off_too():
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    PlaceSectionPlaneCommand(_plane(g1.uid)).do(sc)
    sc.show_section_cuts = False
    assert group_cuts(sc) == []


def test_a_deleted_group_takes_its_cut_along():
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    PlaceSectionPlaneCommand(_plane(g1.uid)).do(sc)
    sc.groups.remove(g1)
    sc.version += 1
    assert group_cuts(sc) == []


def test_the_plane_travels_with_its_group_and_back_on_undo():
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    sp = _plane(g1.uid, z=1.0)
    PlaceSectionPlaneCommand(sp).do(sc)
    sync_owned_planes(sc)                     # first seen: anchored
    move = MoveGroupCommand(g1, V(10, 0, 3))
    move.do(sc)
    sync_owned_planes(sc)
    assert abs(sp.point.x() - 10.0) < 1e-6 and abs(sp.point.z() - 4.0) < 1e-6
    assert abs(sp.normal.z() - 1.0) < 1e-9
    move.undo(sc)
    sync_owned_planes(sc)
    assert abs(sp.point.x()) < 1e-6 and abs(sp.point.z() - 1.0) < 1e-6


def test_the_plane_turns_with_its_group():
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    sp = SectionPlane(V(1, 1, 1), V(1, 0, 0))
    sp.owner = g1.uid
    PlaceSectionPlaneCommand(sp).do(sc)
    sync_owned_planes(sc)
    RotateGroupCommand(g1, V(0, 0, 0), V(0, 0, 1), 90.0).do(sc)
    sync_owned_planes(sc)
    assert abs(sp.normal.y() - 1.0) < 1e-6        # +X turned to +Y
    assert abs(sp.point.x() + 1.0) < 1e-6 and abs(sp.point.y() - 1.0) < 1e-6


def test_moving_the_plane_itself_is_not_undone_by_the_group():
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    sp = _plane(g1.uid, z=1.0)
    PlaceSectionPlaneCommand(sp).do(sc)
    sync_owned_planes(sc)
    sp.point = V(0, 0, 1.5)                  # what Move does to a plane
    sc.bump_sections()
    sync_owned_planes(sc)
    assert abs(sp.point.z() - 1.5) < 1e-9


def test_a_group_cut_counts_as_geometry_and_the_model_cut_does_not():
    """The viewport's caches of faces ride ``geometry_version``: a group's
    cut changes the faces drawn, the model's cut (a clip) does not."""
    sc = Scene()
    g1, _g2 = _two_groups(sc)
    model = _plane(None)
    before = sc.geometry_version
    PlaceSectionPlaneCommand(model).do(sc)
    assert sc.geometry_version == before
    own = _plane(g1.uid)
    PlaceSectionPlaneCommand(own).do(sc)
    after = sc.geometry_version
    assert after != before
    SetActiveSectionCommand(None, owner=g1.uid).do(sc)
    assert sc.geometry_version != after


# ---- Saved and remembered ----------------------------------------------------

def test_a_group_plane_round_trips_and_an_older_reader_sees_no_cut():
    sp = _plane("abc123")
    sp.active = True
    sp.anchor = tuple(float(i) for i in range(16))
    raw = sp.to_dict()
    assert "active" not in raw                     # an older reader: off
    assert raw["owner"] == "abc123" and raw["owner_active"] is True
    back = SectionPlane.from_dict(raw)
    assert back.owner == "abc123" and back.active
    assert back.anchor == sp.anchor
    model = SectionPlane.from_dict(_plane(None).to_dict())
    assert model.owner is None


def test_igz_keeps_the_group_planes_and_drops_the_orphans(tmp_path):
    from core import autosave
    from formats.igz import load_into, save_scene
    sc = Scene()
    g1, g2 = _two_groups(sc)
    a, b, model = _plane(g1.uid), _plane(g2.uid), _plane(None, z=0.5)
    for sp in (a, b, model):
        PlaceSectionPlaneCommand(sp).do(sc)
    orphan = _plane("gone")
    orphan.active = True
    sc.section_planes.append(orphan)
    path = tmp_path / "corte-grupo.igz"
    try:
        save_scene(sc, path)
        back = Scene()
        load_into(back, path)
    finally:
        autosave.clear(path)
    owners = {sp.owner: sp for sp in back.section_planes}
    assert set(owners) == {g1.uid, g2.uid, None}
    assert owners[g1.uid].active and owners[g2.uid].active
    assert owners[None].active
    assert back.active_section() is owners[None]


def test_a_scene_remembers_which_group_cuts_are_on():
    from core.saved_views import section_state
    sc = Scene()
    g1, g2 = _two_groups(sc)
    a, b = _plane(g1.uid), _plane(g2.uid)
    PlaceSectionPlaneCommand(a).do(sc)
    PlaceSectionPlaneCommand(b).do(sc)
    state = section_state(sc)
    assert sorted(state["group_cuts"]) == sorted([a.uid, b.uid])
    a.active = False
    assert section_state(sc)["group_cuts"] == [b.uid]
    # A model without group planes writes its scenes as before.
    assert "group_cuts" not in section_state(Scene())


# ---- In the viewport ---------------------------------------------------------

def _viewport_with_cut(both=False):
    from views.viewport import Viewport
    vp = Viewport(None)
    g1, g2 = _two_groups(vp.scene)
    PlaceSectionPlaneCommand(_plane(g1.uid, z=1.0)).do(vp.scene)
    if both:
        PlaceSectionPlaneCommand(
            _plane(g2.uid, z=0.5, up=True)).do(vp.scene)
    vp.scene.version += 1
    return vp, g1, g2


def _top(chunk) -> float:
    v0 = chunk["v0"]
    allv = np.concatenate((v0, v0 + chunk["e1"], v0 + chunk["e2"]))
    return float(allv[:, 2].max())


def test_the_viewport_draws_group_1_cut_and_group_2_whole():
    vp, g1, g2 = _viewport_with_cut()
    c1, c2 = vp._group_chunk(g1), vp._group_chunk(g2)
    assert _top(c1) <= 1.0 + 1e-6
    assert _top(c2) == 2.0
    faces = np.frombuffer(c1["vcol"], np.float32).reshape(-1, 6)
    assert faces[:, 2].max() <= 1.0 + 1e-6
    assert np.frombuffer(c1["edges"], np.float32).reshape(-1, 3)[:, 2].max() \
        <= 1.0 + 1e-6
    assert c1["bbox"][1][2] <= 1.0 + 1e-6 and c2["bbox"][1][2] == 2.0
    # Asked again with nothing changed: the same clipped copy.
    assert vp._group_chunk(g1) is c1


def test_both_groups_cut_at_once_each_by_its_own_plane():
    vp, g1, g2 = _viewport_with_cut(both=True)
    assert _top(vp._group_chunk(g1)) <= 1.0 + 1e-6
    assert _top(vp._group_chunk(g2)) <= 0.5 + 1e-6


def test_the_pick_index_has_no_triangle_past_a_group_cut():
    vp, g1, g2 = _viewport_with_cut()
    idx = vp._pick_flat(vp._pick_index(near="all"))
    top = idx.tri_v0 + np.maximum(np.maximum(0, idx.tri_e1), idx.tri_e2)
    ents = [idx.entities[i] for i in idx.tri_ent.tolist()]
    owner = np.array([getattr(o, "uid", None) == g1.uid for _f, o in ents])
    pts = np.concatenate((idx.tri_v0, idx.tri_v0 + idx.tri_e1,
                          idx.tri_v0 + idx.tri_e2))
    mine = np.concatenate((owner, owner, owner))
    assert pts[mine][:, 2].max() <= 1.0 + 1e-6      # group 1: cut
    assert pts[~mine][:, 2].max() == 2.0            # group 2: whole
    assert len(top)


def test_switching_the_group_cut_off_brings_the_group_back_whole():
    vp, g1, _g2 = _viewport_with_cut()
    assert _top(vp._group_chunk(g1)) <= 1.0 + 1e-6
    SetActiveSectionCommand(None, owner=g1.uid).do(vp.scene)
    assert _top(vp._group_chunk(g1)) == 2.0


def test_a_cut_component_copy_does_not_draw_instanced():
    from PySide6.QtGui import QMatrix4x4
    from views.viewport import Viewport
    vp = Viewport(None)
    proto = _box_mesh(0, 0, 0, 1, 1, 1)
    a, b = Group(proto, name="A"), Group(proto, name="B")
    for g, dx in ((a, 0.0), (b, 3.0)):
        m = QMatrix4x4()
        m.translate(dx, 0, 0)
        g.xform = m
    vp.scene.groups.extend([a, b])
    PlaceSectionPlaneCommand(_plane(a.uid, z=0.5)).do(vp.scene)
    vp.scene.version += 1
    assert not vp._instanced_eligible(a)
    assert _top(vp._group_chunk(a)) <= 0.5 + 1e-6
    assert _top(vp._group_chunk(b)) == 1.0          # its sibling: whole


def test_a_dropped_placement_leaves_no_group_behind_its_proxy():
    """The proxies' real groups are kept by ``id()``: one left behind
    would hand its cut to whatever is born at that address."""
    vp, _g1, _g2 = _viewport_with_cut()
    parent = Group(Mesh(), name="Contenedor")
    parent.children = [Group(_box_mesh(8, 0, 0, 1, 1, 1), name="A"),
                       Group(_box_mesh(10, 0, 0, 1, 1, 1), name="B")]
    vp.scene.groups.append(parent)
    vp.scene.version += 1
    vp._placements()
    assert {g.name for g in vp._proxy_real.values()} == {"A", "B"}
    parent.children.pop()
    vp.scene.version += 1
    vp._placements()
    assert {g.name for g in vp._proxy_real.values()} == {"A"}


def test_the_model_cut_through_a_cut_group_is_filled_and_meets_it():
    """Group 2 cut down its middle by its own plane (y = 1, hiding y > 1)
    and the model cut across at z = 1.5: the model's cut through group 2
    is the half it keeps — 2 × 1 m filled, closed, outlined — and the
    line where the two cuts meet runs along the group's width (the
    report: the group showed hollow where both cut)."""
    from core.section_clip import model_cut_of_cut_group
    from views.viewport import Viewport
    vp = Viewport(None)
    _g1, g2 = _two_groups(vp.scene)
    own = SectionPlane(V(5, 1, 1), V(0, 1, 0))
    own.owner = g2.uid
    PlaceSectionPlaneCommand(own).do(vp.scene)
    vp.scene.version += 1
    model = _plane(None, z=1.5)
    raw = vp._group_chunk(g2)["raw"]
    fill, lines, corners = model_cut_of_cut_group([raw], model, [own])
    assert fill is not None
    assert abs(_area(fill) - 2.0) < 1e-5              # 2 m wide, 1 m deep
    assert np.allclose(fill[:, :, 2], 1.5)
    assert fill[:, :, 1].max() <= 1.0 + 1e-6           # what own keeps
    assert lines[:, :, 1].max() <= 1.0 + 1e-6
    assert corners is not None
    assert np.allclose(corners[:, :, 1], 1.0) and np.allclose(
        corners[:, :, 2], 1.5)
    length = float(np.linalg.norm(corners[:, 1] - corners[:, 0],
                                  axis=1).sum())
    assert abs(length - 2.0) < 1e-5
    # The viewport hands it over for the model's cut it draws with.
    vp._clip_planes = [model]
    got = vp._model_cut_through_cut_groups()
    assert len(got) == 1 and got[0][0] == 0


def test_the_group_cut_fills_the_cut_of_its_own_group_only():
    vp, g1, _g2 = _viewport_with_cut()
    parts = vp._group_cut_chords()
    assert len(parts) == 1
    sp, chords = parts[0]
    assert sp.owner == g1.uid and chords is not None
    assert np.allclose(chords[:, :, 2], 1.0)
    assert chords[:, :, 0].max() <= 2.0 + 1e-6      # only group 1's box


def test_a_sheet_of_a_scene_gives_the_model_its_group_cuts_back():
    """A sheet frame bound to a scene applies the scene's group cuts while
    it renders; the live model gets its own back, and the version moves so
    what is drawn sees them again."""
    from core.composition import MarcoVista
    from core.saved_views import SavedView
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    win = MainWindow()
    comp = None
    try:
        sc = win.viewport.scene
        g1, g2 = _two_groups(sc)
        a, b = _plane(g1.uid), _plane(g2.uid)
        PlaceSectionPlaneCommand(a).do(sc)
        PlaceSectionPlaneCommand(b).do(sc)
        b.active = False
        sc.saved_views.append(
            SavedView.capture("Solo A", sc, win.viewport.camera))
        a.active, b.active = False, True          # the live model: B only
        comp = ComposerWindow(win)
        frame = MarcoVista(view_key="scene:Solo A", style="vectorial")
        v0 = sc.version
        inside = comp._with_frame_camera(frame, lambda: (a.active, b.active))
        assert inside == (True, False)
        assert (a.active, b.active) == (False, True)
        assert sc.version > v0
    finally:
        if comp is not None:
            comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()
