// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! A mirror of a `core.mesh.Mesh` in flat arrays, for the scans that cost
//! by the size of the WHOLE mesh (0.6.4).
//!
//! The Python objects stay what they are — Vertex, Edge, Face and the three
//! lists are the model, and every extension keeps writing them as it always
//! did. The mirror is a copy of what a scan reads: the positions of
//! `mesh.vertices`, the rings of `mesh.faces` and the ends of `mesh.edges`
//! as indices into the vertices.
//!
//! **Nothing is trusted.** A kernel never reads a mirror that was not
//! brought up to date in the same call: `sync` walks the live lists and
//! re-reads every position and every ring, so a vertex moved with
//! `v.position = q` or `v.position += d` (in place: the same object), a
//! `mesh.faces[:] = …` or a loop edited by hand is seen exactly as a call
//! of `Mesh.move_vertex` is. What the mirror keeps between calls lets it
//! SAY what happened (`counts`): nothing changed, something changed along
//! with `Mesh._mut_serial`, or something changed behind it (a write by
//! hand). Addresses are compared, never dereferenced.
//!
//! The kernels are **filters and exact tables**. A filter answers "which
//! faces / vertices could this scan act on" with a SUPERSET, in list
//! order, and Python runs the very code it ran before on those alone: a
//! filter can only err by letting too much through, so the result is the
//! twin's by construction — as long as the scan does nothing for an
//! element that fails its own first test, which each call site's twin
//! shows. A table (boxes, ends, rounded keys) is plain min/max, copies and
//! Python's own rounding: the same numbers the twin builds.
//! Functions are named `meshmirror_*`; `core/mesh_mirror.py` is the only
//! caller.

use std::collections::hash_map::Entry;
use std::collections::{HashMap, HashSet};
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::atomic::{AtomicU64, Ordering};

use numpy::{PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray2};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

/// "This vertex is not in `mesh.vertices`."
const NONE: u32 = u32::MAX;

/// Addresses and grid cells: small keys, maps never walked — their order
/// cannot reach a result.
#[derive(Default)]
struct MixHasher(u64);

impl Hasher for MixHasher {
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.write_u64(b as u64);
        }
    }
    fn write_u64(&mut self, v: u64) {
        self.0 = (self.0.rotate_left(5) ^ v).wrapping_mul(0x517c_c1b7_2722_0a95);
    }
    fn write_usize(&mut self, v: usize) {
        self.write_u64(v as u64);
    }
    fn write_i64(&mut self, v: i64) {
        self.write_u64(v as u64);
    }
    fn finish(&self) -> u64 {
        self.0 ^ (self.0 >> 29)
    }
}

type Mix = BuildHasherDefault<MixHasher>;
type Cell = (i64, i64, i64);

/// The grid of the weld: `core.mesh._key` is `round(c × 10⁴)`.
const KEY_SCALE: f64 = 1e4;
/// Beyond this a coordinate × KEY_SCALE is not an exact integer any more
/// (and NaN and the infinities fail the test too): the mirror abstains.
const HUGE: f64 = 1e11;

/// `MeshMirror::counts` added up over every mirror of the process (a
/// mirror dies with its mesh; the fuzzer's header wants the total).
static TOTALS: [AtomicU64; 5] = [const { AtomicU64::new(0) }; 5];

#[pyclass]
#[derive(Default)]
pub struct MeshMirror {
    // ---- vertices, in mesh.vertices order
    vptr: Vec<usize>,
    vpos: Vec<[f64; 3]>,
    vindex: HashMap<usize, u32, Mix>,
    /// Entries of mesh.vertices that repeat an earlier object.
    dup_vertices: usize,
    /// A coordinate that is NaN, infinite or huge.
    awkward: bool,
    /// The vertices were read by the sync in progress (or the last one).
    v_ok: bool,
    /// That sync met other vertex OBJECTS than the one before.
    vptr_changed: bool,
    v_serial: i64,
    // ---- faces, in mesh.faces order: face → rings → corners
    fring: Vec<u32>,
    roff: Vec<u32>,
    corner: Vec<u32>,
    /// Corners whose vertex is not in mesh.vertices.
    foreign: usize,
    /// The faces were read by the last sync: a kernel may use them.
    f_ok: bool,
    /// The rings of the sync before were read against these same vertex
    /// objects: equal arrays mean an unchanged section.
    f_have: bool,
    /// The faces were read at least once.
    f_ever: bool,
    f_serial: i64,
    // ---- edges, in mesh.edges order
    ends: Vec<[u32; 2]>,
    foreign_ends: usize,
    e_ok: bool,
    e_have: bool,
    e_ever: bool,
    e_serial: i64,
    /// [syncs, clean, changed with the serial, changed behind the serial,
    ///  built from nothing]
    counts: [u64; 5],
    /// Seconds the last sync spent on [positions, vertex index, faces,
    /// edges].
    spent: [f64; 4],
}

fn cell_of(p: &[f64; 3]) -> Cell {
    (
        (p[0] * KEY_SCALE).round_ties_even() as i64,
        (p[1] * KEY_SCALE).round_ties_even() as i64,
        (p[2] * KEY_SCALE).round_ties_even() as i64,
    )
}

/// The address of `list[i]`, read and not kept: no Python code runs here.
fn item_addr(list: &Bound<'_, PyList>, i: usize) -> PyResult<*mut ffi::PyObject> {
    let p = unsafe { ffi::PyList_GetItem(list.as_ptr(), i as ffi::Py_ssize_t) };
    if p.is_null() {
        return Err(PyErr::fetch(list.py()));
    }
    Ok(p)
}

