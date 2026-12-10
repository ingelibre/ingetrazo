# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An image placed inside a group or component stays inside it (#1329).

Ognian's kitchen has two photos of fridge fronts, each an Image entity
inside a component of its own («LiebKS», «LiebGS») inside the cabinet. Every
image used to be pulled out of what held it to become a group at the top
level of the model — so that a cut-out can turn to face the camera — and the
photos arrived beside the kitchen, their components empty: moving or hiding
the cabinet left them behind.

Only an image that does turn leaves now (a cut-out standing free), and one
on a tag of its own, which hiding that tag must hide. A plain picture is a
textured face of what holds it, with its whole-picture mapping."""
from __future__ import annotations

import copy
import os
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402

from core.scene import Scene  # noqa: E402
from formats import skp as skp_format  # noqa: E402
from formats import skp_openskp as adapter  # noqa: E402
from tests.test_skp_backend import _fake_definition, _tri_def  # noqa: E402

_EYE = [1, 0, 0, 0, 1, 0, 0, 0, 1]
_OPAQUE, _CUTOUT = 51, 52


def _ins(ref, x=0.0, z=0.0, **kw):
    return NS(ref_idx=ref, material_id=None, matrix=_EYE + [x, 0, z, 1], **kw)


def _empty(id, name, instances):
    return _fake_definition(id=id, name=name, verts={}, edges={}, faces={},
                            instances=instances)


def _image(id, name, material):
    d = _tri_def(id, name)
    d.faces[20].material_id = material
    d.is_image = True
    return d


def _door(id, name, instances=()):
    """A 40 x 40 inch face around the image's spot, in the plane z = 0."""
    return _fake_definition(
        id=id, name=name,
        verts={1: (-10, -10, 0), 2: (30, -10, 0), 3: (30, 30, 0),
               4: (-10, 30, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 4), 13: (4, 1)},
        faces={20: [[(13, 1), (10, 1), (11, 1), (12, 1)]]},
        instances=instances)


@pytest.fixture
def materials(tmp_path):
    """An opaque photo and a cut-out (see-through pixels), as materials."""
    opaque = QImage(4, 4, QImage.Format_RGB888)
    opaque.fill(0xFF8080FF)
    opaque.save(str(tmp_path / "front.png"), "PNG")
    cutout = QImage(4, 4, QImage.Format_RGBA8888)
    cutout.fill(0x00000000)
    cutout.save(str(tmp_path / "tree.png"), "PNG")
    return {mid: NS(name=fn, color=(1, 1, 1), transparency=1, id=mid,
                    texture=NS(filename=fn, width=48.0, height=48.0,
                               data=(tmp_path / fn).read_bytes()))
            for mid, fn in ((_OPAQUE, "front.png"), (_CUTOUT, "tree.png"))}


def _adapt(defs, materials, tmp_path, consume=False):
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    model = NS(definitions=copy.deepcopy(defs), materials_by_id=materials)
    return adapter._adapt(model, "m", skp_path=skp, consume=consume)


def _kitchen(material, *, image_ins=None, fridge=None):
    """Kitchen > cabinet > fridge component > image, each placed once and
    none at the origin — the nesting of the reported file."""
    fridge = fridge or _empty(7, "LiebKS", [])
    fridge.instances.append(image_ins or _ins(9, 5))
    return {0: _empty(0, "ROOT_MODEL", [_ins(5, 100)]),
            5: _empty(5, "Kitchen", [_ins(6, 20)]),
            6: _tri_def(6, "Cabinet", [_ins(7, 3)]),
            7: fridge, 9: _image(9, "Bild#6", material)}


def _min_x(outer):
    # An image's corners are QVector3D, a plain face's are tuples.
    return min(p.x() if hasattr(p, "x") else p[0] for p in outer)


def _protos(payload):
    return {p["name"]: p for p in payload["protos"]}


def _find(groups, name):
    for g in groups:
        if g.name == name:
            return g
        found = _find(g.children, name)
        if found is not None:
            return found
    return None


