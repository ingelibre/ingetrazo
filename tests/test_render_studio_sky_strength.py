"""Render Studio reads how bright the camera sees the sky.

IngeTrazo's day sky links the Background's Strength, so the socket's own value
(1.0) says nothing: read as it is, the clouds came out dark and the ground's
horizon too bright."""
import ast
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "plugins" / "render_studio" / "blender" / "studio_scene.py"


def _seen_strength(core):
    """The function alone: the script itself needs Blender to be imported."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_seen_strength")
    ns = {"core": core}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SCRIPT), "exec"), ns)
    return ns["_seen_strength"]


def _background(value, linked):
    return SimpleNamespace(inputs={"Strength": SimpleNamespace(default_value=value, is_linked=linked)})


def test_a_linked_sky_is_read_from_the_render_script():
    assert _seen_strength({"SKY_SEEN": 0.12})(_background(1.0, True)) == 0.12


def test_a_plain_world_keeps_its_own_strength():
    assert _seen_strength({"SKY_SEEN": 0.12})(_background(1.0, False)) == 1.0
