# SPDX-License-Identifier: GPL-3.0-or-later
"""Point clouds (#1588): damaged blocks in a document never stop it from
opening, and a cloud that cannot be drawn never raises in a frame."""
from __future__ import annotations

import io

import numpy as np
import pytest

from core.scene import Scene
from georef import pointcloud as pc


def _npz(**arrays):
    buffer = io.BytesIO()
    np.savez(buffer, **arrays)
    return buffer.getvalue()


POS = np.arange(12, dtype=np.float32).reshape(4, 3)


def _unpack(raw, **entry):
    return pc.unpack_clouds([{"data": "x", **entry}], lambda _m: raw)


@pytest.mark.parametrize("meta", [5, "abc", {"a": 1}, [None], [5], None, True])
def test_metadata_of_the_wrong_shape_gives_no_clouds(meta):
    assert pc.unpack_clouds(meta, lambda _m: _npz(positions=POS)) == []


@pytest.mark.parametrize("colors", [
    np.zeros((2, 3), "u1"), np.zeros(4, "u1"), np.zeros((4, 4), "u1")])
def test_colours_that_do_not_match_are_left_out(colors):
    (cloud,) = _unpack(_npz(positions=POS, colors=colors))
    assert cloud.colors is None
    assert cloud.display_colors().shape == (4, 3)


@pytest.mark.parametrize("intensity", [
    np.zeros(2), np.zeros((4, 1)), np.array([0, 1, np.nan, 0])])
def test_intensities_that_do_not_match_are_left_out(intensity):
    (cloud,) = _unpack(_npz(positions=POS, intensity=intensity),
                       color_mode="intensity")
    assert cloud.intensity is None
    assert cloud.display_colors().shape == (4, 3)


def test_points_that_are_not_numbers_drop_the_cloud():
    bad = POS.copy()
    bad[2, 1] = np.nan
    assert _unpack(_npz(positions=bad)) == []
    bad[2, 1] = np.inf
    assert _unpack(_npz(positions=bad)) == []


def test_odd_offset_and_layer():
    assert _unpack(_npz(positions=POS), offset=[1, 2]) == []
    (cloud,) = _unpack(_npz(positions=POS), layer=[1])
    scene = Scene()
    scene.point_clouds = [cloud]
    assert scene.entity_visible(cloud)


def test_a_cloud_that_fails_is_hidden_and_reported_once(monkeypatch, caplog):
    from views.viewport import pointclouds as vpc
    drawn = []

    class _Any:
        def __getattr__(self, _n):
            return lambda *a, **k: None

    class _VP(vpc.PointCloudMixin):
        scene = Scene()
        _gl = _Any()
        _program = _Any()

        def _ensure_cloud_program(self):
            self._cloud_locs = {k: 0 for k in
                                ("mvp", "size", "round", "count")}
            return _Any()

        def _cloud_entry(self, cloud):
            drawn.append(cloud.name)
            if cloud.name == "bad":
                raise ValueError("broken")
            return {"vao": _Any(), "vbo": _Any(), "count": 4, "cloud": cloud}

    vp = _VP()
    bad, good = pc.PointCloud(POS, name="bad"), pc.PointCloud(POS, name="good")
    vp.scene.point_clouds = [bad, good]
    for _ in range(3):
        vp._render_point_clouds(None)
    assert drawn == ["bad", "good", "good", "good"]
    assert len([r for r in caplog.records if "bad" in r.getMessage()]) == 1
    bad.revision += 1                   # changed: worth another try
    vp._render_point_clouds(None)
    assert drawn.count("bad") == 2
    vp.scene.point_clouds = [good]
    vp._render_point_clouds(None)
    assert not vp._cloud_failed


# ---- Readers: damaged files -------------------------------------------------

def _ply(fmt, n, body, props=("float x", "float y", "float z"), extra=""):
    return (f"ply\nformat {fmt} 1.0\n{extra}element vertex {n}\n"
            + "".join(f"property {p}\n" for p in props)
            + "end_header\n").encode() + body


