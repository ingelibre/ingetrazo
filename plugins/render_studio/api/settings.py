# SPDX-License-Identifier: GPL-3.0-or-later
"""Render Studio's settings of a drawing and of a scene: read, clean, write, compare. Pure Python (no Qt).

A façade over ``settings_store`` (the format, version 1, is documented there). Everything that reads returns a **cleaned copy**
(unknown looks and engines fall back, numbers are clamped, keys a newer Render Studio adds are ignored), never the stored dict.

* The **drawing's** settings: ``scene.plugin_data["render_studio"]["settings"]`` (what the panel shows).
* A **scene's** (a saved view's): ``view.extras["render_studio"]`` (what ``core.scene_extras`` keeps). A scene that has none of its
  own uses the drawing's: :func:`of_scene`.
"""
from __future__ import annotations

import copy
import json

from .. import settings_store

__all__ = ["KEY", "FORMAT", "clean", "document", "scene_own", "of_scene", "digest", "digest_of_scene", "put_scene", "put_document"]

KEY = "render_studio"
#: The version of the settings format this Render Studio writes (``settings["version"]``).
FORMAT = settings_store.VERSION


def clean(raw) -> dict | None:
    """A trusted copy of ``raw`` (any settings dict), or None when it holds nothing usable."""
    return settings_store.clean(raw)


def _raw_document(scene):
    block = (getattr(scene, "plugin_data", None) or {}).get(KEY)
    raw = block.get("settings") if isinstance(block, dict) else None
    return raw if isinstance(raw, dict) and raw else None


def _raw_scene(view):
    own = (getattr(view, "extras", None) or {}).get(KEY)
    return own if isinstance(own, dict) and own else None


def document(scene) -> dict | None:
    """The cleaned settings the drawing keeps, or None."""
    return clean(_raw_document(scene))


def scene_own(view) -> dict | None:
    """The cleaned settings a scene keeps of its own (None when it has none: it does not fall back to the drawing's)."""
    return clean(_raw_scene(view))


def of_scene(view, scene=None) -> dict | None:
    """The cleaned settings of a scene; if it has none of its own, the drawing's (``scene``) when given. None when there are none."""
    raw = _raw_scene(view)
    if raw is None and scene is not None:
        raw = _raw_document(scene)
    return clean(raw)


def digest(settings) -> str:
    """Text that is the same for the same settings whatever the order of their keys, and changes when they change (a cache key).
    ``settings``: a cleaned dict or a raw one (it is cleaned first); None/empty gives ``"{}"``."""
    return json.dumps(clean(settings) or {}, sort_keys=True, default=str)


def digest_of_scene(view, scene=None) -> str:
    """:func:`digest` of what :func:`of_scene` reads."""
    return digest(of_scene(view, scene))


def put_scene(view, settings) -> dict | None:
    """Keep ``settings`` (cleaned) in a scene's ``extras``. It does not make an undo step: do it inside the caller's own command.
    Returns what was kept, or None (nothing usable: the scene's own settings are removed)."""
    cleaned = clean(settings)
    extras = getattr(view, "extras", None)
    if extras is None:
        extras = {}
        view.extras = extras
    if cleaned is None:
        extras.pop(KEY, None)
        return None
    extras[KEY] = copy.deepcopy(cleaned)
    return cleaned


def put_document(app, settings) -> dict | None:
    """Keep ``settings`` (cleaned) as the drawing's, as ONE undo step and without counting as a change of the model; the drawing's
    other Render Studio data (materials, lights) is kept. ``app``: the extension handle (``set_document_data``). Needs IngeTrazo
    (it imports Render Studio's command lazily)."""
    cleaned = clean(settings)
    if cleaned is None:
        return None
    block = app.document_data({}) or {}
    block = dict(block) if isinstance(block, dict) else {}
    block["settings"] = copy.deepcopy(cleaned)
    from .. import studio_data
    studio_data.write(app, block)
    return cleaned
