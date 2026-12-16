// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! .skp reading through the Rust port of OpenSKP (MIT, pinned by git tag).
//!
//! `skp_read` parses a file with the GIL released and hands back the SAME
//! model the Python OpenSKP builds: instances of `openskp.model`'s own
//! classes (`SkpModel`, `Definition`, `Face`…), filled field by field, so
//! `formats.skp_openskp` adapts it with the code it already runs on the
//! Python parse. Where the two ports spell a field differently, it is
//! converted here to the Python spelling, after the fixes IngeTrazo applies
//! to the Python parse (`formats.openskp_compat`): face and edge tags come
//! as names, a default tag as "".
//!
//! The module never decides anything about the import: on an error it
//! raises, and the caller falls back to the Python reader.

use std::collections::BTreeMap;
use std::time::Instant;

use openskp::model::{
    ArcCurve, AttributeValue, ConstructionLine, ConstructionPoint, Definition, Dimension, Edge,
    Face, Instance, Layer, Material, OrderedAttributeDictList, Page, ParsedAttrDictionaries,
    ParsedAttribute, SectionPlane, SkpModel, Style, TextEntity, ViewCamera,
};
use openskp::ParseOptions;
use pyo3::exceptions::PyRuntimeError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};

/// The tag names a file uses for its default tag (`openskp_compat._DEFAULT_TAGS`).
const DEFAULT_TAGS: [&str; 3] = ["Layer0", "Layer 0", "Untagged"];

struct Classes<'py> {
    new: Bound<'py, PyAny>,
    vertex: Bound<'py, PyAny>,
    edge: Bound<'py, PyAny>,
    face: Bound<'py, PyAny>,
    layer: Bound<'py, PyAny>,
    texture: Bound<'py, PyAny>,
    material: Bound<'py, PyAny>,
    instance: Bound<'py, PyAny>,
    section: Bound<'py, PyAny>,
    text: Bound<'py, PyAny>,
    dimension: Bound<'py, PyAny>,
    page: Bound<'py, PyAny>,
    camera: Bound<'py, PyAny>,
    cline: Bound<'py, PyAny>,
    cpoint: Bound<'py, PyAny>,
    arc: Bound<'py, PyAny>,
    style: Bound<'py, PyAny>,
    style_item: Bound<'py, PyAny>,
    definition: Bound<'py, PyAny>,
    model: Bound<'py, PyAny>,
}

impl<'py> Classes<'py> {
    fn load(py: Python<'py>, module: &Bound<'py, PyAny>) -> PyResult<Self> {
        let g = |n: &str| module.getattr(n);
        Ok(Self {
            new: py.import("builtins")?.getattr("object")?.getattr("__new__")?,
            vertex: g("Vertex")?,
            edge: g("Edge")?,
            face: g("Face")?,
            layer: g("Layer")?,
            texture: g("Texture")?,
            material: g("Material")?,
            instance: g("Instance")?,
            section: g("SectionPlane")?,
            text: g("TextEntity")?,
            dimension: g("Dimension")?,
            page: g("Page")?,
            camera: g("ViewCamera")?,
            cline: g("ConstructionLine")?,
            cpoint: g("ConstructionPoint")?,
            arc: g("ArcCurve")?,
            style: g("Style")?,
            style_item: g("StyleItem")?,
            definition: g("Definition")?,
            model: g("SkpModel")?,
        })
    }

    /// An instance of `cls` whose attributes are `fields`, without running
    /// the dataclass `__init__` (every field is given). Set one by one, in
    /// the dataclass's field order, as `__init__` would: the instance then
    /// keeps its attributes inline (shared keys), as compact and as quick
    /// to read as one the Python reader builds — a whole `__dict__` set at
    /// once is a plain dict, which made the import after it twice as slow.
    fn make(&self, cls: &Bound<'py, PyAny>, fields: Bound<'py, PyDict>) -> PyResult<Bound<'py, PyAny>> {
        let obj = self.new.call1((cls,))?;
        for (k, v) in fields.iter() {
            obj.setattr(k.cast_into::<pyo3::types::PyString>()?, v)?;
        }
        Ok(obj)
    }
}

