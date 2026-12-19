# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Render Studio with Blender 4.x: its compositor is another one (a single tree in the scene, no node groups), and the layers, the depth
and the effects were left out without a word. Blender itself is not needed here: what is tested is which compositor the script takes,
and that the panel says what a picture came out without."""
from __future__ import annotations

import ast
import importlib
import json
import os
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import extensions  # noqa: E402
from core.paths import app_root  # noqa: E402

_app = QApplication.instance() or QApplication([])
pytestmark = pytest.mark.usefixtures("vendored_extensions")
STUDIO = app_root() / "plugins" / "render_studio"


def _studio(name):
    extensions.discover_plugins([app_root() / "plugins"])
    return importlib.import_module(f"ingetrazo_plugin_render_studio.{name}")


def _script(bpy=None):
    """The compositor's part of the Blender script (which needs bpy to be imported whole)."""
    path = STUDIO / "blender" / "studio_scene.py"
    names = {"render_pass", "_Sockets4", "_Mix4", "_Tree4", "has_compositor", "compositor_of", "use_compositor", "new_compositor",
             "remove_compositor", "write_sockets", "PASS_NAMES_4", "vignette_sizes"}
    keep = [n for n in ast.parse(path.read_text(encoding="utf-8")).body
            if getattr(n, "name", "") in names or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in names)]
    mod = types.ModuleType("compositor_under_test")
    mod.os, mod.bpy = os, bpy
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"), mod.__dict__)
    return mod


class Node(dict):
    """A node: custom properties as in Blender, and named sockets that are just marks."""
    __hash__ = object.__hash__
    __eq__ = object.__eq__

    def __init__(self, kind):
        super().__init__()
        self.bl_idname, self.mute = kind, False
        self.inputs, self.outputs = [(self, "in", i) for i in range(3)], [(self, "out", 0)]


class Nodes(list):
    refused = ()

    def new(self, kind):
        if kind in self.refused:
            raise RuntimeError(f"Node type {kind} undefined")
        self.append(Node(kind))
        return self[-1]


class Tree:
    def __init__(self, name=""):
        self.name, self.nodes, self.joined = name, Nodes(), []
        self.links = types.SimpleNamespace(new=lambda a, b: self.joined.append((a, b)))
        self.interface = types.SimpleNamespace(new_socket=lambda *a, **k: None)


class Scene4:
    """As in Blender 4.x: turning ``use_nodes`` on the first time makes a tree with nodes in it."""

    def __init__(self, refused=()):
        self.node_tree, self._use = None, False
        self.refused, self.frame_current = refused, 1

    @property
    def use_nodes(self):
        return self._use

    @use_nodes.setter
    def use_nodes(self, on):
        self._use = on
        if on and self.node_tree is None:
            self.node_tree = Tree()
            self.node_tree.nodes.refused = self.refused
            self.node_tree.nodes.new("CompositorNodeRLayers")
            self.node_tree.nodes.new("CompositorNodeComposite")


def _shown(scene):
    return [n for n in scene.node_tree.nodes if n.bl_idname == "CompositorNodeComposite"]


def test_blender_5_keeps_a_node_group_per_tree():
    groups = []

    def new(name, kind):
        assert kind == "CompositorNodeTree"
        groups.append(Tree(name))
        return groups[-1]

    bpy = types.SimpleNamespace(data=types.SimpleNamespace(node_groups=types.SimpleNamespace(new=new, remove=groups.remove)))
    s = _script(bpy)
    scene = types.SimpleNamespace(compositing_node_group=None)
    tree, out = s.new_compositor(scene, "IngeTrazo studio")
    assert tree is groups[0] and out.bl_idname == "NodeGroupOutput"
    assert scene.compositing_node_group is None                  # made, not used yet
    s.use_compositor(scene, tree)
    assert s.compositor_of(scene) is tree
    s.use_compositor(scene, None)
    s.remove_compositor(scene, tree)
    assert scene.compositing_node_group is None and groups == []


def test_blender_4_keeps_the_trees_side_by_side_and_shows_one():
    s = _script()
    scene = Scene4()
    assert s.has_compositor(scene) and s.compositor_of(scene) is None
    look, look_out = s.new_compositor(scene, "look")
    assert not scene.use_nodes and scene.node_tree.nodes == [look_out]      # the nodes Blender puts there by itself are gone
    s.use_compositor(scene, look)
    writes = look.nodes.new("CompositorNodeOutputFile")
    assert scene.use_nodes and s.compositor_of(scene).name == "look"

    kept = s.compositor_of(scene)                                # the quick render of the depth: another tree, then back
    depth, depth_out = s.new_compositor(scene, "depth")
    s.use_compositor(scene, depth)
    assert s.compositor_of(scene).name == "depth" and len(_shown(scene)) == 1
    assert scene.node_tree.joined[-1] == (depth_out.outputs[0], _shown(scene)[0].inputs[0])
    assert writes.mute                                           # or it would write over the picture's own passes
    s.use_compositor(scene, kept)
    s.remove_compositor(scene, depth)
    assert s.compositor_of(scene).name == "look" and not writes.mute
    assert set(scene.node_tree.nodes) == {look_out, writes, *_shown(scene)}

    s.use_compositor(scene, None)
    assert not scene.use_nodes and not _shown(scene) and s.compositor_of(scene) is None


def test_before_4_5_the_mix_node_is_the_compositors_own():
    s = _script()
    tree, _out = s.new_compositor(Scene4(refused=("ShaderNodeMix", "ShaderNodeMath")), "look")
    mix = tree.nodes.new("ShaderNodeMix")
    mix.blend_type = "MULTIPLY"
    node = mix.mixer
    assert node.bl_idname == "CompositorNodeMixRGB" and node.blend_type == "MULTIPLY"
    assert [mix.inputs[k][2] for k in ("Factor", "A", "B")] == [0, 1, 2] and mix.outputs["Result"] is node.outputs[0]
    assert tree.nodes.new("ShaderNodeMath").bl_idname == "CompositorNodeMath"