/// The length of the list at `p`, or an error when it is not a list.
fn list_len(py: Python<'_>, p: *mut ffi::PyObject) -> PyResult<usize> {
    if unsafe { ffi::PyList_Check(p) } == 0 {
        return Err(PyTypeError::new_err("a ring that is not a list"));
    }
    let n = unsafe { ffi::PyList_Size(p) };
    if n < 0 {
        return Err(PyErr::fetch(py));
    }
    Ok(n as usize)
}

/// What a sync found of one section.
#[derive(PartialEq)]
enum Found {
    New,
    Same,
    Changed,
}

impl MeshMirror {
    /// Read `mesh.vertices` and their positions (`positions[i]` is
    /// `vertices[i].position.toTuple()`, listed by the caller in the same
    /// breath). No Python code runs here.
    fn sync_vertices(&mut self, vertices: &Bound<'_, PyList>, positions: &Bound<'_, PyList>) -> PyResult<Found> {
        let was = self.v_ok;
        // Whatever goes wrong below, no kernel reads the old arrays.
        self.v_ok = false;
        self.f_ok = false;
        self.e_ok = false;
        let n = vertices.len();
        if positions.len() != n {
            return Err(PyValueError::new_err("positions do not match the vertices"));
        }
        let mut npos: Vec<[f64; 3]> = Vec::with_capacity(n);
        let mut awkward = false;
        for i in 0..n {
            let t = positions.get_item(i)?;
            let t = t.cast::<PyTuple>().map_err(|_| PyTypeError::new_err("a position that is no tuple"))?;
            if t.len() != 3 {
                return Err(PyTypeError::new_err("a position without three coordinates"));
            }
            let mut p = [0.0f64; 3];
            for (k, c) in p.iter_mut().enumerate() {
                *c = t.get_borrowed_item(k)?.extract::<f64>()?;
                if !(c.abs() < HUGE) {
                    awkward = true;
                }
            }
            npos.push(p);
        }
        if vertices.len() != n {
            return Err(PyValueError::new_err("mesh.vertices changed while it was read"));
        }
        let t = std::time::Instant::now();
        let mut nptr: Vec<usize> = Vec::with_capacity(n);
        for i in 0..n {
            nptr.push(item_addr(vertices, i)? as usize);
        }
        let same_objects = was && nptr == self.vptr;
        let same_places = same_objects
            && npos
                .iter()
                .zip(&self.vpos)
                .all(|(a, b)| (0..3).all(|k| a[k].to_bits() == b[k].to_bits()));
        if !same_objects {
            self.vindex.clear();
            self.vindex.reserve(n);
            self.dup_vertices = 0;
            for (i, &p) in nptr.iter().enumerate() {
                match self.vindex.entry(p) {
                    Entry::Occupied(_) => self.dup_vertices += 1,
                    Entry::Vacant(e) => {
                        e.insert(i as u32);
                    }
                }
            }
        }
        self.vptr = nptr;
        self.vpos = npos;
        self.awkward = awkward;
        self.v_ok = true;
        self.spent[1] = t.elapsed().as_secs_f64();
        self.vptr_changed = !same_objects;
        if !same_objects {
            // Ring and edge indices of before mean other vertices now.
            self.f_have = false;
            self.e_have = false;
        }
        Ok(if !was {
            Found::New
        } else if same_places {
            Found::Same
        } else {
            Found::Changed
        })
    }

    /// Read the rings of `mesh.faces`: `loops[i]` is `faces[i].loop` and
    /// `holes[i]` is `faces[i].hole_loops`. Pure address work.
    fn sync_faces(&mut self, loops: &Bound<'_, PyList>, holes: &Bound<'_, PyList>) -> PyResult<Found> {
        let py = loops.py();
        let nf = loops.len();
        if holes.len() != nf {
            return Err(PyValueError::new_err("holes do not match the faces"));
        }
        let mut fring: Vec<u32> = Vec::with_capacity(nf + 1);
        let mut roff: Vec<u32> = Vec::with_capacity(nf + 1);
        let mut corner: Vec<u32> = Vec::with_capacity(self.corner.len().max(4 * nf));
        let mut foreign = 0usize;
        fring.push(0);
        roff.push(0);
        for i in 0..nf {
            self.ring(py, item_addr(loops, i)?, &mut corner, &mut foreign)?;
            roff.push(corner.len() as u32);
            let hs = item_addr(holes, i)?;
            for h in 0..list_len(py, hs)? {
                let ring = unsafe { ffi::PyList_GetItem(hs, h as ffi::Py_ssize_t) };
                if ring.is_null() {
                    return Err(PyErr::fetch(py));
                }
                self.ring(py, ring, &mut corner, &mut foreign)?;
                roff.push(corner.len() as u32);
            }
            fring.push((roff.len() - 1) as u32);
        }
        if corner.len() >= NONE as usize {
            return Err(PyValueError::new_err("too many corners for the mirror"));
        }
        let was = self.f_ever;
        let same = self.f_have && fring == self.fring && roff == self.roff && corner == self.corner;
        self.fring = fring;
        self.roff = roff;
        self.corner = corner;
        self.foreign = foreign;
        self.f_ok = true;
        self.f_have = true;
        self.f_ever = true;
        Ok(if !was {
            Found::New
        } else if same {
            Found::Same
        } else {
            Found::Changed
        })
    }

    fn ring(&self, py: Python<'_>, ring: *mut ffi::PyObject, corner: &mut Vec<u32>, foreign: &mut usize) -> PyResult<()> {
        for k in 0..list_len(py, ring)? {
            let v = unsafe { ffi::PyList_GetItem(ring, k as ffi::Py_ssize_t) };
            if v.is_null() {
                return Err(PyErr::fetch(py));
            }
            match self.vindex.get(&(v as usize)) {
                Some(&i) => corner.push(i),
                None => {
                    *foreign += 1;
                    corner.push(NONE);
                }
            }
        }
        Ok(())
    }

