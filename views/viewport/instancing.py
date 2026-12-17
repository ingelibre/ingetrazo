# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Instanced component drawing: placements, prototype draw entries, recorded GL passes."""
from __future__ import annotations

import os
from itertools import compress as _compress

from PySide6.QtGui import QMatrix4x4, QVector2D, QVector3D, QVector4D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLVertexArrayObject
from core.group import Group
from views.viewport.chunks import ChunkCacheMixin
from core.style import effective_back_color, xray_enabled
from core.materials import material_sig as _material_sig
from views.viewport._support import (_NO_INSTANCING, _NO_BACK_TINT, GL_FLOAT,
                                     GL_LINES, GL_TRIANGLES, GL_ALWAYS,
                                     AO_FOLIAGE_BIT, GL_POLYGON_OFFSET_FILL,
                                     GL_CULL_FACE, GL_CW, GL_CCW, GL_FRONT,
                                     GL_BACK, GL_LEQUAL, GL_GREATER, GL_FALSE,
                                     GL_TRUE, _lean_instanced,
                                     _LEAN_NATIVE_REPLAY, _GlTape,
                                     _callable_proc, _TAPE_FUNCS,
                                     _InstanceBatch, _proto_wrapper,
                                     _layer_look_sig, _paint_of,
                                     _paint_style, _cache_ver, _content_ver,
                                     EDIT_REST_FADE)

#: Swaps the 0/1 bytes of a placement split (surroundings <-> subject).
_FLIP_FLAGS = bytes.maketrans(b"\x00\x01", b"\x01\x00")


def _group_cut_sig(scene) -> tuple:
    """The groups' own cuts as they stand (#1776) — ``()`` at once while
    no plane belongs to a group, which is the common case asked per
    frame."""
    planes = getattr(scene, "section_planes", None) or ()
    if not any(getattr(sp, "owner", None) is not None for sp in planes):
        return ()
    from core.section import group_cut_signature
    return group_cut_signature(scene)


#: The fields of a chunk the consolidated passes draw for an instanced
#: placement: translucent and back-side runs, which need the global draw
#: order the instanced pass does not keep.
OVERLAY_FIELDS = ("tcol", "ttex", "back_vcol", "back_tex", "back_tcol",
                  "back_ttex", "fvcol")

#: The opaque painted backs (colour and textured) of an instanced
#: placement draw instanced too, in the back-side pass
#: (``_draw_instanced_backs``): they are depth-tested and opaque, so they
#: need no global order. Placed one by one they were ~600 MB of the
#: 1.6 GB of copies in VIVIENDA MULTIFAMILIAR.skp (06-12).
#: INGETRAZO_INSTANCED_BACKS=0 puts them back in the consolidated passes.
INSTANCED_BACKS = os.environ.get("INGETRAZO_INSTANCED_BACKS", "1") != "0"
_INSTANCED_FIELDS = ("back_vcol", "back_tex") if INSTANCED_BACKS else ()
_PLACED_FIELDS = tuple(k for k in OVERLAY_FIELDS if k not in _INSTANCED_FIELDS)

#: The glass (translucent colour and textured runs) of an instanced
#: placement draws instanced too (``_draw_instanced_glass``), except under
#: the «Nicer» transparency quality, which orders every translucent
#: triangle of the model back to front and so needs them placed, in world
#: coordinates. ~1 GB of the copies in VIVIENDA MULTIFAMILIAR.skp (06-12).
#: INGETRAZO_INSTANCED_GLASS=0 keeps them placed always.
INSTANCED_GLASS = os.environ.get("INGETRAZO_INSTANCED_GLASS", "1") != "0"
_GLASS_FIELDS = ("tcol", "ttex")


def _has_overlay(chunk, glass: bool = False) -> bool:
    """Whether the chunk has content the consolidated passes draw for an
    instanced placement (what instanced draws itself does not count);
    ``glass``: its glass draws instanced (``_glass_inst_sync``)."""
    return any(chunk.get(k) for k in _PLACED_FIELDS
               if not (glass and k in _GLASS_FIELDS))


def _faces_may_overlay(mesh, paint) -> bool:
    """False when no face of ``mesh``, painted ``paint``, can bake into a
    translucent or back-side run: none translucent (opacity under 0.999,
    its own or the container's) and none with a painted back side. The
    bake decides on the same effective attrs; True means "bake and see".

    A mesh still deferred (a document opened with the native engine) is
    read from the document's own table of face paints, never built: the
    first frame of secador4.igz built every prototype's faces here, 4.6
    million of them, and went past 12 GB (09-12)."""
    from core.materials import effective_attrs
    from core.mesh import DeferredMesh, face_attrs
    deferred = type(mesh) is DeferredMesh
    # A deferred mesh yields each distinct set once, each a new dict: no
    # identity to tell repeats by (a freed one's id comes back).
    owns = (face_attrs(mesh) if deferred
            else (f.attrs for f in getattr(mesh, "faces", ())))
    seen: set = set()
    for own in owns:
        if not deferred:
            k = id(own)
            if k in seen:
                continue
            seen.add(k)
        at = effective_attrs(own, paint)
        try:
            if float(at.get("opacity", 1.0)) < 0.999:
                return True
        except (TypeError, ValueError):
            return True
        if isinstance(at.get("back"), dict):
            return True
    return False


def _faces_may_overlay_memo(mesh, paint) -> bool:
    """:func:`_faces_may_overlay`, kept on ``mesh`` per container paint
    while its mutation serial, face count and paint generation hold and no
    repaint is pending (``_attrs_dirty``). A mesh without a serial is asked
    every time."""
    serial = getattr(mesh, "_mut_serial", None)
    if serial is None or getattr(mesh, "_attrs_dirty", False):
        return _faces_may_overlay(mesh, paint)
    from core.mesh import DeferredMesh, face_count
    nfaces = (face_count(mesh) if type(mesh) is DeferredMesh
              else len(getattr(mesh, "faces", ())))
    key = (serial, nfaces, getattr(mesh, "_flags_gen", 0))
    msig = _material_sig(paint)
    memo = getattr(mesh, "_overlay_probe", None)
    hit = memo.get(msig) if memo is not None else None
    if hit is not None and hit[0] == key:
        return hit[1]
    ans = _faces_may_overlay(mesh, paint)
    try:
        if memo is None:
            memo = mesh._overlay_probe = {}
        memo[msig] = (key, ans)
    except AttributeError:               # a mesh with __slots__
        pass
    return ans


