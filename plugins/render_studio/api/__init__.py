# SPDX-License-Identifier: GPL-3.0-or-later
"""Render Studio's public API for other extensions (version 1.0). Documented in ``docs/API.md``.

Everything in ``__all__`` is public and follows semver (:data:`API_VERSION`); nothing outside this package is. Importing it needs
no Qt and no IngeTrazo. A consumer finds it with :func:`find` / :func:`load`, which work whatever name IngeTrazo gave the
extension (``ingetrazo_plugin_render_studio``) and return None when Render Studio is not there.
"""
from __future__ import annotations

import importlib
import sys

from . import host, settings
from ..host_api import HOST_API_VERSION

#: (major, minor). A change that only adds moves the minor; one that breaks what a consumer uses moves the major.
API_VERSION = (1, 0)

#: Names under which the Render Studio package may be loaded: IngeTrazo imports extensions as ``ingetrazo_plugin_<stem>``.
PACKAGE_NAMES = ("ingetrazo_plugin_render_studio", "render_studio")

__all__ = ["API_VERSION", "PACKAGE_NAMES", "capabilities", "find", "load", "host", "settings"]


def _package():
    return sys.modules.get(__name__.rsplit(".", 1)[0])


def capabilities() -> dict:
    """What this Render Studio offers (a consumer asks this instead of comparing version numbers):
    ``api`` (major, minor); ``host_api`` (the preview window's host mode version); ``settings_format``; ``version`` (the
    extension's own, text); ``panorama`` (360° and flat jobs); ``scene_settings``/``document_settings`` (read and write)."""
    pkg = _package()
    return {"api": API_VERSION, "host_api": HOST_API_VERSION, "settings_format": settings.FORMAT,
            "version": str(getattr(pkg, "__version__", "")), "panorama": True,
            "scene_settings": True, "document_settings": True}


def find():
    """The loaded Render Studio package (any name in :data:`PACKAGE_NAMES`), or None. It checks the modules already loaded first;
    only then does it try to import the bare name (a copy on ``sys.path``)."""
    for name in PACKAGE_NAMES:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    try:
        return importlib.import_module("render_studio")
    except Exception:  # noqa: BLE001 - not installed
        return None


def load():
    """The ``api`` package of the Render Studio that :func:`find` finds, or None when it is not there or too old to have one.
    Typical use: ``api = load(); if api and api.API_VERSION >= (1, 0): …``"""
    pkg = find()
    if pkg is None:
        return None
    try:
        return importlib.import_module(pkg.__name__ + ".api")
    except Exception:  # noqa: BLE001 - a version before the API
        return None
