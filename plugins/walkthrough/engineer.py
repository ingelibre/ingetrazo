# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The engineer who walks the model: an adult man in a white hard hat, navy
shirt, orange safety vest with grey reflective bands, blue work trousers and
tan boots, his hands free — the figure of the library's
``ingeniero.png``, as a real 3D person.

``engineer.npz`` holds the mesh at rest — positions, smooth normals,
per-corner colours, four bone weights a vertex — and the 22 bones that move
it; ``motion.npz`` the clips: standing, walking and running (one gait cycle
each, blended by the speed at the same point of the stride), sitting down
and getting up, sitting on a seat of any height or on the floor, the jump's
rise and fall, and climbing. A frame blends the clips' bone rotations
(quaternions), works out the bones and skins the mesh with them (linear
blend skinning, numpy): under a millisecond. ``LICENSES.md`` lists where
every part comes from, ``tools/README.md`` how it is made.

Units are metres. The character's own frame: x to his right, y forward,
z up, the soles on z = 0 when he stands.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

DATA = Path(__file__).with_name("engineer.npz")


def _load():
    with np.load(DATA) as d:
        return {k: d[k] for k in d.files}


_D = _load()
BONES = tuple(str(n) for n in _D["bone_names"])
BONE_INDEX = {name: i for i, name in enumerate(BONES)}
PARENT = [int(p) for p in _D["bone_parents"]]
HEAD = _D["bone_heads"].astype(np.float64)          # rest pivots
OFFSET = np.array([HEAD[i] - (HEAD[p] if p >= 0 else 0.0)
                   for i, p in enumerate(PARENT)])
#: Heel and toe of each boot (character frame, at rest) and their bones:
#: what has to touch the floor while he stands, walks or runs.
SOLE_BONE = _D["sole_bone"].astype(int)
SOLE_POINT = _D["sole_point"].astype(np.float64)

# ---- Motion -------------------------------------------------------------------------
# ``motion.npz`` (``tools/from_glb.py``) holds, per clip, each frame's bone
# rotations — quaternions (x, y, z, w) in the parent's frame, from the rest
# stance — and the hips' offset from where they rest, at FPS frames a
# second. The walk and the run are one gait cycle each, from the left heel
# strike, travelling in place (the walker moves him), the stance foot held
# still on the floor; the other clips loop or are played once.
MOTION = Path(__file__).with_name("motion.npz")


def _load_motion():
    clips, cycles = {}, {}
    with np.load(MOTION) as d:
        fps = float(d["fps"])
        for k in d.files:
            if k.endswith("/rot"):
                name = k[:-4]
                clips[name] = (d[k].astype(np.float64),
                               d[name + "/root"].astype(np.float64))
            elif k.endswith("/cycle"):
                cycles[k[:-6]] = [float(v) for v in d[k]]
    return fps, clips, cycles


FPS, _CLIPS, _CYCLES = _load_motion()
#: The gait cycles: ``stride`` — metres he goes forward in one cycle (two
#: steps), ``period`` — its seconds as captured, ``stance`` — the part of
#: the cycle a foot stands on the floor.
WALK = dict(zip(("stride", "period", "stance", "strike"), _CYCLES["walk"]))
RUN = dict(zip(("stride", "period", "stance", "strike"), _CYCLES["run"]))
#: Climbing a cat ladder, when the motion has it (else None): ``rise`` —
#: metres he goes up in one cycle, ``period`` — its seconds, ``reach`` —
#: how far ahead of his hips his hands hold the rungs.
CLIMB = (dict(zip(("rise", "period", "reach"), _CYCLES["climb"][:3]))
         if "climb" in _CLIPS and "climb" in _CYCLES else None)


def quat_matrices(q):
    """(…, 4) quaternions (x, y, z, w), normalised here → (…, 3, 3)."""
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


