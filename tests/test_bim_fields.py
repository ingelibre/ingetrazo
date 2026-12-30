# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""{bim:…} fields: BIM values in any sheet text (Discussion #1891).

``{bim:<selection>.<property>}`` reads the model's BIM objects live, with
the BIM table's numbers: ``{bim:IfcWindow.count}``, ``{bim:IfcSlab.area}``,
``{bim:layer=Walls.IfcWall.volume}``. A text bound to a view frame counts
only what that frame's scene shows; a field that does not parse stays as
typed."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import core.bim_table as bt  # noqa: E402
from core.bim_table import EMPTY, bim_field, parse_field  # noqa: E402
from core.composition import (expand_fields,  # noqa: E402
                              set_field_context)


def _el(cls, name, metrado=None, unit="m2", **kw):
    outline = kw.get("outline", [])
    return {"class": cls, "name": name, "type": "", "storey": "",
            "layer": kw.get("layer", ""), "material": kw.get("material", ""),
            "status": "", "tag": "", "outline": outline,
            "outline_order": list(range(len(outline))),
            "props": kw.get("props", {}),
            "quantities": kw.get("quantities", {}),
            "metrado": (metrado, unit), "geo": kw.get("geo", {})}


ELEMENTS = [
    _el("IfcWindow", "W0.1", 1.0, "und", layer="Windows",
        outline=["House", "Ground floor"],
        quantities={"Width": (1.25, "m"), "Height": (1.4, "m")},
        props={"Pset_WindowCommon.FireRating": "EI30"},
        geo={"above_storey": 0.9}),
    _el("IfcWindow", "W0.2", 1.0, "und", layer="Windows",
        outline=["House", "Ground floor"],
        quantities={"Width": (0.8, "m")}, geo={"above_storey": 1.6}),
    _el("IfcWindow", "W1.1", 1.0, "und", layer="Windows",
        outline=["House", "First floor"],
        quantities={"Width": (1.25, "m")}, geo={"above_storey": 1.1}),
    _el("IfcWall", "Wall A", 28.0, "m2", layer="Walls", material="Brick",
        outline=["House", "Ground floor"],
        quantities={"NetSideArea": (28.0, "m2"),
                    "GrossVolume": (8.4, "m3")}),
    _el("IfcWall", "Wall B", 28.0, "m2", layer="Walls", material="Brick",
        outline=["House", "First floor"],
        quantities={"NetSideArea": (28.0, "m2"),
                    "GrossVolume": (8.4, "m3")}),
    _el("IfcSlab", "Slab", 80.0, "m2", layer="Slabs",
        quantities={"GrossArea": (80.0, "m2"), "GrossVolume": (16.0, "m3")}),
]


# ---- the syntax ---------------------------------------------------------------
@pytest.mark.parametrize("body, expected", [
    ("IfcWindow.count", (["IfcWindow"], [], "count")),
    ("IfcSlab.area", (["IfcSlab"], [], "area")),
    ("layer=Walls.IfcWall.volume", (["IfcWall"], [("layer", "Walls")],
                                    "volume")),
    ('name="W0.1".width', ([], [("name", "W0.1")], "width")),
    ("outline:2=Ground floor.IfcWindow.count",
     (["IfcWindow"], [("outline:2", "Ground floor")], "count")),
    ("IfcWindow.p:Pset_WindowCommon.FireRating",
     (["IfcWindow"], [], "p:Pset_WindowCommon.FireRating")),
    ("p:Pset_WindowCommon.FireRating=EI30.count",
     ([], [("p:Pset_WindowCommon.FireRating", "EI30")], "count")),
    ("IfcDoor.IfcWindow.q:Width", (["IfcDoor", "IfcWindow"], [], "q:Width")),
    ("count", ([], [], "count")),
])
def test_the_field_syntax(body, expected):
    assert parse_field(body) == expected


@pytest.mark.parametrize("body", [
    "", "IfcWindow.", "IfcWindow.nonsense", "Windows.count",
    "nonsense=1.count", "count=3.count",
])
def test_what_does_not_parse(body):
    assert parse_field(body) is None
    assert bim_field(body, ELEMENTS) is None


# ---- the values ---------------------------------------------------------------
@pytest.mark.parametrize("body, value", [
    ("IfcWindow.count", "3"),
    ("count", "6"),
    ("IfcWall.area", "56.00 m²"),                 # NetSideArea, summed
    ("IfcSlab.area", "80.00 m²"),                 # GrossArea when no Net…
    ("IfcWall.IfcSlab.volume", "32.80 m³"),       # two classes add up
    ("layer=Walls.IfcWall.volume", "16.80 m³"),
    ("outline:2=Ground floor.IfcWindow.count", "2"),
    ("outline:2=First*.count", "2"),              # wildcards
    ('name="W0.1".width', "1.25 m"),
    ("IfcWindow.width", "0.80 – 1.25 m"),         # a size: the range
    ("IfcWindow.sill", "0.90 – 1.60 m"),
    ("name=W0.1.p:Pset_WindowCommon.FireRating", None),   # dot unquoted
    ('name="W0.1".p:Pset_WindowCommon.FireRating', "EI30"),
    ("IfcWall.material", "Brick"),
    ("IfcWall.quantity", "56.00 m²"),
    ("IfcDoor.count", "0"),
    ("IfcDoor.area", EMPTY),
])
def test_the_values_are_the_bim_tables(body, value):
    assert bim_field(body, ELEMENTS) == value


# ---- in a sheet text ------------------------------------------------------------
@pytest.fixture
def model(monkeypatch):
    scene = SimpleNamespace(
        version=1, saved_views=[SimpleNamespace(
            name="Plan without walls", hidden_layers=["Walls"])])
    monkeypatch.setattr(bt, "scene_elements", lambda s: list(ELEMENTS))
    frame = SimpleNamespace(uid="f1", view_key="scene:Plan without walls",
                            w_mm=100.0, h_mm=80.0, scale_n=50)
    comp = SimpleNamespace(frames=[frame], cajetin=None, name="L-01")
    set_field_context(comp=comp, scene=scene)
    yield scene
    set_field_context()


def test_fields_expand_in_any_text_next_to_the_others(model):
    text = ("{bim:IfcWindow.count} windows, walls "
            "{bim:IfcWall.area} on sheet {nombre}")
    assert expand_fields(text) == "3 windows, walls 56.00 m² on sheet L-01"


def test_a_mistake_stays_on_paper(model):
    assert expand_fields("{bim:Windows.count}") == "{bim:Windows.count}"


def test_a_text_bound_to_a_frame_counts_what_its_scene_shows(model):
    assert expand_fields("{bim:count}") == "6"
    assert expand_fields("{bim:count}", "f1") == "4"     # walls hidden
    assert expand_fields("{bim:IfcWall.count}", "f1") == "0"


def test_no_scene_no_objects():
    set_field_context()
    assert expand_fields("{bim:IfcWindow.count}") == "0"


# ---- the real model ---------------------------------------------------------------
def test_a_real_model_is_read_once_per_version():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from tests.test_bim_table_sheet import _tagged_model
    from core.scene import Scene
    QApplication.instance() or QApplication([])
    scene = _tagged_model(Scene())
    first = bt.scene_elements(scene)
    assert bt.scene_elements(scene) is first           # cached
    set_field_context(scene=scene)
    try:
        assert expand_fields("{bim:IfcColumn.count} columns, "
                             "{bim:IfcColumn.volume}") == (
            "2 columns, 2.00 m³")
        _tagged_model(scene, n_columns=1)               # one more column
        assert expand_fields("{bim:IfcColumn.count}") == "3"
    finally:
        set_field_context()
