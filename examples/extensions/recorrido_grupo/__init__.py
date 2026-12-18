# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Recorrido en grupo — several engineers in the same model, each one
driven by a person on their own computer.

One person opens a room and passes the invitation it shows (``address:
port/CODE``) to the others on the same network; they paste it and join.
Then each one starts the Walkthrough (Camera ▸ Walkthrough ▸ Play) and
sees the others walk, run, sit and climb in the model, each with their
vest in their own colour and their name over their head. Everybody must
have the same model open: only where each one is goes round, never the
model.

No cloud and no account: the computers talk to each other directly, and
only those who have the room's code get in. Leave the room and nothing
is left behind: nothing is saved in the document.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("ingetrazo.plugins")

KEY = "recorrido_grupo"
SEND_EVERY = 1 / 15          # seconds between two states
HELLO_EVERY = 1.0

TEXTS = {
    "es": {
        "panel": "Recorrido en grupo",
        "intro": "Varios ingenieros en el mismo modelo: cada persona maneja "
                 "el suyo desde su computadora, en la misma red. Quien abre "
                 "la sala comparte su modelo; los demás lo reciben al entrar "
                 "y pueden señalar puntos.",
        "name": "Tu nombre:",
        "color": "Color del chaleco:",
        "open": "Abrir una sala",
        "join": "Unirme",
        "leave": "Salir de la sala",
        "invite": "Invitación (pásala a los demás):",
        "copy": "Copiar",
        "paste": "Pega aquí la invitación que te pasaron",
        "bad": "Esa invitación no es válida: debe verse así 192.168.1.5:47650/K7P2QX",
        "error": "No se pudo abrir la sala: {e}",
        "waiting": "Buscando la sala…",
        "in": "En la sala. Inicia el Recorrido para caminar con los demás.",
        "people": "Conectados: {names}",
        "nobody": "Todavía no llega nadie.",
        "walking": "camina",
        "idle": "no camina",
        "share": "Compartir mi modelo con los que entren",
        "shared": "Los que entran reciben tu modelo; lo que cambies les llega a los pocos segundos.",
        "getting": "Recibiendo el modelo de {name}…",
        "got": "Modelo de {name}: {model}. Tu copia se reemplaza cuando {name} lo cambia.",
        "later": "{name} cambió el modelo: se actualizará cuando salgas del recorrido.",
        "failed": "No se pudo recibir el modelo: {e}. Se vuelve a intentar…",
        "own": "{name} no comparte su modelo: abre el mismo modelo que él.",
        "point": "Señalar",
        "point_tip": "Haz clic en un punto del modelo: todos lo ven con tu color y tu nombre.",
        "unpoint": "Quitar mi señal",
    },
    "en": {
        "panel": "Group walkthrough",
        "intro": "Several engineers in the same model: each person drives "
                 "their own from their computer, on the same network. "
                 "Whoever opens the room shares the model; the others get "
                 "it when they join and can point at things.",
        "name": "Your name:",
        "color": "Vest colour:",
        "open": "Open a room",
        "join": "Join",
        "leave": "Leave the room",
        "invite": "Invitation (pass it to the others):",
        "copy": "Copy",
        "paste": "Paste the invitation you were given here",
        "bad": "That invitation is not valid: it looks like 192.168.1.5:47650/K7P2QX",
        "error": "The room could not be opened: {e}",
        "waiting": "Looking for the room…",
        "in": "In the room. Start the Walkthrough to walk with the others.",
        "people": "Connected: {names}",
        "nobody": "Nobody has come yet.",
        "walking": "walking",
        "idle": "not walking",
        "share": "Share my model with those who join",
        "shared": "Those who join get your model; what you change reaches them in a few seconds.",
        "getting": "Getting {name}'s model…",
        "got": "{name}'s model: {model}. Your copy is replaced when {name} changes it.",
        "later": "{name} changed the model: it is updated when you leave the walk.",
        "failed": "The model could not be received: {e}. Trying again…",
        "own": "{name} does not share the model: open the same model as theirs.",
        "point": "Point",
        "point_tip": "Click a point of the model: everybody sees it with your colour and name.",
        "unpoint": "Take my mark away",
    },
    "pt": {
        "panel": "Passeio em grupo",
        "intro": "Vários engenheiros no mesmo modelo: cada pessoa conduz o "
                 "seu no próprio computador, na mesma rede. Quem abre a sala "
                 "compartilha o modelo; os outros o recebem ao entrar e "
                 "podem apontar pontos.",
        "name": "Seu nome:",
        "color": "Cor do colete:",
        "open": "Abrir uma sala",
        "join": "Entrar",
        "leave": "Sair da sala",
        "invite": "Convite (passe aos outros):",
        "copy": "Copiar",
        "paste": "Cole aqui o convite que você recebeu",
        "bad": "Esse convite não é válido: deve ser assim 192.168.1.5:47650/K7P2QX",
        "error": "Não foi possível abrir a sala: {e}",
        "waiting": "Procurando a sala…",
        "in": "Na sala. Inicie o Passeio para caminhar com os outros.",
        "people": "Conectados: {names}",
        "nobody": "Ainda não chegou ninguém.",
        "walking": "caminha",
        "idle": "não caminha",
        "share": "Compartilhar meu modelo com quem entrar",
        "shared": "Quem entra recebe seu modelo; o que você mudar chega em poucos segundos.",
        "getting": "Recebendo o modelo de {name}…",
        "got": "Modelo de {name}: {model}. Sua cópia é substituída quando {name} o muda.",
        "later": "{name} mudou o modelo: será atualizado quando você sair do passeio.",
        "failed": "Não foi possível receber o modelo: {e}. Tentando de novo…",
        "own": "{name} não compartilha o modelo: abra o mesmo modelo.",
        "point": "Apontar",
        "point_tip": "Clique num ponto do modelo: todos o veem com sua cor e seu nome.",
        "unpoint": "Tirar minha marca",
    },
}


