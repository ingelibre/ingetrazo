# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Wall demolition — bring a wall of loose blocks down, in your own model.

A block wall rises where you are looking, with a tower crane beside it: swing
its ball into the wall, or throw balls of your own. Every block has weight, so
it falls, tumbles and comes to rest on your model, which is never changed. The
code is short and says what each part does: copy it to make things fall in a
demo of your own.

W and S push the ball, A and D move it along the crane, the mouse looks, a
click or Space throws a ball, B blows up what is in the middle, Enter builds
the wall again, Esc leaves. On a pad: left stick, right stick, A, B, Y, Start.

THE PARTS (docs/plugins.md, «Rigid bodies»):

- ``app.physics_available`` — False without the Rust engine: say so;
- ``app.physics_world()`` — the model as something solid, with weight in it;
- ``world.add_box(...)`` — a body; ``body.show(obj)`` — what is drawn of it,
  which then follows it on its own;
- ``world.ball_joint(a, b, point)`` — what holds the ball to the crane;
- ``world.step(dt)`` — every frame; ``world.contacts()`` — who hit whom and
  how hard, for the sounds.
"""
from __future__ import annotations

import math
import random
import tempfile
import wave
from pathlib import Path

import numpy as np

from core.game import Shape, box, cylinder, placement, sphere

# ---- the rules: change these first --------------------------------------------
BLOCK = (0.39, 0.14, 0.19)      # a common block: length, thickness, height
JOINT = 0.002                   # between one block and the next
ROWS, COLUMNS = 15, 16
BLOCK_DENSITY = 1200.0          # a hollow block weighs less than its clay
BALL, BALL_DENSITY = 0.38, 7800.0       # the crane's: steel, 1.8 tonnes
PUSH = 4.5                      # what the player gives it, m/s²
SHOT, SHOT_SPEED, SHOTS = 0.15, 24.0, 12        # thrown: the last 12 stay
CHARGE = (1.6, 9.0)             # an explosion: metres reached, m/s given
WON = 0.6                       # this much of the wall on the ground

LENGTH = COLUMNS * (BLOCK[0] + JOINT) - JOINT
JIB, CABLE = 5.7, 4.65          # height of the crane's arm; its cable
IN_FRONT = 1.3                  # from the wall to the hanging ball
EYE = (2.6, -11.5, 2.6)         # where the player stands, seen from the wall
MOUSE, ASIDE = 0.0015, 0.9      # radians: for each pixel; at most, to a side

W, A, S, D, B, SPACE = 0x57, 0x41, 0x53, 0x44, 0x42, 0x20
ENTER, RETURN = 0x01000005, 0x01000004

TEXTS = {
    "es": {"play": "Demoler un muro", "down": "Bloques caídos",
           "won": "¡Muro demolido!", "balls": "Bolas lanzadas",
           "again": "Intro: levantarlo otra vez · Esc: salir",
           "keys": "W S: balancear la bola · A D: moverla por la grúa · "
                   "Clic o Espacio: lanzar una bola\n"
                   "B: explosión · Ratón: mirar · "
                   "Intro: otra vez · Esc: salir",
           "engine": "Esta extensión necesita el motor Rust de IngeTrazo, que "
                     "calcula cómo caen y chocan las piezas.\n\nActívalo en "
                     "Preferencias ▸ General y vuelve a abrir IngeTrazo.",
           "room": "Aquí no cabe el muro: hacen falta unos 7 metros libres. "
                   "Mira hacia un sitio más despejado y vuelve a intentarlo."},
    "en": {"play": "Demolish a wall", "down": "Blocks down",
           "won": "Wall demolished!", "balls": "Balls thrown",
           "again": "Enter: build it again · Esc: leave",
           "keys": "W S: swing the ball · A D: move it along the crane · "
                   "Click or Space: throw a ball\n"
                   "B: explosion · Mouse: look · "
                   "Enter: again · Esc: leave",
           "engine": "This extension needs IngeTrazo's Rust engine, which "
                     "works out how the pieces fall and collide.\n\nTurn it "
                     "on in Preferences ▸ General and open IngeTrazo again.",
           "room": "The wall does not fit here: it needs about 7 metres "
                   "free. Look at a more open place and try again."},
}


def texts():
    from core.i18n import current_language
    return TEXTS.get(current_language(), TEXTS["en"])


# ---- what it looks like ----------------------------------------------------------
def block_picture() -> str:
    """A block's face, painted here so that the extension is one file: the
    paler edge is the mortar, which draws the courses of the wall."""
    from PySide6.QtGui import QColor, QImage, QPainter
    path = Path(tempfile.gettempdir()) / "ingetrazo-demolition-block.png"
    image = QImage(256, 128, QImage.Format_RGB32)
    image.fill(QColor("#cdbfae"))
    p = QPainter(image)
    p.fillRect(5, 7, 246, 114, QColor("#c8704a"))
    grain = random.Random(3)
    for _ in range(700):
        tone = QColor("#8f4a2e" if grain.random() < 0.6 else "#e09a72")
        tone.setAlpha(60)
        p.fillRect(grain.randrange(5, 247), grain.randrange(7, 117),
                   grain.randrange(1, 5), grain.randrange(1, 4), tone)
    p.end()
    image.save(str(path))
    return str(path)


def sound_file(name: str, samples) -> str:
    """Numbers from -1 to 1, 44 100 a second, as a WAV; written once."""
    path = Path(tempfile.gettempdir()) / f"ingetrazo-demolition-{name}.wav"
    data = samples / np.abs(samples).max() * 0.85
    data[-400:] *= np.linspace(1, 0, 400)        # cut short, it would click
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(44100)
        f.writeframes((data * 32767).astype("<i2").tobytes())
    return str(path)


def dull(noise, hertz: float):
    """``noise`` without what is higher than ``hertz``: far from a hiss."""
    way = np.fft.rfft(noise)
    way /= 1.0 + (np.fft.rfftfreq(len(noise), 1 / 44100) / hertz) ** 4
    out = np.fft.irfft(way, len(noise))
    return out / np.abs(out).max()


def knock(i: int) -> str:
    """One block against another: a dry knock, no two alike."""
    rng = np.random.default_rng(i)
    t = np.arange(int(44100 * 0.16)) / 44100
    low = rng.uniform(240, 420)                  # the clay rings, very briefly
    out = sum(a * np.sin(2 * np.pi * low * k * t) * np.exp(-t * d)
              for k, a, d in ((1, 1.0, 45), (2.3, 0.5, 70), (4.1, 0.25, 110)))
    out += 0.8 * dull(rng.normal(size=len(t)), 1800) * np.exp(-t * 60)
    return sound_file(f"knock{i}", out * np.minimum(1, t / 0.0015))


def thump(i: int, seconds: float = 0.9) -> str:
    """The heavy ball, and longer an explosion: a deep blow that falls in
    tone, and rubble after it."""
    rng = np.random.default_rng(100 + i)
    t = np.arange(int(44100 * seconds)) / 44100
    deep = np.sin(2 * np.pi * (48 * t + 5 * (1 - np.exp(-t * 14))))
    out = 1.2 * deep * np.exp(-t * 7 / seconds)
    out += 0.9 * dull(rng.normal(size=len(t)), 420) * np.exp(-t * 5 / seconds)
    for at in rng.uniform(0.05, seconds * 0.7, int(14 * seconds)):   # pieces
        n = int(at * 44100)
        s = t[:len(t) - n]
        out[n:] += (rng.uniform(0.1, 0.3) * (1 - at / seconds)
                    * np.sin(2 * np.pi * rng.uniform(200, 600) * s)
                    * np.exp(-s * 55) * np.minimum(1, s / 0.002))
    return sound_file(f"thump{i}", out * np.minimum(1, t / 0.003))


def lattice(length: float, side: float = 0.4) -> Shape:
    """A crane's mast, standing on the origin: four bars and their braces."""
    h = side / 2
    parts = [box(0.06, 0.06, length, base=True).moved(placement((x, y, 0)))
             for x in (-h, h) for y in (-h, h)]
    bays = max(1, round(length / side))
    tall = length / bays
    brace = box(0.03, 0.03, math.hypot(side, tall))
    lean = math.atan2(side, tall)
    for i in range(bays):
        z, way = (i + 0.5) * tall, lean if i % 2 else -lean
        parts += [brace.moved(placement((0, y, z), pitch=way)) for y in (-h, h)]
        parts += [brace.moved(placement((x, 0, z), roll=way)) for x in (-h, h)]
    return Shape.join(*parts)


