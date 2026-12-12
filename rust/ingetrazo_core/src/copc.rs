// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! COPC point clouds (`.copc.laz`, Cloud Optimized Point Cloud), #1920.
//!
//! A COPC file is a LAS 1.4 file whose points are LAZ-compressed one chunk
//! per node of an octree, with the octree's index (the hierarchy) in pages
//! that the file's first VLR points to. `CopcReader` reads the header and
//! the whole index once, then decodes nodes on demand, one at a time or
//! many side by side, into the arrays `georef.pointcloud.PointCloud` holds:
//! float32 positions in local metres, uint8 colours, float32 intensity in
//! 0..1 and the uint8 classification.
//!
//! THE PRECISION RULE (georef/pointcloud.py) holds here too: a position is
//! ``raw * scale + offset - survey offset`` in double precision, the same
//! operations in the same order as `read_las` and `load_point_cloud`, and
//! only then float32.
//!
//! The LAS and COPC framing (header, VLRs, index pages) is read here; the
//! arithmetic decoding of a chunk is laz-rs's (`laz`, Apache-2.0). Each
//! chunk is decoded on its own from its own bytes, so nodes decode in
//! parallel with nothing shared but the open file, read by position.
//!
//! Only the reader: nothing in the app uses it yet. `copc_fixture` writes
//! the small files the tests read.

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::File;
use std::io::{self, Cursor};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use laz::record::{LayeredPointRecordDecompressor, RecordDecompressor};
use laz::{DecompressionSelection, LazItem, LazItemType, LazVlr};
use numpy::{PyArray1, PyArray2, PyArrayMethods};
use pyo3::exceptions::{PyIndexError, PyMemoryError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

/// A LAS 1.4 header, in bytes.
pub const HEADER_LEN: usize = 375;
/// A VLR's own header, in bytes.
pub const VLR_HEADER_LEN: usize = 54;
/// The COPC info VLR's data, in bytes.
pub const INFO_LEN: usize = 160;
/// One entry of an index page, in bytes.
pub const ENTRY_LEN: usize = 32;
/// The LAZ VLR's user id and record id.
pub const LAZ_USER: &str = "laszip encoded";
pub const LAZ_RECORD: u16 = 22204;
/// Deepest octree level read (a key's x, y, z run up to 2^level - 1).
const MAX_LEVEL: i32 = 30;
/// Points the colour and intensity probe looks at, coarsest nodes first.
const PROBE_POINTS: u64 = 50_000;
/// Byte offset of red, green, blue in point formats 7 and 8.
const RGB_AT: usize = 30;

/// The size of a point record of LAS point format 6, 7 or 8 before its
/// extra bytes (0 for any other).
pub fn base_record_len(format: u8) -> usize {
    match format {
        6 => 30,
        7 => 36,
        8 => 38,
        _ => 0,
    }
}

// ---- Errors -------------------------------------------------------------

/// What went wrong, for the caller to word or translate (`CopcError.kind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// Not a COPC file at all: another format, or a plain LAS/LAZ.
    NotCopc,
    /// A COPC file with something this reader does not read.
    Unsupported,
    /// The file ends before something it points to.
    Truncated,
    /// The header, a VLR or the octree index cannot be right.
    Corrupt,
    /// A node's compressed points cannot be decoded.
    CorruptChunk,
    /// The system could not read the file (``OSError`` in Python).
    Io(io::ErrorKind),
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::NotCopc => "not_copc",
            Kind::Unsupported => "unsupported",
            Kind::Truncated => "truncated",
            Kind::Corrupt => "corrupt",
            Kind::CorruptChunk => "corrupt_chunk",
            Kind::Io(_) => "io",
        }
    }
}

/// An error with a message the window can show as it is.
#[derive(Clone, Debug)]
pub struct Error {
    pub kind: Kind,
    pub message: String,
    /// The node (an index into `Reader::nodes`) it is about, if one.
    pub node: Option<usize>,
}

impl Error {
    fn new(kind: Kind, message: String) -> Self {
        Self { kind, message, node: None }
    }

