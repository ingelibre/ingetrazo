// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! The union outline of `core/cap_rebuild.py`: `_union_outline`, `_region_test_point`, donors.
//!
//! A "plan" kernel: it does the arithmetic on flat arrays and returns a plan
//! (indices and coordinates); Python keeps the order of the steps and applies
//! the plan to the objects that already exist. It may abstain by returning
//! None — the Python twin then runs untouched. Shared helpers and Python's
//! own arithmetic (hypot, sum, round, atan2) live in `crate::plane2d`; the
//! Python side asks for a kernel with `core.topo_native.kernel("outline", name)`.
//!
//! Every function here mirrors its Python twin statement by statement: the
//! same float operations in the same order (no fused multiply-add, no
//! reordering), and the same iteration order wherever the twin's result
//! depends on one. Where the twin's order comes from a `set` (the neighbours
//! around a junction, sorted by angle with a stable sort), a tie abstains.

use std::collections::HashMap;

use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

use crate::plane2d::{
    all_finite, area_floor, interior_point, point_in_polygon, py_atan2, py_hypot, py_round,
    scan_interior_point, signed_area, P2, TOL,
};

/// `_on_seg2(p, a, b)` with its default tolerance, `_TOL / 2`.
#[inline]
fn on_seg2(p: P2, a: P2, b: P2) -> bool {
    let tol = TOL / 2.0;
    let (abx, aby) = (b.0 - a.0, b.1 - a.1);
    let (apx, apy) = (p.0 - a.0, p.1 - a.1);
    let s = abx.abs() + aby.abs();
    // max(1.0, s): the second only when strictly larger.
    let scale = if s > 1.0 { s } else { 1.0 };
    if (abx * apy - aby * apx).abs() > tol * scale {
        return false;
    }
    let dot = apx * abx + apy * aby;
    -tol <= dot && dot <= abx * abx + aby * aby + tol
}

/// Whether Python's `_point_in_polygon` could divide by zero on an edge of
/// `lp` (`yj - yi + 1e-30 == 0`): the twin would raise, so the kernel
/// abstains and lets it.
fn zero_div_risk(lp: &[P2]) -> bool {
    let n = lp.len();
    (0..n).any(|i| {
        let (yi, yj) = (lp[i].1, lp[(i + 1) % n].1);
        yi != yj && (yj - yi + 1e-30 == 0.0 || yi - yj + 1e-30 == 0.0)
    })
}

/// A dict of directed edges with its insertion order.
struct EdgeMap {
    index: HashMap<(u32, u32), u32>,
    items: Vec<((u32, u32), i64)>,
}

impl EdgeMap {
    fn new() -> Self {
        EdgeMap { index: HashMap::new(), items: Vec::new() }
    }
    fn add(&mut self, k: (u32, u32), c: i64) {
        match self.index.get(&k) {
            Some(&i) => self.items[i as usize].1 += c,
            None => {
                self.index.insert(k, self.items.len() as u32);
                self.items.push((k, c));
            }
        }
    }
    #[inline]
    fn get(&self, k: (u32, u32)) -> i64 {
        self.index.get(&k).map_or(0, |&i| self.items[i as usize].1)
    }
    #[inline]
    fn slot(&mut self, k: (u32, u32)) -> Option<&mut i64> {
        match self.index.get(&k) {
            Some(&i) => Some(&mut self.items[i as usize].1),
            None => None,
        }
    }
}

/// One face of the union: its outer loop and its holes, as indices into the
/// input points.
pub type FacePlan = (Vec<u32>, Vec<Vec<u32>>);

