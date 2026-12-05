# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Exploding many groups at once is ONE step and gives exactly what
exploding them one by one gave.

Edit ▸ Explode ran one :class:`ExplodeGroupCommand` per selected group: two
copies of the whole loose mesh per group, and the merge of overlapping
planes boxed every loose face once per group — 400 separate boxes took
5 s, quadratic. :class:`ExplodeGroupsCommand` explodes them in the same
order under one snapshot, with the merge looking only at the faces near
each group. Every case here builds the same scene twice, explodes it the
old way (one command per group) and the new way, and compares everything:
faces with their loops, holes and attrs, edges with their flags and curve
contours, vertices, the groups that came out, images, the selection — and
then undo and redo."""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QMatrix4x4
from PySide6.QtGui import QVector3D as V

from core.group import Group
from core.history import (ExplodeGroupCommand, ExplodeGroupsCommand,
                          GroupInContextCommand, History)
from core.image_plane import ImagePlane
from core.mesh import Mesh
from core.scene import Scene


# ---- building blocks ---------------------------------------------------------

def _box_loops(x0, y0, z0, x1, y1, z1):
    p = [V(x0, y0, z0), V(x1, y0, z0), V(x1, y1, z0), V(x0, y1, z0),
         V(x0, y0, z1), V(x1, y0, z1), V(x1, y1, z1), V(x0, y1, z1)]
    return [[p[i] for i in idx] for idx in (
        (0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
        (2, 3, 7, 6), (3, 0, 4, 7))]


def _box_mesh(*box, paint=None, layer=None):
    m = Mesh()
    for i, loop in enumerate(_box_loops(*box)):
        f = m.add_face(loop)
        if paint and i % 2 == 0:
            f.attrs["color"] = paint
        if layer and i == 1:
            f.attrs["layer"] = layer
    return m


def _box(*box, name="Caja", xform=None, material=None, paint=None,
         layer=None):
    g = Group(_box_mesh(*box, paint=paint, layer=layer), name=name)
    g.xform = xform
    if material:
        g.material = {"color": material}
    return g


def _prism_mesh(cx, cy, r, h, sides=12):
    """A cylinder: rims tagged as curves, soft side seams, one hidden edge."""
    m = Mesh()
    ring = [V(cx + r * math.cos(2 * math.pi * i / sides),
              cy + r * math.sin(2 * math.pi * i / sides), 0)
            for i in range(sides)]
    top = [p + V(0, 0, h) for p in ring]
    m.add_face(list(reversed(ring)))
    m.add_face(top)
    for i in range(sides):
        j = (i + 1) % sides
        m.add_face([ring[i], ring[j], top[j], top[i]])
    m.tag_curve(ring)
    m.tag_curve(top)
    for i in range(sides):
        e = m.find_edge(m.vertex_at(ring[i]), m.vertex_at(top[i]))
        e.soft = True
    m.find_edge(m.vertex_at(ring[0]), m.vertex_at(ring[1])).hidden = True
    return m


def _move(x, y=0.0, z=0.0):
    t = QMatrix4x4()
    t.translate(x, y, z)
    return t


def _image(name="foto.png"):
    return ImagePlane(name, V(0, 0, 3), V(2, 0, 0), V(0, 1, 0), 1.0, name)


# ---- the scenes ----------------------------------------------------------------

def scene_separate(n=30):
    s = Scene()
    k = int(math.ceil(math.sqrt(n)))
    for i in range(n):
        x, y = (i % k) * 2.0, (i // k) * 2.0
        s.groups.append(_box(x, y, 0, x + 1, y + 1, 1, name=f"C{i}"))
    return s, list(s.groups)


def scene_touching_row():
    """A row of boxes that share walls, and a stack: every explode merges."""
    s = Scene()
    for i in range(8):
        s.groups.append(_box(i, 0, 0, i + 1, 1, 1, name=f"R{i}",
                             paint=f"#00{i}0{i}0" if i % 3 else None))
    for i in range(3):
        s.groups.append(_box(0, 3, i, 1, 4, i + 1, name=f"S{i}"))
    return s, list(s.groups)


def scene_overlapping_plane():
    """Boxes standing on a loose floor, on each other's top, and half
    overlapping walls: coplanar faces that overlap with area."""
    s = Scene()
    floor = s.mesh.add_face([V(-1, -1, 0), V(6, -1, 0), V(6, 6, 0),
                             V(-1, 6, 0)])
    floor.attrs["color"] = "#808080"
    floor.attrs["layer"] = "Piso"
    s.groups.append(_box(0, 0, 0, 2, 2, 1, name="Base"))
    s.groups.append(_box(0.5, 0.5, 1, 1.5, 1.5, 2, name="Encima",
                         material="#ff0000"))
    s.groups.append(_box(2, 0.5, 0, 3, 1.5, 0.5, name="Lado"))
    s.groups.append(_box(2, 1, 0, 3, 3, 0.5, name="Solapa"))
    s.groups.append(_box(4, 4, 0, 5, 5, 1, name="Suelta"))
    return s, list(s.groups)


def scene_nested_and_components():
    """Nested groups under a moved parent, component copies sharing a
    definition (with curves and soft edges), painted and on layers."""
    s = Scene()
    proto = _prism_mesh(0, 0, 0.5, 1.0)
    copies = []
    for i in range(4):
        c = Group(proto, name="Columna")
        c.xform = _move(i * 1.0, 0, 0)        # copies touch each other
        c.component = True
        copies.append(c)
    copies[1].material = {"color": "#0000ff"}
    copies[2].layer = "Estructura"
    parent = _box(0, 3, 0, 2, 5, 1, name="Padre", material="#00ff00")
    parent.xform = _move(0.5, 0.5, 0)
    kid_world = _box(0, 3, 1, 1, 4, 2, name="Hijo")
    kid_inst = Group(proto, name="Columna")
    kid_inst.xform = _move(1, 4, 1)
    kid_inst.component = True
    kid_world.explode_offset = None
    parent.children = [kid_world, kid_inst]
    inner = _box(5, 5, 0, 6, 6, 1, name="Interior")
    holder = _box(5, 5, 1, 6, 6, 2, name="Contenedor", layer="Muros")
    holder.children = [inner]
    s.groups.extend(copies + [parent, holder])
    return s, list(s.groups)


def scene_with_images():
    s = Scene()
    a = _box(0, 0, 0, 1, 1, 1, name="ConFoto")
    a.images = [_image("a.png")]
    b = Group(Mesh(), name="SoloFoto")
    b.images = [_image("b.png")]
    b.xform = _move(3, 0, 0)
    c = _box(1, 0, 0, 2, 1, 1, name="Vecina")
    s.groups.extend([a, b, c])
    return s, list(s.groups)


def scene_mixed_selection():
    """Loose faces and edges selected along with the groups; one group
    left out of the selection; groups exploded in selection order."""
    s = Scene()
    f = s.mesh.add_face([V(0, 0, 0), V(3, 0, 0), V(3, 3, 0), V(0, 3, 0)])
    e = s.mesh.add_edge(V(10, 0, 0), V(11, 0, 0))
    a = _box(0, 0, 0, 1, 1, 1, name="A")
    b = _box(1, 1, 0, 2, 2, 1, name="B")
    c = _box(5, 5, 0, 6, 6, 1, name="NoSeleccionada")
    d = _box(0.5, 0.5, 0, 1.5, 1.5, 0.5, name="D")
    s.groups.extend([a, b, c, d])
    s.selection = {f, e}
    return s, [d, a, b]


def scene_tiles():
    """Flat tiles: a group of two tiles on a loose floor with an opening
    (one old face under two new ones, one over the opening), a big slab
    with an opening over two loose tiles (one new face over two old ones),
    then a group of tiles over the slab."""
    s = Scene()
    s.mesh.add_face([V(0, 0, 0), V(4, 0, 0), V(4, 4, 0), V(0, 4, 0)],
                    [[V(1.2, 1.2, 0), V(1.8, 1.2, 0), V(1.8, 1.8, 0),
                      V(1.2, 1.8, 0)]])           # an opening under a tile
    s.mesh.add_face([V(10, 0, 0), V(11, 0, 0), V(11, 1, 0), V(10, 1, 0)])
    s.mesh.add_face([V(11, 0, 0), V(12, 0, 0), V(12, 1, 0), V(11, 1, 0)])

    def tiles(name, *squares, hole=None):
        m = Mesh()
        for x0, y0, x1, y1 in squares:
            m.add_face([V(x0, y0, 0), V(x1, y0, 0), V(x1, y1, 0),
                        V(x0, y1, 0)], hole and [hole])
        return Group(m, name=name)
    s.groups.append(tiles("Par", (1, 1, 2, 2), (2, 1, 3, 2)))
    s.groups.append(tiles("Losa", (9.5, -0.5, 12.5, 1.5), hole=[
        V(10.6, 0.6, 0), V(10.9, 0.6, 0), V(10.9, 0.9, 0),
        V(10.6, 0.9, 0)]))
    s.groups.append(tiles("Encima", (10, 0, 10.5, 0.5), (10.5, 0, 11.5, 0.5),
                          (11.5, 0.5, 12, 1)))
    return s, list(s.groups)


SCENES = {
    "tiles": scene_tiles,
    "separate": scene_separate,
    "touching_row": scene_touching_row,
    "overlapping_plane": scene_overlapping_plane,
    "nested_and_components": scene_nested_and_components,
    "with_images": scene_with_images,
    "mixed_selection": scene_mixed_selection,
}


# ---- the comparison ----------------------------------------------------------------

def _p(v):
    return (round(v.x(), 7), round(v.y(), 7), round(v.z(), 7))


def _val(v):
    if isinstance(v, dict):
        return tuple(sorted((k, _val(x)) for k, x in v.items()))
    if isinstance(v, (list, tuple)):
        return tuple(_val(x) for x in v)
    if isinstance(v, QMatrix4x4):
        return tuple(round(x, 7) for x in v.data())
    if isinstance(v, V):
        return _p(v)
    if isinstance(v, (int, float, str, bool, type(None))):
        return v
    return type(v).__name__


def _mesh(m):
    curves: dict = {}

    def contour(c):
        # Curve ids are numbers off a global counter: compare which edges
        # share one, not the numbers.
        return None if c is None else curves.setdefault(c, len(curves))
    faces = tuple((tuple(_p(v.position) for v in f.loop),
                   tuple(tuple(_p(v.position) for v in h)
                         for h in f.hole_loops),
                   _val(dict(f.attrs)), bool(getattr(f, "interior", False)))
                  for f in m.faces)
    edges = tuple((_p(e.v0.position), _p(e.v1.position), e.soft, e.hidden,
                   e.layer, contour(e.curve), getattr(e, "polygon", None),
                   len(e.faces), _val(getattr(e, "attrs", None)))
                  for e in m.edges)
    return faces, edges, tuple(_p(v.position) for v in m.vertices)


def _group(g):
    return (g.name, _val(g.xform), _val(g.material), _val(g.axes),
            _val(g.explode_offset), getattr(g, "layer", None),
            getattr(g, "component", None), _mesh(g.mesh),
            tuple(_group(c) for c in g.children or ()),
            tuple(_image_fp(i) for i in getattr(g, "images", None) or ()))


def _image_fp(im):
    return tuple(_p(p) for p in im.corners())


def picture(scene):
    """Everything an explode can change, comparable across two scenes."""
    m = scene.mesh
    where = {}
    for kind, items in (("f", m.faces), ("e", m.edges), ("g", scene.groups),
                        ("i", scene.image_planes)):
        for i, x in enumerate(items):
            where[id(x)] = (kind, i)
    selection = tuple(sorted(where.get(id(x), ("?", type(x).__name__))
                             for x in scene.selection))
    return (_mesh(m), tuple(_group(g) for g in scene.groups),
            tuple(_image_fp(i) for i in scene.image_planes), selection)


def _same_objects(scene):
    return ([id(g) for g in scene.groups], [id(f) for f in scene.mesh.faces],
            [id(e) for e in scene.mesh.edges], set(map(id, scene.selection)))


def _old_way(scene, hist, groups, ctx=None):
    for g in groups:
        cmd = ExplodeGroupCommand(g)
        hist.execute(GroupInContextCommand(cmd, ctx) if ctx else cmd)


def _new_way(scene, hist, groups, ctx=None):
    cmd = ExplodeGroupsCommand(groups)
    assert hist.execute(GroupInContextCommand(cmd, ctx) if ctx else cmd)


def _compare(build):
    pictures = {}
    for way in ("old", "new"):
        scene, groups = build()
        if not scene.selection:
            scene.selection = set(groups)
        else:
            scene.selection |= set(groups)
        hist = History(scene)
        start = picture(scene)
        objects = _same_objects(scene)
        steps = len(groups)
        if way == "old":
            _old_way(scene, hist, groups)
        else:
            _new_way(scene, hist, groups)
            assert len(hist.undo_stack) == 1        # one step
        done = picture(scene)
        for _ in range(steps if way == "old" else 1):
            assert hist.undo()
        assert picture(scene) == start
        assert _same_objects(scene) == objects     # the very same objects
        for _ in range(steps if way == "old" else 1):
            assert hist.redo()
        assert picture(scene) == done
        pictures[way] = done
    assert pictures["new"] == pictures["old"]
    return pictures["new"]


@pytest.mark.parametrize("name", sorted(SCENES))
def test_explode_many_is_exactly_one_by_one(name):
    _compare(SCENES[name])


@pytest.mark.parametrize("name", sorted(SCENES))
def test_explode_many_by_grid_is_exactly_one_by_one(name, monkeypatch):
    """The same with the faces filed in a grid from the first few, and
    cells so small that most boxes are too big to file by cell."""
    from core import history
    monkeypatch.setattr(history._FaceBoxes, "_GRID_FROM", 4)
    monkeypatch.setattr(history._FaceBoxes, "_MAX_CELLS", 8)
    _compare(SCENES[name])


def test_curves_meeting_later_are_split_as_one_by_one():
    """Separate boxes first (their lines leave the curves alone), then
    copies of a cylinder whose rims share one curve id and touch: the
    contours split the same way as with one command per group."""
    def build():
        s, groups = scene_separate(6)
        proto = _prism_mesh(0, 0, 0.5, 1.0)
        for i in range(3):
            c = Group(proto, name="Columna")
            c.xform = _move(20 + i * 1.0)
            c.component = True
            s.groups.append(c)
        loose = _prism_mesh(30, 0, 0.5, 1.0)
        for f in loose.faces:
            s.mesh.add_face(list(f.vertices))
        return s, list(s.groups)
    _compare(build)


def _on_active_layer(builder):
    def build():
        from core.layers import Layer
        scene, groups = builder()
        if scene.layer("Activa") is None:
            scene.layers.append(Layer("Activa"))
        scene.active_layer = "Activa"
        return scene, groups
    return build


@pytest.mark.parametrize("name", ["touching_row", "overlapping_plane",
                                  "with_images", "separate"])
def test_explode_many_with_an_active_layer(name):
    """New faces and lines go onto the active layer the same way (#1366)."""
    _compare(_on_active_layer(SCENES[name]))


def test_a_line_two_exploded_copies_share_stays_on_the_active_layer():
    """The one difference with one command per group, on purpose. Two
    touching copies share a seam: the first explode put it on the active
    layer, and the second, laying its own (layerless) seam over it, took
    the layer away — the line stayed visible when the layer was hidden.
    In one step the seam is new geometry of the step and goes onto the
    active layer like every other line the explode lets out."""
    from core.layers import Layer
    scene = Scene()
    scene.layers.append(Layer("Activa"))
    scene.active_layer = "Activa"
    proto = _prism_mesh(0, 0, 0.5, 1.0)
    copies = []
    for i in range(2):
        c = Group(proto, name="Columna")
        c.xform = _move(i * 1.0)
        c.component = True
        copies.append(c)
    scene.groups.extend(copies)
    scene.selection = set(copies)
    hist = History(scene)
    _new_way(scene, hist, copies)
    m = scene.mesh
    seam = m.find_edge(m.vertex_at(V(0.5, 0, 0)), m.vertex_at(V(0.5, 0, 1)))
    assert seam.soft and seam.layer == "Activa"
    assert all(e.layer == "Activa" for e in m.edges)
    assert all(f.attrs.get("layer") == "Activa" for f in m.faces)


def test_what_comes_out_over_an_old_face_goes_on_the_active_layer():
    """The other difference, on purpose. D, then B, land on a loose floor
    with no layer; B's bottom, less the corner D already covers, is
    bounded only by lines that came out of the groups. One command per
    group judged it against what D had left, took D's lines for old ones
    and left that piece off the active layer — B exploded alone put it
    on. In one step it goes on, as with B alone."""
    from core.layers import Layer
    scene = Scene()
    scene.layers.append(Layer("Activa"))
    scene.active_layer = "Activa"
    floor = scene.mesh.add_face([V(0, 0, 0), V(3, 0, 0), V(3, 3, 0),
                                 V(0, 3, 0)])
    d = _box(0.5, 0.5, 0, 1.5, 1.5, 0.5, name="D")
    b = _box(1, 1, 0, 2, 2, 1, name="B")
    scene.groups.extend([d, b])
    scene.selection = {floor, d, b}
    hist = History(scene)
    _new_way(scene, hist, [d, b])
    on_floor = [f for f in scene.mesh.faces
                if all(abs(v.z()) < 1e-9 for v in f.vertices)]
    inside_b = [f for f in on_floor
                if all(1 - 1e-9 <= v.x() <= 2 + 1e-9
                       and 1 - 1e-9 <= v.y() <= 2 + 1e-9 for v in f.vertices)]
    assert inside_b and all(f.attrs.get("layer") == "Activa"
                            for f in inside_b)
    rest = [f for f in on_floor if f not in inside_b and any(
        v.x() < 0.5 or v.x() > 2 for v in f.vertices)]
    assert rest and all("layer" not in f.attrs for f in rest)


def test_explode_many_merges_what_the_earlier_ones_left():
    """The row of touching boxes ends as one solid: shared walls merged,
    even between two boxes exploded in the same step."""
    faces, _edges, _verts = _compare(scene_touching_row)[0]
    rings = [frozenset(f[0]) for f in faces]
    assert len(rings) == len(set(rings))           # no coincident faces
    # 8 boxes in a row share 7 walls, a stack of 3 shares 2 floors.
    assert len(faces) == (8 * 6 - 7) + (3 * 6 - 2)


def _in_open_group(builder):
    def run(way):
        scene, groups = builder()
        outer = Group(Mesh(), name="Casa")
        outer.children = list(scene.groups)
        scene.groups[:] = [outer]
        scene.begin_group_edit(outer)
        ctx = scene.edit_group
        scene.selection = set(groups)
        hist = History(scene)
        start = (picture(scene), _val(ctx.xform), ctx.component)
        if way == "old":
            _old_way(scene, hist, groups, ctx)
            n = len(groups)
        else:
            _new_way(scene, hist, groups, ctx)
            n = 1
        done = (picture(scene), _val(ctx.xform), ctx.component)
        for _ in range(n):
            hist.undo()
        assert (picture(scene), _val(ctx.xform), ctx.component) == start
        for _ in range(n):
            hist.redo()
        assert (picture(scene), _val(ctx.xform), ctx.component) == done
        scene.end_group_edit()
        return done, picture(scene)
    return run


@pytest.mark.parametrize("name", ["touching_row", "nested_and_components",
                                  "overlapping_plane"])
def test_explode_many_inside_an_open_group(name):
    run = _in_open_group(SCENES[name])
    assert run("new") == run("old")


def test_open_group_turns_into_a_holder_as_it_did():
    """Two childless boxes exploded inside an open group: the group became
    a holder of groups at the first one, while the second still stood in
    it, and stays one — the old commands did that step by step."""
    def build():
        s = Scene()
        s.groups.extend([_box(0, 0, 0, 1, 1, 1, name="A"),
                         _box(3, 0, 0, 4, 1, 1, name="B")])
        return s, list(s.groups)
    run = _in_open_group(build)
    new, old = run("new"), run("old")
    assert new == old
    assert new[0][1] is not None                  # ctx.xform was set


def test_a_group_already_gone_is_skipped_as_its_command_failed():
    def build():
        s, groups = scene_separate(4)
        ghost = _box(9, 9, 0, 10, 10, 1, name="Fantasma")   # not in the model
        return s, groups[:2] + [ghost] + groups[2:]
    pictures = []
    for way in (_old_way, _new_way):
        scene, groups = build()
        scene.selection = set(groups)
        hist = History(scene)
        way(scene, hist, groups)
        pictures.append(picture(scene))
    assert pictures[0] == pictures[1]


def test_the_menu_explodes_a_selection_in_one_step():
    from views.main_window import MainWindow
    scene, groups = scene_separate(5)
    scene.selection = set(groups)
    hist = History(scene)
    win = SimpleNamespace(
        _remember_command=lambda label, fn: None,
        viewport=SimpleNamespace(scene=scene, update=lambda: None),
        _can_make_here=lambda: True,
        _execute_make=hist.execute,
        _on_explode_image=lambda: None)
    MainWindow._on_explode_group(win)
    assert scene.groups == [] and len(scene.mesh.faces) == 30
    assert len(hist.undo_stack) == 1
    assert isinstance(hist.undo_stack[0], ExplodeGroupsCommand)
    hist.undo()
    assert scene.groups == groups and not scene.mesh.faces


def test_the_menu_keeps_one_group_on_its_own_command():
    from views.main_window import MainWindow
    scene, groups = scene_separate(1)
    scene.selection = set(groups)
    hist = History(scene)
    win = SimpleNamespace(
        _remember_command=lambda label, fn: None,
        viewport=SimpleNamespace(scene=scene, update=lambda: None),
        _can_make_here=lambda: True,
        _execute_make=hist.execute,
        _on_explode_image=lambda: None)
    MainWindow._on_explode_group(win)
    assert isinstance(hist.undo_stack[0], ExplodeGroupCommand)


def test_explode_many_is_linear():
    """400 separate boxes were 5 s; the cost per box must not grow with
    the boxes already exploded."""
    import time

    def timed(n):
        scene, groups = scene_separate(n)
        scene.selection = set(groups)
        hist = History(scene)
        t = time.perf_counter()
        _new_way(scene, hist, groups)
        return time.perf_counter() - t
    timed(20)                                       # warm up imports
    small, big = timed(100), timed(400)
    assert big < 1.5
    assert big < 8 * small + 0.05
