# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Scene container, backed by a shared-vertex :class:`~core.mesh.Mesh`.

``edges`` and ``faces`` are read-only views onto the mesh (lists of
``mesh.Edge`` / ``mesh.Face``), so render, bounds and ``.igz`` save consume them
unchanged. Every mutation goes through mesh methods (via the ``Command`` layer),
which keep shared-vertex connectivity and incidence in sync — no more
position-matching to rediscover topology.

``version`` bumps on every mutation so the viewport can cheaply decide whether
to rebuild its dynamic VBOs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable
from uuid import uuid4

from PySide6.QtGui import QVector3D

from core import layers as _layers
from core.mesh import Edge, Face, Mesh
from core.ifc_identity import new_identity


def _make_style():
    from core.style import Style
    return Style()


def _make_shadows():
    from core.sun import ShadowSettings
    return ShadowSettings()


def _make_animation():
    from core.scene_animation import SceneAnimation
    return SceneAnimation()


def _inside(local, d, lo, hi) -> bool:
    """Whether a placement with matrix ``d`` (column-major) of a mesh whose
    box is ``local`` (centre, half size) stays inside ``lo``–``hi`` whatever
    its points: most of a big model's copies do, and reading a copy's points
    is the cost of walking it (~1 s over 21 406 placements, #158). Strictly
    inside, by more than the rounding of that reading: it cannot change a
    minimum or a maximum. A NaN anywhere says no."""
    cx, cy, cz, hx, hy, hz = local
    for k in range(3):
        c = d[k] * cx + d[k + 4] * cy + d[k + 8] * cz + d[k + 12]
        r = abs(d[k]) * hx + abs(d[k + 4]) * hy + abs(d[k + 8]) * hz
        slack = 1e-9 * (abs(c) + r)
        if not (c - r - slack > lo[k] and c + r + slack < hi[k]):
            return False
    return True


#: The annotations a section box leaves out when they stand outside it
#: (``Scene.outside_section_box``), by class name: asked for every face and
#: edge, the test must cost nothing for them.
_ANNOTATION_KINDS = frozenset({"Dimension", "TextLabel", "Guide", "GeoPoint"})


