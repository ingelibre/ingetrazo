# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Edge style persistence, UI edits and camera-independent render data."""
from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtGui import QVector3D

from core.edge_style import (AXIS_COLORS, EDGE_FLOATS, axis_color, edge_vertices,
                             needs_edge_renderer)
from core.layers import Layer
from core.scene import Scene
from core.style import Style

V = QVector3D


def test_edge_settings_survive_copy_library_scene_and_saved_view(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from core import style as library
    from core.camera import OrbitCamera
    from core.saved_views import SavedView
    from formats import igz

    monkeypatch.setattr(library, "_settings", lambda: QSettings(
        str(tmp_path / "styles.ini"), QSettings.IniFormat))
    style = Style(name="Ink", profile_width=5, profile_cap="round_extended",
                  depth_cue=True, depth_cue_width=6,
                  extensions=True, extension_length=-8, endpoints=True,
                  endpoint_length=7, endpoint_type="triangle", endpoint_size=12,
                  hand_drawn=True, hand_style="technical", hand_amount=7,
                  hand_double=False,
                  dashes=False, edge_color_mode="axis")
    library.save_user_style(style)
    assert library.style_by_name("Ink").to_dict() == style.to_dict()
    assert style.copy().to_dict() == style.to_dict()
    scene = Scene()
    scene.mesh.add_edge(V(0, 0, 0), V(1, 0, 0))
    scene.display_style = style
    view = SavedView.capture("Ink view", scene, OrbitCamera())
    igz.save_scene(scene, tmp_path / "ink.igz")
    loaded = Scene()
    igz.load_into(loaded, tmp_path / "ink.igz")
    assert loaded.display_style.to_dict() == style.to_dict()
    loaded.display_style = Style()
    view.apply(loaded, OrbitCamera())
    assert loaded.display_style.to_dict() == style.to_dict()


def test_old_documents_keep_defaults_and_malformed_sizes_are_bounded():
    old = Style.from_dict({"name": "Old"})
    assert old.profile_width == 1 and old.dashes and old.edge_color_mode == "same"
    assert not old.depth_cue and not old.extensions and not old.endpoints
    assert "profile_width" not in Style().to_dict()
    odd = Style.from_dict({"profile_width": -100, "depth_cue_width": 1000,
                           "extension_length": "NaN", "endpoint_length": [],
                           "edge_color_mode": "unknown", "profile_cap": "unknown",
                           "endpoint_type": [], "endpoint_size": -999})
    assert odd.profile_width == 1 and odd.depth_cue_width == 20
    assert odd.extension_length == 3 and odd.endpoint_length == 3
    assert odd.edge_color_mode == "same"
    assert odd.profile_cap == "butt" and odd.endpoint_type == "default"
    assert odd.endpoint_size == 1
    assert Style.from_dict({"extension_length": -999}).extension_length == -50
    assert not old.hand_drawn and old.hand_amount == 3 and old.hand_double
    assert old.hand_style == "sketch"
    assert not ({"hand_drawn", "hand_style", "hand_amount", "hand_double"}
                & set(Style().to_dict()))
    assert Style.from_dict({"hand_style": "unknown"}).hand_style == "sketch"
    assert Style.from_dict({"hand_style": "loose"}).hand_style == "loose"
    assert Style.from_dict({"hand_amount": 99}).hand_amount == 10
    assert Style.from_dict({"hand_amount": "x"}).hand_amount == 3


def test_default_fast_path_and_layer_dash_switch():
    scene, style = Scene(), Style()
    assert not needs_edge_renderer(style, scene)
    scene.layers.append(Layer("Dashed", linetype="dashed"))
    assert needs_edge_renderer(style, scene)
    style.dashes = False
    assert not needs_edge_renderer(style, scene)
    style.profiles = True
    style.profile_width = 5
    assert needs_edge_renderer(style, scene)
    style.profile_width = 1
    style.profile_cap = "round"
    assert needs_edge_renderer(style, scene)
    style.profile_cap = "butt"
    assert not needs_edge_renderer(style, scene)
    style.hand_drawn = True
    assert needs_edge_renderer(style, scene)


def test_axis_colors_follow_rotated_drawing_axes_and_keep_diagonal_fallback():
    fallback = (0.1, 0.2, 0.3)
    assert axis_color((-4, 0, 0), fallback) == AXIS_COLORS[0]
    assert axis_color((0, 0, 2), fallback) == AXIS_COLORS[2]
    assert axis_color((1, 1, 0), fallback) == fallback
    assert axis_color((0, 0, 0), fallback) == fallback
    basis = ((0, 1, 0), (-1, 0, 0), (0, 0, 1))
    assert axis_color((0, 2, 0), fallback, basis) == AXIS_COLORS[0]


def test_render_data_keeps_materials_normals_and_inherited_tag_patterns():
    scene = Scene()
    face = scene.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 0, 2), V(0, 0, 2)])
    face.attrs["color"] = (0.7, 0.2, 0.1)
    for edge in scene.mesh.edges:
        edge.material = {"color": (0.7, 0.2, 0.1)}
    scene.layers.append(Layer("Outline", linetype="dashdot"))
    data = edge_vertices(scene.mesh, scene, inherited_layer="Outline")
    assert len(data) == 8
    assert np.allclose(data[:, 3:6], (0.7, 0.2, 0.1))
    assert np.allclose(np.linalg.norm(data[:, 6:9], axis=1), 1)
    assert np.all(data[:, 13] == 1)  # A face boundary is a profile.
    assert np.all(data[:, 14] == 4)
    assert np.allclose(data[:, 15:19], (24, 6, 2, 6))
    assert all(edge.layer is None for edge in scene.mesh.edges)
    assert face.attrs["color"] == (0.7, 0.2, 0.1)  # Display never repaints geometry.


