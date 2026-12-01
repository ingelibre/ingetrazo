# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The door to the Rust engine's topological kernels (0.6.4).

The kernels are "plan" kernels: Rust does the arithmetic on flat arrays and
returns a plan (indices, coordinates); Python keeps the order of the steps
and applies the plan to the Vertex/Edge/Face objects that already exist, so
their identity — and every extension holding one — is untouched. A kernel
may abstain by returning ``None``; the Python twin then runs as it always
did. The pattern at a call site (the twin keeps the ``_py`` name)::

    def _build_graph(segments_2d):
        plan = topo_native.call("arrange", "arrange_build_graph", flat)
        if plan is None:
            return _build_graph_py(segments_2d)
        return _graph_of(plan)

Families: one Rust file each (``rust/ingetrazo_core/src/<family>.rs``, its
functions named ``<family>_*`` and added in its own ``register``).

A kernel is on only when all of this holds, read on every call:

* the Rust engine is on (``core._native.native``, fixed for the session);
* the module carries the helpers this file knows (``TOPO_API``);
* the start-up probes pass: Rust's ports of ``math.hypot``, ``math.atan2``,
  ``sum()`` and ``round()`` give this Python's bits on hard values and the
  tolerances are ``core.arrangement``'s. One failure turns every
  topological kernel off for the session — all Python — and the log says
  which;
* ``INGETRAZO_TOPO`` does not turn its family off: ``0`` turns all off,
  ``arrange,cycles`` leaves only those on, ``-outline`` turns that one off
  (for bisecting a divergence; unset = all on). ``mirror`` is short for
  ``meshmirror``, the mesh's mirror (:mod:`core.mesh_mirror`).

