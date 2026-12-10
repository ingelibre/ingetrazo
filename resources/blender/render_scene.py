# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Runs INSIDE Blender (``blender -b --factory-startup --python
render_scene.py -- job.json``): IngeTrazo's side of "Render with Blender"
(issue #181, plugins/render_blender.py).

The job file says everything: the GLB IngeTrazo exported, its camera, the
sun, the engine and quality, and where to write the image (and, if asked,
the .blend). Blender's glTF importer turns glTF's Y-up back into Z-up, so
the model lands in IngeTrazo's own coordinates and the camera goes in as
given.

Written against Blender 3.6–5.x: every name that changed between versions
(the EEVEE engine id, the physical sky) is tried in turn, and anything a
version lacks degrades to something plainer instead of failing the render.
Progress goes to stdout as ``INGETRAZO <what>`` lines the dialog reads.

With ``"serve": true`` in the job it renders nothing at first: it builds
the scene once, says ``INGETRAZO ready`` and then reads one JSON request per
line on stdin — ``{"camera": …, "output": …, "width": …, "height": …,
"samples": …}`` → renders it and says ``INGETRAZO done <output>``;
``{"quit": true}`` or the end of stdin stops it. That is Render ▸ «Sync
with the view»: only the camera travels, and the face-me figures (glTF
nodes with ``ingetrazo_faceme`` = feet + heading in their extras) are turned
toward each new camera instead of exporting the model again.

With ``"passes": {"wanted": [...], "png": {...}, "exr": …}`` the pictures to
retouch the image with are made after it, by ``render_passes.py`` next to
this file. One that fails says ``INGETRAZO no pass <which>``; the image is
there all the same.
"""
import json
import math
import os
import re
import sys

import bpy
from mathutils import Matrix, Vector


def say(*parts):
    print("INGETRAZO", *parts, flush=True)


def load_job():
    argv = sys.argv
    if "--" not in argv:
        raise SystemExit("render_scene.py: no job file after '--'")
    with open(argv[argv.index("--") + 1], encoding="utf-8") as fh:
        return json.load(fh)


def import_model(path, engine="eevee"):
    bpy.ops.import_scene.gltf(filepath=path)
    objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    # Before the two-sided faces part: their corners still meet.
    objs += bevel_edges(objs, engine)
    part_two_sided_faces({o.data for o in objs})
    say("imported", len(objs), "objects")
    return objs


def part_two_sided_faces(meshes, gap=1e-4):
    """A face painted on both sides comes as two single-sided copies in the
    same plane (formats/meshexport.py). Cycles culls no back face, so it
    showed either one, triangle by triangle (#1569): each copy steps a
    tenth of a millimetre out to its own side."""
    for mesh in meshes:
        single = {i for i, mat in enumerate(mesh.materials)
                  if mat is not None and mat.use_backface_culling}
        out = {}
        for poly in mesh.polygons if single else ():
            if poly.material_index in single:
                for v in poly.vertices:
                    out[v] = out.get(v, Vector()) + poly.normal
        for v, normal in out.items():
            if normal.length > 1e-6:
                mesh.vertices[v].co += normal.normalized() * gap


def _edge_radius(mat):
    """«Edge rounding» of a material, in metres."""
    try:
        return float(_own_values(mat).get("edge_radius", 0.0)) if mat else 0.0
    except (TypeError, ValueError):
        return 0.0


def _face_radii(mesh, engine):
    """The radius to bevel each face with. Cycles has a node for it
    (:func:`round_shading`), but for a face painted on both sides: that one
    is two copies in the same place, each in the other's way. They are
    beveled, and alike, or the one inside would stick out."""
    radii = [_edge_radius(m) for m in mesh.materials]
    if not any(radii):
        return []
    alone = [m is not None and m.use_backface_culling for m in mesh.materials]
    out, places = [], {}
    for poly in mesh.polygons:
        slot = poly.material_index
        out.append(radii[slot] if alone[slot] or engine != "cycles" else 0.0)
        if alone[slot]:
            place = frozenset(tuple(round(c, 5) for c in mesh.vertices[v].co)
                              for v in poly.vertices)
            places.setdefault(place, []).append(poly.index)
    for copies in places.values():
        radius = max(out[i] for i in copies)
        for i in copies:
            out[i] = radius
    return out


def bevel_edges(objs, engine):
    """«Edge rounding» in the geometry: the faces that have it go to an
    object of their own, with a Bevel modifier. Returns the objects made."""
    made, count = [], 0
    for obj in objs:
        if obj.get("ingetrazo_faceme") is not None:
            continue
        radii = _face_radii(obj.data, engine)
        if not any(radii):
            continue
        top = max(radii)
        mesh = obj.data.copy()
        try:
            many = _weigh_edges(mesh, radii, top)
        except Exception as err:               # noqa: BLE001 — sharp is fine
            say("edges left sharp:", err)
            continue
        count += many
        if not many:
            continue
        part = obj.copy()
        part.data = mesh
        obj.data = obj.data.copy()             # another may share it
        _drop_faces(obj.data, [r > 0.0 for r in radii])
        for coll in obj.users_collection:
            coll.objects.link(part)
        made.append(part)
        mod = part.modifiers.new("IngeTrazo rounding", "BEVEL")
        mod.limit_method = "WEIGHT"
        mod.width, mod.segments = top, 3
        mod.harden_normals = True
        # Each edge already has the width it has room for: this would make
        # every one of the model as narrow as the shortest needs.
        mod.use_clamp_overlap = False
    if made:
        say("rounded", count, "edges")
    return made


def _drop_faces(mesh, gone):
    """Take the faces that ``gone`` marks out of the mesh."""
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.delete(bm, context="FACES",
                     geom=[f for f in bm.faces if gone[f.index]])
    bm.to_mesh(mesh)
    bm.free()


def _corner_normals(mesh):
    """The normals the file gave each corner, one after another."""
    if hasattr(mesh, "corner_normals"):        # Blender 4.1 on
        out = [0.0] * (3 * len(mesh.loops))
        mesh.corner_normals.foreach_get("vector", out)
        return out
    mesh.calc_normals_split()
    return [c for loop in mesh.loops for c in loop.normal]


def _weigh_edges(mesh, radii, top):
    """Keep the faces with a radius, joined where they meet, and give each
    hard edge its bevel weight: its radius over ``top``. Returns how many
    have one."""
    import bmesh
    own = "ingetrazo_normal"
    mesh.attributes.new(own, "FLOAT_VECTOR", "CORNER")
    mesh.attributes[own].data.foreach_set("vector", _corner_normals(mesh))
    # The file's normals would win over the bevel's: out.
    custom = mesh.attributes.get("custom_normal")
    if custom is not None:
        mesh.attributes.remove(custom)
    elif getattr(mesh, "has_custom_normals", False):
        mesh.normals_split_custom_set([(0.0, 0.0, 0.0)] * len(mesh.loops))
    bm = bmesh.new()
    bm.from_mesh(mesh)
    size = bm.faces.layers.float.new("ingetrazo_radius")
    for face in bm.faces:
        face[size] = radii[face.index]
    bmesh.ops.delete(bm, context="FACES",
                     geom=[f for f in bm.faces if f[size] <= 0.0])
    # The two sides of a face painted on both are two materials that each
    # show one: they are not joined, or no edge would have just two faces.
    sides = {}
    for face in bm.faces:
        mat = mesh.materials[face.material_index]
        side = face.material_index if mat.use_backface_culling else -1
        sides.setdefault(side, set()).update(face.verts)
    for verts in sides.values():
        bmesh.ops.remove_doubles(
            bm, verts=[v for v in verts if v.is_valid], dist=1e-5)
    bmesh.ops.dissolve_limit(bm, angle_limit=0.001, verts=bm.verts,
                             edges=bm.edges, delimit={"MATERIAL", "UV"})
    # A new layer makes every edge known until then stale: it goes first.
    weight = (bm.edges.layers.float.get("bevel_weight_edge")
              or bm.edges.layers.float.new("bevel_weight_edge")
              if bpy.app.version >= (4, 0, 0)
              else bm.edges.layers.bevel_weight.verify())
    given = bm.loops.layers.float_vector.get(own)
    hard = {}
    for edge in bm.edges:
        edge.smooth = not _is_hard(edge, given)
        if not edge.smooth and len(edge.link_faces) == 2 \
                and edge.calc_face_angle(0.0) > 0.35:
            hard[edge] = min(f[size] for f in edge.link_faces)
    for edge, radius in hard.items():
        edge[weight] = _room(edge, radius, hard) / top
    for face in bm.faces:
        face.smooth = True
    bm.to_mesh(mesh)
    bm.free()
    for name in (own, "ingetrazo_radius"):
        mesh.attributes.remove(mesh.attributes[name])
    if hasattr(mesh, "use_auto_smooth"):       # until Blender 4.0
        mesh.use_auto_smooth, mesh.auto_smooth_angle = True, math.pi
    return len(hard)


def _is_hard(edge, given):
    """Whether the file's normals break at this edge: a curve's do not."""
    if len(edge.link_loops) != 2:
        return True
    one, two = edge.link_loops
    if one.vert is two.vert:                   # they run the same way
        pairs = ((one, two), (one.link_loop_next, two.link_loop_next))
    else:
        pairs = ((one, two.link_loop_next), (one.link_loop_next, two))
    return any(a[given].dot(b[given]) < 0.999 for a, b in pairs)


def _room(edge, radius, hard):
    """The radius this edge has room for, next to the ones it meets."""
    for loop in edge.link_loops:
        for corner, beside in (
                (loop, loop.link_loop_prev.edge),
                (loop.link_loop_next, loop.link_loop_next.edge)):
            angle = corner.calc_angle()
            if not corner.is_convex or angle < 1e-3:
                continue
            # How far along the other edge this one's bevel reaches.
            reach = (1.0 / math.tan(angle / 2.0) if beside in hard
                     else 1.0 / max(0.2, math.sin(angle)))
            if reach > 1e-3:
                radius = min(radius, 0.48 * beside.calc_length() / reach)
    return radius


def _set(bsdf, names, value):
    """Set the first of ``names`` this Blender's Principled BSDF has
    (inputs were renamed in 4.0: Transmission → Transmission Weight…)."""
    for n in names:
        sock = bsdf.inputs.get(n)
        if sock is not None:
            try:
                sock.default_value = value
            except (TypeError, ValueError):
                continue
            for link in list(sock.links):      # a fixed value, not a map
                sock.id_data.links.remove(link)
            return True
    return False


def _ripples(mat, bsdf, scale=6.0, strength=0.12, metres=False):
    """Small waves for water: noise → bump → the BSDF's normal. With
    ``metres`` the noise is laid out in the object's own metres instead of
    stretched over its bounding box, so a grain is the same size on a long
    wall as on a small block."""
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    if "Detail" in noise.inputs:
        noise.inputs["Detail"].default_value = 6.0
    if metres:
        coords = nodes.new("ShaderNodeTexCoord")
        links.new(coords.outputs["Object"], noise.inputs["Vector"])
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = strength
    if "Distance" in bump.inputs:
        bump.inputs["Distance"].default_value = 0.02
    links.new(noise.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])


#: Each finish's values, as core.finish.BASE has them (this script runs
#: inside Blender and cannot import IngeTrazo; tests/test_material_render.py
#: checks the two agree). The rest of a finish — the gloss's coat, the
#: glass's refraction, the water's ripples — is below in apply_finishes.
FINISH_VALUES = {
    "matte": {"roughness": 0.9, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0,
              "coat": 0.0, "coat_roughness": 0.03, "specular": 0.3},
    "satin": {"roughness": 0.45, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0,
              "coat": 0.0, "coat_roughness": 0.03, "specular": 0.5},
    "gloss": {"roughness": 0.1, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0,
              "coat": 0.5, "coat_roughness": 0.03, "specular": 0.5},
    "metal": {"roughness": 0.28, "metallic": 1.0, "transmission": 0.0,
              "ior": 1.5, "bump": 0.0,
              "coat": 0.0, "coat_roughness": 0.03, "specular": 0.5},
    "glass": {"roughness": 0.0, "metallic": 0.0, "transmission": 1.0,
              "ior": 1.45, "bump": 0.0,
              "coat": 0.0, "coat_roughness": 0.03, "specular": 1.0},
    "water": {"roughness": 0.02, "metallic": 0.0, "transmission": 0.0,
              "ior": 1.33, "bump": 0.24,
              "coat": 0.0, "coat_roughness": 0.03, "specular": 1.0},
}

#: The finishes made only of the channels «Material for the render» has:
#: what each sets, as if the user had adjusted it (core.finish too).
MORE_FINISHES = {
    "varnished": {"roughness": 0.45, "coat": 0.9, "coat_roughness": 0.04,
                  "specular": 0.5},
    "glow": {"roughness": 0.9, "emission": 2.0, "own_light": 1.0},
    "brushed": {"roughness": 0.28, "metallic": 1.0, "brushed": 0.8},
    "mirror": {"roughness": 0.0, "metallic": 1.0},
    "metallic_paint": {"roughness": 0.38, "metallic": 0.75, "coat": 1.0,
                       "coat_roughness": 0.02},
    "window": {"roughness": 0.0, "transmission": 1.0, "ior": 1.5,
               "thin": 1.0},
    "frosted": {"roughness": 0.35, "transmission": 1.0, "ior": 1.45},
    "fabric": {"roughness": 0.9, "specular": 0.2, "sheen": 0.45,
               "sheen_roughness": 0.5, "bump": 0.35},
    "velvet": {"roughness": 1.0, "specular": 0.1, "sheen": 1.0,
               "sheen_roughness": 0.3},
    "leather": {"roughness": 0.42, "bump": 0.3},
    "curtain": {"roughness": 0.9, "specular": 0.1, "translucency": 0.55},
    "leaves": {"roughness": 0.45, "specular": 0.4, "translucency": 0.4},
}
#: The channel each map says: the GLB brought it (core.finish.MAPPED).
MAPPED = {"normal": "bump", "roughness": "roughness", "metallic": "metallic"}

#: Inputs renamed in Blender 4.0: the new name first.
COAT = ("Coat Weight", "Clearcoat")
COAT_ROUGHNESS = ("Coat Roughness", "Clearcoat Roughness")
SPECULAR = ("Specular IOR Level", "Specular")

#: A relief of 1 on water is a bump of this strength (its own 0.24 → 0.12).
BUMP_STRENGTH = 0.5
#: …and on any other finish, a grain of about 4 cm.
GRAIN_STRENGTH = 1.0
GRAIN_SCALE = 25.0
#: …but a weave or a hide is finer.
FINE_GRAIN = {"fabric": 90.0, "leather": 90.0}


def _refraction(mat, bsdf):
    """Real refraction instead of a see-through alpha."""
    _set(bsdf, ("Alpha",), 1.0)
    for attr, value in (("blend_method", "OPAQUE"),
                        ("use_raytrace_refraction", True),
                        ("use_screen_refraction", True)):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, value)
            except (TypeError, ValueError):
                pass


def _bump_node(mat, bsdf):
    """The bump feeding the BSDF's normal, if there is one."""
    sock = bsdf.inputs.get("Normal")
    for link in (sock.links if sock is not None else ()):
        if link.from_node.type == "BUMP":
            return link.from_node
    return None


def _own_values(mat):
    """The adjustments «Material for the render» made (#194), as a dict."""
    own = mat.get("ingetrazo_render")
    if own is None:
        return {}
    if hasattr(own, "to_dict"):
        own = own.to_dict()
    try:
        return dict(own)
    except (TypeError, ValueError):
        return {}


def _mapped(mat):
    """The channels this material's maps say (core.material_maps): the GLB
    brought their pictures, and a fixed value would take them out."""
    try:
        return {str(k) for k in mat.get("ingetrazo_maps") or ()}
    except TypeError:
        return set()


def _output(mat):
    """The material's output, with the surface plugged in it; or ``None``."""
    for node in mat.node_tree.nodes:
        if node.type == "OUTPUT_MATERIAL" and node.inputs["Surface"].links:
            return node
    return None


def _copy(links, source, target):
    """Feed ``target`` what ``source`` gets: its picture, or its value."""
    if source.links:
        links.new(source.links[0].from_socket, target)
    else:
        target.default_value = source.default_value


def own_light(mat, bsdf):
    """The surface shines in its own colour, a neon, or picture, a screen."""
    sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
    if sock is not None:
        _copy(mat.node_tree.links, bsdf.inputs["Base Color"], sock)


def brushed_metal(mat, bsdf, amount, engine):
    """Fine scratches along the object's width, or its depth on the faces
    that look along the width: a relief of long streaks and, in Cycles, the
    reflection stretched across them (EEVEE cannot: deeper streaks)."""
    nodes, links = mat.node_tree.nodes, mat.node_tree.links

    def calc(op, *values):
        node = nodes.new("ShaderNodeVectorMath")
        node.operation = op
        for sock, value in zip(node.inputs, values):
            if hasattr(value, "links"):
                links.new(value, sock)
            else:
                sock.default_value = value
        return node
    coords = nodes.new("ShaderNodeTexCoord")
    # 1 in x on a face that looks along x, else 0: which way to brush it.
    side = calc("DOT_PRODUCT", calc("ABSOLUTE", coords.outputs["Normal"])
                .outputs[0], (1.0, 0.0, 0.0)).outputs["Value"]
    pick = nodes.new("ShaderNodeMath")
    pick.operation = "GREATER_THAN"
    pick.inputs[1].default_value = 0.71
    links.new(side, pick.inputs[0])

    def either(one, two):
        """``two`` on those faces and ``one`` on the rest."""
        step = calc("SCALE", calc("SUBTRACT", two, one).outputs[0])
        links.new(pick.outputs[0], step.inputs["Scale"])
        return calc("ADD", one, step.outputs[0]).outputs[0]
    turned = nodes.new("ShaderNodeMapping")       # x ↔ y
    turned.inputs["Rotation"].default_value = (0.0, 0.0, math.pi / 2)
    links.new(coords.outputs["Object"], turned.inputs["Vector"])
    place = calc("MULTIPLY", either(coords.outputs["Object"],
                                    turned.outputs["Vector"]),
                 (3.0, 400.0, 400.0)).outputs[0]
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 1.0
    links.new(place, noise.inputs["Vector"])
    streaks = nodes.new("ShaderNodeBump")
    streaks.inputs["Strength"].default_value = amount * (
        0.25 if engine == "cycles" else 0.9)
    streaks.inputs["Distance"].default_value = 0.002
    links.new(noise.outputs[0], streaks.inputs["Height"])
    sock = bsdf.inputs["Normal"]
    if sock.links:                                # over a map, or a grain
        links.new(sock.links[0].from_socket, streaks.inputs["Normal"])
    links.new(streaks.outputs["Normal"], sock)
    _set(bsdf, ("Anisotropic",), amount)
    _set(bsdf, ("Anisotropic Rotation",), 0.25)           # across them
    if "Tangent" in bsdf.inputs:
        along = nodes.new("ShaderNodeVectorTransform")
        along.vector_type = "VECTOR"
        along.convert_from, along.convert_to = "OBJECT", "WORLD"
        links.new(either((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
                  along.inputs[0])
        links.new(along.outputs[0], bsdf.inputs["Tangent"])


def see_through(mat, bsdf, amount):
    """Part of the light that falls behind a thin surface shines through it:
    a leaf, a curtain. What the picture cuts out stays cut out."""
    out = _output(mat)
    if out is None:
        return
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    back = nodes.new("ShaderNodeBsdfTranslucent")
    _copy(links, bsdf.inputs["Base Color"], back.inputs["Color"])
    mix = nodes.new("ShaderNodeMixShader")
    mix.inputs[0].default_value = amount
    links.new(out.inputs["Surface"].links[0].from_socket, mix.inputs[1])
    links.new(back.outputs[0], mix.inputs[2])
    last = mix.outputs[0]
    alpha = bsdf.inputs["Alpha"]
    if alpha.links or alpha.default_value < 1.0:
        hole = nodes.new("ShaderNodeBsdfTransparent")
        cut = nodes.new("ShaderNodeMixShader")
        _copy(links, alpha, cut.inputs[0])
        links.new(hole.outputs[0], cut.inputs[1])
        links.new(last, cut.inputs[2])
        last = cut.outputs[0]
    links.new(last, out.inputs["Surface"])
    # With nothing plugged in, EEVEE guesses a solid's thickness from the
    # shadows and little light gets out: a leaf has none.
    if "Thickness" in out.inputs:
        none = nodes.new("ShaderNodeValue")
        none.outputs[0].default_value = 0.0
        links.new(none.outputs[0], out.inputs["Thickness"])


def thin_sheet(mat, bsdf, amount):
    """A transparent sheet: what is behind shows straight through, tinted,
    under the reflection — and so does the sun, which a solid glass keeps
    out of a room."""
    out = _output(mat)
    if out is None:
        return
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    # An opacity is how strong the tint is: 30 % of blue is a pale blue.
    alpha = bsdf.inputs["Alpha"]
    keep = 1.0 if alpha.links else float(alpha.default_value)
    tint = nodes.new("ShaderNodeVectorMath")
    tint.operation = "MULTIPLY_ADD"
    base = bsdf.inputs["Base Color"]
    if base.links:
        links.new(base.links[0].from_socket, tint.inputs[0])
    else:
        tint.inputs[0].default_value = tuple(base.default_value)[:3]
    tint.inputs[1].default_value = (keep,) * 3
    tint.inputs[2].default_value = (1.0 - keep,) * 3
    clear = nodes.new("ShaderNodeBsdfTransparent")
    links.new(tint.outputs[0], clear.inputs["Color"])
    shine = nodes.new("ShaderNodeBsdfGlossy")
    _copy(links, bsdf.inputs["Roughness"], shine.inputs["Roughness"])
    # From behind the Fresnel node turns the index round, as if the light
    # were inside: turned round already, both sides reflect the same.
    ior = float(bsdf.inputs["IOR"].default_value)
    index = nodes.new("ShaderNodeMapRange")
    index.inputs["To Min"].default_value = ior
    index.inputs["To Max"].default_value = 1.0 / max(ior, 1.0)
    links.new(nodes.new("ShaderNodeNewGeometry").outputs["Backfacing"],
              index.inputs["Value"])
    edge = nodes.new("ShaderNodeFresnel")
    links.new(index.outputs[0], edge.inputs["IOR"])
    # The sun's way through is the clear part only.
    lit = nodes.new("ShaderNodeMath")
    lit.operation = "SUBTRACT"
    lit.inputs[0].default_value = 1.0
    links.new(nodes.new("ShaderNodeLightPath").outputs["Is Shadow Ray"],
              lit.inputs[1])
    share = nodes.new("ShaderNodeMath")
    share.operation = "MULTIPLY"
    links.new(edge.outputs[0], share.inputs[0])
    links.new(lit.outputs[0], share.inputs[1])
    sheet = nodes.new("ShaderNodeMixShader")
    links.new(share.outputs[0], sheet.inputs[0])
    links.new(clear.outputs[0], sheet.inputs[1])
    links.new(shine.outputs[0], sheet.inputs[2])
    # Half transparent: half of it is the paint, as it was.
    _set(bsdf, ("Transmission Weight", "Transmission"), 0.0)
    _set(bsdf, ("Alpha",), 1.0)
    mix = nodes.new("ShaderNodeMixShader")
    mix.inputs[0].default_value = amount
    links.new(out.inputs["Surface"].links[0].from_socket, mix.inputs[1])
    links.new(sheet.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], out.inputs["Surface"])
    for attr, value in (("blend_method", "BLEND"),
                        ("shadow_method", "HASHED"),
                        ("surface_render_method", "BLENDED"),
                        ("use_transparent_shadow", True)):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, value)
            except (TypeError, ValueError):
                pass


def apply_own_values(mat, bsdf, own, finish=None, engine="eevee"):
    """Set the channels the user adjusted, on top of the finish."""
    own = dict(own)
    through = float(own.get("transmission",
                            1.0 if finish == "glass" else 0.0))
    thin = through > 0.0 and float(own.get("thin", 0.0)) >= 0.5
    for key, names in (("roughness", ("Roughness",)),
                       ("metallic", ("Metallic",)),
                       ("ior", ("IOR",)),
                       ("transmission", ("Transmission Weight",
                                         "Transmission")),
                       ("coat", COAT),
                       ("coat_roughness", COAT_ROUGHNESS),
                       ("specular", SPECULAR),
                       ("sheen", ("Sheen Weight", "Sheen")),
                       ("sheen_roughness", ("Sheen Roughness",))):
        if key in own:
            _set(bsdf, names, float(own[key]))
    if "coat" in own and "coat_roughness" not in own:
        _set(bsdf, COAT_ROUGHNESS, 0.03)
    if "specular" in own:
        # The GLB says what goes above 0.5 as a tint, for other programs;
        # the level above already has it.
        _set(bsdf, ("Specular Tint",), (1.0, 1.0, 1.0, 1.0))
    if "sheen" in own:
        # A white fuzz: the weight above already says how much.
        _set(bsdf, ("Sheen Tint",), (1.0, 1.0, 1.0, 1.0))
    if through > 0.0 and "transmission" in own and not thin:
        _refraction(mat, bsdf)
    if "bump" in own:
        relief = float(own["bump"])
        node = _bump_node(mat, bsdf)
        if node is not None:
            node.inputs["Strength"].default_value = relief * BUMP_STRENGTH
        elif relief > 0.0:
            # A grain: a rough stone, a hammered glass.
            _ripples(mat, bsdf, scale=FINE_GRAIN.get(finish, GRAIN_SCALE),
                     strength=relief * GRAIN_STRENGTH, metres=True)
    if "emission_rgb" in own or "emission" in own:
        rgb = list(own.get("emission_rgb") or (1.0, 1.0, 1.0))[:3]
        _set(bsdf, ("Emission Color", "Emission"), (*rgb, 1.0))
        _set(bsdf, ("Emission Strength",), float(own.get("emission", 0.0)))
    if float(own.get("own_light", 0.0)) >= 0.5:
        own_light(mat, bsdf)
    if float(own.get("brushed", 0.0)) > 0.0:
        brushed_metal(mat, bsdf, float(own["brushed"]), engine)
    if thin:
        thin_sheet(mat, bsdf, through)
    if float(own.get("translucency", 0.0)) > 0.0:
        see_through(mat, bsdf, float(own["translucency"]))


def round_shading(mat, bsdf, radius):
    """«Edge rounding» in Cycles: the Bevel node turns the normals near an
    edge, under the relief and the varnish."""
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bevel = nodes.new("ShaderNodeBevel")
    bevel.samples = 8
    bevel.inputs["Radius"].default_value = radius
    turned = bevel.outputs["Normal"]
    for name in ("Coat Normal", "Clearcoat Normal"):
        if name in bsdf.inputs:
            links.new(turned, bsdf.inputs[name])
    relief = _bump_node(mat, bsdf)
    sock = bsdf.inputs["Normal"]
    if relief is not None:
        links.new(turned, relief.inputs["Normal"])
        return
    if sock.links:                             # a map: both turns, one on one
        flat = nodes.new("ShaderNodeNewGeometry").outputs["Normal"]
        for how, other in (("SUBTRACT", flat), ("ADD", turned),
                           ("NORMALIZE", None)):
            step = nodes.new("ShaderNodeVectorMath")
            step.operation = how
            links.new(sock.links[0].from_socket if how == "SUBTRACT"
                      else turned, step.inputs[0])
            if other is not None:
                links.new(other, step.inputs[1])
            turned = step.outputs[0]
    links.new(turned, sock)


def apply_finishes(engine="eevee"):
    """Turn IngeTrazo's finish (glTF extras, core.finish) into a real
    material: the importer keeps extras as custom properties. The
    adjustments of «Material for the render» go on top (#194)."""
    counts = {}
    for mat in bpy.data.materials:
        finish = mat.get("ingetrazo_finish")
        own = _own_values(mat)
        if not (finish or own) or not mat.node_tree:
            continue
        bsdf = next((n for n in mat.node_tree.nodes
                     if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            continue
        if finish:
            counts[finish] = counts.get(finish, 0) + 1
        if own:
            counts["adjusted"] = counts.get("adjusted", 0) + 1
        base = FINISH_VALUES.get(finish)
        spec = SPECULAR
        maps = _mapped(mat)
        if maps:
            counts["maps"] = counts.get("maps", 0) + 1
        if base is not None and "roughness" not in maps:
            _set(bsdf, ("Roughness",), base["roughness"])
        if finish == "matte":
            _set(bsdf, spec, base["specular"])
        elif finish == "gloss":
            _set(bsdf, COAT, base["coat"])
            _set(bsdf, COAT_ROUGHNESS, base["coat_roughness"])
        elif finish == "metal":
            if "metallic" not in maps:
                _set(bsdf, ("Metallic",), base["metallic"])
        elif finish in ("glass", "water"):
            _set(bsdf, ("IOR",), base["ior"])
            _set(bsdf, spec, base["specular"])
            if finish == "glass":
                _set(bsdf, ("Transmission Weight", "Transmission"),
                     base["transmission"])
                if float(own.get("thin", 0.0)) < 0.5:
                    _refraction(mat, bsdf)
            elif "normal" not in maps:
                _ripples(mat, bsdf, strength=base["bump"] * BUMP_STRENGTH)
        more = MORE_FINISHES.get(finish)
        if more:
            said = {MAPPED.get(kind) for kind in maps}
            own = {**{k: v for k, v in more.items() if k not in said}, **own}
        if own:
            apply_own_values(mat, bsdf, own, finish, engine)
        if (engine == "cycles" and _edge_radius(mat) > 0.0
                and not mat.use_backface_culling):
            round_shading(mat, bsdf, _edge_radius(mat))
    if counts:
        say("finishes", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def set_camera(scene, cam_cfg, width, height, dof=None):
    """The camera of ``cam_cfg``; with ``dof`` (``{"focus": point,
    "fstop": f}``) only what lies about as far as the point is sharp."""
    cam = scene.camera
    if cam is None or cam.name != "IngeTrazo camera":
        data = bpy.data.cameras.new("IngeTrazo")
        cam = bpy.data.objects.new("IngeTrazo camera", data)
        scene.collection.objects.link(cam)
        scene.camera = cam
    data = cam.data
    eye = Vector(cam_cfg["eye"])
    target = Vector(cam_cfg["target"])
    up = Vector(cam_cfg["up"])
    fwd = (target - eye).normalized()
    right = fwd.cross(up)
    if right.length < 1e-9:                    # looking straight along "up"
        right = fwd.cross(Vector((0.0, 1.0, 0.0)))
    right.normalize()
    true_up = right.cross(fwd).normalized()
    # A Blender camera looks down its local -Z with +Y up.
    rot = Matrix((right, true_up, -fwd)).transposed()
    near = float(cam_cfg.get("near", 0.05))
    far = float(cam_cfg.get("far", 1e5))
    persp = cam_cfg.get("perspective", True)
    where = eye
    if not persp:
        # A parallel view reaches in front of AND behind the eye (``near``
        # is negative then): Blender's camera only sees ahead of itself, so
        # it stands back by that much, and the picture is the same.
        where = eye + fwd * near
    cam.matrix_world = Matrix.Translation(where) @ rot.to_4x4()
    data.sensor_fit = "VERTICAL"
    if persp:
        data.type = "PERSP"
        data.angle_y = math.radians(cam_cfg["fov_deg"])
        data.clip_start = max(near, 1e-4)
        data.clip_end = max(far, data.clip_start * 10)
    else:
        data.type = "ORTHO"
        # Fitted to its height (sensor_fit above): ``ortho_scale`` is the
        # frame's HEIGHT whatever its shape, as ``half_height`` is.
        data.ortho_scale = 2.0 * cam_cfg["half_height"]
        data.clip_start = 1e-3
        data.clip_end = max(far - near, 0.01)
    if dof:
        # Along the view, not straight to the point: a plane is in focus.
        ahead = (Vector(dof["focus"]) - where).dot(fwd)
        data.dof.use_dof = True
        data.dof.focus_distance = max(ahead, 0.01)
        data.dof.aperture_fstop = float(dof.get("fstop", 2.8))
    return cam


def find_figures():
    """The face-me figures: ``(object, feet, heading, matrix as imported)``."""
    out = []
    for obj in bpy.context.scene.objects:
        tag = obj.get("ingetrazo_faceme")
        if tag is None:
            continue
        try:
            fx, fy, fz, yaw = (float(v) for v in tag)
        except (TypeError, ValueError):
            continue
        out.append((obj, Vector((fx, fy, fz)), yaw, obj.matrix_world.copy()))
    if out:
        say("figures", len(out))
    return out


def face_figures(figures, cam_cfg):
    """Turn each figure about the vertical through its feet to face the
    camera — as the viewport does: toward the eye in perspective, along the
    view in a parallel projection."""
    eye = Vector(cam_cfg["eye"])
    target = Vector(cam_cfg["target"])
    for obj, feet, yaw0, base in figures:
        d = (eye - feet) if cam_cfg.get("perspective", True) else (eye - target)
        if math.hypot(d.x, d.y) < 1e-9:
            continue
        turn = math.atan2(d.y, d.x) - yaw0
        obj.matrix_world = (Matrix.Translation(feet)
                            @ Matrix.Rotation(turn, 4, "Z")
                            @ Matrix.Translation(-feet) @ base)


def add_sun(scene, direction, strength, angle=0.53):
    """``direction`` points FROM the scene TOWARD the sun (core.sun);
    ``angle`` is its disc in degrees: the real sun's 0.53°, or bigger for
    the viewport's soft sun shadows (core.render_blender.sun_angle)."""
    d = Vector(direction).normalized()
    light = bpy.data.lights.new("IngeTrazo sun", type="SUN")
    light.energy = strength
    light.angle = math.radians(angle)
    if angle > 0.53 and hasattr(light, "use_shadow_jitter"):
        # EEVEE (4.2 on) draws a crisp shadow map whatever the sun's size
        # unless each sample moves the light over its disc. Cycles ignores it.
        light.use_shadow_jitter = True
    sun = bpy.data.objects.new("IngeTrazo sun", light)
    scene.collection.objects.link(sun)
    # A sun light shines along its local -Z: point +Z at the sun.
    sun.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    return sun


#: The physical sky, as the camera sees it behind the model and as the
#: light it gives the model. The light is half of what it shows: at full
#: strength the sky lit a level floor about as much as the sun did, and
#: every render came out blue, even at midday (#1698). Now the sun gives
#: about four times the sky's light (core.render_blender.SUN_STRENGTH), and
#: the blue stays in the shade, as on a clear day.
SKY_SEEN = 0.12
SKY_LIGHT = 0.06


def _seen_or_light(nodes, links, seen, light, into):
    """``into`` gets ``seen`` on the camera's rays and ``light`` on the rest
    (what lights the model, what a mirror shows). Values or sockets."""
    path = nodes.new("ShaderNodeLightPath")
    mix = None
    for kind in ("ShaderNodeMix", "ShaderNodeMixRGB"):
        try:
            mix = nodes.new(kind)
            break
        except RuntimeError:
            continue
    if into.type == "VALUE":
        # light + camera × (seen − light)
        step = nodes.new("ShaderNodeMath")
        step.operation = "MULTIPLY_ADD"
        links.new(path.outputs["Is Camera Ray"], step.inputs[0])
        step.inputs[1].default_value = float(seen) - float(light)
        step.inputs[2].default_value = float(light)
        links.new(step.outputs[0], into)
        nodes.remove(mix)
        return
    if mix.bl_idname == "ShaderNodeMix":
        mix.data_type = "RGBA"
        fac, one, two = mix.inputs[0], mix.inputs[6], mix.inputs[7]
        out = mix.outputs[2]
    else:
        fac, one, two = mix.inputs[0], mix.inputs[1], mix.inputs[2]
        out = mix.outputs[0]
    links.new(path.outputs["Is Camera Ray"], fac)
    links.new(light, one)
    links.new(seen, two)
    links.new(out, into)


def set_world(scene, sun_dir):
    world = bpy.data.worlds.new("IngeTrazo sky")
    scene.world = world
    if hasattr(world, "use_nodes"):            # gone in Blender 6: always on
        world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    bg = nodes.get("Background") or nodes.new("ShaderNodeBackground")
    sky = nodes.new("ShaderNodeTexSky")
    chosen = None
    for kind in ("MULTIPLE_SCATTERING", "NISHITA", "SINGLE_SCATTERING",
                 "HOSEK_WILKIE", "PREETHAM"):
        try:
            sky.sky_type = kind
            chosen = kind
            break
        except (TypeError, ValueError):
            continue
    if sun_dir is not None:
        d = Vector(sun_dir).normalized()
        elevation = math.asin(max(-1.0, min(1.0, d.z)))
        rotation = math.atan2(d.x, d.y)            # from +Y (north), clockwise
        for attr, value in (("sun_elevation", elevation),
                            ("sun_rotation", -rotation + math.pi / 2)):
            if hasattr(sky, attr):
                setattr(sky, attr, value)
        if hasattr(sky, "sun_direction"):
            sky.sun_direction = d
        if hasattr(sky, "sun_disc"):
            sky.sun_disc = False                   # the Sun lamp is the sun
    links.new(sky.outputs["Color"], bg.inputs["Color"])
    # The physical skies are bright; Preetham/Hosek are dim.
    scale = 1.0 if chosen in ("MULTIPLE_SCATTERING", "NISHITA",
                              "SINGLE_SCATTERING") else 5.0
    _seen_or_light(nodes, links, SKY_SEEN * scale, SKY_LIGHT * scale,
                   bg.inputs["Strength"])
    say("sky", chosen)


def _sky_ramp(nodes, links, height, tones):
    """Ground below the horizon, the horizon's tone at it and the sky
    above, as a colour ramp over the height of each direction."""
    ramp = nodes.new("ShaderNodeValToRGB")
    els = ramp.color_ramp.elements
    sky, horizon, ground = ((*t[:3], 1.0) for t in tones)
    els[0].position, els[0].color = 0.0, ground
    els[1].position, els[1].color = 1.0, sky
    for pos, col in ((0.49, ground), (0.5, horizon), (0.75, sky)):
        el = els.new(pos)
        el.color = col
    links.new(height, ramp.inputs["Fac"])
    return ramp.outputs["Color"]


def set_style_world(scene, cfg):
    """The style's sky, horizon and ground (#1698): seen behind the model
    in about the tones of the view, and a pale, even light on it — the
    Sun lamp gives the rest."""
    world = bpy.data.worlds.new("IngeTrazo style sky")
    scene.world = world
    if hasattr(world, "use_nodes"):
        world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    bg = nodes.get("Background") or nodes.new("ShaderNodeBackground")
    coord = nodes.new("ShaderNodeTexCoord")
    xyz = nodes.new("ShaderNodeSeparateXYZ")
    links.new(coord.outputs["Generated"], xyz.inputs[0])
    height = nodes.new("ShaderNodeMapRange")       # z −1..1 → 0..1
    height.inputs["From Min"].default_value = -1.0
    height.inputs["From Max"].default_value = 1.0
    links.new(xyz.outputs["Z"], height.inputs["Value"])
    up = height.outputs[0]
    _seen_or_light(nodes, links, _sky_ramp(nodes, links, up, cfg["seen"]),
                   _sky_ramp(nodes, links, up, cfg["light"]),
                   bg.inputs["Color"])
    bg.inputs["Strength"].default_value = 1.0
    say("sky", "style")


def set_panorama(scene, cfg):
    """A 360° picture as the sky: it is seen behind the model and lights it."""
    world = bpy.data.worlds.new("IngeTrazo panorama")
    scene.world = world
    if hasattr(world, "use_nodes"):
        world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    bg = nodes.get("Background") or nodes.new("ShaderNodeBackground")
    coord = nodes.new("ShaderNodeTexCoord")
    turn = nodes.new("ShaderNodeMapping")
    turn.name = "IngeTrazo turn"
    turn.vector_type = "POINT"
    picture = nodes.new("ShaderNodeTexEnvironment")
    picture.image = bpy.data.images.load(cfg["path"])
    links.new(coord.outputs["Generated"], turn.inputs["Vector"])
    links.new(turn.outputs["Vector"], picture.inputs["Vector"])
    links.new(picture.outputs["Color"], bg.inputs["Color"])
    turn_panorama(scene, cfg)
    say("sky", "panorama")


def turn_panorama(scene, cfg):
    """Blender looks for the middle of the picture at +X, the viewport at +Y
    plus the rotation (core/panorama_backdrop.py)."""
    nodes = scene.world.node_tree.nodes
    turn = nodes.get("IngeTrazo turn")
    if turn is None:
        return
    turn.inputs["Rotation"].default_value = (
        0.0, 0.0, -math.radians(90.0 + float(cfg["rotation"])))
    nodes["Background"].inputs["Strength"].default_value = float(
        cfg["strength"])


def set_plain_world(scene, color, strength, name):
    """A sky of one colour: the dark blue of a night, the grey of an
    overcast day (the whole sky lights the scene evenly)."""
    world = bpy.data.worlds.new(f"IngeTrazo {name}")
    scene.world = world
    if hasattr(world, "use_nodes"):
        world.use_nodes = True
    bg = (world.node_tree.nodes.get("Background")
          or world.node_tree.nodes.new("ShaderNodeBackground"))
    bg.inputs["Color"].default_value = (*color, 1.0)
    bg.inputs["Strength"].default_value = strength
    say("sky", name)


def add_moon(scene):
    """A faint cold key light from high up, so a night still has shape."""
    light = bpy.data.lights.new("IngeTrazo moon", type="SUN")
    light.energy = 0.08
    light.color = (0.7, 0.8, 1.0)
    light.angle = math.radians(1.0)
    moon = bpy.data.objects.new("IngeTrazo moon", light)
    scene.collection.objects.link(moon)
    moon.rotation_euler = Vector((0.3, -0.4, 0.86)).normalized().to_track_quat(
        "Z", "Y").to_euler()


def white_balance(view, kelvin):
    """The light of ``kelvin`` comes out white, as with a camera's white
    balance (Blender 4.3 on; an older one says so and renders as always)."""
    if not kelvin:
        return
    if not hasattr(view, "white_balance_temperature"):
        say("no white balance")
        return
    view.use_white_balance = True
    view.white_balance_temperature = float(kelvin)
    say("white balance", int(kelvin))


def area_axes(d):
    """The two sides of an area light that shines along ``d`` — as
    core.render_blender.area_axes lays them (tests check they agree)."""
    back = -Vector(d).normalized()
    hint = Vector((0.0, 1.0, 0.0)) if abs(back.y) < 0.99 \
        else Vector((1.0, 0.0, 0.0))
    y = (hint - hint.dot(back) * back).normalized()
    return y.cross(back), y, back


def add_lights(scene, lights):
    """The lights placed in IngeTrazo's Render panel: point lights (a bulb,
    a lantern), spots (a lamp post head, a reflector) and area lights (a
    ceiling panel, a light box, a window's glow) in real watts."""
    kinds = {"spot": "SPOT", "area": "AREA"}
    for i, lt in enumerate(lights):
        kind = kinds.get(lt["kind"], "POINT")
        data = bpy.data.lights.new(f"IngeTrazo light {i + 1}", type=kind)
        data.energy = float(lt["power"])
        data.color = tuple(lt["color"])
        if hasattr(data, "shadow_soft_size") and kind != "AREA":
            data.shadow_soft_size = 0.08          # a lamp, not a point
        if kind == "SPOT":
            data.spot_size = math.radians(float(lt["angle"]))
            data.spot_blend = 0.35
        obj = bpy.data.objects.new(lt.get("name") or data.name, data)
        scene.collection.objects.link(obj)
        obj.location = Vector(lt["pos"])
        if kind == "AREA":
            _reach_far(data)
            data.shape = "RECTANGLE"
            data.size, data.size_y = (float(v) for v in lt.get(
                "size", (1.2, 0.6))[:2])
            # An area light shines along its local -Z, its rectangle
            # across local X and Y.
            x, y, z = area_axes(lt["dir"])
            obj.matrix_world = Matrix.Translation(Vector(lt["pos"])) @ \
                Matrix((x, y, z)).transposed().to_4x4()
        elif kind == "SPOT":
            # A spot shines along its local -Z.
            d = Vector(lt["dir"]).normalized()
            obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    if lights:
        say("lights", len(lights))


#: Watts of an area light that lights as much as one side of a glowing
#: surface of strength 1 and 1 m² (π: measured in Cycles, which lights
#: with both).
GLOW_WATTS = math.pi
#: The glowing pieces that get a light of their own in EEVEE, at most:
#: the brightest (strength × area) first.
GLOW_LIGHTS = 64


def _glow(mat):
    """How strongly a material shines (its Emission Strength, the colour's
    brightest channel times it), and its colour; ``(0, None)`` if it does
    not."""
    if mat is None or not mat.node_tree:
        return 0.0, None
    bsdf = next((n for n in mat.node_tree.nodes
                 if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return 0.0, None
    strength = bsdf.inputs.get("Emission Strength")
    color = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
    if strength is None or color is None:
        return 0.0, None
    s = float(strength.default_value)
    rgb = (1.0, 1.0, 1.0) if color.links else tuple(color.default_value)[:3]
    top = max(rgb)
    if s <= 0.0 or top <= 1e-4:
        return 0.0, None
    return s * top, tuple(c / top for c in rgb)


def _reach_far(data):
    """EEVEE leaves out where a light is weak, and a weak lamp lit nothing
    3 m away (a 6 W panel on a ceiling). Cycles ignores it."""
    if hasattr(data, "use_custom_distance"):
        data.use_custom_distance = True
        data.cutoff_distance = 1000.0


def glow_lights(scene):
    """EEVEE only lights the model with a glowing surface it sees on the
    screen: a lamp, a LED strip, a screen out of the frame lit nothing.
    Each glowing piece gets a light as strong as the surface would be in
    Cycles: a flat one, an area light over it; a round one (a globe), a
    point light in its middle. The surface still shows as it glows."""
    import bmesh
    pieces = []
    for obj in [o for o in scene.objects if o.type == "MESH"]:
        glows = [_glow(m) for m in obj.data.materials]
        if not any(g for g, _c in glows):
            continue
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.transform(obj.matrix_world)
        seen = set()
        for face in bm.faces:
            if face.index in seen or not glows[face.material_index][0]:
                continue
            slot = face.material_index
            island, todo = [], [face]
            seen.add(face.index)
            while todo:
                f = todo.pop()
                island.append(f)
                for e in f.edges:
                    for g in e.link_faces:
                        if g.index not in seen and g.material_index == slot:
                            seen.add(g.index)
                            todo.append(g)
            area = sum(f.calc_area() for f in island)
            if area < 1e-6:
                continue
            normal = sum((f.normal * f.calc_area() for f in island),
                         Vector()) / area
            middle = sum((f.calc_center_median() * f.calc_area()
                          for f in island), Vector()) / area
            pts = [v.co.copy() for f in island for v in f.verts]
            strength, rgb = glows[slot]
            pieces.append((strength * area, strength, area, normal, middle,
                           pts, rgb))
        bm.free()
    pieces.sort(key=lambda p: -p[0])
    for i, (_w, strength, area, normal, middle, pts, rgb) in enumerate(
            pieces[:GLOW_LIGHTS]):
        flat = normal.length > 0.9
        data = bpy.data.lights.new(f"IngeTrazo glow {i + 1}",
                                   type="AREA" if flat else "POINT")
        data.energy = strength * area * GLOW_WATTS
        data.color = rgb
        _reach_far(data)
        obj = bpy.data.objects.new(data.name, data)
        scene.collection.objects.link(obj)
        if flat:
            x, y, z = area_axes(normal)
            xs = [(p - middle).dot(x) for p in pts]
            ys = [(p - middle).dot(y) for p in pts]
            data.shape = "RECTANGLE"
            data.size = max(max(xs) - min(xs), 0.01)
            data.size_y = max(max(ys) - min(ys), 0.01)
            # 2 cm in front of the surface: closer, EEVEE shades it with it.
            centre = middle + x * (max(xs) + min(xs)) / 2 \
                + y * (max(ys) + min(ys)) / 2 + normal.normalized() * 0.02
            obj.matrix_world = Matrix.Translation(centre) @ \
                Matrix((x, y, z)).transposed().to_4x4()
        else:
            data.shadow_soft_size = max(math.sqrt(area / (4 * math.pi)),
                                        0.01)
            obj.location = middle
            if hasattr(data, "use_shadow"):
                data.use_shadow = False      # it sits inside its own globe
    if pieces:
        say("glow lights", min(len(pieces), GLOW_LIGHTS))


#: The ground's squares, at most (m). EEVEE loses the sun's shadow map on
#: very large triangles: a single square of 4 km put the ground near the
#: camera in a false shadow, lit by the blue sky alone (#1698).
GROUND_CELL = 250.0


def add_ground(scene, z, size, color, shadows_only=False):
    cuts = max(1, min(256, math.ceil(size / GROUND_CELL)))
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=cuts,
                                    y_subdivisions=cuts, size=size,
                                    location=(0.0, 0.0, z))
    ground = bpy.context.active_object
    ground.name = "IngeTrazo ground"
    if shadows_only and hasattr(ground, "is_shadow_catcher"):
        ground.is_shadow_catcher = True
    mat = bpy.data.materials.new("IngeTrazo ground")
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.9
    ground.data.materials.append(mat)


def _hides(obj, planes):
    """``"all"`` when the cuts hide the whole object, ``"none"`` when they
    hide none of it, else ``"some"``: by the corners of its box."""
    corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    some = False
    for point, normal in planes:
        side = [normal.dot(c - point) for c in corners]
        if min(side) > 1e-6:
            return "all"
        if max(side) > 1e-6:
            some = True
    return "some" if some else "none"


def _bisect(obj, planes, skip=None):
    """Cut away what lies on the hidden side of each plane — the side its
    normal points to, as core.section keeps it."""
    import bmesh
    if obj.data.users > 1:                     # instances share it
        obj.data = obj.data.copy()
    inv = obj.matrix_world.inverted()
    turn = obj.matrix_world.to_3x3().transposed()
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for i, (point, normal) in enumerate(planes):
        if i == skip:
            continue
        no = turn @ normal
        if no.length < 1e-12:
            continue
        bmesh.ops.bisect_plane(
            bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            plane_co=inv @ point, plane_no=no.normalized(), dist=1e-6,
            clear_outer=True)
    bm.to_mesh(obj.data)
    bm.free()


def cut_model(scene, cuts):
    """The section the view shows (#289): the model is cut by the active
    section plane and the section box, and each cut gets the fill the view
    paints in it — clipped by the other cuts, as the view clips it. The
    face-me figures stay whole: they turn toward each camera."""
    planes = [(Vector(c["point"]), Vector(c["normal"]).normalized())
              for c in cuts]
    if not planes:
        return
    cut = hidden = 0
    for obj in [o for o in scene.objects if o.type == "MESH"]:
        if obj.get("ingetrazo_faceme") is not None:
            continue
        where = _hides(obj, planes)
        if where == "all":
            obj.hide_render = True
            hidden += 1
        elif where == "some":
            _bisect(obj, planes)
            cut += 1
    fills = 0
    for i, c in enumerate(cuts):
        if not c.get("fill"):
            continue
        fill = make_fill(scene, c, planes[i][1], f"IngeTrazo section {i + 1}")
        if fill is not None:
            _bisect(fill, planes, skip=i)
            fills += 1
    say("section", len(planes), "planes,", cut, "cut,", hidden, "hidden,",
        fills, "filled")


def make_fill(scene, cut, normal, name):
    """The fill of one cut: its triangles, a hair inside the solid so no
    face lying in the plane fights it, in a matte of the fill's colour."""
    import numpy as np
    tris = np.fromfile(cut["fill"], dtype="<f4").reshape(-1, 3)
    if not len(tris):
        return None
    tris = tris - np.asarray(normal, dtype="<f4") * 1e-4
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(tris.tolist(), [],
                     [(k, k + 1, k + 2) for k in range(0, len(tris), 3)])
    mesh.update()
    mat = bpy.data.materials.new(name)
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*cut["color"][:3], 1.0)
        bsdf.inputs["Roughness"].default_value = 0.9
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj


def _ground_light(scene, ground=None):
    """How bright a white matte floor is in full light under this scene's
    sun, sky and lights: a tiny render of the ground alone, looked at from
    above, with the same engine. Restores everything it changes."""
    if ground is None:
        ground = bpy.data.objects.get("IngeTrazo ground")
    r, view = scene.render, scene.view_settings
    kept = {"camera": scene.camera, "x": r.resolution_x,
            "y": r.resolution_y, "pct": r.resolution_percentage,
            "path": r.filepath, "format": r.image_settings.file_format,
            "mode": r.image_settings.color_mode,
            "transform": view.view_transform, "look": view.look,
            "exposure": view.exposure, "film": r.film_transparent}
    hidden = [o for o in scene.objects
              if o.type == "MESH" and o is not ground and not o.hide_render]
    for o in hidden:
        o.hide_render = True
    data = bpy.data.cameras.new("IngeTrazo probe")
    data.type, data.ortho_scale = "ORTHO", 1.0
    probe = bpy.data.objects.new("IngeTrazo probe", data)
    scene.collection.objects.link(probe)
    probe.location = ground.location + Vector((0.0, 0.0, 1.0))
    scene.camera = probe
    white = bpy.data.materials.new("IngeTrazo probe")
    if hasattr(white, "use_nodes"):
        white.use_nodes = True
    nodes = white.node_tree.nodes
    lit = nodes.new("ShaderNodeBsdfDiffuse")
    lit.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    out = next(n for n in nodes if n.type == "OUTPUT_MATERIAL")
    white.node_tree.links.new(lit.outputs[0], out.inputs["Surface"])
    own = ground.data.materials[0]
    ground.data.materials[0] = white
    r.resolution_x = r.resolution_y = 8
    r.resolution_percentage = 100
    r.film_transparent = False
    r.image_settings.file_format = "OPEN_EXR"
    r.image_settings.color_mode = "RGB"
    view.view_transform, view.exposure = "Standard", 0.0
    view.look = "None"
    path = os.path.join(os.path.dirname(kept["path"]) or ".",
                        "ground-probe.exr")
    r.filepath = path
    try:
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(path)
        px = list(img.pixels)
        bpy.data.images.remove(img)
        n = max(1, len(px) // 4)
        light = (0.2126 * sum(px[0::4]) + 0.7152 * sum(px[1::4])
                 + 0.0722 * sum(px[2::4])) / n
    finally:
        ground.data.materials[0] = own
        for o in hidden:
            o.hide_render = False
        scene.camera = kept["camera"]
        bpy.data.objects.remove(probe)
        bpy.data.materials.remove(white)
        r.resolution_x, r.resolution_y = kept["x"], kept["y"]
        r.resolution_percentage = kept["pct"]
        r.filepath = kept["path"]
        r.image_settings.file_format = kept["format"]
        r.image_settings.color_mode = kept["mode"]
        r.film_transparent = kept["film"]
        view.view_transform, view.look = kept["transform"], kept["look"]
        view.exposure = kept["exposure"]
        try:
            os.remove(path)
        except OSError:
            pass
    return light


# ---- The photo around the model ----------------------------------------------
# The drone survey and the reference images (an orthophoto under the model,
# a plan to trace over) come as the view shows them: in the colours of the
# photo, which already has its day's sun in it. Lit from scratch like the
# model they would come out shaded twice. In the day render each texel
# glows with the light that shows it in its own colour under the look
# (``day_curve``), and part of that light (``sun_share``) comes instead
# from the sun and sky on a level floor, measured: so where the model
# casts a shadow on the photo, that part goes and the shadow shows. They
# cast none themselves, and the survey's slopes take no shading of their
# own: its diffuse part looks straight up.

#: The survey's colour where an atlas is missing: the view's neutral clay.
SURVEY_CLAY = (0.33, 0.31, 0.27)
#: The day curve's light, divided by this, fits a curve node's 0..1.
BACKDROP_CURVE_TOP = 13.0
#: The name of the photo's day curve node (see :func:`tune_backdrop`).
DAY_CURVE_NODE = "IngeTrazo day curve"
#: The lights :func:`tune_backdrop` measures the look with.
TUNE_LIGHTS = (0.0, 0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2,
               0.3, 0.4, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.5, 6.0, 8.0, 10.0,
               13.0)


def _load_picture(path):
    try:
        return bpy.data.images.load(path, check_existing=True)
    except (RuntimeError, OSError):
        say("no backdrop picture", os.path.basename(path))
        return None


def _day_curve(nodes, links, color, points):
    """``color`` (linear texel) → the light that shows it as it is."""
    curve = nodes.new("ShaderNodeRGBCurve")
    curve.name = curve.label = DAY_CURVE_NODE
    mapping = curve.mapping
    combined = mapping.curves[3]
    pts = [(float(x), max(0.0, min(1.0, float(y) / BACKDROP_CURVE_TOP)))
           for x, y in points]
    while len(combined.points) < len(pts):
        combined.points.new(0.5, 0.5)
    for point, (x, y) in zip(combined.points, pts):
        point.location = (x, y)
        point.handle_type = "VECTOR"
    mapping.update()
    links.new(color, curve.inputs["Color"])
    light = nodes.new("ShaderNodeVectorMath")
    light.operation = "SCALE"
    links.new(curve.outputs["Color"], light.inputs[0])
    light.inputs["Scale"].default_value = BACKDROP_CURVE_TOP
    return light.outputs["Vector"]


def _up(nodes):
    up = nodes.new("ShaderNodeCombineXYZ")
    up.inputs["Z"].default_value = 1.0
    return up.outputs[0]


def backdrop_material(name, image, cfg, day, full, level, opacity=1.0):
    """The material of a piece of the photo (see above). ``day``: the
    glow; otherwise it is lit like the model, a plain matte picture.
    ``full``: how bright a white level floor is in full light here.
    ``level``: shaded as a level floor (the survey, an orthophoto)."""
    mat = bpy.data.materials.new(name)
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    for node in list(nodes):
        nodes.remove(node)
    out = nodes.new("ShaderNodeOutputMaterial")
    alpha = None
    if image is not None:
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.extension = "EXTEND"
        color = tex.outputs["Color"]
        if image.depth in (32, 64, 128) or opacity < 0.999:
            alpha = tex.outputs["Alpha"]
    else:
        rgb = nodes.new("ShaderNodeRGB")
        rgb.outputs[0].default_value = (*SURVEY_CLAY, 1.0)
        color = rgb.outputs[0]
    if day:
        light = _day_curve(nodes, links, color, cfg.get("day_curve") or
                           [[0.0, 0.0], [1.0, 1.0]])
        glow = light
        lit = None
        share = float(cfg.get("sun_share", 0.6))
        if level and full > 1e-6 and share > 0.0:
            # The albedo that gives ``share`` of the light under the sun
            # (no more than white), the glow the rest.
            want = nodes.new("ShaderNodeVectorMath")
            want.operation = "SCALE"
            links.new(light, want.inputs[0])
            want.inputs["Scale"].default_value = share / full
            albedo = nodes.new("ShaderNodeVectorMath")
            albedo.operation = "MINIMUM"
            links.new(want.outputs["Vector"], albedo.inputs[0])
            albedo.inputs[1].default_value = (1.0, 1.0, 1.0)
            given = nodes.new("ShaderNodeVectorMath")
            given.operation = "SCALE"
            links.new(albedo.outputs["Vector"], given.inputs[0])
            given.inputs["Scale"].default_value = full
            rest = nodes.new("ShaderNodeVectorMath")
            rest.operation = "SUBTRACT"
            links.new(light, rest.inputs[0])
            links.new(given.outputs["Vector"], rest.inputs[1])
            glow = rest.outputs["Vector"]
            lit = nodes.new("ShaderNodeBsdfDiffuse")
            links.new(albedo.outputs["Vector"], lit.inputs["Color"])
            links.new(_up(nodes), lit.inputs["Normal"])
        emit = nodes.new("ShaderNodeEmission")
        links.new(glow, emit.inputs["Color"])
        # Its glow is what the camera (and a mirror) sees, not a lamp: in
        # Cycles a few hundred square metres of it would light the model
        # from below.
        path = nodes.new("ShaderNodeLightPath")
        seen = nodes.new("ShaderNodeMath")
        seen.operation = "MAXIMUM"
        links.new(path.outputs["Is Camera Ray"], seen.inputs[0])
        links.new(path.outputs["Is Glossy Ray"], seen.inputs[1])
        links.new(seen.outputs[0], emit.inputs["Strength"])
        shader = emit.outputs[0]
        if lit is not None:
            both = nodes.new("ShaderNodeAddShader")
            links.new(emit.outputs[0], both.inputs[0])
            links.new(lit.outputs[0], both.inputs[1])
            shader = both.outputs[0]
    else:
        lit = nodes.new("ShaderNodeBsdfDiffuse")
        links.new(color, lit.inputs["Color"])
        if level:
            links.new(_up(nodes), lit.inputs["Normal"])
        shader = lit.outputs[0]
    if alpha is not None or opacity < 0.999:
        fac = nodes.new("ShaderNodeMath")
        fac.operation = "MULTIPLY"
        if alpha is not None:
            links.new(alpha, fac.inputs[0])
        else:
            fac.inputs[0].default_value = 1.0
        fac.inputs[1].default_value = float(opacity)
        clear = nodes.new("ShaderNodeBsdfTransparent")
        mix = nodes.new("ShaderNodeMixShader")
        links.new(fac.outputs[0], mix.inputs[0])
        links.new(clear.outputs[0], mix.inputs[1])
        links.new(shader, mix.inputs[2])
        shader = mix.outputs[0]
        for attr, value in (("blend_method", "HASHED"),):
            if hasattr(mat, attr):
                try:
                    setattr(mat, attr, value)
                except (TypeError, ValueError):
                    pass
    links.new(shader, out.inputs["Surface"])
    # Cycles would sample every glowing triangle of the survey as a lamp.
    cyc = getattr(mat, "cycles", None)
    if cyc is not None:
        if hasattr(cyc, "emission_sampling"):
            cyc.emission_sampling = "NONE"
        elif hasattr(cyc, "sample_as_light"):
            cyc.sample_as_light = False
    if hasattr(mat, "shadow_method"):        # EEVEE before 4.2
        try:
            mat.shadow_method = "NONE"
        except (TypeError, ValueError):
            pass
    return mat


def _no_shadow(obj):
    """The photo casts no shadow: its own are in the picture."""
    if hasattr(obj, "visible_shadow"):
        obj.visible_shadow = False
    elif hasattr(obj, "cycles_visibility"):
        obj.cycles_visibility.shadow = False


def add_backdrop(scene, cfg, ambience):
    """Build the survey, the reference images and the base map or the
    3D terrain of the job's ``backdrop``; the objects made."""
    if not cfg:
        return []
    day = ambience == "day"
    full = 0.0
    if day:
        full = _white_floor_light(scene, cfg.get("low") or 0.0)
        say("backdrop light", round(full, 4))
    made = []
    for i, im in enumerate(cfg.get("images") or []):
        image = _load_picture(im["texture"])
        if image is None:
            continue
        mesh = bpy.data.meshes.new(f"IngeTrazo image {i}")
        mesh.from_pydata([tuple(c) for c in im["corners"]], [],
                         [(0, 1, 2, 3)])
        uv = mesh.uv_layers.new(name="UVMap")
        for loop, coord in zip(uv.data, ((0, 0), (1, 0), (1, 1), (0, 1))):
            loop.uv = coord
        mesh.materials.append(backdrop_material(
            f"IngeTrazo image {i}", image, cfg, day, full,
            bool(im.get("flat")), float(im.get("opacity", 1.0))))
        obj = bpy.data.objects.new(im.get("name") or f"Image {i}", mesh)
        scene.collection.objects.link(obj)
        _no_shadow(obj)
        made.append(obj)
    survey = cfg.get("survey")
    if survey:
        obj = _survey_object(scene, survey, cfg, day, full)
        if obj is not None:
            made.append(obj)
    # The base map or the 3D terrain under it all: meshes in the survey's
    # form, with a name and the map's opacity.
    for ground in cfg.get("maps") or []:
        obj = _survey_object(scene, ground, cfg, day, full)
        if obj is not None:
            made.append(obj)
    say("backdrop", len(made))
    return made


def _survey_object(scene, cfg, backdrop, day, full):
    import numpy as np
    pos = np.fromfile(cfg["pos"], dtype="<f4")
    uv = np.fromfile(cfg["uv"], dtype="<f4").reshape(-1, 2)
    tri = np.fromfile(cfg["tri"], dtype="<u4").reshape(-1, 3)
    if not len(tri):
        return None
    name = cfg.get("name") or "IngeTrazo survey"
    opacity = float(cfg.get("opacity", 1.0))
    mesh = bpy.data.meshes.new(name)
    mesh.vertices.add(len(pos) // 3)
    mesh.vertices.foreach_set("co", pos)
    mesh.loops.add(tri.size)
    mesh.loops.foreach_set("vertex_index", tri.reshape(-1).astype(np.int32))
    mesh.polygons.add(len(tri))
    mesh.polygons.foreach_set(
        "loop_start", np.arange(0, tri.size, 3, dtype=np.int32))
    try:                                     # Blender before 4.0
        mesh.polygons.foreach_set(
            "loop_total", np.full(len(tri), 3, dtype=np.int32))
    except (AttributeError, RuntimeError, TypeError):
        pass
    layer = mesh.uv_layers.new(name="UVMap")
    layer.data.foreach_set("uv", uv[tri.reshape(-1)].reshape(-1))
    index = np.zeros(len(tri), dtype=np.int32)
    for i, part in enumerate(cfg.get("materials") or []):
        image = _load_picture(part["texture"]) if part.get("texture") else None
        mesh.materials.append(backdrop_material(
            f"{name} {i}", image, backdrop, day, full, True, opacity))
        index[part["start"]:part["start"] + part["count"]] = i
    mesh.polygons.foreach_set("material_index", index)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    _no_shadow(obj)
    ratio = float(cfg.get("decimate", 1.0))
    if ratio < 1.0:
        mod = obj.modifiers.new("Lighter", "DECIMATE")
        mod.ratio = ratio
        say("survey decimated", ratio)
    return obj


def _look_response(scene, scale=1.0):
    """What the scene's colour management (view transform, look,
    exposure, white balance: all of it as it is now) shows each light of
    :data:`TUNE_LIGHTS` (times ``scale``) as: ``[(r, g, b)]`` on the
    screen, 0..1. A tiny
    render of a row of glowing patches, alone and without the compositor
    (a vignette would darken them). Restores everything it changes."""
    import numpy as np
    r, n = scene.render, len(TUNE_LIGHTS)
    kept = (scene.camera, r.resolution_x, r.resolution_y,
            r.resolution_percentage, r.filepath, r.image_settings.file_format,
            r.image_settings.color_mode, r.image_settings.color_depth,
            r.film_transparent, getattr(r, "use_compositing", None))
    cyc = getattr(scene, "cycles", None)
    kept_cycles = ((cyc.samples, cyc.use_denoising)
                   if cyc is not None and scene.render.engine == "CYCLES" else None)
    hidden = [o for o in scene.objects if not o.hide_render
              and o.type in ("MESH", "CURVE", "FONT", "SURFACE", "META",
                             "VOLUME", "POINTCLOUD", "CURVES")]
    for o in hidden:
        o.hide_render = True
    mesh = bpy.data.meshes.new("IngeTrazo look probe")
    verts, faces = [], []
    for i in range(n):
        k = len(verts)
        verts += [(i, 0, 0), (i + 1, 0, 0), (i + 1, 1, 0), (i, 1, 0)]
        faces.append((k, k + 1, k + 2, k + 3))
    mesh.from_pydata(verts, [], faces)
    mats = []
    for i, light in enumerate(TUNE_LIGHTS):
        mat = bpy.data.materials.new(f"IngeTrazo look probe {i}")
        if hasattr(mat, "use_nodes"):
            mat.use_nodes = True
        nodes = mat.node_tree.nodes
        for node in list(nodes):
            nodes.remove(node)
        emit = nodes.new("ShaderNodeEmission")
        emit.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
        emit.inputs["Strength"].default_value = float(light) * scale
        out = nodes.new("ShaderNodeOutputMaterial")
        mat.node_tree.links.new(emit.outputs[0], out.inputs["Surface"])
        mesh.materials.append(mat)
        mats.append(mat)
    mesh.polygons.foreach_set("material_index", list(range(n)))
    probe = bpy.data.objects.new("IngeTrazo look probe", mesh)
    probe.location = (0.0, 0.0, -1e4)
    scene.collection.objects.link(probe)
    data = bpy.data.cameras.new("IngeTrazo look probe")
    data.type, data.ortho_scale, data.sensor_fit = "ORTHO", float(n), "HORIZONTAL"
    cam = bpy.data.objects.new("IngeTrazo look probe", data)
    cam.location = (n / 2.0, 0.5, -1e4 + 1.0)
    scene.collection.objects.link(cam)
    path = os.path.join(os.path.dirname(kept[4]) or ".", "look-probe.png")
    out = []
    try:
        scene.camera = cam
        r.resolution_x, r.resolution_y, r.resolution_percentage = 8 * n, 8, 100
        r.filepath = path
        r.image_settings.file_format = "PNG"
        r.image_settings.color_mode = "RGB"
        r.image_settings.color_depth = "16"
        r.film_transparent = False
        if kept[9] is not None:
            r.use_compositing = False
        if kept_cycles is not None:
            cyc.samples, cyc.use_denoising = 4, False
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(path)
        try:
            img.colorspace_settings.name = "Non-Color"     # the screen's values as they are
        except TypeError:
            pass
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)
        bpy.data.images.remove(img)
        for i in range(n):
            out.append(tuple(float(v) for v in px[h // 2, 8 * i + 4, :3]))
    finally:
        (scene.camera, r.resolution_x, r.resolution_y, r.resolution_percentage,
         r.filepath, r.image_settings.file_format, r.image_settings.color_mode,
         r.image_settings.color_depth, r.film_transparent) = kept[:9]
        if kept[9] is not None:
            r.use_compositing = kept[9]
        if kept_cycles is not None:
            cyc.samples, cyc.use_denoising = kept_cycles
        for o in hidden:
            o.hide_render = False
        bpy.data.objects.remove(probe)
        bpy.data.objects.remove(cam)
        bpy.data.meshes.remove(mesh)
        bpy.data.cameras.remove(data)
        for mat in mats:
            bpy.data.materials.remove(mat)
        try:
            os.remove(path)
        except OSError:
            pass
    return out


def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def tune_backdrop(scene):
    """The photo's day curves (see :func:`backdrop_material`) made again for
    the colour management the scene has now: a program that builds the
    scene with a look, an exposure or a white balance of its own (Render
    Studio) shows the photo in its colours too, not darker. Per channel, so
    a white balance is undone on it as well. Returns how many it tuned."""
    curves = [n for m in bpy.data.materials if m.node_tree is not None
              for n in m.node_tree.nodes if n.name == DAY_CURVE_NODE]
    if not curves:
        return 0
    # The lights the day curve was made for are for an exposure of -0.6;
    # another exposure (Render Studio's automatic one went to -3.3 under a
    # bright sky) needs them as many stops brighter or darker.
    scale = 2.0 ** (-float(scene.view_settings.exposure) - 0.6)
    shown = _look_response(scene, scale)
    top = BACKDROP_CURVE_TOP
    channels = []
    for c in range(3):
        pts, last = [], -1.0
        for light, rgb in zip(TUNE_LIGHTS, shown):
            x = _srgb_to_linear(max(0.0, min(1.0, rgb[c])))
            if x > last + 1e-4:
                pts.append((x, min(1.0, light / top)))
                last = x
        if not pts or pts[0][0] > 0.0:
            pts.insert(0, (0.0, 0.0))
        if pts[-1][0] < 1.0:
            pts.append((1.0, min(1.0, TUNE_LIGHTS[-1] / top)))
        channels.append(pts)
    for node in curves:
        for link in node.outputs["Color"].links:        # the light is the curve's 0..1 times this
            after = link.to_node
            if after.bl_idname == "ShaderNodeVectorMath" and after.operation == "SCALE":
                after.inputs["Scale"].default_value = top * scale
        mapping = node.mapping
        for c, pts in enumerate(channels):
            curve = mapping.curves[c]
            while len(curve.points) > 2:
                curve.points.remove(curve.points[-1])
            while len(curve.points) < len(pts):
                curve.points.new(0.5, 0.5)
            for point, (x, y) in zip(curve.points, pts):
                point.location = (x, y)
                point.handle_type = "VECTOR"
        combined = mapping.curves[3]
        while len(combined.points) > 2:
            combined.points.remove(combined.points[-1])
        combined.points[0].location = (0.0, 0.0)
        combined.points[1].location = (1.0, 1.0)
        mapping.update()
    say("backdrop tuned to the look", len(curves),
        "white shows", tuple(round(v, 3) for v in shown[-1]))
    return len(curves)


def _white_floor_light(scene, z):
    """:func:`_ground_light` without a ground of the job's: on a level
    floor put there for the measure and taken away after."""
    ground = bpy.data.objects.get("IngeTrazo ground")
    if ground is not None:
        return _ground_light(scene, ground)
    mesh = bpy.data.meshes.new("IngeTrazo floor probe")
    mesh.from_pydata([(-1, -1, z), (1, -1, z), (1, 1, z), (-1, 1, z)], [],
                     [(0, 1, 2, 3)])
    mat = bpy.data.materials.new("IngeTrazo floor probe")
    mesh.materials.append(mat)
    floor = bpy.data.objects.new("IngeTrazo floor probe", mesh)
    scene.collection.objects.link(floor)
    try:
        return _ground_light(scene, floor)
    finally:
        bpy.data.objects.remove(floor)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(mat)


def shadows_only_eevee(scene):
    """EEVEE has no shadow catcher: over a transparent background or a 360° picture the
    ground becomes black as transparent as it is lit — a white matte floor
    as bright as in full light is clear, one in a shadow as dark as the
    shadow is. Full light is measured first (:func:`_ground_light`). The
    model still sees the grey ground it had: its light bounces as before."""
    ground = bpy.data.objects.get("IngeTrazo ground")
    if ground is None:
        return
    full = _ground_light(scene)
    if full <= 1e-6:
        ground.hide_render = True
        return
    mat = ground.data.materials[0]
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    out = _output(mat)
    if out is None:
        return
    ground_look = out.inputs["Surface"].links[0].from_socket
    lit = nodes.new("ShaderNodeBsdfDiffuse")
    lit.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    rgb = nodes.new("ShaderNodeShaderToRGB")
    links.new(lit.outputs[0], rgb.inputs[0])
    grey = nodes.new("ShaderNodeRGBToBW")
    links.new(rgb.outputs["Color"], grey.inputs[0])
    dark = nodes.new("ShaderNodeMapRange")       # full → 0, black → 1
    dark.inputs["From Min"].default_value = full
    dark.inputs["From Max"].default_value = 0.0
    dark.clamp = True
    links.new(grey.outputs[0], dark.inputs["Value"])
    clear = nodes.new("ShaderNodeBsdfTransparent")
    black = nodes.new("ShaderNodeEmission")
    black.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    mix = nodes.new("ShaderNodeMixShader")
    links.new(dark.outputs[0], mix.inputs[0])
    links.new(clear.outputs[0], mix.inputs[1])
    links.new(black.outputs[0], mix.inputs[2])
    seen = nodes.new("ShaderNodeMixShader")
    links.new(nodes.new("ShaderNodeLightPath").outputs["Is Camera Ray"],
              seen.inputs[0])
    links.new(ground_look, seen.inputs[1])
    links.new(mix.outputs[0], seen.inputs[2])
    links.new(seen.outputs[0], out.inputs["Surface"])
    for attr, value in (("blend_method", "BLEND"),
                        ("surface_render_method", "BLENDED")):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, value)
            except (TypeError, ValueError):
                pass
    say("ground light", round(full, 4))


def set_samples(scene, samples):
    if scene.render.engine == "CYCLES":
        scene.cycles.samples = samples
    elif hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = samples


#: AMD graphics built into the processor (Radeon 780M, 680M, 890M, 8060S,
#: "Radeon Graphics", Vega 8…): Cycles through HIP can hang such a card and
#: take the whole desktop session down with it (seen on a Radeon 780M,
#: 08-12-2026), so Cycles renders those on the processor. Discrete cards
#: (RX, PRO, VII) are not matched. INGETRAZO_BLENDER_IGPU=1 uses them anyway.
#: The same test is in plugins/render_studio/engine_probe.py.
_IGPU = re.compile(r"Radeon(?:\(TM\))?\s+(?:\d{3}M|\d{4}S|Vega\b|Graphics\b)", re.I)
_DISCRETE = re.compile(r"\b(?:RX|PRO|VII)\b", re.I)


def integrated_amd(name):
    """True for an AMD graphics built into the processor, by its name."""
    name = str(name or "")
    return bool(_IGPU.search(name)) and not _DISCRETE.search(name)


def usable_gpus(devices, backend):
    """The devices of ``backend`` Cycles may render on: an integrated AMD
    through HIP is left out unless the user asked for it."""
    gpus = [d for d in devices if d.type == backend]
    if backend == "HIP" and os.environ.get("INGETRAZO_BLENDER_IGPU") != "1":
        gpus = [d for d in gpus if not integrated_amd(d.name)]
    return gpus


def set_engine(scene, engine, samples):
    if engine == "cycles":
        scene.render.engine = "CYCLES"
        scene.cycles.samples = samples
        scene.cycles.use_denoising = True
        try:                                   # use the GPU when there is one
            prefs = bpy.context.preferences.addons["cycles"].preferences
            for backend in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
                try:
                    prefs.compute_device_type = backend
                except TypeError:
                    continue
                prefs.get_devices()
                # prefs.devices lists every backend's devices: count only
                # this one's (with CUDA chosen, an AMD card shows as HIP).
                gpus = usable_gpus(prefs.devices, backend)
                if gpus:
                    for d in prefs.devices:
                        d.use = d in gpus or d.type == "CPU"
                    scene.cycles.device = "GPU"
                    say("device", backend)
                    break
        except Exception:                      # noqa: BLE001 — CPU is fine
            pass
    else:
        for name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            try:
                scene.render.engine = name
                break
            except TypeError:
                continue
        set_samples(scene, samples)
        eevee = scene.eevee
        for flag in ("use_shadows", "use_raytracing", "use_gtao",
                     "use_ssr", "use_ssr_refraction"):
            if hasattr(eevee, flag):
                setattr(eevee, flag, True)
    say("engine", scene.render.engine)


def main():
    job = load_job()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    engine = job.get("engine", "eevee")
    import_model(job["glb"], engine)
    apply_finishes(engine)
    cut_model(scene, job.get("section") or [])
    figures = find_figures()
    w, h = int(job["width"]), int(job["height"])
    set_camera(scene, job["camera"], w, h, job.get("dof"))
    if job.get("dof"):
        say("depth of field", round(scene.camera.data.dof.focus_distance, 3),
            "m, f/", job["dof"].get("fstop"))
    face_figures(figures, job["camera"])
    ambience = job.get("ambience", "day")
    sun_dir = job.get("sun") if ambience in ("day", "panorama") else None
    panorama = job.get("panorama")
    if ambience == "night":
        set_plain_world(scene, (0.010, 0.016, 0.035), 1.0, "night")
        add_moon(scene)
    elif ambience == "panorama" and panorama:
        if sun_dir is not None:
            add_sun(scene, sun_dir, float(job.get("sun_strength", 4.0)))
        set_panorama(scene, panorama)
    elif ambience == "overcast":
        set_plain_world(scene, (0.62, 0.66, 0.70), 1.0, "overcast")
    else:
        if sun_dir is not None:
            add_sun(scene, sun_dir, float(job.get("sun_strength", 4.0)),
                    float(job.get("sun_angle", 0.53)))
        if job.get("style_sky"):
            set_style_world(scene, job["style_sky"])
        else:
            set_world(scene, sun_dir)
    add_lights(scene, job.get("lights") or [])
    ground = job.get("ground")
    if ground:
        add_ground(scene, ground["z"], ground["size"], ground["color"],
                   bool(ground.get("shadows_only")))
    set_engine(scene, engine, int(job.get("samples", 64)))
    r = scene.render
    r.resolution_x, r.resolution_y, r.resolution_percentage = w, h, 100
    r.image_settings.file_format = "PNG"
    r.filepath = job["output"]
    # Transparent: no sky behind the model, and the ground only darkens
    # where a shadow falls on it (#100).
    r.film_transparent = bool(job.get("transparent"))
    if r.film_transparent:
        r.image_settings.color_mode = "RGBA"
        say("transparent")
    # A daylit scene under AgX washes out at exposure 0: step it down and
    # take the punchier look when this Blender has it.
    view = scene.view_settings
    view.exposure = float(job.get("exposure", -0.6))
    for look in ("AgX - Medium High Contrast", "Medium High Contrast",
                 "AgX - Punchy", "Punchy"):
        try:
            view.look = look
            break
        except TypeError:
            continue
    white_balance(view, job.get("white_balance"))
    # Blender 5 no longer prints per-sample progress in the background;
    # the stats handler still hears it («… | Sample 12/128» in Cycles,
    # «Rendering 12 / 64 samples» in EEVEE). Forward it for the dialog.
    last = {"text": None}

    def _stats(text, *_a):
        text = str(text)
        if text != last["text"]:
            last["text"] = text
            say("stats", text.replace("\n", " "))

    if hasattr(bpy.app.handlers, "render_stats"):
        bpy.app.handlers.render_stats.append(_stats)
    add_backdrop(scene, job.get("backdrop"), ambience)
    ground_obj = bpy.data.objects.get("IngeTrazo ground")
    if r.engine != "CYCLES":
        glow_lights(scene)
    if (ground_obj is not None and r.engine != "CYCLES"
            and (r.film_transparent
                 or bool((job.get("ground") or {}).get("shadows_only")))):
        shadows_only_eevee(scene)
    if job.get("serve"):
        serve(scene, figures, job.get("dof"))
        return
    passes = load_passes(job.get("passes"), scene)
    say("rendering", w, "x", h)
    bpy.ops.render.render(write_still=True)
    if job.get("blend"):
        bpy.ops.wm.save_as_mainfile(filepath=job["blend"])
        say("blend", job["blend"])
    if passes is not None:
        make_passes(passes, job, scene)
    say("done", job["output"])


def load_passes(cfg, scene):
    """Set up what the image's render has to measure for the passes; the
    module that makes them, or None when there are none to make."""
    if not cfg:
        return None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        sys.dont_write_bytecode = True         # the folder is the user's
        import render_passes
        render_passes.prepare(scene, cfg["wanted"])
        return render_passes
    except Exception as exc:                   # noqa: BLE001 — image first
        say("no passes", repr(exc))
        return None


def make_passes(passes, job, scene):
    cfg = job["passes"]
    wanted, names = cfg["wanted"], cfg["png"]
    say("passes", len(wanted))
    for make, args in (
            (passes.save_passes, (cfg["exr"], scene.view_settings.exposure)),
            (passes.extra_renders, (cfg["exr"] + ".tmp.exr",
                                    int(job.get("samples", 64))))):
        try:
            make(bpy, scene, wanted, names, *args, say)
        except Exception as exc:               # noqa: BLE001 — image first
            say("no passes", repr(exc))


def serve(scene, figures, dof=None):
    """Render each camera IngeTrazo sends until told to stop."""
    say("ready")
    r = scene.render
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            say("error", "bad request")
            continue
        if req.get("quit"):
            break
        w, h = int(req["width"]), int(req["height"])
        set_camera(scene, req["camera"], w, h, dof)
        face_figures(figures, req["camera"])
        if req.get("panorama"):
            turn_panorama(scene, req["panorama"])
        set_samples(scene, int(req.get("samples", 16)))
        r.resolution_x, r.resolution_y = w, h
        r.filepath = req["output"]
        say("rendering", w, "x", h)
        bpy.ops.render.render(write_still=True)
        say("done", req["output"])


main()
