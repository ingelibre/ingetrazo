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
