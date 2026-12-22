# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The **Components** toolbar: what is done most with groups and components,
at hand.

- making them: Make Component, Make Group, Explode;
- seeing them: the Components tab (the library) and the options of the
  selected component (its dynamic attributes);
- working them: Interact with a click, which the included Hinges extension
  puts here (``add_interact``) and is absent when that is turned off;
- what a window or a door does to the wall: Cut Opening on or off, the
  direction of the cut turned, and a menu with the axis, the depth and the
  outline of the hole.

Every button runs the window's own command, the same one the Edit menu and
the right-click menu run, so none of them disagrees with the others. The
cutting buttons act on the selected components, and are grey with nothing
selected that can cut.
"""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QToolButton

from core.i18n import tr
from views.icons import tool_icon


#: The English name of each button, whatever the language.
_SOURCE = {
    "make_component": "Make Component…", "make_group": "Make Group",
    "explode_group": "Explode Group", "panel_components": "Components",
    "panel_component_options": "Component options",
    "cut_opening": "Cut Opening", "cut_flip": "Flip Cut Direction",
}


class ComponentsToolbar:
    def __init__(self, window, toolbar) -> None:
        self.window = window
        self.tb = toolbar
        from views.shortcuts import set_tooltip

        def action(key, name, tip, slot, checkable=False,
                   menu_twin=False) -> QAction:
            act = QAction(tool_icon(key), name, window)
            # The English name keys its shortcut (views.shortcuts.action_key).
            act.setProperty("source_text", _SOURCE[key])
            if menu_twin:
                # The Edit menu has the same command: its row is the one the
                # shortcut editor and the command search list.
                act.setProperty("same_as_a_menu_entry", True)
            act.setCheckable(checkable)
            act.setStatusTip(tip)
            set_tooltip(act, name)
            act.triggered.connect(slot)
            toolbar.addAction(act)
            window._icon_actions.append((act, key))
            return act

        self.make_component = action(
            "make_component", tr("Make Component…"),
            tr("Turn the selection into a component: every copy shares it, "
               "so changing one changes them all."),
            lambda _c=False: window._on_make_component(), menu_twin=True)
        self.make_group = action(
            "make_group", tr("Make Group"),
            tr("Wrap the selection in a group that moves as one and keeps "
               "apart from the geometry around it."),
            lambda _c=False: window._on_make_group(), menu_twin=True)
        self.explode = action(
            "explode_group", tr("Explode Group"),
            tr("Break the selected groups apart, back into the geometry "
               "around them."),
            lambda _c=False: window._on_explode_group(), menu_twin=True)
        toolbar.addSeparator()
        self.library = action(
            "panel_components", tr("Components"),
            tr("Open the Components panel: the components of the model "
               "and the library."),
            lambda _c=False: window.show_tray_section(
                window.tray.components))
        self.options = action(
            "panel_component_options", tr("Component options"),
            tr("Open the options of the selected component: its dynamic "
               "attributes."),
            lambda _c=False: window.show_tray_section(
                window.tray.component_options))
        self._after_options = toolbar.addSeparator()
        self.cut = action(
            "cut_opening", tr("Cut Opening"),
            tr("Opens the hole in the face it sits on, through the wall "
               "when there is one behind, and moves it with it"),
            lambda on: window.set_cut_opening(bool(on)), checkable=True)
        self.flip = action(
            "cut_flip", tr("Flip Cut Direction"),
            tr("Cut the other way: from the opposite side of the component."),
            lambda _c=False: window.set_cut_plane("flip"))
        self.cut_menu = QMenu(toolbar)
        self.cut_menu.aboutToShow.connect(self._fill_menu)
        button = QToolButton(toolbar)
        button.setIcon(tool_icon("cut_options"))
        button.setToolTip(tr("Cut options\nThe axis, the depth and the "
                             "outline of the hole."))
        button.setPopupMode(QToolButton.InstantPopup)
        button.setStyleSheet("QToolButton::menu-indicator { image: none; }")
        button.setMenu(self.cut_menu)
        self.cut_button = button
        self._cut_options_action = toolbar.addWidget(button)
        window._icon_actions.append((button, "cut_options"))
        self._timer = QTimer(toolbar)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    def add_interact(self, act: QAction) -> None:
        """Stand «Interact with a click» beside the component's options: the
        extension's own menu action, so both show whether it is on."""
        from views.shortcuts import set_tooltip
        act.setIcon(tool_icon("component_interact"))
        set_tooltip(act, act.text())
        self.tb.insertAction(self._after_options, act)
        self.window._icon_actions.append((act, "component_interact"))

    # ---- state --------------------------------------------------------------
    def _selection(self):
        viewport = getattr(self.window, "viewport", None)
        scene = getattr(viewport, "scene", None)
        if scene is None:                  # the window is still being built
            return None, []
        return scene, list(scene.selection)

    def refresh(self) -> None:
        """Enable what the selection allows, and show whether it cuts."""
        from core.group import Group
        from core.openings import cutting_targets, wants_opening
        scene, sel = self._selection()
        groups = [g for g in sel if isinstance(g, Group)]
        targets = cutting_targets(scene, sel) if sel else []
        self.make_component.setEnabled(bool(sel))
        self.make_group.setEnabled(bool(sel))
        self.explode.setEnabled(bool(groups))
        self.options.setEnabled(bool(groups))
        for act in (self.cut, self.flip):
            act.setEnabled(bool(targets))
        self.cut_button.setEnabled(bool(targets))
        self.cut.setChecked(bool(targets)
                            and all(wants_opening(g) for g in targets))

    def on_scene_changed(self) -> None:
        """The window's per-change call, taken once the event loop is back:
        ``sceneVersionChanged`` also arrives from inside ``paintGL``."""
        self._timer.start(0)

    def _fill_menu(self) -> None:
        self.cut_menu.clear()
        scene, sel = self._selection()
        from core.openings import cutting_targets
        targets = cutting_targets(scene, sel) if sel else []
        if targets:
            self.window._fill_cut_menu(self.cut_menu, targets)
