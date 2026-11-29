// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! The orientation pass of a solid (`core/orient.py`), face by face.
//!
//! "Plan" kernels: they do the arithmetic on flat arrays and return what
//! each face reads as; Python keeps the order of the faces, the rounds, the
//! seam rule and the flips. They may abstain by returning None — the Python
//! twin then runs untouched. The Python side asks for them with
//! `core.topo_native.call("orient", name, …)`.
//!
//! * `orient_probes`: `Face.normal()` and `_interior_probe` of many faces —
//!   the normal each is asked along and the point it is asked from.
//! * `orient_side_states`: `_face_side_state` of many faces in a row — the
//!   jittered rays of `ray_parity_outside`, their crossings (the same
//!   `ParityTris` the twin counts with) and the vote. Python draws the
//!   random numbers and hands them over; the kernel takes them in the
//!   twin's order.
//!
//! QVector3D is float32, and the Python code goes through it: each vector
//! operation here is Qt's float32 one in Qt's order, each Python float
//! operation an f64 one. `hypot` names this Qt's `length()`
//! (`core._native.qt_hypot`), and `core.orient` checks both kernels against
//! Qt itself before it trusts them.

use numpy::{PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::facegeom::{length, normalized, Hypot, V3};
use crate::parity::Tris;
use crate::plane2d::py_sum;

/// `core.orient._RAYS`.
pub const RAYS: usize = 7;
/// Random numbers one `ray_parity_outside` draws: two per jittered ray.
pub const DRAWS: usize = 2 * (RAYS - 1);

/// What a face reads as (`_face_side_state`): None, "outward", "inward",
/// "interior".
pub const UNDECIDED: u8 = 0;
pub const OUTWARD: u8 = 1;
pub const INWARD: u8 = 2;
pub const INTERIOR: u8 = 3;

/// How `orient_probes` left a face: its normal too short to ask along (no
/// probe), its centroid on its own material (the probe), or a probe only
/// Python can give (off the material: the largest triangle's centroid).
pub const PROBE_NONE: u8 = 0;
pub const PROBE_CENTROID: u8 = 1;
pub const PROBE_PYTHON: u8 = 2;

#[inline]
fn v3(p: [f32; 3]) -> V3 {
    V3(p[0], p[1], p[2])
}

#[inline]
fn add(a: V3, b: V3) -> V3 {
    V3(a.0 + b.0, a.1 + b.1, a.2 + b.2)
}

#[inline]
fn neg(a: V3) -> V3 {
    V3(-a.0, -a.1, -a.2)
}

#[inline]
fn finite(a: V3) -> bool {
    a.0.is_finite() && a.1.is_finite() && a.2.is_finite()
}

/// `core.orient._basis`: two unit vectors perpendicular to `n`.
fn basis(n: V3, h: Hypot) -> (V3, V3) {
    let mut r = V3(1.0, 0.0, 0.0);
    if (r.dot(n, h) as f64).abs() > 0.9 {
        r = V3(0.0, 1.0, 0.0);
    }
    let u = normalized(n.cross(r, h), h);
    let v = normalized(n.cross(u, h), h);
    (u, v)
}

/// The rays of one `ray_parity_outside(origin, direction, …)`: the unit
/// direction, then `RAYS - 1` of it nudged by two of `draws` each (the
/// `rng.uniform(-_JITTER, _JITTER)` values, in the order drawn).
pub fn ray_dirs(direction: V3, draws: &[f64], h: Hypot) -> [[f64; 3]; RAYS] {
    let n = normalized(direction, h);
    let (u, v) = basis(n, h);
    let mut out = [[0.0f64; 3]; RAYS];
    out[0] = [n.0 as f64, n.1 as f64, n.2 as f64];
    for r in 1..RAYS {
        // QVector3D * float: the Python float narrows to float32.
        let a = draws[2 * (r - 1)] as f32;
        let b = draws[2 * (r - 1) + 1] as f32;
        let d = normalized(add(add(n, u.mul(a)), v.mul(b)), h);
        out[r] = [d.0 as f64, d.1 as f64, d.2 as f64];
    }
    out
}

/// The rays cast, in the order cast — kept only when a test asks to see
/// them (`orient_side_rays`): the states alone hardly tell which random
/// numbers went into which ray.
pub type Trace = Vec<[f64; 3]>;

/// `ray_parity_outside` over a packed set: Some(true) outside, Some(false)
/// inside, None on a tied vote.
#[allow(clippy::too_many_arguments)]
fn outside(tris: &Tris, mask: &[bool], skip: i64, origin: V3, direction: V3, draws: &[f64],
           h: Hypot, trace: Option<&mut Trace>) -> Option<bool> {
    let dirs = ray_dirs(direction, draws, h);
    if let Some(t) = trace {
        t.extend_from_slice(&dirs);
    }
    let o = [origin.0 as f64, origin.1 as f64, origin.2 as f64];
    let counts = tris.crossings(o, &dirs, Some(mask), Some(skip));
    let mut out_votes = 0;
    let mut in_votes = 0;
    for c in counts {
        if c % 2 == 0 {
            out_votes += 1;
        } else {
            in_votes += 1;
        }
    }
    if out_votes == in_votes {
        None
    } else {
        Some(out_votes > in_votes)
    }
}

/// One face asked: where it is in the others' arrays.
pub struct Asked {
    /// Which packed set (its component's) it is judged against.
    pub slot: usize,
    /// Its face index in that set: its own triangles do not count.
    pub skip: i64,
    /// Its normal is long enough to ask along.
    pub valid: bool,
    pub normal: [f32; 3],
    pub probe: [f32; 3],
}

/// `_face_side_state` of one face whose queries take `draws` from `at`
/// on: its state and how many queries it made (0, 1 or 2 — `DRAWS` random
/// numbers each). None — abstain — on a normal, a probe or a random number
/// that is not finite, and when `draws` runs out.
fn side_state(sets: &[(&Tris, &[bool])], q: &Asked, draws: &[f64], at: usize, h: Hypot,
              mut trace: Option<&mut Trace>) -> Option<(u8, u8)> {
    if !q.valid {
        return Some((UNDECIDED, 0));
    }
    let (n, probe) = (v3(q.normal), v3(q.probe));
    if !finite(n) || !finite(probe) {
        return None;
    }
    let (tris, mask) = sets[q.slot];
    let take = |k: usize| -> Option<&[f64]> {
        let d = draws.get(at + k * DRAWS..at + (k + 1) * DRAWS)?;
        if d.iter().any(|x| !x.is_finite()) {
            return None;
        }
        Some(d)
    };
    let ahead = outside(tris, mask, q.skip, probe, n, take(0)?, h, trace.as_deref_mut());
    if ahead != Some(false) {
        return Some((if ahead == Some(true) { OUTWARD } else { UNDECIDED }, 1));
    }
    let behind = outside(tris, mask, q.skip, probe, neg(n), take(1)?, h, trace);
    Some((match behind {
        Some(true) => INWARD,
        Some(false) => INTERIOR,
        None => UNDECIDED,
    }, 2))
}

/// From this many faces on, [`side_states`] asks them side by side.
pub const SIDE_BY_SIDE: usize = 1024;

/// `_face_side_state` of each of `asked`, in order, with one stream of
/// random numbers: each `ray_parity_outside` takes the next `DRAWS` of
/// `draws`, and the second one of a face (behind it) is only asked — and
/// only draws — when the first reads "inside".
///
/// None — abstain, the Python twin runs — on a normal, a probe or a random
/// number that is not finite, and when `draws` runs out.
pub fn side_states(sets: &[(&Tris, &[bool])], asked: &[Asked], draws: &[f64], h: Hypot,
                   mut trace: Option<&mut Trace>) -> Option<Vec<u8>> {
    if asked.len() >= SIDE_BY_SIDE {
        if let Some(out) = side_states_together(sets, asked, draws, h, trace.as_deref_mut()) {
            return Some(out);
        }
    }
    side_states_in_turn(sets, asked, draws, h, trace)
}

/// [`side_states`], one face after another.
pub fn side_states_in_turn(sets: &[(&Tris, &[bool])], asked: &[Asked], draws: &[f64], h: Hypot,
                           mut trace: Option<&mut Trace>) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(asked.len());
    let mut at = 0usize;
    for q in asked {
        let (state, queries) = side_state(sets, q, draws, at, h, trace.as_deref_mut())?;
        at += queries as usize * DRAWS;
        out.push(state);
    }
    Some(out)
}