def matrix_quat(r):
    """A 3×3 rotation → its quaternion (x, y, z, w)."""
    t = r[0, 0] + r[1, 1] + r[2, 2]
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        return np.array([(r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s,
                         (r[1, 0] - r[0, 1]) / s, 0.25 * s])
    if r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
        return np.array([0.25 * s, (r[0, 1] + r[1, 0]) / s,
                         (r[0, 2] + r[2, 0]) / s, (r[2, 1] - r[1, 2]) / s])
    if r[1, 1] > r[2, 2]:
        s = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
        return np.array([(r[0, 1] + r[1, 0]) / s, 0.25 * s,
                         (r[1, 2] + r[2, 1]) / s, (r[0, 2] - r[2, 0]) / s])
    s = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
    return np.array([(r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s,
                     0.25 * s, (r[1, 0] - r[0, 1]) / s])


# ---- Poses --------------------------------------------------------------------------
# A pose is a dict: "rot", every bone's quaternion in its parent's frame
# (B, 4), and "root", the hips' offset from rest in metres (his right,
# forward, up).
def _same_side(q, ref):
    """``q`` turned onto ``ref``'s hemisphere, bone by bone (q and -q are
    the same rotation; blending needs them on the same side)."""
    return q * np.where((q * ref).sum(axis=-1, keepdims=True) < 0.0, -1.0, 1.0)


def _sample(name, u, cyclic=True):
    """Clip ``name`` at frame ``u`` (fractional; wrapping round a loop)."""
    rot, root = _CLIPS[name]
    n = len(rot)
    if cyclic:
        u %= n
        i0 = int(u)
        i1 = (i0 + 1) % n
    else:
        u = min(max(u, 0.0), n - 1.0)
        i0 = min(int(u), n - 2)
        i1 = i0 + 1
    w = u - i0
    q = rot[i0] * (1.0 - w) + _same_side(rot[i1], rot[i0]) * w
    return {"rot": q, "root": root[i0] * (1.0 - w) + root[i1] * w}


def idle_pose(t):
    """Standing at ease — breathing, the weight shifting from foot to foot
    — ``t`` seconds into the loop."""
    return _sample("idle", t * FPS)


def gait_pose(phase, run):
    """Walking (``run`` 0) or running (1), or between, ``phase`` radians
    into the cycle (0: the left heel strikes)."""
    u = (phase / (2.0 * math.pi)) % 1.0
    poses = []
    if run < 1.0:
        poses.append((1.0 - run, _sample("walk", u * len(_CLIPS["walk"][0]))))
    if run > 0.0:
        poses.append((run, _sample("run", u * len(_CLIPS["run"][0]))))
    return mix(poses)


def climb_pose(phase):
    """Up a cat ladder, ``phase`` radians into the climbing cycle (it is
    played backwards going down)."""
    u = (phase / (2.0 * math.pi)) % 1.0
    return _sample("climb", u * len(_CLIPS["climb"][0]))


def hands_held(pose, top, reach):
    """The climbing ``pose`` near a ladder's end: hands that would go over
    its last rung, ``top`` above his feet and ``reach`` ahead, hold it."""
    rots, pos = bone_matrices(pose)
    hold = max(0.80, top + 0.02)
    ends = {s: pos[BONE_INDEX["hand_" + s]].copy() for s in ("l", "r")}
    if all(p[2] <= hold for p in ends.values()):
        return pose
    pose = {"rot": pose["rot"].copy(), "root": pose["root"]}
    for s, out in (("l", -1.0), ("r", 1.0)):
        at = ends[s]
        if at[2] <= hold:
            continue
        # From its own place to the rung, sooner the farther over it.
        w = _ease((at[2] - hold) / 0.10)
        goal = at + (np.array([out * 0.17, reach - 0.07, hold]) - at) * w
        goal[2] = min(goal[2], hold + 0.10)
        _limb(pose, rots, pos, ("upperarm_" + s, "lowerarm_" + s, "hand_" + s),
              goal, np.array([out * 0.8, -0.8, -0.4]), rots[BONE_INDEX["hand_" + s]])
    return pose


#: Climbing a pole, a cycle: ``rise`` metres in ``period`` seconds. His hands
#: hold while his legs come up, then his feet clamp while he stretches and
#: reaches, one hand after the other. ``gap``: his middle to the pole's face.
#: ``hands``: how high over his feet's anchor the upper hand gets.
POLE = dict(rise=0.50, period=1.15, gap=0.20, hands=1.75)


def _go(u, a, b):
    """0 before ``a``, 1 after ``b``, eased between."""
    return _ease((u - a) / (b - a))


def pole_pose(phase, radius, foot=None):
    """Up a pole ``radius`` thick (half its width), ``phase`` radians into
    the cycle (played backwards going down); the pole stands ``POLE["gap"]``
    + ``radius`` ahead of his anchor, ``foot`` thick where his feet hold it.
    The trunk is the captured climb's; the hands and the feet are put on the
    pole, where they do not slide."""
    u = (phase / (2.0 * math.pi)) % 1.0
    rise = POLE["rise"]
    pose = _sample("pole", u * len(_CLIPS["pole"][0]))
    up = -rise * u                           # the anchor climbs evenly
    feet = 0.13 + up + rise * _go(u, 0.0, 0.5)
    hips = 0.80 + up + rise * (0.3 * _go(u, 0.0, 0.5) + 0.7 * _go(u, 0.45, 1.0))
    hand = {"l": 1.66 + up + rise * _go(u, 0.48, 0.74),
            "r": 1.53 + up + rise * _go(u, 0.74, 1.0)}
    pose = {"rot": pose["rot"].copy(),
            "root": np.array([0.0, 0.0, hips - float(HEAD[0][2])])}
    axis = POLE["gap"] + radius
    foot = radius if foot is None else max(radius, foot)
    rots, pos = bone_matrices(pose)
    for s, out in (("l", -1.0), ("r", 1.0)):
        fingers = np.array([-0.35 * out, 1.0, 0.25])
        fingers /= np.linalg.norm(fingers)
        palm = np.array([-out, 0.0, 0.0])
        palm -= fingers * float(palm @ fingers)
        palm /= np.linalg.norm(palm)
        g_ha = np.column_stack([-out * palm, out * np.cross(fingers, palm),
                                -fingers])
        _limb(pose, rots, pos, ("upperarm_" + s, "lowerarm_" + s, "hand_" + s),
              np.array([out * (radius + 0.035), axis - 0.07, hand[s]]),
              np.array([out * 0.9, -0.3, -0.8]), g_ha)
        toes = math.radians(12.0) * -out
        c, n = math.cos(toes), math.sin(toes)
        turn = np.array([[c, -n, 0.0], [n, c, 0.0], [0.0, 0.0, 1.0]])
        tip = math.radians(-25.0)            # the toes a little down
        c, n = math.cos(tip), math.sin(tip)
        g_fo = turn @ np.array([[1.0, 0.0, 0.0], [0.0, c, -n], [0.0, n, c]])
        _limb(pose, rots, pos, ("thigh_" + s, "calf_" + s, "foot_" + s),
              np.array([out * (foot + 0.05), axis - 0.09,
                        feet + (0.05 if s == "r" else 0.0)]),
              np.array([out * 0.9, 0.8, 0.3]), g_fo)
    return pose


def _limb(pose, rots, pos, bones, goal, pole, end):
    """Bend the limb ``bones`` (upper, lower, end) of ``pose`` so its end is
    at ``goal``, turned ``end``, its middle joint towards ``pole`` (``rots``
    and ``pos``: the pose's own, the trunk's being what counts)."""
    up, lo, tip = (BONE_INDEX[b] for b in bones)
    a = float(np.linalg.norm(OFFSET[lo]))
    b = float(np.linalg.norm(OFFSET[tip]))
    d = goal - pos[up]
    dist = float(np.linalg.norm(d))
    dn = d / max(dist, 1e-9)
    dist = min(max(dist, abs(a - b) + 0.02), (a + b) * 0.995)
    pole = pole - dn * float(pole @ dn)
    pole = pole / max(float(np.linalg.norm(pole)), 1e-9)
    c = (a * a + dist * dist - b * b) / (2.0 * a * dist)
    joint = dn * (a * c) + pole * (a * math.sqrt(max(0.0, 1.0 - c * c)))
    base = rots[PARENT[up]]
    g_up = _turn(base @ OFFSET[lo], joint) @ base
    g_lo = _turn(g_up @ OFFSET[tip], dn * dist - joint) @ g_up
    q = pose["rot"]
    q[up] = matrix_quat(base.T @ g_up)
    q[lo] = matrix_quat(g_up.T @ g_lo)
    q[tip] = matrix_quat(g_lo.T @ end)


def gesture_length(name) -> float:
    """The seconds the gesture ``name`` takes."""
    return (len(_CLIPS[name][0]) - 1) / FPS


def gesture_pose(name, t):
    """``t`` seconds into the gesture ``name``: ``greet`` (a raised hand) or
    ``plan`` (looking at a drawing, pointing ahead)."""
    return _sample(name, t * FPS, cyclic=False)


class _Sheet:
    """The drawing in his left hand: a sheet of paper with a floor plan, two
    triangles a bar, seen from both sides."""

    WIDE, HIGH = 0.42, 0.297
    #: From his left wrist to its middle (his right, forward, up), and how
    #: far it is tipped back from lying flat.
    AT, TIP = (0.17, 0.15, 0.09), math.radians(35.0)

    def __init__(self) -> None:
        w, h = self.WIDE / 2.0, self.HIGH / 2.0
        bars = [(-w, -h, w, h, 0.0, (0.96, 0.96, 0.93))]
        ink = (0.16, 0.28, 0.50)
        t = 0.004

        def line(x0, y0, x1, y1):
            bars.append((min(x0, x1) - t, min(y0, y1) - t,
                         max(x0, x1) + t, max(y0, y1) + t, 0.0015, ink))
        a, b = -w + 0.04, w - 0.12
        c, d = -h + 0.04, h - 0.04
        for seg in ((a, c, b, c), (a, d, b, d), (a, c, a, d), (b, c, b, d),
                    (a + 0.11, c, a + 0.11, 0.02), (a, 0.02, a + 0.07, 0.02),
                    (a + 0.11, 0.02, b - 0.05, 0.02), (b - 0.09, 0.02, b - 0.09, d),
                    (w - 0.09, c, w - 0.02, c), (w - 0.09, c + 0.025, w - 0.02, c + 0.025),
                    (w - 0.09, c, w - 0.09, c + 0.05), (w - 0.02, c, w - 0.02, c + 0.05),
                    (w - 0.09, c + 0.05, w - 0.02, c + 0.05)):
            line(*seg)
        tris, cols, nrm = [], [], []
        for x0, y0, x1, y1, z, colour in bars:
            for side in ((1.0, -1.0) if z == 0.0 else (1.0,)):
                q = [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)]
                if side < 0:
                    q.reverse()
                tris += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
                cols += [[colour] * 3] * 2
                nrm += [[(0.0, 0.0, side)] * 3] * 2
        self.tris = np.array(tris)
        self.cols = np.array(cols)
        self.nrm = np.array(nrm)

    def held(self, frame, opened):
        """``(triangles, normals, colours)`` in the character's frame, the
        sheet ``opened`` (0–1) in the hand of the pose ``frame``."""
        c, s = math.cos(self.TIP), math.sin(self.TIP)
        tip = np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])
        at = frame[1][BONE_INDEX["hand_l"]] + np.array(self.AT) * opened
        return (self.tris * max(opened, 0.01)) @ tip.T + at, self.nrm @ tip.T, \
            self.cols


