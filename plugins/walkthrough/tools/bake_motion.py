# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Stage 4 of the engineer's build (numpy only): motion capture of real
people, retargeted onto his skeleton and baked into ``motion.npz``.

    python bake_motion.py ../engineer.npz MOCAP ../motion.npz

``MOCAP`` holds the BVH files (see README.md and ../LICENSES.md):
``MOCAP/accad/...`` (ACCAD's Male 1 set) and ``MOCAP/cmu/`` (CMU trials
35_01, 75_17 and 82_05, Bruce Hahne's BVH conversion).

Retargeting: the clip's skeleton and ours differ in proportions and in
the pose they rest in, so each of our bones takes the *change* of its
mocap joint's orientation from a calibration frame where the actor stands
(or holds the T pose), applied to our bone turned to point where the
actor's did in that frame:

    ours(t) = mocap(t) · mocap(calibration)⁻¹ · align(our rest → calibration)

— so every bone points exactly where the actor's does and twists as his
does. The hips' path is scaled by the ratio of leg lengths; then:

- walk and run: one gait cycle, from the left heel strike, cut so it loops
  seamlessly (two consecutive cycles cross-faded), the forward travel taken
  out (the walker moves him) and the stance foot locked to the floor by
  two-bone IK, so it goes back exactly as fast as he goes forward;
- idle, sitting on a seat, sitting on the floor: loops cross-faded at the
  seam; the jump: the take-off and the fall.

Everything is resampled to 30 frames a second; rotations are stored as
quaternions (x, y, z, w) local to the parent bone, from the relaxed rest
stance of ``engineer.npz``.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bvh import BVH  # noqa: E402

FPS = 30.0

# ---- Our skeleton ---------------------------------------------------------------------
def load_skeleton(path):
    d = np.load(path)
    names = [str(n) for n in d["bone_names"]]
    parents = [int(p) for p in d["bone_parents"]]
    heads = d["bone_heads"].astype(np.float64)
    tails = d["bone_tails"].astype(np.float64)
    offset = np.array([heads[i] - (heads[p] if p >= 0 else 0.0)
                       for i, p in enumerate(parents)])
    # the boots' undersides: every vertex within 3 cm of the lowest, rigid
    # on its main bone (the foot or the ball)
    co = d["co"].astype(np.float64)
    low = co[:, 2] < co[:, 2].min() + 0.03
    bone = d["wi"][np.arange(len(co)), d["ww"].argmax(axis=1)].astype(int)
    return dict(names=names, index={n: i for i, n in enumerate(names)},
                parents=parents, heads=heads, tails=tails, offset=offset,
                sole_bone=d["sole_bone"].astype(int),
                sole_point=d["sole_point"].astype(np.float64),
                under_bone=bone[low], under_point=co[low])


def fk(sk, glob_rot, root):
    """Pivot positions (F, B, 3) from global rotations (F, B, 3, 3) and the
    root offset (F, 3)."""
    f, b = glob_rot.shape[:2]
    pos = np.zeros((f, b, 3))
    for i, p in enumerate(sk["parents"]):
        if p < 0:
            pos[:, i] = sk["offset"][i] + root
        else:
            pos[:, i] = pos[:, p] + np.einsum("fij,j->fi", glob_rot[:, p], sk["offset"][i])
    return pos


def undersides(sk, glob_rot, pos):
    """The boots' undersides, posed: (F, N, 3)."""
    b = sk["under_bone"]
    local = sk["under_point"] - sk["heads"][b]
    return np.einsum("fkij,kj->fki", glob_rot[:, b], local) + pos[:, b]


def soles(sk, glob_rot, pos):
    b = sk["sole_bone"]
    local = sk["sole_point"] - sk["heads"][b]
    return np.einsum("fkij,kj->fki", glob_rot[:, b], local) + pos[:, b]


# ---- Rotations ------------------------------------------------------------------------
def min_rotation(a, b):
    """The smallest rotation taking direction ``a`` to ``b``."""
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    if c < -0.999999:
        axis = np.cross(a, [1.0, 0, 0])
        if np.linalg.norm(axis) < 1e-6:
            axis = np.cross(a, [0, 1.0, 0])
        axis /= np.linalg.norm(axis)
        return 2.0 * np.outer(axis, axis) - np.eye(3)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx / (1.0 + c)


def min_rotation_batch(a, b):
    return np.array([min_rotation(x, y) for x, y in zip(a, b)])


def mat_to_quat(m):
    """(..., 3, 3) → (..., 4) as (x, y, z, w), w ≥ 0."""
    m = np.asarray(m)
    shape = m.shape[:-2]
    m = m.reshape(-1, 3, 3)
    q = np.empty((len(m), 4))
    for k, r in enumerate(m):
        t = r[0, 0] + r[1, 1] + r[2, 2]
        if t > 0:
            s = math.sqrt(t + 1.0) * 2
            q[k] = [(r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s,
                    (r[1, 0] - r[0, 1]) / s, 0.25 * s]
        elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
            s = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
            q[k] = [0.25 * s, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s,
                    (r[2, 1] - r[1, 2]) / s]
        elif r[1, 1] > r[2, 2]:
            s = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
            q[k] = [(r[0, 1] + r[1, 0]) / s, 0.25 * s, (r[1, 2] + r[2, 1]) / s,
                    (r[0, 2] - r[2, 0]) / s]
        else:
            s = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
            q[k] = [(r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, 0.25 * s,
                    (r[1, 0] - r[0, 1]) / s]
    q *= np.where(q[:, 3:4] < 0, -1.0, 1.0)
    return q.reshape(shape + (4,))


def quat_to_mat(q):
    q = np.asarray(q, dtype=np.float64)
    q = q / np.linalg.norm(q, axis=-1, keepdims=True)
    x, y, z, w = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    m = np.empty(q.shape[:-1] + (3, 3))
    m[..., 0, 0] = 1 - 2 * (y * y + z * z)
    m[..., 0, 1] = 2 * (x * y - z * w)
    m[..., 0, 2] = 2 * (x * z + y * w)
    m[..., 1, 0] = 2 * (x * y + z * w)
    m[..., 1, 1] = 1 - 2 * (x * x + z * z)
    m[..., 1, 2] = 2 * (y * z - x * w)
    m[..., 2, 0] = 2 * (x * z - y * w)
    m[..., 2, 1] = 2 * (y * z + x * w)
    m[..., 2, 2] = 1 - 2 * (x * x + y * y)
    return m


def blend_rot(a, b, w):
    """Rotations (…, 3, 3) a and b blended by ``w`` (0 → a), via
    quaternions (normalised lerp, on the same hemisphere)."""
    qa, qb = mat_to_quat(a), mat_to_quat(b)
    w = np.asarray(w, dtype=np.float64)
    while w.ndim < qa.ndim:
        w = w[..., None]
    sign = np.where((qa * qb).sum(-1, keepdims=True) < 0, -1.0, 1.0)
    return quat_to_mat(qa * (1 - w) + qb * sign * w)


# ---- Retargeting ----------------------------------------------------------------------
#: Our bone → the mocap joint that drives it, and the joint its direction
#: points at (None: the end site / first child). Per mocap skeleton.
ACCAD = {
    "pelvis": ("Hips", "Spine"), "spine_01": ("ToSpine", "Spine"),
    "spine_02": ("Spine", "Spine1"), "spine_03": ("Spine1", "Neck"),
    "neck_01": ("Neck", "Head"), "head": ("Head", None),
}
CMU = {
    "pelvis": ("Hips", "Spine"), "spine_01": ("LowerBack", "Spine"),
    "spine_02": ("Spine", "Spine1"), "spine_03": ("Spine1", "Neck"),
    "neck_01": ("Neck", "Head"), "head": ("Head", None),
}
for _m in (ACCAD, CMU):
    for _s, _S in (("l", "Left"), ("r", "Right")):
        _m |= {f"clavicle_{_s}": (f"{_S}Shoulder", f"{_S}Arm"),
               f"upperarm_{_s}": (f"{_S}Arm", f"{_S}ForeArm"),
               f"lowerarm_{_s}": (f"{_S}ForeArm", f"{_S}Hand"),
               f"hand_{_s}": (f"{_S}Hand", None),
               f"thigh_{_s}": (f"{_S}UpLeg", f"{_S}Leg"),
               f"calf_{_s}": (f"{_S}Leg", f"{_S}Foot"),
               f"foot_{_s}": (f"{_S}Foot", f"{_S}ToeBase"),
               f"ball_{_s}": (f"{_S}ToeBase", None)}
# CMU's finger base sits on the wrist: the hand points at the index finger.
CMU["hand_l"] = ("LeftHand", "LeftHandIndex1")
CMU["hand_r"] = ("RightHand", "RightHandIndex1")
#: Joints some takes lack, and what drives their bone then.
FALLBACK = {"ToSpine": "Spine"}
#: Bones turned to the actor's calibration direction; the others (the
#: trunk, the feet) keep our own rest posture as the calibration's.
#: Standing, walking and running the clavicles keep ours too: the actors'
#: shoulder markers sit low and uneven, and turned to them his shoulders
#: slumped, one more than the other. Sitting (the CMU takes, the hands on
#: the lap or the floor) they follow the actor's.
ALIGN = ("upperarm", "lowerarm", "hand", "thigh", "calf")
ALIGN_SITTING = ALIGN + ("clavicle",)
#: A work boot is stiff: its toe bends at most this much (degrees).
TOE_BEND = 15.0


def char_frame(b: BVH, frames, forward=None):
    """The 3×3 taking the file's axes (y up) to the character's (x his
    right, y forward, z up): his right from the hips, unless ``forward``
    (a horizontal direction in the file's axes) is given."""
    up = np.array([0.0, 1.0, 0.0])
    if forward is None:
        i = b.index
        right = (b.pos[frames, i["RightUpLeg"]] - b.pos[frames, i["LeftUpLeg"]]).mean(0)
        right -= up * (right @ up)
        right /= np.linalg.norm(right)
        forward = np.cross(up, right)
    else:
        forward = forward - up * (forward @ up)
        forward /= np.linalg.norm(forward)
        right = np.cross(forward, up)
    return np.array([right, forward, up])


def leg_length(b: BVH):
    i = b.index
    return (np.linalg.norm(b.offsets[i["LeftLeg"]])
            + np.linalg.norm(b.offsets[i["LeftFoot"]]))


def retarget(sk, b: BVH, mapping, calib: BVH, calib_frame, c_clip, c_cal, frames,
             align_bones=ALIGN):
    """Global rotations (F, B, 3, 3) of our bones and the hips' path (F, 3)
    (character frame, our scale) for ``frames`` of ``b``."""
    names = sk["names"]
    nb = len(names)
    g = np.zeros((len(frames), nb, 3, 3))
    for k, name in enumerate(names):
        j_from, j_to = mapping[name]
        if j_from not in b.index:            # a skeleton without that joint
            j_from = FALLBACK[j_from]
        jf = b.index[j_from]
        cf = calib.index[j_from]
        r_cal = c_cal @ calib.rot[calib_frame, cf]
        if name.split("_")[0] in align_bones:
            if j_to is None:
                d_cal = calib.end_pos(j_from)[calib_frame] - calib.pos[calib_frame, cf]
            else:
                d_cal = calib.pos[calib_frame, calib.index[j_to]] - calib.pos[calib_frame, cf]
            d_cal = c_cal @ d_cal
            d0 = sk["tails"][k] - sk["heads"][k]
            align = min_rotation(d0, d_cal)
        else:
            align = np.eye(3)
        r_t = np.einsum("ij,fjk->fik", c_clip, b.rot[frames, jf])
        g[:, k] = r_t @ r_cal.T @ align
    # The toes only bend (about his left–right axis): the captured toe
    # joint's roll and turn are marker noise, and would tip the boot's
    # edge into the floor.
    loc = to_local(sk, g)
    for side in ("l", "r"):
        ball = sk["index"]["ball_" + side]
        q = mat_to_quat(loc[:, ball])
        q[:, 1:3] = 0.0
        q /= np.linalg.norm(q, axis=1, keepdims=True)
        half = math.radians(TOE_BEND) / 2
        x = np.clip(q[:, 0] * np.sign(q[:, 3]), -math.sin(half), math.sin(half))
        q = np.stack([x, np.zeros_like(x), np.zeros_like(x),
                      np.sqrt(1 - x * x)], axis=1)
        loc[:, ball] = quat_to_mat(q)
    g = to_global(sk, loc)
    scale = (np.linalg.norm(sk["offset"][sk["index"]["calf_l"]])
             + np.linalg.norm(sk["offset"][sk["index"]["foot_l"]])) / leg_length(b)
    hips = (b.pos[frames, b.index["Hips"]] @ c_clip.T) * scale
    return g, hips


def resample(times, g, hips, t_new):
    """Rotations and path at times ``t_new`` (seconds, within ``times``)."""
    idx = np.clip(np.searchsorted(times, t_new) - 1, 0, len(times) - 2)
    w = (t_new - times[idx]) / (times[idx + 1] - times[idx])
    w = np.clip(w, 0.0, 1.0)
    rot = blend_rot(g[idx], g[idx + 1], np.broadcast_to(w[:, None], (len(w), g.shape[1])))
    path = hips[idx] * (1 - w[:, None]) + hips[idx + 1] * w[:, None]
    return rot, path


def to_local(sk, g):
    loc = np.empty_like(g)
    for i, p in enumerate(sk["parents"]):
        loc[:, i] = g[:, i] if p < 0 else np.swapaxes(g[:, p], -1, -2) @ g[:, i]
    return loc


def to_global(sk, loc):
    g = np.empty_like(loc)
    for i, p in enumerate(sk["parents"]):
        g[:, i] = loc[:, i] if p < 0 else g[:, p] @ loc[:, i]
    return g


def ground(sk, g, root, mode):
    """Raise or lower the body so the soles touch z = 0: every frame
    ("each", standing and walking: one foot is always down) or the lowest
    of the clip ("clip", running, jumping: the flight stays)."""
    z = undersides(sk, g, fk(sk, g, root))[..., 2].min(axis=1)
    root = root.copy()
    root[:, 2] -= z if mode == "each" else z.min()
    return root


def loop_crossfade(rot, path, seam):
    """A loop from a clip: its last ``seam`` frames faded into its first."""
    n = len(rot) - seam
    w = np.arange(seam) / seam
    head = blend_rot(rot[n:], rot[:seam], np.broadcast_to(w[:, None], rot[:seam].shape[:2]))
    out_rot = np.concatenate([head, rot[seam:n]])
    out_path = np.concatenate([path[n:] * (1 - w[:, None]) + path[:seam] * w[:, None],
                               path[seam:n]])
    return out_rot, out_path


# ---- Two-bone IK for foot locking -------------------------------------------------------
def leg_ik(sk, g, root, side, target, weight):
    """Turn the thigh and calf (global rotations, in place) so the ankle
    reaches ``target`` (F, 3) by ``weight`` (F,), the knee in the plane it
    bends in already, the foot keeping its orientation."""
    i = sk["index"]
    two_bone_ik(sk, g, root, (i["thigh_" + side], i["calf_" + side],
                              i["foot_" + side]), target, weight)


def two_bone_ik(sk, g, root, bones, target, weight):
    """The two-bone IK of :func:`leg_ik` for any chain ``(upper, lower,
    end)``: an arm too, the hand keeping its orientation."""
    th, ca, fo = bones
    pos = fk(sk, g, root)
    a = np.linalg.norm(sk["offset"][ca])
    b = np.linalg.norm(sk["offset"][fo])
    for f in np.flatnonzero(weight > 0):
        hip, knee, ankle = pos[f, th], pos[f, ca], pos[f, fo]
        goal = ankle + (target[f] - ankle) * weight[f]
        d = goal - hip
        dist = min(np.linalg.norm(d), (a + b) * 0.9995)
        dn = d / np.linalg.norm(d)
        pole = knee - hip
        pole -= dn * (pole @ dn)
        pole /= np.linalg.norm(pole)
        cos_a = (a * a + dist * dist - b * b) / (2 * a * dist)
        sin_a = math.sqrt(max(0.0, 1 - cos_a * cos_a))
        new_knee = hip + a * (dn * cos_a + pole * sin_a)
        r1 = min_rotation(knee - hip, new_knee - hip)
        foot_g = g[f, fo].copy()
        g[f, th] = r1 @ g[f, th]
        g[f, ca] = r1 @ g[f, ca]
        cur_ankle = new_knee + g[f, ca] @ sk["offset"][fo]
        r2 = min_rotation(cur_ankle - new_knee, hip + dn * dist - new_knee)
        g[f, ca] = r2 @ g[f, ca]
        g[f, fo] = foot_g             # the foot (and the ball) keep their turn


def level_foot(sk, g, side, weight):
    """Roll each planted foot (by ``weight``) about its own length until
    its sole lies level across: the captured feet tip onto their outer
    edge, which would push that edge into the floor."""
    fo = sk["index"]["foot_" + side]
    ball = sk["index"]["ball_" + side]
    for f in np.flatnonzero(weight > 0):
        across = g[f, fo][:, 0]                  # the foot's own x
        along = g[f, fo][:, 1]
        level = across - along * (across @ along)
        level[2] = 0.0
        # the x axis turned about the foot's length to lie horizontal
        n = np.cross(along, [0.0, 0.0, 1.0])
        if np.linalg.norm(n) < 1e-6:
            continue
        n /= np.linalg.norm(n)
        if n @ across < 0:
            n = -n
        angle = math.atan2(np.cross(across, n) @ along, across @ n) * weight[f]
        c, s_ = math.cos(angle), math.sin(angle)
        a = along / np.linalg.norm(along)
        ax = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
        r = np.eye(3) + s_ * ax + (1 - c) * ax @ ax
        g[f, fo] = r @ g[f, fo]
        g[f, ball] = r @ g[f, ball]


# ---- Clips ----------------------------------------------------------------------------
def gait_cycle(sk, path, mapping, calib, calib_frame, n_out, name, lock=True):
    b = BVH(path)
    dt = b.frame_time
    hips = b.pos[:, b.index["Hips"]]
    travel = hips[-1] - hips[0]
    c = char_frame(b, None, forward=travel)
    c_cal = char_frame(calib, [calib_frame])
    frames = np.arange(len(hips))
    g, hp = retarget(sk, b, mapping, calib, calib_frame, c, c_cal, frames)
    # the left foot's reach ahead of the hips: its maxima are heel strikes
    i = b.index
    reach = ((b.pos[:, i["LeftFoot"]] - hips) @ c.T)[:, 1]
    peaks = [k for k in range(2, len(reach) - 2)
             if reach[k] == reach[k - 2:k + 3].max() and reach[k] > np.percentile(reach, 70)]
    periods = np.diff(peaks)
    period = float(np.median(periods))
    # a strike with a whole cycle before and after it
    cands = [p for p in peaks if p - period >= 0 and p + period <= len(reach) - 1]
    s = cands[len(cands) // 2]
    # refine the strike's time (parabola through the peak)
    y0, y1, y2 = reach[s - 1], reach[s], reach[s + 1]
    s_f = s + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)
    times = frames * dt
    t0, tp = s_f * dt, period * dt
    phi = np.arange(n_out) / n_out
    rot_a, path_a = resample(times, g, hp, t0 + phi * tp)
    rot_b, path_b = resample(times, g, hp, t0 - tp + phi * tp)
    # take out the travel (linear in the cycle), then cross-fade the cycles
    _, p_end = resample(times, g, hp, np.array([t0 + tp]))
    _, p_start = resample(times, g, hp, np.array([t0]))
    _, p_prev = resample(times, g, hp, np.array([t0 - tp]))
    stride_vec = (p_end[0] - p_start[0] + p_start[0] - p_prev[0]) / 2
    path_a = path_a - p_start[0] - phi[:, None] * (p_end[0] - p_start[0])
    path_b = path_b - p_prev[0] - phi[:, None] * (p_start[0] - p_prev[0])
    w = phi
    rot = blend_rot(rot_a, rot_b, np.broadcast_to(w[:, None], rot_a.shape[:2]))
    root = path_a * (1 - w[:, None]) + path_b * w[:, None]
    root[:, 2] += p_start[0][2]
    stride = float(stride_vec[1])
    root[:, 0] = 0.0 + root[:, 0]
    root = root - [0.0, root[:, 1].mean(), 0.0]
    mode = "each" if name == "walk" else "clip"
    root = ground(sk, rot, root, mode)
    stance = None
    if lock:
        # flattening and locking the feet turn them a little more: aim the
        # legs again until the finished stance points TOE_OUT out
        aim = {"l": TOE_OUT, "r": TOE_OUT}
        rot0, root0 = rot, root
        for _ in range(4):
            rot, root = rot0.copy(), root0.copy()
            turn_out_legs(sk, rot, root, stride, aim)
            flatten_stance(sk, rot, root, stride)
            root = (ground(sk, rot, root, mode) if mode == "each"
                    else ground_contacts(sk, rot, root, stride))
            rot, root, stance = lock_feet(sk, rot, root, stride, mode)
            got = stance_toe_out(sk, rot, root, stride)
            print("  toes out " + ", ".join(f"{k} {v:+.1f}°" for k, v in got.items()))
            if all(abs(got[k] - TOE_OUT) < 0.5 for k in got):
                break
            aim = {k: aim[k] + TOE_OUT - got[k] for k in aim}
    stand_tall(sk, rot)
    if name == "walk":
        swing_arms(sk, rot)
    print(f"{name}: period {tp:.3f} s, stride {stride:.3f} m, "
          f"speed {stride / tp:.2f} m/s, stance {stance}")
    return rot, root, stride, tp, stance


def contact_frames(so, heel, toe, stride, height=0.04):
    """The frames (in order, wrapping round the cycle) one foot stands on
    the floor: low, and still in the world — the floor goes back under
    him at the stride, so a planted point keeps y + stride·φ."""
    n = len(so)
    phi = np.arange(n) / n
    world_y = so[:, heel, 1] + stride * phi
    low = so[:, [heel, toe], 2].min(axis=1) < height
    contact = low & (np.abs(np.gradient(world_y) * n) < 0.6 * abs(stride))
    c = np.concatenate([contact, contact])
    best, start, k = 0, 0, 0
    while k < 2 * n:
        if c[k]:
            j = k
            while j < 2 * n and c[j] and j - k < n:
                j += 1
            if j - k > best:
                best, start = j - k, k
            k = j
        else:
            k += 1
    if best < 3:
        return None
    return (start + np.arange(best)) % n


#: How far a planted foot points out from the line of walking (degrees):
#: a man walks with his toes a little out. Retargeted onto our legs, the
#: captured ones point in (pigeon-toed).
TOE_OUT = 7.0


def stance_toe_out(sk, g, root, stride):
    """How far (degrees) each planted foot points out, mean over its stance:
    {"l": …, "r": …}."""
    i = sk["index"]
    so = soles(sk, g, fk(sk, g, root))
    out = {}
    for side, (heel, toe), sign in (("l", (0, 1), -1.0), ("r", (2, 3), 1.0)):
        idx = contact_frames(so, heel, toe, stride, height=0.06)
        fo, ball = i["foot_" + side], i["ball_" + side]
        d = np.einsum("fij,j->fi", g[idx, fo], sk["heads"][ball] - sk["heads"][fo])
        yaw = np.arctan2(d[:, 0], d[:, 1])
        out[side] = sign * math.degrees(math.atan2(np.sin(yaw).mean(), np.cos(yaw).mean()))
    return out


def turn_out_legs(sk, g, root, stride, toe_out=None, iterations=3):
    """Turn each leg about its own hip–ankle line (the hip's rotation: the
    knee and the foot turn together, the ankle stays put) by one angle for
    the whole cycle, so the planted foot points ``toe_out[side]`` degrees
    out (default TOE_OUT)."""
    i = sk["index"]
    toe_out = toe_out or {"l": TOE_OUT, "r": TOE_OUT}
    for side, (heel, toe), out in (("l", (0, 1), -1.0), ("r", (2, 3), 1.0)):
        th, fo, ball = i["thigh_" + side], i["foot_" + side], i["ball_" + side]
        chain = [th, i["calf_" + side], fo, ball]
        fwd0 = sk["heads"][ball] - sk["heads"][fo]
        for _ in range(iterations):
            pos = fk(sk, g, root)
            idx = contact_frames(soles(sk, g, pos), heel, toe, stride, height=0.06)
            if idx is None:
                break
            d = np.einsum("fij,j->fi", g[idx, fo], fwd0)
            yaw = np.arctan2(d[:, 0], d[:, 1])          # + toward his right
            mean = math.atan2(np.sin(yaw).mean(), np.cos(yaw).mean())
            # the right foot points out to +x, the left to −x
            delta = out * math.radians(toe_out[side]) - mean
            if abs(delta) < math.radians(0.2):
                break
            for f in range(len(g)):
                axis = pos[f, fo] - pos[f, th]
                axis /= np.linalg.norm(axis)
                # about the downward leg, a positive turn swings the
                # toes toward +x
                r = _axis_rotation(axis, delta)
                for k in chain:
                    g[f, k] = r @ g[f, k]


#: Standing, the library's engineer has his feet in a V: each this many
#: degrees out (a confident stance).
STAND_TOE_OUT = 18.0


def stand_in_v(sk, g, root, toe_out=STAND_TOE_OUT, iterations=3):
    """Standing still: turn each leg about its hip–ankle line (the ankle
    stays put) so its foot points ``toe_out`` degrees out, on the mean of
    the clip, every frame by the same angle."""
    i = sk["index"]
    for side, out in (("l", -1.0), ("r", 1.0)):
        th, fo, ball = i["thigh_" + side], i["foot_" + side], i["ball_" + side]
        chain = [th, i["calf_" + side], fo, ball]
        fwd0 = sk["heads"][ball] - sk["heads"][fo]
        for _ in range(iterations):
            pos = fk(sk, g, root)
            d = np.einsum("fij,j->fi", g[:, fo], fwd0)
            yaw = np.arctan2(d[:, 0], d[:, 1])
            mean = math.atan2(np.sin(yaw).mean(), np.cos(yaw).mean())
            delta = out * math.radians(toe_out) - mean
            if abs(delta) < math.radians(0.2):
                break
            for f in range(len(g)):
                axis = pos[f, fo] - pos[f, th]
                axis /= np.linalg.norm(axis)
                r = _axis_rotation(axis, delta)
                for k in chain:
                    g[f, k] = r @ g[f, k]


def _axis_rotation(axis, angle):
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0.0]])
    return np.eye(3) + s * k + (1 - c) * (k @ k)


