// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! What `views.viewport.Viewport._bake_preview_faces_py` makes of a tool's
//! preview faces (`core.geometry.Face`, fresh each frame) — the floats the
//! preview VBOs are filled with — from arrays instead of objects, and the
//! sweep a push's overlay shows (`tools.pushpull._sweep_faces`) built here
//! from the base face and the offset.
//!
//! Every QVector3D operation is the float32 one Qt performs, in Qt's order;
//! every Python float operation is an f64 one; `** 0.5` and `math.cos` /
//! `math.sin` are the C library's `pow`, `cos` and `sin`, which Python
//! calls too. `core.views` checks the whole bake against the Python one on a
//! fixed sample once (none: the Python bake).

use crate::facegeom::{length, normalized, triangles, Hypot, V3};

// The C library's, as Python's float `**` and `math.cos`/`math.sin` call
// them (glibc's pow is not sqrt: it may differ from it in the last bit).
extern "C" {
    fn pow(x: f64, y: f64) -> f64;
    fn cos(x: f64) -> f64;
    fn sin(x: f64) -> f64;
}

#[inline]
fn add(a: V3, b: V3) -> V3 {
    V3(a.0 + b.0, a.1 + b.1, a.2 + b.2)
}

/// One preview face's material: a colour run (the viewport shades it) or a
/// texture (`core.texture.face_uv_axes` inputs).
#[derive(Clone, Copy)]
pub enum Mat {
    Color,
    Tex {
        group: u32,
        /// The fitted map `[gu.xyz, cu, gv.xyz, cv]`, or `None`: the planar
        /// projection, turned by `rot` degrees, over the tile `sw`×`sh`.
        uvw: Option<[f64; 8]>,
        rot: f64,
        sw: f64,
        sh: f64,
    },
}

/// One preview face: its rings (outer first) and its material.
pub struct PFace {
    pub pos: Vec<V3>,
    pub rings: Vec<Vec<u32>>,
    pub mat: usize,
}

/// `core.geometry.Face.normal()`: Newell's sum as QVector3D adds it (each
/// term made in doubles from the float32 corners, rounded to float32, added
/// in float32), then Qt's `normalized()`.
fn face_normal(pos: &[V3], outer: &[u32], h: Hypot) -> V3 {
    if outer.len() < 3 {
        return V3(0.0, 0.0, 1.0);
    }
    let m = outer.len();
    let mut n = V3(0.0, 0.0, 0.0);
    for k in 0..m {
        let c = pos[outer[k] as usize];
        let x = pos[outer[(k + 1) % m] as usize];
        let (cx, cy, cz) = (c.0 as f64, c.1 as f64, c.2 as f64);
        let (nx, ny, nz) = (x.0 as f64, x.1 as f64, x.2 as f64);
        let t = V3(((cy - ny) * (cz + nz)) as f32, ((cz - nz) * (cx + nx)) as f32,
                   ((cx - nx) * (cy + ny)) as f32);
        n = add(n, t);
    }
    if (length(n, h) as f64) < 1e-9 {
        return V3(0.0, 0.0, 1.0);
    }
    normalized(n, h)
}

/// `Viewport._shade_factor`; `None` for a NaN or infinite normal (a face so
/// large its Newell terms overflow float32, #1635), which Python shades as
/// a degenerate one (0.84375).
fn shade_factor(n: V3, light: V3, h: Hypot) -> Option<f64> {
    if (length(n, h) as f64) < 1e-9 {
        return Some(0.84375);
    }
    let d = (normalized(n, h).dot(light, h) as f64).abs();
    let x = (0.62 + 0.38 * d) * 32.0;
    if !x.is_finite() {
        return None;
    }
    Some(x.round_ties_even() / 32.0)
}