/// [`side_states`] with the faces asked side by side. Where a face's
/// random numbers start depends on how many queries every face before it
/// made, so those counts are guessed (one each, a solid that looks out),
/// every face is asked from where the guess puts it, and the counts that
/// come back are the next guess — until a round gives back the counts it
/// started from. Then they are the true ones: the first face always starts
/// at zero, so its count is right, so the second starts where it must, and
/// so on down the row. None when it does not settle, or a face abstains:
/// the faces are then asked in turn.
pub fn side_states_together(sets: &[(&Tris, &[bool])], asked: &[Asked], draws: &[f64], h: Hypot,
                            trace: Option<&mut Trace>) -> Option<Vec<u8>> {
    use rayon::prelude::*;
    let traced = trace.is_some();
    let mut queries: Vec<u8> = asked.iter().map(|q| q.valid as u8).collect();
    for _ in 0..4 {
        let mut starts = Vec::with_capacity(asked.len());
        let mut at = 0usize;
        for &k in &queries {
            starts.push(at);
            at += k as usize * DRAWS;
        }
        let got: Vec<Option<(u8, u8, Trace)>> = asked.par_iter().zip(starts.par_iter())
            .map(|(q, &at)| {
                let mut rays = Trace::new();
                let (state, k) = side_state(sets, q, draws, at, h,
                                            if traced { Some(&mut rays) } else { None })?;
                Some((state, k, rays))
            }).collect();
        let mut states = Vec::with_capacity(asked.len());
        let mut counts = Vec::with_capacity(asked.len());
        let mut cast = Trace::new();
        for g in got {
            let (state, k, rays) = g?;
            states.push(state);
            counts.push(k);
            cast.extend(rays);
        }
        if counts == queries {
            if let Some(t) = trace {
                t.extend(cast);
            }
            return Some(states);
        }
        queries = counts;
    }
    None
}