#: The posture of the library's engineer (the 2D figure), held over the
#: actor's motion standing, walking and running: the lower back and the
#: neck leaning forward at most this (degrees; the body's rest stance
#: pokes the head forward, a hunch seen from the side), the head level, the upper arms this far
#: out from the body. The actors walk looking at the floor, round-backed,
#: an arm brushing the side.
POSTURE = {"lumbar": 8.0, "neck": 8.0, "head": 0.0, "arms": 12.0}
#: Standing still the body's own rest stance shows: a rounded upper back.
#: Lift the chest (degrees) and hold the neck straight.
POSTURE_STANDING = POSTURE | {"neck": 0.0, "chest": 6.0}


def _subtree(sk, bone):
    out, parents = [bone], sk["parents"]
    for i in range(bone + 1, len(parents)):
        if parents[i] in out:
            out.append(i)
    return out


def _turn_subtree(sk, g, bone, r):
    for k in _subtree(sk, bone):
        g[:, k] = r @ g[:, k]


def stand_tall(sk, g, posture=POSTURE):
    """Hold the engineer's posture: one constant turn per joint for the
    whole clip (the motion stays the actor's), the lower back, the neck
    and the head raised about his left–right axis, each upper arm turned out about his
    forward axis. The legs are not moved: the feet stay where they stand."""
    i = sk["index"]
    d = lambda b: np.einsum("fij,j->fi", g[:, i[b]], sk["tails"][i[b]] - sk["heads"][i[b]])
    def tilt(b):
        v = d(b)
        return math.atan2(np.mean(v[:, 1] / np.linalg.norm(v[:, 1:], axis=1)),
                          np.mean(v[:, 2] / np.linalg.norm(v[:, 1:], axis=1)))
    def about(axis, a):
        c, s_ = math.cos(a), math.sin(a)
        if axis == "x":
            return np.array([[1, 0, 0], [0, c, -s_], [0, s_, c]])
        return np.array([[c, 0, s_], [0, 1, 0], [-s_, 0, c]])
    if posture.get("chest"):
        # the upper back opened: the chest lifted, the shoulders over the hips
        _turn_subtree(sk, g, i["spine_03"], about("x", -math.radians(posture["chest"])))
    lean = tilt("spine_01")
    if lean > math.radians(posture["lumbar"]):
        _turn_subtree(sk, g, i["spine_01"], about("x", lean - math.radians(posture["lumbar"])))
    neck = tilt("neck_01")
    if neck > math.radians(posture["neck"]):
        _turn_subtree(sk, g, i["neck_01"], about("x", neck - math.radians(posture["neck"])))
    _turn_subtree(sk, g, i["head"], about("x", tilt("head") - math.radians(posture["head"])))
    for side, sign in (("l", 1.0), ("r", -1.0)):
        v = d("upperarm_" + side)
        out = math.atan2(np.mean(-sign * v[:, 0]), np.mean(-v[:, 2]))
        if out < math.radians(posture["arms"]):
            _turn_subtree(sk, g, i["upperarm_" + side],
                          about("y", sign * (math.radians(posture["arms"]) - out)))