fn v3<'py>(py: Python<'py>, v: &[f64; 3]) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, v.iter())
}

fn opt_v3<'py>(py: Python<'py>, v: &Option<[f64; 3]>) -> PyResult<Bound<'py, PyAny>> {
    match v {
        Some(v) => Ok(v3(py, v)?.into_any()),
        None => Ok(py.None().into_bound(py)),
    }
}

fn typed_value<'py>(py: Python<'py>, v: &AttributeValue) -> PyResult<Bound<'py, PyAny>> {
    Ok(match v {
        AttributeValue::Null => py.None().into_bound(py),
        AttributeValue::Byte(b) => b.into_pyobject(py)?.into_any(),
        AttributeValue::Short(s) => s.into_pyobject(py)?.into_any(),
        AttributeValue::Int32(i) => i.into_pyobject(py)?.into_any(),
        AttributeValue::Float(f) => (*f as f64).into_pyobject(py)?.into_any(),
        AttributeValue::Double(f) | AttributeValue::Length(f) => f.into_pyobject(py)?.into_any(),
        AttributeValue::Bool(b) => b.into_pyobject(py)?.to_owned().into_any(),
        AttributeValue::Color(c) => PyTuple::new(py, c.iter())?.into_any(),
        AttributeValue::Timestamp(t) => t.into_pyobject(py)?.into_any(),
        AttributeValue::String(s) => s.into_pyobject(py)?.into_any(),
        AttributeValue::Array(a) => {
            let l = PyList::empty(py);
            for x in a {
                l.append(typed_value(py, x)?)?;
            }
            l.into_any()
        }
        AttributeValue::Point3d(p) | AttributeValue::Vector3d(p) => v3(py, p)?.into_any(),
    })
}

fn parsed_value<'py>(py: Python<'py>, v: &ParsedAttribute) -> PyResult<Bound<'py, PyAny>> {
    Ok(match v {
        ParsedAttribute::Null => py.None().into_bound(py),
        ParsedAttribute::String(s) => s.into_pyobject(py)?.into_any(),
        ParsedAttribute::Integer(i) | ParsedAttribute::Time(i) => i.into_pyobject(py)?.into_any(),
        ParsedAttribute::Float(f) | ParsedAttribute::Length(f) => f.into_pyobject(py)?.into_any(),
        ParsedAttribute::Boolean(b) => b.into_pyobject(py)?.to_owned().into_any(),
        ParsedAttribute::Point3d(p) | ParsedAttribute::Vector3d(p) => v3(py, p)?.into_any(),
        ParsedAttribute::Array(a) => {
            let l = PyList::empty(py);
            for x in a {
                l.append(parsed_value(py, x)?)?;
            }
            l.into_any()
        }
    })
}

/// `{dictionary: {key: value}}` as the Python reader gives it. The typed
/// list keeps every classic value type (bytes, shorts, colours); the
/// parsed map is the fallback when the reader filled only that one.
fn attr_dicts<'py>(
    py: Python<'py>,
    parsed: &ParsedAttrDictionaries,
    typed: &OrderedAttributeDictList,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    if !typed.is_empty() {
        for d in typed {
            let entries = PyDict::new(py);
            for (k, v) in &d.entries {
                entries.set_item(k, typed_value(py, v)?)?;
            }
            out.set_item(&d.name, entries)?;
        }
        return Ok(out);
    }
    for (name, d) in parsed {
        let entries = PyDict::new(py);
        for (k, v) in d {
            entries.set_item(k, parsed_value(py, v)?)?;
        }
        out.set_item(name, entries)?;
    }
    Ok(out)
}

