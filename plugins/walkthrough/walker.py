# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The walk itself: an interactive session over the 3D view that moves the
engineer through the model and keeps the camera behind him.

Everything here only READS the model. The figure is a mesh overlay, the
help and the map are painter overlays and the camera is put back as it
was when the walk ends: no undo step, nothing saved, the scene untouched.

Physics are rays against the model's visible faces (``app.cast_ray``, the
picking index — the Rust engine's when it is on), a handful a frame:

- one down from a little over his knees finds the floor: a rise of up to
  :data:`STEP_UP` (a stair) is climbed, a drop of up to :data:`STEP_DOWN`
  is followed, anything more and he falls under gravity;
- his body is solid: rays ahead at knee, waist, chest and head height
  across his shoulders, rays down in front of him (a table top, a bench,
  a low beam) and two to the sides keep him :data:`RADIUS` from things;
  blocked, he slides along them — only E held takes him through;
- one from his head back to the camera pulls the camera in front of a
  wall instead of through it;
- walking into a ladder, plumb or leaning away from him (rungs ahead, thin
  and evenly spaced with open space between, a column of rays tells) he
  climbs it: forward is up, back is down, Space lets go; at the top he
  steps onto the floor there, at the bottom onto the floor again;
- pushing for a moment against a pole (a flagpole, a lamp post: thin, free
  all round, taller than him, plumb) he climbs it: forward is up, back is
  down, left and right go round it, Space lets go;
- C, looking at a bench (a level top at seat height ahead, open above):
  he walks there, turns his back to it and sits on its edge;
- E held: a wall or a door ahead no thicker than :data:`THROUGH`, with
  floor beyond, does not stop him.

