# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Per-scene data kept by extensions.

A scene (:class:`core.saved_views.SavedView`) remembers the camera, layers,
style, section... An extension that has settings of its own — a renderer's
look, a drawing's annotations — can have them remembered per scene too:

    from core import scene_extras
    scene_extras.register("my_extension", capture, recall)

``capture(scene, camera)`` returns a JSON-able ``dict`` (or ``None`` for
"nothing to keep") and is asked whenever a scene is made or updated.
``recall(data, scene)`` gets that dict back when the scene is shown, or
``None`` when the scene was saved before the extension had anything for it
(leave the settings as they are). The dicts live in the scene under the
extension's key and travel in the .igz; a key whose extension is not
installed is kept untouched, so opening a drawing without the extension and
saving it loses nothing.

Hooks never stop IngeTrazo: an exception is logged and the scene goes on.
"""
from __future__ import annotations

import copy
import logging

_log = logging.getLogger(__name__)

_hooks: dict[str, tuple] = {}


def register(key: str, capture, recall) -> None:
    """Keep ``key``'s data in every scene. Registering again replaces the hooks."""
    _hooks[str(key)] = (capture, recall)


def unregister(key: str) -> None:
    _hooks.pop(str(key), None)


def capture(scene, camera) -> dict:
    """What every registered extension keeps for a scene made now."""
    out: dict = {}
    for key, (cap, _rec) in list(_hooks.items()):
        if cap is None:
            continue
        try:
            data = cap(scene, camera)
        except Exception:  # noqa: BLE001 - an extension never stops the scene
            _log.exception("scene data of %r not captured", key)
            continue
        if data:
            out[key] = copy.deepcopy(data)
    return out


def recall(view, scene) -> None:
    """Hand each extension the data this scene keeps for it."""
    extras = getattr(view, "extras", None) or {}
    for key, (_cap, rec) in list(_hooks.items()):
        if rec is None:
            continue
        try:
            data = extras.get(key)
            rec(copy.deepcopy(data) if data is not None else None, scene)
        except Exception:  # noqa: BLE001
            _log.exception("scene data of %r not recalled", key)
