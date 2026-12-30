# SPDX-License-Identifier: GPL-3.0-or-later
"""Toolbar access to the shared hinge and dynamic-component interaction path."""
from PySide6.QtCore import Qt

from core.i18n import tr
from tools.base import Tool
from views.interact import path_at, start


class InteractTool(Tool):
    name = "Interact"
    description = "Click a dynamic component to run its action; Esc cancels the animation."
    uses_snap = False

    def __init__(self):
        self.interaction = None

    def on_activate(self, viewport):
        viewport.flash_status(tr("Click a dynamic component to interact"))

    def on_deactivate(self, viewport):
        if self.interaction:
            self.interaction.finish()
        viewport.unsetCursor()
        viewport.set_hover(None)

    def on_hover(self, ctx):
        target = path_at(ctx.viewport, ctx.screen.x(), ctx.screen.y())
        ctx.viewport.setCursor(Qt.PointingHandCursor if target else Qt.ArrowCursor)

    def on_click(self, ctx):
        if self.interaction:
            self.interaction.finish()
        viewport = ctx.viewport
        target = path_at(viewport, ctx.screen.x(), ctx.screen.y())
        if target is None:
            ctx.viewport.flash_status(tr("This part has no click action"))
            return
        def commit(command):
            if not viewport.history.execute(command):
                raise ValueError(viewport.history.last_error or
                                 viewport.history.last_rejected or "?")
            viewport.notify_scene_changed()
            viewport.update()

        try:
            self.interaction, click = start(viewport, target, commit)
            if click is not None:
                if click.problems:
                    viewport.flash_status(tr("Component action failed: {error}",
                                             error="; ".join(click.problems)), 6000)
                for which in click.scenes:
                    self._show_scene(viewport, which)
        except (ValueError, RuntimeError) as exc:
            ctx.viewport.flash_status(tr("Component action failed: {error}", error=str(exc)), 6000)

    @staticmethod
    def _show_scene(viewport, which):
        views = list(viewport.scene.saved_views or ())
        text = str(which).strip()
        index = next((i for i, view in enumerate(views)
                      if view.name.lower() == text.lower()), None)
        if index is None:
            try:
                index = int(float(text)) - 1
            except (ValueError, OverflowError):
                return
        if 0 <= index < len(views):
            tray = getattr(viewport.window(), "tray", None)
            if tray is not None:
                tray.scenes.show_view(views[index])

    def on_cancel(self, viewport):
        if self.interaction:
            self.interaction.finish(False)
        viewport.set_hover(None)