/// `_union_outline(regions, keep_segs)`. `pts` are every loop's points one
/// after another (outer and holes alike: the union reads loops, not
/// regions), `sizes` each loop's length, `keep` the crease segments. The
/// plan names input points by index, so Python hands back the very tuples
/// it was given. None: abstain.
pub fn union_outline(pts: &[P2], sizes: &[usize], keep: &[(P2, P2)]) -> Option<Vec<FacePlan>> {
    if !all_finite(pts) || !keep.iter().all(|s| all_finite(&[s.0, s.1])) {
        return None;
    }
    if sizes.iter().sum::<usize>() != pts.len() {
        return None;
    }
    // _key2 of every point; a node per distinct key.
    let mut node_of: HashMap<(i64, i64), u32> = HashMap::new();
    let mut keys: Vec<(i64, i64)> = Vec::new();
    let mut pnode: Vec<u32> = Vec::with_capacity(pts.len());
    for p in pts {
        let k = (py_round(p.0 / TOL)?, py_round(p.1 / TOL)?);
        let next = keys.len() as u32;
        let id = *node_of.entry(k).or_insert(next);
        if id == next {
            keys.push(k);
        }
        pnode.push(id);
    }
    // coords[k]: the last point written under each key, in the twin's order
    // of writes (a, then b, edge by edge).
    let mut coord: Vec<u32> = vec![0; keys.len()];
    let mut dir_count = EdgeMap::new();
    let mut base = 0usize;
    for &n in sizes {
        for i in 0..n {
            let (ia, ib) = (base + i, base + (i + 1) % n);
            let (ka, kb) = (pnode[ia], pnode[ib]);
            if ka == kb {
                // A zero-length edge: a self-link the twin threads through
                // its dicts in ways not worth mirroring.
                return None;
            }
            coord[ka as usize] = ia as u32;
            coord[kb as usize] = ib as u32;
            dir_count.add((ka, kb), 1);
        }
        base += n;
    }
    let xy = |k: u32| pts[coord[k as usize] as usize];

    let is_crease = |ka: u32, kb: u32| -> bool {
        if keep.is_empty() {
            return false;
        }
        let (pa, pb) = (xy(ka), xy(kb));
        let mid = ((pa.0 + pb.0) / 2.0, (pa.1 + pb.1) / 2.0);
        keep.iter().any(|&(a, b)| on_seg2(mid, a, b) && on_seg2(pa, a, b) && on_seg2(pb, a, b))
    };

    // Net direction per undirected edge; creases keep both directed copies.
    let mut survivors = EdgeMap::new();
    for &((ka, kb), c) in &dir_count.items {
        if is_crease(ka, kb) {
            survivors.add((ka, kb), c);
            continue;
        }
        let net = c - dir_count.get((kb, ka));
        if net > 0 {
            survivors.add((ka, kb), net);
        }
    }

    // Dead-end creases (spurs) leave the outline. `links` keeps the dict's
    // insertion order for the first stack; each set here holds one element
    // whenever the twin reads "the" element of it.
    let nk = keys.len();
    let mut links: Vec<Vec<u32>> = vec![Vec::new(); nk];
    let mut link_order: Vec<u32> = Vec::new();
    let mut linked = vec![false; nk];
    for &((ka, kb), c) in &survivors.items {
        if c > 0 {
            for (a, b) in [(ka, kb), (kb, ka)] {
                if !linked[a as usize] {
                    linked[a as usize] = true;
                    link_order.push(a);
                }
                if !links[a as usize].contains(&b) {
                    links[a as usize].push(b);
                }
            }
        }
    }
    let mut stack: Vec<u32> =
        link_order.iter().copied().filter(|&k| links[k as usize].len() == 1).collect();
    while let Some(k) = stack.pop() {
        if links[k as usize].len() != 1 {
            continue;
        }
        let other = links[k as usize][0];
        if !is_crease(k, other) {
            continue;
        }
        // The twin also creates the missing entry at 0; an entry at 0 is
        // never read as an edge, so only the existing ones matter.
        if let Some(c) = survivors.slot((k, other)) {
            *c = 0;
        }
        if let Some(c) = survivors.slot((other, k)) {
            *c = 0;
        }
        links[k as usize].clear();
        links[other as usize].retain(|&x| x != k);
        if links[other as usize].len() == 1 {
            stack.push(other);
        }
    }

    // The ring of neighbours around each junction, by angle. The twin sorts
    // a set with a stable sort: two equal angles would come out in the set's
    // order, so a tie abstains.
    let mut order: Vec<Vec<u32>> = vec![Vec::new(); nk];
    for &((ka, kb), c) in &survivors.items {
        if c > 0 {
            if !order[ka as usize].contains(&kb) {
                order[ka as usize].push(kb);
            }
            if !order[kb as usize].contains(&ka) {
                order[kb as usize].push(ka);
            }
        }
    }
    let mut keyed: Vec<(f64, u32)> = Vec::new();
    for k in 0..nk {
        if order[k].is_empty() {
            continue;
        }
        let (kx, ky) = xy(k as u32);
        keyed.clear();
        for &m in &order[k] {
            let (mx, my) = xy(m);
            keyed.push((py_atan2(my - ky, mx - kx), m));
        }
        if keyed.iter().any(|a| a.0.is_nan()) {
            return None;
        }
        keyed.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        if keyed.windows(2).any(|w| w[0].0 == w[1].0) {
            return None;
        }
        order[k].clear();
        order[k].extend(keyed.iter().map(|a| a.1));
    }

    // Trace the surviving directed edges into loops, clockwise-next at each
    // junction, starting from the edges in sorted order of their keys.
    let mut starts: Vec<(u32, u32)> = survivors.items.iter().map(|it| it.0).collect();
    starts.sort_by_key(|&(a, b)| (keys[a as usize], keys[b as usize]));
    let mut loops: Vec<Vec<u32>> = Vec::new();
    for &start in &starts {
        while survivors.get(start) > 0 {
            *survivors.slot(start)? -= 1;
            let mut lp: Vec<u32> = Vec::new();
            let (mut cu, mut cv) = start;
            let mut ok = true;
            loop {
                lp.push(cu);
                let ring = &order[cv as usize];
                let m = ring.len();
                // The twin's ring.index(cu) raises when it is missing; it
                // never is (links are symmetric) — abstain if it were.
                let idx = ring.iter().position(|&x| x == cu)?;
                let mut w: Option<u32> = None;
                for s in 1..=m {
                    let cand = ring[(idx + m - s) % m];
                    if survivors.get((cv, cand)) > 0 || (cv, cand) == start {
                        w = Some(cand);
                        break;
                    }
                }
                let w = match w {
                    Some(w) if lp.len() <= 100000 => w,
                    _ => {
                        ok = false;
                        break;
                    }
                };
                cu = cv;
                cv = w;
                if (cu, cv) == start {
                    break;
                }
                *survivors.slot((cu, cv))? -= 1;
            }
            if ok && lp.len() >= 3 {
                loops.push(lp);
            }
        }
    }

    // Classify: CCW loops are outers, CW loops holes; each hole goes to the
    // smallest outer that holds it.
    struct Traced {
        nodes: Vec<u32>,
        xy: Vec<P2>,
        area: f64,
        floor: f64,
    }
    let mut outers: Vec<Traced> = Vec::new();
    let mut holes: Vec<Traced> = Vec::new();
    for nodes in loops {
        let pxy: Vec<P2> = nodes.iter().map(|&k| xy(k)).collect();
        let area = signed_area(&pxy);
        let floor = area_floor(&pxy);
        if !area.is_finite() || !floor.is_finite() || zero_div_risk(&pxy) {
            return None;
        }
        let t = Traced { nodes, xy: pxy, area, floor };
        if area > floor {
            outers.push(t);
        } else if area < -floor {
            holes.push(t);
        }
    }
    outers.sort_by(|a, b| a.area.partial_cmp(&b.area).unwrap()); // stable, as list.sort
    let outer_sets: Vec<Vec<u32>> = outers
        .iter()
        .map(|o| {
            let mut s = o.nodes.clone();
            s.sort_unstable();
            s.dedup();
            s
        })
        .collect();
    let mut hole_lists: Vec<Vec<Vec<u32>>> = vec![Vec::new(); outers.len()];
    for h in &holes {
        let hp = interior_point(&h.xy)?;
        if !hp.0.is_finite() || !hp.1.is_finite() {
            return None;
        }
        let mut hset = h.nodes.clone();
        hset.sort_unstable();
        hset.dedup();
        let h_area = -h.area;
        for (i, o) in outers.iter().enumerate() {
            if o.nodes.len() == h.nodes.len() && outer_sets[i] == hset {
                continue;
            }
            if o.area <= h_area + h.floor {
                continue;
            }
            if point_in_polygon(hp, &o.xy) {
                hole_lists[i].push(h.nodes.iter().map(|&k| coord[k as usize]).collect());
                break;
            }
        }
    }
    Some(
        outers
            .iter()
            .zip(hole_lists)
            .map(|(o, hl)| (o.nodes.iter().map(|&k| coord[k as usize]).collect(), hl))
            .collect(),
    )
}

