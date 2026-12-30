# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""An image placed inside a group or component stays inside it (#1329).

Ognian's kitchen has two photos of fridge fronts, each an Image entity
inside a component of its own («LiebKS», «LiebGS») inside the cabinet. Every
image used to be pulled out of what held it to become a group at the top
level of the model — so that a cut-out can turn to face the camera — and the
photos arrived beside the kitchen, their components empty: moving or hiding
the cabinet left them behind.

Only an image that does turn leaves now (a cut-out standing free). A plain
picture is an object inside what holds it, under its own name, tag and
Hide: «LiebKS» holds «Bild#6», as in the file. Where an object each would
be too many, or what holds it is one flat mesh, it is a textured face of
it."""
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


def _kids(payload, name):
    """The children of the prototype ``name``: ``(their name, entry)``."""
    return [(payload["protos"][k["proto"]]["name"], k)
            for k in _protos(payload)[name]["children"]]


def _find(groups, name):
    for g in groups:
        if g.name == name:
            return g
        found = _find(g.children, name)
        if found is not None:
            return found
    return None


def _all(groups):
    for g in groups:
        yield g
        yield from _all(g.children)


@pytest.mark.parametrize("consume", [False, True])
def test_an_opaque_image_is_an_object_inside_the_component_that_holds_it(
        materials, tmp_path, consume):
    payload = _adapt(_kitchen(_OPAQUE), materials, tmp_path, consume)
    assert payload["groups"] == []              # nothing at the top level
    assert _protos(payload)["LiebKS"]["faces"] == []
    ((name, kid),) = _kids(payload, "LiebKS")
    assert name == "Bild#6"
    # Placed in the component's own coordinates: its placement there only.
    assert kid["xform"].column(3).x() == pytest.approx(5 * 0.0254)
    picture = _protos(payload)["Bild#6"]
    (face,) = picture["faces"]
    assert _min_x(face[0]) == pytest.approx(0.0)
    assert "uvw" in face[2]["texture"]          # the whole picture, once
    assert picture["component"] is False        # placed once: a group

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    assert [g.name for g in scene.groups] == ["Kitchen"]
    fridge = _find(scene.groups, "LiebKS")
    assert fridge in _find(scene.groups, "Cabinet").children
    (photo,) = fridge.children
    assert photo.name == "Bild#6" and len(photo.mesh.faces) == 1
    assert not photo.component and not photo.billboard


@pytest.mark.parametrize("consume", [False, True])
def test_a_free_standing_cutout_still_leaves_as_a_billboard(
        materials, tmp_path, consume):
    payload = _adapt(_kitchen(_CUTOUT), materials, tmp_path, consume)
    (tree,) = payload["groups"]
    assert tree["name"] == "Bild#6" and tree["billboard"] is True
    # At its WORLD spot: every placement above it, and its own.
    assert _min_x(tree["faces"][0][0]) == pytest.approx(
        (100 + 20 + 3 + 5) * 0.0254)
    fridge = _protos(payload)["LiebKS"]
    assert fridge["faces"] == [] and fridge["children"] == []


@pytest.mark.parametrize("consume", [False, True])
def test_a_cutout_stuck_on_a_face_stays_in_its_component(
        materials, tmp_path, consume):
    # A logo with see-through pixels glued to the door it is grouped with
    # (#429) never turned; it does not leave either.
    defs = _kitchen(_CUTOUT, fridge=_door(7, "LiebKS"),
                    image_ins=_ins(9, 0, 0.02))
    payload = _adapt(defs, materials, tmp_path, consume)
    assert payload["groups"] == []
    assert len(_protos(payload)["LiebKS"]["faces"]) == 1
    assert [name for name, _kid in _kids(payload, "LiebKS")] == ["Bild#6"]


def test_the_object_carries_the_placements_tag_hide_name_and_id(
        materials, tmp_path):
    """A tag and a hide work on an object: hiding «Photos» hides the photo
    and nothing else, a photo hidden in the file arrives hidden, and a
    scene finds it by its entity id."""
    fridge = _empty(7, "LiebKS", [
        _ins(9, 40, layer="Photos", name="Front", id=77),
        _ins(9, 80, hidden=True)])
    payload = _adapt(_kitchen(_OPAQUE, fridge=fridge), materials, tmp_path)
    assert payload["groups"] == []              # none left for the top level
    tagged, hidden, plain = (kid for _name, kid in _kids(payload, "LiebKS"))
    assert tagged["layer"] == "Photos" and tagged["name"] == "Front"
    assert tagged["skp_ids"] == [77] and "hidden" not in tagged
    assert hidden["hidden"] is True and "layer" not in hidden
    assert "layer" not in plain and "hidden" not in plain
    # The three are one picture: one mesh, shared like a component's.
    assert len({kid["proto"] for kid in (tagged, hidden, plain)}) == 1
    assert _protos(payload)["Bild#6"]["component"] is True

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    photos = _find(scene.groups, "LiebKS").children
    assert [(g.name, g.layer, g.hidden) for g in photos] == [
        ("Front", "Photos", False), ("Bild#6", None, True),
        ("Bild#6", None, False)]


def test_an_image_used_in_several_components_is_one_prototype(
        materials, tmp_path):
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(5, 100), _ins(6, 300)]),
            5: _tri_def(5, "LiebKS", [_ins(9, 5)]),
            6: _tri_def(6, "LiebGS", [_ins(9, 7)]),
            9: _image(9, "Bild#6", _OPAQUE)}
    payload = _adapt(defs, materials, tmp_path)
    ((_n1, one),) = _kids(payload, "LiebKS")
    ((_n2, two),) = _kids(payload, "LiebGS")
    assert one["proto"] == two["proto"]
    assert [p["name"] for p in payload["protos"]].count("Bild#6") == 1


def test_an_image_follows_the_part_flattened_into_a_component(
        materials, tmp_path, monkeypatch):
    # A small part repeated inside a component melts into its mesh (no
    # budget left to keep it apart): the image it holds is then an object
    # of that component, where the part put it.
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
    assert sorted(_protos(payload)) == ["Bild#6", "Cabinet"]
    assert len(_protos(payload)["Cabinet"]["faces"]) == 1
    xs = [kid["xform"].column(3).x() for _name, kid in
          _kids(payload, "Cabinet")]
    assert xs == pytest.approx([5 * 0.0254, 55 * 0.0254])


@pytest.mark.parametrize("consume", [False, True])
@pytest.mark.parametrize("material, stays", [(_OPAQUE, True),
                                             (_CUTOUT, False)])
def test_a_flattened_group_keeps_its_plain_image_as_a_face(
        materials, tmp_path, monkeypatch, consume, material, stays):
    """Two small copies at the top level, kinds unknown: each is flattened
    to ONE mesh in world coordinates, which holds no objects — the picture
    is a face of it, tested as it stands."""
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


def test_a_tagged_image_leaves_a_flattened_group_with_its_tag(
        materials, tmp_path, monkeypatch):
    # As any tagged placement does there: a face of the mesh would keep
    # showing with the tag hidden.
    from formats import openskp_compat
    monkeypatch.setattr(openskp_compat, "note_model_kinds", lambda model: None)
    openskp_compat.reset_group_definitions()
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(5, 100), _ins(5, 500)]),
            5: _tri_def(5, "Frame", [_ins(9, 5, 40, layer="Photos")]),
            9: _image(9, "Bild#6", _OPAQUE)}
    payload = _adapt(defs, materials, tmp_path)
    images = [g for g in payload["groups"] if g["name"] == "Bild#6"]
    assert [(g["layer"], g["billboard"]) for g in images] == [
        ("Photos", False)] * 2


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
    assert len(fridge["instances"]) == 2 and len(fridge["faces"]) == 1
    assert [name for name, _kid in _kids(payload, "LiebKS")] == ["Bild#6"]
    assert [g for g in payload["groups"] if g["name"] == "Bild#6"] == []
    # Shown twice, through the two copies of what holds it.
    assert _protos(payload)["Bild#6"]["component"] is True


@pytest.mark.parametrize("consume", [False, True])
def test_a_cutout_one_placement_turns_leaves_them_all(
        materials, tmp_path, monkeypatch, consume):
    # One prototype for both copies: the picture cannot be in one and not
    # in the other. It leaves both, turned where it stands free.
    defs = _shared_fridge(monkeypatch, wall_at=[0])
    payload = _adapt(defs, materials, tmp_path, consume)
    fridge = _protos(payload)["LiebKS"]
    assert len(fridge["faces"]) == 1 and fridge["children"] == []
    images = [g for g in payload["groups"] if g["name"] == "Bild#6"]
    assert sorted(g["billboard"] for g in images) == [False, True]


def test_an_untested_cutout_stays_where_it_is(
        materials, tmp_path, monkeypatch):
    """Past the time the attachment tests are given a cut-out reads as a
    plain image: it stays in what holds it, and makes no group outside."""
    monkeypatch.setattr(adapter, "_IMAGE_TEST_BUDGET_S", -1.0)
    payload = _adapt(_kitchen(_CUTOUT), materials, tmp_path, consume=True)
    assert payload["groups"] == []
    assert [name for name, _kid in _kids(payload, "LiebKS")] == ["Bild#6"]


def test_much_placed_prototypes_keep_images_as_faces_untested(
        materials, tmp_path, monkeypatch):
    """The hedge of leaf images: a prototype placed _IMAGE_PROTO_PLACEMENTS
    times keeps its images as its own faces — no object each, and no asking
    where each cut-out stands."""
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)
    n = adapter._IMAGE_PROTO_PLACEMENTS
    defs = {0: _empty(0, "ROOT_MODEL", [_ins(7, 100 * k) for k in range(n)]),
            7: _tri_def(7, "Leaf", [_ins(9, 0, 40), _ins(10, 0, 80)]),
            9: _image(9, "Bild#6", _CUTOUT),
            10: _image(10, "Bild#7", _OPAQUE)}
    monkeypatch.setattr(
        adapter, "_rests_on_a_face",
        lambda *a, **k: pytest.fail("a much-placed cut-out was tested"))
    payload = _adapt(defs, materials, tmp_path)
    assert payload["groups"] == []
    (leaf,) = payload["protos"]
    assert len(leaf["instances"]) == n and len(leaf["faces"]) == 3
    assert leaf["children"] == []


def _gallery(pictures):
    """A wall holding ``pictures`` photos, beside a fridge holding one."""
    return {0: _empty(0, "ROOT_MODEL", [_ins(5, 100), _ins(7, 900)]),
            5: _tri_def(5, "Wall", [_ins(9, 20 * k) for k in
                                    range(pictures)]),
            7: _tri_def(7, "LiebKS", [_ins(9, 5)]),
            9: _image(9, "Bild#6", _OPAQUE)}


def test_too_many_pictures_in_one_parent_are_its_faces(
        materials, tmp_path, monkeypatch):
    """Past _IMAGE_CHILDREN_MAX a parent's pictures are a surface, not
    things to pick: they melt into its faces, on their tag. The fridge
    beside it still holds its photo as an object."""
    monkeypatch.setattr(adapter, "_IMAGE_CHILDREN_MAX", 3)
    defs = _gallery(4)
    defs[5].instances[0].layer = "Photos"
    payload = _adapt(defs, materials, tmp_path)
    wall = _protos(payload)["Wall"]
    assert wall["children"] == [] and len(wall["faces"]) == 1 + 4
    assert [(a or {}).get("layer") for _o, _h, a in wall["faces"]].count(
        "Photos") == 1
    assert [name for name, _kid in _kids(payload, "LiebKS")] == ["Bild#6"]
    assert payload["groups"] == []

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    assert sum(g.name == "Bild#6" for g in _all(scene.groups)) == 1


def test_at_the_limit_a_parent_still_holds_its_pictures(
        materials, tmp_path, monkeypatch):
    monkeypatch.setattr(adapter, "_IMAGE_CHILDREN_MAX", 4)
    payload = _adapt(_gallery(4), materials, tmp_path)
    assert len(_kids(payload, "Wall")) == 4
    assert len(_protos(payload)["Wall"]["faces"]) == 1


def test_too_many_pictures_in_the_model_are_all_faces(
        materials, tmp_path, monkeypatch):
    """The objects are counted per placement of what holds them; past
    _IMAGE_GROUPS_MAX in the whole model none is made."""
    monkeypatch.setattr(adapter, "_IMAGE_GROUPS_MAX", 4)
    payload = _adapt(_gallery(4), materials, tmp_path)     # 4 + 1 objects
    assert _protos(payload)["Wall"]["children"] == []
    assert _protos(payload)["LiebKS"]["children"] == []
    assert len(_protos(payload)["Wall"]["faces"]) == 5
    assert len(_protos(payload)["LiebKS"]["faces"]) == 2
    assert "Bild#6" not in _protos(payload)