def texts():
    try:
        from core.i18n import current_language
        lang = current_language()
    except Exception:  # noqa: BLE001
        lang = "en"
    return TEXTS.get(lang, TEXTS["es" if lang in ("es", "gl", "ca")
                                 else "en"])


def my_name() -> str:
    """The computer's user name, as a first guess at the person's."""
    # Not getpass: a frozen IngeTrazo carries only the standard modules its
    # own code imports, and an extension from the catalog may not add any.
    for key in ("USERNAME", "USER", "LOGNAME"):
        if os.environ.get(key):
            return os.environ[key][:40]
    return "?"


def find_walk(viewport):
    """The Walkthrough's walk while it is playing, or None. It draws its
    engineer through a mesh overlay: that one is the walk."""
    for fn in list(getattr(viewport, "_ext_mesh_overlays", ()) or ()):
        walk = getattr(fn, "__self__", None)
        if (walk is not None and getattr(walk, "playing", False)
                and hasattr(walk, "figure") and hasattr(walk, "heading")
                and getattr(walk, "pos", None) is not None):
            return walk
    return None


def walk_state(walk):
    """``(feet, heading, rots, pos)`` of the walk's engineer now, or None."""
    frame = getattr(walk, "_frame", None)
    if frame is None:
        return None
    import numpy as np
    feet = np.array(walk.pos, dtype=float)
    feet[2] = getattr(walk, "draw_z", feet[2])
    rots, pos = frame
    return feet, float(walk.heading), rots, pos


def make_room(walk, me: int, others, everybody=(), *, near: float = 0.6,
              aside: float = 1.0) -> bool:
    """Everybody starts where the model's 2D engineer stands: one on top of
    another. ``others`` is ``[(id, feet)]`` of those walking, ``everybody``
    the ids of all in the room. When someone stands within ``near``, each
    takes his place in the room's order (by id, the same on every
    computer): the first stays, the second steps ``aside`` to his right,
    the third twice as far… (to the left when a wall is there, sliding
    along walls as his own walk does). True when he moved."""
    import math
    mover = getattr(walk, "_move", None)
    if mover is None or getattr(walk, "pos", None) is None:
        return False
    x, y = float(walk.pos[0]), float(walk.pos[1])
    together = [pid for pid, p in others
                if math.hypot(p[0] - x, p[1] - y) < near]
    ids = set(everybody) | {pid for pid, _p in others}
    slot = sum(1 for pid in ids if pid < me)
    if not together or slot == 0:
        return False
    h = float(getattr(walk, "heading", 0.0))
    for side in (-1.0, 1.0):              # right first
        dx = math.cos(h + side * math.pi / 2)
        dy = math.sin(h + side * math.pi / 2)
        try:
            gone = mover(dx, dy, aside * slot)
        except Exception:  # noqa: BLE001 — another IngeTrazo's walk
            return False
        if gone and gone > 0.3:
            return True
    return False


