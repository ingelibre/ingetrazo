# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What extensions offer to an AI agent: a guide and named actions.

The MCP server's own list of tools is fixed: it is a separate process, it
can start before IngeTrazo, and one server serves several windows. So an
extension does not add MCP tools. It registers actions here, through
``ExtensionApp.add_ai_action`` and ``ExtensionApp.set_ai_guide``, and the
agent reaches them with two tools of the bridge, ``list_extension_actions``
and ``run_extension_action``.

No Qt here: the registry, and the check of a call's arguments against the
small part of JSON Schema that :data:`KEYWORDS` names.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

#: What running an action changes, which decides how it is run:
#: ``nothing`` (only reads, or moves the view), ``document`` (ONE undo
#: step, rolled back whole on error), ``outside`` (files, renders, a job
#: that goes on: no undo step is made for it, undo does not take it back).
CHANGES = ("nothing", "document", "outside")
#: A guide is read whole by the model: a page, not a manual.
MAX_GUIDE = 6000
#: The JSON Schema keywords checked. Another one is refused when the action
#: is registered, instead of being ignored when it is called.
KEYWORDS = frozenset({"type", "properties", "required", "items", "enum",
                      "minimum", "maximum", "minItems", "maxItems",
                      "description", "default"})

_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def _finite(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: _finite(v) and float(v).is_integer(),
    "number": _finite,
    "null": lambda v: v is None,
}


def check_schema(schema, where: str = "params") -> None:
    """Raise ``ValueError`` unless ``schema`` keeps to :data:`KEYWORDS`."""
    if not isinstance(schema, dict):
        raise ValueError(f"{where}: a schema is a dict")
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise ValueError(f"{where}: unsupported schema keywords: "
                         + ", ".join(sorted(unknown)))
    for kind in _kinds(schema):
        if kind not in _TYPES:
            raise ValueError(f"{where}: unknown type {kind!r}")
    props = schema.get("properties", {})
    for name, sub in props.items():
        check_schema(sub, f"{where}.{name}")
    lost = set(schema.get("required", ())) - set(props)
    if lost:
        raise ValueError(f"{where}: required but not described: "
                         + ", ".join(sorted(lost)))
    if "items" in schema:
        check_schema(schema["items"], f"{where}[]")


def _kinds(schema) -> list:
    kinds = schema.get("type", [])
    return [kinds] if isinstance(kinds, str) else list(kinds)


def check_value(value, schema: dict, where: str = "arguments") -> None:
    """Raise ``ValueError``, naming the place, unless ``value`` fits."""
    kinds = _kinds(schema)
    if kinds and not any(_TYPES[k](value) for k in kinds):
        raise ValueError(f"{where} must be {' or '.join(kinds)}, "
                         f"not {value!r:.60}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{where} must be one of "
                         + ", ".join(repr(v) for v in schema["enum"]))
    if _finite(value):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{where} must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{where} must be at most {schema['maximum']}")
    if isinstance(value, dict) and "properties" in schema:
        props = schema["properties"]
        for name in schema.get("required", ()):
            if name not in value:
                raise ValueError(f"{where}: {name!r} is missing")
        for name, item in value.items():
            if name not in props:
                raise ValueError(
                    f"{where}: unknown {name!r}; it takes "
                    + (", ".join(props) or "nothing"))
            check_value(item, props[name], f"{where}.{name}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise ValueError(f"{where} needs at least "
                             f"{schema['minItems']} items")
        if len(value) > schema.get("maxItems", len(value)):
            raise ValueError(f"{where} takes at most "
                             f"{schema['maxItems']} items")
        for i, item in enumerate(value):
            check_value(item, schema.get("items", {}), f"{where}[{i}]")


@dataclass
class Action:
    """One thing an extension can do for an agent."""
    name: str
    fn: object
    description: str
    params: dict
    changes: str = "document"
    #: ``None``; or a text that says what would be lost; or
    #: ``fn(**arguments)`` returning that text, or ``None`` for "go on".
    confirm: object = None

    def question(self, arguments: dict) -> str | None:
        """What the user must be asked before this call, if anything."""
        ask = self.confirm
        said = ask(**arguments) if callable(ask) else ask
        return str(said) if said else None

    def describe(self) -> dict:
        return {"name": self.name, "description": self.description,
                "arguments": self.params, "changes": self.changes,
                "may_ask_to_confirm": self.confirm is not None}


@dataclass
class _Offer:
    title: str
    guide: str = ""
    actions: dict = field(default_factory=dict)


class AIActions:
    """The guides and actions of a window's extensions, by extension key."""

    def __init__(self) -> None:
        self._offers: dict[str, _Offer] = {}

    def _offer(self, key: str) -> _Offer:
        return self._offers.setdefault(key, _Offer(title=key))

    def set_guide(self, key: str, guide: str, title: str | None = None) -> None:
        guide = str(guide).strip()
        if len(guide) > MAX_GUIDE:
            raise ValueError(f"the guide has {len(guide)} characters; "
                             f"at most {MAX_GUIDE}")
        offer = self._offer(key)
        offer.guide = guide
        if title:
            offer.title = str(title)

    def add(self, key: str, action: Action) -> None:
        """Add ``action``, or replace the one of the same name."""
        if not _NAME.match(action.name):
            raise ValueError(f"not an action name: {action.name!r} (lower "
                             "case letters, digits and _)")
        if not callable(action.fn):
            raise TypeError("an action needs a function")
        if not str(action.description).strip():
            raise ValueError(f"{action.name}: say what it does")
        if action.changes not in CHANGES:
            raise ValueError(f"changes is one of {', '.join(CHANGES)}")
        if action.params.get("type") != "object":
            raise ValueError("params is a schema of type object")
        check_schema(action.params)
        json.dumps(action.params)               # it travels to the agent
        self._offer(key).actions[action.name] = action

    def names(self) -> dict:
        """``{extension: [action names]}``."""
        return {key: list(o.actions) for key, o in self._offers.items()
                if o.actions}

    def describe(self, extension: str | None = None) -> list:
        """Every extension's guide and actions, or those of one."""
        if extension is not None and extension not in self._offers:
            raise ValueError(self._unknown(extension))
        return [{"extension": key, "title": o.title, "guide": o.guide,
                 "actions": [a.describe() for a in o.actions.values()]}
                for key, o in self._offers.items()
                if extension is None or key == extension]

    def find(self, extension: str, action: str) -> Action:
        offer = self._offers.get(extension)
        if offer is None:
            raise ValueError(self._unknown(extension))
        found = offer.actions.get(action)
        if found is None:
            raise ValueError(f"{extension} has no action {action!r}; it has "
                             + (", ".join(offer.actions) or "none"))
        return found

    def _unknown(self, extension) -> str:
        return (f"no extension {extension!r} offers actions; these do: "
                + (", ".join(self._offers) or "none"))
