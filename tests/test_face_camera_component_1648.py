# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Issue #1648: «Always Face Camera» on a component's right-click. A tree or
a person drawn flat turns toward the camera as the view orbits, every copy
of the component with it, in one undoable step that a save keeps. The turn
is the one an imported face-me figure already has (``billboard = "mesh"``)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402

from core.group import Group  # noqa: E402
from core.history import (FaceCameraCommand, History,  # noqa: E402
                          InsertGroupCommand, face_camera_targets)
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402


def _tree(name="Tree", at=(0.0, 0.0), mesh=None):
    """A flat «tree»: a trunk and a crown standing in the XZ plane, placed
    at ``at`` by its matrix (the definition's mesh is shared by copies)."""
    g = Group(mesh if mesh is not None else Mesh(), name=name)
    if mesh is None:
        trunk = g.mesh.add_face([V(-0.1, 0, 0), V(0.1, 0, 0),
                                 V(0.1, 0, 1), V(-0.1, 0, 1)])
        crown = g.mesh.add_face([V(-1, 0, 1), V(1, 0, 1), V(1, 0, 3),
                                 V(-1, 0, 3)])
        trunk.attrs["color"] = (0.4, 0.3, 0.2)
        crown.attrs["color"] = (0.2, 0.6, 0.2)
    g.component = True
    t = QMatrix4x4()
    t.translate(at[0], at[1], 0)
    g.xform = t
    return g


def _scene_with_two_trees():
    scene = Scene()
    history = History(scene)
    a = _tree("Tree")
    b = _tree("Tree", at=(5.0, 2.0), mesh=a.mesh)       # a copy of it
    other = _tree("Bush", at=(-4.0, 0.0))               # another component
    for g in (a, b, other):
        history.execute(InsertGroupCommand(g))
    return scene, history, a, b, other


def test_the_option_reaches_every_copy_and_undoes_in_one_step():
    scene, history, a, b, other = _scene_with_two_trees()
    targets, possible = face_camera_targets(scene, [a])
    assert possible and set(map(id, targets)) == {id(a), id(b)}
    history.execute(FaceCameraCommand(targets, True))
    assert a.billboard == "mesh" and b.billboard == "mesh"
    assert other.billboard is False                     # not its component
    history.undo()
    assert a.billboard is False and b.billboard is False
    history.redo()
    assert a.billboard == "mesh" and b.billboard == "mesh"
    history.execute(FaceCameraCommand(targets, False))
    assert a.billboard is False and b.billboard is False


def test_undo_with_the_component_open_holds_when_leaving_it():
    # #1778 review: the option turned on, one copy opened, Ctrl+Z (undo
    # does not leave the edit), and out: that copy turned again, the
    # other did not.
    scene, history, a, b, _other = _scene_with_two_trees()
    history.execute(FaceCameraCommand([a, b], True))
    scene.begin_group_edit(a)
    assert a.billboard is False                 # stands still while open
    history.undo()
    assert not scene.stands_open(a)             # a save writes it off
    scene.end_group_edit()
    assert a.billboard is False and b.billboard is False
    # And the way back: redo with it open turns it on for when it leaves.
    scene.begin_group_edit(a)
    history.redo()
    assert a.billboard is False and scene.stands_open(a)
    scene.end_group_edit()
    assert a.billboard == "mesh" and b.billboard == "mesh"
    # Turned off from inside (another copy picked), and undone, inside too.
    scene.begin_group_edit(a)
    history.execute(FaceCameraCommand([a, b], False))
    assert not scene.stands_open(a) and b.billboard is False
    history.undo()
    assert scene.stands_open(a) and b.billboard == "mesh"
    scene.end_group_edit()
    assert a.billboard == "mesh"


def test_plain_groups_and_picture_cutouts_are_not_offered():
    scene = Scene()
    plain = _tree("Slab")
    plain.component = False
    cutout = _tree("Person")
    cutout.billboard = True               # an image cutout faces already
    scene.groups.extend([plain, cutout])
    assert face_camera_targets(scene, [plain, cutout]) == ([], False)


def test_a_component_with_groups_inside_cannot_turn_on():
    scene = Scene()
    tree = _tree()
    tree.adopt([_tree("Leaf")])
    scene.groups.append(tree)
    targets, possible = face_camera_targets(scene, [tree])
    assert targets == [tree] and not possible
    # ...but an imported face-me holding groups can still be turned off.
    tree.billboard = "mesh"
    assert face_camera_targets(scene, [tree])[1]


