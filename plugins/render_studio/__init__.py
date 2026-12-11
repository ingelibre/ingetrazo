# SPDX-License-Identifier: GPL-3.0-or-later
"""Render Studio: Enscape-like looks for IngeTrazo's Blender render.

Looks (clear day, partly cloudy, golden hour, overcast, white model,
interior, night) with clouds, the sun's colour, automatic exposure and a
photographic finish; then live adjustments of the image (exposure,
contrast, saturation, warmth, vignette) without rendering again.

It drives the same Blender IngeTrazo's Render tab found, with IngeTrazo's
own scene script plus ``blender/studio_scene.py`` for the look. Proxies
(light stand-ins whose full model is in an .igz of its own) are rendered as
their full models, placed by Blender as instances (proxies.py).
"""
from __future__ import annotations

__version__ = "0.30.5.1"

import logging
import os

_log = logging.getLogger(__name__)


class _Later:
    """Stands for the panel until it is built: the first thing that needs it builds it (``make``). The toolbar's switches,
    before that, only keep their setting: there is no preview to follow yet."""

    def __init__(self, app, make, built):
        self.__dict__.update(app=app, _make=make, _built=built)

    def _follow_toggled(self, key: str, on: bool) -> None:
        panel = self._built()
        if panel is not None:
            panel._follow_toggled(key, on)
        else:
            from PySide6.QtCore import QSettings
            QSettings().setValue("render_studio/" + key, bool(on))

    def __getattr__(self, name):
        return getattr(self._make(), name)


def setup(app):
    if getattr(app, "api_version", 0) < 2:
        raise RuntimeError("Requires IngeTrazo with Extension API 2")
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from .i18n import show_name_as, tr, translate_on_show
    # A program that includes Render Studio may show it by a name of its own (IngeTrazo: «Render»).
    show_name_as("Render Studio", getattr(app, "display_name", None), keep=("Render Studio Library",))
    from . import lights as L
    from . import light_view
    from .icons import panel_icon
    from .toolbar import Commands

    # The panel is built the first time it is needed (its tab shown, a menu, the toolbar, a document with lights), not at
    # start-up: it took most of a second, more than all the rest of IngeTrazo's window.
    host = QWidget()
    host.setObjectName("render_studio_host")
    box = QVBoxLayout(host)
    box.setContentsMargins(0, 0, 0, 0)
    state = {"panel": None, "failed": False}
    commands = None

    def built():
        return state["panel"]

    def make():
        if state["panel"] is None and not state["failed"]:
            try:
                from .panel import StudioPanel
                panel = StudioPanel(app, commands=commands)
                translate_on_show(panel)
            except Exception:
                state["failed"] = True
                _log.exception("could not build the panel")
                box.addWidget(QLabel("Render Studio: error (see the log)"))
                raise
            box.addWidget(panel)
            state["panel"] = panel
        if state["panel"] is None:
            raise RuntimeError("Render Studio's panel could not be built")
        return state["panel"]

    def build_now():
        if state["panel"] is None and not state["failed"]:
            make()
            viewport = getattr(app, "viewport", None)
            if viewport is not None:
                viewport.update()                  # the document's lights, drawn now that the panel can

    def make_soon():
        if state["panel"] is None and not state["failed"]:
            QTimer.singleShot(0, host, build_now)

    class _BuildOnShow(QObject):
        def eventFilter(self, _obj, event):
            if event.type() == QEvent.Show:
                make_soon()
            return False

    host._build_on_show = _BuildOnShow(host)
    host.installEventFilter(host._build_on_show)
    host.studio_panel = make                       # for whoever needs the panel itself (tests, the self-test)

    later = _Later(app, make, built)
    commands = Commands(later, parent=host)
    dock = app.add_panel(tr("Render Studio"), host, start_hidden=True,
                         **panel_icon(app, "render_studio"))
    app.add_menu_action(tr("Render Studio…"), lambda: app.show_panel(dock),
                        tip=tr("Photographic renders: looks, auto exposure, clouds, live adjustments."))
    app.add_menu_action(tr("Render Studio materials…"), lambda: make().open_materials(),
                        tip=tr("How each material renders: polish, metal, relief, glass, glow."))
    try:
        commands.build(app)                        # the toolbar: preview, the two syncs | materials, lights, Library
    except Exception:  # noqa: BLE001 - a toolbar must never stop the extension loading
        _log.exception("could not build the toolbar")
    if hasattr(app, "on_document_changed"):
        app.on_document_changed(lambda: built() is not None and built().document_changed())

    # The lights in the 3D view: drawn over the model, picked by the Select tool, Supr deletes. A document with lights
    # builds the panel (its lights tab draws them).
    app.add_menu_action(tr("Render Studio lights…"), lambda: make().open_lights(),
                        tip=tr("Point, spot, area and sun lights for the render, placed in the model."))

    def draw(viewport, painter):
        panel = built()
        if panel is None:
            if not state["failed"] and L.all_lights(viewport.scene):
                make_soon()
            return
        light_view.draw(panel.lights_tab, viewport, painter)

    def pick(viewport, px, py):
        panel = built()
        return None if panel is None else light_view.pick(panel.lights_tab, viewport, px, py)

    if hasattr(app, "add_overlay"):
        app.add_overlay(draw)
    if hasattr(app, "add_pickable"):
        app.add_pickable(pick=pick, on_select=lambda *a, **k: make().lights_tab.on_view_pick(*a, **k),
                         delete=lambda *a, **k: make().lights_tab.delete_key(*a, **k))
    if os.environ.get("RENDER_STUDIO_SELFTEST"):
        from . import selftest
        selftest.schedule(app, make(), os.environ["RENDER_STUDIO_SELFTEST"])