/// `core.texture.projection_basis` (doubles), as QVector3D axes.
fn projection_basis(n: V3) -> (V3, V3) {
    let (mut nx, mut ny, mut nz) = (n.0 as f64, n.1 as f64, n.2 as f64);
    let ln = unsafe { pow(nx * nx + ny * ny + nz * nz, 0.5) };
    if ln > 1e-30 {
        nx /= ln;
        ny /= ln;
        nz /= ln;
    }
    let (mut xx, mut xy) = (-ny, nx);
    let lx = unsafe { pow(xx * xx + xy * xy, 0.5) };
    if lx < 1e-3 {
        return if nz > 0.0 {
            (V3(1.0, 0.0, 0.0), V3(0.0, 1.0, 0.0))
        } else {
            (V3(-1.0, 0.0, 0.0), V3(0.0, 1.0, 0.0))
        };
    }
    xx /= lx;
    xy /= lx;
    (V3(xx as f32, xy as f32, 0.0),
     V3((-nz * xy) as f32, (nz * xx) as f32, (nx * xy - ny * xx) as f32))
}

/// `core.texture.face_uv_axes`: `(gu, cu, gv, cv)`.
fn uv_axes(uvw: &Option<[f64; 8]>, rot: f64, sw: f64, sh: f64, n: V3) -> (V3, f64, V3, f64) {
    if let Some(m) = uvw {
        return (V3(m[0] as f32, m[1] as f32, m[2] as f32), m[3],
                V3(m[4] as f32, m[5] as f32, m[6] as f32), m[7]);
    }
    let (mut u, mut v) = projection_basis(n);
    if rot != 0.0 {
        let a = rot * (std::f64::consts::PI / 180.0);
        let (c, s) = unsafe { (cos(a) as f32, sin(a) as f32) };
        let (u0, v0) = (u, v);
        u = add(u0.mul(c), v0.mul(s));
        v = v0.mul(c).sub(u0.mul(s));
    }
    (u.div(sw as f32), 0.0, v.div(sh as f32), 0.0)
}

/// What one bake produced: the colour faces' positions with one
/// `(material, first vertex, vertex count, shade)` per colour face, and the
/// textured runs `(group, shade, pos+uv floats)` in first-use order.
pub struct Baked {
    pub color: Vec<f32>,
    pub runs: Vec<(u32, u32, u32, f64)>,
    pub tex: Vec<(u32, f64, Vec<f32>)>,
}

pub fn bake(faces: &[PFace], mats: &[Mat], light: V3, h: Hypot) -> Option<Baked> {
    let mut out = Baked { color: Vec::new(), runs: Vec::new(), tex: Vec::new() };
    // A NaN or infinite corner: Python's arithmetic on it goes through
    // Qt's hypot outside the range the start-up probe vouches for, and its
    // shade raises anyway — Python bakes such a frame.
    if faces.iter().any(|f| f.pos.iter().any(|p| !(p.0.is_finite() && p.1.is_finite() && p.2.is_finite()))) {
        return None;
    }
    for f in faces {
        let outer: &[u32] = &f.rings[0];
        let nrm = face_normal(&f.pos, outer, h);
        let tris = if outer.len() < 3 {
            Vec::new()
        } else {
            let rings: Vec<&[u32]> = f.rings.iter().map(|r| r.as_slice()).collect();
            triangles(&f.pos, &rings, nrm, h)
        };
        let shade = shade_factor(nrm, light, h);
        match mats[f.mat] {
            Mat::Color => {
                // A plain colour needs only the shade, which Python gives a
                // non-finite normal too; a texture's UVs come from that
                // normal, so such a frame is still Python's (below).
                let shade = shade.unwrap_or(0.84375);
                let start = (out.color.len() / 3) as u32;
                for t in &tris {
                    for &i in t {
                        let p = f.pos[i as usize];
                        out.color.extend_from_slice(&[p.0, p.1, p.2]);
                    }
                }
                let count = (out.color.len() / 3) as u32 - start;
                out.runs.push((f.mat as u32, start, count, shade));
            }
            Mat::Tex { group, ref uvw, rot, sw, sh } => {
                let shade = shade?;
                let k = match out.tex.iter().position(|r| r.0 == group && r.1 == shade) {
                    Some(k) => k,
                    None => {
                        out.tex.push((group, shade, Vec::new()));
                        out.tex.len() - 1
                    }
                };
                let (gu, cu, gv, cv) = uv_axes(uvw, rot, sw, sh, nrm);
                let buf = &mut out.tex[k].2;
                for t in &tris {
                    for &i in t {
                        let p = f.pos[i as usize];
                        buf.extend_from_slice(&[
                            p.0, p.1, p.2,
                            (gu.dot(p, h) as f64 + cu) as f32,
                            (gv.dot(p, h) as f64 + cv) as f32,
                        ]);
                    }
                }
            }
        }
    }
    Some(out)
}