The 2D engineer of the model (the scale figure) is where he starts: it is
hidden for the walk — a passing show/hide, not an edit — and back after.
"""
from __future__ import annotations

import math
import time

import numpy as np

from .engineer import (CLIMB, POLE, SIT_BACK, RUN as RUN_GAIT, WALK as WALK_GAIT, Engineer,
                       air_pose, bone_matrices, climb_pose, gait_pose,
                       hands_held, idle_pose, mix, pole_pose, sit_pose,
                       PLAN_SHEET, gesture_length, gesture_pose, sole_height)

WALK = 1.3            # m/s (the captured walk: 1.2)
RUN = 3.5             # m/s
ACCEL = 9.0           # m/s² to reach the speed asked
DECEL = 12.0          # m/s² to stop
TURN = 10.0           # rad/s: how fast he turns to the way he goes
GRAVITY = 9.81
JUMP = 4.0            # m/s upwards: about 0.8 m high
RADIUS = 0.30         # how close he comes to a wall
STEP_UP = 0.35        # the highest rise he steps onto (a stair, a kerb)
STEPS_UP = 0.50       # two of them, within a stride
STEP_DOWN = 0.40      # the deepest drop he steps down without falling
KNEE = STEP_UP + 0.03  # the low wall ray: what it passes over is a step
CHEST = 1.25          # the high wall ray: a table's top, a window sill
HEAD = 1.72           # his hard hat's top: a beam lower than this stops him
#: Where across his shoulders the rays ahead start (metres from his middle).
BODY_SIDES = (0.0, 0.12, -0.12, 0.22, -0.22)
EYE = 1.55            # what the camera looks at, over his feet
SIT_TIME = 0.9        # s to sit down or stand up
FALL_LIMIT = 200.0    # fallen this far below where he started: back there
#: Through: with E held he goes through walls, closed doors and furniture
#: up to this thick, onto the floor beyond; a thicker mass stops him.
THROUGH = 0.80
#: A seat (C, looking at it): its top this high over his floor, within
#: SEAT_LOOK ahead of him and SEAT_CONE either side of where he looks.
SEAT_RANGE = (0.30, 0.68)
SEAT_LOOK = 1.8
SEAT_CONE = 1.05
#: Between the slats of a seat: a gap up to this wide does not end it.
SLAT_GAP = 0.08
#: A cat ladder: rungs at most this thick, this far apart (centre to
#: centre), at least LADDER_RUNGS of them in the column of rays ahead.
RUNG_THICK = 0.08
RUNG_GAP = (0.18, 0.46)
LADDER_RUNGS = 3
LADDER_LOOK = 0.9     # how far ahead of his feet the rays look for rungs
LADDER_LEAN = 0.42    # metres it may lean away per metre up
#: Its rungs may be this much to a side of him: he moves over to its middle.
LADDER_ASIDE = (0.0, 0.10, -0.10, 0.20, -0.20, 0.30, -0.30)
MOUNT_TIME = 0.45     # s from its top onto the floor there, at least
GRAB_TIME = 0.28      # s to take hold of it: over to its middle, square to it
LADDER_SCAN = 0.25    # s between looks at it as he climbs (a column of rays)
LADDER_RAYS = np.arange(-0.10, 2.40, 0.02)   # their heights over his feet
#: Climbing: as fast as the captured climb goes up; his hands on the rungs.
CLIMB_SPEED = CLIMB["rise"] / CLIMB["period"] if CLIMB else 0.0
CLIMB_GAP = (CLIMB["reach"] + 0.03) if CLIMB else 0.35
#: A pole: half as wide as this, met this near ahead of him and this much to
#: a side, with nothing beside it; pushed against for POLE_PUSH seconds.
POLE_RADIUS = (0.012, 0.12)
POLE_LOOK = 0.70      # a lamp post's wide foot keeps him from its shaft
POLE_ASIDE = 0.13
POLE_PUSH = 0.45
POLE_TURN = 1.6       # rad/s round it
POLE_SPEED = POLE["rise"] / POLE["period"]
#: One cycle (two steps) covers this much ground walking and running: the
#: figure's own strides, so the feet keep up with the floor instead of
#: skating over it.
CYCLE_WALK = WALK_GAIT["stride"]
CYCLE_RUN = RUN_GAIT["stride"]

# Qt key codes (Qt.Key_*), kept as plain numbers so the module imports
# without Qt for the pure tests.
K_W, K_A, K_S, K_D = 0x57, 0x41, 0x53, 0x44
K_UP, K_LEFT, K_DOWN, K_RIGHT = 0x01000013, 0x01000012, 0x01000015, 0x01000014
#: His gestures, by key: greeting, and looking at a drawing and pointing.
K_G, K_P = 0x47, 0x50
GESTURES = {K_G: "greet", K_P: "plan"}
GESTURE_FADE = 0.35   # s into a gesture and out of it
K_SHIFT, K_SPACE, K_C, K_E, K_F, K_H = (0x01000020, 0x20, 0x43, 0x45, 0x46,
                                         0x48)
#: How far in front of him a door with a hinge may be to open it (F).
DOOR_REACH = 1.6
_DIRS = {K_W: "f", K_UP: "f", K_S: "b", K_DOWN: "b",
         K_A: "l", K_LEFT: "l", K_D: "r", K_RIGHT: "r"}


def _angle_to(a, b):
    """The signed shortest turn from angle ``a`` to ``b``."""
    return (b - a + math.pi) % (2.0 * math.pi) - math.pi


class Walk:
    """One walk: the engineer, his physics, the camera and the overlays.
    Also the session's handler (``on_frame``, ``on_key``…)."""

    _engineer = None          # the figure's parts, built once per process

    def __init__(self, app, texts, minimap=None, on_change=None) -> None:
        self.app = app
        self.t = texts
        self.minimap = minimap
        self.on_change = on_change
        if Walk._engineer is None:
            Walk._engineer = Engineer()
        self.figure = Walk._engineer
        self.session = None
        self.keys: set = set()
        self.pos = np.zeros(3)
        self.start_pos = np.zeros(3)
        self.heading = 0.0
        self.move_dir = np.array([1.0, 0.0])
        self.speed = 0.0           # the speed he is going at
        self.anim_speed = 0.0      # what the legs show (0 against a wall)
        self.vz = 0.0
        self.on_ground = True
        self.seated = False
        self.seat = 0.0
        self.sit_w = 0.0
        self.air_w = 0.0
        self.phase = 0.0
        self.clock = 0.0
        self.climb = None          # on a ladder: its direction (unit, ahead)
        self._doors = []           # the doors opened (F), to shut at the end
        self._doors_scene = None
        self._swing = None
        self.to_seat = None        # on the way to a seat (C): where and how
        self._passage = None       # E: (from, direction, length) through a wall
        self.pad_move = (0.0, 0.0)  # the left stick: (forward, right)
        self.pad_look = (0.0, 0.0)  # the right stick: (right, up)
        self.pad_run = False       # L3 clicked: running until the stick rests
        self._passable = None      # the faces the rays go through (water)
        self._hidden_figure = None # the 2D engineer hidden for the walk
        self.help_until = 0.0      # the keys' box shows until this clock
        self.help_pinned = False   # H: shown until H again
        self._water_memo = {}
        self.draw_z = 0.0          # his body's height: the feet's, eased
        self.climb_phase = 0.0
        self._ladder_t = -1.0      # when the rays last looked for one
        self.pole = None           # on a pole: {"axis", "radius"}
        self.pole_w = 0.0          # how much of him is on it (or on a
        #                            ladder), eased
        self._holding = None       # how he holds it: the pose to ease out of
        self.gesture = None        # (which, seconds into it), standing still
        self._next_gesture = None
        self.gesture_w = 0.0       # how much of him is in it, eased
        self._steep = False        # steeper ahead than a common stair
        self.lean = 0.0            # the ladder's, metres per metre up
        self._line = None          # the ladder he is on: where seen from, how
        #                            far, its rungs' heights, its lean
        self._grab = None          # taking hold: from, to (x, y, heading), how far
        self._was_on = None        # the ladder he came down: where, facing
        self._keys_off = False     # down at a foot: still until the keys rest
        self._mount = None         # from its top to the floor: from, to, how far
        self._pole_t = -1.0        # when the rays last looked for one
        self._pole_seen = None     # the one he pushes against: (pole, since)
        self.cam_yaw = 0.0
        self.cam_pitch = 0.30
        self.cam_dist = 3.6        # what the wheel asks
        self.cam_eff = 3.6         # what the walls allow
        self.eye_z = 0.0           # his feet's height, eased for the camera
        self._saved_camera = None
        self._view = None
        self._frame = None
        self._tris = None
        self.frame_ms = 0.0        # the last frame's cost (tests, tuning)
        self.eye = None            # where the camera was put last
        self._hold = None          # the user's own view, until he moves

    # ---- start and end -------------------------------------------------------
    @property
    def playing(self) -> bool:
        return self.session is not None and self.session.active

    def start(self) -> bool:
        """Put him on the floor under the middle of the view, facing away
        from the camera, and open the session. False when there is no
        view."""
        vp = self.app.viewport
        if vp is None:
            return False
        cam = vp.camera
        self._view = vp                  # the camera to put back, this tab's
        self._save_camera(cam)
        e, tg = cam.eye(), cam.target
        look = np.array([tg.x() - e.x(), tg.y() - e.y()])
        if np.hypot(*look) < 1e-6:          # straight down: use the yaw
            look = np.array([-math.cos(cam.yaw), -math.sin(cam.yaw)])
        self.cam_yaw = math.atan2(look[1], look[0])
        # He greets the user: facing the camera, his back to where it looks;
        # the first step turns him round (Marco, 14-12).
        self.heading = self.cam_yaw + math.pi
        self.help_until = self.clock + self.HELP_SHOW
        self.help_pinned = False
        self._water_memo = {}
        self._passable = self._is_water if self._water_cached() else None
        # The scale figure (the 2D engineer of a new document) becomes him:
        # he starts where it stands, and it is hidden until the walk ends.
        figure = self._scale_figure(vp)
        self.pos = None
        if figure is not None:
            placed, group = figure
            feet = self._figure_feet(vp, placed)
            if feet is not None:
                self._hide_figure(group)     # its quad is not the floor
                f = self._floor_under(feet[0], feet[1], feet[2] + 0.6, 2.0)
                if f is not None:
                    feet[2] = f
                self.pos = feet
        if self.pos is None:
            self.pos = self._spawn_point(vp)
        self.draw_z = self.pos[2]
        self.to_seat = None
        self.start_pos = self.pos.copy()
        self.eye_z = self.pos[2]
        self.vz, self.speed, self.anim_speed = 0.0, 0.0, 0.0
        self.on_ground, self.seated, self.sit_w, self.air_w = True, False, 0.0, 0.0
        self.climb = self.pole = self._pole_seen = self._mount = None
        self._grab = self._line = self._was_on = None
        self._keys_off = False
        self.gesture = self._next_gesture = None
        self.gesture_w = 0.0
        self.pole_w, self._pole_t = 0.0, -1.0
        self.keys.clear()
        self._frame = None
        if getattr(cam, "perspective", True) is False:
            cam.perspective = True           # a third-person view wants depth
        self._frame_from_view(e, tg)
        self.cam_eff = self.cam_dist
        self.app.add_mesh_overlay(self.draw)
        self.app.add_overlay(self.paint_help)
        if self.minimap is not None:
            self.minimap.reset()
            self.app.add_overlay(self.paint_map)
        self.session = self.app.start_session(self)
        self._place_camera(0.0)
        self._changed()
        return True

    def stop(self) -> None:
        """End the walk from the toolbar or the menu (Esc does it too)."""
        if self.session is not None and self.session.active:
            self.session.end("ended")

    def on_end(self, reason) -> None:
        # The window may be closing: its view can already be gone.
        try:
            self.app.remove_mesh_overlay(self.draw)
            self.app.remove_overlay(self.paint_help)
            self.app.remove_overlay(self.paint_map)
            self._restore_camera()
        except RuntimeError:
            pass
        finally:
            self._shut_doors()
            self._show_figure()
        self.session = None
        self.keys.clear()
        self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def _save_camera(self, cam) -> None:
        """What the camera was, to put it back when the walk ends."""
        from PySide6.QtGui import QVector3D
        try:
            from core.camera import LOCKED_FIELDS
        except ImportError:
            LOCKED_FIELDS = ("target", "distance", "yaw", "pitch", "fov_deg",
                             "perspective")
        saved = {}
        for name in LOCKED_FIELDS:
            if hasattr(cam, name):
                v = getattr(cam, name)
                saved[name] = QVector3D(v) if isinstance(v, QVector3D) else v
        self._saved_camera = saved

    def _restore_camera(self) -> None:
        saved, self._saved_camera = self._saved_camera, None
        if not saved:
            return
        vp = getattr(self, "_view", None) or self.app.viewport
        for name, v in saved.items():
            try:
                setattr(vp.camera, name, v)
            except (AttributeError, TypeError, RuntimeError):
                pass
        try:
            vp.update()
        except RuntimeError:             # the tab was closed meanwhile
            pass

    def _spawn_point(self, vp):
        """The floor under the middle of the view: where the camera's
        central ray meets the model (pulled back a little toward the
        camera, so a wall it meets leaves him in front of it), else the
        ground plane, else the camera's target."""
        app = self.app
        ray = app.pixel_to_ray(vp.width() / 2.0, vp.height() / 2.0)
        point = None
        if ray is not None:
            o, d = np.array(ray[0]), np.array(ray[1])
            t = app.cast_ray(tuple(o), tuple(d))
            if t is not None:
                point = o + d * t
                flat = np.array([d[0], d[1], 0.0])
                if np.linalg.norm(flat) > 1e-6:
                    point = point - flat / np.linalg.norm(flat) * (RADIUS + 0.15)
            else:
                hit = app.ray_plane(tuple(o), tuple(d), (0, 0, 0), (0, 0, 1))
                if hit is not None and np.linalg.norm(np.array(hit) - o) < 500:
                    point = np.array(hit)
        if point is None:
            tg = vp.camera.target
            point = np.array([tg.x(), tg.y(), tg.z()])
        floor = self._floor_under(point[0], point[1], point[2] + 0.6, 60.0)
        if floor is not None:
            point[2] = floor
        return np.asarray(point, dtype=np.float64)

    # ---- the 2D figure he takes the place of -------------------------------
    def _scale_figure(self, vp):
        """The scale figure to start from: the 2D person the app puts in a
        new document (``core.insert.is_scale_figure``), shown — at any
        depth: one inside a group or a component counts, where it stands in
        the world. Of several, the one nearest the middle of the view among
        those in it, else the nearest to the camera's target. ``(the
        placement as drawn, the group to hide)``, or None."""
        scene = getattr(self.app, "scene", None)
        try:
            from core.insert import is_scale_figure
        except ImportError:          # pragma: no cover — outside the app
            return None
        placed = getattr(vp, "_billboard_placements", None)
        try:
            pool = list(placed()) if placed is not None else None
        except Exception:  # noqa: BLE001 — read the top level below
            pool = None
        if pool is None:
            pool = list(getattr(scene, "groups", None) or ())
        real = getattr(vp, "_proxy_real", None) or {}
        figures = []
        for g in pool:
            try:
                if is_scale_figure(g) and scene.entity_visible(g):
                    figures.append((g, real.get(id(g), g)))
            except Exception:  # noqa: BLE001 — an odd group is not him
                continue
        if not figures:
            return None
        if len(figures) == 1:
            return figures[0]
        feet = [(f, self._figure_feet(vp, f[0])) for f in figures]
        feet = [(f, p) for f, p in feet if p is not None]
        if not feet:
            return None
        w, h = vp.width(), vp.height()
        best = None
        try:
            px, py, front = self.app.world_to_pixels(
                np.array([p for _f, p in feet], dtype=np.float64))
        except Exception:  # noqa: BLE001
            px = None
        if px is not None:
            for i, (f, _p) in enumerate(feet):
                qx, qy = float(px[i]), float(py[i])
                if not front[i] or not (0 <= qx <= w and 0 <= qy <= h):
                    continue
                d = math.hypot(qx - w / 2.0, qy - h / 2.0)
                if best is None or d < best[0]:
                    best = (d, f)
        if best is not None:
            return best[1]
        tg = vp.camera.target
        t = np.array([tg.x(), tg.y(), tg.z()])
        return min(feet, key=lambda fp: float(np.linalg.norm(fp[1] - t)))[0]

    def _figure_feet(self, vp, group):
        """Where ``group`` (a face-me figure) stands: its feet as the view
        places them."""
        p = None
        feet = getattr(vp, "_billboard_feet", None)
        if feet is not None:
            try:
                q = feet(group)
                if q is not None:
                    p = np.array([q.x(), q.y(), q.z()], dtype=np.float64)
            except Exception:  # noqa: BLE001 — read it off the mesh below
                p = None
        if p is None:
            verts = [v.position for v in group.mesh.vertices]
            if not verts:
                return None
            xf = getattr(group, "xform", None)
            if xf is not None:
                verts = [xf.map(v) for v in verts]
            xs = [v.x() for v in verts]
            ys = [v.y() for v in verts]
            zs = [v.z() for v in verts]
            p = np.array([(min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0,
                          min(zs)], dtype=np.float64)
        return p

    def _hide_figure(self, group) -> None:
        """Hide the 2D figure for the walk: not a document edit (nothing to
        undo or save), put back by :meth:`_show_figure`."""
        if getattr(group, "hidden", False):
            return
        group.hidden = True
        self._hidden_figure = group
        self._bump_shown()

    def _show_figure(self) -> None:
        group = getattr(self, "_hidden_figure", None)
        self._hidden_figure = None
        if group is None:
            return
        group.hidden = False
        self._bump_shown()

    def _bump_shown(self) -> None:
        scene = getattr(self.app, "scene", None)
        if scene is None:
            return
        bump = getattr(scene, "bump_shown", None) or getattr(
            scene, "bump_view", None)
        if bump is not None:
            bump()
        vp = getattr(self, "_view", None) or self.app.viewport
        for name in ("notify_scene_changed", "update"):
            fn = getattr(vp, name, None)
            if fn is not None:
                try:
                    fn()
                except RuntimeError:
                    pass

    # ---- rays -------------------------------------------------------------------
    def _ray(self, origin, direction, reach):
        o = tuple(float(v) for v in origin)
        d = tuple(float(v) for v in direction)
        if self._passable is not None:
            return self.app.cast_ray(o, d, reach, passable=self._passable)
        return self.app.cast_ray(o, d, reach)

    # ---- water: he wades into it; glass stays solid --------------------------
    #: Faces looked at for water when the walk starts; past this many the
    #: model is taken to maybe hold some (every hit is then looked at).
    WATER_SCAN = 400_000

    def _water_cached(self) -> bool:
        """:meth:`_find_water`, remembered while the model stays as it is:
        a big model is looked through once, not at every Play."""
        scene = getattr(self.app, "scene", None)
        key = (id(scene), getattr(scene, "content_version", None),
               len(getattr(scene, "materials", None) or ()))
        memo = getattr(self, "_water_seen", None)
        if memo is None or memo[0] != key:
            memo = self._water_seen = (key, self._find_water())
        return memo[1]

    def _find_water(self):
        """Whether the model shows any water (``app.face_finish``): only
        then do the rays look at what they meet — a model without water
        keeps the plain, faster query."""
        finish = getattr(self.app, "face_finish", None)
        scene = getattr(self.app, "scene", None)
        if finish is None or scene is None:
            return False
        seen, count = set(), 0
        stack = [(getattr(scene, "mesh", None), None)]
        stack += [(getattr(g, "mesh", None), g) for g in getattr(scene, "groups", ())]
        while stack:
            mesh, group = stack.pop()
            if group is not None:
                stack += [(getattr(c, "mesh", None), c)
                          for c in (getattr(group, "children", None) or ())]
            for f in (getattr(mesh, "faces", None) or ()):
                count += 1
                if count > self.WATER_SCAN:
                    return True
                key = (self._paint_key(f, group))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    if finish(f, group) == "water":
                        return True
                except Exception:  # noqa: BLE001
                    continue
        return False

    @staticmethod
    def _paint_key(face, group):
        a = getattr(face, "attrs", None) or {}
        if not (a.get("mat") or a.get("texture") or a.get("color")):
            a = getattr(group, "material", None) or {}
            if not a and group is not None:
                owner = getattr(group, "owner", None)
                a = getattr(owner, "material", None) or {}
        tex = (a.get("texture") or {}).get("path") if isinstance(a, dict) else None
        if not isinstance(a, dict):
            return ("?", id(a))
        return (a.get("mat"), tex, a.get("opacity"),
                tuple(a.get("color") or ()) if not tex else None)

    def _is_water(self, face, placement) -> bool:
        key = self._paint_key(face, placement)
        memo = self._water_memo
        hit = memo.get(key)
        if hit is None:
            hit = memo[key] = self.app.face_finish(face, placement) == "water"
        return hit

    def _floor_under(self, x, y, top, reach):
        """The height of the first face under ``(x, y)`` from ``top`` down
        within ``reach``; the ground plane (z = 0) when nothing is there and
        he is over it — the model's ground, as the view draws it."""
        d = self._ray((x, y, top), (0.0, 0.0, -1.0), reach)
        if d is not None:
            return top - d
        if top >= 0.0 and top - reach <= 0.0:
            return 0.0
        return None

    def _blocked(self, x, y, z, dx, dy, step):
        """Whether moving ``step`` along the unit ``(dx, dy)`` from his feet
        at ``(x, y, z)`` would bring his body nearer than :data:`RADIUS` to a
        face. His body is solid: only E (held) takes him through things.

        - Rays straight ahead at knee, waist and chest height, from the
          middle of him and from his shoulders' width: walls, posts, a
          chair's back, a railing.
        - Rays down in front of him, from over his head to a stair's
          height: what lies across his way between the two — a table top, a
          bench, a low beam — however thin it is.
        - Two at ±40° at hip height: the corners of a door frame."""
        reach = step + RADIUS
        # On a stair the knee ray starts over the next step, not his own:
        # a steep stair's second riser is nearer than RADIUS to his knee
        # while his feet still stand a step below it.
        # A spiral stair has two in that reach, each on from the last.
        base = z
        for ahead in (0.10, 0.20, 0.30):
            f = self._floor_under(x + dx * ahead, y + dy * ahead,
                                  base + STEP_UP + 0.02, STEP_UP + 0.04)
            if f is None or not base < f <= min(base + STEP_UP, z + STEPS_UP):
                continue
            if f > z + STEP_UP:              # the second one: a tread, no slope
                near = [self._floor_under(x + dx * q, y + dy * q, f + 0.1, 0.2)
                        for q in (ahead - 0.03, ahead + 0.03)]
                if not any(g is not None and abs(g - f) < 0.005 for g in near):
                    continue
            base = f
        self._steep = base - z > STEP_UP + 0.02
        sx, sy = -dy, dx                       # his right-to-left
        for h, z0, sides in ((KNEE, base, BODY_SIDES), (0.95, z, BODY_SIDES),
                             (CHEST, z, BODY_SIDES), (HEAD, z, (0.0,))):
            for off in sides:
                if self._ray((x + sx * off, y + sy * off, z0 + h), (dx, dy, 0.0),
                             reach - abs(off) * 0.5) is not None:
                    return True
        # Across his way, between a stair's rise and over his head.
        top = z + HEAD + 0.10
        low = base + STEP_UP + 0.02
        if top > low:
            ahead = min(reach, RADIUS + 0.05)
            for off in (0.0, 0.18, -0.18):
                px = x + dx * ahead + sx * off
                py = y + dy * ahead + sy * off
                if self._ray((px, py, top), (0.0, 0.0, -1.0), top - low) is not None:
                    return True
        c, s = math.cos(0.7), math.sin(0.7)
        for ux, uy in ((dx * c - dy * s, dx * s + dy * c),
                       (dx * c + dy * s, -dx * s + dy * c)):
            if self._ray((x, y, z + 0.9), (ux, uy, 0.0),
                         step + RADIUS * 0.85) is not None:
                return True
        return False

    def _move(self, dx, dy, dist):
        """Move ``dist`` along the unit ``(dx, dy)``, sliding along a wall
        when the way is blocked. Returns the distance gone."""
        if dist <= 1e-9:
            return 0.0
        x, y, z = self.pos
        # Through (E): decided at the wall, then walked until he is out on
        # either side, whatever the keys do meanwhile — never left inside.
        p = self._passage
        if p is not None:
            gone = float(np.dot(self.pos[:2] - p[0], p[1]))
            if gone >= p[2] or gone < 0.0:
                p = self._passage = None
        if p is None and K_E in self.keys and self._blocked(x, y, z, dx, dy, dist):
            length = self._through(x, y, z, dx, dy)
            if length is not None:
                p = self._passage = (self.pos[:2].copy(), np.array([dx, dy]),
                                     length)
        if p is not None:
            along = float(np.dot(p[1], (dx, dy)))
            if abs(along) < 0.3:
                return 0.0                   # sideways inside the wall: no
            step = dist * along
            self.pos[0] += p[1][0] * step
            self.pos[1] += p[1][1] * step
            return abs(step)
        if not self._blocked(x, y, z, dx, dy, dist):
            self.pos[0] += dx * dist
            self.pos[1] += dy * dist
            return dist
        # Blocked: slide along the larger of the two world axes, then the
        # other — a wall in a building mostly runs along one of them.
        axes = [(abs(dx), (math.copysign(1.0, dx), 0.0)),
                (abs(dy), (0.0, math.copysign(1.0, dy)))]
        for part, (ux, uy) in sorted(axes, reverse=True):
            if part < 0.2:
                continue
            go = dist * part
            if not self._blocked(x, y, z, ux, uy, go):
                self.pos[0] += ux * go
                self.pos[1] += uy * go
                return go
        return 0.0

    def _through(self, x, y, z, dx, dy):
        """How far E takes him on along ``(dx, dy)``: to the first spot past
        what stops him (a wall, a closed door, a table) where he can stand —
        floor no further than a stair from his own, nothing over him or
        hugging him — at most :data:`THROUGH` of solid in between. None for
        a thick mass, a cliff, the void beyond a tower's outer wall."""
        step = 0.05
        far = RADIUS + 0.4 + THROUGH + RADIUS
        # What stands in the way may be no thicker than THROUGH: from just
        # inside its near face, its far face (a thick mass has none near).
        for h in (0.5, 1.0, 1.5):
            near = self._ray((x, y, z + h), (dx, dy, 0.0), far)
            if near is None:
                continue
            ix, iy = x + dx * (near + 0.01), y + dy * (near + 0.01)
            if self._ray((ix, iy, z + h), (dx, dy, 0.0), THROUGH) is None:
                return None
        k = 1
        while k * step <= far:
            d = k * step
            k += 1
            if d < RADIUS + 0.05:
                continue
            if self._spot_clear(x + dx * d, y + dy * d, z):
                return d + 0.02
        return None

    def _spot_clear(self, px, py, z) -> bool:
        """Whether he could stand at ``(px, py)`` with his feet near ``z``."""
        f = self._floor_under(px, py, z + STEP_UP + 0.02, STEP_UP + 0.02 + STEP_DOWN)
        if f is None:
            return False
        top = f + HEAD + 0.10
        if self._ray((px, py, top), (0.0, 0.0, -1.0), HEAD + 0.08 - STEP_UP) is not None:
            return False
        if self._ray((px, py, f + 0.4), (0.0, 0.0, 1.0), HEAD) is not None:
            return False                 # under something low
        for h in (0.5, 1.0, 1.5):
            for ang in range(0, 360, 45):
                a = math.radians(ang)
                if self._ray((px, py, f + h), (math.cos(a), math.sin(a), 0.0),
                             RADIUS * 0.8) is not None:
                    return False
        return True

    # ---- the frame -----------------------------------------------------------------
    def _input(self):
        """``(forward, right)`` asked for, each in [−1, 1]: the keys, or the
        left stick when it is pushed further."""
        dirs = {_DIRS[k] for k in self.keys if k in _DIRS}
        f = float(("f" in dirs) - ("b" in dirs))
        r = float(("r" in dirs) - ("l" in dirs))
        pf, pr = self.pad_move
        if math.hypot(pf, pr) > math.hypot(f, r) * 0.99:
            return pf, pr
        return f, r

    def _pad_amount(self) -> float:
        """How far the left stick is pushed (0…1); 1 with keys."""
        f, r = self._input()
        return max(0.0, min(1.0, math.hypot(f, r)))

    def _running(self) -> bool:
        return K_SHIFT in self.keys or (self.pad_run and any(self.pad_move))

    def wanted_direction(self):
        """The unit ground direction the keys ask for, relative to the
        camera's heading; None when no key is down."""
        f, r = self._input()
        if not f and not r:
            return None
        cy, sy = math.cos(self.cam_yaw), math.sin(self.cam_yaw)
        v = np.array([f * cy + r * sy, f * sy - r * cy])
        return v / np.linalg.norm(v)

    def on_frame(self, dt) -> None:
        t0 = time.perf_counter()
        self.clock += dt
        if self.pole is not None:
            self._climb_pole(dt)
        elif self.climb is not None:
            self._climb(dt)
        elif self.to_seat is not None and self.wanted_direction() is None:
            self._go_to_seat(dt)
            if self.to_seat is None or self.to_seat["stage"] == 0:
                self._fall(dt)
        else:
            self.to_seat = None
            self._walk(dt)
            if self.climb is None:
                self._fall(dt)
        self._animate(dt)
        self._place_camera(dt)
        if self.minimap is not None:
            self.minimap.follow(self.pos)
        self.frame_ms = (time.perf_counter() - t0) * 1000.0

    def _walk(self, dt) -> None:
        want = self.wanted_direction()
        if self._keys_off:                   # just down: the key that brought
            if want is not None and self._input()[0] < -0.3:     # him is still held
                want = None
            else:
                self._keys_off = False
        if want is not None and self._was_on is not None:
            foot, way = self._was_on         # up the same ladder again: at once
            if float(np.linalg.norm(self.pos[:2] - foot)) > 0.40:
                self._was_on = None
            elif float(want @ way) > 0.7 and self._start_climb(want):
                return
        if want is not None and self.seated:
            self.set_seated(False)           # a step gets him up
        running = self._running()
        target = 0.0
        at_pole = self._pushing_a_pole(want)
        if self.climb is not None:
            return
        if want is not None and not self.seated and self.sit_w < 0.3:
            # A stick pushed part way walks slower, as in a game.
            amount = self._pad_amount()
            target = (RUN if running else WALK) * max(0.35, amount)
            self.move_dir = want
            if self._steep and self.on_ground:
                target *= 0.55               # two steps in a stride
            turn = _angle_to(self.heading, math.atan2(want[1], want[0]))
            self.heading += max(-TURN * dt, min(TURN * dt, turn))
            if at_pole:                      # it stops him, thin as it is
                target = self.speed = 0.0
        rate = ACCEL if target > self.speed else DECEL
        if not self.on_ground:
            rate *= 0.25                     # little control in the air
        delta = target - self.speed
        self.speed += max(-rate * dt, min(rate * dt, delta))
        gone = self._move(self.move_dir[0], self.move_dir[1], self.speed * dt)
        actual = gone / dt if dt > 0 else 0.0
        if (want is not None and self.on_ground and not self.seated
                and gone < 0.5 * self.speed * dt and self._start_climb(want)):
            return
        if gone <= 0.0 and self.speed > 0.0 and target == 0.0:
            self.speed = 0.0
        # The legs show what he really covers: walking into a wall, they
        # stop instead of marching on the spot.
        k = min(1.0, dt * 10.0)
        self.anim_speed += (actual - self.anim_speed) * k

    def _fall(self, dt) -> None:
        x, y, z = self.pos
        # From just under the knee ray: what that ray passes over is a step
        # he climbs, what it meets is a wall.
        top = z + STEP_UP + 0.02
        reach = STEP_UP + 0.02 + max(STEP_DOWN, -self.vz * dt) + 0.3
        floor = self._floor_under(x, y, top, reach)
        if self.on_ground and self.vz <= 0.0:
            if floor is not None and z - floor <= STEP_DOWN:
                self.pos[2] = floor          # up a stair, or down one
                return
            self.on_ground = False           # off an edge
        self.vz -= GRAVITY * dt
        if self.vz > 0.0:
            head = self._ray((x, y, z + 1.70), (0.0, 0.0, 1.0),
                             self.vz * dt + 0.08)
            if head is not None:
                self.vz = 0.0                # a ceiling
        nz = z + self.vz * dt
        if self.vz <= 0.0 and floor is not None and nz <= floor:
            self.pos[2] = floor
            self.vz = 0.0
            self.on_ground = True
            return
        self.pos[2] = nz
        if nz < self.start_pos[2] - FALL_LIMIT:
            self.pos = self.start_pos.copy()
            self.vz = 0.0
            self.on_ground = True

    # ---- doors --------------------------------------------------------------------
    def _door_ahead(self):
        """The path of what works in front of him within reach — a door with
        a hinge, a dynamic component with a click action, at any depth — or
        None. What the middle of the view shows comes first: of five
        drawers, the one looked at."""
        try:
            from core.interact import acting_paths, points_of
            from views.interact import path_at
        except ImportError:                 # an older IngeTrazo
            return None
        vp = self.app.viewport
        try:
            path = path_at(vp, vp.width() / 2.0, vp.height() / 2.0)
            if path is not None and self._far(points_of(path)) <= DOOR_REACH:
                return path
        except Exception:  # noqa: BLE001 - the search below answers
            pass
        best = None
        ahead = np.array([math.cos(self.heading), math.sin(self.heading)])
        for path in acting_paths(self.app.scene):
            pts = points_of(path)
            far = self._far(pts)
            if far > DOOR_REACH:
                continue
            lo, hi = pts.min(axis=0), pts.max(axis=0)
            middle = (lo[:2] + hi[:2]) / 2.0 - self.pos[:2]
            size = float(np.linalg.norm(middle))
            if size > 0.3 and middle @ ahead < 0.25 * size:
                continue                    # beside him or behind
            if best is None or far < best[0] - 1e-6:
                best = (far, path)
        return None if best is None else best[1]

    def _far(self, pts) -> float:
        """How far on the ground those points start, inf when they are
        wholly over his head or under his feet."""
        if not len(pts):
            return math.inf
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        if hi[2] < self.pos[2] or lo[2] > self.pos[2] + HEAD + 0.4:
            return math.inf
        to = np.clip(self.pos[:2], lo[:2], hi[:2]) - self.pos[:2]
        return float(np.linalg.norm(to))

    def open_door(self) -> None:
        """F: the door, drawer or lid in front of him opens or closes, the
        dynamic component does its click action."""
        self._work(self._door_ahead())

    def _work(self, path) -> None:
        """Only for the walk: all goes back as it was when it ends."""
        if path is None or (self._swing is not None and not self._swing.over):
            return
        from views.interact import start

        def commit(command):
            if command is not None:
                self._look_only(command.do)
                self._doors.append(command)
        self._swing, _click = start(self.app.viewport, path, commit)

    #: A click (not a drag) works what is under the pointer, this near him.
    CLICK_REACH = 4.0

    def _click_at(self, x, y) -> None:
        try:
            from core.interact import points_of
            from views.interact import path_at
        except ImportError:
            return
        path = path_at(self.app.viewport, x, y)
        if path is not None and self._far(points_of(path)) <= self.CLICK_REACH:
            self._work(path)

    def _look_only(self, change) -> None:
        """Run ``change(scene)`` without the document counting as edited."""
        scene = self._doors_scene = self.app.scene
        before = scene.version
        change(scene)
        scene.shown_version += scene.version - before
        self._bump_shown()

    def _shut_doors(self) -> None:
        if self._swing is not None:
            self._swing.finish(False)
            self._swing = None
        doors, self._doors = self._doors, []
        if not doors:
            return
        scene = self._doors_scene
        before = scene.version
        for command in reversed(doors):
            command.undo(scene)
        scene.shown_version += scene.version - before
        self._bump_shown()

    # ---- cat ladders ------------------------------------------------------------------
    def _ladder(self, x, y, z, dx, dy):
        """The ladder straight ahead along the unit ``(dx, dy)`` from his
        feet at ``(x, y, z)``: ``(its distance at his feet's height, the
        rungs' heights, how far it leans away a metre)``, or None — a column
        of rays: rungs are what they meet thin and evenly spaced, in one
        line, with open space (or a wall further back) between; a wall, a
        table or a stair does not look like that."""
        bits, last = [], None
        for h in LADDER_RAYS:
            d = self._ray((x, y, z + h), (dx, dy, 0.0),
                          LADDER_LOOK + LADDER_LEAN * max(0.0, h))
            if d is not None and last is not None and abs(d - last) < 0.04:
                bits[-1][1] = h
                bits[-1][2] = min(bits[-1][2], d)
            elif d is not None:
                bits.append([h, h, d])
            last = d
        rungs = [(0.5 * (lo + hi), d) for lo, hi, d in bits
                 if hi - lo <= RUNG_THICK]
        # the longest run of them in one line, evenly spaced; the nearest
        best, key = None, None
        for i, (h0, d0) in enumerate(rungs):
            for h1, d1 in rungs[i + 1:]:
                gap = h1 - h0
                if not RUNG_GAP[0] <= gap <= RUNG_GAP[1]:
                    continue
                lean = (d1 - d0) / gap
                if not -0.10 <= lean <= LADDER_LEAN:
                    continue
                line = [(h0, d0), (h1, d1)]
                for h, d in rungs:
                    up = h - line[-1][0]
                    if abs(up - gap) <= 0.04 \
                            and abs(d - line[-1][1] - lean * up) <= 0.03:
                        line.append((h, d))
                if len(line) < LADDER_RUNGS:
                    continue
                k = (len(line), -d0)
                if key is None or k > key:
                    best, key = line, k
        if best is None:
            return None
        (h0, d0), (h1, d1) = best[0], best[-1]
        lean = (d1 - d0) / (h1 - h0)
        if abs(lean) < 0.03:
            lean = 0.0
        return d0 - lean * h0, [z + h for h, _d in best], lean

    def _face_ladder(self, x, y, z, dx, dy):
        """The ladder ahead, a little to a side or askew as it may be:
        ``(where to stand, which way to face, its distance, rungs, lean)`` —
        on its middle, square to it — or None."""
        for off in LADDER_ASIDE:
            px, py = x - dy * off, y + dx * off
            found = self._ladder(px, py, z, dx, dy)
            if found is not None:
                break
        else:
            return None
        front, rungs, lean = found
        seen = (px, py), (dx, dy), *found
        h = rungs[0] - z
        there = front + lean * h + 0.25
        between = 0.5 * (rungs[0] + rungs[1]) - z

        def rung(o, up=h, far=there):
            return self._ray((px - dy * o, py + dx * o, z + up), (dx, dy, 0.0), far)

        # Its middle: to either side until the rail (or the rung's end).
        ends = []
        for way in (1.0, -1.0):
            o = 0.0
            while o < 0.80:
                q = o + 0.03
                if rung(way * q) is None or rung(
                        way * q, between, front + lean * between + 0.10) is not None:
                    break
                o = q
            ends.append(o)
        if max(ends) < 0.80:
            o = 0.5 * (ends[0] - ends[1])
            px, py = px - dy * o, py + dx * o
        # Square to it: a rung's distance either side of there.
        a, b = rung(0.05), rung(-0.05)
        if a is not None and b is not None and abs(a - b) <= 0.10:
            t = math.atan2(a - b, 0.10)
            c, s = math.cos(t), math.sin(t)
            # turned on the rung he looks at, not on himself
            far = 0.5 * (a + b)
            rx, ry = px + dx * far, py + dy * far
            dx, dy = dx * c + dy * s, -dx * s + dy * c
            px, py = rx - dx * far, ry - dy * far
        square = self._ladder(px, py, z, dx, dy)
        # (a brace in its middle, say: as he found it)
        seen = seen if square is None else ((px, py), (dx, dy), *square)
        # Its rungs all face the same way: a spiral stair's steps do not.
        (px, py), (dx, dy), front, rungs, lean = seen
        for up in (rungs[0] - z, rungs[2] - z):
            a, b = (rung(o, up, front + lean * up + 0.25) for o in (0.08, -0.08))
            if a is not None and b is not None and abs(a - b) > 0.05:
                return None
        return seen

    def _start_climb(self, want) -> bool:
        """Walking into a ladder: onto it, facing it, his hands on its
        rungs. Looks at most a few times a second (columns of rays)."""
        if CLIMB is None or self.clock - self._ladder_t < 0.2:
            return False
        self._ladder_t = self.clock
        found = self._face_ladder(*self.pos, float(want[0]), float(want[1]))
        if found is None or found[3][0] > self.pos[2] + 0.9:
            return False
        (px, py), (dx, dy), front, _rungs, lean = found
        go = front - CLIMB_GAP * math.hypot(1.0, lean)
        to = np.array([px + dx * go, py + dy * go])
        self._line = {"from": np.array([px, py, self.pos[2]]), "front": front,
                      "rungs": list(_rungs), "lean": lean, "seen": self.clock}
        self._hold_on(to, math.atan2(dy, dx))
        self.climb = np.array([dx, dy])
        self.lean = lean
        self._mount = None
        self.move_dir = self.climb.copy()
        self.speed = self.anim_speed = 0.0
        self.vz = 0.0
        self.on_ground = False
        self._changed()
        return True

    def _hold_on(self, to, heading) -> None:
        """Over to ``to`` facing ``heading`` in a moment, not in a jump."""
        self._was_on = None
        self._grab = [self.pos[:2].copy(), self.heading, np.array(to, float),
                      heading, 0.0]

    def _grabbing(self, dt) -> bool:
        """Taking hold of the ladder or the pole; False once he has."""
        if self._grab is None:
            return False
        start, h0, to, h1, u = self._grab
        u = self._grab[4] = min(1.0, u + dt / GRAB_TIME)
        k = u * u * (3.0 - 2.0 * u)
        self.pos[:2] = start + (to - start) * k
        self.heading = h0 + _angle_to(h0, h1) * k
        if u >= 1.0:
            self.heading = h1
            self._grab = None
        return True

    def _let_go(self) -> None:
        """Off the ladder, a hand's breadth back, falling."""
        self.pos[0] -= self.climb[0] * 0.12
        self.pos[1] -= self.climb[1] * 0.12
        self.climb = self.pole = self._mount = self._grab = self._line = None
        self.vz = 0.0
        self.on_ground = False
        self._changed()

    # ---- poles ------------------------------------------------------------------------
    def _pole(self, x, y, z, dx, dy):
        """The pole he is about to walk into going along the unit ``(dx, dy)``
        from his feet at ``(x, y, z)``: ``{"axis": (x, y), "radius", "foot",
        "near"}`` (how thick where his feet are; how far its face), or None. Found with a few rays across his chest; only when they meet
        something are the rest cast, that tell a pole from a wall's end, a
        door frame, a fence's bar, a bench's leg."""
        ahead = (dx, dy, 0.0)

        def meets(off, h, reach=POLE_LOOK):
            return self._ray((x - dy * off, y + dx * off, z + h), ahead, reach)

        offs = (0.0, 0.04, -0.04, 0.08, -0.08, 0.12, -0.12, 0.16, -0.16)
        hits = [(d, off) for off in offs
                if (d := meets(off, 1.15)) is not None]
        if not hits:
            return None
        front, middle = min(hits)
        near = front + 0.10
        # Its two edges: outwards until past it, then halved to a millimetre.
        edges = []
        for way in (1.0, -1.0):
            on, out = middle, None
            for _ in range(8):
                d = meets(on + way * 0.04, 1.15, near)
                if d is None:
                    out = on + way * 0.04
                    break
                on += way * 0.04
            if out is None:
                return None                  # a wall
            for _ in range(6):
                half = 0.5 * (on + out)
                if meets(half, 1.15, near) is None:
                    out = half
                else:
                    on = half
            edges.append(on)
        radius = 0.5 * (edges[0] - edges[1])
        middle = 0.5 * (edges[0] + edges[1])
        if not POLE_RADIUS[0] <= radius <= POLE_RADIUS[1] \
                or abs(middle) > POLE_ASIDE:
            return None
        front = meets(middle, 1.15)
        if front is None:
            return None
        for h in (0.95, 1.5, 1.85, 2.2):     # plumb, and taller than him
            d = meets(middle, h)
            if d is None or abs(d - front) > 0.04:
                return None
        behind = front + 2.0 * radius
        for h in (1.15, 1.7):                # nothing beside it
            for off in (radius + 0.05, radius + 0.15):
                if meets(middle + off, h, behind + 0.15) is not None \
                        or meets(middle - off, h, behind + 0.15) is not None:
                    return None
        # From behind: about as deep as it is wide, not the end of a wall.
        back = behind + 0.20
        d = self._ray((x + dx * back - dy * middle, y + dy * back + dx * middle,
                       z + 1.15), (-dx, -dy, 0.0), back)
        if d is None or not radius <= back - front - d <= 4.0 * radius + 0.01:
            return None
        deep = front + 0.5 * (back - front - d)
        return {"axis": np.array([x + dx * deep - dy * middle,
                                  y + dy * deep + dx * middle]),
                "radius": radius, "foot": radius, "near": front}

    def _pushing_a_pole(self, want) -> bool:
        """Whether a pole stands in his way as he walks along ``want``; kept
        at it for :data:`POLE_PUSH` seconds, he is on it. Walking past one,
        or with E held, nothing happens."""
        if (want is None or self.seated or not self.on_ground
                or K_E in self.keys or self._passage is not None):
            self._pole_seen = None
            return False
        if self.clock - self._pole_t >= 0.10:
            self._pole_t = self.clock
            x, y, z = self.pos
            found = self._pole(x, y, z, float(want[0]), float(want[1]))
            if found is None:
                self._pole_seen = None
            elif self._pole_seen is None:
                self._pole_seen = (found, self.clock)
            else:
                self._pole_seen = (found, self._pole_seen[1])
        if self._pole_seen is None:
            return False
        found, since = self._pole_seen
        if found["near"] > RADIUS + 0.08 and not self._blocked(
                *self.pos, float(want[0]), float(want[1]), 0.05):
            self._pole_seen = (found, self.clock)    # not there yet
            return False
        if self.clock - since >= POLE_PUSH:
            self._pole_seen = None
            self.pole = found
            way = found["axis"] - self.pos[:2]
            self.climb = way / max(float(np.linalg.norm(way)), 1e-9)
            self._hold_on(found["axis"] - self.climb * (POLE["gap"] + found["radius"]),
                          math.atan2(self.climb[1], self.climb[0]))
            self.move_dir = self.climb.copy()
            self.speed = self.anim_speed = self.vz = 0.0
            self.climb_phase = 0.0
            self.on_ground = False
            self._changed()
        return True

    def _climb_pole(self, dt) -> None:
        """Up (forward keys) or down (back keys) the pole, round it with the
        side keys; off it at its foot."""
        if self._grabbing(dt):
            return
        f, r = self._input()
        way = (f > 0.3) - (f < -0.3)
        if abs(r) > 0.3 and not way:         # his right: the pole's other side
            a = r * POLE_TURN * dt
            c, s = math.cos(a), math.sin(a)
            turned = np.array([self.climb[0] * c - self.climb[1] * s,
                               self.climb[0] * s + self.climb[1] * c])
            foot = self.pole["axis"] - turned * (self.pole["radius"] + 0.05)
            if self._ray((foot[0], foot[1], self.pos[2] + 1.0),
                         (-turned[0], -turned[1], 0.0), 0.45) is None:
                self.climb = turned
                self.heading = math.atan2(turned[1], turned[0])
                self.move_dir = turned.copy()
        dx, dy = self.climb
        ax, ay = self.pole["axis"]
        z = self.pos[2]
        out = 0.45                           # outside the pole, facing it

        def face(h):
            d = self._ray((ax - dx * out, ay - dy * out, z + h), (dx, dy, 0.0),
                          out + 0.02)
            return None if d is None else out - d

        here = face(1.2)
        if here is None:                     # it is gone (or ends)
            self._let_go()
            return
        # A pole that narrows (or thickens) on the way up.
        k = min(1.0, dt * 8.0)
        wide = min(max(here, POLE_RADIUS[0]), POLE_RADIUS[1] + 0.04)
        self.pole["radius"] += (wide - self.pole["radius"]) * k
        # Its foot, wider than the rest: his own go round it.
        low = max((d for h in (0.1, 0.3, 0.5) if (d := face(h)) is not None),
                  default=wide)
        low = min(max(low, self.pole["radius"]), 0.15)
        self.pole["foot"] += (low - self.pole["foot"]) * k
        goal = self.pole["axis"] - self.climb * (POLE["gap"] + self.pole["radius"])
        self.pos[:2] += (goal - self.pos[:2]) * k
        step = POLE_SPEED * (1.5 if self._running() else 1.0) * dt * way
        if way > 0:
            x, y = self.pos[:2]
            if (face(POLE["hands"] + 0.12 + step) is None
                    or self._ray((x, y, z + 1.0), (0.0, 0.0, 1.0),
                                 HEAD - 1.0 + 0.10 + step) is not None):
                step = 0.0                   # its top, or something over him
        if way < 0:
            x, y = self.pos[:2]
            floor = self._floor_under(x, y, z + 0.3, 0.3 - step + 0.05)
            if floor is not None and z + step <= floor:
                self.pos[2] = floor          # down at its foot
                self._keys_off = True
                self.climb = self.pole = None
                self.on_ground, self.vz, self.air_w = True, 0.0, 0.0
                self._changed()
                return
        self.pos[2] += step
        self.climb_phase = (self.climb_phase + 2.0 * math.pi * step / POLE["rise"]) \
            % (2.0 * math.pi)

    def _climb(self, dt) -> None:
        """Up (forward keys) or down (back keys) the ladder ahead; off it
        onto the floor at its top or its foot."""
        if self._mount is not None:
            self._mounting(dt)
            return
        f, _r = self._input()
        way = (f > 0.3) - (f < -0.3)
        if self._grabbing(dt):
            return
        dx, dy = self.climb
        found = self._on_ladder()
        if found is None:                       # the ladder is gone
            self._let_go()
            return
        x, y, z = self.pos
        front, rungs, lean = found
        top = rungs[-1]
        along = math.hypot(1.0, self.lean)      # its length, a metre up
        step = CLIMB_SPEED / along * dt * way
        if way > 0 and z + self.TOP_HOLD >= top:
            # near its top: to the floor there is beyond it, if any
            floor = self._landing(front + lean * (top - z), top)
            if floor is None:
                step = 0.0
            elif z + 0.9 >= top:                # his hips over the top rung
                self._mount = [self.pos.copy(), floor, 0.0, max(
                    MOUNT_TIME, (floor[2] - z) / CLIMB_SPEED)]
                return
        if way < 0:
            floor = self._floor_under(x, y, z + 0.3, 0.3 - step + 0.05)
            if floor is not None and z + step <= floor:
                self.pos[2] = floor             # down at its foot
                self._was_on = (self.pos[:2].copy(), self.climb.copy())
                self._keys_off = True
                self._off_ladder()
                return
        # Up along it, kept at arm's length.
        self.lean += (lean - self.lean) * min(1.0, dt * 6.0)
        near = front - CLIMB_GAP * along
        go = self.lean * step + max(-0.3 * dt, min(0.3 * dt, near))
        self.pos += [dx * go, dy * go, step]
        self.climb_phase = (self.climb_phase + 2.0 * math.pi * step * along
                            / CLIMB["rise"]) % (2.0 * math.pi)

    #: Nowhere to go at its top, he stops with the last rung this high over
    #: his feet: at his waist, his hands on it still.
    TOP_HOLD = 0.80

    def _on_ladder(self):
        """The ladder he is on as :meth:`_ladder` gives it, from where he is
        now: looked at again a few times a second, worked out in between (its
        rungs are remembered: near the top few are left to see)."""
        line = self._line
        x, y, z = self.pos
        dx, dy = self.climb
        if line is not None and self.clock - line["seen"] < LADDER_SCAN:
            return self._from_line()
        found = self._ladder(x, y, z, dx, dy)
        if found is not None:
            front, rungs, lean = found
            known = line["rungs"] if line is not None else []
            rungs = sorted(rungs + [h for h in known
                                    if all(abs(h - q) > 0.10 for q in rungs)])
            self._line = {"from": self.pos.copy(), "front": front, "rungs": rungs,
                          "lean": lean, "seen": self.clock}
            return front, rungs, lean
        if line is None:
            return None
        front, rungs, lean = self._from_line()
        for h in rungs:
            if z - 0.2 <= h <= z + 2.0 and self._ray(
                    (x, y, h), (dx, dy, 0.0),
                    front + lean * (h - z) + 0.08) is not None:
                line["seen"] = self.clock
                return front, rungs, lean
        return None

    def _from_line(self):
        line = self._line
        gone = self.pos - line["from"]
        front = (line["front"] + line["lean"] * float(gone[2])
                 - float(gone[:2] @ self.climb))
        return front, line["rungs"], line["lean"]

    def _landing(self, front, top):
        """Where he steps off at the top of the ladder ``front`` ahead, its
        last rung at ``top``: a floor beyond it with room over it, or None.
        A step stool's top is nearer than its back's rungs, and higher."""
        best = None
        x, y, _z = self.pos
        dx, dy = self.climb
        for beyond in (0.40, 0.22):
            ax, ay = x + dx * (front + beyond), y + dy * (front + beyond)
            floor = self._floor_under(ax, ay, top + 1.1, 2.2)
            if floor is None or not top - 1.1 <= floor <= top + 0.4:
                continue
            if floor > self.pos[2] + 0.05 and self._ray(
                    (ax, ay, floor + 0.05), (0.0, 0.0, 1.0), 1.7) is None \
                    and (best is None or floor > best[2] + 0.05):
                best = np.array([ax, ay, floor])
        return best

    def _mounting(self, dt) -> None:
        """From the ladder onto the floor at its top: up, then over."""
        start, floor, u, takes = self._mount
        u = self._mount[2] = min(1.0, u + dt / takes)
        # Climbing still to near its height, then over onto it.
        up = min(1.0, u / 0.85)
        over = min(1.0, max(0.0, (u - 0.45) / 0.55))
        over = over * over * (3.0 - 2.0 * over)
        was = self.pos[2]
        self.pos[:2] = start[:2] + (floor[:2] - start[:2]) * over
        self.pos[2] = start[2] + (floor[2] - start[2]) * up
        self.climb_phase = (self.climb_phase + 2.0 * math.pi
                            * (self.pos[2] - was) / CLIMB["rise"]) % (2.0 * math.pi)
        if u >= 1.0:
            self.pos[:] = floor
            self._off_ladder()

    def _off_ladder(self) -> None:
        self.climb = self._mount = self._line = None
        self.on_ground, self.vz, self.air_w = True, 0.0, 0.0
        self._changed()

    def jump(self) -> None:
        self.to_seat = None
        if self.climb is not None:
            self._let_go()
            return
        if self.on_ground and not self.seated and self.sit_w < 0.05:
            self.vz = JUMP
            self.on_ground = False

    # ---- sitting -------------------------------------------------------------------
    def do_gesture(self, name) -> None:
        """Greet, or look at the drawing and point: once, standing where he
        is; the same key again, or a step, ends it; the other's, once this
        one is over."""
        if self.gesture is not None:
            now, t = self.gesture
            self.gesture = (now, max(t, gesture_length(now) - GESTURE_FADE))
            self._next_gesture = None if now == name else name
            return
        if (self.on_ground and self.climb is None and not self.seated
                and self.to_seat is None and self.sit_w < 0.05
                and self.gesture_w < 0.05 and self.wanted_direction() is None):
            self.gesture = (name, 0.0)

    def _gesturing(self, dt) -> None:
        if self.gesture is None:
            self.gesture_w = 0.0
            return
        name, t = self.gesture
        if (not self.on_ground or self.climb is not None or self.seated
                or self.to_seat is not None
                or self.wanted_direction() is not None):
            t = max(t, gesture_length(name) - GESTURE_FADE)      # cut short
        t += dt
        left = gesture_length(name) - t
        if left <= 0.0:
            self.gesture, self.gesture_w = None, 0.0
            after, self._next_gesture = self._next_gesture, None
            if after is not None:
                self.do_gesture(after)
            return
        self.gesture = (name, t)
        goal = min(1.0, t / GESTURE_FADE, left / GESTURE_FADE)
        step = dt / GESTURE_FADE
        self.gesture_w += max(-step, min(step, goal - self.gesture_w))

    def set_seated(self, on: bool) -> None:
        """Sit down where he stands (on what is just behind him: a bench, a
        chair, a step, else the floor) or stand up."""
        on = bool(on)
        if on == self.seated:
            return
        if on:
            if not self.on_ground:
                return
            self.seat = self._seat_height()
            self.speed = 0.0
        self.seated = on
        self._changed()

    def toggle_sit(self) -> None:
        """C: up when seated; else onto the seat he is looking at (a bench, a
        chair, a low wall within reach ahead: he walks there, turns his back
        to it and sits), else where he stands. C again on the way: he stops."""
        if self.to_seat is not None:
            self.to_seat = None
            self.speed = 0.0
            return
        if self.seated:
            self.set_seated(False)
            return
        if not self.on_ground or self.climb is not None:
            return
        seat = self._find_seat()
        if seat is None:
            self.set_seated(True)
        else:
            self.to_seat = seat
            self._changed()

    def _find_seat(self):
        """The seat he is looking at: a level top :data:`SEAT_RANGE` over his
        floor, open above (not under a table), within :data:`SEAT_LOOK`
        ahead and :data:`SEAT_CONE` either side. Of the near ones, one with
        a backrest wins (a bench's slats, not the concrete block it stands
        on); else the nearest, the straight ahead first.
        ``{"feet", "heading", "height", …}``: where his feet go and which
        way he faces to sit on it, or None."""
        x, y, z = self.pos
        found = []
        angles = [0.0]
        for a in np.linspace(0.15, SEAT_CONE, 6):
            angles += [a, -a]
        for dist in np.arange(0.40, SEAT_LOOK + 1e-6, 0.10):
            for a in angles:
                ang = self.heading + a
                px, py = x + math.cos(ang) * dist, y + math.sin(ang) * dist
                top = self._floor_under(px, py, z + 1.2, 1.3)
                if top is None or not SEAT_RANGE[0] <= top - z <= SEAT_RANGE[1]:
                    continue
                if self._ray((px, py, top + 0.02), (0.0, 0.0, 1.0), 0.9) is not None:
                    continue
                found.append((dist + 0.6 * abs(a), px, py, top))
        found.sort()
        best, tried = None, []
        for score, px, py, top in found:
            if len(tried) >= 14 or (best is not None and score > best[0] + 1.0):
                break
            if any(math.hypot(px - qx, py - qy) < 0.18 for qx, qy in tried):
                continue
            tried.append((px, py))
            seat = self._seat_at(px, py, top)
            if seat is None:
                continue
            rank = score - (0.8 if seat["backrest"] else 0.0)
            if best is None or rank < best[0]:
                best = (rank, seat)
        return None if best is None else best[1]

    def _seat_at(self, px, py, top):
        """The way to sit on the level top at ``(px, py, top)``: with his
        back to its backrest if it has one, else facing where he comes
        from, square to its edge. None when it is too narrow or too
        shallow for his hips, or something stands over them."""
        x, y, z = self.pos
        # A backrest: what a ray at the height of his lower back meets
        # close by, on one side only.
        back_dir, back_d = None, None
        for k in range(12):
            ang = k * math.pi / 6.0
            d = self._ray((px, py, top + 0.30), (math.cos(ang), math.sin(ang), 0.0), 0.55)
            if d is not None and (back_d is None or d < back_d):
                back_dir, back_d = ang, d
        u = np.array([x - px, y - py])
        if np.linalg.norm(u) < 1e-6:
            return None
        u /= np.linalg.norm(u)
        if back_dir is not None:
            u = -np.array([math.cos(back_dir), math.sin(back_dir)])

        def on_seat(qx, qy):
            f = self._floor_under(qx, qy, top + 0.10, 0.25)
            return f is not None and abs(f - top) <= 0.06

        def edge(cx, cy, w):
            """Marching along ``w`` from a little behind (cx, cy): the last
            point on the seat before it ends (the gap between two slats
            does not end it: taken for the edge, he sat too far back, his
            calves through the front slat)."""
            last, seen = None, 0.0
            for k in range(72):
                d = 0.025 * k - 0.30
                qx, qy = cx + w[0] * d, cy + w[1] * d
                if on_seat(qx, qy):
                    last, seen = np.array([qx, qy]), d
                elif last is not None and d - seen > SLAT_GAP:
                    return last
            return None

        e0 = edge(px, py, u)
        if e0 is None:
            return None
        n = u.copy()
        side = np.array([-u[1], u[0]])
        e1 = edge(px + side[0] * 0.15, py + side[1] * 0.15, u)
        e2 = edge(px - side[0] * 0.15, py - side[1] * 0.15, u)
        if e1 is not None and e2 is not None and np.linalg.norm(e1 - e2) > 0.2:
            t = (e1 - e2) / np.linalg.norm(e1 - e2)
            m = np.array([-t[1], t[0]])
            n = m if np.dot(m, u) > 0 else -m
            if np.dot(n, u) < 0.5:
                n = u.copy()
        side = np.array([-n[1], n[0]])
        # His hips 0.15 m in from the edge: on the seat across 0.36 m,
        # deep enough, and nothing over them (a backrest leaning over, a
        # table top).
        hips = e0 - n * 0.15
        for q in (hips, e0 - n * 0.22, hips + side * 0.18, hips - side * 0.18):
            if not any(on_seat(*(q + n * o))        # on it, or over a gap
                       for o in (0.0, 0.04, -0.04)):
                return None
        if self._ray((hips[0], hips[1], top + 0.02), (0.0, 0.0, 1.0), 0.9) is not None:
            return None
        # He stands where, sitting down, his hips land there.
        back = max(SIT_BACK["down"], 0.10)
        fx, fy = e0 + n * (back - 0.15)
        floor = self._floor_under(fx, fy, z + STEP_UP + 0.02,
                                  STEP_UP + 0.02 + STEP_DOWN)
        if floor is None or not SEAT_RANGE[0] <= top - floor <= SEAT_RANGE[1]:
            return None
        return {"feet": np.array([fx, fy, floor]),
                "heading": math.atan2(n[1], n[0]),
                "height": float(top - floor), "stage": 0, "t": 0.0,
                "stuck": 0.0, "backrest": back_dir is not None}

    def _go_to_seat(self, dt) -> None:
        """On the way to a seat: walk to a step in front of it, then turn
        round, back onto its edge, and sit."""
        s = self.to_seat
        s["t"] += dt
        feet = s["feet"]
        n = np.array([math.cos(s["heading"]), math.sin(s["heading"])])
        if s["stage"] == 0:
            a = feet[:2] + n * 0.40
            v = a - self.pos[:2]
            d = float(np.linalg.norm(v))
            if d < 0.08 or s["t"] > 6.0:
                s["stage"] = 1
            else:
                w = v / d
                self.move_dir = w
                turn = _angle_to(self.heading, math.atan2(w[1], w[0]))
                self.heading += max(-TURN * dt, min(TURN * dt, turn))
                want = min(WALK, 2.5 * d + 0.3)
                self.speed += max(-DECEL * dt, min(ACCEL * dt, want - self.speed))
                gone = self._move(w[0], w[1], min(self.speed * dt, d))
                self.anim_speed += (gone / max(dt, 1e-6) - self.anim_speed) \
                    * min(1.0, dt * 10.0)
                s["stuck"] = s["stuck"] + dt if gone < 0.2 * self.speed * dt else 0.0
                if s["stuck"] > 0.4:
                    if d > 0.9:            # something in the way: give up
                        self.to_seat = None
                        self.speed = 0.0
                        self._changed()
                        return
                    s["stage"] = 1
            return
        # Stage 1: turn his back to the seat and step back onto its edge.
        turn = _angle_to(self.heading, s["heading"])
        self.heading += max(-TURN * 0.6 * dt, min(TURN * 0.6 * dt, turn))
        v = feet[:2] - self.pos[:2]
        d = float(np.linalg.norm(v))
        step = min(d, 0.8 * dt)
        if d > 1e-6:
            self.pos[:2] += v / d * step
        self.speed = 0.0
        self.anim_speed += (step / max(dt, 1e-6) - self.anim_speed) * min(1.0, dt * 10.0)
        if d < 0.01 and abs(turn) < 0.06:
            self.pos = feet.copy()
            self.heading = s["heading"]
            self.to_seat = None
            self.anim_speed = 0.0
            self.on_ground = True
            self.vz = 0.0
            self.seat = s["height"]
            self.seated = True
            self._changed()

    def _seat_height(self) -> float:
        """How high over his floor is what lies under his hips once seated
        (``SIT_BACK`` behind where he stands): 0.25–0.85 m is a seat,
        anything else and he sits on the floor."""
        x, y, z = self.pos
        back = max(SIT_BACK["down"], 0.10)
        bx = x - math.cos(self.heading) * back
        by = y - math.sin(self.heading) * back
        d = self._ray((bx, by, z + 1.0), (0.0, 0.0, -1.0), 1.2)
        if d is None:
            return 0.0
        h = 1.0 - d
        return h if 0.25 <= h <= 0.85 else 0.0

    # ---- the figure -----------------------------------------------------------------
    def _animate(self, dt) -> None:
        # The body follows his feet's height eased on the ground: up a stair
        # it rises, not jumps; in the air and on a ladder it is where he is.
        dz = self.pos[2] - self.draw_z
        if self.on_ground and self.climb is None and abs(dz) < 0.5 and dt > 0.0:
            self.draw_z += dz * min(1.0, dt * 14.0)
        else:
            self.draw_z = self.pos[2]
        sit_goal = 1.0 if self.seated else 0.0
        rate = dt / SIT_TIME
        self.sit_w += max(-rate, min(rate, sit_goal - self.sit_w))
        air_goal = 0.0 if self.on_ground else 1.0
        self.air_w += max(-dt * 8.0, min(dt * 5.0, air_goal - self.air_w))
        self._gesturing(dt)
        on = self.climb is not None and (self._mount is None
                                         or self._mount[2] < 0.80)
        self.pole_w += max(-dt * 4.0, min(dt * 4.0, float(on) - self.pole_w))
        if self.climb is not None:
            self.air_w = 0.0
            if self.pole is not None:
                self.lean = 0.0
                self._holding = pole_pose(self.climb_phase, self.pole["radius"],
                                          self.pole["foot"])
            else:
                self._holding = climb_pose(self.climb_phase)
                if self._line is not None:
                    # His hands no higher than there are rungs.
                    along = math.hypot(1.0, self.lean)
                    self._holding = hands_held(
                        self._holding,
                        (self._line["rungs"][-1] - self.pos[2]) * along,
                        CLIMB_GAP)
        v = max(0.0, self.anim_speed) if self.on_ground else 0.0
        run = min(1.0, max(0.0, (v - WALK) / (RUN - WALK)))
        cycle = CYCLE_WALK + (CYCLE_RUN - CYCLE_WALK) * run
        self.phase = (self.phase + 2.0 * math.pi * v / cycle * dt) % (2.0 * math.pi)
        self._pose_now(v, run)

    def _pose_now(self, v, run) -> None:
        gait_w = min(1.0, v / (0.6 * WALK))
        ground = mix([(1.0 - gait_w, idle_pose(self.clock)),
                      (gait_w, gait_pose(self.phase, run))])
        if self.gesture is not None and self.gesture_w > 0.0:
            w = self.gesture_w * self.gesture_w * (3.0 - 2.0 * self.gesture_w)
            ground = mix([(1.0 - w, ground), (w, gesture_pose(*self.gesture))])
        # Sitting down on a seat (and up from it) is captured motion of its
        # own, played as sit_w goes 0 → 1 (1 → 0), faded in from the
        # standing pose at its start; onto the floor it is a blend.
        if self.seat >= 0.22:
            sit_w = min(1.0, 3.0 * self.sit_w)
            sitting = sit_pose(self.seat, self.clock, self.sit_w,
                               rising=not self.seated)
        else:
            sit_w = self.sit_w
            sitting = sit_pose(self.seat, self.clock)
        stand_w = (1.0 - sit_w) * (1.0 - self.air_w)
        pose = mix([(1.0 - sit_w, mix([(1.0 - self.air_w, ground),
                                        (self.air_w, air_pose(self.vz > 0))])),
                    (sit_w, sitting)])
        rots, pos = bone_matrices(pose)
        if stand_w > 0.0:
            # The lower sole on the floor, as much as he is standing (the
            # gait places its feet itself: only its running flight stays
            # off the floor).
            h = sole_height(rots, pos)
            if h > 0.0:
                h *= 1.0 - gait_w
            pos = pos - np.array([0.0, 0.0, h * stand_w])
        if self.pole_w > 0.0 and self._holding is not None:
            # Onto the pole or the ladder, and off it: from how he stands to
            # how he climbs, leaning as it leans.
            w = self.pole_w * self.pole_w * (3.0 - 2.0 * self.pole_w)
            rots, pos = bone_matrices(mix([(1.0 - w, pose), (w, self._holding)]))
            if self.lean:
                a = math.atan(self.lean) * w
                c, s = math.cos(a), math.sin(a)
                tilt = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])
                rots, pos = tilt @ rots, pos @ tilt.T
        self._frame = (rots, pos)
        self._tris = None

    def triangles(self):
        """The posed figure in the world (cached until the next frame)."""
        if getattr(self, "_frame", None) is None:
            self._pose_now(0.0, 0.0)
        if self._tris is None:
            at = self.pos.copy()
            at[2] = getattr(self, "draw_z", at[2])
            self._tris = self.figure.triangles(self._frame, at, self.heading)
            self._normals = self.figure.normals
            self._colors = self.figure.colors
            if self.gesture is not None and self.gesture[0] == "plan":
                self._hold_sheet(at)
        return self._tris

    def _hold_sheet(self, at) -> None:
        """The drawing he looks at, in his hand: unfolded as he takes it."""
        tris, normals, colors = PLAN_SHEET.held(self._frame, self.gesture_w)
        h = self.heading - math.pi / 2.0
        c, s = math.cos(h), math.sin(h)
        world = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
        self._tris = np.concatenate([self._tris, (tris @ world.T + at).astype(
            self._tris.dtype)])
        self._normals = np.concatenate([self._normals, (normals @ world.T).astype(
            self._normals.dtype)])
        self._colors = np.concatenate([self._colors, colors.astype(
            self._colors.dtype)])

    def draw(self, viewport):
        """The mesh overlay: the engineer, unless the camera is in his head."""
        if self.cam_eff < 0.55:
            return None
        tris = self.triangles()
        return tris, self._colors, self._normals

    # ---- the camera ------------------------------------------------------------------
    def _camera_ray(self):
        """``(target, d)``: the point the camera looks at (over his head)
        and the unit direction it looks along."""
        tz = self.eye_z + EYE - 0.55 * self.sit_w
        target = np.array([self.pos[0], self.pos[1], tz])
        cp, sp = math.cos(self.cam_pitch), math.sin(self.cam_pitch)
        d = np.array([cp * math.cos(self.cam_yaw), cp * math.sin(self.cam_yaw),
                      -sp])
        return target, d

    #: The farthest the wheel takes the camera from him (a start from a far
    #: view may begin farther; the wheel then only brings it nearer).
    CAM_FAR = 12.0
    #: Seconds the view the user had glides into the one that follows him,
    #: once he moves or the camera is turned.
    CAM_GLIDE = 0.8

    def _frame_from_view(self, e, tg) -> None:
        """Start from the view the user had: the follow camera takes the
        distance and angle from which the view saw him, and the view stays
        exactly as it was until he moves (Marco, 14-12: «el ingeniero 3D
        debería estar en esa misma vista»). Then it glides onto him."""
        self._hold = None
        eye0 = np.array([e.x(), e.y(), e.z()], dtype=np.float64)
        tg0 = np.array([tg.x(), tg.y(), tg.z()], dtype=np.float64)
        self.eye_z = self.pos[2]
        head = np.array([self.pos[0], self.pos[1],
                         self.pos[2] + EYE - 0.55 * self.sit_w])
        v = head - eye0
        dist = float(np.linalg.norm(v))
        if dist < 1e-6 or not np.all(np.isfinite(v)):
            return
        flat = math.hypot(v[0], v[1])
        if flat > 1e-6:
            self.cam_yaw = math.atan2(v[1], v[0])
            self.heading = self.cam_yaw + math.pi
        self.cam_pitch = max(-0.45, min(1.25, math.atan2(-v[2], flat)))
        self.cam_dist = max(0.6, dist)
        self._hold = {"eye": eye0, "target": tg0, "w": 1.0, "going": False,
                      "pose": (self.cam_yaw, self.cam_pitch, self.cam_dist),
                      "pos": self.pos[:2].copy()}

    def _hold_weight(self, dt) -> float:
        """How much of the user's own view still shows (1 → 0)."""
        h = getattr(self, "_hold", None)
        if h is None:
            return 0.0
        if not h["going"]:
            moved = float(np.hypot(*(self.pos[:2] - h["pos"]))) > 0.02
            turned = (self.cam_yaw, self.cam_pitch, self.cam_dist) != h["pose"]
            if moved or turned or self.seated or self.to_seat is not None \
                    or not self.on_ground:
                h["going"] = True
        if h["going"] and dt > 0.0:
            h["w"] -= dt / self.CAM_GLIDE
        if h["w"] <= 0.0:
            self._hold = None
            return 0.0
        t = h["w"]
        return t * t * (3.0 - 2.0 * t)           # smoothstep

    def _place_camera(self, dt) -> None:
        # The camera follows his height eased: a stair is a step, not a jolt.
        k = 1.0 if dt <= 0.0 else min(1.0, dt * 12.0)
        self.eye_z += (self.pos[2] - self.eye_z) * k
        target, d = self._camera_ray()
        allowed = self.cam_dist
        hit = self._ray(target, -d, self.cam_dist + 0.3)
        if hit is not None:
            allowed = max(0.3, min(self.cam_dist, hit - 0.25))
        if allowed < self.cam_eff or dt <= 0.0:
            self.cam_eff = allowed          # in front of the wall at once
        else:
            self.cam_eff += (allowed - self.cam_eff) * min(1.0, dt * 4.0)
        eye = target - d * self.cam_eff
        w = self._hold_weight(dt)
        if w > 0.0:
            h = self._hold
            eye = eye + (h["eye"] - eye) * w
            target = target + (h["target"] - target) * w
        self.eye = eye
        self.app.place_camera(tuple(eye), tuple(target))

    # ---- the gamepad (Preferences ▸ Navigation ▸ Gamepad) ----------------------
    #: The look stick at full tilt: radians a second.
    PAD_TURN = 2.6
    PAD_TILT = 1.6

    def on_gamepad(self, sample, dt) -> bool:
        """The sticks, as a game has them: the left one walks (pushed part
        way, slower), the right one turns the camera round him. Dead zone
        and curve already applied by the window."""
        self.pad_move = (float(sample.left_y), float(sample.left_x))
        self.pad_look = (float(sample.right_x), float(sample.right_y))
        if not any(self.pad_move):
            self.pad_run = False             # sprint lasts while he moves
        rx, ry = self.pad_look
        if rx or ry:
            self.cam_yaw -= rx * self.PAD_TURN * dt
            self.cam_pitch = max(-0.45, min(1.25,
                                            self.cam_pitch - ry * self.PAD_TILT * dt))
        return True

    def on_gamepad_button(self, name, down) -> bool:
        """The buttons most games use: A jumps, B sits down and gets up, X
        held goes through (E), L3 runs, LB / RB bring the camera nearer /
        further, Start leaves."""
        if name == "x":
            (self.keys.add if down else self.keys.discard)(K_E)
            return True
        if not down:
            return True
        if name == "a":
            self.jump()
        elif name == "b":
            self.toggle_sit()
        elif name == "left_stick":
            self.pad_run = not self.pad_run
        elif name == "lb":
            self.on_wheel(2, 0, 0)
        elif name == "rb":
            self.on_wheel(-2, 0, 0)
        elif name == "back":
            self.toggle_help()
        elif name == "y":
            self.open_door()
        elif name == "start":
            self.stop()
        return True

    # ---- input ----------------------------------------------------------------------
    def on_key(self, key, pressed, modifiers, text) -> None:
        key = int(key)
        if pressed:
            self.keys.add(key)
            if key == K_SPACE:
                self.jump()
            elif key == K_C:
                self.toggle_sit()
            elif key == K_H:
                self.toggle_help()
            elif key == K_F:
                self.open_door()
            elif key in GESTURES:
                self.do_gesture(GESTURES[key])
        else:
            self.keys.discard(key)

    def on_look(self, dx, dy) -> None:
        """Turn the camera round him by a mouse move of ``dx, dy`` pixels."""
        self.cam_yaw -= dx * 0.008
        self.cam_pitch = max(-0.45, min(1.25, self.cam_pitch + dy * 0.007))

    def on_wheel(self, steps, x, y) -> bool:
        far = max(self.CAM_FAR, self.cam_dist)   # a far start: only nearer
        self.cam_dist = max(0.6, min(far, self.cam_dist * 0.88 ** steps))
        return True

    def on_mouse(self, kind, x, y, button, modifiers) -> bool:
        """The pointer stays free: dragging with a button held turns the
        camera round him; a click on a door or a dynamic component works
        it; a plain move does nothing."""
        if kind == "press":
            self._drag = self._pressed = (x, y)
        elif kind == "release":
            at, self._drag = getattr(self, "_pressed", None), None
            if at is not None and math.hypot(x - at[0], y - at[1]) < 4.0:
                self._click_at(x, y)
        elif kind == "move" and getattr(self, "_drag", None) is not None:
            lx, ly = self._drag
            self._drag = (x, y)
            self.on_look(x - lx, y - ly)
        return True

    # ---- 2D overlays -------------------------------------------------------------------
    #: The keys show this long after Play, then fade out in HELP_FADE; H (or
    #: the pad's Back) brings them back and hides them again.
    HELP_SHOW = 6.0
    HELP_FADE = 1.0

    def toggle_help(self) -> None:
        shown = self._help_alpha() > 0.5
        self.help_pinned = not shown
        self.help_until = self.clock if shown else float("inf")

    def _help_alpha(self) -> float:
        """How much of the keys' box shows now (0…1)."""
        if self.help_pinned:
            return 1.0
        left = self.help_until - self.clock
        return max(0.0, min(1.0, left / self.HELP_FADE))

    def paint_help(self, viewport, painter) -> None:
        """The keys, in a box in the lower left corner — for a few seconds
        after Play, then only a small «H — keys» that brings them back."""
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QFont, QFontMetrics
        alpha = self._help_alpha()
        if alpha <= 0.0:
            lines = [self.t.get("help_hint", ("H", "keys"))]
            alpha = 0.55
        else:
            lines = self.t["help"]
        painter.save()
        painter.setOpacity(alpha)
        font = QFont(painter.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() * 0.95))
        painter.setFont(font)
        fm = QFontMetrics(font)
        keys_w = max(fm.horizontalAdvance(k) for k, _v in lines)
        text_w = max(fm.horizontalAdvance(v) for _k, v in lines)
        lh = fm.height() + 2
        pad = 10
        w = keys_w + text_w + 3 * pad
        h = lh * len(lines) + 2 * pad
        box = QRectF(12, viewport.height() - h - 12, w, h)
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(20, 24, 30, 175))
        painter.drawRoundedRect(box, 8, 8)
        for i, (k, v) in enumerate(lines):
            y = box.top() + pad + i * lh
            painter.setPen(QColor(255, 176, 80))
            painter.drawText(QRectF(box.left() + pad, y, keys_w, lh),
                             Qt.AlignLeft | Qt.AlignVCenter, k)
            painter.setPen(QColor(235, 238, 242))
            painter.drawText(QRectF(box.left() + 2 * pad + keys_w, y, text_w + 4, lh),
                             Qt.AlignLeft | Qt.AlignVCenter, v)
        painter.restore()

    def paint_map(self, viewport, painter) -> None:
        if self.minimap is not None:
            self.minimap.paint(viewport, painter, self.pos, self.heading,
                               self.cam_yaw)