/// A face or edge tag as `openskp_compat.resolve_face_layers` leaves the
/// Python parse: `None` without a tag id, else the name the parse's own
/// id → name table gives it, `""` for the default tag or an unknown id.
/// (The table, not `Face::layer`: the classic reader leaves the name empty
/// for ids the table does know.)
fn geometry_layer<'py>(
    py: Python<'py>,
    id: Option<i64>,
    table: &BTreeMap<i64, String>,
) -> PyResult<Bound<'py, PyAny>> {
    let Some(id) = id else {
        return Ok(py.None().into_bound(py));
    };
    let name = table.get(&id).map(String::as_str).unwrap_or("");
    let name = if DEFAULT_TAGS.contains(&name) { "" } else { name };
    Ok(name.into_pyobject(py)?.into_any())
}

/// openskp 1.9's `Edge.layer_name` / `Face.layer_name`, by the Python
/// reader's rule: `""` for no layer (or classic id 0), the tag's name, or the
/// raw id as text when it names no tag. Not the Rust model's own `layer`
/// string: openskp 1.9's Rust reader leaves it empty for classic faces.
fn layer_name(id: Option<i64>, table: &BTreeMap<i64, String>) -> String {
    match id {
        None | Some(0) => String::new(),
        Some(id) => table.get(&id).cloned().unwrap_or_else(|| id.to_string()),
    }
}

struct Conv<'py> {
    py: Python<'py>,
    c: Classes<'py>,
    table: BTreeMap<i64, String>,
}