/// `core.arrangement.plane_basis`.
fn plane_basis(normal: V3, h: Hypot) -> (V3, V3) {
    let n = normalized(normal, h);
    let mut r = V3(1.0, 0.0, 0.0);
    if (r.dot(n, h) as f64).abs() > 0.9 {
        r = V3(0.0, 1.0, 0.0);
    }
    let u = normalized(r.sub(n.mul(r.dot(n, h))), h);
    let v = normalized(n.cross(u, h), h);
    (u, v)
}

/// `core.arrangement._point_in_polygon((0, 0), poly)`; None where Python
/// divides by zero (an edge whose heights are exactly 1e-30 apart).
fn origin_in_polygon(poly: &[(f64, f64)]) -> Option<bool> {
    let (x, y) = (0.0f64, 0.0f64);
    let mut inside = false;
    let n = poly.len();
    if n == 0 {
        return Some(false);
    }
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi) = poly[i];
        let (xj, yj) = poly[j];
        if (yi > y) != (yj > y) {
            let den = yj - yi + 1e-30;
            if den == 0.0 {
                return None;
            }
            if x < (xj - xi) * (y - yi) / den + xi {
                inside = !inside;
            }
        }
        j = i;
    }
    Some(inside)
}

/// `Face.normal()` of a loop, and the raw `_face_side_state` test on it.
fn face_normal(lp: &[[f32; 3]], h: Hypot) -> V3 {
    let m = lp.len();
    if m < 3 {
        return V3(0.0, 0.0, 1.0);
    }
    // _newell_normal: doubles over the float32 positions.
    let (mut nx, mut ny, mut nz) = (0.0f64, 0.0f64, 0.0f64);
    for k in 0..m {
        let c = lp[k];
        let n = lp[(k + 1) % m];
        let (x0, y0, z0) = (c[0] as f64, c[1] as f64, c[2] as f64);
        let (x1, y1, z1) = (n[0] as f64, n[1] as f64, n[2] as f64);
        nx += (y0 - y1) * (z0 + z1);
        ny += (z0 - z1) * (x0 + x1);
        nz += (x0 - x1) * (y0 + y1);
    }
    let raw = V3(nx as f32, ny as f32, nz as f32);
    let ln = length(raw, h);
    if (ln as f64) < 1e-9 {
        return V3(0.0, 0.0, 1.0);
    }
    raw.div(ln)
}

