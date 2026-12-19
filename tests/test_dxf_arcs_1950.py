# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""save_dxf_layers writes true arcs and circles, and takes a palette index as
a layer's colour (#1950, @pacaeiro)."""
import pytest

ezdxf = pytest.importorskip("ezdxf")

from formats.dxf_out import save_dxf_layers  # noqa: E402


def test_arcs_and_circles_are_entities_in_the_drawing_unit(tmp_path):
    path = tmp_path / "a.dxf"
    n = save_dxf_layers(path, [("CUT", [(0, 0, 1, 0)], None, 30)], units="cm",
                        arcs=[("CUT", 1, 2, 0.5, 0, 90)],
                        circles=[("HOLES", 3, 4, 0.25)])
    assert n == 3
    doc = ezdxf.readfile(path)
    arc, = doc.modelspace().query("ARC")
    circle, = doc.modelspace().query("CIRCLE")
    assert arc.dxf.center.isclose((100, 200)) and arc.dxf.radius == 50
    assert (arc.dxf.start_angle, arc.dxf.end_angle) == (0, 90)
    assert circle.dxf.center.isclose((300, 400)) and circle.dxf.radius == 25
    assert circle.dxf.layer == "HOLES" and doc.layers.get("CUT").color == 30


def test_a_colour_index_out_of_range_is_refused(tmp_path):
    with pytest.raises(ValueError):
        save_dxf_layers(tmp_path / "b.dxf", [("X", [], None, 300)])