def test_hidden_and_degenerate_edges_are_not_displayed_and_unpainted_edges_fall_back():
    scene = Scene()
    scene.mesh.add_edge(V(0, 0, 0), V(1, 0, 0))
    hidden = scene.mesh.add_edge(V(0, 0, 1), V(1, 0, 1))
    hidden.hidden = True
    data = edge_vertices(scene.mesh, scene)
    assert len(data) == 2
    assert np.all(data[:, 3:6] == -1)
    inherited = edge_vertices(scene.mesh, scene, paint={"color": (0.1, 0.7, 0.2)})
    assert np.allclose(inherited[:, 3:6], (0.1, 0.7, 0.2))


def test_deferred_meshes_keep_lazy_topology_and_match_built_render_data(tmp_path, monkeypatch):
    from core import _native
    from core.group import Group
    from core.mesh import DeferredMesh
    from formats import igz

    monkeypatch.setattr(igz, "_LARGE_DOCUMENT", 0)
    monkeypatch.setattr(igz, "_BULK_MIN", 1)
    monkeypatch.setattr(_native, "wanted", lambda: True)
    scene = Scene()
    group = Group()
    face = group.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 0, 2), V(0, 0, 2)])
    face.attrs["color"] = (0.7, 0.2, 0.1)
    group.mesh.edges[0].material = {"color": (0.8, 0.1, 0.2)}
    scene.groups.append(group)
    path = tmp_path / "lazy.igz"
    igz.save_scene(scene, path)
    loaded = Scene()
    igz.load_into(loaded, path)
    mesh = loaded.groups[0].mesh
    assert type(mesh) is DeferredMesh
    lazy = edge_vertices(mesh, loaded)
    assert type(mesh) is DeferredMesh
    mesh.faces  # Materialize to compare the exact same mesh's eager path.
    assert np.allclose(lazy, edge_vertices(mesh, loaded))