    fn at(mut self, node: usize) -> Self {
        self.node = Some(node);
        self
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

fn not_copc(name: &str, why: &str) -> Error {
    Error::new(Kind::NotCopc, format!("{name} is not a COPC file: {why}."))
}

fn corrupt(name: &str, what: &str) -> Error {
    Error::new(Kind::Corrupt, format!("{name} is damaged: {what}."))
}

fn truncated(name: &str, what: &str) -> Error {
    Error::new(Kind::Truncated,
               format!("{name} is incomplete: {what} lies past the end of the file."))
}

const NO_INFO: &str = "it has no COPC info record (it may be an ordinary LAS or LAZ file)";

/// ``level-x-y-z``, as COPC tools name a node.
pub fn key_label(k: [i32; 4]) -> String {
    format!("{}-{}-{}-{}", k[0], k[1], k[2], k[3])
}

fn key_ok(k: [i32; 4]) -> bool {
    (0..=MAX_LEVEL).contains(&k[0]) && k[1..].iter().all(|&c| (0..1i32 << k[0]).contains(&c))
}

// ---- Bytes --------------------------------------------------------------

fn u16_at(b: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([b[at], b[at + 1]])
}

fn u32_at(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

fn i32_at(b: &[u8], at: usize) -> i32 {
    i32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

fn u64_at(b: &[u8], at: usize) -> u64 {
    u64::from_le_bytes(b[at..at + 8].try_into().unwrap())
}

fn f64_at(b: &[u8], at: usize) -> f64 {
    f64::from_le_bytes(b[at..at + 8].try_into().unwrap())
}

fn f64x3_at(b: &[u8], at: usize) -> [f64; 3] {
    [f64_at(b, at), f64_at(b, at + 8), f64_at(b, at + 16)]
}

/// A fixed-width text field up to its first NUL.
fn text_at(b: &[u8], at: usize, len: usize) -> String {
    let s = &b[at..at + len];
    let end = s.iter().position(|&c| c == 0).unwrap_or(len);
    String::from_utf8_lossy(&s[..end]).trim().to_string()
}

/// `buf.len()` bytes from `at`, without moving a shared cursor: several
/// threads read one `File` at once.
#[cfg(windows)]
fn read_at(file: &File, mut at: u64, mut buf: &mut [u8]) -> io::Result<()> {
    use std::os::windows::fs::FileExt;
    while !buf.is_empty() {
        match file.seek_read(buf, at) {
            Ok(0) => return Err(io::ErrorKind::UnexpectedEof.into()),
            Ok(n) => {
                buf = &mut buf[n..];
                at += n as u64;
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

#[cfg(unix)]
fn read_at(file: &File, at: u64, buf: &mut [u8]) -> io::Result<()> {
    use std::os::unix::fs::FileExt;
    file.read_exact_at(buf, at)
}

#[cfg(not(any(unix, windows)))]
fn read_at(_file: &File, _at: u64, _buf: &mut [u8]) -> io::Result<()> {
    Err(io::Error::new(io::ErrorKind::Unsupported, "positional reads"))
}

// ---- The file -----------------------------------------------------------

/// The LAS 1.4 header fields the reader uses.
#[derive(Clone, Debug)]
pub struct Header {
    pub version: (u8, u8),
    pub header_len: u16,
    pub point_data_offset: u32,
    pub vlr_count: u32,
    /// The format byte as stored (bit 7 set: LAZ-compressed).
    pub point_format_byte: u8,
    pub record_len: u16,
    pub point_count: u64,
    pub scale: [f64; 3],
    pub offset: [f64; 3],
    pub min: [f64; 3],
    pub max: [f64; 3],
    pub system_identifier: String,
    pub generating_software: String,
}

impl Header {
    fn parse(b: &[u8]) -> Self {
        let legacy = u32_at(b, 107) as u64;
        let count = u64_at(b, 247);
        Self {
            version: (b[24], b[25]),
            header_len: u16_at(b, 94),
            point_data_offset: u32_at(b, 96),
            vlr_count: u32_at(b, 100),
            point_format_byte: b[104],
            record_len: u16_at(b, 105),
            point_count: if count != 0 { count } else { legacy },
            scale: f64x3_at(b, 131),
            offset: f64x3_at(b, 155),
            // Stored max x, min x, max y, min y, max z, min z.
            min: [f64_at(b, 187), f64_at(b, 203), f64_at(b, 219)],
            max: [f64_at(b, 179), f64_at(b, 195), f64_at(b, 211)],
            system_identifier: text_at(b, 26, 32),
            generating_software: text_at(b, 58, 32),
        }
    }

    /// LAS point format: 6, 7 or 8 in a file the reader opened.
    pub fn point_format(&self) -> u8 {
        self.point_format_byte & 0x3F
    }
}

/// The COPC info VLR: the octree's cube and where its index starts.
#[derive(Clone, Debug, PartialEq)]
pub struct CopcInfo {
    pub center: [f64; 3],
    pub halfsize: f64,
    pub spacing: f64,
    pub root_hier_offset: u64,
    pub root_hier_size: u64,
    pub gpstime_minimum: f64,
    pub gpstime_maximum: f64,
}

impl CopcInfo {
    pub fn parse(b: &[u8]) -> Self {
        Self {
            center: f64x3_at(b, 0),
            halfsize: f64_at(b, 24),
            spacing: f64_at(b, 32),
            root_hier_offset: u64_at(b, 40),
            root_hier_size: u64_at(b, 48),
            gpstime_minimum: f64_at(b, 56),
            gpstime_maximum: f64_at(b, 64),
        }
    }

    /// The 160 bytes of the VLR (the 88 reserved ones zero).
    pub fn to_bytes(&self) -> Vec<u8> {
        let mut b = Vec::with_capacity(INFO_LEN);
        for v in self.center.iter().chain([&self.halfsize, &self.spacing]) {
            b.extend_from_slice(&v.to_le_bytes());
        }
        b.extend_from_slice(&self.root_hier_offset.to_le_bytes());
        b.extend_from_slice(&self.root_hier_size.to_le_bytes());
        b.extend_from_slice(&self.gpstime_minimum.to_le_bytes());
        b.extend_from_slice(&self.gpstime_maximum.to_le_bytes());
        b.resize(INFO_LEN, 0);
        b
    }

    /// The GPS time range, unless the writer left it unset (zero).
    pub fn gpstime_range(&self) -> Option<(f64, f64)> {
        let (lo, hi) = (self.gpstime_minimum, self.gpstime_maximum);
        (lo.is_finite() && hi.is_finite() && lo <= hi && (lo, hi) != (0.0, 0.0)).then_some((lo, hi))
    }
}

/// One node of the octree, as its index entry gives it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Node {
    /// (level, x, y, z).
    pub key: [i32; 4],
    /// Where its compressed chunk starts (0 for a node of no points).
    pub offset: u64,
    pub byte_size: u64,
    pub point_count: u64,
}

/// What `decode` gives besides positions and classification, decided once
/// for the whole file from its coarsest nodes (an even sample of the whole
/// cloud), as `georef.pointcloud._colors_to_u8` and `read_las` decide over
/// a whole LAS file: decided node by node, a dark node of a 16-bit file
/// would come out bright.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Attributes {
    /// Colours are returned: the format has RGB and they are not all black.
    pub colors: bool,
    /// 8 when the colours are 16-bit (taken to 8 bits by ``>> 8``), 0 when
    /// the file keeps 8-bit values in its 16-bit fields (those past 255,
    /// if any, clamped).
    pub color_shift: u32,
    /// Intensity is returned: it is not all zero.
    pub intensity: bool,
}

/// One decoded node: ``positions`` 3 floats a point, ``colors`` 3 bytes.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Points {
    pub positions: Vec<f32>,
    pub colors: Option<Vec<u8>>,
    pub intensity: Option<Vec<f32>>,
    pub classification: Vec<u8>,
}

fn reserved<T>(n: usize) -> Option<Vec<T>> {
    let mut v = Vec::new();
    v.try_reserve_exact(n).ok()?;
    Some(v)
}

/// `n` zero bytes, or None when the memory is not there: a size read from
/// a damaged file must not take the program down (`vec!` would abort).
fn zeros(n: usize) -> Option<Vec<u8>> {
    let mut v = reserved(n)?;
    v.resize(n, 0);
    Some(v)
}

fn no_memory(what: &str, name: &str) -> Error {
    Error::new(Kind::Io(io::ErrorKind::OutOfMemory),
               format!("Not enough memory to read {what} of {name}."))
}

impl Points {
    /// Room for `n` points, or None when the memory is not there.
    fn with_room(n: usize, a: Attributes) -> Option<Self> {
        Some(Self {
            positions: reserved(n.checked_mul(3)?)?,
            colors: if a.colors { Some(reserved(n.checked_mul(3)?)?) } else { None },
            intensity: if a.intensity { Some(reserved(n)?) } else { None },
            classification: reserved(n)?,
        })
    }
}

/// An open COPC file: its header and whole octree index, read once; its
/// nodes decoded on demand. Nothing in it changes after `open`, so it is
/// shared freely between threads.
pub struct Reader {
    /// The file's name, for messages.
    name: String,
    path: PathBuf,
    file: File,
    len: u64,
    pub header: Header,
    pub info: CopcInfo,
    items: Vec<LazItem>,
    /// Every node of the index, by key (level, x, y, z); those of no
    /// points too, so the tree has no holes.
    pub nodes: Vec<Node>,
    /// Index pages read (the root page and those it links, at any depth).
    pub pages: usize,
    attributes: OnceLock<Result<Attributes, Error>>,
}

impl Reader {
    /// Open `path`, check it is COPC and read its whole octree index.
    pub fn open(path: &Path) -> Result<Self, Error> {
        let name = path.file_name()
            .map_or_else(|| path.display().to_string(), |n| n.to_string_lossy().into_owned());
        let io_err = |e: io::Error| {
            Error::new(Kind::Io(e.kind()), format!("{}: {e}", path.display()))
        };
        let file = File::open(path).map_err(io_err)?;
        let len = file.metadata().map_err(io_err)?.len();
        let read = |at: u64, n: usize, what: &str| -> Result<Vec<u8>, Error> {
            if at.checked_add(n as u64).is_none_or(|end| end > len) {
                return Err(truncated(&name, what));
            }
            let mut buf = zeros(n).ok_or_else(|| no_memory(what, &name))?;
            read_at(&file, at, &mut buf).map_err(|e| match e.kind() {
                io::ErrorKind::UnexpectedEof => truncated(&name, what),
                _ => io_err(e),
            })?;
            Ok(buf)
        };

        let mut head = vec![0u8; len.min(HEADER_LEN as u64) as usize];
        read_at(&file, 0, &mut head).map_err(io_err)?;
        if head.len() < 4 || &head[..4] != b"LASF" {
            return Err(not_copc(&name, "it is not a LAS or LAZ file"));
        }
        if head.len() < 26 {
            return Err(truncated(&name, "the header"));
        }
        let (major, minor) = (head[24], head[25]);
        if (major, minor) != (1, 4) {
            return Err(not_copc(&name, &format!(
                "it is a LAS {major}.{minor} file, and COPC files are LAS 1.4")));
        }
        if head.len() < HEADER_LEN {
            return Err(truncated(&name, "the header"));
        }
        let header = Header::parse(&head);
        if (header.header_len as usize) < HEADER_LEN {
            return Err(corrupt(&name, "its LAS header is too short"));
        }

        // The VLRs: the COPC info must be the first; the LAZ one anywhere.
        let points_at = header.point_data_offset as u64;
        let mut at = header.header_len as u64;
        let (mut info, mut laz) = (None, None);
        for i in 0..header.vlr_count {
            if at >= points_at {
                break;
            }
            let h = read(at, VLR_HEADER_LEN, "a variable length record")?;
            let (user, record, n) = (text_at(&h, 2, 16), u16_at(&h, 18), u16_at(&h, 20) as usize);
            let data_at = at + VLR_HEADER_LEN as u64;
            if i == 0 {
                if user != "copc" || record != 1 {
                    return Err(not_copc(&name, NO_INFO));
                }
                if n < INFO_LEN {
                    return Err(corrupt(&name, "its COPC info record is too short"));
                }
                info = Some(CopcInfo::parse(&read(data_at, INFO_LEN, "the COPC info record")?));
            } else if user == LAZ_USER && record == LAZ_RECORD {
                laz = Some(read(data_at, n, "the LAZ record")?);
            }
            at = data_at + n as u64;
            if info.is_some() && laz.is_some() {
                break;
            }
        }
        let Some(info) = info else {
            return Err(not_copc(&name, NO_INFO));
        };

        let fmt = header.point_format();
        if !(6..=8).contains(&fmt) {
            return Err(Error::new(Kind::Unsupported, format!(
                "{name} uses LAS point format {fmt}; COPC files use formats 6, 7 or 8.")));
        }
        let Some(laz) = laz.filter(|_| header.point_format_byte & 0x80 != 0) else {
            return Err(not_copc(&name, "its points are not LAZ-compressed"));
        };
        let vlr = LazVlr::from_buffer(&laz)
            .map_err(|e| corrupt(&name, &format!("its LAZ record cannot be read ({e})")))?;
        let items = vlr.items().clone();
        let expected: &[LazItemType] = match fmt {
            6 => &[LazItemType::Point14],
            7 => &[LazItemType::Point14, LazItemType::RGB14],
            _ => &[LazItemType::Point14, LazItemType::RGBNIR14],
        };
        let layout_ok = items.len() >= expected.len()
            && items.iter().zip(expected).all(|(it, t)| it.item_type() == *t)
            && items[expected.len()..].iter()
                .all(|it| matches!(it.item_type(), LazItemType::Byte14(_)))
            && items.iter().all(|it| matches!(it.version(), 3 | 4));
        if !layout_ok {
            return Err(Error::new(Kind::Unsupported, format!(
                "{name} compresses its points in a layout this reader does not know.")));
        }
        if (header.record_len as usize) < base_record_len(fmt)
            || vlr.items_size() != header.record_len as u64
        {
            return Err(corrupt(&name, &format!(
                "its point records do not match point format {fmt}")));
        }
        if !vlr.uses_variable_size_chunks() {
            return Err(not_copc(&name, "its LAZ chunks have a fixed size, where COPC \
                                        keeps one chunk per octree node"));
        }
        if !header.scale.iter().all(|s| s.is_finite() && *s != 0.0)
            || !header.offset.iter().all(|o| o.is_finite())
        {
            return Err(corrupt(&name, "its coordinate scale or offset is not a number"));
        }

        if info.root_hier_size == 0 || !info.root_hier_size.is_multiple_of(ENTRY_LEN as u64) {
            return Err(corrupt(&name, "the first page of its octree index has a wrong size"));
        }
        if info.root_hier_offset.checked_add(info.root_hier_size).is_none_or(|end| end > len) {
            return Err(truncated(&name, "the octree index"));
        }
        let (nodes, pages) = read_index(&name, &info, len, points_at + 8, header.point_count,
                                        &read)?;
        Ok(Self {
            name,
            path: path.to_path_buf(),
            file,
            len,
            header,
            info,
            items,
            nodes,
            pages,
            attributes: OnceLock::new(),
        })
    }

    /// The points the index counts, node by node.
    pub fn index_point_count(&self) -> u64 {
        self.nodes.iter().map(|n| n.point_count).sum()
    }

    /// What `decode` returns besides positions and classification (see
    /// `Attributes`): decided on first use, then kept.
    pub fn attributes(&self) -> Result<Attributes, Error> {
        self.attributes.get_or_init(|| self.probe()).clone()
    }

    fn probe(&self) -> Result<Attributes, Error> {
        let rgb = self.header.point_format() >= 7;
        let (mut top, mut lit, mut seen) = (0u16, false, 0u64);
        let mut failed = None;
        for (i, node) in self.nodes.iter().enumerate() {
            if seen >= PROBE_POINTS {
                break;
            }
            if node.point_count == 0 {
                continue;
            }
            let (mut t, mut l) = (0u16, false);
            let only = DecompressionSelection::base().decompress_intensity();
            let only = if rgb { only.decompress_rgb() } else { only };
            let done = self.each_record(i, only, |r| {
                l |= u16_at(r, 12) != 0;
                if rgb {
                    t = t.max(u16_at(r, RGB_AT)).max(u16_at(r, RGB_AT + 2))
                        .max(u16_at(r, RGB_AT + 4));
                }
            });
            // A damaged node says so when it is decoded; the probe reads on.
            match done {
                Ok(()) => {
                    top = top.max(t);
                    lit |= l;
                    seen += node.point_count;
                }
                Err(e) => {
                    failed.get_or_insert(e);
                }
            }
        }
        if let (0, Some(e)) = (seen, failed) {
            return Err(e);
        }
        Ok(Attributes { colors: rgb && top > 0, color_shift: if top > 255 { 8 } else { 0 },
                        intensity: lit })
    }

    /// Decode node `i` (an index into `nodes`), calling `f` with each point
    /// record in turn. Only the fields `only` names are decoded (with x, y
    /// and the returns, always); the layers of the others are skipped, and
    /// those fields of the record are left as they come.
    fn each_record(&self, i: usize, only: DecompressionSelection, mut f: impl FnMut(&[u8]))
        -> Result<(), Error> {
        let node = self.nodes[i];
        if node.point_count == 0 {
            return Ok(());
        }
        let label = key_label(node.key);
        let bad = |why: &str| Error::new(Kind::CorruptChunk, format!(
            "{} is damaged: the points of node {label} cannot be decoded ({why}).",
            self.name)).at(i);
        // Inside the file: `open` checked it against the file's length.
        let what = format!("the points of node {label}");
        let mut chunk = zeros(node.byte_size as usize)
            .ok_or_else(|| no_memory(&what, &self.name).at(i))?;
        read_at(&self.file, node.offset, &mut chunk).map_err(|e| match e.kind() {
            io::ErrorKind::UnexpectedEof => truncated(&self.name, &what).at(i),
            k => Error::new(Kind::Io(k), format!("{}: {e}", self.path.display())).at(i),
        })?;
        // A layered chunk: its first point whole, then its point count, the
        // size of each layer and the layers.
        let rec = self.header.record_len as usize;
        if chunk.len() < rec + 4 {
            return Err(bad("its data is too short"));
        }
        let count = u32_at(&chunk, rec) as u64;
        if count != node.point_count {
            return Err(bad(&format!("the index says {} points, the data {count}",
                                    node.point_count)));
        }
        let why = |e: io::Error| match e.kind() {
            io::ErrorKind::UnexpectedEof => "its data ends too soon".to_string(),
            _ => e.to_string(),
        };
        // laz-rs may panic on data no encoder made: that is a damaged node
        // too, not a reason to take the program down.
        let run = catch_unwind(AssertUnwindSafe(|| -> Result<(), String> {
            let mut dec = LayeredPointRecordDecompressor::new(Cursor::new(chunk.as_slice()));
            dec.set_fields_from(&self.items).map_err(|e| e.to_string())?;
            dec.set_selection(only);
            let mut buf = vec![0u8; rec];
            for _ in 0..node.point_count {
                dec.decompress_next(&mut buf).map_err(why)?;
                f(&buf);
            }
            Ok(())
        }));
        match run {
            Ok(Ok(())) => Ok(()),
            Ok(Err(e)) => Err(bad(&e)),
            Err(_) => Err(bad("the decoder failed")),
        }
    }

    /// Node `i` decoded, positions less `survey` (see the module notes).
    pub fn decode(&self, i: usize, survey: [f64; 3]) -> Result<Points, Error> {
        let a = self.attributes()?;
        self.decode_as(i, survey, a)
    }

    /// Nodes `which` decoded in parallel, in that order; the first that
    /// fails (in that order) is the error.
    pub fn decode_many(&self, which: &[usize], survey: [f64; 3]) -> Result<Vec<Points>, Error> {
        use rayon::prelude::*;
        let a = self.attributes()?;
        let out: Vec<Result<Points, Error>> =
            which.par_iter().map(|&i| self.decode_as(i, survey, a)).collect();
        out.into_iter().collect()
    }

    fn decode_as(&self, i: usize, survey: [f64; 3], a: Attributes) -> Result<Points, Error> {
        let node = self.nodes[i];
        let mut p = Points::with_room(node.point_count as usize, a).ok_or_else(|| {
            Error::new(Kind::Io(io::ErrorKind::OutOfMemory), format!(
                "Not enough memory to decode the {} points of node {} of {}.",
                node.point_count, key_label(node.key), self.name)).at(i)
        })?;
        let [sx, sy, sz] = self.header.scale;
        let [ox, oy, oz] = self.header.offset;
        let [vx, vy, vz] = survey;
        let shift = a.color_shift;
        let color = |v: u16| if shift == 8 { (v >> 8) as u8 } else { v.min(255) as u8 };
        let Points { positions, colors, intensity, classification } = &mut p;
        // GPS time, scan angle, user data, point source, NIR and extra bytes
        // are never read: their layers are skipped, not decoded.
        let only = DecompressionSelection::base().decompress_z().decompress_classification();
        let only = if a.intensity { only.decompress_intensity() } else { only };
        let only = if a.colors { only.decompress_rgb() } else { only };
        self.each_record(i, only, |r| {
            // read_las's `ints * scale + offset`, then load_point_cloud's
            // `- offset`: in f64, in that order, then float32.
            positions.extend_from_slice(&[
                (i32_at(r, 0) as f64 * sx + ox - vx) as f32,
                (i32_at(r, 4) as f64 * sy + oy - vy) as f32,
                (i32_at(r, 8) as f64 * sz + oz - vz) as f32,
            ]);
            classification.push(r[16]);
            if let Some(v) = intensity.as_mut() {
                v.push(u16_at(r, 12) as f32 / 65535.0);
            }
            if let Some(c) = colors.as_mut() {
                c.extend_from_slice(&[color(u16_at(r, RGB_AT)), color(u16_at(r, RGB_AT + 2)),
                                      color(u16_at(r, RGB_AT + 4))]);
            }
        })?;
        Ok(p)
    }
}

/// ``read(at, n, what)``: `n` bytes from `at`, or the error that names
/// `what` as cut short.
type ReadFn<'a> = dyn Fn(u64, usize, &str) -> Result<Vec<u8>, Error> + 'a;

/// Every node of the index, following the links to further pages, sorted
/// by key. A node listed twice keeps its first listing with points.
fn read_index(
    name: &str,
    info: &CopcInfo,
    len: u64,
    data_start: u64,
    total: u64,
    read: &ReadFn<'_>,
) -> Result<(Vec<Node>, usize), Error> {
    let mut queue = VecDeque::from([(info.root_hier_offset, info.root_hier_size)]);
    let mut seen_pages = HashSet::new();
    let mut by_key: HashMap<[i32; 4], usize> = HashMap::new();
    let mut nodes: Vec<Node> = Vec::new();
    let mut page_bytes = 0u64;
    while let Some((at, size)) = queue.pop_front() {
        if !seen_pages.insert(at) {
            return Err(corrupt(name, "its octree index links one page twice"));
        }
        // Pages that do not overlap fit in the file.
        page_bytes += size;
        if page_bytes > len {
            return Err(corrupt(name, "the pages of its octree index overlap"));
        }
        let page = read(at, size as usize, "a page of the octree index")?;
        for e in page.as_chunks::<ENTRY_LEN>().0 {
            let key = [i32_at(e, 0), i32_at(e, 4), i32_at(e, 8), i32_at(e, 12)];
            let (offset, byte_size, count) = (u64_at(e, 16), i32_at(e, 24), i32_at(e, 28));
            let label = key_label(key);
            if !key_ok(key) {
                return Err(corrupt(name, &format!(
                    "its octree index lists an impossible node, {label}")));
            }
            let ends_in_file =
                |n: i32| offset.checked_add(n as u64).is_some_and(|end| end <= len);
            let node = match count {
                -1 => {
                    if byte_size <= 0 || !(byte_size as usize).is_multiple_of(ENTRY_LEN) {
                        return Err(corrupt(name, &format!(
                            "the octree index page of node {label} has a wrong size")));
                    }
                    if !ends_in_file(byte_size) {
                        return Err(truncated(name, "a page of the octree index"));
                    }
                    queue.push_back((offset, byte_size as u64));
                    continue;
                }
                0 => Node { key, offset: 0, byte_size: 0, point_count: 0 },
                c if c > 0 => {
                    if c as u64 > total {
                        return Err(corrupt(name, &format!(
                            "node {label} claims more points than the whole file")));
                    }
                    if byte_size <= 0 || offset < data_start {
                        return Err(corrupt(name, &format!(
                            "the octree index misplaces the points of node {label}")));
                    }
                    if !ends_in_file(byte_size) {
                        return Err(truncated(name, &format!("the points of node {label}")));
                    }
                    Node { key, offset, byte_size: byte_size as u64, point_count: c as u64 }
                }
                _ => {
                    return Err(corrupt(name, &format!(
                        "node {label} has a negative point count")));
                }
            };
            match by_key.get(&key) {
                None => {
                    by_key.insert(key, nodes.len());
                    nodes.push(node);
                }
                Some(&i) if nodes[i].point_count == 0 => nodes[i] = node,
                Some(_) => {}
            }
        }
    }
    nodes.sort_unstable_by_key(|n| n.key);
    Ok((nodes, seen_pages.len()))
}

// ---- Python ---------------------------------------------------------------

pyo3::create_exception!(
    ingetrazo_core,
    CopcError,
    PyValueError,
    "A COPC file that cannot be read. ``str()`` is a sentence for the user; \
     ``kind`` says what is wrong (``not_copc``, ``unsupported``, ``truncated``, \
     ``corrupt``, ``corrupt_chunk``) and ``node`` which node, as an index into \
     ``CopcReader.hierarchy()`` (None when it is not one node's)."
);

fn py_err(py: Python<'_>, e: Error) -> PyErr {
    match e.kind {
        Kind::Io(io::ErrorKind::OutOfMemory) => return PyMemoryError::new_err(e.message),
        Kind::Io(k) => return io::Error::new(k, e.message).into(),
        _ => {}
    }
    let err = CopcError::new_err(e.message);
    let v = err.value(py);
    // An exception instance takes attributes; were it to refuse, the
    // message still says it all.
    let _ = v.setattr("kind", e.kind.name());
    let _ = v.setattr("node", e.node);
    err
}

/// A COPC point cloud (``.copc.laz``), open: ``CopcReader(path)`` reads its
/// header and whole octree index, and its nodes are decoded on demand.
/// Raises :class:`CopcError` (a ``ValueError``) for a file that is not COPC
/// or is damaged, ``OSError`` for one the system cannot read. Every method
/// lets go of the interpreter while it reads, and one reader serves any
/// number of threads at once.
#[pyclass(frozen, module = "ingetrazo_core")]
pub struct CopcReader {
    inner: Reader,
}

fn survey_of(o: Option<(f64, f64, f64)>) -> [f64; 3] {
    o.map_or([0.0; 3], |(x, y, z)| [x, y, z])
}

fn points_tuple<'py>(py: Python<'py>, p: Points) -> PyResult<Bound<'py, PyTuple>> {
    let none = || py.None().into_bound(py);
    let pos = crate::flat3(py, p.positions)?.into_any();
    let col = match p.colors {
        Some(c) => crate::flat3(py, c)?.into_any(),
        None => none(),
    };
    let int = match p.intensity {
        Some(v) => PyArray1::from_vec(py, v).into_any(),
        None => none(),
    };
    let cls = PyArray1::from_vec(py, p.classification).into_any();
    PyTuple::new(py, [pos, col, int, cls])
}

impl CopcReader {
    fn index(&self, node: i64) -> PyResult<usize> {
        let n = self.inner.nodes.len();
        usize::try_from(node).ok().filter(|&i| i < n).ok_or_else(|| {
            PyIndexError::new_err(format!("node {node} is not one of the {n} of the index"))
        })
    }
}

#[pymethods]
impl CopcReader {
    #[new]
    fn new(py: Python<'_>, path: PathBuf) -> PyResult<Self> {
        py.detach(|| Reader::open(&path)).map(|inner| Self { inner }).map_err(|e| py_err(py, e))
    }

    /// The path it was opened with.
    #[getter]
    fn path(&self) -> PathBuf {
        self.inner.path.clone()
    }

    /// The header and COPC info, a dict: ``version`` ("1.4"),
    /// ``point_count`` (the header's),
    /// ``point_format`` (6, 7 or 8), ``point_record_length``,
    /// ``extra_bytes``, ``has_rgb``, ``has_nir``, ``scale``, ``offset``,
    /// ``min``, ``max`` (x, y, z tuples, file coordinates), ``center``,
    /// ``halfsize``, ``spacing`` (the octree's root cube and point spacing),
    /// ``root_hier_offset``, ``root_hier_size``, ``gpstime_range`` ((min,
    /// max) or None when unset), ``node_count``, ``hierarchy_pages``,
    /// ``hierarchy_point_count`` (the points the index counts),
    /// ``file_size``, ``system_identifier``, ``generating_software``.
    #[getter]
    fn info<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (r, h, c) = (&self.inner, &self.inner.header, &self.inner.info);
        let fmt = h.point_format();
        let d = PyDict::new(py);
        d.set_item("version", format!("{}.{}", h.version.0, h.version.1))?;
        d.set_item("point_count", h.point_count)?;
        d.set_item("point_format", fmt)?;
        d.set_item("point_record_length", h.record_len)?;
        d.set_item("extra_bytes", h.record_len as usize - base_record_len(fmt))?;
        d.set_item("has_rgb", fmt >= 7)?;
        d.set_item("has_nir", fmt == 8)?;
        let t3 = |v: [f64; 3]| (v[0], v[1], v[2]);
        d.set_item("scale", t3(h.scale))?;
        d.set_item("offset", t3(h.offset))?;
        d.set_item("min", t3(h.min))?;
        d.set_item("max", t3(h.max))?;
        d.set_item("center", t3(c.center))?;
        d.set_item("halfsize", c.halfsize)?;
        d.set_item("spacing", c.spacing)?;
        d.set_item("root_hier_offset", c.root_hier_offset)?;
        d.set_item("root_hier_size", c.root_hier_size)?;
        d.set_item("gpstime_range", c.gpstime_range())?;
        d.set_item("node_count", r.nodes.len())?;
        d.set_item("hierarchy_pages", r.pages)?;
        d.set_item("hierarchy_point_count", r.index_point_count())?;
        d.set_item("file_size", r.len)?;
        d.set_item("system_identifier", &h.system_identifier)?;
        d.set_item("generating_software", &h.generating_software)?;
        Ok(d)
    }

    /// The nodes of the index (those of no points included).
    fn __len__(&self) -> usize {
        self.inner.nodes.len()
    }

    /// The whole octree index, one row a node sorted by key: ``(keys (M,4)
    /// int32 (level, x, y, z), offsets (M,) int64, byte_sizes (M,) int64,
    /// point_counts (M,) int64)``. A node's index here is what
    /// ``decode`` takes. Nodes of no points are listed (count 0, offset and
    /// size 0) so that every node with points has all its parents; the
    /// index's links to further pages are followed, not listed.
    #[allow(clippy::type_complexity)]
    fn hierarchy<'py>(&self, py: Python<'py>) -> PyResult<(
        Bound<'py, PyArray2<i32>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>,
        Bound<'py, PyArray1<i64>>)> {
        let nodes = &self.inner.nodes;
        let keys: Vec<i32> = nodes.iter().flat_map(|n| n.key).collect();
        let col = |f: fn(&Node) -> u64| -> Vec<i64> { nodes.iter().map(|n| f(n) as i64).collect() };
        Ok((PyArray1::from_vec(py, keys).reshape([nodes.len(), 4])?,
            PyArray1::from_vec(py, col(|n| n.offset)),
            PyArray1::from_vec(py, col(|n| n.byte_size)),
            PyArray1::from_vec(py, col(|n| n.point_count))))
    }

    /// What ``decode`` returns besides positions and classification,
    /// decided once for the whole file from its coarsest nodes: ``{"colors":
    /// bool, "color_bits": 16 | 8 | None, "intensity": bool}``. ``colors``:
    /// the format has RGB and it is not all black; ``color_bits``: 16 when
    /// the file's colours are 16-bit (``>> 8`` to uint8), 8 when it keeps
    /// 8-bit values in its 16-bit fields, None without RGB; ``intensity``:
    /// it is not all zero (``georef.pointcloud.read_las``'s rules, applied
    /// file-wide so that every node of a file looks alike).
    fn point_attributes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let a = py.detach(|| self.inner.attributes()).map_err(|e| py_err(py, e))?;
        let d = PyDict::new(py);
        d.set_item("colors", a.colors)?;
        let bits = (self.inner.header.point_format() >= 7)
            .then_some(if a.color_shift == 8 { 16 } else { 8 });
        d.set_item("color_bits", bits)?;
        d.set_item("intensity", a.intensity)?;
        Ok(d)
    }