``INGETRAZO_TOPO_STRICT=1`` lets a kernel's exception through instead of
falling back to Python (tests and the fuzzer set it).
"""
from __future__ import annotations

import logging
import math
import os

log = logging.getLogger(__name__)

#: The kernel families, one Rust file each.
FAMILIES = ("arrange", "outline", "cycles", "facesplit", "orient",
            "meshmirror")
#: Short names a user may write in ``INGETRAZO_TOPO``.
_ALIASES = {"mirror": "meshmirror"}
#: The ``TOPO_API`` of the module this file was written against.
API = 1

#: (module, reason-or-None) of the last module probed.
_probed = None
#: {(family, name): [plans, abstentions, errors]} — what ``call`` saw.
stats: dict = {}
_logged_errors: set = set()


def hard_values():
    """The inputs of the start-up probes: ``(pairs (N,2), sums [(n,)…],
    rounds (M,))`` float64 — fixed, and hard for a naive port."""
    import numpy as np
    rng = np.random.default_rng(20261127)
    scales = np.array([1e-320, 1e-300, 1e-160, 1e-30, 1e-9, 1e-4, 1.0, 3.0,
                       1e4, 1e9, 1e30, 1e160, 1e300])
    wide = rng.normal(size=(1500, 2)) * rng.choice(scales, size=(1500, 2))
    near = rng.normal(size=(500, 1)) * (1.0 + rng.normal(size=(500, 2)) * 1e-9)
    ints = rng.integers(-2000, 2000, size=(500, 2)).astype(np.float64)
    grid = (rng.integers(-40, 40, size=(500, 2)) * 0.5
            + rng.choice([0.0, 1e-4, -1e-4, 1e-7, 5e-8], size=(500, 2)))
    special = [0.0, -0.0, 1.0, -1.0, 5e-324, -5e-324, 2.2250738585072014e-308,
               1.7976931348623157e308, -1.7976931348623157e308, 1e-170, 3.0,
               4.0, math.inf, -math.inf, math.nan, 0.1, 1e154, 1.5e154]
    corner = np.array([(a, b) for a in special for b in special])
    pairs = np.ascontiguousarray(
        np.concatenate([wide, near, ints, grid, corner]), dtype=np.float64)

    sums = []
    for n in (1, 2, 3, 7, 40, 400):
        for _ in range(12):
            v = rng.normal(size=n) * rng.choice(
                [1e-12, 1e-4, 1.0, 1e8, 1e16], size=n)
            sums.append(v)
            sums.append(np.concatenate([v, -v[::-1] * (1 + 1e-16), [1e-3]]))
    sums += [np.array(v, dtype=np.float64) for v in (
        [], [-0.0], [-0.0, -0.0], [1e100, 1.0, -1e100], [1.0, 1e100, 1.0,
                                                           -1e100],
        [1e308, 1e308, -1e308], [0.1] * 10, [math.inf, 1.0],
        [1e308, 1e308, -math.inf])]

    halves = np.arange(-50, 50, dtype=np.float64) + 0.5
    rounds = np.concatenate([
        halves, halves / 1e-4 * 1e-4, rng.normal(size=300) * 1e4,
        (rng.integers(-10**6, 10**6, size=300) + 0.5) * 1.0,
        rng.normal(size=200) / 1e-4,
        [0.49999999999999994, -0.49999999999999994, 2.0**52 + 1, 2.0**53,
         -2.0**62, 9.2e18, -9.2e18, 0.0, -0.0]])
    return pairs, sums, np.ascontiguousarray(rounds, dtype=np.float64)


def _probe(mod):
    """Why this module's topological kernels cannot be trusted with this
    Python, or ``None`` when they can."""
    if getattr(mod, "TOPO_API", None) != API:
        return "the module has no topological helpers (TOPO_API %r, need %r)" \
            % (getattr(mod, "TOPO_API", None), API)
    import numpy as np
    from core import arrangement
    if tuple(mod.TOPO_CONSTANTS) != (arrangement._TOL, arrangement._EPS,
                                     arrangement._ON_SEG):
        return "tolerances differ from core.arrangement's"
    pairs, sums, rounds = hard_values()
    rows = pairs.tolist()

    def same(got, want):
        return (np.asarray(got, dtype=np.float64).tobytes()
                == np.array(want, dtype=np.float64).tobytes())

    def nan_safe(fn, a, b):
        try:
            return fn(a, b)
        except (ValueError, OverflowError):     # never from these two
            return math.nan

    if not same(mod.topo_hypot(pairs), [math.hypot(x, y) for x, y in rows]):
        return "math.hypot differs"
    if not same(mod.topo_atan2(pairs),
                [nan_safe(math.atan2, y, x) for y, x in rows]):
        return "math.atan2 differs"
    for v in sums:
        if not same([mod.topo_sum(v)], [float(sum(v.tolist()))]):
            return "sum() of floats differs (Python before 3.12?)"
    if mod.topo_round(rounds) != [round(x) for x in rounds.tolist()]:
        return "round() differs"
    return None


def failure():
    """Why the topological kernels are off although the Rust engine is on
    (a start-up probe failed), or ``None``: on, or the engine itself is
    off."""
    global _probed
    from core import _native
    mod = _native.native
    if mod is None:
        return None
    if _probed is None or _probed[0] is not mod:
        try:
            reason = _probe(mod)
        except Exception as exc:  # noqa: BLE001 — then Python
            reason = "probe failed: %r" % (exc,)
        _probed = (mod, reason)
        if reason is not None:
            log.warning("Rust topological kernels off, the topology runs on "
                        "Python: %s", reason)
    return _probed[1]


def _family_on(family: str) -> bool:
    env = os.environ.get("INGETRAZO_TOPO")
    if not env:
        return True
    if env == "0":
        return False
    names = [n.strip() for n in env.split(",") if n.strip()]
    off = {_ALIASES.get(n[1:], n[1:]) for n in names if n.startswith("-")}
    only = {_ALIASES.get(n, n) for n in names if not n.startswith("-")}
    if family in off:
        return False
    return not only or family in only


def enabled(family: str) -> bool:
    """Whether the kernels of ``family`` may run now."""
    from core import _native
    return (_native.native is not None and failure() is None
            and _family_on(family))


def kernel(family: str, name: str):
    """The native function ``name`` of ``family`` when it may run, else
    ``None`` — the caller then runs its Python twin. Never cache the answer:
    it is asked for on every call."""
    from core import _native
    mod = _native.native
    if mod is None or failure() is not None or not _family_on(family):
        return None
    return getattr(mod, name, None)


def call(family: str, name: str, *args):
    """Run kernel ``name`` and return its plan, or ``None`` when the caller
    must run the Python twin: the kernel is off, it abstained (returned
    ``None``), or it raised — a plan kernel has changed nothing by then, so
    Python can still do the whole job; the error is logged once per kernel.
    Counted in :data:`stats`."""
    fn = kernel(family, name)
    if fn is None:
        return None
    row = stats.get((family, name))
    if row is None:
        row = stats[(family, name)] = [0, 0, 0]
    try:
        plan = fn(*args)
    except (KeyboardInterrupt, SystemExit, MemoryError):
        raise
    except BaseException as exc:  # noqa: BLE001 — a Rust panic is one
        row[2] += 1
        if os.environ.get("INGETRAZO_TOPO_STRICT") == "1":
            raise
        if name not in _logged_errors:
            _logged_errors.add(name)
            log.exception("Rust kernel %s failed, using Python: %s", name,
                          exc)
        return None
    row[0 if plan is not None else 1] += 1
    return plan
