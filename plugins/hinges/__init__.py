# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Hinges — doors, lids, drawers and sliding panels that open and close.

Right-click a group or component ▸ Hinge: say what it is (a door with the
hinge on the left or on the right, a lid, a drawer, a sliding panel, or an
axis of your own given with two clicks) and then Open / Close. It opens in
front of you and each time is one undo step; the piece keeps its hinge when
it is moved, copied or saved. «Interact» (Extensions) lets you go round the
model opening things with a click — also pieces inside other groups, and
dynamic components with a click action (onClick) — and in the walkthrough F
does it to what the engineer has in front.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

__version__ = "1.0"

TEXTS = {
    "es": {
        "menu": "Bisagra", "open": "Abrir", "close": "Cerrar",
        "door_left": "Puerta, bisagra a la izquierda",
        "door_right": "Puerta, bisagra a la derecha",
        "lid": "Tapa", "drawer": "Cajón",
        "slide_left": "Corrediza hacia la izquierda",
        "slide_right": "Corrediza hacia la derecha",
        "axis": "Girar sobre un eje de dos clics…",
        "amount": "Cuánto se abre…", "flip": "Abrir hacia el otro lado",
        "remove": "Quitar la bisagra",
        "degrees": "Ángulo (grados):", "metres": "Recorrido (metros):",
        "click_1": "Bisagra: haz clic en el primer punto del eje (Esc cancela)",
        "click_2": "Bisagra: haz clic en el segundo punto del eje",
        "click_mode": "Interactuar con un clic",
        "click_tip": "Haz clic en puertas y cajones con bisagra o en "
                     "componentes dinámicos para que hagan lo suyo; Esc "
                     "termina",
        "click_on": "Haz clic en lo que quieras abrir, cerrar o accionar "
                    "(Esc termina)",
        "none": "Nada en este modelo se abre ni se acciona: clic derecho en "
                "un grupo ▸ Bisagra",
        "act": "Accionar",
        "problem": "No se pudo hacer: {what}",
        "open_all": "Abrir todo", "close_all": "Cerrar todo",
    },
    "en": {
        "menu": "Hinge", "open": "Open", "close": "Close",
        "door_left": "Door, hinge on the left",
        "door_right": "Door, hinge on the right",
        "lid": "Lid", "drawer": "Drawer",
        "slide_left": "Sliding to the left",
        "slide_right": "Sliding to the right",
        "axis": "Turn about an axis of two clicks…",
        "amount": "How far it opens…", "flip": "Open to the other side",
        "remove": "Remove the hinge",
        "degrees": "Angle (degrees):", "metres": "Travel (metres):",
        "click_1": "Hinge: click the first point of the axis (Esc cancels)",
        "click_2": "Hinge: click the second point of the axis",
        "click_mode": "Interact with a click",
        "click_tip": "Click doors and drawers with a hinge, or dynamic "
                     "components, to make them do what they do; Esc ends",
        "click_on": "Click what you want to open, close or work (Esc ends)",
        "none": "Nothing in this model opens or works: right-click a group "
                "▸ Hinge",
        "act": "Work it",
        "problem": "This could not be done: {what}",
        "open_all": "Open everything", "close_all": "Close everything",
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


class Hinges:
    def __init__(self, app) -> None:
        self.app = app
        self.t = texts()
        self.swing = None
        self.session = None

    # ---- opening ---------------------------------------------------------
    def _run(self, command) -> None:
        vp = self.app.viewport
        if command is None or not vp.history.execute(command):
            return
        vp.notify_scene_changed()
        vp.update()

    def toggle(self, groups, *, animate: bool = True) -> None:
        from core.hinges import hinge_of, toggle_command
        from views.swing import Swing
        groups = [g for g in groups if hinge_of(g) is not None]
        if not groups:
            return
        if self.swing is not None and not self.swing.over:
            self.swing.finish()

        def commit(gs):
            self._run(toggle_command(gs))
        vp = self.app.viewport
        if animate and len(groups) == 1 and getattr(vp, "_gl", None) is not None:
            self.swing = Swing(vp, groups[0], commit)
        else:
            commit(groups)

    def act(self, path, *, animate: bool = True) -> None:
        """What the piece at the end of ``path`` does, in one undo step."""
        from core.interact import path_again
        from views.interact import start
        if self.swing is not None and not self.swing.over:
            self.swing.finish()
        # A dynamic component is another object once it has worked, shown
        # moving or not.
        path = path_again(self.app.scene, path)
        if path is None:
            return
        self.swing, click = start(self.app.viewport, path, self._run,
                                  animate=animate)
        if click is None:
            return
        if click.problems:
            self._say(self.t["problem"].format(what="; ".join(click.problems)))
        for scene in click.scenes:
            self._show_scene(scene)

    def _show_scene(self, which) -> None:
        """A scene by its name, or its number from 1."""
        views = list(self.app.scene.saved_views or ())
        text = str(which).strip()
        for i, v in enumerate(views):
            if str(getattr(v, "name", "")).lower() == text.lower():
                break
        else:
            try:
                i = int(float(text)) - 1
            except (ValueError, OverflowError):
                return
        tray = getattr(self.app.window, "tray", None)
        if tray is not None and 0 <= i < len(views):
            tray.scenes.show_view(views[i])

    def all(self) -> list:
        """The paths of every piece with a hinge, at any depth."""
        from core.interact import acting_paths
        return acting_paths(self.app.scene, "hinge")

    def set_all(self, is_open: bool) -> None:
        from core.hinges import hinge_of
        from core.interact import toggle_command
        paths = self.all()
        todo = [p for p in paths if hinge_of(p[-1])["open"] != is_open]
        if self.swing is not None and not self.swing.over:
            self.swing.finish()
        if todo:
            self._run(toggle_command(todo))
        elif not paths:
            self._say(self.t["none"])

    # ---- making one ------------------------------------------------------------
    def give(self, groups, what) -> None:
        from core.hinges import guess_hinge, set_hinge_command
        e = self.app.viewport.camera.eye()
        out = []
        for g in groups:
            try:
                out.append((g, guess_hinge(g, what, (e.x(), e.y(), e.z()))))
            except ValueError:
                continue
        if out:
            self._run(set_hinge_command(out))
            if len(out) == 1:
                self.toggle([out[0][0]])        # shows what it will do

    def remove(self, groups) -> None:
        from core.hinges import set_hinge_command
        self._run(set_hinge_command([(g, None) for g in groups]))

    def change(self, group, amount: float) -> None:
        """Another amount (negative: to the other side). An open piece is
        taken from where it was closed, in the same undo step."""
        from core.hinges import (hinge_of, set_hinge_command, toggle_command)
        from core.history import SnapshotImport
        h = hinge_of(group)
        if h is None or abs(amount) < 1e-6:
            return
        if not h["open"]:
            self._run(set_hinge_command([(group, {**h, "amount": amount})]))
            return
        history = self.app.viewport.history

        def mutate(scene):
            toggle_command([group]).do(scene)
            shut = hinge_of(group)
            set_hinge_command([(group, {**shut, "amount": amount})]).do(scene)
            toggle_command([group]).do(scene)
        self._run(SnapshotImport(mutate, history))

    def ask_amount(self, group) -> None:
        from PySide6.QtWidgets import QInputDialog
        from core.hinges import hinge_of
        h = hinge_of(group)
        if h is None:
            return
        turn = h["kind"] == "turn"
        value, ok = QInputDialog.getDouble(
            self.app.window, self.t["menu"],
            self.t["degrees" if turn else "metres"], abs(h["amount"]),
            1.0 if turn else 0.01, 360.0 if turn else 100.0,
            0 if turn else 3)
        if ok:
            self.change(group, value if h["amount"] > 0 else -value)

    def two_clicks(self, group) -> None:
        self.session = self.app.start_session(AxisClicks(self, group))
        self._say(self.t["click_1"])

    def click_mode(self) -> None:
        from core.interact import acting_paths
        if not acting_paths(self.app.scene):
            self._say(self.t["none"])
            return
        self.session = self.app.start_session(ClickToOpen(self))
        self._say(self.t["click_on"])

    def _say(self, text) -> None:
        bar = getattr(self.app.window, "statusBar", None)
        if bar is not None:
            bar().showMessage(text, 8000)

    # ---- the right-click menu ---------------------------------------------------
    def context_menu(self, menu, selection) -> None:
        from PySide6.QtCore import QTimer
        from core.hinges import KINDS, hinge_of
        from core.interact import action_of, path_to
        groups = [g for g in selection if hasattr(g, "mesh")
                  and hasattr(g, "ext") and not getattr(g, "locked", False)
                  and not getattr(g, "billboard", False)]
        if not groups or len(groups) != len(selection):
            return
        t = self.t

        def entry(where, text, fn):
            where.addAction(text).triggered.connect(
                lambda _c=False: QTimer.singleShot(0, fn))
        if len(groups) == 1 and action_of(groups[0]) == "click":
            # The action comes first: it is what one right-clicks it for.
            path = path_to(self.app.scene, groups[0])
            if path is not None:
                entry(menu, t["act"], lambda: self.act(path))
        sub = menu.addMenu(t["menu"])
        hinged = [g for g in groups if hinge_of(g) is not None]
        stands_open = any(hinge_of(g)["open"] for g in hinged)
        if hinged:
            same = [g for g in hinged if hinge_of(g)["open"] == stands_open]
            entry(sub, t["close" if stands_open else "open"],
                  lambda: self.toggle(same))
            sub.addSeparator()
        # A piece that stands open has no «closed» to measure a new hinge
        # from: close it first.
        if not stands_open:
            for what in KINDS:
                entry(sub, t[what], lambda w=what: self.give(groups, w))
            if len(groups) == 1:
                entry(sub, t["axis"], lambda: self.two_clicks(groups[0]))
        if hinged:
            sub.addSeparator()
            if len(hinged) == 1:
                g = hinged[0]
                entry(sub, t["amount"], lambda: self.ask_amount(g))
                entry(sub, t["flip"],
                      lambda: self.change(g, -hinge_of(g)["amount"]))
            entry(sub, t["remove"], lambda: self.remove(hinged))


class ClickToOpen:
    """The session of «Open and close with a click»."""

    def __init__(self, hinges) -> None:
        self.h = hinges
        self.last = None                # (x, y, path) of the last click

    def on_mouse(self, kind, x, y, button, _modifiers) -> bool:
        from PySide6.QtCore import Qt
        if button != Qt.LeftButton or kind not in ("press", "double"):
            return kind != "move" and button == Qt.LeftButton
        from views.interact import path_at
        path = path_at(self.h.app.viewport, x, y)
        moving = self.h.swing is not None and not self.h.swing.over
        if path is None and moving and self.last is not None \
                and abs(x - self.last[0]) + abs(y - self.last[1]) < 8:
            # Clicked again while it moves: it is out of the model, so
            # nothing is found where it was.
            path = self.last[2]
        self.last = None if path is None else (x, y, path)
        if path is not None:
            self.h.act(path)
        return True


class AxisClicks:
    """The session that takes an axis from two clicks, with the snaps."""

    def __init__(self, hinges, group) -> None:
        self.h, self.group = hinges, group
        self.first = None
        self.session = None

    def on_mouse(self, kind, x, y, button, modifiers) -> bool:
        from PySide6.QtCore import Qt
        if button != Qt.LeftButton:
            return False
        if kind != "press":
            return True
        snap = self.h.app.viewport._snap_at(x, y, modifiers)
        if snap is None:
            return True
        p = snap.point
        if self.first is None:
            self.first = p
            self.h._say(self.h.t["click_2"])
            return True
        axis = p - self.first
        if axis.length() < 1e-6:
            return True
        from core.hinges import DOOR_DEG, make_hinge, set_hinge_command
        record = make_hinge(self.group, "turn", (p.x(), p.y(), p.z()),
                            (axis.x(), axis.y(), axis.z()), DOOR_DEG)
        self.h.session.end()
        self.h._run(set_hinge_command([(self.group, record)]))
        self.h.toggle([self.group])
        return True


def setup(app) -> None:
    ext = Hinges(app)
    t = ext.t
    app.add_context_menu(ext.context_menu)
    menu = app.add_menu(t["menu"])
    if menu is not None:
        act = menu.addAction(t["click_mode"])
        act.setStatusTip(t["click_tip"])
        act.triggered.connect(lambda _c=False: ext.click_mode())
        menu.addAction(t["open_all"]).triggered.connect(
            lambda _c=False: ext.set_all(True))
        menu.addAction(t["close_all"]).triggered.connect(
            lambda _c=False: ext.set_all(False))
    app._hinges = ext
