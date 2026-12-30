# SPDX-License-Identifier: GPL-3.0-or-later
"""The host API: another extension (Visita virtual, for one) opens Render Studio's preview window as ITS OWN tool.

The window is the same one Render Studio shows (the live view, the style, light and material controls), but its buttons are the
host's: the ones that save a new scene, save the picture and render are hidden, and the host adds its own (for Visita virtual,
«Save the point's settings»). Render Studio publishes this contract; the host consumes it. See ``docs/host-api.md``.

    panel = app.window.extension_panels()["extension_render_studio"].widget().studio_panel()
    if getattr(panel, "host_api_version", 0) >= 1:
        session = panel.open_preview(host={"id": "my_ext", "title": "…", "actions": [{"id": "save", "label": "Save", "callback": cb}]})
    else:
        panel.open_preview()                       # Render Studio without it: the plain window

Everything here is plain Python (no Qt) but :func:`ask_save_changes`.
"""
from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

_log = logging.getLogger(__name__)

#: The version of this contract (an integer). A change that keeps what a host already uses working does not move it; one that
#: does not, moves it and the old behaviour goes on under the old number when it can. ``panel.host_api_version`` says it.
HOST_API_VERSION = 1

#: The buttons of the window a host may hide, by id. By default a host hides all of them (``hide=None``).
STANDARD_IDS = ("new_scene", "save_picture", "render", "render_menu", "expert", "copy", "final")
#: Why a session ended, as ``on_close(reason)`` gets it.
REASONS = ("saved", "discarded", "host", "replaced", "blender_lost")


@dataclass
class HostAction:
    """A button the host adds to the window's bar. ``callback(context)`` runs on a click. The ``primary`` one is the host's save:
    it is what «Save and close» runs. A callback that returns ``False`` says it could not do it: the window stays open.
    ``icon``: the key of one of Render Studio's icons (``"save"``, ``"undo"``…) or a ``QIcon``. ``closes``: close the window
    (restoring nothing: what the host saved is the host's) after a callback that did not return ``False``."""
    id: str
    label: str
    callback: Callable[["HostContext"], Any]
    icon: Any = "save"
    tooltip: str = ""
    primary: bool = False
    closes: bool = True


@dataclass
class HostSpec:
    """What a host asks of the window. Everything but ``id`` is optional; unknown keys of a dict are ignored (a newer host with an
    older Render Studio still works).

    ``hide``: ids of :data:`STANDARD_IDS` to hide (``None``: all of them). ``settings``: the point's Render Studio settings (format
    1) to put in the panel on opening (``None``: the panel as it is, which is what showing the host's scene has just set).
    ``confirm_close(context) -> "save" | "discard" | "cancel"`` (``True``: discard, ``False``: cancel, ``None``: discard) is asked
    when the window is closed by the user (X, Esc) with changes; without it they are dropped without asking.
    ``on_close(reason)`` tells the host the window is gone (:data:`REASONS`)."""
    id: str
    title: str = ""
    actions: list = field(default_factory=list)
    hide: Any = None
    settings: Any = None
    confirm_close: Any = None
    on_close: Any = None

    @classmethod
    def from_any(cls, raw) -> "HostSpec":
        if isinstance(raw, HostSpec):
            return raw
        if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
            raise ValueError("a host spec needs an id")
        actions = []
        for a in raw.get("actions") or ():
            if isinstance(a, HostAction):
                actions.append(a)
            elif isinstance(a, dict) and a.get("id") and callable(a.get("callback")):
                actions.append(HostAction(id=str(a["id"]), label=str(a.get("label") or a["id"]), callback=a["callback"],
                                          icon=a.get("icon", "save"), tooltip=str(a.get("tooltip") or ""),
                                          primary=bool(a.get("primary")), closes=bool(a.get("closes", True))))
        if actions and not any(a.primary for a in actions):
            actions[0].primary = True                  # (the first is the save, when none says so)
        hide = raw.get("hide")
        hide = tuple(h for h in hide if h in STANDARD_IDS) if hide is not None else None
        return cls(id=str(raw["id"]).strip(), title=str(raw.get("title") or ""), actions=actions, hide=hide,
                   settings=raw.get("settings"), confirm_close=raw.get("confirm_close"), on_close=raw.get("on_close"))

    def hidden(self) -> tuple:
        return STANDARD_IDS if self.hide is None else tuple(self.hide)


