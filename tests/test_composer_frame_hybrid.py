# SPDX-License-Identifier: GPL-3.0-or-later
"""The frame's hybrid view: the raster style's picture, drawn without its
own edges, under the exact vector lines of the hidden-line pass — colours
and textures stay a picture, every edge prints as a sharp line (a user's
request on the 0.6.5 video, 2026-12-10)."""
import json
from pathlib import Path

import numpy as np
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from core.composition import Composicion, MarcoVista
from tests.test_composer_canvas import _FakeViewport
from views.composer import ComposerWindow, FrameItem, paint_frame_mm

_app = QApplication.instance() or QApplication([])

KEYS = ("Vector lines on top (hybrid)",
        "The style's picture — colours, textures, shadows — with the exact "
        "vector lines drawn over it: the edges stay sharp lines in the PDF "
        "at any zoom. Like the vector style, it is drawn with Update views "
        "and on export; parallel views only.")


class _RecordingViewport(_FakeViewport):
    """Records the style each render ran with, like the GL viewport."""

    def __init__(self):
        super().__init__()
        self.plano_style = None
        self.style_override = None
        self.seen = []

    def _effective_style(self):
        from core.style import Style
        return self.style_override or Style()

    def render_image(self, w, h, overlays=True, sharp_shadows=False):
        self.seen.append(self._effective_style())
        img = QImage(w, h, QImage.Format_RGB32)
        img.fill(QColor(200, 30, 30))
        return img


def _composer():
    host = QWidget()
    host.viewport = _RecordingViewport()
    composer = ComposerWindow(host)
    calls = []

    def fake_hlr(frame):
        calls.append(frame)
        segs = np.array([[0.0, 5.0, 50.0, 5.0]])
        composer.hlr_cache[id(frame)] = segs
        composer.hlr_kinds[id(frame)] = None
        composer.hlr_fills[id(frame)] = []
        composer._stale.discard(id(frame))
        return segs
    composer.compute_hlr = fake_hlr
    return host, composer, calls


def test_hybrid_round_trips_and_defaults_off():
    comp = Composicion()
    comp.frames = [MarcoVista(hybrid=True)]
    again = Composicion.from_dict(comp.to_dict())
    assert again.frames[0].hybrid is True
    assert MarcoVista(**{"x_mm": 1.0}).hybrid is False         # old .igz
    comp.frames = [MarcoVista()]
    assert "hybrid" not in comp.to_dict()["frames"][0]   # saves as before


def test_only_raster_parallel_frames_are_hybrid():
    _host, composer, _calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    assert not composer.frame_is_hybrid(frame)                 # off
    frame.hybrid = True
    assert composer.frame_is_hybrid(frame)
    frame.perspective = True
    assert not composer.frame_is_hybrid(frame)                 # no HLR there
    frame.perspective = False
    frame.style = "vectorial"
    assert not composer.frame_is_hybrid(frame)                 # already lines


def test_full_render_draws_the_picture_without_edges_and_the_lines():
    host, composer, calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    frame.hybrid = True
    composer.render_frame(frame)
    style = host.viewport.seen[-1]
    assert not style.edges and not style.profiles and not style.back_edges
    assert calls == [frame]
    assert id(frame) in composer.hlr_cache
    assert id(frame) in composer.render_cache
    assert not composer.is_stale(frame)
    assert host.viewport.style_override is None                # put back


def test_quick_render_is_the_plain_picture_and_keeps_the_badge():
    host, composer, calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    frame.hybrid = True
    composer.render_frame(frame)                               # whole
    composer.render_frame(frame, lines=False)                  # a drag
    assert host.viewport.seen[-1].edges                        # edges on
    assert id(frame) not in composer.hlr_cache                 # no old lines
    assert composer.is_stale(frame)
    assert id(frame) in composer._hybrid_previews()
    assert len(calls) == 1
    # Update draws it whole again
    composer.render_frame(frame)
    assert not composer.is_stale(frame)
    assert id(frame) not in composer._hybrid_previews()


def test_auto_pass_leaves_the_quick_picture_alone():
    host, composer, calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    frame.hybrid = True
    composer.render_frame(frame, lines=False)
    n = len(host.viewport.seen)
    composer._auto_render = True
    composer.isVisible = lambda: True
    composer._auto_render_stale()
    assert len(host.viewport.seen) == n and not calls


def test_plain_raster_frame_keeps_its_edges():
    host, composer, calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    composer.render_frame(frame)
    assert host.viewport.seen[-1].edges and not calls


def _paint(frame, hlr):
    out = QImage(400, 400, QImage.Format_RGB32)
    out.fill(QColor(255, 255, 255))
    picture = QImage(400, 400, QImage.Format_RGB32)
    picture.fill(QColor(200, 30, 30))
    p = QPainter(out)
    try:
        p.scale(400 / frame.w_mm, 400 / frame.h_mm)
        paint_frame_mm(p, frame, picture, hlr=hlr, kinds=None, fills=[],
                       dpi=400 * 25.4 / frame.w_mm)
    finally:
        p.end()
    return out


def test_paint_inks_the_lines_over_the_picture():
    frame = MarcoVista(w_mm=100.0, h_mm=100.0, style="style:Architectural",
                       hybrid=True)
    line = np.array([[0.0, 50.0, 100.0, 50.0]])
    on = QColor(_paint(frame, line).pixel(200, 200))
    assert on.red() < 120 and on.green() < 120                 # ink, not red
    off = QColor(_paint(frame, line).pixel(200, 100))
    assert (off.red(), off.green()) == (200, 30)               # the picture
    frame.hybrid = False
    plain = QColor(_paint(frame, line).pixel(200, 200))
    assert (plain.red(), plain.green()) == (200, 30)


def test_panel_switch_edits_the_frame_and_steps_aside_for_vector():
    _host, composer, calls = _composer()
    frame = composer.comp.frames[0]
    frame.style = "style:Architectural"
    composer._rebuild_canvas()
    item = next(i for i in composer.canvas.items()
                if isinstance(i, FrameItem) and i.model is frame)
    item.setSelected(True)
    composer.on_selection_changed()
    assert not composer.hybrid_check.isChecked()
    assert composer.hybrid_check.isEnabled()
    composer.hybrid_check.setChecked(True)
    assert frame.hybrid is True
    assert calls and id(frame) in composer.hlr_cache           # drawn now
    assert composer.pen_cut_spin.isEnabled()                   # its pens
    idx = composer.style_combo.findData("vectorial")
    composer.style_combo.setCurrentIndex(idx)
    assert not composer.hybrid_check.isEnabled()


def test_every_language_has_the_texts():
    for f in sorted(Path("i18n").glob("*.json")):
        table = json.loads(f.read_text(encoding="utf-8"))
        for key in KEYS:
            assert table.get(key), (f.name, key[:30])