impl<'py> Conv<'py> {
    fn edge(&self, e: &Edge) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item(intern!(py, "id"), e.id)?;
        d.set_item(intern!(py, "v1_id"), e.v1_id)?;
        d.set_item(intern!(py, "v2_id"), e.v2_id)?;
        d.set_item(intern!(py, "soft"), e.soft)?;
        d.set_item(intern!(py, "smooth"), e.smooth)?;
        d.set_item(intern!(py, "hidden"), e.hidden)?;
        d.set_item(intern!(py, "casts_shadows"), e.casts_shadows)?;
        d.set_item(intern!(py, "layer"), geometry_layer(py, e.layer_id, &self.table)?)?;
        d.set_item(intern!(py, "curve_id"), e.curve_id)?;
        d.set_item(intern!(py, "persistent_id"), e.persistent_id)?;
        d.set_item(intern!(py, "layer_name"), layer_name(e.layer_id, &self.table))?;
        self.c.make(&self.c.edge, d)
    }

    fn face(&self, f: &Face) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        let loops = PyList::empty(py);
        for lp in &f.loops {
            let ring = PyList::empty(py);
            for ce in lp {
                ring.append(PyTuple::new(py, [ce.edge_id, ce.orientation])?)?;
            }
            loops.append(ring)?;
        }
        d.set_item(intern!(py, "id"), f.id)?;
        d.set_item(intern!(py, "loops"), loops)?;
        d.set_item(intern!(py, "normal"), opt_v3(py, &f.normal)?)?;
        d.set_item(intern!(py, "material_id"), f.material_id)?;
        d.set_item(intern!(py, "back_material_id"), f.back_material_id)?;
        let uv = |t: &Option<[f64; 9]>| -> PyResult<Bound<'py, PyAny>> {
            match t {
                Some(t) => Ok(PyTuple::new(py, t.iter())?.into_any()),
                None => Ok(py.None().into_bound(py)),
            }
        };
        d.set_item(intern!(py, "uv_transform"), uv(&f.uv_transform)?)?;
        d.set_item(intern!(py, "uv_transform_back"), uv(&f.uv_transform_back)?)?;
        d.set_item(intern!(py, "uv_projected"), f.uv_projected)?;
        d.set_item(intern!(py, "uv_projected_back"), f.uv_projected_back)?;
        // Python-only (openskp 1.10, #917): the projection vectors are not
        // in the Rust model, and the import does not use them.
        d.set_item(intern!(py, "uv_projection"), py.None())?;
        d.set_item(intern!(py, "uv_projection_back"), py.None())?;
        d.set_item(intern!(py, "hidden"), f.hidden)?;
        d.set_item(intern!(py, "layer"), geometry_layer(py, f.layer_id, &self.table)?)?;
        d.set_item(intern!(py, "persistent_id"), f.persistent_id)?;
        d.set_item(
            intern!(py, "attribute_dictionaries"),
            attr_dicts(py, &f.attribute_dictionaries, &f.typed_attribute_dictionaries)?,
        )?;
        d.set_item(intern!(py, "layer_name"), layer_name(f.layer_id, &self.table))?;
        self.c.make(&self.c.face, d)
    }

    fn instance(&self, i: &Instance) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item(intern!(py, "name"), &i.name)?;
        d.set_item(intern!(py, "ref_idx"), i.ref_idx.unwrap_or(-1))?;
        d.set_item(intern!(py, "guid"), &i.guid)?;
        d.set_item(intern!(py, "matrix"), PyList::new(py, i.matrix.iter())?)?;
        d.set_item(intern!(py, "layer"), &i.layer)?;
        let props = PyDict::new(py);
        for (k, v) in &i.properties {
            props.set_item(k, v)?;
        }
        d.set_item(intern!(py, "properties"), props)?;
        d.set_item(
            intern!(py, "attribute_dictionaries"),
            attr_dicts(py, &i.attribute_dictionaries, &i.typed_attribute_dictionaries)?,
        )?;
        d.set_item(intern!(py, "material_id"), i.material_id)?;
        d.set_item(intern!(py, "hidden"), i.hidden)?;
        d.set_item(intern!(py, "is_group"), i.is_group)?;
        d.set_item(intern!(py, "id"), i.id)?;
        self.c.make(&self.c.instance, d)
    }

    fn section(&self, s: &SectionPlane) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("plane", PyList::new(py, s.plane.iter())?)?;
        d.set_item("name", &s.name)?;
        d.set_item("label", &s.label)?;
        d.set_item("hidden", s.hidden)?;
        d.set_item("layer", &s.layer)?;
        d.set_item("id", s.id)?;
        self.c.make(&self.c.section, d)
    }

    fn text(&self, t: &TextEntity) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("text", &t.text)?;
        d.set_item("hidden", t.hidden)?;
        d.set_item("point", opt_v3(py, &t.point)?)?;
        d.set_item("label_point", opt_v3(py, &t.label_point)?)?;
        d.set_item("leader", opt_v3(py, &t.leader)?)?;
        d.set_item("layer", &t.layer)?;
        match &t.screen_position {
            Some(p) => d.set_item("screen_position", PyTuple::new(py, p.iter())?)?,
            None => d.set_item("screen_position", py.None())?,
        }
        d.set_item("leader_type", t.leader_type)?;
        d.set_item("arrow_type", t.arrow_type)?;
        d.set_item("display_leader", t.display_leader)?;
        d.set_item("material_id", t.material_id)?;
        self.c.make(&self.c.text, d)
    }

    fn dimension(&self, m: &Dimension) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("text", &m.text)?;
        d.set_item("hidden", m.hidden)?;
        // Python-only (openskp 1.10, #917): the axis constraint is not in
        // the Rust model, and the import does not use it.
        d.set_item("axis", 0)?;
        d.set_item("a", opt_v3(py, &m.a)?)?;
        d.set_item("b", opt_v3(py, &m.b)?)?;
        d.set_item("offset", m.offset)?;
        d.set_item("plane_x", opt_v3(py, &m.plane_x)?)?;
        d.set_item("normal", opt_v3(py, &m.normal)?)?;
        // -0.0 → 0.0: the Python reader's arithmetic gives +0 there.
        let ov = m.offset_vector.map(|v| [v[0] + 0.0, v[1] + 0.0, v[2] + 0.0]);
        d.set_item("offset_vector", opt_v3(py, &ov)?)?;
        d.set_item("layer", &m.layer)?;
        d.set_item("material_id", m.material_id)?;
        self.c.make(&self.c.dimension, d)
    }

    fn cline(&self, l: &ConstructionLine) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("point", v3(py, &l.point)?)?;
        d.set_item("direction", v3(py, &l.direction)?)?;
        d.set_item("start", opt_v3(py, &l.start)?)?;
        d.set_item("end", opt_v3(py, &l.end)?)?;
        d.set_item("layer", &l.layer)?;
        d.set_item("hidden", l.hidden)?;
        self.c.make(&self.c.cline, d)
    }

    fn cpoint(&self, p: &ConstructionPoint) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("position", v3(py, &p.position)?)?;
        d.set_item("layer", &p.layer)?;
        d.set_item("hidden", p.hidden)?;
        self.c.make(&self.c.cpoint, d)
    }

    fn arc(&self, a: &ArcCurve) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("center", v3(py, &a.center)?)?;
        d.set_item("normal", v3(py, &a.normal)?)?;
        d.set_item("x_axis", v3(py, &a.x_axis)?)?;
        d.set_item("y_axis", v3(py, &a.y_axis)?)?;
        d.set_item("start_angle", a.start_angle)?;
        d.set_item("end_angle", a.end_angle)?;
        self.c.make(&self.c.arc, d)
    }

    fn definition(&self, def: &Definition) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item(intern!(py, "id"), def.id)?;
        d.set_item(intern!(py, "guid"), &def.guid)?;
        d.set_item(intern!(py, "name"), &def.name)?;
        let verts = PyDict::new(py);
        for (id, v) in &def.vertices {
            let vd = PyDict::new(py);
            vd.set_item(intern!(py, "id"), v.id)?;
            vd.set_item(intern!(py, "x"), v.x)?;
            vd.set_item(intern!(py, "y"), v.y)?;
            vd.set_item(intern!(py, "z"), v.z)?;
            verts.set_item(id, self.c.make(&self.c.vertex, vd)?)?;
        }
        d.set_item(intern!(py, "vertices"), verts)?;
        let edges = PyDict::new(py);
        for (id, e) in &def.edges {
            edges.set_item(id, self.edge(e)?)?;
        }
        d.set_item(intern!(py, "edges"), edges)?;
        let faces = PyDict::new(py);
        for (id, f) in &def.faces {
            faces.set_item(id, self.face(f)?)?;
        }
        d.set_item(intern!(py, "faces"), faces)?;
        let l = PyList::empty(py);
        for i in &def.instances {
            l.append(self.instance(i)?)?;
        }
        d.set_item(intern!(py, "instances"), l)?;
        let l = PyList::empty(py);
        for s in &def.section_planes {
            l.append(self.section(s)?)?;
        }
        d.set_item(intern!(py, "section_planes"), l)?;
        d.set_item(intern!(py, "active_section_plane_id"), def.active_section_plane_id)?;
        // Python-only (openskp 1.10): how many dimensions it could not
        // place. The Rust reader doesn't count them.
        d.set_item(intern!(py, "unresolved_dimension_count"), 0)?;
        let l = PyList::empty(py);
        for t in &def.texts {
            l.append(self.text(t)?)?;
        }
        d.set_item(intern!(py, "texts"), l)?;
        let l = PyList::empty(py);
        for m in &def.dimensions {
            l.append(self.dimension(m)?)?;
        }
        d.set_item(intern!(py, "dimensions"), l)?;
        let l = PyList::empty(py);
        for c in &def.construction_lines {
            l.append(self.cline(c)?)?;
        }
        d.set_item(intern!(py, "construction_lines"), l)?;
        let l = PyList::empty(py);
        for c in &def.construction_points {
            l.append(self.cpoint(c)?)?;
        }
        d.set_item(intern!(py, "construction_points"), l)?;
        let arcs = PyDict::new(py);
        for (id, a) in &def.arcs {
            arcs.set_item(id, self.arc(a)?)?;
        }
        d.set_item(intern!(py, "arcs"), arcs)?;
        d.set_item(intern!(py, "always_faces_camera"), def.always_faces_camera)?;
        d.set_item(intern!(py, "shadows_face_sun"), def.shadows_face_sun)?;
        d.set_item(intern!(py, "is_image"), def.is_image)?;
        d.set_item(intern!(py, "is_group"), def.is_group)?;
        d.set_item(
            intern!(py, "attribute_dictionaries"),
            attr_dicts(py, &def.parsed_dictionaries, &def.typed_attribute_dictionaries)?,
        )?;
        d.set_item(intern!(py, "description"), "")?;
        self.c.make(&self.c.definition, d)
    }

    fn layer(&self, l: &Layer) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("name", &l.name)?;
        d.set_item("color_r", l.color[0])?;
        d.set_item("color_g", l.color[1])?;
        d.set_item("color_b", l.color[2])?;
        d.set_item("hidden", l.hidden)?;
        d.set_item("line_style", &l.line_style)?;
        d.set_item("id", l.id)?;
        d.set_item(
            "attribute_dictionaries",
            attr_dicts(py, &l.parsed_dictionaries, &l.typed_attribute_dictionaries)?,
        )?;
        self.c.make(&self.c.layer, d)
    }

    fn material(&self, m: &Material) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("name", &m.name)?;
        d.set_item("color", PyTuple::new(py, m.color.iter())?)?;
        d.set_item("transparency", m.transparency)?;
        d.set_item("id", m.id)?;
        match &m.texture {
            Some(t) => {
                let td = PyDict::new(py);
                td.set_item("filename", &t.filename)?;
                td.set_item("width", t.width)?;
                td.set_item("height", t.height)?;
                match &t.data {
                    Some(b) => td.set_item("data", PyBytes::new(py, b))?,
                    None => td.set_item("data", py.None())?,
                }
                d.set_item("texture", self.c.make(&self.c.texture, td)?)?;
            }
            None => d.set_item("texture", py.None())?,
        }
        d.set_item("colorized", m.colorized)?;
        d.set_item("colorize_type", m.colorize_type)?;
        d.set_item(
            "attribute_dictionaries",
            attr_dicts(py, &m.attribute_dictionaries, &m.typed_attribute_dictionaries)?,
        )?;
        self.c.make(&self.c.material, d)
    }

    fn page(&self, p: &Page) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("name", &p.name)?;
        d.set_item("eye", opt_v3(py, &p.eye)?)?;
        d.set_item("target", opt_v3(py, &p.target)?)?;
        d.set_item("up", opt_v3(py, &p.up)?)?;
        d.set_item("fov", p.fov)?;
        d.set_item("parallel", p.parallel)?;
        d.set_item("ortho_height", p.ortho_height)?;
        d.set_item("hidden_layers", PyList::new(py, p.hidden_layers.iter())?)?;
        d.set_item("hidden_entity_ids", PyList::new(py, p.hidden_entity_ids.iter())?)?;
        d.set_item("selected", p.selected)?;
        d.set_item("capture_flags", p.capture_flags)?;
        d.set_item("active_section_plane_id", p.active_section_plane_id)?;
        self.c.make(&self.c.page, d)
    }

    fn camera(&self, v: &ViewCamera) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("eye", v3(py, &v.eye)?)?;
        d.set_item("target", v3(py, &v.target)?)?;
        d.set_item("up", v3(py, &v.up)?)?;
        d.set_item("fov", v.fov)?;
        d.set_item("parallel", v.parallel)?;
        d.set_item("ortho_height", v.ortho_height)?;
        self.c.make(&self.c.camera, d)
    }

    fn style(&self, s: &Style) -> PyResult<Bound<'py, PyAny>> {
        let py = self.py;
        let d = PyDict::new(py);
        d.set_item("name", &s.name)?;
        let c3 = |c: &Option<[u8; 3]>| -> PyResult<Bound<'py, PyAny>> {
            match c {
                Some(c) => Ok(PyTuple::new(py, c.iter())?.into_any()),
                None => Ok(py.None().into_bound(py)),
            }
        };
        d.set_item("front_color", c3(&s.front_color)?)?;
        d.set_item("back_color", c3(&s.back_color)?)?;
        d.set_item("description", &s.description)?;
        let items = PyDict::new(py);
        for (k, it) in &s.items {
            let id = PyDict::new(py);
            id.set_item("type", it.r#type)?;
            id.set_item("value", &it.value)?;
            items.set_item(k, self.c.make(&self.c.style_item, id)?)?;
        }
        d.set_item("items", items)?;
        d.set_item("folder", &s.folder)?;
        d.set_item("active", s.active)?;
        d.set_item("working_copy", s.working_copy)?;
        d.set_item("modified", s.modified)?;
        self.c.make(&self.c.style, d)
    }
}