class Demolition:
    """``on_frame``, ``on_key``… are called by the session. Everything is
    laid out in the wall's own measures — X along it, Y away from the player,
    Z up from its floor — and ``put`` takes it to the model."""

    def __init__(self, app, frame, rows: int, deep: float) -> None:
        self.app, self.frame, self.rows, self.t = app, frame, rows, texts()
        self.world = app.physics_world()
        # What misses the model lands on the ground: at zero, or under a site
        # that goes lower than that.
        floor = self.point(0, 0, -deep)[2]
        if floor < -0.01:
            floor = app.scene.bounds()[0].z()
        self.world.ground_plane(min(0.0, floor), centre=self.point(0, 0, 0)[:2])
        self.drawn: list = []                    # all but the bodies' objects
        self.build_crane(deep)
        self.block = self.mould(box(*BLOCK), texture=block_picture())
        half = ((BLOCK[0] - JOINT) / 2, *BLOCK[1:])
        self.half = self.mould(box(*half), texture=block_picture())
        self.shot = self.mould(sphere(SHOT, 12), color=(0.16, 0.17, 0.2))
        # A sound plays once at a time: a few of each, taken in turns.
        self.thuds = [app.sound(knock(i)) for i in range(8)]
        self.booms = [app.sound(thump(i)) for i in range(3)]
        self.blasts = [app.sound(thump(9, 1.8)) for _ in range(2)]
        self.quiet = 0.0                         # until the next blow is heard
        self.whoosh = app.tone([(220, 0.05), (160, 0.06)], volume=0.3)
        self.tune = app.tone([(523, .12), (659, .12), (784, .12), (1047, .3)])
        self.keys: set = set()
        self.pad = self.look = (0.0, 0.0)
        self.clock = 0.0
        self.blocks: list = []
        self.shots: list = []
        self.begin()

    def put(self, x, y, z):
        """A place in the wall's measures, as a matrix in the model."""
        return self.frame @ placement((x, y, z))

    def point(self, x, y, z):
        return tuple(float(v) for v in self.put(x, y, z)[:3, 3])

    def draw(self, shape, x=0.0, y=0.0, z=0.0, **look):
        """Something drawn that stays where it is."""
        obj = self.app.add_moving_object(shape, **look)
        obj.place(matrix=self.put(x, y, z))
        self.drawn.append(obj)
        return obj

    def mould(self, shape, **look):
        """Never seen: its copies share one shape on the graphics card."""
        obj = self.draw(shape, **look)
        obj.visible = False
        return obj

    # ---- what does not move --------------------------------------------------
    def build_crane(self, deep) -> None:
        """The wall's footing, down to the lowest floor under it, and the
        crane. Bodies of ``kind="fixed"`` hold others up and never move."""
        size = (LENGTH + 0.2, 0.34, deep)
        self.world.add_box(size, matrix=self.put(0, 0, -deep / 2), kind="fixed")
        grey, yellow = (0.66, 0.66, 0.64), (0.96, 0.72, 0.1)
        self.draw(box(*size), 0, 0, -deep / 2, color=grey)
        self.mast = -LENGTH / 2 - 1.6
        tall = JIB + deep + 0.5
        self.world.add_box((0.46, 0.46, tall), kind="fixed",
                           matrix=self.put(self.mast, -IN_FRONT, tall / 2 - deep))
        self.draw(box(1.1, 1.1, 0.25), self.mast, -IN_FRONT, 0.1 - deep,
                  color=grey)
        self.draw(lattice(tall), self.mast, -IN_FRONT, -deep, color=yellow)
        arm = LENGTH + 4.2
        self.draw(lattice(arm, 0.3).moved(placement(pitch=math.pi / 2)),
                  self.mast - 1.6, -IN_FRONT, JIB + 0.25, color=yellow)
        self.draw(box(0.8, 0.5, 0.7), self.mast - 1.2, -IN_FRONT, JIB - 0.2,
                  color=grey)

    # ---- what does ------------------------------------------------------------
    def begin(self) -> None:
        """A new wall, and the crane's ball at rest in front of it."""
        self.clear()
        self.yaw = self.facing = math.atan2(-EYE[1], -0.8 - EYE[0])
        self.pitch = 0.0
        self.thrown = self.down = 0
        self.won = False
        self.count_in = 0.0
        for row in range(self.rows):
            z = (row + 0.5) * BLOCK[2]
            step = BLOCK[0] + JOINT
            if row % 2 == 0:
                line = [(-LENGTH / 2 + BLOCK[0] / 2 + i * step, False)
                        for i in range(COLUMNS)]
            else:                            # half a block at each end
                end = LENGTH / 2 - (BLOCK[0] - JOINT) / 4
                line = [(-LENGTH / 2 + BLOCK[0] + JOINT / 2 + i * step, False)
                        for i in range(COLUMNS - 1)] + [(-end, True), (end, True)]
            for x, short in line:
                self.lay(x, z, short)
        # The trolley goes where the player says («kinematic»); the ball hangs
        # from it by a joint at the top of its cable, which is drawn with it.
        self.along = 0.0
        self.trolley = self.world.add_box((0.4, 0.4, 0.15), kind="kinematic",
                                          matrix=self.put(0, -IN_FRONT, JIB))
        self.trolley.show(self.app.add_moving_object(
            box(0.4, 0.4, 0.15), color=(0.25, 0.27, 0.3)))
        self.ball = self.world.add_ball(
            BALL, matrix=self.put(0, -IN_FRONT, JIB - CABLE),
            density=BALL_DENSITY, fast=True)
        self.ball.show(self.app.add_moving_object(
            Shape.join(sphere(BALL, 24),
                       cylinder(0.12, 0.16).moved(placement((0, 0, BALL - .04))),
                       cylinder(0.022, CABLE, 8)),
            color=(0.2, 0.21, 0.24)))
        self.world.ball_joint(self.trolley, self.ball,
                              self.point(0, -IN_FRONT, JIB))

    def lay(self, x, z, short) -> None:
        mould = self.half if short else self.block
        size = ((BLOCK[0] - JOINT) / 2 if short else BLOCK[0], *BLOCK[1:])
        body = self.world.add_box(size, matrix=self.put(x, 0, z),
                                  density=BLOCK_DENSITY, friction=0.7)
        obj = body.show(mould.copy())
        obj.visible = True
        shade = random.uniform(0.82, 1.0)        # no two are the same clay
        obj.color = (shade, shade * random.uniform(0.94, 1.0), shade * 0.97)
        body.data = self.point(x, 0, z)          # where it was laid
        self.blocks.append(body)

    def clear(self) -> None:
        """Take the bodies away, and what is drawn of them."""
        for body in (*self.blocks, *self.shots,
                     *((self.ball, self.trolley) if self.blocks else ())):
            body.remove(shown=True)
        self.blocks, self.shots = [], []

    # ---- every frame ----------------------------------------------------------
    def on_frame(self, dt: float) -> None:
        self.clock += dt
        self.turn(-self.look[0] * 1.8 * dt, self.look[1] * 1.4 * dt)
        self.swing(dt)
        self.world.step(dt)                  # moves everything that is shown
        self.sound_hits()
        self.count(dt)
        self.move_camera()

    def swing(self, dt) -> None:
        ahead = (W in self.keys) - (S in self.keys) + self.pad[1]
        right = (D in self.keys) - (A in self.keys) + self.pad[0]
        if right:
            edge = LENGTH / 2 - 0.3
            self.along = min(edge, max(-edge, self.along + right * 1.6 * dt))
            self.trolley.place(self.point(self.along, -IN_FRONT, JIB),
                               matrix=self.put(self.along, -IN_FRONT, JIB))
        # A push is in newtons by seconds: the weight times the speed it
        # gives. A little drag, or it would swing for ever.
        way = self.frame[:3, 1] * max(-1.0, min(1.0, ahead)) * PUSH
        drag = np.asarray(self.ball.velocity) * 0.15
        if ahead or not self.ball.sleeping:
            self.ball.push((way - drag) * self.ball.mass * dt)

    def sound_hits(self) -> None:
        """The two hardest blows of the frame, as loud as they were; hundreds
        of small ones would only be noise."""
        blows = sorted(self.world.contacts(), key=lambda c: -c[2])[:2]
        if self.clock < self.quiet:              # a rattle, not a hiss
            return
        for a, b, impulse in blows:
            heavy = self.ball in (a, b)
            loud = min(1.0, math.sqrt(impulse / (2500.0 if heavy else 250.0)))
            if loud < 0.15:
                continue
            self.quiet = self.clock + random.uniform(0.03, 0.08)
            voices = self.booms if heavy else self.thuds
            voices.append(voices.pop(0))         # the one quiet the longest
            voices[-1].volume = loud if heavy else 0.6 * loud
            voices[-1].play()

    def count(self, dt) -> None:
        """Four times a second: the blocks a hand or more from their place."""
        self.count_in -= dt
        if self.count_in > 0.0:
            return
        self.count_in = 0.25
        self.down = sum(math.dist(b.position, b.data) > 0.2
                        for b in self.blocks)
        if not self.won and self.down >= WON * len(self.blocks):
            self.won = True
            self.tune.play()

    # ---- what the player does ---------------------------------------------------
    def turn(self, right, up) -> None:
        # Never with the back to the wall: it would be lost from sight.
        self.yaw = min(self.facing + ASIDE,
                       max(self.facing - ASIDE, self.yaw + right))
        self.pitch = min(1.0, max(-0.8, self.pitch + up))

    def aim(self):
        """Where the player looks, in the model."""
        c = math.cos(self.pitch)
        return self.frame[:3, :3] @ (c * math.cos(self.yaw),
                                     c * math.sin(self.yaw),
                                     math.sin(self.pitch))

    def move_camera(self) -> None:
        eye = np.array(self.eye)
        self.app.place_camera(tuple(eye), tuple(eye + self.aim() * 5.0))

    def throw(self) -> None:
        way = self.aim()
        shot = self.world.add_ball(SHOT, tuple(np.array(self.eye) + way * 0.5),
                                   density=BALL_DENSITY, fast=True)
        shot.show(self.shot.copy()).visible = True
        shot.velocity = tuple(way * SHOT_SPEED + (0.0, 0.0, 1.5))
        self.shots.append(shot)
        if len(self.shots) > SHOTS:
            self.shots.pop(0).remove(shown=True)
        self.thrown += 1
        self.whoosh.play()

    def explode(self) -> None:
        """A charge on whatever is in the middle of the view."""
        hit = self.world.ray(self.eye, tuple(self.aim()), reach=40.0)
        if hit is not None:
            self.world.blast(hit.point, *CHARGE)
            self.blasts.append(self.blasts.pop(0))
            self.blasts[-1].play()

    def on_key(self, key, pressed, _modifiers, _text) -> None:
        key = int(key)
        (self.keys.add if pressed else self.keys.discard)(key)
        if not pressed:
            return
        if key == SPACE:
            self.throw()
        elif key == B:
            self.explode()
        elif key in (ENTER, RETURN):
            self.begin()

    def on_mouse(self, kind, _x, _y, _button, _modifiers) -> bool:
        if kind in ("press", "double"):
            self.throw()
        return True

    def on_look(self, dx, dy) -> None:
        self.turn(-dx * MOUSE, -dy * MOUSE)

    def on_gamepad(self, sample, _dt) -> bool:
        self.pad = (sample.left_x, sample.left_y)
        self.look = (sample.right_x, sample.right_y)
        return True

    def on_gamepad_button(self, name, down) -> bool:
        do = {"a": self.throw, "b": self.explode, "y": self.begin,
              "start": lambda: self.app.session().end()}.get(name)
        if down and do is not None:
            do()
        return True

    # ---- the score ----------------------------------------------------------------
    def paint(self, viewport, painter) -> None:
        from PySide6.QtCore import QPointF, QRectF, Qt
        from PySide6.QtGui import QColor, QFont
        t, wide, high = self.t, viewport.width(), viewport.height()

        def line(text, y, size, color="#ffffff"):
            painter.setFont(QFont(painter.font().family(), size, QFont.Bold))
            for shift, pen in ((1.5, QColor(0, 0, 0, 190)), (0, QColor(color))):
                painter.setPen(pen)
                painter.drawText(QRectF(shift, y + shift, wide, 64),
                                 Qt.AlignCenter, text)
        line(f"{t['down']}: {self.down}/{len(self.blocks)}    "
             f"{t['balls']}: {self.thrown}", 8, 18)
        if self.won:
            line(t["won"], high * 0.2, 34, "#ffcf3f")
            line(t["again"], high * 0.2 + 60, 14)
        elif self.clock < 10.0:
            line(t["keys"], high - 80, 12)
        for radius, color in ((5.0, QColor(0, 0, 0, 160)), (3.5, QColor("#fff"))):
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(wide / 2, high / 2), radius, radius)

    # ---- the end --------------------------------------------------------------------
    def on_end(self, _reason) -> None:
        """Esc, or the window closed: leave nothing behind."""
        self.clear()
        self.world.clear()
        for obj in self.drawn:
            obj.remove()
        for sound in (*self.thuds, *self.booms, *self.blasts, self.whoosh,
                      self.tune):
            sound.stop()
        self.app.remove_overlay(self.paint)
        show(self.app, self.figures, True)
        self.app.place_camera(*self.camera_was)


