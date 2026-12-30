# SPDX-License-Identifier: GPL-3.0-or-later
"""Cycles leaves an AMD graphics built into the processor out of HIP: on a
Radeon 780M it hung the card and closed the desktop session. The render
script (run inside Blender) and the engine probe make the same choice."""
from __future__ import annotations

import ast
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

INTEGRATED = ["AMD Radeon 780M Graphics", "AMD Radeon 680M", "AMD Radeon 890M Graphics",
              "AMD Radeon 8060S Graphics", "AMD Radeon Graphics", "AMD Radeon(TM) Graphics",
              "AMD Radeon Vega 8 Graphics", "AMD Radeon 610M"]
DISCRETE = ["AMD Radeon RX 7900 XTX", "AMD Radeon RX 6800M", "AMD Radeon RX 7600S",
            "AMD Radeon PRO W7900", "AMD Radeon Pro W6800", "AMD Radeon VII",
            "NVIDIA GeForce RTX 4070", ""]


def _dev(name, type_="HIP"):
    return types.SimpleNamespace(name=name, type=type_, use=False)


def _render_scene_functions():
    """integrated_amd and usable_gpus from render_scene.py, without bpy."""
    src = (ROOT / "resources/blender/render_scene.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    keep = [n for n in tree.body
            if (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("_IGPU", "_DISCRETE"))
            or (isinstance(n, ast.FunctionDef) and n.name in ("integrated_amd", "usable_gpus"))]
    ns: dict = {"re": __import__("re"), "os": __import__("os")}
    exec(compile(ast.Module(body=keep, type_ignores=[]), "render_scene", "exec"), ns)
    return ns


def _probe_usable():
    """usable() from the engine probe's Blender script, without bpy."""
    src = (ROOT / "plugins/render_studio/engine_probe.py").read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SCRIPT":
            script = eval(compile(ast.Expression(node.value), "probe", "eval"), {"_MARK": "M"})
            break
    head = script.split("found = ")[0].replace("import bpy\n", "")
    ns: dict = {}
    exec(head, ns)
    return ns["usable"]


@pytest.mark.parametrize("name", INTEGRATED)
def test_integrated_left_out(name, monkeypatch):
    monkeypatch.delenv("INGETRAZO_BLENDER_IGPU", raising=False)
    rs = _render_scene_functions()
    assert rs["integrated_amd"](name)
    assert rs["usable_gpus"]([_dev(name), _dev("CPU", "CPU")], "HIP") == []
    assert not _probe_usable()(_dev(name), "HIP")


@pytest.mark.parametrize("name", DISCRETE)
def test_discrete_kept(name, monkeypatch):
    monkeypatch.delenv("INGETRAZO_BLENDER_IGPU", raising=False)
    rs = _render_scene_functions()
    assert not rs["integrated_amd"](name)
    d = _dev(name)
    assert rs["usable_gpus"]([d], "HIP") == [d]
    assert _probe_usable()(d, "HIP")


def test_discrete_chosen_beside_integrated(monkeypatch):
    """A laptop with both: only the RX card renders."""
    monkeypatch.delenv("INGETRAZO_BLENDER_IGPU", raising=False)
    rs = _render_scene_functions()
    igpu, rx = _dev("AMD Radeon 780M Graphics"), _dev("AMD Radeon RX 7600S")
    assert rs["usable_gpus"]([igpu, rx], "HIP") == [rx]


def test_opt_in_and_other_backends(monkeypatch):
    rs, usable = _render_scene_functions(), _probe_usable()
    igpu = _dev("AMD Radeon 780M Graphics")
    monkeypatch.setenv("INGETRAZO_BLENDER_IGPU", "1")
    assert rs["usable_gpus"]([igpu], "HIP") == [igpu]
    assert usable(igpu, "HIP")
    monkeypatch.delenv("INGETRAZO_BLENDER_IGPU")
    # the name test is only for HIP: Metal on a Mac with "Radeon Pro" etc. is untouched
    mac = _dev("AMD Radeon Graphics", "METAL")
    assert rs["usable_gpus"]([mac], "METAL") == [mac]
    assert usable(mac, "METAL")
