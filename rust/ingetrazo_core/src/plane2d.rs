// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! What the topological kernels (arrange, outline, cycles, facesplit) share:
//! the 2D helpers of `core/arrangement.py` and the pieces of Python's own
//! arithmetic that are not IEEE primitives — `math.hypot`, `sum()` of
//! floats, `round()` — ported so they give the same bits.
//!
//! Each helper is also a `topo_*` function of the module, so
//! `tests/test_topo_native_helpers.py` compares it with Python bit for bit
//! and `core/topo_native.py` probes the arithmetic ones at start-up: if this
//! Python's `math.hypot`, `math.atan2` or `sum()` do not match, every
//! topological kernel stays off.
//!
//! Inputs are finite f64 pairs; a kernel that meets NaN/inf abstains (Python
//! sets and sorts do things with NaN no port should imitate).

// The families pick what they need; until they do, some of it has no user.
#![allow(dead_code)]

use numpy::{PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

pub use crate::facegeom::py_sum as py_sum_mode;

/// `core.arrangement._TOL`, `_EPS`, `_ON_SEG` (the test checks they agree).
pub const TOL: f64 = 1e-4;
pub const EPS: f64 = 1e-7;
pub const ON_SEG: f64 = 1e-4;

pub type P2 = (f64, f64);

// ---- Python's arithmetic ---------------------------------------------------

/// Python's `sum()` of floats, 3.12+ (Neumaier). The gate checks at start-up
/// that this Python's sum() is that one.
#[inline]
pub fn py_sum<I: Iterator<Item = f64>>(xs: I) -> f64 {
    py_sum_mode(xs, true)
}

/// Python's `min(a, b)` / `max(a, b)`: the first unless the second is
/// strictly smaller / larger.
#[inline]
pub fn py_min2(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}
#[inline]
pub fn py_max2(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// Python's `round(x)` (ties to even) when it fits an i64, else None: the
/// kernel abstains (Python goes on with a big int, or raises on NaN/inf).
#[inline]
pub fn py_round(x: f64) -> Option<i64> {
    let r = x.round_ties_even();
    // Exactly representable bounds: [-2^63, 2^63).
    if r >= -9223372036854775808.0 && r < 9223372036854775808.0 {
        Some(r as i64)
    } else {
        None
    }
}

/// `math.atan2(y, x)`: the platform libm's, as CPython's is (the gate
/// checks it at start-up).
#[inline]
pub fn py_atan2(y: f64, x: f64) -> f64 {
    y.atan2(x)
}

/// C's `frexp` exponent of a positive finite `x`: `x = m·2^e`, m in [0.5, 1).
#[inline]
fn frexp_exp(x: f64) -> i32 {
    let bits = x.to_bits();
    let biased = ((bits >> 52) & 0x7ff) as i32;
    if biased != 0 {
        biased - 1022
    } else {
        // Subnormal: mant·2^-1074, highest set bit p → [2^(p-1074), 2^(p-1073)).
        let mant = bits & ((1u64 << 52) - 1);
        let p = 63 - mant.leading_zeros() as i32;
        p - 1073
    }
}

/// `ldexp(1.0, k)` for k in [-1074, 1023].
#[inline]
fn pow2(k: i32) -> f64 {
    if k >= -1022 {
        f64::from_bits(((k + 1023) as u64) << 52)
    } else {
        f64::from_bits(1u64 << (k + 1074))
    }
}

/// CPython's `dl_mul`: x·y as an exact (hi, lo) pair.
#[inline]
fn dl_mul(x: f64, y: f64) -> (f64, f64) {
    let z = x * y;
    (z, x.mul_add(y, -z))
}

/// CPython's `dl_fast_sum`: a+b exactly, |a| >= |b|.
#[inline]
fn dl_fast_sum(a: f64, b: f64) -> (f64, f64) {
    let x = a + b;
    (x, (a - x) + b)
}

/// CPython's `vector_norm` (Modules/mathmodule.c, 3.12+): `vec` holds the
/// absolute values, `max` the largest.
fn vector_norm<const N: usize>(vec: &mut [f64; N], max: f64, found_nan: bool) -> f64 {
    if max.is_infinite() {
        return max;
    }
    if found_nan {
        return f64::NAN;
    }
    if max == 0.0 || N <= 1 {
        return max;
    }
    let max_e = frexp_exp(max);
    if max_e < -1023 {
        // ldexp(1.0, -max_e) would overflow: subnormals to normals first.
        for v in vec.iter_mut() {
            *v /= f64::MIN_POSITIVE;
        }
        return f64::MIN_POSITIVE * vector_norm(vec, max / f64::MIN_POSITIVE, found_nan);
    }
    let scale = pow2(-max_e);
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for &v in vec.iter() {
        let x = v * scale;                  // lossless scaling
        let pr = dl_mul(x, x);              // lossless squaring
        let sm = dl_fast_sum(csum, pr.0);   // lossless addition
        csum = sm.0;
        frac1 += pr.1;                      // lossy addition
        frac2 += sm.1;                      // lossy addition
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let pr = dl_mul(-h, h);
    let sm = dl_fast_sum(csum, pr.0);
    csum = sm.0;
    frac1 += pr.1;
    frac2 += sm.1;
    let x = csum - 1.0 + (frac1 + frac2);
    h += x / (2.0 * h);                     // differential correction
    h / scale
}

/// `math.hypot(*v)` of CPython 3.12+ — its own algorithm, not libm's hypot.
pub fn py_hypot_n<const N: usize>(v: [f64; N]) -> f64 {
    let mut vec = [0.0f64; N];
    let mut max = 0.0f64;
    let mut found_nan = false;
    for (i, &x) in v.iter().enumerate() {
        let x = x.abs();
        vec[i] = x;
        found_nan |= x.is_nan();
        if x > max {
            max = x;
        }
    }
    vector_norm(&mut vec, max, found_nan)
}

/// `math.hypot(x, y)`.
#[inline]
pub fn py_hypot(x: f64, y: f64) -> f64 {
    py_hypot_n([x, y])
}

// ---- core/arrangement.py helpers -------------------------------------------

/// `_signed_area(loop)`.
pub fn signed_area(lp: &[P2]) -> f64 {
    let mut s = 0.0f64;
    let n = lp.len();
    for i in 0..n {
        let (x0, y0) = lp[i];
        let (x1, y1) = lp[(i + 1) % n];
        s += x0 * y1 - x1 * y0;
    }
    s * 0.5
}

/// `_point_in_polygon(p, poly)`: even-odd ray cast, with its `1e-30`.
/// (Python raises ZeroDivisionError when `yj - yi + 1e-30` is exactly 0 on a
/// crossing edge — two heights 1e-30 apart; here that edge compares against
/// an infinity instead. No model has such an edge.)
pub fn point_in_polygon(p: P2, poly: &[P2]) -> bool {
    let (x, y) = p;
    let mut inside = false;
    let n = poly.len();
    if n == 0 {
        return false;
    }
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi) = poly[i];
        let (xj, yj) = poly[j];
        if ((yi > y) != (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi + 1e-30) + xi) {
            inside = !inside;
        }
        j = i;
    }
    inside
}

/// `_area_floor(xy)`: the least area a traced loop needs to be a face.
pub fn area_floor(xy: &[P2]) -> f64 {
    let n = xy.len();
    let per = py_sum((0..n).map(|i| {
        let a = xy[i];
        let b = xy[(i + 1) % n];
        py_hypot(b.0 - a.0, b.1 - a.1)
    }));
    py_min2(TOL, TOL * per / 2.0)
}

/// `scan_interior_point(outer, holes)`: the middle of the widest span of a
/// horizontal line between two consecutive vertex heights, or None.
pub fn scan_interior_point(loops: &[&[P2]]) -> Option<P2> {
    // sorted({p[1] ...}) without the set: a repeated height only adds a band
    // of no height, skipped below like any band under 1e-9.
    let mut ys: Vec<f64> = loops.iter().flat_map(|lp| lp.iter().map(|p| p.1)).collect();
    ys.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let mut best: Option<(f64, P2)> = None;
    let mut xs: Vec<f64> = Vec::new();
    for k in 0..ys.len().saturating_sub(1) {
        let (y0, y1) = (ys[k], ys[k + 1]);
        if y1 - y0 < 1e-9 {
            continue;
        }
        let y = (y0 + y1) / 2.0;
        xs.clear();
        for lp in loops {
            let n = lp.len();
            for i in 0..n {
                let (ax, ay) = lp[i];
                let (bx, by) = lp[(i + 1) % n];
                if (ay > y) != (by > y) {
                    xs.push(ax + (y - ay) * (bx - ax) / (by - ay));
                }
            }
        }
        xs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mut i = 0;
        while i + 1 < xs.len() {
            let (a, b) = (xs[i], xs[i + 1]);
            let w = py_min2(b - a, y1 - y0);
            if best.map_or(true, |(bw, _)| w > bw) {
                best = Some((w, ((a + b) / 2.0, y)));
            }
            i += 2;
        }
    }
    best.map(|(_, p)| p)
}

/// `_interior_point(loop)`: a point inside the polygon, good enough for
/// nesting. None for fewer than 2 points, where Python raises: abstain.
pub fn interior_point(lp: &[P2]) -> Option<P2> {
    let n = lp.len();
    if n < 2 {
        return None;
    }
    let cx = py_sum(lp.iter().map(|p| p.0)) / n as f64;
    let cy = py_sum(lp.iter().map(|p| p.1)) / n as f64;
    if point_in_polygon((cx, cy), lp) {
        return Some((cx, cy));
    }
    let (ax, ay) = lp[0];
    let (bx, by) = lp[1];
    let (mx, my) = ((ax + bx) / 2.0, (ay + by) / 2.0);
    let p = (mx * 0.999 + cx * 0.001, my * 0.999 + cy * 0.001);
    if point_in_polygon(p, lp) {
        return Some(p);
    }
    Some(scan_interior_point(&[lp]).unwrap_or(p))
}

// ---- The same, for Python (tests and the start-up probes) -------------------

/// An (N,2) float64 array as points; ValueError when it is not (N,2).
pub fn points_of(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P2>> {
    let a = a.as_array();
    if a.shape()[1] != 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected an (N,2) array"));
    }
    Ok((0..a.shape()[0]).map(|i| (a[[i, 0]], a[[i, 1]])).collect())
}

/// Whether every coordinate is finite (a kernel abstains otherwise).
pub fn all_finite(pts: &[P2]) -> bool {
    pts.iter().all(|p| p.0.is_finite() && p.1.is_finite())
}

fn need_finite(pts: &[P2]) -> PyResult<()> {
    if all_finite(pts) {
        Ok(())
    } else {
        Err(pyo3::exceptions::PyValueError::new_err("non-finite coordinate"))
    }
}

/// ``math.hypot(x, y)`` of each row of ``xy`` (N,2).
#[pyfunction]
fn topo_hypot<'py>(py: Python<'py>, xy: PyReadonlyArray2<'_, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let pts = points_of(&xy)?;
    Ok(PyArray1::from_vec(py, pts.iter().map(|p| py_hypot(p.0, p.1)).collect()))
}