/// Where the zip of a 2021+ (VFF) file starts: its first local header, in
/// the first 4 KiB; `None` for a classic file.
fn vff_start(data: &[u8]) -> Option<usize> {
    data.windows(4).take(4096).position(|w| w == b"PK\x03\x04")
}

/// The `(offset, payload size)` of each top-level record of
/// `d[start..end]`: a 2-byte tag, a little-endian `u32` size, the payload.
/// `None` unless the records fill the range exactly.
fn tlv_records(d: &[u8], start: usize, end: usize) -> Option<Vec<(usize, usize)>> {
    let mut out = Vec::new();
    let mut pos = start;
    while pos < end {
        let size = u32::from_le_bytes(d.get(pos + 2..pos + 6)?.try_into().ok()?) as usize;
        if pos + 6 + size > end {
            return None;
        }
        out.push((pos, size));
        pos += 6 + size;
    }
    Some(out)
}

/// The VFF layer manager record (`F801`) of the file's `model.dat`, as
/// `openskp_compat.resolve_layer_folders` reads it; `None` for a classic
/// file or when it is not found.
fn layer_manager_record(data: &[u8]) -> Option<Vec<u8>> {
    let start = vff_start(data)?;
    let zip = openskp::zip::ZipArchive::new(&data[start..]).ok()?;
    let idx = zip.locate(b"model.dat")?;
    let model = zip.extract(idx).ok()?;
    let mut hs = tlv_records(&model, 0, model.len())?;
    if hs.len() == 1 && model[hs[0].0] == 0xf4 && model[hs[0].0 + 1] == 1 {
        let (off, sz) = hs[0];
        hs = tlv_records(&model, off + 6, off + 6 + sz)?;
    }
    for (o, size) in hs {
        if model[o] == 0xf8 && model[o + 1] == 0x01 {
            return Some(model[o..o + 6 + size].to_vec());
        }
    }
    None
}

