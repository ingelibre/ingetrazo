// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! The planar arrangement of `core/arrangement.py`: split, graph, face tracing.
//!
//! A "plan" kernel: it does the arithmetic on flat arrays and returns a plan
//! (indices and coordinates); Python keeps the order of the steps and applies
//! the plan to the objects that already exist. It may abstain by returning
//! None — the Python twin then runs untouched. Shared helpers and Python's
//! own arithmetic (hypot, sum, round, atan2) live in `crate::plane2d`; the
//! Python side asks for a kernel with `core.topo_native.kernel("arrange", name)`.
//!
//! Two kernels, the two halves of `_arrange`:
//!
//! * `arrange_split` is `_build_graph`: the box neighbours, the meeting
//!   points, the sort along each segment and the welding to grid keys. It
//!   returns the vertices in the order `vert()` first met them and the edges
//!   in the order of the first `adj[ka].add(kb)`; Python fills its dicts and
//!   sets from that, so they iterate as they always did.
//! * `arrange_trace` is `_trace_faces` + `_classify`: Python hands over the
//!   pruned graph's half-edges in the order its sets iterate, Rust sorts each
//!   vertex's ring by angle (stable), traces the loops and nests the holes.
//!
//! Every operation is the IEEE one Python does, in Python's order; the one
//! exception is `x ** 2`, which Python asks of libm's `pow` and which is not
//! always `x * x` to the last bit: where that bit could flip the "on the
//! segment" answer the kernel abstains.

use std::collections::{HashMap, HashSet};

use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

use crate::plane2d::{self, py_max2, py_min2, P2, EPS, ON_SEG, TOL};

/// The kernel will not answer: the Python twin must.
pub struct Abstain;

/// Coordinates beyond this are left to Python (their squares must stay
/// finite, as must every sum of a few products).
const BIG: f64 = 1e100;

/// `x ** 2` is libm's `pow(x, 2.0)` in Python: within one unit in the last
/// place of `x * x`, not always equal. A distance this close (relative) to
/// the limit is a doubt.
const POW_DOUBT: f64 = 1e-9;

/// The guard of `_trace_faces`: a loop longer than this is cut.
const LOOP_GUARD: usize = 100_000;

// ---- _on_seg, _intersections -------------------------------------------------

/// `_on_seg(p, a, b)`: the clamped parameter of `p` on `a`–`b`, or None.
#[inline]
fn on_seg(p: P2, a: P2, b: P2) -> Result<Option<f64>, Abstain> {
    let (abx, aby) = (b.0 - a.0, b.1 - a.1);
    let l2 = abx * abx + aby * aby;
    if l2 < 1e-12 {
        return Ok(None);
    }
    let t = ((p.0 - a.0) * abx + (p.1 - a.1) * aby) / l2;
    let (px, py) = (a.0 + t * abx, a.1 + t * aby);
    let (dx, dy) = (p.0 - px, p.1 - py);
    let d2 = dx * dx + dy * dy;
    let lim = ON_SEG * ON_SEG;
    let outside = t < -EPS || t > 1.0 + EPS;
    if (d2 - lim).abs() <= lim * POW_DOUBT {
        // Either side of the limit; only matters when `t` would let it in.
        return if outside { Ok(None) } else { Err(Abstain) };
    }
    if d2 > lim || outside {
        return Ok(None);
    }
    Ok(Some(py_min2(1.0, py_max2(0.0, t))))
}

/// `_intersections(a, b, c, d)`, appended to `out`.
#[inline]
fn intersections(a: P2, b: P2, c: P2, d: P2, out: &mut Vec<P2>) -> Result<(), Abstain> {
    let (rx, ry) = (b.0 - a.0, b.1 - a.1);
    let (sx, sy) = (d.0 - c.0, d.1 - c.1);
    let rxs = rx * sy - ry * sx;
    let (qpx, qpy) = (c.0 - a.0, c.1 - a.1);
    if rxs.abs() > 1e-9 {
        let t = (qpx * sy - qpy * sx) / rxs;
        let u = (qpx * ry - qpy * rx) / rxs;
        if -EPS <= t && t <= 1.0 + EPS && -EPS <= u && u <= 1.0 + EPS {
            out.push((a.0 + t * rx, a.1 + t * ry));
        }
    } else if (qpx * ry - qpy * rx).abs() < 1e-9 {
        for p in [c, d] {
            if on_seg(p, a, b)?.is_some() {
                out.push(p);
            }
        }
        for p in [a, b] {
            if on_seg(p, c, d)?.is_some() {
                out.push(p);
            }
        }
    }
    Ok(())
}

// ---- _box_neighbours ---------------------------------------------------------

