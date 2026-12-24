# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Undo / redo history using the command pattern, over the shared-vertex mesh.

Every mutation that should be reversible goes through a :class:`Command`
subclass. The viewport owns a :class:`History` that maintains the undo and redo
stacks. Tools call ``viewport.history.execute(...)`` rather than mutating the
scene directly.

Commands mutate ``scene.mesh`` (welding, incidence) and resolve the geometry
they act on **by position at do-time**, so the position-based plans that
:mod:`core.edits` builds (against a throwaway simulation) execute correctly
onto the real mesh — and undo re-links the very objects that were removed,
preserving identity for any references other commands hold.

Why a command stack and not snapshots? Commands store only the delta, so memory
cost stays proportional to the action, not to the model size.
"""
from __future__ import annotations

import copy
import dataclasses
import gc
import os as _os
import time as _time_mod
from abc import ABC, abstractmethod
from collections import Counter
from pathlib import Path as _Path
from typing import Iterable, Optional

_PERF = bool(_os.environ.get("INGETRAZO_PERF"))
_perf_file = None


def _plog(tag: str, ms: float, extra: str = "", floor: float = 100.0) -> None:
    """Same log the viewport telemetry writes (P0): any COMMAND slower than
    the floor lands here with its class name, so a sticky edit names its
    culprit without a profiler round-trip.

    Every line carries the writer's **pid**. One log file collects whatever is
    running — a second window opened to compare a fix, an offscreen repro
    script — and without it two builds' numbers interleave into one
    indistinguishable stream (which has already sent one reading the wrong
    way). ``$INGETRAZO_PERF_LOG`` overrides the path when a run wants its own
    file."""
    global _perf_file
    if not _PERF or ms < floor:
        return
    if _perf_file is None:
        path = _os.environ.get("INGETRAZO_PERF_LOG")
        _perf_file = open(_Path(path) if path
                          else _Path.home() / "ingetrazo-perf.log",
                          "a", buffering=1)
    _perf_file.write(f"{_time_mod.strftime('%H:%M:%S')} [{_os.getpid()}] "
                     f"{tag} {ms:.0f}ms"
                     f"{' ' + extra if extra else ''}\n")

from PySide6.QtGui import QMatrix4x4, QVector3D

from core.group import Group
from core.materials import has_own_material
from core.mesh import (PAINT_KEYS, Edge, Face, Mesh, Vertex, edge_flags,
                       edge_is_plain, stamp_edge_flags, unwatch_mesh,
                       watch_mesh)
from core.topology import (
    _key,
    _loop_edges,
    carve_loop_by_chords,
    defects_near,
    find_containing_face,
    fold_nonplanar_faces,
    heal_overlapping_faces,
    hole_merged_with_loop,
    loop_inside_face,
    new_defects,
    orient_coplanar_faces,
    orphaned_edges_at,
    subtract_loop_from_face,
    winding_footprint,
)


def _find_face_by_loop(mesh, loop_positions) -> Optional[Face]:
    """The mesh face whose outer loop matches ``loop_positions`` (by key), or
    ``None``. Used to resolve a command's target face against the live mesh."""
    target = frozenset(_key(p) for p in loop_positions)
    # A match has its corners in ``target``: the mesh's mirror names the
    # faces with a corner there, and only those are asked, in the same
    # order.
    from core import mesh_mirror
    near = mesh_mirror.faces_near_keys(mesh, target, False)
    if near is None:
        return _find_face_by_loop_py(mesh.faces, target)
    found = _find_face_by_loop_py(near, target)
    if mesh_mirror.checking():
        mesh_mirror.same("face by loop", found,
                         _find_face_by_loop_py(mesh.faces, target))
    return found


def _find_face_by_loop_py(faces, target) -> Optional[Face]:
    """The first of ``faces`` whose outer loop's keys are ``target``."""
    # A match has every corner in ``target`` — its first one too, and at
    # least as many corners as ``target`` has keys: one key per face first,
    # not all of them (~0.1 s a call inside a 9 674-face group, 18-11).
    # Same faces asked in the same order: the same answer.
    n = len(target)
    for f in faces:
        loop = f.loop
        if len(loop) < n or not loop or _key(loop[0].position) not in target:
            continue
        if frozenset(_key(p) for p in f.vertices) == target:
            return f
    return None


class CommandRejected(Exception):
    """A command declining to happen, on purpose: it has put the scene back
    the way it found it and says why in plain words. :class:`History` takes
    it as a no-op — nothing on the undo stack, nothing in the error log —
    and keeps the reason in ``last_rejected`` for the tool to show."""


class Command(ABC):
    """Abstract reversible operation against a :class:`Scene`."""

    #: Whether doing or undoing it leaves every material where it was —
    #: which ones the model wears (see ``History.paint_cv``).
    keeps_paint = False
    #: Whether doing or undoing it only puts groups in the model or takes
    #: them out, whole, and leaves every group that stays as it was — its
    #: Browser row, the paint of its faces (see ``History.groups_cv``).
    keeps_groups = False

    @abstractmethod
    def do(self, scene) -> None:
        """Apply the operation."""

    @abstractmethod
    def undo(self, scene) -> None:
        """Reverse the operation."""


def mesh_from_arrays(vertices, faces, smooth: bool = True):
    """A new :class:`Mesh` from ``vertices`` (V, 3) metres and ``faces`` —
    one sequence of vertex indices per face, or an (F, k) array — built in
    one vectorized pass (#1878). With ``smooth`` every edge shared by two
    faces is soft, so the surface shades round (and its seams hide)."""
    import numpy as np
    from core.mesh import Mesh
    verts = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    if isinstance(faces, np.ndarray) and faces.ndim == 2:
        flat = faces.astype(np.int64).ravel()
        sizes = np.full(len(faces), faces.shape[1], dtype=np.int64)
    else:
        rings = [np.asarray(f, dtype=np.int64) for f in faces]
        sizes = np.array([len(r) for r in rings], dtype=np.int64)
        flat = (np.concatenate(rings) if rings
                else np.zeros(0, dtype=np.int64))
    if len(sizes) and (sizes.min() < 3 or flat.min() < 0
                       or flat.max() >= len(verts)):
        raise ValueError("faces need 3 or more valid vertex indices")
    mesh = Mesh()
    if len(sizes):
        mesh.add_faces_bulk(verts[flat], sizes,
                            np.ones(len(sizes), dtype=np.int64))
    if smooth:
        for e in mesh.edges:
            if len(e.faces) >= 2:
                e.soft = True
    return mesh


class ReplaceGroupMeshCommand(Command):
    """Give ``group`` another mesh, undoably: the old mesh object is kept
    and comes back on undo, so nothing is rebuilt either way (#1878)."""

    def __init__(self, group, mesh) -> None:
        self.group = group
        self.mesh = mesh
        self._old = None

    def do(self, scene) -> None:
        self._old = self.group.mesh
        self.group.mesh = self.mesh
        scene.version += 1

    def undo(self, scene) -> None:
        if self._old is not None:
            self.group.mesh = self._old
            scene.version += 1


class SetPluginDataCommand(Command):
    """Replace one extension's document data (``scene.plugin_data[key]``),
    undoably. ``value`` None removes the key. Values are copied through JSON
    both ways, so neither the caller nor the history can alias them."""

    def __init__(self, key: str, value) -> None:
        import json
        self.key = str(key)
        self.value = None if value is None else json.loads(json.dumps(value))
        self._had = False
        self._before = None

    def do(self, scene) -> None:
        import json
        data = scene.plugin_data
        self._had = self.key in data
        self._before = (json.loads(json.dumps(data[self.key]))
                        if self._had else None)
        if self.value is None:
            data.pop(self.key, None)
        else:
            data[self.key] = json.loads(json.dumps(self.value))
        scene.version += 1

    def undo(self, scene) -> None:
        import json
        if self._had:
            scene.plugin_data[self.key] = json.loads(json.dumps(self._before))
        else:
            scene.plugin_data.pop(self.key, None)
        scene.version += 1


class SetVariablesCommand(Command):
    """Replace the model's variables (``scene.variables``, the names a
    calculation after «=» reads), undoably: the Variables panel's every
    edit. ``variables`` is ``{name: text}`` in the order to keep."""

    def __init__(self, variables: dict) -> None:
        self.variables = {str(k): str(v) for k, v in dict(variables).items()}
        self._before: dict = {}

    def do(self, scene) -> None:
        self._before = dict(getattr(scene, "variables", None) or {})
        scene.variables = dict(self.variables)
        scene.version += 1

    def undo(self, scene) -> None:
        scene.variables = dict(self._before)
        scene.version += 1


class History:
    """Undo/redo stacks. ``execute`` is TRANSACTIONAL: if a command throws
    mid-mutation, the mesh is restored to its pre-command state, the failure
    is logged (stderr + ``error_log`` file), and nothing lands on the undo
    stack — a failed operation must be a no-op, never a half-committed mess
    (an aas.igz-style aborted draw left a quarter circle, an unsplit face and
    a duplicated edge behind, with the traceback swallowed by the Qt event
    loop). Same fail-safe doctrine as the BIM push guard, one level up."""

    #: Where failed-command tracebacks are appended: the user's log folder
    #: (core.paths.user_log_dir — writable even when the app is installed
    #: under Program Files), so the user can just send the file.
    error_log = "ingetrazo-errors.log"

    @staticmethod
    def default_error_log() -> str:
        from core.paths import user_log_dir
        return str(user_log_dir() / "ingetrazo-errors.log")

    #: How many steps back the history keeps; the oldest fall off the
    #: front. Every command carries a mesh snapshot, so on a big model the
    #: stack is where the memory goes (issue #56, @pacaeiro: «an option to
    #: control number of Undo Steps, start thinking in ways of improving
    #: performance»). Preferences ▸ General sets it; 0 = unlimited.
    max_steps: int = 200

    def __init__(self, scene) -> None:
        self.scene = scene
        self.undo_stack: list[Command] = []
        self.redo_stack: list[Command] = []
        #: Message describing the last rolled-back failure (UI may flash it).
        self.last_error: Optional[str] = None
        #: Why the last command declined to happen (:class:`CommandRejected`).
        self.last_rejected: Optional[str] = None
        #: The content version up to which nothing but commands that keep
        #: paint changed the model since the materials panel last scanned
        #: it (it sets this): a Move needs no new scan — 0.4 s on the plant
        #: of #158. Anything else, history or not, leaves it behind.
        self.paint_cv = None
        #: The same, for the Browser's rows (views/outliner.py): a command
        #: that keeps paint moves things, and no row shows where a thing is.
        self.rows_cv = None
        #: Per reader («paint» the materials panel, «rows» the Browser), the
        #: content version up to which nothing but commands that keep paint
        #: or keep groups changed the model since that reader last went
        #: through it all: a Delete or a Paste only adds or takes away an
        #: object or two, and the reader need not go through the 21 406
        #: others again (#158). The reader sets its own entry.
        self.groups_cv: dict = {}
        #: The same, for the BIM takeoff (views/tray.py BimPanel): commands
        #: that keep paint keep every face's and group's tags too, so a
        #: takeoff that found nothing tagged still finds nothing — a Move
        #: on the plant of #158 need not walk its 21 406 groups for tags.
        self.tags_cv = None
        #: Where a notice goes that is not an error (a hand-edited opening
        #: left alone): the viewport points it at its status bar.
        self.on_notice = None

    def _keep_paint_cv(self, cmd, before) -> None:
        if before is None:
            return
        keeps = getattr(cmd, "keeps_paint", False)
        if not (keeps or getattr(cmd, "keeps_groups", False)):
            return
        cv = getattr(self.scene, "content_version", None)
        if keeps:
            if self.paint_cv == before:
                self.paint_cv = cv
            if self.rows_cv == before:
                self.rows_cv = cv
            if self.tags_cv == before:
                self.tags_cv = cv
        for k, v in self.groups_cv.items():
            if v == before:
                self.groups_cv[k] = cv

    def context_changed(self, before) -> None:
        """A group opened or closed (content version ``before`` → now):
        what the model wears is the same — the meshes that changed (an
        instance's world copy, a container's matrix pushed down, a copy
        shared back) are read again by their serial — so the Materials
        panel keeps its scan: on the plant of #158 it read 2 722 meshes
        again, ~0.35 s each way."""
        cv = getattr(self.scene, "content_version", None)
        if before is None:
            return
        # The Browser's rows too: only the open path's and the copies of a
        # component whose count moved read differently (see
        # OutlinerPanel.refresh).
        for k in ("paint", "rows"):
            if self.groups_cv.get(k) == before:
                self.groups_cv[k] = cv

    def execute(self, cmd: Command) -> bool:
        """Run *cmd* and push it on the undo stack. Returns ``True`` when it
        ran, ``False`` when it was refused (``last_rejected``) or failed and
        was rolled back (``last_error``) — nothing then reached the stack."""
        _t0 = _time_mod.perf_counter() if _PERF else 0.0
        mesh = self.scene.mesh
        if (type(cmd) is SnapshotMutation and cmd.mutate is None
                and cmd.after is not None and cmd._target(self.scene) is mesh):
            # A staged commit (``from_states``): the model already shows
            # the command's result, which it holds — the rollback state
            # would be a second copy of that.
            snapshot = cmd.after
        else:
            snapshot = mesh.capture_state()
        if _PERF:
            _plog("command.snapshot",
                  (_time_mod.perf_counter() - _t0) * 1000.0,
                  extra=type(cmd).__name__)
        self.last_rejected = None
        before = getattr(self.scene, "content_version", None)
        objs_before = self._objects_before_for(cmd, snapshot)
        from core import openings
        openings_before = openings.records(self.scene)
        try:
            if _ROLLBACK_AS_BEFORE.get(type(cmd)) is type(cmd).do:
                # The command's own «before» would be a second copy of the
                # very state just captured: it takes this one. Only while
                # ``do`` is still ours: an extension or a test that put its
                # own ``do`` on the class gets the plain call it was written
                # for.
                cmd.do(self.scene, _rollback_snapshot=snapshot)
            else:
                cmd.do(self.scene)
            self._tag_new_objects(objs_before)
        except CommandRejected as exc:
            self.scene.mesh.restore_state(snapshot)
            self.scene.version += 1
            self.last_error = None
            self.last_rejected = str(exc)
            return False
        except Exception as exc:
            self.scene.mesh.restore_state(snapshot)
            self.scene.selection.clear()
            self.scene.version += 1
            self.last_error = f"{type(cmd).__name__}: {exc}"
            self._log_failure(cmd, exc)
            return False
        self.last_error = None
        if _PERF:
            _plog("command", (_time_mod.perf_counter() - _t0) * 1000.0,
                  extra=type(cmd).__name__)
        # Remember which mesh was active (the loose one, or a group being
        # edited): undo/redo re-enter that context so a snapshot restore never
        # lands on the wrong mesh after the user exits the group.
        cmd._history_mesh = self.scene.mesh
        # Components that cut an opening (core/openings.py): whatever this
        # command did to them — moved, copied, erased, unmarked — their
        # holes follow, in this same undo step. The follow-up rides on the
        # command (``_followers``) instead of wrapping it, so a tool that
        # looks for its own command on top of the stack (a hot retype)
        # still finds it.
        self._follow_openings(cmd, openings_before)
        # The followers run after the tagging above, and a cut or healed
        # opening draws its own rim edges and reveal faces (#1366: that
        # geometry is new too, so it takes the active layer as well).
        self._tag_new_objects(objs_before)
        self._follow_platforms(cmd)
        self._follow_live_pieces(cmd)
        self._keep_paint_cv(cmd, before)
        self.undo_stack.append(cmd)
        cap = int(getattr(self, "max_steps", 0) or 0)
        if cap > 0 and len(self.undo_stack) > cap:
            del self.undo_stack[:len(self.undo_stack) - cap]
        self.redo_stack.clear()
        self._sync_live_cuts()
        self._rebind_dimensions()
        return True

    def _follow_platforms(self, cmd) -> None:
        """Terrains with live platforms (core/terrain_platform.py): made
        again when a platform changed, settled when something else edited
        the ground - in this same undo step."""
        from core import terrain_platform
        try:
            made = terrain_platform.follow(self.scene)
        except Exception as exc:  # noqa: BLE001 - the command itself stands
            self._log_failure(cmd, exc)
            return
        if not made:
            return
        cmd._followers = list(getattr(cmd, "_followers", None) or ()) + made
        if callable(self.on_notice) and any(m.settled for m in made):
            from core.i18n import tr
            self.on_notice(tr(
                "The terrain was edited by hand: its platforms stay where "
                "they are, and are no longer editable"))

    def _follow_openings(self, cmd, openings_before) -> None:
        from core import openings
        cmd._followers = []
        try:
            follow = openings.follow(self.scene, openings_before)
        except Exception as exc:  # noqa: BLE001 — the command itself stands
            self._log_failure(cmd, exc)
            return
        if follow is None:
            return
        cmd._followers = [follow]
        if not callable(self.on_notice):
            return
        from core.i18n import tr
        if follow.edited:
            self.on_notice(tr(
                "The opening of {name} was edited by hand: it was left as "
                "it is", name=follow.edited[0]))
        elif follow.refused:
            self.on_notice(tr(
                "{name} is a component with other copies: Make Unique to "
                "cut an opening in it", name=follow.refused[0]))

    def _follow_live_pieces(self, cmd) -> None:
        """Live pieces (core/live_cut.py) whose object this command took
        away show again, in this same undo step: undo hides them and they
        act on their object again."""
        from core import live_cut
        try:
            pieces = live_cut.stray_pieces(self.scene)
            if not pieces:
                return
            release = live_cut.ReleasePiecesCommand(pieces)
            release.do(self.scene)
        except Exception as exc:  # noqa: BLE001 - the command itself stands
            self._log_failure(cmd, exc)
            return
        cmd._followers = list(getattr(cmd, "_followers", None) or ()) + [
            release]

    def _sync_live_cuts(self) -> None:
        """After every command, undo and redo: the holes of live cuts
        (core/live_cut.py) follow whatever just changed. Never the reason a
        command fails: at worst a hole is out of date."""
        from core import live_cut
        try:
            live_cut.sync(self.scene)
        except Exception as exc:  # noqa: BLE001
            self._log_failure(self, exc)

    def _rebind_dimensions(self) -> None:
        """After every command, undo and redo: a dimension whose vertex
        changed meshes (Make Group, Explode, a component conversion) takes
        the vertex now standing where its endpoint was — BEFORE anything
        else moves it. Leaving it to the next read was too late when a
        scale followed in the same breath. Cheap: a hold that is alive is
        a dictionary lookup and an identity test."""
        for dim in getattr(self.scene, "dimensions", None) or ():
            refresh = getattr(dim, "refresh_anchors", None)
            if refresh is not None:
                refresh(self.scene)

    def _log_failure(self, cmd: Command, exc: Exception) -> None:
        import datetime
        import sys
        import traceback

        text = (f"[{datetime.datetime.now().isoformat(timespec='seconds')}] "
                f"command {type(cmd).__name__} failed and was rolled back:\n"
                f"{''.join(traceback.format_exception(exc))}\n")
        if sys.stderr is not None:
            print(text, file=sys.stderr)
        path = self.error_log
        if path == History.error_log:            # the default: user log dir
            try:
                path = self.default_error_log()
            except Exception:  # noqa: BLE001 — logging never breaks a command
                path = self.error_log
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            pass

    def amend_last(self, cmd: Command, extra: Command) -> bool:
        """Refine ``cmd``, the last step, with ``extra`` inside that same
        undo step (#1881): a light result shown at once, the full one built
        a moment later. ``extra`` runs through :meth:`execute` (rolled back
        if it fails) and rides on ``cmd`` as a follower, so one Undo takes
        both away and Redo brings both back. False, and nothing done, when
        ``cmd`` is no longer on top (another step came in between, or it
        was undone), when the user opened or closed a group since, or when
        ``extra`` failed."""
        if (not self.undo_stack or self.undo_stack[-1] is not cmd
                or self.redo_stack
                or getattr(cmd, "_history_mesh", None) is not self.scene.mesh):
            return False
        self.undo_stack.pop()
        try:
            ok = self.execute(extra)
            if ok:
                self.undo_stack.pop()               # extra itself
                cmd._followers = (list(getattr(cmd, "_followers", None)
                                       or ()) + [extra]
                                  + list(getattr(extra, "_followers", None)
                                         or ()))
        finally:
            self.undo_stack.append(cmd)
        return ok

    def as_one_step(self, fn):
        """Run ``fn()``, which executes commands of its own on this history,
        and leave them as ONE undo step; if it raises, what it did is undone
        and the exception goes on. Returns ``(what fn returned, whether it
        made a step)``.

        For code that already works through the history (an extension's
        action, asked for by an agent). ``SnapshotImport`` is for a script
        that changes the scene directly: around commands it would add a step
        over theirs. The later commands ride on the first as followers, as
        in :meth:`amend_last`."""
        before, redo = list(self.undo_stack), list(self.redo_stack)
        own_cap = self.__dict__.get("max_steps")
        cap = int(self.max_steps or 0)
        self.max_steps = 0              # nothing falls off while it runs
        try:
            try:
                result = fn()
            except BaseException:
                while (len(self.undo_stack) > len(before)
                       and self.undo_stack[len(before) - 1:len(before)]
                       == before[-1:]):
                    self.undo()
                if self.undo_stack == before:
                    self.redo_stack[:] = redo
                raise
        finally:
            if own_cap is None:
                del self.max_steps
            else:
                self.max_steps = own_cap
        made = self.undo_stack[len(before):]
        if not made or self.undo_stack[:len(before)] != before:
            return result, bool(made)
        first = made[0]
        # Steps made inside different groups stay apart: undo enters the
        # mesh of one.
        if all(getattr(c, "_history_mesh", None)
               is getattr(first, "_history_mesh", None) for c in made):
            followers = list(getattr(first, "_followers", None) or ())
            for cmd in made[1:]:
                followers += [cmd, *(getattr(cmd, "_followers", None) or ())]
            if followers:
                first._followers = followers
            del self.undo_stack[len(before) + 1:]
        if cap > 0 and len(self.undo_stack) > cap:
            del self.undo_stack[:len(self.undo_stack) - cap]
        return result, True

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        cmd = self.undo_stack.pop()
        before = getattr(self.scene, "content_version", None)

        def back():
            for f in reversed(getattr(cmd, "_followers", None) or ()):
                f.undo(self.scene)
            cmd.undo(self.scene)
        self._in_command_mesh(cmd, back)
        self._keep_paint_cv(cmd, before)
        self.redo_stack.append(cmd)
        self._sync_live_cuts()
        self._rebind_dimensions()
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        cmd = self.redo_stack.pop()
        before = getattr(self.scene, "content_version", None)
        objs_before = self._objects_before()

        def again():
            cmd.do(self.scene)
            for f in getattr(cmd, "_followers", None) or ():
                f.do(self.scene)
        self._in_command_mesh(cmd, again)
        self._keep_paint_cv(cmd, before)
        self._tag_new_objects(objs_before)
        self.undo_stack.append(cmd)
        self._sync_live_cuts()
        self._rebind_dimensions()
        return True

    def _objects_before_for(self, cmd, snapshot) -> set:
        """The objects in the document before ``cmd`` runs — the «before» of
        :func:`core.layers.tag_new_objects`.

        Usually the live model: a command runs on the model as it is. A staged
        commit (:class:`SnapshotMutation` built by ``from_states``) is the
        exception — the model already shows its result when it is executed, so
        read off the live model the pushed cap and walls would count as
        already there and the #1366 tagging would find nothing new to tag
        (#1675). Its own ``before`` snapshot is the clean model, so the
        «before» is read off that instead: restore it, read the identities,
        restore the staged model. Restores keep object identity, so nothing
        is lost either way.
        """
        before_state = getattr(cmd, "before", None)
        if not isinstance(cmd, SnapshotMutation) or before_state is None:
            return self._objects_before()
        from core.layers import DEFAULT_LAYER, active_layer
        if active_layer(self.scene) == DEFAULT_LAYER:
            # No layer active: the «before» is the guides, dimensions and
            # texts, whichever model the mesh shows — two restores of the
            # whole mesh for nothing.
            return self._objects_before()
        mesh = self.scene.mesh
        mesh.restore_state(before_state)
        try:
            return self._objects_before()
        finally:
            mesh.restore_state(snapshot)

    def _objects_before(self):
        """The objects in the document before a command runs. With no
        layer active only the guides, dimensions and texts (they go to
        their automatic layers), so the default case never walks the
        groups."""
        from core.layers import (DEFAULT_LAYER, active_layer, auto_ids,
                                 object_ids)
        if active_layer(self.scene) == DEFAULT_LAYER:
            return auto_ids(self.scene)
        return object_ids(self.scene)

    def _tag_new_objects(self, before) -> None:
        """The objects a command made go onto the active layer
        (core.layers) — groups, components, dimensions, texts and the
        loose lines and faces it drew (#1366). Done here, after the
        command, so every tool gets it without knowing about layers."""
        if before is None:
            return
        from core.layers import tag_new_objects
        if tag_new_objects(self.scene, before):
            _dirty_group_chunks(self.scene)
            self.scene.version += 1

    def _in_command_mesh(self, cmd, fn) -> None:
        """Run ``fn`` with ``scene.mesh`` pointing at the mesh the command was
        executed against (group-edit context correctness)."""
        target = getattr(cmd, "_history_mesh", None)
        if target is None or target is self.scene.mesh:
            fn()
            return
        # A closed mesh changes: an attrs swap (a paint undone after leaving
        # its group) bumps no serial by itself, and the viewport's placement
        # caches would keep drawing the old bake.
        target._mut_serial += 1
        current = self.scene.mesh
        self.scene.mesh = target
        try:
            fn()
        finally:
            self.scene.mesh = current

    def clear(self) -> None:
        self.undo_stack.clear()
        self.redo_stack.clear()


# ---- Concrete commands ------------------------------------------------------

class AddEdgeCommand(Command):
    """Add a single edge. The mesh always welds and dedups, so a coincident
    edge is reused rather than duplicated; ``_owned`` records whether this
    command actually created the edge, so undo only removes an edge it owns
    (never the pre-existing one it merged into)."""

    def __init__(self, a: QVector3D, b: QVector3D, merge: bool = True,
                 soft: bool | None = None, curve: int | None = None,
                 material=None, polygon: bool | None = None) -> None:
        self.a = QVector3D(a)
        self.b = QVector3D(b)
        self.merge = merge  # kept for API parity; the mesh never duplicates
        # Optional flags stamped on the resulting edge — used when a split
        # replaces a curve/soft edge with sub-edges, so the pieces inherit.
        self.soft = soft
        self.curve = curve
        self.polygon = polygon
        self.material = copy.deepcopy(material) if material else None
        self._existing_paint = None
        self.edge: Optional[Edge] = None
        self._owned = False

    def _stamp(self, edge) -> None:
        if self.soft is not None:
            edge.soft = self.soft
        if self.curve is not None:
            edge.curve = self.curve
        if self.polygon is not None:
            edge.polygon = self.polygon
        if self.material is not None:
            if not self._owned:
                self._existing_paint = (edge, copy.deepcopy(edge.material))
            edge.material = copy.deepcopy(self.material)

    def do(self, scene) -> None:
        m = scene.mesh
        if self._owned and self.edge is not None:
            m.relink_edge(self.edge)  # redo of an edge this command owns
            self._stamp(self.edge)
            scene.version += 1
            return
        v0 = m.vertex_at(self.a)
        v1 = m.vertex_at(self.b)
        pre = m.find_edge(v0, v1) if (v0 is not None and v1 is not None) else None
        if pre is not None:
            # The mesh already has this edge — merged no-op. Own nothing, so
            # ``self.edge`` stays None and undo leaves the pre-existing edge.
            self._stamp(pre)
            scene.version += 1
            return
        self.edge = m.add_edge(self.a, self.b)
        self._owned = True
        self._stamp(self.edge)
        scene.version += 1

    def undo(self, scene) -> None:
        if not self._owned or self.edge is None:
            if self._existing_paint is not None:
                edge, material = self._existing_paint
                edge.material = copy.deepcopy(material)
                scene.version += 1
            return
        scene.mesh.remove_edge(self.edge)
        scene.selection.discard(self.edge)
        scene.version += 1


class DeleteEdgesCommand(Command):
    """Erase edges (resolved by endpoint position). A face can't outlive a
    bounding edge — erasing an edge takes its faces with it — so every
    face that used a deleted edge on its *outer* boundary is removed too (its
    other edges stay, now free). Hole edges are left alone."""

    def __init__(self, edges: Iterable, cascade_faces: bool = True) -> None:
        self._endpoints = [(QVector3D(e.a), QVector3D(e.b)) for e in edges]
        self.cascade_faces = cascade_faces
        self.removed_edges: list[Edge] = []
        self.removed_faces: list[Face] = []

    def do(self, scene) -> None:
        m = scene.mesh
        self.removed_edges = []
        for a, b in self._endpoints:
            v0 = m.vertex_at(a)
            v1 = m.vertex_at(b)
            edge = m.find_edge(v0, v1) if (v0 is not None and v1 is not None) else None
            if edge is not None:
                self.removed_edges.append(edge)

        if self.cascade_faces:
            gone = {frozenset((_key(a), _key(b))) for a, b in self._endpoints}
            self.removed_faces = [
                f for f in m.faces if set(_loop_edges(f.vertices)) & gone
            ]
            for f in self.removed_faces:
                m.remove_face(f)
                scene.selection.discard(f)

        for edge in self.removed_edges:
            m.remove_edge(edge)
            scene.selection.discard(edge)
        scene.version += 1

    def undo(self, scene) -> None:
        m = scene.mesh
        for edge in self.removed_edges:
            m.relink_edge(edge)
        for face in self.removed_faces:
            m.relink_face(face)
        self.removed_faces = []
        scene.version += 1


def _single_coplanar_pair(faces) -> Optional[tuple]:
    """The one pair of ``faces`` that face the same way (they share an edge,
    so that makes them coplanar), or ``None`` when there is no such pair,
    more than one, or another face lies in their plane too."""
    pairs = [(a, b) for i, a in enumerate(faces) for b in faces[i + 1:]
             if QVector3D.dotProduct(a.normal(), b.normal()) > 0.999]
    if len(pairs) != 1:
        return None
    n = pairs[0][0].normal()
    if any(abs(QVector3D.dotProduct(n, f.normal())) > 0.999
           for f in faces if f not in pairs[0]):
        return None
    return pairs[0]


def _loop_has_segment(loop, v0, v1) -> bool:
    """Whether the vertex loop walks the segment v0–v1 (either way)."""
    n = len(loop)
    return any(
        (loop[i] is v0 and loop[(i + 1) % n] is v1)
        or (loop[i] is v1 and loop[(i + 1) % n] is v0)
        for i in range(n))


def _on_one_plane(faces) -> bool:
    """Every vertex of ``faces``, holes included, lies on one plane within the
    plane rebuild's tolerance."""
    from core.arrangement import coplanar_plane

    pts = [p for f in faces for loop in (f.vertices, *f.holes) for p in loop]
    return coplanar_plane(pts, RebuildPlaneFacesCommand._TOL) is not None


def _shared_edges(mesh, face_a, face_b) -> list:
    """The edges bounding both ``face_a`` and ``face_b``."""
    out = []
    for lp in (face_a.loop, *face_a.hole_loops):
        n = len(lp)
        for i in range(n):
            e = mesh.find_edge(lp[i], lp[(i + 1) % n])
            if e is not None and face_b in e.faces:
                out.append(e)
    return out


class EraseSelectionCommand(Command):
    """Erase selected edges and faces, the usual way.

    An edge that divides two *coplanar* faces goes alone and the faces merge
    into one (rubbing out a face's split line reunites it). Any other erased
    edge takes the faces it bounds with it (a non-planar pair can't become one
    face) — except through a *hole*: an edge that only bounds a face as one of
    its hole's edges takes the hole with it and the face fills in. Undo restores
    an identity-preserving snapshot — the merge restructures
    connectivity too much for a clean per-edge inverse."""

    def __init__(self, edges: Iterable, faces: Iterable = ()) -> None:
        self._edge_endpoints = [(QVector3D(e.a), QVector3D(e.b)) for e in edges]
        self._face_loops = [[QVector3D(v) for v in f.vertices] for f in faces]
        self.snapshot: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        m = scene.mesh
        self.snapshot = (m.capture_state() if _rollback_snapshot is None
                         else _rollback_snapshot)
        footprint = winding_footprint(m)
        # Loop->face lookups through ONE index: _find_face_by_loop scans the
        # whole mesh per call, and deleting thousands of box-selected faces
        # froze for ~26 s on a 28k-face mesh (piscina.igz report, round 2).
        # Built only when faces are erased: rubbing out one line inside a
        # 9 674-face group walked every face twice for indexes it never
        # read (night of 18-11).
        by_loop: dict = {}
        for f in (m.faces if self._face_loops else ()):
            by_loop.setdefault(
                frozenset(_key(p) for p in f.vertices), []).append(f)
        for loop in self._face_loops:
            bucket = by_loop.get(frozenset(_key(p) for p in loop))
            f = bucket.pop(0) if bucket else None
            if f is not None:
                m.remove_face(f)
                scene.selection.discard(f)
        # One segment->faces index for the cascade below: the per-edge scan
        # over every face was O(edges x faces) — deleting a curved tiled
        # wall (hundreds of curve segments) took 30+ s on an exploded
        # 28k-face mesh (piscina.igz report). Kept live as faces merge/die.
        # Built on the first cascade that reads it, from the faces there are
        # then (a merge before it is already among them): a line that only
        # reunites two faces never needs it.
        seg_box: list = []

        def _seg_faces() -> dict:
            if not seg_box:
                idx: dict = {}
                for f in m.faces:
                    for ek in _loop_edges(f.vertices):
                        idx.setdefault(ek, []).append(f)
                seg_box.append(idx)
            return seg_box[0]

        def _index_face(f) -> None:
            if seg_box:
                for ek in _loop_edges(f.vertices):
                    seg_box[0].setdefault(ek, []).append(f)
        dead_faces: set = set()
        rebuild_planes: list = []
        across: list = []
        for a, b in self._edge_endpoints:
            v0 = m.vertex_at(a)
            v1 = m.vertex_at(b)
            edge = m.find_edge(v0, v1) if (v0 is not None and v1 is not None) else None
            if edge is None:
                continue
            faces = list(edge.faces)
            merged = None
            if len(faces) == 2 and faces[0] is faces[1]:
                # Slit edge: ONE face walks it twice — a fence line joining an
                # inner boundary to the outline turns the ring into a cut-open
                # walk. Dissolving "the face with itself" deleted the face and
                # kept the line (ss.igz report). Erasing the line must keep
                # the face: drop only the edge and re-derive the plane's
                # regions below (the ring comes back as outer + hole; other
                # fence pieces survive as free edges).
                f = faces[0]
                rebuild_planes.append((QVector3D(f.vertices[0]), f.normal()))
                m.remove_edge(edge)
                scene.selection.discard(edge)
                continue
            if len(faces) == 2 and QVector3D.dotProduct(
                faces[0].normal(), faces[1].normal()
            ) > 0.999:
                # Coplanar pair: it becomes one face. On one true plane only
                # this edge goes and the other edges the pair shares stay as
                # free edges — dissolving all of them took the whole outline
                # of a rectangle drawn on a face (#631). Normals up to ~2.5°
                # apart pass the test above; such a pair keeps the full
                # dissolve, as the plane rebuild can't see it as one region
                # and would drop one of the faces.
                planar = _on_one_plane(faces)
                keep = ([e for e in _shared_edges(m, *faces) if e is not edge]
                        if planar else ())
                merged = m.dissolve_coplanar_region(faces, keep=keep)
                if merged is not None:
                    dead_faces.update(id(f) for f in faces)
                    _index_face(merged)
                elif planar:
                    # The union isn't simple: drop the edge and let the
                    # plane rebuild below re-derive the regions.
                    f = faces[0]
                    rebuild_planes.append((QVector3D(f.vertices[0]), f.normal()))
                    m.remove_edge(edge)
                    scene.selection.discard(edge)
                    continue
            elif len(faces) > 2:
                # A wall raised against a taller neighbour leaves its inner
                # side faces on the line too, so the front's split line had
                # four faces and the cascade took the whole front (#356).
                # Reunite the one coplanar pair as above; the faces across
                # the line are re-derived on their plane below, so what
                # still closes (the jamb above the sill) stays and the
                # inner partitions, open now, go.
                pair = _single_coplanar_pair(faces)
                if pair is not None:
                    merged = m.dissolve_coplanar_region(pair)
                if merged is not None:
                    dead_faces.update(id(f) for f in pair)
                    _index_face(merged)
                    across.extend(f for f in faces if f not in pair)
                    m.remove_edge(edge)
            if merged is None:
                # Cascade: the edge and every face bounding it (a face can't
                # outlive a bounding edge) go away.
                ekey = frozenset((_key(edge.v0.position), _key(edge.v1.position)))
                dying = [f for f in _seg_faces().get(ekey, ())
                         if id(f) not in dead_faces]
                # A hole is not a boundary the face dies with — the face
                # CAN outlive a hole edge, as the same face with the
                # opening filled in. Erasing one edge of a hole (an offset
                # ring's, #1191) used to leave the face claiming a hole
                # whose boundary no longer exists: the segment gone, the
                # hole still covering — and still saved. Drop the hole
                # from every surviving face that wears this segment only
                # as a hole edge; the hole's other edges stay as lines.
                for f in faces:
                    if id(f) in dead_faces or f in dying:
                        continue
                    for hole in list(f.hole_loops):
                        if _loop_has_segment(hole, edge.v0, edge.v1) \
                                and not _loop_has_segment(
                                    f.loop, edge.v0, edge.v1):
                            m.remove_hole(f, hole)
                for f in dying:
                    dead_faces.add(id(f))
                    m.remove_face(f)
                    scene.selection.discard(f)
                m.remove_edge(edge)
            scene.selection.discard(edge)
        # Slit and coplanar removals re-derive their plane from the
        # arrangement while the faces are still present to provide coverage
        # (a cut ring re-emits as outer + hole, a split face as one, attrs
        # intact; uncovered regions stay empty).
        done_planes: list = []
        for origin, normal in rebuild_planes:
            nn = normal.normalized()
            if any(abs(QVector3D.dotProduct(nn, n)) > 0.999 and
                   abs(QVector3D.dotProduct(origin - o, n)) < 1e-4
                   for o, n in done_planes):
                continue
            done_planes.append((origin, nn))
            RebuildPlaneFacesCommand(origin, nn).do(scene)
        # The faces across a reunited line, each plane from its own faces'
        # remaining edges: the line's other faces may span past it (the
        # jamb above the sill) and only what still closes comes back.
        while across:
            f = across[0]
            o, n = QVector3D(f.vertices[0]), f.normal()
            same = [g for g in across if abs(QVector3D.dotProduct(
                n, g.normal())) > 0.999 and abs(QVector3D.dotProduct(
                QVector3D(g.vertices[0]) - o, n)) < 1e-4]
            across = [g for g in across if g not in same]
            RebuildPlaneFacesCommand(o, n, faces=same).do(scene)
        # Deleting a curved surface takes its hidden seams with it: a soft edge
        # left bordering no face is a dangling curve segment (a cylinder side's
        # vertical seam) — prune it so no stray vertical lines remain. Hard
        # orphan edges stay (an erased flat face keeps its outline).
        for e in list(m.edges):
            if e.soft and not e.faces:
                m.remove_edge(e)
        # A merge can leave the big enclosing face overlapping its subdivisions;
        # drop any such redundant mother (covered by the snapshot undo above).
        for f in heal_overlapping_faces(m, footprint=footprint):
            scene.selection.discard(f)
        # And the endpoints go with them. remove_edge only detaches, so an
        # erase used to leave its vertices in the mesh: invisible, ignored by
        # bounds(), and written into the .igz. Nine of them 16 km out were
        # all Marco's document had left after deleting a stray line, which is
        # why zoom-to-extents could not bring him back (2026-09-18).
        m.prune_orphan_vertices()
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


