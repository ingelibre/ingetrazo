# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The passes of Render with Blender: next to the image, the pictures an
image editor wants to retouch it with (flat colours per material or object,
depth, normals, the light split by kind…). Used by ``render_scene.py``,
INSIDE Blender.

- What Blender measures while it renders (depth, normals, occlusion, light,
  Cryptomatte) comes out of the SAME render: it is saved as a multilayer
  EXR, read back here and written as one PNG each. The EXR itself stays when
  Cryptomatte or a light pass was asked for: only there are they exact.
- The flat pictures (material and object colours, mask) and the shadows are
  quick renders of their own with every material swapped for a plain one:
  one sample in the middle of each pixel gives the pure colour a magic wand
  wants, in both engines, and glass counts as the pane it is.

Everything down to :func:`shadow_picture` is plain Python and numpy, so the
tests run it without a Blender. Reading the EXR here, and not with
OpenImageIO, is on purpose: not every Blender build brings its Python side.
"""
import colorsys
import os
import struct
import zlib

import numpy as np

#: What Blender 3.x and 4.x call the passes that 5.0 spells out.
_OLD_NAMES = {"AO": "Ambient Occlusion", "Env": "Environment",
              "Emit": "Emission"}
for _short, _long in (("Diff", "Diffuse"), ("Gloss", "Glossy"),
                      ("Trans", "Transmission")):
    for _s, _l in (("Dir", "Direct"), ("Ind", "Indirect"), ("Col", "Color")):
        _OLD_NAMES[_short + _s] = f"{_long} {_l}"

#: Passes that only make sense in the exact numbers of the EXR.
LIGHT = {"reflection", "diffuse", "direct", "indirect"}
#: Passes that are renders of their own (and "shadow", two of them).
FLAT = ("material_id", "object_id", "mask")
#: How far a crease darkens its surroundings (m): joints and corners, not
#: whole rooms.
AO_DISTANCE = 1.0


# ---- Files ---------------------------------------------------------------------

def write_png(path, image, bits=8):
    """``image`` (rows × columns × 3, 0..1) as it is, with no colour
    management between these numbers and the file's."""
    top = (1 << bits) - 1
    data = np.clip(np.nan_to_num(image), 0.0, 1.0) * top + 0.5
    h, w = data.shape[:2]
    rows = np.ascontiguousarray(data.astype(">u2" if bits == 16 else "u1"))
    rows = np.frombuffer(rows.tobytes(), np.uint8).reshape(h, -1)
    raw = np.hstack([np.zeros((h, 1), np.uint8), rows]).tobytes()

    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))

    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n"
                 + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, bits, 2,
                                              0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw, 6))
                 + chunk(b"IEND", b""))


def _header(data, at):
    """One EXR header: ``({name: value bytes}, where it ends)``."""
    out = {}
    while data[at]:
        end = data.index(b"\0", at)
        name = data[at:end]
        at = data.index(b"\0", end + 1) + 1               # past the type
        size, = struct.unpack_from("<i", data, at)
        out[name] = data[at + 4:at + 4 + size]
        at += 4 + size
    return out, at + 1


def _unzip(body, size):
    """An EXR ZIP block: deflated, the bytes split in two halves (the even
    ones first, then the odd) and each stored as the difference from the
    one before."""
    if len(body) == size:
        return body                                # did not get any smaller
    diff = np.frombuffer(zlib.decompress(body), np.uint8).astype(np.int64)
    diff[1:] -= 128
    raw = (np.cumsum(diff) & 255).astype(np.uint8)
    half = (size + 1) // 2
    out = np.empty(size, np.uint8)
    out[0::2], out[1::2] = raw[:half], raw[half:]
    return out.tobytes()