PLAN_SHEET = _Sheet()


def air_pose(rising):
    """In the air, of a running jump: going up, or coming down."""
    return _sample("air", 0.0 if rising else 1.0, cyclic=False)


def _thighs_z(pose):
    rots, pos = bone_matrices(pose)
    return 0.5 * (pos[BONE_INDEX["thigh_l"]][2] + pos[BONE_INDEX["thigh_r"]][2])




def sit_pose(seat, t=0.0, settle=1.0, rising=False):
    """Sitting on a seat ``seat`` metres over his feet's floor — or on the
    floor itself under ~0.2 m — ``t`` seconds into the sitting loop.
    ``settle`` < 1: on the way down to a seat (``rising``: up from it), that
    far through; on the floor it is a blend, done by the walker."""
    if seat < 0.22:
        p = _sample("sitfloor", t * FPS)
        p["root"] = p["root"] + [0.0, 0.0, seat]
        return p
    if settle < 1.0:
        name = "standup" if rising else "sitdown"
        n = len(_CLIPS[name][0])
        p = _sample(name, ((1.0 - settle) if rising else settle) * (n - 1),
                    cyclic=False)
        # Into the loop (and out of it) wherever it is by now: cut from one
        # to the other, his trunk jumped 18 cm in a frame.
        seated = _ease((settle - 0.6) / 0.4)
        p = mix([(1.0 - seated, p), (seated, _sample("sit", t * FPS))])
    else:
        seated = 1.0
        p = _sample("sit", t * FPS)
    p = _fit_seat(p, (seat - SEAT) * min(1.0, settle))
    # Back onto the seat: the transitions start (end) standing SIT_BACK in
    # front of the seated hips — the anchor is where he stands, so the
    # whole sitting motion is drawn that much behind it.
    back = (SIT_BACK["up" if rising else "down"] * (1.0 - seated)
            + SIT_BACK["down"] * seated)
    if back:
        p = {"rot": p["rot"], "root": p["root"] - [0.0, back, 0.0]}
    return _hands_on_thighs(p, _ease((settle - 0.5) / 0.5))