    /// Read the ends of `mesh.edges`: `v0s[i]` is `edges[i].v0`.
    fn sync_edges(&mut self, v0s: &Bound<'_, PyList>, v1s: &Bound<'_, PyList>) -> PyResult<Found> {
        let ne = v0s.len();
        if v1s.len() != ne {
            return Err(PyValueError::new_err("edge ends do not match"));
        }
        let mut ends: Vec<[u32; 2]> = Vec::with_capacity(ne);
        let mut foreign = 0usize;
        for i in 0..ne {
            let mut pair = [NONE; 2];
            for (k, list) in [v0s, v1s].into_iter().enumerate() {
                match self.vindex.get(&(item_addr(list, i)? as usize)) {
                    Some(&j) => pair[k] = j,
                    None => foreign += 1,
                }
            }
            ends.push(pair);
        }
        let was = self.e_ever;
        let same = self.e_have && ends == self.ends;
        self.ends = ends;
        self.foreign_ends = foreign;
        self.e_ok = true;
        self.e_have = true;
        self.e_ever = true;
        Ok(if !was {
            Found::New
        } else if same {
            Found::Same
        } else {
            Found::Changed
        })
    }

    /// Bring the mirror to what the lists hold NOW: the vertices always,
    /// the faces and the edges when their lists are given. `Ok(false)`:
    /// read, but no kernel may use it (a repeated vertex, a coordinate
    /// that is not a plain number). After an error nothing is valid: the
    /// next sync starts from nothing.
    fn sync(&mut self, s: &State<'_, '_>) -> PyResult<bool> {
        let t0 = std::time::Instant::now();
        self.spent = [0.0; 4];
        let mut found = vec![(self.sync_vertices(s.vertices, s.positions)?, self.v_serial)];
        let t1 = std::time::Instant::now();
        self.spent[0] = (t1 - t0).as_secs_f64() - self.spent[1];
        if let (Some(loops), Some(holes)) = (s.loops, s.holes) {
            found.push((self.sync_faces(loops, holes)?, self.f_serial));
            self.f_serial = s.serial;
        }
        let t2 = std::time::Instant::now();
        self.spent[2] = (t2 - t1).as_secs_f64();
        if let (Some(v0s), Some(v1s)) = (s.v0s, s.v1s) {
            found.push((self.sync_edges(v0s, v1s)?, self.e_serial));
            self.e_serial = s.serial;
        }
        self.spent[3] = t2.elapsed().as_secs_f64();
        self.v_serial = s.serial;
        self.counts[0] += 1;
        let slot = if found.iter().any(|(f, _)| *f == Found::New) {
            4
        } else if found.iter().all(|(f, _)| *f == Found::Same) {
            1
        } else if found.iter().any(|(f, old)| *f == Found::Changed && *old == s.serial) {
            3
        } else {
            2
        };
        self.counts[slot] += 1;
        TOTALS[0].fetch_add(1, Ordering::Relaxed);
        TOTALS[slot].fetch_add(1, Ordering::Relaxed);
        Ok(self.dup_vertices == 0 && !self.awkward)
    }

    fn need_faces(&self) -> PyResult<()> {
        if self.f_ok {
            Ok(())
        } else {
            Err(PyValueError::new_err("this kernel needs the faces"))
        }
    }

    fn need_edges(&self) -> PyResult<()> {
        if self.e_ok {
            Ok(())
        } else {
            Err(PyValueError::new_err("this kernel needs the edges"))
        }
    }

    fn nfaces(&self) -> usize {
        self.fring.len().saturating_sub(1)
    }

    /// The rings of face `f`: the outer one first.
    fn rings(&self, f: usize) -> impl Iterator<Item = &[u32]> + '_ {
        (self.fring[f] as usize..self.fring[f + 1] as usize)
            .map(move |r| &self.corner[self.roff[r] as usize..self.roff[r + 1] as usize])
    }

    fn outer(&self, f: usize) -> &[u32] {
        let r = self.fring[f] as usize;
        &self.corner[self.roff[r] as usize..self.roff[r + 1] as usize]
    }

    /// Per vertex: could `core.topology._key(position)` be one of `keys`?
    /// Never a miss: `round(x, 4) == k` puts x within half a grid step of
    /// k, so their cells (`round(c × 10⁴)`) differ by one at most — a
    /// vertex in a cell beside a key's is let through.
    fn near_keys(&self, keys: &[[f64; 3]]) -> Option<Vec<bool>> {
        let mut cells: HashSet<Cell, Mix> = HashSet::default();
        cells.reserve(keys.len() * 27);
        for k in keys {
            if k.iter().any(|c| c.is_nan()) {
                continue; // a NaN key equals nothing
            }
            if !k.iter().all(|c| c.abs() < HUGE) {
                return None;
            }
            let (x, y, z) = cell_of(k);
            for dx in -1..=1 {
                for dy in -1..=1 {
                    for dz in -1..=1 {
                        cells.insert((x + dx, y + dy, z + dz));
                    }
                }
            }
        }
        Some(self.vpos.iter().map(|p| cells.contains(&cell_of(p))).collect())
    }
}