class InstancingMixin:
    """Instanced component drawing: placements, prototype draw entries, recorded GL passes."""

    # ---- Instanced components (P2) ------------------------------------------
    # Component instances draw from ONE static proto VBO (local coords) plus
    # a per-instance matrix buffer (divisor 1): N hedges cost one upload and
    # one draw per proto run. Instances keep their baked chunks for picks,
    # silhouettes, selection and the drag preview; only the CONSOLIDATED
    # draw excludes them. INGETRAZO_NO_INSTANCING=1 reverts to the old path.

    def _instanced_eligible(self, g) -> bool:
        if (_NO_INSTANCING or getattr(g, "xform", None) is None
                or getattr(g, "billboard", False)):
            return False
        # A placement its group's own plane cuts (#1776) draws from its
        # clipped chunk, which the shared prototype cannot be.
        cuts = getattr(self, "_group_cuts_for", None)
        if callable(cuts) and cuts(g):
            return False
        # Not the mesh open for editing, which takes the consolidated path
        # like an open top-level group. A nested group or a container, opened,
        # keeps a matrix (its parents': see Scene._bake_container_xform), but
        # everything the instanced caches trust (the proto entry, the pool's
        # box and eligibility, the recorded passes) is keyed on the placements
        # epoch, and the epoch leaves this mesh's edits out on purpose: paint,
        # new faces and moves inside it were not drawn until it was closed.
        if g.mesh is getattr(getattr(self, "scene", None), "mesh", None):
            return False
        # A MIRRORED placement turns the prototype's triangles inside out
        # for GL (front becomes back). It used to fall back to the
        # consolidated path, one baked copy per placement — «mirrors are
        # rare», until an industrial model brought 6 203 of them, 4.2
        # million faces baked one by one (issue #158). It draws instanced
        # now, in batches of its own under a clockwise front face
        # (``_front_face``).
        return self._proto_instanceable(g.mesh, _paint_of(self, g))

    def _proto_instanceable(self, mesh, paint) -> bool:
        """Whether prototype ``mesh`` baked in container ``paint`` can be
        drawn instanced: always, since 06-12. Translucent, back-side and
        glass content needs the global draw order of the consolidated
        passes, and only that part goes there, placement by placement
        (``_overlay_chunk``); the opaque rest draws instanced. Before, a
        prototype with any such content was baked whole for each placement
        — a window placed a hundred times was a hundred copies of its frame
        for the sake of its pane, and VIVIENDA MULTIFAMILIAR.skp baked 13
        million faces so."""
        return True

    def _proto_has_overlay(self, mesh, paint=None) -> bool:
        """Whether the prototype has translucent or back-side content, which
        its instanced placements add to the consolidated passes. Asked of
        the faces first: one with neither a translucent paint nor a back
        side of its own cannot make any (``array_bake._bake_arrays``), and
        baking every prototype only to learn that was ~30 s of opening a
        model of 6 500 of them. The faces' answer is kept on the mesh while
        nothing says it changed (the marks ``component_thumbs._probe``
        trusts): every edit re-asked it of every prototype, ~0.7 s an edit
        beside a model of 33 746 placements (06-12)."""
        if not _faces_may_overlay_memo(mesh, paint):
            return False
        return _has_overlay(self._proto_base_chunk(mesh, paint),
                            getattr(self, "_glass_inst_sync", False))

    def _glass_instanced_now(self) -> bool:
        """Whether the glass of instanced placements draws instanced in the
        frame to come: always, but under the «Nicer» transparency quality
        (``INSTANCED_GLASS``)."""
        if not INSTANCED_GLASS:
            return False
        style_of = getattr(self, "_effective_style", None)
        try:
            style = style_of() if style_of is not None else None
        except Exception:                # a stub viewport without a scene
            style = None
        return getattr(style, "transparency_quality", "faster") != "nicer"

    def _overlay_chunk(self, g):
        """The translucent and back-side runs of instanced placement ``g``,
        in world coordinates — the part of it the consolidated passes draw
        (the opaque rest draws instanced). Cached per placement on its
        matrix and its prototype's bake; nothing else of the placement is
        baked (no pick arrays, no opaque copy)."""
        base = self._proto_base_chunk(g.mesh, _paint_of(self, g))
        glass = getattr(self, "_glass_inst_sync", False)
        key = (base["uid"], tuple(g.xform.data()), base.get("rev"), glass)
        cache = getattr(self, "_overlay_chunks", None)
        if cache is None:
            cache = self._overlay_chunks = {}
        hit = cache.get(id(g))
        if hit is not None and hit["okey"] == key:
            return hit
        from views.viewport.chunks import placement_makers
        m = placement_makers(self, base, g.xform)
        tp32, reshade6, rekey5 = m["tp32"], m["reshade6"], m["rekey5"]
        out = {"okey": key,
               # Glass drawn instanced (``_draw_instanced_glass``): not here.
               "tcol": ({} if glass else
                        {a: reshade6(raw, tp32(raw, 6))
                         for a, raw in base.get("tcol", {}).items()}),
               "ttex": ({} if glass else
                        rekey5({k: tp32(raw, 5)
                                for k, raw in base.get("ttex", {}).items()})),
               # Drawn instanced (``_draw_instanced_backs``), not placed.
               "back_vcol": (b"" if INSTANCED_BACKS else
                             reshade6(base.get("back_vcol", b""),
                                      tp32(base.get("back_vcol", b""), 6))),
               "back_tex": ({} if INSTANCED_BACKS else
                            rekey5({k: tp32(raw, 5) for k, raw
                                    in base.get("back_tex", {}).items()})),
               "back_tcol": {k: reshade6(raw, tp32(raw, 6)) for k, raw
                             in base.get("back_tcol", {}).items()},
               "back_ttex": rekey5({k: tp32(raw, 5) for k, raw
                                    in base.get("back_ttex", {}).items()}),
               "fvcol": reshade6(base.get("fvcol", b""),
                                 tp32(base.get("fvcol", b""), 6))}
        if len(cache) > 4 * max(64, len(getattr(self, "_inst_pool", (0, ()))[1]
                                         if getattr(self, "_inst_pool", None)
                                         else ())):
            cache.clear()                  # ids of placements long gone
        cache[id(g)] = out
        return out

    def _overlay_placements(self, groups):
        """Of ``groups`` (the placements in draw order), the instanced ones
        whose prototype has translucent or back-side content, not moving —
        a moving one draws whole in the groups preview. Read from the
        instanced pool, asked once per prototype batch rather than once per
        placement: a walk over every placement on each edit was the cost
        the plant of #158 (21 406 placements) cut everywhere else."""
        import numpy as np
        pool = self._inst_pool_now()
        _k, pgroups, _lo, _hi, codes_a, protos, _m, _b = pool
        if not pgroups:
            return []
        # The pool's key leaves a repaint inside a closed prototype out (no
        # placement moved): its marks are part of the memo's key, or a face
        # of a component made see-through drew no glass (06-12).
        marks = tuple((getattr(m, "_mut_serial", None),
                       getattr(m, "_flags_gen", 0),
                       getattr(m, "_attrs_dirty", False))
                      for m, _p, _mir in protos)
        glass = getattr(self, "_glass_inst_sync", False)
        memo = getattr(self, "_overlay_flags", None)
        if (memo is not None and memo[0] is protos and memo[1] == _k
                and memo[3] == marks and memo[4] == glass):
            flags = memo[2]
        else:
            flags = np.fromiter(
                (self._proto_has_overlay(m, p) for m, p, _mir in protos),
                dtype=bool, count=len(protos))
            self._overlay_flags = (protos, _k, flags, marks, glass)
        if not flags.any():
            return []
        pv = getattr(self, "_preview_groups", None) or ()
        drawn = set(map(id, groups))
        return [pgroups[i] for i in np.flatnonzero(flags[codes_a]).tolist()
                if id(pgroups[i]) not in pv and id(pgroups[i]) in drawn]

    def _proto_base_chunk(self, mesh, paint=None):
        """The prototype's chunk in LOCAL coordinates (the same wrapper
        ``_instance_chunk`` derives from). ``paint`` is the container
        material the variant is baked in (issue #47): a painted instance
        has its own bake of the prototype, unpainted siblings share the
        plain one."""
        return self._group_chunk(_proto_wrapper(self, mesh, paint))

    def _placements_epoch(self):
        """A signature of everything the per-frame placement passes read:
        the group tree (ids, matrices, mesh mutation serials, tags), the
        layer states, the open context and the preview. Passes that used
        to key on the scene version — which every frame of a loose-mesh
        drag bumps — key on this instead, so moving a face beside 1 300
        placements no longer re-gathers, re-signs and re-syncs them all
        (~30 ms a frame on the plaza, 2026-09-14). One walk (~2 ms),
        memoised per tick (a paint or a hover) and scene version."""
        sc = self.scene
        tick = getattr(self, "_tick", 0)
        memo = getattr(self, "_epoch_memo", None)
        if memo is not None and memo[0] == (tick, _cache_ver(self)):
            return memo[1]
        # Across ticks: while the version is live (not frozen by a groups
        # preview, whose matrices move without a version bump) and none of
        # the cheap switches moved, nothing the walk reads can have changed
        # — every edit of a group goes through a command that bumps the
        # version. Orbiting a model of 21 406 placements walked them all on
        # every frame, ~55 ms (issue #158). The CONTENT version: a click
        # (a view-only bump) changes none of what the walk reads either.
        cheap = (getattr(sc, "geometry_version",
                         getattr(sc, "content_version", sc.version)),
                 id(sc.edit_group), id(sc.mesh),
                 getattr(self, "_preview_epoch", 0),
                 bool(getattr(self, "_preview_groups", None)),
                 getattr(self, "_edit_rest_mode", None),
                 bool(getattr(sc, "show_hidden_objects", False)),
                 bool(getattr(sc, "show_hidden_geometry", False)),
                 tuple((ly.name, ly.visible, ly.locked) for ly in sc.layers),
                 _layer_look_sig(sc, _paint_style(self)),
                 len(sc.groups),
                 # A group's own cut changes what its placement draws and
                 # whether it draws instanced (#1776).
                 _group_cut_sig(sc))
        # A vertex drag (``begin_verts_preview``: a face moved inside a big
        # group) freezes the version too, but moves no placement and
        # mutates no mesh until its commit, which bumps the version: what
        # the walk reads stays what it was. Treated as frozen, every hover
        # of a Move in Group 3 of the Plaza walked its ~1 000 placements
        # again (~5.7 ms a hover, 19-11).
        live = (getattr(self, "_frozen_cache_version", None) is None
                or (getattr(self, "_verts_preview", None) is not None
                    and not getattr(self, "_preview_groups", None)))
        same = getattr(self, "_epoch_same", None)
        if live and same is not None and same[0] == cheap:
            self._epoch_memo = ((tick, _cache_ver(self)), same[1])
            return same[1]
        parts: list = [id(sc.edit_group), id(sc.mesh),
                       getattr(self, "_preview_epoch", 0),
                       bool(getattr(self, "_preview_groups", None)),
                       getattr(self, "_edit_rest_mode", None),
                       # View ▸ Hidden Objects / Geometry decide which
                       # placements the pick block lists as selectable. The
                       # per-group ``hidden`` below was in the key, the two
                       # switches were not: Hide rebuilt the block without
                       # the object, and turning the view on left that
                       # block in place — the ghost was drawn and could not
                       # be clicked, only window-selected (issue #53,
                       # @pacaeiro).
                       bool(getattr(sc, "show_hidden_objects", False)),
                       bool(getattr(sc, "show_hidden_geometry", False)),
                       # Hide Similar Components drops placements too.
                       bool(getattr(sc, "hide_similar_components", False)),
                       tuple((ly.name, ly.visible, ly.locked) for ly in sc.layers),
                       # Colour by layer and each layer's colour and
                       # transparency change the paint a placement draws in.
                       _layer_look_sig(sc, _paint_style(self)),
                       # Each group's own cut (#1776).
                       _group_cut_sig(sc)]

        loose = sc.mesh

        def part(g):
            m = g.mesh
            xf = g.xform
            # The mesh open for editing IS the loose mesh: its content is
            # the version-keyed half (rebuilt per frame of a drag), not the
            # placements half — counting its serial here re-keyed every
            # cache on every drag frame (81 ms a frame instead of 56).
            serial = (getattr(m, "_mut_serial", None)
                      if m is not None and m is not loose else None)
            # ``locked`` too: the pick block lists a group as selectable or
            # not, and a padlock that did not re-key it left the group
            # movable and openable from the view.
            return (id(g), id(m), serial,
                    tuple(xf.data()) if xf is not None else None,
                    g.layer, bool(g.billboard), bool(g.hidden),
                    bool(getattr(g, "locked", False)), g.shadow_flags,
                    _material_sig(getattr(g, "material", None)))

        pv = getattr(self, "_preview_groups", None) or ()
        base = getattr(self, "_epoch_frozen_base", None)
        if (not live and pv and base is not None and base[0] == cheap
                and base[1] == parts):
            # A frozen preview (a drag): only the previewed groups can
            # move, so only their parts are made again — the walk over
            # every placement ran on every frame (21 406 of them, #158).
            # The same parts in the same order: the very same epoch.
            whole = base[2]
            for i, g in base[3]:
                whole[i] = part(g)
            epoch = hash(tuple(whole))
            self._epoch_remember(epoch, len(base[1]), list(whole), base[4],
                                 base[5])
            self._epoch_memo = ((tick, _cache_ver(self)), epoch)
            self._epoch_same = None
            return epoch
        movers: list = []
        head = len(parts)
        # The slot of the container each part sits in, counted from its
        # top-level object's own slot (-1: the top-level object itself),
        # one per part after the head: what tells
        # ``_epoch_kept_placements`` a placement's whole chain of
        # containers, since a part holds no children. Counted from the
        # top-level object, a subtree that only shifted (an object deleted
        # before it) reads the same.
        ups: list = []

        def walk(g, up=-1, top=0):
            if id(g) in pv:
                movers.append((len(parts), g))
            me = len(parts)
            if up < 0:
                top = me
            ups.append(up - top if up >= 0 else -1)
            parts.append(part(g))
            for c in (g.children or ()):
                walk(c, me, top)
        # Where each top-level object's subtree sits in ``parts``: what
        # ``_epoch_kept_tops`` compares, object by object.
        tops: list = []
        for g in sc.groups:
            start = len(parts)
            walk(g)
            tops.append((id(g), start, len(parts)))
        epoch = hash(tuple(parts))
        self._epoch_remember(epoch, head, parts, tops, ups)
        # (cheap key, the parts before the walk, every part, the movers'
        # slots, the subtrees, the containers) — what the next frozen frame
        # starts from.
        self._epoch_frozen_base = ((cheap, parts[:head], list(parts), movers,
                                    tops, ups)
                                   if not live and pv else None)
        self._epoch_memo = ((tick, _cache_ver(self)), epoch)
        self._epoch_same = (cheap, epoch) if live else None
        return epoch

    #: How many past epochs keep their parts for ``_epoch_only_matrices``.
    _EPOCH_HISTORY = 4

    def _epoch_remember(self, epoch, head, parts, tops=(), ups=None) -> None:
        """Keep the parts an epoch was made of, for the few last ones —
        with the subtree of each top-level object (``tops``) and the slot
        of each part's container (``ups``)."""
        hist = getattr(self, "_epoch_hist", None)
        if hist is None:
            from collections import OrderedDict
            hist = self._epoch_hist = OrderedDict()
        hist[epoch] = (head, parts, tops, ups)
        hist.move_to_end(epoch)
        while len(hist) > self._EPOCH_HISTORY:
            hist.popitem(last=False)

    def _epoch_only_matrices(self, old, new=None) -> bool:
        """Whether, from placements epoch ``old`` to ``new`` (the current
        one by default), only group matrices and the preview changed — the
        same groups in the same order, with the same meshes, layers, flags
        and paints — as far as the component placements go: a plain group
        (no matrix) whose mesh no placement draws may have been edited too.
        A Move picks an object up (the preview) and puts it down (one
        matrix, or a plain group's moved vertices): the per-placement
        passes that rebuilt every placement for that (~1 s each on the
        21 406 of #158) can update the rows whose matrices moved instead.
        ``False`` when unsure."""
        if new is None:
            new = self._placements_epoch()
        if old == new:
            return True
        hist = getattr(self, "_epoch_hist", None) or {}
        a, b = hist.get(old), hist.get(new)
        if a is None or b is None or a[0] != b[0] or len(a[1]) != len(b[1]):
            return False
        head = a[0]
        pa, pb = a[1], b[1]
        # The head: context, loose mesh, preview, view switches, layers;
        # the preview's two slots (2, 3) are the caller's to handle.
        for i in range(head):
            if i not in (2, 3) and pa[i] != pb[i]:
                return False
        edited = set()
        for x, y in zip(pa[head:], pb[head:]):
            if x is not y and x != y and (x[:2] != y[:2] or x[4:] != y[4:]):
                return False
            # Gaining or losing a matrix is no move: the group changes draw
            # path. A classic group made a component kept the old instanced
            # pool, which never held it, while the static pass skipped it as
            # instanced — it vanished from the view.
            if (x[3] is None) != (y[3] is None):
                return False
            if x[2] != y[2]:
                if x[3] is not None or y[3] is not None:
                    return False          # a prototype's mesh: not a move
                edited.add(x[1])
        if edited and any(y[1] in edited for y in pb[head:]
                          if y[3] is not None):
            return False
        return True

    def _epoch_kept_tops(self, old, new=None, ctx=False):
        """The ids of the top-level objects whose whole subtree — every
        placement in it, with its mesh, matrix, layer, flags and paint —
        reads the same in placements epoch ``old`` as in ``new`` (the
        current one by default), the rest of the scene (context, loose
        mesh, view switches, layers) being the same too; the preview's two
        slots are the caller's to handle, as in ``_epoch_only_matrices``.
        ``None`` when that cannot be told.

        Deleting, pasting or undoing either adds or takes away an object
        or two: the per-placement passes can keep the rows of every other
        object instead of making all 21 406 again (~2 s each way on the
        plant of #158).

        ``ctx``: for passes that read only what a placement IS (its mesh,
        matrix, box), not what the open context makes of it — a group
        opened or closed changes the context and the loose mesh, and they
        made all 21 406 rows again (~0.9 s each way). The objects with a
        placement of the loose mesh, old or new (the one being edited,
        every copy of a component being edited), are not kept; nor
        anything under Hide Similar Components, which hides by context."""
        if new is None:
            new = self._placements_epoch()
        memo = getattr(self, "_kept_tops_memo", None)
        if memo is not None and memo[0] == (old, new, ctx):
            return memo[1]
        hist = getattr(self, "_epoch_hist", None) or {}
        a, b = hist.get(old), hist.get(new)
        out = None
        free = (0, 1, 2, 3) if ctx else (2, 3)
        if (a is not None and b is not None and len(a) > 2 and len(b) > 2
                and a[0] == b[0]
                and all(i in free or a[1][i] == b[1][i]
                        for i in range(a[0]))):
            pa, pb = a[1], b[1]
            moved = a[0] > 1 and (pa[0] != pb[0] or pa[1] != pb[1])
            if moved and (a[0] <= 7 or pa[7] or pb[7]):
                self._kept_tops_memo = ((old, new, ctx), None)
                return None
            loose = {pa[1], pb[1]} if moved else ()
            was = {t: (s, e) for t, s, e in a[2]}
            kept = set()
            for t, s, e in b[2]:
                ab = was.get(t)
                if ab is None or ab[1] - ab[0] != e - s:
                    continue
                o = ab[0]
                for k in range(s, e):
                    x, y = pa[o + k - s], pb[k]
                    if x is not y and x != y:
                        break
                    if loose and y[1] in loose:
                        break
                else:
                    kept.add(t)
            out = frozenset(kept)
        self._kept_tops_memo = ((old, new, ctx), out)
        return out

    def _epoch_kept_placements(self, old, new=None):
        """``(tops, ids)``: the top-level objects whose whole subtree reads
        the same in placements epoch ``old`` as in ``new`` (the current one
        by default), and, inside the other ones, the ids of the objects —
        nested at any depth — whose own part AND the part of every
        container above them read the same, in the same containers. The
        rest of the scene (open context, loose mesh, view switches, layers)
        must be the same too; the preview's two slots are the caller's, as
        in ``_epoch_kept_tops``. ``None`` when that cannot be told.

        Such a placement draws exactly as it did: its world matrix, tag,
        hidden state and inherited paint are all read off that chain. The
        instanced pool keeps its row, so an edit inside ONE small group —
        a paint, a hide, a tag — no longer makes again the rows of every
        sibling under the same top-level object: the plaza's planting is
        one object holding 2 843 placements, and the first frame after each
        edit rebuilt them all (issue #1411).

        Not for a change of context (a group opened or closed): what a
        placement is then depends on where it sits relative to the open
        group, and ``_epoch_kept_tops(ctx=True)`` answers that, object by
        object."""
        if new is None:
            new = self._placements_epoch()
        memo = getattr(self, "_kept_place_memo", None)
        if memo is not None and memo[0] == (old, new):
            return memo[1]
        hist = getattr(self, "_epoch_hist", None) or {}
        a, b = hist.get(old), hist.get(new)
        out = None
        if (a is not None and b is not None and len(a) > 3 and len(b) > 3
                and a[3] is not None and b[3] is not None and a[0] == b[0]
                and all(i in (2, 3) or a[1][i] == b[1][i]
                        for i in range(a[0]))):
            head = a[0]
            pa, pb, ua, ub = a[1], b[1], a[3], b[3]
            was = {t: (s, e) for t, s, e in a[2]}
            whole = set()
            gone = set(was)
            changed = []
            for t, s, e in b[2]:
                ab = was.get(t)
                if (ab is not None and ab[1] - ab[0] == e - s
                        and pa[ab[0]:ab[1]] == pb[s:e]
                        and ua[ab[0] - head:ab[1] - head]
                        == ub[s - head:e - head]):
                    whole.add(t)           # list compares: no Python loop
                    gone.discard(t)
                else:
                    changed.append((s, e))
            # Where each object of the other old subtrees sat: an object
            # can only come from one of them (a kept subtree lost nothing).
            # (its slot, its top-level object's slot)
            at: dict = {}
            for t in gone:
                s0, e0 = was[t]
                for j in range(s0, e0):
                    k = pa[j][0]
                    # Twice: not to be trusted.
                    at[k] = (-1, -1) if k in at else (j, s0)
            kept = set()
            for s, e in changed:
                same = {}
                for i in range(s, e):
                    y = pb[i]
                    j, s0 = at.get(y[0], (-1, -1))
                    if j < 0:
                        continue           # new, or not to be trusted
                    x = pa[j]
                    if x is not y and x != y:
                        continue
                    rb, ra = ub[i - head], ua[j - head]
                    if rb < 0:
                        if ra >= 0:
                            continue       # taken out of a container
                    else:
                        if ra < 0:
                            continue       # put into a container
                        up_b = s + rb
                        if not same.get(up_b):
                            continue       # its container changed
                        # The same container: the new one's old slot.
                        if at[pb[up_b][0]][0] != s0 + ra:
                            continue
                    same[i] = True
                    kept.add(y[0])
            out = (frozenset(whole), frozenset(kept))
        self._kept_place_memo = ((old, new), out)
        return out

    def _refilter(self, old_epoch, old_out, source, test, old_source=None,
                  ctx=False):
        """``[g for g in source if test(g)]`` worked out only for the
        placements of objects that changed since placements epoch
        ``old_epoch``, whose answer was ``old_out``: an unchanged object's
        placements are in it exactly when they were. ``old_source``: the
        ids the old answer was taken from, when not every placement.
        ``None`` when ``_epoch_kept_tops`` cannot tell; ``ctx`` as there,
        for a ``test`` that reads what a placement is, not the context."""
        kept = self._epoch_kept_tops(old_epoch, ctx=ctx)
        if kept is None:
            return None
        was = {id(g) for g in old_out}
        top_of = self._placement_top
        if old_source is not None:
            src = set(old_source)
            return [g for g in source
                    if (id(g) in was if top_of(g) in kept and id(g) in src
                        else test(g))]
        return [g for g in source
                if (id(g) in was if top_of(g) in kept else test(g))]

    def _placement_top(self, g):
        """The id of the top-level object placement ``g`` belongs to (the
        one ``_placements`` expanded it from)."""
        tops = getattr(self, "_placement_tops", None)
        return tops.get(id(g), id(g)) if tops else id(g)

    def _placements(self):
        """``scene.groups`` with every nested placement expanded into a proxy
        group carrying its composed world matrix.

        Drawing and picking want one entry per PLACEMENT — each renders its
        own prototype through its own matrix, which is the whole point of
        keeping a component's internal sharing. The USER wants one entry per
        top-level object. The proxies bridge that: they look exactly like
        ordinary component instances, so no draw or pick path needs a special
        case, and ``owner`` maps a hit back to the group in ``scene.groups``.

        Proxies are cached per child object and mutated in place: a fresh
        object per frame would miss ``_instance_chunk``'s cache (keyed on
        ``id(group)``) and re-transform every instance's arrays every frame.
        A scene with no nested placements returns ``scene.groups`` itself."""
        groups = self.scene.groups
        ctx = self.scene.edit_group
        # The expansion only changes with the placements (their matrices
        # included, in the epoch): rebuilt twice a frame it cost ~65 ms on
        # a model of 21 406 placements (issue #158).
        epoch_of = getattr(self, "_placements_epoch", None)
        key = (epoch_of(), id(groups), len(groups)) if epoch_of else None
        memo = getattr(self, "_placements_memo", None)
        if key is not None and memo is not None and memo[0] == key:
            return memo[1]
        anidado = ctx is not None and getattr(ctx, "children", None)
        if not anidado and not any(getattr(g, "children", None) for g in groups):
            self._placements_memo = (key, groups)
            return groups                      # unchanged for flat scenes
        cache = getattr(self, "_placement_proxies", None)
        if cache is None:
            cache = self._placement_proxies = {}
        out: list = []
        seen: set = set()
        for g in groups:
            self._expand_placements(g, out, seen)
        # Proxies are pinned while a preview is running: the movers' ids are
        # what the draw passes skip on, and dropping one mid-drag would make
        # a fresh object (chunk cache miss) that the preview no longer knows.
        if len(cache) > len(seen) and not getattr(self, "_preview_groups",
                                                  None):
            tops = getattr(self, "_placement_tops", None) or {}
            real = getattr(self, "_proxy_real", None) or {}
            for k in [k for k in cache if k not in seen]:
                gone = cache.pop(k, None)
                if gone is not None:
                    tops.pop(id(gone), None)
                    real.pop(id(gone), None)
        self._placements_memo = (key, out)
        return out

    def _expand_placements(self, group, out=None, seen=None, above=None):
        """``group`` followed by its nested placements, as stable proxies.

        Used both for the whole scene (``_placements``) and for ONE group's
        subtree — a caller that used to treat a group as "its mesh" has to
        take the subtree instead, or a component drags an empty ghost while
        its children sit frozen at the old spot. ``above`` is the paint
        ``group`` sits in, when it is not a top-level object."""
        if out is None:
            out = []
        cache = getattr(self, "_placement_proxies", None)
        if cache is None:
            cache = self._placement_proxies = {}
        out.append(group)
        kids = getattr(group, "children", None)
        if not kids:
            return out
        tops = getattr(self, "_placement_tops", None)
        if tops is None:
            tops = self._placement_tops = {}
        vis, locked = self.scene._layer_state(group)
        forced = group.layer if (not vis or locked) else None

        ctx = self.scene.edit_group

        def walk(node, world, dentro=None, hidden=False, forced=forced,
                 inherited=None, paint=None, shadow_flags=group.shadow_flags):
            """``dentro`` = the first-level child of the open context this
            subtree hangs from, or ``None`` outside it. ``paint`` = the
            nearest painted container above the subtree.

            INSIDE a group its children are the first-class objects: `owner`
            points at the child, so a click selects the bench and not the
            plaza, and `context` marks them as the subject so the draw
            passes do not fade the very thing being edited. It has to work
            at ANY depth — entering a group inside a group is the whole
            point (Marco, 2026-09-11: «eso igual debe ser para grupos
            anidados»).
            """
            for child in node.children:
                m = (child.xform if world is None
                     else (world * child.xform if child.xform is not None
                           else world))
                proxy = cache.get(id(child))
                if proxy is None:
                    proxy = cache[id(child)] = Group(child.mesh,
                                                     name=child.name)
                if seen is not None:
                    seen.add(id(child))
                tops[id(proxy)] = id(group)
                proxy.mesh = child.mesh
                # A nested entity with no tag of its own inherits the
                # nearest tag above it (the .skp convention); and when a tag
                # above is hidden or locked the whole instance goes with it,
                # whatever its children are tagged — at ANY depth, not only
                # below the top-level object: a hidden group two levels down
                # left its own children on screen.
                proxy.layer = forced or child.layer or inherited or node.layer
                proxy.billboard = child.billboard
                proxy.images = child.images
                # Switches kept in ``ext`` that drawing reads (a terrain's
                # grid, core.terrain_mesh.grid_shown) go with the proxy.
                proxy.ext = getattr(child, "ext", None)
                # Hide on an object takes its whole subtree along, and a
                # hidden child stays hidden inside a visible parent.
                proxy.hidden = hidden or bool(child.hidden)
                flags = shadow_flags | child.shadow_flags
                proxy.casts_shadows = not bool(flags & 1)
                proxy.receives_shadows = not bool(flags & 2)
                # An unpainted piece wears the nearest painted container
                # above it, at any depth and whatever is open (#1101):
                # reading it off ``owner`` — the object a click selects —
                # made it follow the open group instead.
                proxy.material = getattr(child, "material", None) or paint
                if child is ctx:
                    # The group being edited, reached as a nested placement:
                    # it is the SUBJECT, not surroundings. Comparing by
                    # identity against `scene.edit_group` misses here, because
                    # what the draw list holds is this proxy.
                    proxy.owner, proxy.context = child, ctx
                elif ctx is not None and node is ctx:
                    proxy.owner, proxy.context = child, ctx
                elif dentro is not None:
                    proxy.owner, proxy.context = dentro, ctx
                else:
                    proxy.owner, proxy.context = group, None
                proxy.xform = m
                # The real group behind the proxy: what a group's own cut
                # is looked up by (#1776).
                real = getattr(self, "_proxy_real", None)
                if real is None:
                    real = self._proxy_real = {}
                real[id(proxy)] = child
                out.append(proxy)
                if child.children:
                    kid_forced = forced
                    if kid_forced is None and proxy.layer:
                        k_vis, k_locked = self.scene._layer_state(proxy)
                        if not k_vis or k_locked:
                            kid_forced = proxy.layer
                    walk(child, m,
                         child if (ctx is not None and node is ctx) else dentro,
                         proxy.hidden, kid_forced, proxy.layer, proxy.material, flags)

        walk(group, getattr(group, "xform", None), hidden=bool(group.hidden),
             paint=getattr(group, "material", None) or above)
        return out

    def prepare_drawing(self, progress=None) -> None:
        """Build the drawing data of every group and prototype now, with
        ``progress(fraction, text)`` called a few times a second — what the
        first paint would otherwise do in one go: 55 s on a model of 21 406
        placements, long enough for the desktop to call IngeTrazo «not
        responding» (Marco, 01-10, #158). Pure NumPy, no GL needed."""
        import time
        groups = self._placements()
        n = max(1, len(groups))
        from views import array_bake
        array_bake.prefetch(g.mesh for g in groups)
        from core.materials import material_sig
        painted = [(g, _paint_of(self, g)) for g in groups
                   if not getattr(g, "billboard", False)]
        array_bake.prebake(self, ((g.mesh, p, material_sig(p))
                                  for g, p in painted))
        last = time.monotonic()
        done: set = set()
        for i, g in enumerate(groups):
            if getattr(g, "billboard", False):
                continue
            try:
                if getattr(g, "xform", None) is not None:
                    key = (id(g.mesh), _material_sig(_paint_of(self, g)))
                    if key not in done:
                        done.add(key)
                        self._proto_base_chunk(g.mesh, _paint_of(self, g))
                    if not self._instanced_eligible(g):
                        self._group_chunk(g)
                else:
                    self._group_chunk(g)
            except Exception:                  # noqa: BLE001 - paint retries
                pass
            now = time.monotonic()
            if progress is not None and now - last > 0.25:
                progress(i / n, "Preparing the drawing…")
                last = now
        self._prebaked = None                # those no placement asked for

    def _placement_bbox(self, g):
        """World AABB of an instanced placement from its PROTOTYPE's local
        box and the placement matrix — eight corners, no bake. Reading it
        off ``_group_chunk(g)`` baked the whole placement to world
        coordinates only to take its box: on the model of issue #158 that
        was 21 000 baked copies of geometry the instanced pass never uses."""
        return self._placement_frame(g)[0]

    def _placement_frame(self, g, base=None, matrix_data=None):
        """``(world bbox, inverse matrix)`` of an instanced placement,
        cached per placement and keyed on its matrix and its prototype's
        bake: the silhouette pass asks for both for every placement at up
        to 12 Hz, and working them out in Python each time cost ~7 ms a
        pass on the plaza's 1 359 placements (release check, 30-09)."""
        if base is None:
            base = self._proto_base_chunk(g.mesh, _paint_of(self, g))
        m = g.xform
        key = (base.get("uid"), tuple(m.data()) if matrix_data is None else matrix_data)
        cache = getattr(self, "_placement_frames", None)
        if cache is None:
            cache = self._placement_frames = {}
        hit = cache.get(id(g))
        if hit is not None and hit[0] == key:
            return hit[1]
        bb = base.get("bbox")
        box = None
        if bb:
            (x0, y0, z0), (x1, y1, z1) = bb
            pts = [m.map(QVector3D(x, y, z))
                   for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
            box = ((min(p.x() for p in pts), min(p.y() for p in pts),
                    min(p.z() for p in pts)),
                   (max(p.x() for p in pts), max(p.y() for p in pts),
                    max(p.z() for p in pts)))
        return self._cache_placement_frame(g, m, key, box, cache)

    def _cache_placement_frame(self, g, m, key, box, cache):
        inv, ok = m.inverted()
        if len(cache) > 4 * max(64, len(getattr(self, "_inst_pool", (0, ()))[1]
                                         if getattr(self, "_inst_pool", None)
                                         else ())):
            cache.clear()                  # ids of placements long gone
        val = (box, inv if ok else None)
        cache[id(g)] = (key, val)
        return val

    def _front_face(self, mirrored: bool) -> None:
        """Clockwise front faces for a MIRRORED batch — the mirror flips the
        winding of every prototype triangle, and GL decides front and back
        (``gl_FrontFacing``, the culled back-tint pass) by winding."""
        self._gl.glFrontFace(GL_CW if mirrored else GL_CCW)

    def _gather_instanced(self):
        """Visible, eligible instances grouped by prototype mesh — computed
        once per frame (faces pass), reused by the edges pass. Instances are
        frustum-culled by their baked chunk's world AABB.

        WHICH placements are eligible changes only with the scene; only the
        frustum test is per frame. Keeping a component's internal sharing
        multiplied the candidates (89 groups -> 411 placements on Marco's
        pool) and re-deriving eligibility every frame cost 2.5 ms of pure
        Python per zoom notch against 0.4 ms before — the wheel felt heavier.
        The pool is cached per scene version and the cull is one NumPy pass
        over every box at once."""
        import numpy as np
        pv = getattr(self, "_preview_groups", None) or ()
        planes = getattr(self, "_frame_planes", None)
        # The previewed placements are masked out below, not left out of
        # the pool: it then lasts while a Move picks an object up, and when
        # it puts it down only that one's row moves (_inst_pool_moved) —
        # each was a new pool, ~0.9 s on the plant of #158. Nor does the
        # frozen preview key it: what the pool holds is the epoch's.
        pool = self._inst_pool_now()
        _k, groups, lo, hi, codes_a, protos, mats, by_code = pool
        out: dict = {}
        if not groups:
            self._frame_instanced = out
            return out
        if planes is None:
            keep = np.ones(len(groups), dtype=bool)
        else:
            # Box arrays are replaced when the placement bounds change.
            memo = getattr(self, "_inst_bounds_memo", None)
            if memo is None or memo[0] is not lo or memo[1] is not hi:
                memo = self._inst_bounds_memo = (lo, hi, self._finite_instance_bounds(lo, hi))
            bounds = memo[2]
            keep = self._cull_instance_bounds(bounds, planes)
            keep &= ~self._instances_below_a_pixel(pool)
        if pv:
            keep &= ~self._inst_pool_previewed(pool, pv)
        # One pool per (prototype, container paint): a painted instance
        # (issue #47) draws its own bake of the prototype, not the plain
        # one its siblings share — pooled by mesh alone it kept showing
        # unpainted from outside while its inside (the loose bake) was
        # painted (Marco, 2026-09-21, bench test 21).
        # The same placements in view as last frame (an orbit mostly keeps
        # them): the same batches, so the matrix buffers need no look.
        memos = getattr(self, "_inst_frame_memo", None)
        if memos is None:
            memos = self._inst_frame_memo = {}
        last = memos.get(planes is None)       # the camera's, the shadows'
        pvkey = frozenset(pv)
        if last is not None and last[3] != pvkey:
            last = None           # its batches still hold what is picked up
        if (last is not None and last[0] is pool
                and np.array_equal(last[1], keep)):
            self._frame_instanced = last[2]
            return last[2]
        if planes is not None and len(planes) == 6:
            # An orbit brings a few placements in or out of view on almost
            # every frame, and each change re-recorded the whole instanced
            # pass in Python: ~70 ms a frame close to the plant of #158,
            # 3 800 prototypes. So the batches drawn are a SUPERSET of what
            # is in view — the frustum widened, the pixel floor halved —
            # kept while what is in view stays inside them and they hold
            # no more than _INST_SUPERSET_MAX times as many placements. What is drawn beyond
            # the view is clipped; nothing on screen changes.
            if (last is not None and last[0] is pool
                    and not (keep & ~last[1]).any()
                    and int(last[1].sum()) <= self._INST_SUPERSET_MAX * int(keep.sum()) + 64):
                self._frame_instanced = last[2]
                return last[2]
            keep = self._cull_instance_bounds(
                bounds, self._widened_planes(planes, self._INST_VIEW_MARGIN))
            keep &= ~self._instances_below_a_pixel(pool, 0.5)
            if pv:
                keep &= ~self._inst_pool_previewed(pool, pv)
        # The kept placements of each pool, in placement order, the pools
        # in the order their first kept placement comes (the face-by-face
        # dict this replaces filled them so).
        kept = by_code[keep[by_code]]
        if not len(kept):
            self._frame_instanced = out
            return out
        kc = codes_a[kept]
        cuts = np.flatnonzero(np.diff(kc)) + 1
        starts = np.concatenate([[0], cuts])
        ends = np.concatenate([cuts, [len(kept)]])
        firsts = kept[starts]
        for j in np.argsort(firsts, kind="stable").tolist():
            idx = kept[starts[j]:ends[j]]
            mesh, paint, mirrored = protos[int(kc[starts[j]])]
            batch = _InstanceBatch(groups[i] for i in idx.tolist())
            batch.idx = idx
            batch.mats = mats
            batch.no_receive = any(not g.receives_shadows for g in batch)
            batch.no_cast = any(not g.casts_shadows for g in batch)
            out[(id(mesh), _material_sig(paint), mirrored)] = (
                mesh, paint, batch, mirrored)
        memos[planes is None] = (pool, keep, out, pvkey)
        self._frame_instanced = out
        return out

    def _inst_pool_now(self):
        """The instanced pool of the current placements epoch: the cached
        one, its moved rows updated (``_inst_pool_moved``), or one built
        from it."""
        key = (self._placements_epoch(), id(self.scene.mesh))
        pool = getattr(self, "_inst_pool", None)
        if pool is not None and pool[0] != key:
            moved = self._inst_pool_moved(pool, key)
            pool = self._inst_pool = (moved if moved is not None
                                      else self._inst_pool_build(key, pool))
        if pool is None or pool[0] != key:
            pool = self._inst_pool = self._inst_pool_build(key)
        return pool

    def _inst_pool_build(self, key, old=None):
        """The instanced pool for ``key``: every visible, eligible
        placement with its box, its batch (prototype, container paint,
        mirror) and its matrix. With the ``old`` pool, the rows of the
        placements ``_epoch_kept_placements`` finds unchanged — or, across
        a change of context, of the objects ``_epoch_kept_tops`` does — are
        taken from it, not worked out again: the same pool, row for row, as
        one made afresh (a Delete or a Paste beside 21 406 placements,
        #158; an edit inside one of 2 843 nested groups, #1411)."""
        import numpy as np
        kept = place = None
        if old is not None:
            both = self._epoch_kept_placements(old[0][0], key[0])
            if both is not None:
                kept, place = both
            else:
                kept = self._epoch_kept_tops(old[0][0], key[0], ctx=True)
        row = {}
        src = None
        if place:
            # A nested placement is a proxy: its part is its source
            # object's (the key ``_expand_placements`` caches it under).
            src = {id(p): k for k, p in
                   (getattr(self, "_placement_proxies", None) or {}).items()}
        if kept or place:
            _k, o_groups, o_lo, o_hi, o_codes, o_protos, o_mats, _b = old
            row = {id(g): i for i, g in enumerate(o_groups)}
            o_pk = [(id(m), _material_sig(p), mir) for m, p, mir in o_protos]
            o_live: dict = {}
        placements = self._placements()
        top_of = self._placement_top
        groups: list = []
        boxes: list = []                  # a box, or the old row's index
        codes: list = []
        protos: list = []                 # code → (mesh, paint, mirrored)
        code_of: dict = {}
        for g in placements:
            i = None
            if kept and top_of(g) in kept:
                i = row.get(id(g))
            elif place and src.get(id(g), id(g)) in place:
                i = row.get(id(g))
                # Its prototype still draws instanced? A material edited
                # in the same step can make it translucent without a new
                # mesh serial: asked once per prototype, not per placement
                # — as the whole row was, before it was kept (#1411).
                if i is not None:
                    c = int(o_codes[i])
                    live = o_live.get(c)
                    if live is None:
                        m, p, _mir = o_protos[c]
                        live = o_live[c] = self._proto_instanceable(m, p)
                    if not live:
                        i = None
            if i is not None:
                # Unchanged: the very row it had. One that had none (hidden,
                # not instanced — or a proxy made anew) is asked again below.
                pk = o_pk[int(o_codes[i])]
                c = code_of.get(pk)
                if c is None:
                    c = code_of[pk] = len(protos)
                    protos.append(o_protos[int(o_codes[i])])
                groups.append(g)
                boxes.append(i)
                codes.append(c)
                continue
            if not self.scene.entity_visible(g):
                continue
            if not self._instanced_eligible(g):
                continue
            groups.append(g)
            boxes.append(self._placement_bbox(g))
            # Which pool (prototype, container paint, mirror) it draws
            # in, and its matrix: fixed while the placements are, so
            # not worked out again per frame (#158: 21 406 placements).
            paint = _paint_of(self, g)
            mirrored = g.xform.determinant() < 0.0
            pk = (id(g.mesh), _material_sig(paint), mirrored)
            c = code_of.get(pk)
            if c is None:
                c = code_of[pk] = len(protos)
                protos.append((g.mesh, paint, mirrored))
            codes.append(c)
        n = len(groups)
        lo = np.empty((n, 3), dtype=np.float64)
        hi = np.empty((n, 3), dtype=np.float64)
        mats = np.empty((n, 16), dtype=np.float32)
        new_rows = []
        if row:
            src = np.fromiter((b if type(b) is int else -1 for b in boxes),
                              np.int64, count=n)
            old_at = np.flatnonzero(src >= 0)
            lo[old_at] = o_lo[src[old_at]]
            hi[old_at] = o_hi[src[old_at]]
            mats[old_at] = o_mats[src[old_at]]
            new_rows = np.flatnonzero(src < 0).tolist()
        else:
            new_rows = range(n)
        for j in new_rows:
            # Boxless chunks (unknown extents) always draw: give them an
            # infinite box so the vectorised test keeps them.
            b = boxes[j]
            lo[j] = b[0] if b else (-np.inf,) * 3
            hi[j] = b[1] if b else (np.inf,) * 3
            mats[j] = groups[j].xform.data()
        codes_a = np.asarray(codes, dtype=np.int64)
        by_code = np.argsort(codes_a, kind="stable")
        return (key, groups, lo, hi, codes_a, protos, mats, by_code)

    def _inst_pool_previewed(self, pool, pv):
        """Mask of the pool's placements a preview draws instead."""
        import numpy as np
        memo = getattr(self, "_inst_pv_memo", None)
        key = (pool[0], frozenset(pv))
        if memo is None or memo[0] != key or memo[1] is not pool:
            groups = pool[1]
            memo = self._inst_pv_memo = (key, pool, np.fromiter(
                (id(g) in pv for g in groups), bool, count=len(groups)))
        return memo[2]

    _MOVED_BOX_METHODS = (_placement_bbox, _placement_frame, _proto_base_chunk,
                          ChunkCacheMixin._group_chunk)

    def _moved_box_kernel(self):
        from views.viewport import Viewport

        if (type(self) is not Viewport or self.scene.edit_group is not None
                or getattr(self, "_verts_preview", None)):
            return None
        methods = (self._placement_bbox, self._placement_frame,
                   self._proto_base_chunk, self._group_chunk)
        if any(getattr(bound, "__func__", None) is not stock
               for bound, stock in zip(methods, self._MOVED_BOX_METHODS)):
            return None
        from core import _native
        return _native.qt_world_boxes()

    def _moved_box_source(self, group, prepared):
        if type(group) is not Group or type(group.xform) is not QMatrix4x4:
            return None
        owner = group.owner
        if owner is not None and type(owner) is not Group:
            return None
        paint = group.material or (owner.material if owner is not None else None)
        layer = group.layer or (owner.layer if owner is not None else None)
        if layer is not None and type(layer) is not str:
            return None
        key = (id(group.mesh), _material_sig(paint), layer)
        if key not in prepared and len(prepared) < 256:
            base = self._proto_base_chunk(group.mesh, _paint_of(self, group))
            box = base.get("bbox")
            # Round to Qt's float32 coordinates before mapping the endpoints.
            prepared[key] = ((base.get("uid"), QVector3D(*box[0]).toTuple()
                              + QVector3D(*box[1]).toTuple()) if box else None)
        return prepared.get(key)

    def _batch_moved_bounds(self, pool, moved, matrices, kernel):
        import numpy as np

        groups, codes, protos = pool[1], pool[4], pool[5]
        prepared = {}
        sources, local = [], []
        indices = moved.tolist()
        unknown = (np.nan,) * 6
        for i in indices:
            g = groups[i]
            if (g.xform.determinant() < 0.0) != protos[int(codes[i])][2]:
                return None
            source = self._moved_box_source(g, prepared)
            sources.append(source)
            local.append(source[1] if source is not None else unknown)
        boxes, supported = kernel(np.asarray(local, dtype=np.float32), matrices)
        cache = getattr(self, "_placement_frames", None)
        if cache is None:
            cache = self._placement_frames = {}
        lows, highs = [], []
        for i, source, row, valid in zip(indices, sources, boxes.tolist(), supported.tolist()):
            g = groups[i]
            if valid:
                m = g.xform
                key = (source[0], tuple(m.data()))
                hit = cache.get(id(g))
                if hit is not None and hit[0] == key:
                    box = hit[1][0]
                else:
                    box = (tuple(row[:3]), tuple(row[3:]))
                    self._cache_placement_frame(g, m, key, box, cache)
            else:
                box = self._placement_bbox(g)
            low, high = box or ((-np.inf,) * 3, (np.inf,) * 3)
            lows.append(low)
            highs.append(high)
        return lows, highs

    def _inst_pool_moved(self, pool, key):
        """The instanced pool ``pool`` brought up to ``key`` when only
        placement matrices changed in between: the rows that moved get
        their matrix and box again. ``None`` when it cannot be (anything
        else changed, or a placement turned into its mirror image, which
        draws in another batch)."""
        import numpy as np
        old = pool[0]
        if old[1:] != key[1:] or not self._epoch_only_matrices(old[0], key[0]):
            return None
        _k, groups, lo, hi, codes_a, protos, mats, by_code = pool
        if not groups:
            return (key,) + tuple(pool[1:])
        kernel = self._moved_box_kernel() if len(groups) >= 64 else None
        if kernel is not None:
            hist = getattr(self, "_epoch_hist", None) or {}
            previous, current = hist.get(old[0]), hist.get(key[0])
            if previous is None or current is None or previous[2:] != current[2:]:
                return None
            # Nested proxy matrices are composed by the live placement walk.
            self._placements()
        now = np.array([g.xform.data() for g in groups],
                       dtype=np.float32).reshape(-1, 16)
        moved = np.flatnonzero((now != mats).any(axis=1))
        lo, hi = lo.copy(), hi.copy()
        if kernel is not None and len(moved) >= 64:
            bounds = self._batch_moved_bounds(pool, moved, now[moved], kernel)
            if bounds is None:
                return None
            lo[moved], hi[moved] = bounds
            return (key, groups, lo, hi, codes_a, protos, now, by_code)
        for i in moved.tolist():
            g = groups[i]
            if (g.xform.determinant() < 0.0) != protos[int(codes_a[i])][2]:
                return None
            box = self._placement_bbox(g)
            lo[i] = box[0] if box else (-np.inf,) * 3
            hi[i] = box[1] if box else (np.inf,) * 3
        return (key, groups, lo, hi, codes_a, protos, now, by_code)

    #: How far past the view the instanced batches reach, as a fraction of
    #: its width and height, so an orbit keeps drawing the same ones
    #: (_gather_instanced).
    _INST_VIEW_MARGIN = 0.25
    #: ... and while they hold at most this many times what is in view.
    _INST_SUPERSET_MAX = 4

    @staticmethod
    def _widened_planes(planes, frac):
        """The six planes of ``_frustum_planes`` with the four sides moved
        out by ``frac`` of the view on each side — the clip test |x|, |y|
        ≤ w becomes ≤ (1 + 2·frac)·w — and no near plane (what is behind
        the eye is clipped anyway)."""
        # Each side is r3 ± row: half the sum of a pair is r3 itself.
        r3 = [(a + b) * 0.5 for a, b in zip(planes[0], planes[1])]
        k = 2.0 * frac
        out = [tuple(c + k * r for c, r in zip(pl, r3)) for pl in planes[:4]]
        out.append(planes[5])                                       # far
        return out

    @staticmethod
    def _instances_in_frustum(lo, hi, planes, margin=0.0):
        """Mask of the boxes ``lo``/``hi`` not wholly outside one of the
        frustum ``planes`` — moved ``margin`` world units outward.

        A box whose bounds are not finite is always kept: ±inf is what a
        placement with no known extent is stored as, a NaN can creep into
        a huge model's coordinates, and neither can be proven outside —
        the rule ``_bounding_spheres`` and ``_visible_spans`` already
        keep for unknown extents. Running the products on them anyway
        multiplied inf by a zero plane component (``invalid value
        encountered in multiply``, issue #952) and let the NaN comparison
        drop the box."""
        bounds = InstancingMixin._finite_instance_bounds(lo, hi)
        return InstancingMixin._cull_instance_bounds(bounds, planes, margin)

    @staticmethod
    def _finite_instance_bounds(lo, hi):
        """Prepare known box rows once for each version of the pool."""
        import numpy as np
        lo, hi = np.asarray(lo), np.asarray(hi)
        count = len(lo)
        if not count:
            return count, lo, hi, None
        finite = np.isfinite(lo) & np.isfinite(hi)
        if finite.all():
            return count, lo, hi, None
        idx = np.flatnonzero(finite.all(axis=1))
        return count, lo[idx], hi[idx], idx

    @staticmethod
    def _cull_instance_bounds(bounds, planes, margin=0.0):
        import numpy as np
        count, lo, hi, idx = bounds
        keep = np.ones(count, dtype=bool)
        if not len(lo):
            return keep
        fkeep = keep if idx is None else np.ones(len(idx), dtype=bool)
        # Same p-vertex test as ``_aabb_visible``, all boxes at once — a
        # plane at a time on the box columns (the (planes, boxes, 3) array
        # it used to build was most of a frame's gather, #158); the same
        # products and sums, in the same order.
        for pl in planes:
            nx, ny, nz, d = (float(c) for c in pl)
            if margin:
                d += margin * (nx * nx + ny * ny + nz * nz) ** 0.5
            px = hi[:, 0] if nx >= 0.0 else lo[:, 0]
            py = hi[:, 1] if ny >= 0.0 else lo[:, 1]
            pz = hi[:, 2] if nz >= 0.0 else lo[:, 2]
            fkeep &= ((px * nx + py * ny) + pz * nz) + d >= 0.0
        if idx is not None:
            keep[idx] = fkeep
        return keep

    #: An instance whose bounding sphere spans less than this many
    #: framebuffer pixels is not drawn (the camera's frame only).
    _INST_MIN_PX = 1.0

    def _instances_below_a_pixel(self, pool, scale=1.0):
        """Mask of the pool's placements whose bounding sphere comes out
        under ``_INST_MIN_PX`` (× ``scale``) framebuffer pixels across on
        this frame.

        From the whole plant of #158, 70 % of the instanced faces belonged
        to placements under a pixel — bolts and fittings a hundred metres
        off — and the GPU spent two thirds of every orbit frame on them.
        The sphere is the box's (its half diagonal), so the test only ever
        errs toward drawing; a box that reaches the eye plane always draws."""
        import numpy as np
        memo = getattr(self, "_inst_sphere_memo", None)
        if memo is None or memo[0] is not pool:
            memo = self._inst_sphere_memo = (
                pool, *self._bounding_spheres(pool[2], pool[3]))
        return self._spheres_below_a_pixel(memo[1], memo[2],
                                           self._INST_MIN_PX * scale)

    @staticmethod
    def _bounding_spheres(lo, hi):
        """Centres and radii of boxes ``lo``/``hi``; a box with an unknown
        (infinite) extent gets an infinite radius: it is never «small»."""
        import numpy as np
        with np.errstate(invalid="ignore"):
            ctr = (lo + hi) * 0.5
            rad = np.linalg.norm(hi - lo, axis=1) * 0.5
        known = np.isfinite(ctr).all(axis=1) & np.isfinite(rad)
        return np.where(known[:, None], ctr, 0.0), np.where(known, rad, np.inf)

    def _spheres_below_a_pixel(self, ctr, rad, floor=None):
        """Mask of the spheres that span under ``floor`` (by default
        ``_INST_MIN_PX``) framebuffer pixels across on this frame."""
        import numpy as np
        h = (self._export_size or self._fb_size())[1]
        m = self._np_mvp()
        # pixels per world unit at w = 1: the projection's own y scale
        sy = abs(self.camera.projection_matrix().data()[5]) * h * 0.5
        w = ctr @ m[3, :3] + m[3, 3]
        if self.camera.perspective:
            w = w - rad                         # the sphere's nearest point
        with np.errstate(invalid="ignore", divide="ignore"):
            px = 2.0 * rad * sy / np.where(w > 1e-9, w, np.nan)
        if floor is None:
            floor = self._INST_MIN_PX
        return np.isfinite(px) & (px < floor)

    def _ensure_proto_draw(self, mesh, paint=None):
        """Static draw entry of one prototype: vcol/edges/texture VBOs from
        the LOCAL base chunk, three VAOs wiring them to the shared
        per-instance matrix buffer (divisor 1), built once per proto rev —
        and per container paint (issue #47)."""
        cache = getattr(self, "_proto_draw", None)
        if cache is None:
            cache = self._proto_draw = {}
        # While the placements (and so every prototype's bake) are as they
        # were, the entry is the one already made: re-deriving the base
        # chunk's fingerprint per prototype, per pass, per frame was a large
        # part of drawing 2 722 prototypes (live profile, #158).
        ckey = (id(mesh), _material_sig(paint))
        epoch = self._placements_epoch()
        fast = getattr(self, "_proto_draw_fast", None)
        if fast is None or fast[0] != epoch:
            fast = self._proto_draw_fast = (epoch, {})
        # The epoch leaves a repaint inside a closed prototype out (no
        # placement moved): the mesh's own marks say it, or a face of a
        # component made see-through kept drawing as it was (06-12).
        marks = (getattr(mesh, "_mut_serial", None),
                 getattr(mesh, "_flags_gen", 0),
                 getattr(mesh, "_attrs_dirty", False))
        hit = fast[1].get(ckey)
        if hit is not None and hit[1] == marks and cache.get(ckey) is hit[0]:
            return hit[0]
        entry = self._ensure_proto_draw_slow(mesh, paint, cache)
        fast[1][ckey] = (entry, (getattr(mesh, "_mut_serial", None),
                                 getattr(mesh, "_flags_gen", 0),
                                 getattr(mesh, "_attrs_dirty", False)))
        return entry

    def _ensure_proto_draw_slow(self, mesh, paint, cache):
        base = self._proto_base_chunk(mesh, paint)
        key = (base["uid"], base.get("rev"))
        ckey = (id(mesh), _material_sig(paint))
        entry = cache.get(ckey)
        if entry is not None and entry["key"] == key:
            return entry
        if entry is not None:
            # The prototype changed: its GPU objects go back to the driver.
            # Replacing the entry alone kept 4 VAOs and 5 buffers alive per
            # edit of a component, for the whole session.
            self._destroy_proto_draw_entry(entry)
            # The recorded lean passes name those VAOs: replayed, they drew
            # with freed ones (a repaint keeps the frame's batches, which is
            # all a replay checks).
            self._lean_faces_rec = None
            self._lean_edges_rec = None

        def static_vbo(raw):
            vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            vbo.setUsagePattern(QOpenGLBuffer.StaticDraw)
            vbo.create()
            vbo.bind()
            vbo.allocate(raw or b"\0" * 4, max(len(raw), 4))
            vbo.release()
            return vbo

        self._program.bind()
        vcol_raw = base["vcol"]
        edges_raw = base["edges"]
        dback_raw = base.get("dback", b"")
        # textures: pos(3)+uv(2), one run per (path, shade)
        tex_parts = []
        tex_runs = []
        start = 0
        for tkey, raw in base["by_texture"].items():
            tex_parts.append(raw)
            n = len(raw) // 20
            tex_runs.append((tkey, start, n))
            start += n
        # Painted backs (opaque), drawn instanced in the back-side pass.
        bvcol_raw = base.get("back_vcol", b"") if INSTANCED_BACKS else b""
        btex_parts = []
        btex_runs = []
        bstart = 0
        if INSTANCED_BACKS:
            for tkey, raw in base.get("back_tex", {}).items():
                if not raw:
                    continue
                btex_parts.append(raw)
                n = len(raw) // 20
                btex_runs.append((tkey, bstart, n))
                bstart += n
        # Glass (translucent runs), drawn instanced by the glass passes.
        gcol_parts, gcol_runs, gstart = [], [], 0
        gtex_parts, gtex_runs, tstart = [], [], 0
        if INSTANCED_GLASS:
            for (a, fc), raw in sorted(base.get("tcol", {}).items()):
                if not raw:
                    continue
                gcol_parts.append(raw)
                n = len(raw) // 24
                gcol_runs.append((a, fc, gstart, n))
                gstart += n
            for (tkey, a, fc), raw in sorted(base.get("ttex", {}).items()):
                if not raw:
                    continue
                gtex_parts.append(raw)
                n = len(raw) // 20
                gtex_runs.append((tkey, a, fc, tstart, n))
                tstart += n
        entry = {"key": key,
                 "vcol_vbo": static_vbo(vcol_raw),
                 "vcol_count": len(vcol_raw) // 24,
                 "edges_vbo": static_vbo(edges_raw),
                 "edge_count": len(edges_raw) // 12,
                 "dback_vbo": static_vbo(dback_raw),
                 "dback_count": len(dback_raw) // 12,
                 "tex_vbo": static_vbo(b"".join(tex_parts)),
                 "tex_runs": tex_runs,
                 "bvcol_count": len(bvcol_raw) // 24,
                 "btex_runs": btex_runs,
                 "gcol_runs": gcol_runs,
                 "gtex_runs": gtex_runs}
        if gcol_parts:
            entry["gcol_vbo"] = static_vbo(b"".join(gcol_parts))
        if gtex_parts:
            entry["gtex_vbo"] = static_vbo(b"".join(gtex_parts))
        if bvcol_raw:
            entry["bvcol_vbo"] = static_vbo(bvcol_raw)
        if btex_parts:
            entry["btex_vbo"] = static_vbo(b"".join(btex_parts))
        entry.update(self._wire_proto_vaos(entry))
        # The main program stays BOUND. This is built mid-frame, from a pass
        # that is drawing with it, and releasing it here left every draw
        # call after this point without a shader: the first frame after a
        # prototype changed showed nothing from here on — the edited group,
        # its instanced neighbours, the axes, the figure. Inside a nested
        # group every edit changes a prototype, so every edit blanked the
        # group for a frame («por un segundo el grupo desaparece, pensé que
        # se había eliminado», Marco, 2026-09-11). With shadows on it never
        # showed: the shadow pass builds the entry first and rebinds its own
        # depth program afterwards.
        cache[ckey] = entry
        return entry

    def _wire_proto_vaos(self, statics) -> dict:
        """A per-instance matrix buffer and the four VAOs that draw the
        prototype's static buffers (``statics``: vcol/edges/dback/tex
        ``_vbo``) with it, divisor 1 — ``mat_sig`` empty. Program bound."""
        extra = self.context().extraFunctions()
        mat_vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        mat_vbo.setUsagePattern(QOpenGLBuffer.DynamicDraw)
        mat_vbo.create()
        mat_vbo.bind()
        mat_vbo.allocate(64)
        mat_vbo.release()

        def wire_matrix():
            # Caller keeps the VAO bound; attach the matrix columns.
            mat_vbo.bind()
            for i, loc in enumerate(self._loc_inst):
                self._program.enableAttributeArray(loc)
                self._program.setAttributeBuffer(loc, GL_FLOAT, i * 16, 4, 64)
                extra.glVertexAttribDivisor(loc, 1)
            mat_vbo.release()

        def vao(vbo, attrs, stride):
            v = QOpenGLVertexArrayObject(self)
            v.create()
            v.bind()
            vbo.bind()
            for loc, offset, size in attrs:
                self._program.enableAttributeArray(loc)
                self._program.setAttributeBuffer(loc, GL_FLOAT, offset, size,
                                                 stride)
            vbo.release()
            wire_matrix()
            v.release()
            return v
        pos = (self._loc_pos, 0, 3)
        backs = {}
        # Only a prototype with painted backs gets their VAOs.
        if statics.get("bvcol_vbo") is not None:
            backs["bvcol_vao"] = vao(statics["bvcol_vbo"],
                                     (pos, (self._loc_vcolor, 12, 3)), 24)
        if statics.get("btex_vbo") is not None:
            backs["btex_vao"] = vao(statics["btex_vbo"],
                                    (pos, (self._loc_uv, 12, 2)), 20)
        if statics.get("gcol_vbo") is not None:
            backs["gcol_vao"] = vao(statics["gcol_vbo"],
                                    (pos, (self._loc_vcolor, 12, 3)), 24)
        if statics.get("gtex_vbo") is not None:
            backs["gtex_vao"] = vao(statics["gtex_vbo"],
                                    (pos, (self._loc_uv, 12, 2)), 20)
        return {**backs, "mat_vbo": mat_vbo, "mat_sig": None,
                # vcol: pos(3)+rgb(3); edges, default-back tint: pos(3);
                # textures: pos(3)+uv(2)
                "vcol_vao": vao(statics["vcol_vbo"],
                                (pos, (self._loc_vcolor, 12, 3)), 24),
                "edges_vao": vao(statics["edges_vbo"], (pos,), 12),
                "dback_vao": vao(statics["dback_vbo"], (pos,), 12),
                "tex_vao": vao(statics["tex_vbo"],
                               (pos, (self._loc_uv, 12, 2)), 20)}

    def _proto_view(self, entry, mirrored: bool) -> dict:
        """The draw entry a batch of ``mirrored`` placements uses: the
        prototype's own, or its mirror view — the same static buffers with
        a matrix buffer and VAOs of its own, so a prototype placed both
        ways no longer refills one matrix buffer twice per pass, every
        frame (6 203 mirrored copies in #158)."""
        if not mirrored:
            return entry
        view = entry.get("mirror")
        if view is None:
            self._program.bind()
            view = dict(entry)
            view.pop("mirror", None)
            view.update(self._wire_proto_vaos(entry))
            view["mat_batch"] = None
            view["shared"] = True
            entry["mirror"] = view
        return view

    @staticmethod
    def _destroy_proto_draw_entry(entry) -> None:
        """Free one prototype draw entry's VAOs and buffers (GL context
        current) — and its mirror view's own (the static buffers are the
        entry's)."""
        mirror = entry.pop("mirror", None)
        if mirror is not None:
            for k in ("mat_vbo", "vcol_vao", "edges_vao", "dback_vao",
                      "tex_vao", "bvcol_vao", "btex_vao", "gcol_vao",
                      "gtex_vao"):
                obj = mirror.get(k)
                try:
                    obj.destroy()
                    if k.endswith("_vao"):
                        obj.deleteLater()
                except (RuntimeError, AttributeError):
                    pass
        for k, obj in entry.items():
            if k.endswith("_vao") or k.endswith("_vbo"):
                try:
                    obj.destroy()
                    if k.endswith("_vao"):
                        obj.deleteLater()      # a QObject child of the viewport
                except RuntimeError:           # already gone with the context
                    pass

    def _update_inst_matrices(self, entry, groups) -> int:
        # The placements' matrices are in the epoch: with it and the ids,
        # nothing has to read sixteen numbers per placement per pass
        # (~20 ms a frame for 21 406 placements, issue #158). A groups
        # preview moves matrices under a frozen version; the epoch is
        # walked every tick then, so it still sees them.
        epoch_of = getattr(self, "_placements_epoch", None)
        if isinstance(groups, _InstanceBatch) and epoch_of is not None:
            # A frame's pool: its pool indices say which placements, and
            # the pool holds their matrices already.
            if entry.get("mat_batch") is groups:
                return len(groups)          # this very batch is in
            import numpy as np
            sig = (epoch_of(), id(groups.mats), len(groups.idx))
            old = entry["mat_sig"]
            if (old is not None and old[0] == sig
                    and np.array_equal(old[1], groups.idx)):
                entry["mat_batch"] = groups
                return len(groups)
            raw = groups.mats[groups.idx].tobytes()
            entry["mat_vbo"].bind()
            entry["mat_vbo"].allocate(raw, len(raw))
            entry["mat_vbo"].release()
            entry["mat_sig"] = (sig, groups.idx)
            entry["mat_batch"] = groups
            return len(groups)
        if epoch_of is not None:
            sig = (epoch_of(), tuple(map(id, groups)))
        else:
            sig = tuple((id(g), tuple(g.xform.data())) for g in groups)
        if entry["mat_sig"] != sig:
            import numpy as np
            raw = np.asarray([list(g.xform.data()) for g in groups],
                             dtype=np.float32).tobytes()
            entry["mat_vbo"].bind()
            entry["mat_vbo"].allocate(raw, len(raw))
            entry["mat_vbo"].release()
            entry["mat_sig"] = sig
            entry["mat_batch"] = None
        return len(groups)

    def _instanced_batches(self, groups):
        """``[(placements, fade)]`` for one prototype, split by the edit
        context.

        The instanced path is a SEPARATE draw call, so the fade split the
        chunk buffers carry means nothing to it: while you were inside a
        group, every instanced placement kept drawing at full strength and
        the rest of the model did not dim at all («hago doble clic y lo demás
        no se atenúa», Marco, 2026-09-11 — his plaza had just become a
        container, which made its children instanced). Hiding works the same
        way: `hide` drops the surroundings instead of washing them.
        """
        if self.scene.edit_group is None:
            return [(groups, 0.0)]
        # A frame's pool batch is kept while the view keeps its placements
        # (_gather_instanced), and the faces, edges and outline passes each
        # split it again: four tests per placement per pass, ~6-9 ms of
        # every camera frame inside a group of the plaza (3 800
        # placements). A kept batch keeps which of its placements are the
        # surroundings, as bytes, while the placements, the context and
        # the scene are the same; the lists are made from them each time,
        # as before (lists kept alive with the batches handed the garbage
        # collector the whole model to walk on leaving the group).
        if isinstance(groups, _InstanceBatch):
            sc = self.scene
            key = (self._placements_epoch(), id(sc.edit_group), sc.version)
            memo = getattr(groups, "split", None)
            if memo is None or memo[0] != key:
                flags = bytes(bool(self._draws_in_edit_context(g))
                              for g in groups)
                memo = groups.split = (key, flags,
                                       flags.translate(_FLIP_FLAGS))
            fuera = list(_compress(groups, memo[1]))
            dentro = list(_compress(groups, memo[2]))
        else:
            fuera = [g for g in groups if self._draws_in_edit_context(g)]
            dentro = [g for g in groups if not self._draws_in_edit_context(g)]
        if self._edit_rest_mode == "hide":
            return [(dentro, 0.0)]
        if self._edit_rest_mode != "fade":
            return [(groups, 0.0)]
        fade = float(getattr(self, "_edit_rest_fade_strength",
                             EDIT_REST_FADE))
        return [(fuera, fade), (dentro, 0.0)]

    def _draw_instanced_faces_lean(self, by_proto, mode, extra) -> None:
        """The instanced faces pass of the shaded and textured styles: the
        very draws of the general loop below, in the same order, but each
        piece of GL state set only when it changes — on a plant of 2 000
        prototypes the per-batch uniform/cull/bind churn WAS the frame
        (#158). The calls are recorded; the next frame with the same
        batches (an orbit mostly keeps them) replays the list as is."""
        prog = self._program
        gl = self._gl
        # Hand the frame's work so far to the driver first. Fed thousands
        # of draws back to back, Mesa's Intel driver let an edge pixel
        # beside a face come out either way from one frame to the next
        # (1 pixel in ~7 frames on the plant of #158); the general loop's
        # pace hid it, and a flush here — which does not wait for the GPU —
        # makes every frame the same as that loop's.
        gl.glFlush()
        back_rgb = effective_back_color(
            self._view_style(), self.scene)
        # The content version too: a repaint inside a closed prototype
        # keeps the frame's batches (all a replay checks) while its entry
        # must be remade — replayed, the tape drew it as it was (06-12).
        key = (mode, tuple(back_rgb), id(getattr(self, "_tex_cache", None)),
               id(self._program), self.edit_rest_fade, _content_ver(self))
        rec = getattr(self, "_lean_faces_rec", None)
        if (rec is not None and rec[0] == key and rec[1] is by_proto
                and all(e.get("mat_batch") is b for e, b in rec[2])):
            rec[3].replay(self._gl_replay())
            return
        tape = _GlTape()
        pairs: list = []
        back_vec = QVector4D(back_rgb[0], back_rgb[1], back_rgb[2], 1.0)
        # What the general loop never relies on is unknown on entry (None:
        # the first use sets it); the cull and textures switches are off
        # between passes, as that loop assumes too.
        state = {"fade": None, "vcol": None, "back": False, "cull": False,
                 "front": None, "tex": 0, "shade": None, "cut": None}

        def need(key_, value, apply):
            if state[key_] != value:
                apply(value)
                state[key_] = value

        def set_vcol(v):
            tape.uniform_i(prog, self._loc_use_vcolor, v)

        def set_cull(on):
            if on:
                tape.gl(gl.glEnable, tape.ENABLE, GL_CULL_FACE)
                tape.gl(gl.glCullFace, tape.CULL, GL_FRONT)
            else:
                tape.gl(gl.glDisable, tape.DISABLE, GL_CULL_FACE)

        def set_shade(v):
            tape.uniform_f(prog, self._loc_shade, float(v))

        def set_tex(v):
            tape.uniform_i(prog, self._loc_use_tex, v)

        def set_cut(v):
            tape.uniform_i(prog, self._loc_hard_cutout, v)
            # The foliage mark for the ambient occlusion (see _set_cutout).
            tape.stencil_func(gl.glStencilFunc, GL_ALWAYS,
                              AO_FOLIAGE_BIT if v else 0, 0xFF)

        def set_front(mirrored):
            tape.gl(gl.glFrontFace, tape.FRONT, GL_CW if mirrored else GL_CCW)

        def set_fade(v):
            tape.uniform_f(prog, self._loc_fade, v)

        def set_color(r, g, b):
            # _set_color: the colour, and the back kept in step.
            v = QVector4D(r, g, b, 1.0)
            tape.uniform_4f(prog, self._loc_color, v)
            tape.uniform_4f(prog, self._loc_back_color, v)
        bound = None
        back_tint = not _NO_BACK_TINT
        cacheable = True
        draw = extra.glDrawArraysInstanced
        for mesh, paint, groups, mirrored in by_proto.values():
            entry = self._proto_view(self._ensure_proto_draw(mesh, paint),
                                     mirrored)
            need("front", mirrored, set_front)
            for lote, fade in self._instanced_batches(groups):
                if not lote:
                    continue
                n = self._update_inst_matrices(entry, lote)
                if entry.get("mat_batch") is lote:
                    pairs.append((entry, lote))
                else:
                    cacheable = False          # an edit-context split
                need("fade", fade, set_fade)
                if entry["vcol_count"]:
                    need("cull", False, set_cull)
                    need("vcol", 1, set_vcol)
                    if not state["back"]:
                        tape.uniform_4f(prog, self._loc_back_color, back_vec)
                        state["back"] = True
                    bound = entry["vcol_vao"]
                    tape.bind_vao(bound)
                    tape.draw(draw, GL_TRIANGLES, 0, entry["vcol_count"], n)
                if entry["tex_runs"]:
                    need("cull", False, set_cull)
                    need("vcol", 0, set_vcol)
                    bound = entry["tex_vao"]
                    tape.bind_vao(bound)
                    if mode == "shaded":
                        for (path, shade), s0, cnt in entry["tex_runs"]:
                            r, g, b = self._texture_avg_color(path)
                            need("shade", float(shade), set_shade)
                            set_color(r, g, b)
                            state["back"] = False
                            tape.draw(draw, GL_TRIANGLES, s0, cnt, n)
                    else:
                        need("tex", 1, set_tex)
                        for (path, shade), s0, cnt in entry["tex_runs"]:
                            tex = self._get_texture(path)
                            if tex is None:
                                continue
                            need("shade", float(shade), set_shade)
                            need("cut", 1 if getattr(tex, "_cutout", False)
                                 else 0, set_cut)
                            tape.tex_bind(tex, 0)
                            tape.draw(draw, GL_TRIANGLES, s0, cnt, n)
                            tape.tex_release(tex, 0)
                        need("cut", 0, set_cut)
                        need("tex", 0, set_tex)
                    need("shade", 1.0, set_shade)
                if entry.get("dback_count") and back_tint:
                    need("cull", True, set_cull)
                    need("vcol", 0, set_vcol)
                    bound = entry["dback_vao"]
                    tape.bind_vao(bound)
                    tape.draw(draw, GL_TRIANGLES, 0, entry["dback_count"], n)
        if bound is not None:
            tape.release_vao(bound)
        need("cull", False, set_cull)
        if state["vcol"] is not None:
            need("vcol", 0, set_vcol)
        if state["shade"] is not None:
            need("shade", 1.0, set_shade)
        if state["front"] is not None:
            need("front", False, set_front)
        self._lean_faces_rec = ((key, by_proto, pairs, tape) if cacheable
                                else None)

    def _draw_face_material_runs(self, mode, style, sorted_triangles=False) -> None:
        """Draw translucent material buffers sorted, opaque, or in flat styles."""
        from core.transparency import transparency_draws
        if mode == "wireframe" or not self._face_transparency_runs:
            return
        flat = mode in ("hidden_line", "monochrome")
        opaque = not style.material_transparency or flat
        xray = xray_enabled(style) and mode != "wireframe"
        eye, forward = self.camera.eye().toTuple(), self.camera.forward().toTuple()
        key = (eye, forward, sorted_triangles)
        if key != self._transparency_order_key:
            self._transparency_order_key = key
            self._transparency_order = transparency_draws(
                self._face_transparency_runs, eye, forward, sorted_triangles)
        self._gl.glDepthMask(GL_TRUE if opaque and not xray else GL_FALSE)
        self._gl.glEnable(GL_POLYGON_OFFSET_FILL)
        self._gl.glPolygonOffset(1.0, 1.0)
        try:
            for run, first, count in self._transparency_order:
                alpha = 1.0 if opaque else run.opacity
                textured = run.path is not None and mode in ("textures", "xray")
                tex = self._get_texture(run.path) if textured else None
                if textured and tex is None:
                    continue
                self._program.setUniformValue1f(self._loc_opacity, alpha)
                self._program.setUniformValue(self._loc_use_tex, int(textured))
                self._program.setUniformValue(self._loc_use_vcolor, int(run.path is None and not flat))
                self._program.setUniformValue1f(self._loc_shade, run.shade)
                if flat or (run.path is not None and not textured):
                    rgb = (style.front_color if flat else
                           tuple(c * run.shade for c in self._texture_avg_color(run.path)))
                    # The average colour carries the run's shade, which the
                    # style's own lighting undoes (#606).
                    self._program.setUniformValue(self._loc_color_baked,
                                                  int(not flat))
                    self._set_color(*rgb, alpha)
                    if mode == "monochrome":
                        self._set_back_face_color()
                    else:
                        self._program.setUniformValue(self._loc_back_color, QVector4D(*rgb, alpha))
                if flat or run.side == "both":
                    self._gl.glDisable(GL_CULL_FACE)
                else:
                    self._gl.glEnable(GL_CULL_FACE)
                    self._gl.glCullFace(GL_BACK if run.side == "front" else GL_FRONT)
                vao = self._tex_faces_vao if run.path is not None else self._faces_vao
                vao.bind()
                if tex is not None:
                    tex.bind(0)
                self._gl.glDrawArrays(GL_TRIANGLES, first, count)
                if tex is not None:
                    tex.release(0)
                vao.release()
        finally:
            self._gl.glDisable(GL_CULL_FACE)
            self._gl.glDisable(GL_POLYGON_OFFSET_FILL)
            self._gl.glDepthMask(GL_FALSE if xray else GL_TRUE)
            self._program.setUniformValue(self._loc_use_tex, 0)
            self._program.setUniformValue(self._loc_use_vcolor, 0)
            self._program.setUniformValue1f(self._loc_opacity, 1.0)
            self._program.setUniformValue1f(self._loc_shade, 1.0)
            self._program.setUniformValue(self._loc_color_baked, 0)
            self._set_back_face_color()

    def _split_receivers(self, by_proto, overrides) -> tuple:
        """``(regular, rest)``: the pools the lean pass draws, and those with
        an object that takes no shadow (#1597) while shadows are on. The same
        dicts for the same frame's batches: the lean pass replays its last
        recording only for the very dict it was made from, and a new one each
        frame had it record every draw again."""
        if not overrides or not any(row[2].no_receive
                                    for row in by_proto.values()):
            return by_proto, {}
        last = getattr(self, "_receivers_split", None)
        if last is None or last[0] is not by_proto:
            regular = {k: r for k, r in by_proto.items()
                       if not r[2].no_receive}
            rest = {k: r for k, r in by_proto.items() if k not in regular}
            last = self._receivers_split = (by_proto, regular, rest)
        return last[1], last[2]

    def _draw_instanced_faces(self, mode, style) -> None:
        by_proto = self._gather_instanced()
        if not by_proto or mode == "wireframe":
            return
        extra = self.context().extraFunctions()
        self._gl.glEnable(GL_POLYGON_OFFSET_FILL)
        self._gl.glPolygonOffset(1.0, 1.0)
        xray = xray_enabled(style)
        if xray:
            self._gl.glDepthMask(GL_FALSE)
        # The prototype's tones were baked for ITS orientation (#482).
        self._program.setUniformValue(self._loc_reshade, 1)
        receiving_overrides = getattr(self, "_frame_shadow", None) is not None
        if mode in ("shaded", "textures") and _lean_instanced() and not xray:
            regular, by_proto = self._split_receivers(by_proto,
                                                      receiving_overrides)
            self._draw_instanced_faces_lean(regular, mode, extra)
        for mesh, paint, groups, mirrored in by_proto.values():
            entry = self._proto_view(self._ensure_proto_draw(mesh, paint),
                                     mirrored)
            self._front_face(mirrored)
            batches = self._instanced_batches(groups)
            if receiving_overrides and groups.no_receive:
                batches = [(part, fade, disabled)
                           for lote, fade in batches
                           for disabled in (False, True)
                           if (part := [g for g in lote if g.receives_shadows != disabled])]
            else:
                batches = [(lote, fade, False) for lote, fade in batches if lote]
            for lote, fade, disabled in batches:
                self._program.setUniformValue(self._loc_instance_no_receive, int(disabled))
                n = self._update_inst_matrices(entry, lote)
                self._program.setUniformValue1f(self._loc_fade, fade)
                if entry["vcol_count"]:
                    if mode in ("hidden_line", "monochrome"):
                        self._program.setUniformValue(self._loc_use_vcolor, 0)
                        fr = style.front_color
                        self._set_color(fr[0], fr[1], fr[2], 1.0)
                        if mode == "hidden_line":
                            self._program.setUniformValue(
                                self._loc_back_color,
                                QVector4D(fr[0], fr[1], fr[2], 1.0))
                        else:
                            self._set_back_face_color()
                    else:
                        self._program.setUniformValue(self._loc_use_vcolor, 1)
                        self._set_back_face_color()
                    entry["vcol_vao"].bind()
                    extra.glDrawArraysInstanced(
                        GL_TRIANGLES, 0, entry["vcol_count"], n)
                    entry["vcol_vao"].release()
                    self._program.setUniformValue(self._loc_use_vcolor, 0)
                if entry["tex_runs"]:
                    if mode in ("hidden_line", "monochrome"):
                        fr = style.front_color
                        self._set_color(fr[0], fr[1], fr[2], 1.0)
                        entry["tex_vao"].bind()
                        for _tk, s0, cnt in entry["tex_runs"]:
                            extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                        entry["tex_vao"].release()
                    elif mode == "shaded":
                        entry["tex_vao"].bind()
                        for (path, shade), s0, cnt in entry["tex_runs"]:
                            r, g, b = self._texture_avg_color(path)
                            self._program.setUniformValue1f(
                                self._loc_shade, float(shade))
                            self._set_color(r, g, b, 1.0)
                            extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                        entry["tex_vao"].release()
                        self._program.setUniformValue1f(self._loc_shade, 1.0)
                    else:            # textures / xray
                        self._program.setUniformValue(self._loc_use_tex, 1)
                        entry["tex_vao"].bind()
                        for (path, shade), s0, cnt in entry["tex_runs"]:
                            tex = self._get_texture(path)
                            if tex is None:
                                continue
                            self._program.setUniformValue1f(
                                self._loc_shade, float(shade))
                            self._set_cutout(getattr(tex, "_cutout", False))
                            tex.bind(0)
                            extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                            tex.release(0)
                        entry["tex_vao"].release()
                        self._set_cutout(False)
                        self._program.setUniformValue1f(self._loc_shade, 1.0)
                        self._program.setUniformValue(self._loc_use_tex, 0)
                if (entry.get("dback_count") and not _NO_BACK_TINT
                        and mode in ("textures", "shaded") and not xray):
                    # The default back, as the consolidated pass draws it.
                    self._gl.glEnable(GL_CULL_FACE)
                    self._gl.glCullFace(GL_FRONT)
                    self._program.setUniformValue(self._loc_use_vcolor, 0)
                    entry["dback_vao"].bind()
                    extra.glDrawArraysInstanced(
                        GL_TRIANGLES, 0, entry["dback_count"], n)
                    entry["dback_vao"].release()
                    self._gl.glDisable(GL_CULL_FACE)
        self._front_face(False)
        self._program.setUniformValue(self._loc_instance_no_receive, 0)
        self._program.setUniformValue(self._loc_reshade, 0)
        self._program.setUniformValue1f(self._loc_fade, 0.0)
        if xray:
            self._program.setUniformValue1f(self._loc_opacity, 1.0)
            self._gl.glDepthMask(GL_FALSE)
        self._gl.glDisable(GL_POLYGON_OFFSET_FILL)

    def _draw_instanced_backs(self, mode, xray) -> None:
        """The painted backs of the instanced placements (``INSTANCED_BACKS``),
        drawn as the consolidated back-side pass draws its own: front faces
        culled, no polygon offset (they win the depth test over the front
        copy from behind), colour per vertex or the texture, re-shaded for
        each placement's turn (#482). Opaque and depth-tested, so the order
        the placements come in changes nothing."""
        if not INSTANCED_BACKS or mode not in ("textures", "shaded", "xray"):
            return
        by_proto = getattr(self, "_frame_instanced", None)
        if not by_proto:
            return
        # The entries the faces pass of this frame made, read as they are:
        # made or remade here, mid-frame, a prototype's VAOs went back to
        # the driver under the recorded lean pass that still drew with them
        # (a copy stretched to the origin in a view drawn cold, 06-12).
        made = getattr(self, "_proto_draw", None) or {}
        extra = None
        for mesh, paint, groups, mirrored in by_proto.values():
            own = made.get((id(mesh), _material_sig(paint)))
            if own is None or (not own.get("bvcol_count")
                               and not own.get("btex_runs")):
                continue
            entry = self._proto_view(own, mirrored)
            if extra is None:
                extra = self.context().extraFunctions()
                if xray:
                    self._gl.glDepthMask(GL_FALSE)
                self._gl.glEnable(GL_CULL_FACE)
                self._gl.glCullFace(GL_FRONT)
                self._program.setUniformValue(self._loc_reshade, 1)
            self._front_face(mirrored)
            for lote, fade in self._instanced_batches(groups):
                if not lote:
                    continue
                n = self._update_inst_matrices(entry, lote)
                self._program.setUniformValue1f(self._loc_fade, fade)
                if entry.get("bvcol_count"):
                    self._program.setUniformValue(self._loc_use_vcolor, 1)
                    entry["bvcol_vao"].bind()
                    extra.glDrawArraysInstanced(
                        GL_TRIANGLES, 0, entry["bvcol_count"], n)
                    entry["bvcol_vao"].release()
                    self._program.setUniformValue(self._loc_use_vcolor, 0)
                if entry.get("btex_runs"):
                    self._program.setUniformValue(self._loc_use_tex, 1)
                    entry["btex_vao"].bind()
                    for (path, shade), s0, cnt in entry["btex_runs"]:
                        tex = self._get_texture(path)
                        if tex is None:
                            continue
                        self._program.setUniformValue1f(self._loc_shade,
                                                        float(shade))
                        self._set_cutout(getattr(tex, "_cutout", False))
                        tex.bind(0)
                        extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                        tex.release(0)
                    entry["btex_vao"].release()
                    self._set_cutout(False)
                    self._program.setUniformValue1f(self._loc_shade, 1.0)
                    self._program.setUniformValue(self._loc_use_tex, 0)
        if extra is None:
            return
        self._front_face(False)
        self._program.setUniformValue(self._loc_reshade, 0)
        self._program.setUniformValue1f(self._loc_fade, 0.0)
        self._gl.glDisable(GL_CULL_FACE)
        if xray:
            self._program.setUniformValue1f(self._loc_opacity, 1.0)
            self._gl.glDepthMask(GL_FALSE)

    def _instanced_glass_items(self):
        """``[(entry, groups, mirrored)]`` of this frame's instanced
        prototypes that have glass, when it draws instanced
        (``_glass_inst_sync``). Reads the entries the faces pass made,
        never makes one (see ``_draw_instanced_backs``)."""
        if not getattr(self, "_glass_inst_sync", False):
            return []
        by_proto = getattr(self, "_frame_instanced", None)
        if not by_proto:
            return []
        made = getattr(self, "_proto_draw", None) or {}
        out = []
        for mesh, paint, groups, mirrored in by_proto.values():
            own = made.get((id(mesh), _material_sig(paint)))
            if own is None or (not own.get("gcol_runs")
                               and not own.get("gtex_runs")):
                continue
            out.append((self._proto_view(own, mirrored), groups, mirrored))
        return out

    def _draw_instanced_glass(self, mode, style, fast: bool) -> None:
        """The glass of the instanced placements, drawn instanced after
        the consolidated glass and the same way, run for run: ``fast`` as
        the textures / X-ray / monochrome pass draws ``_tcol_runs`` and
        ``_ttex_runs``, else as ``_draw_face_material_runs`` draws its runs
        (shaded; and opaque and flat with the transparency off or in
        hidden line). Re-shaded for each copy's turn (#482); a mirrored
        batch winds clockwise, so «front only» culls the right side."""
        items = self._instanced_glass_items()
        if not items or mode == "wireframe":
            return
        extra = self.context().extraFunctions()
        gl = self._gl
        xray = xray_enabled(style)
        if fast:
            from core.style import MONOCHROME_GLASS_RGB
            flat_rgb = MONOCHROME_GLASS_RGB if mode == "monochrome" else None
            flat = flat_rgb is not None
            opaque = False
            gl.glDepthMask(GL_FALSE)
        else:
            flat = mode in ("hidden_line", "monochrome")
            opaque = not style.material_transparency or flat
            flat_rgb = tuple(style.front_color) if flat else None
            gl.glDepthMask(GL_TRUE if opaque and not xray else GL_FALSE)
        gl.glEnable(GL_POLYGON_OFFSET_FILL)
        gl.glPolygonOffset(1.0, 1.0)
        prog = self._program
        prog.setUniformValue(self._loc_reshade, 1)

        def cull(side_front):
            if side_front and not (flat and not fast):
                gl.glEnable(GL_CULL_FACE)
                gl.glCullFace(GL_BACK)
            else:
                gl.glDisable(GL_CULL_FACE)

        def flat_colour(rgb, alpha, baked):
            prog.setUniformValue(self._loc_color_baked, int(baked))
            self._set_color(rgb[0], rgb[1], rgb[2], alpha)
            if fast:
                return
            if mode == "monochrome":
                self._set_back_face_color()
            else:
                prog.setUniformValue(self._loc_back_color,
                                     QVector4D(rgb[0], rgb[1], rgb[2], alpha))

        try:
            for entry, groups, mirrored in items:
                self._front_face(mirrored)
                for lote, fade in self._instanced_batches(groups):
                    if not lote:
                        continue
                    n = self._update_inst_matrices(entry, lote)
                    prog.setUniformValue1f(self._loc_fade, fade)
                    if entry.get("gcol_runs"):
                        prog.setUniformValue(self._loc_use_tex, 0)
                        prog.setUniformValue(self._loc_use_vcolor,
                                             0 if flat else 1)
                        prog.setUniformValue1f(self._loc_shade, 1.0)
                        entry["gcol_vao"].bind()
                        for a, fc, s0, cnt in entry["gcol_runs"]:
                            alpha = 1.0 if opaque else float(a)
                            prog.setUniformValue1f(self._loc_opacity, alpha)
                            if flat:
                                flat_colour(flat_rgb, alpha, False)
                            cull(fc)
                            extra.glDrawArraysInstanced(GL_TRIANGLES, s0,
                                                        cnt, n)
                        entry["gcol_vao"].release()
                        prog.setUniformValue(self._loc_use_vcolor, 0)
                    if entry.get("gtex_runs"):
                        prog.setUniformValue(self._loc_use_vcolor, 0)
                        entry["gtex_vao"].bind()
                        for (path, shade), a, fc, s0, cnt in entry["gtex_runs"]:
                            alpha = 1.0 if opaque else float(a)
                            if fast:
                                textured = not flat
                            else:
                                textured = mode in ("textures", "xray")
                            tex = self._get_texture(path) if textured else None
                            if textured and tex is None:
                                continue
                            prog.setUniformValue1f(self._loc_opacity, alpha)
                            prog.setUniformValue(self._loc_use_tex,
                                                 int(textured))
                            prog.setUniformValue1f(
                                self._loc_shade,
                                1.0 if (fast and flat) else float(shade))
                            if flat:
                                flat_colour(flat_rgb, alpha, False)
                            elif not textured:
                                # The texture's average, its shade carried
                                # (the style's own light undoes it, #606).
                                r, g, b = self._texture_avg_color(path)
                                flat_colour((r * shade, g * shade, b * shade),
                                            alpha, True)
                            cull(fc)
                            if tex is not None:
                                tex.bind(0)
                            extra.glDrawArraysInstanced(GL_TRIANGLES, s0,
                                                        cnt, n)
                            if tex is not None:
                                tex.release(0)
                        entry["gtex_vao"].release()
                        prog.setUniformValue(self._loc_use_tex, 0)
        finally:
            self._front_face(False)
            gl.glDisable(GL_CULL_FACE)
            gl.glDisable(GL_POLYGON_OFFSET_FILL)
            gl.glDepthMask(GL_FALSE if xray else GL_TRUE)
            prog.setUniformValue(self._loc_reshade, 0)
            prog.setUniformValue1f(self._loc_fade, 0.0)
            prog.setUniformValue(self._loc_use_tex, 0)
            prog.setUniformValue(self._loc_use_vcolor, 0)
            prog.setUniformValue1f(self._loc_opacity, 1.0)
            prog.setUniformValue1f(self._loc_shade, 1.0)
            prog.setUniformValue(self._loc_color_baked, 0)
            self._set_back_face_color()

    def _draw_instanced_raw(self) -> None:
        """Geometry-only instanced draw — the section-fill stencil pass."""
        by_proto = getattr(self, "_frame_instanced", None)
        if not by_proto:
            return
        extra = self.context().extraFunctions()
        for mesh, paint, groups, mirrored in by_proto.values():
            entry = self._proto_view(self._ensure_proto_draw(mesh, paint),
                                     mirrored)
            n = self._update_inst_matrices(entry, groups)
            if entry["vcol_count"]:
                entry["vcol_vao"].bind()
                extra.glDrawArraysInstanced(
                    GL_TRIANGLES, 0, entry["vcol_count"], n)
                entry["vcol_vao"].release()
            if entry["tex_runs"]:
                entry["tex_vao"].bind()
                for _tk, s0, cnt in entry["tex_runs"]:
                    extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                entry["tex_vao"].release()
            # The consolidated depth pass draws the whole textured buffer,
            # its translucent runs too: the instanced textured glass as well.
            if (getattr(self, "_glass_inst_sync", False)
                    and entry.get("gtex_runs")):
                entry["gtex_vao"].bind()
                for _tk, _a, _fc, s0, cnt in entry["gtex_runs"]:
                    extra.glDrawArraysInstanced(GL_TRIANGLES, s0, cnt, n)
                entry["gtex_vao"].release()

    def _draw_back_edges(self, color, w: int, h: int) -> None:
        """Back Edges (K, issue #234): the edges a face hides, dashed, over
        the opaque model — where a bar or a frame member continues behind
        a face in a shop drawing. The faces already wrote their depth
        (pushed back by the polygon offset, so an edge lying ON a face is
        not «behind» it): what fails that test is drawn with GL_GREATER and
        a dash measured along each line, without writing depth."""
        dpr = max(1.0, float(self.devicePixelRatioF()))
        self._program.setUniformValue(self._loc_viewport_px,
                                      QVector2D(float(w), float(h)))
        self._program.setUniformValue1f(self._loc_dash_px, 4.0 * dpr)
        self._program.setUniformValue(self._loc_stipple, 4)
        self._gl.glDepthFunc(GL_GREATER)
        self._gl.glDepthMask(GL_FALSE)
        self._set_color(*color, 1.0)
        if self._edges_count > 0:
            self._edges_vao.bind()
            for _vs, _vc in getattr(self, "_frame_edge_spans",
                                    ((0, self._edges_count),)):
                self._gl.glDrawArrays(GL_LINES, _vs, _vc)
            self._edges_vao.release()
        self._draw_instanced_edges()
        self._draw_turning_edges()
        self._gl.glDepthFunc(GL_LEQUAL)
        self._gl.glDepthMask(GL_TRUE)
        self._program.setUniformValue(self._loc_stipple, 0)

    def _xray_face_depth(self) -> None:
        """Write every face's depth and no colour — X-ray's translucent
        face pass leaves the depth buffer without them. Same polygon offset
        as the faces, so an edge lying ON a face still counts as in front."""
        self._gl.glColorMask(False, False, False, False)
        self._gl.glEnable(GL_POLYGON_OFFSET_FILL)
        self._gl.glPolygonOffset(1.0, 1.0)
        if self._faces_count > 0:
            self._faces_vao.bind()
            self._gl.glDrawArrays(GL_TRIANGLES, 0, self._faces_count)
            self._faces_vao.release()
        if self._tex_faces_count > 0:
            self._tex_faces_vao.bind()
            self._gl.glDrawArrays(GL_TRIANGLES, 0, self._tex_faces_count)
            self._tex_faces_vao.release()
        self._draw_instanced_raw()
        self._gl.glDisable(GL_POLYGON_OFFSET_FILL)
        self._gl.glColorMask(True, True, True, True)

    def _draw_instanced_edges_lean(self, by_proto, extra) -> None:
        """:meth:`_draw_instanced_edges`'s draws, the fade set only when it
        changes, recorded and replayed while the batches stay (see
        :meth:`_draw_instanced_faces_lean`)."""
        prog = self._program
        key = (id(self._program), self.edit_rest_fade, _content_ver(self))
        rec = getattr(self, "_lean_edges_rec", None)
        if (rec is not None and rec[0] == key and rec[1] is by_proto
                and all(e.get("mat_batch") is b for e, b in rec[2])):
            rec[3].replay(self._gl_replay())
            return
        tape = _GlTape()
        pairs: list = []
        cacheable = True
        fade_now = None
        bound = None
        draw = extra.glDrawArraysInstanced
        for mesh, paint, groups, mirrored in by_proto.values():
            entry = self._proto_view(self._ensure_proto_draw(mesh, paint),
                                     mirrored)
            if not entry["edge_count"]:
                continue
            for lote, fade in self._instanced_batches(groups):
                if not lote:
                    continue
                n = self._update_inst_matrices(entry, lote)
                if entry.get("mat_batch") is lote:
                    pairs.append((entry, lote))
                else:
                    cacheable = False
                if fade != fade_now:
                    tape.uniform_f(prog, self._loc_fade, fade)
                    fade_now = fade
                bound = entry["edges_vao"]
                tape.bind_vao(bound)
                tape.draw(draw, GL_LINES, 0, entry["edge_count"], n)
        if bound is not None:
            tape.release_vao(bound)
        tape.uniform_f(prog, self._loc_fade, 0.0)
        self._lean_edges_rec = ((key, by_proto, pairs, tape) if cacheable
                                else None)

    def _gl_replay(self):
        """core._native's GlReplay for this viewport's GL context (the
        experimental engine), or ``None``: tapes then replay through the
        PySide wrappers."""
        if not _LEAN_NATIVE_REPLAY:
            return None
        ctx = self.context()
        memo = getattr(self, "_gl_replay_memo", None)
        if memo is not None and memo[0] is ctx:
            return memo[1]
        replay = None
        from core import _native
        mod = _native.native
        if mod is not None and hasattr(mod, "GlReplay") and ctx is not None:
            try:
                addrs = [int(ctx.getProcAddress(n) or 0) for n in _TAPE_FUNCS]
                if all(_callable_proc(a) for a in addrs):
                    replay = mod.GlReplay(addrs)
            except Exception:  # noqa: BLE001 — a missing entry: Python
                replay = None
        self._gl_replay_memo = (ctx, replay)
        return replay

    def _draw_instanced_edges(self) -> None:
        by_proto = getattr(self, "_frame_instanced", None)
        if not by_proto:
            return
        extra = self.context().extraFunctions()
        if _lean_instanced():
            self._draw_instanced_edges_lean(by_proto, extra)
            return
        for mesh, paint, groups, mirrored in by_proto.values():
            entry = self._proto_view(self._ensure_proto_draw(mesh, paint),
                                     mirrored)
            if not entry["edge_count"]:
                continue
            for lote, fade in self._instanced_batches(groups):
                if not lote:
                    continue
                n = self._update_inst_matrices(entry, lote)
                self._program.setUniformValue1f(self._loc_fade, fade)
                entry["edges_vao"].bind()
                extra.glDrawArraysInstanced(GL_LINES, 0,
                                            entry["edge_count"], n)
                entry["edges_vao"].release()
        self._program.setUniformValue1f(self._loc_fade, 0.0)