def _ease(u):
    """0 → 1 with a soft start and end, ``u`` outside 0–1 held."""
    u = min(1.0, max(0.0, u))
    return u * u * (3.0 - 2.0 * u)


#: His hands at rest once seated: the wrist this far along the thigh (0 the
#: hip, 1 the knee), this high over the thigh's bone.
HANDS_ALONG, HANDS_OVER = 0.50, 0.125


def _hands_on_thighs(pose, w):
    """``pose`` with each hand lying on its thigh, as much as ``w`` (0–1):
    the captured loop is someone talking, a hand up in the air all along.
    The trunk keeps its motion; the arms reach the thighs wherever it takes
    the shoulders (two-bone IK, the elbows out and back)."""
    if w <= 0.0:
        return pose
    rots, pos = bone_matrices(pose)
    rot = pose["rot"].copy()
    for s, out in (("l", -1.0), ("r", 1.0)):
        up, lo, ha, hip, knee = (BONE_INDEX[b + "_" + s] for b in (
            "upperarm", "lowerarm", "hand", "thigh", "calf"))
        along = pos[knee] - pos[hip]
        far = float(np.linalg.norm(along)) * HANDS_ALONG
        along = along / np.linalg.norm(along)
        over = np.array([0.0, 0.0, 1.0]) - along * along[2]
        over /= np.linalg.norm(over)
        a = float(np.linalg.norm(OFFSET[lo]))
        b = float(np.linalg.norm(OFFSET[ha]))
        # As far along as the arm reaches: from a high seat the thigh is
        # lower, and the hand comes nearer his hip rather than hang over it.
        at, reach = far, (a + b) * 0.99
        for _ in range(3):
            # The thigh is thicker towards the hip.
            high = HANDS_OVER + 0.25 * max(0.0, far - at)
            d = pos[hip] + over * high - pos[up]
            near = -float(d @ along)
            room = near * near - float(d @ d) + reach * reach
            at = min(far, near + math.sqrt(max(0.0, room)))
        d = d + along * at
        dist = float(np.linalg.norm(d))
        dn = d / dist
        dist = min(dist, (a + b) * 0.995)
        pole = np.array([out * 0.8, -1.0, 0.0])
        pole -= dn * float(pole @ dn)
        pole /= np.linalg.norm(pole)
        c = (a * a + dist * dist - b * b) / (2.0 * a * dist)
        elbow = dn * (a * c) + pole * (a * math.sqrt(max(0.0, 1.0 - c * c)))
        base = rots[PARENT[up]]
        g_up = _turn(base @ OFFSET[lo], elbow) @ base
        fore = dn * dist - elbow
        g_lo = _turn(g_up @ OFFSET[ha], fore) @ g_up
        # The hand: at rest its fingers hang down, its palm to his side;
        # here they lie along the thigh, a little inwards, the palm on it.
        fingers = along + np.cross(over, along) * (0.25 * out)
        fingers /= np.linalg.norm(fingers)
        palm = -over + fingers * float(over @ fingers)
        palm /= np.linalg.norm(palm)
        g_ha = np.column_stack([-out * palm, out * np.cross(fingers, palm),
                                -fingers])
        # Half of the wrist's twist goes to the forearm, as in a real one.
        axis = fore / np.linalg.norm(fore)
        rel = matrix_quat(g_ha @ g_lo.T)
        twist = 2.0 * math.atan2(float(rel[:3] @ axis), float(rel[3]))
        twist = (twist + math.pi) % (2.0 * math.pi) - math.pi
        half = np.append(axis * math.sin(twist / 4.0), math.cos(twist / 4.0))
        g_lo = quat_matrices(half) @ g_lo
        for i, q in ((up, matrix_quat(base.T @ g_up)),
                     (lo, matrix_quat(g_up.T @ g_lo)),
                     (ha, matrix_quat(g_lo.T @ g_ha))):
            rot[i] = rot[i] * (1.0 - w) + _same_side(q, rot[i]) * w
    return {"rot": rot, "root": pose["root"]}


