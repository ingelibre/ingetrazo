# SPDX-License-Identifier: GPL-3.0-or-later
"""What extensions offer an AI agent, through the real bridge: found,
checked, run as one undo step, rolled back, and confirmed first."""
from __future__ import annotations

import json

import pytest

from core.ai_actions import AIActions, Action, check_schema, check_value
from tests.test_bridge_tools import (_err, _mcp_call, _ok,  # noqa: F401
                                     env)
from views.extension_api import ExtensionApp

STEPS = {"type": "object", "required": ["steps"], "properties": {
    "steps": {"type": "integer", "minimum": 2}}}


@pytest.fixture
def stairs(env):  # noqa: F811
    win, vp, bridge = env
    app = ExtensionApp(win, "stairs")
    ran = []

    def add_stair(steps):
        # Two steps of its own history: one for the user all the same.
        app.set_document_data({"steps": steps})
        app.set_document_data({"steps": steps, "done": True})
        if steps == 13:
            raise ValueError("not thirteen")
        return {"steps": steps}

    app.set_ai_guide("Stairs between two levels.", title="Stairs")
    app.add_ai_action("add_stair", add_stair, "Add a stair.", params=STEPS)
    app.add_ai_action("read", lambda: app.document_data(), "Read it.",
                      changes="nothing")
    app.add_ai_action("wipe", lambda: ran.append("wipe"), "Wipe it.",
                      changes="outside", confirm="Every stair would go.")
    app.add_ai_action(
        "write", lambda name: ran.append(name), "Write a file.",
        params={"type": "object", "properties": {"name": {"type": "string"}}},
        changes="outside",
        confirm=lambda name: "It exists." if name == "old" else None)
    app.add_ai_action("odd", lambda: object(), "No JSON.")
    return app, vp, bridge, ran


def _run(bridge, action, arguments=None, **more):
    return _ok(bridge, "run_extension_action", {
        "extension": "stairs", "action": action,
        "arguments": arguments or {}, **more})


def test_the_agent_finds_the_guide_and_the_actions(stairs):
    _app, _vp, bridge, _ran = stairs
    offered = {e["extension"]: e for e in
               _ok(bridge, "list_extension_actions")["extensions"]}
    mine = offered["stairs"]
    assert mine["title"] == "Stairs" and "two levels" in mine["guide"]
    actions = {a["name"]: a for a in mine["actions"]}
    assert actions["add_stair"]["arguments"] == STEPS
    assert actions["add_stair"]["changes"] == "document"
    assert actions["wipe"]["may_ask_to_confirm"]
    one = _ok(bridge, "list_extension_actions", {"extension": "stairs"})
    assert [e["extension"] for e in one["extensions"]] == ["stairs"]
    info = _ok(bridge, "get_scene_info")
    assert "add_stair" in info["extension_actions"]["stairs"]
    assert "stairs" in _err(bridge, "list_extension_actions",
                            {"extension": "nope"})


def test_a_change_is_one_undo_step_however_many_it_made(stairs):
    app, vp, bridge, _ran = stairs
    before = len(vp.history.undo_stack)
    out = _run(bridge, "add_stair", {"steps": 4})
    assert out == {"done": True, "changed": True, "result": {"steps": 4}}
    assert len(vp.history.undo_stack) == before + 1
    assert _run(bridge, "read")["result"] == {"steps": 4, "done": True}
    assert len(vp.history.undo_stack) == before + 1      # reading adds none
    _ok(bridge, "undo")
    assert app.document_data() is None
    _ok(bridge, "redo")
    assert app.document_data() == {"steps": 4, "done": True}


def test_a_failure_leaves_the_document_as_it_was(stairs):
    app, vp, bridge, _ran = stairs
    before = len(vp.history.undo_stack)
    said = _err(bridge, "run_extension_action", {
        "extension": "stairs", "action": "add_stair",
        "arguments": {"steps": 13}})
    assert "not thirteen" in said and "unchanged" in said
    assert app.document_data() is None
    assert len(vp.history.undo_stack) == before
    assert "JSON" in _err(bridge, "run_extension_action",
                          {"extension": "stairs", "action": "odd"})


@pytest.mark.parametrize("arguments, said", [
    ({}, "missing"), ({"steps": "4"}, "integer"), ({"steps": 1}, "at least"),
    ({"steps": True}, "integer"), ({"steps": 4, "colour": 1}, "colour"),
    ([4], "object")])
def test_arguments_that_do_not_fit_never_reach_it(stairs, arguments, said):
    app, _vp, bridge, _ran = stairs
    assert said in _err(bridge, "run_extension_action", {
        "extension": "stairs", "action": "add_stair", "arguments": arguments})
    assert app.document_data() is None


def test_what_would_be_lost_is_asked_first(stairs):
    _app, _vp, bridge, ran = stairs
    out = _run(bridge, "wipe")
    assert out == {"done": False,
                   "needs_confirmation": "Every stair would go."}
    _run(bridge, "write", {"name": "new"})          # nothing to ask
    assert not _run(bridge, "write", {"name": "old"})["done"]
    assert not _run(bridge, "write", {"name": "old"}, confirm="yes")["done"]
    assert ran == ["new"]
    assert _run(bridge, "wipe", confirm=True)["done"]
    assert ran == ["new", "wipe"]


def test_it_works_from_the_mcp_server_without_run_python(stairs):
    _app, _vp, bridge, _ran = stairs
    bridge.allow_python = False
    reply = _mcp_call(bridge, "run_extension_action", {
        "extension": "stairs", "action": "add_stair",
        "arguments": {"steps": 5}})
    assert not reply["isError"]
    assert json.loads(reply["content"][0]["text"])["result"] == {"steps": 5}


def test_a_bad_action_is_refused_when_it_is_registered():
    offer = AIActions()
    empty = {"type": "object", "properties": {}}

    def add(**changed):
        offer.add("x", Action(**{"name": "go", "fn": print, "params": empty,
                                 "description": "Goes.", **changed}))
    add()
    for wrong in ({"name": "Go on"}, {"description": " "},
                  {"changes": "all"}, {"params": {"type": "array"}}):
        with pytest.raises(ValueError):
            add(**wrong)
    with pytest.raises(TypeError):
        add(fn=None)
    with pytest.raises(ValueError, match="pattern"):
        check_schema({"type": "string", "pattern": "a"})
    with pytest.raises(ValueError, match="not described"):
        check_schema({"type": "object", "required": ["a"]})
    with pytest.raises(ValueError, match="characters"):
        offer.set_guide("x", "a" * 7000)


def test_values_are_checked_to_the_bottom():
    points = {"type": "array", "minItems": 1, "items": {
        "type": "object", "properties": {
            "x": {"type": "number"},
            "side": {"type": "string", "enum": ["n", "s"]}}}}
    check_value([{"x": 1, "side": "n"}], points)
    for wrong, where in (([], "at least"), ([{"x": "1"}], r"\[0\].x"),
                         ([{"x": float("nan")}], "number"),
                         ([{"side": "e"}], "one of")):
        with pytest.raises(ValueError, match=where):
            check_value(wrong, points)