/// `tools.pushpull._sweep_faces` of one face (rings, outer first) by
/// `off`: the moved cap with its holes (material `cap`), then one quad
/// `low[i], low[j], high[j], high[i]` per edge of every ring (`wall`).
pub fn sweep(pos: &[V3], rings: &[Vec<u32>], off: V3, cap: usize, wall: usize, out: &mut Vec<PFace>) {
    let mut cpos = Vec::new();
    let mut crings = Vec::with_capacity(rings.len());
    for r in rings {
        let mut ring = Vec::with_capacity(r.len());
        for &i in r {
            ring.push(cpos.len() as u32);
            cpos.push(add(pos[i as usize], off));
        }
        crings.push(ring);
    }
    out.push(PFace { pos: cpos, rings: crings, mat: cap });
    for r in rings {
        let m = r.len();
        for i in 0..m {
            let j = (i + 1) % m;
            let (li, lj) = (pos[r[i] as usize], pos[r[j] as usize]);
            out.push(PFace {
                pos: vec![li, lj, add(lj, off), add(li, off)],
                rings: vec![vec![0, 1, 2, 3]],
                mat: wall,
            });
        }
    }
}

/// What `bake_textured` made of each textured mesh face (Bloque 6c).
pub struct TexBaked {
    /// pos+uv floats, face after face; face `k` owns `ends[k]..ends[k+1]`.
    pub floats: Vec<f32>,
    pub ends: Vec<u64>,
    /// `Viewport._shade_factor(_normal_of(face))`, or NaN where Python must
    /// bake the face itself (a NaN or infinite corner, or no texture row).
    pub shades: Vec<f64>,
    /// `_tris_of(face)` as corner indices into the face's own corners
    /// (rings in order, outer first); face `k` owns `tri_ends[k]..`.
    pub tris: Vec<u32>,
    pub tri_ends: Vec<u64>,
}

/// `views.viewport.chunks.ChunkCacheMixin._append_textured_face` for MESH
/// faces (a `core.mesh.Face`, its corners `f.pos`): the triangles
/// `_tris_of` gives (`core.triangulate` with the face's `_normal_of`, Qt's
/// `normalized()` of the Newell vector), the shade of that unit normal and
/// the UVs `core.texture.face_uv_axes` maps from `face.normal()` (the
/// Newell vector divided by its length) — the floats the Python walk
/// stores, face by face.
pub fn bake_textured(faces: &[PFace], mats: &[Mat], light: V3, h: Hypot) -> TexBaked {
    let mut out = TexBaked { floats: Vec::new(), ends: vec![0], shades: Vec::new(),
                             tris: Vec::new(), tri_ends: vec![0] };
    for f in faces {
        let finite = f.pos.iter().all(|p| p.0.is_finite() && p.1.is_finite() && p.2.is_finite());
        let tex = match mats.get(f.mat) {
            Some(Mat::Tex { uvw, rot, sw, sh, .. }) if finite => Some((*uvw, *rot, *sw, *sh)),
            _ => None,
        };
        let mut shade = f64::NAN;
        if let Some((uvw, rot, sw, sh)) = tex {
            let rings: Vec<&[u32]> = f.rings.iter().map(|r| r.as_slice()).collect();
            let g = crate::facegeom::face_geometry(&f.pos, &rings, h, false);
            if let Some(s) = shade_factor(g.unit, light, h) {
                shade = s;
                let tris = g.tris_unit.as_ref().unwrap_or(&g.tris);
                let (gu, cu, gv, cv) = uv_axes(&uvw, rot, sw, sh, g.normal);
                for t in tris {
                    for &i in t {
                        let p = f.pos[i as usize];
                        out.floats.extend_from_slice(&[
                            p.0, p.1, p.2,
                            (gu.dot(p, h) as f64 + cu) as f32,
                            (gv.dot(p, h) as f64 + cv) as f32,
                        ]);
                        out.tris.push(i);
                    }
                }
            }
        }
        out.shades.push(shade);
        out.ends.push(out.floats.len() as u64);
        out.tri_ends.push(out.tris.len() as u64);
    }
    out
}