/// `_region_test_point(outer, holes)`: `loops[0]` is the outer loop. None
/// where the twin raises (an outer of fewer than two points) or could.
pub fn region_test_point(loops: &[&[P2]]) -> Option<P2> {
    let outer = *loops.first()?;
    let holes = &loops[1..];
    if loops.iter().any(|lp| zero_div_risk(lp)) {
        return None;
    }
    let p = interior_point(outer)?;
    let clear = |q: P2| point_in_polygon(q, outer) && !holes.iter().any(|h| point_in_polygon(q, h));
    if clear(p) {
        return Some(p);
    }
    let n = outer.len();
    for i in 0..n {
        let (ax, ay) = outer[i];
        let (bx, by) = outer[(i + 1) % n];
        let (mx, my) = ((ax + bx) / 2.0, (ay + by) / 2.0);
        let (dx, dy) = (bx - ax, by - ay);
        let ln = py_hypot(dx, dy);
        if ln < TOL {
            continue;
        }
        let q = (mx - dy / ln * 1e-3, my + dx / ln * 1e-3);
        if clear(q) {
            return Some(q);
        }
    }
    Some(scan_interior_point(loops).unwrap_or(p))
}

/// The first polygon (an outer loop and its holes) holding `p`, as
/// `apply_rebuild` looks for the face that hands its attrs on; -1 for none.
pub fn donor_of(p: P2, donors: &[Vec<&[P2]>]) -> i64 {
    for (i, d) in donors.iter().enumerate() {
        if point_in_polygon(p, d[0]) && !d[1..].iter().any(|h| point_in_polygon(p, h)) {
            return i as i64;
        }
    }
    -1
}