def _samples_agree(vertices, arr) -> bool:
    """A few vertices still where the array has them — a guard, as the
    render chunks keep one, against a position written by hand past the
    mutation serial."""
    n = len(vertices)
    if n == 0:
        return True
    for i in {0, n // 3, (2 * n) // 3, n - 1}:
        p = vertices[i].position
        a = arr[i]
        if p.x() != a[0] or p.y() != a[1] or p.z() != a[2]:
            return False
    return True


def _vertex_array(mesh, arrays: dict, kept: dict):
    """The (n, 3) positions of a built mesh, from ``arrays`` while the mesh
    has not changed since (its mutation serial and its counts), else read
    again. What is used goes into ``kept``, so meshes gone from the drawing
    drop out."""
    import numpy as np
    key = id(mesh)
    sig = (getattr(mesh, "_mut_serial", None), len(mesh.vertices),
           len(mesh.edges), len(mesh.faces))
    hit = arrays.get(key)
    if (hit is not None and hit[0] is mesh and sig[0] is not None
            and hit[1] == sig and _samples_agree(mesh.vertices, hit[2])):
        kept[key] = hit
        return hit[2]
    arr = np.array([[v.position.x(), v.position.y(), v.position.z()]
                    for v in mesh.vertices])
    kept[key] = (mesh, sig, arr)
    return arr


@dataclass
class Scene:
    #: Runtime document lifetime, never persisted or restored by undo.
    #: New/Open invalidate outstanding AI targets even for an empty model.
    document_id: str = field(default_factory=lambda: uuid4().hex, init=False,
                             repr=False, compare=False)
    mesh: Mesh = field(default_factory=Mesh)
    # Document namespace for stable IFC GlobalIds; saved with the model.
    ifc_namespace: str = field(default_factory=new_identity, kw_only=True)
    ifc_project: dict = field(default_factory=dict, kw_only=True)
    selection: set = field(default_factory=set)
    #: The entity the user put in the selection LAST (a plain click, the
    #: last of a box, the newest of Ctrl-click). The gamepad navigation
    #: turns about it; it is view state, never saved or part of undo.
    last_selected: object | None = field(default=None, repr=False,
                                         compare=False)
    version: int = 0
    #: How many of ``version``'s bumps changed only what is SHOWN -- the
    #: selection -- and not the document. The GL caches key on ``version``
    #: and need every bump; "unsaved changes" must not: a click on empty
    #: space after Ctrl+S asked to save again (issue #159).
    view_version: int = 0
    #: How many of ``version``'s bumps moved only the section planes —
    #: placed, moved, turned, switched. They ARE document edits (the planes
    #: are saved), but no face, edge or object changed: the caches of what
    #: the model is (``geometry_version``) stay. Every drag of a section's
    #: arrow rebuilt the pick index of the whole model, ~2 s a move on a
    #: furnished house.
    section_version: int = 0
    #: How many of ``version``'s bumps only placed point clouds — moved,
    #: turned or scaled one (#1920). Document edits like the section
    #: planes' (the placement is saved), and like them they change no
    #: face, edge or object: ``geometry_version`` leaves them out, or each
    #: nudge of a scan rebuilt the pick index of the model under it.
    cloud_version: int = 0
    #: How many of ``version``'s bumps showed or hid objects for a moment
    #: and put them back -- a sheet frame or a scene's picture applying the
    #: scene's hidden objects. Not a document edit, but what the model draws
    #: changed: ``geometry_version`` counts them, ``content_version`` not. A
    #: plain view bump left the caches of what the model is on the previous
    #: scene's objects (a lamp-post sheet drew the flag, 20-11).
    shown_version: int = 0
    # Encapsulated chunks (own meshes), isolated from the main mesh's welding.
    groups: list = field(default_factory=list)
    # Annotation entities (static dimensions) — not geometry, drawn as overlays.
    dimensions: list = field(default_factory=list)
    # Leader-text annotations (the Text tool) — same overlay treatment.
    text_labels: list = field(default_factory=list)
    # Georef traced paths (roads / boundaries / alignments) — first-class georef
    # entities, kept out of the topology mesh entirely (Track G).
    geo_paths: list = field(default_factory=list)
    # Imported survey points (GPS / total station, UTM CSV) — reference markers
    # the trace snaps to; never part of the mesh (Track G, municipal flow).
    geo_points: list = field(default_factory=list)
    # Construction guides (Tape Measure): infinite dashed lines / points used to
    # align real drawing. Scaffolding, never part of the mesh.
    guides: list = field(default_factory=list)
    # Imported reference images (core.image_plane.ImagePlane) — a scanned plan
    # or photo you trace over. Display-only like the terrain and for the same
    # reason (invariant #4): reference to draw on top of, never topology.
    image_planes: list = field(default_factory=list)
    # Layers / tags: labels with visibility + lock. The default
    # layer always exists; entities reference layers by name.
    layers: list = field(default_factory=lambda: [
        __import__("core.layers", fromlist=["Layer"]).Layer(
            __import__("core.layers", fromlist=["DEFAULT_LAYER"]).DEFAULT_LAYER)
    ])
    # The layer new objects go to (core.layers.active_layer); None = the
    # default layer.
    active_layer: str | None = None
    # Folder names of the Layers panel, in order — empty folders included
    # (a layer names its own folder in ``Layer.folder``).
    layer_folders: list = field(default_factory=list)
    # Folder → the folder it sits in (absent: at the top).
    folder_parents: dict = field(default_factory=dict)
    # Hatch patterns brought in from pattern files (core.hatches.parse_pat),
    # name → {"label", "families"}: a layer's ``hatch`` names one as
    # ``pat:<name>``, and the document carries it along.
    hatch_patterns: dict = field(default_factory=dict)
    # Line types the user made or brought in from line type files
    # (core.layers.parse_lin), name → {"label", "pattern"} in paper mm: a
    # layer's ``linetype`` names one as ``lin:<name>``.
    line_types: dict = field(default_factory=dict)
    # The colours given to the built-in line types in this document
    # (core.layers.LINETYPES key → (r, g, b)): a dashed line drawn red,
    # whatever its layer. An own line type keeps its colour in its entry.
    linetype_colors: dict = field(default_factory=dict)
    # The document's masonry pieces, kind → (length, width, height, joint)
    # in mm («brick», «hollow», «block»; core.hatches.piece_kind): what every
    # layer's masonry hatch is drawn with unless the layer sets its own
    # (core.layers.layer_brick). A kind not here: its usual piece.
    bricks: dict = field(default_factory=dict)
    # Named materials (core.materials.Material), name → Material. The
    # registry gives identity to paint recipes; faces keep their baked
    # attrs (color/texture) as the render truth and optionally carry
    # attrs["mat"] = name. See core/materials.py.
    materials: dict = field(default_factory=dict)
    # Saved views ("Scenes"): named camera + layer-visibility
    # snapshots (core.saved_views.SavedView). Presentation state, no geometry.
    saved_views: list = field(default_factory=list)
    # Folder names of the Scenes tab, in order — empty folders included (a
    # scene names its own folder in ``SavedView.folder``), and folder → the
    # folder it sits in (absent: at the top). See core.scene_folders.
    scene_folders: list = field(default_factory=list)
    scene_folder_parents: dict = field(default_factory=dict)
    # Sheet compositions (core.composition.Composicion) — the print layouts.
    compositions: list = field(default_factory=list)
    # The folders the sheet explorer orders them in
    # (core.sheet_folders.SheetFolder); each sheet names its own.
    sheet_folders: list = field(default_factory=list)
    # Which branches of the side trees are folded (or, for the Browser,
    # opened), by tree — view state saved with the document
    # (core.tree_folds, #1694).
    tree_folds: dict = field(default_factory=dict)
    # Named, ordered selections of the sheets to print or export on their
    # own (core.sheet_sets.SheetSet, #1519).
    sheet_sets: list = field(default_factory=list)
    # Scales (1:N) typed by the user in the composer beyond the common
    # presets — kept with the document so every frame of the file offers
    # them again (Marco, 2026-09-02).
    custom_scales: list = field(default_factory=list)
    #: Component definitions the document keeps with no copy placed —
    #: each a placement-free template :class:`~core.group.Group` (identity
    #: ``xform``) that shares its prototype with any copies still in the
    #: model. They never draw, pick or export; they wait in the «In model»
    #: list to be placed again or to replace other copies. See
    #: :mod:`core.kept_components`.
    kept_components: list = field(default_factory=list)
    # Display style for dimension annotations (edited from the Tray).
    #: ``norma`` is the drafting standard the dimensions obey — ISO (and so
    #: the Spanish UNE) or the German/Japanese one. It belongs to the
    #: DOCUMENT and not to the machine: a setting kept in QSettings would
    #: redraw a colleague's dimensions the moment he opened the file
    #: (Marco, 2026-09-17). Absent from an older .igz = ISO, which is what
    #: those files were drawn with.
    #: ``base_step_mm`` is how far apart the rows of a baseline run sit on
    #: PAPER — AutoCAD's DIMDLI, and Marco asked for it as a number he
    #: sets rather than one derived from the text height (2026-09-19).
    #: ``ends`` is what closes the dimension line — ``arrow`` (Rafael's
    #: sheet, the default), ``tick`` (oblique, what every document drew
    #: before the choice existed: a file without the key opens with it)
    #: or ``none``. Asked for by a user of DriveMeca's video («los
    #: extremos no tiene para cambiarla», 2026-09-20).
    #: The camera the document was last saved with — target, distance, yaw,
    #: pitch, fov, perspective — so opening it shows what its author saw
    #: (.skp files keep the camera too). ``None`` = never saved.
    #: @pacaeiro, issue #60: «If I do a New drawing, or open a drawing, the
    #: Camera stays in the position where it was before».
    camera_home: dict | None = None
    #: How many views it opens in and where the lines between them are
    #: (views/multi_view.py); None: one view. Travels in the .igz like the
    #: camera, and like the camera changing it is not an edit.
    views_home: dict | None = None
    #: The model's units (issue #33): the unit a bare number is typed in and
    #: every length is shown in, plus the decimals. Travels in the .igz;
    #: read through ``core.units`` (``fmt_len`` & co.).
    units: dict = field(default_factory=lambda: {"length": "m", "precision": 2})
    #: Extensions' own document data, one JSON-safe value per extension key
    #: (``views.extension_api.ExtensionApp.document_data``). Travels in the
    #: .igz; the core never reads it. Changed through
    #: ``core.history.SetPluginDataCommand`` so each edit is undoable.
    plugin_data: dict = field(default_factory=dict)
    #: The model's variables, ``{name: text}`` as typed (``3.20m``, ``4``,
    #: ``=ancho-2*muro``): what a calculation after «=» reads by name
    #: (``core.units.model_variables``). Travels in the .igz; changed
    #: through ``core.history.SetVariablesCommand``.
    variables: dict = field(default_factory=dict)
    #: The layout the document was opened from, when it was the plain-JSON
    #: one (``"json"``, formats.igz): an Automatic save keeps it, so a
    #: document kept in Git stays diffable. None for everything else.
    saved_layout: str | None = None
    dimension_style: dict = field(default_factory=lambda: {
        "decimals": 2, "units": "m", "font_size": 9, "color": [45, 55, 75],
        "norma": "iso", "base_step_mm": 8.0, "ends": "arrow",
        "show_unit": True})
    # Back-face tint override (RGB 0..1), e.g. adopted from an imported
    # .skp's style so unpainted faces read like they did for the author.
    # ``None`` = the viewport's default blue-grey.
    back_face_color: tuple | None = None
    # Active display style (Styles): face mode, edges, background.
    # The viewport reads it every frame; scenes snapshot it (core/style.py).
    display_style: object = field(default_factory=lambda: _make_style())
    # Sun shadows (core/sun.py): whether they draw, and the local date/time
    # the sun stands at. Document data — the shadow study is a deliverable.
    shadows: object = field(default_factory=lambda: _make_shadows())
    # Scene transitions (core/scene_animation.py): whether showing a scene
    # glides there, and how long the glide and a run's pause on each take.
    animation: object = field(default_factory=lambda: _make_animation())
    # Section planes (core/section.py). At most ONE is
    # ``active`` (the cut) in the model context; the two flags mirror
    # View ▸ Section Planes / Section Cuts toggles.
    section_planes: list = field(default_factory=list)
    show_section_planes: bool = True
    # Section boxes (core.section.SectionBox), named. At most ONE is
    # ``active``: it cuts with its six faces beside the active plane.
    section_boxes: list = field(default_factory=list)
    # View ▸ Hidden Objects / Hidden Geometry: hidden objects
    # (groups, components) and hidden geometry (faces, edges) are drawn
    # as a see-through grid and become selectable — the way back to
    # Unhide ▸ Selected. Never drawn normally: ``entity_visible`` stays
    # False for hidden things; the ghost pass draws them.
    show_hidden_objects: bool = False
    show_hidden_geometry: bool = False
    # Camera ▸ Axes: the world's red/green/blue drawing axes. Only the
    # drawing hides — axis inference and the arrow-key locks still work,
    # and an open group keeps showing its own axes.
    show_axes: bool = True
    #: View ▸ Grid (#780): the drawing grid on the ground and Snap to Grid,
    #: as ``core.grid`` reads them; None = never set (hidden, snap off).
    #: Travels in the .igz.
    grid: dict | None = None
    # Tools ▸ North without a location: where true north lies, degrees
    # clockwise from the green (Y) axis — the sun turns with it. Once the
    # model has a location the datum's own north angle is the one that
    # counts (core.sun.scene_north_deg).
    north_deg: float = 0.0
    # Camera ▸ Component Edit ▸ Hide Similar Components: while a
    # component instance is open, its sibling instances (the other copies of
    # the same definition) leave the frame instead of fading with the rest.
    # A view preference, not document content: only read while editing.
    hide_similar_components: bool = False
    show_section_cuts: bool = True
    # Georeferencing anchor (Track G). ``None`` until the user sets a datum;
    # once set, geodetic ↔ local-metre conversion goes through it. Terrain and
    # tiles are separate display-only objects added in later phases.
    georef: object | None = None
    # Base-map tile layer (Track G, G1) — display-only, never welded into the
    # mesh. Runtime state (not serialised as geometry); requires ``georef``.
    tile_layer: object | None = None
    # 3D draped terrain (Track G, G2 full) — display-only relief mesh, runtime.
    terrain: object | None = None
    # Photogrammetric survey (Track G, G6) — the drone flight's own textured
    # mesh from WebODM/ODM. Display-only like the terrain, and for the same
    # reason: hundreds of thousands of reconstruction triangles are reference
    # geometry to trace over, never topology-engine geometry (invariant #4).
    photo_mesh: object | None = None
    # Point clouds (laser scans, photogrammetric clouds —
    # ``georef.pointcloud.PointCloud``). Display-only like the photo mesh:
    # millions of points to trace over, never topology (invariant #4).
    point_clouds: list = field(default_factory=list)
    # BIM "active class" (tag-as-you-draw): while set, faces created by the
    # drawing tools are stamped with this tag ({"id", "class", "name"}) at
    # commit time. Runtime UI mode — never serialised.
    active_ifc: object | None = None
    # Group-edit context (Groups v2): while set, ``mesh`` POINTS AT the edited
    # group's mesh so every tool/command works inside the group transparently;
    # ``_loose_mesh`` keeps the real loose mesh for render and restore.
    # ``edit_group`` is the INNERMOST open group — it mirrors the top of
    # ``_edit_stack``, so the thirty-odd readers that only care about "am I
    # inside a group" keep working unchanged.
    edit_group: object | None = None
    _loose_mesh: object | None = None
    #: The open contexts, outermost first — nested editing. Each
    #: entry is ``{"group", "mesh", "share"}``: the group, the mesh ``scene.mesh``
    #: pointed at before entering it, and its pending instance share-back.
    _edit_stack: list = field(default_factory=list)
    #: While a component INSTANCE is open for editing: ``(group, proto,
    #: xform, state0)`` — the shared definition it left, its placement, and
    #: the temp mesh's snapshot at entry (to tell an edit from a look).
    _edit_share: object | None = None

    # ---- Geometry views (read-only over the *loose* mesh) -------------------
    # Tools, edits and topology operate on this (the loose geometry); groups are
    # walled off so drawing never welds to them.
    @property
    def edges(self) -> list[Edge]:
        return self.mesh.edges

    @property
    def faces(self) -> list[Face]:
        return self.mesh.faces

    # ---- Layers --------------------------------------------------------------
    def layer(self, name: str):
        for ly in self.layers:
            if ly.name == name:
                return ly
        return None

    def entity_layer(self, entity) -> str:
        """The name of the layer that decides whether ``entity`` shows: its
        own, or, for a face or edge on the default layer inside the open
        group, the group's (:meth:`_open_group_layer`)."""
        name = _layers.layer_of(entity)
        if name == _layers.DEFAULT_LAYER and self._edit_stack:
            name = self._open_group_layer(entity) or name
        return name

    def _layer_state(self, entity) -> tuple[bool, bool]:
        """(visible, locked) of the layer ``entity`` carries; unknown layer
        names read as the default (visible, unlocked)."""
        ly = self.layer(self.entity_layer(entity))
        if ly is None:
            return True, False
        return ly.visible, ly.locked

    def _open_group_layer(self, entity):
        """The layer a face or edge with none of its own follows while its
        group is open: the open group's, or the nearest enclosing group's
        that has one. Closed, the group's layer already decides for
        everything in it; open, its geometry is drawn and picked as loose
        geometry, and hiding the default layer took the contents of a
        group on another layer with it (#366)."""
        if hasattr(entity, "children") or not (
                hasattr(entity, "attrs") or hasattr(entity, "v0")):
            return None
        group_layer = None
        for level in reversed(self._edit_stack):
            group_layer = getattr(level["group"], "layer", None)
            if group_layer:
                break
        if not group_layer:
            return None
        key = (id(self.mesh), self.version, len(self.mesh.faces),
               len(self.mesh.edges))
        memo = getattr(self, "_open_mesh_ids", None)
        if memo is None or memo[0] != key:
            ids = {id(f) for f in self.mesh.faces}
            ids.update(id(e) for e in self.mesh.edges)
            memo = self._open_mesh_ids = (key, ids)
        return group_layer if id(entity) in memo[1] else None

    def open_group_paint(self):
        """The paint the open group's default faces wear: its own, or the
        nearest enclosing open group's that has one — what they wore with
        the group closed (#1101), as :meth:`_open_group_layer` does for
        the layer. ``None`` outside a group or when nothing is painted."""
        for level in reversed(self._edit_stack):
            paint = getattr(level["group"], "material", None)
            if paint:
                return paint
        return None

    @staticmethod
    def _object_hidden(entity) -> bool:
        """Hide on an OBJECT (a group or component). Edges carry
        a ``hidden`` of their own with older, narrower semantics (they stay
        in the topology and the draw passes skip them themselves), so only
        a group answers here."""
        return bool(getattr(entity, "hidden", False)) \
            and hasattr(entity, "children")

    @staticmethod
    def _face_hidden(entity) -> bool:
        """Hide on a face: ``attrs["hidden"]``."""
        attrs = getattr(entity, "attrs", None)
        return bool(attrs and attrs.get("hidden"))

    def entity_hidden(self, entity) -> bool:
        """Hidden by Hide (object or face) — regardless of the layer, and of
        whether the hidden-things view is on."""
        return self._object_hidden(entity) or self._face_hidden(entity)

    def entity_visible(self, entity) -> bool:
        # A hidden thing is gone from every consumer that asks this —
        # render, pick, snap, bounds, export — whatever its layer says.
        # The hidden-things view does NOT change that: it draws them as a
        # ghost in its own pass and only makes them selectable.
        return (self.entity_visible_but_for_layer(entity)
                and self._layer_state(entity)[0])

    def entity_visible_but_for_layer(self, entity) -> bool:
        """:meth:`entity_visible` without the layer's switch: whether
        ``entity`` would show with its layer on. A file that carries the
        layers (the GLB export with ``layers=True``) keeps what only a
        layer hides, so its viewer can switch the layer back on; Hide,
        Hide similar, the section box and the guides switch still leave
        things out."""
        if not getattr(self.display_style, "show_guides", True):
            from core.guide import Guide
            if isinstance(entity, Guide):
                return False
        if self.entity_hidden(entity) or self.similar_hidden(entity):
            return False
        return not self.outside_section_box(entity)

    def outside_section_box(self, entity) -> bool:
        """Whether the section box cutting now leaves this annotation out —
        a dimension, a text, a guide point or a survey point standing
        outside it goes with the geometry the box takes away: off the
        screen, out of the pick, the snap and the sheets."""
        if not self.section_boxes or not self.show_section_cuts                 or type(entity).__name__ not in _ANNOTATION_KINDS:
            return False                # the common case, asked per face
        box = self.active_section_box()
        if box is None:
            return False
        from core.section import annotation_points
        return any(box.side(p) > 1e-6 for p in annotation_points(entity))

    def edge_snappable(self, edge) -> bool:
        """Whether the inference may land on ``edge`` — the visibility rule
        the render, ``bounds()`` and the pick already follow.

        An EDGE can be hidden on its own (Hide with the eraser, the seams of
        a smoothed surface) without hiding what it bounds, and the draw
        passes skip it: no line, no profile. The snap engine did not ask, so
        the point offered to the cursor existed nowhere on screen — and a
        line drawn to it landed on a spot the user could not see, cutting
        the face it lay on (the "phantom vertex" segmentations). Hidden
        EDGES come back for inference only with Camera ▸ Hidden Geometry
        on, the same switch that draws them as a ghost and makes them
        selectable.

        A visible, plain edge is unaffected: nothing here filters curves
        (``soft``), locked geometry, guides or group edges, which have their
        own rules.
        """
        if not self.entity_visible(edge):
            return False
        return (not getattr(edge, "hidden", False)
                or bool(getattr(self, "show_hidden_geometry", False)))

    def group_snappable(self, group) -> bool:
        """A visible group is a snap reference, whatever locks it: the
        object's own padlock and a locked layer both protect it from
        EDITING, not from snapping to it (#1510; the object's lock alone
        was #1210). A hidden group is no reference, unless View ▸ Hidden
        Objects shows it as a ghost: then it takes the click as before."""
        return self.entity_visible(group) or self.entity_selectable(group)

    def _identity_meshes(self):
        """Distinct document meshes, including contexts temporarily open for editing."""
        seen = set()
        pending = list(self.groups)
        meshes = [self.mesh]
        for level in self._edit_stack:
            meshes.append(level["mesh"])
        while pending:
            group = pending.pop()
            meshes.append(group.mesh)
            pending.extend(group.children or ())
        for mesh in meshes:
            if id(mesh) not in seen:
                seen.add(id(mesh))
                yield mesh

    def ensure_uid(self, face: Face) -> str:
        """Give a live face a persistent identity, allocating it only on request.

        Component instances share their definition's face identity. Store the
        placement's uid alongside this value to identify a particular instance.
        Faces outside this document (including deleted faces) raise ValueError.
        """
        if not isinstance(face, Face):
            raise TypeError("persistent geometry identity currently supports faces")
        if not any(face in mesh.faces for mesh in self._identity_meshes()):
            raise ValueError("face is not in this document")
        if face.uid is None:
            face.uid = uuid4().hex
            self.version += 1
        return face.uid

    def find_by_uid(self, uid: str) -> Face | None:
        """Find a live face by persistent identity, or None after deletion."""
        if not isinstance(uid, str) or not uid:
            return None
        for mesh in self._identity_meshes():
            src = mesh.__dict__.get("_deferred_source")
            if src is not None and not any(
                    value == uid for _index, value in
                    src["meta"].get("face_uids", ())):
                continue
            for face in mesh.faces:
                if face.uid == uid:
                    return face
        return None

    def edit_definition(self):
        """The shared prototype mesh of the component instance open at the
        innermost level, or ``None`` (at the root, or inside a classic
        group)."""
        if not self._edit_stack:
            return None
        return self._edit_stack[-1].get("definition")

    def similar_hidden(self, entity) -> bool:
        """Out of the frame by Hide Similar Components: another instance of
        the definition being edited (or a nested placement of one). Nothing
        is hidden at the root, so saving and exporting never see it."""
        if not self.hide_similar_components or not self._edit_stack:
            return False
        if not hasattr(entity, "children") or entity is self.edit_group:
            return False
        definition = self.edit_definition()
        if definition is None:
            return False
        for g in (entity, getattr(entity, "owner", None)):
            if (g is not None and g is not self.edit_group
                    and getattr(g, "xform", None) is not None
                    and getattr(g, "mesh", None) is definition):
                return True
        return False

    def entity_selectable(self, entity) -> bool:
        if not getattr(self.display_style, "show_guides", True):
            from core.guide import Guide
            if isinstance(entity, Guide):
                return False
        if self.similar_hidden(entity) or self.outside_section_box(entity):
            return False
        if self._object_hidden(entity) and not self.show_hidden_objects:
            return False
        if self._face_hidden(entity) and not self.show_hidden_geometry:
            return False
        if self.entity_locked(entity):
            return False
        visible, locked = self._layer_state(entity)
        return visible and not locked

    @staticmethod
    def entity_locked(entity) -> bool:
        """Locked as an object: the group itself, or — for a placement the
        viewport picks as part of its parent — the object that owns it."""
        for g in (entity, getattr(entity, "owner", None)):
            if g is not None and getattr(g, "locked", False) \
                    and hasattr(g, "children"):
                return True
        return False

    def groups_by_uid(self) -> dict:
        """``uid → group`` over the whole tree (nested placements too)."""
        from core.purge import iter_groups
        return {g.uid: g for g in iter_groups(self.groups)}

    # ---- Sections (section planes) -------------------------------------------
    def active_section(self, owner=None):
        """The section plane currently cutting the model, or ``None``.
        ``owner``: a group's uid — that group's own active cut instead
        (#1776); each group has one, apart from the model's."""
        for sp in self.section_planes:
            if sp.active and getattr(sp, "owner", None) == owner:
                # A plane on a hidden layer cuts nothing (#316).
                return sp if self._layer_state(sp)[0] else None
        return None

    def active_section_box(self):
        """The section box cutting the model now, or ``None``."""
        for box in self.section_boxes:
            if box.active:
                return box
        return None

    def set_active_section_box(self, box) -> None:
        """Make ``box`` the ONE box that cuts (``None``: none does)."""
        for b in self.section_boxes:
            b.active = b is box

    def set_active_section(self, plane, owner=None) -> None:
        """Make ``plane`` the ONE active cut of its context — the model's,
        or its group's (``plane.owner``, #1776) — and leave the other
        contexts' cuts alone. ``None`` deactivates the cut of ``owner``'s
        context: the model's unless a group's uid is given."""
        if plane is not None:
            owner = getattr(plane, "owner", None)
        for sp in self.section_planes:
            if getattr(sp, "owner", None) == owner:
                sp.active = sp is plane

    # ---- Group-edit context (Groups v2) --------------------------------------
    def _ancestor_chain(self, group) -> list:
        """``[top, ..., parent]`` of ``group`` in the scene tree — the road
        a direct entry from the outside walks first (#1642). ``[]`` for a
        top-level group or one that is not in the tree."""
        chain: list = []

        def walk(groups, acc) -> bool:
            for g in groups:
                if g is group:
                    chain.extend(acc)
                    return True
                if walk(getattr(g, "children", None) or (), acc + [g]):
                    return True
            return False

        walk(self.groups, [])
        return chain

    def begin_group_edit(self, group) -> None:
        """Enter a group: tools and commands now edit ITS mesh (the usual
        double-click-into-group).

        Entering a CHILD of the group already open pushes a level instead of
        starting over — that is the nesting. Anything else closes what is
        open first.

        Entering a NESTED group straight from the outside (#1642) walks its
        ancestors first, top down: the ancestors' matrices are what put it
        where it stands, and the entry below only ever applies the group's
        OWN matrix — a plain child none at all — so the whole assembly
        jumped back to where it was before its parent moved, until leaving
        put it back. Each ancestor enters exactly as entering it by hand
        would (its matrix baked down or session-ized), so by the time the
        group itself opens it is already in world coordinates.

        A group that owns children used to be BAKED on the way in
        (``materialize``): its nine nested groups became one mesh, and both
        the structure and the per-group chunks were gone. «Es lo que no
        quiero, que se fundan todos los grupos, porque además pierdo
        rendimiento» (Marco, 2026-09-11). Now it enters as it is.

        Entering a component INSTANCE edits a world copy of its shared
        definition; leaving shares the edit back to every copy."""
        anidando = (self.edit_group is not None
                    and group in (getattr(self.edit_group, "children", None) or ()))
        if self.edit_group is not None and not anidando:
            self.end_group_edit()
        if self.edit_group is None:
            # #1642: a nested group entered straight from the outside —
            # walk its ancestors first, top down. Each enters as it would
            # by hand, so the group's own entry below (which only applies
            # its own matrix) lands it in world coordinates.
            for ancestor in self._ancestor_chain(group):
                self.begin_group_edit(ancestor)
            anidando = (self.edit_group is not None
                        and group in (getattr(self.edit_group, "children", None)
                                      or ()))
        self._refresh_dimension_holds()
        from core.live_cut import open_base
        open_base(group)
        anterior = self.mesh
        self._edit_share = None
        # The context's own axes (issue #44), read BEFORE anything below
        # rewrites the placement: drawing inside a group happens on the
        # group's axes, level by level.
        from core.group import group_frame
        frame = group_frame(group)
        # The definition its sibling instances share, read before the entry
        # below swaps the instance onto a world copy (Hide Similar).
        is_comp = getattr(group, "is_component", None)
        definition = (group.mesh if callable(is_comp) and is_comp()
                      else None)
        # Inside a definition already (an open component, or a group in
        # one): what is opened here is the same part in every copy.
        in_definition = anidando and any(
            lvl.get("share") is not None for lvl in self._edit_stack)
        if (getattr(group, "children", None)
                and getattr(group, "xform", None) is not None
                and (definition is not None or in_definition)):
            # A component that holds groups: its matrix comes down into its
            # parts for the session, as any container's — but only for the
            # session. Leaving puts it back, shares its own mesh like a
            # plain instance's and hands the parts to every other copy
            # (#1339, #894, #508). Baking it for good made this copy leave
            # its definition behind: its loose faces went into the shared
            # mesh in its own frame, and its parts moved alone.
            from core.component_parts import open_definition
            self._edit_share = open_definition(group, frame)
        elif getattr(group, "children", None):
            # A container: its children stay children. What CANNOT stay is a
            # transform on it, because the tools work in world coordinates —
            # so the matrix is pushed down into the children and into its own
            # mesh, which leaves every world position exactly where it was.
            self._bake_container_xform(group)
            if frame is not None:
                # Its matrix went down into the children and its mesh is in
                # world coordinates now: the axes stay, as world axes.
                group.axes = frame
        elif getattr(group, "xform", None) is not None:
            # A component instance: the tools work in world coordinates, so
            # the session edits a world-space COPY of the definition. On
            # leaving, the copy goes back into the shared prototype (local
            # coordinates) and every sibling shows the edit — classic
            # component editing. Make Unique first to edit one copy only.
            from core.group import transformed_mesh
            proto, xform = group.mesh, group.xform
            group.mesh = transformed_mesh(proto, xform)
            group.xform = None
            from core.component_parts import EditShare, PartsAtEntry
            self._edit_share = EditShare((group, proto, xform,
                                          group.mesh.capture_state()))
            # It holds no parts yet; one pasted in while it is open is a
            # part of the definition all the same.
            self._edit_share.parts = PartsAtEntry(group, None, xform,
                                                  [], [], group.axes)
            from core.component_parts import open_instance_images
            open_instance_images(self._edit_share)
        if not self._edit_stack:
            self._loose_mesh = anterior
        # A component that always faces the camera (#1648) stands still while
        # it is open: its geometry is edited where it really stands, with its
        # edges, not turned toward the eye away from the edit box and axes.
        # It turns again on leaving; nothing is saved meanwhile (saving and
        # exporting close every edit first — see end_group_edit).
        turning = getattr(group, "billboard", False) == "mesh"
        if turning:
            group.billboard = False
        self._edit_stack.append(
            {"group": group, "mesh": anterior, "share": self._edit_share,
             "frame": frame, "definition": definition, "turning": turning})
        self.mesh = group.mesh
        self.edit_group = group
        self._refresh_dimension_holds()
        self.selection.clear()
        self.version += 1

    def stands_open(self, group) -> bool:
        """True when ``group`` always faces the camera (#1648) but stands
        still now because it is open for editing: what a save must write."""
        return any(lvl["group"] is group and lvl.get("turning")
                   for lvl in self._edit_stack)

    def _refresh_dimension_holds(self) -> None:
        """Read every dimension's endpoints once, either side of an edit
        context swapping a group's mesh (#621). Before the swap, the last
        known spots are made current; after it, a hold on the mesh that
        went away finds the vertex now standing there — before any edit
        can move it out from under that spot."""
        for d in self.dimensions:
            d.a, d.b

    @staticmethod
    def _bake_container_xform(group) -> None:
        """Push a container's own matrix down into its children and its mesh.

        A group that owns placements is always an instance (``Group.adopt``),
        so moving it composes into ``xform``. Inside it the tools speak world
        coordinates, so the matrix has to come down one level: every child
        matrix takes it on the left, the group's own geometry moves to world,
        and the group is left at identity. Nothing moves in the world.

        Its own geometry moves as a COPY, never in place: a container's mesh
        can be the very prototype its children share (an imported component
        tree is exactly that), and walking those vertices would drag every
        placement with it.
        """
        from PySide6.QtGui import QMatrix4x4
        xform = getattr(group, "xform", None)
        if xform is None or xform == QMatrix4x4():
            return
        for child in group.children:
            child.xform = xform * (child.xform if child.xform is not None
                                   else QMatrix4x4())
        # An exploded view's offsets live in the container's frame, which
        # has just become the world's.
        from core.explode import rotate_offsets
        rotate_offsets(group, xform)
        if getattr(group, "array", None):
            # So does a live array's step (core/array.py).
            from core.array import rebase_frame
            rebase_frame(group, xform)
        if getattr(group, "images", None):
            group.images = [image.transformed(xform)
                            for image in group.images]
        if group.mesh.vertices:
            from core.group import transformed_mesh
            group.mesh = transformed_mesh(group.mesh, xform)
        group.xform = QMatrix4x4()
        # A terrain with live platforms keeps its base in its own frame.
        from core.terrain_platform import rebase_frame as _rebase_terrain
        _rebase_terrain(group, xform)

    def end_one_group_edit(self) -> None:
        """Leave the INNERMOST group only — Esc, which steps out
        one level and leaves you inside the parent."""
        self._leave_level()

    def end_group_edit(self) -> None:
        """Leave every open group-edit context, back to the loose mesh. The
        contract the whole app relies on before saving, exporting or
        switching documents: when this returns, nothing is open."""
        while self._edit_stack:
            self._leave_level()

    def _leave_level(self) -> None:
        if not self._edit_stack:
            return
        self._refresh_dimension_holds()
        nivel = self._edit_stack.pop()
        if nivel.get("turning"):
            nivel["group"].billboard = "mesh"
        share = nivel["share"]
        nivel["share"] = None
        self._edit_share = None
        if share is not None:
            # Headless callers (tests, the AI bridge): share back directly.
            # The viewport takes the share first and wraps it in a command.
            group, proto, xform, state0 = share
            from core.component_parts import (instance_images_changed,
                                              settle_instance_images)
            images_changed = instance_images_changed(share)
            if getattr(share, "parts", None) is not None:
                from core.component_parts import close_definition
                close_definition(self, share)
            elif group.mesh.capture_state() == state0:
                self.restore_sharing(group, proto, xform)
            else:
                self.share_back(group, proto, xform, group.mesh)
            settle_instance_images(share, changed=images_changed)
        self.mesh = nivel["mesh"]
        self.edit_group = (self._edit_stack[-1]["group"] if self._edit_stack
                           else None)
        if not self._edit_stack:
            self._loose_mesh = None
        self._refresh_dimension_holds()
        self.selection.clear()
        self.version += 1
        from core import live_cut
        live_cut.close_edit(nivel["group"])
        if share is not None:
            # Shared back above, so the group is whole again and its cut can
            # be worked out. The viewport takes the share first and comes
            # here with none: it syncs once it has shared back itself.
            live_cut.sync(self)

    def take_edit_share(self):
        """The pending instance share-back ``(group, proto, xform, state0)``
        of the INNERMOST open group — handed over ONCE, so whoever ends the
        edit decides how (the viewport wraps it in an undoable command).

        It belongs to its level, not to the scene: taking it has to disarm
        that level too, or leaving would share the same edit back twice.
        """
        if self._edit_stack:
            share = self._edit_stack[-1]["share"]
            self._edit_stack[-1]["share"] = None
            self._edit_share = None
            return share
        share = self._edit_share
        self._edit_share = None
        return share

    @staticmethod
    def restore_sharing(group, proto, xform) -> None:
        """The instance left untouched: back on the shared definition."""
        group.mesh = proto
        group.xform = xform

    @staticmethod
    def share_back(group, proto, xform, edited) -> None:
        """Write the edited world-space mesh into the shared prototype (local
        coordinates) and put the instance back on it: every sibling shows
        the edit."""
        from core.group import transformed_mesh
        inverse, ok = xform.inverted()
        local = transformed_mesh(edited, inverse if ok else xform)
        proto.restore_state(local.capture_state())
        # A face reversed in the session was counted on the world copy, and
        # a reversed loop is all the definition's chunk could not see.
        proto.note_rewound()
        group.mesh = proto
        group.xform = xform

    @property
    def drawing_frame(self):
        """The axes drawing happens on (issue #44): the world's (``None``)
        at the top level, the open group's own axes inside it — a world
        matrix whose columns are red, green, blue and whose translation is
        the origin. Read by :mod:`core.axes`."""
        if self._edit_stack:
            return self._edit_stack[-1].get("frame")
        return None

    @property
    def loose_mesh(self):
        """The real loose mesh regardless of the edit context."""
        return self._loose_mesh if self.edit_group is not None else self.mesh

    # ---- Render views (loose + every group) ---------------------------------
    def placements(self):
        """Every visible placement in the scene: each group and, below it,
        the nested ones a component keeps inside itself, as
        ``(group, world_matrix_or_None)``.

        Face-me billboards are left out (they are drawn per frame, not from
        their mesh). Consumers that used to walk ``self.groups`` and read
        ``g.mesh`` want this — otherwise the geometry a component places
        inside itself is simply invisible to them.

        A nested placement that is not visible takes its subtree along, as
        a hidden top-level group always did: a group on a hidden tag two
        levels down left its own children on screen."""
        def walk(pg, base):
            m = getattr(pg, "xform", None)
            if base is not None:
                m = base if m is None else base * m
            yield pg, m
            for child in getattr(pg, "children", None) or ():
                if getattr(child, "billboard", False) \
                        or not self.entity_visible(child):
                    continue
                yield from walk(child, m)

        for g in self.groups:
            if not self.entity_visible(g) or getattr(g, "billboard", False):
                continue
            yield from walk(g, None)

    def render_edges(self):
        for e in self.loose_mesh.edges:
            if self.entity_visible(e):
                yield e
        for g, _m in self.placements():
            yield from g.mesh.edges

    def render_faces(self):
        for f in self.loose_mesh.faces:
            if self.entity_visible(f):
                yield f
        for g, _m in self.placements():
            yield from g.mesh.faces

    # ---- Mutations ----------------------------------------------------------
    def add_edge(self, a: QVector3D, b: QVector3D) -> Edge:
        edge = self.mesh.add_edge(a, b)
        self.version += 1
        return edge

    def select(self, edges: Iterable, additive: bool = False,
               mode: str | None = None) -> None:
        """Put *edges* (any entities) into the selection the way *mode*
        says — the usual click modifiers: ``"replace"`` (a plain click),
        ``"add"`` (Ctrl), ``"toggle"`` (Shift: what is in goes out, what is
        out comes in) and ``"remove"`` (Shift+Ctrl). ``additive=True`` is
        the old spelling of ``"add"`` and still works; an explicit *mode*
        wins over it."""
        picked = list(edges)
        mode = mode or ("add" if additive else "replace")
        if mode == "replace":
            self.selection.clear()
        if mode == "toggle":
            for ent in picked:
                if ent in self.selection:
                    self.selection.discard(ent)
                else:
                    self.selection.add(ent)
        elif mode == "remove":
            self.selection.difference_update(picked)
        else:
            self.selection.update(picked)
        # What the gamepad turns about: the last thing this click ADDED,
        # or, when it only took things out, whatever is still in first.
        self.last_selected = next(
            (ent for ent in reversed(picked) if ent in self.selection), None)
        if self.last_selected is None and self.selection:
            self.last_selected = next(iter(self.selection))
        self.bump_view()

    def clear_selection(self) -> None:
        if self.selection:
            self.selection.clear()
            self.last_selected = None
            self.bump_view()

    def bump_view(self) -> None:
        """A change of what is shown, not of the document (the selection):
        the caches keyed on ``version`` refresh, the document stays clean."""
        self.version += 1
        self.view_version += 1

    def bump_shown(self) -> None:
        """Objects shown or hidden for a moment, not as an edit (see
        ``shown_version``): every cache refreshes, the document stays
        clean."""
        self.version += 1
        self.shown_version += 1

    def bump_sections(self) -> None:
        """The section planes changed and nothing else (see
        ``section_version``): the document is edited, the model is not."""
        self.version += 1
        self.section_version += 1

    def bump_clouds(self) -> None:
        """A point cloud was placed and nothing else changed (see
        ``cloud_version``): the document is edited, the model is not. The
        clouds are drawn from their own buffers every frame and need no
        cache of the model thrown away."""
        self.version += 1
        self.cloud_version += 1

    @property
    def geometry_version(self) -> int:
        """``content_version`` without the section planes' own bumps nor
        the point clouds' (``cloud_version``), and with the objects a frame
        showed or hid (``shown_version``): what the faces, edges and
        objects drawn are.

        A GROUP's cut is part of that (#1776): its faces are drawn cut, so a
        plane of a group moved, turned, switched on or off changes what the
        faces are, and the caches that ride this version follow it."""
        return (self.version - self.view_version - self.section_version
                - self.cloud_version + self._group_cut_generation())

    def _group_cut_generation(self) -> int:
        """A counter that moves each time the group cuts change (see
        :func:`core.section.group_cut_signature`) — read once per scene
        version; nothing to look at while no plane belongs to a group."""
        memo = getattr(self, "_group_cut_memo", None)
        if memo is not None and memo[0] == self.version:
            return memo[1]
        last_sig, count = getattr(self, "_group_cut_state", ((), 0))
        if any(getattr(sp, "owner", None) is not None
               for sp in self.section_planes) or last_sig:
            from core.section import group_cut_signature
            sig = group_cut_signature(self)
            if sig != last_sig:
                count += 1
                self._group_cut_state = (sig, count)
        self._group_cut_memo = (self.version, count)
        return count

    @property
    def content_version(self) -> int:
        """``version`` minus the view-only bumps: what "unsaved changes"
        compares against the version that was saved."""
        return (self.version - self.view_version
                - getattr(self, "shown_version", 0))

    def invert_selection(self) -> int:
        """Edit ▸ Invert Selection (Ctrl+Shift+I): select every
        entity of the open context that is NOT selected now, and drop what
        is. The universe is Select All's — the loose edges and faces, the
        context's groups (the model's, or the open group's children), the
        dimensions and, in the model, the construction guides — minus what a click or a box could not pick either:
        hidden objects and faces, hidden or locked layers, and hidden edges
        (a smoothed surface's inner edges) while the hidden-geometry view is
        off. Returns the size of the new selection."""
        ctx = self.edit_group
        groups = self.groups if ctx is None else (getattr(ctx, "children", None) or [])
        show_hidden = bool(self.show_hidden_geometry)
        universe = [e for e in self.edges
                    if self.entity_selectable(e)
                    and (show_hidden or not getattr(e, "hidden", False))]
        universe += [f for f in self.faces if self.entity_selectable(f)]
        universe += [g for g in groups if self.entity_selectable(g)]
        universe += [d for d in self.dimensions if self.entity_selectable(d)]
        if ctx is None:                      # guides belong to the model (#627)
            universe += [g for g in self.guides if self.entity_selectable(g)]
        new = [ent for ent in universe if ent not in self.selection]
        self.selection.clear()
        self.selection.update(new)
        self.bump_view()             # the GL colour caches are keyed on it
        return len(new)

    def delete_selection(self) -> None:
        if not self.selection:
            return
        for ent in list(self.selection):
            if isinstance(ent, Edge):
                self.mesh.remove_edge(ent)
            elif isinstance(ent, Face):
                self.mesh.remove_face(ent)
        self.selection.clear()
        self.version += 1

    def clear(self) -> None:
        self.document_id = uuid4().hex
        self.tree_folds = {}
        self.end_group_edit()
        if (self.mesh.edges or self.mesh.faces or self.selection
                or self.groups or self.dimensions or self.georef
                or self.tile_layer or self.geo_paths or self.terrain
                or self.guides or self.geo_points or self.text_labels
                or self.saved_views or self.compositions
                or self.scene_folders or self.sheet_folders
                or self.sheet_sets
                or self.image_planes or self.plugin_data or self.variables
                or self.point_clouds
                or self.kept_components or self.section_planes
                or self.section_boxes
                or self.materials or self.animation.to_dict()
                or self.ifc_project
                or not self.show_section_planes
                or not self.show_section_cuts
                or self.show_hidden_objects or self.show_hidden_geometry
                or self.custom_scales or self.back_face_color is not None
                or len(self.layers) > 1 or self.layer_folders
                or self.active_layer or self.hatch_patterns
                or self.line_types or self.linetype_colors
                or self.bricks or self.north_deg):
            self.mesh.clear()
            self.groups.clear()
            self.dimensions.clear()
            self.text_labels.clear()
            self.geo_paths.clear()
            self.geo_points.clear()
            self.guides.clear()
            self.image_planes.clear()
            self.point_clouds.clear()
            self.saved_views.clear()
            self.scene_folders = []
            self.scene_folder_parents = {}
            self.compositions.clear()
            self.sheet_folders.clear()
            self.sheet_sets.clear()
            self.custom_scales.clear()
            self.kept_components.clear()
            self.materials.clear()
            self.plugin_data = {}
            self.variables = {}
            self.selection.clear()
            from core.layers import DEFAULT_LAYER, Layer
            self.layers = [Layer(DEFAULT_LAYER)]
            self.active_layer = None
            self.layer_folders = []
            self.folder_parents = {}
            self.hatch_patterns = {}
            self.line_types = {}
            self.linetype_colors = {}
            self.bricks = {}
            self.georef = None
            self.tile_layer = None
            self.terrain = None
            self.back_face_color = None
            self.active_ifc = None
            self.display_style = _make_style()
            self.shadows = _make_shadows()
            self.animation = _make_animation()
            self.section_planes.clear()
            self.section_boxes.clear()
            self.show_section_planes = True
            self.show_section_cuts = True
            self.show_hidden_objects = False
            self.show_hidden_geometry = False
            self.show_axes = True
            self.north_deg = 0.0
            self.version += 1
        # Outside the guard: an empty document has a camera to forget too.
        self.camera_home = None
        self.views_home = None
        self.grid = None                 # the grid of #780, as new
        self.ifc_namespace = new_identity()
        self.ifc_project = {}
        self.units = {"length": "m", "precision": 2}
        self.plugin_data = {}
        self.variables = {}

    # ---- Queries ------------------------------------------------------------
    def iter_world_faces(self):
        """Every visible face with the matrix that maps it to WORLD space:
        ``(face, matrix_or_None)``. Instance groups share a prototype mesh in
        local coordinates — exporters and geometry consumers must apply the
        matrix; classic faces come with ``None``."""
        for f in self.loose_mesh.faces:
            if self.entity_visible(f):
                yield f, None
        for g, m in self.placements():
            for f in g.mesh.faces:
                yield f, m

    @staticmethod
    def _entity_points(ent) -> list:
        """The points that place ONE entity in space, for a bounding box.

        Loose edges and faces, whole groups (nested placements included,
        vectorized per mesh like bounds()), dimensions, reference images,
        point clouds (where they are placed) and construction guides -- by their point only: a guide line is
        infinite, and its +-10 km segment made Ctrl+A then Zoom Selection
        frame a dot (#627)."""
        from core.group import placement_points
        from core.guide import is_guide
        pts: list = []

        def add(p: QVector3D) -> None:
            pts.append((p.x(), p.y(), p.z()))

        if is_guide(ent):                # before Edge: it has .a / .b
            if getattr(ent, "is_circle", False):
                for p in ent.sample_points(32):
                    add(p)
            else:
                add(ent.point)
        elif hasattr(ent, "world_bounds"):    # PointCloud
            lo, hi = ent.world_bounds()
            if lo is not None:
                pts.append(tuple(lo))
                pts.append(tuple(hi))
        elif hasattr(ent, "mesh"):        # Group / component instance
            arr = placement_points(ent)
            if len(arr):
                pts.append(tuple(arr.min(axis=0)))
                pts.append(tuple(arr.max(axis=0)))
        elif hasattr(ent, "vertices"):    # Face
            for v in ent.vertices:
                add(v)
        elif hasattr(ent, "corners"):     # ImagePlane
            for c in ent.corners():
                add(c)
        elif hasattr(ent, "a") and hasattr(ent, "b"):    # Edge, Dimension
            add(ent.a)
            add(ent.b)
        return pts

    def entity_bounds(self, ent) -> tuple[QVector3D, QVector3D] | tuple[None, None]:
        """Axis-aligned bounding box of ONE entity, or (None, None) when it
        has no place in space. Used for the navigation pivot of the object
        selected last; selection_bounds() is the same over the selection."""
        import numpy as np
        pts = self._entity_points(ent)
        if not pts:
            return None, None
        arr = np.array(pts, dtype=float)
        lo, hi = arr.min(axis=0), arr.max(axis=0)
        return QVector3D(*lo), QVector3D(*hi)

    def selection_bounds(self) -> tuple[QVector3D, QVector3D] | tuple[None, None]:
        """Axis-aligned bounding box of the SELECTION -- what Zoom Selection
        frames, as bounds() is what Zoom Extents frames. (None, None) when
        nothing selected has a place in space.

        Not cached: it runs once per command, over the selection only."""
        import numpy as np
        pts: list = []
        for ent in self.selection:
            pts.extend(self._entity_points(ent))
        if not pts:
            return None, None
        arr = np.array(pts, dtype=float)
        lo, hi = arr.min(axis=0), arr.max(axis=0)
        return QVector3D(*lo), QVector3D(*hi)

    def _bounds_key(self):
        """What :meth:`bounds` depends on besides the content: the edit
        context (it swaps ``mesh``), Hide Similar (it follows the context)
        and the layers' visibility. Every change of these bumps ``version``
        already; the key is there so that a view-only bump — the selection
        — is told apart from them. A section plane or box moved bumps
        ``version`` too, and the box of the geometry stays: dragging a
        plane over the plaza walked the whole model on every frame
        (150 of its 190 ms, 22-11), for the plane's drawn frame. A point
        cloud placed is the same: the box is of the model's geometry, which
        leaves the clouds out (Zoom Extents adds them itself)."""
        return (self.content_version - self.section_version
                - self.cloud_version,
                tuple(id(level["group"]) for level in self._edit_stack),
                id(self.mesh), bool(self.hide_similar_components),
                tuple((ly.name, bool(ly.visible)) for ly in self.layers))

    def bounds(self) -> tuple[QVector3D, QVector3D] | tuple[None, None]:
        """Axis-aligned bounding box of all geometry. ``(None, None)`` if empty.

        CACHED per ``version`` — hovering over empty space derives the work
        plane (and the status-bar coordinate) from the model centre, so this
        runs on EVERY mouse move across sky or base map. The old per-corner
        Python walk cost ~1.7 s per call against piscina's 230k-face merged
        group, twice per hover: the event loop starved and GNOME declared
        the app dead (the paste "no responde" hang). Every mutation —
        commands, layer toggles — bumps ``version``, the same invariant the
        viewport's chunk caches key on.

        Group bounds are vectorized over each mesh's welded vertex list
        (as the instance branch always was), so an orphaned vertex left by
        a deletion may pad them slightly until the weld reuses it; loose
        entities keep the exact per-entity visibility walk.

        A view-only bump (a click that selects, ``bump_view``) changes
        ``version`` but not the box: the content key below keeps the
        cached box across it. On the plant of #158 the walk costs ~1 s, and
        the first click or hover over empty space after every selection
        paid it again."""
        cached = getattr(self, "_bounds_cache", None)
        content = self._bounds_key()
        if cached is not None and (cached[0] == self.version
                                   or cached[2] == content):
            if cached[0] != self.version:
                self._bounds_cache = (self.version, cached[1], content)
            lo, hi = cached[1]
            if lo is None:
                return None, None
            return QVector3D(*lo), QVector3D(*hi)
        import numpy as np
        inf = float("inf")
        minx = miny = minz = inf
        maxx = maxy = maxz = -inf
        seen = False

        def absorb(v: QVector3D) -> None:
            nonlocal minx, miny, minz, maxx, maxy, maxz, seen
            seen = True
            x, y, z = v.x(), v.y(), v.z()
            if x < minx: minx = x
            if y < miny: miny = y
            if z < minz: minz = z
            if x > maxx: maxx = x
            if y > maxy: maxy = y
            if z > maxz: maxz = z

        for edge in self.loose_mesh.edges:
            if self.entity_visible(edge):
                absorb(edge.a)
                absorb(edge.b)
        for face in self.loose_mesh.faces:
            if self.entity_visible(face):
                for v in face.vertices:
                    absorb(v)
        # One vertex array per MESH, not per placement: a model of 21 406
        # placements over 2 722 meshes read 14 million vertices one by one
        # to learn its box, ~7 s (issue #158).
        per_mesh: dict = {}
        # A lazy mesh's positions cannot change while it stays lazy, so the
        # box of one of its placements is kept from the last walk, by array
        # and matrix: after an edit only what changed is read again (a
        # whole walk of the plant of #158 is ~1 s, on the first hover over
        # empty space after every edit). The entry holds the array, so its
        # id is not reused while the box is kept.
        parts = getattr(self, "_bounds_parts", None) or {}
        kept: dict = {}
        # A built mesh's vertex array is kept too, trusted while its
        # mutation serial and counts stand — the same O(1) test the render
        # chunks pass. Without it every edit re-read every vertex of every
        # imported model one QVector3D at a time: with 40 library pieces in
        # the drawing (~160 000 vertices) the first move after each
        # placement stalled for a third of a second, and it grew with each
        # piece placed (28-11).
        arrays = getattr(self, "_bounds_arrays", None) or {}
        kept_arrays: dict = {}
        from core.lazy_mesh import plan_of
        for g, m in self.placements():
            for image in getattr(g, "images", None) or ():
                corners = image.corners()
                if m is not None:
                    corners = [m.map(point) for point in corners]
                for point in corners:
                    absorb(point)
            key = id(g.mesh)
            arr = per_mesh.get(key)
            if arr is None:
                plan = plan_of(g.mesh)      # a lazy mesh: no build
                if plan is not None:
                    arr = plan.pos
                    lazy = True
                else:
                    arr = _vertex_array(g.mesh, arrays, kept_arrays)
                    lazy = False
                # Its own box, centre and half size, for _inside below.
                local = None
                if len(arr):
                    a, b = arr.min(axis=0), arr.max(axis=0)
                    local = (*((a + b) / 2.0).tolist(),
                             *((b - a) / 2.0).tolist())
                per_mesh[key] = (arr, lazy, local)
            else:
                arr, lazy, local = arr
            if not len(arr):
                continue
            d = tuple(m.data()) if m is not None else None  # column-major
            part = None
            if lazy:
                pkey = (id(arr), d)
                part = kept.get(pkey) or parts.get(pkey)
            if part is not None:
                glo, ghi = part[1], part[2]
            elif seen and d is not None and _inside(
                    local, d, (minx, miny, minz), (maxx, maxy, maxz)):
                continue                    # it cannot widen the box
            else:
                if d is not None:
                    rot = np.array([[d[0], d[4], d[8]],
                                    [d[1], d[5], d[9]],
                                    [d[2], d[6], d[10]]])
                    arr = arr @ rot.T + np.array([d[12], d[13], d[14]])
                glo, ghi = arr.min(axis=0), arr.max(axis=0)
                if lazy:
                    part = (per_mesh[key][0], glo, ghi)
            if part is not None:
                kept[pkey] = part
            seen = True
            minx = min(minx, glo[0]); miny = min(miny, glo[1])
            minz = min(minz, glo[2])
            maxx = max(maxx, ghi[0]); maxy = max(maxy, ghi[1])
            maxz = max(maxz, ghi[2])
        self._bounds_parts = kept
        self._bounds_arrays = kept_arrays
        if not seen:
            self._bounds_cache = (self.version, (None, None), content)
            return None, None
        self._bounds_cache = (self.version, ((minx, miny, minz),
                                             (maxx, maxy, maxz)), content)
        return QVector3D(minx, miny, minz), QVector3D(maxx, maxy, maxz)