def test_edge_controls_apply_live_and_disabled_values_survive_refresh(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from core import style as library
    from views.tray import StylesPanel

    monkeypatch.setattr(library, "_settings", lambda: QSettings(
        str(tmp_path / "styles.ini"), QSettings.IniFormat))

    class Viewport:
        scene = Scene()
        def update(self):
            pass

    class Window:
        viewport = Viewport()
        def _sync_style_menu(self):
            panel.refresh()

    window = Window()
    panel = StylesPanel(window)
    style = window.viewport.scene.display_style
    assert not panel._depth_cue_width.isEnabled()
    assert not panel._extension_length.isEnabled()
    panel._profile_width.setValue(5)
    panel._profile_caps.button(3).click()
    panel._depth_cue.setChecked(True)
    panel._depth_cue_width.setValue(7)
    panel._extensions.setChecked(True)
    panel._extension_length.setValue(-12)
    panel._endpoints.setChecked(True)
    panel._endpoint_length.setValue(8)
    panel._endpoint_types.button(3).click()
    panel._endpoint_size.setValue(14)
    panel._dashes.setChecked(False)
    panel._edge_color_mode.setCurrentIndex(panel._edge_color_mode.findData("material"))
    assert style.profile_width == 5 and style.depth_cue_width == 7
    assert style.depth_cue and style.extensions and style.endpoints
    assert style.extension_length == -12 and style.endpoint_length == 8
    assert style.profile_cap == "round_extended"
    assert style.endpoint_type == "triangle" and style.endpoint_size == 14
    assert panel._endpoint_values.currentIndex() == 1
    panel._endpoint_types.button(0).click()
    assert panel._endpoint_values.currentIndex() == 0
    assert panel._endpoint_length.value() == 8
    panel._endpoint_types.button(1).click()
    assert panel._endpoint_size.value() == 14
    assert not style.dashes and style.edge_color_mode == "material"
    assert not panel._edge_material_help.isHidden()
    panel._edge_color_mode.setCurrentIndex(panel._edge_color_mode.findData("same"))
    assert panel._edge_material_help.isHidden()
    panel._edge_color_mode.setCurrentIndex(panel._edge_color_mode.findData("material"))
    panel._extensions.setChecked(False)
    panel.refresh()
    assert style.extension_length == -12
    assert not panel._extension_length.isEnabled()
    panel._extensions.setChecked(True)
    assert panel._extension_length.value() == -12
    assert not panel._hand_amount.isEnabled() and not panel._hand_double.isEnabled()
    assert not any(b.isEnabled() for b in panel._hand_styles.buttons())
    panel._hand_drawn.setChecked(True)
    panel._hand_amount.setValue(6)
    panel._hand_double.setChecked(False)
    assert style.hand_drawn and style.hand_amount == 6 and not style.hand_double
    assert style.hand_style == "sketch" and panel._hand_double.isEnabled()
    panel._hand_styles.button(1).click()
    assert style.hand_style == "technical"
    # A technical drawing is inked once: no double stroke to choose.
    assert not panel._hand_double.isEnabled()
    panel._hand_styles.button(0).click()
    assert style.hand_style == "sketch" and panel._hand_double.isEnabled()
    panel._hand_styles.button(2).click()
    assert style.hand_style == "loose" and panel._hand_double.isEnabled()
    panel._hand_styles.button(0).click()
    panel._hand_drawn.setChecked(False)
    panel.refresh()
    assert style.hand_amount == 6 and not panel._hand_amount.isEnabled()
    panel.close()


def test_a_line_type_of_the_document_dashes_its_layers_edges():
    """«Duplicate…» on a dashed line type made one of the document's own,
    and the layer given it drew continuous in the model: the edges looked
    their dashes up among the built-in line types only."""
    from core.edge_style import MAX_DASHES, edge_dashes
    scene = Scene()
    scene.line_types = {
        "Hidden 2": {"label": "Hidden 2", "pattern": [1.5, -0.75]},
        "Dots": {"label": "Dots", "pattern": [0, -1.0]},
        "Long": {"label": "Long", "pattern": [3, -1] * 9}}
    scene.layers.append(Layer("Built-in", linetype="dashed_short"))
    scene.layers.append(Layer("Own", linetype="lin:Hidden 2"))
    for y, name in ((0.0, "Built-in"), (1.0, "Own")):
        scene.mesh.add_edge(QVector3D(0, y, 0), QVector3D(1, y, 0)).layer = name
    data = edge_vertices(scene.mesh, scene).reshape((-1, 2, EDGE_FLOATS))
    assert len(data) == 2
    for row in data:                       # the copy dashes as its original
        assert row[0, 14] == 2
        assert row[0, 15:17] == pytest.approx((6.0, 3.0))
    assert edge_dashes("lin:Dots", scene) == (0.5, 1.0)   # a dot that shows
    assert len(edge_dashes("lin:Long", scene)) == MAX_DASHES
    assert edge_dashes("lin:gone", scene) == ()           # continuous
    assert edge_dashes("phantom", scene) == (12.0, 1.5, 2.0, 1.5, 2.0, 1.5)


def test_layer_and_line_type_colours_ride_with_each_edge():
    from core.layers import set_linetype_color
    scene = Scene()
    scene.layers.append(Layer("Walls", color=(0.2, 0.4, 0.6)))
    scene.layers.append(Layer("Membrane", linetype="dashed"))
    set_linetype_color(scene, "dashed", (0.85, 0.1, 0.1))
    for y, name in ((0.0, "Walls"), (1.0, "Membrane"), (2.0, None)):
        edge = scene.mesh.add_edge(QVector3D(0, y, 0), QVector3D(1, y, 0))
        if name:
            edge.layer = name
    rows = {round(float(r[0, 1])): r[0] for r in
            edge_vertices(scene.mesh, scene).reshape((-1, 2, EDGE_FLOATS))}
    assert rows[0][23:26] == pytest.approx((0.2, 0.4, 0.6))
    assert np.all(rows[0][26:29] == -1)
    assert rows[1][26:29] == pytest.approx((0.85, 0.1, 0.1))
    # The default layer with no colour picked keeps the style's colour.
    assert np.all(rows[2][23:29] == -1)


def test_a_coloured_continuous_line_type_needs_the_styled_edges():
    from core.layers import set_linetype_color
    scene, style = Scene(), Style()
    scene.layers.append(Layer("Gas"))
    assert not needs_edge_renderer(style, scene)
    set_linetype_color(scene, "continuous", (0.9, 0.8, 0.1))
    assert needs_edge_renderer(style, scene)
    style.dashes = False
    assert not needs_edge_renderer(style, scene)
    style.edge_color_mode = "layer"
    assert needs_edge_renderer(style, scene)
    assert Style.from_dict({"edge_color_mode": "layer"}).edge_color_mode == "layer"


def test_edge_vertex_fields_do_not_share_a_name_with_the_shaders_globals():
    # A block field named like a global of the same stage (``line_color``)
    # is legal GLSL, yet some drivers then read the wrong attribute: every
    # edge took another edge's colour and dashes.
    import re
    from core.paths import app_root

    directory = app_root() / "resources" / "shaders"
    for name in ("edges.vert", "edges.geom"):
        source = (directory / name).read_text(encoding="utf-8")
        block = re.search(r"EdgeVertex\s*\{(.*?)\}", source, re.S).group(1)
        fields = set(re.findall(r"\b(\w+)\s*;", block))
        outside = source.replace(block, "")
        globals_ = set(re.findall(r"^(?:(?:uniform|flat|noperspective|in|out)\s+)*"
                                  r"(?:float|int|bool|[iu]?vec[234]|mat[234])\s+(\w+)\s*[;\[=]",
                                  outside, re.M))
        assert fields and not fields & globals_, (name, fields & globals_)
