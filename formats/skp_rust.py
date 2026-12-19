# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The .skp reader of the Rust engine: OpenSKP's Rust port, compiled into
``ingetrazo_core`` (``rust/ingetrazo_core/src/skpread.rs``).

It reads the file with the Python lock released and hands back the same
model the Python OpenSKP builds — instances of ``openskp.model``'s own
classes — so :mod:`formats.skp_openskp` adapts it with the code it already
runs. It only replaces the parse: everything after it is shared.

On by default only where :data:`DEFAULT` says so; ``INGETRAZO_SKP_RUST=1`` /
``=0`` overrides it, for tests and benches. It is off whenever the Rust
engine is (``INGETRAZO_RUST=0`` or the preference): then nothing native
runs. :func:`parse_model` answers ``None`` instead of raising — on a file
the Rust reader cannot read, or that it reads only in part, the Python
reader (with IngeTrazo's own fixes, :mod:`formats.openskp_compat`) reads it
as before."""
from __future__ import annotations

import logging
import mmap
import os
import re

log = logging.getLogger(__name__)

#: Whether the Rust reader is used when nothing asks otherwise ("1"/"0").
#: On since 0.6.5: over 1 164 files (users' projects and the format corpus,
#: every version) the imported model is the same as with the Python reader,
#: and both read each definition exactly as the original program does.
DEFAULT = "1"


def wanted() -> bool:
    """Whether the Rust reader is asked for (environment first)."""
    return os.environ.get("INGETRAZO_SKP_RUST", DEFAULT) != "0"


def reader():
    """The compiled ``skp_read`` when the engine is on and has it, else None."""
    if not wanted():
        return None
    from core import _native
    mod = _native.native
    return getattr(mod, "skp_read", None) if mod is not None else None


def _as_python_reader(model, info) -> None:
    """Where the two ports still part ways, the Python reader's form.

    * A classic file's dimensions: the Python reader also lists the root's
      (those with both ends) as the model's own, world-space ones.
    * ``Instance.properties``: the Python reader writes a float as Python
      does («71.0»), the Rust one in the shortest form («71»)."""
    import copy
    root = model.root
    if info.get("legacy") and not model.dimensions:
        model.dimensions = [copy.copy(dm) for dm in root.dimensions
                            if dm.a and dm.b]
    try:
        from openskp.legacy import _stringify_attr_value as text
    except ImportError:          # pragma: no cover — a reader without it
        return
    defs = list(model.definitions.values()) + [root]
    for d in defs:
        for ins in d.instances:
            if not ins.properties:
                continue
            da = ins.attribute_dictionaries.get("dynamic_attributes")
            if da:
                ins.properties = {k: text(v) for k, v in da.items()}


#: The filler some classic files carry between two definitions, and the start
#: of the definition behind it. Over 446 classic files it was in the 10 that
#: have it and in 5 that do not, which the Python reader then reads too.
_FILLER = re.compile(
    rb"\x46\x00\x00\x00.[\x80-\xbf](?:.[\x80-\xbf]|\x00\x00)\x00\x00", re.S)


def _has_definition_filler(path) -> bool:
    try:
        with open(path, "rb") as f, \
                mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _FILLER.search(data) is not None
    except (OSError, ValueError):
        return False


def parse_model(openskp_compat, path):
    """The model of ``path`` read by the Rust port, ready for ``_adapt``
    (the same state :func:`formats.skp_openskp._parse_raw` leaves the Python
    parse in), or ``None`` to let the Python reader read it. A model that
    left part of a classic file's root unread comes back marked
    ``_ingetrazo_partial``: the Python reader reads the file, and the
    partial model is used only if that fails."""
    read = reader()
    if read is None:
        return None
    import gc
    import openskp.model as model_module
    enabled = gc.isenabled()
    gc.disable()          # millions of objects, none of them garbage
    try:
        model, info = read(str(path), model_module)
    except Exception:  # noqa: BLE001 — any failure → the Python reader
        log.warning("Rust .skp reader could not read %s; using the Python "
                    "reader", path, exc_info=True)
        return None
    finally:
        if enabled:
            gc.enable()
    if getattr(model, "unread_root_entities", 0):
        # The Rust port stopped before the end of a classic file's root: the
        # Python reader carries IngeTrazo's fixes for such records, so it
        # reads the file — this partial model only stands in when it fails.
        log.info("Rust .skp reader left %d root entities of %s unread; "
                 "using the Python reader", model.unread_root_entities, path)
        model._ingetrazo_partial = True
    elif info.get("legacy") and _has_definition_filler(path):
        # Its list of definitions was cut short, and most of the root with
        # it, without a word: only the Python reader steps over the filler
        # (openskp_compat's _fix_definition_filler).
        log.info("%s has filler between its definitions; using the Python "
                 "reader", path)
        model._ingetrazo_partial = True
    _as_python_reader(model, info)
    model._ingetrazo_source = str(path)
    model._ingetrazo_reader = "rust"
    # The tables openskp_compat keeps from a Python parse, from this one.
    tables = openskp_compat._parse_tables
    tables.layers = dict(info.get("layers") or {})
    tables.vff = None
    tables.vff_bytes = info.get("layer_manager")
    openskp_compat.resolve_layer_folders(model)   # VFF tag hierarchy
    fix = getattr(openskp_compat, "fix_texture_choice_in", None)
    if fix is not None:
        try:
            fix(model, path)   # the swatch or a PBR map for the picture
        except Exception:  # noqa: BLE001 — keep the pictures it read
            log.warning("could not check the pictures of %s", path,
                        exc_info=True)
    log.debug("Rust .skp reader: %s parsed in %.2f s, converted in %.2f s",
              path, info.get("parse_s", 0.0), info.get("convert_s", 0.0))
    return model
