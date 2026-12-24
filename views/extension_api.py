# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What an extension can reach beyond its tools — ``setup(app)``.

A plugin module that defines ``setup(app)`` gets it called once, when the
main window is built, with an :class:`ExtensionApp`. Through it the plugin
can keep data IN THE DOCUMENT, add a panel to the side tray, draw over the
viewport and offer the cursor an inference — whatever tool is active. That
is enough to build a whole feature outside the core (the Levels plugin is
the worked example), which is the point: what only some users need lives
in an extension they choose, not in everyone's IngeTrazo.

Contract (``API_VERSION`` 4; still 0.x — see docs/plugins.md). Version 2
adds, without changing anything version 1 did: named panels that keep
their place and have a Window-menu entry, the projection an overlay needs,
opening an extension's own file type, and workspaces. Projects in tabs
only add to it, so the number stays 2 — published extensions check for
``api_version in (1, 2)`` and a 3 would turn them away for nothing:
:attr:`ExtensionApp.viewport` and ``scene`` are the project in front,
``on_document_changed`` also fires when another tab comes to the front,
and ``on_document_closed`` (test for it with ``hasattr``) says when a tab
goes.

- **Document data** is ONE JSON-safe value per extension (its key: the
  plugin's file name). It is saved in the .igz, reset by New/Open, and every
  change through :meth:`ExtensionApp.set_document_data` is one undo step.
- **Overlays** draw with a ``QPainter`` over the finished frame, after the
  active tool's own; each call is wrapped in save/restore.
- **Snap providers** see the snap engine's answer and may return another
  :class:`core.snap.SnapResult` (with a ``label``) — but never over a named
  point (endpoint, midpoint, centre, intersection…), which the user aimed at.
- A provider that raises is logged and skipped; an overlay that raises is
  logged once and removed: an extension cannot break painting or the
  cursor.
- **Panels** have a stable object name (``extension_<key>`` or
  ``extension_<key>_<name>``), so the window layout remembers where the
  user put them.
- **File openers** take a suffix for the extension: a document of that
  type opened from Open Recent, the command line or a double-click goes to
  the extension, never to the .igz reader. A core suffix, or one another
  extension already claimed, is refused (logged, not raised).
- A **workspace** shows the extension's own document instead of the model,
  which waits untouched ("parked") until the workspace is left.
- **Projects in tabs**: overlays, snap providers and pickables registered
  once work in every tab; ``viewport``/``scene`` are always read anew (do
  not keep them from ``setup``).
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

# Stays 2: published extensions accept only 1 or 2, and every later
# addition (tabs, the resource library of #412) is found by its methods.
API_VERSION = 2

#: Suffixes the core itself reads (natively, or as an import): an extension
#: claiming one would never actually see it, since ``open_path`` consults
#: ``file_openers`` first — it's the extension's own opener that would
#: silently steal Open Recent / CLI / double-click from the core reader.
CORE_FILE_SUFFIXES = frozenset({
    ".igz", ".dae", ".skp", ".dxf", ".dwg", ".obj", ".stl", ".glb",
})


class ExtensionApp:
    """One plugin's handle on the running application."""

    api_version = API_VERSION

    def __init__(self, window, key: str) -> None:
        self._window = window
        self.key = str(key)

    @property
    def display_name(self) -> str | None:
        """The name IngeTrazo shows this extension by, when it is not the
        extension's own (an included one: Render Studio is «Render»); None
        otherwise. An extension that wants to may say it in its texts."""
        from core.extensions import shown_name
        return shown_name(self.key)

    # ---- Where things are ------------------------------------------------
    @property
    def window(self):
        return self._window

    @property
    def viewport(self):
        return self._window.viewport

    @property
    def scene(self):
        return self._window.viewport.scene

    # ---- Asynchronous toolbar setup ---------------------------------------
    def restore_toolbar_layout(self) -> bool:
        """Restore saved positions after this extension's toolbars exist.

        Call once on the GUI thread when asynchronous startup is ready,
        after adding all toolbars with stable object names. Repeated ready
        notifications do not undo the user's subsequent rearrangement.
        Returns whether a saved layout was restored by this call.
        """
        if getattr(self, "_toolbar_layout_restored", False):
            return False
        # IngeTrazo's window restores, places new bars and re-seats every
        # bar to its length, as for bars made in setup(); a bare
        # QMainWindow (tests) only restores.
        late = getattr(self._window, "restore_late_toolbars", None)
        if late is not None:
            restored = bool(late())
        else:
            from PySide6.QtCore import QSettings
            state = QSettings().value("ui/window_state")
            if state is None:
                return False
            restored = bool(self._window.restoreState(state))
        if restored:
            self._toolbar_layout_restored = True
        return restored

    # ---- Document data -----------------------------------------------------
    def document_data(self, default=None):
        """This extension's value in the open document (a copy: change it
        with :meth:`set_document_data`, never in place)."""
        import json
        data = getattr(self.scene, "plugin_data", {}) or {}
        if self.key not in data:
            return default
        return json.loads(json.dumps(data[self.key]))

    def set_document_data(self, value) -> None:
        """Store ``value`` (JSON-safe; ``None`` removes it) in the document,
        as one undo step — the document is then unsaved, like any edit."""
        from core.history import SetPluginDataCommand
        vp = self.viewport
        vp.history.execute(SetPluginDataCommand(self.key, value))
        notify = getattr(vp, "notify_scene_changed", None)
        if callable(notify):
            notify()
        vp.update()

    def import_igz(self, path, at=None):
        """Insert the IngeTrazo document at ``path`` as one component, with
        no file dialog. ``at=None``: it follows the mouse and a click drops
        it; ``at=(x, y, z)`` (metres) or a ``QVector3D``: inserted with its
        origin there, one undo step. Returns the component, or ``None``
        when the file has no geometry; an unreadable file raises."""
        return self._window.import_igz_path(path, at=at)

    def on_document_changed(self, fn) -> None:
        """Call ``fn()`` whenever the document changes — an edit, an undo,
        New, Open, and another project tab brought to the front — so a
        panel can show the current data (:attr:`scene` is then the
        project in front)."""
        win = self._window
        if hasattr(win, "_wire_viewport"):
            # Projects in tabs: every viewport, the ones opened later too,
            # and each answers only while its project is in front.
            win.__dict__.setdefault("_doc_change_hooks", []).append(fn)
            for vp in win.all_viewports():
                vp.sceneVersionChanged.connect(
                    lambda _v, v=vp: fn() if v is win.viewport else None)
            return
        self.viewport.sceneVersionChanged.connect(lambda _v: fn())

    def on_style_changed(self, fn) -> None:
        """Call ``fn()`` whenever the display style is set or edited — the
        Styles window, the View menu, a scene recalled — which is no edit
        of the model and does not reach :meth:`on_document_changed`."""
        self._window.__dict__.setdefault("_style_change_hooks", []).append(fn)

    def on_document_closed(self, fn) -> None:
        """Call ``fn(scene)`` when a project's tab is closed, with the
        scene that goes — to drop whatever the extension kept for it. The
        project in front at that moment may be another one."""
        win = self._window
        win.__dict__.setdefault("_doc_close_hooks", []).append(fn)

    # ---- An AI agent (the MCP bridge) ---------------------------------------
    def set_ai_guide(self, text: str, title: str | None = None) -> None:
        """What an AI agent connected through the bridge should know to use
        this extension: what it is for, its words, the order to work in.
        ``title``: the name people know the extension by. In English, as
        the bridge's other texts; at most 6000 characters."""
        self._ai_actions().set_guide(self.key, text,
                                     title or self.display_name)

    def add_ai_action(self, name: str, fn, description: str, *,
                      params: dict | None = None, changes: str = "document",
                      confirm=None) -> None:
        """Offer the agent ``fn(**arguments)`` as the action ``name``.

        ``params`` is the JSON Schema (type object) of the arguments; a call
        that does not fit never reaches ``fn``. ``fn`` runs on the GUI
        thread and returns a JSON-safe value; an exception is reported to
        the agent with its message.

        ``changes`` says what it touches: ``"document"`` makes ONE undo step
        of the commands ``fn`` executes on ``app.viewport.history`` (as
        :meth:`set_document_data` does), all undone if it raises; ``"nothing"`` (it only reads)
        and ``"outside"`` (files, a render) run it as it is. A call holds
        the window: start long work, return, and offer another action that
        says how it goes.

        ``confirm``: a text saying what would be lost, or ``fn(**arguments)``
        returning it (``None``: nothing to ask). The agent then gets that
        text instead of the action, and must call again with ``confirm``
        after asking the user. Dialogs are no use for this: the bridge
        cancels them."""
        from core.ai_actions import Action
        self._ai_actions().add(self.key, Action(
            name=name, fn=fn, description=description, changes=changes,
            params=params or {"type": "object", "properties": {}},
            confirm=confirm))

    def _ai_actions(self):
        from core.ai_actions import AIActions
        registry = getattr(self._window, "ai_actions", None)
        if registry is None:
            registry = self._window.ai_actions = AIActions()
        return registry

    # ---- Extension resources ------------------------------------------------
    def register_resource_type(self, name: str, provider, *,
                               label: str | None = None):
        """Register one resource type owned by this extension.

        ``name`` is local to the extension. The core namespaces it with
        ``app.key``, so two unrelated plugins may both register ``"preset"``
        without colliding. ``provider`` stays extension-owned: the core does
        not interpret its domain-specific payload.
        """
        registry = getattr(self._window, "resource_registry", None)
        if registry is None:
            raise RuntimeError("this IngeTrazo build has no resource registry")
        return registry.register(self.key, name, provider, label=label)

    def resource_types(self):
        """Return the resource types registered by this extension."""
        registry = getattr(self._window, "resource_registry", None)
        if registry is None:
            return ()
        return registry.for_owner(self.key)

    def export_resource_bundle(
        self, name: str, resource_id: str, path, *,
        include_dependencies: bool = True,
    ):
        """Export one extension resource to a portable .iglib bundle."""
        from core.resource_bundle import export_bundle
        from core.resource_library import ResourceRef
        registry = getattr(self._window, "resource_registry", None)
        if registry is None:
            raise RuntimeError("this IngeTrazo build has no resource registry")
        return export_bundle(
            registry,
            ResourceRef(f"{self.key}:{name}", resource_id),
            path,
            include_dependencies=include_dependencies,
        )

    def import_resource_bundle(self, path, *, conflict: str = "error"):
        """Import a portable .iglib bundle through registered providers."""
        from core.resource_bundle import import_bundle
        registry = getattr(self._window, "resource_registry", None)
        if registry is None:
            raise RuntimeError("this IngeTrazo build has no resource registry")
        return import_bundle(registry, path, conflict=conflict)

    # ---- Side panel ----------------------------------------------------------
    def add_panel(self, title: str, widget, name: str | None = None, *,
                  panel: str | None = None, stretch: int = 0,
                  start_hidden: bool = False, icon=None):
        """Put ``widget`` in the side tray as a tab of its own, beside
        Properties / BIM / Terrain. Returns the dock.

        ``name`` tells apart several panels of one extension; the dock's
        object name (``extension_<key>`` or ``extension_<key>_<name>``) is
        what the window layout remembers it by, so keep it stable. The panel
        goes back where the user left it last session and is listed in
        Window ▸ Panels. Asking again for a panel that exists returns it
        (the new ``widget`` is not used), so an extension may call this
        whenever its tool runs.

        With ``panel`` several extensions share ONE tab (object name
        ``extension_<panel>``): the first call creates it, named ``title``;
        the next ones stack their widget under the previous (``stretch`` as
        in ``QBoxLayout.addWidget``) — the assistant and the MCP bridge both
        live in the «AI» tab.

        ``start_hidden``: the panel starts closed the first time (for a
        panel few users need open all the time); Window ▸ Panels opens it,
        and from then on the user's choice is kept.

        ``icon``: what the panel's tab shows — the tabs show only an icon,
        the name being their tooltip and the panel's heading. A QIcon, or
        the key of one of IngeTrazo's drawn icons (``"panel_render"``…),
        which then follows the theme. Without one the tab shows the
        title's initial in a rounded square."""
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        win = self._window
        shared = getattr(win, "_shared_panels", None)
        if shared is None:
            shared = win._shared_panels = {}
        if panel is not None and panel in shared:
            dock, box = shared[panel]
            box.addWidget(widget, stretch)
            if icon is not None and not dock.property("ingetrazo_icon"):
                self._set_panel_icon(dock, icon)
            return dock
        if panel is not None:
            object_name = f"extension_{panel}"
        else:
            object_name = f"extension_{self.key}" + (f"_{name}" if name else "")
            existing = win.extension_panels().get(object_name)
            if existing is not None:
                return existing
        if panel is not None:
            holder = QWidget()
            box = QVBoxLayout(holder)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(4)
            box.addWidget(widget, stretch)
            widget = holder
        dock = _extension_dock(title, win)
        dock.setObjectName(object_name)
        if start_hidden:
            if not hasattr(win, "_start_hidden"):
                win._start_hidden = set()
            win._start_hidden.add(object_name)
        dock.set_panel(widget)
        dock.setTitleBarWidget(QWidget(dock))   # the window puts its header
        if icon is not None:
            self._set_panel_icon(dock, icon)
        win._register_extension_dock(dock)
        if panel is not None:
            shared[panel] = (dock, box)
        tray = getattr(win, "tray", None)
        if tray is not None:
            tray.raise_()                   # Properties stays the one in front
        return dock

    def _set_panel_icon(self, dock, icon) -> None:
        dock.setProperty("ingetrazo_icon", True)
        self._window.set_dock_icon(dock, icon)

    def show_panel(self, dock) -> None:
        """Bring a tab from :meth:`add_panel` to the front — shown again
        if the user hid it from Window ▸ Panels."""
        self._window.set_tray_shown(dock, True)

    def add_menu_action(self, text: str, fn, shortcut: str | None = None,
                        tip: str | None = None):
        """An entry in the Extensions menu that calls ``fn()``; a
        ``shortcut`` already taken by the app is left off, and ``tip`` —
        what it does, in a sentence — shows in the status bar and in F3.
        Returns the QAction (``None`` outside a window with that menu)."""
        from PySide6.QtGui import QAction, QKeySequence
        win = self._window
        menu = getattr(win, "_ext_menu", None)
        if menu is None:
            return None
        action = QAction(text, win)
        if tip:
            action.setStatusTip(tip)
        if shortcut:
            seq = QKeySequence(shortcut).toString()
            taken = getattr(win, "_ext_taken_keys", set())
            if seq and seq not in taken:
                action.setShortcut(QKeySequence(shortcut))
                taken.add(seq)
        action.triggered.connect(lambda _c=False: fn())
        # Whose it is, to gather one extension's loose entries in a submenu.
        win.__dict__.setdefault("_ext_action_owner", {})[action] = self.key
        anchor = getattr(win, "_ext_anchor", None)
        if anchor is not None:
            # Above the menu's own entries (examples, manager, plugins
            # folder, guide), as in 0.5.7: since setup() runs after the
            # window is up (#440) those entries already exist, and an
            # appended action landed under «Develop an extension…».
            menu.insertAction(anchor, action)
        else:
            menu.addAction(action)
        return action

    def add_menu(self, title: str):
        """A submenu of its own in the Extensions menu («Windowizer ▸»),
        for an extension with several commands; returns the QMenu to fill
        (``None`` outside a window with that menu)."""
        menu = getattr(self._window, "_ext_menu", None)
        if menu is None:
            return None
        # Its name, for the submenu of its right-click entries.
        self._window.__dict__.setdefault("_ext_menu_titles", {}).setdefault(
            self.key, title.replace("&", ""))
        anchor = getattr(self._window, "_ext_anchor", None)
        if anchor is None:
            sub = menu.addMenu(title)
        else:
            from PySide6.QtWidgets import QMenu
            sub = QMenu(title, menu)
            menu.insertMenu(anchor, sub)    # above the menu's own entries
        self._window.__dict__.setdefault(
            "_ext_action_owner", {})[sub.menuAction()] = self.key
        return sub

    def add_outliner_kind(self, fn) -> None:
        """Say what YOUR container groups are, in the Browser:
        ``fn(group)`` → ``{"type": "Window", "props": [("Panes", "3 × 2"),
        ("Width", "1.20 m")]}`` for a group of yours (read ``group.ext``),
        ``None`` for the rest. The type shows in the Type column (and the
        filter finds it), the properties in its tooltip. Keep it cheap: it
        is asked for every row as the tree refreshes. A provider that
        raises is logged and skipped."""
        win = self._window
        if not hasattr(win, "_outliner_kinds"):
            win._outliner_kinds = []
        win._outliner_kinds.append(fn)
        browser = getattr(win, "project_browser", None)
        if browser is not None:
            browser.outliner.refresh()

    def add_context_menu(self, fn) -> None:
        """``fn(menu, selection)`` adds entries to the viewport's
        right-click menu (a QMenu), after the ones for the selection and
        before Paste and Undo; ``selection`` is a list of what is
        selected. Open dialogs from the entries with
        ``QTimer.singleShot(0, …)``, after the menu has closed.

        Several entries from one extension go into a submenu with its
        name; with many extensions they all go under «Extensions ▸»."""
        win = self._window
        if not hasattr(win, "_ext_context_menus"):
            win._ext_context_menus = []
        win._ext_context_menus.append(fn)
        win.__dict__.setdefault("_ext_context_owner", {})[fn] = self.key

    # ---- Viewport ------------------------------------------------------------
    def add_overlay(self, fn) -> None:
        """``fn(viewport, painter)`` draws over every frame, in the widget's
        logical pixels (project world points with :meth:`world_to_pixels`).
        The painter state is saved and restored around each call."""
        self.viewport._ext_overlays.append(fn)
        self.viewport.update()

    def remove_overlay(self, fn) -> None:
        """Take out an ``add_overlay`` function; nothing when it is not
        there. Since 0.6.6."""
        try:
            self.viewport._ext_overlays.remove(fn)
        except ValueError:
            return
        self.viewport.update()

    def add_mesh_overlay(self, fn) -> None:
        """``fn(viewport)`` gives triangles drawn IN the 3D view every frame,
        with depth and the style's light, over every tab: debris, a
        character, a vehicle — what an extension animates without touching
        the model. Return ``(triangles, colors)`` — ``triangles`` an (T, 3,
        3) array in metres, ``colors`` one (3,) RGB 0–1, (T, 3) one per
        triangle or (T, 3, 3) one per corner — or ``(triangles, colors,
        normals)`` with ``normals`` (T, 3, 3), one per corner, for smooth
        shading (a character's skin, a car's body); or None to draw
        nothing. It is asked once per frame: keep it cheap (numpy),
        and call ``viewport.update()`` from a timer to animate. A provider
        that raises is logged once and removed. ``remove_mesh_overlay(fn)``
        takes it away."""
        self.viewport._ext_mesh_overlays.append(fn)
        self.viewport.update()

    def remove_mesh_overlay(self, fn) -> None:
        """Stop drawing what :meth:`add_mesh_overlay` registered."""
        try:
            self.viewport._ext_mesh_overlays.remove(fn)
        except ValueError:
            pass
        self.viewport.update()

    # ---- The games engine (0.6.6): see core.game ------------------------------
    def add_moving_object(self, shape, *, texture=None,
                          color=(1.0, 1.0, 1.0), opacity: float = 1.0,
                          position=(0.0, 0.0, 0.0), **turn):
        """An object over the model that the graphics card keeps: the shape
        is sent once, and moving it costs its placement only. ``shape`` is a
        :class:`core.game.Shape` (``core.game.box``, ``sphere``,
        ``capsule``, ``cylinder`` or your own triangles) or a GROUP of the
        model, taken with its colours and pictures from where it stands (it
        stays in the model: hide it if the object is to stand for it).
        ``texture`` is a picture's path. Returns the object:
        ``obj.place(position, yaw=…)``, ``obj.color``, ``obj.opacity``,
        ``obj.visible``, ``obj.copy()``, ``obj.collide_in(world)`` and
        ``obj.remove()``. Nothing of it is saved or undone. Since 0.6.6."""
        from core.game import Shape, placement
        from views.viewport.moving import MovingObject
        vp = self.viewport
        matrix = placement(position, **turn)
        if hasattr(shape, "mesh"):
            from views.game_objects import MovingSet, group_shapes
            return MovingSet([
                self._moving(MovingObject(vp._ext_moving, s, t, color,
                                          opacity, matrix))
                for s, t in group_shapes(vp, shape)])
        if not isinstance(shape, Shape):
            shape = Shape(shape)
        return self._moving(MovingObject(vp._ext_moving, shape, texture,
                                         color, opacity, matrix))

    def _moving(self, obj):
        def update():
            self.viewport.update()
        obj._update = update
        self.viewport._ext_moving.append(obj)
        update()
        return obj

    def collision_world(self, *, model: bool = True, without=()):
        """A :class:`core.game.World` holding the visible model as it is now
        (ask again after the model changes), for :class:`core.game.Body` to
        move in. ``without``: groups left out — the one that becomes a
        moving object, say. Since 0.6.6."""
        from core.game import World
        return World(self._model_triangles(model, without))

    def _model_triangles(self, model, without):
        """What ``collision_world`` and ``physics_world`` take from the
        model; None for nothing of it."""
        if not model:
            return None
        from views.game_objects import model_triangles
        return model_triangles(self.viewport, without)

    @property
    def physics_available(self) -> bool:
        """Whether :meth:`physics_world` works here: rigid bodies are the
        Rust engine's, which can be off or missing. Since 0.6.6."""
        from core.physics import available
        return available()

    def physics_world(self, *, model: bool = True, without=(),
                      gravity: float = 9.81):
        """A :class:`core.physics.Physics` with the visible model in it as
        it is now, fixed: add boxes, balls, capsules, cylinders and hulls
        that fall, pile up and push each other, join them with hinges, and
        call ``physics.step(dt)`` every frame. ``body.show(obj)`` has an
        object of :meth:`add_moving_object` follow a body. ``without`` as in
        :meth:`collision_world`: the groups that become bodies. Nothing
        touches the document. RuntimeError where there is no Rust engine:
        ask :attr:`physics_available` first. Since 0.6.6."""
        from core.physics import Physics
        if not self.physics_available:
            return Physics()                    # says why there is none
        return Physics(self._model_triangles(model, without), gravity=gravity)

    def sound(self, path, *, volume: float = 1.0, loop: bool = False):
        """A sound from a file (WAV starts at once; OGG, MP3… for music):
        ``s.play()``, ``s.stop()``, ``s.volume``. Silent, never an error,
        where there is no sound. Since 0.6.6."""
        from views.game_objects import Sound
        return Sound(self._window, path, volume, loop)

    def tone(self, notes, *, kind: str = "sine", volume: float = 0.6):
        """A sound made of ``notes`` — ``[(hertz, seconds), …]``, or one
        number of hertz — without any file; ``kind`` is ``"sine"``,
        ``"square"``, ``"saw"`` or ``"noise"``. Since 0.6.6."""
        from views.game_objects import Sound, tone_file
        if isinstance(notes, (int, float)):
            notes = [(notes, 0.15)]
        return Sound(self._window, tone_file(notes, kind, volume))

    # ---- Interactive sessions, rays and the camera (0.6.6) --------------------
    def start_session(self, handler, *, capture_mouse: bool = False,
                      pause_when_inactive: bool = True):
        """Open an interactive session over the view in front: ``handler``
        gets every frame, every key pressed and released, the mouse (as
        deltas with the pointer held when ``capture_mouse``) and the wheel,
        before the window's shortcuts and the active tool. Esc always ends
        it. Returns the session (``session.end()``, ``session.active``). See
        :mod:`views.interactive_session` for the handler's methods. Since
        0.6.6."""
        from views.interactive_session import start_session
        return start_session(self.viewport, handler,
                             capture_mouse=capture_mouse,
                             pause_when_inactive=pause_when_inactive)

    def session(self):
        """The interactive session open over the view in front, or None.
        Since 0.6.6."""
        s = getattr(self.viewport, "_interactive_session", None)
        return s if s is not None and s.active else None

    def replace_group_mesh(self, group, vertices, faces, *,
                           smooth: bool = True):
        """Replace ``group``'s geometry with ``vertices`` (V, 3) metres and
        ``faces`` (vertex indices per face, or an (F, k) array) in one call
        and one undo step, without per-face work (#1878). With ``smooth``
        the edges between faces are soft, so the surface shades round.
        Returns the command (to :meth:`amend_last` it later). Since
        0.6.6."""
        from core.history import ReplaceGroupMeshCommand, mesh_from_arrays
        mesh = mesh_from_arrays(vertices, faces, smooth=smooth)
        cmd = ReplaceGroupMeshCommand(group, mesh)
        vp = self.viewport
        if not vp.history.execute(cmd):
            return None
        if hasattr(vp, "notify_scene_changed"):
            vp.notify_scene_changed()
        vp.update()
        return cmd

    def amend_last(self, cmd, mutate) -> bool:
        """Refine ``cmd`` — the command this extension last ran through
        ``viewport.history.execute`` — with ``mutate(scene)``, inside the
        same undo step: one Undo takes both away. ``mutate`` may also be a
        command. False (nothing done) when another step came in between,
        ``cmd`` was undone, the user opened or closed a group since, or
        ``mutate`` failed (then it is rolled back). Since 0.6.6."""
        from core.history import SnapshotImport
        extra = mutate if hasattr(mutate, "do") else SnapshotImport(mutate)
        vp = self.viewport
        ok = vp.history.amend_last(cmd, extra)
        if ok and hasattr(vp, "notify_scene_changed"):
            vp.notify_scene_changed()
        return ok

    def pixel_to_ray(self, x: float, y: float):
        """The camera ray through the view's logical pixel ``(x, y)``:
        ``(origin, direction)`` as ``(x, y, z)`` tuples in metres, the
        direction of length 1; None when the camera cannot say. Since
        0.6.6."""
        o, d = self.viewport._pixel_to_ray(float(x), float(y))
        if o is None or d is None:
            return None
        return (o.x(), o.y(), o.z()), (d.x(), d.y(), d.z())

    def ray_plane(self, origin, direction, point, normal):
        """Where the ray ``origin + t·direction`` (t > 0) meets the plane
        through ``point`` with ``normal``, as an ``(x, y, z)`` tuple; None
        when it is behind the origin or runs along the plane. Since 0.6.6."""
        from PySide6.QtGui import QVector3D
        hit = self.viewport._ray_plane(QVector3D(*origin), QVector3D(*direction),
                                       QVector3D(*point), QVector3D(*normal))
        return None if hit is None else (hit.x(), hit.y(), hit.z())

    def cast_ray(self, origin, direction, reach: float | None = None,
                 passable=None):
        """Distance from ``origin`` along ``direction`` (made unit here) to
        the nearest VISIBLE face of the model, or None when the ray meets
        nothing (within ``reach``, when given). The query the walkthrough
        tools use: the floor under a character, the wall ahead. Since
        0.6.6.

        ``passable(face, placement)``, when given, says which faces the ray
        goes on through — water, for a body that wades into a pond; the
        faces it meets are then looked at one by one (slower)."""
        from PySide6.QtGui import QVector3D
        d = QVector3D(*direction)
        if d.length() < 1e-12:
            return None
        o, u = QVector3D(*origin), d / d.length()
        if passable is not None:
            return self.viewport.ray_distance_past(o, u, reach, passable)
        return self.viewport.ray_distance(o, u, reach)

    def face_finish(self, face, placement=None) -> str:
        """What a face is made of, as the render sees it: ``"water"``,
        ``"glass"``, ``"metal"``, ``"gloss"``, ``"satin"`` or ``"matte"`` —
        the finish chosen for its material, else guessed from the
        material's name and picture (``core.finish``). A face with no paint
        of its own wears its object's. Since 0.6.6."""
        from core.finish import resolve
        from core.group import effective_material
        attrs = getattr(face, "attrs", None) or {}
        if not (attrs.get("mat") or attrs.get("texture") or attrs.get("color")):
            attrs = effective_material(placement) or {}
        name = attrs.get("mat")
        registry = getattr(self.scene, "materials", None) or {}
        mat = registry.get(name) if name else None
        tex = attrs.get("texture") or {}
        picture = str(tex.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1] or None
        op = attrs.get("opacity")
        return resolve(getattr(mat, "finish", None), name, picture,
                       None if op is None else float(op))

    def place_camera(self, eye, target) -> bool:
        """Put the camera of the view in front at ``eye`` looking at
        ``target`` (``(x, y, z)`` metres), keeping its lens. False when the
        two points coincide. Since 0.6.6."""
        from PySide6.QtGui import QVector3D
        ok = self.viewport.camera.place(QVector3D(*eye), QVector3D(*target))
        self.viewport.update()
        return bool(ok)

    # ---- Sheets ----------------------------------------------------------------
    def add_sheet_annotations(self, fn) -> None:
        """What an overlay draws on screen, for the SHEETS too: ``fn(scene,
        sheet)`` returns the items to print in a model-view frame, in
        WORLD points (metres), and the sheet projects them with the frame's
        own camera and draws them as vectors — crisp at any scale, in the
        print and in the PDF. It is asked each time a frame's overlay is
        worked out (an Update, an annotation switch), with that frame's
        scene applied: ask ``scene.entity_visible(group)`` and a layer the
        frame hides hides your items too.

        ``sheet`` gives ``scale_n`` (1:N; 0 for a perspective frame),
        ``text_mm`` (the frame's annotation text height) and
        ``paper(points)`` → ``[(x_mm, y_mm), …]``, where your points land.

        Items are dicts:

        - ``{"line": [p0, p1, …]}``: a polyline; ``width_mm`` (0.25),
          ``color`` (RGB 0–255).
        - ``{"text": "0+020", "at": p}``: ``toward`` (a second world
          point: the text runs from ``at`` toward it, turned so it is never
          upside down; none = level on the page), ``anchor`` (``"center"``
          or ``"start"``: the text begins at ``at``), ``size_mm``,
          ``bold`` (True), ``color``, ``background`` (RGB or None),
          ``background_opacity`` (0–100), and ``priority``: texts that
          have one give way where they would overlap, the LOWER number
          kept first.

        A provider that raises is logged once and removed."""
        win = self._window
        if not hasattr(win, "_ext_sheet_annots"):
            win._ext_sheet_annots = []
        win._ext_sheet_annots.append(fn)

    def world_to_pixels(self, points):
        """World points (metres; anything shaped ``(N, 3)``) → ``(px, py,
        in_front)`` NumPy arrays: one call for thousands of points, the same
        projection the viewport's own overlays use. Skip the points whose
        ``in_front`` is False (behind the camera)."""
        return self.viewport.world_to_pixels(points)

    def add_snap_provider(self, fn) -> None:
        """``fn(viewport, snap, px, py)`` → a ``SnapResult`` to use instead,
        or ``None`` to leave the engine's answer."""
        self.viewport._ext_snap_providers.append(fn)

    def add_snap_toggle(self, key: str, label: str, kinds, tip: str = ""):
        """A switch in Tools ▸ Inferences for this extension's own snap
        ``kinds`` (the ``kind`` of the ``SnapResult`` its provider returns):
        while it is off, those snaps are dropped. ``label`` and ``tip`` are
        shown as given. The same ``key`` again replaces the switch."""
        from core.snap import register_snap_toggle
        return register_snap_toggle(key, label, kinds, tip)

    def add_pickable(self, pick, on_select=None, delete=None) -> None:
        """Let the user SELECT this extension's own items with the Select
        tool and DELETE them with Supr (issue #205; moving comes later).

        ``pick(viewport, px, py)`` → an item id (any value) under that
        pixel, or ``None``. It is asked before the model's geometry, so an
        item drawn over the model wins the click. ``on_select(item_id)``
        is told what was selected, and ``on_select(None)`` when it is let
        go (a click elsewhere, Esc). ``delete(item_id)`` removes it — do
        it with :meth:`set_document_data`, so it is one undo step. After
        any change to the document the pick is dropped, so Supr never
        deletes by a stale id."""
        vp = self.viewport
        if not hasattr(vp, "_ext_pickables"):
            vp._ext_pickables = []
        vp._ext_pickables.append(
            {"key": self.key, "pick": pick, "on_select": on_select,
             "delete": delete})

    def release_pick(self) -> None:
        """Let go of this extension's selected item, without telling it
        back (it already knows): after it changed its own data, say."""
        vp = self.viewport
        pick = getattr(vp, "extension_pick", None)
        if pick is not None and pick[0]["key"] == self.key:
            vp.clear_extension_pick(notify=False)
            vp.update()

    # ---- Documents of the extension's own -----------------------------------------
    def add_file_opener(self, suffix: str, fn) -> None:
        """Documents ending in ``suffix`` (``".xyz"``) are the extension's:
        opened from Open Recent, the command line or a double-click (once
        the system associates the type with IngeTrazo), they go to
        ``fn(path)``, which returns True when it opened the document.

        Refused, with a warning logged, for one of the core's own suffixes
        (:data:`CORE_FILE_SUFFIXES` — ``.igz``, ``.dae``, ``.skp``, ``.dxf``,
        ``.dwg``, ``.obj``, ``.stl``, ``.glb``) or one an earlier extension
        already claimed: :meth:`views.main_window.MainWindow.open_path`
        consults ``file_openers`` before anything else, so a claim that
        went through would silently steal that suffix from its rightful
        reader instead of just failing to be read itself."""
        suffix = suffix.lower()
        if not suffix.startswith("."):
            suffix = "." + suffix
        if suffix in CORE_FILE_SUFFIXES:
            log.warning("extension %r may not claim %r: a core format",
                        self.key, suffix)
            return
        openers = self._window.file_openers
        if suffix in openers:
            log.warning("extension %r's claim on %r ignored: already "
                        "taken", self.key, suffix)
            return
        openers[suffix] = fn

    def enter_workspace(self, workspace) -> bool:
        """Show the extension's own document instead of the model, which is
        parked untouched — its scene, undo history, camera, file and saved
        state — until :meth:`leave_workspace`. Meanwhile New / Open / Save /
        Save As, the title, the unsaved-changes prompts and quitting go to
        ``workspace``, the model's autosave pauses, and only the tools in
        ``workspace.allowed_tools`` (None = all) can be picked.

        ``workspace`` provides ``scene``, ``history``, ``title()``,
        ``is_dirty()``, ``save()``, ``save_as()`` and ``confirm_leave()``;
        optionally ``new()``, ``open()``, ``allowed_tools``, ``camera`` and
        ``left()``. False when a workspace is shown already."""
        return self._window.enter_workspace(workspace)

    def leave_workspace(self) -> bool:
        """Back to the parked model; False when the workspace would not go
        (its user cancelled the unsaved-changes prompt)."""
        return self._window.leave_workspace()

    def workspace(self):
        """The workspace shown instead of the model, or None."""
        return self._window.workspace()



_EXTENSION_DOCK = None


def _extension_dock(title, window):
    """The tab of an extension's panel: the panel inside a frameless scroll
    area, so it can never widen the side area. The right-hand tabs share
    one dock area, so the widest panel's minimum was everyone's: the
    «Textures» extension's row of three buttons kept the whole side more
    than twice as wide, and no dragging could narrow it (a user's report
    with 16 extension tabs, 01-12). Narrower than its panel, the tab
    scrolls sideways instead; combo boxes ask for a few characters, as in
    the built-in trays. ``dock.widget()`` still answers the extension's
    own panel: extensions read it back that way."""
    global _EXTENSION_DOCK
    if _EXTENSION_DOCK is None:
        from PySide6.QtWidgets import QDockWidget, QFrame, QScrollArea

        class ExtensionDock(QDockWidget):
            def set_panel(self, panel) -> None:
                from views.tray import _let_narrow
                _let_narrow(panel)
                scroll = QScrollArea(self)
                scroll.setObjectName("extension_panel_scroll")
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.NoFrame)
                scroll.setWidget(panel)
                self._panel = panel
                self.setWidget(scroll)

            def widget(self):
                """The extension's panel, not the scroll area around it."""
                panel = getattr(self, "_panel", None)
                return panel if panel is not None else super().widget()

        _EXTENSION_DOCK = ExtensionDock
    return _EXTENSION_DOCK(title, window)