def make_session(app):
    """The room session (also used by the tests)."""
    import queue
    import tempfile
    import threading
    import time
    from pathlib import Path

    from PySide6.QtCore import QObject, QTimer, Signal

    from .figuras import COLORS, Crowd, OwnVest
    from .red import ModelServer, Room, fetch_model

    class Session(QObject):
        changed = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.app = app
            self.room = None
            self.crowd = Crowd()
            self.own = OwnVest()
            self.name = my_name()
            self.color = COLORS[0]
            self.mark = None             # the point I point at
            self._seq = 0
            self._sent = 0.0
            self._hello = 0.0
            self._was_walking = False
            self._walk = None
            self._walk_since = 0.0
            self._aside = False
            # The model shared by the room. The host: a copy of it saved
            # for the guests (``model_v`` counts the copies); a guest: the
            # copy it got, open in a tab of its own.
            self.scene = None            # the room's model here
            self.model_v = 0
            self.model_name = ""
            self.server = None
            self._folder = None
            self._copy = None
            self._dirty = False
            self._changed_at = 0.0
            self.guest_doc = None
            self.got_v = 0
            self.waiting_v = 0           # a newer copy, kept for after the walk
            self.fetching = False
            self.fetch_error = ""
            self._retry_at = 0.0
            self._fetched = queue.Queue()
            self._timer = QTimer(self)
            self._timer.setInterval(30)
            self._timer.timeout.connect(self.tick)
            hook = getattr(app, "on_document_changed", None)
            if hook is not None:
                hook(self._doc_changed)

        @property
        def running(self) -> bool:
            return self.room is not None

        # ---- opening, joining, leaving ----------------------------------
        def open(self, *, share_model: bool = True, **kw):
            self.leave()
            self.room = Room(host=True, **kw)
            if share_model:
                self.scene = getattr(self.app, "scene", None)
                self.model_name = self._document_name()
                self._folder = Path(tempfile.mkdtemp(prefix="itz-grupo-"))
                self._save_now()
                self.server = ModelServer(
                    self.room.code, lambda: self._copy,
                    bind=kw.get("bind", "0.0.0.0"), port=self.room.port)
            self._begin()
            return self.room

        def join(self, host: str, port: int, code: str, **kw):
            self.leave()
            self.room = Room(host=False, code=code, address=(host, port), **kw)
            self._folder = Path(tempfile.mkdtemp(prefix="itz-grupo-"))
            self._begin()
            return self.room

        def _begin(self) -> None:
            self._hello = 0.0
            self._timer.start()
            self.tick()
            self.changed.emit()

        def leave(self) -> None:
            if self.room is None:
                return
            self._timer.stop()
            try:
                self.room.close()
            finally:
                self.room = None
            if self.server is not None:
                self.server.stop()
                self.server = None
            self.scene = self._copy = None
            self._digest = None
            self.model_v = self.got_v = self.waiting_v = 0
            self.mark = None
            self.fetch_error = ""
            # The guest's copy stays open (it may want to look at it
            # still); it is only no longer the room's.
            self.guest_doc = None
            self.crowd.follow([])
            self.own.restore()
            self.changed.emit()
            self.app.viewport.update()

        # ---- the host's model ---------------------------------------------
        def _document_name(self) -> str:
            win = getattr(self.app, "window", None)
            doc = getattr(win, "active_document", lambda: None)()
            name = getattr(doc, "display_name", lambda: "")() if doc else ""
            return Path(str(name)).stem if name else "modelo"

        def _doc_changed(self) -> None:
            if self.room is not None and self.room.host and self.scene is not None \
                    and getattr(self.app, "scene", None) is self.scene:
                self._dirty = True
                self._changed_at = time.monotonic()

        def save_copy(self, path: Path) -> None:
            """Write the room's model to ``path`` (the tests replace it)."""
            from formats.igz import save_scene
            save_scene(self.scene, path)

        def _save_now(self) -> None:
            """A new copy for the guests — only when the model really
            changed: the same bytes as the last copy (a walk that hid and
            showed the 2D engineer, a tab brought to the front) keep the
            version, so nobody reloads for nothing."""
            if self.scene is None:
                return
            import hashlib
            path = self._folder / f"modelo-{self.model_v + 1}.igz"
            # His own walk hides the model's 2D engineer while it lasts:
            # the copy keeps it, where the guests' walks start.
            walk = find_walk(self.app.viewport)
            hidden = getattr(walk, "_hidden_figure", None) if walk else None
            if hidden is not None:
                hidden.hidden = False
            try:
                self.save_copy(path)
            except Exception:  # noqa: BLE001 — keep the last good copy
                log.exception("recorrido_grupo: could not save the copy")
                return
            finally:
                if hidden is not None:
                    hidden.hidden = True
            self._dirty = False
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest == getattr(self, "_digest", None):
                path.unlink(missing_ok=True)
                return
            self._digest = digest
            self.model_v += 1
            old, self._copy = self._copy, str(path)
            if old and old != self._copy:
                try:
                    Path(old).unlink()
                except OSError:
                    pass

        def model_info(self):
            if self.server is None or not self._copy:
                return None
            return {"v": self.model_v, "name": self.model_name,
                    "port": self.server.port}

        # ---- the guest's copy ---------------------------------------------
        def host_peer(self):
            room = self.room
            if room is None or room.host:
                return None
            for p in room.peers.values():
                if p.model is not None:
                    return p
            return None

        def _fetch(self, v: int, info) -> None:
            room = self.room
            self.fetching = True
            self.fetch_error = ""
            dest = self._folder / f"{info['name']}.igz"
            host, code = room.server[0], room.code

            def run():
                try:
                    fetch_model(host, info["port"], code, str(dest))
                    self._fetched.put((v, str(dest), ""))
                except Exception as e:  # noqa: BLE001
                    self._fetched.put((v, None, str(e)))
            threading.Thread(target=run, daemon=True).start()

        def open_copy(self, path: str):
            """Open the copy in a tab of its own, in place of the last one
            (the tests replace it). Returns the document."""
            win = self.app.window
            if self.guest_doc is not None and self.guest_doc in win.documents():
                win.close_document(self.guest_doc, ask=False)
            if not win.open_path(Path(path)):
                raise OSError("the model could not be opened")
            return win.active_document()

        def _take_fetched(self) -> None:
            try:
                v, path, error = self._fetched.get_nowait()
            except queue.Empty:
                return
            self.fetching = False
            if path is None:
                self.fetch_error = error
                self._retry_at = time.monotonic() + 5.0
                self.changed.emit()
                return
            try:
                self.guest_doc = self.open_copy(path)
            except Exception as e:  # noqa: BLE001
                log.exception("recorrido_grupo: could not open the copy")
                self.fetch_error = str(e)
                self._retry_at = time.monotonic() + 30.0
                self.changed.emit()
                return
            self.got_v = v
            self.fetch_error = ""
            self.scene = getattr(self.app, "scene", None)
            self._walk = None            # a new model: a new start
            self.changed.emit()

        # ---- pointing -------------------------------------------------------
        def point_at(self, point) -> None:
            self.mark = (None if point is None
                         else tuple(float(c) for c in point))
            self._hello = 0.0            # tell the others now
            self.app.viewport.update()

        def marks(self):
            """``[(name, colour, point)]``: mine and the others'."""
            out = []
            if self.mark is not None:
                out.append((self.name, self.color, self.mark))
            if self.room is not None:
                out += [(p.name, p.color, p.mark)
                        for p in self.room.peers.values()
                        if p.mark is not None]
            return out

        def here(self) -> bool:
            """The view in front shows the room's model (the others are
            drawn only there)."""
            return self.scene is None or getattr(self.app, "scene",
                                                 None) is self.scene

        # ---- every frame ----------------------------------------------------
        def tick(self) -> None:
            room = self.room
            if room is None:
                return
            now = time.monotonic()
            if (room.host and self._dirty and room.peers
                    and now - self._changed_at > 1.5):
                self._save_now()
                self._hello = 0.0
            if now - self._hello >= HELLO_EVERY:
                self._hello = now
                room.hello(self.name, self.color, self.mark,
                           self.model_info())
                self.changed.emit()      # who is in, connected or not
            walk = find_walk(self.app.viewport) if self.here() else None
            state = walk_state(walk) if walk is not None else None
            if walk is not None:
                self.own.paint(walk.figure, self.color)
                if walk is not self._walk:
                    self._walk, self._walk_since = walk, now
                    self._aside = False
                if (not self._aside and now - self._walk_since < 5.0
                        and make_room(walk, room.me, [
                            (pid, f.position) for pid, f in
                            self.crowd.figures.items()
                            if f.position is not None], room.peers.keys())):
                    self._aside = True
                    state = walk_state(walk)
            if state is not None and now - self._sent >= SEND_EVERY:
                self._sent = now
                self._seq += 1
                room.state(self._seq, *state)
                self._was_walking = True
            elif state is None and self._was_walking:
                room.still()
                self._was_walking = False
            if room.poll():
                self.crowd.follow(room.peers.values())
                self.changed.emit()
            # A guest: the host's model, and each newer copy of it — not in
            # the middle of a walk (it would end it), but as soon as it ends.
            host = self.host_peer()
            if host is not None and not self.fetching:
                v = host.model["v"]
                if v > self.got_v and now >= self._retry_at:
                    if find_walk(self.app.viewport) is not None:
                        if self.waiting_v != v:
                            self.waiting_v = v
                            self.changed.emit()
                    else:
                        self.waiting_v = 0
                        self._fetch(v, host.model)
            self._take_fetched()
            if self.crowd.moving:
                self.crowd.step()
                self.app.viewport.update()

    return Session()


