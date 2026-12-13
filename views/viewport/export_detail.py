# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked point clouds in exported pictures: their detail waited for (#1920).

A linked cloud's nodes come from its file as the views need them
(``views.viewport.streamed_clouds``); on screen what is missing shows a
moment later. A picture made for a file has no moment later, so every
``render_image`` says what it does about the detail not loaded yet, with
its ``linked``:

``None`` — document thumbnails, a page's small picture, plugins
    Draws what memory holds, asks for nothing, never waits.
:class:`PreviewDetail` — a sheet's frame on screen in the composer
    Asks for its nodes at the views' priorities and never waits; told when
    some come, the composer draws that frame again. Once it drew all it
    selected, its request is let go of.
:class:`ExportDetail` — File ▸ Export image and SVG, sheets to PDF, image
    or print, 360° images, video frames, the AI bridge's pictures
    Asks above every view and cursor (:data:`EXPORT_PRIORITY`) and waits.

EACH PICTURE ITS OWN
    Every ``render_image`` is a :class:`_Picture`: its own selection and
    the loader's owner of its request, pinned from its first request until
    it is let go of — so ``CopcLoader.want``'s trim never takes what it is
    about to draw. Everything pinned fits the GPU's and memory's budgets
    together (``CopcLoader.room``); an export is never left less than a
    view's share, and held well below what its pixels want
    (:data:`CLAMP_REPORT`) it is incomplete (``CopcLoader.export_points``).

NEVER WAITING IN A PICTURE'S STATE (:meth:`ExportDetail.shoot`)
    The live scene holds a picture's camera, layers or sections only while
    that picture is drawn. Each picture is drawn with its state applied —
    selecting, asking for its nodes and drawing what memory holds — and the
    state put back; :func:`missing` lists what it selected and did not
    draw. If anything, it waits with the scene as it is on screen, then is
    drawn again in its state, its selection and budget the same — at most
    :data:`MAX_PASSES` draws; what it still lacks makes it incomplete.
    ``render_image`` wraps itself so; a caller that puts the scene in the
    picture's state first gives :func:`shoot` all of it, or ``leave`` /
    ``enter`` to put the scene back and again around the wait.

HOW IT WAITS
    The loader's batches are taken in by the wait itself
    (``CopcLoader.deliver_pending``), the events running in between: the
    window paints and is never "not responding". No user input runs until
    a bar modal over every window is up — this export's, after
    :data:`DIALOG_DELAY_MS`, or the caller's it was given (``bar``: the
    video's) — and then the bar alone takes it. With no bar (the AI
    bridge's) none runs. A node is
    waited for only while the loader will still bring it
    (``CopcLoader.coming``): a missing file, a damaged node or a closed
    loader never make a picture wait.

BUSY
    Only an export that can show a linked cloud has an :class:`ExportDetail`
    (:func:`export_session`): one of a model without any is as it always
    was. From its start (``with``) to its end such an export is
    :func:`busy`: what could change or replace the document, or draw
    pictures of its own with the live view, waits for it (:func:`later`) —
    the AI bridge's calls, the AI assistant's replies, the Sheets panel's
    pages, the composer's frames on screen, the scenes' pictures — and the
    scenes playing stop where they are (the player would move the camera
    its pictures are drawn from). Auto-save is not held: a wait leaves the
    scene as it is on screen. An export dropped without being closed is
    over (:meth:`ExportDetail.__enter__`).

THE BAR, CANCEL, TIME LIMIT
    An application-modal bar after :data:`DIALOG_DELAY_MS` of waiting (all
    pictures together), up until the export ends, with Cancel; none for an
    export with its own (``bar``, ``cancelled``). Cancel stops the export
    (:class:`ExportCancelled`): nothing is written. A picture waits
    :data:`WAIT_LIMIT_S` at most and is then drawn with what came, the
    export saying some detail was still loading (:attr:`ExportDetail.
    incomplete`); an AI bridge call's pictures :data:`BRIDGE_WAIT_S`
    together (:func:`call_deadline`).