BAD_FILES = {
    "no-format.ply": b"ply\nformat\n",
    "count-word.ply": b"ply\nformat ascii 1.0\nelement vertex abc\n"
                      b"end_header\n",
    "negative.ply": _ply("binary_little_endian", -1, b"\0" * 24),
    "short-ascii.ply": _ply("ascii", 2, b"1 2\n"),
    "cut-ascii.ply": _ply("ascii", 3, b"1 2 3\n\n\n4 5 6\n"),
    "huge-ascii.ply": _ply("ascii", 30_000_000_000, b"1 2 3\n"),
    "huge-before.ply": _ply("ascii", 1, b"1 2 3\n",
                            extra="element camera 30000000000\n"
                                  "property float a\n"),
    "huge-binary.ply": _ply("binary_little_endian", 10 ** 12, b"1"),
    "skip-binary.ply": _ply("binary_little_endian", 1, b"\0" * 12,
                            extra=f"element camera {10 ** 30}\n"
                                  "property float a\n"),
    "type.ply": _ply("binary_little_endian", 5, b"xxxx",
                     ("foo x", "float y", "float z")),
    "twice.ply": _ply("binary_little_endian", 1, b"\0" * 16,
                      ("float x", "float x", "float y", "float z")),
    "nan.xyz": b"nan nan nan\n",
    "far.xyz": b"1e300 1 2\n",
    "row.xyz": b"1 2 3\n1 2\n",
    "empty.xyz": b"",
    "empty.las": b"",
    "missing.ply": None,
}


@pytest.mark.parametrize("name", sorted(BAD_FILES))
def test_damaged_files_are_a_point_cloud_error(tmp_path, name):
    path = tmp_path / name
    if BAD_FILES[name] is not None:
        path.write_bytes(BAD_FILES[name])
    with pytest.raises(pc.PointCloudError):
        pc.load_point_cloud(path)


def test_blank_lines_between_rows_are_skipped(tmp_path):
    path = tmp_path / "blank.ply"
    path.write_bytes(_ply("ascii", 2, b"\n1 2 3\n\n4 5 6\n"))
    assert pc.load_point_cloud(path).point_count == 2


def test_a_point_out_of_this_world_is_dropped(tmp_path):
    path = tmp_path / "far.xyz"
    path.write_bytes(b"1e300 1 2\n2 3 4\n")
    cloud = pc.load_point_cloud(path)
    assert cloud.point_count == 1 and np.isfinite(cloud.positions).all()


def test_colours_and_intensity_that_are_not_numbers(tmp_path):
    path = tmp_path / "odd.xyz"
    path.write_bytes(b"1 2 3 nan 10 nan 30\n2 3 4 inf 10 20 30\n")
    cloud = pc.load_point_cloud(path)
    assert np.isfinite(cloud.intensity).all()
    assert cloud.colors[0].tolist() == [10, 0, 30]


def _whole_files():
    import struct
    head = bytearray(375)
    head[:4] = b"LASF"
    head[24:26] = b"\x01\x04"
    struct.pack_into("<I", head, 96, 375)
    head[104] = 2
    struct.pack_into("<H", head, 105, 26)
    struct.pack_into("<I", head, 107, 20)
    struct.pack_into("<3d", head, 131, .01, .01, .01)
    rng = np.random.default_rng(1)
    rgb = ("float x", "float y", "float z", "uchar red", "uchar green",
           "uchar blue", "float intensity")
    rows = "\n".join(f"{a} {b} {c} 1 2 3 0.5" for a, b, c in
                     rng.random((20, 3))).encode()
    return {"a.las": bytes(head) + rng.bytes(26 * 20),
            "b.ply": _ply("binary_little_endian", 20, rng.bytes(19 * 20), rgb),
            "c.ply": _ply("ascii", 20, rows, rgb),
            "d.xyz": rows, "e.csv": rows.replace(b" ", b";")}


@pytest.mark.parametrize("name", ["a.las", "b.ply", "c.ply", "d.xyz", "e.csv"])
def test_fuzz_truncated_and_random_bytes(tmp_path, name):
    """Cut anywhere, with bytes changed, or pure noise: a cloud that can be
    drawn, or a PointCloudError — nothing else."""
    whole = _whole_files()[name]
    rng = np.random.default_rng(7)
    path = tmp_path / name
    path.write_bytes(whole)
    assert pc.load_point_cloud(path).point_count
    for i in range(300):
        data = bytearray(whole)
        if i % 3 != 1:                              # cut
            data = data[:rng.integers(0, len(whole))]
        if i % 3:                                   # some bytes changed
            for at in rng.integers(0, max(1, len(data)), 1 + i % 12):
                if data:
                    data[at] = rng.integers(0, 256)
        if i % 50 == 0:                             # noise
            data = whole[:4] + rng.bytes(600)
        path.write_bytes(bytes(data))
        try:
            cloud = pc.load_point_cloud(path)
        except pc.PointCloudError:
            continue
        assert np.isfinite(cloud.positions).all()
        cloud.color_mode = "intensity"
        assert cloud.display_colors().shape == (cloud.point_count, 3)


