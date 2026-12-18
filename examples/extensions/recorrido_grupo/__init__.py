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
                 "el suyo desde su computadora. Todos deben tener abierto "
                 "el mismo modelo y estar en la misma red.",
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
    },
    "en": {
        "panel": "Group walkthrough",
        "intro": "Several engineers in the same model: each person drives "
                 "their own from their computer. Everybody must have the "
                 "same model open and be on the same network.",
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
    },
    "pt": {
        "panel": "Passeio em grupo",
        "intro": "Vários engenheiros no mesmo modelo: cada pessoa conduz o "
                 "seu no próprio computador. Todos devem ter o mesmo modelo "
                 "aberto e estar na mesma rede.",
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
    import time

    from PySide6.QtCore import QObject, QTimer, Signal

    from .figuras import COLORS, Crowd, OwnVest
    from .red import Room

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
            self._seq = 0
            self._sent = 0.0
            self._hello = 0.0
            self._was_walking = False
            self._walk = None
            self._walk_since = 0.0
            self._aside = False
            self._timer = QTimer(self)
            self._timer.setInterval(30)
            self._timer.timeout.connect(self.tick)

        @property
        def running(self) -> bool:
            return self.room is not None

        def open(self, **kw):
            self.leave()
            self.room = Room(host=True, **kw)
            self._begin()
            return self.room

        def join(self, host: str, port: int, code: str, **kw):
            self.leave()
            self.room = Room(host=False, code=code, address=(host, port), **kw)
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
            self.crowd.follow([])
            self.own.restore()
            self.changed.emit()
            self.app.viewport.update()

        def tick(self) -> None:
            room = self.room
            if room is None:
                return
            now = time.monotonic()
            if now - self._hello >= HELLO_EVERY:
                self._hello = now
                room.hello(self.name, self.color)
                self.changed.emit()      # who is in, connected or not
            walk = find_walk(self.app.viewport)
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
            if self.crowd.moving:
                self.crowd.step()
                self.app.viewport.update()

    return Session()


def _panel(app, session, t):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QPixmap, QIcon
    from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit,
                                   QPushButton, QVBoxLayout, QWidget)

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
            room = session.open()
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
        for x in (open_btn, join_btn, paste):
            x.setEnabled(not on)
        leave_btn.setVisible(on)
        hosting = on and room.host
        for x in (invite_lbl, invite, copy_btn):
            x.setVisible(hosting)
        if not on:
            status.setText("")
            people.setText("")
            return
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
    session.changed.connect(refresh)
    w.destroyed.connect(lambda *_: session.leave())
    refresh()
    return w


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
    app.add_mesh_overlay(session.crowd.mesh)
    app.add_overlay(lambda vp, painter: draw_names(app, session, vp, painter))
    app._recorrido_grupo = session
    try:
        from PySide6.QtWidgets import QApplication
        QApplication.instance().aboutToQuit.connect(session.leave)
    except Exception:  # noqa: BLE001
        pass
