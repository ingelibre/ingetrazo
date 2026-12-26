# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Group: a self-contained chunk of geometry with its own mesh.

The scene's main mesh welds every coincident vertex (sticky geometry), so a
block drawn against a wall fuses with it. A Group isolates geometry into its
*own* :class:`~core.mesh.Mesh` (still in world coordinates for now — no instance
transform yet, that's Components): nothing welds across the group boundary, so it
moves and edits as a unit without dragging the rest of the model.

Selected as a unit and moved/exploded via the commands in :mod:`core.history`.
"""
from __future__ import annotations

import copy
import itertools
import uuid

from core.mesh import Mesh

_counter = itertools.count(1)


def new_uid() -> str:
    """A fresh group identity: random, so two documents merged (a ``.igz``
    imported as a component) never collide."""
    return uuid.uuid4().hex[:16]


def _highest_group_number(names) -> int:
    """The largest N among the automatic "Group N" entries in ``names``."""
    import re
    top = 0
    for n in names:
        m = re.match(r"^Group (\d+)$", n or "")
        if m:
            top = max(top, int(m.group(1)))
    return top


def reserve_group_names(names) -> None:
    """Move the automatic "Group N" counter past every N in ``names`` — a
    document that comes back with its names must not hand a new group a
    name it already uses."""
    global _counter
    top = _highest_group_number(names)
    nxt = next(_counter)
    _counter = itertools.count(max(nxt, top + 1))


import contextlib


@contextlib.contextmanager
def document_name_scope(names):
    """Number auto-named groups from a document's own ``names`` while it
    loads, not from the session's counter.

    A file can carry groups with no name (everything saved before names
    were written, some imports). Numbering those from the session counter
    made the names a document saves back depend on whatever was opened
    earlier in the session (issue #943). Inside the scope the counter
    continues the document's own highest "Group N", in document order;
    on exit the session counter moves past everything the document used,
    so a group created by hand afterwards never reuses one of its
    numbers either."""
    global _counter
    saved = _counter
    local = itertools.count(_highest_group_number(names) + 1)
    _counter = local
    try:
        yield
    finally:
        first_unused = next(local)
        session_next = next(saved)
        _counter = itertools.count(max(first_unused, session_next))


class Group:
    __slots__ = ("mesh", "name", "layer", "ifc", "billboard", "xform",
                 "children", "owner", "context", "text3d", "hidden", "uid",
                 "material", "axes", "component", "exploded",
                 "explode_offset", "ext", "locked", "images", "source",
                 "definition", "array", "casts_shadows", "receives_shadows")

    @property
    def shadow_flags(self) -> int:
        return int(not self.casts_shadows) | (int(not self.receives_shadows) << 1)

    def __init__(self, mesh: Mesh | None = None, name: str | None = None) -> None:
        self.mesh = mesh if mesh is not None else Mesh()
        self.name = name or f"Group {next(_counter)}"
        # Layer / tag name (None = default layer).
        self.layer = None
        # BIM tag ({"class": "IfcWall", "name": ...}) or None — see core/bim.py.
        self.ifc = None
        # Face-me billboard: the group's textured quad rotates
        # around its vertical anchor axis to face the camera every frame.
        self.billboard = False
        # 3D text (core/text3d.py): the parameters this container was
        # generated from — text, font, height… — so it can be re-edited and
        # laid out again in place. ``None`` on every other group.
        self.text3d = None
        # Live array (core/array.py): how this container's copies were
        # laid out — count, step, repeat or divide — so they can be laid
        # out again. ``None`` on every other group.
        self.array = None
        # Extensions' own parameters for this container, by extension key
        # ({"windowizer": {...}}): kept with copies and saved in the .igz,
        # and apart from ``ifc``, which the BIM panel replaces when it
        # retags. ``None`` when no extension wrote here.
        self.ext = None
        # Hide: the object stays in the document but draws,
        # picks, snaps and exports as if it were not there — until Unhide,
        # or the scene that remembers it visible (Rafael, 2026-09-16: «una
        # escena en donde esto esté oculto»). A hidden TAG hides by layer;
        # this hides the one object.
        self.hidden = False
        # Lock: the object stays drawn but cannot be picked, selected or
        # opened — so no tool can move or edit it — until it is unlocked
        # from the Browser. Saved in the .igz (the Project
        # Structure plugin of #87 kept it outside the document: «the
        # padlock function is not saved in the .igz file»).
        self.locked = False
        self.casts_shadows = True
        self.receives_shadows = True
        #: The external file this component was loaded from — its whole
        #: path, from Insert (a document), My Library or the kept
        #: components of another document (Reload reads it again, see
        #: core/insert.py); its file name alone from the component library
        #: and in documents written before — or ``None`` for one
        #: modelled here. A Tape Measure resize of the whole model leaves
        #: such a component at its real size and only moves it
        #: (core/resize.py): a chair placed in a plan stays a chair when
        #: the plan is rescaled.
        self.source = None
        #: The DEFINITION's name — what every copy of a component shares
        #: («Puerta»), apart from ``name``, this copy's own («Puerta
        #: izquierda»), as a cut list labels each piece (issue #199). Each
        #: placement carries it and the copies keep it equal (see
        #: ``core.history.RenameDefinitionCommand``). ``None`` = the copy's
        #: own name is the definition's too, as in documents written
        #: before it existed. Read it through :func:`definition_name`.
        self.definition = None
        # Stable identity that survives save/load — what a scene names when
        # it remembers which objects it hides. Fresh per object; a copy gets
        # its own (see ``copy_group``).
        self.uid = new_uid()
        #: The container's own paint (the usual convention: a group or component
        #: instance takes a material, and every face inside that wears the
        #: default material shows it; a face painted itself keeps its own —
        #: issue #47, @pacaeiro). Same keys as a face's attrs: ``color`` or
        #: ``texture``, ``opacity``, ``mat``. ``None`` = unpainted.
        self.material: dict | None = None
        #: Exploded view (core/explode.py). On a container: ``{"factor",
        #: "mode"}`` while its parts are pulled apart, ``None`` assembled.
        #: On a part: the ``(x, y, z)`` translation, in the container's
        #: frame, the explosion added to its matrix — what Reassemble
        #: takes back off, so a part moved by hand meanwhile keeps that.
        self.exploded: dict | None = None
        self.explode_offset: tuple | None = None
        # Component instance: when set, ``mesh`` is a PROTOTYPE in
        # local coordinates SHARED with sibling instances, and ``xform`` maps
        # local -> world. ``None`` = classic group (mesh in world coords).
        # Instances render/pick through transformed chunk arrays; transform
        # tools compose into ``xform`` (O(1)); geometry edits first
        # ``materialize`` the instance ("make unique").
        self.xform = None
        # Nested placements the group OWNS: each a Group with an ``xform``
        # over a SHARED prototype mesh, in this group's coordinates. They
        # render, pick and export as part of their parent — one object to
        # the user, however deep the tree — which is what lets an imported
        # component keep the sharing its .skp file gave it.
        #
        # Without them a component's internal repetition was flattened on
        # import: the hedge in piscina.igz is 4480 + 5120 faces placed 48
        # times, and it arrived as 230400 real ones. Twenty-four times the
        # geometry, for the element that is 89% of that model — which is
        # why the .skp we wrote was 80 MB against the original's 14, and
        # why a web .skp viewer laboured over our copy of a model it draws
        # fluently itself.
        self.children: list = []
        # Set only on the throwaway placement proxies the viewport builds for
        # nested children: the top-level object a click must select. A real
        # group in ``scene.groups`` always has ``owner is None``.
        self.owner = None
        # The group-edit context this entry belongs to, while the viewport is
        # INSIDE a group: its children and their subtrees carry it, so the
        # draw passes know they are the subject and not the surroundings.
        # ``None`` at the root and on anything outside the open context.
        self.context = None
        #: The LOCAL AXES of a classic group (issue #44, @pacaeiro): where
        #: its own red/green/blue sit in the world, as a matrix whose
        #: columns are the axes and whose translation is the origin. A
        #: classic group keeps its mesh in world coordinates, so without
        #: this every Move/Rotate/Scale baked the turn into the vertices and
        #: the group forgot which way it faced. ``None`` = the world axes.
        #: A component instance does not use it: its ``xform`` IS its axes.
        self.axes = None
        #: Whether this instance is a COMPONENT — a definition its copies
        #: share, as Make Component or a .skp import makes it — or a
        #: GROUP that only carries a matrix: a group of groups (``adopt``
        #: makes every container an instance) or a copied group waiting to
        #: be edited. Only meaningful with an ``xform``; read it through
        #: :meth:`is_component` (issue #90, @fafecm: «the parent group
        #: always becomes a component»).
        self.component = True
        # Imported photos remain ImagePlane entities when wrapped in a group
        # or component.  They are deliberately not converted to textured
        # faces: display styles may suppress face textures, while a photo is
        # visible in every style (including Wireframe), as images in a model should.
        # Coordinates are local to ``xform`` exactly like this group's mesh.
        self.images: list = []

    def is_component(self) -> bool:
        """A component instance, as the user knows it — not merely a group
        that carries a matrix."""
        return self.xform is not None and bool(self.component)

    def adopt(self, children) -> None:
        """Take ``children`` as nested placements, guaranteeing the invariant
        every consumer relies on: **a group that owns placements is always an
        instance**.

        Move, Rotate and Scale compose into ``xform`` for an instance and walk
        the vertices otherwise — and walking the vertices would move the
        group's own mesh while leaving its children behind. An identity
        transform costs nothing and closes that road."""
        from PySide6.QtGui import QMatrix4x4
        self.children = list(children)
        if self.children and self.xform is None:
            self.xform = QMatrix4x4()

    def is_instance(self) -> bool:
        return self.xform is not None

    def materialize(self) -> None:
        """Bake this instance into its OWN world-space mesh ('make
        unique'): sibling instances keep the shared prototype untouched.
        Editing into an instance no longer does this — the session edits a
        world copy and shares it back on leaving (Scene.begin_group_edit).

        Nested placements are baked in too and then dropped — ``world_mesh``
        already folded them, so keeping them would draw and export the
        child geometry a second time."""
        if self.xform is None and not self.children:
            return
        images = []
        for group, matrix in iter_placements(self):
            for image in getattr(group, "images", None) or ():
                images.append(image.transformed(matrix)
                              if matrix is not None else image.copy())
        frame = group_frame(self)
        self.mesh = world_mesh(self)
        self.xform = None
        self.axes = frame                   # baked, but it still faces its way
        self.children = []
        self.images = images

    def make_unique(self) -> None:
        """Make Unique: this instance stops sharing with its siblings.

        A COMPONENT stays a component — a definition of its own with this
        one copy, placed where it was: a private copy of its mesh and of
        every subgroup below it, so editing it never reaches the others
        and the subgroups stay subgroups (issue #90, @fafecm: «it explodes
        all the subgroups within it»). It used to come out a group, which
        is not what Make Unique says (#620: «the new component»).

        A copied GROUP (the copy entering a group makes unique on the way
        in) bakes into a classic group without nested placements
        (``materialize``), or keeps its tree, privately, with them."""
        from PySide6.QtGui import QMatrix4x4
        if self.is_component():
            self.mesh = transformed_mesh(self.mesh, QMatrix4x4(), preserve_uids=False)
            self.images = [image.copy() for image in self.images]
            self.children = [_independent_copy(c)
                             for c in (self.children or ())]
            return
        if self.images and not self.children:
            # A copied photo group stops sharing its definition, but keeps
            # the placement matrix: all transform commands can continue to
            # move the non-topological image in O(1).
            self.mesh = transformed_mesh(self.mesh, QMatrix4x4(), preserve_uids=False)
            self.images = [image.copy() for image in self.images]
            return
        if not self.children:
            self.materialize()
            for face in self.mesh.faces:
                face.uid = None
            return
        self.mesh = transformed_mesh(self.mesh, QMatrix4x4(), preserve_uids=False)
        self.images = [image.copy() for image in self.images]
        self.children = [_independent_copy(c) for c in self.children]
        # Nothing shared any more: what is left is a group of groups.
        self.component = False

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        kind = " instance" if self.xform is not None else ""
        return (f"Group({self.name!r}{kind}: {len(self.mesh.faces)} faces, "
                f"{len(self.mesh.edges)} edges)")


# ---- Local axes (issue #44) ---------------------------------------------------

def carry_axes(group, m) -> None:
    """A classic group's geometry was just transformed by ``m`` in world
    space: its axes go with it (the analogue of composing ``xform`` for an
    instance). Instances are left alone — their ``xform`` already moved."""
    if group is None or getattr(group, "xform", None) is not None:
        return
    from PySide6.QtGui import QMatrix4x4
    base = group.axes if group.axes is not None else QMatrix4x4()
    group.axes = m * base


def group_frame(group):
    """The world matrix of ``group``'s own axes, or ``None`` for the world
    axes. ``axes`` lives in the space of the group's mesh, so the frame is
    ``xform · axes``: an instance's placement, a classic group's stored
    axes, or both when a classic group became an instance (a container's
    child once the container is opened)."""
    if group is None:
        return None
    xform = getattr(group, "xform", None)
    axes = getattr(group, "axes", None)
    if xform is None:
        return axes
    return xform if axes is None else xform * axes


def frame_axes(m):
    """``(origin, x, y, z)`` of a frame matrix, the three axes made unit and
    square to each other (a scaled or skewed placement still draws
    orthogonal axes; red first, green squared to it, blue from both — and
    a mirrored placement keeps its handedness). ``m=None`` is the world."""
    from PySide6.QtGui import QVector3D
    if m is None:
        return (QVector3D(0, 0, 0), QVector3D(1, 0, 0), QVector3D(0, 1, 0),
                QVector3D(0, 0, 1))
    o = m.map(QVector3D(0, 0, 0))
    x = m.mapVector(QVector3D(1, 0, 0))
    y = m.mapVector(QVector3D(0, 1, 0))
    z = m.mapVector(QVector3D(0, 0, 1))
    if x.length() < 1e-12:
        x = QVector3D(1, 0, 0)
    x = x.normalized()
    y = y - x * QVector3D.dotProduct(y, x)
    if y.length() < 1e-12:
        y = QVector3D.crossProduct(z, x)
    y = y.normalized()
    zz = QVector3D.crossProduct(x, y).normalized()
    if QVector3D.dotProduct(zz, z) < 0:
        zz = -zz                           # a mirrored placement
    return o, x, y, zz


def make_billboard_group(image_path: str, height: float, name: str,
                         aspect: float, position=None) -> Group:
    """A face-me billboard group: one textured quad, ``height`` metres tall,
    anchored at ``position`` (origin by default). The viewport rotates it
    around that anchor to face the camera."""
    from PySide6.QtGui import QVector3D
    mesh = Mesh()
    w = height * aspect
    p = position if position is not None else QVector3D(0, 0, 0)
    quad = [p + QVector3D(-w / 2, 0, 0), p + QVector3D(w / 2, 0, 0),
            p + QVector3D(w / 2, 0, height), p + QVector3D(-w / 2, 0, height)]
    face = mesh.add_face(quad)
    face.attrs["texture"] = {"path": str(image_path), "sw": w, "sh": height}
    g = Group(mesh, name=name)
    g.billboard = True
    return g


def _implicit_uvw(face, tex, minv):
    """The world→UV map a textured face WITHOUT a fitted ``uvw`` is
    rendering with, recovered at its PRE-transform positions: the planar
    projection (:func:`core.texture.face_uv_axes`) is anchored to the
    face's normal, so once the geometry turns, the projection turns with
    the NEW normal and the texture slides — while the live preview keeps
    the UVs it generated before the turn. Materialising the projection
    the face is showing now (positions run back through ``minv``, the
    inverse of the transform about to be accounted for) pins that look
    into a ``uvw`` the remap below can carry. ``None`` for a degenerate
    face, whose projection is meaningless either way."""
    from PySide6.QtGui import QVector3D

    from core.texture import face_uv_axes
    pts = [minv.map(p) for p in face.vertices]
    if len(pts) < 3:
        return None
    # Newell's normal, as ``Face.normal`` — the one the renderer projects
    # with. The first corner's cross product picked another plane on a
    # sliver or a slightly warped face (a tree's bark strip), and the image
    # jumped to that projection as the face moved (#1034).
    nx = ny = nz = 0.0
    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        nx += (a.y() - b.y()) * (a.z() + b.z())
        ny += (a.z() - b.z()) * (a.x() + b.x())
        nz += (a.x() - b.x()) * (a.y() + b.y())
    normal = QVector3D(nx, ny, nz)
    length = normal.length()
    if length < 1e-9:
        return None
    gu, cu, gv, cv = face_uv_axes(tex, normal / length)
    return [gu.x(), gu.y(), gu.z(), float(cu),
            gv.x(), gv.y(), gv.z(), float(cv)]


def _remap_uvws(mesh, m, faces=None) -> None:
    """Rewrite each face's world→UV affine map (``uvw``) so that evaluating
    it at the TRANSFORMED positions reproduces the prototype's UVs:
    g' = L⁻ᵀ·g, c' = c − g'·t. A face still on the implicit planar
    projection gets that projection materialised first (at its
    pre-transform pose), so it turns WITH the geometry instead of being
    re-projected onto the turned face. ``faces`` limits it to those faces
    of the mesh (loose geometry, where only part of the mesh moved)."""
    minv, ok = m.inverted()
    if not ok:
        return
    # The two matrices read once for the whole mesh, not twice per face:
    # each ``np_affine`` builds numpy arrays, and the 480 textured faces of
    # an undo on Marco's plaza spent ~14 ms there alone (20-11).
    affine = None
    for f in (mesh.faces if faces is None else faces):
        t = f.attrs.get("texture") if f.attrs else None
        uvw = t.get("uvw") if t else None
        if not uvw or len(uvw) != 8:
            uvw = _implicit_uvw(f, t, minv) if t else None
            if uvw is None:
                continue
        if affine is None:
            affine = (np_affine(minv)[0], np_affine(m)[1])
        f.attrs["texture"] = {**t, "uvw": _remapped_uvw(uvw, m, minv,
                                                         affine)}


def _remapped_uvw(uvw, m, minv, affine=None) -> list:
    """The 8-number ``uvw`` map re-fitted for geometry mapped through ``m``
    (``minv`` its inverse): g' = L⁻ᵀ·g, c' = c − g'·t for the U and the V
    rows. The matrices are read through ``data()`` (:func:`np_affine`),
    never as ``m(row, col)``: that call is gone from some PySide6 builds
    (Qt 6.10 raises "object is not callable", #1405). ``affine`` is
    ``(linear part of minv, translation of m)`` when the caller already
    read them for a whole mesh."""
    if affine is None:
        affine = (np_affine(minv)[0], np_affine(m)[1])
    lin, (tx, ty, tz) = affine
    new = list(uvw)
    for base in (0, 4):
        gx, gy, gz, c = uvw[base:base + 4]
        gpx = float(lin[0, 0] * gx + lin[1, 0] * gy + lin[2, 0] * gz)
        gpy = float(lin[0, 1] * gx + lin[1, 1] * gy + lin[2, 1] * gz)
        gpz = float(lin[0, 2] * gx + lin[1, 2] * gy + lin[2, 2] * gz)
        new[base:base + 4] = [gpx, gpy, gpz,
                              float(c - (gpx * tx + gpy * ty + gpz * tz))]
    return new


def world_mesh(group, placements=None) -> Mesh:
    """A world-space mesh for a group: the mesh itself for classic groups,
    a transformed DEEP copy (positions + texture UV maps) for component
    instances — the shared prototype is never touched. (``capture_state``
    keeps object identity, so it can NOT be used to copy: restoring it into
    a new mesh aliases the prototype's vertices and a later move would
    corrupt every sibling.)

    A group's nested placements (``children``) are folded in, each through
    its own transform composed with this one — the group's full geometry,
    which is what every consumer that used to read ``group.mesh`` directly
    needs once a component keeps its internal sharing.

    ``placements`` (``(group, world_matrix)`` pairs, as
    :func:`iter_placements` yields them) folds in only those: what
    :func:`visible_placements` returns, for a consumer that draws."""
    m = getattr(group, "xform", None)
    kids = getattr(group, "children", None)
    if not kids:
        return group.mesh if m is None else transformed_mesh(group.mesh, m)
    return _merged_placements(group, placements)


def _merged_placements(group, placements=None) -> Mesh:
    """Every placement of ``group`` welded into ONE mesh, in a single
    vectorized pass.

    Folding the children by copying each subtree and appending it face by
    face cost 20 s on the hedge against 4.5 s for the old single
    ``transformed_mesh`` — the per-entity walk this codebase already learned
    to avoid. Here each placement's corners are transformed as one array and
    the whole component welds once, the same recipe ``transformed_mesh`` and
    the ``.igz`` loader use."""
    import numpy as np
    from core.topology import _maximal_holes
    new = Mesh()
    edge_parts: list = []
    face_parts: list = []
    edge_flags: list = []
    ring_sizes: list = []
    ring_counts: list = []
    attrs_list: list = []
    for g, m in (iter_placements(group) if placements is None
                 else placements):
        src = g.mesh
        mirror = _is_mirror(m)
        epts: list = []
        fpts: list = []
        for e in src.edges:
            epts.append((e.a.x(), e.a.y(), e.a.z()))
            epts.append((e.b.x(), e.b.y(), e.b.z()))
            edge_flags.append((e.soft, e.curve, e.layer, e.hidden,
                               copy.deepcopy(e.material) if e.material else None))
        for f in src.faces:
            holes = f.holes or []
            if len(holes) > 1:
                holes = _maximal_holes([list(h) for h in holes])
            ring_counts.append(1 + len(holes))
            ring_sizes.append(len(f.vertices))
            fpts.extend((v.x(), v.y(), v.z())
                        for v in _ring(f.vertices, mirror))
            for h in holes:
                ring_sizes.append(len(h))
                fpts.extend((v.x(), v.y(), v.z()) for v in _ring(h, mirror))
            # The texture's world->UV map travels with the placement, so a
            # nested leaf keeps its wood grain instead of inheriting the
            # parent's frame.
            attrs_list.append(transformed_attrs(f.attrs, m)
                              if (f.attrs and m is not None)
                              else (dict(f.attrs) if f.attrs else None))
        if m is not None:
            rot, trans = np_affine(m)
            if epts:
                epts = np.asarray(epts, dtype=np.float64) @ rot.T + trans
            if fpts:
                fpts = np.asarray(fpts, dtype=np.float64) @ rot.T + trans
        else:
            epts = np.asarray(epts, dtype=np.float64) if epts else None
            fpts = np.asarray(fpts, dtype=np.float64) if fpts else None
        if epts is not None and len(epts):
            edge_parts.append(epts)
        if fpts is not None and len(fpts):
            face_parts.append(fpts)
    e_all = (np.concatenate(edge_parts) if edge_parts
             else np.empty((0, 3), dtype=np.float64))
    f_all = (np.concatenate(face_parts) if face_parts
             else np.empty((0, 3), dtype=np.float64))
    if not len(e_all) and not len(f_all):
        return new
    pts = np.concatenate([e_all, f_all])
    n_edge_pts = len(e_all)
    vobjs, inverse = new.bulk_weld(pts)
    emap = None
    if n_edge_pts:
        emap = new.add_edges_welded(
            vobjs, inverse[0:n_edge_pts:2], inverse[1:n_edge_pts:2],
            edge_flags)
    if ring_counts:
        new.add_faces_welded(vobjs, inverse[n_edge_pts:], ring_sizes,
                             ring_counts, attrs_list, edge_map=emap)
    new.resplit_curves()
    return new


def iter_placements(group, base=None):
    """Yield ``(group, world_matrix)`` for ``group`` and every nested
    placement below it, depth first, each matrix already composed from the
    root down.

    One call is all a consumer needs to walk a component that keeps its
    internal sharing: the geometry lives in ``g.mesh`` (prototype, local
    coordinates) and the matrix puts it in the world. Consumers that want a
    single merged mesh instead should use :func:`world_mesh`; consumers that
    draw or pick per prototype want this, because it does NOT copy anything.
    ``world_matrix`` is ``None`` only when the whole chain is untransformed,
    i.e. a classic group whose mesh already sits in world coordinates."""
    m = getattr(group, "xform", None)
    if base is not None:
        m = base if m is None else base * m
    yield group, m
    for child in getattr(group, "children", None) or ():
        yield from iter_placements(child, m)


def iter_painted_placements(group, base=None, paint=None):
    """:func:`iter_placements` with the paint each placement's default faces
    show: ``(group, world_matrix, paint)``. A placement with no paint of its
    own wears the nearest painted container above it, at any depth — the
    .skp rule the import already follows (#1101: a plain piece two levels
    down showed the top-level object's paint, or none). ``paint`` is what
    ``group`` itself sits in."""
    m = getattr(group, "xform", None)
    if base is not None:
        m = base if m is None else base * m
    paint = getattr(group, "material", None) or paint
    yield group, m, paint
    for child in getattr(group, "children", None) or ():
        yield from iter_painted_placements(child, m, paint)


def visible_placements(scene, group, with_layer=False):
    """:func:`iter_placements` without the nested placements the viewport
    does not draw, for a top-level ``group`` the caller already found
    visible.

    The same rule as ``Viewport._expand_placements``: Hide on a group takes
    its whole subtree along; a nested group with no tag of its own takes the
    nearest one above it; and a hidden or locked tag above puts every
    instance below it on that tag, whatever its children are tagged. A
    hidden group two levels down drew in a sheet while the viewport left it
    out, because :func:`world_mesh` folds in every child.

    ``with_layer`` also yields the layer each placement is drawn with —
    its own, else the nearest one above it — as a third item, so a caller
    that tags geometry per placement (a section cut's fill, a sheet's ink)
    need not walk the tree again."""
    from core.layers import DEFAULT_LAYER, layer_of

    def shown(layer):
        ly = scene.layer(layer) if layer else None
        return ly is None or ly.visible

    def blocking(layer):
        ly = scene.layer(layer) if layer else None
        return ly is not None and (not ly.visible or ly.locked)

    def wrap(placed, m, layer):
        return (placed, m, layer or DEFAULT_LAYER) if with_layer \
            else (placed, m)

    def walk(node, world, hidden, forced, inherited):
        for child in node.children:
            m = (child.xform if world is None
                 else (world * child.xform if child.xform is not None
                       else world))
            layer = forced or child.layer or inherited or node.layer
            off = hidden or bool(child.hidden)
            if not off and shown(layer):
                yield wrap(child, m, layer)
            if child.children:
                kid_forced = forced
                if kid_forced is None and blocking(layer):
                    kid_forced = layer
                yield from walk(child, m, off, kid_forced, layer)

    m = getattr(group, "xform", None)
    yield wrap(group, m, layer_of(group))
    if getattr(group, "children", None):
        forced = group.layer if blocking(group.layer) else None
        yield from walk(group, m, bool(group.hidden), forced, None)


def _copy_mesh(mesh) -> Mesh:
    from PySide6.QtGui import QMatrix4x4
    return transformed_mesh(mesh, QMatrix4x4())


def _append_mesh(dst, src) -> None:
    """Add every face and loose edge of ``src`` to ``dst`` (positions only —
    the meshes are independent, so nothing aliases)."""
    for f in src.faces:
        nf = dst.add_face([v.position for v in f.loop],
                          [[v.position for v in h] for h in f.hole_loops]
                          or None)
        nf.attrs = dict(f.attrs)
        nf.interior = f.interior
    for e in src.edges:
        if not e.faces:
            ne = dst.add_edge(e.a, e.b)
            ne.soft = e.soft
            ne.curve = e.curve
            ne.polygon = e.polygon
            ne.layer = e.layer
            ne.hidden = e.hidden
            ne.material = copy.deepcopy(e.material) if e.material else None


def np_affine(m):
    """``QMatrix4x4`` → ``(rot, trans)`` NumPy arrays: ``pts @ rot.T + trans``
    is ``m.map(p)`` for every row. ``data()`` is column-major."""
    import numpy as np
    d = m.data()
    rot = np.array([[d[0], d[4], d[8]],
                    [d[1], d[5], d[9]],
                    [d[2], d[6], d[10]]], dtype=np.float64)
    return rot, np.array([d[12], d[13], d[14]], dtype=np.float64)


def _is_mirror(m) -> bool:
    """Whether the matrix reflects: it turns every ring it maps inside out."""
    return m is not None and m.determinant() < 0.0


def _ring(points, mirror: bool):
    """A face's ring in the order that keeps its front the front once mapped
    through a matrix (see :func:`_is_mirror`)."""
    return points[::-1] if mirror else points


def transformed_mesh(src: Mesh, m, *, preserve_uids: bool = True) -> Mesh:
    """A DEEP copy of ``src`` with every position mapped through ``m``,
    carrying face attrs, soft/curve flags and re-fitted texture UV maps.

    A mirror keeps each face's front the front, as a mirrored placement draws
    it (``Viewport._instance_chunk``): opening one for editing showed every
    face the other way round.

    Big meshes go through one vectorized ``bulk_weld`` pass (same recipe as
    the ``.igz`` loader): the per-entity ``add_face``/``add_edge`` walk froze
    the UI for ~16 s copying a 17k-face plant group (piscina report) — and
    ran TWICE, once at copy and once per paste stamp. Small meshes keep the
    plain walk (the bulk pass's fixed cost loses there)."""
    if len(src.edges) * 2 + len(src.faces) * 4 < 1024:
        return _transformed_mesh_walk(src, m, preserve_uids=preserve_uids)
    import numpy as np
    from core.topology import _maximal_holes
    new = Mesh()
    mirror = _is_mirror(m)
    flat: list = []
    for e in src.edges:
        flat.append((e.a.x(), e.a.y(), e.a.z()))
        flat.append((e.b.x(), e.b.y(), e.b.z()))
    n_edge_pts = len(flat)
    ring_sizes: list = []
    ring_counts: list = []
    attrs_list: list = []
    for f in src.faces:
        holes = f.holes or []
        if len(holes) > 1:
            holes = _maximal_holes([list(h) for h in holes])
        ring_counts.append(1 + len(holes))
        ring_sizes.append(len(f.vertices))
        flat.extend((v.x(), v.y(), v.z()) for v in _ring(f.vertices, mirror))
        for h in holes:
            ring_sizes.append(len(h))
            flat.extend((v.x(), v.y(), v.z()) for v in _ring(h, mirror))
        attrs_list.append(dict(f.attrs) if f.attrs else None)
    if not flat:
        return new
    rot, trans = np_affine(m)
    pts = np.array(flat, dtype=np.float64) @ rot.T + trans
    vobjs, inverse = new.bulk_weld(pts)
    emap = None
    if src.edges:
        flags = [(e.soft, e.curve, e.layer, e.hidden,
                  copy.deepcopy(e.material) if e.material else None) for e in src.edges]
        emap = new.add_edges_welded(
            vobjs, inverse[0:n_edge_pts:2], inverse[1:n_edge_pts:2], flags)
    if ring_counts:
        new.add_faces_welded(vobjs, inverse[n_edge_pts:], ring_sizes,
                             ring_counts, attrs_list, edge_map=emap)
    if preserve_uids:
        for face, source in zip(new.faces, src.faces):
            face.uid = source.uid
    new.resplit_curves()
    _remap_uvws(new, m)
    return new


def _transformed_mesh_walk(src: Mesh, m, *, preserve_uids=True) -> Mesh:
    """Sequential per-entity copy — exact semantics for small meshes."""
    from PySide6.QtGui import QVector3D
    new = Mesh()
    mirror = _is_mirror(m)

    def W(p) -> QVector3D:
        return m.map(p)

    for f in src.faces:
        try:
            nf = new.add_face([W(v) for v in _ring(f.vertices, mirror)],
                              [[W(v) for v in _ring(h, mirror)]
                               for h in f.holes] or None)
        except Exception:  # noqa: BLE001 — degenerate under the transform
            continue
        if preserve_uids:
            nf.uid = f.uid
        if f.attrs:
            nf.attrs.update(dict(f.attrs))
    for e in src.edges:
        v0, v1 = new.vertex_at(W(e.a)), new.vertex_at(W(e.b))
        ne = (new.find_edge(v0, v1)
              if v0 is not None and v1 is not None else None)
        if ne is None:
            try:
                ne = new.add_edge(W(e.a), W(e.b))
            except Exception:  # noqa: BLE001
                continue
        ne.soft = e.soft
        ne.hidden = e.hidden
        ne.curve = e.curve
        ne.polygon = e.polygon
        ne.layer = e.layer
        if e.material:
            ne.material = copy.deepcopy(e.material)
    new.resplit_curves()
    _remap_uvws(new, m)
    return new


def transformed_attrs(attrs, m) -> dict:
    """A copy of face ``attrs`` with the texture's world→UV affine map
    (``uvw``) re-fitted for geometry mapped through ``m`` — the single-face
    analogue of :func:`_remap_uvws` (g' = L⁻ᵀ·g, c' = c − g'·t). Used when a
    transform duplicates loose faces (rotate-a-copy)."""
    out = dict(attrs) if attrs else {}
    t = out.get("texture")
    uvw = t.get("uvw") if t else None
    if not uvw or len(uvw) != 8:
        return out
    minv, ok = m.inverted()
    if not ok:
        return out
    out["texture"] = {**t, "uvw": _remapped_uvw(uvw, m, minv)}
    return out


def translated_attrs(attrs, delta) -> dict:
    """A copy of face ``attrs`` re-anchored for geometry moved by ``delta``:
    the texture's world→UV affine map (``uvw``) is position-anchored, so its
    constant term must follow the translation (the gradient is unchanged) or
    the texture stays behind while the face moves."""
    out = dict(attrs) if attrs else {}
    t = out.get("texture")
    uvw = t.get("uvw") if t else None
    if uvw and len(uvw) == 8:
        new = list(uvw)
        for base in (0, 4):
            gx, gy, gz, c = uvw[base:base + 4]
            new[base + 3] = c - (gx * delta.x() + gy * delta.y()
                                 + gz * delta.z())
        out["texture"] = {**t, "uvw": new}
    return out


def copy_group(group, delta=None, _in_definition=False):
    """A pastable duplicate of ``group``, optionally translated by ``delta``.

    A component instance stays an instance: the duplicate SHARES the prototype
    mesh and only gets its own transform (copying an instance adds a
    sibling, O(1)). A classic group gets a deep mesh copy.

    Everything inside a COMPONENT belongs to its definition, so the groups
    nested in it are shared too, at every depth (issue #97: editing a group
    inside one copy left the other copies as they were). A classic child
    becomes an identity placement first — same place in the world — so the
    original and the copy hold the same mesh and an edit inside either
    shares back to both."""
    from PySide6.QtGui import QMatrix4x4, QVector3D
    share = _in_definition or (group.xform is not None
                               and bool(getattr(group, "component", True)))
    if share:
        for child in group.children or ():
            if child.xform is None:
                child.xform = QMatrix4x4()
                child.component = False     # it was a group, it stays one
    t = QMatrix4x4()
    if delta is not None:
        t.translate(QVector3D(delta))
    if group.xform is not None:
        g = Group(group.mesh, name=group.name)
        g.xform = t * group.xform
        # The local axes live in the mesh's space, which the copy shares:
        # they come along as they are. Dropping them turned a pasted
        # rotated group's axes back to the world's (issue #78, @pacaeiro:
        # Copy makes a classic group an instance, and Paste copies that).
        if getattr(group, "axes", None) is not None:
            g.axes = QMatrix4x4(group.axes)
    else:
        g = Group(transformed_mesh(group.mesh, t, preserve_uids=False), name=group.name)
        if getattr(group, "axes", None) is not None:
            g.axes = t * group.axes
    g.layer = group.layer
    ifc = group.ifc
    if ifc and not isinstance(ifc, dict):     # a script's bare class (#1527)
        from formats.igz import _ifc_json
        ifc = _ifc_json(ifc, group.name)
    g.ifc = dict(ifc) if ifc else None
    g.billboard = group.billboard
    g.text3d = dict(group.text3d) if group.text3d else None
    g.ext = copy.deepcopy(group.ext) if getattr(group, "ext", None) else None
    g.hidden = group.hidden
    g.locked = getattr(group, "locked", False)
    g.casts_shadows = group.casts_shadows
    g.receives_shadows = group.receives_shadows
    g.source = getattr(group, "source", None)
    g.definition = getattr(group, "definition", None)
    g.material = dict(group.material) if getattr(group, "material", None) else None
    g.component = getattr(group, "component", True)
    g.exploded = dict(group.exploded) if group.exploded else None
    g.explode_offset = group.explode_offset
    # A component definition may share its photos; a copied ordinary group
    # gets independent entities, just as it gets an independent mesh.
    images = getattr(group, "images", None) or ()
    g.images = (list(images) if share else [im.copy() for im in images])
    # Nested placements ride along untranslated: ``delta`` already moved the
    # parent, and a child's transform is relative to it.
    g.children = [copy_group(c, _in_definition=share)
                  for c in (group.children or ())]
    if getattr(group, "array", None):
        # A copied live array names its own children, not the original's.
        from core.array import remap_uids
        g.array = remap_uids(group.array, group.children, g.children)
    return g


def _independent_copy(group):
    """``copy_group`` without the sharing: every mesh in the subtree is a
    copy of its own, so editing it never reaches the original's copies.
    The copy keeps the uid — it REPLACES the original in its parent."""
    from PySide6.QtGui import QMatrix4x4
    g = copy_group(group)
    if group.xform is not None:
        g.mesh = transformed_mesh(group.mesh, QMatrix4x4(), preserve_uids=False)
    g.uid = group.uid
    g.images = [im.copy() for im in (getattr(group, "images", None) or ())]
    g.children = [_independent_copy(c) for c in (group.children or ())]
    if getattr(group, "array", None):
        g.array = copy.deepcopy(group.array)    # same uids, same names
    return g


def _hull_2d(pts):
    """Convex hull of 2D points (monotone chain), counter-clockwise.

    Points strictly inside the quadrilateral of the four axis extremes cannot
    be hull vertices, so they are dropped first (Akl-Toussaint). That test is
    one vectorised pass and typically discards almost everything: the 189k
    vertices of the hedge in piscina.igz come down to a few hundred before the
    Python scan, which is the difference between half a second and a blink."""
    import numpy as np
    pts = np.asarray(pts, dtype=np.float64)

    def outside(points, poly):
        """Mask of points NOT strictly inside the convex polygon ``poly``
        (counter-clockwise) — the only ones that can still be hull
        vertices."""
        inside = np.ones(len(points), dtype=bool)
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            side = ((b[0] - a[0]) * (points[:, 1] - a[1])
                    - (b[1] - a[1]) * (points[:, 0] - a[0]))
            inside &= side > 1e-12          # strictly left of every edge
        return ~inside

    if len(pts) > 64:
        # Stage 1, four axis extremes: one cheap pass over everything.
        quad = pts[[int(np.argmin(pts[:, 0])), int(np.argmin(pts[:, 1])),
                    int(np.argmax(pts[:, 0])), int(np.argmax(pts[:, 1]))]]
        keep = outside(pts, quad)
        if keep.any():
            pts = pts[keep]
    if len(pts) > 64:
        # Stage 2, sixteen directions on what survived: the four axis
        # extremes of a rectangular site are its corners, and everything
        # along its slightly bowed edges survived stage 1 — 100k points
        # reached the Python scan on the Plaza Yanque, 350 ms per box
        # (2026-09-14). The extremes along 16 directions are hull vertices
        # themselves and, in angular order, a convex polygon; what lies
        # strictly inside it cannot be a hull vertex either.
        ang = np.arange(16) * (2.0 * np.pi / 16)
        dirs = np.stack([np.cos(ang), np.sin(ang)], axis=1)
        ext = np.unique(np.argmax(pts @ dirs.T, axis=0))
        poly = pts[ext]
        c = poly.mean(axis=0)
        poly = poly[np.argsort(np.arctan2(poly[:, 1] - c[1], poly[:, 0] - c[0]))]
        if len(poly) >= 3:
            keep = outside(pts, poly)
            if keep.any():
                pts = pts[keep]
    if len(pts) > 1:
        # Coincident survivors (a mesh repeats positions across faces and
        # placements) only cost scan time — deduped HERE, on the few that
        # are left: a sort of the whole million cost 75 ms.
        pts = np.unique(pts, axis=0)
    p = pts[np.lexsort((pts[:, 1], pts[:, 0]))]
    if len(p) < 3:
        return p

    def half(seq):
        out: list = []
        for q in seq:
            while len(out) >= 2:
                a, b = out[-2], out[-1]
                if (b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0]) > 0:
                    break
                out.pop()
            out.append(q)
        return out

    lower, upper = half(p), half(p[::-1])
    return np.array(lower[:-1] + upper[:-1])


def frame_from_points(positions) -> tuple:
    """An orthonormal frame for a group, derived from its vertices: the yaw
    about Z whose footprint is tightest, with Z kept upright.

    The usual convention gives every group its own axes and draws the
    selection box in them, so the box hugs the object. Nothing stores those axes here yet (an
    imported group is baked to world coordinates, a classic group never had
    a frame), so they are derived — and derived *exactly*: the minimum-area
    rectangle around a point set always has a side flush with an edge of its
    convex hull, so trying each hull edge finds the true optimum rather than
    guessing at it. The barbecue in piscina.igz sits at 23.5 degrees and needs
    half the footprint the world axes give it.

    Keeping Z upright is the domain's assumption, not a shortcut: buildings,
    walls and furniture stand up, and a box tilted off vertical would read as
    an error even where it wrapped tighter. An earlier attempt derived the
    frame from face geometry instead and picked triangulation DIAGONALS for
    the long axis, which is how a rectangle ends up with a skew frame."""
    import numpy as np
    from PySide6.QtGui import QVector3D
    world = (QVector3D(1.0, 0.0, 0.0), QVector3D(0.0, 1.0, 0.0),
             QVector3D(0.0, 0.0, 1.0))
    if positions is None or len(positions) < 3:
        return world
    hull = _hull_2d(np.asarray(positions, dtype=np.float64)[:, :2])
    if len(hull) < 3:
        return world
    best = None
    for i in range(len(hull)):
        d = hull[(i + 1) % len(hull)] - hull[i]
        length = float(np.hypot(d[0], d[1]))
        if length < 1e-12:
            continue
        u = d / length
        v = np.array([-u[1], u[0]])
        a, b = hull @ u, hull @ v
        area = float((a.max() - a.min()) * (b.max() - b.min()))
        if best is None or area < best[0]:
            best = (area, u)
    if best is None:
        return world
    u = best[1]
    return (QVector3D(float(u[0]), float(u[1]), 0.0),
            QVector3D(float(-u[1]), float(u[0]), 0.0),
            QVector3D(0.0, 0.0, 1.0))


def _local_points(mesh):
    """The vertex positions of ``mesh`` as an ``(N, 3)`` float64 array, or
    None when it has none. A mesh still deferred (a lazy mesh of a big
    document) is NOT built for it: its points are the welded positions the
    build would make, in the same order. A box drawn over the 590 groups of
    a 5-million-face model built every one of them, past 12 GB."""
    import numpy as np
    from core import lazy_mesh
    from core.mesh import DeferredMesh
    if type(mesh) is DeferredMesh:
        d = mesh.__dict__
        hit = d.get("_deferred_plan")
        if hit is not None:
            pos = hit.pos
        else:
            s = d["_deferred_source"]
            pos = lazy_mesh.weld(np.asarray(s["pos"], dtype=np.float64),
                                 s.get("sequential", False))[0]
        return np.array(pos, dtype=np.float64) if len(pos) else None
    verts = mesh.vertices
    if not verts:
        return None
    # Kept on the mesh while it stands — its mutation serial, its counts
    # and a few sampled vertices, as Scene.bounds trusts them: Zoom
    # Selection on a 43 000-face truck read its 55 000 vertices one by one
    # on every call (~150 ms, 28-11).
    sig = (getattr(mesh, "_mut_serial", None), len(verts),
           len(mesh.edges), len(mesh.faces))
    memo = getattr(mesh, "_points_memo", None)
    if memo is not None and sig[0] is not None and memo[0] == sig:
        from core.scene import _samples_agree
        if _samples_agree(verts, memo[1]):
            return memo[1]
    arr = np.array([[v.position.x(), v.position.y(), v.position.z()]
                    for v in verts], dtype=np.float64)
    arr.flags.writeable = False             # shared: nobody edits it in place
    try:
        mesh._points_memo = (sig, arr)
    except AttributeError:
        pass
    return arr


def placement_points(group, cache=None):
    """Every vertex position of ``group`` and its nested placements, in WORLD
    space, as an ``(N, 3)`` float64 array. ``cache`` (``{id(mesh): array}``)
    lets a caller keep each prototype's local array across calls — filled
    here, validated by the caller (the viewport keys it on the chunk's
    revision): rebuilding the plaza's arrays cost 73 ms per box.

    A bounding box only ever needed the POINTS, but the only way to get them
    used to be ``world_mesh`` — which welds a merged copy of the whole
    component to answer a question about eight corners. On the hedge that was
    23 s per selection once its geometry moved into nested placements (5 s
    before, already the wrong shape of work). Here each prototype's array is
    built ONCE and every placement is one matrix multiply over it."""
    import numpy as np
    out: list = []
    if cache is None:
        cache = {}
    for g, m in iter_placements(group):
        arr = cache.get(id(g.mesh))
        if arr is None:
            arr = _local_points(g.mesh)
            if arr is not None:
                cache[id(g.mesh)] = arr
        if arr is not None:
            if m is not None:
                d = m.data()                      # column-major
                rot = np.array([[d[0], d[4], d[8]],
                                [d[1], d[5], d[9]],
                                [d[2], d[6], d[10]]])
                arr = arr @ rot.T + np.array([d[12], d[13], d[14]])
            out.append(arr)
        # A photo-only container has no topology vertices, but its four
        # corners still define the selection box and Zoom Selection bounds.
        images = getattr(g, "images", None) or ()
        if images:
            ip = np.array(
                [[p.x(), p.y(), p.z()]
                 for image in images for p in image.corners()],
                dtype=np.float64)
            if m is not None:
                d = m.data()
                rot = np.array([[d[0], d[4], d[8]],
                                [d[1], d[5], d[9]],
                                [d[2], d[6], d[10]]])
                ip = ip @ rot.T + np.array([d[12], d[13], d[14]])
            out.append(ip)
    return np.concatenate(out) if out else np.empty((0, 3))


def oriented_bounds(mesh, frame=None, points=None) -> tuple:
    """``(frame, lo, hi)`` — the mesh's extent along ``frame``'s axes (derived
    with :func:`local_frame` when not given). ``lo``/``hi`` are the min/max
    coordinates in that frame, so the box corners are
    ``sum(axis * c for axis, c in zip(frame, corner))``.

    ``points`` short-circuits the mesh: an ``(N, 3)`` world-space array from
    :func:`placement_points`, so a component with nested placements is not
    merged into one mesh just to be measured."""
    import numpy as np
    from PySide6.QtGui import QVector3D
    if frame is None:
        frame = (QVector3D(1.0, 0.0, 0.0), QVector3D(0.0, 1.0, 0.0),
                 QVector3D(0.0, 0.0, 1.0))
    if points is not None:
        if len(points) == 0:
            return frame, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        pos = points
    else:
        verts = mesh.vertices
        if not verts:
            return frame, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        pos = np.array([[v.position.x(), v.position.y(), v.position.z()]
                        for v in verts], dtype=np.float64)
    axes = np.array([[a.x(), a.y(), a.z()] for a in frame], dtype=np.float64)
    proj = pos @ axes.T
    return frame, tuple(proj.min(axis=0)), tuple(proj.max(axis=0))


def oriented_box_corners(frame, lo, hi) -> list:
    """The eight corners of an oriented box, in world coordinates."""
    from PySide6.QtGui import QVector3D
    u, v, w = frame
    out = []
    for i in range(8):
        out.append(u * (hi[0] if i & 1 else lo[0])
                   + v * (hi[1] if i & 2 else lo[1])
                   + w * (hi[2] if i & 4 else lo[2]))
    return [QVector3D(p) for p in out]


def effective_material(group):
    """The paint a placement's default faces show: its own, else the
    top-level object's it belongs to (a nested piece of a painted
    component). ``None`` for an unpainted one."""
    if group is None:
        return None
    own = getattr(group, "material", None)
    if own:
        return own
    owner = getattr(group, "owner", None)
    if owner is not None and owner is not group:
        return getattr(owner, "material", None) or None
    return None


def definition_name(group) -> str:
    """The name of ``group``'s definition — what the copies of a component
    share (issue #199) — falling back to the copy's own name when none was
    ever given apart."""
    return getattr(group, "definition", None) or group.name or ""


def has_own_name(group) -> bool:
    """Whether this copy was named on its own («Puerta izquierda»), not
    merely wearing its definition's name («Puerta»)."""
    d = getattr(group, "definition", None)
    return bool(d) and bool(group.name) and group.name != d


def edit_label(group) -> str:
    """The (untranslated) right-click entry that opens ``group`` for
    editing: a component says so, a classic group keeps its name (#1412)."""
    return "Edit Component" if group.is_component() else "Edit Group"


def explode_label(groups) -> str:
    """The (untranslated) right-click entry that explodes ``groups``:
    "Explode Component" only when every one of them is a component —
    with a classic group among them it stays "Explode Group" (#1412)."""
    groups = list(groups)
    if groups and all(g.is_component() for g in groups):
        return "Explode Component"
    return "Explode Group"
