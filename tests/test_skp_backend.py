# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""SKP import seam (``formats/skp.py``) + the OpenSKP adapter
(``formats/skp_openskp.py``): container detection, the parse→apply flow, the
NeedsConverter fallback, and OpenSKP model → payload adaptation (fake model, so
no ``openskp`` package or ``.skp`` file is needed)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.scene import Scene
from core.texture import clear_texture_cache, texture_cache_stats
from formats import skp as skp_format
from formats import skp_openskp


def _skp_header_bytes() -> bytes:
    # Real .skp files start with the format's UTF-16LE "... Model" marker
    # (BOM + the 14 characters below, byte for byte what the reader expects).
    return b"\xff\xfe" + (b"S\x00k\x00e\x00t\x00c\x00h\x00U\x00p\x00"
                          + " Model".encode("utf-16-le"))


def test_detect_format_recognises_a_skp_file(tmp_path):
    p = tmp_path / "m.skp"
    p.write_bytes(_skp_header_bytes() + b"\x00" * 40)
    assert skp_format.detect_format(p) == "skp"


def test_detect_format_unknown_for_non_skp(tmp_path):
    p = tmp_path / "x.skp"
    p.write_bytes(b"not a .skp file at all")
    assert skp_format.detect_format(p) == "unknown"
    assert skp_format.detect_format(tmp_path / "missing.skp") == "unknown"


def test_detect_format_reads_only_the_head(tmp_path, monkeypatch):
    """Detection must not pull the whole file into memory (442 MB for a
    big model) to look at its first bytes: read_bytes is never called,
    and the answer is the same for a file far longer than the head."""
    def whole_file(self):
        raise AssertionError("detect_format read the whole file")
    monkeypatch.setattr(Path, "read_bytes", whole_file)
    p = tmp_path / "big.skp"
    p.write_bytes(_skp_header_bytes() + b"\x00" * (1 << 20))
    assert skp_format.detect_format(p) == "skp"
    z = tmp_path / "zipped.skp"
    z.write_bytes(b"PK\x03\x04" + b"\x00" * 200)
    assert skp_format.detect_format(z) == "skp"
    other = tmp_path / "other.skp"
    other.write_bytes(b"\x00" * 200)
    assert skp_format.detect_format(other) == "unknown"
    assert skp_format.detect_format(tmp_path) == "unknown"     # a folder


def test_unrecognised_file_needs_converter(tmp_path):
    p = tmp_path / "x.skp"
    p.write_bytes(b"garbage")
    assert skp_format.can_handle(p) is False
    with pytest.raises(skp_format.NeedsConverter) as exc:
        skp_format.parse_skp(p)
    assert exc.value.format == "unknown"


def test_backends_status_lists_openskp():
    status = dict(skp_format.backends_status())
    assert "openskp" in status  # availability depends on the optional package


def test_cascade_parses_with_available_backend_and_applies(tmp_path, monkeypatch):
    # A wired backend that recognises the file is used; its payload is applied
    # to the scene as a group.
    class FakeBackend:
        name = "fake"

        def available(self):
            return True

        def supports(self, fmt):
            return fmt == "skp"

        def parse(self, path, progress=None):
            if progress:
                progress(1.0, "done")
            return {"backend": "fake", "groups": [{"name": "g", "faces": [
                ([_V(0, 0), _V(1, 0), _V(1, 1)], [], {"color": [0.2, 0.4, 0.6]})]}]}

    monkeypatch.setattr(skp_format, "_BACKENDS", [FakeBackend()])
    p = tmp_path / "y.skp"
    p.write_bytes(_skp_header_bytes())
    assert skp_format.can_handle(p) is True

    scene = Scene()
    calls = []
    used = skp_format.load_skp(scene, p, progress=lambda f, t: calls.append(t))
    assert used == "fake"
    assert len(scene.groups) == 1
    assert scene.groups[0].name == "g"
    assert calls == ["done"]


def test_empty_parse_falls_back_to_converter(tmp_path, monkeypatch):
    # A backend that recognises the file but yields no geometry must NOT hijack
    # the import — it signals NeedsConverter instead.
    class EmptyBackend:
        name = "empty"

        def available(self):
            return True

        def supports(self, fmt):
            return fmt == "skp"

        def parse(self, path, progress=None):
            return None

    monkeypatch.setattr(skp_format, "_BACKENDS", [EmptyBackend()])
    p = tmp_path / "z.skp"
    p.write_bytes(_skp_header_bytes())
    with pytest.raises(skp_format.NeedsConverter):
        skp_format.parse_skp(p)


def test_a_reader_error_is_logged_with_its_traceback(tmp_path, monkeypatch,
                                                     caplog):
    # #497, #157: the reader's own error was swallowed, so a failed import
    # left nothing to diagnose. The user still gets NeedsConverter.
    class FailingBackend:
        name = "failing"

        def available(self):
            return True

        def supports(self, fmt):
            return fmt == "skp"

        def parse(self, path, progress=None):
            raise ValueError("implausible def entity count")

    monkeypatch.setattr(skp_format, "_BACKENDS", [FailingBackend()])
    p = tmp_path / "legacy.skp"
    p.write_bytes(_skp_header_bytes())
    with caplog.at_level("WARNING", logger="formats.skp"):
        with pytest.raises(skp_format.NeedsConverter):
            skp_format.parse_skp(p)
    [record] = [r for r in caplog.records if r.name == "formats.skp"]
    assert record.levelname == "WARNING"
    assert "failing" in record.getMessage()
    assert "legacy.skp" in record.getMessage()
    assert record.exc_info[0] is ValueError
    assert "implausible def entity count" in caplog.text
    assert "Traceback" in caplog.text


# ---- OpenSKP adapter (fake model) ---------------------------------------------

def _V(x, y, z=0.0):
    from PySide6.QtGui import QVector3D
    return QVector3D(float(x), float(y), float(z))


def _fake_definition(*, id, name, verts, edges, faces, instances=()):
    return NS(
        id=id, name=name,
        vertices={vid: NS(id=vid, x=x, y=y, z=z) for vid, (x, y, z) in verts.items()},
        edges={eid: NS(id=eid, v1_id=a, v2_id=b) for eid, (a, b) in edges.items()},
        faces={fid: NS(id=fid, loops=loops, normal=(0, 0, 1), material_id=None)
               for fid, loops in faces.items()},
        instances=list(instances),
    )


def test_openskp_adapter_resolves_a_face_ring_in_metres():
    # A triangle (inches) → world-space metres (.skp inch = 0.0254 m, Z-up).
    root = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (0, 0, 0), 2: (100, 0, 0), 3: (100, 100, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]},
    )
    model = NS(definitions={0: root})
    payload = skp_openskp._adapt(model, "tri")
    assert payload["backend"] == "openskp"
    faces = payload["groups"][0]["faces"]
    assert len(faces) == 1
    outer, holes, attrs = faces[0]
    xs = sorted(round(p[0], 4) for p in outer)
    assert xs == [0.0, 2.54, 2.54]          # 100 in = 2.54 m
    assert holes == []



@pytest.mark.parametrize("senses, era", [
    ((0, 0, 1, 0), "raw storage bit: 0 forward, 1 reversed"),
    ((1, 1, -1, 1), "documented contract: +1 forward, -1 reversed"),
])
def test_face_ring_reads_the_same_square_under_either_coedge_contract(senses,
                                                                      era):
    # OpenSKP changed what a coedge's flag holds (upstream 0cd14d7). Reading it
    # as a boolean took the SAME endpoint for both +1 and -1, so every polygon
    # with a reversed coedge came out as a self-intersecting star — plaza
    # Yanque lost 68% of its surface and drew as spikes. The ring must come
    # from the loop's connectivity, so both encodings give the real square.
    # Edge 12 is stored 4→3 while the loop walks 3→4: the reversed one.
    defn = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (0, 0, 0), 2: (100, 0, 0), 3: (100, 100, 0), 4: (0, 100, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (4, 3), 13: (4, 1)},
        faces={20: [[]]},
    )
    loop = list(zip((10, 11, 12, 13), senses))
    ring = skp_openskp._ring_raw(defn, loop)
    corners = [(p[0], p[1]) for p in ring]
    square = [(0, 0), (100, 0), (100, 100), (0, 100)]
    assert any(corners == square[k:] + square[:k] for k in range(4)), era