def _fit_seat(pose, dz):
    """The hips ``dz`` higher (a higher seat) or lower, the feet left on
    the floor where they were: each leg bent or stretched to reach them
    (two-bone IK, the knee in the plane it already bends in)."""
    if abs(dz) < 1e-4:
        return pose
    rots, pos = bone_matrices(pose)
    goals = {s: pos[BONE_INDEX["foot_" + s]].copy() for s in ("l", "r")}
    pose = {"rot": pose["rot"].copy(), "root": pose["root"] + [0.0, 0.0, dz]}
    rots, pos = bone_matrices(pose)
    for s, goal in goals.items():
        th, ca, fo = (BONE_INDEX[b + "_" + s] for b in ("thigh", "calf", "foot"))
        a = float(np.linalg.norm(OFFSET[ca]))
        b = float(np.linalg.norm(OFFSET[fo]))
        hip, knee = pos[th], pos[ca]
        d = goal - hip
        dist = min(float(np.linalg.norm(d)), (a + b) * 0.999)
        dn = d / max(float(np.linalg.norm(d)), 1e-9)
        pole = knee - hip - dn * float((knee - hip) @ dn)
        pole /= max(float(np.linalg.norm(pole)), 1e-9)
        ca_ = (a * a + dist * dist - b * b) / (2.0 * a * dist)
        new_knee = hip + a * (dn * ca_ + pole * math.sqrt(max(0.0, 1.0 - ca_ * ca_)))
        g_th = _turn(knee - hip, new_knee - hip) @ rots[th]
        g_ca = _turn(knee - hip, new_knee - hip) @ rots[ca]
        ankle = new_knee + g_ca @ OFFSET[fo]
        g_ca = _turn(ankle - new_knee, hip + dn * dist - new_knee) @ g_ca
        q = pose["rot"]
        q[th] = matrix_quat(rots[PARENT[th]].T @ g_th)
        q[ca] = matrix_quat(g_th.T @ g_ca)
        q[fo] = matrix_quat(g_ca.T @ rots[fo])       # the foot keeps its turn
    return pose