/// `_box_neighbours(segments_2d)`: for each segment, the ascending indices
/// of the others whose padded boxes reach it. The same boxes, the same
/// reach, the same comparisons: the same candidates.
fn box_neighbours(segs: &[(P2, P2)]) -> Vec<Vec<u32>> {
    let n = segs.len();
    let mut boxes: Vec<[f64; 4]> = Vec::with_capacity(n);
    let mut longest = 0.0f64;
    for &(a, b) in segs {
        let (x0, x1) = if a.0 <= b.0 { (a.0, b.0) } else { (b.0, a.0) };
        let (y0, y1) = if a.1 <= b.1 { (a.1, b.1) } else { (b.1, a.1) };
        longest = py_max2(py_max2(longest, x1 - x0), y1 - y0);
        boxes.push([x0, x1, y0, y1]);
    }
    let reach = 4.0 * (ON_SEG + 2.0 * EPS * longest) + 1e-9;
    let mut order: Vec<u32> = (0..n as u32).collect();
    // Stable, like sorted(): finite keys only (the caller checked).
    order.sort_by(|&i, &j| boxes[i as usize][0].partial_cmp(&boxes[j as usize][0]).unwrap());
    let mut near: Vec<Vec<u32>> = vec![Vec::new(); n];
    for pos in 0..n {
        let i = order[pos] as usize;
        let [_, x1, y0, y1] = boxes[i];
        for &j in &order[pos + 1..] {
            let [bx0, _, by0, by1] = boxes[j as usize];
            if bx0 > x1 + reach {
                break;
            }
            if by0 <= y1 + reach && y0 <= by1 + reach {
                near[i].push(j);
                near[j as usize].push(i as u32);
            }
        }
    }
    for lst in &mut near {
        lst.sort_unstable();
    }
    near
}

// ---- _build_graph --------------------------------------------------------------

/// The plan of `_build_graph`.
pub struct SplitPlan {
    /// The grid key of each vertex, in the order `vert()` first met it.
    pub keys: Vec<(i64, i64)>,
    /// The coordinates the first point of each key had.
    pub coords: Vec<P2>,
    /// Vertex index pairs, in the order of the first `adj[ka].add(kb)` of
    /// each undirected edge (a repeat adds nothing to a set).
    pub edges: Vec<(u32, u32)>,
}

/// `_build_graph(segments_2d)`.
pub fn split(segs: &[(P2, P2)]) -> Result<SplitPlan, Abstain> {
    for &(a, b) in segs {
        for v in [a.0, a.1, b.0, b.1] {
            if !(v.abs() <= BIG) {
                return Err(Abstain);
            }
        }
    }
    let near = box_neighbours(segs);

    let mut plan = SplitPlan { keys: Vec::new(), coords: Vec::new(), edges: Vec::new() };
    let mut index: HashMap<(i64, i64), u32> = HashMap::with_capacity(segs.len() * 2);
    let mut seen: HashSet<(u32, u32)> = HashSet::with_capacity(segs.len() * 2);
    let mut pts: Vec<P2> = Vec::new();
    let mut found: Vec<P2> = Vec::new();
    let mut keyed: Vec<(f64, P2)> = Vec::new();

    // A segment's split points depend on nothing the loop changes, so the
    // two passes of the twin (collect, then weld) run as one per segment:
    // the order of vert() and of the adds is the second pass's.
    for (i, &(a, b)) in segs.iter().enumerate() {
        pts.clear();
        pts.push(a);
        pts.push(b);
        for &j in &near[i] {
            let (c, d) = segs[j as usize];
            found.clear();
            intersections(a, b, c, d, &mut found)?;
            for &p in &found {
                if on_seg(p, a, b)?.is_some() {
                    pts.push(p);
                }
            }
        }
        // pts.sort(key=lambda p: _on_seg(p, a, b) or 0.0): stable.
        keyed.clear();
        for &p in &pts {
            let t = on_seg(p, a, b)?.unwrap_or(0.0);
            if t.is_nan() {
                return Err(Abstain);
            }
            keyed.push((t, p));
        }
        keyed.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap());

        let mut prev: Option<u32> = None;
        for &(_, p) in &keyed {
            let k = match (plane2d::py_round(p.0 / TOL), plane2d::py_round(p.1 / TOL)) {
                (Some(kx), Some(ky)) => (kx, ky),
                _ => return Err(Abstain),
            };
            let next_id = plan.keys.len() as u32;
            let id = *index.entry(k).or_insert_with(|| {
                plan.keys.push(k);
                plan.coords.push(p);
                next_id
            });
            if let Some(pid) = prev {
                if pid != id {
                    let und = if pid < id { (pid, id) } else { (id, pid) };
                    if seen.insert(und) {
                        plan.edges.push((pid, id));
                    }
                }
            }
            prev = Some(id);
        }
    }
    Ok(plan)
}

// ---- _trace_faces + _classify ----------------------------------------------------