class TagCurveCommand(Command):
    """Mark the edges of a drawn circle/arc loop as one curve (shared id), so
    selecting a segment selects the whole curve. Runs as the last step of the
    draw so the id is captured in the enclosing snapshot (redo keeps it); undo is
    a no-op because that snapshot restores the pre-draw state."""

    def __init__(self, loop_points, closed: bool = True,
                 polygon: bool = False) -> None:
        self.pts = [QVector3D(p) for p in loop_points]
        self.closed = closed
        self.polygon = polygon

    def do(self, scene) -> None:
        scene.mesh.tag_curve(self.pts, self.closed, polygon=self.polygon)

    def undo(self, scene) -> None:
        pass


def _inherit_paint(face, mother) -> None:
    """Give ``face`` the paint of the ``mother`` it was drawn on, for the keys
    it does not already carry itself.

    A face drawn on a painted one is part of that surface: a door outlined on
    a textured wall comes out textured, and lines up with the wall
    because both keep the same world→UV map. Only the remainder of a carved
    mother inherited here, so the cut-out itself came back bare (Marco,
    2026-08-27). Verbatim, map included — the two are coplanar, so the image
    has to run straight across the outline.

    Whatever the face already declares wins: a rectangle drawn with a material
    active, or one the caller stamped (the chord split hands its halves the
    mother's attrs directly), keeps what it was given.
    """
    src = getattr(mother, "attrs", None)
    if not src:
        return
    for k in PAINT_KEYS:
        if k in src and k not in face.attrs:
            v = src[k]
            face.attrs[k] = dict(v) if isinstance(v, dict) else v


class AddFaceCommand(Command):
    """Add a face, dividing any coplanar face it lands strictly inside.

    When the new loop falls wholly within an existing face, that mother face
    gains a hole so it no longer overlaps the new face. The hole is recorded so
    undo removes exactly the loop this command punched.
    """

    def __init__(
        self,
        vertices: Iterable[QVector3D],
        auto: bool = True,
        holes: Optional[Iterable[Iterable[QVector3D]]] = None,
        attrs: Optional[dict] = None,
        *,
        interior: bool = False,
    ) -> None:
        self.vertices = [QVector3D(v) for v in vertices]
        self.preset_holes = (
            [[QVector3D(v) for v in loop] for loop in holes] if holes else None
        )
        self.auto = auto
        self.interior = interior
        # Attrs stamped onto the face at creation (paste carries the copied
        # colour/texture); they stay on the object across undo/redo.
        self.attrs = dict(attrs) if attrs else None
        self.face: Optional[Face] = None
        # (face_that_gained_a_hole, the vertex loop punched) for undo.
        self._punches: list[tuple[Face, list]] = []
        self._hole_swaps: list = []
        self._subdiv_mother: Optional[Face] = None
        self._subdiv_remainder: Optional[list] = None

    def do(self, scene) -> None:
        m = scene.mesh
        if self.face is None:
            holes = (
                [list(loop) for loop in self.preset_holes]
                if self.preset_holes else None
            )
            # What add_face is about to create besides the face — its
            # boundary edges and corners that were not there yet — so undo
            # takes them back with it (#355).
            loops = [self.vertices] + (holes or [])
            pairs = [(lp[i], lp[(i + 1) % len(lp)])
                     for lp in loops for i in range(len(lp))]
            had_v = {id(v) for p in self.vertices + [q for h in holes or []
                                                     for q in h]
                     for v in [m.vertex_at(p)] if v is not None}
            had_e = set()
            for a, b in pairs:
                va, vb = m.vertex_at(a), m.vertex_at(b)
                e = m.find_edge(va, vb) if va is not None and vb is not None else None
                if e is not None:
                    had_e.add(id(e))
            self.face = m.add_face(self.vertices, holes)
            self.face.interior = self.interior
            # Edges are remembered by the corners they join, not as
            # objects: redo's relink_face builds fresh Edge objects.
            self._made_pairs = set()
            self._made_vertices = []
            for lp in (self.face.loop, *self.face.hole_loops):
                for i in range(len(lp)):
                    a, b = lp[i], lp[(i + 1) % len(lp)]
                    e = m.find_edge(a, b)
                    if e is not None and id(e) not in had_e:
                        self._made_pairs.add(frozenset((id(a), id(b))))
                for v in lp:
                    if id(v) not in had_v:
                        self._made_vertices.append(v)
            if self.attrs:
                self.face.attrs.update(self.attrs)
        else:
            m.relink_vertices(getattr(self, "_made_vertices", ()))
            m.relink_face(self.face)  # redo

        if not self.auto:
            scene.version += 1
            return

        # Direction A: the new face falls inside an existing mother → the mother
        # gains the new loop as a hole.
        mother = find_containing_face(m.faces, self.face.vertices,
                                      exclude=self.face, mesh=m)
        if mother is not None:
            grown = hole_merged_with_loop(mother, self.face.vertices)
            if grown is not None:
                idx, outline = grown
                old_loop = mother.hole_loops[idx]
                m.remove_hole(mother, old_loop)
                loop = m.add_hole(mother, outline)
                self._hole_swaps.append((mother, old_loop, loop))
            else:
                loop = m.add_hole(mother, self.face.vertices)
                self._punches.append((mother, loop))
            _inherit_paint(self.face, mother)

        # Direction B: the new face encloses existing smaller faces → it gains
        # each of them as a hole.
        # A face with a corner off the new face's plane is not inside it
        # (the first thing loop_inside_face checks): said here with the
        # plane worked out once, and not once per face of the model.
        from core.topology import _PLANAR_TOLERANCE
        plane_n = self.face.normal()
        nx, ny, nz = plane_n.x(), plane_n.y(), plane_n.z()
        plane_d = (QVector3D.dotProduct(plane_n, self.face.loop[0].position)
                   if self.face.loop else None)
        # A face inside the new one has its corners in the new face's
        # plane and in its box (grown far past every tolerance and float32
        # rounding of the test): the mesh's mirror names those, and only
        # they are asked — every face of the plane was, one polygon test
        # each (a line across one roof of 1 667 at the same height).
        inside_of = None
        if plane_d is not None:
            from core import mesh_mirror
            cs = [p.toTuple() for p in self.face.vertices]
            grow = 0.01 + 1e-5 * max(abs(c) for q in cs for c in q)
            lo = tuple(min(q[k] for q in cs) - grow for k in range(3))
            hi = tuple(max(q[k] for q in cs) + grow for k in range(3))
            inside_of = mesh_mirror.faces_on_plane(
                m, (nx, ny, nz), plane_d, 2.0 * _PLANAR_TOLERANCE,
                within=(lo, hi))
            if inside_of is not None and mesh_mirror.checking():
                mesh_mirror.same(
                    "faces inside the new face",
                    [g for g in inside_of if g is not self.face
                     and loop_inside_face(self.face, g.vertices)],
                    [g for g in m.faces if g is not self.face
                     and loop_inside_face(self.face, g.vertices)])
        for other in (list(m.faces) if inside_of is None else inside_of):
            if other is self.face:
                continue
            if plane_d is not None and inside_of is None:
                off = False
                for v in other.loop:
                    x, y, z = v.position.toTuple()
                    if abs(nx * x + ny * y + nz * z - plane_d) \
                            > 2.0 * _PLANAR_TOLERANCE:
                        off = True
                        break
                if off:
                    continue
            if loop_inside_face(self.face, other.vertices):
                loop = m.add_hole(self.face, other.vertices)
                self._punches.append((self.face, loop))

        # Direction C: drawn against an existing face's boundary (corner / edge
        # rectangle) → carve a connected sub-region. Only when no hole applied.
        if not self._punches and not self._hole_swaps:
            # Both carvings need every corner of the new loop inside the
            # face or on its boundary (in its plane, to the planar
            # tolerance): a face whose box, grown past every tolerance they
            # use, leaves a corner out cannot be carved and is not asked.
            # Every face of the group was — 19 349 calls, ~1.8 s for one
            # rectangle inside a 9 674-face group of the Plaza (night of
            # 18-11). The answers are the same.
            lxs = [p.x() for p in self.face.vertices]
            lys = [p.y() for p in self.face.vertices]
            lzs = [p.z() for p in self.face.vertices]
            pad = 4.0 * _PLANAR_TOLERANCE
            for other in list(m.faces):
                if other is self.face:
                    continue
                ov = other.loop
                if ov:
                    xs = [v.position.x() for v in ov]
                    if min(lxs) < min(xs) - pad or max(lxs) > max(xs) + pad:
                        continue
                    ys = [v.position.y() for v in ov]
                    if min(lys) < min(ys) - pad or max(lys) > max(ys) + pad:
                        continue
                    zs = [v.position.z() for v in ov]
                    if min(lzs) < min(zs) - pad or max(lzs) > max(zs) + pad:
                        continue
                remainder = subtract_loop_from_face(other, self.face.vertices)
                pieces = ([remainder] if remainder is not None
                          else carve_loop_by_chords(other, self.face.vertices))
                if not pieces:
                    continue
                # Each hole of the mother goes to the piece that holds it; a
                # hole straddling a cut leaves the mother alone.
                piece_holes: list[list[list[QVector3D]]] = [[] for _ in pieces]
                straddle = False
                for hole in other.holes:
                    for k, piece in enumerate(pieces):
                        if loop_inside_face(Face([Vertex(v) for v in piece]), hole):
                            piece_holes[k].append([QVector3D(v) for v in hole])
                            break
                    else:
                        straddle = True
                        break
                if straddle:
                    continue
                m.remove_face(other)
                self._subdiv_remainder = []
                for piece, holes in zip(pieces, piece_holes):
                    rem_face = m.add_face(piece, holes or None)
                    rem_face.attrs = dict(other.attrs)  # carved mother continues
                    self._subdiv_remainder.append(rem_face)
                _inherit_paint(self.face, other)    # ...and so does the cut-out
                self._subdiv_mother = other
                break

        scene.version += 1

    def undo(self, scene) -> None:
        m = scene.mesh
        if self._subdiv_mother is not None:
            for rem in self._subdiv_remainder or ():
                m.remove_face(rem)
            m.relink_face(self._subdiv_mother)
            self._subdiv_mother = None
            self._subdiv_remainder = None
        for face, loop in self._punches:
            m.remove_hole(face, loop)
        self._punches = []
        for face, old_loop, loop in reversed(self._hole_swaps):
            m.remove_hole(face, loop)
            face.hole_loops.append(old_loop)
            n = len(old_loop)
            for i in range(n):
                edge = m.find_edge(old_loop[i], old_loop[(i + 1) % n])
                if edge is not None and face not in edge.faces:
                    edge.faces.append(face)
        self._hole_swaps = []
        if self.face is not None:
            m.remove_face(self.face)
            # The edges and corners this face brought with it go too, when
            # nothing else uses them (#355, @pacaeiro: «undo leaves edges
            # behind»). remove_face keeps edges on purpose — they may border
            # other faces — so only the ones this command made are candidates.
            made = getattr(self, "_made_pairs", ())
            for lp in (self.face.loop, *self.face.hole_loops):
                for i in range(len(lp)):
                    a, b = lp[i], lp[(i + 1) % len(lp)]
                    if frozenset((id(a), id(b))) not in made:
                        continue
                    e = m.find_edge(a, b)
                    if e is not None and not e.faces:
                        m.remove_edge(e)
                        sel = scene.selection
                        if e in sel:
                            sel.remove(e)
            m.drop_orphan_vertices(getattr(self, "_made_vertices", ()))
        scene.version += 1


class DeleteFaceCommand(Command):
    """Remove a face (resolved by its outer loop). Holes travel with it, so undo
    restores them via relink."""

    def __init__(self, face) -> None:
        self._loop = [QVector3D(v) for v in face.vertices]
        self.face: Optional[Face] = None

    def do(self, scene) -> None:
        self.face = _find_face_by_loop(scene.mesh, self._loop)
        if self.face is not None:
            scene.mesh.remove_face(self.face)
            scene.selection.discard(self.face)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.face is not None:
            scene.mesh.relink_face(self.face)
        scene.version += 1


def _dirty_group_chunks(scene, faces=None) -> None:
    """Attr edits bypass the mesh mutation primitives — flag every group
    mesh so the viewport's cached chunks re-validate their materials.

    Two flags, because they answer different questions. ``_chunk_dirty`` is
    "something touched this mesh"; ``_attrs_dirty`` is "a MATERIAL changed",
    and only the second can be told apart from a move. The viewport's
    translation fast path reuses a cached chunk's texture buckets after
    checking geometry alone, so without this a repaint that happened in the
    same breath as a drag stayed invisible outside the group — the flagstone
    corner of Plaza Yanque kept its neighbour's grey (Marco, 2026-09-10).

    Nested placements are flagged too: their meshes render as part of the
    parent, and walking scene.groups as a flat list never reached them.

    ``faces``: the faces whose attrs changed. When every one is a face of
    the mesh in context (the open group's, or the loose one at the root),
    only that mesh is flagged: flagging all of them made every painted face
    re-fingerprint the ~800 untouched groups of the Plaza, 0.25 s a paint
    and again an undo (night of 18-11). Any face elsewhere: all, as ever.
    """
    mesh = getattr(scene, "mesh", None)
    if faces is not None and mesh is not None:
        faces = list(faces)
        own = {id(f) for f in mesh.faces}
        if all(id(f) in own for f in faces):
            mesh._chunk_dirty = True
            mesh._attrs_dirty = True
            mesh._attrs_serial = getattr(mesh, "_attrs_serial", 0) + 1
            return
    from core.group import iter_placements
    for g in getattr(scene, "groups", []):
        for pg, _m in iter_placements(g):
            pg.mesh._chunk_dirty = True
            pg.mesh._attrs_dirty = True
            pg.mesh._attrs_serial = getattr(pg.mesh, "_attrs_serial", 0) + 1


class FlipFacesCommand(Command):
    """Reverse the winding of a set of faces — "Reverse Faces".

    Reversing the loops flips the geometric normal while keeping the *same*
    ``Face`` objects and their shared edges/incidence (identity preserved, so
    selection and snapshots stay valid). The operation is an involution:
    undo simply flips again. Faces may live in the loose mesh or inside a
    group's mesh — the flip is per-object, so both work."""

    def __init__(self, faces) -> None:
        self._faces = [f for f in faces if hasattr(f, "loop")]

    def _flip(self, scene) -> None:
        for f in self._faces:
            f.loop.reverse()
            for h in getattr(f, "hole_loops", []) or []:
                h.reverse()
        # A reversed loop changes no count, coordinate or paint — all a
        # cached group chunk is checked against — so the group went on
        # drawing the old winding until some edit changed a count (#197).
        # Each mesh holding a flipped face says so; the others keep theirs.
        from core.group import iter_placements
        ids = {id(f) for f in self._faces}
        meshes = [getattr(scene, "mesh", None),
                  getattr(scene, "loose_mesh", None)]
        meshes += [pg.mesh for g in getattr(scene, "groups", [])
                   for pg, _m in iter_placements(g)]
        seen: set = set()
        for m in meshes:
            if m is None or id(m) in seen:
                continue
            seen.add(id(m))
            if any(id(f) in ids for f in m.faces):
                m._winding_rev = getattr(m, "_winding_rev", 0) + 1
        _dirty_group_chunks(scene)
        scene.version += 1

    def do(self, scene) -> None:
        self._flip(scene)

    def undo(self, scene) -> None:
        self._flip(scene)


class AssignLayerCommand(Command):
    """Move entities onto a layer — the Tag field in Entity Info.

    Faces, edges, groups and annotations alike (``core.layers.assign_layer``
    knows where each one keeps its label). Previous labels are captured at
    ``do`` time, so a mixed selection undoes exactly. A layer that does not
    exist yet is created (Rafael's «no sé cómo cambiar el objeto de capa»,
    2026-09-16 — the panel's button was the only road and it was not
    understood; this is what Entity Info and the right-click go through)."""

    def __init__(self, entities, layer: str) -> None:
        self._entities = list(entities)
        self._layer = layer
        self._prev: list = []
        self._created = False

    def do(self, scene) -> None:
        from core.layers import Layer, assign_layer, layer_of
        if scene.layer(self._layer) is None:
            scene.layers.append(Layer(self._layer))
            self._created = True
        self._prev = [layer_of(e) for e in self._entities]
        for e in self._entities:
            assign_layer(e, self._layer)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from core.layers import assign_layer
        for e, prev in zip(self._entities, self._prev):
            assign_layer(e, prev)
        if self._created:
            ly = scene.layer(self._layer)
            if ly is not None:
                scene.layers.remove(ly)
        _dirty_group_chunks(scene)
        scene.version += 1


class SetLayersVisibleCommand(Command):
    """Show or hide layers as ONE undo step — the AI bridge's
    ``set_layer_visibility`` (Marco, 19-11: everything an agent changes in
    the document is a step it can undo). The Layers panel's eye stays
    outside the history, as it always was; this goes through the same
    ``core.layers.set_visible`` and puts back the whole display state
    (``layer_state``) on undo. What the hide makes unpickable leaves the
    selection, as the panel does."""

    keeps_paint = True

    def __init__(self, names, on: bool) -> None:
        self._names = list(names)
        self._on = bool(on)
        self._before: dict | None = None

    def do(self, scene) -> None:
        from core.layers import layer_state, set_visible
        self._before = layer_state(scene)
        set_visible(scene, self._names, self._on)
        if not self._on:
            for ent in [e for e in scene.selection
                        if not scene.entity_selectable(e)]:
                scene.selection.discard(ent)
        scene.version += 1

    def undo(self, scene) -> None:
        from core.layers import apply_layer_state
        if self._before is not None:
            apply_layer_state(scene, self._before)
        scene.version += 1


class DeleteLayerCommand(Command):
    """Delete a layer: what it carried goes to the default layer, and the
    scenes forget it. Undo puts the layer back at its place in the list,
    with its visibility and lock, and every entity back on it.

    The only Layers-panel action on the undo stack: creating and renaming
    are easy to redo by hand and would only get between Ctrl+Z and the
    drawing, while a deleted layer takes its assignments with it.

    ``into`` merges instead: what the layer carried goes onto that layer
    (Layers ▸ Merge into…), and the active layer, if it was this one,
    becomes that one."""

    def __init__(self, name: str, into: str | None = None) -> None:
        self.name = name
        self.into = into
        self._layer = None
        self._index = 0
        self._carriers: list = []
        self._views: list = []

    def do(self, scene) -> None:
        from core.layers import DEFAULT_LAYER, assign_layer, layer_of
        from core.purge import layer_carriers
        ly = scene.layer(self.name)
        if ly is None or self.name == DEFAULT_LAYER:
            raise CommandRejected("layer cannot be deleted")
        target = self.into or DEFAULT_LAYER
        if target == self.name or scene.layer(target) is None:
            raise CommandRejected("no layer to merge into")
        self._layer = ly
        self._index = scene.layers.index(ly)
        self._carriers = [e for e in layer_carriers(scene)
                          if layer_of(e) == self.name]
        self._views = []
        for view in getattr(scene, "saved_views", None) or ():
            hidden = getattr(view, "hidden_layers", None)
            if hidden and self.name in hidden:
                self._views.append((view, list(hidden)))
                view.hidden_layers = [n for n in hidden if n != self.name]
        for e in self._carriers:
            assign_layer(e, target)
        self._was_active = getattr(scene, "active_layer", None) == self.name
        if self._was_active:
            scene.active_layer = None if target == DEFAULT_LAYER else target
        scene.layers.remove(ly)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from core.layers import assign_layer
        # A layer made and named the same after the delete (renaming is not
        # on the stack) takes the entities back instead of a twin.
        if self._layer not in scene.layers and scene.layer(self.name) is None:
            scene.layers.insert(min(self._index, len(scene.layers)),
                                self._layer)
        for e in self._carriers:
            assign_layer(e, self.name)
        for view, hidden in self._views:
            view.hidden_layers = list(hidden)
        if getattr(self, "_was_active", False):
            scene.active_layer = self.name
        _dirty_group_chunks(scene)
        scene.version += 1


def _is_hidden(entity) -> bool:
    attrs = getattr(entity, "attrs", None)
    if attrs is not None:                          # Face
        return bool(attrs.get("hidden"))
    return bool(getattr(entity, "hidden", False))


def _set_hidden(entity, hidden: bool) -> None:
    attrs = getattr(entity, "attrs", None)
    if attrs is not None:                          # Face
        if hidden:
            attrs["hidden"] = True
        else:
            attrs.pop("hidden", None)
    else:
        entity.hidden = hidden


class HideCommand(Command):
    """Hide (or unhide) objects, faces and edges — Edit ▸ Hide
    and Edit ▸ Unhide.

    An OBJECT (group or component, ``Group.hidden``) and a FACE
    (``attrs["hidden"]``) disappear from every consumer that asks
    ``Scene.entity_visible``: render, pick, snap, bounds, export; an
    object's nested placements go with it, and a group's chunk leaves its
    hidden faces out. A hidden EDGE stays in the topology (its faces keep
    their boundary) but draws neither as a line nor as a profile /
    silhouette. Previous per-entity flags are captured at ``do`` time, so
    a mixed selection (some already hidden) undoes exactly."""

    def __init__(self, entities, hidden: bool = True) -> None:
        self._entities = [e for e in entities
                          if hasattr(e, "hidden") or hasattr(e, "attrs")]
        self._hidden = hidden
        self._prev: list[bool] = []

    @property
    def entities(self) -> list:
        return list(self._entities)

    @property
    def hides(self) -> bool:
        return self._hidden

    def do(self, scene) -> None:
        self._prev = [_is_hidden(e) for e in self._entities]
        for e in self._entities:
            _set_hidden(e, self._hidden)
            if self._hidden:
                # An invisible entity must not linger in the selection: every
                # selection consumer (move, delete, paint) assumes it can see
                # what it operates on.
                scene.selection.discard(e)
        self._dirty(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        for e, prev in zip(self._entities, self._prev):
            _set_hidden(e, prev)
        self._dirty(scene)
        scene.version += 1

    def _dirty(self, scene) -> None:
        """Only a face's or an edge's flag is baked into a group's chunk.
        An object's ``hidden`` is read per placement, and flagging every
        mesh for it sent each one through the fingerprint walk: hiding a
        truck beside a dozen library models took ~0.4 s, showing them
        all again ~0.5 s (28-11)."""
        from core.group import Group
        faces = [e for e in self._entities if hasattr(e, "attrs")]
        others = [e for e in self._entities
                  if not hasattr(e, "attrs") and not isinstance(e, Group)]
        if others:
            _dirty_group_chunks(scene)          # edges: wherever they are
        elif faces:
            _dirty_group_chunks(scene, faces)


class HideEdgesCommand(HideCommand):
    """The edges-only spelling, kept for callers that grew up with it."""

    def __init__(self, edges, hidden: bool = True) -> None:
        super().__init__(edges, hidden=hidden)


class SoftenEdgesCommand(Command):
    """Soften (or harden) edges — the context menu's Soften / Harden and the
    Eraser with Ctrl / Ctrl+Shift (#831).

    A soft edge joins the faces on its two sides into one curved surface:
    it is not drawn (View ▸ Hidden Geometry shows it dotted), a click on
    one of those faces selects the whole surface, and the viewport and the
    exports shade across it with averaged normals (#131). Hardening puts
    the crease back. Only the flag changes, no topology, so the previous
    per-edge flags captured at ``do`` time undo a mixed set exactly."""

    def __init__(self, edges, soft: bool = True) -> None:
        self._edges = [e for e in edges if hasattr(e, "soft")]
        self._soft = bool(soft)
        self._prev: list[bool] = []

    @property
    def edges(self) -> list:
        return list(self._edges)

    @property
    def softens(self) -> bool:
        return self._soft

    def _owners(self, scene) -> list:
        """The meshes that hold the edges: the one in context, else the
        placements' (a closed group's or component's, softened through the
        AI bridge or a script). Found once and kept for undo/redo. Meshes
        the experimental engine has not built yet are passed over: they
        hold no Edge object, and asking would build them."""
        owners = getattr(self, "_owner_meshes", None)
        if owners is not None:
            return owners
        want = {id(e) for e in self._edges}
        owners = []
        seen: set = set()
        meshes = [getattr(scene, "mesh", None)]
        from core.group import iter_placements
        for g in getattr(scene, "groups", []):
            meshes.extend(pg.mesh for pg, _m in iter_placements(g))
        for m in meshes:
            if not want:
                break
            if (m is None or id(m) in seen
                    or "_deferred" in getattr(m, "__dict__", {})):
                continue
            seen.add(id(m))
            hit = {id(e) for e in m.edges if id(e) in want}
            if hit:
                owners.append(m)
                want -= hit
        self._owner_meshes = owners
        return owners

    def _touch(self, scene) -> None:
        # The flag bypasses the mesh primitives: flag the meshes so the
        # cached chunks (lines, smooth normals, pick index) rebuild.
        mesh = getattr(scene, "mesh", None)
        if mesh is not None:
            mesh._chunk_dirty = True
            mesh._mut_serial = getattr(mesh, "_mut_serial", 0) + 1
        # A closed group's mesh too: the viewport keeps every placement's
        # lines and faces on an epoch made of the meshes' serials, and with
        # only the context's serial moved the soft edge went on being drawn
        # until the file was opened again (#1835).
        for m in self._owners(scene):
            if m is not mesh:
                m._mut_serial = getattr(m, "_mut_serial", 0) + 1
        _dirty_group_chunks(scene)
        scene.version += 1

    def do(self, scene) -> None:
        self._prev = [bool(e.soft) for e in self._edges]
        for e in self._edges:
            e.soft = self._soft
        self._touch(scene)

    def undo(self, scene) -> None:
        for e, prev in zip(self._edges, self._prev):
            e.soft = prev
        self._touch(scene)


SetEdgeSoftCommand = SoftenEdgesCommand


#: Below this fold, in degrees, two faces lie in one plane.
COPLANAR_DEGREES = 0.01

#: How far past the chosen angle a fold still counts as that angle: the
#: coordinates are single precision, so a 12-sided cylinder's 30° seams
#: read 30.0001° and must still soften at 30.
ANGLE_TOLERANCE_DEGREES = 1e-3


def edge_fold_degrees(edge) -> Optional[float]:
    """How far the two faces of ``edge`` fold away from one plane, in
    degrees: 0 for coplanar faces, 90 for a box's edge, near 180 for a thin
    wedge's sharp end. None for an edge that does not join exactly two
    faces (a loose line, a border, a fin of three or more).

    A face turned the other way (a reversed face, an import whose winding
    does not agree) still measures its true fold: two faces that agree run
    the shared edge in opposite directions, so when both run it the same
    way one normal is turned round first — otherwise a nearly flat edge
    would read as a sharp one, near 180°."""
    import math
    faces = list(getattr(edge, "faces", ()))
    if len(faces) != 2 or faces[0] is faces[1]:
        return None
    a, b = faces[0].normal(), faces[1].normal()
    if a.length() < 1e-9 or b.length() < 1e-9:
        return None
    da = _edge_direction_in(faces[0], edge)
    db = _edge_direction_in(faces[1], edge)
    sign = -1.0 if (da and db and da == db) else 1.0
    dot = sign * QVector3D.dotProduct(a, b) / (a.length() * b.length())
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _edge_direction_in(face, edge) -> int:
    """+1 when ``face``'s loop runs ``edge`` from v0 to v1, -1 the other
    way, 0 when the edge is not on its loops."""
    for lp in (face.loop, *getattr(face, "hole_loops", ())):
        n = len(lp)
        for i in range(n):
            p, q = lp[i], lp[(i + 1) % n]
            if p is edge.v0 and q is edge.v1:
                return 1
            if p is edge.v1 and q is edge.v0:
                return -1
    return 0


def soften_by_angle(edges, degrees: float, coplanar: bool = False):
    """Soften by angle (#831): ``(to_soften, to_harden)`` among ``edges`` —
    the ones whose faces fold ``degrees`` or less turn soft, the others
    hard. Coplanar ones soften only with ``coplanar``, and are left as they
    are otherwise; an edge not between two faces is never touched, nor one
    already as it should be."""
    soften, harden = [], []
    for e in edges:
        fold = edge_fold_degrees(e)
        if fold is None:
            continue
        if fold <= COPLANAR_DEGREES:
            if coplanar and not e.soft:
                soften.append(e)
            continue
        want = fold <= degrees + ANGLE_TOLERANCE_DEGREES
        if want and not e.soft:
            soften.append(e)
        elif not want and e.soft:
            harden.append(e)
    return soften, harden


def soften_by_angle_command(edges, degrees: float,
                            coplanar: bool = False) -> Optional[Command]:
    """One undo step softening and hardening ``edges`` by angle, or None
    when every edge already reads right."""
    soften, harden = soften_by_angle(edges, degrees, coplanar)
    parts = []
    if soften:
        parts.append(SoftenEdgesCommand(soften, soft=True))
    if harden:
        parts.append(SoftenEdgesCommand(harden, soft=False))
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else CompoundCommand(parts)


def edge_is_invisible(edge) -> bool:
    """Whether ``edge`` is a line the model does not draw: soft (a curved
    surface's seam) or hidden (Hide). Camera ▸ Hidden Geometry shows both
    dotted."""
    return bool(getattr(edge, "soft", False) or getattr(edge, "hidden", False))


def make_edges_visible_command(edges) -> Optional[Command]:
    """Make Visible (#831): every soft or hidden edge in ``edges`` becomes
    a drawn line again — hardened and unhidden — as one undo step. ``None``
    when nothing there is invisible."""
    edges = list(edges)
    soft = [e for e in edges if getattr(e, "soft", False)]
    hidden = [e for e in edges if getattr(e, "hidden", False)]
    cmds: list = []
    if soft:
        cmds.append(SoftenEdgesCommand(soft, soft=False))
    if hidden:
        cmds.append(HideCommand(hidden, hidden=False))
    if not cmds:
        return None
    return cmds[0] if len(cmds) == 1 else CompoundCommand(cmds)


def soft_edges_along(mesh, a: QVector3D, b: QVector3D,
                     tol: float = 1e-6) -> list:
    """The soft edges of ``mesh`` lying on the segment ``a``–``b``: the chain
    walked from the vertex at ``a`` through vertices on the segment, so a
    line drawn over one or several facet seams finds them all. Empty when
    ``a`` is not a vertex or nothing soft lies along."""
    v = mesh.vertex_at(a)
    ab = b - a
    length = ab.length()
    if v is None or length < tol:
        return []
    u = ab / length
    out: list = []
    seen = {id(v)}
    t_here = 0.0
    while t_here < length - tol:
        step = None
        for e in v.edges:
            w = e.v1 if e.v0 is v else e.v0
            if id(w) in seen:
                continue
            d = w.position - a
            t = QVector3D.dotProduct(d, u)
            if t <= t_here + tol or t > length + tol:
                continue
            if (d - u * t).length() > tol * max(1.0, length):
                continue
            if step is None or t < step[0]:
                step = (t, e, w)
        if step is None:
            break
        t_here, e, v = step
        seen.add(id(v))
        if e.soft:
            out.append(e)
    return out


class HardenEdgesAlongCommand(Command):
    """Harden the soft edges a drawn line lands on (#831): with Hidden
    Geometry on, a line drawn over a cylinder's facet seam welds into that
    seam, which stayed soft — undrawn — so the line seemed not to stick.
    Runs after the line's own command, so it finds the edges the line
    split or reused; undo softens them back."""

    def __init__(self, a: QVector3D, b: QVector3D) -> None:
        self.a = QVector3D(a)
        self.b = QVector3D(b)
        self._inner: Optional[SoftenEdgesCommand] = None

    @property
    def edges(self) -> list:
        return self._inner.edges if self._inner is not None else []

    def do(self, scene) -> None:
        edges = soft_edges_along(scene.mesh, self.a, self.b)
        self._inner = SoftenEdgesCommand(edges, soft=False) if edges else None
        if self._inner is not None:
            self._inner.do(scene)

    def undo(self, scene) -> None:
        if self._inner is not None:
            self._inner.undo(scene)


class SetEdgeMaterialCommand(Command):
    """Paint edges independently of their adjacent faces, as one undo step."""

    def __init__(self, edges, material) -> None:
        import copy
        self._edges = list(edges)
        self._material = copy.deepcopy(material) if material else None
        self._old = None

    def do(self, scene) -> None:
        import copy
        if self._old is None:
            self._old = [copy.deepcopy(edge.material) for edge in self._edges]
        for edge in self._edges:
            edge.material = copy.deepcopy(self._material)
        scene.version += 1

    def undo(self, scene) -> None:
        import copy
        for edge, material in zip(self._edges, self._old or []):
            edge.material = copy.deepcopy(material)
        scene.version += 1


class SetFaceColorCommand(Command):
    """Paint a set of faces with an RGB colour (or clear it with ``None``),
    stored in each face's ``attrs["color"]`` — the first user-facing use of the
    generic per-region attrs (A.3), so the colour rides through push/pull and
    the plane rebuild. Painting changes no topology, so a direct attrs swap
    inverts it exactly — no snapshot needed. Faces are held by reference (the
    paint click resolves them live); undo restores each face's prior colour."""

    def __init__(self, faces, color) -> None:
        self._faces = list(faces)
        self._color = list(color) if color is not None else None
        self._old: Optional[list] = None  # captured on first do

    def do(self, scene) -> None:
        if self._old is None:
            self._old = [f.attrs.get("color") for f in self._faces]
        for f in self._faces:
            if self._color is None:
                f.attrs.pop("color", None)
            else:
                f.attrs["color"] = list(self._color)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1

    def undo(self, scene) -> None:
        for f, old in zip(self._faces, self._old or []):
            if old is None:
                f.attrs.pop("color", None)
            else:
                f.attrs["color"] = list(old)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1


class SetFaceOpacityCommand(Command):
    """Set (or clear with ``None``) ``attrs["opacity"]`` on a set of faces —
    the translucency channel (glass): the render's blend pass reads it for
    coloured and textured faces alike. Same direct-attrs-swap inversion as
    the colour command."""

    def __init__(self, faces, opacity) -> None:
        self._faces = list(faces)
        self._opacity = float(opacity) if opacity is not None else None
        self._old: Optional[list] = None

    def do(self, scene) -> None:
        if self._old is None:
            self._old = [f.attrs.get("opacity") for f in self._faces]
        for f in self._faces:
            if self._opacity is None:
                f.attrs.pop("opacity", None)
            else:
                f.attrs["opacity"] = self._opacity
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1

    def undo(self, scene) -> None:
        for f, old in zip(self._faces, self._old or []):
            if old is None:
                f.attrs.pop("opacity", None)
            else:
                f.attrs["opacity"] = old
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1


class SetFaceMaterialTagCommand(Command):
    """Set (or clear with ``None``) the registry identity ``attrs["mat"]``
    on a set of faces — the companion of the colour/texture stamp, so a
    paint stroke carries the material's NAME (core.materials) and the
    per-material takeoff stays truthful. Painting anonymously clears the
    tag: a red face is no longer "Concreto visto".

    When ``material`` is given, ``do`` also ensures it exists in the scene
    registry (a library swatch registers itself on first use); ``undo``
    removes it again only if this very command added it."""

    def __init__(self, faces, name, material=None) -> None:
        self._faces = list(faces)
        self._name = name
        self._material = material
        self._old: Optional[list] = None
        self._registered = False

    def do(self, scene) -> None:
        if self._old is None:
            self._old = [f.attrs.get("mat") for f in self._faces]
        if (self._material is not None and self._name
                and self._name not in getattr(scene, "materials", {})):
            scene.materials[self._name] = self._material
            self._registered = True
        for f in self._faces:
            if self._name is None:
                f.attrs.pop("mat", None)
            else:
                f.attrs["mat"] = self._name
        scene.version += 1

    def undo(self, scene) -> None:
        for f, old in zip(self._faces, self._old or []):
            if old is None:
                f.attrs.pop("mat", None)
            else:
                f.attrs["mat"] = old
        if self._registered:
            scene.materials.pop(self._name, None)
            self._registered = False
        scene.version += 1


class SetMaterialFinishCommand(Command):
    """Choose how a named material answers light in a render (core.finish;
    ``None`` = guess it from the name again). Only the registry entry
    changes — the viewport draws the same — so undo is exact and cheap."""

    def __init__(self, name, finish) -> None:
        self._name = name
        self._finish = finish
        self._old = None

    def do(self, scene) -> None:
        mat = scene.materials.get(self._name)
        if mat is None:
            return
        self._old = mat.finish
        mat.finish = self._finish
        scene.version += 1

    def undo(self, scene) -> None:
        mat = scene.materials.get(self._name)
        if mat is None:
            return
        mat.finish = self._old
        scene.version += 1


_KEEP = object()         # «leave the maps as they are»


class SetMaterialRenderCommand(Command):
    """«Material for the render» (#194): a named material's finish and its
    own adjustments (core.finish.CHANNELS) in one undoable step, and its
    maps (core.material_maps) when given. Like the finish, only the registry
    entry changes: the viewport draws the same — a change of the opacity
    map, which is drawn, goes through :class:`SetMaterialMapsCommand`."""

    def __init__(self, name, finish, render, maps=_KEEP) -> None:
        from core.finish import clean
        from core.material_maps import clean as clean_maps
        self._maps = maps if maps is _KEEP else clean_maps(maps)
        self._name = name
        self._finish = finish
        self._render = clean(render)
        self._old = None

    def do(self, scene) -> None:
        mat = scene.materials.get(self._name)
        if mat is None:
            return
        self._old = (mat.finish, mat.render, mat.maps)
        if self._maps is not _KEEP:
            mat.maps = self._maps
        mat.finish = self._finish
        mat.render = dict(self._render) if self._render else None
        scene.version += 1

    def undo(self, scene) -> None:
        mat = scene.materials.get(self._name)
        if mat is None or self._old is None:
            return
        mat.finish, mat.render, mat.maps = self._old
        scene.version += 1


class RestampMaterialCommand(Command):
    """Edit a registry material and RESTAMP every face that wears it.

    "Change the concrete everywhere": the registry entry is replaced by
    ``new_material`` (same name) and each face across the loose mesh and
    every group whose ``attrs["mat"]`` carries that name receives the new
    recipe — colour/texture/opacity — in one undoable step. Keys absent
    from the new recipe are removed (a material edited from textured to
    plain colour drops its texture). Groups and components painted WHOLE
    wear it too, on the container (issue #155, @fafecm: the loose face
    changed colour, the painted box beside it stayed the old one). Undo
    restores the registry entry, each face's previous values and each
    container's previous paint exactly.

    A ``new_material`` with ANOTHER name renames as it restamps: the old
    entry leaves the registry, the new one takes its place and every face
    and container now says the new name. Only the model changes — a
    library colour renamed here stays in the library as it was."""

    def __init__(self, name, new_material) -> None:
        self._name = name
        self._new = new_material
        self._old_material = None
        self._old_faces: Optional[list] = None   # (face, {key: old value})
        self._old_groups: Optional[list] = None  # (container, old material)
        self._old_target = None   # a renamed-onto entry, put back by undo
        self._meshes: Optional[list] = None      # the ones restamped

    _KEYS = ("mat", "color", "texture", "opacity")

    def _targets(self, scene):
        # Nested placements included: walking scene.groups as a flat list
        # left every face INSIDE a component wearing the old recipe, so
        # "change the concrete everywhere" changed it almost nowhere in an
        # imported model. Sibling instances share one prototype mesh, hence
        # the identity dedupe.
        from core.group import iter_placements
        seen: set = set()
        meshes = [scene.loose_mesh]
        for g in scene.groups:
            for pg, _m in iter_placements(g):
                if id(pg.mesh) not in seen:
                    seen.add(id(pg.mesh))
                    meshes.append(pg.mesh)
        for mesh in meshes:
            if mesh is None:
                continue
            for f in mesh.faces:
                if f.attrs.get("mat") == self._name:
                    yield f

    def _count_meshes(self, scene) -> None:
        """Bump the serial of the meshes whose faces were restamped: an
        attrs swap bumps none by itself, and the viewport's placement caches
        would keep drawing every closed component in the old recipe."""
        if self._meshes is None:
            from core.group import iter_placements
            worn = {id(f) for f, _old in self._old_faces or []}
            found: dict = {}
            meshes = [scene.loose_mesh] + [pg.mesh for g in scene.groups
                                           for pg, _m in iter_placements(g)]
            for mesh in meshes:
                if (mesh is not None and id(mesh) not in found
                        and any(id(f) in worn for f in mesh.faces)):
                    found[id(mesh)] = mesh
            self._meshes = list(found.values())
        for mesh in self._meshes:
            mesh._mut_serial += 1

    def _painted_groups(self, scene):
        """Every placement painted as a whole with this material, nested
        ones included. Each placement carries its own paint, so no dedupe
        by prototype here."""
        from core.group import iter_placements
        seen: set = set()
        for g in scene.groups:
            for pg, _m in iter_placements(g):
                paint = getattr(pg, "material", None)
                if (id(pg) not in seen and isinstance(paint, dict)
                        and paint.get("mat") == self._name):
                    seen.add(id(pg))
                    yield pg
        # Independent edge paint shares the same registry and restamp/undo
        # behavior as a container's paint. Meshes shared by instances are
        # visited once by iter_meshes.
        from core.purge import iter_meshes
        for mesh in iter_meshes(scene):
            for edge in mesh.edges:
                if edge.material and edge.material.get("mat") == self._name:
                    yield edge

    def do(self, scene) -> None:
        stamp = self._new.face_attrs()
        if self._old_faces is None:
            self._old_material = scene.materials.get(self._name)
            self._old_faces = [
                (f, {k: f.attrs.get(k) for k in self._KEYS})
                for f in self._targets(scene)]
            self._old_groups = [(g, g.material)
                                for g in self._painted_groups(scene)]
            self._old_target = scene.materials.get(self._new.name)
        if self._new.name != self._name:
            scene.materials.pop(self._name, None)
        scene.materials[self._new.name] = self._new
        for f, _old in self._old_faces:
            for k in self._KEYS:
                if k in stamp:
                    f.attrs[k] = stamp[k]
                else:
                    f.attrs.pop(k, None)
        for g, _old in self._old_groups or []:
            g.material = dict(stamp)
        self._count_meshes(scene)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        if self._new.name != self._name:
            if self._old_target is None:
                scene.materials.pop(self._new.name, None)
            else:
                scene.materials[self._new.name] = self._old_target
        if self._old_material is None:
            scene.materials.pop(self._name, None)
        else:
            scene.materials[self._name] = self._old_material
        for f, old in self._old_faces or []:
            for k in self._KEYS:
                if old[k] is None:
                    f.attrs.pop(k, None)
                else:
                    f.attrs[k] = old[k]
        for g, old in self._old_groups or []:
            g.material = old
        self._count_meshes(scene)
        _dirty_group_chunks(scene)
        scene.version += 1


class EditTexturedMaterialCommand(RestampMaterialCommand):
    """Edit a TEXTURED registry material — its colour, its tile size —
    and carry the edit to every face, group and component that wears it.

    A YouTube review of 0.6.1 (#1308): «when you edit an already applied
    material, say change the colour, it does not affect the applied
    materials in the model, almost as if it creates another material
    definition». It did: the Materials panel's Apply changed the texture
    to paint with next and the faces SELECTED, so the model kept the old
    look, and with one face selected the same name came out in two
    colours. Unlike a restamp, the edit is applied to each face's own
    texture: a texture placed by hand (``uvw``), continued round a curved
    surface or turned on another wall keeps its place; only the colour —
    and the tile size and turn, when ``size`` is given — change.

    ``tint`` is an RGB (0-1) or ``None`` to remove the colour; ``size`` is
    ``(sw, sh, rot)`` or ``None`` to leave each face's own. Undo is the
    restamp's: the registry entry, each face's and each container's paint
    exactly as they were."""

    def __init__(self, name, tint, tint_mode: int = 0, size=None) -> None:
        super().__init__(name, None)
        self._tint = tuple(tint) if tint is not None else None
        self._tint_mode = int(tint_mode or 0)
        self._size = tuple(size) if size is not None else None

    def edited(self, tex):
        """*tex* with this edit: the colour (from its untinted image) and,
        when given, the size and turn."""
        if not tex:
            return tex
        from core.texture import tinted_texture, untinted_texture
        out = dict(tex)
        if self._size is not None:
            out["sw"], out["sh"], out["rot"] = (float(v) for v in self._size)
        if self._tint is None:
            return untinted_texture(out)
        return tinted_texture(out, self._tint, self._tint_mode)

    def _edited_material(self, old):
        from dataclasses import replace
        return replace(old, texture=self.edited(old.texture))

    def do(self, scene) -> None:
        old = scene.materials.get(self._name)
        if old is None or not old.texture:
            return
        if self._old_faces is None:
            self._old_material = old
            self._old_faces = [
                (f, {k: f.attrs.get(k) for k in self._KEYS})
                for f in self._targets(scene)]
            self._old_groups = [(g, g.material)
                                for g in self._painted_groups(scene)]
            self._new = self._edited_material(old)
        scene.materials[self._name] = self._new
        for f, before in self._old_faces:
            if before["texture"]:
                f.attrs["texture"] = self.edited(before["texture"])
        for g, before in self._old_groups or []:
            if isinstance(before, dict) and before.get("texture"):
                g.material = {**before,
                              "texture": self.edited(before["texture"])}
        self._count_meshes(scene)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        if self._old_faces is None:
            return
        # The name never changes: the restamp's undo, without its renaming.
        scene.materials[self._name] = self._old_material
        for f, old in self._old_faces:
            for k in self._KEYS:
                if old[k] is None:
                    f.attrs.pop(k, None)
                else:
                    f.attrs[k] = old[k]
        for g, old in self._old_groups or []:
            g.material = old
        self._count_meshes(scene)
        _dirty_group_chunks(scene)
        scene.version += 1


class SetMaterialOpacityCommand(RestampMaterialCommand):
    """Change how see-through a registry material is — a colour or a
    texture — on every face, group, component and edge that wears it, in
    one undo step (#1326). Only the opacity changes: each face keeps its
    own texture placement. ``opacity`` 1 (or ``None``) is opaque, and an
    opaque material says nothing about it, as before."""

    def __init__(self, name, opacity) -> None:
        super().__init__(name, None)
        value = None if opacity is None else max(0.0, min(1.0, float(opacity)))
        self._opacity = None if value is None or value >= 0.99995 else value

    def _with(self, paint):
        out = dict(paint)
        if self._opacity is None:
            out.pop("opacity", None)
        else:
            out["opacity"] = self._opacity
        return out

    def do(self, scene) -> None:
        from dataclasses import replace
        old = scene.materials.get(self._name)
        if old is None:
            return
        if self._old_faces is None:
            self._old_material = old
            self._old_faces = [
                (f, {k: f.attrs.get(k) for k in self._KEYS})
                for f in self._targets(scene)]
            self._old_groups = [(g, g.material)
                                for g in self._painted_groups(scene)]
            self._new = replace(old, opacity=self._opacity)
        scene.materials[self._name] = self._new
        for f, _before in self._old_faces:
            if self._opacity is None:
                f.attrs.pop("opacity", None)
            else:
                f.attrs["opacity"] = self._opacity
        for g, before in self._old_groups or []:
            if isinstance(before, dict):
                g.material = self._with(before)
        self._count_meshes(scene)
        _dirty_group_chunks(scene)
        scene.version += 1

    undo = EditTexturedMaterialCommand.undo


class ReplaceMaterialImageCommand(EditTexturedMaterialCommand):
    """Change the IMAGE of a textured registry material, keeping its name,
    on every face, group, component and edge that wears it (#1771).

    The name is what other things look the material up by — attributes,
    formulas, a dynamic component — so painting a new texture, which comes
    in under the file's name, broke them. Each face keeps its own place
    (``uvw``), tile width, turn and colour; the tile height follows the new
    image's proportions where it followed the old one's
    (:func:`core.texture.image_replaced`). Undo is the edit's: the registry
    entry and every face's and container's paint exactly as they were."""

    def __init__(self, name, path) -> None:
        super().__init__(name, None)
        from core.image_plane import image_aspect
        self._path = str(path)
        aspect, w, _h = image_aspect(self._path)
        self._new_aspect = aspect if w else None
        self._aspects: dict = {}
        self._tinted: dict = {}
        # What the faces wear: the new image, or — under an opacity map —
        # the new image cut out by that map (see _edited_material).
        self._picture = self._path

    def _edited_material(self, old):
        # A material cut out by an opacity map («Material for the render»)
        # stays cut out: the new image takes the map's transparency, and the
        # map remembers the NEW image as its base, so removing the map later
        # gives back this image, not the one it replaced.
        from dataclasses import replace
        maps = old.maps
        opacity = (maps or {}).get("opacity")
        mask = ((opacity or {}).get("texture") or {}).get("path")
        if mask:
            from core.material_maps import cut_out
            cut = cut_out(self._path, mask, opacity.get("flip") is True)
            if cut:
                self._picture = cut
                item = {**opacity, "texture": {**opacity["texture"],
                                               "base": self._path}}
                maps = {**maps, "opacity": item}
        return replace(old, texture=self.edited(old.texture), maps=maps)

    def _old_aspect(self, tex):
        base = tex.get("base") or tex.get("path")
        if base not in self._aspects:
            from core.image_plane import image_aspect
            aspect, w, _h = image_aspect(base) if base else (1.0, 0, 0)
            self._aspects[base] = aspect if w else None
        return self._aspects[base]

    def edited(self, tex):
        if not tex:
            return tex
        from core.texture import image_replaced, tinted_texture
        tint = tex.get("tint")
        plain = {k: v for k, v in tex.items()
                 if k not in ("tint", "tint_mode")}
        out = image_replaced(plain, self._picture, self._old_aspect(tex),
                             self._new_aspect)
        if not tint:
            return out
        # One coloured image per colour, however many faces wear it: the
        # tint is baked by reading and writing the whole picture.
        mode = int(tex.get("tint_mode", 0) or 0)
        key = (tuple(tint), mode)
        if key not in self._tinted:
            self._tinted[key] = tinted_texture(
                {"path": self._picture}, tint, mode)
        made = self._tinted[key]
        return {**out, **{k: made[k] for k in
                          ("path", "base", "tint", "tint_mode") if k in made}}


class SetMaterialMapsCommand(EditTexturedMaterialCommand):
    """«Material for the render» when its opacity map changes: the colour
    picture becomes ``image`` (core.material_maps.cut_out's, or the original
    when the map goes) on every face, group and component that wears the
    material, beside the finish, the adjustments and the maps. Each face's
    own size, place and colour stay — but for the colour with ``tinted``
    off, when the picture is already of the colour it must have."""

    def __init__(self, name, image, finish, render, maps,
                 tinted: bool = True) -> None:
        from core.finish import clean
        from core.material_maps import clean as clean_maps
        super().__init__(name, None)
        self._image = str(image)
        self._keep_tint = tinted
        self._look = {"finish": finish, "render": clean(render),
                      "maps": clean_maps(maps)}
        self._tinted: dict = {}        # a colour → its picture, made once

    def edited(self, tex):
        if not tex:
            return tex
        from core.texture import tinted_texture, untinted_texture
        out = untinted_texture(tex)
        out["path"] = self._image
        tint = tex.get("tint") if self._keep_tint else None
        if tint is None:
            return out
        mode = int(tex.get("tint_mode") or 0)
        key = (tuple(tint), mode)
        if key not in self._tinted:
            done = tinted_texture({"path": self._image}, tint, mode)
            self._tinted[key] = {k: done[k] for k in
                                 ("path", "base", "tint", "tint_mode")
                                 if k in done}
        return {**out, **self._tinted[key]}

    def _edited_material(self, old):
        from dataclasses import replace
        return replace(old, texture=self.edited(old.texture), **self._look)


class RenameMaterialCommand(RestampMaterialCommand):
    """Rename the model's material ``name`` to ``new_name`` as the restamp
    does, taking the material as it is when the command first runs — so it
    can follow another edit of it in one :class:`CompoundCommand` (a library
    colour recoloured with its maps becomes «… (modified)» in one step)."""

    def __init__(self, name, new_name) -> None:
        super().__init__(name, None)
        self._new_name = str(new_name)

    def do(self, scene) -> None:
        if self._new is None:
            old = scene.materials.get(self._name)
            if old is None:
                raise CommandRejected("No material called '%s'" % self._name)
            from dataclasses import replace
            self._new = replace(old, name=self._new_name)
        super().do(scene)


class PurgeUnusedCommand(Command):
    """"Purge Unused", for layers and/or materials.

    Layers are labels, not owners (core.layers), so emptying one cannot
    delete it — an explicit sweep is the only honest way to clear what an
    import left behind. What goes is decided ONCE, on the first ``do``:
    redo must remove exactly what the original run removed, not re-survey a
    model the user has since drawn on.

    Layers come back at their original indices so the panel order survives
    a round trip, and materials return to the registry with their recipe
    intact — the faces never changed, since a purged material is by
    definition one no face wears.
    """

    def __init__(self, layers: bool = True, materials: bool = True) -> None:
        self._do_layers = bool(layers)
        self._do_materials = bool(materials)
        #: (index, Layer) and (name, Material), captured on the first do.
        self._layers: Optional[list] = None
        self._materials: Optional[list] = None

    def _survey(self, scene) -> None:
        from core.purge import unused_layers, unused_materials
        current = list(getattr(scene, "layers", None) or ())
        self._layers = ([(current.index(ly), ly)
                         for ly in unused_layers(scene)]
                        if self._do_layers else [])
        self._materials = ([(n, scene.materials[n])
                            for n in unused_materials(scene)]
                           if self._do_materials else [])

    def counts(self, scene) -> tuple[int, int]:
        """What a run would remove — for the confirmation the panel shows."""
        if self._layers is None:
            self._survey(scene)
        return len(self._layers or []), len(self._materials or [])

    def do(self, scene) -> None:
        if self._layers is None:
            self._survey(scene)
        for _index, ly in self._layers or []:
            if ly in scene.layers:
                scene.layers.remove(ly)
        for name, _material in self._materials or []:
            scene.materials.pop(name, None)
        scene.version += 1

    def undo(self, scene) -> None:
        for index, ly in sorted(self._layers or [], key=lambda p: p[0]):
            if ly not in scene.layers:
                scene.layers.insert(min(index, len(scene.layers)), ly)
        for name, material in self._materials or []:
            scene.materials[name] = material
        scene.version += 1


class AddDimensionCommand(Command):
    """Add a dimension annotation to ``scene.dimensions``, anchored to the
    vertices under its endpoints (if any) so it follows the geometry."""

    def __init__(self, dimension) -> None:
        self.dimension = dimension

    def do(self, scene) -> None:
        if hasattr(self.dimension, "bind"):
            self.dimension.bind(scene)
        scene.dimensions.append(self.dimension)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.dimension in scene.dimensions:
            scene.dimensions.remove(self.dimension)
        scene.version += 1


class DeleteDimensionsCommand(Command):
    """Remove a set of dimensions from ``scene.dimensions``."""

    def __init__(self, dimensions) -> None:
        self._dims = list(dimensions)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.dimensions.index(d), d)
                         for d in self._dims if d in scene.dimensions]
        for d in self._dims:
            if d in scene.dimensions:
                scene.dimensions.remove(d)
            scene.selection.discard(d)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, d in sorted(self._restore):
            scene.dimensions.insert(i, d)
        scene.version += 1


