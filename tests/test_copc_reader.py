# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The COPC reader of the Rust engine (rust/ingetrazo_core/src/copc.rs,
#1920) seen from Python: the header and octree index it reads, the arrays a
node decodes to (the survey offset taken off in double precision first, as
georef.pointcloud does), nodes decoded in parallel and from several threads,
and the errors a damaged or foreign file gives.

No COPC file is downloaded: each test writes the one it reads with the
module's small test writer (``_copc_write_fixture``, copc_fixture.rs).
Skipped when the module is not built."""
from __future__ import annotations

import threading

import numpy as np
import pytest

from core import _native

SCALE = (0.001, 0.001, 0.001)


@pytest.fixture
def mod():
    m = _native.available()
    if m is None or not hasattr(m, "CopcReader"):
        pytest.skip("native module with the COPC reader not built")
    return m


def _cloud(n, seed=0, origin=(0.0, 0.0, 0.0), size=20.0, levels=2):
    rng = np.random.default_rng(seed)
    return {
        "xyz": np.asarray(origin) + rng.random((n, 3)) * (size, size, size / 4),
        "levels": rng.integers(0, levels + 1, n).astype(np.int32),
        "intensity": rng.integers(0, 65536, n).astype(np.uint16),
        "classification": rng.integers(0, 20, n).astype(np.uint8),
        "rgb": rng.integers(0, 65536, (n, 3)).astype(np.uint16),
    }


def _write(mod, path, cloud, **kw):
    """Write the file; its nodes as ``{(level, x, y, z): point indices}``."""
    nodes = mod._copc_write_fixture(
        str(path), cloud["xyz"], cloud["levels"], intensity=cloud["intensity"],
        classification=cloud["classification"], rgb=cloud["rgb"], **kw)
    return {key: np.asarray(idx, dtype=np.int64) for key, idx in nodes}


def _raw(xyz, offset, scale=SCALE):
    """The writer's integer coordinates (Rust's round: half away from 0)."""
    v = (xyz - np.asarray(offset)) / np.asarray(scale)
    return np.sign(v) * np.floor(np.abs(v) + 0.5)


def _local(cloud, idx, offset, survey, scale=SCALE):
    """What a node's positions must be: georef.pointcloud's arithmetic,
    ``raw * scale + offset`` then ``- survey``, in float64, then float32."""
    raw = _raw(cloud["xyz"][idx], offset, scale)
    xyz = raw * np.asarray(scale) + np.asarray(offset)
    return (xyz - np.asarray(survey, dtype=np.float64)).astype(np.float32)


def _same(a, b):
    """Two decode() tuples alike, array for array."""
    assert len(a) == len(b) == 4
    for x, y in zip(a, b):
        if x is None or y is None:
            assert x is None and y is None
        else:
            assert x.dtype == y.dtype and np.array_equal(x, y)


def test_reads_the_header_and_every_page_of_the_index(mod, tmp_path):
    cloud = _cloud(3000, seed=1, origin=(10.0, 20.0, 30.0), size=50.0, levels=3)
    path = tmp_path / "index.copc.laz"
    nodes = _write(mod, path, cloud, page_levels=[1, 2])
    r = mod.CopcReader(path)
    info = r.info
    assert info["version"] == "1.4"
    assert info["point_count"] == 3000 == info["hierarchy_point_count"]
    assert info["point_format"] == 6 and not info["has_rgb"]
    assert info["extra_bytes"] == 0 and info["point_record_length"] == 30
    assert info["scale"] == SCALE and info["offset"] == (0.0, 0.0, 0.0)
    assert np.allclose(info["min"], cloud["xyz"].min(axis=0), atol=1e-3)
    assert np.allclose(info["max"], cloud["xyz"].max(axis=0), atol=1e-3)
    assert info["halfsize"] > 0 and len(info["center"]) == 3
    assert info["gpstime_range"] == (0.0, 2999.0)
    level2 = sum(1 for k in nodes if k[0] == 2)
    assert info["hierarchy_pages"] == 1 + 8 + level2  # pages inside pages
    assert info["node_count"] == len(r) == len(nodes)
    assert info["file_size"] == path.stat().st_size

    keys, offsets, sizes, counts = r.hierarchy()
    assert keys.dtype == np.int32 and keys.shape == (len(nodes), 4)
    assert offsets.dtype == sizes.dtype == counts.dtype == np.int64
    assert [tuple(k) for k in keys.tolist()] == sorted(nodes)
    assert counts.tolist() == [len(nodes[k]) for k in sorted(nodes)]
    assert keys[:, 0].max() == 3 and counts.sum() == 3000
    empty = counts == 0
    assert (offsets[empty] == 0).all() and (sizes[empty] == 0).all()
    assert (offsets[~empty] > 0).all() and (sizes[~empty] > 0).all()
    assert "index.copc.laz" in repr(r) and str(r.path) == str(path)


@pytest.mark.parametrize("fmt", [6, 7, 8])
def test_decodes_point_formats_6_7_and_8(mod, tmp_path, fmt):
    cloud = _cloud(2000, seed=fmt)
    path = tmp_path / f"fmt{fmt}.copc.laz"
    nodes = _write(mod, path, cloud, point_format=fmt, page_levels=[2],
                   extra_bytes=3)
    r = mod.CopcReader(path)
    assert r.info["point_format"] == fmt and r.info["extra_bytes"] == 3
    assert r.info["has_rgb"] == (fmt >= 7) and r.info["has_nir"] == (fmt == 8)
    assert r.point_attributes() == {"colors": fmt >= 7,
                                    "color_bits": 16 if fmt >= 7 else None,
                                    "intensity": True}
    keys = [tuple(k) for k in r.hierarchy()[0].tolist()]
    for i, key in enumerate(keys):
        idx = nodes[key]
        pos, rgb, inten, cls = r.decode(i)
        assert pos.dtype == np.float32 and pos.shape == (len(idx), 3)
        assert pos.flags.c_contiguous
        assert np.array_equal(pos, _local(cloud, idx, (0, 0, 0), (0, 0, 0)))
        assert cls.dtype == np.uint8
        assert np.array_equal(cls, cloud["classification"][idx])
        assert inten.dtype == np.float32
        assert np.array_equal(
            inten, cloud["intensity"][idx].astype(np.float32) / 65535.0)
        if fmt == 6:
            assert rgb is None
        else:
            # 16-bit colours to 8 bits as georef.pointcloud._colors_to_u8.
            assert rgb.dtype == np.uint8 and rgb.shape == (len(idx), 3)
            assert np.array_equal(rgb, (cloud["rgb"][idx] >> 8).astype(np.uint8))


def test_eight_bit_colours_and_missing_intensity(mod, tmp_path):
    cloud = _cloud(1500, seed=3)
    cloud["rgb"] &= 0xFF
    cloud["intensity"][:] = 0
    path = tmp_path / "rgb8.copc.laz"
    nodes = _write(mod, path, cloud, point_format=7)
    r = mod.CopcReader(path)
    assert r.point_attributes() == {"colors": True, "color_bits": 8,
                                    "intensity": False}
    keys = [tuple(k) for k in r.hierarchy()[0].tolist()]
    i = next(i for i, k in enumerate(keys) if len(nodes[k]))
    _, rgb, inten, _ = r.decode(i)
    assert inten is None
    assert np.array_equal(rgb, cloud["rgb"][nodes[keys[i]]].astype(np.uint8))


def test_survey_offset_keeps_utm_coordinates_to_a_tenth_of_a_millimetre(
        mod, tmp_path):
    # A scan in UTM, at millimetre scale, the header's offset a round number.
    cloud = _cloud(5000, seed=13, origin=(512_345.0, 4_512_345.0, 812.0),
                   size=250.0, levels=3)
    header_offset = (500_000.0, 4_500_000.0, 0.0)
    survey = (512_000.0, 4_512_000.0, 800.0)
    path = tmp_path / "utm.copc.laz"
    nodes = _write(mod, path, cloud, offset=header_offset)
    r = mod.CopcReader(path)
    keys = [tuple(k) for k in r.hierarchy()[0].tolist()]
    worst = naive = 0.0
    for i, key in enumerate(keys):
        idx = nodes[key]
        pos = r.decode(i, survey_offset=survey)[0]
        # Bit for bit what load_point_cloud makes of the same coordinates.
        assert np.array_equal(pos, _local(cloud, idx, header_offset, survey))
        raw = _raw(cloud["xyz"][idx], header_offset)
        absolute = raw * np.asarray(SCALE) + np.asarray(header_offset)
        exact = absolute - np.asarray(survey)
        if len(idx):
            worst = max(worst, float(np.abs(pos - exact).max()))
            # float32 first, the offset after: what the precision rule forbids.
            early = absolute.astype(np.float32).astype(np.float64) - survey
            naive = max(naive, float(np.abs(early - exact).max()))
    assert worst < 1e-4, worst
    assert naive > 0.01, naive


def test_parallel_decoding_equals_sequential_and_threads_share_a_reader(
        mod, tmp_path):
    cloud = _cloud(20_000, seed=11, origin=(100.0, 200.0, 0.0), size=80.0,
                   levels=3)
    path = tmp_path / "parallel.copc.laz"
    _write(mod, path, cloud, point_format=8, page_levels=[2])
    r = mod.CopcReader(path)
    survey = (100.0, 200.0, 0.0)
    order = list(range(len(r)))[::-1] + [3, 3, 0]
    one = [r.decode(i, survey_offset=survey) for i in order]
    many = r.decode_many(order, survey_offset=survey)
    assert len(many) == len(order)
    for a, b in zip(one, many):
        _same(a, b)
    assert r.decode_many(np.asarray(order[:5]), survey)[0][0].shape[1] == 3

    results, errors = {}, []

    def work(t):
        try:
            results[t] = (r.decode_many(order[t:], survey_offset=survey),
                          [r.decode(i, survey_offset=survey) for i in order[t:]])
        except Exception as exc:  # noqa: BLE001 — reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(t,)) for t in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    for t, (par, seq) in results.items():
        for k, (a, b) in enumerate(zip(par, seq)):
            _same(a, one[t + k])
            _same(b, one[t + k])


def test_nodes_of_no_points_decode_empty(mod, tmp_path):
    cloud = _cloud(800, seed=9)
    cloud["levels"][:] = 2      # the root and level 1 hold no points
    path = tmp_path / "empty.copc.laz"
    nodes = _write(mod, path, cloud, point_format=7,
                   empty_nodes=[(3, 7, 7, 7)])
    r = mod.CopcReader(path)
    keys, offsets, _, counts = r.hierarchy()
    keys = [tuple(k) for k in keys.tolist()]
    assert keys[0] == (0, 0, 0, 0) and counts[0] == 0 == len(nodes[keys[0]])
    deep = keys.index((3, 7, 7, 7))
    assert counts[deep] == 0 and offsets[deep] == 0
    for i in (0, deep):
        pos, rgb, inten, cls = r.decode(i)
        assert pos.shape == (0, 3) and pos.dtype == np.float32
        assert rgb.shape == (0, 3) and inten.shape == (0,) and cls.shape == (0,)


def _first_big_node(r, more_than=50):
    counts = r.hierarchy()[3]
    return int(np.flatnonzero(counts > more_than)[0])


def test_a_damaged_chunk_is_an_error_of_its_node(mod, tmp_path):
    cloud = _cloud(4000, seed=17, size=30.0)
    path = tmp_path / "damaged.copc.laz"
    _write(mod, path, cloud, point_format=7)
    r = mod.CopcReader(path)
    i = _first_big_node(r)
    offset = int(r.hierarchy()[1][i])
    data = bytearray(path.read_bytes())
    data[offset + 36] ^= 1          # the chunk's own point count, after point 1
    bad = tmp_path / "bad.copc.laz"
    bad.write_bytes(bytes(data))
    r = mod.CopcReader(bad)
    with pytest.raises(mod.CopcError) as caught:
        r.decode(i)
    e = caught.value
    assert isinstance(e, ValueError)
    assert e.kind == "corrupt_chunk" and e.node == i
    assert "bad.copc.laz is damaged" in str(e)
    with pytest.raises(mod.CopcError) as caught:
        r.decode_many([j for j in range(len(r)) if j != i] + [i])
    assert caught.value.node == i
    # Every other node still decodes.
    assert len(r.decode_many([j for j in range(len(r)) if j != i])) == len(r) - 1


def test_truncated_files_say_so(mod, tmp_path):
    path = tmp_path / "whole.copc.laz"
    _write(mod, path, _cloud(2000, seed=29))
    data = path.read_bytes()
    for cut in (300, len(data) // 2, len(data) - 40):
        part = tmp_path / f"cut{cut}.copc.laz"
        part.write_bytes(data[:cut])
        with pytest.raises(mod.CopcError) as caught:
            mod.CopcReader(part)
        assert caught.value.kind == "truncated", str(caught.value)
        assert caught.value.node is None
        assert f"cut{cut}.copc.laz is incomplete" in str(caught.value)


def test_other_files_are_not_copc(mod, tmp_path):
    def refused(name, data):
        p = tmp_path / name
        p.write_bytes(data)
        with pytest.raises(mod.CopcError) as caught:
            mod.CopcReader(p)
        return caught.value

    las12 = bytearray(227)
    las12[:4] = b"LASF"
    las12[24:26] = bytes((1, 2))
    e = refused("old.las", bytes(las12))
    assert e.kind == "not_copc" and "LAS 1.2" in str(e)
    assert refused("cloud.xyz", b"1 2 3\n4 5 6\n").kind == "not_copc"

    path = tmp_path / "good.copc.laz"
    _write(mod, path, _cloud(300, seed=31))
    good = path.read_bytes()
    plain = bytearray(good)
    plain[375 + 2:375 + 6] = b"nope"    # the first VLR is no COPC info
    e = refused("plain.laz", bytes(plain))
    assert e.kind == "not_copc" and "no COPC info" in str(e)
    fmt3 = bytearray(good)
    fmt3[104] = 0x83
    e = refused("fmt3.copc.laz", bytes(fmt3))
    assert e.kind == "unsupported" and "point format 3" in str(e)

    with pytest.raises(FileNotFoundError):
        mod.CopcReader(tmp_path / "no-such-file.copc.laz")


def test_nodes_out_of_range_are_index_errors(mod, tmp_path):
    path = tmp_path / "small.copc.laz"
    _write(mod, path, _cloud(200, seed=41))
    r = mod.CopcReader(path)
    for bad in (-1, len(r)):
        with pytest.raises(IndexError):
            r.decode(bad)
    with pytest.raises(IndexError):
        r.decode_many([0, len(r)])