def _turn(a, b):
    """The smallest rotation taking direction ``a`` to ``b``."""
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx / max(1.0 + c, 1e-9)


def mix(poses):
    """The blend of ``[(weight, pose), …]`` (weights summing to 1)."""
    rot = root = ref = None
    for w, p in poses:
        if w <= 0.0:
            continue
        q = p["rot"]
        if ref is None:
            ref = q
            rot, root = w * q, w * p["root"]
        else:
            rot = rot + w * _same_side(q, ref)
            root = root + w * p["root"]
    if rot is None:
        return {"rot": np.tile([0.0, 0.0, 0.0, 1.0], (len(BONES), 1)),
                "root": np.zeros(3)}
    return {"rot": rot, "root": root}


# ---- Forward kinematics ------------------------------------------------------------
def bone_matrices(pose):
    """``(R (B,3,3), t (B,3))``: each bone's rotation and pivot in the
    character's frame for ``pose``."""
    local = quat_matrices(pose["rot"])
    n = len(BONES)
    rots = np.empty((n, 3, 3))
    pos = np.empty((n, 3))
    for i in range(n):
        p = PARENT[i]
        if p < 0:
            rots[i] = local[i]
            pos[i] = OFFSET[i] + pose["root"]
        else:
            rots[i] = rots[p] @ local[i]
            pos[i] = pos[p] + rots[p] @ OFFSET[i]
    return rots, pos


#: How high the captured seat was: the hips' joints 0.10 m over it.
SEAT = _thighs_z(_sample("sit", 0.0)) - 0.10 if "sit" in _CLIPS else 0.45


def _pelvis_y(pose):
    return float(bone_matrices(pose)[1][BONE_INDEX["pelvis"]][1])


def _sit_back():
    """How far in front of the seated hips the sitting-down clip starts
    and the standing-up clip ends (his standing hips): what sit_pose takes
    back, so he stands where the walker's anchor is and sits behind it."""
    if not all(c in _CLIPS for c in ("sit", "sitdown", "standup")):
        return {"down": 0.0, "up": 0.0}
    seated = _pelvis_y(_sample("sit", 0.0))
    up = _sample("standup", len(_CLIPS["standup"][0]) - 1, cyclic=False)
    return {"down": _pelvis_y(_sample("sitdown", 0.0, cyclic=False)) - seated,
            "up": _pelvis_y(up) - seated}