class AddTextLabelCommand(Command):
    """Add a leader-text annotation to ``scene.text_labels``."""

    def __init__(self, label) -> None:
        self.label = label

    def do(self, scene) -> None:
        scene.text_labels.append(self.label)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.label in scene.text_labels:
            scene.text_labels.remove(self.label)
        scene.selection.discard(self.label)
        scene.version += 1


class MoveTextLabelsCommand(Command):
    """Translate the floating label of leader texts: the label end moves,
    the anchor stays pinned and the leader stretches (the classic Move-on-
    text behaviour)."""

    keeps_paint = True

    def __init__(self, labels, delta) -> None:
        self._labels = list(labels)
        self._delta = QVector3D(delta)

    def do(self, scene) -> None:
        for t in self._labels:
            t.offset = t.offset + self._delta
        scene.version += 1

    def undo(self, scene) -> None:
        for t in self._labels:
            t.offset = t.offset - self._delta
        scene.version += 1


class MoveGuidesCommand(Command):
    """Translate construction guides (Tape Measure) with the Move tool
    (#627). A guide line slides parallel to itself; a guide point carries
    its ``origin`` along, so the dashed segment it draws keeps its shape."""

    keeps_paint = True

    def __init__(self, guides, delta) -> None:
        self._guides = list(guides)
        self._delta = QVector3D(delta)

    @staticmethod
    def shift(guide, step: QVector3D) -> None:
        """Apply one step — the tool's live preview uses it too."""
        guide.point = guide.point + step
        if guide.origin is not None:
            guide.origin = guide.origin + step

    def do(self, scene) -> None:
        for g in self._guides:
            self.shift(g, self._delta)
        scene.version += 1

    def undo(self, scene) -> None:
        for g in self._guides:
            self.shift(g, -self._delta)
        scene.version += 1


class RotateGuidesCommand(Command):
    """Rotate construction guides about ``centre``/``axis`` (the Rotate
    tool, #627): the point orbits, a line's direction turns, a guide
    point's ``origin`` orbits with it. Undo puts back the exact values from
    before, so a turn and its undo never drift."""

    def __init__(self, guides, centre: QVector3D, axis: QVector3D,
                 deg: float) -> None:
        self._guides = list(guides)
        self.centre = QVector3D(centre)
        self.axis = QVector3D(axis)
        self.deg = float(deg)
        self._before: list = []

    @staticmethod
    def state(guide) -> tuple:
        """What a rotation changes, copied — the tool's preview keeps it."""
        return (guide, QVector3D(guide.point),
                None if guide.direction is None else QVector3D(guide.direction),
                None if guide.origin is None else QVector3D(guide.origin))

    @staticmethod
    def place(state, m) -> None:
        """Put a guide at ``m`` applied to its ``state`` (``None``: as it was)."""
        guide, point, direction, origin = state
        guide.point = m.map(point) if m is not None else QVector3D(point)
        if direction is not None:
            d = m.mapVector(direction) if m is not None else direction
            guide.direction = (d.normalized() if d.length() > 1e-12
                               else QVector3D(direction))
        if origin is not None:
            guide.origin = m.map(origin) if m is not None else QVector3D(origin)

    def do(self, scene) -> None:
        self._before = [self.state(g) for g in self._guides]
        m = rotation_matrix(self.centre, self.axis, self.deg)
        for st in self._before:
            self.place(st, m)
        scene.version += 1

    def undo(self, scene) -> None:
        for st in self._before:
            self.place(st, None)
        scene.version += 1


class MoveDimensionsCommand(Command):
    """Move dimensions with the Move tool. A dimension ANCHORED at both
    ends slides its LINE by the delta (minus any component along the
    measured segment, so the line stays parallel and the extension lines
    stay square) while the endpoints keep holding their vertices —
    the classic Move-on-dimension, «mover la cota conservando la línea guía»
    (Marco, 2026-09-20). A dimension with a free endpoint moves that
    endpoint rigidly instead. ``modes`` maps each dimension to ``"line"``
    or ``"rigid"``, decided by the tool at grab time."""

    keeps_paint = True

    def __init__(self, modes: dict, delta) -> None:
        self._modes = dict(modes)
        self._delta = QVector3D(delta)

    @staticmethod
    def shift(dim, mode: str, step: QVector3D) -> None:
        """Apply one step — the tool's live preview uses it too."""
        if mode == "line":
            dim.slide_line(step)
        else:
            dim.move_free_ends(lambda p: p + step)

    def do(self, scene) -> None:
        for dim, mode in self._modes.items():
            self.shift(dim, mode, self._delta)
        scene.version += 1

    def undo(self, scene) -> None:
        for dim, mode in self._modes.items():
            self.shift(dim, mode, -self._delta)
        scene.version += 1


class EditTextLabelCommand(Command):
    """Change the text of a leader-text annotation."""

    def __init__(self, label, text: str) -> None:
        self.label = label
        self._new = text
        self._old = label.text

    def do(self, scene) -> None:
        self.label.text = self._new
        scene.version += 1

    def undo(self, scene) -> None:
        self.label.text = self._old
        scene.version += 1


class EditDimensionTextCommand(Command):
    """Change a dimension's custom text (``None`` = back to the measured
    value) — a double-click on the dimension text."""

    def __init__(self, dim, text) -> None:
        self.dim = dim
        self._new = text or None
        self._old = getattr(dim, "text", None)

    def do(self, scene) -> None:
        self.dim.text = self._new
        scene.version += 1

    def undo(self, scene) -> None:
        self.dim.text = self._old
        scene.version += 1


class ChangeCircularDimensionCommand(Command):
    """Change the measurement type or label position of a circular dimension."""

    def __init__(self, dimension, kind, label_outside) -> None:
        self.dimension = dimension
        self.before = (dimension.kind, dimension.label_outside)
        self.after = (kind, label_outside)

    def do(self, scene) -> None:
        self.dimension.kind, self.dimension.label_outside = self.after
        scene.version += 1

    def undo(self, scene) -> None:
        self.dimension.kind, self.dimension.label_outside = self.before
        scene.version += 1


class DeleteTextLabelsCommand(Command):
    """Remove a set of text labels from ``scene.text_labels``."""

    def __init__(self, labels) -> None:
        self._labels = list(labels)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.text_labels.index(t), t)
                         for t in self._labels if t in scene.text_labels]
        for t in self._labels:
            if t in scene.text_labels:
                scene.text_labels.remove(t)
            scene.selection.discard(t)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, t in sorted(self._restore):
            scene.text_labels.insert(i, t)
        scene.version += 1


class AddGuideCommand(Command):
    """Add a construction guide (Tape Measure) to ``scene.guides``."""

    def __init__(self, guide) -> None:
        self.guide = guide

    def do(self, scene) -> None:
        scene.guides.append(self.guide)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.guide in scene.guides:
            scene.guides.remove(self.guide)
        scene.version += 1


class PlaceSectionPlaneCommand(Command):
    """Place a section plane. The new plane immediately becomes
    the ACTIVE cut of the context — the model's, or its group's when it
    belongs to one (#1776); undo restores the previous one."""

    def __init__(self, plane) -> None:
        self.plane = plane
        self._prev_active = None

    def do(self, scene) -> None:
        owner = getattr(self.plane, "owner", None)
        self._prev_active = scene.active_section(owner)
        scene.section_planes.append(self.plane)
        scene.set_active_section(self.plane)
        scene.selection.clear()
        scene.selection.add(self.plane)
        scene.bump_sections()

    def undo(self, scene) -> None:
        if self.plane in scene.section_planes:
            scene.section_planes.remove(self.plane)
        scene.selection.discard(self.plane)
        prev = self._prev_active
        scene.set_active_section(
            prev if prev in scene.section_planes else None,
            owner=getattr(self.plane, "owner", None))
        scene.bump_sections()


class DeleteSectionPlanesCommand(Command):
    """Remove section planes; undo restores them at their positions with
    their active state."""

    def __init__(self, planes) -> None:
        self._planes = list(planes)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.section_planes.index(p), p)
                         for p in self._planes if p in scene.section_planes]
        for p in self._planes:
            if p in scene.section_planes:
                scene.section_planes.remove(p)
            scene.selection.discard(p)
        scene.bump_sections()

    def undo(self, scene) -> None:
        for i, p in sorted(self._restore):
            scene.section_planes.insert(i, p)
        scene.bump_sections()


class ReverseSectionPlaneCommand(Command):
    """Reverse: flip which side the plane hides."""

    def __init__(self, plane) -> None:
        self.plane = plane

    def do(self, scene) -> None:
        self.plane.flip()
        scene.bump_sections()

    def undo(self, scene) -> None:
        self.plane.flip()
        scene.bump_sections()


class SetActiveSectionCommand(Command):
    """Make ``plane`` the active cut (or ``None`` to deactivate) — the
    Active Cut toggle / double-click."""

    def __init__(self, plane, owner=None) -> None:
        self.plane = plane
        #: Whose cut: the plane's context, or — deactivating, ``plane``
        #: ``None`` — the model's unless a group's uid is given (#1776).
        self.owner = (getattr(plane, "owner", None) if plane is not None
                      else owner)
        self._prev = None

    def do(self, scene) -> None:
        self._prev = scene.active_section(self.owner)
        scene.set_active_section(self.plane, owner=self.owner)
        scene.bump_sections()

    def undo(self, scene) -> None:
        prev = self._prev
        scene.set_active_section(
            prev if prev in scene.section_planes else None,
            owner=self.owner)
        scene.bump_sections()


class SetSectionModeCommand(Command):
    """One section plane's mode, from the Browser: whether it CUTS
    (it becomes the active cut — or none is) and whether its FRAME shows.
    Cut and frame, cut only, frame only, or off — one undo step."""

    def __init__(self, plane, cut: bool, frame: bool) -> None:
        self.plane = plane
        self.cut = bool(cut)
        self.frame = bool(frame)
        self._prev = None

    def do(self, scene) -> None:
        owner = getattr(self.plane, "owner", None)
        self._prev = (scene.active_section(owner),
                      bool(getattr(self.plane, "hidden", False)))
        if self.cut:
            scene.set_active_section(self.plane)
        elif self.plane.active:
            scene.set_active_section(None, owner=owner)
        self.plane.hidden = not self.frame
        if self.plane.hidden:
            scene.selection.discard(self.plane)
        scene.bump_sections()

    def undo(self, scene) -> None:
        active, hidden = self._prev
        scene.set_active_section(
            active if active in scene.section_planes else None,
            owner=getattr(self.plane, "owner", None))
        self.plane.hidden = hidden
        scene.bump_sections()


class SetSectionFillCommand(Command):
    """One section plane's own fill — pattern, colour, hatch spacing —
    over the style's. ``fill=None`` goes back to the style's fill."""

    def __init__(self, plane, fill) -> None:
        self.plane = plane
        self.fill = dict(fill) if fill else None
        self._prev = None

    def do(self, scene) -> None:
        prev = getattr(self.plane, "fill", None)
        self._prev = dict(prev) if prev else None
        self.plane.fill = dict(self.fill) if self.fill else None
        scene.bump_sections()

    def undo(self, scene) -> None:
        self.plane.fill = dict(self._prev) if self._prev else None
        scene.bump_sections()


def section_fills_as_the_style(cuts) -> "CompoundCommand":
    """``cuts`` (section planes and boxes) back to the style's fill pattern
    in one undo step; a colour or a spacing of their own stays."""
    return CompoundCommand(
        SetSectionFillCommand(cut, {k: v for k, v in (cut.fill or {}).items()
                                    if k != "pattern"})
        for cut in cuts)


class SetSectionBoxesCommand(Command):
    """The section boxes as a whole, in one undo step: ``entries`` is the
    new list, ``[(box, state)]`` — each box OBJECT with the state it takes
    (a :class:`core.section.SectionBox` value; see ``SectionBox.assign``).
    A box left out of the list leaves the model; a new object joins it.

    Boxes keep their identity across every change and its undo, as section
    planes do, so the Browser rows, the selection, the scenes (by uid) and
    the fill steps holding a box keep pointing at the box the scene has.
    Build it with :func:`section_box_added`, :func:`section_box_changed`
    or :func:`section_boxes_removed`."""

    keeps_paint = True

    def __init__(self, entries) -> None:
        self.entries = [(box, state.copy()) for box, state in entries]
        self._before = None

    def do(self, scene) -> None:
        self._before = [(b, b.copy()) for b in scene.section_boxes]
        kept = {id(b) for b, _s in self.entries}
        for box, state in self.entries:
            box.assign(state)
        scene.section_boxes[:] = [b for b, _s in self.entries]
        for box, _s in self._before:
            if id(box) not in kept:
                scene.selection.discard(box)
        scene.version += 1

    def undo(self, scene) -> None:
        had = {id(b) for b, _s in self._before}
        for box, state in self._before:
            box.assign(state)
        scene.section_boxes[:] = [b for b, _s in self._before]
        for box, _s in self.entries:
            if id(box) not in had:
                scene.selection.discard(box)
        scene.version += 1


def _others(scene, box, active: bool) -> list:
    """The entries of every box but ``box``: as they are — or, when
    ``box`` is to cut, with their cut off (ONE box cuts at a time)."""
    out = []
    for b in scene.section_boxes:
        if b is box:
            continue
        state = b.copy()
        if active:
            state.active = False
        out.append((b, state))
    return out


def section_box_added(scene, box) -> SetSectionBoxesCommand:
    """Put ``box`` (a new SectionBox) in the model, after the others."""
    return SetSectionBoxesCommand(_others(scene, box, box.active)
                                  + [(box, box.copy())])


def section_box_changed(scene, box, state) -> SetSectionBoxesCommand:
    """``box`` takes ``state`` (corners, cut, frame, fill, name); a box
    set to cut takes the cut off the others."""
    entries = []
    for b in scene.section_boxes:
        if b is box:
            entries.append((b, state.copy()))
        else:
            other = b.copy()
            if state.active:
                other.active = False
            entries.append((b, other))
    return SetSectionBoxesCommand(entries)


def section_boxes_removed(scene, boxes) -> SetSectionBoxesCommand:
    """Take ``boxes`` out of the model."""
    gone = {id(b) for b in boxes}
    return SetSectionBoxesCommand([(b, b.copy()) for b in scene.section_boxes
                                   if id(b) not in gone])


class RenameSectionPlaneCommand(Command):
    """A section plane's name and symbol (the symbol reads on its frame and
    in the sheets' section marks)."""

    def __init__(self, plane, name: str, symbol: str) -> None:
        self.plane = plane
        self.name = name
        self.symbol = symbol
        self._prev = None

    def do(self, scene) -> None:
        self._prev = (self.plane.name, self.plane.symbol)
        self.plane.name, self.plane.symbol = self.name, self.symbol
        scene.bump_sections()

    def undo(self, scene) -> None:
        self.plane.name, self.plane.symbol = self._prev
        scene.bump_sections()


class AddSheetCommand(Command):
    """A new sheet at the end of the set."""

    def __init__(self, sheet) -> None:
        self.sheet = sheet

    def do(self, scene) -> None:
        scene.compositions.append(self.sheet)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.sheet in scene.compositions:
            scene.compositions.remove(self.sheet)
        scene.version += 1


class PlaceViewCommand(Command):
    """A view frame placed on a sheet — a scene dropped on it in the
    Browser. One undo step."""

    def __init__(self, sheet, frame) -> None:
        self.sheet = sheet
        self.frame = frame

    def do(self, scene) -> None:
        self.sheet.frames.append(self.frame)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.frame in self.sheet.frames:
            self.sheet.frames.remove(self.frame)
        scene.version += 1


class MoveSheetCommand(Command):
    """A sheet to another place in the set: the order the strip shows,
    the atlas prints and {hoja} counts."""

    def __init__(self, sheet, index: int) -> None:
        self.sheet = sheet
        self.index = index
        self._old = None

    def do(self, scene) -> None:
        comps = scene.compositions
        self._old = comps.index(self.sheet)
        comps.remove(self.sheet)
        comps.insert(max(0, min(self.index, len(comps))), self.sheet)
        scene.version += 1

    def undo(self, scene) -> None:
        comps = scene.compositions
        comps.remove(self.sheet)
        comps.insert(self._old, self.sheet)
        scene.version += 1