#: The walk's arm swing: a confident walker's arms go back and forth
#: against his legs (about 50° from end to end), the elbow bending as the
#: arm comes forward; the captured actor's hang almost still (14°).
ARM_SWING = {"amplitude": 50.0, "mean": -5.0, "out": 15.0,
             "elbow": (30.0, 62.0), "inward": 22.0}


def swing_arms(sk, g, swing=ARM_SWING):
    """Drive each upper arm from the opposite thigh's swing (forward with
    it, to ``amplitude`` degrees end to end, about ``mean``), held ``out``
    from the body, and bend the elbow from ``elbow[0]`` (arm back) to
    ``elbow[1]`` (arm forward), the forearm turned ``inward`` toward his
    middle. The hands keep their turn on the forearm."""
    i = sk["index"]
    fwd, right, up = np.array([0, 1.0, 0]), np.array([1.0, 0, 0]), np.array([0, 0, 1.0])
    d = lambda b: np.einsum("fij,j->fi", g[:, i[b]], sk["tails"][i[b]] - sk["heads"][i[b]])
    def sag(v):
        return np.arctan2(v @ fwd, -(v @ up))
    for side, other, sign in (("l", "r", -1.0), ("r", "l", 1.0)):
        thigh = sag(d("thigh_" + other))
        span = thigh.max() - thigh.min()
        sw = (math.radians(swing["mean"])
              + (thigh - thigh.mean()) * math.radians(swing["amplitude"]) / max(span, 1e-6))
        out = math.radians(swing["out"])
        ua_b, fa_b = i["upperarm_" + side], i["lowerarm_" + side]
        u = (sw - sw.min()) / max(sw.max() - sw.min(), 1e-6)
        flex = np.radians(swing["elbow"][0] + (swing["elbow"][1] - swing["elbow"][0]) * u)
        for f in range(len(g)):
            # the upper arm along its target, turned the least way
            want = (math.cos(out) * (math.sin(sw[f]) * fwd - math.cos(sw[f]) * up)
                    + math.sin(out) * sign * right)
            have = g[f, ua_b] @ (sk["tails"][ua_b] - sk["heads"][ua_b])
            r = min_rotation(have, want)
            for k in _subtree(sk, ua_b):
                g[f, k] = r @ g[f, k]
            # the elbow: a hinge across the arm, bent to ``flex``
            ua = want / np.linalg.norm(want)
            fa = g[f, fa_b] @ (sk["tails"][fa_b] - sk["heads"][fa_b])
            fa /= np.linalg.norm(fa)
            # the forearm comes forward and a little in: the hands pass in
            # front of the thighs, not beside them
            ahead = fwd - sign * right * math.tan(math.radians(swing["inward"]))
            axis = np.cross(ua, ahead)
            axis /= np.linalg.norm(axis)
            now = math.atan2(np.cross(ua, fa) @ axis, ua @ fa)
            rh = _axis_rotation(axis, flex[f] - now)
            for k in _subtree(sk, fa_b):
                g[f, k] = rh @ g[f, k]