// ---- The Python side: thin wrappers over arrays ------------------------------

fn points(a: &PyReadonlyArray2<'_, f64>) -> Option<Vec<P2>> {
    let a = a.as_array();
    if a.shape()[1] != 2 {
        return None;
    }
    Some((0..a.shape()[0]).map(|i| (a[[i, 0]], a[[i, 1]])).collect())
}

fn segments(a: &PyReadonlyArray2<'_, f64>) -> Option<Vec<(P2, P2)>> {
    let a = a.as_array();
    if a.shape()[1] != 4 {
        return None;
    }
    Some((0..a.shape()[0]).map(|i| ((a[[i, 0]], a[[i, 1]]), (a[[i, 2]], a[[i, 3]]))).collect())
}

fn sizes_of(a: &PyReadonlyArray1<'_, i64>) -> Option<Vec<usize>> {
    a.as_array().iter().map(|&n| usize::try_from(n).ok()).collect()
}

/// Cut `pts` into loops of `sizes` and the loops into groups of `counts`
/// (each at least one loop: an outer, then its holes).
fn grouped<'a>(pts: &'a [P2], sizes: &[usize], counts: &[usize]) -> Option<Vec<Vec<&'a [P2]>>> {
    if sizes.iter().sum::<usize>() != pts.len() || counts.iter().sum::<usize>() != sizes.len() {
        return None;
    }
    let mut out = Vec::with_capacity(counts.len());
    let (mut at, mut li) = (0usize, 0usize);
    for &c in counts {
        if c == 0 {
            return None;
        }
        let mut g = Vec::with_capacity(c);
        for _ in 0..c {
            g.push(&pts[at..at + sizes[li]]);
            at += sizes[li];
            li += 1;
        }
        out.push(g);
    }
    Some(out)
}

/// ``_union_outline``: ``points`` (N,2) are the loops' points one after
/// another, ``sizes`` (L,) each loop's length, ``keep`` (K,4) the crease
/// segments as ``ax, ay, bx, by``. Returns ``[(outer, [holes])]`` with every
/// loop a list of row numbers of ``points``, or None (abstain).
#[pyfunction]
fn outline_union(
    points_xy: PyReadonlyArray2<'_, f64>,
    sizes: PyReadonlyArray1<'_, i64>,
    keep: PyReadonlyArray2<'_, f64>,
) -> Option<Vec<FacePlan>> {
    let pts = points(&points_xy)?;
    let sizes = sizes_of(&sizes)?;
    let keep = segments(&keep)?;
    union_outline(&pts, &sizes, &keep)
}