class _SheetTreeCommand(Command):
    """A change to the sheet explorer's tree (core.sheet_folders), undone by
    putting the whole tree back as it was: folders, their names and
    parents, each sheet's folder and Print flag, the sheet order. The tree
    is small, so the snapshot is cheap — and it is exact, however the
    change moved things around."""

    def __init__(self) -> None:
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def _apply(self, scene) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def do(self, scene) -> None:
        from core import sheet_folders as sf
        if self._after is not None:             # redo: the same result
            sf.restore(scene, self._after)
        else:
            self._before = sf.capture(scene)
            try:
                self._apply(scene)
            except BaseException:
                # History restores the mesh only: the tree goes back here.
                sf.restore(scene, self._before)
                raise
            self._after = sf.capture(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from core import sheet_folders as sf
        if self._before is not None:
            sf.restore(scene, self._before)
        scene.version += 1


class AddSheetFolderCommand(_SheetTreeCommand):
    """A new folder in the sheet explorer, inside ``folder.parent_id``
    (``None``: the top), after the folders already there."""

    def __init__(self, folder) -> None:
        super().__init__()
        self.folder = folder

    def _apply(self, scene) -> None:
        from core import sheet_folders as sf
        scene.sheet_folders.append(self.folder)
        sf.sync_order(scene)


class RenameSheetFolderCommand(_SheetTreeCommand):
    def __init__(self, folder, name: str) -> None:
        super().__init__()
        self.folder = folder
        self.name = name

    def _apply(self, scene) -> None:
        self.folder.name = self.name


class DeleteSheetFoldersCommand(_SheetTreeCommand):
    """Remove folders; the sheets and folders they hold move one level up.
    No sheet is ever deleted with its folder."""

    def __init__(self, folders) -> None:
        super().__init__()
        self.folders = list(folders)

    def _apply(self, scene) -> None:
        from core import sheet_folders as sf
        sf.delete_folders(scene, self.folders)


class MoveSheetItemsCommand(_SheetTreeCommand):
    """Sheets and/or folders into folder ``target_id`` (``None``: the top),
    in front of ``before`` (a sheet or folder) or at the end — what a drag
    and drop in the sheet explorer does. A folder is never put inside
    itself."""

    def __init__(self, sheets, folders, target_id, before=None) -> None:
        super().__init__()
        self.sheets = list(sheets)
        self.folders = list(folders)
        self.target_id = target_id
        self.before = before

    def _apply(self, scene) -> None:
        from core import sheet_folders as sf
        sf.move_items(scene, self.sheets, self.folders, self.target_id,
                      self.before)


class SetSheetPrintCommand(_SheetTreeCommand):
    """The Print switch of these sheets and folders — whether Print all and
    Export all take them (a folder switched off leaves out what it holds,
    whatever their own switches say)."""

    def __init__(self, sheets, printed: bool, folders=()) -> None:
        super().__init__()
        self.sheets = list(sheets)
        self.folders = list(folders)
        self.printed = bool(printed)

    def _apply(self, scene) -> None:
        for c in self.sheets + self.folders:
            c.print_in_all = self.printed


class _SheetSetCommand(Command):
    """A change to the sheet sets (core.sheet_sets, #1519), undone by
    putting every set back as it was — names, members, order, cover — and
    taking back a sheet uid the change handed out. Sheets themselves are
    never added or removed."""

    def __init__(self) -> None:
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def _apply(self, scene) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def do(self, scene) -> None:
        from core import sheet_sets as ss
        if self._after is not None:             # redo: the same result
            ss.restore(scene, self._after)
        else:
            self._before = ss.capture(scene)
            try:
                self._apply(scene)
            except BaseException:
                ss.restore(scene, self._before)
                raise
            self._after = ss.capture(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from core import sheet_sets as ss
        if self._before is not None:
            ss.restore(scene, self._before)
        scene.version += 1


class AddSheetSetCommand(_SheetSetCommand):
    """A new sheet set (its name made unique), with ``sheets`` as its
    first members, in the explorer's order."""

    def __init__(self, sheet_set, sheets=()) -> None:
        super().__init__()
        self.sheet_set = sheet_set
        self.sheets = list(sheets)

    def _apply(self, scene) -> None:
        from core import sheet_sets as ss
        self.sheet_set.name = ss.unique_name(scene, self.sheet_set.name)
        scene.sheet_sets.append(self.sheet_set)
        for c in self.sheets:
            ss.add_to_set(scene, self.sheet_set, c)


class RenameSheetSetCommand(_SheetSetCommand):
    def __init__(self, sheet_set, name: str) -> None:
        super().__init__()
        self.sheet_set = sheet_set
        self.name = name

    def _apply(self, scene) -> None:
        from core import sheet_sets as ss
        name = str(self.name or "").strip()
        if not name:
            raise ss.SheetSetError("a sheet set needs a name")
        if ss.unique_name(scene, name, ignore=self.sheet_set) != name:
            raise ss.SheetSetError(f"there is already a sheet set named "
                                   f"{name!r}")
        self.sheet_set.name = name


class DeleteSheetSetCommand(_SheetSetCommand):
    """Remove a set. Its sheets stay where they are."""

    def __init__(self, sheet_set) -> None:
        super().__init__()
        self.sheet_set = sheet_set

    def _apply(self, scene) -> None:
        scene.sheet_sets[:] = [s for s in scene.sheet_sets
                               if s is not self.sheet_set]


class EditSheetSetCommand(_SheetSetCommand):
    """A set's members and their order, its cover and its description —
    each only when given (``None`` leaves it)."""

    def __init__(self, sheet_set, sheets=None, cover=None,
                 description=None, ordered=True) -> None:
        super().__init__()
        self.sheet_set = sheet_set
        self.sheets = None if sheets is None else list(sheets)
        self.cover = cover            # a sheet, False to clear, None: keep
        self.description = description
        #: With ``sheets``: they print in that order from now on (True), or
        #: in the explorer's (False). The Plan sets box only moves sheets
        #: in and out, so it passes the set's own ``ordered``.
        self.ordered = ordered

    def _apply(self, scene) -> None:
        from core import sheet_sets as ss
        if self.sheets is not None:
            ss.set_members(scene, self.sheet_set, self.sheets,
                           ordered=self.ordered)
        if self.cover is False:
            self.sheet_set.cover_uid = ""
        elif self.cover is not None:
            self.sheet_set.cover_uid = ss.sheet_uid(self.cover)
        if self.description is not None:
            self.sheet_set.description = str(self.description)


class SetSheetSetsOfSheetCommand(_SheetSetCommand):
    """The sets one sheet is in — the sheet's own «Plan sets» list."""

    def __init__(self, sheet, sheet_sets) -> None:
        super().__init__()
        self.sheet = sheet
        self.sheet_sets = list(sheet_sets)

    def _apply(self, scene) -> None:
        from core import sheet_sets as ss
        ss.set_sheet_sets(scene, self.sheet, self.sheet_sets)


class CreatePlanCommand(Command):
    """A floor plan from a group, in one undo step: a horizontal section
    plane at the cut height (made the active cut), a scene looking down on
    it in parallel projection, and — optionally — a sheet with that scene in
    a view frame."""

    def __init__(self, plane, view, sheet=None,
                 add_plane: bool = True) -> None:
        self.plane = plane
        self.view = view
        self.sheet = sheet
        #: False: the plane is already in the model (a view of an existing
        #: cut) — it is made the active cut, not added.
        self.add_plane = add_plane
        self._prev_active = None

    def do(self, scene) -> None:
        self._prev_active = scene.active_section(
            getattr(self.plane, "owner", None))
        if self.add_plane:
            scene.section_planes.append(self.plane)
        scene.set_active_section(self.plane)
        scene.saved_views.append(self.view)
        if self.sheet is not None:
            scene.compositions.append(self.sheet)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.sheet is not None and self.sheet in scene.compositions:
            scene.compositions.remove(self.sheet)
        if self.view in scene.saved_views:
            scene.saved_views.remove(self.view)
        if self.add_plane and self.plane in scene.section_planes:
            scene.section_planes.remove(self.plane)
        prev = self._prev_active
        scene.set_active_section(
            prev if prev in scene.section_planes else None,
            owner=getattr(self.plane, "owner", None))
        scene.selection.discard(self.plane)
        scene.version += 1


class ExplodeCurvesCommand(Command):
    """Explode Curve: the curves the given edges belong to become plain
    segments, each one picked on its own. A circle or an arc selects whole
    because its edges share a curve id; this drops the id, the geometry
    stays exactly as it is. Undo gives every edge its id back."""

    def __init__(self, edges) -> None:
        self.edges = list(edges)
        self._ids: list = []
        self.curves = 0

    def do(self, scene) -> None:
        ids = {e.curve for e in self.edges
               if getattr(e, "curve", None) is not None}
        self.curves = len(ids)
        self._ids = [(e, e.curve) for e in scene.mesh.edges
                     if e.curve in ids]
        for e, _cid in self._ids:
            e.curve = None
        scene.mesh._chunk_dirty = True
        scene.mesh._mut_serial += 1
        scene.version += 1

    def undo(self, scene) -> None:
        for e, cid in self._ids:
            e.curve = cid
        scene.mesh._chunk_dirty = True
        scene.mesh._mut_serial += 1
        scene.version += 1


class WeldEdgesCommand(Command):
    """Weld Edges, the inverse of Explode Curve: loose segments drawn one
    after another become one curve, picked, moved and offset whole like a
    circle or an arc. Every point stays where it is (Join Segments is the
    one that drops points). The edges are walked into chains the way
    :meth:`Mesh.resplit_curves` would cut them anyway — at a fork, or where
    other geometry meets them in their plane — and each chain of two or
    more edges gets a curve id of its own. Undo gives every edge its id
    back."""

    def __init__(self, edges) -> None:
        self.edges = list(edges)
        self._ids: list = []
        self.curves = 0

    def do(self, scene) -> None:
        mesh = scene.mesh
        alive = set(mesh.edges)
        chosen = [e for e in dict.fromkeys(self.edges) if e in alive]
        if len(chosen) < 2:
            raise CommandRejected("No connected edges to weld.")
        mine = set(chosen)
        # The curves the chosen edges leave: what stays of them is cut
        # into its own contours again, as after any other edit.
        old = {e.curve for e in chosen if e.curve is not None}
        self._ids = [(e, e.curve) for e in mesh.edges
                     if e in mine or e.curve in old]
        before = dict(self._ids)
        cid = mesh.next_curve_id()
        for e in chosen:
            e.curve = cid
        mesh.resplit_curves(only={cid})
        runs: dict = {}
        for e in chosen:
            runs.setdefault(e.curve, []).append(e)
        self.curves = 0
        for run in runs.values():
            if len(run) > 1:
                self.curves += 1
            else:                      # a lone edge: nothing to weld it to
                run[0].curve = before[run[0]]
        if not self.curves:
            raise CommandRejected("No connected edges to weld.")
        if old:
            mesh.resplit_curves(only=old)
        mesh._chunk_dirty = True
        mesh._mut_serial += 1
        scene.version += 1

    def undo(self, scene) -> None:
        for e, cid in self._ids:
            e.curve = cid
        scene.mesh._chunk_dirty = True
        scene.mesh._mut_serial += 1
        scene.version += 1


class AddSceneCommand(Command):
    """A saved scene into the list — a new one, or a copy (Duplicate) —
    at ``index`` (``None``: at the end), with the rest of its folder;
    undo takes it away again. Renamed in
    :class:`core.saved_views.RenameSceneCommand`."""

    def __init__(self, view, index: Optional[int] = None) -> None:
        self.view = view
        self.index = index

    def do(self, scene) -> None:
        views = scene.saved_views
        at = len(views) if self.index is None else self.index
        views.insert(max(0, min(at, len(views))), self.view)
        # Filed in a folder, it goes with the rest of that folder.
        from core.scene_folders import sync_order
        sync_order(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.view in scene.saved_views:
            scene.saved_views.remove(self.view)
        scene.version += 1


class DeleteScenesCommand(Command):
    """Delete saved scenes, several at once (#280); undo puts each back in
    its place in the list."""

    def __init__(self, views) -> None:
        self.views = list(views)
        self._at: list = []

    def do(self, scene) -> None:
        self._at = [(scene.saved_views.index(v), v) for v in self.views
                    if v in scene.saved_views]
        for _i, v in self._at:
            scene.saved_views.remove(v)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, v in sorted(self._at, key=lambda t: t[0]):
            scene.saved_views.insert(i, v)
        scene.version += 1


class UpdateSceneCommand(Command):
    """Update a scene from the live view, keeping its name; undo gives it
    back what it remembered before (#1158)."""

    def __init__(self, view, camera, style=None) -> None:
        self.view = view
        self.camera = camera
        #: The style of the view it is taken from, when that view has its
        #: own (one of several views, #1306); else the scene's.
        self.style = style
        self._before: dict = {}
        self._after: Optional[dict] = None

    def do(self, scene) -> None:
        self._before = dict(self.view.__dict__)
        if self._after is None:          # redo puts back the same capture
            self.view.recapture(scene, self.camera, self.style)
            self._after = dict(self.view.__dict__)
        else:
            self.view.__dict__.update(self._after)
        scene.version += 1

    def undo(self, scene) -> None:
        self.view.__dict__.update(self._before)
        scene.version += 1


class SceneTreeCommand(Command):
    """A change to the Scenes tab's tree — a folder made, renamed or taken
    away, rows dragged into a folder or to another place (#1158). ``change``
    does it with the helpers of :mod:`core.scene_folders` and returns
    whether anything changed (False: rejected, nothing to undo). Undo puts
    back the order of the scenes, their folders and the folder tree; redo
    puts back what the change left, without running it again."""

    def __init__(self, change) -> None:
        self.change = change
        self._before: Optional[tuple] = None
        self._after: Optional[tuple] = None

    def do(self, scene) -> None:
        from core import scene_folders as SF
        if self._after is not None:
            SF.restore(scene, self._after)
        else:
            self._before = SF.state(scene)
            if not self.change(scene):
                SF.restore(scene, self._before)
                raise CommandRejected("Nothing to change")
            self._after = SF.state(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from core import scene_folders as SF
        SF.restore(scene, self._before)
        scene.version += 1


class MoveSectionPlanesCommand(Command):
    """Translate section planes (the Move tool)."""

    keeps_paint = True

    def __init__(self, planes, delta: QVector3D) -> None:
        self._planes = list(planes)
        self.delta = QVector3D(delta)

    def do(self, scene) -> None:
        for p in self._planes:
            p.point = p.point + self.delta
        scene.bump_sections()

    def undo(self, scene) -> None:
        for p in self._planes:
            p.point = p.point - self.delta
        scene.bump_sections()


class RotateSectionPlanesCommand(Command):
    """Rotate section planes about ``centre``/``axis`` (the Rotate tool):
    the origin orbits and the normal turns."""

    def __init__(self, planes, centre: QVector3D, axis: QVector3D,
                 deg: float) -> None:
        self._planes = list(planes)
        self.centre = QVector3D(centre)
        self.axis = QVector3D(axis)
        self.deg = float(deg)

    def _apply(self, scene, deg: float) -> None:
        m = rotation_matrix(self.centre, self.axis, deg)
        for p in self._planes:
            p.point = m.map(p.point)
            n = m.mapVector(p.normal)
            if n.length() > 1e-12:
                p.normal = n.normalized()
        scene.bump_sections()

    def do(self, scene) -> None:
        self._apply(scene, self.deg)

    def undo(self, scene) -> None:
        self._apply(scene, -self.deg)


class ChangeGuideCommand(Command):
    """Re-aim an existing guide line (Protractor hot retype: after the guide
    is created, a typed angle updates it until the next click/command)."""

    def __init__(self, guide, direction) -> None:
        self.guide = guide
        self.new = QVector3D(direction).normalized()
        self.old: Optional[QVector3D] = None

    def do(self, scene) -> None:
        self.old = self.guide.direction
        self.guide.direction = QVector3D(self.new)
        scene.version += 1

    def undo(self, scene) -> None:
        self.guide.direction = self.old
        scene.version += 1


class SetGuideCircleRadiusCommand(Command):
    """Change an analytic guide circle's radius, undoably."""

    def __init__(self, guide, radius: float) -> None:
        self.guide = guide
        self.radius = radius
        self.old = guide.radius

    def do(self, scene) -> None:
        self.guide.radius = self.radius
        scene.version += 1

    def undo(self, scene) -> None:
        self.guide.radius = self.old
        scene.version += 1


class DeleteGuidesCommand(Command):
    """Remove construction guides (the Eraser, or Edit ▸ Delete Guides)."""

    def __init__(self, guides) -> None:
        self._guides = list(guides)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.guides.index(g), g)
                         for g in self._guides if g in scene.guides]
        for g in self._guides:
            if g in scene.guides:
                scene.guides.remove(g)
            scene.selection.discard(g)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, g in sorted(self._restore):
            scene.guides.insert(i, g)
        scene.version += 1


class AddImagePlaneCommand(Command):
    """Place an imported reference image (``File ▸ Import ▸ Image``).

    The image lands on its own layer so it can be switched off without taking
    the drawing with it (the reasoning behind ``layers.SURVEY_LAYER``); the
    command creates that layer when missing and takes it back on undo, so
    importing and undoing leaves the document exactly as it was.
    """

    def __init__(self, image) -> None:
        self.image = image
        self._made_layer = False

    def do(self, scene) -> None:
        from core.layers import Layer
        name = getattr(self.image, "layer", None)
        self._made_layer = False
        if name and scene.layer(name) is None:
            scene.layers.append(Layer(name))
            self._made_layer = True
        scene.image_planes.append(self.image)
        scene.selection.clear()
        scene.selection.add(self.image)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.image in scene.image_planes:
            scene.image_planes.remove(self.image)
        scene.selection.discard(self.image)
        if self._made_layer:
            name = getattr(self.image, "layer", None)
            ly = scene.layer(name) if name else None
            if ly is not None:
                scene.layers.remove(ly)
            self._made_layer = False
        scene.version += 1


class AddPointCloudCommand(Command):
    """Bring in an imported point cloud (``georef.pointcloud``), one undo
    step. Like a reference image it rides its own layer, which the command
    creates when missing and takes back on undo.

    A layer the command creates is created LOCKED (#1920; the import puts
    the cloud on ``layers.POINT_CLOUD_LAYER``): a scan comes in where its
    survey put it, no click selects it and no tool moves it until the user
    unlocks the layer. A layer that already exists is left as the user set
    it — a second scan joins the first one's layer, locked or not."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, cloud) -> None:
        self.cloud = cloud
        self._made_layer = False

    def do(self, scene) -> None:
        from core.layers import Layer
        name = getattr(self.cloud, "layer", None)
        self._made_layer = False
        if name and scene.layer(name) is None:
            scene.layers.append(Layer(name, locked=True))
            self._made_layer = True
        scene.point_clouds.append(self.cloud)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.cloud in scene.point_clouds:
            scene.point_clouds.remove(self.cloud)
        # Out of the document, out of the selection: a tool would still
        # move it, and Delete would try to take it out a second time.
        scene.selection.discard(self.cloud)
        if self._made_layer:
            name = getattr(self.cloud, "layer", None)
            ly = scene.layer(name) if name else None
            if ly is not None:
                scene.layers.remove(ly)
            self._made_layer = False
        scene.version += 1


class RemovePointCloudsCommand(Command):
    """Take point clouds out of the document; undo puts them back where
    they were in the list."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, clouds) -> None:
        self.clouds = list(clouds)
        self._slots: list = []

    def do(self, scene) -> None:
        self._slots = [(scene.point_clouds.index(c), c)
                       for c in self.clouds if c in scene.point_clouds]
        for _i, cloud in self._slots:
            scene.point_clouds.remove(cloud)
            scene.selection.discard(cloud)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, cloud in sorted(self._slots, key=lambda s: s[0]):
            scene.point_clouds.insert(i, cloud)
        scene.version += 1


class SetPointCloudDisplayCommand(Command):
    """Change how the clouds are drawn — shown or not, colour mode, point
    size — one undo step, like any other change to the document.

    A cloud hidden leaves the selection: a click could not pick it now, so
    no tool may keep acting on it either. Undo puts it back. (What keeps a
    cloud from being picked or moved is its LAYER's lock, #1920.)"""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, clouds, **changes) -> None:
        self.clouds = list(clouds)
        self.changes = {k: v for k, v in changes.items()
                        if k in ("visible", "color_mode", "point_size")}
        self._before: list = []
        self._dropped: list = []

    def do(self, scene) -> None:
        self._before = [{k: getattr(c, k) for k in self.changes}
                        for c in self.clouds]
        for cloud in self.clouds:
            for key, value in self.changes.items():
                setattr(cloud, key, value)
        self._dropped = [c for c in self.clouds if c in scene.selection
                         and not c.visible]
        for cloud in self._dropped:
            scene.selection.discard(cloud)
        scene.version += 1

    def undo(self, scene) -> None:
        for cloud, before in zip(self.clouds, self._before):
            for key, value in before.items():
                setattr(cloud, key, value)
        scene.selection.update(c for c in self._dropped
                               if c in scene.point_clouds)
        scene.version += 1


class RelinkPointCloudCommand(Command):
    """Point a linked point cloud (``georef.copc_cloud``) at another file:
    Relocate…, for a file that was moved or renamed, or that is on another
    computer and was not opened by itself. ``opened`` is the file already
    opened off the UI thread (``georef.copc_cloud.open_file``).

    One undo step. Undo puts back the link as it was — its path, its
    status, and whatever had been read of the old file — and redo the new
    one with what was read of it meanwhile, so neither reads a node
    twice (unless memory ran short meanwhile: the nodes of the link put
    aside are the first the loader's cache lets go of). The cloud's
    placement, survey offset, layer and colours are not the link's: they
    stay as they are."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, cloud, opened) -> None:
        self.cloud = cloud
        self.opened = opened
        self._before = None
        self._after = None

    def do(self, scene) -> None:
        self._before = self.cloud.link_state()
        if self._after is not None:
            self.cloud.restore_link(self._after)
        else:
            self.cloud.attach(self.opened)
        # The cloud alone changed: the model's caches stay.
        scene.bump_clouds()

    def undo(self, scene) -> None:
        if self._before is None:
            return
        self._after = self.cloud.link_state()
        self.cloud.restore_link(self._before)
        scene.bump_clouds()


def numpy_matrix(m):
    """A ``QMatrix4x4`` as a ``(4, 4)`` float64 NumPy matrix, row-major the
    way NumPy indexes it (``m[:3, 3]`` the translation). ``data()`` is
    COLUMN-major, hence the Fortran reshape — the easy place to get a
    point cloud turned the wrong way."""
    import numpy as np
    return np.array(m.data(), dtype=np.float64).reshape(4, 4, order="F")


class TransformPointCloudsCommand(Command):
    """Move, turn or scale point clouds (the Move, Rotate and Scale tools,
    #1920): ``delta`` — a ``(4, 4)`` NumPy matrix acting on world points —
    is put in front of each cloud's placement, ``xform = delta @ xform``.

    The points themselves are never touched (see ``georef.pointcloud``):
    the command swaps sixteen numbers per cloud, and its bump is the
    clouds' own (``Scene.bump_clouds``), so the model's caches — the pick
    index of a big model takes seconds — stay. Each cloud's placement
    BEFORE is recorded when the command runs, not when it is built: Rotate
    and Scale retype the last operation by undoing it and running a new
    one, and that one must start from where the undo left the cloud.

    The matrices come from the tools' own helpers (:func:`rotation_matrix`,
    :func:`scale_matrix`) through :meth:`rotation` and :meth:`scaling`, so
    a cloud turns exactly as the groups beside it do; composition is in
    double precision from there on."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, clouds, delta) -> None:
        import numpy as np
        self.clouds = list(clouds)
        self.delta = np.array(delta, dtype=np.float64).reshape(4, 4)
        self._before: list = []

    @staticmethod
    def translation(delta: QVector3D):
        """The matrix that moves by ``delta``."""
        import numpy as np
        m = np.eye(4)
        m[:3, 3] = (delta.x(), delta.y(), delta.z())
        return m

    @staticmethod
    def rotation(centre: QVector3D, axis: QVector3D, deg: float):
        """The matrix that turns ``deg`` about ``axis`` through ``centre``
        — :func:`rotation_matrix`'s."""
        return numpy_matrix(rotation_matrix(centre, axis, deg))

    @staticmethod
    def scaling(anchor: QVector3D, factor, axes=None):
        """The matrix that scales by ``factor`` (one number, or one per
        axis; negative mirrors) about ``anchor`` — :func:`scale_matrix`'s."""
        return numpy_matrix(scale_matrix(anchor, factor, axes))

    def do(self, scene) -> None:
        self._before = [(c, c.xform.copy()) for c in self.clouds]
        for cloud, before in self._before:
            cloud.xform = self.delta @ before
            cloud.settle_colours()
        scene.bump_clouds()

    def undo(self, scene) -> None:
        for cloud, before in self._before:
            cloud.xform = before.copy()
            cloud.settle_colours()
        scene.bump_clouds()


class MakeImageGroupCommand(Command):
    """Wrap imported photos in a group or component without texturing faces.

    The image entities move from ``scene.image_planes`` into the container's
    definition.  Keeping them as images is the semantic difference that makes
    them draw in Shaded, Monochrome, Hidden line and Wireframe too.
    """

    def __init__(self, images, component: bool = False,
                 name: str | None = None) -> None:
        self.images = list(images)
        self.component = bool(component)
        self.name = name
        self.group = None
        self._indices: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        if self.group is None:
            default = ""
            if len(self.images) == 1:
                image = self.images[0]
                default = image.name or _Path(image.path).stem
            self.group = Group(Mesh(), name=self.name or default or None)
            self.group.xform = QMatrix4x4()
            self.group.component = self.component
            self.group.images = self.images
            layers = {getattr(image, "layer", None) for image in self.images}
            if len(layers) == 1:
                self.group.layer = next(iter(layers))
        self._indices = sorted(
            ((scene.image_planes.index(image), image)
             for image in self.images if image in scene.image_planes),
            key=lambda pair: pair[0])
        for _index, image in self._indices:
            scene.image_planes.remove(image)
            scene.selection.discard(image)
        if self.group not in scene.groups:
            scene.groups.append(self.group)
        scene.selection.clear()
        scene.selection.add(self.group)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.group in scene.groups:
            scene.groups.remove(self.group)
        scene.selection.discard(self.group)
        for index, image in self._indices:
            scene.image_planes.insert(min(index, len(scene.image_planes)), image)
        scene.selection = set(self.images)
        scene.version += 1


class DeleteImagePlanesCommand(Command):
    """Remove reference images (Delete / the Eraser). Positions are restored
    so undo puts each one back where it sat in the stacking order."""

    def __init__(self, images) -> None:
        self._images = list(images)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.image_planes.index(im), im)
                         for im in self._images if im in scene.image_planes]
        for im in self._images:
            if im in scene.image_planes:
                scene.image_planes.remove(im)
            scene.selection.discard(im)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, im in sorted(self._restore, key=lambda t: t[0]):
            scene.image_planes.insert(i, im)
        scene.version += 1


class TransformImagePlaneCommand(Command):
    """Set an image's corner and edge vectors — the one undoable step behind
    scaling, moving and rotating it. Callers compute the new frame (e.g.
    ``ImagePlane.scaled``) and hand it over; the command only swaps it in, so
    every way of reshaping an image shares one reversible operation."""

    def __init__(self, image, origin=None, u=None, v=None) -> None:
        from PySide6.QtGui import QVector3D
        self.image = image
        self._new = (
            QVector3D(origin) if origin is not None else None,
            QVector3D(u) if u is not None else None,
            QVector3D(v) if v is not None else None,
        )
        self._old: tuple | None = None

    def do(self, scene) -> None:
        from PySide6.QtGui import QVector3D
        im = self.image
        self._old = (QVector3D(im.origin), QVector3D(im.u), QVector3D(im.v))
        origin, u, v = self._new
        if origin is not None:
            im.origin = QVector3D(origin)
        if u is not None:
            im.u = QVector3D(u)
        if v is not None:
            im.v = QVector3D(v)
        scene.version += 1

    def undo(self, scene) -> None:
        from PySide6.QtGui import QVector3D
        if self._old is None:
            return
        origin, u, v = self._old
        self.image.origin = QVector3D(origin)
        self.image.u = QVector3D(u)
        self.image.v = QVector3D(v)
        scene.version += 1


class SetImagePlaneOpacityCommand(Command):
    """Fade a reference image (a scan you trace over, an orthomosaic under
    the model) — one undoable step."""

    def __init__(self, image, opacity: float) -> None:
        self.image = image
        self.opacity = max(0.0, min(1.0, float(opacity)))
        self._old = float(getattr(image, "opacity", 1.0))

    def do(self, scene) -> None:
        self.image.opacity = self.opacity
        scene.version += 1

    def undo(self, scene) -> None:
        self.image.opacity = self._old
        scene.version += 1


class MoveImagePlanesCommand(Command):
    """Translate reference images (the Move tool). Only the origin corner
    moves — the edge vectors carry size and orientation, so a move can never
    resize or turn the picture by accident."""

    keeps_paint = True

    def __init__(self, images, delta: QVector3D) -> None:
        self._images = list(images)
        self.delta = QVector3D(delta)

    def _apply(self, scene, delta: QVector3D) -> None:
        for im in self._images:
            im.origin = im.origin + delta
        scene.version += 1

    def do(self, scene) -> None:
        self._apply(scene, self.delta)

    def undo(self, scene) -> None:
        self._apply(scene, -self.delta)


class RotateImagePlanesCommand(Command):
    """Rotate reference images about ``centre``/``axis`` (the Rotate tool):
    the origin orbits and both edge vectors turn with it, so the picture keeps
    its size and its proportions and simply faces a new way. Rotating about an
    axis off the image's own plane tilts it, which is how a facade photo gets
    stood up against a wall."""

    def __init__(self, images, centre: QVector3D, axis: QVector3D,
                 deg: float) -> None:
        self._images = list(images)
        self.centre = QVector3D(centre)
        self.axis = QVector3D(axis)
        self.deg = float(deg)

    def _apply(self, scene, deg: float) -> None:
        m = rotation_matrix(self.centre, self.axis, deg)
        for im in self._images:
            im.origin = m.map(im.origin)
            im.u = m.mapVector(im.u)
            im.v = m.mapVector(im.v)
        scene.version += 1

    def do(self, scene) -> None:
        self._apply(scene, self.deg)

    def undo(self, scene) -> None:
        self._apply(scene, -self.deg)


class ScaleImagePlanesCommand(Command):
    """Uniformly scale reference images about ``anchor`` (the Scale tool).

    Both edge vectors take the same factor, so the picture is never distorted
    — which is the whole reason a scan is worth scaling: you set it against a
    distance you know and everything else on it becomes measurable. A negative
    factor mirrors the image through the anchor, as it does for geometry.
    """

    def __init__(self, images, anchor: QVector3D, factor, axes=None) -> None:
        self._images = list(images)
        self.axes = axes
        self.anchor = QVector3D(anchor)
        # A float scales uniformly; a 3-tuple per axis (the grip box).
        self.factor = (tuple(float(f) for f in factor)
                       if isinstance(factor, (tuple, list)) else float(factor))

    def _apply(self, scene, factor: float) -> None:
        m = scale_matrix(self.anchor, factor, self.axes)
        for im in self._images:
            im.origin = m.map(im.origin)
            im.u = m.mapVector(im.u)
            im.v = m.mapVector(im.v)
        scene.version += 1

    def do(self, scene) -> None:
        self._apply(scene, self.factor)

    def undo(self, scene) -> None:
        self._apply(scene, invert_scale_factor(self.factor))


class AddGeoPathCommand(Command):
    """Add a traced georef path to ``scene.geo_paths`` (Track G)."""

    def __init__(self, path) -> None:
        self.path = path

    def do(self, scene) -> None:
        scene.geo_paths.append(self.path)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.path in scene.geo_paths:
            scene.geo_paths.remove(self.path)
        scene.selection.discard(self.path)
        scene.version += 1


class AutoTagDrawnFacesCommand(Command):
    """Tag-as-you-draw (BIM active class): the final step of a draw plan when
    ``scene.active_ifc`` is set. Stamps the active tag on the faces the plan
    itself created — the drawn polygon, auto-closed cycles, chord halves —
    identified through their ``AddFaceCommand``s, so churn re-emissions
    (``auto=False``) and neighbouring rebuilt faces are never touched. A face
    that inherited a tag from a tagged mother keeps it.

    Each draw commit becomes its OWN BIM object (a fresh id is allocated at
    execution time; the activation only fixes class + name): a wall drawn per
    trace = one object per wall, so the largest-face metrado stays honest —
    one shared id across many walls would under-report (the panel/IFC read
    the biggest face of the whole set).

    Runs inside the draw's :class:`SnapshotCompound`, before the after-state
    snapshot, so undo/redo restore the tags exactly; its own undo is a no-op
    (the snapshot restore reverts the attrs)."""

    def __init__(self, face_commands, tag: dict) -> None:
        self._face_cmds = list(face_commands)
        self._tag = dict(tag)

    def do(self, scene) -> None:
        from core.bim import next_object_id
        tag = dict(self._tag)
        tag["id"] = next_object_id(scene)
        from core.ifc_identity import new_identity
        tag["uid"] = new_identity()
        live = scene.mesh.faces
        for fc in self._face_cmds:
            f = getattr(fc, "face", None)
            if f is not None and f in live and not f.attrs.get("ifc"):
                f.attrs["ifc"] = dict(tag)

    def undo(self, scene) -> None:
        pass


class AddGeoPointsCommand(Command):
    """Import a batch of survey points into ``scene.geo_points`` (Track G).
    When the import also anchored the scene datum (first georef action on the
    document), the datum travels with the command so undo restores the
    previous one."""

    def __init__(self, points, datum=None) -> None:
        self._points = list(points)
        self._datum = datum
        self._prev_datum = None

    def do(self, scene) -> None:
        if self._datum is not None:
            self._prev_datum = scene.georef
            scene.georef = self._datum
        scene.geo_points.extend(self._points)
        scene.version += 1

    def undo(self, scene) -> None:
        for p in self._points:
            if p in scene.geo_points:
                scene.geo_points.remove(p)
        if self._datum is not None:
            scene.georef = self._prev_datum
        scene.version += 1


class DeleteGeoPointsCommand(Command):
    """Remove survey points from ``scene.geo_points``."""

    def __init__(self, points) -> None:
        self._points = list(points)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.geo_points.index(p), p)
                         for p in self._points if p in scene.geo_points]
        for p in self._points:
            if p in scene.geo_points:
                scene.geo_points.remove(p)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, p in sorted(self._restore):
            scene.geo_points.insert(i, p)
        scene.version += 1


class DeleteGeoPathsCommand(Command):
    """Remove georef paths from ``scene.geo_paths``."""

    def __init__(self, paths) -> None:
        self._paths = list(paths)
        self._restore: list[tuple[int, object]] = []

    def do(self, scene) -> None:
        self._restore = [(scene.geo_paths.index(p), p)
                         for p in self._paths if p in scene.geo_paths]
        for p in self._paths:
            if p in scene.geo_paths:
                scene.geo_paths.remove(p)
            scene.selection.discard(p)
        scene.version += 1

    def undo(self, scene) -> None:
        for i, p in sorted(self._restore):
            scene.geo_paths.insert(i, p)
        scene.version += 1


class ToggleGeoPathClosedCommand(Command):
    """Flip open ↔ closed (loop) on a set of georef paths."""

    def __init__(self, paths) -> None:
        self._paths = list(paths)

    def _flip(self, scene) -> None:
        for p in self._paths:
            p.closed = not p.closed
        scene.version += 1

    do = _flip
    undo = _flip


class SetGeoPathSurfaceCommand(Command):
    """Set the terrain-surface mode (None/"flat"/"draped") on georef paths.

    A surface implies a closed polygon, so this also closes the path; undo
    restores the prior mode and closed flag. Built triangles are recomputed
    outside (they depend on the DEM), so they're just cleared here.
    """

    def __init__(self, paths, mode) -> None:
        self.mode = mode
        self._paths = list(paths)
        self._prev: list = []

    def do(self, scene) -> None:
        self._prev = [(p, p.surface, p.closed) for p in self._paths]
        for p in self._paths:
            p.surface = self.mode
            if self.mode:
                p.closed = True
            p._surface_tris = None
        scene.version += 1

    def undo(self, scene) -> None:
        for p, surface, closed in self._prev:
            p.surface = surface
            p.closed = closed
            p._surface_tris = None
        scene.version += 1


class MoveGeoPathNodeCommand(Command):
    """Move one node of a georef path to a new position (undoable)."""

    def __init__(self, path, index, new_point) -> None:
        from PySide6.QtGui import QVector3D
        self.path = path
        self.index = index
        self._new = QVector3D(new_point)
        self._old = None

    def do(self, scene) -> None:
        from PySide6.QtGui import QVector3D
        self._old = QVector3D(self.path.points[self.index])
        self.path.points[self.index] = QVector3D(self._new)
        scene.version += 1

    def undo(self, scene) -> None:
        from PySide6.QtGui import QVector3D
        self.path.points[self.index] = QVector3D(self._old)
        scene.version += 1


class SetFaceTextureCommand(Command):
    """Apply an image texture (``{"path","sw","sh"}``) to a set of faces, or
    clear it with ``None`` — stored in each face's ``attrs["texture"]`` (rides
    the rebuild like the colour). Topology-free, so the attrs swap inverts it.
    A list gives each face its own texture."""

    def __init__(self, faces, texture) -> None:
        self._faces = list(faces)
        if not isinstance(texture, (list, tuple)):
            texture = [texture] * len(self._faces)
        self._texs = [dict(t) if t is not None else None for t in texture]
        self._old: Optional[list] = None

    def do(self, scene) -> None:
        if self._old is None:
            self._old = [f.attrs.get("texture") for f in self._faces]
        for f, tex in zip(self._faces, self._texs):
            if tex is None:
                f.attrs.pop("texture", None)
            else:
                f.attrs["texture"] = dict(tex)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1

    def undo(self, scene) -> None:
        for f, old in zip(self._faces, self._old or []):
            if old is None:
                f.attrs.pop("texture", None)
            else:
                f.attrs["texture"] = dict(old)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1


class SetFaceBackCommand(Command):
    """Paint the BACK side of a set of faces: ``attrs["back"]`` becomes the
    given material dict (``color``/``texture``/``opacity``/``mat``, the same
    keys the front uses), or the side goes back to the style's default with
    ``None``. Per face, because a positioned texture keeps its ``uvw`` only
    on the plane it was fitted for (see the Paint tool). Topology-free, so
    the attrs swap inverts it — the old value may be ``True`` (a two-sided
    face) and comes back as such."""

    def __init__(self, faces, backs) -> None:
        self._faces = list(faces)
        # One dict per face, ``True`` (mirror the front) or None for all.
        if backs is None or backs is True or isinstance(backs, dict):
            backs = [backs] * len(self._faces)
        self._backs = [dict(b) if isinstance(b, dict) else b for b in backs]
        self._old: Optional[list] = None

    @staticmethod
    def _put(f, value) -> None:
        if value is None:
            f.attrs.pop("back", None)
        else:
            f.attrs["back"] = dict(value) if isinstance(value, dict) else value

    def do(self, scene) -> None:
        if self._old is None:
            self._old = [f.attrs.get("back") for f in self._faces]
        for f, b in zip(self._faces, self._backs):
            self._put(f, b)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1

    def undo(self, scene) -> None:
        for f, old in zip(self._faces, self._old or []):
            self._put(f, old)
        _dirty_group_chunks(scene, self._faces)
        scene.version += 1


def translate_points(scene, keys: set, delta: QVector3D) -> None:
    """Move every shared vertex whose position key is in ``keys`` by ``delta``.

    Because vertices are shared, every edge and face referencing a moved vertex
    follows for free — the mechanic behind raising a ridge into a gable roof.
    """
    from core import mesh_mirror
    near = mesh_mirror.vertices_near_keys(scene.mesh, keys)
    moving = [v for v in (scene.mesh.vertices if near is None else near)
              if _key(v.position) in keys]
    _translate_vertices(scene, moving, delta)


def _translate_vertices(scene, moving, delta: QVector3D) -> None:
    for v in moving:
        scene.mesh.move_vertex(v, delta)
    scene.version += 1


def defect_names() -> dict:
    """The words a refused weld uses for each defect kind."""
    from core.i18n import tr
    return {
        "duplicate_face": tr("a face doubled over another"),
        "overlapping_face": tr("two faces overlapping in one plane"),
        "pinched_face": tr("a face that touches itself"),
        "crossed_face": tr("a face whose sides cross"),
        "flat_face": tr("a face with no area"),
        "zero_edge": tr("an edge of zero length"),
    }


def _weld_landed(mesh, moved_keys: set) -> None:
    """Merge a moved vertex into the one it landed on.

    Lowering a box's top edge onto its bottom edge turns the box into a
    ramp — the endpoint snap puts each moved corner exactly on another
    vertex. Left as two vertices at one point, the side face became a
    zero-area sliver and the vertical edges zero-length; nothing showed it
    until Make Group copied the geometry, welded on the way, and refused the
    edge whose ends were now one vertex (#341, @pacaeiro). The caller has
    already found a stationary vertex sharing a moved vertex's key.

    The weld drops a wall left with under three corners. A wall flattened
    along a curve keeps more (#1294): push/pull merges an arc's nearly flat
    neighbouring walls, and the end one into the side wall it meets
    tangentially. Its loop then goes out along the curve and back: a spur,
    or the whole loop for a wall that was all curve. Spurs reaching a
    landed vertex are cut off (:func:`_without_spurs`); a wall left with
    under three corners goes, the rest is rebuilt on what remains."""
    mesh.weld_coincident()
    for f in list(mesh.faces):
        if f.hole_loops or not any(_key(v.position) in moved_keys
                                   for v in f.loop):
            continue
        kept = _without_spurs(f.loop, moved_keys)
        if len(kept) == len(f.loop):
            continue
        attrs = dict(f.attrs)
        mesh.remove_face(f)
        if len(kept) >= 3:
            g = mesh.add_face([QVector3D(v.position) for v in kept])
            g.attrs = attrs


def _without_spurs(loop, landed: set) -> list:
    """``loop`` with every spur cut off: a run out to a landed vertex and
    straight back (``x, tip, x``), as often as one is left. A loop that was
    only spurs ends with under three corners: it bounded no area."""
    out = list(loop)
    changed = True
    while changed and len(out) >= 3:
        changed = False
        n = len(out)
        for i in range(n):
            prev, tip, nxt = out[i - 1], out[i], out[(i + 1) % n]
            if tip is prev:                  # a corner listed twice
                del out[i]
                changed = True
                break
            if prev is nxt and _key(tip.position) in landed:
                for j in sorted((i, (i + 1) % n), reverse=True):
                    del out[j]
                changed = True
                break
    return out


def _carried_faces(mesh, moving: set) -> list:
    """The textured faces a move or turn carries WHOLE — every vertex of
    every loop among ``moving`` (vertex ids). Their texture map rides along
    (:func:`core.group._remap_uvws`); a face the move only stretches keeps
    the map it had."""
    out = []
    for f in mesh.faces:
        if not (f.attrs and f.attrs.get("texture")):
            continue
        loops = [f.loop] + list(getattr(f, "hole_loops", []) or [])
        if all(id(v) in moving for lp in loops for v in lp):
            out.append(f)
    return out


