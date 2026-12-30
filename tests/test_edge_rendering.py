# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Pixel checks for edge effects on an invisible native OpenGL surface.

These skip where Qt cannot create GL. They can also run without showing
windows using QT_QPA_PLATFORM=windows on a Windows development machine.
"""
from __future__ import annotations

import math

import numpy as np
import pytest
from PySide6.QtCore import QObject
from PySide6.QtGui import (QImage, QMatrix4x4, QOffscreenSurface, QOpenGLContext,
                           QSurfaceFormat, QVector3D)
from PySide6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShaderProgram)

from core.camera import OrbitCamera
from core.group import Group
from core.layers import Layer
from core.scene import Scene
from core.style import Style
from views.edge_renderer import EdgeRenderer

V = QVector3D
WIDTH, HEIGHT = 600, 400


class _Viewport(QObject):
    def __init__(self, context):
        super().__init__()
        self._context = context
        self.scene = Scene()
        self.camera = OrbitCamera()
        self.camera.set_view("front")
        self.camera.perspective = False
        self.camera.aspect = WIDTH / HEIGHT
        self.camera.distance = 5
        self._gl = context.functions()
        self._gl.initializeOpenGLFunctions()
        self._program = QOpenGLShaderProgram(self)
        self._export_size = None
        self._export_edge_px = 1
        self._edit_rest_mode = "fade"
        self.edit_rest_fade = 0.65

    def context(self):
        return self._context

    def devicePixelRatioF(self):
        return 1.0

    def _placements_epoch(self):
        return self.scene.version

    def _placements(self):
        return self.scene.groups

    def _draws_in_edit_context(self, group):
        return False

    def _texture_avg_color(self, path):
        return (0.5, 0.5, 0.5)

    def _xray_face_depth(self):
        self._gl.glClearDepthf(0.0)
        self._gl.glClear(0x0100)


@pytest.fixture
def drawing():
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.CoreProfile)
    fmt.setDepthBufferSize(24)
    surface = QOffscreenSurface()
    surface.setFormat(fmt)
    surface.create()
    context = QOpenGLContext()
    context.setFormat(fmt)
    if not context.create() or not context.makeCurrent(surface):
        pytest.skip("no OpenGL context on this platform")
    vp = _Viewport(context)
    fbo_format = QOpenGLFramebufferObjectFormat()
    fbo_format.setAttachment(QOpenGLFramebufferObject.CombinedDepthStencil)
    fbo = QOpenGLFramebufferObject(WIDTH, HEIGHT, fbo_format)
    if not fbo.isValid():
        pytest.skip("no framebuffer on this platform")
    renderer = EdgeRenderer(vp)

    def render(style, depth=1.0):
        assert context.makeCurrent(surface)
        fbo.bind()
        gl = vp._gl
        gl.glViewport(0, 0, WIDTH, HEIGHT)
        gl.glClearColor(1.0, 1.0, 1.0, 1.0)
        gl.glClearDepthf(depth)
        gl.glClear(0x4000 | 0x0100)
        gl.glEnable(0x0B71)
        gl.glEnable(0x0BE2)
        gl.glBlendFunc(0x0302, 0x0303)
        mvp = vp.camera.projection_matrix() * vp.camera.view_matrix()
        renderer.draw(mvp, WIDTH, HEIGHT, style, style.face_mode)
        assert gl.glGetError() == 0
        image = fbo.toImage().convertToFormat(QImage.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits(), dtype=np.uint8).copy()
        return pixels.reshape((HEIGHT, image.bytesPerLine() // 4, 4))[:, :WIDTH]

    yield vp, render, renderer
    context.makeCurrent(surface)
    renderer.clear()
    context.doneCurrent()


def _line(vp):
    vp.scene.mesh.add_edge(V(-1, 0, 0), V(1, 0, 0))
    vp.scene.version += 1


def _ink(image):
    return image[:, :, :3].min(axis=2) < 240


def _style(**kwargs):
    values = dict(profiles=False, sky=False, face_mode="hidden_line",
                  edge_color=(0, 0, 0), background=(1, 1, 1))
    values.update(kwargs)
    return Style(**values)


def test_profile_width_and_extensions_are_measured_in_pixels(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    plain = _ink(render(_style()))
    thick = _ink(render(_style(profiles=True, profile_width=5)))
    extended = _ink(render(_style(extensions=True, extension_length=12)))
    assert thick[:, WIDTH // 2].sum() >= plain[:, WIDTH // 2].sum() + 3
    plain_x = np.flatnonzero(plain.any(axis=0))
    extended_x = np.flatnonzero(extended.any(axis=0))
    assert extended_x[0] == pytest.approx(plain_x[0] - 12, abs=1)
    assert extended_x[-1] == pytest.approx(plain_x[-1] + 12, abs=1)


def test_endpoints_emphasize_only_the_ends_and_preserve_opaque_alpha(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    image = render(_style(endpoints=True, endpoint_length=10))
    mask = _ink(image)
    first = np.flatnonzero(mask.any(axis=0))[0]
    assert mask[:, first + 3].sum() > mask[:, WIDTH // 2].sum()
    assert np.all(image[:, :, 3] == 255)


def test_depth_cue_makes_foreground_strokes_thicker(drawing):
    vp, render, _renderer = drawing
    vp.scene.mesh.add_edge(V(-1, -2.5, 0.5), V(1, -2.5, 0.5))
    vp.scene.mesh.add_edge(V(-1, 2.5, -0.5), V(1, 2.5, -0.5))
    vp.scene.version += 1
    mask = _ink(render(_style(depth_cue=True, depth_cue_width=8)))
    upper = mask[:HEIGHT // 2, WIDTH // 2].sum()
    lower = mask[HEIGHT // 2:, WIDTH // 2].sum()
    assert upper > lower + 1


@pytest.mark.parametrize("width", [1, 4, 8, 20])
def test_depth_cue_foreground_matches_the_same_profile_width(drawing, width):
    vp, render, _renderer = drawing
    _line(vp)
    profiles = render(_style(profiles=True, profile_width=width))
    depth = render(_style(depth_cue=True, depth_cue_width=width))
    assert np.array_equal(profiles, depth)


def _left_stroke_width(image):
    """Width of the leftmost ink run on the centre scanline, in pixels."""
    row = _ink(image)[HEIGHT // 2]
    first = int(np.flatnonzero(row)[0])
    run = 0
    while first + run < WIDTH and row[first + run]:
        run += 1
    return run


def test_depth_cue_ignores_a_fully_offscreen_edge(drawing):
    """#1656: an edge outside the viewport must not thin visible strokes.

    Same geometry and camera as the issue's .igz files: two vertical edges
    in front orthographic view with a 12 px depth cue, plus a third edge
    outside the frame and behind the camera. Before the fix the foreground
    stroke dropped from 12 px to about 4 px; the rendered image must now be
    identical with the extra edge present.
    """
    vp, render, _renderer = drawing
    vp.camera.distance = 7
    for a, b in (((-1.8, 0, -1), (-1.8, 0, 1)), ((1.8, 3.0, -1), (1.8, 3.0, 1))):
        vp.scene.mesh.add_edge(V(*a), V(*b))
    vp.scene.version += 1
    style = _style(depth_cue=True, depth_cue_width=12)
    before = render(style)
    vp.scene.mesh.add_edge(V(50, -27, -1), V(50, -27, 1))
    vp.scene.version += 1
    after = render(style)
    assert _left_stroke_width(before) == pytest.approx(12, abs=2)
    assert _left_stroke_width(after) == pytest.approx(12, abs=2)
    assert np.array_equal(before, after)


def test_visible_depth_range_clips_segments_to_the_frustum():
    """The depth interval comes from the drawn part of each segment."""
    from views.edge_renderer import visible_depth_range

    cam = OrbitCamera()
    cam.target = V(0, 0, 0)
    cam.distance = 7
    cam.yaw = math.radians(-90.0)
    cam.pitch = 0.0
    cam.fov_deg = 45.0
    cam.perspective = False
    cam.aspect = WIDTH / HEIGHT
    mvp = np.asarray((cam.projection_matrix() * cam.view_matrix()).data(),
                     dtype=np.float64).reshape(4, 4).T
    eye = np.asarray(cam.eye().toTuple())
    forward = np.asarray(cam.forward().toTuple())
    visible = np.array([[[-1.8, 0, -1], [-1.8, 0, 1]],
                        [[1.8, 3, -1], [1.8, 3, 1]]])
    offscreen = np.array([[[50, -27, -1], [50, -27, 1]]])
    assert visible_depth_range(visible, mvp, eye, forward) == (7.0, 10.0)
    assert visible_depth_range(
        np.concatenate([visible, offscreen]), mvp, eye, forward) == (7.0, 10.0)
    assert visible_depth_range(offscreen, mvp, eye, forward) is None
    # A long segment crossing the frame still counts, at its own depth.
    crossing = np.array([[[-50, -1, 0], [50, -1, 0]]])
    assert visible_depth_range(
        np.concatenate([visible, crossing]), mvp, eye, forward) == (6.0, 10.0)


def test_negative_extensions_retract_both_ends_without_reversing_short_lines(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    plain = np.flatnonzero(_ink(render(_style())).any(axis=0))
    short = np.flatnonzero(_ink(render(_style(extensions=True, extension_length=-12))).any(axis=0))
    assert short[0] == pytest.approx(plain[0] + 12, abs=1)
    assert short[-1] == pytest.approx(plain[-1] - 12, abs=1)
    vp.camera.distance = 100
    assert not _ink(render(_style(extensions=True, extension_length=-50))).any()


@pytest.mark.parametrize("width", [1, 4, 6, 8, 12, 20])
def test_profile_caps_use_square_inset_and_full_round_overhang(drawing, width):
    vp, render, _renderer = drawing
    _line(vp)
    masks = {cap: _ink(render(_style(profiles=True, profile_width=width, profile_cap=cap)))
             for cap in ("butt", "round", "square", "round_extended")}
    bounds = {cap: np.flatnonzero(mask.any(axis=0)) for cap, mask in masks.items()}
    for cap in ("butt", "round"):
        assert bounds[cap][0] == pytest.approx(bounds["butt"][0], abs=1)
        assert bounds[cap][-1] == pytest.approx(bounds["butt"][-1], abs=1)
    for cap in ("square", "round_extended"):
        overhang = max(0, width / 2 - (2 if cap == "square" else 0))
        assert bounds[cap][0] == pytest.approx(bounds["butt"][0] - overhang, abs=1)
        assert bounds[cap][-1] == pytest.approx(bounds["butt"][-1] + overhang, abs=1)
    if width <= 4:
        assert np.array_equal(masks["square"], masks["butt"])
    if width >= 8:
        assert masks["round"].sum() < masks["butt"].sum() - 10
        assert (masks["round_extended"][:, bounds["round_extended"][0]].sum()
                < masks["round_extended"][:, WIDTH // 2].sum() - 1)


@pytest.mark.parametrize("cap,inset", [("square", 2), ("round_extended", 0)])
def test_profile_cap_overhang_scales_with_export_resolution(drawing, cap, inset):
    vp, render, _renderer = drawing
    _line(vp)
    vp._export_size = (WIDTH, HEIGHT)
    vp._export_edge_px = 2
    plain = np.flatnonzero(_ink(render(_style(profiles=True, profile_width=12))).any(axis=0))
    cap = np.flatnonzero(_ink(render(_style(profiles=True, profile_width=12,
                                           profile_cap=cap))).any(axis=0))
    assert cap[0] == pytest.approx(plain[0] - (12 / 2 - inset) * 2, abs=1)
    assert cap[-1] == pytest.approx(plain[-1] + (12 / 2 - inset) * 2, abs=1)


@pytest.fixture
def cube_viewport():
    """A real, invisible viewport with solid faces, depth, MSAA and picking."""
    import gc
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtWidgets import QApplication
    from views.viewport import Viewport

    if QApplication.platformName() == "offscreen":
        pytest.skip("no native OpenGL widget on this platform")
    # Release previous Qt/Python cycles before a new GL context is current.
    gc.collect()
    vp = Viewport()
    vp.setAttribute(Qt.WA_DontShowOnScreen)
    vp.resize(900, 750)
    vp.show()
    try:
        for _ in range(3):
            QApplication.processEvents()
        if not vp.isValid() or getattr(vp, "_gl", None) is None:
            pytest.skip("no native OpenGL viewport")
        scene = vp.scene
        scene.show_axes = False
        points = [V(x, y, z) for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
        for face in ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4),
                     (1, 3, 7, 5), (3, 2, 6, 7), (2, 0, 4, 6)):
            scene.mesh.add_face([points[i] for i in face])
        vp.camera.set_view("iso")
        vp.camera.fit_to(V(-1.25, -1.25, -1.25), V(1.25, 1.25, 1.25))
        scene.version += 1
        yield vp
    finally:
        vp.close()
        vp.deleteLater()
        QCoreApplication.sendPostedEvents(vp, QEvent.DeferredDelete)


@pytest.mark.parametrize("perspective", [False, True])
@pytest.mark.parametrize("cap", ["square", "round_extended"])
@pytest.mark.parametrize("width", [8, 20])
def test_thick_profiles_stay_opaque_over_faces_near_their_ends(cube_viewport, perspective, cap, width):
    """Expanded strokes must keep their depth slope against real faces."""
    vp = cube_viewport
    scene = vp.scene
    scene.display_style = _style(profiles=True, profile_width=width, profile_cap=cap)
    vp.camera.perspective = perspective
    image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape((750, image.bytesPerLine() // 4, 4))
    mvp = vp.camera.projection_matrix() * vp.camera.view_matrix()

    def project(point):
        p = mvp.map(point)
        return np.array([(p.x() + 1) * 450, (1 - p.y()) * 375])

    samples = 0
    for edge in scene.mesh.edges:
        toward = (vp.camera.eye() - (edge.a + edge.b) * 0.5
                  if perspective else -vp.camera.forward())
        if len(edge.faces) != 2 or (V.dotProduct(edge.faces[0].normal(), toward)
                                   * V.dotProduct(edge.faces[1].normal(), toward) >= 0):
            continue
        a, b = project(edge.a), project(edge.b)
        tangent = (b - a) / np.linalg.norm(b - a)
        normal = np.array([-tangent[1], tangent[0]])
        for origin, direction in ((a, tangent), (b, -tangent)):
            for along in (width, width * 2, width * 3):
                for side in (-width / 4, width / 4):
                    x, y = np.rint(origin + direction * along + normal * side).astype(int)
                    assert pixels[y, x, :3].max() <= 3, (cap, width, perspective, x, y, pixels[y, x])
                    assert pixels[y, x, 3] == 255
                    samples += 1
    assert samples >= 48


@pytest.mark.parametrize("perspective", [False, True])
@pytest.mark.parametrize("placement", ["loose", "group", "mirrored"])
@pytest.mark.parametrize("soft,width", [(False, 12), (True, 12), (True, 1)])
def test_profiles_stay_on_the_contour_when_faces_are_reversed(
        cube_viewport, perspective, placement, soft, width):
    from core.history import FlipFacesCommand, History
    from core.mesh import Mesh

    vp = cube_viewport
    scene = vp.scene
    mesh = scene.mesh
    for edge in mesh.edges:
        edge.soft = soft
    if placement != "loose":
        group = Group(mesh, name="Cube")
        if placement == "mirrored":
            group.xform = QMatrix4x4()
            group.xform.scale(-1, 1.2, 0.8)
        scene.groups.append(group)
        scene.mesh = Mesh()
    scene.display_style = _style(profiles=True, profile_width=width)
    vp.camera.perspective = perspective
    scene.version += 1

    def strokes():
        image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
            (image.height(), image.bytesPerLine() // 4, 4))
        return (pixels[:, :image.width(), :3].max(axis=2) < 30).copy()

    expected = strokes()
    history = History(scene)
    # Every individual face, mixed winding, and an entirely inside-out cube.
    for indices in [(i,) for i in range(6)] + [(0, 1, 3), tuple(range(6))]:
        history.execute(FlipFacesCommand([mesh.faces[i] for i in indices]))
        assert np.array_equal(strokes(), expected), (perspective, placement, indices)
        history.undo()
        assert np.array_equal(strokes(), expected)


def test_painting_a_solid_edge_updates_3d_material_color_and_undo(cube_viewport, monkeypatch):
    from PySide6.QtCore import QPointF, Qt
    from core.materials import Material
    from tools.base import ToolContext
    from tools.paint import PaintTool

    vp = cube_viewport
    scene = vp.scene
    scene.display_style = _style(profiles=True, profile_width=6, edge_color_mode="material")
    scene.mesh.faces[1].attrs["color"] = (0.9, 0.35, 0.1)
    scene.version += 1
    vp.render_image(900, 750, overlays=False)
    target = next(edge for edge in scene.mesh.edges
                  if not vp._is_occluded((edge.a + edge.b) * 0.5))
    midpoint = (target.a + target.b) * 0.5
    x, y = vp._world_to_pixel(midpoint)
    assert vp.pick_visible_edge(x, y) is target
    original_faces = [dict(face.attrs) for face in scene.mesh.faces]
    paint = Material("Green edge", color=(0.1, 0.85, 0.2))
    for attr, value in {"current_material": paint, "current_color": paint.color,
                        "current_texture": None, "current_opacity": None,
                        "current_is_default": False, "sample_armed": False, "recent": []}.items():
        monkeypatch.setattr(PaintTool, attr, value)
    tool = PaintTool()
    tool.on_click(ToolContext(viewport=vp, world=midpoint, screen=QPointF(x, y),
                              modifiers=Qt.NoModifier, snap=None))
    assert target.material["mat"] == paint.name
    assert [face.attrs for face in scene.mesh.faces] == original_faces

    def is_green():
        color = vp.render_image(900, 750, overlays=False).pixelColor(round(x), round(y))
        return color.green() > color.red() + 80 and color.green() > color.blue() + 80

    assert is_green()
    scene.display_style.edge_color_mode = "same"
    assert not is_green()
    scene.display_style.edge_color_mode = "material"
    assert is_green()
    assert vp.history.undo() and target.material is None
    assert not is_green()
    assert vp.history.redo() and is_green()


@pytest.mark.parametrize("textured", [False, True])
def test_face_material_updates_unpainted_edges_live_without_overwriting_own_paint(
        cube_viewport, tmp_path, textured):
    from PySide6.QtGui import QColor
    from core.history import SetEdgeMaterialCommand, SetFaceColorCommand, SetFaceTextureCommand

    vp = cube_viewport
    scene = vp.scene
    scene.display_style = _style(profiles=True, profile_width=6, edge_color_mode="material")
    face = scene.mesh.faces[1]
    target = next(e for e in scene.mesh.edges if face in e.faces
                  and not vp._is_occluded((e.a + e.b) * 0.5)
                  and V.dotProduct(e.faces[0].normal(), vp.camera.eye() - e.a)
                  * V.dotProduct(e.faces[1].normal(), vp.camera.eye() - e.a) < 0)
    x, y = vp._world_to_pixel((target.a + target.b) * 0.5)

    def is_red():
        color = vp.render_image(900, 750, overlays=False).pixelColor(round(x), round(y))
        return color.red() > color.green() + 80 and color.red() > color.blue() + 80

    assert not is_red()
    if textured:
        image = QImage(8, 8, QImage.Format_RGB32)
        image.fill(QColor(230, 25, 25))
        path = tmp_path / "red.png"
        assert image.save(str(path))
        command = SetFaceTextureCommand([face], {"path": str(path), "sw": 1, "sh": 1})
    else:
        command = SetFaceColorCommand([face], (0.9, 0.1, 0.1))
    vp.history.execute(command)
    assert target.material is None and is_red()
    vp.history.execute(SetEdgeMaterialCommand([target], {"color": (0.1, 0.85, 0.2)}))
    assert not is_red()
    assert vp.history.undo() and target.material is None and is_red()
    assert vp.history.undo() and not is_red()
    assert vp.history.redo() and is_red()


def test_endpoint_shapes_have_different_silhouettes_and_keep_size_on_zoom(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    masks = {kind: _ink(render(_style(endpoints=True, endpoint_type=kind, endpoint_size=14)))
             for kind in ("default", "round", "square", "triangle")}
    for left in masks:
        for right in masks:
            if left != right:
                assert not np.array_equal(masks[left], masks[right])
    assert masks["square"].sum() > masks["round"].sum() > masks["triangle"].sum()
    for distance in (3, 8):
        vp.camera.distance = distance
        image = render(_style(endpoints=True, endpoint_type="square", endpoint_size=14))
        mask = _ink(image)
        assert np.flatnonzero(mask.any(axis=1)).size == 14
        assert np.all(image[:, :, 3] == 255)


def test_clipped_ends_get_neither_markers_nor_extended_profile_caps(drawing):
    from PySide6.QtGui import QVector4D
    vp, render, _renderer = drawing
    _line(vp)
    vp._clip_vecs = [QVector4D(1, 0, 0, 0)]
    mask = _ink(render(_style(profiles=True, profile_width=4, profile_cap="round_extended",
                              endpoints=True, endpoint_type="square", endpoint_size=20)))
    assert not mask[:, :WIDTH // 2 - 1].any()
    assert mask[:, WIDTH // 2 + 2].sum() <= 5
    assert mask.sum(axis=0).max() >= 20


@pytest.mark.parametrize("kind", ["round", "square", "triangle"])
def test_junction_has_one_screen_aligned_marker_for_all_branches(drawing, kind):
    vp, render, renderer = drawing
    for end in (V(-1, 0, 0), V(0.7, 0, 0.7), V(0.4, 0, -0.8)):
        vp.scene.mesh.add_edge(V(0, 0, 0), end)
    vp.scene.version += 1
    plain = _ink(render(_style()))
    marked = _ink(render(_style(endpoints=True, endpoint_type=kind, endpoint_size=20)))
    # Three branches, four vertices: only four marker quads, not six.
    assert sum(batch["count"] // 2 for batch in renderer.marker_batches) == 4
    ys, xs = np.mgrid[-14:14, -14:14] + 0.5
    added = (marked & ~plain)[HEIGHT // 2 - 14:HEIGHT // 2 + 14,
                              WIDTH // 2 - 14:WIDTH // 2 + 14]
    if kind == "round":
        allowed = np.hypot(xs, ys) <= 10.6
    elif kind == "square":
        allowed = np.maximum(abs(xs), abs(ys)) <= 10.6
    else:
        allowed = (ys <= 10.6) & (ys + 10 - 2 * abs(xs) >= -1.3)
    assert added.any()
    assert not (added & ~allowed).any()


def test_markers_deduplicate_touching_instances_and_rebuild_only_when_needed(drawing):
    vp, render, renderer = drawing
    _line(vp)
    group = Group()
    group.mesh.add_edge(V(1, 0, 0), V(1, 0, 1))
    vp.scene.groups.append(group)
    vp.scene.version += 1
    style = _style(endpoints=True, endpoint_type="square")
    render(style)
    assert sum(batch["count"] // 2 for batch in renderer.marker_batches) == 3
    batch = renderer.marker_batches[0]
    render(style)
    assert renderer.marker_batches[0] is batch
    style.endpoint_type = "triangle"
    render(style)
    assert renderer.marker_batches[0] is batch
    vp.camera.set_view("iso")
    render(style)
    assert renderer.marker_batches[0] is not batch
    renderer.clear()
    assert renderer.marker_batches == []


def test_hidden_or_unrendered_soft_edges_do_not_steal_a_junction_marker(drawing):
    vp, render, renderer = drawing
    mesh = vp.scene.mesh
    hidden = mesh.add_edge(V(0, 0, 0), V(-1, 0, 0))
    hidden.hidden = True
    soft = mesh.add_edge(V(0, 0, 0), V(0, 0, 1))
    soft.soft = True
    mesh.add_edge(V(0, 0, 0), V(1, 0, 0))
    vp.scene.version += 1
    render(_style(endpoints=True, endpoint_type="square"))
    assert sum(batch["count"] // 2 for batch in renderer.marker_batches) == 2


def test_profiles_only_filters_marker_owners_at_soft_silhouettes(drawing):
    vp, render, renderer = drawing
    mesh = vp.scene.mesh
    a, b = V(0, 0, -1), V(0, 0, 1)
    mesh.add_face([a, b, V(1, 1, 1), V(1, 1, -1)])
    mesh.add_face([b, a, V(1, -1, -1), V(1, -1, 1)])
    for edge in mesh.edges:
        edge.soft = True
    vp.scene.version += 1
    style = _style(edges=False, profiles=True, endpoints=True, endpoint_type="square")
    render(style)
    assert renderer.marker_batches
    style.profiles = False
    assert not _ink(render(style)).any()
    assert renderer.marker_batches == []


def test_dashes_follow_layers_and_switch_off_without_repainting_geometry(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    vp.scene.layers.append(Layer("Dashed", linetype="dashed"))
    vp.scene.mesh.edges[0].layer = "Dashed"
    vp.scene.version += 1
    solid = _ink(render(_style(dashes=False))).any(axis=0)
    dashed = _ink(render(_style(dashes=True))).any(axis=0)
    assert 0.4 < dashed.sum() / solid.sum() < 0.85
    assert vp.scene.mesh.edges[0].layer == "Dashed"


def test_colors_follow_material_and_world_axis_of_transformed_instances(drawing):
    vp, render, _renderer = drawing
    mesh = Scene().mesh
    mesh.add_edge(V(-1, 0, 0), V(1, 0, 0))
    group = Group(mesh)
    group.xform = QMatrix4x4()
    group.xform.rotate(90, 0, 1, 0)
    group.material = {"color": (0.9, 0.15, 0.1)}
    vp.scene.groups.append(group)
    vp.scene.version += 1
    material = render(_style(edge_color_mode="material", profiles=True, profile_width=3))
    axis = render(_style(edge_color_mode="axis", profiles=True, profile_width=3))
    same = render(_style(edge_color_mode="same", profiles=True, profile_width=3))
    assert (material[:, :, 0].astype(int) > material[:, :, 1].astype(int) + 60).sum() > 100
    assert (axis[:, :, 2].astype(int) > axis[:, :, 0].astype(int) + 60).sum() > 100
    assert not (same[:, :, 2].astype(int) > same[:, :, 0].astype(int) + 60).any()


def test_back_edges_remain_dashed_when_layer_dashes_are_disabled(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    hidden = _ink(render(_style(dashes=False), depth=0))
    back = _ink(render(_style(dashes=False, back_edges=True), depth=0))
    assert not hidden.any()
    assert 80 < back.sum() < 400


def test_frame_changes_reuse_geometry_and_document_reset_releases_it(drawing):
    vp, render, renderer = drawing
    _line(vp)
    render(_style(extensions=True))
    original = next(iter(renderer.geometry.values()))
    vp.camera.distance = 7
    render(_style(extensions=True))
    assert next(iter(renderer.geometry.values())) is original
    assert len(renderer.batches) == 1
    renderer.clear()
    assert renderer.geometry == {} and renderer.batches == []


def test_near_plane_and_section_clipping_leave_no_spurious_lines(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    from PySide6.QtGui import QVector4D
    vp._clip_vecs = [QVector4D(1, 0, 0, 0)]
    image = render(_style(extensions=True, extension_length=20))
    mask = _ink(image)
    assert not mask[:, :WIDTH // 2 - 1].any()
    assert mask[:, WIDTH // 2:].any()


def test_every_section_plane_clips_the_styled_edges(drawing):
    """The active plane and the faces of the section box, not just one."""
    vp, render, _renderer = drawing
    _line(vp)
    from PySide6.QtGui import QVector4D
    full = np.flatnonzero(_ink(render(_style(extensions=True))).any(axis=0))
    vp._clip_vecs = [QVector4D(1, 0, 0, 0.5), QVector4D(-1, 0, 0, 0.5)]
    for kwargs in (dict(extensions=True, extension_length=20),
                   dict(depth_cue=True),
                   dict(endpoints=True, endpoint_length=20),
                   dict(endpoints=True, endpoint_type="round", endpoint_size=20)):
        ink = np.flatnonzero(_ink(render(_style(**kwargs))).any(axis=0))
        half = (full[-1] - full[0]) / 4
        assert ink[0] == pytest.approx(WIDTH / 2 - half, abs=4), kwargs
        assert ink[-1] == pytest.approx(WIDTH / 2 + half, abs=4), kwargs


@pytest.mark.parametrize("perspective", [False, True])
@pytest.mark.parametrize("dpr", [1, 2])
def test_regular_styled_edges_stay_behind_a_thin_board(cube_viewport, monkeypatch, perspective, dpr):
    """A dashed layer sends every edge through the styled renderer: the ones
    behind a board must not show through it (#1569)."""
    vp, scene = cube_viewport, cube_viewport.scene
    monkeypatch.setattr(vp, "devicePixelRatioF", lambda: float(dpr))
    # Edges of faces seen edge-on, 2 cm behind a 4 x 4 m board.
    scene.mesh.add_face([V(-2, -1.02, -2), V(2, -1.02, -2), V(2, -1.02, 2), V(-2, -1.02, 2)])
    scene.mesh.add_face([V(-.5, -1, -.5), V(.5, -1, -.5), V(.5, 0, -.5), V(-.5, 0, -.5)])
    scene.layers[0].linetype = "dashed"
    scene.version += 1
    vp.camera.set_view("front")
    vp.camera.perspective = perspective
    scene.display_style = _style()
    image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
        (image.height(), image.bytesPerLine() // 4, 4))[:, :image.width(), :3]
    mvp = vp.camera.projection_matrix() * vp.camera.view_matrix()
    a, b = mvp.map(V(-1.9, -1.02, -1.9)), mvp.map(V(1.9, -1.02, 1.9))
    x0, x1 = sorted(int((p.x() + 1) * 450) for p in (a, b))
    y0, y1 = sorted(int((1 - p.y()) * 375) for p in (a, b))
    board = pixels[max(y0, 0):y1, max(x0, 0):x1]
    assert board.size and board.max(axis=2).min() > 200


@pytest.mark.parametrize("effect", ["depth_cue", "extensions", "endpoints"])
def test_styled_edges_above_the_section_plane_stay_hidden(cube_viewport, effect):
    """The whole frame, against the plain edges of the same cut (#1602)."""
    from core.section import SectionPlane
    vp, scene = cube_viewport, cube_viewport.scene
    scene.show_section_planes = False
    plane = SectionPlane(V(0, 0, 0), V(0, 0, 1))
    scene.section_planes.append(plane)
    scene.set_active_section(plane)
    scene.version += 1

    def top(**kwargs):
        scene.display_style = _style(**kwargs)
        image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
            (image.height(), image.bytesPerLine() // 4, 4))
        return np.flatnonzero((pixels[:, :image.width(), :3].max(axis=2) < 30).any(axis=1))[0]

    assert top(**{effect: True}) >= top() - 6


def test_soft_edges_only_reappear_at_silhouettes_when_profiles_are_enabled(drawing):
    vp, render, _renderer = drawing
    mesh = vp.scene.mesh
    a, b = V(0, 0, -1), V(0, 0, 1)
    mesh.add_face([a, b, V(1, 1, 1), V(1, 1, -1)])
    mesh.add_face([b, a, V(1, -1, -1), V(1, -1, 1)])
    shared = next(edge for edge in mesh.edges if len(edge.faces) == 2)
    shared.soft = True
    vp.scene.version += 1
    off = _ink(render(_style(profiles=False)))
    on = _ink(render(_style(profiles=True, profile_width=5)))
    assert not off[HEIGHT // 2, WIDTH // 2 - 1:WIDTH // 2 + 1].any()
    assert on[HEIGHT // 2, WIDTH // 2 - 1:WIDTH // 2 + 1].all()


def test_extension_lengths_are_independent_of_zoom(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    for distance in (3.0, 8.0):
        vp.camera.distance = distance
        plain = _ink(render(_style())).any(axis=0)
        extended = _ink(render(_style(extensions=True, extension_length=10))).any(axis=0)
        assert extended.sum() - plain.sum() == pytest.approx(20, abs=2)


def test_independent_material_stays_assigned_when_switching_edge_color_modes(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    edge = vp.scene.mesh.edges[0]
    edge.material = {"color": [0.1, 0.8, 0.2]}
    painted = render(_style(edge_color_mode="material", profiles=True, profile_width=3))
    uniform = render(_style(edge_color_mode="same", profiles=True, profile_width=3))
    axes = render(_style(edge_color_mode="axis", profiles=True, profile_width=3))
    assert (painted[:, :, 1].astype(int) > painted[:, :, 0].astype(int) + 60).sum() > 100
    assert not (uniform[:, :, 1].astype(int) > uniform[:, :, 0].astype(int) + 60).any()
    assert (axes[:, :, 0].astype(int) > axes[:, :, 1].astype(int) + 60).sum() > 100
    assert edge.material == {"color": [0.1, 0.8, 0.2]}


def test_export_profile_pen_remains_independent_of_the_regular_edge_pen(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    vp._export_size = (WIDTH, HEIGHT)
    vp._export_edge_px = 1
    vp._export_profile_px = 6
    image = render(_style(profiles=True, profile_width=1))
    assert _ink(image)[:, WIDTH // 2].sum() >= 6


def _rows(mask):
    return np.flatnonzero(mask.any(axis=1))


def test_hand_drawn_edges_bow_overshoot_and_stay_near_their_line(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    plain = _ink(render(_style()))
    assert np.array_equal(render(_style(hand_amount=7)), render(_style()))
    hand = _ink(render(_style(hand_drawn=True, hand_amount=6, hand_double=False)))
    plain_rows, hand_rows = _rows(plain), _rows(hand)
    # It strays from the ruled line, but by about its amount, no more.
    assert len(hand_rows) > len(plain_rows) + 2
    assert hand_rows[0] >= plain_rows[0] - 6 * 2 and hand_rows[-1] <= plain_rows[-1] + 6 * 2
    # With Edge extensions off, the stroke ends at its points.
    plain_x = np.flatnonzero(plain.any(axis=0))
    hand_x = np.flatnonzero(hand.any(axis=0))
    assert abs(hand_x[0] - plain_x[0]) <= 2 and abs(hand_x[-1] - plain_x[-1]) <= 2
    # One continuous stroke: every column between its ends has ink.
    assert hand[:, hand_x[0]:hand_x[-1] + 1].any(axis=0).all()
    # On, each end runs past its point by a share of the length (a third to
    # all of it), a different share at each end; negative, it falls short.
    longer = np.flatnonzero(_ink(render(_style(
        hand_drawn=True, hand_amount=6, hand_double=False,
        extensions=True, extension_length=18))).any(axis=0))
    assert plain_x[0] - 18 - 1 <= longer[0] <= plain_x[0] - 6 + 1
    assert plain_x[-1] + 6 - 1 <= longer[-1] <= plain_x[-1] + 18 + 1
    assert (plain_x[0] - longer[0]) != (longer[-1] - plain_x[-1])
    shorter = np.flatnonzero(_ink(render(_style(
        hand_drawn=True, hand_amount=6, hand_double=False,
        extensions=True, extension_length=-18))).any(axis=0))
    assert plain_x[0] + 6 - 1 <= shorter[0] <= plain_x[0] + 18 + 1
    assert plain_x[-1] - 18 - 1 <= shorter[-1] <= plain_x[-1] - 6 + 1


def test_hand_drawn_strokes_are_steady_from_frame_to_frame_and_per_edge(drawing):
    vp, render, _renderer = drawing
    vp.scene.mesh.add_edge(V(-1, -0.6, 0), V(1, -0.6, 0))
    vp.scene.mesh.add_edge(V(-1, 0.6, 0), V(1, 0.6, 0))
    vp.scene.version += 1
    style = _style(hand_drawn=True, hand_amount=5, hand_double=False)
    first = render(style)
    assert np.array_equal(first, render(style))
    mask = _ink(first)
    upper, lower = mask[:HEIGHT // 2], mask[HEIGHT // 2:]

    def centre(half):
        columns = np.flatnonzero(half.any(axis=0))[20:-20]
        return np.array([np.flatnonzero(half[:, c]).mean() for c in columns])

    # Each edge has a stroke of its own, not one wobble copied to both.
    a, b = centre(upper), centre(lower)
    size = min(len(a), len(b))
    assert np.ptp(a[:size] - b[:size]) > 1.0


def test_hand_drawn_technical_lines_stay_straighter_and_overshoot_less(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    plain = _ink(render(_style()))
    sketch = _ink(render(_style(hand_drawn=True, hand_amount=8, hand_double=False)))
    technical = _ink(render(_style(hand_drawn=True, hand_amount=8, hand_style="technical")))
    assert len(_rows(technical)) < len(_rows(sketch))
    # Still drawn by hand, yet without Edge extensions it ends at its points
    # (a detail drawing's clean corners); with them, it crosses them.
    plain_x = np.flatnonzero(plain.any(axis=0))
    tech_x = np.flatnonzero(technical.any(axis=0))
    assert not np.array_equal(technical, plain)
    assert abs(tech_x[0] - plain_x[0]) <= 2 and abs(tech_x[-1] - plain_x[-1]) <= 2
    crossing = np.flatnonzero(_ink(render(_style(
        hand_drawn=True, hand_amount=8, hand_style="technical",
        extensions=True, extension_length=6))).any(axis=0))
    assert plain_x[0] - 6 - 1 <= crossing[0] < plain_x[0]
    assert plain_x[-1] < crossing[-1] <= plain_x[-1] + 6 + 1
    # A technical drawing is inked once, whatever the double stroke says.
    assert np.array_equal(
        render(_style(hand_drawn=True, hand_amount=8, hand_style="technical")),
        render(_style(hand_drawn=True, hand_amount=8, hand_style="technical",
                      hand_double=False)))


def test_ruled_edges_keep_the_plain_program_and_hand_drawn_build_their_own(drawing):
    vp, render, renderer = drawing
    _line(vp)
    render(_style(profiles=True, profile_width=3))
    # The plain geometry shader may emit one quad only: declaring more
    # vertices slows every edge down, even ruled ones.
    assert list(renderer.programs) == [False]
    render(_style(hand_drawn=True))
    assert set(renderer.programs) == {False, True}
    assert renderer.programs[False] is not renderer.programs[True]


def test_hand_drawn_double_stroke_adds_a_lighter_pass_and_keeps_opaque_alpha(drawing):
    vp, render, _renderer = drawing
    _line(vp)
    single = render(_style(hand_drawn=True, hand_amount=6, hand_double=False))
    double = render(_style(hand_drawn=True, hand_amount=6, hand_double=True))
    assert _ink(double).sum() > _ink(single).sum()
    assert np.all(double[:, :, 3] == 255)


def test_hand_drawn_strokes_ignore_unwritten_clip_distances_and_restore_them(drawing):
    """The viewport switches on a clip distance per section cut. An edge
    shader that left one unwritten cut a hand-drawn strip (many vertices)
    in pieces in the live view: every one is written, none cuts here."""
    vp, render, _renderer = drawing
    _line(vp)
    gl = vp._gl
    for index in range(1, 7):
        gl.glEnable(0x3000 + index)
    try:
        hand = _ink(render(_style(hand_drawn=True, hand_amount=4, hand_double=False)))
        columns = np.flatnonzero(hand.any(axis=0))
        assert len(columns) > WIDTH // 4
        assert hand[:, columns[0]:columns[-1] + 1].any(axis=0).all()
        assert all(gl.glIsEnabled(0x3000 + index) for index in range(1, 7))
    finally:
        for index in range(1, 7):
            gl.glDisable(0x3000 + index)


def test_styled_edges_are_cut_by_every_section_plane(drawing):
    """A section box cuts with six planes at once: each one must cut."""
    from PySide6.QtGui import QVector4D
    vp, render, _renderer = drawing
    _line(vp)
    plain_x = np.flatnonzero(_ink(render(_style(profiles=True, profile_width=3))).any(axis=0))
    # Keep -0.5 <= x <= 0.5: the middle half of the line.
    vp._clip_vecs = [QVector4D(1, 0, 0, 0.5), QVector4D(-1, 0, 0, 0.5)]
    cut_x = np.flatnonzero(_ink(render(_style(profiles=True, profile_width=3,
                                              extensions=True, extension_length=10))).any(axis=0))
    middle = (plain_x[0] + plain_x[-1]) / 2
    quarter = (plain_x[-1] - plain_x[0]) / 4
    # Cut ends get no extension: the stroke stops at both planes.
    assert cut_x[0] == pytest.approx(middle - quarter, abs=2)
    assert cut_x[-1] == pytest.approx(middle + quarter, abs=2)


@pytest.mark.parametrize("width", [1, 3])
def test_a_section_plane_hides_the_cut_away_edges_in_the_viewport(cube_viewport, width):
    """The viewport keeps its cuts in ``_clip_vecs``; styled edges (any
    profile wider than 1 px) read a ``_clip_vec`` gone since the section box
    and kept drawing the edges of the part a cut hides."""
    from core.section import SectionPlane
    vp = cube_viewport
    scene = vp.scene
    mvp = vp.camera.projection_matrix() * vp.camera.view_matrix()

    def project(point):
        p = mvp.map(point)
        return np.rint([(p.x() + 1) * 450, (1 - p.y()) * 375]).astype(int)

    def pixels():
        image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
        return np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
            (750, image.bytesPerLine() // 4, 4))[:, :900, :3].copy()

    def darkest(image, x, y):
        return image[y - 1:y + 2, x - 1:x + 2].max(axis=2).min()

    scene.display_style = _style(profiles=True, profile_width=width, section_fill=False)
    whole = pixels()
    # The edges of the face at x = 1, at a quarter, half and three quarters.
    samples = []
    for edge in scene.mesh.edges:
        if edge.a.x() > 0.99 and edge.b.x() > 0.99:
            for t in (0.25, 0.5, 0.75):
                x, y = project(edge.a + (edge.b - edge.a) * t)
                if darkest(whole, x, y) <= 60:       # drawn, without the cut
                    samples.append((x, y))
    assert len(samples) >= 3
    plane = SectionPlane(V(0, 0, 0), V(1, 0, 0), name="A")
    scene.section_planes.append(plane)
    scene.set_active_section(plane)
    scene.version += 1
    cut = pixels()
    assert all(darkest(cut, x, y) > 60 for x, y in samples), samples


@pytest.mark.parametrize("width", [1, 3])
def test_switching_a_section_plane_off_brings_the_whole_model_back(cube_viewport, width):
    """A frame with no cut left the last cut's clip distances (and its
    plane count) on: the faces stayed cut after the plane was switched off,
    while styled edges drew the whole model — lines where nothing was."""
    from core.section import SectionPlane
    vp = cube_viewport
    scene = vp.scene

    def pixels():
        image = vp.render_image(900, 750, overlays=False).convertToFormat(QImage.Format_RGBA8888)
        return np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
            (750, image.bytesPerLine() // 4, 4))[:, :900, :3].copy()

    scene.display_style = _style(profiles=True, profile_width=width, section_fill=False)
    whole = pixels()
    plane = SectionPlane(V(0, 0, 0), V(1, 0, 0), name="A")
    scene.section_planes.append(plane)
    scene.set_active_section(plane)
    scene.version += 1
    assert not np.array_equal(pixels(), whole)
    scene.set_active_section(None)
    scene.version += 1
    assert np.array_equal(pixels(), whole)


def _hue(image):
    """Mean RGB of the drawn (non-white) pixels."""
    rgb = image[:, :, :3].astype(float)
    drawn = rgb.min(axis=2) < 200
    return rgb[drawn].mean(axis=0)


def test_a_line_type_with_its_own_colour_inks_its_edges_with_it(drawing):
    """A membrane drawn as a red dashed line type: red with «Layer line»
    on, whatever the colour mode; the style's colour with it off."""
    from core.layers import set_linetype_color
    vp, render, _renderer = drawing
    _line(vp)
    vp.scene.layers.append(Layer("Membrane", linetype="dashed"))
    set_linetype_color(vp.scene, "dashed", (0.85, 0.1, 0.1))
    vp.scene.mesh.edges[0].layer = "Membrane"
    vp.scene.version += 1
    for mode in ("same", "material", "layer"):
        red = _hue(render(_style(edge_color_mode=mode, profiles=True, profile_width=3)))
        assert red[0] > 150 and red[1] < 90 and red[2] < 90, (mode, red)
    black = _hue(render(_style(dashes=False, profiles=True, profile_width=3)))
    assert black.max() < 90, black


def test_by_layer_colours_each_edge_with_its_layer(drawing):
    vp, render, _renderer = drawing
    vp.scene.mesh.add_edge(V(-1, 0, -0.5), V(1, 0, -0.5)).layer = "Walls"
    vp.scene.mesh.add_edge(V(-1, 0, 0.5), V(1, 0, 0.5))
    vp.scene.layers.append(Layer("Walls", color=(0.1, 0.6, 0.2)))
    vp.scene.version += 1
    image = render(_style(edge_color_mode="layer", profiles=True, profile_width=3))
    green = _hue(image[HEIGHT // 2:])          # the edge at z = -0.5, below
    plain = _hue(image[:HEIGHT // 2])          # the default layer's edge
    assert green[1] > green[0] + 60 and green[1] > green[2] + 60, green
    assert plain.max() < 90, plain
def test_the_loose_hand_runs_past_its_ends_as_faint_construction_lines(drawing):
    """Loose: past its ends a line is finer and fainter than along it."""
    vp, render, _renderer = drawing
    _line(vp)
    plain_x = np.flatnonzero(_ink(render(_style())).any(axis=0))
    image = render(_style(hand_drawn=True, hand_style="loose", hand_amount=3,
                          hand_double=False, extensions=True, extension_length=30))
    dark = 255 - image[:, :, :3].min(axis=2).astype(int)        # ink, 0..255
    inked = np.flatnonzero((dark > 30).any(axis=0))
    assert inked[0] < plain_x[0] - 8                              # it runs past
    middle = dark[:, (plain_x[0] + plain_x[-1]) // 2].max()
    beyond = dark[:, inked[0]:plain_x[0] - 4].max()
    assert beyond < 0.75 * middle, (beyond, middle)
    # The other hands draw past their ends with the line's own ink.
    sketch = render(_style(hand_drawn=True, hand_amount=3, hand_double=False,
                           extensions=True, extension_length=30))
    sdark = 255 - sketch[:, :, :3].min(axis=2).astype(int)
    assert sdark[:, plain_x[0] - 12:plain_x[0] - 4].max() > beyond