/// A face of the arrangement: its outer loop and its holes, plane coords.
pub type FaceXY = (Vec<P2>, Vec<Vec<P2>>);

/// `_trace_faces(coords, adj)`: the loops as vertex indices. `deg[u]` is
/// the number of neighbours of vertex `u` and `he_v` the neighbours of
/// vertex 0, then of vertex 1…, each run in the order Python's set gives.
pub fn trace(coords: &[P2], deg: &[usize], he_v: &[usize]) -> Result<Vec<Vec<usize>>, Abstain> {
    let nv = coords.len();
    if deg.len() != nv || !plane2d::all_finite(coords) {
        return Err(Abstain);
    }
    if coords.iter().any(|p| !(p.0.abs() <= BIG && p.1.abs() <= BIG)) {
        return Err(Abstain);
    }
    let mut start = Vec::with_capacity(nv + 1);
    let mut total = 0usize;
    for &d in deg {
        start.push(total);
        total = total.checked_add(d).ok_or(Abstain)?;
    }
    start.push(total);
    if total != he_v.len() || he_v.iter().any(|&v| v >= nv) {
        return Err(Abstain);
    }

    // order[k] = sorted(nbrs, key=atan2(...)): stable over the given order.
    // `ring[start[u]..start[u+1]]` is that list; `pos[(u, m)]` where m sits.
    let mut ring: Vec<usize> = Vec::with_capacity(total);
    let mut pos: HashMap<(usize, usize), usize> = HashMap::with_capacity(total);
    let mut keyed: Vec<(f64, usize)> = Vec::new();
    for u in 0..nv {
        let (kx, ky) = coords[u];
        keyed.clear();
        for &m in &he_v[start[u]..start[u + 1]] {
            let ang = plane2d::py_atan2(coords[m].1 - ky, coords[m].0 - kx);
            if ang.is_nan() {
                return Err(Abstain);
            }
            keyed.push((ang, m));
        }
        keyed.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        for &(_, m) in &keyed {
            // A set has no repeats and no vertex is its own neighbour.
            if m == u || pos.insert((u, m), ring.len()).is_some() {
                return Err(Abstain);
            }
            ring.push(m);
        }
    }
    // next_he(u, v): in v's ring, the one before u. Needs (v, u): the graph
    // is undirected; if it is not, Python raises — its business.
    let mut twin: Vec<usize> = Vec::with_capacity(total);
    for u in 0..nv {
        for h in start[u]..start[u + 1] {
            twin.push(*pos.get(&(ring[h], u)).ok_or(Abstain)?);
        }
    }

    let mut visited = vec![false; total];
    let mut loops: Vec<Vec<usize>> = Vec::new();
    for u in 0..nv {
        for &v in &he_v[start[u]..start[u + 1]] {
            let mut h = pos[&(u, v)];
            if visited[h] {
                continue;
            }
            let mut lp: Vec<usize> = Vec::new();
            let mut cu = u;
            while !visited[h] {
                visited[h] = true;
                lp.push(cu);
                // (cu, cv) = (cv, ring_of_cv[index(cu) - 1])
                let cv = ring[h];
                let t = twin[h];
                let (s, e) = (start[cv], start[cv + 1]);
                h = if t == s { e - 1 } else { t - 1 };
                cu = cv;
                if lp.len() > LOOP_GUARD {
                    break;
                }
            }
            if lp.len() >= 3 {
                loops.push(lp);
            }
        }
    }
    Ok(loops)
}