class MoveVerticesCommand(Command):
    """Translate every shared vertex at a set of positions by ``delta``, then
    **autofold**: any face the move warped out of its plane is split into
    planar pieces along fold edges (the classic behaviour — a quad with a lifted
    corner becomes two triangles, not a fake bent "face").

    Undo/redo restore identity-preserving snapshots. The old "cheap" inverse
    translation resolved vertices *by position*, so when a moved corner landed
    exactly on another vertex (an endpoint snap does this constantly) the undo
    dragged the innocent coincident vertex along too, warping the drawing. The
    before-snapshot was already being captured every time — restoring it is the
    exact inverse for every case (plain move, fold, landed-on-vertex).

    A move that lands on other vertices joins them — and is **refused**
    (:class:`CommandRejected`, scene untouched) when the join leaves a
    defect that was not there before around the landing: a face doubled
    over another or overlapping one in its plane, pinched, crossed or
    flattened to nothing. Only a landing
    pays for the check, and only over the faces it touches."""

    def __init__(self, positions: Iterable[QVector3D], delta: QVector3D,
                 carry_textures: bool = False) -> None:
        self.src = [QVector3D(p) for p in positions]
        self.delta = QVector3D(delta)
        #: The Move tool's moves: a textured face moved whole takes its
        #: image along instead of being re-projected where it lands (#1034).
        self.carry_textures = carry_textures
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None
        #: Whether the move joined moved vertices into ones it landed on.
        self.welded = False

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self._after is not None:  # redo
            scene.mesh.restore_state(self._after)
            scene.version += 1
            return
        mesh = scene.mesh
        # History already captured the same pre-move state for rollback.
        self._before = (mesh.capture_state() if _rollback_snapshot is None
                        else _rollback_snapshot)
        keys = {_key(p) for p in self.src}
        landing = {_key(p + self.delta) for p in self.src}
        moving = []
        nearby = []
        occupied = set()
        for v in mesh.vertices:
            key = _key(v.position)
            if key in keys:
                moving.append(v)
                nearby.append(v)
            elif key in landing:
                occupied.add(key)
                nearby.append(v)
        # Keep mesh order for the before-check when a destination is occupied.
        before = defects_near(nearby) if occupied else None
        moving_ids = {id(v) for v in moving}
        carried = _carried_faces(mesh, moving_ids) if self.carry_textures else []
        _translate_vertices(scene, moving, self.delta)
        if carried:
            from PySide6.QtGui import QMatrix4x4
            from core.group import _remap_uvws
            t = QMatrix4x4()
            t.translate(self.delta)
            _remap_uvws(mesh, t, carried)
        moved_keys = {_key(v.position) for v in moving}
        if moved_keys <= landing:
            joined = not occupied.isdisjoint(moved_keys)
        else:
            # A source point can match a vertex's rounded key but land in a
            # different cell after translation. Check those actual keys.
            joined = any(_key(v.position) in moved_keys for v in mesh.vertices
                         if id(v) not in moving_ids)
        if joined:
            _weld_landed(mesh, moved_keys)
        self.welded = joined
        fold_nonplanar_faces(mesh, moved=landing)
        if self.welded and before is not None:
            after = defects_near([v for v in scene.mesh.vertices
                                  if _key(v.position) in landing])
            worse = new_defects(before, after)
            if worse:
                from core.i18n import tr
                scene.mesh.restore_state(self._before)
                scene.version += 1
                self.welded = False
                raise CommandRejected(tr(
                    "Not joined: it would leave {defect}. The move was "
                    "undone.", defect=defect_names()[worse[0]]))
        self._after = scene.mesh.capture_state()

    def undo(self, scene) -> None:
        if self._before is not None:
            scene.mesh.restore_state(self._before)
            scene.version += 1


def rotation_matrix(center: QVector3D, axis: QVector3D, degrees: float):
    """Rigid rotation of ``degrees`` around ``axis`` through ``center``."""
    from PySide6.QtGui import QMatrix4x4
    m = QMatrix4x4()
    m.translate(center)
    m.rotate(degrees, axis.normalized())
    m.translate(-center)
    return m


def rotate_points(scene, keys: set, matrix) -> None:
    """Rotate every shared vertex whose position key is in ``keys`` by the
    rigid ``matrix`` (the rotation twin of :func:`translate_points`). Shared
    by :class:`RotateVerticesCommand` and the Rotate tool's live preview."""
    moving = [v for v in scene.mesh.vertices if _key(v.position) in keys]
    for v in moving:
        scene.mesh.move_vertex(v, matrix.map(v.position) - v.position)
    scene.version += 1


def mirror_matrix(centre: QVector3D, axis: QVector3D):
    """Reflection about the plane through ``centre`` with normal ``axis``
    (Householder), as a QMatrix4x4 — the Flip tool."""
    from PySide6.QtGui import QMatrix4x4
    n = QVector3D(axis).normalized()
    r = QMatrix4x4(
        1 - 2 * n.x() * n.x(), -2 * n.x() * n.y(), -2 * n.x() * n.z(), 0,
        -2 * n.y() * n.x(), 1 - 2 * n.y() * n.y(), -2 * n.y() * n.z(), 0,
        -2 * n.z() * n.x(), -2 * n.z() * n.y(), 1 - 2 * n.z() * n.z(), 0,
        0, 0, 0, 1)
    t_in = QMatrix4x4()
    t_in.translate(-centre)
    t_out = QMatrix4x4()
    t_out.translate(centre)
    return t_out * r * t_in


class FlipGroupsCommand(Command):
    """Flip whole groups about an axis plane (the Flip tool). Instances
    compose the reflection into their transform (O(1)); classic groups map
    their vertices and re-reverse every face loop so the mirrored solid
    keeps its faces pointing OUT. A reflection is an involution: undo flips
    again."""

    keeps_paint = True

    def __init__(self, groups, centre: QVector3D, axis: QVector3D) -> None:
        self._groups = list(groups)
        self.centre = QVector3D(centre)
        self.axis = QVector3D(axis)

    def _flip(self, scene) -> None:
        m = mirror_matrix(self.centre, self.axis)
        for g in self._groups:
            if getattr(g, "xform", None) is not None:
                g.xform = m * g.xform
                continue
            for v in list(g.mesh.vertices):
                g.mesh.move_vertex(v, m.map(v.position) - v.position)
            from core.group import carry_axes
            carry_axes(g, m)                  # an involution, like the rest
            for f in g.mesh.faces:
                f.loop.reverse()
                for h in getattr(f, "hole_loops", []) or []:
                    h.reverse()
        _dirty_group_chunks(scene)
        scene.version += 1

    def do(self, scene) -> None:
        self._flip(scene)

    def undo(self, scene) -> None:
        self._flip(scene)


class FlipVerticesCommand(Command):
    """Mirror loose positions about an axis plane and re-reverse the fully
    selected faces' windings (their normals would flip inward otherwise).
    Snapshot undo, the exact mirror of RotateVerticesCommand."""

    def __init__(self, positions: Iterable[QVector3D], centre: QVector3D,
                 axis: QVector3D, faces=()) -> None:
        self.src = [QVector3D(p) for p in positions]
        self.centre = QVector3D(centre)
        self.axis = QVector3D(axis)
        self._faces = list(faces)
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self._after is not None:  # redo
            scene.mesh.restore_state(self._after)
            scene.version += 1
            return
        self._before = (scene.mesh.capture_state()
                        if _rollback_snapshot is None else _rollback_snapshot)
        m = mirror_matrix(self.centre, self.axis)
        rotate_points(scene, {_key(p) for p in self.src}, m)
        for f in self._faces:
            if hasattr(f, "loop"):
                f.loop.reverse()
                for h in getattr(f, "hole_loops", []) or []:
                    h.reverse()
        fold_nonplanar_faces(scene.mesh)
        self._after = scene.mesh.capture_state()

    def undo(self, scene) -> None:
        if self._before is not None:
            scene.mesh.restore_state(self._before)
            scene.version += 1


class RotateVerticesCommand(Command):
    """Rotate every shared vertex at a set of positions around ``axis``
    through ``center`` by ``degrees``, then **autofold** (a partial rotation
    can warp attached faces out of plane, same as Move). Undo/redo restore
    identity-preserving snapshots — the exact mirror of
    :class:`MoveVerticesCommand`."""

    def __init__(self, positions: Iterable[QVector3D], center: QVector3D,
                 axis: QVector3D, degrees: float,
                 carry_textures: bool = False) -> None:
        self.src = [QVector3D(p) for p in positions]
        self.center = QVector3D(center)
        self.axis = QVector3D(axis)
        self.degrees = degrees
        #: As in MoveVerticesCommand: a face turned whole turns its image.
        self.carry_textures = carry_textures
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self._after is not None:  # redo
            scene.mesh.restore_state(self._after)
            scene.version += 1
            return
        self._before = (scene.mesh.capture_state()
                        if _rollback_snapshot is None else _rollback_snapshot)
        m = rotation_matrix(self.center, self.axis, self.degrees)
        keys = {_key(p) for p in self.src}
        carried = (_carried_faces(
            scene.mesh, {id(v) for v in scene.mesh.vertices
                         if _key(v.position) in keys})
            if self.carry_textures else [])
        rotate_points(scene, keys, m)
        if carried:
            from core.group import _remap_uvws
            _remap_uvws(scene.mesh, m, carried)
        fold_nonplanar_faces(scene.mesh)
        self._after = scene.mesh.capture_state()

    def undo(self, scene) -> None:
        if self._before is not None:
            scene.mesh.restore_state(self._before)
            scene.version += 1


class RotateGroupCommand(Command):
    """Rotate a whole group's isolated mesh (rigid — nothing folds). Snapshot
    undo/redo on the group's own mesh."""

    keeps_paint = True

    def __init__(self, group, center: QVector3D, axis: QVector3D,
                 degrees: float) -> None:
        self.group = group
        self.center = QVector3D(center)
        self.axis = QVector3D(axis)
        self.degrees = degrees
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def do(self, scene) -> None:
        if getattr(self.group, "xform", None) is not None:
            m = rotation_matrix(self.center, self.axis, self.degrees)
            self.group.xform = m * self.group.xform
            scene.version += 1
            return
        gmesh = self.group.mesh
        if self._after is not None:  # redo
            gmesh.restore_state(self._after)
            self.group.axes = self._axes_after
            scene.version += 1
            return
        self._before = gmesh.capture_state()
        self._axes_before = self.group.axes
        m = rotation_matrix(self.center, self.axis, self.degrees)
        for v in list(gmesh.vertices):
            gmesh.move_vertex(v, m.map(v.position) - v.position)
        from core.group import _remap_uvws, carry_axes
        _remap_uvws(gmesh, m)                 # the texture turns with it
        carry_axes(self.group, m)             # and so do its axes (#44)
        self._axes_after = self.group.axes
        self._after = gmesh.capture_state()
        scene.version += 1

    def undo(self, scene) -> None:
        if getattr(self.group, "xform", None) is not None:
            m = rotation_matrix(self.center, self.axis, -self.degrees)
            self.group.xform = m * self.group.xform
            scene.version += 1
            return
        if self._before is not None:
            self.group.mesh.restore_state(self._before)
            self.group.axes = self._axes_before
            scene.version += 1


def scale_matrix(center: QVector3D, factor, axes=None):
    """Scale about ``center``: a float scales uniformly, a 3-tuple scales each
    axis by its own factor (the edge/face grips). A negative factor
    mirrors through the centre along that axis (allowed — dragging
    a grip past its anchor, or typing -1).

    ``axes`` = ``(red, green, blue)`` unit vectors: the three factors act
    along THOSE instead of the world's — the grip box of a turned group, on
    its own axes (issue #44). ``None`` is the world, exactly as before."""
    from PySide6.QtGui import QMatrix4x4
    if axes is not None and isinstance(factor, (tuple, list)):
        from core.axes import frame_matrix
        rot = frame_matrix(QVector3D(0.0, 0.0, 0.0), *axes)
        inv = rot.transposed()
        s = QMatrix4x4()
        s.scale(float(factor[0]), float(factor[1]), float(factor[2]))
        m = QMatrix4x4()
        m.translate(center)
        m = m * rot * s * inv
        back = QMatrix4x4()
        back.translate(-center)
        return m * back
    m = QMatrix4x4()
    m.translate(center)
    if isinstance(factor, (tuple, list)):
        m.scale(float(factor[0]), float(factor[1]), float(factor[2]))
    else:
        m.scale(float(factor))
    m.translate(-center)
    return m


def invert_scale_factor(factor):
    """The factor that undoes ``factor`` — per-axis for tuples. Zero factors
    (already rejected upstream) invert to 1.0 instead of dividing by zero."""
    def inv(f):
        return 1.0 / f if abs(f) > 1e-12 else 1.0
    if isinstance(factor, (tuple, list)):
        return tuple(inv(float(f)) for f in factor)
    return inv(float(factor))


def _flattens(factor) -> bool:
    """A typed Scale 0 on some axis (#688)."""
    fs = factor if isinstance(factor, (tuple, list)) else (factor,)
    return any(float(f) == 0.0 for f in fs)


def _clean_flattened(mesh, landed: set) -> None:
    """What a Scale 0 leaves on one plane, made clean (#688): vertices that
    landed on each other merge (zero-length edges go, faces left under three
    corners go), then the faces with no area — walls squashed to a line —
    and the doubles of a face that landed on another (a box's top on its
    bottom) are removed — only among the faces touching a flattened
    vertex (``landed``: their position keys). Runs under the command's
    snapshot."""
    mesh.weld_coincident()
    seen: set = set()
    for f in list(mesh.faces):
        if not any(_key(v.position) in landed for v in f.loop):
            continue
        ring = frozenset(id(v) for v in f.loop)
        if f.area() < 1e-10 or ring in seen:
            mesh.remove_face(f)
            continue
        seen.add(ring)


class ScaleVerticesCommand(Command):
    """Uniformly scale every shared vertex at a set of positions about
    ``center`` by ``factor``, then autofold (scaling a subset of connected
    geometry can warp attached faces). Snapshot undo/redo — the mirror of
    Move/RotateVerticesCommand."""

    def __init__(self, positions: Iterable[QVector3D], center: QVector3D,
                 factor: float, axes=None) -> None:
        self.src = [QVector3D(p) for p in positions]
        self.center = QVector3D(center)
        self.factor = factor
        self.axes = axes
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self._after is not None:  # redo
            scene.mesh.restore_state(self._after)
            scene.version += 1
            return
        self._before = (scene.mesh.capture_state()
                        if _rollback_snapshot is None else _rollback_snapshot)
        m = scale_matrix(self.center, self.factor, self.axes)
        rotate_points(scene, {_key(p) for p in self.src}, m)  # generic mapper
        if _flattens(self.factor):
            _clean_flattened(scene.mesh,
                             {_key(m.map(p)) for p in self.src})
        fold_nonplanar_faces(scene.mesh)
        self._after = scene.mesh.capture_state()

    def undo(self, scene) -> None:
        if self._before is not None:
            scene.mesh.restore_state(self._before)
            scene.version += 1


class ScaleGroupCommand(Command):
    """Uniformly scale a whole group's isolated mesh about ``center``.
    Snapshot undo/redo on the group's own mesh."""

    keeps_paint = True

    def __init__(self, group, center: QVector3D, factor: float,
                 axes=None) -> None:
        self.group = group
        self.center = QVector3D(center)
        self.factor = factor
        self.axes = axes
        self._before: Optional[dict] = None
        self._after: Optional[dict] = None

    def do(self, scene) -> None:
        if getattr(self.group, "xform", None) is not None:
            self.group.xform = scale_matrix(
                self.center, self.factor, self.axes) * self.group.xform
            scene.version += 1
            return
        gmesh = self.group.mesh
        if self._after is not None:  # redo
            gmesh.restore_state(self._after)
            self.group.axes = self._axes_after
            scene.version += 1
            return
        self._before = gmesh.capture_state()
        self._axes_before = self.group.axes
        m = scale_matrix(self.center, self.factor, self.axes)
        for v in list(gmesh.vertices):
            gmesh.move_vertex(v, m.map(v.position) - v.position)
        from core.group import _remap_uvws, carry_axes
        _remap_uvws(gmesh, m)                 # the texture scales with it
        carry_axes(self.group, m)             # the origin moves with it (#44)
        self._axes_after = self.group.axes
        self._after = gmesh.capture_state()
        scene.version += 1

    def undo(self, scene) -> None:
        if getattr(self.group, "xform", None) is not None:
            self.group.xform = scale_matrix(
                self.center, invert_scale_factor(self.factor),
                self.axes) * self.group.xform
            scene.version += 1
            return
        if self._before is not None:
            self.group.mesh.restore_state(self._before)
            self.group.axes = self._axes_before
            scene.version += 1


class PruneOrphanEdgesCommand(Command):
    """Remove edges incident to ``vertices`` that, once the rest of a compound
    has run, border no face — the dangling lines left where push/pull carved
    geometry away. Computed at ``do`` time so it reflects the real post-carve
    scene; ``undo`` re-links the swept edges."""

    def __init__(self, vertices: Iterable[QVector3D]) -> None:
        self.vertices = [QVector3D(v) for v in vertices]
        self.removed: list[Edge] = []

    def do(self, scene) -> None:
        self.removed = orphaned_edges_at(scene.edges, scene.faces, self.vertices)
        for edge in self.removed:
            scene.mesh.remove_edge(edge)
            scene.selection.discard(edge)
        if self.removed:
            scene.version += 1

    def undo(self, scene) -> None:
        for edge in self.removed:
            scene.mesh.relink_edge(edge)
        if self.removed:
            scene.version += 1
        self.removed = []


class CoplanarMergeCommand(Command):
    """Dissolve coplanar seams left by push/pull.

    After a wall is pushed flush against an adjacent one, the shared edge borders
    two faces in the same plane and carries no silhouette — a phantom line. This
    command sweeps the edges incident to the operation's vertices and merges any
    such redundant pair into one face (the "L"), so the result reads as a clean
    solid. Seeded with the operation's vertices (not the whole model) so a
    *deliberately* drawn coplanar edge elsewhere is left alone.

    Each merge is recorded as ``(face_a, face_b, edge, merged_face)`` so undo
    restores the exact objects other commands may reference.
    """

    def __init__(self, seed_positions: Iterable[QVector3D]) -> None:
        self.seed = [QVector3D(p) for p in seed_positions]
        self.merges: list[tuple[Face, Face, Edge, Face]] = []

    def do(self, scene) -> None:
        mesh = scene.mesh
        seedkeys = {_key(p) for p in self.seed}
        progress = True
        while progress:
            progress = False
            for edge in list(mesh.edges):
                if len(edge.faces) != 2:
                    continue
                if (_key(edge.v0.position) not in seedkeys
                        and _key(edge.v1.position) not in seedkeys):
                    continue
                face_a, face_b = edge.faces[0], edge.faces[1]
                merged = mesh.dissolve_edge(edge)
                if merged is None:
                    continue
                self.merges.append((face_a, face_b, edge, merged))
                progress = True
                break  # mesh mutated — restart the scan
        if self.merges:
            scene.version += 1

    def undo(self, scene) -> None:
        mesh = scene.mesh
        for face_a, face_b, edge, merged in reversed(self.merges):
            mesh.remove_face(merged)
            mesh.relink_edge(edge)
            mesh.relink_face(face_a)
            mesh.relink_face(face_b)
        if self.merges:
            scene.version += 1
        self.merges = []


class StitchSolidCommand(Command):
    """Make a solid watertight again after push/pull.

    Repeated pushes leave three kinds of connectivity debris: edges that run past
    a vertex belonging to a neighbour (a *T-junction* — the two sides share a
    line but no edge, so the seam reads as a naked crack), redundant valence-2
    collinear vertices left by mismatched subdivision, and coplanar faces that
    should be one. This runs in three phases:

    1. **Resolve T-junctions** (seeded): split every edge that reaches the
       operation's own bounds at any vertex on its interior, so mismatched
       subdivisions share edges → no naked cracks.
    2. **Collapse collinear vertices** (global): drop spurious valence-2 points.
    3. **Coplanar-merge** (seeded): fuse coplanar faces around the operation
       into one — seeded so a deliberately drawn coplanar line elsewhere stays.

    Phases 1–2 only repair connectivity (no shape change). The splits,
    collapses and merges interact too tightly for a clean per-op inverse, so
    undo restores an identity-preserving snapshot taken before the pass —
    robust, and it keeps the surrounding delta commands' object references
    valid (this command runs last in the push/pull compound).
    """

    def __init__(self, seed_positions: Iterable[QVector3D]) -> None:
        self.seed = [QVector3D(p) for p in seed_positions]
        self.snapshot: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        self.snapshot = (scene.mesh.capture_state()
                         if _rollback_snapshot is None else _rollback_snapshot)
        run_stitch(scene.mesh, {_key(p) for p in self.seed})
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


def collapse_collinear(mesh) -> None:
    """Collapse every redundant valence-2 collinear vertex, always the first
    collapsible one in ``mesh.vertices`` order — as the loop that restarted
    its scan from vertex zero after each collapse did, without the restart.

    That loop was O(collapses × V): inside a 9 674-face group a push's
    stitch asked ~400 000 times (night of 19-11). A collapse of ``v`` can
    make only its two neighbours collapsible (their edges change; every
    other vertex keeps its edges, and loops only get shorter, which never
    makes a vertex collapsible), and only a vertex with two edges is
    collapsible at all: the vertices asked are those with two edges at the
    start and the neighbours of each collapse, lowest index first — not
    every vertex of the mesh (~26 000 calls a push inside a 10 000-face
    group, 28-11; :func:`collapse_collinear_py` is that scan)."""
    import heapq
    verts = list(mesh.vertices)
    # Ascending, so already a heap.
    ask = [i for i, v in enumerate(verts) if len(v.edges) == 2]
    waiting = set(ask)
    order = None
    while ask:
        i = heapq.heappop(ask)
        waiting.discard(i)
        v = verts[i]
        if not mesh.collapsible_vertex(v):
            continue
        rec = mesh.collapse_vertex(v)
        if order is None:
            order = {id(w): k for k, w in enumerate(verts)}
        for n in (rec["n1"], rec["n2"]):
            j = order.get(id(n))
            if j is not None and j not in waiting:
                waiting.add(j)
                heapq.heappush(ask, j)


def collapse_collinear_py(mesh) -> None:
    """The scan of every vertex :func:`collapse_collinear` replaces: the
    same collapses in the same order (tests/test_mesh_mirror.py)."""
    import heapq
    verts = list(mesh.vertices)
    order = {id(v): i for i, v in enumerate(verts)}
    pending: list = []
    i = 0
    while True:
        v = None
        while pending:
            w = verts[heapq.heappop(pending)]
            if mesh.collapsible_vertex(w):
                v = w
                break
        if v is None:
            while i < len(verts):
                w = verts[i]
                i += 1
                if mesh.collapsible_vertex(w):
                    v = w
                    break
        if v is None:
            return
        rec = mesh.collapse_vertex(v)
        for n in (rec["n1"], rec["n2"]):
            j = order.get(id(n))
            if j is not None and j < i:
                heapq.heappush(pending, j)


def run_stitch(mesh, seedkeys: set, new_faces: Optional[set] = None,
               coplanar_merge: bool = True, dedupe: bool = True) -> None:
    """Three-phase watertight cleanup (no undo bookkeeping — the caller snapshots).
    See :class:`StitchSolidCommand` for the rationale of each phase.

    ``seedkeys`` are the operation's own positions (``core.topology._key``
    tuples). They bound phase 1 — only an edge reaching that box can be split,
    which is every T-junction the op can have created and none of the ones it
    found lying around — and seed phase 3.

    ``new_faces`` (when given) are the faces this operation created; phase 3 only
    fuses a coplanar component that contains one of them, so a seam a push just
    made is merged while a pre-existing coplanar split (a user's diagonal) is
    left intact. ``None`` means merge any seeded component (manual stitch).

    ``coplanar_merge=False`` runs only phases 0–2 (connectivity repair). Solid
    push/pull uses this: its seams are dissolved by the deterministic per-plane
    rebuild (:mod:`core.cap_rebuild`) instead of the winding-tolerant merge,
    which only remains for raw/open geometry where outwardness is undefined.

    ``dedupe=False`` skips the identical-cycle face dedupe of phase 0. The
    solid path's *first* stitch needs that: a flush-collapse sweep quad lands
    identical to the face it must annihilate *with*, and the per-plane rebuild
    is what decides whether the pair means "keep one" (a shared wall built
    twice — material on both sides) or "drop both" (an emptied region) — by
    parity, where the pair's two crossings cancel. Deduping it early restores
    the material reading and the collapse never classifies."""
    # Phase 0 — weld coincident vertices (a translated cap landing flush on the
    # ring it came from); merges duplicate edges, drops degenerated faces. Then
    # drop faces stacked on an identical cycle (a shared wall built twice).
    mesh.weld_coincident()
    if dedupe:
        mesh.dedupe_faces()
    # Phase 1 — resolve T-junctions (global). Batch form: the per-edge
    # ``interior_vertex_on`` walked EVERY vertex in Python and the loop
    # restarted from edge zero after each split — O(splits × E × V). An
    # imported brick barbecue (3k faces, T-junctions everywhere) hung the
    # push preview for minutes per drag frame (SIGUSR1 autopsy: two stacks
    # pinned at interior_vertex_on).
    #
    # Now the sweep is ONE vectorised pass, and it is **scoped to the
    # operation**: only edges whose box meets the seed's box can be split.
    #
    # That scope is a correctness fix as much as a speed one. Sweeping every
    # edge made a push *silently re-topologise geometry it never touched* —
    # on an imported barbecue, pushing one brick split ten edges, eight of
    # them a metre away on an unrelated plane, and since a drag preview
    # reverts each frame it redid that same distant repair on every mouse
    # move. A stitch repairs what its operation disturbed; a T-junction the
    # op did not create is not its business.
    #
    # The scope is exact for what the op *can* create: a split needs the
    # splitting vertex to lie on the edge, and either the vertex is the op's
    # (so it is in the seed box, and the edge's box must reach it) or the
    # edge is the op's (so its box is inside the seed box). Either way the
    # edge's box meets the seed box.
    from core.topology import sweep_tjunctions
    sweep_tjunctions(mesh, seedkeys)
    # Phase 2 — collapse redundant valence-2 collinear vertices (global).
    collapse_collinear(mesh)
    if not coplanar_merge:
        return
    # Phase 3 — coplanar-merge, seeded to the operation. Fuses the whole coplanar
    # component (every shared edge, any number of faces) at once, but only when it
    # includes a face this operation created (so user diagonals survive).
    # One scan merges every component it meets and carries on, instead of
    # restarting from the first face after each merge — that restart
    # re-walked every component already found, quadratic on a big
    # triangulated import (a 2 000-face stair slab took three minutes).
    # Faces swallowed by a merge are skipped; scans repeat until one merges
    # nothing, so a region that only becomes connected after a merge still
    # fuses.
    failed: set = set()        # components already found not to merge
    while True:
        merged = False
        ncache: dict = {}
        scache: dict = {}
        done: set = set()
        alive = set(mesh.faces)
        for f0 in list(mesh.faces):
            if f0 in done or f0 not in alive:
                continue
            comp = _coplanar_component(mesh, f0, seedkeys, ncache, scache,
                                       own=new_faces)
            done.add(f0)
            if len(comp) < 2:
                continue
            if new_faces is not None and not (comp & new_faces):
                done |= comp             # none of it is ours: leave it all
                continue
            key = frozenset(comp)
            if key in failed:
                continue                 # found again from another face
            region = mesh.dissolve_coplanar_region(comp)
            if region is None:
                failed.add(key)
            if region is not None:
                alive -= comp
                alive.add(region)
                done.add(region)
                for f in comp:
                    ncache.pop(f, None)
                    scache.pop(f, None)
                if new_faces is not None:
                    new_faces -= comp
                    new_faces.add(region)
                merged = True
        if not merged:
            break


def _coplanar_component(mesh, f0, seedkeys: set,
                        ncache: Optional[dict] = None,
                        scache: Optional[dict] = None,
                        own: Optional[set] = None) -> set:
    """Maximal set of coplanar, edge-connected faces that touch the operation's
    seed. Whether the component is actually merged is gated separately on it
    containing a face the operation created (see ``run_stitch``).

    An edge that also carries a *non-coplanar* face is a **crease** — a wall
    standing under the seam — and the component never crosses it: two roof
    slabs over a dividing wall stay two faces with a visible ridge,
    as expected, instead of fusing into one slab floating over the wall.

    ``ncache``/``scache`` memoise per-face normalized normals and seed tests
    within one (mutation-free) scan — Newell normals recomputed per comparison
    dominated the push drag preview."""
    if ncache is None:
        ncache = {}
    if scache is None:
        scache = {}

    def nrm(f):
        v = ncache.get(f)
        if v is None:
            v = f.normal().normalized()
            ncache[f] = v
        return v

    key = scache.get("__keymemo__")
    if key is None:
        from core.topology import KeyMemo
        key = scache["__keymemo__"] = KeyMemo()

    def seeded(f):
        v = scache.get(f)
        if v is None:
            v = any(key(p) in seedkeys for p in f.vertices)
            scache[f] = v
        return v

    if not seeded(f0):
        return set()
    n0 = nrm(f0)
    comp = {f0}
    stack = [f0]
    while stack:
        f = stack.pop()
        for loop in (f.loop, *f.hole_loops):
            for a, b in zip(loop, loop[1:] + loop[:1]):
                e = mesh.find_edge(a, b)
                if e is None:
                    continue
                if any(abs(QVector3D.dotProduct(n0, nrm(h))) < 0.999
                       for h in e.faces):
                    continue  # crease: a perpendicular face holds this edge
                for g in e.faces:
                    if g in comp or not seeded(g):
                        continue
                    # Coplanar regardless of winding sign — a push/pull can leave
                    # a fragment wound the opposite way (a prism floor cap +Z vs a
                    # bump strip -Z); same surface, so it belongs to the region.
                    if (abs(QVector3D.dotProduct(n0, nrm(g))) > 0.999
                            and _share_a_plane(f0, n0, g, nrm(g),
                                               exact=bool(own) and f0 in own
                                               and g in own)):
                        comp.add(g)
                        stack.append(g)
    return comp


def _share_a_plane(f, nf, g, ng, exact: bool = False) -> bool:
    """Whether two nearly parallel faces lie on one plane: every corner of
    the smaller within the weld tolerance of the larger's plane (a sliver's
    own normal is too noisy to judge by). The angle alone let 2.5° through,
    and the sides of a finely segmented outline — a contour from a DWG —
    merged by the dozen into flat facets (#1942). ``exact``: both were just
    swept by one push from corners that are exactly where they were drawn, so
    only rounding is forgiven and a millimetre-sized curve keeps its sides."""
    def size(face):
        ps = face.vertices
        return max((p - ps[0]).lengthSquared() for p in ps)

    if size(g) > size(f):
        f, nf, g = g, ng, f
    o = f.vertices[0]
    far = max(abs(o.x()), abs(o.y()), abs(o.z()))
    # Single-precision noise grows with the distance from the origin.
    tol = (2e-6 + 5e-7 * far) if exact else (1e-4 + 1e-6 * far)
    return all(abs(QVector3D.dotProduct(p - o, nf)) <= tol
               for p in g.vertices)


class SnapshotMutation(Command):
    """Wrap an arbitrary mesh mutation with snapshot undo. The push/pull live
    preview applies the *same* mutation each drag frame (then reverts via its own
    snapshot), so the forming solid renders exactly as it will commit — clean,
    already stitched — instead of flashing the pre-stitch seams.

    Redo restores the captured *result* rather than re-running the mutation: the
    closure usually closes over tool state (``base_face`` etc.) that is reset
    right after commit, so re-running it on redo would crash — and re-running the
    deterministic plane rebuild on stale state would be wasteful besides.

    ``mesh`` (when given) is the mesh to snapshot instead of the scene's loose
    one — a push/pull aimed at a Group edits that group's isolated mesh."""

    def __init__(self, mutate, mesh: Optional[Mesh] = None) -> None:
        self.mutate = mutate
        self._mesh = mesh
        self.before: Optional[dict] = None
        self.after: Optional[dict] = None

    @classmethod
    def from_states(cls, before: dict, after: dict,
                    mesh: Optional[Mesh] = None) -> "SnapshotMutation":
        """A mutation already applied to the model, given its two snapshots:
        ``do`` takes the redo branch (restores ``after``) and nothing is
        re-run. Push/Pull commits its staged preview this way — the model
        already shows the result."""
        cmd = cls(None, mesh=mesh)
        cmd.before, cmd.after = before, after
        return cmd

    def _target(self, scene) -> Mesh:
        return self._mesh if self._mesh is not None else scene.mesh

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        mesh = self._target(scene)
        if self.after is None:
            # History's rollback copy is of the scene's mesh: a mutation
            # aimed at another one (a closed group's) takes its own.
            self.before = (_rollback_snapshot
                           if _rollback_snapshot is not None
                           and mesh is scene.mesh else mesh.capture_state())
            self.mutate(scene)
            self.after = mesh.capture_state()
        else:
            mesh.restore_state(self.after)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.before is not None:
            self._target(scene).restore_state(self.before)
            scene.version += 1


class SimplifyMeshCommand(Command):
    """Merge near-coplanar faces of the active mesh with snapshot undo."""

    def __init__(self, max_angle_degrees: float = 0.0) -> None:
        self.max_angle_degrees = float(max_angle_degrees)
        self.before: Optional[dict] = None
        self.after: Optional[dict] = None
        self.before_selection: set = set()
        self.faces_removed = 0

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self.after is None:
            from formats.fuse import simplify_mesh
            self.before = (scene.mesh.capture_state()
                           if _rollback_snapshot is None
                           else _rollback_snapshot)
            self.before_selection = set(scene.selection)
            self.faces_removed = simplify_mesh(
                scene.mesh, self.max_angle_degrees)
            self.after = scene.mesh.capture_state()
        else:
            scene.mesh.restore_state(self.after)
        scene.selection.clear()
        scene.version += 1

    def undo(self, scene) -> None:
        if self.before is not None:
            scene.mesh.restore_state(self.before)
            scene.selection = set(self.before_selection)
            scene.version += 1


# ---- What a script changed INSIDE sheets, scenes and layers ----------------
# SnapshotImport tracks which sheets, scenes and layers exist; these helpers
# track their content. A snapshot keeps every record (a sheet, a frame, a
# text, a title block…) and every list BY IDENTITY together with its values,
# and putting it back writes the values into those same objects. The
# composer holds frames (its selection, render caches, the items panel) and
# a sheet's item lists; after an undo they are still the ones on the sheet.

_PLAIN = (str, int, float, bool, type(None))


class _Obj:
    """A record in a content snapshot: the object itself and its values."""
    __slots__ = ("obj", "state")

    def __init__(self, obj, state: dict) -> None:
        self.obj, self.state = obj, state

    def __eq__(self, other) -> bool:
        return (isinstance(other, _Obj) and other.obj is self.obj
                and other.state == self.state)

    __hash__ = None


class _Seq:
    """A list in a content snapshot: the list object itself and its items."""
    __slots__ = ("seq", "items")

    def __init__(self, seq: list, items: list) -> None:
        self.seq, self.items = seq, items

    def __eq__(self, other) -> bool:
        return (isinstance(other, _Seq) and other.seq is self.seq
                and other.items == self.items)

    __hash__ = None


#: A dataclass's field names, by class (``dataclasses.fields`` per call
#: was most of the snapshot's time).
_FIELD_NAMES: dict = {}


def _record_fields(cls):
    """The field names of a dataclass ``cls``, or ``None`` for any other
    class."""
    try:
        return _FIELD_NAMES[cls]
    except KeyError:
        dc = cls.__dict__.get("__dataclass_fields__") or getattr(
            cls, "__dataclass_fields__", None)
        names = (tuple(n for n, f in dc.items()
                       if f._field_type is dataclasses._FIELD)
                 if dc is not None else None)
        _FIELD_NAMES[cls] = names
        return names


def _is_record(v) -> bool:
    return not isinstance(v, type) and _record_fields(type(v)) is not None


def _own_fields(obj):
    """The values that make up ``obj``: a dataclass's fields, else its
    public attributes (caches start with ``_`` and stay out)."""
    names = _record_fields(type(obj))
    if names is not None:
        return names
    return [k for k in vars(obj) if not k.startswith("_")]


def _snap_obj(obj) -> dict:
    return {k: _snap_val(getattr(obj, k)) for k in _own_fields(obj)}


_PLAIN_TYPES = frozenset(_PLAIN)


def _snap_val(v):
    t = type(v)
    if t in _PLAIN_TYPES:
        return v
    if t is not type and _record_fields(t) is not None:
        return _Obj(v, _snap_obj(v))
    if isinstance(v, list):
        return _Seq(v, [_snap_val(x) for x in v])
    if isinstance(v, tuple):
        return tuple(_snap_val(x) for x in v)
    if isinstance(v, dict):
        return {k: _snap_val(x) for k, x in v.items()}
    return copy.deepcopy(v)


def _same_obj(obj, state: dict) -> bool:
    """Whether ``obj`` still holds the values of ``state`` — walked in
    place, without building a second snapshot."""
    # Plain loops, the plain values inline: this walks every value of
    # every sheet after each script, and generators doubled its time.
    names = _own_fields(obj)
    if len(names) != len(state):
        return False
    plain = _PLAIN_TYPES
    for k in names:
        if k not in state:
            return False
        v, sv = getattr(obj, k), state[k]
        t = type(sv)
        if t in plain:
            if type(v) is not t or v != sv:
                return False
        elif not _same(v, sv):
            return False
    return True


def _same_seq(v, items) -> bool:
    if len(v) != len(items):
        return False
    plain = _PLAIN_TYPES
    for a, b in zip(v, items):
        t = type(b)
        if t in plain:
            if type(a) is not t or a != b:
                return False
        elif not _same(a, b):
            return False
    return True


def _same(v, sv) -> bool:
    t = type(sv)
    if t in _PLAIN_TYPES:
        return type(v) is t and v == sv
    if t is _Obj:
        return v is sv.obj and _same_obj(v, sv.state)
    if t is _Seq:
        return v is sv.seq and _same_seq(v, sv.items)
    if t is tuple:
        return type(v) is tuple and _same_seq(v, sv)
    if isinstance(sv, dict):
        return (type(v) is dict and v.keys() == sv.keys()
                and all(_same(v[k], sv[k]) for k in sv))
    if type(v) is not type(sv):
        return False
    try:
        return bool(v == sv)
    except Exception:              # e.g. an array: no single truth value
        return False


def _put_obj(obj, state: dict) -> None:
    """Write ``state`` back into ``obj`` (and into the records and lists it
    holds), keeping every object's identity."""
    if not _is_record(obj):
        for k in _own_fields(obj):
            if k not in state:     # an attribute the script added
                delattr(obj, k)
    for k, sv in state.items():
        setattr(obj, k, _build(sv))


def _build(sv):
    if isinstance(sv, _Obj):
        _put_obj(sv.obj, sv.state)
        return sv.obj
    if isinstance(sv, _Seq):
        sv.seq[:] = [_build(x) for x in sv.items]
        return sv.seq
    if isinstance(sv, tuple):
        return tuple(_build(x) for x in sv)
    if isinstance(sv, dict):
        return {k: _build(x) for k, x in sv.items()}
    if isinstance(sv, _PLAIN):
        return sv
    return copy.deepcopy(sv)       # the snapshot stays good for the next redo


#: Called as ``listener(scene, sheets)`` after a script's step changed the
#: content of these sheets, or put it back (undo, redo, rollback). The
#: composer listens: see ``ComposerWindow._on_sheets_edited_outside``.
#: Held weakly (bound methods as ``weakref.WeakMethod``).
SHEET_CONTENT_LISTENERS: list = []


def _notify_sheets(scene, sheets: list) -> None:
    if not sheets:
        return
    for ref in list(SHEET_CONTENT_LISTENERS):
        fn = ref()
        if fn is None:
            SHEET_CONTENT_LISTENERS.remove(ref)
            continue
        fn(scene, sheets)


# ---- What a script changed INSIDE groups ------------------------------------

#: Every field of a group but the two the viewport sets while drawing.
_GROUP_FIELDS = tuple(n for n in Group.__slots__
                      if n not in ("owner", "context"))


def _keep_field(v):
    """``v`` as a group's snapshot keeps it. The mesh, the children and the
    images are kept by identity; a matrix is copied, it can be turned in
    place."""
    if v is None or type(v) in _PLAIN_TYPES or isinstance(v, Mesh):
        return v
    if isinstance(v, QMatrix4x4):
        return QMatrix4x4(v)
    if isinstance(v, list):
        return _Seq(v, list(v))
    return _snap_val(v)