def _placed(payload):
    """The single placed definition's entry. Every top-level instance imports
    as a prototype now (a component placed once is still a component), so the
    material/layer rules below read it there; the classic-group path is what
    is left for subtrees instancing cannot carry (face-me, tagged children)."""
    if payload.get("protos"):
        assert len(payload["protos"]) == 1
        return payload["protos"][0]
    return payload["groups"][0]

def test_openskp_adapter_places_instances_with_transform():
    # Child def placed by an instance translated +100 in on X appears shifted.
    child = _fake_definition(
        id=5, name="Child",
        verts={1: (0, 0, 0), 2: (10, 0, 0), 3: (10, 10, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]},
    )
    inst = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(
        id=0, name="ROOT_MODEL", verts={}, edges={}, faces={}, instances=[inst])
    model = NS(definitions={0: root, 5: child})
    payload = skp_openskp._adapt(model, "inst")
    # The definition keeps its own coordinates and the placement rides on the
    # instance matrix — that is what lets the group know its own axes.
    proto = payload["protos"][0]
    outer = proto["faces"][0][0]
    xs = sorted(round(p[0], 4) for p in outer)
    assert min(xs) == pytest.approx(0.0, abs=1e-4)      # local: 0..10 in
    assert max(xs) == pytest.approx(0.254, abs=1e-4)
    assert len(proto["instances"]) == 1
    from PySide6.QtGui import QVector3D
    placed = proto["instances"][0].map(QVector3D(0.0, 0.0, 0.0))
    assert placed.x() == pytest.approx(2.54, abs=1e-4)  # +100 in on X


def test_openskp_adapter_scales_an_instance_matrix_by_element_12():
    # Issues #865 and #1196: the reader hands over a placement stored with
    # w = 100 as this matrix, the one printed in #1196: 3x3 and translation
    # as stored, and element 12 already the scale, 0.01. A 100 in cube must
    # land as a 1 in cube at x = 20 in, not 100x or 10000x too large.
    child = _fake_definition(
        id=5, name="Big",
        verts={1: (0, 0, 0), 2: (100, 0, 0), 3: (100, 100, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]},
    )
    inst = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1,
                                 2000, 0, 0, 0.01])
    root = _fake_definition(
        id=0, name="ROOT_MODEL", verts={}, edges={}, faces={}, instances=[inst])
    model = NS(definitions={0: root, 5: child})
    payload = skp_openskp._adapt(model, "instw")
    proto = payload["protos"][0]
    assert len(proto["instances"]) == 1
    from PySide6.QtGui import QVector3D
    placed = proto["instances"][0]
    origin = placed.map(QVector3D(0.0, 0.0, 0.0))
    assert origin.x() == pytest.approx(20 * 0.0254, abs=1e-4)
    corner = placed.map(QVector3D(100 * 0.0254, 0.0, 0.0))  # the cube's side
    assert corner.x() - origin.x() == pytest.approx(1 * 0.0254, abs=1e-4)


def test_openskp_adapter_returns_none_without_geometry():
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={}, faces={})
    assert skp_openskp._adapt(NS(definitions={0: root}), "empty") is None


def _vff_skp(tmp_path, thumb_pixels) -> Path:
    """A 2021+ style .skp: the UTF-16 marker, then the ZIP that carries
    the original program's own render of the model in
    ``meta/model_thumbnail.png``."""
    import io
    import zipfile
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QImage
    img = QImage(8, 8, QImage.Format_RGBA8888)
    img.fill(QColor(255, 255, 255))
    for x, y in thumb_pixels:
        img.setPixelColor(x, y, QColor(0, 0, 0))
    raw = QByteArray()
    buf = QBuffer(raw)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("meta/model_thumbnail.png", bytes(raw))
    p = tmp_path / "m.skp"
    p.write_bytes(_skp_header_bytes() + b"VFF" + zbuf.getvalue())
    return p


def _empty_vff_model():
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={}, faces={})
    return NS(definitions={}, root=root, version="{22.0.354}")


def test_an_empty_skp_file_opens_empty_instead_of_asking_for_the_converter(tmp_path):
    # #103: a .skp template with nothing drawn went to the former external
    # converter, so on
    # Windows opening a blank page meant installing a program first.
    skp = _vff_skp(tmp_path, thumb_pixels=[])
    payload = skp_openskp._adapt(_empty_vff_model(), "plantilla", skp_path=skp)
    assert payload is not None and payload["empty"] is True
    assert payload["groups"] == [] and payload["protos"] == []


def test_a_file_whose_thumbnail_shows_geometry_still_falls_back(tmp_path):
    # The parse found nothing but the thumbnail shows something: the parser missed
    # it, and the converter must still get its chance.
    skp = _vff_skp(tmp_path, thumb_pixels=[(3, 3)])
    assert skp_openskp._adapt(_empty_vff_model(), "m", skp_path=skp) is None


def test_an_empty_legacy_file_still_falls_back(tmp_path):
    # Before 2021 there is no thumbnail to ask, so no way to be sure.
    skp = _vff_skp(tmp_path, thumb_pixels=[])
    model = _empty_vff_model()
    model.version = "{17.2.2555}"
    assert skp_openskp._adapt(model, "m", skp_path=skp) is None


def test_parse_skp_accepts_an_empty_payload(tmp_path, monkeypatch):
    p = tmp_path / "m.skp"
    p.write_bytes(_skp_header_bytes() + b"\x00" * 40)
    monkeypatch.setattr(skp_format._OpenSkpBackend, "parse",
                        lambda self, path, progress=None: {
                            "backend": "openskp", "groups": [], "protos": [],
                            "empty": True})
    monkeypatch.setattr(skp_format._OpenSkpBackend, "available",
                        lambda self: True)
    payload = skp_format.parse_skp(p)
    scene = Scene()
    assert skp_format.apply_payload(scene, payload) == "openskp"
    assert scene.groups == []


def test_openskp_adapter_resolves_face_colours_via_materials_by_id():
    # Face.material_id → SkpModel.materials_by_id (our upstream PR openskp#3)
    # → IngeTrazo attrs["color"] in 0..1. A model without the join (PyPI
    # 0.2.0) simply imports uncoloured.
    root = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (0, 0, 0), 2: (10, 0, 0), 3: (10, 10, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]},
    )
    root.faces[20].material_id = 29491
    mat = NS(name="Wood", color=(255, 0, 51), transparency=1.0, id=29491)

    with_join = NS(definitions={0: root}, materials_by_id={29491: mat})
    attrs = skp_openskp._adapt(with_join, "m")["groups"][0]["faces"][0][2]
    assert attrs == {"color": [1.0, 0.0, 0.2], "mat": "Wood"}

    without_join = NS(definitions={0: root})   # PyPI 0.2.0: no materials_by_id
    attrs = skp_openskp._adapt(without_join, "m")["groups"][0]["faces"][0][2]
    assert attrs is None


