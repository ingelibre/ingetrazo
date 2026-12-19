// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! A small COPC writer for the reader's tests (copc.rs), in Rust and from
//! Python (`_copc_write_fixture`, tests/test_copc_reader.py): no COPC file
//! is downloaded for them, each test writes the one it reads.
//!
//! Not a COPC writer for real files: the caller says which octree level
//! each point goes to, where a real writer decides from the point spacing,
//! and nothing checks the levels make a good tree. Enough for files of every
//! shape the reader must read: several levels, index pages inside pages,
//! nodes of no points, point formats 6, 7 and 8 with extra bytes, and
//! coordinates far from the origin. The chunks are laz-rs's layered LAZ
//! compressor's, as every LAZ 1.4 writer makes them.

use std::collections::BTreeMap;
use std::path::PathBuf;

use laz::laszip::{ChunkTable, ChunkTableEntry};
use laz::record::{LayeredPointRecordCompressor, RecordCompressor};
use laz::LazVlrBuilder;
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::copc::{
    base_record_len, CopcInfo, ENTRY_LEN, HEADER_LEN, INFO_LEN, LAZ_RECORD, LAZ_USER,
};

/// One point to write.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Point {
    pub xyz: [f64; 3],
    /// The octree level it goes to (its node there is the one it falls in).
    pub level: i32,
    pub intensity: u16,
    pub classification: u8,
    pub rgb: [u16; 3],
    pub nir: u16,
    pub gps_time: f64,
}

/// The file to write.
#[derive(Clone, Debug)]
pub struct Spec {
    /// 6, 7 (RGB) or 8 (RGB and NIR).
    pub point_format: u8,
    pub scale: [f64; 3],
    pub offset: [f64; 3],
    pub extra_bytes: u16,
    /// Nodes at these levels open an index page of their own, linked from
    /// their parent's page (pages inside pages when several).
    pub page_levels: Vec<i32>,
    /// Nodes listed with no points (their parents are listed too).
    pub empty_nodes: Vec<[i32; 4]>,
}

impl Default for Spec {
    fn default() -> Self {
        Self { point_format: 6, scale: [0.001; 3], offset: [0.0; 3], extra_bytes: 0,
               page_levels: Vec::new(), empty_nodes: Vec::new() }
    }
}

/// A node as written.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WrittenNode {
    pub key: [i32; 4],
    /// The input indices of its points, in the order written.
    pub points: Vec<usize>,
    pub offset: u64,
    pub byte_size: u64,
}

/// The file, and where everything went in it.
pub struct Written {
    pub bytes: Vec<u8>,
    /// Every node in key order, those of no points too.
    pub nodes: Vec<WrittenNode>,
    /// Index pages written, and the COPC info: what the Rust tests check
    /// the reader against.
    #[cfg_attr(not(test), allow(dead_code))]
    pub pages: usize,
    #[cfg_attr(not(test), allow(dead_code))]
    pub info: CopcInfo,
}

fn parent(k: [i32; 4]) -> [i32; 4] {
    [k[0] - 1, k[1] >> 1, k[2] >> 1, k[3] >> 1]
}

fn put(b: &mut [u8], at: usize, v: &[u8]) {
    b[at..at + v.len()].copy_from_slice(v);
}

fn text(s: &str, len: usize) -> Vec<u8> {
    let mut v = s.as_bytes().to_vec();
    v.resize(len, 0);
    v
}

fn vlr_header(user: &str, record: u16, len: u16, description: &str) -> Vec<u8> {
    let mut h = vec![0u8; 2];
    h.extend(text(user, 16));
    h.extend(record.to_le_bytes());
    h.extend(len.to_le_bytes());
    h.extend(text(description, 32));
    h
}

fn entry(k: [i32; 4], offset: u64, byte_size: i32, count: i32) -> Vec<u8> {
    let mut e = Vec::with_capacity(ENTRY_LEN);
    for v in k {
        e.extend(v.to_le_bytes());
    }
    e.extend(offset.to_le_bytes());
    e.extend(byte_size.to_le_bytes());
    e.extend(count.to_le_bytes());
    e
}

