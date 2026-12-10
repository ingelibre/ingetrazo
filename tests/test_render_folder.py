# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render ▸ «Save in»: the folder where every finished render is saved,
chosen in the panel before the first one."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QScrollArea

if QApplication.instance() is None:
    QApplication([])

from core import render_blender as rb  # noqa: E402
from core.scene import Scene  # noqa: E402


def _work(tmp_path, data=b"image", blend=None):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "render.png").write_bytes(data)
    if blend is not None:
        (work / "render.blend").write_bytes(blend)
    return work


# ---- The copy ---------------------------------------------------------------

def test_renders_are_numbered_and_never_replaced(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    first = rb.keep_render(_work(tmp_path, b"one"), out, "house-render")
    second = rb.keep_render(_work(tmp_path, b"two"), out, "house-render")
    assert [first.name, second.name] == ["house-render-001.png",
                                         "house-render-002.png"]
    assert first.read_bytes() == b"one" and second.read_bytes() == b"two"


def test_a_deleted_render_does_not_give_its_number_away(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for name in ("a-001.png", "a-007.png", "ab-050.png", "a-x.png"):
        (out / name).write_bytes(b"")
    assert rb.keep_render(_work(tmp_path), out, "a").name == "a-008.png"


def test_the_blend_goes_with_its_image_under_the_same_number(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "a-003.blend").write_bytes(b"mine")
    image = rb.keep_render(_work(tmp_path, blend=b"scene"), out, "a")
    assert image.name == "a-004.png"
    assert (out / "a-004.blend").read_bytes() == b"scene"
    assert (out / "a-003.blend").read_bytes() == b"mine"


def test_a_number_taken_meanwhile_is_skipped(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "a-001.blend").write_bytes(b"other window")
    # The listing was made before the other window wrote its file.
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(()))
    image = rb.keep_render(_work(tmp_path, blend=b"scene"), out, "a")
    assert image.name == "a-002.png"
    assert not (out / "a-001.png").exists()            # no half left behind
    assert (out / "a-001.blend").read_bytes() == b"other window"


def test_a_folder_that_is_gone_is_an_error_and_not_made_again(tmp_path):
    with pytest.raises(OSError):
        rb.keep_render(_work(tmp_path), tmp_path / "gone", "a")
    assert not (tmp_path / "gone").exists()


# ---- The panel ----------------------------------------------------------------

@pytest.fixture
def plugin(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "_rb_folder", rb.render_script().parents[2] / "plugins"
        / "render_blender.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(rb, "find_blender", lambda saved=None:
                        rb.BlenderFound(["/x/blender"], "/x/blender"))
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda: QSettings(ini, QSettings.IniFormat))
    monkeypatch.setattr(mod.RenderPanel, "_open_viewer", lambda self: None)
    mod.opened = []
    monkeypatch.setattr(mod, "open_url", mod.opened.append)
    monkeypatch.setattr(mod, "reveal_in_folder", mod.opened.append)
    return mod


def _panel(mod, document=None):
    scene = Scene()
    viewport = SimpleNamespace(width=lambda: 800, height=lambda: 600,
                               update=lambda: None, scene=scene)
    return mod.RenderPanel(SimpleNamespace(
        viewport=viewport, scene=scene,
        window=SimpleNamespace(_current_path=document),
        document_data=lambda default=None: {},
        set_document_data=lambda data: None))


def _finish(panel, work):
    panel._work = work
    panel._keep_name = panel._render_name()
    panel._finished(0, None)


def test_without_a_folder_nothing_changes(plugin, tmp_path):
    panel = _panel(plugin)
    assert panel._folder is None and panel._folder_clear.isHidden()
    work = _work(tmp_path)
    _finish(panel, work)
    assert panel._kept is None and panel._image == work / "render.png"
    panel._open_folder()
    assert plugin.opened == [work]


def test_the_chosen_folder_is_remembered_and_cleared(plugin, tmp_path,
                                                     monkeypatch):
    out = tmp_path / "R&D renders"
    out.mkdir()
    panel = _panel(plugin)
    monkeypatch.setattr(plugin.file_dialogs, "getExistingDirectory",
                        lambda *a, **k: str(out))
    panel._folder_btn.resize(400, 30)
    panel._folder_btn.click()
    again = _panel(plugin)
    assert again._folder == out and not again._folder_clear.isHidden()
    assert again._folder_btn.toolTip() == str(out)
    assert panel._folder_btn.text() == "R&&D renders"     # no mnemonic
    # Cancelling the dialog keeps it; × forgets it and deletes nothing.
    monkeypatch.setattr(plugin.file_dialogs, "getExistingDirectory",
                        lambda *a, **k: "")
    again._folder_btn.click()
    assert again._folder == out
    again._folder_clear.click()
    assert _panel(plugin)._folder is None and out.is_dir()