def test_openskp_adapter_extracts_textures_to_the_app_cache(tmp_path, monkeypatch):
    # Material.texture (our upstream PR openskp#4) → attrs["texture"] with the
    # image written to the app's own texture cache — NEVER next to the .skp,
    # whose folder the import must leave untouched — and the tile in metres.
    root = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (0, 0, 0), 2: (10, 0, 0), 3: (10, 10, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]},
    )
    root.faces[20].material_id = 5
    tex = NS(filename="glass.jpg", width=24.0, height=12.0,
             data=b"\xff\xd8fakejpeg")
    mat = NS(name="Glass", color=(8, 201, 241), transparency=0.5,
             id=5, texture=tex)
    model = NS(definitions={0: root}, materials_by_id={5: mat})

    cache = tmp_path / "cache"
    monkeypatch.setenv("INGETRAZO_TEXTURE_CACHE", str(cache))
    src = tmp_path / "docs"
    src.mkdir()
    skp = src / "casa.skp"
    skp.write_bytes(b"")
    attrs = skp_openskp._adapt(model, "casa", skp_path=skp)
    attrs = attrs["groups"][0]["faces"][0][2]

    img = Path(attrs["texture"]["path"])
    assert img.parent.parent == cache / "skp"
    assert img.name == "glass.jpg"
    assert img.read_bytes() == b"\xff\xd8fakejpeg"
    # The .skp's own folder is left exactly as it was.
    assert list(src.iterdir()) == [skp]
    assert attrs["texture"]["sw"] == pytest.approx(24 * 0.0254)   # 0.6096 m
    assert attrs["texture"]["sh"] == pytest.approx(12 * 0.0254)


def test_texture_cache_dir_is_per_file_and_clearable(tmp_path, monkeypatch):
    # Same .skp → same folder (a re-import reuses the images); an edited file
    # (new size/mtime) → its own folder; clearing wipes the lot.
    cache = tmp_path / "cache"
    monkeypatch.setenv("INGETRAZO_TEXTURE_CACHE", str(cache))
    skp = tmp_path / "casa.skp"
    skp.write_bytes(b"one")
    first = skp_openskp._texture_dir(skp)
    assert first == skp_openskp._texture_dir(skp)
    assert first.parent == cache / "skp"

    (first / "t.png").write_bytes(b"img")
    assert texture_cache_stats() == (1, 3)

    skp.write_bytes(b"edited, longer")
    assert skp_openskp._texture_dir(skp) != first

    assert clear_texture_cache() == 1
    assert not cache.exists()
    assert texture_cache_stats() == (0, 0)


def _tri_def(id, name, instances=()):
    # The loop connects head-to-tail like a real one: edge 12 (3→1) is walked
    # first, so the ring starts at vertex 1. The adapter reads the ring from
    # that connectivity, not from the flag — see _ring_raw.
    return _fake_definition(
        id=id, name=name,
        verts={1: (0, 0, 0), 2: (10, 0, 0), 3: (10, 10, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(12, 1), (10, 1), (11, 1)]]},
        instances=instances,
    )


def test_openskp_adapter_groups_per_top_level_instance():
    # Root loose faces -> one group named after the file; each top-level
    # instance -> its own group carrying the DEFINITION's name (as in the .skp).
    child = _tri_def(5, "Farola")
    ins = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _tri_def(0, "ROOT_MODEL", instances=[ins])
    payload = skp_openskp._adapt(NS(definitions={0: root, 5: child}), "obra")

    # The root's loose faces stay a group; the placed definition is a proto.
    assert sorted(g["name"] for g in payload["groups"]) == ["obra"]
    assert [p["name"] for p in payload["protos"]] == ["Farola"]
    assert len(payload["protos"][0]["instances"]) == 1


def test_openskp_adapter_shares_repeated_components(monkeypatch):
    # A definition placed twice above the sharing thresholds becomes ONE
    # prototype with two placement matrices — not two flattened copies.
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)

    child = _tri_def(5, "Arbol")
    i1 = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    i2 = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[i1, i2])
    payload = skp_openskp._adapt(NS(definitions={0: root, 5: child}), "obra")

    assert payload["groups"] == []
    assert len(payload["protos"]) == 1
    proto = payload["protos"][0]
    assert proto["name"] == "Arbol"
    assert len(proto["instances"]) == 2
    # Prototype geometry is LOCAL (translation lives in the matrices).
    xs = [round(p[0], 4) for p in proto["faces"][0][0]]
    assert max(xs) == pytest.approx(10 * 0.0254)

    # apply_payload: two instance Groups SHARING one prototype mesh.
    scene = Scene()
    skp_format.apply_payload(scene, payload)
    inst = [g for g in scene.groups if g.xform is not None]
    assert len(inst) == 2
    assert inst[0].mesh is inst[1].mesh


def test_openskp_adapter_inherits_instance_material():
    # The .skp "paint the component" rule: faces with material None inherit the
    # enclosing instance's material_id (upstream PR openskp#5).
    child = _tri_def(5, "Banca")            # faces carry material_id None
    ins = NS(ref_idx=5, material_id=77,
             matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[ins])
    wood = NS(name="Wood", color=(255, 0, 0), transparency=1.0, id=77,
              texture=None)
    model = NS(definitions={0: root, 5: child}, materials_by_id={77: wood})
    payload = skp_openskp._adapt(model, "obra")

    attrs = _placed(payload)["faces"][0][2]
    # Painting the component paints BOTH sides of its default faces (the
    # back inherits too), so the face arrives two-sided.
    assert attrs == {"color": [1.0, 0.0, 0.0], "mat": "Wood", "back": True}


def test_openskp_adapter_face_material_beats_inherited():
    child = _tri_def(5, "Banca")
    child.faces[20].material_id = 88        # face's own material wins
    ins = NS(ref_idx=5, material_id=77,
             matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[ins])
    mats = {77: NS(name="W", color=(255, 0, 0), transparency=1, id=77,
                   texture=None),
            88: NS(name="B", color=(0, 0, 255), transparency=1, id=88,
                   texture=None)}
    model = NS(definitions={0: root, 5: child}, materials_by_id=mats)
    payload = skp_openskp._adapt(model, "obra")

    # The face's OWN material fronts; the unpainted back side shows the
    # instance's inherited paint (the .skp two-sided rule).
    assert _placed(payload)["faces"][0][2] == {
        "color": [0.0, 0.0, 1.0], "mat": "B",
        "back": {"color": [1.0, 0.0, 0.0], "mat": "W"}}


def test_openskp_adapter_bakes_positioned_texture_uvs(tmp_path):
    # A face with Face.uv_transform (upstream PR openskp#6) gets exact
    # per-face UVs baked as the "uvw" affine. Ground truth from the
    # controlled .skp file: 1x1 m square, texture rotated 90 deg,
    # 48x48 in tile — stored matrix maps texture->plane (invert to use).
    from core.texture import affine_uv

    root = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (82.64, 0, 0), 2: (122.01, 0, 0), 3: (122.01, 39.37, 0),
               4: (82.64, 39.37, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 4), 13: (4, 1)},
        # Head-to-tail, starting on the coedge that arrives at vertex 1.
        faces={20: [[(13, 1), (10, 1), (11, 1), (12, 1)]]},
    )
    root.faces[20].material_id = 5
    root.faces[20].normal = (0.0, 0.0, 1.0)
    root.faces[20].uv_transform = (0.0, 1.0, 0.0,
                                   -1.0, 0.0, 0.0,
                                   96.0, -96.0, 1.0)
    tex = NS(filename="c.jpg", width=48.0, height=48.0, data=b"\xff\xd8x")
    mat = NS(name="C", color=(1, 2, 3), transparency=1.0, id=5, texture=tex)
    model = NS(definitions={0: root}, materials_by_id={5: mat})

    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)
    outer, holes, attrs = payload["groups"][0]["faces"][0]
    uvw = attrs["texture"]["uvw"]
    uvs = affine_uv(uvw, outer)
    expect = [(2.0, 0.2784), (2.0, -0.5418), (2.8202, -0.5418),
              (2.8202, 0.2784)]
    for (u, v), (ue, ve) in zip(uvs, expect):
        assert u == pytest.approx(ue, abs=2e-3)
        assert v == pytest.approx(ve, abs=2e-3)


