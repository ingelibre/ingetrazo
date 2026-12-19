# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The animated engineer (.glb, made by Marco Sumari Tellez with Meshy), as
it is, to the walk's format: its mesh, skeleton, weights and animations.
Only converted: the scale, to the 2D engineer's 1.70 m; the axes, to the
character's frame (facing +y, z up); the texture, to a colour per corner
(each triangle split in four, the shape untouched); the animations, to bone
rotations at 30 frames a second.

    blender -b --factory-startup --python from_glb.py -- ANIMATED.glb \\
        OLD_engineer.npz engineer.npz motion.npz

``OLD_engineer.npz`` gives the 22 bone names and their tree. More .glb files
with animations go in the ``EXTRA`` variable, separated by «:».
"""
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix

glb, viejo, sal_eng, sal_mot = sys.argv[sys.argv.index("--") + 1:][:4]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
ob = next(o for o in bpy.data.objects if o.type == "MESH" and o.parent == arm)
# más .glb de Meshy (variable EXTRA, separados por «:»): solo sus animaciones
import os  # noqa: E402
_antes = set(bpy.data.objects)
for _g in filter(None, os.environ.get("EXTRA", "").split(":")):
    bpy.ops.import_scene.gltf(filepath=_g)
for _o in set(bpy.data.objects) - _antes:
    bpy.data.objects.remove(_o, do_unlink=True)
print("INFO animaciones", sorted(a.name for a in bpy.data.actions))
V = np.load(viejo)
NOMBRES = [str(n) for n in V["bone_names"]]
PADRE_V = [int(p) for p in V["bone_parents"]]
A_MESHY = {"pelvis": "Hips", "spine_01": "Spine", "spine_02": "Spine1", "spine_03": "Spine2",
           "neck_01": "Neck", "head": "Head"}
for s, S in (("l", "Left"), ("r", "Right")):
    A_MESHY |= {f"clavicle_{s}": f"{S}Shoulder", f"upperarm_{s}": f"{S}Arm",
                f"lowerarm_{s}": f"{S}ForeArm", f"hand_{s}": f"{S}Hand",
                f"thigh_{s}": f"{S}UpLeg", f"calf_{s}": f"{S}Leg",
                f"foot_{s}": f"{S}Foot", f"ball_{s}": f"{S}ToeBase"}
pref = arm.data.bones[0].name.split(":")[0] + ":" if ":" in arm.data.bones[0].name else ""
BN = [pref + A_MESHY[n] for n in NOMBRES]
for k, n in enumerate(NOMBRES):                 # el mismo árbol que el nuestro
    b = arm.data.bones[BN[k]]
    p = b.parent.name if b.parent else None
    assert p == (BN[PADRE_V[k]] if PADRE_V[k] >= 0 else None), (n, p)
F = np.diag([-1.0, -1.0, 1.0])                  # Blender (mira a -y) → personaje

# ---- la malla en reposo, partida en 4 por triángulo
arm.data.pose_position = "REST"
bpy.context.view_layer.update()
bm = bmesh.new()
bm.from_mesh(ob.data)
bmesh.ops.triangulate(bm, faces=bm.faces)
bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=1, use_grid_fill=True)
bmesh.ops.triangulate(bm, faces=bm.faces)
me = bpy.data.meshes.new("partida")
bm.to_mesh(me)
bm.free()
mw = np.array(ob.matrix_world)
co = np.empty(len(me.vertices) * 3)
me.vertices.foreach_get("co", co)
co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
lv = np.empty(len(me.loops), np.int64)
me.loops.foreach_get("vertex_index", lv)
tris = lv.reshape(-1, 3)
uv = np.empty(len(me.loops) * 2)
me.uv_layers[0].data.foreach_get("uv", uv)
uv = uv.reshape(-1, 3, 2)
print("INFO malla", len(co), "vértices", len(tris), "triángulos")

z0, z1 = co[:, 2].min(), co[:, 2].max()
ESC = 1.70 / (z1 - z0)
print("INFO alto de Meshy", round(z1 - z0, 3), "escala", round(ESC, 4))


def al_personaje(p):
    p = np.asarray(p, float)
    q = (p - [0.0, 0.0, z0]) * ESC
    return q @ F.T


co_c = al_personaje(co)

# ---- color por esquina desde la textura base de Meshy
img = None
for n in ob.data.materials[0].node_tree.nodes:
    if n.type == "BSDF_PRINCIPLED":
        ln = n.inputs["Base Color"].links
        if ln:
            img = ln[0].from_node.image
if img is None:
    raise RuntimeError("sin textura base")
W_, H_ = img.size
px = np.array(img.pixels[:], np.float32).reshape(H_, W_, 4)[:, :, :3]   # sRGB
print("INFO textura", img.name, W_, H_)


def muestra(u):
    x = np.clip((u[..., 0] % 1.0) * W_, 0, W_ - 1).astype(int)
    y = np.clip((u[..., 1] % 1.0) * H_, 0, H_ - 1).astype(int)
    return px[y, x]


cen = uv.mean(1, keepdims=True)
acum = np.zeros(uv.shape[:2] + (3,))
for f in (0.12, 0.2, 0.3):                      # junto a la esquina, hacia dentro
    acum += muestra(uv + (cen - uv) * f)
col = np.clip(acum / 3 * 255 + 0.5, 0, 255).astype(np.uint8)

# ---- pesos (los de Meshy, 4 por vértice)
idx = {g.index: BN.index(g.name) for g in ob.vertex_groups if g.name in BN}
Wt = np.zeros((len(co), len(NOMBRES)))
dl = None
bm = bmesh.new()
bm.from_mesh(me)
dl = bm.verts.layers.deform.active
for v in bm.verts:
    for gi, w in v[dl].items():
        if gi in idx:
            Wt[v.index, idx[gi]] += w
bm.free()
print("INFO vértices sin peso", int((Wt.sum(1) == 0).sum()))
wi = np.argsort(-Wt, axis=1)[:, :4]
ww = np.take_along_axis(Wt, wi, axis=1)
ww /= np.maximum(ww.sum(1, keepdims=True), 1e-12)
ww8 = np.round(ww * 255).astype(int)
ww8[:, 0] += 255 - ww8.sum(1)

# ---- esqueleto en reposo
heads = np.array([al_personaje(np.array(arm.matrix_world @ arm.data.bones[b].head_local)) for b in BN])
tails = np.array([al_personaje(np.array(arm.matrix_world @ arm.data.bones[b].tail_local)) for b in BN])
I = {n: k for k, n in enumerate(NOMBRES)}

nr = np.zeros_like(co_c)
t_ = co_c[tris]
fn = np.cross(t_[:, 1] - t_[:, 0], t_[:, 2] - t_[:, 0])
for k in range(3):
    np.add.at(nr, tris[:, k], fn)
nr /= np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-12)

pie_pts = []
for sx, s in ((-1.0, "l"), (1.0, "r")):
    pie = co_c[(co_c[:, 0] * sx > 0.01) & (co_c[:, 2] < 0.05)]
    talon, punta = pie[np.argmin(pie[:, 1])], pie[np.argmax(pie[:, 1])]
    bajo = pie[:, 2].min()
    pie_pts.append((I["foot_" + s], (talon[0], talon[1] + 0.02, bajo)))
    pie_pts.append((I["ball_" + s], (punta[0], punta[1] - 0.02, bajo)))
# la barbilla: subiendo por el perfil de delante (franja central), donde
# el cuello da paso a la cara (el perfil salta 4 cm adelante); la coronilla,
# bajo el casco
_c = np.abs(co_c[:, 0]) < 0.03
_prev, barbilla = None, float(heads[I["neck_01"]][2] + 0.015)
for _z in np.arange(heads[I["neck_01"]][2], heads[I["head"]][2] + 0.15, 0.01):
    _s = co_c[_c & (np.abs(co_c[:, 2] - _z) < 0.006)]
    if not len(_s):
        continue
    _y = _s[:, 1].max()
    if _prev is not None and _y - _prev > 0.04:
        barbilla = float(_z)
        break
    _prev = _y
ext = (barbilla, float(co_c[:, 2].max() - 0.06))
print("INFO cabeza: barbilla", round(ext[0], 3), "coronilla", round(ext[1], 3))
np.savez_compressed(
    sal_eng, co=co_c.astype(np.float32), nr=nr.astype(np.float16), tris=tris.astype(np.uint16), col=col,
    wi=wi.astype(np.uint8), ww=ww8.astype(np.uint8),
    bone_names=np.array(NOMBRES), bone_parents=np.array(PADRE_V, np.int8),
    bone_heads=heads.astype(np.float32), bone_tails=tails.astype(np.float32),
    sole_bone=np.array([b for b, _p in pie_pts], np.int8),
    sole_point=np.array([p for _b, p in pie_pts], np.float32),
    head_extent=np.array(ext, np.float32))
print("INFO guardado", sal_eng)

# ---- animaciones
FPS = 30.0
arm.data.pose_position = "POSE"
sc = bpy.context.scene
sc.render.fps = 24
rest3 = [np.array(arm.data.bones[b].matrix_local.to_3x3()) for b in BN]
aw = np.array(arm.matrix_world.to_3x3())


def mat_quat(m):
    """3×3 → (x, y, z, w)."""
    t = np.trace(m)
    if t > 0:
        s = np.sqrt(t + 1.0) * 2
        return np.array([(m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s, 0.25 * s])
    i = int(np.argmax(np.diag(m)))
    if i == 0:
        s = np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2
        return np.array([0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s, (m[2, 1] - m[1, 2]) / s])
    if i == 1:
        s = np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2
        return np.array([(m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s, (m[0, 2] - m[2, 0]) / s])
    s = np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2
    return np.array([(m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s, (m[1, 0] - m[0, 1]) / s])


def ortho(m):
    u, _s, vt = np.linalg.svd(m)
    return u @ vt


def muestrear(nombre, ciclico):
    """(rot (N, B, 4), root (N, 3), pos (N, B, 3)) del action, a FPS."""
    act = bpy.data.actions[nombre]
    arm.animation_data.action = act
    if hasattr(arm.animation_data, "action_slot") and act.slots:
        arm.animation_data.action_slot = act.slots[0]
    f0, f1 = act.frame_range
    dur = (f1 - f0) / 24.0
    n = int(round(dur * FPS)) if ciclico else int(round(dur * FPS)) + 1
    rot = np.zeros((n, len(BN), 4))
    root = np.zeros((n, 3))
    pos = np.zeros((n, len(BN), 3))
    for k in range(n):
        fr = f0 + k / FPS * 24.0
        sc.frame_set(int(fr), subframe=fr - int(fr))
        g = []
        for j, b in enumerate(BN):
            pb = arm.pose.bones[b]
            m = ortho(aw @ np.array(pb.matrix.to_3x3()) @ rest3[j].T @ aw.T)
            g.append(F @ m @ F)
            pos[k, j] = al_personaje(np.array(arm.matrix_world @ pb.head))
        for j in range(len(BN)):
            p = PADRE_V[j]
            loc = g[j] if p < 0 else g[p].T @ g[j]
            rot[k, j] = mat_quat(loc)
        root[k] = pos[k, 0] - heads[0]
    # quaternions en el mismo hemisferio fotograma a fotograma
    for k in range(1, n):
        flip = (rot[k] * rot[k - 1]).sum(-1) < 0
        rot[k, flip] *= -1
    print(f"INFO {nombre}: {n} fotogramas, {dur:.2f} s")
    return rot, root, pos


datos = {"fps": np.float32(FPS), "bone_names": np.array(NOMBRES)}


def guardar(nombre, rot, root):
    datos[nombre + "/rot"] = rot.astype(np.float32)
    datos[nombre + "/root"] = root.astype(np.float32)


def suelas(pos):
    """La altura de las suelas por fotograma (la punta y el talón de cada pie)."""
    return np.minimum(pos[:, I["ball_l"], 2], pos[:, I["ball_r"], 2])


for nombre, clip in (("walk", "Walking"), ("run", "Running")):
    rot, root, pos = muestrear(clip, True)
    n = len(rot)
    period = n / FPS
    # en el sitio: el avance es lo que el pie apoyado va hacia atrás
    pies = np.stack([pos[:, I["foot_l"]], pos[:, I["foot_r"]]], 1)
    bajo = np.argmin(pies[:, :, 2], axis=1)
    y = pies[np.arange(n), bajo, 1]
    vy = np.gradient(y) * FPS
    apoyo = pies[np.arange(n), bajo, 2] < np.percentile(pies[:, :, 2].min(1), 60)
    speed = float(-np.median(vy[apoyo]))
    stride = speed * period
    # el apoyo del pie izquierdo y su golpe de talón (lo más adelantado)
    zl = pos[:, I["foot_l"], 2]
    stance = float((zl < zl.min() + 0.03).mean())
    reach = pos[:, I["foot_l"], 1] - pos[:, 0, 1]
    strike = float(np.argmax(reach)) / n
    datos[nombre + "/cycle"] = np.array([stride, period, stance, strike], np.float32)
    root[:, :2] -= root[:, :2].mean(0)
    print(f"INFO {nombre}: zancada {stride:.2f} m, {period:.2f} s, {speed:.2f} m/s, apoyo {stance:.2f}, golpe {strike:.2f}")
    guardar(nombre, rot, root)

rot, root, pos = muestrear(os.environ.get("QUIETO", "Idle_9"), True)
root[:, :2] -= root[:, :2].mean(0)
guardar("idle", rot, root)

rot_s, root_s, pos_s = muestrear("Sitting_Answering_Questions", True)
ref = root_s[:, :2].mean(0)
root_s[:, :2] -= ref
guardar("sit", rot_s, root_s)
rot, root, pos = muestrear("Stand_to_Sit_Transition_M", False)
root[:, :2] -= root[-1, :2]                     # acaba sentado donde empieza el clip de sentado
guardar("sitdown", rot, root)
rot, root, pos = muestrear("Sit_to_standTransition_Female_2", False)
root[:, :2] -= root[0, :2]                      # empieza sentado ahí
guardar("standup", rot, root)

# el salto: de Run_and_Leap, un fotograma subiendo y otro bajando, con los
# dos pies en el aire; la suela más baja en z = 0 (el caminante lo lleva)
_salto = os.environ.get("SALTO", "Jump_with_Arms_Open")
rot, root, pos = muestrear(_salto if _salto in bpy.data.actions else "Run_and_Leap", False)
pies = np.minimum(pos[:, I["ball_l"], 2], pos[:, I["ball_r"], 2])
vuelo = np.flatnonzero(pies > pies.min() + 0.15)
tramos = np.split(vuelo, np.flatnonzero(np.diff(vuelo) > 1) + 1)
f = max(tramos, key=len)
pick = [f[int(len(f) * 0.25)], f[int(len(f) * 0.8)]]
print("INFO salto: vuelo", f[0], "-", f[-1], "fotogramas", pick)
r2 = root[pick].copy()
r2[:, :2] = 0.0
r2[:, 2] -= pies[pick] - heads[I["ball_l"]][2]   # la suela más baja al suelo
guardar("air", rot[pick], r2)
# la escalera de gato: un ciclo, en el sitio (lo que sube se quita y se
# guarda: climb/cycle = [subida por ciclo, segundos, manos delante, 0])
if "Fast_Ladder_Climb" in bpy.data.actions:
    rot, root, pos = muestrear("Fast_Ladder_Climb", False)       # con el fotograma final
    sube = float(root[-1, 2] - root[0, 2])
    n = len(rot) - 1
    rot, root, pos = rot[:-1], root[:-1], pos[:-1]
    root[:, 2] -= sube * np.arange(n) / n
    root[:, :2] -= root[:, :2].mean(0)
    manos = 0.5 * (pos[:, I["hand_l"], 1] + pos[:, I["hand_r"], 1]) - pos[:, 0, 1]
    datos["climb/cycle"] = np.array([sube, n / FPS, float(np.median(manos)), 0.0], np.float32)
    print(f"INFO escalera: sube {sube:.3f} m por ciclo en {n / FPS:.2f} s, manos {np.median(manos):.3f} m delante de la cadera, "
          f"raíz xy {np.ptp(root[:, 0]):.3f} {np.ptp(root[:, 1]):.3f}")
    guardar("climb", rot, root)
np.savez_compressed(sal_mot, **datos)
print("INFO guardado", sal_mot)
