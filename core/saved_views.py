# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Saved views — "Scenes": a named snapshot of the camera and of
the layer-visibility state, re-applied with one click.

A saved view never owns geometry; it is pure presentation state. Together
with layers it completes the '2D that emerges' workflow: "Plan view" =
top camera + parallel projection + only the plan layers on, stored as a
view and recalled instantly.

The camera snapshot is stored in the orbit camera's own terms (target /
distance / yaw / pitch), so capture → apply round-trips exactly. Importers
that carry eye/target/up cameras (e.g. .skp) convert once at import time.
"""
from __future__ import annotations

from core.history import Command, CommandRejected


class SavedView:
    """A named camera + layer-visibility snapshot."""

    def __init__(self, name: str, target=(0.0, 0.0, 0.0), distance: float = 20.0,
                 yaw: float = -0.7853981633974483, pitch: float = 0.5235987755982988,
                 fov_deg: float = 45.0, perspective: bool = True,
                 two_point: bool = False, hidden_layers=None, style=None, section=None,
                 georef=None, shadows=None, hidden_objects=None,
                 hidden_shown=None, folder=None, lens=None,
                 photo=None, extras=None) -> None:
        self.name = name
        #: The folder of the Scenes tab the scene is filed under, or
        #: ``None`` at the top (core.scene_folders, #1158). Only organises
        #: the list: nothing of the view depends on it.
        self.folder = folder or None
        self.target = tuple(target)
        self.distance = float(distance)
        self.yaw = float(yaw)
        self.pitch = float(pitch)
        self.fov_deg = float(fov_deg)
        self.perspective = bool(perspective)
        #: Two-point perspective (verticals kept vertical).
        self.two_point = bool(two_point)
        #: Layer NAMES hidden in this view. Every other layer shows — a layer
        #: created after the view was saved defaults to visible.
        self.hidden_layers = list(hidden_layers or [])
        #: Display-style snapshot (core.style.Style.to_dict()) or ``None`` —
        #: a scene remembers the style it was saved with.
        self.style = dict(style) if style else None
        #: Section state (scenes remember it): the ACTIVE plane's
        #: uid (or None = no cut) + the two visibility toggles. ``None``
        #: entirely = a view loaded from a document older than sections,
        #: which is left alone on recall. A view captured with NO planes in
        #: the model still records {"active": None}: "Active Section
        #: Planes" is saved per scene by default, so a plan or
        #: elevation scene made BEFORE any cut switches the cut OFF when
        #: recalled — every scene stands on its own (Marco, 2026-09-02).
        self.section = dict(section) if section else None
        #: Geographic reference layers shown in this view: the flat base
        #: map, the 3D terrain and the photogrammetric survey. In a .skp
        #: those are groups on their own layers, so a scene hides or shows
        #: them like anything else; here they hang off the scene as display
        #: objects, so the view records their visibility explicitly — a
        #: plan scene taken WITH the map and a detail scene taken WITHOUT it
        #: must each come back (and render on a sheet) as they were made
        #: (Marco, 2026-09-14). ``None`` = a view from a document older than
        #: this field, left alone on recall.
        self.georef = dict(georef) if georef else None
        #: Shadow settings snapshot (core.sun.ShadowSettings.to_dict()):
        #: on/off, date, time, darkness. Scenes save "Shadow Settings"
        #: too — a 3D captured with shadows renders its sheet
        #: frame with shadows, one captured without renders without (Marco,
        #: 2026-09-14). ``None`` = a view from before this field, hands-off.
        self.shadows = dict(shadows) if shadows else None
        #: The objects (group uids) hidden when the scene was saved —
        #: scenes remember "Hidden Objects" (Rafael, 2026-09-16:
        #: «una escena en donde esto esté oculto»). ``None`` = a view from
        #: before this field, hands-off; a list, even empty, is applied.
        self.hidden_objects = (list(hidden_objects)
                               if hidden_objects is not None else None)
        #: View ▸ Hidden Objects / Hidden Geometry as the scene was saved
        #: (``{"objects": bool, "geometry": bool}``); scenes keep
        #: both. ``None`` = hands-off.
        self.hidden_shown = dict(hidden_shown) if hidden_shown else None
        #: The camera's lens beyond the field of view — frame shift, roll,
        #: clipping, frame shape (``OrbitCamera.lens_dict``). ``{}`` is an
        #: ordinary lens, and recalling it takes off whatever lens the view
        #: had before: every scene stands on its own, like sections.
        self.lens = dict(lens) if lens else {}
        #: Camera ▸ Camera from Photo: the photo this scene was matched to
        #: and the lines laid over it (:class:`core.photo_match.PhotoMatch`),
        #: or ``None``. Showing the scene shows the photo behind the model
        #: until the camera moves.
        self.photo = photo
        #: What extensions keep per scene, ``{extension key: dict}``
        #: (:mod:`core.scene_extras`). A key is only ever replaced by its own
        #: extension, so the data of one that is not installed survives.
        self.extras = {k: dict(v) for k, v in (extras or {}).items()
                       if isinstance(v, dict)}

    # ---- Snapshot / recall ---------------------------------------------------
    @classmethod
    def capture(cls, name: str, scene, camera, style=None) -> "SavedView":
        """Snapshot the live camera and the current layer visibility.
        ``style``: the one the view shows when it has its own (one of
        several views); else the scene's."""
        if style is None:
            style = getattr(scene, "display_style", None)
        t = camera.target
        from core import scene_extras
        return cls(name, target=(t.x(), t.y(), t.z()),
                   extras=scene_extras.capture(scene, camera),
                   distance=camera.distance, yaw=camera.yaw,
                   pitch=camera.pitch, fov_deg=camera.fov_deg,
                   perspective=camera.perspective,
                   two_point=bool(getattr(camera, "two_point", False)),
                   lens=(camera.lens_dict()
                         if hasattr(camera, "lens_dict") else None),
                   hidden_layers=[ly.name for ly in scene.layers
                                  if not ly.visible],
                   style=style.to_dict() if style else None,
                   section=section_state(scene),
                   georef=georef_state(scene),
                   shadows=(scene.shadows.to_dict()
                            if getattr(scene, "shadows", None) is not None
                            else None),
                   hidden_objects=[uid for uid, g in
                                   scene.groups_by_uid().items() if g.hidden],
                   hidden_shown={
                       "objects": _ghosts_shown(scene),
                       "geometry": bool(getattr(scene, "show_hidden_geometry",
                                                False))})

    def take_camera(self, camera) -> None:
        """Keep ``camera`` as this scene's camera — and nothing else: the
        layers, style, section and hidden objects it remembers stay as they
        are (Camera Settings editing a scene)."""
        t = camera.target
        self.target = (t.x(), t.y(), t.z())
        self.distance = float(camera.distance)
        self.yaw = float(camera.yaw)
        self.pitch = float(camera.pitch)
        self.fov_deg = float(camera.fov_deg)
        self.perspective = bool(camera.perspective)
        self.two_point = bool(getattr(camera, "two_point", False))
        if hasattr(camera, "lens_dict"):
            self.lens = camera.lens_dict()

    def recapture(self, scene, camera, style=None) -> None:
        """Update this view in place from the live state (keeps the name
        and the folder). ``style``: as in :meth:`capture`."""
        fresh = SavedView.capture(self.name, scene, camera, style)
        fresh.folder = self.folder
        # A photo scene stays one: Update keeps the photo and its lines.
        fresh.photo = self.photo
        # An extension that is not here keeps what it had; the ones that are
        # say it afresh.
        fresh.extras = {**self.extras, **fresh.extras}
        self.__dict__.update(fresh.__dict__)

    def apply(self, scene, camera, put_style=None) -> None:
        """Recall the view: camera first, then the layer-visibility state.
        The caller bumps ``scene.version`` / repaints (tray convention).
        ``put_style``: where the style goes, for a view with its own (one
        of several views); else it becomes the scene's."""
        self.apply_camera(camera)
        self.apply_state(scene, put_style)

    def apply_camera(self, camera) -> None:
        """Only the camera, its lens included (a scene transition glides it
        there first)."""
        from PySide6.QtGui import QVector3D
        if getattr(camera, "lock_parts", None):
            # Part of the view locked (#1772): a scene would move it by
            # halves (zoomed, but not turned); it stays where it is.
            return
        camera.target = QVector3D(*self.target)
        camera.distance = self.distance
        camera.yaw = self.yaw
        camera.pitch = self.pitch
        camera.fov_deg = self.fov_deg
        camera.perspective = self.perspective
        camera.two_point = self.two_point
        if hasattr(camera, "apply_lens"):
            camera.apply_lens(self.lens)

    def apply_state(self, scene, put_style=None) -> None:
        """Everything but the camera: layers, style, section, geographic
        layers, shadows, hidden objects. ``put_style`` as in :meth:`apply`."""
        hidden = set(self.hidden_layers)
        for ly in scene.layers:
            ly.visible = ly.name not in hidden
        if self.style:
            from core.style import Style
            style = Style.from_dict(self.style)
            if put_style is not None:
                put_style(style)
            else:
                scene.display_style = style
        if self.section is not None:
            uid = self.section.get("active")
            target = None
            for sp in getattr(scene, "section_planes", []):
                if sp.uid == uid:
                    target = sp
                    break
            scene.set_active_section(target)
            # Each group's own cut (#1776), when the scene was made with
            # them in mind; an older scene leaves the groups' cuts alone.
            group_cuts = self.section.get("group_cuts")
            if isinstance(group_cuts, list):
                on = set(group_cuts)
                for sp in getattr(scene, "section_planes", []):
                    if getattr(sp, "owner", None) is not None:
                        sp.active = sp.uid in on
            scene.show_section_planes = bool(
                self.section.get("planes_shown", True))
            scene.show_section_cuts = bool(
                self.section.get("cuts_shown", True))
            # The section box the scene was made with cuts again, by uid
            # as the plane; a scene made without one (or before boxes)
            # leaves every box in the model, none cutting.
            if hasattr(scene, "set_active_section_box"):
                uid = self.section.get("box")
                scene.set_active_section_box(next(
                    (b for b in scene.section_boxes if b.uid == uid), None))
        if self.georef is not None:
            for key, obj in georef_objects(scene):
                if obj is not None and key in self.georef:
                    obj.visible = bool(self.georef[key])
        if self.shadows is not None and getattr(scene, "shadows", None) is not None:
            apply_shadow_state(scene, self.shadows)
        if self.hidden_objects is not None:
            hidden = set(self.hidden_objects)
            for uid, g in scene.groups_by_uid().items():
                g.hidden = uid in hidden
        if self.hidden_shown is not None:
            scene.show_hidden_objects = bool(self.hidden_shown.get("objects"))
            scene.show_hidden_geometry = bool(self.hidden_shown.get("geometry"))
        from core.modeling_style import apply_modeling_visibility
        apply_modeling_visibility(scene)

    # ---- Serialisation (.igz) ------------------------------------------------
    def to_dict(self) -> dict:
        entry: dict = {
            "name": self.name,
            "target": [self.target[0], self.target[1], self.target[2]],
            "distance": self.distance,
            "yaw": self.yaw,
            "pitch": self.pitch,
        }
        if self.fov_deg != 45.0:
            entry["fov"] = self.fov_deg
        if not self.perspective:
            entry["parallel"] = True
        if self.two_point:
            entry["two_point"] = True
        if self.lens:
            entry["lens"] = dict(self.lens)
        if self.hidden_layers:
            entry["hidden_layers"] = list(self.hidden_layers)
        if self.style:
            entry["style"] = dict(self.style)
        if self.section is not None:
            entry["section"] = dict(self.section)
        if self.georef is not None:
            entry["georef"] = dict(self.georef)
        if self.shadows is not None:
            entry["shadows"] = dict(self.shadows)
        if self.hidden_objects is not None:
            entry["hidden_objects"] = list(self.hidden_objects)
        if self.hidden_shown is not None:
            entry["hidden_shown"] = dict(self.hidden_shown)
        if self.folder:
            entry["folder"] = self.folder
        if self.photo is not None:
            entry["photo"] = self.photo.to_dict()
        if self.extras:
            entry["extras"] = {k: dict(v) for k, v in self.extras.items()}
        return entry

    @classmethod
    def from_dict(cls, raw: dict) -> "SavedView":
        t = raw.get("target") or [0.0, 0.0, 0.0]
        return cls(raw.get("name", "Scene"),
                   target=(t[0], t[1], t[2]),
                   distance=raw.get("distance", 20.0),
                   yaw=raw.get("yaw", -0.7853981633974483),
                   pitch=raw.get("pitch", 0.5235987755982988),
                   fov_deg=raw.get("fov", 45.0),
                   perspective=not raw.get("parallel", False),
                   two_point=bool(raw.get("two_point", False)),
                   hidden_layers=raw.get("hidden_layers"),
                   style=raw.get("style"),
                   section=raw.get("section"),
                   georef=raw.get("georef"),
                   shadows=raw.get("shadows"),
                   hidden_objects=raw.get("hidden_objects"),
                   hidden_shown=raw.get("hidden_shown"),
                   folder=(raw.get("folder")
                           if isinstance(raw.get("folder"), str) else None),
                   lens=(raw.get("lens")
                         if isinstance(raw.get("lens"), dict) else None),
                   photo=_photo_from(raw.get("photo")),
                   extras=(raw.get("extras")
                           if isinstance(raw.get("extras"), dict) else None))

    # ---- The camera alone (Camera from Photo's undo) -------------------------
    def camera_state(self) -> dict:
        """The scene's camera as a value."""
        return {"target": tuple(self.target), "distance": self.distance,
                "yaw": self.yaw, "pitch": self.pitch,
                "fov_deg": self.fov_deg, "perspective": self.perspective,
                "two_point": self.two_point, "lens": dict(self.lens)}

    def set_camera_state(self, state: dict) -> None:
        for k, v in state.items():
            setattr(self, k, dict(v) if k == "lens" else
                    tuple(v) if k == "target" else v)