/// What a kernel is handed of the live mesh, listed by `core.mesh_mirror`
/// right before the call: `mesh.vertices`, `[v.position.toTuple() …]`, and, for the
/// kernels that read them, `[f.loop …]`, `[f.hole_loops …]`, `[e.v0 …]`,
/// `[e.v1 …]`; `Mesh._mut_serial`.
struct State<'a, 'py> {
    vertices: &'a Bound<'py, PyList>,
    positions: &'a Bound<'py, PyList>,
    loops: Option<&'a Bound<'py, PyList>>,
    holes: Option<&'a Bound<'py, PyList>>,
    v0s: Option<&'a Bound<'py, PyList>>,
    v1s: Option<&'a Bound<'py, PyList>>,
    serial: i64,
}

type Lists<'py> = (
    Bound<'py, PyList>,
    Bound<'py, PyList>,
    Option<Bound<'py, PyList>>,
    Option<Bound<'py, PyList>>,
    Option<Bound<'py, PyList>>,
    Option<Bound<'py, PyList>>,
    i64,
);

fn state_of<'a, 'py>(l: &'a Lists<'py>) -> State<'a, 'py> {
    State {
        vertices: &l.0,
        positions: &l.1,
        loops: l.2.as_ref(),
        holes: l.3.as_ref(),
        v0s: l.4.as_ref(),
        v1s: l.5.as_ref(),
        serial: l.6,
    }
}

fn keys_of(keys: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<[f64; 3]>> {
    let a = keys.as_array();
    if a.shape()[0] > 0 && a.shape()[1] != 3 {
        return Err(PyValueError::new_err("expected an (N,3) array"));
    }
    Ok((0..a.shape()[0]).map(|i| [a[[i, 0]], a[[i, 1]], a[[i, 2]]]).collect())
}

fn rows3<'py>(py: Python<'py>, rows: &[[f64; 3]]) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let flat: Vec<f64> = rows.iter().flatten().copied().collect();
    PyArray1::from_vec(py, flat).reshape([rows.len(), 3])
}

/// `round(x, 4)` as CPython rounds a float to four decimals: the nearest
/// multiple of 10⁻⁴ to the EXACT value of x, a tie to the even one, then
/// the double nearest to that decimal. `None` when x × 10⁴ does not fit.
pub fn py_round4(x: f64) -> Option<f64> {
    if x == 0.0 || !x.is_finite() {
        return if x.is_finite() { Some(x) } else { None };
    }
    let bits = x.to_bits();
    let neg = (bits >> 63) != 0;
    let exp = ((bits >> 52) & 0x7ff) as i32;
    let frac = bits & ((1u64 << 52) - 1);
    // x = m × 2^e exactly
    let (m, e) = if exp == 0 { (frac, -1074) } else { (frac | (1u64 << 52), exp - 1075) };
    let big = m as u128 * 10_000u128; // < 2^67
    let n: u128 = if e >= 0 {
        if e > 40 {
            return None;
        }
        big << e
    } else {
        let sh = (-e) as u32;
        if sh >= 127 {
            0
        } else {
            let q = big >> sh;
            let rem = big & ((1u128 << sh) - 1);
            let half = 1u128 << (sh - 1);
            if rem > half || (rem == half && (q & 1) == 1) {
                q + 1
            } else {
                q
            }
        }
    };
    if n >= (1u128 << 53) {
        return None;
    }
    let r = n as f64 / 10_000.0;
    Some(if neg { -r } else { r })
}

#[pymethods]
impl MeshMirror {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    /// `[syncs, clean, changed with the serial, changed behind the serial,
    /// built from nothing]`.
    #[getter]
    fn counts(&self) -> Vec<u64> {
        self.counts.to_vec()
    }

    /// `(vertices, repeated vertices, awkward, faces, corners, foreign
    /// corners, edges, foreign edge ends)` of the last sync.
    #[getter]
    #[allow(clippy::type_complexity)]
    fn shape(&self) -> (usize, usize, bool, usize, usize, usize, usize, usize) {
        (
            self.vptr.len(),
            self.dup_vertices,
            self.awkward,
            self.nfaces(),
            self.corner.len(),
            self.foreign,
            self.ends.len(),
            self.foreign_ends,
        )
    }

    /// Seconds the last sync spent reading `[positions, the vertex list
    /// and its index, faces, edges]`.
    #[getter]
    fn spent(&self) -> Vec<f64> {
        self.spent.to_vec()
    }

    /// Bring the mirror up to date without asking it anything (tests and
    /// the check mode). Returns whether a kernel would use it.
    fn refresh(&mut self, lists: Lists<'_>) -> PyResult<bool> {
        self.sync(&state_of(&lists))
    }

    /// What the mirror holds, for `INGETRAZO_MIRROR_CHECK`: `(positions
    /// (V,3) float64, object ids of the vertices, ring starts per face
    /// (F+1) or None, corner starts per ring (R+1) or None, corners or
    /// None, edge ends (E,2) or None)` — a vertex index, -1 for a vertex
    /// not listed.
    #[allow(clippy::type_complexity)]
    fn dump<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<(
        Bound<'py, PyArray2<f64>>,
        Vec<usize>,
        Option<Bound<'py, PyArray1<i64>>>,
        Option<Bound<'py, PyArray1<i64>>>,
        Option<Bound<'py, PyArray1<i64>>>,
        Option<Bound<'py, PyArray2<i64>>>,
    )> {
        if !self.v_ok {
            return Err(PyValueError::new_err("the mirror is not valid"));
        }
        let wide = |c: u32| if c == NONE { -1 } else { c as i64 };
        let arr = |v: &[u32]| PyArray1::from_vec(py, v.iter().map(|&c| wide(c)).collect());
        let ends = if self.e_ok {
            let flat: Vec<i64> = self.ends.iter().flatten().map(|&c| wide(c)).collect();
            Some(PyArray1::from_vec(py, flat).reshape([self.ends.len(), 2])?)
        } else {
            None
        };
        Ok((
            rows3(py, &self.vpos)?,
            self.vptr.clone(),
            self.f_ok.then(|| arr(&self.fring)),
            self.f_ok.then(|| arr(&self.roff)),
            self.f_ok.then(|| arr(&self.corner)),
            ends,
        ))
    }
}