def test_the_passes_are_found_by_either_name():
    s = _script()
    old, new = types.SimpleNamespace(outputs={"AO": 1}), types.SimpleNamespace(outputs={"Ambient Occlusion": 2})
    assert s.render_pass(old, "Ambient Occlusion") == 1 and s.render_pass(new, "Ambient Occlusion") == 2
    assert s.render_pass(old, "Material Index") is None


def test_the_passes_are_on_before_the_node_that_gives_them():
    """Blender 5.0's Render Layers node only has the passes that were on when it was made: no occlusion and no fog otherwise."""
    tree = ast.parse((STUDIO / "blender" / "studio_scene.py").read_text(encoding="utf-8"))
    build = next(n for n in tree.body if getattr(n, "name", "") == "build_compositor")
    on = [n.lineno for n in ast.walk(build) if isinstance(n, ast.Attribute) and n.attr.startswith("use_pass_")]
    made = [n.lineno for n in ast.walk(build) if isinstance(n, ast.Constant) and n.value == "CompositorNodeRLayers"]
    assert len(made) == 1 and on and max(on) < made[0]


@pytest.mark.parametrize("width, height", [(1920, 1080), (480, 300), (1000, 1000), (3000, 1000)])
def test_the_vignette_darkens_the_corners_only(width, height):
    (w, h), blur = _script().vignette_sizes(width, height)
    half_w, half_h = w * width / 2, h * width / 2                # both are in picture widths
    assert (width / 2 / half_w) ** 2 + (height / 2 / half_h) ** 2 > 1.2     # the corner is out of the ellipse…
    assert half_w > width / 2 and half_h > height / 2                       # …and the middle of each side in it
    assert blur == (pytest.approx(0.45 * width), pytest.approx(0.45 * height))


def test_the_vignette_of_portraits_and_panoramas_is_the_one_they_had():
    s = _script()
    assert s.vignette_sizes(300, 600) == s.vignette_sizes(2000, 1000, panorama=True) == ((1.35, 1.35), (300.0, 300.0))


def test_what_could_not_be_made_is_read_from_blenders_words(tmp_path):
    panel = _studio("panel")
    lines = ["INGETRAZO not made psd no layers", "Fra:1 whatever", "INGETRAZO not made bloom", "INGETRAZO not made bloom",
             "INGETRAZO not made somethingnew"]
    assert panel.lost_extras(lines) == ["psd", "bloom"]
    picture = tmp_path / "render.png"
    assert panel.lost_extras([], picture) == ["psd"]             # asked for, and not there: said even if Blender said nothing
    Path(_studio("depth_fx").layers_file(picture)).write_bytes(b"8BPS")
    assert panel.lost_extras([], picture) == []
    said = panel.lost_text(["psd", "materials"])
    assert "PSD" in said and "{what}" not in said


def test_every_effect_the_script_can_lose_has_a_name_in_the_panel():
    panel = _studio("panel")
    tree = ast.parse((STUDIO / "blender" / "studio_scene.py").read_text(encoding="utf-8"))
    said = {c.args[0].value for c in ast.walk(tree) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "lost"
            and c.args and isinstance(c.args[0], ast.Constant)}
    assert said and said <= set(panel.EXTRAS)


def test_the_panel_ends_saying_it(tmp_path, monkeypatch):
    """``_done`` with a picture but no PSD: the last words are not a plain «Done»."""
    panel = _studio("panel")
    picture = tmp_path / "render.png"
    picture.write_bytes(b"x")
    said = []
    fake = types.SimpleNamespace(
        proc=None, _save_to=str(tmp_path / "out.png"), output=picture, _cancelled=False, _asked_psd=True,
        _log_lines=["INGETRAZO not made fog no mist pass"], _stop_clock=lambda: None, _bake_lines=lambda: None, _autosave=lambda: None,
        _save_as_rendered=lambda to: True, _set_status=said.append, _back_to_preview_if_open=lambda: None,
        finished=types.SimpleNamespace(emit=lambda r: None))
    monkeypatch.setattr(panel, "QSettings", lambda: types.SimpleNamespace(setValue=lambda *a: None))
    panel.StudioPanel._done(fake, 0, None)
    assert fake.last_lost == ["psd", "fog"] and "PSD" in said[-1]
    Path(_studio("depth_fx").layers_file(picture)).write_bytes(b"8BPS")
    fake._save_to, fake._log_lines = str(tmp_path / "out.png"), []
    panel.StudioPanel._done(fake, 0, None)
    assert fake.last_lost == [] and "PSD" not in said[-1]


WORDS = ("Download Blender (about {mb} MB)", "Download Blender from blender.org", "Downloading Blender…", "Search a setting…", "No Blender found",
         "The Blender program that makes the images. IngeTrazo's Render tab uses the same one. Type a path and press Enter, or use the "
         "folder button.",
         "Blender (free) makes the images. Press Download and IngeTrazo gets it for you, or, if you already have Blender 4.2 or newer, "
         "choose its program.", "Without: {what}. Blender could not make it (details in the log).")


@pytest.mark.parametrize("text", WORDS)
def test_the_words_are_in_spanish(text):
    es = json.loads((STUDIO / "locales" / "es.json").read_text(encoding="utf-8"))
    assert es.get(text) and es[text] != text and ("{what}" in es[text]) == ("{what}" in text) and ("{mb}" in es[text]) == ("{mb}" in text)
