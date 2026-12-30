# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Objects an extension moves over the model (``app.add_moving_object``).

``add_mesh_overlay`` hands every triangle over again each frame. These send
the shape to the graphics card ONCE; a frame then says only where each
object is (16 numbers) and its tint. Objects of the same shape and picture
are drawn in one call, however many they are.
"""
from __future__ import annotations

import logging

import numpy as np
from PySide6.QtGui import QVector3D
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLShader,
                              QOpenGLShaderProgram, QOpenGLVertexArrayObject)

from views.viewport._support import (GL_FALSE, GL_FLOAT,
                                     GL_POLYGON_OFFSET_FILL, GL_TRIANGLES,
                                     GL_TRUE, SHADER_DIR)

log = logging.getLogger("ingetrazo.plugins")

#: Per vertex: position 3, normal 3, picture 2, colour 3 (floats).
_VERTEX = ((0, 0, 3), (1, 12, 3), (2, 24, 2), (3, 32, 3))
#: Per object: the matrix by columns, the tint (floats).
_PLACE = 20


class MovingObject:
    """One object over the model. Made by ``app.add_moving_object``; change
    it as often as you like, ``remove()`` takes it away."""

    def __init__(self, owner, shape, texture=None, color=(1.0, 1.0, 1.0),
                 opacity: float = 1.0, matrix=None) -> None:
        self._owner = owner                    # the shared list it lives in
        self._update = None                    # asks the view for a frame
        self.shape = shape
        self.texture = str(texture) if texture else None
        self._matrix = np.eye(4)
        self._row = np.zeros(_PLACE, dtype=np.float32)
        self._visible = True
        self.solid = None
        self.removed = False
        self._color, self._opacity = (1.0, 1.0, 1.0), 1.0
        self.color = color
        self.opacity = opacity
        self.place(matrix=matrix)

    def _touch(self) -> None:
        if self._update is not None:
            self._update()

    # ---- where -----------------------------------------------------------
    def place(self, position=(0.0, 0.0, 0.0), *, matrix=None, **turn) -> None:
        """Put it at ``position``, turned and scaled as
        :func:`core.game.placement` says (``yaw``, ``pitch``, ``roll``,
        ``axis`` and ``angle``, ``scale``), or by a 4×4 ``matrix``."""
        if matrix is None:
            from core.game import placement
            matrix = placement(position, **turn)
        m = np.array(matrix, dtype=np.float64).reshape(4, 4)
        if not np.isfinite(m).all():
            raise ValueError("an object's placement must be finite numbers")
        self._matrix = m
        self._row[:16] = m.T.ravel()
        if self.solid is not None:
            self.solid.place(m)
        self._touch()

    @staticmethod
    def place_many(objects, matrices) -> bool:
        """Place each of ``objects`` (moving objects or sets) by its row of
        ``matrices`` (N, 4, 4), asking the view for one frame and not one
        each: what moves hundreds (:mod:`core.physics`) uses it. Returns
        whether any had been removed; those are left alone."""
        m = np.asarray(matrices, dtype=np.float64).reshape(len(objects), 4, 4)
        if not np.isfinite(m).all():
            raise ValueError("an object's placement must be finite numbers")
        rows = m.transpose(0, 2, 1).reshape(-1, 16).astype(np.float32)
        lost, views = False, {}
        for obj, at, row in zip(objects, m, rows):
            if obj.removed:
                lost = True
                continue
            for o in getattr(obj, "parts", None) or (obj,):
                # Its own copy: a row of ``m`` would keep all of it alive.
                o._matrix = at.copy()
                o._row[:16] = row
                if o.solid is not None:
                    o.solid.place(o._matrix)
                views[id(o._owner)] = o
        for o in views.values():               # one of each window
            o._touch()
        return lost

    @property
    def matrix(self):
        return self._matrix.copy()

    @property
    def position(self):
        return tuple(float(v) for v in self._matrix[:3, 3])

    # ---- how it looks ------------------------------------------------------
    @property
    def color(self):
        return self._color

    @color.setter
    def color(self, rgb) -> None:
        """Multiplies the shape's own colours and its picture."""
        self._color = tuple(float(v) for v in tuple(rgb)[:3])
        self._row[16:19] = self._color
        self._touch()

    @property
    def opacity(self) -> float:
        return self._opacity

    @opacity.setter
    def opacity(self, value) -> None:
        self._opacity = min(max(float(value), 0.0), 1.0)
        self._row[19] = self._opacity
        self._touch()

    @property
    def visible(self) -> bool:
        return self._visible

    @visible.setter
    def visible(self, on) -> None:
        self._visible = bool(on)
        self._touch()

    # ---- life ----------------------------------------------------------------
    def copy(self) -> "MovingObject":
        """Another of the same shape, which the graphics card keeps once."""
        twin = MovingObject(self._owner, self.shape, self.texture,
                            self._color, self._opacity, self._matrix)
        twin._update = self._update
        self._owner.append(twin)
        self._touch()
        return twin

    def collide_in(self, world):
        """Put it in a collision ``world``: bodies bump into it, and it goes
        there with it as it moves. Returns its solid."""
        self.solid = world.add(self.shape, self._matrix)
        return self.solid

    def remove(self) -> None:
        self._owner[:] = [o for o in self._owner if o is not self]
        self.removed = True
        self._touch()


