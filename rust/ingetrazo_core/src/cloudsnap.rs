// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! The point of a linked cloud under the cursor (#1920):
//! ``georef.pointcloud.nearest_screen_point_in``, the same arithmetic in
//! the same order, over the nodes the snap searches.
//!
//! The hover asks it on every mouse move, over every node near the cursor
//! — a few hundred thousand points with the nodes the cursor brought —
//! where NumPy takes some 25 ns a point. Here a block of points is first
//! tried without a division, a pixel wider than the reach (``near``); the
//! few that pass go through the Python function's arithmetic, so the answer
//! is the one it gives, bit for bit. Past :data:`ONE_THREAD` points, runs
//! are scanned in parallel and their candidates put back in order — not
//! below: between two mouse moves the pool's threads have gone to sleep,
//! and waking many costs more than a quarter of a million points take.

use numpy::PyReadonlyArray2;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use rayon::prelude::*;

/// Points a run scanned by one task holds at most.
const RUN: usize = 1 << 16;
/// Up to this many points, one thread scans them all.
const ONE_THREAD: usize = 1 << 18;
/// Points the division-free test tries at once.
const BLOCK: usize = 256;
/// How much wider than the reach, in pixels, the division-free test is: far
/// more than its rounding can differ from the exact one's (well under a
/// millionth of a pixel at the depths the snap takes, ``w > 1e-6``).
const SLACK_PX: f64 = 1.0;

/// The cursor and the projection, as the Python function takes them.
#[derive(Clone, Debug)]
pub struct Cursor {
    /// Row-major ``(4, 4)``: clip = m · (p, 1).
    pub m: [f64; 16],
    pub width: f64,
    pub height: f64,
    pub px: f64,
    pub py: f64,
    pub radius: f64,
}

/// A point within reach: its depth (clip w), squared distance in pixels,
/// and where it is (array ``k``, row ``i``).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Hit {
    pub w: f64,
    pub d2: f64,
    pub k: usize,
    pub i: usize,
}

/// The point at ``p`` if the snap can take it: the Python function's test,
/// its arithmetic in its order.
#[inline]
fn exact(p: &[f32], c: &Cursor, planes: &[[f64; 4]]) -> Option<(f64, f64)> {
    let m = &c.m;
    let r = c.radius;
    let (x, y, z) = (p[0] as f64, p[1] as f64, p[2] as f64);
    let cw = x * m[12] + y * m[13] + z * m[14] + m[15];
    if !(cw > 1e-6) {
        return None;
    }
    let cx = x * m[0] + y * m[1] + z * m[2] + m[3];
    let dx = (cx / cw * 0.5 + 0.5) * c.width - c.px;
    if !(dx.abs() <= r) {
        return None;
    }
    let cy = x * m[4] + y * m[5] + z * m[6] + m[7];
    let dy = (1.0 - (cy / cw * 0.5 + 0.5)) * c.height - c.py;
    if !(dy.abs() <= r) {
        return None;
    }
    let d2 = dx * dx + dy * dy;
    if !(d2 <= r * r) {
        return None;
    }
    if !planes.iter().all(|q| x * q[0] + y * q[1] + z * q[2] + q[3] >= -1e-6) {
        return None;
    }
    Some((cw, d2))
}