/// `Face.centroid()`.
fn face_centroid(lp: &[[f32; 3]]) -> V3 {
    let m = lp.len();
    if m == 0 {
        return V3(0.0, 0.0, 0.0);
    }
    let cnt = m as f64;
    let cx = py_sum(lp.iter().map(|p| p[0] as f64));
    let cy = py_sum(lp.iter().map(|p| p[1] as f64));
    let cz = py_sum(lp.iter().map(|p| p[2] as f64));
    V3((cx / cnt) as f32, (cy / cnt) as f32, (cz / cnt) as f32)
}

/// `core.orient._on_face(face, p)` for a face of normal `n`.
fn on_face(lp: &[[f32; 3]], n: V3, p: V3, h: Hypot, poly: &mut Vec<(f64, f64)>) -> Option<bool> {
    if (length(n, h) as f64) < 1e-12 {
        return Some(true);
    }
    let (u, v) = plane_basis(normalized(n, h), h);
    if !finite(u) || !finite(v) {
        return None;
    }
    let (ux, uy, uz) = (u.0 as f64, u.1 as f64, u.2 as f64);
    let (vx, vy, vz) = (v.0 as f64, v.1 as f64, v.2 as f64);
    poly.clear();
    for q in lp {
        let d = v3(*q).sub(p);
        let (dx, dy, dz) = (d.0 as f64, d.1 as f64, d.2 as f64);
        poly.push((dx * ux + dy * uy + dz * uz, dx * vx + dy * vy + dz * vz));
    }
    origin_in_polygon(poly)
}

/// For each face (its outer loop's corners, `sizes[i]` rows of `pos`):
/// the normal `_face_side_state` asks along, the probe it asks from when
/// that is the face's centroid, and which of the three it is (`PROBE_*`).
///
/// None — abstain — on a corner that is not finite and on arithmetic that
/// stops being finite along the way.
pub fn probes(pos: &[[f32; 3]], sizes: &[usize], h: Hypot)
    -> Option<(Vec<f32>, Vec<f32>, Vec<u8>)> {
    if pos.iter().any(|p| p.iter().any(|c| !c.is_finite())) {
        return None;
    }
    let nf = sizes.len();
    let mut normals = Vec::with_capacity(3 * nf);
    let mut points = Vec::with_capacity(3 * nf);
    let mut kinds = Vec::with_capacity(nf);
    let mut poly: Vec<(f64, f64)> = Vec::new();
    let mut at = 0usize;
    for &m in sizes {
        let lp = pos.get(at..at + m)?;
        at += m;
        let n = face_normal(lp, h);
        if !finite(n) {
            return None;
        }
        normals.extend_from_slice(&[n.0, n.1, n.2]);
        if (length(n, h) as f64) < 1e-9 {
            kinds.push(PROBE_NONE);
            points.extend_from_slice(&[0.0, 0.0, 0.0]);
            continue;
        }
        let c = face_centroid(lp);
        if !finite(c) {
            return None;
        }
        // An empty loop has no centroid on anything: Python's answer.
        let on = m > 0 && on_face(lp, n, c, h, &mut poly)?;
        kinds.push(if on { PROBE_CENTROID } else { PROBE_PYTHON });
        points.extend_from_slice(&[c.0, c.1, c.2]);
    }
    if at != pos.len() {
        return None;
    }
    Some((normals, points, kinds))
}

fn rows3(a: &PyReadonlyArray2<'_, f32>) -> PyResult<Vec<[f32; 3]>> {
    let a = a.as_array();
    if a.shape()[1] != 3 {
        return Err(PyValueError::new_err("expected an (N,3) array"));
    }
    Ok((0..a.shape()[0]).map(|i| [a[[i, 0]], a[[i, 1]], a[[i, 2]]]).collect())
}