class HostContext:
    """What a host callback gets: the state of the window NOW, read from objects that already exist (no picture is made).

    ``camera()``: a copy of the camera the picture shows (never the live one) — the point's own camera as it was when the window
    opened while the navigation was not used, the new one after the user navigated. ``camera_changed``: it differs from the one at
    opening. ``settings()``: Render Studio's settings of the panel, cleaned, in the document format. ``scene_data()``: what a scene
    keeps of Render Studio (what ``core.scene_extras`` stores). ``dirty``: anything differs from opening (settings or camera).
    ``navigation``: the window's navigation is on. ``session``: the :class:`HostSession`."""

    def __init__(self, session: "HostSession"):
        self.session = session
        self.host_id = session.spec.id

    def camera(self):
        return self.session.current_camera()

    @property
    def camera_changed(self) -> bool:
        return self.session.camera_changed()

    def settings(self) -> dict:
        return self.session.current_settings()

    def scene_data(self) -> dict:
        return self.session.current_settings()

    @property
    def dirty(self) -> bool:
        return self.session.dirty

    @property
    def navigation(self) -> bool:
        return self.session.navigation

    @property
    def window(self):
        return self.session.window


def _same(a, b) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def camera_signature(cam) -> tuple:
    """What a camera is, as numbers, to tell whether it moved (the eye, where it looks, the lens)."""
    if cam is None:
        return ()
    try:
        eye, fwd = cam.eye(), cam.forward()
        values = [eye.x(), eye.y(), eye.z(), fwd.x(), fwd.y(), fwd.z(), float(cam.fov_deg), float(getattr(cam, "distance", 0.0))]
    except Exception:  # noqa: BLE001 - a stand-in camera
        values = [getattr(cam, k, 0.0) for k in ("yaw", "pitch", "distance", "fov_deg")]
    return tuple(round(float(v), 5) for v in values) + (bool(getattr(cam, "perspective", True)),)


def copy_camera(cam):
    """A camera that does not move with ``cam``."""
    try:
        return copy.deepcopy(cam)
    except Exception:  # noqa: BLE001 - a shallow copy with its own vectors
        out = copy.copy(cam)
        v = getattr(cam, "target", None)
        if v is not None:
            out.target = type(v)(v)
        return out


def put_camera(cam, source) -> None:
    """``cam`` (kept as an object: the 3D view and the live view hold it) takes the state of ``source``."""
    for key, value in copy_camera(source).__dict__.items():
        cam.__dict__[key] = value