/// `tools.pushpull.PushPullTool.rubber_band_lines` of one swept face
/// (`rings` over `pos`, outer first) moved by `off`, appended to `out` as
/// `a.xyz, b.xyz` per segment: each ring's moved edge and, at each corner,
/// the riser — left out where the two walls it divides meet as a curve
/// facet (`curve_cos < cos < 0.99995`). `false`: a NaN or infinite
/// number, which Python draws instead.
pub fn sweep_lines(pos: &[V3], rings: &[Vec<u32>], off: V3, curve_cos: f64, h: Hypot,
                   out: &mut Vec<f32>) -> bool {
    let fin = |p: &V3| p.0.is_finite() && p.1.is_finite() && p.2.is_finite();
    if !fin(&off) || !pos.iter().all(fin) {
        return false;
    }
    for r in rings {
        let n = r.len();
        if n < 2 {
            continue;
        }
        let low: Vec<V3> = r.iter().map(|&i| pos[i as usize]).collect();
        let high: Vec<V3> = low.iter().map(|&p| add(p, off)).collect();
        // Wall i spans low[i]→low[i+1]; its normal is that edge crossed
        // with the sweep (as the moved ring gives it back).
        let o = high[0].sub(low[0]);
        let normals: Vec<Option<V3>> = (0..n).map(|i| {
            let nv = low[(i + 1) % n].sub(low[i]).cross(o, h);
            if (length(nv, h) as f64) > 1e-12 { Some(normalized(nv, h)) } else { None }
        }).collect();
        for i in 0..n {
            let j = (i + 1) % n;
            let (a, b) = (high[i], high[j]);
            out.extend_from_slice(&[a.0, a.1, a.2, b.0, b.1, b.2]);
            if let (Some(p), Some(q)) = (normals[(i + n - 1) % n], normals[i]) {
                let d = p.dot(q, h) as f64;
                if curve_cos < d && d < 0.99995 {
                    continue;
                }
            }
            let (a, b) = (low[i], high[i]);
            out.extend_from_slice(&[a.0, a.1, a.2, b.0, b.1, b.2]);
        }
    }
    true
}

// ---- Move's vertex drag (Bloque 6d) ----------------------------------------

/// `tools.move.MoveTool.preview_faces` mid vertex drag: each face the drag
/// stretches, its corners that ride the drag (`ride`, one flag per corner
/// in `pos` order) moved by `d` — QVector3D's float32 add, `v.position + d`
/// — and the others left as they are (not `+ 0`, which would turn a -0.0
/// into a +0.0).
pub fn moved(faces: &[PFace], ride: &[Vec<bool>], d: V3) -> Vec<PFace> {
    faces.iter().zip(ride).map(|(f, r)| PFace {
        pos: f.pos.iter().zip(r).map(|(&p, &on)| if on { add(p, d) } else { p }).collect(),
        rings: f.rings.clone(),
        mat: f.mat,
    }).collect()
}