/// ``math.hypot(x, y, z)`` of each row of ``xyz`` (N,3).
#[pyfunction]
fn topo_hypot3<'py>(py: Python<'py>, xyz: PyReadonlyArray2<'_, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let a = xyz.as_array();
    if a.shape()[1] != 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected an (N,3) array"));
    }
    Ok(PyArray1::from_vec(
        py,
        (0..a.shape()[0]).map(|i| py_hypot_n([a[[i, 0]], a[[i, 1]], a[[i, 2]]])).collect(),
    ))
}

/// ``math.atan2(y, x)`` of each row of ``yx`` (N,2): column 0 is y.
#[pyfunction]
fn topo_atan2<'py>(py: Python<'py>, yx: PyReadonlyArray2<'_, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let pts = points_of(&yx)?;
    Ok(PyArray1::from_vec(py, pts.iter().map(|p| py_atan2(p.0, p.1)).collect()))
}

/// ``sum(values)`` as Python 3.12+ adds floats.
#[pyfunction]
fn topo_sum(values: PyReadonlyArray1<'_, f64>) -> f64 {
    py_sum(values.as_array().iter().copied())
}

/// ``round(x)`` of each value, or None where it does not fit 64 bits.
#[pyfunction]
fn topo_round(values: PyReadonlyArray1<'_, f64>) -> Vec<Option<i64>> {
    values.as_array().iter().map(|&x| py_round(x)).collect()
}