/// The points within reach of a run of ``pts`` (x, y, z, x, … float32) —
/// rows ``base``.. of array ``k`` — in order.
///
/// ``dx·w`` is ``x·ax + y·ay + z·az + a`` — the screen offset times the
/// depth, with no division — so a block is first tried that way, a pixel
/// wider than the reach, all its points at once; only those that pass are
/// tried by :func:`exact`, which alone decides.
fn scan(pts: &[f32], k: usize, base: usize, c: &Cursor, planes: &[[f64; 4]],
        out: &mut Vec<Hit>) {
    let m = &c.m;
    let (hw, hh) = (0.5 * c.width, 0.5 * c.height);
    let (ox, oy) = (hw - c.px, hh - c.py);
    let ax = [m[0] * hw + m[12] * ox, m[1] * hw + m[13] * ox,
              m[2] * hw + m[14] * ox, m[3] * hw + m[15] * ox];
    let ay = [m[12] * oy - m[4] * hh, m[13] * oy - m[5] * hh,
              m[14] * oy - m[6] * hh, m[15] * oy - m[7] * hh];
    let reach = c.radius + SLACK_PX;
    let mut near = [false; BLOCK];
    for (b, block) in pts.chunks(3 * BLOCK).enumerate() {
        for (j, p) in block.chunks_exact(3).enumerate() {
            let (x, y, z) = (p[0] as f64, p[1] as f64, p[2] as f64);
            let cw = x * m[12] + y * m[13] + z * m[14] + m[15];
            let qx = x * ax[0] + y * ax[1] + z * ax[2] + ax[3];
            let qy = x * ay[0] + y * ay[1] + z * ay[2] + ay[3];
            let lim = reach * cw;
            near[j] = (cw > 1e-6) & (qx.abs() <= lim) & (qy.abs() <= lim);
        }
        for (j, p) in block.chunks_exact(3).enumerate() {
            if !near[j] {
                continue;
            }
            if let Some((w, d2)) = exact(p, c, planes) {
                out.push(Hit { w, d2, k, i: base + b * BLOCK + j });
            }
        }
    }
}

/// ``(k, i)`` of the point the snap takes among all of ``arrays`` (each
/// x, y, z float32 a point), or ``None``: of those within the radius and
/// kept by every plane, the layer nearest the eye (``w <= nearest·1.03 +
/// 0.02``), then the closest to the cursor, the first in ``(k, i)`` order
/// of equals.
pub fn nearest(arrays: &[&[f32]], c: &Cursor, planes: &[[f64; 4]]) -> Option<(usize, usize)> {
    let total: usize = arrays.iter().map(|a| a.len() / 3).sum();
    let mut hits: Vec<Hit> = Vec::new();
    if total <= ONE_THREAD {
        for (k, a) in arrays.iter().enumerate() {
            scan(a, k, 0, c, planes, &mut hits);
        }
    } else {
        let runs: Vec<(usize, usize)> = arrays.iter().enumerate()
            .flat_map(|(k, a)| (0..a.len() / 3).step_by(RUN).map(move |s| (k, s)))
            .collect();
        // Collected in the runs' order: (k, i) order, as Python's.
        let parts: Vec<Vec<Hit>> = runs.par_iter().map(|&(k, s)| {
            let n = arrays[k].len() / 3;
            let e = (s + RUN).min(n);
            let mut v = Vec::new();
            scan(&arrays[k][3 * s..3 * e], k, s, c, planes, &mut v);
            v
        }).collect();
        hits = parts.into_iter().flatten().collect();
    }
    let nearest = hits.iter().map(|h| h.w).fold(f64::INFINITY, f64::min);
    if !nearest.is_finite() {
        return None;
    }
    let limit = nearest * 1.03 + 0.02;
    let mut best: Option<Hit> = None;
    for h in hits {
        if h.w <= limit && best.is_none_or(|b| h.d2 < b.d2) {
            best = Some(h);
        }
    }
    best.map(|h| (h.k, h.i))
}