def test_openskp_adapter_image_entities_become_billboards(tmp_path):
    # A def with is_image=True (upstream PR openskp#8) placed by an instance
    # becomes its OWN group; a cutout texture (real alpha) marks it as a
    # face-me billboard, an opaque photo stays a static panel.
    from PySide6.QtGui import QImage

    cutout = tmp_path / "toro.png"
    img = QImage(4, 4, QImage.Format_RGBA8888)
    img.fill(0x00000000)          # fully transparent pixels -> cutout
    img.save(str(cutout), "PNG")
    opaque = tmp_path / "mural.png"
    img2 = QImage(4, 4, QImage.Format_RGB888)
    img2.fill(0xFF8080FF)
    img2.save(str(opaque), "PNG")

    def image_def(id, name, mid):
        d = _tri_def(id, name)
        d.faces[20].material_id = mid
        d.is_image = True
        return d

    toro = image_def(5, "imagen#1", 51)
    mural = image_def(6, "imagen#2", 52)
    i1 = NS(ref_idx=5, material_id=None,
            matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    i2 = NS(ref_idx=6, material_id=None,
            matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[i1, i2])
    mats = {51: NS(name="T", color=(1, 1, 1), transparency=1, id=51,
                   texture=NS(filename="toro.png", width=48.0, height=48.0,
                              data=cutout.read_bytes())),
            52: NS(name="M", color=(1, 1, 1), transparency=1, id=52,
                   texture=NS(filename="mural.png", width=48.0, height=48.0,
                              data=opaque.read_bytes()))}
    model = NS(definitions={0: root, 5: toro, 6: mural},
               materials_by_id=mats)
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)

    by_name = {g["name"]: g for g in payload["groups"]}
    assert by_name["imagen#1"]["billboard"] is True     # cutout -> face-me
    assert by_name["imagen#2"]["billboard"] is False    # opaque -> static

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    bb = {g.name: g.billboard for g in scene.groups}
    assert bb["imagen#1"] == "mesh"
    assert bb["imagen#2"] is False


def test_a_cutout_image_stuck_on_a_face_stays_put(tmp_path):
    # #429 (audioinnovation.skp): logos with transparency glued to a device
    # turned to face the camera — the file has no face-me flag for images,
    # the cutout guess did it. Lying on a face (here a face of ANOTHER
    # component, as in that file, 0.5 mm off it) keeps one static; a cutout
    # standing free — the plaza's bull — still turns.
    from PySide6.QtGui import QImage

    cutout = tmp_path / "logo.png"
    img = QImage(4, 4, QImage.Format_RGBA8888)
    img.fill(0x00000000)
    img.save(str(cutout), "PNG")

    def image_def(id, name):
        d = _tri_def(id, name)
        d.faces[20].material_id = 51
        d.is_image = True
        return d

    panel = _fake_definition(
        id=7, name="Equipo",
        verts={1: (-10, -10, 0), 2: (30, -10, 0), 3: (30, 30, 0),
               4: (-10, 30, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 4), 13: (4, 1)},
        faces={20: [[(13, 1), (10, 1), (11, 1), (12, 1)]]})
    ident = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    root = _fake_definition(
        id=0, name="ROOT_MODEL", verts={}, edges={}, faces={}, instances=[
            NS(ref_idx=7, material_id=None, matrix=ident + [0, 0, -0.02, 1]),
            NS(ref_idx=5, material_id=None, matrix=ident + [0, 0, 0, 1]),
            NS(ref_idx=6, material_id=None, matrix=ident + [0, 0, 100, 1])])
    mats = {51: NS(name="L", color=(1, 1, 1), transparency=1, id=51,
                   texture=NS(filename="logo.png", width=48.0, height=48.0,
                              data=cutout.read_bytes()))}
    model = NS(definitions={0: root, 5: image_def(5, "logo"),
                            6: image_def(6, "toro"), 7: panel},
               materials_by_id=mats)
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)

    by_name = {g["name"]: g for g in payload["groups"]}
    assert by_name["logo"]["billboard"] is False        # glued -> static
    assert by_name["toro"]["billboard"] is True         # free -> face-me


def test_openskp_adapter_default_mapping_is_local(tmp_path, monkeypatch):
    # The .skp format's default texture mapping runs in the component's LOCAL frame:
    # two copies of the same textured component must sample the same patch of
    # the tile (identical UVs), regardless of where each copy sits in world.
    from core.texture import affine_uv
    from formats import openskp_compat
    # Kinds unknown: each small copy stays a flattened group to read UVs from.
    monkeypatch.setattr(openskp_compat, "note_model_kinds", lambda model: None)
    openskp_compat.reset_group_definitions()
    from PySide6.QtGui import QImage

    png = tmp_path / "wood.png"
    img = QImage(4, 4, QImage.Format_RGB888)
    img.fill(0xFF884422)
    img.save(str(png), "PNG")

    child = _tri_def(5, "Banca")
    child.faces[20].material_id = 9
    child.faces[20].normal = (0.0, 0.0, 1.0)
    tex = NS(filename="wood.png", width=60.0, height=60.0,
             data=png.read_bytes())
    mat = NS(name="Wood", color=(1, 1, 1), transparency=1.0, id=9,
             texture=tex)
    i1 = NS(ref_idx=5, material_id=None,
            matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    i2 = NS(ref_idx=5, material_id=None,
            matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 500, 300, 0, 1])  # far away
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[i1, i2])
    model = NS(definitions={0: root, 5: child}, materials_by_id={9: mat})
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)

    uv_sets = []
    for gp in payload["groups"]:
        outer, holes, attrs = gp["faces"][0]
        uvw = attrs["texture"]["uvw"]
        uv_sets.append([(round(u, 5), round(v, 5))
                        for u, v in affine_uv(uvw, outer)])
    assert len(uv_sets) == 2
    assert uv_sets[0] == uv_sets[1]     # both copies sample identically


def test_openskp_adapter_own_back_material_beats_instance_paint():
    # The .skp precedence: a face's OWN material (even on its back) wins over
    # the enclosing instance's paint. The bullring case: group painted blue,
    # faces carrying grey on their backs — must import grey, not blue.
    child = _tri_def(5, "Toril")
    child.faces[20].material_id = None
    child.faces[20].back_material_id = 30      # grey, on the back
    child.faces[20].normal = (0.0, 0.0, 1.0)
    ins = NS(ref_idx=5, material_id=40,        # instance painted blue
             matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[ins])
    mats = {30: NS(name="Grey", color=(128, 128, 128), transparency=1,
                   id=30, texture=None),
            40: NS(name="Blue", color=(65, 105, 225), transparency=1,
                   id=40, texture=None)}
    model = NS(definitions={0: root, 5: child}, materials_by_id=mats)
    payload = skp_openskp._adapt(model, "m")

    attrs = _placed(payload)["faces"][0][2]
    assert attrs == {"color": [128 / 255.0] * 3,
                     "mat": "Grey"}                 # grey, not blue


def test_openskp_adapter_back_painted_face_flips_and_paints():
    # A face painted ONLY on its back (Face.back_material_id, upstream PR
    # openskp#11 — the garden-bed case) imports flipped with the back
    # material, so the painted side fronts like it does in the .skp.
    root = _tri_def(0, "ROOT_MODEL")
    root.faces[20].material_id = None
    root.faces[20].back_material_id = 7
    root.faces[20].normal = (0.0, 0.0, 1.0)
    grass = NS(name="Grass", color=(0, 200, 0), transparency=1.0, id=7,
               texture=None)
    model = NS(definitions={0: root}, materials_by_id={7: grass})
    payload = skp_openskp._adapt(model, "m")

    outer, holes, attrs = payload["groups"][0]["faces"][0]
    assert attrs == {"color": [0.0, 200 / 255.0, 0.0], "mat": "Grass"}
    # ring reversed: the original raw order was v(0,0),(10,0),(10,10) —
    # flipped means the first output vertex is the original last one.
    assert (round(outer[0][0], 3), round(outer[0][1], 3)) == (0.254, 0.254)