/// The COPC file of `points` as `spec` says.
pub fn write(spec: &Spec, points: &[Point]) -> Result<Written, String> {
    let fmt = spec.point_format;
    let base = base_record_len(fmt);
    if base == 0 {
        return Err(format!("point format {fmt}: COPC has 6, 7 and 8"));
    }
    if !spec.scale.iter().all(|s| s.is_finite() && *s > 0.0) {
        return Err("the scale must be positive".into());
    }
    let rec_len = base + spec.extra_bytes as usize;
    let e = |e: &dyn std::fmt::Display| e.to_string();

    // The integer coordinates, and the bounds of what they say.
    let mut ints = Vec::with_capacity(points.len());
    let (mut lo, mut hi) = ([f64::INFINITY; 3], [f64::NEG_INFINITY; 3]);
    for p in points {
        if !(0..=30).contains(&p.level) {
            return Err(format!("level {}", p.level));
        }
        let mut q = [0i32; 3];
        for a in 0..3 {
            let v = ((p.xyz[a] - spec.offset[a]) / spec.scale[a]).round();
            if !(v >= i32::MIN as f64 && v <= i32::MAX as f64) {
                return Err(format!("coordinate {} does not fit the scale", p.xyz[a]));
            }
            q[a] = v as i32;
            let w = q[a] as f64 * spec.scale[a] + spec.offset[a];
            lo[a] = lo[a].min(w);
            hi[a] = hi[a].max(w);
        }
        ints.push(q);
    }
    if points.is_empty() {
        (lo, hi) = (spec.offset, spec.offset);
    }

    // The octree's cube, around them all.
    let center = [0, 1, 2].map(|a| (lo[a] + hi[a]) / 2.0);
    let halfsize = (0..3).map(|a| (hi[a] - lo[a]) / 2.0).fold(0.5, f64::max);
    let key_of = |q: [i32; 3], level: i32| -> [i32; 4] {
        let cells = (1i64 << level) as f64;
        let mut k = [level, 0, 0, 0];
        for a in 0..3 {
            let w = q[a] as f64 * spec.scale[a] + spec.offset[a];
            let c = ((w - (center[a] - halfsize)) / (2.0 * halfsize) * cells).floor();
            k[a + 1] = c.clamp(0.0, cells - 1.0) as i32;
        }
        k
    };

    // The nodes, every one with all its parents.
    let mut nodes: BTreeMap<[i32; 4], Vec<usize>> = BTreeMap::new();
    for (i, p) in points.iter().enumerate() {
        nodes.entry(key_of(ints[i], p.level)).or_default().push(i);
    }
    for k in &spec.empty_nodes {
        if !(0..=30).contains(&k[0]) || k[1..].iter().any(|&c| c < 0 || c >= 1 << k[0]) {
            return Err(format!("node {k:?}"));
        }
        nodes.entry(*k).or_default();
    }
    let keys: Vec<[i32; 4]> = nodes.keys().copied().collect();
    for mut k in keys {
        while k[0] > 0 {
            k = parent(k);
            nodes.entry(k).or_default();
        }
    }
    nodes.entry([0; 4]).or_default();

    let record = |i: usize| -> Vec<u8> {
        let p = &points[i];
        let mut r = vec![0u8; rec_len];
        for (a, v) in ints[i].iter().enumerate() {
            put(&mut r, 4 * a, &v.to_le_bytes());
        }
        put(&mut r, 12, &p.intensity.to_le_bytes());
        r[14] = 0x11; // return 1 of 1
        r[16] = p.classification;
        put(&mut r, 22, &p.gps_time.to_le_bytes());
        if fmt >= 7 {
            for (c, v) in p.rgb.iter().enumerate() {
                put(&mut r, 30 + 2 * c, &v.to_le_bytes());
            }
        }
        if fmt == 8 {
            put(&mut r, 36, &p.nir.to_le_bytes());
        }
        for (j, b) in r[base..].iter_mut().enumerate() {
            *b = (i * 7 + j) as u8;
        }
        r
    };

    // Header (filled in at the end), the COPC info VLR first, the LAZ one.
    let vlr = LazVlrBuilder::default().with_point_format(fmt, spec.extra_bytes).map_err(|x| e(&x))?
        .with_variable_chunk_size().build();
    let mut laz = Vec::new();
    vlr.write_to(&mut laz).map_err(|x| e(&x))?;
    let mut out = vec![0u8; HEADER_LEN];
    out.extend(vlr_header("copc", 1, INFO_LEN as u16, "COPC info"));
    let info_at = out.len();
    out.resize(info_at + INFO_LEN, 0);
    out.extend(vlr_header(LAZ_USER, LAZ_RECORD, laz.len() as u16, "https://laszip.org"));
    out.extend(&laz);
    let point_data_offset = out.len();
    out.extend([0u8; 8]); // where the chunk table is: below

    // One chunk a node of points, in key order; then the chunk table.
    let mut written = Vec::with_capacity(nodes.len());
    let mut table = ChunkTable::default();
    for (key, idx) in &nodes {
        let (offset, byte_size) = if idx.is_empty() {
            (0, 0)
        } else {
            let mut c = LayeredPointRecordCompressor::new(Vec::<u8>::new());
            c.set_fields_from(vlr.items()).map_err(|x| e(&x))?;
            for &i in idx {
                c.compress_next(&record(i)).map_err(|x| e(&x))?;
            }
            c.done().map_err(|x| e(&x))?;
            let chunk = c.into_inner();
            let at = out.len() as u64;
            out.extend(&chunk);
            table.push(ChunkTableEntry { point_count: idx.len() as u64,
                                         byte_count: chunk.len() as u64 });
            (at, chunk.len() as u64)
        };
        written.push(WrittenNode { key: *key, points: idx.clone(), offset, byte_size });
    }
    let table_at = out.len() as u64;
    put(&mut out, point_data_offset, &table_at.to_le_bytes());
    table.write_to(&mut out, &vlr).map_err(|x| e(&x))?;

    // The index: a page for the root and one for each node of a page
    // level, each listing its nodes and then its links to the pages below.
    let head_of = |mut k: [i32; 4]| -> Option<[i32; 4]> {
        loop {
            if k[0] > 0 && spec.page_levels.contains(&k[0]) {
                return Some(k);
            }
            if k[0] == 0 {
                return None;
            }
            k = parent(k);
        }
    };
    type Page = (Vec<usize>, Vec<[i32; 4]>);
    let mut pages: BTreeMap<Option<[i32; 4]>, Page> = BTreeMap::new();
    for (n, w) in written.iter().enumerate() {
        let head = head_of(w.key);
        pages.entry(head).or_default().0.push(n);
        if head == Some(w.key) {
            pages.entry(head_of(parent(w.key))).or_default().1.push(w.key);
        }
    }
    let evlr_at = out.len() as u64;
    let mut at = evlr_at + 60;
    let mut page_at: BTreeMap<Option<[i32; 4]>, (u64, u64)> = BTreeMap::new();
    for (head, (ns, links)) in &pages {
        let size = (ENTRY_LEN * (ns.len() + links.len())) as u64;
        page_at.insert(*head, (at, size));
        at += size;
    }
    out.extend([0u8; 2]);
    out.extend(text("copc", 16));
    out.extend(1000u16.to_le_bytes());
    out.extend((at - evlr_at - 60).to_le_bytes());
    out.extend(text("EPT hierarchy", 32));
    for (ns, links) in pages.values() {
        for &n in ns {
            let w = &written[n];
            out.extend(entry(w.key, w.offset, w.byte_size as i32, w.points.len() as i32));
        }
        for l in links {
            let (o, s) = page_at[&Some(*l)];
            out.extend(entry(*l, o, s as i32, -1));
        }
    }

    let (root_at, root_size) = page_at[&None];
    let (gps_lo, gps_hi) = match points {
        [] => (0.0, 0.0),
        _ => points.iter().fold((f64::INFINITY, f64::NEG_INFINITY),
                                |(a, b), p| (a.min(p.gps_time), b.max(p.gps_time))),
    };
    let info = CopcInfo {
        center,
        halfsize,
        spacing: 2.0 * halfsize / 128.0,
        root_hier_offset: root_at,
        root_hier_size: root_size,
        gpstime_minimum: gps_lo,
        gpstime_maximum: gps_hi,
    };
    put(&mut out, info_at, &info.to_bytes());

    let h = &mut out[..HEADER_LEN];
    put(h, 0, b"LASF");
    put(h, 6, &0x0010u16.to_le_bytes()); // global encoding: WKT
    h[24] = 1;
    h[25] = 4;
    put(h, 26, &text("IngeTrazo test fixture", 32));
    put(h, 58, &text("ingetrazo_core copc_fixture", 32));
    put(h, 94, &(HEADER_LEN as u16).to_le_bytes());
    put(h, 96, &(point_data_offset as u32).to_le_bytes());
    put(h, 100, &2u32.to_le_bytes());
    h[104] = fmt | 0x80; // LAZ-compressed
    put(h, 105, &(rec_len as u16).to_le_bytes());
    // The legacy point counts stay 0, as LAS 1.4 wants for formats 6-10.
    for a in 0..3 {
        put(h, 131 + 8 * a, &spec.scale[a].to_le_bytes());
        put(h, 155 + 8 * a, &spec.offset[a].to_le_bytes());
        put(h, 179 + 16 * a, &hi[a].to_le_bytes());
        put(h, 187 + 16 * a, &lo[a].to_le_bytes());
    }
    put(h, 235, &evlr_at.to_le_bytes());
    put(h, 243, &1u32.to_le_bytes());
    put(h, 247, &(points.len() as u64).to_le_bytes());
    put(h, 255, &(points.len() as u64).to_le_bytes()); // all first returns
    Ok(Written { bytes: out, nodes: written, pages: pages.len(), info })
}

