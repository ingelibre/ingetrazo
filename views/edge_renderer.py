# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Pixel-sized edge effects using quads instead of driver-dependent wide lines."""
from __future__ import annotations

import numpy as np
from PySide6.QtGui import QMatrix4x4, QVector2D, QVector3D, QVector4D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram
from PySide6.QtOpenGL import QOpenGLVertexArrayObject

from core.edge_style import EDGE_FLOATS, AXIS_COLORS, edge_vertices, marker_candidates
from core.group import effective_material
from core.layers import DEFAULT_LAYER, linetype_color
from core.materials import material_sig
from core.paths import app_root
from core.style import PROFILE_CAPS, ENDPOINT_TYPES, xray_enabled

GL_FLOAT, GL_LINES = 0x1406, 0x0001
GL_LEQUAL, GL_GREATER = 0x0203, 0x0204
GL_DEPTH_BUFFER_BIT, GL_CULL_FACE = 0x0100, 0x0B44


def visible_depth_range(segments, mvp, eye, forward):
    """(near, far) axial depths of the edge segments that reach the viewport.

    Each segment is clipped against the view frustum first (Liang-Barsky in
    clip space, the same clip the geometry shader applies), and only the
    drawn part counts. A segment wholly outside the viewport — behind the
    camera, or past a side of the frame — contributes nothing, so it can no
    longer stretch the interval and thin the strokes that are visible
    (#1656). A long segment crossing the frame still counts, at the depths
    of its visible part. Returns ``None`` when no segment reaches the
    viewport; the caller then falls back to the scene interval.

    ``segments`` is ``(S, 2, 3)`` world-space endpoints, ``mvp`` the (4, 4)
    row-major world-to-clip matrix, ``eye``/``forward`` the camera.
    """
    segments = np.asarray(segments, dtype=np.float64)
    if segments.size == 0:
        return None
    flat = segments.reshape((-1, 2, 3))
    depths = ((flat - np.asarray(eye, dtype=np.float64))
              @ np.asarray(forward, dtype=np.float64))
    homogeneous = np.concatenate(
        [flat, np.ones(flat.shape[:2] + (1,))], axis=2)
    clip = homogeneous @ np.asarray(mvp, dtype=np.float64).T
    # Six frustum inequalities, each ``p + t*q >= 0`` along the segment.
    values = np.stack([
        clip[:, :, 0] + clip[:, :, 3],   # left:   x + w >= 0
        clip[:, :, 3] - clip[:, :, 0],   # right:  w - x >= 0
        clip[:, :, 1] + clip[:, :, 3],   # bottom: y + w >= 0
        clip[:, :, 3] - clip[:, :, 1],   # top:    w - y >= 0
        clip[:, :, 2] + clip[:, :, 3],   # near:   z + w >= 0
        clip[:, :, 3] - clip[:, :, 2],   # far:    w - z >= 0
    ], axis=0)
    p = values[:, :, 0]
    q = values[:, :, 1] - values[:, :, 0]
    ratio = np.zeros_like(p)
    np.divide(-p, q, out=ratio, where=q != 0)
    visible = ~np.any((q == 0) & (p < 0), axis=0)
    t0 = np.max(np.where(q > 0, ratio, 0.0), axis=0)
    t1 = np.min(np.where(q < 0, ratio, 1.0), axis=0)
    visible &= t0 <= t1
    if not np.any(visible):
        return None
    span = depths[:, 1] - depths[:, 0]
    start = depths[:, 0] + t0 * span
    end = depths[:, 0] + t1 * span
    visible &= np.isfinite(start) & np.isfinite(end)
    if not np.any(visible):
        return None
    near = max(0.0, float(np.min(np.minimum(start[visible], end[visible]))))
    far = max(near + 1e-4, float(np.max(np.maximum(start[visible], end[visible]))))
    return near, far