def model_text(session, t) -> str:
    """What the panel says about the room's model."""
    room = session.room
    if room is None:
        return ""
    if room.host:
        return t["shared"] if session.server is not None else ""
    host = session.host_peer()
    if host is None:
        names = [p.name for p in room.peers.values()]
        return t["own"].format(name=names[0]) if names and room.connected \
            else ""
    if session.waiting_v:
        return t["later"].format(name=host.name)
    if session.fetch_error:
        return t["failed"].format(e=session.fetch_error)
    if session.fetching or not session.got_v:
        return t["getting"].format(name=host.name)
    return t["got"].format(name=host.name, model=host.model["name"])


def _pointer_class():
    from PySide6.QtCore import QEvent, QObject, Qt, Signal
    from PySide6.QtWidgets import QApplication

    class Pointer(QObject):
        """While «Point» is pressed, a click in the 3D view (a press and a
        release without moving) marks the model's point under it; a drag
        still turns the camera."""
        done = Signal()

        def __init__(self, app, session) -> None:
            super().__init__()
            self.app, self.session = app, session
            self.armed = False
            self._down = None

        def arm(self, on: bool) -> None:
            qapp = QApplication.instance()
            if on and not self.armed:
                qapp.installEventFilter(self)
            elif not on and self.armed:
                qapp.removeEventFilter(self)
            self.armed = bool(on)
            self._down = None

        def eventFilter(self, obj, event):  # noqa: N802
            if obj is not self.app.viewport or not self.session.running:
                return False
            kind = event.type()
            # Walking, the press and the release also reach the walk (a
            # drag turns his camera); drawing, they are ours alone, so no
            # tool starts a line or selects where one points.
            mine = find_walk(self.app.viewport) is None
            if kind == QEvent.MouseButtonPress and \
                    event.button() == Qt.LeftButton:
                self._down = event.position()
                return mine
            if kind == QEvent.MouseMove and self._down is not None:
                return mine
            if kind == QEvent.MouseButtonRelease and self._down is not None \
                    and event.button() == Qt.LeftButton:
                at, down, self._down = event.position(), self._down, None
                if (at - down).manhattanLength() <= 6:
                    point = self.pick(at.x(), at.y())
                    if point is not None:
                        self.session.point_at(point)
                        self.done.emit()
                return mine
            return False

        def pick(self, x: float, y: float):
            ray = self.app.pixel_to_ray(x, y)
            if ray is None:
                return None
            origin, d = ray
            hit = self.app.cast_ray(origin, d)
            if hit is None:
                return None
            return tuple(o + c * hit for o, c in zip(origin, d))

    return Pointer