/// ``_point_in_polygon(p, poly)`` for each row of ``points``.
#[pyfunction]
fn topo_point_in_polygon(points: PyReadonlyArray2<'_, f64>, poly: PyReadonlyArray2<'_, f64>) -> PyResult<Vec<bool>> {
    let (pts, poly) = (points_of(&points)?, points_of(&poly)?);
    Ok(pts.iter().map(|&p| point_in_polygon(p, &poly)).collect())
}

#[pyfunction]
fn topo_signed_area(poly: PyReadonlyArray2<'_, f64>) -> PyResult<f64> {
    Ok(signed_area(&points_of(&poly)?))
}

#[pyfunction]
fn topo_area_floor(poly: PyReadonlyArray2<'_, f64>) -> PyResult<f64> {
    Ok(area_floor(&points_of(&poly)?))
}

/// ``_interior_point(loop)``; ValueError on non-finite input or < 2 points.
#[pyfunction]
fn topo_interior_point(poly: PyReadonlyArray2<'_, f64>) -> PyResult<P2> {
    let lp = points_of(&poly)?;
    need_finite(&lp)?;
    interior_point(&lp).ok_or_else(|| pyo3::exceptions::PyValueError::new_err("fewer than 2 points"))
}

/// ``scan_interior_point(outer, holes)``; ValueError on non-finite input.
#[pyfunction]
#[pyo3(signature = (outer, holes=Vec::new()))]
fn topo_scan_interior_point(
    outer: PyReadonlyArray2<'_, f64>,
    holes: Vec<PyReadonlyArray2<'_, f64>>,
) -> PyResult<Option<P2>> {
    let mut loops = vec![points_of(&outer)?];
    for h in &holes {
        loops.push(points_of(h)?);
    }
    for lp in &loops {
        need_finite(lp)?;
    }
    let refs: Vec<&[P2]> = loops.iter().map(|l| l.as_slice()).collect();
    Ok(scan_interior_point(&refs))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // What core/topo_native.py asks for before it turns any kernel on: bump
    // it when a helper's contract changes.
    m.add("TOPO_API", 1)?;
    m.add("TOPO_CONSTANTS", (TOL, EPS, ON_SEG))?;
    m.add_function(wrap_pyfunction!(topo_hypot, m)?)?;
    m.add_function(wrap_pyfunction!(topo_hypot3, m)?)?;
    m.add_function(wrap_pyfunction!(topo_atan2, m)?)?;
    m.add_function(wrap_pyfunction!(topo_sum, m)?)?;
    m.add_function(wrap_pyfunction!(topo_round, m)?)?;
    m.add_function(wrap_pyfunction!(topo_point_in_polygon, m)?)?;
    m.add_function(wrap_pyfunction!(topo_signed_area, m)?)?;
    m.add_function(wrap_pyfunction!(topo_area_floor, m)?)?;
    m.add_function(wrap_pyfunction!(topo_interior_point, m)?)?;
    m.add_function(wrap_pyfunction!(topo_scan_interior_point, m)?)?;
    Ok(())
}
