# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A .skp texture is written under a name every system accepts (#1329).

A Live Component's material names its image after the 3D Warehouse URL it
came from, ``.../binaries/image?download=true``; Windows refuses the «?», so
the write failed and the material came in as a plain colour."""
import re
from types import SimpleNamespace

import pytest

from formats import skp_openskp as skp

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 24
WINDOWS_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

URL = ("https://3dwarehouse.sketchup.com/warehouse/v1.0/entities/"
       "02e776dd-5f9b-41a5-98a9-76748e6e2c92/binaries/image?download=true")


@pytest.mark.parametrize("filename, data, expected", [
    (URL, PNG, "image-download=true.png"),
    (URL, JPG, "image-download=true.jpg"),
    ("C:\\Users\\Allan\\Desktop\\theater.jpg", JPG, "theater.jpg"),
    ("/Users/ogi/Downloads/image.003.png", PNG, "image.003.png"),
    ("java dedon.jpg", JPG, "java dedon.jpg"),
    ("a:b*c|d.png", PNG, "a-b-c-d.png"),
    ("CON.png", PNG, "_CON.png"),
    ("texture. ", PNG, "texture.png"),
    ("noext", b"unknown", "noext"),
    ("", PNG, ""),
    (None, PNG, ""),
])
def test_texture_file_name(filename, data, expected):
    assert skp._texture_file_name(filename, data) == expected


def test_a_long_name_keeps_its_suffix():
    name = skp._texture_file_name("x" * 300 + ".jpg", JPG)
    assert len(name) == 150 and name.endswith(".jpg")


def test_live_component_textures_are_written(tmp_path, monkeypatch):
    """Two materials with the same URL name and different pictures (the
    Live Component case of #1329) each keep their own image, under names
    with no character Windows forbids."""
    monkeypatch.setattr(skp, "_texture_dir", lambda _: tmp_path)
    wood, grey = PNG + b"wood", PNG + b"grey-roughness"
    materials = {
        7: SimpleNamespace(name="<LC>Pocket Sliding Door_Material",
                           texture=SimpleNamespace(data=wood, filename=URL,
                                                   width=1, height=1),
                           color=(170, 125, 81), colorized=False),
        8: SimpleNamespace(name="<LC>Simple Wardrobe_Material2",
                           texture=SimpleNamespace(data=grey, filename=URL,
                                                   width=1, height=1),
                           color=(170, 125, 81), colorized=False),
    }
    attrs, _ = skp._material_attrs(
        SimpleNamespace(materials_by_id=materials), "a.skp")
    paths = {mid: attrs[mid]["texture"]["path"] for mid in (7, 8)}
    assert len(set(paths.values())) == 2
    for mid, data in ((7, wood), (8, grey)):
        written = tmp_path / paths[mid].rsplit("/", 1)[-1]
        assert written.read_bytes() == data
        assert not WINDOWS_BAD.search(written.name)
        assert written.suffix == ".png"
