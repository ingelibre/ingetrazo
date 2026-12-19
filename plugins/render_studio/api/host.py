# SPDX-License-Identifier: GPL-3.0-or-later
"""Host mode of the preview window (host API version 1): another extension opens Render Studio's window as its own tool.

The contract itself is ``host_api.py`` (``HOST_API_VERSION``); this module re-exports its names and adds :func:`open_preview`,
which finds the panel, checks the version and degrades. Importing it needs no Qt; opening the window does.

    from ...api import host
    spec = host.HostSpec(id="my_ext", title="…", actions=[host.HostAction(id="save", label="Save", callback=cb, primary=True)])
    session = host.open_preview(app, spec)      # a HostSession, or None (see below)
"""
from __future__ import annotations

from ..host_api import (HOST_API_VERSION, REASONS, STANDARD_IDS, HostAction, HostContext, HostSession, HostSpec,  # noqa: F401
                        ask_save_changes)

__all__ = ["HOST_API_VERSION", "REASONS", "STANDARD_IDS", "HostAction", "HostContext", "HostSession", "HostSpec", "ask_save_changes",
           "DOCK", "panel_of", "host_api_version", "open_preview"]

#: The dock Render Studio's panel lives in (IngeTrazo names an extension's dock ``extension_<stem>``).
DOCK = "extension_render_studio"


def panel_of(app):
    """Render Studio's panel (building it if needed), or None when it is not there. Fragile by nature: it goes through the
    dock; when IngeTrazo has ``app.extension(name)`` this is the only line that changes."""
    try:
        dock = app.window.extension_panels().get(DOCK)
        maker = getattr(dock.widget(), "studio_panel", None) if dock is not None else None
        return maker() if callable(maker) else None
    except Exception:  # noqa: BLE001 - a missing or broken panel is "not there"
        return None


def host_api_version(app) -> int:
    """The host API version the installed Render Studio speaks (0: none, or no Render Studio)."""
    panel = panel_of(app)
    return int(getattr(panel, "host_api_version", 0) or 0) if panel is not None else 0


def open_preview(app, spec):
    """Open the window in host mode. ``spec``: a :class:`HostSpec` or a dict. Returns the :class:`HostSession`, or None when it
    could not be opened: no Render Studio, one without host mode (the caller then goes on with its own flow, or
    ``panel_of(app).open_preview()`` for the plain window), or no Blender."""
    panel = panel_of(app)
    if panel is None or int(getattr(panel, "host_api_version", 0) or 0) < 1 or not hasattr(panel, "open_preview"):
        return None
    return panel.open_preview(host=spec)