def Pointer(app, session):  # noqa: N802 — a class made on first use
    return _pointer_class()(app, session)


def _panel(app, session, t):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QPixmap, QIcon
    from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel,
                                   QLineEdit, QPushButton, QVBoxLayout,
                                   QWidget)

    from .figuras import COLORS
    from .red import lan_address, parse_invitation

    settings = QSettings()
    session.name = str(settings.value(f"{KEY}/name", session.name) or
                       session.name)
    import random
    try:
        stored = settings.value(f"{KEY}/color")
        index = (int(stored) if stored is not None
                 else random.randrange(len(COLORS)))
        session.color = COLORS[index % len(COLORS)]
    except (TypeError, ValueError):
        pass

    w = QWidget()
    lay = QVBoxLayout(w)
    intro = QLabel(t["intro"])
    intro.setWordWrap(True)
    lay.addWidget(intro)

    row = QHBoxLayout()
    row.addWidget(QLabel(t["name"]))
    name = QLineEdit(session.name)
    name.setMaxLength(40)
    row.addWidget(name, 1)
    lay.addLayout(row)

    row = QHBoxLayout()
    row.addWidget(QLabel(t["color"]))
    color = QComboBox()
    for c in COLORS:
        pix = QPixmap(28, 14)
        pix.fill(QColor.fromRgbF(*c))
        color.addItem(QIcon(pix), "")
    color.setCurrentIndex(COLORS.index(session.color)
                          if session.color in COLORS else 0)
    row.addWidget(color, 1)
    lay.addLayout(row)

    share = QCheckBox(t["share"])
    share.setChecked(True)
    lay.addWidget(share)
    open_btn = QPushButton(t["open"])
    lay.addWidget(open_btn)
    paste = QLineEdit()
    paste.setPlaceholderText(t["paste"])
    row = QHBoxLayout()
    row.addWidget(paste, 1)
    join_btn = QPushButton(t["join"])
    row.addWidget(join_btn)
    lay.addLayout(row)

    invite_lbl = QLabel(t["invite"])
    lay.addWidget(invite_lbl)
    row = QHBoxLayout()
    invite = QLineEdit()
    invite.setReadOnly(True)
    row.addWidget(invite, 1)
    copy_btn = QPushButton(t["copy"])
    row.addWidget(copy_btn)
    lay.addLayout(row)

    status = QLabel()
    status.setWordWrap(True)
    status.setTextInteractionFlags(Qt.TextSelectableByMouse)
    lay.addWidget(status)
    people = QLabel()
    people.setWordWrap(True)
    lay.addWidget(people)
    model = QLabel()
    model.setWordWrap(True)
    lay.addWidget(model)
    row = QHBoxLayout()
    point_btn = QPushButton(t["point"])
    point_btn.setCheckable(True)
    point_btn.setToolTip(t["point_tip"])
    row.addWidget(point_btn)
    unpoint_btn = QPushButton(t["unpoint"])
    row.addWidget(unpoint_btn)
    lay.addLayout(row)
    leave_btn = QPushButton(t["leave"])
    lay.addWidget(leave_btn)
    lay.addStretch(1)

    def keep_name():
        session.name = name.text().strip() or my_name()
        settings.setValue(f"{KEY}/name", session.name)
        session._hello = 0.0

    def keep_color(i):
        session.color = COLORS[i]
        settings.setValue(f"{KEY}/color", i)
        session._hello = 0.0

    def do_open():
        keep_name()
        try:
            room = session.open(share_model=share.isChecked())
        except OSError as e:
            status.setText(t["error"].format(e=e))
            return
        invite.setText(room.invitation(lan_address()))

    def do_join():
        keep_name()
        got = parse_invitation(paste.text())
        if got is None:
            status.setText(t["bad"])
            return
        try:
            session.join(*got)
        except OSError as e:
            status.setText(t["error"].format(e=e))

    def refresh():
        room = session.room
        on = room is not None
        for x in (open_btn, join_btn, paste, share):
            x.setEnabled(not on)
        leave_btn.setVisible(on)
        point_btn.setVisible(on)
        unpoint_btn.setVisible(on and session.mark is not None)
        if not on and point_btn.isChecked():
            point_btn.setChecked(False)
        hosting = on and room.host
        for x in (invite_lbl, invite, copy_btn):
            x.setVisible(hosting)
        if not on:
            status.setText("")
            people.setText("")
            model.setText("")
            return
        model.setText(model_text(session, t))
        status.setText(t["in"] if room.connected else t["waiting"])
        names = [f"{p.name} ({t['walking'] if p.state is not None else t['idle']})"
                 for p in room.peers.values()]
        people.setText(t["people"].format(names=", ".join(names)) if names
                       else t["nobody"])

    name.editingFinished.connect(keep_name)
    color.currentIndexChanged.connect(keep_color)
    open_btn.clicked.connect(do_open)
    join_btn.clicked.connect(do_join)
    paste.returnPressed.connect(do_join)
    copy_btn.clicked.connect(
        lambda: QGuiApplication.clipboard().setText(invite.text()))
    leave_btn.clicked.connect(session.leave)
    pointer = Pointer(app, session)
    point_btn.toggled.connect(pointer.arm)
    pointer.done.connect(refresh)
    unpoint_btn.clicked.connect(lambda: (session.point_at(None), refresh()))
    session.changed.connect(refresh)
    w.destroyed.connect(lambda *_: session.leave())
    refresh()
    return w