@pytest.mark.parametrize("consume", [False, True])
def test_an_opaque_image_stays_in_the_component_that_holds_it(
        materials, tmp_path, consume):
    payload = _adapt(_kitchen(_OPAQUE), materials, tmp_path, consume)
    assert payload["groups"] == []              # nothing at the top level
    (face,) = _protos(payload)["LiebKS"]["faces"]
    outer, _holes, attrs = face
    # In the component's own coordinates: only the image's placement in it.
    assert _min_x(outer) == pytest.approx(5 * 0.0254)
    assert "uvw" in attrs["texture"]            # the whole picture, once
    assert len(_protos(payload)["Cabinet"]["faces"]) == 1    # its own only

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    assert [g.name for g in scene.groups] == ["Kitchen"]
    fridge = _find(scene.groups, "LiebKS")
    assert len(fridge.mesh.faces) == 1
    assert _find(scene.groups, "Cabinet") is not None
    assert fridge in _find(scene.groups, "Cabinet").children


@pytest.mark.parametrize("consume", [False, True])
def test_a_free_standing_cutout_still_leaves_as_a_billboard(
        materials, tmp_path, consume):
    payload = _adapt(_kitchen(_CUTOUT), materials, tmp_path, consume)
    (tree,) = payload["groups"]
    assert tree["name"] == "Bild#6" and tree["billboard"] is True
    # At its WORLD spot: every placement above it, and its own.
    assert _min_x(tree["faces"][0][0]) == pytest.approx(
        (100 + 20 + 3 + 5) * 0.0254)
    assert _protos(payload)["LiebKS"]["faces"] == []


@pytest.mark.parametrize("consume", [False, True])
def test_a_cutout_stuck_on_a_face_stays_in_its_component(
        materials, tmp_path, consume):
    # A logo with see-through pixels glued to the door it is grouped with
    # (#429) never turned; it does not leave either.
    defs = _kitchen(_CUTOUT, fridge=_door(7, "LiebKS"),
                    image_ins=_ins(9, 0, 0.02))
    payload = _adapt(defs, materials, tmp_path, consume)
    assert payload["groups"] == []
    assert len(_protos(payload)["LiebKS"]["faces"]) == 2


def test_an_image_on_a_tag_of_its_own_stays_an_object(materials, tmp_path):
    # Folded into the mesh the tag would be a per-face one, which hiding
    # the tag does not hide.
    defs = _kitchen(_OPAQUE, image_ins=_ins(9, 5, layer="Photos"))
    payload = _adapt(defs, materials, tmp_path)
    (photo,) = payload["groups"]
    assert photo["name"] == "Bild#6" and photo["layer"] == "Photos"
    assert photo["billboard"] is False
    assert _protos(payload)["LiebKS"]["faces"] == []


def test_an_image_follows_the_part_flattened_into_a_component(
        materials, tmp_path, monkeypatch):
    # A small part repeated inside a component melts into its mesh (no
    # budget left to keep it apart) — the image it holds with it.
    from formats import openskp_compat
    monkeypatch.setattr(openskp_compat, "note_model_kinds", lambda model: None)
    openskp_compat.reset_group_definitions()
    monkeypatch.setattr(adapter, "_NESTED_KEEP_BUDGET", 0)
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(5, 100)]),
            5: _tri_def(5, "Cabinet", [_ins(7, 0), _ins(7, 50)]),
            7: _empty(7, "Front", [_ins(9, 5)]),
            9: _image(9, "Bild#6", _OPAQUE)}
    payload = _adapt(defs, materials, tmp_path)
    assert payload["groups"] == []
    assert list(_protos(payload)) == ["Cabinet"]
    assert len(_protos(payload)["Cabinet"]["faces"]) == 3


@pytest.mark.parametrize("consume", [False, True])
@pytest.mark.parametrize("material, stays", [(_OPAQUE, True),
                                             (_CUTOUT, False)])