def flatten_stance(sk, g, root, stride):
    """Each foot pitched by a constant angle so its sole lies flat in the
    middle of its stance (the captured walk's foot markers sit 10–18°
    toe-down from the same actor standing)."""
    pos = fk(sk, g, root)
    so = soles(sk, g, pos)
    for side, (heel, toe) in (("l", (0, 1)), ("r", (2, 3))):
        idx = contact_frames(so, heel, toe, stride, height=0.06)
        if idx is None:
            continue
        mid = idx[len(idx) // 3: max(len(idx) // 3 + 1, 2 * len(idx) // 3)]
        fo = sk["index"]["foot_" + side]
        ball = sk["index"]["ball_" + side]
        # the foot's own length level (it is level at rest), and the toes
        # straight (their bend from the foot, in the same middle frames)
        along = g[mid, fo][:, :, 1]
        pitch = float(np.mean(np.arcsin(np.clip(along[:, 2], -1, 1))))
        bend_q = mat_to_quat(np.swapaxes(g[mid, fo], -1, -2) @ g[mid, ball])
        bend = float(np.mean(2.0 * np.arctan2(bend_q[:, 0], bend_q[:, 3])))
        c, s_ = math.cos(-pitch), math.sin(-pitch)
        rx = np.array([[1, 0, 0], [0, c, -s_], [0, s_, c]])
        cb, sb = math.cos(-bend), math.sin(-bend)
        rb = np.array([[1, 0, 0], [0, cb, -sb], [0, sb, cb]])
        for f in range(len(g)):
            bend_f = g[f, fo].T @ g[f, ball]
            g[f, fo] = g[f, fo] @ rx
            g[f, ball] = g[f, fo] @ rb @ bend_f
        print(f"  {side} foot pitched {math.degrees(-pitch):+.1f}°, "
              f"toes {math.degrees(-bend):+.1f}°")


def ground_contacts(sk, g, root, stride):
    """Running: the lower sole on the floor in every frame a foot stands
    on it; between, in the flight, the correction eased across, so the
    flight stays."""
    pos = fk(sk, g, root)
    so = soles(sk, g, pos)
    z = undersides(sk, g, pos)[..., 2].min(axis=1)
    n = len(g)
    planted = np.zeros(n, dtype=bool)
    for heel, toe in ((0, 1), (2, 3)):
        idx = contact_frames(so, heel, toe, stride, height=0.08)
        if idx is not None:
            planted[idx] = True
    if not planted.any():
        return ground(sk, g, root, "clip")
    k = np.flatnonzero(planted)
    # cyclic linear interpolation of the planted frames' heights
    xs = np.concatenate([k - n, k, k + n])
    corr = np.interp(np.arange(n), xs, np.tile(z[k], 3))
    root = root.copy()
    root[:, 2] -= corr
    return root


def lock_feet(sk, g, root, stride, mode, iterations=3):
    """Lock each foot to the floor while it stands on it."""
    n = len(g)
    phi = np.arange(n) / n
    stance_l = None
    for _ in range(iterations):
        pos = fk(sk, g, root)
        so = soles(sk, g, pos)
        for side, (heel, toe) in (("l", (0, 1)), ("r", (2, 3))):
            ankle = pos[:, sk["index"]["foot_" + side]]
            idx = contact_frames(so, heel, toe, stride)
            if idx is None:
                continue
            best = len(idx)
            # a planted foot keeps its heading: the captured one turns a
            # few degrees as it rolls from heel to toe, which on the floor
            # would be a slide
            ramp = max(2, best // 6)
            wy = np.array([min(1.0, (m + 1) / ramp, (best - m) / ramp)
                           for m in range(best)])
            fo = sk["index"]["foot_" + side]
            ball = sk["index"]["ball_" + side]
            fwd = g[idx, fo][:, :, 1]
            yaw = np.arctan2(fwd[:, 1], fwd[:, 0])
            mean = math.atan2(np.sin(yaw).mean(), np.cos(yaw).mean())
            for m, f in enumerate(idx):
                d = (mean - yaw[m] + math.pi) % (2 * math.pi) - math.pi
                c, s_ = math.cos(d * wy[m]), math.sin(d * wy[m])
                rz = np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1.0]])
                g[f, fo] = rz @ g[f, fo]
                g[f, ball] = rz @ g[f, ball]
            pos = fk(sk, g, root)
            so = soles(sk, g, pos)
            ankle = pos[:, sk["index"]["foot_" + side]]
            # what stands on the floor: the heel, or once the heel lifts
            # the toe; each is held where it stands (its mean world
            # position while it is the lower), the ankle placed to match
            wrap = np.where(phi[idx] < phi[idx[0]], stride, 0.0)
            pts = {}
            for k in (heel, toe):
                wp = so[idx, k].copy()
                wp[:, 1] += stride * phi[idx] + wrap
                pts[k] = wp
            on_heel = so[idx, heel, 2] <= so[idx, toe, 2] + 0.01
            held = {k: pts[k][on_heel if k == heel else ~on_heel].mean(axis=0)
                    if (on_heel if k == heel else ~on_heel).any() else None
                    for k in (heel, toe)}
            # rolling onto the toe, the foot is one piece: the toe is held
            # where it lands with the heel still held, not at a mean of its own
            if held[heel] is not None and (~on_heel).any() and on_heel[0]:
                h = int(np.flatnonzero(~on_heel)[0]) - 1
                held[toe] = held[heel] + (so[idx[h], toe] - so[idx[h], heel])
            target = np.array(ankle)
            weight = np.zeros(n)
            ramp = max(2, best // 6)
            for m, f in enumerate(idx):
                k = heel if on_heel[m] else toe
                if held[k] is None:
                    continue
                anchor = held[k].copy()
                anchor[1] -= stride * phi[f] + wrap[m]
                # the ankle moves with the anchor: keep their offset
                target[f, :2] = ankle[f, :2] + (anchor[:2] - so[f, k, :2])
                # and down to the floor: with both feet down the body rests
                # on the other one, and this would float above it
                target[f, 2] = ankle[f, 2] - so[f, k, 2]
                weight[f] = min(1.0, (m + 1) / ramp, (best - m) / ramp)
            level_foot(sk, g, side, weight)
            leg_ik(sk, g, root, side, target, weight)
            if side == "l":
                stance_l = (int(idx[0]), best / n)
        root = (ground(sk, g, root, mode) if mode == "each"
                else ground_contacts(sk, g, root, stride))
    return g, root, stance_l


def loop_clip(sk, path, mapping, calib, calib_frame, t_from, t_to, seam_s, name,
              fps_override=None, mode="each", hands=None):
    """A clip from ``t_from`` to ``t_to`` seconds, looped over a seam of
    ``seam_s`` seconds (0: played once). ``hands``: "lap" puts the hands
    where the actor's are measured from his hips in leg lengths (his
    torso and arms are shorter than ours for his legs: copied as they are,
    the hands would hover over the lap); "in" fades that in through the
    clip (sitting down), "out" fades it out (standing up)."""
    b = BVH(path)
    dt = fps_override or b.frame_time
    frames = np.arange(len(b.pos))
    times = frames * dt
    sel = np.flatnonzero((times >= t_from - 1e-9) & (times <= t_to + 1e-9))
    c = char_frame(b, sel)
    c_cal = char_frame(calib, [calib_frame])
    g, hp = retarget(sk, b, mapping, calib, calib_frame, c, c_cal, frames,
                     ALIGN_SITTING if mapping is CMU else ALIGN)
    t_new = np.arange(t_from, min(t_to, times[-1]), 1.0 / FPS)
    rot, root = resample(times, g, hp, t_new)
    root = root - root.mean(axis=0) * [1, 1, 0]
    if hands:
        scale = (np.linalg.norm(sk["offset"][sk["index"]["calf_l"]])
                 + np.linalg.norm(sk["offset"][sk["index"]["foot_l"]])) / leg_length(b)
        u = np.arange(len(t_new)) / max(1, len(t_new) - 1)
        weight = {"lap": np.ones_like(u),
                  "in": np.clip((u - 0.45) / 0.45, 0.0, 1.0),
                  "out": np.clip((0.55 - u) / 0.45, 0.0, 1.0)}[hands]
        weight = weight * weight * (3 - 2 * weight)
        pos = fk(sk, rot, root)
        for side, S in (("l", "Left"), ("r", "Right")):
            rel = (b.pos[:, b.index[S + "Hand"]] - b.pos[:, b.index[S + "UpLeg"]]) @ c.T
            rel = np.stack([np.interp(t_new, times, rel[:, k]) for k in range(3)], 1)
            target = pos[:, sk["index"]["thigh_" + side]] + rel * scale
            i = sk["index"]
            two_bone_ik(sk, rot, root, (i["upperarm_" + side], i["lowerarm_" + side],
                                        i["hand_" + side]), target, weight)
    if seam_s:
        rot, root = loop_crossfade(rot, root, int(seam_s * FPS))
    root = ground(sk, rot, root, mode)
    print(f"{name}: {len(rot)} frames")
    return rot, root


def main(skel_path, mocap, out):
    sk = load_skeleton(skel_path)
    mocap = Path(mocap)
    accad = {p.stem: p for p in mocap.glob("accad/**/*.bvh")}
    calib_accad = (BVH(accad["Male1_A1_Stand"]), 30)
    calib_male2 = (BVH(accad["Male2_A1_Stand"]), 30)
    # CMU's skeletons are calibrated on their own zero pose, a clean T pose
    cmu75 = BVH(mocap / "cmu/75_17.bvh").zero_pose()
    cmu82 = BVH(mocap / "cmu/82_05.bvh").zero_pose()
    data = {"fps": np.float32(FPS), "bone_names": np.array(sk["names"])}

    def store(name, g, root):
        data[name + "/rot"] = mat_to_quat(to_local(sk, g)).astype(np.float32)
        data[name + "/root"] = root.astype(np.float32)

    # The walk: CMU subject 35 (trial 35_01), picked by eye from eight; the
    # run: ACCAD's Male 2.
    cmu35 = BVH(mocap / "cmu/35_01.bvh").zero_pose()
    for name, path, mapping, calib in (
            ("walk", mocap / "cmu/35_01.bvh", CMU, (cmu35, 0)),
            ("run", accad["Male2_C3_Run"], ACCAD, calib_male2)):
        g, root, stride, period, stance = gait_cycle(
            sk, path, mapping, *calib, 40 if name == "walk" else 24, name)
        store(name, g, root)
        data[name + "/cycle"] = np.array(
            [stride, period, stance[1], stance[0] / len(g)], np.float32)
    g, root = loop_clip(sk, accad["Male1_A1_Stand"], ACCAD, *calib_accad,
                        0.0, 5.6, 1.0, "idle")
    stand_tall(sk, g, POSTURE_STANDING)
    stand_in_v(sk, g, root)
    store("idle", g, root)
    # CMU subject 75 is captured at 60 frames a second (the files say 120)
    g, root = loop_clip(sk, mocap / "cmu/75_17.bvh", CMU, cmu75, 0,
                        110 / 60, 240 / 60, 0.6, "sit", fps_override=1 / 60,
                        hands="lap")
    store("sit", g, root)
    g, root = loop_clip(sk, mocap / "cmu/75_17.bvh", CMU, cmu75, 0,
                        40 / 60, 112 / 60, 0, "sitdown", fps_override=1 / 60,
                        hands="in")
    store("sitdown", g, root)
    g, root = loop_clip(sk, mocap / "cmu/75_17.bvh", CMU, cmu75, 0,
                        238 / 60, 310 / 60, 0, "standup", fps_override=1 / 60,
                        hands="out")
    store("standup", g, root)
    g, root = loop_clip(sk, mocap / "cmu/82_05.bvh", CMU, cmu82, 0,
                        150 / 120, 750 / 120, 1.0, "sitfloor", hands="lap")
    store("sitfloor", g, root)
    # The jump: of the running jump, the moment after take-off (rising) and
    # the one before landing (falling), each with its lower sole at z = 0
    # (the walker carries him through the air).
    jump = accad["Male2_C19_RunToJumpToWalk"]
    b = BVH(jump)
    toes = np.minimum(b.pos[:, b.index["LeftToeBase"], 1],
                      b.pos[:, b.index["RightToeBase"], 1])
    flight = np.flatnonzero(toes > toes.min() + 20.0)        # both feet up
    runs = np.split(flight, np.flatnonzero(np.diff(flight) > 1) + 1)
    f = max(runs, key=len)
    pick_t = [f[int(len(f) * 0.25)] * b.frame_time, f[int(len(f) * 0.8)] * b.frame_time]
    print("jump: flight frames", f[0], "-", f[-1])
    g, root = loop_clip(sk, jump, ACCAD, *calib_male2, 0.0, 99.0, 0, "jump",
                        mode="clip")
    pick = [int(round(t * FPS)) for t in pick_t]
    g, root = g[pick], ground(sk, g[pick], root[pick], "each")
    root[:, :2] = 0.0
    store("air", g, root)
    np.savez_compressed(out, **data)
    print("saved", out, Path(out).stat().st_size, "bytes")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