"""
from __future__ import annotations

import contextlib
import logging
import time
import weakref

import numpy as np

log = logging.getLogger(__name__)

#: Added to an export's node priorities (``streamed_clouds.
#: node_priorities`` — a few dozen at most — the cursor's adding 1e6): its
#: nodes are decoded before any view's and any cursor's; someone waits on
#: them.
EXPORT_PRIORITY = 2e6
#: Seconds a picture waits at most. The reader decodes some 10 M points a
#: second from a local disk: an export's 8 M points
#: (``copc_loader.EXPORT_POINTS``) come in under a second, from a network
#: share of a few MB/s in tens of seconds. Past a minute the drive is not
#: answering, and the bar shows Cancel all along.
WAIT_LIMIT_S = 60.0
#: Seconds an AI bridge call's pictures wait, all of them together, with
#: no dialog — nobody is at the screen. A coarse cloud would mislead the
#: agent about what is there; its call may take 180 s
#: (``plugins.ai_bridge.DEFAULT_CALL_TIMEOUT``), and a screenshot of up to
#: 1920 × 1080 (3–4 M points) loads from nothing in well under 10 s.
BRIDGE_WAIT_S = 10.0
#: Milliseconds an export waits before its bar shows: shorter loads go
#: unseen (``views.export_svg_dialog.PROGRESS_AFTER``, the imports' 400).
DIALOG_DELAY_MS = 500
#: Milliseconds the wait sleeps between looks when nothing comes; a
#: delivery ends it at once. The events run at least this often.
TICK_MS = 50
#: Draws of one picture at most while all it selects comes: the first,
#: then once each time all it lacked is in memory.
MAX_PASSES = 3

#: A picture held below what its pixels want (``CopcLoader.
#: export_points``: the views pin the rest) is said to be incomplete when
#: its budget is under this part of it, and that left out a node it needs:
#: 7 M points of 8 M is no coarser to see.
CLAMP_REPORT = 0.75

#: How a wait ended.
READY, STUCK, LATE = "ready", "stuck", "late"


class ExportCancelled(BaseException):
    """The user cancelled an export while it waited for point cloud
    detail: nothing is to be written. A ``BaseException``, as
    ``KeyboardInterrupt``: the ``except Exception`` that keeps one view
    of a sheet, one thumbnail or one bridge frame from failing the rest
    must not take a Cancel for that view's error and go on."""


def has_linked(view) -> bool:
    """Whether ``view``'s scene holds a linked point cloud."""
    scene = getattr(view, "scene", None)
    return any(getattr(c, "streamed", False)
               for c in getattr(scene, "point_clouds", None) or ())


def linked_kw(view, detail) -> dict:
    """``render_image``'s keyword for ``detail`` — ``{}`` when there is no
    policy or no linked cloud in ``view``'s scene: a picture of a model
    without one is asked as it always was."""
    if detail is None or not has_linked(view):
        return {}
    return {"linked": detail}


def export_session(views, parent=None, **kw):
    """What an export whose pictures ``views`` draw enters (``with``): an
    :class:`ExportDetail` (``parent`` and ``kw`` its own) when a linked
    point cloud can be in them (:func:`has_linked`), else a context that
    gives None — an export of a model without one is as it always was:
    not :func:`busy`, nothing waits for it, no scene player stopped."""
    if any(v is not None and has_linked(v) for v in views):
        return ExportDetail(parent, **kw)
    return contextlib.nullcontext()


def shoot(detail, view, render, *, leave=None, enter=None):
    """``render()`` — which puts the scene in a picture's state, draws it
    with ``render_image(..., linked=detail)`` and puts the scene back — as
    an export's picture (:meth:`ExportDetail.shoot`), or once for any
    other ``detail``."""
    if isinstance(detail, ExportDetail) and detail.open:
        return detail.shoot(view, render, leave=leave, enter=enter)
    return render()


def missing(view, sels) -> list:
    """``[(cloud, needed, left)]`` for each linked cloud of ``view``'s scene
    a picture selected (``sels``: ``uid → _Selection``): ``needed``, the
    selected nodes that hold points and are not known bad; ``left``, those
    of them the picture did not draw. A cloud with no file open is left
    out: nothing of it can come."""
    scene = getattr(view, "scene", None)
    clouds = {c.uid: c for c in getattr(scene, "point_clouds", None) or ()
              if getattr(c, "streamed", False)}
    out = []
    for uid, sel in list(sels.items()):
        cloud = clouds.get(uid)
        if cloud is None or not cloud.ready or not sel.order:
            continue
        counts = cloud.counts
        bad = cloud.bad_nodes
        resident = cloud.resident
        needed = []
        for n in sel.order:
            if n in bad:
                continue
            node = resident.get(n)
            if node is not None:
                if node.count:
                    needed.append(n)
                continue
            try:
                if counts is not None and int(counts[n]) <= 0:
                    continue
            except (IndexError, TypeError):
                continue
            needed.append(n)
        drawn = (set(sel.drawn or ()) if sel.drawn_rev == cloud.revision
                 else set())
        left = [n for n in needed if n not in drawn]
        out.append((cloud, needed, left))
    return out


