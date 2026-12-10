# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A recreated GL context (the viewport moved to another window — what the
MultiView extension does) must not leave lazily made GL objects behind: the
image-plane VAO of the old context was bound in the new one and the app
segfaulted (10-10). initializeGL forgets them; the next frame remakes them."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])


def test_the_lazy_gl_objects_are_forgotten_when_the_context_is_remade():
    from views.main_window import MainWindow
    win = MainWindow()
    vp = win.viewport
    try:
        sentinel = object()
        for name in vp._LAZY_GL:
            setattr(vp, name, sentinel)
        vp._proto_draw = {"k": sentinel}
        vp._fbo_size = (640, 480)
        vp._forget_context_objects()
        assert all(getattr(vp, name) is None for name in vp._LAZY_GL)
        assert vp._proto_draw == {}
        assert vp._fbo_size == (0, 0)
    finally:
        win._saved_version = vp.scene.version
        win.close()


def test_a_remade_context_sends_the_model_again():
    """The buffers of a new context are empty: the sync must not skip the
    geometry because it sent it to the old one (same version, same content
    key, same parts held)."""
    from views.main_window import MainWindow
    win = MainWindow()
    vp = win.viewport
    try:
        vp._vbo_parts["faces"] = ([b"x"], 1, [1])
        vp._edges_version = vp.scene.version
        vp._edges_content_key = ("kept",)
        vp._forget_context_objects()
        assert vp._vbo_parts == {}
        assert vp._edges_version == -1
        assert vp._edges_content_key is None
    finally:
        win._saved_version = vp.scene.version
        win.close()


def test_a_window_shown_with_a_model_in_it_draws_the_model():
    """A main window shown with geometry already in its scene: Qt may make
    the viewport's context twice on the way to the screen (it does on the
    offscreen platform), and the model sent to the first one was never sent
    to the second — the view came out empty (05-12)."""
    import pytest
    from PySide6.QtGui import QVector3D as V
    from views.main_window import MainWindow
    win = MainWindow()
    vp = win.viewport
    sc = vp.scene
    try:
        vp.resize(800, 600)
        p = [V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0),
             V(0, 0, 2), V(4, 0, 2), V(4, 4, 2), V(0, 4, 2)]
        for idx in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
                    (2, 3, 7, 6), (3, 0, 4, 7)):
            sc.mesh.add_face([p[i] for i in idx])
        sc.version += 1
        win.show()
        for _ in range(10):
            _app.processEvents()
        if getattr(vp, "_gl", None) is None or not vp.isValid() \
                or vp._program is None:
            pytest.skip("no OpenGL context on this platform")
        st = sc.display_style
        st.sky, st.profiles = False, False
        vp.camera.perspective = False
        vp.camera.set_view("front")
        vp.camera.fit_to(V(-2, -2, -1), V(6, 6, 4))
        vp.repaint()
        _app.processEvents()
        img = vp.grabFramebuffer()
        dpr = img.width() / max(vp.width(), 1)
        x, y = vp._world_to_pixel(V(2, 0, 1))
        c = img.pixelColor(int(x * dpr), int(y * dpr))
        bg = st.background
        assert max(abs(c.redF() - bg[0]), abs(c.greenF() - bg[1]),
                   abs(c.blueF() - bg[2])) > 0.03       # the cube's face
    finally:
        win._saved_version = sc.version
        win.close()


def _lazily_made_gl_attrs() -> set:
    """Every ``self._x_vao`` / ``self._x_vbo`` the viewport makes with
    ``_create_dynamic*`` OUTSIDE ``initializeGL`` (where everything is
    made again anyway): the frame makes them on first use."""
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "views" / "viewport"
    found = set()
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or fn.name == "initializeGL":
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Assign):
                    continue
                call = node.value
                if not (isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr.startswith("_create_dynamic")):
                    continue
                for target in node.targets:
                    elts = (target.elts if isinstance(target, ast.Tuple)
                            else [target])
                    for elt in elts:
                        if (isinstance(elt, ast.Attribute)
                                and isinstance(elt.value, ast.Name)
                                and elt.value.id == "self"):
                            found.add(elt.attr)
    return found


def test_every_lazily_made_vao_is_forgotten_with_the_context():
    """Whatever the frame makes on first use must be in ``_LAZY_GL``: the
    face-camera figures' VAOs were not, and a view of the Plaza opened in a
    separate window crashed on Windows (0xc0000005 in Qt6OpenGL.dll, inside
    QOpenGLVertexArrayObject::bind, 08-12). Catches the next one."""
    from views.viewport.gl_setup import GLSetupMixin
    made = _lazily_made_gl_attrs()
    assert {"_turn_vcol_vao", "_img_vao", "_pv_edges_vao"} <= made
    missing = sorted(made - set(GLSetupMixin._LAZY_GL))
    assert not missing, f"not forgotten with the context: {missing}"


def test_terrain_and_survey_are_not_drawn_from_the_new_empty_buffers():
    """initializeGL makes the terrain's and the survey's buffers again with
    room for two vertices: their old vertex counts would draw far past them
    (out-of-bounds read on the GPU)."""
    from views.main_window import MainWindow
    win = MainWindow()
    vp = win.viewport
    try:
        vp._terrain_count = 30000
        vp._photo_count = 90000
        vp._turning_draws_memo = ((1, id(vp.scene)), [object()])
        vp._forget_context_objects()
        assert vp._terrain_count == 0
        assert vp._photo_count == 0
        assert vp._turning_draws_memo is None
    finally:
        win._saved_version = vp.scene.version
        win.close()