def draw_marks(app, session, painter) -> None:
    """The points people point at: a drop of their colour with its tip on
    the point, their name beside it."""
    marks = session.marks()
    if not marks:
        return
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainterPath, QPen
    px, py, front = app.world_to_pixels([p for _n, _c, p in marks])
    font = QFont(painter.font())
    font.setPixelSize(12)
    font.setBold(True)
    painter.setFont(font)
    metrics = QFontMetricsF(font)
    painter.setRenderHint(painter.RenderHint.Antialiasing)
    for (name, color, _p), x, y, ok in zip(marks, px, py, front):
        if not ok:
            continue
        fill = QColor.fromRgbF(*color)
        tip = QPointF(float(x), float(y))
        c = QPointF(tip.x(), tip.y() - 22)
        drop = QPainterPath()
        drop.moveTo(tip)
        drop.lineTo(c.x() - 10, c.y() + 6)
        drop.arcTo(QRectF(c.x() - 12, c.y() - 12, 24, 24), 210, -240)
        drop.closeSubpath()
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.setBrush(fill)
        painter.drawPath(drop)
        painter.setBrush(QColor(255, 255, 255))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(c, 4.5, 4.5)
        wide = metrics.horizontalAdvance(name) + 12
        box = QRectF(c.x() + 15, c.y() - 9, wide, 18)
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 5, 5)
        dark = fill.lightnessF() > 0.6
        painter.setPen(QColor(20, 20, 20) if dark else QColor(255, 255, 255))
        painter.drawText(box, Qt.AlignCenter, name)


