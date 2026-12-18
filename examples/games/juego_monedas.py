# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Coin hunt — a small game in your own model, and the template to make yours.

A ball rolls through the open model: collect the coins before the time is
up. It goes up stairs, stops at walls, pushes a crate and never touches the
document. The code is short and says what each part does: copy it to start a
game of your own.

W A S D or the left stick roll it, Space or A jumps, the mouse looks round,
Esc leaves.

THE PARTS OF A GAME (docs/plugins.md, «Games, mechanisms and animation»):

- ``app.collision_world()`` — the model as something solid;
- ``Body`` — a ball or a person with weight in it;
- ``app.add_moving_object(shape)`` — what is drawn, kept on the graphics
  card; ``place()`` it every frame;
- ``app.tone()`` / ``app.sound()`` — sounds;
- ``app.add_overlay(fn)`` — the score, painted over the view;
- ``app.start_session(game)`` — calls ``on_frame`` ~60 times a second and
  gives the keys, the mouse and the pad. Esc always ends it.
"""
from __future__ import annotations

import math
import random
import tempfile
from pathlib import Path

import numpy as np

from core.game import Body, box, cylinder, placement, sphere

# ---- the rules: change these first --------------------------------------------
COINS = 8
SECONDS = 90
RADIUS = 0.30           # of the ball, metres
SPEED = 5.0             # metres a second
JUMP = 5.0              # 1.3 m up
FIELD = 9.0             # the coins are this near the start

W, A, S, D, SPACE, ENTER = 0x57, 0x41, 0x53, 0x44, 0x20, 0x01000004

TEXTS = {
    "es": {"play": "Jugar a las monedas", "coins": "Monedas", "time": "Tiempo",
           "won": "¡Ganaste!", "lost": "Se acabó el tiempo",
           "again": "Intro: otra vez · Esc: salir",
           "keys": "W A S D: rodar · Espacio: saltar · Ratón: mirar · Esc: salir"},
    "en": {"play": "Play coin hunt", "coins": "Coins", "time": "Time",
           "won": "You won!", "lost": "Time is up",
           "again": "Enter: again · Esc: leave",
           "keys": "W A S D: roll · Space: jump · Mouse: look · Esc: leave"},
}


def texts():
    from core.i18n import current_language
    return TEXTS.get(current_language(), TEXTS["en"])


def ball_picture() -> str:
    """The ball's picture, painted here so that the game is one file. With
    one of your own: ``str(Path(__file__).with_name("ball.png"))``."""
    from PySide6.QtGui import QColor, QImage, QPainter
    path = Path(tempfile.gettempdir()) / "ingetrazo-coin-hunt-ball.png"
    image = QImage(256, 128, QImage.Format_RGB32)
    image.fill(QColor("#f07a28"))
    p = QPainter(image)
    for i in range(0, 8, 2):
        p.fillRect(i * 32, 0, 32, 128, QColor("#fff4e8"))
    p.fillRect(0, 58, 256, 12, QColor("#26324a"))
    p.end()
    image.save(str(path))
    return str(path)


class Game:
    """One round. ``on_frame``, ``on_key``… are called by the session."""

    def __init__(self, app, start) -> None:
        self.app, self.t = app, texts()
        self.start = start
        self.world = app.collision_world()
        self.world.ground_plane(0.0)         # in case the model has no floor
        self.ball = app.add_moving_object(sphere(RADIUS, 24),
                                          texture=ball_picture())
        self.coin = app.add_moving_object(
            cylinder(0.22, 0.05).moved(placement(roll=math.pi / 2)),
            color=(1.0, 0.78, 0.12))
        self.coin.visible = False            # the mould the others copy
        self.crate = app.add_moving_object(box(0.7, 0.7, 0.7, base=True),
                                           color=(0.62, 0.42, 0.24))
        self.crate_solid = self.crate.collide_in(self.world)
        self.ping = app.tone([(880, 0.06), (1320, 0.14)])
        self.hop = app.tone([(300, 0.05), (420, 0.07)], volume=0.3)
        self.tune = app.tone([(523, .12), (659, .12), (784, .12), (1047, .3)])
        self.fail = app.tone([(330, .2), (262, .2), (196, .4)], kind="square",
                             volume=0.3)
        self.keys: set = set()
        self.pad = (0.0, 0.0)
        self.look = (0.0, 0.0)
        self.yaw, self.pitch = 0.0, 0.35
        self.coins: list = []
        self.begin()

    # ---- a round ------------------------------------------------------------
    def begin(self) -> None:
        self.body = Body(self.world, self.start, radius=RADIUS, step=0.25)
        self.roll = np.eye(4)
        self.left = float(SECONDS)
        self.clock = 0.0
        self.over = None                     # "won" / "lost"
        for coin in self.coins:
            coin[0].remove()
        self.coins = []
        self.crate_at = self.free_spot(0.5) or self.start
        self.crate_body = Body(self.world, self.crate_at, radius=0.35,
                               ignore=[self.crate_solid])
        for _ in range(COINS):
            spot = self.free_spot(0.3)
            if spot is not None:
                coin = self.coin.copy()
                coin.visible = True
                self.coins.append((coin, spot))
        self.total = len(self.coins)

    def free_spot(self, room: float):
        """A place near the start where something ``room`` wide stands: it is
        dropped from above, on the floor it finds."""
        x0, y0, z0 = self.start
        for _ in range(60):
            a, r = random.uniform(0, 2 * math.pi), random.uniform(2, FIELD)
            at = (x0 + r * math.cos(a), y0 + r * math.sin(a), z0 + 0.5)
            if self.world.touching((at[0], at[1], at[2] + room), room):
                continue
            spot, standing = self.world.drop(at, 4.0, room)
            if standing:
                return spot
        return None

    # ---- every frame ----------------------------------------------------------
    def on_frame(self, dt: float) -> None:
        self.clock += dt
        self.yaw -= self.look[0] * 2.5 * dt
        self.pitch = min(1.3, max(0.05, self.pitch - self.look[1] * 1.8 * dt))
        if self.over is None:
            self.left = max(0.0, self.left - dt)
            if self.left <= 0.0:
                self.finish("lost")
        self.move_ball(dt)
        self.move_crate(dt)
        self.move_coins()
        self.move_camera()

    def move_ball(self, dt) -> None:
        ahead = (W in self.keys) - (S in self.keys) + self.pad[1]
        right = (D in self.keys) - (A in self.keys) + self.pad[0]
        size = math.hypot(ahead, right)
        if size > 1.0:
            ahead, right = ahead / size, right / size
        if self.over:
            ahead = right = 0.0
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        want = ((ahead * c + right * s) * SPEED, (ahead * s - right * c) * SPEED)
        vx, vy, _vz = self.body.velocity
        k = min(1.0, dt * (6.0 if self.body.on_ground else 1.5))
        self.body.walk(vx + (want[0] - vx) * k, vy + (want[1] - vy) * k)
        was = self.body.position
        self.body.update(dt)
        now = self.body.position
        if now[2] < self.start[2] - 30.0:    # off the world: back to the start
            self.body.position = self.start
            self.body.velocity[:] = [0.0, 0.0, 0.0]
        # It rolls by what it went: the picture on it turns with it.
        dx, dy = now[0] - was[0], now[1] - was[1]
        gone = math.hypot(dx, dy)
        if gone > 1e-6:
            self.roll = placement(axis=(-dy, dx, 0.0),
                                  angle=gone / RADIUS) @ self.roll
        self.ball.place(matrix=placement(self.body.centre) @ self.roll)

    def move_crate(self, dt) -> None:
        """Pushed by the ball, and as solid as the model."""
        crate = self.crate_body
        if self.crate_solid in self.body.touched:
            bx, by, _ = self.body.position
            cx, cy, _ = crate.position
            far = math.hypot(cx - bx, cy - by) or 1.0
            crate.walk((cx - bx) / far * 1.5, (cy - by) / far * 1.5)
        else:
            crate.walk(0.0, 0.0)
        crate.update(dt)
        self.crate.place(crate.position)

    def move_coins(self) -> None:
        bx, by, bz = self.body.centre
        for pair in list(self.coins):
            coin, (x, y, z) = pair
            z += 0.4 + 0.08 * math.sin(self.clock * 3 + x)
            coin.place((x, y, z), yaw=self.clock * 2.5 + y)
            if math.dist((x, y, z), (bx, by, bz)) < RADIUS + 0.3:
                coin.remove()
                self.coins.remove(pair)
                self.ping.play()
                if not self.coins and self.over is None:
                    self.finish("won")

    def move_camera(self) -> None:
        x, y, z = self.body.centre
        z += 0.4
        back = (-math.cos(self.yaw) * math.cos(self.pitch),
                -math.sin(self.yaw) * math.cos(self.pitch),
                math.sin(self.pitch))
        far = 4.5
        wall = self.app.cast_ray((x, y, z), back, reach=far)
        if wall is not None:
            far = max(0.6, wall - 0.2)       # never behind a wall
        self.app.place_camera((x + back[0] * far, y + back[1] * far,
                               z + back[2] * far), (x, y, z))

    def finish(self, how: str) -> None:
        self.over = how
        (self.tune if how == "won" else self.fail).play()

    # ---- what the player does ----------------------------------------------------
    def on_key(self, key, pressed, _modifiers, _text) -> None:
        key = int(key)
        (self.keys.add if pressed else self.keys.discard)(key)
        if pressed and key == SPACE:
            self.jump()
        elif pressed and key == ENTER and self.over:
            self.begin()

    def jump(self) -> None:
        if self.over is None and self.body.jump(JUMP):
            self.hop.play()

    def on_look(self, dx, dy) -> None:
        self.yaw -= dx * 0.004
        self.pitch = min(1.3, max(0.05, self.pitch + dy * 0.004))

    def on_gamepad(self, sample, _dt) -> bool:
        self.pad = (sample.left_x, sample.left_y)
        self.look = (sample.right_x, sample.right_y)
        return True

    def on_gamepad_button(self, name, down) -> bool:
        if down and name == "a":
            self.begin() if self.over else self.jump()
        elif down and name == "start":
            self.app.session().end()
        return True

    # ---- the score -----------------------------------------------------------------
    def paint(self, viewport, painter) -> None:
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QFont
        t = self.t

        def line(text, y, size, color="#ffffff"):
            painter.setFont(QFont(painter.font().family(), size, QFont.Bold))
            for shift, pen in ((1.5, QColor(0, 0, 0, 170)), (0, QColor(color))):
                painter.setPen(pen)
                painter.drawText(QRectF(shift, y + shift, viewport.width(), 60),
                                 Qt.AlignCenter, text)
        got = self.total - len(self.coins)
        line(f"{t['coins']} {got}/{self.total}    {t['time']} {self.left:.0f}",
             8, 18)
        if self.over:
            line(t[self.over], viewport.height() * 0.35, 34, "#ffcf3f")
            line(t["again"], viewport.height() * 0.35 + 60, 14)
        elif self.clock < 6.0:
            line(t["keys"], viewport.height() - 70, 12)

    # ---- the end ---------------------------------------------------------------------
    def on_end(self, _reason) -> None:
        """Esc, or the window closed: leave nothing behind."""
        for thing in (self.ball, self.coin, self.crate,
                      *(coin for coin, _ in self.coins)):
            thing.remove()
        for sound in (self.ping, self.hop, self.tune, self.fail):
            sound.stop()
        self.app.remove_overlay(self.paint)
        eye, target = self.camera_was
        self.app.place_camera(eye, target)


def play(app):
    """Start where the view looks, on the floor below."""
    cam = app.viewport.camera
    eye, to = cam.eye(), cam.target
    down = app.cast_ray((to.x(), to.y(), to.z() + 1.0), (0, 0, -1))
    z = to.z() + 1.0 - down if down is not None else 0.0
    game = Game(app, (to.x(), to.y(), z + 0.2))
    game.yaw = math.atan2(to.y() - eye.y(), to.x() - eye.x())
    game.camera_was = ((eye.x(), eye.y(), eye.z()), (to.x(), to.y(), to.z()))
    app.add_overlay(game.paint)
    app.start_session(game, capture_mouse=True)
    return game


def setup(app) -> None:
    app.add_menu_action(texts()["play"], lambda: play(app))