def test_openskp_adapter_face_camera_component_becomes_billboard():
    # A def with always_faces_camera=True (upstream PR openskp#9) — e.g. the
    # classic 2D person "Susan", plain colours, no texture — flattens into
    # its own billboard group. The flag decides; no alpha heuristic needed.
    susan = _tri_def(5, "Susan")
    susan.always_faces_camera = True
    susan.faces[20].material_id = 9
    ins = NS(ref_idx=5, material_id=None,
             matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[ins])
    mats = {9: NS(name="Shirt", color=(0, 128, 0), transparency=1, id=9,
                  texture=None)}
    model = NS(definitions={0: root, 5: susan}, materials_by_id=mats)
    payload = skp_openskp._adapt(model, "m")

    g = {gp["name"]: gp for gp in payload["groups"]}["Susan"]
    assert g["billboard"] is True
    assert g["faces"][0][2] == {"color": [0.0, 128 / 255.0, 0.0],
                                "mat": "Shirt"}

    scene = Scene()
    skp_format.apply_payload(scene, payload)
    assert next(gr.billboard for gr in scene.groups
                if gr.name == "Susan") == "mesh"


def test_openskp_adapter_splits_prototypes_by_inherited_material(monkeypatch):
    # The same component painted red and green as a whole must NOT share one
    # prototype — one proto per inherited material.
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)

    child = _tri_def(5, "Poste")
    i_red = NS(ref_idx=5, material_id=1,
               matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    i_red2 = NS(ref_idx=5, material_id=1,
                matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 0, 0, 1])
    i_green = NS(ref_idx=5, material_id=2,
                 matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[i_red, i_red2, i_green])
    mats = {1: NS(name="R", color=(255, 0, 0), transparency=1, id=1,
                  texture=None),
            2: NS(name="G", color=(0, 255, 0), transparency=1, id=2,
                  texture=None)}
    model = NS(definitions={0: root, 5: child}, materials_by_id=mats)
    payload = skp_openskp._adapt(model, "obra")

    assert len(payload["protos"]) == 2      # one per inherited material
    counts = sorted(len(p["instances"]) for p in payload["protos"])
    assert counts == [1, 2]                 # 2 red copies share, 1 green alone
    colors = sorted(p["faces"][0][2]["color"] for p in payload["protos"])
    assert colors == [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0]]


def test_openskp_adapter_translucent_material_carries_opacity(tmp_path):
    # Material.transparency < 1 (useTrans, upstream PR openskp#12) becomes
    # attrs["opacity"] — and survives the default-mapping uvw baking.
    from PySide6.QtGui import QImage
    png = tmp_path / "glass.png"
    img = QImage(4, 4, QImage.Format_RGB888)
    img.fill(0xFF6495ED)
    img.save(str(png), "PNG")

    root = _tri_def(0, "ROOT_MODEL")
    root.faces[20].material_id = 9
    root.faces[20].normal = (0.0, 0.0, 1.0)
    tex = NS(filename="glass.png", width=48.0, height=48.0,
             data=png.read_bytes())
    mat = NS(name="Glass", color=(100, 149, 237), transparency=0.27, id=9,
             texture=tex)
    model = NS(definitions={0: root}, materials_by_id={9: mat})
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)

    attrs = payload["groups"][0]["faces"][0][2]
    assert attrs["opacity"] == 0.27
    assert "uvw" in attrs["texture"]      # baking kept the opacity alongside


def test_openskp_adapter_colorized_material_tints_shared_texture(tmp_path):
    # A colourized copy ("[Name]1", type="2" — upstream PR: colorized flag)
    # shares the source material's image bytes; the adapter must write a
    # RE-TINTED copy under its own name (the base texture stays pristine)
    # with the cutout alpha preserved.
    from PySide6.QtGui import QImage, qRgba
    png = tmp_path / "fence.png"
    img = QImage(4, 4, QImage.Format_RGBA8888)
    img.fill(qRgba(200, 200, 200, 255))          # grey weave...
    img.setPixel(0, 0, qRgba(0, 0, 0, 0))        # ...with a cutout hole
    img.save(str(png), "PNG")
    base_bytes = png.read_bytes()

    root = _tri_def(0, "ROOT_MODEL")
    root.faces[20].material_id = 7
    root.faces[20].normal = (0.0, 0.0, 1.0)
    tex = NS(filename="fence.png", width=2.75, height=2.75, data=base_bytes)
    mat = NS(name="[Fence]1", color=(27, 135, 59), transparency=1.0, id=7,
             texture=tex, colorized=True, colorize_type=0)
    model = NS(definitions={0: root}, materials_by_id={7: mat})
    skp = tmp_path / "m.skp"
    skp.write_bytes(b"")
    payload = skp_openskp._adapt(model, "m", skp_path=skp)

    attrs = payload["groups"][0]["faces"][0][2]
    path = attrs["texture"]["path"]
    assert path.endswith("7_fence.png")          # own name, base untouched
    out = QImage(path).convertToFormat(QImage.Format_RGBA8888)
    assert out.pixelColor(0, 0).alpha() == 0     # cutout survived the tint
    c = out.pixelColor(2, 2)
    assert c.green() > c.red() and c.green() > c.blue()   # shifted to green


# ---- Layers (.skp tags) -------------------------------------------------------


def test_openskp_adapter_carries_file_layers_with_visibility():
    # The file's layers travel on the payload with their hidden state; the
    # model's DEFAULT layer never travels (it IS IngeTrazo's default layer).
    root = _tri_def(0, "ROOT_MODEL")
    model = NS(definitions={0: root}, layers=[
        NS(name="Layer0", visible=True, default=True),
        NS(name="Muros", visible=True, default=False),
        NS(name="Curvas", visible=False, default=False),
    ])
    payload = skp_openskp._adapt(model, "m")
    assert payload["layers"] == [{"name": "Muros", "visible": True},
                                 {"name": "Curvas", "visible": False}]


def test_openskp_adapter_top_level_instance_layer_on_group():
    child = _tri_def(5, "Arbol")
    inst = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
              layer="Vegetacion")
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[inst])
    payload = skp_openskp._adapt(NS(definitions={0: root, 5: child}), "m")
    # The tag rides per PLACEMENT now (copies of one component can sit on
    # different layers), which is the same mechanism nested tagged instances
    # already used.
    assert _placed(payload)["instance_layers"] == ["Vegetacion"]


def test_openskp_adapter_keeps_a_nested_tagged_instance_a_tagged_child():
    # A TAGGED instance nested inside an untagged container must stay an
    # object of its own carrying the layer — reference chunks hide whole
    # groups, so flattening it per-face would make the layer toggle a no-op.
    # It stays INSIDE its container, as a child with its tag.
    leaf = _tri_def(7, "Planta")
    tagged = NS(ref_idx=7, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                layer="plantas")
    container = _fake_definition(id=5, name="Jardinera", verts={}, edges={},
                                 faces={}, instances=[tagged])
    top = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[top])
    payload = skp_openskp._adapt(
        NS(definitions={0: root, 5: container, 7: leaf}), "m")
    by_name = {p["name"]: p for p in payload["protos"]}
    (kid,) = by_name["Jardinera"]["children"]
    assert kid["layer"] == "plantas"
    assert len(payload["protos"][kid["proto"]]["faces"]) == 1
    assert by_name["Jardinera"]["faces"] == []      # not flattened into it