/// Parse ``path`` with the Rust OpenSKP and return ``(model, info)``:
/// ``model`` built from ``model_module``'s classes (``openskp.model``),
/// ``info`` a dict with the layer id → name table (``layers``), the
/// layer manager record (``layer_manager``, VFF only) and the timings.
#[pyfunction]
pub fn skp_read<'py>(
    py: Python<'py>,
    path: &str,
    model_module: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyDict>)> {
    let classes = Classes::load(py, model_module)?;
    let path = path.to_owned();
    let t0 = Instant::now();
    let parsed = py.detach(move || -> Result<_, String> {
        let data = std::fs::read(&path).map_err(|e| format!("{path}: {e}"))?;
        let o = ParseOptions::default();
        // The tag folders' record is read on a second thread while the
        // model parses (it inflates model.dat once more: ~0.5 s on 65 MB).
        let (parsed, manager) = std::thread::scope(|s| {
            let folders = s.spawn(|| layer_manager_record(&data));
            let parsed = openskp::parse_skp(&data, &o);
            (parsed, folders.join().ok().flatten())
        });
        let model = parsed.map_err(|e| e.to_string())?;
        let table: BTreeMap<i64, String> = model
            .layers_by_id()
            .into_iter()
            .map(|(id, layer)| (id, layer.name.clone()))
            .collect();
        let t_parse = t0.elapsed().as_secs_f64();
        let legacy = vff_start(&data).is_none();
        Ok((model, table, manager, t_parse, legacy))
    });
    let (mut model, table, manager, t_parse, legacy): (SkpModel, BTreeMap<i64, String>, Option<Vec<u8>>, f64, bool) =
        parsed.map_err(PyRuntimeError::new_err)?;
    let t1 = Instant::now();
    let conv = Conv {
        py,
        table: table.clone(),
        c: classes,
    };
    let m = PyDict::new(py);
    m.set_item("version", &model.version)?;
    let defs = PyDict::new(py);
    // Consumed one by one: a definition's Rust geometry is freed as soon as
    // its Python twin exists, so the two never both hold the whole model.
    let definitions = std::mem::take(&mut model.definitions);
    for (id, d) in definitions {
        defs.set_item(id, conv.definition(&d)?)?;
    }
    m.set_item("definitions", defs)?;
    let root = std::mem::take(model.root_mut());
    m.set_item("root", conv.definition(&root)?)?;
    drop(root);
    let l = PyList::empty(py);
    let mut layer_objs = Vec::with_capacity(model.layers.len());
    for x in &model.layers {
        let o = conv.layer(x)?;
        l.append(&o)?;
        layer_objs.push(o);
    }
    m.set_item("layers", l)?;
    // Every layer id onto the same Layer objects, as the Python reader's
    // layers_by_id (openskp 1.10).
    let by_id = PyDict::new(py);
    for (id, layer) in model.layers_by_id() {
        if let Some(i) = model.layers.iter().position(|x| std::ptr::eq(x, layer)) {
            by_id.set_item(id, &layer_objs[i])?;
        }
    }
    m.set_item("layers_by_id", by_id)?;
    let l = PyList::empty(py);
    for x in &model.pages {
        l.append(conv.page(x)?)?;
    }
    m.set_item("pages", l)?;
    match &model.camera {
        Some(c) => m.set_item("camera", conv.camera(c)?)?,
        None => m.set_item("camera", py.None())?,
    }
    let l = PyList::empty(py);
    for x in &model.dimensions {
        l.append(conv.dimension(x)?)?;
    }
    m.set_item("dimensions", l)?;
    let mats = PyList::empty(py);
    let mut objs = Vec::with_capacity(model.materials.len());
    // The Python reader lists materials in file order, which is id order;
    // the Rust one by name.
    let mut order: Vec<usize> = (0..model.materials.len()).collect();
    order.sort_by_key(|&i| (model.materials[i].id.is_none(), model.materials[i].id.unwrap_or(0)));
    let sorted: Vec<&Material> = order.iter().map(|&i| &model.materials[i]).collect();
    for x in &sorted {
        let o = conv.material(x)?;
        mats.append(&o)?;
        objs.push(o);
    }
    m.set_item("materials", mats)?;
    let by_id = PyDict::new(py);
    for (id, mat) in model.materials_by_id() {
        if let Some(i) = sorted.iter().position(|x| std::ptr::eq(*x, mat)) {
            by_id.set_item(id, &objs[i])?;
        }
    }
    m.set_item("materials_by_id", by_id)?;
    let l = PyList::empty(py);
    for x in &model.styles {
        l.append(conv.style(x)?)?;
    }
    m.set_item("styles", l)?;
    let c3 = |c: &Option<[u8; 3]>| -> PyResult<Bound<'py, PyAny>> {
        match c {
            Some(c) => Ok(PyTuple::new(py, c.iter())?.into_any()),
            None => Ok(py.None().into_bound(py)),
        }
    };
    m.set_item("face_front_color", c3(&model.face_front_color)?)?;
    m.set_item("face_back_color", c3(&model.face_back_color)?)?;
    m.set_item("color_by_tag", model.color_by_tag)?;
    m.set_item("units", &model.units)?;
    m.set_item("unread_root_entities", model.unread_root_entities)?;
    m.set_item(
        "attribute_dictionaries",
        attr_dicts(py, &model.attribute_dictionaries, &model.typed_attribute_dictionaries)?,
    )?;
    m.set_item("name", "")?;
    m.set_item("description", "")?;
    let obj = conv.c.make(&conv.c.model, m)?;
    let info = PyDict::new(py);
    let t = PyDict::new(py);
    for (id, name) in &table {
        t.set_item(id, name)?;
    }
    info.set_item("layers", t)?;
    match manager {
        Some(b) => info.set_item("layer_manager", PyBytes::new(py, &b))?,
        None => info.set_item("layer_manager", py.None())?,
    }
    info.set_item("legacy", legacy)?;
    info.set_item("parse_s", t_parse)?;
    info.set_item("convert_s", t1.elapsed().as_secs_f64())?;
    Ok((obj, info))
}