def test_the_option_survives_a_save(tmp_path):
    from formats.igz import load_into, save_scene
    scene, history, a, b, _other = _scene_with_two_trees()
    history.execute(FaceCameraCommand(face_camera_targets(scene, [a])[0]))
    path = tmp_path / "trees.igz"
    save_scene(scene, path)
    again = Scene()
    load_into(again, path)
    trees = [g for g in again.groups if g.name == "Tree"]
    assert len(trees) == 2 and all(g.billboard == "mesh" for g in trees)
    assert next(g for g in again.groups if g.name == "Bush").billboard is False


def test_it_stands_still_while_open_and_turns_again_on_leaving(tmp_path):
    """Opened, the geometry is edited where it really stands (with its
    edges, inside its edit box), not turned toward the eye; an auto-save
    meanwhile still writes the option."""
    from formats.igz import load_into, save_scene
    scene, history, a, b, _other = _scene_with_two_trees()
    history.execute(FaceCameraCommand(face_camera_targets(scene, [a])[0]))
    scene.begin_group_edit(a)
    assert a.billboard is False and scene.stands_open(a)
    assert b.billboard == "mesh"                  # the other copy still turns
    path = tmp_path / "open.igz"
    save_scene(scene, path)                       # an auto-save mid-edit
    scene.end_group_edit()
    assert a.billboard == "mesh" and not scene.stands_open(a)
    again = Scene()
    load_into(again, path)
    assert all(g.billboard == "mesh" for g in again.groups
               if g.name == "Tree")


def _window():
    from views.main_window import MainWindow
    win = MainWindow()
    win.viewport.scene.groups.clear()
    win.viewport.scene.version += 1
    return win


def _close(win):
    win._saved_version = win.viewport.scene.version
    win.close()


