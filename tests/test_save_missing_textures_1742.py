# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The «Saved with missing textures» warning says WHICH images stayed out
of the document and where they were expected (#1742).

It only gave a count — «6 texture image(s) could not be read» — and the
user could not act on it. The writer now lists the unreadable images with
the reason and the material that wears them, and the warning names them,
cut short when there are many."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _square_scene():
    from core.scene import Scene
    scene = Scene()
    scene.mesh.add_face([QVector3D(0, 0, 0), QVector3D(2, 0, 0),
                         QVector3D(2, 2, 0), QVector3D(0, 2, 0)])
    return scene


def test_the_writer_lists_each_unreadable_image(tmp_path):
    from formats import igz
    scene = _square_scene()
    not_image = tmp_path / "notes.png"
    not_image.write_text("not a picture")
    face = scene.mesh.faces[0]
    face.attrs["texture"] = {"path": str(tmp_path / "gone" / "brick.png"),
                             "base": str(not_image), "sw": 1.0, "sh": 1.0}
    face.attrs["mat"] = "Brick wall"
    stats = igz.save_scene(scene, tmp_path / "doc.igz")
    assert stats["missing"] == 2
    files = {f["path"]: f for f in stats["missing_files"]}
    assert files == {
        str(tmp_path / "gone" / "brick.png"): {
            "path": str(tmp_path / "gone" / "brick.png"),
            "reason": "not_found", "material": "Brick wall"},
        str(not_image): {"path": str(not_image), "reason": "not_image",
                         "material": "Brick wall"},
    }


def test_the_plain_json_layout_lists_them_too(tmp_path):
    from formats import igz
    scene = _square_scene()
    scene.mesh.faces[0].attrs["texture"] = {"path": "/nowhere/tile.jpg"}
    stats = igz.save_scene(scene, tmp_path / "doc.igz", fmt="json")
    assert stats["missing"] == 1
    assert stats["missing_files"] == [
        {"path": "/nowhere/tile.jpg", "reason": "not_found", "material": ""}]


def test_a_save_with_every_image_readable_adds_no_list(tmp_path):
    from formats import igz
    stats = igz.save_scene(_square_scene(), tmp_path / "doc.igz")
    assert "missing_files" not in stats


def test_the_message_names_the_images_and_their_paths():
    from views.main_window import _missing_textures_message
    stats = {"missing": 2, "missing_files": [
        {"path": "/media/old/0123456789abcdef-brick.png",
         "reason": "not_found", "material": "Brick wall"},
        {"path": "/home/u/tex/floor.jpg", "reason": "no_permission",
         "material": ""},
    ]}
    text = _missing_textures_message(stats)
    assert text.startswith("2 texture image(s) could not be read")
    # the file name without the cache's hash prefix, its material, the
    # reason and the full path where it was expected
    assert "brick.png (Brick wall) — file not found" in text
    assert "/media/old/0123456789abcdef-brick.png" in text
    assert "floor.jpg — no permission to read it" in text
    assert "/home/u/tex/floor.jpg" in text


def test_a_long_list_is_cut_short():
    from views.main_window import (_MISSING_TEXTURES_SHOWN,
                                   _missing_textures_message)
    n = _MISSING_TEXTURES_SHOWN + 5
    stats = {"missing": n, "missing_files": [
        {"path": f"/t/img{i:02d}.png", "reason": "not_found", "material": ""}
        for i in range(n)]}
    text = _missing_textures_message(stats)
    assert f"/t/img{_MISSING_TEXTURES_SHOWN - 1:02d}.png" in text
    assert f"/t/img{_MISSING_TEXTURES_SHOWN:02d}.png" not in text
    assert "+5 more" in text


def test_without_the_list_the_message_is_the_old_one():
    from views.main_window import _missing_textures_message
    text = _missing_textures_message({"missing": 3})
    assert text == ("3 texture image(s) could not be read, so they were not "
                    "packed into the document — those faces will lose their "
                    "texture on another computer.")


def test_the_new_texts_are_translated():
    from core import i18n
    from views.main_window import _missing_textures_message
    stats = {"missing": 1, "missing_files": [
        {"path": "/x/a.png", "reason": "not_image", "material": ""}]}
    before = i18n.current_language()
    try:
        i18n.set_language("es")
        text = _missing_textures_message(stats)
    finally:
        i18n.set_language(before)
    assert "Imágenes que buscó:" in text
    assert "no es una imagen que pueda leer" in text


def test_saving_shows_the_list_in_the_warning(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from views.main_window import MainWindow
    shown = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda parent, title, text, *a, **k:
                        shown.append((title, text)) or QMessageBox.Ok)
    win = MainWindow()
    try:
        scene = win.viewport.scene
        scene.mesh.add_face([QVector3D(0, 0, 0), QVector3D(2, 0, 0),
                             QVector3D(2, 2, 0), QVector3D(0, 2, 0)])
        missing = str(tmp_path / "moved" / "stone.png")
        scene.mesh.faces[0].attrs["texture"] = {"path": missing}
        win._do_save(tmp_path / "project.igz")
        assert len(shown) == 1
        title, text = shown[0]
        assert title == "Saved with missing textures"
        assert "stone.png — file not found" in text
        assert missing in text
    finally:
        win._saved_version = win.viewport.scene.version
        win._confirm_discard = lambda *a, **k: True
        win.close()


def test_a_material_map_names_its_material(tmp_path):
    # A map's picture hangs from {"normal": {"texture": …, "flip": …}}:
    # its parent has no "name", and the warning listed it with no material.
    from core.materials import Material
    from formats import igz
    scene = _square_scene()
    gone = str(tmp_path / "gone" / "brick_normal.png")
    scene.materials["Brick wall"] = Material(
        name="Brick wall", color=(0.6, 0.3, 0.2),
        maps={"normal": {"texture": {"path": gone}, "flip": True}})
    stats = igz.save_scene(scene, tmp_path / "doc.igz")
    assert stats["missing"] == 1
    assert stats["missing_files"] == [
        {"path": gone, "reason": "not_found", "material": "Brick wall"}]


def test_a_material_library_names_the_map_too(tmp_path):
    from core.materials import Material
    from formats import igz, igmat
    gone = str(tmp_path / "gone" / "leaf_opacity.png")
    failed = {}
    payload = {"materials": [Material(
        name="Hoja", color=(0.2, 0.5, 0.1),
        maps={"opacity": {"texture": {"path": gone}}}).to_dict()]}
    _, missing = igz._pack_textures(payload, failed=failed)
    assert missing == 1 and failed == {gone: "Hoja"}