def test_a_flattened_group_keeps_its_plain_image_too(
        materials, tmp_path, monkeypatch, consume, material, stays):
    """Two small copies at the top level, kinds unknown: each is flattened
    to world coordinates, where the image is tested as it stands."""
    from formats import openskp_compat
    monkeypatch.setattr(openskp_compat, "note_model_kinds", lambda model: None)
    openskp_compat.reset_group_definitions()
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(5, 100), _ins(5, 500)]),
            5: _tri_def(5, "Frame", [_ins(9, 5, 40)]),
            9: _image(9, "Bild#6", material)}
    payload = _adapt(defs, materials, tmp_path, consume)
    assert payload["protos"] == []
    frames = [g for g in payload["groups"] if g["name"] == "Frame"]
    images = [g for g in payload["groups"] if g["name"] == "Bild#6"]
    assert len(frames) == 2
    if stays:
        assert images == []
        assert [len(g["faces"]) for g in frames] == [2, 2]
        xs = sorted(_min_x(g["faces"][1][0]) for g in frames)
        assert xs == pytest.approx([105 * 0.0254, 505 * 0.0254])
    else:
        assert [g["billboard"] for g in images] == [True, True]
        assert [len(g["faces"]) for g in frames] == [1, 1]


def _shared_fridge(monkeypatch, wall_at):
    """The fridge component placed twice (a shared prototype), its cut-out
    just in front of where a wall may stand."""
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)
    fridge = _tri_def(7, "LiebKS", [_ins(9, 0, 40.02)])
    places = [_ins(7, 0), _ins(7, 500)]
    places += [_ins(8, x, 40) for x in wall_at]
    return {0: _empty(0, "ROOT_MODEL", places), 7: fridge,
            8: _door(8, "Wall"), 9: _image(9, "Bild#6", _CUTOUT)}


@pytest.mark.parametrize("consume", [False, True])
def test_a_shared_component_keeps_a_cutout_no_placement_turns(
        materials, tmp_path, monkeypatch, consume):
    defs = _shared_fridge(monkeypatch, wall_at=[0, 500])
    payload = _adapt(defs, materials, tmp_path, consume)
    fridge = _protos(payload)["LiebKS"]
    assert len(fridge["instances"]) == 2
    assert len(fridge["faces"]) == 2            # its own and the picture
    assert [g for g in payload["groups"] if g["name"] == "Bild#6"] == []


@pytest.mark.parametrize("consume", [False, True])
def test_a_cutout_one_placement_turns_leaves_them_all(
        materials, tmp_path, monkeypatch, consume):
    # One mesh for both copies: the picture cannot be in one and not in
    # the other. It leaves both, turned where it stands free.
    defs = _shared_fridge(monkeypatch, wall_at=[0])
    payload = _adapt(defs, materials, tmp_path, consume)
    assert len(_protos(payload)["LiebKS"]["faces"]) == 1
    images = [g for g in payload["groups"] if g["name"] == "Bild#6"]
    assert sorted(g["billboard"] for g in images) == [False, True]


def test_an_untested_cutout_stays_where_it_is(
        materials, tmp_path, monkeypatch):
    """Past the time the attachment tests are given a cut-out reads as a
    plain image: it stays in what holds it, and makes no group."""
    monkeypatch.setattr(adapter, "_IMAGE_TEST_BUDGET_S", -1.0)
    payload = _adapt(_kitchen(_CUTOUT), materials, tmp_path, consume=True)
    assert payload["groups"] == []
    assert len(_protos(payload)["LiebKS"]["faces"]) == 1


def test_much_placed_prototypes_test_no_cutout(
        materials, tmp_path, monkeypatch):
    """The hedge of leaf images: a prototype placed _IMAGE_PROTO_PLACEMENTS
    times keeps its cut-outs without asking where each one stands."""
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)
    n = adapter._IMAGE_PROTO_PLACEMENTS
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(7, 100 * k) for k in range(n)]),
            7: _tri_def(7, "Leaf", [_ins(9, 0, 40)]),
            9: _image(9, "Bild#6", _CUTOUT)}
    monkeypatch.setattr(
        adapter, "_rests_on_a_face",
        lambda *a, **k: pytest.fail("a much-placed cut-out was tested"))
    payload = _adapt(defs, materials, tmp_path)
    assert payload["groups"] == []
    leaf = _protos(payload)["Leaf"]
    assert len(leaf["instances"]) == n and len(leaf["faces"]) == 2
