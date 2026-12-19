# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""More clips for `motion.npz`, from .glb files of the same character as
`from_glb.py` took: each one sampled at 30 frames a second, as it is, into
`<name>/rot`, `<name>/root` and `<name>/pos` (the bones' places, to choose the
frames that loop; only the first two go into `motion.npz`).

    blender -b --factory-startup --python add_clips.py -- engineer.npz \\
        OUT.npz name=FILE.glb [name=FILE.glb ...]
"""
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector

eng, out, *clips = sys.argv[sys.argv.index("--") + 1:]
E = np.load(eng)
NAMES = [str(n) for n in E["bone_names"]]
PARENT = [int(p) for p in E["bone_parents"]]
HEADS = E["bone_heads"]
MESHY = {"pelvis": "Hips", "spine_01": "Spine", "spine_02": "Spine1",
         "spine_03": "Spine2", "neck_01": "Neck", "head": "Head"}
for s, S in (("l", "Left"), ("r", "Right")):
    MESHY |= {f"clavicle_{s}": f"{S}Shoulder", f"upperarm_{s}": f"{S}Arm",
              f"lowerarm_{s}": f"{S}ForeArm", f"hand_{s}": f"{S}Hand",
              f"thigh_{s}": f"{S}UpLeg", f"calf_{s}": f"{S}Leg",
              f"foot_{s}": f"{S}Foot", f"ball_{s}": f"{S}ToeBase"}
F = Matrix(((-1, 0, 0), (0, -1, 0), (0, 0, 1)))   # Blender's −y → his +y
FPS = 30.0
data = {"fps": np.float32(FPS)}
for clip in clips:
    name, path = clip.split("=", 1)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    ob = next(o for o in bpy.data.objects
              if o.type == "MESH" and o.parent == arm)
    z = [(ob.matrix_world @ v.co).z for v in ob.data.vertices]
    z0, scale = min(z), 1.70 / (max(z) - min(z))
    first = arm.data.bones[0].name
    pre = first.split(":")[0] + ":" if ":" in first else ""
    bones = [pre + MESHY[n] for n in NAMES]
    aw = arm.matrix_world.to_3x3().normalized()

    def place(p):
        return np.array(F @ ((p - Vector((0, 0, z0))) * scale))

    rest = [place(arm.matrix_world @ arm.data.bones[b].head_local)
            for b in bones]
    off = float(np.abs(np.array(rest) - HEADS).max())
    if off > 0.005:
        raise RuntimeError(f"{path}: another skeleton ({off:.3f} m off)")
    act = bpy.data.actions[0]
    arm.animation_data.action = act
    if getattr(act, "slots", None):
        arm.animation_data.action_slot = act.slots[0]
    sc = bpy.context.scene
    sc.render.fps = 24
    f0, f1 = act.frame_range
    n = int(round((f1 - f0) / 24.0 * FPS)) + 1
    rot = np.zeros((n, len(bones), 4))
    pos = np.zeros((n, len(bones), 3))
    for k in range(n):
        fr = f0 + k / FPS * 24.0
        sc.frame_set(int(fr), subframe=fr - int(fr))
        g = []
        for j, b in enumerate(bones):
            pb = arm.pose.bones[b]
            r = arm.data.bones[b].matrix_local.to_3x3()
            m = aw @ pb.matrix.to_3x3().normalized() @ r.transposed() \
                @ aw.transposed()
            g.append(F @ m @ F)
            p = PARENT[j]
            q = (g[j] if p < 0 else g[p].transposed() @ g[j]).to_quaternion()
            rot[k, j] = (q.x, q.y, q.z, q.w)
            pos[k, j] = place(arm.matrix_world @ pb.head)
        if k:
            flip = (rot[k] * rot[k - 1]).sum(-1) < 0
            rot[k, flip] *= -1
    data[name + "/rot"] = rot.astype(np.float32)
    data[name + "/root"] = (pos[:, 0] - HEADS[0]).astype(np.float32)
    data[name + "/pos"] = pos.astype(np.float32)
    print(f"INFO {name}: {n} frames, skeleton off {off * 1000:.1f} mm")
np.savez_compressed(out, **data)