def _points(cloud, nodes) -> int:
    counts = cloud.counts
    if counts is None or not nodes:
        return 0
    return int(np.asarray(counts, dtype=np.int64)[
        np.asarray(nodes, dtype=np.int64)].sum())


# ---- Busy with an export ------------------------------------------------------------

#: The exports entered and not over — weakly: one dropped without being
#: closed is over too.
_SESSIONS = weakref.WeakSet()
#: What waits for them: key → function (:func:`later`), in order.
_LATER: dict = {}
#: The keys :func:`_flush` is running now.
_RUNNING: list = []
_POKER = None


def busy() -> bool:
    """Whether an export is under way (see BUSY in the module notes)."""
    return len(_SESSIONS) > 0


def later(fn, key=None) -> bool:
    """While an export is :func:`busy`, or anything still waits for one to
    be over, ``fn()`` is kept to run after — in the order asked, once
    however often it was asked for under ``key`` (``fn`` itself when not
    given) — and True is returned: the caller does nothing now. Else
    False: go on (also for ``fn`` itself, run from there)."""
    key = fn if key is None else key
    if not _SESSIONS and (not _LATER or (_RUNNING and _RUNNING[-1] == key)):
        return False
    _LATER.pop(key, None)
    _LATER[key] = fn
    if not _SESSIONS:
        _schedule_flush()
    return True


def _poker():
    """The object that runs :func:`_flush` from the UI thread's event loop
    — a signal posted to it from any thread (a finalizer's)."""
    global _POKER
    if _POKER is None:
        from PySide6.QtCore import QObject, Qt, Signal

        class _Poker(QObject):
            poke = Signal()

            def __init__(self):
                super().__init__()
                self.due = False
                self.poke.connect(self._run, Qt.QueuedConnection)

            def _run(self):
                self.due = False
                _flush()

        _POKER = _Poker()
    return _POKER


def _schedule_flush() -> None:
    poker = _POKER
    if poker is None or poker.due:
        return
    poker.due = True
    try:
        poker.poke.emit()
    except RuntimeError:
        poker.due = False               # the application is going


def _session_gone() -> None:
    """An export was dropped without being closed: what waited for it runs
    (from the event loop: this may be any thread's garbage collection)."""
    if _LATER:
        _schedule_flush()


def _deleted(fn) -> bool:
    """Whether ``fn`` is a method of a Qt object deleted meanwhile (a
    window closed during the export): nothing to run."""
    owner = getattr(fn, "__self__", None)
    if owner is None:
        return False
    try:
        import shiboken6
    except ImportError:  # pragma: no cover — PySide6 brings it
        return False
    return not shiboken6.isValid(owner)


def _flush() -> None:
    """Every export is over: what waited for them runs, in order — until
    one of those begins another export (whose end goes on from there). One
    that fails is logged, and the others run."""
    while _LATER and not _SESSIONS:
        key = next(iter(_LATER))
        fn = _LATER.pop(key)
        _RUNNING.append(key)
        try:
            if not _deleted(fn):
                fn()
        except ExportCancelled:
            pass                        # a Cancel of its own export
        except RuntimeError as exc:
            # A Qt object it reaches went meanwhile (as _deleted, in a
            # closure); anything else is a fault to see.
            if "already deleted" not in str(exc):
                log.exception("Run after an export failed")
        except Exception:  # noqa: BLE001 — one never stops the others
            log.exception("Run after an export failed")
        finally:
            _RUNNING.pop()


def _stop_players() -> None:
    """The scenes playing stop where they are (``views.scene_player``):
    the player moves the camera an export's pictures are drawn from, and
    would go on doing so while they wait."""
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:
        return
    for window in QApplication.topLevelWidgets():
        player = getattr(window, "scene_player", None)
        try:
            if player is not None and player.is_active():
                player.stop()
        except RuntimeError:            # its window is going
            pass


# ---- An AI bridge call's time ---------------------------------------------------------

