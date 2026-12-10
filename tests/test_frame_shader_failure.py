# SPDX-License-Identifier: GPL-3.0-or-later
"""A shader this driver does not take (grid, panorama, point clouds) leaves
out what it draws: no frame raises, and it is compiled and reported once."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtGui import QMatrix4x4

from core.scene import Scene
from core.style import Style
from georef.pointcloud import PointCloud
from views.viewport import geo, gl_setup, pointclouds, render


@pytest.mark.parametrize("stage", ["vertex", "fragment", "link"])
def test_a_shader_that_fails_is_left_out(monkeypatch, caplog, stage):
    made = []

    class _Program:
        def __init__(self, _parent):
            made.append(self)
            self.added = 0

        def addShaderFromSourceFile(self, _kind, path):  # noqa: N802
            from pathlib import Path
            assert Path(path).is_file()
            self.added += 1
            return stage != ("vertex", "fragment")[self.added - 1]

        def link(self):
            return stage != "link"

        def log(self):
            return "unsupported"

    for module in (geo, gl_setup, pointclouds, render):
        if hasattr(module, "QOpenGLShaderProgram"):
            monkeypatch.setattr(module, "QOpenGLShaderProgram", _Program)

    class _VP(pointclouds.PointCloudMixin, geo.GeoMixin, render.RenderMixin,
              gl_setup.GLSetupMixin):
        _grid_program = _panorama_program = None
        _export_size = plano_style = None

        def __init__(self):
            self.scene = Scene()

        def _grid_showing(self):
            return True

        def _panorama_texture(self, _style):
            return object()

    vp = _VP()
    vp.scene.point_clouds = [PointCloud(np.zeros((4, 3), np.float32))]
    for _ in range(3):
        vp._draw_grid(QMatrix4x4(), Style())
        assert vp._draw_panorama(QMatrix4x4(), Style(), 0.0) is False
        vp._render_point_clouds(QMatrix4x4())
    assert len(made) == 3
    assert len([r for r in caplog.records if "unsupported" in
                r.getMessage()]) == 3