/// `tools.rotate.RotateTool.preview_faces` mid vertex drag: the corners
/// that ride take, in order, the places `placed` holds for them (the
/// tool's `QMatrix4x4.map` of each, made in Python so they are Qt's very
/// floats); the others stay as they are. `None`: fewer places than riding
/// corners.
pub fn placed(faces: &[PFace], ride: &[Vec<bool>], placed: &[V3]) -> Option<Vec<PFace>> {
    let mut at = placed.iter();
    let mut out = Vec::with_capacity(faces.len());
    for (f, r) in faces.iter().zip(ride) {
        let mut pos = Vec::with_capacity(f.pos.len());
        for (&p, &on) in f.pos.iter().zip(r) {
            pos.push(if on { *at.next()? } else { p });
        }
        out.push(PFace { pos, rings: f.rings.clone(), mat: f.mat });
    }
    Some(out)
}

/// One draw per run of neighbouring colour faces of the same material and
/// shade: the same triangles in the same order, drawn with the same
/// colour, in a fraction of the draw calls (a drag stretching a thousand
/// faces of a floor made a thousand `glDrawArrays` a frame).
pub fn merge_runs(runs: &[(u32, u32, u32, f64)]) -> Vec<(u32, u32, u32, f64)> {
    let mut out: Vec<(u32, u32, u32, f64)> = Vec::with_capacity(runs.len());
    for &r in runs {
        if let Some(last) = out.last_mut() {
            if last.0 == r.0 && last.3.to_bits() == r.3.to_bits() && last.1 + last.2 == r.1 {
                last.2 += r.2;
                continue;
            }
        }
        out.push(r);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn merge_joins_only_neighbours_alike() {
        let runs = [(0, 0, 6, 0.5), (0, 6, 3, 0.5), (1, 9, 3, 0.5),
                    (0, 12, 3, 0.5), (0, 15, 3, 0.75), (0, 18, 0, 0.75)];
        assert_eq!(merge_runs(&runs), vec![(0, 0, 9, 0.5), (1, 9, 3, 0.5),
                                            (0, 12, 3, 0.5), (0, 15, 3, 0.75)]);
        assert!(merge_runs(&[]).is_empty());
    }

    #[test]
    fn placed_takes_the_places_in_order() {
        let f = PFace { pos: vec![V3(1.0, 0.0, 0.0), V3(2.0, 0.0, 0.0), V3(3.0, 0.0, 0.0)],
                        rings: vec![vec![0, 1, 2]], mat: 0 };
        let g = PFace { pos: vec![V3(4.0, 0.0, 0.0)], rings: vec![vec![0]], mat: 0 };
        let ride = [vec![true, false, true], vec![true]];
        let at = [V3(9.0, 0.0, 0.0), V3(8.0, 0.0, 0.0), V3(7.0, 0.0, 0.0)];
        let out = placed(&[f, g], &ride, &at).unwrap();
        assert_eq!(out[0].pos[0].0, 9.0);
        assert_eq!(out[0].pos[1].0, 2.0);
        assert_eq!(out[0].pos[2].0, 8.0);
        assert_eq!(out[1].pos[0].0, 7.0);
        let f = PFace { pos: vec![V3(1.0, 0.0, 0.0)], rings: vec![vec![0]], mat: 0 };
        assert!(placed(&[f], &[vec![true]], &[]).is_none());
    }

    #[test]
    fn moved_keeps_resting_corners_bit_exact() {
        let f = PFace { pos: vec![V3(-0.0, 1.0, 2.0), V3(3.0, -0.0, 0.1)],
                        rings: vec![vec![0, 1]], mat: 0 };
        let out = moved(&[f], &[vec![false, true]], V3(0.0, 0.0, 0.2));
        assert_eq!(out[0].pos[0].0.to_bits(), (-0.0f32).to_bits());
        assert_eq!(out[0].pos[1].1.to_bits(), 0.0f32.to_bits());
        assert_eq!(out[0].pos[1].2, 0.1f32 + 0.2f32);
    }
}