    /// Node ``node`` (an index into ``hierarchy()``) decoded: ``(positions
    /// (N,3) float32, colors (N,3) uint8 or None, intensity (N,) float32 in
    /// 0..1 or None, classification (N,) uint8)``. Positions are ``raw *
    /// scale + offset - survey_offset``, worked in float64 and only then
    /// float32 (``survey_offset``: (x, y, z) in metres, default 0).
    #[pyo3(signature = (node, survey_offset=None))]
    fn decode<'py>(&self, py: Python<'py>, node: i64,
                   survey_offset: Option<(f64, f64, f64)>) -> PyResult<Bound<'py, PyTuple>> {
        let i = self.index(node)?;
        let survey = survey_of(survey_offset);
        let p = py.detach(|| self.inner.decode(i, survey)).map_err(|e| py_err(py, e))?;
        points_tuple(py, p)
    }

    /// ``decode`` for each of ``nodes`` in parallel: a list of its tuples, in
    /// the order asked (a node asked twice comes twice). If any node fails,
    /// the first of them in that order raises, with its index as ``node``.
    #[pyo3(signature = (nodes, survey_offset=None))]
    fn decode_many<'py>(&self, py: Python<'py>, nodes: Vec<i64>,
                        survey_offset: Option<(f64, f64, f64)>) -> PyResult<Bound<'py, PyList>> {
        let which = nodes.iter().map(|&n| self.index(n)).collect::<PyResult<Vec<usize>>>()?;
        let survey = survey_of(survey_offset);
        let all = py.detach(|| self.inner.decode_many(&which, survey))
            .map_err(|e| py_err(py, e))?;
        let out = PyList::empty(py);
        for p in all {
            out.append(points_tuple(py, p)?)?;
        }
        Ok(out)
    }

    fn __repr__(&self) -> String {
        let r = &self.inner;
        format!("<CopcReader {:?}: {} points, format {}, {} nodes>", r.name,
                r.header.point_count, r.header.point_format(), r.nodes.len())
    }
}

