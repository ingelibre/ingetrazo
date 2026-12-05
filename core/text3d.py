# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""3D Text — real, editable geometry generated from font glyphs (Texto
3D).

Qt supplies the glyph outlines (the line shaped by ``QTextLayout``, its
glyph paths → ``toSubpathPolygons``); each outline ring is classified outer/hole by
containment parity, becomes a front face (with holes) and, when a thickness
is given, a back face plus side walls — one closed solid per contour group.
The result is a plain ``Mesh`` for a ``Group``: the letters push/pull, paint
and export like anything drawn by hand.

:func:`make_text_group` is what the app inserts: a container group with ONE
NESTED GROUP PER LETTER (Rafael, 2026-09-16: «que cada letra aparezca como
grupo»), carrying the parameters it was made from in
``Group.text3d`` so the text stays EDITABLE — the right-click's «Edit 3D
Text…» reopens the dialog and :func:`rebuild_text_group` lays the letters
out again in place (double-click keeps its usual meaning: it enters).

The text STANDS UP by default: width along +X, height along +Z (base at
z=0), thickness along -Y — the BACK face sits at y=0 (the local origin, the
insertion point), so gluing the back to a face keeps the sign flush even
after the thickness is re-edited.
"""
from __future__ import annotations

from PySide6.QtGui import QFont, QPainterPath, QTextLayout, QVector3D

from core.mesh import Mesh

#: Curve flattening happens at font-point scale; 100 pt keeps letter curves
#: smooth without exploding the vertex count.
_FONT_PT = 100.0


def _font(font_family: str, bold: bool, italic: bool) -> QFont:
    font = QFont(font_family)
    font.setPointSizeF(_FONT_PT)
    font.setBold(bold)
    font.setItalic(italic)
    return font


def _shaped_paths(text: str, font_family: str, bold: bool,
                  italic: bool) -> dict[int, QPainterPath]:
    """The line shaped ONCE (kerning, font fallback, ligatures) as glyph
    outlines per owning character index, baseline at y=0. The whole text
    and its letters both come from here: ``QPainterPath.addText`` places
    glyphs its own way, and on Windows (Segoe UI) and macOS its advances
    differ from the shaped line's, so a text built in one piece and the
    same text split into letters did not match (MAC-07, ronda Windows
    0.5.9)."""
    layout = QTextLayout(text, _font(font_family, bold, italic))
    layout.beginLayout()
    line = layout.createLine()
    layout.endLayout()
    # Qt string indexes count UTF-16 units; Python indexes Unicode characters.
    owners = {}
    offset = 0
    for i, ch in enumerate(text):
        owners[offset] = i
        offset += len(ch.encode("utf-16-le")) // 2
    paths = {}
    for run in layout.glyphRuns(0, -1, QTextLayout.GlyphRunRetrievalFlag.RetrieveAll):
        raw = run.rawFont()
        for glyph, pos, index in zip(run.glyphIndexes(), run.positions(),
                                     run.stringIndexes()):
            owner = owners[index]
            path = raw.pathForGlyph(glyph)
            path.translate(pos.x(), pos.y() - line.ascent())
            paths.setdefault(owner, QPainterPath()).addPath(path)
    return paths


def _rings(text: str, font_family: str, bold: bool,
           italic: bool) -> tuple[list[list[tuple[float, float]]], float]:
    """Glyph outline rings of the whole shaped line in font units (y already
    flipped to 'up') and the layout height of one line."""
    rings = []
    for _i, path in sorted(_shaped_paths(text, font_family, bold,
                                         italic).items()):
        rings.extend(_path_rings(path))
    return rings, _FONT_PT


def _path_rings(path: QPainterPath) -> list[list[tuple[float, float]]]:
    rings = []
    for poly in path.toSubpathPolygons():
        ring = [(pt.x(), -pt.y()) for pt in poly]   # Qt y-down → up
        if len(ring) >= 3:
            if ring[0] == ring[-1]:
                ring = ring[:-1]
            if len(ring) >= 3:
                rings.append(ring)
    return rings


def _ring_area(ring) -> float:
    s = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return s / 2.0


def _point_in_ring(pt, ring) -> bool:
    x, y = pt
    inside = False
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        if (y0 > y) != (y1 > y):
            t = (y - y0) / (y1 - y0)
            if x < x0 + t * (x1 - x0):
                inside = not inside
    return inside


def _group_rings(rings):
    """Pair every ring with its role by containment parity: even depth =
    outer contour, odd = hole of its immediate container."""
    depth = []
    for i, ring in enumerate(rings):
        d = sum(1 for j, other in enumerate(rings)
                if j != i and _point_in_ring(ring[0], other))
        depth.append(d)
    outers = [i for i, d in enumerate(depth) if d % 2 == 0]
    groups = {i: [] for i in outers}
    for i, d in enumerate(depth):
        if d % 2 == 0:
            continue
        container = None
        for j in outers:
            if depth[j] == d - 1 and _point_in_ring(rings[i][0], rings[j]):
                container = j
                break
        if container is not None:
            groups[container].append(i)
    return [(rings[i], [rings[h] for h in holes])
            for i, holes in groups.items()]


def _solid_from_rings(rings, scale: float, y_min: float,
                      thickness: float) -> Mesh:
    """The extruded solid of ``rings`` (font units) at ``scale`` metres per
    unit, its lowest point at ``y_min`` sitting on z=0 and its BACK face at
    y=0 (the thickness grows toward -Y)."""
    mesh = Mesh()

    def V(x, y, side_y: float) -> QVector3D:
        # Font plane (x, up) → world: X = x, Z = up, Y = extrusion depth.
        # The depth runs toward -Y so the BACK face lands on y=0: that is the
        # local origin / insertion point, the one coordinate the re-edit keeps
        # put, so a sign glued by its back stays flush when its thickness
        # changes (only the front moves out).
        return QVector3D(x * scale, side_y - thickness, (y - y_min) * scale)

    for outer, holes in _group_rings(rings):
        # Windings are set ANALYTICALLY — no orient_outward pass. Its parity
        # probe samples the face centroid, which falls OFF the material on
        # concave glyphs (the classic "L"), misreading exactly those letters.
        # Here the geometry is fully controlled: an outer ring kept CCW in
        # the (x, up) plane maps to a front face whose Newell normal is
        # exactly -Y (toward the viewer), and every wall/back winding follows
        # from it — correct for any glyph, concave or holed.
        if _ring_area(outer) < 0:
            outer = outer[::-1]
        holes = [h if _ring_area(h) < 0 else h[::-1] for h in holes]  # CW

        front_outer = [V(x, y, 0.0) for x, y in outer]
        front_holes = [[V(x, y, 0.0) for x, y in h] for h in holes]
        mesh.add_face(front_outer, hole_loops=front_holes or None)
        if thickness <= 1e-9:
            continue
        back_outer = [V(x, y, thickness) for x, y in outer[::-1]]
        back_holes = [[V(x, y, thickness) for x, y in h[::-1]] for h in holes]
        mesh.add_face(back_outer, hole_loops=back_holes or None)
        for ring_pts in ([outer] + holes):
            n = len(ring_pts)
            for i in range(n):
                x0, y0 = ring_pts[i]
                x1, y1 = ring_pts[(i + 1) % n]
                mesh.add_face([V(x0, y0, 0.0), V(x0, y0, thickness),
                               V(x1, y1, thickness), V(x1, y1, 0.0)])

    # The walls are one quad per outline segment, so the flattened curves of
    # a glyph leave vertical seams along the thickness. Soften wall-to-wall
    # seams at a shallow dihedral (the push/pull curve-facet rule) so the
    # sides read smooth; the front/back outlines (~90°) stay visible.
    for e in mesh.edges:
        if len(e.faces) != 2:
            continue
        n1 = e.faces[0].normal()
        n2 = e.faces[1].normal()
        if (abs(n1.y()) < 0.5 and abs(n2.y()) < 0.5
                and QVector3D.dotProduct(n1, n2) > 0.85):
            e.soft = True
    return mesh


def _block_scale(rings, height: float) -> tuple[float, float]:
    """``(scale, y_min)`` for the whole text block: ``height`` is the REAL
    height of the block (what the engineer asked for), and the lowest point
    sits at z=0 so descenders never dip below the ground the sign is placed
    on."""
    ys = [y for ring in rings for _x, y in ring]
    y_min, y_max = min(ys), max(ys)
    return height / max(y_max - y_min, 1e-9), y_min


def build_text_mesh(text: str, font_family: str = "", bold: bool = False,
                    italic: bool = False, height: float = 0.25,
                    thickness: float = 0.05) -> Mesh:
    """Build the 3D-text mesh in ONE piece: ``height`` is the letter height
    in metres, ``thickness`` the extrusion depth (0 → flat faces only)."""
    rings, _layout_h = _rings(text, font_family, bold, italic)
    if not rings:
        return Mesh()
    scale, y_min = _block_scale(rings, height)
    return _solid_from_rings(rings, scale, y_min, thickness)


def build_text_letters(text: str, font_family: str = "", bold: bool = False,
                       italic: bool = False, height: float = 0.25,
                       thickness: float = 0.05) -> list[tuple[str, Mesh]]:
    """The same text as ONE MESH PER LETTER, ``(character, mesh)`` in
    reading order, spaces and empty glyphs left out. Every letter shares
    the block's scale and baseline, so the letters line up exactly as the
    one-piece build lays them — each simply arrives in its own mesh.

    The whole line is shaped once, including kerning, font fallback and
    ligatures. Shared glyphs belong to their first character's mesh.
    """
    rings, _layout_h = _rings(text, font_family, bold, italic)
    if not rings:
        return []
    scale, y_min = _block_scale(rings, height)
    paths = _shaped_paths(text, font_family, bold, italic)
    letters: list = []
    for i in sorted(paths):
        glyph = _path_rings(paths[i])
        if not glyph:
            continue
        mesh = _solid_from_rings(glyph, scale, y_min, thickness)
        if mesh.faces:
            letters.append((text[i], mesh))
    return letters


#: The keys ``Group.text3d`` carries — everything the dialog asked for.
TEXT_KEYS = ("text", "font", "bold", "italic", "height", "thickness")


def text_params(text: str, font: str = "", bold: bool = True,
                italic: bool = False, height: float = 0.25,
                thickness: float = 0.05) -> dict:
    return {"text": str(text), "font": str(font or ""), "bold": bool(bold),
            "italic": bool(italic), "height": float(height),
            "thickness": float(thickness)}


def _letter_groups(params: dict, xform=None) -> list:
    """One nested group per letter, each an instance over its own mesh in
    the text's frame — ``xform`` (default identity) is the pose every
    letter starts from."""
    from PySide6.QtGui import QMatrix4x4
    from core.group import Group
    kids = []
    for ch, mesh in build_text_letters(
            params["text"], params.get("font", ""), params.get("bold", True),
            params.get("italic", False), params.get("height", 0.25),
            params.get("thickness", 0.05)):
        g = Group(mesh, name=ch)
        g.xform = QMatrix4x4(xform) if xform is not None else QMatrix4x4()
        kids.append(g)
    return kids


def _unpainted_record() -> str:
    """One face's paint as the fingerprint records it: always the
    UNPAINTED record. Paint no longer counts as editing a letter by hand
    (#731) — it is carried over when the letters are laid out again — but
    the record stays in the digest so the fingerprints stored by earlier
    versions (computed on freshly generated, unpainted letters) still
    match."""
    import json
    return json.dumps({"color": None, "mat": None, "texture": False,
                       "back": False}, sort_keys=True)


def letters_fingerprint(children) -> str:
    """What the letters ARE, as a short digest: names in order, the vertex
    cloud of each (local coordinates, 0.1 mm), face and edge counts.
    Stored in ``text3d["hash"]`` at generation so a text can tell later
    whether its letters were reshaped by hand — pushed, erased. PAINT is
    left out: a painted text stays text, and re-editing it keeps the paint
    (:func:`carry_paint`). Local coordinates and rounding make it blind
    to the pose and to float noise from a save or an edit session, and
    storing it (instead of regenerating and comparing) makes it blind to
    the font rendering differently on another machine."""
    import hashlib
    import json
    unpainted = _unpainted_record()
    parts: list = []
    for k in children:
        m = k.mesh
        cloud = sorted((round(v.position.x(), 4), round(v.position.y(), 4),
                        round(v.position.z(), 4)) for v in m.vertices)
        paint = [unpainted] * len(m.faces)
        parts.append([k.name, len(m.faces), len(m.edges), cloud, paint])
    return hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:16]


# ---- Paint across a re-edit ---------------------------------------------------

def _face_kind(face) -> str:
    """Which part of a letter ``face`` is, in the text's frame: the
    ``front`` (facing -Y, toward the reader), the ``back`` (+Y) or a
    ``side`` wall."""
    ny = face.normal().y()
    if ny < -0.5:
        return "front"
    if ny > 0.5:
        return "back"
    return "side"


def _face_paint(face) -> dict:
    """The paint ``face`` carries (front keys plus its own back side), as
    a fresh dict to lay on another face. A texture drops its ``uvw``: those
    coordinates fit the old face's vertices, not the new one's, so the
    image projects afresh."""
    import copy
    from core.mesh import PAINT_KEYS
    attrs = face.attrs or {}
    paint = {k: copy.deepcopy(attrs[k]) for k in PAINT_KEYS + ("back",)
             if attrs.get(k) is not None}
    for side in (paint, paint.get("back")):
        if isinstance(side, dict) and isinstance(side.get("texture"), dict):
            side["texture"].pop("uvw", None)
    return paint


def _letter_paint(letter) -> dict:
    """``{kind: paint}`` for one letter: per part (front, back, sides) the
    paint most of its faces carry, by face count — unpainted faces count
    too, so a letter with one painted wall keeps its sides unpainted."""
    import json
    tally: dict = {}
    for f in letter.mesh.faces:
        paint = _face_paint(f)
        key = json.dumps(paint, sort_keys=True, default=str)
        votes = tally.setdefault(_face_kind(f), {})
        n, _p = votes.get(key, (0, paint))
        votes[key] = (n + 1, paint)
    return {kind: max(votes.values(), key=lambda np: np[0])[1]
            for kind, votes in tally.items()}


def carry_paint(old_letters, new_letters) -> None:
    """Lay the paint of the letters a re-edit replaces onto the new ones,
    in place (#731: painting a text must not stop it being text). Letter by
    letter in reading order — the n-th new letter takes the n-th old one's
    paint, part by part (front, back, sides) — and letters added past the
    end take the last old letter's, so «Hola» → «Hola mundo» paints the new
    word like the end of the old one. A letter's own material
    (``Group.material``) carries over the same way."""
    import copy
    old = [k for k in (old_letters or ()) if getattr(k, "mesh", None)]
    if not old:
        return
    sources = [_letter_paint(k) for k in old]
    for i, new in enumerate(new_letters):
        j = min(i, len(old) - 1)
        for f in new.mesh.faces:
            p = sources[j].get(_face_kind(f))
            if p:
                if f.attrs is None:
                    f.attrs = {}
                f.attrs.update(copy.deepcopy(p))
        mat = getattr(old[j], "material", None)
        if mat is not None:
            new.material = copy.deepcopy(mat)


def text_state(params: dict, children) -> dict:
    """The ``text3d`` record for a text made of ``children``: the
    parameters plus the letters' fingerprint."""
    state = {k: params[k] for k in TEXT_KEYS if k in params}
    state["hash"] = letters_fingerprint(children)
    return state


def text_is_pristine(group) -> bool:
    """True while the letters are exactly what the dialog generated — so
    re-editing the text can regenerate them without destroying anything.
    A letter pushed, erased or moved on its own makes the text plain
    geometry from then on (Marco, 2026-09-18: «cuando edite una letra, esa
    opción de editar texto deje de hacerlo»). PAINT does not: it survives
    the regeneration (#731). A record without a fingerprint (older
    documents) is trusted."""
    state = getattr(group, "text3d", None) or {}
    kids = getattr(group, "children", None) or []
    if not state.get("hash"):
        return True
    if letters_fingerprint(kids) != state["hash"]:
        return False
    # A letter moved by itself: its matrix no longer matches its siblings'.
    from PySide6.QtGui import QMatrix4x4
    first = text_frame(group)
    return all((k.xform if k.xform is not None else QMatrix4x4()) == first
               for k in kids)


def make_text_group(params: dict):
    """The 3D text as the app inserts it: a container (instance at
    identity, empty mesh of its own) whose children are the letters. Its
    name is the text; ``text3d`` keeps the parameters for later editing.
    ``None`` when the text has no geometry (blank, or a font with nothing
    for those characters)."""
    from core.group import Group
    kids = _letter_groups(params)
    if not kids:
        return None
    g = Group(name=params["text"].strip()[:24])
    g.adopt(kids)
    g.component = False           # a 3D text is a group of letters (#90)
    g.text3d = text_state(params, kids)
    return g


def text_frame(group):
    """Where the text sits, as the pose its letters share: entering the
    container pushes its matrix down into the children, so the frame is the
    first letter's matrix, not the container's. Identity when the container
    has no letters yet."""
    from PySide6.QtGui import QMatrix4x4
    kids = getattr(group, "children", None) or ()
    for k in kids:
        if k.xform is not None:
            return QMatrix4x4(k.xform)
    return QMatrix4x4()


def _legacy_back(group) -> float:
    """Where the BACK face of letters laid out the older way sits, in the
    text's frame: those grew their thickness toward +Y from the front at
    y=0, so the back is at y=+thickness. 0.0 for letters laid out the
    current way (back at y=0, thickness toward -Y)."""
    ys = [v.position.y() for k in (getattr(group, "children", None) or ())
          for v in k.mesh.vertices]
    if ys and min(ys) > -1e-9 and max(ys) > 1e-9:
        return max(ys)
    return 0.0


def rebuild_text_group(group, params: dict) -> list:
    """The letters for ``params`` laid out where ``group``'s current letters
    are — the new ``children`` list, NOT yet assigned (the command that
    swaps them keeps the old list for undo).

    A text from an older document keeps its back face where it was: the
    frame shifts by the old thickness, so re-editing it does not make the
    sign jump off (or into) the face it hangs on.

    The new letters keep the old ones' paint (:func:`carry_paint`)."""
    frame = text_frame(group)
    back = _legacy_back(group)
    if back:
        frame.translate(0.0, back, 0.0)
    kids = _letter_groups(params, xform=frame)
    carry_paint(getattr(group, "children", None), kids)
    return kids
