# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Walkthrough — walk through the open model with our engineer, in third person.

Press Play (in the Walkthrough toolbar, beside Walk and First Person, and
in the Camera menu): the 2D engineer of the model becomes the 3D one where
he stands — or he appears on the floor in the middle of the view when the
model has none — and the camera stands behind him. W A S D walk, Shift runs, dragging the mouse turns the camera
round him, the wheel brings the camera nearer or further, Space jumps, C
sits on the bench he looks at (or where he stands) and gets up, holding E
goes through walls and doors, F opens the door in front of him when it has
a hinge, Esc leaves. He climbs stairs and ramps and cat
ladders and poles, stops at walls and
falls off edges; a little plan in the corner shows where he is. The model is only looked at: no undo
step, nothing saved, and the camera goes back where it was.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

__version__ = "1.0"

KEY = "walkthrough"
TOOLBAR = "walkthrough_toolbar"

TEXTS = {
    "es": {
        "name": "Recorrido",
        "play": "Recorrer el modelo",
        "play_tip": "Recorre el modelo con el ingeniero, en tercera persona",
        "exit": "Salir del recorrido",
        "sit": "Sentarse / levantarse",
        "help": [("W A S D", "caminar"), ("Mayús", "correr"),
                 ("Arrastrar", "girar la cámara"),
                 ("Rueda", "acercar / alejar la cámara"),
                 ("Espacio", "saltar"),
                 ("C", "sentarse en lo que mira / levantarse"),
                 ("E (mantener)", "atravesar paredes y puertas"),
                 ("F", "abrir o accionar lo que tiene delante"),
                 ("W / S", "subir / bajar una escalera o un poste"),
                 ("G / P", "saludar / mirar el plano y señalar"),
                 ("H", "ocultar / mostrar esta ayuda"),
                 ("Esc", "salir"),
                 ("Mando", "sticks: caminar y cámara"),
                 ("", "A saltar · B sentarse · X atravesar"),
                 ("", "Y puertas · L3 correr · Back ayuda")],
        "help_hint": ("H", "atajos"),
    },
    "en": {
        "name": "Walkthrough",
        "play": "Walk through the model",
        "play_tip": "Walk through the model with the engineer, in third "
                    "person",
        "exit": "Leave the walkthrough",
        "sit": "Sit down / stand up",
        "help": [("W A S D", "walk"), ("Shift", "run"),
                 ("Drag", "turn the camera"),
                 ("Wheel", "camera nearer / further"),
                 ("Space", "jump"),
                 ("C", "sit on what he looks at / stand up"),
                 ("E (hold)", "go through walls and doors"),
                 ("F", "open, close or work what is in front"),
                 ("W / S", "up / down a ladder or a pole"),
                 ("G / P", "greet / look at the plan and point"),
                 ("H", "hide / show these keys"),
                 ("Esc", "leave"),
                 ("Gamepad", "sticks: walk and camera"),
                 ("", "A jump · B sit · X go through"),
                 ("", "Y doors · L3 run · Back keys")],
        "help_hint": ("H", "keys"),
    },
}


def texts():
    try:
        from core.i18n import current_language
        lang = current_language()
    except Exception:  # noqa: BLE001
        lang = "en"
    return TEXTS.get(lang, TEXTS["es" if lang in ("es", "pt", "gl", "ca")
                                 else "en"])


class Walkthrough:
    """The extension in one window: its walk, menu entry and toolbar."""

    def __init__(self, app) -> None:
        from .minimap import MiniMap
        from .walker import Walk
        self.app = app
        self.t = texts()
        self.minimap = MiniMap(app)
        self.walk = Walk(app, self.t, minimap=self.minimap,
                         on_change=self.refresh)
        self.toolbar = None
        self.actions = {}

    @property
    def playing(self) -> bool:
        return self.walk.playing

    def play(self) -> bool:
        """Start (or start again) the walk from the view as it is now."""
        if self.walk.playing:
            return True
        try:
            return self.walk.start()
        except Exception:  # noqa: BLE001 — a failed start leaves no trace
            log.exception("walkthrough: could not start")
            self.walk.stop()
            return False

    def stop(self) -> None:
        self.walk.stop()

    def toggle_sit(self) -> None:
        if self.walk.playing:
            self.walk.toggle_sit()

    def refresh(self) -> None:
        """The toolbar follows the walk: Exit and Sit only while playing."""
        on = self.walk.playing
        acts = self.actions
        if not acts:
            return
        try:
            acts["play"].setEnabled(not on)
            acts["exit"].setEnabled(on)
            acts["sit"].setEnabled(on)
            acts["sit"].setChecked(on and self.walk.seated)
        except RuntimeError:            # the window is going away
            pass

    def build(self) -> None:
        """Play, Sit and Exit join the Walkthrough tools (Position Camera,
        Walk, Look Around, First Person): in their toolbar and under them in
        the Camera menu. A window without that toolbar (an older IngeTrazo
        running this as a user extension) gets a menu entry and a toolbar
        of its own instead."""
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QToolBar
        t, app = self.t, self.app
        window = getattr(app, "window", None)
        paseo = (getattr(window, "toolbars", None) or {}).get("walkthrough")
        if window is None or not hasattr(window, "addToolBar"):
            app.add_menu_action(t["play"], self.play, tip=t["play_tip"])
            return
        try:
            from views.icons import tool_icon
        except ImportError:  # pragma: no cover — outside the app
            def tool_icon(_key):
                from PySide6.QtGui import QIcon
                return QIcon()
        if paseo is None:
            app.add_menu_action(t["play"], self.play, tip=t["play_tip"])
            bar = QToolBar(t["name"], window)
            bar.setObjectName(TOOLBAR)
        else:
            bar = paseo
            bar.addSeparator()
        menu = self._camera_menu(window) if paseo is not None else None
        if menu is not None:
            menu.addSeparator()
        for key, icon, text, fn in (
                ("play", "walkthrough_play", t["play"], self.play),
                ("sit", "walkthrough_sit", t["sit"], self.toggle_sit),
                ("exit", "walkthrough_exit", t["exit"], self.stop)):
            act = QAction(tool_icon(icon), text, window)
            act.setToolTip(text)
            act.setStatusTip(t["play_tip"] if key == "play" else text)
            act.triggered.connect(lambda _c=False, f=fn: f())
            bar.addAction(act)
            if menu is not None:
                menu.addAction(act)
            self.actions[key] = act
        self.actions["sit"].setCheckable(True)
        if paseo is None:
            window.addToolBar(bar)
            restore = getattr(app, "restore_toolbar_layout", None)
            if restore is not None:
                restore()
        self.toolbar = bar
        self.refresh()

    @staticmethod
    def _camera_menu(window):
        """The menu First Person stands in (Camera), or None."""
        act = (getattr(window, "_tool_actions", None) or {}).get("first_person")
        if act is None:
            return None
        from PySide6.QtWidgets import QMenu
        for obj in act.associatedObjects():
            if isinstance(obj, QMenu):
                return obj
        return None


def setup(app) -> None:
    ext = Walkthrough(app)
    ext.build()
    app._walkthrough = ext