/// [`probes`] for `pos` (C,3) float32 — every face's outer loop, one after
/// another — and `sizes` (F,), the corners of each. Returns `(normal (F,3)
/// f32, probe (F,3) f32, kind (F,) u8)`, or None (abstain).
#[pyfunction]
fn orient_probes<'py>(py: Python<'py>, pos: PyReadonlyArray2<'_, f32>,
                      sizes: PyReadonlyArray1<'_, i64>, hypot: &str)
    -> PyResult<Option<(Bound<'py, PyArray2<f32>>, Bound<'py, PyArray2<f32>>,
                        Bound<'py, PyArray1<u8>>)>> {
    let h = crate::hypot_of(hypot)?;
    let pos = rows3(&pos)?;
    let mut sz = Vec::with_capacity(sizes.as_array().len());
    for &s in sizes.as_array().iter() {
        if s < 0 {
            return Err(PyValueError::new_err("negative loop size"));
        }
        sz.push(s as usize);
    }
    if sz.iter().sum::<usize>() != pos.len() {
        return Err(PyValueError::new_err("sizes do not add up to the corners"));
    }
    match probes(&pos, &sz, h) {
        None => Ok(None),
        Some((n, p, k)) => Ok(Some((crate::flat3(py, n)?, crate::flat3(py, p)?,
                                    PyArray1::from_vec(py, k)))),
    }
}

/// The rays of `ray_parity_outside` for each row of `directions` (K,3)
/// float32 with its row of `draws` (K, 12): (K·7, 3) float64, a direction's
/// seven rays in a row. For the check against this Qt.
#[pyfunction]
fn orient_ray_dirs<'py>(py: Python<'py>, directions: PyReadonlyArray2<'_, f32>,
                        draws: PyReadonlyArray2<'_, f64>, hypot: &str)
    -> PyResult<Bound<'py, PyArray2<f64>>> {
    let h = crate::hypot_of(hypot)?;
    let dirs = rows3(&directions)?;
    let dr = draws.as_array();
    if dr.shape()[0] != dirs.len() || dr.shape()[1] != DRAWS {
        return Err(PyValueError::new_err("expected (K,12) draws"));
    }
    let mut flat = Vec::with_capacity(dirs.len() * RAYS * 3);
    let mut row = [0.0f64; DRAWS];
    for (i, d) in dirs.iter().enumerate() {
        for k in 0..DRAWS {
            row[k] = dr[[i, k]];
        }
        for r in ray_dirs(v3(*d), &row, h) {
            flat.extend_from_slice(&r);
        }
    }
    crate::flat3(py, flat)
}

type Sets<'py> = (Vec<Bound<'py, crate::ParityTris>>, Vec<PyReadonlyArray1<'py, bool>>);
type Rows<'py> = (PyReadonlyArray1<'py, i64>, PyReadonlyArray1<'py, i64>,
                  PyReadonlyArray1<'py, bool>, PyReadonlyArray2<'py, f32>,
                  PyReadonlyArray2<'py, f32>);

/// [`side_states`] over the arrays of `orient_side_states`; `how`: 0 as
/// the kernel sees fit, 1 the faces in turn, 2 side by side.
fn states_of(sets: &Sets<'_>, rows: &Rows<'_>, draws: &PyReadonlyArray1<'_, f64>, hypot: &str,
             how: u8, trace: Option<&mut Trace>) -> PyResult<Option<Vec<u8>>> {
    let h = crate::hypot_of(hypot)?;
    let (tris, masks) = sets;
    if tris.len() != masks.len() {
        return Err(PyValueError::new_err("one mask per packed set"));
    }
    let mut packed: Vec<(&Tris, &[bool])> = Vec::with_capacity(tris.len());
    for (t, m) in tris.iter().zip(masks.iter()) {
        let inner = &t.get().inner;
        let m = m.as_slice().map_err(|_| PyValueError::new_err("mask not contiguous"))?;
        if m.len() != inner.len() {
            return Err(PyValueError::new_err("mask length"));
        }
        packed.push((inner, m));
    }
    let (slot, skip, valid) = (rows.0.as_array(), rows.1.as_array(), rows.2.as_array());
    let (normal, probe) = (rows3(&rows.3)?, rows3(&rows.4)?);
    let q = slot.len();
    if skip.len() != q || valid.len() != q || normal.len() != q || probe.len() != q {
        return Err(PyValueError::new_err("rows of the faces asked differ"));
    }
    let mut asked = Vec::with_capacity(q);
    for i in 0..q {
        if slot[i] < 0 || slot[i] as usize >= packed.len() {
            return Err(PyValueError::new_err("slot out of range"));
        }
        asked.push(Asked { slot: slot[i] as usize, skip: skip[i], valid: valid[i],
                           normal: normal[i], probe: probe[i] });
    }
    let draws = draws.as_slice().map_err(|_| PyValueError::new_err("draws not contiguous"))?;
    Ok(match how {
        1 => side_states_in_turn(&packed, &asked, draws, h, trace),
        2 => side_states_together(&packed, &asked, draws, h, trace),
        _ => side_states(&packed, &asked, draws, h, trace),
    })
}