/// ``georef.pointcloud.nearest_screen_point_in``: of the points of
/// ``arrays`` (``(N, 3)`` float32 each, one frame) within ``radius`` pixels
/// of ``(px, py)`` in a ``width`` × ``height`` view through ``mvp`` (16
/// numbers, row-major) and kept by every row ``(n, d)`` of ``planes``
/// (``n·p + d >= -1e-6``), the one in the layer nearest the eye closest to
/// the cursor: ``(k, i)``, point ``i`` of ``arrays[k]``, or ``None``.
#[pyfunction]
#[pyo3(signature = (arrays, mvp, width, height, px, py_, radius, planes=None))]
#[allow(clippy::too_many_arguments)]
pub fn cloud_nearest_px<'py>(py: Python<'py>, arrays: Vec<PyReadonlyArray2<'py, f32>>,
                             mvp: Vec<f64>, width: f64, height: f64, px: f64, py_: f64,
                             radius: f64, planes: Option<PyReadonlyArray2<'py, f64>>)
    -> PyResult<Option<(usize, usize)>> {
    if mvp.len() != 16 {
        return Err(PyValueError::new_err("mvp must be 16 numbers"));
    }
    let mut m = [0.0f64; 16];
    m.copy_from_slice(&mvp);
    let views: Vec<_> = arrays.iter().map(|a| a.as_array()).collect();
    if views.iter().any(|v| v.shape()[1] != 3) {
        return Err(PyValueError::new_err("arrays must be (N, 3)"));
    }
    // Read in place where contiguous (a node's positions are).
    let owned: Vec<Option<Vec<f32>>> = views.iter()
        .map(|v| match v.as_slice() {
            Some(_) => None,
            None => Some(v.iter().copied().collect()),
        })
        .collect();
    let slices: Vec<&[f32]> = views.iter().zip(&owned)
        .map(|(v, o)| match o {
            Some(o) => o.as_slice(),
            None => v.as_slice().unwrap(),
        })
        .collect();
    let rows: Vec<[f64; 4]> = match &planes {
        Some(p) => {
            let p = p.as_array();
            if p.shape()[1] != 4 {
                return Err(PyValueError::new_err("planes must be (k, 4)"));
            }
            p.rows().into_iter().map(|r| [r[0], r[1], r[2], r[3]]).collect()
        }
        None => Vec::new(),
    };
    let c = Cursor { m, width, height, px, py: py_, radius };
    Ok(py.detach(|| nearest(&slices, &c, &rows)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A top view of local (0..10)² on a 200 px square, as the Python tests'.
    fn top() -> Cursor {
        let mut m = [0.0; 16];
        m[0] = 0.2;
        m[3] = -1.0;
        m[5] = 0.2;
        m[7] = -1.0;
        m[10] = -0.01;
        m[15] = 1.0;
        Cursor { m, width: 200.0, height: 200.0, px: 100.0, py: 100.0, radius: 8.0 }
    }

    fn persp() -> Cursor {
        // The eye at z = 10 looking down: w = 10 - z.
        let mut c = top();
        c.m[12] = 0.0;
        c.m[14] = -1.0;
        c.m[15] = 10.0;
        c.m[0] = 2.0;
        c.m[3] = -10.0;
        c.m[5] = 2.0;
        c.m[7] = -10.0;
        c
    }

    #[test]
    fn the_closest_on_screen_of_one_layer() {
        let a = [5.2f32, 5.0, 0.0, 9.0, 9.0, 0.0];
        let b = [5.05f32, 5.0, 0.0];
        assert_eq!(nearest(&[&a, &b], &top(), &[]), Some((1, 0)));
        assert_eq!(nearest(&[&a], &top(), &[]), Some((0, 0)));
        let far = [9.0f32, 9.0, 0.0];
        assert_eq!(nearest(&[&far], &top(), &[]), None);
        assert_eq!(nearest(&[], &top(), &[]), None);
    }

    #[test]
    fn the_layer_nearest_the_eye_wins_across_arrays() {
        // Under the cursor exactly but deeper, against one a little off it
        // and nearer the eye: the nearer one, whichever array it is in.
        let deep = [5.0f32, 5.0, 0.0];
        let high = [5.1f32, 5.0, 5.0];
        assert_eq!(nearest(&[&deep, &high], &persp(), &[]), Some((1, 0)));
        assert_eq!(nearest(&[&high, &deep], &persp(), &[]), Some((0, 0)));
    }

    #[test]
    fn planes_leave_out_the_hidden_side_and_equals_go_in_order() {
        let a = [5.0f32, 5.0, 0.0, 5.0, 5.0, 2.0];
        // Keep z <= 1: the second point is cut.
        let cut = [[0.0, 0.0, -1.0, 1.0]];
        assert_eq!(nearest(&[&a], &top(), &cut), Some((0, 0)));
        let b = [5.0f32, 5.0, 0.0];
        assert_eq!(nearest(&[&b, &b], &top(), &[]), Some((0, 0)));
    }

    /// Every point through :func:`exact`, none skipped.
    fn scan_exact(pts: &[f32], c: &Cursor, planes: &[[f64; 4]]) -> Vec<Hit> {
        pts.chunks_exact(3).enumerate()
            .filter_map(|(i, p)| exact(p, c, planes).map(|(w, d2)| Hit { w, d2, k: 0, i }))
            .collect()
    }

    struct Lcg(u64);

    impl Lcg {
        fn next(&mut self) -> f64 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (self.0 >> 11) as f64 / (1u64 << 53) as f64
        }
    }

    #[test]
    fn the_quick_test_never_leaves_out_what_the_exact_one_takes() {
        let mut g = Lcg(1920);
        let mut taken = 0;
        for trial in 0..200 {
            let mut c = if trial % 2 == 0 { persp() } else { top() };
            c.px = 40.0 + 120.0 * g.next();
            c.py = 40.0 + 120.0 * g.next();
            c.width = 150.0 + 100.0 * g.next();
            // Points about the cursor's line of sight, some right on the
            // circle's edge, some about the eye's plane (z = 10, w = 0).
            let mut pts = Vec::new();
            for _ in 0..2000 {
                let z = if g.next() < 0.1 { 10.0 - 1e-5 * g.next() } else { 9.0 * g.next() };
                let x = 2.0 + 6.0 * g.next();
                let y = 2.0 + 6.0 * g.next();
                pts.extend([x as f32, y as f32, z as f32]);
            }
            // Large offsets as well: a survey's frame far from its origin.
            if trial % 5 == 0 {
                c.m[3] -= c.m[0] * 3000.0;
                for p in pts.chunks_exact_mut(3) {
                    p[0] += 3000.0;
                }
            }
            let mut got = Vec::new();
            scan(&pts, 0, 0, &c, &[], &mut got);
            assert_eq!(got, scan_exact(&pts, &c, &[]), "trial {trial}");
            taken += got.len();
            let cut = [[0.3, -0.2, -1.0, 4.0]];
            let mut got = Vec::new();
            scan(&pts, 0, 0, &c, &cut, &mut got);
            assert_eq!(got, scan_exact(&pts, &c, &cut), "trial {trial} cut");
        }
        assert!(taken > 1000, "{taken}");
        // Not finite: left out by both.
        let bad = [f32::NAN, 5.0, 0.0, f32::INFINITY, 5.0, 0.0, 5.0, 5.0, 0.0];
        let mut got = Vec::new();
        scan(&bad, 0, 0, &top(), &[], &mut got);
        assert_eq!(got, scan_exact(&bad, &top(), &[]));
        assert_eq!(got.len(), 1);
    }

    #[test]
    fn many_runs_give_what_one_pass_gives() {
        // Past ONE_THREAD points the scan is split: the answer must not change.
        let n = 5 * RUN + 17;
        assert!(n > ONE_THREAD);
        let mut pts = Vec::with_capacity(3 * n);
        let mut s: u64 = 7;
        for _ in 0..n {
            for scale in [10.0f32, 10.0, 3.0] {
                s = s.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                pts.push(((s >> 40) as f32 / (1u64 << 24) as f32) * scale);
            }
        }
        let c = persp();
        let split: Vec<&[f32]> = pts.chunks(3 * 1000).collect();
        let got = nearest(&[&pts], &c, &[]).unwrap();
        let one = scan_exact(&pts, &c, &[]);
        let lim = one.iter().map(|h| h.w).fold(f64::INFINITY, f64::min) * 1.03 + 0.02;
        let want = one.iter().filter(|h| h.w <= lim)
            .fold(None::<Hit>, |b, &h| if b.is_none_or(|b| h.d2 < b.d2) { Some(h) } else { b })
            .unwrap();
        assert_eq!(got, (0, want.i));
        let (k, i) = nearest(&split, &c, &[]).unwrap();
        assert_eq!(k * 1000 + i, want.i);
    }
}