/// Add this family's names here (the class, its error, the test writer).
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CopcReader>()?;
    m.add("CopcError", m.py().get_type::<CopcError>())?;
    crate::copc_fixture::register(m)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::copc_fixture::{self as fx, Point, Spec};
    use std::sync::Arc;

    /// A file in the temp folder, removed when dropped (after the reader
    /// that has it open: declare it first).
    struct Tmp(PathBuf);

    impl Drop for Tmp {
        fn drop(&mut self) {
            let _ = std::fs::remove_file(&self.0);
        }
    }

    fn tmp(name: &str, bytes: &[u8]) -> Tmp {
        let p = std::env::temp_dir()
            .join(format!("ingetrazo-copc-{}-{name}.copc.laz", std::process::id()));
        std::fs::write(&p, bytes).unwrap();
        Tmp(p)
    }

    /// xorshift64*: the same numbers everywhere, without a crate.
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
        }

        fn unit(&mut self) -> f64 {
            (self.next() >> 11) as f64 / (1u64 << 53) as f64
        }

        fn below(&mut self, n: u64) -> u64 {
            self.next() % n
        }
    }

    /// `n` random points in a box of `size` at `origin`, on levels 0 to
    /// `levels`, every attribute random.
    fn cloud(n: usize, seed: u64, origin: [f64; 3], size: f64, levels: i32) -> Vec<Point> {
        let mut r = Rng(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1);
        (0..n).map(|i| Point {
            xyz: [origin[0] + r.unit() * size, origin[1] + r.unit() * size,
                  origin[2] + r.unit() * size * 0.25],
            level: r.below(levels as u64 + 1) as i32,
            intensity: r.below(65536) as u16,
            classification: r.below(20) as u8,
            rgb: [r.below(65536) as u16, r.below(65536) as u16, r.below(65536) as u16],
            nir: r.below(65536) as u16,
            gps_time: 3.0e8 + i as f64 * 1e-3,
        }).collect()
    }

    /// What node `w` must decode to, from the input points, with the
    /// reader's arithmetic written out once more.
    fn expected(spec: &Spec, pts: &[Point], w: &fx::WrittenNode, survey: [f64; 3],
                a: Attributes) -> Points {
        let mut p = Points {
            colors: a.colors.then(Vec::new),
            intensity: a.intensity.then(Vec::new),
            ..Points::default()
        };
        for &i in &w.points {
            let q = &pts[i];
            p.positions.extend((0..3).map(|k| {
                let raw = ((q.xyz[k] - spec.offset[k]) / spec.scale[k]).round() as i32;
                (raw as f64 * spec.scale[k] + spec.offset[k] - survey[k]) as f32
            }));
            p.classification.push(q.classification);
            if let Some(v) = p.intensity.as_mut() {
                v.push(q.intensity as f32 / 65535.0);
            }
            if let Some(c) = p.colors.as_mut() {
                c.extend(q.rgb.map(|v| if a.color_shift == 8 { (v >> 8) as u8 } else { v as u8 }));
            }
        }
        p
    }

    fn open(f: &Tmp) -> Reader {
        Reader::open(&f.0).unwrap()
    }

    fn refused(name: &str, bytes: &[u8]) -> Error {
        let f = tmp(name, bytes);
        Reader::open(&f.0).err().expect("the file must be refused")
    }

    #[test]
    fn reads_the_header_and_every_page_of_the_index() {
        let pts = cloud(3000, 1, [10.0, 20.0, 30.0], 50.0, 3);
        let spec = Spec { page_levels: vec![1, 2], ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("index", &w.bytes);
        let r = open(&f);
        assert_eq!((r.header.point_count, r.header.point_format(), r.header.version),
                   (3000, 6, (1, 4)));
        assert_eq!(r.info, w.info);
        assert_eq!(r.info.gpstime_range(), Some((pts[0].gps_time, pts[2999].gps_time)));
        // The root page, one for each node of level 1 and one inside those
        // for each node of level 2.
        assert_eq!(r.pages, w.pages);
        let level2 = w.nodes.iter().filter(|n| n.key[0] == 2).count();
        assert_eq!(r.pages, 1 + 8 + level2);
        let got: Vec<_> =
            r.nodes.iter().map(|n| (n.key, n.offset, n.byte_size, n.point_count)).collect();
        let want: Vec<_> = w.nodes.iter()
            .map(|n| (n.key, n.offset, n.byte_size, n.points.len() as u64)).collect();
        assert_eq!(got, want);
        assert_eq!(r.index_point_count(), 3000);
        assert_eq!(r.nodes.iter().map(|n| n.key[0]).max(), Some(3));
    }

    #[test]
    fn decodes_point_formats_6_7_and_8() {
        for (fmt, extra) in [(6u8, 0u16), (7, 0), (8, 0), (6, 5), (7, 2), (8, 3)] {
            let pts = cloud(2000, 7 + fmt as u64 + extra as u64, [0.0; 3], 20.0, 2);
            let spec = Spec { point_format: fmt, extra_bytes: extra, page_levels: vec![2],
                              ..Spec::default() };
            let w = fx::write(&spec, &pts).unwrap();
            let f = tmp(&format!("fmt{fmt}-{extra}"), &w.bytes);
            let r = open(&f);
            assert_eq!(r.header.point_format(), fmt);
            assert_eq!(r.header.record_len as usize, base_record_len(fmt) + extra as usize);
            let a = r.attributes().unwrap();
            assert_eq!(a, Attributes { colors: fmt >= 7, color_shift: if fmt >= 7 { 8 } else { 0 },
                                       intensity: true });
            for (i, n) in w.nodes.iter().enumerate() {
                assert_eq!(r.decode(i, [0.0; 3]).unwrap(), expected(&spec, &pts, n, [0.0; 3], a),
                           "format {fmt}, node {:?}", n.key);
            }
        }
    }

    #[test]
    fn colours_and_intensity_are_decided_for_the_whole_file() {
        // 8-bit colours kept in the 16-bit fields: taken as they are.
        let mut pts = cloud(1500, 3, [0.0; 3], 10.0, 2);
        for p in &mut pts {
            p.rgb = p.rgb.map(|c| c & 0xFF);
        }
        let spec = Spec { point_format: 7, ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("rgb8", &w.bytes);
        let r = open(&f);
        let a = r.attributes().unwrap();
        assert_eq!(a, Attributes { colors: true, color_shift: 0, intensity: true });
        for (i, n) in w.nodes.iter().enumerate() {
            assert_eq!(r.decode(i, [0.0; 3]).unwrap(), expected(&spec, &pts, n, [0.0; 3], a));
        }

        // A 16-bit file whose deepest nodes are all nearly black: they stay
        // black (>> 8), not read as 8-bit and made bright.
        let mut pts = cloud(1500, 4, [0.0; 3], 10.0, 2);
        for p in &mut pts {
            p.rgb = p.rgb.map(|c| if p.level == 2 { c & 0xFF } else { c | 0x100 });
        }
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("rgb16-dark", &w.bytes);
        let r = open(&f);
        assert_eq!(r.attributes().unwrap().color_shift, 8);
        let deep = w.nodes.iter().position(|n| n.key[0] == 2 && !n.points.is_empty()).unwrap();
        let p = r.decode(deep, [0.0; 3]).unwrap();
        assert!(p.colors.unwrap().iter().all(|&c| c == 0));

        // All black, no intensity: neither comes back.
        let mut pts = cloud(500, 5, [0.0; 3], 10.0, 1);
        for p in &mut pts {
            p.rgb = [0; 3];
            p.intensity = 0;
        }
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("rgb-none", &w.bytes);
        let r = open(&f);
        assert_eq!(r.attributes().unwrap(),
                   Attributes { colors: false, color_shift: 0, intensity: false });
        let i = w.nodes.iter().position(|n| !n.points.is_empty()).unwrap();
        let p = r.decode(i, [0.0; 3]).unwrap();
        assert_eq!((p.colors, p.intensity), (None, None));
        assert_eq!(p.classification.len(), w.nodes[i].points.len());
    }

    #[test]
    fn nodes_of_no_points_are_listed_and_decode_empty() {
        // Every point at level 2: the root and the level-1 nodes hold none,
        // and one more node is listed empty at level 3.
        let mut pts = cloud(800, 9, [0.0; 3], 10.0, 2);
        for p in &mut pts {
            p.level = 2;
        }
        let spec = Spec { point_format: 7, empty_nodes: vec![[3, 7, 7, 7]], page_levels: vec![1],
                          ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("empty", &w.bytes);
        let r = open(&f);
        assert_eq!(r.nodes[0], Node { key: [0; 4], offset: 0, byte_size: 0, point_count: 0 });
        let deep = r.nodes.iter().position(|n| n.key == [3, 7, 7, 7]).unwrap();
        assert_eq!(r.nodes[deep].point_count, 0);
        for i in [0, deep] {
            let p = r.decode(i, [0.0; 3]).unwrap();
            assert!(p.positions.is_empty() && p.classification.is_empty());
            assert_eq!(p.colors, Some(vec![]));
        }
        assert_eq!(r.decode_many(&[0, deep, 0], [0.0; 3]).unwrap().len(), 3);
        // The probe looked past them.
        assert_eq!(r.attributes().unwrap(),
                   Attributes { colors: true, color_shift: 8, intensity: true });
    }

    #[test]
    fn parallel_decoding_equals_sequential() {
        let pts = cloud(20_000, 11, [100.0, 200.0, 0.0], 80.0, 3);
        let spec = Spec { point_format: 8, page_levels: vec![2], ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("parallel", &w.bytes);
        let r = open(&f);
        let survey = [100.0, 200.0, 0.0];
        let all: Vec<usize> = (0..r.nodes.len()).rev().chain([3, 3, 0]).collect();
        let one: Vec<Points> = all.iter().map(|&i| r.decode(i, survey).unwrap()).collect();
        assert_eq!(r.decode_many(&all, survey).unwrap(), one);
        let a = r.attributes().unwrap();
        for (k, &i) in all.iter().enumerate() {
            assert_eq!(one[k], expected(&spec, &pts, &w.nodes[i], survey, a));
        }

        // One reader, eight threads at once.
        let (r, one, all) = (Arc::new(r), Arc::new(one), Arc::new(all));
        let threads: Vec<_> = (0..8).map(|t| {
            let (r, one, all) = (r.clone(), one.clone(), all.clone());
            std::thread::spawn(move || {
                for (k, &i) in all.iter().enumerate().skip(t) {
                    assert_eq!(r.decode(i, survey).unwrap(), one[k]);
                }
                assert_eq!(r.decode_many(&all, survey).unwrap(), *one);
            })
        }).collect();
        for t in threads {
            t.join().unwrap();
        }
    }

    #[test]
    fn survey_offset_keeps_utm_coordinates_to_a_tenth_of_a_millimetre() {
        // A scan in UTM, half a million and four and a half million metres
        // out, at millimetre scale; the header's offset a round number.
        let pts = cloud(5000, 13, [512_345.0, 4_512_345.0, 812.0], 250.0, 3);
        let spec = Spec { scale: [0.001; 3], offset: [500_000.0, 4_500_000.0, 0.0],
                          ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let f = tmp("utm", &w.bytes);
        let r = open(&f);
        let survey = [512_000.0, 4_512_000.0, 800.0];
        let (mut worst, mut naive) = (0.0f64, 0.0f64);
        for (i, n) in w.nodes.iter().enumerate() {
            let p = r.decode(i, survey).unwrap();
            for (j, &k) in n.points.iter().enumerate() {
                for (a, &got) in p.positions[3 * j..3 * j + 3].iter().enumerate() {
                    let (s, o, v) = (spec.scale[a], spec.offset[a], survey[a]);
                    let raw = ((pts[k].xyz[a] - o) / s).round();
                    let exact = raw * s + o - v;
                    worst = worst.max((got as f64 - exact).abs());
                    // float32 first and the offset after: what the rule forbids.
                    let early = (raw * s + o) as f32 as f64;
                    naive = naive.max((early - v - exact).abs());
                }
            }
        }
        assert!(worst < 1e-4, "{worst} m off");
        assert!(naive > 0.01, "the test must tell the two apart ({naive} m)");
    }

    #[test]
    fn damaged_chunks_are_errors_of_their_node() {
        let pts = cloud(4000, 17, [0.0; 3], 30.0, 2);
        let spec = Spec { point_format: 7, ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let rec = base_record_len(7);
        let i = w.nodes.iter().position(|n| n.points.len() > 50).unwrap();
        let (at, end) = (w.nodes[i].offset as usize,
                         (w.nodes[i].offset + w.nodes[i].byte_size) as usize);
        let mut noise = Rng(99);
        type Damage = Box<dyn Fn(&mut [u8])>;
        let damages: [(&str, Damage); 3] = [
            // Its own point count says otherwise than the index.
            ("count", Box::new(move |b: &mut [u8]| b[at + rec] ^= 1)),
            // Its layer sizes run past its end.
            ("sizes", Box::new(move |b: &mut [u8]| b[at + rec + 4..at + rec + 12].fill(0xFF))),
            // Noise over everything after its first point and count.
            ("noise", {
                let bytes: Vec<u8> = (at + rec + 4..end).map(|_| noise.next() as u8).collect();
                Box::new(move |b: &mut [u8]| b[at + rec + 4..end].copy_from_slice(&bytes))
            }),
        ];
        for (name, damage) in damages {
            let mut b = w.bytes.clone();
            damage(&mut b);
            let f = tmp(&format!("damaged-{name}"), &b);
            let r = open(&f);
            let e = r.decode(i, [0.0; 3]).unwrap_err();
            assert_eq!((e.kind, e.node), (Kind::CorruptChunk, Some(i)), "{name}: {e}");
            assert!(e.message.contains(&key_label(w.nodes[i].key)), "{}", e.message);
            let e = r.decode_many(&[0, 1, i, 2], [0.0; 3]).unwrap_err();
            assert_eq!(e.node, Some(i));
            // The others still decode, and the probe read past the damage.
            let a = r.attributes().unwrap();
            assert_eq!(a, Attributes { colors: true, color_shift: 8, intensity: true });
            for (j, n) in w.nodes.iter().enumerate().filter(|&(j, _)| j != i) {
                assert_eq!(r.decode(j, [0.0; 3]).unwrap(), expected(&spec, &pts, n, [0.0; 3], a));
            }
        }
    }

    #[test]
    fn noise_in_a_chunk_never_takes_the_program_down() {
        let pts = cloud(3000, 19, [0.0; 3], 30.0, 1);
        let spec = Spec { point_format: 8, extra_bytes: 2, ..Spec::default() };
        let w = fx::write(&spec, &pts).unwrap();
        let rec = base_record_len(8) + 2;
        let i = w.nodes.iter().position(|n| n.points.len() > 100).unwrap();
        let n = &w.nodes[i];
        let count_at = n.offset + rec as u64;
        let mut g = Rng(23);
        let (mut ok, mut failed) = (0, 0);
        for round in 0..150 {
            let mut b = w.bytes.clone();
            for _ in 0..1 + round % 6 {
                let at = n.offset + g.below(n.byte_size);
                if !(count_at..count_at + 4).contains(&at) {
                    b[at as usize] = g.next() as u8;
                }
            }
            let f = tmp(&format!("noise{round}"), &b);
            let r = open(&f);
            match r.decode(i, [0.0; 3]) {
                Ok(p) => {
                    assert_eq!(p.classification.len(), n.points.len());
                    ok += 1;
                }
                Err(e) => {
                    assert_eq!((e.kind, e.node), (Kind::CorruptChunk, Some(i)), "{e}");
                    failed += 1;
                }
            }
        }
        // Most noise breaks the layers' framing; some only changes values.
        assert!(ok > 0 && failed > 0, "{ok} decoded, {failed} refused");
    }

    #[test]
    fn truncated_files_say_so() {
        let pts = cloud(2000, 29, [0.0; 3], 30.0, 2);
        let w = fx::write(&Spec::default(), &pts).unwrap();
        let root = w.info.root_hier_offset as usize;
        for (name, cut) in [("header", 300), ("index", root + 40), ("points", w.bytes.len() / 2)] {
            let e = refused(&format!("cut-{name}"), &w.bytes[..cut]);
            assert_eq!(e.kind, Kind::Truncated, "{name}: {e}");
        }
        // An index entry that sends a node's points past the end.
        let mut b = w.bytes.clone();
        let e = (0..).map(|k| root + ENTRY_LEN * k).find(|&e| i32_at(&b, e + 28) > 0).unwrap();
        b[e + 24..e + 28].copy_from_slice(&i32::MAX.to_le_bytes());
        let err = refused("cut-node", &b);
        assert_eq!(err.kind, Kind::Truncated);
        assert!(err.message.contains("the points of node"), "{}", err.message);

        // A file cut after it was opened: that node's read says so.
        let f = tmp("cut-later", &w.bytes);
        let r = open(&f);
        let last = (0..r.nodes.len()).max_by_key(|&i| r.nodes[i].offset).unwrap();
        r.attributes().unwrap();
        std::fs::OpenOptions::new().write(true).open(&f.0).unwrap()
            .set_len(r.nodes[last].offset + 10).unwrap();
        let e = r.decode_many(&[0, last], [0.0; 3]).unwrap_err();
        assert_eq!((e.kind, e.node), (Kind::Truncated, Some(last)), "{e}");
    }

    #[test]
    fn other_files_are_not_copc() {
        let pts = cloud(500, 31, [0.0; 3], 10.0, 1);
        let w = fx::write(&Spec::default(), &pts).unwrap();
        assert_eq!(refused("zip", b"PK\x03\x04 not a point cloud").kind, Kind::NotCopc);
        assert_eq!(refused("nothing", b"").kind, Kind::NotCopc);
        // A plain LAS 1.2 file.
        let mut las = vec![0u8; 227];
        las[..4].copy_from_slice(b"LASF");
        (las[24], las[25]) = (1, 2);
        let e = refused("las12", &las);
        assert_eq!(e.kind, Kind::NotCopc);
        assert!(e.message.contains("LAS 1.2"), "{}", e.message);
        // A LAS 1.4 LAZ file whose first VLR is not the COPC info.
        let mut b = w.bytes.clone();
        b[HEADER_LEN + 2..HEADER_LEN + 6].copy_from_slice(b"nope");
        let e = refused("plain-laz", &b);
        assert_eq!(e.kind, Kind::NotCopc);
        assert!(e.message.contains("no COPC info"), "{}", e.message);
        // Its points not compressed.
        let mut b = w.bytes.clone();
        b[104] &= 0x7F;
        assert_eq!(refused("uncompressed", &b).kind, Kind::NotCopc);
        // A point format COPC does not use.
        let mut b = w.bytes.clone();
        b[104] = 0x83;
        let e = refused("format3", &b);
        assert_eq!(e.kind, Kind::Unsupported);
        assert!(e.message.contains("point format 3"), "{}", e.message);
        // A file that is not there.
        let gone = std::env::temp_dir().join("ingetrazo-copc-no-such-file.copc.laz");
        assert_eq!(Reader::open(&gone).err().unwrap().kind, Kind::Io(io::ErrorKind::NotFound));
    }

    #[test]
    fn damaged_indexes_are_refused() {
        let pts = cloud(1500, 37, [0.0; 3], 10.0, 2);
        let w = fx::write(&Spec { page_levels: vec![1], ..Spec::default() }, &pts).unwrap();
        let root = w.info.root_hier_offset as usize;
        let entries: Vec<usize> =
            (0..w.info.root_hier_size as usize / ENTRY_LEN).map(|k| root + ENTRY_LEN * k).collect();
        let link = *entries.iter().find(|&&e| i32_at(&w.bytes, e + 28) == -1).unwrap();
        let node = entries[0];
        let patched = |at: usize, v: &[u8]| {
            let mut b = w.bytes.clone();
            b[at..at + v.len()].copy_from_slice(v);
            b
        };
        let cases: [(&str, Vec<u8>, &str); 5] = [
            ("loop", patched(link + 16, &(root as u64).to_le_bytes()), "links one page twice"),
            ("key", patched(node + 4, &5i32.to_le_bytes()), "impossible node"),
            ("count", patched(node + 28, &(-7i32).to_le_bytes()), "negative point count"),
            ("too-many", patched(node + 28, &1_000_000i32.to_le_bytes()), "more points"),
            ("root-size", patched(HEADER_LEN + VLR_HEADER_LEN + 48, &33u64.to_le_bytes()),
             "wrong size"),
        ];
        for (name, b, says) in cases {
            let e = refused(&format!("index-{name}"), &b);
            assert_eq!(e.kind, Kind::Corrupt, "{name}: {e}");
            assert!(e.message.contains(says), "{name}: {e}");
        }
    }
}