/// The vertices (indices into mesh.vertices, ascending) whose
/// `core.topology._key` may be one of `keys` — a superset. `None`: abstain.
#[pyfunction]
fn meshmirror_vertices_near(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    keys: PyReadonlyArray2<'_, f64>,
) -> PyResult<Option<Vec<u32>>> {
    let keys = keys_of(&keys)?;
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    Ok(mm
        .near_keys(&keys)
        .map(|near| (0..near.len() as u32).filter(|&i| near[i as usize]).collect()))
}

/// The faces (indices into mesh.faces, ascending) with a corner whose
/// `core.topology._key` may be one of `keys` — a superset; the outer loop
/// alone, or the holes too with `holes`. `None`: abstain.
#[pyfunction]
fn meshmirror_faces_near(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    keys: PyReadonlyArray2<'_, f64>,
    holes: bool,
) -> PyResult<Option<Vec<u32>>> {
    let keys = keys_of(&keys)?;
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 {
        return Ok(None); // a corner the mirror has no position for
    }
    let Some(near) = mm.near_keys(&keys) else {
        return Ok(None);
    };
    let mut out = Vec::new();
    for f in 0..mm.nfaces() {
        let hit = if holes {
            mm.rings(f).any(|r| r.iter().any(|&c| near[c as usize]))
        } else {
            mm.outer(f).iter().any(|&c| near[c as usize])
        };
        if hit {
            out.push(f as u32);
        }
    }
    Ok(Some(out))
}

/// `core.topology.corner_boxes` of mesh.faces: `(lo (F,3), hi (F,3), bare
/// (F,))` — the very min and max of each outer loop's corners, zeros and
/// `bare` for a face with none. `None`: abstain.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn meshmirror_face_boxes<'py>(
    py: Python<'py>,
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'py>,
) -> PyResult<Option<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<bool>>)>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 {
        return Ok(None);
    }
    let nf = mm.nfaces();
    let mut lo = vec![[0.0f64; 3]; nf];
    let mut hi = vec![[0.0f64; 3]; nf];
    let mut bare = vec![false; nf];
    for f in 0..nf {
        let ring = mm.outer(f);
        if ring.is_empty() {
            bare[f] = true;
            continue;
        }
        let (mut a, mut b) = (mm.vpos[ring[0] as usize], mm.vpos[ring[0] as usize]);
        for &c in &ring[1..] {
            let p = &mm.vpos[c as usize];
            for k in 0..3 {
                if p[k] < a[k] {
                    a[k] = p[k];
                }
                if p[k] > b[k] {
                    b[k] = p[k];
                }
            }
        }
        lo[f] = a;
        hi[f] = b;
    }
    Ok(Some((rows3(py, &lo)?, rows3(py, &hi)?, PyArray1::from_vec(py, bare))))
}

/// The tables `core.topology.sweep_tjunctions` reads: `(positions (V,3)
/// float64, edge ends (E,2) int64)`. `None`: abstain (an edge end that is
/// not in mesh.vertices — the twin says so itself).
#[pyfunction]
#[allow(clippy::type_complexity)]
fn meshmirror_edge_table<'py>(
    py: Python<'py>,
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'py>,
) -> PyResult<Option<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>)>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_edges()?;
    if mm.foreign_ends > 0 {
        return Ok(None);
    }
    let flat: Vec<i64> = mm.ends.iter().flatten().map(|&c| c as i64).collect();
    let ends = PyArray1::from_vec(py, flat).reshape([mm.ends.len(), 2])?;
    Ok(Some((rows3(py, &mm.vpos)?, ends)))
}

/// `sorted(core.topology._key(v.position) for v in mesh.vertices)` as an
/// (V,3) float64 array: the rounded positions, in tuple order. `None`:
/// abstain.
#[pyfunction]
fn meshmirror_sorted_keys<'py>(
    py: Python<'py>,
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'py>,
) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    let mut keys: Vec<[f64; 3]> = Vec::with_capacity(mm.vpos.len());
    for p in &mm.vpos {
        let mut k = [0.0f64; 3];
        for i in 0..3 {
            match py_round4(p[i]) {
                Some(r) => k[i] = r,
                None => return Ok(None),
            }
        }
        keys.push(k);
    }
    // No NaN here; -0.0 and 0.0 compare equal, as in Python's tuples, and
    // the sort is stable, as sorted() is.
    keys.sort_by(|a, b| a.partial_cmp(b).unwrap());
    Ok(Some(rows3(py, &keys)?))
}