def test_openskp_adapter_face_layer_lands_in_attrs():
    root = _tri_def(0, "ROOT_MODEL")
    root.faces[20].layer = "Banderas"
    payload = skp_openskp._adapt(NS(definitions={0: root}), "m")
    attrs = payload["groups"][0]["faces"][0][2]
    assert attrs["layer"] == "Banderas"


def test_a_faces_own_tag_arrives_by_name_not_by_its_id(tmp_path):
    # #700 (@Aaron1992): openskp hands a face's tag as its id in the file,
    # an instance's as its name. A roof tagged "Roof" landed on a layer
    # called 11, so hiding "Roof" left the roof on screen. Written with
    # openskp's own builder, so the ids are the real ones.
    create = pytest.importorskip("openskp.create")
    b = create.SkpBuilder()
    roof = b.add_layer("Roof")
    with b.add_component_definition("House") as house:
        house.add_face([(0, 0, 0), (100, 0, 0), (100, 0, 100), (0, 0, 100)])
        house.add_face([(0, 0, 100), (100, 0, 100), (100, 50, 100),
                        (0, 50, 100)], layer=roof)
    b.add_instance(house)
    path = tmp_path / "roof.skp"
    b.save(str(path))
    scene = Scene()
    skp_format.apply_payload(scene, skp_format.parse_skp(path))
    layers = sorted(str(f.attrs.get("layer")) for g in scene.groups
                    for f in g.mesh.faces)
    assert layers == ["None", "Roof"]
    assert "Roof" in [ly.name for ly in scene.layers]


def test_installed_openskp_shared_edge_keeps_both_face_rings(tmp_path):
    """Exercise the pinned parser's real coedges, including a reversed edge."""
    openskp = pytest.importorskip("openskp")
    create = pytest.importorskip("openskp.create")
    builder = create.SkpBuilder()
    with builder.add_component_definition("Square") as square:
        square.add_face([(0, 0, 0), (10, 0, 0), (10, 10, 0)])
        square.add_face([(0, 0, 0), (10, 10, 0), (0, 10, 0)])
    builder.add_instance(square)
    path = tmp_path / "shared-edge.skp"
    builder.save(str(path))
    model = openskp.SkpFile.open(path).parse()
    definition = next(d for d in model.definitions.values() if d.name == "Square")
    assert len(definition.faces) == 2
    uses = {}
    for face in definition.faces.values():
        for edge_id, sense in face.loops[0]:
            uses.setdefault(edge_id, []).append(sense)
        ring = skp_openskp._ring_raw(definition, face.loops[0])
        assert ring is not None and len(set(ring)) == 3
        twice_area = sum(a[0] * b[1] - b[0] * a[1]
                         for a, b in zip(ring, ring[1:] + ring[:1]))
        assert twice_area == pytest.approx(100.0)
    assert any(set(senses) == {-1, 1} for senses in uses.values())


def test_resolve_face_layers_reads_the_root_s_loose_geometry():
    """The root is apart from ``definitions``: its faces and edges kept the
    raw tag id as their layer."""
    from types import SimpleNamespace as NS

    from formats import openskp_compat
    face, edge, plain = NS(layer=9), NS(layer=9), NS(layer=8)
    model = NS(definitions={}, root=NS(faces={1: face},
                                       edges={2: edge, 3: plain}))
    openskp_compat._parse_tables.layers = {8: "Layer0", 9: "Roof"}
    try:
        assert openskp_compat.resolve_face_layers(model) == 3
    finally:
        openskp_compat._parse_tables.layers = {}
    assert (face.layer, edge.layer, plain.layer) == ("Roof", "Roof", "")


def test_resolve_face_layers_leaves_names_and_drops_the_default_tag():
    from formats import openskp_compat
    faces = {1: NS(layer=11), 2: NS(layer=1), 3: NS(layer="Muros"),
             4: NS(layer=None), 5: NS(layer=99)}
    openskp_compat._parse_tables.layers = {1: "Layer0", 11: "Roof"}
    try:
        n = openskp_compat.resolve_face_layers(
            NS(definitions={0: NS(faces=faces)}))
    finally:
        openskp_compat._parse_tables.layers = {}
    assert n == 3
    assert [faces[i].layer for i in range(1, 6)] == \
        ["Roof", "", "Muros", None, ""]


def test_apply_payload_registers_layers_and_assigns_groups():
    from core.layers import Layer
    scene = Scene()
    scene.layers.append(Layer("Muros", visible=False))   # user's own state
    tri = [_V(0, 0), _V(1, 0), _V(1, 1)]
    payload = {
        "backend": "openskp",
        "layers": [{"name": "Muros", "visible": True},
                   {"name": "Curvas", "visible": False}],
        "groups": [{"name": "g", "faces": [(tri, [], None)],
                    "soft_edges": [], "layer": "Curvas"}],
        "protos": [{"name": "p", "faces": [(tri, [], None)], "soft_edges": [],
                    "instances": [None, None],
                    "instance_layers": ["Muros", None]}],
    }
    from PySide6.QtGui import QMatrix4x4
    payload["protos"][0]["instances"] = [QMatrix4x4(), QMatrix4x4()]
    skp_format.apply_payload(scene, payload)
    by_name = {ly.name: ly for ly in scene.layers}
    assert by_name["Curvas"].visible is False            # file state honoured
    assert by_name["Muros"].visible is False             # user state untouched
    assert scene.groups[0].layer == "Curvas"
    proto_layers = [getattr(g, "layer", None) for g in scene.groups[1:]]
    assert proto_layers == ["Muros", None]


def test_snapshot_import_undo_reverts_added_layers():
    from core.history import History, SnapshotImport
    scene = Scene()
    payload = {
        "backend": "openskp",
        "layers": [{"name": "Curvas", "visible": False}],
        "groups": [{"name": "g", "faces": [
            ([_V(0, 0), _V(1, 0), _V(1, 1)], [], None)], "soft_edges": []}],
        "protos": [],
    }
    history = History(scene)
    history.execute(SnapshotImport(
        lambda s: skp_format.apply_payload(s, payload)))
    assert any(ly.name == "Curvas" for ly in scene.layers)
    history.undo()
    assert not any(ly.name == "Curvas" for ly in scene.layers)
    history.redo()
    assert any(ly.name == "Curvas" for ly in scene.layers)


# ---- Scenes (.skp pages) ------------------------------------------------------


def test_openskp_adapter_carries_scenes_in_metres():
    root = _tri_def(0, "ROOT_MODEL")
    model = NS(definitions={0: root}, pages=[
        NS(name="Escena1", eye=(100.0, 0.0, 0.0), target=(0.0, 0.0, 0.0),
           up=(0.0, 0.0, 1.0), fov=35.0, parallel=True, ortho_height=100.0,
           hidden_layers=["Curvas"]),
    ])
    payload = skp_openskp._adapt(model, "m")
    sc = payload["scenes"][0]
    assert sc["name"] == "Escena1"
    assert sc["eye"] == pytest.approx([2.54, 0.0, 0.0])
    assert sc["parallel"] is True
    assert sc["ortho_height"] == pytest.approx(2.54)
    assert sc["hidden_layers"] == ["Curvas"]