def show(app, groups, shown: bool) -> None:
    """Hide some of the model for a while, or show it again: not an edit."""
    for g in groups:
        g.hidden = not shown
    if groups:
        app.scene.bump_shown()


def find_room(app):
    """``(frame, rows, deep)`` of a wall that fits where the view looks, or
    None. From there it comes nearer until nothing crosses it: blocks laid
    inside something solid would be thrown out of it at once."""
    cam = app.viewport.camera
    eye, to = cam.eye(), cam.target
    yaw = math.atan2(to.y() - eye.y(), to.x() - eye.x()) - math.pi / 2
    side, away = placement(yaw=yaw)[:3, 0], placement(yaw=yaw)[:3, 1]
    reach = LENGTH / 2 + 0.2
    for nearer in range(0, 13):
        middle = np.array((to.x(), to.y(), to.z())) - away * nearer
        floors = []                          # under the wall, and its ball
        for x in np.linspace(-reach, reach, 9):
            for y in (0.0, -IN_FRONT):
                top = middle + side * x + away * y + (0, 0, 1.0)
                down = app.cast_ray(tuple(top), (0, 0, -1))
                floors.append(top[2] - down if down is not None else 0.0)
        floor, low = max(floors), min(floors)
        if floor - low > 1.5:                # an edge: not on it
            continue
        base = (*(float(v) for v in middle[:2]), floor + 0.08)
        roof = app.cast_ray(base, (0, 0, 1), reach=JIB)
        rows = ROWS if roof is None else min(
            ROWS, int((roof - 0.1) / BLOCK[2]))
        if rows < 6:
            continue
        # Along the wall, its ball and both of its faces, and from in front
        # of the ball to behind the wall. A row of rays each course of blocks:
        # what they go between, the wall would be laid into.
        rays = [(-reach, y, side, 2 * reach)
                for y in (-IN_FRONT - 0.4, -IN_FRONT, -0.067, 0.004, 0.073)]
        rays += [(x + 0.013, -IN_FRONT - 0.5, away, IN_FRONT + 0.8)
                 for x in np.linspace(-reach, reach, 23)]
        levels = 0.05 + BLOCK[2] * np.arange(rows)
        if any(app.cast_ray(tuple(np.array(base) + side * x + away * y
                                  + (0, 0, z)), tuple(way), reach=far)
               is not None for z in levels for x, y, way, far in rays):
            continue
        return placement(base, yaw=yaw), rows, floor + 0.08 - low
    return None


