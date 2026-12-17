# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A 2021+ material's picture comes from the file its ``<mat:images>``
entry names, not from the first file in its folder (#1329).

The first file there could be the program's own swatch (``thumbnail.jpg``: a
60 % opaque grass came in as the swatch's two triangles) or a PBR map (a
Live Component door came in as its grey roughness map, its wood being in
another material's folder)."""
import io
import zipfile
from xml.etree import ElementTree as ET

from formats import openskp_compat as compat

NS = {"mat": "http://sketchup.google.com/schemas/sketchup/1.0/material"}
URL = ("https://3dwarehouse.sketchup.com/warehouse/v1.0/entities/x/"
       "binaries/image?download=true")


def _material(texture_inner, *, filename=URL, extra=""):
    return (
        '<materialDocument xmlns="{0}" xmlns:mat="{0}">'
        '<mat:material name="m" hasTexture="1">'
        '<mat:texture textureFilename="{1}" xScale="2" yScale="3">{2}'
        '</mat:texture>{3}</mat:material></materialDocument>'
    ).format(NS["mat"], filename, texture_inner, extra)


def _extract(files, xml_name="materials/a/material.xml"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    with zipfile.ZipFile(buf) as zf:
        mat = ET.fromstring(zf.read(xml_name)).find(".//mat:material", NS)
        return compat._extract_texture_fixed(zf, xml_name, mat, NS)


LIVE_DOOR = _material(
    '<mat:images><mat:image id="1" '
    'path="materials/b/image_download=true.png"/></mat:images>',
    extra='<mat:pbrMR><mat:roughness_texture id="2" path="./.png"/>'
          '<mat:normal_texture id="3" path="./_1.png"/></mat:pbrMR>')


def test_live_component_door_takes_the_wood_not_its_roughness_map():
    tex = _extract({
        "materials/a/material.xml": LIVE_DOOR,
        "materials/a/.png": b"roughness",
        "materials/a/_1.png": b"normal",
        "materials/a/thumbnail.jpg": b"swatch",
        "materials/b/image_download=true.png": b"wood",
    })
    assert tex["data"] == b"wood"
    assert tex["filename"] == URL
    assert (tex["x_scale"], tex["y_scale"]) == (2.0, 3.0)


def test_a_colourized_copy_takes_its_source_picture_not_its_swatch():
    xml = _material(
        '<mat:images><mat:image path="materials/src/grass.jpg"/></mat:images>',
        filename="Grass Light Green.jpg")
    tex = _extract({
        "materials/a/material.xml": xml,
        "materials/a/thumbnail.jpg": b"swatch",
        "materials/src/grass.jpg": b"grass",
    })
    assert tex["data"] == b"grass"


def test_a_dot_slash_path_keeps_a_leading_dot_of_the_name():
    xml = _material('<mat:images><mat:image path="./.hidden.png"/>'
                    '</mat:images>')
    tex = _extract({"materials/a/material.xml": xml,
                    "materials/a/thumbnail.jpg": b"swatch",
                    "materials/a/.hidden.png": b"picture"})
    assert tex["data"] == b"picture"


def test_the_named_file_in_the_folder_still_comes_first():
    xml = _material('<mat:images><mat:image path="./other.png"/></mat:images>',
                    filename="pic.png")
    tex = _extract({"materials/a/material.xml": xml,
                    "materials/a/pic.png": b"named",
                    "materials/a/other.png": b"other"})
    assert tex["data"] == b"named"


def test_a_full_author_path_finds_the_file_by_its_last_part():
    tex = _extract({
        "materials/a/material.xml": _material("", filename="C:\\Users\\x\\t.jpg"),
        "materials/a/thumbnail.jpg": b"swatch",
        "materials/a/t.jpg": b"picture",
    })
    assert tex["data"] == b"picture"


def test_with_no_entry_a_sibling_is_taken_but_never_the_swatch_or_a_map():
    xml = _material("", extra='<mat:pbrMR><mat:roughness_texture '
                              'path="./.png"/></mat:pbrMR>')
    files = {"materials/a/material.xml": xml,
             "materials/a/thumbnail.jpg": b"swatch",
             "materials/a/.png": b"roughness"}
    assert _extract(files)["data"] is None
    files["materials/a/picture.jpg"] = b"picture"
    tex = _extract(files)
    assert tex["data"] == b"picture"


def test_no_texture_element_is_no_texture():
    xml = ('<materialDocument xmlns="{0}" xmlns:mat="{0}"><mat:material '
           'name="m"/></materialDocument>').format(NS["mat"])
    assert _extract({"materials/a/material.xml": xml}) is None


def test_the_installed_reader_is_fixed_after_apply():
    from openskp import _core
    compat.apply()
    assert compat._texture_choice_probe(_core._extract_texture)


def _skp(tmp_path, files):
    path = tmp_path / "m.skp"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_a_model_the_rust_reader_read_gets_the_right_picture(tmp_path):
    """The Rust port keeps the old order and the run-time patch does not
    reach it: the model it returns is corrected afterwards."""
    from types import SimpleNamespace
    path = _skp(tmp_path, {
        "materials/a/material.xml": LIVE_DOOR.replace('name="m"',
                                                      'name="door"'),
        "materials/a/.png": b"roughness",
        "materials/a/_1.png": b"normal",
        "materials/b/image_download=true.png": b"wood",
    })
    door = SimpleNamespace(name="door",
                           texture=SimpleNamespace(data=b"roughness"))
    plain = SimpleNamespace(name="plain", texture=None)
    model = SimpleNamespace(materials=[door, plain])
    assert compat.fix_texture_choice_in(model, path) == 1
    assert door.texture.data == b"wood"
    # Already right: nothing is read or changed again.
    assert compat.fix_texture_choice_in(model, path) == 0


def test_a_classic_file_is_left_alone(tmp_path):
    from types import SimpleNamespace
    path = tmp_path / "old.skp"
    path.write_bytes(b"\xff\xfe\xff\x0eSketchUp Model")
    tex = SimpleNamespace(data=b"x")
    model = SimpleNamespace(materials=[SimpleNamespace(name="m", texture=tex)])
    assert compat.fix_texture_choice_in(model, path) == 0
    assert tex.data == b"x"