def draw_room(app, session, viewport, painter) -> None:
    """Over the room's model only: the others' names and everybody's marks."""
    if not session.running or not session.here():
        return
    draw_names(app, session, viewport, painter)
    draw_marks(app, session, painter)


def draw_names(app, session, viewport, painter) -> None:
    """Each other engineer's name over his head, on a tag of his colour."""
    labels = session.crowd.labels()
    if not labels:
        return
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetricsF

    px, py, front = app.world_to_pixels([p for _n, _c, p in labels])
    font = QFont(painter.font())
    font.setPixelSize(12)
    font.setBold(True)
    painter.setFont(font)
    metrics = QFontMetricsF(font)
    painter.setRenderHint(painter.RenderHint.Antialiasing)
    boxes = []
    for (name, color, _p), x, y, ok in zip(labels, px, py, front):
        if ok:
            wide = metrics.horizontalAdvance(name) + 12
            boxes.append((QRectF(float(x) - wide / 2, float(y) - 22, wide, 18),
                          name, color))
    # Two people side by side: their tags go one over the other, not on top.
    boxes.sort(key=lambda b: -b[0].top())
    placed = []
    for box, name, color in boxes:
        while any(box.intersects(o) for o in placed):
            box.translate(0, -20)
        placed.append(box)
        fill = QColor.fromRgbF(*color)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 5, 5)
        dark = fill.lightnessF() > 0.6
        painter.setPen(QColor(20, 20, 20) if dark else QColor(255, 255, 255))
        painter.drawText(box, Qt.AlignCenter, name)


def setup(app) -> None:
    t = texts()
    session = make_session(app)
    app.add_panel(t["panel"], _panel(app, session, t), icon="panel_live")
    app.add_mesh_overlay(
        lambda vp: session.crowd.mesh(vp) if session.here() else None)
    app.add_overlay(lambda vp, painter: draw_room(app, session, vp, painter))
    app._recorrido_grupo = session
    try:
        from PySide6.QtWidgets import QApplication
        QApplication.instance().aboutToQuit.connect(session.leave)
    except Exception:  # noqa: BLE001
        pass
