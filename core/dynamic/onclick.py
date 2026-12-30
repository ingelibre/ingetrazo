# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What a dynamic component does when it is clicked: its onClick attribute.

``ANIMATE("Door!RotZ", 0, 90)`` takes the attribute to the next of its
values, in a second, each time; ``ANIMATESLOW``, ``ANIMATEFAST`` and
``ANIMATECUSTOM(attribute, seconds, ease in, ease out, values…)`` differ in
the time; ``SET`` goes there at once; ``GOTOSCENE("name" or number)`` shows
a scene; ``REDRAW()`` evaluates the formulas again. Several are separated
with «;» and happen together, in one undo step.

Read with the formulas' own parser (:mod:`.formula`): nothing here runs
code from the file."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import apply as A
from . import formula as F
from .evaluate import EvalError, _num
from .model import ANGLES, INCH, Part
from .redraw import _LiveEvaluator, decompose, live_value

ANIMATIONS = {"ANIMATE": 1.0, "ANIMATESLOW": 2.0, "ANIMATEFAST": 0.5,
              "ANIMATECUSTOM": None}
#: The longest an animation may take, whatever the file says.
LONGEST = 20.0
#: Which value each action stands at, kept with the component.
STATE = "_onclick_state{}"


def split_actions(text: str) -> list:
    """``text`` cut at its «;», not at those inside quotes or brackets."""
    out, start, quote, depth = [], 0, False, 0
    for i, ch in enumerate(text):
        if ch == '"':
            quote = not quote
        elif quote:
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == ";" and depth <= 0:
            out.append(text[start:i])
            start = i + 1
    out.append(text[start:])
    return [t.strip().lstrip("=").strip() for t in out if t.strip(" =\t\r\n")]


def action_text(attrs: dict) -> str:
    for key in ("onclick", "_onclick_formula"):
        text = str(attrs.get(key) or "").strip()
        if "(" in text:
            return text
    return ""


def is_action(text: str) -> bool:
    """Whether a formula typed for onClick is the action itself."""
    name = str(text).strip().lstrip("=").partition("(")[0].strip().upper()
    return name in ANIMATIONS or name in ("SET", "GOTOSCENE", "REDRAW")


def has_action(group) -> bool:
    """Whether clicking ``group`` does something."""
    ext = getattr(group, "ext", None)
    if not ext or A.KEY not in ext:
        return False                        # asked of every piece: quick
    from .author import merged
    return bool(action_text(merged(group)))


@dataclass
class _Change:
    """One attribute going from a value to the next (stored units)."""
    part: Part
    attr: str
    before: object
    after: object
    seconds: float = 0.0
    ease: tuple = (0.5, 0.5)
    extra: dict = field(default_factory=dict)     # other angles, as they are

    def at(self, t: float):
        a, b = _num(self.before), _num(self.after)
        if t >= self.seconds or not (isinstance(a, float)
                                     and isinstance(b, float)):
            return self.after
        return a + (b - a) * eased(t / self.seconds, *self.ease)


def eased(s: float, ease_in: float, ease_out: float) -> float:
    """0–1 → 0–1, speeding up for the first ``ease_in`` of the time and
    slowing down for the last ``ease_out``."""
    s = min(max(s, 0.0), 1.0)
    i, o = min(max(ease_in, 0.0), 1.0), min(max(ease_out, 0.0), 1.0)
    if i + o > 1.0:
        i, o = i / (i + o), o / (i + o)
    top = 1.0 / (1.0 - (i + o) / 2.0)             # speed in the middle
    if s < i:
        return top * s * s / (2.0 * i)
    if s <= 1.0 - o or o <= 0.0:
        return top * (s - i / 2.0)
    r = 1.0 - s
    return 1.0 - top * r * r / (2.0 * o)


def _angles(part: Part) -> tuple:
    """(rotx, roty, rotz) of how the part stands now, in degrees."""
    rot = [list(r) for r in decompose(part.xform)[0]]
    det = (rot[0][0] * (rot[1][1] * rot[2][2] - rot[1][2] * rot[2][1])
           - rot[0][1] * (rot[1][0] * rot[2][2] - rot[1][2] * rot[2][0])
           + rot[0][2] * (rot[1][0] * rot[2][1] - rot[1][1] * rot[2][0]))
    if det < 0:
        for r in rot:
            r[2] = -r[2]
    y = math.asin(min(max(-rot[2][0], -1.0), 1.0))
    if abs(rot[2][0]) > 1.0 - 1e-9:
        x, z = 0.0, math.atan2(-rot[0][1], rot[1][1])
    else:
        x = math.atan2(rot[2][1], rot[2][2])
        z = math.atan2(rot[1][0], rot[0][0])
    return tuple(math.degrees(v) + 0.0 for v in (x, y, z))


def _same(a, b) -> bool:
    x, y = _num(a), _num(b)
    if isinstance(x, float) and isinstance(y, float):
        return abs(x - y) <= 1e-4 * max(1.0, abs(x), abs(y))
    return str(a).strip().lower() == str(b).strip().lower()