class _Deadline:
    """The seconds a call's pictures may wait, together: counted from the
    first wait of the call."""

    def __init__(self, seconds: float) -> None:
        self.seconds = float(seconds)
        self.end = None

    def left(self, now: float) -> float:
        if self.end is None:
            self.end = now + self.seconds
        return self.end - now


_DEADLINES: list = []


@contextlib.contextmanager
def call_deadline(seconds: float = BRIDGE_WAIT_S):
    """Within it, every picture's wait ends ``seconds`` after the first one
    began at the latest, whatever each one's own limit — an AI bridge
    call's: one deadline for all its pictures."""
    deadline = _Deadline(seconds)
    _DEADLINES.append(deadline)
    try:
        yield deadline
    finally:
        _DEADLINES.remove(deadline)


def _deadline_left(now: float):
    """Seconds left to the nearest call deadline, ``None`` with none."""
    if not _DEADLINES:
        return None
    return min(d.left(now) for d in _DEADLINES)


# ---- A picture -------------------------------------------------------------------------

class _Picture:
    """One ``render_image``'s linked clouds (see EACH PICTURE ITS OWN):
    :attr:`sels` and, for the loader (``CopcLoader.want`` takes it as it
    takes a view), the owner of its request — pinned while it asks
    (:meth:`isVisible`), told when some of it comes (:meth:`update`). It
    draws nothing on screen: ``draws`` keeps it out of the views that
    share the GPU's budget (``CopcLoader.drawing_views``)."""

    draws = False
    asks = True

    def __init__(self, policy, view=None) -> None:
        self._policy = weakref.ref(policy)
        self._view = None if view is None else weakref.ref(view)
        #: ``"export"`` or ``"preview"`` (``CopcLoader`` budgets by it).
        self.pin_kind = policy.kind
        #: Whether it waits for what it lacks.
        self.waits = policy.waits
        #: ``uid → _Selection``: what its frames select and draw.
        self.sels: dict = {}
        #: It asked the loader, and is pinned, until let go of.
        self.asked = False
        #: ``render_image`` is drawing it now.
        self.drawing = False
        #: An export's: the points it selects within, kept from its first
        #: draw (its selection the same draw after draw), what its pixels
        #: wanted, and whether it got less where that mattered.
        self.budget = None
        self.wanted = None
        self.clamped = False
        #: Let go of as soon as drawn (no shot keeps it).
        self.loose = False
        self._loader = None

    @property
    def view(self):
        return None if self._view is None else self._view()

    def isVisible(self) -> bool:  # noqa: N802 — as a view's: pinned
        policy = self._policy()
        return self.asked and policy is not None and policy.open

    def update(self) -> None:
        policy = self._policy()
        if policy is not None:
            policy._came(self)

    def priorities(self, prio) -> np.ndarray:
        """The loader's priorities of its nodes, from the views'
        (``node_priorities``)."""
        policy = self._policy()
        if policy is None:
            return np.asarray(prio, dtype=np.float64)
        return policy.priorities(prio)

    def asking(self, loader) -> None:
        """It is about to ask ``loader``: pinned from now on — before the
        loader's trim, which must not take what it is about to draw."""
        self._loader = loader
        self.asked = True

    def release(self) -> None:
        """Let go of what it asked for: not pinned, not decoded for it. Its
        next frame asks again."""
        loader, self._loader = self._loader, None
        self.asked = False
        if loader is not None:
            try:
                loader.release(self)
            except RuntimeError:
                pass                    # the loader went with the application
        for sel in self.sels.values():
            sel.sent = None


class _Policy:
    """What :class:`PreviewDetail` and :class:`ExportDetail` share: their
    pictures (:meth:`picture`), the last one of each view kept for who
    asks what it drew (:meth:`selections`)."""

    kind = ""
    waits = False

    def __init__(self) -> None:
        self.open = True
        self._last = weakref.WeakKeyDictionary()     # view → _Picture
        self._pictures = weakref.WeakSet()

    def _new(self, view) -> _Picture:
        picture = _Picture(self, view)
        picture.drawing = True
        self._pictures.add(picture)
        self._last[view] = picture
        return picture

    def picture(self, view) -> _Picture:
        """The picture ``render_image`` draws for ``view`` now."""
        return self._new(view)

    def needs_shot(self) -> bool:
        """Whether ``render_image`` is to go through :meth:`shoot`."""
        return False

    def shoot(self, view, render, *, leave=None, enter=None):
        return render()

    def done(self, view, picture) -> None:
        """``render_image`` is through with ``picture``."""
        picture.drawing = False

    def selections(self, view) -> dict:
        """``uid → _Selection`` of the last picture of ``view``."""
        picture = self._last.get(view)
        return {} if picture is None else picture.sels

    def priorities(self, prio) -> np.ndarray:
        return np.asarray(prio, dtype=np.float64)

    def release(self) -> None:
        """Let go of what every picture asked for."""
        for picture in list(self._pictures):
            picture.release()

    def close(self) -> None:
        self.release()
        self.open = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _came(self, picture) -> None:
        pass

    def complete(self, view, picture, image, again):
        return image