def play(app):
    """Build it where the view looks; a notice when it cannot be."""
    from PySide6.QtWidgets import QMessageBox
    t = texts()
    if not getattr(app, "physics_available", False):
        QMessageBox.information(app.window, t["play"], t["engine"])
        return None
    if app.session() is not None:
        app.session().end()
    # The flat figure of a new document would stand in the middle of the wall.
    from core.insert import is_scale_figure
    figures = [g for g in app.scene.groups
               if is_scale_figure(g) and not g.hidden]
    show(app, figures, False)
    place = find_room(app)
    if place is None:
        show(app, figures, True)
        QMessageBox.information(app.window, t["play"], t["room"])
        return None
    cam = app.viewport.camera
    eye, to = cam.eye(), cam.target
    was = ((eye.x(), eye.y(), eye.z()), (to.x(), to.y(), to.z()))
    game = Demolition(app, *place)
    game.camera_was, game.figures = was, figures
    # The player stands back from the wall, never behind another one.
    middle = np.array(game.point(0, -IN_FRONT - 0.5, 1.5))
    back = np.array(game.point(*EYE)) - middle
    far = float(np.linalg.norm(back))
    wall = app.cast_ray(tuple(middle), tuple(back), reach=far + 0.3)
    if wall is not None:
        back *= max(1.0, wall - 0.3) / far
    game.eye = tuple(float(v) for v in middle + back)
    game.move_camera()
    app.add_overlay(game.paint)
    app.start_session(game, capture_mouse=True)
    return game


def setup(app) -> None:
    app.add_menu_action(texts()["play"], lambda: play(app))
