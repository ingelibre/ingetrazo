# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""What the games engine takes from the model and from the sound card
(0.6.6): a group as moving objects, the model as a collision world, sounds.
See ``views.extension_api`` for the calls and ``core.game`` for the rest."""
from __future__ import annotations

import logging
import math
import tempfile
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("ingetrazo.plugins")


# ---- the model ------------------------------------------------------------------
def group_shapes(viewport, group) -> list:
    """``[(shape, picture or None)]`` of a group as it is drawn, nested
    pieces and paint included, one shape per picture, in the world."""
    from core.game import Shape
    from core.group import iter_painted_placements
    plain, colors, pictures = [], [], {}
    default = tuple(viewport.DEFAULT_FACE_COLOR[:3])
    for g, matrix, paint in iter_painted_placements(group):
        if getattr(g, "hidden", False):
            continue
        for face in g.mesh.faces:
            attrs = face.attrs or {}
            if not (attrs.get("color") or attrs.get("texture")) and paint:
                attrs = paint
            tris = np.array([[(p.x(), p.y(), p.z()) for p in t]
                             for t in face.triangulate()], dtype=np.float64)
            if not len(tris):
                continue
            tex = attrs.get("texture") or {}
            uv = None
            if tex.get("path"):
                uv = _picture_map(viewport, face, tex, len(tris))
            if matrix is not None:
                m = np.array(matrix.data(), dtype=np.float64).reshape(4, 4).T
                tris = tris @ m[:3, :3].T + m[:3, 3]
            if uv is not None:
                got = pictures.setdefault(tex["path"], ([], []))
                got[0].append(uv[0] if matrix is None else
                              uv[0] @ m[:3, :3].T + m[:3, 3])
                got[1].append(uv[1])
            else:
                plain.append(tris)
                rgb = tuple((attrs.get("color") or default)[:3])
                colors.append(np.tile(rgb, (len(tris), 1)))
    out = []
    if plain:
        out.append((Shape(np.concatenate(plain),
                          colors=np.concatenate(colors)), None))
    for path, (tris, uvs) in pictures.items():
        out.append((Shape(np.concatenate(tris), uvs=np.concatenate(uvs)), path))
    return out


def _picture_map(viewport, face, tex, _n):
    """``(triangles, uvs)`` of a textured face, from the same walk the
    viewport draws it with; None when it has none."""
    runs: dict = {}
    viewport._append_textured_face(runs, face, tex)
    rows = [np.frombuffer(b.tobytes(), dtype=np.float32).reshape(-1, 3, 5)
            for b in runs.values()]
    if not rows:
        return None
    a = np.concatenate(rows).astype(np.float64)
    return a[:, :, :3], a[:, :, 3:]


class MovingSet:
    """A group's shapes moving as one object: what
    ``app.add_moving_object(group)`` returns. The same calls as a
    :class:`views.viewport.moving.MovingObject`; its placement starts at the
    identity — where the group stands in the model."""

    def __init__(self, parts) -> None:
        self.parts = list(parts)

    def place(self, position=(0.0, 0.0, 0.0), *, matrix=None, **turn) -> None:
        if matrix is None:
            from core.game import placement
            matrix = placement(position, **turn)
        for p in self.parts:
            p.place(matrix=matrix)

    @property
    def matrix(self):
        return self.parts[0].matrix if self.parts else np.eye(4)

    @property
    def position(self):
        return tuple(float(v) for v in self.matrix[:3, 3])

    def _each(name):                                          # noqa: N805
        def get(self):
            return getattr(self.parts[0], name) if self.parts else None

        def put(self, value):
            for p in self.parts:
                setattr(p, name, value)
        return property(get, put)

    color, opacity, visible = _each("color"), _each("opacity"), _each("visible")
    del _each

    def copy(self) -> "MovingSet":
        return MovingSet([p.copy() for p in self.parts])

    def collide_in(self, world) -> list:
        return [p.collide_in(world) for p in self.parts]

    def remove(self) -> None:
        for p in self.parts:
            p.remove()


def model_triangles(viewport):
    """The visible model's triangles in the world, (T, 3, 3) metres, from
    the index clicks and rays use."""
    idx = viewport._pick_index()
    if idx is None:
        return np.zeros((0, 3, 3))
    flat = type(viewport)._pick_flat(idx)
    v0 = getattr(flat, "tri_v0", None)
    if v0 is None or not len(v0):
        return np.zeros((0, 3, 3))
    e1, e2 = flat.tri_e1, flat.tri_e2
    shown, owner = getattr(flat, "ent_vis", None), getattr(flat, "tri_ent", None)
    if shown is not None and owner is not None:
        keep = np.asarray(shown, dtype=bool)[np.asarray(owner)]
        v0, e1, e2 = v0[keep], e1[keep], e2[keep]
    v0 = np.asarray(v0, dtype=np.float64)
    return np.stack([v0, v0 + e1, v0 + e2], axis=1)


# ---- sound ------------------------------------------------------------------------
_RATE = 22050
_WAVES = ("sine", "square", "saw", "noise")


def synth(path, notes, *, kind: str = "sine", volume: float = 0.6) -> None:
    """Write ``notes`` — ``[(hertz, seconds), …]``, 0 Hz a rest — as a WAV:
    a game's beeps without a sound file."""
    if kind not in _WAVES:
        raise ValueError(f"kind is one of {', '.join(_WAVES)}")
    out = []
    for hertz, seconds in notes:
        n = max(1, int(_RATE * min(max(float(seconds), 0.0), 30.0)))
        t = np.arange(n) / _RATE
        phase = (t * float(hertz)) % 1.0
        a = {"sine": np.sin(2 * math.pi * phase),
             "square": np.where(phase < 0.5, 0.6, -0.6),
             "saw": (2 * phase - 1) * 0.7,
             "noise": np.random.default_rng(1).uniform(-0.7, 0.7, n)}[kind]
        if hertz <= 0 and kind != "noise":
            a = np.zeros(n)
        # In and out softly: a note cut short clicks.
        edge = min(n // 2, int(_RATE * 0.005)) or 1
        env = np.exp(-3.0 * np.arange(n) / n)
        env[:edge] *= np.linspace(0, 1, edge)
        env[-edge:] *= np.linspace(1, 0, edge)
        out.append(a * env)
    data = np.concatenate(out) if out else np.zeros(1)
    pcm = (np.clip(data * volume, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(_RATE)
        f.writeframes(pcm)


class Sound:
    """A sound of an extension. Without a sound card, or where Qt
    Multimedia does not load, it is silent: never an error in a game."""

    def __init__(self, parent, path, volume: float = 1.0,
                 loop: bool = False) -> None:
        self.path = str(path)
        self._short = self._player = self._out = None
        self._volume = 1.0
        if not Path(self.path).is_file():
            raise FileNotFoundError(self.path)
        from views.video_export import multimedia_available
        if multimedia_available():
            try:
                self._open(parent, bool(loop))
            except Exception:  # noqa: BLE001 — a game without sound goes on
                log.exception("sound %s could not be opened", self.path)
                self._short = self._player = self._out = None
        self.volume = volume

    def _open(self, parent, loop) -> None:
        from PySide6.QtCore import QUrl
        url = QUrl.fromLocalFile(str(Path(self.path).resolve()))
        if self.path.lower().endswith(".wav"):
            # Short sounds start at once.
            from PySide6.QtMultimedia import QSoundEffect
            self._short = QSoundEffect(parent)
            self._short.setSource(url)
            self._short.setLoopCount(-2 if loop else 1)     # -2: for ever
        else:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            self._player = QMediaPlayer(parent)
            self._out = QAudioOutput(parent)
            self._player.setAudioOutput(self._out)
            self._player.setSource(url)
            self._player.setLoops(-1 if loop else 1)

    @property
    def available(self) -> bool:
        return self._short is not None or self._player is not None

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, value) -> None:
        self._volume = min(max(float(value), 0.0), 1.0)
        for s in (self._short, self._out):
            if s is not None:
                s.setVolume(self._volume)

    def play(self) -> None:
        """From the start, also when it is already sounding."""
        if self._short is not None:
            self._short.play()
        elif self._player is not None:
            self._player.setPosition(0)
            self._player.play()

    def stop(self) -> None:
        for s in (self._short, self._player):
            if s is not None:
                try:
                    s.stop()
                except RuntimeError:            # the window has gone
                    pass


_tones: dict = {}
_folder = None


def tone_file(notes, kind, volume) -> str:
    """The WAV of those notes, written once a run in a folder that goes
    when the program closes."""
    global _folder
    key = (tuple((float(h), float(s)) for h, s in notes), kind, float(volume))
    got = _tones.get(key)
    if got is None:
        if _folder is None:
            _folder = tempfile.TemporaryDirectory(prefix="ingetrazo-sound-")
        got = _tones[key] = str(Path(_folder.name) / f"tone{len(_tones)}.wav")
        synth(got, key[0], kind=kind, volume=key[2])
    return got