class PreviewDetail(_Policy):
    """A picture shown on screen (a sheet's frame in the composer): asks
    for its nodes and never waits; ``on_more()`` is called when some of
    them come, or when some in memory still are to be sent to the GPU —
    the caller draws the picture again then, and its next render asks for
    what is still missing. One picture a view, drawn again and again;
    pinned from its first request until it drew all it selected (or
    :meth:`release`)."""

    kind = "preview"

    def __init__(self, on_more=None) -> None:
        super().__init__()
        self._on_more = on_more

    @property
    def outstanding(self) -> bool:
        """Whether some picture of it still asks for nodes."""
        return any(p.asked for p in list(self._pictures))

    def picture(self, view) -> _Picture:
        held = self._last.get(view)
        if held is not None and not held.drawing:
            held.drawing = True
            return held
        picture = _Picture(self, view)
        picture.drawing = True
        self._pictures.add(picture)
        if held is None:
            self._last[view] = picture
        return picture

    def done(self, view, picture) -> None:
        picture.drawing = False
        if self._last.get(view) is not picture:
            picture.release()         # one drawn inside another: its own

    def _came(self, picture) -> None:
        if self._on_more is not None:
            self._on_more()

    def complete(self, view, picture, image, again):
        left = [(cloud, left) for cloud, _n, left
                in missing(view, picture.sels) if left]
        if not left:
            picture.release()           # all drawn: let go of
        elif any(n in cloud.resident for cloud, nodes in left
                 for n in nodes):
            # In memory, not sent yet (a frame's upload budget): drawn
            # again shortly.
            self._came(picture)
        return image


class _Shot:
    """One picture of an export, drawn up to :data:`MAX_PASSES` times: the
    ``render_image`` pictures its ``render()`` draws, in order, each kept
    from one draw to the next — its request pinned, its selection and
    budget the same."""

    def __init__(self) -> None:
        self.pictures: list = []
        self.index = 0
        self.rendering = False
        self.rounds = 0
        self.waited = False

    def picture(self, policy, view) -> _Picture:
        i, self.index = self.index, self.index + 1
        if i < len(self.pictures):
            held = self.pictures[i]
            if held.view is view and not held.drawing:
                held.drawing = True
                policy._last[view] = held
                return held
            held.release()              # drawn otherwise this time
        picture = policy._new(view)
        if i < len(self.pictures):
            self.pictures[i] = picture
        else:
            self.pictures.append(picture)
        return picture

    def parts(self) -> list:
        out = []
        for picture in self.pictures:
            view = picture.view
            if view is not None:
                out.extend(missing(view, picture.sels))
        return out

    def keys(self) -> list:
        return [{uid: sel.key for uid, sel in p.sels.items()}
                for p in self.pictures]

    def loader(self):
        return next((p._loader for p in self.pictures
                     if p._loader is not None), None)

    def release(self) -> None:
        for picture in self.pictures:
            picture.release()


