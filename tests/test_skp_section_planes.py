# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A .skp file's section planes come in (#1329): where they are, which side
they cut, which one cuts, and the plane each scene cuts with."""
from types import SimpleNamespace

import pytest

from core.scene import Scene
from formats import skp
from formats.skp_openskp import _section_planes


# ---- what OpenSKP gives -> payload ------------------------------------------

def _sp(sid, z, **extra):
    """A floor plane at ``z`` inches, SketchUp's normal toward the kept side
    (down)."""
    return SimpleNamespace(**dict(
        {"plane": [0.0, 0.0, -1.0, z], "name": f"Floor {sid}",
         "label": str(sid), "hidden": False, "layer": "Layer0", "id": sid},
        **extra))


def _page(uses, cut=None):
    return SimpleNamespace(use_section_planes=uses,
                           active_section_plane_id=cut)


def _model(planes, active, pages):
    return SimpleNamespace(
        root=SimpleNamespace(section_planes=planes,
                             active_section_plane_id=active),
        pages=pages)


def test_planes_the_active_one_and_each_scenes_cut():
    planes, cuts = _section_planes(_model(
        [_sp(11, 0.0), _sp(12, 4 / 0.0254, layer="Plans"),
         _sp(13, 441.73, hidden=True)], 13,
        [_page(True, 12), _page(True, 11), _page(True, None),
         _page(False, 12), _page(None), _page(True, 99)]))
    assert [p["id"] for p in planes] == [11, 12, 13]
    assert [p["active"] for p in planes] == [False, False, True]
    assert planes[1]["layer"] == "Plans" and "layer" not in planes[0]
    assert planes[2]["hidden"]
    # SketchUp keeps the side below; IngeTrazo's normal points to the side
    # it hides: up. The plane is 4 m up.
    assert planes[1]["point"] == pytest.approx([0.0, 0.0, 4.0])
    assert planes[1]["normal"] == pytest.approx([0.0, 0.0, 1.0])
    # A scene that doesn't save its section planes (False, or not known)
    # is left out; an id that names no plane is no cut.
    assert cuts == {0: 12, 1: 11, 2: None, 5: None}


def test_planes_without_ids_cut_nothing():
    """Classic files: the planes, but neither the active one nor a scene's
    cut."""
    planes, cuts = _section_planes(_model(
        [_sp(None, 0.0)], None, [_page(True, None)]))
    assert len(planes) == 1 and not planes[0]["active"]
    assert "id" not in planes[0] and cuts == {}


def test_a_degenerate_plane_is_dropped():
    planes, _ = _section_planes(_model(
        [_sp(1, 0.0, plane=[0.0, 0.0, 0.0, 5.0]),
         _sp(2, 0.0, plane=[float("nan"), 0.0, 1.0, 0.0])], None, []))
    assert planes == []


# ---- into the scene ---------------------------------------------------------

def _payload_scene(entries, scenes=()):
    scene = Scene()
    skp.apply_payload(scene, {"backend": "test", "groups": [], "protos": [],
                              "section_planes": entries,
                              "scenes": list(scenes)})
    return scene


def _entry(sid, z, active=False, **extra):
    return dict({"id": sid, "point": [0.0, 0.0, z], "normal": [0.0, 0.0, 1.0],
                 "name": f"Floor {sid}", "symbol": str(sid), "hidden": False,
                 "active": active}, **extra)


def _view(name, **extra):
    return dict({"name": name, "eye": [0, 0, 50], "target": [0, 0, 0],
                 "up": [0, 1, 0], "parallel": True, "ortho_height": 20.0},
                **extra)


def test_each_scene_recalls_its_cut():
    scene = _payload_scene(
        [_entry(1, 0.0), _entry(2, 4.0, active=True, layer="Plans"),
         _entry(3, 8.0, hidden=True)],
        [_view("Ground", section_plane=1), _view("Roof", section_plane=None),
         _view("Free")])
    planes = {sp.symbol: sp for sp in scene.section_planes}
    assert [sp.active for sp in scene.section_planes] == [False, True, False]
    assert planes["2"].layer == "Plans" and planes["3"].hidden
    views = {v.name: v for v in scene.saved_views}
    assert views["Ground"].section == {"active": planes["1"].uid}
    assert views["Roof"].section == {"active": None}
    assert views["Free"].section is None     # not saved: left alone
    views["Ground"].apply_state(scene)
    assert [sp.active for sp in scene.section_planes] == [True, False, False]
    views["Roof"].apply_state(scene)
    assert not any(sp.active for sp in scene.section_planes)


def test_the_models_own_cut_stays_and_a_reimport_doubles_nothing():
    from PySide6.QtGui import QVector3D

    from core.section import SectionPlane
    scene = Scene()
    mine = SectionPlane(QVector3D(0, 0, 1), QVector3D(0, 0, 1), active=True)
    scene.section_planes.append(mine)
    payload = {"backend": "test", "groups": [], "protos": [],
               "section_planes": [_entry(1, 0.0, active=True)]}
    skp.apply_payload(scene, dict(payload))
    skp.apply_payload(scene, dict(payload))
    assert len(scene.section_planes) == 2
    assert mine.active and not scene.section_planes[1].active


# ---- whole files, both readers ----------------------------------------------

@pytest.fixture(params=["python", "rust"])
def reader(request, monkeypatch):
    pytest.importorskip("openskp")
    if request.param == "rust":
        from core import _native
        mod = _native.native
        if mod is None or getattr(mod, "skp_read", None) is None:
            pytest.skip("this build has no Rust engine with skp_read")
    monkeypatch.setenv("INGETRAZO_SKP_RUST",
                       "1" if request.param == "rust" else "0")
    return request.param


def test_a_saved_file_brings_its_planes_with_either_reader(tmp_path, reader):
    """Written by OpenSKP's 2021+ writer: a plan cutting at 120 in on a tag,
    and a hidden elevation. SketchUp's normal points to the side it keeps,
    IngeTrazo's to the side it hides: the plan's points down, so the
    imported one points up and hides what is above the cut."""
    create_vff = pytest.importorskip("openskp.create_vff").create_vff
    b = create_vff()
    walls = b.add_layer("Walls")
    b.add_face([(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)])
    b.add_section_plane((0, 0, 120), (0, 0, -1), name="Plan", symbol="1",
                        active=True, layer=walls)
    b.add_section_plane((50, 0, 0), (1, 0, 0), name="Elevation", symbol="2",
                        hidden=True)
    path = tmp_path / "sections.skp"
    b.save(str(path))
    scene = Scene()
    skp.apply_payload(scene, skp.parse_skp(path))
    plan, elevation = scene.section_planes
    assert (plan.name, plan.symbol, plan.layer) == ("Plan", "1", "Walls")
    assert plan.active and not plan.hidden
    assert plan.point.z() == pytest.approx(120 * 0.0254)
    assert (plan.normal.x(), plan.normal.y(), plan.normal.z()) == \
        pytest.approx((0, 0, 1))
    assert elevation.hidden and not elevation.active
    assert elevation.point.x() == pytest.approx(50 * 0.0254)
    assert elevation.normal.x() == pytest.approx(-1)