/// For tests only (tests/test_copc_reader.py), not a COPC writer for real
/// files: write a small COPC file to ``path`` (copc_fixture.rs) and return
/// its nodes, ``[((level, x, y, z), [point index, …]), …]`` in key order,
/// those of no points too. ``xyz`` (N,3) float64; ``levels`` (N,) int32,
/// the octree level each point goes to; ``rgb`` (N,3) uint16 for point
/// formats 7 and 8; ``page_levels``: the levels whose nodes open an index
/// page of their own; ``empty_nodes``: keys to list with no points.
#[pyfunction(name = "_copc_write_fixture")]
#[pyo3(signature = (path, xyz, levels, point_format=6, scale=(0.001, 0.001, 0.001),
                    offset=(0.0, 0.0, 0.0), intensity=None, classification=None, rgb=None,
                    page_levels=Vec::new(), empty_nodes=Vec::new(), extra_bytes=0))]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn copc_write_fixture(
    py: Python<'_>,
    path: PathBuf,
    xyz: PyReadonlyArray2<'_, f64>,
    levels: PyReadonlyArray1<'_, i32>,
    point_format: u8,
    scale: (f64, f64, f64),
    offset: (f64, f64, f64),
    intensity: Option<PyReadonlyArray1<'_, u16>>,
    classification: Option<PyReadonlyArray1<'_, u8>>,
    rgb: Option<PyReadonlyArray2<'_, u16>>,
    page_levels: Vec<i32>,
    empty_nodes: Vec<(i32, i32, i32, i32)>,
    extra_bytes: u16,
) -> PyResult<Vec<((i32, i32, i32, i32), Vec<usize>)>> {
    let (xyz, levels) = (xyz.as_array(), levels.as_array());
    let n = xyz.shape()[0];
    let intensity = intensity.as_ref().map(|a| a.as_array());
    let classification = classification.as_ref().map(|a| a.as_array());
    let rgb = rgb.as_ref().map(|a| a.as_array());
    if xyz.shape()[1] != 3
        || levels.len() != n
        || intensity.as_ref().is_some_and(|a| a.len() != n)
        || classification.as_ref().is_some_and(|a| a.len() != n)
        || rgb.as_ref().is_some_and(|a| a.shape() != [n, 3])
    {
        return Err(PyValueError::new_err("xyz (N,3), levels (N,), rgb (N,3)"));
    }
    let points: Vec<Point> = (0..n).map(|i| Point {
        xyz: [xyz[[i, 0]], xyz[[i, 1]], xyz[[i, 2]]],
        level: levels[i],
        intensity: intensity.as_ref().map_or(0, |a| a[i]),
        classification: classification.as_ref().map_or(0, |a| a[i]),
        rgb: rgb.as_ref().map_or([0; 3], |a| [a[[i, 0]], a[[i, 1]], a[[i, 2]]]),
        nir: 0,
        gps_time: i as f64,
    }).collect();
    let spec = Spec {
        point_format,
        scale: [scale.0, scale.1, scale.2],
        offset: [offset.0, offset.1, offset.2],
        extra_bytes,
        page_levels,
        empty_nodes: empty_nodes.into_iter().map(|(l, x, y, z)| [l, x, y, z]).collect(),
    };
    let w = py.detach(|| write(&spec, &points)).map_err(PyValueError::new_err)?;
    std::fs::write(&path, &w.bytes)?;
    Ok(w.nodes.into_iter().map(|n| ((n.key[0], n.key[1], n.key[2], n.key[3]), n.points)).collect())
}

/// Called by `copc::register`.
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(copc_write_fixture, m)?)?;
    Ok(())
}