class ExportDetail(_Policy):
    """An export's pictures wait for their linked clouds' detail (see the
    module notes); one for the whole export, entered with ``with`` — busy
    from then on (:func:`busy`) — and closed after it: what it asked is let
    go of then, also when it failed or was cancelled; each picture's as
    soon as it is drawn.

    ``parent``, ``title``: the bar's window and title; ``dialog`` False:
    no bar of its own (the AI bridge's, a video's frames — under the
    caller's ``bar``, whose Cancel ``cancelled()`` reports); ``limit_s``:
    seconds a picture waits at most.

    After it: ``incomplete`` — some picture was drawn before all its
    detail came; ``cancelled``; ``waited_s``, seconds waited; ``pictures``
    checked, ``waited`` (those that had to wait) and ``reselected`` (drawn
    again with another selection than they waited for)."""

    kind = "export"
    waits = True

    def __init__(self, parent=None, *, title: str = "", dialog: bool = True,
                 limit_s: float = WAIT_LIMIT_S, cancelled=None,
                 bar=None) -> None:
        super().__init__()
        self.parent = parent
        self.title = title
        self.dialog = bool(dialog)
        self.limit_s = float(limit_s)
        self._cancelled_fn = cancelled
        self._bar = None if bar is None else weakref.ref(bar)
        self.incomplete = False
        self.cancelled = False
        self.waited_s = 0.0
        self.pictures = 0
        self.waited = 0
        self.reselected = 0
        self._dlg = None
        self._cursor = False
        self._shot = None
        self._gone = None

    def __enter__(self):
        """Busy from here to :meth:`close`. Held weakly (``_SESSIONS``),
        with a finalizer that lets what waits run: an export dropped
        without being closed is over, not busy for ever."""
        if self.open and self._gone is None:
            _poker()                    # made here, on the UI thread
            _stop_players()
            _SESSIONS.add(self)
            self._gone = weakref.finalize(self, _session_gone)
            self._gone.atexit = False
        return self

    def priorities(self, prio) -> np.ndarray:
        return EXPORT_PRIORITY + np.asarray(prio, dtype=np.float64)

    def picture(self, view) -> _Picture:
        shot = self._shot
        if shot is not None and shot.rendering:
            return shot.picture(self, view)
        picture = self._new(view)
        picture.loose = True
        return picture

    def needs_shot(self) -> bool:
        shot = self._shot
        return self.open and not (shot is not None and shot.rendering)

    def done(self, view, picture) -> None:
        picture.drawing = False
        if picture.loose:
            picture.release()

    def close(self) -> None:
        super().close()
        dlg, self._dlg = self._dlg, None
        if dlg is not None:
            try:
                dlg.close()
                dlg.deleteLater()
            except RuntimeError:
                pass
        if self._cursor:
            from PySide6.QtWidgets import QApplication
            QApplication.restoreOverrideCursor()
            self._cursor = False
        if self._gone is not None:
            self._gone.detach()
            _SESSIONS.discard(self)
            if not _SESSIONS and _LATER:
                _schedule_flush()

    # ---- One picture ----------------------------------------------------------
    def shoot(self, view, render, *, leave=None, enter=None):
        """``render()``'s picture — ``render()`` puts the scene in the
        picture's state, draws it (``render_image(..., linked=self)``) and
        puts the scene back — drawn until it holds all it selects (see
        NEVER WAITING IN A PICTURE'S STATE). ``leave()``/``enter()``, when
        ``render()`` draws in a state the caller holds: called around each
        wait. Raises :class:`ExportCancelled` when the user cancels."""
        if not self.open:
            return render()
        self.__enter__()                # busy, should it not be yet
        shot = _Shot()
        outer, self._shot = self._shot, shot
        started = time.monotonic()
        try:
            image = self._draw(shot, render)
            if image is None or not shot.pictures:
                return image            # no linked cloud in it
            self.pictures += 1
            last = None
            while True:
                parts = shot.parts()
                if not any(left for _c, _n, left in parts):
                    break               # all it selected is drawn
                if last is not None or shot.rounds >= MAX_PASSES:
                    self._short(last or "passes")
                    return image
                if not shot.waited:
                    shot.waited = True
                    self.waited += 1
                if leave is not None:
                    leave()
                outcome = self._wait(shot, parts, started)
                if enter is not None:
                    enter()
                if not any(n in cloud.resident for cloud, _n, left in parts
                           for n in left):
                    if outcome == READY:
                        continue        # the rest proved bad: nothing to draw
                    self._short(outcome)
                    return image
                if outcome != READY:
                    last = outcome      # what came is drawn, and that is all
                keys = shot.keys()
                image = self._draw(shot, render)
                if image is None:
                    return None
                if shot.keys() != keys:
                    self.reselected += 1    # checked again, as any draw
            if any(p.clamped for p in shot.pictures):
                self._short("budget")
            return image
        finally:
            self._shot = outer
            shot.release()

    def _draw(self, shot, render):
        shot.index = 0
        shot.rendering = True
        try:
            return render()
        finally:
            shot.rendering = False
            shot.rounds += 1

    def _short(self, why) -> None:
        self.incomplete = True
        log.info("A picture was drawn without all its point cloud detail "
                 "(%s)", why)

    def _wait(self, shot, parts, started) -> str:
        """Take in the loader's deliveries, the events running between them
        (:meth:`_pump`), until every node ``parts`` lacks is in memory or
        known bad (:data:`READY`), none of those left will come
        (:data:`STUCK`), or the picture's time is up (:data:`LATE`) —
        unless it is cancelled first (:class:`ExportCancelled`)."""
        from georef.copc_loader import copc_loader
        loader = shot.loader() or copc_loader()
        total = sum(_points(cloud, needed) for cloud, needed, _l in parts)
        t0 = time.monotonic()
        try:
            while True:
                lacking = coming = False
                done = 0
                for cloud, needed, left in parts:
                    resident, bad = cloud.resident, cloud.bad_nodes
                    done += _points(cloud, [n for n in needed
                                            if n in resident or n in bad])
                    rest = [n for n in left
                            if n not in resident and n not in bad]
                    if rest:
                        lacking = True
                        if not coming and cloud.ready \
                                and loader.coming(cloud, rest):
                            coming = True
                # Cancel first: one taken in the tick that brought the
                # rest is still the user's last word, and nothing is
                # written.
                if self._cancel_asked():
                    self.cancelled = True
                    raise ExportCancelled()
                if not lacking:
                    return READY
                if not coming:
                    return STUCK
                now = time.monotonic()
                left_s = self.limit_s - (now - started)
                deadline = _deadline_left(now)
                if deadline is not None:
                    left_s = min(left_s, deadline)
                if left_s <= 0:
                    return LATE
                self._report(done, total, self.waited_s + now - t0)
                self._pump(loader, min(TICK_MS / 1000.0, left_s))
        finally:
            self.waited_s += time.monotonic() - t0

    def _cancel_asked(self) -> bool:
        dlg = self._dlg
        try:
            if dlg is not None and dlg.wasCanceled():
                return True
        except RuntimeError:
            pass
        fn = self._cancelled_fn
        return bool(fn is not None and fn())

    def _input_ok(self) -> bool:
        """Whether user input may run: only under the export's bar, on
        screen and modal over every window, which alone takes it then —
        its own, or the caller's it was given (``bar``: the video's). A
        wait with no bar (the AI bridge's) takes none, whatever else is
        up."""
        from PySide6.QtCore import Qt
        bar = self._dlg if self.dialog else (
            None if self._bar is None else self._bar())
        if bar is None:
            return False
        try:
            return bool(bar.isVisible()
                        and bar.windowModality() == Qt.ApplicationModal)
        except RuntimeError:            # deleted meanwhile
            return False

    def _pump(self, loader, timeout: float) -> None:
        """One tick of the wait: the events — user input only with a modal
        bar up (:meth:`_input_ok`) — then the loader's decoded batches taken
        in, waiting ``timeout`` seconds at most for one."""
        from PySide6.QtCore import QCoreApplication, QEventLoop
        QCoreApplication.processEvents(
            QEventLoop.AllEvents if self._input_ok()
            else QEventLoop.ExcludeUserInputEvents)
        loader.deliver_pending(timeout)

    def _report(self, done: int, total: int, waited_s: float) -> None:
        """The bar, once the export has waited :data:`DIALOG_DELAY_MS`."""
        if not self.dialog:
            return
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QProgressDialog

        from core.i18n import tr
        dlg = self._dlg
        if dlg is None:
            if waited_s * 1000.0 < DIALOG_DELAY_MS:
                return
            dlg = QProgressDialog("", tr("Cancel"), 0, 1000, self.parent)
            if self.title:
                dlg.setWindowTitle(self.title)
            dlg.setWindowModality(Qt.ApplicationModal)
            dlg.setMinimumDuration(0)
            dlg.setAutoClose(False)
            dlg.setAutoReset(False)
            self._dlg = dlg
            if not self._cursor:
                # The wait cursor of the export is not over Cancel.
                QApplication.setOverrideCursor(Qt.ArrowCursor)
                self._cursor = True
            dlg.show()
        dlg.setLabelText(tr(
            "Loading point cloud detail for the picture: {done:,} of "
            "{total:,} points", done=int(done), total=int(total)))
        dlg.setValue(int(round(1000.0 * done / total)) if total > 0 else 0)
