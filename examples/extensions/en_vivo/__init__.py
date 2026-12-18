# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""En vivo — share the model you are drawing with a link: guests watch it
change in their web browser and can leave comments on it.

No cloud and no account: a small server runs on this computer, and only
people on the same network who have the secret link get in. Guests follow
your camera or walk around on their own, and talk with you in a chat:
what they write (on a point of the model or not) comes to the panel, what
you answer there goes to every guest, and the conversation is kept in the
document. Stop sharing and the link stops working.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

KEY = "en_vivo"

TEXTS = {
    "es": {
        "panel": "En vivo",
        "start": "Compartir en vivo",
        "stop": "Dejar de compartir",
        "intro": "Comparte el modelo con un enlace: quien lo abra en su "
                 "navegador lo ve cambiar mientras dibujas. Solo funciona "
                 "en tu misma red y con el enlace secreto.",
        "comment": "Enlace para compartir (ver y conversar):",
        "copy": "Copiar",
        "camera": "Los invitados siguen mi cámara",
        "guests": "Invitados conectados: {n}",
        "comments": "Conversación",
        "say": "Escribe a los invitados…",
        "send": "Enviar",
        "me": "Autor",
        "go": "Ir al punto",
        "error": "No se pudo iniciar el servidor: {e}",
        "new": "Nuevo comentario de {name}: {text}",
    },
    "en": {
        "panel": "Live",
        "start": "Share live",
        "stop": "Stop sharing",
        "intro": "Share the model with a link: whoever opens it in a "
                 "browser sees it change while you draw. Only on your own "
                 "network, and only with the secret link.",
        "comment": "Link to share (view and chat):",
        "copy": "Copy",
        "camera": "Guests follow my camera",
        "guests": "Guests connected: {n}",
        "comments": "Conversation",
        "say": "Write to the guests…",
        "send": "Send",
        "me": "Author",
        "go": "Go to the point",
        "error": "The server could not start: {e}",
        "new": "New comment from {name}: {text}",
    },
}


def texts():
    try:
        from core.i18n import current_language
        lang = current_language()
    except Exception:  # noqa: BLE001
        lang = "en"
    return TEXTS.get(lang, TEXTS["es" if lang in ("es", "pt", "gl", "ca")
                                 else "en"])


def make_session(app):
    """The live-sharing session object (also used by the tests)."""
    from PySide6.QtCore import QObject, QTimer, Signal

    from .escena import SceneBlocks, camera_of, look_of
    from .servidor import LiveServer

    class Session(QObject):
        comment_in = Signal(dict)
        changed = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.app = app
            self.server = None
            self.blocks = SceneBlocks()
            self.follow_camera = True
            self._last_cam = None
            self._dirty = True
            self._timer = QTimer(self)
            self._timer.setInterval(500)        # at most twice a second
            self._timer.timeout.connect(self.tick)
            self.comment_in.connect(self._take_comment)
            app.on_document_changed(self._mark)

        @property
        def running(self) -> bool:
            return self.server is not None

        def start(self, host: str = "0.0.0.0", port: int = 0):
            if self.server is not None:
                return self.server
            self.server = LiveServer(host, port,
                                     on_comment=self.comment_in.emit)
            self.server.start()
            self._dirty = True
            self.tick()
            self._timer.start()
            self.changed.emit()
            return self.server

        def stop(self) -> None:
            if self.server is None:
                return
            self._timer.stop()
            self.server.stop()
            self.server = None
            self.changed.emit()

        def _mark(self) -> None:
            self._dirty = True

        def comments(self) -> list:
            data = self.app.document_data({}) or {}
            return list(data.get("comments", []))

        def tick(self) -> None:
            if self.server is None:
                return
            publish = {}
            # The author's style (background, edges, unpainted colours):
            # a change of style repaints the guests too.
            look = look_of(self.app.viewport, self.app.scene)
            if look != getattr(self, "_last_look", None):
                self._last_look = look
                publish["look"] = look
                self._dirty = True
            if self._dirty:
                self._dirty = False
                order = self.blocks.update(self.app.scene)
                from .escena import TEXTURES
                worn = {t for b in order
                        for t in self.blocks.blocks.get(b, {}).get("tex", ())}
                publish.update(order=order, blocks=self.blocks.blocks,
                               comments=self.comments(),
                               textures={t: TEXTURES[t] for t in worn
                                         if t in TEXTURES})
            if self.follow_camera:
                cam = camera_of(self.app.viewport)
                if cam != self._last_cam:
                    self._last_cam = cam
                    publish["camera"] = cam
            if publish:
                self.server.publish(**publish)

        def say(self, text: str, name: str = "") -> None:
            """The author's answer in the chat: to every guest, and kept in
            the document like theirs."""
            text = str(text).strip()
            if not text:
                return
            import time
            self._take_comment({"text": text[:1000], "name": name or "?",
                                "point": None, "time": time.time(),
                                "author": True})

        def _take_comment(self, comment: dict) -> None:
            data = self.app.document_data({}) or {}
            data["comments"] = list(data.get("comments", [])) + [comment]
            self.app.set_document_data(data)
            self._dirty = True
            self.changed.emit()

    return Session()


