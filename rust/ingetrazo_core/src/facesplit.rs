// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! Splitting a face along drawn edges (`core/topology.py`).
//!
//! A "plan" kernel: it does the arithmetic on flat arrays and returns a plan
//! (indices and coordinates); Python keeps the order of the steps and applies
//! the plan to the objects that already exist. It may abstain by returning
//! None — the Python twin then runs untouched. Shared helpers and Python's
//! own arithmetic (hypot, sum, round, atan2) live in `crate::plane2d`; the
//! Python side asks for a kernel with `core.topo_native.kernel("facesplit", name)`.

use numpy::PyReadonlyArray2;
use pyo3::prelude::*;

use crate::facegeom::{length, Hypot, V3};

#[inline]
fn v3(p: [f32; 3]) -> V3 {
    V3(p[0], p[1], p[2])
}

/// For the edge from `va` along `ab` (its length `len`, not zero) and the
/// point `vp`: the parameter of the point's foot on the edge and the
/// point's distance to that foot, as Python gets them through QVector3D.
#[inline]
fn terms(va: V3, ab: V3, len: f64, vp: V3, h: Hypot) -> (f64, f64) {
    let t = vp.sub(va).dot(ab, h) as f64 / (len * len);
    // QVector3D * float: the Python float narrows to float32.
    let s = ab.mul(t as f32);
    let foot = V3(va.0 + s.0, va.1 + s.1, va.2 + s.2);
    (t, length(vp.sub(foot), h) as f64)
}

/// `core.topology.refine_loop_with_points` without the welding test: for
/// each edge `i` of the closed loop `lp`, the `pts` lying on its interior,
/// nearest the edge's start first — `(i, j)` pairs, edges in loop order.
/// The Python side drops the points that weld to an end of their edge
/// (`same_position` rounds in decimal, which stays Python's) and builds
/// the new loop.
///
/// QVector3D is float32: each vector operation here is Qt's float32 one in
/// Qt's order, each Python float operation an f64 one. `h` names this Qt's
/// `length()` (and, with it, whether its dot product is fused).
///
/// None — abstain, the Python twin runs — on a tolerance that is not a
/// positive number and on anything not finite along the way.
pub fn refine_loop(lp: &[[f32; 3]], pts: &[[f32; 3]], tol: f64, h: Hypot)
    -> Option<Vec<(usize, usize)>> {
    if !(tol > 0.0) || !tol.is_finite() {
        return None;
    }
    if lp.iter().any(|p| p.iter().any(|c| !c.is_finite())) {
        return None;
    }
    let n = lp.len();
    let mut out: Vec<(usize, usize)> = Vec::new();
    let mut on: Vec<(f64, usize)> = Vec::new();
    for i in 0..n {
        let (a, b) = (lp[i], lp[(i + 1) % n]);
        let (va, vb) = (v3(a), v3(b));
        let ab = vb.sub(va);
        let len = length(ab, h) as f64;
        if !len.is_finite() {
            return None;
        }
        if len < tol {
            continue;
        }
        // The edge's box grown by the tolerance, in Python floats.
        let mut big = 0.0f64;
        for c in a.iter().chain(b.iter()) {
            let v = (*c as f64).abs();
            if v > big {
                big = v;
            }
        }
        let g = 2.0 * tol + 1e-6 * big;
        let mut lo = [0.0f64; 3];
        let mut hi = [0.0f64; 3];
        for k in 0..3 {
            let (x, y) = (a[k] as f64, b[k] as f64);
            lo[k] = (if y < x { y } else { x }) - g;
            hi[k] = (if y > x { y } else { x }) + g;
        }
        let end = tol / len;
        on.clear();
        for (j, p) in pts.iter().enumerate() {
            // A NaN or an infinite point is in no box, as in NumPy.
            if !(0..3).all(|k| {
                let x = p[k] as f64;
                x >= lo[k] && x <= hi[k]
            }) {
                continue;
            }
            let (t, off) = terms(va, ab, len, v3(*p), h);
            if !t.is_finite() {
                return None;
            }
            if t <= end || t >= 1.0 - end {
                continue;
            }
            if !off.is_finite() {
                return None;
            }
            if off < tol {
                on.push((t, j));
            }
        }
        // list.sort(key=t): stable, and every t here is a number.
        on.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap_or(std::cmp::Ordering::Equal));
        out.extend(on.iter().map(|&(_, j)| (i, j)));
    }
    Some(out)
}

fn rows3(a: &PyReadonlyArray2<'_, f32>) -> PyResult<Vec<[f32; 3]>> {
    let a = a.as_array();
    if a.shape()[1] != 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected an (N,3) array"));
    }
    Ok((0..a.shape()[0]).map(|i| [a[[i, 0]], a[[i, 1]], a[[i, 2]]]).collect())
}

/// [`refine_loop`] for `loop_xyz` (N,3) and `pts` (M,3) float32 — the
/// components QVector3D holds — and the `hypot` formula of this Qt.
#[pyfunction]
fn facesplit_refine_loop(loop_xyz: PyReadonlyArray2<'_, f32>, pts: PyReadonlyArray2<'_, f32>,
                         tol: f64, hypot: &str) -> PyResult<Option<Vec<(usize, usize)>>> {
    let h = crate::hypot_of(hypot)?;
    Ok(refine_loop(&rows3(&loop_xyz)?, &rows3(&pts)?, tol, h))
}

/// The numbers behind [`refine_loop`] for the start-up check against this
/// Qt: per row of `a`, `b`, `p` (K,3) float32, `(length of a–b, parameter
/// of p, distance of p to its foot)` — the last two NaN on a zero length.
#[pyfunction]
fn facesplit_refine_terms(a: PyReadonlyArray2<'_, f32>, b: PyReadonlyArray2<'_, f32>,
                          p: PyReadonlyArray2<'_, f32>, hypot: &str)
    -> PyResult<Vec<(f64, f64, f64)>> {
    let h = crate::hypot_of(hypot)?;
    let (a, b, p) = (rows3(&a)?, rows3(&b)?, rows3(&p)?);
    if a.len() != b.len() || a.len() != p.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("rows"));
    }
    Ok((0..a.len()).map(|i| {
        let va = v3(a[i]);
        let ab = v3(b[i]).sub(va);
        let len = length(ab, h) as f64;
        if len == 0.0 {
            return (len, f64::NAN, f64::NAN);
        }
        let (t, off) = terms(va, ab, len, v3(p[i]), h);
        (len, t, off)
    }).collect())
}

/// Add this family's functions here (names start with `facesplit_`).
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(facesplit_refine_loop, m)?)?;
    m.add_function(wrap_pyfunction!(facesplit_refine_terms, m)?)?;
    Ok(())
}