# ---- Saving -----------------------------------------------------------------

def _count_packings(monkeypatch):
    calls = []
    real = np.savez_compressed
    monkeypatch.setattr(np, "savez_compressed",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    return calls


def test_a_cloud_is_compressed_once_until_it_changes(monkeypatch):
    from core.history import History, SetPointCloudDisplayCommand
    calls = _count_packings(monkeypatch)
    scene = Scene()
    cloud = pc.PointCloud(POS, np.zeros((4, 3), "u1"))
    scene.point_clouds = [cloud]
    first = pc.pack_clouds([cloud])[1]
    History(scene).execute(SetPointCloudDisplayCommand(
        [cloud], point_size=5.0, color_mode="single", visible=False))
    assert pc.pack_clouds([cloud])[1] == first and len(calls) == 1
    cloud.positions = cloud.positions + 1
    cloud.revision += 1
    (raw,) = pc.pack_clouds([cloud])[1].values()
    assert len(calls) == 2
    assert np.array_equal(np.load(io.BytesIO(raw))["positions"], POS + 1)


def test_an_opened_cloud_is_saved_as_it_came(monkeypatch):
    cloud = pc.PointCloud(POS, np.zeros((4, 3), "u1"), np.zeros(4))
    meta, blobs = pc.pack_clouds([cloud])
    calls = _count_packings(monkeypatch)
    again = pc.unpack_clouds(meta, blobs.get)
    assert pc.pack_clouds(again)[1] == blobs and not calls


def test_what_was_left_out_on_opening_is_not_saved_back():
    clouds = _unpack(_npz(positions=POS, colors=np.zeros((2, 3), "u1")))
    (raw,) = pc.pack_clouds(clouds)[1].values()
    assert np.load(io.BytesIO(raw)).files == ["positions"]


@pytest.mark.parametrize("source", ["/home/ana/scans/f.las",
                                    "C:\\Users\\ana\\f.las", "f.las"])
def test_only_the_file_s_name_is_saved(source):
    meta, _ = pc.pack_clouds([pc.PointCloud(POS, source=source)])
    assert meta[0]["source"] == "f.las"


# ---- Snap -------------------------------------------------------------------

@pytest.mark.parametrize("inside", [False, True])
def test_the_index_gives_the_same_point(inside):
    """Same answer as the full scan, from outside and from within the cloud
    (cells across the eye's plane), stray points included."""
    rng = np.random.default_rng(5)
    pts = (rng.random((20000, 3)) * [40, 30, 6]).astype(np.float32)
    pts[:3] = [1e5, 0, 0], [0, -1e5, 0], [20, 15, 2000]
    eye = np.array([20.0, 15.0, 3.0 if inside else 60.0])
    view = np.eye(4)
    if inside:                              # looking along +Y
        view[:3, :3] = [[1, 0, 0], [0, 0, 1], [0, -1, 0]]
    view[:3, 3] = -view[:3, :3] @ eye
    n, f = 0.05, 500.0
    proj = np.array([[1, 0, 0, 0], [0, 1.6, 0, 0],
                     [0, 0, -(f + n) / (f - n), -2 * f * n / (f - n)],
                     [0, 0, -1, 0]])
    mvp = proj @ view
    index = pc.SnapIndex(pts)
    assert sorted(index.order) == list(range(len(pts)))
    hits = 0
    for px, py in rng.random((200, 2)) * [800, 500]:
        want = pc.nearest_screen_point(pts, mvp, 800, 500, px, py)
        got = pc.nearest_screen_point(pts, mvp, 800, 500, px, py, index=index)
        assert got == want
        hits += want is not None
    assert hits > 20
    if not inside:
        assert len(index.near(mvp, 800, 500, 400, 250, 8.0)) < len(pts) / 20


def test_only_a_big_cloud_gets_an_index_made_again_when_it_changes(monkeypatch):
    cloud = pc.PointCloud(POS)
    assert cloud.snap_index() is None
    monkeypatch.setattr(pc, "SNAP_INDEX_FROM", 1)
    first = cloud.snap_index()
    assert cloud.snap_index() is first
    cloud.revision += 1
    assert cloud.snap_index() is not first