def _panel(app, session, t):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel,
                                   QLineEdit, QListWidget, QPushButton,
                                   QVBoxLayout, QWidget)
    w = QWidget()
    lay = QVBoxLayout(w)
    intro = QLabel(t["intro"])
    intro.setWordWrap(True)
    lay.addWidget(intro)
    button = QPushButton(t["start"])
    lay.addWidget(button)
    rows = {}
    # One link (Marco, 18-12): whoever gets it sees the model and talks.
    for kind in ("comment",):
        lay.addWidget(QLabel(t[kind]))
        row = QHBoxLayout()
        edit = QLineEdit()
        edit.setReadOnly(True)
        copy = QPushButton(t["copy"])
        copy.clicked.connect(lambda _=False, e=edit:
                             QGuiApplication.clipboard().setText(e.text()))
        row.addWidget(edit, 1)
        row.addWidget(copy)
        lay.addLayout(row)
        rows[kind] = (edit, copy)
    follow = QCheckBox(t["camera"])
    follow.setChecked(True)
    follow.toggled.connect(lambda on: setattr(session, "follow_camera", on))
    lay.addWidget(follow)
    guests = QLabel()
    lay.addWidget(guests)
    lay.addWidget(QLabel("<b>%s</b>" % t["comments"]))
    notes = QListWidget()
    notes.setWordWrap(True)
    lay.addWidget(notes, 1)
    talk = QHBoxLayout()
    say = QLineEdit()
    say.setPlaceholderText(t["say"])
    send = QPushButton(t["send"])

    def speak():
        if session.running and say.text().strip():
            session.say(say.text(), t["me"])
            say.clear()
    say.returnPressed.connect(speak)
    send.clicked.connect(speak)
    talk.addWidget(say, 1)
    talk.addWidget(send)
    lay.addLayout(talk)
    w._say = say                       # the tests type here

    def go(item):
        c = item.data(Qt.UserRole)
        if c and c.get("point"):
            from PySide6.QtGui import QVector3D
            cam = app.viewport.camera
            p = QVector3D(*c["point"])
            eye = cam.eye()
            app.place_camera((eye.x(), eye.y(), eye.z()), (p.x(), p.y(), p.z()))
    notes.itemDoubleClicked.connect(go)

    def refresh():
        on = session.running
        button.setText(t["stop"] if on else t["start"])
        links = session.server.links() if on else {"view": "", "comment": ""}
        say.setEnabled(on)
        send.setEnabled(on)
        for kind, (edit, copy) in rows.items():
            edit.setText(links[kind])
            copy.setEnabled(on)
        guests.setText(t["guests"].format(
            n=session.server.guest_count() if on else 0))
        notes.clear()
        for i, c in enumerate(session.comments(), 1):
            from PySide6.QtWidgets import QListWidgetItem
            pin = "📍 " if c.get("point") else ""
            item = QListWidgetItem(f"{i}. {pin}{c.get('name', '?')}: "
                                   f"{c.get('text', '')}")
            if c.get("author"):
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            item.setData(Qt.UserRole, c)
            item.setToolTip(t["go"])
            notes.addItem(item)
        notes.scrollToBottom()

    def toggle():
        if session.running:
            session.stop()
            return
        try:
            session.start()
        except OSError as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(w, t["panel"], t["error"].format(e=exc))
    button.clicked.connect(toggle)
    session.changed.connect(refresh)
    app.on_document_changed(refresh)
    from PySide6.QtCore import QTimer
    pulse = QTimer(w)
    pulse.setInterval(3000)
    pulse.timeout.connect(lambda: session.running and guests.setText(
        t["guests"].format(n=session.server.guest_count())))
    pulse.start()
    w.destroyed.connect(lambda *_: session.stop())
    refresh()
    return w


def draw_pins(app, session, viewport, painter) -> None:
    """While sharing, the guests' comments put on a point show in the view
    as the same numbered red pins they see on their phones (Marco, 18-12:
    «¿cómo sabe el que comparte qué punto es?»)."""
    if not session.running:
        return
    marks = [(i, c["point"]) for i, c in enumerate(session.comments(), 1)
             if c.get("point")]
    if not marks:
        return
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QPainterPath, QPen
    px, py, front = app.world_to_pixels([p for _i, p in marks])
    font = QFont(painter.font())
    font.setPixelSize(11)
    font.setBold(True)
    painter.setFont(font)
    painter.setRenderHint(painter.RenderHint.Antialiasing)
    for (i, _p), x, y, ok in zip(marks, px, py, front):
        if not ok:
            continue
        # A drop with its tip on the point, the number inside.
        tip = QPointF(float(x), float(y))
        c = QPointF(tip.x(), tip.y() - 17)
        drop = QPainterPath()
        drop.moveTo(tip)
        drop.lineTo(c.x() - 8, c.y() + 5)
        drop.arcTo(QRectF(c.x() - 10, c.y() - 10, 20, 20), 210, -240)
        drop.closeSubpath()
        painter.setPen(QPen(QColor(255, 255, 255), 1.5))
        painter.setBrush(QColor(0xE2, 0x22, 0x44))
        painter.drawPath(drop)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(QRectF(c.x() - 10, c.y() - 10, 20, 20),
                         Qt.AlignCenter, str(i))


def setup(app) -> None:
    t = texts()
    session = make_session(app)
    app.add_panel(t["panel"], _panel(app, session, t), icon="panel_live")
    app.add_overlay(lambda vp, painter: draw_pins(app, session, vp, painter))
    session.changed.connect(app.viewport.update)
    app._en_vivo = session
    try:
        from PySide6.QtWidgets import QApplication
        QApplication.instance().aboutToQuit.connect(session.stop)
    except Exception:  # noqa: BLE001
        pass