/// [`side_states`]: `tris` and `masks`, one packed set (a component's
/// `ParityTris`) and one mask over its triangles per slot; per face asked,
/// `slot`, `skip` (its face index in the set), `valid`, `normal` and
/// `probe` (Q,3) float32; `draws`, the `rng.uniform(-_JITTER, _JITTER)`
/// values in the order Python draws them. Returns (Q,) u8 — 0 undecided,
/// 1 outward, 2 inward, 3 interior — or None (abstain). `how`: 0 as the
/// kernel sees fit, 1 the faces in turn, 2 side by side (None when that
/// does not settle) — the same answers, for the tests.
#[pyfunction]
#[pyo3(signature = (tris, masks, slot, skip, valid, normal, probe, draws, hypot, how=0))]
#[allow(clippy::too_many_arguments)]
fn orient_side_states<'py>(py: Python<'py>, tris: Vec<Bound<'py, crate::ParityTris>>,
                           masks: Vec<PyReadonlyArray1<'py, bool>>,
                           slot: PyReadonlyArray1<'py, i64>, skip: PyReadonlyArray1<'py, i64>,
                           valid: PyReadonlyArray1<'py, bool>,
                           normal: PyReadonlyArray2<'py, f32>, probe: PyReadonlyArray2<'py, f32>,
                           draws: PyReadonlyArray1<'py, f64>, hypot: &str, how: u8)
    -> PyResult<Option<Bound<'py, PyArray1<u8>>>> {
    let states = states_of(&(tris, masks), &(slot, skip, valid, normal, probe), &draws, hypot,
                           how, None)?;
    Ok(states.map(|s| PyArray1::from_vec(py, s)))
}

/// `orient_side_states` and, with the states, every ray it cast — (R,3)
/// float64, in the order `ray_parity_outside` casts them: seven a query,
/// one or two queries a face. For the tests: the states alone hardly tell
/// which random numbers went into which ray.
#[pyfunction]
#[pyo3(signature = (tris, masks, slot, skip, valid, normal, probe, draws, hypot, how=0))]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn orient_side_rays<'py>(py: Python<'py>, tris: Vec<Bound<'py, crate::ParityTris>>,
                         masks: Vec<PyReadonlyArray1<'py, bool>>,
                         slot: PyReadonlyArray1<'py, i64>, skip: PyReadonlyArray1<'py, i64>,
                         valid: PyReadonlyArray1<'py, bool>,
                         normal: PyReadonlyArray2<'py, f32>, probe: PyReadonlyArray2<'py, f32>,
                         draws: PyReadonlyArray1<'py, f64>, hypot: &str, how: u8)
    -> PyResult<Option<(Bound<'py, PyArray1<u8>>, Bound<'py, PyArray2<f64>>)>> {
    let mut cast = Trace::new();
    let states = states_of(&(tris, masks), &(slot, skip, valid, normal, probe), &draws, hypot,
                           how, Some(&mut cast))?;
    match states {
        None => Ok(None),
        Some(s) => {
            let flat: Vec<f64> = cast.iter().flat_map(|r| r.iter().copied()).collect();
            Ok(Some((PyArray1::from_vec(py, s), crate::flat3(py, flat)?)))
        }
    }
}

/// Add this family's functions here (names start with `orient_`).
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(orient_probes, m)?)?;
    m.add_function(wrap_pyfunction!(orient_ray_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(orient_side_states, m)?)?;
    m.add_function(wrap_pyfunction!(orient_side_rays, m)?)?;
    Ok(())
}