def read_exr(path):
    """``{pass: {channel: rows × columns floats}}`` of a scanline EXR, of one
    part or several, plain or ZIP — what :func:`save_exr` asks Blender for."""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"\x76\x2f\x31\x01":
        raise ValueError("not an EXR file")
    version, = struct.unpack_from("<I", data, 4)
    several = bool(version & 0x1000)
    at, parts = 8, []
    while True:
        head, at = _header(data, at)
        channels, i, raw = [], 0, head[b"channels"]
        while raw[i]:
            end = raw.index(b"\0", i)
            kind, = struct.unpack_from("<i", raw, end + 1)
            channels.append((raw[i:end].decode("utf-8", "replace"),
                             ("<u4", "<f2", "<f4")[kind]))
            i = end + 17
        x0, y0, x1, y1 = struct.unpack("<4i", head[b"dataWindow"])
        code = head[b"compression"][0]
        if code not in (0, 2, 3):
            raise ValueError(f"EXR compression {code}")
        w, h = x1 - x0 + 1, y1 - y0 + 1
        parts.append({"channels": channels, "w": w, "h": h, "y0": y0,
                      "lines": 16 if code == 3 else 1, "code": code,
                      "planes": [np.zeros((h, w), np.float32)
                                 for _c in channels]})
        if not several or not data[at]:
            at += several                        # an empty header ends them
            break
    for p in parts:
        n = -(-p["h"] // p["lines"])
        p["offsets"] = struct.unpack_from(f"<{n}Q", data, at)
        at += 8 * n
    out = {}
    for p in parts:
        w = p["w"]
        stride = sum(int(t[2]) * w for _n, t in p["channels"])
        for where in p["offsets"]:
            where += 4 * several                     # the part's number
            y, size = struct.unpack_from("<ii", data, where)
            y -= p["y0"]
            rows = min(p["lines"], p["h"] - y)
            body = data[where + 8:where + 8 + size]
            if p["code"]:
                body = _unzip(body, stride * rows)
            block = np.frombuffer(body, np.uint8).reshape(rows, stride)
            x = 0
            for (_n, t), plane in zip(p["channels"], p["planes"]):
                wide = int(t[2]) * w
                plane[y:y + rows] = np.frombuffer(
                    block[:, x:x + wide].tobytes(), t).reshape(rows, w)
                x += wide
        for (name, _t), plane in zip(p["channels"], p["planes"]):
            bits = name.split(".")
            kind = bits[-2] if len(bits) > 1 else ""
            out.setdefault(_OLD_NAMES.get(kind, kind), {})[bits[-1]] = plane
    return out


# ---- From numbers to pictures ----------------------------------------------------

def flat_color(i):
    """The ``i``-th of a run of colours far from their neighbours, never a
    grey (that is the ground) nor black (the sky)."""
    hue = (i * 0.618033988749895) % 1.0
    sat = (0.85, 0.55, 1.0)[i // 5 % 3]
    val = (0.95, 0.70, 0.50)[i // 3 % 3]
    return tuple(round(c * 255) / 255
                 for c in colorsys.hsv_to_rgb(hue, sat, val))


def _stack(layer, names):
    return np.dstack([layer[n] for n in names])


def _light(layers, kind, which):
    """What ``kind`` of surface (Diffuse, Glossy, Transmission) adds to the
    image through ``which`` light; EEVEE has only «Direct», with it all."""
    color = layers.get(kind + " Color")
    total = 0.0
    for w in which:
        light = layers.get(f"{kind} {w}")
        if color is not None and light is not None:
            total = total + _stack(light, "RGB") * _stack(color, "RGB")
    return total


def _to_screen(linear, exposure):
    """Light values as a picture to look at (sRGB), as bright as the image."""
    v = np.clip(np.nan_to_num(linear) * 2.0 ** exposure, 0.0, 1.0)
    return np.where(v <= 0.0031308, v * 12.92,
                    1.055 * v ** (1 / 2.4) - 0.055)


def cryptomatte_preview(layers):
    """What the ids of a Cryptomatte look like: each object in a colour of
    its own, darker where the pixel is shared."""
    ids, share = layers["CryptoObject00"]["r"], layers["CryptoObject00"]["g"]
    bits = np.ascontiguousarray(ids).view(np.uint32)
    rgb = np.dstack([(bits >> s & 255) for s in (0, 8, 16)]) / 255.0
    share = np.clip(share, 0.0, 1.0) * (ids != 0)      # EEVEE: the sky is 0
    return (0.25 + 0.75 * rgb) * share[..., None]


def coverage(layers):
    """How much of each pixel is something and not sky, from a Cryptomatte:
    the only pass that says it with the sky in the image."""
    total = 0.0
    for i in range(3):
        layer = layers.get(f"CryptoObject{i:02d}")
        if layer is not None:
            for ids, share in (("r", "g"), ("b", "a")):
                total = total + layer[share] * (layer[ids] != 0)
    return np.clip(total, 0.0, 1.0)


def make_picture(layers, key, view, exposure=0.0):
    """``(picture, bits)`` for a pass that comes from the image's own render.
    ``view`` is the camera's rotation (its columns: right, up, backwards), to
    turn the normals to the camera's axes."""
    if key == "depth":
        return np.dstack([1.0 - layers["Mist"]["Z"]] * 3), 16
    if key == "ao":
        # White sky: the picture is multiplied over the image.
        sky = 1.0 - coverage(layers)
        return (_stack(layers["Ambient Occlusion"], "RGB")
                + sky[..., None]), 16
    if key == "normal":
        world = _stack(layers["Normal"], "XYZ")
        return world @ np.asarray(view) * 0.5 + 0.5, 16
    if key == "cryptomatte":
        return cryptomatte_preview(layers), 8
    kinds, which = {
        "reflection": (("Glossy",), ("Direct", "Indirect")),
        "diffuse": (("Diffuse",), ("Direct", "Indirect")),
        "direct": (("Diffuse", "Glossy", "Transmission"), ("Direct",)),
        "indirect": (("Diffuse", "Glossy", "Transmission"), ("Indirect",)),
    }[key]
    total = sum(_light(layers, k, which) for k in kinds)
    if np.ndim(total) != 3:
        raise ValueError("this Blender does not give that light")
    return _to_screen(total, exposure), 16


def shadow_picture(lit, unshadowed, alpha):
    """How much of the lamps' light gets there: white = all of it, black =
    in the shade, its own (a face turned away) or another's. The sky has no
    shadow."""
    lit, full = lit.max(axis=2), unshadowed.max(axis=2)
    share = np.where(full > 1e-4, lit / np.maximum(full, 1e-4), 0.0)
    alpha = np.clip(alpha, 0.0, 1.0)
    grey = np.clip(share, 0.0, 1.0) * alpha + 1.0 - alpha
    return np.dstack([grey] * 3)


# ---- Inside Blender --------------------------------------------------------------

def _try(obj, name, value):
    """Set ``name`` where this version of Blender has it."""
    if obj is not None and hasattr(obj, name):
        try:
            setattr(obj, name, value)
            return True
        except (TypeError, ValueError, AttributeError):
            pass
    return False


def prepare(scene, wanted):
    """Before the image is rendered: what Blender has to measure with it."""
    layer = scene.view_layers[0]
    on = set()
    if "depth" in wanted:
        on.add("mist")
        _depth_range(scene)
    if "ao" in wanted:
        on |= {"ambient_occlusion", "cryptomatte_object"}
        _try(getattr(scene.world, "light_settings", None), "distance",
             AO_DISTANCE)
        _try(scene.eevee, "gtao_distance", AO_DISTANCE)
        _try(layer.eevee, "ambient_occlusion_distance", AO_DISTANCE)
    if "normal" in wanted:
        on.add("normal")
    if LIGHT & set(wanted):
        on |= {f"{k}_{w}" for k in ("diffuse", "glossy", "transmission")
               for w in ("direct", "indirect", "color")}
        on |= {"emit", "environment"}        # the rest of the image's light
    if "cryptomatte" in wanted:
        on |= {"cryptomatte_object", "cryptomatte_material"}
    for name in on:
        _try(layer, "use_pass_" + name, True)


def _model(scene):
    return [o for o in scene.objects
            if o.type == "MESH" and o.name != "IngeTrazo ground"]


def _depth_range(scene):
    """White at the model's nearest point, black at its farthest: the ground
    goes on to the horizon and would leave the model a single white."""
    from mathutils import Vector
    camera = scene.camera.matrix_world
    eye = camera.translation
    pts = [o.matrix_world @ Vector(c) for o in _model(scene)
           for c in o.bound_box]
    if not pts or scene.world is None:
        return
    if scene.camera.data.type == "ORTHO":
        ahead = camera.to_3x3() @ Vector((0, 0, -1))
        dist = [(p - eye).dot(ahead) for p in pts]
        near, far = min(dist), max(dist)
    else:
        lo = [min(p[i] for p in pts) for i in range(3)]
        hi = [max(p[i] for p in pts) for i in range(3)]
        closest = Vector([min(max(eye[i], lo[i]), hi[i]) for i in range(3)])
        near = (closest - eye).length
        far = max((p - eye).length for p in pts)
    mist = scene.world.mist_settings
    mist.start = max(near, 0.0)
    mist.depth = max(far - mist.start, 0.01)
    mist.falloff = "LINEAR"


def save_exr(bpy, scene, path):
    """The render just made, every pass of it, as a lossless EXR."""
    ims = scene.render.image_settings
    if hasattr(ims, "media_type"):                       # Blender 5
        ims.media_type = "MULTI_LAYER_IMAGE"
    ims.file_format = "OPEN_EXR_MULTILAYER"
    ims.color_depth = "32"                               # the ids need it
    ims.exr_codec = "ZIP"
    try:
        bpy.data.images["Render Result"].save_render(path, scene=scene)
    finally:
        if hasattr(ims, "media_type"):
            ims.media_type = "IMAGE"
        ims.file_format = "PNG"
        ims.color_depth = "8"


def save_passes(bpy, scene, wanted, names, exr, exposure, say):
    """After the image: the pictures its own render holds. ``names`` maps a
    pass to its PNG, ``exr`` is where the exact numbers go."""
    measured = [k for k in wanted if k not in FLAT and k != "shadow"]
    if not measured:
        return
    save_exr(bpy, scene, exr)
    layers = read_exr(exr)
    view = [list(r) for r in scene.camera.matrix_world.to_3x3().normalized()]
    for key in measured:
        try:
            write_png(names[key], *make_picture(layers, key, view, exposure))
            say("pass", key)
        except (KeyError, ValueError) as exc:
            say("no pass", key, repr(exc))
    if not (LIGHT | {"cryptomatte"}) & set(wanted):
        os.remove(exr)


def _plain_material(mat, shader, color=None, shadows=False):
    """``mat`` as one flat thing: a colour that glows (``color``, or the
    object's own) or plain white to catch light. Cut-out pictures stay cut
    out; a see-through pane becomes solid — except to the light, when it is
    about ``shadows``."""
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    old = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    alpha, clear = None, False
    if old is not None:
        sock = old.inputs["Alpha"]
        alpha = sock.links[0].from_socket if sock.links else None
        through = (old.inputs.get("Transmission Weight")
                   or old.inputs.get("Transmission"))
        clear = ((alpha is None and sock.default_value < 0.999)
                 or (through is not None and through.default_value > 0.5))
    out = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"
                and n.is_active_output), None)
    if out is None:
        out = nodes.new("ShaderNodeOutputMaterial")
    for name in ("Volume", "Displacement"):
        for link in list(out.inputs[name].links):
            links.remove(link)
    node = nodes.new(shader)
    if color is not None:
        node.inputs["Color"].default_value = (*color, 1.0)
    else:
        info = nodes.new("ShaderNodeObjectInfo")
        links.new(info.outputs["Color"], node.inputs["Color"])
    end = node.outputs[0]

    def mixed(fac, off, on):
        mix = nodes.new("ShaderNodeMixShader")
        links.new(fac, mix.inputs[0])
        links.new(off, mix.inputs[1])
        links.new(on, mix.inputs[2])
        return mix.outputs[0]

    if alpha is not None:
        there = nodes.new("ShaderNodeMath")
        there.operation = "GREATER_THAN"
        there.inputs[1].default_value = 0.05
        links.new(alpha, there.inputs[0])
        hole = nodes.new("ShaderNodeBsdfTransparent")
        end = mixed(there.outputs[0], hole.outputs[0], end)
    if clear and shadows:
        ray = nodes.new("ShaderNodeLightPath")
        hole = nodes.new("ShaderNodeBsdfTransparent")
        end = mixed(ray.outputs["Is Shadow Ray"], end, hole.outputs[0])
    links.new(end, out.inputs["Surface"])
    # EEVEE: sorted blending would let the pane behind show through.
    if not _try(mat, "surface_render_method", "DITHERED"):
        _try(mat, "blend_method", "CLIP")


def _samples(scene, samples, width):
    """``samples`` per pixel, spread over ``width`` pixels (0 = its centre)."""
    if scene.render.engine == "CYCLES":
        c = scene.cycles
        c.samples = samples
        c.use_denoising = False
        c.use_adaptive_sampling = False
        c.pixel_filter_type = "BLACKMAN_HARRIS" if width else "BOX"
        c.filter_width = width or 0.01
    else:
        _try(scene.eevee, "taa_render_samples", samples)
        scene.render.filter_size = width


def _black_world(bpy, scene):
    world = bpy.data.worlds.new("IngeTrazo passes")
    if hasattr(world, "use_nodes"):                      # gone in Blender 6
        world.use_nodes = True
    bg = (world.node_tree.nodes.get("Background")
          or world.node_tree.nodes.new("ShaderNodeBackground"))
    bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    scene.world = world


def extra_renders(bpy, scene, wanted, names, tmp, samples, say):
    """The passes that are renders of their own. The scene is taken apart on
    the way: nothing else can be rendered (or saved) after this."""
    todo = [k for k in (*FLAT, "shadow") if k in wanted]
    if not todo:
        return
    layer = scene.view_layers[0]
    for p in layer.bl_rna.properties:
        if p.identifier.startswith("use_pass_"):
            _try(layer, p.identifier, p.identifier == "use_pass_combined")
    _try(scene.eevee, "use_raytracing", False)
    _black_world(bpy, scene)
    ground = bpy.data.objects.get("IngeTrazo ground")
    ground_mats = list(ground.data.materials) if ground is not None else []
    for i, obj in enumerate(sorted(_model(scene), key=lambda o: (
            o.get("ingetrazo_object", 1 << 30), o.name))):
        obj.color = (*flat_color(i), 1.0)
    if ground is not None:
        ground.color = (0.5, 0.5, 0.5, 1.0)
    # Each swap starts from the materials the model came with.
    slots = [(mesh, i, mesh.materials[i])
             for mesh in {o.data for o in scene.objects if o.type == "MESH"}
             for i in range(len(mesh.materials))
             if mesh.materials[i] is not None
             and mesh.materials[i].node_tree]
    paints = sorted({m.get("ingetrazo_material", m.name)
                     for _mesh, _i, m in slots if m not in ground_mats})

    def dress(shader, color_of, shadows=False):
        new = {}
        for mesh, i, mat in slots:
            if mat.name not in new:
                new[mat.name] = copy = mat.copy()
                _plain_material(copy, shader, color_of(mat), shadows)
            mesh.materials[i] = new[mat.name]

    def shoot():
        bpy.ops.render.render()
        save_exr(bpy, scene, tmp)
        try:
            return read_exr(tmp)
        finally:
            os.remove(tmp)

    def flat(key):
        def color_of(mat):
            if key == "object_id":
                return None                          # the object's own
            if mat in ground_mats:
                return (0.0 if key == "mask" else 0.5,) * 3
            if key == "mask":
                return (1.0,) * 3
            return flat_color(paints.index(
                mat.get("ingetrazo_material", mat.name)))
        dress("ShaderNodeEmission", color_of)
        if key == "mask":
            _samples(scene, 32, 1.5)                 # soft edges
        else:
            _samples(scene, 1, 0.0)                  # pure colours
        return _stack(shoot()["Combined"], "RGB")

    def shadow():
        lamps = [o.data for o in scene.objects if o.type == "LIGHT"]
        if not lamps:
            raise ValueError("no sun and no lamps")
        dress("ShaderNodeBsdfDiffuse", lambda _mat: (0.8,) * 3, shadows=True)
        _samples(scene, max(samples, 64), 1.5)
        scene.render.film_transparent = True
        layer.use_pass_diffuse_direct = True
        lit = shoot()
        for lamp in lamps:
            _try(lamp, "use_shadow", False)
            _try(getattr(lamp, "cycles", None), "cast_shadow", False)
        full = shoot()
        return shadow_picture(_stack(lit["Diffuse Direct"], "RGB"),
                              _stack(full["Diffuse Direct"], "RGB"),
                              full["Combined"]["A"])

    for key in todo:
        try:
            write_png(names[key], shadow() if key == "shadow" else flat(key))
            say("pass", key)
        except Exception as exc:     # noqa: BLE001 — the image is already made
            say("no pass", key, repr(exc))