def _photo_from(raw):
    if raw is None:
        return None
    from core.photo_match import PhotoMatch
    return PhotoMatch.from_dict(raw)


class PhotoCalibrationCommand(Command):
    """The lines of a photo scene moved (Camera ▸ Camera from Photo): its
    calibration and the camera it gives, as one undo step."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, view, before_photo: dict, after_photo: dict,
                 before_camera: dict, after_camera: dict) -> None:
        self.view = view
        self.before = (dict(before_photo), dict(before_camera))
        self.after = (dict(after_photo), dict(after_camera))

    def _put(self, scene, state) -> None:
        from core.photo_match import PhotoMatch
        photo, camera = state
        self.view.photo = PhotoMatch.from_dict(photo)
        self.view.set_camera_state(camera)
        scene.version += 1

    def do(self, scene) -> None:
        self._put(scene, self.after)

    def undo(self, scene) -> None:
        self._put(scene, self.before)


def apply_shadow_state(scene, raw: dict) -> None:
    """Put a shadow snapshot back onto ``scene.shadows`` IN PLACE — the
    panel, the menu and the viewport all hold that one object."""
    from core.sun import ShadowSettings
    fresh = ShadowSettings.from_dict(raw)
    scene.shadows.__dict__.update(fresh.__dict__)


def georef_objects(scene) -> list[tuple[str, object]]:
    """The scene's geographic display objects as ``(key, obj_or_None)``:
    the flat base map (``"map"``), the 3D terrain and the survey mesh."""
    return [("map", getattr(scene, "tile_layer", None)),
            ("terrain", getattr(scene, "terrain", None)),
            ("survey", getattr(scene, "photo_mesh", None))]


def section_state(scene) -> dict:
    """What a scene keeps of the sections: the active plane, the two
    View switches and, when one cuts, the section box (its uid)."""
    state = {
        "active": (scene.active_section().uid
                   if scene.active_section() else None),
        "planes_shown": getattr(scene, "show_section_planes", True),
        "cuts_shown": getattr(scene, "show_section_cuts", True),
    }
    active_box = getattr(scene, "active_section_box", None)
    box = active_box() if callable(active_box) else None
    if box is not None:
        state["box"] = box.uid
    group_cuts = _group_cut_uids(scene)
    if group_cuts is not None:
        state["group_cuts"] = group_cuts
    return state


def _group_cut_uids(scene):
    """The uids of the groups' planes that cut (#1776) — ``None`` when no
    plane belongs to a group, so a scene of a model without them is
    written as it always was."""
    planes = [sp for sp in getattr(scene, "section_planes", None) or ()
              if getattr(sp, "owner", None) is not None]
    if not planes:
        return None
    return [sp.uid for sp in planes if sp.active]


def shown_state(scene) -> tuple:
    """Everything a recalled view can change besides the camera, as a value
    to compare: layer visibility, style, section, geographic layers,
    shadows, hidden objects. A recall that leaves it equal moved the camera
    only, and the caches keyed on ``scene.version`` (every edge and profile
    of the model, re-synced) have nothing to rebuild."""
    style = getattr(scene, "display_style", None)
    shadows = getattr(scene, "shadows", None)
    section = (scene.active_section()
               if hasattr(scene, "active_section") else None)
    active_box = getattr(scene, "active_section_box", None)
    box = active_box() if callable(active_box) else None
    return (tuple((ly.name, ly.visible) for ly in scene.layers),
            style.to_dict() if style is not None else None,
            getattr(section, "uid", None),
            tuple(_group_cut_uids(scene) or ()),
            getattr(box, "uid", None),
            getattr(scene, "show_section_planes", None),
            getattr(scene, "show_section_cuts", None),
            tuple(sorted(georef_state(scene).items())),
            shadows.to_dict() if shadows is not None else None,
            tuple(sorted(uid for uid, g in scene.groups_by_uid().items()
                         if getattr(g, "hidden", False))),
            getattr(scene, "show_hidden_objects", None),
            getattr(scene, "show_hidden_geometry", None))


def visibility_sig(scene) -> tuple:
    """Layer visibility + map / terrain objects + hidden objects (and the
    «show hidden objects» switch) as a hashable value to compare: what a
    scene recall can change WITHOUT bumping ``scene.version``.

    The composer applies a frame's scene transiently
    (:meth:`views.composer.ComposerWindow._with_frame_camera`) and
    restores the live state after, so the swap never bumps the version —
    and the caches keyed on it (the viewport's pick index, the composer's
    shared geometry) go stale across it (#1450: a copied frame came back
    with the ORIGINAL portal's layers on export). Face-level hides go
    through history and bump the version, so they need no place here;
    style, section and shadows do not change which faces exist — but a
    group's own cut does (#1776): which groups are cut, and where."""
    by_uid = getattr(scene, "groups_by_uid", None)
    hidden = (frozenset(uid for uid, g in by_uid().items()
                        if getattr(g, "hidden", False))
              if callable(by_uid) else frozenset())
    return (tuple((ly.name, bool(ly.visible))
                  for ly in getattr(scene, "layers", []) or []),
            tuple(bool(getattr(obj, "visible", True))
                  for _k, obj in georef_objects(scene)
                  if obj is not None),
            hidden,
            bool(getattr(scene, "show_hidden_objects", False)),
            _group_cut_sig(scene))


def _group_cut_sig(scene) -> tuple:
    """:func:`core.section.group_cut_signature`, ``()`` while no plane
    belongs to a group (nearly every model: nothing to walk)."""
    if not any(getattr(sp, "owner", None) is not None
               for sp in getattr(scene, "section_planes", None) or ()):
        return ()
    from core.section import group_cut_signature
    return group_cut_signature(scene)


def georef_state(scene) -> dict:
    """Visibility of the geographic layers right now — a missing object
    counts as hidden, so a scene made before any base map existed recalls
    with the map OFF (every scene stands on its own, like sections)."""
    return {key: bool(obj is not None and getattr(obj, "visible", False))
            for key, obj in georef_objects(scene)}


def from_lookat(name: str, eye, target, up, fov_deg: float = 45.0,
                perspective: bool = True, ortho_height: float | None = None,
                hidden_layers=None) -> SavedView:
    """A :class:`SavedView` from an eye/target/up camera (importer entry).

    ``eye``/``target``/``up`` are (x, y, z) metres, Z-up. The orbit camera
    derives its screen-up from the world Z axis, so only the LOOK direction
    survives the conversion exactly; for a straight-down view (plan), the
    stored ``up`` becomes the yaw (screen rotation) instead — that keeps
    "north up" plans north-up. For a parallel view, ``ortho_height``
    (visible height in metres) sets the framing distance.
    """
    import math
    dx = eye[0] - target[0]
    dy = eye[1] - target[1]
    dz = eye[2] - target[2]
    distance = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
    pitch = math.asin(max(-1.0, min(1.0, dz / distance)))
    limit = math.radians(89.0)
    if abs(pitch) < limit - 1e-6:
        yaw = math.atan2(dy, dx)
    else:
        # Looking straight up/down: the horizontal direction is degenerate —
        # recover the screen rotation from the stored up vector (at the pole
        # the orbit camera's screen-up is −(cos yaw, sin yaw)).
        yaw = math.atan2(-up[1], -up[0]) if (up[0] or up[1]) \
            else math.radians(-90.0)
    pitch = max(-limit, min(limit, pitch))
    if not perspective and ortho_height and ortho_height > 0:
        # The orbit camera sizes its parallel frustum from distance·tan(fov/2):
        # pick the distance that reproduces the stored visible height.
        distance = (ortho_height / 2.0) / math.tan(math.radians(fov_deg) / 2.0)
    return SavedView(name, target=tuple(target), distance=distance, yaw=yaw,
                     pitch=pitch, fov_deg=fov_deg, perspective=perspective,
                     hidden_layers=hidden_layers)


class RenameSceneCommand(Command):
    """A scene's new name, and the sheet views that show it along with it
    (``core.outliner.rename_scene``). A name refused there is no step."""

    keeps_paint = True

    def __init__(self, view, name: str) -> None:
        self.view = view
        self.name = name
        self._prev = None
        self._frames: list = []

    def do(self, scene) -> None:
        from core.outliner import frames_showing, rename_scene
        prev = self.view.name
        frames = [frame for _comp, frame in frames_showing(scene, prev)]
        if not rename_scene(scene, self.view, self.name):
            raise CommandRejected(self.name)
        self._prev, self._frames = prev, frames
        scene.version += 1

    def undo(self, scene) -> None:
        self.view.name = self._prev
        for frame in self._frames:
            frame.view_key = f"scene:{self._prev}"
        scene.version += 1


class MoveSceneCommand(Command):
    """A scene to another place in the list: the order of the list is the
    order of the scene tabs and the panel, and what the document saves."""

    keeps_paint = True

    def __init__(self, view, index: int) -> None:
        self.view = view
        self.index = int(index)
        self._from = None

    def do(self, scene) -> None:
        views = scene.saved_views
        if self.view not in views or self.index == views.index(self.view):
            raise CommandRejected(self.view.name)
        self._from = views.index(self.view)
        views.remove(self.view)
        views.insert(self.index, self.view)
        scene.version += 1

    def undo(self, scene) -> None:
        scene.saved_views.remove(self.view)
        scene.saved_views.insert(self._from, self.view)
        scene.version += 1


def _ghosts_shown(scene) -> bool:
    """Hidden Objects as the user set it, not the live-cut tools' passing
    ghosts (core/live_cut.py)."""
    from core.live_cut import ghosts_shown
    return ghosts_shown(scene)