def test_a_finished_render_is_saved_under_the_documents_name(plugin, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    panel = _panel(plugin, tmp_path / "house.igz")
    panel._set_folder(out)
    _finish(panel, _work(tmp_path))
    assert [p.name for p in out.iterdir()] == ["house-render-001.png"]
    assert "house-render-001.png" in panel._status.text()
    panel._open_folder()
    assert plugin.opened == [out / "house-render-001.png"]


def test_an_unsaved_model_still_gets_a_name(plugin, tmp_path):
    panel = _panel(plugin)
    panel._set_folder(tmp_path)
    _finish(panel, _work(tmp_path))
    assert (tmp_path / "render-001.png").is_file()


def test_a_failed_save_says_so_and_opens_where_the_image_is(plugin, tmp_path):
    panel = _panel(plugin)
    panel._set_folder(tmp_path / "gone")
    work = _work(tmp_path)
    _finish(panel, work)
    assert "gone" in panel._status.text() and "#show" in panel._status.text()
    assert panel._image == work / "render.png"
    panel._work = tmp_path / "a-sync"                # a synced draft came later
    panel._open_folder()
    assert plugin.opened == [work]


def test_synced_drafts_are_not_saved_there(plugin, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    panel = _panel(plugin)
    panel._set_folder(out)
    panel._viewer = SimpleNamespace(set_image=lambda *a: None)
    panel._sync = SimpleNamespace(active=True)
    panel._synced(_work(tmp_path) / "render.png")
    assert panel._image is not None and not list(out.iterdir())


def test_the_folder_stays_put_while_rendering(plugin, tmp_path):
    panel = _panel(plugin)
    panel._set_folder(tmp_path)
    panel._set_running(True)
    assert not panel._folder_btn.isEnabled()
    assert not panel._folder_clear.isEnabled()
    assert panel._folder_open.isEnabled()
    panel._set_running(False)
    assert panel._folder_btn.isEnabled()


def test_a_long_folder_name_does_not_widen_the_tray(plugin):
    panel = _panel(plugin)
    panel._set_folder(Path("/r/a"))
    before = panel.minimumSizeHint().width()
    panel._set_folder(Path("/r") / ("a very long folder name " * 8).strip())
    panel._folder_btn.resize(120, 30)
    panel._folder_btn.grab()                   # hidden: lays it out now
    assert panel.minimumSizeHint().width() <= before
    button = panel._folder_btn
    assert "…" in button.text()
    assert (button.fontMetrics().horizontalAdvance(button.text())
            <= button.width())


# ---- «Render», the panel's main button ------------------------------------------

def test_render_stays_in_sight_below_the_settings(plugin):
    panel = _panel(plugin)
    settings = panel.findChild(QScrollArea)
    assert settings.isAncestorOf(panel._engine)
    for w in (panel._go, panel._stop, panel._bar, panel._folder_btn,
              panel._sync_box, panel._status):
        assert not settings.isAncestorOf(w)
    # The tallest button there, and Cancel takes exactly its place.
    panel.resize(300, 800)
    panel.grab()
    place = panel._go.geometry()
    assert place.height() > panel._folder_btn.height()
    panel._set_running(True)
    panel.grab()
    assert panel._stop.size() == place.size()


def test_a_long_failure_scrolls_instead_of_filling_the_panel(plugin):
    panel = _panel(plugin)
    panel.resize(300, 700)
    panel.grab()
    assert panel._status_area.isHidden()             # nothing said, no gap
    panel._say("Done.")
    short = panel._status_area.height()
    panel._say("<br>".join(["a line of Blender's output"] * 40))
    assert 0 < short < panel._status_area.height() <= 110
    assert not panel._status_area.isHidden()


def test_the_fixed_part_grows_only_by_its_message(plugin):
    panel = _panel(plugin)
    panel.resize(300, 900)
    panel.grab()
    foot = panel._go.parentWidget()
    before = foot.height()
    panel._say("Done.")
    panel.layout().activate()
    panel.grab()
    assert foot.height() - before <= panel._status_area.height() + 12


def test_the_fixed_part_fits_a_narrow_tray_in_every_language(plugin, tmp_path):
    from core import i18n
    before = i18n.current_language()
    try:
        for lang in i18n.available_languages():
            i18n.set_language(lang)
            panel = _panel(plugin)
            panel._set_folder(tmp_path)
            assert panel.minimumSizeHint().width() <= 245, lang
    finally:
        i18n.set_language(before)


def test_the_passes_go_beside_the_render_under_its_number(tmp_path):
    """Passes (#1817) rendered into a folder of one's own (#1816) are kept
    there too, named as «Save image…» with the passes names them."""
    out = tmp_path / "out"
    out.mkdir()
    rb.keep_render(_work(tmp_path, b"one"), out, "a")
    work = _work(tmp_path, b"two")
    depth = work / "render-depth.png"
    depth.write_bytes(b"depth")
    exr = rb.passes_exr(work)
    exr.write_bytes(b"exr")
    image = rb.keep_render(work, out, "a",
                           passes=[depth, exr, work / "render-gone.png"])
    assert image.name == "a-002.png"
    assert (out / "a-002-depth.png").read_bytes() == b"depth"
    assert (out / "a-002-passes.exr").read_bytes() == b"exr"
    assert not (out / "a-002-gone.png").exists()
    # A pass file in the way moves the whole render to the next number.
    (out / "a-003-depth.png").write_bytes(b"other")
    assert rb.keep_render(work, out, "a", passes=[depth]).name == "a-004.png"
    assert not (out / "a-003.png").exists()