def test_apply_payload_creates_saved_views_once():
    scene = Scene()
    tri = [_V(0, 0), _V(1, 0), _V(1, 1)]
    payload = {
        "backend": "openskp", "protos": [],
        "groups": [{"name": "g", "faces": [(tri, [], None)],
                    "soft_edges": []}],
        "scenes": [{"name": "Escena1", "eye": [10.0, 0.0, 0.0],
                    "target": [0.0, 0.0, 0.0], "up": [0.0, 0.0, 1.0],
                    "fov": 35.0, "parallel": False,
                    "hidden_layers": ["Curvas"]}],
    }
    skp_format.apply_payload(scene, payload)
    assert [v.name for v in scene.saved_views] == ["Escena1"]
    v = scene.saved_views[0]
    assert v.distance == pytest.approx(10.0)
    assert v.fov_deg == 35.0
    assert v.hidden_layers == ["Curvas"]
    # Re-import: same name → not duplicated.
    skp_format.apply_payload(scene, payload)
    assert len(scene.saved_views) == 1


def test_snapshot_import_undo_reverts_added_views():
    from core.history import History, SnapshotImport
    scene = Scene()
    payload = {
        "backend": "openskp", "protos": [],
        "groups": [{"name": "g", "faces": [
            ([_V(0, 0), _V(1, 0), _V(1, 1)], [], None)], "soft_edges": []}],
        "scenes": [{"name": "Escena1", "eye": [10.0, 0.0, 0.0],
                    "target": [0.0, 0.0, 0.0], "up": [0.0, 0.0, 1.0]}],
    }
    history = History(scene)
    history.execute(SnapshotImport(
        lambda s: skp_format.apply_payload(s, payload)))
    assert [v.name for v in scene.saved_views] == ["Escena1"]
    history.undo()
    assert scene.saved_views == []
    history.redo()
    assert [v.name for v in scene.saved_views] == ["Escena1"]


# ---- Dimensions (.skp linear dimensions) --------------------------------------


def test_openskp_adapter_carries_dimensions_in_metres():
    root = _tri_def(0, "ROOT_MODEL")
    model = NS(definitions={0: root}, dimensions=[
        NS(a=(0.0, 0.0, 0.0), b=(0.0, 0.0, 100.0), offset=20.0,
           normal=(-1.0, 0.0, 0.0), plane_x=(0.0, 1.0, 0.0), text=""),
    ])
    payload = skp_openskp._adapt(model, "m")
    dm = payload["dimensions"][0]
    assert dm["a"] == pytest.approx([0.0, 0.0, 0.0])
    assert dm["b"] == pytest.approx([0.0, 0.0, 2.54])       # 100 in = 2.54 m
    assert dm["offset"] == pytest.approx(0.508)             # 20 in
    assert dm["normal"] == [-1.0, 0.0, 0.0]


def test_apply_payload_creates_dimensions_with_perpendicular_offset():
    scene = Scene()
    payload = {
        "backend": "openskp", "protos": [],
        "groups": [{"name": "g", "faces": [
            ([_V(0, 0), _V(1, 0), _V(1, 1)], [], None)], "soft_edges": []}],
        # a 2 m vertical segment, offset 0.5 m, plane normal along -X →
        # the dimension line sits along the in-plane perpendicular (±Y).
        "dimensions": [{"a": [0.0, 0.0, 0.0], "b": [0.0, 0.0, 2.0],
                        "offset": 0.5, "normal": [-1.0, 0.0, 0.0]}],
    }
    skp_format.apply_payload(scene, payload)
    assert len(scene.dimensions) == 1
    d = scene.dimensions[0]
    assert d.value() == pytest.approx(2.0)                  # measured length
    assert d.label() == "2.00 m"
    # offset vector is perpendicular to the segment (no Z component) and 0.5 m.
    assert d.offset.z() == pytest.approx(0.0)
    assert d.offset.length() == pytest.approx(0.5)


def test_apply_payload_skips_degenerate_dimension():
    scene = Scene()
    payload = {
        "backend": "openskp", "protos": [],
        "groups": [{"name": "g", "faces": [
            ([_V(0, 0), _V(1, 0), _V(1, 1)], [], None)], "soft_edges": []}],
        "dimensions": [{"a": [1.0, 1.0, 1.0], "b": [1.0, 1.0, 1.0],
                        "offset": 0.5, "normal": [0.0, 0.0, 1.0]}],
    }
    skp_format.apply_payload(scene, payload)
    assert scene.dimensions == []                           # zero-length: skipped


def test_snapshot_import_undo_reverts_added_dimensions():
    from core.history import History, SnapshotImport
    scene = Scene()
    payload = {
        "backend": "openskp", "protos": [],
        "groups": [{"name": "g", "faces": [
            ([_V(0, 0), _V(1, 0), _V(1, 1)], [], None)], "soft_edges": []}],
        "dimensions": [{"a": [0.0, 0.0, 0.0], "b": [3.0, 0.0, 0.0],
                        "offset": 0.5, "normal": [0.0, 0.0, 1.0]}],
    }
    history = History(scene)
    history.execute(SnapshotImport(
        lambda s: skp_format.apply_payload(s, payload)))
    assert len(scene.dimensions) == 1
    history.undo()
    assert scene.dimensions == []
    history.redo()
    assert len(scene.dimensions) == 1


def test_openskp_adapter_keeps_a_component_placed_once_a_component():
    """A definition placed ONCE is still a definition.

    The sharing thresholds ask "does this save memory", which is the wrong
    question for a component placed a single time: the answer is no, and the
    model's structure was lost for it. Marco's pool: the downloaded barbecue is
    a component definition in the .skp and arrived as a flat group with its
    placement baked into the vertices, so the group had no axes of its own."""
    child = _tri_def(5, "Parrilla")
    ins = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[ins])
    payload = skp_openskp._adapt(NS(definitions={0: root, 5: child}), "obra")
    assert [p["name"] for p in payload["protos"]] == ["Parrilla"]
    assert payload["groups"] == []          # nothing flattened


def test_openskp_adapter_a_face_me_piece_leaves_its_prototype_as_a_billboard():
    """A face-me piece is no reason to flatten what holds it: the container
    keeps its structure, and the piece leaves it as a billboard at its WORLD
    spot — inside a prototype it would flatten into the geometry and stop
    turning toward the camera."""
    leaf = _tri_def(7, "Susan")
    leaf.always_faces_camera = True
    nested = NS(ref_idx=7, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 0, 0, 1])
    container = _tri_def(5, "Patio", instances=[nested])
    top = NS(ref_idx=5, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[top])
    payload = skp_openskp._adapt(
        NS(definitions={0: root, 5: container, 7: leaf}), "obra")
    (patio,) = [p for p in payload["protos"] if p["name"] == "Patio"]
    assert len(patio["faces"]) == 1                 # its own face, not Susan's
    (susan,) = [g for g in payload["groups"] if g["name"] == "Susan"]
    assert susan["billboard"] is True
    xs = [p[0] for p in susan["faces"][0][0]]
    # placed at 100 + 50 inches: the container's placement AND its own
    assert min(xs) == pytest.approx(150 * 0.0254)


def test_openskp_adapter_keeps_a_group_with_tagged_subgroups_nested():
    """A group placed once whose subgroups sit on their own tags — a storey
    with walls, doors and furniture on theirs — keeps that nesting: it used
    to arrive as one flat mesh, the tagged subgroups pulled out next to it."""
    eye = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]
    wall = _tri_def(7, "Muro")
    door = _tri_def(8, "Puerta")
    doors = _fake_definition(id=6, name="Puertas", verts={}, edges={},
                             faces={}, instances=[NS(ref_idx=8, matrix=eye)])
    storey = _tri_def(5, "Planta baja", instances=[
        NS(ref_idx=7, matrix=eye, layer="Muros"),
        NS(ref_idx=6, matrix=eye)])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[NS(ref_idx=5, matrix=eye)])
    payload = skp_openskp._adapt(NS(definitions={
        0: root, 5: storey, 6: doors, 7: wall, 8: door}), "obra")
    assert payload["groups"] == []                  # nothing flattened
    by_name = {p["name"]: p for p in payload["protos"]}
    kids = {payload["protos"][k["proto"]]["name"]: k
            for k in by_name["Planta baja"]["children"]}
    assert kids["Muro"]["layer"] == "Muros"
    assert "layer" not in kids["Puertas"]
    (door_kid,) = by_name["Puertas"]["children"]
    assert payload["protos"][door_kid["proto"]]["name"] == "Puerta"