/// `_classify(loops, coords)`, the loops already as coordinates.
pub fn classify(loops: Vec<Vec<P2>>) -> Result<Vec<FaceXY>, Abstain> {
    let mut faces: Vec<(Vec<P2>, f64)> = Vec::new();
    let mut holes: Vec<(Vec<P2>, f64)> = Vec::new();
    for xy in loops {
        let area = plane2d::signed_area(&xy);
        let floor = plane2d::area_floor(&xy);
        if !(area.is_finite() && floor.is_finite()) {
            return Err(Abstain);
        }
        if area > floor {
            faces.push((xy, area));
        } else if area < -floor {
            holes.push((xy, -area));
        }
    }
    if faces.is_empty() {
        return Ok(Vec::new());
    }
    // holes.sort(key=area, reverse=True): stable, ties keep their order;
    // then the largest — the unbounded outer — is dropped.
    holes.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap());
    if !holes.is_empty() {
        holes.remove(0);
    }
    faces.sort_by(|a, b| a.1.partial_cmp(&b.1).unwrap());

    let nf = faces.len();
    let mut y_lo = Vec::with_capacity(nf);
    let mut y_hi = Vec::with_capacity(nf);
    let mut x_reach = Vec::with_capacity(nf);
    for (fxy, _) in &faces {
        let mut lo = fxy[0].1;
        let mut hi = fxy[0].1;
        let mut xh = fxy[0].0;
        for p in &fxy[1..] {
            lo = py_min2(lo, p.1);
            hi = py_max2(hi, p.1);
            xh = py_max2(xh, p.0);
        }
        y_lo.push(lo);
        y_hi.push(hi);
        // x_hi + 1e-9 * max(1, |x_hi|)
        x_reach.push(xh + 1e-9 * xh.abs().max(1.0));
    }
    let mut face_holes: Vec<Vec<Vec<P2>>> = vec![Vec::new(); nf];
    for (hxy, harea) in holes {
        let hp = plane2d::interior_point(&hxy).ok_or(Abstain)?;
        if !(hp.0.is_finite() && hp.1.is_finite()) {
            return Err(Abstain);
        }
        // np.searchsorted(areas, harea + floor, side="right")
        let least = harea + plane2d::area_floor(&hxy);
        let first = faces.partition_point(|f| f.1 <= least);
        for fi in first..nf {
            if y_lo[fi] <= hp.1 && y_hi[fi] >= hp.1 && x_reach[fi] >= hp.0
                && plane2d::point_in_polygon(hp, &faces[fi].0)
            {
                face_holes[fi].push(hxy);
                break;
            }
        }
    }
    Ok(faces.into_iter().zip(face_holes).map(|((fxy, _), hls)| (fxy, hls)).collect())
}

/// `_classify(_trace_faces(coords, adj), coords)`.
pub fn trace_classify(coords: &[P2], deg: &[usize], he_v: &[usize]) -> Result<Vec<FaceXY>, Abstain> {
    let loops = trace(coords, deg, he_v)?;
    classify(loops.into_iter().map(|lp| lp.into_iter().map(|k| coords[k]).collect()).collect())
}

// ---- For Python ----------------------------------------------------------------

/// ``_build_graph`` of ``segs`` (S,4) float64, rows ``ax, ay, bx, by``:
/// ``(keys, coords, edges)`` — the vertex keys in the order ``vert()`` met
/// them, their coordinates, and the index pairs to add to the adjacency
/// sets, in order. None: abstained, run the Python twin.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn arrange_split(
    segs: PyReadonlyArray2<'_, f64>,
) -> PyResult<Option<(Vec<(i64, i64)>, Vec<P2>, Vec<(u32, u32)>)>> {
    let a = segs.as_array();
    if a.shape()[1] != 4 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected an (S,4) array"));
    }
    let segs: Vec<(P2, P2)> =
        a.rows().into_iter().map(|r| ((r[0], r[1]), (r[2], r[3]))).collect();
    Ok(split(&segs).ok().map(|p| (p.keys, p.coords, p.edges)))
}

/// ``_classify(_trace_faces(coords, adj), coords)``: ``coords`` (V,2) of the
/// pruned graph's vertices in ``adj``'s order, ``deg`` (V,) their neighbour
/// counts and ``he_v`` the neighbours' indices, vertex after vertex, each in
/// its set's order. Returns ``[(outer, [holes])]`` in plane coordinates, or
/// None: abstained.
#[pyfunction]
fn arrange_trace(
    coords: PyReadonlyArray2<'_, f64>,
    deg: PyReadonlyArray1<'_, i64>,
    he_v: PyReadonlyArray1<'_, i64>,
) -> PyResult<Option<Vec<FaceXY>>> {
    let pts = plane2d::points_of(&coords)?;
    let to_usize = |a: &PyReadonlyArray1<'_, i64>| -> Option<Vec<usize>> {
        a.as_array().iter().map(|&v| usize::try_from(v).ok()).collect()
    };
    let (Some(deg), Some(he_v)) = (to_usize(&deg), to_usize(&he_v)) else {
        return Ok(None);
    };
    Ok(trace_classify(&pts, &deg, &he_v).ok())
}

/// ``_trace_faces`` alone, as vertex-index loops (for the tests).
#[pyfunction]
fn arrange_loops(
    coords: PyReadonlyArray2<'_, f64>,
    deg: PyReadonlyArray1<'_, i64>,
    he_v: PyReadonlyArray1<'_, i64>,
) -> PyResult<Option<Vec<Vec<usize>>>> {
    let pts = plane2d::points_of(&coords)?;
    let deg: Vec<usize> = deg.as_array().iter().map(|&v| v as usize).collect();
    let he_v: Vec<usize> = he_v.as_array().iter().map(|&v| v as usize).collect();
    Ok(trace(&pts, &deg, &he_v).ok())
}

/// Add this family's functions here (names start with `arrange_`).
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(arrange_split, m)?)?;
    m.add_function(wrap_pyfunction!(arrange_trace, m)?)?;
    m.add_function(wrap_pyfunction!(arrange_loops, m)?)?;
    Ok(())
}