def _put_group_field(group, name: str, old, new) -> None:
    """Take ``group.name`` from ``old`` (what the step left there) to
    ``new``."""
    now = getattr(group, name)
    if name == "mesh" and now is not old:
        return                  # opened since: it holds its session's copy
    if name == "xform" and now != old:
        # Opening a container pushes its matrix down into its parts, and an
        # open component has none. The difference is applied on top of what
        # is there, as undoing a Move or a Rotate does.
        if now is None or old is None or new is None:
            return
        inverse, ok = old.inverted()
        if ok:
            group.xform = new * inverse * now
        return
    if isinstance(new, _Seq):
        new.seq[:] = new.items
        new = new.seq
    elif isinstance(new, QMatrix4x4):
        new = QMatrix4x4(new)
    elif not isinstance(new, Mesh):
        new = _build(new)
    setattr(group, name, new)


class _GroupWatch:
    """The groups of the model around one run of a script: what it changed
    in their fields (name, matrix, children…) and in their meshes.

    The fields of every group are read before and after. A mesh is copied
    when the script first touches it (:func:`core.mesh.watch_mesh`), so the
    meshes it never looks at cost nothing."""

    def __init__(self, scene) -> None:
        self.scene = scene
        self._context = self._open_groups()
        self._fields: list = []      # [(group, values)]
        self._states: list = []      # [(mesh, state)] of the touched ones
        self._watched: list = []
        seen, meshes = set(), {}
        stack = list(scene.groups)
        while stack:
            g = stack.pop()
            if id(g) in seen or not isinstance(g, Group):
                continue
            seen.add(id(g))
            self._fields.append((g, self._read(g)))
            meshes[id(g.mesh)] = g.mesh
            stack.extend(g.children or ())
        loose = getattr(scene, "_loose_mesh", None)     # a group is open
        if loose is not None:
            meshes[id(loose)] = loose
        meshes.pop(id(scene.mesh), None)      # the command's own snapshot
        for mesh in meshes.values():
            watch_mesh(mesh, self._touched)
            self._watched.append(mesh)

    def _open_groups(self) -> list:
        return [id(level["group"]) for level in self.scene._edit_stack]

    @staticmethod
    def _read(group) -> list:
        return [_keep_field(getattr(group, n)) for n in _GROUP_FIELDS]

    @staticmethod
    def _capture(mesh) -> tuple:
        # With the paint of its edges, which capture_state leaves out.
        return (mesh.capture_state(),
                {e: dict(e.material) for e in mesh.edges if e.material})

    def _touched(self, mesh) -> None:
        self._states.append((mesh, self._capture(mesh)))

    def stop(self) -> None:
        for mesh in self._watched:
            unwatch_mesh(mesh)
        self._watched = []

    def edits(self) -> tuple[list, list]:
        """``(fields, meshes)`` the run changed: ``[(group, name, before,
        after)]`` and ``[(mesh, before, after)]``. Nothing when it opened or
        closed a group: that rewrites matrices and meshes by itself, and it
        is not a step of the history."""
        if self._open_groups() != self._context:
            return [], []
        fields = [(g, name, old, new)
                  for g, before in self._fields
                  for name, old, new in zip(_GROUP_FIELDS, before,
                                            self._read(g))
                  if old != new]
        meshes = []
        for mesh, before in self._states:
            state, paint = before
            if (mesh.matches_state(state)
                    and paint == {e: e.material for e in mesh.edges
                                  if e.material}):
                continue
            # A repaint goes through no mesh method: say it changed, or the
            # viewport keeps drawing the old one.
            mesh._chunk_dirty = mesh._attrs_dirty = True
            mesh._attrs_serial = getattr(mesh, "_attrs_serial", 0) + 1
            mesh._mut_serial += 1
            meshes.append((mesh, before, self._capture(mesh)))
        return fields, meshes


def _put_group_edits(fields: list, meshes: list, undo: bool) -> None:
    """Put back what :meth:`_GroupWatch.edits` found, or do it again."""
    for mesh, before, after in meshes:
        state, paint = before if undo else after
        mesh.restore_state(state)
        for e in mesh.edges:
            e.material = dict(paint[e]) if e in paint else None
    for group, name, before, after in fields:
        if undo:
            _put_group_field(group, name, after, before)
        else:
            _put_group_field(group, name, before, after)


class SnapshotImport(Command):
    """Wrap a file import that may add loose geometry AND/OR reference groups
    (big DAE/OBJ models land as a Group). SnapshotMutation only snapshots the
    mesh, so a group added by the loader would survive undo — this also
    remembers and reverts the groups the import appended.

    Sheets too: an agent asked for "a new sheet" appends a composition
    through ``run_python``, and untracked it was no step at all — the
    bridge said nothing changed, and its undo took the user's previous
    edit instead (#694).

    And what the mutation removed: an extension that replaces its own
    container group, or a console line that deletes one, lost that group
    for good on undo, which only took the new one away.

    ``history``: given by whoever runs a script (the AI bridge, the Python
    Console), the history it runs on. What the script changes INSIDE the
    groups — their meshes, children, names, matrices — is then part of the
    step too (#1943). Without it only which groups exist is tracked: a file
    import adds groups and edits none."""

    # Scene list -> (what the mutation added, what it removed). The removed
    # entries are (index before the mutation, item), so undo puts each one
    # back where it was.
    _TRACKED = (
        ("groups", "added_groups", "removed_groups"),
        ("layers", "added_layers", "removed_layers"),
        ("saved_views", "added_views", "removed_views"),
        ("dimensions", "added_dims", "removed_dims"),
        ("text_labels", "added_texts", "removed_texts"),
        ("compositions", "added_sheets", "removed_sheets"),
        # Guide points a DXF's survey points arrive as (formats/dxf_in.py).
        ("guides", "added_guides", "removed_guides"),
        # the sheet browser's folders (core.sheet_folders)
        ("sheet_folders", "added_sheet_folders", "removed_sheet_folders"),
        ("layer_folders", "added_layer_folders", "removed_layer_folders"),
        # the sheet sets (core.sheet_sets, #1519)
        ("sheet_sets", "added_sheet_sets", "removed_sheet_sets"),
    )

    def __init__(self, mutate, history=None) -> None:
        self.mutate = mutate
        self._history = history
        #: What the run changed inside groups: see _GroupWatch.edits.
        self.group_edits: tuple[list, list] = ([], [])
        self.before: Optional[dict] = None
        self.after: Optional[dict] = None
        self._folder_parents_before = None
        self._folder_parents_after = None
        for _, added, removed in self._TRACKED:
            setattr(self, added, [])
            setattr(self, removed, [])
        #: ``[(kind, obj, before, after)]``: the sheets, scenes and layers
        #: whose CONTENT the run changed (``kind`` is "sheet", "scene" or
        #: "layer"; ``before``/``after`` are content snapshots).
        self.content_edits: list = []

    #: Scene lists whose members' content is tracked, and what each is.
    _CONTENT = (("compositions", "sheet"), ("saved_views", "scene"),
                ("layers", "layer"),
                # a folder's name and Print flag; a set's name, members
                # and order (#1519)
                ("sheet_folders", "sheet_folder"),
                ("sheet_sets", "sheet_set"))

    @property
    def changed(self) -> bool:
        """Whether the run did anything undo would have to revert."""
        return (self.before != self.after
                or bool(self.content_edits)
                or any(self.group_edits)
                or self._folder_parents_before != self._folder_parents_after
                or any(getattr(self, added) or getattr(self, removed)
                       for _, added, removed in self._TRACKED))

    # ---- content of sheets, scenes and layers --------------------------------
    # Membership alone missed every EDIT: a frame's scale set, a scene
    # renamed, a title block filled in through ``run_python`` reported
    # «changed: False», left no undo step and no dirty flag, and a script
    # that raised after hiding a layer left it hidden.
    #
    # Cost: ONE snapshot before the run (56 sheets with 1039 items, 157
    # scenes and 37 layers: ~4 ms). After it, each object is compared in
    # place, and only the ones that changed are snapshotted again.
    @classmethod
    def _content_before(cls, scene) -> list:
        return [(kind, obj, _snap_obj(obj))
                for name, kind in cls._CONTENT
                for obj in (getattr(scene, name, None) or ())
                if hasattr(obj, "__dict__")]

    @staticmethod
    def _content_edits(before: list) -> list:
        return [(kind, obj, old, _snap_obj(obj))
                for kind, obj, old in before if not _same_obj(obj, old)]

    def _put_content(self, scene, which: int) -> None:
        """Put back the ``before`` (2) or ``after`` (3) content of every
        object the run edited, and tell the composer which sheets moved."""
        for edit in self.content_edits:
            _put_obj(edit[1], edit[which])
        _notify_sheets(scene, [obj for kind, obj, *_ in self.content_edits
                               if kind == "sheet"])

    def _last_step(self):
        stack = self._history.undo_stack if self._history else None
        return stack[-1] if stack else None

    def _group_edits(self, watch, last_step) -> tuple[list, list]:
        """What the run changed inside groups. Nothing when the script ran
        commands of its own through the history: those are steps already,
        and undoing both would take the same edit back twice."""
        if watch is None:
            return [], []
        watch.stop()
        if self._last_step() is not last_step:
            return [], []
        return watch.edits()

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        m = scene.mesh
        if self.after is None:
            last_step = self._last_step()
            lists_before = {name: list(getattr(scene, name))
                            for name, _, _ in self._TRACKED}
            content_before = self._content_before(scene)
            self._folder_parents_before = dict(scene.folder_parents)
            self.before = (m.capture_state() if _rollback_snapshot is None
                           else _rollback_snapshot)
            watch = _GroupWatch(scene) if self._history is not None else None
            try:
                self.mutate(scene)
            except BaseException:
                _put_group_edits(*self._group_edits(watch, last_step),
                                 undo=True)
                # Restore membership and order, not only newly appended items:
                # failed recipes may also remove or reorder existing objects.
                # Slice assignment preserves references held by scripting scopes.
                for name, items in lists_before.items():
                    getattr(scene, name)[:] = items
                # …and what it changed INSIDE them: a layer it hid, a frame
                # it rescaled before raising.
                self.content_edits = self._content_edits(content_before)
                self._put_content(scene, 2)
                self.content_edits = []
                scene.folder_parents = dict(self._folder_parents_before)
                raise
            self.group_edits = self._group_edits(watch, last_step)
            self.after = m.capture_state()
            self._folder_parents_after = dict(scene.folder_parents)
            self.content_edits = self._content_edits(content_before)
            _notify_sheets(scene, [obj for kind, obj, *_ in self.content_edits
                                   if kind == "sheet"])
            for name, added, removed in self._TRACKED:
                before, now = lists_before[name], getattr(scene, name)
                setattr(self, added, [x for x in now if x not in before])
                setattr(self, removed, [(i, x) for i, x in enumerate(before)
                                        if x not in now])
        else:
            m.restore_state(self.after)
            _put_group_edits(*self.group_edits, undo=False)
            scene.folder_parents = dict(self._folder_parents_after)
            for name, added, removed in self._TRACKED:
                items = getattr(scene, name)
                for _, x in getattr(self, removed):
                    if x in items:
                        items.remove(x)
                    if name == "groups":
                        scene.selection.discard(x)
                for x in getattr(self, added):
                    if x not in items:
                        items.append(x)
            self._put_content(scene, 3)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.before is not None:
            scene.mesh.restore_state(self.before)
        _put_group_edits(*self.group_edits, undo=True)
        if self._folder_parents_before is not None:
            scene.folder_parents = dict(self._folder_parents_before)
        for name, added, removed in self._TRACKED:
            items = getattr(scene, name)
            for x in getattr(self, added):
                if x in items:
                    items.remove(x)
                if name == "groups":
                    scene.selection.discard(x)
            # Ascending order of the old index, so each insert lands where
            # the item was once the ones before it are back.
            for i, x in getattr(self, removed):
                if x not in items:
                    items.insert(min(i, len(items)), x)
        self._put_content(scene, 2)
        scene.version += 1


class SnapshotCompound(Command):
    """Run a list of sub-commands under one identity-preserving snapshot, undone
    by restoring it.

    The line-draw plan splits and welds edges (and punches holes in coplanar
    faces); the per-command inverses don't compose into a clean whole — undoing
    them piecemeal leaves orphan split edges and stray vertices behind. One
    snapshot of the entire edit reverses it exactly, and because identity is
    preserved, earlier history entries keep working across this undo.
    ``heal=False`` preserves supplied copy topology instead of applying
    drawing-specific global face cleanup.
    """

    def __init__(self, inner: Iterable[Command], *, heal: bool = True) -> None:
        self.inner = list(inner)
        self._heal = heal
        self.before: Optional[dict] = None
        self.after: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        if self.after is None:
            # First run: snapshot before, apply the plan, clean up any coplanar
            # overlap it created (redundant nested holes / spurious mother), then
            # snapshot the result so undo/redo restore exactly.
            self.before = (scene.mesh.capture_state()
                           if _rollback_snapshot is None
                           else _rollback_snapshot)
            # Which way every face looked before the draw: the heal may
            # align the faces the draw MADE, never the ones already there
            # (a Reverse Faces undone by the next rectangle).
            footprint = winding_footprint(scene.mesh) if self._heal else None
            for cmd in self.inner:
                if (type(cmd) is RebuildPlaneFacesCommand
                        and cmd.take_snapshot):
                    # Its undo is never asked for in here — this command's
                    # is one restore of ``before`` — so the copy of the
                    # whole mesh it would take is dropped (as Explode does).
                    cmd.take_snapshot = False
                    try:
                        cmd.do(scene)
                    finally:
                        del cmd.take_snapshot
                else:
                    cmd.do(scene)
            if self._heal:
                for f in heal_overlapping_faces(scene.mesh, footprint=footprint):
                    scene.selection.discard(f)
            # A draw that split a curve leaves it in separate contours — break
            # the curve ids there, before the snapshot so redo keeps it.
            scene.mesh.resplit_curves()
            self.after = scene.mesh.capture_state()
        else:
            # Redo: re-running the delta plan wouldn't reproduce the splits, so
            # restore the captured result directly.
            scene.mesh.restore_state(self.after)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.before is not None:
            scene.mesh.restore_state(self.before)
            scene.version += 1


class MeshSnapshotCommand(Command):
    """Run a list of sub-commands plus the stitch pass under a single
    identity-preserving snapshot, undone by restoring that snapshot.

    Push/pull builds its edit as delta commands and then stitches the result
    watertight; the stitch's splits/merges restructure the very edges those
    commands own, so composing their individual undos leaves orphan edges. One
    snapshot of the whole push is exact and robust — and because it preserves
    object identity, *other* history entries (a drawn line, an earlier push) keep
    working across this undo."""

    def __init__(self, inner: Iterable[Command], stitch_seed: Iterable[QVector3D]) -> None:
        self.inner = list(inner)
        self.seed = [QVector3D(p) for p in stitch_seed]
        self.snapshot: Optional[dict] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        self.snapshot = (scene.mesh.capture_state()
                         if _rollback_snapshot is None else _rollback_snapshot)
        before = set(self.snapshot["faces"])
        for cmd in self.inner:
            cmd.do(scene)
        new_faces = set(scene.mesh.faces) - before
        run_stitch(scene.mesh, {_key(p) for p in self.seed}, new_faces)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


class MakeGroupCommand(Command):
    """Encapsulate the selected faces and edges into a new Group with its own
    mesh, removing them from the loose mesh so they no longer weld to the rest.
    Snapshot undo (geometry crosses meshes — too tangled for a per-op inverse)."""

    def __init__(self, faces: Iterable[Face], edges: Iterable[Edge],
                 component: bool = False, name: str | None = None) -> None:
        # ``component=True`` builds the fresh mesh in LOCAL coordinates
        # (origin at the selection's min corner) and hands back an INSTANCE
        # (Group with an xform) — Make Component: copies of it
        # share the definition through the existing prototype machinery.
        self._component = component
        self._name = name
        faces = list(faces)
        # Attrs (colour, texture, layer, IFC tag) must travel into the group's
        # fresh mesh with each face — grouping a painted set used to strip it.
        self._face_loops = [
            ([QVector3D(v) for v in f.vertices],
             [[QVector3D(v) for v in h] for h in f.holes],
             dict(f.attrs))
            for f in faces
        ]
        self._edge_ends = [(QVector3D(e.a), QVector3D(e.b)) for e in edges]
        # Edge flags must travel into the group's fresh mesh: without them,
        # grouping a smooth cylinder suddenly shows every facet seam (soft
        # edges hidden in the loose mesh, visible in the group), its rims stop
        # selecting as whole curves, and a HIDDEN edge comes back from the
        # dead — «oculté una arista, agrupo el dibujo y la arista vuelve a
        # aparecer» (Marco, 2026-09-10). They travel as one tuple now, so the
        # next flag added to an edge cannot be forgotten here.
        self._flagged: list = []

        def note(e):
            if e is not None and not edge_is_plain(e):
                self._flagged.append(
                    (QVector3D(e.a), QVector3D(e.b), edge_flags(e)))

        for f in faces:
            for lp in (f.loop, *f.hole_loops):
                n = len(lp)
                for i in range(n):
                    va, vb = lp[i], lp[(i + 1) % n]
                    note(next((k for k in va.edges if k.other(va) is vb),
                              None))
        for e in edges:
            note(e)
        self.snapshot: Optional[dict] = None
        self.group: Optional[Group] = None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        m = scene.mesh
        self.snapshot = (m.capture_state() if _rollback_snapshot is None
                         else _rollback_snapshot)
        # Built once: a redo puts back the SAME group, the one the next
        # commands (Explode, Move, paint…) hold — a fresh one each time
        # left them pointing at a group no longer in the model, and
        # their redo was lost (#737).
        if self.group is None:
            self.group = self._build(scene)
        self._take_off_loose(scene)
        scene.groups.append(self.group)
        scene.selection.clear()
        scene.selection.add(self.group)
        scene.version += 1

    def _build(self, scene) -> Group:
        # The group is a fresh copy built from the captured positions. A
        # COMPONENT shifts them into local coordinates around the origin.
        origin = QVector3D(0.0, 0.0, 0.0)
        # Made inside a turned group, the new one lines up with THAT
        # context's axes (issue #44): its origin is the lowest
        # corner measured along them, not along the world's.
        frame = getattr(scene, "drawing_frame", None)
        pts = [p for loop, holes, _a in self._face_loops
               for lst in (loop, *holes) for p in lst]
        pts += [p for pair in self._edge_ends for p in pair]
        rot = None
        if frame is not None and pts:
            from core.group import frame_axes
            fo, fx, fy, fz = frame_axes(frame)

            def loc(p):
                d = QVector3D(p) - fo
                return (QVector3D.dotProduct(d, fx), QVector3D.dotProduct(d, fy),
                        QVector3D.dotProduct(d, fz))
            ls = [loc(p) for p in pts]
            lo = (min(q[0] for q in ls), min(q[1] for q in ls),
                  min(q[2] for q in ls))
            corner = fo + fx * lo[0] + fy * lo[1] + fz * lo[2]
            rot = (fx, fy, fz)
        if self._component and pts:
            if rot is not None:
                origin = corner
            else:
                origin = QVector3D(min(p.x() for p in pts),
                                   min(p.y() for p in pts),
                                   min(p.z() for p in pts))

        def L(p):
            if self._component and rot is not None:
                d = QVector3D(p) - origin       # into the context's axes
                return QVector3D(QVector3D.dotProduct(d, rot[0]),
                                 QVector3D.dotProduct(d, rot[1]),
                                 QVector3D.dotProduct(d, rot[2]))
            return QVector3D(p) - origin

        gmesh = Mesh()
        for loop, holes, attrs in self._face_loops:
            gf = gmesh.add_face([L(p) for p in loop],
                                [[L(p) for p in h] for h in holes] or None)
            if attrs:
                gf.attrs.update(attrs)
        for a, b in self._edge_ends:
            la, lb = L(a), L(b)
            if _key(la) == _key(lb):
                continue        # a zero-length edge is no edge (#341)
            gmesh.add_edge(la, lb)
        for a, b, flags in self._flagged:
            va, vb = gmesh.vertex_at(L(a)), gmesh.vertex_at(L(b))
            e = (gmesh.find_edge(va, vb)
                 if va is not None and vb is not None else None)
            if e is not None:
                stamp_edge_flags(e, flags)
        group = Group(gmesh, name=self._name)
        if self._component:
            from PySide6.QtGui import QMatrix4x4
            if rot is not None:
                from core.axes import frame_matrix
                group.xform = frame_matrix(origin, *rot)
            else:
                t = QMatrix4x4()
                t.translate(origin)
                group.xform = t
        elif rot is not None:
            from core.axes import frame_matrix
            group.axes = frame_matrix(corner, *rot)
        elif pts:
            # Top level, world axes: the group still gets an origin of its
            # own — the selection's lowest corner, like a component's —
            # instead of staying at the drawing's origin, which a later
            # move then drags along (#1693). The mesh stays in world
            # coordinates; only the frame moves.
            from core.axes import frame_matrix
            corner = QVector3D(min(p.x() for p in pts),
                               min(p.y() for p in pts),
                               min(p.z() for p in pts))
            group.axes = frame_matrix(corner, QVector3D(1, 0, 0),
                                      QVector3D(0, 1, 0), QVector3D(0, 0, 1))
        return group

    def _take_off_loose(self, scene) -> None:
        m = scene.mesh
        # Remove the grouped geometry from the loose mesh.
        face_keysets = [frozenset(_key(p) for p in loop)
                        for loop, _h, _a in self._face_loops]
        for f in list(m.faces):
            if frozenset(_key(p) for p in f.vertices) in face_keysets:
                m.remove_face(f)
                scene.selection.discard(f)
        grouped = {_key(p) for loop, holes, _a in self._face_loops
                   for lst in (loop, *holes) for p in lst}
        sel_edges = {frozenset((_key(a), _key(b))) for a, b in self._edge_ends}
        for e in list(m.edges):
            ek = frozenset((_key(e.a), _key(e.b)))
            if not e.faces and (ek in sel_edges or
                                (_key(e.a) in grouped and _key(e.b) in grouped)):
                m.remove_edge(e)
                scene.selection.discard(e)
        # The corners only the grouped geometry used are left behind by the
        # removals above — they do not cascade on purpose — so a box handed
        # to a component left eight invisible vertices in the loose mesh,
        # still in the position registry, ready to catch the next thing
        # drawn there. Sweep them in the same step: the snapshot below takes
        # them back on undo.
        m.purge_debris()

    def undo(self, scene) -> None:
        if self.group in scene.groups:
            scene.groups.remove(self.group)
        scene.selection.discard(self.group)
        scene.mesh.restore_state(self.snapshot)
        scene.version += 1


class ReshareInstanceCommand(Command):
    """Leaving a component instance edited in place: the session's edits go
    into the shared definition, so every copy shows them.

    The commands run inside the session are absorbed into this one — the
    whole edit undoes as one step, back to the definition as it was, with
    the instance shared again. Redo replays it from the edited copy."""

    def __init__(self, group, proto, xform, edited, inner=(),
                 share=None) -> None:
        self.group = group
        self.proto = proto
        self.xform = xform
        self.edited = edited
        self.inner = list(inner)
        self._before = None
        self._images = None
        self._image_before = None
        self._image_after = None
        if share is not None and share.images is not None:
            from core.component_parts import instance_images_changed
            self._images = list(share.images[0])
            if instance_images_changed(share):
                inverse, ok = xform.inverted()
                if not ok:
                    inverse = QMatrix4x4()
                self._image_before = [image.copy() for image in self._images]
                self._image_after = [image.transformed(inverse)
                                     for image in group.images]

    def _restore_images(self, states) -> None:
        if self._images is None:
            return
        if states is not None:
            for image, state in zip(self._images, states):
                image.origin, image.u, image.v = (
                    QVector3D(state.origin), QVector3D(state.u),
                    QVector3D(state.v))
        self.group.images = self._images

    def do(self, scene) -> None:
        if self._before is None:
            self._before = self.proto.capture_state()
        scene.share_back(self.group, self.proto, self.xform, self.edited)
        self._restore_images(self._image_after)
        scene.version += 1

    def undo(self, scene) -> None:
        self.proto.restore_state(self._before)
        self.proto.note_rewound()
        self.group.mesh = self.proto
        self.group.xform = self.xform
        self._restore_images(self._image_before)
        scene.version += 1