def _tagged_container_with_extracted_parts(monkeypatch, *, nested):
    """A container tagged "Fachada" that places a component twice (shared as
    a prototype), a face-me person and an image. The copies and the person
    are pulled out of the container's mesh into objects of their own; the
    image, a plain one, stays in it (#1329). ``nested``: the container sits
    in an untagged group instead of at the top level."""
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)
    eye = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]
    post = _tri_def(7, "Poste")
    person = _tri_def(8, "Susan")
    person.always_faces_camera = True
    picture = _tri_def(9, "Foto")
    picture.is_image = True
    container = _tri_def(5, "Muro", instances=[
        NS(ref_idx=7, matrix=eye),
        NS(ref_idx=7, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 0, 0, 1]),
        NS(ref_idx=8, matrix=eye),
        NS(ref_idx=9, matrix=eye)])
    defs = {5: container, 7: post, 8: person, 9: picture}
    placed = NS(ref_idx=5, matrix=eye, layer="Fachada")
    if nested:
        defs[4] = _fake_definition(id=4, name="Edificio", verts={}, edges={},
                                   faces={}, instances=[placed])
        placed = NS(ref_idx=4, matrix=eye)
    defs[0] = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                               faces={}, instances=[placed])
    return skp_openskp._adapt(NS(definitions=defs), "m")


@pytest.mark.parametrize("nested", [False, True])
def test_openskp_adapter_extracted_parts_keep_the_tag_of_their_group(
        monkeypatch, nested):
    # Hiding the "Fachada" tag must hide everything inside the tagged
    # group. The face-me person and the component copies are extracted
    # into objects of their own, and they used to land on Layer 0: the tag
    # rode on the container's group but never reached what was pulled out
    # of it, so they stayed on screen.
    payload = _tagged_container_with_extracted_parts(monkeypatch,
                                                     nested=nested)
    groups = {gp["name"]: gp for gp in payload["groups"]}
    protos = {p["name"]: p for p in payload["protos"]}
    # The container is an object of its own on the tag: placed at the top
    # level, or as the tagged child of the untagged group holding it.
    if nested:
        (kid,) = protos["Edificio"]["children"]
        assert payload["protos"][kid["proto"]]["name"] == "Muro"
        assert kid["layer"] == "Fachada"
    else:
        assert protos["Muro"]["instance_layers"] == ["Fachada"]
    # The billboard leaves it, and takes the tag along.
    assert groups["Susan"].get("layer") == "Fachada"
    # The plain image is part of the container (#1329), beside its own
    # face: the container's tag hides it with the rest.
    assert "Foto" not in groups
    assert len(protos["Muro"]["faces"]) == 2
    # The component copies stay inside it, so its tag hides them.
    muro_kids = [payload["protos"][k["proto"]]["name"]
                 for k in protos["Muro"]["children"]]
    assert muro_kids == ["Poste", "Poste"]
    # The container's own untagged face is NOT put on the tag: it stays untagged inside the tagged group.
    assert not (protos["Muro"]["faces"][0][2] or {}).get("layer")


def test_openskp_adapter_an_extracted_part_keeps_its_own_tag(monkeypatch):
    import formats.dae as dae_mod
    monkeypatch.setattr(dae_mod, "_INST_MIN_POLYS", 1)
    monkeypatch.setattr(dae_mod, "_INST_MIN_SAVED", 1)
    eye = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]
    person = _tri_def(8, "Susan")
    person.always_faces_camera = True
    container = _tri_def(5, "Muro", instances=[
        NS(ref_idx=8, matrix=eye, layer="Gente")])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[
                                NS(ref_idx=5, matrix=eye, layer="Fachada")])
    payload = skp_openskp._adapt(
        NS(definitions={0: root, 5: container, 8: person}), "m")
    groups = {gp["name"]: gp for gp in payload["groups"]}
    assert groups["Susan"].get("layer") == "Gente"


# ── VFF dimension axes and definition-owned annotations (#1226) ───────

def _vff_dim(**kw):
    base = dict(a=(0.0, 0.0, 0.0), b=(100.0, 0.0, 0.0), offset=10.0,
                plane_x=(0.0, 0.0, 1.0), normal=(1.0, 0.0, 0.0), text="")
    base.update(kw)
    return NS(**base)


def test_vff_dimension_offset_vector_follows_the_constraint_axis():
    # 5BCF is the plane normal N, 5BD0 its X axis (openskp#481): axis 1
    # resolves the offset as (N × X)·offset, axis 2 as −X·offset. The
    # historical reading (cross of the stored "normal" with the segment)
    # pointed out of the dimension plane for both.
    root = _fake_definition(
        id=0, name="ROOT_MODEL",
        verts={1: (0, 0, 0), 2: (100, 0, 0), 3: (100, 100, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]})
    for axis, expect in ((1, (0.0, 0.254, 0.0)), (2, (-0.254, 0.0, 0.0))):
        dm = _vff_dim(vff_axis=axis)
        model = NS(definitions={0: root}, dimensions=[dm], root=root)
        payload = skp_openskp._adapt(model, "m")
        (entry,) = payload["dimensions"]
        assert entry["offset_vector"] == pytest.approx(expect)
        assert "offset" not in entry


def test_vff_owned_dimension_and_text_are_lifted_by_the_placement():
    # A group drawn away from the origin: its dimension and leader text
    # are definition-local, so the placement's matrix (here +100 in in X)
    # must lift them, exactly as it lifts the geometry.
    child = _fake_definition(
        id=40, name="Group#2",
        verts={1: (0, 0, 0), 2: (100, 0, 0), 3: (100, 100, 0)},
        edges={10: (1, 2), 11: (2, 3), 12: (3, 1)},
        faces={20: [[(10, 1), (11, 1), (12, 1)]]})
    child.dimensions = [_vff_dim(vff_axis=2, vff_owned=True)]
    child.texts = [NS(text="9 steps", point=(0.0, 0.0, 0.0),
                      label_point=(10.0, 0.0, 0.0), hidden=False,
                      vff_recovered=True)]
    place = NS(ref_idx=40, matrix=[1, 0, 0, 0, 1, 0, 0, 0, 1,
                                   100, 0, 0, 1.0])
    root = _fake_definition(id=0, name="ROOT_MODEL", verts={}, edges={},
                            faces={}, instances=[place])
    model = NS(definitions={0: root, 40: child}, dimensions=[], root=root)
    payload = skp_openskp._adapt(model, "m")
    (entry,) = payload["dimensions"]
    assert entry["a"] == pytest.approx([2.54, 0.0, 0.0])
    assert entry["b"] == pytest.approx([5.08, 0.0, 0.0])
    assert entry["offset_vector"] == pytest.approx([-0.254, 0.0, 0.0])
    (text,) = payload["texts"]
    assert text["anchor"] == pytest.approx([2.54, 0.0, 0.0])
    assert text["label"] == pytest.approx([2.794, 0.0, 0.0])


def test_apply_payload_uses_a_resolved_offset_vector_verbatim():
    scene = Scene()
    payload = {"backend": "openskp", "groups": [], "protos": [],
               "dimensions": [{"a": [0.0, 0.0, 0.0], "b": [1.0, 0.0, 0.0],
                               "offset_vector": [0.0, 0.5, 0.25]}]}
    assert skp_format.apply_payload(scene, payload) == "openskp"
    (dim,) = scene.dimensions
    assert (dim.offset.x(), dim.offset.y(), dim.offset.z()) \
        == (0.0, 0.5, 0.25)