class EdgeRenderer:
    """Keep one geometry buffer per prototype and instance matrices per batch."""

    def __init__(self, viewport):
        self.viewport = viewport
        # The ruled program, and the hand-drawn one (the same sources with
        # HAND_DRAWN defined), built the first time a style asks for it.
        self.programs = {False: self._build(viewport, hand=False)}
        self.program = self.programs[False]
        self.locations = {}
        self.geometry = {}
        self.batches = []
        self.batch_key = None
        self.marker_batches = []
        self.marker_key = None
        self._depth_range_key = None
        self._depth_range = None

    @staticmethod
    def _build(viewport, hand: bool):
        program = QOpenGLShaderProgram(viewport)
        directory = app_root() / "resources" / "shaders"
        for stage, filename in ((QOpenGLShader.Vertex, "edges.vert"),
                                (QOpenGLShader.Geometry, "edges.geom"),
                                (QOpenGLShader.Fragment, "edges.frag")):
            source = (directory / filename).read_text(encoding="utf-8")
            if hand and stage != QOpenGLShader.Vertex:
                # The define must follow the #version line.
                version, _newline, rest = source.partition("\n")
                source = f"{version}\n#define HAND_DRAWN 1\n{rest}"
            if not program.addShaderFromSourceCode(stage, source):
                raise RuntimeError(program.log())
        if not program.link():
            raise RuntimeError(program.log())
        return program

    def _use(self, hand: bool):
        if hand not in self.programs:
            self.programs[hand] = self._build(self.viewport, hand=True)
        self.program = self.programs[hand]

    def loc(self, name):
        key = (id(self.program), name)
        if key not in self.locations:
            self.locations[key] = self.program.uniformLocation(name)
        return self.locations[key]

    def integer(self, name, value):
        self.program.setUniformValue(self.loc(name), int(value))

    def number(self, name, value):
        self.program.setUniformValue1f(self.loc(name), float(value))

    def vector(self, name, value):
        self.program.setUniformValue(self.loc(name), QVector3D(*map(float, value)))

    @staticmethod
    def _buffer(raw, usage):
        buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        buffer.setUsagePattern(usage)
        buffer.create()
        buffer.bind()
        buffer.allocate(raw or b"\0" * 4, max(4, len(raw)))
        buffer.release()
        return buffer

    def _make_batch(self, geometry, matrices, fade):
        vao = QOpenGLVertexArrayObject(self.viewport)
        vao.create()
        vao.bind()
        geometry["vbo"].bind()
        for location, offset, size in ((0, 0, 3), (1, 3, 3), (2, 6, 3),
                                       (3, 9, 3), (4, 12, 3), (5, 15, 4), (6, 19, 4),
                                       (11, 23, 3), (12, 26, 3)):
            self.program.enableAttributeArray(location)
            self.program.setAttributeBuffer(location, GL_FLOAT, offset * 4,
                                              size, EDGE_FLOATS * 4)
        geometry["vbo"].release()
        matrix_buffer = self._buffer(np.asarray(matrices, dtype=np.float32).tobytes(),
                                      QOpenGLBuffer.DynamicDraw)
        matrix_buffer.bind()
        extra = self.viewport.context().extraFunctions()
        for index in range(4):
            location = 7 + index
            self.program.enableAttributeArray(location)
            self.program.setAttributeBuffer(location, GL_FLOAT, index * 16, 4, 64)
            extra.glVertexAttribDivisor(location, 1)
        matrix_buffer.release()
        vao.release()
        # Eight local bounds corners per instance suffice for a stable scene
        # depth interval. Marker eligibility is evaluated only on view changes.
        corners = geometry["corners"]
        transforms = np.asarray(matrices).reshape((-1, 4, 4)).transpose(0, 2, 1)
        world = np.einsum("nij,kj->nki", transforms, corners)[..., :3].reshape((-1, 3))
        return {"vao": vao, "matrices": matrix_buffer, "instances": len(matrices),
                "corners": world, "transforms": transforms, "source": geometry,
                "count": geometry["count"], "fade": fade}

    def _clear_batches(self):
        for batch in self.batches:
            batch["vao"].destroy()
            batch["vao"].deleteLater()
            batch["matrices"].destroy()
        self.batches = []
        self._clear_markers()

    def _clear_markers(self):
        for batch in self.marker_batches:
            batch["vao"].destroy()
            batch["vao"].deleteLater()
            batch["matrices"].destroy()
            batch["source"]["vbo"].destroy()
        self.marker_batches = []
        self.marker_key = None

    def clear(self):
        """Release a document's buffers with the owning GL context current."""
        self._clear_batches()
        for geometry in self.geometry.values():
            geometry["vbo"].destroy()
        self.geometry.clear()
        self.batch_key = None
        self._depth_range_key = None
        self._depth_range = None

    def forget_context(self):
        """Drop Qt wrappers after their GL context has already gone away."""
        for batch in self.batches + self.marker_batches:
            batch["vao"].deleteLater()
        for program in self.programs.values():
            program.deleteLater()
        self.batches = []
        self.marker_batches = []
        self.marker_key = None
        self._depth_range_key = None
        self._depth_range = None
        self.geometry.clear()
        self.batch_key = None

    def _sync(self):
        vp, scene = self.viewport, self.viewport.scene
        # A layer's colour and its line type's own colour are baked into
        # the edge stream (colour by layer, coloured line types): a change
        # of either rebuilds it.
        layers = tuple((layer.name, layer.visible, layer.linetype,
                        tuple(layer.color) if layer.color is not None else None,
                        linetype_color(layer.linetype, scene))
                       for layer in scene.layers)
        epoch = vp._placements_epoch()
        key = (id(scene), scene.version, epoch, layers,
               id(scene.edit_group), vp._edit_rest_mode, vp.edit_rest_fade,
               tuple(sorted(getattr(vp, "_preview_groups", None) or ())))
        if key == self.batch_key:
            return
        self._clear_batches()
        self.batch_key = key
        grouped = {}
        identity = list(QMatrix4x4().data())

        def add(mesh, paint, layer, group, fade):
            signature = (id(mesh), material_sig(paint), layer, fade)
            bucket = grouped.setdefault(signature, [mesh, paint, layer, fade, []])
            matrix = getattr(group, "xform", None)
            bucket[4].append(list(matrix.data()) if matrix is not None else identity)

        mode = vp._edit_rest_mode if scene.edit_group is not None else None
        if mode != "hide":
            add(scene.loose_mesh, None, None, None, vp.edit_rest_fade if mode == "fade" else 0.0)
        preview = getattr(vp, "_preview_groups", None) or ()
        for group in vp._placements():
            if (id(group) in preview or getattr(group, "billboard", False)
                    or not scene.entity_visible(group)):
                continue
            outside = vp._draws_in_edit_context(group)
            if outside and mode == "hide":
                continue
            layer = group.layer
            if not layer or layer == DEFAULT_LAYER:
                owner = getattr(group, "owner", None)
                layer = getattr(owner, "layer", None) or layer
            add(group.mesh, effective_material(group), layer, group,
                vp.edit_rest_fade if outside and mode == "fade" else 0.0)
        live = set()
        for mesh, paint, layer, fade, matrices in grouped.values():
            cache_key = (id(mesh), getattr(mesh, "_mut_serial", 0),
                         getattr(scene, "content_version", scene.version),
                         material_sig(paint), layer, layers)
            geometry = self.geometry.get(cache_key)
            if geometry is None:
                data = edge_vertices(mesh, scene, paint, layer, vp._texture_avg_color)
                geometry = {"vbo": self._buffer(data.tobytes(), QOpenGLBuffer.StaticDraw),
                            "count": len(data), "mesh": mesh,
                            "paint": paint, "layer": layer, "marker_data": None}
                lo = data[:, :3].min(axis=0) if len(data) else np.zeros(3)
                hi = data[:, :3].max(axis=0) if len(data) else lo
                geometry["corners"] = np.array([
                    (x, y, z, 1) for x in (lo[0], hi[0])
                    for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
                self.geometry[cache_key] = geometry
            live.add(cache_key)
            if geometry["count"]:
                self.batches.append(self._make_batch(geometry, matrices, fade))
        for old in list(self.geometry.keys() - live):
            self.geometry.pop(old)["vbo"].destroy()

    def _sync_markers(self, mvp, width, height, style, mode):
        """One screen-aligned marker per world vertex, across all placements.

        Cache this stream until the camera, geometry or edge visibility changes.
        The original instanced edge buffers remain untouched.
        """
        from core import axes
        vp = self.viewport
        basis = np.asarray([axes.as_tuple(axis) for axis in ("x", "y", "z")])
        key = (tuple(mvp.data()), width, height, style.edges, style.profiles,
               mode, style.edge_color_mode, tuple(style.edge_color), tuple(basis.flat))
        if key == self.marker_key:
            return
        self._clear_markers()
        self.marker_key = key
        eye = np.asarray(vp.camera.eye().toTuple())
        # The profiles' test: the way the picture projects (#1257).
        sight = getattr(vp.camera, "sight", vp.camera.forward)
        forward = np.asarray(sight().toTuple())
        streams, fades = [], []
        # Prefer an actively edited edge to a faded neighbour at the same point.
        for batch in sorted(self.batches, key=lambda b: b["fade"]):
            source = batch["source"]
            if source["marker_data"] is None:
                source["marker_data"] = edge_vertices(
                    source["mesh"], vp.scene, source["paint"], source["layer"], vp._texture_avg_color)
            for transform in batch["transforms"]:
                data = marker_candidates(source["marker_data"], transform, style, mode,
                                         eye, forward, vp.camera.perspective)
                if not len(data):
                    continue
                # A segment projected to a point has no visible stroke to mark.
                matrix = np.asarray(mvp.data()).reshape(4, 4).T
                clip = np.c_[data[:, :3], np.ones(len(data))] @ matrix.T
                ndc = clip[:, :2] / np.maximum(clip[:, 3:4], 1e-7)
                visible = np.linalg.norm(np.diff(ndc.reshape((-1, 2, 2)), axis=1)[:, 0], axis=1) > 1e-7
                data = data.reshape((-1, 2, EDGE_FLOATS))[visible].reshape((-1, EDGE_FLOATS))
                if style.edge_color_mode == "axis" and len(data):
                    direction = np.diff(data[:, :3].reshape((-1, 2, 3)), axis=1)[:, 0]
                    direction /= np.maximum(np.linalg.norm(direction, axis=1)[:, None], 1e-12)
                    dots = np.abs(direction @ basis.T)
                    color = np.broadcast_to(style.edge_color, (len(direction), 3)).copy()
                    aligned = dots.max(axis=1) >= 0.999999
                    color[aligned] = np.asarray(AXIS_COLORS)[dots[aligned].argmax(axis=1)]
                    data[:, 3:6] = np.repeat(color, 2, axis=0)
                streams.append(data)
                fades.append(np.full(len(data), batch["fade"]))
        if not streams:
            return
        data = np.concatenate(streams)
        fade = np.concatenate(fades)
        _points, first, inverse_ids = np.unique(data[:, :3], axis=0, return_index=True, return_inverse=True)
        if not len(first):
            return
        # Bound every incident face's slope. The single marker must cover the
        # junction's faces as reliably as the former overlapping edge quads.
        inverse, _ok = mvp.inverted()
        plane_matrix = np.asarray(inverse.data()).reshape(4, 4).T
        slopes = np.zeros((len(data), 2))
        for column in (6, 9):
            normals = data[:, column:column + 3]
            planes = np.c_[normals, -np.sum(normals * data[:, :3], axis=1)] @ plane_matrix
            valid = np.abs(planes[:, 2]) > 1e-8
            slopes[valid] = np.maximum(slopes[valid], np.abs(
                planes[valid, :2] / planes[valid, 2:3]) * (2.0 / np.array([width, height])))
        bounds = np.zeros((len(first), 2))
        np.maximum.at(bounds, inverse_ids, slopes)
        markers = data[first].copy()
        markers[:, 15:17] = bounds
        identity = list(QMatrix4x4().data())
        for opacity in np.unique(fade[first]):
            # A line invocation whose two inputs coincide emits one marker quad.
            packed = np.repeat(markers[fade[first] == opacity], 2, axis=0)
            geometry = {"vbo": self._buffer(packed.tobytes(), QOpenGLBuffer.StaticDraw),
                        "count": len(packed), "corners": np.zeros((1, 4))}
            self.marker_batches.append(self._make_batch(geometry, [identity], float(opacity)))

    def _visible_depth_range(self, mvp, eye, forward):
        """(near, far) depths of the edge segments that reach the viewport.

        Cached on the camera matrix and the batch set: a still view costs
        nothing extra per frame, and the range is recomputed when the camera
        or the geometry moves. The local edge stream is the same one the
        markers use; building it here only fills their cache when depth cue
        runs without markers.
        """
        key = (tuple(mvp.data()), self.batch_key)
        if key == self._depth_range_key:
            return self._depth_range
        vp = self.viewport
        matrix = np.asarray(mvp.data(), dtype=np.float64).reshape(4, 4).T
        near = far = None
        for batch in self.batches:
            source = batch["source"]
            if source["marker_data"] is None:
                source["marker_data"] = edge_vertices(
                    source["mesh"], vp.scene, source["paint"], source["layer"],
                    vp._texture_avg_color)
            local = np.asarray(source["marker_data"], dtype=np.float64)
            if not len(local):
                continue
            positions = local[:, :3].reshape((-1, 2, 3))
            for transform in batch["transforms"]:
                world = positions @ transform[:3, :3].T + transform[:3, 3]
                found = visible_depth_range(world, matrix, eye, forward)
                if found is None:
                    continue
                near = found[0] if near is None else min(near, found[0])
                far = found[1] if far is None else max(far, found[1])
        result = None if near is None else (near, far)
        self._depth_range_key = key
        self._depth_range = result
        return result

    def draw(self, mvp, width, height, style, mode, fade_color=None):
        """Draw visible edges and optional hidden edges, restoring the main program."""
        vp = self.viewport
        gl = vp._gl
        # The original X-ray face pass leaves depth empty; lay it down just
        # for comparing visible and hidden strokes, as the regular edge pass.
        xray = xray_enabled(style) and mode != "wireframe"
        if xray:
            vp._xray_face_depth()
        hand = float(style.hand_amount) if getattr(style, "hand_drawn", False) else 0.0
        self._use(hand > 0)
        self.program.bind()
        try:
            self._sync()
            self.program.setUniformValue(self.loc("u_mvp"), mvp)
            inverse, _ok = mvp.inverted()
            self.program.setUniformValue(self.loc("u_plane_to_clip"), inverse.transposed())
            self.program.setUniformValue(self.loc("u_viewport"),
                                           QVector2D(float(width), float(height)))
            self.vector("u_eye", vp.camera.eye().toTuple())
            self.vector("u_forward", vp.camera.forward().toTuple())
            sight = getattr(vp.camera, "sight", vp.camera.forward)
            self.vector("u_sight", sight().toTuple())
            self.integer("u_perspective", vp.camera.perspective)
            self.integer("u_edges", style.edges or mode == "wireframe")
            self.integer("u_profiles", style.profiles)
            scale = (max(1, vp._export_edge_px) if vp._export_size is not None
                     else max(1.0, vp.devicePixelRatioF()))
            profile_width = style.profile_width
            if vp._export_size is not None:
                profile_width = max(profile_width, getattr(vp, "_export_profile_px", 1) / scale)
            self.number("u_profile_width", profile_width)
            self.integer("u_profile_cap", PROFILE_CAPS.index(style.profile_cap))
            self.number("u_depth_width", style.depth_cue_width if style.depth_cue else 1)
            near, far = 0.0, 1.0
            if style.depth_cue:
                forward = np.asarray(vp.camera.forward().toTuple())
                eye = np.asarray(vp.camera.eye().toTuple())
                visible = self._visible_depth_range(mvp, eye, forward)
                if visible is None:
                    # Nothing reaches the viewport: keep the scene interval
                    # so the uniforms stay finite instead of collapsing.
                    depths = [(batch["corners"] - eye) @ forward
                              for batch in self.batches]
                    near = max(0.0, min((d.min() for d in depths), default=0.0))
                    far = max(near + 1e-4, max((d.max() for d in depths),
                                                default=near))
                else:
                    near, far = visible
            self.number("u_depth_near", near)
            self.number("u_depth_range", far - near)
            self.number("u_extension", style.extension_length if style.extensions else 0)
            self.number("u_endpoint", style.endpoint_length if style.endpoints else 0)
            self.integer("u_endpoint_type", ENDPOINT_TYPES.index(style.endpoint_type))
            self.number("u_endpoint_size", style.endpoint_size)
            self.integer("u_dashes", style.dashes)
            hand_style = getattr(style, "hand_style", "sketch")
            technical = hand_style == "technical"
            if hand > 0:
                self.number("u_hand", hand)
                self.integer("u_hand_mode", {"technical": 1, "loose": 2}.get(hand_style, 0))
            self.integer("u_color_mode", {"same": 0, "material": 1, "axis": 2,
                                          "layer": 3}[style.edge_color_mode])
            self.vector("u_color", style.edge_color)
            self.vector("u_background", style.background)
            from core import axes
            axes.sync(vp.scene.drawing_frame)
            for index, axis in enumerate(("x", "y", "z")):
                self.vector(f"u_axis{index}", axes.as_tuple(axis))
            markers = style.endpoints and style.endpoint_type != "default"
            if markers:
                self._sync_markers(mvp, width, height, style, mode)
            self.vector("u_fade_color", style.background if fade_color is None else fade_color)
            planes = getattr(vp, "_clip_vecs", None) or ()
            self.program.setUniformValue(self.loc("u_style_ground_clip"),
                                         getattr(vp, "_style_ground_clip", QVector4D()))
            self.integer("u_clip_count", len(planes))
            for index, plane in enumerate(planes):
                self.program.setUniformValue(self.loc(f"u_clip_planes[{index}]"), plane)
            self.number("u_scale", scale)
            gl.glDisable(GL_CULL_FACE)
            # Coverage antialiasing must preserve an opaque framebuffer's
            # alpha. Squaring coverage in the alpha channel makes exported
            # pixels look translucent and corrupts premultiplied QImages.
            gl.glBlendFuncSeparate(0x0302, 0x0303, 1, 0x0303)
            # Expanded strokes share depth with the faces beneath them. They
            # test against model depth but must not occlude neighboring strokes.
            gl.glDepthMask(False)
            extra = vp.context().extraFunctions()
            passes = [(False, 0.0)]
            if xray or (style.back_edges and mode != "wireframe"):
                passes.insert(0, (True, 0.6 if xray else 0.0))
            streams = [(False, self.batches)]
            if markers:
                streams.append((True, self.marker_batches))
            # A hand-drawn edge may be gone over again: a second, lighter
            # stroke a little off the first (edges.geom draws it apart).
            # (A technical drawing is inked once.)
            hand_passes = [(0, 1.0)]
            if hand > 0 and not technical and getattr(style, "hand_double", True):
                hand_passes.append((1, 0.7))
            for marker_pass, batches in streams:
                self.integer("u_marker_pass", marker_pass)
                for hand_pass, hand_alpha in (hand_passes[:1] if marker_pass else hand_passes):
                    if hand > 0:
                        self.integer("u_hand_pass", hand_pass)
                        self.number("u_hand_alpha", hand_alpha)
                    for hidden, hidden_fade in passes:
                        self.integer("u_hidden", hidden)
                        self.number("u_hidden_fade", hidden_fade)
                        gl.glDepthFunc(GL_GREATER if hidden else GL_LEQUAL)
                        for batch in batches:
                            self.number("u_fade", batch["fade"])
                            batch["vao"].bind()
                            extra.glDrawArraysInstanced(GL_LINES, 0, batch["count"],
                                                        batch["instances"])
                            batch["vao"].release()
        finally:
            gl.glBlendFunc(0x0302, 0x0303)
            gl.glDepthFunc(GL_LEQUAL)
            gl.glDepthMask(True)
            if xray:
                gl.glClear(GL_DEPTH_BUFFER_BIT)
            vp._program.bind()