/// What `Mesh.weld_coincident` needs to know before it walks anything:
/// `(shared, beside)`. `shared`: the vertices (ascending) whose cell
/// (`core.mesh._key`) another vertex of the mesh is in — the only ones the
/// same-cell weld groups. `beside`: `_cells_beside_held` of the vertices'
/// cells against `held` (the cells `Mesh._registry` files, (R,3) int64) —
/// the vertices with a held cell among their 26 neighbours. `None`:
/// abstain.
#[pyfunction]
fn meshmirror_weld_scan(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    held: PyReadonlyArray2<'_, i64>,
) -> PyResult<Option<(Vec<u32>, Vec<u32>)>> {
    let h = held.as_array();
    if h.shape()[0] > 0 && h.shape()[1] != 3 {
        return Err(PyValueError::new_err("expected an (N,3) array"));
    }
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    let cells: Vec<Cell> = mm.vpos.iter().map(cell_of).collect();
    let mut first: HashMap<Cell, (u32, bool), Mix> = HashMap::default();
    first.reserve(cells.len());
    let mut is_shared = vec![false; cells.len()];
    for (i, c) in cells.iter().enumerate() {
        match first.entry(*c) {
            Entry::Occupied(mut e) => {
                let (j, seen) = *e.get();
                if !seen {
                    is_shared[j as usize] = true;
                    e.insert((j, true));
                }
                is_shared[i] = true;
            }
            Entry::Vacant(e) => {
                e.insert((i as u32, false));
            }
        }
    }
    let shared = (0..cells.len() as u32).filter(|&i| is_shared[i as usize]).collect();
    // Held cells by (x, y) column: nine look-ups per vertex, not 26.
    let mut columns: HashMap<(i64, i64), Vec<i64>, Mix> = HashMap::default();
    columns.reserve(h.shape()[0]);
    for r in 0..h.shape()[0] {
        columns.entry((h[[r, 0]], h[[r, 1]])).or_default().push(h[[r, 2]]);
    }
    let mut beside = Vec::new();
    for (i, &(x, y, z)) in cells.iter().enumerate() {
        let mut hit = false;
        'cols: for dx in -1..=1 {
            for dy in -1..=1 {
                if let Some(zs) = columns.get(&(x + dx, y + dy)) {
                    for &hz in zs {
                        let dz = hz - z;
                        if (-1..=1).contains(&dz) && !(dx == 0 && dy == 0 && dz == 0) {
                            hit = true;
                            break 'cols;
                        }
                    }
                }
            }
        }
        if hit {
            beside.push(i as u32);
        }
    }
    Ok(Some((shared, beside)))
}

fn vec3(v: (f64, f64, f64)) -> Option<[f64; 3]> {
    let a = [v.0, v.1, v.2];
    a.iter().all(|c| c.abs() < HUGE).then_some(a)
}

