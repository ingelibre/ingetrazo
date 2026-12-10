# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The model's angular and diameter dimensions, projected onto a sheet,
follow Rafael's ISO rules like the linear ones (0.6.5 review).

- Angular: the value runs along the arc and ABOVE it, read anticlockwise
  (rules 1 and 2). Flat on the page it straddled the arc wherever the arc
  ran steep — ten of twelve orientations.
- Diameter: the value keeps off the centre, which belongs to the axes
  (rule 3), on the half its text reads toward — where the sheet's own
  diameter cota puts it (Marco, 2026-09-20).
"""
from __future__ import annotations

import math

import pytest
from PySide6.QtGui import QFont, QFontMetricsF, QVector3D

from core.dimension import AngleDimension, Dimension


def V(x, y):
    return QVector3D(x, y, 0)


def _page(p):
    """Top view at 1:100: 10 mm a metre, page y downward."""
    return (p.x() * 10.0, -p.y() * 10.0)


def _ink_box(text, size):
    """The value's ink, in its own turned axes, as _paint_annots_mm draws
    it: centred on x, the bottom of its line box on y = 0."""
    f = QFont("Sans Serif")
    f.setPixelSize(100)
    f.setBold(True)
    fm = QFontMetricsF(f)
    s = size / 100.0 * 0.75
    w = fm.horizontalAdvance(text) * s
    desc, cap = fm.descent() * s, fm.capHeight() * s
    return -w / 2, -desc - cap, w / 2, -desc


def _crosses(seg, rect):
    (x0, y0), (x1, y1) = seg
    rx0, ry0, rx1, ry1 = rect
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - rx0), (dx, rx1 - x0),
                 (-dy, y0 - ry0), (dy, ry1 - y0)):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return False
    return True


@pytest.mark.parametrize("start", range(0, 360, 30))
def test_an_angular_value_sits_above_its_arc_and_reads_anticlockwise(start):
    from views.composer import ComposerWindow
    t1, t2, tm = (math.radians(a) for a in (start, start + 60, start + 30))
    d = AngleDimension(V(0, 0), V(math.cos(t1) * 1.2, math.sin(t1) * 1.2),
                       V(0, 0), V(math.cos(t2) * 1.2, math.sin(t2) * 1.2),
                       V(math.cos(tm) * 0.8, math.sin(tm) * 0.8))
    marks = ComposerWindow._angle_dimension_marks(
        d, _page, {"ends": "arrow"}, 2.8)
    _k, x, y, deg, text, size = marks[-1]
    assert -90.0 <= deg < 90.0                            # rule 2
    # along the arc: the arc's tangent at its middle, made readable
    f = d.frame()
    half = math.radians(d.value()) / 2
    (ax, ay), (bx, by) = (_page(d._arc_at(half - 1e-3, f)),
                          _page(d._arc_at(half + 1e-3, f)))
    turn = (deg - math.degrees(math.atan2(by - ay, bx - ax))) % 180.0
    assert min(turn, 180.0 - turn) < 0.5
    # and its ink crosses none of the dimension's own lines (rule 1)
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))

    def local(px, py):
        return ((px - x) * c + (py - y) * s, -(px - x) * s + (py - y) * c)

    box = _ink_box(text, size)
    for m in marks:
        if m[0] == "line":
            assert not _crosses((local(m[1], m[2]), local(m[3], m[4])), box)


def test_a_diameter_value_keeps_off_the_centre():
    from views.composer import ComposerWindow
    from views.main_window import MainWindow
    win = MainWindow()
    comp = ComposerWindow(win)
    try:
        scene = win.viewport.scene
        for i, deg in enumerate((0, 60, 90, 150, 200, 300)):
            t = math.radians(deg)
            c = V(i * 4.0, 0)
            scene.dimensions.append(Dimension(
                c, c + V(math.cos(t), math.sin(t)) * 1.5, QVector3D(),
                kind="diameter"))
        scene.mesh.add_face([V(-2, -2), V(23, -2), V(23, 2), V(-2, 2)])
        scene.version += 1
        frame = comp.comp.frames[0]
        frame.view_key, frame.style = "std:top", "vectorial"
        frame.w_mm, frame.h_mm, frame.scale_n = 300.0, 100.0, 100.0
        frame.annotations = True
        annots = comp.compute_annotations(frame)
        lines = [a for a in annots if a[0] == "line"]
        texts = [a for a in annots if a[0] == "text"]
        assert len(texts) == len(lines) == 6
        for (_k, x0, y0, x1, y1), (_t, x, y, deg, text, size) in zip(
                lines, texts):
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            r = math.hypot(x1 - x0, y1 - y0) / 2
            off = math.hypot(x - cx, y - cy)
            assert off == pytest.approx(r / 2, abs=1e-3)   # halfway out
            h = math.radians(deg)                     # toward where it reads
            assert (x - cx) * math.cos(h) + (y - cy) * math.sin(h) > 0
    finally:
        comp.close()
        win._saved_version = win.viewport.scene.version
        win.close()