/// ``_region_test_point`` of many regions at once: ``points`` (N,2) and
/// ``sizes`` (L,) as in ``outline_union``, ``counts`` (R,) the loops of each
/// region (its outer first). Returns the R points, or None (abstain: all of
/// them go to the twin).
#[pyfunction]
fn outline_region_points(
    points_xy: PyReadonlyArray2<'_, f64>,
    sizes: PyReadonlyArray1<'_, i64>,
    counts: PyReadonlyArray1<'_, i64>,
) -> Option<Vec<P2>> {
    let pts = points(&points_xy)?;
    if !all_finite(&pts) {
        return None;
    }
    let regions = grouped(&pts, &sizes_of(&sizes)?, &sizes_of(&counts)?)?;
    let mut out = Vec::with_capacity(regions.len());
    for r in &regions {
        let p = region_test_point(r)?;
        if !p.0.is_finite() || !p.1.is_finite() {
            return None;
        }
        out.push(p);
    }
    Some(out)
}

/// The test point of each region (as ``outline_region_points``) and the
/// first donor polygon holding it (``d_points``, ``d_sizes``, ``d_counts``,
/// laid out the same way), -1 for none. Returns ``(points, donors)`` or
/// None (abstain).
#[pyfunction]
fn outline_donors(
    points_xy: PyReadonlyArray2<'_, f64>,
    sizes: PyReadonlyArray1<'_, i64>,
    counts: PyReadonlyArray1<'_, i64>,
    d_points: PyReadonlyArray2<'_, f64>,
    d_sizes: PyReadonlyArray1<'_, i64>,
    d_counts: PyReadonlyArray1<'_, i64>,
) -> Option<(Vec<P2>, Vec<i64>)> {
    let pts = points(&points_xy)?;
    let dpts = points(&d_points)?;
    if !all_finite(&pts) || !all_finite(&dpts) {
        return None;
    }
    let regions = grouped(&pts, &sizes_of(&sizes)?, &sizes_of(&counts)?)?;
    let donors = grouped(&dpts, &sizes_of(&d_sizes)?, &sizes_of(&d_counts)?)?;
    if donors.iter().any(|d| d.iter().any(|lp| zero_div_risk(lp))) {
        return None;
    }
    let mut ips = Vec::with_capacity(regions.len());
    let mut who = Vec::with_capacity(regions.len());
    for r in &regions {
        let p = region_test_point(r)?;
        if !p.0.is_finite() || !p.1.is_finite() {
            return None;
        }
        ips.push(p);
        who.push(donor_of(p, &donors));
    }
    Some((ips, who))
}

/// ``_on_seg2(a, s) and _on_seg2(b, s)`` for any segment ``s`` of ``segs``
/// (K,4), for each row ``ax, ay, bx, by`` of ``pairs`` (M,4): whether the
/// pair lies along one of the segments. None (abstain) on a non-finite
/// value.
#[pyfunction]
fn outline_pairs_on_segs(
    pairs: PyReadonlyArray2<'_, f64>,
    segs: PyReadonlyArray2<'_, f64>,
) -> Option<Vec<bool>> {
    let pairs = segments(&pairs)?;
    let segs = segments(&segs)?;
    if !pairs.iter().chain(segs.iter()).all(|s| all_finite(&[s.0, s.1])) {
        return None;
    }
    Some(
        pairs
            .iter()
            .map(|&(p, q)| segs.iter().any(|&(a, b)| on_seg2(p, a, b) && on_seg2(q, a, b)))
            .collect(),
    )
}

/// ``_on_seg2(p, a, b)`` for each row ``px, py, ax, ay, bx, by`` (the tests
/// compare it with Python).
#[pyfunction]
fn outline_on_seg2(rows: PyReadonlyArray2<'_, f64>) -> PyResult<Vec<bool>> {
    let a = rows.as_array();
    if a.shape()[1] != 6 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected an (N,6) array"));
    }
    Ok((0..a.shape()[0])
        .map(|i| on_seg2((a[[i, 0]], a[[i, 1]]), (a[[i, 2]], a[[i, 3]]), (a[[i, 4]], a[[i, 5]])))
        .collect())
}

/// Add this family's functions here (names start with `outline_`).
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(outline_union, m)?)?;
    m.add_function(wrap_pyfunction!(outline_region_points, m)?)?;
    m.add_function(wrap_pyfunction!(outline_donors, m)?)?;
    m.add_function(wrap_pyfunction!(outline_pairs_on_segs, m)?)?;
    m.add_function(wrap_pyfunction!(outline_on_seg2, m)?)?;
    Ok(())
}