fn dot(a: &[f64; 3], b: &[f64; 3]) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn sub(a: &[f64; 3], b: &[f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn cross(a: &[f64; 3], b: &[f64; 3]) -> [f64; 3] {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

fn unit(a: &[f64; 3]) -> Option<[f64; 3]> {
    let l = dot(a, a).sqrt();
    (l > 1e-12).then(|| [a[0] / l, a[1] / l, a[2] / l])
}

/// Two unit vectors square to `n` (a unit vector) and to each other.
fn basis(n: &[f64; 3]) -> ([f64; 3], [f64; 3]) {
    let k = (0..3).min_by(|&a, &b| n[a].abs().partial_cmp(&n[b].abs()).unwrap()).unwrap();
    let mut axis = [0.0; 3];
    axis[k] = 1.0;
    let u = unit(&cross(n, &axis)).unwrap_or([1.0, 0.0, 0.0]);
    let w = cross(n, &u);
    (u, w)
}

impl MeshMirror {
    /// The largest coordinate, for a margin that outgrows single
    /// precision: the twins compute in float32 (QVector3D), the filters in
    /// float64, and a filter must let through whatever float32 could.
    fn reach(&self, more: &[[f64; 3]]) -> f64 {
        self.vpos.iter().chain(more).flatten().fold(0.0f64, |m, c| m.max(c.abs()))
    }

    /// Newell's normal of a ring, as `core.mesh._newell_normal` adds it.
    fn newell(&self, ring: &[u32]) -> [f64; 3] {
        let Some(&c0) = ring.first() else {
            return [0.0; 3];
        };
        let first = self.vpos[c0 as usize];
        let mut p0 = first;
        let mut n = [0.0f64; 3];
        for &c in ring[1..].iter() {
            let p1 = self.vpos[c as usize];
            n[0] += (p0[1] - p1[1]) * (p0[2] + p1[2]);
            n[1] += (p0[2] - p1[2]) * (p0[0] + p1[0]);
            n[2] += (p0[0] - p1[0]) * (p0[1] + p1[1]);
            p0 = p1;
        }
        [
            n[0] + (p0[1] - first[1]) * (p0[2] + first[2]),
            n[1] + (p0[2] - first[2]) * (p0[0] + first[0]),
            n[2] + (p0[0] - first[0]) * (p0[1] + first[1]),
        ]
    }

    fn centroid(&self, ring: &[u32]) -> [f64; 3] {
        let mut c = [0.0f64; 3];
        if ring.is_empty() {
            return c;
        }
        for &i in ring {
            for k in 0..3 {
                c[k] += self.vpos[i as usize][k];
            }
        }
        let n = ring.len() as f64;
        [c[0] / n, c[1] / n, c[2] / n]
    }
}

/// The faces (ascending) that can be PARALLEL to the unit vector `n` as
/// `abs(dot(face.normal().normalized(), n)) >= 0.999` reads it — a
/// superset: the normal is worked out in float64 and let through from
/// `cos_min` (give it room below 0.999), and a face too thin to have a
/// direction always passes. Narrowed, each a superset too, by
///
/// * `behind` (a point): only faces whose centroid is behind it along `n`
///   — `dot(behind - centroid, n) > 0`, with a margin;
/// * `over` (a loop of points): only faces whose outer loop's shadow on
///   the plane square to `n` comes near that loop's shadow (their boxes
///   there, with a margin) — two loops that overlap share a point.
///
/// `None`: abstain.
#[pyfunction]
#[pyo3(signature = (mm, lists, n, cos_min, behind=None, over=None))]
fn meshmirror_faces_parallel(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    n: (f64, f64, f64),
    cos_min: f64,
    behind: Option<(f64, f64, f64)>,
    over: Option<PyReadonlyArray2<'_, f64>>,
) -> PyResult<Option<Vec<u32>>> {
    let over = match &over {
        Some(a) => Some(keys_of(a)?),
        None => None,
    };
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 {
        return Ok(None);
    }
    let Some(n) = vec3(n).and_then(|v| unit(&v)) else {
        return Ok(None);
    };
    let behind = match behind {
        Some(b) => match vec3(b) {
            Some(b) => Some(b),
            None => return Ok(None),
        },
        None => None,
    };
    let mut extra: Vec<[f64; 3]> = over.clone().unwrap_or_default();
    extra.extend(behind);
    if !extra.iter().flatten().all(|c| c.abs() < HUGE) {
        return Ok(None);
    }
    let margin = 1e-3 + 1e-5 * mm.reach(&extra);
    let (u, w) = basis(&n);
    let shadow = |pts: &mut dyn Iterator<Item = [f64; 3]>| {
        let mut b = [f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY];
        for p in pts {
            let (a, c) = (dot(&p, &u), dot(&p, &w));
            b = [b[0].min(a), b[1].max(a), b[2].min(c), b[3].max(c)];
        }
        b
    };
    let over_box = over.as_ref().map(|pts| shadow(&mut pts.iter().copied()));
    let mut out = Vec::new();
    for f in 0..mm.nfaces() {
        let ring = mm.outer(f);
        if ring.len() >= 3 {
            let nf = mm.newell(ring);
            let len = dot(&nf, &nf).sqrt();
            // Below this the twin may read (0, 0, 1) or a direction lost in
            // float32: it passes.
            if len >= 1e-7 && (dot(&nf, &n) / len).abs() < cos_min {
                continue;
            }
        }
        if let Some(b) = &behind {
            if dot(&sub(b, &mm.centroid(ring)), &n) <= -margin {
                continue;
            }
        }
        if let Some(ob) = &over_box {
            if !ring.is_empty() {
                let fb = shadow(&mut ring.iter().map(|&c| mm.vpos[c as usize]));
                if fb[0] > ob[1] + margin || ob[0] > fb[1] + margin || fb[2] > ob[3] + margin || ob[2] > fb[3] + margin {
                    continue;
                }
            }
        }
        out.push(f as u32);
    }
    Ok(Some(out))
}

/// The faces (ascending) whose outer loop, read along the axes `u` and
/// `w` from `origin` (`dot(p - origin, u)`), can reach the window `[u0,
/// u1] × [w0, w1]` — a superset (float64 with a margin for the twin's
/// float32); a face with no corner is left out, as the twin leaves it.
/// `None`: abstain.
#[pyfunction]
fn meshmirror_faces_in_window(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    origin: (f64, f64, f64),
    u: (f64, f64, f64),
    w: (f64, f64, f64),
    window: (f64, f64, f64, f64),
) -> PyResult<Option<Vec<u32>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 {
        return Ok(None);
    }
    let (Some(o), Some(u), Some(w)) = (vec3(origin), vec3(u), vec3(w)) else {
        return Ok(None);
    };
    let (u0, u1, w0, w1) = window;
    if !(u0.abs() < HUGE && u1.abs() < HUGE && w0.abs() < HUGE && w1.abs() < HUGE) {
        return Ok(None);
    }
    let scale = dot(&u, &u).sqrt().max(dot(&w, &w).sqrt()).max(1.0);
    let margin = (1e-3 + 1e-5 * mm.reach(&[o])) * scale;
    let mut out = Vec::new();
    for f in 0..mm.nfaces() {
        let ring = mm.outer(f);
        if ring.is_empty() {
            continue;
        }
        let mut b = [f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY];
        for &c in ring {
            let r = sub(&mm.vpos[c as usize], &o);
            let (a, c2) = (dot(&r, &u), dot(&r, &w));
            b = [b[0].min(a), b[1].max(a), b[2].min(c2), b[3].max(c2)];
        }
        if b[0] > u1 + margin || b[1] < u0 - margin || b[2] > w1 + margin || b[3] < w0 - margin {
            continue;
        }
        out.push(f as u32);
    }
    Ok(Some(out))
}

/// The faces (ascending) whose outer loop has the same lowest and highest
/// vertex (by index) as another face's — every face that shares its whole
/// set of corners with another is among them (`Mesh.dedupe_faces`); the
/// faces with no corner count as one such set. `None`: abstain.
#[pyfunction]
fn meshmirror_faces_same_ends(mut mm: PyRefMut<'_, MeshMirror>, lists: Lists<'_>) -> PyResult<Option<Vec<u32>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 {
        return Ok(None);
    }
    let nf = mm.nfaces();
    let ends: Vec<(u32, u32)> = (0..nf)
        .map(|f| {
            let ring = mm.outer(f);
            match (ring.iter().min(), ring.iter().max()) {
                (Some(&a), Some(&b)) => (a, b),
                _ => (NONE, NONE),
            }
        })
        .collect();
    let mut seen: HashMap<(u32, u32), u32, Mix> = HashMap::default();
    seen.reserve(nf);
    for e in &ends {
        *seen.entry(*e).or_insert(0) += 1;
    }
    Ok(Some((0..nf as u32).filter(|&f| seen[&ends[f as usize]] > 1).collect()))
}

/// The boxes `core.edits._Nearby` keeps: one row `(lox, loy, loz, hix,
/// hiy, hiz)` per edge of mesh.edges, then one per face of mesh.faces (its
/// outer loop; zeros for a face with no corner) — the very min and max.
/// `None`: abstain.
#[pyfunction]
fn meshmirror_box_rows<'py>(
    py: Python<'py>,
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'py>,
) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    mm.need_edges()?;
    if mm.foreign > 0 || mm.foreign_ends > 0 {
        return Ok(None);
    }
    let (ne, nf) = (mm.ends.len(), mm.nfaces());
    let mut rows: Vec<f64> = Vec::with_capacity(6 * (ne + nf));
    let mut push = |pts: &mut dyn Iterator<Item = [f64; 3]>| {
        let mut lo = [f64::INFINITY; 3];
        let mut hi = [f64::NEG_INFINITY; 3];
        let mut any = false;
        for p in pts {
            any = true;
            for k in 0..3 {
                if p[k] < lo[k] {
                    lo[k] = p[k];
                }
                if p[k] > hi[k] {
                    hi[k] = p[k];
                }
            }
        }
        if any {
            rows.extend(lo);
            rows.extend(hi);
        } else {
            rows.extend([0.0; 6]);
        }
    };
    for e in &mm.ends {
        push(&mut e.iter().map(|&c| mm.vpos[c as usize]));
    }
    for f in 0..nf {
        push(&mut mm.outer(f).iter().map(|&c| mm.vpos[c as usize]));
    }
    Ok(Some(PyArray1::from_vec(py, rows).reshape([ne + nf, 6])?))
}

