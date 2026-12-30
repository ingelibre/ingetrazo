# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The Rust .skp reader (formats.skp_rust): same model and same import as
the Python reader, behind its switch, with the Python reader as fallback."""
import logging

import pytest

from formats import openskp_compat, skp_openskp, skp_rust

pytest.importorskip("openskp")


def _rust_read():
    from core import _native
    mod = _native.native
    read = getattr(mod, "skp_read", None) if mod is not None else None
    if read is None:
        pytest.skip("this build has no Rust engine with skp_read")
    return read


def _sample(tmp_path):
    """A classic file with what the import reads: tags, a painted face with
    a hole, soft edges, a group, a component placed twice (one on a tag,
    with dynamic attributes), a dimension and a text."""
    import openskp
    b = openskp.create()
    red = b.add_material("Red", (200, 30, 30))
    blue = b.add_material("Blue", (30, 30, 200, 128))
    walls = b.add_layer("Walls", color=(120, 160, 200))
    b.add_layer("Hidden tag", hidden=True)
    with b.add_group("Box", translation=(200, 0, 0)) as g:
        g.add_face([(0, 0, 0), (40, 0, 0), (40, 40, 0), (0, 40, 0)])
    with b.add_component_definition("Post", attribute_dicts=[
            ("dynamic_attributes", {"lenx": 71.0, "_name": "Post"})]) as d:
        d.add_face([(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)])
        d.add_face([(0, 0, 0), (10, 0, 0), (10, 0, 30), (0, 0, 30)])
    b.add_face([(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)],
               material=red, layer=walls)
    b.add_face([(0, 0, 0), (0, 0, 50), (100, 0, 50), (100, 0, 0)],
               back_material=blue, soft_edges=True)
    b.add_instance(d, translation=(0, 300, 0), attribute_dicts=[
        ("dynamic_attributes", {"lenx": 35.0})])
    b.add_instance(d, translation=(50, 300, 0), layer=walls)
    b.add_dimension((0, 0, 0), (100, 0, 0), 20.0)
    b.add_text("Note", (100, 100, 0))
    path = tmp_path / "sample.skp"
    b.save(str(path))
    return path


def _both(path):
    import openskp
    openskp_compat.apply()
    openskp_compat.reset_group_definitions()
    rust = skp_rust.parse_model(openskp_compat, path)
    if rust is not None:
        openskp_compat.note_model_kinds(rust)     # as _adapt does
    rust_groups = openskp_compat.group_definitions()
    openskp_compat.reset_group_definitions()
    python = skp_openskp._parse_raw(openskp, openskp_compat, path)
    openskp_compat.note_model_kinds(python)
    return rust, python, rust_groups, openskp_compat.group_definitions()


def _fields(obj):
    return {k: v for k, v in vars(obj).items() if not k.startswith("_")}


def _same(a, b, where="model"):
    """Field-by-field equality of two openskp models (the classes match)."""
    if hasattr(a, "__dataclass_fields__"):
        assert type(a) is type(b), where
        fa, fb = _fields(a), _fields(b)
        assert set(fa) == set(fb), where
        for k in fa:
            if k == "description":       # not in the Rust model (see skp_rust)
                continue
            _same(fa[k], fb[k], f"{where}.{k}")
    elif isinstance(a, dict):
        assert list(a) == list(b), where
        for k in a:
            _same(a[k], b[k], f"{where}[{k!r}]")
    elif isinstance(a, (list, tuple)):
        assert len(a) == len(b), where
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{where}[{i}]")
    else:
        assert a == b, f"{where}: {a!r} != {b!r}"


@pytest.fixture
def rust_on(monkeypatch):
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "1")
    return _rust_read()


def test_switch_off_reads_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "0")
    assert skp_rust.reader() is None
    assert skp_rust.parse_model(openskp_compat, _sample(tmp_path)) is None


def test_engine_off_reads_nothing(monkeypatch, tmp_path):
    from core import _native
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "1")
    monkeypatch.setattr(_native, "native", None, raising=False)
    assert skp_rust.reader() is None


def test_rust_model_is_the_python_model(rust_on, tmp_path):
    rust, python, rust_groups, python_groups = _both(_sample(tmp_path))
    assert rust is not None and rust._ingetrazo_reader == "rust"
    _same(python, rust)
    assert rust_groups == python_groups
    assert {d.name for d in rust.definitions.values() if d.is_group} == {"Box"}
    inst = rust.root.instances
    assert any(i.properties.get("lenx") == "35.0" for i in inst)


def test_rust_import_is_the_python_import(rust_on, tmp_path):
    from scripts.skp_rust_parity import payload_digest
    path = _sample(tmp_path)
    rust, python, _g, _h = _both(path)
    a = skp_openskp._adapt(python, "sample", skp_path=path)
    b = skp_openskp._adapt(rust, "sample", skp_path=path)
    assert payload_digest(a) == payload_digest(b)
    assert payload_digest(a)["#faces"] == 5
    assert payload_digest(a)["#dimensions"] == 1


def test_tag_folders_come_through_the_rust_reader(rust_on, tmp_path):
    import io
    import zipfile
    from tests.test_skp_layer_folders import _modern_file
    made = _modern_file(tmp_path).read_bytes()
    # As the authoring program writes it: the archive's offsets count from
    # the archive, not from the file (the Rust reader reads it so).
    start = made.find(b"PK\x03\x04")
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(made[start:])) as src, \
            zipfile.ZipFile(buf, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name))
    path = tmp_path / "tag-folders-2.skp"
    path.write_bytes(made[:start] + buf.getvalue())
    rust, python, _g, _h = _both(path)
    assert rust.layer_folders == python.layer_folders
    assert [(ly.name, getattr(ly, "folder", None), ly.hidden)
            for ly in rust.layers] == \
        [(ly.name, getattr(ly, "folder", None), ly.hidden)
         for ly in python.layers]


def test_a_rust_failure_falls_back_to_python(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "1")

    def broken(path, module):
        raise RuntimeError("cannot read")
    monkeypatch.setattr(skp_rust, "reader", lambda: broken)
    path = _sample(tmp_path)
    with caplog.at_level(logging.WARNING, logger="formats.skp_rust"):
        payload = skp_openskp.parse(path)
    assert payload and payload["groups"]
    assert "using the Python reader" in caplog.text


def _partial_reader(monkeypatch):
    read = _rust_read()
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "1")

    def partial(path, module):
        model, info = read(path, module)
        model.unread_root_entities = 3
        return model, info
    monkeypatch.setattr(skp_rust, "reader", lambda: partial)


def test_unread_root_entities_fall_back_to_python(monkeypatch, tmp_path):
    _partial_reader(monkeypatch)
    path = _sample(tmp_path)
    model = skp_rust.parse_model(openskp_compat, path)
    assert model._ingetrazo_partial
    seen = []
    real = skp_openskp._parse_raw

    def python(*args):
        seen.append(1)
        return real(*args)
    monkeypatch.setattr(skp_openskp, "_parse_raw", python)
    payload = skp_openskp.parse(path)
    assert seen and payload and payload["groups"]


def test_a_partial_rust_model_beats_a_python_failure(monkeypatch, tmp_path):
    _partial_reader(monkeypatch)

    def python(*args):
        raise RuntimeError("legacy .skp parse failed")
    monkeypatch.setattr(skp_openskp, "_parse_raw", python)
    payload = skp_openskp.parse(_sample(tmp_path))
    assert payload and payload["groups"]


def test_no_reader_at_all_still_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("INGETRAZO_SKP_RUST", "0")

    def python(*args):
        raise RuntimeError("legacy .skp parse failed")
    monkeypatch.setattr(skp_openskp, "_parse_raw", python)
    with pytest.raises(RuntimeError):
        skp_openskp.parse(_sample(tmp_path))
