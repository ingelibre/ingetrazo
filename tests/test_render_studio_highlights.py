# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A review of 0.6.5's render (a video course on Render Studio) missed three things:

* «Highlights»: raising the exposure burns the sky and the windows out, and there was nothing to bring them back. Now a
  slider of Corrections compresses the light parts in Blender's compositor (before the view's exposure), keeping the rest.
* The white balance in kelvin (6500 K neutral, as other renderers write it) was there, but only in the Expert page: it is
  now among the Corrections of the simple view.
* A photo of the real place behind the model was there too (Background ▸ Show ▸ Fixed picture), but the reviewer looked
  for it in Horizon: Horizon now has a button that takes him there."""
from __future__ import annotations

import ast
import importlib
import json
import os
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from PySide6.QtWidgets import QApplication, QComboBox  # noqa: E402

from core import extensions  # noqa: E402
from core.paths import app_root  # noqa: E402

_app = QApplication.instance() or QApplication([])
pytestmark = pytest.mark.usefixtures("vendored_extensions")
STUDIO = app_root() / "plugins" / "render_studio"


def _studio(name):
    extensions.discover_plugins([app_root() / "plugins"])
    return importlib.import_module(f"ingetrazo_plugin_render_studio.{name}")


def _curve():
    """``highlight_curve`` and its constants, out of the Blender script (which needs bpy to be imported whole)."""
    path = STUDIO / "blender" / "studio_scene.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keep = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name == "highlight_curve")
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", "").startswith("HIGHLIGHT_") for t in n.targets))]
    mod = types.ModuleType("highlights_under_test")
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"), mod.__dict__)
    return mod.highlight_curve


def test_highlights_leave_the_picture_below_the_knee_and_bring_down_what_burns():
    curve = _curve()
    for lum in (0.0, 0.05, 0.18, 0.4, 0.6):                    # shadows, mid-grey, light grey: untouched
        assert curve(lum, 1.0) == pytest.approx(lum)
    for lum in (2.0, 8.0, 16.0, 64.0):                         # a sky, a window, the sun on glass
        assert curve(lum, 0.0) == pytest.approx(lum)           # off: as rendered
        assert curve(lum, 1.0) < curve(lum, 0.5) < lum         # the more, the lower
    burnt = [curve(x, 1.0) for x in (1.0, 2.0, 4.0, 8.0, 16.0, 64.0)]
    assert burnt == sorted(burnt)                              # brighter stays brighter: no inverted halos
    assert curve(16.0, 1.0) < 4.0                              # a window AgX would burn out comes back to a light grey


def test_the_knee_follows_the_exposure():
    """The compositor works before the view's exposure: with +2 EV the knee is 4 × lower in the scene's light."""
    curve = _curve()
    assert curve(0.3, 1.0, exposure=2.0) < 0.3
    assert curve(0.1, 1.0, exposure=2.0) == pytest.approx(0.1)


def test_the_slider_is_a_correction_of_the_simple_view_and_reaches_blender():
    presets, params = _studio("presets"), _studio("params")
    assert presets.SLIDERS["highlights"][1:4] == (0.0, 1.0, 0.0)
    assert "highlights" in presets.SIMPLE_SLIDERS and presets.SLIDER_PAGE["highlights"] == "image"
    names = list(presets.SLIDERS)
    assert names.index("highlights") == names.index("exposure_bias") + 1      # next to the exposure it fixes
    block, _amb = presets.studio("clear")
    assert "highlights" not in block                                          # an old document renders as before
    assert presets.apply_sliders(block, {"highlights": 0.4})["highlights"] == pytest.approx(0.4)
    assert presets.apply_sliders(block, {"highlights": 3})["highlights"] == 1.0
    by_key = {p.key: p for p in params.PARAMS}
    assert by_key["image.highlights"].simple and by_key["image.highlights"].group == "image"


def test_the_white_balance_in_kelvin_is_in_the_simple_view():
    by_key = {p.key: p for p in _studio("params").PARAMS}
    kelvin = by_key["image.kelvin"]
    assert kelvin.simple and kelvin.group == "image" and kelvin.fmt == "{:.0f} K"


def test_every_language_has_the_new_texts():
    presets = _studio("presets")
    texts = ("Highlights", presets.SLIDER_HINTS["highlights"], "Use a photo of mine as the background…")
    for path in sorted((STUDIO / "locales").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for text in texts:
            assert data.get(text), (path.name, text)


def test_horizons_button_takes_to_the_fixed_picture():
    panel = _studio("panel")
    bg, pic = QComboBox(), QComboBox()
    for key in ("sky", "pano", "picture", "flat"):
        bg.addItem(key, key)
    pic.addItem("None", "")
    pic.addItem("photo.jpg", "/fotos/photo.jpg")
    asked = []
    pic.addItem("Choose a file…", panel._CHOOSE)
    pic.currentIndexChanged.connect(lambda i: asked.append(pic.itemData(i)))
    fake = types.SimpleNamespace(bg_mode=bg, backdrop=pic)
    panel.StudioPanel._use_own_photo(fake)
    assert bg.currentData() == "picture" and asked == [panel._CHOOSE]       # none chosen yet: the file dialog
    asked.clear()
    pic.setCurrentIndex(1)
    asked.clear()
    bg.setCurrentIndex(0)
    panel.StudioPanel._use_own_photo(fake)
    assert bg.currentData() == "picture" and asked == []                    # one already chosen: it is kept


def test_highlights_are_saved_with_the_settings_and_explained():
    """The slider was left out of the saved settings: a document closed and
    opened again had lost it. Render Studio's own tests asked for it."""
    params = _studio("params")
    look_model = _studio("look_model")
    help_text = _studio("help_text")
    assert params.SLIDER_KEYS.get("image.highlights") == "highlights"
    values = dict(params.defaults(), **{"image.highlights": 0.6})
    again = look_model.from_v1(look_model.to_v1(values))
    assert again["image.highlights"] == pytest.approx(0.6)
    assert "<b>Highlights</b>" in help_text.html()


def test_the_own_photo_link_wraps_in_a_narrow_tray():
    """«Use a photo of mine as the background…» was a button wider than a
    240 px tray; it is a link that wraps and still leads to the picture."""
    panel = _studio("panel")
    link = panel._LinkLabel("Use a photo of mine as the background…")
    assert link.wordWrap()
    hits = []
    link.clicked.connect(lambda: hits.append(1))
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    link.resize(200, 40)
    for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
        ev = QMouseEvent(kind, QPointF(10, 10), QPointF(10, 10), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(link, ev)
    assert hits == [1]