class ReshareDefinitionCommand(Command):
    """Leaving a component copy that holds groups (or took one in while it
    was open): its own mesh goes into the shared definition, its parts back
    into the definition's frame, and — when they changed — every other copy
    takes the same parts (#1339, #894, #508; see core/component_parts.py).

    The session's commands are absorbed, as :class:`ReshareInstanceCommand`
    does, so the whole edit is one undo step. They ran in the world frame
    on the copy's parts; undo goes back to that frame as the session left
    it, undoes them, and settles what they leave; redo replays them."""

    keeps_groups = True

    def __init__(self, share, inner=()) -> None:
        self.share = share
        self.group, self.proto, self.xform, _state0 = share
        self.parts = share.parts
        self.edited = self.group.mesh          # the session's world copy
        self.inner = list(inner)
        self._before = None
        self._end = None
        self._shared = []

    def _replay(self, scene, step, commands) -> None:
        """Run ``step`` on each command where it was executed: its mesh and
        the open group whose mesh that is, as History and the tools had them
        during the session."""
        from core.group import iter_placements
        owners = {id(g.mesh): g for g, _m in iter_placements(self.group)}
        mesh0, ctx0 = scene.mesh, scene.edit_group
        try:
            for cmd in commands:
                target = getattr(cmd, "_history_mesh", None) or self.edited
                scene.mesh = target
                scene.edit_group = owners.get(id(target), self.group)
                if hasattr(target, "_mut_serial"):
                    target._mut_serial += 1
                step(cmd)
        finally:
            scene.mesh, scene.edit_group = mesh0, ctx0

    def _close(self, scene) -> None:
        from core.component_parts import share_parts
        moved = self.parts.changed()
        scene.share_back(self.group, self.proto, self.xform, self.edited)
        self.parts.settle()
        self._shared = (share_parts(scene.groups, self.group, self.proto)
                        if moved else [])

    def do(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        g = self.group
        if self._before is None:
            self._before = self.proto.capture_state()
        else:
            # Redo: the session's frame as it opened, then its commands.
            self.parts.to_world(self.parts.kids, self.parts.world)
            g.mesh = self.edited
            self._replay(scene, lambda c: c.do(scene), self.inner)
        self._end = (list(g.children or ()),
                     [QMatrix4x4(k.xform) if k.xform is not None else None
                      for k in g.children or ()])
        self._close(scene)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        for sib, old in reversed(self._shared):
            sib.children = old
        self._shared = []
        g = self.group
        self.parts.to_world(*self._end)
        g.mesh = self.edited
        self._replay(scene, lambda c: c.undo(scene), reversed(self.inner))
        # Back where the copy was opened: the definition as it was, the
        # parts in its frame.
        self.proto.restore_state(self._before)
        self.proto.note_rewound()
        g.mesh = self.proto
        g.xform = QMatrix4x4(self.xform)
        g.children = list(self.parts.kids)
        for k, m in zip(self.parts.kids, self.parts.local):
            k.xform = QMatrix4x4(m) if m is not None else None
        from core.explode import rotate_offsets
        inv, ok = self.xform.inverted()
        rotate_offsets(g, inv if ok else QMatrix4x4())
        g.axes = self.parts.axes
        g.component = self.parts.component
        _dirty_group_chunks(scene)
        scene.version += 1


class MakeUniqueCommand(Command):
    """Make Unique: bake a component instance into its OWN mesh
    so edits stop touching the siblings' shared definition.

    ``rename``: the command Make Unique also gives it a name of its own
    when another object in the model wears the same one — «Silla» becomes
    «Silla #2» (#620). Opening a copied group, which makes it unique on the
    way in, leaves the name alone."""

    def __init__(self, group, rename: bool = False) -> None:
        self.group = group
        self._rename = rename
        self._name = None
        self._proto = None
        self._xform = None
        self._children = None
        self._images = None
        self._axes = None
        self._component = True
        self._definition = None

    def do(self, scene) -> None:
        self._proto = self.group.mesh
        self._xform = self.group.xform
        self._children = self.group.children
        self._images = self.group.images
        self._axes = self.group.axes
        self._component = self.group.component
        self._name = self.group.name
        self._definition = getattr(self.group, "definition", None)
        if self._rename and self.group.name:
            from core.group import has_own_name
            from core.kept_components import names_in_use, numbered_name
            taken = names_in_use(scene, skip=self.group)
            own = has_own_name(self.group)
            if self._definition:
                # A definition of its own, so a name of its own (#199):
                # «Puerta» → «Puerta #2»; a copy that only wore it follows.
                if self._definition in taken:
                    self.group.definition = numbered_name(self._definition,
                                                          taken)
                if not own:
                    self.group.name = self.group.definition
            if (own or not self._definition) and self.group.name in taken:
                self.group.name = numbered_name(self.group.name, taken)
        self.group.make_unique()
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.mesh = self._proto
        self.group.xform = self._xform
        self.group.children = self._children or []
        self.group.images = self._images or []
        self.group.axes = self._axes
        self.group.component = self._component
        self.group.name = self._name
        self.group.definition = self._definition
        scene.version += 1


class ReplaceComponentCommand(Command):
    """Replace Component: each target instance takes ``source``'s
    definition and keeps its own placement.

    What a copy shares — the prototype mesh, the subgroups inside it, the
    name and what was generated or tagged with it (3D text, BIM tag,
    extensions' data, face-me) — comes from ``source``; what belongs to
    this one copy stays: its matrix, layer, paint, visibility and uid, so a
    scene that hides it still finds it. The source's origin lands where the
    target's sat, turned and scaled the way the target was.

    Targets that already share ``source``'s definition, and anything that is
    not a component instance, are left alone."""

    _SHARED = ("mesh", "children", "images", "name", "definition", "axes",
               "component", "text3d", "ifc", "ext", "billboard", "exploded")

    def __init__(self, targets, source) -> None:
        self.source = source
        self.targets = [g for g in targets
                        if g is not source and g.is_component()
                        and g.mesh is not source.mesh]
        self._before: list = []

    def do(self, scene) -> None:
        import copy
        from core.group import copy_group, definition_name, has_own_name
        from PySide6.QtGui import QMatrix4x4
        src = self.source
        self._before = [{k: getattr(g, k) for k in self._SHARED}
                        for g in self.targets]
        for g in self.targets:
            g.mesh = src.mesh
            # Shared like a copy's subgroups are (copy_group): an edit
            # inside any instance reaches all of them.
            g.children = [copy_group(c, _in_definition=True)
                          for c in (src.children or ())]
            g.images = list(getattr(src, "images", None) or ())
            # A copy named on its own («Puerta izquierda») keeps that name:
            # it is still that piece, now of another definition (#199).
            if not has_own_name(g):
                g.name = src.name
            g.definition = definition_name(src) or None
            g.axes = QMatrix4x4(src.axes) if src.axes is not None else None
            g.component = True
            g.text3d = dict(src.text3d) if src.text3d else None
            g.ifc = dict(src.ifc) if src.ifc else None
            g.ext = copy.deepcopy(src.ext) if src.ext else None
            g.billboard = src.billboard
            g.exploded = dict(src.exploded) if src.exploded else None
        scene.version += 1

    def undo(self, scene) -> None:
        for g, before in zip(self.targets, self._before):
            for k, v in before.items():
                setattr(g, k, v)
        scene.version += 1


class ReloadComponentCommand(ReplaceComponentCommand):
    """Reload a component from its file: every copy of the definition
    (``targets``, see :func:`core.insert.placements_of`) takes ``source``,
    the definition read again from the file, and stays where it is.

    A replacement that keeps the definition's identity in the model: the
    copies keep their names, and the BIM tag or extensions' data given here
    when the file brings none. Each copy then remembers ``path``, the file
    it was read from — a new one after Reload From…"""

    def __init__(self, targets, source, path=None) -> None:
        super().__init__(targets, source)
        self.path = None if path is None else str(path)
        self._sources: list = []

    def do(self, scene) -> None:
        import copy
        kept = [(g.name, g.definition, g.ifc, g.ext) for g in self.targets]
        self._sources = [g.source for g in self.targets]
        super().do(scene)
        for g, (name, definition, ifc, ext) in zip(self.targets, kept):
            g.name = name
            g.definition = definition
            if g.ifc is None and ifc:
                g.ifc = dict(ifc)
            if g.ext is None and ext:
                g.ext = copy.deepcopy(ext)
            if self.path is not None:
                g.source = self.path

    def undo(self, scene) -> None:
        super().undo(scene)
        for g, src in zip(self.targets, self._sources):
            g.source = src


class KeepComponentCommand(Command):
    """Keep in File, on or off, for the definition ``instance`` uses
    (``instance`` may be a kept template itself). On: a placement-free
    template joins ``scene.kept_components``, so the definition stays in
    the document with no copy placed. Off: it leaves, and a definition with
    no copy left is gone when the file is saved."""

    def __init__(self, instance, keep: bool = True) -> None:
        self.instance = instance
        self.keep = bool(keep)
        self._template = None
        self._index = None

    def do(self, scene) -> None:
        from core.kept_components import kept_template, make_template
        current = kept_template(scene, self.instance.mesh)
        if self.keep and current is None:
            self._template = self._template or make_template(self.instance)
            scene.kept_components.append(self._template)
            self._index = None
        elif not self.keep and current is not None:
            self._template = current
            self._index = scene.kept_components.index(current)
            scene.kept_components.remove(current)
        else:
            self._template = None           # already as asked: a no-op
        scene.version += 1

    def undo(self, scene) -> None:
        if self._template is not None:
            if self.keep:
                scene.kept_components.remove(self._template)
            else:
                scene.kept_components.insert(self._index, self._template)
        scene.version += 1


class AddKeptComponentsCommand(Command):
    """Bring ready-made definitions into the document as kept components
    (no copy placed) — «Components from File…». Undo takes them out."""

    def __init__(self, templates) -> None:
        self.templates = list(templates)

    def do(self, scene) -> None:
        scene.kept_components.extend(self.templates)
        scene.version += 1

    def undo(self, scene) -> None:
        for t in self.templates:
            if t in scene.kept_components:
                scene.kept_components.remove(t)
        scene.version += 1


class GroupToComponentCommand(Command):
    """Convert a CLASSIC group into a component instance in place: its mesh
    becomes the shared definition (world frame == local frame) under an
    identity transform. Free — no geometry is copied — and from then on
    Move/Rotate compose the matrix (O(1)) and copies share the definition.
    The reverse road exists too (Make Unique). Exploding a 230k-face group
    to feed Make Component ground the loose-mesh machinery for minutes
    (piscina report); this is the door that was missing."""

    def __init__(self, group, name=None) -> None:
        self.group = group
        self._name = name
        self._old_name = None

    def do(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        self._old_name = self.group.name
        self._old_xform = self.group.xform
        self._old_component = self.group.component
        if self.group.xform is None:
            self.group.xform = QMatrix4x4()
        # A group of groups already carries a matrix: it only changes what
        # it IS — a component from now on (issue #90).
        self.group.component = True
        if self._name:
            self.group.name = self._name
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.xform = self._old_xform
        self.group.component = self._old_component
        self.group.name = self._old_name
        scene.version += 1


class InsertGroupCommand(Command):
    """Insert a ready-made Group (a bundled component, a paste, a future
    collection item) into the scene, selected so the user can Move it into
    place.

    INSIDE an open container it goes into the container — the usual rule
    that whatever you create while editing a group belongs to it. A roof
    pasted while editing the pergola used to land at the top level, beside
    the plaza («se supone que todo lo que edite debería estar dentro del
    grupo», Marco, 2026-09-14). The group arrives in WORLD coordinates and
    is expressed in the container's own space when that one carries a
    matrix (entering usually pushes it down into the children already)."""

    keeps_groups = True

    def __init__(self, group, section_planes=()) -> None:
        self.group = group
        self.section_planes = tuple(section_planes)
        self._owner: Optional[list] = None

    @staticmethod
    def _target(scene):
        ctx = getattr(scene, "edit_group", None)
        if ctx is not None and getattr(ctx, "children", None) is not None:
            return ctx
        return None

    @staticmethod
    def _holds(group, ctx) -> bool:
        """True when ``ctx`` is ``group`` or lies inside it."""
        stack = [group]
        while stack:
            g = stack.pop()
            if g is ctx:
                return True
            stack.extend(getattr(g, "children", None) or ())
        return False

    def do(self, scene) -> None:
        if self._owner is not None:
            # Redo: back where it went the first time, already expressed in
            # that container's space. Asking the open container again put a
            # group undone from inside itself into itself (a group that is
            # its own child: endless loops, a frozen window), and applied the
            # container's inverse matrix a second time.
            self._owner.append(self.group)
            self._insert_sections(scene)
            scene.selection.clear()
            scene.selection.add(self.group)
            scene.version += 1
            return
        ctx = self._target(scene)
        if ctx is not None and self._holds(self.group, ctx):
            ctx = None
        if ctx is not None:
            owner = ctx.children
            if ctx.xform is not None:
                inv, ok = ctx.xform.inverted()
                if ok:
                    from core.group import transformed_mesh
                    if self.group.xform is not None:
                        self.group.xform = inv * self.group.xform
                    else:
                        self.group.mesh = transformed_mesh(self.group.mesh, inv)
                        from core.group import carry_axes
                        carry_axes(self.group, inv)
        else:
            owner = scene.groups
        owner.append(self.group)
        self._insert_sections(scene)
        self._owner = owner
        scene.selection.clear()
        scene.selection.add(self.group)
        scene.version += 1

    def _insert_sections(self, scene) -> None:
        if self.section_planes:
            scene.section_planes.extend(self.section_planes)
            scene.bump_sections()

    def undo(self, scene) -> None:
        owner = self._owner if self._owner is not None else scene.groups
        if self.group in owner:
            owner.remove(self.group)
        if self.section_planes:
            scene.section_planes[:] = [plane for plane in scene.section_planes
                                       if plane not in self.section_planes]
            scene.selection.difference_update(self.section_planes)
            scene.bump_sections()
        scene.selection.discard(self.group)
        scene.version += 1


class EditText3DCommand(Command):
    """Re-edit a 3D text (core/text3d.py): the container keeps its identity,
    pose and own mesh; its letter children are laid out again from the new
    parameters where the old ones stood, and the name follows the text.
    Undo puts the old letters and parameters back."""

    def __init__(self, group, params: dict) -> None:
        self.group = group
        self.params = dict(params)
        self._old: Optional[tuple] = None

    def do(self, scene) -> None:
        from core.text3d import rebuild_text_group, text_state
        g = self.group
        if self._old is None:
            self._old = (g.children, g.text3d, g.name)
        g.children = rebuild_text_group(g, self.params)
        g.text3d = text_state(self.params, g.children)
        g.name = self.params["text"].strip()[:24] or g.name
        scene.version += 1

    def undo(self, scene) -> None:
        g = self.group
        g.children, g.text3d, g.name = self._old
        scene.version += 1


_UNSET = object()


def _lowest_corner_frame(group):
    """A pure-translation frame at the lowest corner of ``group`` and every
    placement nested in it, in the space of its own mesh — or ``None``
    when it holds no geometry at all. ``group`` must not be an instance
    with a non-identity matrix: its axes live in the mesh's space."""
    from core.axes import frame_matrix
    from core.group import iter_placements
    lo = None
    for g, m in iter_placements(group):
        mesh = getattr(g, "mesh", None)
        if mesh is None:
            continue
        for v in mesh.vertices:
            p = v.position if m is None else m.map(v.position)
            if lo is None:
                lo = [p.x(), p.y(), p.z()]
            else:
                lo = [min(lo[0], p.x()), min(lo[1], p.y()), min(lo[2], p.z())]
    if lo is None:
        return None
    return frame_matrix(QVector3D(*lo), QVector3D(1, 0, 0),
                        QVector3D(0, 1, 0), QVector3D(0, 0, 1))


class MakeNestedGroupCommand(Command):
    """Make Group when the selection already holds groups.

    Until 2026-09-11 this was refused: a container baked its children the
    moment you opened it, so nesting would have dissolved the bench and the
    pergola you just grouped. With the edit stack in place (Scene) that is
    gone, and grouping groups is what it says.

    The loose part of the selection, if any, becomes the container's OWN
    mesh — the classic behaviour: inside the new group you find the
    loose faces AND the groups, each still a group. Reusing
    :class:`MakeGroupCommand` for that half keeps one code path for taking
    geometry off the loose mesh.
    """

    def __init__(self, faces: Iterable[Face], edges: Iterable[Edge],
                 groups: Iterable[Group], name: str | None = None) -> None:
        faces, edges, groups = list(faces), list(edges), list(groups)
        self._inner = (MakeGroupCommand(faces, edges, name=name)
                       if (faces or edges) else None)
        self.groups = groups
        self.name = name
        self.container: Optional[Group] = None
        self._indices: list = []
        self._xform0 = None
        self._axes0 = _UNSET      # the container's axes before, once known
        self._axes = None         # and the ones it gets, fixed on first do

    def do(self, scene) -> None:
        if self._inner is not None:
            self._inner.do(scene)
            self.container = self._inner.group
        elif self.container is None:
            self.container = Group(Mesh(), name=self.name)
        if self.container not in scene.groups:
            scene.groups.append(self.container)
        self._xform0 = getattr(self.container, "xform", None)
        self._indices = sorted(
            ((scene.groups.index(g), g) for g in self.groups),
            key=lambda pair: pair[0])
        for _i, g in self._indices:
            scene.groups.remove(g)
            scene.selection.discard(g)
        # In document order, not selection order: a selection is a set, and
        # the children of a group are a list somebody will read.
        self.container.adopt([g for _i, g in self._indices])
        # A GROUP of groups: ``adopt`` gives it a matrix, which does not
        # make it a component (issue #90, @fafecm).
        self.container.component = False
        # Top level, world axes: the container's origin is the lowest
        # corner of EVERYTHING it holds, children included — not of its
        # loose part alone, which put it at the third box, or nowhere when
        # it held only groups (#1693, minipc 27-11).
        if self._axes0 is _UNSET:
            self._axes0 = getattr(self.container, "axes", None)
            if getattr(scene, "drawing_frame", None) is None:
                self._axes = _lowest_corner_frame(self.container)
            else:
                self._axes = self._axes0
        if self._axes is not None:
            self.container.axes = QMatrix4x4(self._axes)
        scene.selection.clear()
        scene.selection.add(self.container)
        scene.version += 1

    def undo(self, scene) -> None:
        self.container.children = []
        self.container.xform = self._xform0
        if self._axes0 is not _UNSET:
            self.container.axes = self._axes0
        for idx, g in self._indices:
            scene.groups.insert(min(idx, len(scene.groups)), g)
        if self._inner is not None:
            self._inner.undo(scene)        # loose geometry back, group gone
        elif self.container in scene.groups:
            scene.groups.remove(self.container)
        scene.selection.clear()
        scene.version += 1


class GroupInContextCommand(Command):
    """Make Group, Make Component or Explode while a group is open: what
    it makes goes INTO the open group, as whatever you create while editing
    a group belongs to it (#490, #561 — «making a new group directly while
    you are inside another one is the part still missing»), and what
    Explode lets out stays in it.

    ``inner`` is the usual command (:class:`MakeGroupCommand`,
    :class:`MakeNestedGroupCommand`, :class:`MakeComponentOfCommand`,
    :class:`ExplodeGroupCommand`), run
    with the open group's children standing in for the model's top level:
    those commands take groups from and add groups to ``scene.groups``, and
    inside a group the siblings are its children. Entering a container
    already pushed its matrix down into them, so their coordinates are the
    world's, the same the tools draw in. The open group gets the identity
    matrix a group holding groups always has (``Group.adopt``), as a group.

    Inside an open component it works too: leaving shares what was made
    back to every copy (``ReshareDefinitionCommand``)."""

    def __init__(self, inner, context) -> None:
        self.inner = inner
        self.context = context
        self._state = None

    @property
    def group(self):
        return getattr(self.inner, "group", None) or getattr(
            self.inner, "container", None)

    def _run(self, scene, step) -> None:
        ctx = self.context
        if ctx.children is None:
            ctx.children = []
        top = scene.groups
        scene.groups = ctx.children
        try:
            step(scene)
        finally:
            scene.groups = top

    def do(self, scene) -> None:
        ctx = self.context
        self._state = (ctx.xform, ctx.component)
        if hasattr(self.inner, "each_step"):
            # Explode of several groups: the open group becomes a group
            # holding groups as soon as one of them lets some out, as when
            # each was a command of its own.
            self.inner.each_step = lambda: self._settle(scene)
        try:
            self._run(scene, self.inner.do)
        finally:
            if hasattr(self.inner, "each_step"):
                self.inner.each_step = None
        self._settle(scene)
        scene.version += 1

    def _settle(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        ctx = self.context
        open_copy = any(lvl.get("group") is ctx
                        and getattr(lvl.get("share"), "parts", None) is not None
                        for lvl in getattr(scene, "_edit_stack", None) or ())
        if ctx.children and ctx.xform is None and not open_copy:
            ctx.xform = QMatrix4x4()
            ctx.component = False

    def undo(self, scene) -> None:
        self._run(scene, self.inner.undo)
        self.context.xform, self.context.component = self._state
        scene.version += 1


class ReparentGroupsCommand(Command):
    """Move groups into another group — or out to the model with
    ``target=None`` — without moving them in the world: the Browser's
    drag and drop (#219).

    A group's placement is relative to its parent, so changing parent
    changes the frame it is read in. The old parent's frame and the new
    one are both known, and the difference goes into the group: composed
    into its matrix when it has one, baked into its mesh when it is a
    classic group (and only when the two frames differ at all). Its own
    children ride along untouched, being relative to it.

    The target gets a matrix if it had none — a group that holds groups is
    always an instance (``Group.adopt``) — and stays a GROUP, not a
    component. Callers check :func:`core.outliner.reparent_problem` first:
    components keep their definition, so nothing goes in or out of one.
    """

    def __init__(self, groups, target=None) -> None:
        self.groups = list(groups)
        self.target = target
        self._moves: list = []
        self._target_state = None

    def do(self, scene) -> None:
        from PySide6.QtGui import QMatrix4x4
        from core import outliner
        from core.group import transformed_mesh
        up = outliner.parents(scene.groups)
        moving = outliner.topmost(scene.groups, self.groups)
        target = self.target
        self._target_state = None
        if target is not None:
            self._target_state = (target.xform, target.component)
            if target.xform is None:
                target.xform = QMatrix4x4()     # same place: identity
                target.component = False
        to_new = outliner.world_matrix(scene.groups, target)
        inv_new = to_new.inverted()[0] if to_new is not None else None
        self._moves = []
        for g in moving:
            old = up.get(id(g))
            siblings = old.children if old is not None else scene.groups
            index = siblings.index(g)
            from_old = outliner.world_matrix(scene.groups, old)
            self._moves.append((g, old, index, g.xform, g.mesh))
            delta = outliner.compose(inv_new, from_old)
            if delta is not None and not delta.isIdentity():
                if g.xform is not None:
                    g.xform = delta * g.xform
                else:
                    g.mesh = transformed_mesh(g.mesh, delta)
            siblings.remove(g)
            (target.children if target is not None
             else scene.groups).append(g)
            scene.selection.discard(g)
        _dirty_group_chunks(scene)
        scene.version += 1

    def undo(self, scene) -> None:
        target = self.target
        for g, old, index, xform, mesh in reversed(self._moves):
            (target.children if target is not None
             else scene.groups).remove(g)
            g.xform, g.mesh = xform, mesh
            (old.children if old is not None
             else scene.groups).insert(index, g)
        if target is not None and self._target_state is not None:
            target.xform, target.component = self._target_state
        scene.selection.clear()
        _dirty_group_chunks(scene)
        scene.version += 1


class LockCommand(Command):
    """Lock (or unlock) groups and components: a locked object stays drawn
    but cannot be picked, selected or opened. Previous flags are kept, so a
    mixed set undoes exactly."""

    def __init__(self, groups, locked: bool = True) -> None:
        self._groups = list(groups)
        self._locked = bool(locked)
        self._prev: list = []

    def do(self, scene) -> None:
        self._prev = [bool(getattr(g, "locked", False)) for g in self._groups]
        for g in self._groups:
            g.locked = self._locked
            if self._locked:
                scene.selection.discard(g)
        scene.version += 1

    def undo(self, scene) -> None:
        for g, prev in zip(self._groups, self._prev):
            g.locked = prev
        scene.version += 1


class GroupShadowCommand(Command):
    """Set one shadow property on selected placements, independently of their meshes."""

    def __init__(self, groups, *, casting: bool, enabled: bool) -> None:
        self._groups = list(groups)
        self._field = "casts_shadows" if casting else "receives_shadows"
        self._enabled = enabled

    def do(self, scene) -> None:
        self._previous = [getattr(g, self._field) for g in self._groups]
        for group in self._groups:
            setattr(group, self._field, self._enabled)
        scene.version += 1

    def undo(self, scene) -> None:
        for group, value in zip(self._groups, self._previous):
            setattr(group, self._field, value)
        scene.version += 1


def face_camera_targets(scene, selection) -> tuple[list, bool]:
    """``(components, possible)`` for «Always Face Camera» (#1648): the
    selected components with every copy of each (the turn belongs to the
    component, as its definition does), and whether the option can be
    given to them. It cannot to a component holding groups of its own: the
    face-me pass turns the component's own geometry only, and the groups
    inside would stay still. Image cutouts (a person picture) are left out:
    they face the camera already, and always."""
    from core.group import Group
    from core.openings import siblings
    out: list = []
    seen: set = set()
    for e in selection:
        if (not isinstance(e, Group) or not e.is_component()
                or getattr(e, "billboard", False) is True):
            continue
        for g in siblings(scene, e):
            if id(g) not in seen:
                seen.add(id(g))
                out.append(g)
    # Turning it OFF is always possible (an imported face-me may hold groups).
    possible = bool(out) and (
        all(getattr(g, "billboard", False) == "mesh" for g in out)
        or all(not g.children and g.mesh is not None and g.mesh.faces
               for g in out))
    return out, possible


class FaceCameraCommand(Command):
    """Turn «Always Face Camera» on or off for components (#1648). On, the
    component is a mesh face-me: the viewport turns its geometry about the
    vertical axis through its feet toward the camera every frame, the way
    an imported face-me figure turns. Previous flags are kept, so a mixed
    set undoes exactly."""

    def __init__(self, groups, on: bool = True) -> None:
        self._groups = list(groups)
        self._on = bool(on)
        self._prev: list = []

    def do(self, scene) -> None:
        self._prev = [self._flag(scene, g) for g in self._groups]
        for g in self._groups:
            self._set(scene, g, "mesh" if self._on else False)
        scene.version += 1

    def undo(self, scene) -> None:
        for g, prev in zip(self._groups, self._prev):
            self._set(scene, g, prev)
        scene.version += 1

    @staticmethod
    def _open_level(scene, g):
        """The edit level that holds ``g`` open, or ``None``."""
        for lvl in getattr(scene, "_edit_stack", None) or ():
            if lvl.get("group") is g:
                return lvl
        return None

    @classmethod
    def _flag(cls, scene, g):
        """``g``'s option as the user sees it: an open component stands
        still (``billboard`` off) but turns again on leaving."""
        lvl = cls._open_level(scene, g)
        if lvl is not None and lvl.get("turning"):
            return "mesh"
        return getattr(g, "billboard", False)

    @classmethod
    def _set(cls, scene, g, flag) -> None:
        # An open component keeps standing still: what it does on leaving
        # is what its edit level remembers (Scene.end_one_group_edit). An
        # undo with the component open used to change the flag only, and
        # leaving turned it on again (#1778 review).
        lvl = cls._open_level(scene, g)
        if lvl is not None and flag in ("mesh", False):
            lvl["turning"] = flag == "mesh"
            g.billboard = False
            return
        g.billboard = flag


class MakeComponentOfCommand(Command):
    """Make Component over a selection that holds groups (or groups and
    loose geometry): ONE component containing them, each still a group
    inside — not one component per group (Marco, 24-09, with issue #90).
    It is Make Group's container, made a component."""

    def __init__(self, faces, edges, groups, name=None) -> None:
        self._nest = MakeNestedGroupCommand(faces, edges, groups, name=name)

    @property
    def container(self):
        return self._nest.container

    def do(self, scene) -> None:
        self._nest.do(scene)
        self._nest.container.component = True
        scene.version += 1

    def undo(self, scene) -> None:
        self._nest.undo(scene)


class MergeGroupsCommand(Command):
    """Fuse several groups (component instances included) into ONE new
    group holding their combined world-space geometry — the fix-my-
    grouping path. Explode + regroup routes everything through the loose
    mesh, whose per-face machinery froze on a 100k-leaf import (piscina
    report); this merge goes group-to-group through the bulk-weld API and
    the loose mesh never hears about it. Undo restores the original
    groups at their positions."""

    def __init__(self, groups) -> None:
        self._groups = list(groups)
        self._indices: Optional[list] = None
        self._merged = None

    def do(self, scene) -> None:
        import numpy as np
        from core.group import Group, world_mesh
        from core.mesh import Mesh
        if self._merged is None:
            flat: list = []
            e_flat: list = []
            e_flags: list = []
            ring_sizes: list = []
            ring_counts: list = []
            attrs_list: list = []
            for g in self._groups:
                src = world_mesh(g)      # instances: transformed, UVs refit
                for f in src.faces:
                    holes = f.holes or []
                    ring_counts.append(1 + len(holes))
                    ring_sizes.append(len(f.vertices))
                    flat.extend((v.x(), v.y(), v.z()) for v in f.vertices)
                    for h in holes:
                        ring_sizes.append(len(h))
                        flat.extend((v.x(), v.y(), v.z()) for v in h)
                    attrs_list.append(dict(f.attrs) if f.attrs else None)
                for e in src.edges:
                    e_flat.append((e.a.x(), e.a.y(), e.a.z()))
                    e_flat.append((e.b.x(), e.b.y(), e.b.z()))
                    e_flags.append(edge_flags(e))
            mesh = Mesh()
            n_edge_pts = len(e_flat)
            if e_flat or flat:
                vobjs, inverse = mesh.bulk_weld(
                    np.array(e_flat + flat, dtype=np.float64))
                emap = None
                if e_flat:
                    emap = mesh.add_edges_welded(
                        vobjs, inverse[0:n_edge_pts:2],
                        inverse[1:n_edge_pts:2], e_flags)
                if ring_counts:
                    mesh.add_faces_welded(
                        vobjs, inverse[n_edge_pts:],
                        np.asarray(ring_sizes, dtype=np.int64),
                        np.asarray(ring_counts, dtype=np.int64),
                        attrs_list, edge_map=emap)
            merged = Group(mesh, name=self._groups[0].name)
            merged.layer = getattr(self._groups[0], "layer", None)
            self._merged = merged
        self._indices = [scene.groups.index(g) for g in self._groups]
        for g in self._groups:
            scene.groups.remove(g)
            scene.selection.discard(g)
        scene.groups.append(self._merged)
        scene.selection.clear()
        scene.selection.add(self._merged)
        scene.version += 1

    def undo(self, scene) -> None:
        if self._merged in scene.groups:
            scene.groups.remove(self._merged)
        scene.selection.discard(self._merged)
        for idx, g in sorted(zip(self._indices or [], self._groups)):
            scene.groups.insert(min(idx, len(scene.groups)), g)
        scene.version += 1


class SetGroupMaterialCommand(Command):
    """Paint a group or component instance as a whole (issue #47): the
    container's ``material`` is set — ``None`` unpaints — and every face
    inside wearing the default material shows it; faces painted themselves
    keep their own. Nothing in the mesh changes, so undo is a plain swap."""

    def __init__(self, group, material) -> None:
        self.group = group
        self.material = dict(material) if material else None
        self._old = None

    def do(self, scene) -> None:
        self._old = getattr(self.group, "material", None)
        self.group.material = self.material
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.material = self._old
        scene.version += 1


class ExplodeGroupCommand(Command):
    """Dissolve ONE level of a group: its own geometry merges back into the
    loose mesh (welding to whatever it touches) and the groups and
    components nested in it come out whole, as top-level objects in its
    place — Explode (@pacaeiro, issue #72: «the inside groups
    explode as well»). Snapshot undo restores the loose mesh, the group and
    each lifted child's placement."""

    def __init__(self, group: Group) -> None:
        self.group = group
        self.snapshot: Optional[dict] = None
        self.index: Optional[int] = None
        self._lifted: list = []   # (child, xform, mesh, material, axes, offset)
        self._lifted_images: list = []
        self._selection = None

    def do(self, scene) -> None:
        self.snapshot = scene.mesh.capture_state()
        self._explode(scene)

    def _explode(self, scene, faces=None) -> None:
        """Everything Explode does but the snapshot: :class:`ExplodeGroupsCommand`
        runs it once per group under ONE snapshot. ``faces`` is its
        :class:`_FaceBoxes` of the loose mesh, so the merge of overlapping
        planes looks only at the faces near the group instead of at all."""
        from core.group import transformed_attrs
        from core.materials import effective_attrs
        m = scene.mesh
        g = self.group
        self.index = scene.groups.index(g)
        self._selection = set(scene.selection)
        P = getattr(g, "xform", None)
        paint = getattr(g, "material", None)

        def W(p):
            # Instance prototypes hold LOCAL coords — explode in world.
            return P.map(p) if P is not None else QVector3D(p)

        before = (list(m.faces) if m.faces else []) if faces is None else None
        added: list = []
        for f in g.mesh.faces:
            nf = m.add_face([W(v) for v in f.vertices],
                            [[W(v) for v in h] for h in f.holes] or None)
            added.append(nf)
            # What the face showed inside is what it keeps outside: its own
            # paint, or — a default face — the group's on BOTH sides
            # (issue #47: the back used to fall back to default).
            drawn = effective_attrs(dict(f.attrs or {}), paint)
            if P is not None:
                # The face lands in world coordinates, but its texture's
                # world→UV map is anchored to the prototype's local frame:
                # re-fit it through the placement, or the texture stays
                # behind at the local origin and reads as lost — the
                # copied-and-pasted group that is then ungrouped (#1278).
                drawn = transformed_attrs(drawn, P)
            for key, val in drawn.items():
                nf.attrs[key] = dict(val) if isinstance(val, dict) else val
        ends: list = []
        for e in g.mesh.edges:
            v0, v1 = m.vertex_at(W(e.a)), m.vertex_at(W(e.b))
            if v0 is None or v1 is None or m.find_edge(v0, v1) is None:
                k = m.add_edge(W(e.a), W(e.b))
                v0, v1 = k.v0, k.v1
            ends += (v0, v1)
        # Edge flags travel back out of the group (the mirror of
        # MakeGroupCommand): an exploded cylinder must stay smooth, its rims
        # keep selecting as whole curves, and a hidden edge stay hidden.
        for e in g.mesh.edges:
            if edge_is_plain(e):
                continue
            v0, v1 = m.vertex_at(W(e.a)), m.vertex_at(W(e.b))
            k = (m.find_edge(v0, v1)
                 if v0 is not None and v1 is not None else None)
            if k is not None:
                stamp_edge_flags(k, edge_flags(e))
        if faces is None or not faces.curves_settled or _touches_curve(
                ends, added):
            m.resplit_curves()
            if faces is not None:
                # Every curve is one contour now, and stays so until lines
                # meet one of its vertices or bring a curve along: until
                # then the re-partition finds nothing to change — a pass
                # over every line of the model per group.
                faces.curves_settled = True
        # A face that lands on faces already there merges with them, as a
        # pasted one does (#73): two boxes that touch share ONE wall instead
        # of two coincident faces (issue #721).
        _merge_overlapping_planes(scene, before, added, index=faces)

        # The nested objects come out one level up, whole: their placement
        # composes with the parent's (a shared prototype is never touched),
        # and an unpainted child takes the parent's paint, as its default
        # faces were already drawn with it.
        kids = list(getattr(g, "children", None) or [])
        self._lifted = [(c, c.xform, c.mesh, c.material, c.axes,
                         c.explode_offset) for c in kids]
        for c in kids:
            # Free of its component, a part keeps where an exploded view put
            # it; there is no longer anything to reassemble it into.
            c.explode_offset = None
            if P is not None:
                if c.xform is not None:
                    c.xform = P * c.xform
                else:
                    from core.group import carry_axes, transformed_mesh
                    c.mesh = transformed_mesh(c.mesh, P)
                    carry_axes(c, P)          # its axes come out with it
            if c.material is None and paint:
                c.material = {k: (dict(v) if isinstance(v, dict) else v)
                              for k, v in paint.items()}
        self._lifted_images = [
            image.transformed(P) if P is not None else image.copy()
            for image in (getattr(g, "images", None) or ())]
        scene.image_planes.extend(self._lifted_images)
        scene.groups.remove(g)
        scene.groups[self.index:self.index] = kids
        scene.selection.discard(g)
        if kids:
            scene.selection = set(kids)   # select what came out
        elif self._lifted_images:
            scene.selection = set(self._lifted_images)
        scene.version += 1

    def undo(self, scene) -> None:
        self._put_back(scene, restore_mesh=True)
        if self._selection is not None:
            scene.selection = set(self._selection)
        scene.version += 1

    def _put_back(self, scene, *, restore_mesh: bool) -> None:
        for image in self._lifted_images:
            if image in scene.image_planes:
                scene.image_planes.remove(image)
        for c, xform, mesh, material, axes, offset in self._lifted:
            if c in scene.groups:
                scene.groups.remove(c)
            c.xform, c.mesh, c.material, c.axes = xform, mesh, material, axes
            c.explode_offset = offset
        if restore_mesh:
            scene.mesh.restore_state(self.snapshot)
        scene.groups.insert(self.index, self.group)


class ExplodeGroupsCommand(Command):
    """Explode every group of a selection as ONE step: each group in turn
    exactly as :class:`ExplodeGroupCommand` explodes it — in the same
    order, welding to and merging with what the ones before it left — but
    under a single snapshot of the loose mesh, and with the merge of
    overlapping planes looking only at the faces near each group. One
    command per group copied the whole mesh twice per group and boxed every
    loose face once per group: 400 boxes took 5 s, 1 000 half a minute.

    ``each_step`` (set by :class:`GroupInContextCommand`) runs after every
    group, as the end of a command used to."""

    def __init__(self, groups) -> None:
        self.groups = list(groups)
        self.snapshot: Optional[dict] = None
        self._parts: list = []
        self._selection = None
        self.each_step = None

    @property
    def group(self):
        return self.groups[0] if self.groups else None

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        self.snapshot = (_rollback_snapshot if _rollback_snapshot is not None
                         else scene.mesh.capture_state())
        self._selection = set(scene.selection)
        self._parts = []
        # Thousands of faces, lines and lists made and none freed: the
        # cycle collector's passes over the whole model find nothing (as in
        # Mesh.capture_state) and grew with every group.
        paused = gc.isenabled()
        if paused:
            gc.disable()
        try:
            self._explode_all(scene)
        finally:
            if paused:
                gc.enable()
        scene.version += 1

    def _explode_all(self, scene) -> None:
        faces = _FaceBoxes(scene.mesh)
        for g in self.groups:
            if g not in scene.groups:
                # A command of its own failed here, at ``groups.index``,
                # before touching anything — and the failure cleared the
                # selection. The rest went on.
                scene.selection.clear()
                continue
            part = ExplodeGroupCommand(g)
            part._explode(scene, faces)
            self._parts.append(part)
            if self.each_step is not None:
                self.each_step()

    def undo(self, scene) -> None:
        for part in reversed(self._parts):
            part._put_back(scene, restore_mesh=False)
        scene.mesh.restore_state(self.snapshot)
        if self._selection is not None:
            scene.selection = set(self._selection)
        scene.version += 1


def _touches_curve(ends, added) -> bool:
    """Whether a curve edge stands at any vertex an explode just used:
    the ends of the group's lines and the corners of its faces."""
    for v in ends:
        for k in v.edges:
            if k.curve is not None:
                return True
    for f in added:
        for loop in (f.loop, *f.hole_loops):
            for v in loop:
                for k in v.edges:
                    if k.curve is not None:
                        return True
    return False


class _FaceBoxes:
    """The box of every face of a mesh, kept up to date along a run of
    explodes: a face's box is taken once, when the face appears, instead of
    once per group. ``near`` gives the faces whose box comes within reach
    of a box, in the mesh's order — the order the merge went through them —
    each with its box.

    Only faces are added and removed meanwhile (``add_face``, the plane
    rebuild) and no vertex moves; none has its loop changed in place, so a
    box taken once stays true. ``near`` pads its reach well past the
    merge's tolerance, and the merge runs its own tests on what it gets."""

    _PAD = 1e-3
    #: Faces from which a grid pays (below, one pass over all is cheaper).
    _GRID_FROM = 2048
    #: Cells a box may span and still be filed or asked by cell.
    _MAX_CELLS = 64

    def __init__(self, mesh) -> None:
        import numpy as np
        self.mesh = mesh
        self.faces: list = []
        self.rows: dict = {}
        self.lo = np.empty((0, 3))
        self.hi = np.empty((0, 3))
        self.alive = np.empty(0, dtype=bool)
        self.count = 0
        #: Set once the run has re-partitioned the curves (see _explode).
        self.curves_settled = False
        # A grid of cells over the boxes, sized after the boxes asked about,
        # once there are enough faces for a pass over all to cost: the
        # cell → rows lists, the rows too big to file by cell, the cell.
        self._grid = None
        self._big: list = []
        self._cell = 1.0
        self._asked: list = []
        self._regrid_at = self._GRID_FROM
        self.add(mesh.faces)

    @staticmethod
    def box(f):
        ps = f.vertices
        xs = [p.x() for p in ps]
        ys = [p.y() for p in ps]
        zs = [p.z() for p in ps]
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    def add(self, faces) -> None:
        import numpy as np
        faces = [f for f in faces if id(f) not in self.rows]
        if not faces:
            return
        need = self.count + len(faces)
        if need > len(self.alive):
            cap = max(need, 2 * len(self.alive), 64)
            for name in ("lo", "hi"):
                grown = np.empty((cap, 3))
                grown[:self.count] = getattr(self, name)[:self.count]
                setattr(self, name, grown)
            alive = np.zeros(cap, dtype=bool)
            alive[:self.count] = self.alive[:self.count]
            self.alive = alive
        for f in faces:
            lo, hi = self.box(f)
            i = self.count
            self.lo[i] = lo
            self.hi[i] = hi
            self.alive[i] = True
            self.rows[id(f)] = i
            self.faces.append(f)
            self.count += 1
            if self._grid is not None:
                self._file(i, lo, hi)

    def _cells(self, lo, hi):
        """The cell ranges a box spans, or None past ``_MAX_CELLS``."""
        import math
        c = self._cell
        rng = [range(math.floor(lo[k] / c), math.floor(hi[k] / c) + 1)
               for k in range(3)]
        if len(rng[0]) * len(rng[1]) * len(rng[2]) > self._MAX_CELLS:
            return None
        return rng

    def _file(self, i, lo, hi) -> None:
        rng = self._cells(lo, hi)
        if rng is None:
            self._big.append(i)
            return
        grid = self._grid
        for x in rng[0]:
            for y in rng[1]:
                for z in rng[2]:
                    grid.setdefault((x, y, z), []).append(i)

    def _regrid(self) -> None:
        """File every face again in cells the size of the boxes asked about
        so far (their median largest side): a box asked spans a cell or
        two, whatever the model's units."""
        asked = sorted(self._asked)
        self._cell = max(asked[len(asked) // 2], 1e-3) if asked else 1.0
        self._grid, self._big = {}, []
        lo, hi = self.lo[:self.count].tolist(), self.hi[:self.count].tolist()
        for i in range(self.count):
            if self.alive[i]:
                self._file(i, lo[i], hi[i])
        self._regrid_at = 4 * self.count

    def near(self, glo, ghi, tol) -> list:
        import numpy as np
        n = self.count
        if not n:
            return []
        reach = tol + self._PAD
        qlo = [v - reach for v in glo]
        qhi = [v + reach for v in ghi]
        self._asked.append(max(b - a for a, b in zip(qlo, qhi)))
        if n >= self._regrid_at:
            self._regrid()
        rng = self._cells(qlo, qhi) if self._grid is not None else None
        if rng is None:
            # No grid yet, or a box too big to ask by cell: every face.
            rows = np.arange(n)
        else:
            grid = self._grid
            found = set(self._big)
            for x in rng[0]:
                for y in rng[1]:
                    for z in rng[2]:
                        found.update(grid.get((x, y, z), ()))
            rows = np.array(sorted(found), dtype=np.int64)
        hit = (self.alive[rows]
               & (self.lo[rows] <= np.asarray(qhi)).all(axis=1)
               & (np.asarray(qlo) <= self.hi[rows]).all(axis=1))
        faces, lo, hi = self.faces, self.lo, self.hi
        rows = rows[hit]
        los = lo[rows].tolist()
        his = hi[rows].tolist()
        return [(faces[i], tuple(a), tuple(b))
                for i, a, b in zip(rows.tolist(), los, his)]

    def sync(self, added, rebuilt) -> None:
        """After a group's merge: its faces join. ``rebuilt`` is the faces
        the plane rebuild was given — it took every one of them away — and
        what it made in their place stands at the end of the mesh's list,
        after the group's own: the faces from the end back to the first
        one already held."""
        if not rebuilt:
            self.add(added)
            return
        rows, alive = self.rows, self.alive
        for f in rebuilt:
            i = rows.get(id(f))
            if i is not None:
                alive[i] = False
        tail = []
        for f in reversed(self.mesh.faces):
            i = rows.get(id(f))
            if i is not None and alive[i]:
                break
            tail.append(f)
        tail.reverse()
        self.add(tail)



def _merge_overlapping_planes(scene, before, added, *, on_rebuild=None,
                              index=None) -> int:
    """Rebuild, plane by plane, where faces just ``added`` to the mesh
    overlap faces it already had (``before``): each region of the plane
    ends up covered by ONE face, as when a face is drawn or pasted there
    (:class:`RebuildPlaneFacesCommand`, scoped to the faces involved).
    Faces that only share an edge or a corner are left alone, and so is
    every plane no older face overlaps. Runs inside a command that already
    holds a snapshot of the mesh, so it takes none. Returns how many planes
    were rebuilt. ``on_rebuild`` lets a caller take its snapshot lazily,
    immediately before the first mutation, only if a rebuild is needed.

    ``index`` (a :class:`_FaceBoxes` of the mesh as it was before ``added``;
    ``before`` is then not used) stands for «every face already there»:
    only the faces it finds near the added ones are looked at, in the same
    order, and it takes in what the merge leaves.
    """
    if index is not None:
        given: list = []
        rebuilt = _merge_planes(scene, None, added, on_rebuild, index, given)
        index.sync(added, given)
        return rebuilt
    return _merge_planes(scene, before, added, on_rebuild, None, None)


def _match_near(near, new, glo, ghi, tol, planes, unit_normal) -> None:
    """The pairing loop of :func:`_merge_planes` over the faces a
    :class:`_FaceBoxes` found near the added ones — the same tests in the
    same order, with the box overlap of one old face against all the new
    ones taken at once (a group of a thousand faces made it a million
    calls), and membership kept by identity sets."""
    import numpy as np
    nlo = np.array([e[2] for e in new], dtype=np.float64)
    nhi = np.array([e[3] for e in new], dtype=np.float64)
    nflat = np.abs(nhi - nlo) < tol
    nhi_t = nhi - tol
    members: dict = {}         # id(entry) → (ids of its old, of its new)
    for f, lo, hi in near:
        if not all(lo[i] <= ghi[i] + tol and glo[i] <= hi[i] + tol
                   for i in range(3)):
            continue
        alo = np.asarray(lo)
        ahi = np.asarray(hi)
        hit = (((alo < nhi_t) & (nlo < ahi - tol))
               | ((np.abs(ahi - alo) < tol) & nflat)).all(axis=1)
        n = None
        for j in np.flatnonzero(hit).tolist():
            nf, nn, _nlo, _nhi = new[j]
            if n is None:
                n = unit_normal(f)
                if n is None:
                    break
            if abs(QVector3D.dotProduct(n, nn)) < 1.0 - 1e-6:
                continue
            o = nf.vertices[0]
            if any(abs(QVector3D.dotProduct(p - o, nn)) > tol
                   for p in f.vertices):
                continue
            for entry in planes:
                if (abs(QVector3D.dotProduct(entry[1], nn)) > 1.0 - 1e-6
                        and abs(QVector3D.dotProduct(o - entry[0],
                                                     entry[1])) < tol):
                    break
            else:
                entry = [QVector3D(o), QVector3D(nn), [], []]
                planes.append(entry)
            olds, news = members.setdefault(id(entry), (set(), set()))
            if id(f) not in olds:
                olds.add(id(f))
                entry[2].append(f)
            if id(nf) not in news:
                news.add(id(nf))
                entry[3].append(nf)


def _merge_planes(scene, before, added, on_rebuild, index, given) -> int:
    if index is None and not before or not added:
        return 0
    if index is not None and not index.count:
        return 0
    mesh = scene.mesh
    tol = RebuildPlaneFacesCommand._TOL
    if index is None:
        live = set(map(id, mesh.faces))
        added = [f for f in added if id(f) in live]
    else:
        # Every face the index holds alive is in the mesh, and the added
        # ones were just put there: nothing to weed out.
        live = None
    if not added:
        return 0

    def box(f):
        ps = f.vertices
        xs = [p.x() for p in ps]
        ys = [p.y() for p in ps]
        zs = [p.z() for p in ps]
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    def unit_normal(f):
        n = f._newell()
        length = n.length()
        return n / length if length > 1e-9 else None

    def overlap(alo, ahi, blo, bhi) -> bool:
        # The _plane_merges test of Paste: the boxes overlap with some area
        # along each axis, or are both flat along it.
        return all(alo[i] < bhi[i] - tol and blo[i] < ahi[i] - tol
                   or abs(ahi[i] - alo[i]) < tol and abs(bhi[i] - blo[i]) < tol
                   for i in range(3))

    new = []
    glo = [float("inf")] * 3
    ghi = [float("-inf")] * 3
    for f in added:
        n = unit_normal(f)
        if n is None:
            continue
        lo, hi = box(f)
        new.append((f, n, lo, hi))
        glo = [min(a, b) for a, b in zip(glo, lo)]
        ghi = [max(a, b) for a, b in zip(ghi, hi)]
    if not new:
        return 0
    added_ids = set(map(id, added))
    planes: list = []          # [origin, normal, [old faces], [new faces]]
    if index is not None:
        _match_near(index.near(glo, ghi, tol), new, glo, ghi, tol, planes,
                    unit_normal)
        before = ()
    for f in before:
        if (live is not None and id(f) not in live) or id(f) in added_ids:
            continue
        lo, hi = box(f)
        if not all(lo[i] <= ghi[i] + tol and glo[i] <= hi[i] + tol
                   for i in range(3)):
            continue
        n = None
        for nf, nn, nlo, nhi in new:
            if not overlap(lo, hi, nlo, nhi):
                continue
            if n is None:
                n = unit_normal(f)
                if n is None:
                    break
            if abs(QVector3D.dotProduct(n, nn)) < 1.0 - 1e-6:
                continue
            o = nf.vertices[0]
            if any(abs(QVector3D.dotProduct(p - o, nn)) > tol
                   for p in f.vertices):
                continue
            for entry in planes:
                if (abs(QVector3D.dotProduct(entry[1], nn)) > 1.0 - 1e-6
                        and abs(QVector3D.dotProduct(o - entry[0],
                                                     entry[1])) < tol):
                    break
            else:
                entry = [QVector3D(o), QVector3D(nn), [], []]
                planes.append(entry)
            if f not in entry[2]:
                entry[2].append(f)
            if nf not in entry[3]:
                entry[3].append(nf)
    if not planes:
        return 0
    if on_rebuild is not None:
        on_rebuild()
    keep = set(scene.selection)
    for origin, n, old_faces, new_faces in planes:
        # The new faces on that plane that overlap NO older face stay as
        # they are; the rest rebuild with the older faces they cover.
        cmd = RebuildPlaneFacesCommand(origin, n,
                                       faces=old_faces + new_faces)
        cmd.take_snapshot = False
        cmd.do(scene)
        if given is not None:
            given += old_faces + new_faces
    if any(isinstance(s, (Face, Edge)) for s in keep):
        live = set(map(id, mesh.faces))
        live_e = set(map(id, mesh.edges))
        scene.selection = {
            s for s in keep if not isinstance(s, (Face, Edge))
            or id(s) in (live if isinstance(s, Face) else live_e)}
    else:
        scene.selection = set(keep)
    return len(planes)


class RenameGroupCommand(Command):
    """Give a group, component or part a new name (the Parts tray's edit)."""

    def __init__(self, group: Group, name: str) -> None:
        self.group = group
        self.name = name
        self.old: Optional[str] = None
        self._pinned: list = []

    def do(self, scene) -> None:
        self.old = self.group.name
        self._pinned = []
        if (getattr(self.group, "is_component", lambda: False)()
                and not getattr(self.group, "definition", None)):
            # Naming ONE copy of a component that never had a definition
            # name apart (#199): the old name stays the definition's, for
            # every copy, so the others keep reading «Puerta» and this one
            # becomes «Puerta izquierda» OF «Puerta».
            from core.purge import iter_groups
            mesh = self.group.mesh
            sharing = [g for g in iter_groups(getattr(scene, "groups", None))
                       if g.mesh is mesh and g.is_component()]
            sharing += [t for t in getattr(scene, "kept_components", None)
                        or () if t.mesh is mesh]
            if self.group not in sharing:
                sharing.append(self.group)
            for g in sharing:
                if not getattr(g, "definition", None) and self.old:
                    g.definition = self.old
                    self._pinned.append(g)
        self.group.name = self.name
        scene.version += 1

    def undo(self, scene) -> None:
        self.group.name = self.old
        for g in self._pinned:
            g.definition = None
        self._pinned = []
        scene.version += 1


class RenameDefinitionCommand(Command):
    """Give a component's DEFINITION a new name (issue #199): every copy in
    ``targets`` — the ones sharing it, placed, nested or kept — takes it,
    and a copy that only wore the old one (not named on its own) takes it
    as its name too. «Puerta izquierda» stays «Puerta izquierda»."""

    def __init__(self, targets, name: str) -> None:
        self.targets = list(targets)
        self.name = name
        self._before: list = []

    def do(self, scene) -> None:
        from core.group import has_own_name
        self._before = [(g.name, getattr(g, "definition", None))
                        for g in self.targets]
        for g in self.targets:
            if not has_own_name(g):
                g.name = self.name
            g.definition = self.name
        scene.version += 1

    def undo(self, scene) -> None:
        for g, (name, definition) in zip(self.targets, self._before):
            g.name = name
            g.definition = definition
        scene.version += 1


class ExplodeViewCommand(Command):
    """Pull a component's parts apart to ``factor`` along ``mode`` — or put
    them back with ``factor=0`` (see :mod:`core.explode`)."""

    def __init__(self, container: Group, factor: float,
                 mode: str = "outward") -> None:
        self.container = container
        self.factor = factor
        self.mode = mode
        self.before = None

    def do(self, scene) -> None:
        from core import explode
        self.before = explode.snapshot(self.container)
        explode.apply_explode(self.container, self.factor, self.mode)
        scene.version += 1

    def undo(self, scene) -> None:
        from core import explode
        explode.restore(self.container, self.before)
        scene.version += 1


class SplitIntoPiecesCommand(Command):
    """Replace what ``group`` holds with ``pieces`` (from
    :func:`core.pieces.split_into_pieces`): the same geometry, now one child
    group per physical piece. The group stays the object the user placed —
    same matrix, name, layer and paint — so it moves, copies and exports as
    before, and Explode sets the pieces free. Undo puts the old contents
    back untouched (the split only ever built new meshes)."""

    def __init__(self, group: Group, pieces: list) -> None:
        self.group = group
        self.pieces = list(pieces)
        self.before: Optional[tuple] = None

    def do(self, scene) -> None:
        g = self.group
        self.before = (g.mesh, list(g.children), g.xform, g.exploded)
        from core.mesh import Mesh
        g.mesh = Mesh()
        g.adopt(self.pieces)
        # The pieces are cut from the geometry as it stands, so they ARE
        # assembled in their new arrangement: nothing left to take back.
        g.exploded = None
        scene.version += 1

    def undo(self, scene) -> None:
        g = self.group
        g.mesh, g.children, g.xform, g.exploded = self.before
        scene.version += 1


class MoveGroupCommand(Command):
    """Translate a whole group by ``delta`` (every vertex of its mesh). Because
    the group is isolated, this never drags the rest of the model."""

    keeps_paint = True

    def __init__(self, group: Group, delta: QVector3D) -> None:
        self.group = group
        self.delta = QVector3D(delta)

    def _shift(self, scene, delta) -> None:
        if getattr(self.group, "xform", None) is not None:
            # Component instance: compose into the transform — O(1), and the
            # shared prototype mesh (siblings!) is never touched.
            from PySide6.QtGui import QMatrix4x4
            t = QMatrix4x4()
            t.translate(delta)
            self.group.xform = t * self.group.xform
        else:
            from core.group import _remap_uvws
            from PySide6.QtGui import QMatrix4x4
            for v in list(self.group.mesh.vertices):
                self.group.mesh.move_vertex(v, delta)
            t = QMatrix4x4()
            t.translate(delta)
            _remap_uvws(self.group.mesh, t)   # the texture travels along
            from core.group import carry_axes
            carry_axes(self.group, t)         # and its axes (#44)
        scene.version += 1

    def do(self, scene) -> None:
        self._shift(scene, self.delta)

    def undo(self, scene) -> None:
        self._shift(scene, -self.delta)


def placement_is_identity(xform, tol: float = 1e-6) -> bool:
    """True when a placement neither turns nor moves anything (within
    ``tol``) — straightening it would be a silent no-op."""
    if xform is None:
        return True
    from PySide6.QtGui import QMatrix4x4
    ident = QMatrix4x4()
    return all(abs(xform(r, c) - ident(r, c)) <= tol
               for r in range(4) for c in range(4))


def placement_rotation_deg(xform) -> float:
    """Turn about Z (degrees, counter-clockwise seen from above) of a rigid
    placement; raises ``ValueError`` when the placement tilts or scales —
    there is no north angle for those."""
    import math
    c0, c1, c2 = xform.column(0), xform.column(1), xform.column(2)
    if (abs(c2.x()) > 1e-6 or abs(c2.y()) > 1e-6 or abs(c2.z() - 1.0) > 1e-6
            or abs(c0.z()) > 1e-6 or abs(c1.z()) > 1e-6):
        raise ValueError("the model is tilted (its Z axis is not vertical)")
    sx = math.hypot(c0.x(), c0.y())
    sy = math.hypot(c1.x(), c1.y())
    if abs(sx - 1.0) > 1e-4 or abs(sy - 1.0) > 1e-4:
        raise ValueError("the model is scaled")
    return math.degrees(math.atan2(c0.y(), c0.x()))


class StraightenModelCommand(Command):
    """Put a model that was turned and dragged onto its site back on its
    own axes, and turn the MAP under it instead (a north angle).

    ``group`` is the placed model: a top-level instance whose ``xform`` is a
    turn about Z plus a translation. The command applies the inverse of that
    placement to EVERYTHING in the scene — every group, loose geometry,
    annotations, guides, section planes, geo data, saved views, sheet
    frames and anchored cotas — so the group's placement becomes identity
    and nothing moves relative to anything else; then it re-anchors the
    datum so the base map, terrain and imports stay where they were under
    the model: the anchor becomes the group's origin and the north angle
    grows by the group's turn. Front/right/top views, axis locks and the
    rectangle tool are square to the model again.

    The vertical part of the placement is dropped: the model returns to
    the heights it was drawn at and the map keeps z = 0 (the reference
    plane) — the only place a flat map can be.
    """

    def __init__(self, group: Group) -> None:
        self.group = group
        self.degrees: float = 0.0
        self._placement = None          # the group's xform before do()
        self._old_datum = None
        self._new_datum = None
        self._snaps: dict = {}          # id(mesh) → (before, after)
        self._terrain = None

    def do(self, scene) -> None:
        if self.group not in scene.groups or self.group.xform is None:
            raise ValueError("pick a placed component at the top level")
        datum = getattr(scene, "georef", None)
        if datum is None:
            raise ValueError("the scene has no location yet")
        if self._placement is None:
            from PySide6.QtGui import QMatrix4x4
            from georef.datum import SceneDatum
            self.degrees = placement_rotation_deg(self.group.xform)
            self._placement = QMatrix4x4(self.group.xform)
            self._old_datum = datum
            t = self._placement.column(3)
            lat, lon, _ = datum.local_to_geodetic(QVector3D(t.x(), t.y(), 0.0))
            self._new_datum = SceneDatum(lat, lon, alt=datum.alt,
                                         north=datum.north + self.degrees)
        w, ok = self._placement.inverted()
        if not ok:
            raise ValueError("the placement is not invertible")
        self._apply(scene, w, -self.degrees, redo=True)
        from PySide6.QtGui import QMatrix4x4
        self.group.xform = QMatrix4x4()     # exactly on its axes, no float dust
        scene.georef = self._new_datum
        self._terrain = getattr(scene, "terrain", None)
        scene.terrain = None            # display-only; rebuilt from the datum

    def undo(self, scene) -> None:
        self._apply(scene, self._placement, self.degrees, redo=False)
        from PySide6.QtGui import QMatrix4x4
        self.group.xform = QMatrix4x4(self._placement)
        scene.georef = self._old_datum
        scene.terrain = self._terrain

    # ---- The rigid transform -----------------------------------------------
    def _apply(self, scene, m, turn_deg: float, redo: bool) -> None:
        """Move everything by the rigid ``m`` (``turn_deg`` is its turn about
        Z, for the cameras)."""
        import math

        def pt(v):
            return m.map(QVector3D(*v) if isinstance(v, (list, tuple))
                         else QVector3D(v))

        def vec(v):
            return m.mapVector(QVector3D(v))

        for g in scene.groups:
            if g.xform is not None:          # instances compose — O(1)
                g.xform = m * g.xform
            else:
                self._transform_mesh(g.mesh, m, redo)
        self._transform_mesh(scene.mesh, m, redo)
        for d in scene.dimensions:
            d.set_ends([pt(p) for p in d.end_points()])
            d.offset = vec(d.offset)
        for t in scene.text_labels:
            t.anchor, t.offset = pt(t.anchor), vec(t.offset)
        for gd in scene.guides:
            gd.point = pt(gd.point)
            if getattr(gd, "direction", None) is not None:
                gd.direction = vec(gd.direction)
        for sp in scene.section_planes:
            sp.point, sp.normal = pt(sp.point), vec(sp.normal)
        for im in scene.image_planes:
            im.origin, im.u, im.v = pt(im.origin), vec(im.u), vec(im.v)
        for gp in scene.geo_paths:
            gp.points = [pt(q) for q in gp.points]
            if getattr(gp, "_surface_tris", None) is not None:
                gp._surface_tris = None
        for gpt in scene.geo_points:
            gpt.position = pt(gpt.position)
        turn = math.radians(turn_deg)
        for sv in scene.saved_views:
            q = pt(sv.target)
            sv.target = (q.x(), q.y(), q.z())
            sv.yaw = sv.yaw + turn
        for comp in scene.compositions:
            for it in comp.all_items():
                for attr in ("a_world", "b_world"):
                    w = getattr(it, attr, None)
                    if w:
                        q = pt(w)
                        setattr(it, attr, [q.x(), q.y(), q.z()])
                ct = getattr(it, "cam_target", None)
                if ct:
                    q = pt(ct)
                    it.cam_target = [q.x(), q.y(), q.z()]
                    if getattr(it, "cam_yaw", None) is not None:
                        it.cam_yaw = it.cam_yaw + turn
        scene.version += 1

    def _transform_mesh(self, mesh, m, redo: bool) -> None:
        """Classic (world-coordinate) meshes: move the vertices the first
        time, snapshot both states, and replay the snapshots after that so
        undo/redo are exact."""
        from core.group import _remap_uvws
        if not mesh.vertices:
            return
        snap = self._snaps.get(id(mesh))
        if snap is not None:
            mesh.restore_state(snap[1] if redo else snap[0])
            return
        before = mesh.capture_state()
        for v in list(mesh.vertices):
            mesh.move_vertex(v, m.map(v.position) - v.position)
        _remap_uvws(mesh, m)
        self._snaps[id(mesh)] = (before, mesh.capture_state())


def group_owner_list(scene, group):
    """The list ``group`` lives in: ``scene.groups`` at the root, or the
    ``children`` of the container that owns it, however deep. ``None`` when
    the group is not in the scene at all."""
    if group in scene.groups:
        return scene.groups
    from core.group import iter_placements
    for top in scene.groups:
        for pg, _m in iter_placements(top):
            kids = getattr(pg, "children", None)
            if kids and group in kids:
                return kids
    return None


class DeleteGroupCommand(Command):
    """Remove a whole group (and its geometry) from the scene; undo restores it
    at its original position in the list.

    The list may be a container's ``children``: inside a component, Delete
    on one of its parts used to look for it in ``scene.groups`` and fail —
    rolled back, nothing on screen, «quiero eliminar, tampoco puedo»
    (Marco, 2026-09-11, a fountain inside an imported component)."""

    keeps_groups = True

    def __init__(self, group: Group) -> None:
        self.group = group
        self.index: Optional[int] = None
        self._owner: Optional[list] = None

    def do(self, scene) -> None:
        owner = group_owner_list(scene, self.group)
        if owner is None:
            raise ValueError("group is not in the scene")
        self._owner = owner
        self.index = owner.index(self.group)
        owner.remove(self.group)
        scene.selection.discard(self.group)
        # Deleting a group is the moment the user expects the loose mesh to
        # be the loose mesh again: whatever left a vertex with nothing on it
        # — a grouping, an operation that removed geometry without sweeping —
        # no edge draws it, no face holds it, and the position registry still
        # hands it to whatever is drawn there next. It is not part of the
        # group being removed (its own mesh travels with it, undo restores it
        # whole), so sweeping it here cannot lose anything the user can see
        # or undo back to.
        scene.mesh.purge_debris()
        scene.version += 1

    def undo(self, scene) -> None:
        owner = self._owner if self._owner is not None else scene.groups
        owner.insert(min(self.index or 0, len(owner)), self.group)
        scene.version += 1


class HealOverlapsCommand(Command):
    """Remove redundant 'mother' faces left overlapping their own subdivisions
    (a draw/delete can leave the big enclosing face on top). Snapshot undo."""

    def __init__(self) -> None:
        self.snapshot: Optional[dict] = None
        self.healed = 0

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        self.snapshot = (scene.mesh.capture_state()
                         if _rollback_snapshot is None else _rollback_snapshot)
        # partial defaults to auto: the aggressive pass runs only on a flat plan.
        # Orientation is not this command's business (Orient Faces is).
        removed = heal_overlapping_faces(
            scene.mesh, footprint=winding_footprint(scene.mesh))
        self.healed = len(removed)
        for f in removed:
            scene.selection.discard(f)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


_IN_TRI_SLACK = 1e-7


def _point_in_tri(p: QVector3D, t0: QVector3D, t1: QVector3D,
                  t2: QVector3D) -> bool:
    """Coplanar point-in-triangle via consistent cross-product orientation.

    Measured as distances (``_IN_TRI_SLACK`` metres outside an edge still
    counts), and a sliver -- three nearly collinear corners, as a face whose
    side was split on a straight border triangulates -- contains nothing.
    The raw ``c·n > -1e-9`` test scaled with the triangle's area squared: a
    sliver's tiny normal let every point through, and a 3 mm disc on the
    border of a courtyard "covered" the 548 m² courtyard 8 m away.
    """
    n = QVector3D.crossProduct(t1 - t0, t2 - t0)
    nl = n.length()
    longest = max((t1 - t0).lengthSquared(), (t2 - t1).lengthSquared(),
                  (t0 - t2).lengthSquared())
    if nl < 1e-12 or nl < 1e-9 * longest:
        return False
    for a, b in ((t0, t1), (t1, t2), (t2, t0)):
        c = QVector3D.crossProduct(b - a, p - a)
        side = (b - a).length()
        if side > 0 and QVector3D.dotProduct(c, n) / (nl * side) \
                < -_IN_TRI_SLACK:
            return False
    return True


def _segment_grid(segments):
    """A lookup ``near(p)`` giving, in ascending order, the indices of the
    ``segments`` (``(QVector3D, QVector3D)`` pairs) that ``p`` can lie on
    under ``_point_on_seg_incl``.

    The rebuild re-stamped curve flags by testing every new edge against
    every flagged one: 167 M tests, 218 s, on an exploded DWG plan (#491).
    Each segment goes in the cells of its box padded past the test's reach
    (its ``t`` slack scales with length); the cell size grows until the boxes
    cover at most a few cells each, so a long wall cannot flood the grid."""
    import math
    if not segments:
        return lambda p: ()
    boxes = []
    for a, b in segments:
        pad = 4e-4 * (1.0 + (b - a).length()) + 4e-4
        boxes.append((min(a.x(), b.x()) - pad, min(a.y(), b.y()) - pad,
                      min(a.z(), b.z()) - pad, max(a.x(), b.x()) + pad,
                      max(a.y(), b.y()) + pad, max(a.z(), b.z()) + pad))
    ext = sorted(max(bx[3] - bx[0], bx[4] - bx[1], bx[5] - bx[2])
                 for bx in boxes)
    size = ext[len(ext) // 2]

    def span(lo, hi):
        return math.floor(hi / size) - math.floor(lo / size) + 1

    while sum(span(bx[0], bx[3]) * span(bx[1], bx[4]) * span(bx[2], bx[5])
              for bx in boxes) > 8 * len(boxes):
        size *= 2.0
    cells: dict = {}
    for i, (x0, y0, z0, x1, y1, z1) in enumerate(boxes):
        for cx in range(math.floor(x0 / size), math.floor(x1 / size) + 1):
            for cy in range(math.floor(y0 / size), math.floor(y1 / size) + 1):
                for cz in range(math.floor(z0 / size),
                                math.floor(z1 / size) + 1):
                    cells.setdefault((cx, cy, cz), []).append(i)

    def near(p):
        return cells.get((math.floor(p.x() / size), math.floor(p.y() / size),
                          math.floor(p.z() / size)), ())
    return near


def _welded_loop(mesh, loop):
    """``loop`` with the corners the mesh welds into one merged, or ``None``
    if fewer than three are left -- see the weld note in
    :meth:`RebuildPlanarFacesCommand.do`."""
    out = []
    for p in loop:
        v = mesh.vertex(p)
        if not out or v is not out[-1]:
            out.append(v)
    if len(out) > 1 and out[0] is out[-1]:
        out.pop()
    if len(out) < 3:
        return None
    return [v.position for v in out]


class RebuildPlanarFacesCommand(Command):
    """Rebuild the minimal faces of a flat drawing from its edge graph (a planar
    arrangement) — the deterministic, from-scratch replacement for the heuristic
    heal. Splits every crossing/overlap, drops dangling spurs, and recomputes the
    rooms and their holes exactly. Only runs on a single-plane mesh; 3D is left
    untouched (coplanar nesting there is legitimate). Snapshot undo."""

    def __init__(self) -> None:
        self.snapshot: Optional[dict] = None
        self.rebuilt = 0
        self.flat = True

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        from core.arrangement import coplanar_plane, planar_rebuild
        from core.topology import _point_on_seg_incl

        self.snapshot = (scene.mesh.capture_state()
                         if _rollback_snapshot is None else _rollback_snapshot)
        mesh = scene.mesh
        footprint = winding_footprint(mesh)
        if not mesh.edges:
            self.flat = False
            return
        # Every edge endpoint must share one plane; 3D models are left alone.
        verts = [v.position for v in mesh.vertices]
        plane = coplanar_plane(verts)
        if plane is None:
            self.flat = False
            return
        origin, normal = plane
        if mesh.faces:  # prefer a real face's normal for a stable orientation
            normal = mesh.faces[0].normal()
            origin = mesh.faces[0].vertices[0]
        segments = [(e.v0.position, e.v1.position) for e in mesh.edges]
        # Remember flagged edges and face attrs so the rebuild preserves them:
        # output edges are sub-segments of input ones (re-stamp by lie-on), and
        # output faces inherit attrs from the old face containing their interior.
        flagged = [(QVector3D(e.a), QVector3D(e.b), edge_flags(e))
                   for e in mesh.edges if not edge_is_plain(e)]
        old_attrs = [([tuple(t) for t in f.triangulate()], dict(f.attrs))
                     for f in mesh.faces if f.attrs]
        edges, faces = planar_rebuild(segments, origin, normal)

        near_flagged = _segment_grid([(fa, fb) for fa, fb, _ in flagged])

        scene.selection.clear()
        mesh.clear()
        for a, b in edges:
            if mesh.vertex(a) is mesh.vertex(b):
                # Shorter than the weld: the arrangement keys points on a
                # 0.1 mm grid, so two ends a hair apart across a cell line
                # stay two -- the mesh welds them into one. Raising here
                # rolled the whole draw back on an exploded DWG plan (#491).
                continue
            e = mesh.add_edge(a, b)
            for i in near_flagged(e.a):
                fa, fb, flags = flagged[i]
                if _point_on_seg_incl(e.a, fa, fb) and _point_on_seg_incl(e.b, fa, fb):
                    stamp_edge_flags(e, flags)
                    break
        for outer, holes in faces:
            outer = _welded_loop(mesh, outer)
            if outer is None:
                continue
            holes = [h for h in (_welded_loop(mesh, h) for h in holes) if h]
            f = mesh.add_face(outer, holes or None)
            if f is None or not old_attrs:
                continue
            tris = f.triangulate()
            if not tris:
                continue
            probe = (tris[0][0] + tris[0][1] + tris[0][2]) / 3.0
            for old_tris, attrs in old_attrs:
                if any(_point_in_tri(probe, t0, t1, t2)
                       for t0, t1, t2 in old_tris):
                    f.attrs.update(attrs)
                    break
        # Every region comes out facing ``normal`` (the first face's); each
        # takes back the way the face it lies in was facing — a lone arc
        # drawn on the plane turned every reversed face back otherwise.
        if footprint is not None:
            orient_coplanar_faces(mesh, footprint)
        mesh.resplit_curves()
        self.rebuilt = len(faces)
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


class RebuildPlaneFacesCommand(Command):
    """Rebuild the faces of ONE plane of a (possibly 3D) mesh from that plane's
    edge subgraph — the per-plane cousin of :class:`RebuildPlanarFacesCommand`.

    Needed because the whole-mesh flat gate goes dark as soon as ANY 3D
    geometry exists in the scene: two circles drawn on the ground next to a
    solid stacked as full overlapping discs instead of splitting into three
    areas. This command recomputes the arrangement of just the drawing plane
    and leaves the rest of the model untouched.

    Semantics: a minimal region keeps a face only if its interior was covered
    by an existing on-plane face (the freshly drawn loop's face, added by the
    tool before this command, provides coverage for the new regions). Uncovered
    regions stay empty — no resurrecting faces the user deleted. Winding and
    attrs inherit from the covering face. Reused edges and newly split pieces
    retain the source edges' flags, including soft/curve contours. Snapshot undo."""

    _TOL = 1e-4
    #: False when run inside a command that already snapshotted the mesh
    #: (Explode's merge of overlapping faces, #721).
    take_snapshot = True

    def __init__(self, origin: QVector3D, normal: QVector3D,
                 faces: Optional[Iterable] = None) -> None:
        self.origin = QVector3D(origin)
        # Normalised by hand: QVector3D.normalized() nulls anything shorter
        # than 1e-5, and a zero normal here means "rebuild the plane of
        # everything", which empties the mesh. See core/mesh.py Face.normal.
        n = QVector3D(normal)
        length = n.length()
        self.normal = n / length if length > 1e-9 else QVector3D()
        # Given faces: rebuild only them, from their own remaining edges --
        # the rest of the plane is not this edit's business (#356).
        self.faces = None if faces is None else list(faces)
        self.snapshot: Optional[dict] = None
        self.rebuilt = 0

    def _on_plane(self, p: QVector3D) -> bool:
        return abs(QVector3D.dotProduct(p - self.origin, self.normal)) < self._TOL

    def do(self, scene, *, _rollback_snapshot: dict | None = None) -> None:
        from core.arrangement import planar_rebuild
        from core.triangulate import triangulate
        from core.topology import _point_on_seg_incl

        if not self.take_snapshot:
            self.snapshot = None
        elif _rollback_snapshot is not None:
            self.snapshot = _rollback_snapshot
        else:
            self.snapshot = scene.mesh.capture_state()
        if self.normal.lengthSquared() < 0.5:
            # No plane, nothing to rebuild. _on_plane would otherwise say
            # yes to EVERY point and the arrangement would run over the
            # whole mesh — which is how a 3 mm² sliver erased 447 faces.
            return
        mesh = scene.mesh
        if self.faces is not None:
            live = set(map(id, mesh.faces))
            plane_faces = [f for f in self.faces if id(f) in live]
            plane_edges = []
            for f in plane_faces:
                for loop in (f.loop, *f.hole_loops):
                    for a, b in zip(loop, loop[1:] + loop[:1]):
                        e = mesh.find_edge(a, b)
                        if e is not None and e not in plane_edges:
                            plane_edges.append(e)
        else:
            plane_edges = [e for e in mesh.edges
                           if self._on_plane(e.a) and self._on_plane(e.b)]
        if not plane_edges:
            if self.faces is not None:
                for f in plane_faces:
                    mesh.remove_face(f)
            return
        if self.faces is None:
            plane_faces = [
                f for f in mesh.faces
                if all(self._on_plane(v.position) for v in f.loop)
                and all(self._on_plane(v.position)
                        for h in f.hole_loops for v in h)
            ]
        old = [([tuple(t) for t in f.triangulate()], f.normal(), dict(f.attrs))
               for f in plane_faces]
        # Box of each old face, so covering() only runs the triangle test on
        # the faces whose box can hold the probe. Testing every region
        # against every triangle of the plane was quadratic: a line or a
        # circle on a 30×30 grid took 5.6 s, 44 s on 50×50 (profile 28-11).
        # The pad dwarfs _point_in_tri's slack, and the candidates keep the
        # old order, so the first covering face is the same as before.
        import numpy as np
        old_lo = np.full((len(old), 3), np.inf)
        old_hi = np.full((len(old), 3), -np.inf)
        for i, (old_tris, _n, _a) in enumerate(old):
            if old_tris:
                pts = np.array([(p.x(), p.y(), p.z()) for t in old_tris
                                for p in t], dtype=np.float64)
                old_lo[i] = pts.min(axis=0) - 1e-4
                old_hi[i] = pts.max(axis=0) + 1e-4
        segments = [(QVector3D(e.a), QVector3D(e.b)) for e in plane_edges]
        # Copy/Explode can arrive without the drawing planner pre-splitting
        # crossings. Carry flags onto the arrangement's new sub-edges too.
        flagged = [(QVector3D(e.a), QVector3D(e.b), edge_flags(e))
                   for e in plane_edges if not edge_is_plain(e)]
        near_flagged = _segment_grid([(a, b) for a, b, _flags in flagged])
        _, regions = planar_rebuild(segments, self.origin, self.normal)

        def ring(loop):
            return frozenset(_key(p) for p in loop)

        def slit_openings(face):
            """CW sub-loops carried inside a slit face's outer loop (a holed
            face cut open by one line has no ``holes`` entry, yet still frames
            the opening it walked around)."""
            verts = face.vertices
            keys = [_key(p) for p in verts]
            if len(set(keys)) == len(keys):
                return ()
            from core.triangulate import _newell

            normal = face.normal()
            stack: list[tuple[tuple, QVector3D]] = []
            pos: dict[tuple, int] = {}
            found = []

            def collect(sub):
                if (len(sub) >= 3
                        and QVector3D.dotProduct(_newell(sub), normal) < -1e-12):
                    found.append(sub)

            for k, p in zip(keys, verts):
                if k in pos:
                    idx = pos[k]
                    sub = [q for _kk, q in stack[idx:]]
                    for kk, _q in stack[idx + 1:]:
                        del pos[kk]
                    del stack[idx + 1:]
                    collect(sub)
                else:
                    pos[k] = len(stack)
                    stack.append((k, p))
            collect([q for _kk, q in stack])
            return found

        # The openings the plane's faces already have, and the outlines a
        # face was drawn exactly along. A region that is one of those
        # openings stays open unless a face traces it (capping a hole on
        # purpose) or traces the whole face around it (redrawing that face
        # fills it, #538): a rectangle or an offset drawn AROUND a through
        # hole covered it and the fresh face filled the hole (tutorial hunt
        # 2, A15).
        outlines = Counter(ring(f.vertices) for f in plane_faces)
        openings: dict = {}
        for f in plane_faces:
            for h in (*f.holes, *slit_openings(f)):
                openings.setdefault(ring(h), set()).add(ring(f.vertices))

        def stays_open(outer) -> bool:
            owners = openings.get(ring(outer))
            if owners is None or outlines[ring(outer)]:
                return False
            return not any(outlines[o] > 1 for o in owners)

        def covering(outer, holes):
            tris = triangulate(outer, holes, self.normal)
            if not tris:
                return None
            # The centroid of the largest triangle, not the first: the first
            # of a circle's fan is a sliver at the rim, and on a centimetre
            # part its centroid sat within rounding of the face around the
            # hole -- the hole read as covered and was capped (A15).
            big = max(tris, key=lambda t: QVector3D.crossProduct(
                t[1] - t[0], t[2] - t[0]).lengthSquared())
            probe = (big[0] + big[1] + big[2]) / 3.0
            q = np.array((probe.x(), probe.y(), probe.z()))
            hits = np.flatnonzero(((old_lo <= q) & (q <= old_hi)).all(axis=1))
            for i in hits.tolist():
                old_tris, nrm, attrs = old[i]
                if any(_point_in_tri(probe, t0, t1, t2)
                       for t0, t1, t2 in old_tris):
                    return nrm, attrs
            return None

        keep = []
        for outer, holes in regions:
            if not holes and stays_open(outer):
                continue                      # an existing opening
            cov = covering(outer, holes or [])
            if cov is None:
                continue                      # uncovered region: stays empty
            nrm, attrs = cov
            # Arrangement emits CCW around self.normal; match the old face.
            from core.triangulate import _newell
            if QVector3D.dotProduct(_newell(outer), nrm) < 0:
                outer = list(reversed(outer))
                holes = [list(reversed(h)) for h in (holes or [])]
            keep.append((outer, holes or None, attrs))
        for f in plane_faces:
            mesh.remove_face(f)
        restored = set()
        for outer, holes, attrs in keep:
            f = mesh.add_face(outer, holes)
            if attrs:
                f.attrs.update(attrs)
            if flagged:
                for loop in (f.loop, *f.hole_loops):
                    for a, b in zip(loop, loop[1:] + loop[:1]):
                        edge = mesh.find_edge(a, b)
                        if edge is None or edge in restored:
                            continue
                        restored.add(edge)
                        for i in near_flagged(edge.a):
                            fa, fb, flags = flagged[i]
                            if (_point_on_seg_incl(edge.a, fa, fb)
                                    and _point_on_seg_incl(edge.b, fa, fb)):
                                stamp_edge_flags(edge, flags)
                                break
        # AddFaceCommand re-creates a polygon's full-length side even when the
        # planner already split it at a crossing — a border-0 collinear
        # duplicate that fragments the curve contours at resplit (degree-3
        # vertices). The regions above were re-added from the fully noded
        # arrangement, so the duplicates now bound nothing: prune them.
        from core.topology import prune_collinear_orphan_edges

        prune_collinear_orphan_edges(mesh)
        mesh.resplit_curves()
        self.rebuilt = len(keep)
        scene.selection.clear()
        scene.version += 1

    def undo(self, scene) -> None:
        if self.snapshot is not None:
            scene.mesh.restore_state(self.snapshot)
            scene.version += 1


class SetGroupExtCommand(Command):
    """Write ``value`` (JSON-safe; None removes it) under ``key`` in a
    group's extension data (``group.ext``). Nothing drawn changes."""

    keeps_paint = True

    def __init__(self, group, key: str, value) -> None:
        self.group = group
        self.key = str(key)
        self.value = copy.deepcopy(value)
        self._before = None

    def _put(self, scene, ext) -> None:
        self.group.ext = ext
        scene.version += 1

    def do(self, scene) -> None:
        self._before = self.group.ext
        ext = dict(self._before or {})
        if self.value is None:
            ext.pop(self.key, None)
        else:
            ext[self.key] = copy.deepcopy(self.value)
        self._put(scene, ext or None)

    def undo(self, scene) -> None:
        self._put(scene, self._before)


class CompoundCommand(Command):
    """A list of commands executed and reverted as one atomic step."""

    def __init__(self, commands: Iterable[Command]) -> None:
        self.commands: list[Command] = list(commands)

    @property
    def keeps_paint(self) -> bool:
        return all(getattr(c, "keeps_paint", False) for c in self.commands)

    @property
    def keeps_groups(self) -> bool:
        return all(getattr(c, "keeps_paint", False)
                   or getattr(c, "keeps_groups", False)
                   for c in self.commands)

    def do(self, scene) -> None:
        done = []
        try:
            for cmd in self.commands:
                cmd.do(scene)
                done.append(cmd)
        except CommandRejected:
            # One part declined: the rest goes back too (a group moved
            # with the vertices lives outside the mesh snapshot).
            for cmd in reversed(done):
                cmd.undo(scene)
            raise

    def undo(self, scene) -> None:
        for cmd in reversed(self.commands):
            cmd.undo(scene)


class ChangeAxesCommand(Command):
    """Change Axes (issue #44): give ``group`` a new frame —
    origin, red, green, blue as the world matrix ``frame`` — while nothing
    moves in the world.

    A classic group only swaps its ``axes`` (its mesh is in world
    coordinates already). A component instance re-expresses its SHARED
    definition in the new axes: the definition takes ``D = frame⁻¹ · xform``,
    this instance's placement becomes ``frame``, and every other instance of
    the definition takes ``D⁻¹`` on the right — so all of them now carry the
    new axes and none of them moves («changing one updates the
    others»). Undo runs the inverse."""

    def __init__(self, group, frame) -> None:
        from PySide6.QtGui import QMatrix4x4
        self.group = group
        self.frame = QMatrix4x4(frame)
        self._old_axes = None
        self._d = None
        self._instances: list = []
        self._inst_axes: list = []
        self._inst_xforms: list = []

    def _siblings(self, scene) -> list:
        from core.group import iter_placements
        proto = self.group.mesh
        out, seen = [], set()
        for top in scene.groups:
            for g, _m in iter_placements(top):
                if (g.mesh is proto and getattr(g, "xform", None) is not None
                        and id(g) not in seen):
                    seen.add(id(g))
                    out.append(g)
        if id(self.group) not in seen:
            out.append(self.group)
        return out

    @staticmethod
    def _reexpress(group, d) -> None:
        """Map the definition's geometry (and nested placements) by ``d``."""
        from core.group import transformed_mesh
        proto = group.mesh
        moved = transformed_mesh(proto, d)
        proto.restore_state(moved.capture_state())
        for child in getattr(group, "children", None) or []:
            if child.xform is not None:
                child.xform = d * child.xform

    def do(self, scene) -> None:
        g = self.group
        if getattr(g, "xform", None) is None:
            self._old_axes = g.axes
            g.axes = self._copy(self.frame)
            scene.version += 1
            return
        inv, ok = self.frame.inverted()
        if not ok:
            return
        self._d = inv * g.xform
        d_inv, ok2 = self._d.inverted()
        if not ok2:
            self._d = None
            return
        self._instances = self._siblings(scene)
        self._reexpress(g, self._d)
        # An instance's frame is ``xform · axes``: axes it carried from its
        # classic-group days would turn the new frame again (#484), so the
        # re-expressed definition's own axes are the instances' now.
        self._inst_axes = [inst.axes for inst in self._instances]
        self._inst_xforms = [self._copy(inst.xform) for inst in self._instances]
        for inst in self._instances:
            inst.xform = inst.xform * d_inv
            inst.axes = None
        scene.version += 1

    def undo(self, scene) -> None:
        g = self.group
        if getattr(g, "xform", None) is None and self._d is None:
            g.axes = self._old_axes
            scene.version += 1
            return
        if self._d is None:
            return
        d_inv, _ok = self._d.inverted()
        self._reexpress(g, d_inv)
        # The placements as they were, not ``xform · d`` again: that product
        # came back 6e-8 off, and undo should leave exactly what was there.
        for inst, axes, xform in zip(self._instances, self._inst_axes,
                                     self._inst_xforms):
            inst.xform = self._copy(xform)
            inst.axes = axes
        scene.version += 1

    @staticmethod
    def _copy(m):
        from PySide6.QtGui import QMatrix4x4
        return QMatrix4x4(m)


class SetNorthCommand(Command):
    """Tools ▸ North: where true north lies, in degrees clockwise from the
    green (Y) axis — one undo step.

    With a location the datum gets the new north angle (a NEW datum object:
    the map geometry is cached by datum identity, and the terrain is
    rebuilt from it — dropped here like :class:`StraightenModelCommand`
    does, the window builds it again). Without one, ``scene.north_deg``
    holds it and only the sun turns. The model never moves."""

    def __init__(self, degrees: float) -> None:
        from core.sun import wrap_north_deg
        self.degrees = wrap_north_deg(degrees)
        self._old_datum = None
        self._new_datum = None
        self._old_deg = 0.0
        self._terrain = None

    def do(self, scene) -> None:
        datum = getattr(scene, "georef", None)
        if datum is None:
            self._old_deg = float(getattr(scene, "north_deg", 0.0) or 0.0)
            scene.north_deg = self.degrees
        else:
            from georef.datum import SceneDatum
            self._old_datum = datum
            if self._new_datum is None:
                self._new_datum = SceneDatum(datum.lat, datum.lon,
                                             alt=datum.alt,
                                             north=self.degrees)
            scene.georef = self._new_datum
            self._terrain = getattr(scene, "terrain", None)
            if self._terrain is not None:
                scene.terrain = None     # display-only; rebuilt from the datum
        scene.version += 1

    def undo(self, scene) -> None:
        if self._old_datum is None:
            scene.north_deg = self._old_deg
        else:
            scene.georef = self._old_datum
            if self._terrain is not None:
                scene.terrain = self._terrain
        scene.version += 1


class SetLocationCommand(Command):
    """Model Info ▸ Location: set, move or clear the model's geographic
    location (``scene.georef``) — one undo step.

    ``lat``/``lon`` None clears it. A new location keeps the north angle
    (:func:`core.sun.scene_north_deg`, so Tools ▸ North set before carries
    over) and the old altitude. The terrain is display only and was built
    for the old location: it is dropped, as :class:`SetNorthCommand` does,
    and the window builds it again (``tools.north.refresh_north_display``
    redraws the base map too). Clearing also drops the base map, which
    needs a location. Both come back on undo. Survey points, traced paths
    and a drone survey are placed by the location, so the dialog only
    offers this when there are none."""

    keeps_paint = True
    keeps_groups = True

    def __init__(self, lat=None, lon=None) -> None:
        self.lat = None if lat is None else float(lat)
        self.lon = None if lon is None else float(lon)
        self._old = None

    def do(self, scene) -> None:
        old = getattr(scene, "georef", None)
        self._old = (old, getattr(scene, "tile_layer", None),
                     getattr(scene, "terrain", None), getattr(scene, "north_deg", 0.0))
        if self.lat is None or self.lon is None:
            if old is not None:
                # Tools ▸ North keeps working without a location.
                scene.north_deg = float(getattr(old, "north", 0.0) or 0.0)
            scene.georef = None
            scene.tile_layer = None
        else:
            from core.sun import scene_north_deg
            from georef.datum import SceneDatum
            scene.georef = SceneDatum(
                self.lat, self.lon,
                alt=float(getattr(old, "alt", 0.0) or 0.0),
                north=scene_north_deg(scene))
        scene.terrain = None
        scene.version += 1

    def undo(self, scene) -> None:
        old, tiles, terrain, north_deg = self._old
        scene.georef = old
        scene.north_deg = north_deg
        scene.tile_layer = tiles
        scene.terrain = terrain
        scene.version += 1


#: The commands whose first act is a copy of ``scene.mesh`` kept as their
#: undo state. :meth:`History.execute` has just taken that very copy for its
#: rollback, so it hands it over (``_rollback_snapshot``) instead of the
#: command taking a second one — a fifth of an edit on a 10 000-face mesh
#: went on those copies. Exact types only: a subclass may do something
#: before its snapshot, or override ``do`` without the keyword. Each ``do``
#: here captures before it changes anything and never writes to the dict.
_ROLLBACK_AS_BEFORE = {c: c.do for c in (
    EraseSelectionCommand, MoveVerticesCommand, FlipVerticesCommand,
    RotateVerticesCommand, ScaleVerticesCommand, StitchSolidCommand,
    SnapshotMutation, SimplifyMeshCommand, SnapshotImport, SnapshotCompound,
    MeshSnapshotCommand, MakeGroupCommand, HealOverlapsCommand,
    RebuildPlanarFacesCommand, RebuildPlaneFacesCommand,
    ExplodeGroupsCommand,
)}