/// The faces (ascending) whose outer loop's box, grown by `pad`, holds
/// the point — `core.topology._box_holds`, the same comparisons on the
/// same numbers. `None`: abstain.
#[pyfunction]
fn meshmirror_faces_holding(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    point: (f64, f64, f64),
    pad: f64,
) -> PyResult<Option<Vec<u32>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 || pad.is_nan() {
        return Ok(None);
    }
    let Some(p) = vec3(point) else {
        return Ok(None);
    };
    let mut out = Vec::new();
    for f in 0..mm.nfaces() {
        let mut lo = [f64::INFINITY; 3];
        let mut hi = [f64::NEG_INFINITY; 3];
        for &c in mm.outer(f) {
            let q = &mm.vpos[c as usize];
            for k in 0..3 {
                if q[k] < lo[k] {
                    lo[k] = q[k];
                }
                if q[k] > hi[k] {
                    hi[k] = q[k];
                }
            }
        }
        if (0..3).all(|k| lo[k] - pad <= p[k] && p[k] <= hi[k] + pad) {
            out.push(f as u32);
        }
    }
    Ok(Some(out))
}

/// The faces (ascending) with every outer corner within `tol` of the
/// plane `n · p = d`, as `abs(nx*x + ny*y + nz*z - d) > tol` reads "off"
/// — the same float64 arithmetic; a face with no corner is on it. With
/// `within = (lo, hi)`, only those with every corner inside that box too.
/// `None`: abstain.
#[pyfunction]
#[pyo3(signature = (mm, lists, n, d, tol, within=None))]
fn meshmirror_faces_on_plane(
    mut mm: PyRefMut<'_, MeshMirror>,
    lists: Lists<'_>,
    n: (f64, f64, f64),
    d: f64,
    tol: f64,
    within: Option<((f64, f64, f64), (f64, f64, f64))>,
) -> PyResult<Option<Vec<u32>>> {
    if !mm.sync(&state_of(&lists))? {
        return Ok(None);
    }
    mm.need_faces()?;
    if mm.foreign > 0 || !d.is_finite() || tol.is_nan() {
        return Ok(None);
    }
    let Some(n) = vec3(n) else {
        return Ok(None);
    };
    let within = match within {
        None => None,
        Some((lo, hi)) => match (vec3(lo), vec3(hi)) {
            (Some(lo), Some(hi)) => Some((lo, hi)),
            _ => return Ok(None),
        },
    };
    let mut out = Vec::new();
    for f in 0..mm.nfaces() {
        let on = mm.outer(f).iter().all(|&c| {
            let q = &mm.vpos[c as usize];
            !((n[0] * q[0] + n[1] * q[1] + n[2] * q[2] - d).abs() > tol)
                && within.is_none_or(|(lo, hi)| (0..3).all(|k| q[k] >= lo[k] && q[k] <= hi[k]))
        });
        if on {
            out.push(f as u32);
        }
    }
    Ok(Some(out))
}

/// `round(x, 4)` of each value as this module rounds it, `nan` where it
/// abstains — for the test against Python's own.
#[pyfunction]
fn meshmirror_round4<'py>(py: Python<'py>, values: numpy::PyReadonlyArray1<'_, f64>) -> Bound<'py, PyArray1<f64>> {
    PyArray1::from_vec(py, values.as_array().iter().map(|&x| py_round4(x).unwrap_or(f64::NAN)).collect())
}

/// `[syncs, clean, changed with the serial, changed behind the serial,
/// built from nothing]` over every mirror since the process started.
#[pyfunction]
fn meshmirror_counts() -> Vec<u64> {
    TOTALS.iter().map(|c| c.load(Ordering::Relaxed)).collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // What core/mesh_mirror.py was written against.
    m.add("MESHMIRROR_API", 1)?;
    m.add_class::<MeshMirror>()?;
    m.add_function(wrap_pyfunction!(meshmirror_vertices_near, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_near, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_face_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_edge_table, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_sorted_keys, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_weld_scan, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_parallel, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_in_window, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_same_ends, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_box_rows, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_holding, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_faces_on_plane, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_round4, m)?)?;
    m.add_function(wrap_pyfunction!(meshmirror_counts, m)?)?;
    Ok(())
}
