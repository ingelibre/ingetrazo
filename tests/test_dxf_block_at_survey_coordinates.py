# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A block drawn at survey coordinates and placed back next to the rest.

Common in topography and municipal drawings: the block's lines sit at UTM
coordinates (its base point left at 0,0) and the insertion point is minus
those coordinates, so the block lands among the rest of the drawing. The
import measured only the insertion point: it took the drawing for a survey
8 000 km away, «moved it near the origin» by that much — every line of the
plan ended at a northing of 8 million metres, where single precision only
tells whole metres apart — and the block's own mesh was kept at those
coordinates too. Found opening a real DWG in the 0.6.5 format round.
"""
from __future__ import annotations

import pytest

ezdxf = pytest.importorskip("ezdxf")

from core.group import iter_placements                    # noqa: E402
from core.scene import Scene                              # noqa: E402
from formats.dxf_in import load_dxf                       # noqa: E402

E, N = 727_412.0, 8_255_173.0            # southern-Peru UTM, metres


def _drawing(tmp_path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6                          # metres
    blk = doc.blocks.new("Simbolo")                      # base point 0,0
    blk.add_lwpolyline([(E, N), (E + 1.234, N), (E + 1.234, N + 0.567),
                        (E, N + 0.567)], close=True)
    blk.add_line((E + 0.1, N + 0.1), (E + 0.11, N + 0.1))   # 1 cm detail
    msp = doc.modelspace()
    msp.add_line((10.0, 20.0), (14.5, 20.0))             # the plan itself
    # Placed so it lands at (15, 25): insertion = (15, 25) - (E, N).
    msp.add_blockref("Simbolo", (15.0 - E, 25.0 - N))
    out = tmp_path / "simbolo.dxf"
    doc.saveas(str(out))
    return out


def _world_points(scene):
    pts = []
    for top in scene.groups:
        for g, m in iter_placements(top):
            for v in g.mesh.vertices:
                p = m.map(v.position) if m is not None else v.position
                pts.append((p.x(), p.y()))
    return pts


def test_the_plan_is_not_moved_for_a_block_that_lands_near_it(tmp_path):
    scene = Scene()
    stats = load_dxf(scene, _drawing(tmp_path), scale=1.0)
    assert stats["offset"] is None
    xs, ys = zip(*_world_points(scene))
    assert min(xs) == pytest.approx(10.0, abs=1e-4)
    assert max(xs) == pytest.approx(16.234, abs=1e-4)
    assert max(ys) == pytest.approx(25.567, abs=1e-4)


def test_the_block_keeps_its_centimetres(tmp_path):
    scene = Scene()
    load_dxf(scene, _drawing(tmp_path), scale=1.0)
    (inst,) = [g for g in scene.groups if g.name == "Simbolo"]
    # Its own mesh is near its local origin, not at the survey coordinates.
    assert max(abs(v.position.x()) + abs(v.position.y())
               for v in inst.mesh.vertices) < 10.0
    world = sorted(_world_points(scene))
    assert (15.1, 25.1) == pytest.approx(
        min(world, key=lambda p: abs(p[0] - 15.1) + abs(p[1] - 25.1)),
        abs=1e-4)
    assert (15.11, 25.1) == pytest.approx(
        min(world, key=lambda p: abs(p[0] - 15.11) + abs(p[1] - 25.1)),
        abs=1e-4)


def test_a_turned_and_scaled_placement_lands_where_the_cad_puts_it(tmp_path):
    """Rotation and scale act on the shift the block's mesh was moved by."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6
    blk = doc.blocks.new("Lote")
    blk.add_line((E, N), (E + 2.0, N))
    blk.add_line((E, N), (E, N + 1.0))
    ref = doc.modelspace().add_blockref(
        "Lote", (0.0, 0.0), dxfattribs={"rotation": 90.0, "xscale": 2.0,
                                        "yscale": 2.0})
    ref.dxf.insert = ezdxf.math.Vec3(100.0, 50.0, 0.0) - \
        ref.matrix44().transform((E, N, 0.0))
    doc.modelspace().add_line((90.0, 40.0), (91.0, 40.0))
    out = tmp_path / "lote.dxf"
    doc.saveas(str(out))
    expected = sorted((round(v.x, 3), round(v.y, 3)) for v in
                      ref.matrix44().transform_vertices(
                          [(E, N, 0), (E + 2.0, N, 0), (E, N + 1.0, 0)]))
    assert expected[0] == pytest.approx((98.0, 50.0), abs=1e-6)

    scene = Scene()
    stats = load_dxf(scene, out, scale=1.0)
    assert stats["offset"] is None
    (inst,) = [g for g in scene.groups if g.name == "Lote"]
    m = inst.xform
    got = sorted({(round(m.map(v.position).x(), 3),
                   round(m.map(v.position).y(), 3))
                  for v in inst.mesh.vertices})
    assert got == pytest.approx(expected, abs=1e-3)