class HostSession:
    """One opening of the window by a host. Made by ``panel.open_preview(host=…)``; the host keeps it.

    ``alive``; ``window``; ``spec``; ``dirty``; ``navigation``; ``context()``; ``save()`` (runs the primary action and closes);
    ``close(reason="host", restore=False)``; ``reset_view()`` (the camera of the opening); ``set_title(text)``; ``set_actions(list)``."""

    def __init__(self, panel, spec: HostSpec):
        self.panel, self.spec = panel, spec
        self.alive = True
        self.opened_settings: dict = {}
        self.opened_camera = None
        self.navigation = False                       # always off on opening: it is not remembered
        self._closing = False

    # -- state --------------------------------------------------------------------------------
    @property
    def window(self):
        return self.panel.window

    def context(self) -> HostContext:
        return HostContext(self)

    def current_settings(self) -> dict:
        from . import settings_store
        return settings_store.clean(self.panel.settings_dict())

    def current_camera(self):
        """The camera the picture shows (a copy); the opening one while it is still the same one."""
        now = self.panel.render_camera()
        if camera_signature(now) == camera_signature(self.opened_camera):
            return copy_camera(self.opened_camera)
        return copy_camera(now)

    def camera_changed(self) -> bool:
        return camera_signature(self.panel.render_camera()) != camera_signature(self.opened_camera)

    @property
    def dirty(self) -> bool:
        return self.camera_changed() or not _same(self.current_settings(), self.opened_settings)

    # -- what the host can do ------------------------------------------------------------------
    def save(self) -> bool:
        """Run the host's primary action (what «Save and close» means) and close. False when there is none or it refused."""
        for action in self.spec.actions:
            if action.primary:
                return self.run(action)
        return False

    def run(self, action: HostAction) -> bool:
        """A click on ``action``: its callback gets the context; unless it returned False (or raised) the window closes when the
        action says so. Returns whether it went through."""
        if not self.alive:
            return False
        try:
            result = action.callback(self.context())
        except Exception:  # noqa: BLE001 - a host's mistake never takes the window down
            _log.exception("host action %s failed", action.id)
            self.panel._set_status(f"«{action.label}» failed: the window stays open.")
            return False
        if result is False:
            return False
        if action.closes:
            self._end("saved", restore=False)
        return True

    def reset_view(self) -> None:
        self.panel.host_reset_view(self)

    def set_title(self, text: str) -> None:
        self.spec.title = str(text or "")
        win = self.window
        if self.alive and win is not None:
            win.set_host_title(self.spec.title)

    def set_actions(self, actions) -> None:
        self.spec.actions = HostSpec.from_any({"id": self.spec.id, "actions": actions}).actions
        if self.alive and self.window is not None:
            self.window.set_host(self)

    def close(self, reason: str = "host", restore: bool = False) -> None:
        """The host closes the window. ``restore``: put the settings and the camera of the opening back first."""
        self._end(reason if reason in REASONS else "host", restore=restore)

    # -- the user closing it (X, Esc) -----------------------------------------------------------
    def ask_close(self) -> bool:
        """The window is being closed by the user: True when it may go (it has been dealt with), False to keep it."""
        if self._closing or not self.alive:
            return True
        answer = "discard"
        if self.dirty and callable(self.spec.confirm_close):
            try:
                answer = self.spec.confirm_close(self.context())
            except Exception:  # noqa: BLE001
                _log.exception("host confirm_close failed")
                answer = "discard"
            answer = {True: "discard", False: "cancel", None: "discard"}.get(answer, answer)
        if answer == "cancel":
            return False
        if answer == "save":
            if not self.save():
                return False                           # the host refused: the window stays, the user decides again
            return True                                # (the action closed it: this close is the one in progress)
        self._end("discarded", restore=True, close_window=False)
        return True

    def _end(self, reason: str, restore: bool, close_window: bool = True) -> None:
        if not self.alive:
            return
        self._closing = True
        self.alive = False
        try:
            self.panel._host_ended(self, reason, restore=restore, close_window=close_window)
        finally:
            self._closing = False
            callback = self.spec.on_close
            if callable(callback):
                try:
                    callback(reason)
                except Exception:  # noqa: BLE001
                    _log.exception("host on_close failed")


def ask_save_changes(parent=None, name: str = "") -> str:
    """A reusable question for a host's ``confirm_close``: «Save the changes?» → ``"save"``, ``"discard"`` or ``"cancel"``."""
    from PySide6.QtWidgets import QMessageBox
    from .i18n import tr
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle(tr("Save the changes?"))
    box.setText(tr("Save the changes made in the preview?") if not name else tr("Save the changes of «{name}»?", name=name))
    save = box.addButton(tr("Save and close"), QMessageBox.AcceptRole)
    discard = box.addButton(tr("Discard"), QMessageBox.DestructiveRole)
    box.addButton(tr("Cancel"), QMessageBox.RejectRole)
    box.setDefaultButton(save)
    box.exec()
    clicked = box.clickedButton()
    return "save" if clicked is save else "discard" if clicked is discard else "cancel"