def test_the_right_click_offers_it_checked_and_greyed(monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu
    import views.main_window as mw

    class _Menu(QMenu):
        opened: list = []

        def exec(self, *a, **k):
            _Menu.opened.append(self)
            return None

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win = _window()
    try:
        sc = win.viewport.scene
        tree, plain = _tree(), _tree("Slab", at=(4.0, 0.0))
        plain.component = False
        nested = _tree("Grove", at=(8.0, 0.0))
        nested.adopt([_tree("Leaf")])
        sc.groups.extend([tree, plain, nested])
        sc.version += 1

        def entry(sel, text):
            _Menu.opened.clear()
            sc.select(sel)
            win.show_viewport_context_menu(QPoint(0, 0))
            return next((a for a in _Menu.opened[0].actions()
                         if a.text() == text), None)

        act = entry([tree], "Always Face Camera")
        assert act is not None and act.isCheckable() and act.isEnabled()
        assert not act.isChecked()
        act.trigger()                                  # turns it on
        assert tree.billboard == "mesh"
        act = entry([tree], "Always Face Camera")
        assert act.isChecked()
        act.trigger()                                  # and off again
        assert tree.billboard is False
        win.viewport.history.undo()
        assert tree.billboard == "mesh"

        assert entry([plain], "Always Face Camera") is None
        grey = entry([nested], "Always Face Camera (has groups inside)")
        assert grey is not None and not grey.isEnabled()
    finally:
        _close(win)


def test_the_view_turns_the_placed_component_from_its_feet():
    """On, the copy is drawn by the face-me pass, turned about the vertical
    axis through its PLACED feet (the matrix applied), not the file origin."""
    win = _window()
    vp = win.viewport
    try:
        sc = vp.scene
        tree = _tree(at=(5.0, 2.0))
        sc.groups.append(tree)
        sc.version += 1
        vp.history.execute(FaceCameraCommand([tree], True))
        assert tree in vp._faceme_figures()
        base = vp._faceme_base(tree)
        assert base is not None
        _arrays, colors, anchor, nh = base
        assert len(colors) == 2                         # trunk and crown
        assert abs(anchor[0] - 5.0) < 1e-6 and abs(anchor[1] - 2.0) < 1e-6
        assert abs(anchor[2]) < 1e-6                    # the feet
        assert abs(abs(nh[1]) - 1.0) < 1e-6             # its front: +/-Y
        vp.history.undo()
        assert tree not in vp._faceme_figures()
    finally:
        _close(win)


def test_the_turn_points_its_front_at_the_camera():
    import math
    win = _window()
    vp = win.viewport
    try:
        tree = _tree(at=(5.0, 2.0))
        tree.billboard = "mesh"
        vp.scene.groups.append(tree)
        vp.scene.version += 1
        _a, _c, anchor, nh = vp._faceme_base(tree)
        cam = vp.camera
        for yaw in (0.0, 70.0, 160.0, 250.0):
            cam.perspective = yaw != 160.0          # parallel views too
            cam.target = V(5.0, 2.0, 1.0)
            cam.yaw = math.radians(yaw)
            turn = vp._faceme_turn(tree)
            front = turn.mapVector(V(float(nh[0]), float(nh[1]), 0.0))
            look = vp._faceme_dir(V(5.0, 2.0, 0.0))
            ln = math.hypot(look.x(), look.y())
            cos = (front.x() * look.x() + front.y() * look.y()) / ln
            assert cos > 0.999, yaw
            feet = turn.map(V(float(anchor[0]), float(anchor[1]),
                              float(anchor[2])))
            assert (feet - V(5.0, 2.0, 0.0)).length() < 1e-5   # stays put
    finally:
        _close(win)


def test_a_turning_component_looks_like_a_still_one_in_its_pose():
    """Lit, painted and edged like any component (Etapa 2: «que se vea
    igual que cuando no gira»): the frame of a turning tree is the frame of
    a still copy placed in the very pose it turned to."""
    import math
    import time
    import numpy as np
    import pytest
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from views.main_window import MainWindow
    win = MainWindow()
    try:
        win.resize(700, 600)
        win.show()
        QApplication.processEvents()
        vp = win.viewport
        if getattr(vp, "_gl", None) is None or not vp.isValid():
            pytest.skip("no OpenGL context on this platform")
        vp.grabFramebuffer()
        vp.scene.groups[:] = []
        tree = _tree()
        vp.scene.groups.append(tree)
        vp.scene.version += 1
        cam = vp.camera
        cam.perspective = True
        cam.target = V(0, 0, 1.6)
        cam.yaw = math.radians(55.0)
        cam.pitch = math.radians(12.0)
        cam.distance = 9.0

        def shot():
            vp.update()
            end = time.time() + 0.3
            while time.time() < end:
                QApplication.processEvents()
            img = vp.grabFramebuffer().convertToFormat(
                QImage.Format_RGBA8888)
            return np.frombuffer(img.constBits(), np.uint8).reshape(
                img.height(), img.bytesPerLine())[:, :img.width() * 4] \
                .reshape(img.height(), img.width(), 4)[..., :3].astype(int)

        vp.history.execute(FaceCameraCommand([tree], True))
        turn = vp._faceme_turn(tree)
        turning = shot()
        vp.history.undo()                        # still again, then placed
        tree.xform = turn * tree.xform           # where it had turned to
        vp.scene.version += 1
        still = shot()
        green = (turning[..., 1] > turning[..., 0] + 30).sum()
        assert green > 2000                      # the crown is on screen
        diff = np.abs(turning - still)
        assert diff.mean() < 1.0
        assert np.percentile(diff.max(axis=2), 99.5) < 40
    finally:
        win._saved_version = win.viewport.scene.version
        win.close()


def test_every_figure_turned_at_once_matches_its_own_turn():
    """The frame turns every figure in one NumPy pass (06-12: 3 118 of them
    one by one were ~0.1 s of each orbit frame); each turn must be the one
    ``_faceme_turn`` gives that figure, in perspective and in parallel."""
    import math
    win = _window()
    vp = win.viewport
    try:
        trees = []
        for i, at in enumerate(((5.0, 2.0), (-3.0, 7.5), (12.0, -4.0),
                                (0.0, 0.0))):
            t = _tree(name=f"T{i}", at=at)
            t.billboard = "mesh"
            if i == 2:                          # a placed, turned copy
                m = QMatrix4x4(t.xform)
                m.rotate(33.0, 0.0, 0.0, 1.0)
                t.xform = m
            vp.scene.groups.append(t)
            trees.append(t)
        vp.scene.version += 1
        if vp._program is None:
            vp._program = object()              # the pass needs a program
        vp._turning_pack = lambda groups: {id(g): {} for g in groups}
        cam = vp.camera
        for yaw, persp in ((0.0, True), (70.0, True), (160.0, False),
                           (250.0, True), (300.0, False)):
            cam.perspective = persp
            cam.target = V(1.0, 2.0, 1.0)
            cam.yaw = math.radians(yaw)
            vp._tick = getattr(vp, "_tick", 0) + 1
            draws = {id(g): turn for g, _r, turn, _f in vp._turning_draws()}
            assert set(draws) == {id(t) for t in trees}
            for t in trees:
                want = vp._faceme_turn(t)
                got = draws[id(t)]
                for i in range(4):
                    c = want.column(i)
                    for a, b in zip(got[4 * i:4 * i + 4],
                                    (c.x(), c.y(), c.z(), c.w())):
                        assert abs(a - b) < 1e-4, (yaw, t.name, i)
    finally:
        _close(win)