class MovingObjectsMixin:
    """The drawing of ``_ext_moving`` (shared by every view of the window);
    the buffers are each view's own."""

    def _moving_program_now(self):
        prog = getattr(self, "_moving_program", None)
        if prog is None:
            prog = QOpenGLShaderProgram(self)
            ok = (prog.addShaderFromSourceFile(
                      QOpenGLShader.Vertex, str(SHADER_DIR / "moving.vert"))
                  and prog.addShaderFromSourceFile(
                      QOpenGLShader.Fragment, str(SHADER_DIR / "moving.frag"))
                  and prog.link())
            if not ok:
                raise RuntimeError("moving shader failed:\n" + prog.log())
            self._moving_program = prog
        return prog

    def _moving_shape(self, shape, extra):
        """``(vao, places, count)`` of a shape, sent to the card once."""
        cache = getattr(self, "_moving_shapes", None)
        if cache is None:
            cache = self._moving_shapes = {}
        got = cache.get(id(shape))
        if got is not None and got[0] is shape:
            return got
        n = len(shape)
        data = np.concatenate([shape.triangles.reshape(-1, 3),
                               shape.normals.reshape(-1, 3),
                               shape.uvs.reshape(-1, 2),
                               shape.colors.reshape(-1, 3)],
                              axis=1).astype(np.float32).tobytes()
        prog = self._moving_program
        vao = QOpenGLVertexArrayObject(self)
        vao.create()
        vao.bind()
        vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        vbo.create()
        vbo.bind()
        vbo.allocate(data, len(data))
        for loc, offset, size in _VERTEX:
            prog.enableAttributeArray(loc)
            prog.setAttributeBuffer(loc, GL_FLOAT, offset, size, 44)
        places = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        places.setUsagePattern(QOpenGLBuffer.DynamicDraw)
        places.create()
        places.bind()
        places.allocate(_PLACE * 4)
        for i in range(5):
            prog.enableAttributeArray(4 + i)
            prog.setAttributeBuffer(4 + i, GL_FLOAT, i * 16, 4, _PLACE * 4)
            extra.glVertexAttribDivisor(4 + i, 1)
        vao.release()
        places.release()
        got = cache[id(shape)] = (shape, vao, vbo, places, n * 3)
        return got

    def _forget_moving_shapes(self, kept) -> None:
        """Free the shapes no object wears any more."""
        cache = getattr(self, "_moving_shapes", None)
        for key in [k for k in (cache or ()) if k not in kept]:
            _shape, vao, vbo, places, _n = cache.pop(key)
            vao.destroy()
            vbo.destroy()
            places.destroy()

    def _draw_moving_objects(self, mvp) -> None:
        objects = getattr(self, "_ext_moving", None)
        if not objects:
            if getattr(self, "_moving_shapes", None):
                self._forget_moving_shapes(())
            return
        try:
            self._draw_moving_now(objects, mvp)
        except Exception:  # noqa: BLE001 — never break the frame
            log.exception("moving objects failed; removed")
            objects[:] = []
        finally:
            self._program.bind()

    def _draw_moving_now(self, objects, mvp) -> None:
        batches: dict = {}
        for o in objects:
            if o._visible and o._opacity > 0.0 and len(o.shape):
                batches.setdefault((o._opacity < 1.0, id(o.shape), o.texture),
                                   []).append(o)
        prog = self._moving_program_now()
        extra = self.context().extraFunctions()
        prog.bind()
        self._set_moving_uniforms(prog, mvp)
        gl = self._gl
        gl.glEnable(GL_POLYGON_OFFSET_FILL)
        gl.glPolygonOffset(1.0, 1.0)
        # The see-through ones after the rest, and from far to near.
        for key in sorted(batches, key=lambda k: k[0]):
            see_through, _shape, picture = key
            group = batches[key]
            rows = np.stack([o._row for o in group])
            if see_through:
                e = self.camera.eye()
                far = np.linalg.norm(rows[:, 12:15] - (e.x(), e.y(), e.z()),
                                     axis=1)
                rows = rows[np.argsort(-far)]
            _s, vao, _vbo, places, count = self._moving_shape(
                group[0].shape, extra)
            raw = rows.tobytes()
            places.bind()
            places.allocate(raw, len(raw))
            places.release()
            tex = self._get_texture(picture) if picture else None
            prog.setUniformValue1i(self._moving_locs["u_use_texture"],
                                   1 if tex is not None else 0)
            if tex is not None:
                tex.bind(0)
            if see_through:
                gl.glDepthMask(GL_FALSE)
            vao.bind()
            extra.glDrawArraysInstanced(GL_TRIANGLES, 0, count, len(group))
            vao.release()
            if see_through:
                gl.glDepthMask(GL_TRUE)
            if tex is not None:
                tex.release(0)
        gl.glDisable(GL_POLYGON_OFFSET_FILL)
        prog.release()
        self._forget_moving_shapes({id(o.shape) for o in objects})

    def _set_moving_uniforms(self, prog, mvp) -> None:
        names = ("u_mvp", "u_tex", "u_use_texture", "u_lit", "u_light",
                 "u_floor", "u_fog_enable", "u_fog_radial", "u_fog_eye",
                 "u_fog_forward", "u_fog_color", "u_fog_start", "u_fog_end")
        loc = self._moving_locs = {n: prog.uniformLocation(n) for n in names}
        prog.setUniformValue(loc["u_mvp"], mvp)
        prog.setUniformValue1i(loc["u_tex"], 0)
        light = self._mesh_overlay_light()
        prog.setUniformValue1i(loc["u_lit"], 0 if light is None else 1)
        if light is not None:
            d, floor = light
            prog.setUniformValue(loc["u_light"], QVector3D(*map(float, d)))
            prog.setUniformValue1f(loc["u_floor"], floor)
        style = self._effective_style()
        fog = bool(getattr(style, "fog_enabled", False))
        prog.setUniformValue1i(loc["u_fog_enable"], int(fog))
        if fog:
            from core.style import effective_fog_color, fog_depth_range
            start, end = fog_depth_range(getattr(style, "fog_distance", 10.0),
                                         getattr(style, "fog_thickness", 10.0))
            prog.setUniformValue1i(
                loc["u_fog_radial"],
                int(bool(getattr(self, "_export_panorama", False))))
            prog.setUniformValue(loc["u_fog_eye"], self.camera.eye())
            prog.setUniformValue(loc["u_fog_forward"], self.camera.forward())
            prog.setUniformValue(loc["u_fog_color"],
                                 QVector3D(*effective_fog_color(style)))
            prog.setUniformValue1f(loc["u_fog_start"], float(start))
            prog.setUniformValue1f(loc["u_fog_end"], float(end))