#: Metres from where he stands to his hips once seated (see _sit_back).
SIT_BACK = _sit_back()


def sole_points(rots, pos):
    """The heels and toes, posed: (4, 3)."""
    b = SOLE_BONE
    local = SOLE_POINT - HEAD[b]
    return np.einsum("kij,kj->ki", rots[b], local) + pos[b]


def sole_height(rots, pos):
    """The lowest point of the two soles, in the character's frame."""
    return float(sole_points(rots, pos)[:, 2].min())


class Engineer:
    """The figure: the mesh loaded once, skinned and placed each frame."""

    def __init__(self) -> None:
        self.rest = _D["co"].astype(np.float32)
        nr = _D["nr"].astype(np.float32)
        self.rest_normals = nr / np.maximum(
            np.linalg.norm(nr, axis=1, keepdims=True), 1e-6)
        self.faces = _D["tris"].astype(np.int32)
        #: (T, 3, 3): each corner's colour, RGB 0–1.
        self.colors = np.ascontiguousarray(_D["col"].astype(np.float32) / 255.0)
        self.bone_of = _D["wi"].astype(np.intp)
        w = _D["ww"].astype(np.float32)
        self.weights = w / np.maximum(w.sum(axis=1, keepdims=True), 1e-6)
        self.normals = None              # the last triangles' (T, 3, 3)
        self._xyz = tuple(np.ascontiguousarray(self.rest[:, i]) for i in range(3))
        self._nxyz = tuple(np.ascontiguousarray(self.rest_normals[:, i])
                           for i in range(3))
        self._verts = np.empty_like(self.rest)
        self._flat_faces = self.faces.ravel()
        self._wdense = np.zeros((len(self.rest), len(BONES)), np.float32)
        np.add.at(self._wdense, (np.arange(len(self.rest))[:, None],
                                 self.bone_of), self.weights)
        self._nrm = np.empty_like(self.rest)

    @property
    def triangle_count(self) -> int:
        return len(self.faces)

    def pose_frame(self, pose, plant=True):
        """``(R, t)`` for ``pose``, the hips raised or lowered so the lower
        sole touches z = 0 when ``plant`` (walking, standing)."""
        rots, pos = bone_matrices(pose)
        if plant:
            pos = pos - np.array([0.0, 0.0, sole_height(rots, pos)])
        return rots, pos

    def triangles(self, frame, position, heading):
        """The posed figure in the world: ``frame`` from :meth:`pose_frame`,
        his feet at ``position``, facing ``heading`` (radians from +x).
        Its smooth normals are left in :attr:`normals`."""
        rots, pos = frame
        # Character → world: his forward (+y) along the heading.
        h = heading - math.pi / 2.0
        ch, sh = math.cos(h), math.sin(h)
        world = np.array([[ch, -sh, 0.0], [sh, ch, 0.0], [0.0, 0.0, 1.0]])
        r = np.einsum("ij,bjk->bik", world, rots)
        t = ((pos - np.einsum("bij,bj->bi", rots, HEAD)) @ world.T
             + np.asarray(position, dtype=np.float64))
        # Linear blend skinning: each vertex's bones' 3×4 matrices, weighted
        # and summed — one (V, B) @ (B, 12) product.
        mats = np.concatenate([r.reshape(-1, 9), t], axis=1).astype(np.float32)
        m = self._wdense @ mats
        x, y, z = self._xyz
        verts = self._verts
        nrm = self._nrm
        nx, ny, nz = self._nxyz
        for i in range(3):
            a, b, c = m[:, 3 * i], m[:, 3 * i + 1], m[:, 3 * i + 2]
            verts[:, i] = a * x + b * y + c * z + m[:, 9 + i]
            nrm[:, i] = a * nx + b * ny + c * nz
        f = self._flat_faces
        self.normals = np.take(nrm, f, axis=0).reshape(-1, 3, 3)
        return np.take(verts, f, axis=0).reshape(-1, 3, 3)


def head_extent():
    """``(chin, crown)``: the heights of the bare head standing at rest — an
    adult's is about an eighth to a seventh of his height."""
    chin, crown = _D["head_extent"]
    return float(chin), float(crown)