class Click:
    """One click on the dynamic component at the end of ``path`` (see
    :mod:`core.interact`): what changes, over how long, and the undo step.

    ``problems`` says what could not be done; ``scenes`` the scenes to go
    to. The whole dynamic component it belongs to is drawn again, so what
    depends on the attribute follows it."""

    def __init__(self, scene, path) -> None:
        self.scene = scene
        self.path = list(path)
        self.piece = path[-1]
        first = next(i for i, g in enumerate(path) if A.is_dynamic_root(g))
        self.containers = list(path[:first])
        self.root = path[first]
        self.changes: list = []
        self.scenes: list = []
        self.problems: list = []
        self.states: dict = {}
        self._read()

    # ---- reading ---------------------------------------------------------
    def _read(self) -> None:
        top, _frame = A.part_in_context(self.scene, self.root)
        me = next(p for p in top.walk() if p.handle is self.piece)
        self.ev = _LiveEvaluator(top)
        for n, text in enumerate(split_actions(action_text(me.attrs))):
            try:
                self._action(me, n, text)
            except (F.FormulaError, EvalError, ValueError, KeyError) as exc:
                self.problems.append(f"{text}: {exc}")

    def _value(self, me, node):
        return F._Interpreter(self.ev._lookup(me), F.DEFAULT_BUDGET).ev(node)

    def _action(self, me, n, text) -> None:
        tree = F.parse(text)._tree
        if tree[0] != "call":
            raise ValueError("not an action")
        name, args = tree[1].upper(), tree[2]
        if name == "REDRAW":
            self.changes.append(None)
            return
        if name == "GOTOSCENE":
            self.scenes.append(self._value(me, args[0]) if args else "")
            return
        if name != "SET" and name not in ANIMATIONS:
            raise ValueError("unknown action")
        if not args:
            raise ValueError("no attribute")
        ref = args[0]
        if ref[0] == "ref":                       # written without quotes
            owner, attr = ref[1], ref[2]
        else:
            owner, _bang, attr = str(self._value(me, ref)).rpartition("!")
        attr = attr.strip().lower()
        part = self.ev.resolve(me, owner.strip() or "self")
        if part is None or part not in set(self.ev.root.walk()):
            raise ValueError(f"no part named {owner!r}")
        if not attr or attr.startswith("_"):
            raise ValueError("no attribute")
        seconds, ease, rest = ANIMATIONS.get(name, 0.0), (0.5, 0.5), args[1:]
        if name == "ANIMATECUSTOM":
            custom = [_num(self._value(me, a)) for a in rest[:3]]
            if len(custom) < 3 or not all(isinstance(v, float) for v in custom):
                raise ValueError("time and easing missing")
            seconds, rest = min(max(custom[0], 0.0), LONGEST), rest[3:]
            # Given as 0–1, or as a percentage.
            ease = tuple(v / 100.0 if v > 1.0 else v for v in custom[1:])
        if not rest:
            raise ValueError("no values")
        values = [self._native(me, part, attr, self._value(me, a))
                  for a in rest]
        now = self._now(part, attr)
        i = self._next(me, n, values, now)
        self.states[STATE.format(n)] = float(i)
        extra = {}
        if attr in ANGLES and part.xform is not None:
            # A part is turned by its three angles together: the ones it does
            # not carry are written as they stand, or it would lose them.
            for a, v in zip(ANGLES, _angles(part)):
                if a != attr and part.stored(a) is None:
                    extra[a] = v
        self.changes.append(_Change(part, attr, now, values[i], seconds,
                                    ease, extra))

    def _native(self, me, part, attr, v):
        if part.units(attr) == "LENGTH":
            x = _num(v)
            if isinstance(x, float):
                return x * INCH[me.length_unit()]
        return v

    def _now(self, part, attr):
        if attr in ANGLES and part.xform is not None \
                and part.stored(attr) is None:
            return _angles(part)[ANGLES.index(attr)]
        live = live_value(part, attr)
        return live if live is not None else self.ev.value(part, attr)

    def _next(self, me, n, values, now) -> int:
        """The value after the one it stands at. Where two are alike
        (0, 90, 0, -90) the one kept from the last click tells them apart."""
        kept = _num(me.stored(STATE.format(n)))
        if isinstance(kept, float) and 0 <= int(kept) < len(values) \
                and _same(values[int(kept)], now):
            return (int(kept) + 1) % len(values)
        for i, v in enumerate(values):
            if _same(v, now):
                return (i + 1) % len(values)
        return 0

    # ---- acting ------------------------------------------------------------
    @property
    def seconds(self) -> float:
        return max((c.seconds for c in self.changes if c is not None),
                   default=0.0)

    def edits(self, t: float | None = None) -> dict:
        """The authoring changes ``t`` seconds in (None: at the end)."""
        out: dict = {}
        for c in self.changes:
            if c is not None:
                out.setdefault(id(c.part.handle), {}).update(
                    {**c.extra, c.attr: c.after if t is None else c.at(t)})
        if t is None and self.states:
            out.setdefault(id(self.piece), {}).update(self.states)
        return out

    def tree(self, t: float | None = None):
        """The component as it is ``t`` seconds in; not in the document."""
        return A.redraw_group(self.root, None, self.scene, self.edits(t))[0]

    def command(self):
        """The undo step that leaves it at the end; None: nothing to do."""
        from core.history import CompoundCommand
        from core.interact import OwnPiecesCommand
        from .document import SwapGroupCommand
        if not self.changes:
            return None
        swap = SwapGroupCommand(self.root, lambda _scene: self.tree())
        return CompoundCommand([OwnPiecesCommand(self.containers), swap])
